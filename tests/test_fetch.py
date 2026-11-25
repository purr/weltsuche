"""offline tests of page reading (fetch.py, text.py): tolls, the warm-up, weak
answers, fetch_many's shared reads and budget, inline markup, a cache that
fails. no network: navigate, the tolls and the routes are stand-ins."""

import asyncio
import json
from types import SimpleNamespace

import pytest

from weltsuche import fetch as fetch_mod
from weltsuche import net, settings, tolls
from weltsuche.models import FetchReply, Page, reply_json
from weltsuche.text import visible_text

ARTICLE = ("Serde is a framework for serializing and deserializing Rust data structures efficiently and "
           "generically. ") * 12


def config(**over):
    return SimpleNamespace(**{**settings._keys(settings.EXAMPLE), **over})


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


def test_example_config_rescues_are_known():
    cfg = config()
    assert cfg.FETCH_RESCUE[0] == "warmup"
    assert set(cfg.FETCH_RESCUE) <= set(fetch_mod.RESCUES)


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


class MemoryCache:
    def __init__(self):
        self.data = {}

    async def get(self, key, ttl):
        return self.data.get(key)

    async def put(self, key, value):
        self.data[key] = value


def test_identical_fetches_at_once_share_one_read(monkeypatch):
    rt = SimpleNamespace(config=config(), cache=MemoryCache())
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
    rt = SimpleNamespace(config=config(FETCH_MAX_CHARS=1000), cache=MemoryCache())

    async def read(rt_, url, lang, raw):
        return Page(url=url, text=ARTICLE)

    monkeypatch.setattr(fetch_mod, "_read", read)
    reply = asyncio.run(fetch_mod.fetch(rt, "https://e.org/a"))
    assert reply.truncated and reply.next_offset == 1000
    assert f"cut at max_chars 1000: 0-1000 of {len(ARTICLE)} characters; offset=1000 reads on" in reply.notes
    whole = asyncio.run(fetch_mod.fetch(rt, "https://e.org/a", max_chars=len(ARTICLE)))
    assert not whole.truncated and not any(n.startswith("cut at") for n in whole.notes)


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


# -- visible text --------------------------------------------------------------------------

@pytest.mark.parametrize("html, text", [
    ("<p>Serde is a framework for <em>ser</em>ializing and <em>de</em>serializing</p>",
     "Serde is a framework for serializing and deserializing"),
    ("<p>use <code>serde</code>::Serialize; see <a href='x'>the docs</a>.</p>", "use serde::Serialize; see the docs."),
    ("<p>H<sub>2</sub>O and E=mc<sup>2</sup>, ser<wbr>ializing</p>", "H2O and E=mc2, serializing"),
    ("<p><b>Python</b>-приложение и <b>爬虫</b>的进阶</p>", "Python-приложение и 爬虫的进阶"),
    # real words in touching elements stay apart; cjk runs on
    ("<div><a>Home</a><a>About</a><!-- --><a>Blog</a></div>", "Home About Blog"),
    ("<p><span>中文</span><span>文本</span></p>", "中文文本"),
    ("<table><tr><td>a</td><td>b</td></tr></table><p><button>Yes</button><button>No</button></p>", "a b\nYes No"),
    ("<div>intro<div>block</div>tail</div>", "intro\nblock\ntail"),
])
def test_visible_text_inline_markup(html, text):
    assert visible_text(html) == text


def test_visible_text_noframes():
    state = json.dumps({"apiary": "x" * 500})
    assert visible_text(f"<html><body><noframes data-apiary='patch'>{state}</noframes><p>the article</p></body></html>") == "the article"
    # in a frameset document it is the only text there is
    assert visible_text("<html><frameset><frame src='a'><noframes><p>no <b>fr</b>ames text</p></noframes></frameset></html>") == "no frames text"


def test_visible_text_keeps_pre_layout():
    assert visible_text("<div>intro<pre>  code <b>x</b>\n  line2</pre>after <i>it</i></div>") == "intro\n  code x\n  line2\nafter it"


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
