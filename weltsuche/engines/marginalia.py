"""marginalia search, an independent index of the small, text-heavy web:
personal sites, blogs, forums, old pages that the big indexes bury. good for
obscure topics; weak on commercial and fresh pages.

when it sees bot traffic, marginalia first answers with a "wait a moment"
page whose link (with an `sst=` token) proceeds after a second. a person
waits and clicks; so does this engine, once."""

import asyncio
import html as html_mod
import re
from urllib.parse import urljoin

from selectolax.parser import HTMLParser

from .. import net
from .common import ParseError, settle, text

NAME = "marginalia"
HOME = "https://marginalia-search.com/"
URL = "https://marginalia-search.com/search"

_WAIT_MARK = "Wait A Moment"
_PROCEED = re.compile(r'href="(/search\?[^"]*sst=[^"]*)"')


def parse(html):
    if _WAIT_MARK in html:
        raise ParseError("still the wait page")
    tree = HTMLParser(html)
    hits = []
    seen = set()
    for a in tree.css("h2 > a[href]"):
        url = a.attributes.get("href") or ""
        if not url.startswith("http") or url in seen:
            continue
        seen.add(url)
        box, snippet = a.parent, None
        for _ in range(6):
            box = box.parent if box is not None else None
            if box is None:
                break
            snippet = box.css_first("p")
            if snippet is not None:
                break
        hits.append({"title": text(a), "url": url, "snippet": text(snippet)})
    # marginalia's empty result page still carries its help text, so a page
    # without hits is "no results" unless it lacks the search form too
    if not hits and "name=\"query\"" not in html and len(html) > 5000:
        raise ParseError("no h2 > a results and no search form on a full page")
    return hits


async def search(http, query, lang, region, n):
    resp = await http.get(NAME, URL, lang=lang, referer=HOME, params={"query": query}, check=False)
    if _WAIT_MARK in resp.text:
        m = _PROCEED.search(resp.text)
        if not m:
            raise net.RateLimited(f"marginalia wait page without a proceed link ({resp.url})")
        await asyncio.sleep(1.5)
        resp = await http.get(NAME, urljoin(str(resp.url), html_mod.unescape(m.group(1))), lang=lang,
                              referer=str(resp.url), check=False, spaced=False)
        if _WAIT_MARK in resp.text:
            raise net.RateLimited(f"marginalia kept its wait page after the pause ({resp.url})")
    return settle(resp, parse, query)[:n]
