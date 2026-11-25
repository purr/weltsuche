"""regressions for the review of 2026-11-25: deadlines of research, search_many
and the engines' queues, breakers, the cache, config checks, api answers of
the wrong shape and the smaller fixes. offline."""

import asyncio
import json
import os
import threading
import time
from types import SimpleNamespace

import pytest

from weltsuche import app, links, net, research, search, settings, state
from weltsuche import engines as engines_mod
from weltsuche import fetch as fetch_mod
from weltsuche.engines import common, github, kleinanzeigen, wikipedia
from weltsuche.models import EngineStatus, FetchReply, Hit, Query, SearchReply
from weltsuche.runtime import Runtime
from weltsuche.server import build


def config(**over):
    return SimpleNamespace(**{**settings._keys(settings.EXAMPLE), **over})


def run(coro):
    return asyncio.run(coro)


class _Clock:
    """time.monotonic for research, moved on by hand."""

    def __init__(self):
        self.now = 1000.0

    def monotonic(self):
        return self.now


# -- 1, 10: research keeps FETCH_MANY_DEADLINE_S as a whole ----------------------------------

def _hits(n):
    return [Hit(title=f"t{i}", url=f"https://s{i}.example.com/p") for i in range(n)]


def test_research_reads_in_what_the_searches_left_and_skips_second_reads(monkeypatch):
    clock, seen = _Clock(), {}
    monkeypatch.setattr(research, "time", clock)

    async def searches(rt, queries, concurrency=3, deadline=None):
        seen["search deadline"] = deadline
        clock.now += 150
        return [SearchReply(query="q", lang="en", region="", engines=[], summary="", results=_hits(2))]

    async def pages(rt, requests):
        seen["read deadline"] = rt.config.FETCH_MANY_DEADLINE_S
        clock.now += 88
        return [FetchReply(url=r.url, text="x" * 900, chars_total=9000, chars_returned=900, truncated=True)
                for r in requests]

    async def second_read(*args, **kwargs):
        raise AssertionError("a second read began with 2 s left")

    monkeypatch.setattr(search, "search_many", searches)
    monkeypatch.setattr(fetch_mod, "fetch_many", pages)
    monkeypatch.setattr(fetch_mod, "fetch", second_read)
    rt = SimpleNamespace(config=config(FETCH_MANY_DEADLINE_S=240, SEARCH_ENGINE_DEADLINE_S=60))
    reply = run(research.research(rt, [Query(query="q")], read=2))
    # searches: 2 x SEARCH_ENGINE_DEADLINE_S, within 240 - READ_MIN_S; reads: 240 - 150
    assert seen == {"search deadline": 120, "read deadline": 90}
    assert [p.notes[-1] for p in reply.pages] == [
        "research: no time was left of FETCH_MANY_DEADLINE_S for its passages for the query; this is its first slice"] * 2


def test_research_counts_the_skipped_entries_it_does_not_list(monkeypatch):
    async def searches(rt, queries, concurrency=3, deadline=None):
        return [SearchReply(query="q", lang="en", region="", engines=[], summary="", results=_hits(45))]

    monkeypatch.setattr(search, "search_many", searches)
    reply = run(research.research(SimpleNamespace(config=config()), [Query(query="q")], read=0))
    assert len(reply.skipped) == 41
    assert reply.skipped[39] == "https://s39.example.com/p: past read=0"
    assert reply.skipped[40] == "... and 5 more"


# -- 2: search_many has one bound, the wait for a turn included --------------------------------

def test_search_many_ends_within_its_deadline_and_names_what_it_did_not_start(monkeypatch):
    limits = []

    async def slow(rt, query, *args):
        limits.append(rt.config.SEARCH_ENGINE_DEADLINE_S)
        await asyncio.sleep(0.3)
        return SearchReply(query=query, lang="en", region="", results=[], engines=[], summary="done")

    monkeypatch.setattr(search, "search", slow)
    monkeypatch.setattr(search, "SEARCH_START_MIN_S", 0.05)
    rt = SimpleNamespace(config=config(SEARCH_ENGINE_DEADLINE_S=60, ONION_SEARCH_DEADLINE_S=120))
    queries = [Query(query=f"q{i}") for i in range(4)]
    started = time.monotonic()
    replies = run(search.search_many(rt, queries, concurrency=1, deadline=0.5))
    assert time.monotonic() - started < 0.9
    late = ("not started within 0s: this call's 4 searches run 1 at a time and the others took the time; "
            "ask it again on its own or with fewer queries")
    assert [r.summary for r in replies] == ["done", "done", late, late]
    # each search's engines get what was left when it began: 0.5 s, then about 0.2
    assert 0.45 < limits[0] <= 0.5 and 0.1 < limits[1] < 0.25


# -- 3: an engine's queue turns and fallback carriers stay within the run --------------------

def test_a_queue_turn_past_the_run_is_not_claimed(tmp_path):
    breakers = state.Breakers(tmp_path / "state.json")
    cfg = config(ENGINE_GAPS={"brave": 30}, SITE_GAP_S=30)

    async def turns():
        end = time.monotonic() + 5
        await engines_mod._spaced(breakers, cfg, "brave", False, end)
        with pytest.raises(net.Resting) as e:
            # the next turn is 30 s away, 5 s are left: not slept for, not claimed
            await asyncio.wait_for(engines_mod._spaced(breakers, cfg, "brave", False, end), 2)
        return str(e.value)

    said = run(turns())
    assert said.startswith("not sent: the searches of brave (ENGINE_GAPS) go out 30s apart, and the queue has no "
                           "turn within the 5s left of SEARCH_ENGINE_DEADLINE_S")


def test_the_fallback_asks_no_carrier_past_the_run(monkeypatch):
    class Breakers:
        async def status(self, name):
            raise AssertionError("a carrier was looked at past the run's end")

    shop = SimpleNamespace(fallback_domain=lambda region: "shop.example.com")
    hits, how, tried = run(engines_mod._fallback(shop, None, Breakers(), config(), "q", "en", "us", 5,
                                                 time.monotonic() - 1))
    assert (hits, how, tried) == (None, "", ["duckduckgo and after: not asked, nothing was left of "
                                             "SEARCH_ENGINE_DEADLINE_S"])


# -- 4, 13: breakers --------------------------------------------------------------------------

def test_a_shorter_rest_never_cuts_a_longer_one_short(tmp_path):
    b = state.Breakers(tmp_path / "state.json")
    run(b.open("bing", 3600, "blocked: captcha"))
    run(b.open("bing", 120, "network error"))
    run(b.open("bing", 0, "http 429, retry after 0"))
    is_open, reason, left = run(b.status("bing"))
    assert (is_open, reason, left > 3500) == (True, "blocked: captcha", True)
    run(b.open("yahoo", 60, "http 429"))
    run(b.open("yahoo", 3600, "blocked: wall"))
    assert run(b.status("yahoo"))[:2] == (True, "blocked: wall")


def test_a_breaker_reads_open_while_another_holds_the_lock(tmp_path):
    path = tmp_path / "state.json"
    b = state.Breakers(path)
    run(b.open("bing", 3600, "blocked: captcha"))
    held, release = threading.Event(), threading.Event()

    def hold():
        with state.file_lock(path):
            held.set()
            release.wait(30)

    holder = threading.Thread(target=hold)
    holder.start()
    try:
        held.wait(5)
        started = time.monotonic()
        is_open, reason, _ = run(b.status("bing"))
        took = time.monotonic() - started
        everything = run(b.all())
    finally:
        release.set()
        holder.join()
    assert (is_open, reason, took < 2) == (True, "blocked: captcha", True)
    assert everything["bing"].open is True


# -- 5: the startup prune ---------------------------------------------------------------------

def test_start_keeps_entries_whose_own_ttl_is_longer_than_the_default(tmp_path):
    rt = Runtime(config(), tmp_path)
    try:
        run(rt.cache.put("geo|somewhere", {"lat": 1.0}))
        old = time.time() - 10 * 86400
        for f in (tmp_path / "cache").glob("*.json"):
            os.utime(f, (old, old))
        run(rt.start())
        # a geocode is kept 30 days (maps.CACHE_GEO_S)
        assert run(rt.cache.get("geo|somewhere", 30 * 86400)) == {"lat": 1.0}
    finally:
        run(rt.close())


# -- 6, 11: config checks ---------------------------------------------------------------------

def test_config_faults_name_a_log_level_and_a_default_language_that_cannot_work():
    assert settings.config_faults(config()) == []
    assert settings.config_faults(config(LOG_LEVEL="verbose")) == [
        "LOG_LEVEL is 'verbose'; it takes DEBUG, INFO, WARNING, ERROR, CRITICAL"]
    assert settings.config_faults(config(LOG_LEVEL="warning")) == []
    for lang in ("", "english", "EN", "zh-TW"):
        assert settings.config_faults(config(DEFAULT_LANG=lang)) == [
            f"DEFAULT_LANG is {lang!r}; it takes a lowercase language code like \"en\" or \"de\""]
    assert settings.config_faults(config(DEFAULT_LANG="fil")) == []


# -- 7, 8, 14: search ---------------------------------------------------------------------------

def _engines(monkeypatch, answers, delay=0.0):
    async def fake_run(name, http, breakers, cache, cfg, query, lang, region, n, params=None):
        await asyncio.sleep(delay)
        hits = [Hit(title=u, url=u) for u in answers[name]]
        return hits, EngineStatus(engine=name, ok=True, count=len(hits))

    monkeypatch.setattr(engines_mod, "run", fake_run)


def test_the_time_note_reads_a_site_engine_by_its_carrier(monkeypatch):
    _engines(monkeypatch, {"reddit": ["https://www.reddit.com/r/x/1"], "wikipedia": ["https://en.wikipedia.org/wiki/X"]})
    rt = SimpleNamespace(config=config(), http=None, breakers=None, cache=None)
    r = run(search.search(rt, "x", "en", None, ["reddit", "wikipedia"], 5, time="week"))
    assert "time=week not applied by wikipedia (no date filter there)" in r.summary
    assert "reddit (no date" not in r.summary and "by reddit" not in r.summary


def test_onion_hits_of_several_engines_are_screened_at_once(monkeypatch):
    onion_url = "http://" + "a" * 56 + ".onion/"
    _engines(monkeypatch, {"bing": [onion_url], "brave": [onion_url + "b"]})

    class Onion:
        async def screen(self, hits, onion_engine):
            await asyncio.sleep(0.4)
            return [], f"{len(hits)} onion results left out"

    rt = SimpleNamespace(config=config(), http=None, breakers=None, cache=None, onion=Onion())
    started = time.monotonic()
    r = run(search.search(rt, "x", "en", None, ["bing", "brave"], 5))
    assert time.monotonic() - started < 0.7
    assert [(s.engine, s.note) for s in r.engines] == [("bing", "1 onion results left out"),
                                                        ("brave", "1 onion results left out")]


def test_merge_scores_a_page_once_per_engine():
    def hits(*urls):
        return [Hit(title=u, url=u) for u in urls]

    per_engine = [("a", hits("https://www.p.example.com/1", "https://p.example.com/1")),
                  ("b", hits("https://r1.example.com/", "https://q.example.com/")),
                  ("c", hits("https://r2.example.com/", "https://r3.example.com/", "https://q.example.com/"))]
    merged = search.merge(per_engine, 10)
    # q: two engines agree (1/2 + 1/3, x 1.5 = 1.25); p: one engine twice (1, not 1 + 1/2)
    assert merged[0].url == "https://q.example.com/"
    assert [h.engines for h in merged if "p.example" in h.url] == [["a"]]


# -- 9: api answers of the wrong shape ---------------------------------------------------------

class _Resp:
    def __init__(self, body, status=200):
        self.status_code, self.url, self.headers = status, "https://api.example.com/x", {"content-type": "application/json"}
        self.text = json.dumps(body)
        self._body = body

    def json(self):
        return self._body


def test_json_of_the_wrong_type_is_drift_not_a_weltsuche_bug():
    with pytest.raises(common.ParseError) as e:
        common.decode_json(_Resp([1, 2]))
    assert str(e.value) == "answered http 200 with a json list, not the dict its api gives"
    with pytest.raises(common.ParseError):
        common.decode_json(_Resp(None))
    assert common.decode_json(_Resp([1]), expect=list) == [1]


def test_kleinanzeigen_place_lookup_answered_with_a_list_is_drift():
    class Http:
        async def request(self, *args, **kwargs):
            return _Resp([])

    with pytest.raises(common.ParseError):
        run(kleinanzeigen.place_id(Http(), "berlin", "q"))


@pytest.mark.parametrize("error, kind, words", [
    ({"code": "maxlag", "info": "Waiting for a database server"}, net.Unavailable,
     "wikipedia api error maxlag: Waiting for a database server"),
    ({"code": "internal_api_error_DBQueryError", "info": "x"}, net.Unavailable, "wikipedia api error internal_api_error_DBQueryError: x"),
    ({"code": "ratelimited", "info": "slow down"}, net.RateLimited, "wikipedia api error ratelimited: slow down"),
    ({"code": "srsearch-text-disabled", "info": "no"}, common.QueryError, "wikipedia api error srsearch-text-disabled: no"),
    ("bare text", common.QueryError, "wikipedia api error without a code: bare text"),
])
def test_wikipedia_api_errors_are_named_by_what_they_are(monkeypatch, error, kind, words):
    class Http:
        async def get(self, *args, **kwargs):
            return _Resp({"error": error})

    with pytest.raises(kind) as e:
        run(wikipedia.search(Http(), "q", "en", "us", 5))
    assert type(e.value) is kind and str(e.value) == words


def test_kleinanzeigen_joins_its_links_and_reads_past_a_json_ld_list():
    html = ('<html><body>'
            '<article data-adid="1" data-href="/s-anzeige/a/1"><script type="application/ld+json">[1]</script>'
            '<h2>ThinkPad T14</h2><p>180 €</p></article>'
            '<article data-adid="2" data-href="https://www.kleinanzeigen.de/s-anzeige/b/2"><h2>T14s</h2></article>'
            '</body></html>')
    assert [(h["title"], h["url"]) for h in kleinanzeigen.parse(html)] == [
        ("ThinkPad T14", "https://www.kleinanzeigen.de/s-anzeige/a/1"),
        ("T14s", "https://www.kleinanzeigen.de/s-anzeige/b/2")]


# -- 12: one gh read for concurrent first calls ------------------------------------------------

def test_concurrent_first_calls_read_the_gh_login_once(monkeypatch):
    reads = []

    async def read():
        reads.append(1)
        await asyncio.sleep(0.05)
        return "token"

    monkeypatch.setattr(github, "_token", {})
    monkeypatch.setattr(github, "read_gh_token", read)
    cfg = config(GITHUB_AUTH="gh")

    async def three():
        return await asyncio.gather(*(github.token(cfg) for _ in range(3)))

    assert run(three()) == ["token"] * 3
    assert len(reads) == 1


# -- smaller ones -----------------------------------------------------------------------------------

def test_links_does_not_point_to_an_offset_it_does_not_take(monkeypatch):
    async def source(rt, url, lang=None, max_chars=None, offset=0, raw=False, **kw):
        return FetchReply(url=url, text='<a href="/a">a</a>', chars_total=5_000_000, chars_returned=20, truncated=True,
                          next_offset=4_000_000,
                          notes=["cut at max_chars 4000000: 0-4000000 of 5000000 characters; offset=4000000 reads on"])

    monkeypatch.setattr(fetch_mod, "fetch", source)
    reply = run(links.links(SimpleNamespace(config=config()), "https://e.example.com/"))
    assert [l.url for l in reply.links] == ["https://e.example.com/a"]
    assert reply.notes == ["1 distinct links on the page, 1 match",
                           "the page's source is longer than 4,000,000 characters: links after that are not listed"]


def test_search_with_read_takes_researchs_defaults(tmp_path, monkeypatch):
    seen = {}

    async def echo(rt, queries, read=6, focus=None, max_chars=None, per_site=research.PER_SITE,
                   results=research.RESULTS):
        seen.update(read=read, per_site=per_site, results=results)
        return SearchReply(query="q", lang="en", region="", results=[], engines=[], summary="")

    monkeypatch.setattr(research, "research", echo)
    cfg, _, _ = settings.load(tmp_path)
    rt = Runtime(cfg, tmp_path)
    try:
        run(build(rt).call_tool("search", {"query": "q", "read": 3}))
    finally:
        run(rt.close())
    assert seen == {"read": 3, "per_site": 2, "results": 8}


def test_top_error_reads_a_tools_error_reply():
    assert app._top_error('{"error": "rejected: x"}') == "rejected: x"
    assert app._top_error('{"untrusted": "u", "url": "https://e.example.com/", "error": "http 404"}') == "http 404"
    assert app._top_error('{"untrusted": "u", "searches": []}') == ""
    assert app._top_error("[1]") == "" and app._top_error("not json") == ""
