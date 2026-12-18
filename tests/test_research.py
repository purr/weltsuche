"""offline tests of research.py: what is read, per site and per search.
run: uv run --frozen pytest -q tests/test_research.py"""

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.helpers import GN_LINK, QuietBreakers, config, run
from weltsuche import fetch as fetch_mod
from weltsuche import forums
from weltsuche import research as research_mod
from weltsuche import search, server
from weltsuche.models import (UNTRUSTED, EngineStatus, FetchReply, FetchRequest, Hit, Page, Query, ResearchReply,
                               SearchReply)
from weltsuche.sites import codehosts, hn

# -- research ----------------------------------------------------------------------------

def _reply(q, urls):
    return SearchReply(query=q, lang="en", region="", engines=[], summary="",
                       results=[Hit(title=u, url=u) for u in urls])


@pytest.fixture(autouse=True)
def page_sizes_of_the_fixtures(request, monkeypatch):
    # the pages and threads below were written against these sizes (until 2026-12-09 the defaults), to cut
    # leads and passages at known points; the tests of the reply's size run at the real ones
    if "real_budgets" not in request.node.name:
        monkeypatch.setattr(research_mod, "PAGES_BUDGET_CHARS", 78000)
        monkeypatch.setattr(research_mod, "PAGE_MAX_CHARS", 6000)


@pytest.fixture(autouse=True)
def no_angles(request, monkeypatch):
    """the searches of these tests are thin on purpose; the angles (their own
    tests below) would ask the engines past their stand-in searches."""
    if "widen" not in request.node.name and "angle" not in request.node.name:
        monkeypatch.setattr(research_mod, "ANGLE_SEARCHES", 0)


def test_sensitive_hits_never_become_initial_spare_or_later_reads():
    private = "https://example.org/invite/hidden"
    public = "https://example.org/intro"
    for pair in ([private, public], [public, private]):
        s = _reply("q", pair)
        picked, origin, skipped, spares = research_mod.pick([s], read=1, per_site=2)
        assert picked == [public] and not spares and private not in origin
        assert private not in str(skipped)
        more = research_mod._next_hits([(s, ["example.org"])], 2, lambda h: h.url, lambda h: True)
        assert [h.url for h, _, _ in more] == [public]


def test_research_angles_and_all_automatic_reads_are_anonymous(monkeypatch):
    seen = []

    async def searches(rt, *args, **kwargs):
        s = _reply("orchids", ["https://github.com/example/project"])
        s.lang = "fi"
        return [s]

    async def one(rt, *args, **kwargs):
        seen.append(("angle", rt.config.GITHUB_AUTH))
        return _reply("orchids", [])

    async def source(rt, url, *args, **kwargs):
        seen.append(("read", rt.config.GITHUB_AUTH))
        return Page(url=url, text="public readme\n\n" * 3000, status=200), True

    monkeypatch.setattr(search, "search_many", searches)
    monkeypatch.setattr(search, "search", one)
    monkeypatch.setattr(fetch_mod, "_page", source)
    rt = SimpleNamespace(config=config(GITHUB_AUTH="gh"))
    reply = run(research_mod.research(rt, [Query(query="orchids")], read=1, max_chars=400))
    assert reply.pages and seen[0] == ("angle", "none")
    assert len(seen) >= 3 and all(item == ("read", "none") for item in seen[1:])
    assert rt.config.GITHUB_AUTH == "gh"


@pytest.mark.parametrize("engine", ["github", "github_code"])
@pytest.mark.parametrize("status", [404, 503])
def test_github_search_results_stay_on_github_when_an_anonymous_read_fails(monkeypatch, engine, status):
    urls = ["https://github.com/demo/hidden", "https://github.com/demo/open"]
    seen = []

    async def searches(rt, *args, **kwargs):
        reply = _reply("orchids", urls)
        for hit in reply.results:
            hit.engines = [engine]
        return [reply]

    async def read(rt, url, lang, raw, route, rescue, fresh):
        seen.append((url, rt.config.GITHUB_AUTH, rescue))
        if url == urls[0]:
            return Page(url=url, status=status, error=f"http {status}"), False
        return Page(url=url, status=200, text="orchids"), False

    monkeypatch.setattr(search, "search_many", searches)
    monkeypatch.setattr(fetch_mod, "_page", read)
    rt = SimpleNamespace(config=config(GITHUB_AUTH="gh"))
    reply = run(research_mod.research(rt, [Query(query="orchids", engines=[engine])], read=2))
    assert any(p.text == "orchids" for p in reply.pages)
    assert all(not p.next for p in reply.pages)
    assert sorted(seen) == [(u, "none", False) for u in urls]


def test_research_pick_round_robin_and_caps():
    a = _reply("a", ["https://x.com/1", "https://x.com/2", "https://x.com/3", "https://y.org/1"])
    b = _reply("b", ["https://z.de/1", "https://x.com/1", "https://w.io/1"])
    urls, origin, skipped, spares = research_mod.pick([a, b], read=4, per_site=2)
    assert urls == ["https://x.com/1", "https://z.de/1", "https://x.com/2", "https://w.io/1"]
    assert origin["https://z.de/1"].query == "b"
    # every result not read is named with its reason
    reasons = " ".join(skipped)
    assert "https://x.com/3" in reasons and "https://y.org/1" in reasons
    assert spares == ["https://y.org/1"]


def test_research_per_site_counts_the_registrable_domain():
    a = _reply("a", ["https://www.bbc.com/news/1", "https://news.bbc.com/2", "https://bbc.com/3", "https://e.org/1"])
    urls, _, skipped, _ = research_mod.pick([a], read=4, per_site=2)
    assert urls == ["https://www.bbc.com/news/1", "https://news.bbc.com/2", "https://e.org/1"]
    assert any("https://bbc.com/3: per_site=2 already read from bbc.com" in s for s in skipped)


def test_research_per_site_counts_a_doi_links_registrant():
    # a registrant is one publisher (fetch.host_key): as one site, doi.org,
    # per_site=2 kept the third and fourth paper of four publishers out (2026-11-28)
    a = _reply("a", ["https://doi.org/10.1056/a", "https://dx.doi.org/10.1056/b", "https://doi.org/10.1056/c",
                     "https://doi.org/10.1200/d", "https://doi.org/10.1016/e", "https://www.nejm.org/doi/10.1056/f",
                     "https://doi.org/10.1038/g"])
    urls, _, skipped, _ = research_mod.pick([a], read=10, per_site=2)
    assert urls == ["https://doi.org/10.1056/a", "https://dx.doi.org/10.1056/b", "https://doi.org/10.1200/d",
                    "https://doi.org/10.1016/e", "https://www.nejm.org/doi/10.1056/f", "https://doi.org/10.1038/g"]
    assert skipped == ["https://doi.org/10.1056/c: per_site=2 already read from doi.org/10.1056"]


def _papers(query, *hits):
    return SearchReply(query=query, lang="en", region="", engines=[], summary="",
                       results=[Hit(title=f"paper {i}", url=url, doi=doi) for i, (url, doi) in enumerate(hits)])


@pytest.mark.parametrize("order", [(0, 1, 2), (0, 2, 1), (2, 0, 1)])
def test_research_reads_a_paper_once_whatever_addresses_its_searches_list_it_at(order):
    # web's hit on pubmed's page names no doi, crossref's doi.org link names
    # it, and pubmed's own hit names both: one paper, in any order of searches
    searches = [_papers("web", ("https://pubmed.ncbi.nlm.nih.gov/123/", ""), ("https://e.org/1", "")),
                _papers("crossref", ("https://doi.org/10.1000/ABC", ""), ("https://f.org/2", "")),
                _papers("pubmed", ("https://pubmed.ncbi.nlm.nih.gov/123", "10.1000/abc"), ("https://g.org/3", ""))]
    searches = [searches[i] for i in order]
    urls, _, skipped, _ = research_mod.pick(searches, read=10, per_site=2)
    # the first listing read, the others passed over as the same page
    assert urls == [searches[0].results[0].url, *(s.results[1].url for s in searches)] and skipped == []


_TITLE = "Demystifying Oversmoothing in Attention-Based Graph Neural Networks"
_SCIENCE = frozenset({"crossref", "arxiv", "dblp", "zbmath"})


def _listed(query, *hits):
    return SearchReply(query=query, lang="en", region="", engines=[], summary="",
                       results=[Hit(title=title, url=url, doi=doi, engines=engines, snippet=snippet)
                                for title, url, doi, engines, snippet in hits])


def test_research_reads_a_paper_its_searches_list_under_one_title_once():
    # one search's crossref hit with the doi, another's dblp hit of the title without one: the merge's title key
    searches = [_listed("a", (_TITLE, "https://doi.org/10.52202/075280-1524", "10.52202/075280-1524", ["crossref"],
                              "2023-12 · Wu"), ("Other", "https://e.org/1", "", ["startpage"], "")),
                _listed("b", (_TITLE + ".", "https://papers.nips.cc/paper/6e4c.html", "", ["dblp"], "NeurIPS · 2023"),
                        (_TITLE, "https://web.example/copy", "", ["startpage"], ""))]
    urls, _, skipped, _ = research_mod.pick(searches, read=10, per_site=2, papers=_SCIENCE)
    # a web engine's hit of the title keeps its address, as in the merge
    assert urls == ["https://doi.org/10.52202/075280-1524", "https://e.org/1", "https://web.example/copy"]
    assert skipped == []
    # a paper of another year under the title, and two hits of a title one search kept apart, are read each
    searches[1].results[0].snippet = "NeurIPS · 2010"
    searches.append(_listed("c", (_TITLE, "https://zbmath.org/1", "", ["zbmath"], ""),
                            (_TITLE, "https://zbmath.org/2", "", ["zbmath"], "")))
    urls, _, _, _ = research_mod.pick(searches, read=10, per_site=5, papers=_SCIENCE)
    assert "https://papers.nips.cc/paper/6e4c.html" in urls and {"https://zbmath.org/1", "https://zbmath.org/2"} <= set(urls)


def test_research_marks_every_listing_of_a_paper_it_read(monkeypatch):
    async def source(url):
        return Page(url=url, title=url, text="the abstract")

    searches = [_papers("web", ("https://pubmed.ncbi.nlm.nih.gov/123/", "")),
                _papers("crossref", ("https://doi.org/10.1000/abc", ""), ("https://f.org/2", "")),
                _papers("pubmed", ("https://pubmed.ncbi.nlm.nih.gov/123", "10.1000/abc"))]
    reply = _read_from(monkeypatch, searches, source, read=1)
    assert [p.url for p in reply.pages] == ["https://pubmed.ncbi.nlm.nih.gov/123/"]
    assert [[h.snippet for h in s.results] for s in reply.searches] == [["[read, see pages]"],
                                                                        ["[read, see pages]", ""],
                                                                        ["[read, see pages]"]]
    assert reply.skipped == ["https://f.org/2: past read=1"]


def test_research_counts_a_google_news_link_under_its_publisher():
    # google_news.parse's snippet: "Publisher (https://publisher) · date"; fetch reads the publisher's page
    publishers = ["https://www.news-a.example", "https://www.news-b.example", "https://www.news-c.example",
                  "https://www.news-b.example", "https://www.news-b.example", "https://www.news-d.example"]
    hits = [Hit(title=f"story {i}", url=f"https://news.google.com/rss/articles/CBMi{i}abc?oc=5",
                snippet=f"Publisher {i} ({site}) · 2026-11-26") for i, site in enumerate(publishers)]
    reply = SearchReply(query="q", lang="de", region="de", engines=[], summary="", results=hits)
    urls, _, skipped, _ = research_mod.pick([reply], read=6, per_site=2)
    assert urls == [h.url for i, h in enumerate(hits) if i != 4]
    assert skipped == ["https://news.google.com/rss/articles/CBMi4abc?oc=5: per_site=2 already read from news-b.example"]


def test_research_reads_public_google_news_ids_but_withholds_secret_links():
    links = [GN_LINK, GN_LINK + "&token=private", GN_LINK.replace("://", "://user@"),
             GN_LINK.replace("news.google.com", "news.example.org"), GN_LINK.replace("/rss/", "/other/")]
    urls, _, skipped, _ = research_mod.pick([_reply("news", links)], read=5, per_site=5)
    assert urls == [GN_LINK] and len(skipped) == 4
    assert all("private" not in msg and "CBMi" not in msg for msg in skipped)


def test_research_reads_on_past_a_hit_whose_address_has_no_host():
    a = _reply("a", ["http://[::1/x", "https://e.org/1"])
    urls, _, skipped, _ = research_mod.pick([a], read=6, per_site=2)
    assert urls == ["https://e.org/1"]
    assert skipped == ["a link that does not parse: not read"]


def test_a_link_left_out_of_the_reads_is_named_once_without_its_token():
    notion = "https://www.notion.so/Guide-0123456789abcdef0123456789abcdef"
    doc = "https://docs.google.com/document/d/1AbCdEfGhIjKlMnOpQrStUvWxYz0123456789abcd/edit"
    a = _reply("a", [notion, "https://e.org/1"])
    b = _reply("b", [notion, doc])
    urls, _, skipped, _ = research_mod.pick([a, b], read=6, per_site=2)
    assert urls == ["https://e.org/1"]
    assert skipped == ["www.notion.so/…: not read, its address carries a login, a secret or a token",
                       "docs.google.com/document/…: not read, its address carries a login, a secret or a token"]


def test_research_reads_a_baijiahao_article_and_skips_baidus_results_pages():
    # "baidu.com/s?" took this article for a results page (eval science-zh-diabetes-prevalence-guideline)
    article = "http://baijiahao.baidu.com/s?id=1234567890&wfr=spider&for=pc"
    a = _reply("a", ["https://www.baidu.com/s?wd=x", "https://m.baidu.com/s?word=x", "https://baidu.com/s?wd=y",
                     article])
    urls, _, skipped, _ = research_mod.pick([a], read=4, per_site=2)
    assert urls == [article]
    assert skipped == ["https://www.baidu.com/s?wd=x: a search engine's own page",
                       "https://m.baidu.com/s?word=x: a search engine's own page",
                       "https://baidu.com/s?wd=y: a search engine's own page"]


def test_research_caps_a_search_limited_to_sites_at_per_site_too(monkeypatch):
    # eval general-de-geg-2023-bgbl: read past per_site, the limited search's
    # third pdf, the trap, took the place of the page with the date asked for
    async def searches(rt, queries, concurrency=3, deadline=None):
        return [_reply("law amendment", ["https://law.example/2023/280.html", "https://law.example/2023/280.pdf",
                                         "https://law.example/2026/226.pdf"]),
                _reply("law amendment wiki", ["https://news.example/law", "https://wiki.example/law",
                                              "https://blog.example/law"])]

    async def pages(rt, requests, replace=None):
        # each fills its share: no room is left for reads past per_site
        return [FetchReply(url=r.url, text="l" * r.max_chars, chars_total=r.max_chars, chars_returned=r.max_chars)
                for r in requests]

    monkeypatch.setattr(search, "search_many", searches)
    monkeypatch.setattr(fetch_mod, "fetch_many", pages)
    queries = [Query(query="law amendment", sites=["law.example"]), Query(query="law amendment wiki")]
    reply = run(research_mod.research(SimpleNamespace(config=config()), queries, read=5))
    assert [p.url for p in reply.pages] == [
        "https://law.example/2023/280.html", "https://news.example/law", "https://law.example/2023/280.pdf",
        "https://wiki.example/law", "https://blog.example/law"]
    assert reply.skipped == ["https://law.example/2026/226.pdf: per_site=2 already read from law.example"]


def _read_from(monkeypatch, hits, source, queries=None, **kwargs):
    """research's reply for `queries` (q0, q1, ... by default), whose
    searches found `hits` (a list of urls or a SearchReply a query), each
    page read by fetch_many and fetch themselves from `source(url)`, a
    coroutine that gives its Page: only the searches and the pages' sources
    are stand-ins."""
    queries = queries or [Query(query=f"q{i}") for i in range(len(hits))]

    async def searches(rt, qs, concurrency=3, deadline=None):
        return [urls if isinstance(urls, SearchReply) else _reply(q.query, urls) for q, urls in zip(qs, hits)]

    async def page(rt, url, lang, raw, route, rescue, fresh):
        return await source(url), False

    monkeypatch.setattr(search, "search_many", searches)
    monkeypatch.setattr(fetch_mod, "_page", page)
    return run(research_mod.research(SimpleNamespace(config=config()), queries, **kwargs))


def _site_pages(monkeypatch, pages, hits, queries, **kwargs):
    """_read_from, the pages' texts in `pages` ({url: text})."""
    async def source(url):
        return Page(url=url, title=url, text=pages[url])

    return _read_from(monkeypatch, hits, source, queries, **kwargs)


def test_research_reads_a_search_limited_to_sites_past_per_site_while_its_pages_leave_room(monkeypatch):
    # eval dev-curl-retry-all-errors: curl.se's man page, the reference asked
    # for, ranked 4th of the search limited to curl.se behind short pages
    manual = "\n".join([*(f"--option-{i} does another thing entirely." + _AXIS for i in range(30)),
                        "--retry-all-errors: retry on any error; to retry on http errors, combine with --fail. "
                        "Added in 7.71.0."])
    pages = {"https://docs.example/a": "a short page on retries", "https://docs.example/b": "another short page",
             "https://docs.example/c": "a third short page", "https://docs.example/manual": manual,
             "https://blog.example/x": "a blog post on retries"}
    hits = [["https://docs.example/a", "https://docs.example/b", "https://docs.example/c", "https://docs.example/manual"],
            ["https://blog.example/x"]]
    queries = [Query(query="tool retry-all-errors", sites=["docs.example"]), Query(query="tool retry-all-errors added")]
    reply = _site_pages(monkeypatch, pages, hits, queries, read=3, focus="retry-all-errors combine fail added")
    # the pages read first keep their places; the reads past per_site come after them
    assert [p.url for p in reply.pages] == ["https://docs.example/a", "https://blog.example/x", "https://docs.example/b",
                                            "https://docs.example/c", "https://docs.example/manual"]
    room = 3 * 6000 - sum(len(p.text) for p in reply.pages[:3])
    assert "combine with --fail. Added in 7.71.0." in reply.pages[4].text
    assert reply.pages[4].notes[-1] == (f"research: read as one more page of its search limited to docs.example: the "
                                        f"pages read before it left {room} characters of their shares unused")
    assert reply.skipped == []
    assert reply.summary == ("2 searches, 5 results; read 5 of 5 pages, 2 of them read as more of the searches limited "
                             "to sites (see their notes)")


def test_research_reads_past_per_site_only_what_the_room_left_holds(monkeypatch):
    # 18000 characters of shares, 9005 of them unused: room for one page, and
    # that one takes 4000 of them, which leaves less than a share
    pages = {"https://docs.example/a": "y" * 3000, "https://docs.example/b": "x" * 5990, "https://blog.example/x": "short",
             "https://docs.example/c": "z" * 4000, "https://docs.example/d": "the fourth page"}
    hits = [["https://docs.example/a", "https://docs.example/b", "https://docs.example/c", "https://docs.example/d"],
            ["https://blog.example/x"]]
    queries = [Query(query="tool retries", sites=["docs.example"]), Query(query="tool retries blog")]
    reply = _site_pages(monkeypatch, pages, hits, queries, read=3)
    assert [p.url for p in reply.pages] == ["https://docs.example/a", "https://blog.example/x", "https://docs.example/b",
                                            "https://docs.example/c"]
    assert reply.pages[3].text == "z" * 4000 and reply.pages[3].notes[-1].endswith("left 9005 characters of their "
                                                                                    "shares unused")
    assert reply.skipped == ["https://docs.example/d: past read=3"]


def test_research_refocuses_long_pages(monkeypatch):
    async def focused(rt, url, lang=None, max_chars=None, offset=0, raw=False, focus=None, **kw):
        return FetchReply(url=url, text=f"[at 51200] {focus}: 280.5 g", chars_total=76417, offset=0, chars_returned=20,
                          truncated=False)

    monkeypatch.setattr(fetch_mod, "fetch", focused)
    req = FetchRequest(url="https://e.org/a.pdf", max_chars=6000)
    head = FetchReply(url=req.url, text="cover, contents", chars_total=76417, offset=0, chars_returned=15, truncated=True)
    out = asyncio.run(research_mod._refocused(None, req, head, "野菜摂取量", "a.pdf"))
    assert out.text.startswith("[at 51200] 野菜摂取量") and "no focus given" in out.notes[-1]
    # a page that fit, or a partial one (not cached) outside a call, stays as it came
    for page in (head.model_copy(update={"truncated": False}), head.model_copy(update={"partial": True})):
        assert asyncio.run(research_mod._refocused(None, req, page, "q", "")) is page
    # inside a call a partial page comes again from the call's own pages: a long pdf read
    # in part stayed its first slice though the call held its pages (2026-11-30)
    with fetch_mod.one_call():
        out = asyncio.run(research_mod._refocused(None, req, head.model_copy(update={"partial": True}), "野菜摂取量",
                                                  "a.pdf"))
    assert out.text.startswith("[at 51200] 野菜摂取量")


# chart labels: a line with them is over half of FOCUS_PASSAGE_CHARS, so
# each line is a passage of its own, and they hold no word of the queries below
_AXIS = " 0 20 40 60 80 100" * 17


def _read_one(monkeypatch, page, query, hit_title, max_chars=None, lang="en"):
    """research's reply for `query` whose one hit is `page`, read through
    fetch's own slicing and focus: only the search and the page's source are
    stand-ins. max_chars None: the share of 6000 characters an english page
    gets."""
    async def searches(rt, queries, concurrency=3, deadline=None):
        return [SearchReply(query=query, lang=lang, region="", engines=[], summary="",
                            results=[Hit(title=hit_title, url=page.url)])]

    async def source(rt, url, lang, raw, route, rescue, fresh):
        return page, True

    monkeypatch.setattr(search, "search_many", searches)
    monkeypatch.setattr(fetch_mod, "_page", source)
    rt = SimpleNamespace(config=config())
    return run(research_mod.research(rt, [Query(query=query, lang=lang)], read=1, max_chars=max_chars))


def _one_page(monkeypatch, query, hit_title, page_title, lines, max_chars=900, kind="", **meta):
    """research's reply for `query` whose one hit is a page of `lines` (with
    the fields `meta`: author, date) at pages.example (_read_one)."""
    page = Page(url="https://pages.example/doc", title=page_title, kind=kind, text="\n".join(lines), **meta)
    return _read_one(monkeypatch, page, query, hit_title, max_chars, lang="ja")


# the title as the search hit gives it (a pdf has none of its own), or as
# the page gives it under a hit titled with its file name
@pytest.mark.parametrize("hit_title, page_title", [
    ("[PDF] 令和元年 国民健康・栄養調査結果の概要 - 厚生労働省", ""),
    ("000123.pdf", "令和元年 国民健康・栄養調査結果の概要"),
])
def test_research_refocuses_a_long_page_on_the_words_its_title_lacks(monkeypatch, hit_title, page_title):
    # eval science-ja-salt-intake-2019-mhlw: the title's words filled the
    # share with the cover and the method, and the numbers were left out
    cover = "令和元年 国民健康・栄養調査結果の概要 目次 Ⅰ 調査の概要 Ⅱ 結果の概要 第１章 食塩摂取量の状況 第２章 野菜摂取量の状況"
    method = "Ⅰ 調査の概要 令和元年 国民健康・栄養調査結果の概要は、国民の身体の状況、栄養摂取量及び生活習慣の状況を明らかにする。"
    numbers = ("食塩摂取量の平均値は10.1g であり、男性 10.9 g、女性 9.3 g である。"
               "野菜摂取量の平均値は 280.5 g であり、男性 288.3 g、女性 273.6 g である。")
    # the numbers lie past the first slice of 900 characters
    reply = _one_page(monkeypatch, "令和元年 国民健康・栄養調査結果の概要 食塩摂取量の平均値 野菜摂取量", hit_title,
                      page_title, [cover + _AXIS, method + _AXIS, "参考 " + _AXIS, numbers + _AXIS])
    page = reply.pages[0]
    assert "280.5 g" in page.text and "10.9 g" in page.text and "国民の身体の状況" not in page.text
    assert page.notes[-1].endswith("these are its passages for the query that found it, without the words its "
                                   "title carries, those that name more of the query first")


def test_research_ranks_the_passages_for_a_broad_word_its_title_lacks_by_the_whole_query(monkeypatch):
    # a q&a page titled with its question leaves "python" of the query: by
    # that word alone, the related questions that name it came first, in page order
    lines = ["How to read a file line by line?" + _AXIS, "Asked 12 years ago, viewed 3m times." + _AXIS,
             *(f"Related: python {topic}" + _AXIS for topic in ("string formatting", "list sorting", "dict merging")),
             "Answer: in python, open the file and read it line by line with a for loop." + _AXIS, "Thanks." + _AXIS]
    page = _one_page(monkeypatch, "python read a file line by line", "How to read a file line by line?",
                     "How to read a file line by line?", lines).pages[0]
    assert "open the file and read it line by line" in page.text and len(page.text) <= 900
    assert page.notes[-1].endswith("without the words its title carries, those that name more of the query first")


@pytest.mark.parametrize("query, hit_title, page_title, lines, answer", [
    # eval dev-steam-rm-rf-issue: "folder" was all the titles left, and its
    # passages filled 2468 of 6000 characters without the rm -rf line
    ("photo app moved library folder deleted every picture",
     "Moved the library. Ran the photo app. It deleted every picture on the disk",
     "Moved the library. Ran the photo app. It deleted every picture on the disk · example/photos#12",
     ["Moved the library to a second disk and started the app again." + _AXIS,
      "Nothing was left on the disk afterwards." + _AXIS, "Two more reports came in the same week." + _AXIS,
      "The new folder was empty after that." + _AXIS,
      "The cleanup step runs rm -rf on the old library path, so it deleted every picture the user had." + _AXIS,
      "Thanks for the quick reply." + _AXIS],
     "rm -rf on the old library path"),
    # the author and the year are all a paper's titles leave, and its abstract repeats only the title's words
    ("Open intensive care records database Smith 2016 Example Journal",
     "Open intensive care records database - Example Journal", "Open intensive care records database",
     ["Open intensive care records database" + _AXIS, "Smith A, Jones B, Lee C" + _AXIS, "Data descriptor." + _AXIS,
      "Received in January, accepted in April." + _AXIS, "Background and design." + _AXIS,
      "Abstract: the open intensive care records database holds 12,345 hospital admissions." + _AXIS,
      "Cite as: Smith A et al., Example Journal 2016." + _AXIS],
     "12,345 hospital admissions"),
])
def test_research_reads_a_long_page_for_its_whole_query_when_the_words_its_titles_lack_all_fit(
        monkeypatch, query, hit_title, page_title, lines, answer):
    page = _one_page(monkeypatch, query, hit_title, page_title, lines).pages[0]
    assert answer in page.text and len(page.text) <= 900
    assert page.notes[-1].endswith("no focus given: these are its passages for the query that found it")


def test_research_reads_a_papers_abstract_when_its_titles_leave_only_its_author_and_year(monkeypatch):
    # eval science-mimic3-cohort-size: "johnson 2016" is all a paper's titles
    # leave of its query; their passages, the byline, the dates and a long
    # reference list, fill the share past an abstract that repeats only the
    # title's words
    query = "Open intensive care records database Smith 2016 Example Journal"
    lines = ["Open intensive care records database" + _AXIS, "Smith A, Jones B, Lee C" + _AXIS,
             "Received 12 January 2016, accepted 14 April 2016, published 24 May 2016." + _AXIS,
             "Abstract: the open intensive care records database holds 12,345 hospital admissions." + _AXIS,
             "References" + _AXIS,
             *(f"{i}. Smith A, Jones B, Lee C. Care records, part {i}. Example Journal 2016;{i}:1-9." for i in range(1, 13))]
    page = _one_page(monkeypatch, query, "Open intensive care records database - Example Journal",
                     "Open intensive care records database", lines, author="Smith A; Jones B; Lee C",
                     date="2016-05-24").pages[0]
    assert page.text.startswith("[at 0] Open intensive care records database")
    assert "12,345 hospital admissions" in page.text and "Received 12 January" not in page.text
    assert page.notes[-1].endswith("its title and its author, date or site name carry the query that found it: its "
                                   "opening passage, then its passages for the query")


def test_research_refocus_counts_the_identifiers_fetch_counts(monkeypatch):
    # fetch._focus counts "E_Sarbeco_F" as a word: without it a correspondence
    # line outranked the primer table (eval science-corman-drosten-egene-primers)
    query = "Corman Drosten 2020 Eurosurveillance E_Sarbeco_F E_Sarbeco_R E_Sarbeco_P1 primer probe sequences"
    title = "Detection of 2019 novel coronavirus (2019-nCoV) by real-time RT-PCR"
    assert research_mod._untitled(query, (f"{title} - PMC", "")) == (
        "corman drosten 2020 eurosurveillance e_sarbeco_f e_sarbeco_r e_sarbeco_p1 primer probe sequences")
    lines = [title + _AXIS, "The protocol was set up in the weeks before virus isolates were shared." + _AXIS,
             "Laboratories in several countries took part." + _AXIS,
             "Correspondence: V Corman, C Drosten, Eurosurveillance 2020, primer design" + _AXIS,
             "Corman and Drosten described the first assays in Eurosurveillance in 2020." + _AXIS,
             "Table 1. Primers and probes: E_Sarbeco_F ACAGGTACGTTAATAGTTAATAGCGT, E_Sarbeco_R "
             "ATATTGCAGCAGTACGCACACA, E_Sarbeco_P1 ACACTAGCCATCCTTACTGCGCTTCG" + _AXIS]
    page = _one_page(monkeypatch, query, f"{title} - PMC", title, lines).pages[0]
    assert "E_Sarbeco_F ACAGGTACGTTAATAGTTAATAGCGT" in page.text


def test_research_leaves_a_json_page_as_fetch_shaped_it(monkeypatch):
    # focus does not apply to json: read again at a smaller share for the
    # opening, it came shaped anew behind "[at 0] " and no longer parsed
    focused, read = [], fetch_mod.fetch

    async def fetch(*args, **kwargs):
        focused.extend(f for f in [kwargs.get("focus")] if f)
        return await read(*args, **kwargs)

    monkeypatch.setattr(fetch_mod, "fetch", fetch)
    releases = [{"name": f"release {i}", "notes": "fixes"} for i in range(60)]
    page = _one_page(monkeypatch, "release list", "Release list", "Release list", [json.dumps(releases)],
                     max_chars=1500, kind="json").pages[0]
    assert json.loads(page.text)[0] == {"name": "release 0", "notes": "fixes"}
    assert page.truncated and not any(n.startswith("research:") for n in page.notes)
    # nor is it read again: shaping a long json costs a thread its parse each time
    assert focused == []


# a post that never repeats its own title, and replies that quote it
_POST = "毎朝の勉強はいつもあの席でしていた。代わりの席はどこにもない。返却ポストも来月で撤去だそうだ。"
_REPLIES = ["駅前の図書館が閉まる！！！ これ読んだ。駅前の図書館が閉まるのは本当に困る。",
            "駅前の図書館が閉まるって話、うちの近所でも同じだった。",
            "駅前の図書館が閉まる件、署名が始まったらしい。"]
# lines without a word of the query
_FILLER = ["雨の日は窓際の席が寒かった。自転車置き場も狭かった。" + _AXIS,
           "閲覧室の椅子は古かったが、静かだった。" + _AXIS]


def _post_page(monkeypatch, lines, max_chars=900):
    return _one_page(monkeypatch, "駅前の図書館が閉まる", "駅前の図書館が閉まる！！！ - 匿名ダイアリー",
                     "駅前の図書館が閉まる！！！", lines, max_chars=max_chars).pages[0]


def test_research_gives_a_page_its_query_names_its_opening_passage_first(monkeypatch):
    # eval social-hatena-hoikuen-ochita: replies that quote a post's title
    # outranked the post, which never repeats its own title
    page = _post_page(monkeypatch, [_POST + _AXIS, *(r + _AXIS for r in _REPLIES)])
    assert page.text.startswith("[at 0] 毎朝の勉強はいつもあの席でしていた。")
    assert page.text.count("[at ") == 2 and "これ読んだ" in page.text and len(page.text) <= 900
    assert page.chars_returned == len(page.text)
    assert page.notes[-1].endswith("its title carries the query that found it: its opening passage, then its "
                                   "passages for the query")


def test_research_gives_the_whole_share_to_a_page_whose_opening_names_its_query(monkeypatch):
    # room kept for an opening that _focus picks itself cost the hacker news
    # thread of eval social-hn-dropbox-curlftpfs two passages
    page = _post_page(monkeypatch, ["駅前の図書館が閉まる。毎朝の勉強はいつもあの席でしていた。" + _AXIS, *_FILLER,
                                    *(r + _AXIS for r in _REPLIES[1:])])
    assert page.text.startswith("[at 0] 駅前の図書館が閉まる。毎朝の勉強は") and page.text.count("[at 0] ") == 1
    assert "うちの近所でも同じだった" in page.text and "署名" not in page.text and len(page.text) <= 900


def test_research_puts_no_second_opening_in_front_of_a_smaller_read_that_holds_it(monkeypatch):
    # the whole share took two replies that name the query more often; the
    # share less the opening fits the opening itself and one of them
    opening = "駅前の図書館が閉まる。" + " 0 20 40 60 80 100" * 16
    thrice = "駅前の図書館が閉まる、駅前の図書館が閉まる、駅前の図書館が閉まる。" + _AXIS
    twice = "署名が始まった。駅前の図書館が閉まる、駅前の図書館が閉まる。" + " 0 20 40 60 80 100" * 23
    page = _post_page(monkeypatch, [opening, *_FILLER, thrice, twice], max_chars=1000)
    assert page.text.startswith("[at 0] 駅前の図書館が閉まる。 0 20") and page.text.count("[at 0] ") == 1
    assert "駅前の図書館が閉まる、駅前の図書館が閉まる、駅前の図書館が閉まる。" in page.text
    assert "署名" not in page.text and len(page.text) <= 1000


def test_research_leaves_a_page_alone_when_its_opening_leaves_too_little_room(monkeypatch):
    # fetch sends 200 characters at least: behind the opening they overran the share
    page = _post_page(monkeypatch, [_POST + _AXIS, *(r + _AXIS for r in _REPLIES)], max_chars=500)
    assert page.text.startswith("毎朝の勉強はいつもあの席でしていた。") and "[at " not in page.text
    assert len(page.text) <= 500 and not any(n.startswith("research:") for n in page.notes)


def test_research_leaves_a_page_its_query_names_alone_when_no_passage_mentions_the_query(monkeypatch):
    # the first slice opens with the post already: the opening in front of it came twice
    page = _post_page(monkeypatch, [_POST + _AXIS, *_FILLER, *_FILLER])
    assert page.text.startswith("毎朝の勉強はいつもあの席でしていた。") and "[at " not in page.text
    assert not any(n.startswith("research:") for n in page.notes)


def test_research_refocus_drops_a_word_that_would_bring_back_a_titles_pair():
    # _focus splits the focus again: "糖尿病流行病学" would bring back the title's "糖尿" and "尿病"
    assert research_mod._untitled("中国2型糖尿病防治指南（2020年版） 糖尿病流行病学 患病率",
                                  ("中国 2 型糖尿病防治指南(2020 年版)", "")) == "病流 流行 行病 病学 患病率"
    assert research_mod._untitled("保育園落ちた日本死ね", ("保育園落ちた日本死ね！！！ - 匿名ダイアリー", "")) == ""


# -- a thread's opening post, a q&a page's best answers -----------------------------------

PAGES = Path(__file__).parent / "pages"


_REDDIT = "https://www.reddit.com/r/cscareerquestions/comments/6ez8ag/accidentally_destroyed_production_database_on/"
# the thread as reddit's own page gave it on 2026-11-28 (sites/reddit.py), its first 60 or so comments of 126
_REDDIT_THREAD = Page(url=_REDDIT, via=_REDDIT, kind="api", author="cscareerthrowaway567", date="2017-06-03",
                      sitename="reddit", title="Accidentally destroyed production database on first day of a job, and "
                      "was told to leave, on top of this i was told by the CTO that they need to get legal involved, "
                      "how screwed am i?", text=(PAGES / "forums" / "reddit-6ez8ag.txt").read_text(encoding="utf-8"))


@pytest.mark.parametrize("query, hit_title, passages", [
    # the eval's first search: the titles carry its whole query
    ("accidentally destroyed production database on first day of a job CTO legal",
     "Accidentally destroyed production database on first day of a job, and ...",
     "its passages for the query that found it"),
    # its second: the titles lack "junior developer deleted"
    ("reddit junior developer deleted production database first day CTO told to leave legal involved",
     "Accidentally destroyed production database on first day of a ... - Reddit",
     "its passages for the query that found it, without the words its title carries, those that name more of the "
     "query first"),
])
def test_research_leads_a_long_reddit_thread_with_its_opening_post(monkeypatch, query, hit_title, passages):
    # eval social-reddit-prod-db-first-day: the passages for the query were comments on "CTO" and "legal", and the
    # post's own story stayed out
    page = _read_one(monkeypatch, _REDDIT_THREAD, query, hit_title).pages[0]
    assert page.text.startswith("[at 0] r/cscareerquestions · u/cscareerthrowaway567 · score 29572 · 4157 comments · "
                                "2017-06-03\nAccidentally destroyed production database on first day of a job")
    for story in ("(why they are documented in the dev setup guide i have no idea)", "the backups were not restoring",
                  "i took the laptop i was issued home"):
        assert story in page.text
    # the post comes whole, its last line, then the passages: the top comment first
    assert ("Will do my best to sort through everything.\n\n[at 2608] - u/Do_You_Even_Lyft (28995): The biggest WTF "
            "here is why did a junior dev have full access") in page.text
    assert page.text.count("[at ") >= 5 and page.text.count("[at 0] ") == 1
    assert len(page.text) <= 6000 and page.chars_returned == len(page.text)
    assert page.notes[-1] == ("research: 23675 characters, more than its share of 6000, and no focus given: a thread, "
                              f"so its opening post comes first, then {passages}")


_SO = "https://stackoverflow.com/questions/69692842"
# the question as the stack exchange api gave it on 2026-11-28 (sites/stack_exchange.py), its 20 best answers of 71
_SO_QUESTION = Page(url=_SO, via="https://api.stackexchange.com/2.3/questions/69692842?site=stackoverflow", kind="api",
                    author="a1cd", date="2021-10-23", sitename="stackoverflow",
                    title='Error message "error:0308010C:digital envelope routines::unsupported"',
                    text=(PAGES / "stackexchange" / "question-69692842.txt").read_text(encoding="utf-8"))


def test_research_leads_a_long_stack_exchange_question_with_its_best_answer(monkeypatch):
    # eval dev-so-err-0308010c: the answers that give the fix do not name the error, so the passages for the
    # error string left them out of the share
    page = _read_one(monkeypatch, _SO_QUESTION, "error:0308010C:digital envelope routines::unsupported",
                     'Error message "error:0308010C:digital envelope routines::unsupported"').pages[0]
    first, best, *_ = page.text.split("\n\n[at ")
    assert first.startswith("[at 0] question (score 2573; tags: node.js, reactjs, webpack)\n\nI created the default "
                            "IntelliJ IDEA React project and got this:\n\nError: error:0308010C:digital envelope")
    # the best answer whole, the fix and the workaround, right after the question's first passage
    assert best.startswith("1485] answer (score 3060; accepted)\n\nThe error comes from your dependency relying on")
    for fix in ("This is, really, the only proper solution: update your dependencies",
                '$env:NODE_OPTIONS = "--openssl-legacy-provider"',
                "3 and 4 should no longer be considered serious options in any way."):
        assert fix in best
    # the passages after it repeat no part of the lead
    assert page.text.count("[at 0] ") == 1 and page.text.count("[at 1485] ") == 1
    assert len(page.text) <= 6000 and page.notes[-1] == (
        "research: 12325 characters, more than its share of 6000, and no focus given: a q&a page, so its question's "
        "first passage and its best-scored answer come first, then its passages for the query that found it")


def test_research_leaves_the_comments_a_hacker_news_query_finds_behind_its_story(monkeypatch):
    # eval social-hn-dropbox-curlftpfs: the story is two lines, and the comments its query found stay in
    url = "https://news.ycombinator.com/item?id=8863"
    thread = Page(url=url, via="https://hn.algolia.com/api/v1/items/8863", kind="api", author="dhouston",
                  date="2007-04-04", sitename="hacker news", title="My YC app: Dropbox - Throw away your USB drive",
                  text=(PAGES / "hackernews" / "item-8863.txt").read_text(encoding="utf-8"))
    title = "My YC app: Dropbox - Throw away your USB drive"
    page = _read_one(monkeypatch, thread, title, title).pages[0]
    assert page.text.startswith(f"[at 0] {title}\n104 points · by dhouston · 2007-04-04 · "
                                "http://www.getdropbox.com/u/2/screencast.html\n\n[at 1617] - zach (2007-04-04): ")
    assert "mounting it locally with curlftpfs" in page.text and "it'll be a freemium model" in page.text
    assert len(page.text) <= 6000


def test_research_leads_a_long_github_issue_with_its_opening_post(monkeypatch):
    # eval dev-steam-rm-rf-issue: the issue's own report came as four passages between the comments' ones
    issue = {"title": "Pump hums at night", "number": 7, "state": "open", "user": {"login": "alice"},
             "created_at": "2025-04-01T06:00:00Z", "comments": 16,
             "body": "The filter clogs after two weeks.\n\n" + "It started in May, " * 20}
    comments = [{"user": {"login": f"user{i}"}, "created_at": "2025-04-02T06:00:00Z",
                 "body": f"Reply {i}: the pump hums here too at night, oil the bearing. " + "Same. " * 60}
                for i in range(16)]
    url = "https://github.com/example/pumps/issues/7"
    thread = Page(url=url, via="https://api.github.com/repos/example/pumps/issues/7", kind="api", author="alice",
                  date="2025-04-01", sitename="github", title="Pump hums at night · example/pumps#7",
                  text=codehosts.github_issue_text(issue, comments))
    page = _read_one(monkeypatch, thread, "pump hums at night bearing", "Pump hums at night").pages[0]
    assert page.text.startswith("[at 0] Pump hums at night (issue #7)\nopen · by @alice · 2025-04-01 · 16 comments\n\n"
                                "The filter clogs after two weeks.\n\nIt started in May, ")
    assert "oil the bearing" in page.text and len(page.text) <= 6000
    assert page.notes[-1].endswith("a thread, so its opening post comes first, then its passages for the query that "
                                   "found it, without the words its title carries, those that name more of the query "
                                   "first")


def _xenforo(posts, first=1):
    """a xenforo thread page of `posts` (author, text), numbered from `first`,
    in the markup forums.py reads (tests/pages/forums/xenforo.html)."""
    articles = "".join(
        f'<article class="message message--post" data-author="{author}" data-content="post-{first + i}">'
        f'<header class="message-attribution"><ul class="message-attribution-main"><li><time class="u-dt" '
        f'datetime="2025-04-0{1 + i % 9}T06:00:00-0500"></time></li></ul><ul class="message-attribution-opposite">'
        f'<li><a href="/p">#{first + i}</a></li></ul></header><div class="message-content"><article '
        f'class="message-body"><div class="bbWrapper">{text}</div></article></div></article>'
        for i, (author, text) in enumerate(posts))
    return (f'<html id="XF" data-template="thread_view"><head><title>Pump hums at night | Example Forum</title>'
            f'</head><body>{articles}</body></html>')


# a forum thread whose opening post (two passages) never names the bearing that every reply names
_PUMP_POST = ["The filter clogs after two weeks and the pump hums at night.", "It started in May, " * 20,
              "The manual says nothing about it. " * 12]
_PUMP_REPLIES = [(f"user{i}", f"Reply {i}: the pump hums here too; it was the bearing, oil the bearing. "
                  + "Same. " * 60) for i in range(16)]


@pytest.mark.parametrize("first, led", [(1, True), (21, False)])
def test_research_leads_a_forum_threads_first_page_with_its_opening_post(monkeypatch, first, led):
    url = "https://forum.example.com/threads/pump-hums.1/"
    read = forums.thread(_xenforo([("alice", "<br>".join(_PUMP_POST)), *_PUMP_REPLIES], first), url)
    assert read is not None
    text, meta, _ = read
    thread = Page(url=url, kind="thread", text=text, **meta)
    # "bearing" is all the titles lack: by its passages alone the replies came, without the post
    page = _read_one(monkeypatch, thread, "pump hums at night bearing", "Pump hums at night").pages[0]
    opening = "\n".join([f"#{first} · alice · 2025-04-01", *(line.strip() for line in _PUMP_POST)])
    # a later page's first post is no opening post: that page is read as before
    assert page.text.startswith(f"[at 0] {opening}\n\n[at ") is led
    assert page.notes[-1].endswith("a thread, so its opening post comes first, then its passages for the query that "
                                   "found it, without the words its title carries, those that name more of the query "
                                   "first") is led
    assert "it was the bearing" in page.text and len(page.text) <= 6000


def _hn_thread(story, comments):
    """an ask hn page of `story` (its paragraphs) and `comments`, as
    sites/hn.hn_text writes it."""
    item = {"title": "Ask HN: pump hums at night", "points": 5, "author": "alice", "created_at": "2020-01-01",
            "text": "<p>".join(story),
            "children": [{"author": f"user{i}", "created_at": "2020-01-02", "text": text, "children": []}
                         for i, text in enumerate(comments)]}
    return Page(url="https://news.ycombinator.com/item?id=1", via="https://hn.algolia.com/api/v1/items/1", kind="api",
                title=item["title"], author="alice", date="2020-01-01", sitename="hacker news",
                text=hn.hn_text(item)[0])


def test_research_cuts_a_long_opening_post_at_a_passage_boundary(monkeypatch):
    # ten paragraphs of 444 characters on lines of their own, 4510 characters with the title's lines (61): the
    # first passage holds those and paragraph 01 (506), each later one a paragraph (445 with its line end), and
    # the sixth ends at 2731, the last within half the share of 6000
    story = [f"paragraph {i:02d} " + "the pump hums at night, " * 18 for i in range(1, 11)]
    comments = ["the pump hums at night here too " * 10] * 6
    page = _read_one(monkeypatch, _hn_thread(story, comments), "pump hums at night",
                     "Ask HN: pump hums at night").pages[0]
    lead, *passages = page.text.split("\n\n[at ")
    assert lead.startswith("[at 0] Ask HN: pump hums at night\n5 points · by alice · 2020-01-01\n\nparagraph 01 ")
    assert lead.endswith(story[5].strip()) and "paragraph 07" not in lead
    # the rest of the post is no part of the lead: it can come as passages, from where the lead ends
    assert passages and all(int(p.split("]", 1)[0]) >= 2731 for p in passages)
    assert len(page.text) <= 6000 and page.notes[-1].endswith(
        "a thread, so its opening post (its first 2731 of 4510 characters) comes first, then its passages for the "
        "query that found it")


def _qa_page(question, *answers):
    """a stack exchange question of `question` and `answers` ((score, text),
    best first) in the layout sites/stack_exchange.py writes."""
    parts = ["question (score 5; tags: pumps)", question]
    for score, text in answers:
        parts += [f"answer (score {score})", text]
    return Page(url="https://superuser.com/questions/1/pump-hums", kind="api", title="Pump hums at night",
                sitename="superuser", text="\n\n".join(parts))


@pytest.mark.parametrize("answers, second, what", [
    # a second answer longer than the 229 characters the cut leaves: left to the passages
    ([(7, "Replace the pump. " * 60)], "", "best-scored answer (its first 2709 of 5400 characters)"),
    # one of 37 with its header and separator fits them whole, a third of 1098 does not
    ([(7, "Replace the pump."), (3, "Or oil it. " * 98)], "\n\n[at 5462] answer (score 7)\n\nReplace the pump.",
     "2 best-scored answers (the first one's first 2709 of 5400 characters)"),
])
def test_research_cuts_the_best_answer_alone_to_fit_the_lead(monkeypatch, answers, second, what):
    # the question is one passage of 62 characters with its header; the best answer, 5400 with its own, is
    # passages of a step each (538 with its line end, the first 557 with the header): the fifth ends 2709 into
    # it, the last within the 2938 that half the share of 6000 leaves past the question
    question = "My pump hums at night. Why?"
    best = "\n".join(f"step {i:02d}: " + "check the pump bearing, " * 22 for i in range(1, 11))
    page = _read_one(monkeypatch, _qa_page(question, (40, best), *answers), "pump hums at night",
                     "Pump hums at night").pages[0]
    lead = page.text.split("\n\n[at 2771] ")[0]
    assert lead.startswith("[at 0] question (score 5; tags: pumps)\n\nMy pump hums at night. Why?\n\nanswer (score 40)")
    # the best answer to its last step that fits, whole answers after it while they fit
    assert "step 05" in lead and "step 06" not in lead and lead.endswith(f"{best.splitlines()[4].strip()}{second}")
    assert page.notes[-1].endswith(f"a q&a page, so its question's first passage and its {what} come first, then its "
                                   "passages for the query that found it")


def test_research_leads_with_every_best_answer_that_fits_whole(monkeypatch):
    # a long question: its first passage, then the answers past it
    question = "\n".join(f"line {i:02d} of the question: the pump hums at night" + " and more" * 50 for i in range(9))
    answers = [(9, "Oil the pump bearing, the hum at night is gone."), (4, "Mine hummed until I oiled it too."),
               (2, "A pump hums at night when " + "its bearing is dry, " * 150)]
    page = _read_one(monkeypatch, _qa_page(question, *answers), "pump hums at night", "Pump hums at night").pages[0]
    opening, best, *rest = page.text.split("\n\n[at ")
    assert opening == f"[at 0] question (score 5; tags: pumps)\n\n{question.splitlines()[0]}"
    assert best.endswith("answer (score 9)\n\nOil the pump bearing, the hum at night is gone.\n\n"
                         "answer (score 4)\n\nMine hummed until I oiled it too.")
    assert "answer (score 2)" not in best and rest
    assert page.notes[-1].endswith("a q&a page, so its question's first passage and its 2 best-scored answers come "
                                   "first, then its passages for the query that found it")


@pytest.mark.parametrize("url, kind, text", [
    # the line reddit's and hacker news's readers write, on a page of another site
    ("https://blog.example/post", "article", "My post on the pump.\n\ncomments:\n- alice: the pump hums at night"),
    # a reddit page whose post has no comments: the post is the page
    (_REDDIT, "api", "r/pumps · u/alice · score 3 · 0 comments · 2025-04-01\nPump hums at night\nIt does.\n\n"
                     "no comments on the page"),
])
def test_research_leads_no_page_that_is_no_thread_with_replies(monkeypatch, url, kind, text):
    filler = "\n".join("the pump hums at night, and then " * 20 for _ in range(15))
    page = _read_one(monkeypatch, Page(url=url, kind=kind, title="Pump hums at night", text=f"{text}\n{filler}"),
                     "pump hums at night", "Pump hums at night").pages[0]
    assert page.notes[-1].endswith("its title carries the query that found it: its opening passage, then its passages "
                                   "for the query")


def test_research_leads_no_thread_whose_share_leaves_too_little_room_past_its_post(monkeypatch):
    # fetch sends 200 characters at least: past a post of 195 they overran a share of 400
    thread = _hn_thread(["the pump hums at night " * 6], ["the pump hums at night here too " * 10] * 6)
    page = _read_one(monkeypatch, thread, "pump hums at night", "Ask HN: pump hums at night", max_chars=400).pages[0]
    assert len(page.text) <= 400 and not page.notes[-1].endswith("then its passages for the query that found it")


# -- page sizes --------------------------------------------------------------------------

def test_research_leaves_an_onion_page_alone(monkeypatch):
    async def fetch(*a, **kw):
        raise AssertionError("an onion page was read again")

    monkeypatch.setattr(fetch_mod, "fetch", fetch)
    onion = "http://" + "a" * 56 + ".onion/page"
    req = FetchRequest(url=onion, max_chars=6000)
    page = FetchReply(url=onion, text="first slice", chars_total=90000, offset=0, chars_returned=11, truncated=True)
    assert asyncio.run(research_mod._refocused(None, req, page, "q", "")) is page
    assert asyncio.run(research_mod._sized(None, req, page, 1500)) == (req, page)


def test_research_gives_a_dense_script_page_the_same_token_share(monkeypatch):
    asked = []

    async def fetch(rt, url, lang=None, max_chars=None, offset=0, raw=False, focus=None, **kw):
        asked.append(max_chars)
        return FetchReply(url=url, text="中" * max_chars, chars_total=20000, offset=0, chars_returned=max_chars,
                          truncated=True)

    monkeypatch.setattr(fetch_mod, "fetch", fetch)
    req = FetchRequest(url="https://e.cn/a", max_chars=6000)
    page = FetchReply(url=req.url, text="中" * 6000, chars_total=20000, offset=0, chars_returned=6000, truncated=True)
    # 1500 tokens: the share of a page among 13 or more, as 6000 english characters cost
    sized, again = asyncio.run(research_mod._sized(None, req, page, 1500))
    assert asked == [sized.max_chars] and 200 <= sized.max_chars < 3000 and len(again.text) == sized.max_chars
    english = page.model_copy(update={"text": "word " * 1200})
    assert asyncio.run(research_mod._sized(None, req, english, 1500)) == (req, english)


# a chinese page of 3,999 characters (3,775 tokens) in 100 lines
_TEARDOWN = "\n".join(f"第{i:02d}段：耳机拆解，主控芯片与电池型号，充电盒与天线结构的说明文字，逐项记录在" for i in range(100))


@pytest.mark.parametrize("read, whole", [(4, True), (13, False)])
def test_research_gives_a_short_dense_script_page_whole_among_few_pages(monkeypatch, read, whole):
    # evals obscure-redmi-buds4pro-teardown and obscure-clien-r-engine-washer:
    # in the tokens of 6000 english characters a teardown of 5,936 and a post
    # of 4,846 characters came as 1,880 and 1,995, past the facts asked for.
    # among 4 pages each may cost 4,875 tokens, among 13 the 1,500 of before
    urls = [f"https://site{i}.example/p" for i in range(read)]
    pages = {u: "an english page of a few words" for u in urls} | {urls[0]: _TEARDOWN}
    reply = _site_pages(monkeypatch, pages, [urls], [Query(query="耳机拆解")], read=read)
    text = reply.pages[0].text
    # cut, it comes as its passages for the query (_refocused)
    assert (text == _TEARDOWN) is whole and (whole or len(text) <= 1600)
    assert [p.text for p in reply.pages[1:]] == ["an english page of a few words"] * (read - 1)


class _Clock:
    """time.monotonic for research, moved on by hand."""

    def __init__(self):
        self.now = 1000.0

    def monotonic(self):
        return self.now


# -- research keeps FETCH_MANY_DEADLINE_S as a whole -------------------------------------

def _hits(n):
    return [Hit(title=f"t{i}", url=f"https://s{i}.example.com/p") for i in range(n)]


def test_research_reads_in_what_the_searches_left_and_skips_second_reads(monkeypatch):
    clock, seen = _Clock(), {}
    monkeypatch.setattr(research_mod, "time", clock)

    async def searches(rt, queries, concurrency=3, deadline=None):
        seen["search deadline"] = deadline
        clock.now += 150
        return [SearchReply(query="q", lang="en", region="", engines=[], summary="", results=_hits(2))]

    async def pages(rt, requests, replace=None):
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
    reply = run(research_mod.research(rt, [Query(query="q")], read=2))
    # searches: 2 x SEARCH_ENGINE_DEADLINE_S, within 240 - READ_MIN_S; reads: 240 - 150, less the 30 s
    # (REFOCUS_WAIT_S) the second reads keep: the reads that took it all left nothing for them
    assert seen == {"search deadline": 120, "read deadline": 60}
    assert [p.notes[-1] for p in reply.pages] == [
        "research: no time was left of FETCH_MANY_DEADLINE_S for its passages for the query; this is its first slice"] * 2


def test_research_names_what_lowered_its_reads_limits(monkeypatch):
    # a read research gave 40 s timed out "within 40s (FETCH_DEADLINE_S)"
    # while FETCH_DEADLINE_S was 120 (2026-11-28): fetch names the why instead
    clock, seen = _Clock(), []
    monkeypatch.setattr(research_mod, "time", clock)

    async def searches(rt, queries, concurrency=3, deadline=None):
        clock.now += 150
        return [SearchReply(query="q", lang="en", region="", engines=[], summary="", results=_hits(1))]

    async def pages(rt, requests, replace=None):
        seen.append((rt.config.FETCH_MANY_DEADLINE_S, rt.config.FETCH_DEADLINE_S, rt.config.limited_by))
        return [FetchReply(url=r.url, text="a page", chars_total=6, chars_returned=6) for r in requests]

    monkeypatch.setattr(search, "search_many", searches)
    monkeypatch.setattr(fetch_mod, "fetch_many", pages)
    rt = SimpleNamespace(config=config(FETCH_MANY_DEADLINE_S=240, FETCH_DEADLINE_S=120, SEARCH_ENGINE_DEADLINE_S=60))
    run(research_mod.research(rt, [Query(query="q")], read=1))
    # 240 - 150, less the 30 s the second reads keep: 60 s for the reads, 45 s of them a page (PAGE_READ_S)
    why = "what was left of research's FETCH_MANY_DEADLINE_S"
    assert seen == [(60, 45, {"FETCH_MANY_DEADLINE_S": why, "FETCH_DEADLINE_S": "research.PAGE_READ_S, a page's share"})]
    # with less than a page's share left, both limits are what is left
    seen.clear()
    clock.now = 0.0

    async def slower(rt, queries, concurrency=3, deadline=None):
        clock.now += 190
        return [SearchReply(query="q", lang="en", region="", engines=[], summary="", results=_hits(1))]

    monkeypatch.setattr(search, "search_many", slower)
    run(research_mod.research(rt, [Query(query="q")], read=1))
    assert seen == [(20, 20, {"FETCH_MANY_DEADLINE_S": why, "FETCH_DEADLINE_S": why})]


def test_research_gives_its_searches_a_share_of_a_short_call(monkeypatch):
    # FETCH_MANY_DEADLINE_S at 70 s left the searches 10 s (70 less READ_MIN_S) and most queries came back
    # "not started"; the second reads kept 30 s of a 105 s call, the first reads 28 s of it (log, 2026-11-30)
    clock, asked, seen = _Clock(), [], []
    monkeypatch.setattr(research_mod, "time", clock)

    async def searches(rt, queries, concurrency=3, deadline=None):
        asked.append(deadline)
        clock.now += deadline
        return [SearchReply(query="q", lang="en", region="", engines=[], summary="", results=_hits(1))]

    async def pages(rt, requests, replace=None):
        seen.append(rt.config.FETCH_MANY_DEADLINE_S)
        return [FetchReply(url=r.url, text="a page", chars_total=6, chars_returned=6) for r in requests]

    monkeypatch.setattr(search, "search_many", searches)
    monkeypatch.setattr(fetch_mod, "fetch_many", pages)
    rt = SimpleNamespace(config=config(FETCH_MANY_DEADLINE_S=70, SEARCH_ENGINE_DEADLINE_S=60))
    run(research_mod.research(rt, [Query(query="q")], read=1))
    assert asked == [28]
    rt = SimpleNamespace(config=config(FETCH_MANY_DEADLINE_S=105, SEARCH_ENGINE_DEADLINE_S=60))
    clock.now = 0.0
    run(research_mod.research(rt, [Query(query="q")], read=1))
    # 105 less the searches' 45 s, less 15.75 s (SECOND_READ_SHARE) for the second reads
    assert asked[1] == 45 and seen[1] == 44.25


def test_research_counts_the_skipped_entries_it_does_not_list(monkeypatch):
    async def searches(rt, queries, concurrency=3, deadline=None):
        return [SearchReply(query="q", lang="en", region="", engines=[], summary="", results=_hits(45))]

    async def pages(rt, requests, replace=None):
        return [FetchReply(url=r.url, text="t", chars_total=1, chars_returned=1) for r in requests]

    monkeypatch.setattr(search, "search_many", searches)
    monkeypatch.setattr(fetch_mod, "fetch_many", pages)
    reply = run(research_mod.research(SimpleNamespace(config=config()), [Query(query="q")], read=1))
    assert len(reply.skipped) == 41
    assert reply.skipped[39] == "https://s40.example.com/p: past read=1"
    assert reply.skipped[40] == "... and 4 more"


def test_search_without_reads_lists_its_hits_and_skips_nothing(monkeypatch):
    # read=0 listed every hit again as skipped and cut its snippets to 280 characters
    async def searches(rt, queries, concurrency=3, deadline=None):
        hits = _hits(3)
        hits[0].snippet = "s" * 400
        return [SearchReply(query="q", lang="en", region="", engines=[], summary="", results=hits)]

    monkeypatch.setattr(search, "search_many", searches)
    reply = run(research_mod.research(SimpleNamespace(config=config()), [Query(query="q")], read=0))
    assert (reply.skipped, reply.pages) == ([], [])
    assert reply.summary == "1 searches, 3 results; none read (read=0)"
    assert len(reply.searches[0].results[0].snippet) == 400


# -- pages that could not be read --------------------------------------------------------

def _source(asked, failed, slow=()):
    """a page source for _read_from that records the urls `asked` for, in
    order: those in `failed` ({url: the Page's fields}) fail, those in
    `slow` come 0.1 s later, the others are a short page."""
    async def source(url):
        asked.append(url)
        if url in slow:
            await asyncio.sleep(0.1)
        return Page(url=url, **failed[url]) if url in failed else Page(url=url, title=url, text="the guideline's numbers")

    return source


def test_research_reads_a_pages_replacement_as_soon_as_it_fails(monkeypatch):
    # eval run 2026-11-28: a 412 and a 204 failed within a second while one
    # page's rescues ran 77 s, and their replacements waited for it
    events = []

    async def source(url):
        events.append(f"start {url}")
        await asyncio.sleep(0.3 if "slow" in url else 0)
        events.append(f"end {url}")
        return Page(url=url, status=404, error="http 404") if "gone" in url else Page(url=url, text=f"text of {url}")

    hits = [["https://slow.example/a", "https://gone.example/b", "https://next.example/c"]]
    reply = _read_from(monkeypatch, hits, source, read=2)
    assert events.index("end https://next.example/c") < events.index("end https://slow.example/a")
    assert [(p.url, p.error, p.text) for p in reply.pages] == [
        ("https://slow.example/a", "", "text of https://slow.example/a"), ("https://gone.example/b", "http 404", ""),
        ("https://next.example/c", "", "text of https://next.example/c")]
    assert reply.skipped == [
        "https://gone.example/b: could not be read (see its page), replaced by the next result: https://next.example/c"]
    assert reply.summary == ("1 searches, 3 results; read 2 of 3 pages; 1 could not be read (see each page's error "
                             "and tried), 1 of them replaced by the next results (see skipped)")


def test_research_reads_the_next_result_in_place_of_a_page_that_could_not_be_read(monkeypatch):
    # eval science-zh-diabetes-prevalence-guideline: four walls were read
    # while the guideline's pdf sat in skipped as past read=4
    asked, given, real = [], [], fetch_mod.fetch_many

    async def fetch_many(rt, requests, replace=None, **kwargs):
        def recorded(r, page):
            again = replace(r, page)
            if again:
                given.append((r.url, again.url, again.max_chars))
            return again

        return await real(rt, requests, replace=recorded, **kwargs)

    monkeypatch.setattr(fetch_mod, "fetch_many", fetch_many)
    # no wall: a site that walled a page gives no result in its place (the test after this one). c.example
    # fails after a.example, so each takes the next result in turn
    reset = {"error": "network error: the connection was reset", "tried": ["jina reader: http 405"]}
    hits = [["https://a.example/1", "https://a.example/2", "https://b.example/1"],
            ["https://c.example/1", "https://a.example/3", "https://d.example/1"]]
    reply = _read_from(monkeypatch, hits, _source(asked, {"https://a.example/1": reset, "https://c.example/1": reset},
                                                  slow={"https://c.example/1"}),
                       [Query(query="a"), Query(query="b")], read=2)
    # the next results in pick's order, per_site counted on: a.example/3 would be the third from a.example
    assert given == [("https://a.example/1", "https://a.example/2", 6000),
                     ("https://c.example/1", "https://b.example/1", 6000)]
    assert asked == ["https://a.example/1", "https://c.example/1", "https://a.example/2", "https://b.example/1"]
    assert [(p.url, p.error, p.tried) for p in reply.pages] == [
        ("https://a.example/1", "network error: the connection was reset", ["jina reader: http 405"]),
        ("https://c.example/1", "network error: the connection was reset", ["jina reader: http 405"]),
        ("https://a.example/2", "", []), ("https://b.example/1", "", [])]
    assert reply.skipped == [
        "https://a.example/1: could not be read (see its page), replaced by the next result: https://a.example/2",
        "https://c.example/1: could not be read (see its page), replaced by the next result: https://b.example/1",
        "https://a.example/3: past read=2", "https://d.example/1: past read=2"]
    assert [[h.snippet for h in s.results] for s in reply.searches] == [["[read, see pages]"] * 3,
                                                                        ["[read, see pages]", "", ""]]
    assert reply.summary == ("2 searches, 6 results; read 2 of 4 pages; 2 could not be read (see each page's error "
                             "and tried), 2 of them replaced by the next results (see skipped); 2 results not read "
                             "(see skipped)")


def test_research_passes_over_the_next_results_of_a_site_that_walled_a_page(monkeypatch):
    # a site that walls one page walls the next (dxy.cn/53111673 after dxy's
    # captcha): a read in its place there is wasted
    asked = []
    failed = {"https://a.example/1": {"error": "blocked: the page is a bot wall ('captcha'), not the content"},
              "https://c.example/1": {"status": 404, "error": "http 404"}}
    hits = [["https://a.example/1", "https://a.example/2", "https://b.example/1"],
            ["https://c.example/1", "https://a.example/3", "https://d.example/1"]]
    reply = _read_from(monkeypatch, hits, _source(asked, failed, slow={"https://c.example/1"}), read=2)
    # a.example/2 came next, from the site that walled a.example/1; c.example's 404 is no wall
    assert asked == ["https://a.example/1", "https://c.example/1", "https://b.example/1", "https://d.example/1"]
    assert reply.skipped == [
        "https://a.example/1: could not be read (see its page), replaced by the next result: https://b.example/1",
        "https://c.example/1: could not be read (see its page), replaced by the next result: https://d.example/1",
        "https://a.example/2: past read=2; not read in place of a page that could not be read: a.example walled "
        "https://a.example/1 off (see its page)",
        "https://a.example/3: past read=2"]


def test_research_counts_a_wall_under_the_site_its_link_led_to_and_a_doi_links_registrant(monkeypatch):
    # doi.org/10.1200/... walled as dailynews.ascopubs.org, and the next doi.org link, of another registrant, led
    # to scienceopen.com (2026-11-28); a link of the same registrant leads to the same publisher
    asked = []
    walled = {"via": "https://journal.walled.example/doi/10.1200/a", "status": 403, "error": "http 403 (just a moment)"}
    hits = [["https://doi.org/10.1200/a", "https://www.walled.example/c", "https://doi.org/10.1200/b",
             "https://doi.org/10.5555/d"]]
    reply = _read_from(monkeypatch, hits, _source(asked, {"https://doi.org/10.1200/a": walled}), read=1)
    assert asked == ["https://doi.org/10.1200/a", "https://doi.org/10.5555/d"]
    assert reply.skipped == [
        "https://doi.org/10.1200/a: could not be read (see its page), replaced by the next result: "
        "https://doi.org/10.5555/d",
        "https://www.walled.example/c: past read=1; not read in place of a page that could not be read: walled.example "
        "walled https://doi.org/10.1200/a off (see its page)",
        "https://doi.org/10.1200/b: past read=1; not read in place of a page that could not be read: doi.org/10.1200 "
        "walled https://doi.org/10.1200/a off (see its page)"]


def test_research_puts_each_page_read_in_place_of_another_with_its_own_request(monkeypatch):
    # gone1's spare waits for slow.example, still being read, and gone2's starts first: in the order the reads
    # started, the pages read in place of others had to be paired with their requests by address (2026-11-28)
    asked, delays = [], {"https://slow.example/a": 0.3, "https://gone2.example/2": 0.05}

    async def source(url):
        asked.append(url)
        await asyncio.sleep(delays.get(url, 0))
        return Page(url=url, status=404, error="http 404") if "gone" in url else Page(url=url, text=f"text of {url}")

    hits = [["https://slow.example/a", "https://gone1.example/1", "https://gone2.example/2", "https://slow.example/b",
             "https://next.example/c"]]
    reply = _read_from(monkeypatch, hits, source, read=3)
    assert asked == ["https://slow.example/a", "https://gone1.example/1", "https://gone2.example/2",
                     "https://next.example/c", "https://slow.example/b"]
    assert [(p.url, p.text) for p in reply.pages[3:]] == [("https://slow.example/b", "text of https://slow.example/b"),
                                                          ("https://next.example/c", "text of https://next.example/c")]
    assert reply.skipped == [
        "https://gone1.example/1: could not be read (see its page), replaced by the next result: https://slow.example/b",
        "https://gone2.example/2: could not be read (see its page), replaced by the next result: https://next.example/c"]


_ARTICLE = "https://journal.example/article/120954-a-cost-study"


@pytest.mark.parametrize("read_as, why", [
    # both doi links lead to the article's page
    (lambda url: Page(url=url, via=_ARTICLE, title="A cost study", text=f"the article, read through {url}"),
     f"both led to {_ARTICLE}"),
    # each read through the reader under its own address, the same text (a few words of it are a template's)
    (lambda url: Page(url=url, via=f"https://r.jina.ai/{url}", text="The cost of care, by region. " * 20),
     "the same text"),
], ids=["address", "text"])
def test_research_reads_a_page_two_of_its_results_lead_to_once(monkeypatch, read_as, why):
    # 10.36469/001c.120954 and 10.36469/jheor.2024.120954 led to one jheor.org page of 28,730 characters, and a
    # research call read both (2026-11-28)
    asked = []

    async def source(url):
        asked.append(url)
        return read_as(url) if url.startswith("https://doi.org/") else Page(url=url, text=f"text of {url}")

    first, second = "https://doi.org/10.36469/001c.120954", "https://doi.org/10.36469/jheor.2024.120954"
    reply = _read_from(monkeypatch, [[first, second, "https://other.example/a", "https://next.example/b"]], source,
                       read=3)
    # the page of the second doi link gives its place to the next result
    assert sorted(asked) == [first, second, "https://next.example/b", "https://other.example/a"]
    assert [p.url for p in reply.pages] == [first, "https://other.example/a", "https://next.example/b"]
    assert reply.skipped == [f"{second}: the same page as {first} ({why}), read once, replaced by the next result: "
                             f"https://next.example/b"]
    assert reply.summary == ("1 searches, 4 results; read 3 of 3 pages; 1 left out as the same page as another, 1 of "
                             "them replaced by the next results (see skipped)")
    # its hit keeps its snippet: its page is the other's
    assert [h.snippet for h in reply.searches[0].results] == ["[read, see pages]", "", "[read, see pages]",
                                                              "[read, see pages]"]


def test_research_reads_one_api_answer_once_and_two_answers_of_one_api_address_both(monkeypatch):
    # eval dev-so-err-0308010c: a stack exchange question under its address with and without its title's words,
    # both read through api.stackexchange.com/2.3/questions/69692842 (hosts of this test's own, as search may
    # count such addresses as one); youtube's player api reads every video at one address, each its own answer
    question = "https://api.qa.example/2.3/questions/42?site=qa"
    player = "https://www.youtube.com/youtubei/v1/player (android client)"

    async def source(url):
        if "qa.example" in url:
            return Page(url=url, via=question, kind="api", text="question (score 900): error:0308010C")
        return Page(url=url, via=player, kind="api", text=f"the transcript of {url}")

    asked = ["https://qa.example/questions/42", "https://qa.example/questions/42/error-message-digital-envelope-routines"]
    videos = ["https://www.youtube.com/watch?v=aaaaaaaaaaa", "https://www.youtube.com/watch?v=bbbbbbbbbbb"]
    reply = _read_from(monkeypatch, [asked, videos], source, read=4)
    assert sorted(p.url for p in reply.pages) == [asked[0], *videos]
    assert reply.skipped == [f"{asked[1]}: the same page as {asked[0]} (both read from {question}), read once"]


def test_research_leaves_out_a_page_past_per_site_that_is_one_read_already(monkeypatch):
    # a search limited to sites reads on past per_site: a page there that another read led to is no new page
    async def source(url):
        if url in ("https://docs.example/a", "https://docs.example/c"):
            return Page(url=url, via="https://docs.example/manual", text=f"the manual, read through {url}")
        return Page(url=url, text="short")

    hits = [["https://docs.example/a", "https://docs.example/b", "https://docs.example/c", "https://docs.example/d"]]
    reply = _read_from(monkeypatch, hits, source, [Query(query="tool retries", sites=["docs.example"])], read=2)
    assert [p.url for p in reply.pages] == ["https://docs.example/a", "https://docs.example/b",
                                            "https://docs.example/d"]
    assert reply.skipped == ["https://docs.example/c: the same page as https://docs.example/a (both led to "
                             "https://docs.example/manual), read once"]
    assert reply.summary == ("1 searches, 4 results; read 3 of 3 pages, 1 of them read as more of the searches limited "
                             "to sites (see their notes); 1 left out as the same page as another (see skipped)")


@pytest.mark.parametrize("read_s, args, deadline, read_urls, skipped, notes", [
    # the first read keeps 30 s (REFOCUS_WAIT_S) for the second reads: 240 - 150 - 30. a page that failed 40 s
    # into it left 50 s: 30 kept, 20 (REPLACE_MIN_S) for the read in its place
    (40, {}, 60, ["https://s0.example.com/p", "https://s1.example.com/p"],
     ["https://s0.example.com/p: could not be read (see its page), replaced by the next result: "
      "https://s1.example.com/p"], []),
    (41, {}, 60, ["https://s0.example.com/p"], ["https://s1.example.com/p: past read=1"],
     ["research: too little was left of FETCH_MANY_DEADLINE_S to read the next result in its place: "
      "https://s1.example.com/p"]),
    # a focus and a max_chars both given: no second read can follow, so the reads keep nothing back and
    # the 45 s left are the replacement's
    (45, {"focus": "q", "max_chars": 3000}, 90, ["https://s0.example.com/p", "https://s1.example.com/p"],
     ["https://s0.example.com/p: could not be read (see its page), replaced by the next result: "
      "https://s1.example.com/p"], []),
])
def test_research_reads_in_place_of_a_failed_page_only_with_time_left(monkeypatch, read_s, args, deadline,
                                                                      read_urls, skipped, notes):
    clock, seen = _Clock(), []
    monkeypatch.setattr(research_mod, "time", clock)

    async def searches(rt, queries, concurrency=3, deadline=None):
        clock.now += 150
        return [SearchReply(query="q", lang="en", region="", engines=[], summary="", results=_hits(2))]

    async def source(rt, url, lang, raw, route, rescue, fresh):
        seen.append(rt.config.FETCH_MANY_DEADLINE_S)
        clock.now += read_s
        return Page(url=url, error="network error: the connection was reset"), False

    monkeypatch.setattr(search, "search_many", searches)
    monkeypatch.setattr(fetch_mod, "_page", source)
    rt = SimpleNamespace(config=config(FETCH_MANY_DEADLINE_S=240, SEARCH_ENGINE_DEADLINE_S=60))
    reply = run(research_mod.research(rt, [Query(query="q")], read=1, **args))
    # one read in its place at most, within the first read's deadline: the page read instead failed too, and
    # stays so
    assert seen == [deadline] * len(read_urls) and [p.url for p in reply.pages] == read_urls
    assert reply.pages[0].error == "network error: the connection was reset" and reply.pages[0].notes == notes
    assert reply.skipped == skipped




def test_research_widens_a_thin_search_with_the_deep_set(monkeypatch):
    # a thin answer cost the model a second call to widen it itself (2026-12-01)
    asked = []

    async def searches(rt, queries, concurrency=8, deadline=None):
        return [SearchReply(query=q.query, lang="fi", region="", engines=[], summary="1 results",
                            results=[Hit(title="a", url="https://a.org/1")] if q.query == "thin" else
                            [Hit(title=f"h{n}", url=f"https://h.org/{n}") for n in range(5)])
                for q in queries]

    async def one(rt, query, lang=None, region=None, engines_arg=None, *args, **kwargs):
        asked.append((query, engines_arg, region))
        return SearchReply(query=query, lang="fi", region="", engines=[], summary="2 results",
                           results=[Hit(title="a", url="https://a.org/1"), Hit(title="c", url="https://c.org/3")])

    monkeypatch.setattr(search, "search_many", searches)
    monkeypatch.setattr(search, "search", one)
    async def pages(rt, requests, replace=None):
        return [FetchReply(url=r.url, text="page", chars_total=4, chars_returned=4) for r in requests]

    monkeypatch.setattr(fetch_mod, "fetch_many", pages)
    rt = SimpleNamespace(config=config())
    # angles run only for a search that reads
    r = run(research_mod.research(rt, [Query(query="thin", region="all"), Query(query="full"),
                                      Query(query="named", engines=["code"])],
                                  read=1))
    # only the thin search of the default engines is widened, by what the deep set adds; finnish has no angle
    # words, so the deep set is its only angle
    assert asked == [("thin", ["deep"], "all")]
    assert [h.url for h in r.searches[0].results] == ["https://a.org/1", "https://c.org/3"]
    assert r.searches[0].summary.endswith(
        "angles: 'thin' (the deep set, as 1 results were few): 2 results; 1 of the 2 results came from them "
        "(reciprocal rank fusion); 0 of the 2 are discussions")
    assert len(r.searches[1].results) == 5 and "angles" not in r.searches[1].summary + r.searches[2].summary


@pytest.mark.parametrize("answered", [False, True, "off-site"])
def test_research_widened_by_deep_keeps_its_retry_until_a_deep_engine_answered(monkeypatch, answered):
    # a deep angle whose every engine failed dropped the deep retry, the one lead past the saved pages (review
    # 2026-12-17)
    root = "https://docs.example.org/"

    class Saved:
        def __init__(self):
            self.sources = {root: ("pages", "en", ["sample"])}

        async def pages(self, words, roots, limit, filetype=""):
            return [Hit(title="saved", url=root + "a", engines=["local"])], EngineStatus(engine="local", ok=True,
                                                                                          count=1)

    async def provider(rt, name, *args):
        if name == "brave" and answered == "off-site":
            return [Hit(title="sample api", url="https://elsewhere.example.org/wrong")], \
                EngineStatus(engine=name, ok=True, count=1)
        ok = answered and name == "brave"
        return [], EngineStatus(engine=name, ok=ok, count=0, note="" if ok else "timed out")

    async def read(rt, requests, *args):
        return [FetchReply(url=r.url, error="unavailable") for r in requests]

    cfg = config(SEARCH_ESCALATION=[], ENGINES_BY_LANG={"*": ["google"]},
                 ENGINE_SETS={"deep": {"*": ["google", "brave"]}}, DISCUSSION_ENGINES={"*": []})
    rt = SimpleNamespace(config=cfg, corpus=Saved(), http=None, cache=None, breakers=QuietBreakers())
    monkeypatch.setattr(research_mod, "_read", read)
    monkeypatch.setattr(search, "_run_engine", provider)
    s, = run(research_mod.research(rt, [Query(query="sample api", sites=["docs.example.org"])], read=3)).searches
    assert "(the deep set, as 1 results were few): 0 results" in s.summary
    deep = [c for c in s.next if c.tool == "search" and c.args["queries"][0].get("engines") == ["deep"]]
    assert bool(deep) == (answered is not True)
    if answered == "off-site":
        assert "no answer from google, brave" in s.summary


@pytest.mark.parametrize("rescue", [False, True])
def test_research_rereads_a_page_with_its_own_rescue_flag(monkeypatch, rescue):
    # a refocus or resize read that missed the cache could take a private github path to readers and archives,
    # with no test holding rescue=request.rescue (review 2026-12-17)
    asked = []

    async def fetch(rt, url, lang=None, max_chars=None, offset=0, raw=False, focus=None, **kw):
        asked.append(kw.get("rescue"))
        return FetchReply(url=url, text=f"[at 51200] {focus}: 280.5 g", chars_total=76417, offset=0,
                          chars_returned=20, truncated=False)

    monkeypatch.setattr(fetch_mod, "fetch", fetch)
    req = FetchRequest(url="https://github.com/token-of-alice/notes/blob/main/a.md", max_chars=6000, rescue=rescue)
    head = FetchReply(url=req.url, text="word " * 1200, chars_total=76417, offset=0, chars_returned=6000,
                      truncated=True)
    asyncio.run(research_mod._refocused(None, req, head, "orchid watering", "a.md"))
    asyncio.run(research_mod._sized(None, req, head, 500))
    assert len(asked) >= 2 and set(asked) == {rescue}


def test_research_reads_no_more_of_a_page_than_fetch_gives(monkeypatch):
    # a literal 12,000 read past FETCH_MAX_CHARS=5000, which fetch keeps to (review 2026-12-09)
    async def searches(rt, queries, concurrency=3, deadline=None):
        return [_reply("q", ["https://a.example/1", "https://b.example/2"])]

    async def pages(rt, requests, replace=None):
        return [FetchReply(url=r.url, text="w" * r.max_chars, chars_total=r.max_chars, chars_returned=r.max_chars)
                for r in requests]

    monkeypatch.setattr(search, "search_many", searches)
    monkeypatch.setattr(fetch_mod, "fetch_many", pages)
    reply = run(research_mod.research(SimpleNamespace(config=config(FETCH_MAX_CHARS=5000)), [Query(query="q")], read=2))
    assert [len(p.text) for p in reply.pages] == [5000, 5000]


# -- the reply's size, at the real page budgets ------------------------------------------

_ENGINES = ("google", "bing", "brave", "duckduckgo", "startpage", "mojeek", "yahoo")


def _many(query, hits):
    """a search of `hits` results with snippets of SNIPPET_MAX_CHARS, as seven engines answer a broad query."""
    return SearchReply(query=query, lang="en", region="us", summary=f"7 engines answered '{query}' with {hits} results",
                       engines=[EngineStatus(engine=e, ok=True, count=hits) for e in _ENGINES],
                       results=[Hit(title=f"{query}: a long result title that runs on for a while, number {i}",
                                    url=f"https://site{i}.example/{query.replace(' ', '-')}/article/{i}",
                                    snippet=" ".join(["a snippet that says a lot about the page"] * 20),
                                    engines=list(_ENGINES)) for i in range(hits)])


def _sent(monkeypatch, hits, **kwargs):
    """the search tool's reply as server sends it, for 8 queries of `hits` results each, every page as long as it
    is asked to be: (its length, the reply)."""
    async def searches(rt, qs, concurrency=3, deadline=None):
        return [_many(q.query, hits) for q in qs]

    async def pages(rt, requests, replace=None):
        return [FetchReply(url=r.url, title="a page", text="word " * (r.max_chars // 5), chars_total=r.max_chars,
                           chars_returned=r.max_chars) for r in requests]

    async def fetch(rt, url, lang, max_chars, focus=None, rescue=True):
        return FetchReply(url=url, title="a page", text="word " * (max_chars // 5), chars_returned=max_chars)

    monkeypatch.setattr(search, "search_many", searches)
    monkeypatch.setattr(fetch_mod, "fetch_many", pages)
    monkeypatch.setattr(fetch_mod, "fetch", fetch)
    queries = [Query(query=f"broad question number {i}", max_results=hits) for i in range(8)]
    text = run(server._answer("search", research_mod.research(SimpleNamespace(config=config()), queries, **kwargs)))
    return len(text), json.loads(text)


def test_research_keeps_its_reply_under_what_server_declares():
    # research cannot import server; its own limit leaves room for the untrusted line server puts in front
    assert research_mod.REPLY_MAX_CHARS + len(json.dumps({"untrusted": UNTRUSTED})) <= server.REPLY_MAX_CHARS


def test_research_sends_hits_whole_while_they_fit_real_budgets(monkeypatch):
    size, reply = _sent(monkeypatch, 8, read=0)
    assert size < server.REPLY_MAX_CHARS
    assert [len(s["results"]) for s in reply["searches"]] == [8] * 8
    assert {len(h["snippet"]) for s in reply["searches"] for h in s["results"]} == {600}
    assert reply["summary"] == "8 searches, 64 results; none read (read=0)"


def test_research_cuts_the_snippets_of_hits_past_the_reply_size_real_budgets(monkeypatch):
    # 8 queries of 30 hits with 600-character snippets went past server.REPLY_MAX_CHARS (review 2026-12-09)
    size, reply = _sent(monkeypatch, 30, read=0)
    assert size <= server.REPLY_MAX_CHARS
    assert [len(s["results"]) for s in reply["searches"]] == [30] * 8
    assert {len(h["snippet"]) for s in reply["searches"] for h in s["results"]} == {280}
    assert reply["summary"] == ("8 searches, 240 results; none read (read=0); to keep the reply under REPLY_MAX_CHARS "
                                "(198,000 characters): 240 snippets cut to 280 characters")


@pytest.mark.parametrize("hits, read, max_chars, page_chars, pages_cut", [
    (100, 0, None, None, 0), (20, 10, None, 12000, 0), (100, 10, None, 12000, 0), (100, 30, None, 4000, 0),
    (100, 30, 20000, None, 30)])
def test_research_keeps_the_most_its_call_can_ask_under_the_reply_size_real_budgets(
        monkeypatch, hits, read, max_chars, page_chars, pages_cut):
    # 8 queries of 100 hits made 683,000 characters, and of 20 with read=10 224,000 (review 2026-12-09)
    size, reply = _sent(monkeypatch, hits, read=read, max_chars=max_chars)
    assert size <= server.REPLY_MAX_CHARS
    assert len(reply["pages"]) == read
    # the pages keep their share; each search's last hits go first, down to HITS_KEPT
    if page_chars:
        assert {len(p["text"]) for p in reply["pages"]} == {page_chars}
    kept = [len(s["results"]) for s in reply["searches"]]
    assert min(kept) >= 10 and sum(kept) < 8 * hits
    assert all(s["summary"].endswith(f"{hits - len(s['results'])} more results left out to keep the reply under "
                                     f"REPLY_MAX_CHARS (198,000 characters)") for s in reply["searches"])
    assert f"{8 * hits - sum(kept)} results left out (see the searches' summaries)" in reply["summary"]
    assert (f"{pages_cut} pages cut (see their notes)" in reply["summary"]) == bool(pages_cut)

def test_a_cut_page_reads_on_from_where_the_cut_left_it():
    # a slice kept fetch's next_offset=20000 after the cut, and reading on skipped what the cut took (review 2026-12-09)
    sliced = FetchReply(url="https://a.example/long", text="w" * 20000, chars_total=50000, chars_returned=20000,
                        truncated=True, next_offset=20000,
                        notes=["cut at max_chars 20000: 0-20000 of 50000 characters; offset=20000 reads on"])
    cut = research_mod._cut_page(sliced, 6197)
    assert (len(cut.text), cut.chars_returned, cut.next_offset) == (6197, 6197, 6197)
    assert cut.notes[-1] == ("research: cut from 20,000 to 6,197 characters to keep the reply under REPLY_MAX_CHARS "
                             "(198,000); offset=6197 reads on (in place of offset=20000)")
    # a focused page has no slice to read on from
    focused = FetchReply(url="https://b.example/long", text="f" * 20000, chars_returned=20000)
    assert research_mod._cut_page(focused, 6197).next_offset is None
    assert research_mod._cut_page(focused, 6197).notes[-1].endswith("(198,000); fetch it for the rest")
    # and fit cuts each page that way
    fitted = research_mod.fit(ResearchReply(searches=[], summary="1 search", pages=[
        sliced.model_copy(update={"text": "w" * 300000, "chars_total": 500000, "chars_returned": 300000,
                                  "next_offset": 300000}), focused.model_copy(update={"text": "f" * 300000})]))
    first, second = fitted.pages
    assert first.next_offset == first.chars_returned == len(first.text) < 100000
    assert first.notes[-1].endswith(f"offset={len(first.text)} reads on (in place of offset=300000)")
    assert second.next_offset is None and second.truncated
