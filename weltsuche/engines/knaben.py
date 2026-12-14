"""knaben, an index that gathers what the public torrent trackers list (the
pirate bay, nyaa, 1337x and others), through its json api (no key): name,
size, seeders, leechers, date and the tracker it came from. hide_unsafe
leaves out what knaben marks as malware."""

from .common import answer_shape, api_json, hits_of, iso_day, torrent_hit

NAME = "knaben"
HOME = "https://knaben.org/"
API = "https://api.knaben.org/v1"


def to_hit(t):
    origin = t.get("tracker") or t.get("cachedOrigin") or ""
    return torrent_hit(t.get("title") or "", t.get("hash"), t.get("bytes"), t.get("seeders"), t.get("peers"),
                       iso_day(t.get("date")), f"listed on {origin}" if origin else "")


def parse(data):
    with answer_shape():
        hits = data.get("hits") or []
        return hits_of(NAME, hits, to_hit) if hits else []


async def search(http, query, lang, region, n, params=None):
    body = {"search_type": "100%", "search_field": "title", "query": query, "size": max(n, 20), "hide_unsafe": True,
            "order_by": "seeders", "order_direction": "desc"}
    return parse(await api_json(http, NAME, API, query, method="POST", json_body=body))[:n]
