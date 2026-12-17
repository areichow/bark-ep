# Bark-EP LV2 Plugin (`bark-ep.lv2`)

Bark-EP builds as a **pure-C, strictly headless LV2 instrument plugin** (`bark-ep.lv2`) for **Raspberry Pi OS (`arm64` and `armhf`, tuned for Raspberry Pi CM0 / Cortex-A53)** and **32-bit and 64-bit x86 Linux (`i386` and `amd64`)**, packaged in versioned Debian `.deb` installers (`bark-ep-lv2_<VER>_{arm64,armhf,amd64,i386}.deb`).

It reuses the exact same physically modeled synth engine (`plugin/src/engine_unit.c`, `plugin/src/bridge.c`, `plugin/src/frp_paths.c`, and assembly coroutines) as the desktop and MPC plugins, with **zero X11, Wayland, OpenGL, or C++ runtime dependencies** — linking only against standard glibc (`libc.so.6`, `libm.so.6`, `libpthread.so.0`). Every control, preset, and persistence feature is exposed through standard LV2 ports, Atom MIDI/time events, Turtle metadata, and `state:interface` for embedded LVGL hosts (such as `lilv`-based appliances) and standard Linux LV2 hosts. The host draws the controls for this headless build, so their appearance follows the host.

---

## Contents

1. [Architecture & CM0 Resource Tuning](#architecture--cm0-resource-tuning)
2. [Installation on Debian / Raspberry Pi OS](#installation-on-debian--raspberry-pi-os)
3. [Building from Source](#building-from-source)
4. [Embedded LVGL / `lilv` Host Integration](#embedded-lvgl--lilv-host-integration)
5. [LV2 Port & Parameter Reference](#lv2-port--parameter-reference)

---

## Architecture & CM0 Resource Tuning

- **Plugin URI**: `https://github.com/areichow/bark-ep#lv2`
- **State Property URI**: `https://github.com/areichow/bark-ep#state` (`atom:String`, `LV2_STATE_IS_POD | LV2_STATE_IS_PORTABLE`)
- **Targets**:
  - `arm64`: `aarch64-linux-gnu.2.31`, `-mcpu=cortex_a53` (64-bit Debian Raspberry Pi OS on Raspberry Pi CM0 / RP3A0)
  - `armhf`: `arm-linux-gnueabihf.2.31`, `-mcpu=cortex_a53` (32-bit Debian Raspberry Pi OS on Raspberry Pi CM0 / Cortex-A53)
  - `i386`: `x86-linux-gnu.2.31`, `-mcpu=pentiumpro` (32-bit i686-compatible Linux hosts)
  - `amd64`: `x86_64-linux-gnu.2.31`, `-mcpu=x86_64` (x86_64 Linux desktop & host testing)
- **DSP & Memory Profile**:
  - Built with `-DFR_VOICES=16u -DFR_HQ=1 -DFR_BYP_KEEP_CMP=1 -DFR_REV_HQ=1` (16-voice polyphony on all 8 models, HQ float Rhodes/Wurlitzer paths, full-rate reverb).
  - Defaults to `FRP_SLOTS=4` concurrent plugin slots per process (configurable via `--slots`), reducing `.so` footprint and RAM usage on 512 MB CM0 devices while sharing read-only DSP tables across slots via `-flto=full` and `plugin/compat`.
  - Exports only `lv2_descriptor` (`lv2/exports.map`, `-fvisibility=hidden`).
  - Self-contained ISC-licensed LV2 C headers are vendored in `lv2/include/lv2/` so cross-compilation requires zero `lv2-dev` apt packages.

---

## Installation on Debian / Raspberry Pi OS

Download the `.deb` matching your architecture from the [releases page](https://github.com/areichow/bark-ep/releases/latest) (or build locally with `make lv2`):

```sh
# Raspberry Pi CM0 / 64-bit Raspberry Pi OS (aarch64)
sudo dpkg -i bark-ep-lv2_<VER>_arm64.deb

# Raspberry Pi CM0 / 32-bit Raspberry Pi OS (armv7 / armhf)
sudo dpkg -i bark-ep-lv2_<VER>_armhf.deb

# x86_64 Debian / Ubuntu Linux
sudo dpkg -i bark-ep-lv2_<VER>_amd64.deb

# Linux 32-bit x86
sudo dpkg -i bark-ep-lv2_<VER>_i386.deb
```

### Installed Package Layout

- `/usr/lib/lv2/bark-ep.lv2/bark-ep.so` (`0755`)
- `/usr/lib/lv2/bark-ep.lv2/manifest.ttl` (`0644`)
- `/usr/lib/lv2/bark-ep.lv2/bark-ep.ttl` (`0644`)
- `/usr/lib/lv2/bark-ep.lv2/presets.ttl` (`0644`)
- `/usr/share/doc/bark-ep-lv2/copyright` (`0644`, GPL-3.0-only + ISC LV2 headers notice)

To uninstall:

```sh
sudo dpkg -r bark-ep-lv2
```

---

## Building from Source

Building all four targets (`arm64`, `armhf`, `amd64`, `i386`) and the versioned `.deb` packages requires Python 3 and Zig (either `zig` on `PATH`, `$ZIG`, or `.local/mpc-sdk`'s bundled `zig`):

```sh
# Build all four LV2 bundles + .deb packages + C host test harness
make lv2
make lv2 LV2_TARGET=i386   # build just the 32-bit x86 bundle and .deb

# Build and run the C host harness + metadata + ELF + .deb validation suite
make test-lv2
```

You can also invoke `lv2/build.py` directly:

```sh
python3 lv2/build.py --target all --version "$(cat VERSION)" --slots 4 --voices 16 -j 4
python3 lv2/build.py --target arm64 --slots 8   # build arm64 only with 8 instance slots
```

Release builds (`make dist`) and firmware builds (`./build.sh`) automatically build `build/bark-ep-lv2_<VER>_{arm64,armhf,amd64,i386}.deb`.

---

## Embedded LVGL / `lilv` Host Integration

The bundle metadata (`manifest.ttl`, `bark-ep.ttl`, `presets.ttl`) is generated directly from `plugin/gen/params_map.h` and the firmware's factory preset tables so an embedded `lilv` + LVGL host can build its complete UI dynamically without hardcoding parameters:

1. **Discovery & Ports (`0..79`)**:
   - Port `0` (`midi_in`) is an `atom:AtomPort` (`atom:Sequence`) supporting `midi:MidiEvent` and `time:Position`.
   - Ports `1` and `2` (`audio_out_l`, `audio_out_r`) are stereo `lv2:AudioPort` outputs in `pg:StereoGroup` `#group_out`.
   - Ports `3..79` are `lv2:InputPort, lv2:ControlPort` controls with `lv2:integer` property, exact `lv2:minimum`, `lv2:maximum`, and boot `lv2:default` (matching `F01 STAGE 77`). Choose CUST to use the six editable curve points.
2. **UI Pages via `pg:Group`**:
   - Every control port belongs to one of 13 `pg:Group` groups (`Voice`, `Drive`, `Tremolo`, `Chorus`, `Delay`, `Reverb`, `Phaser`, `Compressor`, `Filter`, `Motor`, `EQ`, `Preset`, `Performance`). An LVGL host can map each group to a tab or hardware encoder page.
3. **Switch, Enum & Option Labels (`lv2:scalePoint`)**:
   - Boolean parameters (`hi == 1`) carry `lv2:toggled`.
   - Stepped/enumerated controls (`lv2:enumeration`) emit `lv2:scalePoint` labels for every integer value (`STAGE 77`, `WURLI 200A`, `1/4`, `F01 STAGE 77`, `FULL`, `BARK`, etc.) for LVGL dropdowns/rollers.
   - `tune` (`Port 70`) exposes signed cents `-50..+50` with `units:unit units:cent` and `lv2:default 0`.
4. **Hardware MIDI CC Bindings (`midi:binding`)**:
   - All 67 synth/effect ports declare `midi:binding [ a midi:Controller ; midi:controllerNumber <cc> ]` (including `delay_sw` on `CC 115`).
5. **Factory Presets (`presets.ttl` & Port `71`)**:
   - All 70 factory presets (`F01..F31`, `F99 CONTROLLER`, `F33..F70`) are published both as standard `pset:Preset` resources in `manifest.ttl` + `presets.ttl` (with all 67 app port values) and via the `preset` control port (`Port 71`).
   - Updating `preset` (`Port 71`) inside `run()` applies the preset at frame `0` without resetting cached states of other untouched ports, so subsequent manual knob moves always take effect cleanly.
6. **MIDI Input, CA-031 14-Bit Velocity & Host Tempo**:
   - Sample-accurate `midi:MidiEvent` atoms in `midi_in` support Note On/Off (including release velocity), **MIDI CA-031 14-bit high-resolution velocity** (`CC 88` LSB immediately preceding Note On), Sustain (`CC 64`), Pitch Bend (`0xE0`), Program Change (`0xC0`), Aftertouch, and all parameter CCs.
   - `time:Position` objects with `time:beatsPerMinute` (float or double) drive tempo-synced effects (Tremolo, Chorus, Delay, Phaser, Filter LFO, Motor).
7. **State Persistence (`state:interface`)**:
   - Implements `LV2_State_Interface` (`save` / `restore`) storing the full JSON synth/FX/learn/preset state under `https://github.com/areichow/bark-ep#state` (`atom:String`, `LV2_STATE_IS_POD | LV2_STATE_IS_PORTABLE`), plus `state:loadDefaultState` optional feature support.
   - On `restore()`, control port deltas are re-synchronized on the next `run()` so stale host float port values do not overwrite restored engine state.

---

## LV2 Port & Parameter Reference

### I/O Ports (`0..2`)

| Index | Symbol | Name | LV2 Type | Group | Details |
| --- | --- | --- | --- | --- | --- |
| `0` | `midi_in` | MIDI In | `lv2:InputPort, atom:AtomPort` | — | `atom:Sequence` supporting `midi:MidiEvent` and `time:Position` (`lv2:designation lv2:control`) |
| `1` | `audio_out_l` | Audio Out L | `lv2:OutputPort, lv2:AudioPort` | Stereo Out | Left channel (`lv2:designation pg:left`) |
| `2` | `audio_out_r` | Audio Out R | `lv2:OutputPort, lv2:AudioPort` | Stereo Out | Right channel (`lv2:designation pg:right`) |

### Control Ports (`3..79`)

| Index | Symbol | Name | Group | Range | Default | CC | Scale Points / Values |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `3` | `type` | Type | Voice | `0 .. 7` | `0` | 80 | `0`=STAGE 77, `1`=SUITCASE, `2`=EARLY FELT, `3`=BELL DYNO, `4`=VIBES, `5`=MARIMBA, `6`=WURLI 140B, `7`=WURLI 200A |
| `4` | `drive` | Drive amount | Drive | `0 .. 127` | `0` | 81 | — |
| `5` | `trem_sw` | Tremolo / wah | Tremolo | `0 .. 2` | `0` | 17 | `0`=OFF, `1`=TRM, `2`=WAH |
| `6` | `trem_depth` | Tremolo depth | Tremolo | `0 .. 127` | `0` | 18 | — |
| `7` | `trem_rate` | Tremolo rate | Tremolo | `0 .. 127` | `90` | 19 | — |
| `8` | `trem_sync` | Tremolo sync | Tremolo | `0 .. 13` | `0` | 20 | `0`=FREE, `1`=1/32, `2`=16T, `3`=1/16, `4`=8T, `5`=16D, `6`=1/8, `7`=4T, `8`=8D, `9`=1/4, `10`=4D, `11`=1/2, `12`=1/1, `13`=2BAR |
| `9` | `trem_mode` | Tremolo mode | Tremolo | `0 .. 1` | `0` | 21 | `0`=PAN, `1`=AM |
| `10` | `trem_shape` | Tremolo shape | Tremolo | `0 .. 127` | `0` | 22 | — |
| `11` | `chorus_sw` | Chorus | Chorus | `0 .. 1` | `0` | 85 | `0`=OFF, `1`=ON |
| `12` | `chorus_depth` | Chorus depth | Chorus | `0 .. 127` | `0` | 86 | — |
| `13` | `chorus_speed` | Chorus speed | Chorus | `0 .. 127` | `50` | 87 | — |
| `14` | `chorus_sync` | Chorus sync | Chorus | `0 .. 14` | `0` | 23 | `0`=FREE, `1`=1/32, `2`=16T, `3`=1/16, `4`=8T, `5`=16D, `6`=1/8, `7`=4T, `8`=8D, `9`=1/4, `10`=4D, `11`=1/2, `12`=1/1, `13`=2BAR, `14`=4BAR |
| `15` | `chorus_fdbk` | Chorus feedback | Chorus | `0 .. 127` | `40` | 24 | — |
| `16` | `delay_sw` | Delay type | Delay | `0 .. 3` | `0` | 115 | `0`=OFF, `1`=DIG, `2`=ANA, `3`=TAPE |
| `17` | `delay_mix` | Delay mix | Delay | `0 .. 127` | `0` | 89 | — |
| `18` | `delay_time` | Delay time | Delay | `0 .. 127` | `85` | 90 | — |
| `19` | `delay_sync` | Delay sync | Delay | `0 .. 13` | `0` | 25 | `0`=FREE, `1`=1/32, `2`=16T, `3`=1/16, `4`=8T, `5`=16D, `6`=1/8, `7`=4T, `8`=8D, `9`=1/4, `10`=4D, `11`=1/2, `12`=1/1, `13`=2BAR |
| `20` | `delay_fdbk` | Delay feedback | Delay | `0 .. 127` | `90` | 26 | — |
| `21` | `delay_tone` | Delay tone | Delay | `0 .. 127` | `70` | 27 | — |
| `22` | `reverb_mix` | Reverb mix | Reverb | `0 .. 127` | `18` | 91 | — |
| `23` | `tone` | Tone / strike | Voice | `0 .. 127` | `92` | 28 | — |
| `24` | `bark` | Bark / mallet | Voice | `0 .. 127` | `64` | 29 | — |
| `25` | `bell` | Bell / tube | Voice | `0 .. 127` | `127` | 30 | — |
| `26` | `hammer` | Hammer / weight | Voice | `0 .. 127` | `64` | 31 | — |
| `27` | `decay` | Decay / ring | Voice | `0 .. 127` | `72` | 102 | — |
| `28` | `release` | Release / damper | Voice | `0 .. 127` | `64` | 103 | — |
| `29` | `noise` | Noise | Voice | `0 .. 127` | `48` | 104 | — |
| `30` | `spread` | Stereo spread | Voice | `0 .. 127` | `0` | 105 | — |
| `31` | `phaser_sw` | Phaser | Phaser | `0 .. 1` | `0` | 12 | `0`=OFF, `1`=ON |
| `32` | `phaser_depth` | Phaser depth | Phaser | `0 .. 127` | `0` | 13 | — |
| `33` | `phaser_speed` | Phaser speed | Phaser | `0 .. 127` | `40` | 14 | — |
| `34` | `phaser_sync` | Phaser sync | Phaser | `0 .. 14` | `0` | 15 | `0`=FREE, `1`=1/32, `2`=16T, `3`=1/16, `4`=8T, `5`=16D, `6`=1/8, `7`=4T, `8`=8D, `9`=1/4, `10`=4D, `11`=1/2, `12`=1/1, `13`=2BAR, `14`=4BAR |
| `35` | `phaser_fdbk` | Phaser feedback | Phaser | `0 .. 127` | `50` | 16 | — |
| `36` | `comp_sw` | Compressor | Compressor | `0 .. 1` | `1` | 106 | `0`=OFF, `1`=ON |
| `37` | `comp_thresh` | Compressor threshold | Compressor | `0 .. 127` | `50` | 107 | — |
| `38` | `comp_attack` | Compressor attack | Compressor | `0 .. 127` | `80` | 108 | — |
| `39` | `comp_release` | Compressor release | Compressor | `0 .. 127` | `72` | 109 | — |
| `40` | `level` | Level | Voice | `0 .. 127` | `57` | 110 | — |
| `41` | `comp_ratio` | Compressor ratio | Compressor | `0 .. 7` | `1` | 112 | `0`=1.5:1, `1`=2:1, `2`=3:1, `3`=4:1, `4`=6:1, `5`=8:1, `6`=10:1, `7`=20:1 |
| `42` | `comp_makeup` | Compressor make-up | Compressor | `0 .. 127` | `8` | 113 | — |
| `43` | `filter_type` | Filter type | Filter | `0 .. 6` | `2` | 70 | `0`=OFF, `1`=LP12, `2`=LP18, `3`=HP12, `4`=HP18, `5`=BP, `6`=NOTCH |
| `44` | `filter_cutoff` | Filter cutoff | Filter | `0 .. 127` | `127` | 74 | — |
| `45` | `filter_reso` | Filter resonance | Filter | `0 .. 127` | `0` | 71 | — |
| `46` | `filter_lfo` | Filter LFO amount | Filter | `0 .. 127` | `0` | 72 | — |
| `47` | `lfo_shape` | Filter LFO shape | Filter | `0 .. 5` | `0` | 75 | `0`=SINE, `1`=TRI, `2`=SAW, `3`=RAMP, `4`=SQR, `5`=S&H |
| `48` | `lfo_rate` | Filter LFO rate | Filter | `0 .. 127` | `40` | 76 | — |
| `49` | `lfo_sync` | Filter LFO sync | Filter | `0 .. 14` | `0` | 77 | `0`=FREE, `1`=1/32, `2`=16T, `3`=1/16, `4`=8T, `5`=16D, `6`=1/8, `7`=4T, `8`=8D, `9`=1/4, `10`=4D, `11`=1/2, `12`=1/1, `13`=2BAR, `14`=4BAR |
| `50` | `lfo_retrig` | Filter LFO retrigger | Filter | `0 .. 1` | `0` | 78 | `0`=FREE, `1`=KEY |
| `51` | `drive_tone` | Drive tone | Drive | `0 .. 127` | `64` | 82 | — |
| `52` | `drive_mix` | Drive mix | Drive | `0 .. 127` | `127` | 83 | — |
| `53` | `drive_type` | Drive type | Drive | `0 .. 5` | `1` | 84 | `0`=OFF, `1`=FDRV, `2`=KHLON, `3`=TSH8, `4`=OHCD, `5`=BHLUE |
| `54` | `reverb_decay` | Reverb decay | Reverb | `0 .. 127` | `64` | 92 | — |
| `55` | `reverb_tone` | Reverb tone | Reverb | `0 .. 127` | `64` | 93 | — |
| `56` | `reverb_predelay` | Reverb pre-delay | Reverb | `0 .. 127` | `0` | 94 | — |
| `57` | `motor_sw` | Motor | Motor | `0 .. 1` | `0` | 47 | `0`=OFF, `1`=ON |
| `58` | `motor_depth` | Motor depth | Motor | `0 .. 127` | `110` | 48 | — |
| `59` | `motor_speed` | Motor speed | Motor | `0 .. 127` | `78` | 49 | — |
| `60` | `motor_shape` | Motor shape | Motor | `0 .. 127` | `0` | 50 | — |
| `61` | `motor_sync` | Motor sync | Motor | `0 .. 13` | `0` | 51 | `0`=FREE, `1`=1/32, `2`=16T, `3`=1/16, `4`=8T, `5`=16D, `6`=1/8, `7`=4T, `8`=8D, `9`=1/4, `10`=4D, `11`=1/2, `12`=1/1, `13`=2BAR |
| `62` | `reverb_type` | Reverb type | Reverb | `0 .. 3` | `1` | 95 | `0`=OFF, `1`=HALL, `2`=PLATE, `3`=INFINITE |
| `63` | `reverb_size` | Reverb size | Reverb | `0 .. 127` | `0` | 73 | — |
| `64` | `reverb_mod` | Reverb modulation | Reverb | `0 .. 127` | `64` | 68 | — |
| `65` | `reverb_locut` | Reverb low cut | Reverb | `0 .. 127` | `70` | 69 | — |
| `66` | `eq_low` | EQ low | EQ | `0 .. 127` | `64` | 34 | — |
| `67` | `eq_mid` | EQ mid | EQ | `0 .. 127` | `64` | 35 | — |
| `68` | `eq_mid_freq` | EQ mid frequency | EQ | `0 .. 127` | `64` | 36 | — |
| `69` | `eq_high` | EQ high | EQ | `0 .. 127` | `64` | 37 | — |
| `70` | `tune` | Tune | Voice | `-50 .. +50` | `0` | — | Signed cents (`units:cent`) |
| `71` | `preset` | Preset | Preset | `0 .. 69` | `0` | — | 70 factory presets (`F01 STAGE 77` .. `F99 CONTROLLER` .. `F70 DRIVE BODY`) |
| `72` | `sustain` | Sustain | Performance | `0 .. 1` | `0` | — | `0`=OFF, `1`=ON |
| `73` | `fx_bypass` | Effects bypass | Performance | `0 .. 1` | `0` | — | `0`=OFF, `1`=ON |
| `74` | `vel_resp` | Velocity response | Voice | `0 .. 1` | `0` | — | `0`=FULL, `1`=LIGHT |
| `75` | `vel_curve` | Velocity curve | Voice | `0 .. 5` | `0` | — | `0`=LIN, `1`=BARK, `2`=HVY, `3`=LGT, `4`=SOFT, `5`=CUST |
| `76` | `vel_point` | Velocity point | Voice | `0 .. 5` | `0` | — | P1 through P6 |
| `77` | `vel_in` | Velocity in | Voice | `0 .. 127` | `0` | — | Input value for the selected point |
| `78` | `vel_out` | Velocity out | Voice | `0 .. 127` | `0` | — | Output value for the selected point |
| `79` | `bk_vel_offset` | Black-key velocity | Voice | `-64 .. +64` | `0` | — | Signed black-key velocity offset |
