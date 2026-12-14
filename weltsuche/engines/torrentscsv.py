"""torrents-csv, an open database of torrents with their swarm counts,
through its json api (no key): name, size, seeders, leechers, the date it
was first seen."""

from .common import answer_shape, api_json, epoch_date, hits_of, torrent_hit

NAME = "torrentscsv"
HOME = "https://torrents-csv.com/"
API = "https://torrents-csv.com/service/search"


def to_hit(t):
    return torrent_hit(t.get("name") or "", t.get("infohash"), t.get("size_bytes"), t.get("seeders"), t.get("leechers"),
                       epoch_date(t.get("created_unix")))


def parse(data):
    with answer_shape():
        torrents = data.get("torrents") or []
        return hits_of(NAME, torrents, to_hit) if torrents else []


async def search(http, query, lang, region, n, params=None):
    return parse(await api_json(http, NAME, API, query, params={"q": query, "size": max(n, 20)}))[:n]
