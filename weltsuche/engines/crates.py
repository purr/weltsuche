"""rust crates through crates.io's api (no login), asked with the session's
browser fingerprint: the api answers it, and a plain client user agent gets
http 403 (measured 2026-11-24).

crates.io's relevance order missed the crates people use: tokio for "async
runtime", reqwest for "http client", clap for "cli argument parser"
(2026-11-28). so a search asks for two lists of the query, by relevance and
by downloads in the last 90 days, and orders their union by those
downloads. crates.io matches a query's words anywhere, readmes included
(hashbrown and nom came up for "logging", 2026-11-29): a crate of the
downloads list joins when every word of the query but GENERIC ones begins a
word of its name or description, or some word does and it has DOMINANT
times the downloads of the relevance list's most used crate (tokio, whose
description lacks "runtime"). the list carries no keywords (null in all
4,266 entries of 96 answers), so axum, whose description lacks "web" and
"framework", stays out of "web framework". a part of another crate of the
union goes after the others, and the crate the query names goes first.
labelled crates in the top 5, relevance order against this (queries labelled
from blessed.rs and lib.rs, live answers of 2026-11-29): 4 against 21 on
round 3's 12 queries, 4 against 19 on 12 held out, 1 against 8 on 8 more."""

import asyncio
import logging
import re

from curl_cffi.requests.exceptions import RequestException

from .. import net
from .common import HitsResult, ParseError, answer_shape, decode_json, hits_of, query_tokens

log = logging.getLogger("weltsuche.engines")

NAME = "crates"
HOME = "https://crates.io/"
API = "https://crates.io/api/v1/crates"
# crates.io's data access policy: at most one request a second (crates.io/data-access,
# read 2026-11-29). not GAP_S, which engines._pacing takes as the floor between two
# searches: those stay ENGINE_GAP_S apart as before
REQUEST_GAP_S = 1.0
# crates of each list, as round 3 measured the union (2026-11-28)
PER_LIST = 20
# crates.io's own most (MAX_PER_PAGE in its src/controllers/helpers/pagination.rs)
MAX_PER_PAGE = 100
# a downloads-list crate that names only some words of the query joins with
# this many times the downloads of the relevance list's most used crate: let
# in with fewer, wry, axum-server and egui pushed salvo out of "web framework"
# (2026-11-29)
DOMINANT = 2.0
# words any crate may say of itself, no topic: "rust" is in the name or
# description of 22% of the 3,078 crates seen live, "library" of 13%, and
# with "rust" checked rustls, hashbrown and tracing led "rust http client",
# "rust logging" and "rust web framework" (2026-11-29)
GENERIC = frozenset(("rust", "crate", "crates", "library", "libraries", "lib"))
SORTS = ("relevance", "recent-downloads")
# what one list's request or answer fails with; the other list's hits still come. a 429 or a wall
# (net.RateLimited, net.Blocked) is not one: engines.run rests the engine for it, as crates.io's
# one-request-a-second policy wants; swallowed, every next search sent both again (review 2026-11-29)
LIST_FAILURES = (net.Resting, net.Unavailable, net.Rejected, ParseError, RequestException)
_WORD = re.compile(r"[^\W_]+")


def to_hit(crate):
    version = crate.get("default_version") or crate.get("max_version") or ""
    facts = [crate.get("description") or "", f"v{version}" if version else "",
             f"{crate.get('recent_downloads') or 0:,} downloads in 90 days", (crate.get("updated_at") or "")[:10]]
    # the name read strictly: a crate without it was a hit linking crates/None (test 2026-11-28)
    return {"title": crate["name"], "url": f"{HOME}crates/{crate['name']}",
            "snippet": " · ".join(" ".join(f.split()) for f in facts if f)}


def _checked(crate):
    """`crate`, when the facts the ranking reads have the types crates.io's
    api documents; hits_of leaves a crate of another shape out."""
    if not (isinstance(crate["name"], str) and isinstance(crate.get("description") or "", str)
            and isinstance(crate.get("recent_downloads") or 0, (int, float))):
        raise TypeError("a crate's name, description or downloads of another type than the api documents")
    return crate


def _downloads(crate):
    return crate.get("recent_downloads") or 0


def _said(crate):
    return " ".join((crate.get("description") or "").lower().split())


def _part_of(crate, union):
    """whether `crate` is a part of another crate of `union`: named after it
    with - or _, and its description names it or repeats its description
    (rocket_codegen "Procedural macros for the Rocket web framework.",
    salvo_core's the same as salvo's; 2026-11-29)."""
    name, said = crate["name"], _said(crate)
    for other in union:
        head = other["name"]
        if other is not crate and name.startswith((head + "-", head + "_")) and (
                re.search(rf"\b{re.escape(head.lower())}\b", said) or (said and said == _said(other))):
            return True
    return False


def ranked(relevance, downloads, query):
    """the crates of both lists once, most downloaded first: of the downloads
    list those that name the query (see the module's text), parts of another
    crate after the others, and the crate the query names first."""
    words = query_tokens(query) - GENERIC
    best = max(map(_downloads, relevance), default=0)

    def names_query(crate):
        own = _WORD.findall(f"{crate['name']} {crate.get('description') or ''}".lower())
        named = sum(any(w.startswith(t) for w in own) for t in words)
        return named == len(words) or (named > 0 and _downloads(crate) >= DOMINANT * best)

    union = {}
    # a query without a word to check (each under three letters, or GENERIC) takes nothing of the downloads list
    for crate in [*relevance, *(c for c in downloads if words and names_query(c))]:
        union.setdefault(crate["name"], crate)
    crates = list(union.values())
    parts = {c["name"] for c in crates if _part_of(c, crates)}
    return sorted(crates, key=lambda c: (c.get("exact_match") is not True, c["name"] in parts, -_downloads(c)))


async def _list(http, query, lang, sort, size):
    resp = await http.request(NAME, "GET", API, lang=lang, document=False, check=False, gap=REQUEST_GAP_S,
                              params={"q": query, "per_page": size, "sort": sort})
    net.classify(resp, query, markers=False)
    with answer_shape():
        # read strictly: an empty answer has its crates list too (seen 2026-11-28), so
        # one without it is drift, not "no results"
        return hits_of(NAME, decode_json(resp, query)["crates"], _checked)


async def search(http, query, lang, region, n):
    size = min(max(n, PER_LIST), MAX_PER_PAGE)
    # both lists in one go: the engine's queue sends them REQUEST_GAP_S apart,
    # and one that fails leaves the other's
    answers = await asyncio.gather(*(_list(http, query, lang, sort, size) for sort in SORTS),
                                   return_exceptions=True)
    failed = [(sort, a) for sort, a in zip(SORTS, answers) if isinstance(a, BaseException)]
    for _, e in failed:
        if not isinstance(e, LIST_FAILURES):
            raise e
    relevance, downloads = ([] if isinstance(a, BaseException) else a for a in answers)
    hits = hits_of(NAME, ranked(relevance, downloads, query), to_hit)[:n]
    if not failed:
        return hits
    sort, e = failed[0]
    # a failure with nothing beside it is the engine's: no "no results"
    if len(failed) == len(SORTS) or not hits:
        raise e
    log.warning("engine %s: its %s list failed for %r, the other list's hits only: %s", NAME, sort, query,
                net.describe(e))
    found = HitsResult(hits)
    other = next(s for s in SORTS if s != sort)
    found.note = f"crates.io's {sort} list failed ({net.describe(e)}): the hits come from its {other} list alone"
    return found
