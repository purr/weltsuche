"""ebay's own search, per country: the region picks the site (de is
ebay.de, gb ebay.co.uk, anything unknown ebay.com). `sold` lists what sold
and for how much, the real market price.

ebay sits behind akamai's bot manager, which answers curl with 403 or its
/splashui/challenge page. ebay then rests an hour like any blocked engine,
and its results page in the real browser (browser_url) or `site:ebay.de` on
a web engine carry the search."""

import re
from urllib.parse import urlencode

from selectolax.parser import HTMLParser

from .. import net
from ..text import strip
from .common import ParseError, amount, settle, text

NAME = "ebay"
HOME = "https://www.ebay.com/"

SITES = {
    "us": "ebay.com", "de": "ebay.de", "gb": "ebay.co.uk", "uk": "ebay.co.uk", "ie": "ebay.ie", "fr": "ebay.fr",
    "it": "ebay.it", "es": "ebay.es", "at": "ebay.at", "ch": "ebay.ch", "nl": "ebay.nl", "pl": "ebay.pl",
    "au": "ebay.com.au", "ca": "ebay.ca",
}
# ebay's own codes: _sop for the order, LH_ItemCondition for the condition
SORTS = {"relevance": "12", "price_asc": "15", "price_desc": "16", "newest": "10", "ending": "1"}
CONDITIONS = {"new": "1000", "used": "3000"}
PARAMS = {"price_min": float, "price_max": float, "sort": tuple(SORTS), "condition": tuple(CONDITIONS), "sold": bool}

_ITEM = re.compile(r"/itm/(\d+)")
# the "shop on ebay" cards at the top of a results page are placeholders
_PLACEHOLDER = "123456"
# ebay's own words for an empty search, english and german
_NO_RESULTS = ("no exact matches found", "keine exakten treffer")
# the box of an empty search on every ebay site: by the words alone an empty
# search on ebay.fr, .it, .es, .nl or .pl read as markup drift (review
# 2026-10-31; the class other ebay parsers on github read)
_NO_RESULTS_BOX = ".srp-save-null-search"


def _title(card):
    """a card's title without the screen-reader text ebay puts after it in
    its title box, a span.clipped: every title ended "Opens in a new window or
    tab". the element is dropped, whatever its language: cut by its english
    and german words, the tail stayed on the titles of ebay.fr, .it, .es, .nl
    and .pl (review 2026-11-27)."""
    box = card.css_first(".s-card__title, .s-item__title")
    if box is None:
        return ""
    # the outermost matches only (text.strip): decomposed match by match, a
    # span.clipped inside another was freed twice in the modest backend, and
    # nodes made after it took the slots of live ones
    strip(box, "span.clipped")
    return text(box)


def site(region):
    return f"https://www.{SITES.get(region, 'ebay.com')}/"


# when akamai refuses this client, engines.run finds listings through web
# engines instead: site:<the country's ebay>, item pages only
FALLBACK_KEEP = ("/itm/",)


# what the site: fallback's hits lack, for its note (engines._run)
FALLBACK_LACKS = "live prices, stock and the shop's own filters"


def fallback_domain(region):
    return SITES.get(region, "ebay.com")


def query_params(query, params):
    out = {"_nkw": query, "_sop": SORTS[params.get("sort", "relevance")]}
    if "price_min" in params:
        out["_udlo"] = amount(params["price_min"])
    if "price_max" in params:
        out["_udhi"] = amount(params["price_max"])
    if "condition" in params:
        out["LH_ItemCondition"] = CONDITIONS[params["condition"]]
    if params.get("sold"):
        out.update(LH_Sold="1", LH_Complete="1")
    return out


def parse(html, base=HOME):
    tree = HTMLParser(html)
    hits = []
    for card in tree.css("li.s-card, li.s-item"):
        link = card.css_first("a[href*='/itm/']")
        item = _ITEM.search(link.attributes.get("href") or "") if link is not None else None
        if item is None or item.group(1) == _PLACEHOLDER:
            continue
        rows = [text(card.css_first(".s-card__subtitle, .s-item__subtitle"))]
        rows += [text(row) for row in card.css(".s-card__attribute-row, .s-item__details > *, .s-card__caption")]
        hits.append({"title": _title(card),
                     "url": f"{base}itm/{item.group(1)}",
                     "snippet": " · ".join(dict.fromkeys(r for r in rows if r))})
    if not hits:
        if tree.css_first(_NO_RESULTS_BOX) is not None or any(marker in html.lower() for marker in _NO_RESULTS):
            return []
        if len(html) > 20000:
            raise ParseError("no li.s-card with an /itm/ link on a full page")
    return hits


def wall(resp):
    """which of akamai's walls this answer is, or None for a page: the
    session with harvested cookies landed on /splashui/challenge (2026-11-24)."""
    if "/splashui/" in resp.url:
        return "splashui challenge (an interstitial that wants a browser)"
    if resp.status_code == 403 and "akamai" in (resp.headers.get("server") or "").lower():
        return "akamai http 403"
    return None


async def search(http, query, lang, region, n, params=None):
    base = site(region)
    resp = await http.get(NAME, base + "sch/i.html", lang=lang, referer=base, params=query_params(query, params or {}),
                          check=False)
    why = wall(resp)
    if why:
        # not the ip: the real browser passed from the same address on
        # 2026-11-25, where curl met 403 under every profile. curl with the
        # browser's cookies passed twice, then met 403 six times in seven
        # minutes after a fresh harvest, so the browser's own render of the
        # page (browser_url) is the route, not a cookie harvest. on
        # 2026-11-28 curl's chrome profile met 403 again on ebay.com and
        # ebay.de (one search each, 1,892 and 1,894 bytes), from an ip that
        # web engines walled that day too: a rested ip is still untried
        raise net.Blocked(f"ebay: {why} from {net.brief_url(resp.url)}; its page in the real browser comes next")
    return settle(resp, lambda html: parse(html, base), query)[:n]


def browser_url(query, lang, region, params=None):
    """the site's results page, for the real browser when akamai walls this
    client (engines.run): ebay.de answered 403 to curl, and the browser's
    page gave 10 hits through parse (2026-11-24), where the site: fallback
    has titles only, no prices."""
    return f"{site(region)}sch/i.html?{urlencode(query_params(query, params or {}))}"
