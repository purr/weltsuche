"""bing, html results. honours language and market.

not in the default engine sets: bing answers a client it does not trust with
a well-formed results page for some other query entirely (measured: "Framework
16 laptop review" came back as Code::Blocks downloads, then Firefox tips).
the decoy check in `engines.run` catches that, so nothing wrong gets cached,
but it means bing is only worth asking for explicitly to see if it has changed
its mind. duckduckgo serves the same index without the games.
"""

import base64
import time as _time
from urllib.parse import parse_qs, urlencode, urlparse

from selectolax.parser import HTMLParser

from .common import HitsResult, ParseError, find_correction, safe_value, settle, text

NAME = "bing"
HOME = "https://www.bing.com/"
URL = "https://www.bing.com/search"


def unwrap(href):
    """some bing links are /ck/a?...&u=a1<base64url of the real url>."""
    p = urlparse(href)
    if p.netloc.endswith("bing.com") and p.path.startswith("/ck/"):
        u = parse_qs(p.query).get("u", [""])[0]
        if u.startswith("a1"):
            raw = u[2:]
            try:
                return base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)).decode("utf-8", "replace")
            except ValueError:
                return href
    return href


def parse(html):
    tree = HTMLParser(html)
    if tree.css_first("li.b_no") or tree.css_first("ol#b_results li.b_no"):
        return []
    hits = []
    for li in tree.css("li.b_algo"):
        a = li.css_first("h2 a")
        if a is None:
            continue
        snippet = li.css_first("div.b_caption p") or li.css_first("p")
        hits.append({
            "title": text(a),
            "url": unwrap(a.attributes.get("href") or ""),
            "snippet": text(snippet),
        })
    # a real "no results" page has li.b_no and returned above, so a full page
    # without hits is markup drift, with or without its ol#b_results
    if not hits and len(html) > 20000:
        raise ParseError("no li.b_algo on a full page")
    return hits


PARAMS = {"time": ("day", "week", "month", "year")}
# filters=ex1:"ez1" comes back to this client unapplied: a page labelled
# "past 24 hours" with the same ten results as without it ("mona lisa",
# en-us, 2026-10-30 and again 2026-11-24). a filter that says it worked while
# it did not misleads, so every value is named in the status and not sent
# (engines.run); browser_url keeps it for the real browser
UNAPPLIED = {"time": PARAMS["time"]}
# safe search, bing's `adlt` (strict, demote the default, off)
# no moderate: it is the engine's default, so SAFE_SEARCH=moderate (the
# default) sends nothing and the request stays the one sent before; with
# it every search carried a parameter it never had (review 2026-11-24)
SAFE = {"off": "off", "strict": "strict"}


def _time_filter(time):
    """bing's freshness filter: ez1 day, ez2 week, ez3 month, and a range of
    days since the epoch for a year."""
    if time == "year":
        today = int(_time.time() // 86400)
        return f'ex1:"ez5_{today - 365}_{today}"'
    return f'ex1:"ez{ {"day": 1, "week": 2, "month": 3}[time] }"'


def query_params(query, lang, region, params, n=None):
    """the query string with language, market, freshness and safe search:
    with `n`, the one search() asks for n results with; without, the one
    the results page opens with."""
    q = {"q": query, "setlang": lang, **({"count": n, "first": 1} if n is not None else {}), "FORM": "QBLH"}
    cc = (region or "").upper()
    if cc:
        # without a country, bing picks the market from the language alone
        q.update(cc=cc, mkt=f"{lang}-{cc}")
    if (params or {}).get("time"):
        q["filters"] = _time_filter(params["time"])
    if safe_value(SAFE, params):
        q["adlt"] = safe_value(SAFE, params)
    return q


async def search(http, query, lang, region, n, params=None):
    resp = await http.get(NAME, URL, lang=lang, referer=HOME, params=query_params(query, lang, region, params, n),
                          check=False)
    result = HitsResult(settle(resp, parse, query)[:n])
    result.corrected = find_correction(resp.text)
    return result


def browser_url(query, lang, region, params=None):
    """the results page with language, market and freshness, for the real
    browser when this client is blocked (engines.run)."""
    return f"{URL}?{urlencode(query_params(query, lang, region, params))}"
