"""scielo, the open-access library of latin american, spanish, portuguese
and south african journals, through crossref's works api limited to the
crossref members scielo deposits its dois under (json, no key): 530
fapunifesp (scielo) for brazil, scielo public health and scielo books and
preprints, 2516 for chile, 2868 for spain. a hit is crossref's record of the
article, read as the crossref engine reads it, and links its doi.

search.scielo.org, the portal this engine read first (its rss output),
answered every request with bunny shield's proof-of-work challenge page
(http 403, cdn-challenge: true) from 2026-10-30 (github bdcdo/raspe#53) and
here on 2026-11-30, under every browser profile and output format.
articlemeta.scielo.org answers but has no text search. the collections that
register their dois elsewhere (mexico, colombia, argentina, cuba, venezuela
...) are not in these members, so their articles are not found here; openalex
and crossref in the same `science` rows still find them."""

import logging

from . import crossref
from .common import answer_shape, api_json, hits_of, query_tokens

log = logging.getLogger("weltsuche.engines.scielo")

NAME = "scielo"
HOME = "https://scielo.org/"

# scielo's crossref members (api.crossref.org/members?query=scielo, read
# 2026-11-30); a filter named more than once matches any of its values
MEMBERS = (530, 2516, 2868)


async def search(http, query, lang, region, n):
    args = {"query": query, "rows": n * crossref.ROWS_PER_HIT, "select": crossref._FIELDS,
            "filter": ",".join(f"member:{m}" for m in MEMBERS)}
    # crossref's public pool allows one request at a time (see crossref.py),
    # so this engine queues with the crossref engine
    data = await api_json(http, NAME, crossref.API, query, params=args, bucket=crossref.NAME)
    tokens = query_tokens(query)
    with answer_shape():
        items = data["message"]["items"]
        hits = hits_of(NAME, items, lambda item: crossref.to_hit(item) if crossref.on_topic(tokens, item) else None)
    if len(hits) < len(items):
        log.info("scielo: %d of %d rows left out, parts of a work or off the topic of %r",
                 len(items) - len(hits), len(items), query)
    return hits[:n]
