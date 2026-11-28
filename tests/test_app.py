"""offline tests of app.py, the command line: the log and stderr, the memory cap,
`call` and the config problems it reports.
run: uv run --frozen pytest -q tests/test_app.py"""

import json
import logging

import pytest

from tests.helpers import config
from weltsuche import app, proc, settings
from weltsuche import search as search_mod
from weltsuche.models import SearchReply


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


def test_a_record_lands_in_the_log_once_with_one_level_and_name(tmp_path, bare_root, capsys):
    bare_root()
    listener = app._setup_logging(config(), False, tmp_path, to_stderr=False)
    logging.getLogger("weltsuche.net").warning("hello")
    listener.stop()
    line, = (tmp_path / "weltsuche.log").read_text(encoding="utf-8").splitlines()
    assert line.endswith(" W weltsuche.net: hello")
    assert line.count("weltsuche.net") == 1 and "WARNING" not in line
    assert capsys.readouterr().err == ""


def test_stderr_gets_log_lines_only_when_asked(tmp_path, bare_root, capsys):
    bare_root()
    listener = app._setup_logging(config(), False, tmp_path, to_stderr=True)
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


def test_unknown_keys_are_logged_to_the_log_not_to_stderr(tmp_path, monkeypatch, bare_root, no_cap, capsys):
    bare_root()
    async def done(args, config, data_dir):
        return app.OK
    monkeypatch.setattr(app, "_command", done)
    (tmp_path / "config.py").write_text("TIMEOUTS = 5\n", encoding="utf-8")
    assert app.run(["--data", str(tmp_path), "status"]) == app.OK
    assert capsys.readouterr().err == ""
    assert "sets keys weltsuche does not know: TIMEOUTS" in (tmp_path / "weltsuche.log").read_text(encoding="utf-8")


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
    async def stub(rt, query, *args, **kwargs):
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


def test_top_error_reads_a_tools_error_reply():
    assert app._top_error('{"error": "rejected: x"}') == "rejected: x"
    assert app._top_error('{"untrusted": "u", "url": "https://e.example.com/", "error": "http 404"}') == "http 404"
    assert app._top_error('{"untrusted": "u", "searches": []}') == ""
    assert app._top_error("[1]") == "" and app._top_error("not json") == ""
