"""ncbi gene, the gene records of every sequenced organism, through ncbi's
e-utilities (esearch and esummary on db=gene, no key: 3 requests a second
per address, shared with pubmed). a hit is one gene: symbol, full name,
organism, chromosome location, aliases and the start of its summary."""

from .common import QueryError, answer_shape, api_json, hits_of

NAME = "ncbi_gene"
HOME = "https://www.ncbi.nlm.nih.gov/gene/"
# esearch matches phenotypes and summaries past what a hit shows, so
# engines.run judges no decoy (review 2026-11-27)
HIDDEN_MATCHES = True
# e-utilities' 3 requests a second are one pool per address: run beside
# pubmed in the medical set, its esummary got 429 (2026-11-25), so it is
# spaced and rested with pubmed
BREAKER = "pubmed"
EUTILS = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/"
SUMMARY_CHARS = 260


def to_hit(uid, doc):
    # a discontinued or replaced record has no name; its successor is listed on its own
    if not doc.get("name"):
        return None
    summary = " ".join((doc.get("summary") or "").split())
    summary = summary if len(summary) <= SUMMARY_CHARS else summary[:SUMMARY_CHARS - 1] + "…"
    org = (doc.get("organism") or {}).get("scientificname") or ""
    where = doc.get("maplocation") or (f"chromosome {doc['chromosome']}" if doc.get("chromosome") else "")
    facts = [f"gene id {uid}", org, where, f"aliases: {doc['otheraliases']}" if doc.get("otheraliases") else "",
             summary]
    title = " ".join(p for p in (doc.get("name"), f"({doc['description']})" if doc.get("description") else "") if p)
    return {"title": title or uid, "url": f"{HOME}{uid}", "snippet": " · ".join(f for f in facts if f)}


async def search(http, query, lang, region, n):
    # bucket=BREAKER: BREAKER alone rested ncbi_gene with pubmed but spaced its
    # requests in a queue of their own, so both engines' esearch went out in
    # the same instant, past e-utilities' 3 a second (review 2026-11-27)
    found = await api_json(http, NAME, EUTILS + "esearch.fcgi", query, bucket=BREAKER,
                           params={"db": "gene", "term": query, "retmode": "json", "retmax": n, "sort": "relevance"})
    with answer_shape():
        # read strictly: an empty answer has its esearchresult and idlist too
        # (seen 2026-11-28), so one without them is drift, not "no results"
        result = found["esearchresult"]
        if result.get("ERROR"):
            # e-utilities reports a malformed query at http 200, in ERROR
            raise QueryError(f"ncbi_gene: {result['ERROR']}")
        ids = result["idlist"]
        if not ids:
            return []
        docs = (await api_json(http, NAME, EUTILS + "esummary.fcgi", query, spaced=False, bucket=BREAKER,
                               params={"db": "gene", "id": ",".join(ids), "retmode": "json"}))["result"]
        return hits_of(NAME, ids, lambda uid: to_hit(uid, docs.get(uid) or {}))
