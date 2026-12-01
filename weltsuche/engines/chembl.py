"""chembl, embl-ebi's database of drug-like molecules, their targets and
measured activities (ic50, ki, kd, ec50), through its rest api (json, no
key). one search asks for molecules and for targets that match the query,
then for the first molecule's mechanisms of action and its best measured
activities, on the proteins the query names too ("erdafitinib FGFR3"), and
for the best measured named molecules of the first protein target (human
single proteins first): up to five requests, six when none of the named
proteins has a measured activity of the molecule and its best on any target
are read instead. the activities go in the molecule's snippet, the best on
each target, strongest first, and the target's molecules in its snippet.
the hits take turns, the kind the query names first: a protein target,
unless the query is the first molecule's name or holds it as a word.

a query no molecule's name holds is asked for as a disease too: the drugs
chembl curates as indicated for a disease whose efo term or mesh heading
holds it (drug_indication, two requests). when one of those diseases is the
query, near enough (_names_disease: "type 2 diabetes" is type 2 diabetes
mellitus, "HER2" is no HER2 positive breast carcinoma), its drugs lead,
best phase first, each with that phase and its mechanisms of action (two
requests more), and the molecules and targets of the search follow,
without their details. "type 2 diabetes" gave botulinum toxin type A and
CAMKK1 before (2026-11-28)."""

import asyncio
import logging
import re
from itertools import zip_longest

from curl_cffi.requests.exceptions import RequestException

from .. import net
from .common import ParseError, answer_shape, api_json, hits_of

log = logging.getLogger("weltsuche.engines.chembl")

NAME = "chembl"
HOME = "https://www.ebi.ac.uk/chembl/"
# its search matches synonyms and trade names a hit does not show, so
# engines.run judges no decoy (review 2026-11-27)
HIDDEN_MATCHES = True
RECORDS = True
API ="https://www.ebi.ac.uk/chembl/api/data/"
EXPLORE = "https://www.ebi.ac.uk/chembl/explore/"

# the activities shown for the first molecule, one per target, best pchembl first
ACTIVITIES = 5
# the activities read to find them: the best five of erdafitinib were all on
# fgfr3, from four papers (2026-11-28)
ACTIVITY_ROWS = 50
# the targets of the query its activities are asked on
TARGETS_ASKED = 5
# the mechanisms of action named for the first molecule
MECHANISMS = 3
# mechanism rows asked for at once: chembl's largest page
MECHANISM_ROWS = 1000
# the molecules named on the first protein target's hit, one line each, best
# pchembl first
LIGANDS = 5
# chembl's placeholders, no target: erdafitinib's best activity, IC50 0.035
# nM, is on "Unchecked" (CHEMBL612545, 2026-11-28)
_NO_TARGETS = ("Unchecked", "ADMET")
# the activity types a potency is read from
_TYPES = "IC50,Ki,Kd,EC50"
_MOLECULE = ("molecule_chembl_id,pref_name,max_phase,molecule_type,first_approval,molecule_properties,"
             "molecule_hierarchy")
_TARGET = "target_chembl_id,pref_name,organism,target_type"
_ACTIVITY = ("target_pref_name,target_chembl_id,target_organism,standard_type,standard_relation,standard_value,"
             "standard_units,pchembl_value")
_LIGAND = ("molecule_chembl_id,molecule_pref_name,standard_type,standard_relation,standard_value,standard_units,"
           "pchembl_value")
# chembl's names are latin: "メトホルミン" (metformin) found dexmethylphenidate
# and estetrol, and 71 targets of bacteria (2026-11-28)
_LATIN = re.compile(r"[a-zA-Z]")
# the indications read per field for a query that may name a disease, best
# phase first: a drug has a row per disease term, and "breast cancer" had 892
# rows, "type 2 diabetes" 374 (2026-11-29)
INDICATION_ROWS = 100
# the fields an indication's disease is matched in: efo's term ("rheumatoid
# arthritis", 318 rows) and mesh's heading ("Depression", which efo names as
# "major depressive disorder"), where the other field had none (2026-11-29)
_DISEASE_FIELDS = ("efo_term", "mesh_heading")
_INDICATION = "parent_molecule_chembl_id,molecule_chembl_id,max_phase_for_ind,efo_term,mesh_heading"
_WORD = re.compile(r"[^\W_]+")

# chembl's max_phase: 4 approved, 1 to 3 the clinical phase, 0.5 early phase 1
_PHASES = {"4.0": "approved", "3.0": "phase 3", "2.0": "phase 2", "1.0": "phase 1", "0.5": "early phase 1"}


def _measure(a):
    """('IC50 15.85 nM', ' (pChEMBL 7.80)') of an activity, the second ""
    without a pchembl value."""
    value = a.get("standard_value") or ""
    # 15.850000 as 15.85, 10000.0 as 10000
    value = value.rstrip("0").rstrip(".") if "." in value else value
    relation = a.get("standard_relation") or "="
    line = f"{a.get('standard_type') or ''} {'' if relation == '=' else relation + ' '}{value} {a.get('standard_units') or ''}"
    return " ".join(line.split()), f" (pChEMBL {a['pchembl_value']})" if a.get("pchembl_value") else ""


def activity_line(a):
    """one activity as 'IC50 15.85 nM on <target> (pChEMBL 7.80)', the
    organism named when it is not human."""
    measure, pchembl = _measure(a)
    target = _target(a.get("target_pref_name") or a.get("target_chembl_id"), a.get("target_organism"))
    return f"{measure} on {target}{pchembl}"


def ligand_line(a):
    """one molecule's activity on a target: 'Osimertinib: IC50 0.02 nM
    (pChEMBL 10.70)'."""
    measure, pchembl = _measure(a)
    # chembl writes names in capitals ("OSIMERTINIB")
    name = (a.get("molecule_pref_name") or "").capitalize() or a.get("molecule_chembl_id") or "?"
    return f"{name}: {measure}{pchembl}"


def _target(name, organism):
    """a target as a line names it, its organism when it is not human."""
    return f"{name or '?'}{f' ({organism})' if organism and organism != 'Homo sapiens' else ''}"


def molecule_hit(m, activities=(), note="", mechanisms=(), indication=None):
    """a molecule's hit; `activities` its activity_line()s, after `note`,
    `mechanisms` its mechanisms of action, and `indication` (disease, phase)
    the disease the query names that it is indicated for, at its best phase,
    before its own phase when that is another."""
    props = m.get("molecule_properties") or {}
    phase = _PHASES.get(str(m.get("max_phase") or ""), "")
    approved = f"first approved {m['first_approval']}" if m.get("first_approval") else ""
    use, used = (f"for {indication[0]}: {indication[1]}", indication[1]) if indication else ("", "")
    facts = [m.get("molecule_chembl_id") or "", m.get("molecule_type") or "", use, phase if phase != used else "",
             approved,
             " ".join(p for p in (props.get("full_molformula"), f"{props['full_mwt']} Da" if props.get("full_mwt") else "") if p),
             "; ".join(mechanisms), note + "; ".join(activities) if activities else ""]
    cid = m.get("molecule_chembl_id") or ""
    # chembl writes names in capitals ("ERDAFITINIB")
    return {"title": (m.get("pref_name") or "").capitalize() or cid,
            "url": f"{EXPLORE}compound/{cid}" if cid else "", "snippet": " · ".join(f for f in facts if f)}


def target_hit(t, ligands=()):
    """a target's hit; `ligands` the ligand_line()s of its best measured
    molecules."""
    tid = t.get("target_chembl_id") or ""
    facts = [tid, "target", (t.get("target_type") or "").lower(), t.get("organism") or "",
             f"best measured: {'; '.join(ligands)}" if ligands else ""]
    return {"title": t.get("pref_name") or tid, "url": f"{EXPLORE}target/{tid}" if tid else "",
            "snippet": " · ".join(f for f in facts if f)}


def _target_order(t):
    """human single proteins first, then other single proteins, then the
    rest, chembl's order kept within each: "EGFR" listed two protein-protein
    interactions and mouse EGFR before the human protein (2026-11-28)."""
    if not isinstance(t, dict):
        return True, True
    return t.get("target_type") != "SINGLE PROTEIN", t.get("organism") != "Homo sapiens"


def _names_molecule(query, molecules):
    """whether the query names the first molecule: its name is the query or
    one of the query's words."""
    head = molecules[0] if molecules and isinstance(molecules[0], dict) else {}
    name = str(head.get("pref_name") or "").casefold()
    words = query.casefold().split()
    return bool(name) and (name == " ".join(words) or name in words)


def _first_id(entries, key):
    head = entries[0] if entries else None
    return head.get(key) if isinstance(head, dict) else None


def best_per_target(activities):
    """the first activity of each target, placeholders left out, at most
    ACTIVITIES: chembl answers them best first."""
    best = {}
    for a in activities:
        target = a.get("target_chembl_id") or a.get("target_pref_name")
        if a.get("target_pref_name") not in _NO_TARGETS and target not in best:
            best[target] = a
    return list(best.values())[:ACTIVITIES]


async def activity_lines(http, query, molecule, targets=()):
    """the best measured activity of `molecule` on each target, on `targets`
    (chembl ids) when the query names some, as activity_line()s."""
    args = {"molecule_chembl_id": molecule, "standard_type__in": _TYPES, "pchembl_value__isnull": "false",
            "order_by": "-pchembl_value", "limit": ACTIVITY_ROWS, "only": _ACTIVITY}
    if targets:
        args["target_chembl_id__in"] = ",".join(targets)
    data = await api_json(http, NAME, API + "activity.json", query, spaced=False, params=args)
    with answer_shape():
        # read strictly: an empty answer has its list too (seen 2026-11-28)
        return hits_of(NAME, best_per_target(data["activities"]), activity_line)


async def _activities(http, query, molecule, named):
    """(the activity lines of `molecule`, the note before them): on the
    `named` targets, else on any target, saying so."""
    try:
        lines = await activity_lines(http, query, molecule, [t["target_chembl_id"] for t in named])
        if not named or lines:
            return lines, ""
        # with only the first target asked, "erdafitinib FGFR" named mouse
        # FGFR4 and came back with no activity at all (2026-11-28)
        head = _target(named[0].get("pref_name") or named[0]["target_chembl_id"], named[0].get("organism"))
        return await activity_lines(http, query, molecule), f"none measured on {head}{_more(named)}; best: "
    except (net.Unavailable, net.Rejected, RequestException, ParseError) as e:
        # the activities only add detail to the first molecule: their
        # server error, timeout, 4xx or changed answer failed the search
        # with the molecules and targets in hand (review 2026-11-27). a 429
        # or a wall still rests the engine
        log.warning("engine chembl: the activities of %s left out: %s", molecule, net.describe(e))
        return [], ""


def _more(items):
    return f" (+{len(items) - 1})" if len(items) > 1 else ""


def best_per_molecule(activities):
    """the first activity of each molecule, at most LIGANDS: chembl answers
    them best first."""
    best = {}
    for a in activities:
        best.setdefault(a.get("molecule_chembl_id") or a.get("molecule_pref_name"), a)
    return list(best.values())[:LIGANDS]


async def ligand_lines(http, query, target):
    """the best measured named molecules of `target` (a chembl id), as
    ligand_line()s. named ones only: of EGFR's 50 best activities, 41 were
    of unnamed research compounds, while the named ones were mobocertinib,
    neratinib, osimertinib, erlotinib and canertinib (2026-11-28)."""
    try:
        data = await api_json(http, NAME, API + "activity.json", query, spaced=False, params={
            "target_chembl_id": target, "standard_type__in": _TYPES, "pchembl_value__isnull": "false",
            "molecule_pref_name__isnull": "false", "order_by": "-pchembl_value", "limit": ACTIVITY_ROWS,
            "only": _LIGAND})
        with answer_shape():
            return hits_of(NAME, best_per_molecule(data["activities"]), ligand_line)
    except (net.Unavailable, net.Rejected, RequestException, ParseError) as e:
        # a detail of the first target, as the first molecule's activities are
        log.warning("engine chembl: the molecules measured on %s left out: %s", target, net.describe(e))
        return []


async def mechanisms(http, query, parents):
    """{parent: the mechanisms of action chembl curates for it or its
    salts} of the parent chembl ids `parents`, MECHANISMS each at most
    ("Programmed cell death protein 1 inhibitor"): an antibody has no
    pchembl activity to show (pembrolizumab, 2026-11-28)."""
    try:
        # asked by parent: alogliptin's and metformin's mechanisms are on their benzoate
        # and hydrochloride, so asked by their own ids they had none (2026-11-30). a salt
        # repeats its parent's (dapagliflozin's propanediol). a full page in parent order:
        # one drug's many rows crowded the others out of a page sized to the parents (review 2026-12-01)
        data = await api_json(http, NAME, API + "mechanism.json", query, spaced=False, params={
            "parent_molecule_chembl_id__in": ",".join(parents), "order_by": "parent_molecule_chembl_id",
            "limit": MECHANISM_ROWS, "only": "parent_molecule_chembl_id,mechanism_of_action"})
        with answer_shape():
            out = {}
            for m in data["mechanisms"]:
                if m["mechanism_of_action"] and m["parent_molecule_chembl_id"] in parents:
                    out.setdefault(m["parent_molecule_chembl_id"], {})[m["mechanism_of_action"]] = None
            return {mid: list(found)[:MECHANISMS] for mid, found in out.items()}
    except (net.Unavailable, net.Rejected, RequestException, ParseError) as e:
        # a detail of the molecules, as the first one's activities are
        log.warning("engine chembl: the mechanisms of %s left out: %s", ",".join(parents), net.describe(e))
        return {}


def _words(text):
    return set(_WORD.findall(str(text or "").casefold()))


def _starts(words, term):
    """whether each of `words` starts a word of `term`, one under five
    letters as a whole word: "asthma" status asthmaticus, while "bladder"
    starts no word of gallbladder cancer (2026-11-29); the target symbols MET,
    ALK and RET started methemoglobinemia, alkaptonuria and retinoblastoma,
    whose drugs then led over the target's ligands (review 2026-11-29)."""
    held = _words(term)
    return all(any(h == w or (len(w) >= 5 and h.startswith(w)) for h in held) for w in words)


def _phase_of(row):
    try:
        return float(row.get("max_phase_for_ind"))
    # chembl's -1.0 is a phase not known; a row without one (or of another shape) comes last
    except (TypeError, ValueError):
        return -1.0


async def indications(http, query):
    """chembl's indications whose disease, by its efo term or its mesh
    heading, holds the query as written and each of its words at the start
    of a word (_starts), best phase first (_DISEASE_FIELDS: two requests at
    once); [] when they fail, which leaves the search as it was."""
    try:
        answers = await asyncio.gather(*(api_json(http, NAME, API + "drug_indication.json", query, spaced=False, params={
            f"{field}__icontains": query, "order_by": ["-max_phase_for_ind", "drugind_id"], "only": _INDICATION,
            "limit": INDICATION_ROWS}) for field in _DISEASE_FIELDS))
        with answer_shape():
            # read strictly: an answer without a match has its list too (seen 2026-11-29)
            rows = [r for a in answers for r in a["drug_indications"] if isinstance(r, dict)]
    except (net.Unavailable, net.Rejected, RequestException, ParseError) as e:
        # an addition to the search: its failure leaves the molecules and targets in hand
        log.warning("engine chembl: the indications of %r left out: %s", query, net.describe(e))
        return []
    words = _words(query)
    return sorted((r for r in rows if any(_starts(words, r.get(k)) for k in _DISEASE_FIELDS)), key=_phase_of,
                  reverse=True)


def _names_disease(query, rows):
    """whether the disease of one of the indications `rows` is the query,
    near enough: it starts its words with the query's, and has at most as
    many again ("type 2 diabetes" is "type 2 diabetes mellitus", "migraine"
    "migraine disorder"), so "HER2", a gene, does not name "HER2 Positive
    Breast Carcinoma" (2026-11-29)."""
    words = _words(query)
    return any(_starts(words, r.get(k)) and 2 * len(words) >= len(_words(r.get(k)))
               for r in rows for k in _DISEASE_FIELDS)


def indicated(rows, n, searched=()):
    """{parent molecule: (its disease, its phase)} of the first `n` drugs of
    the indications `rows` (best phase first), each at its best phase; of a
    phase, those the molecule search found too (`searched`, the chembl ids
    it answered, a salt's as its parent's) first, in its order. in chembl's
    order alone "migraine" named methysergide, valproic acid and celecoxib
    first, and the triptans the molecule search had found came past the
    tenth drug (2026-11-29)."""
    drugs, parents = {}, {}
    for r in rows:
        mid = r.get("parent_molecule_chembl_id") or r.get("molecule_chembl_id")
        if not isinstance(mid, str) or not mid:
            continue
        parents.update({m: mid for m in (r.get("molecule_chembl_id"), mid) if isinstance(m, str)})
        drugs.setdefault(mid, (_phase_of(r), len(drugs), r.get("efo_term") or r.get("mesh_heading") or "",
                               _PHASES.get(str(r.get("max_phase_for_ind") or ""), "phase not known")))
    found = {}
    for m in searched:
        if m in parents:
            found.setdefault(parents[m], len(found))
    order = sorted(drugs, key=lambda mid: (-drugs[mid][0], found.get(mid, len(found)), drugs[mid][1]))
    return {mid: drugs[mid][2:] for mid in order[:n]}


async def _molecules(http, query, ids):
    """{chembl id: molecule} of `ids`; {} when the request fails: the
    indicated drugs are named by their ids then."""
    try:
        data = await api_json(http, NAME, API + "molecule.json", query, spaced=False, params={
            "molecule_chembl_id__in": ",".join(ids), "limit": len(ids), "only": _MOLECULE})
        with answer_shape():
            return {m["molecule_chembl_id"]: m for m in data["molecules"] if isinstance(m, dict)}
    except (net.Unavailable, net.Rejected, RequestException, ParseError) as e:
        log.warning("engine chembl: the indicated molecules %s left out: %s", ",".join(ids), net.describe(e))
        return {}


async def _disease_hits(http, query, drugs):
    """the hits of the indicated `drugs` (indicated()'s), with their
    molecules and mechanisms: two requests at once."""
    ids = list(drugs)
    found, moa = await asyncio.gather(_molecules(http, query, ids), mechanisms(http, query, ids))
    return hits_of(NAME, ids, lambda mid: molecule_hit(found.get(mid) or {"molecule_chembl_id": mid},
                                                       mechanisms=moa.get(mid, ()), indication=drugs[mid]))


async def search(http, query, lang, region, n):
    if not _LATIN.search(query):
        return []
    molecules, targets = await asyncio.gather(
        api_json(http, NAME, API + "molecule/search.json", query, params={"q": query, "limit": n, "only": _MOLECULE}),
        api_json(http, NAME, API + "target/search.json", query, spaced=False,
                 params={"q": query, "limit": n, "only": _TARGET}))
    with answer_shape():
        # read strictly: an empty answer has its list too (seen 2026-11-28), so
        # one without it is drift, not "no results"
        mols, tgts = molecules["molecules"], sorted(targets["targets"], key=_target_order)
        first = _first_id(mols, "molecule_chembl_id")
        # a salt's mechanisms are asked by its parent (mechanisms())
        parent = (_first_id(mols, "molecule_hierarchy") or {}).get("parent_chembl_id") or first
        # proteins only: "urothelial carcinoma" named five carcinoma cell lines (2026-11-28)
        named = [t for t in tgts[:TARGETS_ASKED] if isinstance(t, dict) and t.get("target_chembl_id")
                 and "PROTEIN" in (t.get("target_type") or "")]
        # a query that names a molecule is asked for no disease, nor one a
        # molecule's name holds ("insulin human" for "insulin"): chembl has
        # "insulin resistance"
        drug = _names_molecule(query, mols) or any(_words(query) <= _words(m.get("pref_name"))
                                                   for m in mols if isinstance(m, dict))
    rows = [] if drug else await indications(http, query)
    if rows and _names_disease(query, rows):
        found = _interleaved(query, hits_of(NAME, mols, molecule_hit), hits_of(NAME, tgts, target_hit), named, mols)
        searched = [m.get("molecule_chembl_id") for m in mols if isinstance(m, dict)]
        cures = await _disease_hits(http, query, indicated(rows, n, searched))
        shown = {h["url"] for h in cures}
        return (cures + [h for h in found if h["url"] not in shown])[:n]
    head = named[0]["target_chembl_id"] if named else None
    asked = {}
    if first:
        asked["activities"] = _activities(http, query, first, named)
        asked["mechanisms"] = mechanisms(http, query, [parent])
    if head:
        asked["ligands"] = ligand_lines(http, query, head)
    done = dict(zip(asked, await asyncio.gather(*asked.values())))
    (lines, note), ligands = done.get("activities", ([], "")), done.get("ligands", [])
    moa = done.get("mechanisms", {}).get(parent, [])
    with answer_shape():
        mol_hits = hits_of(NAME, mols, lambda m: molecule_hit(m, lines, note, moa)
                           if m.get("molecule_chembl_id") == first else molecule_hit(m))
        tgt_hits = hits_of(NAME, tgts, lambda t: target_hit(t, ligands) if t.get("target_chembl_id") == head
                           else target_hit(t))
    return _interleaved(query, mol_hits, tgt_hits, named, mols)


def _interleaved(query, mol_hits, tgt_hits, named, mols):
    """the molecules' and the targets' hits in turns, the kind the query
    names first: "EGFR" found five molecules by their synonyms (zalutumumab
    first), and with the targets after them its target came past the fifth
    hit (2026-11-28). a protein target leads, no cell line: "urothelial
    carcinoma" found erdafitinib and carcinoma cell lines."""
    lead, other = (tgt_hits, mol_hits) if named and not _names_molecule(query, mols) else (mol_hits, tgt_hits)
    return [h for pair in zip_longest(lead, other) for h in pair if h is not None]
