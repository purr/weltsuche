"""pubmed, the us national library of medicine's index of biomedical and
life-science papers, through ncbi's e-utilities (no key: 3 requests a
second). the ids of the best matches first, then their summaries."""

from .common import QueryError, SINCE_DAYS, answer_shape, api_json, hits_of

NAME = "pubmed"
HOME = "https://pubmed.ncbi.nlm.nih.gov/"
EUTILS = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/"

# `time` as esearch's reldate (the last n days) on the publication date,
# datetype=pdat (e-utilities help, esearch)
PARAMS = {"time": ("day", "week", "month", "year")}


def to_hit(uid, doc):
    authors = [a.get("name", "") for a in doc.get("authors") or []]
    facts = [doc.get("source") or "", doc.get("pubdate") or "",
             ", ".join(authors[:3]) + (" et al." if len(authors) > 3 else ""),
             ", ".join(doc.get("pubtype") or []), doc.get("elocationid") or ""]
    return {"title": doc.get("title") or "", "url": f"{HOME}{uid}/", "snippet": " · ".join(f for f in facts if f)}


async def search(http, query, lang, region, n, params=None):
    args = {"db": "pubmed", "term": query, "retmode": "json", "retmax": n, "sort": "relevance"}
    if (params or {}).get("time"):
        args.update(reldate=SINCE_DAYS[params["time"]], datetype="pdat")
    found = await api_json(http, NAME, EUTILS + "esearch.fcgi", query, params=args)
    with answer_shape():
        # read strictly, as in ncbi_gene.py: an empty answer has its
        # esearchresult and idlist too (seen 2026-11-28), so one without them
        # is drift, not "no results"
        result = found["esearchresult"]
        if result.get("ERROR"):
            # e-utilities reports a malformed query at http 200, in ERROR
            raise QueryError(f"pubmed: {result['ERROR']}")
        ids = result["idlist"]
        if not ids:
            return []
        summaries = (await api_json(http, NAME, EUTILS + "esummary.fcgi", query, spaced=False,
                                    params={"db": "pubmed", "id": ",".join(ids), "retmode": "json"}))["result"]
        return hits_of(NAME, ids, lambda uid: to_hit(uid, summaries.get(uid) or {}))
