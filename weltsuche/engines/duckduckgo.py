"""duckduckgo, html endpoint. bing index. honours a region code (kl)."""

import re
from urllib.parse import parse_qs, urlencode, urlparse, urlsplit

from selectolax.parser import HTMLParser

from .. import net
from .common import HitsResult, ParseError, QueryError, find_correction, settle, text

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


# what duckduckgo takes for a jump to another site instead of words: a !bang
# anywhere in the query, and a backslash on its first word (the first
# result). it redirects there, and the parser read that page as drift: "!w
# erdafitinib" landed on en.wikipedia.org, "\usepackage latex error" on
# overleaf.com. in single quotes, as searxng sends a bang, both came back as
# results pages (seen live 2026-11-28)
_JUMP = re.compile(r"(?<!\S)!\S*|^\\\S*")


def literal(query):
    """the query with each word duckduckgo would take for a jump quoted."""
    return _JUMP.sub(lambda m: f"'{m.group()}'", query.strip())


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
    if not hits and tree.css_first('form#challenge-form, [class*="anomaly-modal"]') is not None:
        # its bot check, which clients such as pi-web-access look for in the
        # page as well as in the 202 net.classify rests (2026-11): read as a
        # page it was drift, and nothing rested
        raise net.RateLimited("duckduckgo answered with its anomaly page (a bot check) instead of results")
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


def query_params(query, lang, region, params):
    """the query string of a search, sent by search() and opened by browser_url()."""
    q = {"q": literal(query), "kl": region_code(lang, region)}
    if params and params.get("time"):
        q["df"] = params["time"][0]  # d, w, m, y
    return q


async def search(http, query, lang, region, n, params=None):
    resp = await http.get(NAME, URL, lang=lang, referer=HOME, params=query_params(query, lang, region, params),
                          check=False)
    landed = urlsplit(str(resp.url)).hostname or ""
    if landed != "duckduckgo.com" and not landed.endswith(".duckduckgo.com"):
        # a jump _JUMP does not know: another site's page is neither results
        # nor drift of duckduckgo's markup
        raise QueryError(f"duckduckgo sent the search on to {landed} instead of answering it: it read the query "
                         "as a jump to another site, as it does a !bang")
    result = HitsResult(settle(resp, parse, query)[:n])
    result.corrected = find_correction(resp.text)
    return result


def browser_url(query, lang, region, params=None):
    """the html endpoint's results page, for the real browser when this
    client is blocked (engines.run)."""
    return f"{URL}?{urlencode(query_params(query, lang, region, params))}"
