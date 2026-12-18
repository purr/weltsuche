"""on-disk state: per-bucket breakers, spacing and pacing in state.db, and
the result cache.

everything here is shared between processes on purpose. claude code starts one
weltsuche per session (five ran at once on 2026-09-29), and two sessions
hammering the same engine would look like exactly the bot traffic the spacing
exists to avoid.

breakers, spacing and pacing live in one sqlite file (state.db, in wal
mode): each read-modify-write is one transaction, and sqlite keeps the
processes' transactions apart. they were one json file under a lock file
until 2026-11-28 (state.json, STATE_VERSION 1): with three processes writing
at once, 31 of 600 request slots waited over half a second, up to 5 s
(msvcrt's LK_LOCK sleeps a whole second between tries), and reading a file
just replaced took 16 to 35 ms on windows; sqlite did the same work in
0.1 ms, 0.3 ms at the 95th percentile (measured 2026-11-28, see
docs/knowledge.md). readers never wait for a writer in wal mode, so a
breaker reads open while another process writes.

the cache stays one json file per entry: a put replaces an entry whole and
needs no transaction. cookie files are read and written under a lock file
held across processes (file_lock); every json write is atomic (temp file,
then os.replace). on windows os.replace fails with PermissionError while
another process has the target open for a moment; writes and reads retry
that for a short while.

the public methods of Breakers and Cache are coroutines that do their file
work in a worker thread: a lock another process holds or a slow disk then
waits there, not on the event loop that serves every tool call of the
session.
"""

import asyncio
import hashlib
import json
import logging
import math
import os
import shutil
import sqlite3
import stat
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import NamedTuple

from .models import BreakerStatus

if os.name == "nt":
    import msvcrt
else:
    import fcntl

log = logging.getLogger("weltsuche.state")

# 1 was state.json; a state.db of another version is discarded on open. 3 added
# buckets.learned
STATE_VERSION = 3
CACHE_VERSION = 1

# page fetches space requests per host, which adds a bucket per site ever
# read; a bucket idle this long with a closed breaker is dropped on a write
BUCKET_IDLE_S = 86400

# how far a slot given back (Breakers.release) may lie from the one stored:
# its time is read back from reserve's wait. two slots of a bucket are a gap
# (seconds) apart, so this cannot match a later claim
SLOT_MATCH_S = 0.25

# how long a transient windows sharing violation is retried, in total
SHARING_RETRY_S = 2.0

# how long a lock another process holds is waited for: file_lock's lock
# file, and state.db's writer lock (sqlite's busy timeout)
LOCK_WAIT_S = 10.0
# file_lock's longest pause between two tries
LOCK_POLL_MAX_S = 0.02

# the share of the cache's cap a process stores between two counts of the
# folder (Cache._trim): a count lists every entry, too slow for every store
TRIM_SHARE = 0.1

# a temp file or folder of a write that a kill cut short is removed this long
# after its last change; a write still running changes it far more often
STALE_TMP_S = 3600

# the beginnings of a breaker's reason that pace its bucket's turns
# (engines.run writes them): a rate limit (a 429, duckduckgo's anomaly page,
# yahoo's 999) and a block (a captcha, a challenge, a 403 under every
# profile). a server error or a network fault is no reason to go slower
RATE_LIMITED = "rate limited: "
BLOCKED = "blocked: "

# what turns(name) adds to a breaker's name
TURNS = " searches"

_BUCKETS = """create table if not exists buckets(
    name text primary key,
    open_until real not null default 0,
    reason text not null default '',
    last_request real not null default 0,
    floor real not null default 0,
    ceiling real not null default 0,
    doublings integer not null default 0,
    streak integer not null default 0,
    strikes integer not null default 0,
    learned integer not null default 0,
    strike text not null default '')"""


class StateUnavailable(Exception):
    """a state file exists but cannot be read right now."""


def turns(name):
    """the bucket of the turns of `name`'s searches (engines._spaced takes
    one per search), apart from its request slots. its pace doubles when the
    breaker `name` opens for a rate limit or a block (RATE_LIMITED,
    BLOCKED)."""
    return f"{name}{TURNS}"


class Pacing(NamedTuple):
    """how the turns of a bucket go (engines._spaced passes it to reserve as
    the gap): `floor` seconds apart while no strike came, twice as far for
    each strike, at most `ceiling` (never under `floor`); every
    `ease_after` turns since the last strike halve the gap again, down to the
    learned gap (buckets.learned: twice the gap a strike came at after turns
    had gone out at it), and every `settle_after` turns since the last strike
    at that gap halve it and the learned gap once more."""
    floor: float
    ceiling: float
    ease_after: int
    settle_after: int


class Pace(NamedTuple):
    """a paced bucket as status shows it: the gap its turns keep now, the
    floor it came up from, the strikes since it stood at its floor, the
    turns claimed since its last strike, the last strike's reason, and the
    learned gap easing stops at."""
    gap_s: float
    floor_s: float
    strikes: int
    streak: int
    reason: str
    learned_s: float


def _top(floor, ceiling):
    """the doublings that take `floor` to `ceiling`: more would not show."""
    return max(0, math.ceil(math.log2(ceiling / floor))) if 0 < floor < ceiling else 0


def _paced(floor, ceiling, doublings):
    return max(floor, min(ceiling, floor * 2 ** doublings))


def _pace_of(floor, ceiling, doublings, strikes, streak, strike, learned):
    """the Pace of a bucket's row."""
    return Pace(_paced(floor, ceiling, doublings), floor, strikes, streak, strike, _paced(floor, ceiling, learned))


def _retry_sharing(action, path):
    """run `action`, retrying PermissionError (another process has the file
    open on windows) for up to SHARING_RETRY_S. the waits are milliseconds
    long, short enough to take on the event loop."""
    deadline = time.monotonic() + SHARING_RETRY_S
    delay = 0.005
    while True:
        try:
            return action()
        except PermissionError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(delay)
            delay = min(delay * 2, 0.1)
            log.debug("state: %s busy, retrying", Path(path).name)


class LockTimeout(TimeoutError):
    """Another process kept the file locked past the wait limit."""


def _lock_file(fh):
    """lock `fh`, waiting up to LOCK_WAIT_S. msvcrt's
    LK_LOCK sleeps a whole second between its ten tries: three processes
    writing state.json at once waited a second or more for 31 of 600
    slots, up to 5 s; polled every few milliseconds, the longest wait was
    1.1 s (measured 2026-11-28). raises OSError as LK_LOCK did."""
    deadline = time.monotonic() + LOCK_WAIT_S
    delay = 0.001
    while True:
        try:
            if os.name == "nt":
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return
        except (BlockingIOError, PermissionError):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise LockTimeout("file lock timed out")
            time.sleep(min(delay, remaining))
            delay = min(delay * 2, LOCK_POLL_MAX_S)


@contextmanager
def file_lock(path):
    """an exclusive lock between weltsuche processes, held on `path`.lock."""
    lock_path = Path(f"{path}.lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with open(lock_path, "a+b") as fh:
        fh.seek(0)
        _lock_file(fh)
        try:
            yield
        finally:
            if os.name == "nt":
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(fh, fcntl.LOCK_UN)


def own_child(root, path):
    """whether `path` is a file or folder right inside `root`: no link or
    junction, nothing that resolves to a place outside it. a sweep removes
    nothing else."""
    path = Path(path)
    return not (path.is_symlink() or path.is_junction()) and path.resolve().parent == Path(root).resolve()


def stale(path):
    """whether `path` (itself, never a link's target) changed last more than
    STALE_TMP_S ago."""
    return time.time() - Path(path).lstat().st_mtime > STALE_TMP_S


def write_bytes_atomic(path, data, suffix=".json"):
    """`data` into `path` through a temp file in the same directory (named
    .tmp-*`suffix`), then os.replace. a half-written file after a kill is
    worse than none."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".tmp-", suffix=suffix)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        _retry_sharing(lambda: os.replace(tmp, path), path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass  # the temp file is already gone or never made it; nothing to clean
        raise


def write_json_atomic(path, obj):
    """`obj` as compact json, written as write_bytes_atomic writes."""
    write_bytes_atomic(path, json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def read_json(path, version):
    """a versioned json file. None when it is missing, broken or of another
    version (logged); StateUnavailable when it exists but cannot be read."""
    path = Path(path)
    if not path.exists():
        return None

    def load():
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)

    try:
        obj = _retry_sharing(load, path)
    except ValueError as e:
        log.warning("state: %s is not valid json (%s), discarding", path.name, e)
        return None
    except OSError as e:
        raise StateUnavailable(f"{path.name}: {type(e).__name__}: {e}") from e
    if not isinstance(obj, dict) or obj.get("version") != version:
        log.warning("state: %s has version %r, want %r, discarding", path.name, obj.get("version") if isinstance(obj, dict) else None, version)
        return None
    return obj


def _version_1_store(data):
    """whether `data` is the json store of STATE_VERSION 1: what it wrote
    (models.StateFile), with nothing else in it."""
    try:
        found = json.loads(data)
    except ValueError:
        return False
    return isinstance(found, dict) and found.get("version") == 1 and found.keys() <= {"version", "engines"}


@contextmanager
def _transaction(db):
    """one write transaction: begin immediate takes sqlite's writer lock at
    once, so two processes never both read a slot and then claim it."""
    db.execute("begin immediate")
    try:
        yield
    except BaseException:
        db.execute("rollback")
        raise
    db.execute("commit")


class Breakers:
    """per-bucket circuit breaker, request spacing and pacing, persisted in
    state.db and shared by every weltsuche process."""

    def __init__(self, path):
        # the store is state.db since STATE_VERSION 2; state.json beside it is
        # the json store of version 1 (_drop_legacy), some callers still pass that name
        self.path = Path(path).with_suffix(".db")
        self._legacy = self.path.with_suffix(".json")
        self._lock = threading.Lock()
        self._db = None

    def _connect(self):
        """the connection, opened on first use (under self._lock). a file of
        another STATE_VERSION is emptied, not read."""
        if self._db is None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            db = sqlite3.connect(self.path, timeout=LOCK_WAIT_S, isolation_level=None, check_same_thread=False)
            try:
                db.execute("pragma journal_mode=wal")
                # wal with normal sync loses at most the last writes on a power
                # cut, never the file; breakers and slots are soon written anew
                db.execute("pragma synchronous=normal")
                with _transaction(db):
                    found = db.execute("pragma user_version").fetchone()[0]
                    if found != STATE_VERSION:
                        if found:
                            log.warning("state: %s has version %s, want %s, discarding", self.path.name, found,
                                        STATE_VERSION)
                        db.execute("drop table if exists buckets")
                        db.execute(f"pragma user_version = {STATE_VERSION}")
                    db.execute(_BUCKETS)
            except BaseException:
                db.close()
                raise
            self._db = db
            self._drop_legacy()
        return self._db

    def _drop_legacy(self):
        """remove the json store of STATE_VERSION 1 and its lock file, once
        state.db is open: nothing reads them, the sqlite store starts empty.
        a state.json of another program stays."""
        # version 2 only renamed the suffix, so state.json stayed on disk for good (2026-12-10)
        lock = Path(f"{self._legacy}.lock")
        folder = self.path.parent
        try:
            # --data may name a folder with another program's state.json (a playwright login), so only version 1 goes (2026-12-11)
            if own_child(folder, self._legacy) and self._legacy.is_file():
                if not _version_1_store(self._legacy.read_bytes()):
                    return
                paths = (lock, self._legacy)
            elif own_child(folder, lock) and lock.is_file() and lock.stat().st_size == 0:
                paths = (lock,)  # file_lock never writes to its file
            else:
                return
        except OSError as e:
            log.info("state: could not look at the old %s (%s); a later start tries again", self._legacy.name, e)
            return
        for path in paths:
            try:
                path.unlink(missing_ok=True)
            except OSError as e:
                # the lock first: on windows one an old weltsuche holds open keeps both until a later start.
                # posix unlinks an open file, so a version 1 process still running there loses its breakers
                log.info("state: could not remove the old %s (%s); a later start tries again", path.name, e)
                return

    def _set_aside(self, e):
        """move a state.db that is no database (or a damaged one) to
        state.db.broken, so the next use starts a fresh one: kept, it would
        leave every engine unspaced and unrested for good."""
        if self._db is not None:
            self._db.close()
            self._db = None
        log.warning("state: %s cannot be read (%s); moved to %s.broken, starting fresh", self.path.name, e,
                    self.path.name)
        for suffix in ("", "-wal", "-shm"):
            try:
                os.replace(f"{self.path}{suffix}", f"{self.path}.broken{suffix}")
            except FileNotFoundError:
                pass  # no such side file
            except OSError as again:
                log.warning("state: could not move %s%s aside (%s)", self.path.name, suffix, again)

    def _use(self, action, what, fallback):
        """`action(db)` under this process's lock; `fallback` when the store
        cannot be used (logged): spacing and breakers are protections, and a
        read or write that failed must not stop a search."""
        with self._lock:
            try:
                return action(self._connect())
            except (sqlite3.DatabaseError, OSError) as e:
                if getattr(e, "sqlite_errorname", "") in ("SQLITE_NOTADB", "SQLITE_CORRUPT"):
                    self._set_aside(e)
                elif isinstance(e, sqlite3.OperationalError) and self._db is not None:
                    # a process of another STATE_VERSION may have rebuilt the file under this connection (no such
                    # column): the next use connects again and checks the version anew
                    self._db.close()
                    self._db = None
                log.warning("state: %s: could not use it for %s (%s: %s); going ahead without it", self.path.name,
                            what, type(e).__name__, e)
            return fallback

    async def status(self, name):
        return await asyncio.to_thread(self._status, name)

    async def open(self, name, seconds, reason):
        await asyncio.to_thread(self._open, name, seconds, reason)

    async def reserve(self, name, gap, limit=None):
        return await asyncio.to_thread(self._reserve, name, gap, limit)

    async def release(self, name, slot, gap):
        await asyncio.to_thread(self._release, name, slot, gap)

    async def all(self):
        return await asyncio.to_thread(self._all)

    async def pace(self, name):
        return await asyncio.to_thread(self._pace, name)

    async def paces(self):
        return await asyncio.to_thread(self._paces)

    async def close(self):
        await asyncio.to_thread(self._close)

    def _close(self):
        with self._lock:
            if self._db is not None:
                self._db.close()
                self._db = None

    def _status(self, name):
        """(is_open, reason, seconds_left)."""
        row = self._use(lambda db: db.execute("select open_until, reason from buckets where name = ?",
                                              (name,)).fetchone(), f"reading {name}", None)
        left = row[0] - time.time() if row else 0
        return (True, row[1], int(left)) if left > 0 else (False, "", 0)

    def _open(self, name, seconds, reason):
        def change(db):
            with _transaction(db):
                # a shorter rest never cuts a longer one short: a 120 s network
                # error ended an hour's block, and Retry-After: 0 cleared it (review 2026-11-25)
                db.execute("insert into buckets(name, open_until, reason) values(?, ?, ?) on conflict(name) do update "
                           "set open_until = excluded.open_until, reason = excluded.reason "
                           "where excluded.open_until > buckets.open_until", (name, time.time() + seconds, reason))
                if reason.startswith((RATE_LIMITED, BLOCKED)):
                    self._strike(db, turns(name), reason)
        self._use(change, f"the breaker of {name}", None)
        log.warning("breaker: %s off for %ds (%s)", name, seconds, reason)

    @staticmethod
    def _strike(db, bucket, reason):
        """double the gap of `bucket`'s turns: its engine met a rate limit or
        a block. a bucket that takes no paced turns (a host fetch reads, a
        frontend instance) has no floor and is left as it is."""
        row = db.execute("select floor, ceiling, doublings, strikes, streak, learned from buckets "
                         "where name = ? and floor > 0", (bucket,)).fetchone()
        if row is None:
            return
        floor, ceiling, doublings, strikes, streak, learned = row
        doubled = min(doublings + 1, _top(floor, ceiling))
        # a strike after other turns went out since the last one: this gap is too short for the address, and
        # easing stops one doubling above it. google refused a vpn address 80 minutes long, then took 37 searches
        # in 8 minutes while ten in a row halved the gap from 16 s to 2 s each time, and struck again
        # (2026-12-01). a strike on the first turn after one says the address is refused, whatever the gap
        if streak > 1:
            learned = doubled
        db.execute("update buckets set doublings = ?, learned = ?, streak = 0, strikes = ?, strike = ? "
                   "where name = ?", (doubled, learned, strikes + 1, reason[:300], bucket))
        log.info("pace: %s now %.0fs apart after %d strikes (%s)", bucket, _paced(floor, ceiling, doubled),
                 strikes + 1, reason[:120])

    def _reserve(self, name, gap, limit=None):
        """claim the next request slot of `name`, at least `gap` seconds after
        the last one claimed by any process, and return how long to wait for
        it. claiming and waiting in one transaction is what keeps processes
        apart: reading the last time and writing the new one separately let
        several of them compute the same moment and fire together. None, and
        nothing claimed, when the slot lies more than `limit` seconds ahead
        (the turn's gap then reads from pace()).

        `gap` may be a Pacing (engines._spaced's turns): the gap is then its
        floor doubled once for each strike the bucket's breaker recorded, and
        each turn claimed counts toward the `ease_after` and `settle_after`
        turns that halve it again."""
        pacing = gap if isinstance(gap, Pacing) else None

        def change(db):
            now = time.time()
            with _transaction(db):
                row = db.execute("select last_request, doublings, streak, strikes, learned from buckets "
                                 "where name = ?", (name,)).fetchone()
                last, doublings, streak, strikes, learned = row or (0.0, 0, 0, 0, 0)
                step = gap if pacing is None else _paced(pacing.floor, pacing.ceiling, doublings)
                slot = max(now, last + step)
                if limit is not None and slot - now > limit:
                    return None
                if pacing is None:
                    db.execute("insert into buckets(name, last_request) values(?, ?) on conflict(name) do update "
                               "set last_request = excluded.last_request", (name, slot))
                else:
                    top = _top(pacing.floor, pacing.ceiling)
                    doublings, learned = min(doublings, top), min(learned, top)
                    streak += 1
                    if doublings > learned and streak % pacing.ease_after == 0:
                        doublings -= 1
                    elif 0 < doublings == learned and streak % pacing.settle_after == 0:
                        # a long run at the learned gap: the address may have changed (a new vpn exit)
                        doublings, learned = doublings - 1, learned - 1
                    if not doublings:
                        strikes = 0
                    db.execute("insert into buckets(name, last_request, floor, ceiling, doublings, streak, strikes, "
                               "learned) values(?, ?, ?, ?, ?, ?, ?, ?) on conflict(name) do update set "
                               "last_request = excluded.last_request, floor = excluded.floor, "
                               "ceiling = excluded.ceiling, doublings = excluded.doublings, streak = excluded.streak, "
                               "strikes = excluded.strikes, learned = excluded.learned, "
                               "strike = case when excluded.strikes = 0 then '' else buckets.strike end",
                               (name, slot, pacing.floor, pacing.ceiling, doublings, streak, strikes, learned))
                db.execute("delete from buckets where name != ? and open_until <= ? and last_request < ?",
                           (name, now, now - BUCKET_IDLE_S))
            return slot

        slot = self._use(change, f"a request slot of {name}", time.time())
        return None if slot is None else max(0.0, slot - time.time())

    def _release(self, name, slot, gap):
        """give back the slot of `name` claimed for time.time() `slot` (as
        reserve's wait put it, within SLOT_MATCH_S) when no later slot was
        claimed after it: the next claim may then take it. a run that waited
        for its turn past its search's end kept it, and every later search of
        the engine queued behind a request that never went out (2026-11-30).
        `gap` as reserve took it; the bucket goes back to one step before the
        slot, which is never later than the request before it."""
        pacing = gap if isinstance(gap, Pacing) else None

        def change(db):
            with _transaction(db):
                row = db.execute("select last_request, doublings from buckets where name = ?", (name,)).fetchone()
                if row is None or abs(row[0] - slot) > SLOT_MATCH_S:
                    return
                step = gap if pacing is None else _paced(pacing.floor, pacing.ceiling, row[1])
                # the turn never went out: it counts toward no ease and teaches no strike
                db.execute("update buckets set last_request = ?, streak = max(0, streak - 1) where name = ?",
                           (row[0] - step, name))

        self._use(change, f"giving back a request slot of {name}", None)

    def _all(self):
        """{bucket: BreakerStatus} for every bucket in the store."""
        rows = self._use(lambda db: db.execute("select name, open_until, reason, last_request from buckets").fetchall(),
                         "the breakers", [])
        now = time.time()
        return {
            name: BreakerStatus(
                open=until > now,
                reason=reason if until > now else "",
                seconds_left=int(until - now) if until > now else 0,
                last_request_ago_s=int(now - last) if last else None,
            )
            for name, until, reason, last in rows
        }

    def _pace(self, name):
        """the Pace of the turns bucket `name`; None when it takes no paced turns."""
        row = self._use(lambda db: db.execute("select floor, ceiling, doublings, strikes, streak, strike, learned "
                                              "from buckets where name = ? and floor > 0", (name,)).fetchone(),
                        f"the pace of {name}", None)
        return None if row is None else _pace_of(*row)

    def _paces(self):
        """{breaker: Pace} of the breakers whose turns go wider than their
        floor after strikes."""
        rows = self._use(lambda db: db.execute("select name, floor, ceiling, doublings, strikes, streak, strike, "
                                               "learned from buckets where floor > 0 and doublings > 0").fetchall(),
                         "the paces", [])
        return {name.removesuffix(TURNS): _pace_of(*row) for name, *row in rows}


def short_of_room(path, keep_mb, need_mb=0):
    """why the drive of `path` has no room for `need_mb` more while keeping
    `keep_mb` free (DISK_KEEP_FREE_MB), "" when it has; 0 keeps nothing."""
    if keep_mb <= 0:
        return ""
    place = Path(path)
    while not place.exists() and place.parent != place:
        place = place.parent  # a folder not made yet is on its nearest existing parent's drive
    free = shutil.disk_usage(place).free
    if free - (need_mb << 20) >= keep_mb << 20:
        return ""
    past = f" after the {need_mb:,} mb this needs" if need_mb else ""
    return f"only {free >> 20:,} mb are free on the drive of {place}, and DISK_KEEP_FREE_MB keeps {keep_mb:,} mb free{past}"


class Cache:
    """json blobs keyed by a string, one file each, ttl checked on read. a
    cache that cannot be read or written costs a repeat request, never an
    answer, so its failures are logged and passed over.

    at most `max_bytes` on disk (CACHE_MAX_MB), the oldest entries out
    first: counted at start and whenever this process has stored a
    TRIM_SHARE of it since, so several processes overshoot by their shares
    at most. None leaves the folder unbounded. nothing is stored while the
    drive has less than `keep_free_mb` free."""

    def __init__(self, directory, max_bytes=None, keep_free_mb=0):
        self.dir = Path(directory)
        self.max_bytes = max_bytes
        self.keep_free_mb = keep_free_mb
        self._short = ""  # the last reason nothing was stored, logged once until there is room again
        self._written = 0  # bytes this process stored since it last counted the folder
        self._written_lock = threading.Lock()  # puts run in worker threads

    async def get(self, key, ttl):
        return await asyncio.to_thread(self._get, key, ttl)

    async def put(self, key, value):
        return await self.start_put(key, value)

    def start_put(self, key, value):
        # A publisher can keep its lock until the worker finishes, even during loop shutdown.
        return asyncio.get_running_loop().run_in_executor(None, self._put, key, value)

    async def stats(self):
        return await asyncio.to_thread(self._stats)

    async def prune(self, ttl):
        return await asyncio.to_thread(self._prune, ttl)

    async def trim(self):
        return await asyncio.to_thread(self._trim)

    def _path(self, key):
        return self.dir / (hashlib.sha256(key.encode("utf-8")).hexdigest()[:32] + ".json")

    def _get(self, key, ttl):
        try:
            obj = read_json(self._path(key), CACHE_VERSION)
        except StateUnavailable as e:
            log.warning("cache: %s unreadable, treating as a miss (%s)", key[:80], e)
            return None
        if obj is None:
            return None
        stamp = obj.get("ts")
        now = time.time()
        # malformed, non-finite or future timestamps must not poison a whole search.
        if type(stamp) not in (int, float) or not 0 <= stamp <= now or now - stamp > ttl:
            return None
        return obj.get("value")

    def _put(self, key, value):
        path = self._path(key)
        try:
            # a full drive breaks more than weltsuche: a cache entry is worth a repeat request at most (2026-12-10)
            short = short_of_room(self.dir, self.keep_free_mb)
            if short != self._short:
                self._short = short
                if short:
                    log.warning("cache: nothing is stored while %s", short)
            if short:
                return False
            write_json_atomic(path, {"version": CACHE_VERSION, "ts": time.time(), "key": key, "value": value})
            size = path.stat().st_size
        except OSError as e:
            log.warning("cache: could not store %s (%s)", key[:80], e)
            return False
        if self.max_bytes is None:
            return True
        with self._written_lock:
            self._written += size
            due = self._written > self.max_bytes * TRIM_SHARE
            if due:
                self._written = 0
        if due:
            self._trim()
        return True

    def _entries(self, temps=None):
        # scandir already has the metadata on windows. stat on each path repeats the disk work.
        try:
            listing = os.scandir(self.dir)
        except FileNotFoundError:
            return
        with listing as entries:
            for entry in entries:
                if not entry.name.endswith(".json"):
                    continue
                if entry.name.startswith(".tmp-"):
                    if temps is not None:
                        temps.append(Path(entry.path))
                    continue
                try:
                    info = entry.stat(follow_symlinks=False)
                except FileNotFoundError:
                    continue  # another process pruned it after the listing
                if stat.S_ISREG(info.st_mode):
                    yield info.st_mtime_ns, info.st_size, entry.path

    def _files(self):
        return [Path(path) for _, _, path in self._entries()]

    def _stats(self):
        files, size = 0, 0
        for _, length, _ in self._entries():
            size += length
            files += 1
        return {"files": files, "bytes": size}

    def _prune(self, ttl):
        """delete entries older than ttl: for a cache whose entries all share
        one ttl. weltsuche's own holds entries of several (runtime.start)."""
        cutoff = time.time() - ttl
        n = 0
        for f in self._files():
            try:
                if f.stat().st_mtime < cutoff:
                    f.unlink()
                    n += 1
            except OSError:
                pass  # another process removed it first; that is the outcome we wanted
        return n

    def _trim(self):
        """delete the oldest entries (by when they were stored) until the
        folder holds max_bytes at most; how many went. one process at a time,
        under trim.lock, counted afresh under it: two processes that counted
        at once each deleted what only one had to (2026-10-30)."""
        if self.max_bytes is None:
            return 0
        removed = 0
        try:
            with file_lock(self.dir / "trim"):
                temps = []
                entries = list(self._entries(temps))
                self._drop_stale_tmp(temps)
                total = sum(size for _, size, _ in entries)
                if total <= self.max_bytes:
                    return 0
                entries.sort(key=lambda entry: entry[0])
                for modified, size, path in entries:
                    if total <= self.max_bytes:
                        break
                    try:
                        # a concurrent put may have replaced this old entry since the scan.
                        f = Path(path)
                        current = f.lstat()
                        if (not stat.S_ISREG(current.st_mode) or current.st_mtime_ns != modified
                                or current.st_size != size):
                            total += (current.st_size if stat.S_ISREG(current.st_mode) else 0) - size
                            continue
                        f.unlink()
                        removed += 1
                    except FileNotFoundError:
                        pass  # gone already, and its bytes with it
                    except OSError:
                        continue  # being read right now (windows); the next oldest goes instead
                    total -= size
        except OSError as e:
            log.warning("cache: could not trim %s (%s)", self.dir, e)
        if removed:
            log.info("cache: removed the %d oldest entries, past %.0f mb", removed, self.max_bytes / 1e6)
        return removed

    def _drop_stale_tmp(self, temps):
        """remove those of `temps` (write_bytes_atomic's .tmp-*.json) that
        are older than STALE_TMP_S: puts a kill cut short."""
        # _files leaves them out, so neither the cap nor anything else ever removed them (2026-12-10)
        for tmp in temps:
            try:
                if own_child(self.dir, tmp) and tmp.is_file() and stale(tmp):
                    tmp.unlink()
            except FileNotFoundError:
                continue  # another process's put replaced it, or its trim removed it
            except OSError as e:
                log.info("cache: could not remove the stale %s (%s); the next trim tries again", tmp.name, e)
