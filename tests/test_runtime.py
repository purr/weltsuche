import asyncio
import json
import logging
import os
import threading
from types import SimpleNamespace

import pytest

from weltsuche import app, browser, fetch, proc, settings, state
from weltsuche import runtime as runtime_mod
from weltsuche import search as search_mod
from weltsuche.models import SearchReply
from weltsuche.runtime import Runtime


@pytest.fixture
def bare_root():
    """call it first in a test: a root logger without pytest's handlers (it
    adds them again for the call phase), so basicConfig in app takes effect;
    restored afterwards."""
    root = logging.getLogger()
    saved, level = root.handlers[:], root.level
    yield lambda: logging.getLogger().handlers.clear()
    for h in root.handlers:
        h.close()
    root.handlers[:] = saved
    root.setLevel(level)


@pytest.fixture
def no_cap(monkeypatch):
    calls = []
    monkeypatch.setattr(proc, "contain", calls.append)
    return calls


def _config(**over):
    return SimpleNamespace(**{**settings._keys(settings.EXAMPLE), **over})


def test_a_record_lands_in_the_log_once_with_one_level_and_name(tmp_path, bare_root, capsys):
    bare_root()
    listener = app._setup_logging(_config(), False, tmp_path, to_stderr=False)
    logging.getLogger("weltsuche.net").warning("hello")
    listener.stop()
    line, = (tmp_path / "weltsuche.log").read_text(encoding="utf-8").splitlines()
    assert line.endswith(" W weltsuche.net: hello")
    assert line.count("weltsuche.net") == 1 and "WARNING" not in line
    assert capsys.readouterr().err == ""


def test_stderr_gets_log_lines_only_when_asked(tmp_path, bare_root, capsys):
    bare_root()
    listener = app._setup_logging(_config(), False, tmp_path, to_stderr=True)
    logging.getLogger("weltsuche.net").warning("to the pipe")
    listener.stop()
    assert capsys.readouterr().err.rstrip().endswith("W weltsuche.net: to the pipe")


def test_only_serve_and_debug_log_to_stderr(tmp_path, monkeypatch, bare_root, no_cap):
    bare_root()
    asked = []
    real = app._setup_logging
    monkeypatch.setattr(app, "_setup_logging", lambda c, d, dd, to_stderr: asked.append(to_stderr) or real(c, d, dd, to_stderr))

    async def done(args, config, data_dir):
        return app.OK
    monkeypatch.setattr(app, "_command", done)
    for argv in (["status"], ["serve"], ["--debug", "status"], ["search", "x"]):
        assert app.run(["--data", str(tmp_path), *argv]) == app.OK
    assert asked == [False, True, True, False]


def test_first_start_notice_lands_in_the_log(tmp_path, monkeypatch, bare_root, no_cap):
    bare_root()
    async def done(args, config, data_dir):
        return app.OK
    monkeypatch.setattr(app, "_command", done)
    data = tmp_path / "fresh"
    assert app.run(["--data", str(data), "status"]) == app.OK
    assert app.run(["--data", str(data), "status"]) == app.OK
    log_text = (data / "weltsuche.log").read_text(encoding="utf-8")
    assert log_text.count("first start, created") == 1
    assert str(data / "config.py") in log_text


def test_commands_get_the_memory_cap_and_check_does_not(tmp_path, monkeypatch, bare_root, no_cap):
    bare_root()
    async def done(args, config, data_dir):
        return app.OK
    monkeypatch.setattr(app, "_command", done)
    monkeypatch.setattr(app, "check", lambda *a: app.OK)
    (tmp_path / "config.py").write_text("MEMORY_CAP_MB = 3000\n", encoding="utf-8")
    assert app.run(["--data", str(tmp_path), "check"]) == app.OK
    assert no_cap == []
    assert app.run(["--data", str(tmp_path), "status"]) == app.OK
    assert no_cap == [3000]


def test_a_failed_cap_is_logged_and_the_command_runs(tmp_path, monkeypatch, bare_root):
    bare_root()
    def refuse(mb):
        raise OSError("proc.contain: no memory cap on testos")
    monkeypatch.setattr(proc, "contain", refuse)
    ran = []

    async def done(args, config, data_dir):
        ran.append(args.command)
        return app.OK
    monkeypatch.setattr(app, "_command", done)
    assert app.run(["--data", str(tmp_path), "status"]) == app.OK
    assert ran == ["status"]
    assert "no cap of 4096 mb on this process (proc.contain: no memory cap on testos)" in \
        (tmp_path / "weltsuche.log").read_text(encoding="utf-8")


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
        run = asyncio.ensure_future(asyncio.sleep(3600))
        monkeypatch.setitem(search_mod._INFLIGHT, (id(rt), "bing", "en", "us", 10, "q", ()), run)
        await asyncio.wait_for(rt.close(), 5)
        return run.cancelled()
    assert asyncio.run(scenario()) is True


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


def test_unknown_keys_are_logged_to_the_log_not_to_stderr(tmp_path, monkeypatch, bare_root, no_cap, capsys):
    bare_root()
    async def done(args, config, data_dir):
        return app.OK
    monkeypatch.setattr(app, "_command", done)
    (tmp_path / "config.py").write_text("TIMEOUTS = 5\n", encoding="utf-8")
    assert app.run(["--data", str(tmp_path), "status"]) == app.OK
    assert capsys.readouterr().err == ""
    assert "sets keys weltsuche does not know: TIMEOUTS" in (tmp_path / "weltsuche.log").read_text(encoding="utf-8")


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


@pytest.mark.parametrize("line, key", [("TIMEOUT_S = 0", "TIMEOUT_S"), ("SAFE_SEARCH = 'none'", "SAFE_SEARCH"),
                                       ("CACHE_MAX_MB = -1", "CACHE_MAX_MB"),
                                       ("ENGINE_GAPS = {'nosuch': 1.0}", "ENGINE_GAPS"),
                                       ("IMPERSONATE = 'netscape4'", "IMPERSONATE"),
                                       ("FETCH_RESCUE = ['wayback', 'carrier pigeon']", "FETCH_RESCUE"),
                                       ("MEMORY_CAP_MB = 4096.0", "MEMORY_CAP_MB must be a whole number")])
def test_load_refuses_values_the_tools_cannot_run_with(tmp_path, line, key):
    (tmp_path / "config.py").write_text(line + "\n", encoding="utf-8")
    with pytest.raises(settings.ConfigError, match=key):
        settings.load(tmp_path)


def test_runtime_refuses_a_config_from_elsewhere(tmp_path):
    with pytest.raises(settings.ConfigError, match="SITE_GAP_S must be >= 0"):
        Runtime(_config(SITE_GAP_S=-1), tmp_path)


def test_known_profile_names_and_aliases_load(tmp_path):
    (tmp_path / "config.py").write_text("IMPERSONATE = 'chrome124'\nIMPERSONATE_FALLBACKS = ['safari_ios', 'firefox']\n",
                                        encoding="utf-8")
    cfg, _, _ = settings.load(tmp_path)
    assert cfg.IMPERSONATE == "chrome124"


def test_a_site_group_loads_and_a_path_in_it_is_reported(tmp_path):
    (tmp_path / "config.py").write_text("SITE_ENGINES = {'mine': ('startpage', ['a.org', 'b.org'])}\n", encoding="utf-8")
    cfg, _, _ = settings.load(tmp_path)
    assert cfg.SITE_ENGINES == {"mine": ("startpage", ["a.org", "b.org"])}
    assert [p for p in app._engine_problems(cfg) if p[0].startswith("SITE_ENGINES")] == []
    (tmp_path / "config.py").write_text("SITE_ENGINES = {'mine': ('startpage', ['a.org/x'])}\n", encoding="utf-8")
    cfg, _, _ = settings.load(tmp_path)
    assert [p for p in app._engine_problems(cfg) if p[0].startswith("SITE_ENGINES")] == \
        [("SITE_ENGINES['mine']", "'a.org/x' is not a bare domain")]


def test_call_prints_the_tools_reply(tmp_path, monkeypatch, bare_root, no_cap, capsys):
    bare_root()
    async def stub(rt, query, *args):
        return SearchReply(query=query, lang="en", region="us", results=[], engines=[], summary="stub summary")
    monkeypatch.setattr(search_mod, "search", stub)
    assert app.run(["--data", str(tmp_path), "call", "search", '{"query": "x"}']) == app.OK
    reply = json.loads(capsys.readouterr().out)
    assert reply["query"] == "x" and reply["summary"] == "stub summary"


def test_call_refuses_arguments_that_are_not_an_object(tmp_path, capsys):
    with pytest.raises(SystemExit) as stop:
        app.run(["--data", str(tmp_path), "call", "search", '["x"]'])
    assert stop.value.code == 2
    assert "the arguments must be a json object" in capsys.readouterr().err


def test_call_refuses_an_argument_the_tool_does_not_take(tmp_path, bare_root, no_cap, capsys):
    bare_root()
    # a refused call exits as failed: it printed its error and exited 0 (review 2026-11-25)
    assert app.run(["--data", str(tmp_path), "call", "search", '{"query": "x", "engine": "bing"}']) == app.FAILED
    assert "engine" in json.loads(capsys.readouterr().out)["error"]

