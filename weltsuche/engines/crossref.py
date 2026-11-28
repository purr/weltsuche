"""crossref, the registry behind doi: every journal article, conference
paper, book chapter and report a publisher registered, with its doi link.
json api, no login."""

import re

from .common import answer_shape, api_json, hits_of, plain, since_date

NAME = "crossref"
HOME = "https://search.crossref.org/"
API = "https://api.crossref.org/works"

# `time` as the filter from-pub-date:yyyy-mm-dd
PARAMS = {"time": ("day", "week", "month", "year")}

_TAGS = re.compile(r"<[^>]+>")
_FIELDS = "DOI,title,author,issued,container-title,abstract,is-referenced-by-count,type,URL"

# a table or figure of a paper has a doi of its own (peerj registers each);
# 2 of the 5 hits for "crispr off-target" were one (2026-10-30)
_PARTS = ("component",)


def _date(item):
    parts = ((item.get("issued") or {}).get("date-parts") or [[]])[0] or []
    return "-".join(f"{p:02d}" for p in parts if isinstance(p, int))


def _author(a):
    # an organisation as author has a name and no given or family name
    return a.get("name") or " ".join(p for p in (a.get("given"), a.get("family")) if p)


def to_hit(item):
    if item.get("type") in _PARTS:
        return None
    authors = [_author(a) for a in item.get("author") or []]
    cited = item.get("is-referenced-by-count")
    facts = [" ".join(_TAGS.sub(" ", item.get("abstract") or "").split())[:240], _date(item),
             ", ".join(authors[:3]) + (" et al." if len(authors) > 3 else ""),
             plain(" ".join((item.get("container-title") or [""])[:1])), item.get("type") or "",
             f"{cited} citations" if isinstance(cited, int) else ""]
    doi = item.get("DOI")
    # crossref titles carry markup such as <i>
    return {"title": plain(" ".join((item.get("title") or [""])[:1])),
            "url": f"https://doi.org/{doi}" if doi else item.get("URL") or "",
            "snippet": " · ".join(f for f in facts if f)}


async def search(http, query, lang, region, n, params=None):
    args = {"query": query, "rows": n, "select": _FIELDS}
    if (params or {}).get("time"):
        args["filter"] = f"from-pub-date:{since_date(params['time']).isoformat()}"
    data = await api_json(http, NAME, API, query, params=args)
    with answer_shape():
        return hits_of(NAME, (data.get("message") or {}).get("items") or [], to_hit)
