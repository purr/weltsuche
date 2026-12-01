"""the fda adverse event reporting system (faers) through openfda's drug
event endpoint (api.fda.gov/drug/event.json, no key: 240 requests a minute,
1,000 a day per address, shared with the openfda label engine; checked
2026-11-28). the query is looked up as a drug's generic or brand name, its
first words too; for each drug found, one hit: how many reports name it,
how many of them are serious, and the reactions reported most often.
reports are unverified and show no causation, as openfda's disclaimer
says; a drug named in a report may be a suspect or a concomitant one."""

import re
from urllib.parse import urlencode

from .. import net
from .common import answer_shape, decode_json

NAME = "faers"
HOME = "https://open.fda.gov/data/faers/"
# the same api and the same daily allowance as openfda's labels
BREAKER = "openfda"
# an api serves no decoys: a hit names the one word of the query it was
# found by, where engines.run's decoy check wants two of a longer query's
HIDDEN_MATCHES = True
RECORDS = True
API = "https://api.fda.gov/drug/event.json"

# the names tried: the whole query, then its first words
NAME_TRIES = 3
# the reactions named in a hit
REACTIONS = 10
_WORD = re.compile(r"[\w.-]{4,}")
_REACTIONS = "patient.reaction.reactionmeddrapt.exact"


def tries(query):
    """the drug names a query is looked up by, in order."""
    words = [w for w in query.split() if _WORD.fullmatch(w)]
    return list(dict.fromkeys([" ".join(query.split()), *words]))[:NAME_TRIES] if words else []


def term(name):
    """openfda's search for the reports that name a drug: its generic or its brand name."""
    quoted = name.replace('"', "")
    return f'patient.drug.openfda.generic_name:"{quoted}" patient.drug.openfda.brand_name:"{quoted}"'


async def _count(http, query, name, field, limit=None, spaced=False):
    """openfda's counts of `field` over the reports naming `name`; None when
    no report does (its 404 "NOT_FOUND")."""
    params = {"search": term(name), "count": field, **({"limit": limit} if limit else {})}
    resp = await http.request(NAME, "GET", API, lang="en", document=False, check=False, spaced=spaced, bucket=BREAKER,
                              params=params)
    if resp.status_code == 404 and '"NOT_FOUND"' in resp.text:
        return None
    net.classify(resp, query, markers=False)
    with answer_shape():
        data = decode_json(resp, query)
        return data["results"], data["meta"].get("last_updated") or ""


def to_hit(name, reactions, serious, updated):
    """a drug's hit: `reactions` and `serious` are openfda's counts."""
    by_class = {str(r["term"]): r["count"] for r in serious}
    reports = sum(by_class.values())
    grave = by_class.get("1", 0)
    named = ", ".join(f"{str(r['term']).lower()} {r['count']:,}" for r in reactions[:REACTIONS])
    facts = [f"{reports:,} reports name it" + (f", {grave:,} serious ({grave / reports:.0%})" if reports else ""),
             f"top reactions: {named}" if named else "", f"openfda data of {updated}" if updated else "",
             "unverified reports, no proof of cause"]
    url = f"{API}?{urlencode({'search': term(name), 'count': _REACTIONS})}"
    return {"title": f"{name[:1].upper()}{name[1:]}: adverse event reports (FAERS)", "url": url,
            "snippet": " · ".join(f for f in facts if f)}


async def search(http, query, lang, region, n):
    hits = []
    for i, name in enumerate(tries(query)):
        reactions = await _count(http, query, name, _REACTIONS, REACTIONS, spaced=i == 0)
        if reactions is None:
            continue
        serious = await _count(http, query, name, "serious")
        with answer_shape():
            hits.append(to_hit(name, reactions[0], serious[0] if serious else [], reactions[1]))
        if i == 0 or len(hits) >= n:
            # the whole query named a drug: its words are part of that name
            break
    return hits
