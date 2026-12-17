/* SPDX-License-Identifier: GPL-3.0-only */
#ifndef BARK_EP_EMBLEM_H
#define BARK_EP_EMBLEM_H
#include "frui_gfx.h"

#define BARK_EMBLEM_HI      FRUI_RGB(255, 248, 242)
#define BARK_EMBLEM_ACC     FRUI_RGB(255, 152, 162)
#define BARK_EMBLEM_DIM     FRUI_RGB(214, 104, 116)

static inline void bark_ep_emblem(frui_canvas *canvas, float scale, float x, float cy, float h)
{
    float k = h / 54.0f, y0 = cy - h * 0.5f;
    int i;
#define E(rx, ry, rw, rh, col) frui_rect(canvas, (x + ((rx) - 36.f) * k) * scale, (y0 + (ry) * k) * scale, ((rw) * k) * scale, ((rh) * k) * scale, (col))
    E(40.f, 12.f, 26.f, 4.f, BARK_EMBLEM_DIM);
    E(40.f, 28.f, 26.f, 4.f, BARK_EMBLEM_DIM);
    E(174.f, 12.f, 26.f, 4.f, BARK_EMBLEM_DIM);
    E(174.f, 28.f, 26.f, 4.f, BARK_EMBLEM_DIM);
    E(36.f, 20.f, 38.f, 4.f, BARK_EMBLEM_ACC);
    E(166.f, 20.f, 38.f, 4.f, BARK_EMBLEM_ACC);
    E(88.f, 0.f, 64.f, 3.f, BARK_EMBLEM_DIM);
    for (i = 0; i < 6; i++) {
        float lx = 66.f + (float)i * 8.f, rx = 166.f - (float)i * 8.f, yy = 2.f + (float)i * 7.f;
        uint32_t arm = i < 3 ? BARK_EMBLEM_DIM : BARK_EMBLEM_ACC;
        E(lx, yy, 10.f, 5.f, arm);
        E(rx, yy, 10.f, 5.f, arm);
        if (i < 4) {
            E(lx + 10.f, yy + 1.f, 10.f, 3.f, BARK_EMBLEM_HI);
            E(rx - 10.f, yy + 1.f, 10.f, 3.f, BARK_EMBLEM_HI);
        }
    }
    E(108.f, 42.f, 24.f, 4.f, BARK_EMBLEM_HI);
    E(40.f, 52.f, 160.f, 2.f, BARK_EMBLEM_DIM);
#undef E
}
#endif
