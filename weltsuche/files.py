"""`find_files`: documents that sit on web servers, found the way a person
digs for them: manuals, datasheets, catalogues, price lists, internal
documents, part-number tables (an injector-to-nozzle mapping, say), in
pdf, xls, doc and the other types a search engine indexes.

how (measured 2026-11-24):
1. dorks, per file type and language: `query filetype:pdf` (google's syntax
   takes several types as (filetype:pdf OR filetype:xls); yandex reads
   `mime:pdf`), open directories as `intitle:"index of" <core> pdf` on
   google's syntax and as `"index of" "parent directory" <core> pdf` on
   bing's index (yahoo ignored the intitle: form and answered the phrase with
   seven open listings), `query pdf` for pages that link to files, `inurl:`,
   `ext:`; with `sites`, a site: on each. every engine gets at most
   FILES_ENGINE_BUDGET of them per call (bursts of operator queries draw captchas),
   the most telling first: the main dork of every type and language, then
   the directory searches, ...; what the budget left out is named. an engine
   that rests keeps its dork (the engine wrapper's fallbacks may answer it)
   and the next engine that is up takes its place.
2. the hits: a url whose path ends in a wanted extension (or a family
   member: xls takes xlsx) is a file; an "Index of /" page is an open
   directory; a viewer's url (viewer.html?file=/a.pdf) gives its file; an
   engine's redirect (brave's /go/, baidu's /link?) is resolved in that
   engine's own session, spaced like its searches (google's opaque /url?q=
   only its engine resolves: a filetype hit keeps it as it came); a download
   link without an extension (download.php?id=5, its title saying pdf) is
   checked by one request that reads the headers only (type, size, file
   name). any other hit is a web page; the best SCAN_PAGES of those are
   opened for their links to files (ti.com's /lit/pdf/SLOA277 and
   "pdf"-named links checked).
3. the directories: every open listing found that names the query (or that
   google's syntax found, which asks every word) is walked (crawl:
   DIR_DEPTH levels, DIR_PAGES pages, DIR_CRAWL_MAX listings) for files of
   the wanted types, with the size and date it shows. for a file found at
   https://host/a/b/c.pdf, https://host/a/b/ is asked once whether it lists
   itself (an s3 or gcs bucket: its ?prefix= listing) and walked when it
   does: the documents next to a found one are often the ones nobody linked
   (w-124.info held 152 w124 pdfs next to one brave had found). a walked
   directory's files are kept when they name the query, or two of the
   telling words of the files the engines found there (any language: an
   arabic query, english file names); when their names say nothing
   (00000634.pdf) the OPAQUE_PER_DIR listed nearest a found file are kept;
   the rest is counted in the directory's notes.
4. the files are merged (one file however its url is spelled, every way it
   was found in `found_by`), ranked by the query's words and codes in the
   file name, the url and the title, by how many engines and dorks found it
   and its rank there; with read>0 the best readable ones (pdf, text) are
   read with focus, as fetch reads them.

nothing is dropped unsaid: a cap names what it cut, every engine that did
not answer says why in `queries_run`, a closed directory says so. key,
credential, config, log and database-dump types are refused, and no preset
looks for them. the whole call, the reads included, ends within
FILES_DEADLINE_S (115 s). the discovery is cached CACHE_TTL_S (6 hours) when
it found files, every phase finished, every engine asked answered and no
step failed for a reason that may pass (a 429, a network error, a walk cut
by its deadline); `fresh` skips it. never raises.
"""

import asyncio
import json
import logging
import re
from dataclasses import dataclass, field
from urllib.parse import parse_qs, quote, unquote, urljoin, urlsplit

from curl_cffi.requests.exceptions import RequestException
from pydantic import BaseModel, Field
from selectolax.parser import HTMLParser

from . import crawl as crawl_mod
from . import engines as engines_mod
from . import fetch as fetch_mod
from . import formats
from . import net
from . import search as search_mod
from .engines.common import query_tokens
from .models import FetchReply, reply_json

log = logging.getLogger("weltsuche.files")

# 2: languages are tags with their region (zh-tw), the notes on the
# arguments of one call are not kept, files off the asked sites are left out
DOC_VERSION = 2
CACHE_TTL_S = 6 * 3600
MAX_TYPES = 4
MAX_LANGS = 3
MAX_SITES = 5
MAX_RESULTS = 100
READ_MAX = 10
# a query longer than this is cut, said in the notes: every dork of the
# plan carries it, and google reads only the first 32 words of a query
MAX_QUERY_CHARS = 300
# merged hits asked of one search: every engine's PER_ENGINE_RESULTS kept
SEARCH_RESULTS = 80
# with read>0, the reads get the last READ_RESERVE_S of it
READ_RESERVE_S = 25
# the searches end at most this long after search() has bounded each of
# their engines (SEARCH_ENGINE_DEADLINE_S): a dork whose slowest engine
# timed out keeps what the others found, where cutting the dork's search
# itself loses all of it
SEARCH_MARGIN_S = 5
# a phase is not begun with less than this left of the deadline
MIN_PHASE_S = 20
# a directory walk or a page scan is not begun with less than this left; it
# ends WALK_MARGIN_S before the deadline, so what it found is kept (a walk
# cancelled at the deadline lost every file it had listed)
MIN_WALK_S = 10
WALK_MARGIN_S = 3
# engine redirects resolved, and download links checked, per call
RESOLVE_MAX = 6
PROBE_MAX = 6
# a probe reads the headers; an html answer up to this much, for the meta
# refresh or script redirect a download page may be
PROBE_BYTES = 65536
# directories asked whether they list themselves, per call and per host:
# SIBLING_FIRST for the engines' best files, the rest for files the checks
# find later (a resolved brave redirect led to sevendiesel.it's open
# archive, 2026-11-24)
SIBLING_MAX = 6
SIBLING_FIRST = 4
SIBLING_PER_HOST = 2
# directory listings walked per call, and how far each
DIR_CRAWL_MAX = 4
DIR_PAGES = 8
DIR_DEPTH = 2
# files of a walked directory whose names say nothing (00000634.pdf) kept
# per directory, those listed nearest a file the engines found first: such
# an archive cannot be judged by its names (sevendiesel.it/archivio_doc/,
# 41 numbered pdfs next to a bosch nozzle catalogue, 2026-11-24)
OPAQUE_PER_DIR = 10
# web-page hits opened for their links to files, by default, and the links
# without an extension checked by their headers per page
SCAN_PAGES = 3
SCAN_PAGES_MAX = 6
SCAN_PROBES = 3
# page text a read=N reply carries, split over the files read (at most 6000 each)
PAGES_BUDGET_CHARS = 40000
# the longest reply as sent (models.reply_json): 40 files came to 15,173
# characters (2026-11-24); with read=10 the passages come on top. kept inline
# by the tool's declared anthropic/maxResultSizeChars (100,000)
REPLY_MAX_CHARS = 90_000
# what a step's failure says when it may pass on its own, in the words of
# fetch (network_error, http_error, its timeout), net.Resting, crawl and
# resolve_redirect: a reply holding one is not cached, which kept the files
# a 429 or a walk cut by time had hidden out of every answer for 6 hours
_PASSING = re.compile(r"worth (?:a|one) retry|retry in \d|busy or failing|network error|timed out|resting\W*\d|"
                      r"not finished|http 429", re.I)

# the engines a language's dorks go to: its own engines first, then the web
# engines that take google-style operators. each gets at most FILES_ENGINE_BUDGET
# dorks per call (skills/weltsuche/operators.md: bursts of filetype: and
# site: queries get startpage and duckduckgo to answer with captchas);
# google (direct) throttles per ip and gets one
WEB_ENGINES = ("startpage", "google", "duckduckgo", "brave", "bing", "yahoo")
OWN_ENGINES = {"ru": ("yandex",), "uk": ("yandex",), "be": ("yandex",), "kk": ("yandex",), "zh": ("baidu", "so360")}
# engines that read google's syntax, where several types go into one dork
# as (filetype:pdf OR filetype:xls)
GOOGLE_SYNTAX = frozenset({"startpage", "google"})

# the dorks and the engines whose syntax takes each (operators.md,
# 2026-10-03). the main dork (filetype:, yandex mime:) goes to every engine
# that takes it; the others to the first engines of their list that still
# have budget, at most that many
MAIN_ENGINES = {"filetype": frozenset({"startpage", "google", "duckduckgo", "brave", "bing", "yahoo", "baidu", "so360"}),
                "mime": frozenset({"yandex"})}
VARIANTS = {
    # open directories, two ways. google's syntax reads intitle:. yahoo
    # ignored intitle:"index of" "datasheet" pdf (seven datasheet portals) and
    # answered "index of" "parent directory" datasheet pdf with seven open
    # listings, bitsavers, nasa and salk among them (2026-11-24): bing's
    # index, and yandex, get the phrase
    "index-of": (("startpage", "baidu", "google", "brave"), 2),
    "index-text": (("yahoo", "duckduckgo", "bing", "yandex", "so360"), 2),
    "pages": (("yahoo", "brave", "bing", "startpage", "duckduckgo"), 2),
    "inurl": (("startpage", "duckduckgo", "google", "baidu"), 2),
    # bing and brave read ext: as the url's extension and filetype: as the
    # detected type; on google the two are one operator
    "ext": (("bing", "brave"), 2),
}

# extensions of one kind of document: asking for one takes the others
FAMILIES = (
    ("xls", "xlsx", "xlsm", "xlsb"), ("doc", "docx", "docm"), ("ppt", "pptx", "pps", "ppsx"),
    ("htm", "html"), ("jpg", "jpeg"), ("tif", "tiff"), ("step", "stp"), ("iges", "igs"), ("djvu", "djv"),
    ("mdb", "accdb"),
)
# types that hold keys, credentials, configuration, logs or database dumps:
# not searched for. with them: other configuration (yml, toml, properties,
# php includes), password stores (kdb, psafe3, keytab), editor and backup
# copies of source and config (swp, old, orig, save), captures and memory
# dumps that carry sessions (pcap, har, dmp, hprof), terraform variables
REFUSED_TYPES = frozenset({"env", "pem", "key", "ppk", "p12", "pfx", "jks", "keystore", "kdbx", "ovpn", "htpasswd",
                           "pgpass", "netrc", "npmrc", "sql", "dump", "bak", "sqlite", "sqlite3", "db", "log", "ini",
                           "cfg", "conf", "cnf", "rdp", "kube", "tfstate",
                           "yml", "yaml", "toml", "properties", "inc", "kdb", "psafe3", "keytab", "swp", "swo", "old",
                           "orig", "save", "backup", "pcap", "pcapng", "har", "dmp", "mdmp", "hprof", "tfvars"})
# what fetch reads (read>0): its documents (pdf, office, epub, csv) and text
READABLE = formats.DOCUMENT_KINDS | {"txt", "htm", "html", "md", "json", "xml"}

MIME = {
    "application/pdf": "pdf", "application/x-pdf": "pdf", "application/acrobat": "pdf",
    "application/vnd.ms-excel": "xls", "application/msexcel": "xls", "application/x-msexcel": "xls",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": "xlsx",
    "application/vnd.ms-excel.sheet.macroenabled.12": "xlsm", "application/vnd.ms-excel.sheet.binary.macroenabled.12": "xlsb",
    "application/msword": "doc", "application/vnd.ms-powerpoint": "ppt",
    # the types fetch reads as office documents, named as fetch names them
    **formats._OFFICE_TYPES,
    # fetch reads a tsv as csv, but a search for tsv files wants its own name
    "text/tab-separated-values": "tsv",
    "text/plain": "txt", "application/rtf": "rtf", "text/rtf": "rtf", "application/zip": "zip",
    "application/x-zip-compressed": "zip", "application/vnd.rar": "rar", "application/x-rar-compressed": "rar",
    "application/x-7z-compressed": "7z", "image/vnd.djvu": "djvu",
    "image/x-djvu": "djvu", "application/vnd.ms-access": "mdb", "application/x-msaccess": "mdb",
    "image/vnd.dwg": "dwg", "application/acad": "dwg", "application/dxf": "dxf", "image/vnd.dxf": "dxf",
    "application/xml": "xml", "text/xml": "xml", "application/json": "json", "text/html": "html",
    "application/vnd.ms-htmlhelp": "chm", "application/x-chm": "chm", "image/tiff": "tif",
}

# engines' own redirect links: host -> path prefix
_REDIRECTS = {"search.brave.com": "/go/", "www.google.com": "/url", "google.com": "/url", "www.baidu.com": "/link",
              "baidu.com": "/link", "r.search.yahoo.com": "/", "duckduckgo.com": "/l/", "www.bing.com": "/ck/",
              "yandex.ru": "/clck", "yandex.com": "/clck", "www.so.com": "/link", "so.com": "/link"}
# the engine session a redirect link resolves in. brave's /go/v1/ links
# answered fetch's session with a 200 page of brave's own, and the engine's
# session with the 302 to the target (2026-11-24); google's /url? links
# need the google engine's opera mini identity and are left to it
_REDIRECT_SESSIONS = {"search.brave.com": "brave", "www.baidu.com": "baidu", "baidu.com": "baidu",
                      "www.so.com": "so360", "so.com": "so360"}

# words of a query that name the kind of document, not its subject: no use
# in the short query a directory search takes
_GENERIC = frozenset("""
table tables list lists chart charts reference cross manual manuals datasheet datasheets data sheet catalog
catalogue catalogs document documents file files pdf doc xls guide handbook specification specifications spec specs
service repair workshop parts part number numbers download free the and for with from of in on to a an by or
tabelle tabellen liste handbuch katalog datenblatt anleitung bedienungsanleitung werkstatthandbuch
reparaturanleitung der die das und für mit von zum zur
таблица таблицы список каталог руководство инструкция применяемости применяемость справочник и для на в по
""".split())
# words around a link that say it leads to a document
_DOC_WORDS = ("pdf", "download", "datasheet", "manual", "handbuch", "katalog", "catalog", "datenblatt", "anleitung",
              "скачать", "каталог", "下载", "手册")


# -- the reply ---------------------------------------------------------------------

class FoundFile(BaseModel):
    """one file. `found_by`: every way it was found ("startpage:filetype",
    "listing", "sibling listing", "page link", "checked": its headers were
    read); `source` the listing or page that links to it; `size` and
    `modified` as the listing or the server's headers gave them; `lang` the
    language of the search that found it."""
    url: str
    filetype: str
    title: str = ""
    snippet: str = ""
    size: str = ""
    modified: str = ""
    content_type: str = ""
    found_by: list[str] = Field(default_factory=list)
    source: str = ""
    lang: str = ""


class FoundDirectory(BaseModel):
    """an open directory listing: how it was found ("search": an engine
    listed it; "sibling": the directory of a found file), what make it is,
    how many files of the wanted types it and its subdirectories list, and
    the walk's notes. `crawled` false: not walked (the notes say why)."""
    url: str
    title: str = ""
    kind: str = ""
    found_by: str = ""
    files_listed: int = 0
    pages_read: int = 0
    crawled: bool = False
    notes: list[str] = Field(default_factory=list)
    error: str = ""


class FilesReply(BaseModel):
    """`files` best first (`total` before the max_results cap);
    `directories` the open listings; `queries_run` every dork with what each
    engine answered; `pages` the files read (read>0), as fetch replies with
    focus; `notes` what was cut or skipped and why; `error` why there is
    nothing."""
    query: str
    filetypes: list[str] = Field(default_factory=list)
    langs: list[str] = Field(default_factory=list)
    total: int = 0
    files: list[FoundFile] = Field(default_factory=list)
    directories: list[FoundDirectory] = Field(default_factory=list)
    queries_run: list[str] = Field(default_factory=list)
    pages: list[FetchReply] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
    error: str = ""
    cached: bool = False


# -- input --------------------------------------------------------------------------

def family(ext):
    """the extensions that are the same kind of document as `ext`."""
    return next((fam for fam in FAMILIES if ext in fam), (ext,))


def _as_list(value):
    if value is None:
        return []
    if not isinstance(value, (list, tuple, set, frozenset)):
        value = str(value)  # one value of another type (filetypes=7): read as its text
    if isinstance(value, str):
        return [v for v in re.split(r"[,;\s]+", value) if v]
    return [str(v) for v in value if v is not None and str(v).strip()]


_OPERATOR = re.compile(r"(?<!\S)(filetype|ext|site):(\S+)", re.I)


def split_operators(query):
    """(the query without filetype:/ext:/site: tokens, their types, their
    sites): a dork typed into the query is taken as the arguments it names,
    so the variants do not carry it twice."""
    types, sites = [], []

    def take(m):
        (types if m.group(1).lower() in ("filetype", "ext") else sites).append(m.group(2))
        return " "

    rest = _OPERATOR.sub(take, query or "")
    return " ".join(rest.split()), types, sites


def _script_lang(query, default):
    """the language a query's script points to (cyrillic: ru, or uk with
    its own letters; han: zh, ja with kana; hangul: ko; ...), else `default`."""
    counts = {}
    for ch in query:
        o = ord(ch)
        lang = ("uk" if ch in "іїєґІЇЄҐ" else "ru") if 0x400 <= o <= 0x4FF else \
            "ja" if 0x3040 <= o <= 0x30FF else "zh" if 0x4E00 <= o <= 0x9FFF else \
            "ko" if 0xAC00 <= o <= 0xD7AF else "ar" if 0x600 <= o <= 0x6FF else \
            "he" if 0x590 <= o <= 0x5FF else "el" if 0x370 <= o <= 0x3FF else \
            "th" if 0xE00 <= o <= 0xE7F else "hi" if 0x900 <= o <= 0x97F else None
        if lang:
            counts[lang] = counts.get(lang, 0) + 1
    if not counts:
        return default
    if "ja" in counts:
        return "ja"  # kana with han is japanese
    if "uk" in counts and "ru" in counts:
        return "uk"
    return max(counts, key=counts.get)


def lang_tag(config, given):
    """a language as find_files searches in it: its code, with the region
    when one was asked that is not the language's default ("zh-tw", "de-ch";
    "zh-TW" was searched as mainland chinese before, 2026-11-24)."""
    code, region = search_mod.parse_lang(config, given, None)
    return code if region == search_mod.parse_lang(config, code, None)[1] or not region else f"{code}-{region}"


def _code(tag):
    """the language of a lang_tag, without its region."""
    return tag.split("-", 1)[0]


def core_terms(query):
    """the words a directory search takes: a listing shows file names, not
    sentences, so the most specific word when it is a code (a part number,
    a model: 0445110183, STM32F103, W124, DLLA), else the two most specific."""
    toks = [t for t in re.findall(r'"[^"]+"|\S+', query) if ":" not in t and not t.startswith("-")]
    if len(toks) <= 1:
        return " ".join(toks)
    scored = []
    for i, t in enumerate(toks):
        w = t.strip('"')
        s = min(len(w), 12) / 6
        digits = sum(c.isdigit() for c in w)
        code = (digits and any(c.isalpha() for c in w)) or digits >= 4
        if code:
            s += 5
        if len(w) >= 3 and w.isupper():
            s += 3
            code = True
        elif w[:1].isupper():
            s += 1
        if t.startswith('"'):
            s += 2
        if w.lower() in _GENERIC:
            s -= 4
        scored.append((s, i, t, code))
    best = sorted(scored, key=lambda x: (-x[0], x[1]))
    if best[0][3]:
        return best[0][2]
    return " ".join(t for _, _, t, _ in sorted(best[:2], key=lambda x: x[1]))


def _ors(types):
    return types[0] if len(types) == 1 else "(" + " OR ".join(types) + ")"


# -- the dorks ------------------------------------------------------------------------

@dataclass
class Planned:
    """one search the plan runs: a dork text in one language, on engines."""
    text: str
    lang: str
    variant: str
    filetype: str
    engines: list = field(default_factory=list)


def plan(query, types, langs, sites, budget, available, resting=frozenset()):
    """(searches to run, notes on what the budget left out). `available`:
    the engine names this build has; `resting`: those whose breaker is open.
    in this order: the main dork of every type in the first language; the
    main dorks of the further languages on their own engines (yandex,
    baidu); the directory search and the page search of the first language;
    a further language's main dork on startpage for its region; inurl, ext.
    each engine takes what its budget allows, and what it could not take is
    named. a resting engine still gets its dorks (the engine wrapper may
    answer through its fallbacks, the browser among them, and otherwise
    sends nothing), but holds no variant's place: the next engine that is up
    takes the dork too."""
    used = {}
    out = {}
    skipped = []
    core = core_terms(query)
    primary = langs[0]
    no_site = {"baidu"} if sites else set()  # baidu answers site: with a captcha

    def own(lang):
        return OWN_ENGINES.get(_code(lang), ())

    def has_budget(e):
        return used.get(e, 0) < budget.get(e, 1)

    def add(text, lang, variant, ft, chosen):
        for e in chosen:
            used[e] = used.get(e, 0) + 1
        item = out.get((text, lang))
        if item is None:
            item = out[(text, lang)] = Planned(text, lang, variant, ft)
        item.engines.extend(e for e in chosen if e not in item.engines)

    def main(lang, names):
        names = [e for e in names if e in available and e not in no_site]
        google = [e for e in names if e in GOOGLE_SYNTAX and e in MAIN_ENGINES["filetype"]]
        if google:
            # one dork for every type: google reads (filetype:pdf OR filetype:xls)
            chosen = [e for e in google if has_budget(e)]
            if chosen:
                add(f"{query} {_ors([f'filetype:{t}' for t in types])}", lang, "filetype", types[0], chosen)
            if len(chosen) < len(google):
                skipped.append(f"filetype ({lang}) not sent to {', '.join(e for e in google if e not in chosen)}")
        for ft in types:
            for variant, op in (("mime", "mime"), ("filetype", "filetype")):
                eligible = [e for e in names if e in MAIN_ENGINES[variant] and e not in GOOGLE_SYNTAX]
                chosen = [e for e in eligible if has_budget(e)]
                if chosen:
                    add(f"{query} {op}:{ft}", lang, variant, ft, chosen)
                if len(chosen) < len(eligible):
                    skipped.append(f"{variant} {ft} ({lang}) not sent to {', '.join(e for e in eligible if e not in chosen)}")

    def variant(name, text, lang, names):
        order, cap = VARIANTS[name]
        eligible = [e for e in order if e in names and e in available and e not in no_site]
        # the engines a calm moment would take; a resting one among them
        # keeps its dork, and the next engine that is up takes its place
        calm = [e for e in eligible if has_budget(e)][:cap]
        up = [e for e in eligible if has_budget(e) and e not in resting][:cap]
        chosen = [e for e in eligible if e in up or (e in calm and e in resting)]
        if chosen:
            add(text, lang, name, types[0], chosen)
        elif eligible:
            skipped.append(f"{name} ({lang}) not sent: {', '.join(eligible)} out of budget")

    first = [*own(primary), *WEB_ENGINES]
    main(primary, first)
    for lang in langs[1:]:
        main(lang, list(own(lang)))
    if core:
        # a query of operators only has no core: its directory search would
        # ask for every listing of the type (_discover says so)
        variant("index-of", f'intitle:"index of" {core} {_ors(types)}', primary, first)
        variant("index-text", f'"index of" "parent directory" {core} {_ors(types)}', primary, first)
    variant("pages", f"{query} {' '.join(types[:2])}", primary, first)
    for lang in langs[1:]:
        main(lang, ["startpage"])  # google's index, ranked for the further language's region
    variant("inurl", f"inurl:{types[0]} {query}", primary, first)
    variant("ext", f"{query} ext:{types[0]}", primary, first)
    return list(out.values()), skipped


# -- telling hits apart -------------------------------------------------------------------

def valid_url(url):
    """whether `url` is an http(s) url with a host that urllib can take
    apart: one malformed hit (http://[::1/a.pdf) raised ValueError in the
    classification and lost the whole call (2026-11-24)."""
    try:
        p = urlsplit(url)
        return p.scheme in ("http", "https") and bool(p.hostname)
    except ValueError:
        return False


def _redirect(url):
    p = urlsplit(url)
    prefix = _REDIRECTS.get((p.hostname or "").lower())
    return prefix is not None and p.path.startswith(prefix)


_LISTING_TITLE = re.compile(r"(?:^|\W)(?:index of\s*/|directory listing (?:for|of)\b|\[to parent directory\])", re.I)


def classify(url, title, snippet, exts):
    """("file", ext), ("dir", ""), ("redirect", ""), ("maybe", ext) or
    ("page", ""): what a search hit is for a search for `exts`."""
    ext = crawl_mod.ext_of(url)
    if ext in exts:
        return "file", ext
    if _redirect(url):
        return "redirect", ""
    query = unquote(urlsplit(url).query).lower()
    for e in exts:
        if re.search(rf"\.{re.escape(e)}(?:$|[&;#\s])", query):
            return "maybe", e
    t, s = (title or "").lower(), (snippet or "").lower()
    if _LISTING_TITLE.search(t) or ("parent directory" in s and ("last modified" in s or "size" in s or "[dir]" in s)):
        return "dir", ""
    if crawl_mod.fileish(url):
        named = next((e for e in exts if re.search(rf"\b{re.escape(e)}\b", f"{t} {s}")), "")
        if named:
            return "maybe", named
    return "page", ""


def embedded_file(url, exts):
    """a file of a wanted type that a viewer or a download script names in
    its query (viewer.html?file=/docs/a.pdf, docs.google.com/viewer?url=...,
    dl.php?f=a.xls), as an absolute url; "" when there is none."""
    for values in parse_qs(urlsplit(url).query).values():
        for v in values:
            v = v.strip()
            if v and crawl_mod.ext_of(v if "://" in v else "https://x/" + quote(v.lstrip("/"), safe="/")) in exts:
                try:
                    target = urljoin(url, v)
                except ValueError:
                    continue  # a malformed address in the query (?file=http://[x.pdf) is no file
                if valid_url(target):
                    return target
    return ""


def _listing_url(url):
    """a listing hit's url without the listing's own sort query (?C=M;O=A)."""
    p = urlsplit(url)
    if p.query and crawl_mod.APACHE_VIEW_QUERY.match(p.query):
        return url.split("?", 1)[0]
    return url


def sibling_listing(url):
    """the url that lists the directory a file sits in: its directory, or
    for an s3 / gcs object the bucket's ?prefix= listing; None for a file at
    a site's root (that would be the front page)."""
    p = urlsplit(url)
    host = (p.hostname or "").lower()
    path = p.path or "/"
    folder = path[: path.rfind("/") + 1]
    virtual = re.match(r"^(.+)\.(?:s3[.-](?:[\w-]+\.)?amazonaws\.com|storage\.googleapis\.com)$", host)
    if virtual:
        prefix = folder.lstrip("/")
        return f"{p.scheme}://{p.netloc}/?" + (f"prefix={quote(prefix)}&" if prefix else "") + "delimiter=/"
    if crawl_mod.path_style(host):
        parts = folder.strip("/").split("/", 1)
        if not parts[0]:
            return None
        prefix = (parts[1] + "/") if len(parts) > 1 and parts[1] else ""
        return f"{p.scheme}://{p.netloc}/{parts[0]}?" + (f"prefix={quote(prefix)}&" if prefix else "") + "delimiter=/"
    if folder in ("", "/"):
        return None
    return f"{p.scheme}://{p.netloc}{folder}"


# -- the cheap check: headers only ------------------------------------------------------

@dataclass
class _Probe:
    url: str
    final: str = ""
    status: int | None = None
    content_type: str = ""
    size: int | None = None
    filename: str = ""
    target: str = ""
    error: str = ""


_SCRIPT_GO = re.compile(r"""(?:window\.)?location(?:\.href)?\s*(?:=|\.replace\(|\.assign\()\s*["']([^"']+)["']""", re.I)


def html_redirect(html, base):
    """where a small html page sends its reader (meta refresh, a script that
    sets location), as an absolute url, or ""."""
    tree = HTMLParser(html[:PROBE_BYTES])
    found = ""
    for meta in tree.css("meta[http-equiv]"):
        if (meta.attributes.get("http-equiv") or "").lower() == "refresh":
            m = re.search(r"url\s*=\s*['\"]?([^'\";]+)", meta.attributes.get("content") or "", re.I)
            if m:
                found = m.group(1).strip()
                break
    if not found:
        m = _SCRIPT_GO.search(html[:PROBE_BYTES])
        found = m.group(1).strip() if m and not m.group(1).startswith(("javascript:", "#")) else ""
    try:
        target = urljoin(base, found) if found else ""
    except ValueError:
        return ""  # a malformed address (url=http://[x) leads nowhere
    return target if valid_url(target) else ""


async def probe(rt, url, lang=None):
    """a url's headers without its body (an html answer is read up to
    PROBE_BYTES): through fetch's session and its host's spacing, every
    redirect vetted (net.navigate). never raises."""
    host = (urlsplit(url).hostname or "").lower()
    if crawl_mod.private_host(url):
        # a link of a page, checked here before net.vet_url: it lets curl
        # read 2130706433 as 127.0.0.1 (see crawl.private_host)
        return _Probe(url, error=f"refused: {url} is an address on this machine or the local network")
    try:
        resp, body, _cut = await rt.http.navigate("fetch", url, lang=lang or "en", bucket=f"fetch:{host}",
                                                  max_bytes=PROBE_BYTES, readable=lambda ctype: "html" in ctype)
    except net.UnsafeUrl as e:
        return _Probe(url, error=f"refused: {e}")
    except net.Resting as e:
        return _Probe(url, error=str(e))
    except RequestException as e:
        return _Probe(url, error=f"network error: {net.describe(e)}")
    ctype = (resp.headers.get("content-type") or "").split(";")[0].strip().lower()
    length = (resp.headers.get("content-length") or "").strip()
    final = str(resp.url)
    target = html_redirect(body.decode("utf-8", "replace"), final) if "html" in ctype and body else ""
    return _Probe(url, final, resp.status_code, ctype, int(length) if length.isdigit() else None,
                  formats.disposition_name(resp.headers.get("content-disposition") or ""), target)


def _probe_ext(p, exts):
    """the wanted extension a probe's answer shows (its content type, the
    file name it hands out, its url), or ""."""
    by_type = MIME.get(p.content_type, "")
    if by_type in exts:
        return by_type
    for name in (p.filename, p.final):
        ext = crawl_mod.ext_of(name if "://" in name else "https://x/" + quote(name))
        if ext in exts and (not by_type or p.content_type in formats.GENERIC_TYPES):
            return ext
    return ""


async def resolve_redirect(rt, url, lang=None):
    """(target, "") of an engine's redirect link, asked as a click on that
    engine's results page asks it: through the engine's own session, one
    request without following it, spaced like the engine's searches; or
    ("", why not). never raises."""
    host = (urlsplit(url).hostname or "").lower()
    session = _REDIRECT_SESSIONS.get(host)
    if session is None:
        return "", f"{host}'s redirect links resolve only inside its engine's own session"
    try:
        is_open, _reason, rest = await rt.breakers.status(session)
        if is_open:
            return "", f"{session} is resting ({rest}s)"
        resp = await rt.http.request(session, "GET", url, lang=lang or "en", referer=f"https://{host}/", check=False,
                                     allow_redirects=False, rotate=False)
    except net.Resting as e:
        return "", str(e)
    except RequestException as e:
        return "", f"network error: {net.describe(e)}"
    location = (resp.headers.get("location") or "").strip()
    if resp.status_code in (301, 302, 303, 307, 308) and location:
        try:
            target = urljoin(url, location)
        except ValueError:
            target = ""
        return (target, "") if valid_url(target) else ("", f"a malformed redirect target: {location[:80]!r}")
    if resp.status_code == 429:
        # a pace: the engine rests, as its own wrapper would have it
        await rt.breakers.open(session, rt.config.BREAKER_RATE_LIMIT_S, f"http 429 from {host} (redirect links)")
        return "", f"http 429 from {session}: resting {rt.config.BREAKER_RATE_LIMIT_S}s"
    if resp.status_code == 200:
        target = html_redirect(resp.text or "", url)
        if target and (urlsplit(target).hostname or "").lower() != host:
            return target, ""
    return "", f"http {resp.status_code} without a target"


async def check_file(rt, url, lang, exts):
    """(extension, probe) when `url` hands out a file of a wanted type,
    else ("", probe) with the probe's `error` saying what it is instead. an
    html page that redirects by script or meta refresh is followed once."""
    p = await probe(rt, url, lang)
    for hop in (0, 1):
        if p.error:
            return "", p
        if p.status and p.status >= 400:
            p.error = f"http {p.status}"
            return "", p
        ext = _probe_ext(p, exts)
        if ext:
            return ext, p
        if p.target and hop == 0 and p.target != p.final:
            p = await probe(rt, p.target, lang)
            continue
        break
    p.error = p.error or f"not a {'/'.join(sorted(exts))} file ({p.content_type or 'no content type'})"
    return "", p


# -- collecting -------------------------------------------------------------------------------

@dataclass
class _Cand:
    url: str
    filetype: str
    title: str = ""
    snippet: str = ""
    size: str = ""
    modified: str = ""
    content_type: str = ""
    found_by: list = field(default_factory=list)
    source: str = ""
    lang: str = ""
    engines: set = field(default_factory=set)
    variants: set = field(default_factory=set)
    rank: float = 0.0
    engine_title: bool = False
    # kept whatever its name: an archive's file next to one the engines found
    keep: bool = False


def file_key(url):
    """one key per file, however its url is spelled: search.normalize_url,
    percent-escapes decoded. brave listed w-124.info's owner's manual as
    .../W124%20(200,%20200E...).pdf and its directory listing as
    .../W124%20%28200%2C%20200E...pdf (2026-11-24): one file."""
    return unquote(search_mod.normalize_url(url))


class _Pool:
    """the files found, one per file_key, with every way each was found."""

    def __init__(self):
        self.items = {}

    def get(self, url):
        return self.items.get(file_key(url))

    def add(self, url, ext, *, how, title="", snippet="", source="", lang="", engines=(), variant="", rank=0.0,
            size="", modified="", content_type=""):
        key = file_key(url)
        c = self.items.get(key)
        if c is None:
            c = self.items[key] = _Cand(url=url, filetype=ext)
        if title and (not c.title or (engines and not c.engine_title)):
            c.title, c.engine_title = title, bool(engines)
        if len(snippet or "") > len(c.snippet):
            c.snippet = snippet
        for label in ([how] if isinstance(how, str) else how):
            if label and label not in c.found_by:
                c.found_by.append(label)
        c.source = c.source or source
        c.lang = c.lang or lang
        c.engines.update(engines)
        if variant:
            c.variants.add(variant)
        c.rank += rank
        c.size = c.size or size
        c.modified = c.modified or modified
        c.content_type = c.content_type or content_type
        return c

    def __contains__(self, url):
        return file_key(url) in self.items


def _tokens(query):
    """the query's words for ranking, and its codes (STM32F103, 0445110183,
    E36, M3) whole: a file name that carries the whole code counts most. a
    model code of two or three characters has no word for query_tokens
    ("E36 M3" had no token at all, and every file of a walked directory
    passed as relevant, 2026-11-24)."""
    words = query_tokens(query)
    codes = {w.lower() for w in re.findall(r"[A-Za-z0-9][A-Za-z0-9.-]*[A-Za-z0-9]", query)
             if any(c.isdigit() for c in w) and (len(w) >= 4 or any(c.isalpha() for c in w))}
    return words, codes


def _has(code, text):
    """whether `text` carries `code`; a short one (e36, m3) only as a token
    of its own, not inside a longer one (m3 is no part of xm300.pdf)."""
    if len(code) >= 4:
        return code in text
    return re.search(rf"(?<![a-z0-9]){re.escape(code)}(?![a-z0-9])", text) is not None


def score(c, words, codes):
    url = unquote(c.url).lower()
    name = url.split("?", 1)[0].rsplit("/", 1)[-1]
    title, snippet = c.title.lower(), c.snippet.lower()
    hay = f"{url} {title} {snippet}"
    covered = sum(1 for w in words if w in hay) / len(words) if words else 0.0
    return (3.0 * covered
            + 1.0 * sum(1 for w in words if w in name) + 0.4 * sum(1 for w in words if w in url)
            + 0.8 * sum(1 for w in words if w in title) + 0.3 * sum(1 for w in words if w in snippet)
            + 2.5 * sum(1 for k in codes if _has(k, name)) + 1.0 * sum(1 for k in codes if _has(k, hay))
            + 1.2 * max(0, len(c.engines) - 1) + 0.5 * max(0, len(c.variants) - 1) + 2.0 * c.rank)


def relevant(c, words, codes):
    """whether a file no engine listed is about the query: it carries one of
    the query's codes (a part number, a model), or one of its words in its
    name or title, or two of them in its url (the directory path counts:
    /manuals/w124/ holds w124 manuals; one word there alone, like
    /datasheets/, says nothing about which)."""
    url = unquote(c.url).lower()
    name = url.split("?", 1)[0].rsplit("/", 1)[-1]
    title = c.title.lower()
    # a page link's snippet names the page it was found on
    if any(_has(k, url) or _has(k, title) or _has(k, c.snippet.lower()) for k in codes):
        return True
    if any(w in name or w in title for w in words):
        return True
    # no word at all is nothing to judge by: not "every file matches"
    return bool(words) and sum(1 for w in words if w in url) >= min(2, len(words))


def opaque_name(url):
    """whether a file's name says nothing about it: no run of three letters
    in it (00000634.pdf, 7f3a9c21.pdf, 12-2019.xls)."""
    stem = unquote(urlsplit(url).path).rstrip("/").rsplit("/", 1)[-1].rsplit(".", 1)[0]
    return not re.search(r"[^\W\d_]{3,}", stem)


def _short(text, n=110):
    text = " ".join(str(text or "").split())
    return text if len(text) <= n else text[: n - 1] + "…"


def _query_line(item, reply, files, sites=()):
    parts = []
    for s in reply.engines:
        if s.ok:
            parts.append(f"{s.engine} {s.count}" + (" (cached)" if s.cached else ""))
        else:
            parts.append(f"{s.engine} failed: {_short(s.note, 100)}")
    # search() adds the site: operators; the line shows the dork as sent
    where = (" " + search_mod.dorked("", list(sites), [], None).strip()) if sites else ""
    return (f"{item.text}{where} [{item.lang}] -> {len(reply.results)} results, {files} files; "
            + ("; ".join(parts) if parts else "no engine answered"))


# -- the search ---------------------------------------------------------------------------------

async def find_files(rt, query, filetypes=("pdf",), langs=None, sites=None, max_results=40, crawl_dirs=True,
                     read=0, focus=None, scan_pages=SCAN_PAGES, fresh=False):
    """documents of `filetypes` about `query` on the open web, as a
    FilesReply. `langs`: the languages (and with them the regions and own
    engines, yandex for ru, baidu for zh) to search in, the query's script's
    language when omitted; `sites` keeps the search on these domains;
    `crawl_dirs` walks the open directories found; `read` reads the best N
    readable files with `focus` (the query's words when omitted);
    `scan_pages` opens that many web-page hits for their links to files;
    `fresh` skips the cache. never raises."""
    try:
        return await _find(rt, query, filetypes, langs, sites, max_results, crawl_dirs, read, focus, scan_pages, fresh)
    except Exception as e:  # the tool reply names the failure; the log keeps the traceback
        log.exception("find_files: %r", query)
        return FilesReply(query=str(query or ""), error=f"internal {type(e).__name__}: {e} (a weltsuche bug; the "
                                                        f"traceback is in weltsuche.log in the data folder)")


async def _find(rt, query, filetypes, langs, sites, max_results, crawl_dirs, read, focus, scan_pages, fresh):
    config = rt.config
    loop = asyncio.get_running_loop()
    started = loop.time()
    deadline = float(config.FILES_DEADLINE_S)
    # what this call's arguments needed: said in its answer, never cached
    # with it (a typo of one call came back with the next call's cache hit)
    said = []

    # -- the arguments
    text, typed_types, typed_sites = split_operators(str(query or ""))
    if not text:
        return FilesReply(query=str(query or ""), error="not searched: the query is empty (give the words a "
                                                        "document would contain: a part number, a model, a title)")
    if re.fullmatch(r"https?://\S+", text) and valid_url(text):
        # the engines would look for the address as words; the files it holds are crawl's to list
        return FilesReply(query=text, error="not searched: the query is an address, not words. crawl it to list the "
                                            "files that page or directory links to (match=\"\\.pdf$\"), fetch it to "
                                            "read one file, or give find_files the words the document carries "
                                            "with sites=[its domain]")
    if len(text) > MAX_QUERY_CHARS:
        text = text[:MAX_QUERY_CHARS].rsplit(" ", 1)[0] or text[:MAX_QUERY_CHARS]
        said.append(f"the query was cut to its first {len(text)} characters (MAX_QUERY_CHARS): give the words the "
                    f"document carries, not a description of it")
    types, bad = [], []
    for t in [*_as_list(filetypes), *typed_types] or ["pdf"]:
        t = t.strip().lower().lstrip(".")
        if t in REFUSED_TYPES:
            return FilesReply(query=text, error=f"not searched: .{t} files hold keys, credentials, configuration, logs "
                                                f"or database dumps; find_files looks for documents and data tables only")
        # as crawl.ext_of reads an extension: a type of digits alone is none
        if re.fullmatch(r"[a-z0-9]{1,8}", t) and re.search(r"[a-z]", t):
            if t not in types:
                types.append(t)
        else:
            bad.append(t)
    if bad:
        said.append(f"file types {', '.join(map(repr, bad))} ignored: a type is an extension like pdf or xls")
    if not types:
        return FilesReply(query=text, notes=said, error="not searched: no usable file type (pdf, xls, doc, ppt, csv, ...)")
    if len(types) > MAX_TYPES:
        said.append(f"{len(types)} file types asked, the first {MAX_TYPES} searched: {', '.join(types[MAX_TYPES:])} left out")
        types = types[:MAX_TYPES]
    exts = {e for t in types for e in family(t)}
    default = search_mod.parse_lang(config, None, None)[0]
    langs = list(dict.fromkeys(lang_tag(config, lang) for lang in _as_list(langs) or [_script_lang(text, default)]))
    if len(langs) > MAX_LANGS:
        said.append(f"{len(langs)} languages asked, the first {MAX_LANGS} searched: {', '.join(langs[MAX_LANGS:])} left out")
        langs = langs[:MAX_LANGS]
    sites = list(dict.fromkeys(d for d in map(search_mod._domain, [*_as_list(sites), *typed_sites]) if d))
    if len(sites) > MAX_SITES:
        said.append(f"{len(sites)} sites asked, the first {MAX_SITES} searched: {', '.join(sites[MAX_SITES:])} left out")
        sites = sites[:MAX_SITES]
    max_results = max(1, min(int(max_results or 40), MAX_RESULTS))
    read = max(0, min(int(read or 0), READ_MAX))
    scan_pages = max(0, min(int(scan_pages if scan_pages is not None else SCAN_PAGES), SCAN_PAGES_MAX))

    key = "files|v{}|{}".format(DOC_VERSION, json.dumps(
        [text, types, langs, sites, max_results, bool(crawl_dirs), scan_pages], ensure_ascii=False))
    reply = None
    if not fresh:
        try:
            hit = await rt.cache.get(key, CACHE_TTL_S)
            reply = FilesReply.model_validate(hit).model_copy(update={"cached": True}) if hit is not None else None
        except Exception as e:  # noqa: BLE001 - a cache fault costs a search, never the answer
            log.warning("find_files: cached reply unusable (%s: %s); searching again", type(e).__name__, e)
            reply = None
    if reply is None:
        # with read>0 the discovery ends READ_RESERVE_S early: the reads get the rest
        reply, whole = await _discover(rt, text, types, exts, langs, sites, max_results, crawl_dirs, scan_pages,
                                       fresh, started, deadline - (READ_RESERVE_S if read else 0), deadline)
        # kept only when it found files, every phase finished, the engines
        # answered and no step failed for a passing reason: a reply cut by a
        # deadline, a resting engine or a 429 would hide the whole one for hours
        if reply.files and not reply.error and whole:
            try:
                await rt.cache.put(key, reply.model_dump(exclude={"pages", "cached"}))
            except Exception as e:  # noqa: BLE001 - the reply is made; only the next call misses it
                log.warning("find_files: could not cache the reply (%s: %s)", type(e).__name__, e)
    if said:
        reply = reply.model_copy(update={"notes": [*said, *reply.notes]})
    if read and reply.files:
        reply = await _read_files(rt, reply, text, read, focus, started + deadline, deadline)
    return fit(reply)


def fit(reply, limit=None):
    """the reply cut to REPLY_MAX_CHARS as sent: the passages of the files
    read first, then the last files, each cut said in the notes."""
    limit = limit or REPLY_MAX_CHARS
    size = len(reply_json(reply))
    if size <= limit:
        return reply
    notes = list(reply.notes)
    pages = list(reply.pages)
    text_total = sum(len(p.text) for p in pages)
    if text_total:
        ratio = max(0.15, 1 - (size - limit) * 1.1 / text_total)
        trimmed = []
        for p in pages:
            keep = int(len(p.text) * ratio)
            trimmed.append(p if keep >= len(p.text) else p.model_copy(update={
                "text": p.text[:keep], "chars_returned": keep, "truncated": True}))
        pages = trimmed
        notes.append(f"the passages of the files read were cut to {ratio:.0%} to keep the reply under {limit} "
                     f"characters; fetch a file with focus for all of them")
        reply = reply.model_copy(update={"pages": pages, "notes": notes})
        size = len(reply_json(reply))
    files, size = crawl_mod.cut_list(reply, "files", size, limit)
    if len(files) < len(reply.files):
        notes.append(f"{len(reply.files) - len(files)} more files left out to keep the reply under {limit} "
                     f"characters (lower max_results, or narrow the query)")
        reply = reply.model_copy(update={"files": files, "notes": notes})
    return reply


async def _resting(rt, names):
    """the engines among `names` whose breaker (theirs, or the one they rest
    with) is open now; none when the breakers cannot be read."""
    breakers = getattr(rt, "breakers", None)
    out = set()
    if breakers is None:
        return out
    for name in dict.fromkeys(names):
        mod = engines_mod.MODULES.get(name)
        if mod is None:
            continue
        try:
            if (await breakers.status(getattr(mod, "BREAKER", name)))[0]:
                out.add(name)
        except Exception as e:  # noqa: BLE001 - a breaker that cannot be read plans the engine as up
            log.warning("find_files: breaker of %s unreadable (%s: %s)", name, type(e).__name__, e)
    return out


async def _discover(rt, text, types, exts, langs, sites, max_results, crawl_dirs, scan_pages, fresh, started,
                    deadline, call_s):
    """(the reply without pages, whether it is whole: every phase finished,
    every engine asked answered at least once, and no step failed for a
    reason that may pass). `deadline`: the seconds after `started` the
    discovery ends; `call_s` the call's whole FILES_DEADLINE_S, as the
    notes name it."""
    loop = asyncio.get_running_loop()
    notes = []
    budget = rt.config.FILES_ENGINE_BUDGET
    available = set(engines_mod.MODULES)
    resting = await _resting(rt, [*WEB_ENGINES, *(e for own in OWN_ENGINES.values() for e in own)])
    planned, skipped = plan(text, types, langs, sites, budget, available, resting)
    if resting:
        notes.append(f"resting when the dorks were planned: {', '.join(sorted(resting))}; their dorks went to the "
                     f"next engine that is up as well")
    if sites and any(_code(lang) == "zh" for lang in langs):
        notes.append("baidu left out: it answers site: queries with a captcha")
    if not core_terms(text):
        notes.append('no directory search (intitle:"index of"): the query has no word outside its operators that '
                     'a file name would carry')
    pool = _Pool()
    directories = {}
    # the hits that listed each directory, for whether they name the query
    listed_by = {}
    redirects, maybes, pages = [], [], []
    # engine redirect links left unresolved, by host: why
    unresolved = {}
    queries_run = []
    # the steps that failed for a reason that may pass: such a reply is not cached
    passing = []
    within = (f"the call's {call_s:.0f}s (FILES_DEADLINE_S)" if deadline >= call_s else
              f"the {deadline:.0f}s of FILES_DEADLINE_S={call_s:.0f}s left before the reads (read>0 keeps "
              f"{call_s - deadline:.0f}s for them)")

    # -- 1. the dorks, all at once: each engine's own spacing queues its share
    def left():
        return deadline - (loop.time() - started)

    async def run(item):
        return await search_mod.search(rt, item.text, item.lang, None, item.engines, SEARCH_RESULTS, None,
                                       sites or None)

    search_s = max(1.0, min(float(rt.config.SEARCH_ENGINE_DEADLINE_S) + SEARCH_MARGIN_S,
                            left() - MIN_PHASE_S))
    tasks = {asyncio.ensure_future(run(item)): item for item in planned}
    try:
        done, pending = await asyncio.wait(tasks, timeout=search_s) if tasks else (set(), set())
    finally:
        # also when the call itself is cancelled: no search goes on unasked
        for t in tasks:
            t.cancel()
    if pending:
        await asyncio.gather(*pending, return_exceptions=True)
    whole = not pending
    failed_everywhere = {}
    malformed = []
    for task, item in tasks.items():
        if task not in done or task.cancelled():
            queries_run.append(f"{item.text} [{item.lang}] -> not finished within {search_s:.0f}s on "
                               f"{', '.join(item.engines)}")
            continue
        if task.exception() is not None:
            e = task.exception()
            log.error("find_files: search %r failed", item.text, exc_info=e)
            queries_run.append(f"{item.text} [{item.lang}] -> internal {type(e).__name__}: {e} (a weltsuche bug)")
            continue
        r = task.result()
        n_files = 0
        for pos, hit in enumerate(r.results):
            if not valid_url(hit.url):
                malformed.append(hit.url)
                continue
            kind, ext = classify(hit.url, hit.title, hit.snippet, exts)
            rank = 1.0 / (pos + 1)
            if kind == "file":
                n_files += 1
                pool.add(hit.url, ext, how=[f"{e}:{item.variant}" for e in hit.engines], title=hit.title,
                         snippet=hit.snippet, lang=item.lang, engines=hit.engines, variant=item.variant, rank=rank)
            elif kind == "dir":
                url = _listing_url(hit.url)
                key = search_mod.normalize_url(url)
                directories.setdefault(key, FoundDirectory(url=url, title=hit.title, found_by="search"))
                listed_by.setdefault(key, []).append(hit)
            elif kind == "redirect":
                host = (urlsplit(hit.url).hostname or "").lower()
                if host in _REDIRECT_SESSIONS:
                    redirects.append((hit, item, rank))
                elif item.variant in ("filetype", "mime", "ext"):
                    # google's /url?q=<token> names no target, and only its own
                    # engine resolves one (it did its first few). six of them
                    # took the place of six brave links that resolve
                    # (2026-11-24); as it came, it leads to the file when fetched
                    n_files += 1
                    pool.add(hit.url, item.filetype, how=[f"{e}:{item.variant}" for e in hit.engines]
                             + ["redirect not resolved"], title=hit.title, snippet=hit.snippet, lang=item.lang,
                             engines=hit.engines, variant=item.variant, rank=rank)
                else:
                    unresolved.setdefault(host, []).append(f"{host}'s redirect links resolve only inside its "
                                                           f"engine's own session")
            elif kind == "maybe":
                inner = embedded_file(hit.url, exts)
                if inner:
                    # a viewer's own file: named in its query, no check needed
                    n_files += 1
                    pool.add(inner, crawl_mod.ext_of(inner), how=[f"{e}:{item.variant}" for e in hit.engines]
                             + ["unwrapped from a viewer link"], title=hit.title, snippet=hit.snippet, source=hit.url,
                             lang=item.lang, engines=hit.engines, variant=item.variant, rank=rank)
                else:
                    maybes.append((hit, item, ext, rank))
            else:
                pages.append((hit, item, rank))
        queries_run.append(_query_line(item, r, n_files, sites))
        for s in r.engines:
            failed_everywhere.setdefault(s.engine, []).append(s.ok)
    if malformed:
        notes.append(f"{len(malformed)} hit{'s' if len(malformed) > 1 else ''} with a malformed url left out "
                     f"(like {_short(malformed[0], 80)!r})")
    if skipped:
        notes.append("not sent, to keep each engine to a few operator queries per call (FILES_ENGINE_BUDGET): "
                     + "; ".join(skipped))
    dead = [e for e, oks in failed_everywhere.items() if not any(oks)]
    if dead:
        notes.append(f"no answer from {', '.join(dead)} (queries_run says why)")
        whole = False
    answered = any(any(oks) for oks in failed_everywhere.values())
    whole = whole and answered

    # -- 2. checks, sibling directories, directory walks and page scans, at once
    words, codes = _tokens(text)
    ext_rx = r"\.(?:" + "|".join(sorted(map(re.escape, exts))) + r")(?:$|[?#&;])"
    type_words = r"(?:" + "|".join(sorted(map(re.escape, exts))) + r")"
    # a link's text that names a type: "PDF", "datasheet (pdf)", "document-pdfAcrobat"
    typed_rx = re.compile(rf"(?:^|[\W_]|document-){type_words}(?:$|[\W_]|acrobat)", re.I)
    # what a scanned page keeps: links to files, download links, links that name the type
    scan_rx = ext_rx + rf"|(?:^|[\W_]){type_words}(?:$|[\W_])|/(?:download|getfile|dl|attachment)"
    prefer = " ".join(sorted(words | codes))
    walks = {"left": DIR_CRAWL_MAX if crawl_dirs else 0}
    phase_notes = []

    def room():
        """the seconds a walk or a scan begun now may take: it ends
        WALK_MARGIN_S before the deadline, so what it found is kept."""
        return left() - WALK_MARGIN_S

    def may_pass(what, why):
        """keep a step's failure that may pass on its own (_PASSING) from the cache."""
        if why and _PASSING.search(why):
            passing.append(f"{_short(what, 60)}: {_short(why, 80)}")

    def labels(hit, item, *more):
        return [f"{e}:{item.variant}" for e in hit.engines] + list(more)

    async def check(hit, item, rank, url=None, how=()):
        """a download link (or a redirect's target) checked by its headers."""
        target = url or hit.url
        ext, p = await check_file(rt, target, item.lang, exts)
        if ext:
            pool.add(p.final, ext, how=labels(hit, item, *how, "checked"), title=hit.title, snippet=hit.snippet,
                     lang=item.lang, engines=hit.engines, variant=item.variant, rank=rank,
                     size=crawl_mod.human_size(p.size), content_type=p.content_type)
            ask_folder(p.final, item.lang, late=True)
            return
        final = p.final or target
        if valid_url(final) and not _redirect(final) and classify(final, hit.title, hit.snippet, exts)[0] == "dir":
            await new_directory(final, hit.title, item.lang)
            return
        may_pass(target, p.error)
        phase_notes.append(f"{_short(target, 80)}: {_short(p.error, 90)}"
                           + (f" (ended at {_short(final, 70)})" if final != target else ""))

    async def new_directory(url, title, lang):
        """a listing met during the checks: kept, and walked at once."""
        url = _listing_url(url)
        key = search_mod.normalize_url(url)
        if key in directories:
            return
        d = directories[key] = FoundDirectory(url=url, title=title, found_by="search")
        await walk(d, lang)

    async def unredirect(hit, item, rank):
        target, why = await resolve_redirect(rt, hit.url, item.lang)
        if not target:
            may_pass(hit.url, why)
            unresolved.setdefault((urlsplit(hit.url).hostname or "").lower(), []).append(why)
            return
        kind, ext = classify(target, hit.title, hit.snippet, exts)
        if kind == "file":
            pool.add(target, ext, how=labels(hit, item, "redirect resolved"), title=hit.title, snippet=hit.snippet,
                     lang=item.lang, engines=hit.engines, variant=item.variant, rank=rank)
            ask_folder(target, item.lang, late=True)
        elif kind == "dir":
            await new_directory(target, hit.title, item.lang)
        elif kind == "maybe" and embedded_file(target, exts):
            inner = embedded_file(target, exts)
            pool.add(inner, crawl_mod.ext_of(inner), how=labels(hit, item, "redirect resolved", "unwrapped from a viewer link"),
                     title=hit.title, snippet=hit.snippet, source=target, lang=item.lang, engines=hit.engines,
                     variant=item.variant, rank=rank)
        elif kind == "maybe" or item.variant in ("filetype", "mime", "ext"):
            # the hit of a filetype dork is a file of that type, whatever its
            # url says: its headers tell
            await check(hit, item, rank, url=target, how=("redirect resolved",))

    async def walk(d, lang, start=None):
        """walk the listing `d` (from `start`, the url its question read,
        so the walk's first page comes from fetch's cache)."""
        if walks["left"] <= 0:
            d.notes.append(f"not walked: {DIR_CRAWL_MAX} directories are walked per call (crawl it on its own)"
                           if crawl_dirs else "not walked (crawl_dirs=false): crawl it to list its files")
            return
        seconds = room()
        if seconds < MIN_WALK_S:
            d.notes.append(f"not walked: {max(0.0, left()):.0f}s were left of {within}; crawl it on its own")
            passing.append(f"{_short(d.url, 60)}: not walked for time")
            return
        walks["left"] -= 1
        r = await crawl_mod.crawl(rt, start or d.url, match=ext_rx, depth=DIR_DEPTH, max_pages=DIR_PAGES,
                                  same_site=True, max_links=crawl_mod.MAX_LINKS, lang=lang, prefer=prefer, rescue=True,
                                  fresh=fresh, deadline_s=seconds, fit=False)
        if r.timed_out:
            passing.append(f"{_short(d.url, 60)}: the walk was cut by its deadline")
        for p in r.pages_crawled:
            may_pass(p.url, p.error)
        d.crawled = True
        d.pages_read = len(r.pages_crawled)
        first = r.pages_crawled[0] if r.pages_crawled else None
        if first is not None:
            d.title = d.title or first.title
            d.kind = first.listing
        if r.error:
            d.error = r.error
        elif first is not None and not first.listing:
            d.notes.append("not a directory listing after all; its own links to files were kept")
        d.notes.extend(n for n in r.notes[:4] if n)
        here = [(link, crawl_mod.ext_of(link.url)) for link in r.links
                if not link.is_dir and crawl_mod.ext_of(link.url) in exts]
        # every matching link the walk found, also past the max_links it returned
        d.files_listed = max(len(here), r.total_links)
        if r.total_links > len(r.links):
            d.notes.append(f"the walk listed {r.total_links} links of the types; the first {len(r.links)} were "
                           f"judged for files (crawl.MAX_LINKS); crawl it with match to see the rest")
        how = "listing" if d.found_by == "search" else "sibling listing"
        # the positions of the files the engines found here: an archive's
        # neighbours of a found file are its likeliest kin
        anchors = [i for i, (link, _) in enumerate(here) if (c := pool.get(link.url)) is not None and c.engines]
        # the telling words of the files the engines found here, in their
        # own language: an arabic query found toyota.aitnet.org/Toyota/Corolla/
        # through one english manual, and its 25 other corolla pdfs named
        # none of the arabic words (2026-11-24). a file carrying two of them
        # (its path counts) is their kin; two, so that a directory of every
        # brand's manuals does not pass on "owners" alone
        kin = set()
        for i in anchors:
            c = pool.get(here[i][0].url)
            kin |= _tokens(f"{c.title} {unquote(c.url).rsplit('/', 1)[-1]}")[0]
        kin -= _GENERIC | set(words)
        named, kindred, opaque, dropped = [], [], [], []
        for i, (link, ext) in enumerate(here):
            probe_cand = _Cand(url=link.url, filetype=ext, title=link.text)
            hay = f"{unquote(link.url)} {link.text}".lower()
            if i in anchors or relevant(probe_cand, words, codes):
                # an engine's find gains the listing's size and date
                named.append((link, ext))
            elif kin and sum(1 for w in kin if w in hay) >= min(2, len(kin)):
                kindred.append((link, ext))
            elif opaque_name(link.url):
                opaque.append((min((abs(i - a) for a in anchors), default=i), link, ext))
            else:
                dropped.append(link)
        opaque.sort(key=lambda o: o[0])
        for link, ext in named:
            pool.add(link.url, ext, how=how, title=link.text, source=link.found_on, lang=lang, size=link.size,
                     modified=link.modified)
        for link, ext in kindred:
            c = pool.add(link.url, ext, how=[how, "named like a found file"], title=link.text, source=link.found_on,
                         lang=lang, size=link.size, modified=link.modified)
            c.keep = True
        for _, link, ext in opaque[:OPAQUE_PER_DIR]:
            c = pool.add(link.url, ext, how=[how, "name says nothing"], title=link.text, source=link.found_on,
                         lang=lang, size=link.size, modified=link.modified)
            c.keep = True
        unlisted = dropped + [link for _, link, _ in opaque[OPAQUE_PER_DIR:]]
        if kindred:
            d.notes.append(f"{len(kindred)} of its files are named like the files found there (by "
                           f"{', '.join(sorted(kin)[:6])}): in files")
        if opaque:
            d.notes.append(f"{len(opaque)} of its files have names that say nothing (like "
                           f"{_short(opaque[0][1].text, 40)}): the {min(len(opaque), OPAQUE_PER_DIR)} listed nearest "
                           f"a found file are in files")
        if unlisted:
            d.notes.append(f"{len(unlisted)} of its {len(here)} files name none of the query's words (like "
                           f"{', '.join(_short(link.text, 40) for link in unlisted[:2])}): not in files; crawl it to "
                           f"list them all")

    sibling_lines, folders, per_host, running = [], [], {}, set()
    # directories of found files the caps left unasked, said in the notes
    unasked = set()

    def spawn(coro):
        running.add(asyncio.ensure_future(coro))

    def ask_folder(url, lang, late=False):
        """queue the question whether the directory of a found file lists
        itself: SIBLING_FIRST for the engines' best files, the rest of
        SIBLING_MAX for the files the checks find later."""
        if not crawl_dirs:
            return
        folder = sibling_listing(url)
        if folder is None or search_mod.normalize_url(folder) in directories or any(f == folder for f, _ in folders):
            return
        host = crawl_mod.host_of(folder)
        if len(folders) >= (SIBLING_MAX if late else SIBLING_FIRST) or per_host.get(host, 0) >= SIBLING_PER_HOST:
            unasked.add(folder)
            return
        unasked.discard(folder)
        per_host[host] = per_host.get(host, 0) + 1
        folders.append((folder, lang))
        spawn(sibling(folder, lang))

    async def sibling(folder, lang):
        if crawl_mod.private_host(folder):
            sibling_lines.append(f"{folder}: refused, an address on this machine or the local network")
            return
        page = await fetch_mod.fetch(rt, folder, lang, max_chars=crawl_mod.PAGE_MAX_CHARS, raw=True, rescue=False,
                                     fresh=fresh)
        if page.error:
            may_pass(folder, page.error)
            sibling_lines.append(f"{folder}: {_short(page.error, 70)}")
            return
        final = page.via if page.via.startswith("http") else folder
        if not crawl_mod.same_site(crawl_mod.host_of(final), crawl_mod.host_of(folder)):
            sibling_lines.append(f"{folder}: redirected to {_short(final, 60)}")
            return
        kind = await asyncio.to_thread(crawl_mod.listing_kind, page.text, final)
        if not kind:
            sibling_lines.append(f"{folder}: no listing ({_short(page.title, 40) or 'a page'})")
            return
        key = search_mod.normalize_url(final)
        if key in directories:
            return
        d = directories[key] = FoundDirectory(url=final, title=page.title, kind=kind, found_by="sibling")
        await walk(d, lang, start=folder)

    async def scan(hit, item):
        seconds = room()
        if seconds < MIN_WALK_S:
            phase_notes.append(f"{_short(hit.url, 80)}: not opened, {max(0.0, left()):.0f}s were left of {within}")
            passing.append(f"{_short(hit.url, 60)}: not opened for time")
            return
        r = await crawl_mod.crawl(rt, hit.url, match=scan_rx, depth=0, max_pages=1, same_site=False,
                                  max_links=crawl_mod.MAX_LINKS, lang=item.lang, rescue=True, fresh=fresh,
                                  deadline_s=seconds, fit=False)
        if r.error:
            may_pass(hit.url, r.error)
            phase_notes.append(f"{_short(hit.url, 80)}: {_short(r.error, 90)}")
            return
        if r.total_links > len(r.links):
            phase_notes.append(f"{_short(hit.url, 70)}: {r.total_links - len(r.links)} more of its file links not "
                               f"read (the first {len(r.links)} taken; crawl the page with match for them)")
        listed = 0
        context = f"linked from {_short(hit.title, 120)}" if hit.title else ""
        unsure = []
        for link in r.links:
            ext = crawl_mod.ext_of(link.url)
            if ext in exts:
                listed += 1
                pool.add(link.url, ext, how="page link", title=link.text, snippet=context, source=hit.url,
                         lang=item.lang)
            elif link.url not in pool and (crawl_mod.fileish(link.url) or typed_rx.search(link.text or "")):
                # a download link, or one whose text says "pdf" (ti.com:
                # /lit/gpn/LM358, "document-pdfAcrobat"): its headers tell
                unsure.append(link)
        hay = lambda link: f"{unquote(link.url)} {link.text}".lower()  # noqa: E731
        unsure.sort(key=lambda link: -sum(1 for w in words | codes if w in hay(link)))
        for link in unsure[:SCAN_PROBES]:
            found, p = await check_file(rt, link.url, item.lang, exts)
            if found:
                listed += 1
                pool.add(p.final, found, how=["page link", "checked"], title=link.text, snippet=context,
                         source=hit.url, lang=item.lang, size=crawl_mod.human_size(p.size),
                         content_type=p.content_type)
            else:
                may_pass(link.url, p.error)
        if len(unsure) > SCAN_PROBES:
            phase_notes.append(f"{_short(hit.url, 70)}: {len(unsure) - SCAN_PROBES} more download links not checked "
                               f"(SCAN_PROBES={SCAN_PROBES}; crawl the page with match to list them)")
        if listed:
            phase_notes.append(f"{_short(hit.url, 80)}: {listed} file links")

    # the web pages most about the query, for their links to files
    def page_score(entry):
        hit, _, rank = entry
        hay = f"{hit.title} {hit.snippet} {hit.url}".lower()
        return sum(1 for w in words if w in hay) + 0.5 * any(w in hay for w in _DOC_WORDS) + rank

    seen_pages, scan_hits = set(), []
    for entry in sorted(pages, key=page_score, reverse=True):
        k = search_mod.normalize_url(entry[0].url)
        if k not in seen_pages:
            seen_pages.add(k)
            if len(scan_hits) < scan_pages:
                scan_hits.append(entry)
    if len(seen_pages) > len(scan_hits):
        notes.append(f"{len(seen_pages)} web pages among the hits (not files); "
                     + (f"the best {len(scan_hits)} were opened for their links to files" if scan_hits else
                        "none opened (scan_pages=0)"))
    if len(redirects) > RESOLVE_MAX:
        notes.append(f"{len(redirects) - RESOLVE_MAX} engine redirect links not resolved (RESOLVE_MAX={RESOLVE_MAX})")
    maybes.sort(key=lambda m: -m[3])
    if len(maybes) > PROBE_MAX:
        notes.append(f"{len(maybes) - PROBE_MAX} download links not checked (PROBE_MAX={PROBE_MAX}): "
                     + ", ".join(_short(h.url, 60) for h, *_ in maybes[PROBE_MAX:PROBE_MAX + 3]))

    if left() < MIN_PHASE_S and (redirects or maybes or directories or pool.items or scan_hits):
        notes.append(f"not finished: the searches used the time ({within}); no directory was walked, no link checked")
        whole = False
    else:
        try:
            # the walks of the listings the engines found start first: they
            # hold the walk budget before any sibling's, those that name the
            # most of the query first. one that names none of it is an
            # engine's loose match: yahoo and duckduckgo answered "index of"
            # "parent directory" RX-V483 pdf with gun manuals, ibm and cern,
            # and the four walks went there (2026-11-24). google's syntax
            # (startpage, google) asks every word of the dork, so its hit
            # holds them even where its snippet does not show them
            telling = [w for w in words if w not in _GENERIC] or list(words)

            def naming(hits):
                hay = " ".join(f"{unquote(h.url)} {h.title} {h.snippet}" for h in hits).lower()
                strict = any(e in GOOGLE_SYNTAX for h in hits for e in h.engines)
                return 2 * sum(1 for k in codes if _has(k, hay)) + sum(1 for w in telling if w in hay) + strict

            named = {key: naming(hits) for key, hits in listed_by.items()}
            for key, d in sorted(directories.items(), key=lambda kd: -named.get(kd[0], 0)):
                if named.get(key, 0):
                    spawn(walk(d, langs[0]))
                else:
                    d.notes.append("not walked: its address, title and snippet name none of the query's words (an "
                                   "engine's loose match); crawl it if it should hold them")
            for hit, item, rank in sorted(redirects, key=lambda r: -r[2])[:RESOLVE_MAX]:
                spawn(unredirect(hit, item, rank))
            for hit, item, ext, rank in maybes[:PROBE_MAX]:
                spawn(check(hit, item, rank))
            # the directories next to the best files the engines found
            for c in sorted(pool.items.values(), key=lambda c: -score(c, words, codes)):
                ask_folder(c.url, c.lang or langs[0])
            for hit, item, _ in scan_hits:
                spawn(scan(hit, item))
            # until every step is done, the ones they start included (a
            # resolved redirect asks its file's directory), or the deadline
            while running and left() > 0:
                done, _ = await asyncio.wait(set(running), timeout=left(), return_when=asyncio.FIRST_COMPLETED)
                for t in done:
                    running.discard(t)
                    if not t.cancelled() and t.exception() is not None:
                        log.error("find_files: a step failed", exc_info=t.exception())
                        phase_notes.append(f"internal {type(t.exception()).__name__}: {t.exception()} (a weltsuche bug)")
        finally:
            # at the deadline, and when the call itself is cancelled: no walk or check goes on unasked
            for t in running:
                t.cancel()
        if running:
            await asyncio.gather(*running, return_exceptions=True)
            notes.append(f"not finished: {len(running)} checks, directory walks or page scans were still running "
                         f"at the end of {within}; what they found so far is kept")
            whole = False
    if passing:
        notes.append(f"not kept in the cache, so a later call tries again: {len(passing)} step"
                     f"{'s' if len(passing) > 1 else ''} failed for a reason that may pass ("
                     + "; ".join(passing[:3]) + ("; ..." if len(passing) > 3 else "") + ")")
        whole = False
    if folders:
        opened = [d.url for d in directories.values() if d.found_by == "sibling"]
        notes.append(f"asked {len(folders)} directories of found files whether they list themselves: "
                     + (f"{len(opened)} open ({', '.join(opened)})" if opened else "none open")
                     + ("; " + "; ".join(sibling_lines) if sibling_lines else ""))
    if unasked:
        notes.append(f"{len(unasked)} more directories of found files not asked (SIBLING_MAX={SIBLING_MAX}, "
                     f"{SIBLING_PER_HOST} per host; like {_short(sorted(unasked)[0], 80)}): crawl one to see whether "
                     f"it lists itself")
    for host, whys in unresolved.items():
        notes.append(f"{len(whys)} {host} redirect link{'s' if len(whys) > 1 else ''} left unresolved: {_short(whys[0], 120)}")
    if phase_notes:
        notes.append("checks and scans: " + "; ".join(phase_notes[:12])
                     + (f"; and {len(phase_notes) - 12} more" if len(phase_notes) > 12 else ""))

    # -- 3. ranked, capped, said. a file an engine listed stays; one that a
    # walked directory or page holds stays when it names the query: an open
    # directory of 500 other manuals is said in `directories`, not listed
    ranked = sorted(pool.items.values(), key=lambda c: -score(c, words, codes))
    # a file on this machine or the local network is no find, and a model
    # that fetched it would ask fetch for what net.vet_url misses (2130706433)
    local = [c for c in ranked if crawl_mod.private_host(c.url)]
    if local:
        notes.append(f"{len(local)} file{'s' if len(local) > 1 else ''} on addresses of this machine or a local "
                     f"network left out (like {_short(local[0].url, 80)})")
        ranked = [c for c in ranked if not crawl_mod.private_host(c.url)]
    if sites:
        # `sites` means only these domains, as search enforces them on the
        # hits: a scanned page's link to a file on another host came through
        on = [c for c in ranked if search_mod._on(c.url, sites)]
        if len(on) < len(ranked):
            off = next(c for c in ranked if not search_mod._on(c.url, sites))
            n = len(ranked) - len(on)
            notes.append(f"{n} file{'s' if n > 1 else ''} on other sites than {', '.join(sites)} left out (like "
                         f"{_short(off.url, 80)}): linked from pages of the sites; search without sites for them")
            ranked = on
    kept = [c for c in ranked if c.engines or c.keep or relevant(c, words, codes)]
    if len(kept) < len(ranked):
        notes.append(f"{len(ranked) - len(kept)} more files of the walked directories and pages name none of the "
                     f"query's words: left out (`directories` says where; crawl one to see everything it holds)")
    files = [FoundFile(url=c.url, filetype=c.filetype, title=_short(c.title, 200), snippet=_short(c.snippet, 300),
                       size=c.size, modified=c.modified, content_type=c.content_type, found_by=c.found_by,
                       source=c.source, lang=c.lang) for c in kept]
    if len(files) > max_results:
        notes.append(f"{len(files)} files found, the best {max_results} shown (raise max_results for the rest)")
    # pydantic copies the lists it is given: every note goes in before this
    reply = FilesReply(query=text, filetypes=types, langs=langs, total=len(files), files=files[:max_results],
                       directories=sorted(directories.values(), key=lambda d: -d.files_listed),
                       queries_run=queries_run, notes=notes)
    if not files:
        reply.error = (f"no {'/'.join(types)} file found for {text!r}"
                       + (" on " + ", ".join(sites) if sites else "")
                       + ": try the words the document itself would carry (a part number, a model, its title), "
                         "another language in langs, or crawl a site that should hold it")
        if not answered:
            reply.error += "; and no engine answered (see queries_run): worth a retry later"
    return reply, whole


async def _read_files(rt, reply, text, read, focus, until, call_s):
    """the best `read` readable files, read with focus, into reply.pages, by
    the loop time `until` (the call's FILES_DEADLINE_S). a file not read by
    then says so; its read goes on in the background (fetch shields it) and
    lands in fetch's cache for the next fetch of it."""
    readable = [f for f in reply.files if f.filetype in READABLE][:read]
    # the best files fetch cannot read (xls, doc): named, so the model knows
    # the reads skipped them, not that they were worse
    passed = [f for f in reply.files[:read] if f.filetype not in READABLE]
    notes = list(reply.notes)
    if passed:
        notes.append(f"not read: fetch reads {', '.join(sorted(formats.DOCUMENT_KINDS))} and text, "
                     f"not {', '.join(sorted({f.filetype for f in passed}))} "
                     f"({', '.join(_short(f.url, 60) for f in passed[:3])}); open those with another tool")
    if not readable:
        return reply.model_copy(update={"notes": notes})
    words = text if not focus or str(focus).strip().lower() == "auto" else str(focus)
    per = max(800, min(6000, PAGES_BUDGET_CHARS // len(readable)))
    left = until - asyncio.get_running_loop().time()
    # fetch never raises; one read per file, each host's own spacing queues
    # the files of one host (fetch_many waited up to its own 240 s here)
    tasks = [asyncio.ensure_future(fetch_mod.fetch(rt, f.url, f.lang or None, max_chars=per, focus=words))
             for f in readable]
    try:
        done, _ = await asyncio.wait(tasks, timeout=max(0.1, left))
    finally:
        for t in tasks:
            t.cancel()
    pages = [t.result() if t in done and not t.cancelled() else FetchReply(
        url=f.url, error=f"not read within the call's {call_s:.0f}s (FILES_DEADLINE_S); the read goes on in the "
                         f"background: fetch it with focus in a minute", chars_total=0, offset=0, chars_returned=0,
        truncated=False) for f, t in zip(readable, tasks)]
    bad = sum(1 for p in pages if p.error)
    notes.append(f"read {len(pages) - bad} of {len(pages)} files with focus {words!r}"
                 + (f"; {bad} could not be read (see each page's error)" if bad else ""))
    return reply.model_copy(update={"pages": pages, "notes": notes})
