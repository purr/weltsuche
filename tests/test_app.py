"""offline tests of app.py, the command line: the log and stderr, the memory cap,
`call` and the config problems it reports.
run: uv run --frozen pytest -q tests/test_app.py"""

import errno
import io
import json
import logging
import os

import pytest

from tests.helpers import config
from weltsuche import app, ocr, proc, settings, state
from weltsuche import search as search_mod
from weltsuche.models import EngineStatus, Hit, SearchReply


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


def _numbers(path):
    return [line.split("line ")[1][:2] for line in path.read_text(encoding="utf-8").splitlines()]


def test_the_log_rotates_while_another_server_holds_it_open(tmp_path, bare_root, monkeypatch):
    # rotated only at start, and never while another server held the file: it grew without bound (2026-12-10)
    bare_root()
    monkeypatch.setattr(app, "LOG_ROTATE_BYTES", 400)  # a line is 148 to 155 bytes: three lines pass it, two do not
    other = app.open_log(tmp_path / "weltsuche.log")
    listener = app._setup_logging(config(), False, tmp_path, to_stderr=False)
    for n in range(8):
        logging.getLogger("weltsuche.net").warning("line %02d %s", n, "x" * 100)
    listener.stop()
    other.close()
    assert sorted(p.name for p in tmp_path.iterdir()) == ["weltsuche.log", "weltsuche.log.1", "weltsuche.log.lock"]
    assert _numbers(tmp_path / "weltsuche.log.1") == ["03", "04", "05"]
    assert _numbers(tmp_path / "weltsuche.log") == ["06", "07"]


def _record(text):
    return logging.LogRecord("weltsuche.net", logging.WARNING, __file__, 1, text, None, None)


def test_a_server_writes_to_the_new_log_after_another_rotated_it(tmp_path, monkeypatch):
    monkeypatch.setattr(app, "LOG_ROTATE_BYTES", 20)
    path = tmp_path / "weltsuche.log"
    first, second = app.SharedLog(path), app.SharedLog(path)
    first.handle(_record("line 01 from the first"))
    second.handle(_record("line 02 from the second"))
    first.handle(_record("line 03 from the first"))
    second.handle(_record("line 04 from the second"))
    first.close()
    second.close()
    # the second rotates before its first line; the first follows to the new file, which the second rotates again
    assert _numbers(tmp_path / "weltsuche.log.1") == ["02", "03"]
    assert _numbers(path) == ["04"]


def test_a_writer_that_waited_for_the_lock_keeps_the_backup_another_just_rotated(tmp_path, monkeypatch):
    monkeypatch.setattr(app, "LOG_ROTATE_BYTES", 20)
    path = tmp_path / "weltsuche.log"
    first, second = app.SharedLog(path), app.SharedLog(path)
    first.handle(_record("line 01 from the first"))
    first.handle(_record("line 02 from the first"))  # rotates: the second's file is weltsuche.log.1 now
    second.stream.write("line 03 from the second\n")
    second.stream.flush()
    # emit saw the old name before the first rotated; the re-check under the lock must not rotate the new log
    assert second._rotated() is True
    first.close()
    second.close()
    assert _numbers(tmp_path / "weltsuche.log.1") == ["01", "03"]
    assert _numbers(path) == ["02"]


class _FullDisk(io.FileIO):
    def write(self, b):
        raise OSError(errno.ENOSPC, "No space left on device")


def test_a_log_whose_close_fails_on_a_full_disk_goes_on_with_the_new_file(tmp_path):
    # a failed close left the closed stream on the handler, and the next record's fstat killed the listener (2026-12-11)
    path = tmp_path / "weltsuche.log"
    writer = app.SharedLog(path)
    fd = os.dup(writer.stream.fileno())
    writer.stream.close()
    writer.stream = io.TextIOWrapper(io.BufferedWriter(_FullDisk(fd, "a")), encoding="utf-8")
    writer.handle(_record("line 01 stays in the buffer"))
    os.replace(path, f"{path}.1")
    path.write_text("", encoding="utf-8")
    writer.handle(_record("line 02 after the rename"))
    writer.handle(_record("line 03 after the rename"))
    writer.close()
    assert _numbers(path) == ["02", "03"]


def test_a_server_opens_the_log_again_after_someone_deleted_it(tmp_path):
    path = tmp_path / "weltsuche.log"
    writer = app.SharedLog(path)
    writer.handle(_record("line 01 before"))
    path.unlink()
    writer.handle(_record("line 02 after"))
    writer.close()
    assert _numbers(path) == ["02"]


@pytest.mark.skipif(os.name != "nt", reason="only windows refuses to rename a file another process holds")
def test_a_writer_without_share_delete_blocks_the_rotation_and_the_backup_stays(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(app, "LOG_ROTATE_BYTES", 20)
    path = tmp_path / "weltsuche.log"
    (tmp_path / "weltsuche.log.1").write_text("line 00 the backup\n", encoding="utf-8")
    writer = app.SharedLog(path)
    # the plain open() is a writer without delete sharing: an older weltsuche, or a text editor
    with open(path, "a", encoding="utf-8"), caplog.at_level("WARNING", logger="weltsuche.app"):
        for n in range(1, 4):
            writer.handle(_record(f"line {n:02d} {'x' * 20}"))
    writer.close()
    assert _numbers(tmp_path / "weltsuche.log.1") == ["00"]
    assert _numbers(path) == ["01", "02", "03"]
    assert [m.split(",")[0] for m in caplog.messages] == [f"log: could not rotate {path}"]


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
        status = EngineStatus(engine="bing", ok=True, count=0)
        return SearchReply(query=query, lang="en", region="us", results=[], engines=[status], summary="stub summary")
    monkeypatch.setattr(search_mod, "search", stub)
    assert app.run(["--data", str(tmp_path), "call", "search", '{"queries": [{"query": "x"}]}']) == app.OK
    reply = json.loads(capsys.readouterr().out)
    assert reply["searches"][0]["query"] == "x" and reply["searches"][0]["summary"] == "stub summary"


@pytest.mark.parametrize("argv", [["search", "   "], ["call", "search", '{"queries":[{"query":"   "}]}']])
def test_rejected_search_exits_with_failure(tmp_path, bare_root, no_cap, capsys, argv):
    bare_root()
    assert app.run(["--data", str(tmp_path), *argv]) == app.FAILED
    assert "nothing was searched" in capsys.readouterr().out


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


def test_ocr_models_that_download_are_kept_in_the_data_folder(tmp_path, monkeypatch, bare_root, no_cap):
    bare_root()

    async def done(args, config, data_dir):
        return app.OK
    monkeypatch.setattr(app, "_command", done)
    monkeypatch.setattr(ocr, "_FOLDER", None)
    assert app.run(["--data", str(tmp_path), "status"]) == app.OK
    assert ocr._FOLDER == tmp_path / "ocr"


def test_check_warns_where_ocr_cannot_run(tmp_path, monkeypatch, capsys):
    # a warning, not one of the problems that fail the check: everything but scans still works
    def missing():
        raise ocr.OcrError("ocr is not available on macos on intel: onnxruntime builds no wheel for it")
    monkeypatch.setattr(ocr, "status", missing)
    _, path, _ = settings.load(tmp_path)
    app.check(config(), path, [], tmp_path)
    line = next(line for line in capsys.readouterr().out.splitlines() if " ocr " in line)
    assert line.split(None, 1) == ["!", "ocr                ocr is not available on macos on intel: onnxruntime builds no "
                                        "wheel for it"]


def test_check_names_the_ocr_engine(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(ocr, "_FOLDER", tmp_path / "ocr")
    _, path, _ = settings.load(tmp_path)
    app.check(config(), path, [], tmp_path)
    line = next(line for line in capsys.readouterr().out.splitlines() if " ocr " in line)
    assert line.split(None, 1)[0] == "✓"
    assert "pp-ocrv6 small (chinese, english, japanese, latin scripts); east slavic downloads on first use (8 mb), " \
           "korean downloads on first use (13 mb)" in line and "telemetry off" in line


def test_status_names_an_engine_paced_wider_than_its_floor(tmp_path, bare_root, no_cap, capsys):
    bare_root()
    b = state.Breakers(tmp_path / "state.json")
    b._reserve(state.turns("brave"), state.Pacing(15.0, 300.0, 10, 100))
    b._open("brave", 0, "rate limited: http 429 from https://search.brave.com/search")
    b._close()
    assert app.run(["--data", str(tmp_path), "status"]) == app.OK
    line = next(line for line in capsys.readouterr().out.splitlines() if "brave paced" in line)
    assert line.split(None, 3)[3] == ("searches 30s apart (at least 15s for now), up from 15s after 1 rate limit or "
                                      "block (0 searches "
                                      "since); last: rate limited: http 429 from https://search.brave.com/search")


def test_search_output_names_a_hits_doi_after_its_url(capsys):
    hits = [Hit(title="a paper", url="https://e.org/article/1", snippet="the abstract", engines=["crossref", "openalex"],
                doi="10.1000/XYZ.1"),
            Hit(title="a page", url="https://e.org/page", snippet="text", engines=["bing"])]
    app._print_search(SearchReply(query="q", lang="en", region="us", results=hits, engines=[], summary="2 results"))
    lines = [line for line in capsys.readouterr().out.splitlines() if line.startswith((" 1.", " 2.", "    "))]
    assert lines == [" 1. a paper", "    https://e.org/article/1  doi:10.1000/xyz.1", "    [crossref, openalex] the abstract",
                     " 2. a page", "    https://e.org/page", "    [bing] text"]


def test_top_error_reads_a_tools_error_reply():
    assert app._top_error('{"error": "rejected: x"}') == "rejected: x"
    assert app._top_error('{"untrusted": "u", "url": "https://e.example.com/", "error": "http 404"}') == "http 404"
    assert app._top_error('{"untrusted": "u", "searches": []}') == ""
    assert app._top_error("[1]") == "" and app._top_error("not json") == ""


def test_search_reports_total_failure_but_keeps_partial_and_valid_empty_answers():
    failed = {"results": [], "engines": [{"ok": False}]}
    empty = {"results": [], "engines": [{"ok": True}]}
    refused = {"results": [], "engines": []}
    assert app._top_error(json.dumps({"searches": [failed]}), "search")
    assert app._top_error(json.dumps({"searches": [failed, empty]}), "search") == ""
    assert app._top_error(json.dumps({"searches": [empty]}), "search") == ""
    assert app._top_error(json.dumps({"searches": [refused, failed], "pages": [{"error": "failed"}]}), "search")
    assert app._top_error(json.dumps({"searches": [refused], "pages": [{"text": "read"}]}), "search") == ""
    assert app._top_error(json.dumps({"searches": [refused, {"results": [{"title": "hit"}]}]}), "search") == ""
