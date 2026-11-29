# SPDX-License-Identifier: GPL-3.0-only
"""DISPLAY (0.9.4): COLOR, the screen's palette (ui.c COLOR_ACC: AMBER, then 25 pastel hues); BRIGHTNESS, 10 .. 1, the screen
and every light dimmed together (ui.c dim_scr for the screen, dim_key / dim_btn for the LEDs' duty); LEDS. Shots of the DISPLAY page:
the AMBER accent and its fill everywhere at first and nowhere after one turn of K1, PEACH's accent and fill (cd_shade
45) then; at BRIGHTNESS 8 the accent, the fill and the values' near-white are exactly the 73 % shades. The three are saved with
the settings and come back after a power cycle (FRODHES_FLASH): the cards read the same, the HAL's duties are set
again and every key is lit (LEDS ALL) before anything is touched."""
import numpy as np

import test_ui_meters as M
from hostrun import run
from test_persistence import boot, flash_file, put_settings, read_img, settings_record

DISPLAY = ["100 btn 7", "200 btn 7", "300 btn 7", "400 btn 7"]   # GLO four times (ends the splash too)
STAGE_RED, CREAM, VAL = 0xF1C9, 0xF6F8, 0xEF7C                 # ui.c COLOR_ACC[0], [1]; MT_LOOKS[0].val RGB(236, 236, 230)
PG = 21                                                        # ui.c PG_DISPLAY (host: card.<page>.<k>)
DIM_PCT = [100, 86, 73, 63, 54, 46, 40, 34, 29, 25]   # ui.c dim_scr
DUTY = ['16 16', '12 14', '9 12', '7 10', '6 8', '5 6', '4 5', '3 4', '2 3', '1 2']   # ui.c dim_key, dim_btn per step down


def rgb(c):
    """an RGB565 word as the PPM expands it (tests/host.c write_ppm)"""
    return ((c >> 11) * 255 // 31, ((c >> 5) & 63) * 255 // 63, (c & 31) * 255 // 31)


def shade(c, pct):
    """ui.c cd_shade"""
    r, g, b = (c >> 11) & 31, (c >> 5) & 63, c & 31
    return (r * pct // 100) << 11 | (g * pct // 100) << 5 | (b * pct // 100)


def count(im, c):
    return int(np.sum((im == np.array(rgb(c))).all(axis=-1)))


def stage_red(im):
    """pixels of the STAGE RED palette's hue: saturated red with low green and b > g"""
    r, g, b = im[..., 0], im[..., 1], im[..., 2]
    return int(np.sum((r >= 40) & (g <= r * 0.28) & (b > g) & (r > b + 30)))


def test_color_and_bright_redraw_the_page():
    r = run("display", DISPLAY + ["500 shot", "500 dump", "550 turn 2 1", "700 shot", "700 dump",
                                  "750 turn 3 -1", "800 turn 3 -1", "950 shot", "950 dump"], 1100)
    s = r.state(500)
    assert (s["page"], s["label0"], s["card0"], s["card1"], s["card2"]) == ("DISPLAY", "COLOR", "RED", "10", "ROOTS")
    before, cream, dim = M.ppm("display", 500), M.ppm("display", 700), M.ppm("display", 950)
    assert count(before, STAGE_RED) > 300 and count(before, shade(STAGE_RED, 45)) > 300 and count(before, CREAM) == 0
    assert count(before, VAL) > 300                                       # the values, full
    assert r.state(700)["card0"] == "CREAM"
    assert count(cream, CREAM) > 300 and count(cream, shade(CREAM, 45)) > 300, (count(cream, CREAM), count(cream, shade(CREAM, 45)))
    assert count(cream, STAGE_RED) == 0 and stage_red(cream) == 0, (count(cream, STAGE_RED), stage_red(cream))
    assert r.state(950)["card1"] == "8" and r.state(950)["ledduty"] == DUTY[2]
    a3 = shade(CREAM, DIM_PCT[2])
    assert a3 != CREAM
    assert count(dim, a3) > 300 and count(dim, shade(a3, 45)) > 300 and count(dim, CREAM) == 0, (count(dim, a3), count(dim, CREAM))
    assert count(dim, shade(VAL, DIM_PCT[2])) > 300 and count(dim, VAL) == 0, (count(dim, shade(VAL, DIM_PCT[2])), count(dim, VAL))


def test_saved_and_back_after_a_power_cycle():
    fl = flash_file("display-pc")
    r1 = run("display-pc1", DISPLAY + ["500 turn 2 1", "600 turn 3 -1", "650 turn 3 -1", "800 turn 4 1", "4500 dump"], 4700, flash=fl)
    s1 = r1.state(4500)
    assert (s1["card0"], s1["card1"], s1["card2"], s1["ledduty"]) == ("CREAM", "8", "ALL", DUTY[2])
    assert r1.saves, "the settings were not saved"
    r2 = boot("display-pc2", fl, ["1800 shot"], 2000)            # (the splash: 1600 ms)
    s2 = r2.state(100)
    assert (s2[f"card.{PG}.0"], s2[f"card.{PG}.1"], s2[f"card.{PG}.2"]) == ("CREAM", "8", "ALL")
    assert s2["ledduty"] == DUTY[2] and s2["led.14"] == "1" and s2["led.40"] == "1"
    im = M.ppm("display-pc2", 1800)
    a3 = shade(CREAM, DIM_PCT[2])
    n = count(im, a3) + count(im, shade(a3, 45))                 # (the first page: fewer accent pixels than DISPLAY)
    assert n > 300 and stage_red(im) == 0 and count(im, VAL) == 0, (n, stage_red(im), count(im, VAL))


COPPER = 0xF2C4                                                # ui.c COLOR_ACC[7]
O_LEDS, O_PALETTE, O_DIM = 14, 175, 176                        # settings_t offsets (params.c)


def to_copper(t0=500):
    """K1 from RED to the last step (COPPER), one step a turn, and once more (it stops there)"""
    return [f"{t0 + 30 * i} turn 2 1" for i in range(8)]


def test_last_colour_and_reads_at_every_brightness():
    """COPPER, step 7: the card, the accent and its fill on the DISPLAY page and on HOME, at
    BRIGHTNESS 10, 6 and 1 the exact cd_shade steps; the values on the fill stay the near-white VAL (shaded)"""
    lines = DISPLAY + to_copper() + ["1400 dump", "1400 shot", "1450 btn 8", "1600 dump", "1600 shot",
                                     "1650 btn 7", "1700 btn 7", "1750 btn 7", "1800 btn 7",
                                     "1900 turn 3 -4", "1950 turn 3 -1", "2000 turn 3 -1", "2050 turn 3 -1", "2200 dump", "2200 shot",
                                     "2300 turn 3 -1", "2350 turn 3 -1", "2400 turn 3 -1", "2450 turn 3 -1", "2500 turn 3 -1",
                                     "2600 dump", "2600 shot", "2650 btn 8", "2800 dump", "2800 shot"]
    r = run("display-red", lines, 2900)
    assert r.state(1400)["card0"] == "COPPER" and r.state(2200)["card1"] == "6" and r.state(2600)["card1"] == "1"
    assert r.state(1600)["page"] != "DISPLAY" and r.state(2200)["page"] == "DISPLAY" and r.state(2800)["page"] != "DISPLAY"
    for t, step in ((1400, 0), (1600, 0), (2200, 4), (2600, 9), (2800, 9)):   # DISPLAY, HOME (the fader fills) ..
        im, a = M.ppm("display-red", t), shade(COPPER, DIM_PCT[step])
        assert count(im, a) > 100 and count(im, shade(a, 45)) > 300, (t, count(im, a), count(im, shade(a, 45)))
        assert count(im, shade(VAL, DIM_PCT[step])) > 100 and stage_red(im) == 0, t


def test_old_values_and_the_new_ones_load():
    """the settings keep their meaning: set.leds 0 ROOTS .. 3 ALL, 4 SCALE, anything above back to ROOTS;
    set.palette 0..7 as saved, anything above back to 0 (RED)"""
    fl = flash_file("display-ld")
    run("display-ld0", DISPLAY + ["500 turn 2 1", "4500 dump"], 4700, flash=fl)
    img = read_img(fl)
    rec = settings_record(img)
    for leds, pal, want in ((0, 0, ("RED", "ROOTS")), (1, 1, ("CREAM", "OFF")), (2, 7, ("COPPER", "PLAYED")),
                            (3, 3, ("GOLD", "ALL")), (4, 6, ("SLATE", "SCALE")), (5, 8, ("RED", "ROOTS")),
                            (255, 255, ("RED", "ROOTS"))):
        r = bytearray(rec); r[O_LEDS] = leds; r[O_PALETTE] = pal
        a = bytearray(img); put_settings(a, r); open(fl, "wb").write(a)
        s = boot(f"display-ld{leds}", fl, check_preset=False).state(100)
        assert (s[f"card.{PG}.0"], s[f"card.{PG}.2"]) == want, (leds, pal, s[f"card.{PG}.0"], s[f"card.{PG}.2"])
