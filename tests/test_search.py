"""offline tests of search.py: languages, engine names, sites, operators,
merging, deadlines, the escalation when no engine, or no engine of the
global index, answers.
run: uv run --frozen pytest -q tests/test_search.py"""

import asyncio
import time
from types import SimpleNamespace

import pytest

from tests.helpers import NullCache, OpenBreakers, QuietBreakers, calls_of, config, run
from weltsuche import engines as engines_mod
from weltsuche import onion, search, searxng
from weltsuche.models import EngineStatus, Hit, Query, SearchReply
from weltsuche.search import _Bounded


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


def run_search(query, lang=None, engines=None, cfg=None, **kw):
    rt = SimpleNamespace(config=cfg or config(), http=None, breakers=None, cache=None)
    return asyncio.run(search.search(rt, query, lang, kw.pop("region", None), engines, 10, **kw))


def test_parse_lang_keeps_letters_only():
    assert search.parse_lang(config(), "e\nx", None)[0] == "ex"
    assert search.parse_lang(config(), "1?", None)[0] == "en"


@pytest.mark.parametrize("query, lang", [("как настроить роутер", "ru"), ("ラーメン 東京", "ja"), ("라면 맛집", "ko")])
def test_lang_from_the_query_script(calls, query, lang):
    r = run_search(query)
    assert r.lang == lang
    assert f"lang {lang}: from the query's script" in r.summary
    assert {c[1] for c in calls} == {lang}


def test_one_greek_letter_stays_english(calls):
    r = run_search("π r squared")
    assert r.lang == "en" and "query's script" not in r.summary


@pytest.mark.parametrize("name, code", [("chinese", "zh"), ("deutsch", "de"), ("jp", "ja"), ("norwegian", "nb"),
                                        ("Traditional Chinese", "zh-tw"), ("fil", "fil")])
def test_lang_code(name, code):
    assert search.lang_code(name) == code


def test_language_name_reaches_the_engines(calls):
    r = run_search("ramen", "chinese", ["startpage"])
    assert r.lang == "zh" and r.region == "cn"


def test_unknown_engine_names_the_nearest_and_runs_nothing(calls):
    r = run_search("asyncio taskgroup", "en", ["githb"])
    assert calls == []
    assert r.engines[0].engine == "githb" and not r.engines[0].ok
    assert r.engines[0].note.startswith("no engine or set named 'githb'; did you mean github")
    assert r.engines[0].note.endswith("engines_status lists them all")
    assert "nothing was searched" in r.summary


def test_unknown_name_beside_a_known_one(calls):
    r = run_search("asyncio taskgroup", "en", ["github", "zzqqx"])
    assert [c[0] for c in calls] == ["github"]
    left = {s.engine: s.note for s in r.engines if not s.ok}
    assert left["zzqqx"].startswith("no engine or set named 'zzqqx'; sets: code, ")


def test_wikipedia_left_out_of_long_default_queries(calls):
    r = run_search("best budget headphones for running", "en")
    assert "wikipedia" not in [c[0] for c in calls] and "startpage" in [c[0] for c in calls]
    note = {s.engine: s.note for s in r.engines}["wikipedia"]
    assert note == "query too long: it finds only pages holding every word; name it with at most 4 words"
    calls.clear()
    run_search("best budget headphones for running", "en", ["wikipedia"])
    assert [c[0] for c in calls] == ["wikipedia"]
    calls.clear()
    run_search("best headphones", "en")
    assert "wikipedia" in [c[0] for c in calls]


def test_site_engines_capped_at_three(calls):
    cfg = config(SITE_ENGINES={"gitee": ("startpage", "gitee.com"), "gitcode": ("startpage", "gitcode.com"),
                               "reddit": ("duckduckgo", "reddit.com"), "lobsters": ("duckduckgo", "lobste.rs")})
    r = run_search("rust async", "en", ["gitee", "gitcode", "reddit", "lobsters"], cfg)
    assert [c[0] for c in calls] == ["gitee", "gitcode", "reddit"]
    note = {s.engine: s.note for s in r.engines}["lobsters"]
    assert note == "a search runs at most 3 site engines; name it in another query"


def test_path_in_sites_refuses_the_search(calls):
    r = run_search("rust async", "en", sites=["reddit.com/r/x"])
    assert calls == []
    assert r.summary == ("sites: 'reddit.com/r/x' is not a bare domain; give the host only, like reddit.com; "
                         "nothing was searched")
    r = run_search("rust async", "en", exclude_sites=["a b.com"])
    assert calls == [] and r.summary.startswith("exclude_sites: 'a b.com' has blank space in it")


def test_domain_drops_site_prefix_port_and_dots():
    assert search._domain("site:GitHub.com") == "github.com"
    assert search._domain("https://www.github.com:443/") == "github.com"
    assert search._domain("*.example.org.") == "example.org"


def test_site_prefix_in_sites_is_searched_as_the_host(calls):
    run_search("rust async", "en", ["startpage"], sites=["site:github.com"])
    assert calls[0][2].count("site:") == 1 and "site:github.com" in calls[0][2]


def test_on_survives_a_broken_ipv6_url():
    assert search._on("http://[::1", ["e.org"]) is False


def test_an_engine_redirect_check_survives_a_broken_ipv6_url():
    assert search.engine_redirect("http://[::1/url?q=x") is False
    assert search.engine_redirect("https://www.google.com/url?q=x") is True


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
    r = run_search("rust async", "de" if region else "en", [engine], region=region)
    assert r.summary.endswith(f"; search with no engines named and site:{host} in the query")


def test_none_answered_hint_skips_defaults_and_timeouts(monkeypatch):
    _failing(monkeypatch)
    assert "site:" not in run_search("rust async", "en", ["startpage"]).summary
    _failing(monkeypatch, sleep=1)
    r = run_search("rust async", "en", ["github"], config(SEARCH_ENGINE_DEADLINE_S=0.2))
    assert r.engines[0].note.startswith("timed out") and "site:" not in r.summary


@pytest.mark.parametrize("entry, why, like", [
    ("reddit.com?x=1", "is not a bare domain", "reddit.com"), ("a.com,b.com", "is no host name", "example.com"),
    ('"github.com"', "is no host name", "example.com"), ("*", "is no host name", "example.com"),
    ("-site:x.com", "is no host name", "example.com")])
def test_no_host_name_in_sites_refuses_the_search(calls, entry, why, like):
    r = run_search("asyncio", "en", ["github"], sites=[entry])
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
    r = run_search("rust async", "en", ["lobsters"], cfg)
    assert r.summary.endswith("; search with no engines named and site:lobste.rs in the query")


# -- operators per engine ----------------------------------------------------------------

def test_search_rewrites_operators_per_engine(monkeypatch):
    sent = {}

    async def fake_run(name, http, breakers, cache, cfg, query, lang, region, n, params=None):
        sent[name] = query
        return ([Hit(title="t", url="https://www.zhihu.com/q/1"), Hit(title="t", url="https://other.cn/2")],
                EngineStatus(engine=name, ok=True, count=2))

    monkeypatch.setattr(engines_mod, "run", fake_run)
    rt = SimpleNamespace(config=config(), http=None, breakers=None, cache=None)
    r = asyncio.run(search.search(rt, "耳机 评测", "zh", None, ["baidu", "startpage"], 10, sites=["zhihu.com"]))
    # baidu answers site: with a captcha: it gets the words, and its hits are filtered here instead;
    # startpage was sent the site:, and its hit off the site is left out all the same
    assert "site:" not in sent["baidu"] and "site:zhihu.com" in sent["startpage"]
    by = {s.engine: s.note for s in r.engines}
    assert by["baidu"].endswith("; 1 of 2 hits left out by the site and file type filters")
    assert by["startpage"] == ("1 of 2 hits left out by the site and file type filters; "
                               "startpage ignored site: for 1 of them")
    assert "; 2 hits left out by the site and file type filters (see engines)" in r.summary
    assert [h.url for h in r.results] == ["https://www.zhihu.com/q/1"]
    # an engine without a dialect got the typed operator as typed: it holds on its hits here
    r = asyncio.run(search.search(rt, "耳机 site:zhihu.com", "zh", None, ["github"], 10))
    assert [h.url for h in r.results] == ["https://www.zhihu.com/q/1"]


_SALT = ["https://stats.example.org/2019.pdf", "https://tax.example.net/form.pdf",
         "https://www.google.com/url?q=CAEStok"]


@pytest.mark.parametrize("engine, query, filters, urls, kept, note", [
    # google's basic page ignored site: and listed a pdf off the site (eval run 2026-11-27)
    ("google", "salt intake survey", {"sites": ["stats.example.org"]}, _SALT,
     ["https://stats.example.org/2019.pdf", "https://www.google.com/url?q=CAEStok"],
     "1 of 3 hits left out by the site and file type filters; google ignored site: for 1 of them"),
    ("google", "salt intake survey site:stats.example.org", {}, _SALT,
     ["https://stats.example.org/2019.pdf", "https://www.google.com/url?q=CAEStok"],
     "1 of 3 hits left out by the site and file type filters; google ignored site: for 1 of them"),
    ("brave", "pin boards", {"exclude_sites": ["pins.example.com"]},
     ["https://www.pins.example.com/pin/1", "https://docs.example.org/a", "https://search.brave.com/go/v1/tok"],
     ["https://docs.example.org/a", "https://search.brave.com/go/v1/tok"],
     "1 of 3 hits left out by the site and file type filters; brave ignored -site: for 1 of them"),
    ("bing", "pin boards -site:old.docs.example.org", {"sites": ["docs.example.org"]},
     ["https://old.docs.example.org/a", "https://docs.example.org/b", "https://other.example.net/c"],
     ["https://docs.example.org/b"],
     "2 of 3 hits left out by the site and file type filters; bing ignored site: and -site: for 2 of them"),
    # so360 keeps its own link where a result has no data-mdurl
    ("so360", "pin boards", {"sites": ["docs.example.org"]},
     ["https://www.so.com/link?m=tok", "https://other.example.net/c"], ["https://www.so.com/link?m=tok"],
     "1 of 2 hits left out by the site and file type filters; so360 ignored site: for 1 of them"),
    # google lists the hosts it resolves in punycode: a site in either spelling is the same host
    ("google", "buchladen", {"sites": ["bücher.example"]}, ["https://xn--bcher-kva.example/a"],
     ["https://xn--bcher-kva.example/a"], ""),
    ("google", "buchladen", {"sites": ["xn--bcher-kva.example"]}, ["https://bücher.example/a"],
     ["https://bücher.example/a"], ""),
    ("google", "buchladen", {"exclude_sites": ["bücher.example"]},
     ["https://xn--bcher-kva.example/a", "https://docs.example.org/b"], ["https://docs.example.org/b"],
     "1 of 2 hits left out by the site and file type filters; google ignored -site: for 1 of them")])
def test_the_sites_an_engine_was_sent_hold_on_every_hit_but_its_unresolved_redirects(monkeypatch, engine, query,
                                                                                    filters, urls, kept, note):
    _answering_engines(monkeypatch, {engine: urls})
    rt = SimpleNamespace(config=config(), http=None, breakers=None, cache=None)
    r = run(search.search(rt, query, "en", None, [engine], 5, **filters))
    assert [h.url for h in r.results] == kept
    assert r.engines[0].note == note


def test_a_typed_site_wikipedia_leaves_out_keeps_its_articles(monkeypatch):
    # its dialect searches its own articles: a typed site: would drop every hit
    _answering_engines(monkeypatch, {"wikipedia": ["https://en.wikipedia.org/wiki/Salt"]})
    rt = SimpleNamespace(config=config(), http=None, breakers=None, cache=None)
    r = run(search.search(rt, "salt site:stats.example.org", "en", None, ["wikipedia"], 5))
    assert [h.url for h in r.results] == ["https://en.wikipedia.org/wiki/Salt"]
    assert "left out by the site" not in r.engines[0].note


# -- search options ----------------------------------------------------------------------

def test_dorked():
    assert search.dorked("q", ["a.com"], [], None) == "q site:a.com"
    assert search.dorked("q", ["a.com", "b.org"], ["c.net"], "pdf") == "q (site:a.com OR site:b.org) -site:c.net filetype:pdf"


def test_filtered():
    hits = [Hit(title="", url="https://www.reddit.com/r/x"), Hit(title="", url="https://old.reddit.com/r/y"),
            Hit(title="", url="https://notreddit.com/z"), Hit(title="", url="https://e.org/doc.PDF")]
    assert [h.url for h in search._filtered(hits, ["reddit.com"], [], None)] == [hits[0].url, hits[1].url]
    assert [h.url for h in search._filtered(hits, [], ["reddit.com"], None)] == [hits[2].url, hits[3].url]
    assert [h.url for h in search._filtered(hits, [], [], "pdf")] == [hits[3].url]
    # pdf links without the extension, as engines return them for filetype:pdf
    loose = [Hit(title="", url=u) for u in ("https://arxiv.org/pdf/2310.06825", "https://e.org/get?format=pdf",
                                             "https://e.org/a.pdf/view", "https://e.org/pdfs-and-more.html")]
    assert [h.url for h in search._filtered(loose, [], [], "pdf")] == [h.url for h in loose[:3]]


def test_domain_normalisation():
    assert search._domain("https://www.Example.com/path") == "example.com"


def test_normalize_url():
    pdf = "https://www.mhlw.go.jp/content/10900000/000687163.pdf"
    assert search.normalize_url(pdf + "?s") == search.normalize_url(pdf) == search.normalize_url(pdf + "?v=2")
    # pages keep their query, blank keys included (wikis name pages so)
    assert search.normalize_url("https://w.org/wiki.pl?Main_Page") != search.normalize_url("https://w.org/wiki.pl?Other")
    assert search.normalize_url("https://github.com/o/r/blob/main/README.md?plain=1").endswith("?plain=1")
    assert search.normalize_url("https://m.example.com/a/?utm_source=x") == "example.com/a"


def test_search_engine_deadline(monkeypatch):
    async def fake_run(name, http, breakers, cache, cfg, query, lang, region, n, params=None):
        if name == "slow":
            await asyncio.sleep(5)
        return [Hit(title="t " + query, url=f"https://{name}.org/{query}")], EngineStatus(engine=name, ok=True, count=1)

    monkeypatch.setattr(engines_mod, "run", fake_run)
    # search answers a name that is no engine itself, without engines.run
    for name in ("fast", "slow"):
        monkeypatch.setitem(engines_mod.MODULES, name, SimpleNamespace(NAME=name, HOME=""))
    rt = SimpleNamespace(config=config(SEARCH_ENGINE_DEADLINE_S=0.3), http=None, breakers=None, cache=None)
    r = asyncio.run(search.search(rt, "q", "en", None, ["fast", "slow"], 5))
    notes = {s.engine: s for s in r.engines}
    assert notes["fast"].ok and not notes["slow"].ok and "timed out" in notes["slow"].note
    assert [h.url for h in r.results] == ["https://fast.org/q"]


# -- next calls --------------------------------------------------------------------------

def test_a_search_no_engine_answered_names_its_next_calls(monkeypatch):
    _engines(monkeypatch, answer=set())
    rt = SimpleNamespace(config=config(SEARCH_ESCALATION=[]), http=None, breakers=None, cache=None)
    r = asyncio.run(search.search(rt, "tokio runtime", "en", None, None, 5))
    assert r.results == []
    assert calls_of(r.next) == [("search", {"query": "tokio runtime", "lang": "en", "engines": ["deep"]}),
                                ("suggest", {"query": "tokio runtime", "lang": "en"})]


def test_an_onion_search_suggests_nothing_to_the_clear_web(monkeypatch):
    async def refused(name, http, breakers, cache, cfg, query, lang, region, n, params=None):
        return [], EngineStatus(engine=name, ok=False, count=0, note=onion.QUERY_REFUSED)

    async def empty(name, http, breakers, cache, cfg, query, lang, region, n, params=None):
        return [], EngineStatus(engine=name, ok=True, count=0, note=engines_mod.EMPTY_NOTE)

    for answer in (refused, empty):
        monkeypatch.setattr(engines_mod, "run", answer)
        r = run_search("some onion query", "de", ["onion"])
        assert [s.engine for s in r.engines] == ["ahmia", "darksearch", "notevil"]
        assert r.results == [] and r.next == []


def test_a_long_query_on_the_deep_set_is_not_sent_back_to_it(monkeypatch):
    async def empty(name, http, breakers, cache, cfg, query, lang, region, n, params=None):
        return [], EngineStatus(engine=name, ok=True, count=0, note=engines_mod.EMPTY_NOTE)

    monkeypatch.setattr(engines_mod, "run", empty)
    r = run_search("obscure five word query here", "en", ["deep"])
    # wikipedia, left out for the long query, counts as asked
    assert [s.engine for s in r.engines][-1] == "wikipedia" and r.engines[-1].note.startswith("query too long")
    assert calls_of(r.next) == [("suggest", {"query": "obscure five word query here", "lang": "en"})]


# -- escalation --------------------------------------------------------------------------

def _engines(monkeypatch, answer, asked=None):
    """engines.run stubbed: an engine in `answer` gives one hit, any other
    one fails as resting; `asked` records the names in order."""
    async def fake_run(name, http, breakers, cache, cfg, query, lang, region, n, params=None):
        if asked is not None:
            asked.append(name)
        if name in answer:
            return [Hit(title=f"{query} {name}", url=f"https://{name}.org/a")], EngineStatus(engine=name, ok=True, count=1)
        return [], EngineStatus(engine=name, ok=False, count=0, note="resting 300s: http 429")

    monkeypatch.setattr(engines_mod, "run", fake_run)


class _Locks:
    """net.Http's per-bucket locks; the buckets in `busy` are held by
    another search's render."""

    def __init__(self, busy=()):
        self.busy = set(busy)

    def _lock(self, bucket):
        return SimpleNamespace(locked=lambda: bucket in self.busy)


class _Onion:
    """onion.screen: every onion hit left out, named."""

    def __init__(self):
        self.screened = []

    async def screen(self, hits, onion_engine):
        self.screened.append([h.url for h in hits])
        kept = [h for h in hits if ".onion" not in h.url]
        return kept, f"{len(hits) - len(kept)} onion results left out"


def _escalating_rt(cfg=None, busy=(), resting=None):
    return SimpleNamespace(config=cfg or config(), http=_Locks(busy), breakers=OpenBreakers(resting), cache=None,
                           onion=_Onion())


def test_only_the_search_tools_escalate(monkeypatch):
    asked = []
    _engines(monkeypatch, answer={"google"}, asked=asked)
    rt = _escalating_rt(config(SEARCH_ESCALATION=["deep"]))
    # a tool that plans its engines (dork_search, find_files) calls search on its own
    r = run(search.search(rt, "tokio runtime", "en", None, ["startpage"], 5))
    assert asked == ["startpage"] and "escalation" not in r.summary
    asked.clear()
    (r,) = run(search.search_many(rt, [Query(query="tokio runtime", lang="en", engines=["startpage"])]))
    assert asked == ["startpage", "google", "duckduckgo", "brave", "yahoo", "bing", "marginalia", "wikipedia"]
    assert [h.url for h in r.results] == ["https://google.org/a"]


def test_every_web_engine_failed_asks_the_deep_set(monkeypatch):
    asked = []
    _engines(monkeypatch, answer={"google"}, asked=asked)
    rt = SimpleNamespace(config=config(SEARCH_ESCALATION=["deep"]), http=None, breakers=None, cache=None)
    r = asyncio.run(search.search(rt, "tokio runtime", "en", None, None, 5, escalate=True))
    assert asked == ["startpage", "duckduckgo", "brave", "yahoo", "wikipedia", "google", "bing", "marginalia"]
    assert [h.url for h in r.results] == ["https://google.org/a"] and r.results[0].engines == ["google"]
    assert r.summary.endswith("; escalation: every web engine asked failed; escalation deep: the deep set's google, "
                              "bing, marginalia were asked: 1 results")
    assert r.next == []


_TOO_LONG = "query too long: it finds only pages holding every word; name it with at most 4 words"


@pytest.mark.parametrize("engines, sent, wikipedia, step", [
    # the defaults and the deep set leave wikipedia out themselves; a search
    # of startpage alone never had it among its engines
    (None, ["startpage", "duckduckgo", "brave", "yahoo", "google", "bing", "marginalia"], [_TOO_LONG],
     "the deep set's google, bing, marginalia were asked: 0 results"),
    (["deep"], ["startpage", "google", "duckduckgo", "brave", "yahoo", "bing", "marginalia"], [_TOO_LONG],
     "every engine of the deep set was asked already"),
    (["startpage"], ["startpage", "google", "duckduckgo", "brave", "yahoo", "bing", "marginalia"], [],
     "the deep set's google, duckduckgo, brave, yahoo, bing, marginalia were asked: 0 results")])
def test_the_deep_step_leaves_wikipedia_out_of_a_long_query_as_the_deep_set_does(monkeypatch, engines, sent,
                                                                                  wikipedia, step):
    asked = []
    _engines(monkeypatch, answer=set(), asked=asked)
    rt = SimpleNamespace(config=config(SEARCH_ESCALATION=["deep"]), http=None, breakers=None, cache=None)
    r = run(search.search(rt, "obscure five word query here", "en", None, engines, 5, escalate=True))
    assert asked == sent
    assert [s.note for s in r.engines if s.engine == "wikipedia"] == wikipedia
    assert f"; escalation: every web engine asked failed; escalation deep: {step}" in r.summary
    # the deep set asked again would ask nothing this search did not
    assert calls_of(r.next) == [("suggest", {"query": "obscure five word query here", "lang": "en"})]


def _listing(monkeypatch, lists, asked):
    """engines.run stubbed: an engine in `lists` answers with its urls in
    that order, any other one fails as resting; `asked` records the names."""
    async def fake_run(name, http, breakers, cache, cfg, query, lang, region, n, params=None):
        asked.append(name)
        if name in lists:
            hits = [Hit(title=query, url=u) for u in lists[name]]
            return hits, EngineStatus(engine=name, ok=True, count=len(hits))
        return [], EngineStatus(engine=name, ok=False, count=0, note="resting 300s: http 429")

    monkeypatch.setattr(engines_mod, "run", fake_run)


# a chinese search: startpage and duckduckgo are walled, baidu and so360
# answer, and google and bing list the page those two miss
_ZH_LONG = "国民经济和社会发展统计公报 民用汽车保有量"
_ZH = {"baidu": ["https://news.example.com/1", "https://video.example.com/2"], "so360": ["https://news.example.com/1"],
       "google": ["https://stats.example.org/2020.html", "https://news.example.com/1"],
       "bing": ["https://stats.example.org/2020.html"], "wikipedia": []}


@pytest.mark.parametrize("query, first, answered", [
    # the long query leaves wikipedia out; the short one asks it, and its
    # empty answer is no answer of the global index
    (_ZH_LONG, ["baidu", "so360", "startpage", "duckduckgo"], "baidu, so360"),
    ("汽车保有量", ["baidu", "so360", "startpage", "duckduckgo", "wikipedia"], "baidu, so360, wikipedia")])
def test_a_search_whose_global_index_failed_asks_it_beside_the_languages_own(monkeypatch, query, first, answered):
    asked = []
    _listing(monkeypatch, _ZH, asked)
    rt = SimpleNamespace(config=config(SEARCH_ESCALATION=["deep"]), http=None, breakers=None, cache=None)
    r = run(search.search(rt, query, "zh", None, None, 5, escalate=True))
    # the deep set's engines of the global index only: wikipedia is not one
    assert asked == [*first, "google", "yahoo", "bing"]
    # baidu's and so360's hits stay, merged with google's and bing's
    assert [(h.url, h.engines) for h in r.results] == [
        ("https://news.example.com/1", ["baidu", "so360", "google"]),
        ("https://stats.example.org/2020.html", ["google", "bing"]),
        ("https://video.example.com/2", ["baidu"])]
    assert r.summary.endswith(f"; escalation: every engine of the global index failed or found nothing (startpage, "
                              f"duckduckgo) while {answered} answered; escalation deep: the deep set's google, yahoo, "
                              f"bing were asked: 2 results")


def test_no_escalation_while_an_engine_of_the_global_index_answers(monkeypatch):
    asked = []
    _listing(monkeypatch, {"baidu": ["https://news.example.com/1"], "startpage": ["https://stats.example.org/a"]}, asked)
    rt = SimpleNamespace(config=config(SEARCH_ESCALATION=["deep"]), http=None, breakers=None, cache=None)
    r = run(search.search(rt, _ZH_LONG, "zh", None, None, 5, escalate=True))
    assert asked == ["baidu", "so360", "startpage", "duckduckgo"] and "escalation" not in r.summary


@pytest.mark.parametrize("lists, sites, results", [
    # startpage's captcha, and duckduckgo's empty page for a client it distrusts
    ({"duckduckgo": [], "baidu": ["https://news.example.com/1"]}, None,
     ["https://news.example.com/1", "https://stats.example.org/2020.html"]),
    # startpage's only hit is off the site and left out; duckduckgo is walled
    ({"startpage": ["https://news.example.com/1"], "baidu": ["https://stats.example.org/a", "https://news.example.com/1"]},
     ["stats.example.org"], ["https://stats.example.org/a", "https://stats.example.org/2020.html"])])
def test_an_engine_of_the_global_index_that_kept_no_hit_is_no_answer(monkeypatch, lists, sites, results):
    asked = []
    _listing(monkeypatch, {**lists, "google": ["https://stats.example.org/2020.html"]}, asked)
    rt = SimpleNamespace(config=config(SEARCH_ESCALATION=["deep"]), http=None, breakers=None, cache=None)
    r = run(search.search(rt, _ZH_LONG, "zh", None, None, 5, sites=sites, escalate=True))
    assert asked == ["baidu", "so360", "startpage", "duckduckgo", "google", "yahoo", "bing"]
    assert [h.url for h in r.results] == results
    assert r.summary.endswith("; escalation: every engine of the global index failed or found nothing (startpage, "
                              "duckduckgo) while baidu answered; escalation deep: the deep set's google, yahoo, bing "
                              "were asked: 1 results")


@pytest.mark.parametrize("engines, lists, first", [
    (None, {"startpage": [], "duckduckgo": [], "brave": [], "yahoo": [], "wikipedia": []},
     ["startpage", "duckduckgo", "brave", "yahoo", "wikipedia"]),
    (["github", "startpage"], {"github": ["https://github.com/o/r"], "startpage": []}, ["github", "startpage"])])
def test_a_search_whose_web_engines_answered_with_nothing_does_not_escalate(monkeypatch, engines, lists, first):
    # no web engine kept a hit: the global index answered, empty, and that is no failure
    asked = []
    _listing(monkeypatch, lists, asked)
    rt = SimpleNamespace(config=config(SEARCH_ESCALATION=["deep"]), http=None, breakers=None, cache=None)
    r = run(search.search(rt, "tokio runtime", "en", None, engines, 5, escalate=True))
    assert asked == first and "escalation" not in r.summary


@pytest.mark.parametrize("lang, engine", [("zh", "baidu"), ("ru", "yandex")])
def test_a_search_of_the_languages_own_engine_alone_does_not_escalate(monkeypatch, lang, engine):
    # it asked no engine of the global index, so none of them failed
    asked = []
    _listing(monkeypatch, {engine: ["https://news.example.com/1"]}, asked)
    rt = SimpleNamespace(config=config(SEARCH_ESCALATION=["deep"]), http=None, breakers=None, cache=None)
    r = run(search.search(rt, "car registrations 2020", lang, None, [engine], 5, escalate=True))
    assert asked == [engine] and "escalation" not in r.summary


def test_without_the_global_index_escalation_only_a_search_no_web_engine_answered_goes_on(monkeypatch):
    asked = []
    _listing(monkeypatch, {"baidu": ["https://news.example.com/1"], "google": ["https://stats.example.org/2020.html"]},
             asked)
    rt = SimpleNamespace(config=config(SEARCH_ESCALATION=["deep"], SEARCH_ESCALATION_GLOBAL_INDEX=False), http=None,
                         breakers=None, cache=None)
    r = run(search.search(rt, _ZH_LONG, "zh", None, None, 5, escalate=True))
    assert asked == ["baidu", "so360", "startpage", "duckduckgo"] and "escalation" not in r.summary
    asked.clear()
    _listing(monkeypatch, {"google": ["https://stats.example.org/2020.html"]}, asked)
    r = run(search.search(rt, _ZH_LONG, "zh", None, None, 5, escalate=True))
    # every web engine failed: that search goes on all the same
    assert asked == ["baidu", "so360", "startpage", "duckduckgo", "google", "yahoo", "bing"]
    assert r.summary.endswith("; escalation: every web engine asked failed; escalation deep: the deep set's google, "
                              "yahoo, bing were asked: 1 results")


@pytest.mark.parametrize("lists", [{"baidu": ["https://news.example.com/1"]}, {}])
def test_an_onion_search_beside_clear_web_engines_does_not_escalate(monkeypatch, lists):
    asked = []
    _listing(monkeypatch, lists, asked)
    rt = SimpleNamespace(config=config(SEARCH_ESCALATION=["deep"]), http=None, breakers=None, cache=None)
    r = run(search.search(rt, _ZH_LONG, "zh", None, ["onion", "baidu", "startpage"], 5, escalate=True))
    # whether baidu answered or every engine failed, the query stays off the rest of the clear web
    assert asked == ["ahmia", "darksearch", "notevil", "baidu", "startpage"] and "escalation" not in r.summary


def test_the_steps_run_in_order_until_searxng_answers(monkeypatch):
    _engines(monkeypatch, answer=set())
    order = []

    async def fake_browser(name, http, breakers, cfg, query, lang, region, n, params, budget):
        order.append(("browser", name))
        return [], EngineStatus(engine=f"browser:{name}", ok=False, count=0, note="browser: still a wall")

    async def fake_searxng(rt, query, lang, region, n, time_range, budget):
        order.append(("searxng", query))
        hit = Hit(title="tokio runtime docs", url="https://docs.rs/tokio")
        return ([("searxng:s.example", [hit])], [EngineStatus(engine="searxng:s.example", ok=True, count=1)], [])

    monkeypatch.setattr(engines_mod, "browser_run", fake_browser)
    monkeypatch.setattr(searxng, "search", fake_searxng)
    r = asyncio.run(search.search(_escalating_rt(), "tokio runtime", "en", None, ["startpage"], 5, escalate=True))
    assert order == [("browser", "startpage"), ("searxng", "tokio runtime")]
    assert [h.url for h in r.results] == ["https://docs.rs/tokio"] and r.results[0].engines == ["searxng:s.example"]
    assert [s.engine for s in r.engines] == ["startpage", "google", "duckduckgo", "brave", "yahoo", "bing",
                                             "marginalia", "wikipedia", "browser:startpage", "searxng:s.example"]
    assert r.summary.startswith("1 results from searxng:s.example; no answer from startpage, google")
    assert "; escalation browser: startpage's results page in the real browser: 0 results" in r.summary
    assert r.summary.endswith("; escalation searxng: 1 results from searxng:s.example")


def test_no_escalation_for_a_search_of_no_web_engine(monkeypatch):
    asked = []
    _engines(monkeypatch, answer=set(), asked=asked)
    rt = SimpleNamespace(config=config(), http=None, breakers=None, cache=None)
    r = asyncio.run(search.search(rt, "tokio", "en", None, ["github"], 5, escalate=True))
    assert asked == ["github"] and "escalation" not in r.summary


def test_a_step_without_its_time_is_named_not_begun(monkeypatch):
    _engines(monkeypatch, answer=set())
    rt = SimpleNamespace(config=config(SEARCH_ESCALATION=["browser"], SEARCH_ENGINE_DEADLINE_S=3), http=None,
                         breakers=None, cache=None)
    r = asyncio.run(search.search(rt, "tokio", "en", None, ["startpage"], 5, escalate=True))
    assert "; escalation browser: not tried, 3s were left of SEARCH_ENGINE_DEADLINE_S" in r.summary


_ONION = "http://" + "b" * 56 + ".onion/"
_PAGE_HITS = ("https://www.pinterest.com/pin/1", _ONION, "https://docs.python.org/3/")


@pytest.mark.parametrize("query, note, screened", [
    ("python -site:pinterest.com", "1 of 3 hits left out by the site and file type filters; 1 onion results left out",
     [[_ONION, "https://docs.python.org/3/"]]),
    ("python site:docs.python.org", "2 of 3 hits left out by the site and file type filters", [])])
def test_the_browser_step_holds_the_filters_and_the_screen_of_a_run(monkeypatch, query, note, screened):
    _engines(monkeypatch, answer=set())
    sent = []

    async def fake_browser(name, http, breakers, cfg, q, lang, region, n, params, budget):
        sent.append((name, q))
        return [Hit(title="python", url=u) for u in _PAGE_HITS], EngineStatus(engine=f"browser:{name}", ok=True, count=3)

    monkeypatch.setattr(engines_mod, "browser_run", fake_browser)
    rt = _escalating_rt(config(SEARCH_ESCALATION=["browser"]))
    r = run(search.search(rt, query, "zh", None, None, 5, escalate=True))
    # baidu takes no site: or -site:, so it got the words, and the operator holds here
    assert sent == [("baidu", "python")]
    assert [h.url for h in r.results] == ["https://docs.python.org/3/"]
    assert [(s.engine, s.note) for s in r.engines if s.engine.startswith("browser:")] == [("browser:baidu", note)]
    assert rt.onion.screened == screened


def test_the_searxng_step_holds_the_typed_operators_and_names_the_screen(monkeypatch):
    _engines(monkeypatch, answer=set())

    async def fake_searxng(rt, query, lang, region, n, time_range, budget):
        hits = [Hit(title="python", url=u) for u in _PAGE_HITS]
        return [("searxng:s.example", hits)], [EngineStatus(engine="searxng:s.example", ok=True, count=3)], []

    monkeypatch.setattr(searxng, "search", fake_searxng)
    rt = _escalating_rt(config(SEARCH_ESCALATION=["searxng"]))
    r = run(search.search(rt, "python -site:pinterest.com", "en", None, None, 5, escalate=True))
    assert [h.url for h in r.results] == ["https://docs.python.org/3/"]
    assert (r.engines[-1].engine, r.engines[-1].note) == (
        "searxng:s.example", "1 of 3 hits left out by the site and file type filters; 1 onion results left out")


def test_a_step_that_hangs_is_stopped_at_the_end_of_the_search(monkeypatch):
    _engines(monkeypatch, answer=set())

    async def hangs(name, http, breakers, cfg, query, lang, region, n, params, budget):
        await asyncio.sleep(3)

    monkeypatch.setattr(engines_mod, "browser_run", hangs)
    monkeypatch.setitem(search.STEP_MIN_S, "browser", 0.1)
    monkeypatch.setattr(search, "ESCALATION_MARGIN_S", 0.1)
    rt = _escalating_rt(config(SEARCH_ESCALATION=["browser", "searxng"], SEARCH_ENGINE_DEADLINE_S=0.6))
    started = time.monotonic()
    r = run(search.search(rt, "tokio", "en", None, ["startpage"], 5, escalate=True))
    assert time.monotonic() - started < 1.5
    assert r.summary.endswith("; escalation browser: stopped at the end of SEARCH_ENGINE_DEADLINE_S; "
                              "escalation searxng: not tried, 0s were left of SEARCH_ENGINE_DEADLINE_S")


def test_the_browser_step_of_a_search_whose_own_engines_answered_renders_the_global_index(monkeypatch):
    _listing(monkeypatch, {"baidu": ["https://news.example.com/1"]}, [])
    sent = []

    async def fake_browser(name, http, breakers, cfg, query, lang, region, n, params, budget):
        sent.append(name)
        hits = [Hit(title=query, url="https://stats.example.org/2020.html")]
        return hits, EngineStatus(engine=f"browser:{name}", ok=True, count=1)

    monkeypatch.setattr(engines_mod, "browser_run", fake_browser)
    rt = _escalating_rt(config(SEARCH_ESCALATION=["browser"]))
    r = run(search.search(rt, _ZH_LONG, "zh", None, None, 5, escalate=True))
    # baidu's and so360's pages come first among the language's engines, but neither is the global index
    assert sent == ["startpage"]
    assert [h.url for h in r.results] == ["https://news.example.com/1", "https://stats.example.org/2020.html"]
    assert r.summary.endswith("; escalation: every engine of the global index failed or found nothing (startpage, "
                              "duckduckgo) while baidu answered; escalation browser: startpage's results page in the "
                              "real browser: 1 results")


def test_the_browser_step_passes_over_a_resting_page_and_one_another_search_renders(monkeypatch):
    _engines(monkeypatch, answer=set())
    sent = []

    async def fake_browser(name, http, breakers, cfg, query, lang, region, n, params, budget):
        sent.append(name)
        return [Hit(title="tokio", url="https://tokio.rs/")], EngineStatus(engine=f"browser:{name}", ok=True, count=1)

    monkeypatch.setattr(engines_mod, "browser_run", fake_browser)
    rt = _escalating_rt(config(SEARCH_ESCALATION=["browser"]), busy={"browser:duckduckgo"},
                        resting={"browser:startpage": "blocked: the browser met captcha"})
    r = run(search.search(rt, "tokio", "en", None, ["startpage"], 5, escalate=True))
    assert sent == ["brave"] and [h.url for h in r.results] == ["https://tokio.rs/"]
    assert r.summary.endswith("; escalation browser: brave's results page in the real browser: 1 results; passed "
                              "over: startpage (resting 500s), duckduckgo (rendered for another search now)")


def test_weak_matches_are_an_answer_that_found_nothing_not_a_wall(monkeypatch):
    async def nearest(http, query, lang, region, n, params=None):
        return [{"title": "ZzzQuil Schlaf-Gummies", "url": "https://www.idealo.de/preisvergleich/1.html", "snippet": ""}]

    monkeypatch.setattr(engines_mod.MODULES["idealo"], "search", nearest)
    rt = SimpleNamespace(config=config(), http=None, breakers=QuietBreakers(), cache=NullCache())
    r = run(search.search(rt, "qxzqwvlkjh zzyq", "de", None, ["idealo"], 5))
    assert r.summary == "0 results from no engine; nothing found by idealo"


# -- search_many has one bound, the wait for a turn included -----------------------------

def test_search_many_ends_within_its_deadline_and_names_what_it_did_not_start(monkeypatch):
    limits = []

    async def slow(rt, query, *args, **kwargs):
        limits.append(rt.config.SEARCH_ENGINE_DEADLINE_S)
        await asyncio.sleep(0.3)
        return SearchReply(query=query, lang="en", region="", results=[], engines=[], summary="done")

    monkeypatch.setattr(search, "search", slow)
    monkeypatch.setattr(search, "SEARCH_START_MIN_S", 0.05)
    rt = SimpleNamespace(config=config(SEARCH_ENGINE_DEADLINE_S=60, ONION_SEARCH_DEADLINE_S=120))
    queries = [Query(query=f"q{i}") for i in range(4)]
    started = time.monotonic()
    replies = run(search.search_many(rt, queries, concurrency=1, deadline=0.5))
    assert time.monotonic() - started < 0.9
    late = ("not started within 0s: this call's 4 searches run 1 at a time and the others took the time; "
            "ask it again on its own or with fewer queries")
    assert [r.summary for r in replies] == ["done", "done", late, late]
    # each search's engines get what was left when it began: 0.5 s, then about 0.2
    assert 0.45 < limits[0] <= 0.5 and 0.1 < limits[1] < 0.25


# -- search ------------------------------------------------------------------------------

def _answering_engines(monkeypatch, answers, delay=0.0):
    async def fake_run(name, http, breakers, cache, cfg, query, lang, region, n, params=None):
        await asyncio.sleep(delay)
        hits = [Hit(title=u, url=u) for u in answers[name]]
        return hits, EngineStatus(engine=name, ok=True, count=len(hits))

    monkeypatch.setattr(engines_mod, "run", fake_run)


def test_the_time_note_reads_a_site_engine_by_its_carrier(monkeypatch):
    _answering_engines(monkeypatch, {"reddit": ["https://www.reddit.com/r/x/1"], "wikipedia": ["https://en.wikipedia.org/wiki/X"]})
    rt = SimpleNamespace(config=config(), http=None, breakers=None, cache=None)
    r = run(search.search(rt, "x", "en", None, ["reddit", "wikipedia"], 5, time="week"))
    assert "time=week not applied by wikipedia (no date filter there)" in r.summary
    assert "reddit (no date" not in r.summary and "by reddit" not in r.summary


def test_onion_hits_of_several_engines_are_screened_at_once(monkeypatch):
    onion_url = "http://" + "a" * 56 + ".onion/"
    _answering_engines(monkeypatch, {"bing": [onion_url], "brave": [onion_url + "b"]})

    class Onion:
        async def screen(self, hits, onion_engine):
            await asyncio.sleep(0.4)
            return [], f"{len(hits)} onion results left out"

    rt = SimpleNamespace(config=config(), http=None, breakers=None, cache=None, onion=Onion())
    started = time.monotonic()
    r = run(search.search(rt, "x", "en", None, ["bing", "brave"], 5))
    assert time.monotonic() - started < 0.7
    assert [(s.engine, s.note) for s in r.engines] == [("bing", "1 onion results left out"),
                                                        ("brave", "1 onion results left out")]


def test_merge_scores_a_page_once_per_engine():
    def hits(*urls):
        return [Hit(title=u, url=u) for u in urls]

    per_engine = [("a", hits("https://www.p.example.com/1", "https://p.example.com/1")),
                  ("b", hits("https://r1.example.com/", "https://q.example.com/")),
                  ("c", hits("https://r2.example.com/", "https://r3.example.com/", "https://q.example.com/"))]
    merged = search.merge(per_engine, 10)
    # q: two engines agree (1/2 + 1/3, x 1.5 = 1.25); p: one engine twice (1, not 1 + 1/2)
    assert merged[0].url == "https://q.example.com/"
    assert [h.engines for h in merged if "p.example" in h.url] == [["a"]]


# -- site engines and bounded runtimes ---------------------------------------------------

def test_time_reaches_a_site_engine_through_its_carrier(monkeypatch):
    seen = {}

    async def fake_run(name, http, breakers, cache, cfg, query, lang, region, n, params=None):
        seen[name] = params
        return [], EngineStatus(engine=name, ok=True, count=0)

    monkeypatch.setattr(engines_mod, "run", fake_run)
    rt = SimpleNamespace(config=config(), http=None, breakers=None, cache=None)
    asyncio.run(search.search(rt, "tokio runtime", "en", "us", ["reddit", "wikipedia"], 5, time="week"))
    assert seen == {"reddit": {"time": "week"}, "wikipedia": None}


def test_a_bounded_runtime_owns_its_flights_as_the_runtime_it_wraps():
    rt = SimpleNamespace(config=config())
    assert search.flight_owner(_Bounded(rt, config())) == id(rt) == search.flight_owner(rt)
