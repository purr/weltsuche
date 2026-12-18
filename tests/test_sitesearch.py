"""offline tests of weltsuche/sitesearch/: no network. the pages below
are reduced to what the readers look at, in the shapes the live sites had
on 2026-11-24 (discuss.python.org, wiki.archlinux.org, netzpolitik.org,
forums.raspberrypi.com, allbirds.com, docusaurus.io, docs.python.org,
docs.astral.sh, 4pda.to, pkg.go.dev). run: uv run --frozen pytest -q tests/test_sitesearch.py"""

import asyncio
import json
import time
from dataclasses import asdict
from types import SimpleNamespace

import pytest
from curl_cffi.requests.exceptions import DNSError

from tests.helpers import PAGES, MemCache, config, quick, run
from weltsuche import browser as browser_mod
from weltsuche import fetch as fetch_mod
from weltsuche import net
from weltsuche import search as search_mod
from weltsuche import sitesearch as ss
from weltsuche.models import FetchReply, Hit, SearchReply, reply_json


def page(url, text="", status=200, ctype="text/html", error="", via="", notes=(), tried=()):
    return FetchReply(url=url, via=via, status=status, content_type=ctype, text=text, error=error, notes=list(notes),
                      tried=list(tried), chars_total=len(text), offset=0, chars_returned=len(text), truncated=False)


class Site:
    """fetch, answering from a table of url -> page (or a callable); every
    other url is a 404. counts what was asked."""

    def __init__(self, table):
        self.table, self.asked = table, []

    async def __call__(self, rt, url, lang=None, max_chars=None, offset=0, raw=False, focus=None, rescue=True, route=None,
                      fresh=False):
        self.asked.append((url, route, rescue))
        got = self.table.get(url)
        if callable(got):
            got = got(url, route)
        if got is None:
            return page(url, status=404, error="http 404")
        return got


@pytest.fixture
def env(monkeypatch):
    async def vet(url):
        return "h", 443, []

    async def no_web(rt, query, lang=None, region=None, engines_arg=None, max_results=None, params=None, sites=None, **kw):
        env.web_calls.append((query, sites, engines_arg))
        return SearchReply(query=query, lang="en", region="", engines=[], summary="0 results from no engine", results=[])

    async def no_browser(rt, url, lang=None, **kw):
        raise RuntimeError("no real browser in the offline tests")

    monkeypatch.setattr(net, "vet_url", vet)
    monkeypatch.setattr(search_mod, "search", no_web)
    monkeypatch.setattr(browser_mod, "render", no_browser, raising=False)
    ss.run._INDEXES.clear()
    env = SimpleNamespace(rt=SimpleNamespace(config=config(), cache=MemCache(), http=None, breakers=None), web_calls=[],
                          monkeypatch=monkeypatch)

    def serve(table):
        site = Site(table)
        monkeypatch.setattr(fetch_mod, "fetch", site)
        return site
    env.serve = serve
    return env


# -- the site and templates --------------------------------------------------------------

def test_target():
    t = ss.site.target("docs.python.org/3/library/asyncio.html")
    assert (t.origin, t.home, t.key, t.home_dir) == ("https://docs.python.org", "https://docs.python.org/3/library/asyncio.html",
                                                     "docs.python.org/3", "https://docs.python.org/3/library/")
    t = ss.site.target("https://Discuss.Python.org")
    assert (t.home, t.key) == ("https://discuss.python.org/", "discuss.python.org")
    assert ss.site.target("example.org/index.php").key == "example.org"
    for bad in ("", "   ", "localhost", "ftp://example.org/", "https://"):
        with pytest.raises(ValueError):
            ss.site.target(bad)


def test_fill():
    url = ss.site.fill("https://x.org/s?q={searchTerms}&n={count?}&p={startPage?}&l={language?}&x={moz:foo?}#{searchTerms}",
                  "asyncio timeout", 15)
    assert url == "https://x.org/s?q=asyncio%20timeout&n=15&p=1#asyncio%20timeout"
    # a board in windows-1251 gets its query in windows-1251 (4pda.to)
    assert ss.site.fill("https://4pda.to/forum/index.php?act=search&query={searchTerms}", "прошивка", 10, "windows-1251") \
        == "https://4pda.to/forum/index.php?act=search&query=%EF%F0%EE%F8%E8%E2%EA%E0"
    # a character the charset lacks goes as a numeric reference, as browsers send it
    assert "%26%2312354%3B" in ss.site.fill("https://x.org/?q={searchTerms}", "あ", 1, "windows-1251")
    assert ss.site.fill("https://x.org/search/{searchTerms}/page/{startPage}", "a b", 5, offsets=(1, 0)) == \
        "https://x.org/search/a%20b/page/0"


def test_charset_and_codec():
    assert ss.site.page_charset('<meta charset="windows-1251">') == "cp1251"
    assert ss.site.page_charset('<meta http-equiv="Content-Type" content="text/html; charset=Shift_JIS">') == "cp932"
    assert ss.site.page_charset('<meta charset="utf-8">') == ""
    assert ss.site._codec("hex") == "" and ss.site._codec("nonsense") == ""


OSD = """<?xml version="1.0" encoding="UTF-8"?>
<OpenSearchDescription xmlns="http://a9.com/-/spec/opensearch/1.1/" xmlns:moz="http://www.mozilla.org/2006/browser/search/">
<ShortName>Wikipedia (de)</ShortName><InputEncoding>UTF-8</InputEncoding>
<Url type="text/html" method="get" template="https://de.wikipedia.org/w/index.php?title=Spezial:Suche&amp;search={searchTerms}"/>
<Url type="application/x-suggestions+json" method="get" template="https://de.wikipedia.org/w/api.php?action=opensearch&amp;search={searchTerms}"/>
<Url type="application/rss+xml" template="/feed?q={searchTerms}"/>
<Url type="text/html" method="post" template="https://de.wikipedia.org/post?q={searchTerms}"/>
<Url type="text/html" template="https://www.google.com/cse?cx=1&amp;q={searchTerms}"/>
</OpenSearchDescription>"""


def test_opensearch():
    osd = ss.opensearch.parse_opensearch(OSD, "https://de.wikipedia.org/w/opensearch_desc.php")
    assert osd["name"] == "Wikipedia (de)" and osd["encoding"] == "UTF-8" and len(osd["urls"]) == 5
    methods, suggest, skipped = ss.opensearch.opensearch_methods(osd, "https://de.wikipedia.org")
    assert [(m.kind, m.priority) for m in methods] == [("html", 40), ("rss", 30)]
    assert methods[0].url == "https://de.wikipedia.org/w/index.php?title=Spezial:Suche&search={searchTerms}"
    assert methods[1].url == "https://de.wikipedia.org/feed?q={searchTerms}"
    assert suggest == "https://de.wikipedia.org/w/api.php?action=opensearch&search={searchTerms}"
    assert any("POST" in s for s in skipped) and any("www.google.com" in s for s in skipped)
    # a doctype is never expanded: the tolerant html reader takes it, <Param> children included
    odd = ss.opensearch.parse_opensearch('<!DOCTYPE x [<!ENTITY a "b">]><OpenSearchDescription><Url type="text/html" '
                              'template="/s"><Param name="q" value="{searchTerms}"/></Url></OpenSearchDescription>',
                              "https://e.org/o.xml")
    assert odd["urls"][0]["template"] == "https://e.org/s?q={searchTerms}"
    links = ss.opensearch.opensearch_links('<link rel="search" type="application/opensearchdescription+xml" href="/os.xml">'
                                '<link rel="search" href="/other">', "https://e.org/x/")
    assert links == ["https://e.org/os.xml"]


# -- platforms -------------------------------------------------------------------------------

def kinds(methods):
    return [(m.family, m.kind) for m in methods]


def test_detect_discourse_and_mediawiki():
    html = ('<html><head><meta name="generator" content="Discourse 3.5.0 - https://github.com/discourse/discourse">'
            '</head><body><meta id="data-discourse-setup" data-base-uri="/forum"></body></html>')
    m = ss.platforms.detect(html, "https://e.org/forum/", "https://e.org")[0]
    assert (m.kind, m.url, m.extra["base"]) == ("discourse", "https://e.org/forum/search.json?q={searchTerms}", "https://e.org/forum")
    wiki = ('<html><head><meta name="generator" content="MediaWiki 1.43.0">'
            '<link rel="EditURI" type="application/rsd+xml" href="https://wiki.e.org/api.php?action=rsd"></head></html>')
    (m,) = ss.platforms.detect(wiki, "https://wiki.e.org/title/Main", "https://wiki.e.org")
    assert m.url.startswith("https://wiki.e.org/api.php?action=query&list=search&srsearch={searchTerms}")
    assert "generator=search" in m.url and "prop=extracts" in m.url and "meta=siteinfo" in m.url
    # no EditURI: the script path of the page's config, else the two usual places
    assert [m.extra["api"] for m in ss.platforms.detect('<script>"wgScriptPath":"/w"</script>', "https://w.org/", "https://w.org")] == \
        ["https://w.org/w/api.php"]
    assert [m.extra["api"] for m in ss.platforms.detect('<meta name="generator" content="MediaWiki 1.39">', "https://w.org/", "https://w.org")] \
        == ["https://w.org/w/api.php", "https://w.org/api.php"]


def test_detect_wordpress_woocommerce_shopify():
    wp = ('<html><head><meta name="generator" content="WordPress 6.6"><link rel="https://api.w.org/" href="https://e.org/blog/wp-json/">'
          '</head><body class="woocommerce"></body></html>')
    found = ss.platforms.detect(wp, "https://e.org/blog/", "https://e.org")
    assert kinds(found) == [("woocommerce", "woo_store"), ("wordpress", "wp_posts"), ("wordpress", "rss"),
                            ("woocommerce", "html"), ("wordpress", "html")]
    assert found[1].url.startswith("https://e.org/blog/wp-json/wp/v2/posts?search={searchTerms}&per_page={count}")
    assert found[2].url == "https://e.org/blog/?s={searchTerms}&feed=rss2"
    # pretty permalinks off: the api lives at ?rest_route=
    plain_wp = '<link rel="https://api.w.org/" href="https://e.org/?rest_route=/">'
    m = ss.platforms.detect(plain_wp, "https://e.org/", "https://e.org")[0]
    assert m.url.startswith("https://e.org/?rest_route=/wp/v2/posts&search={searchTerms}")
    shop = ('<script src="https://cdn.shopify.com/s/files/x.js"></script><script>Shopify.routes.root = "/de-de/";'
            'Shopify.currency = {"active":"EUR","rate":"1.0"};</script>')
    m = ss.platforms.detect(shop, "https://shop.e.org/de-de/", "https://shop.e.org")[0]
    assert m.url.startswith("https://shop.e.org/de-de/search/suggest.json?q={searchTerms}") and m.extra["currency"] == "EUR"


def test_detect_forums():
    phpbb = ('<html><body><a href="./search.php?search_id=newposts">new</a><a href="./viewforum.php?f=2">f</a>'
             'Powered by <a href="https://www.phpbb.com/">phpBB</a></body></html>')
    (m,) = ss.platforms.detect(phpbb, "https://e.org/board/index.php", "https://e.org", "cp1251")
    assert m.url.startswith("https://e.org/board/search.php?keywords={searchTerms}") and m.encoding == "cp1251"
    ipb = '<html><script>var ipb_var = {};</script><a href="https://4pda.to/forum/index.php?act=search">s</a></html>'
    (m,) = ss.platforms.detect(ipb, "https://4pda.to/forum/", "https://4pda.to")
    assert m.url == "https://4pda.to/forum/index.php?act=search&query={searchTerms}&source=all&result=topics"
    xf = ('<html id="XF" data-xf-init><script>XF.config = {url: {fullBase: \'https:\\/\\/www.computerbase.de\\/forum\\/\', '
          'basePath: \'\\/forum\\/\'}};</script></html>')
    found = ss.platforms.detect(xf, "https://www.computerbase.de/forum/", "https://www.computerbase.de")
    assert [m.url for m in found] == ["https://www.computerbase.de/forum/search/search?keywords={searchTerms}&o=relevance",
                                      "https://www.computerbase.de/forum/search/?q={searchTerms}&o=relevance"]
    # a forgejo instance that rewrote its metas still has gitea's window.config
    forgejo = ("<meta name=\"keywords\" content=\"git,foss\"><script>window.config = {appUrl: 'https:\\/\\/codeberg.org\\/', "
               "appSubUrl: '', assetVersionEncoded: encodeURIComponent('17.0.0~gitea-1.22.0')};</script>")
    assert ss.platforms.detect(forgejo, "https://codeberg.org/", "https://codeberg.org")[0].url == \
        "https://codeberg.org/api/v1/repos/search?q={searchTerms}&limit={count}&sort=stars&order=desc"


def test_detect_docs_sites():
    sphinx = ('<html data-content_root="../"><head><script src="../_static/documentation_options.js?v=1"></script></head>'
              '<body><a href="../library/index.html">l</a><a href="asyncio.html#x">a</a></body></html>')
    (m,) = ss.platforms.detect(sphinx, "https://docs.python.org/3/library/asyncio.html", "https://docs.python.org")
    assert (m.kind, m.url, m.extra["builder"], m.extra["suffix"]) == \
        ("sphinx", "https://docs.python.org/3/searchindex.js", "html", ".html")
    mkdocs = ('<meta name="generator" content="mkdocs-1.6.1, mkdocs-material-9.6.1">'
              '<script id="__config" type="application/json">{"base": "..", "search": "assets/x.js"}</script>')
    (m,) = ss.platforms.detect(mkdocs, "https://docs.astral.sh/uv/guides/", "https://docs.astral.sh")
    assert m.url == "https://docs.astral.sh/uv/search/search_index.json"
    mdbook = '<!-- Book generated using mdBook --><script>var path_to_root = "../";</script>'
    assert [m.url for m in ss.platforms.detect(mdbook, "https://b.org/book/ch1/x.html", "https://b.org")] == \
        ["https://b.org/book/searchindex.json", "https://b.org/book/searchindex.js"]
    rtd = ('<meta name="readthedocs-project-slug" content="requests"><meta name="readthedocs-version-slug" content="latest">'
           '<script src="_static/documentation_options.js"></script>')
    found = ss.platforms.detect(rtd, "https://requests.readthedocs.io/en/latest/", "https://requests.readthedocs.io")
    assert kinds(found)[0] == ("readthedocs", "rtd")
    assert found[0].url == ("https://requests.readthedocs.io/_/api/v3/search/?q=project%3Arequests%2Flatest%20{searchTerms}")
    docusaurus = ('<meta name="generator" content="Docusaurus v3.9.2">'
                  '<link rel="preconnect" href="https://BH4D9OD16A-dsn.algolia.net" crossorigin="anonymous">')
    (m,) = ss.platforms.detect(docusaurus, "https://docusaurus.io/", "https://docusaurus.io")
    assert m.kind == "algolia" and m.extra == {"app_id": "BH4D9OD16A", "scan": True}
    # a page that only talks about algolia costs no script reads
    assert ss.platforms.detect("<p>we compared algolia and others</p>", "https://e.org/", "https://e.org") == []


def test_algolia_config_and_scripts():
    main_js = 'x={themeConfig:{algolia:{appId:"X1Y2Z3W4V5",apiKey:"0123456789abcdef0123456789abcdef",indexName:"docs",contextualSearch:!0}}}'
    assert ss.platforms.algolia_config(main_js) == {"app_id": "X1Y2Z3W4V5", "api_key": "0123456789abcdef0123456789abcdef", "index": "docs"}
    # vitepress: the config inside a json string, its quotes escaped
    vp = r'window.__VP_SITE_DATA__=JSON.parse("{\"search\":{\"options\":{\"appId\":\"AB12CD34EF\",\"apiKey\":\"ffffffffffffffffffffffffffffffff\",\"indexName\":\"vite\"}}}")'
    assert ss.platforms.algolia_config(vp)["index"] == "vite"
    html = ('<script src="/_next/static/chunks/aaa.js"></script><script src="/_next/static/chunks/webpack-1.js"></script>'
            '<script src="https://other.net/x.js"></script><script src="/assets/main.123.js"></script>'
            r'<script>self.__next_f.push([1,"1b:I[104100,[\"/_next/static/chunks/s1.js\",\"/_next/static/chunks/s2.js\"],\"SearchProvider\"]"])</script>')
    urls = ss.platforms.script_urls(html, "https://e.org/", "https://e.org")
    assert urls[:3] == ["https://e.org/_next/static/chunks/s2.js", "https://e.org/_next/static/chunks/s1.js",
                        "https://e.org/assets/main.123.js"]
    assert "https://other.net/x.js" not in urls and urls[-1].endswith("webpack-1.js")
    # a src no url parser reads is left out: it ended the algolia discovery as an internal ValueError
    assert ss.platforms.script_urls('<script src="http://[x"></script><script src="/a.js"></script>', "https://e.org/",
                                    "https://e.org") == ["https://e.org/a.js"]


def test_algolia_discovery_reads_the_config_from_the_sites_own_script(env):
    # playwright.dev (2026-11-29, its key made up): the page preconnects to its
    # app, main.js holds the config; main.js ranks first and is the only script read
    home, main = "https://playwright.dev/", "https://playwright.dev/assets/js/main.4f2f796b.js"
    html = (PAGES / "playwright" / "index.html").read_text(encoding="utf-8")
    site = env.serve({home: page(home, html), main: page(main, (PAGES / "playwright" / "main.js").read_text(
        encoding="utf-8"), ctype="application/javascript")})

    async def go():
        r = ss.run._Run(env.rt, ss.site.target("playwright.dev"), "locator", "en", 5, False)
        (m,) = ss.platforms.detect(html, home, "https://playwright.dev")
        assert m.extra == {"app_id": "K09ICMCV6X", "scan": True}
        return await ss.run._algolia_scan(r, m, html, home), m

    found, m = run(go())
    assert found and m.extra == {"app_id": "K09ICMCV6X", "api_key": "0f1e2d3c4b5a69788796a5b4c3d2e1f0",
                                 "index": "playwright-nodejs", "scan": False, "script": main}
    assert [url for url, _, _ in site.asked] == [main]


def test_the_algolia_discovery_reads_its_scripts_in_the_order_it_did():
    # it reads the first 3: a theme's own code in a lib folder, a cms named like a library (prismic)
    # dropped out of them when inspect's script scan demoted libraries for it too (security review 2026-11-29)
    for first in ("/assets/lib/search.js", "/js/prismic-search.js"):
        html = "".join(f'<script src="{s}"></script>' for s in (first, "/a.js", "/b.js", "/c.js"))
        assert ss.platforms.script_urls(html, "https://docs.example/", "https://docs.example")[:3] == [
            "https://docs.example" + first, "https://docs.example/a.js", "https://docs.example/b.js"]


def test_docsearch_filters():
    facets = {"language": {"en": 9, "pt-BR": 4}, "docusaurus_tag": {"docs-default-3.8.1": 1, "docs-default-3.10.0": 2,
                                                                     "docs-default-current": 3, "default": 1},
              "version": {"current": 3}}
    assert ss.run.docsearch_filters(facets, "en") == [["language:en"], ["docusaurus_tag:docs-default-3.10.0", "docusaurus_tag:default"]]
    assert ss.run.docsearch_filters({"language": {"pt-BR": 1, "en": 1}}, "pt") == [["language:pt-BR"]]
    assert ss.run.docsearch_filters({"version": {"v1.2": 1, "v1.10": 1}}, "en") == [["version:v1.10"]]
    assert ss.run.docsearch_filters({}, "en") == []


def test_algolia_hits():
    data = {"nbHits": 25, "hits": [
        {"url": "https://d.io/docs/sidebar/autogenerated", "hierarchy": {"lvl0": "Sidebar", "lvl1": "Autogenerated\u200b"}},
        {"url": "https://d.io/docs/sidebar/autogenerated#x", "hierarchy": {"lvl0": "Sidebar", "lvl1": "Autogenerated", "lvl2": "Number prefixes"},
         "_snippetResult": {"content": {"value": "use number prefixes", "matchLevel": "full"}}},
        {"url": "https://d.io/docs/sidebar/autogenerated", "hierarchy": {"lvl1": "dup"}}]}
    hits, total = ss.platforms.algolia_hits(data, 10)
    assert total == 25 and [h.title for h in hits] == ["Autogenerated", "Autogenerated › Number prefixes"]
    assert hits[0].snippet == "in Sidebar › Autogenerated" and hits[1].snippet == "use number prefixes"


def test_site_hits_lose_the_invisible_marks_but_keep_a_words_joiner():
    # the zero-width non-joiner spells the persian word; isolates and marks are noise
    data = {"nbHits": 1, "hits": [{"url": "https://d.io/fa/x", "title": "\u2067کتاب\u200cخانه\u2069\u200b",
                                    "content": "می\u200cخواهم\u200e"}]}
    (hit,), total = ss.platforms.algolia_hits(data, 10)
    assert total == 1 and hit.title == "کتاب\u200cخانه" and hit.snippet == "می\u200cخواهم"


# -- forms and patterns ------------------------------------------------------------------------

def test_form_methods():
    html = """<form action="/login" method="get"><input name="user"><input type="password" name="pw"></form>
      <form action="/post" method="post"><input type="search" name="q"></form>
      <form action="./search.php" method="get" id="search"><input type="text" name="keywords" placeholder="Search…">
        <input type="hidden" name="sid" value="abc123"><input type="hidden" name="sr" value="topics">
        <select name="sf"><option value="all">all</option><option value="titleonly" selected>titles</option></select>
        <input type="checkbox" name="x" value="1"><button type="submit" name="go" value="1">Go</button></form>"""
    (m,) = ss.forms.form_methods(html, "https://e.org/board/", "https://e.org")
    assert m.url == "https://e.org/board/search.php?sr=topics&sf=titleonly&go=1&keywords={searchTerms}"
    assert m.family == "form" and m.priority == 50
    # a form that only goes elsewhere is not the site's
    assert ss.forms.form_methods('<form action="https://cse.google.com/cse"><input name="q"></form>', "https://e.org/", "https://e.org") == []


def test_patterns_and_defaults():
    t = ss.site.target("e.org/forum/")
    urls = [m.url for m in ss.forms.pattern_methods(t)]
    assert urls[0] == "https://e.org/forum/search?q={searchTerms}" and "https://e.org/?s={searchTerms}" in urls
    assert len(urls) == len(set(urls)) == 8
    assert [m.kind for m in ss.forms.defaults(t, "discourse")] == ["discourse"]
    assert ss.forms.defaults(t, "xenforo") == []
    # method="gitflic" needs no detection: the project search api at the root
    (gitflic,) = ss.forms.defaults(ss.site.target("gitflic.ru"), "gitflic")
    assert gitflic.url == ("https://gitflic.ru/api/search/project?q={searchTerms}&page=0&size={count}"
                           "&sort=score&direction=DESC")
    assert gitflic.human == "https://gitflic.ru/search/project?q={searchTerms}"


# -- results pages ------------------------------------------------------------------------------

RESULTS = """<html><head><title>Search results for "pico wifi" - Forum</title></head><body>
<header><nav><a href="/">Home</a><a href="/wifi-guide">WiFi guide</a></nav><a href="/faq">FAQ about wifi</a></header>
<main><h1>Results for pico wifi</h1><input type="search" name="q" value="pico wifi">
<ol>
 <li class="result"><a href="/t/pico-w-wifi-drops/12">Pico W wifi drops after an hour</a>
   <p>My pico keeps losing the connection, any ideas? <a href="/u/alice">alice</a></p></li>
 <li class="result"><a href="/t/power-saving/13">Power saving mode</a><p>Turning off the pico's wifi power save fixed it</p>
   <a href="/t/power-saving/13?tab=replies">12 replies</a></li>
 <li class="result"><a href="/t/other/14">Unrelated topic</a><p>nothing to see here</p></li>
</ol>
<a href="/search?q=pico+wifi&amp;page=2">next page</a>
</main>
<footer><a href="/about">About wifi forum</a></footer></body></html>"""


def test_html_hits_generic():
    hits, why = ss.htmlhits.html_hits(RESULTS, "https://forum.e.org/search?q=pico+wifi", "pico wifi", ["forum.e.org"],
                             search_url="https://forum.e.org/search?q=pico+wifi")
    assert why == ""
    assert [h.url for h in hits] == ["https://forum.e.org/t/pico-w-wifi-drops/12", "https://forum.e.org/t/power-saving/13"]
    assert "losing the connection" in hits[0].snippet and "fixed it" in hits[1].snippet
    # a page that does not show the query back is no results page
    teaser = RESULTS.replace("pico wifi", "something").replace("Results for", "Latest")
    hits, why = ss.htmlhits.html_hits(teaser, "https://forum.e.org/search?q=pico+wifi", "pico wifi", ["forum.e.org"])
    assert hits == [] and why.startswith(ss.htmlhits.NO_ECHO)
    # a rendered page counts the query anywhere in its text
    rendered = teaser.replace("<ol>", "<p>3 results for pico wifi</p><ol>")
    assert ss.htmlhits.html_hits(rendered, "https://forum.e.org/s", "pico wifi", ["forum.e.org"], echo="anywhere")[0]


def test_html_hits_home_links_and_hints():
    home = ss.htmlhits.home_links('<header><a href="/x">X</a></header><a href="https://forum.e.org/rules">Wifi rules</a>',
                         "https://forum.e.org/")
    assert "https://forum.e.org/x" in home[0] and home[1]["https://forum.e.org/rules"] == "Wifi rules"
    page_ = ('<title>wifi</title><ul><li><a href="/rules">Wifi rules</a> wifi</li>'
             '<li><a href="/t/1">Wifi setup guide for the pico</a> wifi tips</li></ul>')
    hits, _ = ss.htmlhits.html_hits(page_, "https://forum.e.org/s?q=wifi", "wifi", ["forum.e.org"], home=home)
    assert [h.url for h in hits] == ["https://forum.e.org/t/1"]
    phpbb = ('<div class="search post bg2"><div class="postbody"><h3><a href="./viewtopic.php?p=7&amp;hilit=wifi#p7">Re: WiFi</a></h3>'
             '<div class="content">reconnect loop on the <span class="posthilit">wifi</span></div></div></div>')
    hits, _ = ss.htmlhits.html_hits(phpbb, "https://forums.e.org/search.php?keywords=wifi", "wifi", ["forums.e.org"], family="phpbb")
    assert hits[0].url == "https://forums.e.org/viewtopic.php?p=7&hilit=wifi#p7" and hits[0].snippet == "reconnect loop on the wifi"


def test_html_hits_camel_case_blocks_and_variants():
    html = ('<title>http router</title><div class="SearchSnippet"><div class="SearchSnippet-headerContainer"><h2>'
            '<a href="/github.com/julienschmidt/httprouter">httprouter</a></h2></div>'
            '<p class="SearchSnippet-synopsis">Package httprouter is a trie based HTTP request router.</p>'
            '<div class="SearchSnippet-infoLabel"><a href="/github.com/julienschmidt/httprouter?tab=importedby">Imported by 27,361</a>'
            ' | v1.3.0</div></div>')
    hits, _ = ss.htmlhits.html_hits(html, "https://pkg.go.dev/search?q=http+router", "http router", ["pkg.go.dev"])
    assert len(hits) == 1 and "trie based" in hits[0].snippet


def test_clean_url_drops_sessions():
    assert ss.htmlhits.clean_url("https://f.org/viewtopic.php?p=1&hilit=a+b&sid=fedcba9876543210fedcba9876543210#p1") == \
        "https://f.org/viewtopic.php?p=1&hilit=a+b#p1"
    assert ss.htmlhits.clean_url("https://v.org/showthread.php?s=0123456789abcdef0123456789abcdef&t=5") == "https://v.org/showthread.php?t=5"
    assert ss.htmlhits.clean_url("https://j.org/a;jsessionid=ABC?x=1") == "https://j.org/a?x=1"
    assert ss.htmlhits.clean_url("https://w.org/?s=search+words") == "https://w.org/?s=search+words"


def test_looks_scripted():
    assert ss.htmlhits.looks_scripted('<div id="__next"></div><script>x</script>')
    assert not ss.htmlhits.looks_scripted("<p>" + "word " * 400 + "</p>")


def test_rss_hits():
    rss = ('<?xml version="1.0"?><rss version="2.0"><channel><item><title>Chatkontrolle &amp; mehr</title>'
           '<link>https://n.org/2026/a/</link><description>&lt;p&gt;Text&lt;/p&gt;</description>'
           '<pubDate>Fri, 02 Oct 2026 10:00:00 +0000</pubDate></item></channel></rss>')
    hits, ok = ss.feeds.rss_hits(rss, "https://n.org/?s=x&feed=rss2")
    assert ok and hits[0].title == "Chatkontrolle & mehr" and hits[0].snippet == "Text" and hits[0].date == "2026-10-02"
    atom = ('<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>A</title><link rel="alternate" href="/a"/>'
            '<updated>2026-01-02T00:00:00Z</updated></entry></feed>')
    hits, ok = ss.feeds.rss_hits(atom, "https://e.org/feed")
    assert ok and hits[0].url == "https://e.org/a" and hits[0].date == "2026-01-02"
    assert ss.feeds.rss_hits("<html></html>", "https://e.org/") == ([], False)


# -- json answers ---------------------------------------------------------------------------------

def method(kind, url="", **extra):
    return ss.models.Method(kind, kind, kind, url, extra=extra)


def test_parse_discourse():
    data = {"posts": [{"id": 1, "username": "alice", "like_count": 3, "blurb": "use asyncio.timeout()", "post_number": 1,
                       "topic_id": 10, "created_at": "2025-01-02T00:00:00Z"},
                      {"id": 2, "username": "dave", "blurb": "or wait_for", "post_number": 4, "topic_id": 10}],
            "topics": [{"id": 10, "title": "How to time out a task", "slug": "how-to-time-out", "posts_count": 4},
                       {"id": 11, "title": "Timeouts in trio", "slug": "trio", "posts_count": 2}],
            "grouped_search_result": {"more_full_page_results": True}}
    hits, total, notes, _ = ss.feeds.parse_discourse(data, method("discourse", base="https://d.org"), 20)
    assert [h.url for h in hits] == ["https://d.org/t/how-to-time-out/10", "https://d.org/t/how-to-time-out/10/4",
                                     "https://d.org/t/trio/11"]
    assert hits[0].snippet == "by alice, 3 likes, topic of 4 posts: use asyncio.timeout()" and hits[0].date == "2025-01-02"
    assert notes and "more" in notes[0]
    with pytest.raises(ss.models._Drift):
        ss.feeds.parse_discourse({"error": "x"}, method("discourse"), 5)


def test_parse_mediawiki():
    data = {"query": {
        "general": {"server": "//wiki.e.org", "articlepath": "/title/$1"},
        "searchinfo": {"totalhits": 10, "suggestion": "systemd boot"},
        "redirects": [{"from": "Systemd boot", "to": "Systemd-boot"}, {"from": "Systemd-boot (中文)", "to": "zh:Systemd-boot"}],
        "interwiki": [{"title": "zh:Systemd-boot", "iw": "zh"}],
        "pages": [{"title": "Loader", "extract": "A loader is a program."}],
        "search": [{"title": "Systemd boot", "snippet": "#REDIRECT [[Systemd-boot]]", "wordcount": 2},
                   {"title": "Systemd-boot", "snippet": "[[Category:Boot loaders]] [[de:Systemd-boot]]", "wordcount": 4250,
                    "timestamp": "2026-11-17T10:00:00Z"},
                   {"title": "Systemd-boot (中文)", "snippet": "#redirect [[zh:Systemd-boot]]"},
                   {"title": "Loader", "snippet": "{{Related|x}} short"},
                   {"title": "EFI", "snippet": 'the <span class="searchmatch">systemd-boot</span> manager is a UEFI boot manager',
                    "sectiontitle": "Boot managers"}]}}
    hits, total, notes, suggestions = ss.feeds.parse_mediawiki(data, method("mediawiki", api="https://wiki.e.org/api.php"), 10)
    assert [h.title for h in hits] == ["Systemd-boot", "Loader", "EFI § Boot managers"]
    assert hits[0].url == "https://wiki.e.org/title/Systemd-boot" and hits[0].snippet == "4250 words" and hits[0].date == "2026-11-17"
    assert hits[1].snippet == "A loader is a program."
    assert hits[2].url == "https://wiki.e.org/title/EFI#Boot_managers" and "systemd-boot manager" in hits[2].snippet
    assert total == 10 and suggestions == ["systemd boot"] and "2 redirect pages" in notes[0]
    with pytest.raises(ss.models._Drift):
        ss.feeds.parse_mediawiki({"error": {"code": "readapidenied", "info": "private"}}, method("mediawiki"), 5)
    assert ss.feeds.wikitext_plain("[[Category:X]] see [[Boot loader|loaders]] and '''bold''' {{Note|x}}") == "see loaders and bold"


def test_parse_wordpress_woo_shopify_rtd():
    posts = [{"link": "https://n.org/a/", "title": {"rendered": "Chat&shy;kontrolle"}, "excerpt": {"rendered": "<p>Text</p>"},
              "date": "2026-10-02T10:00:00"}]
    (h,), *_ = ss.feeds.parse_wp_posts(posts, method("wp_posts"), 10)
    assert (h.title, h.snippet, h.date) == ("Chat\xadkontrolle", "Text", "2026-10-02")
    with pytest.raises(ss.models._Drift):
        ss.feeds.parse_wp_posts({"code": "rest_no_route", "message": "No route"}, method("wp_posts"), 5)
    woo = [{"name": "Mug", "permalink": "https://s.org/p/mug/", "prices": {"price": "1999", "currency_code": "EUR",
                                                                          "currency_minor_unit": 2},
            "is_in_stock": True, "short_description": "<p>Big mug</p>"}]
    (h,), *_ = ss.feeds.parse_woo(woo, method("woo_store"), 10)
    assert h.snippet == "19.99 EUR, in stock: Big mug"
    shop = {"resources": {"results": {"products": [{"title": "Wool Runner", "url": "/products/wr?_pos=1&_sid=x&_ss=r",
                                                    "price": "110.00", "vendor": "Allbirds", "type": "Shoes", "body": "<p>Soft</p>"}],
                                      "articles": [{"title": "News", "url": "/blogs/news/a", "published_at": "2025-08-05T00:00:00Z"}]}}}
    hits, *_ = ss.feeds.parse_shopify(shop, method("shopify", "https://a.com/search/suggest.json?q={searchTerms}", currency="USD"), 10)
    assert hits[0].url == "https://a.com/products/wr" and hits[0].snippet == "110.00 USD, Allbirds, Shoes: Soft"
    assert hits[1].snippet == "article" and hits[1].date == "2025-08-05"
    rtd = {"count": 31, "results": [{"title": "Quickstart", "domain": "https://r.io", "path": "/en/latest/q.html",
                                     "blocks": [{"id": "timeouts", "title": "Timeouts", "content": "Requests waits",
                                                 "highlights": {"content": ["you can tell <span>requests</span> to stop"]}}]}]}
    hits, total, *_ = ss.feeds.parse_rtd(rtd, method("rtd"), 10)
    assert hits[0].url == "https://r.io/en/latest/q.html#timeouts" and hits[0].title == "Quickstart › Timeouts"
    assert hits[0].snippet == "you can tell requests to stop" and total == 31


def test_lemmy_hits_reordered_by_fit():
    data = {"posts": [{"post": {"id": 1, "name": "Lemmy release notes", "body": "async"}, "community": {"name": "announce"},
                       "counts": {"score": 112, "comments": 11}},
                      {"post": {"id": 2, "name": "Async Rust runtimes compared"}, "community": {"name": "rust"},
                       "counts": {"score": 26, "comments": 0}}]}
    hits, _, notes, _ = ss.feeds._parsed(method("lemmy", "https://lemmy.world/api/v3/search?q={searchTerms}"), data,
                                   "rust async runtime", 10)
    assert [h.url for h in hits] == ["https://lemmy.world/post/2", "https://lemmy.world/post/1"]
    assert hits[1].snippet.startswith("in announce, 112 points, 11 comments") and "votes" in notes[0]


def test_parse_json_generic():
    data = {"data": {"items": [{"name": "A", "permalink": "/a", "summary": "<b>x</b> y"}, {"name": "no url"}]}}
    hits, *_ = ss.feeds.parse_json(data, method("json", "https://e.org/api/search?q={searchTerms}"), 10)
    assert [(h.title, h.url, h.snippet) for h in hits] == [("A", "https://e.org/a", "x y")]
    with pytest.raises(ss.models._Drift):
        ss.feeds.parse_json({"nothing": 1}, method("json", "https://e.org/"), 5)


# -- local indexes -----------------------------------------------------------------------------------

@pytest.mark.parametrize("word, want", [
    ("caresses", "caress"), ("ponies", "poni"), ("agreed", "agre"), ("hopping", "hop"), ("filing", "file"),
    ("happy", "happi"), ("relational", "relat"), ("generalizations", "gener"), ("configuration", "configur"),
    ("adjustment", "adjust"), ("controll", "control"), ("timeout", "timeout"), ("running", "run")])
def test_porter_stem(word, want):
    assert ss.indexes.stem(word) == want


SPHINX = {
    "docnames": ["index", "library/asyncio-task", "library/asyncio-runner"],
    "titles": ["Docs", "Coroutines and tasks", "Runners"],
    "objnames": {"0": ["py", "function", "Python function"], "1": ["py", "class", "Python class"],
                 "2": ["py", "module", "Python module"]},
    "objects": {"asyncio": [[1, 0, 1, "", "timeout"], [1, 1, 1, "", "Timeout"], [1, 0, 1, "", "timeout_at"], [1, 2, 0, "-", ""]]},
    "alltitles": {"Timeouts": [[1, "timeouts"]], "Running an asyncio Program": [[2, None]]},
    "terms": {"asyncio": [1, 2], "timeout": [1, 2], "run": 2},
    "titleterms": {"task": 1, "runner": 2},
}


def test_sphinx_search():
    hits, total = ss.indexes.sphinx_search(SPHINX, "asyncio.timeout", 5, "https://docs.python.org/3/")
    assert [h.url for h in hits[:2]] == ["https://docs.python.org/3/library/asyncio-task.html#asyncio.timeout",
                                         "https://docs.python.org/3/library/asyncio-task.html#asyncio.Timeout"]
    assert hits[0].snippet == "Python function in “Coroutines and tasks”" and total >= 3
    hits, _ = ss.indexes.sphinx_search(SPHINX, "running timeouts", 5, "https://d.org/", "", "dirhtml")
    assert "https://d.org/library/asyncio-runner/" in [h.url for h in hits]
    # sphinx before 6 wrote its index as a javascript literal
    old = 'Search.setIndex({docnames:["index"],titles:["T"],terms:{"word":0},objects:{}})'
    assert ss.indexes._parse_index("sphinx", old)["docnames"] == ["index"]
    with pytest.raises(ValueError):
        ss.indexes._parse_index("sphinx", "var x = 1")


def test_docs_search_mkdocs_mdbook():
    index = json.dumps({"config": {}, "docs": [
        {"location": "concepts/projects/#lockfile", "title": "The lockfile", "text": "<p>uv creates a <code>uv.lock</code> lockfile</p>"},
        {"location": "", "title": "uv", "text": "fast"},
        {"location": "guides/#x", "title": "Guide", "text": "mentions the lockfile once"}]})
    docs = ss.indexes._parse_index("mkdocs", index)
    hits, total = ss.indexes.docs_search(docs, "lockfile", 5, "https://docs.astral.sh/uv/")
    assert total == 2 and hits[0].url == "https://docs.astral.sh/uv/concepts/projects/#lockfile"
    assert hits[0].snippet == "uv creates a uv.lock lockfile"
    js = 'Object.assign(window.search, {"doc_urls":["intro.html#intro"],"index":{"documentStore":{"docs":{"0":' \
         '{"body":"hello rust","breadcrumbs":"Intro » Hello","id":"0","title":"Hello"}}}}});'
    docs = ss.indexes._parse_index("mdbook", js)
    hits, _ = ss.indexes.docs_search(docs, "rust", 5, "https://b.org/book/")
    assert (hits[0].title, hits[0].url) == ("Intro » Hello", "https://b.org/book/intro.html#intro")


# -- the search, end to end (fetch and the web engines faked) -----------------------------------------

DISCOURSE_HOME = ('<html><head><meta name="generator" content="Discourse 3.5.0">'
                  '<link rel="search" type="application/opensearchdescription+xml" href="/opensearch.xml"></head><body></body></html>')


DISCOURSE_OSD = ('<OpenSearchDescription xmlns="http://a9.com/-/spec/opensearch/1.1/">'
                 '<Url type="text/html" template="https://d.org/search?q={searchTerms}"/></OpenSearchDescription>')


def discourse_answer(title):
    return json.dumps({"posts": [{"id": 1, "username": "a", "blurb": f"about {title}", "post_number": 1, "topic_id": 5}],
                       "topics": [{"id": 5, "title": title, "slug": "s"}], "grouped_search_result": {}})


def test_site_search_ignores_replies_from_before_anonymous_discovery(env, monkeypatch):
    env.serve({"https://d.org/": page("https://d.org/", DISCOURSE_HOME),
               "https://d.org/search.json?q=asyncio": page("u", discourse_answer("asyncio"), ctype="application/json")})

    def lookup():
        return run(ss.site_search(env.rt, "d.org", "asyncio"))

    with monkeypatch.context() as old:
        old.setattr(ss.run, "DOC_VERSION", 2)
        assert lookup().results and lookup().cached
    assert not lookup().cached
    assert lookup().cached


def test_site_search_discourse_and_cached_method(env):
    site = env.serve({
        "https://d.org/": page("https://d.org/", DISCOURSE_HOME),
        "https://d.org/opensearch.xml": page("https://d.org/opensearch.xml", DISCOURSE_OSD, ctype="application/opensearchdescription+xml"),
        "https://d.org/search.json?q=asyncio%20timeout": page("u", discourse_answer("asyncio timeout"), ctype="application/json"),
        "https://d.org/search.json?q=task%20group": page("u", discourse_answer("task group"), ctype="application/json"),
    })
    r = run(ss.site_search(env.rt, "d.org", "asyncio timeout"))
    assert r.how == "discourse json (/search.json)" and r.results[0].url == "https://d.org/t/s/5" and not r.error
    assert r.search_url == "https://d.org/search?q=asyncio%20timeout" and not r.tried
    # the json api was asked before the opensearch html page (better data first)
    assert [u for u, _, _ in site.asked] == ["https://d.org/", "https://d.org/opensearch.xml",
                                            "https://d.org/search.json?q=asyncio%20timeout"]
    # the same query again: the reply comes from the cache, nothing is asked
    again = run(ss.site_search(env.rt, "d.org", "asyncio timeout"))
    assert again.cached and len(site.asked) == 3
    # another query: the method that worked is used at once, no discovery
    other = run(ss.site_search(env.rt, "https://d.org/", "task group"))
    assert other.results[0].title == "task group" and site.asked[-1][0] == "https://d.org/search.json?q=task%20group"
    assert len(site.asked) == 4


def test_site_search_falls_back_to_web_and_remembers_nothing_there(env):
    calls = []

    async def web(rt, query, lang=None, region=None, engines_arg=None, max_results=None, params=None, sites=None, **kw):
        calls.append((query, sites, engines_arg))
        return SearchReply(query=query, lang="en", region="", engines=[], summary="2 results from startpage",
                           results=[Hit(title="A", url="https://plain.org/a"), Hit(title="B", url="https://plain.org/b")])

    env.monkeypatch.setattr(search_mod, "search", web)
    site = env.serve({"https://plain.org/": page("https://plain.org/", "<html><body><p>a plain site</p></body></html>")})
    r = run(ss.site_search(env.rt, "plain.org", "anything"))
    assert r.how.startswith("site: fallback") and [h.url for h in r.results] == ["https://plain.org/a", "https://plain.org/b"]
    assert calls == [("anything", ["plain.org"], ["deep"])]
    assert len(r.tried) == 4 and all("http 404" in t for t in r.tried)
    asked = len(site.asked)
    # every probe said "not here": the next query goes to the web engines at once
    r2 = run(ss.site_search(env.rt, "plain.org", "something else"))
    assert len(site.asked) == asked and r2.results and "none usable here" in r2.tried[0]
    # fresh looks again
    run(ss.site_search(env.rt, "plain.org", "something else", fresh=True))
    assert len(site.asked) > asked


def test_site_search_never_raises_and_caches_no_failure(env, monkeypatch):
    def boom(data, m, n):
        raise RuntimeError("parser bug")

    monkeypatch.setitem(ss.feeds.PARSERS, "discourse", boom)
    env.serve({"https://d.org/": page("https://d.org/", DISCOURSE_HOME),
               "https://d.org/search.json?q=x%20y": page("u", "{}", ctype="application/json")})
    r = run(ss.site_search(env.rt, "d.org", "x y"))
    assert any("internal RuntimeError: parser bug" in t for t in r.tried)
    assert r.error.startswith("no search of d.org answered") and not r.results
    # nothing failed is kept: no reply, no method, and a bug is no "nothing here"
    assert not [k for k in env.rt.cache.data if k.startswith(("sitesearch|v", "sitesearch|method", "sitesearch|none"))]


def test_site_search_walls_are_not_remembered_as_nothing_there(env):
    env.serve({"https://w.org/": page("https://w.org/", "<p>plain</p>"),
               "https://w.org/search?q=q": page("u", status=403, error="blocked: the page is a bot wall ('just a moment')")})
    r = run(ss.site_search(env.rt, "w.org", "q"))
    assert any("bot wall" in t for t in r.tried) and not [k for k in env.rt.cache.data if k.startswith("sitesearch|none")]


def test_a_patch_of_a_name_the_package_does_not_read_fails_at_once(monkeypatch):
    # the package keeps only the names server.py reads (MAX_RESULTS,
    # QUERY_MAX_CHARS, READ_MAX, site_search), and a patch of any other name
    # fails here. ss.MAX_RESULTS = 3 still leaves run's own at 100: patch ss.run
    with pytest.raises(AttributeError):
        monkeypatch.setattr(ss, "DEGRADED_TTL_S", 1)
    with pytest.raises(AttributeError):
        monkeypatch.setattr(ss, "html_hits", None)


def test_site_search_input_errors(env):
    env.serve({})
    assert run(ss.site_search(env.rt, "", "q")).error.startswith("not searched")
    # a site with no readable host is refused in `error`, its next calls included
    for site in ("http://[::1", "https://[::1/x"):
        r = run(ss.site_search(env.rt, site, "rust"))
        assert (r.site, r.error, r.next) == (site, "not searched: Invalid IPv6 URL", [])
    assert run(ss.site_search(env.rt, "e.org", "   ")).error == "empty query: nothing was searched"
    assert "is none of" in run(ss.site_search(env.rt, "e.org", "q", method="nope")).error


def test_site_search_refuses_private_addresses(env, monkeypatch):
    async def vet(url):
        raise net.UnsafeUrl(f"{url}: 127.0.0.1 is a loopback address")

    monkeypatch.setattr(net, "vet_url", vet)
    env.serve({})
    r = run(ss.site_search(env.rt, "localhost.example", "q"))
    assert r.error.startswith("refused:")


def test_site_search_forced_method_and_web(env):
    site = env.serve({"https://f.org/": page("https://f.org/", "<html><body>no markers</body></html>"),
                      "https://f.org/search.json?q=q": page("u", discourse_answer("found"), ctype="application/json")})
    r = run(ss.site_search(env.rt, "f.org", "q", method="discourse"))
    assert r.results and r.results[0].title == "found" and any("usual place" in n for n in r.notes)
    r = run(ss.site_search(env.rt, "f.org", "zz", method="web"))
    assert r.how == "site: fallback (web engines)" and r.error.startswith("the web engines found nothing")
    assert env.web_calls[-1] == ("zz", ["f.org"], ["deep"])
    assert all(u != "https://f.org/search.json?q=zz" for u, _, _ in site.asked)


def test_site_search_reads_web_results_without_a_github_login(env, monkeypatch):
    url = "https://github.com/demo/orchids"
    env.rt.config.GITHUB_AUTH = "gh"
    reads = []

    async def web(rt, query, *args, **kw):
        return SearchReply(query=query, lang="en", region="", engines=[], summary="",
                           results=[Hit(title="orchids", url=url, engines=["google"])])

    async def read(rt, requests, **kw):
        reads.extend((r.url, rt.config.GITHUB_AUTH) for r in requests)
        return [FetchReply(url=r.url, text="orchids") for r in requests]

    monkeypatch.setattr(search_mod, "search", web)
    monkeypatch.setattr(fetch_mod, "fetch_many", read)
    for _ in range(2):
        assert run(ss.site_search(env.rt, "github.com", "orchids", method="web", read=1)).pages
    assert reads == [(url, "none")] * 2 and env.rt.config.GITHUB_AUTH == "gh"


def test_site_search_local_index_and_read(env, monkeypatch):
    index = json.dumps({"docs": [{"location": "a/#lock", "title": "The lockfile", "text": "uv.lock lockfile"}]})
    env.serve({"https://docs.e.org/uv/": page("https://docs.e.org/uv/", '<meta name="generator" content="mkdocs-1.6">'
                                                                       '<script>var base_url = ".";</script>'),
               "https://docs.e.org/uv/search/search_index.json": page("u", index, ctype="application/json")})
    read = []

    async def fetch_many(rt, requests, concurrency=3):
        read.extend(requests)
        return [FetchReply(url=r.url, text="page text", chars_total=9, offset=0, chars_returned=9, truncated=False)
                for r in requests]

    monkeypatch.setattr(fetch_mod, "fetch_many", fetch_many)
    r = run(ss.site_search(env.rt, "docs.e.org/uv/", "lockfile", read=1, focus="auto"))
    assert r.how.startswith("mkdocs") and r.results[0].url == "https://docs.e.org/uv/a/#lock"
    assert [p.url for p in r.pages] == ["https://docs.e.org/uv/a/#lock"] and read[0].focus == "lockfile"


class Rendered(SimpleNamespace):
    pass


def test_site_search_walled_site_goes_to_the_browser(env, monkeypatch):
    phpbb_home = ('<a href="./search.php">s</a><a href="./viewforum.php?f=1">f</a>'
                  'Powered by <a href="https://www.phpbb.com/">phpBB</a>')
    results = ('<div class="search post"><h3><a href="./viewtopic.php?p=9#p9">Re: pico wifi</a></h3>'
               '<div class="content">wifi reconnect</div></div>')
    rendered = []

    async def render(rt, url, lang=None, **kw):
        rendered.append(url)
        return Rendered(url=url, final_url=url, status=200, html=results, body=b"", content_type="text/html", wall="")

    monkeypatch.setattr(browser_mod, "render", render, raising=False)
    site = env.serve({"https://f.org/": page("https://f.org/", phpbb_home, notes=["rendered in a real browser (camoufox, f.org)"])})
    r = run(ss.site_search(env.rt, "f.org", "pico wifi"))
    assert r.results and r.results[0].url == "https://f.org/viewtopic.php?p=9#p9"
    assert any("refuses plain clients" in n for n in r.notes)
    # straight to the browser, without the plain read and its profiles first
    assert rendered == ["https://f.org/search.php?keywords=pico%20wifi&terms=all&sf=all&sr=posts&sk=t&sd=d"]
    assert not [u for u, _, _ in site.asked if "search.php?" in u]
    remembered = [v for k, v in env.rt.cache.data.items() if k.startswith("sitesearch|method")]
    assert remembered and remembered[0]["method"]["extra"].get("browser") is True


def test_browser_reads_json_of_a_walled_site(env, monkeypatch):

    async def render(rt, url, lang=None, **kw):
        if "search.json" in url:
            return Rendered(url=url, final_url=url, status=200, html="", body=discourse_answer("walled").encode(),
                            content_type="application/json", wall="")
        return Rendered(url=url, final_url=url, status=200, html="", body=b"", content_type="", wall="cloudflare")

    monkeypatch.setattr(browser_mod, "render", render, raising=False)
    env.serve({"https://d.org/": page("https://d.org/", DISCOURSE_HOME, notes=["rendered in a real browser (camoufox, d.org)"])})
    r = run(ss.site_search(env.rt, "d.org", "x"))
    assert r.how.startswith("discourse") and r.results[0].title == "walled"
    assert r.search_url == "https://d.org/search?q=x"


# -- regressions: what an attack on the module broke (2026-11-24) ------------------------------------------

PLAIN_HOME = "<html><body>" + "".join(f'<a href="/p{i}">page {i}</a> ' for i in range(5)) + "plain " * 200 + "</body></html>"


def test_wrong_argument_types_never_raise(env):
    env.serve({"https://e.org/": page("https://e.org/", PLAIN_HOME)})
    for kw in (dict(site=123, query="q"), dict(site=["e.org"], query="q"), dict(site="e.org", query=5),
               dict(site="e.org", query=["a", "b"]), dict(site="e.org", query="q", lang=7),
               dict(site="e.org", query="q", method=3), dict(site="e.org", query="q", max_results=float("inf")),
               dict(site="e.org", query="q", read=float("nan")), dict(site="e.org", query="q", read=1, focus=["a"]),
               dict(site="e.org", query="q", fresh="false"), dict(site=None, query=None)):
        r = run(ss.site_search(env.rt, **kw))
        assert isinstance(r, ss.models.SiteSearchReply)
    assert run(ss.site_search(env.rt, 123, "q")).error.startswith("not searched")
    assert "is no number" in run(ss.site_search(env.rt, "e.org", "q", max_results=float("inf"))).error
    assert run(ss.site_search(env.rt, "e.org", ["a", "b"])).query == "a b"
    assert "is none of" in run(ss.site_search(env.rt, "e.org", "q", method=3)).error


def test_query_cut_control_characters_and_lang_checked(env):
    asked = []
    site = env.serve({"https://e.org/": page("https://e.org/", PLAIN_HOME)})
    r = run(ss.site_search(env.rt, "e.org", "word " * 20000, lang="../../x"))
    assert len(r.query) <= ss.QUERY_MAX_CHARS and any("cut to its first" in n for n in r.notes)
    assert any("no iso 639-1 code" in n for n in r.notes)
    assert all(len(u) < 2000 for u, _, _ in site.asked)
    asked.append(run(ss.site_search(env.rt, "e.org", "a\x00b\x07c")).query)
    assert asked == ["a b c"]


def test_target_keys_versions_ports_and_bad_hosts():
    # one key per docs version: /3.12/ and /3.13/ are two indexes
    assert ss.site.target("docs.python.org/3.12/").key == "docs.python.org/3.12"
    assert ss.site.target("docs.python.org/3.13/library/").key == "docs.python.org/3.13"
    assert ss.site.target("e.org/v1.2/docs/").key == "e.org/v1.2"
    assert ss.site.target("e.org:8080/").key == "e.org:8080" and ss.site.target("e.org/").key == "e.org"
    assert ss.site.target("e.org/index.php").key == "e.org" and ss.site.target("e.org/forum.php?x=1").key == "e.org"
    for bad in ("discuss.python.org foo", "a" * 64 + ".org", "e..org", "{x}.e.org"):
        with pytest.raises(ValueError):
            ss.site.target(bad)


def test_addresses_are_their_own_site():
    # 10.184.216.34 and 93.184.216.34 shared "184.216.34": a page on a public
    # address could point a template at a private one as "the same site"
    assert not ss.site._same_registrable("http://10.184.216.34/s?q=x", "https://93.184.216.34")
    assert ss.site._same_registrable("https://forum.e.co.uk/x", "https://www.e.co.uk")


def test_clean_url_keeps_other_parameters_as_written():
    url = "https://4pda.to/forum/index.php?showtopic=1&s=0123456789abcdef0123456789abcdef&hl=%EF%F0%EE"
    assert ss.htmlhits.clean_url(url) == "https://4pda.to/forum/index.php?showtopic=1&hl=%EF%F0%EE"
    assert ss.feeds._clean_shop_url("https://s.com/p?a=%EF&_pos=1&b=x+y") == "https://s.com/p?a=%EF&b=x+y"


def test_one_container_of_many_links_is_read_fast_and_capped():
    links = "".join(f'<a href="/t/{i}">wifi topic number {i}</a> ' for i in range(5000))
    html = f"<html><head><title>wifi</title></head><body><div>{links}</div></body></html>"
    started = time.monotonic()
    hits, why = ss.htmlhits.html_hits(html, "https://f.org/s?q=wifi", "wifi", ["f.org"])
    assert time.monotonic() - started < 3  # 18 s before: the container's text read again per link
    assert len(hits) == ss.htmlhits.HTML_HITS_MAX and "first 200" in why


def test_algolia_config_is_bounded_on_a_big_bundle():
    started = time.monotonic()
    cfg = ss.platforms.algolia_config('appId:"ABCDEFGH12",' * 400_000)
    assert cfg == {"app_id": "ABCDEFGH12"} and time.monotonic() - started < 5  # 153 s before


def test_readers_never_crash_on_malformed_json():
    import random
    random.seed(7)
    pool = [None, 0, 1, -1, 1.5, True, "", "x", "https://e.org/a", "/rel", 10 ** 30, [], {}]
    keys = ["posts", "topics", "grouped_search_result", "query", "search", "general", "searchinfo", "redirects", "pages",
            "error", "code", "results", "resources", "products", "url", "title", "name", "permalink", "prices", "price",
            "currency_minor_unit", "data", "attributes", "relationships", "mostRelevantPost", "included", "hits",
            "hierarchy", "_snippetResult", "statuses", "accounts", "hashtags", "post", "community", "counts", "topic",
            "pid", "topic_id", "id", "slug", "docs", "doc_urls", "index", "documentStore", "docnames", "titles",
            "objects", "objnames", "alltitles", "terms", "titleterms", "facets", "blocks", "html_url", "web_url"]

    def shape(depth=0):
        r = random.random()
        if depth > 3 or r < 0.3:
            return random.choice(pool)
        if r < 0.6:
            return [shape(depth + 1) for _ in range(random.randint(0, 4))]
        return {random.choice(keys): shape(depth + 1) for _ in range(random.randint(0, 6))}

    methods = [ss.models.Method(k, k, k, "https://e.org/api?q={searchTerms}", extra={"base": "https://e.org"}) for k in ss.feeds.PARSERS]
    for _ in range(3000):
        data = shape()
        data = random.choice([data, {"posts": data}, {"query": {"search": data, "general": shape()}}, {"data": data},
                              {"resources": {"results": data}}, {"results": data}, {"hits": data}, [data]])
        for m in methods:
            try:
                hits, *_ = ss.feeds._parsed(m, data, "wifi topic", 20)
            except ss.models._Drift:
                continue
            assert all(isinstance(h, ss.models.SiteHit) for h in hits)
        for kind in ("mkdocs", "mdbook", "ghost", "jsonindex"):
            try:
                ss.indexes.docs_search(ss.indexes._docs(kind, data), "wifi", 5, "https://e.org/")
            except ValueError:
                pass
        if isinstance(data, dict):
            ss.indexes.sphinx_search({"docnames": ["a"], **data}, "wifi topic", 5, "https://e.org/")
            ss.run.docsearch_filters(data, "en")
        try:
            ss.platforms.algolia_hits(data, 5)
        except ss.models._Drift:
            pass


def test_deep_json_and_endless_numbers_are_answers_not_crashes():
    deep = "[" * 100_000 + "]" * 100_000
    for parse in (lambda: ss.run._json(deep), lambda: ss.indexes._parse_index("mkdocs", deep),
                  lambda: ss.indexes._parse_index("sphinx", "Search.setIndex(" + deep + ")")):
        with pytest.raises(ValueError):
            parse()
    # 10 ** a server's number never ends: the minor units are bounded
    (h,), *_ = ss.feeds.parse_woo([{"name": "M", "permalink": "https://s.org/m",
                              "prices": {"price": "1999", "currency_minor_unit": 10 ** 30}}], method("woo_store"), 5)
    assert h.title == "M" and "1999" not in h.snippet


def test_doctype_after_a_long_comment_is_still_seen():
    bomb = ('<?xml version="1.0"?><!-- ' + "x" * 30000 + ' --><!DOCTYPE r [<!ENTITY a "aaaa">]>'
            '<rss><channel><item><title>&a;</title><link>https://e.org/a</link></item></channel></rss>')
    assert ss.opensearch.has_dtd(bomb.split("?>", 1)[1]) and ss.feeds.rss_hits(bomb, "https://e.org/") == ([], False)
    assert not ss.opensearch.has_dtd("<!-- x --><rss/>")


def test_mdbook_index_inside_json_parse():
    # mdbook 0.4.4x: JSON.parse('...') with the string's \\ and \' escapes (doc.rust-lang.org/book)
    inner = json.dumps({"doc_urls": ["ch04-01.html#what-is-ownership"], "index": {"documentStore": {"docs": {
        "0": {"body": "it's ownership: a \\ path", "breadcrumbs": "Ownership » What is it", "title": "x"}}}}})
    js = "window.search = Object.assign(window.search, JSON.parse('" + inner.replace("\\", "\\\\").replace("'", "\\'") + "'));"
    docs = ss.indexes._parse_index("mdbook", js)
    assert docs[0].text == "it's ownership: a \\ path" and docs[0].url == "ch04-01.html#what-is-ownership"
    home = '<!-- Book generated using mdBook --><script>window.path_to_searchindex_js = "searchindex-52b0e2b4.js";' \
           'var path_to_root = "";</script>'
    assert ss.platforms.detect(home, "https://doc.rust-lang.org/book/", "https://doc.rust-lang.org")[0].url == \
        "https://doc.rust-lang.org/book/searchindex-52b0e2b4.js"


def test_flarum_slug_that_holds_its_id_and_no_script_text():
    data = {"data": [{"id": "22316", "attributes": {"title": "Dark mode", "slug": "22316-dark-mode", "commentCount": 2},
                      "relationships": {"mostRelevantPost": {"data": {"id": "9"}}}},
                     {"id": "7", "attributes": {"title": "Old", "slug": "old-slug"}}],
            "included": [{"type": "posts", "id": "9", "attributes": {
                "contentHtml": "<p>use the toggle</p><script>if(window.hljsLoader){x()}</script>"}}]}
    hits, *_ = ss.feeds.parse_flarum(data, method("flarum", "https://discuss.flarum.org/api/discussions?q=x"), 10)
    assert [h.url for h in hits] == ["https://discuss.flarum.org/d/22316-dark-mode", "https://discuss.flarum.org/d/7-old-slug"]
    assert hits[0].snippet == "2 comments: use the toggle"


def test_platforms_told_by_markup_not_by_words():
    # a nodebb topic about xenforo, a ghost blog linking its merch shop, a post about woocommerce and docsearch
    nodebb = ('<html><head><meta name="generator" content="NodeBB"></head><body><a href="/topic/7103/x">'
              'Anyone familiar with Xenforo&#x27;s Resource Manager?</a></body></html>')
    assert "xenforo" not in [m.family for m in ss.platforms.detect(nodebb, "https://c.org/", "https://c.org")]
    ghost = ('<meta name="generator" content="Ghost 6.0"><a href="https://404media.myshopify.com/">Merch</a>'
             '<a href="https://cdn.shopify.com/s/files/x.jpg">pic</a>')
    assert ss.platforms.detect(ghost, "https://g.org/", "https://g.org") == []
    blog = ('<meta name="generator" content="WordPress 6.6"><p>we moved our woocommerce shop and tried docsearch '
            'and xenforo</p><img src="https://other.org/wp-content/a.png">')
    assert [m.family for m in ss.platforms.detect(blog, "https://b.org/", "https://b.org")] == ["wordpress"] * 3
    assert ss.platforms.detect('<img src="https://other.org/wp-content/a.png"><p>hi</p>', "https://b.org/", "https://b.org") == []
    shop = '<link href="//www.allbirds.com/cdn/shop/t/4159/assets/theme.css" rel="stylesheet">'
    assert ss.platforms.detect(shop, "https://www.allbirds.com/", "https://www.allbirds.com")[0].family == "shopify"
    assert "order_by=star_count" in ss.platforms.detect('<meta property="og:site_name" content="GitLab">', "https://gitlab.com/",
                                              "https://gitlab.com")[0].url


def test_a_link_that_searches_elsewhere_is_no_result():
    # python.org's results page offers "search the docs" with the query in its url
    html = ('<html><head><title>Search Python.org</title></head><body><form><input name="q" value="pyconde 2026"></form>'
            '<ul class="list-recent-events"><li><h3><a href="/psf/records/board/resolutions">PSF Board Resolutions</a></h3>'
            '<p>...pyconde 2026 meeting...</p></li></ul>'
            '<p><a href="https://docs.python.org/3/search.html?q=pyconde%202026">Python language documentation</a></p>'
            '<p><a href="/blog/x?highlight=pyconde">PyConDE 2026 announced at last</a></p></body></html>')
    hits, _ = ss.htmlhits.html_hits(html, "https://www.python.org/search/?q=pyconde+2026", "pyconde 2026", ["python.org", "www.python.org"])
    assert [h.url for h in hits] == ["https://www.python.org/psf/records/board/resolutions", "https://www.python.org/blog/x?highlight=pyconde"]


def test_highlights_do_not_split_words():
    html = ('<html><head><title>Search: attachment</title></head><body><div class="topic_details">'
            '<h5><a href="/index.php?topic=5.msg9#msg9"><strong class="highlight">Attachment</strong>s can\'t be downloaded</a>'
            '</h5></div><div class="topic_details"><h5><a href="/index.php?topic=6.msg3#msg3">'
            '<span class="highlight">Attachment</span> upload</a></h5></div></body></html>')
    hits, _ = ss.htmlhits.html_hits(html, "https://www.simplemachines.org/community/index.php?action=search2", "attachment",
                           ["www.simplemachines.org"])
    assert [h.title for h in hits] == ["Attachments can't be downloaded", "Attachment upload"]


def test_known_markup_that_names_nothing_of_the_query_is_no_answer(env):
    home = '<html><head><meta name="generator" content="WordPress 6.6"></head><body>' + PLAIN_HOME + "</body></html>"
    nothing = ('<html><head><title>You searched for zzqx - Blog</title></head><body><h1>Nothing Found</h1>'
               '<article><h2 class="entry-title"><a href="https://w.org/a/">A post about cats</a></h2><p>cats</p></article>'
               '<article><h2 class="entry-title"><a href="https://w.org/b/">Another post about dogs</a></h2></article>'
               '</body></html>')
    env.serve({"https://w.org/": page("https://w.org/", home), "https://w.org/?s=zzqx": page("u", nothing)})
    r = run(ss.site_search(env.rt, "w.org", "zzqx", method="wordpress"))
    assert not r.results and not [k for k in env.rt.cache.data if k.startswith("sitesearch|method")]


CHALLENGE = ("<html><head><title>Client Challenge</title></head><body><noscript>JavaScript is disabled in your browser. "
             "Please enable JavaScript to proceed.</noscript><div id='app'></div>"
             "<script src='/_fs-ch-1T1wmsGaOgGaSxcX/script.js'></script></body></html>")


def test_challenge_pages_are_walls_not_nothing_here(env):
    # pypi answered every search with a javascript challenge and http 200
    # (2026-11-24): every probe "ignored the query", and the site was
    # remembered as having no search; the web answer is kept briefly only
    async def web(rt, query, lang=None, region=None, engines_arg=None, max_results=None, params=None, sites=None, **kw):
        return SearchReply(query=query, lang="en", region="", engines=[], summary="1 result",
                           results=[Hit(title="curl_cffi", url="https://p.org/project/curl-cffi/")])

    env.monkeypatch.setattr(search_mod, "search", web)
    env.serve({"https://p.org/": page("https://p.org/", PLAIN_HOME), **{
        u: page(u, CHALLENGE) for u in ("https://p.org/search?q=curl", "https://p.org/search?query=curl",
                                        "https://p.org/?s=curl", "https://p.org/search/?q=curl")}})
    r = run(ss.site_search(env.rt, "p.org", "curl"))
    assert r.results and all("bot wall or javascript challenge" in t for t in r.tried if "real browser" not in t)
    # the browser, which passes most challenges, was tried too (the offline fixture has none)
    assert any(t.endswith("no real browser in the offline tests") for t in r.tried)
    assert not [k for k in env.rt.cache.data if k.startswith("sitesearch|none")]
    (entry,) = [v for k, v in env.rt.cache.data.items() if k.startswith("sitesearch|v")]
    assert entry["ttl"] == ss.run.DEGRADED_TTL_S and any("15 min only" in n for n in r.notes)
    # the same probes answering 404 are settled: kept the full time, and the site's "none" remembered
    env.rt.cache.data.clear()
    env.serve({"https://p.org/": page("https://p.org/", PLAIN_HOME)})
    run(ss.site_search(env.rt, "p.org", "curl"))
    assert [v["ttl"] for k, v in env.rt.cache.data.items() if k.startswith("sitesearch|v")] == [ss.run.RESULT_TTL_S]
    assert [k for k in env.rt.cache.data if k.startswith("sitesearch|none")]


def test_a_sign_in_page_is_no_wall_and_settles_the_search(env, monkeypatch):
    # community.nodebb.org (2026-11-24): its api answers 401, its search page is a
    # sign-in page carrying cloudflare's challenge-platform script, the browser
    # lands on /login: a guest never searches there, which is no wall to retry
    signin = ('<html><head><title>Login | NodeBB</title><script src="/cdn-cgi/challenge-platform/scripts/jsd/main.js">'
              '</script></head><body><form><input name="username"></form><p>This site is protected by reCAPTCHA</p>'
              '</body></html>')
    assert ss.htmlhits.challenge(signin) == "" and ss.htmlhits.challenge(CHALLENGE) == "client challenge"

    async def render(rt, url, lang=None, **kw):
        return Rendered(url=url, final_url="https://c.org/login", status=200, html="", body=b"", content_type="",
                        wall="a sign-in page (https://c.org/login)")

    monkeypatch.setattr(browser_mod, "render", render, raising=False)
    home = ('<html><head><meta name="generator" content="NodeBB"></head><body>' + PLAIN_HOME +
            '<script>var config = {"relative_path":""};</script></body></html>')
    env.serve({"https://c.org/": page("https://c.org/", home),
               "https://c.org/api/search?term=x&in=titlesposts": page("u", status=401, error="http 401"),
               **{u: page(u, signin) for u in ("https://c.org/search?q=x", "https://c.org/search?query=x",
                                                "https://c.org/?s=x", "https://c.org/search/?q=x")}})
    r = run(ss.site_search(env.rt, "c.org", "x"))
    assert not any("bot wall" in t for t in r.tried)
    assert [k for k in env.rt.cache.data if k.startswith("sitesearch|none")]


def test_a_cached_degraded_reply_expires_on_its_own_ttl(env):
    stale = {"stored": time.time() - ss.run.DEGRADED_TTL_S - 5, "ttl": ss.run.DEGRADED_TTL_S,
             "reply": ss.models.SiteSearchReply(site="https://e.org/", query="q", results=[ss.models.SiteHit(title="a", url="https://e.org/a")]
                                         ).model_dump()}
    assert ss.run._cached_reply(stale) is None
    assert ss.run._cached_reply({**stale, "stored": time.time()}).cached
    assert ss.run._cached_reply({"reply": "junk"}) is None and ss.run._cached_reply(None) is None


def test_json_api_behind_a_challenge_goes_to_the_browser(env, monkeypatch):
    rendered = []

    async def render(rt, url, lang=None, **kw):
        rendered.append((url, kw.get("budget_s")))
        return Rendered(url=url, final_url=url, status=200, html="", body=discourse_answer("behind").encode(),
                        content_type="application/json", wall="")

    monkeypatch.setattr(browser_mod, "render", render, raising=False)
    home = DISCOURSE_HOME.replace("<body></body>", "<body>" + PLAIN_HOME + "</body>")
    env.serve({"https://d.org/": page("https://d.org/", home), "https://d.org/search.json?q=x": page("u", CHALLENGE)})
    r = run(ss.site_search(env.rt, "d.org", "x"))
    assert r.results[0].title == "behind" and rendered[0][0] == "https://d.org/search.json?q=x"
    # the render is bounded by what is left of the own search, not its own minute
    assert 0 < rendered[0][1] <= ss.run.OWN_SEARCH_S


def test_suggestions_that_fail_never_lose_the_reply(env):
    async def web(rt, query, lang=None, region=None, engines_arg=None, max_results=None, params=None, sites=None, **kw):
        return SearchReply(query=query, lang="en", region="", engines=[], summary="1 result",
                           results=[Hit(title="A", url="https://s.org/a")])

    env.monkeypatch.setattr(search_mod, "search", web)
    home = ('<html><head><link rel="search" type="application/opensearchdescription+xml" href="/os.xml"></head>'
            '<body>' + PLAIN_HOME + '</body></html>')
    osd = ('<OpenSearchDescription><Url type="application/x-suggestions+json" template="https://s.org/sug?q={searchTerms}"/>'
           '</OpenSearchDescription>')
    env.serve({"https://s.org/": page("https://s.org/", home), "https://s.org/os.xml": page("u", osd),
               "https://s.org/sug?q=abc": page("u", "[" * 50000 + "]" * 50000, ctype="application/json")})
    r = run(ss.site_search(env.rt, "s.org", "abc"))
    assert r.results and not r.error and any("suggestions: not json" in t for t in r.tried)


def test_a_cached_method_that_is_gone_is_dropped(env):
    site = env.serve({"https://m.org/": page("https://m.org/", PLAIN_HOME)})
    m = ss.models.Method("discourse", "discourse", "discourse json (/search.json)", "https://m.org/search.json?q={searchTerms}", 10)
    env.rt.cache.data[f"sitesearch|method|v{ss.run.METHOD_VERSION}|m.org"] = {"method": asdict(m), "suggest": "", "found": 0}
    run(ss.site_search(env.rt, "m.org", "one"))
    asked = len(site.asked)
    run(ss.site_search(env.rt, "m.org", "two"))
    # it 404s: dropped with the site's "none" remembered, so the next query asks the site nothing
    assert len(site.asked) == asked


def test_a_forced_method_is_not_remembered_for_auto(env):
    home = ('<html><head><meta name="generator" content="Discourse 3.5"></head><body>' + PLAIN_HOME +
            '<form action="/search" method="get"><input name="q" type="search"></form></body></html>')
    results = ('<html><head><title>search: tea</title></head><body><ul><li><a href="/t/tea-1">tea one with a long title</a>'
               ' about tea</li><li><a href="/t/tea-2">tea two with a long title</a> about tea</li></ul></body></html>')
    env.serve({"https://f.org/": page("https://f.org/", home), "https://f.org/search?q=tea": page("u", results)})
    r = run(ss.site_search(env.rt, "f.org", "tea", method="form"))
    assert r.how.startswith("the site's search form") and not [k for k in env.rt.cache.data if k.startswith("sitesearch|method")]


MYBB_WALL = ("<h1></h1>\n<p>Please refresh to continue.</p><script>\n    setTimeout(\n        () => window.location.reload(),\n"
             "        50,\n    );\n</script>")


def test_a_wall_homepage_is_read_in_the_browser_or_its_probes_count_for_nothing(env, monkeypatch):
    # community.mybb.com served a 358-character reload page as its homepage (2026-11-24):
    # searched blind, its 404s made it "a site without search" for 6 h
    mybb = ('<html><head><script src="https://community.mybb.com/jscripts/general.js?ver=1839"></script></head><body>'
            + PLAIN_HOME + "</body></html>")
    env.serve({"https://community.mybb.com/": page("https://community.mybb.com/", MYBB_WALL)})
    r = run(ss.site_search(env.rt, "community.mybb.com", "upgrade"))
    assert any("looked for blind" in n for n in r.notes) and not [k for k in env.rt.cache.data if k.startswith("sitesearch|none")]
    asked = []

    async def render(rt, url, lang=None, **kw):
        asked.append(url)
        return Rendered(url=url, final_url=url, status=200, html=mybb, body=b"", content_type="text/html", wall="")

    monkeypatch.setattr(browser_mod, "render", render, raising=False)
    r = run(ss.site_search(env.rt, "community.mybb.com", "upgrade", fresh=True))
    assert asked[0] == "https://community.mybb.com/" and any("search.php?action=do_search" in u for u in asked)
    assert any("opened in the real browser" in n for n in r.notes)


def test_a_redirect_to_another_site_is_followed_and_said(env):
    calls = []

    async def web(rt, query, lang=None, region=None, engines_arg=None, max_results=None, params=None, sites=None, **kw):
        calls.append(sites)
        return SearchReply(query=query, lang="de", region="", engines=[], summary="0", results=[])

    env.monkeypatch.setattr(search_mod, "search", web)
    home = '<html><head><meta name="generator" content="Discourse 3.5"></head><body>' + PLAIN_HOME + "</body></html>"
    site = env.serve({"https://bücher.de/": page("https://bücher.de/", home, via="https://www.buecher.de/")})
    r = run(ss.site_search(env.rt, "bücher.de", "kafka"))
    assert any("redirects to www.buecher.de" in n for n in r.notes)
    assert "https://www.buecher.de/search.json?q=kafka" in [u for u, _, _ in site.asked]
    assert calls == [["bücher.de", "www.buecher.de"]]


def test_a_redirect_within_the_site_keeps_its_address(env):
    # gitlab.com sends a guest's homepage to about.gitlab.com; its api stays at home
    about = ('<html><head><meta property="og:site_name" content="GitLab"></head><body>' + PLAIN_HOME + "</body></html>")
    answer = json.dumps([{"name_with_namespace": "a / term", "web_url": "https://gitlab.com/a/term", "star_count": 9}])
    site = env.serve({"https://gitlab.com/": page("https://gitlab.com/", about, via="https://about.gitlab.com/"),
                      "https://gitlab.com/api/v4/projects?search=term&per_page=20&order_by=star_count&sort=desc&simple=true":
                          page("u", answer, ctype="application/json")})
    r = run(ss.site_search(env.rt, "gitlab.com", "term"))
    assert r.how == "gitlab api (projects)" and r.results[0].snippet.startswith("9 stars")
    assert not any("redirects to" in n for n in r.notes) and len(site.asked) == 2


# gitflic.ru's front page for guests and one of its app pages (/public/project),
# cut to their markers (2026-11-28): the front page names gitflic and has
# classes of gitflic's own ui (gf-counted-input), the app pages its icon font
GITFLIC_FRONT = ('<html><head><meta property="og:title" content="Облачный сервис хранения репозиториев исходного '
                 'кода GitFlic"></head><body><input class="gf-counted-input form-control" name="name"></body></html>')
GITFLIC_APP = ('<html><head><title>Проекты GitFlic</title><link href="/static/css/gf-icons-font.css?v=5.3.0" '
               'rel="stylesheet"></head><body><a class="navbar-main__logo" href="/"><i class="gf-icon '
               'gf-icon-gf-logo-with-text"></i></a><form class="header__search" method="get" action="/search/project">'
               '<input name="q" type="search"></form></body></html>')


def test_site_search_knows_gitflic_by_its_own_ui_and_reads_its_project_search(env):
    # the api answers a browser's accept with xml, as application/xhtml+xml
    answer = (PAGES / "gitflic" / "search.xml").read_text(encoding="utf-8")
    api = ("https://gitflic.ru/api/search/project?q=%D1%82%D0%B5%D0%BB%D0%B5%D0%B3%D1%80%D0%B0%D0%BC%20%D0%B1%D0%BE%D1%82"
           "&page=0&size=20&sort=score&direction=DESC")
    site = env.serve({"https://gitflic.ru/": page("https://gitflic.ru/", GITFLIC_FRONT),
                      api: page(api, answer, ctype="application/xhtml+xml")})
    r = run(ss.site_search(env.rt, "gitflic.ru", "телеграм бот"))
    assert r.how == "gitflic api (search/project)" and r.total == 17
    assert [(h.title, h.url, h.snippet) for h in r.results] == [
        ("cactusmanres/telegram_bot_calendar", "https://gitflic.ru/project/cactusmanres/telegram_bot_calendar",
         "0 stars, Python, updated 8 months ago: Телеграм Бот с функцией календаря"),
        ("ramanzes/project3_tel_bot", "https://gitflic.ru/project/ramanzes/project3_tel_bot",
         "0 stars, Markdown, updated 2 years ago: телеграм бот полный, обработка фото, с gui админ панелью на сервере"),
        ("azhale/antispam-bot", "https://gitflic.ru/project/azhale/antispam-bot",
         "0 stars, Python, updated 1 month ago: Телеграм бот, который показывает капчу, пример или квиз для отсеивания "
         "ботов.")]
    assert r.search_url == ("https://gitflic.ru/search/project?q=%D1%82%D0%B5%D0%BB%D0%B5%D0%B3%D1%80%D0%B0%D0%BC%20"
                            "%D0%B1%D0%BE%D1%82")
    assert [u for u, _, _ in site.asked] == ["https://gitflic.ru/", api]
    # a server of its own is known by gitflic's app pages; neither its name
    # nor a class like its own alone is gitflic
    (m,) = ss.run._gitflic(GITFLIC_APP, "https://git.example.org")
    assert m.url == ("https://git.example.org/api/search/project?q={searchTerms}&page=0&size={count}&sort=score"
                     "&direction=DESC")
    assert ss.run._gitflic("<p>we moved from GitFlic to codeberg</p>", "https://b.org") == []
    assert ss.run._gitflic('<i class="gf-icon gf-icon-star"></i>', "https://b.org") == []
    with pytest.raises(ss.models._Drift):
        ss.feeds.gitflic_hits("<rss><channel></channel></rss>", "https://gitflic.ru/")


def test_a_host_that_does_not_answer_stops_the_tries(env):
    dead = page("u", status=None, error="network error, worth a retry later: Timeout: curl: (28) Connection timed out")
    site = env.serve({"https://slow.org/": page("https://slow.org/", PLAIN_HOME), **{
        u: dead for u in ("https://slow.org/search?q=x", "https://slow.org/search?query=x")}})
    r = run(ss.site_search(env.rt, "slow.org", "x"))
    assert [u for u, _, _ in site.asked] == ["https://slow.org/", "https://slow.org/search?q=x"]
    assert "did not answer" in r.error or "did not answer" in r.how or r.tried


def test_results_without_a_usable_address_are_counted_out():
    hits, note = ss.feeds.usable([ss.models.SiteHit(title="a", url="/docs/intro"), ss.models.SiteHit(title="b", url="javascript:alert(1)"),
                            ss.models.SiteHit(title="c", url="")], "https://d.io/")
    assert [h.url for h in hits] == ["https://d.io/docs/intro"] and note.startswith("2 results without a web address")


def test_the_call_ends_within_its_deadline(env, monkeypatch):
    # a slow site, slow engines and read=3 ran 240 s (2026-11-24); every
    # step now gets what is left of CALL_DEADLINE_S, the pages included
    # 3 s of work: CALL_DEADLINE_S less the reply's share (search.CALL_REPLY_S)
    monkeypatch.setattr(env.rt.config, "CALL_DEADLINE_S", 3.0 + ss.run.search_mod.CALL_REPLY_S)
    for name, value in (("OWN_SEARCH_S", 1.6), ("WEB_MIN_S", 0.6), ("PAGES_MIN_S", 0.5), ("STEP_MIN_S", 0.05)):
        monkeypatch.setattr(ss.run, name, value)
    limits, names = [], set()

    async def slow_fetch(rt, url, lang=None, max_chars=None, offset=0, raw=False, focus=None, rescue=True, route=None,
                         fresh=False):
        limits.append(rt.config.FETCH_DEADLINE_S)
        names.add(fetch_mod.limit_name(rt.config, "FETCH_DEADLINE_S"))
        if url.endswith("/"):
            return page(url, PLAIN_HOME)
        await asyncio.sleep(30)

    async def slow_web(rt, query, lang=None, region=None, engines_arg=None, max_results=None, params=None, sites=None, **kw):
        limits.append(rt.config.SEARCH_ENGINE_DEADLINE_S)
        names.add(fetch_mod.limit_name(rt.config, "SEARCH_ENGINE_DEADLINE_S"))
        return SearchReply(query=query, lang="en", region="", engines=[], summary="1", results=[Hit(title="A", url="https://s.org/a")])

    async def slow_many(rt, requests, concurrency=3):
        limits.append(rt.config.FETCH_MANY_DEADLINE_S)
        names.update(fetch_mod.limit_name(rt.config, n) for n in ("FETCH_MANY_DEADLINE_S", "FETCH_DEADLINE_S"))
        await asyncio.sleep(30)

    monkeypatch.setattr(fetch_mod, "fetch", slow_fetch)
    monkeypatch.setattr(search_mod, "search", slow_web)
    monkeypatch.setattr(fetch_mod, "fetch_many", slow_many)
    started = time.monotonic()
    r = run(ss.site_search(env.rt, "s.org", "x", read=3))
    assert time.monotonic() - started < 3.6
    assert r.results and any("stopped after" in t for t in r.tried) and any("could not be read within" in n for n in r.notes)
    # the nested steps were handed the time left, not their own minutes, and their messages say so
    assert limits and max(limits) < 3
    assert names == {"what was left of site_search's 3s"}
    assert not [v for k, v in env.rt.cache.data.items() if k.startswith("sitesearch|v") and v["ttl"] != ss.run.DEGRADED_TTL_S]


def test_a_cancelled_call_is_cancelled_and_caches_nothing(env, monkeypatch):
    started = asyncio.Event()

    async def slow_fetch(rt, url, lang=None, max_chars=None, offset=0, raw=False, focus=None, rescue=True, route=None,
                         fresh=False):
        if url.endswith("/"):
            return page(url, PLAIN_HOME)
        started.set()
        await asyncio.sleep(30)

    monkeypatch.setattr(fetch_mod, "fetch", slow_fetch)

    async def go():
        task = asyncio.ensure_future(ss.site_search(env.rt, "s.org", "x"))
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    run(go())
    assert not [k for k in env.rt.cache.data if k.startswith("sitesearch|")]


def test_pages_share_the_room_the_results_leave(env, monkeypatch):
    shares = []

    async def fetch_many(rt, requests, concurrency=3):
        shares.extend(r.max_chars for r in requests)
        return [FetchReply(url=r.url, text="t", chars_total=1, offset=0, chars_returned=1, truncated=False) for r in requests]

    monkeypatch.setattr(fetch_mod, "fetch_many", fetch_many)
    hits = [ss.models.SiteHit(title="t" * 200, url=f"https://e.org/{i}", snippet="s" * 300) for i in range(100)]
    reply = ss.models.SiteSearchReply(site="https://e.org/", query="q", results=hits)
    # the loop's clock is time.monotonic(): an end far ahead of it
    pages, notes = run(ss.run._pages(env.rt, reply, 10, None, "en", time.monotonic() + 1e6))
    total = len(reply_json(reply)) + sum(shares) + ss.run.PAGE_ENVELOPE_CHARS * 10
    assert len(pages) == 10 and total <= ss.run.REPLY_MAX_CHARS and max(shares) < 6000


def test_algolia_asks_without_following_redirects(env):
    sent = []

    class Http:
        async def post(self, name, url, **kw):
            sent.append((url, kw))
            return SimpleNamespace(status_code=200, json=lambda: {"hits": [{"url": "/docs/a", "hierarchy": {"lvl1": "A"}}],
                                                                   "nbHits": 1}, text="")

    env.rt.http = Http()

    async def go():
        t = ss.site.target("d.io")
        r = ss.run._Run(env.rt, t, "a", "en", 5, False)
        m = ss.models.Method("algolia", "algolia", "algolia docsearch", "", 12, extra={
            "app_id": "BH4D9OD16A", "api_key": "0" * 32, "index": "docs", "facet_filters": []})
        return await ss.run._try_algolia(r, m)

    out = run(go())
    assert sent and sent[0][1]["allow_redirects"] is False and sent[0][0].startswith("https://bh4d9od16a-dsn.algolia.net/")
    assert out.ok and out.hits[0].url == "https://d.io/docs/a"


def test_parsed_indexes_are_bounded_by_size(env, monkeypatch):
    monkeypatch.setattr(ss.run, "_INDEX_HELD_CHARS", 100)
    big = json.dumps({"docs": [{"location": "a", "title": "lockfile", "text": "x" * 80}]})
    env.serve({f"https://d.org/{i}/search/search_index.json": page("u", big) for i in range(3)})

    async def go():
        r = ss.run._Run(env.rt, ss.site.target("d.org"), "lockfile", "en", 5, False)
        for i in range(3):
            assert (await ss.run._index(r, f"https://d.org/{i}/search/search_index.json", "mkdocs"))[0]

    run(go())
    assert list(ss.run._INDEXES) == ["https://d.org/2/search/search_index.json"]


def test_a_site_that_does_not_resolve_is_named_so(env, monkeypatch):
    async def vet(url):
        raise DNSError("could not resolve host: nowhere.example")

    monkeypatch.setattr(net, "vet_url", vet)
    reply = run(ss.site_search(env.rt, "nowhere.example", "lockfile"))
    assert reply.error.startswith("not searched: nowhere.example does not resolve here (")


# -- regexes on hostile pages ------------------------------------------------------------

def test_script_blocks_are_dropped_in_linear_time():
    page = 'a<script src="x">var s = "</p>";</script>b<STYLE>p{}</style >c<noscript>on</noscript>d'
    assert ss.opensearch._drop_scripts(page) == "a b c d"
    # an unclosed block stays, and a later closed one of another kind goes
    assert ss.opensearch._drop_scripts("x<script>y<style>z</style>w") == "x<script>y w"
    # 64 kb of "<script" took 6 s with the regex
    assert quick(ss.opensearch._drop_scripts, "<script" * 150_000) == "<script" * 150_000
    assert quick(ss.htmlhits._shown, "<html>" + "<script" * 50_000) == "<script" * 50_000
    assert quick(ss.htmlhits.challenge, "<html><body>" + "<script" * 60_000) == ""
    assert quick(ss.htmlhits.looks_scripted, "<p>" + "<style" * 50_000) is True
    # a homepage of 600 kb of "<a " was quadratic in its link count
    assert quick(ss.htmlhits.thin_home, "<html>" + "<a " * 200_000) == ""


def test_highlight_spans_stay_linear():
    assert ss.htmlhits.unhighlight('At<span class="search-term">tach</span>ment <strong class="highlight">s</strong>') == "Attachment s"
    for unit in ('<span class="x', "<span ", '<span class="highlight', "<em"):
        # 32 kb took 37 s with [^>]* and [^"']*
        assert quick(ss.htmlhits.unhighlight, unit * (256_000 // len(unit))).startswith(unit[:3])


def test_tags_and_searchmatch_stay_linear():
    assert ss.feeds._strip_tags("<b>a</b> &amp; <i>b</i>") == "a & b"
    assert quick(ss.feeds._strip_tags, "<" * 400_000) == "<" * 400_000
    assert quick(ss.htmlhits._shown, "<" * 400_000) == "<" * 400_000
    assert ss.feeds._SEARCHMATCH.sub(r"\1", 'a <span class="searchmatch">Wort</span> b') == "a Wort b"
    hostile = '<span class="searchmatch">' * 100_000
    assert quick(lambda t: ss.feeds._SEARCHMATCH.sub(r"\1", t), hostile) == hostile
