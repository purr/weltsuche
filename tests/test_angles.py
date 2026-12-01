"""offline tests of angles.py and of research's angles: the category a first
round's results name, the angle queries, reciprocal rank fusion, and their
wiring into research.
run: uv run --frozen pytest -q tests/test_angles.py"""

import datetime
import json
from pathlib import Path
from types import SimpleNamespace

from tests.helpers import OpenBreakers, config, run
from weltsuche import angles, search
from weltsuche import research as research_mod
from weltsuche.models import EngineStatus, Hit, Query, SearchReply

PAGES = Path(__file__).parent / "pages" / "angles"
THREAD = "https://www.reddit.com/r/BodyHackGuide/comments/1srwxlr/i_tested_the_10_best_peptide_nasal_sprays_over_90/"
ROUNDUP = "https://www.bodyhackguide.co/blog/best-peptide-nasal-sprays-2026"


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


def test_the_angle_queries():
    assert angles.variants("semax oxytocin nasal spray", "peptide nasal sprays", 2026) == [
        ("best peptide nasal sprays 2026", "web"), ("peptide nasal sprays review", "web"),
        ("peptide nasal sprays experience", "discussion")]
    # without a category only the discussion angle; a language without angle words gets none
    assert angles.variants("x y", "", 2026) == [("x y experience", "discussion")]
    assert angles.variants("x y", "z ys", 2026, "ja") == []


def _hits(*urls, engine="e"):
    return [Hit(title=u, url=f"https://{u}.org/", engines=[engine]) for u in urls]


def test_reciprocal_rank_fusion_keeps_the_first_lists_order_on_a_tie():
    fused = angles.fuse([_hits("a", "b", "c", engine="google"), _hits("d", "b", engine="reddit")])
    # b: 1/62 + 1/62; a and d: 1/61 each, a first as the first list names it; c: 1/63
    assert [h.title for h in fused] == ["b", "a", "d", "c"]
    assert fused[0].engines == ["google", "reddit"]
    assert [h.title for h in angles.fuse([_hits("a", "b"), _hits("c", "d"), _hits("d")], 2)] == ["d", "a"]


def test_research_asks_the_angles_of_a_product_query_and_fuses_them_in(monkeypatch):
    query, hits = _round1()
    asked = []

    async def searches(rt, queries, concurrency=8, deadline=None):
        return [SearchReply(query=q.query, lang="en", region="us", summary="8 results", results=hits[:8],
                            engines=[EngineStatus(engine="reddit", ok=True, count=0)]) for q in queries]

    found = {"peptide nasal sprays review": [ROUNDUP, "https://r.org/1"],
             f"best peptide nasal sprays {datetime.date.today().year}": ["https://b.org/1", ROUNDUP],
             "peptide nasal sprays experience": ["https://www.reddit.com/r/x/comments/abc/one/", THREAD]}

    async def one(rt, text, lang=None, region=None, engines_arg=None, *args, **kwargs):
        asked.append((text, engines_arg))
        return SearchReply(query=text, lang=lang, region=region, summary="", results=[
            Hit(title=u, url=u, engines=engines_arg[:1]) for u in found[text]], engines=[
            EngineStatus(engine=e, ok=True, count=2) for e in engines_arg])

    monkeypatch.setattr(search, "search_many", searches)
    monkeypatch.setattr(search, "search", one)
    rt = SimpleNamespace(config=config(), breakers=OpenBreakers(paced={"startpage"}))
    r = run(research_mod.research(rt, [Query(query=query), Query(query=query, engines=["science"])], read=0))
    year = datetime.date.today().year
    # google first, then the next fast engine that is not paced up (startpage is): duckduckgo; the experience
    # angle on the discussion lane; the search whose engines were named gets none
    assert asked == [(f"best peptide nasal sprays {year}", ["google", "duckduckgo"]),
                     ("peptide nasal sprays review", ["google", "duckduckgo"]),
                     ("peptide nasal sprays experience", ["reddit"])]
    urls = [h.url for h in r.searches[0].results]
    # the roundup both web angles list leads; the thread keeps its place by the discussion quota
    assert len(urls) == 8 and urls[0] == ROUNDUP and THREAD in urls
    assert urls[1] == hits[0].url
    assert r.searches[0].summary.endswith(
        f"; angles: 'best peptide nasal sprays {year}' (google, duckduckgo): 2 results, 'peptide nasal sprays "
        f"review' (google, duckduckgo): 2 results, 'peptide nasal sprays experience' (reddit): 2 results; 5 of the "
        f"first 8 results came from them (reciprocal rank fusion, this search's own first)")
    assert [h.url for h in r.searches[1].results] == [h.url for h in hits[:8]]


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
                              read=0))
    assert asked == []
    monkeypatch.setattr(research_mod, "ANGLE_SEARCHES", 0)
    run(research_mod.research(rt, [Query(query=query)], read=0))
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
    # google, startpage and yahoo rest, duckduckgo is paced up: duckduckgo and brave (wider apart) still serve
    resting = {"google": "429", "startpage": "captcha", "yahoo": "reset"}
    rt = SimpleNamespace(config=config(), breakers=OpenBreakers(resting, paced={"duckduckgo"}))
    run(research_mod.research(rt, [Query(query=query)], read=0))
    assert asked[0][1] == ["duckduckgo", "brave"]
    asked.clear()
    rt = SimpleNamespace(config=config(), breakers=OpenBreakers(
        {**resting, "duckduckgo": "x", "brave": "x"}))
    r = run(research_mod.research(rt, [Query(query=query)], read=0))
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
    r = run(research_mod.research(rt, [Query(query=query)], read=0))
    assert asked == [["google", "startpage"]] * 2 and "experience" not in r.searches[0].summary
