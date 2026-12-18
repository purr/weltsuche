"""offline tests of nextcalls.py: the next calls a failed or empty reply
suggests.
run: uv run --frozen pytest -q tests/test_nextcalls.py"""

from types import SimpleNamespace

import pytest

from tests.helpers import QuietBreakers, calls_of, config, run
from weltsuche import fetch as fetch_mod
from weltsuche import files as files_mod
from weltsuche import nextcalls, onion, research, search
from weltsuche import request as request_mod
from weltsuche.models import EngineStatus, FetchReply, Hit, Page, Query, ResearchReply, SearchReply
from weltsuche.sitesearch.models import SiteSearchReply

# -- next calls --------------------------------------------------------------------------

def test_next_for_a_walled_page_skips_the_routes_tried():
    page = Page(url="https://e.org/news/solar-panels-2026.html", status=403, error="blocked by the site (http 403)",
                tried=["direct (chrome): blocked", "profile safari: blocked", "jina reader: http 451",
                       "browser: still a wall", "not tried, the fetch ran out of time (FETCH_DEADLINE_S): wayback, "
                       "archive.today"])
    assert calls_of(nextcalls.for_page(page)) == [
        ("fetch", {"requests": [{"url": "https://e.org/news/solar-panels-2026.html", "route": "wayback"}]}),
        ("fetch", {"requests": [{"url": "https://e.org/news/solar-panels-2026.html", "route": "archive_today"}]}),
        ("search", {"queries": [{"query": "e.org news solar panels"}]}),
    ]


def test_next_never_sends_a_secret_url_to_a_third_party():
    page = Page(url="https://e.org/doc?token=abc", status=403, error="http 403", tried=["direct (chrome): http 403"])
    assert fetch_mod.private_url(page.url)
    assert calls_of(nextcalls.for_page(page, private=True)) == [
        ("fetch", {"requests": [{"url": "https://e.org/doc?token=abc", "route": "browser"}]})]


def test_next_for_an_onion_page_is_nothing():
    # fetch reads an onion address through tor only and refuses every other route
    onion_page = "http://" + "a" * 56 + ".onion/forum/1"
    page = Page(url=onion_page, error="network error through tor: Timeout: Operation timed out; the onion service "
                                      "may be offline, as they often are: try again later, or another address")
    assert nextcalls.for_page(page, private=fetch_mod.private_url(onion_page)) == []
    assert nextcalls.for_page(page, rescue=False, private=True) == []
    # a gateway's or an archive's copy holds the address too, and fetch reads that through tor as well
    copy = Page(url="https://web.archive.org/web/2026/" + onion_page, status=404, error="http 404")
    assert nextcalls.for_page(copy, private=True) == []


def test_next_for_a_gone_page_read_without_rescues():
    # the title of a page that failed is the error page's own ("Not Found")
    page = Page(url="https://e.org/old", status=404, error="http 404", title="Not Found")
    assert calls_of(nextcalls.for_page(page, rescue=False)) == [
        ("fetch", {"requests": [{"url": "https://e.org/old"}]}),
        ("fetch", {"requests": [{"url": "https://e.org/old", "route": "wayback"}]}),
        ("fetch", {"requests": [{"url": "https://e.org/old", "route": "archive_today"}]}),
        ("search", {"queries": [{"query": "e.org old"}]}),
    ]
    assert nextcalls.for_page(Page(url="https://e.org/", text="fine")) == []


def test_next_for_an_empty_search():
    reply = SearchReply(query="solar panel efficiency", lang="de", region="de", results=[], engines=[], summary="")
    assert calls_of(nextcalls.for_search(reply, sites=["example.org"], time="week")) == [
        ("site_search", {"site": "example.org", "query": "solar panel efficiency"}),
        ("search", {"queries": [{"query": "solar panel efficiency", "lang": "de", "region": "de"}]}),
        ("search", {"queries": [{"query": "solar panel efficiency", "lang": "de", "region": "de",
                                 "sites": ["example.org"], "time": "week", "engines": ["deep"]}]}),
        ("search", {"queries": [{"query": "solar panel efficiency", "lang": "en", "sites": ["example.org"],
                                 "time": "week"}]}),
    ]
    reply.results = [Hit(title="t", url="https://e.org/")]
    assert nextcalls.for_search(reply) == []


def test_next_for_a_search_every_engine_refused_is_nothing():
    refused = [EngineStatus(engine=e, ok=False, count=0, note=onion.QUERY_REFUSED) for e in ("ahmia", "notevil")]
    reply = SearchReply(query="some query", lang="de", region="de", results=[], engines=refused, summary="")
    assert nextcalls.for_search(reply) == []
    reply.engines.append(EngineStatus(engine="bing", ok=False, count=0, note="blocked: http 403"))
    assert calls_of(nextcalls.for_search(reply))[0] == ("search", {"queries": [{"query": "some query", "lang": "de",
                                                                  "region": "de", "engines": ["deep"]}]})


def test_suggested_retries_preserve_filters():
    reply = SearchReply(query="manual", lang="de", region="at", results=[], engines=[], summary="")
    filters = dict(sites=["example.org"], exclude_sites=["ads.example.org"], time="day", filetype="pdf")
    assert calls_of(nextcalls.for_search(reply, max_results=3, **filters)) == [
        ("site_search", {"site": "example.org", "query": "manual"}),
        ("find_files", {"query": "manual", "filetypes": ["pdf"]}),
        ("search", {"queries": [{"query": "manual", "lang": "de", "region": "at"}]}),
        ("search", {"queries": [{"query": "manual", "lang": "de", "region": "at",
                                 **filters, "engines": ["deep"], "max_results": 3}]})]
    assert calls_of(nextcalls.for_search(reply, deep_asked=True, max_results=3, **filters))[3] == (
        "search", {"queries": [{"query": "manual", "lang": "en", **filters, "max_results": 3}]})


@pytest.mark.parametrize("size, expected", [
    (200, ["site_search", "find_files", "search", "suggest"]),
    (201, ["site_search", "find_files", "search"]),
    (300, ["site_search", "find_files", "search"]),
    (315, ["search"]),
])
def test_retries_observe_each_tools_query_limit(size, expected):
    reply = SearchReply(query="x" * size, lang="en", region="us", results=[], engines=[], summary="")
    calls = nextcalls.for_search(reply, sites=["example.org"], filetype="pdf", deep_asked=True)
    assert [c.tool for c in calls] == expected


def test_overlong_leads_leave_room_for_other_valid_retries():
    reply = SearchReply(query="x" * 315, lang="de", region="at", results=[], engines=[], summary="")
    calls = nextcalls.for_search(reply, sites=["example.org"], filetype="pdf")
    assert [c.tool for c in calls] == ["search", "search", "search"]
    queries = [Query(**c.args["queries"][0]) for c in calls]
    assert [(q.lang, q.engines) for q in queries] == [("de", None), ("de", ["deep"]), ("en", None)]


def test_normalized_filetype_can_exceed_the_tool_limit():
    reply = SearchReply(query="manual", lang="de", region="at", results=[], engines=[], summary="")
    calls = nextcalls.for_search(reply, filetype=("İ" * 40).lower())
    assert [c.tool for c in calls] == ["search", "suggest"]


def test_next_for_an_unfiltered_empty_search_ends_with_suggest():
    reply = SearchReply(query="manual", lang="en", region="us", results=[], engines=[], summary="")
    assert calls_of(nextcalls.for_search(reply, deep_asked=True)) == [
        ("suggest", {"query": "manual", "lang": "en", "region": "us"})]


def test_next_for_a_search_of_unknown_engines_only_is_the_search_without_them():
    reply = SearchReply(query="manual", lang="de", region="at", results=[], engines=[], summary="")
    assert calls_of(nextcalls.for_search(reply, searched=False, unknown_only=True)) == [
        ("search", {"queries": [{"query": "manual", "lang": "de", "region": "at"}]})]
    assert nextcalls.for_search(reply, searched=False) == []


def test_next_for_a_wall_served_as_a_page_searches_its_address_not_the_walls_title():
    page = Page(url="https://e.org/news/solar-panels-2026.html", status=200, title="Just a moment...",
                error="blocked: the page is a bot wall",
                tried=["direct (chrome): blocked", "jina reader: blocked", "browser: still a wall", "wayback: http 404"])
    assert calls_of(nextcalls.for_page(page)) == [
        ("fetch", {"requests": [{"url": "https://e.org/news/solar-panels-2026.html", "route": "archive_today"}]}),
        ("search", {"queries": [{"query": "e.org news solar panels"}]}),
    ]


def test_next_for_an_http_request_wall_and_not_for_a_post():
    reply = request_mod.HttpReply(status=403, url="https://e.org/api", method="GET", error="blocked by the site")
    assert calls_of(nextcalls.for_http(reply)) == [
        ("http_request", {"url": "https://e.org/api", "warmup": True}),
        ("fetch", {"requests": [{"url": "https://e.org/api"}]}),
        ("fetch", {"requests": [{"url": "https://e.org/api", "route": "browser"}]}),
    ]
    assert nextcalls.for_http(reply, method="POST") == []
    assert nextcalls.for_http(request_mod.HttpReply(status=200, url="https://e.org/api")) == []


def test_next_for_an_http_request_keeps_its_session_and_gives_fetch_no_withheld_value():
    reply = request_mod.HttpReply(status=403, url="https://e.org/api", method="GET", session="shop",
                                  error="blocked by the site")
    assert calls_of(nextcalls.for_http(reply)) == [
        ("http_request", {"url": "https://e.org/api", "warmup": True, "session": "shop"}),
        ("fetch", {"requests": [{"url": "https://e.org/api"}]}),
        ("fetch", {"requests": [{"url": "https://e.org/api", "route": "browser"}]}),
    ]
    # an inspect replay: http_request fills the value in for the session inspect kept it for, fetch never
    url = "https://a.example/1/indexes/items/query?x-algolia-api-key={withheld:query.x-algolia-api-key}&q=x"
    reply = request_mod.HttpReply(status=403, url=url, method="GET", session="inspect-a.example", error="http 403")
    assert calls_of(nextcalls.for_http(reply, private=fetch_mod.private_url(url))) == [
        ("http_request", {"url": url, "warmup": True, "session": "inspect-a.example"})]


def test_next_for_a_site_search_that_found_nothing():
    reply = SiteSearchReply(site="https://forum.e.org/", query="fan noise",
                            error="no search of forum.e.org answered: the site's own search could not be used and the "
                                  "web engines found nothing (see tried)")
    assert calls_of(nextcalls.for_site_search(reply, "forum.e.org")) == [
        ("search", {"queries": [{"query": "fan noise", "sites": ["forum.e.org"], "engines": ["deep"]}]}),
        ("links", {"url": "https://forum.e.org/", "depth": 1, "prefer": "fan noise"}),
    ]
    assert nextcalls.for_site_search(SiteSearchReply(site="x", query="q", error="not searched: bad"), "") == []


def test_next_for_find_files_that_found_nothing():
    reply = files_mod.FilesReply(query="STM32F103 datasheet", filetypes=["pdf"], langs=["en"])
    assert calls_of(nextcalls.for_files(reply)) == [
        ("find_files", {"query": "STM32F103 datasheet", "filetypes": ["pdf"], "langs": ["en", "ru", "zh"]}),
        ("dork_search", {"preset": "files", "query": "STM32F103 datasheet", "types": ["pdf"]}),
        ("search", {"queries": [{"query": "STM32F103 datasheet", "filetype": "pdf", "engines": ["deep"]}]}),
    ]
    # three asked (files.MAX_LANGS): the first and two new ones, never the call that found nothing
    reply = files_mod.FilesReply(query="STM32F103 datasheet", filetypes=["pdf"], langs=["de", "fr", "es"])
    assert calls_of(nextcalls.for_files(reply))[0] == (
        "find_files", {"query": "STM32F103 datasheet", "filetypes": ["pdf"], "langs": ["de", "en", "ru"]})


@pytest.mark.parametrize("limit", [None, 20, 50])
def test_research_removes_a_completed_deep_retry_after_saved_pages(monkeypatch, limit):
    root = "https://docs.example.org/"

    class Saved:
        def __init__(self):
            self.sources = {root: ("pages", "en", ["sample"])}

        async def pages(self, words, roots, limit, filetype=""):
            hit = Hit(title="saved", url=root + "a", engines=["local"])
            return [hit], EngineStatus(engine="local", ok=True, count=1)

    async def provider(rt, name, *args):
        if name == "brave":
            return [Hit(title="sample api", url=root + "b")], EngineStatus(engine=name, ok=True, count=1)
        return [], EngineStatus(engine=name, ok=False, count=0, note="unavailable")

    async def read(rt, requests, *args):
        return [FetchReply(url=r.url, error="unavailable") for r in requests]

    cfg = config(SEARCH_ESCALATION=[], ENGINES_BY_LANG={"*": ["google"]},
                 ENGINE_SETS={"deep": {"*": ["google", "brave"]}}, DISCUSSION_ENGINES={"*": []})
    rt = SimpleNamespace(config=cfg, corpus=Saved(), http=None, cache=None, breakers=QuietBreakers())
    monkeypatch.setattr(research, "_read", read)
    monkeypatch.setattr(search, "_run_engine", provider)
    query = Query(query="sample api", sites=["docs.example.org"], max_results=limit)
    reply = run(research.research(rt, [query], read=3))
    assert {h.url for h in reply.searches[0].results} == {root + "a", root + "b"}
    assert reply.next == reply.searches[0].next
    if limit:
        deep = [c.args["queries"][0] for c in reply.next if c.tool == "search"
                and c.args["queries"][0].get("engines") == ["deep"]]
        assert [q["max_results"] for q in deep] == ([50] if limit > research.ANGLE_RESULTS else [])
        return
    assert [c.tool for c in reply.next] == ["site_search", "search", "suggest"]
    assert reply.next[1].args["queries"] == [{"query": "sample api", "lang": "en", "region": "us"}]


def test_next_of_research_takes_its_searches_and_pages_in_turn():
    s = SearchReply(query="q", lang="en", region="us", results=[], engines=[], summary="",
                    next=nextcalls.calls(("search", {"query": "q", "engines": ["deep"]}), ("suggest", {"query": "q"})))
    p = FetchReply(url="https://e.org/", error="http 403",
                   next=nextcalls.calls(("fetch", {"url": "https://e.org/", "route": "wayback"})))
    reply = ResearchReply(searches=[s], pages=[p], summary="")
    assert calls_of(nextcalls.for_research(reply)) == [
        ("search", {"queries": [{"query": "q", "engines": ["deep"]}]}),
        ("fetch", {"requests": [{"url": "https://e.org/", "route": "wayback"}]}),
        ("suggest", {"query": "q"}),
    ]
