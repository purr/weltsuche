"""news of the whole world through gdelt's doc 2.0 api (no login): articles
in 65 languages, each with its outlet, language, country and the time gdelt
saw it. gdelt translates every article into english and searches the
translations (its documentation), so the query is english words, and one
english query finds the outlets of every language: "flood
sourcelang:german" found heute.at, bild.de and deutschlandfunk.de on floods
(2026-11-28). the query takes gdelt's operators: sourcelang:german,
sourcecountry:austria, domain:, "a phrase", (a OR b). `time` is its
timespan; without one it searches its whole window, the last three months
(its documentation), which a year's search keeps too.

gdelt asks for one request every 5 seconds, and refused far more: 11 of 12
requests 20 s to 3 minutes apart got http 429, without a retry-after and
each after 11 to 17 s (2026-11-28; 3 of 5 in sweep 4), and later that day
every one of 4 searches for articles 60 s apart, its 429 a text without a
content type ("Please limit requests to one every 5 seconds ..."); so a 429
rests it for BREAKER_RATE_LIMIT_S, and it is in no set: ask it by name. the
refusal does not depend on the client: on 2026-11-30 the first request and
four more 10 s apart got 429, as chrome and as a plain client, over https and
http, with and without a timespan; other users report the same for single
requests from their ip (github conflict-monitor#24, open-navigator#542). a
query it cannot run is answered at http 200 with a text/html message ("Your
search contained a keyword that was too short." for "ab"), a search without
a match with `{}` (both seen live 2026-11-28). whether a timespan of a year
reaches past its three months is not seen yet: its searches got 429."""

import re
from datetime import datetime, timezone

from .. import net
from .common import QueryError, answer_shape, decode_json, hits_of, plain

NAME = "gdelt"
HOME = "https://www.gdeltproject.org/"
API = "https://api.gdeltproject.org/api/v2/doc/doc"
# the most articles one answer holds (maxrecords up to 250, its documentation)
LIMIT = 250

PARAMS = {"time": ("day", "week", "month", "year")}
# days, which its timespan reads unambiguously ("m" is months there, "min"
# minutes); a year is its whole window, so no timespan
TIMESPAN = {"day": "1d", "week": "7d", "month": "31d"}

# an english query matches articles in other languages, whose titles do not
# hold its words
HIDDEN_MATCHES = True

# gdelt splits its titles into words, punctuation too: "Unwetter : Erst Feuer
# mit 31 Toten , jetzt Hochwasser" (2026-11-28)
_LOOSE = re.compile(r"\s+(?=[,.;:!?)])")


def to_hit(article):
    seen = article.get("seendate") or ""
    when = datetime.strptime(seen, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc) if seen else None
    facts = [article.get("domain") or "",
             ", ".join(x for x in (article.get("language"), article.get("sourcecountry")) if x),
             f"{when:%Y-%m-%d %H:%M} UTC" if when else ""]
    return {"title": _LOOSE.sub("", " ".join((article.get("title") or "").split())), "url": article["url"],
            "snippet": " · ".join(f for f in facts if f)}


async def search(http, query, lang, region, n, params=None):
    q = {"query": query, "mode": "artlist", "format": "json", "maxrecords": min(n, LIMIT), "sort": "hybridrel"}
    since = (params or {}).get("time")
    if since in TIMESPAN:
        q["timespan"] = TIMESPAN[since]
    resp = await http.request(NAME, "GET", API, lang=lang, document=False, check=False, params=q)
    net.classify(resp, query, markers=False)
    if not resp.text.lstrip().startswith("{") and "text/html" in (resp.headers.get("content-type") or ""):
        # a wall first, then gdelt's own words about the query
        net.classify(resp, query)
        raise QueryError(f"gdelt: {plain(resp.text)[:300] or 'an html answer without words'}")
    data = decode_json(resp, query)
    if not data:
        return []
    with answer_shape():
        return hits_of(NAME, data["articles"], to_hit)
