"""marginalia search, an independent index of the small, text-heavy web:
personal sites, blogs, forums, old pages that the big indexes bury. good for
obscure topics; weak on commercial and fresh pages.

asked through its public api (api2.marginalia-search.com, documented at
about.marginalia-search.com/article/api, read 2026-11-30) with the shared
key "public" it names for such use, which "often hits a rate limit". its
site answered this client with a "wait a moment" page whose proceed link led
to another one (probe of 2026-11-30, waited 3.3 s as its script does), and
the page's help links were read as two hits, a decoy each time: 1% useful
answers from 2026-11-27 to 11-30.

the shared key answered "QPM Limit Exceeded" (http 429) to two probes a
few minutes apart on 2026-11-30: everyone's queries per minute count on it.
a key of one's own is free for non-commercial use on request by email (api
page): MARGINALIA_API_KEY in config.py. on the shared key it stays in no
engine set (LEFT_OUT); with a key of one's own, name it in a set."""

from .. import net
from .common import answer_shape, api_json, hits_of

NAME = "marginalia"
HOME = "https://marginalia-search.com/"
URL = "https://api2.marginalia-search.com/search"

LEFT_OUT = ("in no engine set on the shared api key \"public\": it answered http 429 \"QPM Limit Exceeded\" "
            "(2026-11-30); a free key of your own (contact@marginalia-search.com) goes in MARGINALIA_API_KEY")


def to_hit(result):
    return {"title": result.get("title") or "", "url": result["url"], "snippet": result.get("description") or ""}


async def search(http, query, lang, region, n):
    try:
        data = await api_json(http, NAME, URL, query, lang=lang, params={"query": query, "count": n},
                              headers={"API-Key": http.config.MARGINALIA_API_KEY})
    except net.Unavailable as e:
        # its older api answered 503 when the shared key was over its limit
        # (api page, read 2026-11-30): a rate limit, which paces the engine
        if "http 503" not in str(e):
            raise
        raise net.RateLimited(f"marginalia's api key is over its limit ({e})", e.retry_after) from e
    with answer_shape():
        # read strictly: an answer without its results list is drift, not "no results"
        return hits_of(NAME, data["results"], to_hit)
