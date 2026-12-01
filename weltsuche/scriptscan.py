"""the script scan (docs/landscape.md gap 12): the api endpoints and public
search keys a page and its own scripts name, read from their text without
running them, as jsluice (bishopfox, mit) reads them from a parse tree.

what a text names: a quoted path with a segment of an api's own (/api/,
/graphql, /v1/), the url a call is given (fetch(), xhr's open(), axios,
jquery, a client object's get and post) with the method its code shows,
and the configs of algolia, typesense and meilisearch, whose search keys
are public by design (they ship to every visitor's browser, read-only).
every pattern takes a bounded number of characters wherever it is tried,
so a minified bundle of SCRIPT_MAX_BYTES is read in linear time (timed in
tests/test_inspect.py).

`scan` reads a page as the browser rendered it, or as fetch reads it (no
browser) when it was not, and up to SCRIPTS_MAX of its own scripts
(own_script: its site, its name under another suffix, the cdns of
SCRIPT_CDNS); a bound that cut is named in its notes. inspect_tool turns
what it found into its reply, the keys withheld; sitesearch's algolia
discovery reads its config through algolia_config and picks its scripts with
script_urls.
"""

import asyncio
import logging
import re
from collections import Counter
from dataclasses import dataclass, field
from urllib.parse import quote, urljoin, urlsplit, urlunsplit

from curl_cffi.requests.exceptions import RequestException
from selectolax.parser import HTMLParser

from . import browser, net
from . import fetch as fetch_mod
from . import request as request_mod
from . import search as search_mod
from .jsonshape import clip
from .text import decode_html

log = logging.getLogger("weltsuche.scriptscan")

# the scripts a scan reads at most, each up to SCRIPT_MAX_BYTES (a bigger
# one is left out and named), and the page up to PAGE_MAX_CHARS
SCRIPTS_MAX = 8
SCRIPT_MAX_BYTES = 3_000_000
PAGE_MAX_CHARS = 3_000_000
# the pause between two scripts of one host: a browser asks for a page's
# scripts at once, right after the page, which waits its turn as any page
# fetch does (ENGINE_GAP_S)
SCRIPT_GAP_S = 0.5
# a script is not asked for with less than this left of the scan's time
SCRIPT_MIN_S = 2.0
# the matches of each pattern looked at in one text (3 mb of real bundles
# held 2,421 quoted paths, measured 2026-11-29), the endpoints and keys kept
CANDIDATES_MAX = 10_000
FINDS_MAX = 300
KEYS_MAX = 10
# the characters a url literal may run to; of another site's host named in a note
URL_CHARS = 400
HOST_SHOWN_CHARS = 80
# python's re holds the gil for a whole search: one over 3 mb of hostile
# script stood the event loop's thread still up to 1.0 s from the scan's
# (measured 2026-11-30). a search tries SCAN_CHUNK starting places at most,
# reading SCAN_OVERLAP more for a match begun near the end, longer than any
# match of these patterns but a whitespace run or chunk list past it
SCAN_CHUNK = 32_768
SCAN_OVERLAP = 8_192
# what a browser leaves as it is of a url's path and query
_SENT_SAFE = "/%:@!$&'()*+,;=~?"
# a site's own name under another suffix counts as the site from this many
# letters on (www.galaxus.de serves its app from static03.galaxus.com,
# seen live 2026-11-29); shorter names (my, app) are too common for that
SIBLING_MIN_CHARS = 4
# hosts outside the page's own site that serve a site's own bundles: a cdn's
# names for one customer and the asset hosts of shop and site builders. the
# libraries' cdns (jsdelivr, unpkg, cdnjs) are left out: their scripts name
# the library's paths, not the site's
SCRIPT_CDNS = ("cloudfront.net", "akamaized.net", "akamaihd.net", "azureedge.net", "azurefd.net", "b-cdn.net",
               "cdn.shopify.com", "website-files.com", "parastorage.com", "squarespace-cdn.com")


# -- the page's scripts -------------------------------------------------------------

# the script urls and next.js component refs a page is looked through for, at
# most: only SCRIPTS_MAX are read, and a page of 50,000 <script src> took 8 s
# to weigh them all (security review 2026-11-29)
SCRIPT_CANDIDATES_MAX = 500

_SCRIPT_GOOD = re.compile(r"docsearch|algolia|search|main|app|layout|theme|index|bundle|site|common|entry|client", re.I)
_SCRIPT_BAD = re.compile(r"webpack|framework|polyfill|runtime|vendor|analytics|gtag|gtm|jquery|cookie|consent|ads|"
                         r"tracking|sentry|hotjar|recaptcha|chunk-vendors|react-dom", re.I)
# a library's name or folder, last for inspect's scan only: pymeilisearch's
# docs page had its 1.7 mb icon font script (_static/vendor/fontawesome/...
# /all.min.js) read before its own code (seen live 2026-11-29), while the
# algolia discovery reads only its first 3 and a theme's own code in a lib
# folder (or prismic's search widget) dropped out of them (review 2026-11-29)
_LIBRARY_NAME = re.compile(r"fontawesome|font-awesome|clipboard|lodash|moment|prism|mathjax|katex", re.I)
_LIBRARY_PATH = re.compile(r"/(?:vendors?|libs?|node_modules|third[_-]?party)/", re.I)

# a next.js page streams its client components as I[id,["chunk.js", ...],
# "ExportName"]: the chunks of a component named for search hold its config.
# tailwindcss.com (2026-11-24): 15 chunks with hashed names, the docsearch
# key in one of the four of "SearchProvider"
_RSC_REF = re.compile(r'I\[\d+,\[((?:\\?"[^"\\\]]+\\?",?)*)\],\\?"([\w$]*)\\?"\]')
_RSC_SEARCH = re.compile(r"search|algolia|docsearch|cmdk|command", re.I)


def _matches(pattern, text):
    """pattern.finditer(text), each search over SCAN_CHUNK starting places;
    a match that reaches near its window's end is matched again at its
    start against the whole text. shortcut: a match whose attempt reads past
    SCAN_OVERLAP characters from a window's last start may be lost; widen
    the overlap if real bundles have one."""
    pos, n = 0, len(text)
    while pos <= n:
        end = min(n, pos + SCAN_CHUNK + SCAN_OVERLAP)
        m = pattern.search(text, pos, end)
        if end < n:
            if m is None or m.start() >= pos + SCAN_CHUNK:
                pos += SCAN_CHUNK
                continue
            if m.end() > end - 64:  # a lookahead, a word boundary or $ there read the window's end
                start = m.start()
                m = pattern.match(text, start)
                if m is None:
                    pos = start + 1
                    continue
        elif m is None:
            return
        yield m
        pos = m.end() if m.end() > m.start() else m.end() + 1


def _first_match(pattern, text):
    return next(_matches(pattern, text), None)


def _joined(page_url, ref):
    """`ref` as an absolute url, or "" for one urljoin cannot read: a src of
    "http://[x" ended sitesearch's algolia discovery as an internal
    ValueError (2026-11-29)."""
    try:
        return urljoin(page_url, ref.strip())
    except ValueError:
        return ""


def script_urls(html, page_url, own, libraries=False):
    """the page's scripts and preloaded modules that `own(url)` takes, the
    likeliest home of a config or an api client first: the chunks of a
    client component named for search, then by file name (search, main,
    app, layout; not the framework; with `libraries`, not a library's name
    or folder either). SCRIPT_CANDIDATES_MAX of each kind are looked at."""
    return _candidates(html, page_url, own, libraries)[0]


def _candidates(html, page_url, own, libraries):
    """(script_urls' list, whether SCRIPT_CANDIDATES_MAX cut it)."""
    tree = HTMLParser(html)
    found, named = [], []
    nodes = tree.css("script[src], link[rel=modulepreload][href], link[rel=preload][as=script][href]")
    cut = len(nodes) > SCRIPT_CANDIDATES_MAX
    for node in nodes[:SCRIPT_CANDIDATES_MAX]:
        url = _joined(page_url, node.attributes.get("src") or node.attributes.get("href") or "")
        if url.startswith(("http://", "https://")) and own(url):
            found.append(url)
    for i, m in enumerate(_matches(_RSC_REF, html)):
        if i >= SCRIPT_CANDIDATES_MAX or len(named) >= SCRIPT_CANDIDATES_MAX:
            cut = True
            break
        if _RSC_SEARCH.search(m.group(2)):
            chunks = re.findall(r'\\?"([^"\\]+)\\?"', m.group(1))
            # the component's own chunk comes last, the shared ones first
            named += [_joined(page_url, c) for c in reversed(chunks)]
    named = [u for u in dict.fromkeys(named) if u.startswith(("http://", "https://")) and own(u)]

    def rank(u):
        path = urlsplit(u).path
        name = path.rsplit("/", 1)[-1]
        bad = _SCRIPT_BAD.search(name) or (libraries and (_LIBRARY_NAME.search(name) or _LIBRARY_PATH.search(path)))
        return -(2 * bool(_SCRIPT_GOOD.search(name)) - 3 * bool(bad))

    ranked = list(dict.fromkeys([*named, *sorted(dict.fromkeys(found), key=rank)]))
    return ranked[:SCRIPT_CANDIDATES_MAX], cut or len(ranked) > SCRIPT_CANDIDATES_MAX


def _own(url, page_site):
    """own_script, the page's site given (it costs a public suffix lookup)."""
    try:
        host = (urlsplit(url).hostname or "").lower()
    except ValueError:
        return False
    if not host:
        return False
    site = browser.site_of(url)
    if site == page_site:
        return True
    name = page_site.split(".")[0]
    if len(name) >= SIBLING_MIN_CHARS and site.split(".")[0] == name:
        return True
    return any(host == cdn or host.endswith("." + cdn) for cdn in SCRIPT_CDNS)


def own_script(url, page_url):
    """whether the script at `url` is the page's own: on its registrable
    domain, on its name under another suffix (SIBLING_MIN_CHARS), or on a
    cdn of SCRIPT_CDNS; never another host the page names."""
    return _own(url, browser.site_of(page_url))


def own_scripts(html, page_url):
    """(the page's own scripts, the likeliest home of an api client first;
    the hosts of the other sites' scripts it names; whether
    SCRIPT_CANDIDATES_MAX cut them), each url weighed once: cpu-bound on a
    page of many scripts, so callers run it in a thread."""
    page_site = browser.site_of(page_url)
    mine, away = [], {}
    urls, cut = _candidates(html, page_url, lambda u: True, True)
    for url in urls:
        if _own(url, page_site):
            mine.append(url)
        else:
            away.setdefault(urlsplit(url).hostname or "", None)
    return mine, list(away), cut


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
    for i, m in enumerate(_matches(_ALG_APP, text)):
        if i >= ALGOLIA_APPS_MAX:
            break
        window = text[max(0, m.start() - 2000): m.end() + 2000]
        key, index = _ALG_KEY.search(window), _ALG_INDEX.search(window)
        if key and index:
            return {"app_id": m.group(1).upper(), "api_key": key.group(1), "index": index.group(1)}
        if not found:
            found = {"app_id": m.group(1).upper()}
    dsn = _first_match(_ALG_DSN, text)
    if dsn and not found:
        found = {"app_id": dsn.group(1).upper()}
    if found:
        # one config on the page: its key and index anywhere
        key, index = _first_match(_ALG_KEY, text), _first_match(_ALG_INDEX, text)
        if key and index:
            found.update(api_key=key.group(1), index=index.group(1))
    return found


# -- typesense and meilisearch ------------------------------------------------------------

# a search key under a key's name, in a config object (apiKey: "...") or an
# assignment (var API_KEY = "..."), a json string's quotes escaped or not; the
# name starts there or after a search service's (typesenseApiKey), never
# inside another name: mapsApiKey beside a typesense config was taken for its
# key (security review 2026-11-29). search_keys checks the character before it
_KEY = re.compile(r"(?:typesense|meili(?:search)?|search)?[_-]?"
                  r"(?:api[_-]?key|search[_-]?(?:only[_-]?)?(?:api[_-]?)?key)" + _Q + r"?\s*[:=]\s*" + _Q
                  + r"([A-Za-z0-9_-]{16,128})" + _Q, re.I)
# around a key: a typesense node's host, port and protocol, its collection
# and the fields its search names (typesense-docsearch, the instantsearch
# adapter); a meilisearch host and index (docs-searchbar.js, instant-
# meilisearch, meilisearch-docsearch)
_TS_HOST = re.compile(r"\bhost" + _Q + r"?\s*:\s*" + _Q + r"([a-z0-9][a-z0-9.-]{1,252})" + _Q, re.I)
_TS_PORT = re.compile(r"\bport" + _Q + r"?\s*:\s*(?:" + _Q + r")?(\d{2,5})\b", re.I)
_TS_PROTOCOL = re.compile(r"\bprotocol" + _Q + r"?\s*:\s*" + _Q + r"(https?)" + _Q, re.I)
_TS_COLLECTION = re.compile(r"\b(?:typesenseCollectionName|collection(?:Name)?)" + _Q + r"?\s*:\s*" + _Q
                            + r"([\w.:-]{1,120})" + _Q)
_TS_QUERY_BY = re.compile(r"\bquery_by" + _Q + r"?\s*:\s*" + _Q + r"([\w.,-]{1,400})" + _Q)
_MS_HOST = re.compile(r"\b(?:host(?:[_-]?url)?|meili(?:search)?[_-]?(?:host|url))" + _Q + r"?\s*[:=]\s*" + _Q
                      + r"(https?://[^\s\"'`<>\\]{3,300})" + _Q, re.I)
_MS_INDEX = re.compile(r"\bindex(?:[_-]?(?:uid|name))?" + _Q + r"?\s*[:=]\s*" + _Q + r"([\w.:-]{1,120})" + _Q, re.I)
_MS_INSTANT = re.compile(r"""instantMeiliSearch\(\s*(["'`])(https?://[^\s"'`<>\\]{3,300})\1\s*,\s*(["'`])"""
                         r"""([A-Za-z0-9_-]{16,128})\3""")
KEY_WINDOW = 2000
# the words a window must hold, lowercased, for its key to be typesense's
# (the first) or meilisearch's (the rest: docs-searchbar.js names its
# options so); and their spellings, one of which a text holds to be read
# for such keys at all
_KEY_WORDS = ("typesense", "meili", "docssearchbar", "indexuid")
_KEY_SPELLINGS = ("typesense", "Typesense", "TYPESENSE", "meili", "Meili", "MEILI", "docsSearchBar", "indexUid")


@dataclass
class Key:
    """a public search key a text carries: `kind` algolia, typesense or
    meilisearch, `key` the key itself (withheld from every reply), `app_id`
    algolia's, `host` typesense's or meilisearch's (scheme://host[:port]),
    `index` an algolia index, typesense collection or meilisearch index,
    `query_by` the fields a typesense search names."""
    kind: str
    key: str = ""
    app_id: str = ""
    host: str = ""
    index: str = ""
    query_by: str = ""


def _first(pattern, window):
    m = pattern.search(window)
    return m.group(1) if m else ""


def _nearest(pattern, window, at, lo=0, hi=None, ok=lambda value: True):
    """(the value of `pattern` nearest `at` in window[lo:hi], how far off it
    is, where it stands), or ("", 0, at)."""
    found = ((abs(m.start() - at), m.group(1), m.start())
             for m in pattern.finditer(window, lo, len(window) if hi is None else hi) if ok(m.group(1)))
    best = min(found, default=None)
    return (best[1], best[0], best[2]) if best else ("", 0, at)


def _object_of(window, at):
    """(start, end) in `window` of the innermost {...} the key at `at` sits
    in, or None for a key at a script's top (var API_KEY = "..."). a key is
    its config's host's only when both sit in one object: a maps key beside
    a typesense config was nearer its host than the config's own key
    (second security review 2026-11-29)."""
    depth = 0
    for start in range(at - 1, -1, -1):
        if window[start] == "}":
            depth += 1
        elif window[start] == "{":
            if not depth:
                break
            depth -= 1
    else:
        return None
    depth = 0
    for end in range(at, len(window)):
        if window[end] == "{":
            depth += 1
        elif window[end] == "}":
            if not depth:
                return start, end + 1
            depth -= 1
    return start, len(window)


def _host_of(pattern, window, at, ok=lambda value: True):
    """(the host value of `pattern` for the key at `at`, how far, where): the
    nearest in the key's own object, else at a script's top the nearest in
    the window."""
    lo, hi = _object_of(window, at) or (0, len(window))
    return _nearest(pattern, window, at, lo, hi, ok)


def _typesense(window, key, at):
    """(the typesense Key of the key at `at` in `window`, how far its host is), or None.
    its protocol, port, collection and fields are the ones nearest its host: a
    dev config before the prod one gave the prod key the dev's port (second
    security review 2026-11-29)."""
    host, far, where = _host_of(_TS_HOST, window, at, lambda h: "." in h)
    if not host:
        return None
    scheme = (_nearest(_TS_PROTOCOL, window, where)[0] or "https").lower()
    port = _nearest(_TS_PORT, window, where)[0]
    base = f"{scheme}://{host.lower()}" + (f":{port}" if port and port != {"https": "443", "http": "80"}[scheme] else "")
    return Key("typesense", key, host=base, index=_nearest(_TS_COLLECTION, window, where)[0],
               query_by=_nearest(_TS_QUERY_BY, window, where)[0]), far


def _meilisearch(window, key, at):
    """(the meilisearch Key of the key at `at` in `window`, how far its host is), or None."""
    host, far, where = _host_of(_MS_HOST, window, at)
    if not host:
        return None
    return Key("meilisearch", key, host=host.rstrip("/"), index=_nearest(_MS_INDEX, window, where)[0]), far


# a key at a script's top that is a member of another object (maps.apiKey =
# "...") is that object's, unless the object is a search service's or the
# page's own
_MEMBER = re.compile(r"([A-Za-z_$][\w$]*)\s*\.\s*$")
_OWN_MEMBERS = frozenset(("typesense", "meili", "meilisearch", "search", "window", "self", "globalthis", "this",
                          "config"))


def _member_of_another(text, at):
    m = _MEMBER.search(text, max(0, at - 40), at)
    return m is not None and m.group(1).lower() not in _OWN_MEMBERS


def search_keys(text, cuts=None):
    """the search keys `text` carries (Key), at most KEYS_MAX: algolia's
    config (algolia_config), then each key named in a window that names
    typesense or meilisearch, looked for around its key only (ALGOLIA_APPS_MAX
    windows of KEY_WINDOW characters either side), paired with the host of
    its own object; of two keys of one host the nearer one. `cuts` (a set)
    gets the name of each bound that cut."""
    cuts = set() if cuts is None else cuts
    keys = []
    cfg = algolia_config(text)
    if cfg.get("app_id"):
        keys.append(Key("algolia", cfg.get("api_key", ""), app_id=cfg["app_id"], index=cfg.get("index", "")))
    seen = {k.key for k in keys if k.key}
    # a text that names neither is not read for their keys: the key pattern
    # took 180 to 430 ms on 3 mb of minified script, the spellings 1 to 7
    # and the text lowered 50 (measured 2026-11-29)
    named = any(word in text for word in _KEY_SPELLINGS)
    paired = {}
    for i, m in enumerate(_matches(_KEY, text) if named else ()):
        if i >= ALGOLIA_APPS_MAX or len(keys) + len(paired) >= KEYS_MAX:
            cuts.add("ALGOLIA_APPS_MAX" if i >= ALGOLIA_APPS_MAX else "KEYS_MAX")
            break
        if m.group(1) in seen or (m.start() and (text[m.start() - 1].isalnum() or text[m.start() - 1] in "_$")):
            continue
        start = max(0, m.start() - KEY_WINDOW)
        window, at = text[start: m.end() + KEY_WINDOW], m.start() - start
        if _object_of(window, at) is None and _member_of_another(text, m.start()):
            continue
        near = window.lower()
        if "typesense" in near:
            got = _typesense(window, m.group(1), at)
        elif any(word in near for word in _KEY_WORDS[1:]):
            got = _meilisearch(window, m.group(1), at)
        else:
            continue  # a key of something else (a map's, an analytics service's): no search key known here
        if got is None:
            continue
        ident = (got[0].kind, got[0].host)
        if ident not in paired or got[1] < paired[ident][1]:
            paired[ident] = got
            seen.add(got[0].key)
    keys += [key for key, _ in paired.values()]
    for i, m in enumerate(_matches(_MS_INSTANT, text) if "instantMeiliSearch(" in text else ()):
        if i >= ALGOLIA_APPS_MAX or len(keys) >= KEYS_MAX:
            cuts.add("ALGOLIA_APPS_MAX" if i >= ALGOLIA_APPS_MAX else "KEYS_MAX")
            break
        if m.group(4) not in seen:
            window = text[m.end(): m.end() + KEY_WINDOW]
            keys.append(Key("meilisearch", m.group(4), host=m.group(2).rstrip("/"), index=_first(_MS_INDEX, window)))
            seen.add(m.group(4))
    return keys


# -- endpoints -------------------------------------------------------------------------------

# a url literal: a root-relative, relative (./ ../) or absolute path, a
# template literal's ${...} kept (a leading one is a base url), a quote of
# its own kind closing it. URL_CHARS bounds what each place a quote stands
# costs, so a bundle is read in linear time. no control character: none is
# in a url a page loads, and json writes each as six (60 such urls made a
# reply of 262,244 characters, second security review 2026-11-29)
_URL = r"""(?:\$\{[^{}\s"'`]{1,80}\})?(?:(?:https?:)?//|\.{0,2}/)[^\s"'`<>\\^\x00-\x1f\x7f]{0,%d}""" % URL_CHARS
_QUOTED = re.compile(r"""(["'`])(%s)\1""" % _URL)
_VERBS = "GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS"
# fetch(url), axios(url) and axios.get(url), jquery's $.get(url) and
# $.ajax(url): the name says the method where it is one. no lookbehind for
# the name's start (endpoints checks it): one in front made the pattern try
# every character of a bundle, 282 ms on 3 mb against 114 (measured 2026-11-29)
_CALL = re.compile(r"""(fetch|axios(?:\.(?:get|post|put|patch|delete|head|request))?|"""
                   r"""(?:\$|jQuery)\.(?:get|post|getJSON|ajax))\(\s*(["'`])(%s)\2""" % _URL)
# $.ajax({url: ...}), axios({url: ...}): the url among the first keys
_OBJECT_CALL = re.compile(r"""(axios(?:\.request)?|(?:\$|jQuery)\.ajax)\(\s*\{[^{}]{0,200}?\burl\s*:\s*"""
                          r"""(["'`])(%s)\2""" % _URL)
# a client object's get or post (an axios instance's api.get("/products"))
_CLIENT = re.compile(r"""\.(get|post|put|patch|delete)\(\s*(["'`])(%s)\2""" % _URL)
# xhr's open("GET", url)
_OPEN = re.compile(r"""\.open\(\s*(["'])(%s)\1\s*,\s*(["'`])(%s)\3""" % (_VERBS, _URL), re.I)
# the method in a call's options, looked for in the METHOD_WINDOW characters after its url
_METHOD = re.compile(r"""\b(?:method|type)\s*:\s*(["'`])(%s)\1""" % _VERBS, re.I)
METHOD_WINDOW = 200
# what follows a literal that the code adds to at run time: "/api/users/" + id
_MORE = re.compile(r"""\s{0,3}(?:\+|\.concat\()""")
# a path segment of an api's own; a docs page's (a docs word, a version, a
# variable before it); a host of an api's own; a file no api answers with
_API_SEGMENT = re.compile(r"api|apis|graphql|gql|rest|ajax|wp-json|rpc|jsonrpc|v\d{1,2}", re.I)
_DOCS_SEGMENT = re.compile(r"docs?|documentation|reference|guides?|learn|manual|help|blog|wiki|tutorials?|"
                           r"\d+(?:\.\d+)+|\$\{.*\}|\{.*\}|:\w+", re.I)
_API_HOST = re.compile(r"(?:api|apis|graphql|gql)[.-]", re.I)
# an api's prefix alone (/api, /v1/) names no endpoint; a graphql one does
_PREFIX_ONLY = re.compile(r"/(?:api|apis|rest|ajax|rpc|v\d{1,2})/?", re.I)
# a link's target, read in the characters before a quoted path: a site's
# navigation (vitepress' "link":"/cloud-management-api/v1/", an href), no
# api; and an object's key ({"/cloud-management-api/v1/": [...]}, a
# sidebar's), told from a ternary's "a" in x?"a":"b" by the { or , before it
_LINK = re.compile(r"""\b(?:href|link|to|as|activeMatch|permalink|src)["']?\s*[:=]\s*$""")
LINK_LOOKBACK = 24
_KEY_START = re.compile(r"[{,]\s{0,3}$")
_COLON = re.compile(r"\s{0,3}:")
_ASSET = re.compile(r"\.(?:m?js|cjs|css|map|png|jpe?g|gif|svg|webp|avif|ico|bmp|woff2?|ttf|otf|eot|mp[34]|webm|ogg|"
                    r"wav|wasm)$", re.I)
_PAGE_FILE = re.compile(r"\.(?:html?|md|txt|pdf|zip)$", re.I)
_SCRIPT_TYPE = re.compile(r"javascript|ecmascript|text/plain|octet-stream|json", re.I)


@dataclass
class Find:
    """an endpoint a text names: `url` as written (${...} kept), `method`
    where the code shows it, `how` the code around it, `strength` 2 for a
    call's url, 1 for a path that starts with the api's own segment or is
    on an api's host, 0 for one with such a segment further in, `more` when
    the code adds to the literal at run time."""
    url: str
    method: str = ""
    how: str = ""
    strength: int = 0
    more: bool = False


def _parts(url):
    """(host, path, query) of a url literal: "{host}" for a base url the
    code names by a variable, "" for a path of the page's own host."""
    host, rest = "", url
    if url.startswith("${"):
        host, rest = "{host}", url[url.index("}") + 1:]
    elif url.startswith(("//", "http://", "https://")):
        host, _, rest = url.split("//", 1)[1].partition("/")
        rest = "/" + rest
        if "${" in host:
            host = "{host}"  # https://jssdk.${domain}/v3
    path, _, query = rest.split("#", 1)[0].partition("?")
    return host, path, query


def _strength(url, call):
    """the strength of `url` as an endpoint (Find), None for none: a static
    asset; for a quoted path also one without an api segment, a docs page,
    a page file or one with an anchor."""
    host, path, _ = _parts(url)
    segments = [s for s in path.split("/") if s and s not in (".", "..")]
    last = segments[-1] if segments else ""
    if _ASSET.search(last):
        return None
    if call:
        return 2
    if "#" in url or _PAGE_FILE.search(last):
        return None
    for i, segment in enumerate(segments):
        if _API_SEGMENT.fullmatch(segment.split(".", 1)[0]):
            if any(_DOCS_SEGMENT.fullmatch(s) for s in segments[:i]):
                return None
            return 1 if i == 0 or _API_HOST.match(host) else 0
    return 1 if _API_HOST.match(host) and host != "{host}" else None


def _first_of(matches, cuts):
    """the first CANDIDATES_MAX of `matches`; one more puts the bound in `cuts`."""
    for i, m in enumerate(matches):
        if i >= CANDIDATES_MAX:
            cuts.add("CANDIDATES_MAX")
            return
        yield m


def endpoints(text, cuts=None):
    """the endpoints `text` names (Find), the strongest first, each url and
    method once, at most FINDS_MAX: the urls calls are given, then quoted
    paths with an api segment. json strings' escapes (\\/ and \\") are read
    through. `cuts` (a set) gets the name of each bound that cut."""
    cuts = set() if cuts is None else cuts
    text = text.replace("\\/", "/").replace('\\"', '"')
    found = {}

    def add(start, url, method, how, end):
        if start in found:
            return
        strength = _strength(url, how != "a quoted path")
        if strength is not None:
            found[start] = Find(url, method.upper(), how, strength, bool(_MORE.match(text, end)))

    def named(m):
        """whether the call's name starts where the match does: refetch( and
        my_axios( are other functions; window.fetch( is fetch"""
        return not m.start() or not (text[m.start() - 1].isalnum() or text[m.start() - 1] in "_$")

    # each pattern's matches are bounded, not the quoted paths' alone: 3 mb of distinct a.get("/<hex>")
    # took 2.6 s of cpu and held 211,869 finds (security review 2026-11-29)
    for m in _first_of(_matches(_OPEN, text), cuts):
        add(m.start(4), m.group(4), m.group(2), "xhr open(", m.end())
    for m in filter(named, _first_of(_matches(_CALL, text), cuts)):
        name = m.group(1)
        verb = name.rpartition(".")[2].lower()
        method = {"get": "GET", "getjson": "GET", "post": "POST", "put": "PUT", "patch": "PATCH", "delete": "DELETE",
                  "head": "HEAD"}.get(verb, "")
        if not method and text[m.end():m.end() + 3].lstrip()[:1] == ")":
            method = "GET"  # fetch("/x") and the like: closed at the url, the default method
        elif not method:
            # the method in the options, up to the next call of that name:
            # fetch("/a").then(() => fetch("/b", {method: "POST"})) posts "/b" only
            stop = text.find(name + "(", m.end(), m.end() + METHOD_WINDOW)
            given = _METHOD.search(text, m.end(), stop if stop != -1 else m.end() + METHOD_WINDOW)
            method = given.group(2) if given else ""
        add(m.start(3), m.group(3), method, f"{name}(", m.end())
    # the pattern took 190 ms on 3 mb of minified script without either name, so the names are looked for first
    # (measured 2026-11-29)
    objects = _matches(_OBJECT_CALL, text) if "axios" in text or ".ajax(" in text else ()
    for m in filter(named, _first_of(objects, cuts)):
        given = _METHOD.search(text, m.start(), m.end() + METHOD_WINDOW)
        add(m.start(3), m.group(3), given.group(2) if given else "GET", f"{m.group(1)}({{url:", m.end())
    for m in _first_of(_matches(_CLIENT, text), cuts):
        # a method of an object: a name, a call or an index before the dot
        if m.start() and (text[m.start() - 1].isalnum() or text[m.start() - 1] in "_$)]"):
            add(m.start(3), m.group(3), m.group(1), f".{m.group(1)}(", m.end())
    for m in _first_of(_matches(_QUOTED, text), cuts):
        before = max(0, m.start() - LINK_LOOKBACK)
        if _PREFIX_ONLY.fullmatch(m.group(2)) or _LINK.search(text, before, m.start()) or (
                _COLON.match(text, m.end()) and _KEY_START.search(text, before, m.start())):
            continue
        add(m.start(2), m.group(2), "", "a quoted path", m.end())
    out, seen, urls = [], set(), set()
    for start in sorted(found, key=lambda s: (-found[s].strength, s)):
        find = found[start]
        # a url a call was found with is that call's: its quoted copy elsewhere adds nothing
        if (find.url, find.method) in seen or (not find.method and find.url in urls):
            continue
        seen.add((find.url, find.method))
        urls.add(find.url)
        out.append(find)
    if len(out) > FINDS_MAX:
        cuts.add("FINDS_MAX")
    return out[:FINDS_MAX]


def scan_text(text, cuts=None):
    """(endpoints, search keys) of one text: cpu-bound on a big bundle, so
    callers run it in a thread. `cuts` (a set) gets the name of each bound
    that cut."""
    cuts = set() if cuts is None else cuts
    return endpoints(text, cuts), search_keys(text, cuts)


# a part the code adds at run time: a template literal's ${...}, a path
# template's {id}, a router's /:id
_RUNTIME = re.compile(r"\$\{[^{}]*\}|\{[^{}/?&=]{0,60}\}|(?<=/):[A-Za-z_]\w{0,40}")


def resolved(find, page_url):
    """(the find's url made absolute as the page's browser would, each part
    the code adds at run time written {id} and a host it names by a
    variable {host}; whether the whole url is known: no such part), or
    ("", False) for one urljoin cannot read."""
    url = _RUNTIME.sub("{id}", find.url)
    known = url == find.url and not find.more and "${" not in url
    if find.more and url.endswith(("/", "=")):
        url += "{id}"
    if _parts(find.url)[0] == "{host}":
        tail = url[len("{id}"):] if url.startswith("{id}") else "/" + url.split("//", 1)[1].partition("/")[2]
        return "https://{host}" + tail, False
    try:
        return urljoin(page_url, url), known
    except ValueError:
        return "", False


# -- the scan --------------------------------------------------------------------------------

@dataclass
class Read:
    """one text the scan read (`chars` of it), or `error` why not."""
    url: str
    chars: int = 0
    error: str = ""


@dataclass
class Found:
    """what a scan found: `page` the page's own address (where it led),
    `reads` the page and each script asked for, `finds` (url read, Find) and
    `keys` (url read, Key), `notes` what it left out, `error` why the page
    could not be read; `cuts` how many texts each bound cut."""
    page: str = ""
    reads: list = field(default_factory=list)
    finds: list = field(default_factory=list)
    keys: list = field(default_factory=list)
    notes: list = field(default_factory=list)
    error: str = ""
    cuts: Counter = field(default_factory=Counter)


# what each bound leaves out, by the name of its constant; these dropped
# finds without a word (second security review 2026-11-29)
_CUT = {"SCRIPT_CANDIDATES_MAX": "the page names more scripts than were weighed",
        "CANDIDATES_MAX": "a text holds more call sites or quoted paths of one kind than were read",
        "FINDS_MAX": "a text names more endpoints than were kept, the strongest first",
        "KEYS_MAX": "a text holds more key-like values than were looked at once the search keys kept were found",
        "ALGOLIA_APPS_MAX": "a text holds more key-like values than were looked around"}


def _cut_notes(found):
    for cap, texts in found.cuts.items():
        where = "" if texts == 1 else f", in {texts} texts"
        found.notes.append(f"{_CUT[cap]} ({cap} {globals()[cap]:,}{where})")


async def scan(rt, url, budget_s, html=None):
    """the page at `url` read as fetch reads it (directly, no browser), or
    `html`, the page as the browser rendered it at `url`, then up to
    SCRIPTS_MAX of its own scripts (own_script), within `budget_s` seconds:
    what they name, as a Found. never raises: a failure is the Found's error
    or a Read's; a bound that cut is in its notes."""
    found = Found(page=url)
    end = asyncio.get_running_loop().time() + budget_s
    try:
        async with asyncio.timeout(budget_s):
            await _scan(rt, url, end, found, html)
    except TimeoutError:
        found.notes.append(f"the script scan stopped at its {budget_s:.0f}s: what it read by then is here")
    except Exception as e:  # inspect's reply names the scan's fault and goes on with its calls; the log keeps the traceback
        log.exception("scriptscan: %s", net._short(url))
        found.error = net.bug(e)
    _cut_notes(found)
    return found


async def _scan(rt, url, end, found, html):
    loop = asyncio.get_running_loop()
    lang = fetch_mod.guess_lang(url)
    if html is None:
        left = end - loop.time()
        bounded = search_mod.with_limits(rt, FETCH_DEADLINE_S=max(1.0, min(float(rt.config.FETCH_DEADLINE_S), left - 1)),
                                         why="what was left of inspect's script scan")
        page = await fetch_mod.fetch(bounded, url, lang, max_chars=PAGE_MAX_CHARS, raw=True, rescue=False,
                                     route="direct", fresh=True)
        if page.error:
            found.error = f"the page could not be read plainly: {page.error}"
            return
        final, text, cut = (page.via if page.via.startswith(("http://", "https://")) else url), page.text, page.truncated
    else:
        final, text, cut = url, html[:PAGE_MAX_CHARS], len(html) > PAGE_MAX_CHARS
    found.page = final
    found.reads.append(Read(final, len(text)))
    if cut:
        found.notes.append(f"the page was read up to {PAGE_MAX_CHARS:,} characters")
    await _read_text(found, final, text)
    mine, away, more = await asyncio.to_thread(own_scripts, text, final)
    if more:
        found.cuts["SCRIPT_CANDIDATES_MAX"] += 1
    for src in mine[:SCRIPTS_MAX]:
        left = end - loop.time()
        if left < SCRIPT_MIN_S:
            found.reads.append(Read(src, error="not asked for: the scan's time was up"))
            continue
        try:
            body, ctype, error = await _script(rt, src, final, lang, left - 1)
            chars = 0 if error else await _read_script(found, src, body, ctype)
        except Exception as e:  # one script's fault is its own read's error and the scan reads the next; the log keeps the traceback
            log.exception("scriptscan: %s", net._short(src))
            chars, error = 0, net.bug(e)
        found.reads.append(Read(src, chars, error))
    if len(mine) > SCRIPTS_MAX:
        found.notes.append(f"{len(mine) - SCRIPTS_MAX} more of the page's own scripts not read (SCRIPTS_MAX "
                           f"{SCRIPTS_MAX}), the likeliest homes of an api client read first")
    if away:
        found.notes.append(f"{len(away)} other sites' scripts not read (the page's own site and known cdns only): "
                           f"{', '.join(clip(host, HOST_SHOWN_CHARS) for host in away[:6])}"
                           + (" and more" if len(away) > 6 else ""))


def _found_in(found, url, finds, keys, cuts):
    found.finds += [(url, f) for f in finds]
    found.keys += [(url, k) for k in keys]
    found.cuts.update(cuts)


async def _read_text(found, url, text):
    cuts = set()
    finds, keys = await asyncio.to_thread(scan_text, text, cuts)
    _found_in(found, url, finds, keys, cuts)


def _decoded_scan(body, ctype, cuts):
    text = decode_html(body, ctype)
    return len(text), *scan_text(text, cuts)


async def _read_script(found, url, body, ctype):
    """the characters of a script's body, decoded and read in a thread (3 mb
    of bytes no charset names took 0.2 s to decode, measured 2026-11-29),
    its endpoints and keys added to `found`."""
    cuts = set()
    chars, finds, keys = await asyncio.to_thread(_decoded_scan, body, ctype, cuts)
    _found_in(found, url, finds, keys, cuts)
    return chars


def as_sent(url):
    """`url` as a browser writes it into a request and a referer: its host in
    idna, what is no ascii in its path and query percent-encoded as utf-8, no
    fragment. curl_cffi writes header values as latin-1, and a page at
    /wiki/中文 as the referer ended the scan as an internal UnicodeEncodeError
    (security review 2026-11-29)."""
    parts = urlsplit(net.ascii_host(url))
    return urlunsplit((parts.scheme, parts.netloc, quote(parts.path, safe=_SENT_SAFE),
                       quote(parts.query, safe=_SENT_SAFE), ""))


async def _script(rt, src, page_url, lang, left):
    """(the body, its content type, "") of one script, as a browser asks for
    it from the page, or (b"", "", why not)."""
    try:
        page, sent = as_sent(page_url), as_sent(src)
        origin = request_mod._origin_of(page)
        # a browser's default referrer policy: the page's whole address to its
        # own origin, the origin alone to another (strict-origin-when-cross-origin)
        referer = page if request_mod._origin_of(sent) == origin else origin + "/"
        headers = {"Accept": "*/*", "Sec-Fetch-Dest": "script", "Sec-Fetch-Mode": "no-cors",
                   "Sec-Fetch-Site": request_mod._fetch_site(page, sent),
                   # a browser sends neither for a script
                   "Upgrade-Insecure-Requests": None, "Sec-Fetch-User": None}
        async with asyncio.timeout(left):
            resp = await rt.http.request("fetch", "GET", sent, lang=lang, referer=referer, document=False, check=False,
                                         extra_headers=headers, bucket=f"fetch:{urlsplit(sent).hostname or ''}",
                                         gap=SCRIPT_GAP_S, max_bytes=SCRIPT_MAX_BYTES)
    except TimeoutError:
        return b"", "", "not read within the scan's time"
    except net.TooLarge:
        return b"", "", f"more than {SCRIPT_MAX_BYTES:,} bytes (SCRIPT_MAX_BYTES): left out"
    except net.UnsafeUrl as e:
        return b"", "", f"refused: {e}"
    except net.Resting as e:
        return b"", "", str(e)
    except RequestException as e:
        return b"", "", f"network error: {net.describe(e)}"
    if resp.status_code != 200:
        return b"", "", f"http {resp.status_code}"
    ctype = resp.headers.get("content-type") or ""
    kind = ctype.split(";")[0].strip().lower()
    if kind and not _SCRIPT_TYPE.search(kind):
        return b"", "", f"not a script ({kind})"
    return resp.content or b"", ctype, ""
