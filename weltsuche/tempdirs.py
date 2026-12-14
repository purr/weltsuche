"""the playwright driver's temp folder, which weltsuche owns.

node's playwright driver makes each firefox profile (85 to 113 mb after an
hour) and an artifacts folder in os.tmpdir(), and removes them only in its own
cleanup. when weltsuche is killed, the job of proc.py takes node down with it
and that cleanup never runs: 36 of 78 server processes that started the
browser left their profile in the system's temp folder (logs 2026-11-30 to
2026-12-10, reproduced 2026-12-10).

so the driver, and only the driver, gets TEMP, TMP and TMPDIR pointing at
<data dir>/browser-tmp/<pid>-<start>/ (claim). os.environ stays as it is:
tempfile caches its folder, and aria2 and tor would follow. the owner holds
the lock file .alive in its folder for its whole life; the system lets go of
it on any death. a clean browser close removes the folder (release); a start
sweeps the folders of processes that ended without one (sweep).

a folder is removed by renaming it to .trash-<pid>-<name> first: on windows
the rename fails while any process still has a file open inside (measured
2026-12-10), so a firefox that outlived its owner keeps its profile until the
next start, and of two sweepers only one wins. a sweep leaves a folder that
changed within the last state.STALE_TMP_S: its owner may not hold its lock yet.

the profiles from before browser-tmp sit in the system's temp folder beside
those of any other program that runs camoufox, and nothing in them tells the
two apart. a sweep takes only those whose birth weltsuche's own log accounts
for: a launch it logged at that time, before browser-tmp took the driver's
profiles, and no more profiles born then than it launched (legacy_profiles).
"""

import datetime
import functools
import inspect
import logging
import os
import re
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path

from . import state

if sys.platform == "win32":
    import msvcrt
else:
    import fcntl

log = logging.getLogger("weltsuche.tempdirs")

ROOT = "browser-tmp"
ALIVE = ".alive"
TRASH = ".trash-"
# the time weltsuche loaded: with the pid, a folder name no other process gets
_STARTED_MS = int(time.time() * 1000)

# the profiles in the system's temp folder from before browser-tmp
# (playwright's coreBundle.js, mkdtemp of these prefixes), swept once a day
LEGACY_PROFILE = "playwright_firefoxdev_profile-"
LEGACY_ARTIFACTS = "playwright-artifacts-"
LEGACY_TRASH = ".weltsuche-trash-"
LEGACY_STAMP = "legacy-swept"
LEGACY_EVERY_S = 86400
# a profile written to within this long may belong to a browser that is idle, not gone
LEGACY_IDLE_S = 86400
# the driver makes a launch's artifacts folder and its profile about 1 ms apart (measured 2026-12-10)
PAIR_S = 2.0
# browser.py logs each launch it saw through, in the data dir's log (app.py's format, local time, whole
# seconds), and from that time back over its length the driver made the launch's profiles
# older first: a rotation between the two reads loses lines, never repeats them (2026-12-12)
LAUNCH_LOGS = ("weltsuche.log.1", "weltsuche.log")
LAUNCH_MARK = b" I weltsuche.browser: browser: camoufox "
_LAUNCH = re.compile(rb"(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d) (\d+) I weltsuche\.browser: browser: camoufox \S+ "
                     rb"started in (\d+(?:\.\d+)?)s\s*")
STOP_MARK = b" I weltsuche.server: weltsuche stopped"
_STOPPED = re.compile(rb"(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d) (\d+) I weltsuche\.server: weltsuche stopped\s*")
# the stamp is cut to the second and the length rounded to 0.1 s; profiles came 1.6 s or more after the
# start and 0.99 s or more before the stamp's next second (5 launches, 2 with the gpu probe, and 6 in a
# live log, measured 2026-12-12)
LAUNCH_SLACK_S = 1.0
# shortcut: only the last 64 mb of each log are read, and launches logged before them leave their profiles
# unproven; enough while the log rotates at 5 mb (since 2026-12-10), more if a log older than that matters
LAUNCH_LOG_BYTES = 64 * 2**20

# this process's folder and the lock it holds there
_own = {"dir": None, "lock": None}


class Lock:
    """a lock between processes on one file, taken without waiting and held
    until release() or the end of the process: the system lets go of a dead
    process's locks, so a download killed midway leaves none behind."""

    def __init__(self, path):
        self.path, self._fd = Path(path), None

    def take(self):
        """True when this process holds the lock now, False while another one does."""
        if self._fd is not None:
            return True
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o644)
        try:
            if sys.platform == "win32":
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(fd)
            return False
        self._fd = fd
        return True

    def release(self):
        fd, self._fd = self._fd, None
        if fd is None:
            return
        try:
            if sys.platform == "win32":
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def _own_name():
    return f"{os.getpid()}-{_STARTED_MS}"


def _hook_driver():
    """wrap playwright 1.62's get_driver_env, which _transport imports by
    name and PipeTransport.connect calls through that name for every driver
    it starts: the async one of camoufox and the sync one of camoufox's gpu
    probe (host_rendering.py, sync_playwright). a playwright where that is
    not so keeps its own, with a warning: a release can change it."""
    try:
        from playwright._impl import _driver, _transport  # lazy: start-up time
    except ImportError as e:
        log.warning("tempdirs: playwright's driver is not found (%s); its profiles stay in the system's temp folder", e)
        return False
    original, names = getattr(_driver, "get_driver_env", None), _transport.__dict__
    if original is not None and getattr(names.get("get_driver_env"), "__wrapped__", None) is original:
        return True  # an earlier start of this process wrapped it
    try:
        params = tuple(inspect.signature(original).parameters) if original is not None else None
    except (TypeError, ValueError):
        params = None
    connect = getattr(getattr(_transport, "PipeTransport", None), "connect", None)
    if (original is None or names.get("get_driver_env") is not original or params != ()
            or "get_driver_env" not in getattr(getattr(connect, "__code__", None), "co_names", ())):
        log.warning("tempdirs: playwright's driver env is not the one weltsuche wraps (_transport.get_driver_env(), "
                    "called by PipeTransport.connect, as in playwright 1.62); its profiles stay in the system's temp "
                    "folder")
        return False

    @functools.wraps(original)
    def driver_env():
        env = original()
        folder = _own["dir"]
        if folder is not None:
            env.update(TEMP=str(folder), TMP=str(folder), TMPDIR=str(folder))
        return env

    names["get_driver_env"] = driver_env
    return True


def claim(data_dir):
    """this process's folder under data_dir/browser-tmp, made and locked, and
    the driver pointed at it; None when it cannot be (the driver then keeps
    the system's temp folder, as before)."""
    if not _hook_driver():
        return None
    folder = Path(data_dir) / ROOT / _own_name()
    # a folder another process removed was handed to the driver again, and its mkdtemp failed (2026-12-11)
    if _own["dir"] == folder and folder.is_dir():
        _clear(folder)  # a driver that died left its profile here for the rest of the process (2026-12-11)
        return folder
    release()  # another data dir earlier in this process (tests), or a folder that is gone
    lock = Lock(folder / ALIVE)
    try:
        taken = lock.take()
    except OSError as e:
        log.warning("tempdirs: could not make %s (%s); the browser's profile goes to the system's temp folder", folder, e)
        return None
    if not taken:
        # a sweep's probe can hold the new lock for a moment; a folder claimed without it was swept away (2026-12-11)
        log.warning("tempdirs: another process holds the lock in %s; the browser's profile goes to the system's temp "
                    "folder", folder)
        return None
    _own.update(dir=folder, lock=lock)
    return folder


def _clear(folder):
    """what an earlier driver of this process left in its folder: one that
    died (node under proc.py's memory cap) never ran its own cleanup. claim
    runs it with no browser of this process running or starting."""
    freed, size = 0, 0
    try:
        entries = list(os.scandir(folder))
    except OSError as e:  # housekeeping: the browser starts all the same; a start after this process ends sweeps it
        log.warning("tempdirs: could not list %s (%s); what an earlier driver left stays", folder, e)
        return
    for entry in entries:
        if not entry.name.startswith(("playwright", TRASH)):
            continue
        path = Path(entry.path)
        if entry.name.startswith(TRASH):
            got = _delete(path, folder)
        else:
            got = _discard(path, folder, f"{TRASH}{entry.name}", logging.INFO)
        if got is not None:
            freed, size = freed + 1, size + got
    if freed:
        log.info("tempdirs: removed %d browser temp folders an earlier driver of this process left, %.1f mb", freed,
                 size / 1e6)


def release():
    """remove this process's folder after a clean browser close, with what
    the driver left there after close()'s 15 s cap. one still in use stays,
    for the next start's sweep."""
    folder, lock = _own["dir"], _own["lock"]
    _own.update(dir=None, lock=None)
    if folder is None:
        return
    try:
        lock.release()
        _discard(folder, folder.parent, f"{TRASH}{folder.name}", logging.WARNING)
    except OSError as e:
        log.warning("tempdirs: could not remove %s (%s); the next start retries", folder, e)


def _child(path, root):
    """whether `path` is a real folder right inside `root`: no link or junction, nothing it leads to."""
    return path.is_dir() and state.own_child(root, path)


def _size(folder):
    """bytes under `folder`, links counted as themselves; for the log line only."""
    total, stack = 0, [folder]
    while stack:
        try:
            with os.scandir(stack.pop()) as entries:
                for e in entries:
                    if e.is_dir(follow_symlinks=False) and not e.is_junction():
                        stack.append(e.path)
                    else:
                        total += e.stat(follow_symlinks=False).st_size
        except OSError:
            pass  # a folder that went away mid-count; the size is for the log only
    return total


def _delete(path, root):
    """delete `path`, a folder right inside `root`; its size, or None when
    something stays. rmtree removes a link or junction inside without
    entering it (python 3.13)."""
    if not _child(path, root):
        return None
    size, faults = _size(path), []
    shutil.rmtree(path, onexc=lambda fn, p, e: faults.append(e))
    # two sweepers on one folder both collect faults while it goes; only what stays counts (2026-12-11)
    if path.exists():
        log.warning("tempdirs: %d files under %s could not be removed (%s); the next start retries", len(faults),
                    path, faults[0] if faults else "still there")
        return None
    return size


def _discard(path, root, trash, busy_level):
    """rename `path` to `trash` beside it, which fails on windows while a
    process has a file open inside, then delete it; its size or None."""
    if not _child(path, root):
        return None
    try:
        os.rename(path, root / trash)
    except FileNotFoundError:
        return None  # another sweeper renamed it first and deletes it; no warning for that (2026-12-11)
    except OSError as e:
        log.log(busy_level, "tempdirs: %s is in use (%s); kept", path, e)
        return None
    return _delete(root / trash, root)


def _held(alive):
    """whether a live process holds the lock file `alive`."""
    if not alive.is_file():
        return False
    probe = Lock(alive)
    try:
        if not probe.take():
            return True
    except OSError:
        return True  # cannot tell: keep it
    probe.release()
    return False


def _sweep_own(root):
    """remove the folders of processes that are gone, and trash a sweep left."""
    if not root.is_dir():
        return
    freed, size = 0, 0
    for entry in list(os.scandir(root)):
        path = Path(entry.path)
        if entry.name == _own_name() or not entry.is_dir(follow_symlinks=False) or entry.is_junction():
            continue
        if entry.name.startswith(TRASH):
            got = _delete(path, root)
        else:
            try:
                # a folder made moments ago may not hold its lock yet: the probe found it free (2026-12-11)
                if not state.stale(path) or _held(path / ALIVE):
                    continue
            except FileNotFoundError:
                continue  # another sweeper took it
            got = _discard(path, root, f"{TRASH}{os.getpid()}-{entry.name}", logging.WARNING)
        if got is not None:
            freed, size = freed + 1, size + got
    if freed:
        log.info("tempdirs: removed %d browser temp folders of ended processes, %.1f mb", freed, size / 1e6)


def _camoufox_profile(path, install):
    """whether the profile at `path` was last run by a firefox under camoufox's install folder `install`."""
    try:
        with open(path / "compatibility.ini", encoding="utf-8", errors="replace") as fh:
            text = fh.read(65536)
    except OSError:
        return False
    for line in text.splitlines():
        key, _, value = line.partition("=")
        if key.strip() in ("LastPlatformDir", "LastAppDir") and value.strip():
            if Path(value.strip()).is_relative_to(install):
                return True
    return False


def _last_write(path):
    """the newest mtime of a folder and what sits right in it."""
    newest = path.stat().st_mtime
    with os.scandir(path) as entries:
        for e in entries:
            newest = max(newest, e.stat(follow_symlinks=False).st_mtime)
    return newest


def _local_epoch(stamp):
    """the wall-clock time of a log stamp in local time; None in an hour a clock change repeats or skips."""
    try:
        at = datetime.datetime.strptime(stamp, "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None  # a garbled line names no launch and must not end the sweep (2026-12-12)
    first, second = at.replace(fold=0).timestamp(), at.replace(fold=1).timestamp()
    return first if first == second else None  # either reading could pin a stranger's profile on a launch (2026-12-12)


def launch_windows(data_dir, max_bytes=LAUNCH_LOG_BYTES):
    """(from, to) on the wall clock around each camoufox launch the log in
    `data_dir` names, the last `max_bytes` of each log file read: the driver
    made that launch's profiles then. a launch that failed or was killed
    before it finished logged none, and one its process followed with
    another launch or a clean stop had its profile removed by playwright."""
    events = {}  # a line seen in both files counts once: two would prove a stranger's profile (2026-12-12)
    for name in LAUNCH_LOGS:
        try:
            with open(Path(data_dir) / name, "rb") as fh:
                size = os.fstat(fh.fileno()).st_size
                if size > max_bytes:
                    fh.seek(size - max_bytes)
                    fh.readline()  # the line the cut fell in
                for line in fh:
                    if LAUNCH_MARK in line and (m := _LAUNCH.fullmatch(line)):
                        events[m.groups()] = None
                    elif STOP_MARK in line and (m := _STOPPED.fullmatch(line)):
                        events[(*m.groups(), None)] = None
        except FileNotFoundError:
            continue
        except OSError as e:  # its launches are not seen, so their profiles stay
            log.warning("tempdirs: could not read %s (%s); the profiles of the launches it names stay", name, e)
    last = {}
    for stamp, pid, seconds in events:  # in the log's order
        # only a process's last launch, ended by no clean stop, can have left its profile: the window of every
        # other could prove only a stranger's (2026-12-12)
        last[pid] = (stamp, seconds)
    windows = []
    for stamp, seconds in last.values():
        if seconds is None:
            continue
        at = _local_epoch(stamp.decode())
        if at is not None:
            windows.append((at - float(seconds) - LAUNCH_SLACK_S, at + 1 + LAUNCH_SLACK_S))
    return sorted(windows)


def proven_births(births, windows):
    """the births (epoch seconds) of profiles weltsuche made: those in a
    stretch of overlapping launch `windows` where no more profiles were born
    than it launched. one more profile there came from no launch the log
    names, and nothing tells which, so all of that stretch stay."""
    stretches = []  # [from, to, launches]
    for start, end in sorted(windows):
        if stretches and start <= stretches[-1][1]:
            stretches[-1][1] = max(stretches[-1][1], end)
            stretches[-1][2] += 1
        else:
            stretches.append([start, end, 1])
    proven = set()
    for start, end, launches in stretches:
        inside = [b for b in births if start <= b <= end]
        if len(inside) <= launches:
            proven.update(inside)
    return proven


def _scan_legacy(temp):
    """the sweep's trash, the firefox profiles and the artifacts folders right in `temp`; no link or junction."""
    trash, profiles, artifacts = [], [], []
    for entry in list(os.scandir(temp)):
        if not entry.is_dir(follow_symlinks=False) or entry.is_junction():
            continue
        for prefix, found in ((LEGACY_TRASH, trash), (LEGACY_PROFILE, profiles), (LEGACY_ARTIFACTS, artifacts)):
            if entry.name.startswith(prefix):
                found.append(Path(entry.path))
    return trash, profiles, artifacts


def _legacy_until(data_dir, now):
    """when the driver's profiles stopped going to the system's temp folder:
    the birth of data_dir/browser-tmp, which only claim and the sweep make,
    the first before the launch it is for; `now` while it does not exist."""
    try:
        return (Path(data_dir) / ROOT).stat().st_birthtime
    except FileNotFoundError:
        return now


def _decide(profiles, data_dir, install, now):
    """(proven, unproven) among `profiles`: camoufox's, idle a day, and
    whether weltsuche's log proves each its own (proven_births), from the
    launches that ended before browser-tmp was made (_legacy_until)."""
    births, old = {}, []
    for path in profiles:
        try:
            births[path] = path.stat().st_birthtime
        except OSError:
            continue  # gone meanwhile
        if install is None:
            from camoufox.pkgman import INSTALL_DIR  # lazy: start-up time, and only when there are profiles
            install = INSTALL_DIR
        try:
            if _camoufox_profile(path, Path(install)) and _last_write(path) <= now - LEGACY_IDLE_S:
                old.append(path)
        except OSError:
            continue  # unreadable: not provably a dead camoufox profile
    if not old:
        return [], []
    # any camoufox user's dead profile went too, as nothing on disk tells weltsuche's apart (2026-12-12)
    until = _legacy_until(data_dir, now)
    # a launch that claimed browser-tmp made no profile here, so its window could prove only a stranger's (2026-12-12)
    proven = proven_births(births.values(), [w for w in launch_windows(data_dir) if w[1] <= until])
    return [p for p in old if births[p] in proven], [p for p in old if births[p] not in proven]


def legacy_profiles(temp, data_dir, install=None):
    """(proven, unproven): the camoufox profiles in the system's temp folder
    `temp` idle a day, split by whether the log in `data_dir` proves each
    weltsuche's. reads only, so it can be run against a real temp folder; the
    daily sweep removes the proven ones that are not in use."""
    return _decide(_scan_legacy(Path(temp))[1], data_dir, install, time.time())


def _sweep_legacy(stamp, temp, data_dir, install=None):
    """once a day: camoufox profiles in the system's temp folder `temp` from
    before browser-tmp that weltsuche's log in `data_dir` proves its own,
    idle a day and not in use, and the empty artifacts folder made with
    each. profiles of stock playwright firefox, chromium or anything else
    stay, and so do camoufox profiles the log does not prove: another
    program's look the same on disk (no user.js, and prefs.js holds none of
    browser.PREFS, which camoufox hands over in CAMOU_PREFS; seen in two
    killed runs' profiles 2026-12-11). one info line counts those."""
    try:
        if time.time() - stamp.stat().st_mtime < LEGACY_EVERY_S:
            return
    except FileNotFoundError:
        pass
    trash, profiles, artifacts = _scan_legacy(temp)
    freed, size = 0, 0
    for path in trash:
        got = _delete(path, temp)
        if got is not None:
            freed, size = freed + 1, size + got
    proven, unproven = _decide(profiles, data_dir, install, time.time())
    born = []
    for path in proven:
        try:
            birth = path.stat().st_birthtime
        except OSError:
            continue  # gone meanwhile
        got = _discard(path, temp, f"{LEGACY_TRASH}{os.getpid()}-{path.name}", logging.INFO)
        if got is not None:
            born.append(birth)
            freed, size = freed + 1, size + got
    for path in artifacts:
        try:
            if any(abs(path.stat().st_birthtime - t) <= PAIR_S for t in born):
                os.rmdir(path)  # an empty folder only
                freed += 1
        except OSError:
            continue  # not empty, or gone
    # stamped after the scan: a short run that ended mid-sweep put off the next one for a day (2026-12-12)
    stamp.parent.mkdir(parents=True, exist_ok=True)
    stamp.touch()
    if freed:
        log.info("tempdirs: removed %d camoufox temp folders of earlier versions from %s, %.1f mb", freed, temp,
                 size / 1e6)
    if unproven:
        log.info("tempdirs: kept %d camoufox temp profiles in %s, %.1f mb: weltsuche's log does not prove them its "
                 "own, and another program's look the same", len(unproven), temp, sum(map(_size, unproven)) / 1e6)


def sweep(data_dir, temp):
    """the folders of ended processes in data_dir/browser-tmp; on windows,
    once a day, the camoufox profiles from before browser-tmp in the system's
    temp folder `temp` that its log proves its own too (shortcut: windows only, where the rename proves a
    profile unused; elsewhere a probe of firefox's .parentlock would be needed)."""
    root = Path(data_dir) / ROOT
    try:
        _sweep_own(root)
        if sys.platform == "win32":
            _sweep_legacy(root / LEGACY_STAMP, Path(temp), Path(data_dir))
    except Exception:  # housekeeping off the server's path: a fault must never reach a tool call; the next start retries
        log.warning("tempdirs: the sweep failed", exc_info=True)


def start_sweep(data_dir):
    """sweep in a thread of its own: it never holds up the server's start."""
    try:
        threading.Thread(target=sweep, args=(data_dir, tempfile.gettempdir()), name="weltsuche-tmp-sweep",
                         daemon=True).start()
    except (OSError, RuntimeError) as e:  # no temp folder or no thread: the next start retries
        log.warning("tempdirs: the sweep did not start (%s)", e)
