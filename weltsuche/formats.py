"""pure readers for what fetch hands the model besides article text: a page's
link words, a sitemap, a feed, the data a javascript-built page embeds, gzip
files, file names from Content-Disposition, and office documents (docx,
xlsx, pptx, odt, ods, odp, epub, csv). no network, no disk: input in, text or
data out.

every input comes from a page the model picked, so every reader is bounded.
xml goes through ElementTree's expat, which caps entity expansion (billion
laughs, expat >= 2.4; 8 mb of expansion take about 1.4 s before it stops)
and resolves no external entity; it is parsed as it streams (_pull), so a
reader stops at its limit instead of building the whole tree, and a stream
stops at XML_MAX_ELEMENTS and XML_MAX_DEPTH. office files are zip archives,
opened only under the caps in _open_zip. the html readers (link_words,
structured) are linear in their input, which fetch caps (FETCH_MAX_BYTES).
"""

import csv
import io
import json
import posixpath
import re
import zipfile
import zlib
from collections import Counter
from datetime import datetime, timedelta
from email.message import Message
from email.utils import collapse_rfc2231_value, parsedate_to_datetime
from itertools import chain
from typing import Iterator, cast
from urllib.parse import unquote, urljoin, urlsplit
from xml.etree import ElementTree

from selectolax.lexbor import LexborHTMLParser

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


def _lines(text):
    """each line's whitespace collapsed, blank lines dropped."""
    return "\n".join(" ".join(line.split()) for line in text.split("\n") if line.strip())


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

# what fetch reads as a document, by file extension; files.READABLE and crawl
# derive from it
DOCUMENT_KINDS = frozenset({"pdf", "docx", "xlsx", "pptx", "odt", "ods", "odp", "epub", "csv", "tsv"})
_OFFICE_TYPES = {
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "docx",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": "xlsx",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation": "pptx",
    "application/vnd.oasis.opendocument.text": "odt",
    "application/vnd.oasis.opendocument.spreadsheet": "ods",
    "application/vnd.oasis.opendocument.presentation": "odp",
    "application/epub+zip": "epub",
    "text/csv": "csv",
    "application/csv": "csv",
    "text/tab-separated-values": "csv",
}
# the csv reader sniffs the delimiter, so a tsv reads as csv
_EXTENSIONS = {f".{kind}": "csv" if kind == "tsv" else kind for kind in DOCUMENT_KINDS - {"pdf"}}
# a file name that promises a download, not a page (fetch notes an html
# page served in its place)
DOWNLOAD_EXTENSIONS = {*_EXTENSIONS, ".pdf", ".doc", ".xls", ".ppt", ".rtf", ".zip", ".gz", ".tgz", ".7z", ".rar"}
# what a server says when it does not know the type: the bytes or the name
# decide (fetch.readable downloads these and judges their first bytes)
GENERIC_TYPES = {"", "application/octet-stream", "binary/octet-stream", "application/zip",
                 "application/x-zip-compressed", "application/download", "application/force-download",
                 "application/x-download"}
# types servers give csv files: plain text, and windows' mapping of .csv to excel
_CSV_BY_NAME = {"text/plain", "application/vnd.ms-excel"}


def office_kind(content_type, url, head, name=""):
    """"docx", "xlsx", "pptx", "odt", "ods", "odp", "epub" or "csv" for a
    document office_text reads, else None: by its declared type; for a
    generic type (octet-stream, zip) by its first bytes `head` (an odf or
    epub's stored mimetype member, an ooxml's word/, xl/, ppt/ members),
    then by the file name: `name` when given (a Content-Disposition's, for
    an address without one: download.php?id=5), else the url's."""
    ctype = (content_type or "").split(";")[0].strip().lower()
    if ctype in _OFFICE_TYPES:
        return _OFFICE_TYPES[ctype]
    if ctype.endswith("+csv"):
        # a vendor's csv (the bundesbank's application/vnd.bbk.data+csv),
        # like +json and +xml: its download address has no file name
        return "csv"
    ext = _EXTENSIONS.get(posixpath.splitext((name or urlsplit(url).path).lower())[1])
    if ctype in _CSV_BY_NAME:
        return "csv" if ext == "csv" else None
    if ctype not in GENERIC_TYPES:
        return None
    if head.startswith(b"PK\x03\x04"):
        return _zip_kind(head) or (ext if ext != "csv" else None)
    # a zip kind needs zip bytes; with none seen yet the name decides
    return ext if ext == "csv" or not head else None


def _zip_kind(head):
    name_len = int.from_bytes(head[26:28], "little")
    if head[30:30 + name_len] == b"mimetype":
        # odf and epub store this member first and unpacked, so its text sits in the head
        start = 30 + name_len + int.from_bytes(head[28:30], "little")
        size = int.from_bytes(head[18:22], "little")
        return _OFFICE_TYPES.get(head[start:start + size].decode("ascii", "replace").strip())
    for marker, kind in ((b"word/", "docx"), (b"ppt/", "pptx"), (b"xl/", "xlsx")):
        if marker in head:
            return kind
    return None


class _Text:
    """a document's text blocks up to max_chars, and its title; add() raises
    _Full past max_chars, which ends the reading."""

    def __init__(self, max_chars):
        self.max_chars, self.parts, self.size, self.title = max_chars, [], 0, ""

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


def office_text(body, kind, max_chars, content_type=""):
    """(text, title, notes) of an office document in the seekable binary file
    `body`, `kind` from office_kind. docx: paragraphs (headings with #, list
    items with -) and tables, footnote, endnote and comment marks ([^1],
    [^e1], [^c1]) with their texts after the body, then the headers and
    footers; xlsx and ods: each sheet under its name as a markdown table, at
    most SHEET_MAX_COLS columns, dates shown as dates; pptx and odp: slide
    by slide with the speaker notes; odt as docx; epub: the chapters in
    spine order; csv and tsv: one markdown table, decoded by the charset
    `content_type` declares, else by decode_html's own detection. the text
    stops past max_chars; `notes` says what was cut or skipped.
    DocumentError for a document that is broken or past a zip cap (named)."""
    out, notes = _Text(max_chars), []
    try:
        if kind == "csv":
            _csv(body, out, notes, content_type)
        elif kind in _READERS:
            with _open_zip(body) as zf:
                _READERS[kind](zf, out, notes)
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
    seen = _Once(notes, "sheet")
    sheets = [el for el in tree.iter() if _local(el.tag) == "sheet"]
    elements = 0
    for number, sheet in enumerate(sheets):
        if elements >= BOOK_MAX_ELEMENTS:
            later = ", ".join(repr(s.get("name") or "?") for s in sheets[number:])
            notes.append(f"sheets not read: {later} (the sheets before came to {elements:,} xml elements, "
                         f"past the cap of {BOOK_MAX_ELEMENTS:,})")
            return
        name = sheet.get("name") or "?"
        kind, target = rels.get(_rid(sheet), ("", ""))
        if not kind.endswith("/worksheet"):
            out.add(f"## {name}\n(a chart or macro sheet, not read)")
            continue
        if seen.again(target, repr(name)):
            continue
        rows, total, wide, cut, used = _xlsx_rows(zf, target, shared, styles, _Rows(out, f"## {name}\n"),
                                                  BOOK_MAX_ELEMENTS - elements)
        elements += used
        block, shown = rows.block()
        if wide:
            notes.append(f"sheet {name!r}: the first {SHEET_MAX_COLS} columns")
        if cut and not rows.more:
            notes.append(f"sheet {name!r}: the first {shown:,} rows" + (f" of {total:,}" if total else "") + f" ({cut})")
        if rows.more:
            notes.append(f"sheet {name!r}: the first {shown:,} rows" + (f" of {total:,}" if total else ""))
            later = [repr(s.get("name") or "?") for s in sheets[number + 1:]]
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


_READERS = {"docx": _docx, "xlsx": _xlsx, "pptx": _pptx, "odt": _odf, "ods": _odf, "odp": _odf, "epub": _epub}
