"""regressions from the review of the 2026-10-31 port: a dns failure in the
browser route, time for a site engine, the fetch deadline behind a full
queue, the site: queue past the deadline, flights of a bounded runtime, the
sitemap pattern on a hostile page, the forced jina route and pins of
requests that wait for a curl handle. no network."""

import asyncio
import collections
import time
from types import SimpleNamespace

from weltsuche import browser, fetch, links, net, search, settings, state
from weltsuche import engines as engines_mod
from weltsuche.models import EngineStatus, Page
from weltsuche.search import _Bounded


def config(**over):
    return SimpleNamespace(**{**settings._keys(settings.EXAMPLE), **over})


def test_a_name_that_does_not_resolve_is_a_network_error_in_the_browser_route(monkeypatch):
    async def fake_render(rt, url, lang=None, **kw):
        raise net.DNSError("could not resolve host no-such-host.invalid: [Errno 11001] getaddrinfo failed")

    monkeypatch.setattr(browser, "render", fake_render)
    page = asyncio.run(browser.read(SimpleNamespace(config=config()), "https://no-such-host.invalid/", "en", False,
                                    lambda *a, **kw: None))
    assert page.error == ("network error: DNSError: could not resolve host no-such-host.invalid: "
                          "[Errno 11001] getaddrinfo failed")


def test_time_reaches_a_site_engine_through_its_carrier(monkeypatch):
    seen = {}

    async def fake_run(name, http, breakers, cache, cfg, query, lang, region, n, params=None):
        seen[name] = params
        return [], EngineStatus(engine=name, ok=True, count=0)

    monkeypatch.setattr(engines_mod, "run", fake_run)
    rt = SimpleNamespace(config=config(), http=None, breakers=None, cache=None)
    asyncio.run(search.search(rt, "tokio runtime", "en", "us", ["reddit", "wikipedia"], 5, time="week"))
    assert seen == {"reddit": {"time": "week"}, "wikipedia": None}


class _Cache:
    async def get(self, key, ttl):
        return None

    async def put(self, key, value):
        return None


def test_the_fetch_deadline_counts_the_wait_for_a_turn(monkeypatch):
    async def slow_read(rt, url, lang, raw):
        if url.endswith("/first"):
            await asyncio.sleep(1.5)
            return Page(url=url, text="done")
        await asyncio.sleep(60)

    monkeypatch.setattr(fetch, "_read", slow_read)
    rt = SimpleNamespace(config=config(PAGES_IN_FLIGHT=1, FETCH_DEADLINE_S=3, TIMEOUT_S=25), cache=_Cache())

    async def both():
        first = asyncio.ensure_future(fetch._page(rt, "https://a.example/first", "en", False, "auto", True, True))
        await asyncio.sleep(0.05)
        started = time.monotonic()
        page, _ = await fetch._page(rt, "https://a.example/second", "en", False, "auto", True, True)
        await first
        return page, time.monotonic() - started

    page, took = asyncio.run(both())
    # 1.5 s in the queue and 1.5 s of reading: 3 s, the deadline; counted from
    # the turn it took 4.5 s
    assert page.error.startswith("timed out: no route answered within 3s") and took < 3.6


def test_a_site_query_slot_past_the_deadline_is_not_claimed(tmp_path):
    b = state.Breakers(tmp_path / "state.json")
    waits = [b._reserve("startpage site:", 15, 60) for _ in range(7)]
    assert [None if w is None else round(w) for w in waits] == [0, 15, 30, 45, 60, None, None]


def test_a_bounded_runtime_owns_its_flights_as_the_runtime_it_wraps():
    rt = SimpleNamespace(config=config())
    assert search.flight_owner(_Bounded(rt, config())) == id(rt) == search.flight_owner(rt)


def test_an_unclosed_loc_before_a_run_of_spaces_is_read_at_once():
    xml = ('<?xml version="1.0"?><urlset><url><loc>https://a.example/</loc></url>'
           '<url><loc><![CDATA[ https://a.example/b ]]></loc></url><url><loc>' + " " * 20_000 + "x")
    started = time.monotonic()
    kind, entries = links._sitemap_entries(xml)
    assert time.monotonic() - started < 0.5
    assert entries == [("https://a.example/", ""), ("https://a.example/b", "")]


class _Recording:
    def __init__(self):
        self.urls = []

    async def get(self, name, url, **kw):
        self.urls.append(url)
        raise AssertionError("no request was to go out")


def test_the_forced_jina_route_keeps_secrets_and_fetch_rescue():
    rt = SimpleNamespace(config=config(), http=_Recording())
    page = asyncio.run(fetch._forced(rt, "https://user:pw@a.example/x?access_token=abc123", "en", False, "jina"))
    assert page.error.startswith("refused: the url carries a login or a parameter named like a secret")
    rt = SimpleNamespace(config=config(FETCH_RESCUE=["wayback"]), http=_Recording())
    page = asyncio.run(fetch._forced(rt, "https://a.example/x", "en", False, "jina"))
    assert page.error.startswith('refused: FETCH_RESCUE leaves out "jina"')
    assert rt.http.urls == []


def test_the_pin_of_a_request_still_waiting_is_never_evicted(monkeypatch):
    monkeypatch.setattr(net, "MAX_PINS", 3)
    http = SimpleNamespace(_pins={}, _pins_held=collections.Counter())
    http._pins_held[("held.example", 443)] = 1
    net.Http._pin(http, "held.example", 443, ["192.0.2.1"])
    for i in range(10):
        pins = net.Http._pin(http, f"h{i}.example", 443, ["192.0.2.2"])
    assert pins == ["held.example:443:192.0.2.1", "h8.example:443:192.0.2.2", "h9.example:443:192.0.2.2"]
