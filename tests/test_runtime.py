"""offline tests of runtime.py: start and close.
run: uv run --frozen pytest -q tests/test_runtime.py"""

import asyncio
import os
import time

import pytest

from tests.helpers import config, run
from weltsuche import browser, extractworker, fetch, net, settings, tempdirs
from weltsuche import runtime as runtime_mod
from weltsuche import search as search_mod
from weltsuche.models import Page
from weltsuche.runtime import Runtime


@pytest.fixture(autouse=True)
def sweeps(monkeypatch):
    """the data dirs start() handed the browser temp sweep; none runs here,
    so no test reaches the system's real temp folder."""
    started = []
    monkeypatch.setattr(tempdirs, "start_sweep", started.append)
    return started


@pytest.fixture(autouse=True)
def cookie_sweeps(monkeypatch):
    """the cookie folders start() handed the cookie sweep, which runs in no test here."""
    started = []
    monkeypatch.setattr(net, "start_cookie_sweep", started.append)
    return started


def test_close_cancels_its_own_reads_and_stops_the_browser_when_http_close_fails(tmp_path, monkeypatch):
    cfg, _, _ = settings.load(tmp_path)
    rt, other = Runtime(cfg, tmp_path), Runtime(cfg, tmp_path)
    stopped = []

    async def broken_close():
        raise RuntimeError("session already gone")

    async def browser_close():
        stopped.append("browser")
    monkeypatch.setattr(rt.http, "close", broken_close)
    monkeypatch.setattr(browser, "close", browser_close)

    async def scenario():
        mine = asyncio.ensure_future(asyncio.sleep(3600))
        theirs = asyncio.ensure_future(asyncio.sleep(3600))
        monkeypatch.setitem(fetch._INFLIGHT, (id(rt), "k", True), mine)
        monkeypatch.setitem(fetch._INFLIGHT, (id(other), "k", True), theirs)
        with pytest.raises(RuntimeError, match="session already gone"):
            await asyncio.wait_for(rt.close(), 5)
        state_seen = (mine.cancelled(), theirs.done())
        theirs.cancel()
        return state_seen
    assert asyncio.run(scenario()) == (True, False)
    assert stopped == ["browser"]


def test_close_cancels_its_engine_runs(tmp_path, monkeypatch):
    cfg, _, _ = settings.load(tmp_path)
    rt = Runtime(cfg, tmp_path)

    async def quiet():
        return None
    monkeypatch.setattr(rt.http, "close", quiet)
    monkeypatch.setattr(browser, "close", quiet)

    async def scenario():
        engine_run = asyncio.ensure_future(asyncio.sleep(3600))
        monkeypatch.setitem(search_mod._INFLIGHT, (id(rt), "bing", "en", "us", 10, "q", ()), engine_run)
        await asyncio.wait_for(rt.close(), 5)
        return engine_run.cancelled()
    assert asyncio.run(scenario()) is True


def test_engine_breakers_include_only_the_configured_private_port(tmp_path):
    rt = Runtime(config(LOCAL_SEARXNG_PORT=8123), tmp_path)
    try:
        for name in ("searxng_local:8123", "searxng_local:8124", "fetch:example.org", "amazon:amazon.de"):
            run(rt.breakers.open(name, 300, "http 429"))
        assert set(run(rt.engine_breakers())) == {"searxng_local:8123", "amazon:amazon.de"}
    finally:
        run(rt.close())


def test_close_lets_the_queued_index_writes_finish(tmp_path, monkeypatch):
    root = "https://docs.example.org/stable/"
    rt = Runtime(config(LOCAL_SOURCES={root: ("mkdocs", "en", ["sample"])}), tmp_path)
    rt.corpus.node = "node"
    written = []

    def write(item, lang):
        time.sleep(.2)
        written.append(item.url.removeprefix(root))

    async def quiet():
        return None
    monkeypatch.setattr(rt.corpus, "_write", write)
    monkeypatch.setattr(rt.http, "close", quiet)
    monkeypatch.setattr(browser, "close", quiet)

    async def scenario():
        for name in ("a.html", "b.html"):
            await rt.corpus.remember(Page(url=root + name, text="sample text", status=200,
                                          content_type="text/html"), "en")
        await asyncio.wait_for(rt.close(), 5)
    asyncio.run(scenario())
    assert written == ["a.html", "b.html"]


def test_close_waits_a_bounded_time_for_a_cleanup_that_hangs(tmp_path, monkeypatch):
    cfg, _, _ = settings.load(tmp_path)
    rt = Runtime(cfg, tmp_path)
    closed = []

    async def http_close():
        closed.append("http")

    async def browser_close():
        closed.append("browser")
    monkeypatch.setattr(rt.http, "close", http_close)
    monkeypatch.setattr(browser, "close", browser_close)
    monkeypatch.setattr(runtime_mod, "CLOSE_GRACE_S", 0.2)

    async def stubborn():
        try:
            await asyncio.sleep(3600)
        finally:
            await asyncio.sleep(3600)

    async def scenario():
        monkeypatch.setitem(fetch._INFLIGHT, (id(rt), "k", True), asyncio.ensure_future(stubborn()))
        await asyncio.sleep(0)
        await asyncio.wait_for(rt.close(), 3)
    asyncio.run(scenario())
    assert closed == ["http", "browser"]


def test_close_ends_the_idle_extraction_workers_of_its_loop(tmp_path, monkeypatch):
    # an idle worker lived on for EXTRACT_IDLE_S after the runtime was closed
    cfg, _, _ = settings.load(tmp_path)
    rt = Runtime(cfg, tmp_path)
    ended = []

    class IdleWorker:
        alive = True

        def end(self, kill):
            ended.append(kill)

    async def quiet():
        return None
    monkeypatch.setattr(rt.http, "close", quiet)
    monkeypatch.setattr(browser, "close", quiet)

    async def scenario():
        workers = extractworker.pool(1, 300, 5)
        workers._keep(IdleWorker())
        await asyncio.wait_for(rt.close(), 5)
        return workers.idle
    assert asyncio.run(scenario()) == {}
    assert ended == [False]


# -- the startup prune -------------------------------------------------------------------

def test_start_keeps_entries_whose_own_ttl_is_longer_than_the_default(tmp_path):
    rt = Runtime(config(), tmp_path)
    try:
        run(rt.cache.put("geo|somewhere", {"lat": 1.0}))
        old = time.time() - 10 * 86400
        for f in (tmp_path / "cache").glob("*.json"):
            os.utime(f, (old, old))
        run(rt.start())
        # a geocode is kept 30 days (maps.CACHE_GEO_S)
        assert run(rt.cache.get("geo|somewhere", 30 * 86400)) == {"lat": 1.0}
    finally:
        run(rt.close())


def test_start_sweeps_the_browser_temp_folders_of_its_data_dir(tmp_path, sweeps):
    rt = Runtime(config(), tmp_path)
    try:
        run(rt.start())
        assert sweeps == [tmp_path]
    finally:
        run(rt.close())


def test_start_sweeps_the_cookie_folder_of_its_data_dir(tmp_path, cookie_sweeps):
    rt = Runtime(config(), tmp_path)
    try:
        run(rt.start())
        assert cookie_sweeps == [tmp_path / "cookies"]
    finally:
        run(rt.close())
