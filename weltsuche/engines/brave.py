"""brave search, own index. country and safesearch travel as cookies.

since 2026-11 brave links every organic hit through its own redirect,
`/go/v1/<token>`, in the html and in the svelte payload alike; the token is
encrypted (not base64 of the url) and the real address appears nowhere on the
page. one GET of the redirect without following it answers 302 with the
target in `Location` (measured 2026-11-24, ~0.1 s each), so the hits are
resolved that way, all at once, as a browser's click would. a hit whose
redirect does not answer keeps the absolute redirect url, which still leads
to the page when fetched.
"""

import asyncio
import logging
import random
from urllib.parse import urlencode

from selectolax.lexbor import LexborHTMLParser
from selectolax.parser import HTMLParser

from ..text import strip
from .common import ParseError, safe_value, settle, text

log = logging.getLogger("weltsuche.engines.brave")

NAME = "brave"
HOME = "https://search.brave.com/"
URL = "https://search.brave.com/search"
REDIRECT = "/go/v1/"


def _title(node, a):
    t = node.css_first(".search-snippet-title") or node.css_first(".title")
    if t is not None:
        return t.attributes.get("title") or text(t)
    return text(a)


def _snippet(node):
    # generic hits: .generic-snippet .content; review hits with a rating
    # (2026-11) carry their text in a bare .line-clamp-2 instead
    for sel in (".generic-snippet .content", ".snippet-description", ".snippet-content", ".description",
                ".result-content .line-clamp-2", ".content"):
        d = node.css_first(sel)
        if d is not None and text(d):
            return text(d)
    return ""


def parse(html):
    """organic hits as dicts; `url` may still be a relative /go/v1/ redirect,
    which `search` resolves."""
    tree = HTMLParser(html)
    hits = []
    for node in tree.css("div.snippet"):
        # the ai answer box and news/video/cluster blocks are also
        # div.snippet; only data-type="web" is an organic hit
        if node.attributes.get("data-type") != "web":
            continue
        a = node.css_first("a[href^='http']") or node.css_first(f"a[href^='{REDIRECT}']")
        if a is None:
            continue
        href = a.attributes.get("href") or ""
        hits.append({"title": _title(node, a), "url": href, "snippet": _snippet(node)})
    if not hits:
        # brave's script bundle carries these phrases on every page, so only
        # the page's visible text counts (found in review 2026-09-29).
        # text.strip on a lexbor tree: strip_tags freed the matches inside
        # a match twice, a double free in the modest backend (2026-10-20)
        page = LexborHTMLParser(html)
        scope = page.body or page.root
        strip(scope, "script, style, noscript, template")
        low = text(scope).lower()
        if "no results found" in low or "not many great matches" in low:
            return []
        if len(html) > 20000:
            raise ParseError("no div.snippet[data-type=web] with a link on a full page")
    return hits


async def _resolve(http, href, referer, lang):
    """the target of one /go/v1/ redirect, or its absolute url when the
    redirect does not say."""
    absolute = "https://search.brave.com" + href
    try:
        resp = await http.request(NAME, "GET", absolute, lang=lang, referer=referer, check=False,
                                  allow_redirects=False, spaced=False)
        location = resp.headers.get("location") or ""
        if resp.status_code in (301, 302, 303, 307, 308) and location.startswith("http"):
            return location
        log.info("brave: redirect %s answered %d without a location", href[:40], resp.status_code)
    except Exception as e:  # one hit's redirect must not cost the others; it keeps the redirect url
        log.info("brave: redirect %s failed: %s: %s", href[:40], type(e).__name__, e)
    return absolute


PARAMS = {"time": ("day", "week", "month", "year")}
# safe search, its `safesearch` cookie (strict, moderate, off); moderate is
# brave's default and what is sent without a level
SAFE = {"off": "off", "moderate": "moderate", "strict": "strict"}


async def search(http, query, lang, region, n, params=None):
    # "all" is brave's own setting for results from every country
    cookies = {"country": region or "all", "safesearch": safe_value(SAFE, params) or "moderate", "useLocation": "0"}
    q = {"q": query, "source": "web"}
    if (params or {}).get("time"):
        q["tf"] = "p" + params["time"][0]  # pd, pw, pm, py
    resp = await http.get(NAME, URL, lang=lang, referer=HOME, params=q, cookies=cookies, check=False)
    hits = settle(resp, parse, query)[:n]
    pending = [h for h in hits if h["url"].startswith(REDIRECT)]
    if pending:
        # one after the other with a short pause, and only the first few: ten
        # redirects fired at once after every search turned into a 429 on the
        # next search (2026-11-24). the rest keep the absolute redirect url,
        # which still opens the page and which fetch follows
        referer = str(resp.url)
        for i, h in enumerate(pending):
            if i >= RESOLVE_MAX:
                h["url"] = "https://search.brave.com" + h["url"]
                continue
            if i:
                await asyncio.sleep(random.uniform(0.15, 0.45))
            h["url"] = await _resolve(http, h["url"], referer, lang)
    return hits


RESOLVE_MAX = 6


def browser_url(query, lang, region, params=None):
    """the results page, for the real browser when this client is blocked
    (engines.run). its hits link through /go/v1/ there too; engines.run makes
    them absolute against the page, and such a redirect still opens the hit.
    the country rides in a cookie, which a url cannot set."""
    q = {"q": query, "source": "web"}
    if (params or {}).get("time"):
        q["tf"] = "p" + params["time"][0]
    return f"{URL}?{urlencode(q)}"
