# Bark EP

Physically modeled electric piano, vibraphone, and marimba firmware for the M-VAVE FM-1, SMK-37, and Akai MPC (JieLi AC791N, pi32v2, no FPU). Forked from [Frodhes](https://github.com/leonardoMirabal/frodhes) by Leonardo Mirabal, built on Dinghy (`zvenson/dinghy`). `docs/ARCHITECTURE.md` explains the code. The key constraints:

- The app is `firmware/src/bark-ep.c` (includes `platform.c`, then `rhodes.c`, `fx.c`, `params.c`, `tempo.c`,
  `arp.c`, `notes.c`, `seq.c`, `ui.c`, `presets.c`: one compilation unit).
- Don't edit `platform.c`, `hal/`, `loader/`, `usb.c` or the other platform files unless you have to, so upstream
  merges stay clean.
- Integers only: no float or double, and no 64-bit `/` or `%` (the link fails). 64-bit multiply is fine. Q15 levels,
  32-bit phases.
- The audio ISR (`app_audio` = `rh_render` + `fx_process`) gets 256 frames at 44.1 kHz = 5805 us. The voice
  shedder acts above 5000 us; the measured worst case is ~4.9 ms with every effect on. No flash, screen or poll
  calls from it. Measure anything new with `tools/hil_cpu.py`.
- Hardware register access belongs in `hal/` only. `tools/build.py` enforces this and bans ROM addresses
  0xFFC00000–0xFFCFFFFF, including as constants.
- No samples: never download, fit or use Rhodes/Wurlitzer sample libraries. GPL-3.0-only; keep upstream copyright headers.
- Flash writes (settings, presets, the pattern) only when silent (`rh_quiet() && fx_quiet()`).
- Settings record 256 B (`SET_VER 2`, append-only); presets 64 B with 48 slots, and `P_COUNT` is already 48.
- Permanent package identities are `FM-1_1968` (FM-1) and `SMK-37 Pro_1968` / `SMK-37 Elite_1968` / `MKE-P37_1968` (SMK-37);
  the release version in `VERSION` (`YYYYMMDD.N`) is text only (`./build.sh --release YYYYMMDD.N`).

## Build and test

- Host: `make test` (tests/scripts through `build/host/bark-ep`), `make test-smk`, `make pytest`, `make test-lv2` (LV2 bundles + `.deb` checks), `make host` (build/host/bark-ep.wav and
  screen PNGs; no Docker needed).
- Firmware: `./build.sh --c1` -> `build/bark-ep-c1.fwsc` (dev) or `--release "$(cat VERSION)"` -> `build/bark-ep-<ver>-c1.fwsc`
  (the FM-1's two-core package: 14 voices, full-rate reverb); `make lv2` builds the headless LV2 bundles and Debian `.deb` packages (`build/bark-ep-lv2_<ver>_{arm64,armhf,amd64}.deb`); `make dist` builds all 9 release targets (`bark-ep-<ver>-*.fwsc`, `bark-ep-<ver>-mpc.zip`, `bark-ep-<ver>.dock`, and `bark-ep-lv2_<ver>_{arm64,armhf,amd64}.deb`).
  JieLi toolchain + 3 AC79 SDK files in `.local/`, Docker on macOS.
- Device: `echo y | python3 tools/fm1_install.py build/bark-ep-c1.fwsc`, then `tools/hil_c1_soak.py --row 277`, `tools/hil_scan.py`, `tools/hil_cpu.py`,
  `tools/hil_seq.py`, `tools/hil_jack.py` (sandbox off for CoreAudio). Test the FM-1 yourself over MIDI + USB audio;
  say what could not be tested.

## Commit each completed change

- Begin with `git status --short --branch`. Preserve existing work, including untracked files. When a file contains unrelated edits, otage only your changes with `git add -p -- <path>`.
- For every implementation or documentation task, commit each coherent, verified change as you finish it. Include the tests, documentation, and build updates that belong to that change. Split independently reviewable changes into separate commits.
- Stage files by explicit path. Review the staged diff and its file list before committing. Keep local reference checkouts, session transcripts, and unrelated files out of the commit.

```sh
git add -- <changed-path> [<another-changed-path> ...]
git diff --cached --check
git diff --cached
git commit -m "<brief description of the change>"
```

- Check `git status --short --branch` after committing. In the handoff, give the commit hashes and subjects, checks run, and any verification still requiring a physical Zero. If a commit fails, resolve the failure or report the specific blocker.
- Keep commits local unless the user requests a push or publication.


### Real-time audio

- Preserve the established real-time rendering constraints.
- Do not introduce blocking I/O, unbounded work or avoidable allocations into audio callbacks.
- Evaluate audible and timing regressions against matched workloads and builds.
- Distinguish startup and intentional stream transitions from steady-state playback interruptions.
- Profile before optimizing.

### Branding/UI/Name
We should never use "Frodhes" or "Frodhes-Bark" in any user-facing UI - any firmware, plugin, UI, plugin API port, etc should report itself as "Bark-EP"; if hyphens are not allowed, use "BarkEP". When using a logo, the Bark-EP logo must be used, not the old Frodhes logo.

### Plug-in UI
All plugins (VST2, VST3, CLAP, LV2 and other if we have them) should use the "Bark-EP" branding and the stage red/smoke obsidian style we developed from the MPC plugin.

## Every change: test and document (a standing rule)

No change is finished until both are done, and the commit says what was tested: host tests (add or update a
script), the FM-1 over MIDI + USB audio, then `docs/MANUAL.md`, `README.md`, and the web emulator (`make web` ->
`web/dist/`). Commit and push often.

- Every commit message must include a `Release Notes:` section (before the `Tested:` block) with a short plain-English summary sentence and `- ` bullet points explaining what changed from the player's perspective (sound, controls, MIDI, hardware behavior, or bug fixes). `make publish` (`tools/publish.py`) parses these sections to build the GitHub release notes.


## Releases

Rolling releases use date versions (`YYYYMMDD.N` in `VERSION`): update `VERSION`, run `make test QUICK=0 && make pytest`,
run `make dist` (builds all 6 packages into `build/`) and `make web` (for `gh-pages`), preview the release notes with
`python3 tools/publish.py --print-notes`, and then run `make publish` (`tools/publish.py`), which validates `fmhub.json`,
pushes `main`, and creates/updates the `vYYYYMMDD.N` GitHub release with the generated summary, changelog bullets, and package list.
Confirm with the user before any outward-facing action (release, publishing the emulator).
