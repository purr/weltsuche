"""offline tests of the engine fixes ported from the 2026-10-31 copy: url
decoding, empty pages, date filters, ranking, safe search and refusals.
no network: http is a stand-in, pages are synthetic or saved ones."""

import asyncio
from datetime import date, datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from curl_cffi.requests.exceptions import DNSError

from weltsuche import net
from weltsuche.engines import (arxiv, baidu, bing, brave, common, crossref, duckduckgo, ebay, google, grepapp,
                               kleinanzeigen, naver, naver_blog, npm, openalex, startpage, wikipedia, yahoo,
                               yandex)
from weltsuche.engines.common import ParseError, QueryError

FIXTURES = Path(__file__).parent / "fixtures" / "engines"


def _capture(name):
    path = FIXTURES / name
    if not path.exists():
        pytest.skip(f"no capture {name} in tests/fixtures/engines (gitignored; real result pages)")
    return path.read_text(encoding="utf-8")


def run(coro):
    return asyncio.run(coro)


def resp(status=200, text="", url="https://e.org/", headers=None):
    h = {k.lower(): v for k, v in (headers or {}).items()}
    return SimpleNamespace(status_code=status, text=text, url=url, headers=SimpleNamespace(get=lambda k, d=None: h.get(k.lower(), d)))


class Http:
    """records each request and answers with `answer` (a resp, or a callable
    of the url)."""

    def __init__(self, answer):
        self.answer, self.sent = answer, []

    async def request(self, name, method, url, **kw):
        self.sent.append((url, kw))
        return self.answer(url) if callable(self.answer) else self.answer

    async def get(self, name, url, **kw):
        return await self.request(name, "GET", url, **kw)

    async def has_cookie(self, name, cookie):
        return True


# -- duckduckgo --------------------------------------------------------------------

def test_ddg_unwrap_decodes_once():
    assert duckduckgo.unwrap("//duckduckgo.com/l/?uddg=https%3A%2F%2Fe.org%2Fa%250Ab") == "https://e.org/a%0Ab"
    assert duckduckgo.unwrap("//duckduckgo.com/l/?uddg=https%3A%2F%2Fe.org%2FC%252B%252B") == "https://e.org/C%2B%2B"


_DDG_END = '<div class="result--no-result"><span class="no-results">No results.</span></div>'


def _ddg_page(body):
    pad = 9400 - len(body) - len("<html><body></body></html>")
    return f"<html><body><!--{'x' * (pad - 7)}-->{body}</body></html>"


def test_ddg_empty_page_is_no_results_and_a_page_without_the_block_is_drift():
    page = _ddg_page(_DDG_END)
    assert len(page) == 9400 and duckduckgo.parse(page) == []
    with pytest.raises(ParseError):
        duckduckgo.parse(_ddg_page("<p>something else</p>"))
    hit = ('<div class="result"><a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fe.org%2F">E</a>'
           '<a class="result__snippet">snip</a></div>')
    assert duckduckgo.parse(_ddg_page(hit + _DDG_END)) == [{"title": "E", "url": "https://e.org/", "snippet": "snip"}]


# -- common ------------------------------------------------------------------------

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


# -- npm ---------------------------------------------------------------------------

def _pkg(name, score, weekly, released):
    return {"searchScore": score, "downloads": {"weekly": weekly}, "package": {"name": name, "date": released}}


def test_npm_ranks_by_use_and_age_not_text_alone():
    now = datetime(2026, 11, 24, tzinfo=timezone.utc)
    old = _pkg("socks5-http-client", 100.0, 2_000, "2018-03-01T00:00:00.000Z")
    axios = _pkg("axios", 100.0, 146_000_000, "2026-09-01T00:00:00.000Z")
    assert [f["package"]["name"] for f in npm.rank([old, axios], now)] == ["axios", "socks5-http-client"]
    with pytest.raises(ParseError, match="searchScore"):
        npm.rank([{"package": {"name": "x"}}], now)
    with pytest.raises(ParseError, match="iso 8601"):
        npm.rank([_pkg("x", 1.0, 5, "last tuesday")], now)


def test_npm_cuts_a_long_query_to_whole_words_within_64_chars():
    long = "python package tor executable included pip install no separate download"
    assert npm.fitted(long) == "python package tor executable included pip install no separate"
    assert npm.fitted("http client") == "http client"
    assert npm.fitted("x" * 70) == "x" * 64


def test_npm_reads_a_date_without_offset_as_utc():
    now = datetime(2026, 11, 24, tzinfo=timezone.utc)
    stale = _pkg("stale", 100.0, 1_000, "2016-01-01")
    fresh = _pkg("fresh", 95.0, 1_000, "2026-11-01T00:00:00")
    assert [f["package"]["name"] for f in npm.rank([stale, fresh], now)] == ["fresh", "stale"]


# -- arxiv -------------------------------------------------------------------------

def test_arxiv_query_drops_stop_words_and_adds_dates():
    today = date(2026, 11, 24)
    assert arxiv.search_query("attention is all you need", None, today) == "all:attention AND all:need"
    assert arxiv.search_query("is the", None, today) == "all:is AND all:the"
    assert arxiv.search_query("ti:foo AND au:bar", None, today) == "ti:foo AND au:bar"
    assert arxiv.search_query("a OR b", "week", today) == "(a OR b) AND submittedDate:[202611170000 TO 202611242359]"


# -- crossref, openalex, grep.app ---------------------------------------------------

def test_crossref_skips_components_and_strips_title_markup(monkeypatch):
    async def api_json(http, name, url, query, **kw):
        assert kw["params"]["filter"].startswith("from-pub-date:")
        return {"message": {"items": [
            {"type": "component", "DOI": "10.7717/peerj.1/table-1", "title": ["Table 1"]},
            {"type": "journal-article", "DOI": "10.1/x", "title": ["The <i>E. coli</i> genome"],
             "author": [{"name": "CRISPR Consortium"}], "issued": {"date-parts": [[2024, 3, 5]]},
             "is-referenced-by-count": 12}]}}

    monkeypatch.setattr(crossref, "api_json", api_json)
    (hit,) = run(crossref.search(None, "crispr off-target", "en", None, 5, {"time": "year"}))
    assert hit["title"] == "The E. coli genome" and hit["url"] == "https://doi.org/10.1/x"
    assert hit["snippet"] == "2024-03-05 · CRISPR Consortium · journal-article · 12 citations"


def test_openalex_names_a_spent_budget():
    http = Http(resp(429, "{}", "https://api.openalex.org/works",
                     {"x-ratelimit-remaining": "3", "x-ratelimit-reset": "3600"}))
    with pytest.raises(net.RateLimited, match="keyless daily budget") as e:
        run(openalex.search(http, "crispr", "en", None, 5))
    assert e.value.retry_after == 3600


def test_openalex_links_the_doi_and_names_the_free_copy():
    hit = openalex.to_hit({"doi": "https://doi.org/10.1/x", "display_name": "A <i>B</i>",
                           "open_access": {"oa_url": "https://arxiv.org/pdf/1"}})
    assert hit["url"] == "https://doi.org/10.1/x" and hit["title"] == "A B"
    assert hit["snippet"] == "0 citations · open access: https://arxiv.org/pdf/1"


def test_grepapp_escapes_the_path(monkeypatch):
    async def api_json(http, name, url, query, **kw):
        return {"hits": {"hits": [{"repo": "o/r", "branch": "main", "path": "src/C#/Foo.cs", "content": {}}]}}

    monkeypatch.setattr(grepapp, "api_json", api_json)
    (hit,) = run(grepapp.search(None, "Foo", "en", None, 5))
    assert hit["url"] == "https://github.com/o/r/blob/main/src/C%23/Foo.cs"
    assert grepapp.site("us") == "https://github.com/"


# -- ebay, kleinanzeigen ------------------------------------------------------------

def test_ebay_null_search_box_is_no_results():
    page = '<html><body><div class="srp-save-null-search">Aucun objet</div>' + "<p>x</p>" * 5000 + "</body></html>"
    assert ebay.parse(page) == []


def test_kleinanzeigen_strips_a_script_inside_an_svg():
    ad = ('<article data-adid="1" data-href="/s-anzeige/x/1"><svg><script>evil()</script></svg>'
          '<h2>ThinkPad T14</h2><p>350 €</p><p>10115 Berlin</p><img src="a.png"></article>')
    assert kleinanzeigen.parse(f"<html><body>{ad}</body></html>") == [
        {"title": "ThinkPad T14", "url": "https://www.kleinanzeigen.de/s-anzeige/x/1", "snippet": "350 € · 10115 Berlin"}]


# -- yahoo -------------------------------------------------------------------------

def test_yahoo_refusals():
    with pytest.raises(net.RateLimited, match="yahoo's limit on one address") as e:
        run(yahoo.search(Http(resp(999, "", "https://search.yahoo.com/search", {"retry-after": "120"})),
                         "x", "en", "us", 5))
    assert e.value.retry_after == 120
    consent = resp(200, "<html>consent</html>", "https://guce.yahoo.com/consent?brandType=nonEu")
    with pytest.raises(net.Blocked, match="cookie-consent"):
        run(yahoo.search(Http(consent), "x", "en", "de", 5))
    with pytest.raises(ParseError, match="RU="):
        yahoo.unwrap("https://rd.search.yahoo.com/_ylt=x")


def test_yahoo_list_without_pager_is_no_results():
    empty = '<html><body><ol class="searchCenterMiddle"><li>an answer box</li></ol>' + "x" * 60000 + "</body></html>"
    assert yahoo.parse(empty) == []
    with pytest.raises(ParseError):
        yahoo.parse(empty.replace("</ol>", '</ol><div class="compPagination">2</div>'))


def test_yahoo_safe_search_only_when_asked():
    http = Http(resp(200, "<html></html>", "https://search.yahoo.com/search"))
    run(yahoo.search(http, "x", "en", "us", 5, {"safe": "off"}))
    run(yahoo.search(http, "x", "en", "us", 5))
    assert http.sent[0][1]["params"]["vm"] == "p" and "vm" not in http.sent[1][1]["params"]


# -- naver -------------------------------------------------------------------------

def test_naver_reads_the_integrated_page():
    hits = naver.parse(_capture("naver-web.html"))
    assert len(hits) == 19
    assert hits[0] == {"title": "모나리자 - 나무위키", "url": "https://namu.wiki/w/%EB%AA%A8%EB%82%98%EB%A6%AC%EC%9E%90",
                       "snippet": hits[0]["snippet"]}
    assert hits[0]["snippet"].startswith("레오나르도 다빈치의 대표작 중 하나로")
    for h in hits:
        assert "네이버 메이트" not in h["title"] and "›" not in h["title"]
        assert not h["title"][:4].isdigit()  # a date such as "2023.12.05." is no title


def test_naver_blog_reads_the_blog_tab():
    hits = naver_blog.parse(_capture("naver-blog.html"))
    assert len(hits) == 30 and all(h["url"].startswith("https://blog.naver.com/") for h in hits)
    assert hits[0]["title"] == "모나리자 화가 이름, 다빈치? 나라와 소개까지 정리"


def test_naver_skips_boxes_outside_the_result_lists_and_styled_meta_lines():
    page = ('<div data-meta-ssuid="influencer"><a data-heatmap-target=".link" href="https://m.naver.com/">'
            '네이버 메이트 바로가기</a></div>'
            '<div data-meta-ssuid="web"><a data-heatmap-target=".link" href="https://e.org/">'
            '<span class="sds-comps-text-type-body3">2023.12.05.</span></a>'
            '<a data-heatmap-target=".link" href="https://e.org/"><span class="sds-comps-text-type-headline1">Title</span></a>'
            '<a data-heatmap-target=".link" href="https://e.org/"><span>the snippet</span></a></div>')
    assert naver.parse(page) == [{"title": "Title", "url": "https://e.org/", "snippet": "the snippet"}]


def test_naver_period_and_dialects():
    assert naver.period({"time": "week"}) == {"nso": "p:1w"} and naver.period(None) == {}
    assert naver_blog.PARAMS == {"time": ("day", "week", "month", "year")}


# -- brave and google: the visible-text check of a hitless page -------------------------

_NESTED = "<template><template><p>no results found</p></template></template><noscript><noscript>x</noscript></noscript>"


def test_brave_hitless_page_reads_only_visible_text():
    hit = ('<div class="snippet" data-type="web"><a href="https://e.org/"><div class="title">E</div></a>'
           '<div class="generic-snippet"><div class="content">c</div></div></div>')
    assert brave.parse(f"<html><body>{_NESTED}{hit}</body></html>") == [{"title": "E", "url": "https://e.org/", "snippet": "c"}]
    with pytest.raises(ParseError):
        brave.parse(f"<html><body>{_NESTED}{'<p>y</p>' * 5000}</body></html>")
    assert brave.parse(f"<html><body>{_NESTED}<p>No results found</p></body></html>") == []


def test_google_hitless_page_reads_only_visible_text():
    with pytest.raises(ParseError):
        google.parse("<html><body><noscript><p>did not match any documents</p><noscript>x</noscript></noscript>"
                     f"{'<p>y</p>' * 5000}</body></html>")
    assert google.parse(f"<html><body>{_NESTED}<p>Your search did not match any documents.</p></body></html>") == []


def test_brave_safe_search_cookie():
    http = Http(resp(200, "<html><body><p>No results found</p></body></html>", brave.URL))
    run(brave.search(http, "x", "en", "us", 5, {"safe": "off"}))
    run(brave.search(http, "x", "en", "us", 5))
    assert [kw["cookies"]["safesearch"] for _, kw in http.sent] == ["off", "moderate"]


# -- date filters ------------------------------------------------------------------

def test_baidu_time_range(monkeypatch):
    monkeypatch.setattr(baidu.time, "time", lambda: 1_790_000_000.5)
    http = Http(resp(200, "<html>很抱歉，没有找到</html>", baidu.URL))
    run(baidu.search(http, "蒙娜丽莎", "zh", "cn", 5, {"time": "day"}))
    assert http.sent[0][1]["params"]["gpc"] == "stf=1789913600,1790000000|stftype=1"
    assert "gpc=stf%3D1789913600%2C1790000000%7Cstftype%3D1" in baidu.browser_url("x", "zh", "cn", {"time": "day"})


def test_yandex_date_operator(monkeypatch):
    monkeypatch.setattr(yandex, "since_date", lambda value: date(2026, 11, 17))
    assert yandex.dated("mona lisa", {"time": "week"}) == "mona lisa date:>20261116"
    assert yandex.dated("mona lisa", None) == "mona lisa"


def test_bing_and_startpage_safe_values_without_a_level_send_nothing():
    assert "adlt=off" in bing.browser_url("x", "en", "us", {"safe": "off"})
    assert "adlt" not in bing.browser_url("x", "en", "us")
    assert common.safe_value(yandex.SAFE, {"safe": "strict"}) == "2"
    assert common.safe_value(yandex.SAFE, {"safe": "nonsense"}) is None


def test_the_default_level_moderate_sends_what_was_sent_before():
    moderate = {"safe": "moderate"}
    for mod in (bing, yahoo, startpage):
        assert mod.browser_url("x", "en", "us", moderate) == mod.browser_url("x", "en", "us")
    assert common.safe_value(yandex.SAFE, moderate) is None
    http = Http(resp(200, "<html></html>", "https://search.yahoo.com/search"))
    run(yahoo.search(http, "x", "en", "us", 5, moderate))
    assert http.sent[0][1]["params"] == {"p": "x", "ei": "UTF-8", "nojs": "1"}


# -- wikipedia ---------------------------------------------------------------------

def test_wikipedia_blames_the_edition_only_while_wikipedia_resolves(monkeypatch):
    class Down:
        async def get(self, *a, **kw):
            raise DNSError("could not resolve host")

    async def resolves(host):
        return True

    async def unresolved(host):
        return False

    monkeypatch.setattr(wikipedia, "_resolves", resolves)
    with pytest.raises(QueryError, match="there is no fil.wikipedia.org"):
        run(wikipedia.search(Down(), "x", "fil", None, 5))
    monkeypatch.setattr(wikipedia, "_resolves", unresolved)
    with pytest.raises(DNSError):
        run(wikipedia.search(Down(), "x", "en", None, 5))
