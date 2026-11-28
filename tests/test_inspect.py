"""inspect (weltsuche/inspect_tool.py): the page's xhr and fetch calls, with
replays that hold no cookie or token value. the browser test serves its
pages from a server on 127.0.0.1 that firefox never connects to: the route
answers a made-up public host by asking that server from python, as
test_browser's lan test answers its hosts from the route."""

import asyncio
import json
import threading
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest

from tests.helpers import config, rendered
from weltsuche import browser, inspect_tool, net, settings
from weltsuche import request as rq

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
            return await inspect_tool.inspect(rt, "http://app.example/", wait_s=5, match=r"/api/")
        finally:
            await browser.close()

    try:
        reply = asyncio.run(scenario())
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
    assert rq._state(rt).withheld == {("inspect-app.example", "http://app.example"): {
        "query.token": TOKEN, "json.session_token": SESSION_TOKEN}}
    # the replay session's jar holds the cookie the replay names
    assert reply.cookies_imported == 1
    jar = rt.http.session(rt.http.session_name(rq.jar_name("inspect-app.example"), "firefox")).cookies.jar
    assert [(c.name, c.value) for c in jar] == [("csrftoken", CSRF)]
    # the calls really went out: the local server answered them through the route
    assert sorted(p for _, p, _, _ in app.seen) == ["/", "/api/items?q=x&token=" + TOKEN, "/api/search",
                                                    "/static/other.txt"]


def _rt():
    return SimpleNamespace(config=config(), http=SimpleNamespace(cookie_dir="unused"))


def test_onion_loopback_and_bad_match_are_refused_before_the_browser(monkeypatch):
    async def no_render(*a, **kw):
        raise AssertionError("the browser was asked")

    monkeypatch.setattr(browser, "render", no_render)
    onion = asyncio.run(inspect_tool.inspect(_rt(), "http://" + "a" * 56 + ".onion/"))
    assert onion.error.startswith("refused: an onion address is read through tor only")
    bad = asyncio.run(inspect_tool.inspect(_rt(), "https://e.org/", match="(unclosed"))
    assert bad.error.startswith("not opened: match '(unclosed' is no regex")
    ftp = asyncio.run(inspect_tool.inspect(_rt(), "ftp://e.org/"))
    assert ftp.error.startswith("refused: only http and https")


def test_a_private_address_is_refused_by_the_browser_route():
    reply = asyncio.run(inspect_tool.inspect(_rt(), "http://127.0.0.1:8080/admin"))
    assert reply.error.startswith("refused: ") and "loopback" in reply.error


def test_a_browser_failure_is_named(monkeypatch):
    async def fails(*a, **kw):
        raise browser.BrowserError("the camoufox browser is not downloaded")

    monkeypatch.setattr(browser, "render", fails)
    reply = asyncio.run(inspect_tool.inspect(_rt(), "https://e.org/app?session=abcdefghijklmnop"))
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
    assert json.loads(got["notes"][0]) == {"match": "api", "max_calls": 20, "wait_s": 6.0}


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


def test_a_referer_and_the_final_url_show_no_secret_parameter(monkeypatch):
    entry = _entry("https://e.org/api", {"referer": "https://e.org/cb?session_token=abcdef1234567890&step=2"})
    call = inspect_tool._call(1, entry, [], "s", "", inspect_tool._Vault())
    assert call.request_headers["referer"] == "https://e.org/cb?session_token=…&step=2"
    assert call.replay["headers"]["referer"] == ("https://e.org/cb?session_token={withheld:referer.session_token}"
                                                 "&step=2")

    async def render(rt, url, budget_s=None, tap=None):
        return rendered(url=url, final_url=f"https://e.org/cb?session_token=abcdef1234567890&step=2#id_token={JWT}")

    monkeypatch.setattr(browser, "render", render)
    reply = asyncio.run(inspect_tool.inspect(_rt(), "https://e.org/app"))
    assert reply.final_url == "https://e.org/cb?session_token=…&step=2" and not reply.error


def test_json_nested_deeper_than_a_walk_goes_is_neither_shown_nor_replayed():
    # python's json reads 2,000 levels that a recursive walk of them does not
    deep = "[" * 2000 + '"' + JWT + '"' + "]" * 2000
    entry = _entry("https://e.org/api", {"content-type": "application/json"}, body=deep, answer=deep.encode(),
                   ctype="application/json")
    call = inspect_tool._call(1, entry, [], "s", "", inspect_tool._Vault())
    assert (call.request_body, call.json_keys, call.json_excerpt) == ("(a body nested too deep to look through)",
                                                                      ["[1 items]"], "")
    assert "body" not in call.replay and "json_body" not in call.replay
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
