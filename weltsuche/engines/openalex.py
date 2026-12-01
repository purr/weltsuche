"""openalex, the open catalogue of scholarly works: 250 million papers,
books and datasets from every field and language, with citation counts and
open-access links. json api, no login.

keyless use is allowed (help.openalex.org, "authentication", 2026-10-30)
but metered: one daily budget of $0.10 is shared by every keyless client on
the same ip address, and a search costs $0.001, so about 100 searches a
day; the budget resets at midnight utc. a free key (openalex.org/settings/api,
tied to an email address) has its own budget of $1 a day and 30 requests a
second (help.openalex.org/api/authentication, read 2026-11-30): put it in
OPENALEX_API_KEY. it goes as `Authorization: Bearer`, which the docs name as
equal to the `api_key` parameter, so the key stays out of logged urls and
off any other host a redirect leads to. the polite pool's `mailto` has been
ignored since february 2026 (help.openalex.org/api/deprecations) and is not
sent.

three more limits answer 429 (help.openalex.org, "authentication" and
"error handling", read 2026-11-28): 10 requests a second per address
without a key, 1 a second for a search with more than five AND, OR or NOT,
and, without a reason in the body, keyless searches while openalex's search
is under heavy load. the body's `reason` names which; `rate_limited` says
it in the engine's note."""

import json
import math

from .. import net
from .common import answer_shape, decode_json, hits_of, plain, since_date

NAME = "openalex"
HOME = "https://openalex.org/"
API = "https://api.openalex.org/works"

# `time` as the publication-date filter, from_publication_date:yyyy-mm-dd
PARAMS = {"time": ("day", "week", "month", "year")}

# the fields a hit is made of, the abstract's inverted index included; the
# rest stays on the server
SELECT = ("id,doi,display_name,publication_date,authorships,primary_location,cited_by_count,type,open_access,"
          "abstract_inverted_index")

# credits one search costs (help.openalex.org, "example costs"); a 200 on
# 2026-11-28 said X-RateLimit-Limit 1000, X-RateLimit-Credits-Used 10
SEARCH_CREDITS = 10

# the body's `reason` of a 429 (help.openalex.org/api/errors, read 2026-11-28)
LIMITS = {
    "requests_per_second": "more requests a second than this address may send without a key",
    "broad_boolean_query": "a search with more than five AND, OR or NOT came too soon after the one before",
    "wide_or_filter": "a filter joined more than ten topic or concept ids with |",
    "semantic_search": "a second semantic search within the second",
    "first_dollar": "a new account spent its first dollar faster than openalex allows",
    "daily_budget": "the keyless daily budget of this address is spent",
}


def abstract(inverted):
    """openalex ships abstracts as {word: [positions]}; back to text."""
    if not isinstance(inverted, dict):
        return ""
    words = {}
    for word, positions in inverted.items():
        for p in positions or []:
            words[p] = word
    return " ".join(words[i] for i in sorted(words))


def to_hit(w):
    loc = w.get("primary_location") or {}
    oa = (w.get("open_access") or {}).get("oa_url") or ""
    doi = w.get("doi") or ""
    # the doi first, so the paper merges with crossref's https://doi.org/
    # hit instead of being listed twice; the readable copy goes in the snippet
    url = doi or oa or loc.get("landing_page_url") or w.get("id") or ""
    authors = [(a.get("author") or {}).get("display_name") or "" for a in w.get("authorships") or []]
    venue = (loc.get("source") or {}).get("display_name") or ""
    facts = [abstract(w.get("abstract_inverted_index"))[:240], w.get("publication_date") or "",
             ", ".join(authors[:3]) + (" et al." if len(authors) > 3 else ""), venue,
             f"{w.get('cited_by_count', 0)} citations", f"open access: {oa}" if oa and oa != url else ""]
    return {"title": plain(w.get("display_name") or w.get("title") or ""), "url": url,
            "snippet": " · ".join(f for f in facts if f), "doi": doi}


def rate_limited(resp):
    """net.RateLimited for openalex's 429, naming the limit its body gives
    (LIMITS), what is left of the day's budget and how long to wait.

    net.quota reads openalex's headers on every other answer
    (Http._rest_on_quota), but leaves a 429 to its caller, and a
    daily-budget 429 may come without x-ratelimit-remaining, its body's
    `reason` then the only sign (2026-11-30). so a 429 is read here alone;
    hand it to net.quota once a live daily-budget 429 shows its headers."""
    try:
        body = json.loads(resp.text or "")
    except (ValueError, RecursionError):
        # a 429 without json still says it is one; only the reason is unknown
        body = None
    body = body if isinstance(body, dict) else {}
    reason = body.get("reason") if isinstance(body.get("reason"), str) else ""
    left = resp.headers.get("x-ratelimit-remaining") or ""
    left = int(left) if left.isascii() and left.isdigit() else None
    if reason == "daily_budget" or (left is not None and left < SEARCH_CREDITS):
        # every search is refused until the budget resets, which
        # x-ratelimit-reset counts down to
        spent = f" ({left} credits left, a search costs {SEARCH_CREDITS})" if left is not None else ""
        return net.RateLimited(f"openalex: {LIMITS['daily_budget']}{spent}; it resets at midnight utc",
                               net.retry_after_s(resp.headers.get("x-ratelimit-reset")))
    wait = net.retry_after_s(resp.headers.get("retry-after"))
    if wait is None and isinstance(body.get("retryAfter"), (int, float)) and math.isfinite(body["retryAfter"]):
        wait = max(1, math.ceil(body["retryAfter"]))
    if reason:
        what = LIMITS.get(reason, f"a limit openalex calls {reason!r}")
        if isinstance(body.get("perSecondLimit"), int):
            what += f", {body['perSecondLimit']} a second"
    else:
        # three single searches minutes apart got such a 429 (253 bytes,
        # Retry-After 34 to 38 s) on 2026-11-28, a day whose budget stood at
        # 980 of 1000 credits; a per-second 429 asks for about 1 s
        what = "a 429 without a reason, which openalex gives keyless searches while its search is under heavy load"
    # "day's", not "daily": papers._openalex reads "daily budget" in the
    # breaker's reason as the spent budget, which lets lookups go on
    budget = f"; the day's budget is not spent: {left} credits left, a search costs {SEARCH_CREDITS}" if left else ""
    return net.RateLimited(f"openalex: {what}{budget}", wait)


async def search(http, query, lang, region, n, params=None):
    args = {"search": query, "per-page": n, "select": SELECT}
    if (params or {}).get("time"):
        args["filter"] = f"from_publication_date:{since_date(params['time']).isoformat()}"
    key = http.config.OPENALEX_API_KEY
    resp = await http.request(NAME, "GET", API, lang="en", document=False, check=False, params=args,
                              extra_headers={"Authorization": f"Bearer {key}"} if key else None)
    if resp.status_code == 429:
        raise rate_limited(resp)
    net.classify(resp, query, markers=False)
    with answer_shape():
        return hits_of(NAME, decode_json(resp, query).get("results") or [], to_hit)
