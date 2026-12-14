/* SPDX-License-Identifier: GPL-3.0-only */
/* Standalone C LV2 host harness for bark-ep.lv2/bark-ep.so (docs/LV2.md).
 *
 * Exercises:
 *   1. Descriptor discovery, feature validation, invalid sample rate rejection, 44.1 / 48 kHz rendering, run(0)
 *   2. Instrument selection via LV2 ControlPort (STAGE 77, WURLI 200A, VIBES, MARIMBA) and Tone/Bark tweaks
 *   3. Plugin ControlPorts: Preset, Tune (-50/+50 cents), Sustain, FX Bypass, Velocity curve
 *   4. MIDI CA-031 14-bit velocity (CC 88 + Note On) and CC 115 (P_DL_SW)
 *   5. LV2 state:interface save/restore round-trip & post-restore control responsiveness
 *   6. Host tempo sync via time:Position (time:beatsPerMinute)
 *   7. Multi-instance slot management & graceful silence past slot limit
 */
#include <dlfcn.h>
#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "lv2/core/lv2.h"
#include "lv2/atom/atom.h"
#include "lv2/atom/util.h"
#include "lv2/midi/midi.h"
#include "lv2/state/state.h"
#include "lv2/time/time.h"
#include "lv2/urid/urid.h"

#include "params_map.h"

#define BARK_URI   "https://github.com/areichow/bark-ep#lv2"
#define STATE_URI  "https://github.com/areichow/bark-ep#state"
#define N_PORTS    (3u + FRP_NPARAM)
#define BLOCK      256u
#define MAX_URIDS  128

#define ASSERT_TRUE(cond, msg) do { \
    if (!(cond)) { \
        fprintf(stderr, "FAIL (%s:%d): %s\n", __FILE__, __LINE__, (msg)); \
        exit(1); \
    } \
} while (0)

typedef struct {
    char *uris[MAX_URIDS];
    uint32_t count;
} urid_table_t;

static LV2_URID map_uri(LV2_URID_Map_Handle handle, const char *uri)
{
    urid_table_t *t = (urid_table_t *)handle;
    for (uint32_t i = 0; i < t->count; i++) {
        if (strcmp(t->uris[i], uri) == 0)
            return i + 1u;
    }
    ASSERT_TRUE(t->count < MAX_URIDS, "URID table overflow");
    t->uris[t->count] = strdup(uri);
    ASSERT_TRUE(t->uris[t->count] != NULL, "strdup URID");
    return ++t->count;
}

static const char *unmap_uri(LV2_URID_Unmap_Handle handle, LV2_URID urid)
{
    urid_table_t *t = (urid_table_t *)handle;
    if (urid == 0u || urid > t->count)
        return NULL;
    return t->uris[urid - 1u];
}

typedef struct {
    uint32_t key;
    uint32_t type;
    uint32_t flags;
    size_t size;
    uint8_t *data;
} state_entry_t;

typedef struct {
    urid_table_t *utab;
    state_entry_t entries[16];
    uint32_t count;
} state_store_t;

static LV2_State_Status host_store(LV2_State_Handle handle,
                                   uint32_t key,
                                   const void *value,
                                   size_t size,
                                   uint32_t type,
                                   uint32_t flags)
{
    state_store_t *st = (state_store_t *)handle;
    if (!st || !value || size == 0u)
        return LV2_STATE_ERR_UNKNOWN;
    for (uint32_t i = 0; i < st->count; i++) {
        if (st->entries[i].key == key) {
            free(st->entries[i].data);
            st->entries[i].data = (uint8_t *)malloc(size);
            memcpy(st->entries[i].data, value, size);
            st->entries[i].size = size;
            st->entries[i].type = type;
            st->entries[i].flags = flags;
            return LV2_STATE_SUCCESS;
        }
    }
    ASSERT_TRUE(st->count < 16u, "state store overflow");
    state_entry_t *e = &st->entries[st->count++];
    e->key = key;
    e->type = type;
    e->flags = flags;
    e->size = size;
    e->data = (uint8_t *)malloc(size);
    memcpy(e->data, value, size);
    return LV2_STATE_SUCCESS;
}

static const void *host_retrieve(LV2_State_Handle handle,
                                 uint32_t key,
                                 size_t *size,
                                 uint32_t *type,
                                 uint32_t *flags)
{
    state_store_t *st = (state_store_t *)handle;
    for (uint32_t i = 0; i < st->count; i++) {
        if (st->entries[i].key == key) {
            if (size) *size = st->entries[i].size;
            if (type) *type = st->entries[i].type;
            if (flags) *flags = st->entries[i].flags;
            return st->entries[i].data;
        }
    }
    return NULL;
}

static void state_store_free(state_store_t *st)
{
    for (uint32_t i = 0; i < st->count; i++)
        free(st->entries[i].data);
    st->count = 0u;
}

typedef struct {
    LV2_Atom_Sequence seq;
    uint8_t buf[4096];
} atom_seq_buf_t;

static float g_defaults[FRP_NPARAM];

static void load_defaults_from_bundle(const char *so_path)
{
    for (uint32_t i = 0; i < FRP_NPARAM; i++) {
        g_defaults[i] = (FRP_PARAMS[i].id == FRP_ID_TUNE || FRP_PARAMS[i].id == FRP_ID_BKVEL) ? 0.0f : (float)FRP_PARAMS[i].def;
    }
    const char *slash = strrchr(so_path, '/');
    if (!slash)
        return;
    char ttl_path[1024];
    size_t dlen = (size_t)(slash - so_path);
    if (dlen + 16u >= sizeof(ttl_path))
        return;
    snprintf(ttl_path, sizeof(ttl_path), "%.*s/bark-ep.ttl", (int)dlen, so_path);
    FILE *f = fopen(ttl_path, "rb");
    if (!f)
        return;
    char line[512];
    int cur_port = -1;
    while (fgets(line, sizeof(line), f)) {
        int idx = 0;
        float val = 0.0f;
        if (sscanf(line, " lv2:index %d", &idx) == 1) {
            cur_port = idx;
        } else if (cur_port >= 3 && cur_port < (int)N_PORTS &&
                   sscanf(line, " lv2:default %f", &val) == 1) {
            g_defaults[cur_port - 3] = val;
        }
    }
    fclose(f);
}

typedef struct {
    const LV2_Descriptor *desc;
    LV2_Handle inst;
    float ctrl[FRP_NPARAM];
    atom_seq_buf_t midi_buf;
    float out_l[BLOCK];
    float out_r[BLOCK];
    double rate;
} host_inst_t;

static void seq_clear(atom_seq_buf_t *b, LV2_URID seq_type)
{
    b->seq.atom.type = seq_type;
    b->seq.atom.size = sizeof(LV2_Atom_Sequence_Body);
    b->seq.body.unit = 0u;
    b->seq.body.pad = 0u;
}

static void seq_add_midi(atom_seq_buf_t *b, LV2_URID midi_type, int64_t frame,
                         uint8_t s0, uint8_t s1, uint8_t s2, uint32_t len)
{
    struct {
        LV2_Atom_Event ev;
        uint8_t data[4];
    } item;
    memset(&item, 0, sizeof(item));
    item.ev.time.frames = frame;
    item.ev.body.type = midi_type;
    item.ev.body.size = len;
    item.data[0] = s0;
    item.data[1] = s1;
    item.data[2] = s2;
    LV2_Atom_Event *app = lv2_atom_sequence_append_event(&b->seq, (uint32_t)sizeof(*b), &item.ev);
    ASSERT_TRUE(app != NULL, "append MIDI atom event");
}

static void seq_add_bpm(atom_seq_buf_t *b, urid_table_t *ut, int64_t frame, float bpm)
{
    struct {
        LV2_Atom_Event ev;
        LV2_Atom_Object_Body obj;
        LV2_Atom_Property_Body prop;
        float val;
    } item;
    memset(&item, 0, sizeof(item));
    item.ev.time.frames = frame;
    item.ev.body.type = map_uri(ut, LV2_ATOM__Object);
    item.ev.body.size = (uint32_t)(sizeof(LV2_Atom_Object_Body) +
                                   sizeof(LV2_Atom_Property_Body) + sizeof(float));
    item.obj.id = 0u;
    item.obj.otype = map_uri(ut, LV2_TIME__Position);
    item.prop.key = map_uri(ut, LV2_TIME__beatsPerMinute);
    item.prop.context = 0u;
    item.prop.value.type = map_uri(ut, LV2_ATOM__Float);
    item.prop.value.size = sizeof(float);
    item.val = bpm;
    LV2_Atom_Event *app = lv2_atom_sequence_append_event(&b->seq, (uint32_t)sizeof(*b), &item.ev);
    ASSERT_TRUE(app != NULL, "append time:Position atom event");
}

static void host_open(host_inst_t *h, const LV2_Descriptor *desc, double rate,
                      const LV2_Feature *const *features)
{
    memset(h, 0, sizeof(*h));
    h->desc = desc;
    h->rate = rate;
    for (uint32_t i = 0; i < FRP_NPARAM; i++)
        h->ctrl[i] = g_defaults[i];
    h->inst = desc->instantiate(desc, rate, "/tmp/", features);
    ASSERT_TRUE(h->inst != NULL, "instantiate failed");
    desc->connect_port(h->inst, 0u, &h->midi_buf.seq);
    desc->connect_port(h->inst, 1u, h->out_l);
    desc->connect_port(h->inst, 2u, h->out_r);
    for (uint32_t i = 0; i < FRP_NPARAM; i++)
        desc->connect_port(h->inst, 3u + i, &h->ctrl[i]);
    if (desc->activate)
        desc->activate(h->inst);
}

static void host_close(host_inst_t *h)
{
    if (!h->inst)
        return;
    if (h->desc->deactivate)
        h->desc->deactivate(h->inst);
    h->desc->cleanup(h->inst);
    h->inst = NULL;
}

static void render_blocks(host_inst_t *h, uint32_t nblocks, float *cap_l, float *cap_r,
                          LV2_URID seq_type)
{
    for (uint32_t b = 0; b < nblocks; b++) {
        h->desc->run(h->inst, BLOCK);
        for (uint32_t i = 0; i < BLOCK; i++) {
            ASSERT_TRUE(isfinite(h->out_l[i]) && isfinite(h->out_r[i]), "non-finite sample");
        }
        if (cap_l) memcpy(cap_l + b * BLOCK, h->out_l, BLOCK * sizeof(float));
        if (cap_r) memcpy(cap_r + b * BLOCK, h->out_r, BLOCK * sizeof(float));
        seq_clear(&h->midi_buf, seq_type);
    }
}

static float buf_peak(const float *buf, uint32_t n)
{
    float pk = 0.0f;
    for (uint32_t i = 0; i < n; i++) {
        float a = fabsf(buf[i]);
        if (a > pk) pk = a;
    }
    return pk;
}

static float buf_max_diff(const float *a, const float *b, uint32_t n)
{
    float d = 0.0f;
    for (uint32_t i = 0; i < n; i++) {
        float v = fabsf(a[i] - b[i]);
        if (v > d) d = v;
    }
    return d;
}

static int find_port_by_id(uint32_t id)
{
    for (uint32_t i = 0; i < FRP_NPARAM; i++) {
        if (FRP_PARAMS[i].id == id)
            return (int)i;
    }
    return -1;
}

int main(int argc, char **argv)
{
    if (argc < 2) {
        fprintf(stderr, "Usage: %s <path-to-bark-ep.so>\n", argv[0]);
        return 2;
    }
    const char *so_path = argv[1];
    load_defaults_from_bundle(so_path);

    void *dl = dlopen(so_path, RTLD_NOW | RTLD_LOCAL);
    ASSERT_TRUE(dl != NULL, dlerror());

    LV2_Descriptor_Function desc_fn = (LV2_Descriptor_Function)dlsym(dl, "lv2_descriptor");
    ASSERT_TRUE(desc_fn != NULL, "dlsym lv2_descriptor");
    const LV2_Descriptor *desc = desc_fn(0u);
    ASSERT_TRUE(desc != NULL, "lv2_descriptor(0) == NULL");
    ASSERT_TRUE(strcmp(desc->URI, BARK_URI) == 0, "unexpected plugin URI");
    ASSERT_TRUE(desc_fn(1u) == NULL, "lv2_descriptor(1) must be NULL");
    ASSERT_TRUE(desc->extension_data != NULL, "extension_data missing");

    const LV2_State_Interface *state_iface =
        (const LV2_State_Interface *)desc->extension_data(LV2_STATE__interface);
    ASSERT_TRUE(state_iface != NULL && state_iface->save && state_iface->restore,
                "LV2 state:interface missing");
    ASSERT_TRUE(desc->extension_data("urn:unknown:ext") == NULL,
                "unknown extension_data must return NULL");

    urid_table_t ut;
    memset(&ut, 0, sizeof(ut));
    LV2_URID_Map umap = { &ut, map_uri };
    LV2_URID_Unmap uunmap = { &ut, unmap_uri };
    LV2_Feature feat_map = { LV2_URID__map, &umap };
    LV2_Feature feat_unmap = { LV2_URID__unmap, &uunmap };
    const LV2_Feature *features[] = { &feat_map, &feat_unmap, NULL };
    const LV2_Feature *no_features[] = { NULL };

    LV2_URID urid_seq = map_uri(&ut, LV2_ATOM__Sequence);
    LV2_URID urid_midi = map_uri(&ut, LV2_MIDI__MidiEvent);
    LV2_URID urid_str = map_uri(&ut, LV2_ATOM__String);
    LV2_URID urid_state = map_uri(&ut, STATE_URI);

    /* Feature & sample rate validation */
    ASSERT_TRUE(desc->instantiate(desc, 44100.0, "/tmp/", no_features) == NULL,
                "missing urid:map must fail instantiate");
    ASSERT_TRUE(desc->instantiate(desc, 500.0, "/tmp/", features) == NULL,
                "invalid sample rate 500 Hz must fail instantiate");

    const int p_type      = find_port_by_id(0u);
    const int p_delay_sw  = find_port_by_id(13u);
    const int p_delay_mix = find_port_by_id(14u);
    const int p_delay_sync= find_port_by_id(16u);
    const int p_delay_fdbk= find_port_by_id(17u);
    const int p_rev_mix   = find_port_by_id(19u);
    const int p_tone      = find_port_by_id(20u);
    const int p_bark      = find_port_by_id(21u);
    const int p_comp_sw   = find_port_by_id(33u);
    const int p_tune      = find_port_by_id(FRP_ID_TUNE);
    const int p_preset    = find_port_by_id(FRP_ID_PRESET);
    const int p_sustain   = find_port_by_id(FRP_ID_SUSTAIN);
    const int p_bypass    = find_port_by_id(FRP_ID_FX_BYPASS);
    const int p_vcurve    = find_port_by_id(FRP_ID_VCURVE);
    ASSERT_TRUE(p_type >= 0 && p_tune >= 0 && p_preset >= 0 && p_sustain >= 0 &&
                p_bypass >= 0 && p_vcurve >= 0, "port indices");

    /* 1. 44.1 kHz & 48 kHz Note-On/Off rendering + run(0) */
    {
        static const double rates[2] = { 44100.0, 48000.0 };
        for (int r = 0; r < 2; r++) {
            host_inst_t h;
            host_open(&h, desc, rates[r], features);
            seq_clear(&h.midi_buf, urid_seq);
            desc->run(h.inst, 0u);

            float cap1[60 * BLOCK], cap2[450 * BLOCK];
            seq_add_midi(&h.midi_buf, urid_midi, 0, 0x90, 60, 110, 3u);
            render_blocks(&h, 60u, cap1, NULL, urid_seq);
            float pk_on = buf_peak(cap1, 60u * BLOCK);
            ASSERT_TRUE(pk_on > 0.03f, "Note On produced too little audio");

            seq_add_midi(&h.midi_buf, urid_midi, 0, 0x80, 60, 0, 3u);
            render_blocks(&h, 450u, cap2, NULL, urid_seq);
            float pk_end = buf_peak(cap2 + 380u * BLOCK, 70u * BLOCK);
            ASSERT_TRUE(pk_end < pk_on * 0.25f, "Note Off did not decay");
            host_close(&h);
        }
        printf("ok    44.1 kHz & 48 kHz render + run(0)\n");
    }

    /* 2. Engine types via control port + Tone/Bark tweaks */
    {
        static const int types[4] = { 0, 7, 4, 5 }; /* STAGE 77, WURLI 200A, VIBES, MARIMBA */
        float caps[4][40 * BLOCK];
        for (int t = 0; t < 4; t++) {
            host_inst_t h;
            host_open(&h, desc, 44100.0, features);
            seq_clear(&h.midi_buf, urid_seq);
            h.ctrl[p_type] = (float)types[t];
            h.ctrl[p_rev_mix] = 0.0f;
            render_blocks(&h, 4u, NULL, NULL, urid_seq);
            seq_add_midi(&h.midi_buf, urid_midi, 0, 0x90, 60, 110, 3u);
            render_blocks(&h, 40u, caps[t], NULL, urid_seq);
            ASSERT_TRUE(buf_peak(caps[t], 40u * BLOCK) > 0.02f, "instrument silent");
            host_close(&h);
        }
        for (int a = 0; a < 4; a++)
            for (int b = a + 1; b < 4; b++)
                ASSERT_TRUE(buf_max_diff(caps[a], caps[b], 40u * BLOCK) > 0.01f,
                            "instrument types sounded identical");

        host_inst_t h1, h2;
        float b1[40 * BLOCK], b2[40 * BLOCK];
        host_open(&h1, desc, 44100.0, features);
        host_open(&h2, desc, 44100.0, features);
        seq_clear(&h1.midi_buf, urid_seq);
        seq_clear(&h2.midi_buf, urid_seq);
        h2.ctrl[p_tone] = 10.0f;
        h2.ctrl[p_bark] = 127.0f;
        seq_add_midi(&h1.midi_buf, urid_midi, 0, 0x90, 48, 120, 3u);
        seq_add_midi(&h2.midi_buf, urid_midi, 0, 0x90, 48, 120, 3u);
        render_blocks(&h1, 40u, b1, NULL, urid_seq);
        render_blocks(&h2, 40u, b2, NULL, urid_seq);
        ASSERT_TRUE(buf_max_diff(b1, b2, 40u * BLOCK) > 0.01f, "Tone/Bark tweak had no effect");
        host_close(&h1);
        host_close(&h2);
        printf("ok    instrument types & Tone/Bark control ports\n");
    }

    /* 3. Preset, Tune, Sustain, FX Bypass, Velocity curve */
    {
        /* Preset + subsequent Tone tweak */
        host_inst_t ha, hb, hc;
        float ba[40 * BLOCK], bb[40 * BLOCK], bc[40 * BLOCK];
        host_open(&ha, desc, 44100.0, features);
        host_open(&hb, desc, 44100.0, features);
        host_open(&hc, desc, 44100.0, features);
        seq_clear(&ha.midi_buf, urid_seq);
        seq_clear(&hb.midi_buf, urid_seq);
        seq_clear(&hc.midi_buf, urid_seq);
        hb.ctrl[p_preset] = 5.0f; /* F06 PUNCH 77 */
        hc.ctrl[p_preset] = 5.0f;
        render_blocks(&ha, 4u, NULL, NULL, urid_seq);
        render_blocks(&hb, 4u, NULL, NULL, urid_seq);
        render_blocks(&hc, 4u, NULL, NULL, urid_seq);
        hc.ctrl[p_tone] = 15.0f; /* tweak after preset load */
        seq_add_midi(&ha.midi_buf, urid_midi, 0, 0x90, 60, 100, 3u);
        seq_add_midi(&hb.midi_buf, urid_midi, 0, 0x90, 60, 100, 3u);
        seq_add_midi(&hc.midi_buf, urid_midi, 0, 0x90, 60, 100, 3u);
        render_blocks(&ha, 40u, ba, NULL, urid_seq);
        render_blocks(&hb, 40u, bb, NULL, urid_seq);
        render_blocks(&hc, 40u, bc, NULL, urid_seq);
        ASSERT_TRUE(buf_max_diff(ba, bb, 40u * BLOCK) > 0.01f, "Preset change had no effect");
        ASSERT_TRUE(buf_max_diff(bb, bc, 40u * BLOCK) > 0.005f, "Tone tweak after Preset had no effect");
        host_close(&ha); host_close(&hb); host_close(&hc);

        /* Tune -50 vs +50 cents */
        host_inst_t ht1, ht2;
        float bt1[40 * BLOCK], bt2[40 * BLOCK];
        host_open(&ht1, desc, 44100.0, features);
        host_open(&ht2, desc, 44100.0, features);
        seq_clear(&ht1.midi_buf, urid_seq);
        seq_clear(&ht2.midi_buf, urid_seq);
        ht1.ctrl[p_tune] = -50.0f;
        ht2.ctrl[p_tune] = 50.0f;
        seq_add_midi(&ht1.midi_buf, urid_midi, 0, 0x90, 60, 100, 3u);
        seq_add_midi(&ht2.midi_buf, urid_midi, 0, 0x90, 60, 100, 3u);
        render_blocks(&ht1, 40u, bt1, NULL, urid_seq);
        render_blocks(&ht2, 40u, bt2, NULL, urid_seq);
        ASSERT_TRUE(buf_max_diff(bt1, bt2, 40u * BLOCK) > 0.02f, "Tune control port had no effect");
        host_close(&ht1); host_close(&ht2);

        /* Sustain port */
        host_inst_t hs0, hs1;
        float bs0[360 * BLOCK], bs1[360 * BLOCK];
        host_open(&hs0, desc, 44100.0, features);
        host_open(&hs1, desc, 44100.0, features);
        seq_clear(&hs0.midi_buf, urid_seq);
        seq_clear(&hs1.midi_buf, urid_seq);
        hs0.ctrl[p_rev_mix] = 0.0f;
        hs1.ctrl[p_rev_mix] = 0.0f;
        hs1.ctrl[p_sustain] = 1.0f;
        render_blocks(&hs0, 4u, NULL, NULL, urid_seq);
        render_blocks(&hs1, 4u, NULL, NULL, urid_seq);
        seq_add_midi(&hs0.midi_buf, urid_midi, 0, 0x90, 60, 110, 3u);
        seq_add_midi(&hs1.midi_buf, urid_midi, 0, 0x90, 60, 110, 3u);
        render_blocks(&hs0, 30u, NULL, NULL, urid_seq);
        render_blocks(&hs1, 30u, NULL, NULL, urid_seq);
        seq_add_midi(&hs0.midi_buf, urid_midi, 0, 0x80, 60, 0, 3u);
        seq_add_midi(&hs1.midi_buf, urid_midi, 0, 0x80, 60, 0, 3u);
        render_blocks(&hs0, 360u, bs0, NULL, urid_seq);
        render_blocks(&hs1, 360u, bs1, NULL, urid_seq);
        float pk_dry = buf_peak(bs0 + 280u * BLOCK, 80u * BLOCK);
        float pk_sus = buf_peak(bs1 + 280u * BLOCK, 80u * BLOCK);
        ASSERT_TRUE(pk_sus > 3.0f * (pk_dry + 1e-6f), "Sustain control port did not hold tail");
        host_close(&hs0); host_close(&hs1);

        /* FX Bypass port */
        host_inst_t hfx0, hfx1;
        float bfx0[200 * BLOCK], bfx1[200 * BLOCK];
        host_open(&hfx0, desc, 44100.0, features);
        host_open(&hfx1, desc, 44100.0, features);
        seq_clear(&hfx0.midi_buf, urid_seq);
        seq_clear(&hfx1.midi_buf, urid_seq);
        hfx0.ctrl[p_rev_mix] = 127.0f;
        hfx1.ctrl[p_rev_mix] = 127.0f;
        hfx1.ctrl[p_bypass] = 1.0f;
        render_blocks(&hfx0, 4u, NULL, NULL, urid_seq);
        render_blocks(&hfx1, 4u, NULL, NULL, urid_seq);
        seq_add_midi(&hfx0.midi_buf, urid_midi, 0, 0x90, 60, 110, 3u);
        seq_add_midi(&hfx1.midi_buf, urid_midi, 0, 0x90, 60, 110, 3u);
        render_blocks(&hfx0, 200u, bfx0, NULL, urid_seq);
        render_blocks(&hfx1, 200u, bfx1, NULL, urid_seq);
        ASSERT_TRUE(buf_max_diff(bfx0, bfx1, 200u * BLOCK) > 0.01f, "FX Bypass had no effect");
        host_close(&hfx0); host_close(&hfx1);

        /* Velocity curve port: HVY (2) vs LGT (3) */
        host_inst_t hv1, hv2;
        float bv1[30 * BLOCK], bv2[30 * BLOCK];
        host_open(&hv1, desc, 44100.0, features);
        host_open(&hv2, desc, 44100.0, features);
        seq_clear(&hv1.midi_buf, urid_seq);
        seq_clear(&hv2.midi_buf, urid_seq);
        hv1.ctrl[p_vcurve] = 2.0f; /* HVY */
        hv2.ctrl[p_vcurve] = 3.0f; /* LGT */
        render_blocks(&hv1, 4u, NULL, NULL, urid_seq);
        render_blocks(&hv2, 4u, NULL, NULL, urid_seq);
        seq_add_midi(&hv1.midi_buf, urid_midi, 0, 0x90, 60, 64, 3u);
        seq_add_midi(&hv2.midi_buf, urid_midi, 0, 0x90, 60, 64, 3u);
        render_blocks(&hv1, 30u, bv1, NULL, urid_seq);
        render_blocks(&hv2, 30u, bv2, NULL, urid_seq);
        ASSERT_TRUE(buf_max_diff(bv1, bv2, 30u * BLOCK) > 0.005f, "Velocity curve had no effect");
        host_close(&hv1); host_close(&hv2);
        printf("ok    Preset, Tune, Sustain, FX Bypass, Velocity curve ports\n");
    }

    /* 4. MIDI CA-031 14-bit velocity (CC 88) & CC 115 (P_DL_SW) */
    {
        host_inst_t h0, h1;
        float b0[30 * BLOCK], b1[30 * BLOCK];
        host_open(&h0, desc, 44100.0, features);
        host_open(&h1, desc, 44100.0, features);
        seq_clear(&h0.midi_buf, urid_seq);
        seq_clear(&h1.midi_buf, urid_seq);
        seq_add_midi(&h0.midi_buf, urid_midi, 0, 0xB0, 88, 0, 3u);
        seq_add_midi(&h0.midi_buf, urid_midi, 0, 0x90, 60, 64, 3u);
        seq_add_midi(&h1.midi_buf, urid_midi, 0, 0xB0, 88, 127, 3u);
        seq_add_midi(&h1.midi_buf, urid_midi, 0, 0x90, 60, 64, 3u);
        render_blocks(&h0, 30u, b0, NULL, urid_seq);
        render_blocks(&h1, 30u, b1, NULL, urid_seq);
        ASSERT_TRUE(buf_max_diff(b0, b1, 30u * BLOCK) > 1e-4f, "CA-031 CC 88 velocity LSB ignored");
        host_close(&h0); host_close(&h1);

        /* CC 115 (P_DL_SW) */
        host_inst_t hd0, hd1;
        float bd0[200 * BLOCK], bd1[200 * BLOCK];
        host_open(&hd0, desc, 44100.0, features);
        host_open(&hd1, desc, 44100.0, features);
        seq_clear(&hd0.midi_buf, urid_seq);
        seq_clear(&hd1.midi_buf, urid_seq);
        seq_add_midi(&hd0.midi_buf, urid_midi, 0, 0xB0, 89, 80, 3u);
        seq_add_midi(&hd1.midi_buf, urid_midi, 0, 0xB0, 115, 40, 3u);
        seq_add_midi(&hd1.midi_buf, urid_midi, 0, 0xB0, 89, 80, 3u);
        render_blocks(&hd0, 4u, NULL, NULL, urid_seq);
        render_blocks(&hd1, 4u, NULL, NULL, urid_seq);
        seq_add_midi(&hd0.midi_buf, urid_midi, 0, 0x90, 72, 120, 3u);
        seq_add_midi(&hd1.midi_buf, urid_midi, 0, 0x90, 72, 120, 3u);
        render_blocks(&hd0, 200u, bd0, NULL, urid_seq);
        render_blocks(&hd1, 200u, bd1, NULL, urid_seq);
        ASSERT_TRUE(buf_max_diff(bd0, bd1, 200u * BLOCK) > 0.005f, "CC 115 delay switch had no effect");
        host_close(&hd0); host_close(&hd1);
        printf("ok    MIDI CA-031 CC 88 & CC 115 (P_DL_SW)\n");
    }

    /* 5. state:interface save/restore round-trip */
    {
        state_store_t st1, st2;
        memset(&st1, 0, sizeof(st1));
        memset(&st2, 0, sizeof(st2));
        st1.utab = &ut;
        st2.utab = &ut;

        host_inst_t ha, hb, hc, hd;
        float ba[120 * BLOCK], bb[120 * BLOCK], bc[120 * BLOCK], bd[120 * BLOCK];
        host_open(&ha, desc, 44100.0, features);
        seq_clear(&ha.midi_buf, urid_seq);
        ha.ctrl[p_preset] = 4.0f;
        ha.ctrl[p_rev_mix] = 95.0f;
        ha.ctrl[p_delay_sw] = 1.0f;
        ha.ctrl[p_delay_mix] = 75.0f;
        render_blocks(&ha, 8u, NULL, NULL, urid_seq);

        LV2_State_Status sret = state_iface->save(ha.inst, host_store, &st1,
                                                  LV2_STATE_IS_POD | LV2_STATE_IS_PORTABLE, features);
        ASSERT_TRUE(sret == LV2_STATE_SUCCESS && st1.count == 1u, "state save failed");
        ASSERT_TRUE(st1.entries[0].key == urid_state && st1.entries[0].type == urid_str,
                    "unexpected state property key/type");
        ASSERT_TRUE((st1.entries[0].flags & (LV2_STATE_IS_POD | LV2_STATE_IS_PORTABLE)) ==
                    (LV2_STATE_IS_POD | LV2_STATE_IS_PORTABLE), "unexpected state flags");
        ASSERT_TRUE(strstr((const char *)st1.entries[0].data, "\"v\":\"1\"") != NULL,
                    "saved state JSON missing v:1");

        /* Restore on fresh instances hb (default ctrl[]), hc (default ctrl[], tweaked later),
         * and hd (scrambled ctrl[] before restore) to prove stale ctrl[] never overwrites restored state */
        host_open(&hb, desc, 44100.0, features);
        host_open(&hc, desc, 44100.0, features);
        host_open(&hd, desc, 44100.0, features);
        hd.ctrl[p_type] = 3.0f;
        hd.ctrl[p_rev_mix] = 0.0f;
        hd.ctrl[p_delay_sw] = 0.0f;
        hd.ctrl[p_tone] = 10.0f;
        seq_clear(&hb.midi_buf, urid_seq);
        seq_clear(&hc.midi_buf, urid_seq);
        seq_clear(&hd.midi_buf, urid_seq);
        ASSERT_TRUE(state_iface->restore(hb.inst, host_retrieve, &st1, 0u, features) == LV2_STATE_SUCCESS,
                    "state restore hb failed");
        ASSERT_TRUE(state_iface->restore(hc.inst, host_retrieve, &st1, 0u, features) == LV2_STATE_SUCCESS,
                    "state restore hc failed");
        ASSERT_TRUE(state_iface->restore(hd.inst, host_retrieve, &st1, 0u, features) == LV2_STATE_SUCCESS,
                    "state restore hd failed");

        /* Immediate re-save before run must be byte-identical */
        ASSERT_TRUE(state_iface->save(hb.inst, host_store, &st2,
                                      LV2_STATE_IS_POD | LV2_STATE_IS_PORTABLE, features) == LV2_STATE_SUCCESS,
                    "re-save before run failed");
        ASSERT_TRUE(st2.entries[0].size == st1.entries[0].size &&
                    memcmp(st2.entries[0].data, st1.entries[0].data, st1.entries[0].size) == 0,
                    "re-saved state before run not byte-identical");

        render_blocks(&hb, 4u, NULL, NULL, urid_seq);
        render_blocks(&hc, 4u, NULL, NULL, urid_seq);
        render_blocks(&hd, 4u, NULL, NULL, urid_seq);

        /* Re-save after run on both hb & hd (scrambled ctrl[]) must still be byte-identical to st1 */
        ASSERT_TRUE(state_iface->save(hb.inst, host_store, &st2,
                                      LV2_STATE_IS_POD | LV2_STATE_IS_PORTABLE, features) == LV2_STATE_SUCCESS,
                    "re-save hb after run failed");
        ASSERT_TRUE(st2.entries[0].size == st1.entries[0].size &&
                    memcmp(st2.entries[0].data, st1.entries[0].data, st1.entries[0].size) == 0,
                    "re-saved hb state after run not byte-identical");
        ASSERT_TRUE(state_iface->save(hd.inst, host_store, &st2,
                                      LV2_STATE_IS_POD | LV2_STATE_IS_PORTABLE, features) == LV2_STATE_SUCCESS,
                    "re-save hd after run failed");
        ASSERT_TRUE(st2.entries[0].size == st1.entries[0].size &&
                    memcmp(st2.entries[0].data, st1.entries[0].data, st1.entries[0].size) == 0,
                    "re-saved hd state after run not byte-identical");

        /* Restored instances hb & hd match closely (allowing tiny LFO/reverb phase drift across reused slots) */
        seq_add_midi(&hb.midi_buf, urid_midi, 0, 0x90, 60, 100, 3u);
        seq_add_midi(&hd.midi_buf, urid_midi, 0, 0x90, 60, 100, 3u);
        hc.ctrl[p_tone] = 10.0f; /* tweak after restore */
        seq_add_midi(&hc.midi_buf, urid_midi, 0, 0x90, 60, 100, 3u);
        render_blocks(&hb, 120u, bb, NULL, urid_seq);
        render_blocks(&hc, 120u, bc, NULL, urid_seq);
        render_blocks(&hd, 120u, bd, NULL, urid_seq);
        ASSERT_TRUE(buf_max_diff(bb, bd, 120u * BLOCK) < 0.005f, "restored audio differs across stale ctrl[]");
        ASSERT_TRUE(buf_max_diff(bb, bc, 120u * BLOCK) > 0.005f, "post-restore control tweak ignored");

        /* Compare against an un-restored F01 baseline (ba): restored audio carries the saved preset+FX */
        host_close(&ha);
        host_open(&ha, desc, 44100.0, features);
        seq_clear(&ha.midi_buf, urid_seq);
        render_blocks(&ha, 4u, NULL, NULL, urid_seq);
        seq_add_midi(&ha.midi_buf, urid_midi, 0, 0x90, 60, 100, 3u);
        render_blocks(&ha, 120u, ba, NULL, urid_seq);
        ASSERT_TRUE(buf_max_diff(ba, bb, 120u * BLOCK) > 0.02f, "restored audio matched un-restored F01");

        host_close(&ha); host_close(&hb); host_close(&hc); host_close(&hd);
        state_store_free(&st1);
        state_store_free(&st2);
        printf("ok    state:interface save/restore round-trip\n");
    }

    /* 6. Host tempo sync via time:Position */
    {
        static const float bpms[2] = { 100.0f, 150.0f };
        for (int k = 0; k < 2; k++) {
            host_inst_t h;
            const uint32_t total_blocks = 220u; /* ~1.28 s */
            float cap[220u * BLOCK];
            host_open(&h, desc, 44100.0, features);
            seq_clear(&h.midi_buf, urid_seq);
            h.ctrl[p_delay_sw] = 1.0f;   /* DIG */
            h.ctrl[p_delay_mix] = 80.0f;
            h.ctrl[p_delay_fdbk] = 0.0f;
            h.ctrl[p_delay_sync] = 9.0f; /* 1/4 */
            h.ctrl[p_rev_mix] = 0.0f;
            h.ctrl[p_comp_sw] = 0.0f;
            seq_add_bpm(&h.midi_buf, &ut, 0, bpms[k]);
            render_blocks(&h, 10u, NULL, NULL, urid_seq);

            seq_add_midi(&h.midi_buf, urid_midi, 0, 0x90, 72, 127, 3u);
            render_blocks(&h, 6u, cap, NULL, urid_seq);
            seq_add_midi(&h.midi_buf, urid_midi, 0, 0x80, 72, 0, 3u);
            render_blocks(&h, total_blocks - 6u, cap + 6u * BLOCK, NULL, urid_seq);

            /* 1-ms envelope energy */
            uint32_t total_samples = total_blocks * BLOCK;
            uint32_t n_ms = total_samples / 44u;
            float env_max = 0.0f;
            uint32_t on_ms = 0u;
            for (uint32_t m = 0; m < n_ms; m++) {
                float e = 0.0f;
                for (uint32_t s = 0; s < 44u; s++)
                    e += fabsf(cap[m * 44u + s]);
                if (e > env_max) env_max = e;
            }
            for (uint32_t m = 0; m < n_ms; m++) {
                float e = 0.0f;
                for (uint32_t s = 0; s < 44u; s++)
                    e += fabsf(cap[m * 44u + s]);
                if (e > 0.2f * env_max) { on_ms = m; break; }
            }
            uint32_t want = (uint32_t)lroundf(60000.0f / bpms[k]);
            uint32_t m0 = on_ms + (want * 3u) / 4u;
            uint32_t m1 = on_ms + (want * 7u) / 5u;
            if (m1 > n_ms) m1 = n_ms;
            float seg_max = 0.0f;
            uint32_t echo_ms = 0u;
            for (uint32_t m = m0; m < m1; m++) {
                float e = 0.0f;
                for (uint32_t s = 0; s < 44u; s++)
                    e += fabsf(cap[m * 44u + s]);
                if (e > seg_max) seg_max = e;
            }
            ASSERT_TRUE(seg_max > 0.01f, "echo energy missing");
            for (uint32_t m = m0; m < m1; m++) {
                float e = 0.0f;
                for (uint32_t s = 0; s < 44u; s++)
                    e += fabsf(cap[m * 44u + s]);
                if (e > 0.25f * seg_max) { echo_ms = m; break; }
            }
            int diff_ms = (int)(echo_ms - on_ms) - (int)want;
            ASSERT_TRUE(abs(diff_ms) <= 25, "time:Position tempo echo lag out of tolerance");
            host_close(&h);
        }
        printf("ok    time:Position host tempo sync (100 & 150 BPM)\n");
    }

    /* 7. Multi-instance slot management & overflow silence */
    {
        host_inst_t slots[5];
        for (int i = 0; i < 5; i++) {
            host_open(&slots[i], desc, 44100.0, features);
            seq_clear(&slots[i].midi_buf, urid_seq);
            seq_add_midi(&slots[i].midi_buf, urid_midi, 0, 0x90, (uint8_t)(60 + i), 110, 3u);
            float cap[20 * BLOCK];
            render_blocks(&slots[i], 20u, cap, NULL, urid_seq);
            float pk = buf_peak(cap, 20u * BLOCK);
            if (i < 4)
                ASSERT_TRUE(pk > 0.02f, "active slot 0..3 silent");
            else
                ASSERT_TRUE(pk == 0.0f, "5th overflow slot expected silent");
        }
        host_close(&slots[4]);
        host_close(&slots[0]);

        host_inst_t reused;
        float cap_r[20 * BLOCK];
        host_open(&reused, desc, 44100.0, features);
        seq_clear(&reused.midi_buf, urid_seq);
        seq_add_midi(&reused.midi_buf, urid_midi, 0, 0x90, 62, 110, 3u);
        render_blocks(&reused, 20u, cap_r, NULL, urid_seq);
        ASSERT_TRUE(buf_peak(cap_r, 20u * BLOCK) > 0.02f, "reused slot silent");

        host_close(&reused);
        for (int i = 1; i < 4; i++)
            host_close(&slots[i]);
        printf("ok    multi-instance slot allocation & reuse\n");
    }

    for (uint32_t i = 0; i < ut.count; i++)
        free(ut.uris[i]);
    dlclose(dl);
    printf("ALL LV2 HOST TESTS PASSED\n");
    return 0;
}
