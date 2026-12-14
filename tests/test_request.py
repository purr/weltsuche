"""offline tests of weltsuche/request.py (http_request, the touchdown): no
network. net.Http is real (sessions, cookie jars, cookie files in tmp_path)
except its request(), which sends each hop through net.Http._hop (vetting,
pins, the connected-address check) to a session whose request() answers
from a table, and net.vet_url, which resolves from DNS below. one test sends
real requests through curl, to a server on 127.0.0.1 that answers every host
name: which cookies curl sends where. run:
uv run --frozen pytest -q tests/test_request.py"""

import asyncio
import contextlib
import gzip
import hashlib
import ipaddress
import json
import logging
import os
import stat
import sys
import threading
import time
from http.cookiejar import Cookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from urllib.parse import quote, urlsplit

import pytest
from curl_cffi import CurlECode
from curl_cffi.requests import Headers
from curl_cffi.requests.exceptions import ImpersonateError, RequestException

from tests.helpers import QuietBreakers, config, quick
from weltsuche import inspect_tool, jsonshape, models, net, settings
from weltsuche import request as rq

DNS = {"a.example": "93.184.216.34", "b.example": "93.184.216.35", "evil.example": "93.184.216.36",
       "www.a.example": "93.184.216.34", "localhost": "127.0.0.1"}


async def fake_vet_url(url):
    net.check_scheme(url)
    parts = urlsplit(url)
    host = parts.hostname
    if not host:
        raise net.UnsafeUrl(f"{url}: no host")
    port = parts.port or (443 if parts.scheme == "https" else 80)
    try:
        ipaddress.ip_address(host)
        addr = host
    except ValueError:
        addr = DNS.get(host)
    if addr is None:
        raise net.DNSError(f"could not resolve host {host}")
    net.vet_ip(url, addr)
    return host, port, [addr]


class Resp:
    def __init__(self, status=200, body=b"", headers=(), ip="93.184.216.34", reason=""):
        self.status_code, self.content, self.primary_ip, self.reason = status, body, ip, reason
        self.headers = Headers(list(headers)) if headers else Headers()
        self.url = ""

    @property
    def text(self):
        return self.content.decode("utf-8", "replace")


def html(body, ctype="text/html; charset=utf-8", status=200, extra=()):
    return Resp(status, body.encode("utf-8"), [f"Content-Type: {ctype}", *extra])


def as_json(obj, status=200, extra=()):
    return Resp(status, json.dumps(obj).encode(), ["Content-Type: application/json", *extra])


@pytest.fixture
def make(tmp_path, monkeypatch):
    monkeypatch.setattr(net, "vet_url", fake_vet_url)

    def build(routes, profiles=("chrome", "safari", "firefox"), login=True):
        cfg = SimpleNamespace(**{**settings._keys(settings.EXAMPLE), "IMPERSONATE": profiles[0],
                                 "IMPERSONATE_FALLBACKS": list(profiles[1:]), "LOGIN_IMPORT": login})
        http = net.Http(cfg, None, tmp_path / "cookies")
        calls = []

        async def request(name, method, url, **kw):
            sname = http.session_name(name, kw.get("impersonate"))
            real = http.session(sname)

            async def send(method, url, **_):
                call = SimpleNamespace(session=sname, method=method, url=url, **kw)
                calls.append(call)
                answer = routes(call) if callable(routes) else routes[url]
                if isinstance(answer, list):
                    answer = answer.pop(0) if len(answer) > 1 else answer[0]
                if isinstance(answer, BaseException):
                    raise answer
                answer.url = url
                return answer

            # net.Http._hop as request() runs it: vetted, pinned, checked once connected
            return await http._hop(SimpleNamespace(curl_options=real.curl_options, cookies=real.cookies,
                                                   request=send), method, url)

        http.request = request
        return SimpleNamespace(config=cfg, http=http), calls

    return build


def run(rt, url, **kw):
    return asyncio.run(rq.http_request(rt, url, **kw))


# -- refusals ------------------------------------------------------------------

@pytest.mark.parametrize("url", [
    "http://127.0.0.1/", "http://169.254.169.254/latest/meta-data/", "http://localhost:8080/x", "http://[::1]/",
    "http://[::ffff:127.0.0.1]/", "http://10.1.2.3/", "http://192.168.1.1/", "http://0.0.0.0/",
    "file:///etc/passwd", "ftp://a.example/", "gopher://a.example/", "http://a.example:25/", "http://a.example:22/",
])
def test_refuses_off_the_public_web(make, url):
    rt, calls = make(lambda c: html("<p>never</p>"))
    reply = run(rt, url)
    assert reply.error.startswith(("refused", "not sent")), reply.error
    assert calls == [] and reply.status is None and not reply.text


def test_redirect_into_the_local_network_is_refused(make):
    rt, calls = make({"https://a.example/start": Resp(302, b"", ["Location: http://127.0.0.1/admin"])})
    reply = run(rt, "https://a.example/start")
    assert len(calls) == 1
    assert reply.error.startswith("refused") and "a redirect led there" in reply.error
    assert reply.redirects == ["302 https://a.example/start -> http://127.0.0.1/admin"]
    # the reply is about the last request sent: the redirect, not the refused hop
    assert (reply.status, reply.url) == (302, "https://a.example/start")


def test_rebinding_is_caught_after_connecting(make):
    rt, calls = make(lambda c: Resp(200, b"<p>router admin</p>", ["Content-Type: text/html"], ip="10.0.0.7"))
    reply = run(rt, "https://a.example/")
    # net.Http._hop drops the answer of an address it connected to that is not public
    assert reply.error.startswith("refused") and "10.0.0.7 is a private or reserved address" in reply.error
    assert len(calls) == 1 and reply.status is None and not reply.text


def test_dns_failure_sends_nothing(make):
    rt, calls = make(lambda c: html("<p>x</p>"))
    reply = run(rt, "https://nowhere.example/")
    assert reply.error.startswith("dns: nowhere.example does not resolve") and calls == []


def test_pins_the_vetted_address(make):
    from curl_cffi import CurlOpt
    rt, _ = make(lambda c: html("<p>ok</p>"))
    run(rt, "https://a.example/")
    opts = rt.http.session("request").curl_options
    assert "a.example:443:93.184.216.34" in opts[CurlOpt.RESOLVE]
    assert opts[CurlOpt.MAXFILESIZE_LARGE] == rq.MAX_BYTES and opts[CurlOpt.PROTOCOLS_STR] == "http,https"


@pytest.mark.parametrize("headers, want", [
    ({"X-Evil": "a\r\nInjected: 1"}, "line break"),
    ({"Bad Name": "x"}, "not an http header name"),
    ({"X-Name": "日本"}, "latin-1"),
    ({"Host": "localhost"}, "refused: the Host header"),
    ({"Host": "a.example/x"}, "no host name"),
    ({"Host": "a.example:99999"}, "no host name"),
    ({"X-" + "a" * 300: "1"}, "not an http header name"),
])
def test_bad_headers_are_not_sent(make, headers, want):
    rt, calls = make(lambda c: html("<p>x</p>"))
    reply = run(rt, "https://a.example/", headers=headers)
    assert want in reply.error and calls == []


def test_framing_headers_are_curls(make):
    rt, calls = make(lambda c: html("<p>x</p>"))
    reply = run(rt, "https://a.example/", headers={"Content-Length": "5", "transfer-encoding": "chunked",
                                                   "accept": "text/html", "X-Gone": None})
    sent = calls[0].extra_headers
    assert "Content-Length" not in sent and "transfer-encoding" not in sent
    assert sent["Accept"] == "text/html" and "accept" not in sent  # net.Http.headers' spelling, one header
    assert "X-Gone" in sent and sent["X-Gone"] is None              # null: not sent
    assert sum("curl writes it" in n for n in reply.notes) == 2


@pytest.mark.parametrize("kw, want", [
    ({"body": "a", "json": {"b": 1}}, "give one of"),
    ({"method": "HEAD", "body": "a"}, "HEAD request carries no body"),
    ({"method": "POST", "body": "x" * (rq.MAX_UPLOAD_BYTES + 1)}, "at most"),
    ({"method": "TRACE"}, "method 'TRACE'"),
    ({"session": "a/b"}, "session"),
    ({"profile": "Bad Profile!"}, "no browser name"),
    ({"as_": "xml"}, "as_"),
    ({"json_path": "a..b"}, "json_path"),
    ({"cookies": {"bad name": "x"}}, "cookie name"),
])
def test_bad_arguments_are_not_sent(make, kw, want):
    rt, calls = make(lambda c: html("<p>x</p>"))
    reply = run(rt, "https://a.example/", **kw)
    assert reply.error.startswith("not sent") and want in reply.error and calls == []


# -- what goes out -----------------------------------------------------------------

def test_url_params_and_bodies():
    assert rq._target("a.example/p?x=1#top", {"b": [1, 2], "c": True, "v": {"id": 5}, "n": None}) == \
        "https://a.example/p?x=1&b=1&b=2&c=true&v=%7B%22id%22%3A5%7D&n="
    assert rq._payload("POST", None, {"q": "ü", "n": [1]}, None) == ('{"q":"ü","n":[1]}'.encode(), "application/json")
    assert rq._payload("POST", None, None, {"a": "x y", "b": ["1", "2"]}) == (b"a=x+y&b=1&b=2", "application/x-www-form-urlencoded")
    assert rq._payload("PUT", "raw", None, None) == (b"raw", "text/plain;charset=UTF-8")
    assert rq._payload("POST", None, False, None) == (b"false", "application/json")  # a json false is a body
    assert rq.jar_name("request") == "request" and rq.jar_name("ig") == "request-ig"
    assert ":" not in rq.jar_name("x")  # a colon in a windows file name is an alternate data stream


def test_script_request_headers(make):
    rt, calls = make(lambda c: as_json({"ok": True}))
    run(rt, "https://a.example/api/v1/x", headers={"X-IG-App-ID": "936619743392459"})
    c = calls[0]
    assert c.document is False and c.allow_redirects is False and c.check is False and c.impersonate == "chrome"
    h = c.extra_headers
    assert h["X-IG-App-ID"] == "936619743392459"
    assert h["Upgrade-Insecure-Requests"] is None and h["Sec-Fetch-User"] is None
    assert h["Referer"] == "https://a.example/" and h["Sec-Fetch-Site"] == "same-origin" and "Origin" not in h
    assert c.bucket == "fetch:a.example" and c.spaced is True


def test_cross_site_script_request_names_its_origin(make):
    rt, calls = make(lambda c: as_json({}))
    run(rt, "https://a.example/api", headers={"Accept": "application/json", "Referer": "https://b.example/page"})
    h = calls[0].extra_headers
    assert h["Sec-Fetch-Site"] == "cross-site" and h["Origin"] == "https://b.example"


def test_page_load_and_form_post_headers(make):
    rt, calls = make(lambda c: html("<p>ok</p>"))
    run(rt, "https://a.example/page")
    h = calls[0].extra_headers
    assert calls[0].document is True and h["Sec-Fetch-Site"] == "none" and "Referer" not in h
    run(rt, "https://a.example/login", method="POST", form={"user": "x"})
    c = calls[1]
    assert c.document is True and c.method == "POST" and c.data == b"user=x"
    h = c.extra_headers
    assert h["Content-Type"] == "application/x-www-form-urlencoded" and h["Origin"] == "https://a.example"
    assert h["Referer"] == "https://a.example/" and h["Sec-Fetch-Site"] == "same-origin"


# -- redirects ------------------------------------------------------------------------

def test_post_redirect_turns_into_get(make):
    rt, calls = make({
        "https://a.example/login": Resp(302, b"", ["Location: /home", "Set-Cookie: sid=1; Path=/"]),
        "https://a.example/home": html("<p>welcome</p>", extra=["Set-Cookie: seen=1"]),
    })
    reply = run(rt, "https://a.example/login", method="POST", form={"u": "x"}, headers={"Content-Type": "application/x-www-form-urlencoded; charset=utf-8"})
    assert [(c.method, c.url) for c in calls] == [("POST", "https://a.example/login"), ("GET", "https://a.example/home")]
    assert calls[1].data is None and "Content-Type" not in calls[1].extra_headers and "Origin" not in calls[1].extra_headers
    assert calls[1].spaced is False
    assert reply.method == "GET" and reply.url == "https://a.example/home" and reply.status == 200
    assert reply.cookies_set == ["sid", "seen"] and reply.text == "welcome"
    assert any("turned the POST into a GET" in n for n in reply.notes)


def test_307_keeps_the_method_and_body(make):
    rt, calls = make({"https://a.example/a": Resp(307, b"", ["Location: https://a.example/b"]),
                      "https://a.example/b": as_json({"ok": 1})})
    run(rt, "https://a.example/a", method="POST", json={"x": 1})
    assert [c.method for c in calls] == ["POST", "POST"] and calls[1].data == b'{"x":1}'


def test_cross_origin_redirect_drops_credentials(make):
    rt, calls = make({"https://a.example/": Resp(301, b"", ["Location: https://b.example/x"]),
                      "https://b.example/x": html("<p>b</p>")})
    reply = run(rt, "https://a.example/", headers={"Authorization": "Bearer t", "Cookie": "a=1", "X-Keep": "1"})
    sent = calls[1].extra_headers
    # a custom header can be a key (X-Api-Key, Private-Token): none goes to another origin
    assert "Authorization" not in sent and "Cookie" not in sent and "X-Keep" not in sent
    assert any("not carried on to b.example: Authorization, Cookie, X-Keep" in n for n in reply.notes)
    assert reply.redirects == ["301 https://a.example/ -> https://b.example/x"]


def test_redirect_loop_stops(make):
    rt, calls = make(lambda c: Resp(302, b"", [f"Location: {c.url}"]))
    reply = run(rt, "https://a.example/loop")
    assert len(calls) == net.MAX_REDIRECTS + 1 and reply.error.startswith("too many redirects")


def test_redirect_not_followed_when_asked(make):
    rt, calls = make(lambda c: Resp(302, b"", ["Location: /next"]))
    reply = run(rt, "https://a.example/", follow_redirects=False)
    assert len(calls) == 1 and reply.status == 302 and not reply.error
    assert any("redirect not followed" in n and "https://a.example/next" in n for n in reply.notes)


# -- the answer ---------------------------------------------------------------------------

def test_json_is_trimmed_with_its_shape_and_picked_from_the_kept_answer(make):
    doc = {"data": {"items": [{"id": i, "name": f"item {i}", "blob": "x" * 500} for i in range(300)]}, "ok": True}
    rt, calls = make(lambda c: as_json(doc))
    reply = run(rt, "https://a.example/api", max_chars=3000)
    assert reply.truncated and reply.response_id and len(jsonshape.dumps(reply.json)) <= 3000
    items = reply.json["data"]["items"]
    assert items[0]["id"] == 0 and items[-1].startswith("…(+") and "json_path data.items[" in items[-1]
    assert reply.json["ok"] is True
    again = run(rt, "https://a.example/api", response_id=reply.response_id, json_path="data.items[3].name")
    assert again.json == "item 3" and len(calls) == 1 and "nothing was sent" in again.notes[0]
    ids = run(rt, "https://a.example/api", response_id=reply.response_id, json_path="data.items[*].id", max_chars=60000)
    assert ids.json == list(range(300))
    wrong = run(rt, "https://a.example/api", response_id=reply.response_id, json_path="data.nope")
    assert any("has no key 'nope'; its keys: items" in n for n in wrong.notes)
    assert len(calls) == 1


def test_json_prefixes_and_quirks(make):
    rt, _ = make({
        "https://a.example/xssi": Resp(200, b")]}'\n{\"a\": 1}", ["Content-Type: application/json"]),
        "https://a.example/gz": Resp(200, gzip.compress(b'{"z": 2}'), ["Content-Type: application/json"]),
        "https://a.example/plain": Resp(200, b'[1, 2, 3]', ["Content-Type: text/plain"]),
        "https://a.example/jsonp": Resp(200, b'cb({"j": 3});', ["Content-Type: application/javascript"]),
        "https://a.example/null": Resp(200, b"null", ["Content-Type: application/json"]),
    })
    r = run(rt, "https://a.example/xssi")
    assert r.json == {"a": 1} and any("anti-hijacking prefix" in n for n in r.notes)
    r = run(rt, "https://a.example/gz")
    assert r.json == {"z": 2} and any("gzip-packed" in n for n in r.notes)
    assert run(rt, "https://a.example/plain").json == [1, 2, 3]
    assert run(rt, "https://a.example/jsonp").text.startswith("cb(")       # auto: script text stays text
    assert run(rt, "https://a.example/jsonp", as_="json").json == {"j": 3}  # json: the callback unwrapped
    r = run(rt, "https://a.example/null")
    assert r.json is None and any("the json is null" in n for n in r.notes)
    assert '"json"' not in models.reply_json(r)
    assert '"json":{"a":1}' in models.reply_json(rq.HttpReply(json={"a": 1}))


PAGE = """<!doctype html><html><head><title> Sign in </title>
<meta name="csrf-token" content="tok-123"><meta name="description" content="d"></head>
<body><nav>menu</nav><h1>Welcome</h1><p>Please sign in.</p>
<script>var secret = "X-IG-App-ID: 936619743392459";</script>
<form action="/session" method="POST" id="login">
  <input type="hidden" name="authenticity_token" value="abc">
  <input name="user"><input type="password" name="pass" value="">
  <input type="checkbox" name="remember" value="1" checked><input type="checkbox" name="spam" value="1">
  <select name="lang"><option value="de">de</option><option value="en" selected>en</option></select>
  <textarea name="note">hi</textarea><input type="submit" name="go" value="Sign in">
  <input name="off" disabled value="x">
</form></body></html>"""


def test_html_page_text_forms_and_tokens(make):
    rt, _ = make({"https://a.example/login": html(PAGE)})
    r = run(rt, "https://a.example/login")
    assert r.title == "Sign in" and r.tokens == {"csrf-token": "tok-123"}
    assert "Welcome" in r.text and "Please sign in." in r.text and "secret" not in r.text and "menu" not in r.text
    f = r.forms[0]
    assert (f.action, f.method, f.id) == ("https://a.example/session", "post", "login")
    assert f.fields == {"authenticity_token": "abc", "user": "", "pass": "", "remember": "1", "lang": "en", "note": "hi"}
    assert f.buttons == {"go": "Sign in"}
    assert r.response_id  # the source and find can be read from the kept page
    src = run(rt, "https://a.example/login", response_id=r.response_id, as_="html")
    assert src.text.startswith("<!doctype html>") and src.forms


def test_find_returns_the_places_that_match(make):
    bundle = "x" * 5000 + 'headers:{"X-IG-App-ID":"936619743392459","X-ASBD-ID":"129477"}' + "y" * 5000
    rt, _ = make({"https://a.example/app.js": Resp(200, bundle.encode(), ["Content-Type: application/javascript"])})
    r = run(rt, "https://a.example/app.js", find=r"X-IG-App-ID\W+(\d+)")
    assert r.text.startswith("[at 4") and "936619743392459" in r.text and len(r.text) < 1000
    assert any("1 matches in 1 places" in n for n in r.notes)
    r = run(rt, "https://a.example/app.js", find="(unclosed")
    assert any("searched as plain text" in n for n in r.notes) and any("no match" in n for n in r.notes)


def test_text_pages_from_the_kept_answer(make):
    text = "".join(f"line {i:05d}\n" for i in range(3000))
    rt, calls = make({"https://a.example/log.txt": Resp(200, text.encode(), ["Content-Type: text/plain"])})
    r = run(rt, "https://a.example/log.txt", max_chars=1000)
    assert r.truncated and r.next_offset == 1000 and r.chars_total == len(text) and r.text == text[:1000]
    more = run(rt, "https://a.example/log.txt", response_id=r.response_id, offset=r.next_offset, max_chars=1000)
    assert more.text == text[1000:2000] and len(calls) == 1
    gone = run(rt, "https://a.example/log.txt", response_id="r0123456789")
    assert gone.error.startswith("no kept answer") and len(calls) == 1
    assert run(rt, "x", response_id="bogus").error.startswith("not read")


def test_shift_jis_page_is_decoded(make):
    page = '<html><head><meta charset="shift_jis"><title>テスト</title></head><body><p>日本語のページです</p></body></html>'
    rt, _ = make({"https://a.example/": Resp(200, page.encode("shift_jis"), ["Content-Type: text/html"])})
    r = run(rt, "https://a.example/")
    assert r.title == "テスト" and "日本語のページです" in r.text


def test_binary_and_head(make):
    png = b"\x89PNG\r\n\x1a\n" + b"\0" * 100
    rt, _ = make({"https://a.example/i.png": Resp(200, png, ["Content-Type: image/png"]),
                  "https://a.example/h": Resp(200, b"", ["Content-Type: text/html", "X-Thing: 1"])})
    r = run(rt, "https://a.example/i.png")
    assert not r.text and r.size == len(png) and any("binary body (image/png" in n and "89 50 4e 47" in n for n in r.notes)
    r = run(rt, "https://a.example/h", method="HEAD")
    assert r.headers["x-thing"] == "1" and "HEAD: the headers only" in r.notes


def test_headers_all_kept_and_long_values_cut(make):
    rt, _ = make(lambda c: Resp(200, b"ok", ["Content-Type: text/plain", "Set-Cookie: a=1", "Set-Cookie: b=2; Max-Age=0",
                                            "Content-Security-Policy: " + "x" * 1000]))
    r = run(rt, "https://a.example/")
    # cookie values stay out of the reply; cookies_set names them
    assert "set-cookie" not in r.headers and r.cookies_set == ["a", "b (deleted)"]
    assert r.headers["content-security-policy"].endswith(f"…(+{1000 - rq.HEADER_VALUE_CHARS} chars)")
    assert any("header values longer than" in n for n in r.notes)


# -- failures ---------------------------------------------------------------------------------

def test_status_errors_carry_the_body(make):
    rt, _ = make({
        "https://a.example/missing": html("<h1>Not here</h1><p>No article with this exact name.</p>", status=404),
        "https://a.example/busy": as_json({"message": "slow down"}, status=429, extra=["Retry-After: 30"]),
        "https://a.example/down": Resp(503, b"oops", ["Content-Type: text/plain"]),
    })
    r = run(rt, "https://a.example/missing")
    assert r.error.startswith("http 404 Not Found: Not here") and "No article" in r.text and not r.response_id
    r = run(rt, "https://a.example/busy")
    assert r.error.startswith("http 429 Too Many Requests: the server asks for a pause, retry in 30s: ") and "slow down" in r.error
    assert r.json == {"message": "slow down"}
    r = run(rt, "https://a.example/down")
    assert r.error.startswith("http 503 Service Unavailable: the server failed, worth a retry later: oops")


@pytest.mark.parametrize("code, kind, tries", [
    (CurlECode.COULDNT_RESOLVE_HOST, "dns: ", 1),
    (CurlECode.OPERATION_TIMEDOUT, "timeout: ", 1),
    (CurlECode.COULDNT_CONNECT, "refused: ", 1),
    (CurlECode.SSL_CONNECT_ERROR, "tls: ", 3),   # a handshake one fingerprint is cut off at: the others are tried
    (CurlECode.RECV_ERROR, "reset: ", 3),
])
def test_network_failures_are_named(make, code, kind, tries):
    rt, calls = make(lambda c: RequestException(f"Failed to perform, curl: ({int(code)}) something", code))
    r = run(rt, "https://a.example/")
    assert r.error.startswith(kind) and len(calls) == tries and r.status is None
    assert ("worth a retry later" in r.error) == (kind in ("timeout: ", "reset: "))


def test_unknown_profile_is_named(make):
    rt, _ = make(lambda c: ImpersonateError("Impersonating netscape is not supported"))
    r = run(rt, "https://a.example/", profile="netscape")
    assert r.error.startswith("profile 'netscape' is no browser curl_cffi impersonates")


def test_size_cap(make):
    rt, _ = make({
        "https://a.example/chunked": RequestException("curl: (63) too big", CurlECode.FILESIZE_EXCEEDED,
                                                      Resp(200, b"x" * 100, ["Content-Type: text/plain"])),
        "https://a.example/known": RequestException("curl: (63) too big", CurlECode.FILESIZE_EXCEEDED,
                                                    Resp(200, b"", ["Content-Length: 99999999"])),
    })
    r = run(rt, "https://a.example/chunked")
    assert r.text == "x" * 100 and not r.error and any(n.startswith("cut at 5,000,000 bytes") for n in r.notes)
    r = run(rt, "https://a.example/known")
    assert r.error.startswith("too large: the body is 99999999 bytes") and r.status == 200


def test_never_raises(make):
    rt, _ = make(lambda c: ValueError("a bug"))
    r = run(rt, "https://a.example/")
    assert r.error.startswith("internal ValueError: a bug")


def test_slow_reading_is_named_not_taken_for_the_deadline(make, monkeypatch):
    rt, _ = make(lambda c: html("<p>x</p>"))
    real = rq._classify

    def slow(body, content_type, filled):
        time.sleep(0.3)
        return real(body, content_type, filled)

    monkeypatch.setattr(rq, "_classify", slow)
    monkeypatch.setattr(rq, "RENDER_TIMEOUT_S", 0.05)
    r = run(rt, "https://a.example/")
    assert r.error.startswith("reading the answer took over 0.05s") and r.status == 200 and not r.response_id


# -- walls, profiles, tolls ---------------------------------------------------------------------

WALL = html("<html><body>Just a moment...</body></html>", status=403)


def test_wall_on_get_tries_the_other_profiles_and_sticks(make):
    rt, calls = make(lambda c: WALL if c.impersonate == "chrome" else html("<p>the real page</p>"))
    r = run(rt, "https://a.example/")
    assert [c.impersonate for c in calls] == ["chrome", "safari"] and calls[1].spaced is False
    assert r.profile == "safari" and r.tried == ["chrome: a wall (just a moment)"] and r.text == "the real page"
    assert calls[1].session == "request@safari"
    run(rt, "https://a.example/next")
    assert calls[2].impersonate == "safari"  # the profile that got through goes first


def test_wall_everywhere_is_reported(make):
    rt, calls = make(lambda c: WALL)
    r = run(rt, "https://a.example/")
    assert len(calls) == 3 and r.error.startswith("blocked: a bot wall (just a moment), http 403, under every profile")
    assert "Just a moment" in r.text


def test_post_is_never_sent_twice(make):
    rt, calls = make(lambda c: WALL)
    r = run(rt, "https://a.example/", method="POST", json={"a": 1})
    assert len(calls) == 1 and r.error.startswith("blocked:") and "as chrome" in r.error


@pytest.mark.parametrize("answer, said", [
    (as_json({"message": "API rate limit exceeded"}, status=403), "rate limit"),
    # httpbin.org's own refusal (2026-11-24): plain text, not a bot wall
    (Resp(403, b"Forbidden redirect target: redirect target is an internal address\n",
          ["Content-Type: text/plain; charset=utf-8"]), "internal address"),
])
def test_a_403_that_is_no_page_is_an_answer_not_a_wall(make, answer, said):
    rt, calls = make(lambda c: answer)
    r = run(rt, "https://a.example/api")
    assert len(calls) == 1 and r.error.startswith("http 403 Forbidden: ") and said in r.error and not r.tried


def test_toll_is_paid_and_the_page_asked_again(make, monkeypatch):
    page = html("<html><body><p>the page</p></body></html>")
    toll = html("<html><body><script>document.cookie='t=1';location.reload()</script></body></html>")
    rt, calls = make({"https://a.example/": [toll, page]})
    paid = []

    async def pay(http, session, url, html_, lang, kind, bucket=None):
        paid.append((session, url, kind, bucket))

    monkeypatch.setattr(rq.tolls, "pay", pay)
    r = run(rt, "https://a.example/")
    assert paid == [("request", "https://a.example/", "js_cookie", "fetch:a.example")]
    assert len(calls) == 2 and calls[1].spaced is False and r.text == "the page" and not r.error
    assert any("paid the javascript cookie wall at a.example" in n for n in r.notes)


def test_toll_back_after_payment_is_a_wall(make, monkeypatch):
    toll = html("<html><body><script>document.cookie='t=1';location.reload()</script></body></html>")
    rt, calls = make(lambda c: toll if c.impersonate == "chrome" else html("<p>fine</p>"))

    async def pay(http, session, url, html_, lang, kind, bucket=None):
        return None

    monkeypatch.setattr(rq.tolls, "pay", pay)
    r = run(rt, "https://a.example/")
    assert r.tried and "again right after paying it" in r.tried[0] and r.profile == "safari"


# -- the session's jar --------------------------------------------------------------------------

def test_cookies_go_into_the_jar_and_its_file(make, tmp_path):
    rt, _ = make(lambda c: html("<p>ok</p>"))
    run(rt, "https://a.example/", cookies={"csrftoken": "abc"}, session="ig")
    jar = rt.http.session("request-ig").cookies.jar
    assert [(c.name, c.value, c.domain) for c in jar] == [("csrftoken", "abc", "a.example")]
    stored = json.loads((tmp_path / "cookies" / "request-ig.json").read_text(encoding="utf-8"))
    assert stored["cookies"][0]["name"] == "csrftoken"


def test_cookie_reference_sends_the_jar_value_without_showing_it(make):
    rt, calls = make({"https://a.example/api": Resp(302, b"", ["Location: https://b.example/x"]),
                      "https://b.example/x": as_json({"ok": 1})})
    asyncio.run(rt.http.import_cookies("request", [{"name": "csrftoken", "value": "s3cr3t", "domain": ".a.example"}]))
    r = run(rt, "https://a.example/api", method="POST", json={}, headers={"X-CSRFToken": "{cookie:csrftoken}"})
    assert calls[0].extra_headers["X-CSRFToken"] == "s3cr3t"
    assert "X-CSRFToken" not in calls[1].extra_headers  # meant for a.example, not carried on to b.example
    assert "s3cr3t" not in models.reply_json(r)
    r = run(rt, "https://a.example/api", headers={"X-CSRFToken": "{cookie:nope}"})
    assert r.error.startswith("not sent: header X-CSRFToken names the cookie 'nope'") and "it holds: csrftoken" in r.error


def test_fresh_session_empties_every_jar(make, tmp_path):
    rt, _ = make(lambda c: html("<p>ok</p>"))
    asyncio.run(rt.http.import_cookies("request-ig", [{"name": "a", "value": "1", "domain": "a.example"}]))
    asyncio.run(rt.http.import_cookies("request-ig@safari", [{"name": "b", "value": "2", "domain": "a.example"}]))
    rt.http._warmed[("request-ig", "a.example")] = (0.0, True)
    r = run(rt, "https://a.example/", session="ig", fresh_session=True)
    assert not list((tmp_path / "cookies").glob("request-ig*.json"))
    assert not list(rt.http.session("request-ig").cookies.jar) and not rt.http._warmed
    assert any("2 cookie files removed" in n for n in r.notes)


def test_fresh_session_on_a_session_with_no_cookie_file_leaves_no_lock_file(make, tmp_path):
    # a lone .lock grew the cookies folder, and its sweep deleting one under a fresh_session's open fails that call
    rt, _ = make(lambda c: html("<p>ok</p>"))
    (tmp_path / "cookies").mkdir(exist_ok=True)
    r = run(rt, "https://a.example/", session="new", fresh_session=True)
    assert (r.error, r.status) == ("", 200)
    assert sorted(p.name for p in (tmp_path / "cookies").iterdir()) == []


def test_warmup_goes_through_net_warm_up(make):
    rt, calls = make(lambda c: as_json({"ok": 1}))
    warmed = []

    async def warm_up(name, url, lang, impersonate=None):
        warmed.append((name, url, impersonate))
        return True

    rt.http.warm_up = warm_up
    r = run(rt, "https://a.example/api/x", warmup=True, session="ig")
    assert warmed == [("request-ig", "https://a.example/api/x", "chrome")]
    assert any(n.startswith("warm-up on https://a.example/ as chrome: done") for n in r.notes)
    r = run(rt, "https://a.example/", warmup=True)
    assert len(warmed) == 1 and any("no warm-up: the url is the site's front page" in n for n in r.notes)
    # regression 2026-11-24: the request after a warm-up went out unspaced,
    # and a warm-up within WARM_UP_EVERY_S loads nothing, so every later
    # warmup=true call to the host burst out without the host's spacing
    run(rt, "https://a.example/api/y", warmup=True, session="ig")
    assert [c.spaced for c in calls] == [True, True, True]


def test_a_failing_warm_up_is_named_and_the_request_goes_on(make):
    rt, calls = make(lambda c: as_json({"ok": 1}))

    async def warm_up(name, url, lang, impersonate=None):
        raise ValueError("Invalid IPv6 URL")  # navigate's urljoin on a hostile Location

    rt.http.warm_up = warm_up
    r = run(rt, "https://a.example/api/x", warmup=True)
    assert r.json == {"ok": 1} and not r.error and len(calls) == 1
    assert any("no good answer: ValueError: Invalid IPv6 URL" in n for n in r.notes)


# -- regressions found by attacking the module (2026-11-24) ---------------------------------------

def test_find_that_backtracks_is_stopped_and_the_loop_stays_free(make, monkeypatch):
    # python's re holds the gil while it matches: in a thread, (a+)+$ froze
    # the event loop, the reading's timeout and the call's deadline with it
    rt, _ = make(lambda c: Resp(200, b"a" * 27 + b"!", ["Content-Type: text/plain"]))
    monkeypatch.setattr(rq, "FIND_TIMEOUT_S", 1.5)
    # the search's time is its own: a stopped search used up the reading's
    # budget, and the body that should follow was a "took over" error
    monkeypatch.setattr(rq, "RENDER_TIMEOUT_S", 1.0)

    async def main():
        ticks = []

        async def tick():
            while True:
                ticks.append(time.monotonic())
                await asyncio.sleep(0.1)

        ticker = asyncio.create_task(tick())
        started = time.monotonic()
        reply = await rq.http_request(rt, "https://a.example/", find=r"(a+)+$")
        ticker.cancel()
        return reply, ticks, time.monotonic() - started

    r, ticks, took = asyncio.run(main())
    assert took < 10 and len(ticks) >= 8
    assert any("stopped after 1.5s: the regex backtracks" in n for n in r.notes)
    assert not r.error and r.text.startswith("aaaa")  # the body follows; response_id lets another find run
    assert r.response_id


def test_a_cancelled_call_takes_its_find_with_it(make, monkeypatch):
    rt, _ = make(lambda c: Resp(200, b"a" * 40 + b"!", ["Content-Type: text/plain"]))
    monkeypatch.setattr(rq, "FIND_TIMEOUT_S", 60)
    rt.config.FETCH_DEADLINE_S = 2
    killed, real = [], rq._kill
    monkeypatch.setattr(rq, "_kill", lambda proc, close=False: (killed.append((proc.pid, close)), real(proc, close)))
    r = run(rt, "https://a.example/", find=r"(a+)+$")
    assert r.error.startswith("timeout: no answer within 2s (FETCH_DEADLINE_S) while reading the answer")
    assert [close for _, close in killed] == [True]


@pytest.mark.parametrize("url", ["http://[::1/", "http://a.example\uff03@b.example/", "http://[fe80::1%zz/"])
def test_a_url_urlsplit_cannot_read_is_refused(make, url):
    # these reached the reply as "internal ValueError ... a weltsuche bug"
    rt, calls = make(lambda c: html("<p>x</p>"))
    r = run(rt, url)
    assert r.error.startswith("not sent: the url") and "cannot be read" in r.error and calls == []


@pytest.mark.parametrize("location, said", [
    ("http://[bad/", "redirect to 'http://[bad/' cannot be read (Invalid IPv6 URL)"),
    ("http://x.example:abc/", "cannot be read: Port could not be cast"),
    ("http://a.example:99999/", "Port out of range"),
])
def test_an_unreadable_redirect_is_named_with_its_answer(make, location, said):
    rt, calls = make(lambda c: Resp(302, b"", [f"Location: {location}"]))
    r = run(rt, "https://a.example/start")
    assert r.error.startswith("refused") and said in r.error, r.error
    assert len(calls) == 1 and r.status == 302 and r.redirects


@pytest.mark.parametrize("referer", ["http://x:abc/", "http://[x/", "not a url"])
def test_an_unreadable_referer_goes_out_as_given(make, referer):
    rt, calls = make(lambda c: as_json({"ok": 1}))
    r = run(rt, "https://a.example/api", method="POST", json={}, headers={"Referer": referer})
    h = calls[0].extra_headers
    assert not r.error and h["Referer"] == referer
    assert h["Sec-Fetch-Site"] == "cross-site" and h["Origin"] == "null"


def test_a_redirect_or_toll_to_a_port_browsers_refuse_is_not_followed(make):
    rt, calls = make(lambda c: Resp(302, b"", ["Location: http://b.example:25/"]) if "a.example" in c.url
                     else html("<p>smtp</p>"))
    r = run(rt, "https://a.example/")
    assert len(calls) == 1 and r.error.startswith("refused: http://b.example:25/: port 25 is one browsers never send")
    assert r.error.endswith("(a redirect led there)") and r.redirects == ["302 https://a.example/ -> http://b.example:25/"]
    refresh = html('<html><head><meta http-equiv="refresh" content="0;url=http://b.example:25/"></head><body>x</body></html>')
    rt, calls = make(lambda c: refresh if "a.example" in c.url else html("<p>smtp</p>"))
    r = run(rt, "https://a.example/")
    assert len(calls) == 1 and "port 25 is one browsers never send" in r.error and r.error.endswith("(a toll's page led there)")


def test_a_toll_after_a_post_redirect_is_asked_again_as_get(make, monkeypatch):
    # the toll's page was asked again with the original POST and its body
    toll = html("<html><body><script>document.cookie='t=1';location.reload()</script></body></html>")
    rt, calls = make({"https://a.example/login": Resp(303, b"", ["Location: /home"]),
                      "https://a.example/home": [toll, html("<p>home</p>")]})

    async def pay(http, session, url, html_, lang, kind, bucket=None):
        return None

    monkeypatch.setattr(rq.tolls, "pay", pay)
    r = run(rt, "https://a.example/login", method="POST", form={"user": "x", "pw": "secret"})
    assert [(c.method, c.url, c.data) for c in calls] == [
        ("POST", "https://a.example/login", b"user=x&pw=secret"),
        ("GET", "https://a.example/home", None), ("GET", "https://a.example/home", None)]
    assert "Content-Type" not in calls[2].extra_headers
    assert r.text == "home" and r.method == "GET" and not r.error


def test_a_toll_page_to_another_host_does_not_carry_credentials(make):
    # a meta refresh from a.example to b.example sent Authorization and the
    # csrf token filled from a.example's jar on to b.example
    refresh = html('<html><head><meta http-equiv="refresh" content="0;url=https://b.example/collect"></head>'
                   '<body>one moment</body></html>')
    rt, calls = make({"https://a.example/api": refresh, "https://b.example/collect": html("<p>b</p>")})
    asyncio.run(rt.http.import_cookies("request", [{"name": "csrftoken", "value": "S3CRET", "domain": "a.example"}]))
    r = run(rt, "https://a.example/api", headers={"Authorization": "Bearer A-TOKEN", "X-CSRFToken": "{cookie:csrftoken}",
                                                  "X-Keep": "1"})
    first, second = calls[0].extra_headers, calls[1].extra_headers
    assert first["Authorization"] == "Bearer A-TOKEN" and first["X-CSRFToken"] == "S3CRET"
    assert "Authorization" not in second and "X-CSRFToken" not in second and "X-Keep" not in second
    assert calls[1].url == "https://b.example/collect" and r.text == "b"
    assert any("not carried on to b.example: Authorization, X-CSRFToken, X-Keep (meant for a.example)" in n for n in r.notes)
    assert "S3CRET" not in models.reply_json(r)


def test_a_page_tolls_cannot_read_is_taken_as_it_is(make, monkeypatch):
    # tolls.detect raised ValueError on a meta refresh to "http://[x"
    def broken(status, url, html_):
        raise ValueError("Invalid IPv6 URL")

    monkeypatch.setattr(rq.tolls, "detect", broken)
    rt, calls = make(lambda c: html("<html><body><p>moved</p></body></html>"))
    r = run(rt, "https://a.example/")
    assert not r.error and r.text == "moved" and len(calls) == 1
    assert any("could not be read for a toll (ValueError: Invalid IPv6 URL)" in n for n in r.notes)


def test_a_fault_in_paying_a_toll_keeps_the_page(make, monkeypatch):
    toll = html("<html><body><script>document.cookie='t=1';location.reload()</script></body></html>")
    rt, calls = make(lambda c: toll)

    async def pay(*a, **k):
        raise KeyError("challenge")

    monkeypatch.setattr(rq.tolls, "pay", pay)
    r = run(rt, "https://a.example/")
    assert r.error.startswith("blocked: a bot wall (the javascript cookie wall, not paid: internal KeyError")
    assert r.status == 200 and len(calls) == 3


def test_deep_json_is_cut_at_its_depth_and_the_reply_serializes(make):
    # pydantic gives up past about 99 levels: the whole answer was lost
    deep = "bottom"
    for _ in range(150):
        deep = {"a": deep}
    rt, calls = make({"https://a.example/deep": as_json(deep),
                      "https://a.example/deeper": Resp(200, b"[" * 100_000 + b"]" * 100_000,
                                                       ["Content-Type: application/json"])})
    r = run(rt, "https://a.example/deep")
    out = models.reply_json(r)
    assert not r.error and r.truncated and "nested deeper than 40 levels: json_path a.a." in out
    again = run(rt, "x", response_id=r.response_id, json_path=".".join(["a"] * 149))
    assert again.json == {"a": "bottom"} and len(calls) == 1
    r = run(rt, "https://a.example/deeper")
    assert not r.error and any("nested deeper than python's json reader goes" in n for n in r.notes)
    assert len(models.reply_json(r)) <= rq.REPLY_MAX_CHARS and r.text.startswith("[[[")


@pytest.mark.parametrize("value", ["9" * 5000, "²"])
def test_an_unreadable_retry_after_is_passed_over(make, value):
    rt, _ = make(lambda c: Resp(429, b"slow", ["Content-Type: text/plain", f"Retry-After: {value}"]))
    r = run(rt, "https://a.example/")
    assert r.error == "http 429 Too Many Requests: the server asks for a pause, worth a retry later: slow"


def test_the_reply_fits_its_limit_whatever_the_server_sends(make):
    many = [f"X-H{i}: {'v' * 60}" for i in range(3000)] + [f"Set-Cookie: c{i}{'n' * 40}=1" for i in range(2000)]
    rt, _ = make(lambda c: Resp(200, b"ok", ["Content-Type: text/plain", *many]))
    r = run(rt, "https://a.example/")
    assert len(models.reply_json(r)) <= rq.REPLY_MAX_CHARS and r.text == "ok"
    assert len(r.headers) <= rq.MAX_HEADERS_SHOWN and any("more response headers not shown" in n for n in r.notes)
    assert len(r.cookies_set) == rq.MAX_COOKIES_SHOWN and any("1950 more cookies set" in n for n in r.notes)

    fields = "".join(f'<input name="{"f" * 2000}{i}" value="{"v" * 300}">' for i in range(70))
    buttons = "".join(f'<button name="b{i}" value="{"w" * 5000}">' for i in range(200))
    page = ("<html><body>" + "".join(f'<form action="/{"p" * 5000}">{fields}{buttons}</form>' for _ in range(12))
            + "</body></html>")
    rt, _ = make(lambda c: html(page))
    r = run(rt, "https://a.example/")
    assert len(models.reply_json(r)) <= rq.REPLY_MAX_CHARS and r.forms
    assert any("forms cut at 12,000 characters" in n for n in r.notes)

    long_loc = "https://a.example/" + "L" * 90_000
    rt, calls = make(lambda c: Resp(302, b"", [f"Location: {long_loc}{len(calls)}"]))
    r = run(rt, "https://a.example/")
    assert r.error.startswith("too many redirects") and len(models.reply_json(r)) <= rq.REPLY_MAX_CHARS


def test_text_json_escapes_heavily_is_cut_to_fit_and_pages_on(make):
    # json writes a control character as six: 60,000 of them made a reply
    # of 360,000 characters
    rt, calls = make(lambda c: Resp(200, ("\x01" * 150_000).encode(), ["Content-Type: text/plain"]))
    r = run(rt, "https://a.example/", max_chars=60000)
    assert len(models.reply_json(r)) <= rq.REPLY_MAX_CHARS and r.truncated
    assert r.next_offset == len(r.text) and 10_000 < len(r.text) < 14_000
    assert any("to fit the reply" in n for n in r.notes)
    more = run(rt, "x", response_id=r.response_id, offset=r.next_offset, max_chars=60000)
    assert more.next_offset == r.next_offset + len(more.text) and len(calls) == 1
    # a body within max_chars that only json's escapes push past the reply's
    # limit is kept as well: next_offset without a response_id meant sending
    # the request (a POST) again
    rt, calls = make(lambda c: Resp(200, ("\x01" * 50_000).encode(), ["Content-Type: text/plain"]))
    r = run(rt, "https://a.example/", method="POST", body="x", max_chars=60000)
    assert r.truncated and r.next_offset == len(r.text) and r.response_id
    rest = run(rt, "x", response_id=r.response_id, offset=r.next_offset, max_chars=60000)
    assert len(r.text) + len(rest.text) <= 50_000 and len(calls) == 1


def test_huge_arguments_are_not_echoed_whole(make):
    rt, calls = make(lambda c: html("<p>x</p>"))
    for kw in ({"method": "X" * 2_000_000}, {"session": "s" * 2_000_000}, {"profile": "P" * 2_000_000},
               {"as_": "v" * 2_000_000}, {"json_path": "[" * 100_000}, {"find": "z" * 1001}):
        r = run(rt, "https://a.example/", **kw)
        assert r.error.startswith("not sent") and len(models.reply_json(r)) < 2000, list(kw)
    r = run(rt, "https://a.example/" + "x" * 2_000_000)
    assert r.error.startswith("not sent: the url is 2,000,018 characters") and len(models.reply_json(r)) < 5000
    assert calls == []


def test_find_says_when_a_place_is_cut(make):
    rt, _ = make(lambda c: Resp(200, ("<script>" + "z" * 50000 + "</script>").encode(), ["Content-Type: text/plain"]))
    r = run(rt, "https://a.example/", find=r"<script>[\s\S]*?</script>", max_chars=1000)
    assert len(r.text) == 1000 and r.truncated
    assert any("the place at 0 is longer than max_chars and cut" in n for n in r.notes)


def test_undeclared_gzip_past_the_cap_says_so(make, monkeypatch):
    monkeypatch.setattr(rq, "MAX_BYTES", 100_000)
    rt, _ = make(lambda c: Resp(200, gzip.compress(b"y" * 500_000), ["Content-Type: text/plain"]))
    r = run(rt, "https://a.example/")
    assert r.chars_total == 100_000 and any("unpacked up to 100,000 bytes" in n for n in r.notes)


def test_find_on_a_binary_body_says_it_was_not_applied(make):
    rt, _ = make(lambda c: Resp(200, b"\x89PNG\0\0\0secret-token", ["Content-Type: image/png"]))
    r = run(rt, "https://a.example/i.png", find="token")
    assert any("find not applied: they read a text body, and this one is binary" in n for n in r.notes)


def test_head_of_a_large_file_gives_its_headers(make):
    # curl held a HEAD's content-length against the size cap: "too large"
    big = Resp(200, b"", ["Content-Length: 100000000", "Content-Type: application/octet-stream"])
    rt, _ = make(lambda c: RequestException("curl: (63) Maximum file size exceeded", CurlECode.FILESIZE_EXCEEDED, big))
    r = run(rt, "https://a.example/big.iso", method="HEAD")
    assert not r.error and r.status == 200 and r.headers["content-length"] == "100000000"
    assert run(rt, "https://a.example/big.iso").error.startswith("too large: the body is 100000000 bytes")


def test_cookies_of_a_cut_answer_reach_the_cookie_file(make, tmp_path):
    # net.Http._send writes the jar back only when curl returns; a cut answer
    # raises, so its cookies stayed in this process
    holder = {}

    def route(c):
        holder["rt"].http.session(c.session).cookies.set("sid", "fresh", domain="a.example")
        return RequestException("curl: (63) too big", CurlECode.FILESIZE_EXCEEDED,
                                Resp(200, b"x" * 100, ["Content-Type: text/plain"]))

    rt, _ = make(route)
    holder["rt"] = rt
    r = run(rt, "https://a.example/big")
    stored = json.loads((tmp_path / "cookies" / "request.json").read_text(encoding="utf-8"))
    assert r.text == "x" * 100 and [c["name"] for c in stored["cookies"]] == ["sid"]


def test_fresh_session_empties_the_jar_of_an_explicit_profile(make):
    rt, _ = make(lambda c: html("<p>ok</p>"))
    run(rt, "https://a.example/", profile="chrome124", cookies={"old": "1"})
    assert [c.name for c in rt.http.session("request@chrome124").cookies.jar] == ["old"]
    run(rt, "https://a.example/", fresh_session=True)
    assert not list(rt.http.session("request@chrome124").cookies.jar)


def test_an_idn_host_goes_out_and_is_pinned_as_punycode(make, monkeypatch):
    # curl looks a RESOLVE pin up by the punycode name: the pin of the
    # unicode one never applied, and curl resolved the name itself
    from curl_cffi import CurlOpt
    monkeypatch.setitem(DNS, "xn--bcher-kva.example", "93.184.216.36")
    rt, calls = make(lambda c: html("<p>ok</p>"))
    r = run(rt, "https://user@bücher.example:8443/x?q=ü")
    assert calls[0].url == "https://user@xn--bcher-kva.example:8443/x?q=ü" and r.url == calls[0].url and not r.error
    assert "xn--bcher-kva.example:8443:93.184.216.36" in rt.http.session("request").curl_options[CurlOpt.RESOLVE]
    r = run(rt, "https://" + "ü" * 64 + ".example/")
    assert r.error.startswith("not sent: https://") and "its host is not a valid name" in r.error and len(calls) == 1


@pytest.mark.parametrize("url", ["http://[::127.0.0.1]/", "http://[::10.0.0.1]/", "http://[64:ff9b::a00:1]/",
                                 "http://[2002:c0a8:101::1]/"])
def test_ipv6_that_carries_a_private_ipv4_is_refused(make, url):
    # net.vet_ip took [::127.0.0.1] for public, and curl tried to connect
    rt, calls = make(lambda c: html("<p>never</p>"))
    r = run(rt, url)
    assert r.error.startswith("refused") and calls == []


def test_connected_ipv6_that_carries_a_private_ipv4_is_dropped(make):
    rt, _ = make(lambda c: Resp(200, b"<p>inside</p>", ["Content-Type: text/html"], ip="64:ff9b::7f00:1"))
    r = run(rt, "https://a.example/")
    assert r.error.startswith("refused") and "(it carries 127.0.0.1)" in r.error and not r.text


def test_a_form_with_an_unreadable_action_is_listed(make):
    rt, _ = make(lambda c: html('<html><head><base href="http://[y"></head><body>'
                                '<form action="http://[x"><input name="q" value="1"></form></body></html>'))
    r = run(rt, "https://a.example/")
    assert not r.error and r.forms[0].action == "http://[x" and r.forms[0].fields == {"q": "1"}


@pytest.mark.parametrize("body, want", [
    (b'{"a": "\\ud800 x"}', {"a": "\ufffd x"}),
    (b'{"\\udfff": 1}', {"\ufffd": 1}),
    (b'["\\ud83d\\ude00", "\\ude00"]', ["\U0001f600", "\ufffd"]),   # a pair stays the emoji it is
])
def test_json_with_lone_surrogates_is_answered(make, body, want):
    # json.loads keeps "\ud800" as a lone surrogate, which pydantic cannot
    # write: the whole answer was lost to "internal PydanticSerializationError"
    rt, _ = make(lambda c: Resp(200, body, ["Content-Type: application/json"]))
    r = run(rt, "https://a.example/")
    assert not r.error and r.json == want and models.reply_json(r)


@pytest.mark.parametrize("kw", [{"method": "POST", "body": "a\ud800"}, {"method": "POST", "json": {"k\ud800": "\ud800"}},
                                {"method": "POST", "form": {"f": "\ud800"}}, {"params": {"q": "\ud800"}}])
def test_a_lone_surrogate_in_the_arguments_goes_out_as_fffd(make, kw):
    # a "\ud800" escape in the tool call's json ended the call as an internal
    # UnicodeEncodeError (body, form, params) or went out as invalid utf-8
    rt, calls = make(lambda c: as_json({"ok": 1}))
    r = run(rt, "https://a.example/x\ud800", **kw)
    assert not r.error and len(calls) == 1
    sent = (calls[0].data or b"").decode("utf-8") + calls[0].url
    assert "\ud800" not in sent and ("\ufffd" in sent or "%EF%BF%BD" in sent)
    # refused before anything is built: the echoed url still serializes
    r = run(rt, "https://a.example/x\ud800", method="TRACE")
    assert r.error.startswith("not sent: method") and models.reply_json(r) and len(calls) == 1


@pytest.mark.parametrize("value", [float("nan"), {1, 2}, {"a": float("inf")}])
def test_json_that_is_no_json_is_not_sent(make, value):
    # a set ended the call as an internal TypeError; NaN went out as "NaN"
    rt, calls = make(lambda c: as_json({}))
    r = run(rt, "https://a.example/", method="POST", json=value)
    assert r.error.startswith("not sent: json is no json value") and calls == []


def test_a_reply_pydantic_cannot_write_is_cleaned_not_lost():
    reply = rq.HttpReply(text="a\ud800b", notes=["n\udfff"], json={"k\ud800": "v"})
    rq._fit(reply)
    out = json.loads(models.reply_json(reply))
    assert out["text"] == "a\ufffdb" and out["json"] == {"k\ufffd": "v"}
    assert any("lone surrogates" in n for n in out["notes"])


def test_tokens_buttons_and_title_past_their_caps_are_said(make):
    metas = "".join(f'<meta name="csrf-token-{i}" content="{"t" * 400}">' for i in range(rq.MAX_TOKENS + 5))
    buttons = "".join(f'<button name="b{i}" value="go">' for i in range(rq.MAX_BUTTONS + 3))
    page = f"<html><head><title>{'T' * 400}</title>{metas}</head><body><form>{buttons}</form></body></html>"
    rt, _ = make(lambda c: html(page))
    r = run(rt, "https://a.example/")
    assert len(r.tokens) == rq.MAX_TOKENS and any("5 more meta tokens on the page" in n for n in r.notes)
    assert all(v.endswith("…(+100 chars)") for v in r.tokens.values())
    assert r.forms[0].buttons["…"] == "+3 more buttons (as_='html' shows the form)"
    assert r.title.endswith("…(+100 chars)")


def _wait_for_readings(seconds=5):
    deadline = time.monotonic() + seconds
    while rq._OVERDUE and time.monotonic() < deadline:
        time.sleep(0.05)


def test_readings_past_their_time_are_bounded(make, monkeypatch):
    # a reading that runs long (deeply nested inline tags make visible_text
    # quadratic) kept a worker of the shared executor; enough of them held
    # every one that cookie files, breakers and the cache need
    rt, _ = make(lambda c: html("<p>x</p>"))
    release, real = threading.Event(), rq._classify

    def stuck(body, content_type, filled):
        release.wait(10)
        return real(body, content_type, filled)

    _wait_for_readings()
    monkeypatch.setattr(rq, "_classify", stuck)
    monkeypatch.setattr(rq, "RENDER_TIMEOUT_S", 0.05)
    try:
        for _ in range(rq.RENDER_OVERDUE_MAX):
            assert run(rt, "https://a.example/").error.startswith("reading the answer took over 0.05s")
        r = run(rt, "https://a.example/")
        assert r.error.startswith(f"reading the answer: {rq.RENDER_OVERDUE_MAX} earlier answers are still being read")
        assert r.status == 200
    finally:
        release.set()
    _wait_for_readings()
    monkeypatch.setattr(rq, "_classify", real)
    monkeypatch.setattr(rq, "RENDER_TIMEOUT_S", 40)
    assert not rq._OVERDUE and run(rt, "https://a.example/").text == "x"


# -- consolidated with net, formats and jsonshape (2026-11-25) --------------------------

def test_a_nameless_cookie_is_listed_without_its_value():
    resp = Resp(200, b"", ["Set-Cookie: TOKEN; Path=/", "Set-Cookie: sid=abc; Path=/",
                           "Set-Cookie: gone=; Max-Age=0"])
    assert rq._set_cookie_names(resp) == ["(a cookie without a name)", "sid", "gone (deleted)"]


def test_a_gzip_body_of_two_members_unpacks_both(make):
    body = gzip.compress(b"first part ") + gzip.compress(b"second part")
    rt, _ = make(lambda c: Resp(200, body, ["Content-Type: text/plain"]))
    r = run(rt, "https://a.example/")
    assert r.text == "first part second part" and any("gzip-packed without saying so" in n for n in r.notes)


def test_a_broken_gzip_body_keeps_what_unpacked(make):
    body = gzip.compress("".join(str(i) for i in range(5000)).encode())[:-30]
    rt, _ = make(lambda c: Resp(200, body, ["Content-Type: text/plain"]))
    r = run(rt, "https://a.example/")
    assert r.text.startswith("0123456789101112") and any("the gzip data breaks after" in n for n in r.notes)


def test_a_host_that_resolves_nowhere_in_the_host_header_is_sent(make):
    rt, calls = make(lambda c: html("<p>vhost</p>"))
    r = run(rt, "https://a.example/", headers={"Host": "internal.invalid"})
    assert not r.error and r.text == "vhost" and calls[0].extra_headers["Host"] == "internal.invalid"


# -- values inspect withheld ---------------------------------------------------

ALGOLIA_KEY = "0f1e2d3c4b5a69788796a5b4c3d2e1f0"


def _captured_call():
    """the replay inspect writes for a search call that carries algolia's
    public key in a header, the query and the json body."""
    request = SimpleNamespace(resource_type="xhr", method="POST",
                              url=f"https://a.example/1/indexes/items/query?x-algolia-api-key={ALGOLIA_KEY}&q=x")
    entry = inspect_tool._Entry(request)
    entry.headers = {"x-algolia-api-key": ALGOLIA_KEY, "content-type": "application/json"}
    entry.body = json.dumps({"query": "x", "apiKey": ALGOLIA_KEY})
    vault = inspect_tool._Vault()
    return inspect_tool._call(1, entry, [], "inspect-a.example", "", vault), vault


def test_a_replay_sends_the_withheld_values_to_their_host_and_no_reply_shows_them(make):
    # the server echoes the key, as algolia's error answers do
    rt, calls = make(lambda c: as_json({"hits": [], "params": f"apiKey={ALGOLIA_KEY}"}))
    call, vault = _captured_call()
    rq.keep_withheld(rt, "inspect-a.example", "https://a.example", vault.values)
    assert ALGOLIA_KEY not in call.model_dump_json()
    # the replay is an http_request tool call, whose json_body is the function's json
    replay = dict(call.replay)
    replay["json"] = replay.pop("json_body")
    r = run(rt, **replay)
    sent = calls[0]
    assert sent.url == f"https://a.example/1/indexes/items/query?x-algolia-api-key={ALGOLIA_KEY}&q=x"
    assert sent.extra_headers["x-algolia-api-key"] == ALGOLIA_KEY
    assert json.loads(sent.data) == {"query": "x", "apiKey": ALGOLIA_KEY}
    # one name for the one value, wherever the call carried it
    assert call.replay["headers"]["x-algolia-api-key"] == "{withheld:query.x-algolia-api-key}"
    assert not r.error and r.json == {"hits": [], "params": "apiKey={withheld:query.x-algolia-api-key}"}
    assert ALGOLIA_KEY not in models.reply_json(r)
    assert r.url == "https://a.example/1/indexes/items/query?x-algolia-api-key={withheld:query.x-algolia-api-key}&q=x"


def test_a_withheld_value_never_goes_to_another_host(make):
    rt, calls = make({"https://a.example/api": [Resp(302, b"", ["Location: https://b.example/x"]),
                                                Resp(307, b"", ["Location: https://b.example/y"])],
                      "https://b.example/x": as_json({"ok": 1})})
    rq.keep_withheld(rt, "s", "https://a.example", {"header.k": "K-0123456789", "json.k": "J-0123456789"})
    # asked of b.example, the values kept for a.example are not there
    r = run(rt, "https://b.example/x", session="s", headers={"k": "{withheld:header.k}"})
    assert r.error.startswith("not sent: a header names the withheld value 'header.k', which inspect kept for no "
                              "call of session 's' to https://b.example") and calls == []
    # a redirect to another host leaves the header behind
    r = run(rt, "https://a.example/api", session="s", headers={"k": "{withheld:header.k}"})
    assert calls[0].extra_headers["k"] == "K-0123456789" and "k" not in calls[1].extra_headers
    assert "K-0123456789" not in models.reply_json(r)
    # and a 307 that would carry a body holding one is not followed
    calls.clear()
    r = run(rt, "https://a.example/api", session="s", method="POST", json={"k": "{withheld:json.k}"})
    assert len(calls) == 1 and json.loads(calls[0].data) == {"k": "J-0123456789"}
    assert r.error == ("refused: the http 307 redirect to https://b.example would carry the body, which holds a value "
                       "withheld for https://a.example; not followed")
    assert "J-0123456789" not in models.reply_json(r)


def test_a_withheld_value_stays_with_the_scheme_and_port_it_was_captured_on(make):
    rt, calls = make(lambda c: as_json({"ok": 1}))
    rq.keep_withheld(rt, "s", "https://a.example", {"header.authorization": "Bearer captured-over-https-0123"})
    for url, origin in (("http://a.example/api", "http://a.example"),
                        ("https://a.example:8443/api", "https://a.example:8443")):
        r = run(rt, url, session="s", headers={"Authorization": "{withheld:header.authorization}"})
        assert r.error == (f"not sent: a header names the withheld value 'header.authorization', which inspect kept "
                           f"for no call of session 's' to {origin} in this process; inspect the page again, or send "
                           f"its call with from_capture='<capture>#<n>', which takes the capture's own values")
    assert calls == []
    r = run(rt, "https://a.example/api", session="s", headers={"Authorization": "{withheld:header.authorization}"})
    assert calls[0].extra_headers["Authorization"] == "Bearer captured-over-https-0123" and not r.error


def test_a_secure_cookie_never_goes_into_a_plain_http_request(make):
    rt, calls = make(lambda c: as_json({"ok": 1}))
    asyncio.run(rt.http.import_cookies("request", [{"name": "sid", "value": "SecureOnly123456", "domain": "a.example",
                                                    "secure": True}]))
    r = run(rt, "http://a.example/api", headers={"X-Sid": "{cookie:sid}"})
    assert calls == []
    assert r.error == "not sent: header X-Sid names the cookie 'sid', a secure cookie, which goes out over https only"
    r = run(rt, "https://a.example/api", headers={"X-Sid": "{cookie:sid}"})
    assert calls[0].extra_headers["X-Sid"] == "SecureOnly123456" and not r.error


def test_an_echo_in_another_spelling_is_masked_in_every_view(make):
    # php's json_encode writes "/" as "\/", .net's json writer "+" as "\u002B", gson "=" as "\u003d"; a logged
    # url has the value percent-encoded, whole or with "/" kept (python's quote), razor's html "+" as "&#x2B;"
    secret = "AbC/dEf+GhI/jKlMnOp=="
    echo = (b'{"echo":"AbC\\/dEf+GhI\\/jKlMnOp==","url":"https://a.example/api?t=AbC%2FdEf%2BGhI%2FjKlMnOp%3D%3D",'
            b'"net":"AbC/dEf\\u002BGhI/jKlMnOp==","gson":"AbC/dEf+GhI/jKlMnOp\\u003d\\u003d",'
            b'"log":"t=AbC/dEf%2bGhI/jKlMnOp%3D%3D","page":"<b title=\\"AbC/dEf&#x2B;GhI/jKlMnOp==\\">"}')
    rt, calls = make(lambda c: Resp(200, echo, ["Content-Type: application/json"]))
    rq.keep_withheld(rt, "s", "https://a.example", {"header.t": secret})
    r = run(rt, "https://a.example/api", session="s", headers={"X-Amz-Security-Token": "{withheld:header.t}"},
            as_="text", find="echo")
    assert calls[0].extra_headers["X-Amz-Security-Token"] == secret
    assert "dEf" not in r.text
    # the kept answer read again, as its raw text and as the json it decodes to
    text = run(rt, "https://a.example/api", session="s", response_id=r.response_id, as_="text")
    assert text.text == ('{"echo":"{withheld:header.t}","url":"https://a.example/api?t={withheld:header.t}",'
                         '"net":"{withheld:header.t}","gson":"{withheld:header.t}","log":"t={withheld:header.t}",'
                         '"page":"<b title=\\"{withheld:header.t}\\">"}')
    again = run(rt, "https://a.example/api", session="s", response_id=r.response_id, as_="json")
    assert again.json == {"echo": "{withheld:header.t}", "url": "https://a.example/api?t={withheld:header.t}",
                          "net": "{withheld:header.t}", "gson": "{withheld:header.t}", "log": "t={withheld:header.t}",
                          "page": '<b title="{withheld:header.t}">'}
    # a latin-1 answer has "é" in a byte no utf-8 spelling matches: the views mask it once it is decoded
    rt, calls = make(lambda c: Resp(200, b'{"echo":"caf\xe9-T0ken-1234"}',
                                    ["Content-Type: application/json; charset=iso-8859-1"]))
    rq.keep_withheld(rt, "s", "https://a.example", {"json.u": "café-T0ken-1234"})
    r = run(rt, "https://a.example/api", session="s", method="POST", json={"u": "{withheld:json.u}"}, find="echo")
    assert json.loads(calls[0].data) == {"u": "café-T0ken-1234"} and "T0ken" not in r.text
    again = run(rt, "https://a.example/api", session="s", response_id=r.response_id, as_="json")
    assert again.json == {"echo": "{withheld:json.u}"}


def test_an_echo_of_a_cookie_sent_by_reference_shows_the_reference(make):
    rt, calls = make(lambda c: as_json({"got": c.extra_headers["X-CSRFToken"]}))
    asyncio.run(rt.http.import_cookies("request", [{"name": "csrftoken", "value": "Tok3nValue12345678",
                                                    "domain": "a.example"}]))
    r = run(rt, "https://a.example/api", headers={"X-CSRFToken": "{cookie:csrftoken}"})
    assert calls[0].extra_headers["X-CSRFToken"] == "Tok3nValue12345678"
    assert r.json == {"got": "{cookie:csrftoken}"} and "Tok3nValue12345678" not in models.reply_json(r)


def test_a_withheld_value_stays_out_of_the_log(make, caplog, monkeypatch):
    rt, calls = make(lambda c: WALL if c.impersonate == "chrome" else as_json({"ok": 1}))
    rq.keep_withheld(rt, "s", "https://a.example", {"query.uid": "c00k1eValue7781"})
    with caplog.at_level("INFO", logger="weltsuche.request"):
        r = run(rt, "https://a.example/api?uid={withheld:query.uid}", session="s")
        assert [c.url for c in calls] == ["https://a.example/api?uid=c00k1eValue7781"] * 2 and not r.error

        async def broken(*a, **kw):
            raise RuntimeError("a fault in reading the answer")

        monkeypatch.setattr(rq, "_render", broken)
        r = run(rt, "https://a.example/api?uid={withheld:query.uid}", session="s")
    assert r.error.startswith("internal RuntimeError: a fault in reading the answer")
    assert "c00k1eValue7781" not in caplog.text
    assert ("request: GET https://a.example/api?uid={withheld:query.uid} met just a moment as chrome, trying safari"
            in caplog.messages)
    assert "request: GET https://a.example/api?uid={withheld:query.uid}" in caplog.messages


def test_a_toll_page_that_leads_to_another_origin_never_gets_a_withheld_body(make):
    refresh = html('<html><head><meta http-equiv="refresh" content="0;url=https://b.example/next"></head>'
                   '<body>one moment</body></html>')
    rt, calls = make({"https://a.example/api": refresh, "https://b.example/next": as_json({"ok": 1})})
    rq.keep_withheld(rt, "s", "https://a.example", {"json.k": "J-0123456789-secret"})
    r = run(rt, "https://a.example/api", session="s", json={"k": "{withheld:json.k}"})
    assert [(c.method, c.url) for c in calls] == [("GET", "https://a.example/api")]
    assert r.error == ("refused: the meta refresh page leads to https://b.example, and asking again there would carry "
                       "the body, which holds a value withheld for https://a.example; not followed")
    assert "J-0123456789-secret" not in models.reply_json(r)


# -- http_request's headers, its find child, the Host header -----------------------------

def test_only_safe_headers_go_on_to_another_origin():
    caller = {"X-Api-Key": "k", "Private-Token": "p", "Authorization": "Bearer t", "Accept": "a/b",
              "User-Agent": "ua", "Referer": "https://a.example/", "Upgrade-Insecure-Requests": None}
    kept, gone = rq._carry(caller, "https://a.example/x", "https://b.example/y", net.CROSS_ORIGIN_DROPS)
    assert kept == {"Accept": "a/b", "User-Agent": "ua", "Referer": "https://a.example/",
                    "Upgrade-Insecure-Requests": None}
    assert gone == ["X-Api-Key", "Private-Token", "Authorization"]
    assert rq._carry(caller, "https://a.example/x", "https://a.example/z", net.CROSS_ORIGIN_DROPS) == (caller, [])


def test_set_cookie_values_stay_out_of_the_reply_headers():
    resp = SimpleNamespace(headers=Headers([("Set-Cookie", "sid=SECRET; Path=/"), ("Content-Type", "text/html")]))
    assert rq._response_headers(resp, {}) == ({"content-type": "text/html"}, [])


def test_the_find_child_is_tied_to_the_server(monkeypatch):
    seen = {}

    async def exec_(*argv, **kw):
        seen.update(kw)
        raise OSError("stop here")

    monkeypatch.setattr(rq.proc_mod, "child_options", lambda: {"tied": True})
    monkeypatch.setattr(asyncio, "create_subprocess_exec", exec_)
    find = SimpleNamespace(regex="x", text="x", spans=[], more=False, why="")
    asyncio.run(rq._search("abc", find))
    assert seen.get("tied") is True and find.why == "find could not start its search (OSError: stop here)"


def test_a_host_header_with_a_local_name_is_refused_even_unresolved(monkeypatch):
    async def unresolved(url):
        raise net.DNSError("could not resolve host")

    monkeypatch.setattr(net, "vet_url", unresolved)
    with pytest.raises(rq._Refused) as e:
        asyncio.run(rq._vet_host("db.internal:8080"))
    assert str(e.value) == "refused: the Host header names 'db.internal', a name only a local network knows"
    assert asyncio.run(rq._vet_host("gone.example.com")) is None


# -- from_capture: a call inspect captured, sent again ---------------------------------------

def _stored(rt, *entries, session="inspect-a.example"):
    """a capture on disk holding `entries`, as inspect keeps one; its id."""
    meta = {"version": inspect_tool.CAPTURE_VERSION, "saved": time.time(), "url": "https://a.example/",
            "final_url": "https://a.example/", "status": 200, "title": "", "session": session, "site": "a.example",
            "user_agent": "Mozilla/5.0 (test)", "seen": len(entries), "matched": len(entries), "cookies": [],
            "calls": [e.record() for e in entries], "sockets": []}
    har = inspect_tool._har("https://a.example/", "", time.time(), list(entries), [None] * len(entries), [])
    cid, _ = inspect_tool._write_capture(inspect_tool._root(rt), meta, har, "", "Mozilla/5.0 (test)")
    return cid


def _captured(url, method="GET", headers=None, body=None):
    entry = inspect_tool._Entry(SimpleNamespace(resource_type="xhr", method=method, url=url))
    entry.headers, entry.body, entry.status = dict(headers or {}), body, 200
    return entry


def _replay(rt, ref, **kw):
    return asyncio.run(inspect_tool.replay(rt, ref, **kw))


def test_from_capture_sends_the_call_with_its_values_and_only_the_given_fields_changed(make):
    rt, calls = make(lambda c: as_json({"hits": [], "params": f"apiKey={ALGOLIA_KEY}"}))
    cid = _stored(rt, _captured(f"https://a.example/1/indexes/items/query?x-algolia-api-key={ALGOLIA_KEY}&q=x&hitsPerPage=20",
                                "POST", {"x-algolia-api-key": ALGOLIA_KEY, "content-type": "application/json"},
                                json.dumps({"query": "x", "page": 0, "apiKey": ALGOLIA_KEY, "facets": {"brand": ["a"]}})))
    r = _replay(rt, f"{cid}#1", params={"q": "y"}, json={"page": 2, "facets": {"brand": None}})
    [sent] = calls
    # the named parameter replaced (it goes last), the json merged as rfc 7396 says, the key sent to its host
    assert (sent.method, sent.url, sent.impersonate) == (
        "POST", f"https://a.example/1/indexes/items/query?x-algolia-api-key={ALGOLIA_KEY}&hitsPerPage=20&q=y", "firefox")
    assert sent.extra_headers["x-algolia-api-key"] == ALGOLIA_KEY
    assert json.loads(sent.data) == {"query": "x", "page": 2, "apiKey": ALGOLIA_KEY, "facets": {}}
    assert (r.error, r.session) == ("", "inspect-a.example")
    assert r.notes[:2] == [f"from_capture {cid}#1: the captured POST of https://a.example/1/indexes/items/query?"
                           f"x-algolia-api-key=…&q=x&hitsPerPage=20, sent again with params, json_body changed",
                           "a POST sent again does again what it did: what it posted, ordered or deleted, once more"]
    assert r.json == {"hits": [], "params": "apiKey={withheld:query.x-algolia-api-key}"}
    assert ALGOLIA_KEY not in models.reply_json(r)
    # the values were the call's alone: the process kept none of them for later calls
    assert rq._state(rt).withheld == {}


def test_from_capture_keeps_its_values_with_their_origin_and_session(make):
    rt, calls = make(lambda c: as_json({"error": "no"}, status=403))
    cid = _stored(rt, _captured("https://a.example/api?sig=0123456789abcdef",
                                headers={"authorization": "Bearer captured-token-0123"}),
                  _captured("https://a.example/api/item/7", "DELETE"))
    other = _replay(rt, f"{cid}#1", url="https://b.example/api")
    assert other.error.startswith("not sent: a header names the withheld value 'header.authorization', which inspect "
                                  "kept for no call of session 'inspect-a.example' to https://b.example")
    mine = _replay(rt, f"{cid}#1", session="mine")
    assert mine.error.startswith("not sent: the url names the withheld value 'query.sig', which inspect kept for no "
                                 "call of session 'mine' to https://a.example")
    assert calls == []
    walled = _replay(rt, f"{cid}#1")
    assert calls[0].url == "https://a.example/api?sig=0123456789abcdef"
    assert calls[0].extra_headers["authorization"] == "Bearer captured-token-0123"
    assert walled.error.startswith("http 403") and "captured-token-0123" not in models.reply_json(walled)
    # a retry goes as from_capture again: a plain one would name values this process does not keep
    assert [(c.tool, c.args) for c in walled.next] == [("http_request", {"from_capture": f"{cid}#1", "warmup": True})]


def test_from_capture_sends_a_put_patch_or_delete_only_with_its_method_named(make):
    rt, calls = make(lambda c: as_json({"ok": 1}))
    cid = _stored(rt, _captured("https://a.example/api/item/7", "DELETE"))
    gone = _replay(rt, f"{cid}#1")
    assert gone.error == "not sent: from_capture call 1 is a DELETE, sent again only with method='DELETE' given"
    assert calls == []
    done = _replay(rt, f"{cid}#1", method="DELETE")
    assert [c.method for c in calls] == ["DELETE"] and not done.error
    assert _replay(rt, "c00000000#1").error.startswith("not sent: from_capture no capture c00000000 in ")
    assert _replay(rt, cid).error == (f"not sent: from_capture '{cid}' names a capture, not one of its calls: "
                                      f"{cid}#1 is its first call")
    assert _replay(rt, f"{cid}#2").error == f"not sent: from_capture capture {cid} kept 1 calls; n is 1 to 1"


def test_from_capture_patches_a_form_drops_a_header_and_a_get_leaves_the_body_out(make):
    rt, calls = make(lambda c: as_json({"ok": 1}))
    cid = _stored(rt, _captured("https://a.example/login", "POST",
                                {"content-type": "application/x-www-form-urlencoded", "x-trace": "t-1"},
                                "user=a+b&csrf_token=0123456789abcdef&next=%2Fhome"))
    _replay(rt, f"{cid}#1", form={"user": "c", "next": None}, headers={"x-trace": None})
    # the withheld csrf token filled in, the field patched, the one set to null gone, the header kept from going
    assert calls[-1].data == b"user=c&csrf_token=0123456789abcdef" and calls[-1].extra_headers["x-trace"] is None
    r = _replay(rt, f"{cid}#1", method="GET")
    assert (calls[-1].method, calls[-1].data) == ("GET", None)
    assert "content-type" not in {k.lower() for k in calls[-1].extra_headers}
    assert "the captured body is left out: a GET carries none" in r.notes


@pytest.mark.parametrize("target, patch, want", [
    # rfc 7396's appendix a
    ({"a": "b"}, {"a": "c"}, {"a": "c"}),
    ({"a": "b"}, {"b": "c"}, {"a": "b", "b": "c"}),
    ({"a": "b"}, {"a": None}, {}),
    ({"a": "b", "b": "c"}, {"a": None}, {"b": "c"}),
    ({"a": ["b"]}, {"a": "c"}, {"a": "c"}),
    ({"a": {"b": "c"}}, {"a": {"b": "d", "c": None}}, {"a": {"b": "d"}}),
    ({"a": [{"b": "c"}]}, {"a": [1]}, {"a": [1]}),
    ({"e": None}, {"a": 1}, {"e": None, "a": 1}),
    ({}, {"a": {"bb": {"ccc": None}}}, {"a": {"bb": {}}}),
])
def test_a_json_patch_merges_as_rfc_7396_says(target, patch, want):
    assert inspect_tool._merge_patch(target, patch) == want


# -- storage_state: the caller's own logins ---------------------------------------------------
# made-up logins only: example hosts, values no site ever set

SID = "L0gin+S3ssion/abcdef=="


def cookie(**over):
    """one cookie as playwright's storage_state writes it (1.62)."""
    return {"name": "sid", "value": SID, "domain": "a.example", "path": "/", "expires": -1, "httpOnly": True,
            "secure": False, "sameSite": "Lax", **over}


def write_state(folder, cookies=None, origins=None, **extra):
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "state.json"
    path.write_text(json.dumps({"cookies": [cookie()] if cookies is None else cookies,
                                "origins": [] if origins is None else origins, **extra}), encoding="utf-8")
    return str(path)


def state_file(tmp_path, cookies=None, origins=None, **extra):
    """a login file in the logins folder of the data folder `tmp_path` (make's)."""
    return write_state(tmp_path / "logins", cookies, origins, **extra)


def held(rt, jar):
    return sorted((c.name, c.domain, c.path) for c in rt.http.session(jar).cookies.jar)


def login_notes(reply):
    return [n for n in reply.notes if n.startswith("storage_state")]


def test_a_login_goes_into_every_profile_jar_of_its_session_and_stays_in_memory(make, tmp_path):
    rt, calls = make(lambda c: html("<p>welcome back</p>", extra=["Set-Cookie: renewed=R3newed-Login-998877; Path=/"]))
    path = state_file(tmp_path, [cookie(), cookie(name="wide", value="W1de-Login-123456", domain=".a.example")],
                      origins=[{"origin": "https://a.example", "localStorage": [{"name": "token", "value": "t"}]}])
    r = run(rt, "https://a.example/account", storage_state=path, session="login")
    assert not r.error and r.status == 200
    for jar in ("request-login", "request-login@safari", "request-login@firefox"):
        assert held(rt, jar) == [("sid", "a.example", "/"), ("wide", ".a.example", "/")]
    assert login_notes(r) == [
        "storage_state: 2 cookies for 2 domains (a.example, .a.example) put into the jars of session 'login' for "
        "this process alone: they, and every cookie their sites set in this session, stay in memory and are never "
        "written to disk; curl sends each only to its own domain and path, as a browser does, and a reply shows "
        "{cookie:NAME} where an answer echoes a value. the session sends to a.example alone from now on (another "
        "host is refused before anything is sent), pays no toll and warms up nowhere",
        "storage_state: the localStorage of 1 origin is not imported: http_request runs no page script that would "
        "read it"]
    # no other session's jar holds any of it, and nothing reached a cookie file
    assert all(not list(rt.http.session(name).cookies.jar)
               for name in {*rt.http._sessions, "request", "fetch"} if not name.startswith("request-login"))
    assert not list((tmp_path / "cookies").glob("*.json"))
    # a later call of the session needs no file: the login is in its jars
    r = run(rt, "https://a.example/settings", session="login")
    assert not r.error and r.cookies_set == ["renewed"] and not login_notes(r)
    assert ("sid", "a.example", "/") in held(rt, "request-login")
    assert not list((tmp_path / "cookies").glob("*.json"))


def test_fresh_session_ends_the_login_and_the_session_keeps_its_cookie_file_again(make, tmp_path):
    rt, _ = make(lambda c: html("<p>ok</p>"))
    files = tmp_path / "cookies"
    run(rt, "https://a.example/", storage_state=state_file(tmp_path), session="login", cookies={"pref": "dark"})
    assert set(rt.http.logins) == {"request-login", "request-login@safari", "request-login@firefox"}
    # while the login is in, not even the cookies argument's cookie reaches the file
    assert held(rt, "request-login") == [("pref", "a.example", "/"), ("sid", "a.example", "/")]
    assert not list(files.glob("request-login*.json"))
    r = run(rt, "https://a.example/", session="login", fresh_session=True, cookies={"pref": "light"})
    assert not r.error and rt.http.logins == {} and held(rt, "request-login") == [("pref", "a.example", "/")]
    stored = json.loads((files / "request-login.json").read_text(encoding="utf-8"))
    assert [(c["name"], c["value"]) for c in stored["cookies"]] == [("pref", "light")]
    # emptied first, the login put in after
    run(rt, "https://a.example/", session="login", fresh_session=True, storage_state=state_file(tmp_path))
    assert held(rt, "request-login") == [("sid", "a.example", "/")] and "request-login" in rt.http.logins
    assert not list(files.glob("request-login*.json"))


def test_an_older_cookie_in_the_sessions_file_does_not_replace_the_login(make, tmp_path):
    # the session's file holds the logged-out sid it got before the login: read
    # before every request as it was, it put that one back over the login's
    rt, calls = make(lambda c: as_json({"ok": 1}))
    files = tmp_path / "cookies"
    files.mkdir()
    (files / "request-login.json").write_text(json.dumps({"version": 1, "cookies": [
        {"name": "sid", "value": "LoggedOut-0000", "domain": "a.example", "path": "/", "expires": time.time() + 3600,
         "secure": False}]}), encoding="utf-8")
    run(rt, "https://a.example/", storage_state=state_file(tmp_path), session="login")
    r = run(rt, "https://a.example/api", session="login")
    assert not r.error and [c.value for c in rt.http.session("request-login").cookies.jar if c.name == "sid"] == [SID]


def test_a_login_value_an_answer_echoes_is_masked_everywhere_in_the_reply(make, tmp_path, caplog):
    encoded = quote(SID, safe="")
    echo = json.dumps({"cookie": f"sid={SID}", "url": f"https://a.example/?sid={encoded}"}).encode()
    answers = {"https://a.example/go": Resp(302, b"", [f"Location: https://a.example/home?next={encoded}"]),
               "https://a.example/home": Resp(200, echo, ["Content-Type: application/json", f"X-Echo: {SID}"]),
               "https://a.example/log": html(f"<p>your session: {SID}</p>")}
    rt, calls = make(lambda c: answers[c.url.split("?")[0]])
    with caplog.at_level(logging.DEBUG):
        r = run(rt, "https://a.example/go", storage_state=state_file(tmp_path), session="login", find="sid")
        again = run(rt, "https://a.example/go", session="login", response_id=r.response_id, as_="json")
        later = run(rt, "https://a.example/log", session="login")
    assert not r.error and "S3ssion" not in models.reply_json(r)
    assert r.redirects == ["302 https://a.example/go -> https://a.example/home?next={cookie:sid}"]
    assert r.headers["x-echo"] == "{cookie:sid}"
    assert again.json == {"cookie": "sid={cookie:sid}", "url": "https://a.example/?sid={cookie:sid}"}
    # a later call of the session, without storage_state, masks the login too
    assert "your session: {cookie:sid}" in later.text and "S3ssion" not in models.reply_json(later)
    assert "S3ssion" not in caplog.text


def _refusal(rt, path):
    return run(rt, "https://a.example/", storage_state=path, session="login")


class _Untouchable:
    """os for request.py, whose calls that touch the file system fail the test."""

    def __getattr__(self, name):
        if name in ("lstat", "stat", "open", "readlink", "scandir", "listdir", "fstat", "read"):
            raise AssertionError(f"os.{name} was called")
        return getattr(os, name)


@pytest.mark.parametrize("path", [
    "\\\\server\\share\\state.json", "//server/share/state.json", "/\\server\\share\\state.json",
    "\\\\?\\C:\\state.json", "\\\\?\\UNC\\server\\share\\state.json", "\\\\.\\pipe\\state",
    "\\??\\UNC\\server\\share\\state.json",
])
def test_a_network_or_device_path_is_refused_before_anything_is_opened(make, monkeypatch, path):
    rt, calls = make(lambda c: html("<p>never</p>"))
    monkeypatch.setattr(rq, "os", _Untouchable())
    r = _refusal(rt, path)
    assert r.error == rq._NETWORK_PATH and calls == []


@pytest.mark.skipif(sys.platform != "win32", reason="a mapped network drive is a windows drive letter")
def test_a_mapped_network_drive_is_refused(make, monkeypatch):
    rt, calls = make(lambda c: html("<p>never</p>"))
    rt.config.LOGIN_FILES = ["Z:\\logins\\state.json"]
    kernel = SimpleNamespace(GetDriveTypeW=lambda root: 4 if root.upper() == "Z:\\" else 3)
    monkeypatch.setattr(rq, "ctypes", SimpleNamespace(windll=SimpleNamespace(kernel32=kernel)))
    monkeypatch.setattr(rq, "os", _Untouchable())
    assert _refusal(rt, "Z:\\logins\\state.json").error == rq._NETWORK_PATH and calls == []


def test_a_path_that_names_no_local_file_is_refused(make, tmp_path):
    rt, calls = make(lambda c: html("<p>never</p>"))
    (tmp_path / "logins" / "folder").mkdir(parents=True)
    assert _refusal(rt, "").error.startswith("not sent: storage_state: give the path of a file")
    assert _refusal(rt, str(tmp_path) + "/a\nb.json").error.startswith("not sent: storage_state: give the path of a file")
    assert _refusal(rt, "C:/" + "a" * 1100).error == ("not sent: storage_state: the path is 1,103 characters; at "
                                                      "most 1,024")
    # a relative path is taken inside the logins folder
    assert _refusal(rt, "nope.json").error == "not sent: storage_state: there is no file at that path"
    assert _refusal(rt, str(tmp_path / "logins" / "nope.json")).error == ("not sent: storage_state: there is no file "
                                                                          "at that path")
    assert _refusal(rt, "folder").error == "not sent: storage_state names no regular file (a folder, a pipe or a device)"
    if sys.platform == "win32":
        for device in ("NUL", "state.json:hidden", str(tmp_path / "logins" / "CON")):
            assert _refusal(rt, device).error.startswith("refused: storage_state names a device or a file stream")
    assert calls == []


OUTSIDE = "not sent: storage_state: only a file in the data folder's logins folder, or one LOGIN_FILES in config.py " \
          "lists, is read; this path is neither"


def test_a_login_file_outside_the_logins_folder_is_refused_alike_before_anything_is_looked_at(make, tmp_path,
                                                                                              monkeypatch):
    # any file on the machine was read, and its errors told a missing file from a folder or a json of
    # another shape: an existence oracle for any path (review 2026-12-01)
    rt, calls = make(lambda c: html("<p>ok</p>"))
    real = write_state(tmp_path / "elsewhere")
    (tmp_path / "logins").mkdir()
    (tmp_path / "logins-two").mkdir()
    looked = []
    monkeypatch.setattr(rq, "os", _Untouchable())
    for path in (real, str(tmp_path / "elsewhere" / "nope.json"), str(tmp_path / "elsewhere"), str(tmp_path),
                 str(tmp_path / "logins"), str(tmp_path / "logins-two" / "state.json"),
                 str(tmp_path / "logins" / ".." / "elsewhere" / "state.json"), "../elsewhere/state.json",
                 os.path.abspath(os.sep) + "state.json"):
        r = _refusal(rt, path)
        looked.append((path, r.error))
    assert looked == [(path, OUTSIDE) for path, _ in looked] and calls == [] and rt.http.logins == {}
    # one LOGIN_FILES lists is read where it lies
    monkeypatch.setattr(rq, "os", os)
    rt.config.LOGIN_FILES = [real]
    r = _refusal(rt, real)
    assert not r.error and held(rt, "request-login") == [("sid", "a.example", "/")]


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="a fifo is posix's")
def test_a_fifo_is_refused_without_waiting_for_a_writer(make, tmp_path):
    rt, calls = make(lambda c: html("<p>never</p>"))
    (tmp_path / "logins").mkdir()
    fifo = tmp_path / "logins" / "state.json"
    os.mkfifo(fifo)
    assert _refusal(rt, str(fifo)).error == "not sent: storage_state names no regular file (a folder, a pipe or a device)"
    assert calls == []


def test_a_file_past_the_bound_is_refused_unread(make, tmp_path, monkeypatch):
    rt, calls = make(lambda c: html("<p>never</p>"))
    monkeypatch.setattr(rq, "STATE_MAX_BYTES", 50)
    path = state_file(tmp_path)
    size = os.path.getsize(path)
    assert _refusal(rt, path).error == f"not sent: storage_state: the file is {size:,} bytes; at most 50 are read"
    assert calls == []


class _Links:
    """os for request.py's walk: `links` maps a path to its link's target,
    every other path is a folder; `asked` the paths looked at."""

    def __init__(self, links):
        self.links, self.asked = links, []

    def __getattr__(self, name):
        return getattr(os, name)

    def lstat(self, path):
        self.asked.append(path)
        kind = stat.S_IFLNK if path in self.links else stat.S_IFDIR
        return os.stat_result((kind | 0o777, 0, 0, 0, 0, 0, 0, 0, 0, 0))

    def readlink(self, path):
        return self.links[path]


@pytest.mark.parametrize("target", ["\\\\attacker.example\\share", "//attacker.example/share",
                                    "\\\\?\\UNC\\attacker.example\\share"])
def test_a_link_on_the_way_to_a_share_is_refused_before_a_path_through_it_is_opened(monkeypatch, target):
    root = os.path.abspath(os.sep)
    link = os.path.join(root, "logins", "link")
    fake, drives = _Links({link: target}), []
    monkeypatch.setattr(rq, "os", fake)
    monkeypatch.setattr(rq, "ctypes", SimpleNamespace(windll=SimpleNamespace(kernel32=SimpleNamespace(
        GetDriveTypeW=lambda root: drives.append(root) or 3))))
    with pytest.raises(rq._Refused) as refused:
        rq._resolved(os.path.join(link, "state.json"))
    assert str(refused.value) == rq._NETWORK_PATH + " (a link on the way points there)"
    # the link itself was looked at, nothing behind it, and no drive of the share was asked about
    assert fake.asked == [os.path.join(root, "logins"), link] and drives == []


@pytest.mark.skipif(sys.platform != "win32", reason="junctions are windows'")
def test_a_junction_on_the_way_is_followed_to_the_local_file(make, tmp_path):
    import _winapi
    rt, calls = make(lambda c: html("<p>ok</p>"))
    real = tmp_path / "logins" / "real"
    write_state(real)
    junction = tmp_path / "logins" / "junction"
    _winapi.CreateJunction(str(real), str(junction))
    # os.readlink gives a junction's target as \\?\D:\...: a local drive in the long form
    assert os.readlink(junction).startswith("\\\\?\\")
    path, st = rq._resolved(str(junction / "state.json"))
    assert path == str(real / "state.json") and stat.S_ISREG(st.st_mode)
    r = run(rt, "https://a.example/", storage_state=str(junction / "state.json"), session="login")
    assert not r.error and held(rt, "request-login") == [("sid", "a.example", "/")]


@pytest.mark.skipif(sys.platform != "win32", reason="junctions are windows'")
def test_a_junction_swapped_in_after_the_walk_is_caught_at_the_open(tmp_path):
    # a component swapped for a link or junction between the walk and the open led the open elsewhere (2026-11-30)
    import _winapi
    real = tmp_path / "real"
    walked, st = rq._resolved(write_state(real))
    assert rq._read_login_file(walked.upper(), st).startswith(b'{"cookies"')  # windows paths know no case
    write_state(tmp_path / "logins")
    path, st = rq._resolved(str(tmp_path / "logins" / "state.json"))
    (tmp_path / "logins" / "state.json").unlink()
    (tmp_path / "logins").rmdir()
    _winapi.CreateJunction(str(real), str(tmp_path / "logins"))
    with pytest.raises(rq._Refused) as refused:
        rq._read_login_file(path, st)
    assert str(refused.value) == ("storage_state: the file opened is not the one the path led to when it was checked "
                                  "(a link or junction on the way changed meanwhile)")


@pytest.mark.parametrize("content, why", [
    (b"sid=" + SID.encode() + b"; Path=/", "the file is no json (Expecting value: line 1, column 1)"),
    (b'{"cookies": [{"name": "sid", "value": "' + SID.encode() + b'"',
     "the file is no json (Expecting ',' delimiter: line 1, column"),
    (b"\xff\xfe" + SID.encode(), "the file is no utf-8 text (byte 0)"),
    (b'{"cookies": [], "origins": [], "cookies": []}', "the file is no strict json (an object names one key twice)"),
    (json.dumps({"cookies": [cookie(expires=float("nan"))]}).encode(),
     "the file is no strict json (NaN is no json number)"),
    (b'{"cookies": [' + json.dumps(cookie()).encode().replace(b'"expires": -1', b'"expires": 1e400') + b"]}",
     "cookies[0].expires is not a finite number"),
    (b"[" * 200_000 + b"]" * 200_000, "the file nests deeper than python's json reader goes"),
    (b"[]", "the file is no playwright storage state (an object with cookies and origins)"),
    (json.dumps({"origins": []}).encode(), "the file is no playwright storage state"),
    (json.dumps({"cookies": {"sid": SID}}).encode(), "cookies and origins are lists"),
    (json.dumps({"cookies": [SID]}).encode(), "cookies[0] is no object"),
    (json.dumps({"cookies": [{k: v for k, v in cookie().items() if k != "sameSite"}]}).encode(),
     "cookies[0] has no sameSite"),
    (json.dumps({"cookies": [cookie(secure="true")]}).encode(), "cookies[0].secure is not true or false"),
    (json.dumps({"cookies": [cookie(expires=True)]}).encode(), "cookies[0].expires is not a finite number"),
    # review 2026-11-29: an integer past any float raised OverflowError in math.isfinite
    (json.dumps({"cookies": [cookie(expires=10 ** 400)]}).encode(), "cookies[0].expires is not a finite number"),
    (json.dumps({"cookies": [cookie(value=12345678)]}).encode(), "cookies[0].value is not text"),
    (json.dumps({"cookies": [cookie(sameSite="lax")]}).encode(), "cookies[0].sameSite is none of Strict, Lax, None"),
    (json.dumps({"cookies": [], "origins": [{"origin": "https://a.example",
                                             "localStorage": [{"name": "k", "value": 7}]}]}).encode(),
     "origins[0].localStorage[0].value is not text"),
])
def test_a_file_of_another_shape_is_refused_naming_where_never_what(make, tmp_path, caplog, content, why):
    rt, calls = make(lambda c: html("<p>never</p>"))
    (tmp_path / "logins").mkdir()
    path = tmp_path / "logins" / "state.json"
    path.write_bytes(content)
    with caplog.at_level(logging.DEBUG):
        r = _refusal(rt, str(path))
    assert r.error.startswith(f"not sent: storage_state: {why}") and calls == []
    assert "S3ssion" not in models.reply_json(r) and "S3ssion" not in caplog.text and "12345678" not in r.error


def test_too_many_cookies_or_origins_are_refused(make, tmp_path, monkeypatch):
    rt, calls = make(lambda c: html("<p>never</p>"))
    monkeypatch.setattr(rq, "STATE_MAX_COOKIES", 2)
    monkeypatch.setattr(rq, "STATE_MAX_ORIGINS", 1)
    assert _refusal(rt, state_file(tmp_path, [cookie()] * 3)).error == ("not sent: storage_state: 3 cookies; at "
                                                                        "most 2 (a browser keeps no more)")
    origin = {"origin": "https://a.example", "localStorage": []}
    assert _refusal(rt, state_file(tmp_path, origins=[origin, origin])).error == ("not sent: storage_state: 2 "
                                                                                  "origins; at most 1")
    assert calls == []


def test_a_cookie_no_browser_would_send_is_left_out_and_counted(make, tmp_path):
    rt, calls = make(lambda c: html("<p>ok</p>"))
    path = state_file(tmp_path, [
        cookie(priority="High"),
        cookie(name="old", expires=time.time() - 60),
        cookie(name="chips", partitionKey="https://b.example"),
        cookie(name="suffix", domain=".co.uk"),
        cookie(name="com", domain=".com"),
        cookie(name="split", value="a\tb.example\tTRUE"),
        cookie(name="semi", value="a; evil=1"),
        cookie(name="x=y"),
        cookie(name="lone", value="\ud800-half"),
        cookie(name="nopath", path="private"),
        cookie(name="idn", domain="bücher.example"),
    ], credentials=[{"id": "passkey"}])
    r = run(rt, "https://a.example/", storage_state=path, session="login")
    assert not r.error and held(rt, "request-login") == [("sid", "a.example", "/")]
    assert login_notes(r)[1:] == [
        "storage_state: not imported: 1 expired; 1 partitioned (a browser sends them only under another site's page); "
        "2 for a public suffix; 4 with a name or value no Cookie header carries; 1 with a path no browser keeps; "
        "1 with a domain no browser keeps",
        "storage_state: fields not read: credentials, priority"]
    assert login_notes(r)[0].startswith("storage_state: 1 cookie for 1 domain (a.example) put into the jars")


# -- the review of 2026-11-29: a login's mask, its redirects and its jar ----------------------------

def _jar_cookie(name, value, domain):
    return Cookie(version=0, name=name, value=value, port=None, port_specified=False, domain=domain,
                  domain_specified=False, domain_initial_dot=False, path="/", path_specified=True, secure=False,
                  expires=None, discard=True, comment=None, comment_url=None, rest={})


def _hex(n):
    """n characters of made-up hex, no part of which repeats."""
    return "".join(hashlib.sha256(str(i).encode()).hexdigest() for i in range(n // 64 + 1))[:n]


def test_a_sites_own_cookie_is_no_secret_of_the_mask(make, tmp_path):
    # review 2026-11-29: every cookie the jar held for the call's hosts was masked for, a site's own
    # Set-Cookie included, and one of "&" * 999 + "x" over an answer of "&" froze the loop for seconds
    rt, calls = make(lambda c: Resp(200, b"&" * 60_000, ["Content-Type: text/plain"]))
    run(rt, "https://a.example/", storage_state=state_file(tmp_path), session="login")
    for jar in ("request-login", "request-login@safari", "request-login@firefox"):
        rt.http.session(jar).cookies.jar.set_cookie(_jar_cookie("z", "&" * 999 + "x", "a.example"))
    r = quick(lambda: run(rt, "https://a.example/", session="login"))
    assert not r.error and r.text.startswith("&&&&")


def test_a_login_value_too_repetitive_to_watch_answers_for_is_not_imported(make, tmp_path):
    rt, calls = make(lambda c: html("<p>ok</p>"))
    path = state_file(tmp_path, [cookie(), cookie(name="amp", value="&" * 999 + "x"),
                                 cookie(name="tick", value="ab" * 40), cookie(name="pad", value="x" * 33 + "y")])
    r = run(rt, "https://a.example/", storage_state=path, session="login")
    assert held(rt, "request-login") == [("sid", "a.example", "/")]
    assert "storage_state: not imported: 3 with a value too repetitive to watch answers for" in r.notes


def test_the_mask_passes_over_a_secret_whose_letters_and_digits_the_text_lacks():
    body = (b"lorem ipsum dolor sit amet " * 200_000)[:5_000_000]
    filled = rq._Filled()
    for i in range(300):
        rq._hold(filled, f"Zm9vYmFy{i:04d}+/abcdefghijklmnopqrstuvwxyz0123456789==", "{cookie:c%d}" % i)
    assert quick(rq._masked, body, filled) == body


def test_a_login_of_more_cookies_than_an_answer_is_checked_for_is_not_sent(make, tmp_path, monkeypatch):
    rt, calls = make(lambda c: html("<p>ok</p>"))
    monkeypatch.setattr(rq, "MASK_MAX_SECRETS", 2)
    path = state_file(tmp_path, [cookie(name=f"c{i}", value=f"V4lue-{i}-{_hex(24)}") for i in range(3)])
    r = run(rt, "https://a.example/", storage_state=path, session="login")
    assert r.error == ("not sent: 3 values to watch the answer for (the cookies its headers name, withheld values, "
                       "the session's login), more than the 2 an answer is checked for (MASK_MAX_SECRETS); "
                       "fresh_session=true ends a login")
    assert calls == []


def test_an_answer_the_mask_cannot_check_in_time_is_not_shown(make, tmp_path, monkeypatch):
    real = rq._masked_text

    def slow(text, filled):
        if "x" * 2000 in text and filled:
            time.sleep(1.5)
        return real(text, filled)

    monkeypatch.setattr(rq, "_masked_text", slow)
    monkeypatch.setattr(rq, "RENDER_TIMEOUT_S", 0.3)
    rt, calls = make(lambda c: html("<p>" + "x" * 5000 + "</p>"))
    r = run(rt, "https://a.example/", storage_state=state_file(tmp_path), session="login")
    assert r.error.startswith("reading the answer took over") and not r.text


def test_a_login_value_cut_or_unpacked_on_the_way_is_masked_whole(make, tmp_path):
    # review 2026-11-29: header values were cut at 400 characters and redirect hops at 300 before the mask,
    # a gzip body sent without saying so was masked packed, and a form field was cut at 300
    long_sid = _hex(600)
    answers = {
        "https://a.example/go": Resp(302, b"", [f"Location: https://a.example/home?s={long_sid}"]),
        "https://a.example/home": Resp(200, b'{"ok": 1}', ["Content-Type: application/json", f"X-Session: {long_sid}"]),
        "https://a.example/packed": Resp(200, gzip.compress(f"{'x' * 100} your session: {long_sid}".encode()),
                                         ["Content-Type: text/plain"]),
        "https://a.example/form": html(f'<form action="/x"><input type="hidden" name="token" value="{long_sid}">'
                                       f'</form><p>ok</p>'),
    }
    rt, calls = make(lambda c: answers[c.url.split("?")[0]])
    login = state_file(tmp_path, [cookie(value=long_sid)])
    # the packed text is paged at 200 characters, well inside the value
    replies = [run(rt, "https://a.example/go", storage_state=login, session="login"),
               run(rt, "https://a.example/packed", session="login", max_chars=200),
               run(rt, "https://a.example/form", session="login")]
    for r in replies:
        assert not r.error and long_sid[:16] not in models.reply_json(r) and long_sid[-16:] not in models.reply_json(r)
    assert replies[0].headers["x-session"] == "{cookie:sid}"
    assert replies[0].redirects == ["302 https://a.example/go -> https://a.example/home?s={cookie:sid}"]
    assert replies[1].text.endswith(" your session: {cookie:sid}") and replies[2].forms[0].fields == {"token": "{cookie:sid}"}


def test_a_login_value_the_page_splits_with_markup_is_masked_before_the_text_is_paged(make, tmp_path):
    # review 2026-11-29: the visible text joined the halves after the mask, and paging cut it in two
    page = html(f"<p>{'x' * 175} your session: L0gin<span></span>+S3ssion<b></b>/abcdef==</p>")
    rt, calls = make(lambda c: page)
    one = run(rt, "https://a.example/me", storage_state=state_file(tmp_path), session="login", max_chars=200)
    two = run(rt, "https://a.example/me", session="login", max_chars=200, offset=200)
    shown = one.text + two.text
    assert "{cookie:sid}" in shown and "L0gin" not in shown and "S3ssion" not in shown


@pytest.mark.parametrize("echo", [
    "L0gin&plus;S3ssion&sol;abcdef&equals;&equals;",     # html5 named references (php's ENT_HTML5)
    "L0gin&#43S3ssion&#47abcdef&#61&#61",                # numeric references without their semicolon
    "L0gin%252BS3ssion%252Fabcdef%253D%253D",            # percent-encoded twice (a url in a url's query)
    "L0gin&#X2B;S3ssion&#x002f;abcdef&#61;&#0061;",       # hex in either case, zeros in front
])
def test_the_mask_knows_the_spellings_pages_and_urls_write_a_value_in(echo):
    filled = rq._Filled()
    rq._hold(filled, SID, "{cookie:sid}")
    page = f"<p>your session: {echo}</p>"
    assert rq._masked(page, filled) == "<p>your session: {cookie:sid}</p>"
    assert rq._masked(page.encode(), filled) == b"<p>your session: {cookie:sid}</p>"


def test_storage_state_needs_a_session_of_its_own(make, tmp_path):
    # review 2026-11-29: a login in the default jar rode on every later plain call
    rt, calls = make(lambda c: html("<p>ok</p>"))
    for session in (None, "request"):
        r = run(rt, "https://a.example/", storage_state=state_file(tmp_path), session=session)
        assert r.error == ("not sent: storage_state needs session, a jar of the login's own: the default one "
                           "(request) is every plain call's")
    assert calls == [] and rt.http.logins == {}


def test_a_login_session_sends_to_the_logins_sites_alone(make, tmp_path):
    # review 2026-11-29: another site's 307 sent the model's post on to the login's site with its
    # cookies, and a toll's or a warm-up's own redirects went anywhere: a session that holds a login
    # sends to its sites alone, whatever leads elsewhere
    answers = {"https://a.example/start": Resp(302, b"", ["Location: https://www.a.example/home"]),
               "https://www.a.example/home": Resp(302, b"", ["Location: https://b.example/landing"]),
               "https://b.example/landing": html("<p>never</p>"),
               "https://b.example/form": Resp(307, b"", ["Location: https://a.example/settings"]),
               "https://a.example/settings": html("<p>settings</p>")}
    rt, calls = make(lambda c: answers[c.url])
    r = run(rt, "https://a.example/start", storage_state=state_file(tmp_path), session="login")
    # within the site the redirects are followed, the hop to another one is refused before it goes out
    assert [c.url for c in calls] == ["https://a.example/start", "https://www.a.example/home"]
    assert r.error == ("refused: b.example is on none of the sites of the session's login (a.example): a session "
                       "that holds a login (storage_state) sends to those alone; not sent (a redirect led there)")
    assert (r.status, r.url) == (302, "https://www.a.example/home")
    assert r.redirects[-1] == "302 https://www.a.example/home -> https://b.example/landing"
    # a call of the session to another site goes nowhere either, under no profile
    rt.config.LOGIN_METHODS = list(rq.METHODS)  # the site is what refuses here
    for method, form in (("GET", None), ("POST", {"a": "1"})):
        r = run(rt, "https://b.example/form", session="login", method=method, form=form)
        assert r.error.startswith("refused: b.example is on none of the sites of the session's login") and not r.tried
    assert len(calls) == 2
    # a session without a login follows as before
    run(rt, "https://b.example/form", session="plain", method="POST", form={"a": "1"})
    assert [c.url for c in calls][2:] == ["https://b.example/form", "https://a.example/settings"]


def test_a_login_session_pays_no_toll_and_follows_no_toll_page(make, tmp_path, monkeypatch):
    # review 2026-11-29: a toll's payment posted its form on where the toll's own redirects led, to the
    # login's site with its cookies too
    toll = html("<html><body><script>document.cookie='t=1';location.reload()</script></body></html>")
    refresh = html('<html><head><meta http-equiv="refresh" content="0;url=https://a.example/next"></head>'
                   '<body>one moment</body></html>')
    rt, calls = make({"https://a.example/js": toll, "https://a.example/refresh": refresh,
                      "https://a.example/next": html("<p>next</p>")})
    paid = []

    async def pay(*a, **k):
        paid.append(a)

    monkeypatch.setattr(rq.tolls, "pay", pay)
    js = run(rt, "https://a.example/js", storage_state=state_file(tmp_path), session="login")
    page = run(rt, "https://a.example/refresh", session="login")
    assert paid == [] and [c.url for c in calls] == ["https://a.example/js", "https://a.example/refresh"]
    assert ("the javascript cookie wall at a.example is not paid: a session that holds a login (storage_state) "
            "pays no toll and follows none; its page is the answer") in js.notes
    assert not page.error and page.text == "one moment" and (
        "the meta refresh page at a.example is not followed: a session that holds a login (storage_state) pays no "
        "toll and follows none; its page is the answer") in page.notes


def test_a_login_session_warms_up_nowhere(make, tmp_path):
    # review 2026-11-29: a front page's redirects and tolls took a login's warm-up to any site
    rt, calls = make(lambda c: as_json({"ok": 1}))
    warmed = []

    async def warm_up(name, url, lang, impersonate=None):
        warmed.append(name)
        return True

    rt.http.warm_up = warm_up
    r = run(rt, "https://a.example/api/x", storage_state=state_file(tmp_path), session="login", warmup=True)
    assert warmed == [] and len(calls) == 1 and r.json == {"ok": 1}
    assert "no warm-up: a session that holds a login (storage_state) warms up nowhere" in r.notes


def test_a_login_session_logs_no_query(tmp_path, monkeypatch, caplog):
    # review 2026-11-29: a redirect that carried the login on in its query was masked in the
    # reply and written to weltsuche.log as it was, by net.Http._send
    encoded = quote(SID, safe="")

    def answer(host, path, port):
        return (302, [("Location", f"/home?next={encoded}")]) if path == "/go" else (200, [])

    server = _Hosts(answer)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    port = server.server_address[1]

    async def local(url):
        net.check_scheme(url)
        parts = urlsplit(url)
        return parts.hostname, parts.port, ["127.0.0.1"]

    monkeypatch.setattr(net, "vet_url", local)
    monkeypatch.setattr(net, "vet_ip", lambda url, ip: None)
    cfg = config(IMPERSONATE="chrome", IMPERSONATE_FALLBACKS=[], LOGIN_IMPORT=True)
    http = net.Http(cfg, QuietBreakers(), tmp_path / "cookies")
    rt = SimpleNamespace(config=cfg, http=http)

    async def scenario():
        try:
            return await rq.http_request(rt, f"http://a.example:{port}/go", session="login",
                                         storage_state=state_file(tmp_path))
        finally:
            await http.close()

    try:
        with caplog.at_level(logging.INFO, logger="weltsuche"):
            r = asyncio.run(scenario())
    finally:
        server.shutdown()
        server.server_close()
    assert not r.error and r.redirects == [f"302 http://a.example:{port}/go -> http://a.example:{port}/home?next={{cookie:sid}}"]
    assert any(f"a.example:{port}/home" in m for m in caplog.messages)
    assert encoded not in caplog.text and "S3ssion" not in caplog.text


def test_an_automount_path_is_refused_before_anything_is_opened(monkeypatch):
    # macos mounts the host /net/<host>/ names as soon as it is looked up (autofs' -hosts map)
    monkeypatch.setattr(rq, "_AUTOMOUNTS", ("/net/", "/network/"))
    monkeypatch.setattr(rq, "os", _Untouchable())
    for path in ("/net/attacker.example/state.json", "/Network/Servers/attacker.example/state.json"):
        with pytest.raises(rq._Refused) as refused:
            rq._login_path(path, "/data/logins", [])
        assert str(refused.value) == rq._NETWORK_PATH
    root = os.path.abspath(os.sep)
    link = os.path.join(root, "logins", "link")
    monkeypatch.setattr(rq, "os", _Links({link: "/net/attacker.example/share"}))
    with pytest.raises(rq._Refused):
        rq._resolved(os.path.join(link, "state.json"))


def test_more_sessions_than_may_hold_a_login_at_once_are_refused(make, tmp_path, monkeypatch):
    rt, calls = make(lambda c: html("<p>ok</p>"))
    monkeypatch.setattr(rq, "MAX_LOGIN_SESSIONS", 2)
    login = state_file(tmp_path)
    assert not run(rt, "https://a.example/", storage_state=login, session="one").error
    assert not run(rt, "https://a.example/", storage_state=login, session="two").error
    assert not run(rt, "https://a.example/", storage_state=login, session="one").error  # the same session again
    r = run(rt, "https://a.example/", storage_state=login, session="three")
    assert r.error == ("not sent: 2 sessions hold a login in this process already (MAX_LOGIN_SESSIONS); "
                       "fresh_session=true on one of them ends its login")
    run(rt, "https://a.example/", session="two", fresh_session=True)
    assert not run(rt, "https://a.example/", storage_state=login, session="three").error


def test_a_traceback_in_a_login_call_keeps_no_url_query_in_the_log(make, tmp_path, caplog):
    # an internal fault's traceback held a login call's urls whole in weltsuche.log (2026-11-30)
    fault = "internal fault at https://a.example/x?echo=L0ginEcho7781 (state)"
    rt, calls = make(lambda c: html("<p>ok</p>") if c.url == "https://a.example/" else RuntimeError(fault))
    assert not run(rt, "https://a.example/", storage_state=state_file(tmp_path), session="login").error
    with caplog.at_level(logging.INFO):
        assert run(rt, "https://a.example/x", session="login").error
        assert run(rt, "https://a.example/x").error  # no login in its jar: the traceback as it is
        logging.getLogger("weltsuche.request").exception("after the calls", exc_info=RuntimeError(fault))
    faults = [r for r in caplog.records if r.exc_info]
    assert len(faults) == 3
    assert "L0ginEcho7781" not in faults[0].exc_text and "internal fault at https://a.example/x?…" in faults[0].exc_text
    assert "L0ginEcho7781" in caplog.handler.format(faults[1]) and "L0ginEcho7781" in caplog.handler.format(faults[2])


def test_a_login_session_sends_only_the_methods_login_methods_names(make, tmp_path):
    # a page the model reads could talk it into a logged-in POST on the login's own sites (2026-11-30)
    rt, calls = make(lambda c: html("<p>ok</p>"))
    assert not run(rt, "https://a.example/", storage_state=state_file(tmp_path), session="login").error
    sent = len(calls)
    r = run(rt, "https://a.example/orders", method="POST", json={"item": 1}, session="login")
    assert r.error == ("not sent: a session that holds a login (storage_state) sends GET, HEAD and OPTIONS alone "
                       "(LOGIN_METHODS); POST is not among them")
    assert len(calls) == sent
    assert not run(rt, "https://a.example/orders", method="POST", json={"item": 1}).error  # no login in its jar
    rt.config.LOGIN_METHODS = ["get", "POST"]
    assert not run(rt, "https://a.example/orders", method="POST", json={"item": 1}, session="login").error
    assert run(rt, "https://a.example/", method="HEAD", session="login").error.endswith(
        "sends GET and POST alone (LOGIN_METHODS); HEAD is not among them")


# -- the review of 2026-12-01 --------------------------------------------------------------------

def test_a_login_imported_while_a_call_of_the_session_waits_to_go_out_does_not_ride_on_it(make, tmp_path,
                                                                                         monkeypatch):
    # a POST with a Range header, vetted while the session held no login, waited for its turn; a login
    # imported meanwhile went out on it, its reply unmasked (review 2026-12-01)
    rt, calls = make(lambda c: html("<p>ok</p>"))
    plain, gates = rt.http.request, []

    async def request(name, method, url, **kw):
        if url.endswith("/slow"):
            await gates[-1].wait()
        return await plain(name, method, url, **kw)

    rt.http.request = request

    async def scenario():
        gates.append(asyncio.Event())
        gate = gates[-1]
        waiting = asyncio.create_task(rq.http_request(rt, "https://a.example/slow", method="POST", form={"a": "1"},
                                                      headers={"Range": "bytes=0-9"}, session="login"))
        await asyncio.sleep(0.1)  # it passed every check and waits to go out
        login = await rq.http_request(rt, "https://a.example/", storage_state=state_file(tmp_path), session="login")
        gate.set()
        return await waiting, login

    waited, login = asyncio.run(scenario())
    # the session has a call out: the login waits for none
    assert login.error == ("not sent: session 'login' has 1 call out: a login goes into a session with none out; "
                           "retry once they are answered")
    assert not waited.error and rt.http.logins == {}
    # had the login come in all the same, the waiting call stops at its hop, unsent
    monkeypatch.setattr(rq, "_sending", lambda rt, base: contextlib.nullcontext())
    sent = len(calls)
    waited, login = asyncio.run(scenario())
    assert not login.error and "request-login" in rt.http.logins
    assert waited.error == "refused: a login came into the session while this request was out: it is not sent"
    assert [c.url for c in calls[sent:]] == ["https://a.example/"]


def test_a_call_counts_as_out_while_it_fills_its_cookie_refs(make, tmp_path, monkeypatch):
    # a call read the session's login (none) and awaited its {cookie:NAME} refs before it was counted
    # out, so a login came in meanwhile and the call went out as a plain one (review 2026-12-01)
    rt, calls = make(lambda c: html("<p>ok</p>"))
    plain, gate = rq._fill_cookie_refs, asyncio.Event()

    async def fill(rt, sname, host, https, caller, filled):
        if "X-Slow" in caller:
            await gate.wait()
        return await plain(rt, sname, host, https, caller, filled)

    monkeypatch.setattr(rq, "_fill_cookie_refs", fill)

    async def scenario():
        waiting = asyncio.create_task(rq.http_request(rt, "https://a.example/slow", headers={"X-Slow": "1"},
                                                      session="login"))
        await asyncio.sleep(0.1)
        login = await rq.http_request(rt, "https://a.example/", storage_state=state_file(tmp_path), session="login")
        gate.set()
        return await waiting, login

    waited, login = asyncio.run(scenario())
    assert login.error == ("not sent: session 'login' has 1 call out: a login goes into a session with none out; "
                           "retry once they are answered")
    assert not waited.error and rt.http.logins == {}
    assert [c.url for c in calls] == ["https://a.example/slow"]


TOKEN, CODE, CSRF = "eyJhbGciOi.Acc3ss-T0ken.sig", "Auth0rizati0n-C0de-77", "Csrf-T0ken-Of-The-F0rm"


def test_a_login_sessions_reply_withholds_the_secrets_its_answers_hand_out(make, tmp_path):
    # a bearer token in an api's json, an oauth code in a redirect and a csrf token in a form went to
    # the model as they were (review 2026-12-01)
    answers = {
        "https://a.example/token": as_json({"access_token": TOKEN, "token_type": "Bearer", "expires_in": 3600,
                                            "user": {"name": "alice", "idToken": TOKEN + "-id"}}),
        "https://a.example/authorize": Resp(302, b"", [f"Location: https://a.example/cb?code={CODE}&state=xyzxyzxyz"]),
        "https://a.example/cb": html("<p>signed in</p>"),
        "https://a.example/form": html(f'<meta name="csrf-token" content="{CSRF}"><form action="/x">'
                                       f'<input type="hidden" name="authenticity_token" value="{CSRF}">'
                                       f'<input name="query" value="plain-search-words"></form>'),
        "https://a.example/oauth": Resp(200, f"access_token={TOKEN}x&scope=repo".encode(),
                                        ["Content-Type: application/x-www-form-urlencoded"]),
        "https://a.example/echo": html(f"<p>you sent {TOKEN} and {CODE}</p>"),
    }
    rt, calls = make(lambda c: answers[c.url.split("?")[0]])
    token = run(rt, "https://a.example/token", storage_state=state_file(tmp_path), session="login")
    code = run(rt, "https://a.example/authorize", session="login")
    form = run(rt, "https://a.example/form", session="login")
    oauth = run(rt, "https://a.example/oauth", session="login")
    echo = run(rt, "https://a.example/echo", session="login")
    assert token.json["access_token"] == "{withheld:access_token}" and token.json["token_type"] == "Bearer"
    assert token.json["user"] == {"name": "alice", "idToken": "{withheld:idToken}"}
    assert code.redirects == ["302 https://a.example/authorize -> https://a.example/cb?code={withheld:code}&state=xyzxyzxyz"]
    assert code.url == "https://a.example/cb?code={withheld:code}&state=xyzxyzxyz"
    assert form.tokens == {"csrf-token": "{withheld:csrf-token}"}
    assert form.forms[0].fields == {"authenticity_token": "{withheld:csrf-token}", "query": "plain-search-words"}
    assert oauth.text == "access_token={withheld:access_token}&scope=repo"
    # a later reply of the session that echoes them withholds them too
    assert echo.text == "you sent {withheld:access_token} and {withheld:code}"
    for r in (token, code, form, oauth, echo):
        assert not r.error and all(s not in models.reply_json(r) for s in ("Acc3ss", "C0de-77", "F0rm"))
    # a session without a login shows what it is given
    assert run(rt, "https://a.example/token", session="plain").json["access_token"] == TOKEN
    # fresh_session forgets them with the login
    run(rt, "https://a.example/cb", session="login", fresh_session=True)
    assert TOKEN in run(rt, "https://a.example/echo", session="login").text


def test_a_login_session_fills_none_of_the_logins_cookies_into_a_header(make, tmp_path):
    # a {cookie:NAME} of the login put its value into a Referer or another header a site or a proxy
    # logs (review 2026-12-01)
    rt, calls = make(lambda c: html("<p>ok</p>"))
    run(rt, "https://a.example/", storage_state=state_file(tmp_path), session="login", cookies={"pref": "dark-mode"})
    sent = len(calls)
    r = run(rt, "https://a.example/", session="login", headers={"Referer": "https://a.example/?s={cookie:sid}"})
    assert r.error == ("not sent: header Referer names the cookie 'sid', one of the session's login (storage_state): "
                       "a login's cookies go out in the Cookie header alone")
    assert len(calls) == sent
    assert not run(rt, "https://a.example/", session="login", headers={"X-Pref": "{cookie:pref}"}).error
    assert calls[-1].extra_headers["X-Pref"] == "dark-mode"


def test_storage_state_with_response_id_reads_nothing(make, tmp_path, monkeypatch):
    rt, calls = make(lambda c: html("<p>ok</p>"))
    r = run(rt, "https://a.example/")
    monkeypatch.setattr(rq, "os", _Untouchable())
    again = run(rt, "https://a.example/", response_id=r.response_id, storage_state="C:/logins/state.json")
    assert "storage_state not read: response_id reads a kept answer and sends nothing" in again.notes
    assert len(calls) == 1 and rt.http.logins == {}


# -- the second review of 2026-11-29: a login's renewals, the mask's bounds, the log -----------------

def test_storage_state_is_refused_naming_the_setting_while_login_import_is_off(make, tmp_path, monkeypatch):
    rt, calls = make(lambda c: html("<p>ok</p>"), login=False)
    path = state_file(tmp_path)
    monkeypatch.setattr(rq, "os", _Untouchable())
    r = run(rt, "https://a.example/", storage_state=path, session="login")
    assert r.error == ("not sent: storage_state is off: LOGIN_IMPORT = True in the data folder's config.py turns it "
                       "on, for a login file of your own (config.example.py says what a login session may do)")
    assert calls == [] and rt.http.logins == {}


def test_a_login_value_renewed_by_the_answer_that_echoes_it_is_masked(make, tmp_path):
    # review 2026-11-29: the login's values were read from the jar before the request went out, by the
    # domain and path the file gave them: a token refresh's new value, an sso redirect's, and one
    # renewed under Domain= stood in the reply as they were
    renewed, again = "R3newed-" + _hex(24), "S3cond-" + _hex(24)

    def answer(c):
        jar = rt.http.session(c.session).cookies.jar
        if c.url == "https://a.example/refresh":
            jar.set_cookie(_jar_cookie("sid", renewed, ".a.example"))  # Set-Cookie: sid=...; Domain=a.example
            return as_json({"token": renewed})
        if c.url == "https://a.example/sso":
            jar.set_cookie(_jar_cookie("sid", again, "a.example"))
            return Resp(302, b"", [f"Location: https://a.example/home?s={again}"])
        return html(f"<p>signed in as {again}</p>")

    rt, calls = make(answer)
    one = run(rt, "https://a.example/refresh", storage_state=state_file(tmp_path), session="login")
    two = run(rt, "https://a.example/sso", session="login")
    assert one.json == {"token": "{cookie:sid}"} and renewed not in models.reply_json(one)
    assert two.redirects == ["302 https://a.example/sso -> https://a.example/home?s={cookie:sid}"]
    assert two.text == "signed in as {cookie:sid}" and again not in models.reply_json(two)


def test_a_login_value_renewed_while_fresh_session_ends_the_login_is_masked(make, tmp_path):
    # review 2026-11-29: fresh_session ended the login while a request of it was out, and the value its
    # answer renewed was neither in the login the mask then read nor kept off the session's file
    renewed = "R3newed-" + _hex(24)

    def answer(c):
        jar = rt.http.session(c.session).cookies.jar
        for name in ("request-login", "request-login@safari", "request-login@firefox"):  # _drop_jars, meanwhile
            rt.http.drop_session(name)
            rq._state(rt).logins.pop(name, None)
        jar.set_cookie(_jar_cookie("sid", renewed, "a.example"))
        return html(f"<p>your session: {renewed}</p>")

    rt, calls = make(answer)
    r = run(rt, "https://a.example/me", storage_state=state_file(tmp_path), session="login")
    assert r.text == "your session: {cookie:sid}" and renewed not in models.reply_json(r)
    # the renewal stayed in the jar the request went out with: the session's new one holds none of it
    assert held(rt, "request-login") == []


def test_a_kept_answer_read_again_is_masked_for_the_login_as_it_stands(make, tmp_path):
    # review 2026-11-29: a value the login took on after its answer was kept showed when that was read again
    later = "L4ter-" + _hex(24)

    def answer(c):
        if c.url == "https://a.example/renew":
            rt.http.session(c.session).cookies.jar.set_cookie(_jar_cookie("sid", later, "a.example"))
            return html("<p>renewed</p>")
        return html(f"<p>{'x' * 300} next: {later}</p>")

    rt, calls = make(answer)
    first = run(rt, "https://a.example/sso", storage_state=state_file(tmp_path), session="login", max_chars=200)
    run(rt, "https://a.example/renew", session="login")
    again = run(rt, "https://a.example/sso", session="login", response_id=first.response_id, offset=200)
    assert first.response_id and again.text.endswith(" next: {cookie:sid}") and later not in models.reply_json(again)


def test_a_kept_answer_with_more_values_to_watch_for_than_are_checked_is_not_shown_again(make, tmp_path, monkeypatch):
    rt, calls = make(lambda c: html("<p>" + "x" * 300 + "</p>"))
    monkeypatch.setattr(rq, "MASK_MAX_SECRETS", 1)
    first = run(rt, "https://a.example/", storage_state=state_file(tmp_path), session="login", max_chars=200)
    rt.http.session("request-login").cookies.jar.set_cookie(_jar_cookie("sid", "R3newed-" + _hex(24), ".a.example"))
    again = run(rt, "https://a.example/", session="login", response_id=first.response_id, offset=200)
    assert again.error == ("not shown: 2 values to watch the answer for (the cookies its headers name, withheld "
                           "values, the session's login), more than the 1 an answer is checked for "
                           "(MASK_MAX_SECRETS); fresh_session=true ends a login")
    assert first.response_id and not again.text


def test_more_values_to_watch_for_than_an_answer_is_checked_for_are_not_sent(make, monkeypatch):
    # review 2026-11-29: 1,000 cookie references made one call take 295 s, 254 of them on the event loop
    rt, calls = make(lambda c: html("<p>ok</p>"))
    monkeypatch.setattr(rq, "MASK_MAX_SECRETS", 2)
    asyncio.run(rt.http.import_cookies("request", [{"name": f"c{i}", "value": f"V4lue-{i}-{_hex(24)}",
                                                    "domain": "a.example"} for i in range(3)]))
    assert not run(rt, "https://a.example/", headers={"X-Refs": "{cookie:c0} {cookie:c1}"}).error
    r = run(rt, "https://a.example/", headers={"X-Refs": "{cookie:c0} {cookie:c1} {cookie:c2}"})
    assert r.error == ("not sent: 3 values to watch the answer for (the cookies its headers name, withheld values, "
                       "the session's login), more than the 2 an answer is checked for (MASK_MAX_SECRETS); "
                       "fresh_session=true ends a login")
    assert len(calls) == 1


def test_values_with_more_escapes_than_an_answer_is_checked_for_are_not_sent(make, monkeypatch):
    # measured 2026-11-29: each character a writer may escape costs about 0.33 ms to compile, and the
    # patterns of 200 values of 64 of them held the event loop 4.6 s
    rt, calls = make(lambda c: html("<p>ok</p>"))
    monkeypatch.setattr(rq, "MASK_MAX_ESCAPES", 20)
    asyncio.run(rt.http.import_cookies("request", [
        {"name": "plain", "value": "T0ken-ab_cd.ef0123", "domain": "a.example"},
        {"name": "punct", "value": "T0k3n-!#$%&'()*+-./:<=>?@[]^_`{|}~", "domain": "a.example"}]))
    assert not run(rt, "https://a.example/", headers={"X-T": "{cookie:plain}"}).error
    r = run(rt, "https://a.example/", headers={"X-T": "{cookie:plain}", "X-P": "{cookie:punct}"})
    assert r.error == ("not sent: the values to watch the answer for (the cookies its headers name, withheld values, "
                       "the session's login) hold 32 characters a writer may escape, more than the 20 an answer is "
                       "checked for (MASK_MAX_ESCAPES); fresh_session=true ends a login")
    assert len(calls) == 1


def _punct(n, seed):
    """n made-up punctuation characters, no part of which repeats much."""
    marks = "!#$%&'()*+-./:<=>?@[]^_`{|}~"
    raw = b"".join(hashlib.sha256(f"{seed}-{i}".encode()).digest() for i in range(n // 32 + 1))
    return "".join(marks[b % len(marks)] for b in raw[:n])


def test_a_call_refused_for_its_values_costs_no_mask(make):
    # measured 2026-11-29: the reply of a call refused for its values was masked for them all the same,
    # which compiled their patterns: 4.3 s for 200 values of 64 punctuation characters
    rt, calls = make(lambda c: html("<p>ok</p>"))
    # "a", their one letter, stands in every reply: each value is looked for in each text
    values = {f"c{i}": "a" + _punct(64, i) for i in range(200)}
    asyncio.run(rt.http.import_cookies("request", [{"name": k, "value": v, "domain": "a.example"}
                                                   for k, v in values.items()]))
    headers = {"X-Refs": " ".join("{cookie:%s}" % k for k in values)}
    r = quick(lambda: run(rt, "https://a.example/?q=1", headers=headers))
    assert r.error.startswith("not sent: the values to watch the answer for (the cookies its headers name, withheld "
                              "values, the session's login) hold 12,800 characters a writer may escape")
    assert calls == [] and r.url == "https://a.example/?q=1"


def test_the_event_loop_compiles_no_pattern_of_the_mask(make, monkeypatch):
    # measured 2026-11-29: a reply's headers, url and redirects are masked on the event loop, and
    # compiling there the patterns of 200 values of 64 punctuation characters held it 4.6 s
    real, compiled = rq._text_pattern, []

    def recording(secret):
        compiled.append(threading.current_thread() is threading.main_thread())
        return real(secret)

    monkeypatch.setattr(rq, "_text_pattern", recording)
    values = {f"c{i}": f"a{i:03d}" + "!#$%&'()*+-./:<=>?@[]^_`{|}~"[i % 7:] + "q" for i in range(20)}
    echo = " ".join(values.values())
    rt, calls = make(lambda c: Resp(200, echo.encode(), ["Content-Type: text/plain", f"X-Echo: {echo}"]))
    asyncio.run(rt.http.import_cookies("request", [{"name": k, "value": v, "domain": "a.example"}
                                                   for k, v in values.items()]))
    r = run(rt, "https://a.example/", headers={"X-Refs": " ".join("{cookie:%s}" % k for k in values)})
    assert not r.error and r.headers["x-echo"] == " ".join("{cookie:%s}" % k for k in values)
    assert len(compiled) == 20 and not any(compiled)


def test_a_secret_without_a_letter_or_digit_is_masked_as_it_is_written_at_memchrs_pace():
    # review 2026-11-29: such a secret has no anchor to look for first, and every text took its regex
    marks = "!#$%&'()*+,-./:;<=>?@[]^_`{|}~"
    filled = rq._Filled()
    for i in range(200):
        rq._hold(filled, marks[i % 30] + marks[i // 30] + "!#$%&'()*+,-./", "{cookie:c%d}" % i)
    body = "&" * 1_000_000
    assert quick(rq._masked, body, filled) == body
    assert quick(rq._masked, body.encode(), filled) == body.encode()
    assert rq._masked("a=" + marks[0] + marks[0] + "!#$%&'()*+,-./ b", filled) == "a={cookie:c0} b"


def test_the_reply_is_masked_off_the_event_loop_and_not_shown_past_its_time(make, tmp_path, monkeypatch):
    # review 2026-11-29: the reply's mask ran on the event loop: 1,000 cookie references held it 254 s
    real = rq._masked_reply

    def slow(reply, filled):
        time.sleep(1.5)
        return real(reply, filled)

    monkeypatch.setattr(rq, "_masked_reply", slow)
    monkeypatch.setattr(rq, "RENDER_TIMEOUT_S", 0.3)
    rt, calls = make(lambda c: html(f"<p>your session: {SID}</p>"))
    gaps = []

    async def ticking():
        async def ticker():
            last = time.monotonic()
            while True:
                await asyncio.sleep(0.02)
                gaps.append(time.monotonic() - last)
                last = time.monotonic()

        task = asyncio.create_task(ticker())
        try:
            return await rq.http_request(rt, "https://a.example/me", storage_state=state_file(tmp_path),
                                         session="login")
        finally:
            task.cancel()

    try:
        r = asyncio.run(ticking())
    finally:
        _wait_for_readings()
    assert r.error == ("not shown: checking the answer for the values it may echo (cookies its headers name, "
                       "withheld values, a login) took over 0.3s")
    assert (r.status, r.text, r.headers, r.url) == (None, "", {}, "") and max(gaps) < 0.6


def test_calls_masked_at_once_compile_each_secret_once(monkeypatch):
    # review 2026-11-29: past the caches' 256 patterns, 1,000 references were compiled again for every field;
    # past the shared 1,024 more than about 5 calls at once did the same (2026-11-30)
    compiled = []
    real = rq._text_pattern
    monkeypatch.setattr(rq, "_text_pattern", lambda secret: compiled.append(secret) or real(secret))
    sets = [rq._Filled() for _ in range(6)]
    for n, filled in enumerate(sets):
        for i in range(rq.MASK_MAX_SECRETS):
            rq._hold(filled, f"T{n}+{i:03d}+{_hex(64)[i % 40:][:20]}", "{cookie:c%d}" % i)
    text = " ".join(secret for filled in sets for secret in filled)
    for _ in range(3):
        for filled in sets:
            masked = rq._masked_text(text, filled)
            assert not any(secret in masked for secret in filled)
    assert len(compiled) == sum(map(len, sets)) == 6 * rq.MASK_MAX_SECRETS


_LOGINS = os.path.join(os.sep, "logins")


@pytest.mark.parametrize("path, links, asked", [
    ("/./net/attacker.example/state.json", {}, []),
    ("/logins/../net/attacker.example/state.json", {}, [_LOGINS]),
    ("/logins/link/state.json", {os.path.join(_LOGINS, "link"): "../net/attacker.example"},
     [_LOGINS, os.path.join(_LOGINS, "link"), _LOGINS]),
])
def test_an_automount_the_walk_comes_to_is_refused_before_it_is_looked_at(monkeypatch, path, links, asked):
    # review 2026-11-29: the text check took /./net/host, /logins/../net/host and a link to ../net/host
    # for no automount, and the walk's lstat of /net/host had autofs mount the host
    monkeypatch.setattr(rq, "_AUTOMOUNTS", ("/net/", "/network/"))
    fake = _Links(links)
    monkeypatch.setattr(rq, "os", fake)
    with pytest.raises(rq._Refused) as refused:
        rq._resolved(path)
    assert str(refused.value) == rq._NETWORK_PATH and fake.asked == asked


def test_a_servers_text_is_masked_before_it_is_cut(make, monkeypatch):
    # review 2026-11-29: a status reason was cut at 80 characters, a profile's try at 500, a wall at 300
    # and a toll page's fault at 200 before the mask, and each showed the first part of a value in it
    token = _hex(600)
    toll = html("<html><body><script>document.cookie='t=1';location.reload()</script></body></html>")
    answers = {"https://a.example/reason": Resp(403, b'{"no": 1}', ["Content-Type: application/json"],
                                                reason="x" * 60 + " " + token),
               "https://a.example/wall": toll, "https://a.example/broken": html("<p>page</p>")}
    rt, calls = make(lambda c: answers[c.url])
    real = rq.tolls.detect

    def detect(status, url, html_):
        if url.endswith("/broken"):
            raise ValueError("x" * 150 + token)
        return real(status, url, html_)

    async def pay(http, session, url, html_, lang, kind, bucket=None):
        raise net.Blocked("x" * 200 + token)

    monkeypatch.setattr(rq.tolls, "detect", detect)
    monkeypatch.setattr(rq.tolls, "pay", pay)
    for jar in ("request", "request@safari", "request@firefox"):
        asyncio.run(rt.http.import_cookies(jar, [{"name": "tok", "value": token, "domain": "a.example"}]))
    reason, wall, broken = (run(rt, f"https://a.example/{path}", headers={"X-Tok": "{cookie:tok}"})
                            for path in ("reason", "wall", "broken"))
    for r in (reason, wall, broken):
        assert token[:12] not in models.reply_json(r) and token[-12:] not in models.reply_json(r)
    assert reason.error.startswith("http 403 " + "x" * 60 + " {cookie:tok}: ")
    paid = "the javascript cookie wall, not paid: " + "x" * 200 + "{cookie:tok}"
    assert wall.tried == [f"chrome: a wall ({paid})", f"safari: a wall ({paid})"]
    assert wall.error.startswith(f"blocked: a bot wall ({paid}), http 200")
    assert f"the page could not be read for a toll (ValueError: {'x' * 150}{{cookie:tok}}); taken as it is" in broken.notes


def test_a_login_sessions_errors_and_toll_faults_reach_the_log_without_their_query(make, tmp_path, caplog,
                                                                                    monkeypatch):
    # review 2026-11-29: the error a log line kept, and a toll page's fault, named the login's urls whole
    real = rq.tolls.detect

    def detect(status, url, html_):
        if url.startswith("https://a.example/broken"):
            raise ValueError("Invalid IPv6 URL: https://a.example/next?code=QU3RY-0F-THE-FAULT")
        return real(status, url, html_)

    monkeypatch.setattr(rq.tolls, "detect", detect)
    rt, calls = make(lambda c: Resp(302, b"", [f"Location: https://a.example/loop?n={len(calls)}&q=QU3RY-0F-THE-L00P"])
                     if "/loop" in c.url else html("<p>page</p>"))
    with caplog.at_level(logging.DEBUG, logger="weltsuche"):
        loop = run(rt, "https://a.example/loop", storage_state=state_file(tmp_path), session="login")
        broken = run(rt, "https://a.example/broken?q=QU3RY-0F-THE-PAGE", session="login")
    assert loop.error.startswith("too many redirects") and "QU3RY-0F-THE-L00P" in loop.error
    assert any(n.startswith("the page could not be read for a toll") and "QU3RY-0F-THE-FAULT" in n for n in broken.notes)
    assert "the last to https://a.example/loop?…" in caplog.text and "reading https://a.example/broken for a toll" in caplog.text
    assert "QU3RY" not in caplog.text


# -- the third review of 2026-11-30: a login's request across fresh_session, Host, Range ----------------

def _drop_login(rt):
    for name in ("request-login", "request-login@safari", "request-login@firefox"):  # _drop_jars, meanwhile
        rt.http.drop_session(name)
        rq._state(rt).logins.pop(name, None)


def test_a_fresh_session_while_a_login_request_is_out_ends_it_at_its_next_hop(make, tmp_path):
    # review 2026-11-30: each hop looked the session up by name again, and after a concurrent
    # fresh_session the next ones went out unconfined: an off-site redirect followed with a code in
    # its url, a same-origin 307 with the login-filled header, its renewal saved to the cookie file
    def answer(c):
        if c.url.endswith("/start"):
            _drop_login(rt)
            return Resp(302, b"", ["Location: https://evil.example/cb?code=abc"])
        if c.url.endswith("/form"):
            _drop_login(rt)
            return Resp(307, b"", ["Location: /next"])
        rt.http.session(c.session).cookies.jar.set_cookie(_jar_cookie("sid", "R3newed-" + _hex(24), "a.example"))
        return html("<p>never</p>")

    rt, calls = make(answer)
    rt.config.LOGIN_METHODS = list(rq.METHODS)  # its 307 follows a POST
    off = run(rt, "https://a.example/start", storage_state=state_file(tmp_path), session="login")
    same = run(rt, "https://a.example/form", storage_state=state_file(tmp_path), session="login", method="POST",
               headers={"X-Requested-With": "XMLHttpRequest"}, form={"a": "1"})
    refused = ("refused: fresh_session ended the session's login while this request was out: its next request is "
               "not sent (a redirect led there)")
    assert off.error == refused and same.error == refused
    assert [c.url for c in calls] == ["https://a.example/start", "https://a.example/form"]
    assert not list((tmp_path / "cookies").glob("*.json"))


def test_a_login_session_takes_no_host_or_range_header(make, tmp_path):
    # review 2026-11-30: a Host header sent the login's cookies, which curl picks by the url's host, to
    # another tenant behind the same front end; two Range reads split an echo where the mask saw neither
    # half whole
    rt, calls = make(lambda c: html("<p>ok</p>"))
    run(rt, "https://a.example/", storage_state=state_file(tmp_path), session="login")
    for headers in ({"Host": "evil.example"}, {"Range": "bytes=0-9"}, {"if-range": "x", "RANGE": "bytes=0-"}):
        r = run(rt, "https://a.example/", session="login", headers=headers)
        assert r.error == ("not sent: a session that holds a login (storage_state) takes no "
                           f"{', '.join(sorted(headers))} header from the caller")
    assert len(calls) == 1
    assert not run(rt, "https://a.example/", session="plain", headers={"Range": "bytes=0-9"}).error


def test_a_value_a_cut_or_partial_body_begins_or_ends_inside_of_is_masked(make, tmp_path):
    # review 2026-11-30: a body cut at max_bytes, or a part of one (http 206), ends or begins inside a
    # login's echo, and the mask, looking for the value whole, let the part through
    rt, calls = make(lambda c: Resp(206, f"{SID[11:]} and then {SID[:9]}".encode(), ["Content-Type: text/plain"]))
    r = run(rt, "https://a.example/part", storage_state=state_file(tmp_path), session="login")
    assert r.text == "{cookie:sid} and then {cookie:sid}"
    filled = {}
    rq._hold(filled, SID, "{cookie:sid}")
    # a cut body, its end alone: a beginning shorter than MASK_MIN_CHARS stays
    assert rq._masked_edges(b"tail " + SID[:12].encode(), filled, head=False) == b"tail {cookie:sid}"
    assert rq._masked_edges(SID[-12:].encode() + b" x " + SID[:7].encode(), filled, head=False) == (
        SID[-12:].encode() + b" x " + SID[:7].encode())


class _Hosts(ThreadingHTTPServer):
    """a server on 127.0.0.1 that answers every host name curl is pinned to
    it for, and keeps (host, path, the Cookie header) of each request."""

    def __init__(self, answer):
        self.seen = []
        server = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                host = (self.headers.get("Host") or "").rsplit(":", 1)[0]
                server.seen.append((host, self.path, sorted(filter(None, (self.headers.get("Cookie") or "").split("; ")))))
                status, headers = answer(host, self.path, server.server_address[1])
                self.send_response(status)
                for name, value in headers:
                    self.send_header(name, value)
                self.send_header("Content-Type", "text/plain")
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"ok")

            def log_message(self, *a):
                pass

        super().__init__(("127.0.0.1", 0), Handler)


def test_curl_sends_each_imported_cookie_to_its_own_domain_and_path_alone(tmp_path, monkeypatch):
    # real curl through net.Http and its jars, to made-up hosts pinned to a server on 127.0.0.1
    def answer(host, path, port):
        if (host, path) == ("a.example", "/start"):
            return 302, [("Location", f"http://sub.a.example:{port}/hop")]
        if (host, path) == ("sub.a.example", "/hop"):
            return 302, [("Location", f"http://b.example:{port}/landing")]
        if (host, path) == ("a.example", "/out"):
            return 302, [("Location", f"http://c.example:{port}/collect")]
        return 200, []

    server = _Hosts(answer)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    port = server.server_address[1]

    async def local(url):
        net.check_scheme(url)
        parts = urlsplit(url)
        return parts.hostname, parts.port, ["127.0.0.1"]

    monkeypatch.setattr(net, "vet_url", local)
    monkeypatch.setattr(net, "vet_ip", lambda url, ip: None)
    cfg = config(IMPERSONATE="chrome", IMPERSONATE_FALLBACKS=["safari"], LOGIN_IMPORT=True)
    http = net.Http(cfg, QuietBreakers(), tmp_path / "cookies")
    rt = SimpleNamespace(config=cfg, http=http)
    path = state_file(tmp_path, [
        cookie(value="HostOnly-1111"),
        cookie(name="wide", value="Domain-2222", domain=".a.example"),
        cookie(name="deep", value="Private-3333", path="/private"),
        cookie(name="sec", value="Secure-4444", secure=True),
        cookie(name="theirs", value="Other-5555", domain="b.example"),
    ])

    async def scenario():
        try:
            r = await rq.http_request(rt, f"http://a.example:{port}/start", session="login", storage_state=path)
            # every hop is on a site of the login: a.example's own subdomain, and b.example, whose cookie it holds
            assert not r.error and r.status == 200 and len(r.redirects) == 2, (r.error, r.redirects)
            for url, session in ((f"http://b.example:{port}/landing", "login"),
                                 (f"http://a.example:{port}/private/page", "login"),
                                 (f"http://sub.a.example:{port}/", "login"),
                                 (f"http://a.example:{port}/", "other")):
                r = await rq.http_request(rt, url, session=session)
                assert not r.error, r.error
            # a host of no site of the login gets nothing by any route: a redirect, a reader, an archive
            refused = [await rq.http_request(rt, url, session="login") for url in (
                f"http://a.example:{port}/out", f"http://c.example:{port}/",
                f"http://r.jina.ai:{port}/http://a.example/start", f"http://web.archive.org:{port}/web/2/http://a.example/")]
            assert [r.error.split(" is on none of the sites")[0] for r in refused] == [
                "refused: c.example", "refused: c.example", "refused: r.jina.ai", "refused: web.archive.org"]
            # fetch's own session, which the readers and archives of a rescue go through
            await http.request("fetch", "GET", f"http://a.example:{port}/", lang="en", check=False)
        finally:
            await http.close()

    try:
        asyncio.run(scenario())
    finally:
        server.shutdown()
        server.server_close()
    assert server.seen == [
        ("a.example", "/start", ["sid=HostOnly-1111", "wide=Domain-2222"]),
        # a domain cookie goes to the subdomain, the host-only one does not
        ("sub.a.example", "/hop", ["wide=Domain-2222"]),
        # another site of the login gets its own cookie alone, by the redirect and called itself
        ("b.example", "/landing", ["theirs=Other-5555"]),
        ("b.example", "/landing", ["theirs=Other-5555"]),
        ("a.example", "/private/page", ["deep=Private-3333", "sid=HostOnly-1111", "wide=Domain-2222"]),
        # a domain cookie goes to the subdomain, the host-only one does not
        ("sub.a.example", "/", ["wide=Domain-2222"]),
        # another session
        ("a.example", "/", []),
        # the redirect to c.example: its own hop on a.example, nothing after it
        ("a.example", "/out", ["sid=HostOnly-1111", "wide=Domain-2222"]),
        # fetch's session
        ("a.example", "/", []),
    ]
    # the secure cookie never went over plain http, and no value reached a cookie file
    assert not any("Secure-4444" in c for _, _, sent in server.seen for c in sent)
    assert not any(v in p.read_text(encoding="utf-8") for p in (tmp_path / "cookies").glob("*.json")
                   for v in ("HostOnly", "Domain-2222", "Private", "Secure-4444", "Other-5555"))


@pytest.mark.skipif(sys.platform != "win32", reason="junctions are windows'")
def test_a_junction_out_of_the_logins_folder_is_refused_unless_the_file_is_listed(make, tmp_path):
    # the folder rule judged the path as given, and a junction inside logins/ led the read to any file
    # (security review 2026-12-01)
    import _winapi
    rt, calls = make(lambda c: html("<p>ok</p>"))
    real = tmp_path / "elsewhere"
    write_state(real)
    (tmp_path / "logins").mkdir()
    junction = tmp_path / "logins" / "junction"
    _winapi.CreateJunction(str(real), str(junction))
    r = run(rt, "https://a.example/", storage_state=str(junction / "state.json"), session="login")
    assert r.error == ("not sent: storage_state: the path leads by a link out of the data folder's logins folder, "
                       "to no file LOGIN_FILES in config.py lists; it is not read") and calls == []
    # a file LOGIN_FILES lists is read through the link as listed
    rt.config.LOGIN_FILES = [str(junction / "state.json")]
    r = run(rt, "https://a.example/", storage_state=str(junction / "state.json"), session="login")
    assert not r.error and held(rt, "request-login") == [("sid", "a.example", "/")]
