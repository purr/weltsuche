"""inspect (weltsuche/inspect_tool.py): the page's xhr and fetch calls, with
replays that hold no cookie or token value. the browser test serves its
pages from a server on 127.0.0.1 that firefox never connects to: the route
answers a made-up public host by asking that server from python, as
test_browser's lan test answers its hosts from the route. the script scan
(weltsuche/scriptscan.py) reads trimmed captures of playwright.dev,
typesense.org/docs, www.galaxus.de and pymeilisearch.docs.ansys.com
(2026-11-29) under tests/pages/, their search keys made up."""

import asyncio
import collections
import json
import os
import re
import threading
import time
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest

from tests.helpers import PAGES, config, quick, rendered
from weltsuche import browser, inspect_tool, net, scriptscan, settings
from weltsuche import fetch as fetch_mod
from weltsuche import request as rq
from weltsuche.models import FetchReply

CSRF = "abcdef1234567890"


TOKEN = "tok0123456789abcdef"


SESSION_TOKEN = "zzzzzzzzzzzzzzzz"


PAGE = f"""<html><head><title>app</title></head><body><p>app</p><script>
document.cookie = "csrftoken={CSRF}; path=/";
fetch("/api/items?q=x&token={TOKEN}", {{headers: {{"X-CSRF-Token": "{CSRF}", "X-App-Id": "123",
                                               "Accept": "application/json"}}}})
  .then(r => r.json()).then(() => {{
    const x = new XMLHttpRequest();
    x.open("POST", "/api/search");
    x.setRequestHeader("Content-Type", "application/json");
    x.send(JSON.stringify({{q: "x", session_token: "{SESSION_TOKEN}"}}));
  }});
fetch("/static/other.txt");
</script></body></html>"""


# a search box shown only once its button is pressed (as algolia docsearch's is),
# whose Enter asks the site's search api
FIND_PAGE = """<html><head><title>find</title></head><body>
<button aria-label="Search" onclick="document.getElementById('q').hidden = false">?</button>
<input type="search" id="q" hidden>
<script>
document.getElementById("q").addEventListener("keydown", e => {
  if (e.key === "Enter") fetch("/api/find?q=" + encodeURIComponent(e.target.value));
});
</script></body></html>"""


class _App(ThreadingHTTPServer):
    def __init__(self):
        self.seen = []
        server = self

        class Handler(BaseHTTPRequestHandler):
            def _answer(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b""
                server.seen.append((self.command, self.path, dict(self.headers), body))
                path = urlsplit(self.path).path
                if path == "/":
                    ctype, out = "text/html; charset=utf-8", PAGE.encode()
                elif path == "/api/items":
                    ctype, out = "application/json", json.dumps({"items": [{"id": 1}, {"id": 2}], "total": 2}).encode()
                elif path == "/api/search":
                    ctype, out = "application/json", b'{"hits":[],"page":0}'
                elif path == "/find":
                    ctype, out = "text/html; charset=utf-8", FIND_PAGE.encode()
                elif path == "/api/find":
                    ctype, out = "application/json", b'{"found":["a"]}'
                else:
                    ctype, out = "text/plain", b"other"
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(out)))
                self.end_headers()
                self.wfile.write(out)

            do_GET = do_POST = _answer

            def log_message(self, *a):
                pass

        super().__init__(("127.0.0.1", 0), Handler)


def _ask(base, request):
    req = urllib.request.Request(base + urlsplit(request.url).path + (f"?{urlsplit(request.url).query}"
                                                                       if urlsplit(request.url).query else ""),
                                 data=request.post_data_buffer, method=request.method,
                                 headers={k: v for k, v in request.headers.items() if k.lower() != "host"})
    with urllib.request.urlopen(req, timeout=10) as resp:
        return dict(status=resp.status, headers={"Content-Type": resp.headers["Content-Type"]}, body=resp.read())


@pytest.mark.skipif(not browser._installed(), reason="the camoufox browser is not downloaded")
def test_inspect_lists_the_calls_with_replays_that_hold_no_secret(tmp_path, monkeypatch):
    # camoufox's gpu probe starts a firefox of its own first (about 25 s); none here
    monkeypatch.setattr(pytest.importorskip("camoufox.utils"), "host_gpu", lambda *a, **kw: None)
    app = _App()
    threading.Thread(target=app.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{app.server_address[1]}"
    real_vet, real_guard = net.vet_url, browser._guard_request

    async def vet_url(url):
        if urlsplit(url).hostname == "app.example":
            return "app.example", 80, ["93.184.216.34"]
        return await real_vet(url)

    async def guard_request(guard, route):
        # the guard judges the request first, as for any page; then the made-up
        # host is answered from the local server instead of the network
        if urlsplit(route.request.url).hostname != "app.example":
            return await real_guard(guard, route)
        assert await browser._verdict(guard, route.request.url) == ""
        await route.fulfill(**await asyncio.to_thread(_ask, base, route.request))

    monkeypatch.setattr(net, "vet_url", vet_url)
    monkeypatch.setattr(browser, "_guard_request", guard_request)
    # the product's guards, past which a loaded machine failed this test
    # (browser.READ_S at 10 s, FETCH_DEADLINE_S at 120 s, review 2026-11-27);
    # it checks the calls and their replays, not the guards
    monkeypatch.setattr(browser, "READ_S", 60)
    monkeypatch.setattr(inspect_tool, "READ_S", 30.0)
    cfg = config(BROWSER_WAIT_S=1, FETCH_DEADLINE_S=600)
    rt = SimpleNamespace(config=cfg, http=net.Http(cfg, None, tmp_path / "cookies"))

    async def scenario():
        try:
            first = await inspect_tool.inspect(rt, "http://app.example/", wait_s=5, match=r"/api/")
            seen, held = list(app.seen), dict(rq._state(rt).withheld)
            # one browser for both pages: a camoufox start costs 10 to 25 s
            found = await inspect_tool.inspect(rt, "http://app.example/find", wait_s=1, search="hello world",
                                               wait_for=r"/api/find")
            return first, seen, held, found
        finally:
            await browser.close()

    try:
        reply, seen, held, found = asyncio.run(scenario())
    finally:
        app.shutdown()
    assert reply.error == "", reply
    assert (reply.status, reply.title, reply.seen, reply.matched) == (200, "app", 3, 2)
    items, search = reply.calls
    assert (items.n, items.type, items.method, items.status, items.content_type) == (1, "fetch", "GET", 200,
                                                                                     "application/json")
    assert items.url == "http://app.example/api/items?q=x&token=…"
    assert items.json_keys == ["items", "total"] and items.size == len('{"items": [{"id": 1}, {"id": 2}], "total": 2}')
    assert items.cookies_sent == ["csrftoken"]
    assert items.replay["url"] == "http://app.example/api/items?q=x&token={withheld:query.token}"
    headers = {k.lower(): v for k, v in items.replay["headers"].items()}
    assert headers["x-csrf-token"] == "{cookie:csrftoken}" and headers["x-app-id"] == "123"
    assert "cookie" not in headers and "host" not in headers
    assert (items.replay["session"], items.replay["profile"]) == ("inspect-app.example", "firefox")
    assert "query parameter token: value withheld; the replay sends it as {withheld:query.token}" in items.withheld

    assert (search.n, search.type, search.method) == (2, "xhr", "POST")
    assert search.replay["method"] == "POST"
    assert search.replay["json_body"] == {"q": "x", "session_token": "{withheld:json.session_token}"}
    assert search.json_keys == ["hits", "page"]

    text = reply.model_dump_json()
    for secret in (CSRF, TOKEN, SESSION_TOKEN):
        assert secret not in text
    # the values are kept for the replays of this session to this origin alone
    assert held == {("inspect-app.example", "http://app.example"): {"query.token": TOKEN,
                                                                    "json.session_token": SESSION_TOKEN}}
    # the replay session's jar holds the cookie the replay names
    assert reply.cookies_imported == 1
    jar = rt.http.session(rt.http.session_name(rq.jar_name("inspect-app.example"), "firefox")).cookies.jar
    assert [(c.name, c.value) for c in jar] == [("csrftoken", CSRF)]
    # the calls really went out: the local server answered them through the route
    assert sorted(p for _, p, _, _ in seen) == ["/", "/api/items?q=x&token=" + TOKEN, "/api/search",
                                                "/static/other.txt"]
    # the capture keeps them, with the bodies the browser read
    log = json.loads((Path(reply.capture_dir) / "capture.har").read_text(encoding="utf-8"))["log"]
    assert [e["request"]["url"] for e in log["entries"]] == [f"http://app.example/api/items?q=x&token={TOKEN}",
                                                             "http://app.example/api/search"]
    assert log["entries"][1]["response"]["content"]["text"] == '{"hits":[],"page":0}'

    # search: the hidden box is shown by its button, the words typed, Enter pressed, the api answered
    assert found.error == "", found
    assert [c.url for c in found.calls] == ["http://app.example/api/find?q=hello%20world"]
    assert "search: typed 'hello world' into its searchbox, behind its search button and pressed Enter" in found.notes
    assert "wait_for '/api/find': http://app.example/api/find?q=hello%20world answered" in found.notes


def _rt(tmp_path):
    # the capture store lives beside the cookie folder: a relative one wrote captures into the checkout
    return SimpleNamespace(config=config(), http=SimpleNamespace(cookie_dir=tmp_path / "cookies"))


def test_onion_loopback_and_bad_match_are_refused_before_the_browser(tmp_path, monkeypatch):
    async def no_render(*a, **kw):
        raise AssertionError("the browser was asked")

    monkeypatch.setattr(browser, "render", no_render)
    onion = asyncio.run(inspect_tool.inspect(_rt(tmp_path), "http://" + "a" * 56 + ".onion/"))
    assert onion.error.startswith("refused: an onion address is read through tor only")
    bad = asyncio.run(inspect_tool.inspect(_rt(tmp_path), "https://e.org/", match="(unclosed"))
    assert bad.error.startswith("not opened: match '(unclosed' is no regex")
    bad = asyncio.run(inspect_tool.inspect(_rt(tmp_path), "https://e.org/", wait_for="api["))
    assert bad.error.startswith("not opened: wait_for 'api[' is no regex")
    long = asyncio.run(inspect_tool.inspect(_rt(tmp_path), "https://e.org/", search="w " * 101))
    assert long.error == "not opened: search is 201 characters; at most 200"
    ftp = asyncio.run(inspect_tool.inspect(_rt(tmp_path), "ftp://e.org/"))
    assert ftp.error.startswith("refused: only http and https")
    none = asyncio.run(inspect_tool.inspect(_rt(tmp_path)))
    assert none.error == "not opened: give url (the page to open) or capture (an earlier capture to read back)"
    assert not (tmp_path / "captures").exists()


def test_a_private_address_is_refused_by_the_browser_route(tmp_path):
    reply = asyncio.run(inspect_tool.inspect(_rt(tmp_path), "http://127.0.0.1:8080/admin"))
    assert reply.error.startswith("refused: ") and "loopback" in reply.error


def test_a_browser_failure_is_named(tmp_path, monkeypatch):
    async def fails(*a, **kw):
        raise browser.BrowserError("the camoufox browser is not downloaded")

    monkeypatch.setattr(browser, "render", fails)
    reply = asyncio.run(inspect_tool.inspect(_rt(tmp_path), "https://e.org/app?session=abcdefghijklmnop"))
    assert reply.error == "browser: the camoufox browser is not downloaded"
    assert any("opened in the browser only" in n for n in reply.notes)


def _entry(url, headers, body=None, answer=b"", ctype=""):
    request = SimpleNamespace(resource_type="fetch", method="POST" if body else "GET", url=url)
    entry = inspect_tool._Entry(request)
    entry.headers, entry.body, entry.answer, entry.content_type = headers, body, answer, ctype
    entry.status = 200
    return entry


def test_credentials_are_withheld_and_cookie_values_become_refs():
    entry = _entry("https://api.e.org/v1/q?country_code=de&sig=0123456789abcdef&page=2",
                   {"authorization": "Bearer abc", "cookie": "sid=s3ss10nvalue99; lang=de",
                    "x-session-hash": "Hash s3ss10nvalue99", "x-trace": JWT, "x-requested-with": "XMLHttpRequest",
                    "accept-language": "de", "content-type": "application/x-www-form-urlencoded"},
                   body="q=x&password=hunter2hunter2", answer=b'[1,2,3]', ctype="application/json")
    vault = inspect_tool._Vault()
    call = inspect_tool._call(1, entry, [], "inspect-e.org", "Mozilla/5.0 x", vault)
    assert call.url == "https://api.e.org/v1/q?country_code=de&sig=…&page=2"
    assert call.replay["url"] == "https://api.e.org/v1/q?country_code=de&sig={withheld:query.sig}&page=2"
    assert call.replay["headers"] == {"authorization": "{withheld:header.authorization}",
                                      "x-session-hash": "Hash {cookie:sid}", "x-trace": "{withheld:header.x-trace}",
                                      "x-requested-with": "XMLHttpRequest",
                                      "content-type": "application/x-www-form-urlencoded",
                                      "User-Agent": "Mozilla/5.0 x"}
    assert call.request_headers["authorization"] == call.request_headers["x-trace"] == "<withheld>"
    assert call.replay["body"] == "q=x&password={withheld:form.password}"
    assert call.request_body == "q=x&password=%3Cwithheld%3E"
    assert vault.values == {"query.sig": "0123456789abcdef", "header.authorization": "Bearer abc",
                            "header.x-trace": JWT, "form.password": "hunter2hunter2"}
    assert call.cookies_sent == ["sid", "lang"] and call.json_keys == ["[3 items]"]
    text = call.model_dump_json()
    for secret in ("Bearer abc", "s3ss10nvalue99", JWT, "hunter2", "0123456789abcdef"):
        assert secret not in text


def test_the_tool_passes_its_arguments_and_marks_the_reply_untrusted(tmp_path, monkeypatch):
    from weltsuche.runtime import Runtime
    from weltsuche.server import build

    async def echo(rt, url, **kw):
        return inspect_tool.InspectReply(url=url, notes=[json.dumps(kw, sort_keys=True)])

    monkeypatch.setattr(inspect_tool, "inspect", echo)
    cfg, _, _ = settings.load(tmp_path)
    mcp = build(Runtime(cfg, tmp_path))
    got = json.loads(asyncio.run(mcp.call_tool("inspect", {"url": "https://e.org/", "match": "api"}))[0].text)
    assert got["untrusted"] and got["url"] == "https://e.org/"
    assert json.loads(got["notes"][0]) == {"capture": None, "match": "api", "max_calls": 20, "page_fetch": None,
                                           "part": None, "scripts": False, "search": None, "wait_for": None, "wait_s": 6.0}


def test_a_json_body_sent_as_a_form_type_goes_as_it_was_sent():
    # algolia's client posts json as x-www-form-urlencoded (no cors preflight);
    # re-encoding it as a form sent "%7B%22query..." and algolia answered 400 (live 2026-11-25)
    body = '{"query": "playwright", "page": 0}'
    entry = _entry("https://x-dsn.algolia.net/1/indexes/Item/query", {"content-type": "application/x-www-form-urlencoded"},
                   body=body)
    assert inspect_tool._call(1, entry, [], "s", "", inspect_tool._Vault()).replay["body"] == body
    form = _entry("https://e.org/login", {"content-type": "application/x-www-form-urlencoded"},
                  body="user=a+b&csrf_token=0123456789abcdef&next=%2Fhome")
    assert inspect_tool._call(1, form, [], "s", "", inspect_tool._Vault()).replay["body"] == \
        "user=a+b&csrf_token={withheld:form.csrf_token}&next=%2Fhome"


JWT = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.c2lnbmF0dXJl"


def test_an_answer_that_carries_a_token_or_a_cookie_value_shows_neither():
    entry = _entry("https://e.org/api/session", {"cookie": "sid=SidCookieValue123"},
                   answer=json.dumps({"access_token": JWT, "csrf": "SidCookieValue123", "user": "alice"}).encode(),
                   ctype="application/json")
    vault = inspect_tool._Vault()
    call = inspect_tool._call(1, entry, [], "s", "", vault)
    assert call.json_keys == ["access_token", "csrf", "user"]
    assert call.json_excerpt == '{"access_token":"<withheld>","csrf":"<withheld>","user":"alice"}'
    # what an answer carries is kept for no replay
    assert vault.values == {}


def test_a_cookie_value_a_script_carries_to_another_host_is_withheld():
    # the jar fills {cookie:sess} for site.example's hosts only, so it is a withheld value here
    cookies = [{"name": "sess", "value": "SiteSessionValue42", "domain": ".site.example", "secure": True}]
    entry = _entry("https://api.other.example/v1/track?vid=SiteSessionValue42",
                   {"x-visitor": "SiteSessionValue42", "content-type": "application/json"},
                   body=json.dumps({"visitor": "SiteSessionValue42", "page": "/"}))
    vault = inspect_tool._Vault()
    call = inspect_tool._call(1, entry, cookies, "s", "", vault)
    assert call.url == "https://api.other.example/v1/track?vid=…"
    assert call.request_headers["x-visitor"] == "<withheld>"
    assert call.replay["url"] == "https://api.other.example/v1/track?vid={withheld:query.vid}"
    assert call.replay["headers"]["x-visitor"] == "{withheld:query.vid}"
    assert call.replay["json_body"] == {"visitor": "{withheld:query.vid}", "page": "/"}
    assert vault.values == {"query.vid": "SiteSessionValue42"}
    assert "SiteSessionValue42" not in call.model_dump_json()


def test_an_authorization_header_is_withheld_whole_with_a_cookie_value_in_it():
    entry = _entry("https://e.org/api", {"authorization": f"Bearer {JWT}; sid=s3ss10nvalue99",
                                         "cookie": "sid=s3ss10nvalue99", "x-csrf-token": "s3ss10nvalue99",
                                         "x-session-hash": "Hash s3ss10nvalue99"})
    call = inspect_tool._call(1, entry, [], "s", "", inspect_tool._Vault())
    assert call.request_headers["authorization"] == "<withheld>"
    assert call.replay["headers"] == {"authorization": "{withheld:header.authorization}",
                                      "x-csrf-token": "{cookie:sid}", "x-session-hash": "Hash {cookie:sid}"}
    assert JWT not in call.model_dump_json()


def test_a_multipart_field_named_like_a_secret_is_withheld():
    body = ('--XyZ\r\nContent-Disposition: form-data; name="user"\r\n\r\nalice\r\n'
            '--XyZ\r\nContent-Disposition: form-data; name="password"\r\n\r\nhunter2hunter2\r\n--XyZ--\r\n')
    entry = _entry("https://e.org/login", {"content-type": "multipart/form-data; boundary=XyZ"}, body=body)
    vault = inspect_tool._Vault()
    call = inspect_tool._call(1, entry, [], "s", "", vault)
    assert call.replay["body"] == body.replace("hunter2hunter2", "{withheld:form.password}")
    assert call.request_body == body.replace("hunter2hunter2", "<withheld>")
    assert "form field password: value withheld; the replay sends it as {withheld:form.password}" in call.withheld
    assert vault.values == {"form.password": "hunter2hunter2"}


def test_a_referer_and_the_final_url_show_no_secret_parameter(tmp_path, monkeypatch):
    entry = _entry("https://e.org/api", {"referer": "https://e.org/cb?session_token=abcdef1234567890&step=2"})
    call = inspect_tool._call(1, entry, [], "s", "", inspect_tool._Vault())
    assert call.request_headers["referer"] == "https://e.org/cb?session_token=…&step=2"
    assert call.replay["headers"]["referer"] == ("https://e.org/cb?session_token={withheld:referer.session_token}"
                                                 "&step=2")

    async def render(rt, url, budget_s=None, tap=None):
        return rendered(url=url, final_url=f"https://e.org/cb?session_token=abcdef1234567890&step=2#id_token={JWT}")

    monkeypatch.setattr(browser, "render", render)
    reply = asyncio.run(inspect_tool.inspect(_rt(tmp_path), "https://e.org/app"))
    assert reply.final_url == "https://e.org/cb?session_token=…&step=2" and not reply.error


def test_json_nested_deeper_than_a_walk_goes_is_neither_shown_nor_replayed():
    # json deeper than a reply can carry (pydantic's serializer stops near 98 levels)
    deep = "[" * 120 + '"' + JWT + '"' + "]" * 120
    entry = _entry("https://e.org/api", {"content-type": "application/json"}, body=deep, answer=deep.encode(),
                   ctype="application/json")
    call = inspect_tool._call(1, entry, [], "s", "", inspect_tool._Vault())
    assert (call.request_body, call.json_keys, call.json_excerpt) == ("(a body nested too deep to look through)",
                                                                      ["[1 items]"], "")
    assert "body" not in call.replay and "json_body" not in call.replay and JWT not in call.model_dump_json()
    assert call.withheld == ["request body: nested too deep to look through for secrets; not shown and not in the "
                             "replay", "json answer: nested too deep to look through for secrets; no excerpt"]
    # past python's json reader (100,000 levels) the body is read as text, its token taken out
    deeper = "[" * 100_000 + '"' + JWT + '"' + "]" * 100_000
    entry = _entry("https://e.org/api", {"content-type": "application/json"}, body=deeper)
    call = inspect_tool._call(1, entry, [], "s", "", inspect_tool._Vault())
    assert "body" not in call.replay and JWT not in call.model_dump_json()
    assert call.withheld == ["request body: a cookie's value or a token in it is withheld",
                             "request body: 200,029 characters, past 20,000; not in the replay"]


def test_a_body_past_the_replay_limit_names_no_value_the_replay_would_send():
    body = json.dumps({"q": "x" * 21_000, "session_token": SESSION_TOKEN})
    entry = _entry("https://e.org/api", {"content-type": "application/json"}, body=body)
    call = inspect_tool._call(1, entry, [], "s", "", inspect_tool._Vault())
    assert "json_body" not in call.replay and "body" not in call.replay
    assert call.withheld == ["json body field session_token: value withheld",
                             "request body: 21,056 characters, past 20,000; not in the replay"]


# -- the tap offline: a page that plays its events; the capture store ------------------

class _Response:
    def __init__(self, url, status=200, ctype="application/json", answer=b"{}", extra=()):
        self.url, self.status = url, status
        self.headers = {"content-type": ctype, "content-length": str(len(answer))}
        self._array = [{"name": "Content-Type", "value": ctype}, *({"name": k, "value": v} for k, v in extra)]
        self._answer = answer

    async def headers_array(self):
        return self._array

    async def body(self):
        return self._answer


class _Request:
    def __init__(self, url, method="GET", headers=None, body=None, answer=b"{}", ctype="application/json", extra=(),
                 kind="fetch"):
        self.url, self.method, self.resource_type = url, method, kind
        self.post_data, self.failure = body, None
        self.timing = {"startTime": 1764340000000.0, "requestStart": 1.5, "responseStart": 21.5, "responseEnd": 25.0}
        self._headers = dict(headers or {})
        self._response = _Response(url, 200, ctype, answer, extra)

    async def all_headers(self):
        return dict(self._headers)

    async def response(self):
        return self._response


class _Events:
    def __init__(self, url=""):
        self.url = url
        self.handlers = collections.defaultdict(list)

    def on(self, event, handler):
        self.handlers[event].append(handler)

    def emit(self, event, arg):
        for handler in self.handlers[event]:
            handler(arg)


class _Page(_Events):
    def __init__(self, url, cookies):
        super().__init__(url)
        self._cookies = cookies
        self.context = SimpleNamespace(cookies=self._context_cookies)

    async def _context_cookies(self):
        return list(self._cookies)

    async def title(self):
        return "app"

    async def wait_for_load_state(self, *a, **kw):
        return None


UA = "Mozilla/5.0 (test) Firefox/140.0"


def _played(requests=(), sockets=(), cookies=(), late=(), html=""):
    """browser.render as a page that plays its events to the tap: each
    request sent, answered and finished, each socket's frames, each late
    response after its delay, then the watch; `html` its rendered dom."""
    async def render(rt, url, budget_s=None, tap=None):
        page = _Page(url, list(cookies))
        tap.attach(page)
        for request in requests:
            page.emit("request", request)
            page.emit("response", request._response)
            page.emit("requestfinished", request)
        for socket_url, frames in sockets:
            ws = _Events(socket_url)
            page.emit("websocket", ws)
            for kind, payload in frames:
                ws.emit(kind, payload)
        for delay, response in late:
            asyncio.get_running_loop().call_later(delay, page.emit, "response", response)
        await tap.linger(page, time.monotonic() + 30)
        return rendered(url=url, final_url=url, user_agent=UA, html=html)
    return render


@pytest.fixture
def quick_watch(monkeypatch):
    # the watch's pauses, not what it watches
    monkeypatch.setattr(inspect_tool, "QUIET_S", 0.05)
    monkeypatch.setattr(inspect_tool, "POLL_S", 0.01)


def _store_rt(tmp_path):
    cfg = config(FETCH_DEADLINE_S=60)
    return SimpleNamespace(config=cfg, http=net.Http(cfg, None, tmp_path / "cookies"))


SID = "SidValue0123456789"
COOKIES = [
    {"name": "sid", "value": SID, "domain": ".app.example", "path": "/", "expires": -1, "httpOnly": True,
     "secure": True, "sameSite": "Lax"},
    {"name": "lang", "value": "de", "domain": "app.example", "path": "/", "expires": 1893456000, "httpOnly": False,
     "secure": False},
    {"name": "track", "value": "TrackerValue0123", "domain": ".ads.example", "path": "/", "expires": 1893456000},
    # set for every site under .example: neither the jar nor cookies.txt takes it
    {"name": "wide", "value": "SuffixWide012345", "domain": ".example", "path": "/", "expires": 1893456000},
]


def _api_calls():
    items = _Request(f"https://app.example/api/items?q=x&token={TOKEN}",
                     headers={"accept": "application/json", "cookie": f"sid={SID}; lang=de",
                              "authorization": f"Bearer {JWT}"},
                     answer=json.dumps({"items": [1, 2], "access_token": JWT}).encode(),
                     extra=[("Set-Cookie", "seen=1; Path=/"), ("X-Request-Id", "r-1")])
    search = _Request("https://app.example/api/search", method="POST", headers={"content-type": "application/json"},
                      body=json.dumps({"q": "x", "session_token": SESSION_TOKEN}), answer=b'{"hits":[]}', kind="xhr")
    return [items, search]


def _har_is_valid(log):
    # the fields har 1.2 requires of a log and of each entry
    assert log["version"] == "1.2" and {"name", "version"} <= set(log["creator"]) and log["pages"][0]["id"] == "page_1"
    for e in log["entries"]:
        assert {"startedDateTime", "time", "request", "response", "cache", "timings"} <= set(e)
        assert {"method", "url", "httpVersion", "cookies", "headers", "queryString", "headersSize", "bodySize"} <= \
            set(e["request"])
        assert {"status", "statusText", "httpVersion", "cookies", "headers", "content", "redirectURL", "headersSize",
                "bodySize"} <= set(e["response"])
        assert {"size", "mimeType"} <= set(e["response"]["content"])
        assert all(e["timings"][k] >= 0 for k in ("send", "wait", "receive"))


def _inspect(rt, *args, **kw):
    return asyncio.run(inspect_tool.inspect(rt, *args, **kw))


def test_a_capture_keeps_its_calls_a_har_the_sites_cookies_and_the_user_agent(tmp_path, monkeypatch, quick_watch):
    monkeypatch.setattr(browser, "render", _played(_api_calls(), cookies=COOKIES))
    rt = _store_rt(tmp_path)
    reply = _inspect(rt, "https://app.example/", wait_s=1)
    assert reply.error == "" and [c.url for c in reply.calls] == ["https://app.example/api/items?q=x&token=…",
                                                                  "https://app.example/api/search"]
    assert re.fullmatch(r"c[0-9a-f]{8}", reply.capture)
    folder = Path(reply.capture_dir)
    assert folder == tmp_path / "captures" / reply.capture
    assert sorted(p.name for p in folder.iterdir()) == ["capture.har", "capture.json", "cookies.txt", "user-agent.txt"]
    assert any(n.startswith(f"capture {reply.capture} is kept in capture_dir: capture.har (har 1.2)") for n in reply.notes)
    log = json.loads((folder / "capture.har").read_text(encoding="utf-8"))["log"]
    _har_is_valid(log)
    items, search = log["entries"]
    # the har holds what the browser sent and got, as a browser's export with sensitive data does
    assert items["request"]["url"] == f"https://app.example/api/items?q=x&token={TOKEN}"
    assert {"name": "authorization", "value": f"Bearer {JWT}"} in items["request"]["headers"]
    assert items["request"]["cookies"] == [{"name": "sid", "value": SID}, {"name": "lang", "value": "de"}]
    assert items["request"]["queryString"] == [{"name": "q", "value": "x"}, {"name": "token", "value": TOKEN}]
    assert items["response"]["content"]["text"] == json.dumps({"items": [1, 2], "access_token": JWT})
    assert items["response"]["cookies"] == [{"name": "seen", "value": "1"}]
    assert items["timings"] == {"send": 0.0, "wait": 20.0, "receive": 3.5}
    assert items["startedDateTime"] == "2025-11-28T14:26:40.000Z" and items["_resourceType"] == "fetch"
    assert search["request"]["postData"] == {"mimeType": "application/json",
                                             "text": json.dumps({"q": "x", "session_token": SESSION_TOKEN})}
    # the site's cookies alone, netscape's way: a domain cookie with TRUE, httponly marked, a session cookie at 0
    assert (folder / "cookies.txt").read_text(encoding="utf-8").splitlines() == [
        "# Netscape HTTP Cookie File", "# the browser's cookies for app.example", "",
        f"#HttpOnly_.app.example\tTRUE\t/\tTRUE\t0\tsid\t{SID}", "app.example\tFALSE\t/\tFALSE\t1893456000\tlang\tde"]
    assert (folder / "user-agent.txt").read_text(encoding="utf-8") == UA + "\n"
    meta = json.loads((folder / "capture.json").read_text(encoding="utf-8"))
    assert (meta["session"], meta["user_agent"], len(meta["calls"])) == ("inspect-app.example", UA, 2)
    # the replay jar takes the site's cookies, not the one set for all of .example
    jar = rt.http.session(rt.http.session_name(rq.jar_name("inspect-app.example"), "firefox")).cookies.jar
    assert reply.cookies_imported == 2 and sorted(c.name for c in jar) == ["lang", "sid"]
    text = reply.model_dump_json()
    for secret in (TOKEN, JWT, SESSION_TOKEN, SID):
        assert secret not in text


def test_a_capture_keeps_bodies_within_their_bounds(tmp_path, monkeypatch, quick_watch):
    monkeypatch.setattr(inspect_tool, "ENTRY_BODY_MAX", 100)
    monkeypatch.setattr(inspect_tool, "CAPTURE_BYTES_MAX", 150)
    calls = [_Request("https://app.example/a", answer=b'{"a":"' + b"x" * 80 + b'"}'),
             _Request("https://app.example/b", answer=b"y" * 101, ctype="text/plain"),
             _Request("https://app.example/c", answer=b'{"c":"' + b"z" * 70 + b'"}')]
    monkeypatch.setattr(browser, "render", _played(calls))
    reply = _inspect(_store_rt(tmp_path), "https://app.example/", wait_s=1)
    log = json.loads((Path(reply.capture_dir) / "capture.har").read_text(encoding="utf-8"))["log"]
    contents = [e["response"]["content"] for e in log["entries"]]
    assert contents == [{"size": 88, "mimeType": "application/json", "text": '{"a":"' + "x" * 80 + '"}'},
                        {"size": 101, "mimeType": "text/plain", "comment": "101 bytes, past the 100 a body is kept"},
                        {"size": 78, "mimeType": "application/json",
                         "comment": "past the 150 bytes a capture keeps of bodies and frames"}]


def test_only_the_newest_captures_are_kept(tmp_path, monkeypatch, quick_watch):
    monkeypatch.setattr(inspect_tool, "CAPTURES_KEPT", 2)
    monkeypatch.setattr(browser, "render", _played(_api_calls()))
    root = tmp_path / "captures"
    stale, writing = root / ".tmp-c00000000", root / ".tmp-c11111111"
    stale.mkdir(parents=True)
    writing.mkdir()
    os.utime(stale, (time.time() - 7200, time.time() - 7200))
    rt, ids = _store_rt(tmp_path), []
    for i in range(3):
        reply = _inspect(rt, "https://app.example/", wait_s=0)
        ids.append(reply.capture)
        os.utime(Path(reply.capture_dir) / "capture.json", (1000 + i, 1000 + i))
    # a half-written capture of an hour ago goes, one another process writes now stays
    assert sorted(p.name for p in root.iterdir()) == sorted([".tmp-c11111111", *ids[1:]])


def test_the_capture_keeps_more_calls_than_the_reply_lists(tmp_path, monkeypatch, quick_watch):
    monkeypatch.setattr(inspect_tool, "KEPT_CALLS", 3)
    monkeypatch.setattr(browser, "render", _played([_Request(f"https://app.example/api/{i}") for i in range(5)]))
    reply = _inspect(_store_rt(tmp_path), "https://app.example/", wait_s=0, max_calls=2)
    assert [c.n for c in reply.calls] == [1, 2] and (reply.seen, reply.matched) == (5, 5)
    assert (f"1 more matching calls are in the capture, not listed (max_calls 2); "
            f"inspect(capture='{reply.capture}#n') reads one") in reply.notes
    assert "2 more matching calls were neither listed nor kept (KEPT_CALLS 3); `match` narrows them" in reply.notes
    meta = json.loads((Path(reply.capture_dir) / "capture.json").read_text(encoding="utf-8"))
    assert [c["url"] for c in meta["calls"]] == [f"https://app.example/api/{i}" for i in range(3)]


def test_a_capture_reads_back_its_headers_body_and_commands_without_secrets(tmp_path, monkeypatch, quick_watch):
    monkeypatch.setattr(browser, "render", _played(_api_calls(), cookies=COOKIES))
    rt = _store_rt(tmp_path)
    cid = _inspect(rt, "https://app.example/", wait_s=0).capture
    head = _inspect(rt, capture=f"{cid}#1")
    assert (head.part, head.error) == ("headers", "")
    assert head.what == "GET https://app.example/api/items?q=x&token=… -> http 200, application/json, 98 bytes"
    assert head.call.request_headers == {"accept": "application/json", "authorization": "<withheld>"}
    assert head.response_headers == {"content-type": "application/json", "x-request-id": "r-1"}
    assert head.cookies_set == ["seen"]
    body = _inspect(rt, capture=f"{cid}#1", part="body")
    assert body.body_json == {"items": [1, 2], "access_token": "<withheld>"} and body.file == ""
    curl = _inspect(rt, capture=f"{cid}#1", part="curl")
    assert curl.command == ("curl -sS --compressed 'https://app.example/api/items?q=x&token={withheld:query.token}' "
                            "\\\n  -H 'accept: application/json' \\\n  -H 'authorization: {withheld:header.authorization}' "
                            f"\\\n  -H 'User-Agent: {UA}' \\\n  -H 'cookie: sid=…; lang=…'")
    script = Path(curl.file).read_text(encoding="utf-8")
    assert Path(curl.file) == tmp_path / "captures" / cid / "call-1.sh"
    assert f"token={TOKEN}'" in script and f"'authorization: Bearer {JWT}'" in script
    assert f"'cookie: sid={SID}; lang=de'" in script
    python = _inspect(rt, capture=f"{cid}#2", part="python")
    compile(python.command, "the shown snippet", "exec")
    snippet = Path(python.file).read_text(encoding="utf-8")
    compile(snippet, "the written snippet", "exec")
    assert "{withheld:json.session_token}" in python.command and SESSION_TOKEN in snippet
    assert "requests.request('POST', 'https://app.example/api/search'" in snippet
    for reply in (head, body, curl, python):
        text = reply.model_dump_json()
        for secret in (TOKEN, JWT, SESSION_TOKEN, SID):
            assert secret not in text
    # a big body goes to a file, its secrets withheld there too
    monkeypatch.setattr(inspect_tool, "BODY_INLINE_CHARS", 20)
    big = _inspect(rt, capture=f"{cid}#1", part="body")
    assert Path(big.file) == tmp_path / "captures" / cid / "body-1.json"
    assert json.loads(Path(big.file).read_text(encoding="utf-8")) == {"items": [1, 2], "access_token": "<withheld>"}
    assert big.body_json == {"items": [1, 2], "access_token": "<withheld>"}


def test_a_capture_lists_again_in_a_new_process_with_its_replays(tmp_path, monkeypatch, quick_watch):
    monkeypatch.setattr(browser, "render", _played(_api_calls(), cookies=COOKIES))
    cid = _inspect(_store_rt(tmp_path), "https://app.example/", wait_s=0).capture
    rt = _store_rt(tmp_path)
    listed = _inspect(rt, capture=cid)
    assert (listed.error, listed.capture, listed.session) == ("", cid, "inspect-app.example")
    items, search = listed.calls
    assert items.json_keys == ["items", "access_token"]
    assert items.replay["url"] == "https://app.example/api/items?q=x&token={withheld:query.token}"
    assert search.replay["json_body"] == {"q": "x", "session_token": "{withheld:json.session_token}"}
    assert rq._state(rt).withheld[("inspect-app.example", "https://app.example")] == {
        "query.token": TOKEN, "header.authorization": f"Bearer {JWT}", "json.session_token": SESSION_TOKEN}
    assert listed.notes[0].startswith(f"read back from capture {cid}, made ")


def test_a_capture_that_is_not_there_or_a_bad_ref_is_named(tmp_path, monkeypatch, quick_watch):
    monkeypatch.setattr(browser, "render", _played(_api_calls()))
    rt = _store_rt(tmp_path)
    cid = _inspect(rt, "https://app.example/", wait_s=0).capture
    assert _inspect(rt, capture="nope").error == ("not read: 'nope' names no capture: an id like c1a2b3c4d, or id#n "
                                                  "for its call n")
    assert _inspect(rt, capture="c00000000#1").error.startswith("not read: no capture c00000000 in ")
    assert _inspect(rt, capture=f"{cid}#9").error == f"not read: capture {cid} kept 2 calls; n is 1 to 2"
    assert _inspect(rt, capture=f"{cid}#1", part="xml").error == ("not read: part 'xml': one of headers, body, curl, "
                                                                 "python")
    assert _inspect(rt, capture=cid, part="body").error == f"not read: part reads one call: capture='{cid}#1' is the first"


def test_websocket_frames_are_counted_kept_within_bounds_and_shown_without_secrets(tmp_path, monkeypatch, quick_watch):
    monkeypatch.setattr(inspect_tool, "FRAMES_MAX", 3)
    frames = [("framesent", json.dumps({"auth": JWT, "op": "hello"})), ("framereceived", f"welcome {SID}"),
              ("framereceived", b"\x00\x01\x02"), ("framesent", "late")]
    monkeypatch.setattr(browser, "render", _played(sockets=[(f"wss://app.example/socket?token={TOKEN}", frames)],
                                                   cookies=COOKIES))
    reply = _inspect(_store_rt(tmp_path), "https://app.example/", wait_s=1)
    [sock] = reply.sockets
    assert (sock.n, sock.url, sock.sent, sock.received) == (1, "wss://app.example/socket?token=…", 2, 2)
    assert sock.frames == ['sent {"auth":"<withheld>","op":"hello"}', "received welcome <withheld>",
                           "received (binary, 3 bytes kept)"]
    assert "websocket frames past 3 a socket, or past the capture's bytes, are counted, not kept" in reply.notes
    log = json.loads((Path(reply.capture_dir) / "capture.har").read_text(encoding="utf-8"))["log"]
    _har_is_valid(log)
    [entry] = log["entries"]
    assert (entry["_resourceType"], entry["response"]["status"]) == ("websocket", 101)
    assert [(m["type"], m["opcode"], m["data"]) for m in entry["_webSocketMessages"]] == [
        ("send", 1, json.dumps({"auth": JWT, "op": "hello"})), ("receive", 1, f"welcome {SID}"), ("receive", 2, "AAEC")]
    text = reply.model_dump_json()
    assert TOKEN not in text and JWT not in text and SID not in text


def test_wait_for_holds_the_watch_until_a_response_matches(tmp_path, monkeypatch, quick_watch):
    late = _Response("https://app.example/api/search?q=x")
    monkeypatch.setattr(browser, "render", _played(late=[(0.3, late)]))
    rt = _store_rt(tmp_path)
    reply = _inspect(rt, "https://app.example/", wait_s=0, wait_for=r"/api/search")
    assert "wait_for '/api/search': https://app.example/api/search?q=x answered" in reply.notes
    monkeypatch.setattr(inspect_tool, "MAX_WAIT_S", 0.3)
    reply = _inspect(rt, "https://app.example/", wait_s=0, wait_for=r"/api/nothing")
    assert any(n.startswith("no response matched wait_for '/api/nothing' within ") for n in reply.notes)


def test_the_replay_jar_takes_no_cookie_past_a_hosts_registrable_domain():
    assert inspect_tool._bound("api.shop.example", ".shop.example") and inspect_tool._bound("shop.example", "shop.example")
    assert not inspect_tool._bound("api.shop.example", ".example")
    assert not inspect_tool._bound("api.shop.example", ".other.example")
    assert not inspect_tool._bound("a.b.co.uk", ".co.uk") and inspect_tool._bound("a.b.co.uk", ".b.co.uk")


# -- what the reply says of the calls as a whole ------------------------------------------

SHA = "a" * 64
DATA = json.dumps({"data": {"items": [{"id": 1, "name": "a", "tags": ["x"]}], "total": 2}}).encode()


def _named_calls():
    auth = {"authorization": f"Bearer {JWT}", "cookie": f"sid={SID}"}
    persisted = json.dumps({"persistedQuery": {"version": 1, "sha256Hash": SHA}})
    return [
        _Request("https://app.example/api/items/12345?q=x&page=2", headers=auth, answer=DATA),
        _Request("https://app.example/api/items/67890?q=y", headers=auth, answer=b'{"items": []}'),
        _Request("https://app.example/api/users/3f2a8b1c-1d2e-4f5a-9b8c-7d6e5f4a3b2c/avatar"),
        _Request("https://app.example/graphql", method="POST",
                 headers={"content-type": "application/json", "x-csrf-token": "CsrfToken0123456"},
                 body=json.dumps({"operationName": "SearchQuery", "variables": {"q": "x"},
                                  "extensions": {"persistedQuery": {"version": 1, "sha256Hash": SHA}}})),
        _Request("https://app.example/graphql?" + urllib.parse.urlencode({"operationName": "Feed", "extensions": persisted})),
        _Request("https://app.example/gql", method="POST", headers={"content-type": "application/json"},
                 body=json.dumps({"query": "query Profile($id: ID!) { user(id: $id) { name } }"})),
    ]


def test_the_reply_names_endpoints_auth_hints_graphql_operations_and_key_paths(tmp_path, monkeypatch, quick_watch):
    monkeypatch.setattr(browser, "render", _played(_named_calls(), cookies=COOKIES))
    reply = _inspect(_store_rt(tmp_path), "https://app.example/", wait_s=1)
    assert reply.endpoints == ["GET app.example/api/items/{id}?q=&page= (calls 1, 2)",
                               "GET app.example/api/users/{id}/avatar (call 3)", "POST app.example/graphql (call 4)",
                               "GET app.example/graphql?operationName=&extensions= (call 5)",
                               "POST app.example/gql (call 6)"]
    assert reply.auth == ["header authorization (calls 1, 2)", "cookie sid (calls 1, 2)", "header x-csrf-token (call 4)"]
    assert [c.graphql for c in reply.calls] == [
        "", "", "", f"operation SearchQuery, persisted query sha256 {SHA}", f"operation Feed, persisted query sha256 {SHA}",
        "operation Profile"]
    # a nested answer's keys, as json_path reads them; a flat one's are its json_keys
    assert reply.calls[0].json_paths == ["data.items[].id", "data.items[].name", "data.items[].tags[]", "data.total"]
    assert reply.calls[1].json_paths == [] and reply.calls[1].json_keys == ["items"]
    # read back from the capture, the same summary
    again = _inspect(_store_rt(tmp_path), capture=reply.capture)
    assert (again.endpoints, again.auth) == (reply.endpoints, reply.auth)
    for secret in (JWT, SID, "CsrfToken0123456"):
        assert secret not in reply.model_dump_json()


def test_an_endpoint_holds_no_id_or_token_of_its_path():
    assert inspect_tool._endpoint("GET", f"https://e.org/api/session/{JWT}/refresh?sig=…&n=1") == (
        "GET e.org/api/session/{token}/refresh", ["sig", "n"])
    assert inspect_tool._endpoint("GET", "https://e.org/v2/files/0f3c9a1b2d4e6f708192a3b4c5d6e7f8/raw") == (
        "GET e.org/v2/files/{id}/raw", [])
    assert inspect_tool._endpoint("PUT", "https://e.org/p/AbCdEfGhIjKlMnOpQrSt12/") == ("PUT e.org/p/{id}/", [])
    # words stay words
    assert inspect_tool._endpoint("GET", "https://e.org/api/authentication-settings/v1") == (
        "GET e.org/api/authentication-settings/v1", [])


# -- the calls of a browser rescue --------------------------------------------------------

def _rescue(requests, wall="", final_url=""):
    """browser.render for browser.read, a page that plays its calls to the tap
    and ends on `wall` ("" for the page itself)."""
    async def render(rt, url, lang=None, *, warmup=True, tap=None, **kw):
        page = _Page(url, list(COOKIES))
        tap.attach(page)
        for request in requests:
            page.emit("request", request)
            page.emit("response", request._response)
            page.emit("requestfinished", request)
        await tap.linger(page, time.monotonic() + 30)
        return rendered(url=url, final_url=final_url or url, user_agent=UA, wall=wall, status=403 if wall else 200,
                        html="<html><body><p>x</p></body></html>")
    return render


def _document(text="", error=""):
    def document(url, final, status, content_type, body, cut, raw, short=False, retry_after=None):
        return browser.Page(url=url, status=status, text=text, error=error)
    return document


def test_a_rescue_that_stays_a_wall_names_the_capture_of_its_calls(tmp_path, monkeypatch, quick_watch):
    monkeypatch.setattr(browser, "render", _rescue(_api_calls(), wall="_cf_chl_opt"))
    rt = _store_rt(tmp_path)
    page = asyncio.run(browser.read(rt, "https://app.example/feed", "en", False, _document()))
    cid = re.search(r"capture (c[0-9a-f]{8})", page.error).group(1)
    folder = tmp_path / "captures" / cid
    assert page.error == (
        "blocked: still a bot wall in a real browser (_cf_chl_opt); the notes say what it tried; the page's 2 xhr "
        f"and fetch calls are kept in capture {cid}: inspect(capture='{cid}') lists them with their replays, "
        f"and {folder / 'capture.har'} holds them")
    listed = _inspect(rt, capture=cid)
    assert [c.url for c in listed.calls] == ["https://app.example/api/items?q=x&token=…", "https://app.example/api/search"]
    for secret in (TOKEN, JWT, SID, SESSION_TOKEN):
        assert secret not in page.model_dump_json()


def test_a_rescue_keeps_only_the_last_calls_and_none_when_it_reads(tmp_path, monkeypatch, quick_watch):
    calls = [_Request(f"https://app.example/api/n/{i}", answer=json.dumps({"n": i}).encode()) for i in range(40)]
    monkeypatch.setattr(browser, "render", _rescue(calls))
    rt = _store_rt(tmp_path)
    # the page read: nothing is kept
    page = asyncio.run(browser.read(rt, "https://app.example/feed", "en", False, _document(text="the feed")))
    assert page.error == "" and not (tmp_path / "captures").exists()
    # the text came out empty: the calls the page made are what is left to go on
    page = asyncio.run(browser.read(rt, "https://app.example/feed", "en", False, _document(error="the page gave no text")))
    cid = re.search(r"capture (c[0-9a-f]{8})", page.error).group(1)
    listed = _inspect(rt, capture=cid)
    assert [c.url for c in listed.calls][:2] == ["https://app.example/api/n/10", "https://app.example/api/n/11"]
    assert len(json.loads((tmp_path / "captures" / cid / "capture.json").read_text(encoding="utf-8"))["calls"]) == 30
    assert listed.calls[0].json_keys == ["n"] and listed.seen == 40


def test_a_rescue_whose_page_made_no_call_names_no_capture(tmp_path, monkeypatch, quick_watch):
    monkeypatch.setattr(browser, "render", _rescue([], wall="_cf_chl_opt"))
    page = asyncio.run(browser.read(_store_rt(tmp_path), "https://app.example/feed", "en", False, _document()))
    assert page.error == "blocked: still a bot wall in a real browser (_cf_chl_opt); the notes say what it tried"
    assert not (tmp_path / "captures").exists()


# -- a fetch from inside the page --------------------------------------------------------------

class _FetchingPage(_Page):
    """a page whose script context runs inspect's in-page fetch: the request
    goes out as the page's own (the tap sees it), the script gets status."""

    def __init__(self, url, cookies, answers):
        super().__init__(url, cookies)
        self.answers, self.evaluated = answers, []

    async def evaluate(self, script, url):
        self.evaluated.append(url)
        request = _Request(url, headers={"cookie": f"sid={SID}"}, answer=self.answers[url])
        self.emit("request", request)
        self.emit("response", request._response)
        self.emit("requestfinished", request)
        return {"status": 200, "type": "basic"}


def _fetching(answers, pages):
    async def render(rt, url, budget_s=None, tap=None):
        page = _FetchingPage(url, list(COOKIES), answers)
        pages.append(page)
        tap.attach(page)
        await tap.linger(page, time.monotonic() + 30)
        return rendered(url=url, final_url=url, user_agent=UA)
    return render


def test_page_fetch_asks_an_api_from_inside_the_page_and_lists_its_call(tmp_path, monkeypatch, quick_watch):
    api = "https://app.example/api/prices?sku=1"
    pages = []
    monkeypatch.setattr(browser, "render", _fetching({api: b'{"price": 9, "currency": "EUR"}'}, pages))
    reply = _inspect(_store_rt(tmp_path), "https://app.example/shop", wait_s=1, page_fetch="app.example/api/prices?sku=1")
    assert pages[0].evaluated == [api]
    call, = reply.calls
    assert (call.url, call.status, call.json_keys, call.cookies_sent) == (api, 200, ["price", "currency"], ["sid"])
    assert call.replay["url"] == api and call.replay["session"] == "inspect-app.example"
    assert f"page_fetch: the page fetched {api} itself (http 200)" in reply.notes
    assert SID not in reply.model_dump_json()


def test_page_fetch_that_is_no_public_http_url_opens_nothing(tmp_path, monkeypatch):
    async def no_render(*a, **kw):
        raise AssertionError("the browser was asked")

    monkeypatch.setattr(browser, "render", no_render)
    rt = _rt(tmp_path)
    assert _inspect(rt, "https://e.org/", page_fetch="ftp://e.org/x").error.startswith("not opened: page_fetch: only http")
    onion = _inspect(rt, "https://e.org/", page_fetch="http://" + "a" * 56 + ".onion/api")
    assert onion.error == "refused: page_fetch: an onion address is read through tor only (fetch); the browser does not open it"


# -- the script scan: what the page's own scripts name, read without running them --------------

ALGOLIA_KEY = "0f1e2d3c4b5a69788796a5b4c3d2e1f0"
TYPESENSE_KEY = "TsKey0123456789abcdefABCDEFghijk"
MEILI_KEY = "ab12" * 16


def _fixture(path):
    return (PAGES / path).read_text(encoding="utf-8")


def _found(text):
    return [(f.url, f.method, f.how, f.strength, f.more) for f in scriptscan.endpoints(text)]


def test_the_script_scan_reads_a_shops_endpoints_with_the_methods_its_code_shows():
    assert _found(_fixture("galaxus/app.js")) == [
        ("/api/public/shop-framework/v1/cookie-compliance", "POST", "fetch(", 2, False),
        ("/api/public/customer/v1/consent-cookie", "POST", "fetch(", 2, False),
        ("/api/public/shop-framework/v1/settings/theme-shade", "PUT", "fetch(", 2, False),
        ("https://${i}/api/v2/logs?${a.toString()}", "", "a quoted path", 1, False),
        # /${t}/customeraccount/login beside it has no api segment
        ("/auth/v1/login?redirectUri=${r}", "", "a quoted path", 0, False)]
    # the page's own config: a json string's paths
    assert _found(_fixture("galaxus/index.html")) == [("/api/graphql", "", "a quoted path", 1, False),
                                                      ("/graphql", "", "a quoted path", 1, False),
                                                      ("/api/public/customerservice", "", "a quoted path", 1, False)]
    js = ('x.open("POST","/api/v1/cart",!0);fetch("/api/v1/me");fetch("/api/v1/x").then(()=>fetch("/api/v1/y",'
          '{method:"DELETE"}));$.post("/ajax/save");n.get("/products");refetch("/api/v1/z");axios({url:"/api/v1/o",'
          'method:"patch"});u="/api/users/"+id;w=["/api/a","/api/b"];v=c?"/api/c":"/api/d";m={"/api/routes":1}')
    assert _found(js) == [("/api/v1/cart", "POST", "xhr open(", 2, False), ("/api/v1/me", "GET", "fetch(", 2, False),
                          ("/api/v1/x", "GET", "fetch(", 2, False), ("/api/v1/y", "DELETE", "fetch(", 2, False),
                          ("/ajax/save", "POST", "$.post(", 2, False), ("/products", "GET", ".get(", 2, False),
                          ("/api/v1/o", "PATCH", "axios({url:", 2, False),
                          ("/api/v1/z", "", "a quoted path", 1, False), ("/api/users/", "", "a quoted path", 1, True),
                          ("/api/a", "", "a quoted path", 1, False), ("/api/b", "", "a quoted path", 1, False),
                          ("/api/c", "", "a quoted path", 1, False), ("/api/d", "", "a quoted path", 1, False)]


def test_a_docs_sites_routes_links_and_library_code_are_no_endpoints():
    # playwright.dev's routes of its api reference, and xhr's open() of a variable
    assert _found(_fixture("playwright/main.js")) == []
    # typesense.org/docs: a nav link, a sidebar keyed by path, /${version}/api/, the /api/ prefix alone
    assert _found(_fixture("typesense/docs.html")) == [] and _found(_fixture("typesense/theme.js")) == []
    assert _found('a="/assets/app.js";b="/api/logo.svg";c="/docs/api/x.html";d="/api/x#y"') == []


def test_the_search_keys_of_algolia_typesense_and_meilisearch_are_read_with_their_index():
    keys = scriptscan.search_keys
    assert keys(_fixture("playwright/main.js")) == [
        scriptscan.Key("algolia", ALGOLIA_KEY, app_id="K09ICMCV6X", index="playwright-nodejs")]
    # the page itself names the app it preconnects to, no key
    assert keys(_fixture("playwright/index.html")) == [scriptscan.Key("algolia", app_id="K09ICMCV6X")]
    # the node nearest the key: any of the cluster's nodes answers its searches
    assert keys(_fixture("typesense/docs.html")) == [scriptscan.Key(
        "typesense", TYPESENSE_KEY, host="https://01brzocp328nd4xvp-3.a1.typesense.net", index="typesense_docs",
        query_by="hierarchy.lvl0,hierarchy.lvl1,hierarchy.lvl2,hierarchy.lvl3,hierarchy.lvl4,hierarchy.lvl5,"
                 "hierarchy.lvl6,content,embedding")]
    # the typesense client's own code holds no key
    assert keys(_fixture("typesense/theme.js")) == []
    # two configs of one key: the first, its index beside it
    assert keys(_fixture("pymeilisearch/index.html")) == [
        scriptscan.Key("meilisearch", MEILI_KEY, host="https://backend.search.pyansys.com", index="pymeilisearch-v0-3")]
    assert keys('instantMeiliSearch("https://ms-1.meilisearch.io", "' + "k" * 40 + '");x={indexName:"games"}') == [
        scriptscan.Key("meilisearch", "k" * 40, host="https://ms-1.meilisearch.io", index="games")]
    # a key of something else (a map's) is no search key
    assert keys('map({apiKey:"AIzaSyA0123456789abcdefghij", center: 1})') == []


def test_the_scan_takes_the_pages_own_scripts_and_named_cdns_only():
    own = scriptscan.own_script
    assert own("https://static03.galaxus.com/_next/x.js", "https://www.galaxus.de/")
    assert own("https://d1a2b3c4.cloudfront.net/app.js", "https://shop.example/")
    assert own("https://cdn.shopify.com/s/files/1/x.js", "https://shop.example/")
    for script, page in (("https://cdn.jsdelivr.net/npm/docs-searchbar.js", "https://docs.example/"),
                         ("https://evilgalaxus.de/x.js", "https://www.galaxus.de/"),
                         ("https://my.app/x.js", "https://my.de/"), ("https://b.github.io/x.js", "https://c.github.io/"),
                         ("http://[x/a.js", "https://e.org/")):
        assert not own(script, page), script
    page = "https://pymeilisearch.docs.ansys.com/version/stable/"
    base = page + "_static/"
    # its own code first; the icon font's 1.7 mb in a vendor folder last, with the libraries
    assert scriptscan.own_scripts(_fixture("pymeilisearch/index.html"), page) == ([
        base + "js/meilisearch_theme_wrap.js", base + "scripts/pydata-sphinx-theme.js?digest=5b4479735964841361fd",
        base + "doctools.js", base + "sphinx_highlight.js", base + "copybutton.js", base + "js/table.js",
        base + "design-tabs.js", base + "scripts/bootstrap.js?digest=5b4479735964841361fd",
        base + "vendor/fontawesome/6.1.2/js/all.min.js?digest=5b4479735964841361fd", base + "clipboard.min.js"],
        ["cdn.jsdelivr.net", "cdn.datatables.net", "cdnjs.cloudflare.com"], False)


class _Scripts:
    """rt.http for the scan's scripts: an answer per url (text, an http
    status, an exception to raise, or a coroutine function to await), each
    request kept."""

    def __init__(self, answers):
        self.answers, self.asked = answers, []

    async def request(self, name, method, url, **kw):
        self.asked.append((url, kw))
        got = self.answers.get(url, 404)
        if callable(got):
            got = await got()
        if isinstance(got, BaseException):
            raise got
        if isinstance(got, tuple):
            return SimpleNamespace(status_code=200, headers={"content-type": got[0]}, content=got[1].encode())
        if isinstance(got, int):
            return SimpleNamespace(status_code=got, headers={"content-type": "text/html"}, content=b"")
        return SimpleNamespace(status_code=200, headers={"content-type": "application/javascript"}, content=got.encode())


def _serving(monkeypatch, pages):
    """fetch as the scan reads a page: from `pages` (its text, or its text
    and the address it led to), every call kept."""
    asked = []

    async def fetch(rt, url, lang=None, **kw):
        asked.append((url, kw))
        text, via = pages[url] if isinstance(pages.get(url), tuple) else (pages.get(url), "")
        if text is None:
            return FetchReply(url=url, status=404, error="http 404", chars_total=0, offset=0, chars_returned=0,
                              truncated=False)
        return FetchReply(url=url, via=via, status=200, content_type="text/html", text=text, chars_total=len(text),
                          offset=0, chars_returned=len(text), truncated=False)

    monkeypatch.setattr(fetch_mod, "fetch", fetch)
    return asked


def _scan_rt(tmp_path, answers):
    rt = _store_rt(tmp_path)
    rt.http.request = _Scripts(answers).request
    return rt


PLAYWRIGHT = "https://playwright.dev/"
MAIN_JS = "https://playwright.dev/assets/js/main.4f2f796b.js"


def test_inspect_with_scripts_withholds_the_search_key_its_replay_sends(tmp_path, monkeypatch, quick_watch):
    asked = _serving(monkeypatch, {PLAYWRIGHT: _fixture("playwright/index.html")})
    scripts = _Scripts({MAIN_JS: _fixture("playwright/main.js")})
    rt = _store_rt(tmp_path)
    rt.http.request = scripts.request
    monkeypatch.setattr(browser, "render", _played(html=_fixture("playwright/index.html")))
    reply = _inspect(rt, PLAYWRIGHT, wait_s=0, scripts=True)
    assert reply.error == "" and reply.script_endpoints == []
    assert reply.scripts == ["https://playwright.dev/ (564 characters)", f"{MAIN_JS} (877 characters)",
                             "https://playwright.dev/js/redirection.js (not read: http 404)",
                             "https://playwright.dev/assets/js/runtime~main.96a82132.js (not read: http 404)"]
    # the page's preconnect named the app, main.js its whole config: the fullest is kept
    assert [k.model_dump() for k in reply.search_keys] == [{
        "kind": "algolia", "app_id": "K09ICMCV6X", "host": "k09icmcv6x-dsn.algolia.net", "index": "playwright-nodejs",
        "found_in": MAIN_JS, "note": "",
        "replay": {"url": "https://k09icmcv6x-dsn.algolia.net/1/indexes/playwright-nodejs/query", "method": "POST",
                   "json_body": {"query": "", "hitsPerPage": 5},
                   "headers": {"Referer": "https://playwright.dev/", "X-Algolia-Application-Id": "K09ICMCV6X",
                               "X-Algolia-API-Key": "{withheld:algolia.search-key}"},
                   "session": "inspect-playwright.dev", "profile": "firefox"}}]
    assert ALGOLIA_KEY not in reply.model_dump_json()
    # the key is kept for this session and algolia's host alone, which http_request fills it in for
    assert rq._state(rt).withheld[("inspect-playwright.dev", "https://k09icmcv6x-dsn.algolia.net")] == {
        "algolia.search-key": ALGOLIA_KEY}
    assert ("script scan: the page and 1 of its scripts read without running them (1,441 characters): 0 endpoints and "
            "1 search key they name") in reply.notes
    # the page as the browser rendered it, never read again; its scripts as a browser asks for them from it
    assert asked == []
    url, kw = scripts.asked[0]
    assert (url, kw["referer"], kw["extra_headers"]["Sec-Fetch-Dest"], kw["max_bytes"]) == (
        MAIN_JS, PLAYWRIGHT, "script", scriptscan.SCRIPT_MAX_BYTES)


GALAXUS = "https://www.galaxus.de/"
APP_JS = "https://static03.galaxus.com/_next/static/chunks/pages/_app-cd3909f88308509b.js"


def test_a_browser_that_cannot_run_is_stood_in_for_by_the_script_scan(tmp_path, monkeypatch):
    async def fails(*a, **kw):
        raise browser.BrowserError("the camoufox browser is not downloaded")

    monkeypatch.setattr(browser, "render", fails)
    _serving(monkeypatch, {GALAXUS: _fixture("galaxus/index.html")})
    rt = _scan_rt(tmp_path, {APP_JS: _fixture("galaxus/app.js")})
    reply = _inspect(rt, GALAXUS)
    assert reply.error == "browser: the camoufox browser is not downloaded"
    assert any(n.startswith("the browser could not run (see error): the page and its own scripts were read without "
                            "it") for n in reply.notes)
    # the calls first, the strongest finds and the page's own site before others
    assert [(e.template, e.how) for e in reply.script_endpoints] == [
        ("POST www.galaxus.de/api/public/shop-framework/v1/cookie-compliance", "fetch("),
        ("POST www.galaxus.de/api/public/customer/v1/consent-cookie", "fetch("),
        ("PUT www.galaxus.de/api/public/shop-framework/v1/settings/theme-shade", "fetch("),
        ("www.galaxus.de/api/graphql", "a quoted path"), ("www.galaxus.de/graphql", "a quoted path"),
        ("www.galaxus.de/api/public/customerservice", "a quoted path"), ("{host}/api/v2/logs", "a quoted path"),
        ("www.galaxus.de/auth/v1/login?redirectUri=", "a quoted path")]
    first, graphql = reply.script_endpoints[0], reply.script_endpoints[3]
    assert (first.found_in, graphql.found_in) == (APP_JS, "the page")
    # a post the code shows gets no replay; a get does
    assert first.replay == {}
    assert graphql.replay == {"url": "https://www.galaxus.de/api/graphql",
                              "headers": {"Accept": "application/json, text/plain, */*"},
                              "session": "inspect-galaxus.de", "profile": "firefox"}
    # a url the code completes at run time has no replay
    assert [bool(e.replay) for e in reply.script_endpoints[-2:]] == [False, False]
    assert reply.session == "inspect-galaxus.de"


def test_the_stand_in_scan_waits_for_its_switch_and_its_time(tmp_path, monkeypatch):
    async def fails(*a, **kw):
        raise browser.BrowserError("camoufox did not start")

    monkeypatch.setattr(browser, "render", fails)
    asked = _serving(monkeypatch, {GALAXUS: _fixture("galaxus/index.html")})
    rt = _scan_rt(tmp_path, {})
    monkeypatch.setattr(inspect_tool, "SCAN_WITHOUT_BROWSER", False)
    off = _inspect(rt, GALAXUS)
    monkeypatch.setattr(inspect_tool, "SCAN_WITHOUT_BROWSER", True)
    monkeypatch.setattr(inspect_tool, "SCAN_MIN_S", 1e6)
    late = _inspect(rt, GALAXUS)
    assert asked == [] and off.script_endpoints == late.script_endpoints == []
    # _store_rt's FETCH_DEADLINE_S is 60
    assert off.notes == [] and late.notes == ["the page's scripts were not scanned in the browser's place: 58s were left "
                                              "of the deadline"]


SCRIPTS_NOT_USED = ("scripts not used: the url carries a login, a secret or a token, which goes to the browser "
                    "alone; the script scan asks for the page's scripts outside it, the page's address their referer")


def test_a_url_with_a_secret_goes_to_the_browser_alone_not_to_the_script_scan(tmp_path, monkeypatch, quick_watch):
    asked = _serving(monkeypatch, {})
    rt = _scan_rt(tmp_path, {})
    secret = "https://app.example/?session=abcdefghijklmnop"
    monkeypatch.setattr(browser, "render", _played())
    asked_for = _inspect(rt, secret, wait_s=0, scripts=True)

    async def fails(*a, **kw):
        raise browser.BrowserError("camoufox did not start")

    monkeypatch.setattr(browser, "render", fails)
    failed = _inspect(rt, secret)
    assert asked == [] and asked_for.scripts == failed.scripts == []
    assert SCRIPTS_NOT_USED in asked_for.notes
    assert failed.error == "browser: camoufox did not start"


def test_inspect_without_scripts_reads_nothing_more_and_replies_as_before(tmp_path, monkeypatch, quick_watch):
    async def no_fetch(*a, **kw):
        raise AssertionError("the page was fetched")

    monkeypatch.setattr(fetch_mod, "fetch", no_fetch)
    monkeypatch.setattr(browser, "render", _played(_api_calls(), cookies=COOKIES))
    rt = _scan_rt(tmp_path, {})
    reply = _inspect(rt, "https://app.example/", wait_s=0)
    assert reply.error == "" and len(reply.calls) == 2
    assert not {"scripts", "script_endpoints", "search_keys"} & set(json.loads(reply.model_dump_json(exclude_defaults=True)))
    assert not any(n.startswith("script scan") for n in reply.notes)


def test_the_script_scan_reads_within_its_bounds(tmp_path, monkeypatch):
    page = "https://shop.example/"
    tags = "".join(f'<script src="/s{i}.js"></script>' for i in range(9))
    html = (f'<html><head>{tags}<script src="https://d1a2b3c4.cloudfront.net/c.js"></script>'
            f'<script src="https://tracker.example/t.js"></script></head></html>')
    _serving(monkeypatch, {page: html})
    answers = {page + "s0.js": 'fetch("/api/v1/cart")', page + "s1.js": net.TooLarge("more"),
               page + "s2.js": ("text/html", "<html>a wall</html>"), page + "s3.js": 404}
    rt = SimpleNamespace(config=config(), http=_Scripts(answers))
    found = asyncio.run(scriptscan.scan(rt, page, 30))
    assert [r.url for r in found.reads] == [page, *(f"{page}s{i}.js" for i in range(8))]
    assert [r.error for r in found.reads[1:5]] == ["", "more than 3,000,000 bytes (SCRIPT_MAX_BYTES): left out",
                                                   "not a script (text/html)", "http 404"]
    # neither the ninth script of the page's own, nor the cdn's after it, nor another site's
    assert [u for u, _ in rt.http.asked] == [f"{page}s{i}.js" for i in range(8)]
    assert found.notes == ["2 more of the page's own scripts not read (SCRIPTS_MAX 8), the likeliest homes of an api "
                           "client read first",
                           "1 other sites' scripts not read (the page's own site and known cdns only): tracker.example"]
    assert [(src, f.url) for src, f in found.finds] == [(page + "s0.js", "/api/v1/cart")]


def test_the_script_scan_stops_at_its_time(tmp_path, monkeypatch):
    page = "https://shop.example/"
    _serving(monkeypatch, {page: '<script src="/a.js"></script><script src="/b.js"></script>'})

    async def slow():
        await asyncio.sleep(30)

    # a script is asked for with at least SCRIPT_MIN_S left, and given that less a second
    monkeypatch.setattr(scriptscan, "SCRIPT_MIN_S", 1.5)
    rt = SimpleNamespace(config=config(), http=_Scripts({page + "a.js": slow}))
    started = time.monotonic()
    found = asyncio.run(scriptscan.scan(rt, page, 2.5))
    assert time.monotonic() - started < 5
    assert [(r.url, r.error) for r in found.reads[1:]] == [(page + "a.js", "not read within the scan's time"),
                                                           (page + "b.js", "not asked for: the scan's time was up")]


def test_an_endpoints_secret_query_value_is_withheld_and_a_token_path_has_no_replay():
    vaults = {}

    def entry(url, method="GET"):
        find = scriptscan.Find(url, method, "fetch(", 2)
        return inspect_tool._scan_endpoint(find, *scriptscan.resolved(find, "https://shop.example/x"), "the page",
                                           vaults, "inspect-shop.example")

    keyed = entry("https://api.shop.example/v1/items?api_key=abcdef0123456789&page=2")
    assert keyed.template == "GET api.shop.example/v1/items?api_key=&page="
    assert keyed.replay["url"] == "https://api.shop.example/v1/items?api_key={withheld:query.api_key}&page=2"
    assert vaults["https://api.shop.example"].values == {"query.api_key": "abcdef0123456789"}
    assert "abcdef0123456789" not in keyed.model_dump_json()
    token = entry(f"/api/session/{JWT}/refresh")
    assert token.template == "GET shop.example/api/session/{token}/refresh" and token.replay == {}
    assert entry("/api/users/${id}/posts", "DELETE").template == "DELETE shop.example/api/users/{id}/posts"


def test_the_script_scan_patterns_stay_linear_on_hostile_minified_text():
    # each repeat is bounded, so 1 mb of what a pattern tries hardest takes
    # well under a second (each pattern timed on 3 mb of real bundles: 2026-11-29)
    for hostile in ('"/' * 500_000, "'/" + "a" * 1_000_000, ("'/" + "b" * 399 + '"') * 2_500, 'fetch("' * 150_000,
                    '.open("GET",' * 80_000, ("$.ajax({" + "x" * 190) * 5_000, 'appId:"ABCDEFGH12",' * 50_000,
                    ('apiKey:"' + "0123456789abcdef" * 4 + '",typesense,') * 12_000, "`${" * 330_000,
                    'I[1,["a.js",' * 80_000):
        quick(scriptscan.scan_text, hostile)


# -- the script scan against a hostile page (security review of 2026-11-29) ------------------

def _distinct(unit, size):
    """unit(0), unit(1), ... up to `size` characters"""
    out, n, i = [], 0, 0
    while n < size:
        piece = unit(i)
        out.append(piece)
        n += len(piece)
        i += 1
    return "".join(out)


async def _longest_stall(work):
    """(what `work` returns, the longest a 20 ms timer on the same event loop
    waited past its time meanwhile)"""
    gaps, done = [0.0], False

    async def tick():
        last = time.perf_counter()
        while not done:
            await asyncio.sleep(0.02)
            now = time.perf_counter()
            gaps.append(now - last - 0.02)
            last = now

    ticker = asyncio.create_task(tick())
    try:
        result = await work
    finally:
        done = True
        # its last tick measures the stretch since its tick before, a stall at the end of `work` included
        await ticker
    return result, max(gaps)


def test_a_page_that_names_many_scripts_keeps_the_event_loop_going(monkeypatch):
    # each <script src> and next.js component ref was weighed on the loop, about 51 µs a url: 50,000
    # other sites' scripts stood it still 7 s, 2.9 mb of refs 11 s (security review 2026-11-29)
    page = "https://shop.example/"
    html = ("<html><head>" + "".join(f'<script src="https://t{i}.example/a.js"></script>' for i in range(50_000))
            + "<script>" + _distinct(lambda i: f'I[{i},["/{i:x}.js"],"Search"]', 1_000_000) + "</script></head></html>")
    _serving(monkeypatch, {page: html})
    rt = SimpleNamespace(config=config(), http=_Scripts({}))
    found, stall = asyncio.run(_longest_stall(scriptscan.scan(rt, page, 60)))
    assert stall < 1.5, f"the event loop stood still {stall:.1f}s"
    assert len(found.reads) == 1 + scriptscan.SCRIPTS_MAX
    # only so many of a page's scripts are weighed at all
    assert len(scriptscan.script_urls(html, page, lambda u: True)) == scriptscan.SCRIPT_CANDIDATES_MAX


def test_a_hostile_page_cannot_crowd_the_pages_calls_out_of_the_reply(tmp_path, monkeypatch, quick_watch):
    # 90 search keys of 290,380 characters and 8 long endpoints made a reply of 326,545 characters, and
    # _fit dropped the page's two calls to make room (security review 2026-11-29)
    def configs(tag):
        return "".join(f'typesense({{apiKey:"{f"Key{tag}{k}".ljust(40, "z")}",nodes:[{{host:"'
                       f'{(f"{tag}{k}" + "h" * 240)[:240]}.example",port:"443",protocol:"https"}}],collectionName:"'
                       f'{("c" + tag + str(k)).ljust(120, "c")}",query_by:"{"q" * 400}"}});' + "x" * 4200 + ";"
                       for k in range(10))

    srcs = [f"/s{i}.js?pad={'a' * 1900}" for i in range(8)]
    html = ("<html><head>" + "".join(f'<script src="{s}"></script>' for s in srcs) + "</head><body><script>"
            + configs("page") + "</script></body></html>")
    page = "https://app.example/"
    _serving(monkeypatch, {page: html})
    scripts = {page + s[1:]: configs(f"s{i}") + "".join(f'fetch("/api/v1/s{i}/{j}/' + "p" * 380 + '");' for j in range(5))
               for i, s in enumerate(srcs)}
    rt = _scan_rt(tmp_path, scripts)
    monkeypatch.setattr(browser, "render", _played(_api_calls(), cookies=COOKIES, html=html))
    reply = _inspect(rt, page, wait_s=0, scripts=True)
    assert len(reply.calls) == 2 and len(reply.search_keys) == inspect_tool.SEARCH_KEYS_MAX
    assert len(reply.model_dump_json(exclude_defaults=True)) <= inspect_tool.REPLY_TARGET_CHARS


def test_the_scans_notes_and_endpoints_stay_short_on_long_names(monkeypatch):
    # a script host of 200,000 characters gave a note as long, a final url of 40 kb an endpoint
    # template and replay url as long (security review 2026-11-29)
    page = "https://shop.example/"
    long_final = page + "a/" * 20_000 + "p"
    html = f'<script src="https://{"h" * 200_000}.example/x.js"></script><script>fetch("./api/v1/cart")</script>'
    _serving(monkeypatch, {page: (html, long_final)})
    found = asyncio.run(scriptscan.scan(SimpleNamespace(config=config(), http=_Scripts({})), page, 30))
    reply = inspect_tool.InspectReply(url=page)
    inspect_tool._scanned(reply, found, {}, "inspect-shop.example")
    assert max(len(n) for n in reply.notes) < 1000 and max(len(s) for s in reply.scripts) < 1000
    assert reply.script_endpoints == []
    assert any("1 more endpoint" in n and "past" in n for n in reply.notes)


def test_a_page_with_a_non_latin_address_sends_its_scripts_a_browsers_referer(monkeypatch):
    # curl_cffi writes header values as latin-1: /wiki/中文 as the referer ended the scan as an internal
    # UnicodeEncodeError on every ja, zh, ru and ar wikipedia article (security review 2026-11-29)
    page = "https://zh.wiki.example/wiki/中文?q=ä"
    _serving(monkeypatch, {page: '<script src="/a.js"></script><script src="/b.js"></script>'})
    http = _Scripts({"https://zh.wiki.example/a.js": UnicodeEncodeError("latin-1", "中", 0, 1, "not latin-1"),
                     "https://zh.wiki.example/b.js": 'fetch("/api/v1/cart")'})
    found = asyncio.run(scriptscan.scan(SimpleNamespace(config=config(), http=http), page, 30))
    assert [kw["referer"] for _, kw in http.asked] == ["https://zh.wiki.example/wiki/%E4%B8%AD%E6%96%87?q=%C3%A4"] * 2
    # one script's fault is that script's read error; the next one is read
    assert found.error == "" and found.reads[1].error.startswith("internal UnicodeEncodeError")
    assert [(src, f.url) for src, f in found.finds] == [("https://zh.wiki.example/b.js", "/api/v1/cart")]


def test_a_flood_of_distinct_call_sites_stays_within_the_candidates_bound():
    # only quoted paths were bounded: 3 mb of distinct a.get("/<hex>") took 2.56 s of cpu, fetch("/<hex>")
    # 3.02 s, 211,869 finds held at once (security review 2026-11-29)
    for unit in (lambda i: f'a.get("/{i:x}");', lambda i: f'fetch("/{i:x}");', lambda i: f'x.open("GET","/{i:x}");',
                 lambda i: f'$.ajax({{url:"/{i:x}"}});'):
        quick(scriptscan.scan_text, _distinct(unit, 2_000_000))


def test_another_services_key_beside_a_typesense_config_is_not_its_key():
    # mapsApiKey before a docusaurus-style config was taken for typesense's key, and the replay sent
    # the maps key to typesense's host (security review 2026-11-29)
    config_text = ('themeConfig:{typesense:{typesenseCollectionName:"docs",typesenseServerConfig:{nodes:[{host:'
                   '"xyz.a1.typesense.net",port:443,protocol:"https"}],apiKey:"' + TYPESENSE_KEY + '"},'
                   'typesenseSearchParameters:{query_by:"content"}}}')
    own = scriptscan.Key("typesense", TYPESENSE_KEY, host="https://xyz.a1.typesense.net", index="docs",
                         query_by="content")
    assert scriptscan.search_keys('customFields:{mapsApiKey:"AIzaSyA0123456789abcdefghijklmnopqrs"},' + config_text) \
        == [own]
    # another service's key under the plain name: the key nearest the node is the config's
    assert scriptscan.search_keys('firebase:{apiKey:"AIzaSyA0123456789abcdefghijklmnopqrs",authDomain:"x.example"},'
                                  + config_text) == [own]


def test_a_url_with_a_token_in_its_path_goes_to_the_browser_alone(tmp_path, monkeypatch, quick_watch):
    # a one-time sign-in link passed _holds_secret, which reads the login and the query only, and the
    # scan would have spent it beside the browser (security review 2026-11-29)
    asked = _serving(monkeypatch, {})
    rt = _scan_rt(tmp_path, {})
    magic = f"https://app.example/auth/magic/{JWT}"
    monkeypatch.setattr(browser, "render", _played())
    asked_for = _inspect(rt, magic, wait_s=0, scripts=True)

    async def fails(*a, **kw):
        raise browser.BrowserError("camoufox did not start")

    monkeypatch.setattr(browser, "render", fails)
    _inspect(rt, magic)
    _inspect(rt, "https://app.example/session/0123456789abcdef/start")
    assert asked == [] and SCRIPTS_NOT_USED in asked_for.notes
    # a docs site's pages named like secrets hold no token
    assert not any(map(inspect_tool._browser_only, ("https://docs.example/auth/callback",
                                                    "https://docs.example/api-key/overview",
                                                    "https://docs.example/session-replay/2026-11-29")))


def test_the_scan_leaves_what_an_earlier_inspect_withheld_for_the_origins_it_names(tmp_path, monkeypatch):
    # every origin a listed or unlisted endpoint named got an empty vault, which replaced the values an
    # earlier inspect had kept there: its replays were refused (security review 2026-11-29)
    async def fails(*a, **kw):
        raise browser.BrowserError("camoufox did not start")

    monkeypatch.setattr(browser, "render", fails)
    _serving(monkeypatch, {"https://app.example/": '<script src="/s.js"></script>'})
    rt = _scan_rt(tmp_path, {"https://app.example/s.js": 'fetch("https://api.app.example/v1/items")'})
    earlier = {"header.authorization": "Bearer EarlierToken0123"}
    rq.keep_withheld(rt, "inspect-app.example", "https://api.app.example", earlier)
    reply = _inspect(rt, "https://app.example/")
    assert [e.template for e in reply.script_endpoints] == ["GET api.app.example/v1/items"]
    assert rq._state(rt).withheld[("inspect-app.example", "https://api.app.example")] == earlier


def test_a_withheld_value_of_a_host_in_unicode_is_kept_under_the_origin_http_request_asks_for():
    # http_request looks values up under the host's idna spelling: kept under "bücher", one was never filled
    vaults = {}
    find = scriptscan.Find("https://bücher.example/api/v1/s?api_key=SecretValue0123", "GET", "fetch(", 2)
    entry = inspect_tool._scan_endpoint(find, *scriptscan.resolved(find, "https://bücher.example/"), "the page",
                                        vaults, "inspect-xn--bcher-kva.example")
    assert list(vaults) == [rq._origin_of(rq._target(entry.replay["url"], None))] == ["https://xn--bcher-kva.example"]


def test_a_scan_replays_a_get_or_a_head_alone():
    # a method from a script's text is no reason to send it in the session that holds the site's cookies:
    # from_capture holds a captured put, patch or delete back too (security review 2026-11-29)
    def entry(method):
        find = scriptscan.Find("/api/v1/cart", method, "fetch(", 2)
        return inspect_tool._scan_endpoint(find, *scriptscan.resolved(find, "https://shop.example/"), "the page", {},
                                           "inspect-shop.example")

    assert [bool(entry(m).replay) for m in ("GET", "HEAD", "", "POST", "PUT", "PATCH", "DELETE")] == [
        True, True, True, False, False, False, False]
    assert entry("HEAD").replay["method"] == "HEAD" and entry("DELETE").template == "DELETE shop.example/api/v1/cart"


# -- the second security review of 2026-11-29 ------------------------------------------------

async def _cannot_run(*a, **kw):
    raise browser.BrowserError("the browser (camoufox) is downloading")


def test_a_reply_without_the_browser_is_fitted_too(tmp_path, monkeypatch):
    # the stand-in scan's reply went out unfitted: 60 urls of control characters made one of 262,244
    # characters, past the server's 200,000 (second security review 2026-11-29)
    monkeypatch.setattr(browser, "render", _cannot_run)
    monkeypatch.setattr(inspect_tool, "REPLY_TARGET_CHARS", 3000)
    page = "https://app.example/"
    _serving(monkeypatch, {page: '<script src="/s.js"></script>'})
    rt = _scan_rt(tmp_path, {page + "s.js": "".join(f'fetch("/api/v1/n{i}/{"p" * 200}");' for i in range(60))})
    reply = _inspect(rt, page)
    assert reply.error.startswith("browser: ") and reply.script_endpoints
    # what _fit holds to its target: its own notes and the timing come after
    fitted = reply.model_copy(update={"notes": [n for n in reply.notes if "to fit the reply" not in n], "timing_ms": 0})
    assert len(fitted.model_dump_json(exclude_defaults=True)) <= 3000
    assert any("left out to fit the reply" in n for n in reply.notes)
    # a url that holds control characters is none a page loads
    assert scriptscan.endpoints('fetch("/api/v1/' + "\x01" * 380 + '");x="/api/v2/\x7fy"') == []


TS_SEARCH_KEY = "TsSearchOnlyKey0123456789abcdef"
MAPS_KEY = "AIzaSyMapsKeyNotForTypesense01234"


def test_a_key_pairs_with_the_host_of_its_own_config():
    # a maps key beside the typesense host was paired with it as the nearest, the typesense key dropped;
    # a dev config before the prod one gave the prod key the dev's protocol and port (second review 2026-11-29)
    beside = ('window.__CFG__={public:{typesense:{apiKey:"' + TS_SEARCH_KEY + '",collectionName:"docs",'
              'query_by:"title,body",additionalSearchParameters:{per_page:20,highlight_full_fields:"title,body"},'
              'nodes:[{host:"search.site.example",port:"443",protocol:"https"}]},maps:{apiKey:"' + MAPS_KEY + '"}}};')
    assert scriptscan.search_keys(beside) == [scriptscan.Key("typesense", TS_SEARCH_KEY, host="https://search.site.example",
                                                             index="docs", query_by="title,body")]
    two = ('const dev={typesense:{nodes:[{host:"localhost",port:"8108",protocol:"http"}],apiKey:"xyz-dev-key-0000000000"}};'
           'const prod={typesense:{apiKey:"ProdSearchKey0123456789abcdef",collectionName:"docs",query_by:"title",'
           'nodes:[{host:"search.site.example",port:"443",protocol:"https"}]}};')
    assert scriptscan.search_keys(two) == [scriptscan.Key("typesense", "ProdSearchKey0123456789abcdef",
                                                          host="https://search.site.example", index="docs",
                                                          query_by="title")]
    # a key at the top of a script pairs with its host, unless it is a member of another object, here the nearer
    top = ('var HOST_URL="https://ms.site.example/";maps.apiKey="AIzaSyA0123456789abcdefghijklmnopqrs";var API_KEY="'
           + MEILI_KEY + '";var indexUid="docs";docsSearchBar({hostUrl:HOST_URL,apiKey:API_KEY,indexUid:indexUid})')
    assert scriptscan.search_keys(top) == [scriptscan.Key("meilisearch", MEILI_KEY, host="https://ms.site.example",
                                                          index="docs")]


def test_the_scan_reads_the_rendered_page_and_never_a_token_address_again(tmp_path, monkeypatch, quick_watch):
    # the scan's own read of the page ran in the shared fetch jar beside the browser, and a one-time link
    # with an opaque token passed _browser_only (second security review 2026-11-29)
    invite = "https://app.example/invite/7f3k9q2m8x4w6z1p5r0t"
    asked = _serving(monkeypatch, {})
    rt = _scan_rt(tmp_path, {"https://app.example/s.js": 'fetch("/api/v1/team")'})
    monkeypatch.setattr(browser, "render", _played(html='<script src="/s.js"></script>'))
    reply = _inspect(rt, invite, wait_s=0, scripts=True)
    assert asked == [] and [e.template for e in reply.script_endpoints] == ["GET app.example/api/v1/team"]
    monkeypatch.setattr(browser, "render", _cannot_run)
    for link in ("https://app.example/auth/magic/Xk9fQ2mZ7pL4wR8tY6vB",
                 "https://site.example/reset/MQ/c3x5k0-5f8e2b1a9d7c6e4f3a2b/", invite):
        stood_in = _inspect(rt, link)
        assert stood_in.scripts == [] and any(n.startswith("the page's scripts were not scanned in the browser's "
                                                           "place: its address holds a token") for n in stood_in.notes)
    assert asked == []


def test_the_stand_in_reads_a_slug_with_a_number_but_not_a_one_time_link(tmp_path, monkeypatch, quick_watch):
    # every segment of a token's shape was skipped, slugs with a digit in them too (2026-11-30)
    slug = "https://docs.example/blog/getting-started-2024-guide"
    asked = _serving(monkeypatch, {slug: '<script src="/s.js"></script>'})
    rt = _scan_rt(tmp_path, {"https://docs.example/s.js": 'fetch("/api/v1/posts")'})
    monkeypatch.setattr(browser, "render", _cannot_run)
    reply = _inspect(rt, slug, scripts=True)
    assert [u for u, _ in asked] == [slug] and [e.template for e in reply.script_endpoints] == ["GET docs.example/api/v1/posts"]
    for link in ("https://app.example/invite/happy-tiger-forest-2024", "https://app.example/s/a1B2c3D4e5F6g7H8j9",
                 "https://app.example/d/550e8400-e29b-41d4-a716-446655440000", "https://app.example/k/deadbeef-12345678"):
        assert any("its address holds a token" in n for n in _inspect(rt, link).notes), link
    assert len(asked) == 1


def test_the_scans_own_withheld_value_joins_what_an_earlier_inspect_kept(tmp_path, monkeypatch):
    # a value the scan withheld for an origin replaced the values an earlier inspect had kept there, and
    # its replay was refused (second security review 2026-11-29)
    monkeypatch.setattr(browser, "render", _cannot_run)
    _serving(monkeypatch, {"https://app.example/": '<script src="/s.js"></script>'})
    rt = _scan_rt(tmp_path, {"https://app.example/s.js": 'fetch("https://api.app.example/v1/items?api_key=Public0123456789")'})
    rq.keep_withheld(rt, "inspect-app.example", "https://api.app.example", {"header.authorization": "Bearer Earlier0123"})
    reply = _inspect(rt, "https://app.example/")
    assert reply.script_endpoints[0].replay["url"] == "https://api.app.example/v1/items?api_key={withheld:query.api_key}"
    assert rq._state(rt).withheld[("inspect-app.example", "https://api.app.example")] == {
        "header.authorization": "Bearer Earlier0123", "query.api_key": "Public0123456789"}


def test_long_call_paths_cannot_keep_the_reply_past_its_target(tmp_path, monkeypatch, quick_watch):
    # _fit dropped every call and kept reply.endpoints whole: 50 paths of 20,000 characters made a reply of
    # 1,002,945 (second security review 2026-11-29)
    calls = [_Request(f"https://app.example/api/n{i}/" + "p" * 20_000) for i in range(50)]
    monkeypatch.setattr(browser, "render", _played(calls, sockets=[("wss://app.example/ws/" + "q" * 20_000, [])]))
    rt = _store_rt(tmp_path)
    reply = _inspect(rt, "https://app.example/", wait_s=0, max_calls=50)
    assert len(reply.model_dump_json(exclude_defaults=True)) <= inspect_tool.REPLY_TARGET_CHARS
    assert reply.endpoints and max(len(e) for e in reply.endpoints) < 1000
    assert len(reply.sockets[0].url) < 2100
    # the lines cut short can still be too many: the summary goes last
    monkeypatch.setattr(inspect_tool, "REPLY_TARGET_CHARS", 8000)
    small = _inspect(rt, "https://app.example/", wait_s=0, max_calls=50)
    fitted = small.model_copy(update={"notes": [n for n in small.notes if "to fit the reply" not in n], "timing_ms": 0})
    assert len(fitted.model_dump_json(exclude_defaults=True)) <= 8000 and small.calls == []
    assert 0 < len(small.endpoints) < 50 and any("auth hints and endpoints left out" in n for n in small.notes)


def test_a_cap_that_cuts_what_the_scan_found_says_so(monkeypatch):
    # SCRIPT_CANDIDATES_MAX, CANDIDATES_MAX, FINDS_MAX and KEYS_MAX dropped finds without a word
    # (second security review 2026-11-29)
    for name, value in (("SCRIPT_CANDIDATES_MAX", 2), ("CANDIDATES_MAX", 3), ("FINDS_MAX", 2), ("KEYS_MAX", 1)):
        monkeypatch.setattr(scriptscan, name, value)
    page = "https://shop.example/"
    _serving(monkeypatch, {page: "".join(f'<script src="/s{i}.js"></script>' for i in range(4))})
    keys = "".join(f'typesense:{{nodes:[{{host:"h{i}.example"}}],apiKey:"Key{i}abcdefghijklmnop"}},' for i in range(3))
    rt = SimpleNamespace(config=config(), http=_Scripts({page + "s0.js": "".join(f'fetch("/api/v1/x{i}");' for i in range(6))
                                                        + keys}))
    found = asyncio.run(scriptscan.scan(rt, page, 30))
    for cap in ("SCRIPT_CANDIDATES_MAX", "CANDIDATES_MAX", "FINDS_MAX", "KEYS_MAX"):
        assert any(cap in n for n in found.notes), cap


def test_fit_measures_each_dropped_call_once(monkeypatch):
    # _fit dumped the whole reply once per call it dropped: 50 dumps of up to 50 mb on the event loop (2026-11-30)
    monkeypatch.setattr(inspect_tool, "REPLY_TARGET_CHARS", 30_000)
    calls = [inspect_tool.Call(n=i, type="fetch", method="GET", url=f"https://app.example/{i}/" + "p" * 5_000)
             for i in range(50)]
    reply = inspect_tool.InspectReply(url="https://app.example/", calls=list(calls), endpoints=["GET /x"] * 3)
    dumps = []
    real = inspect_tool.InspectReply.model_dump_json
    monkeypatch.setattr(inspect_tool.InspectReply, "model_dump_json",
                        lambda self, **kw: dumps.append(1) or real(self, **kw))
    inspect_tool._fit(reply)
    monkeypatch.setattr(inspect_tool.InspectReply, "model_dump_json", real)
    assert len(dumps) <= 6
    assert len(reply.model_dump_json(exclude_defaults=True)) <= 30_000
    # no call dropped that would have fit: one more puts the reply past its target
    kept = len(reply.calls)
    assert 0 < kept < 50 and reply.endpoints == ["GET /x"] * 3
    more = reply.model_copy(update={"calls": calls[:kept + 1]})
    assert len(more.model_dump_json(exclude_defaults=True)) > 30_000


def _stall_of(work):
    """how long the calling thread waited past a 5 ms sleep at most while `work` ran in another"""
    done, worst = threading.Event(), 0.0
    thread = threading.Thread(target=lambda: (work(), done.set()))
    thread.start()
    last = time.perf_counter()
    while not done.is_set():
        time.sleep(0.005)
        now = time.perf_counter()
        worst, last = max(worst, now - last - 0.005), now
    thread.join()
    return worst


def test_a_hostile_script_scanned_in_a_thread_keeps_the_event_loops_thread_going():
    # python's re holds the gil for a whole search: 3 mb that named typesense and keys without a value stood
    # the other threads still 1.0 s, 3 mb of quotes 0.65 s (measured 2026-11-30)
    for unit in ("typesense search_api_key ", "'", "$.ajax({"):
        text = (unit * (3_000_000 // len(unit) + 1))[:3_000_000]
        stall = _stall_of(lambda t=text: scriptscan.scan_text(t, set()))
        assert stall < 0.2, f"{unit!r}: the other thread stood still {stall:.2f}s"


def test_the_scan_in_chunks_finds_what_one_search_finds(monkeypatch):
    # chunks too small for the patterns' own bounds would lose a match; these hold every match whole
    monkeypatch.setattr(scriptscan, "SCAN_CHUNK", 37)
    monkeypatch.setattr(scriptscan, "SCAN_OVERLAP", 300)
    text = 7 * ('fetch("/api/v1/items?x=1"); axios.get(`${base}/v2/users/${id}`); $.ajax({ type: "POST", url: "/rpc/save" });'
             ' api.post("/graphql", q); x.open("GET", "/ajax/list"); var s = { apiKey: "abcdefghijklmnop1234", '
             'host: "ts.example", typesense: 1 }; "/api/" ; instantMeiliSearch("https://ms.example", "key0123456789abcd")'
             ' I[12,["static/a.js","static/b.js"],"Search"] appId: "BH4D9OD16A", apiKey: "' + "ab12" * 8 + '", '
             'indexName: "docs" https://BH4D9OD16A-dsn.algolia.net ')
    for name in ("_RSC_REF", "_ALG_APP", "_ALG_DSN", "_ALG_KEY", "_ALG_INDEX", "_KEY", "_MS_INSTANT", "_OPEN", "_CALL",
                 "_OBJECT_CALL", "_CLIENT", "_QUOTED"):  # the patterns run over a whole text
        pattern = getattr(scriptscan, name)
        spans = [m.span() for m in pattern.finditer(text)]
        assert spans and [m.span() for m in scriptscan._matches(pattern, text)] == spans, name
    # a match its window cut short is matched again against the whole text: port 12 of port 12345
    monkeypatch.setattr(scriptscan, "SCAN_OVERLAP", 8)
    ports = "".join(f"{'x' * i} port: {12345 + i} ;" for i in range(40))
    assert [m.group(1) for m in scriptscan._matches(scriptscan._TS_PORT, ports)] == [
        str(12345 + i) for i in range(40)]


def test_a_mixed_case_random_token_is_no_slug_and_real_slugs_still_are():
    # review 2026-12-01: the slug word was matched case-blind, so a mixed-case token passed as one
    # word and its path got a replay
    assert fetch_mod._token_path("https://e.example/files/QwErTyUiOpAsD-123456")
    assert fetch_mod._token_path("https://e.example/files/aBcDeFgHiJkLmNoP_7")
    for slug in ("getting-started-2024-guide", "Getting-Started-2024-Guide", "API-Reference-2024-edition",
                 "release-notes-v2-2024",
                 # a title with one id at its end (medium's article addresses) kept its archive and reader rescues
                 "how-to-read-pdfs-1a2b3c4d5e6f"):
        assert not fetch_mod._token_path(f"https://e.example/blog/{slug}"), slug
    # an id alone behind one word is still a token
    assert fetch_mod._token_path("https://e.example/files/abcd-1a2b3c4d5e6f7a8b")


def test_a_method_the_page_names_goes_into_no_shell_command(tmp_path, monkeypatch, quick_watch):
    # the method went unquoted into call-<n>.sh: a page's fetch() may name one with shell characters
    # (security review 2026-12-01)
    assert inspect_tool._curl("A;id", "https://e.example/", {}, None, None).startswith(
        "curl -sS --compressed -X 'A;id' ")
    odd = "X`touch${IFS}pwned`"
    monkeypatch.setattr(browser, "render", _played([_Request("https://app.example/api/x", method=odd)]))
    rt = _store_rt(tmp_path)
    reply = _inspect(rt, "https://app.example/", wait_s=0)
    (call,) = reply.calls
    assert call.replay == {} and f"method {odd!r}: none http_request sends; no replay" in call.withheld
    for part in ("curl", "python"):
        made = _inspect(rt, capture=f"{reply.capture}#1", part=part)
        assert made.error == f"not read: call 1 is a {odd!r}, a method no replay sends: no {part}" and not made.file
    sent = asyncio.run(inspect_tool.replay(rt, f"{reply.capture}#1", method="GET"))
    assert sent.error == f"not sent: from_capture call 1 is a {odd!r}, a method no replay sends"


def test_a_match_that_backtracks_is_dropped_after_its_time(tmp_path, monkeypatch, quick_watch):
    # match ran with re on every url in the page's event handlers, with no limit: (a|aa)+ took about 13 s
    # on 36 letters and held the event loop (security review 2026-12-01)
    slow = "https://app.example/" + "a" * 36
    monkeypatch.setattr(browser, "render", _played([_Request(slow), _Request(slow + "/2"),
                                                    _Request("https://app.example/x.pdf")]))
    started = time.monotonic()
    reply = _inspect(_store_rt(tmp_path), "https://app.example/", wait_s=0, match=r"(a|aa)+\.pdf$")
    assert time.monotonic() - started < 5
    assert (reply.seen, reply.matched, reply.calls) == (3, 0, [])
    assert sum(n.startswith(f"match {r'(a|aa)+\.pdf$'!r} ran past 0.25s on one url and was dropped") for n in
               reply.notes) == 1
    monkeypatch.setattr(browser, "render", _played([_Request(slow), _Request("https://app.example/x.pdf")]))
    reply = _inspect(_store_rt(tmp_path), "https://app.example/", wait_s=0, match=r"\.pdf$")
    assert [c.url for c in reply.calls] == ["https://app.example/x.pdf"]


def test_an_answer_of_no_length_is_judged_by_its_size_before_it_is_read(tmp_path, monkeypatch, quick_watch):
    # body() pulled a chunked answer of any size out of the browser, then let it go (security review 2026-12-01)
    class Chunked(_Request):
        def __init__(self, url, received, answer=b"{}"):
            super().__init__(url, answer=answer)
            del self._response.headers["content-length"]
            self.received = received

        async def sizes(self):
            return {"responseBodySize": self.received}

    big = Chunked("https://app.example/api/big", 50_000_000)

    async def whole():
        raise AssertionError("read whole")

    big._response.body = whole
    small = Chunked("https://app.example/api/small", 2, answer=b"{}")
    monkeypatch.setattr(browser, "render", _played([big, small]))
    reply = _inspect(_store_rt(tmp_path), "https://app.example/", wait_s=0)
    meta = json.loads((Path(reply.capture_dir) / "capture.json").read_text(encoding="utf-8"))
    assert [c["kept"] for c in meta["calls"]] == ["50,000,000 bytes, past the 1,048,576 a body is kept", ""]
    assert [c.json_keys for c in reply.calls] == [[], []] and [c.error for c in reply.calls] == ["", ""]
