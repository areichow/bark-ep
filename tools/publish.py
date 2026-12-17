#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-only
"""Validate fmhub.json and publish a Bark-EP rolling release to GitHub.

The FM-1 Firmware Hub (https://thefirmwarehub.com) polls GitHub releases and fmhub.json
every ~3 hours automatically — so publishing a tagged GitHub release with the versioned
.fwsc assets attached updates the Firmware Hub card without any manual submission.

Usage:
  tools/publish.py --check-only              # Validate fmhub.json, card image, and repo readiness
  tools/publish.py --print-notes             # Preview generated user-facing release notes and exit
  tools/publish.py --dry-run                 # Validate and print the publish commands without running them
  tools/publish.py [--notes-file FILE]       # Validate, build (make dist), push main, create GitHub release
  tools/publish.py --no-build [--notes TEXT] # Publish already-built artifacts in build/
"""
import argparse
import io
import json
import os
import re
import struct
import subprocess
import sys
import tarfile
import zipfile
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FMHUB = ROOT / "fmhub.json"
VERSION_FILE = ROOT / "VERSION"
BUILD = ROOT / "build"
LV2_ELF = {
    "arm64": (2, 183),  # ELFCLASS64, EM_AARCH64
    "armhf": (1, 40),   # ELFCLASS32, EM_ARM
    "amd64": (2, 62),   # ELFCLASS64, EM_X86_64
    "i386": (1, 3),     # ELFCLASS32, EM_386
}
WINDOWS_ZIP = "bark-ep-plugin-windows.zip"

ALLOWED_TOP = {"what", "author", "kinds", "play", "editor", "cheat", "image", "color", "sounds", "smk37", "verify"}
ALLOWED_SMK = {"what", "image", "install", "guide"}
ALLOWED_KINDS = {"synth", "groove", "drums", "chords", "tracker", "other"}
AUDIO_EXTS = (".wav", ".aif", ".aiff", ".flac", ".mp3", ".ogg", ".syx", ".sf2")
FORBIDDEN_TEXT_RE = re.compile(r"[<>{}`]|https?://|\b\w+\.(com|org|net|io|dev)\b", re.I)

VERSION_BUMP_RE = re.compile(r"^(?:version\s+)?bump(?:\s+version)?\s+to\s+v?\d[\w.-]*$", re.I)
TRAILER_SUMMARY_RE = re.compile(r"^release[- ]summary:\s*(.*)$", re.I)
TRAILER_NOTE_RE = re.compile(r"^release[- ]note:\s*(.*)$", re.I)
SECTION_START_RE = re.compile(r"^(?:release[- ]notes?|user\s+impact):\s*(.*)$", re.I)
SECTION_STOP_RE = re.compile(
    r"^(?:tested|verified|verification|checks?|build|implementation|technical|details|files?|notes?|"
    r"signed-off-by|co-authored-by|authored-by|reviewed-by|acked-by|change-id|fixes|closes|refs)"
    r"(?:\s*\([^)]*\))?\s*:",
    re.I,
)
BULLET_RE = re.compile(r"^\s{0,3}(?:[-*]|\d+\.)\s+(.*)$")
FIX_LEAD_RE = re.compile(r"^(?:fix(?:ed|es)?|resolv(?:e|ed|es)|correct(?:ed|s)?|prevent(?:ed|s)?|repair(?:ed|s)?)\b", re.I)
FIX_PHRASE_RE = re.compile(
    r"\b(?:bug\s+fix|feedback\s+loop|self-oscillat|crash|overflow|corrupt|clipping|underrun)\b", re.I
)
FEATURE_LEAD_RE = re.compile(
    r"^(?:add(?:ed|s)?|new\b|support(?:ed|s)?|enabl(?:e|ed|es)|implement(?:ed|s)?|improv(?:e|ed|es)|"
    r"mov(?:e|ed|es)|includ(?:e|ed|es)|introduc(?:e|ed|es)|expand(?:ed|s)?|updat(?:e|ed|es))",
    re.I,
)
GERUND_MAP = {
    "add": "adding",
    "added": "adding",
    "bring": "bringing",
    "brought": "bringing",
    "calibrate": "calibrating",
    "calibrated": "calibrating",
    "clean": "cleaning",
    "correct": "correcting",
    "corrected": "correcting",
    "document": "documenting",
    "documented": "documenting",
    "enable": "enabling",
    "enabled": "enabling",
    "expand": "expanding",
    "expanded": "expanding",
    "fix": "fixing",
    "fixed": "fixing",
    "implement": "implementing",
    "implemented": "implementing",
    "improve": "improving",
    "improved": "improving",
    "include": "including",
    "included": "including",
    "introduce": "introducing",
    "introduced": "introducing",
    "move": "moving",
    "moved": "moving",
    "optimize": "optimizing",
    "optimized": "optimizing",
    "prevent": "preventing",
    "prevented": "preventing",
    "reduce": "reducing",
    "reduced": "reducing",
    "remove": "removing",
    "removed": "removing",
    "repair": "repairing",
    "repaired": "repairing",
    "resolve": "resolving",
    "resolved": "resolving",
    "restore": "restoring",
    "restored": "restoring",
    "shrink": "shrinking",
    "support": "supporting",
    "supported": "supporting",
    "tame": "taming",
    "tamed": "taming",
    "tune": "tuning",
    "tuned": "tuning",
    "update": "updating",
    "updated": "updating",
    "wire": "wiring",
    "wired": "wiring",
}
THIRD_PERSON_VERBS = {
    "adds", "brings", "calibrates", "corrects", "deepens", "enables", "expands",
    "fixes", "implements", "improves", "includes", "introduces", "moves",
    "optimizes", "prevents", "reduces", "removes", "resolves", "restores",
    "supports", "updates",
}


def die(msg):
    print(f"publish: ERROR: {msg}", file=sys.stderr)
    sys.exit(1)


def check_image(rel_path, label):
    p = ROOT / rel_path
    if not p.is_file():
        return [f"{label}: image file not found: {rel_path}"]
    errs = []
    sz = p.stat().st_size
    if sz > 300 * 1024:
        errs.append(f"{label}: image too large ({sz} B > 300 KB): {rel_path}")
    try:
        from PIL import Image
        with Image.open(p) as im:
            fmt = (im.format or "").upper()
            w, h = im.size
            if fmt not in ("PNG", "WEBP", "JPEG"):
                errs.append(f"{label}: image format {fmt!r} must be PNG, WEBP, or JPEG")
            if w != h:
                errs.append(f"{label}: image must be square, got {w}x{h}")
            if not (240 <= w <= 1024):
                errs.append(f"{label}: image size {w}x{h} outside 240..1024 px")
    except Exception as exc:
        errs.append(f"{label}: could not read image {rel_path}: {exc}")
    return errs


def check_what(text, label):
    errs = []
    if not isinstance(text, str) or len(text) < 20:
        errs.append(f"{label}: must be a string >= 20 chars")
        return errs
    if len(text) > 300:
        errs.append(f"{label}: {len(text)} chars exceeds 300-char limit")
    if FORBIDDEN_TEXT_RE.search(text):
        errs.append(f"{label}: contains forbidden HTML, braces, backticks, or links")
    return errs


def validate_fmhub():
    if not FMHUB.is_file():
        return ["fmhub.json missing at repository root"]
    try:
        data = json.loads(FMHUB.read_text(encoding="utf-8"))
    except Exception as exc:
        return [f"fmhub.json invalid JSON: {exc}"]

    errs = []
    unknown = set(data) - ALLOWED_TOP
    if unknown:
        errs.append(f"fmhub.json has disallowed keys (hub ignores whole file!): {sorted(unknown)}")

    for req in ("what", "kinds", "image"):
        if req not in data:
            errs.append(f"fmhub.json missing required key: {req}")

    if "what" in data:
        errs.extend(check_what(data["what"], "what"))

    if "author" in data:
        a = data["author"]
        if not isinstance(a, str) or not (2 <= len(a) <= 60) or FORBIDDEN_TEXT_RE.search(a):
            errs.append("author: must be plain text 2..60 chars without links/HTML")

    if "kinds" in data:
        k = data["kinds"]
        if not isinstance(k, list) or not k or k[0] not in ALLOWED_KINDS:
            errs.append(f"kinds: must be a list starting with one of {sorted(ALLOWED_KINDS)}")

    if "image" in data:
        errs.extend(check_image(data["image"], "image"))

    if "color" in data:
        c = data["color"]
        if not isinstance(c, str) or not re.fullmatch(r"#[0-9A-Fa-f]{6}", c):
            errs.append(f"color: must be #RRGGBB, got {c!r}")
        else:
            r, g, b = int(c[1:3], 16), int(c[3:5], 16), int(c[5:7], 16)
            luma = 0.2126 * r + 0.7152 * g + 0.0722 * b
            if luma < 70:
                errs.append(f"color {c} may be too dark for dark hub background (luma={luma:.1f})")

    for url_key in ("play", "editor", "cheat"):
        if url_key in data and (not isinstance(data[url_key], str) or not data[url_key].startswith("https://")):
            errs.append(f"{url_key}: must be an https:// URL")

    if "sounds" in data:
        s = data["sounds"]
        if not isinstance(s, str) or len(s) > 300:
            errs.append("sounds: must be a string <= 300 chars")
        elif s == "" or s.lower().startswith("none"):
            tracked = subprocess.check_output(["git", "ls-files"], cwd=ROOT, text=True).splitlines()
            bad = [f for f in tracked if f.lower().endswith(AUDIO_EXTS)]
            if bad:
                errs.append(f"sounds is 'none' but tracked audio files exist: {bad[:5]}")

    if "smk37" in data:
        smk = data["smk37"]
        if not isinstance(smk, dict):
            errs.append("smk37: must be an object")
        else:
            unk_smk = set(smk) - ALLOWED_SMK
            if unk_smk:
                errs.append(f"smk37 has disallowed keys: {sorted(unk_smk)}")
            if "what" in smk:
                errs.extend(check_what(smk["what"], "smk37.what"))
            if "image" in smk:
                errs.extend(check_image(smk["image"], "smk37.image"))
            for url_key in ("install", "guide"):
                if url_key in smk and (not isinstance(smk[url_key], str) or not smk[url_key].startswith("https://")):
                    errs.append(f"smk37.{url_key}: must be an https:// URL")

    if not (ROOT / "LICENSE").is_file():
        errs.append("LICENSE file missing at repository root")

    return errs


def verify_fwsc_identities(ver):
    sys.path.insert(0, str(ROOT / "tools"))
    import fm1_install
    expected = {
        f"bark-ep-{ver}-c1.fwsc": "FM-1_1968",
        f"bark-ep-{ver}-smk37.fwsc": "SMK-37 Pro_1968",
        f"bark-ep-{ver}-smk37-elite.fwsc": "SMK-37 Elite_1968",
        f"bark-ep-{ver}-smk37-mke.fwsc": "MKE-P37_1968",
    }
    for fn, want_id in expected.items():
        p = BUILD / fn
        if not p.is_file():
            die(f"missing artifact: {p}")
        got = fm1_install.product_of(p.read_bytes())
        if got != want_id:
            die(f"{fn}: expected identity {want_id!r}, got {got!r}")
        print(f"  OK  {fn}  (identity: {got})")


def verify_dock_module(ver):
    fn = f"bark-ep-{ver}.dock"
    p = BUILD / fn
    if not p.is_file():
        die(f"missing artifact: {p}")
    raw = p.read_bytes()
    if len(raw) > 278528:
        die(f"{fn}: too large ({len(raw)} B > 278528 B / 272 KiB)")
    hdr = struct.Struct("<III24sIIIIIIIIIII")
    if len(raw) < hdr.size:
        die(f"{fn}: truncated header ({len(raw)} B)")
    (magic, abi, _flags, name_b, _version, code_sz, data_sz, _bss_sz, rt_sz,
     _wc, _desc, _base, n_relocs, _res, crc) = hdr.unpack_from(raw)
    name = name_b.split(b"\0", 1)[0].decode("ascii", errors="replace")
    if magic != 0x52425248:
        die(f"{fn}: bad magic {magic:#010x} (expected 0x52425248 / 'HRBR')")
    if abi != 2:
        die(f"{fn}: expected ABI 2, got {abi}")
    if name != "BARK-EP":
        die(f"{fn}: expected module name 'BARK-EP', got {name!r}")

    hbmod_dir = ROOT / ".local" / "fm1-dock" / "tools"
    if (hbmod_dir / "hbmod.py").is_file():
        sys.path.insert(0, str(hbmod_dir))
        import hbmod
        h, relocs, image = hbmod.parse(raw)
        got_crc = hbmod.crc_of(raw[:76], relocs, image)
        if got_crc != h["crc"]:
            die(f"{fn}: CRC mismatch (got {got_crc:08x}, header {h['crc']:08x})")
    else:
        io = (hdr.size + 4 * n_relocs + 255) & ~255
        img_sz = code_sz + data_sz + rt_sz
        if len(raw) < io + img_sz:
            die(f"{fn}: truncated image ({len(raw)} B < {io + img_sz} B)")
        got_crc = zlib.crc32(raw[:76] + raw[hdr.size:hdr.size + 4 * n_relocs] + raw[io:io + img_sz]) & 0xFFFFFFFF
        if got_crc != crc:
            die(f"{fn}: CRC mismatch (got {got_crc:08x}, header {crc:08x})")
    print(f"  OK  {fn}  ({len(raw)} B, {name} abi {abi}, {n_relocs} relocs, crc {crc:08x})")


def _parse_ar(raw, fn):
    if not raw.startswith(b"!<arch>\n"):
        die(f"{fn}: missing Debian ar magic")
    pos = 8
    members = {}
    while pos < len(raw):
        if pos + 60 > len(raw):
            die(f"{fn}: truncated ar header at offset {pos}")
        hdr = raw[pos:pos + 60]
        if hdr[58:60] != b"`\n":
            die(f"{fn}: corrupt ar trailer at offset {pos}")
        name = hdr[:16].decode("ascii", errors="replace").strip().rstrip("/")
        size = int(hdr[48:58].decode("ascii").strip())
        pos += 60
        if pos + size > len(raw):
            die(f"{fn}: truncated ar member {name!r}")
        members[name] = raw[pos:pos + size]
        pos += size + (size & 1)
    return members


def verify_lv2_debs(ver):
    for arch, (want_class, want_machine) in LV2_ELF.items():
        fn = f"bark-ep-lv2_{ver}_{arch}.deb"
        p = BUILD / fn
        if not p.is_file():
            die(f"missing artifact: {p}")
        members = _parse_ar(p.read_bytes(), fn)
        if members.get("debian-binary") != b"2.0\n":
            die(f"{fn}: invalid debian-binary member: {members.get('debian-binary')!r}")
        if "control.tar.gz" not in members or "data.tar.gz" not in members:
            die(f"{fn}: expected control.tar.gz and data.tar.gz, got {sorted(members)}")

        with tarfile.open(fileobj=io.BytesIO(members["control.tar.gz"]), mode="r:gz") as ctf:
            ctrl_m = next((m for m in ctf.getmembers() if m.name.lstrip("./") == "control"), None)
            if not ctrl_m:
                die(f"{fn}: control.tar.gz missing control file")
            ctrl_txt = ctf.extractfile(ctrl_m).read().decode("utf-8", errors="replace")
            fields = {}
            for ln in ctrl_txt.splitlines():
                if ":" in ln and not ln[0].isspace():
                    k, v = ln.split(":", 1)
                    fields[k.strip()] = v.strip()
            if fields.get("Package") != "bark-ep-lv2":
                die(f"{fn}: expected Package 'bark-ep-lv2', got {fields.get('Package')!r}")
            if fields.get("Version") != ver:
                die(f"{fn}: expected Version {ver!r}, got {fields.get('Version')!r}")
            if fields.get("Architecture") != arch:
                die(f"{fn}: expected Architecture {arch!r}, got {fields.get('Architecture')!r}")

        with tarfile.open(fileobj=io.BytesIO(members["data.tar.gz"]), mode="r:gz") as dtf:
            by_name = {m.name.lstrip("./"): m for m in dtf.getmembers() if m.isfile()}
            req = (
                "usr/lib/lv2/bark-ep.lv2/bark-ep.so",
                "usr/lib/lv2/bark-ep.lv2/manifest.ttl",
                "usr/lib/lv2/bark-ep.lv2/bark-ep.ttl",
                "usr/lib/lv2/bark-ep.lv2/presets.ttl",
                "usr/share/doc/bark-ep-lv2/copyright",
            )
            missing = [r for r in req if r not in by_name]
            if missing:
                die(f"{fn}: data.tar.gz missing {missing}")
            so_bytes = dtf.extractfile(by_name["usr/lib/lv2/bark-ep.lv2/bark-ep.so"]).read()
            if len(so_bytes) < 52 or so_bytes[:4] != b"\x7fELF":
                die(f"{fn}: bark-ep.so is not an ELF binary")
            ei_class, ei_data = so_bytes[4], so_bytes[5]
            e_machine = struct.unpack_from("<H", so_bytes, 18)[0]
            if ei_data != 1 or ei_class != want_class or e_machine != want_machine:
                die(f"{fn}: ELF mismatch (class={ei_class}, data={ei_data}, machine={e_machine})")
        print(f"  OK  {fn}  ({arch}, ELF class={want_class} machine={want_machine}, so {len(so_bytes)} B)")


def verify_windows_zip():
    path = BUILD / WINDOWS_ZIP
    required = (
        "Bark-EP/CLAP/Bark-EP.clap",
        "Bark-EP/VST3/Bark-EP.vst3/Contents/x86_64-win/Bark-EP.vst3",
        "Bark-EP/INSTALL.txt",
        "Bark-EP/LICENSE.txt",
        "Bark-EP/SOURCE.txt",
        "Bark-EP/THIRD-PARTY-NOTICES.txt",
    )
    try:
        with zipfile.ZipFile(path) as bundle:
            missing = set(required) - set(bundle.namelist())
            if missing:
                die(f"{path.name}: missing {', '.join(sorted(missing))}")
            damaged = bundle.testzip()
            if damaged:
                die(f"{path.name}: corrupt ZIP entry {damaged}")
    except (OSError, zipfile.BadZipFile) as exc:
        die(f"{path.name}: {exc}")
    print(f"  OK  {path.name}  (CLAP and VST3)")


def find_prev_tag(current_tag, rev="HEAD", repo=ROOT):
    """Return the most recent release tag (v*) reachable from rev other than current_tag."""
    try:
        tags = subprocess.check_output(
            ["git", "tag", "-l", "v*", "--sort=-version:refname"], cwd=repo, text=True
        ).splitlines()
    except subprocess.CalledProcessError:
        return None
    for t in tags:
        t = t.strip()
        if not t or t == current_tag:
            continue
        ok = subprocess.run(
            ["git", "merge-base", "--is-ancestor", t, rev], cwd=repo, capture_output=True
        )
        if ok.returncode == 0:
            return t
    try:
        desc = subprocess.check_output(
            ["git", "describe", "--tags", "--abbrev=0", "--exclude", current_tag, rev],
            cwd=repo,
            stderr=subprocess.DEVNULL,
            text=True,
        ).strip()
        return desc or None
    except subprocess.CalledProcessError:
        return None


def collect_commits(prev_tag, rev="HEAD", repo=ROOT):
    """Collect (sha, subject, body) tuples in chronological order since prev_tag."""
    cmd = ["git", "log", "--no-merges", "--reverse", "--format=%H%x1f%s%x1f%b%x1e"]
    cmd.append(f"{prev_tag}..{rev}" if prev_tag else rev)
    if not prev_tag:
        cmd += ["-n", "20"]
    raw = subprocess.check_output(cmd, cwd=repo, text=True)
    commits = []
    for rec in raw.split("\x1e"):
        rec = rec.strip("\n\r")
        if not rec.strip():
            continue
        parts = rec.split("\x1f")
        if len(parts) < 2:
            continue
        sha = parts[0].strip()
        subject = parts[1].strip()
        body = parts[2].strip() if len(parts) > 2 else ""
        if subject:
            commits.append((sha, subject, body))
    return commits


def _expand_shorthand(text):
    """Expand internal identifiers in commit subjects into user-readable terms."""
    if re.search(r"USB\s+Audio\s+playback", text, re.I):
        text = re.sub(r"\s*\(FELUCCA_UAC_OUT\)", "", text)
    else:
        text = re.sub(r"\bFELUCCA_UAC_OUT\b", "USB Audio playback", text)
    if not re.search(r"Delay\s+switch\s*\(P_DL_SW\)", text, re.I):
        text = re.sub(r"\bP_DL_SW\b", "Delay switch (P_DL_SW)", text)
    text = re.sub(r"!FR_BARS\s+MIDI/PC", "dock/Rhodes-only build MIDI/PC", text)
    text = re.sub(r"!FR_BARS\b", "dock/Rhodes-only builds", text)
    text = re.sub(r"\braw\s+key_sense/context\s+path\b", "raw keybed velocity sensing", text)
    text = re.sub(r"\bkey_sense\b", "keybed sensor", text)
    text = re.sub(r"\bseq\s+bank\b", "sequencer bank", text)
    text = re.sub(r"\bin\s+make\s+dist\s+and\s+publish\.py\b", "in release packages", text)
    return text


def _format_sentence(text, expand=False):
    """Normalize whitespace, optionally expand shorthand, capitalize lead, and end with punctuation."""
    s = re.sub(r"\s+", " ", text).strip()
    s = re.sub(r"\b(?:convert|rename) frodhes(?:-bark)? to bark-ep\b", "Use the Bark-EP name", s, flags=re.I)
    s = re.sub(r"\bfrodhes-bark\b", "Bark-EP", s, flags=re.I)
    if expand:
        s = _expand_shorthand(s)
    if not s:
        return ""
    if s[0].islower():
        s = s[0].upper() + s[1:]
    if s[-1] not in ".!?":
        s += "."
    return s


def _classify_note(text, subject=""):
    """Classify a change bullet as 'fix' or 'feature'."""
    if FIX_LEAD_RE.match(text):
        return "fix"
    if FEATURE_LEAD_RE.match(text):
        return "feature"
    if FIX_PHRASE_RE.search(text):
        return "fix"
    if subject and FIX_LEAD_RE.match(subject):
        return "fix"
    return "feature"


def parse_commit_for_release(subject, body=""):
    """Extract user-facing summary sentences, features, and fixes from a commit.

    Returns None when the commit is a version bump or explicitly opts out.
    """
    subject = (subject or "").strip()
    if not subject or VERSION_BUMP_RE.match(subject):
        return None

    explicit_summaries = []
    explicit_bullets = []
    lines = (body or "").splitlines()
    mode = "scan"
    para = []
    saw_bullets = False
    saw_blank_after_bullets = False

    def flush_para():
        if para:
            explicit_summaries.append(" ".join(para))
            para.clear()

    def push_section_line(txt):
        nonlocal saw_bullets, saw_blank_after_bullets
        txt = txt.strip()
        if not txt:
            return
        m_bul = BULLET_RE.match(txt)
        if m_bul:
            flush_para()
            saw_bullets = True
            saw_blank_after_bullets = False
            explicit_bullets.append(m_bul.group(1).strip())
        elif saw_bullets and not saw_blank_after_bullets and explicit_bullets:
            explicit_bullets[-1] += " " + txt
        else:
            para.append(txt)

    for line in lines:
        stripped = line.strip()
        if mode == "trailer_summary":
            if line[:1].isspace() and stripped and not SECTION_STOP_RE.match(stripped):
                explicit_summaries[-1] += " " + stripped
                continue
            mode = "scan"
        elif mode == "trailer_note":
            if line[:1].isspace() and stripped and not SECTION_STOP_RE.match(stripped):
                explicit_bullets[-1] += " " + stripped
                continue
            mode = "scan"
        elif mode == "section":
            if not stripped:
                flush_para()
                if saw_bullets:
                    saw_blank_after_bullets = True
                continue
            if SECTION_STOP_RE.match(stripped) or re.match(r"^#{1,6}\s+\S", stripped):
                flush_para()
                mode = "scan"
            else:
                m_bul = BULLET_RE.match(line)
                if m_bul:
                    flush_para()
                    saw_bullets = True
                    saw_blank_after_bullets = False
                    explicit_bullets.append(m_bul.group(1).strip())
                    continue
                if saw_bullets:
                    if not saw_blank_after_bullets and line[:1].isspace() and explicit_bullets:
                        explicit_bullets[-1] += " " + stripped
                        continue
                    if not saw_blank_after_bullets and explicit_bullets and not TRAILER_SUMMARY_RE.match(stripped):
                        explicit_bullets[-1] += " " + stripped
                        continue
                    flush_para()
                    mode = "scan"
                else:
                    para.append(stripped)
                    continue

        m_sum = TRAILER_SUMMARY_RE.match(stripped)
        if m_sum:
            val = m_sum.group(1).strip()
            if val.lower() in ("none", "skip"):
                return None
            if val:
                explicit_summaries.append(val)
                mode = "trailer_summary"
            continue

        m_note = TRAILER_NOTE_RE.match(stripped)
        if m_note:
            val = m_note.group(1).strip()
            if val.lower() in ("none", "skip"):
                return None
            if val:
                explicit_bullets.append(val)
                mode = "trailer_note"
            continue

        m_sec = SECTION_START_RE.match(stripped)
        if m_sec:
            inline = m_sec.group(1).strip()
            if inline.lower() in ("none", "skip"):
                return None
            mode = "section"
            saw_bullets = False
            saw_blank_after_bullets = False
            if inline:
                push_section_line(inline)
            continue

    flush_para()

    summaries = [_format_sentence(s, expand=False) for s in explicit_summaries if s.strip()]
    features = []
    fixes = []

    if explicit_bullets:
        for b in explicit_bullets:
            kind = _classify_note(b, subject)
            formatted = _format_sentence(b, expand=False)
            if not formatted:
                continue
            (fixes if kind == "fix" else features).append(formatted)
        return {"summaries": summaries, "features": features, "fixes": fixes}

    # Explicit summary without bullets, or no explicit metadata: include subject bullet
    bullet = _format_sentence(subject, expand=True)
    if bullet:
        kind = _classify_note(bullet, subject)
        (fixes if kind == "fix" else features).append(bullet)
    return {"summaries": summaries, "features": features, "fixes": fixes}


def _dedupe(items):
    seen = set()
    out = []
    for item in items:
        key = re.sub(r"\s+", " ", item.strip()).lower()
        if key and key not in seen:
            seen.add(key)
            out.append(item.strip())
    return out


def _lowercase_lead(text):
    """Lowercase the first word only when it is not an acronym/identifier like FM-1, MIDI, P_DL_SW."""
    m = re.match(r"^([A-Za-z0-9_'-]+)(.*)$", text)
    if not m:
        return text
    word, rest = m.groups()
    if len(word) > 1 and (any(c.isupper() or c.isdigit() or c in "_-" for c in word[1:])):
        return text
    return word.lower() + rest


def _to_gerund_clause(bullet):
    s = bullet.rstrip(".!?").strip()
    m = re.match(r"^([A-Za-z]+)\s+(.*)$", s)
    if m:
        first, rest = m.groups()
        gerund = GERUND_MAP.get(first.lower())
        if gerund:
            rest = _lowercase_lead(rest)
            # Also convert a coordinated second imperative verb after "and " (e.g. "move X and implement Y")
            rest = re.sub(
                r"\band\s+([A-Za-z]+)\b",
                lambda mm: "and " + GERUND_MAP.get(mm.group(1).lower(), mm.group(1)),
                rest,
                count=1,
            )
            return f"{gerund} {rest}"
    return _lowercase_lead(s)


def _strip_fix_verb(bullet):
    s = bullet.rstrip(".!?").strip()
    m = re.match(r"^(?:fix(?:ed|es)?|resolv(?:e|ed|es)|correct(?:ed|s)?|repair(?:ed|s)?)\s+(.*)$", s, re.I)
    if m:
        return _lowercase_lead(m.group(1).strip())
    return _to_gerund_clause(s)


def _join_clauses(clauses):
    if not clauses:
        return ""
    if len(clauses) == 1:
        return clauses[0]
    if len(clauses) == 2:
        if any("," in c or " and " in c for c in clauses):
            return f"{clauses[0]}, as well as {clauses[1]}"
        return f"{clauses[0]} and {clauses[1]}"
    if any("," in c for c in clauses):
        return "; ".join(clauses[:-1]) + "; and " + clauses[-1]
    return ", ".join(clauses[:-1]) + ", and " + clauses[-1]


def _synthesize_summary(ver, summaries, features, fixes):
    if summaries:
        out_sents = []
        for idx, sent in enumerate(summaries):
            m = re.match(r"^([A-Za-z]+)\b(.*)$", sent)
            is_verb = bool(m and m.group(1).lower() in THIRD_PERSON_VERBS
                           and not sent.lower().startswith(("this release", "bark ep")))
            if is_verb and idx == 0:
                sent = f"Bark EP v{ver} {m.group(1).lower()}{m.group(2)}"
            elif is_verb and idx == 1:
                sent = f"It also {m.group(1).lower()}{m.group(2)}"
            elif is_verb:
                sent = f"Additionally, it {m.group(1).lower()}{m.group(2)}"
            out_sents.append(sent)
        return " ".join(out_sents)

    feat_highlights = [f for f in features if "release packages" not in f.lower()]
    if not feat_highlights:
        feat_highlights = list(features)
    feat_clauses = [_to_gerund_clause(f) for f in feat_highlights[:3]]
    if len(feat_highlights) > 3:
        feat_clauses.append(f"{len(feat_highlights) - 3} more improvements")
    fix_clauses = [_strip_fix_verb(f) for f in fixes[:2]]
    if len(fixes) > 2:
        fix_clauses.append(f"{len(fixes) - 2} other fixes")

    parts = []
    if feat_clauses:
        parts.append(f"Bark EP v{ver} includes {_join_clauses(feat_clauses)}.")
        if fix_clauses:
            parts.append(f"This release also resolves issues with {_join_clauses(fix_clauses)}.")
        return " ".join(parts)
    if fix_clauses:
        return f"Bark EP v{ver} resolves issues with {_join_clauses(fix_clauses)}."
    return f"Bark EP v{ver} is a maintenance release with build and packaging updates."


def build_release_notes(ver, prev_tag=None, commits=None):
    """Build user-focused English markdown release notes for version `ver`."""
    tag = f"v{ver}"
    if commits is None:
        if prev_tag is None:
            prev_tag = find_prev_tag(tag)
        commits = collect_commits(prev_tag)

    summaries = []
    features = []
    fixes = []
    for item in commits:
        if len(item) == 2:
            subj, body = item
        else:
            _, subj, body = item[0], item[1], item[2]
        parsed = parse_commit_for_release(subj, body)
        if not parsed:
            continue
        summaries.extend(parsed["summaries"])
        features.extend(parsed["features"])
        fixes.extend(parsed["fixes"])

    summaries = _dedupe(summaries)
    features = _dedupe(features)
    fixes = _dedupe(fixes)

    lines = [_synthesize_summary(ver, summaries, features, fixes)]
    if features:
        lines += ["", "### What's New & Improved", *[f"- {item}" for item in features]]
    if fixes:
        lines += ["", "### Bug Fixes", *[f"- {item}" for item in fixes]]

    lines += [
        "",
        "### Packages & Installation",
        f"- **FM-1 standalone**: `bark-ep-{ver}-c1.fwsc` (dual-core, 14 voices, full FX)",
        f"- **fm1-dock module**: `bark-ep-{ver}.dock` (loadable Rhodes + Wurlitzer synth module)",
        f"- **SMK-37 Pro / Elite / MKE-P37**: `bark-ep-{ver}-smk37.fwsc`, "
        f"`bark-ep-{ver}-smk37-elite.fwsc`, `bark-ep-{ver}-smk37-mke.fwsc`",
        f"- **Akai MPC**: `bark-ep-{ver}-mpc.zip` (`arm32` + `arm64` VST plugin)",
        f"- **Linux / Raspberry Pi OS (LV2)**: `bark-ep-lv2_{ver}_arm64.deb` (CM0 / RPi 64-bit), "
        f"`bark-ep-lv2_{ver}_armhf.deb` (CM0 / RPi 32-bit), `bark-ep-lv2_{ver}_amd64.deb` (64-bit x86 Linux), "
        f"`bark-ep-lv2_{ver}_i386.deb` (32-bit x86 Linux)",
        f"- **Windows x64 (CLAP and VST3)**: `{WINDOWS_ZIP}`",
        "- **Checksums**: `SHA256SUMS.txt` (SHA-256 verification for all artifacts)",
    ]
    if prev_tag:
        lines += ["", f"Full commit log: `{prev_tag}...{tag}`"]
    return "\n".join(lines) + "\n"


def main():
    ap = argparse.ArgumentParser(description="Validate fmhub.json and publish Bark-EP to GitHub / Firmware Hub")
    ap.add_argument("--version", help="override version (default: read from VERSION)")
    ap.add_argument("--check-only", action="store_true", help="only validate fmhub.json and repo readiness")
    ap.add_argument("--print-notes", action="store_true", help="print generated release notes and exit")
    ap.add_argument("--since", help="override previous release tag when generating release notes")
    ap.add_argument("--dry-run", action="store_true", help="validate and print commands without building/pushing")
    ap.add_argument("--no-build", action="store_true", help="skip 'make dist' and publish existing build/ artifacts")
    ap.add_argument("--skip-git-check", action="store_true", help="allow dirty working tree")
    ap.add_argument("--notes", help="inline release notes text")
    ap.add_argument("--notes-file", help="path to markdown release notes file")
    args = ap.parse_args()

    errs = validate_fmhub()
    if errs:
        for e in errs:
            print(f"  FAIL: {e}", file=sys.stderr)
        sys.exit(1)
    data = json.loads(FMHUB.read_text(encoding="utf-8"))
    if not args.print_notes:
        print(f"fmhub.json OK  (what: {len(data['what'])}/300 chars, image: {data['image']}, color: {data.get('color')})")
    if args.check_only:
        print("Check passed! After pushing, verify live at: https://thefirmwarehub.com/kb/#fmhub")
        return 0

    ver = (args.version or (VERSION_FILE.read_text(encoding="utf-8").strip() if VERSION_FILE.is_file() else "")).strip()
    if not ver:
        die("no VERSION file found and --version not given")
    tag = f"v{ver}"

    if args.print_notes:
        print(build_release_notes(ver, prev_tag=args.since), end="")
        return 0

    if not args.skip_git_check:
        st = subprocess.check_output(["git", "status", "--porcelain"], cwd=ROOT, text=True).strip()
        if st:
            die("working tree is dirty; commit your changes (including VERSION & fmhub.json) first, or pass --skip-git-check")

    assets = [
        f"build/bark-ep-{ver}-c1.fwsc",
        f"build/bark-ep-{ver}-smk37.fwsc",
        f"build/bark-ep-{ver}-smk37-elite.fwsc",
        f"build/bark-ep-{ver}-smk37-mke.fwsc",
        f"build/bark-ep-{ver}-mpc.zip",
        f"build/bark-ep-{ver}.dock",
        *(f"build/bark-ep-lv2_{ver}_{arch}.deb" for arch in LV2_ELF),
        f"build/{WINDOWS_ZIP}",
        "build/SHA256SUMS.txt",
    ]

    if args.dry_run:
        print(f"[dry-run] Version: {ver}  Tag: {tag}")
        if not args.no_build:
            print("[dry-run] make dist")
        print("[dry-run] git push origin main")
        if args.notes_file:
            note_arg = f"--notes-file {args.notes_file}"
        elif args.notes:
            note_arg = "--notes <inline>"
        else:
            note_arg = "--notes <generated>"
        print(f"[dry-run] gh release create {tag} " + " ".join(assets) + f' --title "Bark EP {tag}" {note_arg}')
        if not args.notes_file and not args.notes:
            print("\n--- Generated Release Notes Preview ---")
            print(build_release_notes(ver, prev_tag=args.since), end="")
        return 0

    if not args.no_build:
        subprocess.run(["make", "dist"], cwd=ROOT, check=True)

    verify_fwsc_identities(ver)
    verify_dock_module(ver)
    verify_lv2_debs(ver)
    verify_windows_zip()
    for rel in assets:
        if not (ROOT / rel).is_file():
            die(f"missing release asset: {rel}")

    subprocess.run(["git", "push", "origin", "main"], cwd=ROOT, check=True)

    cmd = ["gh", "release", "create", tag, *assets, "--title", f"Bark EP {tag}"]
    if args.notes_file:
        cmd += ["--notes-file", args.notes_file]
    elif args.notes:
        cmd += ["--notes", args.notes]
    else:
        cmd += ["--notes", build_release_notes(ver, prev_tag=args.since)]
    subprocess.run(cmd, cwd=ROOT, check=True)

    print(f"\nPublished {tag} to GitHub!")
    print("The FM-1 Firmware Hub polls GitHub releases & fmhub.json automatically every ~3 hours.")
    print("Check your card preview anytime at: https://thefirmwarehub.com/kb/#fmhub")
    return 0


if __name__ == "__main__":
    sys.exit(main())
