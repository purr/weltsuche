"""npm packages (javascript, typescript, node) through the registry's own
search api (no login).

npm's own order is text match alone: the popularity, quality and maintenance
weights the api still takes have done nothing since 2024-12-02, and for
"http client" it put socks5-http-client (last release 2018) above axios
(2026-10-30). so the engine asks for the first POOL matches and ranks them
by a blend of npm's text score, the weekly downloads and the age of the
last release (`rank`)."""

import math
from datetime import datetime, timezone

from .common import ParseError, answer_shape, api_json, hits_of

NAME = "npm"
HOME = "https://www.npmjs.com/"

# text matches re-ranked: axios was 7th for "http client", the next
# well-known clients (needle, gaxios, ky) 9th to 17th
POOL = 50
# npm refuses a longer text (see fitted)
TEXT_MAX = 64

# weekly downloads at which the popularity term reaches 1, like the best text
# match: a hundred million (axios had 146 million, 2026-10-30)
DOWNLOADS_FULL = 1e8
# a package without a release for longer than this starts to sink, by
# STALE_PER_YEAR a year, at most STALE_MAX: a finished small library is not
# dead, but six years without a release usually is
STALE_AFTER_YEARS = 2
STALE_PER_YEAR = 0.1
STALE_MAX = 0.5


def rank(found, now=None):
    """npm's results best first: text score relative to the best match (0 to
    1) plus log weekly downloads scaled to DOWNLOADS_FULL (0 to about 1),
    minus the staleness penalty. a package without download numbers gets no
    popularity, one without a release date no penalty."""
    now = now or datetime.now(timezone.utc)
    scores = [f.get("searchScore") for f in found]
    if any(not isinstance(s, (int, float)) for s in scores):
        raise ParseError("npm: a result without a numeric searchScore, which the ranking needs")
    top = max(scores, default=0) or 1

    def blend(item):
        f, score = item
        weekly = (f.get("downloads") or {}).get("weekly")
        popular = math.log10(weekly + 1) / math.log10(DOWNLOADS_FULL) if isinstance(weekly, int) and weekly > 0 else 0.0
        stale = 0.0
        released = (f.get("package") or {}).get("date") or ""
        if released:
            try:
                when = datetime.fromisoformat(released.replace("Z", "+00:00"))
            except ValueError:
                raise ParseError(f"npm: release date {released!r} is not iso 8601") from None
            # a date without an offset is utc: subtracting it from an aware
            # `now` raised TypeError, an internal error (review 2026-11-24)
            when = when if when.tzinfo else when.replace(tzinfo=timezone.utc)
            years = (now - when).days / 365
            stale = min(STALE_MAX, max(0.0, years - STALE_AFTER_YEARS) * STALE_PER_YEAR)
        return score / top + popular - stale

    return [f for f, _ in sorted(zip(found, scores), key=blend, reverse=True)]


def hit(found):
    package = found.get("package") or {}
    weekly = (found.get("downloads") or {}).get("weekly")
    facts = [package.get("description") or "", f"v{package['version']}" if package.get("version") else "",
             f"{weekly:,} downloads a week" if isinstance(weekly, int) else "", (package.get("date") or "")[:10]]
    # the name read strictly: a package without it was a hit linking package/None (test 2026-11-28)
    name = package["name"]
    return {"title": name, "url": (package.get("links") or {}).get("npm") or f"{HOME}package/{name}",
            "snippet": " · ".join(f for f in facts if f)}


def fitted(query):
    """the query cut to the words that fit npm's text limit: a longer one
    answers http 400 ERR_TEXT_LENGTH ("must be between 2 and 64
    characters", seen 2026-11-25)."""
    if len(query) <= TEXT_MAX:
        return query
    cut = query[:TEXT_MAX + 1].rsplit(" ", 1)[0]
    return cut if len(cut) <= TEXT_MAX else query[:TEXT_MAX]


async def search(http, query, lang, region, n):
    data = await api_json(http, NAME, "https://registry.npmjs.org/-/v1/search", query,
                          params={"text": fitted(query), "size": max(n, POOL)})
    with answer_shape():
        # read strictly: an empty answer has its objects list too (seen 2026-11-28), so
        # one without it is drift, not "no results"
        return hits_of(NAME, rank(data["objects"])[:n], hit)
