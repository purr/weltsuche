"""offline tests of the engine runner: site engine groups, spacing buckets,
site: carriers that ignore the operator, the empty note and safe search."""

import asyncio
from types import SimpleNamespace

import pytest

from weltsuche import settings
from weltsuche import engines as engines_mod

TIMES = ("day", "week", "month", "year")


def config(**over):
    return SimpleNamespace(**{**settings._keys(settings.EXAMPLE), "JITTER_S": (0, 0), **over})


class Breakers:
    def __init__(self):
        self.turns = []

    async def status(self, name):
        return False, "", 0

    async def reserve(self, name, gap, limit=None):
        self.turns.append((name, gap))
        return 0.0

    async def open(self, name, seconds, reason):
        raise AssertionError(f"no breaker should open: {name} {reason}")


class Cache:
    def __init__(self):
        self.puts = []

    async def get(self, key, ttl):
        return None

    async def put(self, key, value):
        self.puts.append(key)


def carrier(monkeypatch, name, hits, asked, **attrs):
    async def search(http, query, lang, region, n, params=None):
        asked.append((name, query, params))
        return hits

    monkeypatch.setitem(engines_mod.MODULES, name, SimpleNamespace(NAME=name, HOME="", search=search, **attrs))


def run(name, cfg, query="tokio", params=None, breakers=None, cache=None):
    return asyncio.run(engines_mod.run(name, None, breakers or Breakers(), cache or Cache(), cfg, query, "en", "us", 5,
                                       params))


def test_a_group_is_one_request_and_keeps_hits_on_any_of_its_sites(monkeypatch):
    asked = []
    carrier(monkeypatch, "startpage", [
        {"title": "tokio a", "url": "https://forum.a.org/t/1", "snippet": ""},
        {"title": "tokio b", "url": "https://b.org/t/2", "snippet": ""},
        {"title": "tokio c", "url": "https://c.org/t/3", "snippet": ""}], asked)
    cfg = config(SITE_ENGINES={"pair": ("startpage", ["a.org", "b.org"])})
    hits, status = run("pair", cfg)
    assert asked == [("startpage", "site:a.org OR site:b.org tokio", None)]
    assert [h.url for h in hits] == ["https://forum.a.org/t/1", "https://b.org/t/2"]
    assert status.ok and status.count == 2


def test_a_leave_page_is_judged_by_its_target(monkeypatch):
    asked = []
    carrier(monkeypatch, "startpage", [
        {"title": "tokio node", "url": "https://gitee.com/link?target=https%3A%2F%2Fnodejs.org%2F", "snippet": ""},
        {"title": "tokio repo", "url": "https://gitee.com/tokio/tokio", "snippet": ""}], asked)
    hits, status = run("gitee", config(SITE_ENGINES={"gitee": ("startpage", "gitee.com")}))
    assert [h.url for h in hits] == ["https://gitee.com/tokio/tokio"]


def test_a_carrier_that_ignores_site_hands_the_query_on(monkeypatch):
    asked = []
    carrier(monkeypatch, "startpage", [{"title": "tokio", "url": "https://elsewhere.net/x", "snippet": ""}], asked)
    carrier(monkeypatch, "duckduckgo", [{"title": "tokio", "url": "https://b.org/t/9", "snippet": ""}], asked)
    with pytest.raises(engines_mod.SiteIgnored, match="1 results, none on the sites: the engine ignored site:"):
        asyncio.run(engines_mod._site_search(engines_mod.MODULES["startpage"], ["b.org"], None, "tokio", "en", "us", 5))
    asked.clear()
    hits, status = run("forum", config(SITE_ENGINES={"forum": ("startpage", ["b.org"])}))
    assert status.ok and [h.url for h in hits] == ["https://b.org/t/9"]
    assert [a[0] for a in asked] == ["startpage", "duckduckgo"]
    assert "the engine ignored site:" in status.note and "duckduckgo with site:b.org" in status.note


def test_site_queries_and_brave_take_their_own_turns(monkeypatch):
    asked = []
    hit = [{"title": "tokio", "url": "https://b.org/t/1", "snippet": ""}]
    for name in ("startpage", "brave", "duckduckgo"):
        carrier(monkeypatch, name, hit, asked)
    cfg = config(SITE_ENGINES={"forum": ("startpage", ["b.org"])})

    breakers = Breakers()
    run("forum", cfg, breakers=breakers)
    assert breakers.turns == [("startpage site:", 15.0)]
    breakers = Breakers()
    run("brave", cfg, breakers=breakers)
    assert breakers.turns == [("brave searches", 15.0)]
    breakers = Breakers()
    run("duckduckgo", cfg, breakers=breakers)
    assert breakers.turns == []
    breakers = Breakers()
    run("duckduckgo", cfg, query="tokio site:b.org", breakers=breakers)
    assert breakers.turns == [("duckduckgo site:", 15.0)]


def test_a_site_engine_takes_its_carriers_time_filter(monkeypatch):
    asked = []
    carrier(monkeypatch, "startpage", [{"title": "tokio", "url": "https://b.org/t/1", "snippet": ""}], asked,
            PARAMS={"time": TIMES})
    hits, status = run("forum", config(SITE_ENGINES={"forum": ("startpage", ["b.org"])}), params={"time": "week"})
    assert asked == [("startpage", "site:b.org tokio", {"time": "week"})]
    assert status.ok and "not used" not in status.note


def test_an_empty_answer_says_why_and_is_not_cached(monkeypatch):
    asked = []
    carrier(monkeypatch, "duckduckgo", [], asked)
    cache = Cache()
    hits, status = run("duckduckgo", config(), cache=cache)
    assert hits == [] and status.ok and cache.puts == []
    assert status.note == ("no results, not cached: an empty answer may be a passing refusal, not proof that nothing "
                           "exists; retry later or ask another engine")


def test_an_engine_with_safe_search_gets_the_setting(monkeypatch):
    asked = []
    carrier(monkeypatch, "fakesafe", [{"title": "tokio", "url": "https://b.org/1", "snippet": ""}], asked,
            SAFE={"off": "0", "moderate": "1", "strict": "2"})
    carrier(monkeypatch, "fakeplain", [{"title": "tokio", "url": "https://b.org/1", "snippet": ""}], asked)
    cfg = config(SAFE_SEARCH="strict")
    run("fakesafe", cfg, params={"safe": "off"})
    run("fakeplain", cfg)
    assert asked == [("fakesafe", "tokio", {"safe": "strict"}), ("fakeplain", "tokio", None)]


def test_the_example_carries_the_new_keys(tmp_path):
    cfg, _, unknown = settings.load(tmp_path)
    assert not unknown
    assert cfg.SITE_GAP_S == 15.0 and cfg.ENGINE_GAPS == {"brave": 15.0} and cfg.SAFE_SEARCH == "moderate"
    assert cfg.MEMORY_CAP_MB == 4096 and cfg.CACHE_MAX_MB == 200
    assert cfg.PAGES_IN_FLIGHT == 8 and cfg.PDF_MAX_BYTES == 2_000_000_000
    assert cfg.SITE_ENGINES["gitee"] == ("startpage", ["gitee.com"])
    assert cfg.SITE_ENGINES["reddit"] == ("duckduckgo", ["reddit.com"])
    assert cfg.ENGINE_SETS["forums"]["*"] == ["reddit", "hackernews"]
    assert cfg.ENGINE_SETS["shopping"]["de"] == ["amazon", "ebay", "kleinanzeigen"]


class Resting(Breakers):
    def __init__(self, resting, reason="http 429"):
        super().__init__()
        self.resting, self.reason = resting, reason

    async def status(self, name):
        return (True, self.reason, 60) if name in self.resting else (False, "", 0)


def test_the_fallback_carriers_are_spaced_and_filtered_as_the_carrier(monkeypatch):
    asked = []
    hit = [{"title": "tokio", "url": "https://b.org/t/1", "snippet": ""}]
    carrier(monkeypatch, "startpage", hit, asked, PARAMS={"time": TIMES})
    carrier(monkeypatch, "duckduckgo", [], asked, PARAMS={"time": TIMES})
    carrier(monkeypatch, "bing", hit, asked)
    carrier(monkeypatch, "brave", hit, asked, PARAMS={"time": TIMES})
    breakers = Resting({"startpage"})
    hits, status = run("forum", config(SITE_ENGINES={"forum": ("startpage", ["b.org"])}), params={"time": "week"},
                       breakers=breakers)
    assert asked == [("duckduckgo", "site:b.org tokio", {"time": "week"}),
                     ("brave", "site:b.org tokio", {"time": "week"})]
    assert breakers.turns == [("duckduckgo site:", 15.0), ("brave site:", 15.0), ("brave searches", 15.0)]
    assert status.ok and [h.url for h in hits] == ["https://b.org/t/1"]
    assert "bing: cannot apply time=week" in status.note


def test_the_browser_path_judges_a_leave_page_by_its_target(monkeypatch):
    kept = {}

    async def browser_search(mod, http, breakers, cfg, query, lang, region, n, params, bucket, budget, keep, judge):
        kept.update({u: keep(u) for u in ("https://gitee.com/link?target=https%3A%2F%2Fnodejs.org%2F",
                                          "https://gitee.com/tokio/tokio")})
        return None, "browser: not tried"

    monkeypatch.setattr(engines_mod, "_browser_search", browser_search)
    carrier(monkeypatch, "startpage", [], [])
    run("gitee", config(SITE_ENGINES={"gitee": ("startpage", ["gitee.com"])}),
        breakers=Resting(set(engines_mod.FALLBACK_CARRIERS) | {"startpage"}, "blocked: captcha"))
    assert kept == {"https://gitee.com/link?target=https%3A%2F%2Fnodejs.org%2F": False,
                    "https://gitee.com/tokio/tokio": True}


def test_a_rendered_page_that_ignored_site_is_no_empty_answer():
    rendered = SimpleNamespace(html="<html>", source="", final_url="https://www.example.com/search")
    hits, problems = engines_mod.browser_hits(
        lambda html: [{"title": "tokio", "url": "https://elsewhere.net/x", "snippet": ""}], rendered, 5,
        lambda url: engines_mod._on_site(url, ["b.org"]))
    assert hits is None
    assert problems == ["rendered: 1 results, none on the sites: the engine ignored site:"]
