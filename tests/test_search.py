"""offline tests of search.py: languages, engine names, sites, operators,
merging (a paper once, by its doi), deadlines, the escalation when no
engine, or no engine of the global index, answers.
run: uv run --frozen pytest -q tests/test_search.py"""

import asyncio
import json
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

from tests.helpers import NullCache, OpenBreakers, QuietBreakers, calls_of, config, run
from weltsuche import engines as engines_mod
from weltsuche import net, onion, search, searxng
from weltsuche.models import EngineStatus, Hit, Query, SearchReply, bare_doi, reply_json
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
    rt = SimpleNamespace(config=cfg or config(), http=None, breakers=OpenBreakers(), cache=None)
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
    assert calls_of(r.next) == [("search", {"queries": [{"query": "asyncio taskgroup", "lang": "en", "region": "us"}]})]


def test_unknown_name_beside_a_known_one(calls):
    r = run_search("asyncio taskgroup", "en", ["github", "zzqqx"])
    assert [c[0] for c in calls] == ["github"]
    left = {s.engine: s.note for s in r.engines if not s.ok}
    assert left["zzqqx"].startswith("no engine or set named 'zzqqx'; sets: code, ")


def test_wikipedia_left_out_of_long_default_queries(calls):
    r = run_search("best budget headphones for running", "en")
    assert "wikipedia" not in [c[0] for c in calls] and "startpage" in [c[0] for c in calls]
    # a short status, and no "left out" in the summary
    note = {s.engine: s.note for s in r.engines}["wikipedia"]
    assert note == "not asked: it finds only pages holding every word, so only queries of at most 4 words"
    assert "wikipedia" not in r.summary
    calls.clear()
    run_search("best budget headphones for running", "en", ["wikipedia"])
    assert [c[0] for c in calls] == ["wikipedia"]
    calls.clear()
    run_search("best headphones", "en")
    assert "wikipedia" in [c[0] for c in calls]


@pytest.mark.parametrize("fallback", [False, True])
def test_site_alias_has_only_its_actual_providers_vote(monkeypatch, fallback):
    async def provider(http, query, *args, **kwargs):
        rows = [dict(title="orchid care", url="https://example.org/care"),
                dict(title="orchid photos", url="https://docs.example.org/photos")]
        return rows[1:] if query.startswith("site:") else rows

    async def unavailable(*args, **kwargs):
        return [dict(title="ignored site", url="https://elsewhere.example.org/wrong")]

    carrier = "brave" if fallback else "startpage"
    monkeypatch.setattr(engines_mod.MODULES[carrier], "search", provider)
    if fallback:
        monkeypatch.setattr(engines_mod.MODULES["startpage"], "search", unavailable)
        monkeypatch.setattr(engines_mod, "FALLBACK_CARRIERS", ("brave",))
    cfg = config(SITE_ENGINES={"manuals": ("startpage", "docs.example.org")}, SEARCH_ESCALATION=[])
    rt = SimpleNamespace(config=cfg, http=None, breakers=QuietBreakers(), cache=NullCache())
    reply = run(search.search(rt, "orchid care", engines_arg=[carrier, "manuals"]))
    assert [h.title for h in reply.results] == ["orchid care", "orchid photos"]
    assert reply.results[1].engines == [carrier, "manuals"]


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
    rt = SimpleNamespace(config=config(SEARCH_ENGINE_DEADLINE_S=0.3), http=None, breakers=OpenBreakers(), cache=None)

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
    rt = SimpleNamespace(config=config(SEARCH_ENGINE_DEADLINE_S=0.3), http=None, breakers=OpenBreakers(), cache=None)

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


def test_saturated_engine_can_answer_from_cache_without_a_new_request(monkeypatch):
    class Cache:
        async def get(self, key, ttl):
            if "|warm|" in key:
                return [{"url": "https://example.org/cached", "title": "warm"}]
            return None

    requested = []
    started = asyncio.Event()
    done = asyncio.Event()

    async def hold(name, http, breakers, cache, cfg, query, *args):
        requested.append(query)
        if len(requested) == 16:
            started.set()
        await done.wait()
        return [], EngineStatus(engine=name, ok=True, count=0)

    monkeypatch.setattr(engines_mod, "run", hold)
    rt = SimpleNamespace(config=config(), http=None, breakers=OpenBreakers(), cache=Cache())

    async def all_busy():
        tasks = [asyncio.create_task(search.search(rt, f"busy{i}", engines_arg=["google"])) for i in range(16)]
        try:
            await asyncio.wait_for(started.wait(), 2)
            warm = await asyncio.wait_for(search.search(rt, "warm", engines_arg=["google"]), 2)
            cold = await asyncio.wait_for(search.search(rt, "cold", engines_arg=["google"]), 2)
            return warm, cold
        finally:
            done.set()
            await asyncio.gather(*tasks)

    warm, cold = run(all_busy())
    assert warm.engines[0].cached and [h.title for h in warm.results] == ["warm"]
    assert not cold.results and cold.engines[0].note.startswith("rate limited here:")
    assert len(requested) == 16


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


@pytest.mark.parametrize("engine", ["gdelt", "crossref", "openalex", "google_news", "bing_images", "scielo", "bing",
                                    "google"])
def test_none_answered_names_no_site_search_where_the_hits_are_on_other_sites(monkeypatch, engine):
    # gdelt's hits are the outlets' articles, crossref's doi.org links, a web
    # engine's any site: site:gdeltproject.org or site:bing.com finds none of them
    _failing(monkeypatch)
    r = run_search("rust async", "en", [engine])
    assert r.engines[0].engine == engine and not r.engines[0].ok
    assert "site:" not in r.summary
    # a name there that is no engine (a typo, a renamed module) would hold for nothing
    assert search.HITS_ELSEWHERE <= set(engines_mod.MODULES)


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
    rt = SimpleNamespace(config=config(), http=None, breakers=OpenBreakers(), cache=None)
    r = asyncio.run(search.search(rt, "耳机 评测", "zh", None, ["baidu", "startpage"], 10, sites=["zhihu.com"]))
    # baidu answers site: with a captcha: it gets the words, and its hits are filtered here instead;
    # startpage was sent the site:, and its hit off the site is left out all the same
    assert "site:" not in sent["baidu"] and "site:zhihu.com" in sent["startpage"]
    by = {s.engine: s.note for s in r.engines}
    assert by["baidu"].endswith("; 1 of 2 hits left out by the site and file type filters")
    assert by["startpage"] == ("1 of 2 hits left out by the site and file type filters; "
                               "startpage ignored site: for 1 of them")
    assert r.summary.endswith("; 2 hits left out by the site and file type filters (see engines); "
                              "site: ignored by startpage")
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
    rt = SimpleNamespace(config=config(), http=None, breakers=OpenBreakers(), cache=None)
    r = run(search.search(rt, query, "en", None, [engine], 5, **filters))
    assert [h.url for h in r.results] == kept
    assert r.engines[0].note == note


def test_a_typed_site_wikipedia_leaves_out_keeps_its_articles(monkeypatch):
    # its dialect searches its own articles: a typed site: would drop every hit
    _answering_engines(monkeypatch, {"wikipedia": ["https://en.wikipedia.org/wiki/Salt"]})
    rt = SimpleNamespace(config=config(), http=None, breakers=OpenBreakers(), cache=None)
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
    assert search.normalize_url(pdf + "?utm_source=feed") == search.normalize_url(pdf)
    assert search.normalize_url(pdf + "?v=2") != search.normalize_url(pdf + "?v=1")
    # pages keep their query, blank keys included (wikis name pages so)
    assert search.normalize_url("https://w.org/wiki.pl?Main_Page") != search.normalize_url("https://w.org/wiki.pl?Other")
    assert search.normalize_url("https://github.com/o/r/blob/main/README.md?plain=1").endswith("?plain=1")
    assert search.normalize_url("https://m.example.com/a/?utm_source=x") == "example.com/a"


def test_distinct_documents_are_not_mobile_or_tracking_aliases():
    urls = ["https://m.example/api", "https://example/api",
            "https://example.org/download.pdf?model=ABC", "https://example.org/download.pdf?model=XYZ",
            "https://example.org/download.pdf?model=ABC&lang=de", "https://example.org/file?_gallery=1",
            "https://example.org/file?_gallery=2"]
    hits = [Hit(title="manual", url=u) for u in [*urls, urls[2] + "&gclid=tracking"]]
    assert [h.url for h in search.merge([("google", hits)], 10)] == urls


@pytest.mark.parametrize("missing", [False, True])
@pytest.mark.parametrize("suffix", ["co.uk", "github.io"])
def test_mobile_labels_in_the_registrable_domain_keep_independent_votes(monkeypatch, suffix, missing):
    if missing:
        monkeypatch.setattr(search.browser, "_public_suffix_list", lambda: None)
    first = Hit(title="manual", url=f"https://docs.m.{suffix}/api")
    second = Hit(title="manual", url=f"https://docs.{suffix}/api")
    merged = search.merge([("google", [first]), ("brave", [second])], 2)
    assert [(h.url, h.engines) for h in merged] == [(first.url, ["google"]), (second.url, ["brave"])]


def test_tracking_families_mobile_labels_and_blank_document_keys_merge():
    pairs = [("https://www.bilibili.com/video/BV1xx411c7mD?spm_id_from=333.1007.tianma.1-1-1.click",
              "https://www.bilibili.com/video/BV1xx411c7mD"),
             ("https://example.org/a?_ga_ABC=1&id=7", "https://example.org/a?id=7"),
             ("https://post.m.smzdm.com/p/a1b2c3/", "https://post.smzdm.com/p/a1b2c3/"),
             ("https://docs.mobile.example.org/api", "https://docs.example.org/api"),
             ("https://example.org/x.pdf?s", "https://example.org/x.pdf")]
    assert [search.normalize_url(a) for a, _ in pairs] == [search.normalize_url(b) for _, b in pairs] == [
        "bilibili.com/video/BV1xx411c7mD", "example.org/a?id=7", "post.smzdm.com/p/a1b2c3", "docs.example.org/api",
        "example.org/x.pdf"]
    hits = [Hit(title="manual", url=u) for pair in pairs for u in pair]
    assert [h.url for h in search.merge([("google", hits)], 10)] == [a for a, _ in pairs]


def test_a_private_searxng_adds_no_agreement_to_the_hits_it_repeats():
    copied = Hit(title="copied", url="https://example.org/copy")
    original = Hit(title="original", url="https://example.org/original")
    alone = Hit(title="alone", url="https://example.org/alone")
    hits = search.merge([("google", [copied]), ("searxng_local", [copied, alone]), ("brave", [original]),
                         ("bing", [original])], 5)
    # original: brave 1 + bing 1, two indexes; copied: google's 1 alone; alone: searxng's 1/2
    assert [h.title for h in hits] == ["original", "copied", "alone"]
    assert hits[1].engines == ["google", "searxng_local"]


def test_agreement_counts_distinct_indexes_and_keeps_each_engine():
    repeats = Hit(title="copied", url="https://example.org/copy")
    independent = Hit(title="original", url="https://example.org/original")
    hits = search.merge([("google", [repeats]), ("startpage", [repeats]), ("ecosia", [repeats]),
                         ("browser:google", [repeats]), ("brave", [independent]), ("bing", [independent])], 5)
    assert [h.title for h in hits] == ["original", "copied"]
    assert hits[1].engines == ["google", "startpage", "ecosia", "browser:google"]


def test_highest_rank_per_index_counts_even_if_it_arrives_last():
    target = Hit(title="winner", url="https://example.org/1")
    other = Hit(title="other", url="https://example.org/2")
    hits = search.merge([("google", [other, target]), ("startpage", [target])], 5, {"startpage": 1.2})
    assert hits[0].title == "winner"


def test_failed_provider_keeps_healthy_sibling(monkeypatch):
    async def fail_one(name, *args):
        if name == "brave":
            raise TypeError("broken provider")
        return [Hit(title="found", url="https://example.org/")], EngineStatus(engine=name, ok=True, count=1)

    monkeypatch.setattr(engines_mod, "run", fail_one)
    rt = SimpleNamespace(config=config(), http=None, breakers=OpenBreakers(), cache=None)
    r, = run(search.search_many(rt, [Query(query="keyword", engines=["google", "brave"])]))
    assert [h.title for h in r.results] == ["found"]
    assert [(s.engine, s.ok) for s in r.engines] == [("google", True), ("brave", False)]
    assert "TypeError" in r.engines[1].note


def test_cancelled_engine_is_not_a_provider_error(monkeypatch):
    async def cancelled(*args):
        raise asyncio.CancelledError

    monkeypatch.setattr(engines_mod, "run", cancelled)
    with pytest.raises(asyncio.CancelledError):
        run_search("q", "en", ["google"])


def test_grace_deadline_does_not_spin_after_an_engine_sends(monkeypatch):
    waits = []

    async def probe():
        loop = asyncio.get_running_loop()
        fast, slow = loop.create_future(), loop.create_future()
        fast.set_result("first")
        progress = net.Progress()
        progress.queued()
        search._PROGRESS[slow] = progress

        async def watch(tasks, timeout):
            waits.append(timeout)
            if len(waits) == 1:
                # sent before the grace expired but still in flight when the poll awakens
                progress.sent()
                await asyncio.sleep(0.03)
            else:
                slow.set_result("second")

        monkeypatch.setattr(asyncio, "wait", watch)
        return await search._await_runs([(fast, (10, "X")), (slow, (10, "X"))], 0.01)

    assert run(probe()) == ["first", "second"]
    assert len(waits) == 2 and waits[-1] > 0


def test_search_engine_deadline(monkeypatch):
    async def fake_run(name, http, breakers, cache, cfg, query, lang, region, n, params=None):
        if name == "slow":
            await asyncio.sleep(5)
        return [Hit(title="t " + query, url=f"https://{name}.org/{query}")], EngineStatus(engine=name, ok=True, count=1)

    monkeypatch.setattr(engines_mod, "run", fake_run)
    # search answers a name that is no engine itself, without engines.run
    for name in ("fast", "slow"):
        monkeypatch.setitem(engines_mod.MODULES, name, SimpleNamespace(NAME=name, HOME=""))
    rt = SimpleNamespace(config=config(SEARCH_ENGINE_DEADLINE_S=0.3), http=None, breakers=OpenBreakers(), cache=None)
    r = asyncio.run(search.search(rt, "q", "en", None, ["fast", "slow"], 5))
    notes = {s.engine: s for s in r.engines}
    assert notes["fast"].ok and not notes["slow"].ok and "timed out" in notes["slow"].note
    assert [h.url for h in r.results] == ["https://fast.org/q"]


# -- next calls --------------------------------------------------------------------------

def test_a_search_no_engine_answered_names_its_next_calls(monkeypatch):
    _engines(monkeypatch, answer=set())
    rt = SimpleNamespace(config=config(SEARCH_ESCALATION=[]), http=None, breakers=OpenBreakers(), cache=None)
    r = asyncio.run(search.search(rt, "tokio runtime", "en", None, None, 5))
    assert r.results == []
    assert calls_of(r.next) == [("search", {"queries": [{"query": "tokio runtime", "lang": "en", "region": "us",
                                                          "engines": ["deep"], "max_results": 5}]}),
                                ("suggest", {"query": "tokio runtime", "lang": "en", "region": "us"})]


@pytest.mark.parametrize("region", ["at", "all"])
def test_search_retry_can_be_replayed_with_the_original_constraints(monkeypatch, region):
    _engines(monkeypatch, answer=set())
    rt = SimpleNamespace(config=config(SEARCH_ESCALATION=[]), http=None, breakers=OpenBreakers(), cache=None)
    request = Query(query="manual", region=region, lang="de", sites=["example.org"], exclude_sites=["ads.example.org"],
                    time="day", filetype="pdf", params={"sort": "date"}, max_results=2)
    reply, = run(search.search_many(rt, [request]))
    assert [c.tool for c in reply.next] == ["site_search", "find_files", "search", "search"]
    retry = reply.next[3]
    assert Query(**retry.args["queries"][0]) == request.model_copy(update={"engines": ["deep"]})


@pytest.mark.parametrize("given, carried", [("weekly", None), (" Day ", "day")])
def test_a_retry_carries_the_time_the_search_used(monkeypatch, given, carried):
    _engines(monkeypatch, answer=set())
    rt = SimpleNamespace(config=config(SEARCH_ESCALATION=[]), http=None, breakers=OpenBreakers(), cache=None)
    reply = run(search.search(rt, "manual", "de", time=given))
    retry, = [c for c in reply.next if c.args.get("queries", [{}])[0].get("engines") == ["deep"]]
    assert retry.args["queries"][0].get("time") == carried


@pytest.mark.parametrize("value, expected", [("Week", "week"), ("weekly", None), (1, None)])
def test_search_retry_only_promotes_valid_time_params(monkeypatch, value, expected):
    _engines(monkeypatch, answer=set())
    rt = SimpleNamespace(config=config(SEARCH_ESCALATION=[]), http=None, breakers=OpenBreakers(), cache=None)
    request = Query(query="manual", lang="de", params={"time": value})
    reply, = run(search.search_many(rt, [request]))
    retries = [Query(**c.args["queries"][0]) for c in reply.next if c.tool == "search"]
    assert [(q.lang, q.params, q.time) for q in retries] == [
        ("de", None, None), ("de", request.params, expected), ("en", request.params, expected)]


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
    assert [s.engine for s in r.engines][-1] == "wikipedia" and r.engines[-1].note.startswith("not asked")
    assert calls_of(r.next) == [("suggest", {"query": "obscure five word query here", "lang": "en", "region": "us"})]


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
    _engines(monkeypatch, answer={"bing"}, asked=asked)
    rt = _escalating_rt(config(SEARCH_ESCALATION=["deep"]))
    # a tool that plans its engines (dork_search, find_files) calls search on its own
    r = run(search.search(rt, "tokio runtime", "en", None, ["startpage"], 5))
    assert asked == ["startpage"] and "escalation" not in r.summary
    asked.clear()
    (r,) = run(search.search_many(rt, [Query(query="tokio runtime", lang="en", engines=["startpage"])]))
    assert asked == ["startpage", "google", "ecosia", "duckduckgo", "brave", "yahoo", "bing", "wikipedia"]
    assert [h.url for h in r.results] == ["https://bing.org/a"]


def test_every_web_engine_failed_asks_the_deep_set(monkeypatch):
    asked = []
    _engines(monkeypatch, answer={"bing"}, asked=asked)
    rt = SimpleNamespace(config=config(SEARCH_ESCALATION=["deep"]), http=None, breakers=OpenBreakers(), cache=None)
    r = asyncio.run(search.search(rt, "tokio runtime", "en", None, None, 5, escalate=True))
    assert asked == ["google", "startpage", "ecosia", "duckduckgo", "brave", "yahoo", "wikipedia", "bing"]
    assert [h.url for h in r.results] == ["https://bing.org/a"] and r.results[0].engines == ["bing"]
    assert r.summary.endswith("; escalation: every web engine asked failed; escalation deep: the deep set's bing were "
                              "asked: 1 results")
    assert r.next == []


_TOO_LONG = "not asked: it finds only pages holding every word, so only queries of at most 4 words"


@pytest.mark.parametrize("engines, sent, wikipedia, step", [
    # the defaults and the deep set leave wikipedia out themselves; a search
    # of startpage alone never had it among its engines
    (None, ["google", "startpage", "ecosia", "duckduckgo", "brave", "yahoo", "bing"], [_TOO_LONG],
     "the deep set's bing were asked: 0 results"),
    (["deep"], ["startpage", "google", "ecosia", "duckduckgo", "brave", "yahoo", "bing"], [_TOO_LONG],
     "every engine of the deep set was asked already"),
    (["startpage"], ["startpage", "google", "ecosia", "duckduckgo", "brave", "yahoo", "bing"], [],
     "the deep set's google, ecosia, duckduckgo, brave, yahoo, bing were asked: 0 results")])

def test_the_deep_step_leaves_wikipedia_out_of_a_long_query_as_the_deep_set_does(monkeypatch, engines, sent,
                                                                                  wikipedia, step):
    asked = []
    _engines(monkeypatch, answer=set(), asked=asked)
    rt = SimpleNamespace(config=config(SEARCH_ESCALATION=["deep"]), http=None, breakers=OpenBreakers(), cache=None)
    r = run(search.search(rt, "obscure five word query here", "en", None, engines, 5, escalate=True))
    assert asked == sent
    assert [s.note for s in r.engines if s.engine == "wikipedia"] == wikipedia
    assert f"; escalation: every web engine asked failed; escalation deep: {step}" in r.summary
    # the deep set asked again would ask nothing this search did not
    assert calls_of(r.next) == [("suggest", {"query": "obscure five word query here", "lang": "en", "region": "us"})]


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
# answer, and bing lists the page those two miss
_ZH_LONG = "国民经济和社会发展统计公报 民用汽车保有量"
_ZH = {"baidu": ["https://news.example.com/1", "https://video.example.com/2"], "so360": ["https://news.example.com/1"],
       "bing": ["https://stats.example.org/2020.html", "https://news.example.com/1"], "wikipedia": []}


@pytest.mark.parametrize("query, first, answered", [
    # the long query leaves wikipedia out; the short one asks it, and its
    # empty answer is no answer of the global index
    (_ZH_LONG, ["baidu", "so360", "google", "startpage", "duckduckgo"], "baidu, so360"),
    ("汽车保有量", ["baidu", "so360", "google", "startpage", "duckduckgo", "wikipedia"], "baidu, so360, wikipedia")])
def test_a_search_whose_global_index_failed_asks_it_beside_the_languages_own(monkeypatch, query, first, answered):
    asked = []
    _listing(monkeypatch, _ZH, asked)
    rt = SimpleNamespace(config=config(SEARCH_ESCALATION=["deep"]), http=None, breakers=OpenBreakers(), cache=None)
    r = run(search.search(rt, query, "zh", None, None, 5, escalate=True))
    # the deep set's engines of the global index only: wikipedia is not one
    assert asked == [*first, "yahoo", "bing"]
    # baidu's and so360's hits stay, merged with bing's
    assert [(h.url, h.engines) for h in r.results] == [
        ("https://news.example.com/1", ["baidu", "so360", "bing"]),
        ("https://stats.example.org/2020.html", ["bing"]),
        ("https://video.example.com/2", ["baidu"])]
    assert r.summary.endswith(f"; escalation: every engine of the global index failed or found nothing (google, "
                              f"startpage, duckduckgo) while {answered} answered; escalation deep: the deep set's yahoo, bing "
                              f"were asked: 2 results")


def test_no_escalation_while_an_engine_of_the_global_index_answers(monkeypatch):
    asked = []
    _listing(monkeypatch, {"baidu": ["https://news.example.com/1"], "startpage": ["https://stats.example.org/a"]}, asked)
    rt = SimpleNamespace(config=config(SEARCH_ESCALATION=["deep"]), http=None, breakers=OpenBreakers(), cache=None)
    r = run(search.search(rt, _ZH_LONG, "zh", None, None, 5, escalate=True))
    assert asked == ["baidu", "so360", "google", "startpage", "duckduckgo"] and "escalation" not in r.summary


@pytest.mark.parametrize("lists, sites, results", [
    # startpage's captcha, and duckduckgo's empty page for a client it distrusts
    ({"duckduckgo": [], "baidu": ["https://news.example.com/1"]}, None,
     ["https://news.example.com/1", "https://stats.example.org/2020.html"]),
    # startpage's only hit is off the site and left out; google and duckduckgo are walled
    ({"startpage": ["https://news.example.com/1"], "baidu": ["https://stats.example.org/a", "https://news.example.com/1"]},
     ["stats.example.org"], ["https://stats.example.org/a", "https://stats.example.org/2020.html"])])
def test_an_engine_of_the_global_index_that_kept_no_hit_is_no_answer(monkeypatch, lists, sites, results):
    asked = []
    _listing(monkeypatch, {**lists, "bing": ["https://stats.example.org/2020.html"]}, asked)
    rt = SimpleNamespace(config=config(SEARCH_ESCALATION=["deep"]), http=None, breakers=OpenBreakers(), cache=None)
    r = run(search.search(rt, _ZH_LONG, "zh", None, None, 5, sites=sites, escalate=True))
    assert asked == ["baidu", "so360", "google", "startpage", "duckduckgo", "yahoo", "bing"]
    assert [h.url for h in r.results] == results
    assert r.summary.endswith("; escalation: every engine of the global index failed or found nothing (google, "
                              "startpage, duckduckgo) while baidu answered; escalation deep: the deep set's yahoo, bing were "
                              "asked: 1 results")


@pytest.mark.parametrize("engines, lists, first", [
    (None, {"google": [], "startpage": [], "ecosia": [], "duckduckgo": [], "brave": [], "yahoo": [], "wikipedia": []},
     ["google", "startpage", "ecosia", "duckduckgo", "brave", "yahoo", "wikipedia"]),
    (["github", "startpage"], {"github": ["https://github.com/o/r"], "startpage": []}, ["github", "startpage"])])
def test_a_search_whose_web_engines_answered_with_nothing_does_not_escalate(monkeypatch, engines, lists, first):
    # no web engine kept a hit: the global index answered, empty, and that is no failure
    asked = []
    _listing(monkeypatch, lists, asked)
    rt = SimpleNamespace(config=config(SEARCH_ESCALATION=["deep"]), http=None, breakers=OpenBreakers(), cache=None)
    r = run(search.search(rt, "tokio runtime", "en", None, engines, 5, escalate=True))
    assert asked == first and "escalation" not in r.summary


def test_mixed_empty_and_failed_defaults_try_one_other_index(monkeypatch):
    asked = []
    _listing(monkeypatch, {"google": [], "bing": ["https://example.org/result"]}, asked)
    rt = _escalating_rt(config(SEARCH_ESCALATION=["deep"]))
    r, = run(search.search_many(rt, [Query(query="sample technical manual for printers", lang="en")]))
    assert [h.url for h in r.results] == ["https://example.org/result"]
    assert asked.count("bing") == 1 and "partial" in r.summary
    asked.clear()
    r, = run(search.search_many(rt, [Query(query="sample manual", lang="en", engines=["google", "brave"])]))
    assert not r.results and asked == ["google", "brave"]


@pytest.mark.parametrize("deadline", [3, 30])
def test_automatic_lookup_uses_the_remaining_web_budget_once(monkeypatch, deadline):
    from weltsuche import discovery

    budgets = []

    async def lookup(rt, query, lang, region, mode, *args, automatic, budget):
        assert automatic
        budgets.append((mode, budget))

    monkeypatch.setattr(discovery, "lookup", lookup)
    _listing(monkeypatch, {}, [])
    rt = _escalating_rt(config(ENGINES_BY_LANG={"*": ["google"]}, SEARCH_ENGINE_DEADLINE_S=deadline,
                               LOCAL_SEARXNG_PORT=0))
    rt.corpus = SimpleNamespace(sources={})
    run(search.search(rt, "orchid care", "en", discover=True))
    (mode, budget), = budgets
    assert mode == "docs" and 0 < budget <= min(8, deadline)


def test_partial_coverage_uses_the_first_available_independent_index(monkeypatch):
    seen = []

    async def replies(name, http, breakers, cache, cfg, query, lang, region, n, params=None):
        seen.append((name, region))
        return [], EngineStatus(engine=name, ok=name != "yandex", count=0)

    monkeypatch.setattr(engines_mod, "run", replies)
    cfg = config(ENGINES_BY_LANG={"*": ["google", "yandex"]}, SEARCH_ESCALATION=["deep"],
                 ENGINE_SETS={"deep": {"*": ["google", "yandex", "brave", "bing", "yahoo"]}})
    rt = _escalating_rt(cfg, resting={"brave": "http 429"})
    run(search.search(rt, "manual", "de", "all", escalate=True))
    assert seen == [("google", ""), ("yandex", ""), ("bing", "")]


def test_disabled_global_escalation_spends_no_time_on_partial_coverage(monkeypatch):
    seen = {}

    async def replies(name, http, breakers, cache, cfg, *args):
        seen[name] = cfg.SEARCH_ENGINE_DEADLINE_S
        return [], EngineStatus(engine=name, ok=name == "google", count=0)

    monkeypatch.setattr(engines_mod, "run", replies)
    cfg = config(ENGINES_BY_LANG={"*": ["google", "brave"]}, SEARCH_ESCALATION=["deep"],
                 SEARCH_ESCALATION_GLOBAL_INDEX=False, SEARCH_ENGINE_DEADLINE_S=30)
    run_search("manual", "en", cfg=cfg, escalate=True)
    assert seen == {"google": 30, "brave": 30}


@pytest.mark.parametrize("spares", [["startpage"], ["startpage", "bing", "yahoo"]])
def test_partial_coverage_skips_mirrors_and_stays_within_budget(monkeypatch, spares):
    seen = {}

    async def replies(name, http, breakers, cache, cfg, query, lang, region, n, params=None):
        seen[name] = cfg.SEARCH_ENGINE_DEADLINE_S
        return [], EngineStatus(engine=name, ok=name != "brave", count=0)

    monkeypatch.setattr(engines_mod, "run", replies)
    cfg = config(ENGINES_BY_LANG={"*": ["google", "brave"]}, SEARCH_ESCALATION=["deep"],
                 ENGINE_SETS={"deep": {"*": ["google", "brave", *spares]}}, SEARCH_ENGINE_DEADLINE_S=30)
    reply = run_search("manual", "en", cfg=cfg, escalate=True)
    assert "partial coverage" in reply.summary
    assert list(seen) == (["google", "brave", "bing"] if "bing" in spares else ["google", "brave"])
    assert seen["google"] == seen["brave"] == 30 - search.STEP_MIN_S["deep"] - search.ESCALATION_MARGIN_S
    if "bing" in seen:
        assert 0 < seen["bing"] < 30


_STATS = "https://stats.example.org/2019.pdf"
_OFF = ["https://tax.example.net/form.pdf", "https://news.example.com/salt"]
_DEEP_EN = "startpage, ecosia, duckduckgo, brave, yahoo, bing, wikipedia"


@pytest.mark.parametrize("engine, filters, listed, results, ops", [
    ("google", {"sites": ["stats.example.org"]}, _OFF, [_STATS], "site:"),
    # an unresolved redirect stays, its page unknown; every hit whose page is known was off the site
    ("google", {"sites": ["stats.example.org"]}, [*_OFF, "https://www.google.com/url?q=tok"],
     ["https://www.google.com/url?q=tok", _STATS], "site:"),
    ("brave", {"exclude_sites": ["tax.example.net"]}, _OFF[:1], [_STATS], "-site:")])
def test_an_engine_that_ignored_the_site_operators_on_every_hit_counts_as_failed(monkeypatch, engine, filters,
                                                                                 listed, results, ops):
    asked = []
    _listing(monkeypatch, {engine: listed, "bing": [_STATS]}, asked)
    rt = SimpleNamespace(config=config(SEARCH_ESCALATION=["deep"]), http=None, breakers=OpenBreakers(), cache=None)
    r = run(search.search(rt, "salt intake survey", "en", None, [engine], 5, escalate=True, **filters))
    deep = [e for e in ["startpage", "google", "ecosia", "duckduckgo", "brave", "yahoo", "bing", "wikipedia"] if e != engine]
    assert asked == [engine, *deep]
    assert [h.url for h in r.results] == results
    assert (f"; {ops} ignored by {engine}; escalation: every web engine asked failed or ignored the site operators "
            f"({engine}); escalation deep: the deep set's {', '.join(deep)} were asked: 1 results") in r.summary


def test_a_search_only_an_engine_that_ignored_site_answered_does_not_name_the_deep_set_next(monkeypatch):
    _listing(monkeypatch, {"google": _OFF}, [])
    rt = SimpleNamespace(config=config(SEARCH_ESCALATION=["deep"]), http=None, breakers=OpenBreakers(), cache=None)
    r = run(search.search(rt, "salt intake survey", "en", None, ["google"], 5, sites=["stats.example.org"],
                          escalate=True))
    assert r.results == []
    assert r.summary == ("0 results from no engine; nothing found by google; no answer from startpage, ecosia, duckduckgo, brave, "
                         "yahoo, bing, wikipedia (see engines); searched as 'salt intake survey "
                         "site:stats.example.org' on the web engines; 2 hits left out by the site and file type filters "
                         "(see engines); site: ignored by google; escalation: every web engine asked failed or ignored "
                         f"the site operators (google); escalation deep: the deep set's {_DEEP_EN} were asked: 0 results")
    # the deep set was asked in the escalation: the leads keep the site or drop the filter
    assert calls_of(r.next) == [("site_search", {"site": "stats.example.org", "query": "salt intake survey"}),
                                ("search", {"queries": [{"query": "salt intake survey", "lang": "en", "region": "us"}]}),
                                ("suggest", {"query": "salt intake survey", "lang": "en", "region": "us"})]


@pytest.mark.parametrize("listed", [
    # one hit on the site: it took the operator for that one
    [_STATS, _OFF[0]],
    # only unresolved redirects: their pages are unknown
    ["https://www.google.com/url?q=a", "https://www.google.com/url?q=b"]])
def test_an_engine_with_a_hit_that_holds_the_site_operators_is_no_failure(monkeypatch, listed):
    asked = []
    _listing(monkeypatch, {"google": listed}, asked)
    rt = SimpleNamespace(config=config(SEARCH_ESCALATION=["deep"]), http=None, breakers=OpenBreakers(), cache=None)
    r = run(search.search(rt, "salt intake survey", "en", None, ["google"], 5, sites=["stats.example.org"],
                          escalate=True))
    assert asked == ["google"] and "escalation" not in r.summary


def test_the_summary_counts_the_hits_the_deep_step_left_out_and_who_ignored_site(monkeypatch):
    # the defaults rest; in the deep step bing lists a pdf off site: (the salt eval's nta.go.jp)
    _listing(monkeypatch, {"bing": [_OFF[0], _STATS]}, [])
    rt = SimpleNamespace(config=config(SEARCH_ESCALATION=["deep"]), http=None, breakers=OpenBreakers(), cache=None)
    r = run(search.search(rt, "salt intake survey", "en", None, None, 5, sites=["stats.example.org"], escalate=True))
    assert [h.url for h in r.results] == [_STATS]
    assert r.summary == ("1 results from bing; no answer from google, startpage, ecosia, duckduckgo, brave, yahoo, wikipedia "
                         "(see engines); searched as 'salt intake survey site:stats.example.org' on the web engines; 1 hits "
                         "left out by the site and file type filters (see engines); site: ignored by bing; escalation: "
                         "every web engine asked failed; escalation deep: the deep set's bing were asked: 1 results")


def test_the_summary_names_each_site_operator_with_the_engines_that_ignored_it(monkeypatch):
    _answering_engines(monkeypatch, {
        "google": ["https://docs.example.org/a", "https://other.example.net/b"],
        "brave": ["https://docs.example.org/c", "https://old.docs.example.org/d"],
        "bing": ["https://other.example.net/e", "https://old.docs.example.org/f"]})
    rt = SimpleNamespace(config=config(), http=None, breakers=OpenBreakers(), cache=None)
    r = run(search.search(rt, "pin boards", "en", None, ["google", "brave", "bing"], 5, sites=["docs.example.org"],
                          exclude_sites=["old.docs.example.org"]))
    # bing kept none of its hits: it found nothing on the sites
    assert r.summary == ("2 results from google, brave; nothing found by bing; searched as 'pin boards "
                         "site:docs.example.org -site:old.docs.example.org' on the web engines; 4 hits left out by the "
                         "site and file type filters (see engines); site: ignored by google, bing; -site: ignored by "
                         "brave, bing")


@pytest.mark.parametrize("lang, engine", [("zh", "baidu"), ("ru", "yandex")])
def test_a_search_of_the_languages_own_engine_alone_does_not_escalate(monkeypatch, lang, engine):
    # it asked no engine of the global index, so none of them failed
    asked = []
    _listing(monkeypatch, {engine: ["https://news.example.com/1"]}, asked)
    rt = SimpleNamespace(config=config(SEARCH_ESCALATION=["deep"]), http=None, breakers=OpenBreakers(), cache=None)
    r = run(search.search(rt, "car registrations 2020", lang, None, [engine], 5, escalate=True))
    assert asked == [engine] and "escalation" not in r.summary


def test_without_the_global_index_escalation_only_a_search_no_web_engine_answered_goes_on(monkeypatch):
    asked = []
    _listing(monkeypatch, {"baidu": ["https://news.example.com/1"], "bing": ["https://stats.example.org/2020.html"]},
             asked)
    rt = SimpleNamespace(config=config(SEARCH_ESCALATION=["deep"], SEARCH_ESCALATION_GLOBAL_INDEX=False), http=None,
                         breakers=OpenBreakers(), cache=None)
    r = run(search.search(rt, _ZH_LONG, "zh", None, None, 5, escalate=True))
    assert asked == ["baidu", "so360", "google", "startpage", "duckduckgo"] and "escalation" not in r.summary
    asked.clear()
    _listing(monkeypatch, {"bing": ["https://stats.example.org/2020.html"]}, asked)
    r = run(search.search(rt, _ZH_LONG, "zh", None, None, 5, escalate=True))
    # every web engine failed: that search goes on all the same
    assert asked == ["baidu", "so360", "google", "startpage", "duckduckgo", "yahoo", "bing"]
    assert r.summary.endswith("; escalation: every web engine asked failed; escalation deep: the deep set's yahoo, "
                              "bing were asked: 1 results")


@pytest.mark.parametrize("lists", [{"baidu": ["https://news.example.com/1"]}, {}])
def test_an_onion_search_beside_clear_web_engines_does_not_escalate(monkeypatch, lists):
    asked = []
    _listing(monkeypatch, lists, asked)
    rt = SimpleNamespace(config=config(SEARCH_ESCALATION=["deep"]), http=None, breakers=OpenBreakers(), cache=None)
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
    # the browser first: it answered in 82 to 88% of its runs, the deep step in 5% (2026-11-27 to 11-30)
    assert order == [("browser", "startpage"), ("searxng", "tokio runtime")]
    assert [h.url for h in r.results] == ["https://docs.rs/tokio"] and r.results[0].engines == ["searxng:s.example"]
    assert [s.engine for s in r.engines] == ["startpage", "browser:startpage", "google", "ecosia", "duckduckgo", "brave",
                                             "yahoo",
                                             "bing", "wikipedia", "searxng:s.example"]
    assert r.summary.startswith("1 results from searxng:s.example; no answer from startpage, browser:startpage, "
                                "google, ecosia, duckduckgo")
    assert ("; escalation browser: startpage's results page in the real browser: 0 results; escalation deep: the "
            "deep set's google, ecosia, duckduckgo, brave, yahoo, bing, wikipedia were asked: 0 results") in r.summary
    assert r.summary.endswith("; escalation searxng: 1 results from searxng:s.example")


def test_no_escalation_for_a_search_of_no_web_engine(monkeypatch):
    asked = []
    _engines(monkeypatch, answer=set(), asked=asked)
    rt = SimpleNamespace(config=config(), http=None, breakers=OpenBreakers(), cache=None)
    r = asyncio.run(search.search(rt, "tokio", "en", None, ["github"], 5, escalate=True))
    assert asked == ["github"] and "escalation" not in r.summary


def test_a_step_without_its_time_is_named_not_begun(monkeypatch):
    _engines(monkeypatch, answer=set())
    rt = SimpleNamespace(config=config(SEARCH_ESCALATION=["browser"], SEARCH_ENGINE_DEADLINE_S=3), http=None,
                         breakers=OpenBreakers(), cache=None)
    r = asyncio.run(search.search(rt, "tokio", "en", None, ["startpage"], 5, escalate=True))
    assert "; escalation browser: not tried, 3s were left of SEARCH_ENGINE_DEADLINE_S" in r.summary


_ONION = "http://" + "b" * 56 + ".onion/"
_PAGE_HITS = ("https://www.pinterest.com/pin/1", _ONION, "https://docs.python.org/3/")


@pytest.mark.parametrize("query, note, screened, cut", [
    ("python -site:pinterest.com", "1 of 3 hits left out by the site and file type filters; 1 onion results left out",
     [[_ONION, "https://docs.python.org/3/"]], 1),
    ("python site:docs.python.org", "2 of 3 hits left out by the site and file type filters", [], 2)])
def test_the_browser_step_holds_the_filters_and_the_screen_of_a_run(monkeypatch, query, note, screened, cut):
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
    # baidu takes no site operator: its hits are filtered here, which is no operator ignored
    assert (f"; {cut} hits left out by the site and file type filters (see engines); escalation: every web engine "
            f"asked failed; escalation browser:") in r.summary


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
    assert ("; 1 hits left out by the site and file type filters (see engines); escalation: every web engine asked "
            "failed; escalation searxng: 1 results from searxng:s.example") in r.summary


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
    # baidu's and so360's pages come first among the language's engines, but neither is the global index;
    # google comes before startpage but has no results page for the browser
    assert sent == ["startpage"]
    assert [h.url for h in r.results] == ["https://news.example.com/1", "https://stats.example.org/2020.html"]
    assert r.summary.endswith("; escalation: every engine of the global index failed or found nothing (google, "
                              "startpage, duckduckgo) while baidu answered; escalation browser: startpage's results page in the "
                              "real browser: 1 results")


def test_the_browser_step_passes_over_a_resting_page_and_one_another_search_renders(monkeypatch):
    _engines(monkeypatch, answer=set())
    sent = []

    async def fake_browser(name, http, breakers, cfg, query, lang, region, n, params, budget):
        sent.append(name)
        return [Hit(title="tokio", url="https://tokio.rs/")], EngineStatus(engine=f"browser:{name}", ok=True, count=1)

    monkeypatch.setattr(engines_mod, "browser_run", fake_browser)
    rt = _escalating_rt(config(SEARCH_ESCALATION=["browser"]), busy={"browser:ecosia", "browser:duckduckgo"},
                        resting={"browser:startpage": "blocked: the browser met captcha"})
    r = run(search.search(rt, "tokio", "en", None, ["startpage"], 5, escalate=True))
    assert sent == ["brave"] and [h.url for h in r.results] == ["https://tokio.rs/"]
    assert r.summary.endswith("; escalation browser: brave's results page in the real browser: 1 results; passed "
                              "over: startpage (resting 500s), ecosia (rendered for another search now), duckduckgo "
                              "(rendered for another search now)")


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
    rt = SimpleNamespace(config=config(), http=None, breakers=OpenBreakers(), cache=None)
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

    rt = SimpleNamespace(config=config(), http=None, breakers=OpenBreakers(), cache=None, onion=Onion())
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


def test_merge_takes_a_stack_exchange_question_with_and_without_its_slug_as_one():
    # eval case dev-so-err-0308010c (2026-11-28): the stackexchange engine
    # lists the question by its id, duckduckgo with its slug, and research
    # read the same question twice
    per_engine = [
        ("stackexchange", [Hit(title="Error message", url="https://stackoverflow.com/questions/69692842")]),
        ("duckduckgo", [Hit(title="Error message", url="https://stackoverflow.com/questions/69692842/error-message-"
                                                       "error0308010cdigital-envelope-routinesunsupported"),
                        Hit(title="Error message", url="https://stackoverflow.com/q/69692842/"),
                        Hit(title="ru", url="https://ru.stackoverflow.com/questions/1373201/oshibka-0308010c"),
                        Hit(title="a forum", url="https://ask.example.org/questions/5/first-slug"),
                        Hit(title="a forum", url="https://ask.example.org/questions/5/second-slug")])]
    merged = search.merge(per_engine, 10)
    assert (merged[0].url, merged[0].engines) == ("https://stackoverflow.com/questions/69692842",
                                                  ["stackexchange", "duckduckgo"])
    assert search.normalize_url("https://ru.stackoverflow.com/questions/1373201/oshibka") == (
        "ru.stackoverflow.com/questions/1373201")
    # the slug of a question elsewhere is no part of stack exchange's rule
    assert len(merged) == 4


# -- one paper, one hit ------------------------------------------------------------------

_PAPER = "Safety and efficacy of the pan-FGFR inhibitor erdafitinib: a systematic review and meta-analysis"
_DOI = "10.1000/Erda.2026.042"
_BARE = "10.1000/erda.2026.042"


@pytest.mark.parametrize("value, doi", [
    ("10.1000/Erda.2026.042", _BARE), ("https://doi.org/10.1000/erda.2026.042", _BARE),
    ("http://dx.doi.org/10.1000/ERDA.2026.042?locatt=mode:legacy", _BARE), ("DOI: 10.1000/erda.2026.042", _BARE),
    ("https://www.doi.org/10.1000/erda.2026.042#cite", _BARE), ("10.1000.10/X1", "10.1000.10/x1"),
    # a sici doi's brackets, colons and semicolon come percent-encoded in its address
    ("https://doi.org/10.1002/%28SICI%291097-0258%2819980430%2917%3A8%3C857%3A%3AAID-SIM777%3E3.0.CO%3B2-E",
     "10.1002/(sici)1097-0258(19980430)17:8<857::aid-sim777>3.0.co;2-e"),
    # doi names fold the case of ascii letters only
    ("10.1000/ÄBC", "10.1000/Äbc"),
    ("n/a", ""), ("38123456", ""), ("https://pubmed.ncbi.nlm.nih.gov/38123456/", ""),
    ("https://example.com/10.1000/erda.2026.042", ""), ("10.1000/", ""), ("10.1000/a b", ""), ("", "")])
def test_bare_doi(value, doi):
    assert bare_doi(value) == doi
    assert Hit(title="t", url="https://e.org/", doi=value).doi == doi


def test_one_paper_from_every_literature_engine_is_one_hit():
    def hit(url, doi="", snippet="", title=_PAPER):
        return Hit(title=title, url=url, snippet=snippet, doi=doi)

    per_engine = [
        # crossref: its doi.org address only, the paper 2nd
        ("crossref", [hit("https://doi.org/10.1000/other.7", title="another paper"),
                      hit("https://doi.org/10.1000/erda.2026.042", snippet="crossref's abstract")]),
        ("pubmed", [hit("https://pubmed.ncbi.nlm.nih.gov/38123456/", doi=_DOI, title=_PAPER + ".")]),
        ("europepmc", [hit("https://europepmc.org/article/MED/38123456", doi="doi:" + _DOI.upper())]),
        ("openalex", [hit("http://dx.doi.org/10.1000/ERDA.2026.042", snippet="openalex's abstract, the longest one")]),
        ("semanticscholar", [hit("https://www.semanticscholar.org/paper/5e1f0c", doi=_BARE)])]
    merged = search.merge(per_engine, 10)
    # every engine named; the title and address of its best-ranked entry, pubmed's 1st over crossref's 2nd
    assert [(h.title, h.url, h.engines, h.doi) for h in merged] == [
        (_PAPER + ".", "https://pubmed.ncbi.nlm.nih.gov/38123456/",
         ["crossref", "pubmed", "europepmc", "openalex", "semanticscholar"], _BARE),
        ("another paper", "https://doi.org/10.1000/other.7", ["crossref"], "10.1000/other.7")]
    assert merged[0].snippet == "openalex's abstract, the longest one"
    assert search.hit_key(merged[0]) == search.hit_key(per_engine[0][1][1]) == f"doi:{_BARE}"
    assert search.hit_key(Hit(title="t", url="https://www.e.org/a/")) == "e.org/a"


def test_a_hit_without_a_doi_at_the_address_of_one_with_it_is_that_paper():
    # merged by address before the doi was a key
    page = "https://pubmed.ncbi.nlm.nih.gov/38123456/"
    per_engine = [("startpage", [Hit(title=_PAPER, url=page)]), ("pubmed", [Hit(title=_PAPER, url=page, doi=_DOI)]),
                  ("crossref", [Hit(title=_PAPER, url="https://doi.org/10.1000/erda.2026.042")])]
    assert [(h.url, h.engines, h.doi) for h in search.merge(per_engine, 10)] == [
        (page, ["startpage", "pubmed", "crossref"], _BARE)]


def test_a_search_lists_a_paper_once_with_its_doi_and_sends_no_doi_where_there_is_none(monkeypatch):
    answers = {"pubmed": [Hit(title=_PAPER, url="https://pubmed.ncbi.nlm.nih.gov/38123456/", doi=_DOI)],
               "crossref": [Hit(title=_PAPER, url="https://doi.org/10.1000/erda.2026.042")],
               "europepmc": [Hit(title="Erdafitinib in urothelial carcinoma", url="https://europepmc.org/article/MED/7")]}

    async def fake_run(name, http, breakers, cache, cfg, query, lang, region, n, params=None):
        return answers[name], EngineStatus(engine=name, ok=True, count=len(answers[name]))

    monkeypatch.setattr(engines_mod, "run", fake_run)
    rt = SimpleNamespace(config=config(), http=None, breakers=OpenBreakers(), cache=None)
    r = run(search.search(rt, "erdafitinib meta-analysis", "en", None, ["pubmed", "crossref", "europepmc"], 10))
    assert json.loads(reply_json(r))["results"] == [
        {"title": _PAPER, "url": "https://pubmed.ncbi.nlm.nih.gov/38123456/", "engines": ["pubmed", "crossref"],
         "doi": _BARE},
        {"title": "Erdafitinib in urothelial carcinoma", "url": "https://europepmc.org/article/MED/7",
         "engines": ["europepmc"]}]
    # the engines' cache keeps a hit as model_dump and reads it with model_validate
    assert Hit.model_validate(json.loads(json.dumps(r.results[0].model_dump()))).doi == _BARE
    # what the filters did is counted on the status and never sent
    status = EngineStatus(engine="google", ok=True, count=3, left_out=2, ignored=["site:"], off_sites=True)
    assert json.loads(reply_json(status)) == {"engine": "google", "ok": True, "count": 3}


_SMOOTH = "Demystifying Oversmoothing in Attention-Based Graph Neural Networks"
_RECORD = "10.52202/075280-1524"
_PREPRINT = "10.48550/arxiv.2305.16102"
_PAPERS = frozenset({"openalex", "crossref", "arxiv", "dblp", "europepmc", "zbmath"})


def test_a_paper_listed_without_a_doi_is_one_hit_by_its_title():
    # benchmark of 2026-11-28: openalex and crossref (doi.org), arxiv (arxiv.org) and dblp
    # (papers.nips.cc, and its arxiv doi) listed this paper as separate results. case,
    # punctuation, a trailing period, an html entity and an invisible mark make no other title
    per_engine = [
        ("openalex", [Hit(title=_SMOOTH, url=f"https://doi.org/{_RECORD}", doi=_RECORD)]),
        ("arxiv", [Hit(title="Graph Neural Networks Exponentially Lose Expressive Power for Node Classification",
                       url="https://arxiv.org/abs/1905.10947v6"),
                   Hit(title="Demystifying oversmoothing in attention&#8208;based graph neural\u200b networks",
                       url="https://arxiv.org/abs/2305.16102v4", snippet="its abstract, the longest snippet")]),
        ("dblp", [Hit(title=_SMOOTH.upper() + ".", url="http://papers.nips.cc/paper_files/paper/2023/hash/6e4c.html"),
                  Hit(title=_SMOOTH + ".", url=f"https://doi.org/{_PREPRINT}", doi=_PREPRINT)]),
        # a web engine's hit keeps its address
        ("startpage", [Hit(title=_SMOOTH, url="https://openreview.net/forum?id=Kg65qieiuB")])]
    merged = search.merge(per_engine, 10, papers=_PAPERS)
    assert [(h.title, h.url, h.engines, h.doi) for h in merged] == [
        (_SMOOTH, f"https://doi.org/{_RECORD}", ["openalex", "arxiv", "dblp"], _RECORD),
        ("Graph Neural Networks Exponentially Lose Expressive Power for Node Classification",
         "https://arxiv.org/abs/1905.10947v6", ["arxiv"], ""),
        (_SMOOTH, "https://openreview.net/forum?id=Kg65qieiuB", ["startpage"], "")]
    assert merged[0].snippet == "its abstract, the longest snippet"
    # without its engines named as papers the merge counts them by address and doi, as before
    assert len(search.merge(per_engine, 10)) == 6


def test_papers_without_a_doi_are_one_hit_by_their_title_and_short_titles_stay_apart():
    per_engine = [("zbmath", [Hit(title="Introduction", url="https://zbmath.org/1"),
                              Hit(title=_SMOOTH, url="https://zbmath.org/2")]),
                  ("arxiv", [Hit(title=_SMOOTH, url="https://arxiv.org/abs/2305.16102v4"),
                             Hit(title="Introduction", url="https://arxiv.org/abs/2")])]
    # the address of its best-ranked entry: arxiv's first over zbmath's second
    assert [(h.url, h.engines, h.doi) for h in search.merge(per_engine, 10, papers=_PAPERS)] == [
        ("https://arxiv.org/abs/2305.16102v4", ["zbmath", "arxiv"], ""), ("https://zbmath.org/1", ["zbmath"], ""),
        ("https://arxiv.org/abs/2", ["arxiv"], "")]


_SIRT7 = "SIRT7 Represses Myc Activity to Suppress ER Stress and Prevent Fatty Liver Disease"


def test_a_title_two_dois_carry_and_an_engines_own_second_hit_of_a_title_join_nothing():
    # crossref holds Cell Reports' paper 10.1016/j.celrep.2013.10.007 and its erratum
    # 10.1016/j.celrep.2013.11.036 under this one title (read 2026-11-29): a hit without
    # a doi may be either. and one engine's two hits of a title may be two papers
    per_engine = [
        ("crossref", [Hit(title=_SIRT7, url="https://doi.org/10.1016/j.celrep.2013.10.007"),
                      Hit(title=_SIRT7, url="https://doi.org/10.1016/j.celrep.2013.11.036")]),
        ("europepmc", [Hit(title=_SIRT7 + ".", url="https://europepmc.org/article/MED/1")]),
        ("zbmath", [Hit(title=_SMOOTH, url="https://zbmath.org/1"), Hit(title=_SMOOTH, url="https://zbmath.org/2")]),
        ("arxiv", [Hit(title=_SMOOTH, url="https://arxiv.org/abs/2305.16102v4")])]
    assert [(h.url, h.engines) for h in search.merge(per_engine, 10, papers=_PAPERS)] == [
        ("https://zbmath.org/1", ["zbmath", "arxiv"]),
        ("https://doi.org/10.1016/j.celrep.2013.10.007", ["crossref"]),
        ("https://europepmc.org/article/MED/1", ["europepmc"]),
        ("https://doi.org/10.1016/j.celrep.2013.11.036", ["crossref"]),
        ("https://zbmath.org/2", ["zbmath"])]
    assert search.paper_title("Introduction to the special issue on graphs") == (
        "introduction to the special issue on graphs")
    assert search.paper_title("Book review: Graph neural networks") == ""


_SCATTERING = "Scattering GCN: Overcoming Oversmoothness in Graph Convolutional Networks"


def test_an_engines_preprint_and_its_proceedings_copy_of_a_title_are_one_hit():
    # openalex's answer for "graph neural network oversmoothing attention" (cached 2026-11-29), trimmed: the
    # arxiv copy with its doi, the neurips copy without one
    per_engine = [
        ("openalex", [Hit(title=_SCATTERING, url="https://doi.org/10.48550/arxiv.2003.08414",
                          doi="10.48550/arxiv.2003.08414", snippet="abstract · 2020-03-18 · Yimeng Min · PubMed"),
                      Hit(title=_SCATTERING, url="https://proceedings.neurips.cc/paper_files/paper/2020/file/a6b9.pdf",
                          snippet="abstract · 2020-12-06 · Yimeng Min · neural information processing systems")]),
        # an engine's second hit of a title after one with a doi of record, or after one without a doi, stays apart
        ("crossref", [Hit(title=_SIRT7, url="https://doi.org/10.1016/j.celrep.2013.10.007"),
                      Hit(title=_SIRT7, url="https://crossref.example/sirt7")]),
        ("zbmath", [Hit(title=_SMOOTH, url="https://zbmath.org/1"), Hit(title=_SMOOTH, url="https://zbmath.org/2")])]
    assert [(h.url, h.doi) for h in search.merge(per_engine, 10, papers=_PAPERS)] == [
        ("https://doi.org/10.48550/arxiv.2003.08414", "10.48550/arxiv.2003.08414"),
        ("https://doi.org/10.1016/j.celrep.2013.10.007", "10.1016/j.celrep.2013.10.007"),
        ("https://zbmath.org/1", ""), ("https://crossref.example/sirt7", ""), ("https://zbmath.org/2", "")]


_REVIEW = "Diabetes mellitus and the risk of dementia"


@pytest.mark.parametrize("year, joined", [
    # pubmed's pubdate, europe pmc's year: the paper of 2021 is not crossref's of 1999
    ("Neurology · 2021 Mar 5 · A Author", False),
    ("Neurology · 2000 · A Author", True),
    # no year among its facts: as before, it takes the doi
    ("Neurology · A Author", True),
])
def test_a_hit_without_a_doi_takes_its_titles_doi_only_from_a_paper_of_its_year(year, joined):
    # a generic title of six words: crossref's one doi under it can be another paper's (review 2026-11-29)
    per_engine = [("crossref", [Hit(title=_REVIEW, url="https://doi.org/10.1212/wnl.53.9.1937", doi="10.1212/wnl.53.9.1937",
                                    snippet="an abstract that names 2021 · 1999-12 · Ott")]),
                  ("pubmed", [Hit(title=_REVIEW + ".", url="https://pubmed.ncbi.nlm.nih.gov/2/", snippet=year)])]
    merged = search.merge(per_engine, 10, papers=_PAPERS | {"pubmed"})
    assert [h.engines for h in merged] == ([["crossref", "pubmed"]] if joined else [["crossref"], ["pubmed"]])


def test_paper_year_reads_a_year_fact_only():
    assert [search.paper_year(Hit(title="t", url="https://e.org", snippet=s)) for s in (
        "abstract from 2019 on · 2020-03-18 · Min", "J Clin · 2019 Mar-Apr", "updated 2022 Dec 1", "", "2019",
        # a citation count is no year (review 2026-12-01)
        "An abstract · A. Smith · NeurIPS · 1834 citations")] == [2020, 2019, None, None, 2019, None]


def test_an_engine_with_nothing_to_search_starts_no_grace_for_a_queued_one():
    # an entry answered at once (the rewrite left baidu nothing) started the
    # 6 s grace while no run had answered (review 2026-12-01)
    async def go():
        queued = asyncio.ensure_future(asyncio.sleep(0.6, result=("hits", "status")))
        search._PROGRESS[queued] = SimpleNamespace(phase="queued")
        return await search._await_runs([("answered", None), (queued, (5.0, "X"))], 0.1)

    assert run(go()) == ["answered", ("hits", "status")]


def _records(monkeypatch, *names):
    """the engines `names` as record apis, as the RECORDS flag marks them."""
    for name in names:
        monkeypatch.setattr(engines_mod.MODULES[name], "RECORDS", True, raising=False)


def _statin_myopathy():
    """the first records of chembl, pubchem and ema for "statin myopathy" in the pharmacology
    set (live 2026-11-29), and a paper of pubmed, which is no record api."""
    return [
        ("chembl", [Hit(title="Epidermal growth factor-like protein 7",
                        url="https://www.ebi.ac.uk/chembl/explore/target/CHEMBL3712972",
                        snippet="CHEMBL3712972 · target · single protein · Homo sapiens"),
                    Hit(title="Sialic acid", url="https://www.ebi.ac.uk/chembl/explore/compound/CHEMBL152452",
                        snippet="CHEMBL152452 · Small molecule · phase 2 · C11H19NO9 309.27 Da")]),
        ("pubchem", [Hit(title="Simvastatin", url="https://pubchem.ncbi.nlm.nih.gov/compound/54454",
                         snippet="CID 54454 · C25H38O5 · 418.6 g/mol")]),
        ("ema", [Hit(title="Pravafenix", url="https://www.ema.europa.eu/en/medicines/human/EPAR/pravafenix",
                     snippet="authorised · fenofibrate;pravastatin · Dyslipidemias · authorised 2011-04-14")]),
        ("pubmed", [Hit(title="Muscle symptoms in patients on lipid-lowering drugs", url="https://pubmed.ncbi.nlm.nih.gov/1/")])]


def test_a_merge_tie_goes_to_the_hit_that_shows_the_query():
    per_engine = [("google", [Hit(title="Penny angelbedarf", url="https://penny.example/")]),
                  ("bing", [Hit(title="dishwasher drain pump humming", url="https://fix.example/pump")])]
    # each engine's first hit scores 1.0: the first engine's off-topic one led (2026-12-09)
    assert [h.url for h in search.merge(per_engine, 10, query="dishwasher drain pump")] == [
        "https://fix.example/pump", "https://penny.example/"]


def test_a_merge_tie_does_not_go_to_the_hit_that_shows_an_excluded_word():
    per_engine = [("bing", [Hit(title="Budget laptop guide", url="https://guide.example/laptops")]),
                  ("google", [Hit(title="Chromebook deals", url="https://deals.example/chromebook",
                                  snippet="budget laptop: chromebook picks")])]
    # -chromebook counted as a term, and the hit about it showed three terms to the guide's two (review 2026-12-09)
    assert [h.url for h in search.merge(per_engine, 2, query="budget laptop -chromebook")] == [
        "https://guide.example/laptops", "https://deals.example/chromebook"]


def test_a_record_counts_by_the_words_of_a_query_it_shows_and_a_name_keeps_its_order(monkeypatch):
    _records(monkeypatch, "chembl", "pubchem", "ema")
    per_engine = _statin_myopathy()
    # chembl's two records showed neither word and came first (benchmark of 2026-11-28)
    assert [h.title for h in search.merge(per_engine, 10, query="statin myopathy")] == [
        "Muscle symptoms in patients on lipid-lowering drugs", "Simvastatin", "Pravafenix",
        "Epidermal growth factor-like protein 7", "Sialic acid"]
    # a name: every record counts by its rank, one found by a synonym too; of the tied first ones the record
    # that shows the name leads, the others keep the engines' order
    assert [h.title for h in search.merge(per_engine, 10, query="simvastatin")] == [
        "Simvastatin", "Epidermal growth factor-like protein 7", "Pravafenix",
        "Muscle symptoms in patients on lipid-lowering drugs", "Sialic acid"]


def test_a_question_only_off_topic_records_answer_points_to_the_medical_set(monkeypatch):
    # "first line treatment of hypertension in older adults" got only off-topic records from the pharmacology
    # set (2026-11-29): the record apis match a drug's or a gene's name
    _records(monkeypatch, "chembl", "pubchem", "ema")
    answers = dict(_statin_myopathy())

    async def fake_run(name, http, breakers, cache, cfg, query, lang, region, n, params=None):
        return answers[name], EngineStatus(engine=name, ok=True, count=len(answers[name]))

    monkeypatch.setattr(engines_mod, "run", fake_run)
    rt = SimpleNamespace(config=config(), http=None, breakers=OpenBreakers(), cache=None)
    question = "first line treatment of hypertension in older adults"
    r = run(search.search(rt, question, "en", None, ["chembl", "pubchem", "ema"], 10))
    assert r.summary.endswith(
        "; no record shows half of the query's words: the record apis (chembl, pubchem, ema) match a drug's, gene's "
        "or compound's name, which a question rarely holds; for a question, engines=[\"medical\"] adds pubmed, "
        "europepmc, clinicaltrials")
    # a record that shows half of them, a name, or a search that asked pubmed: no note
    for query, asked in (("statin myopathy", ["chembl", "pubchem", "ema"]), ("simvastatin", ["chembl"]),
                         (question, ["chembl", "pubmed"])):
        assert "no record shows" not in run(search.search(rt, query, "en", None, asked, 10)).summary


def test_a_search_hands_its_query_and_its_paper_engines_to_the_merge(monkeypatch):
    _records(monkeypatch, "chembl", "pubchem", "ema")
    answers = dict(_statin_myopathy())
    answers.update({"arxiv": [Hit(title=_SMOOTH, url="https://arxiv.org/abs/2305.16102v4")],
                    "dblp": [Hit(title=_SMOOTH, url="http://papers.nips.cc/paper_files/paper/2023/hash/6e4c.html")]})

    async def fake_run(name, http, breakers, cache, cfg, query, lang, region, n, params=None):
        return answers[name], EngineStatus(engine=name, ok=True, count=len(answers[name]))

    monkeypatch.setattr(engines_mod, "run", fake_run)
    rt = SimpleNamespace(config=config(), http=None, breakers=OpenBreakers(), cache=None)
    r = run(search.search(rt, "statin myopathy", "en", None, ["chembl", "pubchem", "ema"], 10))
    assert [h.title for h in r.results][:2] == ["Simvastatin", "Pravafenix"]
    r = run(search.search(rt, "oversmoothing attention", "en", None, ["arxiv", "dblp"], 10))
    assert [(h.url, h.engines) for h in r.results] == [("https://arxiv.org/abs/2305.16102v4", ["arxiv", "dblp"])]


# -- site engines and bounded runtimes ---------------------------------------------------

def test_time_reaches_a_site_engine_through_its_carrier(monkeypatch):
    seen = {}

    async def fake_run(name, http, breakers, cache, cfg, query, lang, region, n, params=None):
        seen[name] = params
        return [], EngineStatus(engine=name, ok=True, count=0)

    monkeypatch.setattr(engines_mod, "run", fake_run)
    rt = SimpleNamespace(config=config(), http=None, breakers=OpenBreakers(), cache=None)
    asyncio.run(search.search(rt, "tokio runtime", "en", "us", ["reddit", "wikipedia"], 5, time="week"))
    assert seen == {"reddit": {"time": "week"}, "wikipedia": None}


def test_a_bounded_runtime_owns_its_flights_as_the_runtime_it_wraps():
    rt = SimpleNamespace(config=config())
    assert search.flight_owner(_Bounded(rt, config())) == id(rt) == search.flight_owner(rt)


RESEARCH = "what was left of research's FETCH_MANY_DEADLINE_S"


def test_a_bounded_runtime_names_what_lowered_each_limit():
    # a read research gave 40 s timed out "within 40s (FETCH_DEADLINE_S)" while FETCH_DEADLINE_S was 120
    rt = SimpleNamespace(config=config(FETCH_DEADLINE_S=120, FETCH_MANY_DEADLINE_S=240))
    research = search.with_limits(rt, FETCH_MANY_DEADLINE_S=37.0, FETCH_DEADLINE_S=37.0, why=RESEARCH)
    assert (research.config.FETCH_MANY_DEADLINE_S, research.config.FETCH_DEADLINE_S) == (37.0, 37.0)
    assert research.config.limited_by == {"FETCH_MANY_DEADLINE_S": RESEARCH, "FETCH_DEADLINE_S": RESEARCH}
    # a value left as it was keeps the words it had; one lowered again takes the new ones
    kept = search.with_limits(research, FETCH_DEADLINE_S=37.0, why="papers.ARTICLE_READ_S")
    assert kept.config.limited_by == {"FETCH_MANY_DEADLINE_S": RESEARCH, "FETCH_DEADLINE_S": RESEARCH}
    lower = search.with_limits(research, FETCH_DEADLINE_S=20.0, why="papers.ARTICLE_READ_S")
    assert lower.config.limited_by == {"FETCH_MANY_DEADLINE_S": RESEARCH, "FETCH_DEADLINE_S": "papers.ARTICLE_READ_S"}
    # the call form without a why: a value it changes is named by its setting again
    plain = search.with_limits(research, FETCH_DEADLINE_S=10.0)
    assert plain.config.limited_by == {"FETCH_MANY_DEADLINE_S": RESEARCH} and plain.config.FETCH_DEADLINE_S == 10.0
    # nothing lowered, nothing named; the runtime wrapped is always the one underneath
    assert search.with_limits(rt, FETCH_DEADLINE_S=120.0, why=RESEARCH).config.limited_by == {}
    assert plain._rt is rt and rt.config.FETCH_DEADLINE_S == 120 and not hasattr(rt.config, "limited_by")


# -- the grace for engines still queued --------------------------------------------------

@pytest.fixture
def queued(monkeypatch):
    """engines.run stubbed: "fast" answers at once, "sent" is out with its
    request for 1 s, "queued" waits for its turn 5 s; `finished` lists the runs
    that came to their end."""
    finished = []

    async def fake_run(name, http, breakers, cache, cfg, query, lang, region, n, params=None):
        if name == "queued":
            net.mark("queued")
            await asyncio.sleep(5)
        elif name == "sent":
            net.mark("sent")
            await asyncio.sleep(1)
        finished.append(name)
        return [Hit(title=f"t {query}", url=f"https://{name}.org/{query}")], EngineStatus(engine=name, ok=True, count=1)

    monkeypatch.setattr(engines_mod, "run", fake_run)
    for name in ("fast", "sent", "queued"):
        monkeypatch.setitem(engines_mod.MODULES, name, SimpleNamespace(NAME=name, HOME=""))
    return finished


def _timed_search(names, **over):
    rt = SimpleNamespace(config=config(**{"SEARCH_ENGINE_DEADLINE_S": 4, "SEARCH_QUEUE_GRACE_S": 0.3, **over}),
                         http=None, breakers=OpenBreakers(), cache=None)

    async def timed():
        started = time.monotonic()
        r = await search.search(rt, "q", "en", None, names, 5)
        # the runs still going when the search answered
        going = [k[1] for k, t in search._INFLIGHT.items() if not t.done()]
        return r, time.monotonic() - started, going

    return asyncio.run(timed())


def test_a_search_answers_a_grace_after_its_other_engines_when_one_still_waits_for_its_turn(queued):
    # brave's 15 s gap made it the last engine of 173 search_many calls (2026-11-27 to 11-30)
    r, took, going = _timed_search(["fast", "queued"])
    assert took < 1.5
    notes = {s.engine: s for s in r.engines}
    assert notes["fast"].ok and not notes["queued"].ok
    assert notes["queued"].note.startswith("still queued: its turn behind other searches of queued had not come "
                                           "0.3s after the other engines answered (SEARCH_QUEUE_GRACE_S)")
    # the advice comes once, in the summary, and in no engine's note
    assert r.summary.endswith("; queued had no turn in time (spacing): the others carried the query; ask again "
                              "later or with fewer searches")
    assert "the others carried" not in notes["queued"].note
    assert [h.url for h in r.results] == ["https://fast.org/q"]
    # its run goes on into the cache
    assert going == ["queued"]


def test_a_run_whose_request_is_out_is_waited_for(queued):
    r, took, _ = _timed_search(["fast", "sent"])
    assert 0.9 < took < 3 and all(s.ok for s in r.engines)


def test_an_engine_asked_alone_is_waited_for_in_its_queue(queued):
    r, took, _ = _timed_search(["queued"], SEARCH_ENGINE_DEADLINE_S=0.8)
    # still queued at its own limit: given back, not sent (review 2026-12-01)
    assert took > 0.7 and r.engines[0].note.startswith("not sent: its turn behind other searches of queued did not come within 1s")


def test_the_deep_step_is_passed_over_when_its_engines_all_rest(monkeypatch):
    asked = []
    _engines(monkeypatch, answer=set(), asked=asked)
    resting = {e: "rate limited: http 429" for e in ("google", "ecosia", "duckduckgo", "brave", "yahoo", "bing",
                                                     "wikipedia")}
    rt = SimpleNamespace(config=config(SEARCH_ESCALATION=["deep"]), http=None, breakers=OpenBreakers(resting),
                         cache=None)
    r = run(search.search(rt, "tokio runtime", "en", None, ["startpage"], 5, escalate=True))
    assert asked == ["startpage"]
    assert r.summary.endswith("; escalation deep: passed over, every engine of the deep set not asked yet rests "
                              "(google 500s, ecosia 500s, duckduckgo 500s, brave 500s, yahoo 500s, bing 500s, wikipedia 500s)")
    # one of them up: the step asks them all
    del resting["bing"]
    rt.breakers = OpenBreakers(resting)
    asked.clear()
    run(search.search(rt, "tokio runtime", "en", None, ["startpage"], 5, escalate=True))
    assert asked == ["startpage", "google", "ecosia", "duckduckgo", "brave", "yahoo", "bing", "wikipedia"]


# -- the discussion lane ------------------------------------------------------------------

_THREADS = ["https://www.reddit.com/r/x/comments/abc/one/", "https://old.reddit.com/r/y/comments/def/two/"]


def _shops_and_threads(monkeypatch, asked, web=True):
    """engines.run stubbed: each web engine lists the same six shops (or
    fails when not `web`), reddit a subreddit and two threads."""
    async def fake_run(name, http, breakers, cache, cfg, query, lang, region, n, params=None):
        asked.append(name)
        if name == "reddit":
            return ([Hit(title="r/x", url="https://www.reddit.com/r/x/"),
                     *(Hit(title=u, url=u) for u in _THREADS)], EngineStatus(engine=name, ok=True, count=3))
        if not web and name != "bing":
            return [], EngineStatus(engine=name, ok=False, count=0, note="resting 300s: http 429")
        return [Hit(title=f"shop {k}", url=f"https://shop{k}.example/{name if name == 'bing' else ''}")
                for k in range(6)], EngineStatus(engine=name, ok=True, count=6)

    monkeypatch.setattr(engines_mod, "run", fake_run)


@pytest.mark.parametrize("url, thread", [
    ("https://www.reddit.com/r/Nootropics/comments/1ls6w21/oxytocin_spray_experience/", True),
    ("https://old.reddit.com/r/Nootropics/comments/1ls6w21/", True),
    ("https://www.reddit.com/r/Nootropics/", False),
    ("https://news.ycombinator.com/item?id=8863", True),
    ("https://news.ycombinator.com/news", False),
    ("https://stackoverflow.com/questions/11227809/why-is-processing", True),
    ("https://forum.example.org/viewtopic.php?t=12", True),
    ("https://example.org/threads/peptide-sprays.4411/", True),
    ("https://discuss.example.org/t/nasal-sprays/123", True),
    ("https://www.quora.com/What-is-semax", True),
    ("https://community.peptidecritic.com/topic/489/peptides-that-work-with-nasal-sprays", True),
    ("https://www.example.org/community/topic/489/x", False),
    ("https://www.infantrisk.com/forum/forum/medications/other", True),
    ("https://www.professionalmuscle.com/forums/index.php?threads/semax.161793/", True),
    ("https://shop.example/products/forum-nasal-spray", False),
    ("https://shop.example/topic/semax", False),
    ("https://www.nytimes.com/topic/2024-election", False),
    ("https://www.zeit.de/forum/", False),
    ("https://forums.welltrainedmind.com/topic/729462-mushroom-coffee/", True),
    ("https://forum.slowtwitch.com/", False),
    ("https://www.rxpepsdirect.com/peptides/format/nasal", False),
    ("http://[::1/x", False)])
def test_a_discussion_is_a_thread_or_a_question(url, thread):
    assert search.discussion_url(url) is thread


@pytest.mark.parametrize("module", ["weltsuche.dorks", "weltsuche.angles"])
def test_search_and_dorks_import_in_either_order(module):
    # search read dorks' tables while it loaded, and dorks imports search: dorks first broke (2026-12-01)
    done = subprocess.run([sys.executable, "-c", f"import {module}"], capture_output=True, text=True, timeout=120,
                          check=False)
    assert done.returncode == 0, done.stderr[-500:]


def test_a_long_cut_keeps_a_quarter_of_it_for_discussions():
    shops = [Hit(title=f"s{k}", url=f"https://s{k}.example/") for k in range(30)]
    threads = [Hit(title=f"t{k}", url=f"https://f.example/threads/{k}/") for k in range(10)]
    kept, moved = search.with_discussions([*shops, *threads], 20)
    assert moved == 5 and [h.title for h in kept[15:]] == ["t0", "t1", "t2", "t3", "t4"]
    assert search.with_discussions([*shops, *threads], 4)[1] == 2


def test_the_discussion_quota_brings_threads_up_into_the_cut():
    shops = [Hit(title=f"s{k}", url=f"https://s{k}.example/") for k in range(6)]
    threads = [Hit(title=u, url=u) for u in _THREADS]
    # the last two shops of the cut give their places to the two threads past it
    kept, moved = search.with_discussions([*shops, *threads], 4)
    assert [h.title for h in kept] == ["s0", "s1", *_THREADS] and moved == 2
    # a thread within the cut keeps its rank and counts: one more comes up of the two past it
    third = Hit(title="t3", url="https://news.ycombinator.com/item?id=3")
    kept, moved = search.with_discussions([shops[0], threads[0], *shops[1:], threads[1], third], 4)
    assert [h.title for h in kept] == ["s0", _THREADS[0], "s1", _THREADS[1]] and moved == 1
    kept, moved = search.with_discussions([*threads, *shops], 4)
    assert [h.title for h in kept] == [*_THREADS, "s0", "s1"] and moved == 0


def test_a_search_of_the_default_engines_asks_the_discussion_lane_and_keeps_two_threads(monkeypatch):
    asked = []
    _shops_and_threads(monkeypatch, asked)
    rt = SimpleNamespace(config=config(), http=None, breakers=OpenBreakers(), cache=None)
    r = run(search.search(rt, "semax oxytocin nasal spray", "en", None, None, 5, discuss=True))
    assert asked == ["google", "startpage", "ecosia", "duckduckgo", "brave", "yahoo", "wikipedia", "reddit"]
    assert [h.url for h in r.results] == ["https://shop0.example/", "https://shop1.example/",
                                          "https://shop2.example/", *_THREADS]
    assert r.summary.endswith("; discussion lane: reddit asked too; 2 of the results are discussions, 2 of them "
                              "kept in the first 5 by the quota of 2")
    # a german search asks the lane too, but keeps no english threads by force (2026-12-01)
    r = run(search.search(rt, "semax oxytocin nasensprays", "de", None, None, 5, discuss=True))
    assert not any("reddit.com" in h.url for h in r.results)


@pytest.mark.parametrize("kwargs", [dict(engines_arg=["google"]), dict(sites=["example.org"]),
                                    dict(filetype="pdf"), dict(query="semax site:example.org"),
                                    dict(discuss=False), dict(cfg=config(DISCUSSION_ENGINES={"*": []}))])
def test_no_discussion_lane_for_named_engines_sites_a_file_type_or_when_turned_off(monkeypatch, kwargs):
    asked = []
    _shops_and_threads(monkeypatch, asked)
    rt = SimpleNamespace(config=kwargs.pop("cfg", config()), http=None, breakers=OpenBreakers(), cache=None)
    args = {"query": "semax nasal spray", "engines_arg": None, "discuss": True, **kwargs}
    r = run(search.search(rt, args.pop("query"), "en", None, args.pop("engines_arg"), 5, **args))
    assert "reddit" not in asked and "discussion lane" not in r.summary


@pytest.mark.parametrize("kwargs", [dict(sites=["reddit.com"]), dict(sites=["example.org", "www.reddit.com"]),
                                    dict(query="semax nasal spray site:reddit.com")])
def test_a_search_limited_to_the_lanes_own_site_still_asks_it(monkeypatch, kwargs):
    asked = []
    _shops_and_threads(monkeypatch, asked)
    rt = SimpleNamespace(config=config(), http=None, breakers=OpenBreakers(), cache=None)
    args = {"query": "semax nasal spray", "discuss": True, **kwargs}
    r = run(search.search(rt, args.pop("query"), "en", None, None, 5, **args))
    assert "reddit" in asked
    assert [h.url for h in r.results if "/comments/" in h.url] == _THREADS


def test_the_discussion_lanes_answer_does_not_keep_a_search_whose_web_engines_failed_from_escalating(monkeypatch):
    asked = []
    _shops_and_threads(monkeypatch, asked, web=False)
    rt = _escalating_rt(config(SEARCH_ESCALATION=["deep"]))
    r = run(search.search(rt, "semax nasal spray", "en", None, None, 8, escalate=True, discuss=True))
    assert asked[-1] == "bing" and "escalation: every web engine asked failed" in r.summary
    assert {h.url for h in r.results} >= {"https://shop0.example/bing", *_THREADS}


def test_a_deep_pool_asks_the_paged_engines_for_all_the_results_and_cuts_late_snippets(monkeypatch):
    wanted = {}

    async def fake_run(name, http, breakers, cache, cfg, query, lang, region, n, params=None):
        wanted[name] = n
        return ([Hit(title=f"{name} {k}", url=f"https://{name}.org/{k}", snippet="s" * 300) for k in range(n)],
                EngineStatus(engine=name, ok=True, count=n))

    monkeypatch.setattr(engines_mod, "run", fake_run)
    rt = SimpleNamespace(config=config(), http=None, breakers=OpenBreakers(), cache=None)
    r = run(search.search(rt, "semax nasal spray", "en", None, None, 60, discuss=True))
    # google and reddit page on; the scraped engines stay on their first page
    assert wanted == {"google": 60, "startpage": 10, "ecosia": 10, "duckduckgo": 10, "brave": 10, "yahoo": 10, "wikipedia": 10,
                      "reddit": 60}
    assert len(r.results) == 60
    assert [len(h.snippet) for h in r.results[29:31]] == [300, 160]
    assert "snippets past the 30th result cut to 160 characters" in r.summary
