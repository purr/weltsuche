"""uniprot, the protein knowledgebase (swiss-prot, reviewed, and trembl),
through its rest api (rest.uniprot.org, json, no key). a hit is one entry:
accession, entry name, organism, genes, length and the start of its
function annotation. uniprot's own query syntax (gene:, organism_id:,
reviewed:true) passes as it is."""

from .common import answer_shape, api_json, hits_of

NAME = "uniprot"
HOME = "https://www.uniprot.org/"
# its search reads fields left out of a hit ("achondroplasia" finds FGFR3 by
# its disease note), so engines.run judges no decoy (review 2026-11-27)
HIDDEN_MATCHES = True
RECORDS = True
API ="https://rest.uniprot.org/uniprotkb/search"
_FIELDS = "accession,id,protein_name,gene_names,organism_name,length,cc_function"
FUNCTION_CHARS = 260


def _name(entry):
    desc = entry.get("proteinDescription") or {}
    rec = (desc.get("recommendedName") or {}).get("fullName") or {}
    sub = ((desc.get("submissionNames") or [{}])[0].get("fullName") or {})
    return rec.get("value") or sub.get("value") or ""


def to_hit(entry):
    acc = entry.get("primaryAccession") or ""
    genes = [(g.get("geneName") or {}).get("value") for g in entry.get("genes") or []]
    org = entry.get("organism") or {}
    function = " ".join(t.get("value") or "" for c in entry.get("comments") or []
                        if c.get("commentType") == "FUNCTION" for t in c.get("texts") or [])
    function = function if len(function) <= FUNCTION_CHARS else function[:FUNCTION_CHARS - 1] + "…"
    # "UniProtKB reviewed (Swiss-Prot)" or "UniProtKB unreviewed (TrEMBL)"
    kind = (entry.get("entryType") or "").lower()
    reviewed = "unreviewed" if "unreviewed" in kind else "reviewed" if "reviewed" in kind else ""
    length = (entry.get("sequence") or {}).get("length")
    facts = [f"{acc} {entry.get('uniProtkbId') or ''}".strip(), org.get("scientificName") or "",
             f"gene {', '.join(g for g in genes if g)}" if any(genes) else "",
             f"{length} aa" if length else "", reviewed, function]
    return {"title": _name(entry) or acc, "url": f"https://www.uniprot.org/uniprotkb/{acc}/entry" if acc else "",
            "snippet": " · ".join(f for f in facts if f)}


async def search(http, query, lang, region, n):
    data = await api_json(http, NAME, API, query, params={"query": query, "size": n, "format": "json",
                                                          "fields": _FIELDS})
    with answer_shape():
        # read strictly: an empty answer has its results list too (seen 2026-11-28), so
        # one without it is drift, not "no results"
        entries = data["results"]
        if "organism" not in query.lower():
            # human entries first, the rest in uniprot's order: "FGFR3" gave the
            # zebrafish entry before the human one (2026-11-28). a query that
            # names its organism (organism_id:10090) keeps uniprot's order
            entries = sorted(entries, key=lambda e: not (isinstance(e, dict) and isinstance(e.get("organism"), dict)
                                                         and e["organism"].get("scientificName") == "Homo sapiens"))
        return hits_of(NAME, entries, to_hit)
