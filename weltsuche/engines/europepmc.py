"""europe pmc, embl-ebi's index of the life-science literature: pubmed,
pmc's full texts, preprints (biorxiv, medrxiv, research square), patents
and guidelines, through its rest api (json, no key). a hit names whether
the full text is open in europe pmc, its pmcid and its citation count, and
opens with its abstract: resultType core carries it, and on 2026-11-28 its
answers came no slower than lite's (8 each over five queries: core 0.3 to
31 s, median 10 s; lite 0.5 to 38 s, median 19 s; the server was slow that
afternoon either way) at 7 to 9 times the bytes."""

from .common import answer_shape, api_json, hits_of, plain

NAME = "europepmc"
HOME = "https://europepmc.org/"
# its search matches abstracts, full texts and mesh terms a hit does not
# show, so engines.run judges no decoy (review 2026-11-27)
HIDDEN_MATCHES = True
API = "https://www.ebi.ac.uk/europepmc/webservices/rest/search"


def to_hit(r):
    authors = (r.get("authorString") or "").rstrip(".")
    names = [a.strip() for a in authors.split(",") if a.strip()]
    journal = (r.get("journalInfo") or {}).get("journal") or {}
    # `or {}`: a null bookOrReportDetails failed .get (review 2026-11-27); a
    # preprint names its server there (PsyArXiv, bioRxiv, Research Square)
    venue = (journal.get("medlineAbbreviation") or journal.get("title")
             or (r.get("bookOrReportDetails") or {}).get("publisher") or "")
    facts = [plain(r.get("abstractText") or "")[:240], venue,
             r.get("pubYear") or "", ", ".join(names[:3]) + (" et al." if len(names) > 3 else ""),
             "open access" if r.get("isOpenAccess") == "Y" else "", r.get("pmcid") or "",
             f"{r['citedByCount']} citations" if isinstance(r.get("citedByCount"), int) else "",
             "preprint" if r.get("source") == "PPR" else ""]
    src, ident = r.get("source") or "", r.get("id") or ""
    return {"title": plain(r.get("title") or "").rstrip("."),
            "url": f"{HOME}article/{src}/{ident}" if src and ident else "",
            "snippet": " · ".join(f for f in facts if f), "doi": r.get("doi") or ""}


async def search(http, query, lang, region, n):
    data = await api_json(http, NAME, API, query, params={"query": query, "format": "json", "pageSize": n,
                                                          "resultType": "core"})
    with answer_shape():
        # read strictly: an empty answer has its resultList.result too (seen 2026-11-28), so
        # one without it is drift, not "no results"
        return hits_of(NAME, data["resultList"]["result"], to_hit)
