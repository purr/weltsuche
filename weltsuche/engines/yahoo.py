"""yahoo search, html results. bing's index, ranked yahoo's way; a second
view of that index next to duckduckgo, and it answers when bing serves decoys.

yahoo answers chrome, firefox and android fingerprints with an empty http
500 and serves safari (measured 2026-11-24), so this engine has its own
safari session. regional sites (de.search.yahoo.com, ...) rank for their
country.

http 999 is yahoo's limit on the traffic of one ip address, and from the eu
yahoo may answer with its cookie-consent page (consent.yahoo.com,
guce.yahoo.com) instead of results; the engine answers no consent form, so
that page is a refusal named as such."""

from urllib.parse import unquote, urlencode, urlparse, urlsplit

from selectolax.parser import HTMLParser

from .. import net
from .common import HitsResult, ParseError, find_correction, safe_value, settle, text

NAME = "yahoo"
HOME = "https://search.yahoo.com/"
PROFILE = "safari"

# countries with their own yahoo search site
_REGIONAL = {"de", "fr", "uk", "gb", "es", "it", "ca", "au", "in", "br", "mx", "ar", "hk", "tw", "sg", "ph", "my",
             "id", "vn", "th", "nz", "at", "ch", "se", "dk", "no", "fi", "nl", "be", "ie", "pe", "co", "cl", "ve"}


def host(region):
    if region and region != "us" and region in _REGIONAL:
        return f"https://{'uk' if region == 'gb' else region}.search.yahoo.com"
    return "https://search.yahoo.com"


_CONSENT_HOSTS = ("consent.yahoo.com", "guce.yahoo.com")
# the hosts of its result links. adult results come through
# rd.search.yahoo.com too (2026-10-31)
_WRAPPERS = ("r.search.yahoo.com", "rd.search.yahoo.com")


def unwrap(href):
    """yahoo wraps results as r.search.yahoo.com/.../RU=<quoted url>/RK=...,
    and its regional sites as rd.search.yahoo.com (de.search.yahoo.com:
    three of ten merged hits were the wrapper, 2026-11-24). a wrapper link
    that does not decode raises: passed on as a hit it would sit on yahoo's
    own host, off every site, and a `site:` search would read as ignored
    (2026-10-31)."""
    p = urlparse(href)
    if p.netloc.lower().split(":")[0].endswith("search.yahoo.com") and "/RU=" in p.path:
        return unquote(p.path.split("/RU=", 1)[1].split("/RK=", 1)[0].split("/RS=", 1)[0])
    if (p.hostname or "") in _WRAPPERS:
        raise ParseError(f"a yahoo result link without an RU= target: {href[:150]}")
    return href


def parse(html):
    tree = HTMLParser(html)
    hits = []
    for box in tree.css("div.algo"):
        a = box.css_first("div.compTitle a[href]") or box.css_first("h3 a[href]")
        if a is None:
            continue
        # the link's aria-label is the clean title on every layout; inside
        # the h3, the regional sites put the breadcrumb ("www.site.com ·
        # path") first, and search.yahoo.com the title in span.d-b
        h3 = box.css_first("h3")
        title = a.attributes.get("aria-label") or (text(h3.css_first("span.d-b") or h3) if h3 is not None else text(a))
        hits.append({
            "title": title,
            "url": unwrap(a.attributes.get("href") or ""),
            "snippet": text(box.css_first("div.compText")),
        })
    if not hits:
        if tree.css_first("div.zrp") or tree.css_first("ol.searchCenterMiddle li div.compText.zrp"):
            return []
        # a query nothing matches comes back with the organic list (an
        # answer box at most) and no pager, and no "no results" text
        # anywhere (search.yahoo.com, 2026-10-30)
        if tree.css_first("ol.searchCenterMiddle") is not None and tree.css_first("div.compPagination") is None:
            return []
        if len(html) > 50000:
            raise ParseError("no div.algo on a full page")
    return hits


PARAMS = {"time": ("day", "week", "month", "year")}
# yahoo's age filter knows day, week and month: a year is taken, not sent,
# and named in the engine's status (engines.run)
UNAPPLIED = {"time": ("year",)}
# safe search, `vm` of yahoo's preferences form: r strict, i moderate (the
# default), p off; given in the url, its form and every pager link carry it
# on (checked live 2026-10-31)
# no moderate: it is the engine's default, so SAFE_SEARCH=moderate (the
# default) sends nothing and the request stays the one sent before; with
# it every search carried a parameter it never had (review 2026-11-24)
SAFE = {"off": "p", "strict": "r"}


def query_params(query, params, nojs=False):
    """the query string of a search: with `nojs`, the one search() sends
    for this client, which runs no script; without, the one browser_url()
    opens."""
    q = {"p": query, "ei": "UTF-8", **({"nojs": "1"} if nojs else {})}
    if params and params.get("time") in ("day", "week", "month"):
        q["btf"] = params["time"][0]
    if safe_value(SAFE, params):
        q["vm"] = safe_value(SAFE, params)
    return q


async def search(http, query, lang, region, n, params=None):
    # yahoo answers non-safari fingerprints with an empty 500 (chrome again on
    # 2026-11-26): always safari, since another profile cannot get past a wall
    base = host(region)
    resp = await http.get(NAME, f"{base}/search", lang=lang, referer=base + "/", impersonate=PROFILE,
                          params=query_params(query, params, nojs=True), check=False)
    if resp.status_code == 999:
        # yahoo's "unable to process request at this time", its limit on one
        # ip address; classify read any status from 500 up as a server fault
        # (2026-10-30)
        raise net.RateLimited(f"http 999 from {net.brief_url(resp.url)}: yahoo's limit on one address, not a "
                              "server fault", net.retry_after_s(resp.headers.get("retry-after")))
    final = urlsplit(str(resp.url)).hostname or ""
    if final in _CONSENT_HOSTS:
        raise net.Blocked(f"yahoo answered with its cookie-consent page ({final}) instead of results; weltsuche "
                          "answers no consent form, the other engines carry the query")
    result = HitsResult(settle(resp, parse, query)[:n])
    result.corrected = find_correction(resp.text)
    return result


def browser_url(query, lang, region, params=None):
    """the regional results page, for the real browser when this client is
    blocked (engines.run). no nojs: the browser runs the page's script, and
    the results are in the page's markup either way."""
    return f"{host(region)}/search?{urlencode(query_params(query, params))}"
