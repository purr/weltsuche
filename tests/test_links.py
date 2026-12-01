"""offline tests of links.py: a page's links and a site's sitemap.
run: uv run --frozen pytest -q tests/test_links.py"""

import asyncio
import time
from types import SimpleNamespace

from tests.helpers import config, run
from weltsuche import fetch as fetch_mod
from weltsuche import links as links_mod
from weltsuche.models import FetchReply


def _rt():
    return SimpleNamespace(config=config())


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


def test_a_whole_sitemap_is_not_read_again_by_pattern():
    xml = ('<?xml version="1.0"?><urlset><url><loc>https://e.org/a</loc></url>'
           '<!-- <url><loc>https://e.org/old</loc></url> --></urlset>')
    assert links_mod._sitemap_entries(xml) == ("urlset", [("https://e.org/a", "")])


# -- links -------------------------------------------------------------------------------

def test_links_extract():
    html = """<html><head><base href="https://e.org/docs/"></head><body>
      <a href="a.pdf">Datasheet</a> <a href="#top">top</a> <a href="mailto:x@y">m</a>
      <a href="https://other.net/b">other</a> <a href="a.pdf#p2">again</a>
      <a href="/c?page=2">next</a></body></html>"""
    found, total, malformed = links_mod.extract(html, "https://e.org/docs/index.html")
    assert [l.url for l in found] == ["https://e.org/docs/a.pdf", "https://other.net/b", "https://e.org/c?page=2"]
    assert (total, malformed) == (3, 0)
    pairs = [(l.url, l.text) for l in found]
    assert asyncio.run(links_mod.Matcher(r"\.pdf$").which(pairs)) == [True, False, False]
    found, _, _ = links_mod.extract(html, "https://e.org/", same_site=True)
    assert "https://other.net/b" not in [l.url for l in found]
    # a bad regex is taken as plain words
    assert asyncio.run(links_mod.Matcher("page=2(").which(pairs)) == [False, False, False]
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


# -- sitemap probes and long sources -----------------------------------------------------

def test_sitemap_probes_go_without_rescues(monkeypatch):
    seen = []

    def reply(url, error="", text=""):
        return FetchReply(url=url, error=error, text=text, chars_total=len(text), offset=0, chars_returned=len(text),
                          truncated=False)

    async def fake_fetch(rt_, url, lang=None, max_chars=None, offset=0, raw=False, focus=None, rescue=True, **kw):
        seen.append((url.removeprefix("https://docs.astral.sh"), rescue))
        if url.endswith("robots.txt") and robots:
            return reply(url, text="Sitemap: https://docs.astral.sh/uv/listed.xml\n")
        return reply(url, error="http 404")

    monkeypatch.setattr(links_mod.fetch_mod, "fetch", fake_fetch)
    rt = SimpleNamespace(config=config())
    robots = False
    run(links_mod.links(rt, "https://docs.astral.sh/uv/", sitemap=True))
    assert seen == [("/robots.txt", False), ("/uv/sitemap.xml", False), ("/sitemap.xml", False),
                    ("/sitemap_index.xml", False)]
    seen.clear()
    robots = True
    run(links_mod.links(rt, "https://docs.astral.sh/uv/", sitemap=True))
    # a sitemap robots.txt names is the site's own: read like any page
    assert seen == [("/robots.txt", False), ("/uv/listed.xml", True)]


def test_links_does_not_point_to_an_offset_it_does_not_take(monkeypatch):
    async def source(rt, url, lang=None, max_chars=None, offset=0, raw=False, **kw):
        return FetchReply(url=url, text='<a href="/a">a</a>', chars_total=5_000_000, chars_returned=20, truncated=True,
                          next_offset=4_000_000,
                          notes=["cut at max_chars 4000000: 0-4000000 of 5000000 characters; offset=4000000 reads on"])

    monkeypatch.setattr(fetch_mod, "fetch", source)
    reply = run(links_mod.links(SimpleNamespace(config=config()), "https://e.example.com/"))
    assert [l.url for l in reply.links] == ["https://e.example.com/a"]
    assert reply.notes == ["1 distinct links on the page, 1 match",
                           "the page's source is longer than 4,000,000 characters: links after that are not listed"]


# -- sitemap patterns on hostile pages ---------------------------------------------------

def test_an_unclosed_loc_before_a_run_of_spaces_is_read_at_once():
    xml = ('<?xml version="1.0"?><urlset><url><loc>https://a.example/</loc></url>'
           '<url><loc><![CDATA[ https://a.example/b ]]></loc></url><url><loc>' + " " * 20_000 + "x")
    started = time.monotonic()
    kind, entries = links_mod._sitemap_entries(xml)
    assert time.monotonic() - started < 0.5
    assert entries == [("https://a.example/", ""), ("https://a.example/b", "")]


def test_a_match_that_backtracks_unseen_is_stopped_in_its_child(monkeypatch):
    # backtracks() passes (a|aa)+: in the server's own python it ran about 13 s on 36 letters and held every
    # other call; in its child it is killed past FIND_TIMEOUT_S (security review 2026-12-01)
    from weltsuche import request as request_mod
    monkeypatch.setattr(request_mod, "FIND_TIMEOUT_S", 1)
    _site(monkeypatch, {"https://e.org/": f'<a href="/a.pdf">ok</a><a href="/b">{"a" * 36}</a>'})
    started = time.monotonic()
    reply = asyncio.run(links_mod.links(_rt(), "https://e.org/", match=r"(a|aa)+\.pdf$"))
    assert time.monotonic() - started < 6
    assert reply.error.startswith(f"match {r'(a|aa)+\.pdf$'!r} stopped after 1s") and reply.links == []
    # a plain one still filters in the child
    reply = asyncio.run(links_mod.links(_rt(), "https://e.org/", match=r"\.pdf$"))
    assert reply.error == "" and [link.url for link in reply.links] == ["https://e.org/a.pdf"]
