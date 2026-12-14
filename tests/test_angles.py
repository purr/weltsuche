"""offline tests of angles.py and of research's angles: the category a first
round's results name, the angle queries, reciprocal rank fusion, and their
wiring into research.
run: uv run --frozen pytest -q tests/test_angles.py"""

import datetime
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.helpers import OpenBreakers, config, run
from weltsuche import angles, search
from weltsuche import fetch as fetch_mod
from weltsuche import research as research_mod
from weltsuche.models import EngineStatus, FetchReply, Hit, Query, SearchReply

PAGES = Path(__file__).parent / "pages" / "angles"
THREAD = "https://www.reddit.com/r/BodyHackGuide/comments/1srwxlr/i_tested_the_10_best_peptide_nasal_sprays_over_90/"
ROUNDUP = "https://www.bodyhackguide.co/blog/best-peptide-nasal-sprays-2026"
FORUM_THREAD = "https://forum.example.org/threads/nasal-spray-peptides.46703/"



@pytest.fixture(autouse=True)
def _pages(monkeypatch):
    """angles run only for a search that reads: research's reads answer at once."""
    async def pages(rt, requests, replace=None):
        return [FetchReply(url=r.url, text="page", chars_total=4, chars_returned=4) for r in requests]
    monkeypatch.setattr(fetch_mod, "fetch_many", pages)

def _round1():
    """the first 30 results of "semax oxytocin nasal spray" on the default
    engines (captured 2026-12-01, tracking parameters and brave's redirect
    ids taken out)."""
    data = json.loads((PAGES / "semax_round1.json").read_text(encoding="utf-8"))
    return data["query"], [Hit(**h) for h in data["results"]]


def test_the_category_of_a_product_query_comes_from_its_first_rounds_results():
    query, hits = _round1()
    assert angles.head_noun(query) == "spray"
    # "peptide nasal spray(s)" is named by 9 of the 30 results and 6 of the first 10; "selank nasal spray" by one
    assert angles.category_phrase(query, hits) == "peptide nasal sprays"
    assert angles.category_phrase(query, hits[:10]) == "peptide nasal sprays"


def test_no_category_without_enough_results_that_name_one():
    query, hits = _round1()
    # two results name it: below MIN_HITS
    named = [h for h in hits if "peptide nasal spray" in f"{h.title} {h.snippet}".lower()][:2]
    assert angles.category_phrase(query, named) == ""
    # a phrase of the query's own words is no category: "semax nasal spray" is in most of them
    assert angles.category_phrase("semax nasal spray", [Hit(title="Semax Nasal Spray", url=f"https://s.org/{n}")
                                                        for n in range(5)]) == ""


def test_the_head_noun_stops_before_a_preposition_and_a_number():
    assert angles.head_noun("standing desk for small rooms") == "desk"
    assert angles.head_noun("noise cancelling headphones 2026") == "headphone"
    assert angles.category_phrase("best headphones for running", [
        Hit(title="Sport Earbuds vs Bone Conduction Headphones", url=f"https://h.org/{n}",
            snippet="bone conduction headphones for runners") for n in range(3)]) == "bone conduction headphones"


def test_the_head_noun_is_the_last_word_and_a_plural_before_an_activity_its_fallback():
    for query, head in [("memory foam bedding", "bedding"), ("kids clothing", "clothing"), ("gas heating", "heating"),
                        ("bone conduction headphones swimming", "swimming")]:
        assert angles.head_noun(query) == head
    # swimming before another word of the query is no head noun; the plural before it is asked then
    hits = [Hit(title="Bone Conduction Swimming Headphones", url=f"https://s.org/{n}") for n in range(3)]
    assert angles.category_phrase("bone conduction headphones swimming", hits) == "swimming headphones"
    # a hyphen after another letter than d or l is part of the word
    assert angles.category_phrase("veterinary x-ray machine", [
        Hit(title="Portable X-Ray Machines", url=f"https://x.org/{n}") for n in range(4)]) == "portable x-ray machines"
    # a category without a word of the query still comes when nothing better does
    assert angles.category_phrase("bose quietcomfort ultra headphones", [
        Hit(title="Bose QuietComfort Ultra vs Sony: Best Noise Cancelling Headphones", url=f"https://b.org/{n}")
        for n in range(5)]) == (
        "noise cancelling headphones")


def test_hits_that_name_none_of_the_other_words_and_kinds_of_the_thing_name_no_category():
    query = "lions mane cordyceps mushroom coffee"
    # instant coffee guides: no other word of the query, so they do not count
    off = [Hit(title="Best Instant Coffee 2026", url=f"https://i.org/{n}", snippet="instant coffee tested")
           for n in range(6)]
    # "instant mushroom coffee" products: "instant coffee" keeps no word of the query but the head noun
    kinds = [Hit(title="Mushroom Coffee Review", url=f"https://m.org/{n}", snippet="an instant coffee with lions mane")
             for n in range(4)]
    assert angles.category_phrase(query, off) == ""
    assert angles.category_phrase(query, [*off, *kinds]) == "mushroom coffees"


def test_a_one_letter_prefix_makes_no_new_word():
    hits = [Hit(title="Magnesium L-Threonate Gummies", url=f"https://g.org/{n}") for n in range(4)]
    assert angles.category_phrase("magnesium glycinate threonate gummies", hits) == "threonate gummies"


def test_the_angle_queries():
    assert angles.variants("semax oxytocin nasal spray", "peptide nasal sprays", 2026) == [
        ("best peptide nasal sprays 2026", "web"), ("peptide nasal sprays forum", "web"),
        ("peptide nasal sprays experience", "discussion"), ("peptide nasal sprays review", "web"),
        ("semax oxytocin nasal spray forum", "web")]
    # without a category the query's forum and discussion angles
    assert angles.variants("x y", "", 2026) == [("x y forum", "web"), ("x y experience", "discussion")]
    # another language: its own forum and review words, no category; one with neither gets none
    assert angles.variants("x y", "z ys", 2026, "de") == [("x y Forum", "web"), ("x y Test", "web")]
    assert angles.variants("x y", "", 2026, "zh-TW") == [("x y 論壇", "web"), ("x y 評測", "web")]
    assert angles.variants("x y", "", 2026, "fi") == []


def _hits(*urls, engine="e"):
    return [Hit(title=u, url=f"https://{u}.org/", engines=[engine]) for u in urls]


def test_reciprocal_rank_fusion_keeps_the_first_lists_order_on_a_tie():
    fused = angles.fuse([_hits("a", "b", "c", engine="google"), _hits("d", "b", engine="reddit")])
    # b: 1/62 + 1/62; a and d: 1/61 each, a first as the first list names it; c: 1/63
    assert [h.title for h in fused] == ["b", "a", "d", "c"]
    assert fused[0].engines == ["google", "reddit"]
    assert [h.title for h in angles.fuse([_hits("a", "b"), _hits("c", "d"), _hits("d")], 2)] == ["d", "a"]


def test_a_fusion_tie_goes_to_the_hit_that_shows_the_query():
    own = [Hit(title="Penny angelbedarf", url="https://penny.example/", engines=["google"])]
    angle = [Hit(title="dishwasher drain pump keeps humming", url="https://reddit.example/r/appliance/1",
                 engines=["reddit"])]
    # both 1/61: the own list's off-topic first hit won the tie (2026-12-09)
    assert [h.url for h in angles.fuse([own, angle], query="dishwasher drain pump")] == [
        "https://reddit.example/r/appliance/1", "https://penny.example/"]
    # without a query the first list's order stands
    assert angles.fuse([own, angle])[0].url == "https://penny.example/"


def test_a_fusion_tie_does_not_go_to_the_hit_that_shows_an_excluded_word():
    own = [Hit(title="Budget laptop guide", url="https://guide.example/laptops", engines=["google"])]
    angle = [Hit(title="Chromebook or budget laptop?", url="https://reddit.example/r/laptops/1", engines=["reddit"])]
    # both 1/61: -chromebook counted as a term and the thread about it won the tie (review 2026-12-09)
    assert [h.url for h in angles.fuse([own, angle], query="budget laptop -chromebook")] == [
        "https://guide.example/laptops", "https://reddit.example/r/laptops/1"]


def test_research_asks_the_angles_of_a_product_query_and_fuses_them_in(monkeypatch):
    query, hits = _round1()
    asked = []

    async def searches(rt, queries, concurrency=8, deadline=None):
        return [SearchReply(query=q.query, lang="en", region="us", summary="8 results", results=hits[:8],
                            engines=[EngineStatus(engine="reddit", ok=True, count=0)]) for q in queries]

    found = {"peptide nasal sprays review": [ROUNDUP, "https://r.org/1"],
             f"best peptide nasal sprays {datetime.date.today().year}": ["https://b.org/1", ROUNDUP],
             "peptide nasal sprays experience": ["https://www.reddit.com/r/x/comments/abc/one/", THREAD],
             "peptide nasal sprays forum": [FORUM_THREAD], "semax oxytocin nasal spray forum": [FORUM_THREAD]}

    async def one(rt, text, lang=None, region=None, engines_arg=None, *args, **kwargs):
        asked.append((text, engines_arg))
        return SearchReply(query=text, lang=lang, region=region, summary="", results=[
            Hit(title=u, url=u, engines=engines_arg[:1]) for u in found[text]], engines=[
            EngineStatus(engine=e, ok=True, count=2) for e in engines_arg])

    monkeypatch.setattr(search, "search_many", searches)
    monkeypatch.setattr(search, "search", one)
    rt = SimpleNamespace(config=config(), breakers=OpenBreakers(paced={"startpage"}))
    r = run(research_mod.research(rt, [Query(query=query), Query(query=query, engines=["science"])], read=1))
    year = datetime.date.today().year
    # google first, then the next fast engine that is not paced up (startpage is): duckduckgo; the experience
    # angle on the discussion lane; the search whose engines were named gets none
    assert asked == [(f"best peptide nasal sprays {year}", ["google", "duckduckgo"]),
                     ("peptide nasal sprays forum", ["google", "duckduckgo"]),
                     ("peptide nasal sprays experience", ["reddit"]),
                     ("peptide nasal sprays review", ["google", "duckduckgo"]),
                     ("semax oxytocin nasal spray forum", ["google", "duckduckgo"])]
    urls = [h.url for h in r.searches[0].results]
    # the forum thread both forum angles list first leads, then the roundup two web angles list; the reddit
    # thread keeps its place by the discussion quota
    assert urls[:3] == [FORUM_THREAD, ROUNDUP, hits[0].url] and THREAD in urls[:8]
    # none of the search's own eight is lost: those the angles pushed out follow the first eight, in their order
    assert urls[8:] == [h.url for h in hits[:8] if h.url not in urls[:8]] and len(urls) == 14
    assert r.searches[0].summary.endswith(
        f"; angles: 'best peptide nasal sprays {year}' (google, duckduckgo): 2 results, 'peptide nasal sprays "
        f"forum' (google, duckduckgo): 1 results, 'peptide nasal sprays experience' (reddit): 2 results, "
        f"'peptide nasal sprays review' (google, duckduckgo): 2 results, 'semax oxytocin nasal spray forum' "
        f"(google, duckduckgo): 1 results; 6 of the 14 results came from them (reciprocal rank fusion), 6 of this "
        f"search's own past the first 8 after them; 3 of the 14 are discussions")
    assert [h.url for h in r.searches[1].results] == [h.url for h in hits[:8]]


def test_research_reads_the_category_in_the_whole_pool_of_a_search(monkeypatch):
    query, hits = _round1()
    first = [h for h in hits if "peptide" not in f"{h.title} {h.snippet}".lower()][:3]
    asked = []

    async def searches(rt, queries, concurrency=8, deadline=None):
        replies = [SearchReply(query=q.query, lang="en", region="us", summary="", results=first, engines=[])
                   for q in queries]
        for reply in replies:
            reply._pool = [*first, *hits]
        return replies

    async def one(rt, text, *args, **kwargs):
        asked.append(text)
        return SearchReply(query=text, lang="en", region="us", summary="", results=[], engines=[])

    monkeypatch.setattr(search, "search_many", searches)
    monkeypatch.setattr(search, "search", one)
    rt = SimpleNamespace(config=config(), breakers=OpenBreakers())
    r = run(research_mod.research(rt, [Query(query=query, max_results=3)], read=1))
    # the three hits shown name no category; the pool names "peptide nasal sprays"
    assert asked[0] == f"best peptide nasal sprays {datetime.date.today().year}"
    # the angles found nothing: the search's own first results stay first
    assert [h.url for h in r.searches[0].results] == [h.url for h in first]


def test_research_asks_no_angles_of_a_search_limited_to_sites_or_when_turned_off(monkeypatch):
    query, hits = _round1()
    asked = []

    async def searches(rt, queries, concurrency=8, deadline=None):
        return [SearchReply(query=q.query, lang="en", region="us", summary="", results=hits[:8], engines=[])
                for q in queries]

    async def one(rt, text, *args, **kwargs):
        asked.append(text)
        return SearchReply(query=text, lang="en", region="us", summary="", results=[], engines=[])

    monkeypatch.setattr(search, "search_many", searches)
    monkeypatch.setattr(search, "search", one)
    rt = SimpleNamespace(config=config(), breakers=OpenBreakers())
    run(research_mod.research(rt, [Query(query=query, sites=["reddit.com"]), Query(query=f"{query} filetype:pdf")],
                              read=1))
    assert asked == []
    monkeypatch.setattr(research_mod, "ANGLE_SEARCHES", 0)
    run(research_mod.research(rt, [Query(query=query)], read=1))
    assert asked == []


def test_the_web_angles_fall_back_to_a_slower_engine_and_say_when_every_one_rests(monkeypatch):
    query, hits = _round1()
    asked = []

    async def searches(rt, queries, concurrency=8, deadline=None):
        return [SearchReply(query=q.query, lang="en", region="us", summary="8 results", results=hits[:8], engines=[])
                for q in queries]

    async def one(rt, text, lang=None, region=None, engines_arg=None, *args, **kwargs):
        asked.append((text, engines_arg))
        return SearchReply(query=text, lang=lang, region=region, summary="", results=[], engines=[])

    monkeypatch.setattr(search, "search_many", searches)
    monkeypatch.setattr(search, "search", one)
    # google, startpage and yahoo rest, duckduckgo is paced up: ecosia carries google's index, then duckduckgo
    resting = {"google": "429", "startpage": "captcha", "yahoo": "reset"}
    rt = SimpleNamespace(config=config(), breakers=OpenBreakers(resting, paced={"duckduckgo"}))
    run(research_mod.research(rt, [Query(query=query)], read=1))
    assert asked[0][1] == ["ecosia", "duckduckgo"]
    asked.clear()
    # ecosia rests too: duckduckgo and brave (wider apart) still serve
    rt = SimpleNamespace(config=config(), breakers=OpenBreakers({**resting, "ecosia": "x"}, paced={"duckduckgo"}))
    run(research_mod.research(rt, [Query(query=query)], read=1))
    assert asked[0][1] == ["duckduckgo", "brave"]
    asked.clear()
    rt = SimpleNamespace(config=config(), breakers=OpenBreakers(
        {**resting, "ecosia": "x", "duckduckgo": "x", "brave": "x"}))
    r = run(research_mod.research(rt, [Query(query=query)], read=1))
    assert [e for _, e in asked] == [["reddit"]]
    assert f"'best peptide nasal sprays {datetime.date.today().year}' (no engine): not asked: every engine for it " \
           f"rests" in r.searches[0].summary


def test_without_another_category_the_query_less_its_names_is_one():
    # research's first round of "force factor legion creatine gummies" (2026-12-01): shops and two threads that
    # name no other category
    titles = ["Creatine Gummies - Force Factor", "Legion Creatine Gummies for Men & Women, 5g Monohydrate",
              "Force Factor Creatine Monohydrate Gummies, NSF Certified", "What creatine gummy brands aren't BS?"]
    hits = [Hit(title=t, url=f"https://c.org/{n}") for n, t in enumerate(titles)]
    assert angles.category_phrase("force factor legion creatine gummies", hits) == "creatine gummies"
    # one word left out is not enough: "nasal sprays" for "semax nasal spray" is every allergy spray
    assert angles.category_phrase("semax nasal spray", [Hit(title="Semax Nasal Spray", url=f"https://s.org/{n}")
                                                        for n in range(5)]) == ""


def test_no_discussion_angle_when_the_lane_is_turned_off(monkeypatch):
    query, hits = _round1()
    asked = []

    async def searches(rt, queries, concurrency=8, deadline=None):
        return [SearchReply(query=q.query, lang="en", region="us", summary="", results=hits[:8], engines=[])
                for q in queries]

    async def one(rt, text, lang=None, region=None, engines_arg=None, *args, **kwargs):
        asked.append(engines_arg)
        return SearchReply(query=text, lang="en", region="us", summary="", results=[], engines=[])

    monkeypatch.setattr(search, "search_many", searches)
    monkeypatch.setattr(search, "search", one)
    rt = SimpleNamespace(config=config(DISCUSSION_ENGINES={"*": []}), breakers=OpenBreakers())
    r = run(research_mod.research(rt, [Query(query=query)], read=1))
    # startpage serves google's index: the second web engine is one of another index
    assert asked == [["google", "duckduckgo"]] * 4 and "experience" not in r.searches[0].summary


def test_the_angle_engines_are_quick_ones_before_one_of_another_index_that_is_paced():
    # startpage serves google's index, but brave keeps its searches wider apart and yahoo is paced up
    rt = SimpleNamespace(config=config(), breakers=OpenBreakers(open_={"duckduckgo": "rest"}, paced={"yahoo"}))
    assert run(research_mod._fast_engines(rt, "en", "us")) == ["google", "startpage"]
    rt = SimpleNamespace(config=config(), breakers=OpenBreakers())
    assert run(research_mod._fast_engines(rt, "en", "us")) == ["google", "duckduckgo"]


def _angled_research(monkeypatch, lang, region, pool):
    asked = []

    async def searches(rt, queries, concurrency=8, deadline=None):
        replies = [SearchReply(query=q.query, lang=lang, region=region, summary="", results=pool[:8], engines=[])
                   for q in queries]
        for reply in replies:
            reply._pool = pool
        return replies

    async def one(rt, text, *args, **kwargs):
        asked.append(text)
        return SearchReply(query=text, lang=lang, region=region, summary="", results=[], engines=[])

    monkeypatch.setattr(search, "search_many", searches)
    monkeypatch.setattr(search, "search", one)
    rt = SimpleNamespace(config=config(), breakers=OpenBreakers())
    return asked, run(research_mod.research(rt, [Query(query="x y")], read=1))


def test_a_search_in_another_language_keeps_its_own_results_over_reddit_threads(monkeypatch):
    shops = [Hit(title=f"s{k}", url=f"https://s{k}.example/") for k in range(10)]
    thread = Hit(title="t", url="https://www.reddit.com/r/x/comments/abc/one/")
    asked, r = _angled_research(monkeypatch, "de", "de", [*shops, thread])
    assert asked == ["x y Forum", "x y Test"]
    assert [h.url for h in r.searches[0].results] == [h.url for h in shops[:8]]


def test_a_traditional_chinese_search_gets_the_traditional_angle_words(monkeypatch):
    asked, _ = _angled_research(monkeypatch, "zh", "tw", [Hit(title=f"s{k}", url=f"https://s{k}.example/")
                                                          for k in range(8)])
    assert asked == ["x y 論壇", "x y 評測"]


def test_a_query_that_names_a_manual_in_its_language_or_english_wants_the_pdf():
    assert angles.names_document("Honda GX160 Werkstatthandbuch Anzugsmomente", "de")
    assert angles.names_document("Honda GX160 shop manual torque values", "de")
    assert angles.names_document("STM32F103 说明书", "zh")
    assert not angles.names_document("ремень ГРМ Приора", "ru")
    assert not angles.names_document("semax oxytocin nasal spray", "en")
    # a whole word outside compounding languages: "manually" and "manuellement" name no manual
    assert not angles.names_document("how to manually reset a router", "en")
    assert not angles.names_document("reset routeur manuellement", "fr")
    assert angles.names_document("Honda GX160 manuals", "en")
    assert angles.names_document("Bosch PSR 18 mode d'emploi", "fr")
    assert angles.names_document("Лада Приора инструкцию по эксплуатации", "ru")


def test_research_asks_the_pdf_of_a_manual_on_the_fast_engines_and_only_with_read(monkeypatch):
    asked = []

    async def searches(rt, queries, concurrency=8, deadline=None):
        return [SearchReply(query=q.query, lang="ru", region="ru", summary="", engines=[],
                            results=[Hit(title=f"h{n}", url=f"https://h.org/{n}") for n in range(5)]) for q in queries]

    async def one(rt, text, lang=None, region=None, engines_arg=None, *args, **kwargs):
        asked.append((text, engines_arg))
        return SearchReply(query=text, lang=lang, region=region, summary="", results=[], engines=[])

    monkeypatch.setattr(search, "search_many", searches)
    monkeypatch.setattr(search, "search", one)
    rt = SimpleNamespace(config=config(), breakers=OpenBreakers())
    run(research_mod.research(rt, [Query(query="ремень ГРМ Приора"), Query(query="ремень ГРМ Приора руководство"),
                                   Query(query="руководство Приора", engines=["shopping"])], read=1))
    # the pdf leads the angles of the search that names a manual; the search whose engines were named gets none
    pdf = [(t, e) for t, e in asked if "filetype" in t]
    assert pdf == [("ремень ГРМ Приора руководство filetype:pdf", ["google", "duckduckgo"])]
    assert asked.index(pdf[0]) == 2
    asked.clear()
    rt.config.ANGLE_PDF = False
    run(research_mod.research(rt, [Query(query="ремень ГРМ Приора руководство")], read=1))
    assert asked and not [t for t, _ in asked if "filetype" in t]
    # read=0 asks no angle
    asked.clear()
    rt.config.ANGLE_PDF = True
    run(research_mod.research(rt, [Query(query="ремень ГРМ Приора руководство")], read=0))
    assert asked == []
