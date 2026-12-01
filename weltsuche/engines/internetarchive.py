"""the internet archive's texts through its advanced search (no login):
scanned books, magazines, newspapers, papers and manuscripts, found by their
catalogue record (title, creator, subjects, description), each hit with its
creators, year, language and the start of its description. a query that
names a mediatype of its own (mediatype:audio, movies, software) searches
that one instead of texts. the full text of the scans is searched by the
openlibrary_inside engine.

archive.org's lucene syntax passes through (title:(...), creator:, AND, OR,
"a phrase"); a query it cannot parse, such as one with an unbalanced quote,
is answered at http 200 with an error ("a structure was opened but not
closed", 2026-11-28)."""

import re
import unicodedata

from .common import QueryError, answer_shape, api_json, hits_of, plain

NAME = "internetarchive"
HOME = "https://archive.org/"
API = "https://archive.org/advancedsearch.php"
FIELDS = ["identifier", "title", "creator", "year", "language", "mediatype", "description"]

# it matches subjects and the whole description, which a hit shows only the start of
HIDDEN_MATCHES = True

_MEDIATYPE = re.compile(r"\bmediatype\s*:", re.I)


def _values(value):
    """a metadata field, which archive.org gives as a string (a year as a
    number) or, when an item has several values, as a list of them. composed
    (nfc): catalogue records came with decomposed letters, "fu\\u0308r" for
    "für" (2026-11-28)."""
    values = value if isinstance(value, list) else [] if value is None else [value]
    if not all(isinstance(v, (str, int)) for v in values):
        raise TypeError(f"a metadata field holds a {type(value).__name__} of another kind than strings")
    return [unicodedata.normalize("NFC", str(v)) for v in values]


def to_hit(doc):
    ident = doc["identifier"]
    if not isinstance(ident, str):
        raise TypeError(f"an identifier is a {type(ident).__name__}, not a string")
    creators = _values(doc.get("creator"))
    # a record's description is often several notes: its extent, then its contents
    description = plain("; ".join(_values(doc.get("description"))))
    kind = " ".join(_values(doc.get("mediatype")))
    # creators joined by semicolons: a catalogued name holds commas ("Mann, Thomas, 1875-1955")
    facts = ["; ".join(creators[:3]) + (" et al." if len(creators) > 3 else ""), " ".join(_values(doc.get("year"))),
             ", ".join(_values(doc.get("language"))), kind if kind != "texts" else "",
             description if len(description) <= 200 else description[:200].rsplit(" ", 1)[0] + " …"]
    return {"title": " ".join(_values(doc.get("title"))[:1]) or ident, "url": f"https://archive.org/details/{ident}",
            "snippet": " · ".join(f for f in facts if f)}


async def search(http, query, lang, region, n):
    q = query if _MEDIATYPE.search(query) else f"({query}) AND mediatype:texts"
    data = await api_json(http, NAME, API, query, lang=lang,
                          params={"q": q, "fl[]": FIELDS, "rows": n, "output": "json"})
    if "error" in data:
        raise QueryError(f"archive.org could not run the query: {data['error']}")
    with answer_shape():
        # read strictly: an empty answer has its docs list too (seen
        # 2026-11-28), so one without it is drift, not "no results"
        return hits_of(NAME, data["response"]["docs"], to_hit)
