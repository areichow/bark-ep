/* SPDX-License-Identifier: GPL-3.0-only */
/* Felucca-compatible MIDI SysEx full backup & restore (F0 7D 46 4C <cmd> ... F7):
 *   cmd  1 (0x01): ED_INFO     - version, engines, backup capability (42 01 03)
 *   cmd 65 (0x41): BACKUP_LIST - 13-object manifest (ids 0,1,2,6 populated; rest empty)
 *   cmd 66 (0x42): BACKUP_GET  - read 7-bit packed chunks with staleness verification
 *   cmd 67 (0x43): BACKUP_PUT  - stage into st_rec / (bk_sq_h + sq_ev), validate & commit
 * Zero .pool usage; all functions FR_COLD. */
#include "fr_cold.h"

#define BK_NOBJ 13u
#define BK_SQ_MAX_LOOP (16u * 4u * SQ_PPQ)
static const uint8_t BK_IDS[BK_NOBJ] = {0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 32, 33, 34};

static settings_t bk_run;
static sq_hdr_t bk_sq_h;
static uint32_t bk_sz[BK_NOBJ], bk_crc[BK_NOBJ];
static uint32_t bk_put_sz, bk_put_crc, bk_put_pos, bk_put_t;
static uint8_t bk_listed, bk_put_id = 0xFFu;

FR_COLD static void bk_usb_reset(void)
{
    bk_listed = 0;
    bk_put_id = 0xFFu;
}

FR_COLD static uint32_t bk_crc_add(uint32_t c, const uint8_t *p, uint32_t n)
{
    uint32_t i, b;
    for (i = 0; i < n; i++) {
        c ^= p[i];
        for (b = 0; b < 8u; b++)
            c = (c >> 1) ^ (0xEDB88320u & (0u - (c & 1u)));
    }
    return c;
}

FR_COLD static void bk_u32(uint8_t *o, uint32_t v)
{
    o[0] = (uint8_t)(v & 127u);
    o[1] = (uint8_t)((v >> 7) & 127u);
    o[2] = (uint8_t)((v >> 14) & 127u);
    o[3] = (uint8_t)((v >> 21) & 127u);
    o[4] = (uint8_t)((v >> 28) & 15u);
}

FR_COLD static int bk_r32(const uint8_t *p, uint32_t *v)
{
    if (p[4] > 15u) return -1;
    *v = (uint32_t)p[0] | ((uint32_t)p[1] << 7) | ((uint32_t)p[2] << 14) |
         ((uint32_t)p[3] << 21) | ((uint32_t)p[4] << 28);
    return 0;
}

FR_COLD static uint32_t bk_pack7(const uint8_t *in, uint32_t n, uint8_t *out)
{
    uint32_t w = 0, i;
    while (n) {
        uint32_t k = n > 7u ? 7u : n, hi = 0;
        for (i = 0; i < k; i++) hi |= (uint32_t)(in[i] >> 7) << i;
        out[w++] = (uint8_t)hi;
        for (i = 0; i < k; i++) out[w++] = (uint8_t)(in[i] & 127u);
        in += k;
        n -= k;
    }
    return w;
}

FR_COLD static int32_t bk_unpack7(const uint8_t *in, uint32_t in_len, uint8_t *out, uint32_t cap)
{
    uint32_t r = 0, w = 0, i;
    if (in_len == 0u || (in_len & 7u) == 1u) return -1;
    while (r < in_len) {
        uint32_t rem = in_len - r;
        uint32_t m = rem >= 8u ? 7u : rem - 1u;
        uint32_t hi = in[r++];
        if (m == 0u || (hi >> m) != 0u || w + m > cap) return -1;
        for (i = 0; i < m; i++)
            out[w++] = (uint8_t)((in[r++] & 127u) | (((hi >> i) & 1u) << 7));
    }
    return (int32_t)w;
}

FR_COLD static void bk_flush_saves(void)
{
    while (seq_save_busy()) seq_save_poll();
    while (set_saving && settings_save_poll() == 1) ;
    set_saving = 0;
}

FR_COLD static void bk_stop_transport(void)
{
    if (seq_play) seq_stop();
    if (seq_rec) seq_rec = 0;
    sq_all_off();
}

FR_COLD static void bk_sq_make_hdr(sq_hdr_t *h)
{
    h->magic = SQ_MAGIC;
    h->seq = sq_flash_seq;
    h->n = sq_n;
    h->crc = crc32((const uint8_t *)sq_ev, sq_n * (uint32_t)sizeof(sq_ev_t));
}

FR_COLD static void bk_obj_meta(uint8_t id, uint32_t *sz, uint32_t *crc)
{
    *sz = 0u;
    *crc = 0u;
    if (id == 0u) {
        *sz = (uint32_t)sizeof(settings_t);
        *crc = crc32((const uint8_t *)&bk_run, *sz);
    } else if (id == 1u) {
        *sz = (uint32_t)sizeof(settings_t);
        *crc = crc32((const uint8_t *)&set_pend, *sz);
    } else if (id == 2u) {
        if (sq_n > 0u && sq_n <= SQ_MAXEV) {
            sq_hdr_t h;
            uint32_t c = 0xFFFFFFFFu, evb = sq_n * (uint32_t)sizeof(sq_ev_t);
            bk_sq_make_hdr(&h);
            c = bk_crc_add(c, (const uint8_t *)&h, (uint32_t)sizeof h);
            c = bk_crc_add(c, (const uint8_t *)sq_ev, evb);
            *sz = (uint32_t)sizeof h + evb;
            *crc = ~c;
        }
    } else if (id == 6u) {
        uint32_t i, any = 0;
        for (i = 0; i < PR_NU; i++) if (pr_user[i].used) { any = 1u; break; }
        if (any) {
            *sz = (uint32_t)sizeof pr_user;
            *crc = crc32((const uint8_t *)pr_user, *sz);
        }
    }
}

FR_COLD static int bk_find_idx(uint8_t id)
{
    uint32_t i;
    for (i = 0; i < BK_NOBJ; i++)
        if (BK_IDS[i] == id) return (int)i;
    return -1;
}

FR_COLD static void bk_send_frame(const uint8_t *payload, uint32_t plen)
{
    uint8_t tx[336];
    if (plen + 5u > (uint32_t)sizeof tx) return;
    tx[0] = 0xF0u;
    tx[1] = 0x7Du;
    tx[2] = 0x46u;
    tx[3] = 0x4Cu;
    if (plen) memcpy(tx + 4, payload, plen);
    tx[4u + plen] = 0xF7u;
    (void)ota_wire_send(tx, plen + 5u);
}

FR_COLD static void bk_cmd_info(uint32_t arg_len)
{
    uint8_t buf[96];
    uint32_t w = 0, i;
    const char *ver = APP_VER;
    static const char *const ENG[3] = {"RHODES", "VIBES", "MARIMBA"};
    if (arg_len != 0u) return;
    buf[w++] = 0x01u;
    for (i = 0; i < 24u && ver[i]; i++) buf[w++] = (uint8_t)(ver[i] & 127u);
    buf[w++] = 0u;
    buf[w++] = 3u;                   /* NENGINES */
    buf[w++] = (uint8_t)P_COUNT;     /* 80 */
    buf[w++] = 0u;                   /* G_COUNT */
    buf[w++] = 64u;                  /* NSTEP */
    buf[w++] = 0u;                   /* P_E0 */
    for (i = 0; i < 3u; i++) {
        const char *s = ENG[i];
        while (*s) buf[w++] = (uint8_t)(*s++ & 127u);
        buf[w++] = 0u;
    }
    buf[w++] = 0x42u;                /* 'B' full backup capability */
    buf[w++] = 0x01u;
    buf[w++] = 0x03u;                /* bit 0 read + bit 1 restore */
    bk_send_frame(buf, w);
}

FR_COLD static void bk_cmd_list(uint32_t arg_len)
{
    uint8_t buf[160];
    uint32_t i, w = 0;
    if (arg_len != 0u) {
        buf[0] = 0x41u; buf[1] = 1u; buf[2] = 1u; buf[3] = 0u;
        bk_send_frame(buf, 4u);
        return;
    }
    bk_put_id = 0xFFu;
    bk_stop_transport();
    bk_flush_saves();
    bk_run = set;
    bk_run.bpm10 = tempo_bpm10();
    settings_record(&set_pend);
    buf[w++] = 0x41u;
    buf[w++] = 1u;                   /* version */
    buf[w++] = 0u;                   /* rc = 0 */
    buf[w++] = (uint8_t)BK_NOBJ;     /* count = 13 */
    for (i = 0; i < BK_NOBJ; i++) {
        bk_obj_meta(BK_IDS[i], &bk_sz[i], &bk_crc[i]);
        buf[w++] = BK_IDS[i];
        bk_u32(buf + w, bk_sz[i]); w += 5u;
        bk_u32(buf + w, bk_crc[i]); w += 5u;
    }
    bk_listed = 1u;
    bk_send_frame(buf, w);
}

FR_COLD static void bk_get_err(uint8_t id, uint8_t rc, uint32_t off)
{
    uint8_t buf[12];
    buf[0] = 0x42u;
    buf[1] = id;
    buf[2] = rc;
    bk_u32(buf + 3, off);
    buf[8] = 0u;
    buf[9] = 0u;
    bk_send_frame(buf, 10u);
}

FR_COLD static void bk_cmd_get(const uint8_t *args, uint32_t arg_len)
{
    uint32_t off = 0, cnt, cur_sz, cur_crc, pw, i;
    uint8_t id, raw[256], buf[320];
    int idx;
    if (arg_len == 0u) { bk_get_err(127u, 1u, 0u); return; }
    id = args[0];
    if (!bk_listed) { bk_get_err(id, 5u, 0u); return; }
    if (seq_play) { bk_get_err(id, 3u, 0u); return; }
    if (arg_len != 8u || bk_r32(args + 1, &off) < 0) { bk_get_err(id, 1u, 0u); return; }
    cnt = (uint32_t)args[6] | ((uint32_t)args[7] << 7);
    idx = bk_find_idx(id);
    if (idx < 0 || bk_sz[idx] == 0u || cnt == 0u || cnt > 256u || off > bk_sz[idx] || cnt > bk_sz[idx] - off) {
        bk_get_err(id, 1u, off);
        return;
    }
    bk_obj_meta(id, &cur_sz, &cur_crc);
    if (cur_sz != bk_sz[idx] || cur_crc != bk_crc[idx]) {
        bk_listed = 0u;
        bk_get_err(id, 5u, off);
        return;
    }
    if (id == 0u) {
        memcpy(raw, (const uint8_t *)&bk_run + off, cnt);
    } else if (id == 1u) {
        memcpy(raw, (const uint8_t *)&set_pend + off, cnt);
    } else if (id == 2u) {
        sq_hdr_t h;
        const uint8_t *hp = (const uint8_t *)&h;
        const uint8_t *ep = (const uint8_t *)sq_ev;
        bk_sq_make_hdr(&h);
        for (i = 0; i < cnt; i++) {
            uint32_t p = off + i;
            raw[i] = p < (uint32_t)sizeof h ? hp[p] : ep[p - (uint32_t)sizeof h];
        }
    } else if (id == 6u) {
        memcpy(raw, (const uint8_t *)pr_user + off, cnt);
    }
    buf[0] = 0x42u;
    buf[1] = id;
    buf[2] = 0u;
    bk_u32(buf + 3, off);
    buf[8] = (uint8_t)(cnt & 127u);
    buf[9] = (uint8_t)(cnt >> 7);
    pw = bk_pack7(raw, cnt, buf + 10);
    bk_send_frame(buf, 10u + pw);
}

FR_COLD static void bk_put_reply(uint8_t op, uint8_t id, uint8_t rc)
{
    uint8_t buf[4];
    buf[0] = 0x43u;
    buf[1] = op;
    buf[2] = id;
    buf[3] = rc;
    bk_send_frame(buf, 4u);
}

FR_COLD static void bk_apply_settings(const settings_t *s)
{
    uint32_t i;
    set = *s;
    params_sanitize();
    kv_apply();
    arp_sanitize();
    chord_sanitize();
    seq_sanitize();
    if (set.usb_fixed > 1u) set.usb_fixed = 0;
    if (set.palette >= COLOR_N) set.palette = 0;
    if (set.dim >= DIM_N) set.dim = 0;
    if (set.leds > 4u) set.leds = 0;
    if (set.play_off > 1u) set.play_off = 0;
    usb_pre_master = set.usb_fixed;
    uart_midi_on = !set.trs_off;
    dim_apply();
    tempo_set10(set.bpm10);
    for (i = 0; i < P_COUNT; i++) param_apply(i);
    fx_pend_flush();
    rev_relatch();
    tempo_sync_publish();
    ui_draw_page_change();
}

FR_COLD static int bk_settings_valid(const uint8_t *raw)
{
    const settings_t *s = (const settings_t *)raw;
    if (s->ver != 1u && s->ver != SET_VER) return 0;
    return 1;
}

FR_COLD static void bk_cmd_put(const uint8_t *args, uint32_t arg_len)
{
    uint8_t op, id;
    if (bk_put_id != 0xFFu && (uint32_t)(fm1_ms - bk_put_t) > 15000u)
        bk_put_id = 0xFFu;
    if (arg_len < 1u) { bk_put_reply(127u, 127u, 1u); return; }
    op = args[0];
    if (arg_len < 2u) { bk_put_reply(op, 127u, 1u); return; }
    id = args[1];

    if (op == 0u) {
        uint32_t sz = 0, crc = 0;
        int ok = 0;
        bk_listed = 0u;
        bk_put_id = 0xFFu;
        if (arg_len != 12u || bk_r32(args + 2, &sz) < 0 || bk_r32(args + 7, &crc) < 0) {
            bk_put_reply(op, id, 1u);
            return;
        }
        if (id == 0u || id == 1u) ok = (sz == (uint32_t)sizeof(settings_t));
        else if (id == 2u) ok = (sz == 0u) || (sz >= (uint32_t)sizeof(sq_hdr_t) + (uint32_t)sizeof(sq_ev_t) &&
                                               sz <= (uint32_t)sizeof(sq_hdr_t) + SQ_MAXEV * (uint32_t)sizeof(sq_ev_t) &&
                                               ((sz - (uint32_t)sizeof(sq_hdr_t)) % (uint32_t)sizeof(sq_ev_t)) == 0u);
        else if (id == 6u) ok = (sz == 0u || sz == (uint32_t)sizeof pr_user);
        else if (id == 3u || id == 4u || id == 5u || id == 7u || id == 8u || id == 9u) ok = (sz == 0u);
        if (!ok || (sz == 0u && crc != 0u)) {
            bk_put_reply(op, id, 1u);
            return;
        }
        bk_stop_transport();
        bk_flush_saves();
        if (id == 2u) { sq_n = 0u; sq_dirty = 0u; }
        bk_put_id = id;
        bk_put_sz = sz;
        bk_put_crc = crc;
        bk_put_pos = 0u;
        bk_put_t = fm1_ms;
        bk_put_reply(op, id, 0u);
        return;
    }

    if (op == 1u) {
        uint32_t off = 0, rem, max_chunk, i;
        uint8_t tmp[256];
        int32_t got;
        if (bk_put_id != id) { bk_put_reply(op, id, 5u); return; }
        if (seq_play) { bk_put_reply(op, id, 3u); return; }
        if (arg_len < 9u || bk_r32(args + 2, &off) < 0 || off != bk_put_pos || bk_put_pos >= bk_put_sz) {
            bk_put_reply(op, id, 1u);
            return;
        }
        rem = bk_put_sz - bk_put_pos;
        max_chunk = rem < 256u ? rem : 256u;
        got = bk_unpack7(args + 7, arg_len - 7u, tmp, max_chunk);
        if (got <= 0) { bk_put_reply(op, id, 1u); return; }
        if (id == 0u || id == 1u || id == 6u) {
            memcpy(st_rec + off, tmp, (uint32_t)got);
        } else if (id == 2u) {
            uint8_t *hp = (uint8_t *)&bk_sq_h;
            uint8_t *ep = (uint8_t *)sq_ev;
            for (i = 0; i < (uint32_t)got; i++) {
                uint32_t p = off + i;
                if (p < (uint32_t)sizeof bk_sq_h) hp[p] = tmp[i];
                else ep[p - (uint32_t)sizeof bk_sq_h] = tmp[i];
            }
        }
        bk_put_pos += (uint32_t)got;
        bk_put_t = fm1_ms;
        bk_put_reply(op, id, 0u);
        return;
    }

    if (op == 2u) {
        uint32_t crc = 0u, i;
        if (arg_len != 2u) { bk_put_reply(op, id, 1u); return; }
        if (bk_put_id != id) { bk_put_reply(op, id, 5u); return; }
        if (seq_play) { bk_put_reply(op, id, 3u); return; }
        bk_put_id = 0xFFu;
        if (bk_put_pos != bk_put_sz) {
            if (id == 2u) sq_n = 0u;
            bk_put_reply(op, id, 2u);
            return;
        }
        if (bk_put_sz > 0u) {
            if (id == 2u) {
                uint32_t c = 0xFFFFFFFFu;
                c = bk_crc_add(c, (const uint8_t *)&bk_sq_h, (uint32_t)sizeof bk_sq_h);
                c = bk_crc_add(c, (const uint8_t *)sq_ev, bk_put_sz - (uint32_t)sizeof bk_sq_h);
                crc = ~c;
            } else {
                crc = crc32(st_rec, bk_put_sz);
            }
        }
        if (crc != bk_put_crc) {
            if (id == 2u) sq_n = 0u;
            bk_put_reply(op, id, 2u);
            return;
        }
        if (id == 0u) {
            if (!bk_settings_valid(st_rec)) { bk_put_reply(op, id, 2u); return; }
            bk_apply_settings((const settings_t *)st_rec);
            bk_put_reply(op, id, 0u);
            return;
        }
        if (id == 1u) {
            settings_t tmp_s;
            if (!bk_settings_valid(st_rec)) { bk_put_reply(op, id, 2u); return; }
            memcpy(&tmp_s, st_rec, sizeof tmp_s);
            bk_apply_settings(&tmp_s);
            snd_base_take();
            bpm_hand = set.bpm10;
            settings_record(&set_saved);
            set_pend = set_saved;
            set_pend_new = 0u;
            set_dirty = 0u;
            if (flash_ok && settings_save(&set_saved, (uint32_t)sizeof set_saved) != 0) {
                bk_put_reply(op, id, 4u);
                return;
            }
            bk_put_reply(op, id, 0u);
            return;
        }
        if (id == 2u) {
            if (bk_put_sz == 0u) {
                sq_n = 0u; sq_take = 0u; sq_dirty = 0u;
                if (flash_ok && seq_save_now() != 0) { bk_put_reply(op, id, 4u); return; }
                ui_mark(E_TITLE | E_CARDS);
                bk_put_reply(op, id, 0u);
                return;
            }
            {
                uint32_t ne = (bk_put_sz - (uint32_t)sizeof(sq_hdr_t)) / (uint32_t)sizeof(sq_ev_t);
                if (bk_sq_h.magic != SQ_MAGIC || bk_sq_h.n != ne || ne > SQ_MAXEV ||
                    bk_sq_h.crc != crc32((const uint8_t *)sq_ev, ne * (uint32_t)sizeof(sq_ev_t))) {
                    sq_n = 0u;
                    bk_put_reply(op, id, 2u);
                    return;
                }
                for (i = 0; i < ne; i++) {
                    const sq_ev_t *e = &sq_ev[i];
                    if (e->note >= 128u || e->vel > 127u || e->tick >= BK_SQ_MAX_LOOP ||
                        e->len == 0u || e->len > BK_SQ_MAX_LOOP) {
                        sq_n = 0u;
                        bk_put_reply(op, id, 2u);
                        return;
                    }
                }
                sq_n = ne;
                sq_take = 0u;
                for (i = 0; i < sq_n; i++)
                    if (sq_ev[i].take > sq_take) sq_take = sq_ev[i].take;
                sq_dirty = 0u;
                if (flash_ok && seq_save_now() != 0) { bk_put_reply(op, id, 4u); return; }
                ui_mark(E_TITLE | E_CARDS);
                bk_put_reply(op, id, 0u);
                return;
            }
        }
        if (id == 6u) {
            if (bk_put_sz == 0u) {
                memset(pr_user, 0, sizeof pr_user);
            } else {
                const preset_t *ps = (const preset_t *)st_rec;
                uint32_t j;
                for (i = 0; i < PR_NU; i++) {
                    if (!ps[i].used) continue;
                    if (ps[i].used != 1u || ps[i].ver < 1u || ps[i].ver > 3u || ps[i].np > P_SLOTS) {
                        bk_put_reply(op, id, 2u);
                        return;
                    }
                    for (j = 0; j < 12u && ps[i].name[j]; j++) {
                        uint8_t ch = (uint8_t)ps[i].name[j];
                        if (ch < 32u || ch >= 127u) { bk_put_reply(op, id, 2u); return; }
                    }
                }
                memcpy(pr_user, st_rec, sizeof pr_user);
            }
            if (flash_ok && presets_save_bank() != 0) { bk_put_reply(op, id, 4u); return; }
            ui_mark(E_HEADER);
            bk_put_reply(op, id, 0u);
            return;
        }
        bk_put_reply(op, id, 0u);
        return;
    }

    if (op == 3u) {
        if (arg_len != 2u) { bk_put_reply(op, id, 1u); return; }
        if (bk_put_id == id && id == 2u) { sq_n = 0u; sq_dirty = 0u; }
        bk_put_id = 0xFFu;
        bk_put_reply(op, id, 0u);
        return;
    }

    bk_put_reply(op, id, 1u);
}

FR_COLD static void bk_sysex(uint8_t cmd, const uint8_t *args, uint32_t arg_len)
{
    if (cmd == 0x01u) bk_cmd_info(arg_len);
    else if (cmd == 0x41u) bk_cmd_list(arg_len);
    else if (cmd == 0x42u) bk_cmd_get(args, arg_len);
    else if (cmd == 0x43u) bk_cmd_put(args, arg_len);
    else if (cmd == 0x0Eu && arg_len == 1u && args[0] < 3u) {
        /* empty sample slot erase no-op for Felucca fm1backup.js compatibility */
        uint8_t buf[3] = {0x0Eu, args[0], 0u};
        bk_send_frame(buf, 3u);
    }
}
