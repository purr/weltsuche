"""google's engine offline (engines/google.py): its search element's answers,
trimmed from captures of 2026-11-30, and the loader token it needs.
run: uv run --frozen pytest -q tests/test_engines_google.py"""

import datetime
import json
from urllib.parse import urlsplit

import pytest

from tests.helpers import config, resp, run
from weltsuche import engines, net, settings
from weltsuche.engines import google
from weltsuche.engines.common import ParseError

LOADER = ('(function(opts_){window.__gcse={};})({"cx":"partner-pub-8993703457585266:4862972284",'
          '"cse_token":"AB1-RNtoken1","cselibVersion":"0a1b2c","exp":["cc","apo"],"language":"en"});')


def element(body):
    return "/*O_o*/\n_(" + json.dumps(body) + ");"


TOKIO = element({
    "cursor": {"currentPageIndex": 0, "estimatedResultCount": "4070"},
    "context": {"title": "Blackle 2013", "total_results": "4070"},
    "results": [
        {"titleNoFormatting": "Tokio - An asynchronous Rust runtime", "title": "<b>Tokio</b> - An asynchronous Rust runtime",
         "unescapedUrl": "https://tokio.rs/", "url": "https://tokio.rs/",
         "clicktrackUrl": "https://www.google.com/url?client=internal-element-cse&q=https://tokio.rs/&sa=U",
         "contentNoFormatting": "Tokio is a runtime for writing reliable asynchronous applications with Rust."},
        {"titleNoFormatting": "a result without its address"},
        {"titleNoFormatting": "tokio - crates.io: Rust Package Registry", "unescapedUrl": "https://crates.io/crates/tokio",
         "contentNoFormatting": "3 Jun 2025 ... An event-driven, non-blocking I/O platform."},
    ]})
EMPTY = element({"cursor": {"currentPageIndex": 0, "searchResultTime": "0.40"},
                 "context": {"title": "Blackle 2013", "total_results": "0"},
                 "findMoreOnGoogle": {"url": "https://www.google.com/search?client=ms-google-coop&q=zzqx"}})


class Http:
    """answers the loader with LOADER and each search with the next of `answers`."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.sent = []

    async def request(self, name, method, url, **kw):
        assert name == "google" and method == "GET"
        self.sent.append((url, kw))
        if url == google.LOADER:
            return resp(200, LOADER, url)
        return resp(200, self.answers.pop(0), url)

    def searches(self):
        return [kw for url, kw in self.sent if url == google.URL]

    def loads(self):
        return sum(url == google.LOADER for url, _ in self.sent)


@pytest.fixture(autouse=True)
def no_token():
    google._token.clear()
    yield
    google._token.clear()


def test_hits_carry_the_plain_target_and_text():
    hits = run(google.search(Http(TOKIO), "tokio async runtime", "en", "us", 10))
    assert hits == [
        {"title": "Tokio - An asynchronous Rust runtime", "url": "https://tokio.rs/",
         "snippet": "Tokio is a runtime for writing reliable asynchronous applications with Rust."},
        {"title": "tokio - crates.io: Rust Package Registry", "url": "https://crates.io/crates/tokio",
         "snippet": "3 Jun 2025 ... An event-driven, non-blocking I/O platform."}]


def test_the_search_sends_the_loaders_token_language_region_and_date_range(monkeypatch):
    class Day(datetime.date):
        @classmethod
        def today(cls):
            return cls(2026, 11, 30)

    monkeypatch.setattr(google.datetime, "date", Day)
    http = Http(TOKIO)
    run(google.search(http, "tokio site:docs.rs", "de", "de", 5, {"time": "week"}))
    (kw,) = http.searches()
    q = kw["params"]
    assert (q["q"], q["cx"], q["cse_tok"], q["cselibv"], q["exp"]) == (
        "tokio site:docs.rs", "partner-pub-8993703457585266:4862972284", "AB1-RNtoken1", "0a1b2c", "cc,apo")
    assert (q["hl"], q["gl"], q["num"], q["sort"]) == ("de", "de", "10", "date:r:20261123:20261130")
    assert kw["referer"] == "https://cse.google.com/" and "safe" not in q
    # SAFE_SEARCH in the element's words
    http = Http(TOKIO)
    run(google.search(http, "x", "en", "", 5, {"safe": "strict"}))
    assert http.searches()[0]["params"]["safe"] == "high"


def test_num_stays_within_the_elements_page():
    http = Http(TOKIO, TOKIO)
    run(google.search(http, "x", "en", "", 50))
    run(google.search(http, "x", "en", "", 3))
    assert [kw["params"]["num"] for kw in http.searches()] == ["20", "10"]
    assert "gl" not in http.searches()[0]["params"] and "sort" not in http.searches()[0]["params"]


def test_the_token_is_kept_between_searches_and_fetched_again_after_an_error_answer():
    http = Http(TOKIO, element({"error": {"code": 400, "message": "Invalid token"}}), TOKIO)
    run(google.search(http, "a", "en", "", 10))
    with pytest.raises(ParseError, match="Invalid token"):
        run(google.search(http, "b", "en", "", 10))
    assert http.loads() == 1
    run(google.search(http, "c", "en", "", 10))
    assert http.loads() == 2


def test_an_empty_search_is_no_hits_not_drift():
    assert run(google.search(Http(EMPTY), "asdkjhqwkejhqwkjehqwkjeh zzqx", "en", "", 10)) == []


def test_429_in_the_answer_is_a_rate_limit():
    http = Http(element({"error": {"code": 429, "message": "Too many requests"}}))
    with pytest.raises(net.RateLimited, match="Too many requests"):
        run(google.search(http, "x", "en", "", 10))
    assert google._token  # a rate limit says nothing about the token


@pytest.mark.parametrize("answer", ["<html>not json</html>", element({"kind": "something else"}), element([1, 2])])
def test_an_answer_of_another_shape_is_drift(answer):
    with pytest.raises(ParseError):
        run(google.search(Http(answer), "x", "en", "", 10))


def test_a_loader_without_a_token_is_drift():
    class NoToken(Http):
        async def request(self, name, method, url, **kw):
            return resp(200, '({"cx":"x"});', url)

    with pytest.raises(ParseError, match="no cse_token"):
        run(google.search(NoToken(), "x", "en", "", 10))


def test_google_is_a_default_web_engine():
    example = settings._keys(settings.EXAMPLE)
    assert example["ENGINES_BY_LANG"]["*"][0] == "google"
    assert all("google" in members for members in example["ENGINE_SETS"]["deep"].values())
    assert example["FILES_ENGINE_BUDGET"]["google"] == 2
    assert "google" not in engines.left_out(config())


def test_the_query_goes_to_the_element_and_nowhere_else():
    http = Http(TOKIO)
    run(google.search(http, "x", "en", "", 10))
    assert [urlsplit(url).netloc for url, _ in http.sent] == ["www.google.com", "cse.google.com"]
    assert http.sent[0][1]["params"] == {"cx": google.CX}


def _page(start, count):
    return element({"cursor": {"currentPageIndex": start // 20}, "results": [
        {"titleNoFormatting": f"hit {k}", "unescapedUrl": f"https://e.org/{k}", "contentNoFormatting": "x"}
        for k in range(start, start + count)]})


def test_a_deep_pool_pages_on_with_start_and_stops_at_a_short_page_or_the_cap():
    # 100 asked: five pages of 20, start=0 to 80
    http = Http(*(_page(s, 20) for s in range(0, 120, 20)))
    hits = run(google.search(http, "x", "en", "", 100))
    assert [h["url"] for h in hits] == [f"https://e.org/{k}" for k in range(100)]
    assert [(kw["params"].get("start"), kw["params"]["num"]) for kw in http.searches()] == [
        (None, "20"), ("20", "20"), ("40", "20"), ("60", "20"), ("80", "20")]
    # a short page is the last: google had no more
    http = Http(_page(0, 20), _page(20, 7), _page(27, 20))
    assert len(run(google.search(http, "x", "en", "", 100))) == 27 and len(http.searches()) == 2
    # past PAGES_MAX_RESULTS nothing more is asked
    http = Http(*(_page(s, 20) for s in range(0, 200, 20)))
    assert len(run(google.search(http, "x", "en", "", 150))) == 100 and len(http.searches()) == 5


def test_a_deep_pool_stops_paging_when_the_runs_time_is_up():
    http = Http(*(_page(s, 20) for s in range(0, 100, 20)))
    hits = run(google.search(http, "x", "en", "", 100, end=0.0))
    # the first page always; no next one past the run's end
    assert len(hits) == 20 and len(http.searches()) == 1
    assert hits.note == "google: 20 results, the next page was not asked: the search's time was up"
