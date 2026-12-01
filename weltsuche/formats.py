"""pure readers for what fetch hands the model besides article text: a page's
link words, a sitemap, a feed, the data a javascript-built page embeds, gzip
files, file names from Content-Disposition, and documents (docx, xlsx,
pptx, xlsb, odt, ods, odp, epub, csv; doc, xls, ppt and hwp in their ole2
containers; hwpx, rtf, eml, mht, ipynb, xps; pages, numbers and keynote; a
djvu file's text layer, or ocr of its pages' masks). no network and no disk
of their own: input in, text or data out (ocr.py may download a recognizer
it lacks, as for any picture).

every input comes from a page the model picked, so every reader is bounded.
xml goes through ElementTree's expat, which caps entity expansion (billion
laughs, expat >= 2.4; 8 mb of expansion take about 1.4 s before it stops)
and resolves no external entity; it is parsed as it streams (_pull), so a
reader stops at its limit instead of building the whole tree, and a stream
stops at XML_MAX_ELEMENTS and XML_MAX_DEPTH. office files are zip archives,
opened only under the caps in _open_zip. the html readers (link_words,
structured) are linear in their input, which fetch caps (FETCH_MAX_BYTES).
"""

import codecs
import csv
import email
import email.policy
import io
import json
import math
import posixpath
import re
import struct
import zipfile
import zlib
from array import array
from collections import Counter
from collections.abc import Iterator
from datetime import datetime, timedelta
from decimal import ROUND_HALF_UP, Context, Decimal, InvalidOperation
from email.message import Message
from email.utils import collapse_rfc2231_value, parsedate_to_datetime
from itertools import chain
from time import monotonic
from typing import NamedTuple, cast
from urllib.parse import unquote, urljoin, urlsplit
from xml.etree import ElementTree

from selectolax.lexbor import LexborHTMLParser

from . import ocr
from .text import decode_html, visible_text

# sitemaps.org caps one sitemap at 50 mib uncompressed; feeds get the same
XML_MAX_CHARS = 52_428_800
# elements one xml stream may start: about 85 bytes each when all are held
# (measured, python 3.12), so 85 mb at worst; the readers free what they are
# done with, so most streams hold a few hundred
XML_MAX_ELEMENTS = 1_000_000
# the readers walk a record's subtree recursively; python's limit is 1000
XML_MAX_DEPTH = 256
# bytes a stream may run without one start or end tag: the length of one
# text node or tag. expat and the tree builder hold all of it until the node
# ends, and an 800 mib text node packed into a 4.9 mb docx (inside the ratio
# and the total cap) peaked at 2.4 gb before the text cap could apply
# (review 2026-11-25)
XML_MAX_NODE = 16 << 20
_CHUNK = 65_536

# a feed summary is cut to this many characters
FEED_TEXT_CHARS = 300
# the html of one feed summary read before its tags are stripped
_SNIPPET_CHARS = 20_000

# the text an office document gives at most (the 2026-10-31 copy kept this
# in fetch.py)
DOCUMENT_MAX_CHARS = 4_000_000
# a reader that runs a clock (djvu, iwork's tables) is done within this
# time, under the 40 s at which fetch kills its extraction worker and loses
# the text read (fetch.EXTRACT_DEADLINE_S), or by the caller's deadline when
# that comes first
DOCUMENT_DEADLINE_S = 30
# the notes of one iwork or djvu document, and the names one note lists: a
# hostile file had a note for each of thousands of tables (review
# 2026-11-29); a name in a note is cut to NOTE_NAME_CHARS, as a file names
# its tables and includes as long as it likes
NOTES_MAX = 20
NOTE_NAME_CHARS = 80

# zip caps, checked before any member is unpacked (_open_zip). an office
# file has tens of members, an epub a few thousand at most
ZIP_MAX_MEMBERS = 10_000
# zipfile reads the central directory whole before members can be counted
ZIP_MAX_DIRECTORY = 8 << 20
ZIP_MAX_UNZIPPED = 1 << 30
# deflate packs at most about 1032:1; real office xml packs 10 to 100 times,
# a zip bomb close to the maximum. a member under 1 mib is harmless at any
# ratio
ZIP_MAX_RATIO = 250
ZIP_RATIO_FROM = 1 << 20
# a member read whole rather than streamed (an epub chapter), and the side
# parts of a docx (notes, comments, headers, footers) together
PART_MAX_BYTES = 16 << 20
# the xml elements of a deck's slides and notes pages together (_pptx).
# parsing takes about 5.5 µs per element (9 million in 50 s, review
# 2026-10-31), so this is some 11 s; a plain title slide holds about 50
DECK_MAX_ELEMENTS = 2 * XML_MAX_ELEMENTS
# the same for a workbook's sheets: empty cells fill no text room, and 20
# sheets of 1 mib (too small for the ratio cap) packed into 26 kb took 11 s,
# so the zip caps' 1 gib would take ten minutes (measured 2026-11-24)
BOOK_MAX_ELEMENTS = 2 * XML_MAX_ELEMENTS
# the chapters of an epub together: empty paragraphs fill no text room and
# took 0.5 s per mib through visible_text (measured 2026-11-24)
EPUB_MAX_BYTES = 2 * PART_MAX_BYTES
# a sheet has no row cap: its rows are kept up to the document's max_chars
# (_Rows), and a model reads on with fetch's offset. the rows are held until
# the sheet's table is written. measured 2026-10-31 at 4 million characters,
# 64 columns: 33 mb peak and 8.5 s for ten-digit cells, 39 mb and 10.6 s for
# one-digit cells, which meet XML_MAX_ELEMENTS first
SHEET_MAX_COLS = 64
CELL_CHARS = 300
CSV_MAX_BYTES = 8 << 20
# room the zip end record and its comment take at most (zipfile's own
# search), the 20-byte zip64 locator before it and the 56-byte zip64 end
# record before that, whose directory size zip_directory_size reads
_EOCD_SEARCH = 22 + 65_535 + 20 + 56


class DocumentError(ValueError):
    """an office document that is not read: broken, encrypted, or past a cap
    (the message names which)."""


class _Cut(Exception):
    """an xml stream stopped at a cap; what was read before it is real."""


class _Full(Exception):
    """a document's text reached max_chars."""


_MISS = object()


# -- xml streams -------------------------------------------------------------

def _local(tag):
    """a tag or attribute name without its namespace. the readers match local
    names, so iso-strict ooxml and any odf prefix read the same."""
    return tag.rpartition("}")[2]


def _attr(el, name):
    return next((v for k, v in el.attrib.items() if _local(k) == name), None)


def _child_text(el, name):
    for child in el:
        if _local(child.tag) == name:
            return (child.text or "").strip()
    return ""


def _chunks(text):
    for at in range(0, len(text), _CHUNK):
        yield text[at:at + _CHUNK]


def _xml_text(xml):
    # a byte order mark or a blank line before <?xml ...?> is an expat error
    # ("xml declaration not at start"); php-built feeds often carry one
    return xml[:XML_MAX_CHARS].lstrip("\ufeff \t\r\n")


def _pull(chunks):
    """(event, element, parents) for each start and end of an xml stream,
    `parents` being the open ancestors (empty for the root). parsed as the
    chunks come, so a reader that has what it needs stops there; a reader
    deletes the records it is done with (del parents[-1][:]) to keep memory
    flat. ParseError where the xml breaks, after the events before it; _Cut
    past XML_MAX_ELEMENTS, XML_MAX_DEPTH or XML_MAX_NODE."""
    parser = ElementTree.XMLPullParser(("start", "end"))
    parents, started, run = [], 0, 0
    # None marks the end: close() raises for a document that stops before
    # its root closes, which the 2026-10-31 copy read as whole (2026-11-24);
    # it held back no events in the cases tried
    for chunk in chain(chunks, (None,)):
        if chunk is None:
            parser.close()
        else:
            parser.feed(chunk)
            run += len(chunk)
        # only start and end were asked for, each (name, element); the stub's
        # read_events also lists the namespace events' shapes
        for event, el in cast(Iterator[tuple[str, ElementTree.Element]], parser.read_events()):
            run = 0
            if event == "start":
                started += 1
                if started > XML_MAX_ELEMENTS:
                    raise _Cut(f"more than {XML_MAX_ELEMENTS:,} xml elements")
                if len(parents) >= XML_MAX_DEPTH:
                    raise _Cut(f"xml nested deeper than {XML_MAX_DEPTH} levels")
                yield event, el, parents
                parents.append(el)
            else:
                parents.pop()
                yield event, el, parents
        if run > XML_MAX_NODE:
            raise _Cut(f"one xml node runs past {XML_MAX_NODE:,} bytes")


def _cut(text, limit):
    return text if len(text) <= limit else text[:limit - 1] + "…"


def _capped(notes, start):
    """the notes added since `start` cut to NOTES_MAX: the first ones and the
    last, which say where the reading stopped, with a count of those
    between."""
    if len(notes) - start > NOTES_MAX:
        half = NOTES_MAX // 2
        notes[start + half:len(notes) - half + 1] = [f"{len(notes) - start - NOTES_MAX + 1:,} more notes"]


def _lines(text):
    """each line's whitespace collapsed, blank lines dropped."""
    return "\n".join(" ".join(line.split()) for line in text.split("\n") if line.strip())


def page_runs(numbers):
    """page numbers as runs: "page 4", "pages 1-3, 7"."""
    runs = []
    for n in sorted(numbers):
        if runs and n == runs[-1][1] + 1:
            runs[-1][1] = n
        else:
            runs.append([n, n])
    text = ", ".join(f"{a}-{b}" if b > a else str(a) for a, b in runs)
    return f"page {text}" if len(numbers) == 1 else f"pages {text}"


# -- links -------------------------------------------------------------------

def link_words(html):
    """how often each word stands in the page's link texts: what fetch
    measures an extracted text against to tell menus and link lists from an
    article."""
    return Counter(w for a in LexborHTMLParser(html).css("a[href]") for w in a.text(deep=True, separator=" ").split())


# -- sitemaps and feeds ------------------------------------------------------

_SITEMAPS = ("urlset", "sitemapindex")


def sitemap(xml, limit=1000, stopped=None):
    """(kind, entries) of a sitemap: kind "urlset" (entries are pages) or
    "sitemapindex" (entries are sitemaps), entries the (url, lastmod) of
    each in document order, at most `limit`, lastmod as written or "". None
    when the document is no sitemap. one cut short (by a body cap, or
    broken) gives the entries before the break, and why it stopped goes
    into the list `stopped` when one is given. a gzipped sitemap is the
    caller's to unpack (gunzip)."""
    out, root = [], None
    try:
        for event, el, parents in _pull(_chunks(_xml_text(xml))):
            if not parents:
                if event == "start":
                    root = _local(el.tag)
                    if root not in _SITEMAPS:
                        return None
                continue
            if event == "end" and len(parents) == 1:
                loc = _child_text(el, "loc")
                if loc:
                    out.append((loc, _child_text(el, "lastmod")))
                    if len(out) >= limit:
                        break
                del parents[0][:]
    except (ElementTree.ParseError, _Cut) as e:
        # the entries read before the break are real; with no root element
        # read, the line below says none. the callers guessed why it stopped
        # from counts (review 2026-11-25): the reason is handed on
        _stopped(stopped, e)
    return (root, out) if root is not None else None


def _stopped(stopped, e):
    if stopped is not None:
        stopped.append(f"broken xml ({e})" if isinstance(e, ElementTree.ParseError) else f"cut: {e}")


# root element -> (depth of its items, their tag): rss 2.0 and 0.9x keep the
# items in <channel>, rss 1.0 (rdf) and atom right under the root
_FEEDS = {"rss": (2, "item"), "RDF": (1, "item"), "feed": (1, "entry")}
_DATES = ("published", "pubDate", "date", "issued", "updated", "modified")
_SUMMARIES = ("summary", "description", "content", "encoded")
_XML_BASE = "{http://www.w3.org/XML/1998/namespace}base"


def feed(xml, base_url="", limit=50, stopped=None):
    """the items of an rss 2.0, atom or rss 1.0 (rdf) feed, at most `limit`:
    {title, url, date, summary}, date in iso 8601 when it parses (else as
    written), summary without tags, at most FEED_TEXT_CHARS, a relative url
    resolved against the xml:base the feed or the item sets, then against
    `base_url`, the feed's own address. None when the document is no feed;
    one cut short gives the items before the break, and why it stopped goes
    into the list `stopped` as in sitemap."""
    items, depth, tag, base = [], 0, None, base_url
    try:
        for event, el, parents in _pull(_chunks(_xml_text(xml))):
            if not parents:
                if event == "start":
                    shape = _FEEDS.get(_local(el.tag))
                    if shape is None:
                        return None
                    depth, tag = shape
                    base = _join(base, el.get(_XML_BASE))
                continue
            if event == "start" and len(parents) < depth:
                # rss 2.0's <channel> may set an xml:base of its own
                base = _join(base, el.get(_XML_BASE))
                continue
            if event == "end" and len(parents) == depth:
                if _local(el.tag) == tag:
                    items.append(_feed_item(el, base))
                    if len(items) >= limit:
                        break
                del parents[-1][:]
    except (ElementTree.ParseError, _Cut) as e:
        _stopped(stopped, e)  # as in sitemap: the items before the break are real
    return items if tag is not None else None


def _join(base, ref):
    """`ref` resolved against `base`; `base` itself without a ref. feeds
    written by hand or by a cms often link items relatively ("/post/1"),
    which a model cannot fetch as they stand."""
    ref = (ref or "").strip()
    if not ref:
        return base
    try:
        return urljoin(base, ref)
    except ValueError:
        return ref  # a malformed address ("http://[x"): shown as the feed wrote it


def _feed_item(el, base=""):
    base = _join(base, el.get(_XML_BASE))
    first, url = {}, ""
    for child in el:
        name = _local(child.tag)
        if name != "link":
            first.setdefault(name, child)
        elif child.get("href") is None:
            url = url or (child.text or "").strip()  # rss: the url is the text
        elif not url and child.get("rel", "alternate") == "alternate":
            url = child.get("href").strip()  # atom: the alternate link, not self or enclosure
    if not url:
        # a guid or an atom id is the item's address only when it is a url
        for name in ("guid", "id"):
            node = first.get(name)
            if node is None:
                continue
            text = (node.text or "").strip()
            if text.startswith(("http://", "https://")) and node.get("isPermaLink") != "false":
                url = text
                break
    date = next((first[n] for n in _DATES if n in first), None)
    summary = next((first[n] for n in _SUMMARIES if n in first), None)
    return {"title": _plain(first.get("title")), "url": _join(base, url) if url else "",
            "date": _iso_date(date.text) if date is not None else "", "summary": _plain(summary)}


def _plain(node):
    """an element's text without tags, whitespace collapsed, cut. rss and
    atom carry html escaped as text; atom's type="xhtml" as child elements,
    whose text itertext reads."""
    if node is None:
        return ""
    parts, size = [], 0
    for piece in node.itertext():
        parts.append(piece)
        size += len(piece)
        if size > _SNIPPET_CHARS:
            break
    return _snippet("".join(parts))


def _snippet(text):
    """a feed's text without tags, whitespace collapsed, cut."""
    text = text[:_SNIPPET_CHARS]
    if "<" in text:
        text = visible_text(text)
    return _cut(" ".join(text.split()), FEED_TEXT_CHARS)


# a json feed names its version by this address (jsonfeed.org, 1 and 1.1)
JSON_FEED = "https://jsonfeed.org/version/"


def json_feed(data, base_url="", limit=50):
    """the items of a json feed, `data` parsed, in feed's shape (title, url,
    date, summary), at most `limit`, a relative url resolved against
    `base_url`; None when `data` is no json feed."""
    if not (isinstance(data, dict) and str(data.get("version", "")).startswith(JSON_FEED)
            and isinstance(data.get("items"), list)):
        return None
    out = []
    for item in data["items"]:
        if not isinstance(item, dict):
            continue
        url = item.get("url") or item.get("external_url")
        summary = next((v for k in ("summary", "content_text", "content_html") if isinstance(v := item.get(k), str) and v),
                       "")
        date = item.get("date_published") or item.get("date_modified")
        out.append({"title": _snippet(str(item.get("title") or "")),
                    "url": _join(base_url, url) if isinstance(url, str) and url else "",
                    "date": _iso_date(date) if isinstance(date, str) else "", "summary": _snippet(summary)})
        if len(out) >= limit:
            break
    return out


def _iso_date(text):
    text = (text or "").strip()
    try:
        return datetime.fromisoformat(text).isoformat()
    except ValueError:
        pass  # not iso 8601 (atom): rss's rfc 822 below
    try:
        return parsedate_to_datetime(text).isoformat()
    except (TypeError, ValueError, OverflowError):
        return text  # neither: the model reads the date as the feed wrote it


# -- data a page embeds ------------------------------------------------------

_OG_PREFIXES = ("og:", "article:", "product:")
_META_NAMES = ("description", "author", "keywords")
_SCRIPT_TYPES = ("", "text/javascript", "application/javascript", "module")
# window.__INITIAL_STATE__ = {...}; window.__APOLLO_STATE__, __PRELOADED_STATE__, __NUXT__
_STATE = re.compile(r"window\.(__[A-Za-z0-9_]+__)\s*=\s*")
_DECODER = json.JSONDecoder(strict=False)


def _dumps(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _loads(text):
    """json out of a page's script, or _MISS. a broken block (a trailing
    comma, a javascript value such as nuxt 2's function call or a
    JSON.parse("...") string) or one nested past the parser's recursion
    limit costs that block only, never the rest of the page's data."""
    try:
        return json.loads(text, strict=False)
    except (ValueError, RecursionError):
        return _MISS


def _within(part, limit):
    """(the first entries of a part, a list or an object, whose compact json
    fits in `limit` chars; how many were left out). entries stay whole, so
    the caller can shape them (jsonshape) instead of slicing json text."""
    entries = list(part.items()) if isinstance(part, dict) else list(part)
    kept, size = [], 2
    for entry in entries:
        try:
            cost = len(_dumps(entry)) + 1
        except (ValueError, RecursionError):
            break  # too deep to write back as json: this entry and the rest are left out
        if size + cost > limit:
            break
        kept.append(entry)
        size += cost
    return (dict(kept) if isinstance(part, dict) else kept), len(entries) - len(kept)


def structured(html, part_chars=20000, json_chars=None):
    """the data a page carries besides its text, the way into a page that
    javascript builds: {"jsonld": [...], "opengraph": {...}, "meta": {...},
    "embedded": {name: json}}. embedded holds <script type="application/json">
    blocks with an id (__NEXT_DATA__, __NUXT_DATA__ among them) and
    window.__NAME__ = assignments (__INITIAL_STATE__, __APOLLO_STATE__,
    __NUXT__) whose value is json. each part keeps its first entries that fit
    in part_chars of compact json ("cut" says what was left out); empty parts
    are left out. scripts past `json_chars` characters in all (None: no
    limit) are not parsed, and "skipped" says how many: a page's json costs
    up to 39 times its text in memory (review 2026-10-30)."""
    tree = LexborHTMLParser(html)
    jsonld, opengraph, meta, embedded = [], {}, {}, {}
    budget, skipped = json_chars, 0
    for node in tree.css("script"):
        kind = (node.attributes.get("type") or "").split(";")[0].strip().lower()
        if kind not in _SCRIPT_TYPES and kind not in ("application/ld+json", "application/json"):
            continue
        body = node.text(deep=True)
        if budget is not None:
            if len(body) > budget:
                skipped += 1
                continue
            budget -= len(body)
        if kind == "application/ld+json":
            data = _loads(body)
            if data is not _MISS:
                jsonld.extend(data if isinstance(data, list) else [data])
        elif kind == "application/json":
            name = node.attributes.get("id")
            if name and name not in embedded and (data := _loads(body)) is not _MISS:
                embedded[name] = data
        else:
            # a match before `end` sits inside json already read: parsing from
            # each one again made 720 kb of '"window.__A__=[", ' take 17 s
            # (2026-11-24)
            end = 0
            for m in _STATE.finditer(body):
                if m.start() < end or m.group(1) in embedded:
                    continue
                try:
                    embedded[m.group(1)], end = _DECODER.raw_decode(body, m.end())
                except json.JSONDecodeError as e:
                    end = e.pos  # a javascript value, not json: see _loads
                except (ValueError, RecursionError):
                    continue
    title = tree.css_first("title")
    if title is not None and title.text().strip():
        meta["title"] = " ".join(title.text().split())
    canonical = tree.css_first('link[rel="canonical"][href]')
    if canonical is not None:
        meta["canonical"] = canonical.attributes.get("href") or ""
    for node in tree.css("meta[content]"):
        key = (node.attributes.get("property") or node.attributes.get("name") or "").strip().lower()
        value = (node.attributes.get("content") or "").strip()
        if not key or not value:
            continue
        if key.startswith(_OG_PREFIXES):
            opengraph.setdefault(key, value)
        elif key in _META_NAMES or key.startswith("twitter:"):
            meta.setdefault(key, value)
    out, cut = {}, []
    for name, part in (("jsonld", jsonld), ("opengraph", opengraph), ("meta", meta), ("embedded", embedded)):
        if not part:
            continue
        kept, left = _within(part, part_chars)
        if kept:
            out[name] = kept
        if left:
            cut.append(f"{name}: {left} of {len(part)} entries left out, past {part_chars:,} characters of json")
    if cut:
        out["cut"] = cut
    if skipped:
        out["skipped"] = f"{skipped} scripts not read: past the {json_chars:,} characters of json read from one page"
    return out


# -- gzip and file names -----------------------------------------------------

# a gzip member's first bytes: its magic number and deflate, the only method
GZIP_MAGIC = b"\x1f\x8b\x08"


def gzip_start(head, size=4096):
    """the first `size` unpacked bytes of the gzip data `head` starts with;
    b"" when it does not unpack."""
    try:
        return zlib.decompressobj(31).decompress(head, size)
    except zlib.error:
        return b""


def gunzip(body, limit):
    """(the unpacked bytes of the gzip file `body` as a binary file, rewound;
    why they are incomplete, "" when whole). unpacked as they stream, so
    the work stops at `limit` bytes however far a small file unpacks
    (deflate packs up to about 1032:1). a file cut short gives what unpacked
    before its end; members after the first (a concatenated gzip) are read
    on, and trailing bytes that are no gzip are ignored as gzip(1) does."""
    body.seek(0)
    out, why, ended = io.BytesIO(), "", False
    # `after`: a member has ended and the next has not started
    unpack, after = zlib.decompressobj(31), False
    try:
        while not (why or ended) and (data := body.read(_CHUNK)):
            while data:
                if after and len(data) < 2:
                    # one byte of the next member's magic at a read boundary
                    # ended the 2026-10-31 copy's loop early (2026-11-24)
                    more = body.read(_CHUNK)
                    if more:
                        data += more
                        continue
                if after and data[:2] != GZIP_MAGIC[:2]:
                    ended = True  # bytes after the last member: padding, which gzip(1) ignores too
                    break
                after = False
                out.write(unpack.decompress(data, _CHUNK))
                if out.tell() > limit:
                    why = f"unpacked up to {limit:,} bytes, the most read from a gzip file"
                    break
                if not unpack.eof:
                    data = unpack.unconsumed_tail
                else:
                    data, unpack, after = unpack.unused_data, zlib.decompressobj(31), True
    except zlib.error as e:
        why = f"the gzip data breaks after {out.tell():,} unpacked bytes ({e})"
    if not why and not after and not unpack.eof:
        why = f"the gzip data breaks after {out.tell():,} unpacked bytes (the file ends inside a member)"
    out.truncate(min(out.tell(), limit))
    out.seek(0)
    return out, why


def disposition_name(value):
    """the file name a Content-Disposition header gives (filename*, rfc
    6266's encoded form, or filename), without folders; "" without one."""
    if not value:
        return ""
    message = Message()
    message["content-disposition"] = value
    names = [v for k, v in message.get_params(header="content-disposition") or [] if k == "filename"]
    # filename* (a decoded tuple here) wins, as rfc 6266 asks; get_filename
    # took the plain one
    name = next((n for n in names if isinstance(n, tuple)), names[0] if names else "")
    name = posixpath.basename(collapse_rfc2231_value(name).replace("\\", "/")).strip()
    # "a/.." left ".." as the name, a folder and no file (2026-11-24)
    return "" if name in (".", "..") else name


# -- office documents --------------------------------------------------------

_OFFICE_TYPES = {
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "docx",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": "xlsx",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation": "pptx",
    # the macro-enabled, template and slide-show forms are the same formats
    "application/vnd.ms-word.document.macroenabled.12": "docx",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.template": "docx",
    "application/vnd.ms-word.template.macroenabled.12": "docx",
    "application/vnd.ms-excel.sheet.macroenabled.12": "xlsx",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.template": "xlsx",
    "application/vnd.ms-excel.template.macroenabled.12": "xlsx",
    "application/vnd.ms-excel.sheet.binary.macroenabled.12": "xlsb",
    "application/vnd.ms-powerpoint.presentation.macroenabled.12": "pptx",
    "application/vnd.openxmlformats-officedocument.presentationml.slideshow": "pptx",
    "application/vnd.ms-powerpoint.slideshow.macroenabled.12": "pptx",
    "application/vnd.openxmlformats-officedocument.presentationml.template": "pptx",
    "application/vnd.ms-powerpoint.template.macroenabled.12": "pptx",
    "application/vnd.oasis.opendocument.text": "odt",
    "application/vnd.oasis.opendocument.spreadsheet": "ods",
    "application/vnd.oasis.opendocument.presentation": "odp",
    "application/vnd.oasis.opendocument.text-template": "odt",
    "application/vnd.oasis.opendocument.spreadsheet-template": "ods",
    "application/vnd.oasis.opendocument.presentation-template": "odp",
    "application/epub+zip": "epub",
    "text/csv": "csv",
    "application/csv": "csv",
    "text/tab-separated-values": "csv",
    # office 97 to 2003: ole2 compound files (_ole reads them by their streams)
    "application/msword": "doc",
    "application/vnd.ms-powerpoint": "ppt",
    "application/x-hwp": "hwp",
    "application/haansofthwp": "hwp",
    "application/vnd.hancom.hwp": "hwp",
    # hwpx's own mimetype member says application/hwp+zip, which is
    # registered nowhere; the other three are what viewers and tools declare
    # (hancom's developer forum, apache tika, 2026-11-29). the commission
    # serves its .hwpx as application/octet-stream
    "application/hwp+zip": "hwpx",
    "application/vnd.hancom.hwpx": "hwpx",
    "application/haansofthwpx": "hwpx",
    "application/x-hwpx": "hwpx",
    "application/rtf": "rtf",
    "text/rtf": "rtf",
    "application/x-rtf": "rtf",
    "message/rfc822": "eml",
    "multipart/related": "mht",
    "application/x-mimearchive": "mht",
    "application/x-ipynb+json": "ipynb",
    "application/vnd.ms-xpsdocument": "xps",
    "application/oxps": "xps",
    "image/vnd.djvu": "djvu",
    "image/x-djvu": "djvu",
    "image/djvu": "djvu",
    # dlibra, the digital libraries of polish universities and regions,
    # serves its djvu files so (wbc.poznan.pl, 2026-11-29)
    "image/x.djvu": "djvu",
    "application/vnd.apple.pages": "iwork",
    "application/vnd.apple.numbers": "iwork",
    "application/vnd.apple.keynote": "iwork",
    "application/x-iwork-pages-sffpages": "iwork",
    "application/x-iwork-numbers-sffnumbers": "iwork",
    "application/x-iwork-keynote-sffkey": "iwork",
}
# the reader each file extension gets; the csv reader sniffs the delimiter,
# so a tsv reads as csv
_EXTENSIONS = {
    ".docx": "docx", ".docm": "docx", ".dotx": "docx", ".dotm": "docx",
    ".xlsx": "xlsx", ".xlsm": "xlsx", ".xltx": "xlsx", ".xltm": "xlsx", ".xlsb": "xlsb",
    ".pptx": "pptx", ".pptm": "pptx", ".ppsx": "pptx", ".ppsm": "pptx", ".potx": "pptx", ".potm": "pptx",
    ".odt": "odt", ".ott": "odt", ".ods": "ods", ".ots": "ods", ".odp": "odp", ".otp": "odp",
    ".epub": "epub", ".csv": "csv", ".tsv": "csv",
    ".doc": "doc", ".dot": "doc", ".xls": "xls", ".xlt": "xls", ".ppt": "ppt", ".pps": "ppt", ".pot": "ppt",
    ".hwp": "hwp", ".hwpx": "hwpx", ".rtf": "rtf", ".eml": "eml", ".mht": "mht", ".mhtml": "mht", ".ipynb": "ipynb",
    ".xps": "xps", ".oxps": "xps", ".djvu": "djvu", ".djv": "djvu",
    # keynote's .key is left out: it names key files too, and a keynote file
    # is known by its type or by its members (_IWORK_MARKS)
    ".pages": "iwork", ".numbers": "iwork",
}
# what fetch reads as a document, by file extension; files.READABLE and crawl
# derive from it
DOCUMENT_KINDS = frozenset({"pdf", *(ext[1:] for ext in _EXTENSIONS)})
# a file name that promises a download, not a page (fetch notes an html
# page served in its place)
DOWNLOAD_EXTENSIONS = {*_EXTENSIONS, ".pdf", ".zip", ".gz", ".tgz", ".7z", ".rar"}
# what a server says when it does not know the type: the bytes or the name
# decide (fetch.readable downloads these and judges their first bytes).
# korea's e-government framework serves every attachment as
# application/x-msdownload, an .hwp from mois.go.kr's FileDown.do among them
# (seen live 2026-11-28)
GENERIC_TYPES = {"", "application/octet-stream", "binary/octet-stream", "application/zip",
                 "application/x-zip-compressed", "application/download", "application/force-download",
                 "application/x-download", "application/x-msdownload"}
# types servers give documents that are text by their name: plain text, and
# json for a notebook
_TEXT_BY_NAME = {"text/plain", "application/json"}
# the kinds a text file's name can make it
_TEXT_KINDS = {"csv", "ipynb", "rtf", "eml", "mht"}
# an ole2 compound file's first bytes: word, excel and powerpoint 97 to
# 2003, and hwp 5
OLE2_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
_OLE_KINDS = {"doc", "xls", "ppt", "hwp"}
# a djvu file's first bytes: at&t's preamble and the iff85 FORM chunk it
# wraps (djvu v3 spec, 8.1)
DJVU_MAGIC = b"AT&TFORM"
# member names that mark an iwork package among a zip's first members: 2013
# and later (Index/), 2009 (index.apxl, buildVersionHistory.plist,
# QuickLook/), a package folder zipped whole (x.pages/); seen in the test
# documents of libetonyek, 2026-11-28
_IWORK_MARKS = tuple((mark, "iwork") for mark in (b"Index/Document.iwa", b"index.apxl", b"buildVersionHistory.plist",
                                                  b"QuickLook/Thumbnail.jpg", b".pages/", b".numbers/", b".key/"))


def office_kind(content_type, url, head, name=""):
    """the kind of document office_text reads ("docx", "xlsx", "xlsb",
    "pptx", "odt", "ods", "odp", "epub", "csv", "doc", "xls", "ppt", "hwp",
    "hwpx", "rtf", "eml", "mht", "ipynb", "xps", "iwork", "djvu"), else
    None: by its declared type; for a generic type (octet-stream, zip) by
    its first bytes `head` (an odf, epub or hwpx's stored mimetype member,
    an ooxml's word/, xl/, ppt/ members, an iwork package's, an ole2, rtf
    or djvu signature), then by the file name: `name` when given (a
    Content-Disposition's, for an address without one: download.php?id=5),
    else the url's."""
    ctype = (content_type or "").split(";")[0].strip().lower()
    ext = _EXTENSIONS.get(posixpath.splitext((name or urlsplit(url).path).lower())[1])
    if ctype == "application/vnd.ms-excel":
        # windows maps .csv to excel's type too
        if ext == "csv" or (head and not head.startswith(OLE2_MAGIC) and b"\0" not in head):
            return "csv"
        return "xls"
    if ctype in _OFFICE_TYPES:
        return _OFFICE_TYPES[ctype]
    if ctype.endswith("+csv"):
        # a vendor's csv (the bundesbank's application/vnd.bbk.data+csv),
        # like +json and +xml: its download address has no file name
        return "csv"
    if ctype in _TEXT_BY_NAME:
        return ext if ext in _TEXT_KINDS else None
    if ctype not in GENERIC_TYPES:
        return None
    if head.startswith(b"PK\x03\x04"):
        return _zip_kind(head) or (ext if ext != "csv" else None)
    if head.startswith(OLE2_MAGIC):
        # which of them it is the reader sees by its streams
        return ext if ext in _OLE_KINDS else "doc"
    if head.startswith(b"{\\rtf"):
        return "rtf"
    if head.startswith(DJVU_MAGIC):
        return "djvu"
    # a zip or ole2 kind needs its bytes; with none seen yet the name decides
    return ext if ext in _TEXT_KINDS or not head else None


def _zip_kind(head):
    name_len = int.from_bytes(head[26:28], "little")
    if head[30:30 + name_len] == b"mimetype":
        # odf and epub store this member first and unpacked, so its text sits in the head
        start = 30 + name_len + int.from_bytes(head[28:30], "little")
        size = int.from_bytes(head[18:22], "little")
        return _OFFICE_TYPES.get(head[start:start + size].decode("ascii", "replace").strip())
    # an xlsb names its binary parts where an xlsx has xml: checked before xl/
    for marker, kind in ((b"word/", "docx"), (b"ppt/", "pptx"), (b"xl/workbook.bin", "xlsb"), (b"xl/", "xlsx"),
                         (b".fdseq", "xps"), *_IWORK_MARKS):
        if marker in head:
            return kind
    return None


class _Text:
    """a document's text blocks up to max_chars, and its title; add() raises
    _Full past max_chars, which ends the reading. `ends`: the caller's
    deadline (a monotonic() time), which the readers that run a clock keep."""

    def __init__(self, max_chars, ends=math.inf):
        self.max_chars, self.parts, self.size, self.title, self.ends = max_chars, [], 0, "", ends

    def add(self, block):
        block = block.strip()
        if block:
            self.parts.append(block)
            self.size += len(block) + 2
            if self.size > self.max_chars:
                raise _Full


class _Rows:
    """a sheet's rows under `heading`, kept while they fit in the room `out`
    (a _Text) has left: a sheet is cut by the document's text size, not by
    a row count, so its rows past a reply's budget are read with fetch's
    offset (a cap of 500 rows left them out of reach). `more` once a row
    did not fit."""

    def __init__(self, out, heading=""):
        self.rows, self.more, self.heading = [], False, heading
        self.room = self.space = out.max_chars - out.size - len(heading)

    def add(self, cells, repeat=1):
        """keep `cells`, `repeat` times as far as they fit; False once full.
        a row costs about what its markdown line will (_md_table), which
        bounds what is held; block() cuts the table to what fits."""
        cost = sum(min(len(c), CELL_CHARS) + 1 for c in cells) + 2
        fit = min(repeat, max(0, self.room) // cost)
        self.rows.extend([cells] * fit)
        self.room -= fit * cost
        self.more = fit < repeat
        return not self.more

    def block(self):
        """(the heading and the rows as a markdown table, the rows it
        shows): cut at the last whole row within the room, since add's
        estimate leaves out the separator line, short rows' padding and
        escaped pipes, and a note counting rows the text lacks would lie."""
        table = _md_table(self.rows)
        if len(table) > self.space:
            end = table.rfind("\n", 0, self.space + 1)
            table = table[:end] if end > 0 else ""
            self.more = True
        return self.heading + (table or "(empty)"), table.count("\n")


class _Once:
    """the archive members a document's list (an epub's spine, the slides,
    the sheets) has named, so each is read once. the zip caps bound the
    members, not the mentions: a 3 kb epub that named one 1 mb chapter 200
    times unpacked and parsed it 200 times, a 2 kb pptx that named one slide
    80 times took 34 s, in a thread nothing can stop (found in review
    2026-10-30). a part named again is left out, once noted."""

    def __init__(self, notes, what):
        self.notes, self.what, self.seen, self.repeats = notes, what, set(), 0

    def again(self, member, label):
        """whether `member` was read already; the first repeat is noted."""
        if member not in self.seen:
            self.seen.add(member)
            return False
        if not self.repeats:
            self.notes.append(f"{self.what} {label} names a part read before; such repeats are left out")
        self.repeats += 1
        return True


def office_text(body, kind, max_chars, content_type="", deadline=None, included=None):
    """(text, title, notes) of an office document in the seekable binary file
    `body`, `kind` from office_kind. docx: paragraphs (headings with #, list
    items with -) and tables, footnote, endnote and comment marks ([^1],
    [^e1], [^c1]) with their texts after the body, then the headers and
    footers; xlsx, xlsb and ods: each sheet under its name as a markdown
    table, at most SHEET_MAX_COLS columns, dates shown as dates; pptx and
    odp: slide by slide with the speaker notes; odt as docx; epub: the
    chapters in spine order; csv and tsv: one markdown table, decoded by the
    charset `content_type` declares, else by decode_html's own detection;
    doc, xls, ppt and hwp (ole2 files, read by the streams they hold): the
    text, each sheet as a table, slide by slide; hwpx as hwp, its tables as
    markdown tables; rtf: its text; eml: the headers, the body and the
    attachments' names; mht: the page's text;
    ipynb: the cells with their outputs; xps: page by page; pages, numbers
    and keynote (iwork): their text, slide by slide, each table with its
    cells; djvu: each page's text layer, or ocr of its mask (jb2) where it
    has none (`included`: name -> bytes of the files of an indirect djvu
    document's folder its page includes). the text stops past max_chars;
    `notes` says what was cut or skipped. DocumentError for a document that
    is broken or past a cap (named). `deadline`, a monotonic() time, ends
    the readers that run a clock (djvu, iwork's tables) when it comes before
    their own DOCUMENT_DEADLINE_S: a pdf reading its attachments passes its
    own."""
    out, notes = _Text(max_chars, math.inf if deadline is None else deadline), []
    try:
        if kind == "csv":
            _csv(body, out, notes, content_type)
        elif kind in _READERS:
            with _open_zip(body) as zf:
                _READERS[kind](zf, out, notes)
        elif kind in _OLE_KINDS:
            _ole(body, out, notes)
        elif kind == "djvu":
            _djvu(body, out, notes, included)
        elif kind in _FILE_READERS:
            _FILE_READERS[kind](_whole(body, kind), out, notes, content_type)
        else:
            raise DocumentError(f"no reader for documents of kind {kind!r}")
    except _Full:
        notes.append(f"cut at {max_chars:,} chars; the document goes on")
    except _Cut as e:
        notes.append(f"cut: {e}")
    return "\n\n".join(out.parts)[:max_chars], out.title, notes


def _end_record(fh):
    """(the zip's tail, where its end record starts in it), or None without
    one. `fh` is a seekable binary file."""
    size = fh.seek(0, io.SEEK_END)
    fh.seek(max(0, size - _EOCD_SEARCH))
    tail = fh.read()
    at = tail.rfind(b"PK\x05\x06")
    return None if at < 0 or len(tail) - at < 22 else (tail, at)


def _zip64(tail, at):
    return at >= 20 and tail[at - 20:at - 16] == b"PK\x06\x07"


def zip_directory_size(fh):
    """the size of a zip's central directory as its end record states it
    (zip64's when it has one); None without an end record. zipfile parses
    the directory by its size, not by the member count, so the size is what
    bounds it. `fh` is a seekable binary file."""
    record = _end_record(fh)
    if record is None:
        return None
    tail, at = record
    directory = int.from_bytes(tail[at + 12:at + 16], "little")
    loc = at - 20
    if directory == 0xFFFFFFFF and _zip64(tail, at) and loc >= 56 and tail[loc - 56:loc - 52] == b"PK\x06\x06":
        directory = int.from_bytes(tail[loc - 56 + 40:loc - 56 + 48], "little")
    return directory


def _open_zip(body):
    """a ZipFile on `body`, opened only under the caps: the central
    directory's size (zipfile reads it whole before members can be
    counted), the member count, the total unpacked size and each large
    member's ratio. zipfile never unpacks more than a member's declared
    size, so declared sizes under the caps bound the work."""
    record = _end_record(body)
    if record is None:
        raise DocumentError("not a zip archive (an encrypted office file is not one either)")
    if _zip64(*record):
        raise DocumentError("a zip64 archive, larger than any office document read here")
    directory = zip_directory_size(body)
    if directory > ZIP_MAX_DIRECTORY:
        raise DocumentError(f"a zip directory of {directory:,} bytes, past the cap of {ZIP_MAX_DIRECTORY:,}")
    body.seek(0)
    try:
        zf = zipfile.ZipFile(body)
    # NotImplementedError: a directory entry naming a zip version past 6.3,
    # which a flipped byte gives (fuzzed 2026-11-24)
    except (zipfile.BadZipFile, ValueError, OSError, EOFError, NotImplementedError) as e:
        raise DocumentError(f"a broken zip archive ({e})") from e
    infos = zf.infolist()
    problem = None
    if len(infos) > ZIP_MAX_MEMBERS:
        problem = f"{len(infos):,} files in the archive, past the cap of {ZIP_MAX_MEMBERS:,}"
    elif (total := sum(i.file_size for i in infos)) > ZIP_MAX_UNZIPPED:
        problem = f"{total:,} bytes unpacked, past the cap of {ZIP_MAX_UNZIPPED:,}"
    else:
        for i in infos:
            if i.file_size > ZIP_RATIO_FROM and i.file_size > ZIP_MAX_RATIO * i.compress_size:
                problem = (f"{i.filename} unpacks to {i.file_size / max(i.compress_size, 1):,.0f} times its packed "
                           f"size, past the cap of {ZIP_MAX_RATIO} (a zip bomb)")
                break
    if problem:
        zf.close()
        raise DocumentError(problem)
    return zf


def _member(zf, name):
    """the bytes of one archive member, in chunks as they unpack."""
    try:
        info = zf.getinfo(name)
    except KeyError:
        raise DocumentError(f"{name} is missing from the archive") from None
    if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
        # bzip2 and lzma unpack a whole block per call, unbounded by the
        # declared size; office files use deflate only
        raise DocumentError(f"{name} is packed with zip method {info.compress_type}, which is not read")
    try:
        with zf.open(info) as f:
            while chunk := f.read(_CHUNK):
                yield chunk
    # ValueError: a member's header offset before the file start gives
    # "negative seek value" (fuzzed 2026-11-24)
    except (zipfile.BadZipFile, zlib.error, RuntimeError, EOFError, OSError, ValueError) as e:
        raise DocumentError(f"{name}: {e}") from e


def _read(zf, name):
    """a member whole, for a part parsed in one go (an epub chapter)."""
    size = zf.getinfo(name).file_size
    if size > PART_MAX_BYTES:
        raise DocumentError(f"{name} unpacks to {size:,} bytes, past the cap of {PART_MAX_BYTES:,} for one part")
    return b"".join(_member(zf, name))


def _events(zf, name):
    try:
        yield from _pull(_member(zf, name))
    except ElementTree.ParseError as e:
        raise DocumentError(f"{name}: broken xml ({e})") from e
    except _Cut as e:
        raise _Cut(f"{name}: {e}") from None


def _tree(zf, name):
    """a small member's xml tree, parsed under the stream caps."""
    root = None
    for _, el, _ in _events(zf, name):
        if root is None:
            root = el
    if root is None:
        raise DocumentError(f"{name} is empty")
    return root


def _title(zf, name):
    """the title in a properties part (docProps/core.xml, meta.xml)."""
    if name not in zf.NameToInfo:
        return ""
    return next((" ".join((el.text or "").split()) for el in _tree(zf, name).iter() if _local(el.tag) == "title"), "")


def _rid(el):
    """the relationship id (r:id) of an element; its plain `id` is another attribute."""
    return next((v for k, v in el.attrib.items() if k.startswith("{") and k.endswith("}id")), None)


def _rels(zf, part):
    """an ooxml part's relationships: id -> (type, member name)."""
    folder, _, file = part.rpartition("/")
    out = {}
    for rel in _tree(zf, f"{folder}/_rels/{file}.rels"):
        target = rel.get("Target") or ""
        if rel.get("TargetMode") == "External":
            continue
        name = target.lstrip("/") if target.startswith("/") else posixpath.normpath(posixpath.join(folder, target))
        out[rel.get("Id")] = (rel.get("Type") or "", name)
    return out


def _rels_of(zf, part):
    """_rels for a part whose relationships are optional (a docx's notes, a
    slide's speaker notes): {} when it has none."""
    folder, _, file = part.rpartition("/")
    return _rels(zf, part) if f"{folder}/_rels/{file}.rels" in zf.NameToInfo else {}


def _cell(value):
    return _cut(" ".join(str(value).split()).replace("|", "\\|"), CELL_CHARS)


def _md_table(rows):
    """rows as a markdown table, the first row as its header; empty rows and
    the empty columns at the right end dropped."""
    rows = [cells for cells in ([_cell(c) for c in row] for row in rows) if any(cells)]
    if not rows:
        return ""
    width = max(len(r) for r in rows)
    while width > 1 and not any(len(r) >= width and r[width - 1] for r in rows):
        width -= 1
    lines = []
    for i, row in enumerate(rows):
        lines.append("|" + "|".join((row + [""] * width)[:width]) + "|")
        if i == 0:
            lines.append("|" + "---|" * width)
    return "\n".join(lines)


def _heading(level, text):
    return f"{'#' * min(level, 6)} {text}" if level and text else text


# -- docx

_HEADING_STYLE = re.compile(r"heading\s*([1-6])$", re.I)
# pPr holds tab stops (<w:tab> that are no text), Fallback a second copy of a
# shape's text (mc:AlternateContent's other choice)
_DOCX_SKIP = {"pPr", "Fallback"}
# a note's or comment's mark in the body, its label's prefix, and the part
# that holds its text, by the relationship type's last word
_DOCX_MARKS = {"footnoteReference": "", "endnoteReference": "e", "commentReference": "c"}
_DOCX_NOTES = (("footnotes", "", "footnotes"), ("endnotes", "e", "endnotes"), ("comments", "c", "comments"))
# the notes part's own entries: the line above the notes, not a note
_DOCX_SEPARATORS = {"separator", "continuationSeparator", "continuationNotice"}


def _docx(zf, out, notes):
    out.title = _title(zf, "docProps/core.xml")
    main = "word/document.xml"
    for event, el, parents in _events(zf, main):
        if event == "end" and len(parents) == 2:  # w:document > w:body > the block
            for block in _docx_blocks(el):
                out.add(block)
            del parents[-1][:]
    _docx_parts(zf, out, main, notes)


def _docx_parts(zf, out, main, notes):
    """the footnotes, endnotes and comments, each under the label its mark
    in the body shows ([^1]: ...), then the headers and footers, each text
    once (the first page's header is often the others' too). each part is
    read once, and at most PART_MAX_BYTES of them unpacked in all."""
    # each part is a tree parsed whole, and the text room was asked only
    # once all were parsed: 40 headers of 1 mb took 17 s, up to the zip
    # caps' 1 gib, and one member named under all five kinds was parsed five
    # times (found in review 2026-10-31). so a member is read under the
    # first kind that names it, the parts share one budget of unpacked
    # bytes, and parsing stops once the text room is used
    kinds = {}
    for kind, name in _rels_of(zf, main).values():
        if name in zf.NameToInfo:
            kinds.setdefault(name, kind.rpartition("/")[2])
    left = PART_MAX_BYTES

    def trees(*wanted):
        nonlocal left
        for kind in wanted:
            for name in sorted(n for n, k in kinds.items() if k == kind):
                size = zf.getinfo(name).file_size
                if size > left:
                    if left >= 0:
                        notes.append(f"notes, comments, headers and footers past {PART_MAX_BYTES:,} bytes unpacked "
                                     f"in all are left out, from {name} on")
                        left = -1  # smaller parts after it are left out too, as the note says
                    continue
                left -= size
                yield _tree(zf, name)

    for kind, mark, heading in _DOCX_NOTES:
        lines, size = [], len(heading) + 3
        for root in trees(kind):
            for note in root:
                if _attr(note, "type") in _DOCX_SEPARATORS:
                    continue
                text = " ".join(b for child in note for b in _docx_blocks(child) if b)
                author = _attr(note, "author") if kind == "comments" else None
                if text:
                    lines.append(f"[^{mark}{_attr(note, 'id')}]: " + (f"{author}: " if author else "") + text)
                    size += len(lines[-1]) + 1
            if out.size + size + 2 > out.max_chars:
                break  # out.add below is past the room and raises _Full: the parts left are not parsed
        if lines:
            out.add(f"## {heading}\n" + "\n".join(lines))
    texts, size = [], len("## headers and footers")
    for root in trees("header", "footer"):
        text = "\n".join(b for child in root for b in _docx_blocks(child) if b)
        if text and text not in texts:
            texts.append(text)
            size += len(text) + 1
            if out.size + size + 2 > out.max_chars:
                break
    if texts:
        out.add("## headers and footers\n" + "\n".join(texts))


def _docx_blocks(el):
    """a body element's text blocks: a paragraph, a table, and what content
    controls and custom xml wrap."""
    tag = _local(el.tag)
    if tag == "p":
        yield _docx_para(el)
    elif tag == "tbl":
        yield _md_table([[_docx_text(tc) for tc in tr if _local(tc.tag) == "tc"]
                         for tr in el if _local(tr.tag) == "tr"])
    else:
        for child in el:
            yield from _docx_blocks(child)


def _docx_para(p):
    text = _docx_text(p)
    props = next((c for c in p if _local(c.tag) == "pPr"), None)
    if props is None or not text:
        return text
    style = next((_attr(c, "val") or "" for c in props if _local(c.tag) == "pStyle"), "")
    m = _HEADING_STYLE.match(style)
    level = 1 if style.lower() == "title" else int(m.group(1)) if m else 0
    if level:
        return _heading(level, text)
    return "- " + text if any(_local(c.tag) == "numPr" for c in props) else text


def _docx_text(el):
    parts = []
    _docx_walk(el, parts)
    return _lines("".join(parts))


def _docx_walk(el, parts):
    for x in el:
        tag = _local(x.tag)
        if tag == "t":
            parts.append(x.text or "")
        elif tag == "tab":
            parts.append(" ")
        elif tag in ("br", "cr"):
            parts.append("\n")
        elif tag in _DOCX_MARKS:
            parts.append(f"[^{_DOCX_MARKS[tag]}{_attr(x, 'id')}]")
        elif tag == "p":  # a paragraph in a table cell or a text box
            parts.append("\n")
            _docx_walk(x, parts)
            parts.append("\n")
        elif tag not in _DOCX_SKIP:
            _docx_walk(x, parts)


# -- xlsx

def _xlsx(zf, out, notes):
    out.title = _title(zf, "docProps/core.xml")
    book = "xl/workbook.xml"
    rels = _rels(zf, book)
    shared = _shared_strings(zf, rels, notes)
    tree = _tree(zf, book)
    # the 1904 date system (old excel for mac) counts days from 1904-01-01
    date1904 = any(_local(el.tag) == "workbookPr" and (el.get("date1904") or "").lower() in ("1", "true")
                   for el in tree.iter())
    styles = (_xlsx_date_styles(zf, rels), date1904)
    sheets = [(el.get("name") or "?", _rid(el)) for el in tree.iter() if _local(el.tag) == "sheet"]
    _book(out, notes, sheets, rels, lambda target, rows, left: _xlsx_rows(zf, target, shared, styles, rows, left),
          "xml elements")


def _book(out, notes, sheets, rels, read, unit):
    """each worksheet of a workbook, (name, relationship id) in `sheets`,
    under its name as a markdown table: `read(target, rows, left)` gives
    (rows, the row count its dimension states, whether columns were left
    out, why it stopped early, the `unit`s read, at most `left`). the
    sheets share BOOK_MAX_ELEMENTS of them: xml elements or records."""
    seen = _Once(notes, "sheet")
    elements = 0
    for number, (name, rid) in enumerate(sheets):
        if elements >= BOOK_MAX_ELEMENTS:
            later = ", ".join(repr(n) for n, _ in sheets[number:])
            notes.append(f"sheets not read: {later} (the sheets before came to {elements:,} {unit}, "
                         f"past the cap of {BOOK_MAX_ELEMENTS:,})")
            return
        kind, target = rels.get(rid, ("", ""))
        if not kind.endswith("/worksheet"):
            out.add(f"## {name}\n(a chart or macro sheet, not read)")
            continue
        if seen.again(target, repr(name)):
            continue
        rows, total, wide, cut, used = read(target, _Rows(out, f"## {name}\n"), BOOK_MAX_ELEMENTS - elements)
        elements += used
        block, shown = rows.block()
        if wide:
            notes.append(f"sheet {name!r}: the first {SHEET_MAX_COLS} columns")
        if cut and not rows.more:
            notes.append(f"sheet {name!r}: the first {shown:,} rows" + (f" of {total:,}" if total else "") + f" ({cut})")
        if rows.more:
            notes.append(f"sheet {name!r}: the first {shown:,} rows" + (f" of {total:,}" if total else ""))
            later = [repr(n) for n, _ in sheets[number + 1:]]
            if later:
                notes.append("sheets not read: " + ", ".join(later))
        out.add(block)
        if rows.more:
            raise _Full


def _shared_strings(zf, rels, notes):
    strings = []
    name = next((target for kind, target in rels.values() if kind.endswith("/sharedStrings")), None)
    if name is None:
        return strings
    try:
        for event, el, parents in _events(zf, name):
            if event == "end" and len(parents) == 1:  # sst > si
                strings.append(_si_text(el))
                del parents[0][:]
    except _Cut as e:
        notes.append(f"shared strings past the first {len(strings):,} not read ({e}); cells using them show empty")
    return strings


def _si_text(si):
    """a shared or inline string: its <t>, or the <t> of each rich-text run;
    not the <rPh> runs, a reading aid japanese files add."""
    parts = []
    for child in si:
        tag = _local(child.tag)
        if tag == "t":
            parts.append(child.text or "")
        elif tag == "r":
            parts.extend(t.text or "" for t in child if _local(t.tag) == "t")
    return "".join(parts)


def _column(ref, default):
    """the 0-based column of a cell reference ("C7" -> 2), `default` without one."""
    n = 0
    for ch in (ref or "").upper():
        if not "A" <= ch <= "Z":
            break
        n = n * 26 + ord(ch) - 64
        if n > SHEET_MAX_COLS:
            break  # past the cap; a hostile "AAAA..." would grow an endless int
    return n - 1 if n else default


def _xlsx_rows(zf, name, shared, styles, rows, left):
    """`rows` (_Rows) with the rows of a worksheet that hold a value, as far
    as they fit, each a list of cell texts placed by column; the row count
    its <dimension> declares (0 without one); whether columns were left out;
    why the stream stopped early ("" when it did not); the xml elements
    read, at most `left` of them."""
    total, wide, used = 0, False, 0
    try:
        for event, el, parents in _events(zf, name):
            tag = _local(el.tag)
            if event == "start":
                used += 1
                if used > left:
                    return rows, total, wide, f"the workbook's sheets past {BOOK_MAX_ELEMENTS:,} xml elements", used
                if tag == "dimension":
                    m = re.search(r"(\d+)$", el.get("ref") or "")
                    total = int(m.group(1)) if m and len(m.group(1)) < 10 else 0
                continue
            if tag != "row":
                continue
            cells = []
            for c in el:
                if _local(c.tag) != "c":
                    continue
                col = _column(c.get("r"), len(cells))
                if col >= SHEET_MAX_COLS:
                    wide = True
                    continue
                if col < len(cells):
                    continue  # out of order, which the format does not allow: the first value stands
                cells.extend([""] * (col - len(cells)))
                cells.append(_xlsx_value(c, shared, styles))
            # a row at the stream's root (a malformed sheet) has no parent to
            # clear: an IndexError a fuzz input found (2026-11-30)
            if parents:
                del parents[-1][:]
            if any(cells) and not rows.add(cells):
                break
    except _Cut as e:
        # the rows before a stream cap are real. with no row cap a long
        # sheet of short cells meets XML_MAX_ELEMENTS before its text is
        # full, and the cut lost the whole sheet
        return rows, total, wide, str(e), used
    return rows, total, wide, "", used


def _xlsx_value(c, shared, styles):
    kind = c.get("t", "n")
    if kind == "inlineStr":
        return next((_si_text(x) for x in c if _local(x.tag) == "is"), "")
    value = next(((x.text or "") for x in c if _local(x.tag) == "v"), "")
    if kind == "s":
        try:
            return shared[int(value)]
        except (ValueError, IndexError):
            return ""  # an index past the strings read (see _shared_strings' note) or a broken one
    if kind == "b":
        return "TRUE" if value == "1" else "FALSE"
    # a date or a time is stored as a day count; its cell's style (styles.xml)
    # says so. shown as the count, "45678" read as a quantity to a model
    formats, date1904 = styles
    style = _number(c.get("s") or "0")
    shown = formats[style] if kind == "n" and style is not None and style < len(formats) else None
    return _serial_date(value, shown, date1904) if shown and value else value


def _number(text):
    """a small count or index written in a document; None for anything
    else. "²".isdigit() is true, and int() refuses it; past 4,300 digits
    int() refuses a string, so a hostile attribute raised ValueError out
    of the reader."""
    return int(text) if text.isdecimal() and len(text) < 10 else None


# the built-in number formats (ecma-376 part 1, 18.8.30) that show a date
# or a time: 14-17 and 22, and the east asian ones (27-36, 50-58, japanese
# and chinese era and 年月日 forms, 32 and 33 their times). 46, "[h]:mm:ss",
# is a duration and stays a number
_DATE_FORMAT_IDS = {**dict.fromkeys((14, 15, 16, 17, 27, 28, 29, 30, 31, 34, 35, 36, *range(50, 59)), "date"),
                    **dict.fromkeys((18, 19, 20, 21, 32, 33, 45, 47), "time"), 22: "datetime"}
# what a custom format code says besides its date and time letters: quoted
# text, an escaped character, padding (_x) and fill (*x)
_FORMAT_NOISE = re.compile(r'"[^"]*"|\\.|_.|\*.')
# a serial day count past this is past 9999-12-31, which python's dates end at
_SERIAL_MAX = 2_958_466
_EPOCH = datetime(1899, 12, 30)
_EPOCH_1904 = 1462  # days from _EPOCH to 1904-01-01


def _date_kind(code):
    """"date", "time", "datetime" or None for a custom number format code:
    d and y are dates, h and s times, m a month unless an h or s says it
    counts minutes. a duration ([h]:mm) stays a number."""
    code = _FORMAT_NOISE.sub("", code)
    if re.search(r"\[(?:h+|m+|s+)\]", code, re.I):
        return None
    code = re.sub(r"\[[^\]]*\]", "", code).split(";")[0].lower()  # colours, conditions, locales; the first section
    time = "h" in code or "s" in code
    date = "d" in code or "y" in code or ("m" in code and not time)
    return "datetime" if date and time else "date" if date else "time" if time else None


def _xlsx_date_styles(zf, rels):
    """per cell style (the index a cell's s="" names), "date", "time",
    "datetime" or None: from its number format, built in or custom."""
    name = next((target for kind, target in rels.values() if kind.endswith("/styles")), None)
    if name is None or name not in zf.NameToInfo:
        return []
    root = _tree(zf, name)
    custom = {el.get("numFmtId"): _date_kind(el.get("formatCode") or "") for el in root.iter()
              if _local(el.tag) == "numFmt"}
    xfs = next((el for el in root if _local(el.tag) == "cellXfs"), [])
    out = []
    for xf in xfs:
        fmt = xf.get("numFmtId") or "0"
        out.append(custom[fmt] if fmt in custom else _DATE_FORMAT_IDS.get(_number(fmt) or 0))  # 0: general
    return out


def _serial_date(value, kind, date1904):
    """a day count shown as an iso date, a time or both, by `kind`; the
    value as stored when it is no count in range."""
    try:
        serial = float(value)
    except ValueError:
        return value
    if date1904:
        serial += _EPOCH_1904
    elif 0 <= serial < 60:
        serial += 1  # lotus 1-2-3's 1900-02-29, which excel kept: the days before it count one more
    if not 0 <= serial < _SERIAL_MAX:  # nan and infinity fail it too
        return value
    try:
        moment = _EPOCH + timedelta(seconds=round(serial * 86400))
    except OverflowError:
        return value  # 9999-12-31 23:59:59.6 rounds into the year 10000
    time = moment.strftime("%H:%M" if moment.second == 0 else "%H:%M:%S")
    if kind == "time":
        return time
    return moment.date().isoformat() + (f" {time}" if kind == "datetime" else "")


# -- xlsb

# biff12 record types ([ms-xlsb] 2.3.2): a row's start, a shared string, a
# number format, a cell format, a sheet's dimension, the workbook's
# properties, a sheet of the workbook, and the bounds of the cell formats
_XLSB_ROW, _XLSB_STRING, _XLSB_FORMAT, _XLSB_XF = 0, 19, 44, 47
_XLSB_DIMENSION, _XLSB_BOOK, _XLSB_SHEET, _XLSB_XFS, _XLSB_XFS_END = 148, 153, 156, 617, 618
# the cell records: blank, rk number, error, bool, number, string, shared
# string, the formulas' cached string, number, bool and error, rich string
_XLSB_CELLS = {*range(1, 12), 62}
# an error cell's code ([ms-xlsb] 2.5.97.2, BErr)
_XLSB_ERRORS = {0x00: "#NULL!", 0x07: "#DIV/0!", 0x0F: "#VALUE!", 0x17: "#REF!", 0x1D: "#NAME?", 0x24: "#NUM!",
                0x2A: "#N/A", 0x2B: "#GETTING_DATA"}


def _xlsb(zf, out, notes):
    """an excel binary workbook: its parts are records ([ms-xlsb]) where an
    xlsx has xml, its relationships xml as in an xlsx."""
    out.title = _title(zf, "docProps/core.xml")
    book = "xl/workbook.bin"
    rels = _rels(zf, book)
    sheets, date1904 = [], False
    for kind, data in _records(zf, book):
        if kind == _XLSB_BOOK and data:
            date1904 = bool(data[0] & 1)  # fDate1904, the first bit of its flags
        elif kind == _XLSB_SHEET:
            sheets.append(_xlsb_sheet(data))
    shared = _xlsb_strings(zf, rels, notes)
    styles = (_xlsb_date_styles(zf, rels), date1904)
    _book(out, notes, sheets, rels, lambda target, rows, left: _xlsb_rows(zf, target, shared, styles, rows, left),
          "records")


def _records(zf, name):
    """(type, data) of each biff12 record of an xlsb part ([ms-xlsb]
    2.1.4): a type of one or two bytes and a size of one to four, seven
    bits each with the top bit saying more follow, then the data; read as
    the part unpacks."""
    chunks, buf, pos = _member(zf, name), bytearray(), 0

    def fill(n):
        nonlocal buf, pos
        while len(buf) - pos < n:
            chunk = next(chunks, None)
            if chunk is None:
                return False
            del buf[:pos]
            buf += chunk
            pos = 0
        return True

    while fill(1):
        values = []
        for width in (2, 4):  # the type's bytes, then the size's
            value = 0
            for shift in range(0, 7 * width, 7):
                if not fill(1):
                    raise DocumentError(f"{name}: a record cut short")
                byte = buf[pos]
                pos += 1
                value |= (byte & 0x7F) << shift
                if not byte & 0x80:
                    break
            values.append(value)
        kind, size = values
        if size > PART_MAX_BYTES:
            raise DocumentError(f"{name}: a record of {size:,} bytes, past the cap of {PART_MAX_BYTES:,} for one part")
        if not fill(size):
            raise DocumentError(f"{name}: a record cut short")
        yield kind, bytes(buf[pos:pos + size])
        pos += size


def _xlsb_sheet(data):
    """(name, relationship id) of a sheet record: its state and tab id (4
    bytes each), then the id and the name, which end the record. apache
    poi's Simple.xlsb puts 4 bytes more before them (2026-11-28), so the
    strings are taken where they end the record."""
    for at in (8, 12):
        try:
            rid, middle = _wide(data, at, nullable=True)
            name, end = _wide(data, middle)
        except DocumentError:
            continue
        if end == len(data):
            return name or "?", rid
    raise DocumentError("xl/workbook.bin: a sheet record whose strings do not end it")


def _wide(data, at, nullable=False):
    """(an XLWideString at `at`: a 4-byte character count and utf-16 text,
    where the next field starts); a nullable one's 0xFFFFFFFF is None."""
    count = int.from_bytes(data[at:at + 4], "little")
    if nullable and count == 0xFFFFFFFF:
        return None, at + 4
    end = at + 4 + 2 * count
    if end > len(data):
        raise DocumentError("an xlsb string runs past its record")
    return data[at + 4:end].decode("utf-16-le", "replace"), end


def _xlsb_strings(zf, rels, notes):
    """the shared strings: each record's flags byte, then its text."""
    name = next((target for kind, target in rels.values() if kind.endswith("/sharedStrings")), None)
    strings = []
    if name is None:
        return strings
    for kind, data in _records(zf, name):
        if kind == _XLSB_STRING:
            if len(strings) >= XML_MAX_ELEMENTS:
                notes.append(f"shared strings past the first {len(strings):,} not read; cells using them show empty")
                break
            strings.append(_wide(data, 1)[0])
    return strings


def _xlsb_date_styles(zf, rels):
    """per cell format, "date", "time", "datetime" or None, as
    _xlsx_date_styles: the number formats (ifmt, its code) and the cell
    formats' ifmt (after ixfeParent) between the bounds of the cell formats."""
    name = next((target for kind, target in rels.values() if kind.endswith("/styles")), None)
    if name is None or name not in zf.NameToInfo:
        return []
    custom, ids, within = {}, [], False
    for kind, data in _records(zf, name):
        if kind == _XLSB_FORMAT:
            custom[int.from_bytes(data[:2], "little")] = _date_kind(_wide(data, 2)[0])
        elif kind in (_XLSB_XFS, _XLSB_XFS_END):
            within = kind == _XLSB_XFS
        elif kind == _XLSB_XF and within:
            ids.append(int.from_bytes(data[2:4], "little"))
    return [custom[i] if i in custom else _DATE_FORMAT_IDS.get(i) for i in ids]


def _xlsb_rows(zf, name, shared, styles, rows, left):
    """_xlsx_rows for a worksheet of records: its cells, each its column,
    its cell format and its value, filed under the row record before them."""
    total, wide, used, cells = 0, False, 0, []
    try:
        for kind, data in _records(zf, name):
            used += 1
            if used > left:
                return rows, total, wide, f"the workbook's sheets past {BOOK_MAX_ELEMENTS:,} records", used
            if kind == _XLSB_DIMENSION and len(data) >= 8:
                total = int.from_bytes(data[4:8], "little") + 1  # rwLast counts from 0
            elif kind == _XLSB_ROW:
                if any(cells) and not rows.add(cells):
                    return rows, total, wide, "", used
                cells = []
            elif kind in _XLSB_CELLS and len(data) >= 8:
                col = int.from_bytes(data[:4], "little")
                if col >= SHEET_MAX_COLS:
                    wide = True
                elif col >= len(cells):  # out of order, which the format does not allow: the first value stands
                    cells.extend([""] * (col - len(cells)))
                    cells.append(_xlsb_value(kind, data, shared, styles))
    except DocumentError as e:
        # the rows before a broken record are real, as before an xml stream's cap
        if any(cells):
            rows.add(cells)
        return rows, total, wide, str(e), used
    if any(cells):
        rows.add(cells)
    return rows, total, wide, "", used


def _xlsb_value(kind, data, shared, styles):
    """a cell record's value as text: after its column (4 bytes) and its
    cell format's index (3 bytes and a byte of flags)."""
    value = data[8:]
    if kind == 1:
        return ""
    if kind in (3, 11):
        return _XLSB_ERRORS.get(value[0] if value else -1, "#ERROR")
    if kind in (4, 10):
        return "TRUE" if value[:1] not in (b"", b"\0") else "FALSE"
    if kind in (6, 8):
        return _wide(value, 0)[0]
    if kind == 62:
        return _wide(value, 1)[0]  # a rich string: its flags byte, then its text
    if kind == 7:
        index = int.from_bytes(value[:4], "little")
        return shared[index] if index < len(shared) else ""  # an index past the strings read (see their note)
    number = _rk(value[:4]) if kind == 2 else struct.unpack("<d", value[:8])[0] if len(value) >= 8 else 0.0
    formats, date1904 = styles
    style = int.from_bytes(data[4:7], "little")
    shown = formats[style] if style < len(formats) else None
    if shown:
        return _serial_date(repr(number), shown, date1904)
    return str(int(number)) if number.is_integer() and abs(number) < 1e15 else repr(number)


def _rk(raw):
    """an RkNumber ([ms-xls] 2.5.217): a 30-bit integer or the top 30 bits
    of a double, then divided by 100 when its lowest bit says so."""
    bits = int.from_bytes(raw.ljust(4, b"\0"), "little")
    if bits & 2:
        number = float(int.from_bytes(raw.ljust(4, b"\0"), "little", signed=True) >> 2)
    else:
        number = struct.unpack("<d", bytes(4) + (bits & 0xFFFFFFFC).to_bytes(4, "little"))[0]
    return number / 100 if bits & 1 else number


# -- pptx

def _pptx(zf, out, notes):
    out.title = _title(zf, "docProps/core.xml")
    main = "ppt/presentation.xml"
    rels = _rels(zf, main)
    slides = [rels.get(_rid(el), ("", ""))[1] for el in _tree(zf, main).iter() if _local(el.tag) == "sldId"]
    seen, seen_notes = _Once(notes, "slide"), _Once(notes, "the speaker notes of slide")
    # a slide or notes page with little text fills little text room, so only
    # the zip caps (1 gib) bounded the parsing of such parts (found in review
    # 2026-10-31). charged by bytes when they held no text, a slide of
    # 900,000 empty shapes and one letter was parsed whole, 5 s each (review
    # 2026-10-31): every part's xml elements, which parsing time follows,
    # share DECK_MAX_ELEMENTS
    elements = 0
    for number, name in enumerate(slides, 1):
        if not name or name not in zf.NameToInfo:
            notes.append(f"slide {number} is missing from the archive")
            continue
        if seen.again(name, number):
            continue
        root = _tree(zf, name)
        elements += sum(1 for _ in root.iter())
        lines = _pptx_lines(root)
        page = next((n for kind, n in _rels_of(zf, name).values() if kind.endswith("/notesSlide")), None)
        if page in zf.NameToInfo and not seen_notes.again(page, number):
            root = _tree(zf, page)
            elements += sum(1 for _ in root.iter())
            speaker = _pptx_notes(root)
            if speaker:
                lines += ["speaker notes:", *speaker]
        out.add(f"## slide {number}\n" + "\n".join(lines))
        if elements > DECK_MAX_ELEMENTS and number < len(slides):
            notes.append(f"slides {number + 1} to {len(slides)} not read: the slides and notes pages came to "
                         f"{elements:,} xml elements, past the cap of {DECK_MAX_ELEMENTS:,}")
            return


# a notes page's placeholders that hold no notes: the slide's picture, its
# number, the date, the header and the footer
_NOTES_CHROME = {"sldImg", "sldNum", "dt", "hdr", "ftr"}


def _pptx_lines(el):
    """the text of each paragraph (a:p) under `el`, one line each."""
    lines = []
    for p in el.iter():
        if _local(p.tag) == "p":
            text = " ".join("".join(t.text or "" for t in p.iter() if _local(t.tag) == "t").split())
            if text:
                lines.append(text)
    return lines


def _pptx_notes(root):
    """the speaker notes on a notes page: its shapes' text, the slide number
    and the other placeholders left out."""
    lines = []
    for sp in root.iter():
        if _local(sp.tag) != "sp":
            continue
        ph = next((el for el in sp.iter() if _local(el.tag) == "ph"), None)
        if ph is None or ph.get("type") not in _NOTES_CHROME:
            lines += _pptx_lines(sp)
    return lines


# -- odt, ods, odp

# footnotes and comments would break the sentence they sit in; tracked
# changes hold deleted text
_ODF_SKIP = {"note", "annotation", "tracked-changes"}


def _count(text):
    # through _number: number-columns-repeated="²" passed isdigit and made int() raise
    count = _number(text or "")
    return 1 if count is None else count


def _odf(zf, out, notes):
    out.title = _title(zf, "meta.xml")
    sheet, slide = None, 0
    try:
        for event, el, parents in _events(zf, "content.xml"):
            if len(parents) < 3:
                continue
            # office:document-content > office:body > office:text, spreadsheet or presentation
            body, tag, top = _local(parents[2].tag), _local(el.tag), len(parents) == 3
            if body == "spreadsheet":
                # rows are read as they end: a sheet can hold a million of them
                if tag == "table" and top and event == "start":
                    name = _attr(el, "name") or "?"
                    sheet = {"name": name, "rows": _Rows(out, f"## {name}\n"), "wide": False}
                elif tag == "table" and top and sheet is not None:
                    _odf_sheet(sheet, out, notes)
                    sheet = None
                    del parents[-1][:]
                elif tag == "table-row" and event == "end" and sheet is not None:
                    cells, repeat, wide = _odf_row(el)
                    sheet["wide"] = sheet["wide"] or wide
                    del parents[-1][:]
                    if any(cells) and not sheet["rows"].add(cells, repeat):
                        _odf_sheet(sheet, out, notes)
            elif event == "end" and top:
                if body == "presentation":
                    if tag == "page":
                        slide += 1
                        # the speaker notes (presentation:notes) under their own label, as in a pptx
                        lines, speaker = [], []
                        for child in el:
                            (speaker if _local(child.tag) == "notes" else lines).extend(
                                t for p in child.iter() if _local(p.tag) in ("p", "h") and (t := _odf_text(p)))
                        if speaker:
                            lines += ["speaker notes:", *speaker]
                        out.add(f"## slide {slide}\n" + "\n".join(lines))
                else:
                    for block in _odf_blocks(el):
                        out.add(block)
                del parents[-1][:]
    except _Cut:
        # the rows of the sheet being read when the stream stopped are real
        if sheet is not None:
            _odf_sheet(sheet, out, notes)
        raise


def _odf_sheet(sheet, out, notes):
    """add a sheet's table; _Full when the text is full, so the sheets
    after it are not read."""
    rows = sheet["rows"]
    block, shown = rows.block()
    if rows.more:
        notes.append(f"sheet {sheet['name']!r}: the first {shown:,} rows")
    if sheet["wide"]:
        notes.append(f"sheet {sheet['name']!r}: the first {SHEET_MAX_COLS} columns")
    out.add(block)
    if rows.more:
        raise _Full


def _odf_blocks(el):
    tag = _local(el.tag)
    if tag == "h":
        yield _heading(_count(_attr(el, "outline-level")), _odf_text(el))
    elif tag == "p":
        yield _odf_text(el)
    elif tag == "list":
        for item in el:
            for child in item:
                for block in _odf_blocks(child):
                    if block:
                        yield "- " + block
    elif tag == "table":
        yield _md_table([_odf_row(row)[0] for row in el.iter() if _local(row.tag) == "table-row"])
    elif tag not in _ODF_SKIP:
        for child in el:
            yield from _odf_blocks(child)


def _odf_row(row):
    """a table row's cell texts, repeated cells expanded up to
    SHEET_MAX_COLS; how often the row repeats; whether a value lies past
    the column cap."""
    cells = []
    for cell in row:
        if _local(cell.tag) not in ("table-cell", "covered-table-cell"):
            continue
        # the paragraphs hold the value as displayed (a date as written, 45%)
        text = " ".join(t for p in cell if _local(p.tag) in ("p", "h") and (t := _odf_text(p))) \
            or _attr(cell, "value") or _attr(cell, "date-value") or _attr(cell, "boolean-value") or ""
        repeat = _count(_attr(cell, "number-columns-repeated"))
        cells.extend([text] * min(repeat, SHEET_MAX_COLS + 1 - len(cells)))
        if len(cells) > SHEET_MAX_COLS:
            break
    return cells[:SHEET_MAX_COLS], _count(_attr(row, "number-rows-repeated")), any(cells[SHEET_MAX_COLS:])


def _odf_text(el):
    parts = []
    _odf_walk(el, parts)
    return _lines("".join(parts))


def _odf_walk(el, parts):
    tag = _local(el.tag)
    if tag in ("s", "tab"):
        parts.append(" ")
    elif tag == "line-break":
        parts.append("\n")
    if tag in _ODF_SKIP:
        return
    if el.text:
        parts.append(el.text)
    for child in el:
        _odf_walk(child, parts)
        if child.tail:
            parts.append(child.tail)  # the text after a span belongs to its parent, skipped child or not


# -- epub

def _epub(zf, out, notes):
    container = _tree(zf, "META-INF/container.xml")
    package = next((el.get("full-path") for el in container.iter()
                    if _local(el.tag) == "rootfile" and el.get("full-path")), None)
    if not package:
        raise DocumentError("META-INF/container.xml names no package file: not an epub")
    opf = _tree(zf, package)
    out.title = next((" ".join((el.text or "").split()) for el in opf.iter() if _local(el.tag) == "title"), "")
    folder = posixpath.dirname(package)
    hrefs = {el.get("id"): el.get("href") for el in opf.iter() if _local(el.tag) == "item"}
    seen = _Once(notes, "chapter")
    left = EPUB_MAX_BYTES
    for el in opf.iter():
        if _local(el.tag) != "itemref":
            continue
        href = hrefs.get(el.get("idref"))
        name = href and posixpath.normpath(posixpath.join(folder, unquote(href.split("#")[0])))
        if not name or name not in zf.NameToInfo:
            notes.append(f"chapter {el.get('idref')!r} is missing from the archive")
            continue
        if seen.again(name, repr(el.get("idref"))):
            continue
        left -= zf.getinfo(name).file_size
        if left < 0:
            notes.append(f"chapters from {el.get('idref')!r} on not read: past {EPUB_MAX_BYTES:,} bytes of chapters")
            return
        out.add(visible_text(decode_html(_read(zf, name), "application/xhtml+xml")))


# -- csv

def _csv(body, out, notes, content_type):
    body.seek(0)  # as _open_zip: the file may come positioned where its writer stopped
    raw = body.read(CSV_MAX_BYTES + 1)
    if len(raw) > CSV_MAX_BYTES:
        # cut at a line end, so the last row and a multi-byte character stay
        # whole; one line past the cap is cut where the cap falls
        raw = raw[:raw.rfind(b"\n", 0, CSV_MAX_BYTES) + 1 or CSV_MAX_BYTES]
        notes.append(f"the first {CSV_MAX_BYTES >> 20} mb read")
    # the response's own type, so a declared charset decides; the 2026-10-31
    # copy passed "text/csv" and fell to a guess for windows-1252 files
    text = decode_html(raw, content_type)
    sample = text[:8192]
    sample = sample[:sample.rfind("\n") + 1] or sample
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel  # one column, or no delimiter stands out: a comma reads it as well as any
    rows, wide = _Rows(out), False
    reader = csv.reader(io.StringIO(text), dialect)
    try:
        for row in reader:
            if not any(row):
                continue
            wide = wide or len(row) > SHEET_MAX_COLS
            if not rows.add(row[:SHEET_MAX_COLS]):
                break
    except csv.Error as e:
        if not rows.rows:
            raise DocumentError(f"csv: {e} (an unclosed quote?)") from e
        # one cell past csv's field limit threw away every row read before
        # it (review 2026-11-25). the limit stays: field_size_limit is
        # process-wide, and what follows a broken field is misread anyway
        notes.append(f"rows from line {reader.line_num:,} on not read: {e}")
    block, shown = rows.block()
    if rows.more:
        notes.append(f"the first {shown:,} rows")
    if wide:
        notes.append(f"the first {SHEET_MAX_COLS} columns")
    out.add(block if rows.rows else "")


# -- xps and oxps

def _xps(zf, out, notes):
    """an xps or openxps document page by page: the text of its glyph runs,
    a run on the line of the one before joined with a space."""
    seen = _Once(notes, "page")
    elements = 0
    for number, name in enumerate(_xps_pages(zf), 1):
        if name not in zf.NameToInfo:
            notes.append(f"page {number} is missing from the archive")
            continue
        if seen.again(name, number):
            continue
        lines, last_y = [], None
        for event, el, parents in _events(zf, name):
            if event != "end":
                continue
            elements += 1
            if _local(el.tag) == "Glyphs":
                text = (el.get("UnicodeString") or "").removeprefix("{}")  # "{}" escapes a string that starts with {
                y = el.get("OriginY")
                if text.strip():
                    if lines and y == last_y:
                        lines[-1] += " " + text.strip()
                    else:
                        lines.append(text.strip())
                last_y = y
            if parents:
                del parents[-1][:]
        out.add(f"## page {number}\n" + "\n".join(lines))
        if elements > DECK_MAX_ELEMENTS:
            notes.append(f"pages after {number} not read: the pages came to {elements:,} xml elements, past the cap "
                         f"of {DECK_MAX_ELEMENTS:,}")
            return


def _xps_pages(zf):
    """the fixed pages of an xps package in reading order: the document
    sequence its root relationship names, each document's pages in turn."""
    seq = None
    if "_rels/.rels" in zf.NameToInfo:
        seq = next((_xps_part("_rels/.rels", rel.get("Target") or "") for rel in _tree(zf, "_rels/.rels")
                    if (rel.get("Type") or "").endswith("/fixedrepresentation")), None)
    seq = seq if seq in zf.NameToInfo else next((n for n in zf.NameToInfo if n.lower().endswith(".fdseq")), None)
    if seq is None:
        raise DocumentError("no fixed document sequence: not an xps document")
    pages = []
    for ref in _tree(zf, seq).iter():
        if _local(ref.tag) != "DocumentReference":
            continue
        document = _xps_part(seq, ref.get("Source") or "")
        if document not in zf.NameToInfo:
            raise DocumentError(f"{document} is missing from the archive")
        pages += [_xps_part(document, el.get("Source") or "") for el in _tree(zf, document).iter()
                  if _local(el.tag) == "PageContent"]
    return pages


def _xps_part(base, source):
    """a part name `source` names, relative to the part `base` unless absolute;
    a relationship part's base is the folder its _rels/ sits in."""
    source = unquote(source)
    if source.startswith("/"):
        return source.lstrip("/")
    folder = posixpath.dirname(base)
    if folder.endswith("_rels"):
        folder = posixpath.dirname(folder)
    return posixpath.normpath(posixpath.join(folder, source))


# -- iwork: pages, numbers, keynote ------------------------------------------------

# what the archives (.iwa) of one iwork 2013 document unpack to in all
IWORK_MAX_BYTES = 64 << 20
# the protobuf message types of iwork 2013 and later that hold text, as the
# apps register them (the same in pages 5, numbers 3 and keynote 6 files,
# 2026-11-28): a text storage (TSWP.StorageArchive), its text in field 3; a
# numbers sheet (TN.SheetArchive), its name in field 1, its drawables in 2;
# a table (TST.TableModelArchive), its name in field 8; a table's data list
# (TST.TableDataList), its kind in field 1 (1: strings) and its entries in
# field 3, each one's key in field 1 and string in field 3. the cells: a
# sheet's drawable (TST.TableInfoArchive) names its table in field 2; the
# table's rows and columns are its fields 6 and 7, its TST.DataStore field
# 4, which holds the TST.TileStorage (field 3: tiles, each an id and a
# reference, and the rows a tile holds), the string list (field 4) and the
# rich-text list (field 17, each entry's payload in field 9, a
# TST.RichTextPayloadArchive whose field 1 names the storage); a TST.Tile's
# rows are its field 5. numbers-parser's protos and type mapping (mit
# licence) and sheetjs's notes on the iwa format, checked against
# numbers-parser's test documents on 2026-11-29. 6201 is registered as a
# TST.TableDataList too
_IWA_STORAGE, _IWA_SHEET, _IWA_TABLE, _IWA_LIST = 2001, 2, 6001, 6005
_IWA_TABLE_INFO, _IWA_TILE, _IWA_SEGMENT, _IWA_RICH = 6000, 6002, 6011, 6218
_IWA_LISTS = (_IWA_LIST, 6201)
_IWA_KEPT = {_IWA_TABLE_INFO, _IWA_TABLE, _IWA_TILE, *_IWA_LISTS, _IWA_SEGMENT, _IWA_RICH}
# a cell's fields before numbers 5 ("pre-bnc", cell versions 0 to 4): each
# (bit of its flags, bytes, the version it came with), in the order stored;
# the format ids after them hold no value (sheetjs's notes)
_IWA_OLD_FIELDS = ((0x2, 4, 0), (0x80, 4, 0), (0x400, 4, 2), (0x800, 4, 2), (0x4, 4, 0), (0x8, 4, 0), (0x100, 4, 0),
                   (0x200, 4, 0), (0x1000, 4, 0), (0x2000, 4, 2), (0x10, 4, 0), (0x20, 8, 0), (0x40, 8, 0))
# version 5 stores its fields in the order of their bits: a decimal128, a
# double, a date's seconds, a string's key, a rich text's key, then 4-byte
# ids up to the formats: styles, formula, control, error, suggestion, then
# the keys of its number (0x2000) and currency (0x4000) formats in the
# table's format list (numbers-parser's Cell._from_storage)
_IWA_NEW_FIELDS = ((0x1, 16), (0x2, 8), (0x4, 8), (0x8, 4), (0x10, 4),
                   *((1 << bit, 4) for bit in range(5, 15)))
# a number format's kinds (TSK.FormatStructArchive field 1) shown as numbers
# shows them; numbers-parser's FormatType
_IWA_DECIMAL, _IWA_CURRENCY, _IWA_PERCENT = 256, 257, 258
# its decimal_places when the number shows as many as it has
_IWA_AUTO_PLACES = 253
# the digits a shaped number may hold: 40 before the point and 30 after
_SHAPED = Context(prec=80, rounding=ROUND_HALF_UP)
# the symbols numbers writes for currency codes in english (numbers-parser's
# CURRENCY_SYMBOLS); any other code is written before the number
_CURRENCY_SYMBOLS = {"AUD": "A$", "BRL": "R$", "CAD": "CA$", "CNY": "CN¥", "EUR": "€", "GBP": "£", "HKD": "HK$",
                     "ILS": "₪", "INR": "₹", "JPY": "JP¥", "KRW": "₩", "MXN": "MX$", "NZD": "NZ$", "THB": "฿",
                     "TWD": "NT$", "USD": "$", "VND": "₫", "XAF": "FCFA", "XCD": "EC$", "XOF": "CFA", "XPF": "CFPF"}
# iwork's dates count seconds from 2001-01-01, in the 2009 format too
_IWORK_EPOCH = datetime(2001, 1, 1)
# archives of styles and of master slides, whose storages hold placeholder
# text ("Title Text", "Body Level One")
_IWA_SKIP = ("MasterSlide", "Stylesheet")
# what a text storage holds besides text: an attachment's place (a picture,
# a footnote's mark), the paragraph and line separators, and control
# characters for breaks (a section's \x05 in a pages 5 proposal, 2026-11-28)
_IWA_MARKS = {**dict.fromkeys(range(32), "\n"), 0: None, 9: " ", 0xFFFC: None, 0x2028: "\n", 0x2029: "\n"}
# the parts of an iwork 2009 index whose paragraphs are no text of the
# document: styles, master slides, a template's placeholder text
_IWORK09_SKIP = {"stylesheet", "anon-styles", "master-slide", "ghost-text"}


def _iwork(zf, out, notes, nested=False):
    """an iwork document (pages, numbers, keynote): from 2013 on, the text
    storages of its archives in the order stored, each keynote slide's under
    the slide archive's name, and each table with its cells; the 2009
    format by its index.xml or index.apxl. its notes are cut to NOTES_MAX."""
    names = zf.namelist()
    inner = next((n for n in names if posixpath.basename(n) == "Index.zip"), None)
    if inner is not None and not nested:
        # a package folder zipped whole keeps its archives in a zip of their
        # own, read one level down only: a zip can hold itself
        with _open_zip(io.BytesIO(_read(zf, inner))) as index:
            _iwork(index, out, notes, nested=True)
        return
    archives = [n for n in names if n.endswith(".iwa") and not any(s in posixpath.basename(n) for s in _IWA_SKIP)]
    index = next((n for n in names if posixpath.basename(n) in ("index.xml", "index.apxl")), None)
    if not archives and index is None:
        raise DocumentError("an iwork package without its index (Index/*.iwa, index.xml or index.apxl)")
    start = len(notes)
    try:
        if archives:
            _iwa_document(zf, archives, out, notes)
        else:
            _iwork09(zf, index, out, notes)
    finally:
        _capped(notes, start)


def _iwa_document(zf, archives, out, notes):
    """the text storages in the order stored, then each table with its cells
    (a numbers sheet's under the sheet's name, in the sheet's order), then
    what is not shown with a table: the other sheets' names, the names of
    tables whose cells are not read and the strings of their cells. the
    storages of a table's archives (Tables/) are rich-text cells, shown in
    their cells; those of a table not read are listed with its strings."""
    # `objects`: id -> (type, message, what the listing needs, parsed while the archive's errors are caught),
    # by id for the references; `stored` in the order stored, for the listing
    ends = min(out.ends, monotonic() + DOCUMENT_DEADLINE_S)
    left, blocks, objects, stored, sheets = IWORK_MAX_BYTES, [], {}, [], []
    for name in archives:
        try:
            stream = _iwa(_read(zf, name), left)
            left -= len(stream)
            texts, kept, found = [], {}, []
            for ident, kind, message in _iwa_messages(stream):
                if kind == _IWA_STORAGE:
                    text = _lines("".join(_proto_strings(message, 3)).translate(_IWA_MARKS))
                    if text:
                        texts.append((ident, text))
                elif kind == _IWA_SHEET:
                    found.append((next(iter(_proto_strings(message, 1)), ""),
                                  [_proto_int(ref, 1) for ref in _proto_fields(message, 2)]))
                elif kind in _IWA_KEPT and ident not in kept:  # an object's first message is the object
                    kept[ident] = (kind, message, _iwa_summary(kind, message))
        except DocumentError as e:
            notes.append(f"{name}: {e}")
            continue
        blocks.append((name, texts))
        for ident, value in kept.items():
            objects.setdefault(ident, value)
            stored.append((ident, *value))
        sheets += found
    storages = {ident: text for _, texts in blocks for ident, text in texts}
    for name, texts in blocks:
        stem = posixpath.splitext(posixpath.basename(name))[0]
        if texts and "/Tables/" not in f"/{name}":
            texts = [text for _, text in texts]
            out.add(f"## {stem}\n" + "\n".join(texts) if stem.startswith("Slide") else "\n\n".join(texts))
    shown, used = _iwa_tables(objects, sheets, storages, out, notes, ends)
    names = [sheet for sheet, _ in sheets if sheet and sheet not in shown]
    if names:
        out.add("## sheets\n" + "\n".join(names))
    unread = [summary for ident, kind, _, summary in stored if kind == _IWA_TABLE and ident not in used]
    if unread:
        out.add("## tables\n" + "\n".join(unread))
    strings = [s for ident, kind, _, summary in stored if kind in _IWA_LISTS and ident not in used for s in summary or ()]
    strings += [text for name, texts in blocks if "/Tables/" in f"/{name}" for ident, text in texts if ident not in used]
    if strings:
        out.add("## text in the tables' cells\n" + "\n".join(strings))


def _iwa_summary(kind, message):
    """what the listing needs of an object: a table's name, the table a
    drawable shows, a string list's strings; None for the rest."""
    if kind == _IWA_TABLE:
        return next(iter(_proto_strings(message, 8)), "?")
    if kind == _IWA_TABLE_INFO:
        return _iwa_ref(message, 2)
    if kind in _IWA_LISTS and _proto_int(message, 1) == 1:
        return [_lines(s) for entry in _proto_fields(message, 3) for s in _proto_strings(entry, 3)]
    return None


def _iwa_tables(objects, sheets, storages, out, notes, ends):
    """add each table with its cells to `out`: those a numbers sheet names
    first, in its order, then the others as stored, until the cells read
    come to BOOK_MAX_ELEMENTS or the clock reaches `ends`. (the names of the
    sheets shown, the ids of the tables, lists and storages read)."""
    order, placed = [], set()
    for sheet, refs in sheets:
        for ref in refs:
            kind, _, table = objects.get(ref, (None, b"", None))
            if kind == _IWA_TABLE_INFO and objects.get(table, (None,))[0] == _IWA_TABLE and table not in placed:
                placed.add(table)
                order.append((sheet, table))
    order += [("", ident) for ident, (kind, _, _) in objects.items() if kind == _IWA_TABLE and ident not in placed]
    reading, shown, used = _IwaTables(objects, storages, ends, notes), set(), set()
    for number, (sheet, ident) in enumerate(order):
        _, model, name = objects[ident]
        label = _cut(name, NOTE_NAME_CHARS)
        if reading.spent >= BOOK_MAX_ELEMENTS or monotonic() > ends:
            later = [repr(_cut(objects[t][2], NOTE_NAME_CHARS)) for _, t in order[number:number + NOTES_MAX]]
            more = f" and {len(order) - number - NOTES_MAX:,} more" if len(order) - number > NOTES_MAX else ""
            why = (f"the tables before came to {reading.spent:,} cells, past the cap of {BOOK_MAX_ELEMENTS:,}"
                   if reading.spent >= BOOK_MAX_ELEMENTS else "out of time")
            notes.append(f"tables not read: {', '.join(later)}{more} ({why})")
            break
        rows = _Rows(out, f"## {sheet}: {name}\n" if sheet else f"## {name}\n")
        try:
            height = _proto_int(model, 6) or 0
            wide, parts, broken, stop = reading.cells(model, rows, repr(label))
        except DocumentError as e:
            notes.append(f"table {label!r}: its cells are not read: {e}")
            continue
        used |= {ident, *parts}
        shown.add(sheet)
        block, rows_shown = rows.block()
        if wide:
            notes.append(f"table {label!r}: the first {SHEET_MAX_COLS} columns")
        if broken:
            notes.append(f"table {label!r}: {broken[0]:,} cells not read ({broken[1]})")
        if rows.more:
            notes.append(f"table {label!r}: the first {rows_shown:,} rows of {height:,}")
        elif stop:
            notes.append(f"table {label!r}: the first {rows_shown:,} rows of {height:,} ({stop})")
        out.add(block)
        if rows.more:
            raise _Full
    return shown, used


class _IwaTables:
    """what the tables of one document share while they are read: each tile
    and segment is followed once a document, as a tile list named one tile
    1,000 times and tables can share one (review 2026-11-29: 70 s for 7.9
    kb), a tile named again noted (_Once); each list's entries are parsed
    once, its fault kept; every tile reference and row slot counts against
    BOOK_MAX_ELEMENTS (`spent`), and the clock's `ends` is kept."""

    def __init__(self, objects, storages, ends, notes):
        self.objects, self.storages, self.ends = objects, storages, ends
        self.tiles, self.segments, self.lists, self.riches, self.spent = _Once(notes, "table"), set(), {}, {}, 0
        self.formats = {}

    def _once(self, cache, ident, make):
        if ident not in cache:
            try:
                cache[ident] = make()
            except DocumentError as e:
                cache[ident] = e
        if isinstance(cache[ident], DocumentError):
            raise DocumentError(str(cache[ident]))
        return cache[ident]

    def _object(self, ident):
        return self.objects.get(ident, (None, b"", None))[:2]

    def entries(self, ident):
        """key -> entry of a table's data list, its segments' too
        (TST.TableDataListSegment)."""
        def make():
            kind, message = self._object(ident)
            if kind not in _IWA_LISTS:
                return {}
            entries = _proto_fields(message, 3)
            for ref in _proto_fields(message, 4):
                segment = _proto_int(ref, 1)
                kind, part = self._object(segment)
                if kind == _IWA_SEGMENT and segment not in self.segments:
                    self.segments.add(segment)
                    entries += _proto_fields(part, 3)
            return {_proto_int(entry, 1): entry for entry in entries}
        return self._once(self.lists, ident, make)

    def shapes(self, ident):
        """key -> _IwaShape of each number format in a table's format list
        that changes how a number shows."""
        def make():
            return {key: shape for key, entry in self.entries(ident).items() if (shape := _iwa_shape(entry))}
        return self._once(self.formats, ident, make)

    def rich(self, ident):
        """key -> the storage of each rich text in a table's rich-text list."""
        def make():
            out = {}
            for key, entry in self.entries(ident).items():
                kind, payload = self._object(_iwa_ref(entry, 9))
                if kind == _IWA_RICH:
                    out[key] = _iwa_ref(payload, 1)
            return out
        return self._once(self.riches, ident, make)

    def cells(self, model, rows, label):
        """a table's cells into `rows` (_Rows) row by row, `label` its name
        for a note: (whether a value lies past SHEET_MAX_COLS; the ids of the
        lists and storages used; (cells whose storage did not decode, the
        first one's fault) or None; why the reading stopped before the
        table's end, or ""). the cells of
        a row are in its tile's buffer at the offsets it lists, -1 for an
        empty one; numbers 5 and later keep a second pair of them ("bnc",
        cell version 5), which the row's storage version (field 5) says is
        the one read."""
        store = next(iter(_proto_fields(model, 4)), None)
        tiles = next(iter(_proto_fields(store, 3)), None) if store is not None else None
        if tiles is None:
            raise DocumentError("it has no cell storage")
        height, columns = _proto_int(model, 6) or 0, _proto_int(model, 7) or 0
        width = min(columns, SHEET_MAX_COLS)
        size = _proto_int(tiles, 2) or 256  # rows a tile holds
        lists = _iwa_ref(store, 4), _iwa_ref(store, 17), _iwa_ref(store, 22)
        strings, rich, shapes = self.entries(lists[0]), self.rich(lists[1]), self.shapes(lists[2])
        found = []
        for tile in _proto_fields(tiles, 1):
            self.spent += 1
            ident = _iwa_ref(tile, 2)
            kind, message = self._object(ident)
            if kind != _IWA_TILE:
                raise DocumentError(f"its tile {_proto_int(tile, 1)} is missing")
            if not self.tiles.again(ident, label):
                found.append((_proto_int(tile, 1) or 0, message))
        wide, broken, used = False, None, {*lists, *rich.values()}
        for number, message in sorted(found, key=lambda tile: tile[0]):
            for info in sorted(_proto_fields(message, 5), key=lambda info: _proto_int(info, 1) or 0):
                if self.spent >= BOOK_MAX_ELEMENTS:
                    return wide, used, broken, (f"the tables came to {self.spent:,} cells, past the cap of "
                                                f"{BOOK_MAX_ELEMENTS:,}")
                if monotonic() > self.ends:
                    return wide, used, broken, "out of time"
                self.spent += 1
                if number * size + (_proto_int(info, 1) or 0) >= height:
                    continue
                bnc = (_proto_int(info, 5) or 0) >= 5 and bool(_proto_fields(info, 6))
                buffer = next(iter(_proto_fields(info, 6 if bnc else 3)), b"")
                offsets = next(iter(_proto_fields(info, 7 if bnc else 4)), b"")
                scale = 4 if bnc and _proto_int(info, 8) == 1 else 1  # has_wide_offsets
                window = offsets[:2 * width]
                starts = [o * scale if o >= 0 else -1 for o in array("h", window[:len(window) // 2 * 2])]
                self.spent += len(starts)
                # a cell runs to the next cell's start; the last one read, to the buffer's end, as its fields
                # say where it stops
                ends, end = [], len(buffer)
                for start in reversed(starts):
                    ends.append(end)
                    end = start if start >= 0 else end
                cells = []
                for start, stop in zip(starts, reversed(ends)):
                    try:
                        cells.append(_iwa_cell(buffer[start:stop], strings, rich, self.storages, shapes)
                                     if start >= 0 else "")
                    except DocumentError as e:
                        # one cell of a storage this reader does not know leaves the table's other cells
                        cells.append("")
                        broken = (broken[0] + 1, broken[1]) if broken else (1, str(e))
                more = offsets[2 * width:2 * columns]
                wide = wide or any(o >= 0 for o in array("h", more[:len(more) // 2 * 2]))
                if any(cells) and not rows.add(cells):
                    return wide, used, broken, ""
        return wide, used, broken, ""


def _iwa_ref(message, number):
    """the object id a TSP.Reference in field `number` names, or None."""
    return next((_proto_int(ref, 1) for ref in _proto_fields(message, number)), None)


def _iwa_cell(data, strings, rich, storages, shapes=None):
    """a cell's value as text, from its storage (sheetjs's notes; checked
    on numbers-parser's test documents, 2026-11-29): a version byte, the
    cell's type, flags that say which fields follow. a type this reader does
    not know shows as empty. a number shows as its decimal, currency or
    percent format in `shapes` (key -> _IwaShape) has it."""
    if len(data) < 8:
        raise DocumentError(f"a cell of {len(data)} bytes, shorter than its header")
    version, values = data[0], {}
    if version == 5:
        kind, flags, at = data[1], int.from_bytes(data[8:12], "little"), 12
        fields = _IWA_NEW_FIELDS
        names = (0x1, 0x2, 0x4, 0x8, 0x10)
    elif version <= 4:
        kind = data[2] if version < 4 else data[1]
        flags = int.from_bytes(data[4:6] if version < 2 else data[4:8], "little")
        at = 8 if version < 2 else 12
        fields = ((mask, size) for mask, size, since in _IWA_OLD_FIELDS if version >= since)
        names = (None, 0x20, 0x40, 0x10, 0x200)
    else:
        raise DocumentError(f"a cell of storage version {version}, which is not read")
    for mask, size in fields:
        if flags & mask:
            values[mask] = data[at:at + size]
            at += size
    if at > len(data):
        raise DocumentError(f"a cell of {len(data)} bytes whose fields run to byte {at}")
    decimal, double, seconds, string, rich_key = (values.get(name) for name in names)
    if kind in (2, 10):  # a number; 10, a currency
        text = _iwork_decimal(decimal) if decimal else _iwork_number(struct.unpack("<d", double)[0]) if double else ""
        # a currency or percent cell showed its raw value, 0.12345 for 12.35 % (2026-11-30)
        key = (values.get(0x4000) or values.get(0x2000)) if version == 5 and text else None
        shape = (shapes or {}).get(int.from_bytes(key, "little")) if key else None
        return _iwork_shaped(text, shape) if shape else text
    if kind == 3 and string:
        entry = strings.get(int.from_bytes(string, "little"))
        return _lines(next(iter(_proto_strings(entry, 3)), "")) if entry is not None else ""
    if kind == 5 and seconds:
        return _iwork_date(struct.unpack("<d", seconds)[0])
    if kind == 6 and double:
        return "TRUE" if struct.unpack("<d", double)[0] > 0 else "FALSE"
    if kind == 7 and double:  # a duration in seconds
        try:
            return str(timedelta(seconds=struct.unpack("<d", double)[0]))
        except (OverflowError, ValueError):
            return _iwork_number(struct.unpack("<d", double)[0])
    if kind == 8:
        return "#ERROR"
    if kind == 9 and rich_key:
        return storages.get(rich.get(int.from_bytes(rich_key, "little")), "")
    return ""


class _IwaShape(NamedTuple):
    """what a number format shows (_iwa_shape): its kind (_IWA_DECIMAL,
    _IWA_CURRENCY, _IWA_PERCENT), its decimal places (None: as many as it
    has), the text before the number, thousands separators, and whether a
    negative number stands in parentheses."""
    kind: int
    places: int | None
    symbol: str
    thousands: bool
    parens: bool


def _iwa_shape(entry):
    """the number format of a format list's entry (field 6, a
    TSK.FormatStructArchive) as an _IwaShape: decimal, currency and percent
    formats with their decimal places, thousands separators, currency
    symbol and negative style (2 and 3, and an accounting currency, in
    parentheses; 1, red, keeps its minus, which text cannot colour); None
    for the other kinds, whose numbers show as they are."""
    shape = next(iter(_proto_fields(entry, 6)), None)
    kind = _proto_int(shape, 1) if shape is not None else None
    if kind not in (_IWA_DECIMAL, _IWA_CURRENCY, _IWA_PERCENT):
        return None
    places, symbol, accounting = _proto_int(shape, 2), "", bool(_proto_int(shape, 6))
    if kind == _IWA_CURRENCY:
        code = next(iter(_proto_strings(shape, 3)), "")
        symbol = _CURRENCY_SYMBOLS.get(code, f"{code} " if code else "") + " " * accounting
    return _IwaShape(kind, places if places is not None and places < _IWA_AUTO_PLACES else None, symbol,
                     bool(_proto_int(shape, 5)), _proto_int(shape, 4) in (2, 3) or (kind == _IWA_CURRENCY and accounting))


def _iwork_shaped(text, shape):
    """a number's text as its _IwaShape shows it: rounded half away from
    zero to its places, or to the 15 significant digits numbers shows. the
    'standard format' test document of numbers-parser shows numbers so
    (2026-11-30)."""
    try:
        number = Decimal(text) * (100 if shape.kind == _IWA_PERCENT else 1)
    except InvalidOperation:
        return text
    if not number.is_finite() or abs(number.adjusted()) > 40:
        return text
    if shape.places is not None:
        # python's default 28 digits refused a big number at 10 places (numbers-parser's
        # formula-decode-debug.numbers, 2026-11-30)
        number = number.quantize(Decimal(1).scaleb(-min(shape.places, 30)), context=_SHAPED)
    elif number:
        number = number.quantize(Decimal(1).scaleb(number.adjusted() - 14), context=_SHAPED)
        number = number.quantize(Decimal(1), context=_SHAPED) if number == number.to_integral() else number.normalize(
            _SHAPED)
    sign, number = number < 0, abs(number)
    written = (f"{number:,f}" if shape.thousands else f"{number:f}") + ("%" if shape.kind == _IWA_PERCENT else "")
    if sign and shape.parens:
        return f"{shape.symbol}({written})"
    return f"{shape.symbol}{'-' if sign else ''}{written}"


def _iwork_decimal(raw):
    """an ieee 754 decimal128 as numbers stores a number: its coefficient's
    113 bits, a 14-bit exponent biased by 0x1820 (numbers-parser's
    _unpack_decimal128), written out without rounding."""
    exp = (((raw[15] & 0x7F) << 7) | (raw[14] >> 1)) - 0x1820
    digits = str(int.from_bytes(raw[:14], "little") | (raw[14] & 1) << 112)
    sign = "-" if raw[15] & 0x80 and digits != "0" else ""
    if not -40 < exp < 40:
        return f"{sign}{digits}e{exp}"
    if exp >= 0:
        return sign + digits + "0" * exp if digits != "0" else "0"
    digits = digits.rjust(1 - exp, "0")
    whole, fraction = digits[:exp], digits[exp:].rstrip("0")
    return sign + whole + (f".{fraction}" if fraction else "")


def _iwork_number(value):
    """a number written as a float (a double, or an iwork 2009 cell's text):
    a whole one without its .0, others as python writes them shortest
    (-97.400000000000006 as -97.4); the text as written when it is none."""
    try:
        number = float(value)
    except ValueError:
        return str(value)
    return str(int(number)) if number.is_integer() and abs(number) < 1e15 else repr(number)


def _iwork_date(seconds):
    """seconds since 2001-01-01 as an iso date, with its time unless it is
    midnight; the value as written past python's dates."""
    try:
        moment = _IWORK_EPOCH + timedelta(seconds=round(float(seconds)))
    except (ValueError, OverflowError):
        return str(seconds)
    return moment.date().isoformat() if moment.time() == datetime.min.time() else moment.isoformat(" ")


def _iwa(data, limit):
    """the protobuf stream an .iwa archive holds: chunks of a 0 byte, a
    3-byte little-endian length and snappy data, unpacked to `limit` bytes
    at most."""
    out, pos = bytearray(), 0
    while pos < len(data):
        if data[pos] != 0 or pos + 4 > len(data):
            raise DocumentError(f"no snappy chunk at byte {pos:,}")
        end = pos + 4 + int.from_bytes(data[pos + 1:pos + 4], "little")
        out += _snappy(data[pos + 4:end], limit - len(out))
        pos = end
    return bytes(out)


def _snappy(data, limit):
    """snappy's raw format (google's format_description.txt): the length
    unpacked, then literals and copies of what came before."""
    size, pos = _varint(data, 0)
    if size > limit:
        raise DocumentError(f"snappy data of {size:,} bytes unpacked, past the {IWORK_MAX_BYTES:,} read in all")
    out = bytearray()
    while pos < len(data):
        tag = data[pos]
        pos += 1
        if not tag & 3:
            length = tag >> 2
            if length >= 60:
                width = length - 59
                length = int.from_bytes(data[pos:pos + width], "little")
                pos += width
            out += data[pos:pos + length + 1]
            pos += length + 1
        else:
            if tag & 3 == 1:
                length, offset = 4 + ((tag >> 2) & 7), ((tag >> 5) << 8) | (data[pos] if pos < len(data) else 0)
                pos += 1
            else:
                width = 2 if tag & 3 == 2 else 4
                length, offset = (tag >> 2) + 1, int.from_bytes(data[pos:pos + width], "little")
                pos += width
            if not 0 < offset <= len(out):
                raise DocumentError("broken snappy data: a copy from before the start")
            piece = out[-offset:]
            # a copy longer than its offset repeats what it copies
            out += (piece * (length // offset + 1))[:length]
        if len(out) > size:
            raise DocumentError("broken snappy data: it unpacks past its stated length")
    if len(out) != size:
        raise DocumentError("broken snappy data: it ends before its stated length")
    return out


def _varint(data, pos):
    """a protobuf varint at `pos`: (its value, where the next field starts)."""
    value = 0
    for shift in range(0, 70, 7):
        if pos >= len(data):
            raise DocumentError("broken protobuf data: a number runs past the end")
        byte = data[pos]
        pos += 1
        value |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return value, pos
    raise DocumentError("broken protobuf data: a number of more than ten bytes")


def _iwa_messages(stream):
    """(object id, type, message) of each message an .iwa stream holds: a
    length and an ArchiveInfo (the object's id in field 1, its MessageInfos
    in field 2, each a type in field 1 and a length in field 3), then the
    messages."""
    pos = 0
    while pos < len(stream):
        length, pos = _varint(stream, pos)
        info, pos = stream[pos:pos + length], pos + length
        ident = _proto_int(info, 1)
        for message_info in _proto_fields(info, 2):
            kind, length = _proto_int(message_info, 1), _proto_int(message_info, 3) or 0
            if pos + length > len(stream):
                raise DocumentError("broken protobuf data: a message runs past the archive's end")
            yield ident, kind, stream[pos:pos + length]
            pos += length


def _proto(message):
    """(field number, wire type, value) of each field of a protobuf message:
    an int for a varint, bytes for the rest."""
    pos = 0
    while pos < len(message):
        key, pos = _varint(message, pos)
        wire = key & 7
        if wire == 0:
            value, pos = _varint(message, pos)
        elif wire in (1, 5):
            value, pos = message[pos:pos + (8 if wire == 1 else 4)], pos + (8 if wire == 1 else 4)
        elif wire == 2:
            length, pos = _varint(message, pos)
            value, pos = message[pos:pos + length], pos + length
        else:
            raise DocumentError(f"broken protobuf data: wire type {wire}")
        if pos > len(message):
            raise DocumentError("broken protobuf data: a field runs past its message")
        yield key >> 3, wire, value


def _proto_fields(message, number):
    return [value for field, wire, value in _proto(message) if field == number and wire == 2]


def _proto_strings(message, number):
    return [value.decode("utf-8", "replace") for value in _proto_fields(message, number)]


def _proto_int(message, number):
    return next((value for field, wire, value in _proto(message) if field == number and wire == 0), None)


def _iwork09(zf, index, out, notes):
    """an iwork 2009 document by its index (index.xml: pages, numbers;
    index.apxl: keynote): its paragraphs in order, each keynote slide's
    under "## slide N", each table with its cells where it stands (a
    numbers sheet's under the sheet's name; a slide's among its lines),
    without styles, master slides, a template's placeholder text and its
    sample tables. the open elements are kept as a stack and a count of
    each name, as an event's ancestors rebuilt for every event cost their
    depth each (review 2026-11-29: 240 levels of paragraphs in a cell)."""
    slide, lines, sheet, table = 0, [], "", None
    stack, open_ = [], Counter()
    for event, el, parents in _events(zf, index):
        tag = _local(el.tag)
        if event == "start":
            if stack:
                if tag == "workspace":  # a numbers sheet
                    sheet = _attr(el, "workspace-name") or ""
                elif tag == "tabular-model" and not open_["tabular-prototypes"]:
                    table = _Iwork09Table(out, sheet, _attr(el, "name") or "?")
                elif tag == "grid" and table is not None:
                    table.columns = _number(_attr(el, "numcols") or "") or 256
                    table.height = _number(_attr(el, "numrows") or "")
            stack.append(tag)
            open_[tag] += 1
            continue
        stack.pop()
        open_[tag] -= 1
        if not stack or open_["p"]:
            continue  # the root, or a paragraph's span or break: read with the paragraph
        if stack[-1] == "datasource" and table is not None:
            table.place(el)
        elif open_["datasource"]:
            continue  # within a cell: read with the cell
        elif tag == "tabular-model" and table is not None:
            block, full = table.end(notes)
            if open_["slide"]:
                lines.append(block)  # the slide's own text is added when the slide ends: the table goes with it
            else:
                out.add(block)
            if full:
                if lines:
                    out.add(f"## slide {slide + 1}\n" + "\n".join(lines))
                raise _Full
            table = None
        elif tag == "p" and not any(open_[part] for part in _IWORK09_SKIP) and not open_["tabular-prototypes"]:
            text = _lines(_iwork09_text(el))
            if text and open_["slide"]:
                lines.append(text)
            elif text:
                out.add(text)
        elif tag == "slide":
            slide += 1
            if lines:
                out.add(f"## slide {slide}\n" + "\n".join(lines))
            lines = []
        del parents[-1][:]


class _Iwork09Table:
    """an iwork 2009 table being read, its cells in the order stored, each
    placed by its move from the cell before (sf:ct, in rows 256 columns
    wide; one column on without it, past the last to the next row) or by
    its sf:col and sf:row, as libetonyek places them (mpl 2.0; checked on
    apache tika's testNumbers.numbers, 2026-11-29), its rows kept as they
    fit (_Rows)."""

    height: int | None  # the rows its sf:grid states (sf:numrows)

    def __init__(self, out, sheet, name):
        self.name = name
        self.rows = _Rows(out, f"## {sheet}: {name}\n" if sheet else f"## {name}\n")
        self.columns, self.height = 256, None
        self.col = self.row = self.current = 0
        self.cells, self.wide = {}, False

    def place(self, cell):
        col, row = _number(_attr(cell, "col") or ""), _number(_attr(cell, "row") or "")
        move = _number(_attr(cell, "ct") or "")
        if col is not None and row is not None:
            self.col, self.row = col, row
        elif move is not None:
            self.col += move
            self.row, self.col = self.row + self.col // 256, self.col % 256
        else:
            self.col += 1
            if self.col >= self.columns:
                self.col, self.row = 0, self.row + 1
        if self.row != self.current:
            self.flush()
            self.current = self.row
        if self.height is not None and self.row >= self.height:
            return
        text = _iwork09_value(cell)
        if text and self.col < SHEET_MAX_COLS:
            self.cells[self.col] = text
        self.wide = self.wide or (bool(text) and self.col >= SHEET_MAX_COLS)

    def flush(self):
        if self.cells and not self.rows.more:
            self.rows.add([self.cells.get(col, "") for col in range(max(self.cells) + 1)])
        self.cells = {}

    def end(self, notes):
        """(the table as a markdown table, whether the text is full)."""
        self.flush()
        block, shown = self.rows.block()
        name = _cut(self.name, NOTE_NAME_CHARS)
        if self.wide:
            notes.append(f"table {name!r}: the first {SHEET_MAX_COLS} columns")
        if self.rows.more:
            notes.append(f"table {name!r}: the first {shown:,} rows")
        return block, self.rows.more


def _iwork09_value(cell):
    """an iwork 2009 cell's value as text: a text cell's string (sf:ct's
    sfa:s) or its paragraphs; a number's, slider's or stepper's sf:v; a
    date's sf:cell-date, seconds since 2001-01-01; a duration's sf:du; a
    checkbox's sf:v; a formula's result (sf:r: rn, rb, rd, rt); a pop-up
    menu's chosen item. "" for an empty or covered cell."""
    tag = _local(cell.tag)
    if tag in ("t", "rt"):
        content = next((c for c in cell if _local(c.tag) == "ct"), None)
        if content is None:
            return ""
        text = _attr(content, "s") or _attr(content, "string")
        if text:
            return _lines(text)
        # the outermost paragraphs only, each walked once with what it holds: every paragraph of a nest walked
        # with its own subtree cost its depth squared (review 2026-11-29)
        return " ".join(t for p in _outermost(content, "p") if (t := _lines(_iwork09_text(p))))
    if tag in ("n", "rn", "sl", "st"):
        return _iwork_number(_attr(cell, "v") or "")
    if tag in ("d", "rd"):
        date = _attr(cell, "cell-date")
        return _iwork_date(date) if date else ""
    if tag == "du":
        return _iwork_number(_attr(cell, "du") or "")
    if tag in ("cb", "rb"):
        return "TRUE" if _iwork_number(_attr(cell, "v") or "0") not in ("0", "false") else "FALSE"
    if tag == "f":
        result = next((c for c in cell if _local(c.tag) == "r"), None)
        return next((_iwork09_value(c) for c in result), "") if result is not None else ""
    if tag == "pm":
        ref = next((_attr(c, "IDREF") for c in cell if _local(c.tag) == "proxied-cell-ref"), None)
        choices = next((c for c in cell if _local(c.tag) == "menu-choices"), None)
        if ref is None or choices is None:
            return ""
        return next((_iwork09_value(c) for c in choices if _attr(c, "ID") == ref), "")
    return ""


def _outermost(el, tag):
    """the elements named `tag` under `el` that no other such element holds,
    in order."""
    found = []
    for child in el:
        if _local(child.tag) == tag:
            found.append(child)
        else:
            found += _outermost(child, tag)
    return found


def _iwork09_text(el):
    """a paragraph's text: its spans' and links' text, breaks as lines, tabs
    as spaces, placeholder text left out."""
    parts = []
    _iwork09_walk(el, parts)
    return "".join(parts)


def _iwork09_walk(el, parts):
    tag = _local(el.tag)
    if tag in ("br", "lnbr", "pgbr", "sectbr", "layoutbr"):
        parts.append("\n")
    elif tag == "tab":
        parts.append(" ")
    if tag in _IWORK09_SKIP:
        return
    if el.text:
        parts.append(el.text)
    for child in el:
        _iwork09_walk(child, parts)
        if child.tail:
            parts.append(child.tail)  # the text after a skipped child is the paragraph's


# the most of such a file that is read: their text sits among pictures and
# attachments (hex in an rtf, base64 in an email or an mht)
WHOLE_MAX_BYTES = 32 << 20
# a notebook's json is parsed whole, at 24 to 39 times its size (fetch's
# JSON_SHARE measurement of 2026-10-30)
NOTEBOOK_MAX_BYTES = 16 << 20
# the characters of one cell output kept: a training log runs for pages
NOTEBOOK_OUTPUT_CHARS = 2000


def _whole(body, kind):
    cap = NOTEBOOK_MAX_BYTES if kind == "ipynb" else WHOLE_MAX_BYTES
    body.seek(0)
    data = body.read(cap + 1)
    if len(data) > cap:
        raise DocumentError(f"a {kind} file past {cap >> 20} mb, the most read")
    return data


# rtf destinations that hold no text of the document: fonts, colours,
# styles, its properties, pictures, embedded objects, field codes (a field's
# result is kept), bookmarks, index and contents entries, revision tables
_RTF_SKIP = {"fonttbl", "colortbl", "stylesheet", "info", "pict", "shppict", "nonshppict", "object", "objdata",
             "fldinst", "themedata", "colorschememapping", "datastore", "latentstyles", "listtable",
             "listoverridetable", "rsidtbl", "generator", "xmlnstbl", "mmathPr", "pgdsctbl", "filetbl", "revtbl",
             "userprops", "bkmkstart", "bkmkend", "xe", "tc", "do", "header", "headerl", "headerr", "headerf",
             "footer", "footerl", "footerr", "footerf", "listtext", "pntext"}
_RTF_TEXT = {"par": "\n", "line": "\n", "sect": "\n", "page": "\n", "tab": "\t", "cell": " | ", "nestcell": " | ",
             "row": "\n", "nestrow": "\n", "emdash": "\u2014", "endash": "\u2013", "bullet": "\u2022",
             "lquote": "\u2018", "rquote": "\u2019", "ldblquote": "\u201c", "rdblquote": "\u201d",
             "emspace": " ", "enspace": " ", "qmspace": " "}
_RTF_SYMBOLS = {b"~": " ", b"_": "-", b"-": "", b"\\": "\\", b"{": "{", b"}": "}"}
# a control word, a hex byte, a control symbol, a brace, a run of text, line ends
_RTF_TOKEN = re.compile(rb"\\([a-zA-Z]{1,32})(-?\d{1,10})? ?|\\'([0-9a-fA-F]{2})|\\(.)|([{}])|([^\\{}\r\n]+)|[\r\n]+",
                        re.S)
# windows font charsets (\fcharsetN) and their code pages
_RTF_CHARSETS = {0: "cp1252", 128: "cp932", 129: "cp949", 134: "gbk", 136: "cp950", 161: "cp1253", 162: "cp1254",
                 163: "cp1258", 177: "cp1255", 178: "cp1256", 186: "cp1257", 204: "cp1251", 222: "cp874",
                 238: "cp1250"}


def _rtf(data, out, notes, content_type):
    """an rtf file's text: paragraphs as lines, table cells joined by |, \\uN
    characters and \\'hh bytes decoded by the code page of their font's
    charset (else \\ansicpg's), pictures, objects and field codes left out."""
    if not data.lstrip().startswith(b"{\\rtf"):
        raise DocumentError("not an rtf file: it does not start with {\\rtf")
    default, fonts = "cp1252", {}
    state = {"skip": False, "uc": 1, "cp": None, "dest": ""}
    stack, chars, pending, fallback, font, size, pos, high = [], [], bytearray(), 0, None, 0, 0, None

    def flush():
        nonlocal size
        if pending:
            text = bytes(pending).decode(state["cp"] or default, "replace")
            pending.clear()
            if not state["skip"]:
                chars.append(text)
                size += len(text)

    def emit(text):
        nonlocal size
        flush()
        if not state["skip"]:
            chars.append(text)
            size += len(text)

    while pos < len(data) and size <= out.max_chars:
        m = _RTF_TOKEN.match(data, pos)
        if m is None:
            break  # a backslash at the very end
        pos = m.end()
        word, hexbyte, symbol, brace, run = m.group(1), m.group(3), m.group(4), m.group(5), m.group(6)
        if hexbyte is not None:
            if fallback:
                fallback -= 1
            elif not state["skip"]:
                pending.append(int(hexbyte, 16))
            continue
        if run is not None:
            if fallback:
                cut = min(fallback, len(run))
                fallback -= cut
                run = run[cut:]
            if run:
                emit(run.decode(state["cp"] or default, "replace"))
            continue
        flush()
        fallback = 0
        if brace == b"{":
            stack.append(dict(state))
            if len(stack) > XML_MAX_DEPTH:
                raise DocumentError(f"rtf groups nested deeper than {XML_MAX_DEPTH} levels")
        elif brace == b"}":
            if not stack:
                break  # the document's closing brace
            state = stack.pop()
        elif symbol is not None:
            if symbol == b"*":
                state["skip"] = True  # an optional destination this reader does not know
            elif symbol in _RTF_SYMBOLS:
                emit(_RTF_SYMBOLS[symbol])
        elif word is not None:
            name, arg = word.decode("ascii"), m.group(2)
            number = int(arg) if arg is not None else None
            if name in _RTF_SKIP:
                state["skip"], state["dest"] = True, name
            elif name == "bin" and number:
                pos += max(0, number)  # binary data
            elif name == "u" and number is not None:
                code = number % 65536  # word writes the codes past 32767 as negative numbers
                if 0xD800 <= code <= 0xDBFF:
                    high = code  # the first half of a character past the basic plane (an emoji)
                elif 0xDC00 <= code <= 0xDFFF:
                    emit(chr(0x10000 + ((high - 0xD800) << 10) + (code - 0xDC00)) if high is not None else "")
                    high = None
                else:
                    emit(chr(code))
                fallback = state["uc"]
            elif name == "uc" and number is not None:
                state["uc"] = max(0, number)
            elif name == "ansicpg" and number:
                try:
                    default = codecs.lookup(f"cp{number}").name
                except LookupError:
                    notes.append(f"rtf: code page {number} is not known here; bytes are read as cp1252")
            elif name == "f" and number is not None:
                font = number
                if state["dest"] != "fonttbl":
                    state["cp"] = fonts.get(number)
            elif name == "fcharset" and number is not None and state["dest"] == "fonttbl" and font is not None:
                fonts[font] = _RTF_CHARSETS.get(number)
            elif name in _RTF_TEXT:
                emit(_RTF_TEXT[name])
    flush()
    for paragraph in _lines("".join(chars)).split("\n"):
        out.add(paragraph.removesuffix(" |"))  # a row's last \cell, as word's own rows end


# what the email package raises on a message it parsed with defects: its
# parser keeps going, its accessors fail on what it kept
_MAIL_ERRORS = (RecursionError, LookupError, ValueError, TypeError, AttributeError, IndexError)


def _eml(data, out, notes, content_type):
    """an email: its headers, its body (plain text, else the html's visible
    text) and its attachments' names, types and sizes."""
    try:
        message = email.message_from_bytes(data, policy=email.policy.default)
        out.title = " ".join(str(message.get("subject") or "").split())
        out.add("\n".join(f"{name}: {message[name]}" for name in ("From", "To", "Cc", "Date", "Subject") if message[name]))
        body = message.get_body(preferencelist=("plain", "html"))
        if body is not None:
            out.add(_part_text(body))
        attached = [f"- {part.get_filename() or '(no name)'} ({part.get_content_type()}, "
                    f"{len(part.get_payload(decode=True) or b''):,} bytes)" for part in message.iter_attachments()]
        if attached:
            out.add("## attachments\n" + "\n".join(attached))
    except _MAIL_ERRORS as e:
        raise DocumentError(f"a broken message ({type(e).__name__}: {e})") from e


def _mht(data, out, notes, content_type):
    """a web archive (mht, mhtml): the visible text of its page, the html
    part the archive starts with."""
    try:
        message = email.message_from_bytes(data, policy=email.policy.default)
        body = message.get_body(preferencelist=("html",))
        if body is None:
            raise DocumentError("a web archive without an html page")
        html = _part_text(body, raw=True)
    except _MAIL_ERRORS as e:
        raise DocumentError(f"a broken web archive ({type(e).__name__}: {e})") from e
    title = LexborHTMLParser(html).css_first("title")
    out.title = " ".join(title.text().split()) if title is not None else ""
    out.add(visible_text(html))


def _part_text(part, raw=False):
    """a message part's text: decoded by its charset, an html part's visible
    text (or its html when `raw`)."""
    payload = part.get_payload(decode=True) or b""
    ctype = part.get_content_type()
    charset = part.get_content_charset()
    text = decode_html(payload, f"{ctype}; charset={charset}" if charset else ctype)
    return text if raw or ctype != "text/html" else visible_text(text)


def _ipynb(data, out, notes, content_type):
    """a jupyter notebook's cells in order: markdown as written, code fenced
    with the kernel's language, each output after its cell (text, results,
    errors), cut at NOTEBOOK_OUTPUT_CHARS."""
    try:
        nb = json.loads(data)
    except (ValueError, RecursionError) as e:
        raise DocumentError(f"not a notebook: its json does not parse ({e})") from e
    if not isinstance(nb, dict):
        raise DocumentError("not a notebook: no json object")
    cells = nb.get("cells")
    if cells is None and isinstance(nb.get("worksheets"), list) and nb["worksheets"]:
        cells = (nb["worksheets"][0] or {}).get("cells")  # nbformat 3
    if not isinstance(cells, list):
        raise DocumentError("not a notebook: it has no cells")
    meta = nb.get("metadata") if isinstance(nb.get("metadata"), dict) else {}
    language = str((meta.get("kernelspec") or {}).get("language") or (meta.get("language_info") or {}).get("name") or "")
    for cell in cells:
        if not isinstance(cell, dict):
            continue
        source = _joined(cell.get("source", cell.get("input", "")))
        if cell.get("cell_type") != "code":
            if not out.title:
                out.title = next((line.lstrip("#").strip() for line in source.split("\n") if line.startswith("# ")), "")
            out.add(source)
            continue
        if source.strip():
            out.add(f"```{language}\n{source.strip()}\n```")
        for output in cell.get("outputs") or []:
            text = _cell_output(output) if isinstance(output, dict) else ""
            if text.strip():
                out.add("output:\n" + _cut(text.strip(), NOTEBOOK_OUTPUT_CHARS))


def _joined(value):
    """a notebook string: one, or a list of lines."""
    return "".join(v for v in value if isinstance(v, str)) if isinstance(value, list) else str(value or "")


def _cell_output(output):
    kind = output.get("output_type")
    if kind == "stream":
        return _joined(output.get("text"))
    if kind == "error" or kind == "pyerr":
        return f"{output.get('ename', '')}: {output.get('evalue', '')}"
    data = output.get("data") if isinstance(output.get("data"), dict) else output  # nbformat 3 keeps text on the output
    return _joined(data.get("text/plain", data.get("text", "")))


# -- ole2: doc, xls, ppt, hwp ----------------------------------------------------

# characters of a doc's piece table read at most, whatever its header claims
DOC_MAX_CHARS = 16_000_000


def _ole(body, out, notes):
    """an office 97 to 2003 file or an hwp 5 file by the streams it holds."""
    import olefile  # not at startup: weltsuche's lock gains it with the ocr change (2026-11-28)

    body.seek(0)
    if body.read(8) != OLE2_MAGIC:
        raise DocumentError("not an ole2 file: no word, excel, powerpoint or hwp file of 97 to 2003")
    body.seek(0)
    try:
        ole = olefile.OleFileIO(body)
    except (OSError, ValueError, IndexError, struct.error) as e:
        raise DocumentError(f"a broken ole2 file ({type(e).__name__}: {e})") from e
    try:
        if ole.exists("WordDocument"):
            _doc(ole, out, notes)
        elif ole.exists("Workbook") or ole.exists("Book"):
            _xls(body, out, notes)
        elif ole.exists("PowerPoint Document"):
            _ppt(ole, out, notes)
        elif ole.exists("FileHeader") and ole.exists("BodyText/Section0"):
            _hwp(ole, out, notes)
        elif ole.exists("EncryptedPackage"):
            raise DocumentError("an encrypted office file: a password protects it")
        else:
            raise DocumentError("an ole2 file without the streams of a word, excel, powerpoint or hwp file")
    finally:
        ole.close()


def _stream(ole, name):
    try:
        return ole.openstream(name).read()
    except (OSError, ValueError, IndexError, struct.error) as e:
        raise DocumentError(f"{name}: a broken stream ({type(e).__name__}: {e})") from e


def _doc(ole, out, notes):
    """a word 97 to 2003 document: its text through the piece table
    ([ms-doc] 2.8.35, the clx at fib offset 0x1a2), field codes left out and
    their results kept, then its footnotes."""
    word = _stream(ole, "WordDocument")
    if len(word) < 0x1AA or int.from_bytes(word[0:2], "little") != 0xA5EC:
        raise DocumentError("WordDocument: no word 97 to 2003 file information block (word 6 or 95?)")
    flags = int.from_bytes(word[0x0A:0x0C], "little")
    if flags & 0x0100:
        raise DocumentError("an encrypted doc: a password protects it")
    table = _stream(ole, "1Table" if flags & 0x0200 else "0Table")
    main, footnotes = int.from_bytes(word[0x4C:0x50], "little"), int.from_bytes(word[0x50:0x54], "little")
    fc, lcb = int.from_bytes(word[0x1A2:0x1A6], "little"), int.from_bytes(word[0x1A6:0x1AA], "little")
    clx = table[fc:fc + lcb]
    at = 0
    while at < len(clx) and clx[at] == 1:  # property modifiers before the piece table
        at += 3 + int.from_bytes(clx[at + 1:at + 3], "little")
    if at + 5 > len(clx) or clx[at] != 2:
        raise DocumentError("WordDocument: no piece table")
    plc = clx[at + 5:at + 5 + int.from_bytes(clx[at + 1:at + 5], "little")]
    count = (len(plc) - 4) // 12
    cps = [int.from_bytes(plc[4 * k:4 * k + 4], "little") for k in range(count + 1)]
    wanted, parts, got = min(main + footnotes, DOC_MAX_CHARS), [], 0
    for k in range(count):
        if got >= wanted:
            break
        length = max(0, min(cps[k + 1] - cps[k], wanted - got))
        raw = int.from_bytes(plc[4 * (count + 1) + 8 * k + 2:4 * (count + 1) + 8 * k + 6], "little")
        start = raw & 0x3FFFFFFF
        if raw & 0x40000000:  # 8-bit text at half the stated offset
            parts.append(word[start // 2:start // 2 + length].decode("cp1252", "replace"))
        else:
            parts.append(word[start:start + 2 * length].decode("utf-16-le", "replace"))
        got += length
    text = "".join(parts)
    for paragraph in _doc_text(text[:main]).split("\n"):
        out.add(paragraph)
    notes_text = _doc_text(text[main:main + footnotes]).strip()
    if notes_text:
        out.add("## footnotes\n" + notes_text)


# word's marks in its text stream: cell and row ends, line and page breaks,
# hyphens, and the objects a character stands for
_DOC_MARKS = str.maketrans({"\r": "\n", "\x0b": "\n", "\x0c": "\n", "\x0e": "\n", "\x1e": "-", "\x1f": None,
                            "\xa0": " ", "\x01": None, "\x02": None, "\x05": None, "\x08": None})


def _doc_text(text):
    """word's text with its fields' results only (\\x13 code \\x14 result
    \\x15), cells joined by |, rows and paragraphs as lines."""
    out, depth, in_code = [], 0, []
    for ch in text:
        if ch == "\x13":
            depth += 1
            in_code.append(True)
        elif ch == "\x14" and in_code:
            in_code[-1] = False
        elif ch == "\x15" and in_code:
            in_code.pop()
            depth -= 1
        elif not (in_code and in_code[-1]):
            out.append(ch)
    text = "".join(out).replace("\x07\x07", "\n").replace("\x07", " | ").translate(_DOC_MARKS)
    return _lines("".join(ch for ch in text if ch >= " " or ch in "\n\t"))


# powerpoint record types ([ms-ppt] 2.13.24)
_PPT_TEXT = {0x0FA0: "utf-16-le", 0x0FA8: "cp1252"}  # TextCharsAtom, TextBytesAtom
_PPT_SLIDE_LIST, _PPT_SLIDE_PERSIST, _PPT_PERSIST_DIRECTORY = 0x0FF0, 0x03F3, 0x1772
_PPT_SLIDE, _PPT_NOTES, _PPT_MASTER = 0x03EE, 0x03F0, 0x03F8


def _ppt(ole, out, notes):
    """a powerpoint 97 to 2003 deck slide by slide: each slide's outline
    text, then the text of its other boxes, found through the persist
    directory that maps the slide's id to its record; then the text of boxes
    on slides no slide names, and the speaker notes. master slides are left
    out."""
    data = _stream(ole, "PowerPoint Document")
    slides, boxes, speaker, persist, open_ = [], {}, [], {}, []
    pos, records = 0, 0
    while pos + 8 <= len(data):
        while open_ and pos >= open_[-1][0]:
            open_.pop()
        records += 1
        if records > DECK_MAX_ELEMENTS:
            notes.append(f"records past {DECK_MAX_ELEMENTS:,} not read")
            break
        head = int.from_bytes(data[pos:pos + 2], "little")
        kind, length = int.from_bytes(data[pos + 2:pos + 4], "little"), int.from_bytes(data[pos + 4:pos + 8], "little")
        if head & 0xF == 0xF:  # a container: its records follow
            open_.append((pos + 8 + length, kind, head >> 4, pos))
            pos += 8
            continue
        body = data[pos + 8:pos + 8 + length]
        within = {(k, inst) for _, k, inst, _ in open_}
        if kind == _PPT_SLIDE_PERSIST and (_PPT_SLIDE_LIST, 0) in within:
            slides.append((int.from_bytes(body[:4], "little"), []))
        elif kind == _PPT_PERSIST_DIRECTORY:
            _ppt_persist(body, persist)
        elif kind in _PPT_TEXT:
            text = _lines(body.decode(_PPT_TEXT[kind], "replace").replace("\r", "\n").replace("\x0b", "\n"))
            kinds = {k for k, _ in within}
            slide = next((start for _, k, _, start in reversed(open_) if k == _PPT_SLIDE), None)
            if (_PPT_SLIDE_LIST, 0) in within and slides:
                slides[-1][1].append(text)
            elif _PPT_NOTES in kinds:
                speaker.append(text)
            elif slide is not None and _PPT_MASTER not in kinds and _PPT_SLIDE_LIST not in kinds:
                boxes.setdefault(slide, []).append(text)
        pos += 8 + length
    for number, (ref, texts) in enumerate(slides, 1):
        drawn = [t for t in boxes.pop(persist.get(ref), []) if t not in texts]
        out.add(f"## slide {number}\n" + "\n".join(t for t in [*texts, *drawn] if t))
    known = {t for _, texts in slides for t in texts}
    rest = [t for t in dict.fromkeys(t for texts in boxes.values() for t in texts) if t and t not in known]
    if rest:
        out.add("## more text on the slides\n" + "\n".join(rest))
    if any(speaker):
        out.add("## speaker notes\n" + "\n".join(t for t in speaker if t))


def _ppt_persist(body, persist):
    """a PersistDirectoryAtom's entries into `persist` (id -> the offset of
    its record): runs of a 20-bit first id and a 12-bit count, each followed
    by that many offsets. a later directory (an edit saved on top) wins."""
    at = 0
    while at + 4 <= len(body):
        entry = int.from_bytes(body[at:at + 4], "little")
        first, count = entry & 0xFFFFF, entry >> 20
        for i in range(count):
            offset = body[at + 4 + 4 * i:at + 8 + 4 * i]
            if len(offset) == 4:
                persist[first + i] = int.from_bytes(offset, "little")
        at += 4 + 4 * count


def _xls(body, out, notes):
    """an excel 97 to 2003 workbook: each sheet under its name as a markdown
    table, at most SHEET_MAX_COLS columns, dates as dates."""
    import xlrd  # not at startup: weltsuche's lock gains it with the ocr change (2026-11-28)

    body.seek(0)
    try:
        # xlrd writes its warnings to stdout, the mcp server's protocol channel
        book = xlrd.open_workbook(file_contents=body.read(), on_demand=True, logfile=io.StringIO())
    except (xlrd.XLRDError, xlrd.compdoc.CompDocError, OSError, ValueError, IndexError, struct.error,
            AssertionError, KeyError) as e:
        raise DocumentError(f"xls: {type(e).__name__}: {e}") from e
    try:
        names = book.sheet_names()
        for index, name in enumerate(names):
            try:
                sheet = book.sheet_by_index(index)
            except (xlrd.XLRDError, IndexError, ValueError, struct.error, AssertionError, KeyError) as e:
                notes.append(f"sheet {name!r} could not be read ({type(e).__name__}: {e})")
                continue
            rows = _Rows(out, f"## {name}\n")
            for r in range(sheet.nrows):
                cells = [_xls_value(sheet.cell(r, c), book.datemode, xlrd) for c in range(min(sheet.ncols, SHEET_MAX_COLS))]
                if any(cells) and not rows.add(cells):
                    break
            block, shown = rows.block()
            if sheet.ncols > SHEET_MAX_COLS:
                notes.append(f"sheet {name!r}: the first {SHEET_MAX_COLS} columns")
            if rows.more:
                notes.append(f"sheet {name!r}: the first {shown:,} rows of {sheet.nrows:,}")
                later = [repr(n) for n in names[index + 1:]]
                if later:
                    notes.append("sheets not read: " + ", ".join(later))
            out.add(block)
            if rows.more:
                raise _Full
            book.unload_sheet(index)
    finally:
        book.release_resources()


def _xls_value(cell, datemode, xlrd):
    kind, value = cell.ctype, cell.value
    if kind == xlrd.XL_CELL_NUMBER:
        return str(int(value)) if value == int(value) and abs(value) < 1e15 else repr(value)
    if kind == xlrd.XL_CELL_DATE:
        try:
            moment = xlrd.xldate_as_datetime(value, datemode)
        except (ValueError, OverflowError, xlrd.xldate.XLDateError):
            return repr(value)
        return moment.date().isoformat() if moment.time() == datetime.min.time() else moment.isoformat(" ")
    if kind == xlrd.XL_CELL_BOOLEAN:
        return "TRUE" if value else "FALSE"
    if kind == xlrd.XL_CELL_ERROR:
        return xlrd.error_text_from_code.get(value, "#ERROR")
    return str(value)


# hwp 5 ([hwp 5.0 file format, hancom 2018]): the tags of the records for a
# paragraph's text, a list's header (a table cell's among them) and a table,
# and the control characters that take 8 code units
_HWP_PARA_TEXT, _HWP_LIST_HEADER, _HWP_TABLE = 0x43, 0x48, 0x4D
_HWP_WIDE = {1, 2, 3, 4, 5, 6, 7, 8, 9, 11, 12, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23}
# the most a section unpacks to
HWP_SECTION_MAX_BYTES = 64 << 20


def _hwp(ole, out, notes):
    """a hangul word processor 5 document (.hwp): the text of each paragraph
    of each section, each table as a markdown table where it stands; a table
    in a table cell gives its text to that cell."""
    header = _stream(ole, "FileHeader")
    if not header.startswith(b"HWP Document File"):
        raise DocumentError("FileHeader: not an hwp 5 document")
    props = int.from_bytes(header[36:40], "little")
    if props & 0x2:
        raise DocumentError("an encrypted hwp: a password protects it")
    if props & 0x4:
        raise DocumentError("a distribution hwp, whose text is encrypted for viewing only")
    number = 0
    while ole.exists(f"BodyText/Section{number}"):
        data = _stream(ole, f"BodyText/Section{number}")
        if props & 0x1:
            unpack = zlib.decompressobj(-15)
            try:
                data = unpack.decompress(data, HWP_SECTION_MAX_BYTES)
            except zlib.error as e:
                raise DocumentError(f"BodyText/Section{number}: {e}") from e
            if unpack.unconsumed_tail:
                notes.append(f"section {number + 1}: the first {HWP_SECTION_MAX_BYTES >> 20} mb read")
        pos, tables = 0, []
        while pos + 4 <= len(data):
            head = int.from_bytes(data[pos:pos + 4], "little")
            tag, level, size, pos = head & 0x3FF, (head >> 10) & 0x3FF, head >> 20, pos + 4
            if size == 0xFFF:
                size, pos = int.from_bytes(data[pos:pos + 4], "little"), pos + 4
            body = data[pos:pos + size]
            pos += size
            # a table's cells and their paragraphs lie deeper than its own record
            while tables and level < tables[-1].level:
                _hwp_table(tables, out)
            if tag == _HWP_TABLE:
                tables.append(_HwpTable(level))
            elif tag == _HWP_LIST_HEADER and tables and level == tables[-1].level and len(body) >= 12:
                # a cell's column and row come after 8 bytes, its paragraph
                # count and properties (read off a ministry's file, 2026-11-28)
                tables[-1].cell = (int.from_bytes(body[10:12], "little"), int.from_bytes(body[8:10], "little"))
            elif tag == _HWP_PARA_TEXT:
                text = _hwp_text(body)
                if tables and tables[-1].cell is not None:
                    tables[-1].cells.setdefault(tables[-1].cell, []).append(text)
                else:
                    out.add(text)
        while tables:
            _hwp_table(tables, out)
        number += 1


class _HwpTable:
    """a table being read: the level of its record, its cells' paragraphs
    by (row, column), the cell being read."""

    def __init__(self, level):
        self.level, self.cells, self.cell = level, {}, None


def _hwp_table(tables, out):
    """the innermost table of `tables` is read: added as a markdown table,
    or for a table in a cell, its text joined to that cell's."""
    table = tables.pop()
    rows = {}
    for (row, col), texts in table.cells.items():
        if col < SHEET_MAX_COLS:
            rows.setdefault(row, {})[col] = " ".join(t for t in texts if t)
    width = max((max(cells) for cells in rows.values()), default=-1) + 1
    grid = [[cells.get(col, "") for col in range(width)] for _, cells in sorted(rows.items())]
    if tables and tables[-1].cell is not None:
        tables[-1].cells.setdefault(tables[-1].cell, []).append(" ".join(c for row in grid for c in row if c))
    else:
        out.add(_md_table(grid))


def _hwp_text(raw):
    """a paragraph's utf-16 text without its control characters: a tab
    stays, line and paragraph breaks are lines, fixed and hard spaces spaces."""
    kept, at = bytearray(), 0
    while at + 2 <= len(raw):
        code = int.from_bytes(raw[at:at + 2], "little")
        if code in _HWP_WIDE:
            kept += b"\t\x00" if code == 9 else b""
            at += 16
            continue
        if code >= 32:
            kept += raw[at:at + 2]
        elif code in (10, 13):
            kept += b"\n\x00"
        elif code in (30, 31):
            kept += b" \x00"
        at += 2
    return _lines(kept.decode("utf-16-le", "replace"))


# -- hwpx ---------------------------------------------------------------------------

# a section of an hwpx package (owpml, ks x 6101). Hancom numbers them in
# order; the manifest's spine is no guide: a commission's release marked its
# only section linear="no" and two scripts "yes" (2026-11-29)
_HWPX_SECTION = re.compile(r"Contents/section([0-9]{1,9})\.xml", re.I)
# the marks inside an hp:t that stand for text: a tab, a line break, a fixed
# and a full-width space. the others hold none (highlights, title marks,
# soft hyphens, the bounds of tracked changes; the text between delete marks
# is kept, as Hancom's own preview text keeps it)
_HWPX_MARKS = {"tab": " ", "lineBreak": "\n", "nbSpace": " ", "fwSpace": " "}


def _hwpx(zf, out, notes):
    """a hangul word processor document in its xml form (.hwpx): each
    section's paragraphs, each table as a markdown table, and after a
    paragraph the paragraphs of what it anchors (footnotes, headers and
    footers, text boxes, captions, memos), where the hwp reader finds them
    too; the .hwp and .hwpx of one commission's release read the same
    10,779 characters (2026-11-29). the package's title is left: two of two
    such releases kept a template's ("ㅇㅇ지주"). the sections share
    DECK_MAX_ELEMENTS xml elements. a section's number has at most nine
    digits (int() refuses more than 4,300: review 2026-11-29), and a member
    the zip names twice is read once."""
    sections = sorted({(int(m.group(1)), name) for name in zf.namelist() if (m := _HWPX_SECTION.fullmatch(name))})
    if not sections:
        raise DocumentError("an hwpx package without its sections (Contents/section0.xml)")
    elements, wide = 0, []
    try:
        for number, (_, name) in enumerate(sections, 1):
            for event, el, parents in _events(zf, name):
                if event != "end":
                    continue
                elements += 1
                if len(parents) == 1:  # hs:sec > hp:p
                    for block in _hwpx_blocks(el, wide):
                        out.add(block)
                    del parents[-1][:]
            if elements > DECK_MAX_ELEMENTS and number < len(sections):
                notes.append(f"sections after {number} not read: the sections came to {elements:,} xml elements, "
                             f"past the cap of {DECK_MAX_ELEMENTS:,}")
                return
    finally:
        if wide:
            notes.append(f"{len(wide):,} {'table' if len(wide) == 1 else 'tables'} of more than {SHEET_MAX_COLS} "
                         f"columns: the first {SHEET_MAX_COLS}")


def _hwpx_blocks(p, wide, flat=False):
    """a paragraph's text (its runs' hp:t), then the blocks of what its runs
    anchor in order: a table as a markdown table, or `flat`, within a
    table's cell, as its cells' text; the paragraphs of the sub-lists of
    notes, headers, footers, text boxes and memos. a table cut to
    SHEET_MAX_COLS columns is counted in the list `wide`."""
    text, anchored = [], []
    for run in p:
        if _local(run.tag) != "run":
            continue
        for child in run:
            tag = _local(child.tag)
            if tag == "t":
                if child.text:
                    text.append(child.text)
                for mark in child:
                    text.append(_HWPX_MARKS.get(_local(mark.tag), ""))
                    if mark.tail:
                        text.append(mark.tail)
            elif tag in _HWPX_MARKS:
                text.append(_HWPX_MARKS[tag])
            elif tag == "dutmal":  # a word with a gloss above it: the word is the line's
                text.append(_child_text(child, "mainText"))
            elif tag == "tbl":
                anchored.append(_hwpx_table(child, wide, flat))
            else:
                anchored += _hwpx_anchored(child, wide, flat)
    return [_lines("".join(text)), *anchored]


def _hwpx_anchored(el, wide, flat):
    """the blocks of the sub-lists and tables inside an object of a run.
    hp:switch holds two forms of one object, as docx's mc:AlternateContent
    does (a chart and its ole copy in hwpxlib's HwpxTest1.hwpx, as
    python-hwpx's probe dev021 found): its hp:default is left."""
    blocks = []
    for child in el:
        tag = _local(child.tag)
        if tag == "subList":
            for p in child:
                if _local(p.tag) == "p":
                    blocks += _hwpx_blocks(p, wide, flat)
        elif tag == "tbl":
            blocks.append(_hwpx_table(child, wide, flat))
        elif tag != "default":
            blocks += _hwpx_anchored(child, wide, flat)
    return blocks


def _hwpx_table(tbl, wide, flat):
    """a table as a markdown table, each cell where its hp:cellAddr puts
    it (a merged cell's text in its first row and column, as in the hwp
    reader), SHEET_MAX_COLS columns at most; `flat`: its cells' text."""
    rows, cut = {}, False
    for r, tr in enumerate(x for x in tbl if _local(x.tag) == "tr"):
        for c, tc in enumerate(x for x in tr if _local(x.tag) == "tc"):
            addr = next((x for x in tc if _local(x.tag) == "cellAddr"), None)
            row = _number(_attr(addr, "rowAddr") or "") if addr is not None else None
            col = _number(_attr(addr, "colAddr") or "") if addr is not None else None
            row, col = r if row is None else row, c if col is None else col
            if col < SHEET_MAX_COLS:
                rows.setdefault(row, {})[col] = " ".join(
                    b for x in tc if _local(x.tag) == "subList" for p in x if _local(p.tag) == "p"
                    for b in _hwpx_blocks(p, wide, True) if b)
            cut = cut or col >= SHEET_MAX_COLS
    if cut:
        wide.append(True)  # a mark, not the table: its elements are freed as the section streams
    width = max((max(cells) for cells in rows.values()), default=-1) + 1
    grid = [[cells.get(col, "") for col in range(width)] for _, cells in sorted(rows.items())]
    return " ".join(c for row in grid for c in row if c) if flat else _md_table(grid)


# -- djvu ---------------------------------------------------------------------------

# the text layers of one document are unpacked within this time, under the
# 40 s at which fetch kills its extraction worker and loses the text read
# (fetch.EXTRACT_DEADLINE_S): a page's layer took 33 ms on a machine under
# load, a 500-page book would take about 17 s (measured 2026-11-28)
DJVU_DEADLINE_S = 30
# a bzz block holds 4 mb at most and its end mark (djvu v3 spec, appendix 4)
BZZ_BLOCK_MAX = (4 << 20) + 1
# what one bzz stream may unpack to: a page's text layer with its zones came
# to 5 and 35 kb in two books (2026-11-28)
BZZ_MAX_BYTES = 16 << 20
# bytes past its end a bzz stream may read as 1 bits (the spec, 12.1) before
# it is taken for cut: the coder reads two bytes ahead of what it decodes
BZZ_OVERRUN = 64
# chunks of one file walked at most: a 500-page book holds about 3,000
DJVU_MAX_CHUNKS = 1_000_000
# a page without a text layer is read by ocr from its mask (jb2) only with
# this much of the clock left: decoding a text page's mask took 0.2 to 0.7
# s, one with a 7-million-pixel picture 3.2 to 4.7 s, and ocr of a page 2 to
# 7 s (measured 2026-11-29)
DJVU_OCR_MIN_LEFT_S = 8.0
# the narrowest side of a mask given to ocr, at the size ocr reads it (its
# long side scaled to ocr.PAGE_SIDE): rapidocr's detector works on sides
# that are multiples of 32 and failed on thinner pictures, with cv2.error,
# ResizeImgError or 3 gb of memory for a 5,000 x 10 strip (review
# 2026-11-29); a line of text at 300 dpi is about 40 pixels high
DJVU_OCR_MIN_SIDE = 32
# a jb2 page's pixels, as many as ocr takes from an image file
# (ocr.IMAGE_MAX_PIXELS): a letter page at 600 dpi is 33.7 million
JB2_MAX_PIXELS = ocr.IMAGE_MAX_PIXELS
# the pixels of one jb2 stream's marks decoded in all: a text page's came to
# 6,000 to 240,000 beside its dictionary's 50,000 to 300,000, a page with a
# screenshot to 7.1 million (2026-11-29); each takes about 0.5 µs
JB2_MAX_CODED = 2 * JB2_MAX_PIXELS
# records of one stream: a dense page holds about 3,000 marks
JB2_MAX_RECORDS = 1_000_000
# and records for each byte of it past the first 4,096: real pages came to
# 0.5 to 0.7 a byte; copies of one mark, which the coder learns to code in
# next to no bits, to 8 placed far apart, 28 for 1,024 copies at one place
# and 1,818 for 100,000 (refused here); 25 bytes of 0xff decoded to a
# million records in 9.5 s (measured 2026-11-29)
JB2_RECORDS_PER_BYTE = 64
# the rows of marks painted on a page in all: 3,000 marks of 50 rows came to
# 150,000; a mark copied again costs no bits, so a small stream could ask
# for billions
JB2_MAX_PAINTED = 4_000_000
# the contexts jb2's numbers grow; a page used a few thousand
JB2_MAX_NODES = 4_000_000
# dictionaries a page's dictionary may include in turn
JB2_MAX_DEPTH = 8
# a page of pictures only (iw44) is decoded and read by ocr only with this
# much of the clock left: an internet archive page of 964 x 1,500 pixels
# decoded in 2.3 s (46 kb of iw44), 4.9 s (181 kb) and 8.4 s (352 kb) of
# cpu, and ocr of its text took 4 to 6 s (measured 2026-11-30)
DJVU_PICTURE_MIN_LEFT_S = 14.0
# the pixels of an iw44 picture decoded: its coefficients cost a few µs each
# in python, so a bigger one could not end within DJVU_DEADLINE_S; a letter
# page at 300 dpi is 8.4 million
IW44_MAX_PIXELS = 12_000_000
# blocks decoded per byte of a picture chunk at most: the 1910 book's chunks
# took 10 to 133 (measured 2026-12-01), while one with no data at all decodes
# every block of every slice it names from the coder's padding
IW44_BLOCKS_PER_BYTE = 1000


class _Late(Exception):
    """a document's reading ran out of its time."""


# the zp coder's states (djvu v3 spec, table 9), four to a line from state 0:
# Δ, what an mps takes off the interval; θ, the interval past which an mps
# that renormalizes moves the state to µ; λ, the state after an lps. the
# printed table carries reading slips, taken as the rows around them show
# (0x7DOF, 0xl0CA, 0x0BSD, 0x0Y8A, 0x0SAD, 1?0, 0x01?A, 0x0D½8); state 163's
# "0x011?" is 0x0117, since state 161 has state 100's 0x00A0, and 100 leads
# to 0x0117
_ZP_STATES = """
8000 0000 84 145 | 8000 0000 3 4 | 8000 0000 4 3 | 6BBD 10A5 5 1
6BBD 10A5 6 2 | 5D45 1F28 7 3 | 5D45 1F28 8 4 | 51B9 2BD3 9 5
51B9 2BD3 10 6 | 4813 36E3 11 7 | 4813 36E3 12 8 | 3FD5 408C 13 9
3FD5 408C 14 10 | 38B1 48FD 15 11 | 38B1 48FD 16 12 | 3275 505D 17 13
3275 505D 18 14 | 2CFD 56D0 19 15 | 2CFD 56D0 20 16 | 2825 5C71 21 17
2825 5C71 22 18 | 23AB 615B 23 19 | 23AB 615B 24 20 | 1F87 65A5 25 21
1F87 65A5 26 22 | 1BBB 6962 27 23 | 1BBB 6962 28 24 | 1845 6CA2 29 25
1845 6CA2 30 26 | 1523 6F74 31 27 | 1523 6F74 32 28 | 1253 71E6 33 29
1253 71E6 34 30 | 0FCF 7404 35 31 | 0FCF 7404 36 32 | 0D95 75D6 37 33
0D95 75D6 38 34 | 0B9D 7768 39 35 | 0B9D 7768 40 36 | 09E3 78C2 41 37
09E3 78C2 42 38 | 0861 79EA 43 39 | 0861 79EA 44 40 | 0711 7AE7 45 41
0711 7AE7 46 42 | 05F1 7BBE 47 43 | 05F1 7BBE 48 44 | 04F9 7C75 49 45
04F9 7C75 50 46 | 0425 7D0F 51 47 | 0425 7D0F 52 48 | 0371 7D91 53 49
0371 7D91 54 50 | 02D9 7DFE 55 51 | 02D9 7DFE 56 52 | 0259 7E5A 57 53
0259 7E5A 58 54 | 01ED 7EA6 59 55 | 01ED 7EA6 60 56 | 0193 7EE6 61 57
0193 7EE6 62 58 | 0149 7F1A 63 59 | 0149 7F1A 64 60 | 010B 7F45 65 61
010B 7F45 66 62 | 00D5 7F6B 67 63 | 00D5 7F6B 68 64 | 00A5 7F8D 69 65
00A5 7F8D 70 66 | 007B 7FAA 71 67 | 007B 7FAA 72 68 | 0057 7FC3 73 69
0057 7FC3 74 70 | 003B 7FD7 75 71 | 003B 7FD7 76 72 | 0023 7FE7 77 73
0023 7FE7 78 74 | 0013 7FF2 79 75 | 0013 7FF2 80 76 | 0007 7FFA 81 77
0007 7FFA 82 78 | 0001 7FFF 81 79 | 0001 7FFF 82 80 | 5695 0000 9 85
24EE 0000 86 226 | 8000 0000 5 6 | 0D30 0000 88 176 | 481A 0000 89 143
0481 0000 90 138 | 3579 0000 91 141 | 017A 0000 92 112 | 24EF 0000 93 135
007B 0000 94 104 | 1978 0000 95 133 | 0028 0000 96 100 | 10CA 0000 97 129
000D 0000 82 98 | 0B5D 0000 99 127 | 0034 0000 76 72 | 078A 0000 101 125
00A0 0000 70 102 | 050F 0000 103 123 | 0117 0000 66 60 | 0358 0000 105 121
01EA 0000 106 110 | 0234 0000 107 119 | 0144 0000 66 108 | 0173 0000 109 117
0234 0000 60 54 | 00F5 0000 111 115 | 0353 0000 56 48 | 00A1 0000 69 113
05C5 0000 114 134 | 011A 0000 65 59 | 03CF 0000 116 132 | 01AA 0000 61 55
0285 0000 118 130 | 0286 0000 57 51 | 01AB 0000 120 128 | 03D3 0000 53 47
011A 0000 122 126 | 05C5 0000 49 41 | 00BA 0000 124 62 | 08AD 0000 43 37
007A 0000 72 66 | 0CCC 0000 39 31 | 01EB 0000 60 54 | 1302 0000 33 25
02E6 0000 56 50 | 1B81 0000 29 131 | 045E 0000 52 46 | 24EF 0000 23 17
0690 0000 48 40 | 2865 0000 23 15 | 09DE 0000 42 136 | 3987 0000 137 7
0DC8 0000 38 32 | 2C99 0000 21 139 | 10CA 0000 140 172 | 3B5F 0000 15 9
0B5D 0000 142 170 | 5695 0000 9 85 | 078A 0000 144 168 | 8000 0000 141 248
050F 0000 146 166 | 24EE 0000 147 247 | 0358 0000 148 164 | 0D30 0000 149 197
0234 0000 150 162 | 0481 0000 151 95 | 0173 0000 152 160 | 017A 0000 153 173
00F5 0000 154 158 | 007B 0000 155 165 | 00A1 0000 70 156 | 0028 0000 157 161
011A 0000 66 60 | 000D 0000 81 159 | 01AA 0000 62 56 | 0034 0000 75 71
0286 0000 58 52 | 00A0 0000 69 163 | 03D3 0000 54 48 | 0117 0000 65 59
05C5 0000 50 42 | 01EA 0000 167 171 | 08AD 0000 44 38 | 0144 0000 65 169
0CCC 0000 40 32 | 0234 0000 59 53 | 1302 0000 34 26 | 0353 0000 55 47
1B81 0000 30 174 | 05C5 0000 175 193 | 24EF 0000 24 18 | 03CF 0000 177 191
2B74 0000 178 222 | 0285 0000 179 189 | 201D 0000 180 218 | 01AB 0000 181 187
1715 0000 182 216 | 011A 0000 183 185 | 0FB7 0000 184 214 | 00BA 0000 69 61
0A67 0000 186 212 | 01EB 0000 59 53 | 06E7 0000 188 210 | 02E6 0000 55 49
0496 0000 190 208 | 045E 0000 51 45 | 030D 0000 192 206 | 0690 0000 47 39
0206 0000 194 204 | 09DE 0000 41 195 | 0155 0000 196 202 | 0DC8 0000 37 31
00E1 0000 198 200 | 2B74 0000 199 243 | 0094 0000 72 64 | 201D 0000 201 239
0188 0000 62 56 | 1715 0000 203 237 | 0252 0000 58 52 | 0FB7 0000 205 235
0383 0000 54 48 | 0A67 0000 207 233 | 0547 0000 50 44 | 06E7 0000 209 231
07E2 0000 46 38 | 0496 0000 211 229 | 0BC0 0000 40 34 | 030D 0000 213 227
1178 0000 36 28 | 0206 0000 215 225 | 19DA 0000 30 22 | 0155 0000 217 223
24EF 0000 26 16 | 00E1 0000 219 221 | 320E 0000 20 220 | 0094 0000 71 63
432A 0000 14 8 | 0188 0000 61 55 | 447D 0000 14 224 | 0252 0000 57 51
5ECE 0000 8 2 | 0383 0000 53 47 | 8000 0000 228 87 | 0547 0000 49 43
481A 0000 230 246 | 07E2 0000 45 37 | 3579 0000 232 244 | 0BC0 0000 39 33
24EF 0000 234 238 | 1178 0000 35 27 | 1978 0000 138 236 | 19DA 0000 29 21
2865 0000 24 16 | 24EF 0000 25 15 | 3987 0000 240 8 | 320E 0000 19 241
2C99 0000 22 242 | 432A 0000 13 7 | 3B5F 0000 16 10 | 447D 0000 13 245
5695 0000 10 2 | 5ECE 0000 7 1 | 8000 0000 244 83 | 8000 0000 249 250
5695 0000 10 2 | 481A 0000 89 143 | 481A 0000 230 246
"""


def _zp_columns(rows):
    states = [row.split() for row in rows.replace("|", "\n").splitlines() if row.strip()]
    return ([int(s[0], 16) for s in states], [int(s[1], 16) for s in states], [int(s[2]) for s in states],
            [int(s[3]) for s in states])


_ZP_DELTA, _ZP_THETA, _ZP_UP, _ZP_DOWN = _zp_columns(_ZP_STATES)
# an mtf index of 2 or more: the context that says it lies in the next range
# of indices, 2-3, 4-7 and so on, the contexts after it coding where
_BZZ_RANGES = (6, 8, 12, 20, 36, 68, 132)


def _bzz(data, ends):
    """the bytes a bzz stream unpacks to (djvu v3 spec, appendix 4): blocks
    of a burrows-wheeler transform whose move-to-front indices the zp coder
    (appendix 3) codes in 262 contexts, until a block of size 0.
    DocumentError for a stream that breaks or runs past BZZ_BLOCK_MAX,
    BZZ_MAX_BYTES or BZZ_OVERRUN; _Late past the clock's `ends`."""
    end = len(data)
    # the zp coder: the interval's offset `a` and the code `c`, 16 bits each,
    # fed from `bits` (`held` of them unread) as renormalization asks
    a, c = 0, ((data[0] if end > 0 else 0xFF) << 8) | (data[1] if end > 1 else 0xFF)
    pos, bits, held = 2, 0, 0
    contexts = bytearray(262)
    out = bytearray()
    while True:
        # the block's size (24 decisions) and its estimation speed (one or
        # two), all in pass-through mode (figure 2)
        size = shift = 0
        for step in range(26):
            z = 0x8000 + ((a + a + a) >> 3)
            if z <= c:
                bit, a = 0, z
            else:
                bit = 1
                a += 0x10000 - z
                c += 0x10000 - z
            ones = 16 - (~a & 0xFFFF).bit_length()  # the renormalizing shifts: a's leading ones
            if ones:
                while held < ones:
                    if pos >= end + BZZ_OVERRUN:
                        raise DocumentError("the bzz data ends early")
                    bits = ((bits << 8) | (data[pos] if pos < end else 0xFF)) & 0xFFFFFFFF
                    pos += 1
                    held += 8
                held -= ones
                a = (a << ones) & 0xFFFF
                c = ((c << ones) & 0xFFFF) | ((bits >> held) & ((1 << ones) - 1))
            if step < 24:
                size = (size << 1) | bit
                if step == 23 and not size:
                    return bytes(out)
            elif step == 24 and not bit:
                break
            else:
                shift = 2 if step == 25 and bit else 1
        if size > BZZ_BLOCK_MAX or len(out) + size > BZZ_MAX_BYTES:
            raise DocumentError(f"a bzz block of {size:,} bytes after {len(out):,}, past what is unpacked here")
        mtf, freq, fadd, index, marker = bytearray(range(256)), [0, 0, 0, 0], 4, 3, -1
        block = bytearray(size)
        for i in range(size):
            if not i & 0xFFF and monotonic() > ends:
                raise _Late
            first = min(index, 2)
            context, stage = first, 0
            while True:
                # one decision of the zp coder in `context` (figure 1)
                state = contexts[context]
                z = a + _ZP_DELTA[state]
                if z <= c and z < 0x8000:
                    a, bit = z, state & 1  # the mps, and no renormalization: the state stays
                else:
                    z = min(z, 0x6000 + ((z + a) >> 2))  # figure 1's bound d
                    # c == z is an mps: as an lps it would put c past 16 bits,
                    # though the spec's figure 1 prints c > z
                    if z <= c:
                        bit = state & 1
                        # the figure moves the state on every mps past θ; djvu's
                        # data moves it only on one that renormalizes, as here,
                        # and decoded only so (a book's DIRM chunk, 2026-11-28)
                        if a >= _ZP_THETA[state]:
                            contexts[context] = _ZP_UP[state]
                        a = z
                    else:
                        bit = 1 - (state & 1)
                        a += 0x10000 - z
                        c += 0x10000 - z
                        contexts[context] = _ZP_DOWN[state]
                    ones = 16 - (~a & 0xFFFF).bit_length()
                    while held < ones:
                        if pos >= end + BZZ_OVERRUN:
                            raise DocumentError("the bzz data ends early")
                        bits = ((bits << 8) | (data[pos] if pos < end else 0xFF)) & 0xFFFFFFFF
                        pos += 1
                        held += 8
                    held -= ones
                    a = (a << ones) & 0xFFFF
                    c = ((c << ones) & 0xFFFF) | ((bits >> held) & ((1 << ones) - 1))
                # the index these decisions spell: 0, 1, a range's flag, the bits within
                if stage == 0:
                    if bit:
                        index = 0
                        break
                    stage, context = 1, first + 3
                elif stage == 1:
                    if bit:
                        index = 1
                        break
                    stage, step, context = 2, 0, _BZZ_RANGES[0]
                elif stage == 2:
                    if bit:
                        stage, flag, top, index = 3, context, 2 << step, 1
                        context = flag + 1
                    else:
                        step += 1
                        if step == len(_BZZ_RANGES):
                            index = 256  # the end of the block
                            break
                        context = _BZZ_RANGES[step]
                else:
                    index = (index << 1) | bit
                    if index >= top:
                        break
                    context = flag + index
            if index == 256:
                marker = i
                continue
            block[i] = symbol = mtf[index]
            # the symbol moves to the front, behind those decoded more often of late
            fadd += fadd >> shift
            if fadd > 0x10000000:
                fadd >>= 24
                freq = [f >> 24 for f in freq]
            weight = fadd + (freq[index] if index < 4 else 0)
            k = index
            if k > 3:
                mtf[4:k + 1] = mtf[3:k]
                k = 3
            while k and weight >= freq[k - 1]:
                mtf[k] = mtf[k - 1]
                freq[k] = freq[k - 1]
                k -= 1
            mtf[k] = symbol
            freq[k] = weight
        if not 0 < marker < size:
            raise DocumentError("a bzz block without its end mark")
        if monotonic() > ends:
            raise _Late  # the transform below takes seconds for a block of megabytes
        # the inverse transform: each byte's rank among its equals, then the
        # chain from the end mark, which sorts first
        rank, ranks = [0] * 256, array("I", bytes(4 * size))
        for at in (range(marker), range(marker + 1, size)):
            for i in at:
                byte = block[i]
                ranks[i] = rank[byte]
                rank[byte] += 1
        total = 1
        for byte in range(256):
            rank[byte], total = total, total + rank[byte]
        k, decoded = 0, bytearray(size - 1)
        for at in range(size - 2, -1, -1):
            byte = block[k]
            decoded[at] = byte
            k = rank[byte] + ranks[k]
        if k != marker:
            raise DocumentError("a bzz block whose transform does not close")
        out += decoded


# -- jb2: djvu's bilevel masks (djvu v3 spec, section 7; djvulibre's
# JB2Image.cpp is the decoder followed where the spec is silent)

# the largest number jb2 codes, and the smallest is -(it + 1)
_JB2_BIG = 262142
# a run of zero bytes ends at the first byte that is not
_JB2_INK = re.compile(rb"[^\x00]")
_JB2_TO_BITS = bytes.maketrans(b"\x00\x01", b"01")
_JB2_FROM_BITS = bytes.maketrans(b"01", b"\x00\x01")


class _Zp:
    """a zp decoder over `data` (the spec's appendix 3), with the decisions
    _bzz takes; jb2's pixel loops run it inline. `what` names the data for
    the fault of a stream that ends early."""

    def __init__(self, data, what="jb2"):
        self.data, self.end, self.a, self.pos, self.bits, self.held = data, len(data), 0, 2, 0, 0
        self.c = ((data[0] if data else 0xFF) << 8) | (data[1] if len(data) > 1 else 0xFF)
        self.what = what

    def bit(self, contexts, i):
        """one decision in contexts[i], its state moved on."""
        state, a, c = contexts[i], self.a, self.c
        z = a + _ZP_DELTA[state]
        if z <= c and z < 0x8000:
            self.a = z
            return state & 1
        z = min(z, 0x6000 + ((z + a) >> 2))
        if z <= c:
            bit = state & 1
            if a >= _ZP_THETA[state]:
                contexts[i] = _ZP_UP[state]
            a = z
        else:
            bit = 1 - (state & 1)
            a += 0x10000 - z
            c += 0x10000 - z
            contexts[i] = _ZP_DOWN[state]
        self._shift(a, c)
        return bit

    def even(self):
        """one decision at even odds, without a context: iw44's signs and
        its coarse mantissa bits (djvulibre's ZPCodec::IWdecoder)."""
        a, c = self.a, self.c
        z = 0x8000 + ((a + a + a) >> 3)
        if z > c:
            a += 0x10000 - z
            self._shift(a, c + 0x10000 - z)
            return 1
        self._shift(z, c)
        return 0

    def _shift(self, a, c):
        """the interval `a` and code `c` shifted until a is under 0x8000,
        the code's low bits read from the data."""
        ones = 16 - (~a & 0xFFFF).bit_length()
        while self.held < ones:
            if self.pos >= self.end + BZZ_OVERRUN:
                raise DocumentError(f"the {self.what} data ends early")
            self.bits = ((self.bits << 8) | (self.data[self.pos] if self.pos < self.end else 0xFF)) & 0xFFFFFFFF
            self.pos += 1
            self.held += 8
        self.held -= ones
        self.a = (a << ones) & 0xFFFF
        self.c = ((c << ones) & 0xFFFF) | ((self.bits >> self.held) & ((1 << ones) - 1))


class _Jb2Numbers:
    """jb2's numbers: each kind a binary tree of contexts, grown as it is
    walked (djvulibre's CodeNum); a reset drops every tree."""

    def __init__(self, zp):
        self.zp = zp
        self.reset()

    def reset(self):
        self.states, self.left, self.right, self.roots = bytearray(1), [0], [0], {}

    def _node(self):
        node = len(self.states)
        if node > JB2_MAX_NODES:
            raise DocumentError(f"jb2 numbers past {JB2_MAX_NODES:,} contexts")
        self.states.append(0)
        self.left.append(0)
        self.right.append(0)
        return node

    def number(self, low, high, kind):
        """a number from `low` to `high` in the tree of `kind`: its sign,
        then its size by doubling, then its bits by halving. a node is made
        when the walk reaches it, as djvulibre makes them."""
        zp, states, left, right = self.zp, self.states, self.left, self.right
        node = self.roots.get(kind)
        if node is None:
            node = self.roots[kind] = self._node()
        negative, cutoff, phase, span = False, 0, 1, -1
        while True:
            decision = low >= cutoff or (high >= cutoff and zp.bit(states, node))
            if phase == 1:
                negative = not decision
                if negative:
                    low, high = -high - 1, -low - 1
                phase, cutoff = 2, 1
            elif phase == 2:
                if decision:
                    cutoff += cutoff + 1
                else:
                    phase, span = 3, (cutoff + 1) // 2
                    cutoff = 0 if span == 1 else cutoff - span // 2
            else:
                span //= 2
                if span != 1:
                    cutoff += span // 2 if decision else -(span // 2)
                elif not decision:
                    cutoff -= 1
            if span == 1:
                return -cutoff - 1 if negative else cutoff
            children = right if decision else left
            if not children[node]:
                children[node] = self._node()
            node = children[node]


class _Jb2Shape:
    """a decoded mark: its rows, the top one first, as ints of `width` bits
    (pixel 0 the highest), and the box of its black pixels as djvulibre's
    LibRect keeps it, rows counted from the bottom; an empty mark's box is
    left 0, right -1, top -1, bottom 0."""

    def __init__(self, width, height, rows):
        self.width, self.height, self.rows = width, height, rows
        inked = [y for y, row in enumerate(rows) if row]
        self.left, self.right, self.top, self.bottom = 0, -1, -1, 0
        if inked:
            merged = 0
            for row in rows:
                merged |= row
            self.top, self.bottom = height - 1 - inked[0], height - 1 - inked[-1]
            self.left, self.right = width - merged.bit_length(), width - (merged & -merged).bit_length()


class _Jb2:
    """one jb2 stream: a page's mask (Sjbz) or a dictionary of marks
    (Djbz). `inherited` gives the dictionary's marks when the stream asks
    for them. DocumentError for a stream that breaks or runs past a cap,
    _Late past the clock's `ends`."""

    def __init__(self, data, ends, inherited):
        self.zp = _Zp(data)
        self.num = _Jb2Numbers(self.zp)
        self.ends, self.inherited = ends, inherited
        # the contexts of a pixel coded alone (10 neighbours) or against a library mark (11), and of two flags
        self.direct, self.cross, self.flags = bytearray(1 << 10), bytearray(1 << 11), bytearray(2)
        self.shapes, self.library, self.blits = [], [], []
        self.coded = self.painted = self.width = self.height = 0
        self.started = False

    def decode(self, page):
        """the records to the stream's end: a page's marks placed (`blits`:
        left, bottom, mark), or a dictionary's `shapes`."""
        num, cap = self.num, min(JB2_MAX_RECORDS, 4096 + JB2_RECORDS_PER_BYTE * self.zp.end)
        for _ in range(cap):
            if monotonic() > self.ends:
                raise _Late
            kind = num.number(0, 11, "record")
            if kind == 11:  # the end
                if not self.started:
                    raise DocumentError("a jb2 stream that ends before it starts")
                return
            if kind == 0:
                self._start(page)
            elif kind == 9 and self.started:
                num.reset()
            elif kind == 9:  # the dictionary this stream builds on
                count = num.number(0, _JB2_BIG, "inherited")
                shapes = self.inherited() if count else []
                if len(shapes) != count:
                    raise DocumentError(f"a jb2 stream that builds on {count:,} marks of a dictionary, which has "
                                        f"{len(shapes):,}")
                self.shapes = list(shapes)
            elif kind == 10:  # a comment, which is no text of the page
                for length in range(num.number(0, _JB2_BIG, "comment length")):
                    if not length & 0xFFF and monotonic() > self.ends:
                        raise _Late
                    num.number(0, 255, "comment byte")
            elif not self.started:
                raise DocumentError(f"a jb2 record of kind {kind} before the stream's start")
            elif kind in ((1, 2, 3, 4, 5, 6, 7, 8) if page else (2, 5)):
                self._record(kind)
            else:
                raise DocumentError(f"a jb2 record of kind {kind}, which a {'page' if page else 'dictionary'} has not")
        raise DocumentError(f"a jb2 stream of more than {cap:,} records")

    def _start(self, page):
        num = self.num
        width, height = num.number(0, _JB2_BIG, "image size"), num.number(0, _JB2_BIG, "image size")
        if page and not (width and height):
            raise DocumentError("a jb2 page of no size")
        if page and width * height > JB2_MAX_PIXELS:
            raise DocumentError(f"a jb2 page of {width:,} x {height:,} pixels, past the {JB2_MAX_PIXELS:,} read here")
        if not page and (width or height):
            raise DocumentError("a jb2 dictionary that states a page size")
        self.zp.bit(self.flags, 0)  # whether the encoder refines marks losslessly: nothing a decoder needs
        self.width, self.height = width, height
        # where the last marks went, 1-based, rows counted from the bottom
        self.last_left, self.last_right = (1 + width if page else 1), 0
        self.last_row_left, self.last_row_bottom = 0, height
        self.last_bottom, self.bottoms, self.at = height, [height] * 3, 0
        self.library = list(self.shapes)
        self.started = True

    def _record(self, kind):
        """1 a new mark for the library and the page, 2 the library only, 3
        the page only, 8 the page at a place of its own; 4 to 6 the same
        three refined from a library mark; 7 a library mark copied."""
        num = self.num
        if kind in (1, 2, 3, 8):
            width, height = num.number(0, _JB2_BIG, "abs size x"), num.number(0, _JB2_BIG, "abs size y")
            self._size(width, height)
            shape = self._direct(width, height)
        else:
            match = num.number(0, len(self.library) - 1, "match")
            if not 0 <= match < len(self.library):
                raise DocumentError("a jb2 mark that matches no mark of its library")
            ref = self.library[match]
            if kind == 7:
                left, bottom = self._place(ref.top - ref.bottom + 1, ref.right - ref.left + 1)
                self._paint(left - ref.left, bottom - ref.bottom, ref)
                return
            width = ref.right - ref.left + 1 + num.number(-_JB2_BIG - 1, _JB2_BIG, "rel size x")
            height = ref.top - ref.bottom + 1 + num.number(-_JB2_BIG - 1, _JB2_BIG, "rel size y")
            self._size(width, height)
            # djvulibre's page decoder takes a library-only refinement's size and no pixels, as its encoder
            # writes one; a dictionary's codes them
            empty = kind == 5 and self.width
            shape = _Jb2Shape(width, height, [0] * height) if empty else self._refined(width, height, ref)
        self.shapes.append(shape)
        if kind in (1, 2, 4, 5):
            self.library.append(shape)
        if kind == 8:
            left, top = num.number(1, self.width, "abs loc x"), num.number(1, self.height, "abs loc y")
            self._paint(left - 1, top - height, shape)
        elif kind in (1, 3, 4, 6):
            self._paint(*self._place(height, width), shape)

    def _paint(self, left, bottom, shape):
        """a mark placed on the page, with its bottom left corner at (left,
        bottom), rows counted from the bottom."""
        self.painted += shape.height
        if self.painted > JB2_MAX_PAINTED:
            raise DocumentError(f"jb2 marks of {self.painted:,} rows on a page, past the {JB2_MAX_PAINTED:,} painted here")
        self.blits.append((left, bottom, shape))

    def _place(self, rows, columns):
        """(left, bottom) of a mark, 0-based, coded from the marks before
        it: from the start of the last row of marks, or from the last mark
        and the middle of the last three bottoms (djvulibre's
        code_relative_location)."""
        num = self.num
        if self.zp.bit(self.flags, 1):  # a new row of marks
            left = self.last_row_left + num.number(-_JB2_BIG - 1, _JB2_BIG, "rel loc x last")
            top = self.last_row_bottom + num.number(-_JB2_BIG - 1, _JB2_BIG, "rel loc y last")
            bottom = top - rows + 1
            self.last_left = self.last_row_left = left
            self.last_bottom = self.last_row_bottom = bottom
            self.bottoms, self.at = [bottom] * 3, 0
        else:
            left = self.last_right + num.number(-_JB2_BIG - 1, _JB2_BIG, "rel loc x current")
            bottom = self.last_bottom + num.number(-_JB2_BIG - 1, _JB2_BIG, "rel loc y current")
            self.last_left = left
            self.at = (self.at + 1) % 3
            self.bottoms[self.at] = bottom
            self.last_bottom = sorted(self.bottoms)[1]
        self.last_right = left + columns - 1
        return left - 1, bottom - 1

    def _size(self, width, height):
        if not (0 <= width < 0x10000 and 0 <= height < 0x10000):
            raise DocumentError(f"a jb2 mark of {width:,} x {height:,} pixels")
        self.coded += width * height
        if self.coded > JB2_MAX_CODED:
            raise DocumentError(f"jb2 marks of {self.coded:,} pixels, past the {JB2_MAX_CODED:,} decoded here")

    def _direct(self, width, height):
        """a mark's pixels, each in the context of its ten neighbours above
        and before it; rows decoded with 2 blank pixels before them."""
        contexts, zp, ends = self.direct, self.zp, self.ends
        delta, theta, up_, down = _ZP_DELTA, _ZP_THETA, _ZP_UP, _ZP_DOWN
        a, c, data, end, pos, bits, held = zp.a, zp.c, zp.data, zp.end, zp.pos, zp.bits, zp.held
        fence = min(c, 0x7FFF)
        up2 = up1 = bytearray(width + 5)
        rows = []
        for y in range(height):
            if not y & 15 and monotonic() > ends:
                raise _Late
            row = bytearray(width + 5)
            ctx = ((up2[1] << 9) | (up2[2] << 8) | (up2[3] << 7) | (up1[0] << 6) | (up1[1] << 5) | (up1[2] << 4)
                   | (up1[3] << 3) | (up1[4] << 2))
            # what the two rows above add to each next pixel's context
            above = bytes([(p1 << 2) | (p2 << 7) for p1, p2 in zip(up1[5:], up2[4:])])
            x = 0
            while x < width:
                state = contexts[ctx]
                if not ctx and not state & 1:
                    # white among white: below its fence the coder takes the same step for each pixel, so
                    # a run of them is one sum (2.1 times as fast on a screenshot, the same bits, 2026-11-29)
                    step = delta[state]
                    run = (fence - a) // step
                    if run > 1:
                        ink = _JB2_INK.search(above, x)
                        run = min(run, (ink.start() if ink else width) - x)
                        if run > 1:
                            a += run * step
                            x += run
                            continue
                z = a + delta[state]
                if z <= fence:
                    a, bit = z, state & 1
                else:
                    z = min(z, 0x6000 + ((z + a) >> 2))
                    if z <= c:
                        bit = state & 1
                        if a >= theta[state]:
                            contexts[ctx] = up_[state]
                        a = z
                    else:
                        bit = 1 - (state & 1)
                        a += 0x10000 - z
                        c += 0x10000 - z
                        contexts[ctx] = down[state]
                    ones = 16 - (~a & 0xFFFF).bit_length()
                    while held < ones:
                        if pos >= end + BZZ_OVERRUN:
                            raise DocumentError("the jb2 data ends early")
                        bits = ((bits << 8) | (data[pos] if pos < end else 0xFF)) & 0xFFFFFFFF
                        pos += 1
                        held += 8
                    held -= ones
                    a = (a << ones) & 0xFFFF
                    c = ((c << ones) & 0xFFFF) | ((bits >> held) & ((1 << ones) - 1))
                    fence = min(c, 0x7FFF)
                if bit:
                    row[x + 2] = 1
                ctx = ((ctx << 1) & 0x37A) | above[x] | bit
                x += 1
            rows.append(int(row[2:2 + width].translate(_JB2_TO_BITS), 2) if width else 0)
            up2, up1 = up1, row
        zp.a, zp.c, zp.pos, zp.bits, zp.held = a, c, pos, bits, held
        return _Jb2Shape(width, height, rows)

    def _refined(self, width, height, ref):
        """a mark's pixels, each in the context of four neighbours above and
        before it and seven of the library mark `ref`, the two centred on
        each other."""
        xd2c = (width // 2 - width + 1) - ((ref.right - ref.left + 1) // 2 - ref.right)
        yd2c = (height // 2 - height + 1) - ((ref.top - ref.bottom + 1) // 2 - ref.top)
        if not (-15 <= xd2c <= 15 and -15 <= yd2c <= 15):
            raise DocumentError("a jb2 mark refined from one too far off its centre")
        pad = 17 + max(0, width - ref.width)  # blank pixels on each side of the library mark's rows
        blank = bytes(ref.width + 2 * pad)

        def reference(y):
            # the library mark's row `y` from the top, blank outside it
            if not 0 <= y < ref.height:
                return blank
            row = format(ref.rows[y], f"0{ref.width}b").encode().translate(_JB2_FROM_BITS) if ref.width else b""
            return bytes(pad) + row + bytes(pad)

        first = ref.height - height - yd2c  # the library row beside this mark's first row
        off = xd2c + pad
        contexts, zp, ends = self.cross, self.zp, self.ends
        delta, theta, up_, down = _ZP_DELTA, _ZP_THETA, _ZP_UP, _ZP_DOWN
        a, c, data, end, pos, bits, held = zp.a, zp.c, zp.data, zp.end, zp.pos, zp.bits, zp.held
        up1 = bytearray(width + 5)
        xup1, xup0, xdn1 = reference(first - 1), reference(first), reference(first + 1)
        rows = []
        for y in range(height):
            if not y & 15 and monotonic() > ends:
                raise _Late
            row = bytearray(width + 5)
            ctx = ((up1[1] << 10) | (up1[2] << 9) | (up1[3] << 8) | (xup1[off] << 6) | (xup0[off - 1] << 5)
                   | (xup0[off] << 4) | (xup0[off + 1] << 3) | (xdn1[off - 1] << 2) | (xdn1[off] << 1) | xdn1[off + 1])
            for x in range(width):
                state = contexts[ctx]
                z = a + delta[state]
                if z <= c and z < 0x8000:
                    a, bit = z, state & 1
                else:
                    z = min(z, 0x6000 + ((z + a) >> 2))
                    if z <= c:
                        bit = state & 1
                        if a >= theta[state]:
                            contexts[ctx] = up_[state]
                        a = z
                    else:
                        bit = 1 - (state & 1)
                        a += 0x10000 - z
                        c += 0x10000 - z
                        contexts[ctx] = down[state]
                    ones = 16 - (~a & 0xFFFF).bit_length()
                    while held < ones:
                        if pos >= end + BZZ_OVERRUN:
                            raise DocumentError("the jb2 data ends early")
                        bits = ((bits << 8) | (data[pos] if pos < end else 0xFF)) & 0xFFFFFFFF
                        pos += 1
                        held += 8
                    held -= ones
                    a = (a << ones) & 0xFFFF
                    c = ((c << ones) & 0xFFFF) | ((bits >> held) & ((1 << ones) - 1))
                row[x + 2] = bit
                i = x + 1 + off
                ctx = (((ctx << 1) & 0x636) | (up1[x + 4] << 8) | (xup1[i] << 6) | (xup0[i + 1] << 3) | xdn1[i + 1]
                       | (bit << 7))
            rows.append(int(row[2:2 + width].translate(_JB2_TO_BITS), 2) if width else 0)
            up1, xup1, xup0, xdn1 = row, xup0, xdn1, reference(first + y + 2)
        zp.a, zp.c, zp.pos, zp.bits, zp.held = a, c, pos, bits, held
        return _Jb2Shape(width, height, rows)

    def rows(self):
        """the page's rows, the top one first, each a bytearray of its
        pixels, eight a byte from the highest bit (1 black). a mark is
        painted on the bytes it covers only, its rows on the page only: a
        mark wholly off the page is left, as is the rest of a long row (one
        placed 262,143 pixels to the left of the one before made each row an
        int of that many bits, and the widest page took 6.2 s between two
        looks at the clock: review 2026-11-29)."""
        width, height = self.width, self.height
        rows, painted = [bytearray((width + 7) // 8) for _ in range(height)], 0
        for left, bottom, shape in self.blits:
            top = height - bottom - shape.height
            if left >= width or left + shape.width <= 0 or top >= height or top + shape.height <= 0:
                continue
            first, last = max(left, 0) // 8, (min(left + shape.width, width) + 7) // 8
            span = last - first
            # the mark's pixel 0 is its row's highest bit: shifted to `left` within the bytes it covers, and
            # kept to them and to the page's width
            shift, keep = 8 * (span + first) - left - shape.width, (1 << 8 * span) - 1
            if 8 * last > width:
                keep &= ~((1 << (8 * last - width)) - 1)
            skip = max(0, -top)
            for y, value in enumerate(shape.rows[skip:height - top], top + skip):
                painted += 1
                if not painted & 0xFFF and monotonic() > self.ends:
                    raise _Late
                if value:
                    row = rows[y]
                    value = (value << shift if shift >= 0 else value >> -shift) & keep
                    row[first:last] = (int.from_bytes(row[first:last], "big") | value).to_bytes(span, "big")
        return rows


# a byte of eight pixels with black and white swapped: png's greys are 0 black
_INVERTED = bytes(range(255, -1, -1))


# a byte of eight pixels as eight greys, 0 for a black pixel and 255 for white
_GREYS = [bytes(0 if byte >> (7 - bit) & 1 else 255 for bit in range(8)) for byte in range(256)]


def _png(rows, width, height, turns=0):
    """a bilevel picture as a png file of greys (0 black), its rows
    (_Jb2.rows) inverted, turned `turns` quarters counter-clockwise: 1-bit
    greys as it stands, a byte a pixel when turned, where a column of the
    picture is a slice of its bytes."""
    depth = 1
    if turns % 4:
        grey = b"".join(b"".join(map(_GREYS.__getitem__, row))[:width] for row in rows)
        if turns % 4 == 2:
            grey = grey[::-1]
            lines = [grey[at:at + width] for at in range(0, width * height, width)]
        else:
            # a quarter counter-clockwise: the right column on top, read downwards; clockwise, the left one
            # read upwards
            lines = ([grey[width - 1 - x::width] for x in range(width)] if turns % 4 == 1
                     else [grey[x::width][::-1] for x in range(width)])
            width, height = height, width
        raw, depth = b"".join(b"\0" + line for line in lines), 8
    else:
        raw = b"".join(b"\0" + row.translate(_INVERTED) for row in rows)
    return _png_file(raw, width, height, depth)


def _png_file(raw, width, height, depth):
    """a png file of greys from its rows `raw`, each led by its filter
    byte, `depth` bits a pixel."""
    def chunk(kind, body):
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, depth, 0, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 1)) + chunk(b"IEND", b""))


class _Iff:
    """the chunks of a djvu file (djvu v3 spec, 8.2): each an id, a
    big-endian length and the data, padded to an even offset. counts the
    chunks walked against DJVU_MAX_CHUNKS and checks the clock. `files`:
    name -> bytes of the files of an indirect document's folder that came
    with it (office_text's `included`)."""

    def __init__(self, body, size, ends, files=None):
        self.body, self.size, self.ends, self.walked, self.files = body, size, ends, 0, files or {}

    def chunks(self, start, end):
        """(id, where its data starts, its declared length) of each chunk
        from `start` to `end`."""
        pos = start
        while pos + 8 <= end:
            self.walked += 1
            if self.walked > DJVU_MAX_CHUNKS:
                raise _Cut(f"more than {DJVU_MAX_CHUNKS:,} chunks")
            if not self.walked & 0x3FF and monotonic() > self.ends:
                raise _Late
            self.body.seek(pos)
            head = self.body.read(8)
            if len(head) < 8:
                return
            length = int.from_bytes(head[4:], "big")
            yield head[:4], pos + 8, length
            pos += 8 + length + (length & 1)

    def read(self, start, length, what):
        """a chunk's data, read whole: PART_MAX_BYTES at most."""
        if length > PART_MAX_BYTES:
            raise DocumentError(f"{what}: a chunk of {length:,} bytes, past the cap of {PART_MAX_BYTES:,} for one part")
        self.body.seek(start)
        data = self.body.read(length)
        if len(data) < length:
            raise DocumentError(f"{what}: the file ends inside it (a cut download?)")
        return data


# what a text layer ends its zones with (djvu v3 spec, 8.3.5): a column
# (vertical tab), a region (group separator), a paragraph (unit separator),
# a line (line feed); a page (form feed) and a nul end some layers
_DJVU_BREAKS = str.maketrans({"\x0b": "\n\n", "\x1d": "\n\n", "\x1f": "\n\n", "\x0c": "\n\n", "\x00": None})


def _djvu(body, out, notes, included=None):
    """a djvu document's text: each page's text layer (TXTz, TXTa), or for a
    page without one, ocr of its mask (Sjbz, jb2), or of its picture (BG44,
    iw44) for a page without a mask, while the clock allows, after every
    text layer is read; a page alone, or each page of a bundled document
    under "## page N". an indirect document's pages are files of their own,
    which the DocumentError names; the notes count the pages with nothing
    of these. the clock ends at
    DJVU_DEADLINE_S or the caller's deadline (out.ends), whichever comes
    first; the text layers read are kept whatever stops the reading after
    them (a chunk past DJVU_MAX_CHUNKS lost them: review 2026-11-29). its
    notes are cut to NOTES_MAX. `included`: name -> bytes of the files a
    page of an indirect document includes (INCL), its dictionaries."""
    ends = min(monotonic() + DJVU_DEADLINE_S, out.ends)
    allowed = f"{max(0.0, ends - monotonic()):.2g}"  # seconds: the caller's deadline can come first
    size = body.seek(0, io.SEEK_END)
    body.seek(0)
    head = body.read(16)
    if len(head) < 16 or not head.startswith(DJVU_MAGIC):
        raise DocumentError("not a djvu file: it does not start with AT&TFORM")
    iff, end = _Iff(body, size, ends, included), 12 + int.from_bytes(head[8:12], "big")
    if head[12:16] == b"DJVU":
        pages, several = iter([(16, end)]), False
    elif head[12:16] == b"DJVM":
        pages, several = _djvm_pages(iff, end), True
    else:
        raise DocumentError(f"a djvu file of kind {head[12:16].decode('latin-1')!r}, which holds no page")
    number, texts, room, unread, bare, stopped = 0, {}, out.max_chars - out.size, [], [], ""
    noted = len(notes)
    try:
        for start, stop in pages:
            number += 1
            if monotonic() > ends:
                raise _Late
            text, layer, found = "", False, set()
            try:
                for name, at, length in iff.chunks(start, min(stop, size)):
                    if name in (b"TXTz", b"TXTa"):
                        layer = True
                        data = iff.read(at, length, f"page {number}'s text layer")
                        text = _djvu_text(_bzz(data, ends) if name == b"TXTz" else data)
                    found.add(name)
            except DocumentError as e:
                notes.append(f"page {number}: {e}")
            if text:
                texts[number] = text
                room -= len(text)
            elif not layer:
                kind = "mask" if b"Sjbz" in found else "picture" if b"BG44" in found else ""
                (unread if kind else bare).append((number, start, stop, kind))
            if stop > size:
                notes.append(f"the file ends inside page {number} (a cut download?)")
                break
            if room < 0:
                break  # the pages after it do not fit: out.add below cuts the text where it is full
    except _Late:
        stopped = f"pages from {number} on not read: their text layers took past {allowed} s"
    except _Cut as e:
        stopped = f"cut: {e}"
    try:
        # masks first: a page's mask is its text, and reads in a fraction of a picture's time
        unread.sort(key=lambda page: page[3] != "mask")
        why = _djvu_ocr(iff, unread, texts, notes) or "nor a mask or picture that is read here"
    finally:
        if bare and texts:
            notes.append(f"{page_runs([n for n, *_ in bare])} without a text layer: no mask or picture that is read "
                         f"here")
        if stopped:
            notes.append(stopped)  # last, where _capped keeps it
        _capped(notes, noted)
        for page in sorted(texts):
            out.add(f"## page {page}\n{texts[page]}" if several else texts[page])
    if not texts and (bare or unread):
        count = len(bare) + len(unread)
        what = f"its {count:,} pages have" if count > 1 else "its 1 page has" if several else "its page has"
        raise DocumentError(f"{what} no text layer, {why}")


def _djvu_ocr(iff, pages, texts, notes):
    """the text of the pages (number, start, end, kind) without a text layer
    that have a mask ("mask") or a picture ("picture"), by ocr of it, one
    after another into `texts` while the clock allows; why the pages it did
    not read are not read, "" when it read them all. a blank mask is no
    text without ocr; one too thin for ocr is left, and a page ocr fails on
    is noted, the others read."""
    read, empty, missed, broken, why = [], [], [], [], ocr.unavailable() if pages else ""
    shapes, said = {}, set()
    for index, (number, start, stop, kind) in enumerate(pages):
        need = DJVU_OCR_MIN_LEFT_S if kind == "mask" else DJVU_PICTURE_MIN_LEFT_S
        if not why and monotonic() > iff.ends - need:
            why = "ocr ran out of time"
        if why:
            missed += [n for n, *_ in pages[index:]]
            break
        try:
            if kind == "mask":
                png = _mask_png(iff, start, min(stop, iff.size), shapes)
            else:
                png = _picture_png(iff, number, start, min(stop, iff.size), notes)
            if png is None:
                empty.append((number, kind))
                continue
            text, found = ocr.image_text(png, iff.ends - monotonic())
        except (DocumentError, ocr.OcrError) as e:
            notes.append(f"page {number}: {e}")
            broken.append(str(e))
            continue
        except _Late:
            why = "ocr ran out of time"
            missed += [n for n, *_ in pages[index:]]
            break
        notes += [n for n in found if n not in said]  # a recognizer that did not download, once
        said.update(found)
        (read if text.strip() else empty).append((number, kind))
        if text.strip():
            texts[number] = text
    for kind, source in (("mask", "the mask (djvu's jb2), for want of a text layer"),
                         ("picture", "the picture (djvu's iw44), for want of a text layer and a mask")):
        if any(k == kind for _, k in read):
            notes.append(f"{page_runs([n for n, k in read if k == kind])} read by ocr from {source}; ocr can "
                         f"misread characters")
    for kind in ("mask", "picture"):
        if any(k == kind for _, k in empty):
            notes.append(f"{page_runs([n for n, k in empty if k == kind])}: ocr found no text in the {kind}")
    kinds = {kind for *_, kind in pages}
    noun = kinds.pop() if len(kinds) == 1 else ""
    its = (f"its {noun or 'mask or picture'}" if len(pages) == 1
           else f"their {noun}s" if noun else "their masks and pictures")
    are = "is" if len(pages) == 1 else "are"
    if missed:
        notes.append(f"{page_runs(missed)} without a text layer not read: {why}")
        return f"and {its} {are} not read: {why}"
    if broken and not read and not empty:
        return f"and {its} {are} not read: {broken[0]}"
    if empty and not read:
        return f"and ocr found no text in {its}"
    return ""


def _mask_png(iff, start, stop, shapes):
    """a page's mask (_djvu_mask) as a png for ocr, turned upright; None for
    a blank one."""
    jb2, turns = _djvu_mask(iff, start, stop, shapes)
    rows = jb2.rows()
    if not any(map(any, rows)):
        return None
    _thick_enough("mask", jb2.width, jb2.height)
    return _png(rows, jb2.width, jb2.height, turns)


def _picture_png(iff, number, start, stop, notes):
    """a page's picture (its BG44 chunks, iw44) as a png of greys for ocr,
    turned upright; a picture decoded in part for want of time is noted."""
    import numpy as np  # loaded for a picture page only, as ocr loads it: 0.2 s (measured 2026-11-30)

    chunks, turns = [], 0
    for name, at, length in iff.chunks(start, stop):
        if name == b"INFO" and length >= 10:
            turns = _DJVU_TURNS.get(iff.read(at, 10, "its INFO chunk")[9] & 7, 0)
        elif name == b"BG44":
            chunks.append(iff.read(at, length, "its picture"))
    # the time ocr takes is kept from the decoding
    grey, stopped = _iw44(chunks, iff.ends - DJVU_OCR_MIN_LEFT_S)
    if stopped:
        notes.append(f"page {number}: {stopped}")
    grey = np.rot90(grey, turns)
    height, width = grey.shape
    _thick_enough("picture", width, height)
    return _png_file(np.hstack([np.zeros((height, 1), np.uint8), grey]).tobytes(), width, height, 8)


def _thick_enough(what, width, height):
    """DocumentError for a picture too thin for ocr at the size it reads it:
    rapidocr failed on such strips (DJVU_OCR_MIN_SIDE)."""
    scale = min(1.0, ocr.PAGE_SIDE / max(width, height))
    if min(width, height) * scale < DJVU_OCR_MIN_SIDE:
        raise DocumentError(f"its {what} of {width:,} x {height:,} pixels is too thin for ocr (under "
                            f"{DJVU_OCR_MIN_SIDE} pixels across at the size ocr reads it)")


# a page's rotation in its INFO chunk's flags (djvu v3 spec, 8.3.1), as
# quarters counter-clockwise the way djvulibre's DjVuInfo reads it: 6 is 90
# degrees counter-clockwise, 2 is 180, 5 is 90 clockwise, the rest upright
_DJVU_TURNS = {6: 1, 2: 2, 5: 3}


def _djvu_mask(iff, start, stop, shapes):
    """(a page's mask (Sjbz), decoded (_Jb2); the quarters its INFO chunk
    turns it counter-clockwise for display). the marks it builds on are a
    dictionary's (Djbz): the page's own, or that of the first component it
    includes (INCL) that holds one, as djvulibre takes it, decoded once per
    document into `shapes`."""
    mask, own, included, turns = None, None, [], 0
    for name, at, length in iff.chunks(start, stop):
        if name == b"INFO" and length >= 10:
            # a page scanned sideways was read by ocr as it is stored, lying on its side (2026-11-30)
            turns = _DJVU_TURNS.get(iff.read(at, 10, "its INFO chunk")[9] & 7, 0)
        elif name == b"Sjbz":
            mask = iff.read(at, length, "its mask")
        elif name == b"Djbz":
            own = iff.read(at, length, "its dictionary")
        elif name == b"INCL":
            included.append(iff.read(at, length, "an include").decode("utf-8", "replace").strip())
    if mask is None:
        raise DocumentError("its mask is missing")

    def inherited():
        if own is not None:
            return _djvu_shapes(iff, own, lambda: _djvu_included(iff, included, shapes, 1))
        return _djvu_included(iff, included, shapes, 1)

    jb2 = _Jb2(mask, iff.ends, inherited)
    jb2.decode(page=True)
    return jb2, turns


def _djvu_included(iff, included, shapes, depth):
    """the marks of the dictionary in the first of the components
    `included` that holds one, read from the bundled document's directory,
    or from a file of the indirect document's folder that came with it."""
    if depth > JB2_MAX_DEPTH:
        raise DocumentError(f"dictionaries that include each other past {JB2_MAX_DEPTH} levels")
    if None not in shapes:
        shapes[None] = _kept(lambda: _djvu_components(iff))  # the directory, read once
    for ident in included:
        name = _cut(ident, NOTE_NAME_CHARS)
        if ident not in shapes:
            source, offset = iff, _again(shapes[None]).get(ident)
            if offset is None and ident in iff.files:
                # an indirect document's page whose marks are in a dictionary file of its folder (dlibra's
                # p0010.djbz) was not read; fetch hands that file over with the page (2026-11-30)
                data = iff.files[ident]
                source = _Iff(io.BytesIO(data), len(data), iff.ends, iff.files)
                offset = 4 if data.startswith(b"AT&T") else 0
            if offset is None:
                raise DocumentError(f"its marks are in {name}, which this file does not hold (a file of its own)")
            shapes[ident] = _MISS  # being read: a dictionary that includes itself meets this
            shapes[ident] = _kept(lambda source=source, offset=offset: _djvu_component(source, offset, name, shapes,
                                                                                         depth))
        if shapes[ident] is _MISS:
            raise DocumentError(f"the dictionary {name} includes itself")
        found = _again(shapes[ident])
        if found is not None:
            return found
    raise DocumentError("its marks are in a dictionary this file does not hold")


def _kept(make):
    """what `make` gives, or the DocumentError it raises, kept for the next
    page that asks (_again): a dictionary that broke left its marker of
    being read, and told the pages after the first that it included
    itself (review 2026-11-29)."""
    try:
        return make()
    except DocumentError as e:
        return e


def _again(value):
    """a value _kept holds; its fault raised again."""
    if isinstance(value, DocumentError):
        raise DocumentError(str(value))
    return value


def _djvu_component(iff, offset, ident, shapes, depth):
    """the marks of the dictionary (Djbz) in the component at `offset`, or
    None for a component that holds none (shared annotations)."""
    iff.body.seek(offset)
    head = iff.body.read(12)
    if len(head) < 12 or head[:4] != b"FORM":
        raise DocumentError(f"the component {ident} is not where the directory puts it")
    found, nested = None, []
    for name, at, length in iff.chunks(offset + 12, min(offset + 8 + int.from_bytes(head[4:8], "big"), iff.size)):
        if name == b"Djbz":
            found = iff.read(at, length, f"the dictionary {ident}")
        elif name == b"INCL":
            nested.append(iff.read(at, length, "an include").decode("utf-8", "replace").strip())
    if found is None:
        return None
    return _djvu_shapes(iff, found, lambda: _djvu_included(iff, nested, shapes, depth + 1))


def _djvu_shapes(iff, data, inherited):
    """the marks of a dictionary stream (Djbz)."""
    jb2 = _Jb2(data, iff.ends, inherited)
    jb2.decode(page=False)
    return jb2.shapes


def _djvu_components(iff):
    """id -> offset of each component a bundled document's directory (DIRM,
    its first chunk) lists; {} for a page alone."""
    iff.body.seek(12)
    if iff.body.read(4) != b"DJVM":
        return {}
    for name, at, length in iff.chunks(16, iff.size):
        if name == b"DIRM":
            return {ident: offset for offset, _, ident, _ in _dirm(iff.read(at, length, "the directory"), iff.ends)}
        break
    raise DocumentError("a bundled document without its directory (DIRM)")


def _djvm_pages(iff, end):
    """(start, end) of each page's chunks in a bundled document, in the order
    stored, which is its directory's; DocumentError for an indirect one."""
    for name, at, length in iff.chunks(16, end):
        if name == b"DIRM":
            dirm = iff.read(at, length, "the directory")
            if dirm and not dirm[0] & 0x80:
                raise DocumentError(_indirect(dirm, iff.ends))
        elif name == b"FORM" and length >= 4:
            iff.body.seek(at)
            if iff.body.read(4) == b"DJVU":
                yield at + 4, at + length


def _dirm(dirm, ends):
    """the components a directory lists (djvu v3 spec, 8.3.2), each (its
    offset, None in an indirect document; its kind: 0 an include, 1 a page,
    2 thumbnails; its id; its file name): its flags, count and offsets, and
    the bzz-packed sizes, flags and names after them."""
    bundled, count = len(dirm) > 0 and dirm[0] >= 0x80, int.from_bytes(dirm[1:3], "big")
    offsets = [int.from_bytes(dirm[3 + 4 * i:7 + 4 * i], "big") for i in range(count)] if bundled else [None] * count
    names = _bzz(dirm[3 + 4 * count if bundled else 3:], ends)
    flags, strings, entries, at = names[3 * count:4 * count], names[4 * count:].split(b"\0"), [], 0
    for offset, flag in zip(offsets, flags):
        # an id, then a file name and a title when the flags say so; the name
        # on disk is the file name when there is one
        ident = strings[at] if at < len(strings) else b""
        given = strings[at + 1] if flag & 0x80 and at + 1 < len(strings) else ident
        at += 1 + bool(flag & 0x80) + bool(flag & 0x40)
        entries.append((offset, flag & 0x3F, ident.decode("utf-8", "replace"), given.decode("utf-8", "replace")))
    return entries


def _indirect(dirm, ends):
    """what an indirect document is, with its pages' file names: its index
    file holds the directory (djvu v3 spec, 8.3.2) and no page."""
    pages = [given for _, kind, _, given in _dirm(dirm, ends) if kind == 1]
    shown = ", ".join(pages[:3]) + (", ..." if len(pages) > 3 else "")
    return (f"an indirect djvu document: this file is its index, and its {len(pages):,} pages are djvu files of "
            f"their own in its folder ({shown}), each read on its own")


# the files one page of an indirect djvu document is read with at most:
# dlibra's pages include one dictionary each (2026-11-29)
DJVU_INCLUDES_MAX = 4


def djvu_includes(body):
    """the names of the files a djvu page alone (FORM:DJVU) includes (INCL),
    those of its indirect document's folder it needs: plain file names, at
    most DJVU_INCLUDES_MAX; [] for anything else. `body`: bytes or a
    seekable binary file, rewound after."""
    fh = io.BytesIO(body) if isinstance(body, (bytes, bytearray)) else body
    try:
        size = fh.seek(0, io.SEEK_END)
        fh.seek(0)
        head = fh.read(16)
        if len(head) < 16 or not head.startswith(DJVU_MAGIC) or head[12:16] != b"DJVU":
            return []
        iff, names = _Iff(fh, size, monotonic() + DJVU_DEADLINE_S), []
        for name, at, length in iff.chunks(16, min(size, 12 + int.from_bytes(head[8:12], "big"))):
            if name == b"INCL" and length <= NOTE_NAME_CHARS:
                ident = iff.read(at, length, "an include").decode("utf-8", "replace").strip()
                # a name of the page's own folder: a path or a parent would reach elsewhere on the site
                if ident and ident not in names and not set(ident) & set("/\\?#%") and ident not in (".", ".."):
                    names.append(ident)
        return names[:DJVU_INCLUDES_MAX]
    except (DocumentError, _Cut, _Late):
        return []
    finally:
        fh.seek(0)


def _djvu_text(layer):
    """a page's text from its text layer (an unpacked TXTz, or a TXTa): the
    paragraphs, each line's whitespace collapsed; the zones after the text,
    its boxes on the page, are left."""
    length = int.from_bytes(layer[:3], "big")
    text = layer[3:3 + length].decode("utf-8", "replace").translate(_DJVU_BREAKS)
    return "\n\n".join(p for p in (_lines(part) for part in text.split("\n\n")) if p)


# -- iw44, djvu's wavelet pictures (djvu v3 spec, chapter 9, and djvulibre's
# IW44Image.cpp, whose decoder this follows step for step). a picture is
# coded in slices, each one bit plane of one band of every 32 x 32 block's
# 1,024 coefficients: its luminance first, its two colour planes
# interleaved after `delay` slices, all in one zp stream, so the colour is
# decoded to stay in step and then left

# the quantization steps of the 16 coefficients of band 0 and of bands 1 to 9
_IW44_QUANT = (0x004000, 0x008000, 0x008000, 0x010000, 0x010000, 0x010000, 0x020000, 0x020000, 0x020000, 0x040000,
               0x040000, 0x040000, 0x080000, 0x040000, 0x040000, 0x080000)
_IW44_QUANT_LO = (*_IW44_QUANT[:4], *(_IW44_QUANT[4],) * 4, *(_IW44_QUANT[5],) * 4, *(_IW44_QUANT[6],) * 4)
# each band's first bucket of 16 coefficients and its count of buckets
_IW44_BANDS = ((0, 1), (1, 1), (2, 1), (3, 1), (4, 4), (8, 4), (12, 4), (16, 16), (32, 16), (48, 16))
# a coefficient's state within a slice
_IW_ZERO, _IW_ACTIVE, _IW_NEW, _IW_UNK = 1, 2, 4, 8


def _iw44_zigzag():
    """where the n-th coefficient of a block sits in its 32 x 32 square:
    n's bits dealt alternately to x and y, the first ones the highest."""
    places = []
    for n in range(1024):
        x = y = 0
        for _ in range(5):
            x, n = (x << 1) | (n & 1), n >> 1
            y, n = (y << 1) | (n & 1), n >> 1
        places.append(32 * y + x)
    return places


_IW44_ZIGZAG = _iw44_zigzag()


class _Iw44Plane:
    """the coefficients of one plane of an iw44 picture as its slices are
    decoded: per block, 64 buckets of 16 (an array of shorts, or None
    while the bucket is all zero and was never coded)."""

    def __init__(self, blocks):
        self.blocks = [[None] * 64 for _ in range(blocks)]
        self.band, self.bit = 0, 1
        self.lo, self.hi = list(_IW44_QUANT_LO), [0, *_IW44_QUANT[7:]]
        self.start, self.root, self.mant = bytearray(32), bytearray(1), bytearray(1)
        self.bucket = [bytearray(8) for _ in range(10)]
        self.state = [0] * 256

    def slice(self, zp, ends):
        """decode the next slice; False once the plane's steps all reached
        zero and it codes no more."""
        if self.bit < 0:
            return False
        band = self.band
        if not self._null(band):
            first, count = _IW44_BANDS[band]
            for index, block in enumerate(self.blocks):
                if not index & 0xFF and monotonic() > ends:
                    raise _Late
                self._buckets(zp, band, block, first, count)
        self.hi[band] >>= 1
        if band == 0:
            self.lo = [step >> 1 for step in self.lo]
        self.band += 1
        if self.band == len(_IW44_BANDS):
            self.band, self.bit = 0, self.bit + 1
            if self.hi[-1] == 0:
                self.bit = -1
                return False
        return True

    def _null(self, band):
        """whether this slice of `band` codes nothing; for band 0, which of
        its coefficients may still change."""
        if band:
            return not 0 < self.hi[band] < 0x8000
        null = True
        for i in range(16):
            self.state[i] = _IW_UNK if 0 < self.lo[i] < 0x8000 else _IW_ZERO
            null = null and self.state[i] == _IW_ZERO
        return null

    def _buckets(self, zp, band, block, first, count):
        state, buckets, whole = self.state, [0] * count, 0
        if first:
            for b in range(count):
                coeffs = block[first + b]
                if coeffs is None:
                    buckets[b] = _IW_UNK
                else:
                    flags = 0
                    for i in range(16):
                        state[16 * b + i] = _IW_ACTIVE if coeffs[i] else _IW_UNK
                        flags |= state[16 * b + i]
                    buckets[b] = flags
                whole |= buckets[b]
        else:
            coeffs = block[0]
            if coeffs is None:
                whole = _IW_UNK
            else:
                for i in range(16):
                    if state[i] != _IW_ZERO:
                        state[i] = _IW_ACTIVE if coeffs[i] else _IW_UNK
                    whole |= state[i]
            buckets[0] = whole
        if count < 16 or whole & _IW_ACTIVE or (whole & _IW_UNK and zp.bit(self.root, 0)):
            whole |= _IW_NEW
        if whole & _IW_NEW:
            self._new(zp, band, block, first, count, buckets, whole)
        if whole & _IW_ACTIVE:
            self._refine(zp, band, block, first, count, buckets)

    def _new(self, zp, band, block, first, count, buckets, whole):
        """the buckets that gain coefficients, and those coefficients with
        their signs."""
        state, contexts = self.state, self.bucket[band]
        for b in range(count):
            if buckets[b] & _IW_UNK:
                context = 0
                if band:
                    k = (first + b) << 2
                    parent = block[k >> 4]
                    if parent is not None:
                        k &= 15
                        context = (parent[k] != 0) + (parent[k + 1] != 0) + (parent[k + 2] != 0)
                        context += context < 3 and parent[k + 3] != 0
                if whole & _IW_ACTIVE:
                    context |= 4
                if zp.bit(contexts, context):
                    buckets[b] |= _IW_NEW
        step = self.hi[band]
        for b in range(count):
            if not buckets[b] & _IW_NEW:
                continue
            base, coeffs = 16 * b, block[first + b]
            if coeffs is None:
                coeffs = block[first + b] = array("h", bytes(32))
                for i in range(16):
                    if first or state[i] != _IW_ZERO:
                        state[base + i] = _IW_UNK
            likely = sum(1 for i in range(16) if state[base + i] & _IW_UNK)
            for i in range(16):
                if not state[base + i] & _IW_UNK:
                    continue
                if band == 0:
                    step = self.lo[i]
                context = min(likely, 7) | (8 if buckets[b] & _IW_ACTIVE else 0)
                if zp.bit(self.start, context):
                    state[base + i] |= _IW_NEW
                    half = step >> 1
                    value = step + half - (half >> 2)
                    coeffs[i] = _short(-value if zp.even() else value)
                    likely = 0
                elif likely:
                    likely -= 1

    def _refine(self, zp, band, block, first, count, buckets):
        """one more bit of each coefficient that was active before."""
        state, step = self.state, self.hi[band]
        for b in range(count):
            if not buckets[b] & _IW_ACTIVE:
                continue
            base, coeffs = 16 * b, block[first + b]
            for i in range(16):
                if not state[base + i] & _IW_ACTIVE:
                    continue
                value = coeffs[i]
                size = -value if value < 0 else value
                if band == 0:
                    step = self.lo[i]
                if size <= 3 * step:
                    size += step >> 2
                    size += step >> 1 if zp.bit(self.mant, 0) else (step >> 1) - step
                else:
                    size += step >> 1 if zp.even() else (step >> 1) - step
                coeffs[i] = _short(size if value > 0 else -size)

    def image(self, width, height):
        """the plane's pixels, -128 to 127, as an int16 numpy array of
        `height` rows, the top one first: the coefficients put in place,
        then the wavelet undone scale by scale (filter_bv, filter_bh)."""
        import numpy as np  # loaded for a picture page only, as ocr loads it: 0.2 s (measured 2026-11-30)

        across = (width + 31) // 32
        data = np.zeros(((height + 31) & ~31, 32 * across), np.int16)
        places = np.array(_IW44_ZIGZAG)
        for index, block in enumerate(self.blocks):
            square = np.zeros(1024, np.int16)
            for b, coeffs in enumerate(block):
                if coeffs is not None:
                    square[places[16 * b:16 * b + 16]] = coeffs
            row, column = divmod(index, across)
            data[32 * row:32 * row + 32, 32 * column:32 * column + 32] = square.reshape(32, 32)
        for scale in (16, 8, 4, 2, 1):
            _iw44_columns(data[0:height:scale, 0:width:scale], np)
            _iw44_rows(data[0:height:scale, 0:width:scale], np)
        # djvu stores its rows bottom first
        return np.clip((data[:height, :width].astype(np.int32) + 32) >> 6, -128, 127)[::-1]


def _short(value):
    """an int as djvulibre's coefficients hold it, a 16-bit short, wrapped."""
    return value if -0x8000 <= value < 0x8000 else ((value + 0x8000) & 0xFFFF) - 0x8000


def _iw44_rows(plane, np):
    """iw44's inverse lifting along each row of `plane` at once (djvulibre's
    filter_bh), its border cases as they are."""
    n = plane.shape[1]
    zero = np.zeros(plane.shape[0], np.int32)
    a0 = a1 = a2 = a3 = b0 = b1 = b2 = b3 = zero

    def column(k):
        return plane[:, k].astype(np.int32)

    def lift():
        return (((a1 + a2) << 3) + (a1 + a2) - a0 - a3 + 16) >> 5

    k = 0
    if k < n:
        a2 = column(1) if n > 1 else a2
        a3 = column(3) if n > 3 else a3
        b2 = b3 = column(0) - lift()
        plane[:, 0] = b3
        k = 2
    if k < n:
        a0, a1, a2 = a1, a2, a3
        a3 = column(k + 3) if k + 3 < n else a3
        b3 = column(k) - lift()
        plane[:, k] = b3
        k += 2
    if k < n:
        b1, b2 = b2, b3
        a0, a1, a2 = a1, a2, a3
        a3 = column(k + 3) if k + 3 < n else a3
        b3 = column(k) - lift()
        plane[:, k] = b3
        plane[:, k - 3] = column(k - 3) + ((b1 + b2 + 1) >> 1)
        k += 2
    while k < n:
        a0, a1, a2, a3 = a1, a2, a3, column(k + 3) if k + 3 < n else zero
        b0, b1, b2 = b1, b2, b3
        b3 = column(k) - lift()
        plane[:, k] = b3
        plane[:, k - 3] = column(k - 3) + ((((b1 + b2) << 3) + (b1 + b2) - b0 - b3 + 8) >> 4)
        k += 2
    while k - 3 < n:
        b0, b1, b2 = b1, b2, b3
        if k >= 3:
            plane[:, k - 3] = column(k - 3) + ((b1 + b2 + 1) >> 1)
        k += 2


def _iw44_columns(plane, np):
    """iw44's inverse lifting down each column of `plane` at once
    (djvulibre's filter_bv), its border cases as they are."""
    rows = plane.shape[0]
    zero = np.zeros(plane.shape[1], np.int32)

    def row(y):
        return plane[y].astype(np.int32) if 0 <= y < rows else zero

    y = 0
    while y - 3 < rows:
        if y < rows:
            a = row(y - 1) + row(y + 1)
            b = row(y - 3) + row(y + 3)
            plane[y] = row(y) - (((a << 3) + a - b + 16) >> 5)
        if 6 <= y < rows:
            a, b = row(y - 4) + row(y - 2), row(y - 6) + row(y)
            plane[y - 3] = row(y - 3) + (((a << 3) + a - b + 8) >> 4)
        elif y >= 3:
            plane[y - 3] = row(y - 3) + ((row(y - 4) + row(y - 2 if y - 2 < rows else y - 4) + 1) >> 1)
        y += 2


def _iw44(chunks, ends):
    """(the luminance of a page's picture from its BG44 chunks, as greys,
    0 black, an uint8 numpy array of its rows from the top; how far it was
    decoded, "" when whole). the clock's `ends` stops the decoding, and
    what the chunks before gave is shown when at least the first came
    whole; _Late when not even that."""
    planes, sliced, stopped = None, 0, ""
    for serial, data in enumerate(chunks):
        if len(data) < 2 or data[0] != serial:
            raise DocumentError(f"its picture's chunk {serial + 1} is out of order")
        at = 2
        if serial == 0:
            if len(data) < 9:
                raise DocumentError("its picture's first chunk is cut")
            major, minor = data[2], data[3]
            if major & 0x7F != 1 or minor > 2:
                raise DocumentError(f"its picture is iw44 version {major & 0x7F}.{minor}, which is not read")
            width, height = int.from_bytes(data[4:6], "big"), int.from_bytes(data[6:8], "big")
            if not width or not height:
                raise DocumentError("its picture has no pixels")
            if width * height > IW44_MAX_PIXELS:
                raise DocumentError(f"its picture of {width:,} x {height:,} pixels is past the "
                                    f"{IW44_MAX_PIXELS:,} decoded here")
            colour = not major & 0x80
            delay = data[8] & 0x7F if minor >= 2 else 0
            at = 9 if minor >= 2 else 8
            blocks = ((width + 31) // 32) * ((height + 31) // 32)
            planes = [_Iw44Plane(blocks) for _ in range(3 if colour else 1)]
        zp, target, going = _Zp(data[at:], "iw44"), sliced + data[1], True
        # an empty chunk cost the whole decode, starving the other pages' ocr (review 2026-12-01)
        budget, spent = IW44_BLOCKS_PER_BYTE * max(1, len(data) - at), 0
        try:
            while going and sliced < target:
                if spent > budget:
                    stopped = (f"picture chunk {serial + 1} of {len(chunks)} decoded in part, and none after it: it "
                               f"names more slices than its {len(data) - at} bytes of data hold")
                    break
                going = planes[0].slice(zp, ends)
                spent += blocks
                if len(planes) > 1 and delay <= sliced:
                    going = planes[1].slice(zp, ends) | planes[2].slice(zp, ends) or going
                    spent += 2 * blocks
                sliced += 1
        except _Late:
            if not serial:
                raise
            stopped = f"the first {serial} of its {len(chunks)} picture chunks decoded, for want of time"
            break
        if stopped:
            break
    if planes is None:
        raise DocumentError("its picture has no chunks")
    luma = planes[0].image(width, height)
    # a grey picture's single plane is stored inverted (djvulibre's IWPixmap::get_pixmap)
    return ((luma + 128) if len(planes) > 1 else (127 - luma)).astype("uint8"), stopped


_READERS = {"docx": _docx, "xlsx": _xlsx, "pptx": _pptx, "odt": _odf, "ods": _odf, "odp": _odf, "epub": _epub,
            "xps": _xps, "iwork": _iwork, "xlsb": _xlsb, "hwpx": _hwpx}
_FILE_READERS = {"rtf": _rtf, "eml": _eml, "mht": _mht, "ipynb": _ipynb}
