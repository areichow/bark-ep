#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-only
# The desktop plugin for Windows x64 (CLAP + VST3), cross-built on macOS (or Linux) with clang-cl + lld-link.
#
#   tools/plugin_win.sh setup    the toolchain, once: Homebrew llvm@20 + lld@20 (clang-cl, lld-link, llvm-lib/rc/mt/nm),
#                                xwin 0.10.0 (cargo) and its splat of the Windows SDK + MSVC CRT, x86_64 only, into
#                                .local/win-toolchain/sdk (~630 MB; xwin asks to accept Microsoft's licence: --accept-
#                                license is passed, read https://go.microsoft.com/fwlink/?LinkId=2086102 first)
#   tools/plugin_win.sh build    build/plugin-win/bundles/CLAP/Bark-EP.clap and VST3/Bark-EP.vst3/ + the test programs
#   tools/plugin_win.sh check    tools/plugin_depcheck.py windows: x86_64 PE, the CLAP / VST3 exports, only Windows'
#                                own DLLs imported (the static CRT: no VCRUNTIME, no UCRT DLLs)
#   tools/plugin_win.sh test     under wine in Docker (amd64, plugin/tests/docker/wine.Dockerfile): the coroutine, the
#                                window's controller, the view's self-test (Xvfb), the CLAP host's --selftest and a
#                                Gate D subset (CLASSIC, 44.1 kHz) against the host build's sha256. wine is not
#                                Windows: a pass is a smoke test, not a release check.
#   tools/plugin_win.sh pack     build/plugin-pkg/bark-ep-plugin-windows.zip (tools/plugin_pack.sh windows)
#   tools/plugin_win.sh all      build, check, pack
# On a Windows machine none of this is needed: cmake -S plugin -B build/plugin -G Ninja with clang-cl in PATH
# (CC=clang-cl CXX=clang-cl), plus the same dependencies (tools/plugin_deps.sh).
# Light: every build under nice -n 15 and build/cpuq.py when it exists; Docker under tools/lock.py DOCKER.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
MAIN="$(cd "$(git -C "$ROOT" rev-parse --path-format=absolute --git-common-dir)/.." && pwd)"
LOCAL="$MAIN/.local"
TC="$LOCAL/win-toolchain"
B="$ROOT/build/plugin-win"
SDK="${FRP_XWIN:-$TC/sdk}"
DEPS="${FRP_DEPS_DIR:-$LOCAL/plugin-deps}"
LLVM="${FRP_LLVM_BIN:-}"
LLD="${FRP_LLD_BIN:-}"
IMG=bark-ep-wine:bookworm-amd64
ACTION="${1:-}"
BUILD_RUN=(nice -n 15)
[ -f "$MAIN/build/cpuq.py" ] && BUILD_RUN=(python3 "$MAIN/build/cpuq.py" --why "plugin_win $ACTION" -- "${BUILD_RUN[@]}")
DOCKER_RUN=("${BUILD_RUN[@]}" docker)
[ -f "$MAIN/tools/lock.py" ] && DOCKER_RUN=(python3 "$MAIN/tools/lock.py" run DOCKER --why "plugin_win $ACTION" --wait 3600 -- "${DOCKER_RUN[@]}")

die() { echo "plugin_win: $*" >&2; exit 1; }

tool_dir() {
    local tool="$1" dir="$2" formula="$3" found
    if [ -n "$dir" ]; then
        [ -x "$dir/$tool" ] || return 1
        echo "$dir"
    elif command -v brew >/dev/null 2>&1 &&
         dir="$(brew --prefix "$formula" 2>/dev/null)/bin" && [ -x "$dir/$tool" ]; then
        echo "$dir"
    elif found="$(command -v "$tool")"; then
        dirname "$found"
    else
        return 1
    fi
}

sdk_ready() {
    [ -f "$SDK/sdk/include/um/windows.h" ] &&
    [ -f "$SDK/sdk/lib/um/x86_64/kernel32.lib" ] &&
    [ -f "$SDK/crt/lib/x86_64/libcmt.lib" ]
}

setup() {
    if [ "$(uname -s)" = Darwin ]; then
        tool_dir clang-cl "$LLVM" llvm@20 >/dev/null || brew install llvm@20
        tool_dir lld-link "$LLD" lld@20 >/dev/null || brew install lld@20
    fi
    LLVM="$(tool_dir clang-cl "$LLVM" llvm@20)" || die "install clang-cl and LLVM tools, or set FRP_LLVM_BIN"
    LLD="$(tool_dir lld-link "$LLD" lld@20)" || die "install lld-link, or set FRP_LLD_BIN"
    if ! sdk_ready; then
        local xwin
        xwin="$(command -v xwin || true)"
        if [ -z "$xwin" ]; then
            xwin="$TC/xwin-bin/bin/xwin"
        fi
        mkdir -p "$TC"
        if [ ! -x "$xwin" ]; then
            nice -n 15 cargo install xwin --version 0.10.0 --locked -j2 --root "$TC/xwin-bin"
        fi
        nice -n 15 "$xwin" --accept-license --arch x86_64 --cache-dir "$TC/xwin-cache" splat --output "$SDK"
        sdk_ready || die "the Windows SDK or static CRT is missing in $SDK"
        rm -rf "$TC/xwin-cache"
    fi
    echo "plugin_win: toolchain ready in $TC (clang-cl: $LLVM, lld-link: $LLD)"
}

build() {
    sdk_ready || die "run tools/plugin_win.sh setup first or set FRP_XWIN"
    LLVM="$(tool_dir clang-cl "$LLVM" llvm@20)" || die "install clang-cl and LLVM tools, or set FRP_LLVM_BIN"
    LLD="$(tool_dir lld-link "$LLD" lld@20)" || die "install lld-link, or set FRP_LLD_BIN"
    FRP_DEPS_DIR="$DEPS" sh "$ROOT/tools/plugin_deps.sh" --libs
    nice -n 15 cmake -S "$ROOT/plugin" -B "$B" -G Ninja -DCMAKE_TOOLCHAIN_FILE="$ROOT/plugin/cmake/win-x64-clangcl.cmake" \
        -DFRP_XWIN="$SDK" -DFRP_LLVM_BIN="$LLVM" -DFRP_LLD_BIN="$LLD" -DFRP_DEPS_DIR="$DEPS" \
        -DCMAKE_BUILD_TYPE=Release -DFRP_VERSION="${FRP_VERSION:-0.0.0-dev}"
    "${BUILD_RUN[@]}" cmake --build "$B" -j"${PLUGIN_J:-2}"
}

check() {
    LLVM="$(tool_dir llvm-objdump "$LLVM" llvm@20)" || [ -n "${FRP_OBJDUMP:-}" ] || die "install llvm-objdump or set FRP_OBJDUMP"
    FRP_OBJDUMP="${FRP_OBJDUMP:-$LLVM/llvm-objdump}" python3 "$ROOT/tools/plugin_depcheck.py" windows "$B/bundles"
}

pack() { FRP_DEPS_DIR="$DEPS" sh "$ROOT/tools/plugin_pack.sh" windows "$B"; }

wine_image() {
    docker image inspect "$IMG" >/dev/null 2>&1 && return 0
    "${DOCKER_RUN[@]}" build -q --platform linux/amd64 -t "$IMG" \
        -f "$ROOT/plugin/tests/docker/wine.Dockerfile" "$ROOT/plugin/tests/docker"
}

test_wine() {
    wine_image
    local T="$ROOT/build/plugin-win-test"
    rm -rf "$T"; mkdir -p "$T/out"
    # a Gate D subset: 44.1 kHz, every 8th MIDI-driven Gate R entry, against the host build with the plugin's switches
    # (HQ only, 24 voices), built for x86_64 here and run under Rosetta: the HQ paths give the same bits on every
    # platform (firmware/src/hq: no fused multiply-add, no reassociation)
    python3 - "$ROOT" "$T" <<'EOF'
import sys
from pathlib import Path
root, t = Path(sys.argv[1]), Path(sys.argv[2])
sys.path.insert(0, str(root / "tools"))
import gate_m, gate_d
midi, _ = gate_m.entries()
sub = gate_d.subset(midi, 8)
hq = gate_d.host_build("hq-x86_64", ["-DHQ_DEFAULT=1"], "x86_64")
z = lambda p: "Z:" + str(p)
with open(t / "renders.sh", "w") as f, open(t / "want.txt", "w") as w:
    for e in sub:
        n, script = e[0], root / e[1]
        want = gate_d.sha(gate_d.host_render(hq, n.replace("/", "_"), e[1], "x86_64"))
        o = t / "out" / (n.replace("/", "__") + ".wav")
        # the plugin in its test mode ms (gate_d.test_env); wine passes the variable on
        f.write(f'BARK_EP_PLUGIN_TEST=ms wine "$B/frp_clap_render.exe" "{z("$CLAP")}" "{z(script)}" "{z(o)}" --engine hq --block 512 >/dev/null 2>&1 || echo "render failed: {n}"\n')
        w.write(f"{n} {want}\n")
print(f"plugin_win: {len(sub)} Gate D renders under wine")
EOF
    sed -i.bak "s|\"Z:\$CLAP\"|\"Z:$B/bundles/CLAP/Bark-EP.clap\"|" "$T/renders.sh" && rm -f "$T/renders.sh.bak"
    cat > "$T/run.sh" <<EOF
set -u
B="$B"
cd "$T"
echo "== coroutine";  wine "\$B/frp_test_coro.exe" 2>&1 | tail -3
echo "== controller"; wine "\$B/frp_test_gui_ctl.exe" 2>&1 | grep -v '^PASS ' | tail -5
echo "== update";     rm -rf "$T/update-home"; wine "\$B/frp_test_update.exe" "Z:$T/update-home" 2>&1 | tail -5
echo "== view";       xvfb-run -a -s "-screen 0 1920x1200x24" wine "\$B/frp_gui_demo.exe" --selftest >/dev/null 2>&1; cat frp_gui_demo.log
echo "== clap host";  wine "\$B/frp_clap_render.exe" "Z:\$B/bundles/CLAP/Bark-EP.clap" --selftest 2>&1 | tail -4
echo "== gate d";     . "$T/renders.sh"
EOF
    "${DOCKER_RUN[@]}" run --rm --platform linux/amd64 -v "$ROOT:$ROOT" -v "$MAIN/.local:$MAIN/.local:ro" \
        "$IMG" bash "$T/run.sh" | tee "$T/log.txt"
    python3 - "$T" <<'EOF'
import hashlib, sys
from pathlib import Path
t = Path(sys.argv[1]); ok = bad = 0
for line in (t / "want.txt").read_text().splitlines():
    n, want = line.split()
    p = t / "out" / (n.replace("/", "__") + ".wav")
    got = hashlib.sha256(p.read_bytes()).hexdigest() if p.exists() else "MISSING"
    if got == want: ok += 1
    else: bad += 1; print(f"FAIL gate d {n}: {got[:12]} want {want[:12]}")
print(f"{'ok   ' if not bad else 'FAIL '} gate d under wine: {ok} identical, {bad} differ")
sys.exit(1 if bad else 0)
EOF
    grep -q "FAIL" "$T/log.txt" && { echo "plugin_win: failures above"; return 1; } || true
}

case "$ACTION" in
    setup) setup ;;
    build) build ;;
    check) check ;;
    test) test_wine ;;
    pack) pack ;;
    all) build; check; pack ;;
    *) sed -n '3,22p' "$0"; exit 2 ;;
esac
