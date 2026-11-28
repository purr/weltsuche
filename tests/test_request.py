"""offline tests of weltsuche/request.py (http_request, the touchdown): no
network. net.Http is real (sessions, cookie jars, cookie files in tmp_path)
except its request(), which sends each hop through net.Http._hop (vetting,
pins, the connected-address check) to a session whose request() answers
from a table, and net.vet_url, which resolves from DNS below. run:
uv run --frozen pytest -q tests/test_request.py"""

import asyncio
import gzip
import ipaddress
import json
import threading
import time
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest
from curl_cffi import CurlECode
from curl_cffi.requests import Headers
from curl_cffi.requests.exceptions import ImpersonateError, RequestException

from weltsuche import inspect_tool, jsonshape, models, net, settings
from weltsuche import request as rq

DNS = {"a.example": "93.184.216.34", "b.example": "93.184.216.35", "localhost": "127.0.0.1"}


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

    def build(routes, profiles=("chrome", "safari", "firefox")):
        cfg = SimpleNamespace(**{**settings._keys(settings.EXAMPLE), "IMPERSONATE": profiles[0],
                                 "IMPERSONATE_FALLBACKS": list(profiles[1:])})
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

    def slow(body, content_type):
        time.sleep(0.3)
        return real(body, content_type)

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
        return None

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

    def stuck(body, content_type):
        release.wait(10)
        return real(body, content_type)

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
                           f"for no call of session 's' to {origin} in this process; inspect the page again")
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
    assert rq._response_headers(resp) == ({"content-type": "text/html"}, [])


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
