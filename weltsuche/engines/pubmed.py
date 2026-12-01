"""pubmed, the us national library of medicine's index of biomedical and
life-science papers, with entries of the ncbi bookshelf (livertox,
lactmed, health technology reports), through ncbi's e-utilities (no key: 3
requests a second, x-ratelimit-limit 3 seen 2026-11-28). the ids of the
best matches first, then their summaries."""

from .common import QueryError, SINCE_DAYS, answer_shape, api_json, hits_of

NAME = "pubmed"
HOME = "https://pubmed.ncbi.nlm.nih.gov/"
# its search maps a query to mesh terms and matches abstracts a hit does not
# show, so engines.run judges no decoy: "vacuna dengue eficacia" came back as
# english titles holding "dengue" alone and was dropped (2026-11-28)
HIDDEN_MATCHES = True
EUTILS = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/"

# `time` as esearch's reldate (the last n days) on the publication date,
# datetype=pdat (e-utilities help, esearch)
PARAMS = {"time": ("day", "week", "month", "year")}


def to_hit(uid, doc):
    authors = [a.get("name", "") for a in doc.get("authors") or []]
    doi = next((i.get("value") or "" for i in doc.get("articleids") or [] if i.get("idtype") == "doi"), "")
    book = doc.get("booktitle") or ""
    title = doc.get("title") or book
    if book:
        # an ncbi bookshelf entry (livertox, lactmed, a reimbursement review)
        # read as "Erdafitinib. · 2012 · Review": its pubdate is the year its
        # book began (lactmed 2006, livertox 2012), its docdate the entry's
        # own last update (2022 Dec 1, the page's "references updated"; seen
        # 2026-11-28). a whole book can have an empty title
        source = f"{book} (ncbi bookshelf)" if book != title else "ncbi bookshelf"
        facts = [source, doc.get("publishername") or "",
                 f"updated {doc['docdate']}" if doc.get("docdate") else doc.get("pubdate") or ""]
    else:
        facts = [doc.get("source") or "", doc.get("pubdate") or ""]
    facts += [", ".join(authors[:3]) + (" et al." if len(authors) > 3 else ""), ", ".join(doc.get("pubtype") or []),
              # the doi has a field of its own; elocationid is the doi again, or a pii
              "" if doi else doc.get("elocationid") or ""]
    return {"title": title, "url": f"{HOME}{uid}/", "snippet": " · ".join(f for f in facts if f),
            "doi": doi}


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
