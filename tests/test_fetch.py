"""offline tests of fetch.py: tolls on a load, weak answers and the rescues,
the archives and jina, documents, feeds and sitemaps, the cache, fetch_many. no network:
navigate, the tolls and the routes are stand-ins.
run: uv run --frozen pytest -q tests/test_fetch.py"""

import asyncio
import gzip
import io
import json
import socket
import time
import zipfile
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qsl, urlsplit

import pytest
from curl_cffi.requests.exceptions import DNSError, RequestException

from tests.helpers import GN_LINK, MemCache, NullCache, W, calls_of, config, make_pdf, quick, run
from weltsuche import fetch as fetch_mod
from weltsuche import net, onion, papers, tolls
from weltsuche.engines import google_news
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
        return None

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
    serve(rt, {u: (lambda i: lambda n: toll_resp(urls[i], 200, f'<meta http-equiv="refresh" content="0; url=/{i + 1}">'))(i)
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

    def broken(text, focus, max_chars):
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
    assert any(n.startswith("cut at the budget of this fetch_many (42 pages") and f"offset={first.next_offset}" in n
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

    rt = SimpleNamespace(config=config(), cache=cache, http=SimpleNamespace(navigate=navigate),
                         onion=SimpleNamespace(load=load))
    monkeypatch.setattr(fetch_mod, "_rescue", rescue)
    reply = run(fetch_mod.fetch(rt, ONION))
    # through tor only (onion.Onion.load), the refusal as tor words it
    assert reply.error == "tor is starting: bootstrapped 5% (conn); call again in 15 s"
    assert loads == [ONION]
    assert cache.gets == [] and cache.puts == []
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
    assert "jina reader" not in _labels(url) and "wayback" in _labels(url)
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
    binary = b"\x89PNG\r\n\x1a\n\0\0" + b"x" * 5000
    assert not fetch_mod._worth("application/octet-stream", "https://e.org/f", binary[:4096])
    assert doc(binary, "application/octet-stream").error == (
        "a binary file served as application/octet-stream; fetch reads html, text, json, feeds, pdf and office "
        "documents")
    assert fetch_mod.readable("application/octet-stream") and not fetch_mod.readable("text/event-stream")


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


@pytest.mark.parametrize("focus, answer, references", [
    (*_NOZZLES, _DIN), (*_PRIMERS, _SURNAMES), (*_PRIMERS, _VANCOUVER), (*_PRIMERS, _INITIALS),
], ids=["din", "surnames", "vancouver", "initials"])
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
], ids=["prose", "steps", "table", "results", "places", "cjk"])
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
])
def test_walls_the_battery_met_are_walls(html):
    assert doc(html).error.startswith("blocked: the page is a bot wall")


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
    walled = Page(url="u", status=404, error="http 404 (api-services-support@amazon.com)")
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


# -- front pages -------------------------------------------------------------------------

class UrlSite:
    """http.navigate as a table: `pages` maps a url to a function of (how many
    times it was asked before) -> Resp, whose own url is where it ended."""

    def __init__(self, pages):
        self.pages, self.loads = pages, []

    async def navigate(self, name, url, *, lang, bucket, max_bytes, readable, spaced=True, impersonate=None, **kw):
        n = self.loads.count(url)
        self.loads.append(url)
        resp = self.pages[url](n)
        return resp, resp.body, ""


def test_a_toll_that_lands_on_the_front_page_asks_for_the_page_again(monkeypatch):
    rt = rt_with()
    url, front = "https://www.amazon.de/Lenovo-ThinkPad/dp/B0D819VQD6", "https://www.amazon.de/"
    toll = b"<html><body><form action='/errors/validateCaptcha'></form></body></html>"
    site = UrlSite({url: lambda n: Resp(url, 200, toll if n == 0 else html_page("ThinkPad T14 " + ARTICLE)),
                 front: lambda n: Resp(front, 200, html_page("Black Friday Woche " + ARTICLE))})
    rt.http.navigate = site.navigate

    async def pay(http, session, u, html, lang, kind, bucket=None):
        return front

    monkeypatch.setattr(tolls, "detect", lambda s, u, h: "amazon_continue" if "validateCaptcha" in h else None)
    monkeypatch.setattr(tolls, "pay", pay)
    page = run(fetch_mod._load_once(rt, url, "de", False))
    assert not page.error and "ThinkPad T14" in page.text
    assert site.loads == [url, front, url]


def test_a_deep_link_sent_to_a_front_page_is_gone():
    rt = rt_with()
    url = "http://www.geocities.com/SiliconValley/Park/6000/"
    site = UrlSite({url: lambda n: Resp("https://www.yahoo.com/", 200, html_page("Yahoo " + ARTICLE))})
    rt.http.navigate = site.navigate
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
    site = UrlSite({copy: lambda n: Resp(copy, 200, gate)})
    rt.http.navigate = site.navigate
    page = run(fetch_mod._load_once(rt, copy, "en", False))
    assert page.error == "blocked: the archived copy is the site's anubis gate, not the page" and site.loads == [copy]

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


# -- rescue ------------------------------------------------------------------------------

def _rt(**over):
    cfg = config(**over)
    return SimpleNamespace(config=cfg, http=net.Http(cfg, None, "."))


def test_rescuable():
    assert fetch_mod.rescuable(Page(url="u", status=403, error="http 403"))
    assert fetch_mod.rescuable(Page(url="u", error="blocked: the page is a bot wall"))
    assert fetch_mod.rescuable(Page(url="u", error="no readable text: the page is built by javascript"))
    assert fetch_mod.rescuable(Page(url="u", error="network error, worth a retry later: timeout"))
    assert not fetch_mod.rescuable(Page(url="u", error="refused: file:// is not fetched"))
    assert not fetch_mod.rescuable(Page(url="u", text="fine"))


def test_rescue_routes_order_and_skips():
    rt = _rt(IMPERSONATE="chrome", IMPERSONATE_FALLBACKS=["safari", "firefox"],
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
    rt = _rt(IMPERSONATE="chrome", IMPERSONATE_FALLBACKS=["safari"], FETCH_RESCUE=["profiles", "wayback"])

    async def load_once(rt_, url, lang, raw, short=False, profile=None, spaced=True, gone=None):
        return Page(url=url, status=403, error=f"http 403 ({profile or 'archive'})")

    monkeypatch.setattr(fetch_mod, "_load_once", load_once)
    first = Page(url="https://e.org/a", status=403, error="http 403")
    page = asyncio.run(fetch_mod._rescue(rt, "https://e.org/a", "en", False, False, first, ["direct (chrome): http 403"]))
    assert page.error == "http 403"
    assert page.tried[0].startswith("direct") and any(t.startswith("profile safari") for t in page.tried)
    assert any(t.startswith("wayback") for t in page.tried)


def test_rescue_returns_first_good_copy(monkeypatch):
    rt = _rt(IMPERSONATE="chrome", IMPERSONATE_FALLBACKS=["safari"], FETCH_RESCUE=["profiles", "wayback"])

    async def load_once(rt_, url, lang, raw, short=False, profile=None, spaced=True, gone=None):
        if "web.archive.org" in url:
            return Page(url=url, via="https://web.archive.org/web/20250101000000id_/https://e.org/a", text="x" * 500)
        return Page(url=url, status=403, error="http 403")

    monkeypatch.setattr(fetch_mod, "_load_once", load_once)
    first = Page(url="https://e.org/a", status=403, error="http 403")
    page = asyncio.run(fetch_mod._rescue(rt, "https://e.org/a", "en", False, False, first, ["direct (chrome): http 403"]))
    assert not page.error and page.url == "https://e.org/a"
    assert any("2025-01-01" in n for n in page.notes)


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
    assert notes == ["libMedium: not tried, the url carries a login or a parameter named like a secret, which no "
                     "public frontend is sent"]
    attempts, _ = asyncio.run(fetch_mod._attempts(rt, fetch_mod.sites.match("https://medium.com/@a/p-1"), "https://medium.com/@a/p-1",
                                      "en", False))
    assert [a.label for a in attempts] == ["medium itself", "libMedium frontend.example"]


def test_fetch_many_focus_ends_with_the_calls_deadline(monkeypatch):
    async def fake_fetch(rt_, url, *a, **kw):
        return FetchReply(url=url, text="word " * 400, chars_total=2000, offset=0, chars_returned=2000, truncated=False)

    def slow_focus(text, focus, max_chars):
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
    assert calls_of(reply.next) == [("fetch", {"url": "https://e.org/report", "route": "browser"}),
                                    ("search", {"query": "e.org report"})]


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


class _Recording:
    def __init__(self):
        self.urls = []

    async def get(self, name, url, **kw):
        self.urls.append(url)
        raise AssertionError("no request was to go out")


def test_the_forced_jina_route_keeps_secrets_and_fetch_rescue():
    rt = SimpleNamespace(config=config(), http=_Recording())
    page = asyncio.run(fetch_mod._forced(rt, "https://user:pw@a.example/x?access_token=abc123", "en", False, "jina"))
    assert page.error.startswith("refused: the url carries a login or a parameter named like a secret")
    rt = SimpleNamespace(config=config(FETCH_RESCUE=["wayback"]), http=_Recording())
    page = asyncio.run(fetch_mod._forced(rt, "https://a.example/x", "en", False, "jina"))
    assert page.error.startswith('refused: FETCH_RESCUE leaves out "jina"')
    assert rt.http.urls == []


# -- google news links -------------------------------------------------------------------

def test_fetch_reads_a_google_news_link_as_the_publishers_page(monkeypatch):
    loaded = []

    async def publisher_url(http, url, lang):
        return "https://www.example.com/aktuelles/160210/nacht-der-stille"

    async def load(rt, url, lang, raw, **kw):
        loaded.append(url)
        return Page(url=url, status=200, text="Lesungen in der Nacht der Stille")

    monkeypatch.setattr(google_news, "publisher_url", publisher_url)
    monkeypatch.setattr(fetch_mod, "_load", load)
    page = asyncio.run(fetch_mod._read(SimpleNamespace(config=SimpleNamespace(), http=None), GN_LINK, "de", False))
    assert loaded == ["https://www.example.com/aktuelles/160210/nacht-der-stille"]
    assert (page.url, page.text) == ("https://www.example.com/aktuelles/160210/nacht-der-stille",
                                     "Lesungen in der Nacht der Stille")
    assert page.notes == [f"the publisher's page behind the google news link {GN_LINK}"]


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
    page = asyncio.run(fetch_mod._read_page(rt, "fetch|v6|0|de||" + GN_LINK, GN_LINK, "de", False, "auto", True))
    assert page.text == "the story " * 50 and rt.cache.puts == []


# -- the open copy and the fetch's deadline ----------------------------------------------

THIN_ARTICLE = Page(url="https://doi.org/10.1000/x", status=200, text="Abstract " * 100,
                    tried=["direct: http 403", "jina: thin"])


def _thin_article(monkeypatch, resolve):
    async def load(rt, url, lang, raw, **kw):
        return THIN_ARTICLE

    monkeypatch.setattr(fetch_mod, "_load", load)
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
    assert page.notes == ["the search for an open copy of doi 10.1000/x stopped at the fetch's deadline "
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
