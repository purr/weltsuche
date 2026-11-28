"""offline tests of net.py: sessions and profiles, walls and failures, dns and
address vetting, redirects, cookies, bounded bodies, the network state.
run: uv run --frozen pytest -q tests/test_net.py"""

import asyncio
import collections
import email.utils
import json
import socket
import threading
import time
from http.cookiejar import CookieJar
from types import SimpleNamespace
from urllib.parse import quote, urlsplit

import pytest
from curl_cffi import CurlOpt
from curl_cffi.requests import Headers
from curl_cffi.requests.exceptions import DNSError, RequestException, Timeout

from tests.helpers import PUBLIC_IP, PageResp, config, run
from weltsuche import net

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
    `chunks`, each after its delay, then raises `breaks` when given."""

    def __init__(self, status=200, url="", headers=None, body=b"", ip=PUBLIC_IP, chunks=(), delay=0.0, breaks=None):
        self.status_code, self.url, self.primary_ip = status, url, ip
        self.headers = {"content-type": "text/html", **(headers or {})}
        self.content, self.text = body, body.decode()
        self.chunks, self.delay, self.breaks = list(chunks), delay, breaks
        self.quit_now = threading.Event()

    async def aiter_content(self):
        for chunk in self.chunks:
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


def test_accept_language_takes_letters_and_hyphens_only():
    assert net.accept_language("e\nn") == "en-US,en;q=0.9"
    assert net.accept_language("zh-TW\r\nX-Evil: 1").startswith("zh-twx-evil")
    assert net.accept_language(None) == "en-US,en;q=0.9"


def test_describe_drops_curls_noise():
    e = RequestException("Failed to perform, curl: (28) Operation timed out after 25000 ms. "
                         "See https://curl.se/libcurl/c/libcurl-errors.html first for more details.")
    assert net.describe(e) == "RequestException: Operation timed out after 25000 ms."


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
        assert any(spill.iterdir())  # past SPOOL_MEMORY_BYTES it sits on disk, not in memory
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
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]

    monkeypatch.setattr(asyncio.BaseEventLoop, "getaddrinfo", public)
    for host in ("2130706433", "0x7f000001"):
        with pytest.raises(net.UnsafeUrl, match="127.0.0.1 is a loopback address"):
            asyncio.run(net.vet_url(f"http://{host}/"))
    assert asked == []
    assert asyncio.run(net.vet_url("http://e.org/")) == ("e.org", 80, ["93.184.216.34"])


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
        return SimpleNamespace(primary_ip=ip[0], status_code=200, headers={}, url=url, content=b"", text="",
                               cookies=None)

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
