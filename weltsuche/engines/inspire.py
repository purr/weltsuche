"""inspire-hep, the literature database of high-energy physics: papers,
preprints, theses and conference contributions with their arxiv ids, dois
and citation counts, through its rest api (json, no key; "every ip
address is allowed 15 requests in a 5s window", most relevant first for a
query; github.com/inspirehep/rest-api-doc, read 2026-11-28). it takes
inspire's own syntax too: "t observation of a new particle" searched the
titles and found the atlas higgs paper first (2026-11-28).

a hit links to its arxiv abstract when it has one, a full text anyone can
read; else to its doi; else to its inspire record."""

from .common import answer_shape, api_json, hits_of, plain

NAME = "inspire"
HOME = "https://inspirehep.net/"
API = "https://inspirehep.net/api/literature"
# what a hit is made of; the rest of a record stays on the server. the first
# author and the collaboration, not every author: the atlas higgs discovery
# paper lists 2932, and two records with authors.full_name came to 100 kb
# (2026-11-28)
FIELDS = ("titles,first_author.full_name,author_count,collaborations.value,abstracts,publication_info,dois,"
          "arxiv_eprints,citation_count,control_number,document_type,earliest_date")


def _author(name):
    """inspire's "Family, Given" as "Given Family"."""
    family, _, given = name.partition(", ")
    return f"{given} {family}" if given else name


def _journal(info):
    p = next((p for p in info or [] if p.get("journal_title")), None)
    if p is None:
        return ""
    where = " ".join(str(x) for x in (p.get("journal_title"), p.get("journal_volume")) if x)
    first = p.get("artid") or p.get("page_start") or ""
    return f"{where}, {first}" if first else where


def to_hit(record):
    m = record.get("metadata") or {}
    ident = m.get("control_number")
    eprint = next((e.get("value") for e in m.get("arxiv_eprints") or [] if e.get("value")), "")
    doi = next((d.get("value") for d in m.get("dois") or [] if d.get("value")), "") or ""
    first = _author((m.get("first_author") or {}).get("full_name") or "")
    count = m.get("author_count") if isinstance(m.get("author_count"), int) else 1
    teams = ", ".join(f"{c['value']} Collaboration" for c in m.get("collaborations") or [] if c.get("value"))
    abstract = next((plain(a.get("value") or "") for a in m.get("abstracts") or [] if a.get("value")), "")
    cited = m.get("citation_count")
    facts = [abstract[:240], _journal(m.get("publication_info")), m.get("earliest_date") or "",
             teams or (first + (" et al." if count > 1 else "") if first else ""), f"arXiv:{eprint}" if eprint else "",
             ", ".join(m.get("document_type") or []), f"{cited} citations" if isinstance(cited, int) else ""]
    url = (f"https://arxiv.org/abs/{eprint}" if eprint else f"https://doi.org/{doi}" if doi
           else f"{HOME}literature/{ident}" if ident else "")
    return {"title": plain(next((t.get("title") for t in m.get("titles") or [] if t.get("title")), "")),
            "url": url, "snippet": " · ".join(f for f in facts if f), "doi": doi}


async def search(http, query, lang, region, n):
    data = await api_json(http, NAME, API, query, params={"q": query, "size": n, "fields": FIELDS})
    with answer_shape():
        # read strictly: an empty answer has its hits.hits too (seen
        # 2026-11-28), so one without them is drift, not "no results"
        return hits_of(NAME, data["hits"]["hits"], to_hit)
