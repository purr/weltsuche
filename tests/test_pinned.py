"""pinned.py's sweep of what earlier pins and cut-short downloads left in
a program's folder, offline.
run: uv run --frozen pytest -q tests/test_pinned.py"""

import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest

from tests.helpers import run
from weltsuche import pinned, state


def _make(root, *names, age_s=0):
    """files (a name with a dot first or a file name) and folders (a name
    ending in /), each changed `age_s` ago."""
    for name in names:
        path = root / name.rstrip("/")
        if name.endswith("/"):
            path.mkdir(parents=True)
            (path / "inside.txt").write_bytes(b"x")
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"x")
        then = time.time() - age_s
        os.utime(path, (then, then))


def test_a_sweep_removes_older_pins_and_stale_leftovers_only(tmp_path):
    root = tmp_path / "aria2"
    _make(root, "1.36.0/", "1.9.9/", "1.37.0/", "1.38.0/", "state/", "bundle.json", "1.30.0", ".trash-7-1.35.0/",
          ".b.zip.456.part", ".unpack-456/")
    _make(root, ".a.zip.123.part", ".unpack-123/", age_s=3700)
    pinned.sweep(root, "1.37.0")
    assert sorted(p.name for p in root.iterdir()) == [
        ".b.zip.456.part", ".unpack-456", "1.30.0", "1.37.0", "1.38.0", "bundle.json", "state"]
    assert (root / "1.37.0" / "inside.txt").is_file()


def _waiting_program():
    if os.name == "nt":
        return Path(os.environ["SystemRoot"]) / "System32" / "PING.EXE", ["-n", "30", "127.0.0.1"]
    found = shutil.which("sleep")
    if not found:
        pytest.skip("no sleep program to run")
    return Path(found), ["30"]


def test_an_older_pins_folder_stays_while_its_program_runs(tmp_path):
    program, args = _waiting_program()
    root = tmp_path / "tor"
    (root / "16.0.2" / "tor").mkdir(parents=True)
    (root / "16.0.2" / "geoip").write_bytes(b"x")
    exe = root / "16.0.2" / "tor" / program.name
    shutil.copy(program, exe)
    child = subprocess.Popen([str(exe), *args], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        pinned.sweep(root, "16.0.3")
        assert sorted(p.name for p in (root / "16.0.2").rglob("*")) == sorted(["geoip", "tor", program.name])
    finally:
        child.kill()
        child.wait(timeout=10)
    pinned.sweep(root, "16.0.3")
    assert list(root.iterdir()) == []


class _Build(pinned.Pinned):
    def build(self):
        return pinned.Build(what="aria2c", long_name="aria2c 1.37.0", file="a.zip", sha256="ab", sources=(),
                            program="aria2c.exe", folder="1.37.0", max_bytes=1)


def test_ensure_sweeps_once_the_program_is_in_place(tmp_path):
    root = tmp_path / "aria2"
    _make(root, "1.36.0/", "1.37.0/aria2c.exe")
    state.write_json_atomic(root / "bundle.json", {"version": 1, "file": "a.zip", "sha256": "ab"})
    exe, note = run(_Build(None, root, None).ensure())
    assert (exe, note) == (root / "1.37.0" / "aria2c.exe", "")
    assert sorted(p.name for p in root.iterdir()) == ["1.37.0", "bundle.json"]


def test_ensure_sweeps_before_it_downloads(tmp_path):
    root = tmp_path / "aria2"
    _make(root, "1.36.0/", ".a.zip.456.part")
    _make(root, ".a.zip.123.part", ".unpack-123/", age_s=3700)
    fetcher, seen = _Build(None, root, None), []

    async def cut_short(name, archive):
        seen.append(sorted(p.name for p in root.iterdir()))
        raise pinned.Refusal("network error: the download was cut short")

    fetcher._download = cut_short
    with pytest.raises(pinned.Refusal, match="cut short"):
        run(fetcher.ensure())
    assert seen == [[".a.zip.456.part"]]
    assert sorted(p.name for p in root.iterdir()) == [".a.zip.456.part"]
