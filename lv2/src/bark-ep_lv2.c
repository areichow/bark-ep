/* SPDX-License-Identifier: GPL-3.0-only */
/* Headless LV2 instrument wrapper for Bark EP (docs/LV2.md).
 *
 * Reuses the shared plugin engine bridge (plugin/src/bridge.c over slots of plugin/src/engine_unit.c) without
 * any X11, OpenGL, or GUI dependencies. Every synth/effect/performance parameter in plugin/gen/params_map.h
 * is exposed as a standard LV2 ControlPort alongside Atom Sequence MIDI + time:Position input, stereo audio
 * output, and LV2 state:interface persistence for embedded LVGL and standard Linux LV2 hosts.
 */
#include <fenv.h>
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

#include "bridge.h"

#define BARK_LV2_URI       "https://github.com/areichow/bark-ep#lv2"
#define BARK_LV2_STATE_URI "https://github.com/areichow/bark-ep#state"

enum {
    PORT_MIDI_IN     = 0,
    PORT_AUDIO_OUT_L = 1,
    PORT_AUDIO_OUT_R = 2,
    PORT_CTRL_BASE   = 3,
    PORT_COUNT       = PORT_CTRL_BASE + (int)FRP_NPARAM,
};

#define PRESET_PARAM_IDX (FRP_NPARAM_APP + 1u) /* FRP_ID_PRESET (0x10002) */

typedef struct {
    LV2_URID atom_Blank;
    LV2_URID atom_Object;
    LV2_URID atom_Float;
    LV2_URID atom_Double;
    LV2_URID atom_String;
    LV2_URID midi_Event;
    LV2_URID time_Position;
    LV2_URID time_beatsPerMinute;
    LV2_URID bark_state;
} bark_uris_t;

typedef struct {
    frp_inst_t *in;
    double sample_rate;
    int activated;
    int played;
    int sync_ctrl_from_host;
    uint32_t tempo_bpm10;

    const LV2_Atom_Sequence *midi_in;
    float *out_l;
    float *out_r;
    const float *ctrl[FRP_NPARAM];
    int last_val[FRP_NPARAM];

    bark_uris_t uris;
    char pending_state[FRP_STATE_MAX];
    uint32_t pending_rev;
} bark_lv2_t;

static int ctrl_to_engine(uint32_t idx, float raw)
{
    const frp_param_t *d = &FRP_PARAMS[idx];
    if (d->id == FRP_ID_TUNE) {
        if (!isfinite(raw))
            return 50;
        long c = lroundf(raw);
        if (c < -50) c = -50;
        if (c > 50) c = 50;
        return (int)(c + 50);
    }
    if (d->id == FRP_ID_BKVEL) {
        if (!isfinite(raw))
            return 64;
        long c = lroundf(raw);
        if (c < -64) c = -64;
        if (c > 64) c = 64;
        return (int)(c + 64);
    }
    if (!isfinite(raw))
        return (int)d->def;
    long v = lroundf(raw);
    if (v < 0) v = 0;
    if (v > (long)d->hi) v = (long)d->hi;
    return (int)v;
}

static const void *find_feature(const LV2_Feature *const *features, const char *uri)
{
    if (!features)
        return NULL;
    for (const LV2_Feature *const *f = features; *f; f++) {
        if ((*f)->URI && strcmp((*f)->URI, uri) == 0)
            return (*f)->data;
    }
    return NULL;
}

static LV2_Handle bark_instantiate(const LV2_Descriptor *descriptor,
                                   double sample_rate,
                                   const char *bundle_path,
                                   const LV2_Feature *const *features)
{
    (void)descriptor;
    (void)bundle_path;

    const LV2_URID_Map *map = (const LV2_URID_Map *)find_feature(features, LV2_URID__map);
    if (!map || !map->map)
        return NULL;
    if (!(sample_rate >= 1000.0 && sample_rate <= 1536000.0))
        return NULL;

    bark_lv2_t *self = (bark_lv2_t *)calloc(1, sizeof(*self));
    if (!self)
        return NULL;

    self->sample_rate = sample_rate;
    self->uris.atom_Blank          = map->map(map->handle, LV2_ATOM__Blank);
    self->uris.atom_Object         = map->map(map->handle, LV2_ATOM__Object);
    self->uris.atom_Float          = map->map(map->handle, LV2_ATOM__Float);
    self->uris.atom_Double         = map->map(map->handle, LV2_ATOM__Double);
    self->uris.atom_String         = map->map(map->handle, LV2_ATOM__String);
    self->uris.midi_Event          = map->map(map->handle, LV2_MIDI__MidiEvent);
    self->uris.time_Position       = map->map(map->handle, LV2_TIME__Position);
    self->uris.time_beatsPerMinute = map->map(map->handle, LV2_TIME__beatsPerMinute);
    self->uris.bark_state          = map->map(map->handle, BARK_LV2_STATE_URI);

    self->in = frp_inst_new();
    if (!self->in) {
        free(self);
        return NULL;
    }

    for (uint32_t i = 0; i < FRP_NPARAM; i++) {
        double cur = FRP_PARAMS[i].def;
        (void)frp_inst_get(self->in, FRP_PARAMS[i].id, &cur);
        self->last_val[i] = (int)lround(cur);
    }

    return (LV2_Handle)self;
}

static void bark_connect_port(LV2_Handle instance, uint32_t port, void *data_location)
{
    bark_lv2_t *self = (bark_lv2_t *)instance;
    if (!self)
        return;
    if (port == PORT_MIDI_IN)
        self->midi_in = (const LV2_Atom_Sequence *)data_location;
    else if (port == PORT_AUDIO_OUT_L)
        self->out_l = (float *)data_location;
    else if (port == PORT_AUDIO_OUT_R)
        self->out_r = (float *)data_location;
    else if (port >= PORT_CTRL_BASE && port < PORT_COUNT)
        self->ctrl[port - PORT_CTRL_BASE] = (const float *)data_location;
}

static void bark_activate(LV2_Handle instance)
{
    bark_lv2_t *self = (bark_lv2_t *)instance;
    if (!self || !self->in)
        return;
    if (self->activated)
        frp_inst_deactivate(self->in);
    if (frp_inst_activate(self->in, self->sample_rate) == 0) {
        if (self->played)
            frp_inst_reset(self->in);
        self->activated = 1;
    }
}

static void bark_deactivate(LV2_Handle instance)
{
    bark_lv2_t *self = (bark_lv2_t *)instance;
    if (!self || !self->in)
        return;
    if (self->activated) {
        frp_inst_deactivate(self->in);
        self->activated = 0;
    }
}

static void bark_cleanup(LV2_Handle instance)
{
    bark_lv2_t *self = (bark_lv2_t *)instance;
    if (!self)
        return;
    bark_deactivate(instance);
    if (self->in)
        frp_inst_free(self->in);
    free(self);
}

static void apply_control_ports(bark_lv2_t *self)
{
    if (self->sync_ctrl_from_host) {
        for (uint32_t i = 0; i < FRP_NPARAM; i++) {
            if (self->ctrl[i])
                self->last_val[i] = ctrl_to_engine(i, *self->ctrl[i]);
        }
        self->sync_ctrl_from_host = 0;
        return;
    }

    /* Apply PRESET first so any parameter tweaks in the same block override the preset cleanly. */
    if (PRESET_PARAM_IDX < FRP_NPARAM && self->ctrl[PRESET_PARAM_IDX]) {
        int pv = ctrl_to_engine(PRESET_PARAM_IDX, *self->ctrl[PRESET_PARAM_IDX]);
        if (pv != self->last_val[PRESET_PARAM_IDX]) {
            self->last_val[PRESET_PARAM_IDX] = pv;
            frp_inst_param(self->in, 0u, FRP_ID_PRESET, (double)pv);
        }
    }

    for (uint32_t i = 0; i < FRP_NPARAM; i++) {
        if (i == PRESET_PARAM_IDX || !self->ctrl[i])
            continue;
        int v = ctrl_to_engine(i, *self->ctrl[i]);
        if (v != self->last_val[i]) {
            self->last_val[i] = v;
            frp_inst_param(self->in, 0u, FRP_PARAMS[i].id, (double)v);
        }
    }
}

static void process_atom_events(bark_lv2_t *self, uint32_t sample_count)
{
    if (!self->midi_in || self->midi_in->atom.size < sizeof(LV2_Atom_Sequence_Body))
        return;

    LV2_ATOM_SEQUENCE_FOREACH(self->midi_in, ev) {
        uint32_t frame = 0u;
        if (ev->time.frames > 0) {
            frame = (uint32_t)ev->time.frames;
            if (frame >= sample_count)
                frame = sample_count - 1u;
        }

        if (ev->body.type == self->uris.midi_Event) {
            if (ev->body.size >= 1u) {
                const uint8_t *m = (const uint8_t *)(ev + 1);
                uint8_t d1 = ev->body.size > 1u ? m[1] : 0u;
                uint8_t d2 = ev->body.size > 2u ? m[2] : 0u;
                frp_inst_midi(self->in, frame, m[0], d1, d2);
            }
        } else if (ev->body.type == self->uris.atom_Object || ev->body.type == self->uris.atom_Blank) {
            const LV2_Atom_Object *obj = (const LV2_Atom_Object *)&ev->body;
            if (obj->body.otype == self->uris.time_Position &&
                obj->atom.size >= sizeof(LV2_Atom_Object_Body)) {
                const LV2_Atom *bpm = NULL;
                lv2_atom_object_get(obj, self->uris.time_beatsPerMinute, &bpm, (uint32_t)0);
                if (bpm) {
                    double b = 0.0;
                    int ok = 0;
                    if (bpm->type == self->uris.atom_Float && bpm->size == sizeof(float)) {
                        float bf = 0.0f;
                        memcpy(&bf, LV2_ATOM_BODY_CONST(bpm), sizeof(bf));
                        b = (double)bf;
                        ok = 1;
                    } else if (bpm->type == self->uris.atom_Double && bpm->size == sizeof(double)) {
                        memcpy(&b, LV2_ATOM_BODY_CONST(bpm), sizeof(b));
                        ok = 1;
                    }
                    if (ok && isfinite(b) && b >= 20.0 && b <= 400.0)
                        self->tempo_bpm10 = (uint32_t)lround(b * 10.0);
                }
            }
        }
    }
}

static void bark_run(LV2_Handle instance, uint32_t sample_count)
{
    bark_lv2_t *self = (bark_lv2_t *)instance;
    if (!self || !self->in || sample_count == 0u)
        return;

    if (!self->activated) {
        bark_activate(instance);
        if (!self->activated)
            return;
    }
    self->played = 1;

    apply_control_ports(self);
    process_atom_events(self, sample_count);

    fenv_t fe;
    fegetenv(&fe);
    fesetenv(FE_DFL_ENV);
    if (self->out_l && self->out_r) {
        frp_inst_render(self->in, self->out_l, self->out_r, sample_count, self->tempo_bpm10);
    } else {
        uint32_t off = 0u;
        float sl[256], sr[256];
        while (off < sample_count) {
            uint32_t c = sample_count - off;
            if (c > 256u) c = 256u;
            frp_inst_render(self->in, sl, sr, c, self->tempo_bpm10);
            if (self->out_l)
                memcpy(self->out_l + off, sl, c * sizeof(float));
            if (self->out_r)
                memcpy(self->out_r + off, sr, c * sizeof(float));
            off += c;
        }
    }
    fesetenv(&fe);
}

static LV2_State_Status bark_state_save(LV2_Handle instance,
                                        LV2_State_Store_Function store,
                                        LV2_State_Handle handle,
                                        uint32_t flags,
                                        const LV2_Feature *const *features)
{
    (void)flags;
    (void)features;
    bark_lv2_t *self = (bark_lv2_t *)instance;
    if (!self || !self->in || !store)
        return LV2_STATE_ERR_UNKNOWN;

    if (self->pending_state[0] && frp_inst_rev(self->in) == self->pending_rev) {
        size_t n = strlen(self->pending_state) + 1u;
        return store(handle, self->uris.bark_state, self->pending_state, n,
                     self->uris.atom_String, LV2_STATE_IS_POD | LV2_STATE_IS_PORTABLE);
    }

    self->pending_state[0] = 0;
    char buf[FRP_STATE_MAX];
    int len = frp_inst_state_get(self->in, buf, (int)sizeof(buf));
    if (len <= 0 || len >= (int)sizeof(buf))
        return LV2_STATE_ERR_UNKNOWN;
    buf[len] = 0;

    return store(handle, self->uris.bark_state, buf, (size_t)len + 1u,
                 self->uris.atom_String, LV2_STATE_IS_POD | LV2_STATE_IS_PORTABLE);
}

static LV2_State_Status bark_state_restore(LV2_Handle instance,
                                           LV2_State_Retrieve_Function retrieve,
                                           LV2_State_Handle handle,
                                           uint32_t flags,
                                           const LV2_Feature *const *features)
{
    (void)flags;
    (void)features;
    bark_lv2_t *self = (bark_lv2_t *)instance;
    if (!self || !self->in || !retrieve)
        return LV2_STATE_ERR_UNKNOWN;

    size_t size = 0;
    uint32_t type = 0;
    uint32_t rflags = 0;
    const void *val = retrieve(handle, self->uris.bark_state, &size, &type, &rflags);
    if (!val || size == 0u)
        return LV2_STATE_SUCCESS;
    if (type != self->uris.atom_String)
        return LV2_STATE_ERR_BAD_TYPE;
    if (size >= (size_t)FRP_STATE_MAX * 2u)
        return LV2_STATE_ERR_NO_SPACE;

    char json[FRP_STATE_MAX * 2];
    memcpy(json, val, size);
    json[size] = 0;

    uint32_t rev = frp_inst_rev(self->in);
    if (frp_inst_state_set(self->in, json) != 0)
        return LV2_STATE_ERR_UNKNOWN;

    size_t slen = strlen(json);
    if (slen < sizeof(self->pending_state)) {
        memcpy(self->pending_state, json, slen + 1u);
        self->pending_rev = rev;
    } else {
        self->pending_state[0] = 0;
    }
    self->sync_ctrl_from_host = 1;
    return LV2_STATE_SUCCESS;
}

static const LV2_State_Interface bark_state_interface = {
    .save    = bark_state_save,
    .restore = bark_state_restore,
};

static const void *bark_extension_data(const char *uri)
{
    if (uri && strcmp(uri, LV2_STATE__interface) == 0)
        return &bark_state_interface;
    return NULL;
}

static const LV2_Descriptor bark_descriptor = {
    .URI            = BARK_LV2_URI,
    .instantiate    = bark_instantiate,
    .connect_port   = bark_connect_port,
    .activate       = bark_activate,
    .run            = bark_run,
    .deactivate     = bark_deactivate,
    .cleanup        = bark_cleanup,
    .extension_data = bark_extension_data,
};

LV2_SYMBOL_EXPORT const LV2_Descriptor *lv2_descriptor(uint32_t index)
{
    return index == 0u ? &bark_descriptor : NULL;
}
