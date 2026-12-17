# SPDX-License-Identifier: GPL-3.0-only
"""Tests for user-focused GitHub release note generation in tools/publish.py."""
import os
import subprocess
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import publish  # noqa: E402


def test_structured_release_notes_and_trailers():
    commits = [
        (
            "1111111",
            "version bump to 20261206.0",
            "",
        ),
        (
            "2222222",
            "Fix key-off resonator feedback loop",
            "\n".join([
                "Internal details about eps extrapolation.",
                "",
                "Release Notes:",
                "Prevents a key-off feedback loop when RELEASE and NOISE are turned all the way up.",
                "",
                "- Fixed key-off harmonic self-oscillation when playing fast Note-Off releases from external MIDI keyboards.",
                "- Improved low-end BARK overdrive headroom above 5.0.",
                "",
                "Tested:",
                "- pytest tests/py/test_release_vel.py",
                "- build.sh --c1 passes",
            ]),
        ),
        (
            "3333333",
            "Expand low-end Rhodes and Wurlitzer bark",
            "\n".join([
                "Release-Summary: Deepens low-end Rhodes and Wurlitzer overdrive punch at high velocities.",
                "Release-Note: Turned BARK above 5.0 into an overdriven growl curve without losing bass weight.",
                "Tested (host): all green.",
            ]),
        ),
    ]
    notes = publish.build_release_notes("20261206.0", prev_tag="v20261201.1", commits=commits)
    lines = notes.splitlines()

    # Opening paragraph joins explicit English summaries cleanly
    assert lines[0] == (
        "Bark EP v20261206.0 prevents a key-off feedback loop when RELEASE and NOISE are turned all the way up. "
        "It also deepens low-end Rhodes and Wurlitzer overdrive punch at high velocities."
    )

    # Version bump and Tested lines must never leak into release notes
    assert "version bump" not in notes.lower()
    assert "test_release_vel.py" not in notes
    assert "build.sh" not in notes

    # Categorized sections
    assert "### What's New & Improved" in notes
    assert "- Improved low-end BARK overdrive headroom above 5.0." in notes
    assert "- Turned BARK above 5.0 into an overdriven growl curve without losing bass weight." in notes

    assert "### Bug Fixes" in notes
    assert "- Fixed key-off harmonic self-oscillation when playing fast Note-Off releases from external MIDI keyboards." in notes

    # Packages & changelog range
    assert "### Packages & Installation" in notes
    assert "`bark-ep-20261206.0-c1.fwsc`" in notes
    assert "`bark-ep-20261206.0.dock`" in notes
    assert "`bark-ep-20261206.0-mpc.zip`" in notes
    assert "`bark-ep-lv2_20261206.0_arm64.deb`" in notes
    assert "`bark-ep-lv2_20261206.0_armhf.deb`" in notes
    assert "`bark-ep-lv2_20261206.0_amd64.deb`" in notes
    assert "`bark-ep-lv2_20261206.0_i386.deb`" in notes
    assert "`bark-ep-plugin-windows.zip`" in notes
    assert "Full commit log: `v20261201.1...v20261206.0`" in notes


def test_fallback_plain_commit_subjects_and_shorthand():
    commits = [
        ("aaaa001", "Add fm1-dock module target (bark-ep.dock)", ""),
        ("aaaa002", "Move P_DL_SW to CC 115 and implement MIDI CA-031 14-bit velocity (CC 88)", ""),
        ("aaaa003", "bump to 20261201.1", ""),
        ("aaaa004", "Fix fm1-dock octave tracking, !FR_BARS MIDI/PC guards, FX_RAM, and seq bank reload", ""),
        ("aaaa005", "Fix USB Audio playback (FELUCCA_UAC_OUT) using EP4 OUT", ""),
        ("aaaa006", "Internal test harness cleanup", "Release-Note: none"),
    ]
    notes = publish.build_release_notes("20261201.1", prev_tag="v20261201.0", commits=commits)
    summary = notes.splitlines()[0]

    # Synthesized English summary covers features and fixes concisely
    assert summary.startswith("Bark EP v20261201.1 includes ")
    assert "adding fm1-dock module target (bark-ep.dock)" in summary
    assert "resolves issues with " in summary

    # Shorthand expanded cleanly without duplication
    assert "- Move Delay switch (P_DL_SW) to CC 115 and implement MIDI CA-031 14-bit velocity (CC 88)." in notes
    assert "dock/Rhodes-only build MIDI/PC guards" in notes
    assert "sequencer bank reload" in notes
    assert "USB Audio playback (USB Audio playback)" not in notes
    assert "Fix USB Audio playback using EP4 OUT." in notes

    # Excluded commits stay excluded
    assert "bump to 20261201.1" not in notes
    assert "Internal test harness cleanup" not in notes

    assert "### What's New & Improved" in notes
    assert "### Bug Fixes" in notes


def test_release_notes_use_current_plugin_name():
    commits = [
        ("Convert Frodhes to Bark-EP", ""),
        ("Refresh the MPC skin", "Release Notes:\n- Updated the Frodhes-Bark backgrounds."),
    ]
    notes = publish.build_release_notes("20261206.0", commits=commits)
    assert "- Use the Bark-EP name." in notes
    assert "- Updated the Bark-EP backgrounds." in notes
    assert "frodhes" not in notes.lower()


def test_cli_print_notes_and_dry_run():
    p_notes = subprocess.run(
        [sys.executable, os.path.join(ROOT, "tools", "publish.py"), "--print-notes"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    out = p_notes.stdout
    assert "fmhub.json OK" not in out
    assert "### Packages & Installation" in out
    assert "Full commit log:" in out

    p_dry = subprocess.run(
        [sys.executable, os.path.join(ROOT, "tools", "publish.py"), "--dry-run", "--skip-git-check"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    assert "[dry-run] gh release create v" in p_dry.stdout
    assert "bark-ep-lv2_" in p_dry.stdout and "_arm64.deb" in p_dry.stdout
    release_cmd = next(ln for ln in p_dry.stdout.splitlines() if ln.startswith("[dry-run] gh release "))
    assert "_i386.deb" in release_cmd and "_amd64.deb" in release_cmd
    assert "build/bark-ep-plugin-windows.zip" in release_cmd
    assert "--notes <generated>" in p_dry.stdout
    assert "--generate-notes" not in p_dry.stdout
    assert "--- Generated Release Notes Preview ---" in p_dry.stdout
