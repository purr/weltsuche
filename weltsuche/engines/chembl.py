"""chembl, embl-ebi's database of drug-like molecules, their targets and
measured activities (ic50, ki, kd, ec50), through its rest api (json, no
key). one search asks for molecules and for targets that match the query,
then for the best measured activities of the first molecule, on the first
target when the query names one too ("erdafitinib FGFR3"): three requests.
the activities go in the molecule's snippet, strongest first."""

import asyncio
import logging

from curl_cffi.requests.exceptions import RequestException

from .. import net
from .common import ParseError, answer_shape, api_json, hits_of

log = logging.getLogger("weltsuche.engines.chembl")

NAME = "chembl"
HOME = "https://www.ebi.ac.uk/chembl/"
# its search matches synonyms and trade names a hit does not show, so
# engines.run judges no decoy (review 2026-11-27)
HIDDEN_MATCHES = True
API ="https://www.ebi.ac.uk/chembl/api/data/"
EXPLORE = "https://www.ebi.ac.uk/chembl/explore/"

# the activities shown for the first molecule, best pchembl first
ACTIVITIES = 5
# the activity types a potency is read from
_TYPES = "IC50,Ki,Kd,EC50"
_MOLECULE = "molecule_chembl_id,pref_name,max_phase,molecule_type,first_approval,molecule_properties"
_TARGET = "target_chembl_id,pref_name,organism,target_type"
_ACTIVITY = ("target_pref_name,target_chembl_id,standard_type,standard_relation,standard_value,standard_units,"
             "pchembl_value")

# chembl's max_phase: 4 approved, 1 to 3 the clinical phase, 0.5 early phase 1
_PHASES = {"4.0": "approved", "3.0": "phase 3", "2.0": "phase 2", "1.0": "phase 1", "0.5": "early phase 1"}


def activity_line(a):
    """one activity as 'IC50 15.85 nM on <target> (pChEMBL 7.80)'."""
    value = a.get("standard_value") or ""
    # 15.850000 as 15.85, 10000.0 as 10000
    value = value.rstrip("0").rstrip(".") if "." in value else value
    relation = a.get("standard_relation") or "="
    line = f"{a.get('standard_type') or ''} {'' if relation == '=' else relation + ' '}{value} {a.get('standard_units') or ''}"
    line = " ".join(line.split()) + f" on {a.get('target_pref_name') or a.get('target_chembl_id') or '?'}"
    return line + (f" (pChEMBL {a['pchembl_value']})" if a.get("pchembl_value") else "")


def molecule_hit(m, activities=()):
    """a molecule's hit; `activities` its activity_line()s."""
    props = m.get("molecule_properties") or {}
    phase = _PHASES.get(str(m.get("max_phase") or ""), "")
    approved = f"first approved {m['first_approval']}" if m.get("first_approval") else ""
    facts = [m.get("molecule_chembl_id") or "", m.get("molecule_type") or "", phase, approved,
             " ".join(p for p in (props.get("full_molformula"), f"{props['full_mwt']} Da" if props.get("full_mwt") else "") if p),
             "; ".join(activities)]
    cid = m.get("molecule_chembl_id") or ""
    # chembl writes names in capitals ("ERDAFITINIB")
    return {"title": (m.get("pref_name") or "").capitalize() or cid,
            "url": f"{EXPLORE}compound/{cid}" if cid else "", "snippet": " · ".join(f for f in facts if f)}


def target_hit(t):
    tid = t.get("target_chembl_id") or ""
    facts = [tid, "target", (t.get("target_type") or "").lower(), t.get("organism") or ""]
    return {"title": t.get("pref_name") or tid, "url": f"{EXPLORE}target/{tid}" if tid else "",
            "snippet": " · ".join(f for f in facts if f)}


def _first_id(entries, key):
    head = entries[0] if entries else None
    return head.get(key) if isinstance(head, dict) else None


async def activity_lines(http, query, molecule, target=None):
    """the best measured activities of `molecule`, on `target` when the query
    names one too, as activity_line()s."""
    args = {"molecule_chembl_id": molecule, "standard_type__in": _TYPES, "pchembl_value__isnull": "false",
            "order_by": "-pchembl_value", "limit": ACTIVITIES, "only": _ACTIVITY}
    if target:
        args["target_chembl_id"] = target
    data = await api_json(http, NAME, API + "activity.json", query, spaced=False, params=args)
    with answer_shape():
        # read strictly: an empty answer has its list too (seen 2026-11-28)
        return hits_of(NAME, data["activities"], activity_line)


async def search(http, query, lang, region, n):
    molecules, targets = await asyncio.gather(
        api_json(http, NAME, API + "molecule/search.json", query, params={"q": query, "limit": n, "only": _MOLECULE}),
        api_json(http, NAME, API + "target/search.json", query, spaced=False,
                 params={"q": query, "limit": n, "only": _TARGET}))
    with answer_shape():
        # read strictly: an empty answer has its list too (seen 2026-11-28), so
        # one without it is drift, not "no results"
        mols, tgts = molecules["molecules"], targets["targets"]
        first, target = _first_id(mols, "molecule_chembl_id"), _first_id(tgts, "target_chembl_id")
    lines = []
    if first:
        try:
            lines = await activity_lines(http, query, first, target)
        except (net.Unavailable, net.Rejected, RequestException, ParseError) as e:
            # the activities only add detail to the first molecule: their
            # server error, timeout, 4xx or changed answer failed the search
            # with the molecules and targets in hand (review 2026-11-27). a 429
            # or a wall still rests the engine
            log.warning("engine chembl: the activities of %s left out: %s", first, net.describe(e))
    with answer_shape():
        hits = hits_of(NAME, mols, lambda m: molecule_hit(m, lines if m.get("molecule_chembl_id") == first else ()))
        # targets after the molecules: a query that names a drug is about the drug
        return hits + hits_of(NAME, tgts, target_hit)
