"""amazon's own search, per country: the region picks the store (de is
amazon.de, gb amazon.co.uk, jp amazon.co.jp, anything unknown amazon.com).

amazon answers a session it does not know with its automated-access page
(http 503) or a "continue shopping" interstitial: the session opens the
store's front page first, as a person arrives, and keeps the cookies it is
given there. a sponsored hit links through a click tracker, so every hit is
cited as the store's /dp/ page; the snippet says when it is an ad."""

from urllib.parse import urlencode, urlsplit

from selectolax.parser import HTMLParser

from .. import net
from .common import ParseError, amount, browser_cookies_held, browser_session_get, settle, text

NAME = "amazon"
HOME = "https://www.amazon.com/"

STORES = {
    "us": "amazon.com", "de": "amazon.de", "at": "amazon.de", "ch": "amazon.de", "gb": "amazon.co.uk",
    "uk": "amazon.co.uk", "ie": "amazon.co.uk", "fr": "amazon.fr", "it": "amazon.it", "es": "amazon.es",
    "nl": "amazon.nl", "be": "amazon.com.be", "se": "amazon.se", "pl": "amazon.pl", "tr": "amazon.com.tr",
    "jp": "amazon.co.jp", "ca": "amazon.ca", "mx": "amazon.com.mx", "br": "amazon.com.br", "au": "amazon.com.au",
    "in": "amazon.in", "ae": "amazon.ae", "sa": "amazon.sa", "sg": "amazon.sg", "eg": "amazon.eg",
}
SORTS = {"relevance": "", "price_asc": "price-asc-rank", "price_desc": "price-desc-rank",
         "newest": "date-desc-rank", "rating": "review-rank"}
PARAMS = {"price_min": float, "price_max": float, "sort": tuple(SORTS)}

# each store's currency and language as amazon keeps them, in i18n-prefs and
# a cookie of the store's own name: amazon.nl answered this client in english
# ("4.6 out of 5 stars"), and in dutch with these set (2026-11-26). names and
# values as the real browser got them on the other stores (2026-11-25). no
# delivery address or postcode is set
LOCALES = {
    "amazon.com": ("USD", "lc-main", "en_US"), "amazon.de": ("EUR", "lc-acbde", "de_DE"),
    "amazon.fr": ("EUR", "lc-acbfr", "fr_FR"), "amazon.es": ("EUR", "lc-acbes", "es_ES"),
    "amazon.it": ("EUR", "lc-acbit", "it_IT"), "amazon.nl": ("EUR", "lc-acbnl", "nl_NL"),
}


def store(region):
    return f"https://www.{STORES.get(region, 'amazon.com')}/"


def _host(base):
    return urlsplit(base).hostname.removeprefix("www.")


def locale_cookies(base):
    """the cookies that set the store at `base` to its own currency and
    language, in the shape net.Http.import_cookies takes; none for a store
    not in LOCALES."""
    host = _host(base)
    if host not in LOCALES:
        return []
    currency, name, locale = LOCALES[host]
    return [{"name": n, "value": v, "domain": f".{host}", "path": "/"}
            for n, v in (("i18n-prefs", currency), (name, locale))]


def _bucket(base):
    """the breaker and spacing bucket of the store at `base`: one per store,
    since each walls this client off on its own (amazon.de with aws waf while
    amazon.com answered, 2026-11-24); one breaker for all of them rested
    amazon.com for a block on amazon.de."""
    return f"{NAME}:{_host(base)}"


def breaker_for(region):
    """engines.run's breaker for a search in `region`: its store's."""
    return _bucket(store(region))


# when the store walls this client off, engines.run finds products through
# web engines instead: site:<the country's store>, product pages only
FALLBACK_KEEP = ("/dp/", "/gp/product/")


# what the site: fallback's hits lack, for its note (engines._run)
FALLBACK_LACKS = "live prices, stock and the shop's own filters"


def fallback_domain(region):
    return STORES.get(region, "amazon.com")


def wall(status, headers, html):
    """which of amazon's walls this answer is, or None for a real page. pure,
    so a saved answer can be tested.

    measured 2026-11-24: amazon.com and amazon.co.jp
    answered every search and product page; the european stores (de, co.uk,
    fr, it) answered with one of these instead, and each used to read as
    something it is not: the aws waf challenge (http 202, header
    x-amzn-waf-action) as duckduckgo's "anomaly page" rate limit, and akamai's
    bm-verify page (http 200, 2 kb, a meta refresh and a script) as a search
    without results. none is answered here; each is named, so the model knows
    the store refused and that the other stores and engines carry on."""
    low = (html or "")[:20000].lower()
    if (headers.get("x-amzn-waf-action") or "").lower() == "challenge":
        return "aws waf javascript challenge (the store wants a browser that runs its script)"
    if "/_sec/verify" in low and "bm-verify" in low:
        return "akamai bm-verify interstitial (a script check before the page)"
    if "captchacharacters" in low:
        return "image captcha"
    if "validatecaptcha" in low:
        return "'continue shopping' interstitial"
    if status == 503 and "api-services-support@amazon.com" in low:
        return "automated-access page (http 503)"
    return None


def _wall_of(resp):
    return wall(resp.status_code, resp.headers, resp.text)


def query_params(query, params):
    """the store's search parameters: prices in the store's currency, as its
    own price filter takes them."""
    out = {"k": query}
    if SORTS.get(params.get("sort", "")):
        out["s"] = SORTS[params["sort"]]
    for name, key in (("price_min", "low-price"), ("price_max", "high-price")):
        if name in params:
            out[key] = amount(params[name])
    return out


def parse(html, base=HOME):
    tree = HTMLParser(html)
    bar = tree.css_first('[data-component-type="s-result-info-bar"]')
    if bar is not None and not text(bar):
        # a search without matches: amazon leaves the bar that counts the
        # results empty and fills the page with unrelated products
        # (2026-10-03), which must not read as hits or as a decoy
        return []
    hits = []
    for item in tree.css('div[data-component-type="s-search-result"]'):
        asin = item.attributes.get("data-asin")
        if not asin:
            continue
        # some stores show the brand in an h2 of its own above the title
        title = max((text(h) for h in item.css("h2")), key=len, default="")
        reviews = text(item.css_first("a[href*='customerReviews'] span"))
        facts = [text(item.css_first(".a-price .a-offscreen")), text(item.css_first(".a-icon-alt")),
                 f"{reviews.strip('()')} ratings" if reviews else "",
                 "sponsored" if "AdHolder" in (item.attributes.get("class") or "") else ""]
        hits.append({"title": title, "url": f"{base}dp/{asin}", "snippet": " · ".join(f for f in facts if f)})
    if not hits and len(html) > 20000:
        raise ParseError('no div[data-component-type="s-search-result"] on a full page')
    return hits


async def _known(http, base, lang):
    """open the store's front page once, so the session carries the cookies
    amazon gives a person who arrives there."""
    domain = base.split("www.", 1)[1].rstrip("/")
    if not await http.has_cookie(NAME, "session-id", domain=domain):
        # the front page answers http 202 to a fresh session; what counts is
        # the cookies it sets, the search request after it is judged
        await http.get(NAME, base, lang=lang, check=False, bucket=_bucket(base))
    # after the front page, which may set the currency of this machine's address
    if locale_cookies(base):
        await http.import_cookies(NAME, locale_cookies(base))


async def _get(http, base, url, lang, **kw):
    """`url` of the store at `base` through the engine's own session, or,
    when the store walls it off (or walled it before), through the cookies
    the real browser earned there. amazon.de and .fr answered curl with aws
    waf's challenge and the browser with their pages (2026-11-25); the 503
    after akamai's toll that amazon.fr gave on 2026-11-24 did not recur."""
    if await browser_cookies_held(http, NAME, base, "session-id"):
        refused = "the store walled this client before"
    else:
        try:
            await _known(http, base, lang)
            resp = await http.get(NAME, url, lang=lang, referer=base, check=False, bucket=_bucket(base), **kw)
        except net.Blocked as e:
            # net raises for a clear wall even with check=False (the front
            # page's aws waf 202, 2026-11-25)
            refused = str(e)
        else:
            refused = _wall_of(resp)
            if not refused:
                return resp
    try:
        return await browser_session_get(http, NAME, base, url, lang=lang, wall=_wall_of, cookie="session-id",
                                         referer=base, bucket=_bucket(base), jar=locale_cookies(base), **kw)
    except net.Blocked as e:
        raise net.Blocked(f"amazon: {refused}; {e}") from None


async def search(http, query, lang, region, n, params=None):
    base = store(region)
    resp = await _get(http, base, base + "s", lang, params=query_params(query, params or {}))
    return settle(resp, lambda html: parse(html, base), query)[:n]


def browser_url(query, lang, region, params=None):
    """the store's results page, for the real browser when this client is
    walled (engines.run): amazon.de answered aws waf's javascript challenge
    under every profile, and the browser's page gave 10 hits through parse
    (2026-11-24), where the site: fallback has titles only, no prices."""
    return f"{store(region)}s?{urlencode(query_params(query, params or {}))}"


def product_text(html):
    """(title, text) of a product page: the facts first (price, rating,
    availability), then the bullet points, the description and the details
    table."""
    tree = HTMLParser(html)
    title = text(tree.css_first("#productTitle"))
    if not title:
        return "", ""
    price = text(tree.css_first("#corePrice_feature_div .a-offscreen, #corePriceDisplay_desktop_feature_div .a-offscreen,"
                                " #apex_desktop .a-offscreen"))
    facts = [price, text(tree.css_first("#acrPopover .a-icon-alt")), text(tree.css_first("#acrCustomerReviewText")),
             text(tree.css_first("#availability span"))]
    bullets = [text(li) for li in tree.css("#feature-bullets li")]
    details = [" ".join(text(cell) for cell in row.css("th, td")) for row in tree.css(
        "#productDetails_techSpec_section_1 tr, #productDetails_detailBullets_sections1 tr")]
    details += [text(li) for li in tree.css("#detailBullets_feature_div li")]
    parts = [" · ".join(f for f in facts if f), "\n".join(f"- {b}" for b in bullets if b),
             text(tree.css_first("#productDescription")), "\n".join(d for d in details if d)]
    return title, "\n\n".join(p for p in parts if p)


async def product(http, url, lang):
    """a product page through the engine's session: amazon shows a session it
    does not know an interstitial instead of the product."""
    base = url.split("/", 3)
    base = f"{base[0]}//{base[2]}/"
    resp = await _get(http, base, url, lang)
    if resp.status_code == 404 and net.AMAZON_NOT_FOUND in resp.text[:20000].lower():
        # its own not-found page: a guessed or dead asin, no wall (2026-11-29)
        raise net.Rejected(f"http 404 from {net.brief_url(str(resp.url))}: amazon's own not-found page, no product "
                           f"at this address; take the asin from a search of the store (engines: amazon)", 404)
    net.classify(resp)
    return product_text(resp.text)
