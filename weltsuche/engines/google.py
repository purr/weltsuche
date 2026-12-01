"""google, through its custom search element: the json that a site's embedded
google search box loads (cse.google.com/cse/element/v1), as searxng's
google_cse engine asks it (searx/engines/google_cse.py, read 2026-11-30).

google answers every current browser on www.google.com/search with a
javascript-only page since 2025-01. the basic page it kept for old phones
(an opera mini user agent, then searxng's samsung adtest recipe) answered
this client http 403 on all 43 searches of 2026-11-27 to 11-30 and on a probe
of 2026-11-30. the search element is another door to the same index: on
2026-11-30 it answered 18 searches within a minute, 0.2 to 0.4 s each, with
10 hits each and the target urls in plain, and honoured site:, filetype:,
start= and a date range.

the element needs the search engine id (cx) of a site that embeds it and the
token google's loader script (cse.js) hands out for that id. CX is
blackle.com's, the one searxng uses; its engine searches the whole web. the
token is kept TOKEN_TTL_S, as searxng keeps it, and fetched again after an
answer that is not a hit list.
"""

import datetime
import json
import time

from .. import net
from .common import HitsResult, ParseError, answer_shape, hits_of, safe_value

NAME = "google"
HOME = "https://www.google.com/"
URL = "https://cse.google.com/cse/element/v1"
LOADER = "https://www.google.com/cse/cse.js"
CX = "partner-pub-8993703457585266:4862972284"
REFERER = "https://cse.google.com/"
TOKEN_TTL_S = 3600
# searches this far apart, the floor of its pacing (engines._pacing): 12
# searches 1 s apart and 18 within a minute drew no refusal (2026-11-30);
# ENGINE_GAP_S's 5 s queued the eight searches of one research call 40 s deep
GAP_S = 1.0
# the element's largest page (searxng's page_size)
PAGE_MAX = 20
# a search that wants more than PAGE_MAX pages on with start=20, 40, ... up to
# this many results: one request a page, GAP_S apart, so a deep pool costs no
# more than one search each of the others. the element serves 100 at most, as
# the custom search api does
PAGES_MAX_RESULTS = 100
# a next page begins only with this much left of the run
PAGE_MIN_S = 3
# engines.run hands this engine more than PER_ENGINE_RESULTS (search.py)
PAGED = True

PARAMS = {"time": ("day", "week", "month", "year")}
_DAYS = {"day": 1, "week": 7, "month": 30, "year": 365}
# SAFE_SEARCH's levels in the element's own words (searxng's filter_mapping); unset, google's default stands
SAFE = {"off": "off", "moderate": "medium", "strict": "high"}

# {"cse_tok", "cselibv", "exp", "until"} while a token is fresh
_token: dict = {}


def _jsonp(text, what):
    """the object inside google's `/*O_o*/ _({...});` wrapping."""
    start, end = text.find("{"), text.rfind("}")
    try:
        data = json.loads(text[start:end + 1]) if 0 <= start < end else None
    except ValueError as e:
        raise ParseError(f"{what} is not the json google's search element sends ({e})") from e
    if not isinstance(data, dict):
        raise ParseError(f"{what} holds no json object")
    return data


async def _cse_token(http, lang):
    if _token and _token["until"] > time.monotonic():
        return _token
    resp = await http.request(NAME, "GET", LOADER, lang=lang, document=False, check=False, params={"cx": CX},
                              spaced=False)
    net.classify(resp, markers=False)
    # the options are the argument of the script's last call, `})({...});`: its code before them holds braces too
    text = resp.text
    opts = _jsonp(text[text.rfind("({") + 1:], "google's cse.js loader")
    if not opts.get("cse_token"):
        raise ParseError("google's cse.js loader names no cse_token")
    exp = opts.get("exp")
    _token.update(cse_tok=opts["cse_token"], cselibv=opts.get("cselibVersion", ""),
                  exp=",".join(exp) if isinstance(exp, list) else "", until=time.monotonic() + TOKEN_TTL_S)
    return _token


def to_hit(item):
    url = item.get("unescapedUrl")
    if not url:
        return None
    return {"title": item.get("titleNoFormatting") or "", "url": url, "snippet": item.get("contentNoFormatting") or ""}


def parse(data):
    """hits from the element's answer; its "error" object raises: 429 as a
    rate limit, anything else as drift, which also drops the token."""
    error = data.get("error")
    if error:
        message = error.get("message", "no message") if isinstance(error, dict) else str(error)
        if isinstance(error, dict) and error.get("code") == 429:
            raise net.RateLimited(f"google's search element: {message}")
        _token.clear()
        raise ParseError(f"google's search element answered an error: {message}")
    results = data.get("results")
    if results is None:
        # an empty search comes without "results" (zzqx probe, 2026-11-30); a cursor says it was a search
        if "cursor" in data or "context" in data:
            return []
        _token.clear()
        raise ParseError("google's search element answered neither results nor an error")
    with answer_shape():
        return hits_of(NAME, results, to_hit)


async def search(http, query, lang, region, n, params=None, end=None):
    """up to `n` hits, page after page while a full page came and PAGE_MIN_S
    are left before `end` (monotonic); a cut is named in the result's note."""
    n = min(n, PAGES_MAX_RESULTS)
    out = HitsResult()
    while len(out) < n:
        if out and end is not None and end - time.monotonic() < PAGE_MIN_S:
            out.note = f"google: {len(out)} results, the next page was not asked: the search's time was up"
            break
        num = min(max(n - len(out), 10), PAGE_MAX)
        page = await _page(http, query, lang, region, num, len(out), params)
        known = {h["url"] for h in out}
        out.extend(h for h in page if h["url"] not in known)
        if len(page) < num:
            break
    del out[n:]
    return out


async def _page(http, query, lang, region, num, start, params):
    token = await _cse_token(http, lang)
    q = {"rsz": "filtered_cse", "num": str(num), "hl": lang or "en", "cselibv": token["cselibv"],
         "cx": CX, "q": query, "cse_tok": token["cse_tok"], "callback": "_", "rurl": "", "searchtype": ""}
    safe = safe_value(SAFE, params)
    if safe:
        q["safe"] = safe
    if region:
        q["gl"] = region
    if token["exp"]:
        q["exp"] = token["exp"]
    if start:
        q["start"] = str(start)
    since = (params or {}).get("time")
    if since:
        end = datetime.date.today()
        start = end - datetime.timedelta(days=_DAYS[since])
        q["sort"] = f"date:r:{start:%Y%m%d}:{end:%Y%m%d}"
    resp = await http.request(NAME, "GET", URL, lang=lang, referer=REFERER, document=False, check=False, params=q,
                              gap=GAP_S)
    net.classify(resp, query, markers=False)
    return parse(_jsonp(resp.text, "google's search element answer"))
