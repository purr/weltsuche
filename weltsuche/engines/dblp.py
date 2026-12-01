"""dblp, the computer science bibliography: journal articles, conference
papers and arxiv preprints with their venue, through its publication
search api (json, no key). dblp.org and its mirrors dblp.uni-trier.de and
dblp.dagstuhl.de answer a client they do not know with an anubis
proof-of-work page (http 202, seen 2026-11-28), which net.Http pays as a
browser does: the first search took 3.4 s, later ones carry the cookie it
earned and took under 3 s.

every word has to appear, each as the start of a word ("graph*
neural* network* oversmoothing*" is how dblp read a query, 2026-11-28), so
2 to 4 words of the subject work best."""

import re

from .common import answer_shape, api_json, hits_of, plain

NAME = "dblp"
HOME = "https://dblp.org/"
API = "https://dblp.org/search/publ/api"

# dblp tells namesakes apart by a number after the name ("Di Jin 0001")
_HOMONYM = re.compile(r"\s+\d{4}$")


def _listed(value):
    """dblp's json comes from xml: one author, venue or link is an object or
    a string, several are a list."""
    return value if isinstance(value, list) else [value] if value else []


def to_hit(hit):
    info = hit.get("info") or {}
    names = [_HOMONYM.sub("", a.get("text") or "") if isinstance(a, dict) else str(a)
             for a in _listed((info.get("authors") or {}).get("author"))]
    venue = ", ".join(str(v) for v in _listed(info.get("venue")))
    # as dblp cites it: "Inf. Sci. 746: 123437", "CoRR abs/2603.26140"
    where = " ".join(x for x in (venue, info.get("volume") or "") if x)
    where = f"{where}: {info['pages']}" if info.get("pages") else where
    # the electronic edition (a doi link, the proceedings' page, arxiv) is
    # the paper itself; the dblp record lists only its data
    ee = next(iter(_listed(info.get("ee"))), "")
    facts = [where, info.get("year") or "", ", ".join(names[:3]) + (" et al." if len(names) > 3 else ""),
             info.get("type") or "", "open access" if info.get("access") == "open" else ""]
    return {"title": plain(info.get("title") or "").rstrip("."), "url": ee or info.get("url") or "",
            "snippet": " · ".join(f for f in facts if f), "doi": info.get("doi") or ""}


async def search(http, query, lang, region, n):
    data = await api_json(http, NAME, API, query, params={"q": query, "format": "json", "h": n, "c": 0})
    with answer_shape():
        hits = data["result"]["hits"]
        # read strictly: an answer without a match has no "hit" at all, and
        # says so in @sent (seen 2026-11-28); one that sent hits without
        # them is drift
        return hits_of(NAME, _listed(hits["hit"]) if hits["@sent"] != "0" else [], to_hit)
