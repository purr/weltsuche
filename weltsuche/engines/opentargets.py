"""open targets platform: genes/proteins (targets), diseases and drugs with
their associations, through the platform's public graphql api (no key,
no limit stated). a search returns targets, diseases and drugs that match the
query, each with its description and a link to its platform page; a second
request adds to the first target its most associated diseases, to the first
disease its most associated targets and to the first drug its mechanisms of
action.

platform: https://platform.opentargets.org/
api explorer: https://api.platform.opentargets.org/api/v4/graphql/browser"""

import logging

from curl_cffi.requests.exceptions import RequestException

from .. import net
from .common import ParseError, answer_shape, api_json, hits_of, plain

log = logging.getLogger("weltsuche.engines.opentargets")

NAME = "opentargets"
HOME = "https://platform.opentargets.org/"
# matches synonyms and trade names server-side; the hit may not show the
# query word
HIDDEN_MATCHES = True
RECORDS = True
API = "https://api.platform.opentargets.org/api/v4/graphql"

_QUERY = """
query Search($q: String!, $n: Int!) {
  search(queryString: $q, entityNames: ["target", "disease", "drug"],
         page: {index: 0, size: $n}) {
    hits {
      id
      entity
      name
      description
      category
    }
  }
}
"""

# the associations named for the first hit of each kind
ASSOCIATIONS = 5
DESCRIPTION_CHARS = 200
# what the second request asks of each kind of entity; its id is the variable of that name
_DETAILS = {
    "target": f"target(ensemblId: $target) {{ associatedDiseases(page: {{index: 0, size: {ASSOCIATIONS}}}) "
              f"{{ count rows {{ disease {{ name }} score }} }} }}",
    "disease": f"disease(efoId: $disease) {{ associatedTargets(page: {{index: 0, size: {ASSOCIATIONS}}}) "
               f"{{ count rows {{ target {{ approvedSymbol }} score }} }} }}",
    "drug": "drug(chemblId: $drug) { mechanismsOfAction { rows { mechanismOfAction } } }",
}

_URL = {
    "target": "https://platform.opentargets.org/target/",
    "disease": "https://platform.opentargets.org/disease/",
    "drug": "https://platform.opentargets.org/drug/",
}


def _to_hit(h, detail=""):
    entity = (h.get("entity") or "").lower()
    eid = h.get("id") or ""
    # the description, not the highlights: those repeated the name in <em>
    # tags ("<em>Erdafitinib</em> · <em>ERDAFITINIB</em>") or quoted another
    # entity ("Pancreatic carcinoma marker protein GA733-1" for urothelial
    # carcinoma, 2026-11-28)
    desc = plain(h.get("description") or "")
    desc = desc if len(desc) <= DESCRIPTION_CHARS else desc[:DESCRIPTION_CHARS - 1] + "…"
    category = ", ".join(c.replace("_", " ") for c in h.get("category") or [] if isinstance(c, str))
    facts = [entity, category, desc, detail]
    return {"title": h.get("name") or eid,
            "url": f"{_URL.get(entity, HOME)}{eid}" if eid else HOME,
            "snippet": " · ".join(f for f in facts if f)}


def _scored(rows, name):
    return ", ".join(f"{name(r)} {r['score']:.2f}" for r in rows if name(r))


def detail_line(entity, data):
    """what the second request answered for an entity of this kind, as one
    snippet fact."""
    if entity == "target":
        found = data["associatedDiseases"]
        rows = _scored(found["rows"], lambda r: r["disease"]["name"])
        return f"associated diseases ({found['count']:,}): {rows}" if rows else ""
    if entity == "disease":
        found = data["associatedTargets"]
        rows = _scored(found["rows"], lambda r: r["target"]["approvedSymbol"])
        return f"associated targets ({found['count']:,}): {rows}" if rows else ""
    return "; ".join(dict.fromkeys(r["mechanismOfAction"] for r in (data["mechanismsOfAction"] or {})["rows"]
                                   if r["mechanismOfAction"]))


async def details(http, query, hits):
    """{id: detail_line} of the first hit of each kind, in one request; {}
    when that request fails, which costs the search nothing."""
    first = {}
    for h in hits:
        if isinstance(h, dict) and h.get("entity") in _DETAILS and h.get("id") and h["entity"] not in first:
            first[h["entity"]] = h["id"]
    if not first:
        return {}
    text = (f"query Details({', '.join(f'${kind}: String!' for kind in first)}) "
            f"{{ {' '.join(_DETAILS[kind] for kind in first)} }}")
    try:
        data = await api_json(http, NAME, API, query, method="POST", spaced=False,
                              json_body={"query": text, "variables": first})
        with answer_shape():
            found = data["data"]
            return {first[kind]: detail_line(kind, found[kind]) for kind in first if found.get(kind)}
    except (net.Unavailable, net.Rejected, RequestException, ParseError) as e:
        # the associations only add detail to the hits in hand, as chembl's activities do
        log.warning("engine opentargets: the associations left out: %s", net.describe(e))
        return {}


async def search(http, query, lang, region, n):
    data = await api_json(http, NAME, API, query, method="POST",
                          json_body={"query": _QUERY, "variables": {"q": query, "n": n}})
    with answer_shape():
        if data.get("errors"):
            # graphql reports a query its schema refuses at http 200: read as
            # no results, a renamed field hid the drift
            raise ParseError(f"opentargets search: {str(data['errors'][0].get('message'))[:200]}")
        hits_raw = data["data"]["search"]["hits"]
        if not isinstance(hits_raw, list):
            raise ParseError("opentargets search: 'hits' is not a list")
    lines = await details(http, query, hits_raw)
    with answer_shape():
        return hits_of(NAME, hits_raw, lambda h: _to_hit(h, lines.get(h.get("id"), "")))
