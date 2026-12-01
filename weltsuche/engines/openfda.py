"""drug labels of the us food and drug administration through openfda
(api.fda.gov/drug/label.json, no key: 240 requests a minute, 1,000 a day
per address). a hit is one label (the structured product label dailymed
shows): brand and generic name, maker, label date, the boxed warning and the
indication. the link is the label on dailymed, which holds the same spl.

openfda gives its matches in no order of relevance, so a search asks in
steps (`searches`, one to three requests) until it has its labels: the
labels named so first, then those that hold the query as a phrase, then
those that hold all its words."""

import re
from datetime import datetime

from .. import net
from .common import answer_shape, decode_json, hits_of

NAME = "openfda"
HOME = "https://open.fda.gov/"
# the words match any section of a label, most of which a hit leaves out,
# so engines.run judges no decoy (review 2026-11-27)
HIDDEN_MATCHES = True
RECORDS = True
API ="https://api.fda.gov/drug/label.json"
DAILYMED = "https://dailymed.nlm.nih.gov/dailymed/drugInfo.cfm?setid="

# label sections quoted in a snippet, cut to this many characters each
SECTION_CHARS = 220
_WORD = re.compile(r"[\w.-]+")
# openfda's own syntax, a field:value pair (openfda.brand_name:keytruda,
# _exists_:boxed_warning). any colon passed "Type 2 diabetes: metformin" as
# it was, its words searched as a field named "diabetes" (review 2026-11-27)
_FIELD = re.compile(r"\b[a-z_][\w.]*:\S")


def searches(query):
    """openfda's searches for a query, asked in this order until there are
    labels enough: the labels whose brand or generic name it is, those that
    hold it as a phrase, then (for two words or more) those that hold every
    word. "pembrolizumab" asked once matched 90 labels, pomalidomide's and
    pemetrexed's first and keytruda's not among the first ten (2026-11-28).
    its own syntax (a field:value pair) is one search, as it is."""
    words = _WORD.findall(query)
    if _FIELD.search(query) or not words:
        return [query]
    phrase = " ".join(words)
    steps = [f'openfda.brand_name:"{phrase}" openfda.generic_name:"{phrase}"', f'"{phrase}"']
    return steps + ([" AND ".join(f'"{w}"' for w in words)] if len(words) > 1 else [])


def _first(label, key):
    value = label.get(key)
    return value[0] if isinstance(value, list) and value else value if isinstance(value, str) else ""


def _section(label, key, heading):
    body = " ".join(_first(label, key).split())
    # the section opens with its own number and heading ("1 INDICATIONS AND USAGE")
    body = re.sub(rf"^[\d.\s]*{heading}\s*", "", body, flags=re.I)
    if not body:
        return ""
    return f"{heading.lower()}: " + (body if len(body) <= SECTION_CHARS else body[:SECTION_CHARS - 1] + "…")


def to_hit(label):
    fda = label.get("openfda") or {}
    brand, generic = ", ".join(fda.get("brand_name") or []), ", ".join(fda.get("generic_name") or [])
    maker = ", ".join(fda.get("manufacturer_name") or [])
    title = f"{brand} ({generic.lower()})" if brand and generic else brand or generic or _first(label, "spl_product_data_elements")[:80]
    try:
        effective = datetime.strptime(label.get("effective_time") or "", "%Y%m%d").date().isoformat()
    except ValueError:
        effective = ""
    facts = [f"{maker} label" if maker else "drug label", f"effective {effective}" if effective else "",
             ", ".join(fda.get("route") or []).lower(),
             _section(label, "boxed_warning", "WARNING"), _section(label, "indications_and_usage", "INDICATIONS AND USAGE")]
    set_id = label.get("set_id") or ""
    return {"title": title, "url": DAILYMED + set_id if set_id else "", "snippet": " · ".join(f for f in facts if f)}


async def search(http, query, lang, region, n):
    labels, seen = [], set()
    for i, term in enumerate(searches(query)):
        resp = await http.request(NAME, "GET", API, lang="en", document=False, check=False, spaced=i == 0,
                                  params={"search": term, "limit": n - len(labels)})
        if resp.status_code == 404 and '"NOT_FOUND"' in resp.text:
            # openfda answers a search without a match with 404 and this code;
            # any other 404 (a moved endpoint) is judged by classify
            continue
        net.classify(resp, query, markers=False)
        with answer_shape():
            for label in decode_json(resp, query).get("results") or []:
                set_id = label.get("set_id") if isinstance(label, dict) else None
                if set_id is None or set_id not in seen:
                    seen.add(set_id)
                    labels.append(label)
        if len(labels) >= n:
            break
    return hits_of(NAME, labels[:n], to_hit)
