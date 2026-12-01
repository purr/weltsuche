"""clinpgx, the pharmacogenomics knowledgebase that joins pharmgkb, cpic and
pharmcat (as its api page says, 2026-11-28): how genes change what a drug
does, through its rest api (https://api.clinpgx.org/v1/, no key; it asks for
at most 2 requests a second; checked 2026-11-28). the query is looked up as
a drug, its first words too, else as a gene symbol; for the first found,
its dosing guidelines (cpic, dpwg and others), the pharmacogenomic
annotations of drug labels (fda, ema, pmda, health canada: "Testing
Required", "Actionable PGx") and its clinical annotations by level of
evidence (1A strongest) are read, a hit each, in that order. four to nine
requests, one after the other and GAP_S apart, each about 0.8 s
(2026-11-28)."""

import re

from .. import net
from .common import answer_shape, decode_json, hits_of, plain

NAME = "clinpgx"
HOME = "https://www.clinpgx.org/"
# an api serves no decoys: a hit is an annotation of the one drug or gene a
# word of the query named, where engines.run's decoy check wants two of a
# longer query's words
HIDDEN_MATCHES = True
RECORDS = True
API = "https://api.clinpgx.org/v1/data/"
SITE = "https://www.clinpgx.org/"

# the api's own limit: 2 requests a second
GAP_S = 0.5
# the drug names tried: the whole query, then its words
NAME_TRIES = 3
SUMMARY_CHARS = 260
# a label's testing level, most binding first (clinpgx's terms)
_TESTING = ("Testing Required", "Testing Recommended", "Actionable PGx", "Informative PGx", "No Clinical PGx",
            "Criteria Not Met")
_LEVELS = ("1A", "1B", "2A", "2B", "3", "4")
_WORD = re.compile(r"[\w,()'-]{3,}")
# a word that may be a gene symbol: with a digit, in capitals as typed, or short ("tpmt")
_SYMBOL = re.compile(r"[A-Za-z][\w-]*\d[\w-]*|[A-Z][A-Z0-9-]+|[A-Za-z]{2,5}")


def tries(query):
    """the names a query is looked up by, in order."""
    words = query.split()
    return list(dict.fromkeys([" ".join(words), *(w for w in words if _WORD.fullmatch(w))]))[:NAME_TRIES]


async def _data(http, query, path, params):
    """the data of one api answer, [] for its "no results matching
    criteria", which comes as http 404."""
    resp = await http.request(NAME, "GET", API + path, lang="en", document=False, check=False, gap=GAP_S,
                              params={**params, "view": "base"})
    if resp.status_code == 404 and "No results matching criteria" in resp.text:
        return []
    net.classify(resp, query, markers=False)
    with answer_shape():
        data = decode_json(resp, query)["data"]
        return data if isinstance(data, list) else [data]


def _summary(annotation):
    text = plain((annotation.get("summaryMarkdown") or {}).get("html") or "")
    return text if len(text) <= SUMMARY_CHARS else text[:SUMMARY_CHARS - 1] + "…"


def _genes(annotation, key="relatedGenes"):
    return ", ".join(g["symbol"] for g in annotation.get(key) or [] if g.get("symbol"))


def guideline_hit(g):
    facts = [f"{g.get('source') or ''} guideline".strip(), _genes(g),
             "dosing recommendation" if g.get("recommendation") else "no dosing recommendation", _summary(g)]
    return {"title": g.get("name") or g["id"], "url": f"{SITE}guidelineAnnotation/{g['id']}",
            "snippet": " · ".join(f for f in facts if f)}


def label_hit(label):
    testing = (label.get("testing") or {}).get("term") or ""
    facts = [f"{label.get('source') or ''} drug label".strip(), testing, _genes(label),
             label.get("biomarkerStatus") or "", _summary(label)]
    return {"title": label.get("name") or label["id"], "url": f"{SITE}labelAnnotation/{label['id']}",
            "snippet": " · ".join(f for f in facts if f)}


def clinical_hit(a):
    level = (a.get("levelOfEvidence") or {}).get("term") or ""
    location = a.get("location") or {}
    phenotypes = "; ".join(" ".join(p["phenotype"].split()) for p in a.get("allelePhenotypes") or []
                           if p.get("phenotype"))
    phenotypes = phenotypes if len(phenotypes) <= SUMMARY_CHARS else phenotypes[:SUMMARY_CHARS - 1] + "…"
    facts = [f"clinical annotation, level {level}" if level else "clinical annotation",
             ", ".join(t for t in a.get("types") or [] if isinstance(t, str)), _genes(location, "genes"), phenotypes]
    return {"title": a.get("name") or str(a["id"]), "url": f"{SITE}summaryAnnotation/{a['id']}",
            "snippet": " · ".join(f for f in facts if f)}


def _rank(order, value):
    return order.index(value) if value in order else len(order)


async def _found(http, query):
    """("chemical" or "gene", its clinpgx id, its name or symbol) of what the
    query names, None for nothing."""
    for name in tries(query):
        chemicals = await _data(http, query, "chemical", {"name": name})
        if chemicals:
            return "chemical", chemicals[0]["id"], chemicals[0]["name"]
    for word in [w for w in query.split() if _SYMBOL.fullmatch(w)][:NAME_TRIES]:
        genes = await _data(http, query, "gene", {"symbol": word.upper()})
        if genes:
            return "gene", genes[0]["id"], genes[0]["symbol"]
    return None


async def search(http, query, lang, region, n):
    with answer_shape():
        found = await _found(http, query)
    if found is None:
        return []
    kind, pid, name = found
    if kind == "chemical":
        asked = {"guidelineAnnotation": {"relatedChemicals.accessionId": pid},
                 "label": {"relatedChemicals.accessionId": pid},
                 "summaryAnnotation": {"relatedChemicals.accessionId": pid}}
    else:
        asked = {"guidelineAnnotation": {"relatedGenes.accessionId": pid}, "label": {"relatedGenes.symbol": name},
                 "summaryAnnotation": {"location.genes.symbol": name}}
    found_data = {path: await _data(http, query, path, params) for path, params in asked.items()}
    with answer_shape():
        labels = sorted(found_data["label"], key=lambda x: _rank(_TESTING, (x.get("testing") or {}).get("term")))
        clinical = sorted(found_data["summaryAnnotation"],
                          key=lambda x: _rank(_LEVELS, (x.get("levelOfEvidence") or {}).get("term")))
    return (hits_of(NAME, found_data["guidelineAnnotation"], guideline_hit) + hits_of(NAME, labels, label_hit)
            + hits_of(NAME, clinical, clinical_hit))[:n]
