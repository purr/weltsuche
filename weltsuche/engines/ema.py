"""the european medicines agency's medicines: every centrally authorised,
refused, withdrawn or suspended medicine with its epar page. ema's site
search answers plain clients with a security gate (http 401, "I'm human",
2026-11-25); the agency's own daily json report of all medicines
(about 5 mb, 2,765 records on 2026-11-25) is open, so it is downloaded
once per CATALOGUE_TTL_S and searched here. a hit is one medicine: status,
active substance, therapeutic area, authorisation date, the special
pathways (orphan, conditional, prime) and the start of its indication."""

import asyncio
import time
from datetime import datetime

from .common import ParseError, answer_shape, api_json, hits_of, query_tokens

NAME = "ema"
HOME = "https://www.ema.europa.eu/"
# match() reads fields a hit leaves out (the atc code, the pharmacotherapeutic
# group), so engines.run judges no decoy (review 2026-11-27)
HIDDEN_MATCHES = True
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
_TEXT = _NAMES + ("therapeutic_area_mesh", "pharmacotherapeutic_group_human", "therapeutic_indication",
                  "atc_code_human", "marketing_authorisation_developer_applicant_holder")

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


def to_hit(r):
    indication = " ".join((r.get("therapeutic_indication") or "").split())
    indication = indication if len(indication) <= INDICATION_CHARS else indication[:INDICATION_CHARS - 1] + "…"
    authorised = _iso(r.get("marketing_authorisation_date"))
    facts = [(r.get("medicine_status") or "").lower(), r.get("active_substance") or "",
             "veterinary" if r.get("category") == "Veterinary" else "",
             r.get("therapeutic_area_mesh") or "", f"authorised {authorised}" if authorised else "",
             ", ".join(label for key, label in _FLAGS if r.get(key) == "Yes"),
             r.get("marketing_authorisation_developer_applicant_holder") or "", indication]
    return {"title": r.get("name_of_medicine") or "", "url": r.get("medicine_url") or "",
            "snippet": " · ".join(f for f in facts if f)}


def match(records, query, n):
    """the records for a query: those whose name or substance has one of
    its words, or that have every word somewhere; every word first, then
    the most words, then a word in the name."""
    tokens = query_tokens(query)
    if not tokens:
        return []
    ranked = []
    for i, r in enumerate(records):
        names = " ".join(str(r.get(k) or "") for k in _NAMES).lower()
        text = " ".join(str(r.get(k) or "") for k in _TEXT).lower()
        found = sum(t in text for t in tokens)
        named = any(t in names for t in tokens)
        if found == len(tokens) or named:
            ranked.append((found < len(tokens), -found, not named, i))
    return [records[i] for *_, i in sorted(ranked)[:n]]


async def search(http, query, lang, region, n):
    records = await _records(http, query)
    with answer_shape():
        return hits_of(NAME, match(records, query, n), to_hit)
