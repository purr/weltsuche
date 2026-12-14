"""offline tests of searxng.py: the instance list, results pages and
resting instances.
run: uv run --frozen pytest -q tests/test_searxng.py"""

import asyncio
import time
from types import SimpleNamespace

import pytest

from tests.helpers import MemCache, PageResp, QuietBreakers, config
from weltsuche import searxng
from weltsuche.engines.common import ParseError

# -- searxng -----------------------------------------------------------------------------

_LIST = {"instances": {
    "https://slow.example/": {"network_type": "normal", "http": {"status_code": 200}, "uptime": {"uptimeMonth": 99.0},
                              "timing": {"search": {"success_percentage": 0.0}, "initial": {"all": {"value": 2.0}}}},
    "https://a.example/": {"network_type": "normal", "http": {"status_code": 200}, "uptime": {"uptimeMonth": 99.0},
                           "timing": {"search": {"success_percentage": 0.0}, "initial": {"all": {"value": 0.3}}}},
    "https://b.example/": {"network_type": "normal", "http": {"status_code": 200}, "uptime": {"uptimeMonth": 90.0},
                           "timing": {"search": {"success_percentage": 20.0}, "initial": {"all": {"value": 1.0}}}},
    "http://x.onion/": {"network_type": "tor", "http": {"status_code": 200}},
    "https://down.example/": {"network_type": "normal", "http": {"status_code": 502}},
    "https://broken.example/": {"network_type": "normal", "http": {"status_code": 200}, "error": "No result"},
}}


_RESULTS = """<html><body><form><input type="hidden" name="format" value="json"></form>
<div id="urls" role="main">
<article class="result result-default"><a href="https://docs.rs/tokio" class="url_header">docs.rs</a>
<h3><a href="https://docs.rs/tokio"><span class="highlight">tokio</span> runtime docs</a></h3>
<p class="content"> The <span class="highlight">tokio</span> runtime, async I/O </p></article>
<article class="result"><h3><a href="https://tokio.rs/">Tokio - An asynchronous Rust runtime</a></h3></article>
</div></body></html>"""


def test_instances_rank_by_test_searches_uptime_and_speed():
    assert searxng.ranked(_LIST) == ["https://b.example", "https://a.example", "https://slow.example"]
    assert searxng.ranked({"instances": []}) == [] and searxng.ranked(None) == []


def test_a_results_page_parses_and_says_it_offers_json():
    hits, offers = searxng.parse_html(_RESULTS)
    assert hits == [{"title": "tokio runtime docs", "url": "https://docs.rs/tokio",
                     "snippet": "The tokio runtime, async I/O"},
                    {"title": "Tokio - An asynchronous Rust runtime", "url": "https://tokio.rs/", "snippet": ""}]
    assert offers is True
    with pytest.raises(ParseError):
        searxng.parse_html("<html><body>Too Many Requests</body></html>")


class SearxHttp:
    """answers each (url, format) asked with `answers`' response, after `delay` seconds."""

    def __init__(self, answers, delay=0.0):
        self.answers, self.delay, self.sent = answers, delay, []

    async def request(self, name, method, url, **kw):
        self.sent.append((url, (kw.get("params") or {}).get("format")))
        await asyncio.sleep(self.delay)
        return self.answers[(url, (kw.get("params") or {}).get("format"))]


def _searx_rt(answers, held=None, delay=0.0):
    cache = MemCache({searxng.LIST_KEY: _LIST, **(held or {})})
    return SimpleNamespace(config=config(), http=SearxHttp(answers, delay), breakers=QuietBreakers(), cache=cache)


def test_a_rate_limited_instance_rests_and_the_next_one_answers():
    rt = _searx_rt({("https://b.example/search", None): PageResp(429, "Too Many Requests"),
                    ("https://a.example/search", None): PageResp(200, _RESULTS, "https://a.example/search")})
    found, statuses, notes = asyncio.run(searxng.search(rt, "tokio runtime", "en", "us", 5, None, 30))
    assert [(label, [h.url for h in hits]) for label, hits in found] == [
        ("searxng:a.example", ["https://docs.rs/tokio", "https://tokio.rs/"])]
    assert rt.breakers.opened == [("frontend:b.example", 1800, "busy: http 429: its limiter asks for a pause")]
    assert [(s.engine, s.ok, s.count) for s in statuses] == [("searxng:b.example", False, 0), ("searxng:a.example", True, 2)]
    assert rt.cache.data["searxng|json|a.example"] is True and notes == []


def _page(*rows):
    arts = "".join(f'<article class="result"><h3><a href="{u}">{t}</a></h3><p class="content">{s}</p></article>'
                   for t, u, s in rows)
    return f'<html><body><div id="urls">{arts}</div></body></html>'


def test_an_instance_that_searched_one_word_of_a_long_query_is_a_decoy():
    query = "Bosch dishwasher drain pump error first check filter hose kink repair guide"
    # the first word alone, and one generic word on one page: two words, which looks_relevant takes
    first_word = _page(("Bosch Home Appliances", "https://www.bosch-home.example/", "Bosch appliances for your home"),
                       ("Robert Bosch", "https://bosch.example/history", "Bosch, the first of its kind since 1886"))
    on_topic = _page(("Bosch dishwasher error: drain pump and filter check", "https://fix.example/bosch-drain",
                      "a kinked drain hose or a clogged filter stops the pump"))
    rt = _searx_rt({("https://b.example/search", None): PageResp(200, first_word, "https://b.example/search"),
                    ("https://a.example/search", None): PageResp(200, on_topic, "https://a.example/search")})
    found, statuses, _ = asyncio.run(searxng.search(rt, query, "en", "us", 5, None, 30))
    assert [(label, [h.url for h in hits]) for label, hits in found] == [("searxng:a.example", ["https://fix.example/bosch-drain"])]
    assert [(s.engine, s.ok) for s in statuses] == [("searxng:b.example", False), ("searxng:a.example", True)]
    assert statuses[0].note == "refused: its best result names 2 of the query's 12 terms; it does not rest for it"
    # one weak answer rests nothing: the instance may answer the next query well
    assert rt.breakers.opened == []
    # a short query keeps looks_relevant's bar: one page naming two of its three words answers
    rt = _searx_rt({("https://b.example/search", None): PageResp(200, first_word, "https://b.example/search")})
    found, _, _ = asyncio.run(searxng.search(rt, "Bosch first model", "en", "us", 5, None, 30))
    assert found and found[0][0] == "searxng:b.example"


def _answer_of(page, query):
    rt = _searx_rt({("https://b.example/search", None): PageResp(200, page, "https://b.example/search")})
    found, statuses, _ = asyncio.run(searxng.search(rt, query, "en", "us", 5, None, 30))
    return [h.url for _, hits in found for h in hits], statuses[0].note


def test_the_share_counts_the_terms_a_page_has_to_name():
    # exactly 3 of 12 terms, the share's ceil(12 * 0.2): kept
    three = _page(("Bosch dishwasher drain", "https://fix.example/three", ""))
    assert _answer_of(three, "Bosch dishwasher drain pump error first check filter hose kink repair guide") == (
        ["https://fix.example/three"], "")
    # excluded words and the alternatives of an OR group are no terms the page must name
    laptops = _page(("Top laptops of 2026 for students", "https://example.com/laptops-2026", ""))
    assert _answer_of(laptops, "best laptop 2026 recommendation -apple -dell -lenovo -asus -acer -razer -samsung "
                               "-huawei")[0] == ["https://example.com/laptops-2026"]
    knocking = _page(("Bosch washer knocking", "https://fix.example/knock", ""))
    assert _answer_of(knocking, "bosch washer (noise OR rattle OR grinding OR humming OR buzzing OR whining OR "
                                "clicking OR squealing OR knocking OR banging OR vibration)")[0] == [
        "https://fix.example/knock"]


def test_an_instance_whose_json_refuses_is_read_as_html_at_once():
    rt = _searx_rt({("https://b.example/search", "json"): PageResp(403, "Forbidden"),
                    ("https://b.example/search", None): PageResp(200, _RESULTS, "https://b.example/search")},
                   held={"searxng|json|b.example": True})
    found, statuses, _ = asyncio.run(searxng.search(rt, "tokio runtime", "en", "us", 5, None, 30))
    assert rt.http.sent == [("https://b.example/search", "json"), ("https://b.example/search", None)]
    assert found[0][0] == "searxng:b.example" and rt.breakers.opened == []
    # the html page offers json again, and the refusal stands: the next
    # search skips the api that trips the limiter and asks the html page alone
    assert rt.cache.data["searxng|json|b.example"] is False
    asyncio.run(searxng.search(rt, "tokio runtime", "en", "us", 5, None, 30))
    assert rt.http.sent[2:] == [("https://b.example/search", None)] and rt.cache.data["searxng|json|b.example"] is False


def test_a_json_refusal_without_time_for_the_html_page_marks_json_off_and_rests_nothing(monkeypatch):
    monkeypatch.setattr(searxng, "MIN_LEFT_S", 0.3)
    rt = _searx_rt({("https://b.example/search", "json"): PageResp(403, "Forbidden")},
                   held={"searxng|json|b.example": True}, delay=0.3)
    rt.config.SEARXNG_MAX_INSTANCES = 1
    found, statuses, _ = asyncio.run(searxng.search(rt, "tokio runtime", "en", "us", 5, None, 0.5))
    assert found == [] and rt.http.sent == [("https://b.example/search", "json")]
    assert rt.cache.data["searxng|json|b.example"] is False and rt.breakers.opened == []
    assert statuses[0].note == ("its json api refused (http 403) and 0s were left for its html page; it does not rest "
                                "for it")


def test_an_instance_the_search_ran_out_of_time_for_does_not_rest(monkeypatch):
    monkeypatch.setattr(searxng, "MIN_LEFT_S", 0.2)
    rt = _searx_rt({("https://b.example/search", None): PageResp(200, _RESULTS, "https://b.example/search")}, delay=8)
    rt.config.SEARXNG_MAX_INSTANCES = 1
    found, statuses, _ = asyncio.run(searxng.search(rt, "tokio runtime", "en", "us", 5, None, 1.4))
    assert found == [] and rt.breakers.opened == []
    assert statuses[0].note == "no answer within the 1s left of the search; it does not rest for it"


def test_a_slow_instance_list_ends_within_the_search():
    rt = SimpleNamespace(config=config(), http=SearxHttp({(searxng.LIST_URL, None): PageResp(200, "{}")}, delay=8),
                         breakers=QuietBreakers(), cache=MemCache())
    started = time.monotonic()
    found, statuses, notes = asyncio.run(searxng.search(rt, "tokio runtime", "en", "us", 5, None, 0.5))
    assert time.monotonic() - started < 2
    assert (found, statuses, notes) == ([], [], ["searx.space's instance list did not come within the 0s left of the "
                                                 "search"])


def test_an_instance_url_without_a_readable_host_is_left_out():
    good = _LIST["instances"]["https://a.example/"]
    listed = {"instances": {"https://[x": good, "https://": good, "https://a.example/": good}}
    assert searxng.ranked(listed) == ["https://a.example"]
    rt = _searx_rt({("https://a.example/search", None): PageResp(200, _RESULTS, "https://a.example/search")},
                   held={searxng.LIST_KEY: listed})
    found, _, _ = asyncio.run(searxng.search(rt, "tokio runtime", "en", "us", 5, None, 30))
    assert found[0][0] == "searxng:a.example"


def test_an_instances_answer_is_read_up_to_its_bound():
    # a third-party instance's body went unbounded into memory (security review 2026-12-01)
    from weltsuche import net

    class Bounded(SearxHttp):
        async def request(self, name, method, url, **kw):
            if url == "https://b.example/search":
                if kw.get("max_bytes") is None:
                    return PageResp(200, "x" * 100, url)
                raise net.TooLarge(f"{url} answered more than {kw['max_bytes']} bytes; not read further")
            return await super().request(name, method, url, **kw)

    rt = _searx_rt({("https://a.example/search", None): PageResp(200, _RESULTS, "https://a.example/search")})
    rt.http = Bounded(rt.http.answers)
    found, statuses, _ = asyncio.run(searxng.search(rt, "tokio runtime", "en", "us", 5, None, 30))
    assert statuses[0].engine == "searxng:b.example" and statuses[0].note == (
        "https://b.example/search answered more than 4000000 bytes; not read further; it rests like a public frontend")
    assert found[0][0] == "searxng:a.example"
