"""offline tests of the reddit engine (engines/reddit.py): reddit's search of
posts read off redlib's search page through the reddit site module's
redlib_posts, the time it takes, and engines.run's site: fallback when no
instance answers. run: uv run --frozen pytest -q tests/test_engines_reddit.py"""

import asyncio
import json
import time
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest
from curl_cffi.requests.exceptions import RequestException

from tests.helpers import PAGES, MemCache, NullCache, PageResp, QuietBreakers, config, run
from weltsuche import engines as engines_mod
from weltsuche import frontends, net
from weltsuche.engines import reddit
from weltsuche.runtime import Runtime

# redlib.hbubli.cc's search page for "framework laptop 16" in the last week
# and its next page (2026-11-29), cut to four and three posts and the
# "Show more" link with reddit's cursor; it serves seven posts a page
WEEK = (PAGES / "redlib" / "search_week.html").read_text(encoding="utf-8")
WEEK_NEXT = (PAGES / "redlib" / "search_week_next.html").read_text(encoding="utf-8")
# redlib.zanity.net's for "python asyncio" (2026-11-28), three posts
ASYNCIO = (PAGES / "redlib" / "search.html").read_text(encoding="utf-8")

CLOUDFLARE = ("<html><head><title>Just a moment...</title></head><body><script>window._cf_chl_opt={cvId:'3'}</script>"
              "</body></html>")
REFUSED = '<html><body><div id="error"><h1>Reddit blocked this request (403 Forbidden)</h1></div></body></html>'

FIRST_FOUR = [
    {"title": "Just bought a 16. Should I be worried?",
     "url": "https://www.reddit.com/r/framework/comments/1y5oilq/just_bought_a_16_should_i_be_worried/",
     "snippet": "r/framework · u/Carny2575 · score 7 · 38 comments · 2026-11-26 · I’ve seen so many people complain about "
                "issues with the 16 such as a messy bios situation and instability. I’m taking my ssd from my old laptop "
                "and putting it into the 16 when it arrives in December. Should I be worried about issues?"},
    {"title": "I am having a huge problem with a brand new Framework 16.",
     "url": "https://www.reddit.com/r/framework/comments/1y4cquf/i_am_having_a_huge_problem_with_a_brand_new/",
     "snippet": "r/framework · u/iusearchbtw979 · score 9 · 40 comments · 2026-11-24 · So I got a completely maxed out "
                "Framework 16 like 2 weeks ago and I already had an issue, like 3 days later. That issue was the keyboard "
                "literally not WORKING, of course this was covered by warranty and Framework sent a new one immediately. "
                "Today I get home open my laptop and the OS isn’t booting???"},
    {"title": "I am satisfied with my FW16",
     "url": "https://www.reddit.com/r/framework/comments/1y61mwc/i_am_satisfied_with_my_fw16/",
     "snippet": "r/framework · u/MoneyEnthusiasm3170 · score 23 · 8 comments · 2026-11-26 · I just wanted to post a quick "
                "“I am satisfied” post. I’ve seen some people comment about how they don’t like their purchase, or "
                "they’re not happy with it, or whatever, and I get it. It’s a lot of money to spend on a product that’s "
                "meant to be the future of repairable electronics. but I’m here to say"},
    {"title": "Framework 16 mainboard data",
     "url": "https://www.reddit.com/r/framework/comments/1y77zwr/framework_16_mainboard_data/",
     "snippet": "r/framework · u/Korokishin · score 2 · 3 comments · 2026-11-28 · So I have looked on the GitHub but the "
                "data only gives me the framework 16 mainboard measurements with the heatsink pipes included. I need the "
                "measurements of the main board without them included. Need length,width and thickness for a handheld "
                "project I am working on. Wanted to start designing somet"},
]


class RedlibHttp:
    """records each request and answers it with answer(url), awaited when
    it is a coroutine; carries what the runtime gives net.Http for the
    engine: the config, the breakers and the cache with libredirect's list
    of `instances`."""

    def __init__(self, answer, instances, breakers=None, **over):
        self.answer, self.sent, self.rotating = answer, [], []
        self.config = config(FRONTENDS_PREFERRED={}, **over)
        self.breakers = breakers or QuietBreakers()
        self.cache = MemCache({frontends.LIST_CACHE_KEY: {"redlib": {"clearnet": instances}}})

    async def request(self, name, method, url, **kw):
        self.sent.append((name, url, kw))
        self.rotating.append(net.ROTATE_ON_WALL.get())
        out = self.answer(url)
        return await out if asyncio.iscoroutine(out) else out


def _instances(url):
    host = urlsplit(url).hostname
    if host == "wall.example":
        return PageResp(403, CLOUDFLARE)
    if host == "refused.example":
        return PageResp(404, REFUSED)
    if host == "down.example":
        raise RequestException("Failed to perform, curl: (7) Failed to connect to down.example port 443")
    return PageResp(200, WEEK_NEXT if "after=" in url else WEEK)


def test_a_search_reads_the_first_instance_that_answers_and_its_next_page_for_the_rest():
    http = RedlibHttp(_instances, ["https://wall.example", "https://good.example"])
    hits = run(reddit.search(http, "framework laptop 16", "en", None, 6, {"time": "week"}))
    assert hits == [*FIRST_FOUR,
                    {"title": "Framework 16 Touchpad Issues Continue",
                     "url": "https://www.reddit.com/r/framework/comments/1y4yqlu/framework_16_touchpad_issues_continue/",
                     "snippet": "r/framework · u/shinyskarmory · score 2 · 4 comments · 2026-11-25 · My touchpad will only "
                                "work immediately after turning on the laptop and immediately disables itself afterwards. "
                                "I've traced the issue back to a broken I2C device in Device Manager, but nothing seems to "
                                "get this device to work properly. I have been back and forth with Framework support for "
                                "at least on"},
                    {"title": "FW16 gen 2 with AI 370 & 5070 8GB. Lost G-SYNC after updating BIOS to 4.02",
                     "url": "https://www.reddit.com/r/framework/comments/1y3seki/fw16_gen_2_with_ai_370_5070_8gb_lost_gsync_after/",
                     "snippet": "r/framework · u/vincent907 · score 9 · 22 comments · 2026-11-23 · Anyone experiencing the "
                                "lost of G-SYNC with the 5070 8GB after 4.02? I tried wiping the drivers (NVIDIA & AMD) "
                                "with DDU and reinstall the FW driver bundle but I’m still lacking the option to turn on "
                                "G-SYNC, even when I manually set to use 5070. I purchased the FW16 with AI 370 w/ 5070 new "
                                "back in No"}]
    urls = [url for _, url, _ in http.sent]
    # time goes as redlib's own t=, the page holds four posts, so its next page is read for six
    assert urls[:2] == ["https://wall.example/search?q=framework+laptop+16&t=week&type=link",
                        "https://good.example/search?q=framework+laptop+16&t=week&type=link"]
    assert len(urls) == 3 and urls[2].startswith(
        "https://good.example/search?q=framework+laptop+16&t=week&type=link&after=eyJjYW5kaWRh") and urls[2].endswith("IjoiNyJ9")
    # the fetch session and each host's own queue, as fetch reads these pages; no cookie unless SAFE_SEARCH is off
    assert {(name, kw["bucket"]) for name, _, kw in http.sent} == {("fetch", "fetch:wall.example"),
                                                                  ("fetch", "fetch:good.example")}
    assert all(kw["cookies"] is None for _, _, kw in http.sent)
    assert [name for name, _, _ in http.breakers.opened] == ["frontend:wall.example"]


def test_a_page_that_holds_enough_posts_is_read_alone():
    http = RedlibHttp(_instances, ["https://good.example"])
    hits = run(reddit.search(http, "framework laptop 16", "en", None, 3))
    assert hits == FIRST_FOUR[:3]
    assert [url for _, url, _ in http.sent] == ["https://good.example/search?q=framework+laptop+16&type=link"]


def test_redlib_is_asked_without_rotating_profiles_inside_an_engine_run():
    # engines.run sets ROTATE_ON_WALL for its engines: a walled instance went
    # out under every browser profile, six requests where fetch sends one
    http = RedlibHttp(_instances, ["https://wall.example", "https://good.example"])

    async def in_a_run():
        token = net.ROTATE_ON_WALL.set(True)
        try:
            await reddit.search(http, "framework laptop 16", "en", None, 3)
            return net.ROTATE_ON_WALL.get()
        finally:
            net.ROTATE_ON_WALL.reset(token)

    assert run(in_a_run()) is True
    assert http.rotating == [False, False]


def test_no_instance_answering_is_a_rest_that_names_each_failure():
    http = RedlibHttp(_instances, ["https://wall.example", "https://refused.example", "https://down.example"])
    with pytest.raises(net.Resting) as e:
        run(reddit.search(http, "framework laptop 16", "en", None, 10))
    said = str(e.value)
    assert said.startswith("no redlib instance answered the search: wall.example: blocked by ")
    assert ("; refused.example: http 404: Reddit blocked this request (403 Forbidden); down.example: network error: "
            "RequestException: Failed to connect to down.example port 443") in said
    assert [name for name, _, _ in http.breakers.opened] == ["frontend:wall.example", "frontend:refused.example",
                                                             "frontend:down.example"]


def test_a_search_gives_up_at_its_half_of_the_deadline_and_rests_no_instance():
    async def slow(url):
        await asyncio.sleep(30)

    http = RedlibHttp(slow, ["https://slow.example", "https://next.example"], SEARCH_ENGINE_DEADLINE_S=2)
    started = time.monotonic()
    with pytest.raises(net.Resting) as e:
        run(reddit.search(http, "framework laptop 16", "en", None, 10))
    assert 0.9 < time.monotonic() - started < 2
    assert str(e.value) == ("no redlib instance answered the search: slow.example: not answered within the 1s the "
                            "search had left for redlib, and no other was asked")
    # a slow answer cut short by the search's own clock says nothing about the instance
    assert http.breakers.opened == [] and [url for _, url, _ in http.sent] == [
        "https://slow.example/search?q=framework+laptop+16&type=link"]


class _ParkedMeanwhile(QuietBreakers):
    """the list is read with nothing resting; from then on b.example rests,
    as a search beside this one parked it."""

    def __init__(self):
        super().__init__()
        self.reads = 0

    async def all(self):
        self.reads += 1
        return {} if self.reads == 1 else {"frontend:b.example": SimpleNamespace(open=True)}


def test_an_instance_parked_meanwhile_is_passed_by():
    http = RedlibHttp(lambda url: PageResp(403, CLOUDFLARE) if "a.example" in url else PageResp(200, WEEK),
                      ["https://a.example", "https://b.example", "https://c.example"], breakers=_ParkedMeanwhile())
    assert run(reddit.search(http, "framework laptop 16", "en", None, 4)) == FIRST_FOUR
    assert [url for _, url, _ in http.sent] == ["https://a.example/search?q=framework+laptop+16&type=link",
                                                "https://c.example/search?q=framework+laptop+16&type=link"]


def test_a_malformed_instance_list_keeps_only_web_addresses():
    def rt(entry):
        return SimpleNamespace(config=config(FRONTENDS_PREFERRED={}), breakers=QuietBreakers(),
                               cache=MemCache({frontends.LIST_CACHE_KEY: {"redlib": entry}}))

    listed = ["https://a.example/", 5, {"x": 1}, None, "ftp://b.example", "javascript:alert(1)", "http://c.example"]
    assert run(frontends.instances(rt({"clearnet": listed}), "redlib")) == (["https://a.example", "http://c.example"], "")
    # a string in place of the list was read letter by letter
    assert run(frontends.instances(rt({"clearnet": "https://a.example"}), "redlib")) == (
        [], "no redlib instance is known")


def test_an_instance_list_nested_past_the_json_reader_is_no_crash():
    class Deep:
        status_code, text = 200, "[" * 100_000

        def json(self):
            return json.loads(self.text)

    class ListHttp:
        async def request(self, name, method, url, **kw):
            return Deep()

    rt = SimpleNamespace(config=config(FRONTENDS_PREFERRED={"redlib": ["https://a.example"]}), breakers=QuietBreakers(),
                         cache=MemCache(), http=ListHttp())
    ready, note = run(frontends.instances(rt, "redlib"))
    assert ready == ["https://a.example"]
    # python 3.13 says "maximum recursion depth exceeded", 3.14 "stack overflow ... while decoding"
    assert note.startswith("the libredirect instance list is not json (")
    assert note.endswith("; only FRONTENDS_PREFERRED was tried")


# -- through engines.run ---------------------------------------------------------------------

def _as_registered(monkeypatch, carrier_hits, asked):
    """duckduckgo as a carrier answering carrier_hits, recording what it was
    asked, and a config without preferred frontends."""
    async def duckduckgo(http, query, lang, region, n, params=None):
        asked.append((query, params))
        return carrier_hits

    monkeypatch.setitem(engines_mod.MODULES, "duckduckgo", SimpleNamespace(NAME="duckduckgo", search=duckduckgo))
    return config(FRONTENDS_PREFERRED={})


def _run(http, cfg, query, params=None, cache=None):
    return run(engines_mod.run("reddit", http, http.breakers, cache or NullCache(), cfg, query, "en", "us", 10, params))


def test_when_no_instance_answers_the_engine_falls_back_to_site_searches_saying_why(monkeypatch):
    asked = []
    cfg = _as_registered(monkeypatch, [
        {"title": "Framework 16 worth it?", "url": "https://www.reddit.com/r/framework/comments/1abc/worth_it/",
         "snippet": "a thread"},
        {"title": "framework laptop 16 review", "url": "https://example.org/review", "snippet": ""}], asked)
    http = RedlibHttp(_instances, ["https://wall.example", "https://refused.example"])
    http.config = cfg
    hits, status = _run(http, cfg, "framework laptop 16")
    assert [h.url for h in hits] == ["https://www.reddit.com/r/framework/comments/1abc/worth_it/"]
    assert asked == [("site:reddit.com framework laptop 16", None)]
    assert status.ok and status.note.startswith(
        "own search unavailable (no redlib instance answered the search: wall.example: blocked by ")
    assert "these are duckduckgo with site:reddit.com results" in status.note
    # the instances rest on their own; the engine itself does not
    assert [name for name, _, _ in http.breakers.opened] == ["frontend:wall.example", "frontend:refused.example"]


def test_through_a_run_the_hits_are_cached_and_a_sort_is_named_as_not_taken(monkeypatch):
    asked = []
    cfg = _as_registered(monkeypatch, [], asked)
    http = RedlibHttp(_instances, ["https://good.example"])
    http.config = cfg
    # one cache, as the runtime hands it to engines.run and to the client
    hits, status = _run(http, cfg, "framework laptop 16", {"time": "week", "sort": "top"}, http.cache)
    assert status.ok and status.count == 7 and [h.url for h in hits[:4]] == [h["url"] for h in FIRST_FOUR]
    assert status.note == "not used by this engine: sort"
    assert http.sent[0][1] == "https://good.example/search?q=framework+laptop+16&t=week&type=link"
    assert asked == [] and list(http.cache.data) == [frontends.LIST_CACHE_KEY,
                                                     "reddit|en|us|10|framework laptop 16|[('time', 'week')]"]


def test_near_matches_for_a_query_reddit_has_nothing_for_are_no_decoy(monkeypatch):
    # reddit's newer search answered "qwxzv plokmnb trrvq" with posts about ciphers (2026-11-29)
    cfg = _as_registered(monkeypatch, [], [])
    http = RedlibHttp(lambda url: PageResp(200, ASYNCIO), ["https://good.example"])
    http.config = cfg
    hits, status = _run(http, cfg, "qwxzv plokmnb trrvq")
    assert hits == [] and status.ok and status.note.startswith("weak matches: 3 results, none mentions the query")


def test_the_runtime_hands_its_cache_to_the_engines_through_http(tmp_path):
    rt = Runtime(config(), tmp_path)
    try:
        assert rt.http.cache is rt.cache
    finally:
        run(rt.close())


def test_the_time_filter_goes_to_the_fallback_and_a_carrier_without_it_is_passed_over(monkeypatch):
    asked = []

    def carrier(name):
        async def search(http, query, lang, region, n, params=None):
            asked.append((name, query, params))
            return [{"title": "Framework 16 worth it?", "url": "https://www.reddit.com/r/framework/comments/1abc/worth_it/",
                     "snippet": ""}]
        return search

    cfg = _as_registered(monkeypatch, [], [])
    # duckduckgo here has no date filter, bing has one
    monkeypatch.setitem(engines_mod.MODULES, "duckduckgo", SimpleNamespace(NAME="duckduckgo", search=carrier("duckduckgo")))
    monkeypatch.setitem(engines_mod.MODULES, "bing", SimpleNamespace(NAME="bing", search=carrier("bing"),
                                                                    PARAMS={"time": ("day", "week", "month", "year")}))
    http = RedlibHttp(_instances, ["https://wall.example"])
    http.config = cfg
    hits, status = _run(http, cfg, "framework laptop 16", {"time": "week"})
    assert [h.url for h in hits] == ["https://www.reddit.com/r/framework/comments/1abc/worth_it/"]
    assert asked == [("bing", "site:reddit.com framework laptop 16", {"time": "week"})]
    assert "duckduckgo: cannot apply time=week" in status.note


# redlib's page for a search with no posts: what an instance whose reddit access dried up also shows
NOTHING = '<html><body><form id="search_sort"><input name="q" value="x"></form><center>No posts were found.</center></body></html>'


def test_an_empty_page_asks_the_next_instance_and_none_with_posts_falls_back_to_site_searches(monkeypatch):
    # one dried instance first in the list emptied every reddit search, with no fallback (review 2026-11-29)
    def answer(url):
        return PageResp(200, NOTHING) if urlsplit(url).hostname == "dried.example" else _instances(url)

    http = RedlibHttp(answer, ["https://dried.example", "https://good.example"])
    hits = run(reddit.search(http, "framework laptop 16", "en", None, 4, {"time": "week"}))
    assert hits == FIRST_FOUR
    assert [urlsplit(url).hostname for _, url, _ in http.sent] == ["dried.example", "good.example"]
    asked = []
    cfg = _as_registered(monkeypatch, [
        {"title": "Framework 16 worth it?", "url": "https://www.reddit.com/r/framework/comments/1abc/worth_it/",
         "snippet": "a thread"}], asked)
    http = RedlibHttp(lambda url: PageResp(200, NOTHING), ["https://dried.example", "https://dried2.example"])
    http.config = cfg
    hits, status = _run(http, cfg, "framework laptop 16")
    assert [h.url for h in hits] == ["https://www.reddit.com/r/framework/comments/1abc/worth_it/"]
    assert asked == [("site:reddit.com framework laptop 16", None)]
    assert "found no posts" in status.note


def test_the_fallback_note_names_what_reddit_hits_lack_and_no_shop_words(monkeypatch):
    # the note said "no live prices or filters", worded for the shops (2026-11-30)
    cfg = _as_registered(monkeypatch, [
        {"title": "Framework 16 worth it?", "url": "https://www.reddit.com/r/framework/comments/1abc/worth_it/",
         "snippet": "a thread"}], [])
    http = RedlibHttp(_instances, ["https://wall.example"])
    http.config = cfg
    _, status = _run(http, cfg, "framework laptop 16")
    assert ("these are duckduckgo with site:reddit.com results: titles and snippets as the web engines indexed them, "
            "without the posts' scores, comment counts and dates; fetch a hit for its page") in status.note
    assert "price" not in status.note and "not applied there" not in status.note


def test_weak_matches_go_to_the_site_fallback(monkeypatch):
    # they came back empty while the web engines' site: search had the thread (review 2026-11-29)
    asked = []
    cfg = _as_registered(monkeypatch, [
        {"title": "qwxzv plokmnb trrvq solved", "url": "https://www.reddit.com/r/codes/comments/1q/solved/",
         "snippet": ""}], asked)
    http = RedlibHttp(lambda url: PageResp(200, ASYNCIO), ["https://good.example"])
    http.config = cfg
    hits, status = _run(http, cfg, "qwxzv plokmnb trrvq")
    assert [h.url for h in hits] == ["https://www.reddit.com/r/codes/comments/1q/solved/"]
    assert asked == [("site:reddit.com qwxzv plokmnb trrvq", None)]
    assert status.ok and status.note.startswith("own search gave only weak matches (weak matches: 3 results")


def test_redlib_gets_half_of_what_is_left_of_the_run_the_search_runs_under(monkeypatch):
    # http.config's SEARCH_ENGINE_DEADLINE_S, not the shorter one of a search
    # search_many started late: the site: fallback got nothing (2026-11-30)
    async def slow(url):
        if urlsplit(url).hostname == "slow.example":
            await asyncio.sleep(8)
        return PageResp(404, "")

    asked = []
    _as_registered(monkeypatch, [
        {"title": "Framework 16 worth it?", "url": "https://www.reddit.com/r/framework/comments/1abc/worth_it/",
         "snippet": ""}], asked)
    http = RedlibHttp(slow, ["https://slow.example"], SEARCH_ENGINE_DEADLINE_S=60)
    started = time.monotonic()
    hits, status = _run(http, config(FRONTENDS_PREFERRED={}, SEARCH_ENGINE_DEADLINE_S=2), "framework laptop 16")
    assert time.monotonic() - started < 2
    assert [h.url for h in hits] == ["https://www.reddit.com/r/framework/comments/1abc/worth_it/"]
    assert asked == [("site:reddit.com framework laptop 16", None)]
    assert "not answered within the 1s the search had left for redlib" in status.note
