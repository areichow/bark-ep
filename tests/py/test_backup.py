# SPDX-License-Identifier: GPL-3.0-only
"""Tests for Felucca-style MIDI SysEx Backup & Restore (F0 7D 46 4C) in firmware/src/backup.c."""
import json
import os
import re
import shutil
import subprocess
import zlib

import pytest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
HOST = os.path.join(ROOT, "build", "host", "bark-ep")

BACKUP_IDS = [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 32, 33, 34]
CHUNK = 256


def bk_u32(n):
    return [(n >> (i * 7)) & (15 if i == 4 else 127) for i in range(5)]


def bk_r32(a, off=0):
    assert len(a) >= off + 5 and a[off + 4] <= 15
    return a[off] | (a[off + 1] << 7) | (a[off + 2] << 14) | (a[off + 3] << 21) | (a[off + 4] << 28)


def bk_pack(data: bytes):
    out = []
    for off in range(0, len(data), 7):
        chunk = data[off:off + 7]
        mask = 0
        for i, b in enumerate(chunk):
            if b & 0x80:
                mask |= 1 << i
        out.append(mask)
        out.extend(b & 0x7F for b in chunk)
    return out


def bk_unpack(a, size: int) -> bytes:
    out = bytearray(size)
    i = 0
    j = 0
    while j < size:
        n = min(7, size - j)
        mask = a[i]
        i += 1
        assert (mask >> n) == 0
        for k in range(n):
            b = a[i]
            i += 1
            assert b < 128
            out[j] = b | (((mask >> k) & 1) << 7)
            j += 1
    assert i == len(a)
    return bytes(out)


def sysex_frame(cmd: int, args) -> list[int]:
    for b in args:
        assert 0 <= b < 128, f"SysEx byte out of range: {b}"
    return [0xF0, 0x7D, 0x46, 0x4C, cmd, *args, 0xF7]


def sysex_line(t_ms: int, cmd: int, args) -> str:
    frame = sysex_frame(cmd, args)
    return f"{t_ms} sysex " + " ".join(f"{b:02X}" for b in frame)


def run_script(tmp_path, lines, flash_path=None):
    tmp_path.mkdir(parents=True, exist_ok=True)
    script = tmp_path / "script.txt"
    script.write_text("\n".join(lines) + "\n")
    out_prefix = tmp_path / "out"
    env = os.environ.copy()
    if flash_path is not None:
        env["FRODHES_FLASH"] = str(flash_path)
    else:
        env.pop("FRODHES_FLASH", None)
    p = subprocess.run(
        [HOST, str(out_prefix), str(script)],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    replies = []
    for line in p.stdout.splitlines():
        m = re.search(r"sysex-out\s+((?:[0-9A-Fa-f]{2}\s*)+)$", line)
        if m:
            raw = [int(x, 16) for x in m.group(1).split()]
            assert raw[0] == 0xF0 and raw[-1] == 0xF7
            assert raw[1:4] == [0x7D, 0x46, 0x4C]
            for b in raw[1:-1]:
                assert b < 128, f"Reply byte >= 128: {b:#x}"
            replies.append((raw[4], raw[5:-1]))
    return p.stdout, replies


def parse_manifest(args):
    assert args[0] == 1, f"Unexpected protocol version {args[0]}"
    assert args[1] == 0, f"BACKUP_LIST failed with rc={args[1]}"
    count = args[2]
    assert count == len(BACKUP_IDS)
    assert len(args) == 3 + count * 11
    objs = []
    for i, want_id in enumerate(BACKUP_IDS):
        p = 3 + i * 11
        oid = args[p]
        assert oid == want_id
        sz = bk_r32(args, p + 1)
        crc = bk_r32(args, p + 6)
        objs.append({"id": oid, "size": sz, "crc": crc})
    return objs


def test_ed_info(tmp_path):
    _, replies = run_script(tmp_path, [
        sysex_line(100, 0x01, []),
        "200 end",
    ])
    assert len(replies) == 1
    cmd, args = replies[0]
    assert cmd == 0x01
    nul = args.index(0)
    ver = bytes(args[:nul]).decode("ascii")
    assert len(ver) > 0
    p = nul + 1
    assert args[p] == 3 and 64 <= args[p + 1] <= 80 and args[p + 2:p + 5] == [0, 64, 0]
    p += 5
    engines = []
    for _ in range(3):
        z = args.index(0, p)
        engines.append(bytes(args[p:z]).decode("ascii"))
        p = z + 1
    assert engines == ["RHODES", "VIBES", "MARIMBA"]
    assert args[p:p + 3] == [0x42, 0x01, 0x03]


def test_backup_roundtrip_and_reboot_persistence(tmp_path):
    flash_src = tmp_path / "src.flash"
    flash_dst = tmp_path / "dst.flash"

    # Step 1: Create state on source device:
    # - Turn octave up, tweak a knob, save to U01 (BTN_SAVE=9 twice),
    # - Record a couple of notes in the sequencer (BTN_SEQ=11, BTN_REC=13, play keys, BTN_PLAY=12)
    # - Query BACKUP_LIST while sequencer is playing (verifies transport is stopped)
    setup_lines = [
        "100 btn 1",             # OCT+
        "150 turn 2 10",         # KNOB1 +10
        "200 btn 9",             # SAVE (open save)
        "250 btn 9",             # SAVE (confirm U01)
        "350 midi 0xB0 63 127",  # SEQ REC on (starts recording & playing)
        "450 midi 0x90 60 100",  # C4 on
        "550 midi 0x80 60 0",    # C4 off
        "600 midi 0x90 64 90",   # E4 on
        "700 midi 0x80 64 0",    # E4 off
        "750 midi 0xB0 63 0",    # SEQ REC off (keeps playing)
        sysex_line(850, 0x41, []),  # BACKUP_LIST
        "4000 end",                 # allow auto-save of pattern + settings to flash_src
    ]
    _, replies = run_script(tmp_path / "s1", setup_lines, flash_path=flash_src)
    assert len(replies) == 1 and replies[0][0] == 0x41
    manifest = parse_manifest(replies[0][1])
    by_id = {o["id"]: o for o in manifest}

    assert by_id[0]["size"] == 256 and by_id[0]["crc"] != 0
    assert by_id[1]["size"] == 256 and by_id[1]["crc"] != 0
    assert by_id[2]["size"] > 16 and by_id[2]["crc"] != 0
    assert by_id[6]["size"] > 0 and by_id[6]["crc"] != 0
    for empty_id in [3, 4, 5, 7, 8, 9, 32, 33, 34]:
        assert by_id[empty_id]["size"] == 0 and by_id[empty_id]["crc"] == 0

    # Step 2: Capture all objects via BACKUP_LIST + BACKUP_GET chunks
    get_lines = [sysex_line(100, 0x41, [])]
    t = 150
    reqs = []
    for o in manifest:
        for off in range(0, o["size"], CHUNK):
            sz = min(CHUNK, o["size"] - off)
            get_lines.append(sysex_line(t, 0x42, [o["id"], *bk_u32(off), sz & 127, sz >> 7]))
            reqs.append((o["id"], off, sz))
            t += 20
    get_lines.append(f"{t + 100} end")

    _, get_replies = run_script(tmp_path / "s2", get_lines, flash_path=flash_src)
    assert get_replies[0][0] == 0x41
    manifest2 = parse_manifest(get_replies[0][1])
    captured = {o["id"]: bytearray(o["size"]) for o in manifest2}
    for (cmd, args), (oid, off, sz) in zip(get_replies[1:], reqs):
        assert cmd == 0x42
        assert args[0] == oid and args[1] == 0
        assert bk_r32(args, 2) == off
        assert (args[7] | (args[8] << 7)) == sz
        chunk = bk_unpack(args[9:], sz)
        captured[oid][off:off + sz] = chunk

    for o in manifest2:
        data = bytes(captured[o["id"]])
        want_crc = zlib.crc32(data) & 0xFFFFFFFF if o["size"] else 0
        assert want_crc == o["crc"], f"CRC mismatch on object {o['id']}"

    # Step 3: Restore onto a completely fresh device (flash_dst) in fm1backup.js order
    restore_order = [o for o in manifest2[2:]] + [manifest2[1], manifest2[0]]
    put_lines = []
    t = 100
    for o in restore_order:
        oid = o["id"]
        data = bytes(captured[oid])
        if oid >= 32:
            # Empty sample slot: fm1backup.js sends cmd 14 (SMP_ERASE)
            put_lines.append(sysex_line(t, 0x0E, [oid - 32]))
            t += 20
            continue
        put_lines.append(sysex_line(t, 0x43, [0, oid, *bk_u32(o["size"]), *bk_u32(o["crc"])]))
        t += 20
        for off in range(0, o["size"], CHUNK):
            chunk = data[off:off + CHUNK]
            put_lines.append(sysex_line(t, 0x43, [1, oid, *bk_u32(off), *bk_pack(chunk)]))
            t += 20
        put_lines.append(sysex_line(t, 0x43, [2, oid]))
        t += 120
    # Verify immediately after restore with BACKUP_LIST
    put_lines.append(sysex_line(t + 50, 0x41, []))
    put_lines.append(f"{t + 200} end")

    _, put_replies = run_script(tmp_path / "s3", put_lines, flash_path=flash_dst)
    for cmd, args in put_replies[:-1]:
        if cmd == 0x0E:
            assert args[1] == 0
        else:
            assert cmd == 0x43 and args[2] == 0, f"PUT error: {args}"
    after_restore = {o["id"]: o for o in parse_manifest(put_replies[-1][1])}
    orig = {o["id"]: o for o in manifest2}
    for oid in [0, 1, 2, 6]:
        assert after_restore[oid] == orig[oid], f"Post-restore mismatch on id {oid}"

    # Step 4: Reboot from flash_dst and verify persisted objects (1, 2, 6) survive power cycle
    _, boot_replies = run_script(tmp_path / "s4", [
        sysex_line(100, 0x41, []),
        "200 end",
    ], flash_path=flash_dst)
    after_boot = {o["id"]: o for o in parse_manifest(boot_replies[0][1])}
    for oid in [1, 2, 6]:
        assert after_boot[oid] == orig[oid], f"Post-reboot mismatch on id {oid}"


def test_backup_error_paths(tmp_path):
    # 1. GET without prior LIST -> rc 5 (stale)
    # 2. PUT bad CRC on commit -> rc 2
    # 3. PUT out-of-order offset -> rc 1
    # 4. PUT abort (op 3) -> rc 0, and invalidates previous LIST (subsequent GET -> rc 5)
    # 5. SMP_ERASE (cmd 14) on slots 0..2 -> rc 0
    bad_settings = bytes([2] + [0] * 255)
    wrong_crc = (zlib.crc32(bad_settings) ^ 0x12345678) & 0xFFFFFFFF
    lines = [
        # GET without LIST -> rc 5
        sysex_line(100, 0x42, [0, *bk_u32(0), 16, 0]),
        # LIST -> rc 0
        sysex_line(150, 0x41, []),
        # PUT begin id=0 with wrong CRC -> rc 0
        sysex_line(200, 0x43, [0, 0, *bk_u32(256), *bk_u32(wrong_crc)]),
        # PUT chunk off=10 (out of order, expected 0) -> rc 1
        sysex_line(250, 0x43, [1, 0, *bk_u32(10), *bk_pack(bad_settings[:16])]),
        # PUT chunk off=0 (all 256 bytes) -> rc 0
        sysex_line(300, 0x43, [1, 0, *bk_u32(0), *bk_pack(bad_settings)]),
        # PUT commit -> rc 2 (CRC mismatch)
        sysex_line(350, 0x43, [2, 0]),
        # PUT begin id=0, then abort -> rc 0
        sysex_line(400, 0x43, [0, 0, *bk_u32(256), *bk_u32(zlib.crc32(bad_settings) & 0xFFFFFFFF)]),
        sysex_line(450, 0x43, [3, 0]),
        # GET after PUT -> rc 5 (LIST invalidated)
        sysex_line(500, 0x42, [0, *bk_u32(0), 16, 0]),
        # SMP_ERASE slots 0, 1, 2 -> rc 0
        sysex_line(550, 0x0E, [0]),
        sysex_line(570, 0x0E, [1]),
        sysex_line(590, 0x0E, [2]),
        "700 end",
    ]
    _, replies = run_script(tmp_path, lines)
    assert replies[0][0] == 0x42 and replies[0][1][1] == 5
    assert replies[1][0] == 0x41 and replies[1][1][1] == 0
    assert replies[2] == (0x43, [0, 0, 0])
    assert replies[3] == (0x43, [1, 0, 1])
    assert replies[4] == (0x43, [1, 0, 0])
    assert replies[5] == (0x43, [2, 0, 2])
    assert replies[6] == (0x43, [0, 0, 0])
    assert replies[7] == (0x43, [3, 0, 0])
    assert replies[8][0] == 0x42 and replies[8][1][1] == 5
    assert replies[9] == (0x0E, [0, 0])
    assert replies[10] == (0x0E, [1, 0])
    assert replies[11] == (0x0E, [2, 0])


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_web_fm1backup_js_roundtrip():
    code = r"""
import assert from "node:assert/strict";
import { BACKUP_IDS, BACKUP_CMD, bkU32, bkR32, bkPack, bkUnpack, bkCrc, captureBackup, readBackup, restoreBackup } from "./web/fm1backup.js";

const store = new Map(BACKUP_IDS.map((id) => [id, new Uint8Array(0)]));
store.set(0, Uint8Array.from({ length: 256 }, (_, i) => (i * 7 + 3) & 255));
store.set(1, Uint8Array.from({ length: 256 }, (_, i) => (i * 11 + 5) & 255));
store.set(2, Uint8Array.from({ length: 48 }, (_, i) => (i * 13 + 1) & 255));
store.set(6, Uint8Array.from({ length: 1200 }, (_, i) => (i * 17 + 9) & 255));

const restored = new Map();
let cur = null;
const request = async ([cmd, args]) => {
  if (cmd === BACKUP_CMD.LIST) {
    return [1, 0, BACKUP_IDS.length, ...BACKUP_IDS.flatMap((id) => {
      const b = store.get(id);
      return [id, ...bkU32(b.length), ...bkU32(b.length ? bkCrc(b) : 0)];
    })];
  }
  if (cmd === BACKUP_CMD.GET) {
    const id = args[0], off = bkR32(args, 1), sz = args[6] | (args[7] << 7);
    const slice = store.get(id).subarray(off, off + sz);
    return [id, 0, ...bkU32(off), sz & 127, sz >>> 7, ...bkPack(slice)];
  }
  if (cmd === BACKUP_CMD.PUT) {
    const [op, id] = args;
    if (op === 0) { cur = { id, size: bkR32(args, 2), crc: bkR32(args, 7), buf: new Uint8Array(bkR32(args, 2)), off: 0 }; return [0, id, 0]; }
    if (op === 1) {
      const off = bkR32(args, 2), n = Math.min(256, cur.size - off);
      cur.buf.set(bkUnpack(args.slice(7), n), off);
      return [1, id, 0];
    }
    if (op === 2) {
      assert.equal(cur.size ? bkCrc(cur.buf) : 0, cur.crc);
      restored.set(id, cur.buf);
      return [2, id, 0];
    }
    return [op, id, 0];
  }
  if (cmd === 14) { restored.set(32 + args[0], new Uint8Array(0)); return [args[0], 0]; }
  throw new Error("unexpected cmd " + cmd);
};

const archive = await captureBackup(request, "20261122.0");
const parsed = readBackup(JSON.stringify(archive));
assert.equal(parsed.format, "felucca-backup");
assert.equal(parsed.objects.length, 13);
await restoreBackup(request, JSON.stringify(archive));
for (const id of BACKUP_IDS) assert.deepEqual(restored.get(id), store.get(id));
"""
    subprocess.run(["node", "--input-type=module", "-e", code], cwd=ROOT, check=True)
