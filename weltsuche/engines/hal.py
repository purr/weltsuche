"""hal, the french open archive of every field: articles, conference
papers, theses, reports and preprints of french research in every
language, many with their full text deposited, through its search api
(solr, json, no key). a hit names its pdf when hal holds the full text;
the link is its hal page, whose citation_pdf_url names the same pdf for
the reader (seen 2026-11-28)."""

from .common import answer_shape, api_json, hits_of, plain

NAME = "hal"
HOME = "https://hal.science/"
API = "https://api.archives-ouvertes.fr/search/"
# its search reads the whole abstract and keywords, a hit shows the
# abstract's first 240 characters: a thesis it found for "Kolmogorov Arnold
# networks" named them at character 604 alone (2026-11-30)
HIDDEN_MATCHES = True
FIELDS = ("halId_s,uri_s,title_s,subTitle_s,authFullName_s,producedDateY_i,journalTitle_s,conferenceTitle_s,"
          "docType_s,doiId_s,abstract_s,fileMain_s,openAccess_bool")

# hal's document types (api.archives-ouvertes.fr/ref/doctype, read
# 2026-11-28); a type not named here is shown by its code
KINDS = {"ART": "article", "COMM": "conference paper", "POSTER": "poster", "OUV": "book", "COUV": "book chapter",
         "UNDEFINED": "preprint or working paper", "REPORT": "report", "THESE": "thesis", "HDR": "habilitation",
         "MEM": "student thesis", "LECTURE": "lecture", "PATENT": "patent", "SOFTWARE": "software"}


def to_hit(doc):
    titles = doc.get("title_s") or []
    subtitle = next(iter(doc.get("subTitle_s") or []), "")
    title = f"{titles[0]}: {subtitle}" if titles and subtitle else (titles[0] if titles else "")
    names = doc.get("authFullName_s") or []
    venue = doc.get("journalTitle_s") or doc.get("conferenceTitle_s") or ""
    pdf = doc.get("fileMain_s") or ""
    facts = [" ".join(plain(next(iter(doc.get("abstract_s") or []), "")).split())[:240], venue,
             str(doc.get("producedDateY_i") or ""), ", ".join(names[:3]) + (" et al." if len(names) > 3 else ""),
             KINDS.get(doc.get("docType_s") or "", doc.get("docType_s") or ""), f"pdf: {pdf}" if pdf else ""]
    return {"title": plain(title), "url": doc.get("uri_s") or "", "snippet": " · ".join(f for f in facts if f),
            "doi": doc.get("doiId_s") or ""}


async def search(http, query, lang, region, n):
    data = await api_json(http, NAME, API, query, params={"q": query, "wt": "json", "rows": n, "fl": FIELDS})
    with answer_shape():
        # read strictly: an empty answer has its response.docs too (seen
        # 2026-11-28), so one without them is drift, not "no results"
        return hits_of(NAME, data["response"]["docs"], to_hit)
