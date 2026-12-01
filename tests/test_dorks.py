"""offline checks of weltsuche/dorks.py: the tokenizer's edge cases, the
rewrite per engine (the dialects follow the live matrix of 2026-11-24), the
filters, explain, and the presets: valid queries, none aimed at credentials,
secrets, login or admin pages or vulnerable systems, and the file presets
refuse queries that would be. the second half holds one regression test per
bug the second pass found (2026-11-24), seeded property checks, and
dork_search against a fake search()."""

import asyncio
import random
import re
import time
from datetime import date, timedelta
from types import SimpleNamespace

import pytest

from tests.helpers import config
from weltsuche import dorks
from weltsuche.dorks import AROUND, CLOSE, NOT, OP, OPEN, OR, PHRASE, RANGE, WORD
from weltsuche.models import EngineStatus, Hit, SearchReply

TODAY = date(2026, 11, 24)


def kinds(q):
    return [(t.kind, t.sign, t.name or t.text, t.value) for t in dorks.tokenize(q)]


def tr(q, engine):
    return dorks.translate(q, engine, today=TODAY)


# -- tokenizer -----------------------------------------------------------------

def test_words_and_phrases():
    assert kinds("rust async") == [(WORD, "", "rust", ""), (WORD, "", "async", "")]
    assert kinds('"exact phrase" x') == [(PHRASE, "", "exact phrase", ""), (WORD, "", "x", "")]
    assert kinds('-"not this" +must') == [(PHRASE, "-", "not this", ""), (WORD, "+", "must", "")]
    # typographic quotes, as autocorrect writes them, are quotes too
    assert kinds("„Bedienungsanleitung Waschmaschine“ pdf")[0] == (PHRASE, "", "Bedienungsanleitung Waschmaschine", "")
    assert kinds("“smart quotes”")[0] == (PHRASE, "", "smart quotes", "")
    # spaces inside a phrase collapse; an empty phrase carries nothing
    assert kinds('"a   b"') == [(PHRASE, "", "a b", "")]
    assert kinds('"" x') == [(WORD, "", "x", "")]


def test_unclosed_quote_runs_to_the_end_and_is_closed_on_output():
    (t,) = dorks.tokenize('"open phrase')
    assert (t.kind, t.text, t.closed) == (PHRASE, "open phrase", False)
    q, notes = tr('"open phrase', "startpage")
    assert q == '"open phrase"' and any("closed the quote" in n for n in notes)


def test_operators_and_values():
    assert kinds("site:docs.rs tokio") == [(OP, "", "site", "docs.rs"), (WORD, "", "tokio", "")]
    assert kinds("SITE:Docs.rs")[0][:2] == (OP, "")          # names are case-insensitive
    t = dorks.tokenize('intitle:"release notes" tokio')[0]
    assert (t.kind, t.name, t.value, t.quoted) == (OP, "intitle", "release notes", True)
    assert kinds("-site:pinterest.com")[0] == (OP, "-", "site", "pinterest.com")
    assert kinds("site:reddit.com/r/headphones")[0][3] == "reddit.com/r/headphones"
    assert kinds("date:>20250101 mime:pdf")[0] == (OP, "", "date", ">20250101")
    t = dorks.tokenize("year>2020")[0]
    assert (t.kind, t.name, t.value, t.sep) == (OP, "year", ">2020", "")
    assert dorks.render(dorks.tokenize("year>2020 q<5")) == "year>2020 q<5"


@pytest.mark.parametrize("q", [
    "std::vector", "https://example.com/a", "language:python", "Special:Export", "10:30", r"C:\Users",
    "title:", "site:", "intitle:", "stars:>100", "re:Invent", "mailto:x@y.org", "lang:english", "loc:London",
    "date:yesterday", "file:///etc", "ip:localhost",
])
def test_colon_words_that_are_no_operators(q):
    assert all(t.kind == WORD for t in dorks.tokenize(q)), dorks.tokenize(q)


def test_or_pipe_and_not():
    assert [k for k, *_ in kinds("a OR b | c")] == [WORD, OR, WORD, OR, WORD]
    assert [k for k, *_ in kinds("a or b")] == [WORD, WORD, WORD]   # lowercase or is a word
    assert [k for k, *_ in kinds("site:a.com|site:b.com")] == [OP, OR, OP]
    assert [k for k, *_ in kinds("python NOT java AND rust")] == [WORD, NOT, WORD, "and", WORD]
    assert kinds("-OR")[0] == (WORD, "-", "OR", "")


def test_groups():
    assert [k for k, *_ in kinds("(site:a.com OR site:b.com) x")] == [OPEN, OP, OR, OP, CLOSE, WORD]
    assert [k for k, *_ in kinds("((a OR b) c)")] == [OPEN, OPEN, WORD, OR, WORD, CLOSE, WORD, CLOSE]
    assert kinds("-(a OR b)")[0] == (OPEN, "-", "", "")
    # a bracket that belongs to the word stays in it
    assert kinds("(f(x) OR g)") == [(OPEN, "", "", ""), (WORD, "", "f(x)", ""), (OR, "", "OR", ""),
                                    (WORD, "", "g", ""), (CLOSE, "", "", "")]
    assert [t.text for t in dorks.tokenize("f(x) y)")] == ["f(x)", "y)"]       # nothing open: a word
    assert [k for k, *_ in kinds("site:docs.rs)")] == [WORD]                   # unbalanced: kept whole
    assert [k for k, *_ in kinds("(site:docs.rs)")] == [OPEN, OP, CLOSE]


def test_around_ranges_and_signs():
    assert kinds("tokio AROUND(3) deadlock")[1] == (AROUND, "", "3", "")
    assert kinds("laptop 500..800 euro")[1] == (RANGE, "", "500..800", "")
    assert kinds("$10..$50")[0][0] == RANGE
    assert kinds("-5 degrees")[0] == (WORD, "", "-5", "")        # a negative number, not an exclusion
    assert kinds("+49 30 1234")[0] == (WORD, "", "+49", "")
    assert kinds("e-mail C++ -")[0:3] == [(WORD, "", "e-mail", ""), (WORD, "", "C++", ""), (WORD, "", "-", "")]


def test_allin_takes_the_words_after_it():
    assert kinds("allintitle: tokio changelog") == [(OP, "", "allintitle", "tokio changelog")]
    assert kinds('allintitle:tokio "release notes" -x') == [(OP, "", "allintitle", 'tokio "release notes"'),
                                                           (WORD, "-", "x", "")]
    assert kinds("allintitle:") == [(WORD, "", "allintitle:", "")]


@pytest.mark.parametrize("q", [
    "rust async", '"exact phrase" -word +must', "tokio (site:docs.rs OR site:crates.io) -site:reddit.com",
    'intitle:"release notes" tokio after:2025-06-01', "a OR b | c", "-(a OR b) c", "tokio AROUND(3) deadlock",
    "year>2020 tld:edu", "laptop 500..800", "allintitle:tokio changelog", "f(x) OR g(y)",
])
def test_render_round_trip(q):
    assert dorks.render(dorks.tokenize(q)) == q


def test_empty_and_odd_input_never_raises():
    for q in ["", "   ", None, ")", "(", '"', "-", "|", "OR", "((((", "))))", 'a"b"c', "site:(a OR b)", "\u3000x\u3000"]:
        dorks.tokenize(q)
        for engine in dorks.WEB_ENGINES:
            dorks.translate(q or "", engine)
        dorks.explain(q or "")
        dorks.filters(q or "")


# -- translate, engine by engine ----------------------------------------------------

def test_plain_queries_pass_unchanged_everywhere():
    for engine in dorks.WEB_ENGINES:
        assert tr("rust async runtime comparison", engine) == ("rust async runtime comparison", [])
        assert tr('"exact phrase" -spam', engine) == ('"exact phrase" -spam', [])


def test_google_dialect():
    q, notes = tr("transformer survey ext:pdf", "startpage")
    assert q == "transformer survey filetype:pdf" and "0.6" in notes[0]
    assert tr("python tutorial NOT w3schools", "google")[0] == "python tutorial -w3schools"
    assert tr("+zigbee thermostat", "startpage")[0] == '"zigbee" thermostat'
    q, notes = tr("tesla lang:de loc:ch", "startpage")
    assert q == "tesla" and any('lang="de"' in n for n in notes) and any('region="ch"' in n for n in notes)
    q, notes = tr("cache:docs.rs tokio", "google")
    assert q == "tokio" and any("wayback" in n for n in notes)
    assert tr("allintitle: tokio changelog after:2025-06-01", "startpage")[0] == \
        "allintitle:tokio changelog after:2025-06-01"
    assert tr("mime:pdf host:habr.com title:обзор", "startpage")[0] == "filetype:pdf site:habr.com intitle:обзор"
    assert tr("date:20250101..20250601 x", "google")[0] == "after:2025-01-01 before:2025-06-02 x"
    assert tr("year>2020 tld:edu kernel", "google")[0] == "after:2020-01-01 site:edu kernel"
    assert tr("tokio AROUND(3) deadlock 2016..2017", "google")[0] == "tokio AROUND(3) deadlock 2016..2017"


def test_yandex_dialect():
    assert tr("lm358 filetype:pdf", "yandex") == ("lm358 mime:pdf", ["filetype:pdf sent as mime:pdf for yandex"])
    assert tr("intitle:обзор смартфон", "yandex")[0] == "title:обзор смартфон"
    assert tr("tokio (site:docs.rs OR site:crates.io)", "yandex")[0] == "tokio (site:docs.rs | site:crates.io)"
    assert tr("rust after:2025-06-01", "yandex")[0] == "rust date:>20250601"
    assert tr("rust after:2016-01-01 before:2017-01-01", "yandex")[0] == "rust date:20160101..20161231"
    assert tr("site:reddit.com/r/headphones dx5", "yandex")[0] == "url:reddit.com/r/headphones/* dx5"
    assert tr("tesla lang:de", "yandex")[0] == "tesla lang:de"
    q, notes = tr("tesla lang:ja", "yandex")
    assert q == "tesla" and "for ja" in notes[0]
    assert tr("mime:pdf date:>20250101", "yandex") == ("mime:pdf date:>20250101", [])


def test_bing_family():
    # duckduckgo and yahoo drop an intitle: term with its word: the word is kept instead
    q, notes = tr("intitle:changelog tokio", "duckduckgo")
    assert q == "changelog tokio" and "2026-11-24" in notes[0]
    assert tr("intitle:changelog tokio", "yahoo")[0] == "changelog tokio"
    assert tr('intitle:"release notes" tokio', "duckduckgo")[0] == '"release notes" tokio'
    assert tr("inurl:changelog tokio", "yahoo")[0] == "changelog tokio"
    assert tr("lm358 ext:pdf", "duckduckgo")[0] == "lm358 filetype:pdf"
    assert tr("lm358 ext:pdf", "brave") == ("lm358 ext:pdf", [])        # brave reads both (ext: 1.00)
    assert tr("lm358 filetype:pdf location:at", "bing") == ("lm358 filetype:pdf location:at", [])
    assert tr("lm358 ext:pdf", "yahoo")[0] == "lm358 filetype:pdf"
    # the bing index reads after: as the words after, 2025, 06, 01: no filter
    assert tr("rust after:2025-06-01", "yahoo")[0] == "rust"
    assert tr("intext:changelog tokio", "bing")[0] == "inbody:changelog tokio"
    assert tr("intext:changelog tokio", "brave")[0] == "inbody:changelog tokio"
    assert tr("tesla lang:de loc:ch", "bing")[0] == "tesla language:de loc:ch"
    assert tr("tesla language:de", "brave")[0] == "tesla lang:de"
    assert tr("allintitle: tokio changelog", "brave")[0] == "intitle:tokio intitle:changelog"
    assert tr("python NOT java", "brave")[0] == "python NOT java"


def test_dates_become_a_freshness_window_or_a_note():
    r = dorks.rewrite("rust release after:2026-11-01", "duckduckgo", today=TODAY)
    assert r.query == "rust release" and r.params == {"time": "month"} and "time=month" in r.notes[0]
    assert dorks.rewrite("x after:2026-11-23", "brave", today=TODAY).params == {"time": "day"}
    # bing's filter reaches this client unapplied (measured 2026-11-24): no window, a note
    r = dorks.rewrite("x after:2026-11-20", "bing", today=TODAY)
    assert r.query == "x" and r.params == {} and r.notes == ["bing has no date operator: after:2026-11-20 left out"]
    assert dorks.rewrite("x after:2026-11-20", "baidu", today=TODAY).params == {"time": "week"}
    assert dorks.rewrite("x after:2026-11-20", "naver", today=TODAY).params == {"time": "week"}
    assert dorks.rewrite("x after:2026-11-20", "naver_blog", today=TODAY).params == {"time": "week"}
    r = dorks.rewrite("x after:2026-03-01", "duckduckgo", today=TODAY)
    assert r.params == {"time": "year"}
    r = dorks.rewrite("x after:2026-03-01", "yahoo", today=TODAY)          # yahoo's filter stops at a month
    assert r.query == "x" and not r.params and "a month at most" in r.notes[0]
    assert dorks.rewrite("x after:2026-11-10", "yahoo", today=TODAY).params == {"time": "month"}
    r = dorks.rewrite("x after:2020-01-01", "duckduckgo", today=TODAY)
    assert r.query == "x" and not r.params and "a year at most" in r.notes[0]
    r = dorks.rewrite("x before:2017-01-01", "brave", today=TODAY)
    assert r.query == "x" and not r.params and "left out" in r.notes[0]
    assert tr("x after:2025-06-01", "marginalia")[0] == "x year>2025"
    assert tr("x after:2016-01-01 before:2017-01-01", "marginalia")[0] == "x year=2016"
    assert tr("x before:2017-01-01", "marginalia")[0] == "x year<2016"
    q, notes = tr("x after:2025-13-45", "startpage")
    assert q == "x" and "not a date" in notes[0]
    # the end of the calendar is no crash
    for odd in ("date:9999*", "year=9999", "date:99991231..99991231", "after:9999-12-31 before:0001-01-01",
                "date:20250230", "year<0000"):
        for engine in ("startpage", "yandex", "marginalia", "duckduckgo"):
            q, notes = tr(f"x {odd}", engine)
            assert q.startswith("x"), (engine, odd, q)


def test_sites_an_engine_cannot_take_become_filters():
    r = dorks.rewrite("rust 异步 site:zhihu.com", "baidu", today=TODAY)
    assert r.query == "rust 异步" and r.sites == ["zhihu.com"] and "captcha" in r.notes[0]
    r = dorks.rewrite("rust (site:zhihu.com OR site:cnblogs.com)", "baidu", today=TODAY)
    assert r.query == "rust" and r.sites == ["zhihu.com", "cnblogs.com"]
    r = dorks.rewrite("rust -site:csdn.net", "baidu", today=TODAY)
    assert r.query == "rust" and r.exclude_sites == ["csdn.net"]
    # nothing else to search for: the site's name carries the query
    r = dorks.rewrite("site:docs.rs", "baidu", today=TODAY)
    assert r.query == "docs.rs" and r.sites == ["docs.rs"]
    # wikipedia searches itself: no site filter (it would drop every hit)
    r = dorks.rewrite("rust site:reddit.com filetype:pdf", "wikipedia", today=TODAY)
    assert r.query == "rust" and not r.sites and not r.filetype and len(r.notes) == 2


def test_file_types_an_engine_ignores():
    r = dorks.rewrite("머신러닝 filetype:pdf", "naver", today=TODAY)
    assert r.query == "머신러닝 pdf" and r.filetype == "pdf"
    r = dorks.rewrite("深度学习 综述 filetype:pdf", "so360", today=TODAY)
    assert r.query == "深度学习 综述 pdf" and r.filetype == "pdf"
    assert tr("x filetype:pdf", "seznam") == ("x filetype:pdf", [])


def test_engines_without_or_keep_the_first_alternative():
    q, notes = tr("파이썬 (site:tistory.com | site:velog.io)", "naver")
    assert q == "파이썬 site:tistory.com" and "site:velog.io" in notes[0]
    q, notes = tr('"rtx 4090" OR "rx 7900" benchmark', "marginalia")
    assert q == '"rtx 4090" benchmark' and '"rx 7900"' in notes[0]
    q, notes = tr("linux (kernel OR scheduler) -windows", "marginalia")
    assert q == "linux kernel -windows" and any("brackets" in n or "OR" in n for n in notes)
    # a stray OR at the start joins nothing: the term after it stays
    assert tr("OR kernel", "naver")[0] == "kernel"


def test_unknown_engines_get_the_query_as_typed():
    for engine in ("github", "arxiv", "pubmed", "amazon", "no-such-engine"):
        assert tr("topic:mcp language:python stars:>500 site:x.com", engine) == \
            ("topic:mcp language:python stars:>500 site:x.com", [])


_PROPERTY_QUERIES = [
    "lm358 datasheet filetype:pdf intitle:texas", "rust release site:blog.rust-lang.org after:2025-06-01",
    '"release notes" tokio inurl:changelog -spam', "python tutorial NOT w3schools +asyncio",
    "tesla model 3 lang:de loc:ch test", "mime:pdf host:habr.com обзор смартфон date:>20250101",
    "related:docs.rs cache:docs.rs crate docs", "year>2020 tld:edu linux kernel", "tokio AROUND(3) deadlock 2016..2017",
    "인공지능 site:tistory.com 강좌 filetype:pdf", "深度学习 综述 intitle:综述 inurl:pdf",
]


@pytest.mark.parametrize("q", _PROPERTY_QUERIES)
def test_plain_words_never_change(q):
    """every plain word of the query reaches every engine, in order."""
    plain = [t.text for t in dorks.tokenize(q) if t.kind == WORD and not t.sign and t.text != "*"]
    for engine in dorks.WEB_ENGINES:
        out = [t.text for t in dorks.tokenize(tr(q, engine)[0]) if t.kind == WORD]
        it = iter(out)
        assert all(w in it for w in plain), (engine, q, out)


def test_nothing_is_dropped_without_a_note():
    for q in _PROPERTY_QUERIES:
        for engine in dorks.WEB_ENGINES:
            r = dorks.rewrite(q, engine, today=TODAY)
            if r.changed:
                assert r.notes, (engine, q, r.query)


# -- filters ----------------------------------------------------------------------

def test_filters():
    assert dorks.filters("tokio (site:docs.rs OR site:crates.io) -site:reddit.com filetype:pdf") == \
        {"sites": ["docs.rs", "crates.io"], "exclude_sites": ["reddit.com"], "filetype": "pdf"}
    assert dorks.filters("site:reddit.com/r/headphones host:www.ti.com url:habr.com/ru/*")["sites"] == \
        ["reddit.com", "www.ti.com", "habr.com"]
    # an alternative is no restriction
    assert dorks.filters("site:a.com OR foo")["sites"] == []
    assert dorks.filters("(site:a.com OR foo)")["sites"] == []
    assert dorks.filters("rust async") == {"sites": [], "exclude_sites": [], "filetype": ""}


# -- explain and describe -----------------------------------------------------------

def test_explain():
    assert dorks.explain("rust async runtime") == []
    rows = {op: (value, meaning) for op, value, meaning in
            dorks.explain('tokio site:docs.rs -site:reddit.com filetype:pdf "a b" -spam x OR y AROUND(2) 5..9')}
    assert rows["site:"][0] == "docs.rs" and "baidu" in rows["site:"][1]
    assert rows["-site:"][1].startswith("no pages from reddit.com")
    assert "mime:pdf: yandex" in rows["filetype:"][1]
    assert rows['"..."'][0] == "a b" and rows["-"][0] == "spam"
    assert "first alternative only" in rows["OR"][1] and "sent as |" in rows["OR"][1]
    assert "google only" in rows["AROUND"][1] and "google only" in rows[".."][1]
    (row,) = dorks.explain("cache:docs.rs")
    assert "retired" in row[2]


def test_describe_never_raises():
    reply = dorks.describe("lm358 filetype:pdf site:ti.com", ["yandex", "baidu", "github"])
    assert not reply.error
    assert [e.engine for e in reply.engines] == ["yandex", "baidu"]
    assert reply.engines[0].query == "lm358 mime:pdf site:ti.com"
    assert reply.engines[1].sites == ["ti.com"]
    assert any("github" in n for n in reply.notes)
    assert reply.filters == {"sites": ["ti.com"], "filetype": "pdf"}
    assert dorks.describe("rust async").notes == ["no search operators in the query"]
    assert dorks.describe(None).error == "" or dorks.describe(None).error


# -- presets ------------------------------------------------------------------------

LANGS = ["en", "de", "fr", "es", "it", "pt", "nl", "pl", "cs", "sv", "ru", "uk", "zh", "zh-TW", "ja", "ko", "tr",
         "ar", "he", "fi", None]


# what no preset may contain on its own: credentials, secrets, configuration,
# backups, logs, login and admin pages, vulnerabilities
FORBIDDEN = re.compile(r"(?i)pass(?:word|wd)|credential|secret|token|api[_ -]?key|private key|id_rsa|\.env\b|"
                       r"wp-config|htpasswd|config|backup|dump|\.sql|\.bak|\.log\b|\blog\b|login|log ?in|sign ?in|"
                       r"admin|phpmyadmin|cpanel|webmail|dashboard|vuln|exploit|cve|inject|xss|shell|leak|"
                       r"intranet|confidential|/etc|\.git\b|\.svn|\.ds_store")


@pytest.mark.parametrize("name", list(dorks.PRESETS))
def test_presets_build_valid_queries(name):
    for lang in LANGS:
        queries = dorks.preset(name, "lm358 op amp", lang=lang)
        assert queries and len(queries) == len(set(queries)), (name, lang)
        for q in queries:
            assert "lm358 op amp" in q and q != "lm358 op amp", (name, lang, q)
            tokens = dorks.tokenize(q)
            # balanced brackets, every operator one weltsuche knows
            depth = 0
            for t in tokens:
                depth += {OPEN: 1, CLOSE: -1}.get(t.kind, 0)
                assert depth >= 0
            assert depth == 0, q
            assert all(t.name in dorks.OPS for t in tokens if t.kind == OP), q
            assert not FORBIDDEN.search(q), (name, lang, q)
            for engine in dorks.WEB_ENGINES:
                dorks.translate(q, engine)


def test_file_presets_take_their_types():
    assert dorks.preset("files", "lm358", types=["pdf"]) == ["lm358 filetype:pdf", "lm358 inurl:pdf",
                                                            'lm358 "index of" pdf']
    assert "lm358 (filetype:xls OR filetype:xlsx)" in dorks.preset("files", "lm358", types=["xlsx", "xls"])
    queries = dorks.preset("directories", "lm358", types=["pdf", "epub"])
    assert 'intitle:"index of" lm358 epub' in queries and 'intitle:"index of" lm358 (pdf OR epub)' in queries
    assert dorks.preset("files", "lm358", limit=2) == ["lm358 filetype:pdf", "lm358 (filetype:doc OR filetype:docx)"]


@pytest.mark.parametrize("name, query, types", [
    ("files", "router default password", None), ("files", "passwords.txt", None), ("files", "id_rsa", None),
    ("files", "wp-config", None), ("files", "site .env", None), ("files", "aws secret key", None),
    ("files", "mysql dump", None), ("files", "error log", None), ("files", "lm358", ["sql"]),
    ("files", "lm358", ["env"]), ("files", "lm358", ["key"]), ("files", "lm358", ["log"]),
    ("directories", "backup", None), ("directories", "admin", None), ("directories", "lm358", ["bak"]),
    ("directories", "private photos", None), ("docs", "router default password", None),
    ("docs", "api key", None), ("files", "пароль wifi", None), ("files", "密码 列表", None),
    ("files", "phpmyadmin", None), ("files", "vulnerable servers", None), ("files", "cve-2024-3094", None),
])
def test_presets_refuse_what_targets_secrets_or_systems(name, query, types):
    with pytest.raises(dorks.PresetError):
        dorks.preset(name, query, types=types)
    reply = dorks.plan(name, query, types=types)
    assert reply.error and not reply.queries


def test_research_about_security_software_is_fine():
    assert dorks.preset("reviews", "password manager", lang="en")
    assert dorks.preset("papers", "password hashing argon2", lang="en")
    assert dorks.preset("discussions", "vulnerability disclosure", lang="en")
    assert dorks.preset("files", "climate vulnerability report", types=["pdf"])
    assert dorks.preset("files", "密码学 综述", types=["pdf"])          # cryptography is no password


def test_preset_errors_and_plan():
    with pytest.raises(dorks.PresetError):
        dorks.preset("pastes", "x")
    with pytest.raises(dorks.PresetError):
        dorks.preset("files", "   ")
    p = dorks.plan("nope", "x")
    assert "unknown preset" in p.error and "files" in p.error
    p = dorks.plan("files", "lm358", limit=2)
    assert len(p.queries) == 2 and "first 2 kept" in p.notes[0]
    p = dorks.plan("reviews", "topping dx5", lang="de")
    assert not p.error and p.queries[0] == "intitle:Test topping dx5" and p.lang == "de"
    assert dorks.plan("forums", "x", lang="zh-TW").queries[2] == "x (site:ptt.cc OR site:mobile01.com OR site:dcard.tw)"
    assert dorks.plan("files", None).error


def rw(q, engine):
    return dorks.rewrite(q, engine, today=TODAY)


# -- never raises, whatever the caller passes ----------------------------------------------

@pytest.mark.parametrize("call", [
    lambda: dorks.describe(123), lambda: dorks.describe(None), lambda: dorks.describe(b"site:x.com y"),
    lambda: dorks.describe("x site:a.com", [5, None]), lambda: dorks.plan(5, "x"), lambda: dorks.plan("files", 123),
    lambda: dorks.plan("files", "x", lang=["de"]), lambda: dorks.plan("files", "x", types=5),
    lambda: dorks.plan("files", "x", limit=[2]), lambda: dorks.plan(None, None, None, None, None),
    lambda: dorks.rewrite(123, "github"), lambda: dorks.rewrite("x", None), lambda: dorks.rewrite("x", 5),
    lambda: dorks.rewrite(b"site:a.com x", "baidu"), lambda: dorks.rewrite("x site:a.com", "baidu", today="today"),
    lambda: dorks.explain(123), lambda: dorks.explain("site:a.com", engines="yandex"), lambda: dorks.support(["x"]),
    lambda: dorks.filters(5), lambda: dorks.translate(None, None),
])
def test_wrong_types_never_raise(call):
    # describe(123), plan(5, "x"), plan("files", 123) and rewrite(123, ...)
    # raised from their own error replies; explain(123) and support([..])
    # raised outright
    assert "weltsuche bug" not in repr(call())


def test_wrong_types_get_a_reason():
    assert dorks.describe(None).notes[0].startswith("empty query")
    assert dorks.describe(123).query == "123"
    assert "lang is an iso 639-1 code" in dorks.plan("files", "x", lang=["de"]).error
    assert "types is a list" in dorks.plan("files", "x", types=5).error
    assert "limit is a number" in dorks.plan("files", "x", limit="abc").error
    with pytest.raises(dorks.PresetError):
        dorks.preset("files", "x", limit="abc")
    assert dorks.plan(5, "x").error.startswith("unknown preset '5'")
    assert "limit=0 is no count" in " ".join(dorks.plan("files", "x", limit=0).notes)


def test_engines_and_types_given_as_one_string():
    # engines="yandex" was read letter by letter: y, a, n, d, e, x
    reply = dorks.describe("x site:a.com", "yandex")
    assert [e.engine for e in reply.engines] == ["yandex"] and not reply.notes
    assert [e.engine for e in dorks.describe("x", "baidu, yandex").engines] == ["baidu", "yandex"]
    # types="pdf" was refused as the file type 'p'
    assert dorks.preset("files", "lm358", types="pdf") == dorks.preset("files", "lm358", types=["pdf"])
    assert "lm358 (filetype:xlsx OR filetype:csv)" in dorks.preset("files", "lm358", types="xlsx, csv")


# -- the policy guards ---------------------------------------------------------------

@pytest.mark.parametrize("name, query", [
    # \b counted _ and digits as part of the word: all of these passed
    ("files", "wifi_passwords"), ("files", "password_list"), ("files", "db_backup_2024"),
    ("files", "error_log_2024"), ("directories", "site_backup"), ("files", "mypassword"),
    ("files", "Passwörter Liste"), ("files", "passw0rd"), ("files", "p@ssword list"),
    # languages the guard did not know
    ("files", "Kennwort Liste"), ("files", "Zugangsdaten"), ("files", "סיסמה"), ("files", "كلمة المرور"),
    ("files", "รหัสผ่าน"), ("files", "mật khẩu wifi"), ("docs", "router 暗証番号"), ("files", "CVE 2024 3094"),
    # the query's own operators went into the presets unchecked
    ("files", "wordpress filetype:sql"), ("files", "x ext:env"), ("docs", "router filetype:log"),
    ("forums", "x filetype:sql"), ("forums", "inurl:wp-login.php"), ("reviews", 'intitle:"phpmyadmin" x'),
    ("discussions", "x inurl:.env"), ("papers", "x mime:pem"),
])
def test_guard_bypasses_are_refused(name, query):
    with pytest.raises(dorks.PresetError):
        dorks.preset(name, query)
    assert dorks.plan(name, query).error


def test_guards_keep_research_and_manuals():
    assert dorks.preset("files", "암호화폐 백서", types=["pdf"])          # a crypto white paper is no password
    assert dorks.preset("papers", "passwordless authentication fido2")
    assert dorks.preset("docs", 'cisco intitle:"configuration guide"')   # a manual's title, no target
    assert dorks.preset("forums", "inurl:forum tokio")
    assert dorks.preset("files", "climate report filetype:pdf")
    assert dorks.preset("reviews", 'intitle:"password manager" bitwarden')   # a review's title names its subject
    with pytest.raises(dorks.PresetError):
        dorks.preset("forums", "intext:password filetype:txt")             # the secret itself, in the text
    with pytest.raises(dorks.PresetError):
        dorks.preset("files", 'intitle:"password manager"')                # the file presets check every word


# -- rewrite semantics ----------------------------------------------------------------

def test_a_file_type_alternative_is_no_filter():
    # so360 kept only the .doc hits of filetype:pdf OR filetype:doc
    r = rw("x filetype:pdf OR filetype:doc", "so360")
    assert r.query == "x pdf | doc" and r.filetype == ""
    assert all("filters no hits" in n for n in r.notes[:2])
    # a second top-level file type cannot hold too: noted, not a second filter
    r = rw("x filetype:pdf filetype:doc", "naver")
    assert r.filetype == "pdf" and any("a file has one type" in n for n in r.notes)


def test_negated_and_alternative_dates():
    # -after: was sent as after: (date:>..., year>...): "not after" became "after"
    for engine in ("yandex", "marginalia", "duckduckgo"):
        r = rw("rust -after:2025-06-01", engine)
        assert r.query == "rust" and not r.params and "negated date" in r.notes[0], engine
    assert rw("rust -after:2025-06-01", "startpage").query == "rust -after:2025-06-01"
    # an OR of dates became an AND of both, an impossible range on yandex
    q = "rust (after:2025-01-01 OR before:2020-01-01)"
    assert rw(q, "startpage").query == q
    r = rw(q, "yandex")
    assert r.query == "rust" and all("one side of an alternative" in n for n in r.notes)
    r = rw("rust after:2025-01-01 before:2020-01-01", "yandex")
    assert r.query == "rust" and "no day is on or after" in r.notes[0]


def test_dates_weltsuche_cannot_read_or_still_to_come():
    # the note said "left out" while google got after:2025-13-45 anyway
    r = rw("x after:2025-13-45 before:2026-01-01", "startpage")
    assert r.query == "x before:2026-01-01" and "not a date" in r.notes[0]
    # a day still to come became time=day
    r = rw("x after:2030-01-01", "duckduckgo")
    assert r.query == "x" and not r.params and "still to come" in r.notes[0]
    assert rw("x before:0001-01-01", "marginalia").query.startswith("x")    # the calendar's first day
    # the engine's own date syntax stays where it was typed
    assert rw("before:2017-01-01 tokio after:2016-01-01", "google").query == "before:2017-01-01 tokio after:2016-01-01"


def test_a_query_that_only_excludes_skips_the_engine():
    # baidu and wikipedia were sent an empty query
    for engine in ("baidu", "wikipedia"):
        r = rw("-site:pinterest.com", engine)
        assert r.query == "" and "skip" in r.notes[-1], engine
    assert rw("-site:pinterest.com", "baidu").exclude_sites == ["pinterest.com"]
    # nothing the engine can read was sent as typed: naver got its |, marginalia its brackets
    for q, engine in (("( related:x.com )", "marginalia"), ("related:x.com | cache:docs.rs", "naver"),
                      ("cache:docs.rs", "google")):
        r = rw(q, engine)
        assert r.query == "" and any("skip" in n for n in r.notes), (q, engine)
    # a query of exclusions only goes as the engine can say it, as on google
    assert rw("-( a | b )", "naver").query == "-a -b"


def test_negated_alternatives_need_no_or():
    # -(a OR b) lost the exclusion of b (and on marginalia both)
    for engine in ("naver", "daum", "seznam", "marginalia"):
        r = rw("linux -(windows OR macos)", engine)
        assert r.query == "linux -windows -macos" and "the same exclusion" in r.notes[0], engine
    assert rw("linux -(windows OR macos)", "startpage").query == "linux -(windows OR macos)"
    assert rw("linux -(windows)", "marginalia").query == "linux -windows"


def test_every_rename_has_its_note():
    assert rw("kernel tld:edu", "yandex") .notes == ["tld:edu sent as domain:edu for yandex"]
    assert rw("news domain:by", "marginalia").notes == ["domain:by sent as tld:by for marginalia"]
    assert rw("a|b", "startpage").notes == ["| sent as OR for startpage"]
    assert rw("a OR b", "yandex").notes == ["OR sent as | for yandex"]
    r = rw('intitle:"release notes tokio', "startpage")
    assert r.query == 'intitle:"release notes tokio"' and "closed the quote" in r.notes[0]
    # spacing alone is no change
    assert not rw("( a OR b )", "startpage").changed and not rw("x  y", "startpage").changed


def test_site_values_with_scheme_port_or_slash():
    # site:https://docs.rs/ was a word: sent as typed to baidu, which captchas site:
    r = rw("tokio site:https://docs.rs/", "baidu")
    assert r.query == "tokio" and r.sites == ["docs.rs"]
    assert rw("tokio site:https://docs.rs/", "startpage").query == "tokio site:docs.rs"
    assert rw("tokio site:http://docs.rs/tokio/", "google").query == "tokio site:docs.rs/tokio/"
    # a port in the filter kept no hit: a hit's host has none
    assert rw("x site:example.com:8080", "baidu").sites == ["example.com"]
    assert dorks.filters("x site:HTTPS://Docs.rs/ -site:www.x.com.")["sites"] == ["docs.rs"]


def test_cjk_colons_and_invisible_marks():
    # the full-width colon of chinese input hid the operator
    r = rw("rust site：zhihu.com", "baidu")
    assert r.query == "rust" and r.sites == ["zhihu.com"] and "full-width colon" in r.notes[0]
    assert rw("rust site：zhihu.com", "startpage").query == "rust site:zhihu.com"
    # a direction mark from pasted arabic or hebrew text hid it too
    for q in ("\u200fsite:aljazeera.net أخبار", "أخبار\u200bsite:aljazeera.net", "\ufeffsite:aljazeera.net أخبار"):
        r = rw(q, "baidu")
        assert r.query == "أخبار" and r.sites == ["aljazeera.net"], q
    # persian keeps its zero-width non-joiner inside words
    assert rw("می‌خواهم site:x.ir", "startpage").query == "می‌خواهم site:x.ir"


def test_daum_ignores_minus_site():
    # measured 2026-11-24: half of daum's hits were on the -site: host
    r = rw("제주도 맛집 -site:tistory.com", "daum")
    assert r.query == "제주도 맛집" and r.exclude_sites == ["tistory.com"]
    assert rw("제주도 맛집 -site:tistory.com", "naver").query == "제주도 맛집 -site:tistory.com"
    # a site: inside -( ... ) is one too: it came out as a literal -site:
    r = rw("Waschmaschine -( -intitle:x site:zhihu.com ) changelog", "daum")
    assert "site:" not in r.query
    assert {"-site:", "OR"} <= set(dorks.support("daum")) and "OR" in dorks.support("seznam")


def test_sign_and_allin_edges_read_back_the_same():
    # -(-5) was flattened to --5 and NOT -5 sent as --5: another word
    assert rw("x -(-5)", "startpage").query == "x -(-5)"
    assert rw("x NOT -5", "startpage").query == 'x -"-5"'
    # allintitle: took the words that came to stand behind it for title words
    r = rw("allintitle:a b loc:ch word", "startpage")
    assert r.query == "intitle:a intitle:b word" and "would have been read" in r.notes[-1]
    assert rw("allintitle: tokio changelog after:2025-06-01", "startpage").query == \
        "allintitle:tokio changelog after:2025-06-01"
    # an AND before an OR took the OR with it
    assert rw("rust AND OR go", "baidu").query == "rust | go"


def test_notes_and_depth_are_bounded():
    # 2000 site: operators gave baidu 2001 notes
    r = rw(" ".join(f"site:s{i}.com" for i in range(2000)), "baidu")
    assert len(r.notes) == dorks.MAX_NOTES + 1 and "more notes" in r.notes[-1]
    # 1500 nested brackets hit python's recursion limit
    deep = "(" * 1500 + "a OR b" + ")" * 1500
    for engine in ("naver", "marginalia"):
        r = rw(deep, engine)
        assert "weltsuche bug" not in " ".join(r.notes) and "nested 1500 deep" in r.notes[0]


def test_filters_read_bare_site_alternatives_and_negated_groups():
    assert dorks.filters("x site:a.com OR site:b.com")["sites"] == ["a.com", "b.com"]
    assert dorks.filters("x -(site:a.com OR site:b.com)")["exclude_sites"] == ["a.com", "b.com"]
    assert dorks.filters("x filetype:pdf OR filetype:doc")["filetype"] == ""
    r = rw("x site:a.com OR site:b.com", "baidu")
    assert r.query == "x" and r.sites == ["a.com", "b.com"]


def test_explain_shows_whole_terms_beside_an_or():
    rows = dorks.explain("(a OR b) OR c")
    assert [r[1] for r in rows if r[0] == "OR"] == ["a / b", "(a OR b) / c"]


def test_describe_is_bounded():
    reply = dorks.describe("x" * 5000)
    assert reply.error.startswith("the query is 5000 characters long")
    reply = dorks.describe(" ".join(f"-w{i}" for i in range(300)))
    assert len(reply.operators) == dorks.MAX_EXPLAINED and "300 operators" in reply.notes[0]


def test_presets_leave_no_type_out_and_speak_the_language():
    # types past the sixth were in no directories query
    types = ["pdf", "doc", "docx", "xls", "xlsx", "csv", "ppt", "pptx"]
    queries = dorks.preset("directories", "lm358", types=types)
    assert all(any(re.search(rf"\b{t}\b", q) for q in queries) for t in types)
    assert dorks.preset("forums", "显卡", lang="zh")[-1] == "显卡 论坛"
    assert dorks.preset("forums", "x", lang="ar")[-1] == "x منتدى"
    p = dorks.plan("forums", "site:reddit.com headphones")
    assert any("own operators (site:reddit.com)" in n for n in p.notes)


# -- properties over random queries ----------------------------------------------------------

_FUZZ_WORDS = ["rust", "смартфон", "深度学习", "파이썬", "Waschmaschine", "أخبار", "取扱説明書", "C++", "-5", "+49",
               "2016..2017", "*", "f(x)"]


_FUZZ_OPS = ["site:docs.rs", "site:reddit.com/r/x", "-site:pinterest.com", "filetype:pdf", "ext:pdf", "mime:pdf",
             "filetype:doc", "intitle:changelog", 'intitle:"release notes"', "inurl:forum", "intext:x", "inbody:y",
             "after:2025-06-01", "before:2017-01-01", "date:>20250101", "year>2020", "tld:edu", "domain:by",
             "host:habr.com", "url:habr.com/ru/*", "lang:de", "loc:ch", "cache:docs.rs", "allintitle:a b", "insource:f",
             "-intitle:x", "site:https://docs.rs/", "site：zhihu.com", "-after:2025-01-01", "AROUND(3)", '"a phrase"',
             '-"not this"', "+must", "NOT", "AND"]


def _random_query(rng):
    parts, depth = [], 0
    for _ in range(rng.randint(1, 8)):
        r = rng.random()
        if r < 0.12:
            parts.append(rng.choice(["(", "-("]))
            depth += 1
        elif r < 0.2 and depth:
            parts.append(")")
            depth -= 1
        elif r < 0.32 and parts:
            parts.append(rng.choice(["OR", "|"]))
        elif r < 0.62:
            parts.append(rng.choice(_FUZZ_OPS))
        else:
            parts.append(rng.choice(_FUZZ_WORDS))
    return " ".join(parts + [")"] * depth)


def test_rewrite_properties_over_random_queries():
    """found by fuzzing on 2026-11-24 (336000 rewrites, 0 failures after the
    fixes): a rewrite of the rewrite is the same (search() and files.py may
    both rewrite), a change has a note, and no engine gets what it breaks on."""
    rng = random.Random(20261124)
    for _ in range(400):
        q = _random_query(rng)
        for engine in dorks.WEB_ENGINES:
            r = rw(q, engine)
            assert "weltsuche bug" not in " ".join(r.notes), (engine, q)
            assert rw(r.query, engine).query == r.query, (engine, q, r.query)
            assert not r.changed or r.notes, (engine, q, r.query)
            out = dorks.tokenize(r.query)
            d = dorks.DIALECTS[engine]
            assert d.or_word is not None or not any(t.kind == OR for t in out), (engine, q, r.query)
            assert d.groups or not any(t.kind in (OPEN, CLOSE) for t in out), (engine, q, r.query)
            if engine in ("baidu", "wikipedia"):
                assert not any(t.kind == OP and dorks.OPS.get(t.name, ("",))[0] in dorks.SITELIKE for t in out), \
                    (engine, q, r.query)


# -- assign and dork_search -------------------------------------------------------------

def test_assign_spreads_the_set():
    queries = dorks.preset("files", "lm358")
    plan = dorks.assign(queries, ["startpage", "duckduckgo", "brave", "yahoo"])
    load = {}
    for chosen in plan:
        assert len(chosen) == 1
        load[chosen[0]] = load.get(chosen[0], 0) + 1
    assert max(load.values()) - min(load.values()) <= 1 and len(load) == 4
    assert [len(c) for c in dorks.assign(queries[:2], ["startpage", "yahoo"], per_query=5)] == [2, 2]
    assert dorks.assign(["x"], []) == [[]] and dorks.assign(["x"], "naver", per_query="two") == [["naver"]]
    # among the least asked, the engine whose dialect keeps the query: baidu
    # cannot take site:, naver no OR
    assert dorks.assign(["x site:a.com"], ["baidu", "startpage"]) == [["startpage"]]
    assert dorks.assign(["(a OR b) c"], ["naver", "yandex"]) == [["yandex"]]


class _Breakers:
    def __init__(self, resting=()):
        self.resting = set(resting)

    async def status(self, name):
        return (True, "blocked: a captcha", 1200) if name in self.resting else (False, "", 0)


def _fake_rt(resting=()):
    return SimpleNamespace(config=config(), breakers=_Breakers(resting))


def _fake_search(answers, calls, delay=0.0):
    async def search(rt, query, lang=None, region=None, engines_arg=None, max_results=None, params=None, sites=None,
                     exclude_sites=None, filetype=None, time=None):
        (engine,) = engines_arg
        calls.append((engine, query, time))
        await asyncio.sleep(delay(engine) if callable(delay) else delay)
        if engine == "boom":
            raise RuntimeError("engine module fault")
        urls = answers.get(engine, [])
        return SearchReply(query=query, lang=lang or "en", region="", summary="",
                           results=[Hit(title=query, url=u, engines=[engine]) for u in urls],
                           engines=[EngineStatus(engine=engine, ok=True, count=len(urls))])
    return search


def test_dork_search_runs_the_set_spread_and_filtered(monkeypatch):
    calls = []
    answers = {"startpage": ["https://ti.com/a.pdf", "https://x.org/b.pdf"],
               "baidu": ["https://ti.com/c.pdf", "https://other.cn/d.html"],
               "naver": ["https://ti.com/e.pdf", "https://ti.com/f.html"]}
    monkeypatch.setattr("weltsuche.search.search", _fake_search(answers, calls))
    reply = asyncio.run(dorks.dork_search(_fake_rt(), "docs", "lm358 site:ti.com", lang="en",
                                          engines=["startpage", "baidu", "naver"]))
    assert not reply.error and len(reply.runs) == len(reply.queries) == len(calls)
    by_engine = {}
    for engine, sent, _time in calls:
        by_engine.setdefault(engine, []).append(sent)
    assert max(map(len, by_engine.values())) - min(map(len, by_engine.values())) <= 1
    # baidu got no site:, and only its ti.com hits were kept
    assert all("site:" not in s for s in by_engine["baidu"])
    assert "https://other.cn/d.html" not in {h.url for h in reply.results}
    assert any("dropped by the filters" in r.note for r in reply.runs if r.engine == "baidu")
    # a run whose rewrite filters on the file type kept only such files
    for run in reply.runs:
        if dorks.rewrite(run.query, run.engine).filetype:
            assert run.count == sum(1 for u in answers[run.engine] if u.endswith(".pdf")), run


def test_dork_search_leaves_out_what_cannot_take_dorks(monkeypatch):
    calls = []
    monkeypatch.setattr("weltsuche.search.search", _fake_search({}, calls))
    reply = asyncio.run(dorks.dork_search(_fake_rt(resting={"brave"}), "reviews", "fairphone 5", lang="en"))
    used = {e for e, _q, _t in calls}
    assert used and "wikipedia" not in used and "brave" not in used
    assert any("wikipedia left out" in n for n in reply.notes) and any("brave left out" in n for n in reply.notes)
    reply = asyncio.run(dorks.dork_search(_fake_rt(), "files", "x", engines=["github", "naver"]))
    assert any("github left out" in n for n in reply.notes) and {r.engine for r in reply.runs} == {"naver"}
    reply = asyncio.run(dorks.dork_search(_fake_rt(), "files", "x", engines=["github"]))
    assert reply.error.startswith("no web engine")
    assert asyncio.run(dorks.dork_search(_fake_rt(), "files", "wifi_passwords")).error   # the guard holds here too


def test_dork_search_answers_within_its_deadline(monkeypatch):
    calls = []
    monkeypatch.setattr("weltsuche.search.search",
                        _fake_search({"yahoo": ["https://a.org/x.pdf"]}, calls,
                                     delay=lambda e: 30.0 if e == "startpage" else 0.0))
    monkeypatch.setattr(dorks, "MIN_DEADLINE_S", 0.5)
    t0 = time.monotonic()
    reply = asyncio.run(dorks.dork_search(_fake_rt(), "files", "x", engines=["startpage", "yahoo", "boom"],
                                          deadline_s=1.5))
    took = time.monotonic() - t0
    assert took < 8, took
    slow = [r for r in reply.runs if r.engine == "startpage"]
    assert slow and all("no answer within" in r.note for r in slow)
    assert any("did not answer within" in n for n in reply.notes)
    assert [h.url for h in reply.results] == ["https://a.org/x.pdf"]
    # boom is no web engine: left out with its reason, never asked
    assert any("boom left out" in n for n in reply.notes)


def test_dork_search_never_raises(monkeypatch):
    async def broken(*args, **kwargs):
        raise RuntimeError("search.py fault")
    monkeypatch.setattr("weltsuche.search.search", broken)
    reply = asyncio.run(dorks.dork_search(_fake_rt(), "files", "x", engines=["naver"]))
    assert not reply.error and all("weltsuche bug" in r.note for r in reply.runs)
    reply = asyncio.run(dorks.dork_search(SimpleNamespace(), "files", "x"))      # no config at all
    assert reply.error.startswith("internal error")
    # an after: becomes the freshness filter of the engine that needs it.
    # the date is three days before the run, so it reads as time=week on any day
    calls = []
    monkeypatch.setattr("weltsuche.search.search", _fake_search({}, calls))
    after = (date.today() - timedelta(days=3)).isoformat()
    asyncio.run(dorks.dork_search(_fake_rt(), "news", f"election after:{after}", engines=["duckduckgo"]))
    assert calls and all(t == "week" for _e, _q, t in calls if "after:" not in _q)


def test_duckduckgo_keeps_its_brackets_until_remeasured():
    # 2026-10-30 a bracketed group next to -site: emptied ddg's page; the
    # recheck of 2026-11-24 drew its anomaly page, so the dialect is unchanged
    q = "asyncio taskgroup (site:docs.python.org OR site:stackoverflow.com) -site:reddit.com"
    assert tr(q, "duckduckgo")[0] == q


def test_dork_search_filters_hits_by_search_s_rule(monkeypatch):
    urls = ["https://arxiv.org/pdf/2310.06825", "https://example.com/a.html"]

    async def search(rt, query, lang=None, region=None, engines_arg=None, **kw):
        return SearchReply(query=query, lang="en", region="", summary="",
                           results=[Hit(title="t", url=u, engines=["bing"]) for u in urls],
                           engines=[EngineStatus(engine="bing", ok=True, count=len(urls))])

    monkeypatch.setattr("weltsuche.search.search", search)
    rt = _fake_rt()
    # naver takes no filetype:, so its hits are filtered by the type
    reply = asyncio.run(dorks.dork_search(rt, "papers", "mistral 7b", engines=["naver"], limit=1))
    assert not reply.error and dorks.rewrite(reply.runs[0].query, "naver").filetype == "pdf"
    assert [h.url for h in reply.results] == ["https://arxiv.org/pdf/2310.06825"]


def test_one_paper_under_two_doi_links_counts_as_one_hit(monkeypatch):
    # counted by address, the doi.org and dx.doi.org links of one doi said
    # "2 distinct hits, the best 1 returned" of a set that found one paper
    answers = {"startpage": ["https://doi.org/10.1038/sdata.2016.35"],
               "yahoo": ["https://dx.doi.org/10.1038/sdata.2016.35"]}
    monkeypatch.setattr("weltsuche.search.search", _fake_search(answers, []))
    reply = asyncio.run(dorks.dork_search(_fake_rt(), "files", "mimic-iii critical care database",
                                          engines=["startpage", "yahoo"], max_results=1))
    assert len(reply.results) == 1 and sorted(reply.results[0].engines) == ["startpage", "yahoo"]
    assert not any("distinct hits" in n for n in reply.notes), reply.notes


def test_a_set_reads_an_engines_breaker_for_its_region(monkeypatch):
    # amazon rests per store (amazon:amazon.de); read as one amazon breaker,
    # which no rest opens, a walled amazon.de was planned as up and a rest of
    # it could not tell amazon.com apart (2026-11-28)
    monkeypatch.setitem(dorks.DIALECTS, "amazon", dorks.DIALECTS["bing"])
    calls = []
    monkeypatch.setattr("weltsuche.search.search", _fake_search({}, calls))
    rt = _fake_rt(resting={"amazon:amazon.de"})
    reply = asyncio.run(dorks.dork_search(rt, "files", "thinkpad t14", lang="de", engines=["amazon", "bing"]))
    assert any(n.startswith("amazon left out of the set: resting") for n in reply.notes)
    assert {e for e, _q, _t in calls} == {"bing"}
    calls.clear()
    reply = asyncio.run(dorks.dork_search(rt, "files", "thinkpad t14", lang="en", region="us", engines=["amazon", "bing"]))
    assert not any("amazon left out" in n for n in reply.notes) and "amazon" in {e for e, _q, _t in calls}
