"""bitsearch, a torrent index fed by the dht, through its json api (no
key): name, size, seeders, leechers, the date it was indexed."""

from .common import ParseError, answer_shape, api_json, hits_of, iso_day, torrent_hit

NAME = "bitsearch"
HOME = "https://bitsearch.eu/"
API = "https://bitsearch.eu/api/v1/search"


def to_hit(t):
    page = f"{HOME}torrent/{t['id']}" if isinstance(t.get("id"), str) and t["id"].isalnum() else ""
    return torrent_hit(t.get("title") or "", t.get("infohash"), t.get("size"), t.get("seeders"), t.get("leechers"),
                       iso_day(t.get("createdAt")), page)


def parse(data):
    with answer_shape():
        if data.get("success") is not True:
            raise ParseError(f"bitsearch: success {data.get('success')!r}")
        results = data.get("results") or []
        return hits_of(NAME, results, to_hit) if results else []


async def search(http, query, lang, region, n, params=None):
    return parse(await api_json(http, NAME, API, query, params={"q": query}))[:n]
