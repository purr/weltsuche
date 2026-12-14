"""the pirate bay through apibay, the json api its own pages call (no key):
name, size, seeders, leechers, upload date. a search with nothing answers
one entry with id "0", named "No results returned" (2026-12-04)."""

from .common import answer_shape, api_json, epoch_date, hits_of, torrent_hit

NAME = "apibay"
HOME = "https://thepiratebay.org/"
API = "https://apibay.org/q.php"


def _int(value):
    return int(value) if str(value).isdigit() else None


def to_hit(t):
    # the "no results" entry: id "0" (or 0) and an infohash of zeros
    if str(t.get("id")) == "0" or set(str(t.get("info_hash") or "")) <= {"0"}:
        return None
    return torrent_hit(t.get("name") or "", t.get("info_hash"), _int(t.get("size")), _int(t.get("seeders")),
                       _int(t.get("leechers")), epoch_date(_int(t.get("added"))),
                       f"{HOME}description.php?id={t['id']}" if str(t.get("id", "")).isdigit() else "")


def parse(data):
    with answer_shape():
        hits = hits_of(NAME, data, to_hit) if data else []
        return hits


async def search(http, query, lang, region, n, params=None):
    return parse(await api_json(http, NAME, API, query, params={"q": query, "cat": "0"}, expect=list))[:n]
