"""links, sitemaps and research's page sizing, as ported from the
2026-10-31 copy (2026-11-25)."""

import asyncio
from types import SimpleNamespace

from weltsuche import fetch as fetch_mod
from weltsuche import links as links_mod
from weltsuche import research
from weltsuche import settings
from weltsuche.models import FetchReply, FetchRequest


def _rt():
    return SimpleNamespace(config=SimpleNamespace(**settings._keys(settings.EXAMPLE)))


def _page(url, text, via="", **kw):
    return FetchReply(url=url, via=via, status=200, kind="raw", text=text, chars_total=len(text), offset=0,
                      chars_returned=len(text), truncated=False, **kw)


def _site(monkeypatch, pages):
    asked = []

    async def fetch(rt, url, lang=None, max_chars=None, offset=0, raw=False, focus=None, rescue=True, **kw):
        asked.append(url)
        if url in pages:
            return _page(url, pages[url])
        return FetchReply(url=url, status=404, error="http 404", chars_total=0, offset=0, chars_returned=0,
                          truncated=False)

    monkeypatch.setattr(fetch_mod, "fetch", fetch)
    return asked


def test_a_sitemap_url_with_a_query_comes_back_decoded_with_its_lastmod(monkeypatch):
    _site(monkeypatch, {
        "https://e.org/robots.txt": "Sitemap: https://e.org/map.xml\n",
        "https://e.org/map.xml": ('<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
                                  "<url><loc>https://e.org/p?a=1&amp;b=2</loc><lastmod>2024-05-01</lastmod></url>"
                                  "<url><loc><![CDATA[https://e.org/q]]></loc></url></urlset>"),
    })
    reply = asyncio.run(links_mod.links(_rt(), "https://e.org/", sitemap=True))
    assert [(link.url, link.text) for link in reply.links] == [("https://e.org/p?a=1&b=2", "2024-05-01"),
                                                                ("https://e.org/q", "")]


def test_a_sitemap_index_behind_a_long_prolog_is_followed(monkeypatch):
    asked = _site(monkeypatch, {
        "https://e.org/robots.txt": "Sitemap: https://e.org/index.xml\n",
        "https://e.org/index.xml": ('<?xml version="1.0"?><!--' + "x" * 3000 + "-->"
                                    '<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
                                    "<sitemap><loc>https://e.org/pages.xml</loc></sitemap></sitemapindex>"),
        "https://e.org/pages.xml": "<urlset><url><loc>https://e.org/a</loc></url></urlset>",
    })
    reply = asyncio.run(links_mod.links(_rt(), "https://e.org/", sitemap=True))
    assert [link.url for link in reply.links] == ["https://e.org/a"]
    assert asked[-1] == "https://e.org/pages.xml"
    assert any("is an index of 1 sitemaps" in n for n in reply.notes)


def test_a_sitemap_that_breaks_the_xml_parser_still_lists_every_url(monkeypatch):
    # a raw & in a url and a php warning before <?xml: expat stops at both
    _site(monkeypatch, {
        "https://e.org/robots.txt": "Sitemap: https://e.org/map.xml\nSitemap: https://e.org/index.xml\n",
        "https://e.org/map.xml": ("<urlset><url><loc>https://e.org/a</loc><lastmod>2024-01-02</lastmod></url>"
                                  "<url><loc>https://e.org/?p=1&cat=2</loc></url>"
                                  "<url><loc>https://e.org/c</loc></url></urlset>"),
        "https://e.org/index.xml": ("Warning: Undefined variable $x\n<?xml version=\"1.0\"?><sitemapindex>"
                                    "<sitemap><loc>https://e.org/more.xml</loc></sitemap></sitemapindex>"),
        "https://e.org/more.xml": "<urlset><url><loc>https://e.org/d</loc></url></urlset>",
    })
    reply = asyncio.run(links_mod.links(_rt(), "https://e.org/", sitemap=True))
    assert [(link.url, link.text) for link in reply.links] == [
        ("https://e.org/a", "2024-01-02"), ("https://e.org/?p=1&cat=2", ""), ("https://e.org/c", ""),
        ("https://e.org/d", "")]


def test_the_links_of_an_archived_copy_lead_to_the_live_site(monkeypatch):
    via = "https://web.archive.org/web/2024id_/https://e.org/a/"

    async def fetch(rt, url, lang=None, max_chars=None, offset=0, raw=False, **kw):
        return _page(url, "<a href='/b'>b</a>", via=via)

    monkeypatch.setattr(fetch_mod, "fetch", fetch)
    reply = asyncio.run(links_mod.links(_rt(), "https://e.org/a/"))
    assert [link.url for link in reply.links] == ["https://e.org/b"]


def test_extract_reads_hrefs_as_a_browser_does():
    html = ("<base href='javascript:x'>"
            "<map><area href='/zone' alt='zone'></map>"
            "<a href='/t\tab'>tab</a>"
            "<a href='/pic'><img src='p.png' alt='a picture'></a>"
            "<a href='/twice'></a><a href='/twice'>second</a><a href='/twice'>third</a>")
    found, total, malformed = links_mod.extract(html, "https://e.org/dir/")
    assert [(link.url, link.text) for link in found] == [
        ("https://e.org/zone", "zone"), ("https://e.org/tab", "tab"), ("https://e.org/pic", "a picture"),
        ("https://e.org/twice", "second")]
    assert (total, malformed) == (4, 0)


def test_research_leaves_an_onion_page_alone(monkeypatch):
    async def fetch(*a, **kw):
        raise AssertionError("an onion page was read again")

    monkeypatch.setattr(fetch_mod, "fetch", fetch)
    onion = "http://" + "a" * 56 + ".onion/page"
    req = FetchRequest(url=onion, max_chars=6000)
    page = FetchReply(url=onion, text="first slice", chars_total=90000, offset=0, chars_returned=11, truncated=True)
    assert asyncio.run(research._refocused(None, req, page, "q")) is page
    assert asyncio.run(research._sized(None, req, page)) == (req, page)


def test_research_gives_a_dense_script_page_the_same_token_share(monkeypatch):
    asked = []

    async def fetch(rt, url, lang=None, max_chars=None, offset=0, raw=False, focus=None, **kw):
        asked.append(max_chars)
        return FetchReply(url=url, text="中" * max_chars, chars_total=20000, offset=0, chars_returned=max_chars,
                          truncated=True)

    monkeypatch.setattr(fetch_mod, "fetch", fetch)
    req = FetchRequest(url="https://e.cn/a", max_chars=6000)
    page = FetchReply(url=req.url, text="中" * 6000, chars_total=20000, offset=0, chars_returned=6000, truncated=True)
    sized, again = asyncio.run(research._sized(None, req, page))
    assert asked == [sized.max_chars] and 200 <= sized.max_chars < 3000 and len(again.text) == sized.max_chars
    english = page.model_copy(update={"text": "word " * 1200})
    assert asyncio.run(research._sized(None, req, english)) == (req, english)


def test_a_whole_sitemap_is_not_read_again_by_pattern():
    xml = ('<?xml version="1.0"?><urlset><url><loc>https://e.org/a</loc></url>'
           '<!-- <url><loc>https://e.org/old</loc></url> --></urlset>')
    assert links_mod._sitemap_entries(xml) == ("urlset", [("https://e.org/a", "")])
