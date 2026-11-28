"""the german federal law information system (rechtsinformationen.bund.de,
"neuris", in its test phase), through its open api: the decisions of the
federal courts (bgh, bverwg, bfh, bag, bsg, bpatg, bverfg) that
rechtsprechung-im-internet.de publishes, with the same document numbers.
that portal's own search needs a form tied to its session (sughashcode,
2026-11-25); this api answers a plain get with json. a hit is one
decision: court, type, date, file number, ecli, its headline and the
passage that matched; the link is the decision's full text as html."""

from .common import answer_shape, api_json, hits_of, plain

NAME = "rechtsinformationen"
HOME = "https://testphase.rechtsinformationen.bund.de/"
API = "https://testphase.rechtsinformationen.bund.de/v1/rechtsprechung"


def to_hit(member):
    d = member.get("item") or {}
    doc = d.get("documentNumber") or ""
    match = next((m.get("text") for m in member.get("textMatches") or [] if m.get("text")), "")
    facts = [" ".join(p for p in (d.get("courtName"), d.get("judicialBody")) if p), d.get("documentType") or "",
             d.get("decisionDate") or "", ", ".join(d.get("fileNumbers") or []), d.get("ecli") or "",
             plain(d.get("titleLine") or "").strip("()"), plain(match)]
    return {"title": d.get("headline") or doc, "url": f"{API}/{doc}.html" if doc else "",
            "snippet": " · ".join(f for f in facts if f)}


async def search(http, query, lang, region, n):
    data = await api_json(http, NAME, API, query, lang="de", params={"searchTerm": query, "size": n})
    with answer_shape():
        # read strictly: an empty answer has its member list too (seen 2026-11-28), so
        # one without it is drift, not "no results"
        return hits_of(NAME, data["member"], to_hit)
