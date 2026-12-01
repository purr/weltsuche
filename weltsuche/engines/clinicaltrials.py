"""clinicaltrials.gov, the us registry of clinical studies run anywhere in
the world, through its api v2 (json, no key). a hit is one study: its nct
number, phase, status, whether results are posted, conditions,
interventions, sponsor, start date and enrolment."""

from .common import answer_shape, api_json, hits_of

NAME = "clinicaltrials"
HOME = "https://clinicaltrials.gov/"
# query.term matches the whole study record, most of which a hit leaves out,
# so engines.run judges no decoy (review 2026-11-27)
HIDDEN_MATCHES = True
API ="https://clinicaltrials.gov/api/v2/studies"

# the fields a hit is made of; the rest of a study record stays on the server
_FIELDS = ("NCTId,BriefTitle,OverallStatus,Phase,Condition,InterventionName,HasResults,StartDate,"
           "EnrollmentCount,LeadSponsorName")
# the most conditions and interventions named in one snippet
_NAMED = 4


def _some(names):
    names = [n for n in names if n]
    return ", ".join(names[:_NAMED]) + (f" (+{len(names) - _NAMED})" if len(names) > _NAMED else "")


def to_hit(study):
    p = study.get("protocolSection") or {}
    ident = p.get("identificationModule") or {}
    status = p.get("statusModule") or {}
    design = p.get("designModule") or {}
    nct = ident.get("nctId") or ""
    # "PHASE2", "EARLY_PHASE1", "NA": as the registry's site writes them
    phases = "/".join(ph.replace("EARLY_", "early ").replace("PHASE", "phase ").lower()
                      for ph in design.get("phases") or [] if ph != "NA")
    enrolled = (design.get("enrollmentInfo") or {}).get("count")
    facts = [nct, phases, (status.get("overallStatus") or "").replace("_", " ").lower(),
             "results posted" if study.get("hasResults") else "no results posted",
             f"conditions: {_some((p.get('conditionsModule') or {}).get('conditions') or [])}",
             f"interventions: {_some([i.get('name') for i in (p.get('armsInterventionsModule') or {}).get('interventions') or []])}",
             ((p.get("sponsorCollaboratorsModule") or {}).get("leadSponsor") or {}).get("name") or "",
             f"start {(status.get('startDateStruct') or {}).get('date')}" if status.get("startDateStruct") else "",
             f"{enrolled} enrolled" if isinstance(enrolled, int) else ""]
    return {"title": ident.get("briefTitle") or nct, "url": f"https://clinicaltrials.gov/study/{nct}" if nct else "",
            "snippet": " · ".join(f for f in facts if f and not f.endswith(": "))}


async def search(http, query, lang, region, n):
    # sorted by relevance: unsorted, "pembrolizumab" gave an aml study and a liver
    # cancer study of another antibody first, "urothelial carcinoma" a melanoma
    # vaccine (2026-11-28)
    data = await api_json(http, NAME, API, query, params={"query.term": query, "pageSize": n, "fields": _FIELDS,
                                                          "sort": "@relevance"})
    with answer_shape():
        # read strictly: an empty answer has its studies list too (seen 2026-11-28), so
        # one without it is drift, not "no results"
        return hits_of(NAME, data["studies"], to_hit)
