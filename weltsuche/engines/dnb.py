"""the catalogue of the german national library through its sru interface
(no login or registration, its documentation, 2026-11-28): books, journals
and online publications in german and from germany since 1913, the
catalogue for de, at and ch. a hit is the record's permanent address
(d-nb.info/<idn>); the snippet carries the creators, publisher, year,
language, extent, an isbn and, for an online publication such as a
dissertation, the address of its copy (the library's own, a pdf, came back
for d-nb.info/<idn>/34, 2026-11-28). records come newest first: the
announced editions of 2027 led (2026-11-28).

plain words go as cql's `woe all "<words>"`, every word in the index of all
words: the bare words "thomas mann zauberberg" found no record, `woe all`
750 (2026-11-28). a query in the catalogue's own cql (tit=, jhr=, sw=, and,
or) is sent as it is; one it cannot parse is answered with a diagnostic at
http 200."""

import re
from xml.etree import ElementTree

from .. import net
from .common import ParseError, QueryError, hits_of

NAME = "dnb"
HOME = "https://www.dnb.de/"
API = "https://services.dnb.de/sru/dnb"
RECORD = "https://d-nb.info/{idn}"
# the most records one answer holds (maximumRecords 0 to 100, its documentation)
LIMIT = 100

# `woe` matches subject headings and keywords that dublin core does not carry
HIDDEN_MATCHES = True

_SRW = "{http://www.loc.gov/zing/srw/}"
_DIAG = "{http://www.loc.gov/zing/srw/diagnostic/}"
_OAI_DC = "{http://www.openarchives.org/OAI/2.0/oai_dc/}dc"
_DC = "{http://purl.org/dc/elements/1.1/}"
_TYPE = "{http://www.w3.org/2001/XMLSchema-instance}type"
# an index and a relation: tit=faust, jhr>2020
_OWN_SYNTAX = re.compile(r"\b[a-z]+\s*[=<>]", re.I)


def cql(query):
    """the query as the catalogue's cql: its own cql as it is, plain words as
    one term of the index of all words, their backslashes and quotes escaped."""
    if _OWN_SYNTAX.search(query):
        return query
    words = " ".join(query.split()).replace("\\", "\\\\").replace('"', '\\"')
    return f'woe all "{words}"'


def to_hit(record):
    dc = record.find(f"{_SRW}recordData/{_OAI_DC}")

    def texts(tag):
        return [" ".join(e.text.split()) for e in dc.findall(f"{_DC}{tag}") if e.text and e.text.strip()]

    ids = {}
    for e in dc.findall(f"{_DC}identifier"):
        if e.text and e.text.strip():
            ids.setdefault(e.get(_TYPE, ""), []).append(e.text.strip())
    idn = (ids.get("dnb:IDN") or [""])[0]
    if not idn:
        return None
    # an author's role is said of nearly every creator; the others (editor,
    # translator, supervisor) stay
    title, creators = (texts("title") or [""])[0], [c.removesuffix(" [Verfasser]") for c in texts("creator")]
    # the title ends in its statement of responsibility (" / Thomas Mann"),
    # which the creators say again
    if creators:
        title = title.split(" / ", 1)[0]
    # an isbn's text runs on with its price: "978-3-328-11545-8 : EUR 18.00 (DE)"
    isbn = (ids.get("tel:ISBN") or [""])[0].split(" ", 1)[0]
    online = next((u for u in ids.get("tel:URL") or [] if "nbn-resolving" not in u), "")
    facts = ["; ".join(creators[:3]) + (" et al." if len(creators) > 3 else ""), *texts("publisher")[:1],
             *texts("date")[:1], *texts("language")[:1], *texts("format")[:1], *texts("type")[:1],
             *texts("description")[:1], f"isbn {isbn}" if isbn else "",
             f"online: {online}" + "".join(f" ({r})" for r in texts("rights")[:1]) if online else ""]
    return {"title": title or idn, "url": RECORD.format(idn=idn), "snippet": " · ".join(f for f in facts if f)}


def parse(xml):
    try:
        root = ElementTree.fromstring(xml)
    except ElementTree.ParseError as e:
        raise ParseError(f"not an sru answer: {e}") from e
    diagnostic = root.find(f"{_SRW}diagnostics/{_DIAG}diagnostic")
    if diagnostic is not None:
        said = [diagnostic.findtext(f"{_DIAG}{tag}", "").strip() for tag in ("details", "message")]
        raise QueryError(f"dnb: {': '.join(s for s in said if s) or 'a diagnostic without words'}")
    # read strictly: an empty answer has its records element too (seen
    # 2026-11-28), so one without it is drift, not "no results"
    records = root.find(f"{_SRW}records")
    if root.tag != f"{_SRW}searchRetrieveResponse" or records is None:
        raise ParseError(f"an answer without sru records (root {root.tag[:80]})")
    return hits_of(NAME, records.findall(f"{_SRW}record"), to_hit)


async def search(http, query, lang, region, n):
    resp = await http.get(NAME, API, lang=lang, document=False, check=False,
                          params={"version": "1.1", "operation": "searchRetrieve", "query": cql(query),
                                  "recordSchema": "oai_dc", "maximumRecords": min(n, LIMIT)})
    net.classify(resp, query, markers=False)
    return parse(resp.text)
