"""offline tests of research.py: what is read, per site and per search.
run: uv run --frozen pytest -q tests/test_research.py"""

import asyncio
import json
from types import SimpleNamespace

import pytest

from tests.helpers import config, run
from weltsuche import fetch as fetch_mod
from weltsuche import research as research_mod
from weltsuche import search
from weltsuche.models import FetchReply, FetchRequest, Hit, Page, Query, SearchReply

# -- research ----------------------------------------------------------------------------

def _reply(q, urls):
    return SearchReply(query=q, lang="en", region="", engines=[], summary="",
                       results=[Hit(title=u, url=u) for u in urls])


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


def test_research_reads_on_past_a_hit_whose_address_has_no_host():
    a = _reply("a", ["http://[::1/x", "https://e.org/1"])
    urls, _, skipped, _ = research_mod.pick([a], read=6, per_site=2)
    assert urls == ["http://[::1/x", "https://e.org/1"] and skipped == []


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

    async def pages(rt, requests):
        return [FetchReply(url=r.url, text="law", chars_total=3, chars_returned=3) for r in requests]

    monkeypatch.setattr(search, "search_many", searches)
    monkeypatch.setattr(fetch_mod, "fetch_many", pages)
    queries = [Query(query="law amendment", sites=["law.example"]), Query(query="law amendment wiki")]
    reply = run(research_mod.research(SimpleNamespace(config=config()), queries, read=5))
    assert [p.url for p in reply.pages] == [
        "https://law.example/2023/280.html", "https://news.example/law", "https://law.example/2023/280.pdf",
        "https://wiki.example/law", "https://blog.example/law"]
    assert reply.skipped == ["https://law.example/2026/226.pdf: per_site=2 already read from law.example"]


def test_research_refocuses_long_pages(monkeypatch):
    async def focused(rt, url, lang=None, max_chars=None, offset=0, raw=False, focus=None, **kw):
        return FetchReply(url=url, text=f"[at 51200] {focus}: 280.5 g", chars_total=76417, offset=0, chars_returned=20,
                          truncated=False)

    monkeypatch.setattr(fetch_mod, "fetch", focused)
    req = FetchRequest(url="https://e.org/a.pdf", max_chars=6000)
    head = FetchReply(url=req.url, text="cover, contents", chars_total=76417, offset=0, chars_returned=15, truncated=True)
    out = asyncio.run(research_mod._refocused(None, req, head, "野菜摂取量", "a.pdf"))
    assert out.text.startswith("[at 51200] 野菜摂取量") and "no focus given" in out.notes[-1]
    # a page that fit, or a partial one (not cached), stays as it came
    for page in (head.model_copy(update={"truncated": False}), head.model_copy(update={"partial": True})):
        assert asyncio.run(research_mod._refocused(None, req, page, "q", "")) is page


# chart labels: a line with them is over half of FOCUS_PASSAGE_CHARS, so
# each line is a passage of its own, and they hold no word of the queries below
_AXIS = " 0 20 40 60 80 100" * 17


def _one_page(monkeypatch, query, hit_title, page_title, lines, max_chars=900, kind=""):
    """research's reply for `query` whose one hit is a page of `lines`, read
    through fetch's own slicing and focus: only the search and the page's
    source are stand-ins."""
    url = "https://pages.example/doc"

    async def searches(rt, queries, concurrency=3, deadline=None):
        return [SearchReply(query=query, lang="ja", region="", engines=[], summary="",
                            results=[Hit(title=hit_title, url=url)])]

    async def source(rt, url, lang, raw, route, rescue, fresh):
        return Page(url=url, title=page_title, kind=kind, text="\n".join(lines)), True

    monkeypatch.setattr(search, "search_many", searches)
    monkeypatch.setattr(fetch_mod, "_page", source)
    rt = SimpleNamespace(config=config())
    return run(research_mod.research(rt, [Query(query=query, lang="ja")], read=1, max_chars=max_chars))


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
                                   "title carries")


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


# -- page sizes --------------------------------------------------------------------------

def test_research_leaves_an_onion_page_alone(monkeypatch):
    async def fetch(*a, **kw):
        raise AssertionError("an onion page was read again")

    monkeypatch.setattr(fetch_mod, "fetch", fetch)
    onion = "http://" + "a" * 56 + ".onion/page"
    req = FetchRequest(url=onion, max_chars=6000)
    page = FetchReply(url=onion, text="first slice", chars_total=90000, offset=0, chars_returned=11, truncated=True)
    assert asyncio.run(research_mod._refocused(None, req, page, "q", "")) is page
    assert asyncio.run(research_mod._sized(None, req, page)) == (req, page)


def test_research_gives_a_dense_script_page_the_same_token_share(monkeypatch):
    asked = []

    async def fetch(rt, url, lang=None, max_chars=None, offset=0, raw=False, focus=None, **kw):
        asked.append(max_chars)
        return FetchReply(url=url, text="中" * max_chars, chars_total=20000, offset=0, chars_returned=max_chars,
                          truncated=True)

    monkeypatch.setattr(fetch_mod, "fetch", fetch)
    req = FetchRequest(url="https://e.cn/a", max_chars=6000)
    page = FetchReply(url=req.url, text="中" * 6000, chars_total=20000, offset=0, chars_returned=6000, truncated=True)
    sized, again = asyncio.run(research_mod._sized(None, req, page))
    assert asked == [sized.max_chars] and 200 <= sized.max_chars < 3000 and len(again.text) == sized.max_chars
    english = page.model_copy(update={"text": "word " * 1200})
    assert asyncio.run(research_mod._sized(None, req, english)) == (req, english)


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
    reply = run(research_mod.research(rt, [Query(query="q")], read=2))
    # searches: 2 x SEARCH_ENGINE_DEADLINE_S, within 240 - READ_MIN_S; reads: 240 - 150
    assert seen == {"search deadline": 120, "read deadline": 90}
    assert [p.notes[-1] for p in reply.pages] == [
        "research: no time was left of FETCH_MANY_DEADLINE_S for its passages for the query; this is its first slice"] * 2


def test_research_counts_the_skipped_entries_it_does_not_list(monkeypatch):
    async def searches(rt, queries, concurrency=3, deadline=None):
        return [SearchReply(query="q", lang="en", region="", engines=[], summary="", results=_hits(45))]

    monkeypatch.setattr(search, "search_many", searches)
    reply = run(research_mod.research(SimpleNamespace(config=config()), [Query(query="q")], read=0))
    assert len(reply.skipped) == 41
    assert reply.skipped[39] == "https://s39.example.com/p: past read=0"
    assert reply.skipped[40] == "... and 5 more"


# -- pages that could not be read --------------------------------------------------------

def test_research_reads_the_next_result_in_place_of_a_page_that_could_not_be_read(monkeypatch):
    # eval science-zh-diabetes-prevalence-guideline: four walls were read
    # while the guideline's pdf sat in skipped as past read=4
    asked = []

    async def searches(rt, queries, concurrency=3, deadline=None):
        return [_reply("a", ["https://a.example/1", "https://a.example/2", "https://b.example/1"]),
                _reply("b", ["https://c.example/1", "https://a.example/3", "https://d.example/1"])]

    async def pages(rt, requests):
        asked.append([(r.url, r.max_chars) for r in requests])
        return [FetchReply(url=r.url, error="blocked: a javascript challenge", tried=["jina reader: http 405"])
                if r.url in ("https://a.example/1", "https://c.example/1") else
                FetchReply(url=r.url, text="the guideline's numbers", chars_total=23, chars_returned=23)
                for r in requests]

    async def second_read(*args, **kwargs):
        raise AssertionError("a page that fit its share was read again")

    monkeypatch.setattr(search, "search_many", searches)
    monkeypatch.setattr(fetch_mod, "fetch_many", pages)
    monkeypatch.setattr(fetch_mod, "fetch", second_read)
    reply = run(research_mod.research(SimpleNamespace(config=config()), [Query(query="a"), Query(query="b")], read=2))
    # the next results in pick's order, per_site counted on: a.example/3 would be the third from a.example
    assert asked == [[("https://a.example/1", 6000), ("https://c.example/1", 6000)],
                     [("https://a.example/2", 6000), ("https://b.example/1", 6000)]]
    assert [(p.url, p.error, p.tried) for p in reply.pages] == [
        ("https://a.example/1", "blocked: a javascript challenge", ["jina reader: http 405"]),
        ("https://c.example/1", "blocked: a javascript challenge", ["jina reader: http 405"]),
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


@pytest.mark.parametrize("read_s, args, deadlines, read_urls, skipped, notes", [
    # 240 - 150 - 40 leaves 50 s: 30 kept for the second reads, 20 (REPLACE_MIN_S) for the read in its place
    (40, {}, [90, 20], ["https://s0.example.com/p", "https://s1.example.com/p"],
     ["https://s0.example.com/p: could not be read (see its page), replaced by the next result: "
      "https://s1.example.com/p"], []),
    (41, {}, [90], ["https://s0.example.com/p"], ["https://s1.example.com/p: past read=1"],
     ["research: too little was left of FETCH_MANY_DEADLINE_S to read the next result in its place: "
      "https://s1.example.com/p"]),
    # a focus and a max_chars both given: no second read follows, and all 45 s left are the replacement's
    (45, {"focus": "q", "max_chars": 3000}, [90, 45], ["https://s0.example.com/p", "https://s1.example.com/p"],
     ["https://s0.example.com/p: could not be read (see its page), replaced by the next result: "
      "https://s1.example.com/p"], []),
])
def test_research_reads_in_place_of_a_failed_page_only_with_time_left(monkeypatch, read_s, args, deadlines,
                                                                      read_urls, skipped, notes):
    clock, seen = _Clock(), []
    monkeypatch.setattr(research_mod, "time", clock)

    async def searches(rt, queries, concurrency=3, deadline=None):
        clock.now += 150
        return [SearchReply(query="q", lang="en", region="", engines=[], summary="", results=_hits(2))]

    async def pages(rt, requests):
        seen.append(rt.config.FETCH_MANY_DEADLINE_S)
        clock.now += read_s
        return [FetchReply(url=r.url, error="http 412") for r in requests]

    monkeypatch.setattr(search, "search_many", searches)
    monkeypatch.setattr(fetch_mod, "fetch_many", pages)
    rt = SimpleNamespace(config=config(FETCH_MANY_DEADLINE_S=240, SEARCH_ENGINE_DEADLINE_S=60))
    reply = run(research_mod.research(rt, [Query(query="q")], read=1, **args))
    # one read in its place at most: the page read instead failed too, and stays so
    assert seen == deadlines and [p.url for p in reply.pages] == read_urls
    assert reply.pages[0].error == "http 412" and reply.pages[0].notes == notes
    assert reply.skipped == skipped
