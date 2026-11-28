"""offline tests of engines/__init__.py and engines/common.py: the wrapper that
runs one engine, site engines and their carriers, the fallbacks, the browser path,
spacing, safe search and what the engines share.
run: uv run --frozen pytest -q tests/test_engines.py"""

import asyncio
import time
from contextlib import asynccontextmanager
from datetime import date
from types import SimpleNamespace

import pytest

from tests.helpers import JsonResp, MemCache, NullCache, OpenBreakers, PageResp, QuietBreakers, config, rendered, run
from weltsuche import browser, net, state
from weltsuche import engines as engines_mod
from weltsuche.engines import amazon, common
from weltsuche.engines.common import ParseError, settle

TIMES = ("day", "week", "month", "year")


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


def carrier(monkeypatch, name, hits, asked, **attrs):
    async def search(http, query, lang, region, n, params=None):
        asked.append((name, query, params))
        return hits

    monkeypatch.setitem(engines_mod.MODULES, name, SimpleNamespace(NAME=name, HOME="", search=search, **attrs))


def run_engine(name, cfg, query="tokio", params=None, breakers=None, cache=None):
    return asyncio.run(engines_mod.run(name, None, breakers or Breakers(), cache or NullCache(), cfg, query, "en", "us", 5,
                                       params))


def test_a_group_is_one_request_and_keeps_hits_on_any_of_its_sites(monkeypatch):
    asked = []
    carrier(monkeypatch, "startpage", [
        {"title": "tokio a", "url": "https://forum.a.org/t/1", "snippet": ""},
        {"title": "tokio b", "url": "https://b.org/t/2", "snippet": ""},
        {"title": "tokio c", "url": "https://c.org/t/3", "snippet": ""}], asked)
    cfg = config(SITE_ENGINES={"pair": ("startpage", ["a.org", "b.org"])})
    hits, status = run_engine("pair", cfg)
    assert asked == [("startpage", "site:a.org OR site:b.org tokio", None)]
    assert [h.url for h in hits] == ["https://forum.a.org/t/1", "https://b.org/t/2"]
    assert status.ok and status.count == 2


def test_a_leave_page_is_judged_by_its_target(monkeypatch):
    asked = []
    carrier(monkeypatch, "startpage", [
        {"title": "tokio node", "url": "https://gitee.com/link?target=https%3A%2F%2Fnodejs.org%2F", "snippet": ""},
        {"title": "tokio repo", "url": "https://gitee.com/tokio/tokio", "snippet": ""}], asked)
    hits, status = run_engine("gitee", config(SITE_ENGINES={"gitee": ("startpage", "gitee.com")}))
    assert [h.url for h in hits] == ["https://gitee.com/tokio/tokio"]


def test_a_carrier_that_ignores_site_hands_the_query_on(monkeypatch):
    asked = []
    carrier(monkeypatch, "startpage", [{"title": "tokio", "url": "https://elsewhere.net/x", "snippet": ""}], asked)
    carrier(monkeypatch, "duckduckgo", [{"title": "tokio", "url": "https://b.org/t/9", "snippet": ""}], asked)
    with pytest.raises(engines_mod.SiteIgnored, match="1 results, none on the sites: the engine ignored site:"):
        asyncio.run(engines_mod._site_search(engines_mod.MODULES["startpage"], ["b.org"], None, "tokio", "en", "us", 5))
    asked.clear()
    hits, status = run_engine("forum", config(SITE_ENGINES={"forum": ("startpage", ["b.org"])}))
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
    run_engine("forum", cfg, breakers=breakers)
    assert breakers.turns == [("startpage site:", 15.0)]
    breakers = Breakers()
    run_engine("brave", cfg, breakers=breakers)
    assert breakers.turns == [("brave searches", 15.0)]
    breakers = Breakers()
    run_engine("duckduckgo", cfg, breakers=breakers)
    assert breakers.turns == []
    breakers = Breakers()
    run_engine("duckduckgo", cfg, query="tokio site:b.org", breakers=breakers)
    assert breakers.turns == [("duckduckgo site:", 15.0)]


def test_a_site_engine_takes_its_carriers_time_filter(monkeypatch):
    asked = []
    carrier(monkeypatch, "startpage", [{"title": "tokio", "url": "https://b.org/t/1", "snippet": ""}], asked,
            PARAMS={"time": TIMES})
    hits, status = run_engine("forum", config(SITE_ENGINES={"forum": ("startpage", ["b.org"])}), params={"time": "week"})
    assert asked == [("startpage", "site:b.org tokio", {"time": "week"})]
    assert status.ok and "not used" not in status.note


def test_an_empty_answer_says_why_and_is_not_cached(monkeypatch):
    asked = []
    carrier(monkeypatch, "duckduckgo", [], asked)
    cache = NullCache()
    hits, status = run_engine("duckduckgo", config(), cache=cache)
    assert hits == [] and status.ok and cache.puts == []
    assert status.note == ("no results, not cached: an empty answer may be a passing refusal, not proof that nothing "
                           "exists; retry later or ask another engine")


def test_an_engine_with_safe_search_gets_the_setting(monkeypatch):
    asked = []
    carrier(monkeypatch, "fakesafe", [{"title": "tokio", "url": "https://b.org/1", "snippet": ""}], asked,
            SAFE={"off": "0", "moderate": "1", "strict": "2"})
    carrier(monkeypatch, "fakeplain", [{"title": "tokio", "url": "https://b.org/1", "snippet": ""}], asked)
    cfg = config(SAFE_SEARCH="strict")
    run_engine("fakesafe", cfg, params={"safe": "off"})
    run_engine("fakeplain", cfg)
    assert asked == [("fakesafe", "tokio", {"safe": "strict"}), ("fakeplain", "tokio", None)]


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
    hits, status = run_engine("forum", config(SITE_ENGINES={"forum": ("startpage", ["b.org"])}), params={"time": "week"},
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
    run_engine("gitee", config(SITE_ENGINES={"gitee": ("startpage", ["gitee.com"])}),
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


def test_loose_matches_of_a_shop_are_weak_matches_not_distrust(monkeypatch):
    nearest = [{"title": "ZzzQuil Schlaf-Gummies", "url": "https://shop.example/p/1", "snippet": ""}]
    carrier(monkeypatch, "loose", nearest, [], LOOSE_MATCHES=True)
    carrier(monkeypatch, "strict", nearest, [])
    cache = NullCache()
    hits, status = run_engine("loose", config(), query="qxzqwvlkjh zzyq", cache=cache)
    # an answer that found nothing, as an empty one: ok, and not cached
    assert (hits, status.ok, status.count, cache.puts) == ([], True, 0, [])
    assert status.note == ("weak matches: 1 results, none mentions the query; the engine answered with its nearest "
                           "matches, which are left out")
    _, status = run_engine("strict", config(), query="qxzqwvlkjh zzyq")
    assert not status.ok
    assert status.note == "decoy: 1 results, none mentions the query; engine is not trusting this client"


def test_an_api_that_matches_through_fields_it_does_not_show_is_no_decoy(monkeypatch):
    # pubchem resolves "paracetamol" to its record titled Acetaminophen
    record = [{"title": "Acetaminophen", "url": "https://pubchem.ncbi.nlm.nih.gov/compound/1983",
               "snippet": "N-(4-hydroxyphenyl)acetamide"}]
    carrier(monkeypatch, "hiddenapi", record, [], HIDDEN_MATCHES=True)
    hits, status = run_engine("hiddenapi", config(), query="paracetamol")
    assert status.ok and status.note == "" and [h.url for h in hits] == ["https://pubchem.ncbi.nlm.nih.gov/compound/1983"]


# -- the engines' browser fallback -------------------------------------------------------

def test_block_rest():
    assert engines_mod.block_rest("blocked: challenge page from https://yandex.ru/ (challenge redirect)")
    assert engines_mod.block_rest("resting 3500s: blocked: chrome: challenge page; safari: http 403")
    # older reasons, before the "blocked: " prefix
    assert engines_mod.block_rest("challenge page from https://x/ (captcha)")
    assert engines_mod.block_rest("startpage captcha at https://www.startpage.com/sp/captcha")
    assert not engines_mod.block_rest("http 429 from https://search.brave.com/search")
    assert not engines_mod.block_rest("http 503 from https://x/")
    assert not engines_mod.block_rest("redirect loop")
    assert not engines_mod.block_rest("ConnectTimeout: timed out")
    assert not engines_mod.block_rest("")


def test_browser_parser_fills_base_and_leaves_defaults():
    def shop_parse(html, base="https://www.amazon.com/"):
        return [{"title": "t", "url": f"{base}dp/1", "snippet": ""}]

    def needs_more(html, region):
        return []

    def with_default(html, target=".link"):
        return [{"title": target, "url": "https://x.org/", "snippet": ""}]

    p = engines_mod.browser_parser(SimpleNamespace(parse=shop_parse), "https://www.amazon.de/s?k=x")
    assert p("")[0]["url"] == "https://www.amazon.de/dp/1"
    assert engines_mod.browser_parser(SimpleNamespace(parse=needs_more), "https://e.org/") is None
    assert engines_mod.browser_parser(SimpleNamespace(parse=with_default), "https://e.org/")("")[0]["title"] == ".link"
    assert engines_mod.browser_parser(SimpleNamespace(), "https://e.org/") is None


def test_browser_hits_falls_back_to_the_served_html_and_drops_ads():
    def parse(html):
        if "rewritten" in html:
            raise ParseError("no div.snippet on a full page")
        return [{"title": "ad", "url": "https://yabs.yandex.ru/count/abc", "snippet": "q"},
                {"title": "hit", "url": "/go/v1/token", "snippet": "q"},
                {"title": "off", "url": "https://other.org/x", "snippet": "q"}]

    r = rendered(final_url="https://search.brave.com/search?q=q", html="rewritten dom", source="served html")
    hits, problems = engines_mod.browser_hits(parse, r, 10)
    assert [h.url for h in hits] == ["https://search.brave.com/go/v1/token", "https://other.org/x"]
    assert problems and problems[0].startswith("rendered:")
    hits, _ = engines_mod.browser_hits(parse, r, 10, keep=lambda u: "brave.com" in u)
    assert [h.url for h in hits] == ["https://search.brave.com/go/v1/token"]
    # neither version parses: None, with both reasons
    hits, problems = engines_mod.browser_hits(parse, rendered(html="rewritten", source="rewritten too"), 10)
    assert hits is None and len(problems) == 2
    # a page that says "no results": an empty answer, not a failure
    hits, _ = engines_mod.browser_hits(lambda html: [], rendered(html="<p>nothing</p>"), 10)
    assert hits == []


class _Breakers:
    def __init__(self, open_=None):
        self.open_ = dict(open_ or {})
        self.opened = []

    async def status(self, name):
        return (True, self.open_[name], 900) if name in self.open_ else (False, "", 0)

    async def reserve(self, name, gap, limit=None):
        return 0.0

    async def open(self, name, seconds, reason):
        self.opened.append((name, reason))
        if seconds:
            self.open_[name] = reason


class _Http:
    def __init__(self):
        self.slots = []

    @asynccontextmanager
    async def _slot(self, bucket, gap=None):
        self.slots.append((bucket, gap))
        yield


def _engine(monkeypatch, *, search_error=None, fallback_domain=None, render=None):
    """a fake web engine 'fake' whose own search fails with `search_error`,
    with a browser_url, and the browser module stubbed."""
    calls = {"render": [], "fallback": []}

    async def search(http, query, lang, region, n):
        raise search_error

    mod = SimpleNamespace(NAME="fake", HOME="https://fake.org/", search=search,
                          browser_url=lambda q, lang, region, params: f"https://fake.org/s?q={q}",
                          parse=lambda html: [{"title": "tokio runtime", "url": "https://hit.org/1", "snippet": ""}])
    if fallback_domain:
        mod.fallback_domain = lambda region: fallback_domain
    monkeypatch.setitem(engines_mod.MODULES, "fake", mod)

    async def fake_render(rt, url, lang=None, **kw):
        calls["render"].append((url, kw))
        if render is not None:
            return render(url)
        return rendered(url=url, final_url=url, html="<html>results</html>")

    async def fake_fallback(m, http, breakers, cfg, query, lang, region, n, end=None):
        calls["fallback"].append(query)
        return None, "", ["duckduckgo: no fake.org hits"]

    monkeypatch.setattr(browser, "render", fake_render)
    monkeypatch.setattr(browser, "running", lambda: True)
    monkeypatch.setattr(engines_mod, "_fallback", fake_fallback)
    return calls


def _run(breakers, cache, cfg=None, query="tokio runtime", http=None):
    return asyncio.run(engines_mod.run("fake", http or _Http(), breakers, cache, cfg or config(), query, "en", "us", 5))


def test_blocked_engine_is_read_through_the_browser(monkeypatch):
    calls = _engine(monkeypatch, search_error=net.Blocked("challenge page from https://fake.org/ (captcha)"))
    breakers, cache, http = _Breakers(), NullCache(), _Http()
    hits, status = _run(breakers, cache, http=http)
    assert status.ok and [h.url for h in hits] == ["https://hit.org/1"]
    assert status.note.startswith("own client blocked; read through a real browser")
    assert calls["render"][0][0] == "https://fake.org/s?q=tokio runtime"
    # bounded inside the engine deadline, spaced in its own bucket, cached
    assert calls["render"][0][1]["budget_s"] <= engines_mod.BROWSER_MAX_S
    assert http.slots == [("browser:fake", None)] and len(cache.puts) == 1
    # the block itself is recorded as one
    assert breakers.opened[0][0] == "fake" and breakers.opened[0][1].startswith("blocked: ")
    assert not calls["fallback"]


def test_resting_after_a_block_tries_the_browser_but_a_rate_limit_does_not(monkeypatch):
    calls = _engine(monkeypatch, search_error=AssertionError("not asked while resting"))
    hits, status = _run(_Breakers({"fake": "blocked: challenge page"}), NullCache())
    assert status.ok and calls["render"]
    calls["render"].clear()
    hits, status = _run(_Breakers({"fake": "http 429 from https://fake.org/"}), NullCache())
    assert not status.ok and not calls["render"] and "resting" in status.note


def test_browser_failure_then_site_fallback_in_order(monkeypatch):
    def walled(url):
        return rendered(url=url, final_url="https://fake.org/showcaptcha", wall="challenge redirect")

    calls = _engine(monkeypatch, search_error=net.Blocked("http 403"), fallback_domain="fake.org", render=walled)
    breakers = _Breakers()
    hits, status = _run(breakers, NullCache())
    assert not status.ok and calls["render"] and calls["fallback"] == ["tokio runtime"]
    # what each step said, in order: the block, the browser, the site: fallback
    note = status.note
    assert note.index("blocked under every browser profile") < note.index("browser: still a wall") < note.index("fallback:")
    # the browser's own turn rests now, apart from the engine's
    assert ("browser:fake", "blocked: the browser met challenge redirect") in breakers.opened


def test_browser_not_tried_without_time_left(monkeypatch):
    calls = _engine(monkeypatch, search_error=net.Blocked("http 403"))
    hits, status = _run(_Breakers(), NullCache(), cfg=config(SEARCH_ENGINE_DEADLINE_S=10))
    assert not status.ok and not calls["render"] and "browser: not tried" in status.note


def test_a_bug_in_the_browser_path_is_a_note_not_a_crash(monkeypatch):
    calls = _engine(monkeypatch, search_error=net.Blocked("http 403"))

    def broken(q, lang, region, params):
        raise KeyError("region table")

    engines_mod.MODULES["fake"].browser_url = broken
    hits, status = _run(_Breakers(), NullCache())
    assert not status.ok and "browser: internal error" in status.note and calls["fallback"]


def test_browser_decoy_is_not_an_answer(monkeypatch):
    _engine(monkeypatch, search_error=net.Blocked("http 403"))
    hits, status = _run(_Breakers(), NullCache(), query="something else entirely")
    assert not status.ok and "browser: decoy" in status.note


def test_site_engine_browser_fallback_uses_the_carrier_with_site(monkeypatch):
    calls = _engine(monkeypatch, search_error=net.Blocked("http 403"))

    def on_and_off_site(url):
        return rendered(url=url, final_url=url, html="<html>x</html>")

    mod = engines_mod.MODULES["fake"]
    mod.parse = lambda html: [{"title": "tokio runtime", "url": "https://www.reddit.com/r/rust/1", "snippet": ""},
                              {"title": "tokio runtime", "url": "https://hit.org/1", "snippet": ""}]
    cfg = config(SITE_ENGINES={"fakesite": ("fake", "reddit.com")})
    hits, status = asyncio.run(engines_mod.run("fakesite", _Http(), _Breakers(), NullCache(), cfg, "tokio runtime",
                                               "en", "us", 5))
    assert status.ok and [h.url for h in hits] == ["https://www.reddit.com/r/rust/1"]
    assert calls["render"][0][0] == "https://fake.org/s?q=site:reddit.com tokio runtime"


def test_a_browser_run_names_the_filters_it_did_not_send_and_keeps_a_renders_bound(monkeypatch):
    seen = []

    async def browser_search(mod, http, breakers, cfg, query, lang, region, n, params, bucket, budget, *rest):
        seen.append((params, bucket, budget))
        return [], ""

    monkeypatch.setattr(engines_mod, "_browser_search", browser_search)
    hits, status = run(engines_mod.browser_run("yahoo", None, None, config(), "tokio runtime", "en", "us", 5,
                                               {"time": "year", "price_max": 5}, 500))
    assert seen == [({"safe": "moderate"}, "browser:yahoo", engines_mod.BROWSER_MAX_S)]
    assert status.note == ("the rendered page says it found nothing; not used by this engine: price_max; not applied "
                           "by this engine, which has no such filter: time=year")


def test_every_browser_url_builds(monkeypatch):
    for name in ("yandex", "baidu", "startpage", "brave", "bing", "duckduckgo", "yahoo", "so360"):
        mod = engines_mod.MODULES[name]
        url = mod.browser_url("rust async", "en", "us", None)
        assert url.startswith("https://") and "rust" in url, name
        assert engines_mod.browser_parser(mod, url) is not None, name
    assert "with_date=w" in engines_mod.MODULES["startpage"].browser_url("x", "de", "de", {"time": "week"})
    assert "tf=pd" in engines_mod.MODULES["brave"].browser_url("x", "en", "", {"time": "day"})
    assert "df=m" in engines_mod.MODULES["duckduckgo"].browser_url("x", "en", "us", {"time": "month"})
    assert engines_mod.MODULES["yandex"].browser_url("x", "ru", "ru", None).startswith("https://yandex.ru/search/?")


# -- carriers, time notes, relevance -----------------------------------------------------

def test_a_site_engine_whose_carrier_rests_goes_through_the_other_carriers(monkeypatch):
    async def bing(http, query, lang, region, n):
        assert query == "site:reddit.com framework laptop 16 worth it"
        return [{"title": "Framework 16 worth it?", "url": "https://www.reddit.com/r/framework/comments/1/", "snippet": ""},
                {"title": "off site", "url": "https://example.org/x", "snippet": ""}]

    monkeypatch.setitem(engines_mod.MODULES, "bing", SimpleNamespace(NAME="bing", search=bing))
    cfg = config(SITE_ENGINES={"reddit": ("duckduckgo", "reddit.com")})
    breakers = OpenBreakers({"duckduckgo": "http 202 (anomaly page) from https://html.duckduckgo.com/html/"})
    hits, status = run(engines_mod.run("reddit", None, breakers, NullCache(), cfg, "framework laptop 16 worth it", "en", "us", 5))
    assert status.ok and [h.url for h in hits] == ["https://www.reddit.com/r/framework/comments/1/"]
    assert "its carrier duckduckgo did not answer" in status.note and "bing with site:reddit.com" in status.note


def test_fallback_hits_lose_their_tracking_query_and_come_once(monkeypatch):
    async def ddg(http, query, lang, region, n):
        return [{"title": "a", "url": "https://www.ebay.de/itm/146579186800?_skw=thinkpad&hash=item1"},
                {"title": "b", "url": "https://www.ebay.de/itm/146579186800?itmmeta=01&itmprp=x"},
                {"title": "c", "url": "https://www.ebay.de/itm/146579186801"}]

    monkeypatch.setitem(engines_mod.MODULES, "duckduckgo", SimpleNamespace(NAME="duckduckgo", search=ddg))
    hits, how, tried = run(engines_mod._fallback(engines_mod.MODULES["ebay"], None, OpenBreakers(), config(), "thinkpad",
                                                 "de", "de", 5))
    assert [h.url for h in hits] == ["https://www.ebay.de/itm/146579186800", "https://www.ebay.de/itm/146579186801"]


def test_yahoo_names_a_year_it_cannot_apply(monkeypatch):
    asked = []

    async def search(http, query, lang, region, n, params=None):
        asked.append(params)
        return [{"title": "rust async book", "url": "https://rust-lang.github.io/async-book/", "snippet": ""}]

    monkeypatch.setattr(engines_mod.MODULES["yahoo"], "search", search)
    hits, status = run(engines_mod.run("yahoo", None, OpenBreakers(), NullCache(), config(), "rust async", "en", "us", 5,
                                       {"time": "year"}))
    # yahoo takes SAFE_SEARCH since the port; the year still never goes out
    assert asked == [{"safe": "moderate"}] and "not applied by this engine, which has no such filter: time=year" in status.note


def test_bing_names_every_time_it_cannot_apply(monkeypatch):
    asked = []

    async def search(http, query, lang, region, n, params=None):
        asked.append(params)
        return [{"title": "rust async book", "url": "https://rust-lang.github.io/async-book/", "snippet": ""}]

    monkeypatch.setattr(engines_mod.MODULES["bing"], "search", search)
    for t in ("day", "week", "month", "year"):
        hits, status = run(engines_mod.run("bing", None, OpenBreakers(), NullCache(), config(), "rust async", "en", "us", 5,
                                           {"time": t}))
        assert f"not applied by this engine, which has no such filter: time={t}" in status.note
    assert all("time" not in (p or {}) for p in asked) and len(asked) == 4


def test_bing_news_names_a_year_it_cannot_apply(monkeypatch):
    asked = []

    async def search(http, query, lang, region, n, params=None):
        asked.append(params)
        return [{"title": "rust async news", "url": "https://news.example.com/rust-async", "snippet": ""}]

    monkeypatch.setattr(engines_mod.MODULES["bing_news"], "search", search)
    hits, status = run(engines_mod.run("bing_news", None, OpenBreakers(), NullCache(), config(), "rust async", "en", "us",
                                       5, {"time": "year"}))
    assert "time" not in (asked[0] or {})
    assert "not applied by this engine, which has no such filter: time=year" in status.note


def test_ncbi_gene_rests_while_pubmed_rests(monkeypatch):
    async def search(http, query, lang, region, n, params=None):
        raise AssertionError("asked while pubmed rests")

    monkeypatch.setattr(engines_mod.MODULES["ncbi_gene"], "search", search)
    _, status = run(engines_mod.run("ncbi_gene", None, OpenBreakers({"pubmed": "http 429 from https://eutils.example/"}),
                                    NullCache(), config(), "FGFR3", "en", "us", 5))
    assert not status.ok and status.note == "resting 500s: http 429 from https://eutils.example/"


def test_a_refused_plain_query_is_drift_not_the_query(monkeypatch):
    async def search(http, query, lang, region, n):
        raise net.Rejected("http 400 from https://habr.com/kek/v2/articles/")

    monkeypatch.setitem(engines_mod.MODULES, "fake", SimpleNamespace(NAME="fake", HOME="", search=search))
    _, status = run(engines_mod.run("fake", None, OpenBreakers(), NullCache(), config(), "асинхронный rust", "ru", "ru", 5))
    assert "interface has likely changed" in status.note
    _, status = run(engines_mod.run("fake", None, OpenBreakers(), NullCache(), config(), "rust site:habr.com", "ru", "ru", 5))
    assert "rephrase" in status.note


def test_notes_are_cut_at_a_clause():
    note = ("blocked under every browser profile, resting 3600s: amazon aws waf javascript challenge (the store "
            "wants a browser that runs its script) from https://www.amazon.de/s; fetch with route='browser' reads it")
    cut = engines_mod.clip(note, 160)
    assert len(cut) <= 162 and cut.endswith(" …") and not cut.endswith("fetch …")
    assert engines_mod.clip("short", 160) == "short"
    long_url = "https://yandex.ru/showcaptcha?" + "x" * 1300
    assert net.brief_url(long_url) == "https://yandex.ru/showcaptcha"


def test_relevance_is_judged_on_the_users_words():
    tokens = common.query_tokens("framework 16 laptop review (site:reddit.com OR site:notebookcheck.net) -site:pinterest.com")
    assert tokens == {"framework", "laptop", "review"}
    assert common.query_tokens('intitle:"beancount importer" filetype:pdf') == {"beancount", "importer"}
    decoy = [common.Hit(title="Play Plain Game - Free Daily Guessing Game", url="https://plaingame.app/", snippet="")]
    assert not common.looks_relevant("plain text accounting beancount importer", decoy)
    real = [common.Hit(title="beancount importer for plain text accounting", url="https://github.com/x/y", snippet="")]
    assert common.looks_relevant("plain text accounting beancount importer", real)
    # a query of one or two words still needs one of them
    assert common.looks_relevant("beancount", real)


# -- an engine's queue turns and fallback carriers stay within the run -------------------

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


def test_an_engine_gap_spaces_each_store_of_a_per_store_breaker(monkeypatch):
    carrier(monkeypatch, "amazon", [{"title": "tokio", "url": "https://www.amazon.com/dp/B0TEST", "snippet": ""}], [],
            breaker_for=amazon.breaker_for)
    breakers = Breakers()
    run_engine("amazon", config(ENGINE_GAPS={"amazon": 20.0}), breakers=breakers)
    assert breakers.turns == [("amazon:amazon.com searches", 20.0)]


def test_the_fallback_asks_no_carrier_past_the_run(monkeypatch):
    class Breakers:
        async def status(self, name):
            raise AssertionError("a carrier was looked at past the run's end")

    shop = SimpleNamespace(fallback_domain=lambda region: "shop.example.com")
    hits, how, tried = run(engines_mod._fallback(shop, None, Breakers(), config(), "q", "en", "us", 5,
                                                 time.monotonic() - 1))
    assert (hits, how, tried) == (None, "", ["duckduckgo and after: not asked, nothing was left of "
                                             "SEARCH_ENGINE_DEADLINE_S"])


# -- api answers of the wrong shape ------------------------------------------------------

def test_json_of_the_wrong_type_is_drift_not_a_weltsuche_bug():
    with pytest.raises(common.ParseError) as e:
        common.decode_json(JsonResp([1, 2]))
    assert str(e.value) == "answered http 200 with a json list, not the dict its api gives"
    with pytest.raises(common.ParseError):
        common.decode_json(JsonResp(None))
    assert common.decode_json(JsonResp([1]), expect=list) == [1]


# -- shop fallback -----------------------------------------------------------------------

class _SetBreakers:
    def __init__(self, open_=()):
        self.open_ = set(open_)
        self.opened = []

    async def status(self, name):
        return (name in self.open_, "test", 60) if name in self.open_ else (False, "", 0)

    async def reserve(self, name, gap, limit=None):
        return 0.0

    async def open(self, name, seconds, reason):
        self.opened.append(name)
        self.open_.add(name)


def test_shop_fallback_keeps_product_pages(monkeypatch):
    calls = []

    async def ddg_search(http, query, lang, region, n):
        calls.append(query)
        return [{"title": "ThinkPad", "url": "https://www.amazon.de/dp/B0TEST", "snippet": "t14"},
                {"title": "Help", "url": "https://www.amazon.de/gp/help/x", "snippet": "t14"}]

    monkeypatch.setitem(engines_mod.MODULES, "duckduckgo", SimpleNamespace(NAME="duckduckgo", search=ddg_search))
    hits, how, tried = asyncio.run(engines_mod._fallback(engines_mod.MODULES["amazon"], None, _SetBreakers(),
                                                         config(), "thinkpad t14", "de", "de", 5))
    assert [h.url for h in hits] == ["https://www.amazon.de/dp/B0TEST"]
    assert calls == ["site:amazon.de thinkpad t14"] and "duckduckgo" in how


def test_shop_fallback_skips_resting_carriers(monkeypatch):
    async def none(http, query, lang, region, n):
        return []

    for c in engines_mod.FALLBACK_CARRIERS:
        monkeypatch.setitem(engines_mod.MODULES, c, SimpleNamespace(NAME=c, search=none))
    hits, how, tried = asyncio.run(engines_mod._fallback(engines_mod.MODULES["ebay"], None, _SetBreakers(["duckduckgo"]),
                                                         config(), "x", "de", "de", 5))
    assert hits is None
    assert tried[0].startswith("duckduckgo resting") and all("no ebay.de hits" in t for t in tried[1:])


# -- common ------------------------------------------------------------------------------

def test_word_count_since_date_and_url_noise():
    assert common.word_count("如何在家里种植番茄") == 4
    assert common.word_count("rust async runtime") == 3
    assert common.since_date("month", today=date(2026, 3, 31)) == date(2026, 2, 28)
    assert common.since_date("week", today=date(2026, 11, 24)) == date(2026, 11, 17)
    (hit,) = common.clean_hits([{"title": "t", "url": "https://e.org/a\nb c", "snippet": ""}], 5)
    assert hit.url == "https://e.org/a%0Ab%20c"


def test_url_noise_covers_unicode_line_breaks():
    (hit,) = common.clean_hits([{"title": "t", "url": "https://e.org/a\u2028b\x85c\xa0d", "snippet": ""}], 5)
    assert hit.url == "https://e.org/a%E2%80%A8b%C2%85c%C2%A0d"
    assert hit.url.splitlines() == [hit.url]


def test_rss_dates_are_written_in_utc():
    # a feed's own offset: 10:00 +0900 was shown as 10:00 UTC
    assert common.rss_date("Wed, 26 Nov 2026 10:00:00 +0900") == "2026-11-26 01:00 UTC"
    assert common.rss_date("Wed, 26 Nov 2026 10:00:00 GMT") == "2026-11-26 10:00 UTC"
    # -0000 is utc with no offset known, a naive datetime: kept as it is
    assert common.rss_date("Wed, 26 Nov 2026 10:00:00 -0000") == "2026-11-26 10:00 UTC"
    assert common.rss_date(" yesterday ") == "yesterday"
    # past the year 9999 in utc: astimezone raised OverflowError, and the feed
    # failed as a weltsuche bug
    assert common.rss_date("Fri, 31 Dec 9999 23:00:00 -0900") == "Fri, 31 Dec 9999 23:00:00 -0900"


def test_one_hit_of_another_shape_is_left_out_not_the_answer():
    raw = [{"title": f"t{i}", "url": f"https://e.org/{i}", "snippet": ""} for i in range(9)]
    hits = common.clean_hits(raw + [{"title": 1984, "url": "https://e.org/x", "snippet": ""}], 10)
    assert [h.url for h in hits] == [f"https://e.org/{i}" for i in range(9)]
    # with none left, it is drift
    with pytest.raises(ParseError, match=r"1 hits parsed, none usable \(a hit's title is a json int, not a string\)"):
        common.clean_hits([{"title": 1984, "url": "https://e.org/x", "snippet": ""}], 10)


def test_an_entry_of_another_shape_is_left_out_of_an_api_answer():
    def to_hit(entry):
        if entry.get("skip"):
            return None
        return {"title": entry["title"], "url": "https://e.org/" + entry["title"], "snippet": ""}

    assert common.hits_of("fake", [{"title": "a"}, None, {"title": 5}, {"skip": True}], to_hit) == [
        {"title": "a", "url": "https://e.org/a", "snippet": ""}]
    # entries an engine leaves out on purpose are no drift; entries of
    # another shape with nothing left are
    assert common.hits_of("fake", [{"skip": True}], to_hit) == []
    with pytest.raises(ParseError, match="another shape than its api documents"):
        common.hits_of("fake", [None, {"skip": True}], to_hit)


# -- excerpts ----------------------------------------------------------------------------

def test_an_engine_page_its_parser_cannot_read_comes_back_as_raw(monkeypatch):
    page = "<html><body><div class='new-layout'><p>Ten results for tokio, in a new layout</p></div></body></html>"

    def parse(html):
        raise ParseError("no div.r on a full page")

    async def fake_search(http, query, lang, region, n, params=None):
        return settle(PageResp(body=page, url="https://fake.org/s?q=tokio"), parse, query)

    monkeypatch.setitem(engines_mod.MODULES, "fakeparse", SimpleNamespace(NAME="fakeparse", HOME="", search=fake_search))
    hits, status = asyncio.run(engines_mod.run("fakeparse", None, QuietBreakers(), MemCache(), config(), "tokio", "en", "us", 5))
    assert hits == [] and not status.ok
    assert status.note == "parser found nothing usable on a full page, markup may have changed: no div.r on a full page"
    assert status.raw == "Ten results for tokio, in a new layout"


def test_an_onion_engines_page_its_parser_cannot_read_is_never_shown(monkeypatch):
    # the page passed neither the abuse list nor the csam filter
    page = "<html><body><p>results see http://" + "a" * 56 + ".onion/ and its mirrors</p></body></html>"

    def parse(html):
        raise ParseError("no li.result on a full page")

    async def fake_search(http, query, lang, region, n, params=None):
        return settle(PageResp(body=page, url="http://" + "b" * 56 + ".onion/search/"), parse, query)

    monkeypatch.setitem(engines_mod.MODULES, "fakeonion", SimpleNamespace(NAME="fakeonion", HOME="", ONION=True,
                                                                          search=fake_search))
    hits, status = asyncio.run(engines_mod.run("fakeonion", None, QuietBreakers(), MemCache(), config(), "tokio", "en",
                                               "us", 5))
    assert (hits, status.ok, status.raw) == ([], False, "")
    assert status.note == "parser found nothing usable on a full page, markup may have changed: no li.result on a full page"


# -- profile rotation on an engine's wall ------------------------------------------------

def test_engines_run_turns_the_rotation_on(monkeypatch):
    seen = []

    async def fake_search(http, query, lang, region, n, params=None):
        seen.append(net.ROTATE_ON_WALL.get())
        return [{"title": "tokio", "url": "https://tokio.rs/", "snippet": ""}]

    # read inside the coroutine: asyncio.run runs it in a copy of this
    # context, and a value the run left set would not show out here
    async def after_run():
        await engines_mod.run("fakewall", None, QuietBreakers(), MemCache(), config(), "tokio", "en", "us", 5)
        return net.ROTATE_ON_WALL.get()

    monkeypatch.setitem(engines_mod.MODULES, "fakewall", SimpleNamespace(NAME="fakewall", HOME="", search=fake_search))
    assert asyncio.run(after_run()) is False and seen == [True]
