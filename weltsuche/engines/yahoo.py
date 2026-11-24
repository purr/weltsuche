"""yahoo search, html results. bing's index, ranked yahoo's way; a second
view of that index next to duckduckgo, and it answers when bing serves decoys.

yahoo answers chrome, firefox and android fingerprints with an empty http
500 and serves safari (measured 2026-11-24), so this engine has its own
safari session. regional sites (de.search.yahoo.com, ...) rank for their
country."""

from urllib.parse import unquote, urlparse

from selectolax.parser import HTMLParser

from .common import ParseError, settle, text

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


def unwrap(href):
    """yahoo wraps results as r.search.yahoo.com/.../RU=<quoted url>/RK=..."""
    p = urlparse(href)
    if p.netloc.startswith("r.search.yahoo.com") and "/RU=" in p.path:
        return unquote(p.path.split("/RU=", 1)[1].split("/RK=", 1)[0].split("/RS=", 1)[0])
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
        if len(html) > 50000:
            raise ParseError("no div.algo on a full page")
    return hits


PARAMS = {"time": ("day", "week", "month", "year")}


async def search(http, query, lang, region, n, params=None):
    # yahoo answers non-safari fingerprints with an empty 500: always safari
    base = host(region)
    q = {"p": query, "ei": "UTF-8", "nojs": "1"}
    # yahoo's age filter knows day, week and month; "year" is left to the others
    if (params or {}).get("time") in ("day", "week", "month"):
        q["btf"] = params["time"][0]
    resp = await http.get(NAME, f"{base}/search", lang=lang, referer=base + "/", impersonate=PROFILE,
                          params=q, check=False)
    return settle(resp, parse, query)[:n]
