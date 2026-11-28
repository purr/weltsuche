"""idealo, the price comparison of germany, austria, france, italy, spain
and the uk: each hit is a product with its lowest price, the number of
offers and its rating.

the results page is server-rendered react whose class names are generated;
its data-testid attributes are stable and read here (2026-11-25). a search
lists catalogued products, which link to their page, and single shop
offers, which only open through a POST form to idealo's
redirect (/ipc/prg) and so have no address to cite: those are left out."""

from urllib.parse import urlencode

from selectolax.parser import HTMLParser

from .common import ParseError, settle, text

NAME = "idealo"
HOME = "https://www.idealo.de/"

# each country's search page, as its front page's search form names it (2026-11-25)
SITES = {
    "de": ("idealo.de", "preisvergleich/MainSearchProductCategory.html"),
    "at": ("idealo.at", "preisvergleich/MainSearchProductCategory.html"),
    "fr": ("idealo.fr", "prechcat.html"),
    "it": ("idealo.it", "risultati.html"),
    "es": ("idealo.es", "resultados.html"),
    "gb": ("idealo.co.uk", "mscat.html"),
    "uk": ("idealo.co.uk", "mscat.html"),
}
SORTS = {"relevance": "", "price_asc": "minPrice", "price_desc": "maxPrice"}
PARAMS = {"price_min": float, "price_max": float, "sort": tuple(SORTS)}


def site(region):
    return f"https://www.{SITES.get(region, SITES['de'])[0]}/"


def search_url(region):
    return site(region) + SITES.get(region, SITES["de"])[1]


def query_params(query, params):
    out = {"q": query}
    if SORTS.get(params.get("sort", "")):
        out["sortKey"] = SORTS[params["sort"]]
    if "price_min" in params or "price_max" in params:
        # p=<min>-<max>: p=300.0-400.0 and p=300.0- filtered, p=-400.0 was
        # answered 404, so a missing minimum is 0 (2026-11-25)
        low = f"{float(params.get('price_min', 0)):.1f}"
        high = f"{float(params['price_max']):.1f}" if "price_max" in params else ""
        out["p"] = f"{low}-{high}"
    return out


def _children(node, tag):
    return [c for c in node.iter() if c.tag == tag] if node is not None else []


# a query that matches nothing gets loose matches (see parse): weak matches
# for engines.run's relevance check, no sign of distrust
LOOSE_MATCHES = True


def parse(html):
    """the products of a results page. a query that matches nothing is
    answered with loose matches ("qxzqwvlkjh zzyq" gave ZzzQuil gummies,
    2026-11-25) on a page that looks like any other; the engine wrapper's
    decoy check judges those."""
    tree = HTMLParser(html)
    items = tree.css('[data-testid="result-item"]')
    hits = []
    for item in items:
        # a product links to its page (idealo.de /OffersOfProduct/, idealo.fr
        # /prix/); a shop offer is a form, with no link
        link = item.css_first('[data-testid="resultItemLink"] a[href]')
        if link is None:
            continue
        lowest = " ".join(text(s) for s in item.css('[data-testid="detailed-price-info-price"] span'))
        # the price box's first line counts the offers ("50 Angebote"); a
        # rating's own span is its grade ("Note ∅ 1,6")
        offers = next((text(c) for c in _children(item.css_first('[data-testid="detailed-price-info"]'), "div")), "")
        rating = item.css_first('[data-testid="product-rating"]')
        grade = next((text(c) for c in _children(rating, "span")), "")
        votes = text(rating.css_first('[role="meter"] + span')) if rating is not None else ""
        facts = [lowest, offers,
                 text(item.css_first('[data-testid="detailed-price-info-base-price"]')),
                 grade, f"{votes} ratings" if votes else "",
                 text(item.css_first('[data-testid="unit-product-summary"] p'))[:200]]
        hits.append({"title": text(item.css_first('[data-testid="product-summary-title"]')),
                     "url": link.attributes.get("href") or "", "snippet": " · ".join(f for f in facts if f)})
    if not items and len(html) > 20000:
        raise ParseError('no [data-testid="result-item"] on a full page')
    return hits


async def search(http, query, lang, region, n, params=None):
    resp = await http.get(NAME, search_url(region), lang=lang, referer=site(region),
                          params=query_params(query, params or {}), check=False)
    return settle(resp, parse, query)[:n]


def browser_url(query, lang, region, params=None):
    return f"{search_url(region)}?{urlencode(query_params(query, params or {}))}"
