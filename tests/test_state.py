"""offline tests of state.py: breakers, spacing and pacing in state.db, the
cache on disk, and the lock between processes.
run: uv run --frozen pytest -q tests/test_state.py"""

import asyncio
import os
import sqlite3
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import pytest

from tests.helpers import run
from weltsuche import state

# -- the cache size cap ------------------------------------------------------------------

def _entries(cache, n, size):
    for i in range(n):
        path = cache._path(f"k{i}")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x" * size)
        os.utime(path, (1_000_000 + i, 1_000_000 + i))


def test_trim_keeps_the_newest_entries_within_the_cap(tmp_path):
    cache = state.Cache(tmp_path / "cache", max_bytes=1000)
    _entries(cache, 5, 400)
    assert asyncio.run(cache.trim()) == 3
    assert sorted(f.name for f in cache._files()) == sorted(cache._path(k).name for k in ("k3", "k4"))


def test_two_trims_at_once_delete_no_more_than_one(tmp_path):
    cache = state.Cache(tmp_path / "cache", max_bytes=1000)
    _entries(cache, 5, 400)
    other = state.Cache(tmp_path / "cache", max_bytes=1000)
    removed = []
    threads = [threading.Thread(target=lambda c=c: removed.append(c._trim())) for c in (cache, other)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(removed) == [0, 3]
    assert len(cache._files()) == 2


def test_a_store_past_a_tenth_of_the_cap_trims(tmp_path):
    cache = state.Cache(tmp_path / "cache", max_bytes=1000)
    _entries(cache, 3, 400)
    cache._put("new", "y" * 150)
    names = {f.name for f in cache._files()}
    assert cache._path("new").name in names and cache._path("k0").name not in names



def test_a_trim_removes_the_temp_files_of_killed_puts_after_an_hour(tmp_path):
    cache = state.Cache(tmp_path / "cache", max_bytes=1000)
    _entries(cache, 1, 10)
    old, fresh = cache.dir / ".tmp-k1l1ed.json", cache.dir / ".tmp-wr1t1ng.json"
    old.write_bytes(b"{")
    fresh.write_bytes(b"{")
    os.utime(old, (time.time() - 3700, time.time() - 3700))
    os.utime(fresh, (time.time() - 3500, time.time() - 3500))
    assert asyncio.run(cache.trim()) == 0
    assert sorted(f.name for f in cache.dir.iterdir()) == [".tmp-wr1t1ng.json", cache._path("k0").name, "trim.lock"]


def test_a_trim_lists_the_cache_folder_once(tmp_path, monkeypatch):
    cache = state.Cache(tmp_path / "cache", max_bytes=1000)
    _entries(cache, 1, 10)
    listed, scan = [], os.scandir

    def counted(path):
        if path == cache.dir:
            listed.append(path)
        return scan(path)

    monkeypatch.setattr(os, "scandir", counted)
    assert asyncio.run(cache.trim()) == 0
    assert listed == [cache.dir]

# -- the lock between processes ------------------------------------------------------------

def test_a_lock_let_go_is_taken_within_milliseconds(tmp_path):
    # msvcrt's LK_LOCK slept a whole second between tries: under three
    # processes 31 of 600 slots waited a second or more (2026-11-28)
    path = tmp_path / "cookies.json"
    held, waits = threading.Event(), []

    def hold():
        with state.file_lock(path):
            held.set()
            time.sleep(0.05)

    holder = threading.Thread(target=hold)
    holder.start()
    held.wait(5)
    started = time.monotonic()
    with state.file_lock(path):
        waits.append(time.monotonic() - started)
    holder.join()
    assert 0.03 < waits[0] < 0.5


def test_a_busy_file_lock_times_out_and_can_be_reacquired(tmp_path, monkeypatch):
    monkeypatch.setattr(state, "LOCK_WAIT_S", .03)
    path = tmp_path / "pages.db"
    held, release = threading.Event(), threading.Event()

    def hold():
        with state.file_lock(path):
            held.set()
            release.wait(2)

    holder = threading.Thread(target=hold)
    holder.start()
    try:
        assert held.wait(2)
        with pytest.raises(OSError), state.file_lock(path):
            pytest.fail("entered a busy lock")
    finally:
        release.set()
        holder.join()
    with state.file_lock(path):
        assert not holder.is_alive()


# -- breakers ----------------------------------------------------------------------------

@pytest.fixture
def breakers(tmp_path):
    b = state.Breakers(tmp_path / "state.json")
    yield b
    run(b.close())


@pytest.fixture
def clock(monkeypatch):
    """state.py's wall clock, set by the test: now[0] seconds."""
    now = [1_000_000.0]
    monkeypatch.setattr(state, "time", SimpleNamespace(time=lambda: now[0], monotonic=time.monotonic, sleep=time.sleep))
    return now


def test_the_store_is_state_db_beside_where_runtime_names_state_json(tmp_path, breakers):
    run(breakers.open("bing", 60, "blocked: captcha"))
    assert breakers.path == tmp_path / "state.db" and (tmp_path / "state.db").is_file()
    assert not (tmp_path / "state.json").exists()


def test_a_shorter_rest_never_cuts_a_longer_one_short(breakers):
    run(breakers.open("bing", 3600, "blocked: captcha"))
    run(breakers.open("bing", 120, "network error"))
    run(breakers.open("bing", 0, "http 429, retry after 0"))
    is_open, reason, left = run(breakers.status("bing"))
    assert (is_open, reason, left > 3500) == (True, "blocked: captcha", True)
    run(breakers.open("yahoo", 60, "http 429"))
    run(breakers.open("yahoo", 3600, "blocked: wall"))
    assert run(breakers.status("yahoo"))[:2] == (True, "blocked: wall")


def test_a_breaker_reads_open_while_another_process_writes(tmp_path, breakers):
    run(breakers.open("bing", 3600, "blocked: captcha"))
    # another process inside a write transaction, holding sqlite's writer lock
    other = sqlite3.connect(tmp_path / "state.db", isolation_level=None)
    other.execute("begin immediate")
    try:
        started = time.monotonic()
        is_open, reason, _ = run(breakers.status("bing"))
        took = time.monotonic() - started
        everything = run(breakers.all())
    finally:
        other.execute("rollback")
        other.close()
    assert (is_open, reason, took < 2) == (True, "blocked: captcha", True)
    assert everything["bing"].open is True


def test_state_of_another_version_is_discarded(tmp_path):
    old = sqlite3.connect(tmp_path / "state.db", isolation_level=None)
    old.execute("create table buckets(name text primary key, open_until real, reason text, last_request real)")
    old.execute("insert into buckets values('bing', 9e12, 'blocked: captcha', 0)")
    old.execute("pragma user_version = 1")
    old.close()
    b = state.Breakers(tmp_path / "state.json")
    try:
        assert run(b.status("bing")) == (False, "", 0)
        run(b.open("bing", 60, "blocked: wall"))
        assert run(b.status("bing"))[:2] == (True, "blocked: wall")
    finally:
        run(b.close())
    check = sqlite3.connect(tmp_path / "state.db")
    assert check.execute("pragma user_version").fetchone()[0] == state.STATE_VERSION == 3
    check.close()


def test_the_json_store_of_version_1_and_its_lock_go_once_state_db_is_open(tmp_path):
    (tmp_path / "state.json").write_text('{"version": 1, "engines": {}}', encoding="utf-8")
    (tmp_path / "state.json.lock").write_bytes(b"")
    (tmp_path / "cookies.json").write_bytes(b"{}")
    b = state.Breakers(tmp_path / "state.json")
    try:
        assert run(b.status("bing")) == (False, "", 0)
    finally:
        run(b.close())
    assert sorted(p.name for p in tmp_path.iterdir() if not p.name.startswith("state.db")) == ["cookies.json"]


@pytest.mark.parametrize("found", ['{"cookies": [], "origins": []}', '{"version": 1, "engines": {}, "cookies": []}',
                                   '{"version": 2, "engines": {}}', "not json"])
def test_a_state_json_of_another_program_and_its_lock_stay(tmp_path, found):
    (tmp_path / "state.json").write_text(found, encoding="utf-8")
    (tmp_path / "state.json.lock").write_bytes(b"")
    b = state.Breakers(tmp_path / "state.json")
    try:
        assert run(b.status("bing")) == (False, "", 0)
    finally:
        run(b.close())
    assert (tmp_path / "state.json").read_text(encoding="utf-8") == found
    assert sorted(p.name for p in tmp_path.iterdir() if not p.name.startswith("state.db")) == [
        "state.json", "state.json.lock"]


@pytest.mark.parametrize(("lock", "left"), [(b"", []), (b"x", ["state.json.lock"])])
def test_a_lock_of_version_1_alone_goes_only_while_empty(tmp_path, lock, left):
    (tmp_path / "state.json.lock").write_bytes(lock)
    b = state.Breakers(tmp_path / "state.json")
    try:
        assert run(b.status("bing")) == (False, "", 0)
    finally:
        run(b.close())
    assert sorted(p.name for p in tmp_path.iterdir() if not p.name.startswith("state.db")) == left


def test_a_damaged_store_is_set_aside_and_started_afresh(tmp_path):
    (tmp_path / "state.db").write_bytes(b"not a database, " * 512)
    b = state.Breakers(tmp_path / "state.json")
    try:
        # the first use finds it unreadable and goes ahead without it
        assert run(b.status("bing")) == (False, "", 0)
        run(b.open("bing", 60, "blocked: captcha"))
        assert run(b.status("bing"))[:2] == (True, "blocked: captcha")
    finally:
        run(b.close())
    assert (tmp_path / "state.db.broken").read_bytes().startswith(b"not a database")


# -- the site: queue ---------------------------------------------------------------------

def test_a_site_query_slot_past_the_deadline_is_not_claimed(breakers):
    waits = [breakers._reserve("startpage site:", 15, 60) for _ in range(7)]
    assert [None if w is None else round(w) for w in waits] == [0, 15, 30, 45, 60, None, None]


# -- pacing ------------------------------------------------------------------------------

BRAVE = state.Pacing(15.0, 300.0, 3, 6)
LIMIT = "rate limited: http 429 from https://search.brave.com/search"


def _turns(b, clock, gaps, pacing=BRAVE, name="brave"):
    """the waits of a turn after each of `gaps` seconds."""
    out = []
    for gap in gaps:
        clock[0] += gap
        out.append(b._reserve(state.turns(name), pacing))
    return out


def test_each_strike_doubles_the_gap_and_a_run_of_turns_halves_it(breakers, clock):
    assert _turns(breakers, clock, [0]) == [0.0]
    breakers._open("brave", 600, LIMIT)
    # the first turn struck: the address was refused, the gap says nothing, nothing is learned
    assert breakers._pace("brave searches") == state.Pace(30.0, 15.0, 1, 0, LIMIT, 15.0)
    # after the rest, the searches go 30 s apart; three turns without a strike halve it
    assert _turns(breakers, clock, [600, 0, 30, 30]) == [0.0, 30.0, 30.0, 15.0]
    assert breakers._paces() == {}
    assert breakers._pace("brave searches") == state.Pace(15.0, 15.0, 0, 4, "", 15.0)


def test_a_strike_after_turns_went_out_holds_the_gap_above_it_until_a_long_run(breakers, clock):
    assert _turns(breakers, clock, [0, 15]) == [0.0, 0.0]
    breakers._open("brave", 0, LIMIT)
    # 15 s struck after a turn had gone out at it: 30 s now and learned
    assert breakers._pace("brave searches")[::5] == (30.0, 30.0)
    breakers._open("brave", 0, LIMIT)
    # a strike on no turn since the last one teaches nothing new
    assert breakers._pace("brave searches")[::5] == (60.0, 30.0)
    # three turns halve 60 s down to the learned 30 s, and the gap holds there
    _turns(breakers, clock, [100, 100, 100, 100, 100])
    assert breakers._pace("brave searches")[::5] == (30.0, 30.0)
    # the sixth turn since the strike halves it and the learned gap once more
    _turns(breakers, clock, [100])
    assert breakers._pace("brave searches")[::5] == (15.0, 15.0)


def test_a_block_strikes_a_server_error_or_a_network_fault_does_not(breakers, clock):
    _turns(breakers, clock, [0])
    breakers._open("brave", 60, "http 503 from https://search.brave.com/search")
    breakers._open("brave", 120, "Timeout: no data for 25s (TIMEOUT_S)")
    assert breakers._paces() == {}
    breakers._open("brave", 3600, "blocked: challenge page from https://search.brave.com/search (captcha)")
    assert breakers._paces()["brave"].gap_s == 30.0


def test_the_gap_stops_at_the_ceiling_and_one_ease_brings_it_under(breakers, clock):
    _turns(breakers, clock, [0])
    for _ in range(9):
        breakers._open("brave", 0, LIMIT)
    pace = breakers._pace("brave searches")
    assert (pace.gap_s, pace.strikes) == (300.0, 9)
    # 15 s doubled five times is 480 s, cut to 300 s; one ease is 240 s, not 300 s again
    assert _turns(breakers, clock, [400, 0, 300]) == [0.0, 300.0, 300.0]
    assert breakers._pace("brave searches").gap_s == 240.0


def test_the_floor_holds_under_a_lower_ceiling(breakers, clock):
    pacing = state.Pacing(600.0, 300.0, 3, 6)
    assert _turns(breakers, clock, [0, 0], pacing) == [0.0, 600.0]
    clock[0] += 600
    breakers._open("brave", 0, LIMIT)
    assert _turns(breakers, clock, [10], pacing) == [590.0]


def test_a_turn_past_the_limit_counts_toward_no_ease(breakers, clock):
    _turns(breakers, clock, [0])
    breakers._open("brave", 0, LIMIT)
    assert breakers._reserve("brave searches", BRAVE, 10) is None
    assert breakers._pace("brave searches").streak == 0


def test_a_bucket_without_paced_turns_is_not_paced(breakers, clock):
    # a host fetch reads, a frontend instance: rested, never paced
    breakers._open("fetch:example.com", 60, LIMIT)
    assert breakers._paces() == {} and breakers._pace("fetch:example.com searches") is None
    assert [breakers._reserve("fetch:example.com", 5.0) for _ in range(2)] == [0.0, 5.0]


def test_two_processes_pace_one_engine_together(tmp_path, clock):
    # two Breakers on one file are two processes' views: each reads the
    # store anew on every call
    one, two = state.Breakers(tmp_path / "state.json"), state.Breakers(tmp_path / "state.json")
    try:
        assert _turns(one, clock, [0]) == [0.0]
        two._open("brave", 0, LIMIT)
        assert _turns(one, clock, [1]) == [29.0]
        # turns of either process count toward the ease
        clock[0] += 29
        assert _turns(two, clock, [30, 30]) == [0.0, 0.0]
        assert one._pace("brave searches").gap_s == 15.0
    finally:
        run(one.close())
        run(two.close())


def test_a_strike_in_another_process_paces_this_one(tmp_path, breakers, clock):
    assert breakers._reserve("brave searches", BRAVE) == 0.0
    code = ("import sys; from weltsuche import state; b = state.Breakers(sys.argv[1]); "
            f"b._open('brave', 0, {LIMIT!r}); b._close()")
    subprocess.run([sys.executable, "-c", code, str(tmp_path / "state.json")], check=True, timeout=60,
                   cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    assert breakers._reserve("brave searches", BRAVE) == 30.0


def test_a_slot_given_back_is_claimed_again_unless_a_later_one_was(breakers, clock):
    assert run(breakers.reserve("b", 10.0)) == 0.0
    assert run(breakers.reserve("b", 10.0)) == 10.0
    run(breakers.release("b", clock[0] + 10.0, 10.0))
    # the next claim takes the slot given back, not the one after it
    assert run(breakers.reserve("b", 10.0)) == 10.0
    assert run(breakers.reserve("b", 10.0)) == 20.0
    # a slot with a later one claimed after it stays taken: the later run waits for its own
    run(breakers.release("b", clock[0] + 10.0, 10.0))
    assert run(breakers.reserve("b", 10.0)) == 30.0


def test_a_paced_slot_given_back_steps_back_by_its_paced_gap(breakers, clock):
    pacing = state.Pacing(5.0, 300.0, 10, 100)
    run(breakers.reserve(state.turns("e"), pacing))
    run(breakers.open("e", 60, "rate limited: http 429"))
    # one strike: the turns go 10 s apart
    assert run(breakers.reserve(state.turns("e"), pacing)) == 10.0
    run(breakers.release(state.turns("e"), clock[0] + 10.0, pacing))
    assert run(breakers.reserve(state.turns("e"), pacing)) == 10.0


def test_a_slot_given_back_teaches_a_strike_nothing(breakers, clock):
    assert _turns(breakers, clock, [0]) == [0.0]
    assert _turns(breakers, clock, [0]) == [15.0]
    # the second turn waited past its search's end and was given back: only one went out
    breakers._release(state.turns("brave"), clock[0] + 15.0, BRAVE)
    breakers._open("brave", 0, LIMIT)
    assert breakers._pace("brave searches")[::5] == (30.0, 15.0)


def test_a_store_rebuilt_by_another_version_is_connected_again(tmp_path, breakers, clock):
    assert _turns(breakers, clock, [0]) == [0.0]
    # a process of the version before rebuilds the file without buckets.learned under this connection
    old = sqlite3.connect(tmp_path / "state.db", isolation_level=None)
    old.execute("drop table buckets")
    old.execute("create table buckets(name text primary key, open_until real not null default 0, "
                "reason text not null default '', last_request real not null default 0)")
    old.execute("pragma user_version = 2")
    old.close()
    # the use that meets it goes ahead without the store; the next one rebuilds it and paces again
    assert _turns(breakers, clock, [0]) == [0.0]
    assert _turns(breakers, clock, [0, 0]) == [0.0, 15.0]
    breakers._open("brave", 600, LIMIT)
    assert run(breakers.status("brave"))[:2] == (True, LIMIT)

def test_room_counts_what_a_write_needs_on_top_of_what_stays_free(tmp_path, monkeypatch):
    monkeypatch.setattr(state.shutil, "disk_usage", lambda p: SimpleNamespace(free=2100 << 20))
    assert state.short_of_room(tmp_path, 2000) == ""
    assert state.short_of_room(tmp_path / "not" / "made", 2000, 150) == (
        f"only 2,100 mb are free on the drive of {tmp_path}, and DISK_KEEP_FREE_MB keeps 2,000 mb free after the "
        f"150 mb this needs")
    assert state.short_of_room(tmp_path, 0, 10**6) == ""


def test_a_full_drive_stores_nothing_in_the_cache_and_says_so_once(tmp_path, monkeypatch, caplog):
    free = [1500 << 20]
    monkeypatch.setattr(state.shutil, "disk_usage", lambda p: SimpleNamespace(free=free[0]))
    cache = state.Cache(tmp_path / "cache", keep_free_mb=2000)
    with caplog.at_level("WARNING", logger="weltsuche.state"):
        run(cache.put("a", 1))
        run(cache.put("b", 2))
    assert cache._files() == []
    assert [r.getMessage() for r in caplog.records] == [
        f"cache: nothing is stored while only 1,500 mb are free on the drive of {tmp_path}, and DISK_KEEP_FREE_MB "
        f"keeps 2,000 mb free"]
    free[0] = 2500 << 20
    run(cache.put("c", 3))
    assert [f.name for f in cache._files()] == [cache._path("c").name]
