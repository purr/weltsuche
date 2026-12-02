"""ecosia, html results page. google's index: each result carries
provider="GOOGLE" (seen 2026-12-01).

it answered from a vpn exit address whose requests google's own search
element, startpage, duckduckgo and brave all refused with captchas or
"unusual traffic" that evening, so it carries google's results when the
other doors to them are shut. filetype: and quotes work; site: and -site:
are refused with http 403, so dorks.DIALECTS sends neither and the hits are
filtered here instead.
"""

from urllib.parse import urlencode

from selectolax.lexbor import LexborHTMLParser

from .common import HitsResult, ParseError, find_correction, settle, text

NAME = "ecosia"
HOME = "https://www.ecosia.org/"
URL = "https://www.ecosia.org/search"


def parse(html):
    tree = LexborHTMLParser(html)
    hits = []
    for node in tree.css('article[data-test-id="organic-result"]'):
        a = node.css_first("a.result__link")
        title = node.css_first('[data-test-id="result-title"]')
        if a is None or title is None:
            continue
        hits.append({
            "title": text(title),
            "url": a.attributes.get("href") or "",
            "snippet": text(node.css_first('[data-test-id="web-result-description"]')),
        })
    # a page without results still holds its mainline; one without that is not a results page
    if not hits and len(html) > 5000 and tree.css_first('[data-test-id="mainline"], .mainline') is None:
        raise ParseError("no organic result and no mainline on a full page")
    return hits


def query_params(query):
    """the query string of a search, sent by search() and opened by browser_url()."""
    return {"method": "index", "q": query}


# shortcut: one page of ten, no region or time filter; ecosia keeps its market and
# date settings in cookies. page on (p=1, p=2) when a caller needs more of it
async def search(http, query, lang, region, n, params=None):
    resp = await http.get(NAME, URL, lang=lang, referer=HOME, params=query_params(query), check=False)
    result = HitsResult(settle(resp, parse, query)[:n])
    result.corrected = find_correction(resp.text)
    return result


def browser_url(query, lang, region, params=None):
    """the results page, for the real browser when this client is blocked (engines.run)."""
    return f"{URL}?{urlencode(query_params(query))}"
