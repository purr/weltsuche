"""offline tests of state.py: breakers, spacing and the cache on disk.
run: uv run --frozen pytest -q tests/test_state.py"""

import asyncio
import os
import threading
import time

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


# -- breakers ----------------------------------------------------------------------------

def test_a_shorter_rest_never_cuts_a_longer_one_short(tmp_path):
    b = state.Breakers(tmp_path / "state.json")
    run(b.open("bing", 3600, "blocked: captcha"))
    run(b.open("bing", 120, "network error"))
    run(b.open("bing", 0, "http 429, retry after 0"))
    is_open, reason, left = run(b.status("bing"))
    assert (is_open, reason, left > 3500) == (True, "blocked: captcha", True)
    run(b.open("yahoo", 60, "http 429"))
    run(b.open("yahoo", 3600, "blocked: wall"))
    assert run(b.status("yahoo"))[:2] == (True, "blocked: wall")


def test_a_breaker_reads_open_while_another_holds_the_lock(tmp_path):
    path = tmp_path / "state.json"
    b = state.Breakers(path)
    run(b.open("bing", 3600, "blocked: captcha"))
    held, release = threading.Event(), threading.Event()

    def hold():
        with state.file_lock(path):
            held.set()
            release.wait(30)

    holder = threading.Thread(target=hold)
    holder.start()
    try:
        held.wait(5)
        started = time.monotonic()
        is_open, reason, _ = run(b.status("bing"))
        took = time.monotonic() - started
        everything = run(b.all())
    finally:
        release.set()
        holder.join()
    assert (is_open, reason, took < 2) == (True, "blocked: captcha", True)
    assert everything["bing"].open is True


# -- the site: queue ---------------------------------------------------------------------

def test_a_site_query_slot_past_the_deadline_is_not_claimed(tmp_path):
    b = state.Breakers(tmp_path / "state.json")
    waits = [b._reserve("startpage site:", 15, 60) for _ in range(7)]
    assert [None if w is None else round(w) for w in waits] == [0, 15, 30, 45, 60, None, None]
