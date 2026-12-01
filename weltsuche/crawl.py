"""`crawl`: a site walked from one page, breadth first, and the links its
pages hold. the way to find what a server keeps but does not link from its
front page (manuals, datasheets, catalogues, price lists, part-number
tables), and to list what an open directory holds, subdirectories included.

how it walks:
- every page is read by fetch as raw html: walls, rescues and the cache as
  for any fetch, and each page once. requests to one host are spaced by
  fetch's host bucket (ENGINE_GAP_S plus jitter, about 6 s), so about 18
  pages of one site fit in CRAWL_DEADLINE_S (115 s), which bounds the whole
  walk, browser renders included; what was still queued then is named.
- the walk never leaves the start page's host (with or without www.): links
  to other hosts are listed, never followed, and a page that redirects off
  the site is not walked on. only links that look like pages are followed
  (no extension, or .html, .php, .asp, ...); a file link is listed, never
  downloaded. login, logout, admin, account and cart pages are not followed,
  and links to key or credential files (.env, .pem, id_rsa, .git/) are left
  out of the reply.
- an open directory listing (apache's "Index of /", nginx, lighttpd, iis,
  tomcat, python's http.server, an s3 or gcs bucket listing, and pages of the
  same shape) is walked into its subdirectories only: its parent and sort
  links (?C=M;O=A) are skipped, and its entries carry the size and date the
  listing shows. a crawl that starts on a listing stays below the start path.
- `match` filters the links returned, not the walk; `prefer` puts the pages
  whose url or link text name its words first within each level.
- a page that holds no link at all but runs scripts (a javascript app) is
  rendered in the real browser, at most BROWSER_RENDERS times per crawl.
- every cap says what it cut: pages queued and not read, links past
  max_links, pages one level past `depth`, and links past REPLY_MAX_CHARS
  of reply (fit=False for a caller that reads the reply itself).
- every skip is counted once per url (a menu link on every page is one).

the pages are cached by fetch (a day); the crawl itself is not, so a repeat
walks the cache and asks the network only for what failed before.
"""

import asyncio
import html as html_lib
import logging
import re
from collections import deque
from dataclasses import dataclass
from urllib.parse import parse_qs, quote, unquote, urljoin, urlsplit, urlunsplit

from pydantic import BaseModel, Field
from selectolax.parser import HTMLParser

from . import browser as browser_mod
from . import fetch as fetch_mod
from . import links as links_mod
from . import net
from .models import reply_json

log = logging.getLogger("weltsuche.crawl")

MAX_DEPTH = 4
MAX_PAGES = 60
MAX_LINKS = 1000
# the longest reply, measured as sent (models.reply_json): 300 links of an
# apache listing came to 48,629 characters (2026-11-24), so the default
# max_links stays inline even undeclared (claude code saves a longer reply
# of an undeclared tool to a file past 50,000), and a declared tool
# (anthropic/maxResultSizeChars 100,000, as research) holds up to this
REPLY_MAX_CHARS = 90_000
# characters of html read per page: as far as links.py reads one
PAGE_MAX_CHARS = 4_000_000
# pages read at once. one host is read one page at a time anyway (its
# bucket); more than one in flight lets cached pages and parsing overlap
CONCURRENCY = 3
# a browser render (up to browser.RENDER_BUDGET_S) is not begun with less
# of the deadline left than this
RENDER_MIN_S = 15
# a path walked with at most this many query strings: a calendar or a filter
# menu (?page=2&sort=...) would eat the whole page budget otherwise
QUERY_VARIANTS = 3
BROWSER_RENDERS = 2
URL_MAX = 400

# extensions of pages, walked; any other extension is a file, listed only
PAGE_EXTS = frozenset({"", "html", "htm", "shtml", "xhtml", "phtml", "php", "php3", "php4", "php5", "asp", "aspx",
                       "jsp", "jspx", "cfm", "cgi", "pl", "do", "action", "nsf"})

# sign-in, sign-out, admin, account and shop pages: not walked. a logout
# link would end a session, and admin and login pages are no part of what a
# crawl looks for
_TRAP = re.compile(
    r"/(?:log-?in|log-?out|log-?off|sign-?in|sign-?out|sign-?up|register|registration|wp-admin|wp-login\.php|"
    r"admin|administrator|account|my-?account|user/(?:login|register|password)|password|passwd|"
    r"phpmyadmin|cpanel|plesk|webmail|manager/html|"
    r"cart|checkout|basket|auth|oauth2?|sso)(?:[/.?#;]|$)", re.I)
_TRAP_QUERY = re.compile(
    r"(?:^|[&;])(?:(?:action|do|task|mode)=(?:log-?in|log-?out|sign-?in|sign-?out|register|edit|delete|remove|post|"
    r"reply)|replytocom=|add-to-cart=|share=|logout=)", re.I)

# key and credential files, and the folders that hold them: never listed,
# never walked
_SECRET = re.compile(
    r"(?:^|/)(?:\.env(?:\.[\w-]+)?|\.htpasswd|\.htaccess|\.git|\.svn|\.hg|\.bzr|\.ssh|\.aws|\.gnupg|\.docker|"
    r"\.npmrc|\.pypirc|\.netrc|\.pgpass|\.bash_history|id_(?:rsa|dsa|ecdsa|ed25519)(?:\.pub)?|"
    r"wp-config\.php[^/]*|[^/]*\.(?:pem|key|ppk|p12|pfx|jks|keystore|kdbx|ovpn))(?:/|$)", re.I)

# a link that hands out a file without naming its extension
# (download.php?id=5, /getfile/123): listed, never walked, it may be a big
# binary
_FILEISH_NAME = re.compile(
    r"^(?:download|downloadfile|download_file|filedownload|file_download|getfile|get_file|get-file|dl|attachment|"
    r"getattachment|getdoc|getdocument|showfile|viewfile|openfile|fetchfile|blob)"
    r"(?:\.(?:php|aspx?|ashx|jsp|cgi|pl))?$", re.I)
_FILEISH_QUERY = re.compile(r"(?:^|[&;])(?:download|dl|attachment|attachmentid|fileid|file_id|file|filename|"
                            r"docid|doc_id)=", re.I)
_ID = re.compile(r"^[\w-]{1,64}$")
# a folder named after a document type, its entries without an extension:
# ti.com links every datasheet and note as /lit/pdf/SLOA277 (2026-11-24)
_DOC_SEGMENTS = frozenset({"pdf", "pdfs", "xls", "xlsx", "doc", "docx", "ppt", "pptx", "zip"})

# -- directory listings ---------------------------------------------------------

# titles and headings of generated listings: apache, nginx, lighttpd, h5ai
# ("Index of /pub/"), python's http.server ("Directory listing for /"),
# tomcat ("Directory Listing For [/]"), jetty ("Directory: /"), iis ("host - /")
_INDEX_OF = re.compile(r"^index of\s*(?:/|\w+://)", re.I)
_LISTING_FOR = re.compile(r"^directory listing (?:for|of)\s*\[?/", re.I)
_JETTY = re.compile(r"^directory:\s*/", re.I)
_IIS_TITLE = re.compile(r"^[\w.-]+(?::\d+)? - /")
_APACHE_SORT = re.compile(r"""href=["']?\?c=[nmsd](?:;|&amp;|&)o=[ad]""", re.I)
# query strings of a listing's own views: apache's sort and format switches
# (C=M;O=A, F=1, V=1, P=*.pdf), and the sort menus of other listing pages.
# apache writes its switches in capitals: matched without re.I, a page's own
# ?p=2 is no view switch. files strips APACHE_VIEW_QUERY from listing hits
APACHE_VIEW_QUERY = re.compile(r"^(?:[COFVP]=[^;&]*)(?:[;&][COFVP]=[^;&]*)*$")
_SORT_MENU = re.compile(r"^(?:sort|order|dir|by)=", re.I)
_PARENT_TEXTS = frozenset({"parent directory", "parent directory/", "[to parent directory]", "..", "../", "up",
                           "go up", "up one level", "parent", "übergeordnetes verzeichnis"})

_DATE = re.compile(
    r"\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}(?::\d{2})?"
    r"|\d{1,2}-[A-Za-z]{3}-\d{4} \d{2}:\d{2}(?::\d{2})?"
    r"|\d{4}-[A-Za-z]{3}-\d{2} \d{2}:\d{2}(?::\d{2})?"
    r"|[A-Z][a-z]+day, [A-Z][a-z]+ \d{1,2}, \d{4}\s+\d{1,2}:\d{2}(?:\s*[AP]M)?"
    r"|\d{1,2}/\d{1,2}/\d{4}\s+\d{1,2}:\d{2}(?:\s*[AP]M)?"
    r"|\d{4}-\d{2}-\d{2}")
_US_DATE = re.compile(r"\d{1,2}/\d{1,2}/\d{4}\s+\d{1,2}:\d{2}")
_SIZE_CELL = re.compile(r"\d+(?:[.,]\d+)?\s?(?:[KMGTP](?:i?B)?|bytes|B)?", re.I)
_SIZE_TOKEN = re.compile(r"(?<![\w.,:/-])(\d+(?:[.,]\d+)?)\s?([KMGTP](?:i?B)?|bytes|B)?(?![\w:/-])", re.I)
_UNITS = {"": 1, "b": 1, "bytes": 1, "k": 1024, "m": 1024 ** 2, "g": 1024 ** 3, "t": 1024 ** 4, "p": 1024 ** 5}
_LINE = re.compile(r"\n|<br\s*/?>", re.I)
# an anchor of a <pre> listing line. no part of a match runs past the next
# "<a ", so a line is scanned once: the plain (.*?)</a> took 132 s on one
# 248 kb line of unclosed anchors, and grew with the square of its length
# (2026-11-24)
_ANCHOR = re.compile(r"""<a\s(?:(?!<a\s)[^>])*?href\s*=\s*(?:"([^"<]*)"|'([^'<]*)'|([^\s>]+))(?:(?!<a\s)[^>])*>"""
                     r"""((?:(?!<a\s).)*?)</a\s*>""", re.I | re.S)
# a tag; an unclosed "<" ends at the next one, so the scan stays linear
_TAGS = re.compile(r"<[^<>]*>")
# no match runs past the next <Contents>, and a prefix holds no tag: with
# (.*?) and re.S each unclosed <Contents> scanned to the end of the listing
# (32 kb took 1.5 s, and a listing may be 4 mb, 2026-11-25). possessive,
# so a block that never closes is given up without backtracking
_S3_KEY = re.compile(r"<Contents>([^<]*+(?:<(?!/?Contents>)[^<]*+)*+)</Contents>")
_S3_PREFIX = re.compile(r"<CommonPrefixes>\s*<Prefix>([^<]*)</Prefix>")


@dataclass
class Entry:
    """one entry of a directory listing."""
    url: str
    name: str
    is_dir: bool
    size: str = ""
    modified: str = ""


def human_size(n):
    """a byte count the way a person reads it: 1.2 MB, 340 KB, 812 B."""
    if n is None:
        return ""
    if n < 1024:
        return f"{n} B"
    if n < 1024 ** 2:
        return f"{n / 1024:.0f} KB"
    if n < 1024 ** 3:
        return f"{n / 1024 ** 2:.1f} MB"
    return f"{n / 1024 ** 3:.2f} GB"


def size_bytes(text):
    """the bytes a listing's size column means ("1.2M", "345K", "1234567",
    "1.2 MB"), None for no size ("-", "<dir>", "")."""
    m = re.fullmatch(r"\s*(\d+(?:[.,]\d+)?)\s?([KMGTP]?)(?:i?B|bytes)?\s*", text or "", re.I)
    if not m:
        return None
    number = float(m.group(1).replace(",", "."))
    return int(number * _UNITS[m.group(2).lower()])


def _text(node):
    return " ".join(node.text(separator=" ").split()) if node is not None else ""


def _dir_of(url, listing=False):
    """the directory `url` stands for: itself when its path ends in "/" (or
    for a listing, whose path names its directory), else the path up to its
    last "/"."""
    p = urlsplit(url)
    path = p.path or "/"
    if not path.endswith("/"):
        path = path + "/" if listing else path[: path.rfind("/") + 1]
    return urlunsplit((p.scheme, p.netloc, path, "", ""))


def path_style(host):
    """whether an object store host names the bucket in the path
    (s3.amazonaws.com/bucket/key, storage.googleapis.com/bucket/key)."""
    return host in ("s3.amazonaws.com", "storage.googleapis.com", "commondatastorage.googleapis.com") \
        or bool(re.fullmatch(r"s3[.-][\w.-]+\.amazonaws\.com", host))


def _s3_root(url):
    """(bucket root url, prefix) of an s3 or gcs listing url: virtual-hosted
    (bucket.s3.amazonaws.com/?prefix=a/) or path style
    (storage.googleapis.com/bucket?prefix=a/). a listing whose path is one
    segment names its bucket there, on any host: the objects of
    commondatastorage.googleapis.com/chromium-browser-snapshots/ were
    listed without the bucket, every url a 404 (2026-11-24)."""
    p = urlsplit(url)
    prefix = (parse_qs(p.query).get("prefix") or [""])[0]
    host = (p.hostname or "").lower()
    first, _, more = p.path.strip("/").partition("/")
    root = f"{p.scheme}://{p.netloc}/{first}" if first and (path_style(host) or not more) else f"{p.scheme}://{p.netloc}"
    return root, prefix


def listing_kind(html, url=""):
    """the kind of open directory listing a page is ("apache", "nginx",
    "lighttpd", "iis", "tomcat", "python", "jetty", "s3", "generic"), or ""
    for an ordinary page."""
    if not html:
        return ""
    head = html[:400_000]
    low = head.lower()
    if "<listbucketresult" in low[:4000]:
        return "s3"
    if "[to parent directory]" in low:
        return "iis"
    if 'summary="directory listing"' in low:
        return "lighttpd"
    if _APACHE_SORT.search(head):
        return "apache"
    tree = HTMLParser(head)
    title, h1 = _text(tree.css_first("title")), _text(tree.css_first("h1"))
    for t in (title, h1):
        if not t:
            continue
        if _INDEX_OF.match(t):
            if "lighttpd" in low:
                return "lighttpd"
            if "nginx" in low or 'href="../">../</a>' in low:
                return "nginx"
            return "apache"
        if _LISTING_FOR.match(t):
            return "tomcat" if "tomcat" in low or "[/" in t else "python"
        if _JETTY.match(t):
            return "jetty"
    if title and _IIS_TITLE.match(title) and "<pre" in low and ("&lt;dir&gt;" in low or _US_DATE.search(low)):
        return "iis"
    return "generic" if _looks_like_listing(tree, url) else ""


def _looks_like_listing(tree, url):
    """a listing of no known make: five or more links to entries of this
    directory, nearly every link one of them, and a link up to the parent."""
    if not url:
        return False
    base = _dir_of(url)
    bp = urlsplit(base)
    children = total = 0
    parent = False
    for a in tree.css("a[href]"):
        href = (a.attributes.get("href") or "").strip()
        if not href or href.startswith(("#", "javascript:", "mailto:")):
            continue
        try:
            target = urlsplit(urljoin(url, href))
        except ValueError:
            continue  # a malformed href (http://[::1) is no entry
        if target.scheme not in ("http", "https"):
            continue
        total += 1
        if target.netloc.lower() != bp.netloc.lower():
            continue
        path = target.path or "/"
        if path.startswith(bp.path) and len(path) > len(bp.path) and "/" not in path[len(bp.path):].rstrip("/"):
            children += 1 if not target.query else 0
        elif bp.path.startswith(path if path.endswith("/") else path + "/") and path != bp.path:
            parent = True
    return children >= 5 and children >= 0.8 * total and parent


def listing_entries(html, base, kind=""):
    """{url: Entry} of a listing page: every entry with whether it is a
    directory, and the size and date the listing shows where it shows them
    (apache and lighttpd tables, apache, nginx and iis <pre> lines, an s3
    bucket's xml). urls resolve as links.extract resolves them."""
    if kind == "s3" or "<listbucketresult" in html[:4000].lower():
        return _s3_entries(html, base)
    tree = HTMLParser(html)
    base_tag = tree.css_first("base[href]")
    if base_tag is not None:
        try:
            base = urljoin(base, base_tag.attributes.get("href") or "")
        except ValueError:
            pass  # a malformed <base>: the entries resolve against the page, as links.extract has them
    out = {}

    def add(href, name, size_text="", date="", dir_hint=False):
        href = html_lib.unescape((href or "").strip())
        if not href or href.startswith(("#", "?", "javascript:", "mailto:")):
            return
        try:
            url = urlunsplit(urlsplit(urljoin(base, href))._replace(fragment=""))
        except ValueError:
            return  # a malformed href (http://[::1): no entry, as links.extract has no link for it
        name = " ".join((name or "").split())
        if not name or name.endswith(("..>", "...", "…")):
            name = unquote(urlsplit(url).path.rstrip("/").rsplit("/", 1)[-1]) or name
        size = human_size(size_bytes(size_text)) if size_text else ""
        entry = out.get(url)
        if entry is None:
            out[url] = Entry(url, name, url.endswith("/") or dir_hint, size, date)
        else:
            entry.size = entry.size or size
            entry.modified = entry.modified or date
            entry.is_dir = entry.is_dir or dir_hint

    for tr in tree.css("tr"):
        anchors = [a for a in tr.css("a[href]") if not (a.attributes.get("href") or "").startswith("?")]
        if not anchors:
            continue
        a = anchors[0]
        name = _text(a)
        # the name's own cell is no size column, even for a file named "2019"
        cells = [c for c in (_text(td) for td in tr.css("td")) if c and c != name]
        date = next((m.group(0) for c in cells if (m := _DATE.search(c))), "")
        size = next((c for c in cells if _SIZE_CELL.fullmatch(c) and not _DATE.search(c)), "")
        add(a.attributes.get("href"), name, size, date, any(c.lower() in ("<dir>", "directory", "folder") for c in cells))
    for pre in tree.css("pre"):
        for line in _LINE.split(pre.html or ""):
            anchors = list(_ANCHOR.finditer(line))
            # on a line of several entries, an entry's columns are the text
            # up to the next anchor (nginx, apache), or from the one before
            # when the line starts with them (iis); a line is read once,
            # not once per anchor
            lead = bool(anchors) and bool(_TAGS.sub("", line[: anchors[0].start()]).strip())
            for i, m in enumerate(anchors):
                href = m.group(1) if m.group(1) is not None else (m.group(2) if m.group(2) is not None else m.group(3))
                if (href or "").startswith("?"):
                    continue
                name = html_lib.unescape(_TAGS.sub("", m.group(4))).strip()
                before = line[anchors[i - 1].end() if i else 0: m.start()]
                after = line[m.end(): anchors[i + 1].start() if i + 1 < len(anchors) else len(line)]
                own = before + " " + after if len(anchors) == 1 else (before if lead else after)
                rest = html_lib.unescape(_TAGS.sub(" ", own))
                dm = _DATE.search(rest)
                date = dm.group(0) if dm else ""
                if dm:
                    rest = rest[: dm.start()] + " " + rest[dm.end():]
                sizes = _SIZE_TOKEN.findall(rest)
                size = "".join(sizes[-1]) if sizes else ""
                add(href, name, size, date, "<dir>" in rest.lower())
    for a in tree.css("a[href]"):
        add(a.attributes.get("href"), _text(a))
    return out


def _s3_entries(xml, base):
    """an s3 / gcs ListBucketResult: objects with their size and date, and
    the common prefixes as directories (listed with delimiter=/)."""
    root, _ = _s3_root(base)
    # a bucket named in the path (storage.googleapis.com/bucket) is listed
    # as bucket?prefix=, one named in the host as /?prefix=
    lister = root + ("?" if urlsplit(root).path else "/?")
    out = {}
    for block in _S3_KEY.findall(xml):
        key = re.search(r"<Key>([^<]*)</Key>", block)
        if key is None:
            continue
        name = html_lib.unescape(key.group(1))
        if name.endswith("/"):
            continue  # a folder placeholder object
        size = re.search(r"<Size>(\d+)</Size>", block)
        date = re.search(r"<LastModified>([^<]{10,19})", block)
        url = f"{root}/{quote(name)}"
        out[url] = Entry(url, name.rsplit("/", 1)[-1], False, human_size(int(size.group(1))) if size else "",
                         date.group(1).replace("T", " ") if date else "")
    for prefix in _S3_PREFIX.findall(xml):
        prefix = html_lib.unescape(prefix)
        url = f"{lister}prefix={quote(prefix)}&delimiter=/"
        out[url] = Entry(url, prefix.rstrip("/").rsplit("/", 1)[-1] + "/", True)
    return out


# -- the reply ------------------------------------------------------------------

class CrawledPage(BaseModel):
    """one page the walk read, or why it could not (`error`, and fetch's
    `tried`). `listing`: an open directory listing, of this make. `document`:
    the link led to a document (pdf, text, an office file, a feed, json), listed
    among the links."""
    url: str
    status: int | None = None
    title: str = ""
    links_found: int = 0
    listing: str = ""
    document: str = ""
    via: str = ""
    error: str = ""
    tried: list[str] = Field(default_factory=list)


class CrawlLink(BaseModel):
    """a link the walked pages hold, with the page it was found on first;
    for an entry of a directory listing, whether it is a directory and the
    size and date the listing shows."""
    url: str
    text: str = ""
    found_on: str
    is_dir: bool = False
    size: str = ""
    modified: str = ""


class CrawlReply(BaseModel):
    """`pages_crawled` in the order read; `links` in the order found, each
    once; `total_links` before the max_links cap; `notes` say what was
    skipped or cut and why; `error` why the walk could not start;
    `timed_out` the deadline (CRAWL_DEADLINE_S) cut the walk short, so a
    later crawl, from the cache, gets further."""
    start: str
    pages_crawled: list[CrawledPage] = Field(default_factory=list)
    links: list[CrawlLink] = Field(default_factory=list)
    total_links: int = 0
    notes: list[str] = Field(default_factory=list)
    error: str = ""
    timed_out: bool = False


# -- url helpers ------------------------------------------------------------------

def host_of(url):
    """the host without "www.", lower-case."""
    try:
        return (urlsplit(url).hostname or "").lower().removeprefix("www.")
    except ValueError:
        return ""


def same_site(a, b):
    """whether two hosts (host_of) are one site: equal, or one a subdomain
    of the other."""
    return bool(a and b) and (a == b or a.endswith("." + b) or b.endswith("." + a))


def _port(url):
    """the port a url is read on, its scheme's default included; None for
    one that is no number."""
    p = urlsplit(url)
    try:
        return p.port or (443 if p.scheme == "https" else 80)
    except ValueError:
        return None


def _key(url):
    """a url as the walk tells pages apart: scheme, www., a default port, a
    fragment, a trailing slash and percent-escapes (%28 for "(") make no
    other page."""
    p = urlsplit(url)
    try:
        port = p.port
    except ValueError:
        port = None
    netloc = host_of(url) + (f":{port}" if port not in (None, 80, 443) else "")
    path = unquote(p.path or "/").rstrip("/") or "/"
    return netloc + path + (f"?{unquote(p.query)}" if p.query else "")


def ext_of(url):
    """the extension of a url's last path segment, lower-case, "" without
    one ("v2.1" has none: an extension has a letter)."""
    try:
        name = unquote(urlsplit(url).path).rstrip("/").rsplit("/", 1)[-1]
    except ValueError:
        return ""
    if "." not in name or urlsplit(url).path.endswith("/"):
        return ""
    ext = name.rsplit(".", 1)[1].lower()
    return ext if re.fullmatch(r"[a-z0-9]{1,8}", ext) and re.search(r"[a-z]", ext) else ""


def fileish(url):
    """whether a url without a file extension hands out a file
    (download.php?id=5, /getfile/123, ?attachment=7)."""
    p = urlsplit(url)
    if p.path.endswith("/") and not p.query:
        return False
    parts = [s for s in unquote(p.path).split("/") if s]
    last = parts[-1] if parts else ""
    if _FILEISH_NAME.match(last):
        return True
    if len(parts) >= 2 and _FILEISH_NAME.match(parts[-2]) and _ID.match(last) and any(c.isdigit() for c in last):
        return True
    if len(parts) >= 2 and parts[-2].lower() in _DOC_SEGMENTS and "." not in last and _ID.match(last):
        return True
    return bool(p.query) and bool(_FILEISH_QUERY.search(p.query)) and ext_of(url) in PAGE_EXTS


def secret(url):
    """whether a url names a key or credential file, or a folder of them, in
    its path or in a query value: an s3 bucket lists its .git/ folder as
    ?prefix=.git/, which the path check alone walked and listed (2026-11-24)."""
    try:
        p = urlsplit(url)
        values = [v for vs in parse_qs(p.query).values() for v in vs]
    except ValueError:
        return False
    return any(_SECRET.search(unquote(part)) for part in (p.path, *values))


def trap(url):
    """whether a url is a sign-in, sign-out, admin, account or shop page."""
    p = urlsplit(url)
    return bool(_TRAP.search(p.path or "")) or bool(p.query and _TRAP_QUERY.search(p.query))


def private_host(url):
    """whether a url's host, as written, is this machine or the local
    network: "localhost", an address (127.0.0.1, [::1], 10.x), or a number
    curl reads as one (net.numeric_host). refused without a lookup, so links
    to such hosts are never listed or walked."""
    try:
        host = (urlsplit(url).hostname or "").lower()
    except ValueError:
        return False  # no host to read: the caller refuses the url as malformed
    if host in ("localhost", "localhost.localdomain") or host.endswith(".localhost"):
        return True
    address = net.numeric_host(host) or host
    try:
        net.vet_ip(url, address)
    except net.UnsafeUrl:
        return True
    except ValueError:
        return False  # a name, not an address: fetch vets it when it is read
    return False


def _start_url(url):
    url = str(url or "").strip()
    if url and "://" not in url.split("/")[0] and not url.startswith(("http:", "https:")) and "." in url.split("/")[0]:
        url = "https://" + url  # "example.com/x", as fetch takes it
    return url


# fetch's reply kinds that are a document with no html to walk
DOCUMENT_KINDS = ("pdf", "text", "document", "list", "json", "data", "image")


# -- the walk -------------------------------------------------------------------------

@dataclass
class _Visit:
    page: CrawledPage
    html: str | None = None
    base: str = ""
    how: str = ""
    cut: bool = False


async def _render(rt, url, lang, left):
    """(html, final url) of a page rendered in the real browser within
    `left` seconds, or (None, why). browser.render when this build has it,
    else fetch's browser route. the bound is the crawl's: a render of up to
    RENDER_BUDGET_S, run after the walk's own deadline check, ran past it."""
    render = getattr(browser_mod, "render", None)
    try:
        async with asyncio.timeout(left):
            if render is not None:
                try:
                    r = await render(rt, url, lang, budget_s=max(1.0, left - 1))
                except net.UnsafeUrl as e:
                    return None, f"refused: {e}"
                except Exception as e:  # noqa: BLE001 - BrowserError and playwright's own: the walk goes on
                    return None, f"browser: {type(e).__name__}: {str(e)[:200]}"
                if getattr(r, "wall", ""):
                    return None, f"browser: still a wall ({r.wall})"
                return (r.html or None), (r.final_url or url)
            page = await fetch_mod.fetch(rt, url, lang, max_chars=PAGE_MAX_CHARS, raw=True, route="browser")
    except TimeoutError:
        return None, f"browser: no render within the {left:.0f}s left of the crawl's deadline (CRAWL_DEADLINE_S)"
    if page.error:
        return None, page.error
    return page.text, (page.via if page.via.startswith("http") else url)


async def _visit(rt, url, lang, rescue, fresh, hosts):
    reply = await fetch_mod.fetch(rt, url, lang, max_chars=PAGE_MAX_CHARS, raw=True, rescue=rescue, fresh=fresh)
    page = CrawledPage(url=url, status=reply.status, title=(reply.title or "")[:200])
    if reply.error:
        page.error = reply.error
        page.tried = [t[:200] for t in reply.tried[:6]]
        return _Visit(page)
    base, how = links_mod.base_of(reply, url)
    if base != url:
        page.via = reply.via
    if not any(same_site(host_of(base), h) for h in hosts):
        # a redirect to another site: its links are that site's, and the
        # walk does not follow it there
        page.error = f"redirected off the site to {base}; not walked"
        return _Visit(page)
    if reply.kind in DOCUMENT_KINDS:
        page.document = reply.kind
        return _Visit(page, base=base, how=how)
    return _Visit(page, html=reply.text, base=base, how=how, cut=bool(reply.truncated))


def _listing_skip(url, text, page_dir):
    """"sort" for a listing's own view links (?C=M;O=A), "parent" for links
    up the tree or to the directory itself, "" for an entry."""
    p, d = urlsplit(url), urlsplit(page_dir)
    t = " ".join((text or "").split()).lower()
    if host_of(url) == host_of(page_dir):
        path = p.path or "/"
        if p.query and (path.rstrip("/") == d.path.rstrip("/") or APACHE_VIEW_QUERY.match(p.query)
                        or _SORT_MENU.match(p.query)):
            return "sort"
        if not p.query and d.path.startswith(path if path.endswith("/") else path + "/"):
            return "parent"
    if t in _PARENT_TEXTS:
        return "parent"
    return ""


def _below(url, page_dir):
    """whether `url` lies below the directory `page_dir` on its host."""
    p, d = urlsplit(url), urlsplit(page_dir)
    if host_of(url) != host_of(page_dir):
        return False
    path = p.path or "/"
    return path.startswith(d.path) and len(path) > len(d.path)


def _s3_below(url, page_url):
    """for an s3 listing: whether `url` is a listing of a deeper prefix of
    the same bucket."""
    root, prefix = _s3_root(page_url)
    sub_root, sub_prefix = _s3_root(url)
    return sub_root == root and sub_prefix.startswith(prefix) and len(sub_prefix) > len(prefix)


def _words(text):
    return [w for w in re.split(r"[\W_]+", (text or "").lower()) if len(w) >= 2]


async def crawl(rt, url, match=None, depth=1, max_pages=20, same_site=True, max_links=300, lang=None, prefer=None,
                rescue=True, fresh=False, deadline_s=None, fit=True):
    """walk the site from `url` breadth first, `depth` links deep, reading at
    most `max_pages` pages, and return the links found as a CrawlReply.
    `same_site` keeps only links on the start page's site (with its
    subdomains) in the reply; the walk itself never leaves the host either
    way. `fit=False` (a caller that reads the reply itself, find_files)
    skips the REPLY_MAX_CHARS cut. never raises: a failure comes back in
    `error` or in its page's `error`."""
    try:
        reply = await _crawl(rt, url, match, depth, max_pages, same_site, max_links, lang, prefer, rescue, fresh,
                             deadline_s)
        return _fit(reply) if fit else reply
    except Exception as e:  # the tool reply names the failure; the log keeps the traceback
        log.exception("crawl: %s", url)
        return CrawlReply(start=str(url or ""), error=net.bug(e))


async def _crawl(rt, url, match, depth, max_pages, same_site_only, max_links, lang, prefer, rescue, fresh, deadline_s):
    start = _start_url(url)
    reply = CrawlReply(start=start or str(url or ""))
    if not start:
        reply.error = "no url to crawl"
        return reply
    try:
        net.check_scheme(start)
        if not urlsplit(start).hostname:
            raise net.UnsafeUrl(f"{start}: no host")
    except net.UnsafeUrl as e:
        reply.error = f"refused: {e}"
        return reply
    except ValueError as e:
        reply.error = f"not a url: {start[:200]} ({e})"
        return reply
    if private_host(start):
        reply.error = f"refused: {start} is an address on this machine or the local network; crawl walks the public web only"
        return reply
    try:
        ok = links_mod.Matcher(match)
    except ValueError as e:
        reply.error = f"match {match!r} not used: {e}"
        return reply
    depth = max(0, min(int(depth if depth is not None else 1), MAX_DEPTH))
    max_pages = max(1, min(int(max_pages if max_pages is not None else 20), MAX_PAGES))
    max_links = max(1, min(int(max_links if max_links is not None else 300), MAX_LINKS))
    deadline = float(deadline_s or rt.config.CRAWL_DEADLINE_S)
    notes = reply.notes
    if ext_of(start) not in PAGE_EXTS:
        # a file: what is worth walking is the directory it sits in
        folder = _dir_of(start)
        notes.append(f"{start} is a file ({ext_of(start)}), not a page: crawled its directory {folder} instead")
        start = folder
    loop = asyncio.get_running_loop()
    end = loop.time() + deadline
    pref = _words(prefer)
    hosts = {host_of(start)}
    # the ports the walk reads: the start's, and http's and https's. a page
    # can link its own host's other services (:6379, :22); those are no pages
    ports = {_port(start), 80, 443}
    root_dir = ""  # set when the start page is a listing: the walk stays below it

    current = deque([(start, 0, "", "")])  # url, level, the page that linked it, its link text
    upcoming = []
    seen = {_key(start)}
    variants = {}
    found = {}
    # distinct urls per reason a link was skipped: a menu link on every page
    # is one link
    skips = {name: set() for name in ("sort", "parent", "offsite_walk", "trap", "secret", "offsite", "unmatched",
                                      "private", "variants", "long")}

    class _Counts:
        def __getitem__(self, name):
            return len(skips[name])

    counts = _Counts()
    deeper = set()
    renders = BROWSER_RENDERS
    stopped = ""

    def score(item):
        hay = f"{unquote(item[0])} {item[3]}".lower()
        return sum(1 for w in pref if w in hay)

    async def matched(pairs):
        """the (url, text) of `pairs` that match `match`. a regex that runs
        out of time (MatchStopped) ends the walk: none match from then on."""
        nonlocal stopped
        if reply.error:
            return set()
        try:
            return {pair for pair, hit in zip(pairs, await ok.which(pairs)) if hit}
        except links_mod.MatchStopped as e:
            stopped = reply.error = str(e)
            return set()

    def listed(link_url, text, found_on, entry=None, *, hits):
        """put a link in the reply unless a filter says no; whether it is
        there. `hits`: the (url, text) pairs that match."""
        k = _key(link_url)
        if secret(link_url):
            skips["secret"].add(k)
            return False
        if private_host(link_url):
            skips["private"].add(k)
            return False
        if same_site_only and not same_site(host_of(link_url), host_of(start)):
            skips["offsite"].add(k)
            return False
        if (link_url, text) not in hits:
            skips["unmatched"].add(k)
            return False
        if k not in found:
            found[k] = CrawlLink(url=link_url, text=(entry.name if entry else text)[:160], found_on=found_on,
                                 is_dir=bool(entry and entry.is_dir), size=entry.size if entry else "",
                                 modified=entry.modified if entry else "")
        return True

    def walk(link_url, level, found_on, text, folder=False):
        """queue a page one level down. `folder`: a bucket's prefix listing,
        a directory whose name is its query: no QUERY_VARIANTS cap (it let 3
        of chromium-browser-snapshots' 33 folders be walked, 2026-11-24)."""
        k = _key(link_url)
        if k in seen:
            return
        if len(link_url) > URL_MAX:
            skips["long"].add(k)
            return
        if level >= depth:
            deeper.add(k)
            return
        if urlsplit(link_url).query and not folder:
            path_key = k.split("?", 1)[0]
            if variants.get(path_key, 0) >= QUERY_VARIANTS:
                skips["variants"].add(k)
                return
            variants[path_key] = variants.get(path_key, 0) + 1
        seen.add(k)
        upcoming.append((link_url, level + 1, found_on, text))

    while len(reply.pages_crawled) < max_pages and not reply.error:
        if not current:
            if not upcoming:
                break
            # within a level, the pages that name `prefer` first (sorted is stable)
            current = deque(sorted(upcoming, key=lambda item: -score(item)) if pref else upcoming)
            upcoming = []
        if loop.time() >= end:
            stopped = f"stopped after {deadline:.0f}s (CRAWL_DEADLINE_S)"
            break
        batch = [current.popleft() for _ in range(min(CONCURRENCY, len(current), max_pages - len(reply.pages_crawled)))]
        tasks = [asyncio.ensure_future(_visit(rt, u, lang, rescue, fresh, hosts)) for u, *_ in batch]
        done, pending = await asyncio.wait(tasks, timeout=max(0.1, end - loop.time()))
        for t in pending:
            t.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
            stopped = f"stopped after {deadline:.0f}s (CRAWL_DEADLINE_S)"
        for (page_url, level, found_on, text), task in zip(batch, tasks):
            if task not in done or task.cancelled():
                reply.pages_crawled.append(CrawledPage(url=page_url, error=f"not finished within the crawl's {deadline:.0f}s (CRAWL_DEADLINE_S)"))
                continue
            if task.exception() is not None:
                e = task.exception()
                log.error("crawl: reading %s failed", page_url, exc_info=e)
                reply.pages_crawled.append(CrawledPage(url=page_url, error=net.bug(e)))
                continue
            visit = task.result()
            page = visit.page
            reply.pages_crawled.append(page)
            if page.document:
                # the link led to a document after all: it is a find, not a page
                pair = (page_url, text or page.title)
                listed(*pair, found_on or page_url, hits=await matched([pair]))
                continue
            if visit.html is None:
                continue
            html, base = visit.html, visit.base
            if level == 0:
                hosts.add(host_of(base))
                ports.add(_port(base))
                if visit.how:
                    notes.append(f"the start page was read from {visit.how}; its links lead to the live site")
            if visit.cut:
                notes.append(f"{page_url}: only its first {PAGE_MAX_CHARS} characters were read")
            kind = await asyncio.to_thread(listing_kind, html, base)
            found_links, _, blanked = await asyncio.to_thread(links_mod.extract, html, base)
            if not found_links and kind != "s3" and renders and "<script" in html.lower() and len(html) > 1000:
                # an app shell: its links exist only once its scripts ran
                renders -= 1
                left = end - loop.time()
                if left < RENDER_MIN_S:
                    page.error = (f"no links in the html, and {max(0.0, left):.0f}s left of the crawl's deadline are "
                                  f"too few for a browser render (CRAWL_DEADLINE_S); crawl this page on its own")
                else:
                    rendered, final = await _render(rt, page_url, lang, left)
                    if rendered is None:
                        page.error = f"no links in the html, and the browser render failed: {final}"
                    elif not any(same_site(host_of(final), h) for h in hosts):
                        page.error = f"the browser was redirected off the site to {final}; not walked"
                    else:
                        html, base = rendered, final
                        kind = await asyncio.to_thread(listing_kind, html, base)
                        found_links, _, blanked = await asyncio.to_thread(links_mod.extract, html, base)
                        page.via = page.via or "browser"
                if page.error:
                    continue
            if blanked:
                notes.append(f"{page_url}: {blanked} malformed link{'s' if blanked > 1 else ''} (like "
                             f"http://[::1) left out")
            page.listing = kind
            entries = await asyncio.to_thread(listing_entries, html, base, kind) if kind else {}
            if kind == "s3":
                # a bucket's xml has no anchors: its entries are the links
                page.links_found = len(entries)
                hits = await matched([(u, entry.name) for u, entry in entries.items()])
                for u, entry in entries.items():
                    if entry.is_dir and _s3_below(u, base) and not secret(u):
                        walk(u, level, page_url, entry.name, folder=True)
                    listed(u, entry.name, page_url, entry, hits=hits)
                if "<istruncated>true</istruncated>" in html.lower():
                    notes.append(f"{page_url}: the bucket lists more keys than this page holds (IsTruncated); "
                                 f"its next page is not walked")
                continue
            page.links_found = len(found_links)
            page_dir = _dir_of(base, listing=True) if kind else ""
            if level == 0 and kind:
                root_dir = page_dir
            hits = await matched([(link.url, link.text) for link in found_links])
            for link in found_links:
                u = link.url
                entry = entries.get(u)
                walked_off = False
                if kind:
                    why = _listing_skip(u, link.text, page_dir)
                    if why:
                        skips[why].add(_key(u))
                        continue
                    is_dir = entry.is_dir if entry else u.endswith("/")
                    if is_dir and _below(u, page_dir) and _port(u) in ports and not secret(u):
                        walk(u, level, page_url, link.text)
                elif host_of(u) not in hosts or _port(u) not in ports:
                    walked_off = True
                elif trap(u):
                    skips["trap"].add(_key(u))
                elif (not root_dir or _below(u, root_dir)) and ext_of(u) in PAGE_EXTS and not fileish(u) \
                        and not secret(u) and not private_host(u):
                    walk(u, level, page_url, link.text)
                if listed(u, link.text, page_url, entry, hits=hits) and walked_off:
                    skips["offsite_walk"].add(_key(u))

    # -- what the reply says about itself
    reply.timed_out = bool(stopped)
    pages = reply.pages_crawled
    listings = [p for p in pages if p.listing]
    failed = [p for p in pages if p.error]
    if pages and pages[0].error and not pages[0].document:
        reply.error = f"the start page could not be read: {pages[0].error}"
    links = list(found.values())
    reply.total_links = len(links)
    reply.links = links[:max_links]
    summary = (f"read {len(pages)} page{'s' if len(pages) != 1 else ''}"
               + (f" ({len(listings)} directory listing{'s' if len(listings) != 1 else ''})" if listings else "")
               + f", {len(links)} distinct links" + (f" match {match!r}" if match else "")
               + (f", the first {max_links} returned (raise max_links, or narrow with match)" if len(links) > max_links else ""))
    notes.insert(0, summary)
    queued = list(current) + upcoming
    if queued:
        first = ", ".join(u for u, *_ in queued[:3])
        cause = stopped or f"max_pages={max_pages} reached"
        notes.append(f"{cause}: {len(queued)} more pages were queued and not read (first: {first}); "
                     f"raise max_pages, or crawl from one of them")
    elif stopped:
        notes.append(stopped)
    if deeper:
        notes.append(f"{len(deeper)} pages one level deeper than depth={depth} were not walked (raise depth to follow them)")
    if failed:
        notes.append(f"{len(failed)} page{'s' if len(failed) != 1 else ''} could not be read (see pages_crawled)")
    said = {
        "unmatched": f"links did not match {match!r} (match filters the reply, not the walk)",
        "offsite": "links to other sites left out (same_site=true)",
        "offsite_walk": "links to other hosts or ports listed, not walked (the walk stays on the start page's host)",
        "trap": "login, logout, admin, account or cart links not walked",
        "secret": "links to key or credential files left out",
        "private": "links to addresses on a local network left out",
        "sort": "sort and view links of directory listings skipped",
        "parent": "parent-directory links of listings not walked",
        "variants": f"links not walked: more than {QUERY_VARIANTS} query strings on one path",
        "long": f"links longer than {URL_MAX} characters not walked",
    }
    for name, text in said.items():
        if counts[name]:
            notes.append(f"{counts[name]} {text}")
    return reply


def cut_list(reply, field, size, limit):
    """(the first items of reply.<field>, the reply's size as sent with
    them): cut from the end until the reply of `size` characters fits
    `limit`, or ten are left. files.fit cuts its files the same way."""
    items = list(getattr(reply, field))
    while size > limit and len(items) > 10:
        items = items[:max(10, int(len(items) * limit / size * 0.95))]
        size = len(reply_json(reply.model_copy(update={field: items})))
    return items, size


def _fit(reply):
    """the reply cut to REPLY_MAX_CHARS as sent, links from the end, then
    the tried lists of failed pages (60 pages that failed every rescue are
    over the limit with no link at all), each cut said in the notes."""
    size = len(reply_json(reply))
    if size <= REPLY_MAX_CHARS:
        return reply
    pages, notes = reply.pages_crawled, list(reply.notes)
    links, size = cut_list(reply, "links", size, REPLY_MAX_CHARS)
    if len(links) < len(reply.links):
        notes.append(f"{len(reply.links) - len(links)} more links left out to keep the reply under {REPLY_MAX_CHARS} "
                     f"characters (narrow with match, or lower max_links)")
    if size > REPLY_MAX_CHARS:
        pages = [p.model_copy(update={"tried": p.tried[:1]}) if len(p.tried) > 1 else p for p in pages]
        notes.append(f"the tried lists of the pages that failed were cut to their first entry to keep the reply "
                     f"under {REPLY_MAX_CHARS} characters; fetch one of them for its whole list")
    return reply.model_copy(update={"links": links, "pages_crawled": pages, "notes": notes})
