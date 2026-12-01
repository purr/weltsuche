"""zbmath open, the reviewing database of mathematics: journal articles,
books and proceedings with their reviews, mathematics subject
classification and links (doi, arxiv), through its rest api (json, no key,
added in 2023; ems magazine, "a rest api for zbmath open access"). the
query is zbmath's own search string, as on zbmath.org's search box.

a search without a match is answered with http 404 and a status that says
so (seen 2026-11-28), read as no results. its apache proxy answers now and
then with "502 proxy error" for a query it answered seconds before and after
(1 of 12 requests, whatever the headers, 2026-11-30)."""

import re

from .. import net
from .common import answer_shape, decode_json, hits_of, plain

NAME = "zbmath"
HOME = "https://zbmath.org/"
API = "https://api.zbmath.org/v1/document/_search"

# what zbmath writes in place of a review it may not show, and the pointer
# a review of a proceedings paper opens with (both seen 2026-11-28)
_WITHHELD = "contents unavailable due to conflicting licenses"
_COLLECTION = re.compile(r"^\[For the entire collection see [^\]]*\]\s*")


def _review(doc):
    for c in doc.get("editorial_contributions") or []:
        text = _COLLECTION.sub("", " ".join(plain(c.get("text") or "").split()))
        if text and _WITHHELD not in text:
            return text
    return ""


def to_hit(doc):
    title = doc.get("title") or {}
    links = doc.get("links") or []
    doi = next((x.get("identifier") or "" for x in links if x.get("type") == "doi"), "")
    arxiv = next((x.get("identifier") or "" for x in links if x.get("type") == "arxiv"), "")
    # "Csordas, George" as "George Csordas": joined by commas, the first
    # read as two people
    names = [" ".join(reversed((a.get("name") or "").split(", ", 1)))
             for a in (doc.get("contributors") or {}).get("authors") or []]
    msc = next(iter(doc.get("msc") or []), {}) or {}
    facts = [_review(doc)[:240], plain((doc.get("source") or {}).get("source") or "").rstrip("."),
             ", ".join(names[:3]) + (" et al." if len(names) > 3 else ""),
             f"msc {msc['code']}" if msc.get("code") else "", f"arXiv:{arxiv}" if arxiv else "",
             (doc.get("document_type") or {}).get("description") or "",
             f"zbl {doc['identifier']}" if doc.get("identifier") else ""]
    full = ": ".join(t for t in (title.get("title"), title.get("subtitle")) if t)
    return {"title": plain(full), "url": doc.get("zbmath_url") or "", "snippet": " · ".join(f for f in facts if f),
            "doi": doi}


async def search(http, query, lang, region, n):
    resp = await http.request(NAME, "GET", API, lang="en", document=False, check=False,
                              params={"search_string": query, "page": 0, "results_per_page": n})
    if resp.status_code == 404 and "No results found" in resp.text:
        # zbmath answers a search without a match with 404 and this status;
        # any other 404 (a moved endpoint) is judged by classify
        return []
    net.classify(resp, query, markers=False)
    with answer_shape():
        return hits_of(NAME, decode_json(resp, query)["result"], to_hit)
