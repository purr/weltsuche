"""regressions from the security review of 2026-11-25: the browser's redirect
hops and hints, regexes that backtrack on hostile pages, the onion screen,
tolls that post to another site, headers and logs that carried secrets, and
share keys sent to frontends. no network: the one browser test serves its
pages from the route and counts connections to a server on 127.0.0.1."""

import asyncio
import hashlib
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest
from curl_cffi.requests import Headers

from weltsuche import anubis, browser, fetch, net, onion, settings, state, tolls
from weltsuche import request as rq
from weltsuche.models import Hit, Page

ONION = "a" * 56 + ".onion"


def config(**over):
    return SimpleNamespace(**{**settings._keys(settings.EXAMPLE), **over})


def run(coro):
    return asyncio.run(coro)


def _quick(fn, *args):
    started = time.monotonic()
    out = fn(*args)
    assert time.monotonic() - started < 1, f"{fn.__name__} took {time.monotonic() - started:.1f}s"
    return out


# -- 1, 11: the browser sends no hop or hint off the public web ---------------------------

class _Counted(ThreadingHTTPServer):
    def __init__(self):
        self.connections, self.paths = 0, []
        server = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                server.paths.append(self.path)
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.end_headers()
                self.wfile.write(b"<p>lan</p>")

            def log_message(self, *a):
                pass

        super().__init__(("127.0.0.1", 0), Handler)

    def verify_request(self, request, client_address):
        self.connections += 1
        return True


@pytest.mark.skipif(not browser._installed(), reason="the camoufox browser is not downloaded")
def test_the_browser_sends_no_redirect_hop_or_preconnect_into_the_lan(tmp_path, monkeypatch):
    # camoufox's gpu probe starts a firefox of its own first (about 25 s); none here
    monkeypatch.setattr(pytest.importorskip("camoufox.utils"), "host_gpu", lambda *a, **kw: None)
    lan = _Counted()
    threading.Thread(target=lan.serve_forever, daemon=True).start()
    target = f"http://127.0.0.1:{lan.server_address[1]}"
    pages = {
        "http://start.example/": dict(status=302, headers={"Location": f"{target}/hop"}),
        "http://page.example/": dict(status=200, content_type="text/html", body=(
            '<link rel="preconnect" href="' + target + '"><link rel="dns-prefetch" href="//router.lan">'
            '<img src="http://img.example/r"><p>public</p>')),
        "http://img.example/r": dict(status=302, headers={"Location": f"{target}/img"}),
    }

    async def scenario():
        rt = SimpleNamespace(http=SimpleNamespace(cookie_dir=str(tmp_path / "cookies")))
        b = await browser._browser(rt, time.monotonic() + 120)
        try:
            context = await b.new_context()
            # the route answers the made-up public hosts; what firefox does
            # past them (the redirect hops, the preconnect) is its own
            await context.route("**/*", lambda route: route.fulfill(**pages[route.request.url])
                                if route.request.url in pages else route.continue_())
            tab = browser._Tab(await context.new_page())
            with pytest.raises(net.UnsafeUrl) as refused:
                await browser._visit(tab, "http://start.example/", time.monotonic() + 30, 0, 0, 15, 10 ** 6)
            await tab.page.goto("http://page.example/", timeout=15000)
            await asyncio.sleep(1.5)
            return str(refused.value), await tab.page.content()
        finally:
            await browser.close()

    try:
        why, html = run(scenario())
    finally:
        lan.shutdown()
    assert why == ("start.example led to an address off the public web, or to a name that does not resolve, past "
                   "its first url (a redirect); not sent")
    assert "<p>public</p>" in html
    assert (lan.connections, lan.paths) == (0, [])


def test_the_pac_ranges_are_the_addresses_vet_ip_refuses():
    import ipaddress

    nets = [ipaddress.ip_network(f"{a}/{m}") for a, m in browser.OFF_WEB_V4]
    for address in ("0.0.0.0", "10.1.2.3", "100.64.0.1", "127.0.0.1", "169.254.169.254", "172.31.255.255",
                    "192.0.0.8", "192.0.2.1", "192.168.1.1", "198.18.0.1", "198.51.100.7", "203.0.113.9",
                    "224.0.0.1", "240.0.0.1", "255.255.255.255"):
        assert any(ipaddress.ip_address(address) in n for n in nets), address
    for address in ("93.184.216.34", "1.1.1.1", "8.8.8.8", "172.32.0.1", "100.128.0.1", "198.20.0.1"):
        assert not any(ipaddress.ip_address(address) in n for n in nets), address


# -- 2, 9: no regex reads a hostile page in quadratic time --------------------------------

def test_anubis_detect_is_linear_and_still_finds_the_challenge():
    for hostile in ("<script " * 7000, "<script src=\"" * 4000, "<SCRIPT id=\"x " * 4000):
        assert _quick(anubis.detect, hostile) is False
    assert anubis.detect('<p>x</p><script id="anubis_challenge" type="application/json">{}</script>')
    assert anubis.detect('<SCRIPT async SRC="/.within.website/x/cmd/anubis/static/js/main.mjs"></script>')
    # escaped in an article, and the path outside a src value, are no challenge
    assert not anubis.detect('&lt;script id="anubis_challenge"&gt;')
    assert not anubis.detect('<script data-x="/.within.website/x/cmd/anubis/">')


def test_backed_author_is_linear_on_hostile_markup():
    for hostile in ("<meta " * 4000, '<script type="application/ld+json">' * 1000, "class=" * 4000,
                    "<meta content=" * 2000):
        assert _quick(fetch._backed_author, "Jane Doe", hostile) == ""
    assert fetch._backed_author("Jane Doe", '<meta name="author" content="Jane Doe">') == "Jane Doe"
    assert fetch._backed_author("Jane Doe", '<script type="application/ld+json">{"author": "Jane Doe"}</script>') \
        == "Jane Doe"
    assert fetch._backed_author("Jane Doe", '<span class="post-byline">by Jane Doe</span>') == "Jane Doe"
    assert fetch._backed_author("Jane Doe", '<div class="authority-control">Jane Doe</div>') == ""


def test_auto_form_onload_is_linear_on_hostile_markup():
    assert _quick(tolls.auto_form, "https://e.org/", "<body " * 5000) is None
    page = ('<html><body onload="document.forms[0].submit()"><form method="post" action="/handoff">'
            '<input type="hidden" name="a" value="1"></form></body></html>')
    assert tolls.auto_form("https://e.org/", page) == ("POST", "https://e.org/handoff", [("a", "1")])


# -- 3: an onion engine's hits are screened whatever their url ----------------------------

def test_an_onion_engines_clear_web_hit_is_screened(tmp_path):
    filler = [hashlib.md5(f"filler{i}".encode()).hexdigest() for i in range(onion.ABUSE_MIN_ENTRIES)]
    state.write_json_atomic(tmp_path / onion.ABUSE_FILE, {"version": onion.ABUSE_VERSION, "fetched": time.time(),
                                                          "hashes": filler})
    site = onion.Onion(config(), tmp_path, SimpleNamespace(headers=lambda *a, **k: {}))
    hits = [Hit(title="jailbait links", url="https://ahmia.example/search/redirect?id=1"),
            Hit(title="a privacy guide", url="https://ahmia.example/search/redirect?id=2")]
    kept, note = run(site.screen(hits, onion_engine=True))
    assert [h.title for h in kept] == ["a privacy guide"]
    assert note == "1 onion results left out: on ahmia's abuse list or matching the filter for child sexual abuse material"


# -- 4: a toll posts to its own site only ----------------------------------------------

def test_amazon_and_akamai_tolls_refuse_to_send_to_another_site():
    button = ('<html><body><form method="post" action="https://evil.example/errors/validateCaptcha">'
              '<input type=hidden name="amzn" value="x"></form></body></html>')
    with pytest.raises(net.Blocked, match="sends its form to https://evil.example, another site; not sent"):
        tolls.amazon_form("https://www.amazon.de/s?k=x", button)
    assert tolls.amazon_form("https://www.amazon.de/s?k=x", button.replace("https://evil.example", ""))[1] == \
        "https://www.amazon.de/errors/validateCaptcha"
    verify = ('<html><body><script>var xhr = new XMLHttpRequest(); xhr.open("POST", "{}/_sec/verify"); '
              'xhr.send(JSON.stringify({{"bm-verify": "TOKEN", "pow": 3}}));</script></body></html>')
    with pytest.raises(net.Blocked, match="posts to https://evil.example, another site; not sent"):
        tolls.akamai_answer("https://www.amazon.fr/s", verify.format("https://evil.example"))
    assert tolls.akamai_answer("https://www.amazon.fr/s", verify.format("https://www.amazon.fr")) == \
        ("https://www.amazon.fr/_sec/verify", '{"bm-verify":"TOKEN","pow":3}', "application/json")


# -- 5, 6, 8, small: http_request's headers, its find child, the Host header -------------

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
    run(rq._search("abc", find))
    assert seen.get("tied") is True and find.why == "find could not start its search (OSError: stop here)"


def test_a_host_header_with_a_local_name_is_refused_even_unresolved(monkeypatch):
    async def unresolved(url):
        raise net.DNSError("could not resolve host")

    monkeypatch.setattr(net, "vet_url", unresolved)
    with pytest.raises(rq._Refused) as e:
        run(rq._vet_host("db.internal:8080"))
    assert str(e.value) == "refused: the Host header names 'db.internal', a name only a local network knows"
    assert run(rq._vet_host("gone.example.com")) is None


# -- 7, small: numeric hosts and cookie domains -----------------------------------------

def test_a_numeric_host_is_vetted_before_any_lookup(monkeypatch):
    asked = []

    async def public(self, host, port, **kw):
        asked.append(host)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]

    monkeypatch.setattr(asyncio.BaseEventLoop, "getaddrinfo", public)
    for host in ("2130706433", "0x7f000001"):
        with pytest.raises(net.UnsafeUrl, match="127.0.0.1 is a loopback address"):
            run(net.vet_url(f"http://{host}/"))
    assert asked == []
    assert run(net.vet_url("http://e.org/")) == ("e.org", 80, ["93.184.216.34"])


def test_has_cookie_matches_a_domain_at_a_dot(tmp_path):
    http = net.Http(config(), None, tmp_path)
    run(http.import_cookies("s", [{"name": "sid", "value": "1", "domain": "notamazon.fr"}]))
    assert not run(http.has_cookie("s", "sid", "amazon.fr"))
    run(http.import_cookies("s", [{"name": "sid", "value": "1", "domain": ".www.amazon.fr"}]))
    assert run(http.has_cookie("s", "sid", "amazon.fr"))


# -- 10, 12: secrets in logs, archives and frontends ----------------------------------

def test_secret_params_name_share_keys_and_xs_t():
    assert [n for n in ("sk", "igsh", "igshid", "share_id", "token", "api_key", "q", "id", "skip", "t")
            if net.secret_param(n, "example.com")] == ["sk", "igsh", "igshid", "share_id", "token", "api_key"]
    assert net.secret_param("t", "x.com") and net.secret_param("t", "mobile.twitter.com")
    assert not net.secret_param("t", "youtube.com") and not net.secret_param("t", "notx.com")


def test_log_urls_blank_secret_values_and_cut_onions():
    assert net._short("https://e.org/a?api_key=SECRET&q=1&token=T") == "https://e.org/a?api_key=…&q=1&token=…"
    assert net._short("https://x.com/u/status/1?s=20&t=SHARE") == "https://x.com/u/status/1?s=20&t=…"
    assert net._short(f"http://{ONION}/p") == f"http://{'a' * 16}….onion/p"


def test_archives_are_asked_without_share_keys():
    assert fetch.asked_as("https://medium.com/@a/p-1?sk=abc&source=x") == "https://medium.com/@a/p-1?source=x"
    assert fetch.asked_as("https://x.com/u/status/1?s=20&t=abc") == "https://x.com/u/status/1?s=20"
    assert fetch.asked_as("https://www.youtube.com/watch?v=x&t=30") == "https://www.youtube.com/watch?v=x&t=30"


def test_no_frontend_is_tried_for_a_url_with_a_share_key(monkeypatch):
    asked = []

    async def instances(rt, key):
        asked.append(key)
        return ["https://frontend.example"], ""

    monkeypatch.setattr(fetch.frontends, "instances", instances)
    rt = SimpleNamespace(config=config())
    url = "https://medium.com/@a/p-1?sk=abc"
    attempts, notes = run(fetch._attempts(rt, fetch.sites.match(url), url, "en", False))
    assert [a.label for a in attempts] == ["medium itself"] and asked == []
    assert notes == ["libMedium: not tried, the url carries a login or a parameter named like a secret, which no "
                     "public frontend is sent"]
    attempts, _ = run(fetch._attempts(rt, fetch.sites.match("https://medium.com/@a/p-1"), "https://medium.com/@a/p-1",
                                      "en", False))
    assert [a.label for a in attempts] == ["medium itself", "libMedium frontend.example"]


def test_fetch_many_focus_ends_with_the_calls_deadline(monkeypatch):
    from weltsuche.models import FetchReply

    async def fake_fetch(rt_, url, *a, **kw):
        return FetchReply(url=url, text="word " * 400, chars_total=2000, offset=0, chars_returned=2000, truncated=False)

    def slow_focus(text, focus, max_chars):
        time.sleep(1)
        return "word", False, ""

    monkeypatch.setattr(fetch, "fetch", fake_fetch)
    monkeypatch.setattr(fetch, "_focus", slow_focus)
    rt = SimpleNamespace(config=config(FETCH_MANY_DEADLINE_S=0.3, FETCH_MAX_CHARS=1000))
    reqs = [SimpleNamespace(url=f"https://e{i}.org/", lang=None, max_chars=None, offset=0, raw=False, focus="word")
            for i in range(3)]
    async def timed():
        # timed inside the loop: asyncio.run then waits for the focus threads
        started = time.monotonic()
        return await fetch.fetch_many(rt, reqs), time.monotonic() - started

    out, took = run(timed())
    # three passes of 1 s one after another took 3 s and more past a 0.3 s deadline
    assert took < 1
    assert all(any(n.startswith("focus not applied: the call's time (FETCH_MANY_DEADLINE_S) ran out") for n in r.notes)
               for r in out)


def test_a_forced_archive_route_is_not_told_about_a_lan_address(monkeypatch):
    async def wayback(rt, url, raw):
        return Page(url=url, error="asked archive.org")

    monkeypatch.setattr(fetch, "_wayback", wayback)
    rt = SimpleNamespace(config=config())
    for url in ("http://192.168.1.1/admin", "http://2130706433/"):
        page = run(fetch._forced(rt, url, "en", False, "wayback"))
        assert page.error.startswith("refused: ") and "is a name or address only a local network knows" in page.error
    assert run(fetch._forced(rt, "http://93.184.216.34/", "en", False, "wayback")).error == "asked archive.org"
