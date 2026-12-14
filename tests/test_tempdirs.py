"""offline tests of tempdirs.py: the playwright driver's own temp folder and
the sweep of what ended processes left.
run: uv run --frozen pytest -q tests/test_tempdirs.py"""

import contextlib
import ctypes
import datetime
import logging
import os
import shutil
import sys
import time
import types

import pytest

from weltsuche import tempdirs

windows = pytest.mark.skipif(sys.platform != "win32", reason="the rename test and creation times are windows'")


@pytest.fixture
def driver(monkeypatch):
    """playwright's own driver env, put back after the test, and no folder claimed after it."""
    _driver = pytest.importorskip("playwright._impl._driver")
    _transport = pytest.importorskip("playwright._impl._transport")
    monkeypatch.setattr(_transport, "get_driver_env", _driver.get_driver_env)
    yield _transport
    tempdirs.release()


def _folder(path, files=("prefs.js",), alive=True):
    path.mkdir(parents=True)
    for name in files:
        (path / name).write_text("x" * 10)
    if alive:
        (path / tempdirs.ALIVE).touch()
    return path


def _aged(path, hours=2):
    """`path` as if it last changed `hours` ago, past the sweep's hour of grace."""
    then = time.time() - hours * 3600
    os.utime(path, (then, then))
    return path


def _link(link, target):
    if sys.platform == "win32":
        import _winapi
        _winapi.CreateJunction(str(target), str(link))
    else:
        os.symlink(target, link, target_is_directory=True)


def test_the_driver_alone_gets_the_processes_own_temp_folder(tmp_path, driver):
    before = dict(os.environ)
    folder = tempdirs.claim(tmp_path)
    env = driver.get_driver_env()
    assert folder.parent == tmp_path / "browser-tmp" and folder.name.startswith(f"{os.getpid()}-")
    assert (env["TEMP"], env["TMP"], env["TMPDIR"]) == (str(folder), str(folder), str(folder))
    assert env["PW_LANG_NAME"] == "python"  # playwright's own env is still under it
    assert dict(os.environ) == before
    assert tempdirs._held(folder / ".alive") is True
    assert tempdirs.claim(tmp_path) == folder  # a second start keeps it, wrapped once
    tempdirs.release()
    assert not folder.exists()
    assert driver.get_driver_env().get("TEMP") == os.environ.get("TEMP")


def _left_alone(tmp_path, caplog):
    with caplog.at_level(logging.WARNING, "weltsuche.tempdirs"):
        assert tempdirs.claim(tmp_path) is None
    assert not (tmp_path / "browser-tmp").exists()
    assert "driver env is not the one weltsuche wraps" in caplog.text


def test_a_driver_env_that_takes_arguments_is_left_alone(tmp_path, driver, monkeypatch, caplog):
    def moved(lang):
        return {}
    monkeypatch.setattr(pytest.importorskip("playwright._impl._driver"), "get_driver_env", moved)
    monkeypatch.setattr(driver, "get_driver_env", moved)
    _left_alone(tmp_path, caplog)
    assert driver.get_driver_env is moved


def test_a_transport_that_no_longer_imports_the_drivers_env_is_left_alone(tmp_path, driver, monkeypatch, caplog):
    def its_own():
        return {}
    monkeypatch.setattr(driver, "get_driver_env", its_own)
    _left_alone(tmp_path, caplog)
    assert driver.get_driver_env is its_own


def test_a_connect_that_no_longer_calls_the_drivers_env_is_left_alone(tmp_path, driver, monkeypatch, caplog):
    original = driver.get_driver_env

    async def connect(self):
        return None
    monkeypatch.setattr(driver.PipeTransport, "connect", connect)
    _left_alone(tmp_path, caplog)
    assert driver.get_driver_env is original


def test_a_lock_another_process_holds_for_a_moment_claims_nothing(tmp_path, driver, caplog):
    folder = tmp_path / "browser-tmp" / tempdirs._own_name()
    probe = tempdirs.Lock(folder / ".alive")  # another start's sweep, probing the new folder
    assert probe.take()
    try:
        with caplog.at_level(logging.WARNING, "weltsuche.tempdirs"):
            assert tempdirs.claim(tmp_path) is None
        assert tempdirs._own["dir"] is None and "another process holds the lock" in caplog.text
        assert driver.get_driver_env().get("TEMP") == os.environ.get("TEMP")
    finally:
        probe.release()
    assert tempdirs.claim(tmp_path) == folder  # the next start claims it
    assert tempdirs._held(folder / ".alive") is True


def test_a_claimed_folder_that_went_away_is_made_again(tmp_path, driver):
    folder = tempdirs.claim(tmp_path)
    tempdirs._own["lock"].release()  # on posix a sweeper's rename takes it even while it is held
    shutil.rmtree(folder)
    assert tempdirs.claim(tmp_path) == folder
    assert folder.is_dir() and tempdirs._held(folder / ".alive") is True


def test_a_new_start_clears_what_an_earlier_driver_of_the_process_left(tmp_path, driver):
    folder = tempdirs.claim(tmp_path)
    # a driver that died under the memory cap never ran its own cleanup
    _folder(folder / "playwright_firefoxdev_profile-AAAAAA", files=("prefs.js", "places.sqlite"), alive=False)
    (folder / "playwright-artifacts-BBBBBB").mkdir()
    assert tempdirs.claim(tmp_path) == folder
    assert os.listdir(folder) == [".alive"]
    assert tempdirs._held(folder / ".alive") is True


def test_the_sweep_removes_dead_owners_folders_and_keeps_live_ones(tmp_path, driver, monkeypatch):
    root = tmp_path / "browser-tmp"
    renamed, rename = [], os.rename

    def recorded(src, dst):
        renamed.append(os.path.basename(src))
        return rename(src, dst)
    # a held lock alone keeps a folder: on windows the open lock file would fail the rename anyway
    monkeypatch.setattr(tempdirs.os, "rename", recorded)
    own = tempdirs.claim(tmp_path)
    (own / "playwright_firefoxdev_profile-AAAAAA").mkdir()
    live = _folder(root / "111-1")
    holder = tempdirs.Lock(live / ".alive")
    assert holder.take()
    _aged(live)
    _folder(root / "222-2" / "playwright_firefoxdev_profile-BBBBBB", files=("prefs.js", "places.sqlite"), alive=False)
    (root / "222-2" / ".alive").touch()  # its owner died: the lock file is there, held by nobody
    _aged(root / "222-2")
    _aged(_folder(root / "333-3", alive=False))  # died before it took its lock
    _folder(root / "555-5", alive=False)  # made moments ago: its owner may be about to take its lock
    _folder(root / ".trash-999-444-4")  # a sweeper that ended midway
    (root / "legacy-swept").touch()
    try:
        tempdirs._sweep_own(root)
        assert sorted(os.listdir(root)) == sorted([own.name, "111-1", "555-5", "legacy-swept"])
        assert sorted(renamed) == ["222-2", "333-3"]
        assert sorted(os.listdir(live)) == [".alive", "prefs.js"]
        assert sorted(os.listdir(own)) == [".alive", "playwright_firefoxdev_profile-AAAAAA"]
    finally:
        holder.release()


def test_a_folder_still_in_use_is_kept(tmp_path, monkeypatch):
    root = tmp_path / "browser-tmp"
    dead = _aged(_folder(root / "222-2", files=("parent.lock",)))
    with contextlib.ExitStack() as held:
        if sys.platform == "win32":
            # a firefox that outlived its owner holds files open: the rename fails
            held.enter_context(open(dead / "parent.lock", "rb"))
        else:
            def refused(src, dst):
                raise PermissionError(13, "in use", str(src))
            monkeypatch.setattr(tempdirs.os, "rename", refused)
        tempdirs._sweep_own(root)
    assert sorted(os.listdir(root)) == ["222-2"]
    assert sorted(os.listdir(dead)) == [".alive", "parent.lock"]


def test_the_sweep_never_follows_a_link_out_of_its_folder(tmp_path):
    root = tmp_path / "browser-tmp"
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("mine")
    dead = _folder(root / "222-2")
    _link(dead / "into-outside", outside)
    _aged(dead)
    root_link = root / "333-3"
    _link(root_link, outside)
    tempdirs._sweep_own(root)
    assert sorted(os.listdir(root)) == ["333-3"]  # the dead folder went; the link at the top was not touched
    assert os.listdir(outside) == ["keep.txt"] and (outside / "keep.txt").read_text() == "mine"


def test_two_sweepers_on_one_folder_log_nothing_for_what_went(tmp_path, monkeypatch, caplog):
    root = tmp_path / "browser-tmp"
    _aged(_folder(root / "222-2", files=("a.txt", "b.txt")))
    rmtree = tempdirs.shutil.rmtree

    def raced(path, onexc):
        # the other sweeper deletes files under this one's walk: delete pending, then gone
        rmtree(path)
        onexc(os.unlink, os.path.join(path, "a.txt"), PermissionError(13, "delete pending"))
    monkeypatch.setattr(tempdirs.shutil, "rmtree", raced)
    with caplog.at_level(logging.INFO, "weltsuche.tempdirs"):
        tempdirs._sweep_own(root)
    assert os.listdir(root) == []
    assert [r.getMessage() for r in caplog.records] == [
        "tempdirs: removed 1 browser temp folders of ended processes, 0.0 mb"]


def test_a_rename_another_sweeper_won_logs_nothing(tmp_path, monkeypatch, caplog):
    root = tmp_path / "browser-tmp"
    dead = _aged(_folder(root / "222-2"))

    def won(src, dst):
        raise FileNotFoundError(2, "the system cannot find the file specified", str(src))
    monkeypatch.setattr(tempdirs.os, "rename", won)
    with caplog.at_level(logging.INFO, "weltsuche.tempdirs"):
        assert tempdirs._discard(dead, root, ".trash-1-222-2", logging.WARNING) is None
    assert caplog.records == []


def test_the_sweep_never_raises(tmp_path, monkeypatch, caplog):
    def broken(root):
        raise RuntimeError("disk gone")
    monkeypatch.setattr(tempdirs, "_sweep_own", broken)
    with caplog.at_level(logging.WARNING, "weltsuche.tempdirs"):
        tempdirs.sweep(tmp_path, tmp_path)
    assert "the sweep failed" in caplog.text


def _born(path, when):
    """`path`, a folder, as if it was made at `when` (epoch seconds): its creation time set back."""
    from ctypes import wintypes
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.CreateFileW.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                                     wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
    kernel32.SetFileTime.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.FILETIME), wintypes.LPVOID,
                                     wintypes.LPVOID)
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    # FILE_WRITE_ATTRIBUTES, shared, OPEN_EXISTING, FILE_FLAG_BACKUP_SEMANTICS (a folder)
    handle = kernel32.CreateFileW(str(path), 0x100, 7, None, 3, 0x02000000, None)
    assert handle != wintypes.HANDLE(-1).value, ctypes.get_last_error()
    ticks = round(when * 10**7) + 116444736000000000
    try:
        made = wintypes.FILETIME(ticks & 0xFFFFFFFF, ticks >> 32)
        assert kernel32.SetFileTime(handle, ctypes.byref(made), None, None), ctypes.get_last_error()
    finally:
        kernel32.CloseHandle(handle)
    return path


def _profile(temp, name, platform_dir, old, born=None):
    """a firefox profile; an old one was made and last written two days ago, or made at `born`."""
    path = _folder(temp / name, files=("prefs.js",), alive=False)
    (path / "compatibility.ini").write_text(
        f"[Compatibility]\nLastVersion=158.0.1\nLastOSABI=WINNT_x86_64-msvc\nLastPlatformDir={platform_dir}\n"
        f"LastAppDir={platform_dir}\\browser\n")
    then = time.time() - 2 * 86400
    if old:
        for p in (*path.iterdir(), path):
            os.utime(p, (then, then))
    if old or born is not None:
        _born(path, then if born is None else born)
    return path


def _launched(data, *pids, at=None, seconds=5.0, name="weltsuche.log"):
    """weltsuche's log in `data` with a camoufox launch of each pid logged at `at`, as browser.py logs it;
    by default as the launches that made the old profiles of two days ago ended."""
    data.mkdir(parents=True, exist_ok=True)
    at = time.time() - 2 * 86400 + 2 if at is None else at
    stamp = datetime.datetime.fromtimestamp(at).strftime("%Y-%m-%d %H:%M:%S")
    with open(data / name, "a", encoding="utf-8") as fh:
        fh.write(f"{stamp} 7 I weltsuche.server: weltsuche started\n")
        fh.writelines(f"{stamp} {pid} I weltsuche.browser: browser: camoufox 158.0.1-beta.41 started in {seconds}s\n"
                      for pid in pids)


@windows
def test_the_legacy_sweep_takes_only_old_unused_camoufox_profiles(tmp_path):
    temp, install = tmp_path / "temp", tmp_path / "cache" / "camoufox"
    camoufox_build = install / "browsers" / "official" / "158.0.1-beta.41-2644bd14"
    stock_build = tmp_path / "ms-playwright" / "firefox-1490" / "firefox"
    (temp / "playwright-artifacts-unpair").mkdir(parents=True)  # made now, two days after the profile
    oldcam = _profile(temp, "playwright_firefoxdev_profile-oldcam", camoufox_build, old=True)
    (temp / "playwright-artifacts-paired").mkdir()
    _born(temp / "playwright-artifacts-paired", oldcam.stat().st_birthtime)
    _profile(temp, "playwright_firefoxdev_profile-stock1", stock_build, old=True)
    _profile(temp, "playwright_firefoxdev_profile-fresh1", camoufox_build, old=False)
    busy = _profile(temp, "playwright_firefoxdev_profile-busy01", camoufox_build, old=True)
    _profile(temp, "playwright_chromiumdev_profile-chrom1", camoufox_build, old=True)
    (temp / ".weltsuche-trash-999-playwright_firefoxdev_profile-left").mkdir()
    stamp = tmp_path / "data" / "browser-tmp" / "legacy-swept"
    _launched(tmp_path / "data", 11, 12, 13)  # three firefox profiles were made two days ago: three launches
    with open(busy / "prefs.js", "rb"):
        tempdirs._sweep_legacy(stamp, temp, tmp_path / "data", install)
    assert sorted(os.listdir(temp)) == ["playwright-artifacts-unpair", "playwright_chromiumdev_profile-chrom1",
                                        "playwright_firefoxdev_profile-busy01", "playwright_firefoxdev_profile-fresh1",
                                        "playwright_firefoxdev_profile-stock1"]
    # once a day: the busy one, free now, waits for tomorrow's sweep
    tempdirs._sweep_legacy(stamp, temp, tmp_path / "data", install)
    assert busy.exists()


@windows
def test_a_legacy_sweep_cut_short_is_done_at_the_next_start(tmp_path, monkeypatch):
    temp, install = tmp_path / "temp", tmp_path / "cache" / "camoufox"
    old = _profile(temp, "playwright_firefoxdev_profile-oldcam", install / "browsers" / "official" / "158", old=True)
    stamp = tmp_path / "data" / "browser-tmp" / "legacy-swept"
    _launched(tmp_path / "data", 11)
    real = tempdirs._discard

    def ended(*args):
        raise SystemExit  # the process ends while the sweep's thread is at work

    monkeypatch.setattr(tempdirs, "_discard", ended)
    with pytest.raises(SystemExit):
        tempdirs._sweep_legacy(stamp, temp, tmp_path / "data", install)
    monkeypatch.setattr(tempdirs, "_discard", real)
    tempdirs._sweep_legacy(stamp, temp, tmp_path / "data", install)
    assert not old.exists() and stamp.is_file()


@windows
def test_the_legacy_sweep_keeps_camoufox_profiles_its_log_does_not_prove(tmp_path, caplog):
    install = tmp_path / "cache" / "camoufox"
    build = install / "browsers" / "official" / "158.0.1-beta.41-2644bd14"
    # one launch logged, two profiles born in it: one is another camoufox program's, and nothing says which
    crowded, data = tmp_path / "temp1", tmp_path / "data1"
    _profile(crowded, "playwright_firefoxdev_profile-mine01", build, old=True)
    _profile(crowded, "playwright_firefoxdev_profile-other1", build, old=True)
    _launched(data, 21)
    # no launch logged at all: another program's
    stranger, elsewhere = tmp_path / "temp2", tmp_path / "data2"
    _profile(stranger, "playwright_firefoxdev_profile-other2", build, old=True)
    _launched(elsewhere)
    # one launch, and another program's camoufox, still in use, made its profile then too
    busy, third = tmp_path / "temp3", tmp_path / "data3"
    mine = _profile(busy, "playwright_firefoxdev_profile-mine03", build, old=True)
    _profile(busy, "playwright_firefoxdev_profile-other3", build, old=False, born=mine.stat().st_birthtime)
    _launched(third, 23)
    with caplog.at_level(logging.INFO, "weltsuche.tempdirs"):
        tempdirs._sweep_legacy(data / "browser-tmp" / "legacy-swept", crowded, data, install)
        tempdirs._sweep_legacy(elsewhere / "browser-tmp" / "legacy-swept", stranger, elsewhere, install)
        tempdirs._sweep_legacy(third / "browser-tmp" / "legacy-swept", busy, third, install)
    assert sorted(os.listdir(crowded)) == ["playwright_firefoxdev_profile-mine01", "playwright_firefoxdev_profile-other1"]
    assert os.listdir(stranger) == ["playwright_firefoxdev_profile-other2"]
    assert sorted(os.listdir(busy)) == ["playwright_firefoxdev_profile-mine03", "playwright_firefoxdev_profile-other3"]
    assert [r.getMessage() for r in caplog.records] == [
        f"tempdirs: kept 2 camoufox temp profiles in {crowded}, 0.0 mb: weltsuche's log does not prove them its own, "
        "and another program's look the same",
        f"tempdirs: kept 1 camoufox temp profiles in {stranger}, 0.0 mb: weltsuche's log does not prove them its own, "
        "and another program's look the same",
        f"tempdirs: kept 1 camoufox temp profiles in {busy}, 0.0 mb: weltsuche's log does not prove them its own, "
        "and another program's look the same"]


@windows
def test_legacy_profiles_reads_and_never_removes(tmp_path):
    install = tmp_path / "cache" / "camoufox"
    build = install / "browsers" / "official" / "158"
    temp, data = tmp_path / "temp", tmp_path / "data"
    mine = _profile(temp, "playwright_firefoxdev_profile-mine01", build, old=True)
    _profile(temp, "playwright_firefoxdev_profile-fresh1", build, old=False)
    _launched(data, 31, 32)
    assert tempdirs.legacy_profiles(temp, data, install) == ([mine], [])
    assert sorted(os.listdir(temp)) == ["playwright_firefoxdev_profile-fresh1", "playwright_firefoxdev_profile-mine01"]
    (data / "weltsuche.log").unlink()
    assert tempdirs.legacy_profiles(temp, data, install) == ([], [mine])


@windows
def test_launches_after_browser_tmp_was_made_prove_nothing(tmp_path):
    install = tmp_path / "cache" / "camoufox"
    temp, data = tmp_path / "temp", tmp_path / "data"
    logged = int(time.time()) - 2 * 86400
    profile = _profile(temp, "playwright_firefoxdev_profile-AAAAAA", install / "browsers" / "official" / "158",
                       old=True, born=logged - 3)
    _launched(data, 51, at=logged)  # its window: logged - 6 to logged + 2
    (data / "browser-tmp").mkdir()
    # claim made browser-tmp just before the launch and the driver's profile went there: this one is another program's
    _born(data / "browser-tmp", logged - 5.5)
    assert tempdirs.legacy_profiles(temp, data, install) == ([], [profile])
    # browser-tmp made after the launch had ended: the launch put its profile in the system's temp folder
    _born(data / "browser-tmp", logged + 2.5)
    assert tempdirs.legacy_profiles(temp, data, install) == ([profile], [])


def test_launch_windows_come_from_weltsuches_own_launch_lines(tmp_path):
    base = datetime.datetime(2026, 12, 1, 10, 0, 0).timestamp()
    (tmp_path / "weltsuche.log.1").write_bytes(
        b"2026-12-01 10:00:00 41 I weltsuche.browser: browser: camoufox 158.0.1-beta.41 started in 3.4s\r\n"
        b"2026-12-01 10:05:00 42 I weltsuche.browser: browser: camoufox ? started in 12.0s\n")
    (tmp_path / "weltsuche.log").write_bytes(
        b"2026-12-01 10:05:00 42 I weltsuche.browser: browser: camoufox ? started in 12.0s\n"  # the same line in both files
        b"2026-12-01 10:06:00 43 I weltsuche.fetch: page says: browser: camoufox 1 started in 2.0s\n"
        b"2026-12-01 10:07:00 44 W weltsuche.browser: browser: camoufox 1 started in 2.0s\n"
        b"2026-12-01 10:08:00 45 I weltsuche.browser: browser: camoufox 158 started in 2.5s and more\n"
        b"2026-12-41 10:08:00 47 I weltsuche.browser: browser: camoufox 158 started in 2.5s\n"
        b"2026-12-01 10:09:00 46 I weltsuche.browser: browser: camoufox 158 started in 2.5s\n")
    assert tempdirs.launch_windows(tmp_path) == [(base - 4.4, base + 2.0), (base + 300 - 13.0, base + 302.0),
                                                 (base + 540 - 3.5, base + 542.0)]
    # only the last bytes of each file: the cut line and what is before it are not read
    assert tempdirs.launch_windows(tmp_path, max_bytes=100) == [(base + 300 - 13.0, base + 302.0),
                                                                (base + 540 - 3.5, base + 542.0)]
    assert tempdirs.launch_windows(tmp_path / "none") == []


def test_only_a_processes_last_launch_without_a_clean_stop_names_a_window(tmp_path):
    base = datetime.datetime(2026, 12, 1, 10, 0, 0).timestamp()
    (tmp_path / "weltsuche.log.1").write_bytes(
        b"2026-12-01 10:00:00 50 I weltsuche.browser: browser: camoufox 158 started in 3.0s\n"
        b"2026-12-01 10:01:00 51 I weltsuche.browser: browser: camoufox 158 started in 3.0s\n")
    (tmp_path / "weltsuche.log").write_bytes(
        b"2026-12-01 10:02:00 50 I weltsuche.browser: browser: camoufox 158 started in 3.0s\n"  # its first was closed
        b"2026-12-01 10:03:00 51 I weltsuche.server: weltsuche stopped\r\n"  # closed cleanly, its profile went
        b"2026-12-01 10:04:00 52 I weltsuche.browser: browser: camoufox 158 started in 3.0s\n"
        b"2026-12-01 10:05:00 53 I weltsuche.server: weltsuche stopped\n")  # stopped with no launch: no window
    assert tempdirs.launch_windows(tmp_path) == [(base + 120 - 4.0, base + 122.0), (base + 240 - 4.0, base + 242.0)]


def test_a_launch_logged_in_an_hour_the_clock_change_repeats_names_no_window(tmp_path, monkeypatch):
    class Repeated(datetime.datetime):
        """local time where 01:00 to 02:00 comes twice, an hour apart, as when the clocks go back."""

        def timestamp(self):
            return super().timestamp() + (3600 if self.fold and self.hour == 1 else 0)
    monkeypatch.setattr(tempdirs, "datetime", types.SimpleNamespace(datetime=Repeated))
    (tmp_path / "weltsuche.log").write_bytes(
        b"2026-12-01 01:30:00 41 I weltsuche.browser: browser: camoufox 158 started in 3.0s\n"
        b"2026-12-01 10:00:00 42 I weltsuche.browser: browser: camoufox 158 started in 3.0s\n")
    at = datetime.datetime(2026, 12, 1, 10, 0, 0).timestamp()
    assert tempdirs.launch_windows(tmp_path) == [(at - 4.0, at + 2.0)]


def test_a_birth_is_proven_only_where_launches_account_for_every_profile():
    windows = [(100.0, 110.0), (105.0, 112.0), (200.0, 205.0), (300.0, 305.0)]
    births = [99.9, 100.0, 108.0, 112.0, 200.5, 300.0, 305.0, 305.1]
    # 100-112: two launches overlap, three profiles; 200-205: one and one; 300-305: one launch, two profiles
    assert tempdirs.proven_births(births, windows) == {200.5}
    assert tempdirs.proven_births([100.0, 112.0, 200.5], windows) == {100.0, 112.0, 200.5}
    assert tempdirs.proven_births([150.0], windows) == set()
