/* SPDX-License-Identifier: GPL-3.0-only
 * SMK-37 3.5 mm TRS MIDI Out (UART1 TX on PC7 at 31,250 baud): non-blocking 256-byte ring
 * fed from midi_out_event() and drained at 1 byte per 10 kHz TIMER5 tick. */
#pragma once
#include <stdint.h>

#define SMO_PRESENT 1
#ifndef SMO_TX_DONE
#define SMO_TX_DONE() smk_uart1_tx_done()
#endif
#ifndef SMO_TX_PUT
#define SMO_TX_PUT(b) smk_uart1_tx_put(b)
#endif
#define SMO_N 256u
#define SMO_TIMEOUT 30u                                    /* 3 ms at 10 kHz */
#define SMO_DEAD 4u                                        /* consecutive timeouts -> disable until smo_on(1) */

static volatile uint8_t uart_midi_on = 1u;                 /* 1 = TRS OUT ON (!set.trs_off) */
static struct {
    uint8_t ring[SMO_N];
    volatile uint32_t w, r;
    uint8_t busy, wait, lost, dead;
} smo;

static uint32_t smo_bytes(uint32_t pkt, uint8_t b[3])
{
    uint32_t cin = pkt & 0x0Fu;
    b[0] = (uint8_t)(pkt >> 8);
    b[1] = (uint8_t)(pkt >> 16);
    b[2] = (uint8_t)(pkt >> 24);
    if (cin == 15u) return b[0] >= 0xF8u ? 1u : 0u;        /* realtime */
    if (cin == 12u || cin == 13u || cin == 2u) return 2u;  /* program change, channel pressure, 2-byte sys common */
    if (cin == 8u || cin == 9u || cin == 10u || cin == 11u || cin == 14u || cin == 3u) return 3u;
    return 0u;
}

static void smo_put(uint32_t pkt)
{
    uint8_t b[3];
    uint32_t n, i;
    if (!uart_midi_on || smo.dead) return;
    n = smo_bytes(pkt, b);
    if (!n || SMO_N - (smo.w - smo.r) < n) return;
    for (i = 0; i < n; i++) smo.ring[(smo.w + i) & (SMO_N - 1u)] = b[i];
#ifdef RING_PUBLISH
    RING_PUBLISH();
#endif
    smo.w += n;
}

static void smo_tick(void)
{
    if (!uart_midi_on || smo.dead) {
        smo.r = smo.w;
        smo.busy = 0;
        smo.wait = 0;
        return;
    }
    if (smo.busy) {
        if (SMO_TX_DONE()) {
            smo.busy = 0;
            smo.wait = 0;
            smo.lost = 0;
        } else {
            if (++smo.wait < SMO_TIMEOUT) return;
            smo.busy = 0;
            smo.wait = 0;
            if (++smo.lost >= SMO_DEAD) {
                smo.dead = 1u;
                smo.r = smo.w;
                return;
            }
        }
    }
    if (smo.r != smo.w) {
        uint8_t byte = smo.ring[smo.r & (SMO_N - 1u)];
        smo.r++;
        SMO_TX_PUT(byte);
        smo.busy = 1u;
        smo.wait = 0;
    }
}

static void smo_on(uint32_t on)
{
    uart_midi_on = (uint8_t)(on != 0u);
    smo.lost = 0;
    smo.dead = 0;
}
