"""wikimedia commons through its mediawiki api (no login): freely licensed
photos, drawings and maps, each with its licence, author and description. a
hit is the file's page on commons; the snippet carries the image's address,
its size, licence, author and description, in the search's language where
the file page has one. only images are searched (filetype:bitmap|drawing,
as searxng's wikicommons engine does): commons' pdfs, videos and sounds are
left out. checked live 2026-11-28."""

from .common import ParseError, answer_shape, api_json, hits_of, mediawiki_error, plain

NAME = "wikicommons"
HOME = "https://commons.wikimedia.org/"
API = "https://commons.wikimedia.org/w/api.php"
# the most pages one search gives (1 to 500, the api's help for list=search, 2026-11-28)
LIMIT = 500
# the extmetadata fields the snippet reads; the rest of a file's metadata
# (categories, gps, credit lines) was 80 % of the answer (2026-11-28)
META = "ObjectName|ImageDescription|Artist|LicenseShortName"

# the search reads the whole file page (captions, categories, wikitext),
# which a hit shows only in part
HIDDEN_MATCHES = True


def to_hit(page):
    info = page["imageinfo"][0]
    meta = info.get("extmetadata") or {}

    def value(key):
        return plain(str((meta.get(key) or {}).get("value") or ""))

    # the file's address carries utm_ tracking parameters since 2026-11 (seen
    # 2026-11-28); the file opens without them
    image = (info.get("url") or "").split("?utm_", 1)[0]
    width, height = info.get("width"), info.get("height")
    description = value("ImageDescription")
    facts = [f"image {image}" if image else "",
             f"{width}x{height}" if isinstance(width, int) and isinstance(height, int) else "",
             value("LicenseShortName"), f"by {value('Artist')}" if value("Artist") else "",
             description if len(description) <= 200 else description[:200].rsplit(" ", 1)[0] + " …"]
    title = value("ObjectName") or page["title"].removeprefix("File:").rsplit(".", 1)[0]
    return {"title": title, "url": info.get("descriptionurl") or "", "snippet": " · ".join(f for f in facts if f)}


async def search(http, query, lang, region, n):
    data = await api_json(http, NAME, API, query, lang=lang, params={
        "action": "query", "format": "json", "formatversion": 2, "generator": "search",
        "gsrsearch": f"filetype:bitmap|drawing {query}", "gsrnamespace": 6, "gsrlimit": min(n, LIMIT),
        "prop": "imageinfo", "iiprop": "url|size|extmetadata", "iiextmetadatafilter": META,
        "iiextmetadatalanguage": lang})
    if "error" in data:
        raise mediawiki_error("commons", data["error"])
    if "query" not in data:
        # a search without a match is answered {"batchcomplete": true} alone (seen 2026-11-28)
        if "batchcomplete" in data:
            return []
        raise ParseError("an answer without its query part, and not the one of a search without matches")

    def rank(page):
        # the search's rank; an entry without one goes last, where hits_of
        # judges it, instead of failing the sort and with it the whole answer
        index = page.get("index") if isinstance(page, dict) else None
        return index if isinstance(index, int) else LIMIT + 1

    with answer_shape():
        pages = sorted(data["query"]["pages"], key=rank)
    return hits_of(NAME, pages, to_hit)
