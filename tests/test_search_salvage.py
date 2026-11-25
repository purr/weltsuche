"""search orchestration ported from the 2026-10-31 copy: lang names and the
script guess, unknown engine names, wikipedia's word limit, the site engine
cap, bare domains, shielded engine runs and the none-answered hint."""

import asyncio
import time
from types import SimpleNamespace

import pytest

from weltsuche import engines as engines_mod
from weltsuche import search, settings
from weltsuche.models import EngineStatus, Hit


def config(**over):
    return SimpleNamespace(**{**settings._keys(settings.EXAMPLE), **over})


@pytest.fixture
def calls(monkeypatch):
    """engines.run stubbed: every engine answers one hit; the list records
    (engine, lang, query) per call."""
    got = []

    async def fake_run(name, http, breakers, cache, cfg, query, lang, region, n, params=None):
        got.append((name, lang, query))
        return [Hit(title="t", url=f"https://{name}.org/a")], EngineStatus(engine=name, ok=True, count=1)

    monkeypatch.setattr(engines_mod, "run", fake_run)
    return got


def run(query, lang=None, engines=None, cfg=None, **kw):
    rt = SimpleNamespace(config=cfg or config(), http=None, breakers=None, cache=None)
    return asyncio.run(search.search(rt, query, lang, kw.pop("region", None), engines, 10, **kw))


def test_parse_lang_keeps_letters_only():
    assert search.parse_lang(config(), "e\nx", None)[0] == "ex"
    assert search.parse_lang(config(), "1?", None)[0] == "en"


@pytest.mark.parametrize("query, lang", [("как настроить роутер", "ru"), ("ラーメン 東京", "ja"), ("라면 맛집", "ko")])
def test_lang_from_the_query_script(calls, query, lang):
    r = run(query)
    assert r.lang == lang
    assert f"lang {lang}: from the query's script" in r.summary
    assert {c[1] for c in calls} == {lang}


def test_one_greek_letter_stays_english(calls):
    r = run("π r squared")
    assert r.lang == "en" and "query's script" not in r.summary


@pytest.mark.parametrize("name, code", [("chinese", "zh"), ("deutsch", "de"), ("jp", "ja"), ("norwegian", "nb"),
                                        ("Traditional Chinese", "zh-tw"), ("fil", "fil")])
def test_lang_code(name, code):
    assert search.lang_code(name) == code


def test_language_name_reaches_the_engines(calls):
    r = run("ramen", "chinese", ["startpage"])
    assert r.lang == "zh" and r.region == "cn"


def test_unknown_engine_names_the_nearest_and_runs_nothing(calls):
    r = run("asyncio taskgroup", "en", ["githb"])
    assert calls == []
    assert r.engines[0].engine == "githb" and not r.engines[0].ok
    assert r.engines[0].note.startswith("no engine or set named 'githb'; did you mean github")
    assert r.engines[0].note.endswith("engines_status lists them all")
    assert "nothing was searched" in r.summary


def test_unknown_name_beside_a_known_one(calls):
    r = run("asyncio taskgroup", "en", ["github", "zzqqx"])
    assert [c[0] for c in calls] == ["github"]
    left = {s.engine: s.note for s in r.engines if not s.ok}
    assert left["zzqqx"].startswith("no engine or set named 'zzqqx'; sets: code, ")


def test_wikipedia_left_out_of_long_default_queries(calls):
    r = run("best budget headphones for running", "en")
    assert "wikipedia" not in [c[0] for c in calls] and "startpage" in [c[0] for c in calls]
    note = {s.engine: s.note for s in r.engines}["wikipedia"]
    assert note == "query too long: it finds only pages holding every word; name it with at most 4 words"
    calls.clear()
    run("best budget headphones for running", "en", ["wikipedia"])
    assert [c[0] for c in calls] == ["wikipedia"]
    calls.clear()
    run("best headphones", "en")
    assert "wikipedia" in [c[0] for c in calls]


def test_site_engines_capped_at_three(calls):
    cfg = config(SITE_ENGINES={"gitee": ("startpage", "gitee.com"), "gitcode": ("startpage", "gitcode.com"),
                               "reddit": ("duckduckgo", "reddit.com"), "lobsters": ("duckduckgo", "lobste.rs")})
    r = run("rust async", "en", ["gitee", "gitcode", "reddit", "lobsters"], cfg)
    assert [c[0] for c in calls] == ["gitee", "gitcode", "reddit"]
    note = {s.engine: s.note for s in r.engines}["lobsters"]
    assert note == "a search runs at most 3 site engines; name it in another query"


def test_path_in_sites_refuses_the_search(calls):
    r = run("rust async", "en", sites=["reddit.com/r/x"])
    assert calls == []
    assert r.summary == ("sites: 'reddit.com/r/x' is not a bare domain; give the host only, like reddit.com; "
                         "nothing was searched")
    r = run("rust async", "en", exclude_sites=["a b.com"])
    assert calls == [] and r.summary.startswith("exclude_sites: 'a b.com' has blank space in it")


def test_domain_drops_site_prefix_port_and_dots():
    assert search._domain("site:GitHub.com") == "github.com"
    assert search._domain("https://www.github.com:443/") == "github.com"
    assert search._domain("*.example.org.") == "example.org"


def test_site_prefix_in_sites_is_searched_as_the_host(calls):
    run("rust async", "en", ["startpage"], sites=["site:github.com"])
    assert calls[0][2].count("site:") == 1 and "site:github.com" in calls[0][2]


def test_on_survives_a_broken_ipv6_url():
    assert search._on("http://[::1", ["e.org"]) is False


def test_a_filetype_filter_survives_a_broken_ipv6_url():
    assert search._of_type("http://[::1/x.pdf", "pdf") is False
    assert search._of_type("https://e.org/x.pdf", "pdf") is True


@pytest.fixture
def slow(monkeypatch):
    """an engine named "slow" whose run sleeps 5 s; the list counts calls."""
    got = []

    async def fake_run(name, http, breakers, cache, cfg, query, lang, region, n, params=None):
        got.append(query)
        await asyncio.sleep(5)
        return [], EngineStatus(engine=name, ok=True, count=0)

    monkeypatch.setattr(engines_mod, "run", fake_run)
    monkeypatch.setitem(engines_mod.MODULES, "slow", SimpleNamespace(NAME="slow"))
    return got


def test_timed_out_run_goes_on_and_a_second_search_joins_it(slow):
    rt = SimpleNamespace(config=config(SEARCH_ENGINE_DEADLINE_S=0.3), http=None, breakers=None, cache=None)

    async def both():
        first = asyncio.ensure_future(search.search(rt, "q", "en", None, ["slow"], 5))
        await asyncio.sleep(0.1)
        second = await search.search(rt, "q", "en", None, ["slow"], 5)
        return await first, second

    first, second = asyncio.run(both())
    for r in (first, second):
        assert r.engines[0].note.startswith("timed out after 0s (SEARCH_ENGINE_DEADLINE_S)")
        assert "its run goes on: the same search asked again gets its answer from the cache" in r.engines[0].note
    assert slow == ["q"]


def test_seventeenth_run_of_one_engine_is_refused_at_once(slow):
    rt = SimpleNamespace(config=config(SEARCH_ENGINE_DEADLINE_S=0.3), http=None, breakers=None, cache=None)

    async def timed(i):
        start = time.monotonic()
        r = await search.search(rt, f"q{i}", "en", None, ["slow"], 5)
        return r, time.monotonic() - start

    async def all17():
        return await asyncio.gather(*(timed(i) for i in range(17)))

    out = asyncio.run(all17())
    assert len(slow) == 16
    last, took = out[16]
    assert last.engines[0].note == ("rate limited here: 16 runs of slow are running or waiting in this process; "
                                    "use other engines meanwhile, or call again later with fewer queries")
    assert took < 0.2
    assert all(r.engines[0].note.startswith("timed out") for r, _ in out[:16])


def _failing(monkeypatch, sleep=0.0):
    async def fake_run(name, http, breakers, cache, cfg, query, lang, region, n, params=None):
        await asyncio.sleep(sleep)
        return [], EngineStatus(engine=name, ok=False, count=0, note="blocked: http 403")

    monkeypatch.setattr(engines_mod, "run", fake_run)


@pytest.mark.parametrize("engine, region, host", [
    ("ebay", "de", "ebay.de"), ("amazon", "de", "amazon.de"), ("grepapp", None, "github.com"),
    ("reddit", None, "reddit.com"), ("hackernews", None, "news.ycombinator.com")])
def test_none_answered_names_a_site_search(monkeypatch, engine, region, host):
    _failing(monkeypatch)
    r = run("rust async", "de" if region else "en", [engine], region=region)
    assert r.summary.endswith(f"; search with no engines named and site:{host} in the query")


def test_none_answered_hint_skips_defaults_and_timeouts(monkeypatch):
    _failing(monkeypatch)
    assert "site:" not in run("rust async", "en", ["startpage"]).summary
    _failing(monkeypatch, sleep=1)
    r = run("rust async", "en", ["github"], config(SEARCH_ENGINE_DEADLINE_S=0.2))
    assert r.engines[0].note.startswith("timed out") and "site:" not in r.summary


@pytest.mark.parametrize("entry, why, like", [
    ("reddit.com?x=1", "is not a bare domain", "reddit.com"), ("a.com,b.com", "is no host name", "example.com"),
    ('"github.com"', "is no host name", "example.com"), ("*", "is no host name", "example.com"),
    ("-site:x.com", "is no host name", "example.com")])
def test_no_host_name_in_sites_refuses_the_search(calls, entry, why, like):
    r = run("asyncio", "en", ["github"], sites=[entry])
    assert calls == []
    assert r.summary == f"sites: {entry!r} {why}; give the host only, like {like}; nothing was searched"


@pytest.mark.parametrize("entry", ["https://user@www.Example.com:8080/", "[::1]:80", "xn--mnchen-3ya.de",
                                   "münchen.de", "my_host.example.org."])
def test_hosts_stay_bare(entry):
    assert search._not_bare(entry) == ""


def test_none_answered_reads_a_one_domain_site_engine(monkeypatch):
    _failing(monkeypatch)
    cfg = config()
    cfg.SITE_ENGINES = {**cfg.SITE_ENGINES, "lobsters": ("startpage", "lobste.rs")}
    r = run("rust async", "en", ["lobsters"], cfg)
    assert r.summary.endswith("; search with no engines named and site:lobste.rs in the query")
