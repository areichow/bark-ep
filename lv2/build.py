#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-only
"""Build Bark EP headless LV2 bundles (bark-ep.lv2) and Debian .deb packages (docs/LV2.md).

    python3 lv2/build.py [--target all|arm64|armhf|amd64|i386|native] [--version VER] [--slots 4] [--voices 16] [-j N]

Outputs (under build/lv2/ unless --out, plus versioned .deb files copied to build/):
    <out>/<arch>/bark-ep.lv2/{bark-ep.so,manifest.ttl,bark-ep.ttl,presets.ttl}
    <out>/bark-ep-lv2_<VER>_<arch>.deb
    build/bark-ep-lv2_<VER>_<arch>.deb  (when using default --out)
    <out>/lv2_host_test                 (when --tools is passed)
"""
import argparse
import concurrent.futures
import gzip
import hashlib
import io
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tarfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LV2_DIR = os.path.join(ROOT, "lv2")
PLUGIN_URI = "https://github.com/areichow/bark-ep#lv2"
PROJECT_URI = "https://github.com/areichow/bark-ep#project"
HOMEPAGE = "https://github.com/areichow/bark-ep"
MAINTAINER = "Bark EP Contributors <https://github.com/areichow/bark-ep>"
ZIG_SERIES = "0.17."
FIXED_MTIME = 1767225600  # 2026-01-01T00:00:00Z

# Target architectures: (zig triple, zig mcpu, coroutine assembly)
ARCH = {
    "arm64": ("aarch64-linux-gnu.2.31", "cortex_a53", "plugin/src/coro/coro_arm64.S"),
    "armhf": ("arm-linux-gnueabihf.2.31", "cortex_a53", "plugin/src/coro/coro_arm32.S"),
    "amd64": ("x86_64-linux-gnu.2.31", "x86_64", "plugin/src/coro/coro_x86_64.S"),
    "i386": ("x86-linux-gnu.2.31", "pentiumpro", "plugin/src/coro/coro_x86.S"),
}

ENGINE_FLAGS = [
    "-O2", "-std=gnu11", "-ffp-contract=off", "-fvisibility=hidden", "-fPIC",
    "-Wall", "-Wno-unused-function", "-Wno-unused-variable",
]
WRAPPER_FLAGS = [
    "-O2", "-std=gnu11", "-ffp-contract=off", "-fvisibility=hidden", "-fPIC",
    "-ffunction-sections", "-fdata-sections", "-Wall", "-Wextra",
]

# Stable LV2 port symbols keyed by FRP_PARAMS[i].id
SYMBOLS = {
    0: "type",
    1: "drive",
    2: "trem_sw",
    3: "trem_depth",
    4: "trem_rate",
    5: "trem_sync",
    6: "trem_mode",
    7: "trem_shape",
    8: "chorus_sw",
    9: "chorus_depth",
    10: "chorus_speed",
    11: "chorus_sync",
    12: "chorus_fdbk",
    13: "delay_sw",
    14: "delay_mix",
    15: "delay_time",
    16: "delay_sync",
    17: "delay_fdbk",
    18: "delay_tone",
    19: "reverb_mix",
    20: "tone",
    21: "bark",
    22: "bell",
    23: "hammer",
    24: "decay",
    25: "release",
    26: "noise",
    27: "spread",
    28: "phaser_sw",
    29: "phaser_depth",
    30: "phaser_speed",
    31: "phaser_sync",
    32: "phaser_fdbk",
    33: "comp_sw",
    34: "comp_thresh",
    35: "comp_attack",
    36: "comp_release",
    37: "level",
    38: "comp_ratio",
    39: "comp_makeup",
    40: "filter_type",
    41: "filter_cutoff",
    42: "filter_reso",
    43: "filter_lfo",
    44: "lfo_shape",
    45: "lfo_rate",
    46: "lfo_sync",
    47: "lfo_retrig",
    48: "drive_tone",
    49: "drive_mix",
    50: "drive_type",
    51: "reverb_decay",
    52: "reverb_tone",
    53: "reverb_predelay",
    54: "motor_sw",
    55: "motor_depth",
    56: "motor_speed",
    57: "motor_shape",
    58: "motor_sync",
    59: "reverb_type",
    60: "reverb_size",
    61: "reverb_mod",
    62: "reverb_locut",
    63: "eq_low",
    64: "eq_mid",
    65: "eq_mid_freq",
    66: "eq_high",
    0x10001: "tune",
    0x10002: "preset",
    0x10003: "sustain",
    0x10004: "fx_bypass",
    0x10005: "vel_resp",
    0x10006: "vel_curve",
    0x10007: "vel_point",
    0x10008: "vel_in",
    0x10009: "vel_out",
    0x1000A: "bk_vel_offset",
}

GROUP_SLUGS = {
    "Voice": "voice",
    "Drive": "drive",
    "Tremolo": "tremolo",
    "Chorus": "chorus",
    "Delay": "delay",
    "Reverb": "reverb",
    "Phaser": "phaser",
    "Compressor": "compressor",
    "Filter": "filter",
    "Motor": "motor",
    "EQ": "eq",
    "Preset": "preset",
    "Performance": "performance",
}


def log(msg):
    print(msg, flush=True)


def die(msg, code=1):
    print("lv2/build.py: " + msg, file=sys.stderr, flush=True)
    sys.exit(code)


def read_default_version():
    vpath = os.path.join(ROOT, "VERSION")
    if os.path.isfile(vpath):
        v = open(vpath, encoding="utf-8").read().strip()
        if v:
            return v
    return "0.0.0-dev"


def host_deb_arch():
    m = platform.machine().lower()
    if m in ("x86_64", "amd64"):
        return "amd64"
    if re.fullmatch(r"i[3-6]86|x86", m):
        return "i386"
    if m in ("aarch64", "arm64"):
        return "arm64"
    if m.startswith("arm"):
        return "armhf"
    die("unsupported host architecture for native target: " + m, 2)


def find_zig(out_dir):
    cache = os.path.join(out_dir, ".zig-cache")
    os.makedirs(cache, exist_ok=True)
    env = os.environ.copy()
    env.setdefault("ZIG_GLOBAL_CACHE_DIR", cache)
    env.setdefault("ZIG_LOCAL_CACHE_DIR", cache)

    z = os.environ.get("ZIG") or shutil.which("zig")
    if z:
        argv = [z]
    else:
        sdk = os.environ.get("MPC_SDK") or os.path.join(ROOT, ".local", "mpc-sdk")
        zigenv_py = os.path.join(sdk, ".sdk-tools", "zigenv", "bin", "python")
        if os.path.isfile(zigenv_py):
            argv = [zigenv_py, "-m", "ziglang"]
        elif os.path.isdir(os.path.join(sdk, "tools")):
            sys.path.insert(0, os.path.join(sdk, "tools"))
            import build as sdkbuild  # noqa: E402
            argv = sdkbuild.find_zig(None)
        else:
            die("zig not found (install zig, set $ZIG, or provide .local/mpc-sdk)", 2)

    p = subprocess.run(argv + ["version"], capture_output=True, text=True, env=env)
    ver = p.stdout.strip()
    if p.returncode or not ver:
        die("zig does not run (%s): %s" % (" ".join(argv), p.stderr.strip()), 2)
    if not ver.startswith(ZIG_SERIES):
        log("WARNING: zig %s (tested with %sx)" % (ver, ZIG_SERIES))
    return argv, ver, env


def newest(paths):
    t = 0.0
    for p in paths:
        if os.path.isdir(p):
            for r, _d, fs in os.walk(p):
                for f in fs:
                    t = max(t, os.path.getmtime(os.path.join(r, f)))
        elif os.path.isfile(p):
            t = max(t, os.path.getmtime(p))
    return t


class Job:
    def __init__(self, out, argv, deps_t, env, cmd_path=None):
        self.out, self.argv, self.deps_t, self.env = out, argv, deps_t, env
        self.cmd = cmd_path or (out + ".cmd")

    def stale(self):
        cmd = self.cmd
        if not os.path.isfile(self.out) or not os.path.isfile(cmd):
            return True
        if open(cmd, encoding="utf-8").read() != "\0".join(self.argv):
            return True
        return os.path.getmtime(self.out) < self.deps_t

    def run(self):
        os.makedirs(os.path.dirname(self.out), exist_ok=True)
        os.makedirs(os.path.dirname(self.cmd), exist_ok=True)
        nice = ["nice", "-n", "15"] if shutil.which("nice") else []
        p = subprocess.run(nice + self.argv, capture_output=True, text=True, env=self.env)
        if p.returncode:
            return "%s\n$ %s\n%s" % (os.path.basename(self.out), " ".join(self.argv), (p.stdout + p.stderr)[-6000:])
        with open(self.cmd, "w", encoding="utf-8") as f:
            f.write("\0".join(self.argv))
        return None


def run_jobs(jobs, n):
    todo = [j for j in jobs if j.stale()]
    if not todo:
        return
    with concurrent.futures.ThreadPoolExecutor(max_workers=n) as ex:
        for err in ex.map(lambda j: j.run(), todo):
            if err:
                die("compile failed: " + err)


def load_metadata(out_dir, zig, zig_env, args):
    """Build and run lv2/src/meta_dump.c on the host to obtain exact params, texts, and factory presets."""
    cc = os.environ.get("CC") or shutil.which("cc")
    cc_argv = [cc] if cc else zig + ["cc"]
    exe = os.path.join(out_dir, "meta_dump")
    src = os.path.join(LV2_DIR, "src", "meta_dump.c")
    deps_t = newest([
        src,
        os.path.join(ROOT, "firmware", "src"),
        os.path.join(ROOT, "firmware", "gen"),
        os.path.join(ROOT, "move", "move_presets.h"),
        os.path.join(ROOT, "plugin", "gen", "params_map.h"),
    ])
    defs = [
        "-DFR_VOICES=%du" % args.voices,
        "-DFRP_VOICES=%du" % args.voices,
        "-DFR_HQ=1",
        "-DFR_BYP_KEEP_CMP=1",
        "-DFR_REV_HQ=1",
        "-DDINGHY_HOST",
        '-DAPP_VER="dev"',
    ]
    inc = [
        "-I" + os.path.join(ROOT, "firmware", "src"),
        "-I" + os.path.join(ROOT, "firmware", "gen"),
    ]
    job = Job(exe, cc_argv + ["-O1", "-w"] + defs + inc + ["-o", exe, src, "-lm"], deps_t, zig_env)
    run_jobs([job], 1)
    p = subprocess.run([exe], capture_output=True, text=True, check=True)
    meta = json.loads(p.stdout)
    if len(meta["params"]) != 77 or meta["n_app"] != 67:
        die("unexpected metadata count: n_param=%d n_app=%d" % (len(meta["params"]), meta["n_app"]))
    missing = [d["id"] for d in meta["params"] if d["id"] not in SYMBOLS]
    if missing:
        die("missing LV2 symbol(s) for param id(s): %s" % missing)
    return meta


def ttl_str(s):
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n") + '"'


def lv2_versions(ver):
    nums = [int(x) for x in re.findall(r"\d+", ver.split("-")[0])]
    if len(nums) >= 3:
        return nums[1], nums[2]
    if len(nums) == 2:
        return nums[0], nums[1]
    if len(nums) == 1:
        return nums[0], 0
    return 0, 0


def generate_ttls(bundle_dir, meta, version):
    os.makedirs(bundle_dir, exist_ok=True)
    minor_v, micro_v = lv2_versions(version)
    params = meta["params"]
    presets = meta["presets"]
    boot_vals = presets[0]["values"]  # F01 STAGE 77 boot defaults

    # ---- manifest.ttl
    man = [
        "@prefix lv2:  <http://lv2plug.in/ns/lv2core#> .",
        "@prefix pset: <http://lv2plug.in/ns/ext/presets#> .",
        "@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .",
        "",
        f"<{PLUGIN_URI}>",
        "    a lv2:Plugin , lv2:InstrumentPlugin ;",
        "    lv2:binary <bark-ep.so> ;",
        "    rdfs:seeAlso <bark-ep.ttl> , <presets.ttl> .",
        "",
    ]
    for pr in presets:
        puri = f"https://github.com/areichow/bark-ep#preset_{pr['tag'].lower()}"
        man += [
            f"<{puri}>",
            "    a pset:Preset ;",
            f"    lv2:appliesTo <{PLUGIN_URI}> ;",
            f"    rdfs:label {ttl_str(pr['label'])} ;",
            "    rdfs:seeAlso <presets.ttl> .",
            "",
        ]
    with open(os.path.join(bundle_dir, "manifest.ttl"), "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(man))

    # ---- bark-ep.ttl
    ttl = [
        "@prefix atom:  <http://lv2plug.in/ns/ext/atom#> .",
        "@prefix doap:  <http://usefulinc.com/ns/doap#> .",
        "@prefix foaf:  <http://xmlns.com/foaf/0.1/> .",
        "@prefix lv2:   <http://lv2plug.in/ns/lv2core#> .",
        "@prefix midi:  <http://lv2plug.in/ns/ext/midi#> .",
        "@prefix pg:    <http://lv2plug.in/ns/ext/port-groups#> .",
        "@prefix rdf:   <http://www.w3.org/1999/02/22-rdf-syntax-ns#> .",
        "@prefix rdfs:  <http://www.w3.org/2000/01/rdf-schema#> .",
        "@prefix state: <http://lv2plug.in/ns/ext/state#> .",
        "@prefix time:  <http://lv2plug.in/ns/ext/time#> .",
        "@prefix units: <http://lv2plug.in/ns/extensions/units#> .",
        "@prefix urid:  <http://lv2plug.in/ns/ext/urid#> .",
        "",
        f"<{PROJECT_URI}>",
        "    a doap:Project ;",
        '    doap:name "Bark-EP" ;',
        f"    doap:homepage <{HOMEPAGE}> ;",
        "    doap:maintainer [",
        "        a foaf:Agent ;",
        '        foaf:name "Bark EP Contributors" ;',
        f"        foaf:homepage <{HOMEPAGE}> ;",
        "    ] .",
        "",
        "<https://github.com/areichow/bark-ep#group_out>",
        "    a pg:StereoGroup , pg:OutputGroup ;",
        '    lv2:symbol "out" ;',
        '    lv2:name "Stereo Out" .',
        "",
    ]

    seen_groups = []
    for d in params:
        g = d["group"]
        if g not in seen_groups:
            seen_groups.append(g)
            slug = GROUP_SLUGS[g]
            ttl += [
                f"<https://github.com/areichow/bark-ep#group_{slug}>",
                "    a pg:InputGroup , pg:Group ;",
                f'    lv2:symbol "{slug}" ;',
                f"    lv2:name {ttl_str(g)} .",
                "",
            ]

    ttl += [
        f"<{PLUGIN_URI}>",
        "    a lv2:Plugin , lv2:InstrumentPlugin ;",
        f"    lv2:project <{PROJECT_URI}> ;",
        "    lv2:binary <bark-ep.so> ;",
        '    doap:name "Bark-EP" ;',
        "    doap:license <http://opensource.org/licenses/GPL-3.0> ;",
        f"    lv2:minorVersion {minor_v} ;",
        f"    lv2:microVersion {micro_v} ;",
        "    lv2:requiredFeature urid:map ;",
        "    lv2:optionalFeature lv2:hardRTCapable , state:loadDefaultState ;",
        "    lv2:extensionData state:interface ;",
        "    pg:mainOutput <https://github.com/areichow/bark-ep#group_out> ;",
        "    lv2:port [",
        "        a lv2:InputPort , atom:AtomPort ;",
        "        atom:bufferType atom:Sequence ;",
        "        atom:supports midi:MidiEvent , time:Position ;",
        "        lv2:designation lv2:control ;",
        "        lv2:index 0 ;",
        '        lv2:symbol "midi_in" ;',
        '        lv2:name "MIDI In" ;',
        "    ] , [",
        "        a lv2:OutputPort , lv2:AudioPort ;",
        "        lv2:index 1 ;",
        '        lv2:symbol "audio_out_l" ;',
        '        lv2:name "Audio Out L" ;',
        "        pg:group <https://github.com/areichow/bark-ep#group_out> ;",
        "        lv2:designation pg:left ;",
        "    ] , [",
        "        a lv2:OutputPort , lv2:AudioPort ;",
        "        lv2:index 2 ;",
        '        lv2:symbol "audio_out_r" ;',
        '        lv2:name "Audio Out R" ;',
        "        pg:group <https://github.com/areichow/bark-ep#group_out> ;",
        "        lv2:designation pg:right ;",
        "    ]",
    ]

    for idx, d in enumerate(params):
        port_idx = 3 + idx
        sym = SYMBOLS[d["id"]]
        slug = GROUP_SLUGS[d["group"]]
        if d["id"] == 0x10001:  # FRP_ID_TUNE: signed cents -50..+50
            lo, hi, dflt = -50, 50, 0
        elif d["id"] == 0x1000A:  # FRP_ID_BKVEL: signed velocity offset -64..+64
            lo, hi, dflt = -64, 64, 0
        elif idx < meta["n_app"]:
            lo, hi, dflt = 0, d["hi"], int(boot_vals[idx])
        else:
            lo, hi, dflt = 0, d["hi"], int(d["def"])

        props = ["lv2:integer"]
        if d["hi"] == 1:
            props.append("lv2:toggled")
        if d["stepped"]:
            props.append("lv2:enumeration")

        lines = [
            "    , [",
            "        a lv2:InputPort , lv2:ControlPort ;",
            f"        lv2:index {port_idx} ;",
            f"        lv2:symbol {ttl_str(sym)} ;",
            f"        lv2:name {ttl_str(d['name'])} ;",
            f"        pg:group <https://github.com/areichow/bark-ep#group_{slug}> ;",
            f"        lv2:minimum {lo} ;",
            f"        lv2:maximum {hi} ;",
            f"        lv2:default {dflt} ;",
            f"        lv2:portProperty {' , '.join(props)} ;",
        ]
        if d["id"] == 0x10001:
            lines.append("        units:unit units:cent ;")
        if d["stepped"]:
            sps = [
                f"[ rdfs:label {ttl_str(d['texts'][v])} ; rdf:value {v} ]"
                for v in range(d["hi"] + 1)
            ]
            lines.append("        lv2:scalePoint")
            for k, sp in enumerate(sps):
                sep = " ;" if k + 1 == len(sps) else " ,"
                lines.append(f"            {sp}{sep}")
        if d["cc"] > 0:
            lines += [
                "        midi:binding [",
                "            a midi:Controller ;",
                f"            midi:controllerNumber {d['cc']} ;",
                "        ] ;",
            ]
        lines.append("    ]")
        ttl.extend(lines)

    ttl.append("    .")
    ttl.append("")
    with open(os.path.join(bundle_dir, "bark-ep.ttl"), "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(ttl))

    # ---- presets.ttl
    pttl = [
        "@prefix lv2:  <http://lv2plug.in/ns/lv2core#> .",
        "@prefix pset: <http://lv2plug.in/ns/ext/presets#> .",
        "@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .",
        "",
    ]
    for pr in presets:
        puri = f"https://github.com/areichow/bark-ep#preset_{pr['tag'].lower()}"
        pttl += [
            f"<{puri}>",
            "    a pset:Preset ;",
            f"    lv2:appliesTo <{PLUGIN_URI}> ;",
            f"    rdfs:label {ttl_str(pr['label'])} ;",
            "    lv2:port",
        ]
        vals = pr["values"]
        for i in range(meta["n_app"]):
            sym = SYMBOLS[params[i]["id"]]
            end = " ." if i + 1 == meta["n_app"] else " ,"
            pttl.append(f"        [ lv2:symbol {ttl_str(sym)} ; pset:value {vals[i]} ]{end}")
        pttl.append("")
    with open(os.path.join(bundle_dir, "presets.ttl"), "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(pttl))


def build_arch(arch, zig, zig_env, args, out_dir, meta):
    t, cpu, coro_rel = ARCH[arch]
    tgt = ["-target", t, "-mcpu=" + cpu]
    lto = [] if args.no_lto else ["-flto=full"]
    defs = [
        "-DFR_VOICES=%du" % args.voices,
        "-DFRP_VOICES=%du" % args.voices,
        "-DFRP_SLOTS=%du" % args.slots,
        "-DFR_HQ=1",
        "-DFR_BYP_KEEP_CMP=1",
        "-DFR_REV_HQ=1",
        '-DAPP_VER="%s"' % args.version,
    ]
    src_t = newest([
        os.path.join(ROOT, p) for p in (
            "firmware/src", "firmware/gen", "plugin/src", "plugin/compat",
            "plugin/gen", "move/move_presets.h", "lv2/include", "lv2/src", "lv2/exports.map",
        )
    ])
    inc_slot = ["-I" + os.path.join(ROOT, p) for p in ("plugin/compat", "firmware/src", "firmware/gen")]
    inc_eng = ["-I" + os.path.join(ROOT, p) for p in ("plugin/src", "plugin/gen", "firmware/src")]
    inc_lv2 = ["-I" + os.path.join(LV2_DIR, "include")] + inc_eng

    obj = os.path.join(out_dir, "obj", arch)
    ccc = zig + ["cc"]
    jobs, objs = [], []

    for n in range(args.slots):
        o = os.path.join(obj, "slot%d.o" % n)
        jobs.append(Job(
            o,
            ccc + tgt + ENGINE_FLAGS + lto + defs + ["-DFRP_SLOT=%d" % n] + inc_slot +
            ["-c", os.path.join(ROOT, "plugin/src/engine_unit.c"), "-o", o],
            src_t, zig_env,
        ))
        objs.append(o)

    for s in ("plugin/src/bridge.c", "plugin/src/frp_paths.c"):
        o = os.path.join(obj, os.path.basename(s)[:-2] + ".o")
        jobs.append(Job(
            o,
            ccc + tgt + ENGINE_FLAGS + defs + inc_eng + ["-c", os.path.join(ROOT, s), "-o", o],
            src_t, zig_env,
        ))
        objs.append(o)

    o_coro = os.path.join(obj, os.path.basename(coro_rel)[:-2] + ".o")
    jobs.append(Job(
        o_coro,
        ccc + tgt + ["-fPIC", "-c", os.path.join(ROOT, coro_rel), "-o", o_coro],
        src_t, zig_env,
    ))
    objs.append(o_coro)

    o_lv2 = os.path.join(obj, "bark-ep_lv2.o")
    jobs.append(Job(
        o_lv2,
        ccc + tgt + WRAPPER_FLAGS + defs + inc_lv2 +
        ["-c", os.path.join(LV2_DIR, "src", "bark-ep_lv2.c"), "-o", o_lv2],
        src_t, zig_env,
    ))
    objs.append(o_lv2)

    log("%-6s compile %d objects (-j%d, %d slots, %d voices)" % (arch, len(jobs), args.jobs, args.slots, args.voices))
    run_jobs(jobs, args.jobs)

    bundle = os.path.join(out_dir, arch, "bark-ep.lv2")
    so_path = os.path.join(bundle, "bark-ep.so")
    exports_map = os.path.join(LV2_DIR, "exports.map")
    link = (
        ccc + tgt + ["-shared", "-fPIC", "-O2"] + lto + objs +
        ["-o", so_path, "-Wl,--gc-sections", "-Wl,-s",
         "-Wl,--version-script=" + exports_map, "-Wl,-z,noexecstack",
         "-lpthread", "-lm"]
    )
    run_jobs([Job(so_path, link, max(src_t, newest(objs)), zig_env,
                 cmd_path=os.path.join(obj, "bark-ep.so.cmd"))], 1)
    generate_ttls(bundle, meta, args.version)
    log("%-6s bundle -> %s (%.1f MB)" % (arch, os.path.relpath(bundle, ROOT), os.path.getsize(so_path) / 1e6))
    return bundle


def _tar_gz_bytes(entries):
    """Create a deterministic gzip-compressed tar archive from (arcname, is_dir, mode, data) tuples."""
    tar_buf = io.BytesIO()
    with tarfile.open(fileobj=tar_buf, mode="w", format=tarfile.USTAR_FORMAT) as tf:
        for arcname, is_dir, mode, data in entries:
            ti = tarfile.TarInfo(name=arcname)
            ti.mtime = FIXED_MTIME
            ti.uid = 0
            ti.gid = 0
            ti.uname = "root"
            ti.gname = "root"
            ti.mode = mode
            if is_dir:
                ti.type = tarfile.DIRTYPE
                ti.size = 0
                tf.addfile(ti)
            else:
                ti.type = tarfile.REGTYPE
                ti.size = len(data)
                tf.addfile(ti, io.BytesIO(data))
    gz_buf = io.BytesIO()
    with gzip.GzipFile(filename="", mode="wb", fileobj=gz_buf, compresslevel=9, mtime=0) as gz:
        gz.write(tar_buf.getvalue())
    return gz_buf.getvalue()


def _ar_pack(members):
    """Pack (name, data) pairs into a standard Debian ar archive."""
    out = bytearray(b"!<arch>\n")
    for name, data in members:
        hdr = (
            f"{name:<16}"
            f"{FIXED_MTIME:<12}"
            f"{0:<6}"
            f"{0:<6}"
            f"{'100644':<8}"
            f"{len(data):<10}"
            "`\n"
        ).encode("ascii")
        assert len(hdr) == 60
        out.extend(hdr)
        out.extend(data)
        if len(data) & 1:
            out.extend(b"\n")
    return bytes(out)


COPYRIGHT_TEXT = (
    "Format: https://www.debian.org/doc/packaging-manuals/copyright-format/1.0/\n"
    "Upstream-Name: bark-ep\n"
    f"Source: {HOMEPAGE}\n\n"
    "Files: usr/lib/lv2/bark-ep.lv2/*\n"
    "Copyright: 2026 Bark EP Contributors, Leonardo Mirabal, Leo Kuroshita, zvenson\n"
    "License: GPL-3.0-only\n"
    " This program is free software: you can redistribute it and/or modify\n"
    " it under the terms of the GNU General Public License as published by\n"
    " the Free Software Foundation, version 3 of the License.\n"
    " .\n"
    " On Debian systems, the complete text of the GNU General Public License\n"
    " version 3 can be found in /usr/share/common-licenses/GPL-3.\n\n"
    "Files: lv2/include/lv2/*\n"
    "Copyright: 2000-2020 David Robillard, Steve Harris, Richard W.E. Furse,\n"
    " Paul Barton-Davis, Stefan Westerfeld, Gabriel M. Beddingfield, Leonard Ritter\n"
    "License: ISC\n"
)


def build_deb(arch, bundle_dir, version, out_dir):
    deb_name = f"bark-ep-lv2_{version}_{arch}.deb"
    deb_path = os.path.join(out_dir, deb_name)

    so_bytes = open(os.path.join(bundle_dir, "bark-ep.so"), "rb").read()
    man_bytes = open(os.path.join(bundle_dir, "manifest.ttl"), "rb").read()
    ttl_bytes = open(os.path.join(bundle_dir, "bark-ep.ttl"), "rb").read()
    pre_bytes = open(os.path.join(bundle_dir, "presets.ttl"), "rb").read()
    cpy_bytes = COPYRIGHT_TEXT.encode("utf-8")

    files = [
        ("usr/lib/lv2/bark-ep.lv2/bark-ep.so", 0o755, so_bytes),
        ("usr/lib/lv2/bark-ep.lv2/bark-ep.ttl", 0o644, ttl_bytes),
        ("usr/lib/lv2/bark-ep.lv2/manifest.ttl", 0o644, man_bytes),
        ("usr/lib/lv2/bark-ep.lv2/presets.ttl", 0o644, pre_bytes),
        ("usr/share/doc/bark-ep-lv2/copyright", 0o644, cpy_bytes),
    ]
    dirs = [
        "./",
        "./usr/",
        "./usr/lib/",
        "./usr/lib/lv2/",
        "./usr/lib/lv2/bark-ep.lv2/",
        "./usr/share/",
        "./usr/share/doc/",
        "./usr/share/doc/bark-ep-lv2/",
    ]
    data_entries = [(d, True, 0o755, b"") for d in dirs] + [
        ("./" + rel, False, mode, blob) for rel, mode, blob in sorted(files)
    ]
    data_tgz = _tar_gz_bytes(data_entries)

    installed_kb = max(1, (sum(len(blob) for _, _, blob in files) + 1023) // 1024)
    control_txt = (
        "Package: bark-ep-lv2\n"
        f"Version: {version}\n"
        f"Architecture: {arch}\n"
        f"Maintainer: {MAINTAINER}\n"
        f"Installed-Size: {installed_kb}\n"
        "Depends: libc6 (>= 2.31)\n"
        "Provides: lv2-plugin\n"
        "Section: sound\n"
        "Priority: optional\n"
        f"Homepage: {HOMEPAGE}\n"
        "Description: Bark EP physically modeled electric piano, vibraphone, and marimba (LV2)\n"
        " Pure physical-modeling synthesis engine (Rhodes, Wurlitzer 140B/200A,\n"
        " vibraphone, and marimba) with studio stereo effects and 70 factory presets,\n"
        " packaged as a headless LV2 instrument plugin for embedded LVGL and Linux hosts.\n"
    ).encode("utf-8")

    md5_txt = "".join(
        f"{hashlib.md5(blob).hexdigest()}  {rel}\n"
        for rel, _mode, blob in sorted(files)
    ).encode("utf-8")

    ctrl_tgz = _tar_gz_bytes([
        ("./", True, 0o755, b""),
        ("./control", False, 0o644, control_txt),
        ("./md5sums", False, 0o644, md5_txt),
    ])

    deb_bytes = _ar_pack([
        ("debian-binary", b"2.0\n"),
        ("control.tar.gz", ctrl_tgz),
        ("data.tar.gz", data_tgz),
    ])
    with open(deb_path, "wb") as f:
        f.write(deb_bytes)

    default_out = os.path.abspath(os.path.join(ROOT, "build", "lv2"))
    if os.path.abspath(out_dir) == default_out:
        top_deb = os.path.join(ROOT, "build", deb_name)
        shutil.copyfile(deb_path, top_deb)

    log("%-6s deb    -> %s (%.1f MB, sha256 %s)" % (
        arch, os.path.relpath(deb_path, ROOT), len(deb_bytes) / 1e6,
        hashlib.sha256(deb_bytes).hexdigest()[:16],
    ))
    return deb_path


def build_host_tool(out_dir, zig, zig_env):
    cc = os.environ.get("CC") or shutil.which("cc")
    cc_argv = [cc] if cc else zig + ["cc"]
    src = os.path.join(LV2_DIR, "tests", "lv2_host_test.c")
    exe = os.path.join(out_dir, "lv2_host_test")
    deps_t = newest([src, os.path.join(LV2_DIR, "include"), os.path.join(ROOT, "plugin", "gen")])
    argv = cc_argv + [
        "-O2", "-std=gnu11", "-Wall", "-Wextra",
        "-I" + os.path.join(LV2_DIR, "include"),
        "-I" + os.path.join(ROOT, "plugin", "gen"),
        "-o", exe, src, "-ldl", "-lm",
    ]
    run_jobs([Job(exe, argv, deps_t, zig_env)], 1)
    log("tool   -> %s" % os.path.relpath(exe, ROOT))
    return exe


def main():
    ap = argparse.ArgumentParser(description="Build Bark EP headless LV2 bundles and .deb installers (docs/LV2.md)")
    ap.add_argument("--target", default="all", choices=["all", *ARCH, "native"])
    ap.add_argument("--version", default=read_default_version(), help="Debian/LV2 version (default: VERSION)")
    ap.add_argument("--slots", type=int, default=4, help="engine instance slots 1..16 (default: 4 for CM0)")
    ap.add_argument("--voices", type=int, default=16, help="polyphony voices per engine (default: 16)")
    ap.add_argument("-j", "--jobs", type=int, default=2, help="parallel compiler jobs")
    ap.add_argument("--out", default=os.path.join(ROOT, "build", "lv2"), help="output directory")
    ap.add_argument("--no-lto", action="store_true", help="disable -flto=full (faster builds, larger .so)")
    ap.add_argument("--tools", action="store_true", help="compile native lv2_host_test harness")
    args = ap.parse_args()

    if not re.fullmatch(r"[0-9][0-9A-Za-z.+:~-]*", args.version):
        die("--version must be a valid Debian version (starts with digit; got %r)" % args.version, 2)
    if not (1 <= args.slots <= 16):
        die("--slots must be in 1..16", 2)
    if args.voices < 1 or args.voices > 32:
        die("--voices must be in 1..32", 2)

    out_dir = os.path.abspath(args.out)
    os.makedirs(out_dir, exist_ok=True)
    zig, zver, zig_env = find_zig(out_dir)

    archs = list(ARCH) if args.target == "all" else [
        host_deb_arch() if args.target == "native" else args.target
    ]
    log("Bark EP LV2 %s: zig %s, targets=%s, slots=%d, voices=%d" % (
        args.version, zver, ",".join(archs), args.slots, args.voices))

    meta = load_metadata(out_dir, zig, zig_env, args)
    for arch in archs:
        bundle = build_arch(arch, zig, zig_env, args, out_dir, meta)
        build_deb(arch, bundle, args.version, out_dir)

    if args.tools:
        build_host_tool(out_dir, zig, zig_env)
    return 0


if __name__ == "__main__":
    sys.exit(main())
