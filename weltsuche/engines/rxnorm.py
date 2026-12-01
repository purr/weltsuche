"""rxnorm, the us national library of medicine's normalized names of the
drugs on the us market, through rxnav's rest api (https://rxnav.nlm.nih.gov/REST/,
no key; at most 20 requests a second per address, as its terms of service
say, read 2026-11-28). one search asks approximateTerm for the concepts
closest to the query, which finds a misspelling ("acetominophen"), a brand
("Lipitor") and the synonyms of its other sources (drugbank's german
"Acetylsalicylsäure" for aspirin), keeps the first whose names hold one
close to the query (`close`), and asks for that concept's ingredients,
brands, combinations and dose forms: two requests. a hit is that concept,
named as rxnorm names it."""

import re
from difflib import SequenceMatcher

from .common import answer_shape, api_json

NAME = "rxnorm"
HOME = "https://mor.nlm.nih.gov/RxNav/"
# a hit is the drug a misspelt or foreign name stands for ("acetominophen" is
# acetaminophen), which engines.run's decoy check would take for a decoy
HIDDEN_MATCHES = True
RECORDS = True
API = "https://rxnav.nlm.nih.gov/REST/"
PAGE = "https://mor.nlm.nih.gov/RxNav/search?searchBy=RXCUI&searchTerm="

# approximateTerm's candidates read; it lists one per name and source, eight
# of them erdafitinib's (2026-11-28)
CANDIDATES = 20
# how close a one-word query must be to a name (difflib's ratio):
# "acetominophen" is 0.92 of acetaminophen, "ibuprofin" 0.89 of ibuprofen
# and "atorvastatine" 0.96 of atorvastatin, while "statin" is 0.75 of
# Bio-Statin, a brand of nystatin, and "metformin" 0.78 of "metformin
# Pill", a dose form group (measured 2026-11-28)
CLOSE = 0.85
# the brands, combinations and dose forms named in a hit
SHOWN = 6
# the related concepts asked for; with SCD and SBD, acetaminophen's answer
# lists hundreds of products (its allrelated answer was 383 kb, 2026-11-28)
_RELATED = "IN MIN BN DF"
_KINDS = {"IN": "ingredient", "PIN": "precise ingredient", "MIN": "combination of ingredients", "BN": "brand name",
          "DF": "dose form", "SCD": "clinical drug", "SBD": "branded drug", "SCDC": "clinical drug component",
          "SBDC": "branded drug component"}
_WORD = re.compile(r"[^\W_]+")


def close(query, name):
    """whether `name` is the query, or near it: within CLOSE of it as a
    whole, or, for a query of several words, holding each of them as a word
    ("zocor 10 mg" and "simvastatin 10 MG [Zocor]")."""
    q, n = " ".join(query.casefold().split()), " ".join(name.casefold().split())
    if SequenceMatcher(None, q, n).ratio() >= CLOSE:
        return True
    words = _WORD.findall(q)
    return len(words) > 1 and set(words) <= set(_WORD.findall(n))


def best(candidates, query):
    """(rxcui, rxnorm's name of it or else the name that matched, (the name
    that matched, its source)) of the first concept among approximateTerm's
    best matches (rank 1) that has a name close to the query; None without
    one. a lower rank is another drug: "migraine" ranked unnamed products
    first and the brand Migratine tenth (2026-11-28). a source that
    withholds its names (gs, mmsl, nddf) names nothing: "type 2 diabetes"
    found only such candidates, of no drug."""
    top = [c for c in candidates if str(c.get("rank")) == "1" and c.get("rxcui")]
    names = {}
    for c in top:
        if c.get("name"):
            names.setdefault(c["rxcui"], []).append((c["name"], c.get("source") or ""))
    for rxcui in dict.fromkeys(c["rxcui"] for c in top):
        held = names.get(rxcui, [])
        matched = next(((name, source) for name, source in held if close(query, name)), None)
        if matched:
            own = next((name for name, source in held if source == "RXNORM"), matched[0])
            return rxcui, own, matched
    return None


def _names(group, shown=SHOWN):
    """the names of a concept group, oldest concept first (the rxcui grows
    with each new one): acetaminophen's 79 brands open with percocet,
    fioricet, panadol and tylenol."""
    concepts = sorted(group, key=lambda c: int(c["rxcui"]) if str(c.get("rxcui", "")).isdigit() else 0)
    names = [c["name"] for c in concepts if c.get("name")]
    more = f" (+{len(names) - shown})" if len(names) > shown else ""
    return ", ".join(names[:shown]) + more


def to_hit(rxcui, own, matched, related):
    """the hit of concept `rxcui` from its related concepts (an answer of
    related.json): named as that answer names it, else `own`; what kind of
    concept it is, the name that matched when it is another, its
    ingredients, brands, combinations and dose forms. drugbank's
    "Acetylsalicylsäure" was the only name of rxcui 1191 among the best
    matches; related.json names it aspirin (2026-11-28)."""
    groups = {g["tty"]: g.get("conceptProperties") or [] for g in related["relatedGroup"]["conceptGroup"]}
    kind, own = next(((tty, c["name"]) for tty, group in groups.items() for c in group
                      if c.get("rxcui") == rxcui and c.get("name")), ("", own))
    name, source = matched
    facts = [f"RxNorm {rxcui}", _KINDS.get(kind, kind.lower()),
             f"matched {name} ({source.lower()})" if name.casefold() != own.casefold() else "",
             f"ingredients: {_names(groups.get('IN', []))}" if kind != "IN" and groups.get("IN") else "",
             f"brands: {_names(groups.get('BN', []))}" if kind != "BN" and groups.get("BN") else "",
             f"in combinations: {_names(groups.get('MIN', []))}" if kind != "MIN" and groups.get("MIN") else "",
             f"forms: {_names(groups.get('DF', []))}" if groups.get("DF") else ""]
    return {"title": own, "url": PAGE + rxcui, "snippet": " · ".join(f for f in facts if f)}


async def best_match(http, name, query, spaced=True):
    """best() of approximateTerm's answer for `query`: one request, in the
    session and queue `name` of the engine that asks (rxclass spells a drug
    its names do not hold with it)."""
    found = await api_json(http, name, API + "approximateTerm.json", query, spaced=spaced,
                           params={"term": query, "maxEntries": CANDIDATES})
    with answer_shape():
        # read strictly: an answer without a match has its approximateGroup,
        # without candidates (seen 2026-11-28)
        return best(found["approximateGroup"].get("candidate") or [], query)


async def search(http, query, lang, region, n):
    if not query.split():
        return []
    top = await best_match(http, NAME, query)
    if top is None:
        return []
    rxcui, own, matched = top
    related = await api_json(http, NAME, f"{API}rxcui/{rxcui}/related.json", query, spaced=False,
                             params={"tty": _RELATED})
    with answer_shape():
        return [to_hit(rxcui, own, matched, related)]
