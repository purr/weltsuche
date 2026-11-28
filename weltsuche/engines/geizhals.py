"""geizhals, the price comparison of germany and austria: each hit is a
product with its lowest price, the number of offers and its rating.

at is geizhals.at, every other region geizhals.de. geizhals.eu answered
curl with cloudflare's managed challenge under every profile while .de and
.at let safari through (2026-11-25); it lists the same products as
geizhals.de?hloc=eu, which is what a region outside germany and austria
gets: offers from merchants anywhere in the eu.

a query that matches no product is answered with uncategorised merchant
offers that share a few letters with it ("qxzqwvlkjh zzyq" gave 30 pillows,
paints and tickets, 2026-11-25). those link to a bare number
(geizhals.de/4174651725), a product to its -a<id> or -v<id> page, so only
products are read."""

import re
from urllib.parse import urlencode

from selectolax.parser import HTMLParser

from .common import ParseError, amount, settle, text

NAME = "geizhals"
HOME = "https://geizhals.de/"

SITES = {"at": "geizhals.at"}
# geizhals' own sort codes, the "sort" field of its results page
SORTS = {"relevance": "", "price_asc": "p", "price_desc": "-p"}
PARAMS = {"price_min": float, "price_max": float, "sort": tuple(SORTS)}

# a catalogued product's page: -a<id> a product, -v<id> its variants
_PRODUCT = re.compile(r"-[av]\d+\.html")


def site(region):
    return f"https://{SITES.get(region, 'geizhals.de')}/"


def query_params(query, region, params):
    out = {"fs": query}
    if region not in ("de", "at"):
        out["hloc"] = "eu"
    if SORTS.get(params.get("sort", "")):
        out["sort"] = SORTS[params["sort"]]
    for name, key in (("price_min", "bpmin"), ("price_max", "bpmax")):
        if name in params:
            out[key] = amount(params[name])
    return out


def parse(html):
    tree = HTMLParser(html)
    hits = []
    for item in tree.css("article.galleryview__item"):
        link = item.css_first("a.galleryview__name-link")
        href = (link.attributes.get("href") or "") if link is not None else ""
        if not _PRODUCT.search(href):
            continue
        price = text(item.css_first(".galleryview__price .price"))
        stars = text(item.css_first(".stars-rating-label"))
        votes = text(item.css_first(".stars-rating-label-bottom"))
        facts = [f"ab {price}" if price else "", text(item.css_first(".galleryview__offercount")),
                 f"{stars}/5 ({votes})" if stars and votes else stars,
                 text(item.css_first(".galleryview__ppu")), text(item.css_first(".galleryview__mpn"))]
        hits.append({"title": text(link), "url": href.split("#", 1)[0], "snippet": " · ".join(f for f in facts if f)})
    if not hits and tree.css_first("article.galleryview__item") is None and len(html) > 20000:
        raise ParseError("no article.galleryview__item on a full page")
    return hits


async def search(http, query, lang, region, n, params=None):
    base = site(region)
    # check=True: cloudflare challenges chrome here and lets safari through,
    # so the profile rotation is what gets the page (2026-11-25)
    resp = await http.get(NAME, base, lang="de", referer=base, params=query_params(query, region, params or {}))
    return settle(resp, parse, query)[:n]


def browser_url(query, lang, region, params=None):
    """the results page, for the real browser when every profile meets
    cloudflare's challenge: the browser passed it on geizhals.eu after 9 s
    (2026-11-25)."""
    return f"{site(region)}?{urlencode(query_params(query, region, params or {}))}"
