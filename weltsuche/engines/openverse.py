"""openly licensed images through openverse's api (no login): flickr,
wikimedia commons, museums and other open collections, each image with its
licence (cc by, by-sa, cc0, the public domain mark ...), its creator and the
page it is on. a hit is that page; the snippet carries the image's address,
its size, licence, creator and source.

anonymous clients get pages of at most 20 (a page_size of 50 was answered
http 401, "page_size may not exceed 20 for anonymous requests") and 100
requests a minute, 1,000 a day (its rate limit headers, 2026-11-28). the
api is often slow or down: it answered http 504 with a retry-after of 120 s
twice (sweep 4, 2026-11-24), and searxng's engine notes poor availability
(2026-09); a 5xx rests it for as long as its retry-after asks."""

from .common import answer_shape, api_json, hits_of, safe_value

NAME = "openverse"
HOME = "https://openverse.org/"
API = "https://api.openverse.org/v1/images/"
PAGE = 20

# the api matches tags and descriptions, which a hit does not show
HIDDEN_MATCHES = True
# openverse leaves out what it marks sensitive unless `mature` asks for it
# (its api schema, 2026-11-28): "off" asks for it, the other levels are its default
SAFE = {"off": "true"}

# the licences whose code is no cc licence's abbreviation
_LICENCE = {"cc0": "CC0", "pdm": "public domain mark"}


def licence(item):
    """an image's licence as people name it: CC BY-SA 2.0, CC0 1.0."""
    code = item.get("license") or ""
    name = _LICENCE.get(code) or (f"CC {code.upper()}" if code else "")
    return " ".join(x for x in (name, item.get("license_version") or "") if x)


def to_hit(item):
    width, height = item.get("width"), item.get("height")
    facts = [f"image {item['url']}" if item.get("url") else "",
             f"{width}x{height}" if isinstance(width, int) and isinstance(height, int) else "",
             licence(item), f"by {item['creator']}" if item.get("creator") else "", item.get("source") or ""]
    return {"title": item.get("title") or "", "url": item.get("foreign_landing_url") or "",
            "snippet": " · ".join(f for f in facts if f)}


async def search(http, query, lang, region, n, params=None):
    q = {"q": query, "page_size": min(n, PAGE)}
    if safe_value(SAFE, params):
        q["mature"] = safe_value(SAFE, params)
    data = await api_json(http, NAME, API, query, lang=lang, params=q)
    with answer_shape():
        # read strictly: an empty answer has its results list too (seen
        # 2026-11-28), so one without it is drift, not "no results"
        return hits_of(NAME, data["results"], to_hit)
