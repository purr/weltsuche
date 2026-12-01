"""the european medicines agency's medicines: every centrally authorised,
refused, withdrawn or suspended medicine with its epar page. ema's site
search answers plain clients with a security gate (http 401, "I'm human",
2026-11-25); the agency's own daily json report of all medicines
(about 5 mb, 2,765 records on 2026-11-25) is open, so it is downloaded
once per CATALOGUE_TTL_S and searched here. a hit is one medicine: status,
active substance, therapeutic area, authorisation date, the special
pathways (orphan, conditional, prime) and the start of its indication."""

import asyncio
import re
import time
from datetime import datetime

from .common import ParseError, answer_shape, api_json, hits_of, query_tokens

NAME = "ema"
HOME = "https://www.ema.europa.eu/"
# match() reads fields a hit leaves out (the atc code, the pharmacotherapeutic
# group), so engines.run judges no decoy (review 2026-11-27)
HIDDEN_MATCHES = True
RECORDS = True
CATALOGUE ="https://www.ema.europa.eu/en/documents/report/medicines-output-medicines_json-report_en.json"

# the report is rebuilt once a day (its last-modified said 17:00 utc, 2026-11-25)
CATALOGUE_TTL_S = 12 * 3600
INDICATION_CHARS = 240

# the yes/no fields worth naming when they are yes, as a person would say them
_FLAGS = (("orphan_medicine", "orphan"), ("conditional_approval", "conditional approval"),
          ("exceptional_circumstances", "exceptional circumstances"), ("prime_priority_medicine", "prime"),
          ("accelerated_assessment", "accelerated assessment"), ("additional_monitoring", "additional monitoring"),
          ("biosimilar", "biosimilar"), ("generic", "generic"), ("advanced_therapy", "advanced therapy"))
_NAMES = ("name_of_medicine", "international_non_proprietary_name_common_name", "active_substance")
# the other fields searched but the indication, whose match counts for less:
# "EGFR" put Yervoy and Stivarga in its first five through "no sensitising
# EGFR mutation" and "an anti-EGFR therapy" in their indications (2026-11-28)
_OTHERS = ("therapeutic_area_mesh", "pharmacotherapeutic_group_human", "atc_code_human")
# matched, but no more than the indication: the holder ALK-Abelló put its
# adrenaline spray eurneffy first for "ALK" (2026-11-30)
_HOLDER = "marketing_authorisation_developer_applicant_holder"
# a medicine's status, in the order its records are shown: authorised, an
# opinion not decided on yet, suspended, no longer authorised (withdrawn,
# expired, lapsed, revoked), then never authorised (refused, application
# withdrawn); the report's ten statuses on 2026-11-28
_STATUS = {"authorised": 0, "opinion": 1, "suspended": 2, "withdrawn": 3, "expired": 3, "lapsed": 3, "revoked": 3}
_NEVER = 4
_WORD = re.compile(r"[^\W_]+")
_NUMBER = re.compile(r"\b\d{1,2}\b")
_HYPHENATED = re.compile(r"[^\W_]+(?:-[^\W_]+)+")
# what makes a mention in an indication a population the medicine is not
# for: before it "with no EGFR, ALK or ROS1 aberrations" (libtayo), "who do
# not have EGFR mutant" (tecentriq), "without EGFR activating mutations"
# (tarceva), "an anti-EGFR therapy" (stivarga); after it "HER2-negative
# breast cancer" (avastin), "should also have received targeted therapy
# before receiving" (keytruda), seen 2026-11-29
_NOT_BEFORE = re.compile(r"\b(?:no|not|without|anti)[\W_]+(?:[^\W_]+[\W_]+){0,2}$")
_NOT_AFTER = re.compile(r"^[\W_]+(?:[^\W_]+[\W_]+)?negative\b|should also have received")

_catalogue = {"at": 0.0, "records": []}
_lock = asyncio.Lock()


async def _records(http, query):
    async with _lock:
        if not _catalogue["records"] or time.time() - _catalogue["at"] > CATALOGUE_TTL_S:
            data = await api_json(http, NAME, CATALOGUE, query)
            with answer_shape():
                records = [r for r in data.get("data") or [] if isinstance(r, dict)]
                if not records:
                    # a report without its records (a renamed key) answered every
                    # query "no results" and was downloaded again for each
                    # search (review 2026-11-27); the real one held 2,765 (2026-11-25)
                    raise ParseError("the medicines report holds no medicine records")
                _catalogue.update(at=time.time(), records=records)
        return _catalogue["records"]


def _iso(day):
    try:
        return datetime.strptime(day, "%d/%m/%Y").date().isoformat()
    except (TypeError, ValueError):
        return ""


def _substance(r):
    """a record's active substance, else its inn: 93 of the 2,765 records
    (bavencio, imbruvica) left active_substance empty (2026-11-29)."""
    return str(r.get("active_substance") or r.get("international_non_proprietary_name_common_name") or "")


def to_hit(r):
    indication = " ".join((r.get("therapeutic_indication") or "").split())
    indication = indication if len(indication) <= INDICATION_CHARS else indication[:INDICATION_CHARS - 1] + "…"
    authorised = _iso(r.get("marketing_authorisation_date"))
    facts = [(r.get("medicine_status") or "").lower(), _substance(r),
             "veterinary" if r.get("category") == "Veterinary" else "",
             r.get("therapeutic_area_mesh") or "", f"authorised {authorised}" if authorised else "",
             ", ".join(label for key, label in _FLAGS if r.get(key) == "Yes"),
             r.get("marketing_authorisation_developer_applicant_holder") or "", indication]
    return {"title": r.get("name_of_medicine") or "", "url": r.get("medicine_url") or "",
            "snippet": " · ".join(f for f in facts if f)}


def _order(r, asked, about=0.0):
    """how a record ranks among those that match a query alike (`asked` the
    query's terms and short numbers, `about` how much of an indication that
    alone holds them is about them, _about's): its therapeutic area holding
    them all, then its status (_STATUS), human before veterinary, fewer
    active substances (sitagliptin's own medicines before its
    combinations), the original before generics and biosimilars, the
    indication most about the query, then the earliest authorisation: a
    drug's original first, its duplicates and copies after (januvia
    2007-03-20, xelevia 2007-03-21, tesavel 2008-01-10). in the report's
    order, "adalimumab" listed the biosimilar idacio before humira,
    "sitagliptin" a generic before januvia, and "imatinib" two withdrawn
    generics before authorised ones (2026-11-28)."""
    area = set(_WORD.findall(str(r.get("therapeutic_area_mesh") or "").casefold()))
    status = _STATUS.get(str(r.get("medicine_status") or "").casefold(), _NEVER)
    # a record that names no substance counted as one of none: bavencio led "urothelial carcinoma", and
    # 57 records name neither substance nor inn (2026-11-29)
    substances = max(1, len([s for s in _substance(r).split(";") if s.strip()]))
    copy = r.get("generic") == "Yes" or r.get("biosimilar") == "Yes"
    return (not asked <= area, status, r.get("category") == "Veterinary", substances, copy, -about,
            _iso(r.get("marketing_authorisation_date")) or "9999")


def _about(indication, starts):
    """how much of an indication is about the query: the times it names the
    query's terms (`starts`, the patterns that find each at the start of a
    word: "statin" in "statins", not "egfr" in "VEGFR") as a population the
    medicine is for (_NOT_BEFORE and _NOT_AFTER leave the others out), per
    character. by the count alone mekinist (five in 1,258 characters) came
    before zelboraf (one in 145) for "BRAF", and tecentriq, whose text
    repeats itself, had ten for "EGFR" (2026-11-29)."""
    named = sum(1 for s in starts for m in s.finditer(indication)
                if not _NOT_BEFORE.search(indication[max(0, m.start() - 60):m.start()])
                and not _NOT_AFTER.search(indication[m.end():m.end() + 80]))
    return named / len(indication) if named else 0.0


def match(records, query, n):
    """the records for a query: those whose name or substance has one of
    its words, or that have every word somewhere. every word first, then
    the most words, then the most of the query a record holds (its terms
    and short numbers), then the most of it held outside the indication
    (the names and _OTHERS), then in _order: a record whose indication
    alone names the query by how much of it is about the query (_about).
    "EGFR" is named five times in tagrisso's indication, in yervoy's and
    stivarga's once, in what they do not treat (2026-11-29)."""
    # query_tokens keeps none of "PD-L1", so it found nothing: its hyphenated
    # whole, else its words of letters and digits, stand in (2026-11-30), the
    # whole next to other words too, its parts dropped: "PD-L1 inhibitor" lost "pd" (review 2026-12-01)
    hyphenated = set(_HYPHENATED.findall(query.lower()))
    parts = {p for h in hyphenated for p in _WORD.findall(h)}
    tokens = ((query_tokens(query) - parts) | hyphenated
              or {w for w in _WORD.findall(query.lower()) if not w.isalpha() and not w.isdigit()})
    if not tokens:
        return []
    # query_tokens keeps the letters of "HER2" and "FGFR3" alone: "her" is in
    # mabthera and "other", "fgfr" in pemigatinib's FGFR2 (2026-11-29). a
    # word of letters and digits is a term of its own, unless a token holds it ("l1" of "pd-l1")
    mixed = {w for w in _WORD.findall(query.lower())
             if not w.isalpha() and not w.isdigit() and not any(w in t for t in tokens)}
    # "ALK" matched inside alkindi and "alkylating": an acronym of three
    # capitals or fewer matches as a whole word (2026-11-30)
    whole = {w.lower(): re.compile(rf"(?<![^\W_]){re.escape(w.lower())}(?![^\W_])")
             for w in _WORD.findall(query) if w.isalpha() and w.isupper() and len(w) <= 3}

    def has(t, text):
        return bool(whole[t].search(text)) if t in whole else t in text

    # a term counts in a drug's names wherever it stands ("statin" in
    # "pravastatin"), elsewhere at the start of a word: "alk" was in the
    # holder "Dr. Falk Pharma" (2026-11-29)
    terms = {t: whole.get(t) or re.compile(rf"(?<![^\W_]){re.escape(t)}")
             for t in {t for t in tokens if not any(t in w for w in mixed)} | mixed}
    # "type 2 diabetes": its tokens leave the 2 out, which tells type 2 from type 1
    numbers = set(_NUMBER.findall(query))
    ranked = []
    for i, r in enumerate(records):
        names = " ".join(str(r.get(k) or "") for k in _NAMES).lower()
        held = " ".join(str(r.get(k) or "") for k in _OTHERS).lower()
        others = f"{held} {str(r.get(_HOLDER) or '').lower()}"
        indication = str(r.get("therapeutic_indication") or "").lower()
        found = sum(has(t, names) or has(t, others) or has(t, indication) for t in tokens)
        if found == len(tokens) or any(has(t, names) for t in tokens):
            held_words = set(_WORD.findall(f"{names} {others}")) if numbers else set()
            words = held_words | set(_WORD.findall(indication)) if numbers else set()
            full = sum(has(t, names) or has(t, others) or has(t, indication) for t in terms) + len(numbers & words)
            inheld = sum(has(t, names) or bool(s.search(held)) for t, s in terms.items()) + len(numbers & held_words)
            about = 0.0 if inheld else _about(indication, terms.values())
            ranked.append((found < len(tokens), -found, -full, -inheld, _order(r, set(terms) | numbers, about), i))
    return [records[i] for *_, i in sorted(ranked)[:n]]


async def search(http, query, lang, region, n):
    records = await _records(http, query)
    with answer_shape():
        # in a thread: "HER2" took 218 ms of the 2,765 records, its "her" in nearly every one (measured 2026-11-29)
        return hits_of(NAME, await asyncio.to_thread(match, records, query, n), to_hit)
