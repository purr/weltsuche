"""offline tests: no network. run: uv run --frozen pytest -q"""

import asyncio
import json
import re
import tomllib
from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import BaseModel

from weltsuche import crawl as crawl_mod
from weltsuche import dorks as dorks_mod
from weltsuche import engines as engines_mod
from weltsuche import fetch as fetch_mod
from weltsuche import files as files_mod
from weltsuche import links as links_mod
from weltsuche import maps as maps_mod
from weltsuche import net, research, search, settings
from weltsuche import projects as projects_mod
from weltsuche import repo as repo_mod
from weltsuche import request as request_mod
from weltsuche import sitesearch as sitesearch_mod
from weltsuche import suggest as suggest_mod
from weltsuche import tolls as tolls_mod
from weltsuche.models import EngineStatus, FetchReply, FetchRequest, Hit, Page, Query, SearchReply
from weltsuche.runtime import Runtime
from weltsuche.server import build

ROOT = Path(__file__).resolve().parent.parent


def config(**over):
    defaults = settings._keys(settings.EXAMPLE)
    return SimpleNamespace(**{**defaults, **over})


# -- packaging -----------------------------------------------------------------

def test_versions_match():
    py = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    plugin = json.loads((ROOT / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))["version"]
    assert py == plugin


def test_example_config_is_sound(tmp_path):
    cfg, _, unknown = settings.load(tmp_path)
    assert not unknown
    assert cfg.IMPERSONATE_FALLBACKS and cfg.IMPERSONATE not in cfg.IMPERSONATE_FALLBACKS
    assert set(cfg.FETCH_RESCUE) <= set(fetch_mod.RESCUES)
    for name, by_lang in cfg.ENGINE_SETS.items():
        assert "*" in by_lang, name
        for members in by_lang.values():
            for m in members:
                assert m in engines_mod.names(cfg), (name, m)


def test_server_tools_build(tmp_path):
    cfg, _, _ = settings.load(tmp_path)
    mcp = build(Runtime(cfg, tmp_path))
    names = {t.name for t in asyncio.run(mcp.list_tools())}
    assert {"search", "search_many", "research", "fetch", "fetch_many", "links", "engines_status", "flights",
            "find_files", "crawl", "site_search", "dork_search", "dorks", "suggest", "places", "place_details", "route",
            "distance_matrix", "find_projects", "repo", "http_request"} <= names


class _Echo(BaseModel):
    args: list
    kwargs: dict


@pytest.mark.parametrize("tool, mod, fn, arguments, want", [
    ("find_files", files_mod, "find_files", {"query": "0445110183", "langs": ["ru"], "read": 2},
     ["0445110183", ["pdf"], ["ru"], None, 40, True, 2, None, 3, False]),
    ("site_search", sitesearch_mod, "site_search", {"site": "discuss.python.org", "query": "asyncio", "method": "web"},
     ["discuss.python.org", "asyncio", None, 20, 0, None, False, "web"]),
    ("dork_search", dorks_mod, "dork_search", {"preset": "docs", "query": "w124", "lang": "de", "time": "year"},
     ["docs", "w124", "de", None, None, None, None, "year", None]),
    ("suggest", suggest_mod, "suggest", {"query": "sony wh", "alphabet": True},
     ["sony wh", None, None, None, True, 10, False]),
    ("places", maps_mod, "places", {"query": "pharmacy", "near": "48.85,2.35", "radius_m": 900},
     ["pharmacy", "48.85,2.35", "en", None, 20, 900, False]),
    ("place_details", maps_mod, "place_details", {"place": "ChIJabc", "popular_times": True},
     ["ChIJabc", "en", None, True, False]),
    ("route", maps_mod, "route", {"origin": "a", "destination": "b", "mode": "transit", "via": ["c"]},
     ["a", "b", "transit", "en", ["c"], None, False]),
    ("distance_matrix", maps_mod, "distance_matrix", {"origins": ["a"], "destinations": ["b", "c"]},
     [["a"], ["b", "c"], "driving", "en", False]),
    ("find_projects", projects_mod, "find_projects", {"like": "facebook/jest", "kinds": ["repos"]},
     ["", "facebook/jest", None, ["repos"], 30]),
])
def test_tools_pass_their_arguments(tmp_path, monkeypatch, tool, mod, fn, arguments, want):
    async def echo(rt, *args, **kwargs):
        return _Echo(args=list(args), kwargs=kwargs)

    monkeypatch.setattr(mod, fn, echo)
    cfg, _, _ = settings.load(tmp_path)
    content = asyncio.run(build(Runtime(cfg, tmp_path)).call_tool(tool, arguments))
    assert json.loads(content[0].text)["args"] == want


def test_crawl_and_dorks_tools_pass_their_arguments(tmp_path, monkeypatch):
    async def echo(rt, *args, **kwargs):
        return _Echo(args=list(args), kwargs=kwargs)

    monkeypatch.setattr(crawl_mod, "crawl", echo)
    monkeypatch.setattr(dorks_mod, "describe", lambda *args, **kwargs: _Echo(args=list(args), kwargs=kwargs))
    cfg, _, _ = settings.load(tmp_path)
    mcp = build(Runtime(cfg, tmp_path))
    got = json.loads(asyncio.run(mcp.call_tool("crawl", {"url": "https://e.org/d/", "depth": 2}))[0].text)
    assert got["args"] == ["https://e.org/d/"] and got["kwargs"]["depth"] == 2 and got["kwargs"]["max_pages"] == 20
    got = json.loads(asyncio.run(mcp.call_tool("dorks", {"query": "x site:a.com", "engines": ["baidu"]}))[0].text)
    assert got["args"] == ["x site:a.com", ["baidu"]]


def test_repo_and_http_request_tools_pass_their_arguments(tmp_path, monkeypatch):
    async def echo(rt, *args, **kwargs):
        return _Echo(args=list(args), kwargs=kwargs)

    monkeypatch.setattr(repo_mod, "repo", echo)
    monkeypatch.setattr(request_mod, "http_request", echo)
    cfg, _, _ = settings.load(tmp_path)
    mcp = build(Runtime(cfg, tmp_path))
    got = json.loads(asyncio.run(mcp.call_tool("repo", {"url": "o/r", "action": "grep", "pattern": "x", "context": 0}))[0].text)
    assert got["args"] == ["o/r"] and got["kwargs"]["pattern"] == "x" and got["kwargs"]["context"] == 0
    got = json.loads(asyncio.run(mcp.call_tool("http_request", {"url": "https://e.org/api", "method": "POST",
                                                                "json_body": {"a": [1]}, "as_": "json"}))[0].text)
    assert got["args"] == ["https://e.org/api"] and got["kwargs"]["json"] == {"a": [1]}
    assert got["kwargs"]["method"] == "POST" and got["kwargs"]["as_"] == "json"
    assert got["kwargs"]["max_chars"] == 20000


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
    # startpage was sent the site: and is trusted with it
    assert "site:" not in sent["baidu"] and "site:zhihu.com" in sent["startpage"]
    by = {s.engine: s.note for s in r.engines}
    assert "1 of 2 hits left out by the site and file type filters" in by["baidu"]
    assert "left out by" not in (by["startpage"] or "")
    assert "1 hits left out by the site and file type filters" in r.summary
    # an engine without a dialect got the typed operator as typed: it holds on its hits here
    r = asyncio.run(search.search(rt, "耳机 site:zhihu.com", "zh", None, ["github"], 10))
    assert [h.url for h in r.results] == ["https://www.zhihu.com/q/1"]


# -- block detection -----------------------------------------------------------

@pytest.mark.parametrize("ip", ["::127.0.0.1", "64:ff9b::7f00:1", "2002:c0a8:101::1", "::ffff:10.0.0.1"])
def test_vet_ip_judges_the_ipv4_address_an_ipv6_one_carries(ip):
    with pytest.raises(net.UnsafeUrl):
        net.vet_ip("http://x/", ip)


def test_vet_url_reads_numeric_hosts_as_curl_does():
    # windows' getaddrinfo knows none of these forms; curl reads them all as 127.0.0.1
    for host in ("2130706433", "0x7f000001", "0177.0.0.1", "127.1"):
        with pytest.raises(net.UnsafeUrl):
            asyncio.run(net.vet_url(f"http://{host}/"))
    assert net.numeric_host("cafe.de") is None and net.numeric_host("16843009") == "1.1.1.1"


@pytest.mark.parametrize("header, want", [("120", 120), ("²", None), ("9" * 5000, None), ("", None)])
def test_retry_after_reads_odd_headers_without_raising(header, want):
    assert net.retry_after_s(header) == want


def test_a_refresh_to_an_unreadable_url_is_no_toll():
    page = '<html><head><meta http-equiv="refresh" content="0; url=http://[x"></head><body>moved</body></html>'
    assert tolls_mod.detect(200, "https://e.org/a", page) is None


def test_challenge_markers():
    assert net.challenge_marker(200, "https://yandex.ru/showcaptcha?x", "") == "challenge redirect"
    assert net.challenge_marker(403, "https://x.org/", "hello") == "http 403"
    assert net.challenge_marker(200, "https://x.org/", "<p>Just a moment...</p>") == "just a moment"
    # a query that quotes the marker is not a wall
    assert net.challenge_marker(200, "https://x.org/", "captcha solver review", query="captcha solver") is None
    # a mediawiki config is not a wall
    assert net.challenge_marker(200, "https://w.org/", "<script>wgConfirmEditForceShowCaptcha</script>ok") is None


def test_gandalf_wall_is_a_wall():
    html = "<html><body>Gandalf is checking your connection... /.gandalf/check</body></html>"
    assert fetch_mod._wall(html, "Gandalf is checking your connection") is not None


# -- profiles --------------------------------------------------------------------

def test_profiles_and_session_names():
    http = net.Http(config(IMPERSONATE="chrome", IMPERSONATE_FALLBACKS=["safari", "chrome", "firefox"]), None, ".")
    assert http.profiles() == ["chrome", "safari", "firefox"]
    assert http.session_name("fetch", None) == "fetch"
    assert http.session_name("fetch", "chrome") == "fetch"
    assert http.session_name("fetch", "safari") == "fetch@safari"
    assert http.session_name("fetch@safari", "firefox") == "fetch@safari"


def test_request_rotates_profiles_on_block():
    http = net.Http(config(IMPERSONATE="chrome", IMPERSONATE_FALLBACKS=["safari", "firefox"]), None, ".")
    seen = []

    async def once(name, method, url, **kw):
        seen.append((name, kw["spaced"]))
        if name != "x@firefox":
            raise net.Blocked(f"wall for {name}")
        return "page"

    http._request_once = once
    assert asyncio.run(http.request("x", "GET", "https://e.org/", lang="en")) == "page"
    # the first try is spaced, the retries go out at once
    assert seen == [("x", True), ("x@safari", False), ("x@firefox", False)]


def test_request_reports_every_profile_when_all_blocked():
    http = net.Http(config(IMPERSONATE="chrome", IMPERSONATE_FALLBACKS=["safari"]), None, ".")

    async def once(name, method, url, **kw):
        raise net.Blocked(f"wall for {name}")

    http._request_once = once
    with pytest.raises(net.Blocked) as e:
        asyncio.run(http.request("x", "GET", "https://e.org/", lang="en"))
    assert "chrome" in str(e.value) and "safari" in str(e.value)


# -- rescue ------------------------------------------------------------------------

def _rt(**over):
    cfg = config(**over)
    return SimpleNamespace(config=cfg, http=net.Http(cfg, None, "."))


def test_rescuable():
    assert fetch_mod.rescuable(Page(url="u", status=403, error="http 403"))
    assert fetch_mod.rescuable(Page(url="u", error="blocked: the page is a bot wall"))
    assert fetch_mod.rescuable(Page(url="u", error="no readable text: the page is built by javascript"))
    assert fetch_mod.rescuable(Page(url="u", error="network error, worth a retry later: timeout"))
    assert not fetch_mod.rescuable(Page(url="u", error="refused: file:// is not fetched"))
    assert not fetch_mod.rescuable(Page(url="u", text="fine"))


def test_rescue_routes_order_and_skips():
    rt = _rt(IMPERSONATE="chrome", IMPERSONATE_FALLBACKS=["safari", "firefox"],
             FETCH_RESCUE=["profiles", "jina", "wayback", "archive_today"])
    labels = [l for l, _ in fetch_mod._rescue_routes(rt, "https://e.org/a", "en", False, False, Page(url="u", status=403, error="http 403"))]
    assert labels == ["profile safari", "profile firefox", "jina reader", "wayback", "archive.today"]
    # gone: archives only
    labels = [l for l, _ in fetch_mod._rescue_routes(rt, "https://e.org/a", "en", False, False, Page(url="u", status=404, error="http 404"))]
    assert labels == ["wayback", "archive.today"]
    # a javascript page: no other profile
    labels = [l for l, _ in fetch_mod._rescue_routes(rt, "https://e.org/a", "en", False, False, Page(url="u", error="no readable text: javascript"))]
    assert "profile safari" not in labels and "jina reader" in labels
    # raw: no reader (it returns text, not html)
    labels = [l for l, _ in fetch_mod._rescue_routes(rt, "https://e.org/a", "en", True, False, Page(url="u", status=403, error="http 403"))]
    assert "jina reader" not in labels


def test_rescue_lists_every_failure_and_keeps_first_error(monkeypatch):
    rt = _rt(IMPERSONATE="chrome", IMPERSONATE_FALLBACKS=["safari"], FETCH_RESCUE=["profiles", "wayback"])

    async def load_once(rt_, url, lang, raw, short=False, profile=None, spaced=True, gone=None):
        return Page(url=url, status=403, error=f"http 403 ({profile or 'archive'})")

    monkeypatch.setattr(fetch_mod, "_load_once", load_once)
    first = Page(url="https://e.org/a", status=403, error="http 403")
    page = asyncio.run(fetch_mod._rescue(rt, "https://e.org/a", "en", False, False, first, ["direct (chrome): http 403"]))
    assert page.error == "http 403"
    assert page.tried[0].startswith("direct") and any(t.startswith("profile safari") for t in page.tried)
    assert any(t.startswith("wayback") for t in page.tried)


def test_rescue_returns_first_good_copy(monkeypatch):
    rt = _rt(IMPERSONATE="chrome", IMPERSONATE_FALLBACKS=["safari"], FETCH_RESCUE=["profiles", "wayback"])

    async def load_once(rt_, url, lang, raw, short=False, profile=None, spaced=True, gone=None):
        if "web.archive.org" in url:
            return Page(url=url, via="https://web.archive.org/web/20250101000000id_/https://e.org/a", text="x" * 500)
        return Page(url=url, status=403, error="http 403")

    monkeypatch.setattr(fetch_mod, "_load_once", load_once)
    first = Page(url="https://e.org/a", status=403, error="http 403")
    page = asyncio.run(fetch_mod._rescue(rt, "https://e.org/a", "en", False, False, first, ["direct (chrome): http 403"]))
    assert not page.error and page.url == "https://e.org/a"
    assert any("2025-01-01" in n for n in page.notes)


def test_fetch_many_deadline(monkeypatch):
    rt = SimpleNamespace(config=config(FETCH_MANY_DEADLINE_S=0.3, FETCH_MAX_CHARS=1000))

    async def fake_fetch(rt_, url, *a, **kw):
        if "slow" in url:
            await asyncio.sleep(5)
        return FetchReply(url=url, text="ok", chars_total=2, offset=0, chars_returned=2, truncated=False)

    monkeypatch.setattr(fetch_mod, "fetch", fake_fetch)
    reqs = [SimpleNamespace(url=u, lang=None, max_chars=None, offset=0, raw=False, focus=None)
            for u in ("https://a.org/", "https://slow.org/")]
    out = asyncio.run(fetch_mod.fetch_many(rt, reqs))
    assert out[0].text == "ok" and not out[0].error
    assert "not finished" in out[1].error


# -- search options ------------------------------------------------------------------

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
    from weltsuche.models import EngineStatus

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


# -- research ------------------------------------------------------------------------

def _reply(q, urls):
    return SearchReply(query=q, lang="en", region="", engines=[], summary="",
                       results=[Hit(title=u, url=u) for u in urls])


def test_research_pick_round_robin_and_caps():
    a = _reply("a", ["https://x.com/1", "https://x.com/2", "https://x.com/3", "https://y.org/1"])
    b = _reply("b", ["https://z.de/1", "https://x.com/1", "https://w.io/1"])
    urls, origin, skipped = research.pick([a, b], read=4, per_site=2)
    assert urls == ["https://x.com/1", "https://z.de/1", "https://x.com/2", "https://w.io/1"]
    assert origin["https://z.de/1"].query == "b"
    # every result not read is named with its reason
    reasons = " ".join(skipped)
    assert "https://x.com/3" in reasons and "https://y.org/1" in reasons


def test_research_per_site_counts_the_registrable_domain():
    a = _reply("a", ["https://www.bbc.com/news/1", "https://news.bbc.com/2", "https://bbc.com/3", "https://e.org/1"])
    urls, _, skipped = research.pick([a], read=4, per_site=2)
    assert urls == ["https://www.bbc.com/news/1", "https://news.bbc.com/2", "https://e.org/1"]
    assert any("https://bbc.com/3: per_site=2 already read from bbc.com" in s for s in skipped)


def test_research_refocuses_long_pages(monkeypatch):
    async def focused(rt, url, lang=None, max_chars=None, offset=0, raw=False, focus=None, **kw):
        return FetchReply(url=url, text=f"[at 51200] {focus}: 280.5 g", chars_total=76417, offset=0, chars_returned=20,
                          truncated=False)

    monkeypatch.setattr(fetch_mod, "fetch", focused)
    req = FetchRequest(url="https://e.org/a.pdf", max_chars=6000)
    head = FetchReply(url=req.url, text="cover, contents", chars_total=76417, offset=0, chars_returned=15, truncated=True)
    out = asyncio.run(research._refocused(None, req, head, "野菜摂取量"))
    assert out.text.startswith("[at 51200] 野菜摂取量") and "no focus given" in out.notes[-1]
    # a page that fit, or a partial one (not cached), stays as it came
    for page in (head.model_copy(update={"truncated": False}), head.model_copy(update={"partial": True})):
        assert asyncio.run(research._refocused(None, req, page, "q")) is page


# -- links -----------------------------------------------------------------------------

def test_links_extract():
    html = """<html><head><base href="https://e.org/docs/"></head><body>
      <a href="a.pdf">Datasheet</a> <a href="#top">top</a> <a href="mailto:x@y">m</a>
      <a href="https://other.net/b">other</a> <a href="a.pdf#p2">again</a>
      <a href="/c?page=2">next</a></body></html>"""
    found, total, malformed = links_mod.extract(html, "https://e.org/docs/index.html")
    assert [l.url for l in found] == ["https://e.org/docs/a.pdf", "https://other.net/b", "https://e.org/c?page=2"]
    assert (total, malformed) == (3, 0)
    found, _, _ = links_mod.extract(html, "https://e.org/", match=r"\.pdf$")
    assert [l.url for l in found] == ["https://e.org/docs/a.pdf"]
    found, _, _ = links_mod.extract(html, "https://e.org/", same_site=True)
    assert "https://other.net/b" not in [l.url for l in found]
    # a bad regex is taken as plain words
    found, _, _ = links_mod.extract(html, "https://e.org/", match="page=2(")
    assert found == []
    # an href urllib cannot read costs that link, not the page's others
    found, _, malformed = links_mod.extract('<a href="http://[::1">x</a><a href="/ok">ok</a>', "https://e.org/")
    assert [l.url for l in found] == ["https://e.org/ok"] and malformed == 1


def test_links_refuses_a_backtracking_match():
    rt = SimpleNamespace(config=config())
    reply = asyncio.run(links_mod.links(rt, "https://e.org/", match=r"(\w+\s?)+\.pdf$"))
    assert reply.error.startswith("match") and "repeats a group" in reply.error


def test_sitemap_walk_is_bounded_and_names_what_it_left(monkeypatch):
    rt = SimpleNamespace(config=config(FETCH_MANY_DEADLINE_S=0.5))
    index = "<sitemapindex>{}</sitemapindex>".format
    files = {
        "https://e.org/robots.txt": "\n".join(f"Sitemap: https://e.org/s{i}.xml" for i in range(7)),
        "https://e.org/s0.xml": index("<sitemap><loc>https://e.org/i1.xml</loc></sitemap>"
                                      "<sitemap><loc>https://e.org/c2.xml</loc></sitemap>"),
        "https://e.org/i1.xml": index("<sitemap><loc>https://e.org/deep.xml</loc></sitemap>"),
        "https://e.org/s1.xml": "<urlset><url><loc>https://e.org/a</loc></url></urlset>",
    }

    async def fake_fetch(rt_, url, lang=None, max_chars=None, offset=0, raw=False, **kw):
        if url.endswith("/c2.xml"):
            await asyncio.sleep(5)
        text = files.get(url)
        return FetchReply(url=url, text=text or "", error="" if text else "http 404", chars_total=len(text or ""),
                          offset=0, chars_returned=len(text or ""), truncated=False)

    monkeypatch.setattr(fetch_mod, "fetch", fake_fetch)
    out = asyncio.run(links_mod.links(rt, "https://e.org/", sitemap=True))
    notes = " | ".join(out.notes)
    assert [l.url for l in out.links] == ["https://e.org/a"]
    assert "names 7 sitemaps" in notes and "https://e.org/s6.xml" in notes   # past SITEMAP_FILES, named
    assert "s2.xml: http 404" in notes
    assert "i1.xml: an index inside an index" in notes                        # one level only
    assert "c2.xml: no answer within" in notes                                # the deadline, not a hang


# -- shop fallback ----------------------------------------------------------------------

class _Breakers:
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
    hits, how, tried = asyncio.run(engines_mod._fallback(engines_mod.MODULES["amazon"], None, _Breakers(),
                                                         config(), "thinkpad t14", "de", "de", 5))
    assert [h.url for h in hits] == ["https://www.amazon.de/dp/B0TEST"]
    assert calls == ["site:amazon.de thinkpad t14"] and "duckduckgo" in how


def test_shop_fallback_skips_resting_carriers(monkeypatch):
    async def none(http, query, lang, region, n):
        return []

    for c in engines_mod.FALLBACK_CARRIERS:
        monkeypatch.setitem(engines_mod.MODULES, c, SimpleNamespace(NAME=c, search=none))
    hits, how, tried = asyncio.run(engines_mod._fallback(engines_mod.MODULES["ebay"], None, _Breakers(["duckduckgo"]),
                                                         config(), "x", "de", "de", 5))
    assert hits is None
    assert tried[0].startswith("duckduckgo resting") and all("no ebay.de hits" in t for t in tried[1:])


# -- engines' time filter --------------------------------------------------------------------

def test_time_params_declared():
    for name in ("startpage", "duckduckgo", "brave", "bing", "yahoo"):
        assert engines_mod.MODULES[name].PARAMS.get("time") == ("day", "week", "month", "year"), name


def test_bing_year_filter():
    from weltsuche.engines import bing
    assert re.fullmatch(r'ex1:"ez5_\d+_\d+"', bing._time_filter("year"))
    assert bing._time_filter("day") == 'ex1:"ez1"'
