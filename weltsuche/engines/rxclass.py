"""rxclass, the us national library of medicine's drug classes: atc,
established pharmacologic class, mechanism of action, physiologic effect,
the diseases a drug may treat or prevent and is contraindicated with
(med-rt), va classes and dea schedules, through rxnav's rest api
(https://rxnav.nlm.nih.gov/REST/rxclass/, no key; at most 20 requests a
second per address, as its terms of service say, read 2026-11-28).

one search asks, at once, for the classes the query names (class/byName: a
class's name or synonym, case aside: "type 2 diabetes" is the disease
"Diabetes Mellitus, Type 2", "migraine" "Migraine Disorders") and for the
classes of the drug it names (class/byDrugName: a generic or brand name,
"Lipitor" finds atorvastatin's), then for the members of the first CLASSES
classes: two to four requests. a drug's hit names its classes by kind, a
class's hit its member drugs. snomed ct's classes are left out: their use
falls under the snomed ct affiliate licence, as rxnav's terms of service
say.

a colloquial class name ("statin", "beta blocker", "ACE inhibitor") and a
misspelt drug found nothing there (2026-11-28). when neither request finds
anything, the query is looked up in the established pharmacologic classes
(fda's epc, rxclass's allClasses, downloaded once per CLASSES_TTL_S and
indexed by word): the classes whose names hold its words, or the class its
colloquial name stands for (_CALLED); else rxnorm's spelling of the drug
it names (approximateTerm, rxnorm.best_match) is asked for by name."""

import asyncio
import re
import time
from urllib.parse import urlencode

from . import rxnorm
from .common import ParseError, answer_shape, api_json, hits_of

NAME = "rxclass"
HOME = "https://mor.nlm.nih.gov/RxClass/"
# a brand finds its ingredient's classes ("Lipitor": atorvastatin's), and a
# hit names the ingredient, which engines.run's decoy check would take for a decoy
HIDDEN_MATCHES = True
RECORDS = True
API = "https://rxnav.nlm.nih.gov/REST/rxclass/"

# the classes the query names whose members are asked for
CLASSES = 2
# the source and relation that tie a class of each type to its drugs
# (rxclass's overview, read 2026-11-28); snomed ct's types are not here
_MEMBERS = {"DISEASE": ("MEDRT", "may_treat"), "EPC": ("DAILYMED", "has_EPC"), "MOA": ("DAILYMED", "has_MoA"),
            "PE": ("DAILYMED", "has_PE"), "PK": ("MEDRT", "has_PK"), "CHEM": ("DAILYMED", "has_Chemical_Structure"),
            "ATC1-4": ("ATC", ""), "TC": ("FMTSME", "has_TC"), "VA": ("VA", "has_VAClass"),
            "SCHEDULE": ("RXNORM", "has_schedule"), "CVX": ("CDC", "isa_CVX")}
_TYPES = {"DISEASE": "disease", "EPC": "established pharmacologic class", "MOA": "mechanism of action",
          "PE": "physiologic effect", "PK": "pharmacokinetics", "CHEM": "chemical structure", "ATC1-4": "atc class",
          "TC": "therapeutic category", "VA": "va class", "SCHEDULE": "schedule", "CVX": "vaccine group"}
# a drug's classes, by (class type, relation as the api writes it), in the
# order its hit names them
_LABELS = {("ATC1-4", ""): "ATC", ("EPC", "has_epc"): "class", ("MOA", "has_moa"): "mechanism",
           ("PE", "has_pe"): "effect", ("DISEASE", "may_treat"): "may treat",
           ("DISEASE", "may_prevent"): "may prevent", ("DISEASE", "may_diagnose"): "may diagnose",
           ("PK", "has_pk"): "pharmacokinetics", ("TC", "has_tc"): "therapeutic category",
           ("VA", "has_vaclass"): "va class", ("SCHEDULE", "has_schedule"): "schedule",
           ("CVX", "isa_cvx"): "vaccine group", ("DISEASE", "induces"): "may induce",
           ("DISEASE", "ci_with"): "contraindicated with"}
_ORDER = list(dict.fromkeys(_LABELS.values()))
# the sources of a drug's own classes: atcprod's and the va's extended classes
# are its products', snomed ct's fall under its licence
_SOURCES = ("ATC", "DAILYMED", "FDASPL", "MEDRT", "FMTSME", "VA", "RXNORM", "CDC")

# the established pharmacologic classes: 762 in 68 kb on 2026-11-29, kept in
# this process for CLASSES_TTL_S as ema's report is; a failed download fails
# the search, as ema's does
EPC_LIST = API + "allClasses.json"
CLASSES_TTL_S = 12 * 3600
# what people call a class whose epc name holds no word of it, and the epc
# class they mean; a plural is taken as its singular (_fold). each class
# name is one of the list of 2026-11-29: rxclass's spelling suggestion for
# "statin" was nystatin, and no class's name holds the word
_CALLED = {
    "statin": "HMG-CoA Reductase Inhibitor", "ace inhibitor": "Angiotensin Converting Enzyme Inhibitor",
    "arb": "Angiotensin 2 Receptor Blocker", "sartan": "Angiotensin 2 Receptor Blocker",
    "ssri": "Serotonin Reuptake Inhibitor", "snri": "Serotonin and Norepinephrine Reuptake Inhibitor",
    "nsaid": "Nonsteroidal Anti-inflammatory Drug", "ppi": "Proton Pump Inhibitor",
    "triptan": "Serotonin-1b and Serotonin-1d Receptor Agonist", "maoi": "Monoamine Oxidase Inhibitor",
    "tca": "Tricyclic Antidepressant", "dpp4 inhibitor": "Dipeptidyl Peptidase 4 Inhibitor",
    "gliptin": "Dipeptidyl Peptidase 4 Inhibitor", "sglt2 inhibitor": "Sodium-Glucose Cotransporter 2 Inhibitor",
    "gliflozin": "Sodium-Glucose Cotransporter 2 Inhibitor", "tnf inhibitor": "Tumor Necrosis Factor Blocker",
    "tnf blocker": "Tumor Necrosis Factor Blocker", "pde5 inhibitor": "Phosphodiesterase 5 Inhibitor"}
_WORD = re.compile(r"[^\W_]+")

_epc = {"at": 0.0, "classes": [], "words": {}}
_lock = asyncio.Lock()


def listed(data, outer, inner):
    """the list an rxclass answer holds under data[outer][inner]: [] for
    the {} it answers when nothing matches (seen 2026-11-28); an answer of
    another shape is drift."""
    if not data:
        return []
    if outer not in data:
        raise ParseError(f"rxclass answered without {outer}: {', '.join(list(data)[:5])}")
    return data[outer].get(inner) or []


def _class_of(info):
    """(rxcui, name, label, class) of one row of byDrugName's answer that an
    ingredient's hit names, None for another row: a salt's or a product's
    classes repeat their ingredient's."""
    concept, item = info["minConcept"], info["rxclassMinConceptItem"]
    label = _LABELS.get((item["classType"], str(info.get("rela") or "").casefold()))
    if concept.get("tty") != "IN" or not label or info.get("relaSource") not in _SOURCES:
        return None
    return concept["rxcui"], concept["name"], label, f"{item['classId']} {item['className']}" if label == "ATC" \
        else item["className"]


def drug_hits(rows):
    """one hit per ingredient of `rows` (_class_of's), its classes by kind."""
    drugs = {}
    for rxcui, name, label, cls in rows:
        drugs.setdefault((rxcui, name), {}).setdefault(label, {})[cls] = None
    return [{"title": f"{name}: drug classes", "url": f"{API}class/byRxcui.json?{urlencode({'rxcui': rxcui})}",
             "snippet": " · ".join([f"RxNorm {rxcui}"] + [f"{label}: {', '.join(classes[label])}" for label in _ORDER
                                                           if label in classes])}
            for (rxcui, name), classes in drugs.items()]


def _members_params(c):
    source, rela = _MEMBERS[c["classType"]]
    return {"classId": c["classId"], "relaSource": source, **({"rela": rela} if rela else {})}


def class_hit(c, names):
    """a class's hit, `names` its member drugs, alphabetically."""
    params = _members_params(c)
    names = sorted(set(names), key=str.casefold)
    how = " ".join(v for v in (params["relaSource"], params.get("rela", "")) if v)
    facts = [f"{_TYPES[c['classType']]} {c['classId']}",
             f"{len(names)} drug{'' if len(names) == 1 else 's'} ({how}): {', '.join(names)}" if names else ""]
    return {"title": c["className"], "url": f"{API}classMembers.json?{urlencode(params)}",
            "snippet": " · ".join(f for f in facts if f)}


def _fold(word):
    """a word as the class index keeps it: casefolded, a plural as its
    singular ("blockers", "statins")."""
    word = word.casefold()
    # "is" is no singular's end to keep: SSRIs, SNRIs, MAOIs and PPIs found nothing (review 2026-11-29)
    return word[:-1] if len(word) > 3 and word.endswith("s") and not word.endswith(("ss", "us")) else word


def _folded(text):
    return [_fold(w) for w in _WORD.findall(str(text or ""))]


async def _classes(http, query):
    """(the established pharmacologic classes, {word: the indexes of the
    classes whose names hold it}), from rxclass's allClasses, downloaded
    once per CLASSES_TTL_S."""
    async with _lock:
        if not _epc["classes"] or time.time() - _epc["at"] > CLASSES_TTL_S:
            data = await api_json(http, NAME, EPC_LIST, query, spaced=False, params={"classTypes": "EPC"})
            with answer_shape():
                classes = [c for c in listed(data, "rxclassMinConceptList", "rxclassMinConcept") if isinstance(c, dict)
                           and c.get("classType") == "EPC" and c.get("classId") and c.get("className")]
            if not classes:
                # as ema's report without its records: kept, it found no class
                # for any query, and was downloaded again for each search
                raise ParseError("rxclass's list of established pharmacologic classes holds no class")
            words = {}
            for i, c in enumerate(classes):
                for w in _folded(c["className"]):
                    words.setdefault(w, set()).add(i)
            _epc.update(at=time.time(), classes=classes, words=words)
        return _epc["classes"], _epc["words"]


def epc_classes(classes, words, query):
    """the class of `classes` that the query's colloquial name stands for
    (_CALLED: "statins", "DPP-4 inhibitors"), else those whose names hold
    each word of the query, the closest first: the fewest words, then
    rxclass's order ("Calcium Channel Blocker" before "Dihydropyridine
    Calcium Channel Blocker")."""
    asked = _folded(query)
    # "dpp 4", "dpp4" and "DPP-4" alike
    called = _CALLED.get(re.sub(r"(?<=[^\W\d_]) (?=\d)", "", " ".join(asked)))
    if called:
        return [c for c in classes if c["className"] == called]
    if not asked:
        return []
    held = set.intersection(*(words.get(w, set()) for w in asked))
    return [classes[i] for i in sorted(held, key=lambda i: (len(_folded(classes[i]["className"])), i))]


async def _unnamed(http, query):
    """(drug rows, classes) for a query that neither the class names nor
    the drug names hold: the epc classes it names (epc_classes), else the
    classes of the drug rxnorm spells it as ("atorvastatine" is
    atorvastatin, rxnorm's close())."""
    classes, words = await _classes(http, query)
    found = epc_classes(classes, words, query)[:CLASSES]
    if found:
        return [], found
    top = await rxnorm.best_match(http, NAME, query, spaced=False)
    # the name asked for already
    if top is None or top[1].casefold() == query.strip().casefold():
        return [], []
    drug = await api_json(http, NAME, API + "class/byDrugName.json", query, spaced=False, params={"drugName": top[1]})
    with answer_shape():
        return hits_of(NAME, listed(drug, "rxclassDrugInfoList", "rxclassDrugInfo"), _class_of), []


async def search(http, query, lang, region, n):
    if not query.split():
        return []
    named, drug = await asyncio.gather(
        api_json(http, NAME, API + "class/byName.json", query, params={"className": query}),
        api_json(http, NAME, API + "class/byDrugName.json", query, spaced=False, params={"drugName": query}))
    with answer_shape():
        rows = hits_of(NAME, listed(drug, "rxclassDrugInfoList", "rxclassDrugInfo"), _class_of)
        # a drug's own chemical class ("Metformin") says nothing its hit does not
        found = {name.casefold() for _, name, _, _ in rows}
        classes = [c for c in listed(named, "rxclassMinConceptList", "rxclassMinConcept")
                   if c.get("classType") in _MEMBERS and str(c.get("className") or "").casefold() not in found]
        classes = classes[:CLASSES]
    if not rows and not classes:
        rows, classes = await _unnamed(http, query)
    with answer_shape():
        asks = [{**_members_params(c), "ttys": "IN"} for c in classes]
    answers = await asyncio.gather(*(api_json(http, NAME, API + "classMembers.json", query, spaced=False, params=ask)
                                     for ask in asks))
    with answer_shape():
        members = [hits_of(NAME, listed(a, "drugMemberGroup", "drugMember"), lambda m: m["minConcept"]["name"])
                   for a in answers]
        return (drug_hits(rows) + [class_hit(c, names) for c, names in zip(classes, members)])[:n]
