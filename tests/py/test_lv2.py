# SPDX-License-Identifier: GPL-3.0-only
"""Headless LV2 plugin (bark-ep.lv2) and Debian .deb package verification (docs/LV2.md, make test-lv2)."""
import hashlib
import io
import os
import platform
import re
import shutil
import struct
import subprocess
import sys
import tarfile

import pytest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
LV2_OUT = os.path.join(ROOT, "build", "lv2")
ARCHS = ("arm64", "armhf", "amd64", "i386")
ELF_SPECS = {
    "arm64": (2, 183),   # ELFCLASS64, EM_AARCH64
    "armhf": (1, 40),    # ELFCLASS32, EM_ARM
    "amd64": (2, 62),    # ELFCLASS64, EM_X86_64
    "i386": (1, 3),      # ELFCLASS32, EM_386
}
ALLOWED_NEEDED = {
    "libc.so.6",
    "libm.so.6",
    "libpthread.so.0",
    "libdl.so.2",
    "librt.so.1",
    "ld-linux-aarch64.so.1",
    "ld-linux-armhf.so.3",
    "ld-linux-x86-64.so.2",
    "ld-linux.so.2",
}


def read_version():
    return open(os.path.join(ROOT, "VERSION"), encoding="utf-8").read().strip()


def native_arch():
    m = platform.machine().lower()
    if m in ("x86_64", "amd64"):
        return "amd64"
    if re.fullmatch(r"i[3-6]86|x86", m):
        return "i386"
    if m in ("aarch64", "arm64"):
        return "arm64"
    if m.startswith("arm"):
        return "armhf"
    return None


def have_lv2_build():
    ver = read_version()
    for a in ARCHS:
        if not os.path.isfile(os.path.join(LV2_OUT, a, "bark-ep.lv2", "bark-ep.so")):
            return False
        if not os.path.isfile(os.path.join(ROOT, "build", f"bark-ep-lv2_{ver}_{a}.deb")):
            return False
    return True


built = pytest.mark.skipif(not have_lv2_build(), reason="LV2 build missing (run make lv2)")


def _parse_ar(raw):
    assert raw.startswith(b"!<arch>\n")
    pos = 8
    out = {}
    while pos < len(raw):
        hdr = raw[pos:pos + 60]
        assert len(hdr) == 60 and hdr[58:60] == b"`\n"
        name = hdr[:16].decode("ascii").strip().rstrip("/")
        size = int(hdr[48:58].decode("ascii").strip())
        pos += 60
        out[name] = raw[pos:pos + size]
        pos += size + (size & 1)
    return out


@built
def test_c_host_harness():
    arch = native_arch()
    if platform.system() != "Linux" or not arch:
        pytest.skip("requires a Linux host that can load the LV2 ELF bundle")
    so_path = os.path.join(LV2_OUT, arch, "bark-ep.lv2", "bark-ep.so")
    tool = os.path.join(LV2_OUT, "lv2_host_test")
    if not os.path.isfile(tool):
        pytest.skip("lv2_host_test missing (run make lv2)")
    r = subprocess.run([tool, so_path], cwd=ROOT, capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stdout + "\n" + r.stderr
    assert "ALL LV2 HOST TESTS PASSED" in r.stdout


@built
def test_ttl_metadata():
    bundles = [os.path.join(LV2_OUT, a, "bark-ep.lv2") for a in ARCHS]
    for fn in ("manifest.ttl", "bark-ep.ttl", "presets.ttl"):
        ref = open(os.path.join(bundles[0], fn), encoding="utf-8").read()
        for b in bundles[1:]:
            assert open(os.path.join(b, fn), encoding="utf-8").read() == ref

    b0 = bundles[0]
    man = open(os.path.join(b0, "manifest.ttl"), encoding="utf-8").read()
    ttl = open(os.path.join(b0, "bark-ep.ttl"), encoding="utf-8").read()
    pre = open(os.path.join(b0, "presets.ttl"), encoding="utf-8").read()
    assert 'doap:name "Bark-EP"' in ttl

    # Check Turtle syntax with serdi when available
    serdi = shutil.which("serdi")
    if serdi:
        for fn in ("manifest.ttl", "bark-ep.ttl", "presets.ttl"):
            p = subprocess.run([serdi, "-i", "turtle", "-o", "ntriples", os.path.join(b0, fn)],
                               capture_output=True, text=True)
            assert p.returncode == 0, f"serdi failed on {fn}: {p.stderr}"

    # Check ontology validity with sord_validate when system LV2 schemas are present
    sv = shutil.which("sord_validate")
    if sv and os.path.isdir("/usr/lib/lv2/core.lv2"):
        import glob
        schemas = []
        for ext in ("core", "atom", "midi", "urid", "time", "state", "port-groups", "presets",
                    "units", "schemas", "ui", "event", "parameters", "patch", "port-props",
                    "resize-port", "worker", "options", "buf-size", "log", "data-access",
                    "instance-access", "dynmanifest", "morph", "uri-map"):
            schemas.extend(sorted(glob.glob(f"/usr/lib/lv2/{ext}.lv2/*.ttl")))
        p = subprocess.run(
            [sv, *schemas, os.path.join(b0, "manifest.ttl"), os.path.join(b0, "bark-ep.ttl"),
             os.path.join(b0, "presets.ttl")],
            capture_output=True, text=True,
        )
        combined = p.stdout + "\n" + p.stderr
        assert p.returncode == 0, f"sord_validate failed:\n{combined}"
        assert "areichow/bark-ep" not in combined, f"sord_validate reported bark-ep errors:\n{combined}"

    # Verify all 80 ports (0..79)
    indices = [int(x) for x in re.findall(r"^\s*lv2:index (\d+) ;", ttl, re.M)]
    assert indices == list(range(80)), f"expected ports 0..79, got {len(indices)}"

    # Verify all 13 parameter port groups + Stereo Out
    for g in ("Voice", "Drive", "Tremolo", "Chorus", "Delay", "Reverb", "Phaser",
              "Compressor", "Filter", "Motor", "EQ", "Preset", "Performance", "Stereo Out"):
        assert f'lv2:name "{g}"' in ttl, f"missing port group {g}"

    # Verify scale points and CC bindings
    for label in ("STAGE 77", "SUITCASE", "WURLI 200A", "1/4", "F01 STAGE 77",
                  "F99 CONTROLLER", "F70 DRIVE BODY", "FULL", "LIGHT", "LIN", "BARK", "SOFT"):
        assert f'rdfs:label "{label}"' in ttl, f"missing scalePoint label {label}"

    # delay_sw must be bound to CC 115
    m_dly_block = re.search(r'lv2:symbol "delay_sw".*?\n    \]', ttl, re.S)
    assert m_dly_block and "midi:controllerNumber 115 ;" in m_dly_block.group(0)

    # Tune must be -50..+50 cents
    m_tune = re.search(r'lv2:symbol "tune".*?units:unit units:cent ;', ttl, re.S)
    assert m_tune and "lv2:minimum -50 ;" in m_tune.group(0) and "lv2:maximum 50 ;" in m_tune.group(0)

    # All 70 presets declared in manifest.ttl and presets.ttl with 67 port values each
    man_presets = re.findall(r"<https://github\.com/areichow/bark-ep#preset_(f\d+)>", man)
    assert len(man_presets) == 70 and man_presets[0] == "f01" and man_presets[31] == "f99" and man_presets[-1] == "f70"
    pre_blocks = re.split(r"<https://github\.com/areichow/bark-ep#preset_f\d+>", pre)[1:]
    assert len(pre_blocks) == 70
    for blk in pre_blocks:
        assert blk.count("pset:value ") == 67


@built
def test_deb_packages_and_elf(tmp_path):
    ver = read_version()
    nm = shutil.which("nm")
    readelf = shutil.which("readelf")
    dpkg_deb = shutil.which("dpkg-deb")

    for arch, (want_class, want_machine) in ELF_SPECS.items():
        deb_top = os.path.join(ROOT, "build", f"bark-ep-lv2_{ver}_{arch}.deb")
        deb_lv2 = os.path.join(LV2_OUT, f"bark-ep-lv2_{ver}_{arch}.deb")
        assert os.path.isfile(deb_top) and os.path.isfile(deb_lv2)
        raw = open(deb_top, "rb").read()
        assert raw == open(deb_lv2, "rb").read()

        members = _parse_ar(raw)
        assert list(members.keys()) == ["debian-binary", "control.tar.gz", "data.tar.gz"]
        assert members["debian-binary"] == b"2.0\n"

        with tarfile.open(fileobj=io.BytesIO(members["control.tar.gz"]), mode="r:gz") as ctf:
            cnames = {m.name.lstrip("./"): m for m in ctf.getmembers() if m.isfile()}
            assert "control" in cnames and "md5sums" in cnames
            ctrl = ctf.extractfile(cnames["control"]).read().decode("utf-8")
            assert f"Package: bark-ep-lv2\n" in ctrl
            assert f"Version: {ver}\n" in ctrl
            assert f"Architecture: {arch}\n" in ctrl
            assert "Depends: libc6 (>= 2.31)\n" in ctrl
            assert "Provides: lv2-plugin\n" in ctrl
            md5_lines = ctf.extractfile(cnames["md5sums"]).read().decode("utf-8").splitlines()
            md5_map = {ln.split("  ", 1)[1]: ln.split("  ", 1)[0] for ln in md5_lines}

        with tarfile.open(fileobj=io.BytesIO(members["data.tar.gz"]), mode="r:gz") as dtf:
            dfiles = {m.name.lstrip("./"): m for m in dtf.getmembers() if m.isfile()}
            expected = {
                "usr/lib/lv2/bark-ep.lv2/bark-ep.so": 0o755,
                "usr/lib/lv2/bark-ep.lv2/manifest.ttl": 0o644,
                "usr/lib/lv2/bark-ep.lv2/bark-ep.ttl": 0o644,
                "usr/lib/lv2/bark-ep.lv2/presets.ttl": 0o644,
                "usr/share/doc/bark-ep-lv2/copyright": 0o644,
            }
            assert set(dfiles.keys()) == set(expected.keys())
            assert set(md5_map.keys()) == set(expected.keys())
            for rel, mode in expected.items():
                assert (dfiles[rel].mode & 0o777) == mode
                blob = dtf.extractfile(dfiles[rel]).read()
                assert hashlib.md5(blob).hexdigest() == md5_map[rel]

            so_bytes = dtf.extractfile(dfiles["usr/lib/lv2/bark-ep.lv2/bark-ep.so"]).read()
            assert so_bytes[:4] == b"\x7fELF"
            assert so_bytes[4] == want_class and so_bytes[5] == 1
            assert struct.unpack_from("<H", so_bytes, 18)[0] == want_machine

            so_file = tmp_path / f"bark-ep-{arch}.so"
            so_file.write_bytes(so_bytes)

            if nm:
                p_nm = subprocess.run([nm, "-D", "--defined-only", str(so_file)],
                                      capture_output=True, text=True, check=True)
                syms = [ln.split()[-1] for ln in p_nm.stdout.splitlines() if ln.strip()]
                assert syms == ["lv2_descriptor"], f"{arch}: unexpected exports {syms}"

            if readelf:
                p_re = subprocess.run([readelf, "-d", str(so_file)], capture_output=True, text=True, check=True)
                needed = re.findall(r"\(NEEDED\)\s+Shared library:\s+\[([^\]]+)\]", p_re.stdout)
                assert needed, f"{arch}: no NEEDED libraries found"
                bad = [lib for lib in needed if lib not in ALLOWED_NEEDED]
                assert not bad, f"{arch}: disallowed shared library dependencies: {bad}"

        if dpkg_deb:
            p_info = subprocess.run([dpkg_deb, "--info", deb_top], capture_output=True, text=True, check=True)
            assert f"Package: bark-ep-lv2" in p_info.stdout and f"Architecture: {arch}" in p_info.stdout
            p_cont = subprocess.run([dpkg_deb, "--contents", deb_top], capture_output=True, text=True, check=True)
            assert "./usr/lib/lv2/bark-ep.lv2/bark-ep.so" in p_cont.stdout


@built
def test_publish_verify_lv2_debs():
    sys.path.insert(0, os.path.join(ROOT, "tools"))
    import publish  # noqa: E402
    publish.verify_lv2_debs(read_version())
