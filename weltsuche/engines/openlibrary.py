"""books through open library's search api (no login): title, authors, the
year of the first edition, the number of editions, whether the internet
archive lends or shows a scan, and an isbn. `lang` prefers editions in that
language. open library asks for at most one request a second from a client
that does not name itself; ENGINE_GAP_S keeps well under it."""

from .common import answer_shape, api_json, hits_of

NAME = "openlibrary"
HOME = "https://openlibrary.org/"
API = "https://openlibrary.org/search.json"
FIELDS = "key,title,subtitle,author_name,first_publish_year,edition_count,ebook_access,ia,isbn"

# open library's ebook_access values, as a reader understands them
ACCESS = {"public": "full text on archive.org", "borrowable": "borrowable on archive.org",
          "printdisabled": "scan for print-disabled readers"}


def hit(doc):
    if not doc.get("key"):
        return None
    title = " ".join(t for t in (doc.get("title"), doc.get("subtitle")) if t)
    authors = doc.get("author_name") or []
    editions = doc.get("edition_count")
    ia = doc.get("ia") or []
    access = ACCESS.get(doc.get("ebook_access") or "")
    facts = [", ".join(authors[:3]) + (" et al." if len(authors) > 3 else ""),
             str(doc["first_publish_year"]) if doc.get("first_publish_year") else "",
             f"{editions} editions" if isinstance(editions, int) and editions > 1 else "",
             f"{access}: https://archive.org/details/{ia[0]}" if access and ia else access or "",
             f"isbn {doc['isbn'][0]}" if doc.get("isbn") else ""]
    return {"title": title, "url": f"https://openlibrary.org{doc.get('key') or ''}",
            "snippet": " · ".join(f for f in facts if f)}


async def search(http, query, lang, region, n):
    data = await api_json(http, NAME, API, query, lang=lang,
                          params={"q": query, "limit": n, "fields": FIELDS, "lang": lang})
    with answer_shape():
        # read strictly: an empty answer has its docs list too (seen 2026-11-28), so
        # one without it is drift, not "no results"
        return hits_of(NAME, data["docs"], hit)
