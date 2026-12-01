"""passages inside the scanned books open library lists, through its
full-text search (search/inside.json, no login): a quote or a sentence finds
the books that hold it, each hit with the passages around it, the authors,
the year and whether archive.org lets anyone read the scan. open library
searches a query of two words or more as one phrase; when the phrase is in
no book, it answers with the books that hold all of its words anywhere, and
those are left out: for "maschinelles Lernen Medizin" they were five of
twelve hits of a books search, none of them on machine learning
(2026-11-28).

the index has no page numbers (open library's own code: "the FTS index has
no page knowledge", 2026-11-28), so a hit opens the scan on archive.org with
its search for the phrase, which shows the pages, as open library's own
results do. an empty answer took 15 s, a phrase found in 5,059 books 12 s
and one in 8 books 1.3 s (2026-11-28); facets=false leaves out the counts by
year, author and subject, which nothing here reads. it shares open library's
limit of one request a second with the openlibrary engine and rests with
it."""

import re
from urllib.parse import quote

from .common import answer_shape, api_json, hits_of
from .openlibrary import ACCESS

NAME = "openlibrary_inside"
HOME = "https://openlibrary.org/search/inside"
API = "https://openlibrary.org/search/inside.json"
BREAKER = "openlibrary"
# the most one answer holds (limit le=100 in open library's api definition)
LIMIT = 100

# a scan's availability status as the openlibrary engine's ebook_access
# names it: "private" scans are lent to print-disabled readers only (their
# is_printdisabled, not is_lendable, 2026-11-28)
_ACCESS_OF = {"open": "public", "borrow_available": "borrowable", "borrow_unavailable": "borrowable",
              "private": "printdisabled"}
# the marks around the matched words in a passage: {{{like this}}}
_MARKS = re.compile(r"\{\{\{|\}\}\}")


def _values(values):
    """a field of the full-text index, whose fields are lists; [] for an
    absent one."""
    if values is None:
        return []
    if not isinstance(values, list):
        raise TypeError(f"a field of the index is a {type(values).__name__}, not a list")
    return values


def _first(values):
    return (_values(values) or [""])[0]


def reader_query(query):
    """what the search ran, for the scan's own search: the query as one
    phrase, as open library quotes it, unless it holds quotes of its own or
    is one word."""
    q = " ".join(query.split())
    return q if '"' in q or len(q.split()) < 2 else f'"{q}"'


def to_hit(hit, query):
    fields = hit["fields"]
    ocaid = _first(fields["identifier"])
    if not ocaid:
        return None
    edition = hit.get("edition") or {}
    # "n/a" is archive.org's creator of a scan nobody catalogued (2026-11-28)
    authors = ([a["name"] for a in edition.get("authors") or [] if a.get("name")]
               or [c for c in _values(fields.get("meta_creator")) if c.lower() != "n/a"])
    year = _first(fields.get("meta_year"))
    access = ACCESS.get(_ACCESS_OF.get((hit.get("availability") or {}).get("status") or "", ""))
    passages = [" ".join(_MARKS.sub("", text).split()) for text in (hit.get("highlight") or {}).get("text") or []]
    facts = [", ".join(authors[:3]) + (" et al." if len(authors) > 3 else ""), str(year) if year else "",
             access or "", " … ".join(passages[:2])]
    return {"title": edition.get("title") or _first(fields.get("meta_title")) or ocaid,
            "url": f"https://archive.org/details/{ocaid}?q={quote(reader_query(query))}",
            "snippet": " · ".join(f for f in facts if f)}


async def search(http, query, lang, region, n):
    data = await api_json(http, NAME, API, query, lang=lang,
                          params={"q": query, "limit": min(n, LIMIT), "facets": "false"})
    with answer_shape():
        # read strictly: an empty answer has its hits list too (seen
        # 2026-11-28), so one without it is drift, not "no results"
        found = data["hits"]["hits"]
        if data.get("all_words_fallback") is True:
            return []
        return hits_of(NAME, found, lambda hit: to_hit(hit, query))
