"""`site_search`: search inside one website with the site's own search.

web engines index forums, shops, wikis and docs sites badly: last week's
thread, a product's variants, a section deep in a manual are often missing
from their index. nearly every such site has a search of its own, and most
of those answer a plain client; this module finds out how a site searches
and asks it, as a person would type into the site's search box.

discovery runs once per site (the method that worked is cached a week):
  1. the homepage (or the page given), read like any fetch: walls, rescues
  2. its markup: the platform it runs on and the search api that implies
     (discourse, mediawiki, wordpress, woocommerce, shopify, phpbb,
     vbulletin, xenforo, invision, smf, mybb, discuz, flarum, nodebb, lemmy,
     mastodon, gitea/forgejo, gitlab, ghost, magento, prestashop, read the
     docs, sphinx, mkdocs, mdbook, algolia docsearch, a static json index)
  3. its opensearch descriptor (<link rel="search">): the results template,
     and the suggestions template
  4. its search forms: a GET form with a search box
  5. generic patterns (/search?q=, /?s=, ...), tried with care
the candidates are then tried best data first (a json api before an html
page; a docs site's own index before its javascript search page), at most
MAX_TRIES of them, until one answers. an html page counts as an answer only
when it shows the query back and its links mention it; a json api or a
local index is trusted to say "nothing found". a site that walls off plain
clients (its homepage opened only in the real browser) has its search read
in the browser too, json apis included; a javascript search page gets one
browser render. when the site's own search cannot be used, or finds
nothing, the web engines are asked with site: (the "deep" set). every try
that failed is in `tried` with its reason; nothing is dropped without a
note. a site where every try answered "not here" (404s, pages that ignore
the query) is remembered as such for NONE_TTL_S, so its probes are not
repeated for every query; walls, javascript challenges, 5xx and network
errors never are, nor a site whose homepage was a wall.

a call ends within CALL_DEADLINE_S, the pages it reads included: the own
search, the web engines and the reads each get their share, and the
fetches, renders and engine searches inside are handed what is left of it
(search.with_limits), so they stop in time and say what they did not finish.

all network goes through fetch (vetted urls, walls, anubis tolls, charsets)
and the browser module, except the algolia api, a fixed public host reached
through rt.http.
"""

import asyncio
import codecs
import inspect
import ipaddress
import logging
import re
import time
import xml.etree.ElementTree as ET
from dataclasses import asdict, dataclass, field, replace
from email.utils import parsedate_to_datetime
from html import unescape
from urllib.parse import parse_qsl, quote, quote_plus, unquote, unquote_plus, urljoin, urlsplit, urlunsplit

from curl_cffi.requests.exceptions import DNSError, RequestException
from pydantic import BaseModel, Field
from selectolax.lexbor import LexborHTMLParser
from selectolax.parser import HTMLParser

from . import browser as browser_mod
from . import fetch as fetch_mod
from . import jsonshape
from . import net
from . import search as search_mod
from .engines.common import plain, query_tokens
from .models import FetchReply, FetchRequest, reply_json
from .projects import CONTROL_CHARS, INVISIBLE_CHARS
from .text import decode_html, strip

log = logging.getLogger("weltsuche.sitesearch")

# part of every cached reply's and method's key: raise when their shape or
# meaning changes, so older entries are not read back. replies 2: the entry
# carries its own ttl (a degraded answer is kept briefly). methods 2: walls
# and challenges no longer count as "not here", so the "none" entries of 1
# (community.mybb.com's, behind a reload wall) are not read back, nor the
# gitlab search of 1, which ordered a guest's hits by "similarity"
DOC_VERSION = 2
METHOD_VERSION = 2
# how a site searches changes with a relaunch, not weekly
METHOD_TTL_S = 7 * 86400
# a forum moves within hours; a site search a few hours old is still fresh
RESULT_TTL_S = 6 * 3600
# an answer of the web engines given because the site's own search failed
# for a reason that may pass (a wall, a timeout, a 5xx, a pause): kept this
# long only, so the site's own search is asked again soon
DEGRADED_TTL_S = 15 * 60
# the whole call, the pages read included. a slow site, slow engines and
# read=3 made one call of 240 s (2026-11-24: 100 s own search, 60 s engines,
# the pages after with no bound at all); a model waits idle for all of it
CALL_DEADLINE_S = 110
# the site's own search (discovery, its tries, browser renders) gets at most
# this, and never so much that the web engines get less than WEB_MIN_S and
# the pages (read>0) less than PAGES_MIN_S of the call
OWN_SEARCH_S = 70
WEB_MIN_S = 25
PAGES_MIN_S = 15
# the site's spelling suggestions are a nicety: never more than this
SUGGEST_S = 10
# the host's name looked up before anything goes out
VET_S = 20
# a fetch, a render or a try is not begun with less than this left
STEP_MIN_S = 4
# search requests one discovery sends: each costs a spaced request to the
# site (ENGINE_GAP_S apart), and a site that answers none of five tries is
# better asked through the web engines than hammered further
MAX_TRIES = 5
MAX_RESULTS = 100
READ_MAX = 10
# a site search takes keywords; a longer query is cut (at a word) with a
# note: 100,000 characters went out as a url of 300 kb (2026-11-24)
QUERY_MAX_CHARS = 300
# page text a reply with read>0 carries at most, split over the pages (as
# research does), so the reply stays inline; with the results it must fit
# REPLY_MAX_CHARS, the size server.py declares for the tool
PAGES_BUDGET_CHARS = 78000
REPLY_MAX_CHARS = 100_000
# result links one results page yields at most, and the links read on it:
# one container of 5,000 links that all named the query took 18 s, its text
# read again for every link (2026-11-24)
HTML_HITS_MAX = 200
HTML_LINKS_MAX = 30_000
# scripts read to find an algolia docsearch config the page does not inline:
# a few on a hint (the word docsearch), more once the page preconnects to
# an algolia app (then the site surely searches there; tailwindcss.com,
# 2026-11-24, ships it in one of 15 hash-named next.js chunks). a week of
# searches then costs no request to the site at all
SCRIPT_SCAN_MAX = 3
SCRIPT_SCAN_KNOWN_APP = 8
HOME_MAX_CHARS = 3_000_000
JSON_MAX_CHARS = 10_000_000
# docs.python.org's searchindex.js was 5.6 mb on 2026-11-24
INDEX_MAX_CHARS = 40_000_000
SNIPPET_CHARS = 300
FALLBACK_ENGINES = ("deep",)
# the algolia api states its own limits; it does not judge timing
ALGOLIA_GAP_S = 1.0

# what `method` can force: a platform's own api, one way of searching, or
# the web engines alone
FAMILIES = ("auto", "web", "opensearch", "discourse", "mediawiki", "wordpress", "woocommerce", "shopify", "phpbb",
            "vbulletin", "xenforo", "invision", "smf", "mybb", "discuz", "flarum", "nodebb", "lemmy", "mastodon",
            "gitea", "gitlab", "ghost", "magento", "prestashop", "algolia", "readthedocs", "sphinx", "mkdocs",
            "mdbook", "jsonindex", "form", "pattern")


# -- replies -------------------------------------------------------------------------

class SiteHit(BaseModel):
    """one result of a site's own search, in the site's order. `snippet`
    starts with what the site says about it (author, replies, price), then
    its text; `date` is yyyy-mm-dd where the site gives one."""
    title: str
    url: str
    snippet: str = ""
    date: str = ""


class SiteSearchReply(BaseModel):
    """`how` names the method that answered (a json api, a local index, an
    html results page, or the web engines with site:), `search_url` the
    results page to open; `total` what the site reports; `suggestions` the
    site's own spelling suggestions when it found little; `tried` every
    method that failed before, with its reason; `pages` the top results
    read when asked (read>0)."""
    site: str
    query: str
    how: str = ""
    search_url: str = ""
    total: int | None = None
    results: list[SiteHit] = Field(default_factory=list)
    suggestions: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
    tried: list[str] = Field(default_factory=list)
    error: str = ""
    cached: bool = False
    pages: list[FetchReply] = Field(default_factory=list)


# -- the site --------------------------------------------------------------------------

@dataclass
class Target:
    origin: str   # scheme://host[:port]
    home: str     # the page discovery reads: the url given, or the root
    host: str
    key: str      # cache key: host[:port] and the first path segment (docs.python.org/3)
    home_dir: str  # the directory of `home`, where relative patterns go


# a path segment that is a script or a page, not a section of the site
# (/index.php, /forum.php/..., /default.aspx). a version directory is a
# section: docs.python.org/3.12/ and /3.13/ are two indexes, which one key
# for both (any segment with a dot counted as a file) mixed up (2026-11-24)
_FILE_SEGMENT = re.compile(r".+\.(?:php\d?|s?html?|xhtml|aspx?|asp|jsp|cgi|pl|cfm|do|action)", re.I)
_HOST_CHARS = re.compile(r"[\w-]+(?:\.[\w-]+)+")


def target(site):
    """the site to search from what the caller gave: a domain, a url, or a
    url with a path (a docs version, a forum below a portal). ValueError
    when it names no web site."""
    s = (site or "").strip()
    if not s:
        raise ValueError("no site given (a domain like discuss.python.org, or a url)")
    if "://" not in s.split("/")[0] and not s.startswith(("http:", "https:")):
        s = "https://" + s.lstrip("/")
    p = urlsplit(s)
    if p.scheme not in ("http", "https") or not p.hostname or "." not in p.hostname.strip("."):
        raise ValueError(f"{site!r} names no web site (give a domain like discuss.python.org, or a url)")
    host = p.hostname.lower().rstrip(".")
    if not _HOST_CHARS.fullmatch(host) or any(len(label) > 63 for label in host.split(".")):
        raise ValueError(f"{site[:120]!r}: {host[:80]!r} is no host name (give a domain like discuss.python.org, or a url)")
    try:
        port = p.port
    except ValueError as e:
        raise ValueError(f"{site!r}: {e}") from None
    netloc = host + (f":{port}" if port else "")
    origin = f"{p.scheme}://{netloc}"
    path = p.path or "/"
    home = origin + path + (f"?{p.query}" if p.query else "")
    first = [seg for seg in path.split("/") if seg][:1]
    key = netloc + (f"/{first[0]}" if first and not _FILE_SEGMENT.fullmatch(first[0]) else "")
    home_dir = urljoin(origin + path, "./")
    return Target(origin, home, host, key, home_dir)


def _host(url):
    try:
        return (urlsplit(url).hostname or "").lower()
    except ValueError:
        return ""


def _origin_of(url):
    """scheme://host[:port] of a url, "" when it has none."""
    try:
        p = urlsplit(url)
    except ValueError:
        return ""
    return f"{p.scheme}://{p.netloc.lower()}" if p.scheme in ("http", "https") and p.netloc else ""


def _registrable(host):
    """the name a site is registered under, roughly: the last two labels,
    three under a short second level (example.co.uk, example.com.au). an
    address is its own: 10.184.216.34 and 93.184.216.34 are not one site."""
    host = host.strip("[]")
    try:
        ipaddress.ip_address(host)
        return host
    except ValueError:
        pass
    parts = host.removeprefix("www.").split(".")
    if len(parts) > 2 and len(parts[-2]) <= 3 and len(parts[-1]) == 2:
        return ".".join(parts[-3:])
    return ".".join(parts[-2:])


def _same_registrable(url, other):
    a, b = _host(url), _host(other)
    return bool(a and b) and _registrable(a) == _registrable(b)


def _on_site(url, hosts):
    """whether `url` is on one of `hosts` or below one (www. aside): a
    result of the site, not of its parent domain or a partner."""
    h = _host(url).removeprefix("www.")
    return bool(h) and any(h == s or h.endswith("." + s) for s in hosts)


# -- charsets and templates -------------------------------------------------------------

_META_CHARSET = re.compile(r"""<meta[^>]+charset\s*=\s*["']?\s*([\w.:-]+)""", re.I)
# what browsers encode a form's text with for these labels (the whatwg
# encoding standard's supersets)
_CHARSET_ALIASES = {"shift_jis": "cp932", "shift-jis": "cp932", "sjis": "cp932", "x-sjis": "cp932",
                    "windows-31j": "cp932", "gb2312": "gbk", "x-gbk": "gbk", "euc-kr": "cp949",
                    "ks_c_5601-1987": "cp949", "iso-8859-1": "cp1252", "latin1": "cp1252", "us-ascii": "utf-8",
                    "ascii": "utf-8"}


def _codec(label):
    """the python codec for a charset label, "" for utf-8, unknown labels and
    codecs that are no text encoding."""
    label = (label or "").strip().lower()
    if not label:
        return ""
    try:
        info = codecs.lookup(_CHARSET_ALIASES.get(label, label))
    except LookupError:
        return ""
    if not getattr(info, "_is_text_encoding", True) or info.name == "utf-8":
        return ""
    return info.name


def page_charset(html):
    """the charset a page declares in its first 4 kb, as a codec ("" for
    utf-8): a site in windows-1251 or shift_jis wants its search terms sent
    in that encoding (4pda, old vbulletin and discuz boards)."""
    m = _META_CHARSET.search(html[:4096])
    return _codec(m.group(1)) if m else ""


_PLACEHOLDER = re.compile(r"\{([A-Za-z_][\w.:-]*)(\?)?\}")


def fill(template, query, n=20, encoding="", lang="", offsets=(1, 1)):
    """a url template (opensearch's {searchTerms}, {count?}, {startPage?},
    {startIndex?}, {language?} ...) with the query in it, percent-encoded in
    `encoding`. a query parameter that held only an optional placeholder
    without a value is left out rather than sent empty."""
    codec = _codec(encoding) or "utf-8"

    def value(m):
        name, optional = m.group(1).rsplit(":", 1)[-1], bool(m.group(2))
        if name == "searchTerms":
            # a character the charset lacks goes out as a numeric reference,
            # as a browser sends it from a form
            return quote(query.encode(codec, "xmlcharrefreplace"), safe="")
        if name == "count":
            return str(n)
        if name == "startIndex":
            return str(offsets[0])
        if name == "startPage":
            return str(offsets[1])
        if name == "language":
            return "" if optional else (lang or "*")
        if name in ("inputEncoding", "outputEncoding"):
            return "" if optional else ("UTF-8" if codec == "utf-8" else codec)
        return ""

    p = urlsplit(template)
    pairs = []
    for pair in p.query.split("&") if p.query else []:
        filled = _PLACEHOLDER.sub(value, pair)
        marks = list(_PLACEHOLDER.finditer(pair))
        if marks and all(m.group(2) for m in marks) and filled.endswith("="):
            continue
        pairs.append(filled)
    return urlunsplit((p.scheme, p.netloc, _PLACEHOLDER.sub(value, p.path), "&".join(pairs),
                       _PLACEHOLDER.sub(value, p.fragment)))


# -- methods ----------------------------------------------------------------------------

@dataclass
class Method:
    """one way to search a site. `kind` picks the reader of the answer,
    `family` is the name `method=` forces it by, `url` a template (or, for a
    local index, the index), `human` the results page a person would open."""
    kind: str
    family: str
    label: str
    url: str = ""
    priority: int = 50
    encoding: str = ""
    human: str = ""
    extra: dict = field(default_factory=dict)

    def ident(self):
        return (self.kind, self.url, self.extra.get("app_id", ""), self.extra.get("index", ""))


# gitlab's project search for a guest: by stars (see detect)
GITLAB_SEARCH = "api/v4/projects?search={searchTerms}&per_page={count}&order_by=star_count&sort=desc&simple=true"

# the most results one request asks each api for (their documented limits)
_COUNT_CAP = {"mediawiki": 100, "wp_posts": 100, "wp_search": 100, "woo_store": 100, "lemmy": 50, "mastodon": 40,
              "gitea": 50, "gitlab": 100, "flarum": 50, "algolia": 100, "rss": 100, "json": 100, "html": 100}


@dataclass
class Outcome:
    """what one method did. `ok`: it answered (with hits, or a json api's
    or a local index's definite "nothing found"); else `reason` says why
    not. `walled` and `js`: an html page a real browser may still read;
    `pause`: the site asked for a pause (429) or rests, so no more tries go
    to it."""
    ok: bool = False
    hits: list = field(default_factory=list)
    reason: str = ""
    total: int | None = None
    notes: list = field(default_factory=list)
    suggestions: list = field(default_factory=list)
    search_url: str = ""
    walled: bool = False
    js: bool = False
    pause: bool = False
    dead: bool = False  # the host did not answer at all: no more tries go to it
    browser: bool = False  # read in the real browser: the next search goes there at once
    # the method is not there (404, another platform's answer, a page that
    # ignores the query): no retry will change that, unlike a wall or a 5xx
    definitive: bool = False


# statuses that mean "no such search here". 401: the search needs an
# account, which a guest never has (nodebb's api, 2026-11-24)
_NOT_THERE = {400, 401, 404, 405, 410, 501}
# what the browser module calls a page that sends a guest to sign in
SIGN_IN = "a sign-in page"


class _Drift(Exception):
    """an answer that is not what the method expects (another platform, a
    changed api): the method does not work here."""


# -- opensearch -------------------------------------------------------------------------

def opensearch_links(html, base):
    """the opensearch descriptors a page announces (<link rel="search"
    type="application/opensearchdescription+xml">)."""
    tree = HTMLParser(html[:600_000])
    out = []
    for link in tree.css("link"):
        a = link.attributes
        rel = (a.get("rel") or "").lower().split()
        if "search" in rel and "opensearchdescription" in (a.get("type") or "").lower() and a.get("href"):
            out.append(urljoin(base, a["href"].strip()))
    return list(dict.fromkeys(out))


def _local(tag):
    return tag.rsplit("}", 1)[-1].lower() if isinstance(tag, str) else ""


_PROLOG_PART = re.compile(r"\s+|<\?.*?\?>|<!--.*?-->", re.S)


def has_dtd(body):
    """whether an xml document declares a doctype (and with it entities):
    looked for where one can stand, after the prolog's comments and
    processing instructions, however long they are. the first 20,000
    characters were looked at before, and a longer comment hid a doctype
    from the check (expat's own limits stopped that entity bomb, 2026-11-24)."""
    pos = 0
    while True:
        m = _PROLOG_PART.match(body, pos)
        if m is None or m.end() == pos:
            break
        pos = m.end()
    return body[pos:pos + 9].upper() == "<!DOCTYPE" or bool(re.search(r"<!ENTITY", body[pos:pos + 20000], re.I))


def parse_opensearch(text, base):
    """{"name", "encoding", "urls": [{"type", "method", "rel", "template",
    "offsets"}]} of an opensearch descriptor. a document with a doctype or
    entities is read by the html parser, never expanded."""
    out = {"name": "", "encoding": "", "urls": []}
    body = re.sub(r"^\s*<\?xml[^>]*\?>", "", (text or "").lstrip("﻿"), count=1)
    root = None
    if not has_dtd(body):
        try:
            root = ET.fromstring(body)
        except ET.ParseError:
            root = None
    if root is not None:
        elements = [(_local(el.tag), dict(el.attrib), (el.text or "").strip(),
                     [(_local(c.tag), dict(c.attrib)) for c in el]) for el in root.iter()]
    else:
        tree = HTMLParser(body)
        elements = [(node.tag.split(":")[-1].lower(), {k.lower(): v or "" for k, v in node.attributes.items()},
                     (node.text() or "").strip(), [(c.tag.split(":")[-1].lower(), dict(c.attributes)) for c in node.iter()])
                    for node in tree.root.traverse()] if tree.root is not None else []
    for tag, attrs, text_, children in elements:
        attrs = {k.rsplit("}", 1)[-1].lower(): v for k, v in attrs.items()}
        if tag == "shortname" and not out["name"]:
            out["name"] = text_
        elif tag == "inputencoding" and not out["encoding"]:
            out["encoding"] = text_
        elif tag == "url":
            template = (attrs.get("template") or "").strip()
            params = [(c.get("name"), c.get("value")) for t, c in children if t == "param" and c.get("name")]
            if params:
                template += ("&" if "?" in template else "?") + "&".join(f"{k}={v or ''}" for k, v in params)
            if not template:
                continue
            out["urls"].append({
                "type": (attrs.get("type") or "").strip().lower(),
                "method": (attrs.get("method") or "get").strip().lower(),
                "rel": (attrs.get("rel") or "results").strip().lower(),
                "template": urljoin(base, unescape(template)),
                "offsets": [_int(attrs.get("indexoffset"), 1), _int(attrs.get("pageoffset"), 1)],
            })
    return out


def _int(value, default=None):
    if isinstance(value, bool):
        return default
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return default


# a site's json, read defensively: an api of another version, a proxy's
# error object or a hostile server can put anything anywhere, and a reader
# that met a number where it expected a list answered "internal TypeError
# (a weltsuche bug)" (a fuzz of the readers, 2026-11-24: 87 such crashes)
def _obj(value):
    """`value` when it is a json object, else {}."""
    return value if isinstance(value, dict) else {}


def _arr(value):
    """`value` when it is a json array, else []."""
    return value if isinstance(value, list) else []


def _str(value):
    """the text of a json string or number; "" for null, true/false,
    objects and arrays."""
    if value is None or isinstance(value, (bool, dict, list)):
        return ""
    return str(value)


_BLOCK_OPEN = re.compile(r"<(script|style|template|noscript)\b", re.I | re.A)
_BLOCK_CLOSE = {name: re.compile(rf"</{name}\s*>", re.I | re.A) for name in ("script", "style", "template", "noscript")}


def _drop_scripts(html):
    """html with its script, style, template and noscript blocks as spaces,
    each found by its start tag, then its end tag; an unclosed one stays.
    the regex this replaces (<(script|...)\\b.*?</\\1\\s*>) was quadratic, and
    64 kb of "<script" held the event loop for 6 s (2026-11-25)."""
    out, i, unclosed = [], 0, set()
    while (m := _BLOCK_OPEN.search(html, i)) is not None:
        name = m.group(1).lower()
        end = None if name in unclosed else _BLOCK_CLOSE[name].search(html, m.end())
        if end is None:
            unclosed.add(name)  # no later block of this name has an end tag either
            out.append(html[i:m.end()])
            i = m.end()
            continue
        out += [html[i:m.start()], " "]
        i = end.end()
    out.append(html[i:])
    return "".join(out)


def _visible(html):
    """the text of an html fragment as a reader sees it: scripts and styles
    left out (flarum's contentHtml carries the code highlighter's loader,
    which became the snippet, 2026-11-24)."""
    return plain(_drop_scripts(_str(html)))


def opensearch_methods(osd, origin):
    """(methods, the suggestions template, notes on templates not used) of a
    parsed descriptor. templates off the site are not followed: a search
    hosted elsewhere (a google custom search) would send our traffic there."""
    methods, suggest, skipped = [], "", []
    for u in osd["urls"]:
        template, typ = u["template"], u["type"]
        if "{searchTerms" not in template:
            continue
        if not _same_registrable(template, origin):
            skipped.append(f"opensearch template on another site ({_host(template)}): not followed")
            continue
        if u["method"] != "get":
            skipped.append(f"opensearch {typ or 'html'} template uses {u['method'].upper()}: not followed")
            continue
        if "suggestions" in typ:
            if "json" in typ and not suggest:
                suggest = template
            continue
        if u["rel"] not in ("results", ""):
            continue
        extra = {"offsets": u["offsets"], "name": osd.get("name", "")}
        if "html" in typ or not typ:
            methods.append(Method("html", "opensearch", "opensearch template (html results page)", template, 40,
                                  osd.get("encoding", ""), template, extra))
        elif "rss" in typ or "atom" in typ:
            methods.append(Method("rss", "opensearch", "opensearch template (rss/atom results feed)", template, 30,
                                  osd.get("encoding", ""), "", extra))
        elif "json" in typ:
            methods.append(Method("json", "opensearch", "opensearch template (json results)", template, 30,
                                  osd.get("encoding", ""), "", extra))
    return methods, suggest, skipped


# -- platforms --------------------------------------------------------------------------

def _wp_url(root, route, query):
    """a wordpress rest route under the api root the page announced: /wp-json/,
    or ?rest_route= where pretty permalinks are off."""
    if "rest_route=" in root:
        return root.split("rest_route=", 1)[0] + "rest_route=" + route + "&" + query
    return root.rstrip("/") + route + "?" + query


def mediawiki_query(api):
    """one api request for a wiki search: the hits with snippets and the
    total (list=search), the same search as a generator for each page's
    lead in plain text (prop=extracts) and its redirects resolved, and the
    site's article path (meta=siteinfo). a wiki on mediawiki's basic search
    (the arch wiki, 2026-11-24) gives wikitext as snippets and lists
    redirect stubs as hits; the extract and the redirect map fix both. a
    wiki without the TextExtracts extension answers the rest with a
    warning."""
    return (api + "?action=query&list=search&srsearch={searchTerms}&srlimit={count}"
                  "&srprop=snippet%7Ctimestamp%7Csectiontitle%7Cwordcount&srinfo=totalhits%7Csuggestion"
                  "&generator=search&gsrsearch={searchTerms}&gsrlimit={count}&redirects=1"
                  "&prop=extracts&exintro=1&explaintext=1&exsentences=2&exlimit=20"
                  "&meta=siteinfo&siprop=general&format=json&formatversion=2&utf8=1")


def _find(pattern, text, flags=re.I, group=1):
    m = re.search(pattern, text, flags)
    return m.group(group) if m else ""


def _link_with(tree, base, needle):
    """the first link or form action on the page whose url contains `needle`
    (a forum's search.php, wherever the board lives)."""
    for node in tree.css("a[href], form[action]"):
        target_ = node.attributes.get("href") or node.attributes.get("action") or ""
        if needle in target_.lower():
            url = urljoin(base, target_.strip())
            parts = urlsplit(url)
            return urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))
    return ""


def detect(html, page_url, origin, charset=""):
    """the search methods a page's markup points to: the platform it runs on
    (generator meta, its assets, its api links) and that platform's search.
    pure: the page is all it reads."""
    low = html.lower()
    tree = HTMLParser(html)
    generators, metas = [], {}
    for m in tree.css("meta"):
        a = m.attributes
        name = (a.get("name") or a.get("property") or "").strip().lower()
        content = (a.get("content") or "").strip()
        if name == "generator":
            generators.append(content.lower())
        if name and name not in metas:
            metas[name] = content
    links = []
    for l in tree.css("link"):
        a = l.attributes
        links.append(((a.get("rel") or "").lower().split(), (a.get("type") or "").lower(), (a.get("href") or "").strip()))

    def generator(word):
        return any(g.startswith(word) for g in generators)

    def link(rel, needle=""):
        return next((urljoin(page_url, href) for rels, _, href in links if rel in rels and needle in href.lower() and href), "")

    # the page's own scripts and stylesheets: a platform is told by what the
    # page loads, never by a word in its text. a nodebb forum with a topic on
    # xenforo was tried as xenforo, a ghost blog linking its merch shop as
    # shopify (community.nodebb.org, 404media.co, 2026-11-24)
    assets = []
    for node in tree.css("script[src], link[href]"):
        rel = (node.attributes.get("rel") or "").lower()
        if node.tag == "link" and not any(r in rel for r in ("stylesheet", "preload", "modulepreload", "prefetch")):
            continue
        ref = (node.attributes.get("src") or node.attributes.get("href") or "").strip().lower()
        if ref:
            assets.append(ref)

    def asset(needle, own=True):
        """whether the page loads a script or stylesheet whose url holds
        `needle`: from the site itself, or from anywhere with own=False."""
        return any(needle in ref and (not own or _same_registrable(urljoin(page_url, ref), origin)) for ref in assets)

    out = []
    root = origin + "/"

    # forums and communities with a json search
    if generator("discourse") or "data-discourse-setup" in low or "discourse-cdn" in low:
        node = tree.css_first("[data-base-uri]")
        base = origin + ((node.attributes.get("data-base-uri") or "").rstrip("/") if node else "")
        out.append(Method("discourse", "discourse", "discourse json (/search.json)", base + "/search.json?q={searchTerms}",
                          10, "", base + "/search?q={searchTerms}", {"base": base}))
    if generator("mediawiki") or "wgscriptpath" in low or link("edituri", "api.php"):
        # the page's EditURI names its api; without it, the script path in
        # the page's config, else the two usual places (/w/ and the root)
        edit = link("edituri", "api.php")
        script = re.search(r'"wgScriptPath"\s*:\s*"([^"]*)"', html)
        apis = ([edit.split("?", 1)[0]] if edit else [origin + script.group(1) + "/api.php"] if script
                else [origin + "/w/api.php", origin + "/api.php"])
        for api in dict.fromkeys(apis):
            out.append(Method("mediawiki", "mediawiki", "mediawiki api (list=search)", mediawiki_query(api), 10, "",
                              api.replace("api.php", "index.php") + "?search={searchTerms}&fulltext=1&ns0=1", {"api": api}))
    wp_root = link("https://api.w.org/")
    woo = asset("/plugins/woocommerce/") or "wc_add_to_cart_params" in low or "woocommerce_params" in low \
        or bool(re.search(r"""class\s*=\s*["'][^"']*\bwoocommerce(?:-no-js|-page)?\b""", low))
    if generator("wordpress") or wp_root or asset("/wp-content/") or asset("/wp-includes/"):
        rest = wp_root or root + "wp-json/"
        home = rest.split("?", 1)[0] if "rest_route=" in rest else (rest[: -len("wp-json/")] if rest.endswith("/wp-json/") else root)
        if woo:
            out.append(Method("woo_store", "woocommerce", "woocommerce store api (products)",
                              _wp_url(rest, "/wc/store/v1/products", "search={searchTerms}&per_page={count}"),
                              10, "", home + "?s={searchTerms}&post_type=product", {"root": rest}))
        out.append(Method("wp_posts", "wordpress", "wordpress rest api (wp/v2/posts)",
                          _wp_url(rest, "/wp/v2/posts", "search={searchTerms}&per_page={count}&orderby=relevance"
                                                        "&_fields=link,title,excerpt,date"),
                          10, "", home + "?s={searchTerms}", {"root": rest}))
        out.append(Method("rss", "wordpress", "wordpress search feed (?s=&feed=rss2)", home + "?s={searchTerms}&feed=rss2",
                          30, charset, home + "?s={searchTerms}"))
        if woo:
            out.append(Method("html", "woocommerce", "woocommerce search page (?s=&post_type=product)",
                              home + "?s={searchTerms}&post_type=product", 45, charset, home + "?s={searchTerms}&post_type=product"))
        out.append(Method("html", "wordpress", "wordpress search page (?s=)", home + "?s={searchTerms}", 45, charset,
                          home + "?s={searchTerms}"))
    if generator("ghost"):
        node = tree.css_first("script[data-sodo-search][data-key]")
        if node is not None:
            api = urljoin(node.attributes.get("data-sodo-search") or root, "ghost/api/content/posts/")
            key = node.attributes.get("data-key") or ""
            if re.fullmatch(r"[0-9a-f]{20,40}", key):
                out.append(Method("ghost", "ghost", "ghost content api (searched locally)",
                                  f"{api}?key={key}&limit=all&fields=title,url,excerpt,published_at", 20))
    if 'id="flarum-loading"' in low or "flarum-loading" in low:
        base = _find(r'"baseUrl"\s*:\s*"([^"]+)"', html).replace("\\/", "/") or origin
        out.append(Method("flarum", "flarum", "flarum api (discussions)",
                          base.rstrip("/") + "/api/discussions?filter%5Bq%5D={searchTerms}&page%5Blimit%5D={count}"
                                             "&include=mostRelevantPost", 10, "", base.rstrip("/") + "/?q={searchTerms}"))
    if generator("nodebb") or ("nodebb" in low and '"relative_path"' in low):
        rel = _find(r'"relative_path"\s*:\s*"([^"]*)"', html).replace("\\/", "/")
        base = origin + rel.rstrip("/")
        out.append(Method("nodebb", "nodebb", "nodebb api (search)", base + "/api/search?term={searchTerms}&in=titlesposts",
                          10, "", base + "/search?term={searchTerms}&in=titlesposts", {"base": base}))
    if "lemmy" in low and "isodata" in low:
        out.append(Method("lemmy", "lemmy", "lemmy api (search)",
                          root + "api/v3/search?q={searchTerms}&type_=Posts&sort=TopAll&listing_type=All&limit={count}",
                          10, "", root + "search?q={searchTerms}&type=Posts"))
    if 'id="mastodon"' in low or "id='mastodon'" in low:
        out.append(Method("mastodon", "mastodon", "mastodon api (v2/search)",
                          root + "api/v2/search?q={searchTerms}&limit={count}&resolve=false", 10, "",
                          root + "search?q={searchTerms}"))
    keywords = (metas.get("keywords", "") + " " + metas.get("author", "")).lower()
    # an instance may rewrite its metas (codeberg.org, 2026-11-24), never
    # gitea's own window.config with appSubUrl and assetVersionEncoded
    gitea_config = "appsuburl" in low and "assetversionencoded" in low
    if gitea_config or "gitea" in keywords or "forgejo" in keywords or "powered by gitea" in low or generator("forgejo"):
        sub = _find(r"""appSubUrl\s*:\s*['"]([^'"]*)['"]""", html).replace("\\/", "/").rstrip("/")
        base = origin + sub + "/"
        out.append(Method("gitea", "gitea", "gitea/forgejo api (repos/search)",
                          base + "api/v1/repos/search?q={searchTerms}&limit={count}&sort=stars&order=desc", 10, "",
                          base + "explore/repos?q={searchTerms}"))
        out.append(Method("html", "gitea", "gitea/forgejo explore page", base + "explore/repos?q={searchTerms}", 45, "",
                          base + "explore/repos?q={searchTerms}"))
    if metas.get("og:site_name", "").lower() == "gitlab" or "gon.gitlab_url" in low:
        # by stars: "similarity" orders only a signed-in member's own
        # projects, and a guest got that week's new projects with no star
        # first (gitlab.com, "terminal emulator", 2026-11-24)
        out.append(Method("gitlab", "gitlab", "gitlab api (projects)", root + GITLAB_SEARCH, 10, "",
                          root + "explore/projects?name={searchTerms}"))

    # shops: the shop's own theme and scripts, not a link to a shop
    if any(m in low for m in ("shopify.theme", "shopify.routes", "shopify.shop", "shopify.currency", 'name="shopify-')) \
            or asset("/cdn/shop/t/") or asset("cdn.shopify.com/s/files/", own=False):
        shop_root = _find(r"""Shopify\.routes\.root\s*=\s*["']([^"']+)["']""", html) or "/"
        base = urljoin(root, shop_root)
        out.append(Method("shopify", "shopify", "shopify json (search/suggest.json)",
                          base + "search/suggest.json?q={searchTerms}&resources%5Btype%5D=product%2Ccollection%2Carticle%2Cpage"
                                 "&resources%5Blimit%5D=10&resources%5Boptions%5D%5Bunavailable_products%5D=last",
                          10, "", base + "search?q={searchTerms}&type=product",
                          {"currency": _find(r'Shopify\.currency\s*=\s*\{\s*"active"\s*:\s*"([A-Z]{3})"', html, 0)}))
        out.append(Method("html", "shopify", "shopify search page", base + "search?q={searchTerms}&type=product", 45, "",
                          base + "search?q={searchTerms}&type=product"))
    if "x-magento-init" in low or "mage/cookies" in low or "magento_" in low:
        base = _find(r"""BASE_URL\s*=\s*['"]([^'"]+)['"]""", html) or root
        base = urljoin(root, base.replace("\\/", "/"))
        out.append(Method("html", "magento", "magento search (catalogsearch)", base.rstrip("/") + "/catalogsearch/result/?q={searchTerms}",
                          45, charset, base.rstrip("/") + "/catalogsearch/result/?q={searchTerms}"))
    if "var prestashop" in low or generator("prestashop"):
        out.append(Method("html", "prestashop", "prestashop search", root + "index.php?controller=search&s={searchTerms}", 45,
                          charset, root + "index.php?controller=search&s={searchTerms}"))

    # classic forums: html results pages
    if ('href="https://www.phpbb.com/' in low or "phpbb" in low) and ("viewforum.php" in low or "ucp.php" in low):
        search = _link_with(tree, page_url, "search.php") or urljoin(page_url, "search.php")
        out.append(Method("html", "phpbb", "phpbb search (search.php)",
                          search + "?keywords={searchTerms}&terms=all&sf=all&sr=posts&sk=t&sd=d", 45, charset,
                          search + "?keywords={searchTerms}&terms=all&sf=all&sr=posts&sk=t&sd=d"))
    if generator("vbulletin") or "vbulletin_" in low or "vbulletin.version" in low:
        if any("vbulletin 5" in g or "vbulletin 6" in g for g in generators) or "vb5" in low:
            out.append(Method("html", "vbulletin", "vbulletin search (/search?q=)", root + "search?q={searchTerms}", 45, charset,
                              root + "search?q={searchTerms}"))
        else:
            search = _link_with(tree, page_url, "search.php") or urljoin(page_url, "search.php")
            out.append(Method("html", "vbulletin", "vbulletin search (search.php)",
                              search + "?do=process&query={searchTerms}&showposts=0", 45, charset,
                              search + "?do=process&query={searchTerms}&showposts=0"))
    if '<html id="xf"' in low or "data-xf-init" in low or "xf.config" in low or generator("xenforo") or asset("/js/xf/"):
        # the board's base from xenforo's own config. a guest's GET of
        # search/search runs the search where the board lets guests search
        # (computerbase.de/forum, 2026-11-24); search/?q= only fills in the
        # form, but answers where the other wants the form's token
        base = (_find(r"""fullBase\s*:\s*['"]([^'"]+)['"]""", html).replace("\\/", "/")
                or urljoin(page_url, _find(r"""basePath\s*:\s*['"]([^'"]+)['"]""", html) or "./"))
        base = base if base.endswith("/") else base + "/"
        out.append(Method("html", "xenforo", "xenforo search (search/search?keywords=)",
                          base + "search/search?keywords={searchTerms}&o=relevance", 45, charset,
                          base + "search/search?keywords={searchTerms}&o=relevance"))
        out.append(Method("html", "xenforo", "xenforo search (search/?q=)", base + "search/?q={searchTerms}&o=relevance", 46,
                          charset, base + "search/?q={searchTerms}&o=relevance"))
    if "ipssettings" in low or "invision community" in low or "ips4" in low:
        base = urljoin(page_url, "/") if not _find(r'"baseURL"\s*:\s*"([^"]+)"', html) else \
            _find(r'"baseURL"\s*:\s*"([^"]+)"', html).replace("\\/", "/")
        out.append(Method("html", "invision", "invision community search", base.rstrip("/") + "/search/?q={searchTerms}&quick=1",
                          45, charset, base.rstrip("/") + "/search/?q={searchTerms}&quick=1"))
    if "ipb_var" in low or "ipb.vars" in low or "act=search" in low:
        search = _link_with(tree, page_url, "act=search") or urljoin(page_url, "index.php")
        out.append(Method("html", "invision", "invision board search (act=search)",
                          search + "?act=search&query={searchTerms}&source=all&result=topics", 45, charset,
                          search + "?act=search&query={searchTerms}&source=all&result=topics"))
    if "smf_scripturl" in low or "powered by smf" in low:
        script = _find(r"""smf_scripturl\s*=\s*["']([^"']+)["']""", html) or urljoin(page_url, "index.php")
        out.append(Method("html", "smf", "smf search (action=search2)", script.split("?")[0] + "?action=search2&search={searchTerms}",
                          45, charset, script.split("?")[0] + "?action=search2&search={searchTerms}"))
    if "my_post_key" in low or asset("jscripts/general.js") or re.search(r"powered by\s*(?:<a[^>]*>\s*)?mybb", low):
        search = _link_with(tree, page_url, "search.php") or urljoin(page_url, "search.php")
        out.append(Method("html", "mybb", "mybb search (search.php)",
                          search + "?action=do_search&keywords={searchTerms}&postthread=1&showresults=threads", 45, charset,
                          search + "?action=do_search&keywords={searchTerms}&postthread=1&showresults=threads"))
    if generator("discuz") or "discuz_uid" in low:
        search = _link_with(tree, page_url, "search.php") or urljoin(page_url, "search.php")
        out.append(Method("html", "discuz", "discuz search (search.php)",
                          search + "?mod=forum&srchtxt={searchTerms}&searchsubmit=yes", 45, charset,
                          search + "?mod=forum&srchtxt={searchTerms}&searchsubmit=yes"))

    # docs sites: their own server-side search, then their local index
    rtd_slug = metas.get("readthedocs-project-slug") or _find(r'READTHEDOCS_DATA[^{]*\{[^}]*?"project"\s*:\s*"([^"]+)"', html)
    host = _host(origin)
    if rtd_slug or host.endswith((".readthedocs.io", ".readthedocs-hosted.com")):
        slug = rtd_slug or host.split(".")[0]
        version = (metas.get("readthedocs-version-slug")
                   or _find(r'READTHEDOCS_DATA[^{]*\{[^}]*?"version"\s*:\s*"([^"]+)"', html)
                   or _find(r"^/[a-z]{2}(?:-[a-z]+)?/([^/]+)/", urlsplit(page_url).path) or "latest")
        out.append(Method("rtd", "readthedocs", "read the docs search api",
                          root + "_/api/v3/search/?q=project%3A" + quote(slug, safe="") + "%2F" + quote(version, safe="")
                          + "%20{searchTerms}", 11, "", "", {"project": slug, "version": version}))
    # algolia: its host preconnected, the docsearch widget, or a docusaurus
    # site that names it (its config is in main.js). a page that only
    # mentions algolia in its text costs no script reads
    # the docsearch widget is markup or a script (its container, its css, a
    # call), not the word in a post about it
    docsearch = asset("docsearch", own=False) or "docsearch(" in low or "@docsearch" in low \
        or bool(re.search(r"""(?:class|id)\s*=\s*["'][^"']*docsearch""", low))
    cfg = algolia_config(html) if "algolia" in low or docsearch else {}
    if cfg.get("api_key") or "-dsn.algolia.net" in low or "algolianet.com" in low or docsearch \
            or (generator("docusaurus") and "algolia" in low):
        out.append(Method("algolia", "algolia", "algolia docsearch", "", 12, "",
                          urljoin(root, "search?q={searchTerms}") if generator("docusaurus") else "",
                          {**cfg, "scan": not cfg.get("api_key")}))
    sphinx = "documentation_options" in low or "data-content_root" in low
    mdbook = "mdbook" in low and ("path_to_root" in low or "searchindex" in low)
    if sphinx and not mdbook:
        content_root = (tree.root.attributes.get("data-content_root") if tree.root is not None else None) or ""
        opts = tree.css_first("script#documentation_options")
        if not content_root and opts is not None:
            content_root = opts.attributes.get("data-url_root") or ""
            if not content_root and opts.attributes.get("src"):
                content_root = re.sub(r"_static/documentation_options\.js.*$", "", opts.attributes["src"])
        docs_root = urljoin(page_url, content_root or "./")
        suffix = _find(r"""FILE_SUFFIX\s*:\s*['"]([^'"]*)['"]""", html, re.I, 1)
        builder = _find(r"""BUILDER\s*:\s*['"](\w+)['"]""", html) or ""
        if not suffix and not builder:
            # documentation_options.js is a script of its own since sphinx 7;
            # the page's own links show the builder: .html pages or dirhtml's /
            hrefs = [a.attributes.get("href") or "" for a in tree.css("a[href]")]
            html_links = sum(1 for h in hrefs if h.split("#")[0].endswith(".html"))
            builder = "html" if html_links >= max(1, len(hrefs) // 10) else "dirhtml"
        out.append(Method("sphinx", "sphinx", "sphinx searchindex.js (searched locally)", docs_root + "searchindex.js", 20, "",
                          docs_root + "search.html?q={searchTerms}",
                          {"root": docs_root, "suffix": suffix or (".html" if builder != "dirhtml" else ""),
                           "builder": builder or "html"}))
    if generator("mkdocs") or ('id="__config"' in low and "search" in low) or "var base_url" in low:
        base = ""
        cfg = tree.css_first("script#__config")
        if cfg is not None:
            try:
                base = _str(_obj(jsonshape.loads(cfg.text() or "{}")).get("base"))
            except ValueError:
                base = ""
        base = base or _find(r"""var\s+base_url\s*=\s*['"]([^'"]*)['"]""", html) or "."
        docs_root = urljoin(page_url, base.rstrip("/") + "/")
        out.append(Method("mkdocs", "mkdocs", "mkdocs search_index.json (searched locally)",
                          docs_root + "search/search_index.json", 20, "", docs_root + "?q={searchTerms}", {"root": docs_root}))
    if mdbook:
        to_root = _find(r"""path_to_root\s*=\s*["']([^"']*)["']""", html)
        docs_root = urljoin(page_url, to_root or "./")
        named = _find(r"""["']([^"']*searchindex[\w.-]*\.js(?:on)?)["']""", html)
        indexes = ([urljoin(page_url, named)] if named else []) + [docs_root + "searchindex.json", docs_root + "searchindex.js"]
        for index in dict.fromkeys(indexes):
            out.append(Method("mdbook", "mdbook", "mdbook searchindex (searched locally)", index, 20, "", "",
                              {"root": docs_root}))
    for ref in _json_indexes(html):
        out.append(Method("jsonindex", "jsonindex", f"static json index {urlsplit(urljoin(page_url, ref)).path} (searched locally)",
                          urljoin(page_url, ref), 25, "", "", {"root": root}))
    return out


_JSON_INDEX = re.compile(r"""["'(]((?:[\w./-]*/)?(?:index|search|search[_-]?index|searchindex|lunr|fuse|search[_-]?data|"""
                         r"""pagefind-entry)[\w-]*\.json)(?:\?[^"')\s]*)?["')]""", re.I)


def _json_indexes(html):
    """static search indexes a page's scripts load (hugo's /index.json for
    fuse or lunr, jekyll's /search.json): a whole site's titles and text,
    searched here like a docs index. sphinx, mkdocs and mdbook indexes have
    their own readers."""
    out = []
    for m in _JSON_INDEX.finditer(html):
        ref = m.group(1)
        name = ref.rsplit("/", 1)[-1].lower()
        if name in ("search_index.json", "searchindex.json", "pagefind-entry.json") or "manifest" in name:
            continue
        # next.js page data, translations and apis are no site index
        if re.search(r"_next/|/locales?/|/i18n/|/api/|/lang/", ref, re.I):
            continue
        out.append(ref)
    return list(dict.fromkeys(out))[:2]


# -- algolia docsearch ------------------------------------------------------------------

_Q = r"""\\?["']"""
_ALG_APP = re.compile(r"(?:app(?:lication)?[_-]?id|algolia[_-]?app(?:lication)?[_-]?id)" + _Q + r"?\s*[:=]\s*" + _Q
                      + r"([A-Z0-9]{8,12})" + _Q, re.I)
_ALG_DSN = re.compile(r"https?://([A-Z0-9]{8,12})-dsn\.algolia\.net", re.I)
_ALG_KEY = re.compile(r"(?:api[_-]?key|search[_-]?(?:only[_-]?)?(?:api[_-]?)?key|algolia[_-]?(?:search[_-]?)?(?:api[_-]?)?key)"
                      + _Q + r"?\s*[:=]\s*" + _Q + r"([a-f0-9]{32})" + _Q, re.I)
_ALG_INDEX = re.compile(r"(?:index[_-]?name|algolia[_-]?index(?:[_-]?name)?)" + _Q + r"?\s*[:=]\s*" + _Q
                        + r"([\w.:-]{1,120})" + _Q, re.I)


# app ids looked at around in one page or script. each costs two searches of
# its 4 kb surroundings: a bundle of 400,000 "appId" values (any widget's)
# took 153 s, on the event loop, before this bound (2026-11-24)
ALGOLIA_APPS_MAX = 40


def algolia_config(text):
    """{"app_id", "api_key", "index"} of an algolia (docsearch) config in a
    page or script: the three values of one config, found close together.
    the search key is public by design (it ships to every visitor's
    browser), read-only and restricted to the site's index. cpu-bound on a
    big bundle: callers run it in a thread."""
    found = {}
    for i, m in enumerate(_ALG_APP.finditer(text)):
        if i >= ALGOLIA_APPS_MAX:
            break
        window = text[max(0, m.start() - 2000): m.end() + 2000]
        key, index = _ALG_KEY.search(window), _ALG_INDEX.search(window)
        if key and index:
            return {"app_id": m.group(1).upper(), "api_key": key.group(1), "index": index.group(1)}
        if not found:
            found = {"app_id": m.group(1).upper()}
    dsn = _ALG_DSN.search(text)
    if dsn and not found:
        found = {"app_id": dsn.group(1).upper()}
    if found:
        # one config on the page: its key and index anywhere
        key, index = _ALG_KEY.search(text), _ALG_INDEX.search(text)
        if key and index:
            found.update(api_key=key.group(1), index=index.group(1))
    return found


_SCRIPT_GOOD = re.compile(r"docsearch|algolia|search|main|app|layout|theme|index|bundle|site|common|entry|client", re.I)
_SCRIPT_BAD = re.compile(r"webpack|framework|polyfill|runtime|vendor|analytics|gtag|gtm|jquery|cookie|consent|ads|"
                         r"tracking|sentry|hotjar|recaptcha|chunk-vendors|react-dom", re.I)


# a next.js page streams its client components as I[id,["chunk.js", ...],
# "ExportName"]: the chunks of a component named for search hold its config.
# tailwindcss.com (2026-11-24): 15 chunks with hashed names, the docsearch
# key in one of the four of "SearchProvider"
_RSC_REF = re.compile(r'I\[\d+,\[((?:\\?"[^"\\\]]+\\?",?)*)\],\\?"([\w$]*)\\?"\]')
_RSC_SEARCH = re.compile(r"search|algolia|docsearch|cmdk|command", re.I)


def script_urls(html, page_url, origin):
    """the site's own scripts and preloaded modules, the likeliest home of a
    search config first: the chunks of a client component named for search,
    then by file name (search, main, app, layout; not the framework)."""
    tree = HTMLParser(html)
    found, named = [], []
    for node in tree.css("script[src], link[rel=modulepreload][href], link[rel=preload][as=script][href]"):
        src = node.attributes.get("src") or node.attributes.get("href") or ""
        url = urljoin(page_url, src.strip())
        if url.startswith(("http://", "https://")) and _same_registrable(url, origin):
            found.append(url)
    for m in _RSC_REF.finditer(html):
        if _RSC_SEARCH.search(m.group(2)):
            chunks = re.findall(r'\\?"([^"\\]+)\\?"', m.group(1))
            # the component's own chunk comes last, the shared ones first
            named += [urljoin(page_url, c) for c in reversed(chunks)]
    named = [u for u in dict.fromkeys(named) if u.startswith(("http://", "https://")) and _same_registrable(u, origin)]
    name = lambda u: urlsplit(u).path.rsplit("/", 1)[-1]  # noqa: E731
    ranked = sorted(dict.fromkeys(found), key=lambda u: -(2 * bool(_SCRIPT_GOOD.search(name(u)))
                                                          - 3 * bool(_SCRIPT_BAD.search(name(u)))))
    return list(dict.fromkeys([*named, *ranked]))




def algolia_hits(data, n):
    """(hits, total) of an algolia search answer: docsearch records (a
    hierarchy of headings, content, url) or an index of any other shape."""
    if not isinstance(data, dict) or not isinstance(data.get("hits"), list):
        raise _Drift("no hits list in the answer")
    hits, seen = [], set()
    for h in data["hits"]:
        if not isinstance(h, dict):
            continue
        url = next((_str(h.get(k)) for k in ("url", "permalink", "link", "href", "path") if _str(h.get(k))), "")
        if not url or url in seen:
            continue
        seen.add(url)
        hierarchy = _obj(h.get("hierarchy"))
        if hierarchy:
            parts = [_str(hierarchy.get(f"lvl{i}")).strip() for i in range(1, 7)]
            title = " › ".join(p for p in parts if p) or _str(hierarchy.get("lvl0"))
        else:
            title = _str(h.get("title")) or _str(h.get("name")) or _str(h.get("headline")) or url
        snippet = _str(_obj(_obj(h.get("_snippetResult")).get("content")).get("value"))
        snippet = snippet or next((_str(h.get(k)) for k in ("content", "description", "excerpt", "text") if _str(h.get(k))), "")
        if not snippet and hierarchy:
            # a page or heading record has no text of its own: where it sits
            snippet = "in " + " › ".join(_str(hierarchy.get(f"lvl{i}")) for i in range(0, 2) if _str(hierarchy.get(f"lvl{i}")))
        # docusaurus ends each heading with a zero-width space (its anchor)
        title = INVISIBLE_CHARS.sub("", plain(unescape(title)))
        hits.append(SiteHit(title=title[:300], url=url, snippet=_cut(INVISIBLE_CHARS.sub("", plain(snippet)))))
        if len(hits) >= n:
            break
    return hits, _int(data.get("nbHits"))


# -- forms and patterns -----------------------------------------------------------------

_SEARCH_WORDS = re.compile(r"search|such|find|query|recherch|busca|cerca|zoek|szuk|hledat|keres|haku|"
                           r"поиск|найти|искать|検索|搜索|搜尋|검색|بحث|חיפוש|ค้นหา|tìm", re.I)
_BOX_NAMES = {"q", "s", "query", "search", "keywords", "keyword", "k", "kw", "term", "terms", "text", "searchword",
              "searchtext", "search_query", "searchterm", "search_term", "searchstring", "w", "wd", "p", "srchtxt",
              "find", "words", "word", "qs", "suche", "search_api_fulltext", "searchphrase", "query_string"}
# per-visit values a form carries; stored in a template kept a week they
# would be stale, and a search that needs them needs a session anyway
_SESSION_FIELD = re.compile(r"token|csrf|nonce|^sid$|session|authenticity|^_xf|formhash|^hash$", re.I)


def _search_box(form, fields):
    best, best_score = None, 0
    for f in fields:
        if f.tag != "input":
            continue
        a = f.attributes
        typ = (a.get("type") or "text").strip().lower()
        name = (a.get("name") or "").strip()
        if typ not in ("text", "search") or not name:
            continue
        hint = " ".join(a.get(k) or "" for k in ("id", "class", "placeholder", "aria-label", "title"))
        score = (3 if typ == "search" else 0) + (3 if name.lower() in _BOX_NAMES else 0) \
            + (2 if _SEARCH_WORDS.search(hint) or _SEARCH_WORDS.search(name) else 0)
        if score > best_score:
            best, best_score = f, score
    if best is None:
        return None
    hint = " ".join(form.attributes.get(k) or "" for k in ("action", "id", "class", "role", "name", "aria-label"))
    return best if best_score >= 3 or _SEARCH_WORDS.search(hint) else None


def form_methods(html, page_url, origin, charset=""):
    """the page's search forms as templates: a GET form with a search box,
    its other fields as the form would send them (hidden values, checked
    boxes, selected options, the default submit button), session tokens
    left out. how a person searches a site nothing else here knows."""
    tree = HTMLParser(html)
    out = []
    for form in tree.css("form"):
        a = form.attributes
        if (a.get("method") or "get").strip().lower() != "get":
            continue
        fields = form.css("input, select, button")
        types = [(f.attributes.get("type") or "text").strip().lower() for f in fields if f.tag == "input"]
        if any(t in ("password", "email", "file", "tel") for t in types):
            continue  # a login or newsletter form
        box = _search_box(form, fields)
        if box is None:
            continue
        action = urljoin(page_url, (a.get("action") or "").strip() or page_url)
        if not action.startswith(("http://", "https://")) or not _same_registrable(action, origin):
            continue
        codec = _codec((a.get("accept-charset") or "").split(",")[0].split(" ")[0]) or charset
        params, submitted = [], False
        for f in fields:
            fa = f.attributes
            name = (fa.get("name") or "").strip()
            if not name or f.mem_id == box.mem_id:
                continue
            typ = (fa.get("type") or ("submit" if f.tag == "button" else "text")).strip().lower()
            if f.tag == "select":
                option = f.css_first("option[selected]") or f.css_first("option")
                value = "" if option is None else (option.attributes.get("value")
                                                   if option.attributes.get("value") is not None else option.text())
            elif typ in ("submit", "image"):
                # pressing enter in the box submits with the default button
                if submitted:
                    continue
                submitted, value = True, fa.get("value") or ""
            elif typ in ("button", "reset"):
                continue
            elif typ in ("checkbox", "radio") and "checked" not in fa:
                continue
            else:
                value = fa.get("value") or ""
            if _SESSION_FIELD.search(name):
                continue
            if typ in ("text", "search") and not value and name.lower() in _BOX_NAMES:
                continue  # a second, empty search box
            params.append((name, value or ""))
        enc = codec or "utf-8"
        query = "&".join(f"{quote_plus(k, encoding=enc, errors='xmlcharrefreplace')}="
                         f"{quote_plus(v, encoding=enc, errors='xmlcharrefreplace')}" for k, v in params)
        box_name = quote_plus(box.attributes.get("name") or "q", encoding=enc, errors="xmlcharrefreplace")
        parts = urlsplit(action)
        template = urlunsplit((parts.scheme, parts.netloc, parts.path, (query + "&" if query else "") + box_name + "={searchTerms}", ""))
        out.append(Method("html", "form", f"the site's search form ({parts.path or '/'}?{box_name}=)", template, 50, codec,
                          template))
    return out[:2]


_PATTERNS = ("search?q={searchTerms}", "search?query={searchTerms}", "?s={searchTerms}", "search/?q={searchTerms}")


def pattern_methods(t):
    """the usual places of a site search, below the page given and at the
    root; tried last and only while tries are left."""
    out = []
    for base in dict.fromkeys([t.home_dir, t.origin + "/"]):
        for p in _PATTERNS:
            url = urljoin(base, p)
            rel = url.removeprefix(t.origin).split("{")[0]
            out.append(Method("html", "pattern", f"generic pattern {rel}", url, 60, "", url))
    return out


# forced families that need no markup: their search lives at a fixed place
def defaults(t, family):
    root = t.origin + "/"
    q = "{searchTerms}"
    table = {
        "discourse": [Method("discourse", "discourse", "discourse json (/search.json)", f"{t.origin}/search.json?q={q}", 10, "",
                             f"{t.origin}/search?q={q}", {"base": t.origin})],
        "mediawiki": [Method("mediawiki", "mediawiki", "mediawiki api (list=search)", mediawiki_query(api), 10, "",
                             api.replace("api.php", "index.php") + f"?search={q}&fulltext=1", {"api": api})
                      for api in (t.origin + "/w/api.php", t.origin + "/api.php")],
        "wordpress": [Method("wp_posts", "wordpress", "wordpress rest api (wp/v2/posts)",
                             _wp_url(root + "wp-json/", "/wp/v2/posts", f"search={q}&per_page={{count}}&orderby=relevance"
                                                                       "&_fields=link,title,excerpt,date"), 10, "", f"{root}?s={q}"),
                      Method("rss", "wordpress", "wordpress search feed (?s=&feed=rss2)", f"{root}?s={q}&feed=rss2", 30, "", f"{root}?s={q}")],
        "woocommerce": [Method("woo_store", "woocommerce", "woocommerce store api (products)",
                               _wp_url(root + "wp-json/", "/wc/store/v1/products", f"search={q}&per_page={{count}}"), 10, "",
                               f"{root}?s={q}&post_type=product")],
        "shopify": [Method("shopify", "shopify", "shopify json (search/suggest.json)",
                           f"{root}search/suggest.json?q={q}&resources%5Btype%5D=product%2Ccollection%2Carticle%2Cpage&resources%5Blimit%5D=10",
                           10, "", f"{root}search?q={q}&type=product")],
        "phpbb": [Method("html", "phpbb", "phpbb search (search.php)", urljoin(t.home_dir, "search.php") + f"?keywords={q}&sr=posts",
                         45, "", urljoin(t.home_dir, "search.php") + f"?keywords={q}&sr=posts")],
        "lemmy": [Method("lemmy", "lemmy", "lemmy api (search)", f"{root}api/v3/search?q={q}&type_=Posts&sort=TopAll&limit={{count}}", 10)],
        "mastodon": [Method("mastodon", "mastodon", "mastodon api (v2/search)", f"{root}api/v2/search?q={q}&limit={{count}}&resolve=false", 10)],
        "gitea": [Method("gitea", "gitea", "gitea/forgejo api (repos/search)", f"{root}api/v1/repos/search?q={q}&limit={{count}}", 10)],
        "gitlab": [Method("gitlab", "gitlab", "gitlab api (projects)", root + GITLAB_SEARCH, 10)],
        "flarum": [Method("flarum", "flarum", "flarum api (discussions)", f"{root}api/discussions?filter%5Bq%5D={q}&page%5Blimit%5D={{count}}"
                                                                          "&include=mostRelevantPost", 10)],
        "nodebb": [Method("nodebb", "nodebb", "nodebb api (search)", f"{root}api/search?term={q}&in=titlesposts", 10, "", "",
                          {"base": t.origin})],
        "magento": [Method("html", "magento", "magento search (catalogsearch)", f"{root}catalogsearch/result/?q={q}", 45)],
        "sphinx": [Method("sphinx", "sphinx", "sphinx searchindex.js (searched locally)", t.home_dir + "searchindex.js", 20, "",
                          t.home_dir + f"search.html?q={q}", {"root": t.home_dir, "suffix": ".html", "builder": "html"})],
        "mkdocs": [Method("mkdocs", "mkdocs", "mkdocs search_index.json (searched locally)", t.home_dir + "search/search_index.json",
                          20, "", "", {"root": t.home_dir})],
        "mdbook": [Method("mdbook", "mdbook", "mdbook searchindex (searched locally)", t.home_dir + "searchindex.json", 20, "", "",
                          {"root": t.home_dir})],
        "pattern": pattern_methods(t),
    }
    return table.get(family, [])


# -- html results pages -------------------------------------------------------------------

_JUNK_TAGS = ["script", "style", "noscript", "template", "svg", "iframe"]
_BLOCK_TAGS = {"li", "article", "tr", "dd", "dt", "section"}
# words of a class or id that name a result's container, however the site
# spells them: search-result, result_item, SearchSnippet (pkg.go.dev)
_RESULT_WORDS = {"result", "results", "hit", "hits", "item", "items", "entry", "entries", "post", "posts", "topic",
                 "topics", "thread", "threads", "product", "products", "card", "cards", "row", "rows", "listing",
                 "snippet", "snippets", "record", "records", "teaser", "teasers"}
_WORD = re.compile(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])")


def _resultish(node):
    names = f"{node.attributes.get('class') or ''} {node.attributes.get('id') or ''}"
    return any(w.lower() in _RESULT_WORDS for w in _WORD.findall(names))
_PROFILE = re.compile(r"/(?:users?|members?|profiles?|authors?|u)/[^/?#]+/?$|memberlist\.php|member\.php|"
                      r"mode=viewprofile|/profile\.php|showuser=|[?&]u=\d+(?:&|$)", re.I)
# a result link carries the query in these to highlight it; that does not
# make it one of the search's own pages (pagination, sorting)
_HIGHLIGHT_KEYS = {"hilit", "highlight", "hl", "hilite", "highlight_terms", "srhighlight"}
_SKIP_HREF = ("javascript:", "mailto:", "tel:", "data:", "#")
_CHROME_ROLES = {"navigation", "search", "menu", "menubar", "toolbar"}

# result containers of platforms whose results page is known: (block, the
# title link inside it, the snippet inside it or None for the block's text)
HINTS = {
    "phpbb": [("div.search.post", "h3 a", "div.content"), ("li.row", "a.topictitle", None)],
    "mediawiki": [("li.mw-search-result", ".mw-search-result-heading a", ".searchresult")],
    "xenforo": [("li.block-row", ".contentRow-title a", ".contentRow-snippet")],
    "vbulletin": [("li.imodselector", "h3.searchtitle a, a.title", None), ("li.b-post", ".b-post__title a, h3 a", None)],
    "invision": [("li.ipsStreamItem", ".ipsStreamItem_title a, h2 a", ".ipsStreamItem_snippet")],
    "smf": [("div.search_results_posts", "h5 a, .topic_details a", ".list_posts, .post")],
    "mybb": [("tr.inline_row", "span.subject_old a, span.subject_new a, a.subject_old, a.subject_new", None)],
    "discuz": [("li.pbw", "h3 a", "p")],
    "magento": [("li.product-item", "a.product-item-link", ".price-box")],
    "woocommerce": [("li.product", "a.woocommerce-LoopProduct-link, h2 a", ".price")],
    "wordpress": [("article", ".entry-title a, h2 a, h1 a, h3 a", ".entry-summary, .entry-content, p")],
}


def _text(node):
    return " ".join((node.text(deep=True, separator=" ") or "").split()) if node is not None else ""


def _anchor_text(a):
    text = _text(a)
    if not text:
        text = (a.attributes.get("title") or a.attributes.get("aria-label") or "").strip()
    if not text:
        img = a.css_first("img[alt]")
        text = (img.attributes.get("alt") or "").strip() if img is not None else ""
    return " ".join(text.split())[:300]


def _absolute(href, base):
    href = (href or "").strip()
    if not href or href.lower().startswith(_SKIP_HREF):
        return ""
    url = urljoin(base, href)
    return clean_url(url) if url.startswith(("http://", "https://")) else ""


def _is_chrome(a):
    """whether a link sits in the page's chrome: its navigation, its top
    header or footer, a sidebar. a header inside an item (an article, a list
    entry, a row, <main>) is the item's own, a result's title: dropping it
    loses the result, keeping a stray menu link costs nothing, since a link
    must name the query to count."""
    p = a.parent
    inside = False
    while p is not None and p.tag not in ("html", "-undef"):
        role = (p.attributes.get("role") or "").lower()
        if p.tag in ("article", "main", "li", "tr", "dd") or role in ("main", "article", "listitem", "row"):
            inside = True
        if p.tag == "nav" or role in _CHROME_ROLES:
            return True
        if (p.tag in ("header", "footer", "aside") or role in ("banner", "contentinfo", "complementary")) and not inside:
            return True
        p = p.parent
    return False


def _block(a, own, texts):
    """the element holding one result around a link: the nearest list item,
    table row, article or result-like container that holds more than the
    link itself, within a few levels. `texts` caches each element's text
    for the page: links share ancestors, and a layout table holding the
    whole page would be read again for every link in it."""
    p, depth = a.parent, 0
    while p is not None and depth < 7 and p.tag not in ("body", "html", "-undef"):
        if p.tag in _BLOCK_TAGS or (p.tag in ("div", "dl") and _resultish(p)):
            if len(_cached_text(p, texts)) > len(own) + 15:
                return p
        p, depth = p.parent, depth + 1
    return a.parent


def _cached_text(node, texts):
    key = node.mem_id
    if key not in texts:
        texts[key] = _text(node)
    return texts[key]


# parameters that only show a page another way (a tab, an order, a page of
# comments): a link that differs from a hit by these alone is that hit
# again (pkg.go.dev's "imported by" tab under each result, 2026-11-24)
_VIEW_PARAMS = {"tab", "sort", "order", "orderby", "view", "ref", "ref_src", "source", "from", "hl", "lang", "page",
                "start", "offset", "limit", "fbclid", "gclid", "hilit", "highlight", "srhighlight"}


# a forum hands a visitor without cookies its session id in every link
# (phpbb's sid, vbulletin's s=<32 hex>): another reader's session, and a
# leak of the one weltsuche holds (forums.raspberrypi.com, 2026-11-24)
_SESSION_PARAMS = {"sid", "phpsessid", "sessionid", "session_id", "jsessionid", "oscsid", "zenid"}


def _drop_params(url, drop):
    """`url` without the query parameters `drop(name, raw value)` names, the
    others kept exactly as they were written: decoded and encoded again, a
    value in the page's own charset (4pda's cp1251 hl=%EF%F0...) came back
    as U+FFFD (2026-11-24)."""
    p = urlsplit(url)
    if not p.query:
        return url
    pairs = p.query.split("&")
    keep = [pair for pair in pairs if not drop(unquote_plus(pair.partition("=")[0]).lower(), pair.partition("=")[2])]
    return url if len(keep) == len(pairs) else urlunsplit((p.scheme, p.netloc, p.path, "&".join(keep), p.fragment))


def clean_url(url):
    """a result's url without the session it was served under."""
    url = _drop_params(url, lambda k, v: k in _SESSION_PARAMS or (k == "s" and bool(re.fullmatch(r"[0-9a-f]{32}", v, re.I))))
    p = urlsplit(url)
    path = re.sub(r";jsessionid=[^/?#]*", "", p.path, flags=re.I)
    return url if path == p.path else urlunsplit((p.scheme, p.netloc, path, p.query, p.fragment))


def _variant(url):
    p = urlsplit(url)
    keep = sorted((k, v) for k, v in parse_qsl(p.query, keep_blank_values=True)
                  if k.lower() not in _VIEW_PARAMS and not k.lower().startswith("utm_"))
    return (p.netloc.lower().removeprefix("www."), p.path.rstrip("/"), tuple(keep))


# parameters that carry a search's query; the highlight ones (hilit=) that
# result links of forums carry are not among them
_SEARCH_KEYS = {"q", "query", "search", "keywords", "keyword", "term", "terms", "searchterm", "search_query", "text",
                "kw", "wd", "srchtxt", "search_api_fulltext"}


def _searches(url, tokens):
    """whether a link runs a search itself (the query in its q=, search=,
    ...): the results page's offer to search elsewhere, never one of its
    results (python.org's "search the python docs" for the query, 2026-11-24)."""
    try:
        pairs = parse_qsl(urlsplit(url).query, keep_blank_values=True)
    except ValueError:
        return False
    return bool(tokens) and any(k.lower() in _SEARCH_KEYS and any(t in v.lower() for t in tokens) for k, v in pairs)


def _search_link(url, search_parts, tokens):
    """a link to the search's own pages (the next page, another sort, the
    form): the results page's path with the query in its parameters."""
    if search_parts is None:
        return False
    p = urlsplit(url)
    if p.netloc.lower().removeprefix("www.") != search_parts.netloc.lower().removeprefix("www.") or \
            p.path.rstrip("/") != search_parts.path.rstrip("/"):
        return False
    if not p.query:
        return True
    values = " ".join(v for k, v in parse_qsl(p.query, keep_blank_values=True) if k.lower() not in _HIGHLIGHT_KEYS).lower()
    return not tokens or any(t in values for t in tokens)


def _cut(text, size=SNIPPET_CHARS, tokens=()):
    """`text` cut to about `size` characters, around the first query word."""
    text = " ".join((text or "").split())
    if len(text) <= size:
        return text
    low = text.lower()
    pos = min((low.find(t) for t in tokens if t in low), default=0)
    start = max(0, pos - size // 3)
    start = text.rfind(" ", 0, start) + 1 if start else 0
    piece = text[start:start + size]
    end = piece.rfind(" ") if start + size < len(text) and " " in piece[size // 2:] else len(piece)
    return ("…" if start else "") + piece[:end].strip() + ("…" if start + end < len(text) else "")


def home_links(html, base):
    """(chrome urls, repeated short links url -> text) of the homepage: what
    a results page shares with it as navigation, not as results."""
    if not html:
        return set(), {}
    # lexbor and text.strip: strip_tags freed the matches inside a match
    # twice, a double free in the modest backend (2026-10-20)
    tree = LexborHTMLParser(html)
    strip(tree.body or tree.root, ", ".join(_JUNK_TAGS))
    chrome, repeated = set(), {}
    for a in tree.css("a[href]"):
        url = _absolute(a.attributes.get("href"), base)
        if not url:
            continue
        text = _anchor_text(a)
        if _is_chrome(a):
            chrome.add(url)
        elif text and len(text) <= 40:
            repeated.setdefault(url, text)
    return chrome, repeated


def _hinted(tree, base, hosts, hints):
    for block_css, title_css, snippet_css in hints:
        hits, seen = [], set()
        for block in tree.css(block_css):
            a = block.css_first(title_css)
            if a is None:
                continue
            url = _absolute(a.attributes.get("href"), base)
            title = _anchor_text(a)
            if not url or not title or url in seen or not _on_site(url, hosts):
                continue
            seen.add(url)
            snippet_node = block.css_first(snippet_css) if snippet_css else None
            snippet = _text(snippet_node) if snippet_node is not None else _text(block).replace(title, " ", 1)
            hits.append(SiteHit(title=title, url=url, snippet=_cut(snippet)))
            if len(hits) >= HTML_HITS_MAX:
                break
        if hits:
            return hits
    return []


def _about(hits, tokens):
    """whether any hit names a query word (title, snippet or url): a page
    of articles that names none is the site's "nothing found" with its
    latest posts below, not results (a wordpress theme, 2026-11-24)."""
    return not tokens or any(any(t in f"{h.title} {h.snippet} {unquote(h.url)}".lower() for t in tokens) for h in hits)


# search highlights inside a word: "<strong class="highlight">Attachment</strong>s"
# read as "Attachment s" (simplemachines.org, 2026-11-24). removed before
# the page is read, as plain() does for the engines' snippets
# no part of a match crosses a "<" or ">": with [^>]* and [^"']* a span ran
# over every later tag, and 32 kb of "<span" took 37 s (2026-11-25)
_HIGHLIGHT_TAGS = re.compile(r"</?(?:em|mark|b|strong)\b[^<>]*>", re.I)
_HIGHLIGHT_SPANS = re.compile(r"""<span\b[^<>]*\bclass\s*=\s*["'][^"'<>]*(?:highlight|hilit|searchmatch|search-match|search-term)"""
                              r"""[^"'<>]*["'][^<>]*>([^<]*)</span>""", re.I)


def unhighlight(html):
    return _HIGHLIGHT_TAGS.sub("", _HIGHLIGHT_SPANS.sub(r"\1", html))


NO_ECHO = "the page does not show the query back"
# elements looked at for the query's echo: the box, the title and the
# headings come first; a page of thousands of nested "result" elements would
# have its text read once per element
ECHO_NODES_MAX = 2000


def echoes(tree, query, anywhere=False):
    """whether a results page shows the query back: in a search box, its
    title, a heading, or a search or results element ("12 results for
    ..."). a server-rendered results page does; a javascript search page
    served without its results does not, and the static teasers on it that
    happen to name a query word are no results (docs.docker.com/search,
    2026-11-24: two "latest docs" cards taken for hits). `anywhere`: the
    page's whole text counts, for a page a browser rendered, where a typed
    search box keeps its value out of the markup."""
    q = " ".join(query.lower().split())
    if not q:
        return True
    for i, node in enumerate(tree.css("input[value], textarea, title, h1, h2, h3, [class*=search], [class*=result], [id*=search]")):
        if i >= ECHO_NODES_MAX:
            break
        value = node.attributes.get("value") if node.tag == "input" else node.text(deep=True, separator=" ")
        if value and q in " ".join(unescape(value).lower().split()):
            return True
    body = tree.body if anywhere else None
    return body is not None and q in " ".join(body.text(deep=True, separator=" ").lower().split())


def html_hits(html, page_url, query, hosts=None, home=None, family="", search_url="", echo="strong"):
    """(hits, why none) of a results page: the links on the site that name
    the query (in their text, their url, or the result block around them),
    one per result block, in the page's order; the page's navigation, the
    homepage's repeated links, the search's own pagination and people's
    profiles left out. a platform whose results markup is known (HINTS) is
    read by that first; any other page must show the query back before its
    links count (`echo`: "strong" in a box, title or heading; "anywhere"
    in its text, for a rendered page; "" not at all). `why` is a note when
    there are hits: what of the page was left unread (HTML_HITS_MAX,
    HTML_LINKS_MAX)."""
    tokens = query_tokens(query) or {w for w in query.lower().split() if w}
    hosts = [h.removeprefix("www.") for h in (hosts or [_host(page_url)]) if h]
    # lexbor and text.strip: strip_tags freed the matches inside a match
    # twice, a double free in the modest backend (2026-10-20)
    tree = LexborHTMLParser(unhighlight(html))
    base_tag = tree.css_first("base[href]")
    base = urljoin(page_url, base_tag.attributes.get("href") or "") if base_tag is not None else page_url
    strip(tree.body or tree.root, ", ".join(_JUNK_TAGS))
    if family in HINTS:
        # the page's echo vouches for nothing here: "nothing found for
        # zzqx" shows the query too, above the latest posts
        hits = _hinted(tree, base, hosts, HINTS[family])
        if hits and _about(hits, tokens):
            return hits, ""
    if echo and not echoes(tree, query, anywhere=echo == "anywhere"):
        where = "anywhere in its text" if echo == "anywhere" else "in a search box, the title or a heading"
        return [], f"{NO_ECHO} ({where}): a javascript search page, or one that ignored it"
    chrome, repeated = home or (set(), {})
    search_parts = urlsplit(search_url) if search_url else None
    blocks, order, texts = {}, [], {}
    counts = {"links": 0, "navigation": 0, "off the site": 0, "own": 0}
    unread = 0
    for a in tree.css("a[href]"):
        if counts["links"] >= HTML_LINKS_MAX:
            unread += 1
            continue
        url = _absolute(a.attributes.get("href"), base)
        if not url:
            continue
        counts["links"] += 1
        if not _on_site(url, hosts):
            counts["off the site"] += 1
            continue
        text = _anchor_text(a)
        if len(text) < 2:
            continue
        if _is_chrome(a) or url in chrome or repeated.get(url) == text:
            counts["navigation"] += 1
            continue
        if url.split("#")[0] == (search_url or "").split("#")[0] or _search_link(url, search_parts, tokens) \
                or _searches(url, tokens):
            counts["own"] += 1
            continue
        if _PROFILE.search(url):
            continue
        block = _block(a, text, texts)
        key = block.mem_id
        if key not in blocks:
            blocks[key] = (block, [])
            order.append(key)
        low = text.lower()
        blocks[key][1].append((url, text, sum(t in low for t in tokens), any(t in unquote(url).lower() for t in tokens), a))
    hits, seen = [], set()

    def add(url, title, snippet):
        key = _variant(url.split("#")[0])
        if key not in seen:
            seen.add(key)
            hits.append(SiteHit(title=title, url=url, snippet=_cut(snippet, tokens=tokens)))

    for key in order:
        if len(hits) >= HTML_HITS_MAX:
            break
        block, found = blocks[key]
        titled = [f for f in found if f[2]]
        if len(titled) >= 2:
            # a list of results in one container: each link that names the
            # query is one, its parent's text the snippet unless the parent
            # is the whole list (that text belongs to every link in it)
            for url, text, _, _, a in titled:
                around = _cached_text(a.parent, texts) if a.parent is not None else ""
                add(url, text, around.replace(text, " ", 1) if len(around) <= 4 * SNIPPET_CHARS else "")
                if len(hits) >= HTML_HITS_MAX:
                    break
            continue
        block_text = _cached_text(block, texts)
        if titled:
            url, text = titled[0][:2]
            add(url, text, block_text.replace(text, " ", 1))
            continue
        # no link names the query, but the block's text (a post's body) or a
        # link's url does: its first substantial link is the result's title
        low = block_text.lower()
        if len(found) <= 8 and len(block_text) <= 2000 and (any(t in low for t in tokens) or any(f[3] for f in found)):
            first = next((f for f in found if len(f[1]) >= 12 and not f[1].replace(" ", "").replace(".", "").isdigit()), None)
            if first is not None:
                add(first[0], first[1], block_text.replace(first[1], " ", 1))
    if hits:
        cut = []
        if len(hits) >= HTML_HITS_MAX:
            cut.append(f"the page lists more results; the first {HTML_HITS_MAX} were read")
        if unread:
            cut.append(f"{unread} of its links after the first {HTML_LINKS_MAX} were not looked at")
        return hits, "; ".join(cut)
    left = counts["links"] - counts["off the site"] - counts["navigation"] - counts["own"]
    return [], (f"no result links that mention the query ({counts['links']} links: {counts['navigation']} navigation, "
                f"{counts['off the site']} off the site, {counts['own']} the search's own pages, {max(0, left)} "
                f"others without the query)")


# a tag; an unclosed "<" ends at the next one ("<[^>]+>" was quadratic on a
# run of "<", 2026-11-25)
_TAG = re.compile(r"<[^<>]+>")
_JS_SHELL = ("__next_data__", 'id="__next"', 'id="root"', 'id="app"', "ng-version", "data-reactroot", "window.__nuxt__",
             "enable javascript", "requires javascript", "javascript is disabled", "you need to enable javascript")


def looks_scripted(html):
    """whether a page that gave no results looks built by javascript (an app
    shell): a real browser may read what this client cannot."""
    low = html[:300_000].lower()
    text = len(_TAG.sub(" ", _drop_scripts(low)).split())
    return any(m in low for m in _JS_SHELL) or text < 150


# what a bot wall or a javascript challenge says on a page served with http
# 200, which fetch hands back as the page: pypi's "client challenge"
# (fastly, /_fs-ch-...), community.mybb.com's "please refresh to continue"
# (a reload once a cookie is set), both 2026-11-24. taken for the site's
# answer, such a page made every probe "not here", and the site was
# remembered as having no search for NONE_TTL_S. an app's <noscript>
# ("please enable javascript") is no refusal and does not count: mastodon's
# homepage says so above an api that answers plain clients. nor does
# cloudflare's /cdn-cgi/challenge-platform/ script, which it puts into
# ordinary pages too (community.nodebb.org's sign-in page, 2026-11-24); its
# challenge itself carries cf_chl (net.STRONG_MARKERS)
_CHALLENGE_PHRASES = ("client challenge", "please refresh to continue", "refresh the page to continue",
                      "checking if the site connection", "ddos-guard", "/_fs-ch-", "verify you are a human",
                      "attention required!", "one more step")
# a page of a few lines that reloads itself or sets a cookie by script: the
# check before the site (mybb's was 358 characters), not the site
_RELOADS = re.compile(r"""location\.reload|location\.replace\(|location\.href\s*=|window\.location\s*=|document\.cookie\s*="""
                      r"""|http-equiv\s*=\s*["']?refresh""", re.I)
# a challenge page shows a few lines; a page with more text than this is the
# site's own, whatever phrase it holds
CHALLENGE_MAX_TEXT = 1500


def _shown(html):
    """the visible words of a page, roughly and fast: scripts, styles and
    tags dropped."""
    return " ".join(_TAG.sub(" ", _drop_scripts(html[:400_000])).split())


def challenge(html):
    """the marker that makes an answer a bot wall or a javascript challenge
    instead of the site's answer, or "": only a page of a few lines counts."""
    text = html or ""
    if not text.lstrip().startswith("<") and "<html" not in text[:2000].lower():
        return ""
    if len(_shown(text)) > CHALLENGE_MAX_TEXT:
        return ""
    # the strong markers only: "captcha" is on every sign-in page that
    # says "protected by recaptcha", and a sign-in page is no wall to wait out
    low = text[:200_000].lower()
    return next((p for p in (*net.STRONG_MARKERS, *_CHALLENGE_PHRASES) if p in low), "")


def thin_home(html):
    """the reason a homepage is a wall in front of the site, not the site,
    or "": a challenge (challenge()), or a page of a few lines and hardly a
    link whose script reloads it or sets a cookie. an app's empty shell is
    the site's own page: its markup names the platform as well as any."""
    marker = challenge(html)
    if marker:
        return f"a bot wall or javascript challenge ({marker})"
    links = len(re.findall(r"<a\s[^<>]*href", html[:600_000], re.I))
    if links < 3 and len(_shown(html)) < 400 and _RELOADS.search(html[:50_000]):
        return "a bot wall: a page of a few lines that reloads itself or sets a cookie by script"
    return ""


# -- feeds and json answers -----------------------------------------------------------------

def rss_hits(text, base):
    """(hits, whether it is a feed at all) of an rss or atom document."""
    body = re.sub(r"^\s*<\?xml[^>]*\?>", "", (text or "").lstrip("﻿"), count=1)
    if has_dtd(body):
        return [], False
    try:
        root = ET.fromstring(body)
    except ET.ParseError:
        return [], False
    if _local(root.tag) not in ("rss", "feed", "rdf"):
        return [], False
    hits = []
    for el in root.iter():
        if _local(el.tag) not in ("item", "entry"):
            continue
        title = link = summary = when = ""
        for child in el:
            tag = _local(child.tag)
            value = (child.text or "").strip()
            if tag == "title":
                title = value
            elif tag == "link":
                href = child.attrib.get("href")
                if href and child.attrib.get("rel", "alternate") == "alternate":
                    link = link or href
                elif value:
                    link = link or value
            elif tag in ("description", "summary", "content", "encoded") and not summary:
                summary = value
            elif tag in ("pubdate", "published", "updated", "date") and not when:
                when = value
        url = urljoin(base, link) if link else ""
        if url.startswith(("http://", "https://")):
            hits.append(SiteHit(title=plain(title) or url, url=url, snippet=_cut(plain(summary)), date=_date(when)))
    return hits, True


def _date(value):
    """yyyy-mm-dd of an iso or rfc 822 date, "" otherwise."""
    value = (value or "").strip()
    m = re.match(r"(\d{4}-\d{2}-\d{2})", value)
    if m:
        return m.group(1)
    try:
        return parsedate_to_datetime(value).date().isoformat()
    except (TypeError, ValueError, IndexError):
        return ""


def _rendered(value):
    if isinstance(value, dict):
        value = _str(value.get("rendered")) or _str(value.get("raw"))
    return plain(unescape(_str(value)))


def _strip_tags(text):
    return " ".join(unescape(_TAG.sub(" ", _str(text))).split())


def _id(value):
    """a json id (a number or a string) as text, "" for anything else."""
    return _str(value).strip() if isinstance(value, (int, str)) and not isinstance(value, bool) else ""


def parse_discourse(data, m, n):
    if not isinstance(data, dict) or not ("posts" in data or "topics" in data or "grouped_search_result" in data):
        raise _Drift("no posts or topics in the json (not a discourse search answer)")
    group = _obj(data.get("grouped_search_result"))
    if group.get("error"):
        raise _Drift(f"discourse refused the search: {_str(group['error'])[:200] or 'an error'}")
    topics = {}
    for t in map(_obj, _arr(data.get("topics"))):
        if _id(t.get("id")):
            topics[_id(t.get("id"))] = t
    base = (m.extra.get("base") or "").rstrip("/")

    def topic_url(t, tid):
        return f"{base}/t/{quote(_str(t.get('slug')) or 'topic', safe='-_.~%')}/{quote(tid, safe='')}"

    hits, seen = [], set()
    for p in map(_obj, _arr(data.get("posts"))):
        tid = _id(p.get("topic_id"))
        if not tid:
            continue
        t = topics.get(tid) or {}
        number = _int(p.get("post_number"), 1)
        url = topic_url(t, tid) + (f"/{number}" if number not in (None, 1) and number > 0 else "")
        if url in seen:
            continue
        seen.add(url)
        about = [f"by {_str(p.get('username'))}" if _str(p.get("username")) else "",
                 f"{_int(p.get('like_count'))} likes" if _int(p.get("like_count")) else "",
                 f"topic of {_int(t.get('posts_count'))} posts" if _int(t.get("posts_count")) else "",
                 "solved" if t.get("has_accepted_answer") is True else ""]
        about = ", ".join(a for a in about if a)
        blurb = plain(_str(p.get("blurb")))
        title = _str(t.get("title")) or _str(t.get("fancy_title")) or plain(_str(p.get("topic_title_headline")))
        hits.append(SiteHit(title=unescape(title), url=url, snippet=_cut(f"{about}: {blurb}" if about else blurb),
                            date=_str(p.get("created_at"))[:10]))
    # topics found by title with no post listed
    for tid, t in topics.items():
        url = topic_url(t, tid)
        if not any(h.url == url or h.url.startswith(url + "/") for h in hits):
            hits.append(SiteHit(title=unescape(_str(t.get("title"))), url=url,
                                snippet=f"topic of {_int(t.get('posts_count')) or '?'} posts", date=_str(t.get("created_at"))[:10]))
    notes = []
    if group.get("more_full_page_results") and n > len(hits):
        notes.append(f"discourse answers {len(hits)} results a page and has more; open search_url for the rest")
    return hits, None, notes, []


def parse_mediawiki(data, m, n):
    if not isinstance(data, dict):
        raise _Drift("not a json object")
    if data.get("error"):
        err = data["error"]
        err = f"{_str(err.get('code'))}: {_str(err.get('info'))}" if isinstance(err, dict) else _str(err) or "an error"
        raise _Drift(f"the wiki's api refused: {err}"[:300])
    q = data.get("query")
    if not isinstance(q, dict) or "search" not in q:
        raise _Drift("no query.search in the answer (not a mediawiki api)")
    general = _obj(q.get("general"))
    server = _str(general.get("server"))
    if server.startswith("//"):
        server = "https:" + server
    server = server or m.extra.get("api", "").split("/w/")[0]
    article = _str(general.get("articlepath")) or "/wiki/$1"
    redirects = {_str(r.get("from")): _str(r.get("to")) for r in map(_obj, _arr(q.get("redirects")))}
    elsewhere = {_str(i.get("title")) for i in map(_obj, _arr(q.get("interwiki")))}
    extracts = {_str(p.get("title")): " ".join(_str(p.get("extract")).split()) for p in map(_obj, _arr(q.get("pages")))}
    rows = [r for r in map(_obj, _arr(q.get("search"))) if _str(r.get("title"))]
    titles = {_str(r["title"]) for r in rows}
    hits, stubs = [], []
    for r in rows:
        title = _str(r["title"])
        snippet = plain(_SEARCHMATCH.sub(r"\1", _str(r.get("snippet"))))
        target_ = redirects.get(title) or (_find(r"^#redirect\s*\[\[\s*([^\]|#]+)", snippet) if
                                           snippet.lower().startswith("#redirect") else "")
        if target_:
            stubs.append(title)
            target_ = target_.strip()
            if target_ in titles or target_.replace("_", " ") in titles or target_ in elsewhere:
                continue  # the page it points to is a hit of its own, or on another wiki
            title, snippet = target_, f"(redirected from {title}) " + extracts.get(target_, "")
        elif snippet.startswith(("[[", "{{", "|", "=", "'")) or len(snippet) < 40:
            # basic search's snippet is the page's first lines of wikitext;
            # the lead in plain text where the wiki has TextExtracts
            snippet = extracts.get(title) or wikitext_plain(snippet)
        url = server + article.replace("$1", quote(title.replace(" ", "_"), safe="/:@!$*(),;~'"))
        section = _str(r.get("sectiontitle"))
        if section:
            url += "#" + quote(section.replace(" ", "_"), safe="/:@!$*(),;~'.")
        about = f"{_int(r.get('wordcount'))} words" if _int(r.get("wordcount")) and not target_ else ""
        hits.append(SiteHit(title=title + (f" § {section}" if section else ""), url=url,
                            snippet=_cut(f"{about}: {snippet}" if about and snippet else about or snippet),
                            date=_str(r.get("timestamp"))[:10]))
    info = _obj(q.get("searchinfo"))
    suggestions = [_str(info["suggestion"])] if _str(info.get("suggestion")) else []
    notes = [f"{len(stubs)} redirect pages among the hits shown as the page they lead to, or left out where that "
             f"page is a hit itself: {', '.join(stubs[:5])}"] if stubs else []
    return hits, _int(info.get("totalhits")), notes, suggestions


# [^<]*: (.*?) with re.S ran from every unclosed span to the end of the text
_SEARCHMATCH = re.compile(r'<span class="searchmatch">([^<]*)</span>')


def wikitext_plain(text):
    """the words of a wikitext snippet: categories, language links,
    templates and markup dropped, [[target|label]] as its label."""
    text = re.sub(r"\{\{[^{}]*\}\}", " ", text)
    text = re.sub(r"\[\[\s*(?:category|kategorie|catégorie|categoría|категория|[a-z]{2,3}(?:-[a-z]+)?)\s*:[^\]]*\]\]", " ", text, flags=re.I)
    text = re.sub(r"\[\[(?:[^\]|]*\|)?([^\]]*)\]\]", r"\1", text)
    text = re.sub(r"\[https?://\S+\s*([^\]]*)\]", r"\1", text)
    text = re.sub(r"'{2,}|={2,}|__[A-Z]+__|^\s*[*#:;|!]+", " ", text, flags=re.M)
    return " ".join(text.split())


def parse_wp_posts(data, m, n):
    if isinstance(data, dict) and data.get("code"):
        raise _Drift(f"wordpress api: {_str(data.get('code'))}: {plain(_str(data.get('message')))}"[:300])
    if not isinstance(data, list):
        raise _Drift("not a list of posts (not a wordpress rest answer)")
    hits = []
    for p in map(_obj, data):
        url = _str(p.get("link")) or _str(p.get("url"))
        if url.startswith(("http://", "https://")):
            subtype = _str(p.get("subtype"))
            kind = f"{subtype}: " if subtype and subtype != "post" else ""
            hits.append(SiteHit(title=_rendered(p.get("title")) or url, url=url,
                                snippet=_cut(kind + _rendered(p.get("excerpt"))), date=_str(p.get("date"))[:10]))
    return hits, None, [], []


def _minor_units(amount, digits):
    """an amount the store api gives in minor units ("1999", 2) as "19.99",
    "" when either is no number. the digits are bounded: 10 ** a number a
    server sent is a computation without end (10 ** 10 ** 30)."""
    value, digits = _int(amount), _int(digits, 0)
    if value is None or digits is None or not 0 <= digits <= 6:
        return ""
    return f"{value / 10 ** digits:.{digits}f}"


def parse_woo(data, m, n):
    if isinstance(data, dict) and data.get("code"):
        raise _Drift(f"woocommerce store api: {_str(data.get('code'))}: {_str(data.get('message'))}"[:300])
    if not isinstance(data, list):
        raise _Drift("not a list of products (not a woocommerce store answer)")
    hits = []
    for p in map(_obj, data):
        link = _str(p.get("permalink"))
        if not link:
            continue
        prices = _obj(p.get("prices"))
        price = _minor_units(prices.get("price"), prices.get("currency_minor_unit"))
        price = f"{price} {_str(prices.get('currency_code'))}".strip() if price else ""
        stock = "in stock" if p.get("is_in_stock") is True else "out of stock" if p.get("is_in_stock") is False else ""
        rating = _str(p.get("average_rating"))
        about = ", ".join(a for a in (price, stock, f"rated {rating}" if rating not in ("", "0", "0.00") else "") if a)
        text = _strip_tags(_str(p.get("short_description")) or _str(p.get("description")))
        hits.append(SiteHit(title=_strip_tags(_str(p.get("name"))), url=link,
                            snippet=_cut(f"{about}: {text}" if about else text)))
    return hits, None, [], []


def _clean_shop_url(url):
    """a shopify result without its tracking parameters (_pos, _sid, _ss)."""
    return _drop_params(url, lambda k, v: k.startswith("_"))


def parse_shopify(data, m, n):
    results = _obj(data.get("resources")).get("results") if isinstance(data, dict) else None
    if not isinstance(results, dict):
        raise _Drift("no resources.results in the json (not a shopify predictive search)")
    origin = m.url.split("/search/suggest.json")[0]
    currency = m.extra.get("currency") or ""
    hits = []
    for kind in ("products", "collections", "articles", "pages"):
        for r in map(_obj, _arr(results.get(kind))):
            link = _str(r.get("url"))
            if not link:
                continue
            about = []
            if kind == "products":
                price = _str(r.get("price")) or _str(r.get("price_min"))
                if price:
                    about.append(f"{price} {currency}".strip())
                was = _str(r.get("compare_at_price_max"))
                if was and was not in ("0", "0.00", price):
                    about.append(f"was {was}")
                about += [_str(r.get("vendor")), _str(r.get("type")) or _str(r.get("product_type")),
                          "sold out" if r.get("available") is False else ""]
            else:
                about.append(kind[:-1])
            about_text = ", ".join(a for a in about if a)
            body = _strip_tags(_str(r.get("body")) or _str(r.get("summary_html")))
            hits.append(SiteHit(title=_strip_tags(r.get("title")), url=_clean_shop_url(urljoin(origin + "/", link)),
                                snippet=_cut(f"{about_text}: {body}" if about_text and body else about_text or body),
                                date=_str(r.get("published_at"))[:10]))
    notes = ["shopify's predictive search answers at most 10 per kind; open search_url for the full list"] if len(hits) >= 10 else []
    return hits, None, notes, []


def parse_rtd(data, m, n):
    if not isinstance(data, dict) or not isinstance(data.get("results"), list):
        raise _Drift("no results list (not a read the docs search answer)")
    hits = []
    for r in map(_obj, data["results"]):
        base = _str(r.get("domain")).rstrip("/") + _str(r.get("path"))
        if not base:
            continue
        title = plain(_str(r.get("title")))
        blocks = [b for b in _arr(r.get("blocks")) if isinstance(b, dict)]
        if not blocks:
            hits.append(SiteHit(title=title, url=base))
        for b in blocks[:2]:
            highlights = _arr(_obj(b.get("highlights")).get("content"))
            snippet = plain(_str(highlights[0])) if highlights else plain(_str(b.get("content")))
            anchor = f"#{_str(b.get('id'))}" if _str(b.get("id")) else ""
            section = plain(_str(b.get("title")))
            hits.append(SiteHit(title=f"{title} › {section}" if section and section != title else title, url=base + anchor,
                                snippet=_cut(snippet)))
    return hits, _int(data.get("count")), [], []


def parse_lemmy(data, m, n):
    if not isinstance(data, dict) or "posts" not in data:
        raise _Drift("no posts in the json (not a lemmy search answer)")
    origin = m.url.split("/api/")[0]
    hits = []
    for v in map(_obj, _arr(data.get("posts"))):
        post, community, counts = _obj(v.get("post")), _obj(v.get("community")), _obj(v.get("counts"))
        pid = _id(post.get("id"))
        if not pid:
            continue
        about = ", ".join(a for a in (f"in {_str(community.get('name'))}" if _str(community.get("name")) else "",
                                      f"{_int(counts.get('score'))} points" if _int(counts.get("score")) is not None else "",
                                      f"{_int(counts.get('comments'))} comments" if _int(counts.get("comments")) is not None else "")
                          if a)
        body = " ".join(_str(post.get("body")).split())
        hits.append(SiteHit(title=_str(post.get("name")), url=f"{origin}/post/{quote(pid, safe='')}",
                            snippet=_cut(f"{about}: {body}" if body else about), date=_str(post.get("published"))[:10]))
    return hits, None, [], []


def parse_mastodon(data, m, n):
    if not isinstance(data, dict) or not any(k in data for k in ("statuses", "accounts", "hashtags")):
        raise _Drift("no statuses, accounts or hashtags (not a mastodon search answer)")
    hits = []
    statuses = [s for s in map(_obj, _arr(data.get("statuses"))) if _str(s.get("url"))]
    for s in statuses:
        who = _str(_obj(s.get("account")).get("acct"))
        text = _visible(s.get("content"))
        hits.append(SiteHit(title=_cut(text, 120) or _str(s["url"]), url=_str(s["url"]),
                            snippet=_cut(f"by @{who}: " + text), date=_str(s.get("created_at"))[:10]))
    for t in map(_obj, _arr(data.get("hashtags"))):
        if _str(t.get("url")):
            hits.append(SiteHit(title=f"#{_str(t.get('name'))}", url=_str(t["url"]), snippet="hashtag"))
    for a in map(_obj, _arr(data.get("accounts"))):
        if _str(a.get("url")):
            hits.append(SiteHit(title=f"{_str(a.get('display_name'))} (@{_str(a.get('acct'))})".strip(), url=_str(a["url"]),
                                snippet=_cut("account: " + _visible(a.get("note")))))
    notes = [] if statuses else ["mastodon searches posts only for signed-in users; these are accounts and hashtags"]
    return hits, None, notes, []


def parse_gitea(data, m, n):
    rows = data.get("data") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        raise _Drift("no data list (not a gitea/forgejo answer)")
    hits = []
    for r in map(_obj, rows):
        if _str(r.get("html_url")):
            about = ", ".join(a for a in (f"{_int(r.get('stars_count'), 0)} stars", _str(r.get("language"))) if a)
            hits.append(SiteHit(title=_str(r.get("full_name")), url=_str(r["html_url"]),
                                snippet=_cut(f"{about}: {_str(r.get('description'))}"), date=_str(r.get("updated_at"))[:10]))
    return hits, None, [], []


def parse_gitlab(data, m, n):
    if not isinstance(data, list):
        raise _Drift("not a list of projects (not a gitlab answer)")
    hits = []
    for r in map(_obj, data):
        if _str(r.get("web_url")):
            hits.append(SiteHit(title=_str(r.get("name_with_namespace")) or _str(r.get("path_with_namespace")),
                                url=_str(r["web_url"]),
                                snippet=_cut(f"{_int(r.get('star_count'), 0)} stars: {_str(r.get('description'))}"),
                                date=_str(r.get("last_activity_at"))[:10]))
    return hits, None, [], []


def parse_flarum(data, m, n):
    if not isinstance(data, dict) or not isinstance(data.get("data"), list):
        raise _Drift("no data list (not a flarum answer)")
    base = m.url.split("/api/")[0]
    posts = {(_str(i.get("type")), _id(i.get("id"))): i for i in map(_obj, _arr(data.get("included")))}
    hits = []
    for d in map(_obj, data["data"]):
        did = _id(d.get("id"))
        if not did:
            continue
        a = _obj(d.get("attributes"))
        rel = _obj(_obj(_obj(d.get("relationships")).get("mostRelevantPost")).get("data"))
        post = _obj(posts.get(("posts", _id(rel.get("id")))))
        body = _visible(_obj(post.get("attributes")).get("contentHtml"))
        # flarum 1.8 and 2 put the id in front of the slug themselves:
        # /d/22316-22316-how-to-fix... came of adding it again (2026-11-24)
        slug = _str(a.get("slug"))
        path = slug if slug == did or slug.startswith(did + "-") else f"{did}-{slug}".rstrip("-")
        comments = _int(a.get("commentCount"))
        hits.append(SiteHit(title=_str(a.get("title")), url=f"{base}/d/{quote(path, safe='-_.~%')}",
                            snippet=_cut(f"{comments if comments is not None else '?'} comments: {body}"),
                            date=_str(a.get("createdAt"))[:10]))
    return hits, None, [], []


def parse_nodebb(data, m, n):
    if not isinstance(data, dict) or "posts" not in data:
        raise _Drift("no posts in the json (not a nodebb answer)")
    base = (m.extra.get("base") or m.url.split("/api/")[0]).rstrip("/")
    hits = []
    for p in map(_obj, _arr(data.get("posts"))):
        pid = _id(p.get("pid"))
        if not pid:
            continue
        topic = _obj(p.get("topic"))
        hits.append(SiteHit(title=plain(_str(topic.get("title"))), url=f"{base}/post/{quote(pid, safe='')}",
                            snippet=_cut(_visible(p.get("content"))), date=_str(p.get("timestampISO"))[:10]))
    return hits, _int(data.get("matchCount")), [], []


_TITLE_KEYS = ("title", "name", "heading", "headline", "label", "subject")
_URL_KEYS = ("url", "link", "href", "permalink", "uri", "relpermalink", "path", "location", "html_url", "web_url")
_TEXT_KEYS = ("snippet", "excerpt", "summary", "description", "content", "body", "text", "blurb", "contents")


def _records(data, depth=0):
    """the list of objects in a json answer that look like results (a title
    and a url each), however deep (results, hits, items, data, posts ...)."""
    if isinstance(data, list):
        rows = [r for r in data if isinstance(r, dict)]
        if rows and any(any(k in r for k in _URL_KEYS) for r in rows[:5]):
            return rows
        return []
    if isinstance(data, dict) and depth < 3:
        for value in data.values():
            found = _records(value, depth + 1)
            if found:
                return found
    return []


def _pick(record, keys):
    for k in keys:
        v = record.get(k)
        if isinstance(v, dict):
            v = v.get("rendered") or v.get("value") or v.get("raw")
        if _str(v).strip():
            return _str(v)
    return ""


def parse_json(data, m, n):
    rows = _records(data)
    if not rows:
        raise _Drift("no list of results with urls in the json")
    base = m.url
    hits = []
    for r in rows:
        link = _pick(r, _URL_KEYS)
        url = urljoin(base, link) if link else ""
        if url.startswith(("http://", "https://")):
            hits.append(SiteHit(title=_strip_tags(_pick(r, _TITLE_KEYS)) or url, url=url,
                                snippet=_cut(_strip_tags(_pick(r, _TEXT_KEYS)))))
    return hits, None, [], []


def _parsed(m, data, query, n, base=""):
    """(hits, total, notes, suggestions) of a json answer by the method's
    reader. an api that orders by votes, not by fit (lemmy's TopAll put its
    release notes first for "rust async runtime" on lemmy.world,
    2026-11-24), has the hits whose titles hold more of the query moved up,
    its own order kept among equals. a hit's url relative to the api
    (`base`, else the method's url) is made absolute."""
    hits, total, notes, suggestions = PARSERS[m.kind](data, m, n)
    hits, dropped = usable(hits, base or m.url)
    if dropped:
        notes = [*notes, dropped]
    tokens = query_tokens(query)
    if m.kind in _BY_VOTES and tokens and len(hits) > 1:
        hits = sorted(hits, key=lambda h: -sum(t in h.title.lower() for t in tokens))
        notes = [*notes, "ordered by how many query words a title holds, then as the site ranked them (by votes)"]
    return hits, total, notes, suggestions


def usable(hits, base):
    """(the hits with an absolute http(s) url, a note on those left out):
    a relative url is resolved against `base` (an algolia index that keeps
    paths only), anything else (javascript:, mailto:, an empty url) cannot
    be opened or read and is counted out, not dropped silently."""
    out, bad = [], []
    for h in hits:
        url = h.url.strip()
        try:
            if url and base and not url.lower().startswith(("http://", "https://")) \
                    and not re.match(r"[a-z][a-z0-9+.-]*:", url, re.I):
                url = urljoin(base, url)
            ok = url.lower().startswith(("http://", "https://")) and bool(urlsplit(url).hostname)
        except ValueError:
            ok = False
        if ok:
            out.append(h if url == h.url else h.model_copy(update={"url": url}))
        else:
            bad.append(h.url[:60] or "(none)")
    note = (f"{len(bad)} results without a web address to open left out ({', '.join(bad[:3])})" if bad else "")
    return out, note


_BY_VOTES = {"lemmy"}

PARSERS = {"discourse": parse_discourse, "mediawiki": parse_mediawiki, "wp_posts": parse_wp_posts, "wp_search": parse_wp_posts,
           "woo_store": parse_woo, "shopify": parse_shopify, "rtd": parse_rtd, "lemmy": parse_lemmy,
           "mastodon": parse_mastodon, "gitea": parse_gitea, "gitlab": parse_gitlab, "flarum": parse_flarum,
           "nodebb": parse_nodebb, "json": parse_json}


# -- local indexes: sphinx, mkdocs, mdbook, json indexes ---------------------------------------

_VOWELS = "aeiou"


def _cons(w, i):
    c = w[i]
    if c in _VOWELS:
        return False
    if c == "y":
        return i == 0 or not _cons(w, i - 1)
    return True


def _measure(s):
    n, i, size = 0, 0, len(s)
    while i < size and _cons(s, i):
        i += 1
    while i < size:
        while i < size and not _cons(s, i):
            i += 1
        if i >= size:
            break
        while i < size and _cons(s, i):
            i += 1
        n += 1
    return n


def _has_vowel(s):
    return any(not _cons(s, i) for i in range(len(s)))


def _double_c(s):
    return len(s) >= 2 and s[-1] == s[-2] and _cons(s, len(s) - 1)


def _cvc(s):
    n = len(s)
    return n >= 3 and _cons(s, n - 1) and not _cons(s, n - 2) and _cons(s, n - 3) and s[-1] not in "wxy"


_STEP2 = (("ational", "ate"), ("tional", "tion"), ("enci", "ence"), ("anci", "ance"), ("izer", "ize"), ("bli", "ble"),
          ("alli", "al"), ("entli", "ent"), ("eli", "e"), ("ousli", "ous"), ("ization", "ize"), ("ation", "ate"),
          ("ator", "ate"), ("alism", "al"), ("iveness", "ive"), ("fulness", "ful"), ("ousness", "ous"), ("aliti", "al"),
          ("iviti", "ive"), ("biliti", "ble"), ("logi", "log"))
_STEP3 = (("icate", "ic"), ("ative", ""), ("alize", "al"), ("iciti", "ic"), ("ical", "ic"), ("ful", ""), ("ness", ""))
_STEP4 = ("al", "ance", "ence", "er", "ic", "able", "ible", "ant", "ement", "ment", "ent", "ion", "ou", "ism", "ate",
          "iti", "ous", "ive", "ize")


def stem(word):
    """martin porter's stemmer (1980, as his own ansi c release has it):
    sphinx stems the words of its english index with it, so a query word
    finds its index term only stemmed the same way."""
    w = word.lower()
    if len(w) <= 2:
        return w
    if w.endswith("sses") or w.endswith("ies"):
        w = w[:-2]
    elif w.endswith("s") and not w.endswith("ss"):
        w = w[:-1]
    if w.endswith("eed"):
        if _measure(w[:-3]) > 0:
            w = w[:-1]
    else:
        for suffix in ("ed", "ing"):
            if w.endswith(suffix) and _has_vowel(w[:-len(suffix)]):
                w = w[:-len(suffix)]
                if w.endswith(("at", "bl", "iz")):
                    w += "e"
                elif _double_c(w) and w[-1] not in "lsz":
                    w = w[:-1]
                elif _measure(w) == 1 and _cvc(w):
                    w += "e"
                break
    if w.endswith("y") and _has_vowel(w[:-1]):
        w = w[:-1] + "i"
    for table in (_STEP2, _STEP3):
        for suffix, repl in table:
            if w.endswith(suffix):
                if _measure(w[:-len(suffix)]) > 0:
                    w = w[:-len(suffix)] + repl
                break
    for suffix in _STEP4:
        if w.endswith(suffix):
            s = w[:-len(suffix)]
            if _measure(s) > 1 and (suffix != "ion" or (s and s[-1] in "st")):
                w = s
            break
    if w.endswith("e"):
        s = w[:-1]
        if _measure(s) > 1 or (_measure(s) == 1 and not _cvc(s)):
            w = s
    if w.endswith("ll") and _measure(w) > 1:
        w = w[:-1]
    return w


# sphinx's english stopwords (sphinx/search/en.py): never index terms
_STOPWORDS = set("a and are as at be but by for if in into is it near no not of on or such that the their then there these "
                 "they this to was will with".split())


def _docs_of(value):
    return [value] if isinstance(value, int) else [v for v in value if isinstance(v, int)] if isinstance(value, list) else []


def _sphinx_url(root, docname, suffix, builder):
    if builder == "dirhtml":
        path = "" if docname == "index" else (docname[:-6] + "/" if docname.endswith("/index") else docname + "/")
        return root + path
    return root + docname + suffix


def sphinx_search(index, query, n, root, suffix=".html", builder="html"):
    """(hits, total) of a query in a sphinx searchindex.js, scored the way
    sphinx's own searchtools.js scores: objects (functions, classes,
    modules) by name, then section titles, then pages holding every query
    term (stemmed), title terms counting more."""
    docnames, titles = _arr(index.get("docnames")), _arr(index.get("titles"))
    q = " ".join(query.lower().split())
    words = [w for w in re.split(r"[^\w]+", q) if w]
    found = {}

    def doc_ok(doc):
        return isinstance(doc, int) and not isinstance(doc, bool) and 0 <= doc < len(docnames)

    def title_of(doc):
        return unescape(_str(titles[doc])) if doc_ok(doc) and doc < len(titles) else ""

    def add(doc, anchor, score, title, about):
        if not doc_ok(doc):
            return
        key = (doc, anchor or "")
        if key not in found or score > found[key][0]:
            found[key] = (score, title, about)

    objnames = _obj(index.get("objnames"))
    prio = {0: 15, 1: 5, 2: -5}
    for prefix, entries in _obj(index.get("objects")).items():
        if isinstance(entries, dict):  # sphinx before 5: name -> [doc, type, prio, anchor]
            entries = [[*v[:4], k] for k, v in entries.items() if isinstance(v, list) and len(v) >= 4]
        for e in _arr(entries):
            if not isinstance(e, list) or len(e) < 5:
                continue
            doc, typ, p, anchor, name = e[:5]
            if not doc_ok(doc):
                continue
            full = f"{prefix}.{_str(name)}" if prefix else _str(name)
            low = full.lower()
            last = low.rsplit(".", 1)[-1]
            if low == q or last == q:
                # asyncio.timeout before asyncio.Timeout when that is what was typed
                score = 100 + (5 if query.strip() in (full, full.rsplit(".", 1)[-1]) else 0)
            elif words and all(w in low for w in words):
                score = 60 if last in words else 30
            else:
                continue
            kind = [_str(k) for k in _arr(objnames.get(_str(typ)))] + ["", "", ""]
            anchor = _str(anchor) if isinstance(anchor, str) else ""
            if anchor == "":
                anchor = full
            elif anchor == "-":
                anchor = f"{kind[1]}-{full}"
            doc_title = title_of(doc)
            add(doc, anchor, score + (prio.get(p, 0) if isinstance(p, int) else 0), full,
                f"{kind[2] or 'object'} in “{doc_title}”" if doc_title else kind[2])
    for title, entries in _obj(index.get("alltitles")).items():
        tl = title.lower()
        if q and q in tl and len(q) >= len(tl) / 2:
            score = 40 + round(20 * len(q) / max(1, len(tl)))
        elif words and all(w in tl for w in words):
            score = 25
        else:
            continue
        for e in _arr(entries):
            if isinstance(e, list) and e:
                doc = e[0]
                page = title_of(doc)
                add(doc, _str(e[1]) if len(e) > 1 and isinstance(e[1], str) else "", score, unescape(title),
                    f"section in “{page}”" if page and page != unescape(title) else "page")
    terms, titleterms = _obj(index.get("terms")), _obj(index.get("titleterms"))
    stems = []
    for w in words:
        if w in _STOPWORDS or w.isdigit():
            continue
        s = stem(w)
        if s not in terms and s not in titleterms:
            # a stem this stemmer cut otherwise: the longest index term the
            # word starts with, if it is most of the word
            s = max((t for t in (*terms, *titleterms) if len(t) >= 3 and w.startswith(t) and len(t) >= 0.6 * len(w)),
                    key=len, default=s)
        stems.append(s)
    if stems:
        per_doc = {}
        for s in dict.fromkeys(stems):
            in_text, in_title = set(_docs_of(terms.get(s))), set(_docs_of(titleterms.get(s)))
            for doc in in_text | in_title:
                per_doc.setdefault(doc, {})[s] = 15 if doc in in_title else 5
        wanted = set(stems)
        for doc, matched in per_doc.items():
            if set(matched) >= wanted:
                add(doc, "", sum(matched.values()), title_of(doc), "page with " + ", ".join(sorted(wanted)))
    ranked = sorted(found.items(), key=lambda kv: (-kv[1][0], kv[0][0], kv[0][1]))
    hits = []
    for (doc, anchor), (score, title, about) in ranked[:n]:
        url = _sphinx_url(root, _str(docnames[doc]), suffix, builder) + (f"#{anchor}" if anchor else "")
        hits.append(SiteHit(title=title or _str(docnames[doc]), url=url, snippet=about))
    return hits, len(found)


@dataclass
class Doc:
    title: str
    url: str
    text: str
    date: str = ""


def _docs(kind, data):
    """an index as a list of Doc (title, url relative to the docs root,
    plain text), whatever generator wrote it."""
    out = []
    if kind == "mkdocs":
        rows = data.get("docs") if isinstance(data, dict) else None
        if not isinstance(rows, list):
            raise ValueError("no docs list (not a mkdocs search index)")
        for d in rows:
            if isinstance(d, dict):
                out.append(Doc(_strip_tags(d.get("title")), _str(d.get("location")), _strip_tags(d.get("text"))))
    elif kind == "mdbook":
        urls = _arr(data.get("doc_urls")) if isinstance(data, dict) else []
        store = _obj(_obj(_obj(data.get("index")).get("documentStore")).get("docs")) if isinstance(data, dict) else {}
        if not urls or not store:
            raise ValueError("no doc_urls and documentStore (not an mdbook search index)")
        for key, d in store.items():
            i = _int(key)
            if isinstance(d, dict) and i is not None and 0 <= i < len(urls) and _str(urls[i]):
                out.append(Doc(_strip_tags(_str(d.get("breadcrumbs")) or _str(d.get("title"))), _str(urls[i]),
                               _strip_tags(d.get("body"))))
    elif kind == "ghost":
        rows = data.get("posts") if isinstance(data, dict) else None
        if not isinstance(rows, list):
            raise ValueError("no posts list (not a ghost content api answer)")
        for p in rows:
            if isinstance(p, dict) and _str(p.get("url")):
                out.append(Doc(_strip_tags(p.get("title")), _str(p["url"]), _strip_tags(p.get("excerpt")),
                               _str(p.get("published_at"))[:10]))
    else:
        for r in _records(data):
            url = _pick(r, _URL_KEYS)
            if url:
                text = " ".join(_strip_tags(r.get(k)) for k in _TEXT_KEYS if isinstance(r.get(k), str))
                out.append(Doc(_strip_tags(_pick(r, _TITLE_KEYS)), url, text, _date(_str(r.get("date")))))
        if not out:
            raise ValueError("no list of pages with urls in the json")
    return out


def docs_search(docs, query, n, root):
    """(hits, total) of a query over a list of Doc: pages that hold every
    query word first, words in the title counting more than in the text,
    the whole query as a phrase most of all."""
    tokens = sorted(query_tokens(query)) or [w for w in query.lower().split() if w]
    phrase = " ".join(query.lower().split())
    scored = []
    for i, d in enumerate(docs):
        title, text = d.title.lower(), d.text.lower()
        in_title = [t for t in tokens if t in title]
        in_text = [t for t in tokens if t in text]
        matched = set(in_title) | set(in_text)
        if not matched:
            continue
        score = 10 * len(in_title) + sum(min(text.count(t), 5) for t in in_text) \
            + (25 if phrase and phrase in title else 0) + (8 if phrase and phrase in text else 0)
        scored.append((len(matched) / len(tokens), score, -i, d))
    scored.sort(key=lambda s: (s[0], s[1], s[2]), reverse=True)
    hits = []
    for _, _, _, d in scored[:n]:
        hits.append(SiteHit(title=d.title or d.url or root, url=urljoin(root, d.url), snippet=_cut(d.text, tokens=tokens),
                            date=d.date))
    return hits, len(scored)


_JS_ESCAPE = re.compile(r"\\(u\{[0-9a-fA-F]{1,6}\}|u[0-9a-fA-F]{4}|x[0-9a-fA-F]{2}|\r\n|.)", re.S)
_JS_SIMPLE = {"n": "\n", "r": "\r", "t": "\t", "b": "\b", "f": "\f", "v": "\v", "0": "\0", "\n": "", "\r": "", "\r\n": ""}


def _js_char(m):
    s = m.group(1)
    if s[0] == "u" and len(s) > 1 and s[1] in "{0123456789abcdefABCDEF":
        code = int(s[2:-1] if s[1] == "{" else s[1:], 16)
        return chr(code) if code <= 0x10FFFF else "\ufffd"
    if s[0] == "x" and len(s) == 3:
        return chr(int(s[1:], 16))
    return _JS_SIMPLE.get(s, s)


def js_parsed_json(text):
    """the json text inside JSON.parse('...') with the string's javascript
    escapes undone, None when the script has no JSON.parse. mdbook 0.4.4x
    writes its index so: window.search = Object.assign(window.search,
    JSON.parse('{...}')), quotes and backslashes escaped for the string;
    read as plain json it failed at the first \\\\ (doc.rust-lang.org/book,
    2026-11-24)."""
    m = re.search(r"JSON\.parse\(\s*(['\"])", text[:2000])
    if m is None:
        return None
    end = text.rfind(m.group(1) + ")")
    if end <= m.end():
        raise ValueError("JSON.parse( without its closing quote")
    literal = text[m.end():end]
    out = _JS_ESCAPE.sub(_js_char, literal)
    if "\\u" in literal:
        # a character outside the bmp came as a surrogate pair: one again
        out = out.encode("utf-16", "surrogatepass").decode("utf-16", "replace")
    return out


def _parse_index(kind, text):
    """the parsed index a docs generator wrote. cpu-bound, run in a thread."""
    text = text.strip().lstrip("﻿")
    if kind == "sphinx":
        start, end = text.find("("), text.rfind(")")
        if not text.startswith("Search.setIndex") or start < 0 or end <= start:
            raise ValueError("not a sphinx search index (no Search.setIndex)")
        body = text[start + 1:end]
        try:
            data = jsonshape.loads(body)
        except ValueError:
            # sphinx before 6 wrote a javascript literal: object keys unquoted
            data = jsonshape.loads(re.sub(r'([{,])\s*([A-Za-z_$][\w$]*|\d+)\s*:', r'\1"\2":', body))
        if not isinstance(data, dict) or "docnames" not in data:
            raise ValueError("no docnames in the sphinx index")
        return data
    if kind == "mdbook" and not text.startswith("{"):
        inner = js_parsed_json(text)
        if inner is not None:
            text = inner
        else:
            # searchindex.js before 0.4.4x: Object.assign(window.search, {...});
            start, end = text.find("{"), text.rfind("}")
            if start < 0 or end <= start:
                raise ValueError("no json in the mdbook searchindex.js")
            text = text[start:end + 1]
    return _docs(kind, jsonshape.loads(text))


# parsed indexes this process holds, by url: a docs index is downloaded
# once (fetch caches its text a day) and parsed once an hour, not per query.
# bounded by their text's size too: a parsed index takes several times its
# text in memory, and six of INDEX_MAX_CHARS would be gigabytes
_INDEXES = {}
_INDEX_KEEP_S = 3600
_INDEX_MAX = 6
_INDEX_HELD_CHARS = 60_000_000


# -- the run ----------------------------------------------------------------------------------

class _Run:
    """one site search: the site, the query, its deadlines, and what was
    learned and tried."""

    def __init__(self, rt, t, query, lang, n, fresh, end=None, read=0):
        self.rt, self.t, self.query, self.lang, self.n, self.fresh = rt, t, query, lang, n, fresh
        # search requests skip fetch's day-long page cache: RESULT_TTL_S is
        # the freshness of a site search. probes that replay saved answers
        # turn this off
        self.fresh_search = True
        self.tried, self.notes = [], []
        self.home_html, self.home_url, self.charset = "", t.home, ""
        # the site's address: where its homepage redirects when that is
        # another domain (bücher.de to www.buecher.de), else its own
        self.origin = t.origin
        self.suggest = ""
        # the homepage only opened in the real browser: the site walls off
        # plain clients, so its search pages go to the browser at once
        # instead of through every browser profile first (forums.raspberrypi
        # .com, 2026-11-24: http 403 for all six profiles, page and search)
        self.walled = False
        # the homepage was a wall that no browser got past: the probes went
        # out blind, and their "not here" says nothing of the site
        # (community.mybb.com served "please refresh to continue" and was
        # remembered as having no search, 2026-11-24)
        self.blind = False
        # a try failed for a reason that may pass (a wall, a timeout, a 5xx,
        # a pause, the time running out): the web engines' answer is then a
        # stand-in, kept DEGRADED_TTL_S only
        self.passing = False
        # the site's own search answered, with hits or with none (_search)
        self.answered = False
        self._home = None
        now = asyncio.get_running_loop().time()
        self.end = end if end is not None else now + CALL_DEADLINE_S
        reserve = PAGES_MIN_S if read else 0
        self.own_end = min(now + OWN_SEARCH_S, self.end - WEB_MIN_S - reserve)
        self.web_end = self.end - reserve

    def hosts(self, *urls):
        return list(dict.fromkeys(h for h in (self.t.host, _host(self.home_url), *map(_host, urls)) if h))

    def left(self, until=None):
        """seconds left of the own search (or until `until`, loop time)."""
        return (self.own_end if until is None else until) - asyncio.get_running_loop().time()

    def bounded(self, until=None):
        """the runtime for one fetch: FETCH_DEADLINE_S no longer than the
        time left."""
        cap = float(self.rt.config.FETCH_DEADLINE_S)
        return search_mod.with_limits(self.rt, FETCH_DEADLINE_S=min(cap, max(STEP_MIN_S, self.left(until) - 1)))

    def home(self):
        if self._home is None:
            self._home = home_links(self.home_html, self.home_url)
        return self._home


TIME_UP = "not asked: the time of the site's own search was up"


def _unasked(url, why=TIME_UP):
    return FetchReply(url=url, error=why, chars_total=0, offset=0, chars_returned=0, truncated=False)


async def _get(run, url, limit, *, search=False, rescue=False, until=None):
    """one page or api answer through fetch, as text (raw=True): vetted,
    walls named, tolls paid, charsets decoded, within the time left (fetch
    is handed it as its FETCH_DEADLINE_S). never raises."""
    if run.left(until) < STEP_MIN_S:
        return _unasked(url)
    return await fetch_mod.fetch(run.bounded(until), url, run.lang, max_chars=limit, raw=True, rescue=rescue,
                                 fresh=run.fresh or (search and run.fresh_search))


def _final(page, url):
    """the address relative links of an answer resolve against: where a
    redirect led, not an archive's or the browser's label."""
    via = page.via or ""
    if via.startswith(("http://", "https://")) and "web.archive.org" not in via and "archive.ph" not in via:
        return via
    return url


def _walled(page, html_kind):
    e = page.error or ""
    return e.startswith("blocked") or bool(re.match(r"http (403|503) \(", e)) or (html_kind and e.startswith("http 403")) \
        or "javascript" in e


def _paused(page):
    e = page.error or ""
    return page.status == 429 or e.startswith(("http 429", "resting"))


_DEAD_WORDS = ("timed out", "timeout", "could not connect", "couldn't connect", "connection refused", "no route to host",
               "could not resolve", "couldn't resolve")


def _dead(page):
    """whether the host did not answer at all (no connection, a timeout):
    its other search pages would only wait out the same silence, each up to
    TIMEOUT_S, so the tries end there."""
    e = (page.error or "").lower()
    return (e.startswith("network error") and any(w in e for w in _DEAD_WORDS)) or e.startswith("timed out:")


def _failure(page):
    reason = page.error or "no answer"
    if page.tried:
        reason += f" (then: {'; '.join(page.tried)[:400]})"
    return reason


def _in_browser(page):
    return any("real browser" in n for n in page.notes)


async def _fetch_answer(run, url, html_kind, rescue=True):
    """(answer, note, whether the browser read it). the rescues (other
    profiles, a real browser, archives) run only when the first try met a
    wall: a 404 from a probe is the answer."""
    page = await _get(run, url, JSON_MAX_CHARS, search=True)
    if rescue and page.error and _walled(page, html_kind) and not _paused(page):
        again = await _get(run, url, JSON_MAX_CHARS, search=True, rescue=True)
        if not again.error:
            return again, f"the plain read was refused ({page.error}); read after: {'; '.join(again.tried)[:300]}", \
                _in_browser(again)
        return again.model_copy(update={"error": f"{page.error}; rescues: {_failure(again)}"}), "", False
    return page, "", False


def _json(text):
    return jsonshape.loads(text)


def _walled_answer(page, what, human):
    """the Outcome of an answer that is a bot wall or a javascript challenge
    served with http 200, or None when it is the site's own answer. a wall
    is no "not here": a browser, or the next try, may get past it."""
    marker = challenge(page.text)
    if not marker:
        return None
    return Outcome(reason=f"a bot wall or javascript challenge instead of {what} ({marker})", search_url=human,
                   walled=True, js=True)


async def _attempt(run, m):
    """one method, as an Outcome. never raises: a bug in a reader is this
    method's failure, logged, and the next method goes on."""
    try:
        if m.kind == "algolia":
            return await _try_algolia(run, m)
        if m.kind in ("sphinx", "mkdocs", "mdbook", "jsonindex", "ghost"):
            return await _try_index(run, m)
        count = min(run.n, _COUNT_CAP.get(m.kind, run.n))
        offsets = tuple(m.extra.get("offsets") or (1, 1))
        url = fill(m.url, run.query, count, m.encoding, run.lang, offsets)
        human = fill(m.human, run.query, count, m.encoding, run.lang, offsets) if m.human else (url if m.kind == "html" else "")
        browser_first = m.extra.get("browser") or run.walled
        if browser_first:
            out = await _try_browser(run, m, url)
            if out.ok or m.kind == "html":
                return replace(out, search_url=out.search_url if m.kind == "html" else human)
            # a json api the browser could not read: one plain try still
            run.tried.append(f"{m.label}: {out.reason}; asked plainly too")
        page, note, by_browser = await _fetch_answer(run, url, m.kind == "html", rescue=not run.walled)
        if page.error:
            return Outcome(reason=_failure(page), search_url=human, walled=_walled(page, m.kind == "html"),
                           pause=_paused(page), dead=_dead(page), js="javascript" in page.error,
                           definitive=page.status in _NOT_THERE and not page.tried)
        notes = [note] if note else []
        notes += [n for n in page.notes if "archived copy" in n]
        if m.kind == "html":
            final = _final(page, url)
            hits, why = await asyncio.to_thread(html_hits, page.text, final, run.query, run.hosts(final),
                                                await asyncio.to_thread(run.home), m.family, url,
                                                "anywhere" if by_browser else "strong")
            if not hits:
                walled = _walled_answer(page, "a results page", human)
                if walled is not None:
                    return walled
                no_echo = why.startswith(NO_ECHO)
                return Outcome(reason=why, search_url=human, js=no_echo or looks_scripted(page.text), definitive=no_echo)
            return Outcome(ok=True, hits=hits, search_url=human, notes=notes + ([why] if why else []), browser=by_browser)
        if m.kind == "rss":
            hits, is_feed = await asyncio.to_thread(rss_hits, page.text, _final(page, url))
            if not is_feed:
                return _walled_answer(page, "a feed", human) or Outcome(
                    reason=f"not an rss or atom feed ({page.content_type or 'no content type'})", search_url=human,
                    definitive=True)
            return Outcome(ok=True, hits=hits, search_url=human or url, notes=notes)
        try:
            data = await asyncio.to_thread(_json, page.text)
        except ValueError as e:
            walled = _walled_answer(page, "json", human)
            if walled is None:
                return Outcome(reason=f"answered without json ({page.content_type or 'no content type'}, "
                                      f"{len(page.text)} characters: {str(e)[:80]})", search_url=human, definitive=True)
            if browser_first:
                return walled
            # a json api behind a challenge (served with 200, so fetch
            # rescued nothing): the browser passes it and hands the json over
            out = await _try_browser(run, m, url)
            if out.ok:
                return replace(out, search_url=human)
            return replace(walled, reason=f"{walled.reason}; in a real browser: {out.reason}")
        hits, total, more, suggestions = _parsed(m, data, run.query, run.n, base=_final(page, url))
        return Outcome(ok=True, hits=hits, total=total, notes=notes + more, suggestions=suggestions, search_url=human)
    except _Drift as e:
        return Outcome(reason=f"answered, but not as {m.family} does: {e}", definitive=True)
    except Exception as e:  # noqa: BLE001 - one method's bug must not end the search; logged with its traceback
        log.exception("site_search: %s on %s", m.label, run.t.home)
        return Outcome(reason=f"internal {type(e).__name__}: {e} (a weltsuche bug; the traceback is in weltsuche.log)")


def _takes(fn, name):
    """whether `fn` accepts the keyword `name` (browser.render has budget_s
    now; a version without it must still be called right)."""
    try:
        params = inspect.signature(fn).parameters.values()
    except (TypeError, ValueError):
        return False
    return any(p.name == name or p.kind is inspect.Parameter.VAR_KEYWORD for p in params)


async def _in_real_browser(run, url, until=None):
    """(text, final url, content type, error) of `url` in the real browser:
    browser.render, which hands a json or text answer over as its body and a
    page as its rendered dom; fetch's browser route where the browser
    module has no render. bounded by the time left (RENDER_BUDGET_S is a
    minute of its own)."""
    left = run.left(until)
    if left < STEP_MIN_S:
        return "", url, "", "not rendered: the time of the site's own search was up"
    render = getattr(browser_mod, "render", None)
    if render is None:
        page = await fetch_mod.fetch(run.bounded(until), url, run.lang, max_chars=JSON_MAX_CHARS, raw=True, route="browser",
                                     fresh=True)
        return page.text, _final(page, url), page.content_type, page.error
    budget = {"budget_s": max(STEP_MIN_S, left - 1)} if _takes(render, "budget_s") else {}
    try:
        r = await render(run.rt, url, run.lang, **budget)
    except net.UnsafeUrl as e:
        return "", url, "", f"refused: {e}"
    except Exception as e:  # noqa: BLE001 - BrowserError and playwright's own errors are this route's answer
        return "", url, "", f"browser: {str(e).splitlines()[0][:300] if str(e) else type(e).__name__}"
    final = str(getattr(r, "final_url", "") or url)
    wall = str(getattr(r, "wall", "") or "")
    if wall.startswith(SIGN_IN):
        return "", final, "", f"sign-in: the site shows this to signed-in users only ({wall})"
    if wall:
        return "", final, "", f"blocked: still a wall in a real browser ({wall})"
    status = int(getattr(r, "status", 200) or 200)
    ctype = str(getattr(r, "content_type", "") or "text/html")
    body = getattr(r, "body", b"") or b""
    text = decode_html(body, ctype) if body else str(getattr(r, "html", "") or "")
    if status >= 400:
        return "", final, ctype, f"http {status} in a real browser"
    return text, final, ctype, ""


async def _try_browser(run, m, url):
    """the method's answer read in a real browser: a results page built by
    javascript, or any answer of a site that walls off plain clients."""
    text, final, ctype, error = await _in_real_browser(run, url)
    if error or not text.strip():
        # a sign-in page is the site's answer for a guest, not a wall: no
        # later try gets past it either
        return Outcome(reason=f"in a real browser: {error or 'an empty page'}", search_url=url,
                       pause="http 429" in error, definitive=error.startswith("sign-in"))
    note = "read in a real browser (camoufox): the site refuses plain clients, or builds its results with javascript"
    if m.kind == "html":
        hits, why = await asyncio.to_thread(html_hits, text, final, run.query, run.hosts(final),
                                            await asyncio.to_thread(run.home), m.family, url, "anywhere")
        if not hits:
            return Outcome(reason=f"rendered in a real browser, still {why}", search_url=url)
        return Outcome(ok=True, hits=hits, search_url=url, browser=True, notes=[note] + ([why] if why else []))
    if m.kind == "rss":
        hits, is_feed = await asyncio.to_thread(rss_hits, text, final)
        if not is_feed:
            return Outcome(reason=f"in a real browser: not an rss or atom feed ({ctype})", search_url=url)
        return Outcome(ok=True, hits=hits, search_url=url, browser=True, notes=[note])
    try:
        data = await asyncio.to_thread(_json, text)
    except ValueError:
        return Outcome(reason=f"in a real browser: answered without json ({ctype}, {len(text)} characters)", search_url=url)
    hits, total, more, suggestions = _parsed(m, data, run.query, run.n, base=final)
    return Outcome(ok=True, hits=hits, total=total, notes=[note, *more], suggestions=suggestions, browser=True)


async def _index(run, url, kind):
    """(the parsed index, error)."""
    held = _INDEXES.get(url)
    if held is not None and not run.fresh and time.monotonic() - held[0] < _INDEX_KEEP_S and held[1] == kind:
        return held[2], ""
    page = await _get(run, url, INDEX_MAX_CHARS, rescue=run.walled)
    if page.error:
        return None, _failure(page)
    if page.truncated:
        return None, f"the index is over {INDEX_MAX_CHARS} characters; not searched"
    try:
        data = await asyncio.to_thread(_parse_index, kind, page.text)
    except (ValueError, TypeError, AttributeError) as e:
        return None, f"the index does not parse: {str(e)[:200]}"
    _INDEXES[url] = (time.monotonic(), kind, data, len(page.text))
    while len(_INDEXES) > 1 and (len(_INDEXES) > _INDEX_MAX or sum(v[3] for v in _INDEXES.values()) > _INDEX_HELD_CHARS):
        _INDEXES.pop(min(_INDEXES, key=lambda k: _INDEXES[k][0]))
    return data, ""


async def _try_index(run, m):
    kind = "jsonindex" if m.kind == "jsonindex" else m.kind
    data, error = await _index(run, m.url, kind)
    human = fill(m.human, run.query, run.n) if m.human else ""
    if data is None:
        return Outcome(reason=error, search_url=human)
    root = m.extra.get("root") or run.t.home_dir
    if kind == "sphinx":
        hits, total = await asyncio.to_thread(sphinx_search, data, run.query, run.n, root, m.extra.get("suffix", ".html"),
                                              m.extra.get("builder", "html"))
    else:
        hits, total = await asyncio.to_thread(docs_search, data, run.query, run.n, root)
    return Outcome(ok=True, hits=hits, total=total, search_url=human,
                   notes=[f"searched the site's own index ({m.url}) here, as its search box does in the browser"])


async def _algolia_scan(run, m, html, page_url):
    """the docsearch config from the site's scripts, when the page names
    algolia but does not inline its key: SCRIPT_SCAN_MAX scripts on a hint,
    SCRIPT_SCAN_KNOWN_APP once the page names its algolia app."""
    found = dict(m.extra)
    budget = SCRIPT_SCAN_KNOWN_APP if found.get("app_id") else SCRIPT_SCAN_MAX
    for src in (await asyncio.to_thread(script_urls, html, page_url, run.origin))[:budget]:
        page = await _get(run, src, 8_000_000)
        if page.error:
            run.tried.append(f"algolia config in {src}: {page.error}")
            if page.error == TIME_UP:
                break
            continue
        cfg = await asyncio.to_thread(algolia_config, page.text)
        if cfg.get("api_key") and cfg.get("index") and (not found.get("app_id") or cfg["app_id"] == found["app_id"]
                                                        or not cfg.get("app_id")):
            found.update({k: v for k, v in cfg.items() if v})
            m.extra.update(found, scan=False, script=src)
            return True
    run.tried.append("algolia docsearch: the page names algolia"
                     + (f" (app {found['app_id']})" if found.get("app_id") else "")
                     + f", but no search key and index were found in it or its first {budget} scripts")
    return False


# the facets a docsearch index narrows by: the page's language, the docs
# version, docusaurus' per-version tag
_ALGOLIA_FACETS = ["language", "lang", "docusaurus_tag", "version", "docsearch_version"]


def docsearch_filters(facets, lang):
    """the facet filters a docs site's own search box sends (docusaurus'
    contextual search: the site's language, the current version): without
    them docusaurus.io answered "sidebar autogenerated" with the same page
    in every old version and in portuguese (2026-11-24). from the facet
    values the index reports; [] when it has none of them."""
    out = []
    facets = _obj(facets)
    for key in ("language", "lang"):
        values = [str(v) for v in _obj(facets.get(key))]
        if values:
            pick = (next((v for v in values if v.lower() == lang), None)
                    or next((v for v in values if v.lower().split("-")[0] == lang), None)
                    or next((v for v in values if v.lower() in ("en", "en-us")), None))
            if pick:
                out.append([f"{key}:{pick}"])
            break
    tags = [str(t) for t in _obj(facets.get("docusaurus_tag"))]
    if tags:
        # per docs plugin its newest release (docs-default-3.9.2); "-current"
        # is the unreleased "next" where a site keeps versions, so it counts
        # only without any; "default" is the blog and the plain pages
        newest = {}
        for t in tags:
            m = re.fullmatch(r"(docs-.+?)-(\d+(?:\.\d+)*)", t)
            if m:
                version = tuple(int(x) for x in m.group(2).split("."))
                if version > newest.get(m.group(1), ((), ""))[0]:
                    newest[m.group(1)] = (version, t)
        picked = [t for _, t in newest.values()] or [t for t in tags if t.endswith("-current")]
        picked += [t for t in tags if t == "default"]
        if picked:
            out.append([f"docusaurus_tag:{t}" for t in picked])
        return out
    for key in ("version", "docsearch_version"):
        values = [str(v) for v in _obj(facets.get(key))]
        pick = next((v for v in values if v.lower() in ("current", "latest", "stable")), None)
        if pick is None:
            numbered = [v for v in values if re.fullmatch(r"v?\d+(?:\.\d+)*", v)]
            pick = max(numbered, key=lambda v: tuple(int(x) for x in v.lstrip("v").split(".")), default=None)
        if pick:
            out.append([f"{key}:{pick}"])
            break
    return out


async def _algolia_post(run, url, headers, body):
    """(json, error) of one algolia query. redirects are not followed: the
    host was vetted, a hop it points to would not be (algolia's api never
    redirects)."""
    left = run.left()
    if left < STEP_MIN_S:
        return None, TIME_UP
    try:
        await net.vet_url(url)
        async with asyncio.timeout(left):
            resp = await run.rt.http.post("sitesearch", url, lang=run.lang, document=False, json_body=body,
                                          extra_headers=headers, check=False, allow_redirects=False,
                                          bucket="sitesearch:algolia", gap=ALGOLIA_GAP_S)
    except TimeoutError:
        return None, f"algolia did not answer within the {left:.0f}s left of the site's own search"
    except net.UnsafeUrl as e:
        return None, f"refused: {e}"
    except net.Resting as e:
        return None, str(e)
    except DNSError as e:
        # vet_url raises curl_cffi's DNSError for a name that does not resolve
        return None, f"{urlsplit(url).hostname} does not resolve here: {net.describe(e)}"
    except RequestException as e:
        return None, f"network error, worth a retry later: {net.describe(e)}"
    if resp.status_code >= 400:
        try:
            message = str((resp.json() or {}).get("message") or "")
        except ValueError:
            message = (resp.text or "")[:200]
        return None, f"algolia answered http {resp.status_code}: {message[:200]}"
    try:
        return resp.json(), ""
    except ValueError:
        return None, "algolia answered without json"


async def _try_algolia(run, m):
    app, key, index = m.extra.get("app_id", ""), m.extra.get("api_key", ""), m.extra.get("index", "")
    if not (re.fullmatch(r"[A-Z0-9]{8,12}", app) and re.fullmatch(r"[a-f0-9]{32}", key) and index):
        return Outcome(reason="no complete algolia config (app id, search key, index)")
    url = f"https://{app.lower()}-dsn.algolia.net/1/indexes/{quote(index, safe='')}/query"
    body = {"query": run.query, "hitsPerPage": min(run.n, _COUNT_CAP["algolia"]), "attributesToSnippet": ["content:40"],
            "snippetEllipsisText": "…", "highlightPreTag": "", "highlightPostTag": ""}
    headers = {"X-Algolia-Application-Id": app, "X-Algolia-API-Key": key, "Origin": run.t.origin,
               "Referer": run.home_url or run.t.origin + "/", "Sec-Fetch-Site": "cross-site"}
    human = fill(m.human, run.query, run.n) if m.human else ""
    filters = m.extra.get("facet_filters")
    notes = [f"algolia index {index!r}, the one the site's search box asks"]
    if filters is None:
        # the first search here also asks which facets the index has; the
        # filters chosen are kept with the method for the site's next searches
        data, error = await _algolia_post(run, url, headers, {**body, "facets": _ALGOLIA_FACETS})
        if data is None:
            return Outcome(reason=error, pause="http 429" in error)
        filters = m.extra["facet_filters"] = docsearch_filters(_obj(data).get("facets"), run.lang)
        if filters:
            narrowed, error = await _algolia_post(run, url, headers, {**body, "facetFilters": filters})
            if isinstance(narrowed, dict) and narrowed.get("hits"):
                data = narrowed
            else:
                notes.append(f"its facets {filters} found nothing ({error or 'no hits'}); every version and language shown")
    else:
        data, error = await _algolia_post(run, url, headers, {**body, "facetFilters": filters} if filters else body)
        if data is None:
            return Outcome(reason=error, pause="http 429" in error)
    if filters:
        notes.append("narrowed as the site's own search box does: " + ", ".join(" or ".join(map(str, f)) for f in filters))
    hits, total = algolia_hits(data, run.n)
    # an index that keeps paths only (/docs/intro): on the site's own address
    hits, dropped = usable(hits, run.home_url or run.t.home)
    return Outcome(ok=True, hits=hits, total=total, search_url=human, notes=notes + ([dropped] if dropped else []))


def _method_key(run):
    return f"sitesearch|method|v{METHOD_VERSION}|{run.t.key}"


async def _cache_get(rt, key, ttl):
    """rt.cache.get, any fault of the cache a miss (logged): a cache that
    cannot be read costs a search, never the answer."""
    try:
        return await rt.cache.get(key, ttl)
    except Exception as e:  # noqa: BLE001 - logged; the search goes on without the entry
        log.warning("site_search: the cache could not be read for %s (%s: %s)", key[:80], type(e).__name__, e)
        return None


async def _cache_put(rt, key, value):
    try:
        await rt.cache.put(key, value)
    except Exception as e:  # noqa: BLE001 - logged; only the next search misses it
        log.warning("site_search: %s could not be cached (%s: %s)", key[:80], type(e).__name__, e)


async def _cached_method(run):
    raw = await _cache_get(run.rt, _method_key(run), METHOD_TTL_S)
    if not isinstance(raw, dict) or not isinstance(raw.get("method"), dict):
        return None
    try:
        m = Method(**raw["method"])
    except (KeyError, TypeError):
        return None
    if not isinstance(m.extra, dict) or not isinstance(m.url, str):
        return None
    run.suggest = _str(raw.get("suggest"))
    return m


async def _forget(run, why):
    """the cached method answered "not here" (the site was relaunched on
    something else): dropped, so the next search finds the site's search
    again, or remembers that it has none. kept, it was asked first and failed
    on every query, each followed by a whole discovery (2026-11-24)."""
    await _cache_put(run.rt, _method_key(run), {"method": None, "dropped": time.time(), "why": why[:300]})


# a site where every way of searching answered "not here" (404s, pages
# that ignore the query) is not probed again for every query: its probes
# would only repeat. kept briefly, and only for such answers: a wall, a 5xx
# or a network error is never remembered
NONE_TTL_S = 6 * 3600


def _none_key(run):
    return f"sitesearch|none|v{METHOD_VERSION}|{run.t.key}"


async def _remember(run, m, out):
    """the method that answered, for the site's next searches; one that
    only the browser could read goes to the browser at once next time."""
    if out.browser and not m.extra.get("browser"):
        m = replace(m, extra={**m.extra, "browser": True})
    await _cache_put(run.rt, _method_key(run), {"method": asdict(m), "suggest": run.suggest, "found": time.time()})
    if run.fresh:
        # a search found again: an older "none usable here" is wrong now
        await _cache_put(run.rt, _none_key(run), None)


async def _home_in_browser(run, url, why):
    """(html, final url) of the homepage read again in the real browser,
    when the plain read was a wall (`why`, thin_home): the platform is told
    by what the browser shows, and the search pages go to the browser too.
    None when the browser could not get past it either: the probes then go
    out blind (run.blind), and their "not here" is not remembered."""
    text, final, _, error = await _in_real_browser(run, url)
    still = error or (thin_home(text) if text else "an empty page")
    if still:
        run.blind = True
        run.notes.append(f"the homepage is {why}; in a real browser too ({still[:200]}): the site's search was looked "
                         f"for blind, at the usual places")
        return None
    run.walled = True
    run.notes.append(f"the homepage was {why} to a plain client and opened in the real browser; the site's search "
                     f"pages are read there too")
    return text, final


async def _discover(run):
    """every way the site offers to search it, best first. never raises: a
    fault in reading the homepage's markup is in `tried`, and discovery goes
    on with what it has."""
    home = run.t.home
    page = await _get(run, home, HOME_MAX_CHARS, rescue=True)
    if page.error and not _paused(page) and not _dead(page) and home.rstrip("/") != run.t.origin:
        run.tried.append(f"the page given ({home}): {_failure(page)}; reading the site's root instead")
        home = run.t.origin + "/"
        page = await _get(run, home, HOME_MAX_CHARS, rescue=True)
    if page.error:
        run.tried.append(f"homepage: {_failure(page)}")
        run.passing = True
        return [], _paused(page)
    html = page.text
    run.home_html, run.home_url = html, _final(page, home)
    if any("archived copy" in n for n in page.notes):
        run.notes.append("the homepage was read from an archived copy (the live one refused); the site's search is still asked live")
    if _in_browser(page):
        run.walled = True
        run.notes.append("the site refuses plain clients (its homepage opened only in the real browser); its search pages "
                         "are read in the browser too")
    thin = thin_home(html)
    if thin and _in_browser(page):
        run.blind = True
        run.notes.append(f"the homepage is {thin}, even in the real browser: the site's search was looked for blind")
    elif thin:
        again = await _home_in_browser(run, run.home_url, thin)
        if again is not None:
            html, final = again
            run.home_html, run.home_url = html, final or run.home_url
            run._home = None
    # a site that moved to another domain is searched where it is now. a
    # redirect within its own domain keeps the site's address: gitlab.com
    # sends a guest's homepage to about.gitlab.com, and its api built there
    # answered 404 (2026-11-24); the rest of such a site still answers at home
    moved = not _same_registrable(run.home_url, run.t.origin)
    run.origin = (_origin_of(run.home_url) or run.t.origin) if moved else run.t.origin
    if moved:
        run.notes.append(f"{run.t.host} redirects to {_host(run.home_url)}: the site's search is looked for there")
    run.charset = page_charset(html)
    methods = []

    async def step(what, fn, *args):
        """one pure step of discovery in a thread; a fault is a line in tried."""
        try:
            return await asyncio.to_thread(fn, *args)
        except Exception as e:  # noqa: BLE001 - logged; discovery goes on with the other steps
            log.exception("site_search: %s of %s", what, run.home_url)
            run.tried.append(f"{what}: internal {type(e).__name__}: {e} (a weltsuche bug; the traceback is in weltsuche.log)")
            return None

    methods += await step("the homepage's platform", detect, html, run.home_url, run.origin, run.charset) or []
    descriptors = await step("the homepage's opensearch links", opensearch_links, html, run.home_url) or []
    if len(descriptors) > 2:
        run.tried.append(f"opensearch: {len(descriptors)} descriptors announced, the first 2 read")
    for href in descriptors[:2]:
        if not _same_registrable(href, run.origin):
            run.tried.append(f"opensearch descriptor on another site ({href}): not followed")
            continue
        desc = await _get(run, href, 400_000)
        if desc.error:
            run.tried.append(f"opensearch descriptor {href}: {desc.error}")
            continue
        osd = await step(f"opensearch descriptor {href}", parse_opensearch, desc.text, _final(desc, href))
        if osd is None:
            continue
        found, suggest, skipped = opensearch_methods(osd, run.origin)
        methods += found
        run.tried += skipped
        run.suggest = run.suggest or suggest
        if not found and not suggest:
            run.tried.append(f"opensearch descriptor {href}: no usable template")
    for m in [m for m in methods if m.kind == "algolia" and m.extra.get("scan")]:
        await _algolia_scan(run, m, html, run.home_url)
    methods = [m for m in methods if m.kind != "algolia" or m.extra.get("api_key")]
    methods += await step("the homepage's search forms", form_methods, html, run.home_url, run.origin, run.charset) or []
    site = replace(run.t, origin=run.origin, home_dir=urljoin(run.home_url, "./")) if moved else run.t
    methods += pattern_methods(site)
    unique, seen = [], set()
    for m in methods:
        if m.ident() not in seen:
            seen.add(m.ident())
            unique.append(m)
    unique.sort(key=lambda m: m.priority)
    return unique, False


async def _own(run, family):
    """(outcome, method) of the site's own search, or (None, None) when no
    method answered. the method that answered is remembered for the site."""
    cached = None if run.fresh else await _cached_method(run)
    if cached is not None and family in ("auto", cached.family):
        out = await _attempt(run, cached)
        if out.ok:
            if out.browser and not cached.extra.get("browser"):
                await _remember(run, cached, out)
            return out, cached
        run.tried.append(f"{cached.label} (it worked here before): {out.reason}")
        if not out.definitive:
            run.passing = True
        if out.pause or out.dead:
            return out, cached
        if out.definitive:
            await _forget(run, out.reason)
    elif cached is None and family == "auto" and not run.fresh:
        none = await _cache_get(run.rt, _none_key(run), NONE_TTL_S)
        if isinstance(none, dict):
            try:
                ago = max(0, int((time.time() - float(none.get("found") or 0)) / 60))
            except (TypeError, ValueError):
                ago = 0
            run.tried.append(f"the site's own search: none usable here when looked for {ago} min ago "
                             f"({_str(none.get('why'))[:300]}); fresh=true looks again")
            return None, None
    methods, paused = await _discover(run)
    if paused:
        return Outcome(reason="the site asked for a pause", pause=True), None
    if family != "auto":
        chosen = [m for m in methods if m.family == family]
        if not chosen:
            chosen = defaults(run.t, family)
            if chosen:
                run.notes.append(f"method={family}: not recognised in the site's markup; tried at its usual place")
        methods = chosen
        if not methods:
            run.tried.append(f"method={family}: the site shows no sign of it, and it has no fixed place to try")
    tries, scripted, settled, cut = 0, None, [], False
    for i, m in enumerate(methods):
        if cached is not None and m.ident() == cached.ident():
            continue
        out_of_time = run.left() < STEP_MIN_S
        if tries >= MAX_TRIES or out_of_time:
            rest = [x.label for x in methods[i:]]
            why = "the site's own search ran out of time" if out_of_time else f"{MAX_TRIES} tries are the limit per discovery"
            run.tried.append(f"not tried, {why}: {', '.join(dict.fromkeys(rest))}")
            cut = True
            run.passing = run.passing or out_of_time
            break
        tries += 1
        out = await _attempt(run, m)
        if out.ok:
            # a method the caller forced answers this search only: the
            # site's own choice stays what discovery found best
            if family == "auto":
                await _remember(run, m, out)
            return out, m
        run.tried.append(f"{m.label}: {out.reason}")
        settled.append(out.definitive)
        if not out.definitive:
            run.passing = True
        if out.pause or out.dead:
            return out, m
        if scripted is None and m.kind == "html" and (out.js or out.walled):
            scripted = m
    if scripted is not None and not scripted.extra.get("browser") and not run.walled:
        m = replace(scripted, label=scripted.label + ", rendered in a real browser",
                    extra={**scripted.extra, "browser": True})
        out = await _attempt(run, m)
        if out.ok:
            if family == "auto":
                await _remember(run, m, out)
            return out, m
        run.tried.append(f"{m.label}: {out.reason}")
        rendered_nothing = out.reason.startswith("rendered in a real browser, still") or out.definitive
        settled.append(rendered_nothing)
        run.passing = run.passing or not rendered_nothing
    if family == "auto" and settled and all(settled) and not cut and not run.blind:
        await _cache_put(run.rt, _none_key(run), {"found": time.time(),
                                                  "why": "; ".join(t.split(":")[0] for t in run.tried[-len(settled):])})
    return None, None


async def _web(run, why):
    """the query on the site through the web engines (site:, the deep set),
    within what is left of the call: each engine is handed that as its
    SEARCH_ENGINE_DEADLINE_S, and answers or says it ran out of time."""
    left = run.left(run.web_end)
    if left < STEP_MIN_S:
        return Outcome(reason=f"the web engines were not asked: the call's {CALL_DEADLINE_S}s were up")
    sites = [run.t.host]
    if not _same_registrable(run.home_url, run.t.origin) and _host(run.home_url):
        sites.append(_host(run.home_url))  # where the site redirects: the engines know it there
    cap = float(run.rt.config.SEARCH_ENGINE_DEADLINE_S)
    rt = search_mod.with_limits(run.rt, SEARCH_ENGINE_DEADLINE_S=min(cap, max(STEP_MIN_S, left - 2)))
    try:
        async with asyncio.timeout(left):
            reply = await search_mod.search(rt, run.query, run.lang, None, list(FALLBACK_ENGINES), run.n, None,
                                            sites=sites)
    except TimeoutError:
        return Outcome(reason=f"the web engines did not answer within the {left:.0f}s left of the call")
    except Exception as e:  # noqa: BLE001 - the fallback's bug must not lose what was tried; logged
        log.exception("site_search: web fallback for %s", run.t.home)
        return Outcome(reason=f"web engines: internal {type(e).__name__}: {e}")
    hits = [SiteHit(title=h.title or h.url, url=h.url, snippet=h.snippet) for h in reply.results]
    prefix = urlsplit(run.t.home_dir).path
    if prefix not in ("", "/"):
        # a docs version or a forum below a portal: its own pages first
        hits.sort(key=lambda h: not urlsplit(h.url).path.startswith(prefix))
    note = f"web engines with site:{' or site:'.join(sites)} ({why}): {reply.summary}"
    if not hits:
        return Outcome(reason=f"the web engines found nothing on {run.t.host} either: {reply.summary}", notes=[note])
    return Outcome(ok=True, hits=hits, notes=[note])


SUGGESTIONS_MAX = 10


async def _suggestions(run):
    """the site's own suggestions for the query (its opensearch suggestions
    template), when its search found little: other spellings, the names the
    site uses. a nicety: at most SUGGEST_S of what is left of the call, and
    never raises (a suggestions answer nested too deeply lost the whole
    reply with its results, 2026-11-24)."""
    if not run.suggest:
        return []
    until = min(run.web_end, asyncio.get_running_loop().time() + SUGGEST_S)
    try:
        page = await _get(run, fill(run.suggest, run.query, SUGGESTIONS_MAX), 200_000, search=True, until=until)
        if page.error:
            run.tried.append(f"suggestions: {page.error}")
            return []
        try:
            data = jsonshape.loads(page.text)
        except ValueError as e:
            run.tried.append(f"suggestions: not json ({str(e)[:80]})")
            return []
        words = [s.strip() for s in _arr(data[1]) if isinstance(s, str)] if isinstance(data, list) and len(data) >= 2 else []
        found = [s for s in dict.fromkeys(words) if s and s.lower() != run.query.lower()]
        if len(found) > SUGGESTIONS_MAX:
            run.tried.append(f"suggestions: {len(found)} given, the first {SUGGESTIONS_MAX} kept")
        return found[:SUGGESTIONS_MAX]
    except Exception as e:  # noqa: BLE001 - suggestions are a nicety; the reply stands without them; logged
        log.exception("site_search: suggestions of %s", run.t.home)
        run.tried.append(f"suggestions: internal {type(e).__name__}: {e} (a weltsuche bug; the traceback is in weltsuche.log)")
        return []


def _reply(run, out=None, method=None, how="", error=""):
    hits = list(out.hits) if out is not None else []
    notes = [*run.notes, *(out.notes if out is not None else [])]
    hits, dropped = usable(hits, run.home_url or run.t.home)
    if dropped:
        notes.append(dropped)
    if len(hits) > run.n:
        notes.append(f"{len(hits)} results, the first {run.n} shown (raise max_results for more)")
        hits = hits[:run.n]
    total = out.total if out is not None else None
    if total is not None and total > len(hits):
        notes.append(f"{total} results in all, {len(hits)} shown"
                     + ("; raise max_results or open search_url for the rest" if out and out.search_url else "; raise max_results for more"))
    return SiteSearchReply(site=run.t.home, query=run.query, how=how or (method.label if method else ""),
                           search_url=out.search_url if out is not None else "", total=total, results=hits,
                           suggestions=out.suggestions if out is not None else [], notes=list(dict.fromkeys(notes)),
                           tried=run.tried, error=error)


async def _search(run, family):
    if family == "web":
        out = await _web(run, "asked for: method='web'")
        return _reply(run, out, how="site: fallback (web engines)", error="" if out.ok else out.reason)
    own, method = None, None
    own_s = max(0.0, run.left())
    try:
        async with asyncio.timeout_at(run.own_end):
            own, method = await _own(run, family)
    except TimeoutError:
        run.passing = True
        run.tried.append(f"the site's own search: stopped after {own_s:.0f}s (discovery and tries together; the rest of "
                         f"the call's {CALL_DEADLINE_S}s is for the web engines and the pages)")
    # the site's own search answered, found or not: a web answer after it
    # is the answer, not a stand-in for a search that failed
    run.answered = own is not None and own.ok
    if own is not None and own.ok and own.hits:
        return _reply(run, own, method)
    if family != "auto":
        # a method the caller chose answers for itself, found or not
        if own is not None and own.ok:
            reply = _reply(run, own, method)
            return reply.model_copy(update={"suggestions": reply.suggestions or await _suggestions(run),
                                            "notes": [*reply.notes, f"{method.label} found nothing; method='auto' also asks the web engines"]})
        return _reply(run, own, method, error=f"method={family} did not answer (see tried); method='auto' tries every way")
    if own is not None and own.ok:
        why = f"{method.label} found nothing"
    elif own is not None and own.pause:
        why = "the site asked for a pause"
    elif own is not None and own.dead:
        why = "the site did not answer (see tried)"
    else:
        why = "the site's own search could not be used (see tried)"
    web = await _web(run, why)
    suggestions = own.suggestions if own is not None else []
    if not web.ok or len(web.hits) < 3:
        suggestions = suggestions or await _suggestions(run)
    if own is not None and own.ok and own.search_url:
        run.notes.append(f"the site's own results page for the query (it found nothing): {own.search_url}")
    if web.ok:
        reply = _reply(run, web, how=f"site: fallback (web engines; {why})")
    else:
        run.tried.append(web.reason)
        error = (f"nothing found: {method.label} answered with no results, and the web engines found nothing on {run.t.host}"
                 if own is not None and own.ok else
                 f"no search of {run.t.host} answered: the site's own search could not be used and the web engines found "
                 f"nothing (see tried)")
        reply = _reply(run, own if own is not None and own.ok else None, method if own is not None and own.ok else None,
                       error=error)
        reply = reply.model_copy(update={"notes": [*reply.notes, *web.notes]})
    return reply.model_copy(update={"suggestions": suggestions})


# what a page's envelope (url, title, notes, tried) adds to the reply over
# its text, and the least text a page read is worth
PAGE_ENVELOPE_CHARS = 700
PAGE_MIN_CHARS = 500


async def _pages(rt, reply, read, focus, lang, end):
    """(pages, notes): the top `read` results read within what is left of
    the call (`end`, loop time). fetch_many is handed that as its deadline,
    so the pages read in time come back and each other one says why not;
    their share of text keeps the whole reply under REPLY_MAX_CHARS."""
    urls = list(dict.fromkeys(h.url for h in reply.results))[:read]
    if not urls:
        return [], []
    left = end - asyncio.get_running_loop().time()
    if left < STEP_MIN_S:
        return [], [f"the top {len(urls)} results were not read: the call's {CALL_DEADLINE_S}s were up (fetch_many reads them)"]
    room = REPLY_MAX_CHARS - len(reply_json(reply)) - PAGE_ENVELOPE_CHARS * len(urls)
    share = max(PAGE_MIN_CHARS, min(6000, min(PAGES_BUDGET_CHARS, room) // len(urls)))
    wanted = reply.query if (focus or "").lower() == "auto" else focus
    requests = [FetchRequest(url=u, lang=lang, max_chars=share, focus=wanted or None) for u in urls]
    cap = float(rt.config.FETCH_DEADLINE_S)
    bounded = search_mod.with_limits(rt, FETCH_MANY_DEADLINE_S=max(1.0, left - 2),
                                     FETCH_DEADLINE_S=min(cap, max(STEP_MIN_S, left - 2)))
    try:
        async with asyncio.timeout(left):
            pages = await fetch_mod.fetch_many(bounded, requests)
    except TimeoutError:
        return [], [f"the top {len(urls)} results could not be read within the {left:.0f}s left of the call "
                    f"(fetch_many reads them)"]
    late = {id(p) for p in pages if (p.error or "").startswith(("not finished within", "not started within"))}
    if not late:
        return pages, []
    why = f"not read within the {left:.0f}s left of site_search's {CALL_DEADLINE_S}s; fetch it on its own"
    return ([p.model_copy(update={"error": why}) if id(p) in late else p for p in pages],
            [f"{len(late)} of the {len(urls)} pages were not read in time (see their error)"])


def _text_arg(value):
    """a text argument as a str: None as "", a list of strings as its parts
    joined (a model that sent ["a", "b"]), anything else as its str()."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, (list, tuple)):
        return " ".join(_text_arg(v) for v in value)
    return str(value)


def _count(value, default, lo, hi):
    """an integer argument within [lo, hi], `default` for none (or 0 where
    0 is no count); ValueError for what is no number (inf as well)."""
    if value is None or value == "" or value is False:
        return default
    try:
        n = int(value)
    except (TypeError, ValueError, OverflowError):
        try:
            n = int(float(value))
        except (TypeError, ValueError, OverflowError):
            raise ValueError(f"{value!r} is no number") from None
    return max(lo, min(n or default, hi))


def _flag(value):
    """a boolean argument: true, 1, "true", "yes"; "false" and "0" are false."""
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    return bool(value)




def _cached_reply(raw):
    """the reply kept in the cache, None when there is none, it is past its
    own ttl (a degraded answer is kept DEGRADED_TTL_S) or of another shape."""
    if not isinstance(raw, dict) or not isinstance(raw.get("reply"), dict):
        return None
    try:
        if time.time() - float(raw.get("stored")) > float(raw.get("ttl")):
            return None
        return SiteSearchReply.model_validate(raw["reply"]).model_copy(update={"cached": True})
    except (TypeError, ValueError):
        return None


async def site_search(rt, site, query, lang=None, max_results=20, read=0, focus=None, fresh=False, method=None):
    """search inside one website with its own search, as a SiteSearchReply.
    `site` a domain or url (a path picks a section: a docs version, a forum
    below a portal); `method` forces one way (FAMILIES: "web" for the web
    engines alone); `read=N` also reads the top N results (`focus` their
    passages, "auto" the query's words); `fresh` skips the caches and finds
    the method again. answers within CALL_DEADLINE_S, the pages included.
    never raises: every failure is in `error` and `tried`."""
    loop = asyncio.get_running_loop()
    end = loop.time() + CALL_DEADLINE_S
    notes = []
    query = " ".join(CONTROL_CHARS.sub(" ", _text_arg(query)).split())
    if len(query) > QUERY_MAX_CHARS:
        head = query[:QUERY_MAX_CHARS + 1]
        cut = head.rsplit(" ", 1)[0] if " " in head else query[:QUERY_MAX_CHARS]
        notes.append(f"the query was cut to its first {len(cut)} of {len(query)} characters: a site search takes keywords")
        query = cut
    site = _text_arg(site)
    try:
        t = target(site)
    except ValueError as e:
        return SiteSearchReply(site=site[:300], query=query, error=f"not searched: {e}", notes=notes)
    if not query:
        return SiteSearchReply(site=t.home, query=query, error="empty query: nothing was searched", notes=notes)
    family = _text_arg(method).strip().lower() or "auto"
    if family not in FAMILIES:
        return SiteSearchReply(site=t.home, query=query, notes=notes,
                               error=f"not searched: method={method!r} is none of {', '.join(FAMILIES)}")
    try:
        n = _count(max_results, 20, 1, MAX_RESULTS)
        read = _count(read, 0, 0, READ_MAX)
    except ValueError as e:
        return SiteSearchReply(site=t.home, query=query, notes=notes,
                               error=f"not searched: max_results and read are numbers ({e})")
    given = _text_arg(lang).strip().lower().replace("_", "-").split("-")[0]
    if given and not re.fullmatch(r"[a-z]{2,3}", given):
        notes.append(f"lang={_text_arg(lang)[:20]!r} is no iso 639-1 code: the site's language was guessed instead")
        given = ""
    lang = given or fetch_mod.guess_lang(t.home) or "en"
    fresh = _flag(fresh)
    focus = _text_arg(focus).strip() or None
    try:
        async with asyncio.timeout(min(VET_S, CALL_DEADLINE_S)):
            await net.vet_url(t.home)
    except net.UnsafeUrl as e:
        return SiteSearchReply(site=t.home, query=query, error=f"refused: {e}", notes=notes)
    except TimeoutError:
        return SiteSearchReply(site=t.home, query=query, notes=notes,
                               error=f"not searched: {t.host} did not resolve within {VET_S}s; worth a retry later")
    except RequestException as e:
        # vet_url raises curl_cffi's DNSError, an OSError, for a name that
        # does not resolve: it read as "no usable host name" (2026-11-24)
        return SiteSearchReply(site=t.home, query=query, notes=notes,
                               error=f"not searched: {t.host} does not resolve here ({net.describe(e)})")
    except (UnicodeError, ValueError, OSError) as e:
        # a host name dns cannot even look up (an empty or overlong label)
        return SiteSearchReply(site=t.home, query=query, notes=notes,
                               error=f"not searched: {t.host} is no usable host name ({e})")
    key = f"sitesearch|v{DOC_VERSION}|{t.key}|{t.home}|{lang}|{n}|{family}|{query}"
    reply = None if fresh else _cached_reply(await _cache_get(rt, key, RESULT_TTL_S))
    if reply is None:
        run = _Run(rt, t, query, lang, n, fresh, end, read)
        run.notes += notes
        try:
            async with asyncio.timeout_at(end):
                reply = await _search(run, family)
        except TimeoutError:
            reply = _reply(run, error=f"timed out after {CALL_DEADLINE_S}s (see tried for what was done); worth one "
                                      f"retry, or method='web' for the web engines alone")
        except Exception as e:  # the reply names the failure; the log keeps the traceback
            log.exception("site_search: %s %r", t.home, query)
            reply = _reply(run, error=f"internal {type(e).__name__}: {e} (a weltsuche bug; the traceback is in weltsuche.log "
                                      f"in the data folder)")
        if reply.results and not reply.error:
            # the web engines standing in for a site search that failed for
            # a reason that may pass: kept briefly, so the site is asked again
            degraded = reply.how.startswith("site: fallback (web engines;") and run.passing and not run.answered
            if degraded:
                reply = reply.model_copy(update={"notes": [*reply.notes, (
                    f"the site's own search failed for a reason that may pass (see tried); this answer of the web "
                    f"engines is kept {DEGRADED_TTL_S // 60} min only, then the site is asked again")]})
            await _cache_put(rt, key, {"stored": time.time(), "ttl": DEGRADED_TTL_S if degraded else RESULT_TTL_S,
                                       "reply": reply.model_dump(exclude={"pages"})})
    if read and reply.results:
        try:
            pages, page_notes = await _pages(rt, reply, read, focus, lang, end)
            reply = reply.model_copy(update={"pages": pages, "notes": [*reply.notes, *page_notes]})
        except Exception as e:  # noqa: BLE001 - the results stand without the pages; logged
            log.exception("site_search: reading the results of %s", t.home)
            reply = reply.model_copy(update={"notes": [*reply.notes, f"reading the results failed: internal {type(e).__name__}: {e}"]})
    return reply
