"""offline tests of net.py: sessions and profiles, walls and failures, dns and
address vetting, redirects, cookies, bounded bodies, the network state.
run: uv run --frozen pytest -q tests/test_net.py"""

import asyncio
import collections
import email.utils
import json
import logging
import os
import socket
import threading
import time
from http.cookiejar import Cookie, CookieJar
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import quote, urlsplit

import pytest
from curl_cffi import CurlECode, CurlOpt
from curl_cffi.requests import Headers
from curl_cffi.requests.exceptions import ConnectionError as CurlConnectionError
from curl_cffi.requests.exceptions import DNSError, RequestException, Timeout

from tests.helpers import PAGES, PUBLIC_IP, PageResp, config, run
from weltsuche import net, state

# a syntactically valid v3 onion address: 56 base32 letters ending in "d"
V3 = "abcdefghijklmnopqrstuvwxyz234567" + "abcdefghijklmnopqrstuv" + "yd"


@pytest.fixture
def dns(monkeypatch):
    """getaddrinfo as a table: ip literals answer themselves, names under
    .invalid do not resolve, every other name is PUBLIC_IP. `asked` logs
    every name looked up."""
    asked = []

    def getaddrinfo(host, port, *a, **kw):
        asked.append(host)
        try:
            socket.inet_pton(socket.AF_INET6 if ":" in host else socket.AF_INET, host)
            ip = host
        except OSError:
            if host.endswith(".invalid") or host.isdigit():
                raise socket.gaierror(11001, "getaddrinfo failed") from None
            ip = PUBLIC_IP
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port))]

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    return asked


class Answer:
    """a curl_cffi response as the hop code reads it; a streamed one yields
    `chunks` (else `body` as one), each after its delay, then raises
    `breaks` when given."""

    def __init__(self, status=200, url="", headers=None, body=b"", ip=PUBLIC_IP, chunks=(), delay=0.0, breaks=None):
        self.status_code, self.url, self.primary_ip = status, url, ip
        self.headers = {"content-type": "text/html", **(headers or {})}
        self.content, self.text = body, body.decode()
        self.chunks, self.delay, self.breaks = list(chunks), delay, breaks
        self.quit_now = threading.Event()

    async def aiter_content(self):
        for chunk in self.chunks or ([self.content] if self.content else []):
            await asyncio.sleep(self.delay)
            if self.quit_now.is_set():
                return
            yield chunk
        if self.breaks is not None:
            raise self.breaks

    async def aclose(self):
        return None


def scripted(http, name, answers):
    """the session `name` answers from `answers` (a response, an exception
    to raise, or a callable of (session, url)); returns the log of sends."""
    s, sent = http.session(name), []

    async def request(method, url, **kw):
        sent.append(SimpleNamespace(method=method, url=url, **kw))
        answer = answers.pop(0)
        if callable(answer):
            answer = answer(s, url)
        if isinstance(answer, BaseException):
            raise answer
        answer.url = answer.url or url
        return answer

    s.request = request
    return sent


QUIET = dict(lang="en", check=False, spaced=False, warm=False, pay_tolls=False)


# -- small fixes -----------------------------------------------------------------------------

def test_sessions_ignore_environment_proxies_and_speak_http_only():
    s = net.Http(config(), None, ".").session("x")
    assert s.trust_env is False
    assert s.curl_options[CurlOpt.PROTOCOLS_STR] == "http,https"


def test_http_json_does_not_depend_on_the_optional_curl_decoder(monkeypatch, tmp_path):
    def forbidden(*args, **kwargs):
        pytest.fail("the optional curl decoder received an external response")

    monkeypatch.setattr("curl_cffi.requests.models.loads", forbidden, raising=False)
    session = net.Http(config(), None, tmp_path).session("api")
    for charset in ("utf-8", "utf-16", "iso-8859-1"):
        response = session.response_class()
        response.headers["Content-Type"] = f"application/json; charset={charset}"
        response.content = '{"value":"café"}'.encode(charset)
        assert response.json() == {"value": "café"}
    for malformed in (b'{"number":NaN}', b"[" * 5000 + b"]" * 5000):
        response = session.response_class()
        response.content = malformed
        with pytest.raises(ValueError):
            response.json()


def test_accept_language_takes_letters_and_hyphens_only():
    assert net.accept_language("e\nn") == "en-US,en;q=0.9"
    assert net.accept_language("zh-TW\r\nX-Evil: 1").startswith("zh-twx-evil")
    assert net.accept_language(None) == "en-US,en;q=0.9"


def test_describe_drops_curls_noise():
    e = RequestException("Failed to perform, curl: (28) Operation timed out after 25000 ms. "
                         "See https://curl.se/libcurl/c/libcurl-errors.html first for more details.")
    assert net.describe(e) == "RequestException: Operation timed out after 25000 ms."


def test_a_bug_is_named_on_one_line_with_where_its_traceback_is():
    where = "(a weltsuche bug; the traceback is in weltsuche.log in the data folder)"
    assert net.bug(KeyError("x")) == f"internal KeyError: 'x' {where}"
    # a bare TimeoutError says nothing: its type alone, no ": " after it
    assert net.bug(TimeoutError()) == f"internal TimeoutError {where}"
    assert net.bug(ValueError("1 validation error\n  field required"), "internal error,") == (
        f"internal error, ValueError: 1 validation error field required {where}")
    assert net.bug(RuntimeError("x" * 600)) == f"internal RuntimeError: {'x' * 500}…(+100 chars) {where}"
    assert net.bug(RequestException("Failed to perform, curl: (7) Could not connect")) == (
        f"internal RequestException: Could not connect {where}")


def test_failures_carry_their_status_and_rest():
    resp = SimpleNamespace(status_code=404, url="https://e.org/x", headers={}, text="<p>no</p>")
    with pytest.raises(net.Rejected) as e:
        net.classify(resp)
    assert e.value.status == 404

    class Open:
        async def reserve(self, bucket, gap):
            return 0.0

        async def status(self, bucket):
            return True, "a sibling was refused", 321

    async def go():
        async with net.Http(config(), Open(), ".")._slot("x", gap=0):
            pass

    with pytest.raises(net.Resting) as e:
        run(go())
    assert e.value.left == 321


# -- wall headers ----------------------------------------------------------------------------

def test_phrases_and_wall_headers_come_before_a_bare_403():
    u = "https://shop.example/item"
    assert net.challenge_marker(403, u, "hello") == "http 403"
    assert net.challenge_marker(403, u, "<p>Just a moment...</p>") == "just a moment"
    assert net.challenge_marker(200, u, "ok", headers={"cf-mitigated": "challenge"}) == "cf-mitigated: challenge"
    assert net.challenge_marker(503, u, "busy", headers={"x-dd-b": "1"}) == "x-dd-b: 1"
    assert net.challenge_marker(200, u, "ok", headers={"x-dd-b": "1"}) is None
    # a front header alone names who answered, never makes a wall
    for front in ({"cf-ray": "x"}, {"x-datadome": "protected"}, {"server": "AkamaiGHost"}, {"x-sucuri-id": "1"},
                  {"x-iinfo": "1"}):
        assert net.challenge_marker(200, u, "ok", headers=front) is None
    assert net.wall_error(403, "http 403", {"cf-ray": "x"}) == "blocked by cloudflare's bot wall (http 403)"
    assert net.wall_error(403, "http 403", {}) == "blocked by the site (http 403)"


def test_classify_names_the_vendor_and_reads_a_202_after_the_walls():
    waf = SimpleNamespace(status_code=202, url="https://www.amazon.fr/s?k=x", text="",
                          headers={"x-amzn-waf-action": "challenge"})
    with pytest.raises(net.Blocked, match=r"^aws waf challenge page from https://www.amazon.fr/s \(x-amzn-waf-action"):
        net.classify(waf)
    ddg = SimpleNamespace(status_code=202, url="https://html.duckduckgo.com/html/", text="", headers={})
    with pytest.raises(net.RateLimited, match=r"http 202 \(anomaly page\)"):
        net.classify(ddg)
    other = SimpleNamespace(status_code=202, url="https://api.example/x", text="", headers={})
    with pytest.raises(net.RateLimited) as e:
        net.classify(other)
    assert "anomaly" not in str(e.value)


# -- the onion guard -------------------------------------------------------------------------

@pytest.mark.parametrize("url", [
    f"http://{V3}.onion/",
    f"https://{V3}.tor2web.org/",
    f"https://{V3}-onion.example/",
    f"http://{V3}。onion/",
    f"http://{V3}.onion%20/",
    "http://" + "".join(f"%25{ord(c):02X}" for c in V3) + ".onion/",
    "https://archive.example/web/" + quote(quote(f"http://{V3}.onion/page")),
])
def test_an_onion_address_is_refused_before_any_lookup(url, dns):
    assert net.holds_onion(url)
    with pytest.raises(net.UnsafeUrl, match="read through tor only"):
        run(net.vet_url(url))
    assert dns == []


def test_a_clear_web_url_holds_no_onion():
    assert not net.holds_onion("https://example.com/" + "a" * 40 + "?id=" + "b" * 55)
    assert not net.holds_onion("https://www.wikipedia.org/wiki/Onion")


def test_cut_onions_keeps_the_first_16_letters():
    assert net.cut_onions(f"GET http://{V3}.onion/x") == f"GET http://{V3[:16]}….onion/x"


# -- dns fails closed, hosts as curl spells them -----------------------------------------------

def test_a_name_that_does_not_resolve_is_never_handed_to_curl(dns):
    with pytest.raises(DNSError, match="resolve"):
        run(net.vet_url("https://nowhere.invalid/"))
    # a host curl reads as a number is still judged as one
    with pytest.raises(net.UnsafeUrl, match="loopback"):
        run(net.vet_url("http://2130706433/"))


def test_a_host_with_an_empty_or_long_label_is_a_refusal():
    # the real resolver: its idna step refuses these before any lookup
    for url in ("http://a..invalid/", "http://" + "a" * 64 + ".invalid/"):
        with pytest.raises(net.UnsafeUrl, match="not a usable host name"):
            run(net.vet_url(url))


def test_ascii_host_decodes_and_encodes_the_host():
    assert urlsplit(net.ascii_host("https://b%C3%BCcher.test/a?q=1")).netloc == "xn--bcher-kva.test"
    assert net.ascii_host("https://user@%64ecoded.example:8443/x") == "https://user@decoded.example:8443/x"
    assert net.ascii_host("https://e.org/x") == "https://e.org/x"
    for bad in ("https://a%00b.example/", "https://a b.example/", "https://%ff.example/"):
        with pytest.raises(net.UnsafeUrl):
            net.ascii_host(bad)


def test_the_pin_table_keeps_the_most_recent_256_hosts():
    http = net.Http(config(), None, ".")
    for i in range(net.MAX_PINS):
        http._pin(f"h{i}.example", 443, [PUBLIC_IP])
    http._pin("h0.example", 443, [PUBLIC_IP])  # used again: the most recent now
    pins = http._pin("new.example", 443, [PUBLIC_IP])
    assert len(pins) == 256 and pins[-1] == f"new.example:443:{PUBLIC_IP}"
    assert f"h1.example:443:{PUBLIC_IP}" not in pins and f"h0.example:443:{PUBLIC_IP}" in pins
    assert http._pin("192.0.2.7", 443, ["192.0.2.7"]) == pins  # an address is no name to pin


# -- one vetted hop per request ------------------------------------------------------------------

def test_a_redirect_into_this_machine_is_refused_before_it_goes_out(dns, tmp_path):
    http = net.Http(config(), None, tmp_path)
    sent = scripted(http, "api", [Answer(302, headers={"location": "http://127.0.0.1/admin"}), Answer(200)])
    with pytest.raises(net.UnsafeUrl, match="loopback"):
        run(http.request("api", "GET", "https://api.example/v1", **QUIET))
    assert [s.url for s in sent] == ["https://api.example/v1"]
    assert sent[0].allow_redirects is False
    assert http.session("api").curl_options[CurlOpt.RESOLVE] == [f"api.example:443:{PUBLIC_IP}"]


def test_the_address_curl_connected_to_is_checked(dns, tmp_path):
    http = net.Http(config(), None, tmp_path)
    scripted(http, "api", [Answer(200, ip="10.0.0.7")])
    with pytest.raises(net.UnsafeUrl, match="private or reserved"):
        run(http.request("api", "GET", "https://rebind.example/", **QUIET))


def test_a_303_after_a_post_is_followed_as_a_get_without_its_body(dns, tmp_path):
    http = net.Http(config(), None, tmp_path)
    sent = scripted(http, "x", [Answer(303, headers={"location": "/done"}), Answer(200, body=b"<p>done</p>")])
    resp = run(http.request("x", "POST", "https://e.example/form", data="a=1", params={"p": "1"},
                            extra_headers={"Content-Type": "application/x-www-form-urlencoded"}, **QUIET))
    first, second = sent
    assert (first.method, first.data, first.params) == ("POST", "a=1", {"p": "1"})
    assert (second.method, second.url, second.data, second.json, second.params) == ("GET", "https://e.example/done", None, None, None)
    assert "Content-Type" not in second.headers and resp.text == "<p>done</p>"


@pytest.mark.parametrize("header", ["Authorization", "aUthorIZation", "X-Api-Key", "Cookie", None])
def test_html_followups_keep_credentials_at_their_origin(dns, tmp_path, header):
    http = net.Http(config(), None, tmp_path)
    page = b'<html><head><meta http-equiv="refresh" content="0; url=https://other.example/b"></head></html>'
    sent = scripted(http, "x", [Answer(200, body=page), Answer(200)])
    run(http.request("x", "GET", "https://api.example/a", extra_headers={header: "test"} if header else {},
                     cookies=None if header else {"s": "demo"}, **{**QUIET, "pay_tolls": True}))
    if header:
        assert [r.url for r in sent] == ["https://api.example/a"]
    else:
        assert len(sent) == 2 and sent[1].cookies is None


def test_credentials_stay_with_their_origin(dns, tmp_path):
    http = net.Http(config(), None, tmp_path)
    secret = {"Authorization": "token t", "Cookie": "a=1", "Proxy-Authorization": "p"}
    sent = scripted(http, "x", [Answer(302, headers={"location": "https://api.example/b"}),
                                Answer(302, headers={"location": "https://other.example/c"}), Answer(200)])
    run(http.request("x", "GET", "https://api.example/a", extra_headers=secret, cookies={"s": "1"}, **QUIET))
    same, other = sent[1], sent[2]
    assert same.headers["Authorization"] == "token t" and same.cookies == {"s": "1"}
    assert not {"Authorization", "Cookie", "Proxy-Authorization"} & set(other.headers) and other.cookies is None


@pytest.mark.parametrize("location,why", [("http://[x", "cannot be read"), ("https://e.example:25/", "port 25"),
                                          ("ftp://e.example/f", "only http and https")])
def test_a_redirect_that_cannot_be_followed_is_a_refusal(location, why, dns, tmp_path):
    http = net.Http(config(), None, tmp_path)
    sent = scripted(http, "x", [Answer(302, headers={"location": location}), Answer(200)])
    with pytest.raises(net.UnsafeUrl, match=why):
        run(http.request("x", "GET", "https://e.example/a", **QUIET))
    assert len(sent) == 1


def test_too_many_redirects(dns, tmp_path):
    http = net.Http(config(), None, tmp_path)
    scripted(http, "x", [Answer(302, headers={"location": f"/{i}"}) for i in range(net.MAX_REDIRECTS + 1)])
    with pytest.raises(net.TooManyRedirects):
        run(http.request("x", "GET", "https://e.example/a", **QUIET))


def test_the_cookies_of_the_hops_before_a_failure_are_saved(dns, tmp_path):
    http = net.Http(config(), None, tmp_path)

    def first(s, url):
        s.cookies.set("sid", "1", domain="e.example")  # what curl does with the hop's Set-Cookie
        return Answer(302, headers={"location": "https://e.example/b"})

    scripted(http, "x", [first, RequestException("curl: (56) Recv failure: Connection was reset")])
    with pytest.raises(RequestException):
        run(http.request("x", "GET", "https://e.example/a", **QUIET))
    assert run(net.Http(config(), None, tmp_path).has_cookie("x", "sid", "e.example"))


# -- navigate and its streamed read ---------------------------------------------------------------

def navigate(http, url="https://e.example/page", **kw):
    return run(http.navigate("fetch", url, lang="en", bucket="fetch:e.example", spaced=False,
                             **{"max_bytes": 10_000_000, "readable": lambda ctype: True, **kw}))


def test_navigate_records_its_hops_and_sends_the_callers_cookies(dns, tmp_path):
    http = net.Http(config(), None, tmp_path)
    sent = scripted(http, "fetch", [Answer(301, headers={"location": "/new"}), Answer(200, chunks=[b"<p>hi</p>"])])
    hops = []
    resp, body, cut = navigate(http, hops=hops, cookies={"theme": "dark"})
    assert body == b"<p>hi</p>" and cut == "" and resp.status_code == 200
    assert hops == [("https://e.example/page", 301), ("https://e.example/new", 200)]
    assert [s.cookies for s in sent] == [{"theme": "dark"}, {"theme": "dark"}] and sent[0].stream is True


def test_a_redirect_is_followed_unread_its_transfer_stopped_and_closed(dns, tmp_path):
    # navigate read a redirect's body before it followed it, up to a whole page's limit
    http = net.Http(config(), None, tmp_path)
    moved, closed = Answer(302, headers={"location": "/b"}, chunks=[b"x" * 1000] * 50), []

    async def aclose():
        closed.append(True)

    moved.aclose = aclose
    sent = scripted(http, "fetch", [moved, Answer(200, chunks=[b"<p>b</p>"])])
    resp, body, cut = navigate(http)
    assert (body, cut, resp.status_code) == (b"<p>b</p>", "", 200) and sent[1].url == "https://e.example/b"
    assert moved.quit_now.is_set() and closed == [True]


def test_sniff_stops_a_body_not_worth_reading_after_its_first_bytes(dns, tmp_path):
    http = net.Http(config(), None, tmp_path)
    scripted(http, "fetch", [Answer(200, headers={"content-type": "application/octet-stream"}, chunks=[b"\0" * 1024] * 10)])
    asked = []

    def sniff(ctype, url, head):
        asked.append((ctype, url, len(head)))
        return False

    _, body, cut = navigate(http, sniff=sniff)
    assert asked == [("application/octet-stream", "https://e.example/page", 4096)]
    assert len(body) == 4096 and cut == "not downloaded past its first bytes: not worth reading"


def test_max_bytes_may_depend_on_the_content_type(dns, tmp_path):
    http = net.Http(config(), None, tmp_path)
    scripted(http, "fetch", [Answer(200, headers={"content-type": "application/pdf"}, chunks=[b"x" * 100] * 5)])
    _, body, cut = navigate(http, max_bytes=lambda ctype: (250, "PDF_MAX_BYTES") if ctype == "application/pdf"
                            else (10, "FETCH_MAX_BYTES"))
    assert len(body) == 250 and cut == "cut at 250 bytes (PDF_MAX_BYTES)"


def test_a_body_that_keeps_coming_is_read_whole(dns, tmp_path):
    # TIMEOUT_S is silence, not the whole download: a chunk every 0.1 s for 0.6 s with TIMEOUT_S 0.25
    http = net.Http(config(TIMEOUT_S=0.25), None, tmp_path)
    scripted(http, "fetch", [Answer(200, chunks=[b"a"] * 6, delay=0.1)])
    _, body, cut = navigate(http)
    assert body == b"aaaaaa" and cut == ""


def test_a_body_that_goes_silent_is_cut_naming_the_stall(dns, tmp_path):
    http = net.Http(config(TIMEOUT_S=0.2), None, tmp_path)
    answer = Answer(200, chunks=[b"a"] * 3)

    async def stalling():
        yield b"abc"
        await asyncio.sleep(1)
        yield b"never"

    answer.aiter_content = stalling
    scripted(http, "fetch", [answer])
    _, body, cut = navigate(http)
    assert body == b"abc" and cut == "cut after 3 bytes: the server sent nothing more for 0s (TIMEOUT_S)"
    assert net.slow_cut(cut)


def test_a_body_that_never_ends_is_cut_at_the_total(dns, tmp_path):
    async def go():
        resp = Answer(200, chunks=[b"a"] * 50, delay=0.05)
        sink = net.io.BytesIO()
        size, cut = await net._read(resp, 1000, 1.0, sink, total_s=0.3)
        return size, cut

    size, cut = run(go())
    assert 0 < size < 50 and cut == f"cut after {size} bytes: the download took longer than 0s in all (BODY_MAX_S)"


def test_nothing_at_all_is_a_timeout(dns, tmp_path):
    http = net.Http(config(TIMEOUT_S=0.1), None, tmp_path)
    scripted(http, "fetch", [Answer(200, chunks=[b"late"], delay=1)])
    with pytest.raises(Timeout, match="TIMEOUT_S"):
        navigate(http)


def test_a_connection_that_breaks_keeps_what_arrived(dns, tmp_path):
    http = net.Http(config(), None, tmp_path)
    scripted(http, "fetch", [Answer(200, chunks=[b"x" * 100], breaks=RequestException("curl: (56) Recv failure"))])
    _, body, cut = navigate(http)
    assert body == b"x" * 100
    assert cut == "cut after 100 bytes: the connection broke (RequestException: Recv failure)"


def test_a_big_body_spills_to_the_data_folder_which_a_start_empties(dns, tmp_path):
    http = net.Http(config(), None, tmp_path / "cookies")
    scripted(http, "fetch", [Answer(200, headers={"content-type": "application/pdf"}, chunks=[b"%" * 1_000_000] * 9)])
    _, body, cut = navigate(http, spill=lambda ctype: ctype == "application/pdf")
    spill = tmp_path / "spill"
    try:
        assert cut == "" and body.tell() == 0 and len(body.read()) == 9_000_000
        # past SPOOL_MEMORY_BYTES it sits on disk, not in memory. the spill folder
        # stays empty on linux, whose temp files have no name (ci on linux, 2026-12-01)
        assert body._rolled and spill.is_dir()
    finally:
        body.close()
    (spill / "left-by-a-power-cut").write_bytes(b"x")
    net.Http(config(), None, tmp_path / "cookies")
    assert list(spill.iterdir()) == []


def test_a_spill_that_fails_still_closes_the_answer(dns, tmp_path):
    http = net.Http(config(), None, tmp_path / "cookies")
    answer, closed = Answer(200, chunks=[b"x"]), []

    async def aclose():
        closed.append(True)

    answer.aclose = aclose
    scripted(http, "fetch", [answer])

    def spill(ctype):
        raise OSError("no room for a spill folder")

    with pytest.raises(OSError):
        navigate(http, spill=spill)
    assert closed == [True]


def test_max_bytes_bounds_a_requests_body(dns, tmp_path, monkeypatch):
    http = net.Http(config(), None, tmp_path)
    sent = scripted(http, "x", [Answer(200, chunks=[b"x" * 100] * 3), Answer(200, chunks=[b"x" * 100] * 3),
                                Answer(200, body=b"whole"), Answer(200, chunks=[b"x" * 100] * 3)])
    resp = run(http.request("x", "GET", "https://e.example/a.csv", max_bytes=300, **QUIET))
    assert resp.content == b"x" * 300 and sent[0].stream is True
    with pytest.raises(net.TooLarge, match=r"^https://e.example/a.csv answered more than 250 bytes; not read further"):
        run(http.request("x", "GET", "https://e.example/a.csv", max_bytes=250, **QUIET))
    # without a bound it streams too, up to BODY_MAX_BYTES: curl buffered a whole body of any size
    # (security review 2026-12-01)
    assert run(http.request("x", "GET", "https://e.example/b", **QUIET)).content == b"whole" and sent[2].stream is True
    monkeypatch.setattr(net, "BODY_MAX_BYTES", 250)
    with pytest.raises(net.TooLarge, match=r"^https://e.example/c answered more than 250 bytes; not read further"):
        run(http.request("x", "GET", "https://e.example/c", **QUIET))


def test_a_bounded_body_that_breaks_off_is_no_answer(dns, tmp_path):
    http = net.Http(config(), None, tmp_path)
    scripted(http, "x", [Answer(200, chunks=[b"x" * 100], breaks=RequestException("curl: (56) Recv failure"))])
    with pytest.raises(Timeout, match="cut after 100 bytes: the connection broke"):
        run(http.request("x", "GET", "https://e.example/a.csv", max_bytes=1000, **QUIET))


# -- api quotas -----------------------------------------------------------------------------------

T = 1_764_320_000  # 2025-11-28, the server's clock in the answers below
DATE = email.utils.formatdate(T, usegmt=True)


@pytest.mark.parametrize("headers, rest", [
    # github: requests left, the reset a unix time on the server's clock
    ({"x-ratelimit-remaining": "0", "x-ratelimit-reset": str(T + 42), "date": DATE},
     (42, "x-ratelimit-remaining 0, reset in 42s")),
    # openalex: credits left, fewer than the search cost; seconds to the reset
    ({"x-ratelimit-remaining": "5", "x-ratelimit-credits-used": "10", "x-ratelimit-reset": "3600"},
     (3600, "x-ratelimit-remaining 5 (a request costs 10), reset in 3600s")),
    # core: an iso time
    ({"x-ratelimit-remaining": "0", "x-ratelimit-retry-after": "2025-11-28T08:54:40Z", "date": DATE},
     (80, "x-ratelimit-remaining 0, reset in 80s")),
    # hugging face (drafts -07 to -09) and the draft of 2026-11 with a cost
    ({"ratelimit": '"api";r=0;t=55', "ratelimit-policy": '"fixed window";"api";q=500;w=300'},
     (55, "RateLimit 0, reset in 55s")),
    ({"ratelimit": "default;a=2;w=50;c=5"}, (50, "RateLimit 2 (a request costs 5), reset in 50s")),
    # no reset named: the policy's window, else QUOTA_WINDOW_S
    ({"ratelimit": '"api";r=0', "ratelimit-policy": '"api";q=500;w=300'}, (300, "RateLimit 0, reset in 300s")),
    ({"x-discogs-ratelimit-remaining": "0"}, (60, "x-discogs-ratelimit-remaining 0, reset in 60s")),
    # gitlab's unix time, reddit's float count and seconds
    ({"ratelimit-remaining": "0", "ratelimit-reset": str(T + 90), "date": DATE},
     (90, "ratelimit-remaining 0, reset in 90s")),
    ({"x-ratelimit-remaining": "0.0", "x-ratelimit-reset": "340"}, (340, "x-ratelimit-remaining 0, reset in 340s")),
    # jina's unix time in milliseconds
    ({"x-ratelimit-remaining": "0", "x-ratelimit-reset": str((T + 120) * 1000), "date": DATE},
     (120, "x-ratelimit-remaining 0, reset in 120s")),
    # the spent one of two quotas
    ({"ratelimit": "default;a=40;w=10", "x-ratelimit-remaining": "0", "x-ratelimit-reset": "30"},
     (30, "x-ratelimit-remaining 0, reset in 30s")),
], ids=["github", "openalex", "core", "huggingface", "draft-12", "policy", "discogs", "gitlab", "reddit", "jina",
     "two"])
def test_a_spent_quota_rests_until_its_reset(headers, rest):
    assert net.quota_rest(headers) == rest


@pytest.mark.parametrize("headers", [
    {"x-ratelimit-remaining": "12", "x-ratelimit-reset": "60"},
    # an openalex lookup costs nothing
    {"x-ratelimit-remaining": "0", "x-ratelimit-credits-used": "0"},
    # the reset has come
    {"x-ratelimit-remaining": "0", "x-ratelimit-reset": str(T - 5), "date": DATE},
    {"ratelimit": "default;a=50;w=30"},
    {"x-ratelimit-remaining": "²"},
    {"x-ratelimit-remaining": "9" * 5000},
    {"ratelimit": "a=0" * 5000},
    {},
])
def test_quota_left_or_unreadable_rests_nothing(headers):
    assert net.quota_rest(headers) is None


def test_a_live_github_search_answer_is_read_as_the_quota_it_leaves():
    # the rate-limit headers and date of an anonymous github repository search,
    # seen live 2026-11-28: 9 of 10 left, the reset a unix time 60 s past the
    # answer's date; the engine's search just before left no rest (status)
    headers = {"date": "Sat, 28 Nov 2026 18:19:14 GMT", "x-ratelimit-limit": "10", "x-ratelimit-remaining": "9",
               "x-ratelimit-reset": "1795890014", "x-ratelimit-resource": "search", "x-ratelimit-used": "1"}
    assert net.quota(headers) == ("x-ratelimit-remaining", 9.0, None, 60.0)
    assert net.quota_rest(headers) is None
    spent = {**headers, "x-ratelimit-remaining": "0", "x-ratelimit-used": "10"}
    assert net.quota_rest(spent) == (60.0, "x-ratelimit-remaining 0, reset in 60s")


class Opened:
    """breakers that record what opened."""

    def __init__(self):
        self.opened = []

    async def open(self, name, seconds, reason):
        self.opened.append((name, seconds, reason))


def test_an_answer_that_spends_the_quota_rests_its_bucket_before_the_429(dns, tmp_path):
    breakers = Opened()
    http = net.Http(config(), breakers, tmp_path)
    # the server's clock is this one's: a date a year off restores skewed cookies first
    now = int(time.time())
    date = email.utils.formatdate(now, usegmt=True)
    spent = {"x-ratelimit-remaining": "0", "x-ratelimit-reset": str(now + 42), "date": date}
    scripted(http, "fetch", [Answer(200, url="https://api.core.ac.uk/v3/search/works/", headers=spent),
                             Answer(429, url="https://api.core.ac.uk/v3/search/works/", headers=spent)])
    scripted(http, "github", [Answer(200, url="https://api.github.com/search", headers={
        "x-ratelimit-remaining": "0", "x-ratelimit-reset": str(now + 86_400), "date": date})])
    run(http.request("fetch", "GET", "https://api.core.ac.uk/v3/search/works/", bucket="fetch:api.core.ac.uk", **QUIET))
    assert breakers.opened == [("fetch:api.core.ac.uk", 42,
                                "quota spent: x-ratelimit-remaining 0, reset in 42s from api.core.ac.uk")]
    # a 429 is its caller's to read; a reset a day off rests for BREAKER_BLOCK_S at most
    run(http.request("fetch", "GET", "https://api.core.ac.uk/v3/search/works/", bucket="fetch:api.core.ac.uk", **QUIET))
    run(http.request("github", "GET", "https://api.github.com/search", **QUIET))
    assert breakers.opened[1:] == [("github", 3600, "quota spent: x-ratelimit-remaining 0, reset in 86400s from "
                                                     "api.github.com")]


# -- network health -------------------------------------------------------------------------------

def test_network_state_reads_dns_down_from_three_hosts_and_ok_from_one_answer(monkeypatch):
    health = net.Health()
    monkeypatch.setattr(net, "HEALTH", health)

    def fails(host):
        with pytest.raises(DNSError), net._noted(f"https://{host}/"):
            raise DNSError(f"could not resolve host {host}")

    def answers(host):
        with net._noted(f"https://{host}/"):
            pass

    assert net.network_state()[0] == "unknown"
    slow = health.start()  # a request that started before the answer below: its failure says nothing
    answers("a.example")
    health.note("https://slow.example/", "dns", slow)
    fails("b.example")
    fails("c.example")
    assert net.network_state() == ("ok", "1 hosts answered in the last 60 s")  # two failed hosts are too few
    fails("d.example")
    state, evidence = net.network_state()
    assert state == "dns_down" and evidence == "3 hosts could not be resolved in the last 60 s and no host answered since"
    answers("e.example")
    assert net.network_state() == ("ok", "2 hosts answered in the last 60 s")


# -- address vetting, retry-after, challenge markers -------------------------------------

@pytest.mark.parametrize("ip", ["::127.0.0.1", "64:ff9b::7f00:1", "2002:c0a8:101::1", "::ffff:10.0.0.1"])
def test_vet_ip_judges_the_ipv4_address_an_ipv6_one_carries(ip):
    with pytest.raises(net.UnsafeUrl):
        net.vet_ip("http://x/", ip)


def test_vet_url_reads_numeric_hosts_as_curl_does():
    # windows' getaddrinfo knows none of these forms; curl reads them all as 127.0.0.1
    for host in ("2130706433", "0x7f000001", "0177.0.0.1", "127.1"):
        with pytest.raises(net.UnsafeUrl):
            asyncio.run(net.vet_url(f"http://{host}/"))
    assert net.numeric_host("cafe.de") is None and net.numeric_host("16843009") == "1.1.1.1"


@pytest.mark.parametrize("header, want", [("120", 120), ("²", None), ("9" * 5000, None), ("", None)])
def test_retry_after_reads_odd_headers_without_raising(header, want):
    assert net.retry_after_s(header) == want


def test_challenge_markers():
    assert net.challenge_marker(200, "https://yandex.ru/showcaptcha?x", "") == "challenge redirect"
    assert net.challenge_marker(403, "https://x.org/", "hello") == "http 403"
    assert net.challenge_marker(200, "https://x.org/", "<p>Just a moment...</p>") == "just a moment"
    # a query that quotes the marker is not a wall
    assert net.challenge_marker(200, "https://x.org/", "captcha solver review", query="captcha solver") is None
    # a mediawiki config is not a wall
    assert net.challenge_marker(200, "https://w.org/", "<script>wgConfirmEditForceShowCaptcha</script>ok") is None



def test_amazons_not_found_page_is_no_bot_wall():
    # every amazon error page carries the automated-access notice, its own not-found page too: a guessed asin
    # read as "blocked: a bot wall", and the search went the wrong way (2026-11-29)
    page = (PAGES / "amazon" / "not_found.html").read_text(encoding="utf-8")
    assert net.challenge_marker(404, "https://www.amazon.de/dp/B0ZZZZZZZZ", page) is None
    # the automated-access page (http 503) stays a wall, and a 404 without the not-found page's links too
    automated = page.replace("ref=cs_404_", "ref=cs_503_")
    assert net.challenge_marker(503, "https://www.amazon.de/dp/B0ZZZZZZZZ", page) == "api-services-support@amazon.com"
    assert net.challenge_marker(404, "https://www.amazon.de/dp/B0ZZZZZZZZ", automated) == "api-services-support@amazon.com"

# -- profiles ----------------------------------------------------------------------------

def test_profiles_and_session_names():
    http = net.Http(config(IMPERSONATE="chrome", IMPERSONATE_FALLBACKS=["safari", "chrome", "firefox"]), None, ".")
    assert http.profiles() == ["chrome", "safari", "firefox"]
    assert http.session_name("fetch", None) == "fetch"
    assert http.session_name("fetch", "chrome") == "fetch"
    assert http.session_name("fetch", "safari") == "fetch@safari"
    assert http.session_name("fetch@safari", "firefox") == "fetch@safari"


def test_request_rotates_profiles_on_block():
    http = net.Http(config(IMPERSONATE="chrome", IMPERSONATE_FALLBACKS=["safari", "firefox"]), None, ".")
    seen = []

    async def once(name, method, url, **kw):
        seen.append((name, kw["spaced"]))
        if name != "x@firefox":
            raise net.Blocked(f"wall for {name}")
        return "page"

    http._request_once = once
    assert asyncio.run(http.request("x", "GET", "https://e.org/", lang="en")) == "page"
    # the first try is spaced, the retries go out at once
    assert seen == [("x", True), ("x@safari", False), ("x@firefox", False)]


def test_a_preferred_profile_goes_first_and_the_others_follow_on_a_wall():
    http = net.Http(config(IMPERSONATE="chrome", IMPERSONATE_FALLBACKS=["safari", "firefox"]), None, ".")
    seen, walled = [], {"x@firefox"}

    async def once(name, method, url, **kw):
        seen.append(name)
        return SimpleNamespace(status_code=403 if name in walled else 200, url=url, text="", content=b"", headers={})

    http._request_once = once
    token = net.ROTATE_ON_WALL.set(True)
    try:
        resp = asyncio.run(http.request("x", "GET", "https://e.org/", lang="en", check=False, document=False,
                                        prefer="firefox"))
        assert seen == ["x@firefox", "x"] and resp.status_code == 200
        seen.clear()
        walled.clear()
        asyncio.run(http.request("x", "GET", "https://e.org/", lang="en", check=False, document=False,
                                 prefer="firefox"))
        assert seen == ["x@firefox"]
    finally:
        net.ROTATE_ON_WALL.reset(token)


def test_request_reports_every_profile_when_all_blocked():
    http = net.Http(config(IMPERSONATE="chrome", IMPERSONATE_FALLBACKS=["safari"]), None, ".")

    async def once(name, method, url, **kw):
        raise net.Blocked(f"wall for {name}")

    http._request_once = once
    with pytest.raises(net.Blocked) as e:
        asyncio.run(http.request("x", "GET", "https://e.org/", lang="en"))
    assert "chrome" in str(e.value) and "safari" in str(e.value)


ONION = "a" * 56 + ".onion"


# -- numeric hosts and cookie domains ----------------------------------------------------

def test_a_numeric_host_is_vetted_before_any_lookup(monkeypatch):
    asked = []

    async def public(self, host, port, **kw):
        asked.append(host)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (PUBLIC_IP, port))]

    monkeypatch.setattr(asyncio.BaseEventLoop, "getaddrinfo", public)
    for host in ("2130706433", "0x7f000001"):
        with pytest.raises(net.UnsafeUrl, match="127.0.0.1 is a loopback address"):
            asyncio.run(net.vet_url(f"http://{host}/"))
    assert asked == []
    assert asyncio.run(net.vet_url("http://e.org/")) == ("e.org", 80, [PUBLIC_IP])


def test_has_cookie_matches_a_domain_at_a_dot(tmp_path):
    http = net.Http(config(), None, tmp_path)
    asyncio.run(http.import_cookies("s", [{"name": "sid", "value": "1", "domain": "notamazon.fr"}]))
    assert not asyncio.run(http.has_cookie("s", "sid", "amazon.fr"))
    asyncio.run(http.import_cookies("s", [{"name": "sid", "value": "1", "domain": ".www.amazon.fr"}]))
    assert asyncio.run(http.has_cookie("s", "sid", "amazon.fr"))


# -- secrets in logs, archives and frontends ---------------------------------------------

def test_secret_params_name_share_keys_and_xs_t():
    assert [n for n in ("sk", "igsh", "igshid", "share_id", "token", "api_key", "q", "id", "skip", "t")
            if net.secret_param(n, "example.com")] == ["sk", "igsh", "igshid", "share_id", "token", "api_key"]
    assert net.secret_param("t", "x.com") and net.secret_param("t", "mobile.twitter.com")
    assert not net.secret_param("t", "youtube.com") and not net.secret_param("t", "notx.com")


def test_log_urls_blank_secret_values_and_cut_onions():
    assert net._short("https://e.org/a?api_key=SECRET&q=1&token=T") == "https://e.org/a?api_key=…&q=1&token=…"
    assert net._short("https://x.com/u/status/1?s=20&t=SHARE") == "https://x.com/u/status/1?s=20&t=…"
    assert net._short(f"http://{ONION}/p") == f"http://{'a' * 16}….onion/p"


# -- cookies -----------------------------------------------------------------------------

def test_skewed_cookies_are_restored_only_for_their_own_site():
    server_now = time.time() - 3600
    date = email.utils.formatdate(server_now, usegmt=True)
    expires = email.utils.formatdate(server_now + 1800, usegmt=True)
    resp = SimpleNamespace(url="https://evil.example/page", headers=Headers([
        f"Date: {date}",
        f"Set-Cookie: csrf_token=planted; Domain=reddit.com; Expires={expires}; Path=/",
        f"Set-Cookie: own=1; Domain=evil.example; Expires={expires}; Path=/",
    ]))
    jar = CookieJar()
    assert net.restore_skewed_cookies(jar, resp) == 1
    assert [(c.domain, c.name) for c in jar] == [(".evil.example", "own")]
    # one curl kept is left as it is
    assert net.restore_skewed_cookies(jar, resp) == 0


def test_a_login_session_never_reads_or_writes_its_cookie_file(tmp_path):
    http = net.Http(config(), None, tmp_path)
    stored = {"version": 1, "cookies": [{"name": "old", "value": "file-1", "domain": "e.org", "path": "/",
                                          "expires": time.time() + 3600}]}
    (tmp_path / "login.json").write_text(json.dumps(stored), encoding="utf-8")

    async def scenario():
        await http.import_cookies("login", [{"name": "sid", "value": "Mem0ry-0nly-1234", "domain": "e.org"}],
                                  login=True)
        s, before = await http._sync_cookies("login")
        # a cookie a server set on an answer of the session
        s.cookies.jar.set_cookie(Cookie(
            version=0, name="set", value="by-a-server", port=None, port_specified=False, domain="e.org",
            domain_specified=False, domain_initial_dot=False, path="/", path_specified=True, secure=False,
            expires=None, discard=True, comment=None, comment_url=None, rest={}))
        await http.save_cookies("login", before)
        # merged once, as the login came in, and never read again
        (tmp_path / "login.json").write_text(json.dumps({"version": 1, "cookies": []}), encoding="utf-8")
        await http._sync_cookies("login")
        return sorted(c.name for c in s.cookies.jar)

    assert asyncio.run(scenario()) == ["old", "set", "sid"]
    assert http.logins == {"login": frozenset({"e.org"})}
    assert json.loads((tmp_path / "login.json").read_text(encoding="utf-8")) == {"version": 1, "cookies": []}
    # another session keeps its file as before
    asyncio.run(http.import_cookies("other", [{"name": "a", "value": "1", "domain": "e.org"}]))
    assert [c["name"] for c in json.loads((tmp_path / "other.json").read_text(encoding="utf-8"))["cookies"]] == ["a"]


LOGIN = [{"name": "sid", "value": "L0gin-S3cret-Value-123", "domain": "e.org", "path": "/", "expires": -1}]


def _file_cookie(name, value):
    return {"name": name, "value": value, "domain": "e.org", "path": "/", "expires": time.time() + 3600, "secure": False}


def _slowed(http, seconds=0.3):
    """a cookie file read that takes a moment (a big file, a busy disk, another process holding its lock)."""
    real = http._read_cookies

    def slow(name):
        time.sleep(seconds)
        return real(name)
    http._read_cookies = slow


def test_an_answer_saved_while_the_login_comes_in_writes_none_of_it(tmp_path):
    # review 2026-11-29: the save passed the login check before the import set
    # it, waited for the lock, and wrote the login's cookie to the file
    http = net.Http(config(), None, tmp_path)
    (tmp_path / "login.json").write_text(json.dumps({"version": 1, "cookies": [_file_cookie("pref", "dark")]}),
                                         encoding="utf-8")

    async def scenario():
        _, before = await http._sync_cookies("login")  # a request that went out before the import
        _slowed(http)
        importing = asyncio.create_task(http.import_cookies("login", LOGIN, login=True))
        await asyncio.sleep(0.05)  # the import holds the lock, reading the file
        await asyncio.gather(importing, http.save_cookies("login", before))

    asyncio.run(scenario())
    assert "L0gin-S3cret" not in (tmp_path / "login.json").read_text(encoding="utf-8")


def test_a_request_that_starts_while_the_login_comes_in_keeps_the_login(tmp_path):
    # review 2026-11-29: its merge of the file waited for the lock and put the file's
    # logged-out sid over the login's
    http = net.Http(config(), None, tmp_path)
    (tmp_path / "login.json").write_text(json.dumps({"version": 1, "cookies": [_file_cookie("sid", "LoggedOut-0000")]}),
                                         encoding="utf-8")

    async def scenario():
        _slowed(http)
        importing = asyncio.create_task(http.import_cookies("login", LOGIN, login=True))
        await asyncio.sleep(0.05)
        (_, before), _ = await asyncio.gather(http._sync_cookies("login"), importing)
        return before

    assert asyncio.run(scenario()) is None
    assert [(c.name, c.value) for c in http.session("login").cookies.jar] == [("sid", "L0gin-S3cret-Value-123")]


def test_an_answer_of_a_login_request_ended_by_fresh_session_is_not_saved(tmp_path):
    # review 2026-11-29: fresh_session lifted the login while the request was out, the
    # cookie its answer renewed landed in the emptied jar, and the next answer wrote it
    http = net.Http(config(), None, tmp_path)

    def renew(s, value):
        s.cookies.jar.set_cookie(Cookie(
            version=0, name="sid", value=value, port=None, port_specified=False, domain="e.org",
            domain_specified=False, domain_initial_dot=False, path="/", path_specified=True, secure=False,
            expires=None, discard=True, comment=None, comment_url=None, rest={}))

    async def scenario():
        await http.import_cookies("login", LOGIN, login=True)
        s, before = await http._sync_cookies("login")
        http.drop_session("login")  # request._drop_jars, meanwhile
        renew(s, "Renewed-L0gin-111111")
        await http.save_cookies("login", before)
        s2, before2 = await http._sync_cookies("login")
        renew(s2, "Plain-0f-the-new-session")
        await http.save_cookies("login", before2)
        return before, s, s2

    before, old, new = asyncio.run(scenario())
    assert before is None and old is not new and http.logins == {}
    # the renewal stayed in the dropped jar; the new session's own cookie is a plain one's, in its file
    assert [(c.name, c.value) for c in old.cookies.jar] == [("sid", "Renewed-L0gin-111111")]
    stored = json.loads((tmp_path / "login.json").read_text(encoding="utf-8"))
    assert [c["value"] for c in stored["cookies"]] == ["Plain-0f-the-new-session"]


class _Vetted(Exception):
    """vet_url was asked: the hop got as far as being sent."""


def test_a_login_session_sends_to_its_sites_alone_also_once_it_is_dropped(tmp_path, monkeypatch):
    # review 2026-11-29: a session that holds a login sends nowhere else, whatever route leads
    # there; its requests still out when fresh_session replaces it keep to the login's sites too
    http = net.Http(config(), None, tmp_path)
    vetted = []

    async def vet(url):
        vetted.append(url)
        raise _Vetted

    monkeypatch.setattr(net, "vet_url", vet)

    async def hop(s, url):
        # as request._exchange sends a call vetted as a login's
        token = net.LOGIN_JAR.set(s.cookies.jar if http.confines(s.cookies.jar) else None)
        try:
            await http._hop(s, "GET", url)
        except net.OffLogin as e:
            return str(e)
        except _Vetted:
            return "sent"
        finally:
            net.LOGIN_JAR.reset(token)

    async def scenario():
        await http.import_cookies("login", LOGIN, login=True)
        s = http.session("login")
        out = [await hop(s, "https://www.e.org/"), await hop(s, "https://elsewhere.example/x?sid=1")]
        http.drop_session("login")
        return [*out, await hop(s, "https://elsewhere.example/"), await hop(http.session("login"), "https://elsewhere.example/")]

    refused = ("elsewhere.example is on none of the sites of the session's login (e.org): a session that holds a "
               "login (storage_state) sends to those alone; not sent")
    assert asyncio.run(scenario()) == ["sent", refused, refused, "sent"]
    assert vetted == ["https://www.e.org/", "https://elsewhere.example/"]


def test_a_login_that_came_in_after_a_request_was_vetted_without_one_stops_it(tmp_path, monkeypatch):
    # review 2026-12-01: a request vetted as a plain one waited for its turn, a login was imported into its
    # session meanwhile, and it went out with the login's cookies, its reply unmasked
    http = net.Http(config(), None, tmp_path)

    async def vet(url):
        raise _Vetted

    monkeypatch.setattr(net, "vet_url", vet)

    async def scenario():
        s = http.session("s")
        out = []
        for _ in range(2):
            try:
                await http._hop(s, "GET", "https://e.org/")  # LOGIN_JAR unset: vetted as a plain call
            except net.OffLogin as e:
                out.append(str(e))
            except _Vetted:
                out.append("sent")
            await http.import_cookies("s", LOGIN, login=True)
        return out

    assert asyncio.run(scenario()) == ["sent", "a login came into the session while this request was out: it is "
                                               "not sent"]


def test_a_login_that_came_in_while_a_plain_request_was_vetted_or_out_does_not_ride_on_it(tmp_path, monkeypatch):
    # review 2026-12-01: the login check ran before vet_url's await, so a login imported while the
    # address was vetted went out on the plain request; and one imported while curl held it rode along
    http = net.Http(config(), None, tmp_path)
    vetting, sending = asyncio.Event(), asyncio.Event()

    async def vet(url):
        if "vet" in url:
            await http.import_cookies("s", LOGIN, login=True)
        return "e.org", 443, [PUBLIC_IP]

    monkeypatch.setattr(net, "vet_url", vet)
    sent = []

    async def request(method, url, **kw):
        sent.append(url)
        vetting.set()
        await sending.wait()
        return SimpleNamespace(primary_ip=PUBLIC_IP, headers={}, status_code=200)

    async def scenario():
        s = http.session("s")
        s.request = request
        monkeypatch.setattr(net, "restore_skewed_cookies", lambda jar, resp: None)
        out = asyncio.create_task(http._hop(s, "GET", "https://e.org/out"))
        await vetting.wait()
        try:
            await http.import_cookies("s", LOGIN, login=True)
        except net.JarBusy as e:
            busy = str(e)
        sending.set()
        await out
        try:
            await http._hop(s, "GET", "https://e.org/vet")
        except net.OffLogin as e:
            return busy, str(e)

    busy, refused = asyncio.run(scenario())
    assert busy == ("session 's' has 1 request(s) out: a login goes into a session with none out; retry once they "
                    "are answered")
    assert refused == "a login came into the session while this request was out: it is not sent"
    assert sent == ["https://e.org/out"] and http.logins == {"s": frozenset({"e.org"})}


def test_fresh_session_empties_a_plain_session_in_place_and_closes_a_logins_after_its_deadline(tmp_path):
    # review 2026-11-30: every jar fresh_session dropped kept its curl session and connections for the
    # process's life
    http = net.Http(config(FETCH_DEADLINE_S=0.05), None, tmp_path)
    closed = []

    async def scenario():
        plain = http.session("plain")
        plain.cookies.set("a", "1", domain="e.org")
        http.drop_session("plain")
        await http.import_cookies("login", LOGIN, login=True)
        login = http.session("login")

        async def close():
            closed.append("login")
        login.close = close
        http.drop_session("login")
        kept = (http.session("plain") is plain, list(plain.cookies.jar), http._retired == [login])
        await asyncio.sleep(5.3)
        return kept

    assert asyncio.run(scenario()) == (True, [], True)
    assert closed == ["login"] and http._retired == []


def test_a_login_request_out_when_fresh_session_ends_the_login_logs_no_query(dns, tmp_path, caplog):
    # review 2026-11-30: the line written once its answer came read the login from the session's name,
    # gone by then, and kept the query
    http = net.Http(config(), None, tmp_path)

    def answer(s, url):
        http.drop_session("login")
        return Answer(200)

    scripted(http, "login", [answer])

    async def scenario():
        await http.import_cookies("login", LOGIN, login=True)
        net.LOGIN_JAR.set(http.session("login").cookies.jar)  # as request._exchange sends a login's call
        await http.request("login", "GET", "https://e.org/cb?page=QU3RY-0F-THE-L0GIN", **QUIET)

    with caplog.at_level(logging.INFO, logger="weltsuche"):
        asyncio.run(scenario())
    assert "https://e.org/cb" in caplog.text and "QU3RY" not in caplog.text


def test_a_login_session_warms_up_nowhere_and_pays_no_toll(dns, tmp_path):
    # review 2026-11-29: a login's warm-up and a toll's payment followed a front page's redirects and
    # a toll's form to any site, the login's cookies with them
    http = net.Http(config(), None, tmp_path)
    toll = b"<html><body><script>document.cookie='t=1';location.reload()</script></body></html>"
    sent = scripted(http, "login", [Answer(200, body=toll)])
    loaded, paid = [], []

    async def navigate(*a, **k):
        loaded.append(a)
        raise AssertionError("a login session warmed up")

    async def pass_tolls(name, *a, **k):
        paid.append(name)
        raise AssertionError("a login session paid a toll")

    http.navigate, http._pass_tolls = navigate, pass_tolls

    async def scenario():
        await http.import_cookies("login", LOGIN, login=True)
        warm = await http.warm_up("login", "https://e.org/page", "en")
        net.LOGIN_JAR.set(http.session("login").cookies.jar)  # as request._exchange sends a login's call
        resp = await http.request("login", "GET", "https://e.org/page", lang="en", check=False, spaced=False,
                                  warm=False)
        return warm, resp

    warm, resp = asyncio.run(scenario())
    assert warm is False and resp.status_code == 200 and (loaded, paid, len(sent)) == ([], [], 1)


def test_a_session_cookie_is_kept_in_the_file_for_hours_not_for_ever(tmp_path):
    http = net.Http(config(), None, tmp_path)
    http._write_cookies("fetch", {(".e.org", "/", "s"): ("v", None, False)}, set())
    (cookie,) = json.loads((tmp_path / "fetch.json").read_text(encoding="utf-8"))["cookies"]
    assert net.SESSION_COOKIE_KEEP_S - 60 < cookie["expires"] - time.time() <= net.SESSION_COOKIE_KEEP_S


# -- a toll's own requests go to vetted addresses only -----------------------------------

def test_every_request_pins_and_vets_its_hop(tmp_path, monkeypatch):
    # a toll's request goes through net.Http.request, which vets and pins
    # every hop: a rebinding name sent akamai's post to 127.0.0.1 (review 2026-11-24)
    http = net.Http(config(), None, tmp_path)
    seen, ip = [], [PUBLIC_IP]

    async def vet(url):
        host = url.split("/")[2]
        if host == "nowhere.example":
            raise net.DNSError(f"could not resolve host {host}: no such name")
        return host, 443, [PUBLIC_IP]

    async def send(method, url, **kw):
        seen.append(list(http.session("amazon").curl_options[CurlOpt.RESOLVE]))
        return Answer(200, url=url, ip=ip[0])

    monkeypatch.setattr(net, "vet_url", vet)
    monkeypatch.setattr(net, "restore_skewed_cookies", lambda jar, resp: 0)
    http.session("amazon").request = send
    quiet = dict(lang="fr", check=False, spaced=False, warm=False, pay_tolls=False)
    run(http.request("amazon", "POST", "https://www.amazon.fr/_sec/verify", **quiet))
    assert seen == [[f"www.amazon.fr:443:{PUBLIC_IP}"]]
    # rebinding: curl connected somewhere the name did not resolve to when vetted
    ip[0] = "127.0.0.1"
    with pytest.raises(net.UnsafeUrl, match="loopback"):
        run(http.request("amazon", "POST", "https://rebind.example/admin", **quiet))
    # a name that does not resolve here is not asked at all
    with pytest.raises(net.DNSError, match="resolve"):
        run(http.request("amazon", "GET", "https://nowhere.example/", **quiet))
    assert len(seen) == 2


# -- profile rotation on an engine's wall ------------------------------------------------

def _walled_http():
    http = net.Http(config(IMPERSONATE="chrome", IMPERSONATE_FALLBACKS=["safari", "firefox"]), None, ".")
    seen = []

    async def once(name, method, url, **kw):
        seen.append(name)
        if name != "x@firefox":
            return PageResp(403, "<html>Access denied</html>", url)
        return PageResp(200, "<html>" + "results " * 4000 + "</html>", url)

    http._request_once = once
    return http, seen


def test_an_engine_request_rotates_profiles_on_a_wall():
    http, seen = _walled_http()

    async def engine_request():
        token = net.ROTATE_ON_WALL.set(True)
        try:
            return await http.request("x", "GET", "https://e.org/s", lang="en", check=False, warm=False)
        finally:
            net.ROTATE_ON_WALL.reset(token)

    resp = asyncio.run(engine_request())
    assert resp.status_code == 200 and seen == ["x", "x@safari", "x@firefox"]
    assert resp.weltsuche_notes == ["after a wall under chrome, safari"]


def test_a_check_false_request_outside_an_engine_does_not_rotate():
    http, seen = _walled_http()
    resp = asyncio.run(http.request("x", "GET", "https://e.org/s", lang="en", check=False, warm=False))
    assert resp.status_code == 403 and seen == ["x"]


# -- pins of waiting requests ------------------------------------------------------------

def test_the_pin_of_a_request_still_waiting_is_never_evicted(monkeypatch):
    monkeypatch.setattr(net, "MAX_PINS", 3)
    http = SimpleNamespace(_pins={}, _pins_held=collections.Counter())
    http._pins_held[("held.example", 443)] = 1
    net.Http._pin(http, "held.example", 443, ["192.0.2.1"])
    for i in range(10):
        pins = net.Http._pin(http, f"h{i}.example", 443, ["192.0.2.2"])
    assert pins == ["held.example:443:192.0.2.1", "h8.example:443:192.0.2.2", "h9.example:443:192.0.2.2"]


def test_an_archive_name_the_resolver_misses_is_looked_up_over_doh(monkeypatch):
    async def getaddrinfo(host, port, type=0):
        raise socket.gaierror(11001, "getaddrinfo failed")

    async def doh(host):
        found = {"archive.ph": ["8.8.8.8"], "archive.li": ["192.0.2.1"], "so.csdn.net": ["8.8.4.4"]}.get(host, [])
        return found, "dns.google" if found else ""

    async def go(url):
        loop = asyncio.get_running_loop()
        monkeypatch.setattr(loop, "getaddrinfo", getaddrinfo)
        return await net.vet_url(url)

    monkeypatch.setattr(net, "_doh_addresses", doh)
    monkeypatch.setattr(net, "DOH_NAMES", {"archive.ph", "archive.li", "csdn.net"})
    assert asyncio.run(go("https://archive.ph/newest/https://e.org/")) == ("archive.ph", 443, ["8.8.8.8"])
    # a listed domain covers its subdomains (the system's resolver timed out on so.csdn.net, 2026-11-30)
    assert asyncio.run(go("https://so.csdn.net/api/v3/search")) == ("so.csdn.net", 443, ["8.8.4.4"])
    assert net._asks_doh("so.csdn.net") and not net._asks_doh("notcsdn.net")
    # its answer is vetted like the system resolver's
    with pytest.raises(net.UnsafeUrl):
        asyncio.run(go("https://archive.li/x"))
    # a name not in DOH_NAMES is asked over doh once the system resolver failed it (the system's resolver
    # failed www.ozon.ru, which exists, 2026-11-30), and fails only when doh does not know it either
    monkeypatch.setattr(net, "_doh_addresses", lambda host: doh_also(host))

    async def doh_also(host):
        found = {"www.ozon.ru": ["8.8.8.8"]}.get(host, [])
        return found, "cloudflare-dns.com" if found else ""

    assert asyncio.run(go("https://www.ozon.ru/product/x")) == ("www.ozon.ru", 443, ["8.8.8.8"])
    with pytest.raises(DNSError, match="did not know it either"):
        asyncio.run(go("https://example.com/"))



def test_doh_asks_the_next_resolver_when_one_does_not_answer(monkeypatch):
    # quad9's json port timed out from here; dns.google, cloudflare and adguard answered (2026-11-30).
    # a servfail is the resolver's, not the name's: the next one is asked (review 2026-12-01)
    asked = []

    class Session:
        def __init__(self, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def get(self, url, params=None, **kw):
            asked.append((url, params["type"]))
            if "dns.google" in url:
                raise RequestException("timed out")
            if "cloudflare" in url:
                return SimpleNamespace(json=lambda: {"Status": 2})
            answer = {"Status": 0, "Answer": [{"type": 1, "data": "192.0.2.7", "TTL": 60}]} if params["type"] == "A"                 else {"Status": 0}
            return SimpleNamespace(json=lambda: answer)

    monkeypatch.setattr(net, "AsyncSession", Session)
    monkeypatch.setattr(net, "_doh_cache", {})
    assert asyncio.run(net._doh_addresses("www.ozon.ru")) == (["192.0.2.7"], "dns.adguard-dns.com")
    assert [url for url, _ in asked] == ["https://dns.google/resolve"] * 2 + ["https://cloudflare-dns.com/dns-query"] * 2         + ["https://dns.adguard-dns.com/resolve"] * 2
    # kept for its ttl: asked again, no query goes out
    asked.clear()
    assert asyncio.run(net._doh_addresses("www.ozon.ru")) == (["192.0.2.7"], "dns.adguard-dns.com") and asked == []
    # a local network's names never go to a public resolver
    assert asyncio.run(net._doh_addresses("nas.local")) == ([], "") and asyncio.run(net._doh_addresses("router")) == ([], "")
    assert asked == []


def test_a_listed_name_asks_doh_before_the_system_resolver(monkeypatch):
    # the system's resolver took 11 s to fail www.baidu.com before dns.google
    # was asked (2026-11-30): a listed name now skips that wait
    asked = []

    async def getaddrinfo(host, port, type=0):
        asked.append(("system", host))
        return [(None, None, None, "", ("192.0.2.9", port))]

    async def doh(host):
        asked.append(("doh", host))
        found = {"www.baidu.com": ["8.8.4.4"]}.get(host, [])
        return found, "dns.google" if found else ""

    async def go(url):
        loop = asyncio.get_running_loop()
        monkeypatch.setattr(loop, "getaddrinfo", getaddrinfo)
        return await net.vet_url(url)

    monkeypatch.setattr(net, "_doh_addresses", doh)
    monkeypatch.setattr(net, "DOH_NAMES", {"baidu.com"})
    monkeypatch.setattr(net, "vet_ip", lambda url, address: None)
    assert asyncio.run(go("https://www.baidu.com/s")) == ("www.baidu.com", 443, ["8.8.4.4"])
    assert asked == [("doh", "www.baidu.com")]
    # doh without an answer leaves it to the system resolver
    asked.clear()
    assert asyncio.run(go("https://m.baidu.com/")) == ("m.baidu.com", 443, ["192.0.2.9"])
    assert asked == [("doh", "m.baidu.com"), ("system", "m.baidu.com")]


# -- a kept connection closed under a request, an idempotent POST, a slot given back ------

def _dropped(code=CurlECode.RECV_ERROR):
    return CurlConnectionError("Failed to perform, curl: (56) Connection closed abruptly.", code)


def test_a_get_on_a_connection_closed_under_it_goes_once_more_on_a_new_one(dns, tmp_path):
    # yahoo closed its end after a minute of silence, and the next search
    # failed and rested yahoo, 131 times by 2026-11-30
    http = net.Http(config(), Opened(), tmp_path)
    s = http.session("yahoo")
    fresh = []

    def again(session, url):
        fresh.append(session.curl_options.get(CurlOpt.FRESH_CONNECT))
        return Answer(200, url=url, body=b"<html>results</html>")

    sent = scripted(http, "yahoo", [_dropped(), again])
    resp = run(http.request("yahoo", "GET", "https://search.yahoo.com/search", **QUIET))
    assert resp.status_code == 200 and len(sent) == 2 and fresh == [1]
    assert CurlOpt.FRESH_CONNECT not in s.curl_options
    assert s.curl_options[CurlOpt.MAXAGE_CONN] == net.IDLE_REUSE_S


def test_a_post_or_a_second_drop_is_not_sent_again(dns, tmp_path):
    http = net.Http(config(), Opened(), tmp_path)
    sent = scripted(http, "x", [_dropped()])
    with pytest.raises(CurlConnectionError):
        run(http.request("x", "POST", "https://e.org/s", data={"q": "1"}, **QUIET))
    assert len(sent) == 1
    sent = scripted(http, "y", [_dropped(CurlECode.GOT_NOTHING), _dropped()])
    with pytest.raises(CurlConnectionError):
        run(http.request("y", "GET", "https://e.org/s", **QUIET))
    assert len(sent) == 2


def test_only_a_dropped_connection_counts_as_one():
    assert net.dropped_connection(_dropped())
    assert net.dropped_connection(CurlConnectionError("Connection closed abruptly.", 0))
    assert not net.dropped_connection(CurlConnectionError("Failed to connect", CurlECode.COULDNT_CONNECT))
    assert not net.dropped_connection(DNSError("Could not resolve host", CurlECode.COULDNT_RESOLVE_HOST))
    assert not net.dropped_connection(Timeout("timed out", CurlECode.OPERATION_TIMEDOUT))


def test_an_idempotent_post_rotates_profiles_on_a_wall_and_another_post_does_not():
    # startpage's search is a POST: one profile's captcha rested it an hour (2026-11-30)
    async def engine_request(http, **kw):
        token = net.ROTATE_ON_WALL.set(True)
        try:
            return await http.request("x", "POST", "https://e.org/s", lang="en", check=False, warm=False, **kw)
        finally:
            net.ROTATE_ON_WALL.reset(token)

    http, seen = _walled_http()
    assert run(engine_request(http, idempotent=True)).status_code == 200 and seen == ["x", "x@safari", "x@firefox"]
    http, seen = _walled_http()
    assert run(engine_request(http)).status_code == 403 and seen == ["x"]


def test_startpages_captcha_redirect_is_a_wall():
    assert net.challenge_marker(200, "https://www.startpage.com/sp/captcha?bc=x", "<html>a</html>") == \
        "challenge redirect"
    assert net.challenge_marker(200, "https://example.org/docs/captcha", "<html>a</html>") is None


def test_a_slot_given_up_is_given_back_and_the_runs_progress_is_marked(tmp_path):
    breakers = state.Breakers(tmp_path / "state.db")
    http = net.Http(config(ENGINE_GAP_S=2.0), breakers, tmp_path)

    async def slots():
        progress = net.Progress()
        token = net.PROGRESS.set(progress)
        try:
            async with http._slot("b"):
                first = progress.phase
            waiting = asyncio.ensure_future(_hold(http, "b"))
            await asyncio.sleep(0.2)
            queued = progress.phase
            waiting.cancel()
            with pytest.raises(asyncio.CancelledError):
                await waiting
            return first, queued, await breakers.reserve("b", 2.0)
        finally:
            net.PROGRESS.reset(token)

    first, queued, wait = run(slots())
    run(breakers.close())
    # the second slot, 2 s after the first, went back: the next claim takes it
    assert first == "sent" and 1.5 < wait < 2.0
    assert queued == "sent"  # a run's progress never goes back from sent


async def _hold(http, bucket):
    async with http._slot(bucket):
        pass


def test_progress_is_queued_until_its_first_request_goes_out():
    calls = []
    p = net.Progress()
    p.on_sent = lambda: calls.append("sent")
    p.queued()
    assert p.phase == "queued"
    p.sent()
    p.sent()
    p.queued()
    assert p.phase == "sent" and calls == ["sent"]


def test_doh_takes_no_proxy_and_leaves_out_an_answer_that_is_no_address(monkeypatch):
    # its session trusted http_proxy and the like, and a data field that was no address ended the resolve
    # with a ValueError out of vet_ip (security review 2026-12-01)
    made = []

    class Session:
        def __init__(self, **kw):
            made.append(kw)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def get(self, url, params=None, **kw):
            records = {"A": [{"type": 1, "data": "<script>", "TTL": 60}, {"type": 1, "data": "2001:db8::1", "TTL": 60},
                             {"type": 1, "data": "192.0.2.8", "TTL": 60}],
                       "AAAA": [{"type": 28, "data": None, "TTL": 60}, {"type": 28, "data": "2001:db8::2", "TTL": 60}]}
            return SimpleNamespace(json=lambda: {"Status": 0, "Answer": records[params["type"]]})

    monkeypatch.setattr(net, "AsyncSession", Session)
    monkeypatch.setattr(net, "_doh_cache", {})
    found, _ = asyncio.run(net._doh_addresses("www.example.org"))
    assert found == ["192.0.2.8", "2001:db8::2"] and made[0]["trust_env"] is False


def test_a_referer_with_non_ascii_characters_goes_out_as_a_browser_sends_it():
    # curl_cffi encodes header values as latin-1: a cyrillic referer raised UnicodeEncodeError (eval 2026-12-06)
    h = net.Http.headers(None, "ru", "https://user:pw@www.reddit.com/r/x/comments/1/как_и%20где/?q=ж#frag")
    Headers(h)
    assert h["Referer"] == "https://www.reddit.com/r/x/comments/1/%D0%BA%D0%B0%D0%BA_%D0%B8%20%D0%B3%D0%B4%D0%B5/?q=%D0%B6"
    assert net.ascii_url("https://bücher.example:8443/ä") == "https://xn--bcher-kva.example:8443/%C3%A4"
    assert net.ascii_url("https://example.com/a?b=c#d") == "https://example.com/a?b=c#d"


def _jar(directory, name, cookies, age_days=0, version=1):
    path = directory / name
    path.write_text(json.dumps({"version": version, "cookies": cookies}), encoding="utf-8")
    Path(f"{path}.lock").touch()
    when = time.time() - age_days * 86400
    os.utime(path, (when, when))
    return path


def test_the_cookie_sweep_removes_dead_jars_and_keeps_logins_and_the_browser_identity(tmp_path):
    d = tmp_path / "cookies"
    d.mkdir()
    now = time.time()
    past, future = int(now - 3600), int(now + 86400)
    _jar(d, "google.json", [{"name": "a", "value": "1", "domain": ".google.com", "expires": past}])
    _jar(d, "fetch@safari.json", [{"name": "b", "value": "1", "domain": "example.com", "expires": future}], 40)
    _jar(d, "bing.json", [{"name": "c", "value": "1", "domain": "bing.com", "expires": future}], 29)
    _jar(d, "request-shop.json", [{"name": "sid", "value": "1", "domain": "shop.example", "expires": future}], 400)
    _jar(d, "request-old@firefox.json", [{"name": "sid", "value": "1", "domain": "x.example", "expires": past}])
    _jar(d, "browser-a.example.json", [{"name": "s", "value": "1", "domain": "a.example", "expires": -1}], 31)
    _jar(d, "browser-b.example.json", [{"name": "s", "value": "1", "domain": "b.example", "expires": -1}], 2)
    _jar(d, "empty.json", [])
    _jar(d, "junk.json", ["x", 3])
    _jar(d, "browser-identity.json", [], 400)
    _jar(d, "other.json", [], 400, version=2)
    (d / "broken.json").write_text("{not json", encoding="utf-8")
    (d / "notes.txt").write_text("x", encoding="utf-8")
    (d / "gone.json.lock").touch()
    (d / "gone.lock").touch()
    for name, age in ((".tmp-killed.json", 7200), (".tmp-writing.json", 10)):
        (d / name).write_text("{", encoding="utf-8")
        os.utime(d / name, (now - age, now - age))
    out = net.sweep_cookies(d)
    kept = sorted(p.name for p in d.iterdir())
    common = ["bing.json", "bing.json.lock", "broken.json", "browser-b.example.json", "browser-b.example.json.lock",
              "browser-identity.json", "browser-identity.json.lock", "gone.lock", "notes.txt", "other.json",
              "other.json.lock", "request-shop.json", "request-shop.json.lock", ".tmp-writing.json"]
    if os.name == "nt":
        assert (out["expired"], out["idle"], out["temp"], out["locks"]) == (4, 2, 1, 7)
        assert kept == sorted(common)
    else:
        # posix keeps lock files: a waiter on an unlinked one would share "the same" lock with a newcomer
        assert (out["expired"], out["idle"], out["temp"], out["locks"]) == (4, 2, 1, 0)
        assert kept == sorted([*common, "empty.json.lock", "fetch@safari.json.lock", "gone.json.lock",
                               "google.json.lock", "junk.json.lock", "request-old@firefox.json.lock", "browser-a.example.json.lock"])
    assert out["bytes"] > 0


def test_the_cookie_sweep_leaves_a_jar_whose_lock_another_writer_holds(tmp_path):
    d = tmp_path / "cookies"
    d.mkdir()
    jar = _jar(d, "google.json", [{"name": "a", "value": "1", "domain": ".google.com", "expires": 1}])
    with state.file_lock(jar):
        out = net.sweep_cookies(d)
    assert jar.exists() and Path(f"{jar}.lock").exists() and out["expired"] == 0
    assert net.sweep_cookies(d)["expired"] == 1 and not jar.exists()


def test_the_cookie_sweep_reads_the_browsers_float_expiries(tmp_path):
    # playwright stores expiries as floats: read as session cookies, expired browser jars stayed a month (2026-12-12)
    d = tmp_path / "cookies"
    d.mkdir()
    now = float(int(time.time()))
    _jar(d, "browser-old.example.json", [{"name": "s", "value": "1", "domain": "old.example", "expires": now - 3600.5}])
    _jar(d, "browser-new.example.json", [{"name": "s", "value": "1", "domain": "new.example", "expires": now + 3600.5}])
    _jar(d, "request-old.json", [{"name": "sid", "value": "1", "domain": "x.example", "expires": now - 0.5}])
    out = net.sweep_cookies(d, now=now)
    assert (out["expired"], out["idle"]) == (2, 0)
    assert sorted(p.name for p in d.iterdir() if p.suffix == ".json") == ["browser-new.example.json"]


def test_the_cookie_sweep_keeps_a_jar_another_server_renewed_before_it_took_the_lock(tmp_path, monkeypatch):
    # judged again under the lock: the verdict of the listing would delete a login renewed meanwhile (2026-12-12)
    d = tmp_path / "cookies"
    d.mkdir()
    jar = _jar(d, "request-shop.json", [{"name": "sid", "value": "1", "domain": "shop.example", "expires": 1}])
    renewed = {"version": 1, "cookies": [{"name": "sid", "value": "2", "domain": "shop.example", "expires": 4_000_000_000}]}
    take = net.tempdirs.Lock.take

    def renew_then_take(self):
        jar.write_text(json.dumps(renewed), encoding="utf-8")
        return take(self)

    monkeypatch.setattr(net.tempdirs.Lock, "take", renew_then_take)
    out = net.sweep_cookies(d)
    assert out["expired"] == 0 and json.loads(jar.read_text(encoding="utf-8")) == renewed


def test_a_cookie_sweep_that_cannot_remove_a_jar_logs_it_and_goes_on(tmp_path, monkeypatch, caplog):
    d = tmp_path / "cookies"
    d.mkdir()
    stuck = _jar(d, "a.json", [], 0)
    _jar(d, "b.json", [], 0)
    real = Path.unlink

    def unlink(self, missing_ok=False):
        if self == stuck:
            raise PermissionError(13, "in use")
        return real(self, missing_ok)

    monkeypatch.setattr(Path, "unlink", unlink)
    with caplog.at_level(logging.INFO, logger="weltsuche.net"):
        out = net.sweep_cookies(d)
    assert out["expired"] == 1 and stuck.exists() and not (d / "b.json").exists()
    assert "could not remove a.json" in caplog.text


def test_the_started_cookie_sweep_logs_what_it_freed_and_never_raises(tmp_path, monkeypatch, caplog):
    d = tmp_path / "cookies"
    d.mkdir()
    (d / "empty.json").write_text('{"version": 1, "cookies": []}', encoding="utf-8")
    with caplog.at_level(logging.INFO, logger="weltsuche.net"):
        net._sweep_cookies_logged(d)
        monkeypatch.setattr(net, "sweep_cookies", lambda directory: 1 / 0)
        net._sweep_cookies_logged(d)
    assert "removed 1 jars whose cookies had expired, 0 unused for 30 days, 0 temp files" in caplog.text
    assert "0.00 mb" in caplog.text and "the sweep of" in caplog.text and not (d / "empty.json").exists()


def test_the_cookie_sweep_never_follows_a_link_out_of_the_folder(tmp_path):
    d, outside = tmp_path / "cookies", tmp_path / "elsewhere"
    d.mkdir()
    outside.mkdir()
    target = _jar(outside, "expired.json", [], 400)
    try:
        (d / "google.json").symlink_to(target)
    except OSError as e:
        pytest.skip(f"no symlinks here ({e})")
    out = net.sweep_cookies(d)
    assert (out["expired"], out["idle"]) == (0, 0) and target.exists() and (d / "google.json").is_symlink()


def test_on_posix_the_cookie_sweep_keeps_every_lock_file(tmp_path, monkeypatch):
    # a waiter on an unlinked lock file and a newcomer on the new one would both hold "the same" lock
    class Posix:
        name = "posix"

        def __getattr__(self, attr):
            return getattr(os, attr)

    monkeypatch.setattr(net, "os", Posix())
    d = tmp_path / "cookies"
    d.mkdir()
    _jar(d, "google.json", [])
    (d / "gone.json.lock").touch()
    out = net.sweep_cookies(d)
    assert (out["expired"], out["locks"]) == (1, 0)
    assert sorted(p.name for p in d.iterdir()) == ["gone.json.lock", "google.json.lock"]
