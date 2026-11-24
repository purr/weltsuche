"""crossref, the registry behind doi: every journal article, conference
paper, book chapter and report a publisher registered, with its doi link.
json api, no login."""

import re

from .common import api_json

NAME = "crossref"
HOME = "https://search.crossref.org/"
API = "https://api.crossref.org/works"

_TAGS = re.compile(r"<[^>]+>")
_FIELDS = "DOI,title,author,issued,container-title,abstract,is-referenced-by-count,type,URL"


def to_hit(item):
    title = " ".join((item.get("title") or [""])[:1])
    authors = [" ".join(p for p in (a.get("given"), a.get("family")) if p) for a in item.get("author") or []]
    year = ((item.get("issued") or {}).get("date-parts") or [[None]])[0][0]
    facts = [" ".join(_TAGS.sub(" ", item.get("abstract") or "").split())[:240], str(year or ""),
             ", ".join(authors[:3]) + (" et al." if len(authors) > 3 else ""),
             " ".join((item.get("container-title") or [""])[:1]), item.get("type") or "",
             f"{item.get('is-referenced-by-count', 0)} citations"]
    doi = item.get("DOI")
    return {"title": title, "url": f"https://doi.org/{doi}" if doi else item.get("URL") or "",
            "snippet": " · ".join(f for f in facts if f)}


async def search(http, query, lang, region, n):
    data = await api_json(http, NAME, API, query, params={"query": query, "rows": n, "select": _FIELDS})
    return [to_hit(i) for i in (data.get("message") or {}).get("items") or []]
