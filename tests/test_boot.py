import asyncio
import json
import queue
import threading
import time

import pytest

from weltsuche import boot, settings
from weltsuche import server as server_mod
from weltsuche.runtime import Runtime

CACHED = {"version": boot.CACHE_VERSION, "key": "k",
          "initialize": {"capabilities": {"tools": {}}, "serverInfo": {"name": "weltsuche", "version": "1"},
                         "instructions": "how to search"},
          "lists": {"tools/list": {"tools": [{"name": "search", "inputSchema": {"type": "object"}}]}},
          "protocols": ["2025-06-18", "2025-03-26"], "latest": "2025-06-18"}


def _line(obj):
    return json.dumps(obj).encode()


def _init(i=1, version="2025-03-26"):
    return _line({"jsonrpc": "2.0", "id": i, "method": "initialize",
                  "params": {"protocolVersion": version, "capabilities": {}, "clientInfo": {"name": "c", "version": "1"}}})


def _req(i, method, params=None):
    return _line({"jsonrpc": "2.0", "id": i, "method": method, **({"params": params} if params else {})})


INITIALIZED = _line({"jsonrpc": "2.0", "method": "notifications/initialized"})


def _boot(tmp_path, cached=None, key="k", **io):
    (tmp_path / "config.py").write_text("", encoding="utf-8")  # else the key is taken again at the save
    out = []
    io.setdefault("write", lambda data: out.append(json.loads(data)))
    return boot.Boot(["--data", str(tmp_path), "serve"], tmp_path, cached, key, **io), out


def _stdin(*chunks):
    """a fake read: `chunks` in turn, then eof; the sizes asked for land in `.sizes`."""
    left = list(chunks)

    def read(n):
        read.sizes.append(n)
        return left.pop(0) if left else b""
    read.sizes = []
    return read


def test_the_command_is_the_first_word_past_the_options():
    assert boot.command(["--data", "x", "serve"]) == "serve"
    assert boot.command(["--set", "A=1", "--debug", "search", "serve"]) == "search"
    assert boot.command(["--data=x"]) == ""


def test_a_cached_start_answers_the_connect_requests_and_holds_the_rest(tmp_path):
    b, out = _boot(tmp_path, CACHED)
    early_list = _req(9, "tools/list")
    for line in (early_list, _init(), INITIALIZED, _req(2, "tools/list"), _req(3, "ping"),
                 _req(4, "tools/list", {"cursor": "x"}), _req(5, "tools/call", {"name": "search"})):
        b._take(line)
    # a list before initialize waits for the server; after it, from tools.json
    assert out == [{"jsonrpc": "2.0", "id": 1, "result": {**CACHED["initialize"], "protocolVersion": "2025-03-26"}},
                   {"jsonrpc": "2.0", "id": 2, "result": CACHED["lists"]["tools/list"]},
                   {"jsonrpc": "2.0", "id": 3, "result": {}}]
    held, inbox = b.handoff(["2025-06-18"], "2025-06-18")
    assert held == [early_list, _init(), INITIALIZED, _req(4, "tools/list", {"cursor": "x"}), _req(5, "tools/call", {"name": "search"})]
    b._take(_req(6, "tools/call"))
    assert inbox.get_nowait() == _req(6, "tools/call")
    # the server's own answer to the initialize goes nowhere; its other answers go out
    assert b.passes(1, {"protocolVersion": "2025-03-26"}) is False
    assert b.passes(5, {"content": []}) is True and b.passes(None, None) is True


def test_an_unknown_protocol_version_gets_the_latest(tmp_path):
    b, out = _boot(tmp_path, CACHED)
    b._take(_init(version="1999-01-01"))
    assert out[0]["result"]["protocolVersion"] == "2025-06-18"


def _probe_answers(b, tools):
    b.passes(1, {**CACHED["initialize"], "protocolVersion": "2025-06-18"})
    for method in boot.LISTS:
        result = {"tools": tools} if method == "tools/list" else None
        assert b.passes(boot.PROBE + method, result) is False


def test_a_start_without_tools_json_answers_nothing_and_writes_it(tmp_path):
    b, out = _boot(tmp_path)
    b._take(_init())
    b._take(_req(2, "ping"))
    assert out == [{"jsonrpc": "2.0", "id": 2, "result": {}}]
    held, _ = b.handoff(["2025-06-18"], "2025-06-18")
    assert held == [_init()]
    assert b.passes(1, {"x": 1}) is True
    assert [p["method"] for p in b.probes(1)] == list(boot.LISTS)
    _probe_answers(b, CACHED["lists"]["tools/list"]["tools"])
    written, why = boot._load(tmp_path / boot.CACHE_FILE, "k")
    assert why == "" and {k: written[k] for k in ("lists", "protocols", "latest")} == {
        "lists": CACHED["lists"], "protocols": ["2025-06-18"], "latest": "2025-06-18"}
    assert "protocolVersion" not in written["initialize"]
    assert boot._load(tmp_path / boot.CACHE_FILE, "other code")[0] is None


def test_an_initialize_after_the_handoff_still_writes_tools_json(tmp_path):
    b, out = _boot(tmp_path)
    b.handoff(["2025-06-18"], "2025-06-18")
    b._take(_init(7))
    assert b._inbox.get_nowait() == _init(7)
    b.probes(7)
    assert b.passes(7, {**CACHED["initialize"], "protocolVersion": "2025-06-18"}) is True
    for method in boot.LISTS:
        b.passes(boot.PROBE + method, CACHED["lists"].get(method))
    assert boot._load(tmp_path / boot.CACHE_FILE, "k")[0]["lists"] == CACHED["lists"]


def test_a_stale_tools_json_is_rewritten_and_the_client_told(tmp_path):
    b, out = _boot(tmp_path, CACHED)
    b._take(_init(version="2025-06-18"))
    b.handoff(["2025-06-18", "2025-03-26"], "2025-06-18")
    _probe_answers(b, [{"name": "fetch", "inputSchema": {"type": "object"}}])
    assert out[-1] == {"jsonrpc": "2.0", "method": "notifications/tools/list_changed"}
    written, _ = boot._load(tmp_path / boot.CACHE_FILE, "k")
    assert written["lists"]["tools/list"]["tools"][0]["name"] == "fetch"


def test_a_fresh_tools_json_is_left_alone(tmp_path):
    b, out = _boot(tmp_path, CACHED)
    b._take(_init(version="2025-06-18"))
    b.handoff(["2025-06-18", "2025-03-26"], "2025-06-18")
    _probe_answers(b, CACHED["lists"]["tools/list"]["tools"])
    assert len(out) == 1 and not (tmp_path / boot.CACHE_FILE).exists()


def test_the_reader_peeks_until_bytes_wait_and_a_broken_pipe_is_eof(tmp_path, monkeypatch):
    monkeypatch.setattr(boot, "_POLL_S", 0)
    peeks = iter([0, 4, -1])
    read = _stdin(b"abc\n")
    b, _ = _boot(tmp_path, read=read, peek=lambda: next(peeks))
    b._reader()
    assert read.sizes == [4]
    assert b.handoff([], "")[0] == [b"abc", None]


def test_a_stdin_that_is_no_pipe_is_read_blocking(tmp_path):
    read = _stdin(b"abc\n")
    b, _ = _boot(tmp_path, read=read, peek=lambda: None)
    b._reader()
    assert read.sizes == [65536, 65536]
    assert b.handoff([], "")[0] == [b"abc", None]


def test_the_reader_stops_peeking_once_the_server_is_built(tmp_path, monkeypatch):
    monkeypatch.setattr(boot, "_POLL_S", 0)
    peeks = iter([0])  # a second peek raises StopIteration and fails the test

    def peek():
        b.blocking.set()  # the handoff, while the reader polls
        return next(peeks)
    read = _stdin(b"abc\n")
    b, _ = _boot(tmp_path, read=read, peek=peek)
    b._reader()
    assert read.sizes == [65536, 65536]
    assert b.handoff([], "")[0] == [b"abc", None]


def test_a_damaged_tools_json_is_built_past_and_written_again(tmp_path):
    path = tmp_path / boot.CACHE_FILE
    path.write_text(json.dumps({"version": boot.CACHE_VERSION, "key": "k"}), encoding="utf-8")
    cached, why = boot._load(path, "k")
    assert cached is None and why == f"boot: {path} is damaged; building first, then writing it again"
    b, out = _boot(tmp_path, cached)
    b._take(_init())
    assert out == [] and b.handoff(["2025-06-18"], "2025-06-18")[0] == [_init()]
    b.probes(1)
    _probe_answers(b, CACHED["lists"]["tools/list"]["tools"])
    assert boot._load(path, "k")[0]["lists"] == CACHED["lists"]


def test_a_malformed_line_is_held_and_the_lines_after_it_still_answered(tmp_path):
    bad = _line({"jsonrpc": "2.0", "id": 5, "method": ["x"]})
    b, out = _boot(tmp_path, CACHED, read=_stdin(b"\n".join([_init(), bad, _req(3, "ping")]) + b"\n"))
    b._reader()
    assert [m["id"] for m in out] == [1, 3] and b.notes == []
    assert b.handoff([], "")[0] == [_init(), bad, None]


def test_a_failed_answer_holds_the_line_for_the_server(tmp_path):
    def gone(data):
        raise BrokenPipeError(32, "the client is gone")
    read = _stdin(b"\n".join([_req(3, "ping"), _req(4, "tools/call")]) + b"\n")
    b, _ = _boot(tmp_path, CACHED, read=read, write=gone)
    b._reader()
    assert b.handoff([], "")[0] == [_req(3, "ping"), _req(4, "tools/call"), None]
    assert len(b.notes) == 1 and "BrokenPipeError(32, 'the client is gone')" in b.notes[0]


def test_a_failed_read_still_ends_stdin_for_the_server(tmp_path):
    chunks = [_req(4, "tools/call") + b"\n"]

    def read(n):
        if chunks:
            return chunks.pop(0)
        raise OSError(9, "bad file descriptor")
    b, _ = _boot(tmp_path, read=read)
    with pytest.raises(OSError):
        b._reader()
    assert b.handoff([], "")[0] == [_req(4, "tools/call"), None]


def test_a_failed_replace_leaves_no_tmp_file(tmp_path, monkeypatch):
    def in_use(src, dst):
        raise PermissionError(13, "in use by another start")
    monkeypatch.setattr(boot.os, "replace", in_use)
    b, _ = _boot(tmp_path)
    b.handoff(["2025-06-18"], "2025-06-18")
    b.probes(1)
    _probe_answers(b, CACHED["lists"]["tools/list"]["tools"])
    assert [p.name for p in tmp_path.iterdir()] == ["config.py"]


def test_a_file_gone_during_the_walk_leaves_the_key_as_without_it(tmp_path, monkeypatch):
    (tmp_path / "a.py").write_text("x", encoding="utf-8")
    monkeypatch.setattr(boot, "PACKAGE", tmp_path)
    monkeypatch.setattr(boot.os, "walk", lambda top: iter([(str(tmp_path), [], ["a.py", "gone.tmp"])]))
    key = boot.cache_key(["serve"], tmp_path)
    monkeypatch.setattr(boot.os, "walk", lambda top: iter([(str(tmp_path), [], ["a.py"])]))
    assert key == boot.cache_key(["serve"], tmp_path)


def _serve(tmp_path, monkeypatch, cached, lines, done):
    """one server over a fake stdin: `lines` sent at once, stdin closed once
    `done(out)` holds (or after 60 s)."""
    monkeypatch.setattr(server_mod, "_WARM", ())
    cfg, _, _ = settings.load(tmp_path)
    stdin, out = queue.Queue(), []
    b = boot.Boot(["serve"], tmp_path, cached, "key1", read=lambda n: stdin.get(),
                  write=lambda data: out.append(json.loads(data)))
    monkeypatch.setattr(boot, "BOOT", b)
    b.start_reader()
    stdin.put(b"\n".join(lines) + b"\n")

    def close_when_done():
        deadline = time.monotonic() + 60
        while not done(out) and time.monotonic() < deadline:
            time.sleep(0.05)
        stdin.put(b"")
    threading.Thread(target=close_when_done, daemon=True).start()
    asyncio.run(server_mod.serve(Runtime(cfg, tmp_path)))
    return out


def test_the_server_writes_tools_json_and_the_next_start_answers_from_it(tmp_path, monkeypatch):
    lines = [_init(), INITIALIZED, _req(2, "tools/list")]
    path = tmp_path / boot.CACHE_FILE
    out = _serve(tmp_path, monkeypatch, None, lines,
                 lambda out: path.exists() and any(m.get("id") == 2 for m in out))
    assert [m.get("id") for m in out] == [1, 2]
    cached, why = boot._load(path, "key1")
    assert why == "" and cached["lists"]["tools/list"] == out[1]["result"]
    assert cached["initialize"]["instructions"] == out[0]["result"]["instructions"]
    # the list_changed sent after a stale tools.json counts only when the capability says so
    assert out[0]["result"]["capabilities"]["tools"] == {"listChanged": True}
    # the next start: initialize and tools/list from tools.json, a call answered by the server it hands over to
    lines = [_init(), INITIALIZED, _req(2, "tools/list"), _req(3, "tools/call", {"name": "nope", "arguments": {}})]
    again = _serve(tmp_path, monkeypatch, cached, lines, lambda out: any(m.get("id") == 3 for m in out))
    assert [m.get("id") for m in again] == [1, 2, 3]
    assert again[0]["result"] == out[0]["result"] and again[1] == out[1]
    assert "nope" in json.dumps(again[2])
