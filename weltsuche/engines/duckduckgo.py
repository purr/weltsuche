"""duckduckgo, html endpoint. bing index. honours a region code (kl)."""

from urllib.parse import parse_qs, urlencode, urlparse

from selectolax.parser import HTMLParser

from .common import ParseError, settle, text

NAME = "duckduckgo"
HOME = "https://duckduckgo.com/"
URL = "https://html.duckduckgo.com/html/"

# ddg region codes are country-language but with a few of their own spellings
_SPECIAL = {
    ("en", "us"): "us-en", ("en", "gb"): "uk-en", ("en", "au"): "au-en",
    ("ja", "jp"): "jp-jp", ("ko", "kr"): "kr-kr", ("pt", "br"): "br-pt",
    ("zh", "cn"): "cn-zh", ("zh", "tw"): "tw-tzh", ("zh", "hk"): "hk-tzh",
    ("ar", "sa"): "xa-ar", ("es", "us"): "us-es",
}


def region_code(lang, region):
    """ddg's kl for a language and country; "wt-wt" is its "no region"."""
    if not region:
        return "wt-wt"
    return _SPECIAL.get((lang, region), f"{region}-{lang}")


def unwrap(href):
    """ddg wraps every result in //duckduckgo.com/l/?uddg=<url>, the url
    encoded once, which parse_qs decodes. a second unquote decoded the
    target's own escapes: an indexed %0A came out as a line break, and a
    hit could open a block of its own in the reply (found in review
    2026-10-30); C%2B%2B became C++."""
    if href.startswith("//"):
        href = "https:" + href
    p = urlparse(href)
    if p.netloc.endswith("duckduckgo.com") and p.path.startswith("/l/"):
        return parse_qs(p.query).get("uddg", [""])[0]
    return href


def parse(html):
    tree = HTMLParser(html)
    hits = []
    for node in tree.css("div.result"):
        if "result--ad" in (node.attributes.get("class") or ""):
            continue
        a = node.css_first("a.result__a")
        if a is None:
            continue
        snippet = node.css_first("a.result__snippet") or node.css_first("div.result__snippet")
        hits.append({
            "title": text(a),
            "url": unwrap(a.attributes.get("href") or ""),
            "snippet": text(snippet),
        })
    # ddg's "no results" is a span.no-results in a div.result--no-result now
    # (2026-10-30), no longer the div.no-results looked for before: every
    # page without results (about 9.4 kb) raised "markup may have changed",
    # 136 times in two weeks of one host's log, and each started the site:
    # fallback of the reddit site engine. the same block closes a page that
    # has hits ("no more results found for ..."), so it means "none" only on
    # a page where nothing else was found
    if not hits and len(html) > 5000 and tree.css_first(".no-results") is None:
        raise ParseError("no div.result on a full page")
    return hits


PARAMS = {"time": ("day", "week", "month", "year")}


async def search(http, query, lang, region, n, params=None):
    q = {"q": query, "kl": region_code(lang, region)}
    if (params or {}).get("time"):
        q["df"] = params["time"][0]  # d, w, m, y
    resp = await http.get(NAME, URL, lang=lang, referer=HOME, params=q, check=False)
    return settle(resp, parse, query)[:n]


def browser_url(query, lang, region, params=None):
    """the html endpoint's results page, for the real browser when this
    client is blocked (engines.run)."""
    q = {"q": query, "kl": region_code(lang, region)}
    if (params or {}).get("time"):
        q["df"] = params["time"][0]
    return f"{URL}?{urlencode(q)}"
