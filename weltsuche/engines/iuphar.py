"""the iuphar/bps guide to pharmacology (gtopdb): ligands (drugs, compounds,
peptides, antibodies), their targets and the measured interactions between
them, read from the guide's open download files. its rest api answers http
401 without a key, and its ligand, target and download pages redirect to a
login (2026-11-28); the csv files under /DATA/ answer anyone. FILES are
downloaded on the first search and kept in the data folder (iuphar/), which
every weltsuche process reads them from, downloaded again once they are
older than REFRESH_S, parsed into memory once per process, and searched
here.

a ligand is found by its name, inn and synonyms, brand and code names among
them ("balversa" and "jnj-42756493" find erdafitinib), a target by its name,
abbreviation, gene symbol and synonyms ("FGFR3"). a ligand's hit names its
strongest interaction at each target: the action, the affinity in nM and as
its negative log, the species and the pubmed ids. a target's hit names the
ligands acting on it, approved drugs and endogenous ligands first. a query
that is no name as a whole finds the approved drugs whose clinical use names
it too ("urothelial carcinoma", "type 2 diabetes"), after the names, each hit
with the sentence of that use (`Database.used_for`).

the files and their columns: https://www.guidetopharmacology.org/DATA/file_descriptions.txt
(its columns of approved_drug_detailed_interactions.csv are out of date:
"Ligand ID", not "Ligand_id"). on 2026-11-28 (release 2026.3.1 of
2026-10-12): ligands.csv 6.9 mb (14,029 ligands), interactions.csv 7.6 mb
(24,968), targets_and_families.csv 1.9 mb (3,304 targets),
approved_drug_detailed_interactions.csv 3.8 mb (2,253 approved drugs, 2,251
with a clinical use). licence: odbl for the database, cc by-sa 4.0 for its
contents."""

import asyncio
import csv
import html
import io
import logging
import math
import re
import time
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from curl_cffi.requests.exceptions import RequestException

from .. import net, state
from ..models import SNIPPET_MAX_CHARS
from .common import NeedsLogin, ParseError

log = logging.getLogger("weltsuche.engines.iuphar")

NAME = "iuphar"
HOME = "https://www.guidetopharmacology.org/"
# a ligand is found by synonyms and brand names its hit may not show
HIDDEN_MATCHES = True
RECORDS = True
DATA = "https://www.guidetopharmacology.org/DATA/"
# the guide's pages redirect to its login page (seen 2026-11-28), which fetch
# takes for a wall (fetch._signed_out) and asks the archives first. a hit links
# the archived copy closest to 2026-08-01, from before the login, which fetch
# reads straight away (checked 2026-11-28 with ligand 9039; the wayback
# machine picks the nearest capture)
ARCHIVE = "https://web.archive.org/web/20260801/"
LIGAND_PAGE = "https://www.guidetopharmacology.org/GRAC/LigandDisplayForward?ligandId="
TARGET_PAGE = "https://www.guidetopharmacology.org/GRAC/ObjectDisplayForward?objectId="

# each file and the columns read from it
FILES = {
    "ligands.csv": ("Ligand ID", "Name", "Species", "Type", "Approved", "Withdrawn", "INN", "Synonyms"),
    "targets_and_families.csv": ("Type", "Family name", "Target id", "Target name", "Target systematic name",
                                 "Target abbreviated name", "synonyms", "HGNC symbol", "HGNC name", "Human SwissProt",
                                 "RGD symbol", "MGI symbol"),
    "interactions.csv": ("Target", "Target ID", "Target Gene Symbol", "Target Ligand", "Target Species", "Ligand ID",
                         "Ligand", "Approved", "Type", "Action", "Endogenous", "Primary Target", "Affinity Units",
                         "Affinity High", "Affinity Median", "Affinity Low", "Original Affinity Units",
                         "Original Affinity Low nm", "Original Affinity Median nm", "Original Affinity High nm",
                         "Original Affinity Relation", "PubMed ID"),
    # a row per approved drug and target, each with the drug's clinical use
    "approved_drug_detailed_interactions.csv": ("Ligand ID", "Clinical Use Comment"),
}
# the most one file may have: the biggest, interactions.csv, had 7.6 mb on
# 2026-11-28. a download stops past it, and a stored file past it is
# downloaded again
FILE_MAX_BYTES = 40_000_000
# the folder of the data directory (net.Http.data_dir) the files are kept in
FOLDER = "iuphar"
# the guide publishes a few releases a year (2026.3.1 on 2026-10-12)
REFRESH_S = 7 * 86400
# a refresh that failed is tried again after RETRY_S; meanwhile the copy in
# hand answers, up to STALE_MAX_S old
RETRY_S = 3600
STALE_MAX_S = 180 * 86400
# the interactions named in one hit
INTERACTIONS = 5
# a synonym longer than this is not shown ("Keytruda Qlex® (pembrolizumab +
# berahyaluronidase alfa-pmph; for subcutaneous injection)")
SYNONYM_CHARS = 40
# the characters of a clinical use quoted in a hit
USE_CHARS = 220
# a word of the query found in more than this share of the clinical uses
# need not be in one: "used", "treatment", "approved", "drug" and "patient"
# were in 26 to 57 % of them, "cancer" in 10 %, "migraine" in 1.6 %
# (release 2026.3.1, measured 2026-11-28)
COMMON_SHARE = 0.25
# the shortest one-word query taken as the end of ligands' names ("statin")
SUFFIX_MIN = 5

_TARGET_TYPES = {"gpcr": "GPCR", "lgic": "ligand-gated ion channel", "vgic": "voltage-gated ion channel",
                 "other_ic": "other ion channel", "catalytic_receptor": "catalytic receptor",
                 "nhr": "nuclear hormone receptor", "other_protein": "other protein"}
# an action that qualifies the type of an interaction rather than naming
# one: a "positive" allosteric modulator, a "competitive" antagonist
_QUALIFIERS = ("positive", "negative", "neutral", "mixed", "competitive", "non-competitive")
# a relation on an nM value turns around on its negative log: Ki < 10 nM is pKi > 8
_INVERSE = {"<": ">", ">": "<"}
_YES = ("yes", "true")
_TAG = re.compile(r"<[^>]*>")
_NOT_WORD = re.compile(r"[\W_]+")
_WORD = re.compile(r"[^\W_]+")
# the markup of a clinical use: another ligand named by its id ("combined
# with <Ligand id=4582/>"), citations with the space before them
# ("cholangiocarcinoma <Reference id=42131/>, urothelial"), breaks between
# sentences ("(PCOS).<br>Metformin"), and tags. a tag opens with a letter or
# a slash: one use holds "a viral load of <100,000 copies/mL" (2026-11-28)
_LIGAND_REF = re.compile(r"<Ligand id=(\d+)\s*/?>", re.I)
_REFERENCE = re.compile(r"\s*<Reference id=\d+\s*/?>", re.I)
_BREAK = re.compile(r"</?(?:br|p|li)\b[^>]*>", re.I)
_MARKUP = re.compile(r"</?[a-z][^>]*>", re.I)
_SENTENCE = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9])")
# the words (as _fold spells them) of a sentence that states a use or an
# approval; a sentence without one ranks after it. ranked by place alone,
# "urothelial carcinoma" put infigratinib ("BGJ-398 (infigratinib) was
# investigated in tumours ... including ... urothelial carcinoma") before
# erdafitinib, approved for it (measured 2026-11-28)
_STATED = frozenset(("used", "use", "approved", "approval", "approve", "indicated", "indication", "licensed",
                     "authorised", "authorized", "marketed", "prescribed"))

_state = {"db": None, "at": 0.0, "retry_at": 0.0}
_lock = asyncio.Lock()


def clean(value):
    """a field as plain text: the guide writes html into names
    ("TXA<sub>2</sub>", "&alpha;-CGRP", "Balversa&reg;")."""
    value = value or ""
    if "<" in value or "&" in value:
        value = html.unescape(_TAG.sub("", value))
    return " ".join(value.split())


def key(text):
    """a name as names are compared: without case, spaces, hyphens and
    marks, so "JNJ 42756493", "JNJ-42756493" and "jnj42756493" are one."""
    return _NOT_WORD.sub("", text.casefold())


def _fold(word):
    """a word of a clinical use as such words are compared: british and
    american spelling alike (the guide writes "hypercholesterolaemia" and
    "tumour"), a plural as its singular ("statins")."""
    word = word.replace("ae", "e").replace("oe", "e").replace("our", "or")
    return word[:-1] if len(word) > 3 and word.endswith("s") and not word.endswith("ss") else word


def _use_words(text):
    return [_fold(w) for w in _WORD.findall(text.casefold())]


def _use_text(comment, ligands):
    """a clinical use comment as plain text, another ligand it names by its
    name, without its citations and markup."""
    comment = _REFERENCE.sub("", comment or "")
    comment = _LIGAND_REF.sub(lambda m: ligands[m[1]]["name"] if m[1] in ligands else "", comment)
    return " ".join(html.unescape(_MARKUP.sub("", _BREAK.sub(" ", comment))).split())


def _holds_phrase(words, phrase):
    n = len(phrase)
    return any(words[i:i + n] == phrase for i in range(len(words) - n + 1))


def _passage(sentence, need):
    """the sentence, or USE_CHARS of it, cut between words: from its start
    while the first word of `need` (_fold's words) it holds comes early
    enough, else from a little before that word. its start says who approved
    what when ("Erdafitinib was granted FDA approval in April 2019, as a
    treatment for ... (urothelial carcinoma)")."""
    if len(sentence) <= USE_CHARS:
        return sentence
    at = next((m.start() for m in _WORD.finditer(sentence) if _fold(m.group().casefold()) in need), 0)
    start = 0 if at < USE_CHARS * 3 // 4 else sentence.rfind(" ", 0, at - USE_CHARS // 4) + 1
    end = sentence.rfind(" ", start, start + USE_CHARS)
    return f"{'…' if start else ''}{sentence[start:end if end > start else start + USE_CHARS]}…"


def _num(value):
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    # "nan" and "inf" parse as floats too
    return v if math.isfinite(v) else None


def _nm(v):
    # the files hold single-precision floats: 1.1399999856948853 is 1.14
    return f"{v:.0f}" if v >= 100 else f"{v:.3g}"


def _p(v):
    return f"{v:.2f}".rstrip("0").rstrip(".")


def _span(median, low, high, fmt):
    """one value, a range "low–high", or ""."""
    if median is not None:
        return fmt(median)
    ends = dict.fromkeys(fmt(v) for v in sorted(v for v in (low, high) if v is not None))
    return "–".join(ends)


def affinity(row):
    """the measured affinity of an interaction row: "IC50 1.14 nM (pIC50
    8.94)", a range "Ki 0.398–3.98 nM (pKi 8.4–9.4)", the negative log alone
    when the study gave no nM value, or "" without a measure."""
    p_units, nm_units = (row.get("Affinity Units") or "").strip(), (row.get("Original Affinity Units") or "").strip()
    p = "" if p_units in ("", "-") else _span(_num(row.get("Affinity Median")), _num(row.get("Affinity Low")),
                                              _num(row.get("Affinity High")), _p)
    nm = "" if nm_units in ("", "-") else _span(_num(row.get("Original Affinity Median nm")),
                                                _num(row.get("Original Affinity Low nm")),
                                                _num(row.get("Original Affinity High nm")), _nm)
    rel = (row.get("Original Affinity Relation") or "").strip()
    rel = "" if rel == "=" else rel
    p_rel = f"{_INVERSE.get(rel, rel)} " if rel else ""
    if nm:
        return f"{nm_units} {rel + ' ' if rel else ''}{nm} nM" + (f" ({p_units} {p_rel}{p})" if p else "")
    return f"{p_units} {p_rel}{p}" if p else ""


def _strength(row):
    """the negative log affinity an interaction is ranked by, None without one."""
    if (row.get("Affinity Units") or "").strip() in ("", "-"):
        return None
    median = _num(row.get("Affinity Median"))
    if median is not None:
        return median
    ends = [v for v in (_num(row.get("Affinity Low")), _num(row.get("Affinity High"))) if v is not None]
    return sum(ends) / len(ends) if ends else None


def action(type_, act):
    """how a ligand acts, from an interaction's type and action: "inhibitor",
    "full agonist", "positive allosteric modulator", "antibody (binding)"."""
    kind, act = (type_ or "").strip().lower(), (act or "").strip().lower()
    kind = "" if kind == "none" else kind
    if act in ("", "none", "unknown"):
        return kind
    if not kind:
        return act
    if act in _QUALIFIERS:
        return f"{act} {kind}"
    if kind in act:
        return act
    # "inhibitor" and "inhibition", "activator" and "activation"
    if act[:6] == kind[:6]:
        return kind
    return f"{kind} ({act})"


@dataclass(slots=True)
class Interaction:
    ligand: str
    ligand_name: str
    target: str  # "" when the target is another ligand (an antibody's cytokine)
    target_name: str  # its gene symbol, else its name
    species: str
    action: str
    affinity: str
    strength: float | None
    pmids: list
    primary: bool
    approved: bool
    endogenous: bool


def interaction(row):
    """an Interaction of a row of interactions.csv."""
    gene = clean(row.get("Target Gene Symbol"))
    species = clean(row.get("Target Species"))
    return Interaction(
        ligand=(row.get("Ligand ID") or "").strip(), ligand_name=clean(row.get("Ligand")),
        target=(row.get("Target ID") or "").strip(),
        # a complex has one symbol per subunit ("GABRA1|GABRB2|GABRG2"): its name says more
        target_name=gene if gene and "|" not in gene else clean(row.get("Target")) or clean(row.get("Target Ligand")),
        species="" if species == "None" else species, action=action(row.get("Type"), row.get("Action")),
        affinity=affinity(row), strength=_strength(row),
        pmids=[p for p in (row.get("PubMed ID") or "").replace(" ", "").split("|") if p],
        primary=(row.get("Primary Target") or "").strip().lower() in _YES,
        approved=(row.get("Approved") or "").strip().lower() in _YES,
        endogenous=(row.get("Endogenous") or "").strip().lower() in _YES)


def _pmids(ids):
    return f"PMID {', '.join(ids[:2])}" + (f" (+{len(ids) - 2})" if len(ids) > 2 else "") if ids else ""


def line(ia, named="target"):
    """one interaction as a person reads it, named by its target ("FGFR1
    (Human): inhibitor, IC50 1.14 nM (pIC50 8.94)") or, with named="ligand",
    by its ligand ("futibatinib (approved, Human): inhibitor, ...")."""
    if named == "ligand":
        who, tags = ia.ligand_name, ("approved" if ia.approved else "", "endogenous" if ia.endogenous else "",
                                     ia.species)
    else:
        who, tags = ia.target_name, (ia.species, "primary target" if ia.primary else "")
    tags = ", ".join(t for t in tags if t)
    what = ", ".join(x for x in (ia.action, ia.affinity, _pmids(ia.pmids)) if x)
    return f"{who}{f' ({tags})' if tags else ''}" + (f": {what}" if what else "")


def _stronger(a, b):
    return a.strength is not None and (b.strength is None or a.strength > b.strength)


def _best(interactions, group, order):
    """the strongest interaction of each `group(ia)`, sorted by `order(ia)`."""
    best = {}
    for ia in interactions:
        g = group(ia)
        if g not in best or _stronger(ia, best[g]):
            best[g] = ia
    return sorted(best.values(), key=order)


def _snippet(facts, lead, lines):
    """the facts, then as many of `lines` as fit in a snippet after `lead`."""
    out = " · ".join(f for f in facts if f)
    if not lines:
        return out
    out += f"{' · ' if out else ''}{lead}: {lines[0]}"
    for ln in lines[1:INTERACTIONS]:
        if len(out) + 2 + len(ln) > SNIPPET_MAX_CHARS:
            break
        out += f"; {ln}"
    return out


def _count(n, word):
    return f"{n} {word}{'' if n == 1 else 's'}"


def _add(index, k, eid):
    # lists, not sets: a set per word made 26 of the 64 mb the tables took (measured 2026-11-28).
    # an entity's names come one after the other, so a repeat is the last id
    ids = index.setdefault(k, [])
    if not ids or ids[-1] != eid:
        ids.append(eid)


def _index(entities, names):
    """(name key -> ids, word -> ids) over the `names(entity)` of each entity."""
    by_name, by_word = {}, {}
    for eid, e in entities.items():
        for name in names(e):
            if k := key(name):
                _add(by_name, k, eid)
            for w in _WORD.findall(name.casefold()):
                _add(by_word, w, eid)
    return by_name, by_word


def _share(words, names):
    """the largest part of one name's words that `words` make up, 0 when no
    name holds them all: "TNF" is a third of "TNF shed form", a fifth of
    "activation-inducible TNF-related ligand"."""
    best = 0.0
    for name in names:
        held = set(_WORD.findall(name.casefold()))
        if words <= held:
            best = max(best, len(words) / len(held))
    return best


def matches(index, names, query):
    """{id: (rank, -share)} of the entities a query names; `names(id)` gives
    an entity's names. rank 0: the whole query is one of its names; 1: one
    of its names holds every word of the query, the larger the share of its
    words (_share) the better; 2: a part of the query between spaces, two
    letters or more, is one of its names ("erdafitinib FGFR3")."""
    by_name, by_word = index
    words = set(_WORD.findall(query.casefold()))
    # typed: pyright took the values' type from (0, 0.0) and refused ranks 1 and 2 (2026-11-28)
    found: dict[str, tuple[int, float]] = dict.fromkeys(by_name.get(key(query), ()), (0, 0.0))
    if words:
        for eid in set.intersection(*(set(by_word.get(w, ())) for w in words)) - found.keys():
            # within one name: words pooled from all of them made CELSR2 a match for
            # "growth factor receptor 3" (seen 2026-11-28)
            if share := _share(words, names(eid)):
                found[eid] = (1, -share)
    # between spaces, not at hyphens: "MK-3475" found mevalonate kinase by its synonym "MK"
    for part in query.split():
        for eid in by_name.get(key(part), ()) if len(key(part)) > 1 else ():
            found.setdefault(eid, (2, 0.0))
    return found


def _order(eid):
    return int(eid) if eid.isdigit() else 0


def _ligand_names(lig):
    return [lig["name"], lig["inn"], *lig["synonyms"]]


def _rows(bodies, file):
    """the version line and the rows of one of FILES, decoded as they are
    read: decoded whole and copied for csv, the three files took 101 mb at
    their peak, twice what the tables keep (measured 2026-11-28)."""
    stream = io.TextIOWrapper(io.BytesIO(bodies[file]), encoding="utf-8", newline="")
    first = stream.readline()
    if "GtoPdb Version" not in first:
        raise ParseError(f"{file} does not open with the guide's version line: {first[:80]!r}")
    reader = csv.DictReader(stream)
    missing = [c for c in FILES[file] if c not in (reader.fieldnames or ())]
    if missing:
        raise ParseError(f"{file} lacks the columns {', '.join(missing)}")
    return first.strip().strip('"').lstrip("# "), reader


class Database:
    """the guide's files parsed: ligands and targets by id with their names
    indexed, the interactions of each ligand and of each target, and the
    clinical use of each approved drug with its words indexed. `bodies` is
    {file name: its bytes} of FILES."""

    def __init__(self, bodies):
        try:
            self.version, rows = _rows(bodies, "ligands.csv")
            self.ligands = {}
            for r in rows:
                if lid := (r.get("Ligand ID") or "").strip():
                    self.ligands[lid] = {
                        "name": clean(r.get("Name")) or f"ligand {lid}", "species": clean(r.get("Species")),
                        "type": clean(r.get("Type")).lower(), "inn": clean(r.get("INN")),
                        "approved": (r.get("Approved") or "").strip().lower() in _YES,
                        "withdrawn": (r.get("Withdrawn") or "").strip().lower() in _YES,
                        "synonyms": [s for s in (clean(x) for x in (r.get("Synonyms") or "").split("|")) if s]}
            self.targets = {}
            targets_version, rows = _rows(bodies, "targets_and_families.csv")
            interactions_version, interactions = _rows(bodies, "interactions.csv")
            uses_version, uses = _rows(bodies, "approved_drug_detailed_interactions.csv")
            if not self.version == targets_version == interactions_version == uses_version:
                # two processes that stored their downloads across a new release
                # would leave such a set; its ids would not meet
                raise ParseError(f"the guide's files are of different releases: {self.version!r}, "
                                 f"{targets_version!r}, {interactions_version!r}, {uses_version!r}")
            for r in rows:
                tid = (r.get("Target id") or "").strip()
                # a target in two families has a row for each
                if tid and tid not in self.targets:
                    kind = (r.get("Type") or "").strip()
                    self.targets[tid] = {
                        "name": clean(r.get("Target name")) or f"target {tid}",
                        "type": _TARGET_TYPES.get(kind, kind.replace("_", " ")), "family": clean(r.get("Family name")),
                        "gene": clean(r.get("HGNC symbol")), "uniprot": clean(r.get("Human SwissProt")),
                        "names": [clean(r.get(c)) for c in ("Target name", "Target abbreviated name",
                                                            "Target systematic name", "HGNC symbol", "HGNC name",
                                                            "RGD symbol", "MGI symbol")]
                                 + [clean(s) for s in (r.get("synonyms") or "").split("|")]}
            self.of_ligand, self.of_target = {}, {}
            for r in interactions:
                ia = interaction(r)
                if ia.ligand:
                    self.of_ligand.setdefault(ia.ligand, []).append(ia)
                if ia.target:
                    self.of_target.setdefault(ia.target, []).append(ia)
            self.uses = {}
            for r in uses:
                lid = (r.get("Ligand ID") or "").strip()
                # a row for each of the drug's targets, each with its whole use
                if lid in self.ligands and lid not in self.uses:
                    if text := _use_text(r.get("Clinical Use Comment"), self.ligands):
                        self.uses[lid] = text
        except csv.Error as e:
            raise ParseError(f"a file of the guide does not parse as csv: {e}") from e
        except UnicodeDecodeError as e:
            raise ParseError(f"a file of the guide is not utf-8 text: {e}") from e
        empty = [what for what, held in (("ligands", self.ligands), ("targets", self.targets),
                                         ("interactions", self.of_ligand), ("clinical uses", self.uses)) if not held]
        if empty:
            raise ParseError(f"the guide's files hold no {', '.join(empty)}")
        self.ligand_index = _index(self.ligands, _ligand_names)
        self.target_index = _index(self.targets, lambda t: t["names"])
        self.use_index = {}
        for lid, text in self.uses.items():
            for w in set(_use_words(text)):
                _add(self.use_index, w, lid)
        self.common = {w for w, ids in self.use_index.items() if len(ids) > COMMON_SHARE * len(self.uses)}

    def _ligand_order(self, lid):
        lig = self.ligands[lid]
        return not lig["approved"], lig["species"] not in ("", "Human"), len(lig["name"]), _order(lid)

    def search(self, query, n):
        """the hits of the ligands and targets a query names, best first: by
        rank (see `matches`), ligands before targets, approved drugs first;
        then, for a query that is no name as a whole, the approved drugs used
        for what it names (`used_for`)."""
        ligands = matches(self.ligand_index, lambda lid: _ligand_names(self.ligands[lid]), query)
        targets = matches(self.target_index, lambda tid: self.targets[tid]["names"], query)
        whole = any(rank == 0 for rank, _ in (*ligands.values(), *targets.values()))
        if whole:
            # the whole query is a name: what its parts name is beside the point ("JNJ 42756493")
            ligands = {lid: m for lid, m in ligands.items() if m[0] < 2}
            targets = {tid: m for tid, m in targets.items() if m[0] < 2}
        if not any(rank == 0 for rank, _ in ligands.values()):
            for lid, m in self._name_ends(query).items():
                ligands.setdefault(lid, m)

        def target_order(tid):
            t = self.targets[tid]
            return not t["gene"], len(t["name"]), _order(tid)

        ranked = sorted([(*m, 0, self._ligand_order(lid), lid) for lid, m in ligands.items()]
                        + [(*m, 1, target_order(tid), tid) for tid, m in targets.items()])
        hits = [self.ligand_hit(eid, query, set(targets)) if group == 0 else self.target_hit(eid, set(ligands))
                for _, _, group, _, eid in ranked[:n]]
        if whole:
            # a drug named as a whole: the uses that mention it are other drugs' (sitagliptin's names metformin)
            return hits
        for lid, use in self.used_for(query):
            if len(hits) >= n:
                break
            if lid not in ligands:
                hits.append(self.ligand_hit(lid, query, set(targets), use))
        return hits

    def _name_ends(self, query):
        """{id: (3, -n)} of the approved ligands a name of which has a word
        ending in a one-word query of SUFFIX_MIN letters or more, n the most
        of them that act on one target of theirs: no ligand is named
        "statin", so it held 1 of 5 (2026-11-30), and nystatin, cilastatin
        and pentostatin end so too, on no target the statins share."""
        word = query.strip().casefold()
        if len(word) < SUFFIX_MIN or not word.isalpha():
            return {}
        found = {lid for w, ids in self.ligand_index[1].items() if w != word and w.endswith(word)
                 for lid in ids if self.ligands[lid]["approved"]}
        targets = {lid: {ia.target for ia in self.of_ligand.get(lid, ()) if ia.target} for lid in found}
        shared = Counter(t for held in targets.values() for t in held)
        return {lid: (3, -max((shared[t] for t in targets[lid]), default=0)) for lid in found}

    def used_for(self, query):
        """[(ligand id, the passage of its use)] of the approved drugs that
        name every word of the query (but those in more than COMMON_SHARE of
        the uses) in one sentence of their clinical use. a sentence that
        states a use or an approval (_STATED) ranks first, then the sentence
        that comes first in its use, the words as a phrase, the place of
        the first of them in the sentence, and the ligand."""
        words = _use_words(query)
        need = [w for w in words if w not in self.common] or words
        if not need:
            return []
        found = []
        for lid in set.intersection(*(set(self.use_index.get(w, ())) for w in need)):
            best = None
            for i, sentence in enumerate(_SENTENCE.split(self.uses[lid])):
                held = _use_words(sentence)
                if not set(need) <= set(held):
                    continue
                rank = (not _STATED.intersection(held), i, not _holds_phrase(held, need),
                        min(held.index(w) for w in need))
                if best is None or rank < best[0]:
                    best = rank, sentence
                if not rank[0]:
                    break
            if best is not None:
                found.append((best[0], self._ligand_order(lid), lid, best[1]))
        return [(lid, _passage(sentence, need)) for _, _, lid, sentence in sorted(found)]

    def ligand_hit(self, lid, query, named=(), use=""):
        """a ligand's hit: its strongest interaction at each target, those at
        the `named` targets first, then its primary targets; `use` the
        passage of its clinical use it was found by."""
        lig = self.ligands[lid]
        inn = lig["inn"] if key(lig["inn"]) != key(lig["name"]) else ""
        facts = [f"GtoPdb ligand {lid}", lig["type"], "approved" if lig["approved"] else "",
                 "withdrawn" if lig["withdrawn"] else "", f"INN {inn}" if inn else "", _also(lig, query),
                 f"use: {use}" if use else ""]
        best = _best(self.of_ligand.get(lid, ()), lambda ia: ia.target or ia.target_name,
                     lambda ia: (ia.target not in named, not ia.primary, ia.strength is None, -(ia.strength or 0)))
        return {"title": lig["name"] + (f" ({lig['species']})" if lig["species"] else ""),
                "url": f"{ARCHIVE}{LIGAND_PAGE}{lid}",
                "snippet": _snippet(facts, _count(len(best), "target"), [line(ia) for ia in best])}

    def target_hit(self, tid, named=()):
        """a target's hit: the strongest interaction of each ligand acting
        on it, the `named` ligands first, then approved drugs and endogenous
        ligands."""
        t = self.targets[tid]
        facts = [f"GtoPdb target {tid}", t["type"], t["family"], f"gene {t['gene']}" if t["gene"] else "",
                 f"UniProt {t['uniprot']}" if t["uniprot"] else ""]
        best = _best(self.of_target.get(tid, ()), lambda ia: ia.ligand,
                     lambda ia: (ia.ligand not in named, not (ia.approved or ia.endogenous), ia.strength is None,
                                 -(ia.strength or 0)))
        return {"title": t["name"], "url": f"{ARCHIVE}{TARGET_PAGE}{tid}",
                "snippet": _snippet(facts, _count(len(best), "ligand"), [line(ia, "ligand") for ia in best])}


def _also(lig, query):
    """up to three synonyms worth showing: one the query names first, then
    brand names; no literature labels ("compound 4 [WO2011135376]"), none
    that only spell the name another way."""
    asked = {key(query), *(key(w) for w in query.split())}
    seen = {key(lig["name"]), key(lig["inn"])}
    shown = []
    for s in sorted(lig["synonyms"], key=lambda s: (key(s) not in asked, "®" not in s and "™" not in s)):
        k = key(s)
        if k and k not in seen and len(s) <= SYNONYM_CHARS and "[" not in s:
            seen.add(k)
            shown.append(s)
            if len(shown) == 3:
                break
    return f"also {', '.join(shown)}" if shown else ""


async def _download(http, query):
    """{file: bytes} of FILES, fresh from the guide, one after the other."""
    bodies = {}
    for i, f in enumerate(FILES):
        try:
            resp = await http.request(NAME, "GET", DATA + f, lang="en", document=False, check=False, spaced=i == 0,
                                      max_bytes=FILE_MAX_BYTES)
        except net.TooLarge as e:
            raise ParseError(f"{f} has more than FILE_MAX_BYTES ({FILE_MAX_BYTES}) bytes: {e}") from e
        net.classify(resp, query, markers=False)
        ctype = (resp.headers.get("content-type") or "").split(";")[0].strip().lower()
        if "html" in ctype:
            if "login" in str(resp.url).lower():
                raise NeedsLogin(f"iuphar: the guide's {f} now redirects to its login page "
                                 f"({net.brief_url(resp.url)}); the engine reads only its open files")
            raise ParseError(f"{f} answered {ctype}, not its csv")
        bodies[f] = resp.content or b""
    return bodies


def _stored(folder):
    """({file: bytes}, when the oldest was stored) of the copy in `folder`,
    None without a whole one: a file missing, past FILE_MAX_BYTES or not
    readable (logged)."""
    try:
        paths = [folder / f for f in FILES]
        if not all(p.is_file() for p in paths):
            return None
        sizes = {p.name: p.stat().st_size for p in paths}
        if max(sizes.values()) > FILE_MAX_BYTES:
            log.warning("engine iuphar: a stored file is past FILE_MAX_BYTES (%s); downloading anew", sizes)
            return None
        return {p.name: p.read_bytes() for p in paths}, min(p.stat().st_mtime for p in paths)
    except OSError as e:
        log.warning("engine iuphar: cannot read the stored files in %s (%s); downloading anew", folder, e)
        return None


def _store(folder, bodies):
    """keep the downloaded files in `folder` for every process; one that
    cannot be written costs the next process a download (logged)."""
    try:
        for f, body in bodies.items():
            state.write_bytes_atomic(folder / f, body, suffix=".csv")
    except OSError as e:
        log.warning("engine iuphar: could not keep the files in %s (%s)", folder, e)


def _parsed(stored):
    """the Database of a stored copy, None when it does not parse (logged)."""
    try:
        return Database(stored[0])
    except ParseError as e:
        log.warning("engine iuphar: the stored files do not parse (%s); downloading anew", e)
        return None


def _fresh(now):
    return _state["db"] is not None and now - _state["at"] <= REFRESH_S


async def database(http, query):
    """the guide's files, parsed: the copy in memory while it is fresh, else
    the copy in the data folder while that is (another process stored it),
    else the files downloaded anew and stored there. a refresh that fails
    leaves the newest copy in use, up to STALE_MAX_S old, and is tried again
    after RETRY_S."""
    async with _lock:
        now = time.time()
        if _fresh(now) or (_state["db"] is not None and now < _state["retry_at"]):
            return _state["db"]
        folder = Path(http.data_dir) / FOLDER
        stored = await asyncio.to_thread(_stored, folder)
        if stored is not None and stored[1] > _state["at"] and now - stored[1] <= REFRESH_S:
            db = await asyncio.to_thread(_parsed, stored)
            if db is not None:
                _state.update(db=db, at=stored[1], retry_at=0.0)
                log.info("engine iuphar: read %s from %s", db.version, folder)
                return db
            stored = None
        try:
            bodies = await _download(http, query)
            db = await asyncio.to_thread(Database, bodies)
        except (net.Blocked, net.RateLimited, net.Rejected, net.Resting, net.UnsafeUrl, RequestException, ParseError,
                NeedsLogin) as e:
            if stored is not None and stored[1] > _state["at"] and now - stored[1] <= STALE_MAX_S:
                # a process that starts with an old copy stored answers from it too
                held = await asyncio.to_thread(_parsed, stored)
                if held is not None:
                    _state.update(db=held, at=stored[1])
            if _state["db"] is None or now - _state["at"] > STALE_MAX_S:
                raise
            # the copy in hand is a whole release of the guide, which changes a
            # few times a year: it answers until the refresh works
            log.warning("engine iuphar: the refresh failed, %s (%.0f days old) answers until it works: %s",
                        _state["db"].version, (now - _state["at"]) / 86400, net.describe(e))
            _state["retry_at"] = now + RETRY_S
            return _state["db"]
        await asyncio.to_thread(_store, folder, bodies)
        _state.update(db=db, at=now, retry_at=0.0)
        log.info("engine iuphar: downloaded %s into %s", db.version, folder)
        return db


async def search(http, query, lang, region, n):
    db = await database(http, query)
    return db.search(query, n)
