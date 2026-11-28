"""openalex, the open catalogue of scholarly works: 250 million papers,
books and datasets from every field and language, with citation counts and
open-access links. json api, no login.

keyless use is allowed (help.openalex.org, "authentication", 2026-10-30)
but metered: one daily budget of $0.10 is shared by every keyless client on
the same ip address, and a search costs $0.001, so about 100 searches a
day; the budget resets at midnight utc. no key is sent: a key is tied to a
person's email address."""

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

# credits one search costs (help.openalex.org, "example costs")
SEARCH_CREDITS = 10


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
            "snippet": " · ".join(f for f in facts if f)}


async def search(http, query, lang, region, n, params=None):
    args = {"search": query, "per-page": n, "select": SELECT}
    if (params or {}).get("time"):
        args["filter"] = f"from_publication_date:{since_date(params['time']).isoformat()}"
    resp = await http.request(NAME, "GET", API, lang="en", document=False, check=False, params=args)
    left = resp.headers.get("x-ratelimit-remaining") or ""
    if resp.status_code == 429 and left.isdigit() and int(left) < SEARCH_CREDITS:
        # the day's keyless budget of this address is spent; every search is
        # refused until it resets, which x-ratelimit-reset counts down to
        raise net.RateLimited(f"openalex: the keyless daily budget is spent ({left} credits left, a search "
                              f"costs {SEARCH_CREDITS}); it resets at midnight utc",
                              net.retry_after_s(resp.headers.get("x-ratelimit-reset")))
    net.classify(resp, query, markers=False)
    with answer_shape():
        return hits_of(NAME, decode_json(resp, query).get("results") or [], to_hit)
