"""seznam, the czech search engine with its own index: czech and slovak
pages that the global engines rank far down. the css classes are hashed and
change; the result links carry a stable `data-e-a="heading"`."""

from selectolax.parser import HTMLParser

from .common import ParseError, settle, text

NAME = "seznam"
HOME = "https://www.seznam.cz/"
URL = "https://search.seznam.cz/"


def parse(html):
    tree = HTMLParser(html)
    hits, seen = [], set()
    for a in tree.css('a[data-e-a="heading"][href]'):
        url = a.attributes.get("href") or ""
        if not url.startswith("http") or url in seen:
            continue
        seen.add(url)
        h3 = a.parent
        box = h3.parent if h3 is not None else None
        snippet = ""
        if box is not None:
            # the description is the longest text block of the result; the
            # others are sitelinks and review filters ("Neobsahuje recenze")
            blocks = [text(b) for b in box.css("div[data-n-id]")]
            snippet = max(blocks, key=len) if blocks else ""
        hits.append({"title": text(a), "url": url, "snippet": snippet or ""})
    if not hits and len(html) > 60000 and "data-e-a" not in html:
        raise ParseError('no a[data-e-a="heading"] on a full page')
    return hits


async def search(http, query, lang, region, n):
    resp = await http.get(NAME, URL, lang=lang, referer=HOME, params={"q": query}, check=False)
    return settle(resp, parse, query)[:n]
