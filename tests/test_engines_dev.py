"""offline tests of the code and developer engines (github, npm, grepapp,
habr, velog, ...).
run: uv run --frozen pytest -q tests/test_engines_dev.py"""

import asyncio
from datetime import datetime, timezone

import pytest

from tests.helpers import config, run
from weltsuche.engines import common, github, grepapp, habr, npm, velog
from weltsuche.engines.common import ParseError

# -- npm ---------------------------------------------------------------------------------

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


# -- grep.app ----------------------------------------------------------------------------

def test_grepapp_escapes_the_path(monkeypatch):
    async def api_json(http, name, url, query, **kw):
        return {"hits": {"hits": [{"repo": "o/r", "branch": "main", "path": "src/C#/Foo.cs", "content": {}}]}}

    monkeypatch.setattr(grepapp, "api_json", api_json)
    (hit,) = run(grepapp.search(None, "Foo", "en", None, 5))
    assert hit["url"] == "https://github.com/o/r/blob/main/src/C%23/Foo.cs"
    assert grepapp.site("us") == "https://github.com/"


# -- habr and velog ----------------------------------------------------------------------

def test_habr_reads_its_rss_search():
    xml = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:dc="http://purl.org/dc/elements/1.1/"><channel><title>x</title>
<item><title><![CDATA[DataFusion: точечные запросы]]></title>
<guid isPermaLink="true">https://habr.com/ru/companies/otus/articles/1106132/</guid>
<link>https://habr.com/ru/companies/otus/articles/1106132/?utm_source=habrahabr&amp;utm_medium=rss</link>
<description><![CDATA[<img src="x.jpg" /><p>DataFusion умеет обрабатывать большие объёмы данных.</p>]]></description>
<pubDate>Wed, 18 Nov 2026 19:36:09 GMT</pubDate><dc:creator><![CDATA[otus]]></dc:creator></item>
</channel></rss>"""
    (hit,) = habr.parse(xml)
    assert hit["url"] == "https://habr.com/ru/companies/otus/articles/1106132/"
    assert hit["title"].startswith("DataFusion") and "2026-11-18" in hit["snippet"] and "otus" in hit["snippet"]
    assert habr.parse("<rss><channel></channel></rss>") == []
    with pytest.raises(common.ParseError):
        habr.parse("<html>a wall</html")


def test_velog_snippets_are_unescaped(monkeypatch):
    async def api_json(http, name, url, query, **kw):
        return {"data": {"searchPosts": {"posts": [{"title": "a &amp; b", "url_slug": "s", "likes": 1,
                                                     "short_description": "https&#x3A;//github.com/FRONTENDSCHOOL5/final",
                                                     "user": {"username": "u"}}]}}}

    monkeypatch.setattr(velog, "api_json", api_json)
    (hit,) = run(velog.search(None, "react", "ko", "kr", 5))
    assert hit["title"] == "a & b" and hit["snippet"].startswith("https://github.com/FRONTENDSCHOOL5/final")


# -- one gh read for concurrent first calls ----------------------------------------------

def test_concurrent_first_calls_read_the_gh_login_once(monkeypatch):
    reads = []

    async def read():
        reads.append(1)
        await asyncio.sleep(0.05)
        return "token"

    monkeypatch.setattr(github, "_token", {})
    monkeypatch.setattr(github, "read_gh_token", read)
    cfg = config(GITHUB_AUTH="gh")

    async def three():
        return await asyncio.gather(*(github.token(cfg) for _ in range(3)))

    assert run(three()) == ["token"] * 3
    assert len(reads) == 1
