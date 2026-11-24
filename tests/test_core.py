"""offline tests: no network. run: uv run --frozen pytest -q"""

import asyncio
import json
import re
import tomllib
from pathlib import Path
from types import SimpleNamespace

import pytest

from weltsuche import fetch as fetch_mod
from weltsuche import links as links_mod
from weltsuche import net, research, search, settings
from weltsuche import engines as engines_mod
from weltsuche.models import FetchReply, Hit, Page, Query, SearchReply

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
    assert set(cfg.FETCH_RESCUE) <= {"profiles", "wayback", "jina", "archive_today", "browser"}
    for name, by_lang in cfg.ENGINE_SETS.items():
        assert "*" in by_lang, name
        for members in by_lang.values():
            for m in members:
                assert m in engines_mod.names(cfg), (name, m)


def test_server_tools_build(tmp_path):
    from weltsuche.runtime import Runtime
    from weltsuche.server import build
    cfg, _, _ = settings.load(tmp_path)
    mcp = build(Runtime(cfg, tmp_path))
    names = {t.name for t in asyncio.run(mcp.list_tools())}
    assert {"search", "search_many", "research", "fetch", "fetch_many", "links", "engines_status"} <= names


# -- block detection -----------------------------------------------------------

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

    async def load_once(rt_, url, lang, raw, short=False, profile=None, spaced=True):
        return Page(url=url, status=403, error=f"http 403 ({profile or 'archive'})")

    monkeypatch.setattr(fetch_mod, "_load_once", load_once)
    first = Page(url="https://e.org/a", status=403, error="http 403")
    page = asyncio.run(fetch_mod._rescue(rt, "https://e.org/a", "en", False, False, first, ["direct (chrome): http 403"]))
    assert page.error == "http 403"
    assert page.tried[0].startswith("direct") and any(t.startswith("profile safari") for t in page.tried)
    assert any(t.startswith("wayback") for t in page.tried)


def test_rescue_returns_first_good_copy(monkeypatch):
    rt = _rt(IMPERSONATE="chrome", IMPERSONATE_FALLBACKS=["safari"], FETCH_RESCUE=["profiles", "wayback"])

    async def load_once(rt_, url, lang, raw, short=False, profile=None, spaced=True):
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


def test_domain_normalisation():
    assert search._domain("https://www.Example.com/path") == "example.com"


def test_search_engine_deadline(monkeypatch):
    from weltsuche.models import EngineStatus

    async def fake_run(name, http, breakers, cache, cfg, query, lang, region, n, params=None):
        if name == "slow":
            await asyncio.sleep(5)
        return [Hit(title="t " + query, url=f"https://{name}.org/{query}")], EngineStatus(engine=name, ok=True, count=1)

    monkeypatch.setattr(engines_mod, "run", fake_run)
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


# -- links -----------------------------------------------------------------------------

def test_links_extract():
    html = """<html><head><base href="https://e.org/docs/"></head><body>
      <a href="a.pdf">Datasheet</a> <a href="#top">top</a> <a href="mailto:x@y">m</a>
      <a href="https://other.net/b">other</a> <a href="a.pdf#p2">again</a>
      <a href="/c?page=2">next</a></body></html>"""
    found, total = links_mod.extract(html, "https://e.org/docs/index.html")
    assert [l.url for l in found] == ["https://e.org/docs/a.pdf", "https://other.net/b", "https://e.org/c?page=2"]
    assert total == 3
    found, _ = links_mod.extract(html, "https://e.org/", match=r"\.pdf$")
    assert [l.url for l in found] == ["https://e.org/docs/a.pdf"]
    found, _ = links_mod.extract(html, "https://e.org/", same_site=True)
    assert "https://other.net/b" not in [l.url for l in found]
    # a bad regex is taken as plain words
    found, _ = links_mod.extract(html, "https://e.org/", match="page=2(")
    assert found == []


# -- shop fallback ----------------------------------------------------------------------

class _Breakers:
    def __init__(self, open_=()):
        self.open_ = set(open_)
        self.opened = []

    async def status(self, name):
        return (name in self.open_, "test", 60) if name in self.open_ else (False, "", 0)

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
