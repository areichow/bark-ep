/* SPDX-License-Identifier: GPL-3.0-only */
/* Bark EP module entry point for fm1-dock (HB_ABI = 2). */
#define RH_CC_EN 0
#include "bark-ep.c"

FR_COLD static uint32_t dock_key_vel_get(uint32_t k)
{
    if (kv_touch() == KV_FIXED || k >= KV_NK || !dock_key_vel[k])
        return set.key_vel;
    return kv_vmap(kv_upow(((uint32_t)dock_key_vel[k] << 8) / 127u, kv_touch()), set.key_vel);
}

static int32_t dock_last_k0 = -1;

static void dock_key0_sync(void)
{
    int32_t k0 = 53 + 12 * (int32_t)set.oct + (int32_t)set.sc_trans;
    if (k0 < 0) k0 = 0;
    else if (k0 > 127) k0 = 127;
    if (k0 != dock_last_k0) {
        hb_key0(H, (uint32_t)k0);
        dock_last_k0 = k0;
    }
}

FR_COLD static int mod_init(const hb_host_t *h)
{
    H = h;
    dock_led_lit = 0;
    dock_last_k0 = -1;
    memset(dock_key_vel, 0, sizeof dock_key_vel);
    app_init();
    dock_key0_sync();
    return 0;
}

FR_COLD static void mod_release(void)
{
    eng_q(EV_ALL_OFF, 0, 0);
    fm1_in.notes = 0;
    fm1_in.buttons = 0;
}

static void mod_note(uint32_t ch, uint32_t key, uint32_t vel)
{
    hbf_midi((vel ? 0x90u : 0x80u) | (ch & 15u), key & 127u, vel & 127u);
}

static void mod_cc(uint32_t ch, uint32_t num, uint32_t val)
{
    hbf_midi(0xB0u | (ch & 15u), num & 127u, val & 127u);
}

static void mod_midi(uint32_t st, uint32_t d1, uint32_t d2)
{
    hbf_midi(st, d1, d2);
}

static void mod_render(int32_t *out, uint32_t n)
{
    app_audio(out, n);
}

static void mod_ui(uint32_t ev, int32_t arg)
{
    if (HB_EV_KIND(ev) == HB_EV_KEY_DOWN) {
        uint32_t id = HB_EV_ID(ev);
        if (id < 27u)
            dock_key_vel[id] = (uint8_t)(arg > 0 && arg <= 127 ? arg : 0);
    }
    hbf_event(ev, arg);
}

static void mod_draw(uint32_t full)
{
    if (full) ui_draw_page_change();
    app_step();
    dock_key0_sync();
}

__attribute__((section(".hb_desc"), used))
const hb_module_t hb_module = {
    .abi = HB_ABI,
    .name = "BARK-EP",
    .init = mod_init,
    .release = mod_release,
    .note = mod_note,
    .cc = mod_cc,
    .render = mod_render,
    .ui = mod_ui,
    .draw = mod_draw,
    .params = 0,
    .n_params = 0,
    .flags = HB_F_SCREEN | HB_F_PANEL | HB_F_MIDI_RT,
    .midi = mod_midi,
};
