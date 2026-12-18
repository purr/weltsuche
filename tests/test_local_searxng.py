"""The only listener in these tests is a temporary server on IPv4 loopback."""

import asyncio
import gzip
import json
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest

from tests.helpers import QuietBreakers, config
from weltsuche import engines, net, search, state
from weltsuche import local_searxng as local
from weltsuche.models import EngineStatus, Query


def _run(coro):
    # curl needs add_reader. Windows' default loop would create one helper thread per test.
    return asyncio.run(coro, loop_factory=asyncio.SelectorEventLoop)


async def _exchange(data, *, status=200, headers="", delay=0, timeout=3, monkeypatch=None,
                    content_type="application/json", through=None, stall=False, **options):
    seen = []
    body = data if isinstance(data, bytes) else json.dumps(data).encode()
    closed = asyncio.Event()

    async def serve(reader, writer):
        try:
            seen.append((await reader.readuntil(b"\r\n\r\n")).decode("ascii"))
            if delay:
                await asyncio.sleep(delay)
            writer.write((f"HTTP/1.1 {status} Status\r\nContent-Type: {content_type}; charset=utf-8\r\n"
                          f"Connection: close\r\n{headers}\r\n").encode() + body)
            await writer.drain()
            if stall:
                await reader.read()
        finally:
            writer.close()
            closed.set()

    async with await asyncio.start_server(serve, "127.0.0.1", 0) as listener:
        port = listener.sockets[0].getsockname()[1]
        if monkeypatch:
            # A request sent to an HTTP proxy would use an absolute URL, even on the same socket.
            monkeypatch.setenv("http_proxy", f"http://127.0.0.1:{port}")
            monkeypatch.setenv("no_proxy", "")
        if through:
            result = await through(port)
        else:
            result = await local.local_search(port, "Gärten & 風", "de", 5, timeout, **options)
        if seen:
            await asyncio.wait_for(closed.wait(), 1)
    return *result, seen


def test_json_search_uses_loopback_only_and_reports_partial_coverage(monkeypatch):
    response = {
        "answers": ["A short answer", {"answer": "Direct answer", "url": "https://example.org/answer"}],
        "results": [{"title": "Gärten", "url": "https://example.org/flowers",
                     "content": "<b>Gärten</b> &amp; flowers", "engine": "some engine"},
                    {"url": "https://example.org/flowers", "title": "Repeated"}],
        "unresponsive_engines": [["test engine", "irrelevant details"], ["other", "timeout"]],
    }
    hits, status, seen = _run(_exchange(response, monkeypatch=monkeypatch, region="at",
                                       safe_search="strict", time_range="week"))
    request, = seen
    method, path, _ = request.splitlines()[0].split()
    assert method == "GET" and path.startswith("/search?")
    assert parse_qs(urlsplit(path).query) == {"q": ["Gärten & 風"], "language": ["de-AT"], "format": ["json"],
                                             "safesearch": ["2"], "time_range": ["week"]}
    assert "host: 127.0.0.1:" in request.lower()
    assert "cookie:" not in request.lower() and "authorization:" not in request.lower()
    assert status.ok and status.engine == "searxng_local" and status.count == 2
    assert "test engine" in status.note and "other" in status.note and "irrelevant" not in status.note
    assert "A short answer" in status.raw
    assert [(h.url, h.snippet) for h in hits] == [("https://example.org/answer", "Direct answer"),
                                                ("https://example.org/flowers", "Gärten & flowers")]
    assert all(h.engines == ["searxng_local"] for h in hits)


def test_request_carries_browser_headers_and_reads_a_gzip_answer():
    body = gzip.compress(json.dumps({"results": [{"url": "https://example.org/flowers", "title": "Gärten"}]}).encode())
    hits, status, seen = _run(_exchange(body, headers=f"Content-Encoding: gzip\r\nContent-Length: {len(body)}\r\n"))
    request, = seen
    sent = {name.lower(): value.strip() for name, _, value in (line.partition(":") for line in request.splitlines()[1:])
            if value}
    # searxng's bot detection answers 429 to a request without these (limiter http_* checks)
    assert sent.get("user-agent", "").startswith("Mozilla/5.0") and "Chrome/" in sent["user-agent"]
    assert sent.get("accept-language") == net.accept_language("de")
    assert sent["accept"].startswith("text/html,")
    assert "gzip" in [e.strip() for e in sent["accept-encoding"].split(",")]
    assert status.ok and [h.url for h in hits] == ["https://example.org/flowers"]


def test_bad_result_urls_and_wrong_field_types_do_not_spoil_good_hits():
    bad = ["file:///tmp/x", "http://localhost:9000", "https://localhost./", "https://printer.local/",
           "http://127.1/", "http://127.0.0.1./", "http://%31%32%37.0.0.1/", "http://2130706433/",
           "https://10.2.3.4/", "http://[::1]/", "http://[::ffff:127.0.0.1]/", "http://intranet/",
           "http://x.onion/", "http://example.org:99999/", "http://user:pass@example.org/",
           "https://e.org/?token=z", "https://e.org/invite/short-code", "https://.example.org/", "http://example.org:/",
           "https://example.org/\n", "https://[x", "//example.org", "https://example.org/\ud800"]
    results = [{"title": "bad", "url": url} for url in bad]
    results += [None, {"url": []}, {"url": "https://example.org/wrong", "title": {}},
                {"title": "real", "url": "https://example.org/real", "content": "a" * 8000}]
    hits, status, _ = _run(_exchange({"results": results}))
    assert status.ok and status.count == 1
    assert hits[0].title == "real" and len(hits[0].snippet) == 600


@pytest.mark.parametrize("data", [b"<html>not json</html>", b"{", b'{"results": [NaN]}', [], {},
                                   {"results": "bad"}, {"results": [{"url": "http://127.0.0.1/"}]}])
def test_malformed_answers_are_not_clean_no_results(data):
    hits, status, _ = _run(_exchange(data))
    assert hits == [] and not status.ok and status.note


def test_json_output_must_be_enabled():
    hits, status, seen = _run(_exchange({"results": []}, content_type="text/html"))
    assert not hits and not status.ok and "application/json" in status.note and len(seen) == 1


def test_uppercase_scheme_and_result_limit():
    rows = [{"title": f"result {i}", "url": f"HTTPS://example.org/{i}"} for i in range(10)]
    hits, status, _ = _run(_exchange({"results": rows}))
    assert status.count == len(hits) == 5
    assert hits[0].url == "https://example.org/0"


def test_private_server_uses_shared_turns_and_rechecks_after_queueing(monkeypatch):
    class Breakers(QuietBreakers):
        queued = False

        async def reserve(self, name, gap, limit=None):
            assert name == "searxng_local:8123 searches"
            assert gap.floor == 5 and 0 < limit <= 60
            self.queued = True
            return 0

        async def status(self, name):
            return self.queued, "busy", 40

    async def unreachable(*args, **kwargs):
        pytest.fail("the server began resting during the wait")

    monkeypatch.setattr(local, "local_search", unreachable)
    b = Breakers()
    hits, status = _run(engines.run(local.NAME, None, b, None, config(LOCAL_SEARXNG_PORT=8123),
                                    "flowers", "en", "us", 4))
    assert b.queued and not hits and not status.ok and "busy" in status.note


@pytest.mark.parametrize("waiting", [search._QUEUED, search._TIMED_OUT])
def test_a_late_local_query_never_promises_a_cache_hit(monkeypatch, waiting):
    async def unfinished(started, *args, **kwargs):
        return [waiting] * len(started)

    monkeypatch.setattr(search, "_await_runs", unfinished)
    monkeypatch.setattr(search, "_flight", lambda *args: object())
    rt = SimpleNamespace(config=config(LOCAL_SEARXNG_PORT=8888), http=None, breakers=QuietBreakers(), cache=None)
    reply = _run(search.search(rt, "orchid care", engines_arg=["searxng_local"]))
    status, = reply.engines
    assert "cache" not in status.note and "searxng_local" in status.note


def test_local_filters_use_shared_validation_and_report_unsupported_fields(monkeypatch):
    sent = []

    async def query(*args, **kwargs):
        sent.append(kwargs["time_range"])
        return [], EngineStatus(engine=local.NAME, ok=True, count=0)

    monkeypatch.setattr(local, "local_search", query)
    args = (local.NAME, None, QuietBreakers(), None, config(LOCAL_SEARXNG_PORT=8123), "flowers", "en", "us", 4)
    _, status = _run(engines.run(*args, {"time": "today"}))
    assert not status.ok and "time" in status.note and not sent
    _, status = _run(engines.run(*args, {"time": "week", "price_max": 5}))
    assert status.ok and sent == ["week"] and "not used by this engine: price_max" in status.note


def test_unavailable_engines_are_not_clean_no_results():
    hits, status, _ = _run(_exchange({"results": [], "unresponsive_engines": [["example", "busy"]]}))
    assert hits == [] and not status.ok and "example" in status.note
    hits, status, _ = _run(_exchange({"results": []}))
    assert hits == [] and status.ok


@pytest.mark.parametrize("status,header,wait", [(429, "Retry-After: 34\r\n", 34), (429, "", 60),
                                                (503, "Retry-After: 999999\r\n", 86400),
                                                (503, "", None), (403, "", None)])
def test_retry_delay_is_bounded_and_only_for_applicable_responses(status, header, wait):
    hits, info, seen = _run(_exchange({"results": []}, status=status, headers=header))
    assert not hits and not info.ok and str(status) in info.note and len(seen) == 1
    assert local.retry_after(info) == wait
    assert local.rate_limited(info) == (status == 429)
    assert "_wait" not in info.model_dump()


@pytest.mark.parametrize("status", [429, 503])
@pytest.mark.parametrize("oversized", [False, True])
def test_retry_delay_survives_an_unreadable_body(status, oversized):
    body = gzip.compress(b'{"results":[],"padding":"' + b"x" * 1_002_000 + b'"}') if oversized else b"malformed"
    headers = f"Retry-After: 34\r\nContent-Encoding: gzip\r\nContent-Length: {len(body)}\r\n"
    hits, info, _ = _run(_exchange(body, status=status, headers=headers))
    assert not hits and not info.ok
    assert local.retry_after(info) == 34 and local.rate_limited(info) == (status == 429)


@pytest.mark.parametrize("status", [429, 503])
def test_retry_delay_survives_a_stalled_body(status):
    headers = "Retry-After: 34\r\nContent-Length: 5\r\n"
    hits, info, _ = _run(_exchange(b"x", status=status, headers=headers, stall=True, timeout=.5))
    assert not hits and local.retry_after(info) == 34 and local.rate_limited(info) == (status == 429)


def test_retry_delay_accepts_an_http_date(monkeypatch):
    monkeypatch.setattr(local.net.time, "time", lambda: 1704067200)
    _, info, _ = _run(_exchange({}, status=429, headers="Retry-After: Mon, 01 Jan 2024 00:01:30 GMT\r\n"))
    assert local.retry_after(info) == 90


def test_cancellation_reaches_the_caller(monkeypatch):
    async def cancel(*args, **kwargs):
        raise asyncio.CancelledError

    monkeypatch.setattr(local.AsyncSession, "get", cancel)
    with pytest.raises(asyncio.CancelledError):
        _run(local.local_search(8123, "keyword", "en", 3, 5))


def test_redirect_is_never_followed():
    hits, status, seen = _run(_exchange({}, status=302, headers="Location: /other\r\nSet-Cookie: x=1\r\n"))
    assert not hits and not status.ok and "302" in status.note and len(seen) == 1


def test_limit_is_enforced_without_content_length(monkeypatch):
    monkeypatch.setattr(local, "MAX_BYTES", 512)
    hits, status, _ = _run(_exchange({"results": [], "padding": "x" * 3000}))
    assert not hits and not status.ok and "large" in status.note


def test_slow_listener_times_out():
    hits, status, _ = _run(_exchange({}, delay=.2, timeout=.08))
    assert not hits and not status.ok and "timed out" in status.note


@pytest.mark.parametrize("port", [None, True, 0, -1, 65536, "8080", "8080/x"])
def test_missing_or_invalid_port_never_opens_a_socket(port, monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("request made without a valid port")

    monkeypatch.setattr(local, "AsyncSession", forbidden)
    hits, status = _run(local.local_search(port, "query", "en", 3, 1))
    assert not hits and not status.ok and "port" in status.note


def test_missing_server_does_not_expose_request_values(monkeypatch):
    async def refused(*args, **kwargs):
        raise local.RequestException("private query text")

    monkeypatch.setattr(local.AsyncSession, "get", refused)
    hits, status = _run(local.local_search(8123, "private query text", "en", 3, 1))
    assert not hits and not status.ok and "unavailable" in status.note and "private" not in status.note


@pytest.mark.parametrize("enabled,explicit", [(False, True), (True, True), (False, False), (True, False)])
def test_provider_selection_and_shared_breaker(monkeypatch, enabled, explicit):
    public = []
    run_engine = engines.run
    breakers = QuietBreakers()

    async def offline(name, *args):
        if name == local.NAME:
            return await run_engine(name, *args)
        public.append(name)
        return [], EngineStatus(engine=name, ok=True, count=0)

    async def through(port):
        cfg = config(LOCAL_SEARXNG_PORT=port if enabled else 0, ENGINES_BY_LANG={"*": ["google"]},
                     ENGINE_SETS={"deep": {"*": ["google", local.NAME]}}, SEARCH_ESCALATION=["deep"])
        rt = SimpleNamespace(config=cfg, cache=None, http=None, breakers=breakers, corpus=SimpleNamespace(sources=[]))
        q = Query(query="Gärten", lang="de", region="at", time="week", sites=["example.org"],
                  engines=[local.NAME] if explicit else None)
        reply, = await search.search_many(rt, [q])
        return reply, port

    monkeypatch.setattr(engines, "run", offline)
    data = {"results": [{"url": "https://example.net/wrong", "title": "wrong site"},
                        {"url": "https://example.org/hit", "title": "right site"}]}
    reply, port, seen = _run(_exchange(data, through=through, status=429 if explicit else 200,
                                       headers="Retry-After: 34\r\n" if explicit else ""))
    assert len(seen) == int(enabled)
    assert ("google" in public) == (not explicit)
    if enabled:
        params = parse_qs(urlsplit(seen[0].split()[1]).query)
        assert params["language"] == ["de-AT"] and params["time_range"] == ["week"]
    if explicit:
        assert not public
        # an empty search of an explicit engine keeps its leads, as for every other engine
        assert [(c.tool, c.args.get("site")) for c in reply.next] == [
            ("site_search", "example.org"), ("search", None), ("search", None), ("search", None)]
        assert [(s.engine, s.ok) for s in reply.engines] == [(local.NAME, False)]
        if enabled:
            assert breakers.opened == [(f"{local.NAME}:{port}", 34, state.RATE_LIMITED + reply.engines[0].note)]
        else:
            assert "port" in reply.engines[0].note
    else:
        assert [h.url for h in reply.results] == (["https://example.org/hit"] if enabled else [])
        assert any(s.engine == local.NAME for s in reply.engines) == enabled


@pytest.mark.parametrize("enabled", [True, False])
def test_custom_deep_set_with_local_member(monkeypatch, enabled):
    run_engine = engines.run

    async def offline(name, *args):
        if name == local.NAME:
            return await run_engine(name, *args)
        return [], EngineStatus(engine=name, ok=False, count=0, note="unavailable")

    async def through(port):
        cfg = config(LOCAL_SEARXNG_PORT=port if enabled else 0, SEARCH_ESCALATION=["deep"],
                     ENGINE_SETS={"deep": {"*": ["google", local.NAME]}})
        rt = SimpleNamespace(config=cfg, cache=None, http=None, breakers=QuietBreakers())
        reply, = await search.search_many(rt, [Query(query="example", engines=["google"])])
        return reply, port

    monkeypatch.setattr(engines, "run", offline)
    data = {"results": [{"url": "https://example.org/hit", "title": "example"}]}
    reply, _, seen = _run(_exchange(data, through=through))
    assert len(seen) == int(enabled)
    assert "internal error" not in reply.summary and "KeyError" not in reply.summary
    assert [h.url for h in reply.results] == (["https://example.org/hit"] if enabled else [])
