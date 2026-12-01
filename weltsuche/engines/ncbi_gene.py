"""ncbi gene, the gene records of every sequenced organism, through ncbi's
e-utilities (esearch and esummary on db=gene, no key: 3 requests a second
per address, shared with pubmed). a hit is one gene the query names: by its
symbol, its gene or protein name, or a disease or phenotype the gene is
annotated with, drug responses among them (`term`): symbol, full name,
organism, chromosome location, aliases and the start of its summary."""

import re

from .common import QueryError, answer_shape, api_json, hits_of

NAME = "ncbi_gene"
HOME = "https://www.ncbi.nlm.nih.gov/gene/"
# esearch matches phenotypes and summaries past what a hit shows, so
# engines.run judges no decoy (review 2026-11-27)
HIDDEN_MATCHES = True
RECORDS = True
# e-utilities' 3 requests a second are one pool per address: run beside
# pubmed in the medical set, its esummary got 429 (2026-11-25), so it is
# spaced and rested with pubmed
BREAKER = "pubmed"
EUTILS = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/"
SUMMARY_CHARS = 260
# a query in e-utilities' own syntax (a field tag, a phrase, a group, an
# operator) is sent as it is
_SYNTAX = re.compile(r'[\[\]()"]|\b(?:AND|OR|NOT)\b')
# the records are in latin script. e-utilities drops other letters: a field
# tag after "メトホルミン" was searched as a word, and "dis (distorted eye)"
# came back (2026-11-28)
_LATIN = re.compile(r"[A-Za-z]")
_LATIN_OR_DIGIT = re.compile(r"[A-Za-z0-9]")


def term(query):
    """esearch's term for a query: the genes whose record holds it, as
    esearch alone finds them, and that it names: as a disease or phenotype
    ([DIS]), as a gene or protein name ([TITL]), or by a word that is a
    symbol ([GENE]); its words in latin script name them. "" for a query
    with none. esearch alone answered drugs with genes whose generifs
    mention them: "erdafitinib" with HIF1A and P4HA2, "adalimumab" with IL6
    and BCL2; so asked, "erdafitinib" found none, "metformin" ATM and
    C11orf65 (annotated with metformin response), "type 2 diabetes" CDKN2A,
    FTO and TCF7L2 (2026-11-28)."""
    query = " ".join(query.split())
    if _SYNTAX.search(query):
        return query
    words = [w for w in query.split() if _LATIN_OR_DIGIT.search(w)]
    symbols = [f"{w}[GENE]" for w in words if _LATIN.search(w)]
    if not symbols:
        return ""
    named = " ".join(words)
    return f"({query}) AND ({' OR '.join([f'{named}[DIS]', f'{named}[TITL]', *symbols])})"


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
    asked = term(query)
    if not asked:
        return []
    # bucket=BREAKER: BREAKER alone rested ncbi_gene with pubmed but spaced its
    # requests in a queue of their own, so both engines' esearch went out in
    # the same instant, past e-utilities' 3 a second (review 2026-11-27)
    found = await api_json(http, NAME, EUTILS + "esearch.fcgi", query, bucket=BREAKER,
                           params={"db": "gene", "term": asked, "retmode": "json", "retmax": n, "sort": "relevance"})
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
