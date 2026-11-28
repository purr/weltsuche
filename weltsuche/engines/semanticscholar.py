"""semantic scholar, ai2's paper index with tldrs and citation counts. the
anonymous api shares one rate pool among every keyless client, so it often
answers 429; the breaker then rests it and openalex and crossref carry.
not in a set by default; ask for it by name."""

from .common import answer_shape, api_json, hits_of

NAME = "semanticscholar"
HOME = "https://www.semanticscholar.org/"
API = "https://api.semanticscholar.org/graph/v1/paper/search"
_FIELDS = "title,url,year,abstract,authors,venue,citationCount,openAccessPdf,externalIds"


def to_hit(p):
    authors = [a.get("name") or "" for a in p.get("authors") or []]
    pdf = (p.get("openAccessPdf") or {}).get("url")
    facts = [(p.get("abstract") or "")[:240], str(p.get("year") or ""),
             ", ".join(authors[:3]) + (" et al." if len(authors) > 3 else ""), p.get("venue") or "",
             f"{p.get('citationCount', 0)} citations", f"pdf {pdf}" if pdf else ""]
    return {"title": p.get("title") or "", "url": p.get("url") or "", "snippet": " · ".join(f for f in facts if f)}


async def search(http, query, lang, region, n):
    data = await api_json(http, NAME, API, query, params={"query": query, "limit": n, "fields": _FIELDS})
    with answer_shape():
        return hits_of(NAME, data.get("data") or [], to_hit)
