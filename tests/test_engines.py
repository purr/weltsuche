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


def test_torrent_and_onion_engines_answer_off_until_switched_on(monkeypatch):
    asked = []
    for name in ("apibay", "ahmia", "duckduckgo"):
        carrier(monkeypatch, name, [{"title": "tokio", "url": "https://example.com/t", "snippet": ""}], asked,
                ONION=name == "ahmia")
    for name in ("apibay", "ahmia"):
        hits, status = run_engine(name, config())
        assert hits == [] and status.note.startswith("off: torrent and onion search is switched off"), name
    assert asked == []
    assert run_engine("duckduckgo", config())[1].ok
    assert run_engine("apibay", config(TORRENTS_AND_ONION=True))[1].ok
    # the model is not offered the sets that would only answer "off", and engines_status says why
    assert {"torrents", "onion"} & set(engines_mod.offered_sets(config())) == set()
    assert {"torrents", "onion", "code"} <= set(engines_mod.offered_sets(config(TORRENTS_AND_ONION=True)))
    assert engines_mod.left_out(config())["knaben"].startswith("off: ")
    assert "knaben" not in engines_mod.left_out(config(TORRENTS_AND_ONION=True))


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


def paced(floor):
    """the turns of an engine whose searches go `floor` seconds apart before
    any strike, as the example config paces them."""
    return state.Pacing(floor, 300.0, 10, 100)


def test_site_queries_and_every_search_take_their_own_turns(monkeypatch):
    asked = []
    hit = [{"title": "tokio", "url": "https://b.org/t/1", "snippet": ""}]
    for name in ("startpage", "brave", "duckduckgo"):
        carrier(monkeypatch, name, hit, asked)
    cfg = config(SITE_ENGINES={"forum": ("startpage", ["b.org"])})

    breakers = Breakers()
    run_engine("forum", cfg, breakers=breakers)
    assert breakers.turns == [("startpage site:", 15.0), ("startpage searches", paced(5.0))]
    breakers = Breakers()
    run_engine("brave", cfg, breakers=breakers)
    assert breakers.turns == [("brave searches", paced(15.0))]
    breakers = Breakers()
    run_engine("duckduckgo", cfg, breakers=breakers)
    assert breakers.turns == [("duckduckgo searches", paced(5.0))]
    breakers = Breakers()
    run_engine("duckduckgo", cfg, query="tokio site:b.org", breakers=breakers)
    assert breakers.turns == [("duckduckgo site:", 15.0), ("duckduckgo searches", paced(5.0))]


def test_an_engines_own_gap_is_its_floor_and_github_is_left_to_its_quota():
    cfg = config()
    assert engines_mod._pacing(cfg, engines_mod.MODULES["yandex"], "yandex", "yandex") == paced(20.0)
    assert engines_mod._pacing(cfg, engines_mod.MODULES["clinpgx"], "clinpgx", "clinpgx") == paced(0.5)
    # ENGINE_GAPS only ever widens the floor
    assert engines_mod._pacing(config(ENGINE_GAPS={"duckduckgo": 2.0}), engines_mod.MODULES["duckduckgo"],
                               "duckduckgo", "duckduckgo") == paced(5.0)
    assert engines_mod._pacing(cfg, engines_mod.MODULES["github"], "github", "github") is None
    breakers = Breakers()
    run(engines_mod._spaced(breakers, config(ENGINE_GAPS={"github": 4.0}), engines_mod.MODULES["github"], "github",
                            False, time.monotonic() + 60, "github"))
    assert breakers.turns == [("github searches", 4.0)]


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
    carrier(monkeypatch, "google", [], asked, PARAMS={"time": TIMES})
    carrier(monkeypatch, "duckduckgo", [], asked, PARAMS={"time": TIMES})
    carrier(monkeypatch, "yahoo", hit, asked)
    carrier(monkeypatch, "brave", hit, asked, PARAMS={"time": TIMES})
    breakers = Resting({"startpage"})
    hits, status = run_engine("forum", config(SITE_ENGINES={"forum": ("startpage", ["b.org"])}), params={"time": "week"},
                       breakers=breakers)
    assert asked == [("google", "site:b.org tokio", {"time": "week"}),
                     ("duckduckgo", "site:b.org tokio", {"time": "week"}),
                     ("brave", "site:b.org tokio", {"time": "week"})]
    assert breakers.turns == [("google site:", 15.0), ("google searches", paced(5.0)),
                              ("duckduckgo site:", 15.0), ("duckduckgo searches", paced(5.0)), ("brave site:", 15.0),
                              ("brave searches", paced(15.0))]
    assert status.ok and [h.url for h in hits] == ["https://b.org/t/1"]
    assert "yahoo: cannot apply time=week" in status.note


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
    # a module that hands its pages to settle reads results pages
    carrier(monkeypatch, "strict", nearest, [], settle=settle)
    cache = NullCache()
    hits, status = run_engine("loose", config(), query="qxzqwvlkjh zzyq", cache=cache)
    # an answer that found nothing, as an empty one: ok, and not cached
    assert (hits, status.ok, status.count, cache.puts) == ([], True, 0, [])
    assert status.note == ("weak matches: 1 results, none mentions the query; the engine answered with its nearest "
                           "matches, which are left out")
    _, status = run_engine("strict", config(), query="qxzqwvlkjh zzyq")
    assert not status.ok
    assert status.note == "decoy: 1 results, none mentions the query; engine is not trusting this client"


@pytest.mark.parametrize("name, ok, note", [
    # inspire answered "zero density estimate Riemann zeta function" with two papers that named
    # none of its words, and the note said inspire distrusted this client (2026-11-28)
    ("inspire", True, "off topic: 1 results, none mentions the query; left out"),
    ("bing", False, "decoy: 1 results, none mentions the query; engine is not trusting this client")])
def test_an_apis_answer_off_the_query_is_off_topic_and_only_a_results_page_is_a_decoy(monkeypatch, name, ok, note):
    async def off_topic(http, query, lang, region, n, params=None):
        return [{"title": "Spin ice and magnetic monopoles", "url": "https://example.org/literature/1", "snippet": ""}]

    monkeypatch.setattr(engines_mod.MODULES[name], "search", off_topic)
    cache = NullCache()
    # Breakers fails the test when a breaker opens: neither answer rests the engine
    hits, status = run_engine(name, config(), query="zero density estimate Riemann zeta function", cache=cache)
    assert (hits, status.ok, status.count, status.note, cache.puts) == ([], ok, 0, note, [])


def test_an_api_that_matches_through_fields_it_does_not_show_is_no_decoy(monkeypatch):
    # pubchem resolves "paracetamol" to its record titled Acetaminophen
    record = [{"title": "Acetaminophen", "url": "https://pubchem.ncbi.nlm.nih.gov/compound/1983",
               "snippet": "N-(4-hydroxyphenyl)acetamide"}]
    carrier(monkeypatch, "hiddenapi", record, [], HIDDEN_MATCHES=True)
    hits, status = run_engine("hiddenapi", config(), query="paracetamol")
    assert status.ok and status.note == "" and [h.url for h in hits] == ["https://pubchem.ncbi.nlm.nih.gov/compound/1983"]


@pytest.mark.parametrize("name", ["bailii", "jstage", "hal", "cyberleninka"])
def test_a_full_text_search_whose_hit_shows_no_query_word_is_kept(monkeypatch, name):
    # bailii's real answer to "negligence duty of care" was rested as a decoy, and 8 of
    # jstage's 10 hits for "Kolmogorov Arnold network" named none of its words (2026-11-30)
    async def full_text(http, query, lang, region, n, params=None):
        return [{"title": "Caparo Industries plc v Dickman [1990] UKHL 2", "url": "https://example.org/case/1",
                 "snippet": "UK House of Lords Decisions"}]

    monkeypatch.setattr(engines_mod.MODULES[name], "search", full_text)
    hits, status = run_engine(name, config(), query="negligence duty of care")
    assert status.ok and [h.url for h in hits] == ["https://example.org/case/1"]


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
    def __init__(self, busy=()):
        self.slots = []
        # the buckets another search holds now (net.Http._lock)
        self.busy = set(busy)

    def _lock(self, bucket):
        return SimpleNamespace(locked=lambda: bucket in self.busy)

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


def test_wanted_tokens_leave_out_the_excluded_words_and_phrases():
    assert common.wanted_tokens('budget laptop -chromebook -"gaming rig" -site:example.com') == {"budget", "laptop"}
    # a hyphen inside a word excludes nothing
    assert common.wanted_tokens("wi-fi router") == {"router"}


def test_a_short_word_of_the_query_shows_at_a_word_start_a_longer_one_anywhere():
    # ema's Quintanrix showed "line" inside GlaxoSmithKline for "type 2 diabetes first line
    # treatment", and pubchem's Simvastatin showed "statin" inside its name (2026-11-29)
    assert common.tokens_shown({"line", "first", "type"}, "glaxosmithkline biologicals · the first year · type b") == 2
    assert common.tokens_shown({"statin", "myopathy"}, "simvastatin") == 1
    assert common.tokens_shown({"line"}, "first-line therapy") == 1
    assert common.tokens_shown({"2019", "糖尿", "尿病"}, "first approved 2019 · 高齢者糖尿病の治療") == 3


# -- an engine's queue turns and fallback carriers stay within the run -------------------

@pytest.fixture
def store(tmp_path):
    breakers = state.Breakers(tmp_path / "state.json")
    yield breakers
    run(breakers.close())


def test_a_queue_turn_past_the_run_is_not_claimed(store):
    cfg = config(ENGINE_GAPS={"brave": 30}, SITE_GAP_S=30)
    brave = engines_mod.MODULES["brave"]

    async def turns():
        end = time.monotonic() + 5
        await engines_mod._spaced(store, cfg, brave, "brave", False, end)
        with pytest.raises(net.Resting) as e:
            # the next turn is 30 s away, 5 s are left: not slept for, not claimed
            await asyncio.wait_for(engines_mod._spaced(store, cfg, brave, "brave", False, end), 2)
        return str(e.value)

    said = run(turns())
    assert said.startswith("not sent: the searches of brave go out 30s apart, and the queue has no turn within the "
                           "5s left of SEARCH_ENGINE_DEADLINE_S")


def test_an_engine_gap_spaces_each_store_of_a_per_store_breaker(monkeypatch):
    carrier(monkeypatch, "amazon", [{"title": "tokio", "url": "https://www.amazon.com/dp/B0TEST", "snippet": ""}], [],
            breaker_for=amazon.breaker_for)
    breakers = Breakers()
    run_engine("amazon", config(ENGINE_GAPS={"amazon": 20.0}), breakers=breakers)
    assert breakers.turns == [("amazon:amazon.com searches", paced(20.0))]


def _limited(monkeypatch, error):
    """a fake engine 'fake' whose search raises `error` once, then answers."""
    calls = []

    async def search(http, query, lang, region, n):
        calls.append(query)
        if len(calls) == 1:
            raise error
        return [{"title": "tokio runtime", "url": "https://hit.org/1", "snippet": ""}]

    monkeypatch.setitem(engines_mod.MODULES, "fake", SimpleNamespace(NAME="fake", HOME="https://fake.org/",
                                                                      search=search))
    return calls


def test_a_rate_limit_rests_the_engine_and_paces_its_next_searches(monkeypatch, store):
    calls = _limited(monkeypatch, net.RateLimited("http 429 from https://fake.org/s", 0))
    cfg = config(ENGINE_GAP_S=2.0, SEARCH_ENGINE_DEADLINE_S=3)
    _, status = run(engines_mod.run("fake", None, store, NullCache(), cfg, "tokio runtime", "en", "us", 5))
    assert not status.ok and status.note.startswith("rate limited, resting 0s")
    # the turns go twice as far apart now: 4 s, more than the 3 s a run has
    _, status = run(engines_mod.run("fake", None, store, NullCache(), cfg, "tokio runtime", "en", "us", 5))
    assert len(calls) == 1 and not status.ok
    assert status.note.startswith("not sent: the searches of fake go out 4s apart (paced up from 2s after 1 rate "
                                  "limit or block), and the queue has no turn within the 3s left")
    assert run(store.paces()) == {"fake": state.Pace(4.0, 2.0, 1, 0, "rate limited: http 429 from https://fake.org/s",
                                                       2.0)}
    # the rest itself is the server's number, named as a rate limit
    run(store.open("fake", 60, engines_mod._limit_reason(net.RateLimited("http 429 from https://fake.org/s", 60))))
    assert run(store.status("fake"))[:2] == (True, "rate limited: http 429 from https://fake.org/s")


def test_a_server_error_rests_the_engine_but_leaves_its_pace(monkeypatch, store):
    _limited(monkeypatch, net.Unavailable("http 503 from https://fake.org/s", 0))
    cfg = config(ENGINE_GAP_S=2.0, SEARCH_ENGINE_DEADLINE_S=3)
    _, status = run(engines_mod.run("fake", None, store, NullCache(), cfg, "tokio runtime", "en", "us", 5))
    assert not status.ok and status.note.startswith("server error, resting 0s")
    assert run(store.pace("fake searches")) == state.Pace(2.0, 2.0, 0, 1, "", 2.0)
    assert run(store.paces()) == {}


def test_a_block_paces_the_engine_too(monkeypatch, store):
    _limited(monkeypatch, net.Blocked("challenge page from https://fake.org/s (captcha)"))
    run(engines_mod.run("fake", None, store, NullCache(), config(), "tokio runtime", "en", "us", 5))
    assert run(store.status("fake"))[1] == "blocked: challenge page from https://fake.org/s (captcha)"
    assert run(store.paces())["fake"].gap_s == 10.0


def test_a_carrier_rate_limited_in_a_fallback_rests_and_paces(monkeypatch):
    async def limited(http, query, lang, region, n):
        raise net.RateLimited("http 202 (anomaly page) from https://html.duckduckgo.com/html/")

    async def none(http, query, lang, region, n):
        return []

    async def startpage(http, query, lang, region, n):
        return [{"title": "ThinkPad", "url": "https://www.amazon.de/dp/B0TEST", "snippet": "t14"}]

    monkeypatch.setitem(engines_mod.MODULES, "google", SimpleNamespace(NAME="google", search=none))
    monkeypatch.setitem(engines_mod.MODULES, "duckduckgo", SimpleNamespace(NAME="duckduckgo", search=limited))
    monkeypatch.setitem(engines_mod.MODULES, "startpage", SimpleNamespace(NAME="startpage", search=startpage))
    breakers = _Breakers()
    hits, how, tried = run(engines_mod._fallback(engines_mod.MODULES["amazon"], None, breakers, config(), "thinkpad",
                                                 "de", "de", 5))
    assert [h.url for h in hits] == ["https://www.amazon.de/dp/B0TEST"] and "startpage" in how
    assert tried == ["google: no amazon.de hits", "duckduckgo: rate limited, resting 600s"]
    assert breakers.opened == [("duckduckgo", "rate limited: http 202 (anomaly page) from "
                                              "https://html.duckduckgo.com/html/")]


def test_a_rate_limits_reason_reads_as_a_pause_and_a_throttle_403_as_a_block():
    assert not engines_mod.block_rest("rate limited: http 429 from https://search.brave.com/search")
    assert not engines_mod.block_rest("resting 500s: rate limited: http 202 (anomaly page) from https://ddg.example/")
    # as it read before the prefix: google's throttle is a 403, which the browser may pass
    assert engines_mod.block_rest("rate limited: google: http 403 from https://www.google.com/search")
    assert engines_mod.block_rest("blocked: challenge page from https://fake.org/ (captcha)")


def test_the_fallback_asks_no_carrier_past_the_run(monkeypatch):
    class Breakers:
        async def status(self, name):
            raise AssertionError("a carrier was looked at past the run's end")

    shop = SimpleNamespace(fallback_domain=lambda region: "shop.example.com")
    hits, how, tried = run(engines_mod._fallback(shop, None, Breakers(), config(), "q", "en", "us", 5,
                                                 time.monotonic() - 1))
    assert (hits, how, tried) == (None, "", ["google and after: not asked, nothing was left of "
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
    hits, how, tried = asyncio.run(engines_mod._fallback(engines_mod.MODULES["ebay"], None, _SetBreakers(["google"]),
                                                         config(), "x", "de", "de", 5))
    assert hits is None
    assert tried[0].startswith("google resting") and all("no ebay.de hits" in t for t in tried[1:])


def test_a_shop_fallback_names_the_filters_its_carriers_did_not_apply(monkeypatch):
    # a price_max went to no carrier and the note did not say so (2026-11-30)
    async def resting(http, query, lang, region, n, params=None):
        raise net.Resting("http 503 from https://shop.example/")

    monkeypatch.setitem(engines_mod.MODULES, "shop", SimpleNamespace(
        NAME="shop", HOME="", search=resting, PARAMS={"price_max": float}, fallback_domain=lambda region: "shop.example"))
    for c in engines_mod.FALLBACK_CARRIERS:
        carrier(monkeypatch, c, [{"title": "tokio mug", "url": "https://shop.example/p/1", "snippet": ""}], [])
    hits, status = run_engine("shop", config(), params={"price_max": 20}, breakers=_SetBreakers())
    assert status.ok and [h.url for h in hits] == ["https://shop.example/p/1"]
    assert status.note == ("own search unavailable (http 503 from https://shop.example/); these are google with "
                           "site:shop.example results: titles and snippets as the web engines indexed them, without "
                           "the engine's live data; not applied there: price_max=20.0; fetch a hit for its page")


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


def test_clean_hits_takes_the_invisible_marks_out_of_titles_and_snippets():
    # 5 of 6 daum snippets held runs of zero-width spaces, a so360 title one between two words (2026-11-28)
    (hit,) = common.clean_hits([{"title": "泛\u200bFGFR", "url": "https://e.org/a",
                                 "snippet": "분야 1990 \u200b \u200b \u200b 2018 \u200b \u200b \u200b \u200b 2024"}], 5)
    assert (hit.title, hit.snippet) == ("泛FGFR", "분야 1990 2018 2024")
    # a direction mark goes; the zero-width non-joiner is part of the persian word's spelling and stays
    (hit,) = common.clean_hits([{"title": "\u200fمی\u200cخواهم", "url": "https://e.org/b", "snippet": ""}], 5)
    assert hit.title == "می\u200cخواهم"


def test_plain_spaces_tag_edges_but_not_before_a_mark_or_after_a_bracket():
    # a link before a comma read "mit den Kranhäusern , dem Dom" (wikicommons, 2026-11-28)
    assert common.plain('<p>mit den <a href="/k">Kranhäusern</a>, dem <i>Dom</i>.</p>') == "mit den Kranhäusern, dem Dom."
    assert common.plain("(<a>Highlight Search Terms</a>)") == "(Highlight Search Terms)"
    # the space at a tag edge stays where words would glue, and between blocks
    assert common.plain("Python's<span>asyncio</span>") == "Python's asyncio"
    assert common.plain("<ul><li>runtime</li><li>.NET</li></ul>") == "runtime .NET"
    # the page's own space before a mark stays: french writes one
    assert common.plain("<p>Bonjour <a>Paris</a> !</p>") == "Bonjour Paris !"


@pytest.mark.parametrize("error, kind, words", [
    ({"code": "ratelimited", "info": "slow down"}, net.RateLimited, "commons api error ratelimited: slow down"),
    ({"code": "readonly", "info": "The wiki is in read-only mode"}, net.Unavailable,
     "commons api error readonly: The wiki is in read-only mode"),
    ({"code": "internal_api_error_DBQueryError"}, net.Unavailable, "commons api error internal_api_error_DBQueryError"),
    ({"code": "badvalue", "info": "Unrecognized value"}, common.QueryError, "commons api error badvalue: Unrecognized value"),
    ({}, common.QueryError, "commons api error without a code"),
])
def test_a_mediawiki_error_is_named_for_its_site_by_what_it_is(error, kind, words):
    e = common.mediawiki_error("commons", error)
    assert type(e) is kind and str(e) == words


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
    hits, status = asyncio.run(engines_mod.run("fakeonion", None, QuietBreakers(), MemCache(),
                                               config(TORRENTS_AND_ONION=True), "tokio", "en", "us", 5))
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


def test_clean_hits_passes_a_doi_on_and_keeps_a_hit_whose_doi_is_mistyped():
    hits = common.clean_hits([{"title": "a", "url": "https://pubmed.ncbi.nlm.nih.gov/1/", "doi": "10.1000/AB"},
                              {"title": "b", "url": "https://e.org/b", "doi": {"x": 1}},
                              {"title": "c", "url": "https://e.org/c"}], 5)
    assert [(h.url, h.doi) for h in hits] == [("https://pubmed.ncbi.nlm.nih.gov/1/", "10.1000/ab"),
                                              ("https://e.org/b", ""), ("https://e.org/c", "")]


def test_the_record_apis_are_marked_for_the_merge():
    # search.merge weighs these engines' hits by the words of a question they show
    assert {n for n, m in engines_mod.MODULES.items() if getattr(m, "RECORDS", False)} == {
        "chembl", "pubchem", "iuphar", "opentargets", "dgidb", "clinpgx", "openfda", "faers", "ema", "rxnorm",
        "rxclass", "uniprot", "ncbi_gene"}


# -- rests that grow, decoys that rest, runs not sent ------------------------------------

def _answers(monkeypatch, *outcomes):
    """a fake results-page engine 'fake' whose searches end as `outcomes` say,
    one each: an exception is raised, "decoy" answers off the query, anything
    else answers on it."""
    left = list(outcomes)

    async def search(http, query, lang, region, n):
        outcome = left.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        title = "spin ice monopoles" if outcome == "decoy" else "tokio runtime"
        return [{"title": title, "url": "https://hit.org/1", "snippet": ""}]

    monkeypatch.setitem(engines_mod.MODULES, "fake", SimpleNamespace(NAME="fake", HOME="https://fake.org/",
                                                                      search=search, settle=settle))


def _fake(breakers, cfg):
    return run(engines_mod.run("fake", None, breakers, NullCache(), cfg, "tokio runtime", "en", "us", 5))


def test_a_rate_limit_in_a_row_doubles_the_rest_up_to_its_cap_and_an_answer_ends_the_row(monkeypatch):
    limit = net.RateLimited("http 429 from https://fake.org/s")
    _answers(monkeypatch, limit, limit, limit, limit, "hits", limit)
    breakers, cfg = QuietBreakers(), config(BREAKER_RATE_LIMIT_S=600, BREAKER_MAX_REST_S=2000)
    notes = [_fake(breakers, cfg)[1].note for _ in range(6)]
    # brave drew a 429 every 600 s for hours (2026-11-28/29): 600, 1200, then the cap
    assert [seconds for _, seconds, _ in breakers.opened] == [600, 1200, 2000, 2000, 600]
    assert notes[1].startswith("rate limited, resting 1200s")
    assert notes[4] == ""


def test_a_block_in_a_row_grows_and_a_server_error_does_not(monkeypatch):
    blocked = net.Blocked("challenge page from https://fake.org/s (captcha)")
    busy = net.Unavailable("http 503 from https://fake.org/s", None)
    _answers(monkeypatch, blocked, blocked, busy, busy)
    breakers = QuietBreakers()
    notes = [_fake(breakers, config(BREAKER_BLOCK_S=3600, BREAKER_MAX_REST_S=14400))[1].note for _ in range(4)]
    # a server error rests as a network fault does (BREAKER_NETWORK_S, 120 s), and does not grow
    assert [seconds for _, seconds, _ in breakers.opened] == [3600, 7200, 120, 120]
    assert notes[1].startswith("blocked under every browser profile, resting 7200s")


def test_a_strike_long_after_the_last_rest_starts_a_new_row(monkeypatch):
    breakers, cfg = QuietBreakers(), config(BREAKER_MAX_REST_S=14400)
    run(engines_mod.strike(breakers, cfg, "fake", 1, "rate limited: x"))
    assert run(engines_mod.strike(breakers, cfg, "fake", 1, "rate limited: x")) == 2
    # the last rest (2 s) ended more than its own length ago
    monkeypatch.setattr(engines_mod.time, "monotonic", lambda real=time.monotonic: real() + 10)
    assert run(engines_mod.strike(breakers, cfg, "fake", 1, "rate limited: x")) == 1


def test_decoys_in_a_row_rest_the_engine_as_a_block(monkeypatch):
    # bing served 702 decoys on 2026-11-29 and never rested
    _answers(monkeypatch, "decoy", "decoy", "hits", "decoy", "decoy", "decoy")
    breakers = QuietBreakers()
    notes = [_fake(breakers, config(DECOY_STRIKES=3, BREAKER_RATE_LIMIT_S=600))[1].note for _ in range(6)]
    # an answer between two decoys ends their row
    assert breakers.opened == [("fake", 600, "blocked: 3 decoys in a row (DECOY_STRIKES)")]
    assert notes[5] == ("decoy: 1 results, none mentions the query; engine is not trusting this client; 3 in a row, "
                        "resting 600s")
    assert engines_mod.block_rest(breakers.opened[0][2])


def test_a_run_still_queued_at_its_deadline_is_not_sent(monkeypatch):
    sent = []

    async def search(http, query, lang, region, n):
        # waits in a queue (a request slot behind other searches) past the deadline
        net.mark("queued")
        await asyncio.sleep(5)
        net.mark("sent")
        sent.append(query)
        return [{"title": "tokio runtime", "url": "https://hit.org/1", "snippet": ""}]

    monkeypatch.setitem(engines_mod.MODULES, "fake", SimpleNamespace(NAME="fake", HOME="https://fake.org/",
                                                                      search=search))
    started = time.monotonic()
    hits, status = _fake(Breakers(), config(SEARCH_ENGINE_DEADLINE_S=0.3))
    assert time.monotonic() - started < 2 and sent == [] and hits == []
    assert status.note.startswith("not sent: its turn in the queue of fake did not come within "
                                  "SEARCH_ENGINE_DEADLINE_S, and the search answered without it; the turn was given back")


def test_a_run_that_was_sent_goes_on_past_its_deadline(monkeypatch):
    async def search(http, query, lang, region, n):
        net.mark("sent")
        await asyncio.sleep(0.6)
        return [{"title": "tokio runtime", "url": "https://hit.org/1", "snippet": ""}]

    monkeypatch.setitem(engines_mod.MODULES, "fake", SimpleNamespace(NAME="fake", HOME="https://fake.org/",
                                                                      search=search))
    hits, status = _fake(Breakers(), config(SEARCH_ENGINE_DEADLINE_S=0.2))
    assert status.ok and [h.url for h in hits] == ["https://hit.org/1"]


def test_a_turn_given_up_goes_back_to_the_queue(store):
    async def turns():
        end = time.monotonic() + 30
        await engines_mod._take_turn(store, "q", 2.0, end, "the searches of q")
        waiting = asyncio.ensure_future(engines_mod._take_turn(store, "q", 2.0, end, "the searches of q"))
        await asyncio.sleep(0.2)
        waiting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiting
        # the slot 2 s after the first is free again: the next claim takes it, not the one after
        return await store.reserve("q", 2.0)

    assert 1.5 < run(turns()) < 2.0


def test_the_browser_fallback_does_not_wait_for_a_render_of_another_search(monkeypatch):
    calls = _engine(monkeypatch, search_error=net.Blocked("challenge page from https://fake.org/ (captcha)"))
    http = _Http(busy={"browser:fake"})
    hits, status = run(engines_mod.run("fake", http, _Breakers(), NullCache(), config(), "tokio runtime", "en", "us",
                                       5))
    assert not status.ok and calls["render"] == [] and http.slots == []
    assert "browser: busy rendering this engine's page for another search; not waited for" in status.note


def test_an_engine_left_out_of_the_sets_says_why_when_it_fails(monkeypatch):
    async def refused(http, query, lang, region, n, params=None):
        raise net.RateLimited("http 429 from https://api2.marginalia-search.com/search", 60)

    monkeypatch.setattr(engines_mod.MODULES["marginalia"], "search", refused)
    _, status = run_engine("marginalia", config(), breakers=QuietBreakers())
    assert status.note.endswith("; in no engine set on the shared api key \"public\": it answered http 429 "
                                "\"QPM Limit Exceeded\" (2026-11-30); a free key of your own "
                                "(contact@marginalia-search.com) goes in MARGINALIA_API_KEY")
