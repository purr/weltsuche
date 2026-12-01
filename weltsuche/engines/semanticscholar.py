"""semantic scholar, ai2's paper index with tldrs and citation counts. the
anonymous api shares one rate pool among every keyless client, so its
relevance search often answers 429; the bulk search then answers in its
place, with the papers that hold every word of the query, most cited first
(its own words: no search relevance, all terms must be present). when both
are limited the breaker rests it, and openalex and crossref carry.

a key of one's own (free, by the form on semanticscholar.org/product/api;
sent as `x-api-key`, its api tutorial, read 2026-11-30) leaves the shared
pool for 1 request a second on every endpoint: SEMANTICSCHOLAR_API_KEY in
config.py. keyless it stays in no engine set (LEFT_OUT); with a key, name
it in a set."""

import logging

from .. import net
from .common import answer_shape, api_json, hits_of

log = logging.getLogger("weltsuche.engines")

NAME = "semanticscholar"
HOME = "https://www.semanticscholar.org/"
API = "https://api.semanticscholar.org/graph/v1/paper/search"
BULK = f"{API}/bulk"
_FIELDS = "title,url,year,abstract,authors,venue,citationCount,openAccessPdf,externalIds"

LEFT_OUT = ("in no engine set without an api key: keyless clients share one rate pool, and its relevance search "
            "answered http 429 on 2026-11-28 and 2026-11-30; a free key of your own (the form on "
            "semanticscholar.org/product/api) goes in SEMANTICSCHOLAR_API_KEY")


def to_hit(p):
    authors = [a.get("name") or "" for a in p.get("authors") or []]
    pdf = (p.get("openAccessPdf") or {}).get("url")
    facts = [(p.get("abstract") or "")[:240], str(p.get("year") or ""),
             ", ".join(authors[:3]) + (" et al." if len(authors) > 3 else ""), p.get("venue") or "",
             f"{p.get('citationCount', 0)} citations", f"pdf {pdf}" if pdf else ""]
    doi = (p.get("externalIds") or {}).get("DOI") or ""
    return {"title": p.get("title") or "", "url": p.get("url") or "", "snippet": " · ".join(f for f in facts if f),
            "doi": doi}


async def search(http, query, lang, region, n):
    asked = {"query": query, "fields": _FIELDS}
    key = http.config.SEMANTICSCHOLAR_API_KEY
    headers = {"x-api-key": key} if key else None
    try:
        data = await api_json(http, NAME, API, query, params={**asked, "limit": n}, headers=headers)
    except net.Unavailable:
        raise
    except net.RateLimited as e:
        # /paper/search answered this client 429 three times and again on
        # 2026-11-28 while /paper/search/bulk answered 200. the bulk search
        # takes no limit: it sent all 329 papers holding the words, 760 kb
        log.info("engine %s: %s; asking the bulk search, most cited first", NAME, e)
        data = await api_json(http, NAME, BULK, query, params={**asked, "sort": "citationCount:desc"},
                              headers=headers)
    with answer_shape():
        return hits_of(NAME, (data.get("data") or [])[:n], to_hit)
