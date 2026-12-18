"""offline tests of fetch.py: tolls on a load, weak answers and the rescues,
the archives and jina, documents, feeds and sitemaps, the cache, fetch_many. no network:
navigate, the tolls and the routes are stand-ins.
run: uv run --frozen pytest -q tests/test_fetch.py"""

import asyncio
import gzip
import io
import json
import logging
import socket
import tempfile
import time
import zipfile
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qsl, urlsplit

import pytest
from curl_cffi.requests.exceptions import DNSError, RequestException

from tests.helpers import GN_LINK, MemCache, NullCache, W, calls_of, config, make_pdf, quick, run
from weltsuche import extractworker, net, ocr, onion, papers, tolls
from weltsuche import fetch as fetch_mod
from weltsuche import search as search_mod
from weltsuche.engines import google_news
from weltsuche.sites import codehosts
from weltsuche.sites.common import Site as SiteRoutes
from weltsuche.models import FetchReply, Page, reply_json
from weltsuche.text import tokens

ARTICLE = ("Serde is a framework for serializing and deserializing Rust data structures efficiently and "
           "generically. ") * 12


def rt_with(**over):
    cfg = config(**over)
    return SimpleNamespace(config=cfg, http=net.Http(cfg, None, "."))


def html_page(text, title="T"):
    return f"<html><head><title>{title}</title></head><body><article><p>{text}</p></article></body></html>".encode()


class Resp:
    def __init__(self, url, status, body, ctype="text/html; charset=utf-8"):
        self.url, self.status_code, self.body, self.headers = url, status, body, {"content-type": ctype}


class Site:
    """a stand-in for http.navigate: `pages` maps a url to a function of
    (how many times it was loaded before) -> Resp; every load is recorded."""

    def __init__(self, pages):
        self.pages, self.loads = pages, []

    async def navigate(self, name, url, *, lang, bucket, max_bytes, readable, spaced=True, impersonate=None, **kw):
        n = sum(1 for load in self.loads if load["url"] == url)
        self.loads.append({"name": name, "url": url, "bucket": bucket, "spaced": spaced, "profile": impersonate})
        resp = self.pages[url](n)
        return resp, resp.body, ""


def serve(rt, pages):
    site = Site(pages)
    rt.http.navigate = site.navigate
    return site


def page_resp(url, text=ARTICLE, status=200):
    return Resp(url, status, html_page(text))


def toll_resp(url, status=403, marker="<script>document.cookie='ck=1';location.reload()</script>"):
    return Resp(url, status, f"<html><body>{marker}</body></html>".encode())


# -- tolls -------------------------------------------------------------------------

def test_toll_paid_then_page_reloaded(monkeypatch):
    rt = rt_with()
    url = "https://e.org/a"
    site = serve(rt, {url: lambda n: toll_resp(url) if n == 0 else page_resp(url)})
    paid = []

    def detect(status, u, html):
        return "js_cookie" if "document.cookie" in html else None

    async def pay(http, session, u, html, lang, kind, bucket=None):
        paid.append((session, u, kind, bucket))

    monkeypatch.setattr(tolls, "detect", detect)
    monkeypatch.setattr(tolls, "pay", pay)
    page = asyncio.run(fetch_mod._load_once(rt, url, "en", False))
    assert not page.error and "Serde" in page.text
    assert paid == [("fetch", url, "js_cookie", "fetch:e.org")]
    assert any(n.startswith("answered a ") and n.endswith("(js_cookie)") for n in page.notes)
    # the first load is spaced, the reload after the toll goes out at once
    assert [(load["url"], load["spaced"]) for load in site.loads] == [(url, True), (url, False)]


def test_toll_paid_through_the_profiles_own_session(monkeypatch):
    rt = rt_with(IMPERSONATE="chrome", IMPERSONATE_FALLBACKS=["safari"])
    url = "https://e.org/a"
    site = serve(rt, {url: lambda n: toll_resp(url) if n == 0 else page_resp(url)})
    sessions = []

    async def pay(http, session, u, html, lang, kind, bucket=None):
        sessions.append(session)

    monkeypatch.setattr(tolls, "detect", lambda s, u, h: "js_cookie" if "document.cookie" in h else None)
    monkeypatch.setattr(tolls, "pay", pay)
    page = asyncio.run(fetch_mod._load_once(rt, url, "en", False, profile="safari", spaced=False))
    assert not page.error
    assert sessions == ["fetch@safari"] and {load["profile"] for load in site.loads} == {"safari"}


def test_same_toll_twice_is_not_accepted(monkeypatch):
    rt = rt_with()
    url = "https://e.org/a"
    serve(rt, {url: lambda n: toll_resp(url)})

    async def pay(http, session, u, html, lang, kind, bucket=None):
        return None

    monkeypatch.setattr(tolls, "detect", lambda s, u, h: "js_cookie" if "document.cookie" in h else None)
    monkeypatch.setattr(tolls, "pay", pay)
    page = asyncio.run(fetch_mod._load_once(rt, url, "en", False))
    assert page.error.startswith("blocked: js_cookie toll not accepted")
    assert fetch_mod.rescuable(page)


def test_meta_refresh_is_followed_to_the_page(monkeypatch):
    rt = rt_with()
    url, real = "https://e.org/old", "https://e.org/new"
    site = serve(rt, {
        url: lambda n: toll_resp(url, 200, '<meta http-equiv="refresh" content="0; url=/new">'),
        real: lambda n: page_resp(real),
    })

    async def pay(http, session, u, html, lang, kind, bucket=None):
        return "/new"

    monkeypatch.setattr(tolls, "detect", lambda s, u, h: "meta_refresh" if 'http-equiv="refresh"' in h else None)
    monkeypatch.setattr(tolls, "pay", pay)
    page = asyncio.run(fetch_mod._load_once(rt, url, "en", False))
    assert not page.error and "Serde" in page.text
    assert page.url == url and page.via == real
    assert [load["url"] for load in site.loads] == [url, real]


def test_a_toll_to_another_host_is_spaced_by_that_host(monkeypatch):
    rt = rt_with()
    url, real = "https://short.example/x", "https://news.example/story"
    site = serve(rt, {url: lambda n: toll_resp(url, 200, "<script>location.replace('https://news.example/story')</script>"),
                      real: lambda n: page_resp(real)})

    async def pay(http, session, u, html, lang, kind, bucket=None):
        return real

    monkeypatch.setattr(tolls, "detect", lambda s, u, h: "js_redirect" if "location.replace" in h else None)
    monkeypatch.setattr(tolls, "pay", pay)
    page = asyncio.run(fetch_mod._load_once(rt, url, "en", False))
    assert not page.error
    assert site.loads[1] == {"name": "fetch", "url": real, "bucket": "fetch:news.example", "spaced": True, "profile": None}


def test_at_most_two_tolls_per_load(monkeypatch):
    rt = rt_with()
    urls = [f"https://e.org/{i}" for i in range(4)]
    serve(rt, {u: lambda n, u=u, i=i: toll_resp(u, 200, f'<meta http-equiv="refresh" content="0; url=/{i + 1}">')
               for i, u in enumerate(urls)})

    async def pay(http, session, u, html, lang, kind, bucket=None):
        return f"/{int(u.rsplit('/', 1)[1]) + 1}"

    monkeypatch.setattr(tolls, "detect", lambda s, u, h: "meta_refresh" if "refresh" in h else None)
    monkeypatch.setattr(tolls, "pay", pay)
    page = asyncio.run(fetch_mod._load_once(rt, urls[0], "en", False))
    assert "still stands after 2" in page.error and page.error.startswith("blocked")


@pytest.mark.parametrize("failure", [net.Blocked("no challenge found"), ValueError("broken parser")])
def test_a_toll_that_cannot_be_paid_lets_the_rescues_go_on(monkeypatch, failure):
    rt = rt_with()
    url = "https://e.org/a"
    serve(rt, {url: lambda n: toll_resp(url)})

    async def pay(http, session, u, html, lang, kind, bucket=None):
        raise failure

    monkeypatch.setattr(tolls, "detect", lambda s, u, h: "akamai" if "document.cookie" in h else None)
    monkeypatch.setattr(tolls, "pay", pay)
    page = asyncio.run(fetch_mod._load_once(rt, url, "en", False))
    assert page.error.startswith("blocked:") and "akamai" in page.error
    assert fetch_mod.rescuable(page)


def test_a_fault_in_toll_detection_reads_the_page_as_it_is(monkeypatch):
    rt = rt_with()
    url = "https://e.org/a"
    serve(rt, {url: lambda n: page_resp(url)})

    def detect(status, u, html):
        raise KeyError("oops")

    monkeypatch.setattr(tolls, "detect", detect)
    page = asyncio.run(fetch_mod._load_once(rt, url, "en", False))
    assert not page.error and "Serde" in page.text


def test_googles_consent_page_is_a_toll_past_the_size_of_a_gate(monkeypatch):
    # its /c/o page was 877 kb (2026-11-28), near GATE_MAX_BYTES: grown past
    # it, the consent page would read as the page
    rt = rt_with()
    url = "https://www.google.com/travel/flights"
    consent = "https://consent.google.com/m?continue=https://www.google.com/travel/flights"
    form = ('<form method="post" action="https://consent.google.com/save"><input type="hidden" name="set_eom" '
            'value="true"><input type="hidden" name="continue" value="https://www.google.com/travel/flights"></form>')
    big = f"<html><body><script>{'x' * fetch_mod.GATE_MAX_BYTES}</script>{form}</body></html>".encode()
    serve(rt, {url: lambda n: Resp(consent, 200, big) if n == 0 else page_resp(url)})
    paid = []

    async def pay(http, session, u, html, lang, kind, bucket=None):
        paid.append((kind, u))
        return url

    monkeypatch.setattr(tolls, "pay", pay)
    page = asyncio.run(fetch_mod._load_once(rt, url, "en", False))
    assert paid == [(tolls.GOOGLE_CONSENT, consent)] and "Serde" in page.text
    # on any other host a body that big is the page itself, not read for a gate
    assert fetch_mod._gate_html(Resp("https://e.org/a", 200, big), big) is None


# -- warm-up -------------------------------------------------------------------------

def _warm_site(monkeypatch, url, calls):
    async def load_once(rt_, u, lang, raw, short=False, profile=None, spaced=True, gone=None):
        calls.append(("load", u))
        if u == url and not any(c[0] == "warm_up" or c == ("load", "https://shop.example/") for c in calls):
            return Page(url=u, status=403, error="http 403")
        return Page(url=u, text=ARTICLE)

    monkeypatch.setattr(fetch_mod, "_load_once", load_once)


def test_warmup_opens_the_front_page_through_http_warm_up(monkeypatch):
    rt = rt_with(FETCH_RESCUE=["warmup", "profiles"], IMPERSONATE_FALLBACKS=["safari"])
    url = "https://shop.example/item/42"
    calls = []

    async def warm_up(name, u, lang, impersonate=None):
        calls.append(("warm_up", name, u))
        return True

    rt.http.warm_up = warm_up
    _warm_site(monkeypatch, url, calls)
    page = asyncio.run(fetch_mod._load(rt, url, "en", False))
    assert not page.error
    assert calls == [("load", url), ("warm_up", "fetch", url), ("load", url)]
    assert any("front page https://shop.example/" in n for n in page.notes)
    # the refusal before the rescue stays on record
    assert page.tried == ["direct (chrome): http 403"]


def test_warmup_that_failed_does_not_ask_the_page_again(monkeypatch):
    rt = rt_with(FETCH_RESCUE=["warmup"])
    url = "https://shop.example/item/42"
    calls = []

    async def warm_up(name, u, lang, impersonate=None):
        calls.append(("warm_up", name, u))
        return False

    rt.http.warm_up = warm_up
    _warm_site(monkeypatch, url, calls)
    page = asyncio.run(fetch_mod._load(rt, url, "en", False))
    assert page.error == "http 403" and calls == [("load", url), ("warm_up", "fetch", url)]
    assert page.tried[1].startswith("warmup: the front page https://shop.example/ refused")


def test_warmup_without_http_warm_up_loads_the_front_page_itself(monkeypatch):
    rt = SimpleNamespace(config=config(FETCH_RESCUE=["warmup"]), http=SimpleNamespace())
    url = "https://shop.example/item/42"
    calls = []
    _warm_site(monkeypatch, url, calls)
    page = asyncio.run(fetch_mod._load(rt, url, "en", False))
    assert not page.error
    assert calls == [("load", url), ("load", "https://shop.example/"), ("load", url)]


def test_a_bug_in_one_rescue_does_not_lose_the_others(monkeypatch):
    rt = rt_with(FETCH_RESCUE=["jina", "wayback"])

    async def jina(rt_, url):
        raise AttributeError("half-written rescue")

    async def load_once(rt_, url, lang, raw, short=False, profile=None, spaced=True, gone=None):
        return Page(url=url, via="https://web.archive.org/web/20250101000000id_/https://e.org/a", text=ARTICLE)

    monkeypatch.setattr(fetch_mod, "_jina", jina)
    monkeypatch.setattr(fetch_mod, "_load_once", load_once)
    first = Page(url="https://e.org/a", status=403, error="http 403")
    page = asyncio.run(fetch_mod._rescue(rt, "https://e.org/a", "en", False, False, first, ["direct (chrome): http 403"]))
    assert not page.error and any("2025-01-01" in n for n in page.notes)
    assert page.tried[1].startswith("jina reader: internal AttributeError: half-written rescue")


def test_warmup_is_first_and_only_for_refusals(monkeypatch):
    rt = rt_with(FETCH_RESCUE=list(fetch_mod.RESCUES), IMPERSONATE_FALLBACKS=["safari"])

    def labels(url, first, **kw):
        return [label for label, _ in fetch_mod._rescue_routes(rt, url, "en", False, False, first, **kw)]

    refused = Page(url="u", status=403, error="http 403")
    assert labels("https://e.org/a", refused)[:2] == ["warmup", "profile safari"]
    # the front page itself is not warmed up for
    assert "warmup" not in labels("https://e.org/", refused)
    # a page that is gone, a javascript page, a dead host, a pace, a thin answer: no warm-up
    for first in (Page(url="u", status=404, error="http 404"),
                  Page(url="u", error="no readable text: the page is built by javascript"),
                  Page(url="u", error="network error, worth a retry later: DNSError: curl: (6) Could not resolve host: e.org"),
                  Page(url="u", status=429, error="http 429: the server is busy or failing, worth a retry later")):
        assert "warmup" not in labels("https://e.org/a", first), first.error
    assert labels("https://e.org/a", Page(url="u", text="x" * 100), thin=True) == ["jina reader", "browser", "wayback", "archive.today"]
    # a wall at http 200 and a wall inside a 503 are refusals too
    assert "warmup" in labels("https://e.org/a", Page(url="u", status=200, error="blocked: the page is a bot wall ('just a moment')"))
    assert "warmup" in labels("https://e.org/a", Page(url="u", status=503, error="http 503 (just a moment): the server is busy"))


# -- weak answers ------------------------------------------------------------------------

def _weak_site(monkeypatch, weak_text, rescue_page):
    monkeypatch.setattr(fetch_mod.sites, "match", lambda url: SimpleNamespace(name="instagram"))

    async def thin(rt, site, url, lang, raw):
        async def run():
            return Page(url=url, via="https://kitty.example/natgeo", text=weak_text,
                        notes=["read through kitty.example, a public kittygram frontend for instagram"])
        return [fetch_mod._Attempt("kittygram kitty.example", run, lambda p: ("weak", f"thin: {len(p.text)} characters"))], []

    async def jina(rt, url):
        return rescue_page(url)

    monkeypatch.setattr(fetch_mod, "_attempts", thin)
    monkeypatch.setattr(fetch_mod, "_jina", jina)


def test_weak_answer_is_rescued_before_it_is_settled_for(monkeypatch):
    rt = rt_with(FETCH_RESCUE=["jina"])
    _weak_site(monkeypatch, "@natgeo " * 13, lambda url: Page(url=url, via="https://r.jina.ai/" + url, text=ARTICLE,
                                                               notes=["read through the jina reader"]))
    page = asyncio.run(fetch_mod._read(rt, "https://www.instagram.com/natgeo/", "en", False))
    assert not page.error and "Serde" in page.text and not page.partial
    assert page.tried == ["kittygram kitty.example: thin: 104 characters"]


def test_weak_answer_kept_when_the_rescues_do_no_better(monkeypatch):
    rt = rt_with(FETCH_RESCUE=["jina"])
    _weak_site(monkeypatch, "@natgeo " * 13, lambda url: Page(url=url, error="jina: http 451"))
    page = asyncio.run(fetch_mod._read(rt, "https://www.instagram.com/natgeo/", "en", False))
    assert page.partial and page.text.startswith("@natgeo")
    assert "no other route did better" in page.notes
    assert page.tried == ["kittygram kitty.example: thin: 104 characters", "jina reader: jina: http 451"]


def test_the_fuller_of_two_thin_answers_wins(monkeypatch):
    rt = rt_with(FETCH_RESCUE=["jina"])
    _weak_site(monkeypatch, "@natgeo", lambda url: Page(url=url, text="National Geographic. " * 10))
    page = asyncio.run(fetch_mod._read(rt, "https://www.instagram.com/natgeo/", "en", False))
    assert page.partial and page.text.startswith("National Geographic")
    assert any("fullest of the thin answers" in n for n in page.notes)


# -- the deadline ------------------------------------------------------------------------

def test_rescues_stop_at_the_deadline_and_say_so(monkeypatch):
    rt = rt_with(FETCH_RESCUE=["profiles", "wayback"], IMPERSONATE_FALLBACKS=["safari", "firefox"])

    async def slow(rt_, url, lang, raw, short=False, profile=None, spaced=True, gone=None):
        await asyncio.sleep(10)

    monkeypatch.setattr(fetch_mod, "_load_once", slow)
    monkeypatch.setattr(fetch_mod, "RESCUE_MIN_LEFT_S", 0.2)

    async def go():
        token = fetch_mod._DEADLINE.set(asyncio.get_running_loop().time() + 0.5)
        try:
            return await fetch_mod._rescue(rt, "https://e.org/a", "en", False, False,
                                           Page(url="https://e.org/a", status=403, error="http 403"), ["direct (chrome): http 403"])
        finally:
            fetch_mod._DEADLINE.reset(token)

    page = asyncio.run(asyncio.wait_for(go(), 5))
    assert page.error == "http 403"
    assert page.tried[1] == "profile safari: stopped at the fetch's deadline (FETCH_DEADLINE_S)"
    assert page.tried[2].startswith("not tried, the fetch ran out of time") and "wayback" in page.tried[2]


def test_site_routes_stop_before_the_rescues_time(monkeypatch):
    async def slow():
        await asyncio.sleep(10)

    attempts = [fetch_mod._Attempt(f"route {i}", slow, fetch_mod._judge_answer) for i in range(3)]
    monkeypatch.setattr(fetch_mod, "HEDGE_AFTER_S", 0.1)

    async def go():
        token = fetch_mod._DEADLINE.set(asyncio.get_running_loop().time() + 0.6)
        try:
            return await fetch_mod._race("https://e.org/a", attempts, reserve=0.3)
        finally:
            fetch_mod._DEADLINE.reset(token)

    page, tried, weak = asyncio.run(asyncio.wait_for(go(), 5))
    assert page is None and weak is None
    assert [t for t in tried if "stopped" in t] == [f"route {i}: stopped, the fetch's time was running out (FETCH_DEADLINE_S)" for i in (0, 1)]
    assert tried[-1] == "not tried, out of time: route 2"


def _raced(attempts, deadline_s, reserve):
    """_race of `attempts` ((label, coroutine function)) within a fetch whose deadline is `deadline_s` away."""
    async def go():
        token = fetch_mod._DEADLINE.set(asyncio.get_running_loop().time() + deadline_s)
        try:
            return await fetch_mod._race("https://e.org/a", [fetch_mod._Attempt(label, run, fetch_mod._judge_answer)
                                                             for label, run in attempts], reserve=reserve)
        finally:
            fetch_mod._DEADLINE.reset(token)

    return asyncio.run(asyncio.wait_for(go(), 10))


def test_a_site_route_is_given_what_the_race_of_routes_has_left(monkeypatch):
    # the routes took half of what the fetch had left as theirs: one the race began past half of it got more than
    # the race had, and the race cancelled it with what it had read (2026-11-28)
    monkeypatch.setattr(fetch_mod, "ROUTE_MARGIN_S", 0.2)
    given = []

    async def failing():
        await asyncio.sleep(1.2)
        return Page(url="https://e.org/a", error="http 503")

    async def bounded():
        # the pubmed reader's pmc full text: waited for while the race lasts, then the record alone
        given.append(fetch_mod.route_left(30))
        try:
            async with asyncio.timeout(given[-1]):
                await asyncio.sleep(30)
        except TimeoutError:
            return Page(url="https://e.org/a", text="the record alone")

    page, tried, _ = _raced([("first", failing), ("second", bounded)], 2.0, reserve=0.5)
    # 2 s less the rescues' 0.5, the first route's 1.2 and the margin's 0.2
    assert (page.text, tried) == ("the record alone", ["first: http 503"]) and 0 < given[0] <= 0.1

    async def candidate():
        given.append(fetch_mod.route_left(30))
        return Page(url="https://e.org/b", text="a candidate's page")

    async def inner_race():
        # a race inside a route (an open copy's candidate on a site of its own, without rescues) ends with it
        page, _, _ = await fetch_mod._race("https://e.org/b", [fetch_mod._Attempt("inner", candidate,
                                                                                  fetch_mod._judge_answer)])
        return page

    given.clear()
    page, _, _ = _raced([("outer", inner_race)], 10, reserve=4)
    assert page.text == "a candidate's page" and 5.7 < given[0] <= 5.8
    # outside a race, a route keeps its own limit
    assert fetch_mod.route_left(30) == 30


# -- fetch never raises ----------------------------------------------------------------------

class BrokenCache:
    async def get(self, key, ttl):
        raise OSError("disk gone")

    async def put(self, key, value):
        raise OSError("disk gone")


def test_fetch_survives_a_broken_cache_and_a_broken_focus(monkeypatch):
    rt = SimpleNamespace(config=config(), cache=BrokenCache())

    async def read(rt_, url, lang, raw):
        return Page(url=url, text=ARTICLE)

    monkeypatch.setattr(fetch_mod, "_read", read)
    reply = asyncio.run(fetch_mod.fetch(rt, "e.org/a"))
    assert not reply.error and reply.url == "https://e.org/a" and reply.text.startswith("Serde")

    def broken(text, focus, max_chars, then=None, shown=()):
        raise RuntimeError("focus bug")

    monkeypatch.setattr(fetch_mod, "_focus", broken)
    reply = asyncio.run(fetch_mod.fetch(rt, "https://e.org/a", focus="rust data"))
    assert not reply.error and reply.text.startswith("Serde")
    assert any(n.startswith("focus failed") for n in reply.notes)


def test_fetch_answers_a_bug_with_an_error(monkeypatch):
    rt = SimpleNamespace(config=config(), cache=BrokenCache())

    async def page(*a, **kw):
        raise ZeroDivisionError("boom")

    monkeypatch.setattr(fetch_mod, "_page", page)
    reply = asyncio.run(fetch_mod.fetch(rt, "https://e.org/a"))
    assert reply.error.startswith("internal ZeroDivisionError") and reply.chars_total == 0


def test_identical_fetches_at_once_share_one_read(monkeypatch):
    rt = SimpleNamespace(config=config(), cache=MemCache())
    reads = []

    async def read(rt_, url, lang, raw):
        reads.append(url)
        await asyncio.sleep(0.05)
        return Page(url=url, text=ARTICLE)

    monkeypatch.setattr(fetch_mod, "_read", read)

    async def both():
        return await asyncio.gather(fetch_mod.fetch(rt, "https://e.org/a", max_chars=300),
                                    fetch_mod.fetch(rt, "https://e.org/a", max_chars=300, offset=300))

    first, second = asyncio.run(both())
    assert reads == ["https://e.org/a"]
    # each slice ends at the last space within its 300 characters
    assert first.text == ARTICLE[:298] and second.text == ARTICLE[300:590] and second.offset == 300
    assert first.next_offset == 298 and any("offset=298 reads on" in n for n in first.notes)


def test_a_single_fetch_says_why_it_was_cut(monkeypatch):
    rt = SimpleNamespace(config=config(FETCH_MAX_CHARS=1000), cache=MemCache())

    async def read(rt_, url, lang, raw):
        return Page(url=url, text=ARTICLE)

    monkeypatch.setattr(fetch_mod, "_read", read)
    reply = asyncio.run(fetch_mod.fetch(rt, "https://e.org/a"))
    assert reply.truncated and reply.next_offset == 1000
    assert f"cut at max_chars 1000: 0-1000 of {len(ARTICLE)} characters; offset=1000 reads on" in reply.notes
    whole = asyncio.run(fetch_mod.fetch(rt, "https://e.org/a", max_chars=len(ARTICLE)))
    assert not whole.truncated and not any(n.startswith("cut at") for n in whole.notes)


def test_a_page_cached_before_a_doc_version_bump_is_read_again(monkeypatch):
    rt = SimpleNamespace(config=config(), cache=MemCache())
    url, lang, route = fetch_mod._normalized("https://e.org/a", None, None)
    key = fetch_mod._cache_key(url, lang, False, route)
    older = key.replace(f"|v{fetch_mod.DOC_VERSION}|", f"|v{fetch_mod.DOC_VERSION - 1}|")
    assert older != key
    rt.cache.data[older] = Page(url=url, text="what an older reader made of the page").model_dump(mode="json")
    reads = []

    async def read(rt_, u, lang, raw):
        reads.append(u)
        return Page(url=u, text=ARTICLE)

    monkeypatch.setattr(fetch_mod, "_read", read)
    first = asyncio.run(fetch_mod.fetch(rt, url))
    again = asyncio.run(fetch_mod.fetch(rt, url))
    assert reads == [url] and first.text.startswith("Serde is a framework") and again.text == first.text


# -- fetch_many ----------------------------------------------------------------------

def _many(urls, **kw):
    return [SimpleNamespace(url=u, lang=None, max_chars=kw.get("max_chars"), offset=kw.get("offset", 0), raw=False,
                            focus=kw.get("focus"), rescue=True, route=None, fresh=False) for u in urls]


@pytest.mark.parametrize("url", ["https://github.com/a/b", "https://www.github.com/a/b/issues/1"])
def test_github_pages_are_cached_under_the_login_they_were_read_with(monkeypatch, url):
    cfg = config(GITHUB_AUTH="gh")
    rt = SimpleNamespace(config=cfg, cache=MemCache(), http=SimpleNamespace(config=cfg))
    public = search_mod.with_limits(rt, GITHUB_AUTH="none")
    sent = []

    async def read(rt, api, *, headers, **kw):
        marker = "member" if "Authorization" in headers else "public"
        sent.append(marker)
        return {"title": marker, "full_name": marker, "body": marker}

    monkeypatch.setattr(codehosts, "_json", read)
    # signed in with a placeholder that only this double ever sees
    monkeypatch.setattr(codehosts.github, "_token", {"value": "placeholder", "at": time.monotonic()})
    old = f"fetch|v12|0|en||{url}"
    rt.cache.data[old] = Page(url=url, title="legacy").model_dump()
    first = run(fetch_mod.fetch(public, url, lang="en"))
    assert first.title.startswith("public") and not first.cached
    member = run(fetch_mod.fetch(rt, url, lang="en"))
    assert member.title.startswith("member") and not member.cached
    asked = len(sent)
    again = run(fetch_mod.fetch(public, url, lang="en"))
    assert again.cached and again.title.startswith("public")
    signed = run(fetch_mod.fetch(rt, url, lang="en"))
    assert signed.cached and signed.title.startswith("member")
    assert len(sent) == asked
    assert sorted(k.split("|")[0] for k in rt.cache.data if k != old) == [
        codehosts.github.cache_scope("placeholder"), codehosts.github.cache_scope("")]
    assert "member" not in str({k: v for k, v in rt.cache.data.items() if not k.startswith("member-")})
    # GITHUB_AUTH="gh" with no login found: anonymous, so the public scope's page
    monkeypatch.setattr(codehosts.github, "_token", {"value": "", "at": time.monotonic()})
    anonymous = run(fetch_mod.fetch(rt, url, lang="en"))
    assert anonymous.cached and anonymous.title.startswith("public") and len(sent) == asked


def test_a_github_page_read_as_one_account_is_not_served_to_another(monkeypatch):
    # one "member-v1" scope for every login: after a gh account switch the old account's private page came back
    cfg = config(GITHUB_AUTH="gh")
    rt = SimpleNamespace(config=cfg, cache=MemCache(), http=SimpleNamespace(config=cfg))
    url = "https://github.com/a/b"
    sent = []

    async def read(rt, api, *, headers, **kw):
        sent.append(headers["Authorization"])
        return {"title": "x", "full_name": "as " + headers["Authorization"][-1], "body": "x"}

    monkeypatch.setattr(codehosts, "_json", read)

    def fetch_as(login):
        monkeypatch.setattr(codehosts.github, "_token", {"value": login, "at": time.monotonic()})
        return run(fetch_mod.fetch(rt, url, lang="en"))

    assert fetch_as("placeholder-a").title.startswith("as a")
    second = fetch_as("placeholder-b")
    assert second.title.startswith("as b") and not second.cached
    again = fetch_as("placeholder-a")
    assert again.title.startswith("as a") and again.cached
    assert sent == ["Bearer placeholder-a", "Bearer placeholder-a", "Bearer placeholder-b", "Bearer placeholder-b"]
    assert sorted(k.split("|")[0] for k in rt.cache.data) == [
        codehosts.github.cache_scope("placeholder-b"), codehosts.github.cache_scope("placeholder-a")]
    assert "placeholder" not in repr(list(rt.cache.data))
    assert fetch_mod._cache_key(url, "en", False, "auto", "placeholder-a").startswith("member-v2-d76428f6be8afb32|fetch|")


@pytest.mark.parametrize("viewer", [False, True, "nested"])
def test_github_page_uses_only_the_login_of_the_requested_address(monkeypatch, viewer):
    class SwitchingCache(MemCache):
        async def get(self, key, ttl):
            codehosts.github._token["value"] = "fixture-b"
            return await super().get(key, ttl)

    async def read(rt, api, *, headers, **kw):
        seen.append(headers.get("Authorization"))
        return {"full_name": "demo/project"}

    seen = []
    monkeypatch.setattr(codehosts.github, "_token", {"value": "fixture-a"})
    monkeypatch.setattr(codehosts, "_json", read)
    rt = SimpleNamespace(config=config(GITHUB_AUTH="gh"), cache=SwitchingCache())
    url = "https://github.com/demo/project"
    if viewer:
        url = "https://docs.example.org/pdfjs/web/viewer.html?file=" + url
    if viewer == "nested":
        url = "https://github.com/example/viewer.html?file=" + url
    result = run(fetch_mod.fetch(rt, url, lang="en"))
    assert result.title == "demo/project"
    assert seen == [None if viewer else "Bearer fixture-a"] * 2
    if viewer is True:
        assert not rt.cache.data


@pytest.mark.parametrize("side", ["", "/readme", "/issues/1", "/issues/1/comments"])
def test_github_rejection_rechecks_the_login_and_never_caches_a_partial_answer(monkeypatch, side):
    rt = SimpleNamespace(config=config(GITHUB_AUTH="gh"), cache=MemCache())
    url = "https://github.com/demo/project"
    sent = []

    async def login():
        return "fixture-b"

    async def read(rt, api, *args, headers, **kw):
        auth = headers["Authorization"].removeprefix("Bearer ")
        sent.append(auth)
        if auth == "fixture-a" and api == "https://api.github.com/repos/demo/project" + side:
            raise codehosts.ApiError("http 401", 401)
        if api.endswith("/comments"):
            return []
        return {"full_name": auth, "title": auth, "comments": 1, "body": "example"}

    monkeypatch.setattr(codehosts.github, "_token", {"value": "fixture-a"})
    monkeypatch.setattr(codehosts.github, "read_gh_token", login)
    monkeypatch.setattr(codehosts, "_json", read)
    if "issues" in side:
        url += "/issues/1"
    reader = codehosts.github_issue if "issues" in side else codehosts.github_repo
    if side in ("", "/issues/1"):
        with pytest.raises(codehosts.ApiError):
            run(reader(rt, url, "en"))
    else:
        assert run(fetch_mod.fetch(rt, url, lang="en")).partial and not rt.cache.data
    answer = run(fetch_mod.fetch(rt, url, lang="en"))
    assert not answer.cached and "fixture-b" in answer.title and sent[-1] == "fixture-b"


def test_github_redirects_and_shared_flights_keep_their_login_scope(monkeypatch):
    rt = SimpleNamespace(config=config(GITHUB_AUTH="gh"), cache=MemCache())
    public = search_mod.with_limits(rt, GITHUB_AUTH="none")
    url = "https://example.org/link"
    via = "https://api.github.com/repos/a/b"

    async def read(rt, url, lang, raw):
        return Page(url=url, via=via, text=rt.config.GITHUB_AUTH)

    monkeypatch.setattr(fetch_mod, "_read", read)

    async def both():
        with fetch_mod.one_call():
            member, anon = await asyncio.gather(fetch_mod.fetch(rt, url), fetch_mod.fetch(public, url))
            assert (member.text, anon.text) == ("gh", "none")
            assert (await fetch_mod.fetch(rt, url)).text == "gh"
            assert (await fetch_mod.fetch(public, url)).text == "none"

    run(both())
    assert all(p["text"] != "gh" for p in rt.cache.data.values())
    rt.cache.data[f"fetch|v12|0|en||{url}"] = Page(url=url, via=via, text="legacy").model_dump()
    assert run(fetch_mod.fetch(public, url, lang="en")).text == "none"


@pytest.mark.parametrize("file", ["report.pdf", "viewer.html%3Ffile%3Dreport.pdf"])
def test_signed_github_viewers_keep_relative_files_out_of_archives(monkeypatch, file):
    seen = []

    async def missing(rt, url, *args, **kwargs):
        seen.append((urlsplit(url).hostname, codehosts.github.current(rt.config)))
        return Page(url=url, status=404, error="http 404")

    async def missing_api(*args, **kwargs):
        raise codehosts.ApiError("http 404", 404)

    monkeypatch.setattr(codehosts.github, "_token", {"value": "fixture"})
    monkeypatch.setattr(codehosts, "_json", missing_api)
    monkeypatch.setattr(fetch_mod, "_load_once", missing)
    rt = SimpleNamespace(config=config(GITHUB_AUTH="gh", FETCH_RESCUE=["wayback", "archive_today"]), cache=MemCache())
    reply = run(fetch_mod.fetch(rt, "https://github.com/demo/project/blob/main/viewer.html?file=" + file))
    assert reply.error and seen and set(seen) == {("raw.githubusercontent.com", "")}


def test_signed_github_timeout_does_not_recommend_external_routes(monkeypatch):
    async def timeout(*args):
        raise TimeoutError

    monkeypatch.setattr(codehosts.github, "_token", {"value": "fixture"})
    monkeypatch.setattr(fetch_mod, "_read", timeout)
    rt = SimpleNamespace(config=config(GITHUB_AUTH="gh"), cache=MemCache())
    reply = run(fetch_mod.fetch(rt, "https://github.com/demo/project"))
    assert "timed out" in reply.error
    assert not any(name in reply.error for name in ("wayback", "jina"))


@pytest.mark.parametrize("route", ["direct", "auto"])
def test_timeouts_respect_the_selected_route_and_disabled_reader(monkeypatch, route):
    async def timeout(*args):
        raise TimeoutError

    monkeypatch.setattr(fetch_mod, "_read", timeout)
    monkeypatch.setattr(fetch_mod, "_forced", timeout)
    rt = SimpleNamespace(config=config(FETCH_RESCUE=[]), cache=MemCache())
    reply = run(fetch_mod.fetch(rt, "https://example.org/article", route=route))
    assert "timed out" in reply.error and "jina" not in reply.error
    if route == "direct":
        assert not reply.next


@pytest.mark.parametrize("route, rescue", [("direct", True), ("auto", False)])
def test_a_transport_timeout_keeps_a_direct_read_direct(route, rescue):
    async def timeout(*args, **kwargs):
        raise net.Timeout("operation timed out")

    http = SimpleNamespace(navigate=timeout, session_name=lambda *args: "fixture")
    rt = SimpleNamespace(config=config(), cache=MemCache(), http=http)
    reply = run(fetch_mod.fetch(rt, "https://example.org/article", route=route, rescue=rescue))
    assert "Timeout" in reply.error and not reply.next


@pytest.mark.parametrize("rescue", [False, True])
def test_unfinished_github_reads_protect_running_and_queued_retries(monkeypatch, rescue):
    async def slow(*args, **kwargs):
        await asyncio.Event().wait()

    monkeypatch.setattr(fetch_mod, "fetch", slow)
    rt = SimpleNamespace(config=config(FETCH_MANY_DEADLINE_S=.1, GITHUB_AUTH="gh"))
    requests = _many(["https://github.com/demo/one", "https://github.com/demo/two"])
    for r in requests:
        r.rescue = rescue
    running, queued = run(fetch_mod.fetch_many(rt, requests))
    assert "not finished" in running.error and "not started" in queued.error
    for reply in (running, queued):
        assert calls_of(reply.next) == [("fetch", {"requests": [{"url": reply.url, "rescue": False}]})]
        assert not any(name in reply.error for name in ("wayback", "jina"))


@pytest.mark.parametrize("auth", ["gh", "none"])
def test_a_failed_signed_in_github_read_sends_its_path_to_no_third_party(monkeypatch, auth):
    # the path of a private repo went to jina and the archives, and next suggested them for it
    routes, held = [], []

    async def read_api(rt, api, *args, headers=None, **kw):
        raise codehosts.ApiError("http 401", 401)

    async def load(rt, url, lang, raw, short=False, rescue=True, thin=True, gone=None):
        return Page(url=url, status=404, error="http 404")

    async def rescue(rt, url, lang, raw, short, first, tried, beat=None):
        # a stand-in (kept_back) reads nothing: it only tells tried why that route was not asked
        for label, step in fetch_mod._rescue_routes(rt, url, lang, raw, short, first):
            if getattr(step, "kept_back", False):
                held.append((label, (await step()).error))
            else:
                routes.append(label)
        return first

    monkeypatch.setattr(codehosts, "_json", read_api)
    monkeypatch.setattr(codehosts.github, "_token", {"value": "token-of-alice"})
    monkeypatch.setattr(fetch_mod, "_load", load)
    monkeypatch.setattr(fetch_mod, "_rescue", rescue)
    rt = SimpleNamespace(config=config(GITHUB_AUTH=auth), cache=MemCache())
    reply = run(fetch_mod.fetch(rt, "https://github.com/example/roadmap", lang="en"))
    suggested = {r.get("route", "direct") if tool == "fetch" else tool
                 for tool, args in calls_of(reply.next) for r in args.get("requests", args.get("queries", []))}
    assert reply.error and "browser" in routes and "browser" in suggested
    off_origin = {"wayback", "archive.today", "archive_today", "jina reader", "jina", "search"}
    if auth == "gh":
        assert not off_origin & set(routes) and not off_origin & suggested
        # tried says which routes were held back and how to ask for one on purpose
        assert {label for label, _ in held} == {"wayback", "archive.today", "jina reader"}
        assert all("GitHub login" in why and 'route "' in why for _, why in held)
    else:
        assert not held
        assert {"wayback", "jina reader"} <= set(routes) and {"wayback", "jina"} <= suggested


def test_a_held_back_wayback_gets_no_head_start(monkeypatch):
    # the head start asked wayback's index itself while the browser was still running, so the path of a
    # private repo went to archive.org although tried said "not asked" (follow-up review 2026-12-17)
    sent = []

    async def read_api(rt, api, *args, headers=None, **kw):
        raise codehosts.ApiError("http 401", 401)

    async def load(rt, url, lang, raw, short=False, rescue=True, thin=True, gone=None):
        return Page(url=url, status=404, error="http 404")

    async def slow_browser(rt, url, lang, raw, doc):
        await asyncio.sleep(.3)
        return Page(url=url, error="http 404")

    async def captures(rt, url):
        sent.append(url)
        return [], ""

    monkeypatch.setattr(codehosts, "_json", read_api)
    monkeypatch.setattr(codehosts.github, "_token", {"value": "token-of-alice"})
    monkeypatch.setattr(fetch_mod, "_load", load)
    monkeypatch.setattr(fetch_mod.browser, "read", slow_browser)
    monkeypatch.setattr(fetch_mod, "_wayback_captures", captures)
    monkeypatch.setattr(fetch_mod, "HEDGE_AFTER_S", .05)
    rt = SimpleNamespace(config=config(GITHUB_AUTH="gh"), cache=MemCache())
    reply = run(fetch_mod.fetch(rt, "https://github.com/example/roadmap", lang="en"))
    assert sent == [] and any("GitHub login" in str(t) for t in reply.tried), reply.tried


def test_fetch_many_reads_a_page_once_for_two_slices(monkeypatch):
    rt = SimpleNamespace(config=config(FETCH_MAX_CHARS=1000))
    calls = []

    async def fake_fetch(rt_, url, lang=None, max_chars=None, offset=0, raw=False, focus=None, **kw):
        calls.append(url)
        return FetchReply(url=url, text=ARTICLE, chars_total=len(ARTICLE), offset=0, chars_returned=len(ARTICLE), truncated=False)

    monkeypatch.setattr(fetch_mod, "fetch", fake_fetch)
    reqs = _many(["https://e.org/long", "https://e.org/long"])
    reqs[1].offset = 1000
    out = asyncio.run(fetch_mod.fetch_many(rt, reqs))
    assert calls == ["https://e.org/long"]
    assert out[0].text == ARTICLE[:1000] and out[1].text == ARTICLE[1000:2000]
    assert out[0].next_offset == 1000 and out[1].offset == 1000


def test_fetch_many_shares_the_budget_and_says_where_it_cut(monkeypatch):
    rt = SimpleNamespace(config=config(FETCH_MAX_CHARS=12000))
    long_text = "word " * 4000  # 20,000 characters

    async def fake_fetch(rt_, url, lang=None, max_chars=None, offset=0, raw=False, focus=None, **kw):
        if "fail" in url:
            return FetchReply(url=url, error="http 403", chars_total=0, offset=0, chars_returned=0, truncated=False)
        text = "short page" if "short" in url else long_text
        return FetchReply(url=url, title="a title", text=text, chars_total=len(text), offset=0,
                          chars_returned=len(text), truncated=False)

    monkeypatch.setattr(fetch_mod, "fetch", fake_fetch)
    urls = [f"https://site{i}.example/long" for i in range(40)] + ["https://a.example/short", "https://b.example/fail"]
    out = asyncio.run(fetch_mod.fetch_many(rt, _many(urls)))
    longs = out[:40]
    assert all(len(r.text) >= fetch_mod.FETCH_MANY_MIN_CHARS for r in longs)
    # the short page is whole, the failed one costs nothing, the rest share what is left
    assert out[40].text == "short page" and not out[40].truncated and out[41].error == "http 403"
    assert sum(len(r.text) for r in out) <= fetch_mod.FETCH_MANY_BUDGET_CHARS
    assert len(reply_json(out)) <= fetch_mod.FETCH_MANY_REPLY_MAX_CHARS
    first = longs[0]
    assert first.truncated and first.next_offset == len(first.text)
    assert any(n.startswith("cut at the budget of this fetch (42 pages") and f"offset={first.next_offset}" in n
               for n in first.notes)


def test_fetch_many_gives_a_page_what_it_needs_when_it_fits(monkeypatch):
    rt = SimpleNamespace(config=config(FETCH_MAX_CHARS=12000))
    text = "x" * 30000

    async def fake_fetch(rt_, url, *a, **kw):
        return FetchReply(url=url, text=text, chars_total=len(text), offset=0, chars_returned=len(text), truncated=False)

    monkeypatch.setattr(fetch_mod, "fetch", fake_fetch)
    out = asyncio.run(fetch_mod.fetch_many(rt, _many(["https://a.example/1", "https://b.example/2"])))
    # two pages: each gets the single fetch's default, not 24,000
    assert [len(r.text) for r in out] == [12000, 12000]
    assert any("FETCH_MAX_CHARS" in n for n in out[0].notes)


def test_fetch_many_reads_hosts_in_parallel_and_one_host_at_a_time(monkeypatch):
    rt = SimpleNamespace(config=config())
    running, peak, per_host_peak = {}, [0], {}

    async def fake_fetch(rt_, url, *a, **kw):
        host = url.split("/")[2]
        running[host] = running.get(host, 0) + 1
        per_host_peak[host] = max(per_host_peak.get(host, 0), running[host])
        peak[0] = max(peak[0], sum(running.values()))
        await asyncio.sleep(0.02)
        running[host] -= 1
        return FetchReply(url=url, text="ok " * 50, chars_total=150, offset=0, chars_returned=150, truncated=False)

    monkeypatch.setattr(fetch_mod, "fetch", fake_fetch)
    urls = [f"https://same.example/{i}" for i in range(6)] + [f"https://h{i}.example/" for i in range(8)]
    out = asyncio.run(fetch_mod.fetch_many(rt, _many(urls)))
    assert all(not r.error for r in out)
    assert per_host_peak["same.example"] == 1
    assert 1 < peak[0] <= fetch_mod.FETCH_MANY_CONCURRENCY


def test_fetch_many_names_pages_never_started(monkeypatch):
    rt = SimpleNamespace(config=config(FETCH_MANY_DEADLINE_S=0.2))

    async def fake_fetch(rt_, url, *a, **kw):
        await asyncio.sleep(0.15)
        return FetchReply(url=url, text="ok", chars_total=2, offset=0, chars_returned=2, truncated=False)

    monkeypatch.setattr(fetch_mod, "fetch", fake_fetch)
    out = asyncio.run(fetch_mod.fetch_many(rt, _many([f"https://same.example/{i}" for i in range(3)])))
    assert out[0].text == "ok"
    assert "not finished" in out[1].error
    assert out[2].error.startswith("not started") and "same.example" in out[2].error


def test_fetch_many_deadline(monkeypatch):
    rt = SimpleNamespace(config=config(FETCH_MANY_DEADLINE_S=0.3, FETCH_MAX_CHARS=1000))

    async def fake_fetch(rt_, url, *a, **kw):
        if "slow" in url:
            await asyncio.sleep(5)
        return FetchReply(url=url, text="ok", chars_total=2, offset=0, chars_returned=2, truncated=False)

    monkeypatch.setattr(fetch_mod, "fetch", fake_fetch)
    reqs = [SimpleNamespace(url=u, lang=None, max_chars=None, offset=0, raw=False, focus=None)
            for u in ("https://a.org/", "https://slow.org/")]
    out = asyncio.run(fetch_mod.fetch_many(rt, reqs))
    assert out[0].text == "ok" and not out[0].error
    assert "not finished" in out[1].error


def _long_pages(monkeypatch, short=()):
    text = "word " * 6000  # 30,000 characters

    async def fake_fetch(rt_, url, *a, **kw):
        body = "a short page" if url in short else text
        return FetchReply(url=url, text=body, chars_total=len(body), offset=0, chars_returned=len(body),
                          truncated=False)

    monkeypatch.setattr(fetch_mod, "fetch", fake_fetch)


def test_fetch_many_cuts_its_pages_own_sizes_in_proportion_to_fit_its_reply(monkeypatch):
    # ten pages asked with max_chars 20,000 each made a reply of 202,521
    # characters (2026-11-27), which claude code saves to a file
    _long_pages(monkeypatch, short=("https://p9.example/",))
    rt = SimpleNamespace(config=config(FETCH_MAX_CHARS=12000))
    reqs = _many([f"https://p{i}.example/" for i in range(10)], max_chars=20000)
    reqs[0].max_chars = 5000
    out = asyncio.run(fetch_mod.fetch_many(rt, reqs, cut_own=True))
    assert len(reply_json(out)) <= fetch_mod.FETCH_MANY_REPLY_MAX_CHARS
    # in proportion: a quarter of the size for the page asked a quarter of it
    sizes = [len(r.text) for r in out]
    assert all(abs(n / sizes[1] - 1) < 0.01 for n in sizes[1:9]) and abs(sizes[1] / sizes[0] - 4) < 0.05
    note = (f"cut at FETCH_MANY_REPLY_MAX_CHARS (150,000 for the 10 pages of this fetch; their own max_chars cut "
            f"in proportion): 0-{sizes[1]} of 30000 characters; offset={sizes[1]} reads on")
    assert note in out[1].notes and out[1].next_offset == sizes[1]
    # a page shorter than its cut is whole, and says nothing of a cut
    assert out[9].text == "a short page" and not out[9].truncated and not out[9].notes


def test_fetch_many_keeps_its_pages_own_sizes_for_a_reply_of_the_callers_own(monkeypatch):
    # research and site_search size their pages for replies of their own
    _long_pages(monkeypatch)
    rt = SimpleNamespace(config=config(FETCH_MAX_CHARS=12000))
    out = asyncio.run(fetch_mod.fetch_many(rt, _many([f"https://p{i}.example/" for i in range(10)],
                                                     max_chars=20000)))
    assert [len(r.text) for r in out] == [20000] * 10


def test_host_key_names_a_doi_links_registrant():
    assert fetch_mod.host_key("https://doi.org/10.1056/NEJMoa2001017") == "doi.org/10.1056"
    assert fetch_mod.host_key("http://dx.doi.org/10.1200/JCO.2019.37.15_suppl.e15540") == "doi.org/10.1200"
    assert fetch_mod.host_key("https://doi.org/10.1056%2FNEJMoa2001017") == "doi.org/10.1056"
    assert fetch_mod.host_key("https://doi.org/10.1000.10/ABC") == "doi.org/10.1000.10"
    assert fetch_mod.host_key("https://doi.org/") == "doi.org"
    assert fetch_mod.host_key("https://www.NEJM.org/doi/10.1056/NEJMoa2001017") == "www.nejm.org"
    assert fetch_mod.host_key("https://[x") == ""


def test_fetch_many_reads_the_doi_links_of_other_registrants_at_once(monkeypatch):
    # research call of 2026-11-28: three doi links read one at a time took the
    # call's time, and two papers were never started
    rt = SimpleNamespace(config=config())
    running, peak = {}, {}

    async def fake_fetch(rt_, url, *a, **kw):
        key = fetch_mod.host_key(url)
        running[key] = running.get(key, 0) + 1
        peak[key] = max(peak.get(key, 0), running[key])
        peak["all"] = max(peak.get("all", 0), sum(running.values()))
        await asyncio.sleep(0.02)
        running[key] -= 1
        return FetchReply(url=url, text="ok " * 50, chars_total=150, offset=0, chars_returned=150, truncated=False)

    monkeypatch.setattr(fetch_mod, "fetch", fake_fetch)
    urls = ["https://doi.org/10.1056/a", "https://doi.org/10.1056/b", "https://doi.org/10.1200/c",
            "https://dx.doi.org/10.1016/d", "https://doi.org/10.1038/e"]
    out = asyncio.run(fetch_mod.fetch_many(rt, _many(urls)))
    assert all(not r.error for r in out)
    assert peak["doi.org/10.1056"] == 1 and peak["all"] == 4

    async def slow_fetch(rt_, url, *a, **kw):
        await asyncio.sleep(0.15)
        return FetchReply(url=url, text="ok", chars_total=2, offset=0, chars_returned=2, truncated=False)

    monkeypatch.setattr(fetch_mod, "fetch", slow_fetch)
    rt = SimpleNamespace(config=config(FETCH_MANY_DEADLINE_S=0.2))
    out = asyncio.run(fetch_mod.fetch_many(rt, _many(urls[:2] + ["https://doi.org/10.1056/f"])))
    assert out[2].error == ("not started within the call's 0s (FETCH_MANY_DEADLINE_S): 2 other pages of "
                            "doi.org/10.1056 came first, read one at a time; fetch it again")


def _replacing(monkeypatch, fail, slow=()):
    """fetch_many's reads by a stand-in that fails the urls in `fail` and
    takes 0.4 s for those in `slow`; the order the reads started in."""
    started = []

    async def fake_fetch(rt_, url, *a, **kw):
        started.append(url)
        await asyncio.sleep(0.4 if url in slow else 0.01)
        if url in fail:
            return FetchReply(url=url, error="http 404", chars_total=0, offset=0, chars_returned=0, truncated=False)
        return FetchReply(url=url, text=f"text of {url}", chars_total=20, offset=0, chars_returned=20,
                          truncated=False)

    monkeypatch.setattr(fetch_mod, "fetch", fake_fetch)
    return started


def test_fetch_many_reads_a_replacement_in_the_slot_a_failed_page_freed(monkeypatch):
    started = _replacing(monkeypatch, {"https://a.example/1", "https://c.example/spare1"})
    asked = []

    def replace(request, page):
        asked.append((request.url, page.error))
        spare = {"https://a.example/1": "https://c.example/spare1", "https://c.example/spare1": "https://d.example/spare2"}
        url = spare.get(request.url)
        return _many([url])[0] if url else None

    rt = SimpleNamespace(config=config())
    reqs = _many(["https://a.example/1", "https://b.example/2", "https://e.example/3"])
    out = asyncio.run(fetch_mod.fetch_many(rt, reqs, concurrency=1, replace=replace))
    # one slot: each replacement takes the slot its failed page freed, before the pages still waiting
    assert started == ["https://a.example/1", "https://c.example/spare1", "https://d.example/spare2",
                       "https://b.example/2", "https://e.example/3"]
    # asked about every page as it comes back: the caller decides which one gives its place (research's doubles)
    assert asked == [("https://a.example/1", "http 404"), ("https://c.example/spare1", "http 404"),
                     ("https://d.example/spare2", ""), ("https://b.example/2", ""), ("https://e.example/3", "")]
    # the requests' pages first, then the replacements
    assert [r.url for r in out] == ["https://a.example/1", "https://b.example/2", "https://e.example/3",
                                    "https://c.example/spare1", "https://d.example/spare2"]
    assert out[0].error == "http 404" and out[4].text == "text of https://d.example/spare2"


def test_fetch_many_gives_the_replacements_in_the_order_replace_named_them(monkeypatch):
    # a's spare waits for b.example, still being read, and c's starts first: in the order they started, research
    # had to pair them with what they replace by address (2026-11-28)
    started, delays = [], {"https://c.example/3": 0.05, "https://b.example/2": 0.3}

    async def fake_fetch(rt_, url, *a, **kw):
        started.append(url)
        await asyncio.sleep(delays.get(url, 0.01))
        if url in ("https://a.example/1", "https://c.example/3"):
            return FetchReply(url=url, error="http 404", chars_total=0, offset=0, chars_returned=0, truncated=False)
        return FetchReply(url=url, text=f"text of {url}", chars_total=20, offset=0, chars_returned=20, truncated=False)

    def replace(request, page):
        url = {"https://a.example/1": "https://b.example/spare", "https://c.example/3": "https://d.example/spare"}
        return _many([url[request.url]])[0] if request.url in url else None

    monkeypatch.setattr(fetch_mod, "fetch", fake_fetch)
    rt = SimpleNamespace(config=config())
    out = asyncio.run(fetch_mod.fetch_many(rt, _many(["https://a.example/1", "https://b.example/2",
                                                      "https://c.example/3"]), replace=replace))
    assert started == ["https://a.example/1", "https://b.example/2", "https://c.example/3", "https://d.example/spare",
                       "https://b.example/spare"]
    assert [(r.url, r.text) for r in out[3:]] == [("https://b.example/spare", "text of https://b.example/spare"),
                                                  ("https://d.example/spare", "text of https://d.example/spare")]


def test_fetch_many_replacements_keep_the_queue_and_the_deadline(monkeypatch):
    started = _replacing(monkeypatch, {"https://a.example/1"}, slow={"https://b.example/2"})

    def replace(request, page):
        return _many(["https://b.example/spare"])[0]

    rt = SimpleNamespace(config=config(FETCH_MANY_DEADLINE_S=0.25))
    out = asyncio.run(fetch_mod.fetch_many(rt, _many(["https://a.example/1", "https://b.example/2"]),
                                           replace=replace))
    # b.example is being read when a's page fails: its spare waits for it, and the call ends first
    assert started == ["https://a.example/1", "https://b.example/2"]
    assert [r.url for r in out] == ["https://a.example/1", "https://b.example/2", "https://b.example/spare"]
    assert out[1].error.startswith("not finished within the call's 0s")
    assert out[2].error.startswith("not started within the call's 0s (FETCH_MANY_DEADLINE_S): 1 other pages of "
                                   "b.example came first")


def test_fetch_many_picks_a_pages_passages_while_another_still_loads(monkeypatch):
    # an erdafitinib research call (2026-11-28): 8 pages were in at 29.4 s, a
    # doi.org page's rescues ran to the call's deadline, and the passages of
    # all 8 were picked after it: "focus not applied"
    text = f"\n{'-' * 590}\n".join(("Erdafitinib, the trial and its sites.", "The response rate was 40 percent."))

    async def fake_fetch(rt_, url, *a, **kw):
        if "slow" in url:
            await asyncio.sleep(5)
        return FetchReply(url=url, text=text, chars_total=len(text), offset=0, chars_returned=len(text),
                          truncated=False)

    monkeypatch.setattr(fetch_mod, "fetch", fake_fetch)
    rt = SimpleNamespace(config=config(FETCH_MANY_DEADLINE_S=0.3))
    reqs = _many(["https://fast.example/", "https://slow.example/"], max_chars=300, focus="response rate")
    out = asyncio.run(fetch_mod.fetch_many(rt, reqs))
    assert out[0].text == f"[at {text.index('The response')}] The response rate was 40 percent."
    assert not any(n.startswith("focus not applied") for n in out[0].notes)
    assert out[1].error.startswith("not finished within")


def test_fetch_many_without_replace_or_with_a_broken_one_reads_only_the_requests(monkeypatch):
    started = _replacing(monkeypatch, {"https://a.example/1"})

    def broken(request, page):
        raise RuntimeError("a bug in the caller")

    rt = SimpleNamespace(config=config())
    for replace in (None, broken):
        started.clear()
        out = asyncio.run(fetch_mod.fetch_many(rt, _many(["https://a.example/1", "https://b.example/2"]),
                                               replace=replace))
        assert sorted(started) == ["https://a.example/1", "https://b.example/2"]
        assert [r.url for r in out] == ["https://a.example/1", "https://b.example/2"] and out[0].error == "http 404"


def test_shares_water_fill():
    assert fetch_mod._shares([100, 5000, 12000, 12000], 20000, 400) == [100, 5000, 7450, 7450]
    # the floor holds even when the budget runs out
    assert fetch_mod._shares([5000] * 3, 600, 400) == [400, 400, 400]
    assert fetch_mod._shares([50, 5000], 600, 400) == [50, 550]
    # a page a little over the even share is made whole by the long ones
    assert fetch_mod._shares([2095, 20000, 20000], 6000, 400) == [2095, 1952, 1953]
    # but not when that would cost the long ones more than a fifth of theirs
    assert fetch_mod._shares([2900, 3000], 4000, 400) == [2000, 2000]


def test_via_names_only_another_page():
    body = html_page(ARTICLE)
    asked = "https://ja.wikipedia.org/wiki/検索エンジン"
    final = "https://ja.wikipedia.org/wiki/%E6%A4%9C%E7%B4%A2%E3%82%A8%E3%83%B3%E3%82%B8%E3%83%B3"
    assert fetch_mod._document(asked, final, 200, "text/html", body, "", False).via == ""
    assert fetch_mod._document("https://e.org", "https://e.org/", 200, "text/html", body, "", False).via == ""
    assert fetch_mod._document("https://e.org/a", "https://e.org/b", 200, "text/html", body, "", False).via == "https://e.org/b"


# -- blocks the extractor glued ------------------------------------------------------------

def test_unglue_puts_glued_blocks_back_on_their_lines():
    visible = "Andrej Karpathy\n·\nNov 11, 2017\nSoftware 2.0\nI sometimes see people\nMost watched\n1\nWatch: Flock"
    article = "Andrej Karpathy·Nov 11, 2017Software 2.0I sometimes see people\nMost watched1Watch: Flock"
    assert fetch_mod._unglue(article, visible) == ("Andrej Karpathy\n· Nov 11, 2017\nSoftware 2.0\nI sometimes see people\n"
                                                    "Most watched\n1 Watch: Flock")


def test_unglue_leaves_whole_text_and_bare_numbers_alone():
    text = "JavaScript sets the HttpOnly flag.\nSee also SameSite."
    assert fetch_mod._unglue(text, text) == text
    # digits meeting digits are too common to split ("195195" claps, a year)
    assert fetch_mod._unglue("a 2024 2025 b", "2024\n2025") == "a 2024 2025 b"
    assert fetch_mod._unglue("x 195195 y", "195\n195") == "x 195195 y"


# -- author --------------------------------------------------------------------------------

def test_author_must_be_backed_by_the_page():
    wiki = '<div class="navbox authority-control"><span>Authority control databases</span></div>'
    assert fetch_mod._backed_author("Authority control databases", wiki) == ""
    assert fetch_mod._backed_author("Jane Roe", '<meta name="author" content="Jane Roe">') == "Jane Roe"
    assert fetch_mod._backed_author("Jane Roe", '<div class="post-byline">By <b>Jane Roe</b></div>') == "Jane Roe"
    assert fetch_mod._backed_author("John Doe", '<script type="application/ld+json">{"author": {"name": "John Doe"}}</script>') == "John Doe"
    assert fetch_mod._backed_author("", "<p>x</p>") == ""


def test_citation_author_tags_are_kept_verbatim_not_split_by_trafilatura():
    # trafilatura splits "Last, First" on the comma: "Vaswani, Ashish" and
    # "Shazeer, Noam" came back as "Vaswani; Ashish; Shazeer; Noam" (2026-11-28)
    from trafilatura.settings import Document
    html = ('<html><head>'
            '<meta name="citation_author" content="Vaswani, Ashish" />'
            '<meta name="citation_author" content="Shazeer, Noam" />'
            '</head><body><p>' + 'x ' * 500 + '</p></body></html>')
    doc = Document()
    doc.title = "Attention Is All You Need"
    doc.author = "Vaswani; Ashish; Shazeer; Noam"  # trafilatura's split output
    doc.date = doc.sitename = doc.description = None
    meta = fetch_mod._meta(html, doc)
    assert meta["author"] == "Vaswani, Ashish; Shazeer, Noam"


def test_the_embed_of_a_deleted_post_is_a_404():
    rt = rt_with()
    url, embed = "https://t.me/somechannel/12", "https://t.me/somechannel/12?embed=1"
    box = b'<html><body><div class="tgme_widget_message_error" dir="auto">Post not found</div></body></html>'
    serve(rt, {embed: lambda n: Resp(embed, 200, box)})
    site = fetch_mod.sites.match(url)
    attempts, _ = asyncio.run(fetch_mod._attempts(rt, site, url, "en", False))
    page = asyncio.run(next(a for a in attempts if a.label == "telegram embed").run())
    assert (page.status, page.error) == (404, "telegram embed: the post is gone (Post not found)")


FORUMS = Path(__file__).parent / "pages" / "forums"


ONION = "http://" + "a" * 56 + ".onion/page"


def doc(body, ctype="text/html; charset=utf-8", url="https://e.org/a", raw=False, headers=None):
    body = body.encode() if isinstance(body, str) else body
    return fetch_mod._document(url, url, 200, ctype, body, "", raw, headers=headers)


# -- the onion guard ------------------------------------------------------------------

def test_an_onion_address_is_refused_before_anything_sees_it(monkeypatch):
    cache = NullCache()

    async def navigate(*a, **kw):
        raise AssertionError("an onion address went out")

    async def rescue(*a, **kw):
        raise AssertionError("an onion address went to a rescue")

    loads = []

    async def load(url, *a, **kw):
        loads.append(url)
        raise onion.Refusal("tor is starting: bootstrapped 5% (conn); call again in 15 s")

    rt = SimpleNamespace(config=config(TORRENTS_AND_ONION=True), cache=cache, http=SimpleNamespace(navigate=navigate),
                         onion=SimpleNamespace(load=load))
    monkeypatch.setattr(fetch_mod, "_rescue", rescue)
    reply = run(fetch_mod.fetch(rt, ONION))
    # through tor only (onion.Onion.load), the refusal as tor words it
    assert reply.error == "tor is starting: bootstrapped 5% (conn); call again in 15 s"
    assert loads == [ONION]
    assert cache.gets == [] and cache.puts == []
    # switched off (the default), tor is never asked and no other route reads it
    off = SimpleNamespace(**{**vars(rt), "config": config()})
    assert run(fetch_mod.fetch(off, ONION)).error.startswith("refused: onion addresses are switched off")
    assert loads == [ONION] and cache.gets == []
    # a forced route other than direct is refused without asking tor, and an onion host gets http://
    assert run(fetch_mod._forced(rt, ONION, "en", False, "wayback")).error == (
        "refused: an onion address is read through tor only, never by route='wayback': no archive, reader or "
        "browser is shown one; leave route out")
    assert loads == [ONION]
    assert fetch_mod._normalized("a" * 56 + ".onion/x", None, None)[0] == "http://" + "a" * 56 + ".onion/x"
    labels = [lbl for lbl, _ in fetch_mod._rescue_routes(
        SimpleNamespace(config=config(FETCH_RESCUE=list(fetch_mod.RESCUES)), http=net.Http(config(), None, ".")),
        "https://e.org/?u=" + "b" * 56, "en", False, False, Page(url="u", status=403, error="http 403"))]
    assert not {"wayback", "archive.today", "jina reader", "browser"} & set(labels)


# -- archive privacy ------------------------------------------------------------------

def _labels(url, first=None):
    rt = SimpleNamespace(config=config(FETCH_RESCUE=list(fetch_mod.RESCUES), IMPERSONATE_FALLBACKS=[]),
                         http=net.Http(config(), None, "."))
    first = first or Page(url="u", status=403, error="http 403")
    return [label for label, _ in fetch_mod._rescue_routes(rt, url, "en", False, False, first)]


@pytest.mark.parametrize("url", ["http://intranet/x", "https://printer.local/"])
def test_a_local_name_is_never_sent_to_an_archive_or_a_reader(monkeypatch, url):
    assert not {"wayback", "archive.today", "jina reader"} & set(_labels(url))
    assert {"wayback", "archive.today", "jina reader"} <= set(_labels("https://e.org/a"))


def test_the_archive_is_asked_without_the_token_and_jina_not_at_all(monkeypatch):
    url = "https://e.org/a?token=abc&q=1"
    assert "wayback" in _labels(url)
    # jina stands in tried as not asked, and nothing goes to it (security review 2026-12-01)
    rt = rt_with(FETCH_RESCUE=["jina"])
    ((label, make),) = fetch_mod._rescue_routes(rt, url, "en", False, False, Page(url="u", status=403, error="http 403"))
    assert label == "jina reader" and run(make()).error.startswith("not asked: the url carries a login")
    asked = []

    async def load_once(rt_, u, lang, raw, short=False, profile=None, spaced=True, gone=None):
        asked.append(u)
        return Page(url=u, error=fetch_mod._EMPTY_DOC)

    monkeypatch.setattr(fetch_mod, "_load_once", load_once)
    run(fetch_mod._wayback_captures(SimpleNamespace(config=config()), url))
    assert "url=https%3A%2F%2Fe.org%2Fa%3Fq%3D1&" in asked[0] and "token" not in asked[0]


def test_asked_as_drops_logins_fragments_and_secrets_only():
    assert fetch_mod.asked_as("https://u:p@e.org/a?b=1#f") == "https://e.org/a?b=1"
    assert fetch_mod.asked_as("https://e.org/a?B=1&a=2") == "https://e.org/a?B=1&a=2"
    assert fetch_mod.asked_as("https://e.org/a?PHPSESSID=9&x-amz-signature=s&id=3") == "https://e.org/a?id=3"


# -- extraction -------------------------------------------------------------------------

def test_a_xenforo_thread_is_read_post_by_post():
    html = (FORUMS / "xenforo.html").read_text(encoding="utf-8")
    page = doc(html, url="https://forum.example.com/threads/filter-clogs-after-two-weeks.1/")
    assert page.kind == "thread" and not page.error


def test_a_huge_page_is_its_visible_text_without_the_extractor(monkeypatch):
    def bare_extraction(*a, **kw):
        raise AssertionError("the extractor ran on 4.1 million characters")

    monkeypatch.setattr(fetch_mod.trafilatura, "bare_extraction", bare_extraction)
    html = "<html><head><title>Big</title></head><body>" + "<p>a line of a long page</p>" * 146_500 + "</body></html>"
    assert len(html) > 4_100_000
    page = doc(html)
    assert page.title == "Big" and page.text.startswith("a line of a long page")
    assert page.notes == [f"no main text found: this is the page's whole visible text, menus included; {len(html):,} "
                          f"characters of html are too many to look for the main text in"]


def test_a_page_with_thousands_of_links_gets_its_article_not_its_menus():
    # a cap of 5,000 links gave long wikipedia articles (5,300 to 6,800 links) their menus and sidebars as
    # text (2026-11-30)
    links = "".join(f'<li><a href="/wiki/n{i}">Nav {i}</a></li>' for i in range(6000))
    body = "".join(f"<p>The campaign of {i} moved along the river, and the account of it runs on at length "
                   f"with <a href='/wiki/p{i}'>a link</a> in its sentence.</p>" for i in range(300))
    html = (f"<html><head><title>War</title></head><body><nav><ul>{links}</ul></nav>"
            f"<main><article><h1>War</h1>{body}</article></main></body></html>")
    assert html.count("<a ") > 6000
    page = doc(html)
    assert page.notes == [] and page.text.startswith("War\nThe campaign of 0 moved along the river")
    assert "Nav 1" not in page.text


def test_a_page_whose_extractor_runs_away_is_its_visible_text(monkeypatch):
    # 60,000 "reply | quote" paragraphs took 80 s through trafilatura (2026-11-28): the worker is killed at
    # its bound and a new one reads the page's visible text
    started, _ = _watched(monkeypatch)
    monkeypatch.setattr(fetch_mod, "EXTRACT_DEADLINE_S", 6)
    # the worker's article extractor hangs, so the bound is met on any machine: 40,000 real pairs finished
    # under it on a fast ci runner (2026-12-03)
    monkeypatch.setattr(extractworker, "START", extractworker.START.replace(
        "from weltsuche.extractworker", "import time, trafilatura; trafilatura.bare_extraction = lambda *a, **k: "
        "time.sleep(600); from weltsuche.extractworker"))
    pairs = "".join(f'<p><a href="/r/{i}">Reply</a> | <a href="/q/{i}">Quote</a></p>' for i in range(2_000))
    html = f"<html><head><title>Thread</title></head><body>{pairs}</body></html>".encode()

    async def read():
        return await fetch_mod._extracted("https://e.org/t", "https://e.org/t", 200, HTML, html, "", False)

    page = _with_workers(read)
    assert (page.error, page.title, page.kind) == ("", "Thread", "article")
    assert page.text.startswith("Reply | Quote\nReply | Quote")
    assert len(page.notes) == 1 and page.notes[0].startswith(
        "no main text found: this is the page's whole visible text, menus included; the search for the main text "
        "was stopped after")
    assert len(started) == 2 and started[0].proc.returncode not in (0, None)


def test_a_short_post_declared_by_itemprop_keeps_its_body(monkeypatch):
    # trafilatura drops a div under 100 chars with 3+ children when any child link has text;
    # on anond.hatelabo.jp a two-line post inside itemprop="text" was lost (2026-11-28).
    # the declared body is recovered from the itemprop element when the extractor finds nothing.
    orig = fetch_mod.trafilatura.bare_extraction

    def bare_extraction(tree, **kw):
        result = orig(tree, **kw)
        # simulate the extractor dropping the short div's content
        if isinstance(result, fetch_mod.Document):
            result.text = ""
        return result

    monkeypatch.setattr(fetch_mod.trafilatura, "bare_extraction", bare_extraction)
    html = ('<html><head><title>Post</title></head><body>'
            '<article><div itemprop="text">'
            '<h3><a href="/1">&#9632;</a></h3>'
            '<p>First line of the post.</p>'
            '<p>Second line here.</p>'
            '</div></article>'
            '</body></html>')
    page = doc(html)
    assert "First line of the post." in page.text
    assert "Second line here." in page.text
    assert page.notes == ["(body from page metadata)"]


def test_a_page_of_links_is_its_visible_text_and_an_article_stays_one():
    links = "".join(f'<p><a href="/t/{i}">Topic number {i}</a></p>' for i in range(40))
    page = doc(f"<html><head><title>Index</title></head><body><main>{links}</main></body></html>")
    assert page.notes[0].endswith("an index or list page; the links tool lists its links with their addresses")
    words = " ".join(f"word{i % 50}" for i in range(3000))
    article = doc(f"<html><head><title>A</title></head><body><nav><a href='/'>Home</a></nav><article>"
                  f"<p>{words}</p><p>See <a href='/more'>more</a>.</p></article></body></html>")
    assert article.kind == "article" and article.notes == [] and article.text.startswith("word0 word1")


def test_short_lines_whose_words_are_links_stay_and_link_lists_do_not():
    # anond.hatelabo.jp links the words of its posts to keyword pages, and the
    # extractor dropped each short line with two such links as a link farm (2026-11-28)
    def kw(word):
        return f'<a class="keyword" href="/keyword/{word}">{word}</a>'

    lines = (f"<p>何なんだよ{kw('市役所')}。</p><p>昨日も{kw('図書館')}は{kw('満席')}だった。</p>"
             f"<p>{kw('駐輪場')}を増やすより{kw('図書館')}を建てろよ。</p>"
             f"<p>{kw('公園')}を増やせないなら{kw('遊具')}の予算{kw('20')}万に{kw('しろ')}よ。</p>")
    # past 2,500 characters the extractor keeps its own text without asking readability
    filler = "".join(f"<p>{i}日目の記録：朝から並んで待っていたけれど、結局その日も座れる場所はどこにも見つからなかった。</p>"
                     for i in range(1, 61))
    lists = ('<p><a href="/archive">アーカイブ</a> | <a href="/c">カテゴリー</a> | <a href="/keyword">キーワード</a></p>'
             '<p>タグ: <a href="/t/1">図書館</a> <a href="/t/2">公園</a></p>')
    page = doc(f"<html><head><title>T</title></head><body><article><h1>朝の行列</h1>{lines}{filler}{lists}</article>"
               f"</body></html>", url="https://anond.example.com/1")
    assert page.kind == "article" and page.notes == []
    assert [line for line in page.text.split("\n") if "日目の記録" not in line] == [
        "朝の行列", "何なんだよ市役所。", "昨日も図書館は満席だった。", "駐輪場を増やすより図書館を建てろよ。",
        "公園を増やせないなら遊具の予算20万にしろよ。"]


def test_only_a_short_paragraph_of_running_text_has_its_links_unwrapped():
    paragraphs = [
        "<a href='/a'>ab</a> cdefg <a href='/b'>hi</a>",  # 5 letters outside its links, 4 in them
        "<a href='/a'>ab</a> cdef <a href='/b'>gh</a>",  # as many in its links as outside
        f"<a href='/a'>ab</a> {'x' * 53} <a href='/b'>cd</a>",  # 59 characters
        f"<a href='/a'>ab</a> {'x' * 54} <a href='/b'>cd</a>",  # 60: not judged by its links
        "one <a href='/a'>link</a> only",
    ]
    tree = fetch_mod.trafilatura.load_html("<html><body>" + "".join(f"<p>{p}</p>" for p in paragraphs) + "</body></html>")
    fetch_mod._inline_links_unwrapped(tree)
    assert [len(p.findall(".//a")) for p in tree.iter("p")] == [0, 2, 0, 2, 1]
    assert next(tree.iter("p")).text_content() == "ab cdefg hi"


def test_a_byline_whose_links_are_unwrapped_keeps_its_author():
    # the metadata came from the unwrapped tree, whose byline had lost the <a rel="author"> the extractor reads
    body = "".join(f"<p>Paragraph {i} of a plain article about gardening, with enough words to be a body of text.</p>"
                   for i in range(40))
    page = doc(f"<html><head><title>Garden notes</title></head><body><article><h1>Garden notes</h1><p>Written by "
               f"<a rel='author' href='/u/jane'>Jane Doe</a> and <a rel='author' href='/u/joe'>Joe Roe</a> for the "
               f"Daily</p>{body}</article></body></html>")
    assert page.author == "Jane Doe" and page.title == "Garden notes"


def test_a_short_page_that_mentions_javascript_is_its_notice():
    text = "您需要允许该网站执行 JavaScript" + "。" * 99
    assert len(text) == 120
    page = doc(f"<html><body><p>{text}</p></body></html>")
    assert page.error.startswith("no readable text: the page needs javascript ('您需要允许该网站执行 JavaScript")


@pytest.mark.parametrize("words", [5, 48])
def test_a_small_page_that_is_mostly_script_is_built_by_javascript(words):
    script = "<script>" + "var q = 1;" * 445 + "</script>"
    text = " ".join(["quotes"] * words)
    page = doc(f"<html><head><title>Quotes</title>{script}</head><body><p>{text}</p></body></html>")
    assert not page.error and fetch_mod._built_by_js(page)


# -- bodies judged by their bytes ---------------------------------------------------

def test_an_octet_stream_is_read_by_its_first_bytes():
    pdf = make_pdf(["hello pdf"])
    page = doc(pdf, "application/octet-stream")
    assert page.kind == "pdf" and page.text == "hello pdf"
    video = b"\0\0\0\x18ftypmp42" + b"x" * 5000
    assert not fetch_mod._worth("application/octet-stream", "https://e.org/f", video[:4096])
    assert doc(video, "application/octet-stream").error == (
        "a binary file served as application/octet-stream; fetch reads html, text, json, feeds, pdf, office "
        "documents and images (by ocr)")
    assert doc(video, "video/mp4").error == ("not a text document (video/mp4); fetch reads html, text, json, feeds, "
                                             "pdf, office documents and images (by ocr)")
    assert fetch_mod.readable("application/octet-stream") and not fetch_mod.readable("text/event-stream")


def test_an_image_is_downloaded_for_ocr_by_its_type_or_its_bytes():
    # images were refused unread before ocr came (documents report, 2026-11-28)
    png = b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR"
    assert fetch_mod.readable("image/png") and fetch_mod.readable("image/jpeg") and not fetch_mod.readable("video/mp4")
    assert fetch_mod._worth("application/octet-stream", "https://e.org/f", png)
    assert fetch_mod._max_bytes(config(), "image/png") == (32 << 20, "ocr.IMAGE_MAX_BYTES")
    assert fetch_mod._max_bytes(config(), "application/pdf")[1] == "PDF_MAX_BYTES"
    # a cut image cannot be decoded
    page = fetch_mod._document("https://e.org/a.png", "https://e.org/a.png", 200, "image/png", png + b"x" * 100,
                               "cut at 32 mb (ocr.IMAGE_MAX_BYTES)", False)
    assert page.error == ("too large: the image is incomplete (cut at 32 mb (ocr.IMAGE_MAX_BYTES)); a cut one cannot "
                          "be read")


class _NoKorean:
    """ocr's reader, stood in: it reads the page, and its korean recognizer could not be downloaded."""

    def __init__(self):
        self.used, self.missing = {"bundled"}, {"korean": "the korean recognizer (14 mb) downloads on first use; too "
                                                          "little time was left"}

    def read(self, gray, ends):
        return "Bridge repair approved", ""


def test_a_pdf_read_without_a_recognizer_it_needed_is_partial_and_not_cached(monkeypatch):
    # fetch dropped pdftext's `whole`, and such a pdf was cached a day though the next read may come out
    # better (2026-11-28)
    pytest.importorskip("pypdfium2")  # pdftext draws the page for ocr with it
    monkeypatch.setattr(ocr, "unavailable", lambda: "")
    monkeypatch.setattr(ocr, "Reader", _NoKorean)
    text_pdf = make_pdf(["scan"])
    stream = "BT /F1 12 Tf 72 720 Td (scan) Tj ET"
    # the page draws a box and holds no text, as a scan does: the same length keeps the offsets of the xref
    scan = text_pdf.replace(stream.encode(), "0.5 g 72 600 300 100 re f".ljust(len(stream)).encode())
    rt = SimpleNamespace(config=config(), cache=MemCache())
    bodies = {"https://e.org/scan.pdf": scan, "https://e.org/text.pdf": text_pdf}

    async def read(rt_, url, lang, raw):
        return fetch_mod._document(url, url, 200, "application/pdf", bodies[url], "", False)

    monkeypatch.setattr(fetch_mod, "_read", read)
    page = asyncio.run(fetch_mod.fetch(rt, "https://e.org/scan.pdf"))
    assert (page.kind, page.text, page.partial) == ("pdf", "Bridge repair approved", True)
    assert page.notes == ["page 1 read by ocr (pp-ocrv6 small), for want of a usable text layer (no text); ocr can "
                          "misread characters", "the korean recognizer (14 mb) downloads on first use; too little "
                                                "time was left"]
    assert rt.cache.data == {}
    # a pdf read whole is cached
    whole = asyncio.run(fetch_mod.fetch(rt, "https://e.org/text.pdf"))
    assert (whole.text, whole.partial) == ("scan", False) and len(rt.cache.data) == 1


def _pdf_in_process(monkeypatch, body):
    """fetch's reads of `body` as a pdf through _extracted, in the server's process (no worker), one page
    a read: a read that goes on reads its first page whatever the clock."""
    async def answer(*a):
        raise extractworker.NoWorker("none in this test")

    async def read(rt_, url, lang, raw):
        return await fetch_mod._extracted(url, url, 200, "application/pdf", body, "", False)

    monkeypatch.setattr(extractworker, "pool", lambda *a: SimpleNamespace(answer=answer))
    monkeypatch.setattr(fetch_mod, "PDF_DEADLINE_S", 1e-9)
    monkeypatch.setattr(fetch_mod, "_read", read)


def test_a_long_pdf_is_read_on_across_fetches_to_its_last_page(monkeypatch):
    # every fetch read the first 35 s of a long pdf again and was not cached, so offset and focus never
    # reached its back half (a 600-page manual takes 66 s); now each fetch goes on from the pages kept
    _pdf_in_process(monkeypatch, make_pdf(["page zero", "page one", "page two"]))
    rt = SimpleNamespace(config=config(), cache=MemCache())
    url = "https://e.org/manual.pdf"
    first = asyncio.run(fetch_mod.fetch(rt, url))
    assert (first.text, first.partial, first.truncated, first.next_offset) == ("page zero", True, True, 9)
    assert first.notes[0].startswith("pages 1-1 of 3 read so far") and "offset=9" in first.notes[0]
    second = asyncio.run(fetch_mod.fetch(rt, url, offset=first.next_offset))
    assert (second.text, second.next_offset) == ("\n\npage one", 19)
    # a later part's notes are left out, but for the one that says more pages follow
    assert len(second.notes) == 1 and second.notes[0].startswith("pages 1-2 of 3 read so far")
    last = asyncio.run(fetch_mod.fetch(rt, url, offset=second.next_offset))
    assert (last.text, last.partial, last.truncated, last.next_offset) == ("\n\npage two", False, False, None)
    # read whole, the pdf is cached as a page
    again = asyncio.run(fetch_mod.fetch(rt, url))
    assert (again.cached, again.text) == (True, "page zero\n\npage one\n\npage two")


def test_a_focus_on_a_pdf_read_in_part_says_how_far_it_searched(monkeypatch):
    _pdf_in_process(monkeypatch, make_pdf(["intro words here", "the budget table"]))
    rt = SimpleNamespace(config=config(), cache=MemCache())
    url = "https://e.org/report.pdf"
    first = asyncio.run(fetch_mod.fetch(rt, url, focus="budget"))
    assert first.text == "intro words here" and first.next_offset == len("intro words here")
    assert "focus searched the pages read so far; the same fetch again reads on and searches the pages after them" \
        in first.notes
    found = asyncio.run(fetch_mod.fetch(rt, url, focus="budget"))
    assert "the budget table" in found.text and not found.partial


def test_the_extraction_worker_hands_back_the_pages_of_a_pdf_read_in_part(monkeypatch):
    monkeypatch.setattr(fetch_mod, "PDF_DEADLINE_S", 1e-9)
    args = {"url": "https://e.org/a.pdf", "final": "https://e.org/a.pdf", "status": 200,
            "content_type": "application/pdf", "cut": "", "raw": False,
            "pdf_kept": {"pages": ["page zero"], "notes": []}}
    answer = extractworker._answer({"args": args}, make_pdf(["page zero", "page one", "page two"]))
    assert answer["pdf"] == {"pages": ["page zero", "page one"], "notes": [], "total": 3}
    assert answer["page"]["text"] == "page zero\n\npage one" and answer["page"]["partial"]


def test_a_gzipped_feed_is_a_list():
    rss = ('<?xml version="1.0"?><rss version="2.0"><channel><title>F</title>'
           '<item><title>First post</title><link>https://e.org/1</link></item></channel></rss>')
    page = doc(gzip.compress(rss.encode()), "application/x-gzip", url="https://e.org/feed.xml.gz")
    assert page.kind == "list" and page.text == "First post - https://e.org/1"
    assert page.notes == ["a feed: its 1 items, as the feed lists them", "unpacked from gzip"]


def test_a_docx_behind_a_download_address_is_a_document():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("word/document.xml", f"<w:document {W}><w:body><w:p><w:r><w:t>quarterly report</w:t></w:r>"
                                         f"</w:p></w:body></w:document>")
    page = doc(buf.getvalue(), "application/force-download", url="https://e.org/download.php?id=5",
               headers={"content-disposition": 'attachment; filename="r.docx"'})
    assert page.kind == "document" and page.text == "quarterly report"


def _djvu_bundle(*pages):
    """a bundled djvu document (FORM:DJVM) of one page per text in `pages`, each its page's text layer (TXTa)."""
    def chunk(name, data):
        return name + len(data).to_bytes(4, "big") + data + b"\0" * (len(data) & 1)

    def form(kind, body):
        return b"FORM" + (4 + len(body)).to_bytes(4, "big") + kind + body

    layers = [t.encode() for t in pages]
    components = [form(b"DJVU", chunk(b"INFO", bytes(10)) + chunk(b"TXTa", len(t).to_bytes(3, "big") + t + b"\x01"))
                  for t in layers]
    directory = chunk(b"DIRM", b"\x81" + len(components).to_bytes(2, "big") + bytes(4 * len(components)))
    return b"AT&T" + form(b"DJVM", directory + b"".join(components))


def test_a_cut_djvu_keeps_the_pages_before_the_cut():
    # formats reads a djvu up to the page a cut is in, and fetch refused every cut document but a csv (2026-11-28)
    data = _djvu_bundle("The first page of the book.", "The second page, which the download cut.")
    cut = data[:data.rfind(b"TXTa") + 12]
    page = fetch_mod._document("https://e.org/book.djvu", "https://e.org/book.djvu", 200, "image/vnd.djvu", cut,
                               "cut at 32 mb (FETCH_MAX_BYTES)", False)
    assert (page.error, page.kind, page.text) == ("", "document", "## page 1\nThe first page of the book.")
    assert page.notes[:2] == ["the text of the djvu document: its text layer, or ocr of a page's mask where it has none",
                              "cut at 32 mb (FETCH_MAX_BYTES)"]


def test_an_iwork_document_is_not_said_to_hold_markdown_tables():
    # iwork keeps its cells in a form of its own, which formats does not read (2026-11-28)
    sf = 'xmlns:sf="http://developer.apple.com/namespaces/sf"'
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("index.apxl", f'<key:presentation xmlns:key="http://developer.apple.com/namespaces/keynote2" {sf}>'
                                  f"<key:slide-list><key:slide><sf:p>First slide</sf:p></key:slide></key:slide-list>"
                                  f"</key:presentation>")
    page = doc(buf.getvalue(), "application/octet-stream", url="https://e.org/talk.key")
    assert (page.kind, page.text) == ("document", "## slide 1\nFirst slide")
    assert page.notes == ["the text of the pages, numbers or keynote document"]


def test_a_sitemap_lists_its_urls_decoded():
    xml = ('<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
           '<url><loc>https://e.org/a?x=1&amp;y=2</loc><lastmod>2026-01-02</lastmod></url></urlset>')
    page = doc(xml, "application/xml")
    assert page.kind == "list" and page.text == "https://e.org/a?x=1&y=2 (2026-01-02)"
    assert doc(xml, "application/xml", raw=True).text == xml


def test_a_feed_with_html_entities_and_bare_ampersands_lists_every_item():
    rss = ('<?xml version="1.0"?><rss version="2.0"><channel><title>F & co</title>'
           '<item><title>Tea&nbsp;time</title><link>https://e.org/1?a=1&b=2</link></item>'
           '<item><title>Second</title><link>https://e.org/2</link></item>'
           '<item><title>Third\x01</title><link>https://e.org/3</link></item></channel></rss>')
    page = doc(rss, "application/rss+xml")
    assert page.kind == "list" and page.notes == ["a feed: its 3 items, as the feed lists them"]
    assert page.text == "Tea time - https://e.org/1?a=1&b=2\nSecond - https://e.org/2\nThird - https://e.org/3"


def test_a_feed_whose_xml_breaks_says_so_and_keeps_its_text():
    rss = ('<?xml version="1.0"?><rss version="2.0"><channel><item><title>First post</title>'
           '<link>https://e.org/1</link></item><item><title>Broken</titel></item>'
           '<item><title>Third post</title><link>https://e.org/3</link></item></channel></rss>')
    page = doc(rss, "application/rss+xml")
    assert page.kind == "list" and page.text == "First post - https://e.org/1"
    assert page.notes == ["a feed: its 1 items, as the feed lists them",
                          "the xml stops after 1 items: broken xml (mismatched tag: line 1, column 136); "
                          "raw=true shows its source"]
    first = rss.replace("<title>First post</title>", "<title>First post</titel>")
    page = doc(first, "application/rss+xml")
    assert not page.error and page.kind == "article" and "Third post" in page.text
    assert ("the xml stops after 0 items: broken xml (mismatched tag: line 1, column 74); "
            "raw=true shows its source") in page.notes
    # a cut feed's last item is cut, not broken
    cut = fetch_mod._document("https://e.org/f", "https://e.org/f", 200, "application/rss+xml",
                              rss.replace("Broken</titel>", "Second</title>")[:-60].encode(), "cut at 300 bytes", False)
    assert cut.notes == ["a feed: its 2 items, as the feed lists them", "cut at 300 bytes"]


def test_a_sitemap_whose_xml_breaks_says_why_and_a_whole_one_says_nothing():
    head = '<?xml version="1.0"?><urlset><url><loc>https://e.org/a</loc></url>'
    page = doc(head + '<url><loc>https://e.org/b</lco></url></urlset>', "application/xml")
    assert page.text == "https://e.org/a"
    assert page.notes == ["a sitemap: 1 page urls", "the xml stops after 1 urls: broken xml (mismatched tag: line 1, "
                                                    "column 93); raw=true shows its source"]
    # a whole sitemap with a <loc> in a comment was counted as one more url
    page = doc(head + "<!-- <loc>https://e.org/old</loc> --></urlset>", "application/xml")
    assert page.notes == ["a sitemap: 1 page urls"]


def test_a_raw_reply_keeps_the_description():
    # find_projects reads a homepage raw and takes its description
    page = Page(url="u", kind="raw", text="<html>" + "x" * 2000, description="a tool for things")
    assert fetch_mod._reply(page, False, 0, 4_000_000).description == "a tool for things"


def test_big_json_is_shaped_to_the_reply_and_names_a_path():
    body = '{"total": 4000, "items": [' + ",".join(f'{{"id": {i}, "name": "item {i:05d}"}}' for i in range(4000)) + "]}"
    assert len(body) > 120_000
    page = doc(body, "application/json")
    assert page.kind == "json"
    reply = fetch_mod._reply(page, False, 5000, 2000)
    assert reply.offset == 0 and len(reply.text) <= 2000 and reply.text.startswith('{"total":4000,"items":[{"id":0')
    assert any("json_path 'items[0]'" in n for n in reply.notes)
    assert any(n.startswith("offset and focus do not apply to json") for n in reply.notes)


def test_an_html_page_at_a_files_address_says_so():
    page = doc("<html><body><p>" + "Download starting soon, please wait. " * 30 + "</p></body></html>",
               url="https://e.org/files/x.xlsx")
    assert ("the address names a .xlsx file but served an html page in its place, likely a download page; the file "
            "was not read; the links tool lists the page's links, the file's own if it is linked") in page.notes


# -- name lookups -----------------------------------------------------------------------

def test_a_lookup_that_failed_for_now_is_no_dead_site():
    e = DNSError("could not resolve host e.org: [Errno 11002] temporary failure")
    e.__cause__ = socket.gaierror(socket.EAI_AGAIN, "Temporary failure in name resolution")
    said = fetch_mod.network_error(e)
    assert said.startswith("network error, worth a retry later: the site's name could not be looked up for now")
    assert not fetch_mod._dead(Page(url="u", error=said))


# -- reply slices -------------------------------------------------------------------------

def test_a_dense_page_gets_fewer_characters_cut_at_a_paragraph(monkeypatch):
    rt = SimpleNamespace(config=config(), cache=NullCache())
    text = "\n\n".join("这是一个关于中文网页的段落，" * 4 for _ in range(360))
    assert len(text) > 20_000

    async def read(rt_, url, lang, raw):
        return Page(url=url, text=text)

    monkeypatch.setattr(fetch_mod, "_read", read)
    reply = run(fetch_mod.fetch(rt, "https://e.org/zh"))
    # 3,000 tokens of chinese: about 3,000 characters, the token cost of 12,000 english ones
    assert tokens(reply.text) <= 3000 and 2500 < len(reply.text) <= 3100
    assert text[reply.next_offset - 2:reply.next_offset] == "\n\n"


def test_a_later_part_carries_only_its_cut_note():
    page = Page(url="u", text="word " * 4000, notes=["read through a reader"], tried=["direct: http 403"],
                description="a page")
    reply = fetch_mod._reply(page, False, 5000, 1000)
    assert reply.notes == ["cut at max_chars 1000: 5000-6000 of 20000 characters; offset=6000 reads on"]
    assert reply.tried == [] and reply.description == ""
    first = fetch_mod._reply(page, False, 0, 1000)
    assert first.tried == ["direct: http 403"] and first.description == ""
    short = fetch_mod._reply(page.model_copy(update={"text": "word " * 10}), False, 0, 1000)
    assert short.description == "a page"


def test_a_focus_every_passage_mentions_returns_the_page_from_its_start():
    text = "rust is fast\n" * 10
    piece, truncated, note = fetch_mod._focus(text, "rust", 10_000)
    assert piece is None and not truncated
    assert note == "focus 'rust': every part of the page mentions it; the page follows from its start"


def test_lang_and_scheme_are_normalized():
    assert fetch_mod._normalized("https://e.org/", "e\nn", None)[1] == "en"
    assert fetch_mod._normalized("https://e.org/", "chinese", None)[1] == "zh"
    assert fetch_mod._normalized("example.com:8080/a", None, None)[0] == "https://example.com:8080/a"
    assert fetch_mod._normalized("//example.com/x", None, None)[0] == "https://example.com/x"
    assert fetch_mod._normalized("localhost:3000/", None, None)[0] == "http://localhost:3000/"


# -- focus ranking -----------------------------------------------------------------------

def _focused_on(focus, max_chars, *blocks):
    """the passages _focus picks from a page of `blocks`: a line of 590
    dashes between two of them keeps each a passage of its own."""
    piece, _, _ = fetch_mod._focus(f"\n{'-' * 590}\n".join(blocks), focus, max_chars)
    return piece


_DIN = ("[18] FINK, C ; NAJAR, I ; HARNDORF, H: Einfluss der Düsengeometrie auf Einspritzsprays "
        "mittelschnelllaufender Dieselmotoren. Universität Musterstadt, 2012\n"
        "[19] FINK, CHRISTIAN: Experimentelle Analyse mittelschnelllaufender Schiffsdieselmotoren, Universität "
        "Musterstadt, Dissertation, 2011")
_SURNAMES = ("7. Corman, Müller, Costabel, Timm, et al. Assays for laboratory confirmation of novel human "
             "coronavirus infections. Euro Surveill. 2012;17(49):20334.\n"
             "8. Drosten, Günther, Preiser, van der Werf, et al. Identification of a novel coronavirus. N Engl J "
             "Med. 2003;348(20):1967-76.")
_VANCOUVER = ("1. Corman VM, Müller MA, Costabel U, et al. Assays for laboratory confirmation. Euro Surveill. "
              "2012;17(49):20334.\n"
              "2. Drosten C, Günther S, Preiser W, et al. Identification of a novel coronavirus. N Engl J Med. "
              "2003;348:1967-76.")
_INITIALS = ("1. Corman, V. M. & Drosten, C. Assays for laboratory confirmation. Euro Surveill. 17, 20334 (2012).\n"
             "2. Drosten, C., Günther, S. & Preiser, W. Identification of a novel coronavirus. N. Engl. J. Med. 348, "
             "1967 (2003).")
_NOZZLES = ("Dissertation Universität Musterstadt Spritzlochgeometrie Konizität Dieselmotor",
            "Die Spritzlochgeometrie variiert die Konizität; die Kammer erreicht 850 K und 14,2 kg/m³.")
_PRIMERS = ("Corman Drosten Euro Surveill primer probe",
            "E gene: primer ACAGGTACGTTAATAGTTAATAGCGT and probe ACACTAGCCATCCTTACTGCGCTTCG, 400 nm per reaction.")
_APA = ("Corman, V. M., Landt, O., & Drosten, C. (2020). Detection of 2019 novel coronavirus by real-time RT-PCR. "
        "Euro Surveillance, 25(3), 2000045.\n"
        "Drosten, C., Günther, S., & Preiser, W. (2003). Identification of a novel coronavirus. New England Journal "
        "of Medicine, 348(20), 1967-1976.")
_PARENS = ("(1) Corman VM, Müller MA, Costabel U, et al. Assays for laboratory confirmation. Euro Surveill. "
           "2012;17(49):20334.\n"
           "(2) Drosten C, Günther S, Preiser W, et al. Identification of a novel coronavirus. N Engl J Med. "
           "2003;348:1967-76.")
_IEEE = ("[1] V. M. Corman, O. Landt, and C. Drosten, “Detection of 2019 novel coronavirus by real-time RT-PCR,” "
         "Euro Surveill., vol. 25, no. 3, 2020.\n"
         "[2] C. Drosten, S. Günther, and W. Preiser, “Identification of a novel coronavirus,” N. Engl. J. Med., "
         "vol. 348, pp. 1967-1976, 2003.")
# a pdf's entries, their year on the next line (eurosurveillance's 2000045 pdf, 2026-11-28)
_WRAPPED = ("1. Corman VM, Müller MA, Costabel U. Assays for laboratory confirmation of novel human\n"
            "coronavirus infections. Euro Surveill. 2012;17(49):20334.\n"
            "2. Drosten C, Günther S, Preiser W. Identification of a novel coronavirus in patients\n"
            "with severe acute respiratory syndrome. N Engl J Med. 2003;348:1967-76.")
# an html page's list as the extractor writes it (nature's sdata.2016.35, 2026-11-28)
_ITEMS = ("- Corman, V. M. et al. Detection of 2019 novel coronavirus by real-time RT-PCR. Euro Surveill. 25, "
          "2000045 (2020).\n"
          "- Drosten, C. et al. Identification of a novel coronavirus in patients with severe acute respiratory "
          "syndrome. N. Engl. J. Med. 348, 1967–1976 (2003).")
# mla: the given names in full, an article's title in quotes, its year after a comma
_MLA = ("Corman, Victor M., et al. “Detection of 2019 Novel Coronavirus by Real-Time RT-PCR.” Eurosurveillance, vol. "
        "25, no. 3, 2020, p. 2000045.\n"
        "Drosten, Christian, and Stephan Günther. “Identification of a Novel Coronavirus in Patients with Severe Acute "
        "Respiratory Syndrome.” New England Journal of Medicine, vol. 348, no. 20, 2003, pp. 1967-76.")
# chicago's author-date entries: the year right after the authors
_CHICAGO = ("Corman, Victor M., Olfert Landt, and Christian Drosten. 2020. Detection of 2019 Novel Coronavirus by "
            "Real-Time RT-PCR. Eurosurveillance 25 (3): 2000045.\n"
            "Drosten, Christian, Stephan Günther, and Wolfgang Preiser. 2003. Identification of a Novel Coronavirus. "
            "New England Journal of Medicine 348 (20): 1967–76.")
# harvard as reference managers write it: initials, the year after a comma
_HARVARD = ("Corman, V.M., Landt, O. and Drosten, C., 2020. Detection of 2019 novel coronavirus by real-time RT-PCR. "
            "Eurosurveillance, 25(3), p.2000045.\n"
            "Drosten, C., Günther, S. and Preiser, W., 2003. Identification of a novel coronavirus in patients with "
            "severe acute respiratory syndrome. New England Journal of Medicine, 348(20), pp.1967-1976.")
_RU_PRIMERS = ("Корман Дростен коронавирус праймер", "Праймер гена E: ACAGGTACGTTAATAGTTAATAGCGT, 400 нМ на реакцию.")
_GOST = ("1. Корман В. М., Дростен К. Диагностика коронавируса методом ПЦР // Евро Сурвейл. — 2020. — Т. 25, № 3.\n"
         "2. Дростен К., Гюнтер С. Новый коронавирус человека // Медицина. — 2003. — Т. 348. — С. 1967–1976.")
_ZH_PRIMERS = ("冠状病毒 核酸检测 引物", "E基因的引物为ACAGGTACGTTAATAGTTAATAGCGT，每个反应400 nM。")
# cjk entries are short: three of them, so that the list does not fit next to the answer
_GBT = ("[1] 王明, 李华. 新型冠状病毒核酸检测方法[J]. 中华检验医学杂志, 2020, 43(3): 201-205.\n"
        "[2] 张伟, 刘洋. 冠状病毒引物设计与核酸检测[J]. 病毒学报, 2019, 35(2): 101-108.\n"
        "[3] 陈静, 赵磊. 实时荧光定量PCR检测冠状病毒的引物评价[J]. 中国病毒病杂志, 2021, 11(4): 250-256.")
_JA_PRIMERS = ("コロナウイルス PCR 検査 プライマー", "Eプライマーの配列はACAGGTACGTTAATAGTTAATAGCGTである。")
_JA = ("1) 山田太郎, 鈴木一郎: 新型コロナウイルスのPCR検査法. 臨床検査, 64, 120-125 (2020).\n"
       "2) 佐藤花子, 田中次郎, 他: コロナウイルス検査のプライマー設計. ウイルス, 70, 33-40 (2019).\n"
       "3) 高橋健, 伊藤真理: リアルタイムPCRによるコロナウイルス検査の精度. 感染症誌, 95, 10-18 (2021).")
_KO_PRIMERS = ("코로나바이러스 PCR 검사 프라이머", "E 유전자 프라이머 서열은 ACAGGTACGTTAATAGTTAATAGCGT이다.")
_KO = ("홍길동, 김철수 (2020). 코로나바이러스 PCR 검사. 대한임상검사학회지, 52(1), 1-8.\n"
       "이영희, 박민수 (2019). 코로나바이러스 검사 프라이머 설계. 바이러스학회지, 49(2), 33-40.\n"
       "최지훈, 정수빈 (2021). 실시간 PCR을 이용한 코로나바이러스 검사의 정확도. 감염학회지, 53(4), 250-258.")


@pytest.mark.parametrize("focus, answer, references", [
    (*_NOZZLES, _DIN), (*_PRIMERS, _SURNAMES), (*_PRIMERS, _VANCOUVER), (*_PRIMERS, _INITIALS),
    (*_PRIMERS, _APA), (*_PRIMERS, _PARENS), (*_PRIMERS, _IEEE), (*_PRIMERS, _WRAPPED), (*_PRIMERS, _ITEMS),
    (*_RU_PRIMERS, _GOST), (*_ZH_PRIMERS, _GBT), (*_JA_PRIMERS, _JA), (*_KO_PRIMERS, _KO), (*_PRIMERS, _MLA),
    (*_PRIMERS, _CHICAGO), (*_PRIMERS, _HARVARD),
], ids=["din", "surnames", "vancouver", "initials", "apa", "parens", "ieee", "wrapped-year", "list-items", "gost",
        "gb-t-7714", "japanese", "korean-apa", "mla", "chicago", "harvard"])
def test_focus_ranks_a_reference_list_after_the_passage_that_answers(focus, answer, references):
    # evals science-de-rostock-nozzle-geometry-dissertation and
    # science-corman-drosten-egene-primers: the bibliography named more words
    # of the query (authors, university, title) than the passage with the numbers
    assert _focused_on(focus, 200, answer, references) == f"[at 0] {answer}"


@pytest.mark.parametrize("focus, block", [
    ("samples centrifuge pellet", "1. First, collect the samples on ice.\n2. Second, centrifuge them for 10 min.\n"
                                  "3. Finally, wash the pellet twice."),
    ("click restart update", "1. Next, click Settings.\n2. Then, restart the computer.\n3. Finally, install the update."),
    ("jupiter saturn uranus", "1. Jupiter, 69,911 km, Ganymede\n2. Saturn, 58,232 km, Titan\n"
                              "3. Uranus, 25,362 km, Titania"),
    ("verstappen norris leclerc", "1. Verstappen, Red Bull, 1:32.608\n2. Norris, McLaren, +2.3 s\n"
                                  "3. Leclerc, Ferrari, +4.1 s"),
    ("alpha beta gamma", "1. Alpha, QX: 1,000 people\n2. Beta, QY: 2,000 people\n3. Gamma, QZ: 3,000 people"),
    ("水星 金星 木星 大きさ", "1. 水星、金星、火星の大きさ\n2. 木星、土星、天王星の大きさ"),
    ("samples pellet data", "(1) First, the samples were collected in 2019.\n(2) Second, the pellet was washed in "
                            "2020.\n(3) Finally, the data were analysed in 2021."),
    ("verstappen norris leclerc", "- Verstappen, Red Bull, 1:32.608\n- Norris, McLaren, +2.3 s\n"
                                  "- Leclerc, Ferrari, +4.1 s"),
    ("lincoln washington president", "1. A. Lincoln, president from 1861\n2. G. Washington, president from 1789"),
    ("смирнов кузнецова попов", "1. Смирнов А. А. — директор школы с 2019 года\n2. Кузнецова Б. Б. — завуч с 2020 "
                                "года\n3. Попов В. В. — учитель с 2021 года"),
    ("москва петербург новосибирск", "1. Москва, 12,6 млн жителей (2021)\n2. Санкт-Петербург, 5,6 млн жителей (2021)"
                                     "\n3. Новосибирск, 1,6 млн жителей (2021)"),
    ("東京都 大阪府 人口", "1) 東京都：人口1,400万人（2020）\n2) 大阪府：人口880万人（2020）"),
    ("令和元年 平成30年 国民健康", "令和元年（2019年）国民健康・栄養調査\n平成30年（2018年）国民健康・栄養調査"),
    ("東京 パリ ロンドン 北京", "1. 東京（2020）、パリ（2024）\n2. ロンドン（2012）、北京（2008）"),
    # a name, a comma and a word, then a year, as mla, chicago and harvard entries open
    ("springfield peoria joliet", "Springfield, Illinois. Founded in 1821, 114,394 people in 2020.\nPeoria, Illinois. "
                                  "Founded in 1691, 113,150 people in 2020.\nJoliet, Illinois. Founded in 1834, "
                                  "150,362 people in 2020."),
    ("darwin curie newton", "Darwin, Charles, naturalist, 1809–1882.\nCurie, Marie, physicist, 1867–1934.\nNewton, "
                            "Isaac, mathematician, 1643–1727."),
    ("smith jones brown", "Smith, J. Joined the lab in 2019. Works on sensors.\nJones, K. Joined the lab in 2020. "
                          "Works on optics.\nBrown, L. Joined the lab in 2021. Works on lasers."),
], ids=["prose", "steps", "table", "results", "places", "cjk", "parens", "list-items", "people", "staff", "cities",
        "prefectures", "eras", "hosts", "towns", "lives", "lab"])
def test_focus_keeps_numbered_lists_that_cite_nothing_in_their_rank(focus, block):
    # most lines open with a number, a capitalized word and a comma, as a
    # reference does: taken for one, the list came after a passage with one
    # word of the focus
    weaker = f"{focus.split()[0]} {'-' * 300}"
    assert _focused_on(focus, 200, block, weaker) == f"[at 0] {block}"


def test_focus_counts_a_word_joined_by_underscores_whole():
    # eval science-corman-drosten-egene-primers: query_tokens keeps only
    # "sarbeco" of E_Sarbeco_F, which every mention of the assay has
    prose = "The primer set of the Sarbeco assay was checked against all published genomes."
    table = ("E gene E_Sarbeco_F ACAGGTACGTTAATAGTTAATAGCGT Use 400 nm per reaction\n"
             "E gene E_Sarbeco_R ATATTGCAGCAGTACGCACACA Use 400 nm per reaction")
    assert _focused_on("E_Sarbeco_F E_Sarbeco_R primer", 200, prose, table) == f"[at 670] {table}"
    assert fetch_mod._identifiers("E_Sarbeco_F, _ and __init__ max_chars") == {"e_sarbeco_f", "__init__", "max_chars"}


def test_focus_ranks_passages_with_as_many_words_by_page_order():
    # eval science-ja-salt-intake-2019-mhlw: a figure's table that repeats the
    # focus words outranked, on the sum of mentions, the passage with the
    # average asked for, which then did not fit
    method = "Salt intake survey: how salt and the average were measured."
    answer = "The average salt intake was 10.1 g a day."
    table = " | ".join(["salt intake average"] * 6)
    blocks = (method, answer, table)
    text = f"\n{'-' * 590}\n".join(blocks)
    pieces = [f"[at {text.index(b)}] {b}" for b in blocks]
    room = len(pieces[0]) + 2 + len(pieces[1])
    assert len(pieces[2]) > len(pieces[1])
    piece, truncated, _ = fetch_mod._focus(text, "salt intake average", room)
    assert piece == f"{pieces[0]}\n\n{pieces[1]}" and truncated


def test_focus_leaves_out_passages_naming_one_word_once_enough_name_more():
    strong = [f"Spark plug {k}: set the gap to 0.7 mm." for k in range(3)]
    weak = ["Fuel: unplug the hose first.", "Battery: mind the gap between the cells.", "Plug the charger in."]
    blocks = [weak[0], strong[0], weak[1], strong[1], strong[2], weak[2]]
    text = f"\n{'-' * 590}\n".join(blocks)
    piece, truncated, note = fetch_mod._focus(text, "spark plug gap", 5000)
    assert piece == "\n\n".join(f"[at {text.index(b)}] {b}" for b in strong) and truncated
    assert note.startswith("focus 'spark plug gap': 3 of the 6 passages that mention it (3 that name only one of "
                           "its words left out);")
    # with two passages naming more, the ones naming a single word still fill the room
    piece, _, _ = fetch_mod._focus(f"\n{'-' * 590}\n".join(blocks[:4]), "spark plug gap", 5000)
    assert weak[1] in piece


# a page whose title carries all of its query but "python" (TODO, research's refocus)
_PY_TITLE = "Python, the language: " + " ".join(["its history, its people and its community."] * 5)
_PY_ANSWER = "In Python, read the file line by line with a for loop over the open file."
_PY_ELSE = "Read each line of the file with readline(): the file is read one line at a time."
_PY_PAGE = f"\n{'-' * 590}\n".join((_PY_TITLE, _PY_ANSWER, _PY_ELSE))
_PY_PIECES = [f"[at {_PY_PAGE.index(b)}] {b}" for b in (_PY_TITLE, _PY_ANSWER, _PY_ELSE)]


def test_focus_then_ranks_by_its_words_after_the_focus():
    title, answer, other = _PY_PIECES
    # by "python" alone the first passage that names it comes first
    assert fetch_mod._focus(_PY_PAGE, "python", len(title))[0] == title
    # by the words of `then` next, the answer comes first, and the passage that names no word of the
    # focus fills the room left
    piece, truncated, note = fetch_mod._focus(_PY_PAGE, "python", len(title), then="read file line python")
    assert piece == f"{answer}\n\n{other}" and truncated
    assert note.startswith("focus 'python' (then 'read file line python'): 2 of the 3 passages that mention it;")
    # ... after every passage that names one, though it names more words of `then` than the title
    room = len(title) + 2 + len(answer)
    assert fetch_mod._focus(_PY_PAGE, "python", room, then="read file line python")[0] == f"{title}\n\n{answer}"
    assert fetch_mod._focus(_PY_PAGE, "golang", 500, then="kotlin")[2] == (
        "focus: no passage mentions 'golang' (then 'kotlin'); the page follows as without focus")


def test_fetch_and_fetch_many_pass_focus_then_on_the_page_read_once(monkeypatch):
    rt = SimpleNamespace(config=config(), cache=MemCache())
    title, answer, other = _PY_PIECES
    reads = []

    async def read(rt_, url, lang, raw):
        reads.append(url)
        return Page(url=url, text=_PY_PAGE)

    monkeypatch.setattr(fetch_mod, "_read", read)
    plain = asyncio.run(fetch_mod.fetch(rt, "https://e.org/q", max_chars=len(title), focus="python"))
    then = asyncio.run(fetch_mod.fetch(rt, "https://e.org/q", max_chars=len(title), focus="python",
                                       focus_then="read file line"))
    assert plain.text == title and then.text == f"{answer}\n\n{other}"
    assert any(n.startswith("focus 'python' (then 'read file line'): ") for n in then.notes)
    # the page is cached before any focus applies: the second fetch was no read
    assert reads == ["https://e.org/q"] and then.cached
    reqs = _many(["https://e.org/q"], max_chars=len(title), focus="python")
    reqs[0].focus_then = "read file line"
    assert asyncio.run(fetch_mod.fetch_many(rt, reqs))[0].text == f"{answer}\n\n{other}"


def test_focus_takes_no_passage_from_the_ranges_shown():
    # research's lead of a thread is in the reply already: its opening post
    blocks = ("the post: the pump hums at night", "a reply: the pump hums", "a reply on the pump")
    text = f"\n{'-' * 590}\n".join(blocks)
    piece, truncated, note = fetch_mod._focus(text, "pump", 10_000, shown=[(0, len(blocks[0]))])
    assert piece == "\n\n".join(f"[at {text.index(b)}] {b}" for b in blocks[1:]) and not truncated
    assert note.startswith("focus 'pump': 2 of the 2 passages that mention it;")
    # past a range that ends inside a line the passages start where it ends, and they come as passages when
    # every one mentions the focus: from the page's start they would repeat the range
    assert fetch_mod._focus("pump one, pump two\npump three\n", "pump", 10_000, shown=[(0, 9)])[0] == (
        "[at 9] pump two\npump three")
    assert fetch_mod._focus("pump one, pump two\npump three\n", "pump", 10_000, shown=[(9, 19)])[0] == (
        "[at 0] pump one,\n\n[at 19] pump three")


def test_fetch_passes_the_ranges_shown_on_to_its_focus(monkeypatch):
    rt = SimpleNamespace(config=config(), cache=MemCache())
    _, answer, _ = _PY_PIECES

    async def read(rt_, url, lang, raw):
        return Page(url=url, text=_PY_PAGE)

    monkeypatch.setattr(fetch_mod, "_read", read)
    reply = asyncio.run(fetch_mod.fetch(rt, "https://e.org/q", focus="python", focus_shown=[(0, len(_PY_TITLE))]))
    assert reply.text == answer and reply.chars_total == len(_PY_PAGE)


# -- the extraction worker ---------------------------------------------------------------------

HTML = "text/html; charset=utf-8"


def _with_workers(make):
    """make() run on a loop of its own, whose worker processes are ended after it."""
    async def go():
        try:
            return await make()
        finally:
            await extractworker.pool(fetch_mod.EXTRACT_WORKERS, fetch_mod.EXTRACT_IDLE_S,
                                     fetch_mod.EXTRACT_START_S).close()
    return asyncio.run(go())


def _watched(monkeypatch):
    """(the workers started, the urls they were asked to read)."""
    started, asked = [], []
    start, send = extractworker._Worker.start.__func__, extractworker._Worker.send

    async def watched_start(cls):
        started.append(await start(cls))
        return started[-1]

    async def watched_send(self, job, body):
        asked.append(job["args"]["url"])
        return await send(self, job, body)

    monkeypatch.setattr(extractworker._Worker, "start", classmethod(watched_start))
    monkeypatch.setattr(extractworker._Worker, "send", watched_send)
    return started, asked


def test_a_big_page_and_a_pdf_are_read_in_a_worker_process_as_in_the_server(monkeypatch):
    started, asked = _watched(monkeypatch)
    big = html_page(ARTICLE + " lorem" * 12_000)
    assert len(big) > fetch_mod.EXTRACT_THREAD_BYTES
    spilled = tempfile.SpooledTemporaryFile(1000)  # noqa: SIM115 - the code under test closes it, as checked below
    spilled.write(make_pdf(["hello pdf"]))

    async def read():
        return [await fetch_mod._extracted("https://e.org/a", "https://e.org/a", 200, HTML, big, "", False),
                await fetch_mod._extracted("https://e.org/b.pdf", "https://e.org/b.pdf", 200, "application/pdf",
                                           spilled, "", False),
                await fetch_mod._extracted("https://e.org/c", "https://e.org/c", 200, HTML, html_page(ARTICLE), "",
                                           False)]

    page, pdf, small = _with_workers(read)
    assert page == fetch_mod._document("https://e.org/a", "https://e.org/a", 200, HTML, big, "", False)
    assert pdf.kind == "pdf" and pdf.text == "hello pdf" and spilled.closed
    # the small page was read in a thread; one worker read the others, and has ended
    assert small.text.startswith("Serde") and asked == ["https://e.org/a", "https://e.org/b.pdf"]
    assert len(started) == 1 and not started[0].alive


@pytest.mark.parametrize("content_type", ["application/pdf", "Application/X-PDF; name=a.pdf"])
def test_a_small_pdf_without_its_header_at_byte_0_is_read_in_a_worker_process(monkeypatch, content_type):
    # _document reads anything served as a pdf, and pypdf a pdf whose %PDF- comes after a newline, but the route
    # looked for %PDF- at byte 0: such a pdf was read in the server's thread, 6.15 s past a 5 s deadline for a
    # page of a legacy font (review, 2026-11-29)
    _, asked = _watched(monkeypatch)
    body = b"\n" + make_pdf(["hello pdf"])
    assert len(body) <= fetch_mod.EXTRACT_THREAD_BYTES

    async def read():
        return await fetch_mod._extracted("https://e.org/a", "https://e.org/a", 200, content_type, body, "", False)

    page = _with_workers(read)
    assert (page.kind, page.text, asked) == ("pdf", "hello pdf", ["https://e.org/a"])


def test_an_extraction_past_its_bound_is_stopped_with_its_worker(monkeypatch):
    # in a thread, a pathological page ran on for minutes after fetch gave up on it at 40 s
    started, _ = _watched(monkeypatch)
    monkeypatch.setattr(fetch_mod, "EXTRACT_DEADLINE_S", 1)
    slow = make_pdf([f"page {i}" for i in range(6000)])

    async def read():
        page = await fetch_mod._extracted("https://e.org/a.pdf", "https://e.org/a.pdf", 200, "application/pdf", slow,
                                          "", False)
        again = await fetch_mod._extracted("https://e.org/b.pdf", "https://e.org/b.pdf", 200, "application/pdf",
                                           make_pdf(["hello pdf"]), "", False)
        return page, again

    page, again = _with_workers(read)
    assert page.error == ("extracting the text took over 1s, and its worker process was killed; fetch with raw=true "
                          "for the source")
    # the first was killed (a worker whose stdin closed ends with 0), a new one read the next page
    assert again.text == "hello pdf" and len(started) == 2
    assert started[0].proc.returncode not in (0, None) and started[1].proc.returncode == 0


def test_a_worker_logs_through_the_server_and_ends_when_idle(monkeypatch, caplog):
    started, _ = _watched(monkeypatch)
    monkeypatch.setattr(fetch_mod, "EXTRACT_IDLE_S", 0.2)
    broken = make_pdf(["hello pdf"]).replace(b"startxref\n", b"startxref\n1")

    async def read():
        page = await fetch_mod._extracted("https://e.org/a.pdf", "https://e.org/a.pdf", 200, "application/pdf", broken,
                                          "", False)
        await asyncio.sleep(1)
        return page, started[0].alive

    with caplog.at_level(logging.WARNING):
        page, alive = _with_workers(read)
    assert page.text == "hello pdf" and not alive
    assert ("pypdf._reader", logging.WARNING, "incorrect startxref pointer(2) (in the extraction worker)") in \
        caplog.record_tuples


def test_a_fault_in_the_worker_is_an_internal_error(monkeypatch, caplog):
    async def ask():
        workers = extractworker.pool(fetch_mod.EXTRACT_WORKERS, fetch_mod.EXTRACT_IDLE_S, fetch_mod.EXTRACT_START_S)
        return await workers.answer({"args": {"url": "https://e.org/a"}, "spill": None}, b"x", 30)

    kind, message, trace = _with_workers(ask)["fault"]
    assert kind == "TypeError" and "_document()" in message and trace.startswith("Traceback")

    async def fault(self, job, body, bound_s):
        return {"fault": ["ValueError", "boom", "Traceback (most recent call last): ..."]}

    monkeypatch.setattr(extractworker.Pool, "answer", fault)
    with pytest.raises(RuntimeError, match="^ValueError in the extraction worker: boom$"):
        asyncio.run(fetch_mod._extracted("https://e.org/a", "https://e.org/a", 200, "application/pdf", b"%PDF-1.4", "",
                                         False))
    assert any("Traceback (most recent call last): ..." in r.getMessage() for r in caplog.records)


def test_a_worker_that_ends_on_a_page_is_named_in_its_error(monkeypatch):
    send = extractworker._Worker.send

    async def dying(self, job, body):
        # as a crash on the page. killed before the page goes out: killed after it, the worker's answer
        # could stand in the pipe already, and the read got the page (a flaky run, 2026-11-28)
        self.proc.kill()
        await self.proc.wait()
        return await send(self, job, body)

    monkeypatch.setattr(extractworker._Worker, "send", dying)

    async def read():
        return await fetch_mod._extracted("https://e.org/a.pdf", "https://e.org/a.pdf", 200, "application/pdf",
                                          make_pdf(["hello pdf"]), "", False)

    page = _with_workers(read)
    assert page.error.startswith("extracting the text took its worker process down (exit ")
    assert page.error.endswith("; fetch with raw=true for the source")


def test_the_browser_reads_its_render_through_the_servers_loop():
    # browser.read calls its document function in a thread
    async def read():
        document = fetch_mod._document_on(asyncio.get_running_loop())
        return await asyncio.to_thread(document, "https://e.org/a", "https://e.org/a", 200, HTML, html_page(ARTICLE), "",
                                       False)

    assert asyncio.run(read()).text.startswith("Serde")


def test_without_a_worker_process_a_page_is_read_in_a_thread_and_says_so(monkeypatch):
    async def start(cls):
        raise OSError("no interpreter")

    monkeypatch.setattr(extractworker._Worker, "start", classmethod(start))
    big = html_page(ARTICLE + " lorem" * 12_000)
    page = asyncio.run(fetch_mod._extracted("https://e.org/a", "https://e.org/a", 200, HTML, big, "", False))
    assert page.text.startswith("Serde")
    assert page.notes[-1] == ("the text was extracted inside the server (no worker process (OSError: no "
                              "interpreter)): a page that runs away holds every other call up")


# -- the page read cap -----------------------------------------------------------------------

def test_reads_past_four_times_the_turns_are_refused_at_once(monkeypatch):
    rt = SimpleNamespace(config=config(PAGES_IN_FLIGHT=8), cache=NullCache())

    async def read(rt_, url, lang, raw):
        await asyncio.sleep(0.2)
        return Page(url=url, text="fine")

    monkeypatch.setattr(fetch_mod, "_read", read)

    async def many():
        return await asyncio.gather(*(fetch_mod.fetch(rt, f"https://e{i}.org/") for i in range(33)))

    replies = run(many())
    assert [r.error for r in replies[:32]] == [""] * 32
    assert replies[32].error == ("rate limited: 32 page reads are running or waiting in this process; call again "
                                 "later, with fewer pages")


def test_a_javascript_shell_answers_with_the_data_it_carries():
    url = "https://shop.example.org/item/7"
    html = ('<html><head><title>Item</title><script type="application/ld+json">{"@type": "Product", "name": "Kettle", '
            '"offers": {"price": "19.90"}}</script><script src="/app.js"></script></head>'
            '<body><div id="app">Loading</div></body></html>')

    class Resp:
        status_code, headers = 200, {"content-type": "text/html; charset=utf-8"}

        def __init__(self, u):
            self.url = u

    async def navigate(name, u, **kw):
        return Resp(u), html.encode(), ""

    cfg = config(FETCH_RESCUE=[])
    rt = SimpleNamespace(config=cfg, cache=NullCache(), http=net.Http(cfg, None, "."))
    rt.http.navigate = navigate
    reply = run(fetch_mod.fetch(rt, url))
    assert reply.kind == "data" and reply.partial and '"name":"Kettle"' in reply.text
    assert reply.notes[0].startswith("built by javascript (7 characters of text in ")
    assert rt.cache.puts == []


# -- javascript shells, walls and gone pages in _document --------------------------------

@pytest.mark.parametrize("text", ["This page will only work with JavaScript enabled",
                                  "Something went wrong. Wait a moment and try again. Please enable Javascript "
                                  "and refresh the page to continue"])
def test_a_javascript_notice_is_no_page(text):
    page = doc(f"<html><body><p>{text}</p><script src='/app.js'></script></body></html>")
    assert page.error.startswith("no readable text: the page needs javascript")
    assert fetch_mod.rescuable(page) and fetch_mod._js_page(page)
    # the source asked for with raw is still the source
    assert not doc(f"<html><body><p>{text}</p></body></html>", raw=True).error


def test_a_tiny_page_that_runs_scripts_is_built_by_javascript():
    page = doc("<html><head><title>gtk</title><script src='/assets/app.js'></script></head>"
               "<body><div>gtk / Loading</div></body></html>")
    assert not page.error and fetch_mod._built_by_js(page)
    # a tiny static page is what it is
    assert not fetch_mod._built_by_js(doc("<html><body><p>Example Domain. This domain is for examples.</p></body></html>"))


@pytest.mark.parametrize("html", [
    "<html><body><p>Powered and protected by</p><a href='/p'>Privacy</a></body></html>",
    "<html><head><title>Verification Required</title></head><body><h1>Quick Verification</h1><p>Viewing this "
    "content requires a quick verification. Please type <b>banana</b> in the box below to continue:</p>"
    "<form method='get'><input type='text' name='anubis_answer'><button>Continue</button></form></body></html>",
    # fastly's client challenge: its words sit in <noscript>, its assets under /_fs-ch-
    "<html><head><title>Client Challenge</title><link href='/_fs-ch-1T1wmsGaOgGaSxcX/assets/styles.css' "
    "rel='stylesheet'></head><body><noscript><span>JavaScript is disabled in your browser.</span><p>Please enable "
    "JavaScript to proceed.</p></noscript><div id='loading-error' role='alert'>A required part of this site "
    "couldn't load. This may be due to a browser extension, network issues, or browser settings.</div>"
    "<script>loadScript('/_fs-ch-1T1wmsGaOgGaSxcX/errors.js')</script></body></html>",
    # imperva's, as pokemoncenter.com showed it
    "<html><head><title>Pardon Our Interruption</title></head><body><h1>Pardon Our Interruption</h1><p>As you were "
    "browsing something about your browser made us think you were a bot. There are a few reasons this might happen: "
    "You're a power user moving through this website with super-human speed.</p></body></html>",
])
def test_walls_the_battery_met_are_walls(html):
    assert doc(html).error.startswith("blocked: the page is a bot wall")


def test_a_short_post_about_fastlys_challenge_path_is_no_wall():
    page = doc("<html><body><h1>Why does my site load /_fs-ch-xyz/ scripts?</h1><p>fastly's client challenge "
               "serves its assets from a path like /_fs-ch-1T1w/assets/styles.css on the site itself.</p></body></html>")
    assert page.error == "" and "/_fs-ch-1T1w/assets" in page.text


_RUNNING_TEXT = "<p>" + "the scaffold of a long article holds sentences of its own about the subject at hand. " * 12 + "</p>"


def test_a_main_text_without_a_word_of_the_title_gives_way_to_the_visible_text():
    consent = ("<div id='consent'><h2>Your privacy settings</h2>" + "<p>We and our 778 partners store and access "
               "information on a device, such as unique identifiers in cookies, to process personal data. " * 8
               + "</p></div>")
    item = "<main><h1>Sheepskin coat lined winter warm</h1><p>brown leather coat, size XXL, barely worn</p></main>"
    text, _, notes, _, _ = fetch_mod._extract(
        f"<html><head><title>Sheepskin coat lined winter warm | Shop</title></head><body>{consent}{item}</body></html>",
        "https://shop.example.com/items/1")
    assert "Sheepskin coat lined winter warm" in text and notes == [
        "no main text found: this is the page's whole visible text, menus included (what looked like the main text "
        "held no word of the page's title)"]


@pytest.mark.parametrize("title, page", [
    # an article that names its subject
    ("The article scaffold | Blog", f"<nav>Home Blog About</nav><article>{_RUNNING_TEXT}</article>"),
    # one of the title's words is enough
    ("Scaffold quarterly figures | Blog", f"<h1>Scaffold quarterly figures</h1><article>{_RUNNING_TEXT}</article>"),
    # the heading outside the article, whose text never repeats the title's words (or inflects them)
    ("Quarterly results announced | Corp",
     "<nav>Home News</nav><h1>Quarterly results announced</h1><article>" + "<p>" + "revenue rose five percent to "
     "two billion dollars, driven by cloud sales in europe and asia. " * 10 + "</p></article>"),
])
def test_an_article_under_its_heading_keeps_the_extractors_text(title, page):
    text, _, notes, _, _ = fetch_mod._extract(f"<html><head><title>{title}</title></head><body>{page}</body></html>",
                                              "https://blog.example.com/a")
    assert notes == [] and "Home" not in text


def test_a_part_react_streamed_last_is_read_where_its_script_puts_it():
    html = ("<html><head><title>Life extension</title></head><body><main><h1>Life extension</h1>"
            "<template id='B:0'></template><p>Loading...</p></main>" + _RUNNING_TEXT.replace("<p>", "<p id='x'>") +
            "<div hidden id='S:0'><p>Life extension is the practice of extending human lifespans by decades.</p></div>"
            "<script>$RC(\"B:0\",\"S:0\")</script></body></html>")
    tree = fetch_mod._streamed_in_place(fetch_mod.trafilatura.load_html(html))
    main = tree.find(".//main")
    assert [el.tag for el in main] == ["h1", "p", "p"] and "extending human lifespans" in main[1].text_content()
    assert tree.find(".//div[@hidden]") is None and tree.find(".//template") is None


@pytest.mark.parametrize("script", ['$RS("S:0","P:0")', '$RR("P:0","S:0",[["/a.css","default"]])'])
def test_a_streamed_segment_and_its_leading_text_land_on_the_placeholder(script):
    html = ("<html><body><main><h1>Title</h1><template id='P:0'></template></main><p>the end of the page</p>"
            f"<div hidden id='S:0'>lead text <b>bold part</b> tail</div><script>{script}</script></body></html>")
    main = fetch_mod._streamed_in_place(fetch_mod.trafilatura.load_html(html)).find(".//main")
    assert " ".join(" ".join(main.itertext()).split()) == "Title lead text bold part tail"


@pytest.mark.parametrize("body", [
    "<div id='B:0'><p>kept text</p></div><script>$RC(\"B:0\",\"B:0\")</script>",
    "<div hidden id='S:0'><section><template id='B:0'></template></section><p>kept text</p></div>"
    "<script>$RC(\"B:0\",\"S:0\")</script>",
    "<div hidden id='S:0'><template id='B:0'></template><p>kept text</p></div><script>$RC(\"B:0\",\"S:0\")</script>",
    "<div id='B:0'><div hidden id='S:0'><p>kept text</p></div></div><script>$RC(\"B:0\",\"S:0\")</script>",
])
def test_streamed_ids_that_are_not_reacts_leave_the_page_as_it_is(body):
    tree = fetch_mod._streamed_in_place(fetch_mod.trafilatura.load_html(f"<html><body>{body}</body></html>"))
    assert "kept text" in tree.find(".//body").text_content()


def test_bilibilis_missing_video_page_is_gone():
    page = doc("<html><body><div>视频去哪了呢？</div><p>3秒后回到首页</p></body></html>",
               url="https://www.bilibili.com/video/BV1GJ411x7h7")
    assert page.error.startswith("gone:") and fetch_mod._gone(page)


def test_a_host_that_does_not_resolve_is_not_worth_a_retry_later():
    e = RequestException("Failed to perform, curl: (6) Could not resolve host: www.dmoz.org. See "
                         "https://curl.se/libcurl/c/libcurl-errors.html first for more details.")
    said = fetch_mod.network_error(e)
    assert "does not resolve" in said and "retry later" not in said
    page = Page(url="u", error=said)
    assert fetch_mod.rescuable(page) and fetch_mod._dead(page) and fetch_mod._unreachable(page)


# -- the rescues -------------------------------------------------------------------------

def test_a_thin_direct_page_is_rescued_and_beaten(monkeypatch):
    rt = rt_with(FETCH_RESCUE=["profiles", "jina"])
    thin = Page(url="https://gitlab.gnome.org/GNOME/gtk", text="gtk / Loading",
                notes=[f"only 13 characters of text in 900 bytes of html: {fetch_mod._JS_BUILT}"])

    async def load_once(rt_, url, lang, raw, short=False, profile=None, spaced=True, gone=None):
        return thin

    async def jina(rt_, url):
        return Page(url=url, via="https://r.jina.ai/" + url, text=ARTICLE, notes=["read through the jina reader"])

    monkeypatch.setattr(fetch_mod, "_load_once", load_once)
    monkeypatch.setattr(fetch_mod, "_jina", jina)
    page = run(fetch_mod._load(rt, thin.url, "en", False))
    assert page.text == ARTICLE and not page.partial
    assert page.tried == ["direct (chrome): thin: 13 characters, built by javascript"]

    async def failing(rt_, url):
        return Page(url=url, error="jina: empty answer")

    monkeypatch.setattr(fetch_mod, "_jina", failing)
    page = run(fetch_mod._load(rt, thin.url, "en", False))
    # nothing beat it: the thin page, not cached, the tries on record (no other profile for a shell)
    assert page.text == thin.text and page.partial
    assert page.tried == ["direct (chrome): thin: 13 characters, built by javascript", "jina reader: jina: empty answer"]
    # a site route's own load leaves the thin rescue to _read
    assert run(fetch_mod._load(rt, thin.url, "en", False, thin=False)) is thin
    # without rescues the shell comes back as it is, partial: not cached for a later fetch that may rescue it
    unrescued = run(fetch_mod._load(rt, thin.url, "en", False, rescue=False))
    assert unrescued.partial and unrescued.text == thin.text and not unrescued.tried


def test_after_a_refusal_a_short_shell_is_no_answer(monkeypatch):
    rt = rt_with(FETCH_RESCUE=["profiles", "jina"], IMPERSONATE_FALLBACKS=["safari", "firefox"])
    asked = []

    async def load_once(rt_, url, lang, raw, short=False, profile=None, spaced=True, gone=None):
        asked.append(profile)
        return Page(url=url, text="视频不见了 " + "x" * 80)

    async def jina(rt_, url):
        return Page(url=url, error="jina: http 451")

    monkeypatch.setattr(fetch_mod, "_load_once", load_once)
    monkeypatch.setattr(fetch_mod, "_jina", jina)
    first = Page(url="https://e.org/a", status=403, error="http 403")
    page = run(fetch_mod._rescue(rt, first.url, "en", False, False, first, ["direct (chrome): http 403"]))
    assert page.partial and any("fullest of the thin answers" in n for n in page.notes)
    # the other profile is not asked for the same shell
    assert asked == ["safari"]
    assert "profile firefox: not asked, profile safari read the same page thin" in page.tried


def test_a_rescued_answer_is_judged_by_its_text(monkeypatch):
    rt = rt_with(FETCH_RESCUE=["profiles"], IMPERSONATE_FALLBACKS=["safari"])

    async def load_once(rt_, url, lang, raw, short=False, profile=None, spaced=True, gone=None):
        return Page(url=url, text="Just a moment... " * 40)

    monkeypatch.setattr(fetch_mod, "_load_once", load_once)
    first = Page(url="https://e.org/a", status=403, error="http 403")
    page = run(fetch_mod._rescue(rt, first.url, "en", False, False, first, []))
    assert page.error == "http 403" and "bot wall ('just a moment')" in page.tried[0]


def _route_labels(rt, url, first, **kw):
    return [label for label, _ in fetch_mod._rescue_routes(rt, url, "en", False, False, first, **kw)]


def test_rescue_routes_for_server_failures_walls_in_4xx_and_dead_hosts(monkeypatch):
    rt = rt_with(FETCH_RESCUE=list(fetch_mod.RESCUES), IMPERSONATE_FALLBACKS=["safari"])
    # cloudflare's 522: the origin is down for every fingerprint; the archives first
    failing = Page(url="u", status=522, error="http 522: the server is busy or failing, worth a retry later")
    assert _route_labels(rt, "https://nowsecure.nl/", failing) == ["wayback", "archive.today", "jina reader", "browser"]
    # a 404 that carries amazon's robot marker is a refusal, not a page that is gone
    walled = Page(url="u", status=404, error="http 404 (just a moment)")
    assert fetch_mod._refused(walled) and not fetch_mod._gone(walled)
    assert _route_labels(rt, "https://www.amazon.com/dp/B08N5WRWNW", walled)[:2] == ["warmup", "profile safari"]
    # a host that does not resolve: no browser on this machine, the archives first
    dns = Page(url="u", error="network error: the host does not resolve (DNSError: Could not resolve host: x.org)")
    assert _route_labels(rt, "http://x.org/a", dns) == ["wayback", "archive.today", "jina reader"]
    # a pace gets no other profile
    paced = Page(url="u", status=429, error="http 429: the server is busy or failing, worth a retry later")
    assert not any(label.startswith(("warmup", "profile")) for label in _route_labels(rt, "https://e.org/a", paced))


def test_a_412_goes_to_the_rescues(monkeypatch):
    # ruishu's javascript challenge answers a client without its cookie with
    # http 412, and such a page got no rescue at all (2026-11-28). named as a
    # toll (tolls.RUISHU), it skips the warm-up and the other profiles, which
    # all met the same 412 before the reader read the page
    rt = rt_with(FETCH_RESCUE=["warmup", "profiles", "jina"], IMPERSONATE_FALLBACKS=["safari"])
    url = "https://e.org/a"
    challenge = b"<html><head><script>$_ts=window['$_ts'];</script><script src='/x.js'></script></head><body></body></html>"
    site = serve(rt, {url: lambda n: Resp(url, 412, challenge)})

    async def jina(rt_, u):
        return Page(url=u, via="https://r.jina.ai/" + u, text=ARTICLE, notes=["read through the jina reader"])

    monkeypatch.setattr(fetch_mod, "_jina", jina)
    page = run(fetch_mod._load(rt, url, "zh", False))
    assert page.text == ARTICLE and page.tried == [
        "direct (chrome): blocked: ruishu javascript challenge at https://e.org: it wants a browser that runs its "
        "script; fetch with route='browser' reads such a page, or another source carries on"]
    assert [load["url"] for load in site.loads] == [url]


def test_a_412_is_a_refusal_of_this_client():
    # bilibili answers a session without its cookies with http 412 and lets
    # it in once its home page set them: the warm-up and the other profiles
    rt = rt_with(FETCH_RESCUE=list(fetch_mod.RESCUES), IMPERSONATE_FALLBACKS=["safari"])
    first = Page(url="u", status=412, error="http 412")
    assert _route_labels(rt, "https://e.org/a", first) == [
        "warmup", "profile safari", "jina reader", "browser", "wayback", "archive.today"]


def test_every_site_route_saying_gone_sends_the_rescue_to_the_archives(monkeypatch):
    rt = rt_with()
    monkeypatch.setattr(fetch_mod.sites, "match", lambda url: SimpleNamespace(name="bilibili"))

    async def attempts(rt_, site, url, lang, raw):
        async def api():
            return Page(url=url, status=404, error="bilibili: 啥都木有 (code -404)")
        return [fetch_mod._Attempt("bilibili api", api, fetch_mod._judge_answer)], []

    firsts = []

    async def rescue(rt_, url, lang, raw, short, first, tried, beat=None):
        firsts.append(first)
        return first

    monkeypatch.setattr(fetch_mod, "_attempts", attempts)
    monkeypatch.setattr(fetch_mod, "_rescue", rescue)
    run(fetch_mod._read(rt, "https://www.bilibili.com/video/BV1GJ411x7h7", "zh", False))
    assert firsts[0].status == 404 and fetch_mod._gone(firsts[0])


def test_rescuable():
    assert fetch_mod.rescuable(Page(url="u", status=403, error="http 403"))
    assert fetch_mod.rescuable(Page(url="u", error="blocked: the page is a bot wall"))
    assert fetch_mod.rescuable(Page(url="u", error="no readable text: the page is built by javascript"))
    assert fetch_mod.rescuable(Page(url="u", error="network error, worth a retry later: timeout"))
    assert not fetch_mod.rescuable(Page(url="u", error="refused: file:// is not fetched"))
    assert not fetch_mod.rescuable(Page(url="u", text="fine"))


def test_rescue_routes_order_and_skips():
    rt = rt_with(IMPERSONATE="chrome", IMPERSONATE_FALLBACKS=["safari", "firefox"],
                 FETCH_RESCUE=["profiles", "jina", "wayback", "archive_today"])
    labels = [l for l, _ in fetch_mod._rescue_routes(rt, "https://e.org/a", "en", False, False, Page(url="u", status=403, error="http 403"))]
    assert labels == ["profile safari", "profile firefox", "jina reader", "wayback", "archive.today"]
    # gone: archives only
    labels = [l for l, _ in fetch_mod._rescue_routes(rt, "https://e.org/a", "en", False, False, Page(url="u", status=404, error="http 404"))]
    assert labels == ["wayback", "archive.today"]
    # a javascript page: no other profile
    labels = [l for l, _ in fetch_mod._rescue_routes(rt, "https://e.org/a", "en", False, False, Page(url="u", error="no readable text: javascript"))]
    assert "profile safari" not in labels and "jina reader" in labels
    # raw: no reader (it returns text, not html)
    labels = [l for l, _ in fetch_mod._rescue_routes(rt, "https://e.org/a", "en", True, False, Page(url="u", status=403, error="http 403"))]
    assert "jina reader" not in labels


def test_rescue_lists_every_failure_and_keeps_first_error(monkeypatch):
    rt = rt_with(IMPERSONATE="chrome", IMPERSONATE_FALLBACKS=["safari"], FETCH_RESCUE=["profiles", "wayback"])

    async def load_once(rt_, url, lang, raw, short=False, profile=None, spaced=True, gone=None):
        return Page(url=url, status=403, error=f"http 403 ({profile or 'archive'})")

    monkeypatch.setattr(fetch_mod, "_load_once", load_once)
    first = Page(url="https://e.org/a", status=403, error="http 403")
    page = asyncio.run(fetch_mod._rescue(rt, "https://e.org/a", "en", False, False, first, ["direct (chrome): http 403"]))
    assert page.error == "http 403"
    assert page.tried[0].startswith("direct") and any(t.startswith("profile safari") for t in page.tried)
    assert any(t.startswith("wayback") for t in page.tried)


def test_rescue_returns_first_good_copy(monkeypatch):
    rt = rt_with(IMPERSONATE="chrome", IMPERSONATE_FALLBACKS=["safari"], FETCH_RESCUE=["profiles", "wayback"])

    async def load_once(rt_, url, lang, raw, short=False, profile=None, spaced=True, gone=None):
        if "web.archive.org" in url:
            return Page(url=url, via="https://web.archive.org/web/20250101000000id_/https://e.org/a", text="x" * 500)
        return Page(url=url, status=403, error="http 403")

    monkeypatch.setattr(fetch_mod, "_load_once", load_once)
    first = Page(url="https://e.org/a", status=403, error="http 403")
    page = asyncio.run(fetch_mod._rescue(rt, "https://e.org/a", "en", False, False, first, ["direct (chrome): http 403"]))
    assert not page.error and page.url == "https://e.org/a"
    assert any("2025-01-01" in n for n in page.notes)


# -- front pages -------------------------------------------------------------------------

def test_a_toll_that_lands_on_the_front_page_asks_for_the_page_again(monkeypatch):
    rt = rt_with()
    url, front = "https://www.amazon.de/Lenovo-ThinkPad/dp/B0D819VQD6", "https://www.amazon.de/"
    toll = b"<html><body><form action='/errors/validateCaptcha'></form></body></html>"
    site = serve(rt, {url: lambda n: Resp(url, 200, toll if n == 0 else html_page("ThinkPad T14 " + ARTICLE)),
                      front: lambda n: Resp(front, 200, html_page("Black Friday Woche " + ARTICLE))})

    async def pay(http, session, u, html, lang, kind, bucket=None):
        return front

    monkeypatch.setattr(tolls, "detect", lambda s, u, h: "amazon_continue" if "validateCaptcha" in h else None)
    monkeypatch.setattr(tolls, "pay", pay)
    page = run(fetch_mod._load_once(rt, url, "de", False))
    assert not page.error and "ThinkPad T14" in page.text
    assert [load["url"] for load in site.loads] == [url, front, url]


def test_a_deep_link_sent_to_a_front_page_is_gone():
    rt = rt_with()
    url = "http://www.geocities.com/SiliconValley/Park/6000/"
    serve(rt, {url: lambda n: Resp("https://www.yahoo.com/", 200, html_page("Yahoo " + ARTICLE))})
    page = run(fetch_mod._load_once(rt, url, "en", False))
    assert page.error.startswith("gone: the link leads to the front page https://www.yahoo.com/")
    assert fetch_mod._gone(page) and fetch_mod.rescuable(page)
    # a path that names a front page was sent nowhere
    for alias in ("https://e.org/index.html", "https://e.org/en/", "https://e.org/home", "https://e.org/"):
        assert not fetch_mod._sent_to_front(alias, "https://e.org/", 200), alias
    assert fetch_mod._sent_to_front("https://e.org/docs/page", "https://e.org/", 200)


# -- the wayback machine -----------------------------------------------------------------

def test_wayback_reads_the_newest_capture_that_was_a_200(monkeypatch):
    rt = rt_with()
    url = "http://www.geocities.com/SiliconValley/Park/6000/"
    asked = []

    def serve(cdx):
        async def load_once(rt_, u, lang, raw, short=False, profile=None, spaced=True, gone=None):
            asked.append(u)
            if "/cdx/search/cdx?" in u:
                return cdx
            return Page(url=u, text=ARTICLE)
        return load_once

    monkeypatch.setattr(fetch_mod, "_load_once", serve(Page(url="c", kind="text", text=(
        "20050101000000 http://www.geocities.com:80/SiliconValley/Park/6000/ 2210\n"
        "20060420075212 http://www.geocities.com:80/SiliconValley/Park/6000/ -\n"))))
    page = run(fetch_mod._wayback(rt, url, False))
    assert "statuscode%3A200" in asked[0] and "collapse=digest" in asked[0] and "fastLatest=true" in asked[0]
    assert "limit=-200" in asked[0] and "fl=timestamp%2Coriginal%2Clength" in asked[0]
    assert asked[1] == "https://web.archive.org/web/20060420075212id_/http://www.geocities.com:80/SiliconValley/Park/6000/"
    assert not page.error and "of 2006-04-20" in page.notes[0]
    # the index lists none: no copy, and nothing else is loaded
    asked.clear()
    monkeypatch.setattr(fetch_mod, "_load_once", serve(Page(url="c", error=fetch_mod._EMPTY_DOC)))
    page = run(fetch_mod._wayback(rt, url, False))
    assert page.error.startswith("wayback: the archive holds no copy") and len(asked) == 1
    # the index fails: the newest copy of any status, saying so
    asked.clear()
    monkeypatch.setattr(fetch_mod, "_load_once", serve(Page(url="c", status=503, error="http 503")))
    page = run(fetch_mod._wayback(rt, url, False))
    assert asked[1] == f"https://web.archive.org/web/2id_/{url}"
    assert any(n.startswith("the archive's newest copy, whatever the site answered then") for n in page.notes)


def test_a_copy_that_is_the_sites_wall_gives_way_to_an_older_one(monkeypatch):
    rt = rt_with()
    url = "https://www.amazon.com/dp/B08N5WRWNW"

    async def load_once(rt_, u, lang, raw, short=False, profile=None, spaced=True, gone=None):
        if "/cdx/search/cdx?" in u:
            return Page(url=u, kind="text", text=f"20240604105805 {url} 98731\n20251115061931 {url} 3518\n")
        if "20251115061931" in u:
            return Page(url=u, error="blocked: the archived copy is the site's amazon 'continue shopping' page, not the page")
        return Page(url=u, text="Echo Dot " + ARTICLE)

    monkeypatch.setattr(fetch_mod, "_load_once", load_once)
    page = run(fetch_mod._wayback(rt, url, False))
    assert page.text.startswith("Echo Dot") and "of 2024-06-04" in page.notes[0]
    assert any(n.startswith("newer copies were not the page: 2025-11-15") for n in page.notes)


RELEASE = "http://www.example.com/newsref/pr/release558.html"
# a press release's captures as the wayback index lists them, oldest first:
# three of the release, then five of its host's outage page (the lengths the
# index gave for such a release of 1998, 2026-11-28)
RELEASE_INDEX = [("19980207084011", 4683), ("19990117091824", 4657), ("20011129071655", 4667),
                 ("20190721130506", 2417), ("20190723110134", 2313), ("20191021092533", 2887),
                 ("20201212000651", 2551), ("20210126150245", 1925)]


def wayback_stub(index, copy, read):
    """a stand-in for _load_once on the wayback machine: its index answers
    the newest |limit| captures of `index` [(stamp, length)], as the cdx
    does; a copy is copy(stamp), and every stamp read goes into `read`."""
    async def load_once(rt_, u, lang, raw, short=False, profile=None, spaced=True, gone=None):
        if "/cdx/search/cdx?" in u:
            limit = int(dict(parse_qsl(urlsplit(u).query))["limit"])
            return Page(url=u, kind="text", text="".join(f"{stamp} {RELEASE} {length}\n" for stamp, length in index[limit:]))
        read.append(u.split("/web/")[1][:14])
        return copy(read[-1]).model_copy(update={"url": u})
    return load_once


def release_copy(stamp):
    if stamp < "2019":
        return Page(url="c", kind="article", text="In the third quarter of 1997, standalone client revenues "
                                                  "represented approximately 18 percent of the company's revenue. "
                                                  + ARTICLE)
    return Page(url="c", kind="article", text="Will be right back... Thank you for your patience.",
                notes=["only 50 characters of text in 2400 bytes of html: the page is built by javascript; "
                       "the description may carry its gist"])


def under_construction(stamp):
    return Page(url="c", kind="article", text=f"Under construction since {stamp[:4]}")


def test_the_wayback_walk_passes_thin_copies_and_the_captures_of_their_size(monkeypatch):
    # evals general-wayback-netscape-1998: the walk stopped at the newest
    # copy, the outage page, and the index named only the newest three
    read = []
    monkeypatch.setattr(fetch_mod, "_load_once", wayback_stub(RELEASE_INDEX, release_copy, read))
    page = run(fetch_mod._wayback(rt_with(), RELEASE, False))
    assert read == ["20210126150245", "20011129071655"]
    assert page.text.startswith("In the third quarter of 1997") and "of 2001-11-29" in page.notes[0]
    assert page.notes[-1] == ("newer copies were not the page: 2021-01-26 (only 50 characters, built by javascript); "
                              "4 more of about the same size (2019-07-21 to 2020-12-12) taken for the same and not read")
    # the newest outage copy is the largest: the release, 1.6 times its size, is still read
    read.clear()
    index = [("20011129071655", 4626), ("20190723110134", 2313), ("20191021092533", 2887)]
    monkeypatch.setattr(fetch_mod, "_load_once", wayback_stub(index, release_copy, read))
    page = run(fetch_mod._wayback(rt_with(), RELEASE, False))
    assert read == ["20191021092533", "20011129071655"] and page.text.startswith("In the third quarter of 1997")


def test_the_wayback_walk_settles_for_the_newest_thin_copy_when_none_is_more(monkeypatch):
    read = []
    index = [("20080101000000", 400), ("20100101000000", "-"), ("20140101000000", 2100),
             ("20160101000000", 9000), ("20180101000000", 2000)]

    def copy(stamp):
        if stamp.startswith("2018"):
            return Page(url="c", error="blocked: the archived copy is the site's anubis gate, not the page")
        return under_construction(stamp)

    monkeypatch.setattr(fetch_mod, "_load_once", wayback_stub(index, copy, read))
    page = run(fetch_mod._wayback(rt_with(), RELEASE, False))
    # three copies read at most, and the capture of about the gate's size is one of them: a wall's
    # size stands for no template, and an older copy of about its size may be the page
    assert read == ["20180101000000", "20160101000000", "20140101000000"]
    assert page.text == "Under construction since 2016" and not page.error and not page.partial
    assert page.notes[-1] == (
        "every copy read was thin or failed; this is the newest thin one, maybe a placeholder: 2018-01-01 (blocked: "
        "the archived copy is the site's anubis gate, not the page); 2016-01-01 (only 29 characters); 2014-01-01 "
        "(only 29 characters); 2 older in the index not read")
    # a copy the archive fails to give cuts the walk: the thin copy is partial, since that may pass
    read.clear()
    index = [("20000101000000", 4000), ("20100101000000", 9000), ("20200101000000", 1500)]

    def flaky(stamp):
        if stamp.startswith("2010"):
            return Page(url="c", error="network error, worth a retry later: timed out")
        return under_construction(stamp)

    monkeypatch.setattr(fetch_mod, "_load_once", wayback_stub(index, flaky, read))
    page = run(fetch_mod._wayback(rt_with(), RELEASE, False))
    assert read == ["20200101000000", "20100101000000"]
    assert page.text == "Under construction since 2020" and page.partial
    assert page.notes[-1].endswith("maybe a placeholder: 2020-01-01 (only 29 characters); 2010-01-01 (network "
                                   "error, worth a retry later: timed out); 1 older in the index not read")


def test_a_wayback_walk_without_the_page_or_a_thin_copy_names_what_it_passed_over(monkeypatch):
    gate = "blocked: the archived copy is the site's anubis gate, not the page"

    def walled(stamp):
        if stamp.startswith("2010"):
            return Page(url="c", error="network error, worth a retry later: timed out")
        return Page(url="c", error=gate)

    # an archive failure after a wall: the failure is the answer, naming the wall as a copy passed over
    read = []
    index = [("20000101000000", 4000), ("20100101000000", 9000), ("20200101000000", 1500)]
    monkeypatch.setattr(fetch_mod, "_load_once", wayback_stub(index, walled, read))
    page = run(fetch_mod._wayback(rt_with(), RELEASE, False))
    assert read == ["20200101000000", "20100101000000"]
    assert page.error == (f"network error, worth a retry later: timed out (newer copies were not the page: 2020-01-01 "
                          f"({gate}); 1 older in the index not read)")
    # walls of about one size are each read, and the captures left unread are counted
    read.clear()
    index = [("20000101000000", 1450), ("20050101000000", 1500), ("20100101000000", 1550),
             ("20150101000000", 1600), ("20200101000000", 1500)]
    monkeypatch.setattr(fetch_mod, "_load_once", wayback_stub(index, lambda stamp: Page(url="c", error=gate), read))
    page = run(fetch_mod._wayback(rt_with(), RELEASE, False))
    assert read == ["20200101000000", "20150101000000", "20100101000000"]
    assert page.error == f"{gate} (and so were the copies of 2020-01-01, 2015-01-01; 2 older in the index not read)"


@pytest.mark.parametrize("kind, copies", [("text", 1), ("json", 1), ("list", 1), ("pdf", 1), ("document", 1),
                                          ("thread", 1), ("article", 2), ("raw", 2)])
def test_only_an_html_copy_is_passed_over_for_being_short(monkeypatch, kind, copies):
    # a short security.txt, json answer, feed, pdf, office file or forum thread is the resource itself:
    # the walk read on and answered with an older version, saying the newest copy was not the page
    read = []
    index = [("20150101000000", 9000), ("20240101000000", 900)]
    monkeypatch.setattr(fetch_mod, "_load_once", wayback_stub(
        index, lambda stamp: Page(url="c", kind=kind, text=f"Contact: mailto:security@example.com ({stamp[:4]})"), read))
    page = run(fetch_mod._wayback(rt_with(), RELEASE, False))
    assert len(read) == copies and page.text == "Contact: mailto:security@example.com (2024)"


def test_a_raw_outage_page_is_judged_thin_by_visible_text_not_html_length(monkeypatch):
    # bug: an outage page fetched with raw=True has kilobytes of html markup but only a few
    # words of visible text; len(page.text) would see the html size and pass it as the page
    OUTAGE_HTML = (
        "<!DOCTYPE html><html><head><title>Service Unavailable</title>"
        "<style>" + "body{margin:0;padding:0;}" * 60 + "</style>"
        "</head><body><p>Will be right back.</p></body></html>"
    )
    assert len(OUTAGE_HTML) > 500  # html is above THIN_CHARS
    read = []
    index = [("20150101000000", 4683), ("20240101000000", len(OUTAGE_HTML))]

    def raw_copy(stamp):
        if stamp >= "2020":
            return Page(url="c", kind="raw", text=OUTAGE_HTML)
        return Page(url="c", kind="raw", text="<html><body>" + ARTICLE + "</body></html>")

    monkeypatch.setattr(fetch_mod, "_load_once", wayback_stub(index, raw_copy, read))
    page = run(fetch_mod._wayback(rt_with(), RELEASE, True))
    # the outage copy is thin (few visible chars); the walk reads the older copy and returns it
    assert read == ["20240101000000", "20150101000000"]
    assert ARTICLE[:30] in page.text


def test_the_wayback_walk_stops_before_a_read_the_deadline_could_cut(monkeypatch):
    # a rescue runs under the fetch's deadline, which cancels the whole walk: a slow read after a thin
    # copy lost that copy too, and the reply was the live page's 404
    read = []
    index = [("20100101000000", 9000), ("20200101000000", 1000)]
    monkeypatch.setattr(fetch_mod, "_load_once", wayback_stub(index, release_copy, read))

    async def walk(left_s):
        token = fetch_mod._DEADLINE.set(asyncio.get_running_loop().time() + left_s)
        try:
            return await fetch_mod._wayback(rt_with(TIMEOUT_S=20), RELEASE, False)
        finally:
            fetch_mod._DEADLINE.reset(token)

    page = run(walk(10))
    assert read == ["20200101000000"] and page.text.startswith("Will be right back") and page.partial
    assert page.notes[-1].endswith("maybe a placeholder: 2020-01-01 (only 50 characters, built by javascript); "
                                   "2010-01-01 (not read, too close to the fetch's deadline (FETCH_DEADLINE_S))")
    # with a read's TIMEOUT_S left, the walk reads on
    read.clear()
    page = run(walk(30))
    assert read == ["20200101000000", "20100101000000"] and page.text.startswith("In the third quarter of 1997")


def test_an_archived_gate_is_not_paid_and_archive_today_tries_its_other_names(monkeypatch):
    rt = rt_with()
    copy = "https://web.archive.org/web/20260101000000id_/https://gitlab.freedesktop.org/mesa/mesa"
    gate = b'<html><body><script id="anubis_challenge" type="application/json">{}</script></body></html>'
    site = serve(rt, {copy: lambda n: Resp(copy, 200, gate)})
    page = run(fetch_mod._load_once(rt, copy, "en", False))
    assert page.error == "blocked: the archived copy is the site's anubis gate, not the page"
    assert [load["url"] for load in site.loads] == [copy]

    asked = []

    async def archived(rt_, url, target, raw, label, spaced=True):
        asked.append(label)
        if label in ("archive.ph", "archive.li"):
            return Page(url=url, error=f"network error: the host does not resolve (Could not resolve host: {label})")
        return Page(url=url, via=target, text=ARTICLE)

    monkeypatch.setattr(fetch_mod, "_archived", archived)
    page = run(fetch_mod._archive_today(rt, "https://e.org/a", False))
    assert asked == ["archive.ph", "archive.li", "archive.md"] and page.text == ARTICLE
    assert page.notes[-1] == "archive.today read through archive.md: archive.ph, archive.li could not be reached"


def test_a_toll_in_a_raw_copy_stays_in_the_archive():
    here = "https://web.archive.org/web/20060420075212id_/http://www.geocities.com:80/SiliconValley/Park/6000/"
    assert (fetch_mod._in_archive(here, "http://www.mirc.com/index.html")
            == "https://web.archive.org/web/20060420075212id_/http://www.mirc.com/index.html")
    assert fetch_mod._in_archive("https://e.org/a", "https://e.org/b") == "https://e.org/b"


def test_an_archived_copy_gets_its_own_key_and_rescue_false_never_reads_it(monkeypatch):
    rt = SimpleNamespace(config=config(), cache=MemCache())
    url = "http://www.dmoz.org/Computers/"
    reads = []

    async def archived(rt_, u, lang, raw):
        reads.append(u)
        return Page(url=u, via="https://web.archive.org/web/20170316171940id_/http://www.dmoz.org/Computers/", text=ARTICLE)

    monkeypatch.setattr(fetch_mod, "_read", archived)
    assert not run(fetch_mod.fetch(rt, url)).cached
    (key,) = rt.cache.data
    assert key.endswith("|archived")
    assert run(fetch_mod.fetch(rt, url)).cached and len(reads) == 1

    async def refused(rt_, u, lang, raw):
        reads.append(u)
        return Page(url=u, error="network error: the host does not resolve")

    monkeypatch.setattr(fetch_mod, "_read", refused)
    reply = run(fetch_mod.fetch(rt, url, rescue=False))
    assert reply.error and not reply.cached and len(reads) == 2


# -- the jina reader ---------------------------------------------------------------------

class JinaHttp:
    def __init__(self, data):
        self.data, self.calls = {"code": 200, "data": data}, []

    async def get(self, name, url, **kw):
        self.calls.append((url, kw))
        return SimpleNamespace(status_code=200, text=json.dumps(self.data), json=lambda: self.data)


def _jina(data):
    rt = SimpleNamespace(config=config(), http=JinaHttp(data))
    return run(fetch_mod._jina(rt, "https://www.amazon.com/dp/B08N5WRWNW")), rt.http.calls


def test_jina_reports_what_the_site_answered_its_browser():
    page, calls = _jina({"title": "Forbidden", "text": "Forbidden", "httpStatus": 403})
    assert page.error == "jina: the site answered its browser with http 403 (Forbidden)"
    headers = calls[0][1]["extra_headers"]
    assert headers["Accept"] == "application/json" and headers["X-Timeout"] == "20"
    page, _ = _jina({"title": "Just a moment...", "text": "Performing security verification", "httpStatus": 200,
                     "warning": "This page maybe requiring CAPTCHA, please make sure you are authorized to access this page."})
    assert page.error.startswith("jina: the page it rendered asks for a captcha")


@pytest.mark.parametrize("text", [
    "Skip to\nMain content\n" + "Books\nComputers\nElectronics\n" * 90
    + "To continue, please click the “Continue shopping” button below.\nContinue shopping\nConditions of Use",
    "Ihre Anfrage wurde blockiert.\n\n" + "Wir schützen unsere Inhalte vor unbefugten Zugriffen. " * 55,
])
def test_jina_walls_longer_than_a_page_wall_are_walls(text):
    assert len(text) > fetch_mod.WALL_MAX_CHARS
    page, _ = _jina({"title": "Amazon.com", "text": text, "httpStatus": 200})
    assert page.error.startswith("jina: the page it rendered is a bot wall")


def test_jina_reads_a_page():
    page, _ = _jina({"title": "Echo Dot", "text": ARTICLE, "httpStatus": 200, "finalUrl": "https://www.amazon.com/dp/B08N5WRWNW"})
    assert not page.error and page.text == ARTICLE.strip() and page.title == "Echo Dot"


# jina's text of a forum's captcha page (dxy.cn, 2026-11-28), its line with
# the visitor's ip address left out
DXY_CAPTCHA = ("系统检测到您的网络中存在异常流量\n此网页用于确认这些流量是由您而不是自动程序触发\n\n"
               "浏览器模式：Chromium 模式 ｜ 内核：Blink/Chromium ｜ 系统：Linux\n\n进行人机验证")


def test_a_captcha_jina_rendered_is_a_wall():
    # it came back as the page, the fullest of the thin answers
    page, _ = _jina({"title": "丁香园", "text": DXY_CAPTCHA, "httpStatus": 200})
    assert page.error == "jina: the page it rendered is a bot wall ('人机验证')"


# -- block detection ---------------------------------------------------------------------

def test_gandalf_wall_is_a_wall():
    html = "<html><body>Gandalf is checking your connection... /.gandalf/check</body></html>"
    assert fetch_mod._wall(html, "Gandalf is checking your connection") is not None


@pytest.mark.parametrize("text, marker", [
    ("很抱歉，当前访问人数过多，请完成安全验证后继续访问", "请完成安全验证"),
    ("Подтвердите, что запросы отправляли вы, а не робот\nНам очень жаль, но запросы с вашего устройства похожи "
     "на автоматические.", "подтвердите, что запросы отправляли вы"),
])
def test_a_captchas_words_on_a_page_of_a_few_lines_are_a_wall(text, marker):
    assert fetch_mod._wall(f"<html><body><p>{text}</p></body></html>", text) == marker


@pytest.mark.parametrize("html", [
    # a sign-in page that asks for a code sent by text message
    "<html><body><h1>登录</h1><p>手机号</p><p>验证码</p><button>获取验证码</button><button>登录</button></body></html>",
    # contact forms with a captcha field, or a checkbox
    "<html><body><h1>Обратная связь</h1><p>Имя</p><p>Телефон</p><p>Введите символы с картинки</p>"
    "<button>Отправить</button></body></html>",
    "<html><body><h1>Обратная связь</h1><p>Имя</p><p>Телефон</p><label><input type='checkbox'> Я не робот</label>"
    "<button>Отправить</button></body></html>",
    # a product page about captchas, past a page of a few lines
    "<html><body><article><p>" + "全新的人机验证方式，改善传统图形验证的局限，提升用户体验。注册、登录、评论都可以接入。" * 20
    + "</p></article></body></html>",
])
def test_a_form_that_asks_for_a_code_and_a_page_about_captchas_are_no_walls(html):
    page = doc(html)
    assert not page.error and page.text


# -- no regex reads a hostile page in quadratic time -------------------------------------

def test_backed_author_is_linear_on_hostile_markup():
    for hostile in ("<meta " * 4000, '<script type="application/ld+json">' * 1000, "class=" * 4000,
                    "<meta content=" * 2000):
        assert quick(fetch_mod._backed_author, "Jane Doe", hostile) == ""
    assert fetch_mod._backed_author("Jane Doe", '<meta name="author" content="Jane Doe">') == "Jane Doe"
    assert fetch_mod._backed_author("Jane Doe", '<script type="application/ld+json">{"author": "Jane Doe"}</script>') \
        == "Jane Doe"
    assert fetch_mod._backed_author("Jane Doe", '<span class="post-byline">by Jane Doe</span>') == "Jane Doe"
    assert fetch_mod._backed_author("Jane Doe", '<div class="authority-control">Jane Doe</div>') == ""


def test_focus_is_linear_on_lines_of_names_without_a_year():
    # three names and more ask for a year later on the line: without the
    # possessive repeat each name was tried again against the rest of the line
    line = "1. " + ", ".join(["Aaa"] * 115) + "\n"
    piece, _, _ = quick(fetch_mod._focus, line * 600, "aaa", 1200)
    assert piece == f"[at 0] {line.strip()}\n\n[at 577] {line.strip()}"


@pytest.mark.parametrize("line, focus", [
    ("1) " + "、".join(["山田太郎"] * 110), "山田"),
    ("・".join(["山田 太郎"] * 95) + " (20", "山田"),
    ("1. Иванов И. И. " + "//" * 280, "иванов"),
    ("[1] 王明 " + "[J]" * 190, "王明"),
    ("[1] Smith " + "A. B. C. " * 64, "smith"),
    ("Smith, J. " * 57, "smith"),
    ("1. Иванов И. И., " + "Петров П. П., " * 40, "петров"),
    ("Corman, Victor. " * 37, "corman"),
    ("Corman, Victor. “" + "word " * 110, "corman"),
    ("Corman, V., " * 48, "corman"),
], ids=["cjk-names", "cjk-apa", "gost-slashes", "gb-t-marks", "ieee-initials", "apa", "gost-authors", "chicago",
        "mla-title", "harvard"])
def test_focus_is_linear_on_lines_that_keep_a_reference_from_its_year(line, focus):
    # each shape of _REFERENCE that repeats, on 600 lines without the year it
    # looks for: a list of cjk names split again for every search was exponential
    line = line.strip()
    piece, _, _ = quick(fetch_mod._focus, f"{line}\n" * 600, focus, 1200)
    assert len(line) < fetch_mod.FOCUS_PASSAGE_CHARS
    assert piece == f"[at 0] {line}\n\n[at {len(line) + 1}] {line}"


# -- secrets in logs, archives and frontends ---------------------------------------------

def test_archives_are_asked_without_share_keys():
    assert fetch_mod.asked_as("https://medium.com/@a/p-1?sk=abc&source=x") == "https://medium.com/@a/p-1?source=x"
    assert fetch_mod.asked_as("https://x.com/u/status/1?s=20&t=abc") == "https://x.com/u/status/1?s=20"
    assert fetch_mod.asked_as("https://www.youtube.com/watch?v=x&t=30") == "https://www.youtube.com/watch?v=x&t=30"


def test_no_frontend_is_tried_for_a_url_with_a_share_key(monkeypatch):
    asked = []

    async def instances(rt, key):
        asked.append(key)
        return ["https://frontend.example"], ""

    monkeypatch.setattr(fetch_mod.frontends, "instances", instances)
    rt = SimpleNamespace(config=config())
    url = "https://medium.com/@a/p-1?sk=abc"
    attempts, notes = asyncio.run(fetch_mod._attempts(rt, fetch_mod.sites.match(url), url, "en", False))
    assert [a.label for a in attempts] == ["medium itself"] and asked == []
    assert notes == ["libMedium: not tried, the url carries a login, a parameter named like a secret or a token in "
                     "its path, which no public frontend is sent"]
    attempts, _ = asyncio.run(fetch_mod._attempts(rt, fetch_mod.sites.match("https://medium.com/@a/p-1"), "https://medium.com/@a/p-1",
                                      "en", False))
    assert [a.label for a in attempts] == ["medium itself", "libMedium frontend.example"]


def test_fetch_many_focus_ends_with_the_calls_deadline(monkeypatch):
    async def fake_fetch(rt_, url, *a, **kw):
        return FetchReply(url=url, text="word " * 400, chars_total=2000, offset=0, chars_returned=2000, truncated=False)

    def slow_focus(text, focus, max_chars, then=None, shown=()):
        time.sleep(1)
        return "word", False, ""

    monkeypatch.setattr(fetch_mod, "fetch", fake_fetch)
    monkeypatch.setattr(fetch_mod, "_focus", slow_focus)
    rt = SimpleNamespace(config=config(FETCH_MANY_DEADLINE_S=0.3, FETCH_MAX_CHARS=1000))
    reqs = [SimpleNamespace(url=f"https://e{i}.org/", lang=None, max_chars=None, offset=0, raw=False, focus="word")
            for i in range(3)]
    async def timed():
        # timed inside the loop: asyncio.run then waits for the focus threads
        started = time.monotonic()
        return await fetch_mod.fetch_many(rt, reqs), time.monotonic() - started

    out, took = asyncio.run(timed())
    # three passes of 1 s one after another took 3 s and more past a 0.3 s deadline
    assert took < 1
    assert all(any(n.startswith("focus not applied: the call's time (FETCH_MANY_DEADLINE_S) ran out") for n in r.notes)
               for r in out)


def test_a_forced_archive_route_is_not_told_about_a_lan_address(monkeypatch):
    async def wayback(rt, url, raw):
        return Page(url=url, error="asked archive.org")

    monkeypatch.setattr(fetch_mod, "_wayback", wayback)
    rt = SimpleNamespace(config=config())
    for url in ("http://192.168.1.1/admin", "http://2130706433/"):
        page = asyncio.run(fetch_mod._forced(rt, url, "en", False, "wayback"))
        assert page.error.startswith("refused: ") and "is a name or address only a local network knows" in page.error
    assert asyncio.run(fetch_mod._forced(rt, "http://93.184.216.34/", "en", False, "wayback")).error == "asked archive.org"


# -- excerpts ----------------------------------------------------------------------------

def test_a_wall_page_keeps_an_excerpt_of_what_it_showed():
    html = ("<html><head><title>Just a moment...</title></head><body><p>Checking your browser before accessing "
            "e.org.</p></body></html>")
    page = fetch_mod._html({"url": "https://e.org/a", "status": 200}, [], html, len(html), "https://e.org/a", False,
                           False)
    assert page.error.startswith("blocked: the page is a bot wall")
    assert page.raw_excerpt == "Checking your browser before accessing e.org."


# -- next calls --------------------------------------------------------------------------

def test_fetch_puts_next_on_a_failed_reply(monkeypatch):
    async def fake_page(rt, url, lang, raw, route, rescue, fresh):
        return Page(url=url, status=403, error="blocked by the site (http 403)",
                    tried=["direct (chrome): blocked", "wayback: no copy", "archive.today: http 429"]), False

    monkeypatch.setattr(fetch_mod, "_page", fake_page)
    rt = SimpleNamespace(config=config(FETCH_RESCUE=["profiles", "browser", "wayback", "archive_today"]))
    reply = asyncio.run(fetch_mod.fetch(rt, "https://e.org/report"))
    # jina is not in FETCH_RESCUE, so it is not suggested
    assert calls_of(reply.next) == [("fetch", {"requests": [{"url": "https://e.org/report", "route": "browser"}]}),
                                    ("search", {"queries": [{"query": "e.org report"}]})]


# -- the deadline and the forced jina route ----------------------------------------------

def test_the_fetch_deadline_counts_the_wait_for_a_turn(monkeypatch):
    async def slow_read(rt, url, lang, raw):
        if url.endswith("/first"):
            await asyncio.sleep(1.5)
            return Page(url=url, text="done")
        await asyncio.sleep(60)

    monkeypatch.setattr(fetch_mod, "_read", slow_read)
    rt = SimpleNamespace(config=config(PAGES_IN_FLIGHT=1, FETCH_DEADLINE_S=3, TIMEOUT_S=25), cache=NullCache())

    async def both():
        first = asyncio.ensure_future(fetch_mod._page(rt, "https://a.example/first", "en", False, "auto", True, True))
        await asyncio.sleep(0.05)
        started = time.monotonic()
        page, _ = await fetch_mod._page(rt, "https://a.example/second", "en", False, "auto", True, True)
        await first
        return page, time.monotonic() - started

    page, took = asyncio.run(both())
    # 1.5 s in the queue and 1.5 s of reading: 3 s, the deadline; counted from
    # the turn it took 4.5 s
    assert page.error.startswith("timed out: no route answered within 3s") and took < 3.6


RESEARCH = "what was left of research's FETCH_MANY_DEADLINE_S"


def test_a_read_whose_time_a_caller_lowered_names_what_lowered_it(monkeypatch):
    # research's reads timed out "within 40s (FETCH_DEADLINE_S)" while FETCH_DEADLINE_S was 120 (2026-11-28)
    seen = []

    async def slow_read(rt, url, lang, raw):
        seen.append(fetch_mod._DEADLINE_NAME.get())  # what the rescues and the open copy name
        await asyncio.sleep(60)

    monkeypatch.setattr(fetch_mod, "_read", slow_read)
    rt = SimpleNamespace(config=config(FETCH_DEADLINE_S=120), cache=NullCache())
    bounded = search_mod.with_limits(rt, FETCH_DEADLINE_S=1.0, why=RESEARCH)
    page, _ = asyncio.run(fetch_mod._page(bounded, "https://a.example/x", "en", False, "auto", True, True))
    assert page.error == (f"timed out: no route answered within 1s ({RESEARCH}); worth one retry, or "
                          f"route='wayback' / 'jina' / 'browser', or another source")
    assert seen == [RESEARCH] and fetch_mod._DEADLINE_NAME.get() == "FETCH_DEADLINE_S"


def test_a_read_joined_while_it_runs_keeps_the_name_of_its_own_limit(monkeypatch):
    async def slow_read(rt, url, lang, raw):
        await asyncio.sleep(60)

    monkeypatch.setattr(fetch_mod, "_read", slow_read)
    rt = SimpleNamespace(config=config(FETCH_DEADLINE_S=1), cache=NullCache())

    async def both():
        first = asyncio.ensure_future(fetch_mod._page(rt, "https://a.example/x", "en", True, "auto", True, True))
        await asyncio.sleep(0.05)
        paper = search_mod.with_limits(rt, FETCH_DEADLINE_S=0.5, why="papers.ARTICLE_READ_S")
        joined, _ = await fetch_mod._page(paper, "https://a.example/x", "en", True, "auto", True, True)
        return (await first)[0], joined

    first, joined = asyncio.run(both())
    assert first.error.startswith("timed out: no route answered within 1s (FETCH_DEADLINE_S); ") and joined == first


def test_fetch_many_names_the_limit_a_caller_lowered(monkeypatch):
    async def fake_fetch(rt_, url, *a, **kw):
        if "slow" in url:
            await asyncio.sleep(5)
        return FetchReply(url=url, text="word " * 400, chars_total=2000, offset=0, chars_returned=2000,
                          truncated=False)

    def slow_focus(text, focus, max_chars, then=None, shown=()):
        time.sleep(1)
        return "word", False, ""

    monkeypatch.setattr(fetch_mod, "fetch", fake_fetch)
    monkeypatch.setattr(fetch_mod, "_focus", slow_focus)
    rt = search_mod.with_limits(SimpleNamespace(config=config(FETCH_MANY_DEADLINE_S=240)), FETCH_MANY_DEADLINE_S=0.3,
                                why=RESEARCH)
    out = asyncio.run(fetch_mod.fetch_many(rt, _many(["https://a.org/", "https://slow.org/"], focus="word")))
    assert out[1].error == (f"not finished within the call's 0s ({RESEARCH}): still loading when the others were "
                            f"done; fetch it again on its own, or with route='jina' / 'wayback'")
    assert out[0].notes == [f"focus not applied: the call's time ({RESEARCH}) ran out before its passages were "
                            f"picked; the page follows as without focus"]


class _Recording:
    def __init__(self):
        self.urls = []

    async def get(self, name, url, **kw):
        self.urls.append(url)
        raise AssertionError("no request was to go out")


def test_the_forced_jina_route_keeps_secrets_and_fetch_rescue():
    rt = SimpleNamespace(config=config(), http=_Recording())
    page = asyncio.run(fetch_mod._forced(rt, "https://user:pw@a.example/x?access_token=abc123", "en", False, "jina"))
    assert page.error.startswith("refused: the url carries a login, a parameter named like a secret or a token")
    rt = SimpleNamespace(config=config(FETCH_RESCUE=["wayback"]), http=_Recording())
    page = asyncio.run(fetch_mod._forced(rt, "https://a.example/x", "en", False, "jina"))
    assert page.error.startswith('refused: FETCH_RESCUE leaves out "jina"')
    assert rt.http.urls == []


# -- google news links -------------------------------------------------------------------

def test_fetch_reads_a_google_news_link_as_the_publishers_page(monkeypatch):
    loaded = []

    async def publisher_url(http, url, lang):
        return "https://www.example.com/news/1/an-article"

    async def load(rt, url, lang, raw, **kw):
        loaded.append(url)
        return Page(url=url, status=200, text="Lesungen am Abend")

    monkeypatch.setattr(google_news, "publisher_url", publisher_url)
    monkeypatch.setattr(fetch_mod, "_load_once", load)
    page = asyncio.run(fetch_mod._read(SimpleNamespace(config=config(), http=None), GN_LINK, "de", False))
    assert loaded == ["https://www.example.com/news/1/an-article"]
    assert (page.url, page.text) == ("https://www.example.com/news/1/an-article",
                                     "Lesungen am Abend")
    assert page.notes == [f"the publisher's page behind the google news link {GN_LINK}"]


@pytest.mark.parametrize("suffix", ["article?token=fixture", "reset/fixture"])
def test_google_news_does_not_follow_secret_publisher_links(monkeypatch, suffix):
    async def publisher_url(*args):
        return "https://publisher.example.org/" + suffix

    async def unexpected(*args, **kwargs):
        pytest.fail("the secret destination was requested")

    monkeypatch.setattr(google_news, "publisher_url", publisher_url)
    monkeypatch.setattr(fetch_mod, "_load_once", unexpected)
    page = run(fetch_mod._read(SimpleNamespace(config=config(), http=None), GN_LINK, "de", False))
    assert page.error.startswith("refused") and "fixture" not in str(page)


def test_a_google_news_link_to_an_onion_address_is_not_read(monkeypatch):
    async def publisher_url(http, url, lang):
        return "http://" + "e" * 56 + ".onion/story"

    async def through_tor(*a, **kw):
        raise AssertionError("an engine's answer started tor")

    monkeypatch.setattr(google_news, "publisher_url", publisher_url)
    monkeypatch.setattr(fetch_mod, "_onion", through_tor)
    page = asyncio.run(fetch_mod._read(SimpleNamespace(config=SimpleNamespace(), http=None), GN_LINK, "de", False))
    assert (page.url, page.text) == (GN_LINK, "")
    assert page.error == ("refused: the google news link leads to an onion address, which is read through tor only "
                          "when it is asked for itself")


def test_a_page_whose_own_address_is_an_onion_one_is_never_cached(monkeypatch):
    async def read(rt, url, lang, raw):
        return Page(url="http://" + "e" * 56 + ".onion/story", status=200, text="the story " * 50)

    monkeypatch.setattr(fetch_mod, "_read", read)
    rt = SimpleNamespace(config=config(), cache=NullCache())
    key = fetch_mod._cache_key(GN_LINK, "de", False, "auto")
    page = asyncio.run(fetch_mod._read_page(rt, key, GN_LINK, "de", False, "auto", True))
    assert page.text == "the story " * 50 and rt.cache.puts == []


# -- the open copy and the fetch's deadline ----------------------------------------------

THIN_ARTICLE = Page(url="https://doi.org/10.1000/x", status=200, text="Abstract " * 100,
                    tried=["direct: http 403", "jina: thin"])


def _thin_article(monkeypatch, resolve):
    async def load(rt, url, lang, raw, **kw):
        return THIN_ARTICLE

    monkeypatch.setattr(fetch_mod, "_load_once", load)
    monkeypatch.setattr(papers, "resolve", resolve)
    rt = SimpleNamespace(config=config(FETCH_DEADLINE_S=2), cache=NullCache())
    return asyncio.run(fetch_mod._read_page(rt, "key", THIN_ARTICLE.url, "en", False, "auto", True))


def test_the_open_copy_gets_what_is_left_of_the_fetchs_time_and_the_page_survives(monkeypatch):
    async def resolve(rt, ident, read, read_raw=None, skip=(), found=None):
        found.tried.append("openalex: no open location (closed)")
        found.step = "semantic scholar"
        await asyncio.sleep(30)  # a registry that does not answer

    monkeypatch.setattr(fetch_mod, "DEADLINE_MARGIN_S", 0.5)
    monkeypatch.setattr(fetch_mod, "RESCUE_MIN_LEFT_S", 0.5)
    page = _thin_article(monkeypatch, resolve)
    assert (page.error, page.text) == ("", "Abstract " * 100)
    assert page.tried == ["direct: http 403", "jina: thin", "article page: https://doi.org/10.1000/x: thin: 900 "
                          "characters, an abstract page or a stub", "openalex: no open location (closed)"]
    # the search asks the shadow libraries too: "a copy", as its other replies name what was searched
    assert page.notes == ["the search for a copy of doi 10.1000/x stopped at the fetch's deadline "
                          "(FETCH_DEADLINE_S) while asking semantic scholar; tried names the routes that failed before"]
    assert page.partial is True


def test_no_open_copy_is_looked_for_when_the_page_took_the_fetchs_time(monkeypatch):
    async def resolve(*a, **kw):
        raise AssertionError("an open copy was looked for")

    page = _thin_article(monkeypatch, resolve)
    assert (page.error, page.text, page.tried) == ("", "Abstract " * 100, ["direct: http 403", "jina: thin"])
    assert page.notes == ["no open copy was looked for: the page's own routes took the fetch's time "
                          "(FETCH_DEADLINE_S)"]
    # partial, so not cached: the page was kept a day without its open copy
    assert page.partial is True


# -- where a link leads: doi links, sites, sign-in forms, pdf.js viewers -------------------------

def test_a_doi_link_that_leads_to_its_publisher_gets_no_note_that_it_may_be_gone():
    rt = rt_with()
    doi, short = "https://doi.org/10.1000/xyz.1", "https://bit.ly/3abc"
    serve(rt, {doi: lambda n: Resp("https://www.publisher.example/article/xyz.1", 200, html_page(ARTICLE)),
               "http://dx.doi.org/10.1000/xyz.1": lambda n: Resp("https://www.publisher.example/article/xyz.1", 200,
                                                                html_page(ARTICLE)),
               short: lambda n: Resp("https://www.other.example/post/1", 200, html_page(ARTICLE))})
    for link in (doi, "http://dx.doi.org/10.1000/xyz.1"):
        page = asyncio.run(fetch_mod._load_once(rt, link, "en", False))
        assert (page.via, page.notes) == ("https://www.publisher.example/article/xyz.1", [])
    page = asyncio.run(fetch_mod._load_once(rt, short, "en", False))
    assert page.notes[0].startswith("the link led to a page of another site, https://www.other.example/post/1: ")


def test_citation_authors_come_with_their_entities_decoded():
    # springer writes its authors' names with entities: "M&#248;ller" (2026-11-28)
    page = doc(f'<html><head><title>T</title><meta name="citation_author" content="M&#248;ller, Anna">'
               f'<meta content="Ng &amp; Li" name="citation_author"></head><body><article><p>{ARTICLE}</p></article>'
               f'</body></html>')
    assert page.author == "Møller, Anna; Ng & Li"


def test_a_link_that_lands_on_a_sites_page_is_read_by_that_sites_routes(monkeypatch):
    # a doi link landed on a pub2web article and was read as the shell its script fills (2026-11-28)
    rt = rt_with()
    doi, article = "https://doi.org/10.2807/x.1", "https://www.journal.example/content/10.2807/x.1"
    loads = serve(rt, {doi: lambda n: Resp(article, 200, html_page("Full text loading... " + "menu " * 100))})
    read = []

    async def reader(rt_, url, lang):
        read.append(url)
        return Page(url=url, via="https://www.journal.example/deliver/x.1.html", status=200, kind="article", text=ARTICLE)

    journal = SiteRoutes("journal", ("journal.example",), (fetch_mod.sites.Api("journal reader", reader),))
    monkeypatch.setattr(fetch_mod.sites, "match", lambda url: journal if "journal.example" in url else None)
    page = asyncio.run(fetch_mod._read(rt, doi, "en", False))
    assert (page.url, page.via, page.text) == (doi, "https://www.journal.example/deliver/x.1.html", ARTICLE)
    assert page.notes == [f"the link led to {article}, read as journal pages are"]
    assert read == [article] and [load["url"] for load in loads.loads] == [doi]
    # a raw read is the source of the page it landed on
    raw = asyncio.run(fetch_mod._read(rt, doi, "en", True))
    assert raw.kind == "raw" and raw.via == article and read == [article]
    # nor is a page whose site has no route for it handed over, to be loaded again
    other = SiteRoutes("journal", ("journal.example",), (fetch_mod.sites.Api("journal reader", reader,
                                                                              applies=lambda parts: False),))
    monkeypatch.setattr(fetch_mod.sites, "match", lambda url: other if "journal.example" in url else None)
    loads.pages["https://short.example/x"] = lambda n: Resp(article, 200, html_page(ARTICLE))
    page = asyncio.run(fetch_mod._read(rt, "https://short.example/x", "en", False))
    assert (page.via, page.text, read) == (article, ARTICLE.strip(), [article])
    assert [load["url"] for load in loads.loads] == [doi, doi, "https://short.example/x"]


def test_a_site_routes_page_keeps_what_it_tried_after_the_routes_that_failed_before_it(monkeypatch):
    # a paywalled pub2web article's open copy named every route it asked in tried, and the reply said "see tried"
    # over an empty list (seen live 2026-11-28)
    async def failing(rt_, url, lang):
        raise fetch_mod.sites.ApiError("http 503", 503)

    async def reader(rt_, url, lang):
        return Page(url=url, status=200, kind="article", text=ARTICLE, tried=["openalex: no open location (closed)"])

    journal = SiteRoutes("journal", ("journal.example",), (fetch_mod.sites.Api("journal api", failing),
                                                           fetch_mod.sites.Api("journal reader", reader)))
    monkeypatch.setattr(fetch_mod.sites, "match", lambda url: journal)
    page = asyncio.run(fetch_mod._read(SimpleNamespace(config=config()), "https://journal.example/a/1", "en", False))
    assert (page.text, page.tried) == (ARTICLE, ["journal api: http 503", "openalex: no open location (closed)"])


def test_a_redirect_to_a_sign_in_page_is_a_wall_for_the_archives_first():
    # guidetopharmacology.org's pages went to its login form at http 200 and came back as the page (2026-11-28)
    rt = rt_with()
    url = "https://www.guidetopharmacology.org/GRAC/LigandDisplayForward?ligandId=9039"
    login = "https://www.guidetopharmacology.org/login.jsp"
    serve(rt, {url: lambda n: Resp(login, 200, html_page("Login to GtoPdb. Forgot your password?", "GtoPdb Login"))})
    page = asyncio.run(fetch_mod._load_once(rt, url, "en", False))
    assert page.error == (f"blocked: the link led to a sign-in page, {login}, not the page: the site wants its "
                          f"readers signed in; an archive may hold the page")
    assert fetch_mod.rescuable(page) and page.via == login
    routes = [label for label, _ in fetch_mod._rescue_routes(rt, url, "en", False, False, page)]
    assert routes[:2] == ["wayback", "archive.today"] and "warmup" in routes


AUTOOPT_CHECK = Path(__file__).parent / "pages" / "autoopt" / "check.html"


def test_a_redirect_to_a_check_for_robots_is_a_wall_for_the_archives_first():
    # autoopt.ru's pages went to its captcha at /site/check?return_url=<the page's path>, http 200, 1,770 characters
    # titled "Проверка", and came back as the page (eval obscure-yazda-267-nozzle, 2026-11-28)
    rt = rt_with()
    url = "https://www.autoopt.ru/articles/products/480200"
    check = "https://www.autoopt.ru/site/check?return_url=%2Farticles%2Fproducts%2F480200"
    serve(rt, {url: lambda n: Resp(check, 200, AUTOOPT_CHECK.read_bytes())})
    page = asyncio.run(fetch_mod._load_once(rt, url, "ru", False))
    assert page.error == (f"blocked: the link led to a check for robots, {check}, not the page: the site sends its "
                          f"visitors back to the page after its check; an archive may hold the page")
    assert fetch_mod.rescuable(page) and page.via == check
    routes = [label for label, _ in fetch_mod._rescue_routes(rt, url, "ru", False, False, page)]
    assert routes[:2] == ["wayback", "archive.today"] and "jina reader" in routes
    # a copy of the check under the page's own address, as a reader brings it, is a wall by its words
    copy = fetch_mod._document(url, url, 200, "text/html", AUTOOPT_CHECK.read_bytes(), "", False)
    assert copy.error == "blocked: the page is a bot wall ('confirm that you are not a robot'), not the content"


@pytest.mark.parametrize("text, wall", [
    ("В целях безопасности. Просим вас подтвердить, что вы не робот. Затем вы сможете войти.", "что вы не робот"),
    ("For security purposes. Please confirm that you’re not a robot.", "confirm that you're not a robot"),
    # a form's button and a page about robots are no check
    ("Отзыв о пылесосе. Робот убирает быстро. Я не робот, но пишу коротко.", None),
], ids=["ru", "en", "no check"])
def test_a_check_for_robots_is_known_by_its_words(text, wall):
    assert fetch_mod._wall(f"<p>{text}</p>", text) == wall


@pytest.mark.parametrize("asked, final, wall", [
    ("https://e.org/a/1", "https://e.org/site/check?return_url=%2Fa%2F1", True),
    ("https://e.org/a/1?id=2", "https://e.org/captcha.php?back=%2Fa%2F1%3Fid%3D2", True),
    ("https://e.org/a/1", "https://e.org/human-verification?next=https%3A%2F%2Fe.org%2Fa%2F1", True),
    # a check that names no page, or another one; a page whose address names a check word in part; the same page
    ("https://e.org/a/1", "https://e.org/site/check", False),
    ("https://e.org/a/1", "https://e.org/site/check?return_url=%2Fb%2F2", False),
    ("https://e.org/a/1", "https://e.org/robot-vacuum-2000?ref=%2Fa%2F1", False),
    ("https://e.org/a/1", "https://e.org/checkout?return_url=%2Fa%2F1", False),
    ("https://e.org/check?return_url=%2Fa", "https://e.org/check?return_url=%2Fa", False),
])
def test_a_check_for_robots_is_known_by_its_address(asked, final, wall):
    assert fetch_mod._sent_to_check(asked, final) is wall


@pytest.mark.parametrize("asked, final, title, wall", [
    ("https://e.org/a/1", "https://e.org/users/sign_in", "Example", True),
    ("https://e.org/a/1", "https://e.org/account?next=/a/1", "Sign in to Example · Example", True),
    ("https://e.org/a/1", "https://e.org/account", "Example Login", True),
    ("https://e.org/a/1", "https://e.org/konto", "Anmelden | Example", True),
    # an article that moved, a link to the form itself, a page nothing sent anywhere, a word in a path
    ("https://e.org/a/1", "https://e.org/a/1/", "Login security: ten tips", False),
    ("https://e.org/login", "https://e.org/login/", "Login", False),
    ("https://e.org/a/1", "https://e.org/a/1", "Log in", False),
    ("https://e.org/a/1", "https://e.org/blog/the-login-experience", "Notes", False),
])
def test_a_sign_in_form_is_known_by_its_address_or_its_title(asked, final, title, wall):
    assert fetch_mod._signed_out(asked, final, title) is wall


def test_a_pdfjs_viewer_address_is_read_as_the_pdf_it_shows(monkeypatch):
    # open journal systems embeds pdf.js; its viewer page held only the viewer's buttons for the browser (2026-11-28)
    pdf = "https://journal.example/index.php/j/article/download/12/34"
    viewer = ("https://journal.example/plugins/generic/pdfJsViewer/pdf.js/web/viewer.html?file="
              "https%3A%2F%2Fjournal.example%2Findex.php%2Fj%2Farticle%2Fdownload%2F12%2F34")
    assert fetch_mod._viewed_pdf(viewer) == pdf
    assert fetch_mod._viewed_pdf("https://e.org/pdfjs/web/viewer.html?file=../files/a.pdf#page=2") == \
        "https://e.org/pdfjs/files/a.pdf"
    assert fetch_mod._viewed_pdf("https://e.org/viewer.html") == fetch_mod._viewed_pdf("https://e.org/a?file=b.pdf") == ""
    loaded = []

    async def load_once(rt, url, lang, raw, *a, **kw):
        loaded.append(url)
        return Page(url=url, status=200, kind="pdf", text="the article text")

    monkeypatch.setattr(fetch_mod, "_load_once", load_once)
    page = asyncio.run(fetch_mod._read(SimpleNamespace(config=config(), http=None), viewer, "en", False))
    assert loaded == [pdf] and (page.url, page.via, page.text) == (viewer, pdf, "the article text")
    assert page.notes == [f"the pdf that the pdf.js viewer at this address shows, read from {pdf}"]


# -- data pages: json, or a site's prose ---------------------------------------------------------

def test_a_data_page_of_prose_is_paged_and_focused_as_text(monkeypatch):
    # instagram's, tiktok's, youtube's, quora's and kinopoisk's data pages are prose: cut, each got "the json does
    # not parse again", and no focus (2026-11-28)
    prose = Page(url="https://www.instagram.com/p/x/", status=200, kind="data",
                 text="".join(f"comment {i}: a line about the caption\n" for i in range(200)))
    reply = fetch_mod._reply(prose, False, 0, 1000)
    assert reply.truncated and reply.text == prose.text[:reply.chars_returned] and reply.chars_returned <= 1000
    assert reply.notes == [f"cut at max_chars 1000: 0-{reply.chars_returned} of {len(prose.text)} characters; "
                           f"offset={reply.chars_returned} reads on"]
    data = Page(url="https://shop.example/item", status=200, kind="data", text=json.dumps({"jsonld": [{"name": "Kettle"}]}))
    assert fetch_mod.holds_json(data) and not fetch_mod.holds_json(prose)
    assert json.loads(fetch_mod._reply(data, False, 0, 1000).text) == {"jsonld": [{"name": "Kettle"}]}

    async def page(rt, url, lang, raw, route, rescue, fresh):
        return prose, False

    monkeypatch.setattr(fetch_mod, "_page", page)
    focused = asyncio.run(fetch_mod.fetch(SimpleNamespace(config=config()), prose.url, max_chars=300, focus="comment 7"))
    # its passages, each marked with its offset
    assert focused.text.startswith("[at 0] comment 0") and "comment 7: a line about the caption" in focused.text
    assert not any("json" in n for n in focused.notes)


# -- the rescue chain's speed (2026-11-30) ------------------------------------------------

def test_a_site_route_on_the_page_itself_leaves_the_rescues_to_the_end(monkeypatch):
    # the route loaded the page with its rescues, and _read rescued it again once the race was lost: browser,
    # wayback and archive.today ran twice each (repro 2026-11-30)
    rt = rt_with()
    shop = SiteRoutes("shop", ("shop.example",), (fetch_mod.sites.Load("the page", lambda parts: parts.geturl()),))
    monkeypatch.setattr(fetch_mod.sites, "match", lambda url: shop)

    async def load_once(rt_, url, lang, raw, short=False, profile=None, spaced=True, gone=None):
        return Page(url=url, status=403, error="http 403")

    rescues = []

    async def rescue(rt_, url, lang, raw, short, first, tried, beat=None):
        rescues.append(url)
        return first

    monkeypatch.setattr(fetch_mod, "_load_once", load_once)
    monkeypatch.setattr(fetch_mod, "_rescue", rescue)
    page = run(fetch_mod._read(rt, "https://shop.example/item/1", "en", False))
    assert page.error and rescues == ["https://shop.example/item/1"]


def test_a_refusal_asks_two_profiles_of_other_tls_families_spaced():
    rt = rt_with(FETCH_RESCUE=["profiles"], IMPERSONATE="chrome",
                 IMPERSONATE_FALLBACKS=["edge", "safari", "safari_ios", "chrome_android", "firefox", "tor"])
    refused = Page(url="u", status=403, error="http 403")
    assert _route_labels(rt, "https://walled.example/a", refused) == ["profile safari", "profile firefox"]


def test_each_rescue_profile_waits_its_jitter_first(monkeypatch):
    rt = rt_with(JITTER_S=(0.7, 0.9))
    slept, loaded = [], []

    async def sleep(s):
        slept.append(s)

    async def load_once(rt_, url, lang, raw, short=False, profile=None, spaced=True, gone=None):
        loaded.append((profile, len(slept)))
        return Page(url=url, text=ARTICLE)

    monkeypatch.setattr(fetch_mod.asyncio, "sleep", sleep)
    monkeypatch.setattr(fetch_mod, "_load_once", load_once)
    run(fetch_mod._profile_load(rt, "https://walled.example/a", "en", False, False, "safari"))
    assert loaded == [("safari", 1)] and 0.7 <= slept[0] <= 0.9


def test_a_host_whose_profiles_all_failed_is_not_asked_under_them_again(monkeypatch):
    rt = rt_with(FETCH_RESCUE=["profiles", "jina"], IMPERSONATE_FALLBACKS=["safari", "firefox"])
    loads = []

    async def load_once(rt_, url, lang, raw, short=False, profile=None, spaced=True, gone=None):
        loads.append(profile)
        return Page(url=url, status=403, error="http 403")

    async def jina(rt_, url):
        return Page(url=url, error="jina: http 451")

    monkeypatch.setattr(fetch_mod, "_load_once", load_once)
    monkeypatch.setattr(fetch_mod, "_jina", jina)
    first = Page(url="https://walled.example/a", status=403, error="http 403")
    run(fetch_mod._rescue(rt, first.url, "en", False, False, first, []))
    assert loads == ["safari", "firefox"]
    page = run(fetch_mod._rescue(rt, "https://walled.example/b", "en", False, False, first, []))
    assert loads == ["safari", "firefox"]
    assert page.tried[0].startswith("profiles: not asked: every other browser profile failed on walled.example")
    # another host, and the same host an hour later, are asked again
    run(fetch_mod._rescue(rt, "https://other.example/a", "en", False, False, first, []))
    monkeypatch.setattr(fetch_mod, "PROFILES_FAILED_TTL_S", 0)
    run(fetch_mod._rescue(rt, "https://walled.example/c", "en", False, False, first, []))
    assert loads == ["safari", "firefox"] * 3


def test_the_reader_is_begun_early_and_wins_while_a_profile_is_slow(monkeypatch):
    rt = rt_with(FETCH_RESCUE=["profiles", "jina"], IMPERSONATE_FALLBACKS=["safari", "firefox"])
    monkeypatch.setattr(fetch_mod, "HEDGE_AFTER_S", 0.05)
    cancelled = []

    async def slow_profile(rt_, url, lang, raw, short=False, profile=None, spaced=True, gone=None):
        try:
            await asyncio.sleep(5)
        except asyncio.CancelledError:
            cancelled.append(profile)
            raise
        return Page(url=url, status=403, error="http 403")

    async def jina(rt_, url):
        return Page(url=url, via="https://r.jina.ai/" + url, text=ARTICLE)

    monkeypatch.setattr(fetch_mod, "_load_once", slow_profile)
    monkeypatch.setattr(fetch_mod, "_jina", jina)
    first = Page(url="https://walled.example/a", status=403, error="http 403")

    async def timed():
        started = time.monotonic()
        return await fetch_mod._rescue(rt, first.url, "en", False, False, first, []), time.monotonic() - started

    page, took = run(asyncio.wait_for(timed(), 20))
    # one after another: two profiles of 5 s each before the reader
    assert not page.error and page.via.startswith("https://r.jina.ai/") and took < 2
    assert cancelled == ["safari"]


def test_the_wayback_index_is_asked_early_and_its_copies_in_turn(monkeypatch):
    rt = rt_with(FETCH_RESCUE=["profiles", "wayback"], IMPERSONATE_FALLBACKS=["safari"])
    monkeypatch.setattr(fetch_mod, "HEDGE_AFTER_S", 0.05)
    events = []

    async def load_once(rt_, url, lang, raw, short=False, profile=None, spaced=True, gone=None):
        if profile:
            await asyncio.sleep(0.3)
            events.append("profile done")
            return Page(url=url, status=403, error="http 403")
        events.append("copy read")
        return Page(url=url, via=url, text=ARTICLE)

    async def captures(rt_, url):
        events.append("index asked")
        return [("20250101000000", url, None)], ""

    monkeypatch.setattr(fetch_mod, "_load_once", load_once)
    monkeypatch.setattr(fetch_mod, "_wayback_captures", captures)
    first = Page(url="https://walled.example/a", status=403, error="http 403")
    page = run(asyncio.wait_for(fetch_mod._rescue(rt, first.url, "en", False, False, first, []), 10))
    assert not page.error and "2025-01-01" in " ".join(page.notes)
    assert events == ["index asked", "profile done", "copy read"]


def test_a_page_asked_twice_in_one_call_is_read_once(monkeypatch):
    reads = []

    async def read_page(rt, key, url, lang, raw, route, rescue, waited_s=0.0):
        reads.append(url)
        return Page(url=url, status=403, error="blocked: http 403")

    monkeypatch.setattr(fetch_mod, "_read_page", read_page)
    rt = SimpleNamespace(config=config(), cache=NullCache())

    async def twice():
        with fetch_mod.one_call():
            a = await fetch_mod.fetch(rt, "https://walled.example/a")
            b = await fetch_mod.fetch(rt, "https://walled.example/a")
        # a new call reads it again: a failure is not kept past its call
        c = await fetch_mod.fetch(rt, "https://walled.example/a")
        return a, b, c

    a, b, c = run(twice())
    assert a.error == b.error == c.error == "blocked: http 403"
    assert reads == ["https://walled.example/a"] * 2


# -- an article page behind a wall: its rescues race its open copy ----------------------

_ARTICLE = "https://www.sciencedirect.com/science/article/pii/S0003986124001917"
_WALL = fetch_mod.Page(url=_ARTICLE, error="http 403 (cf-mitigated: challenge)", tried=["direct (chrome): http 403"])
_PAPER = "Erdafitinib resistance arises from FGFR3 gatekeeper mutations. " * 200


def _race(monkeypatch, rescue_s, rescued, copy_s, copied):
    stopped = []

    async def slow(seconds, page, name):
        try:
            await asyncio.sleep(seconds)
        except asyncio.CancelledError:
            stopped.append(name)
            raise
        return page

    monkeypatch.setattr(fetch_mod, "_rescued", lambda *a, **k: slow(rescue_s, rescued, "rescue"))
    monkeypatch.setattr(papers, "open_copy", lambda *a, **k: slow(copy_s, copied, "copy"))
    started = time.monotonic()
    page = run(fetch_mod._article_race(SimpleNamespace(), _ARTICLE, "en", _WALL))
    return page, stopped, time.monotonic() - started


def test_an_open_copy_found_first_wins_over_a_slow_rescue(monkeypatch):
    # cloudflare's wall on sciencedirect took a research page's whole 45 s and no open copy was looked for (2026-11-30)
    copy = fetch_mod.Page(url=_ARTICLE, via="https://pmc.ncbi.nlm.nih.gov/articles/PMC1/", text=_PAPER)
    page, stopped, took = _race(monkeypatch, 5.0, _WALL, 0.05, copy)
    assert page.via == "https://pmc.ncbi.nlm.nih.gov/articles/PMC1/" and stopped == ["rescue"] and took < 1.0


def test_a_rescue_that_reads_the_article_wins_and_a_wall_for_both_keeps_every_route(monkeypatch):
    read = fetch_mod.Page(url=_ARTICLE, via="jina", text=_PAPER)
    page, stopped, _ = _race(monkeypatch, 0.05, read, 5.0, _WALL)
    assert page.via == "jina" and stopped == ["copy"]
    walled = _WALL.model_copy(update={"tried": ["browser: still a bot wall"]})
    nothing = _WALL.model_copy(update={"tried": ["openalex: no open location"]})
    page, _, _ = _race(monkeypatch, 0.05, walled, 0.1, nothing)
    assert page.error and page.tried == ["browser: still a bot wall", "openalex: no open location"]


def test_a_brave_result_link_reads_the_page_it_leads_to(monkeypatch):
    # fetched as it was, the link answered brave's "check this link" page and went on to the archives (2026-11-29)
    link = "https://search.brave.com/go/v1/AbCdToken"
    sent = []

    class Http:
        async def request(self, name, method, url, **kw):
            sent.append((name, url, kw["referer"], kw["allow_redirects"]))
            return SimpleNamespace(status_code=302, text="", headers={"location": "https://tokio.rs/tokio/tutorial"})

    async def read(rt, url, lang, raw):
        return fetch_mod.Page(url=url, text="Tokio tutorial")

    monkeypatch.setattr(fetch_mod, "_read", read)
    page = run(fetch_mod._brave_redirect(SimpleNamespace(http=Http()), link, "en", False))
    assert page.url == "https://tokio.rs/tokio/tutorial" and page.notes == [f"the page behind brave's result link {link}"]
    assert sent == [("brave", link, "https://search.brave.com/search", False)]

    class Interstitial(Http):
        async def request(self, name, method, url, **kw):
            return SimpleNamespace(status_code=200, headers={},
                                   text='<html><a class="destination" href="https://docs.rs/tokio">docs.rs</a></html>')

    assert run(fetch_mod._brave_redirect(SimpleNamespace(http=Interstitial()), link, "en", False)).url == "https://docs.rs/tokio"
    assert fetch_mod._brave_link(link) and not fetch_mod._brave_link("https://search.brave.com/search?q=x")

    class Onion(Http):
        async def request(self, name, method, url, **kw):
            return SimpleNamespace(status_code=302, text="", headers={"location": "http://" + "a" * 56 + ".onion/"})

    page = run(fetch_mod._brave_redirect(SimpleNamespace(http=Onion()), link, "en", False))
    assert page.error.startswith("refused: brave's result link leads to an onion address")


def test_a_token_in_the_path_goes_to_no_archive_or_reader(monkeypatch):
    # only query names and logins were judged: a share link's key in its path went to web.archive.org,
    # archive.today and r.jina.ai on a rescue (security review 2026-12-01)
    rt = rt_with(FETCH_RESCUE=["wayback", "archive_today", "jina"])
    sent = []

    async def third_party(*a, **kw):
        sent.append(a)
        return Page(url="u", error="should not be asked")

    for name in ("_wayback", "_archive_today", "_jina"):
        monkeypatch.setattr(fetch_mod, name, third_party)
    first = Page(url="u", status=403, error="http 403")
    for url in ("https://docs.google.com/document/d/1BxiMVs0XRA5nFMdKvBdBZjgmUUqptlbs74OgvE2upms/edit",
                "https://www.dropbox.com/s/a1b2c3d4e5f6g7h/plan.pdf",
                "https://discord.com/api/webhooks/123456789012345678/AbCdEf-gh_ij",
                "https://shop.example/account/reset/k3j4h5g6",
                "https://cdn.example/sig/Zk9mQ2xvdWQxMjM0NTY3ODkw/img.png"):
        routes = fetch_mod._rescue_routes(rt, url, "en", False, False, first)
        pages = [asyncio.run(make()) for _, make in routes]
        assert [label for label, _ in routes] == ["wayback", "archive.today", "jina reader"], url
        assert [p.error for p in pages] == [
            "not asked: the url carries a login, a parameter named like a secret or a token in its path, which "
            f"{to} is never sent" for to in ("web.archive.org", "archive.today", "the jina reader")], url
        for route in ("wayback", "archive_today"):
            forced = asyncio.run(fetch_mod._forced(rt, url, "en", False, route))
            assert forced.error.startswith("refused: the url holds a token in its path"), (url, route)
    assert sent == []
    # an article's address still goes there
    routes = fetch_mod._rescue_routes(rt, "https://e.org/blog/getting-started-2024-guide", "en", False, False, first)
    asyncio.run(routes[0][1]())
    assert len(sent) == 1


@pytest.mark.parametrize("url", [
    "http://ftp.example.com/pub/manuals/0445110183-DLLA150P1566.pdf",
    "http://example.com/datasheets/LM2596S-ADJ_datasheet_rev3.pdf",
    "https://invensense.example/wp-content/uploads/2015/02/RM-MPU-6000A-00v4.2.pdf",
    "http://example.com/uploads/2009/03/IMG_20090312_142355.jpg",
    "http://example.com/wp-content/uploads/2011/05/Bedienungsanleitung_XR500_DE.pdf",
    "https://example.com/catalog/6ES7214-1AG40-0XB0",
    "https://www.reddit.com/r/x/comments/1w7hwco/asrock_pg_riptide_wifi_b650e_updated_to_443_bios/",
    "https://github.com/u/r/blob/0123456789abcdef0123456789abcdef01234567/src/main.c",
    "https://web.archive.org/web/20090312000000id_/http://example.com/a.pdf",
    "https://www.sciencedirect.com/science/article/pii/S0022283609001234",
    "https://doi.org/10.1056/nejm199707103370204",
    "https://example.com/ssd-specs/hp-fx900-pro-2-tb",
    "http://example.com.cn/zcfg/t20241017_23395744.htm",
    "https://example.com/docs/%E6%95%B0%E6%8D%AE%E6%89%8B%E5%86%8C-v2.pdf",
    "https://example.com/docs/Datenblatt%20f%C3%BCr%20XR500%20Revision%202.pdf",
])
def test_an_ordinary_document_address_is_no_token(url):
    # part numbers, dated file names, percent-encoded titles, a git sha, a wayback stamp and a pii were taken
    # for tokens: 909 of 943 logged addresses, so the archives were never asked for them (audit 2026-12-08)
    assert not fetch_mod._token_path(url)


@pytest.mark.parametrize("url", [
    "https://e.example/files/QwErTyUiOpAsD-123456",
    "https://e.example/files/abcd-1a2b3c4d5e6f7a8b",
    "https://e.example/files/JBSWY3DPEHPK3PXPQ7",
    "https://e.example/dl/0123456789abcdef0123456789abcdef01234567/report.pdf",
    "https://e.example/activate/ABCD1-EFGH2-JKLM3-NPQR4",
    "https://e.example/key/ABC12-DEF34-GHJ56/file.zip",
    "https://e.example/share/550e8400-e29b-41d4-a716-446655440000",
    "https://e.example/f/a1b2c3-d4e5f6-g7h8i9/doc.pdf",
])
def test_a_random_token_in_the_path_stays_a_token(url):
    assert fetch_mod._token_path(url)


def test_the_rescue_that_read_a_host_goes_first_there_until_it_fails(monkeypatch):
    calls, reads = [], ["browser"]

    def routes(rt, url, lang, raw, short, first, thin=False):
        def route(label):
            async def go(*_):
                calls.append(label)
                if label in reads:
                    return fetch_mod.Page(url=url, text="the article's own text, long enough to count. " * 40)
                return fetch_mod.Page(url=url, status=403, error="blocked: http 403")
            return label, go
        return [route(label) for label in ("profile safari", "jina reader", "browser", "wayback")]

    class Cache(MemCache):
        async def get(self, key, ttl):
            asked.append(ttl)
            return await super().get(key, ttl)

    asked = []
    monkeypatch.setattr(fetch_mod, "_rescue_routes", routes)
    rt = SimpleNamespace(config=config(FETCH_LEARN_TTL_S=3600), cache=Cache(), http=type("Http", (), {})())

    def rescue(url):
        calls.clear()
        first = fetch_mod.Page(url=url, status=403, error="blocked: http 403")
        return run(fetch_mod._rescue(rt, url, None, False, False, first, []))

    page = rescue("https://w.example/a")
    assert calls == ["profile safari", "jina reader", "browser"] and not page.error
    assert asked == [3600]
    # the browser read w.example: it goes first there, and the page says why
    page = rescue("https://w.example/b")
    assert calls == ["browser"] and not page.error
    assert page.notes[-1] == ("rescue: browser went first, as it read w.example before (FETCH_LEARN_TTL_S; route "
                              "forces another)")
    assert rescue("https://other.example/a") and calls == ["profile safari", "jina reader", "browser"]
    # the site changed: the browser fails, an archive reads the page; an archive's copy is not learned
    reads[:] = ["wayback"]
    page = rescue("https://w.example/c")
    assert calls == ["browser", "profile safari", "jina reader", "wayback"]
    assert page.notes[-1] == "rescue: browser, which read w.example before, did not read it this time; forgotten"
    rescue("https://w.example/d")
    assert calls == ["profile safari", "jina reader", "browser", "wayback"]
    # every rescue fails: nothing is learned; 0 learns nothing
    reads[:] = ["jina reader"]
    rescue("https://w.example/e")
    assert rescue("https://w.example/f") and calls == ["jina reader"]
    reads[:] = []
    rescue("https://w.example/g")
    assert calls[0] == "jina reader"
    rescue("https://w.example/h")
    assert calls == ["profile safari", "jina reader", "browser", "wayback"]
    rt.config.FETCH_LEARN_TTL_S = 0
    reads[:] = ["browser"]
    rescue("https://n.example/a")
    assert rescue("https://n.example/b").notes == [] and calls == ["profile safari", "jina reader", "browser"]


def test_a_learned_rescue_is_kept_unless_it_ran_and_failed(monkeypatch):
    calls, puts = [], []
    kept_back = fetch_mod._kept_back("https://w.example/a", "the jina reader")

    def routes(rt, url, lang, raw, short, first, thin=False):
        async def go(label):
            calls.append(label)
            return fetch_mod.Page(url=url, text="the article's own text, long enough to count. " * 40)
        out = [(label, lambda label=label: go(label)) for label in ("profile safari", "browser")]
        return [*out, ("jina reader", kept_back)] if "secret" in url else out

    class Cache(MemCache):
        async def put(self, key, value):
            puts.append(value)
            await super().put(key, value)

    monkeypatch.setattr(fetch_mod, "_rescue_routes", routes)
    rt = SimpleNamespace(config=config(FETCH_LEARN_TTL_S=3600), cache=Cache({"rescue-route:w.example": "browser"}),
                         http=type("Http", (), {})())

    def rescue(url, status=403, deadline=False):
        calls.clear()
        puts.clear()

        async def go():
            if deadline:
                fetch_mod._DEADLINE.set(asyncio.get_running_loop().time())
            first = fetch_mod.Page(url=url, status=status, error=f"http {status}" if status >= 500 else f"blocked: http {status}")
            return await fetch_mod._rescue(rt, url, None, False, False, first, [])
        return run(go())

    # a read of the learned rescue puts it again, so its age starts over
    assert not rescue("https://w.example/a").error and calls == ["browser"] and puts == ["browser"]
    # the deadline stopped every rescue before it began: that proves nothing, the browser stays learned
    assert rescue("https://w.example/b", deadline=True).error and calls == [] and puts == []
    # a failing origin (5xx) sends the archives first, so the learned order is not used
    rescue("https://w.example/c", status=503)
    assert calls == ["profile safari"]
    assert rt.cache.data["rescue-route:w.example"] == "profile safari"
    # a stand-in that sends nothing is never put first, though its label was learned
    rt.cache.data["rescue-route:w.example"] = "jina reader"
    page = rescue("https://w.example/secret")
    assert calls == ["profile safari"] and not [n for n in page.notes if n.startswith("rescue:")]
