"""offline tests of nextcalls.py: the next calls a failed or empty reply
suggests.
run: uv run --frozen pytest -q tests/test_nextcalls.py"""

from tests.helpers import calls_of
from weltsuche import fetch as fetch_mod
from weltsuche import files as files_mod
from weltsuche import nextcalls, onion
from weltsuche import request as request_mod
from weltsuche.models import EngineStatus, FetchReply, Hit, Page, ResearchReply, SearchReply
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
        ("search", {"queries": [{"query": "solar panel efficiency", "lang": "de"}]}),
        ("search", {"queries": [{"query": "solar panel efficiency", "lang": "de", "engines": ["deep"]}]}),
        ("search", {"queries": [{"query": "solar panel efficiency", "lang": "en"}]}),
    ]
    reply.results = [Hit(title="t", url="https://e.org/")]
    assert nextcalls.for_search(reply) == []


def test_next_for_a_search_every_engine_refused_is_nothing():
    refused = [EngineStatus(engine=e, ok=False, count=0, note=onion.QUERY_REFUSED) for e in ("ahmia", "notevil")]
    reply = SearchReply(query="some query", lang="de", region="de", results=[], engines=refused, summary="")
    assert nextcalls.for_search(reply) == []
    reply.engines.append(EngineStatus(engine="bing", ok=False, count=0, note="blocked: http 403"))
    assert calls_of(nextcalls.for_search(reply))[0] == ("search", {"queries": [{"query": "some query", "lang": "de",
                                                                  "engines": ["deep"]}]})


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
