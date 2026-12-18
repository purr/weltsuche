"""the paper tool: a paper's metadata and its full text, from a doi, a
pmid, a pmcid, an arxiv id or an article url: its open copy, or a copy from
a shadow library (sci-hub's mirrors, libgen, anna's archive) when the open
routes before them found none. also the copy fetch reads in place of a
paywalled or thin publisher page, or a script shell (SCRIPT_LOADED), with
open_copy.

metadata comes from the article page's own tags (citation_*, dc.*, prism.*,
json-ld), crossref, openalex, europe pmc and arxiv's api. the full text is
looked for in this order, each route that fails named in `tried` with its
reason:

  1. the article page itself, when it holds the paper (nejm's page for
     10.1056/NEJMoa1817323 carried all 47,520 characters, 2026-11-25), and
     a pub2web shell through its site reader (sites/pub2web.py)
  2. a chapter of a book on ncbi's bookshelf (a livertox record), which
     europe pmc's record names: its page there (bookshelf_chapter)
  3. the article page's citation_fulltext_html_url and citation_pdf_url
  4. openalex: best_oa_location, then the other open locations
  5. semantic scholar's openAccessPdf
  6. a pmc article's jats xml (ncbi efetch, then europe pmc), then the pmc page
  7. biorxiv and medrxiv (doi 10.1101/...): the api's latest version
  8. arxiv: the html version, then the pdf
  9. core (api.core.ac.uk): its keyless search answers 10 requests per
     window per address (x-ratelimit-limit 10, seen 2026-11-25)
 10. sci-hub (mirrors in _SCIHUB_MIRRORS): parses the page for the embedded
     pdf url, then reads that pdf
 11. libgen scientific articles (libgen.is scimag): get.php redirects to the
     file; a search fallback finds the download link when get.php answers empty
 12. anna's archive: searches by doi, reads the first item page for a
     fast_download or direct pdf link
 13. an author's copy: weltsuche's own search for "<exact title>" as pdf,
     a copy kept only when it carries the title
 14. the paper tool only: a script shell's article page as a real browser
     renders it

crossref, openalex and europe pmc are asked at once, and each route waits
only for the answers it needs: the open locations for openalex's, pmc for
a pmcid. every request goes out as a person's browser sends it. unpaywall
is not asked: its api wants an email address in every request.
"""

import asyncio
import contextvars
import json
import logging
import math
import re
import unicodedata
from dataclasses import dataclass, field
from urllib.parse import quote, unquote, urlsplit
from xml.etree import ElementTree

from curl_cffi.requests.exceptions import RequestException
from pydantic import BaseModel, Field
from selectolax.parser import HTMLParser

from . import fetch, jsonshape, net, search
from .engines.common import answer_shape, plain, query_tokens
from .engines.openalex import LIMITS as OPENALEX_LIMITS
from .engines.openalex import NAME as OPENALEX
from .engines.openalex import abstract as openalex_abstract
from .models import Page
from .sites import pub2web

log = logging.getLogger("weltsuche.papers")

# a text this long is a paper; shorter is an abstract page or a stub, unless
# its structure says it is a short paper (_short_paper). the shortest full
# papers read on 2026-11-25 had 14,000 characters (a pmc letter); an
# abstract page carries 1,500 to 6,000
FULL_TEXT_MIN_CHARS = 8000
# a short text is the paper with a reference list of REFERENCES_MIN entries
# under a heading of its own, after a body with an introduction and a
# discussion, or a body of BODY_MIN_CHARS with no abstract heading (a
# letter, a commentary): a letter of two pages read as an abstract by its
# length alone (the shortcut this replaced). an abstract page's structured
# labels (background, methods, results, conclusions) are neither
REFERENCES_MIN = 3
BODY_MIN_CHARS = 2000
_HEADING = r"^[ \t]*(?:\d{{1,2}}(?:\.\d{{1,2}})*\.?[ \t]+)?(?:{})[ \t]*:?[ \t]*$"
_REFERENCES_HEADING = re.compile(_HEADING.format("references|bibliography|literature cited|works cited|reference list"),
                                 re.I | re.M)
_INTRODUCTION = re.compile(_HEADING.format("introduction"), re.I | re.M)
_DISCUSSION = re.compile(_HEADING.format("discussion|results and discussion"), re.I | re.M)
_ABSTRACT_HEADING = re.compile(_HEADING.format("abstract|summary"), re.I | re.M)
# an entry of a reference list: numbered ("1.", "[1]", "1 ") with a year, or
# a name with its year in brackets ("Smith, J. (2019)")
_REFERENCE_ENTRY = re.compile(r"^[ \t]*(?:(?:\[\d{1,3}\]|\d{1,3}[.)]?)[ \t]+\S.*?\b(?:1[89]|20)\d\d\b"
                              r"|[A-Z][^\n]{0,120}?\((?:1[89]|20)\d\d[a-z]?\))", re.M)
# a pmc article's jats body this long is its text: a publisher that keeps its
# text out of pmc's xml leaves the front matter, or a line saying so
JATS_BODY_MIN_CHARS = 1000

# phrases of a paywall on an article page shorter than PAYWALL_MAX_CHARS:
# such a page is the abstract with an offer, however long its reference list
PAYWALL = ("purchase access", "get full access", "access through your institution", "buy article", "rent this article",
           "log in via your institution", "purchase pdf", "subscribe to read", "get access to the full",
           "to read the full-text of this research", "this is a preview of subscription content")
PAYWALL_MAX_CHARS = 30000

# the line a pub2web article page shows where its script puts the article:
# eurosurveillance's page passed as the paper with it, 15,271 characters of
# menus, abstract and references (seen live 2026-11-28). only a line of its
# own counts, as an article may mention the words; the page a browser
# renders has the line removed (camoufox, the same day)
SCRIPT_LOADED = re.compile(r"^[^\S\n]*full text loading[^\w\n]*$", re.I | re.M)

# the whole paper tool within this; fetch's own deadline bounds each read.
# 100 leaves its focus and reply room under the call's CALL_DEADLINE_S of
# 110 s (server.py; 2026-11-30)
PAPER_DEADLINE_S = 100
# the article page's read, its rescues included, within this share of
# PAPER_DEADLINE_S: a walled publisher page ran its rescues up to
# FETCH_DEADLINE_S (120 s), past the whole tool's 110 s, before crossref or
# openalex was asked (review 2026-11-27)
ARTICLE_READ_S = 40
# the paper tool waits this long for the registries still asked once it has
# the full text, for their metadata
META_WAIT_S = 5
# author copies read from the pdf search, at most
AUTHOR_COPIES = 2
# metadata kept in a reply
AUTHORS_MAX = 25
ABSTRACT_MAX_CHARS = 3000

# shadow libraries that resolve() reads directly as paper sources (routes 8-10).
# they are still excluded from the author-copy search (step 11) and from any
# url a publisher page or search result links, so they are never visited by
# accident or by an untrusted redirect.
# sci-hub.se and .st, and annas-archive.org, .se and .li, were gone from dns
# (nxdomain at dns.google, .li a parking page) on 2026-11-30; the hosts below
# resolved and answered then. each is asked at once, the first copy wins
_SCIHUB_MIRRORS = [
    "https://sci-hub.ru",
    "https://sci-hub.red",
    "https://sci-hub.box",
    "https://sci-hub.ee",
    "https://sci-hub.wf",
    "https://sci-hub.al",
]
_LIBGEN_HOST = "https://libgen.is"
_ANNAS_HOSTS = ("https://annas-archive.gl", "https://annas-archive.pk", "https://annas-archive.gd",
                "https://annas-archive.is")

# hosts excluded from the author-copy search and from links a page returns
SHADOW_HOSTS = ("sci-hub", "scihub", "libgen", "library.lol", "annas-archive", "z-lib", "zlibrary", "singlelogin",
                "booksc", "1lib", "b-ok", "pdfdrive", "freefullpdf")

# pub2web journals, whose article pages are shells (SCRIPT_LOADED): their
# article pages showed pub2web's "Full text loading..." line in a raw read
# (eurosurveillance, microbiologyresearch, aup-online, intellectdiscover,
# brepolsonline, publicationsncte and benthamdirect, seen live 2026-11-28;
# annualreviews the same day). sites/pub2web.py reads their article pages
PUB2WEB = ("eurosurveillance.org", "microbiologyresearch.org", "annualreviews.org", "aup-online.com",
           "intellectdiscover.com", "brepolsonline.net", "publicationsncte.org", "benthamdirect.com")

# publisher hosts whose article pages fetch reads with an open copy behind
# them when the page itself is paywalled, thin or a script shell
# (SCRIPT_LOADED; open_copy)
PUBLISHERS = ("doi.org", "dx.doi.org", "nejm.org", "sciencedirect.com", "link.springer.com", "onlinelibrary.wiley.com",
              "tandfonline.com", "academic.oup.com", "journals.sagepub.com", "jamanetwork.com", "thelancet.com",
              "cell.com", "nature.com", "science.org", "pubs.acs.org", "ieeexplore.ieee.org", "dl.acm.org",
              "journals.lww.com", "bmj.com", "karger.com", "thieme-connect.com", "cambridge.org",
              "iopscience.iop.org", "pnas.org", "ahajournals.org", "ascopubs.org", "aacrjournals.org",
              "acpjournals.org", "liebertpub.com", "degruyter.com", "emerald.com",
              "jci.org", "physiology.org", "pubs.rsc.org", "aip.scitation.org", "pubs.aip.org", "journals.aps.org",
              "ascelibrary.org", "worldscientific.com", "mdpi.com", "frontiersin.org", "plos.org", "elifesciences.org",
              # an abstract page, its paper read by its arxiv id (open_copy)
              "arxiv.org",
              # search hits link a pub2web article page itself, and an address the pub2web reader does not
              # take (brepols' /doi/) comes here
              *PUB2WEB)
# a pub2web table or figure page (eurosurveillance's /content/table/<doi>.t1)
# is what was asked, a table's rows: the registries were asked about its doi
# with .t1 as a paper, and the rows came back labelled a stub (2026-11-28)
_PART_PAGE = re.compile(r"/content/(?:table|figure)/", re.I)

DOI_RE = re.compile(r"\b(10\.\d{4,9}/[^\s\"'<>#?&]+)", re.I)
_ARXIV_NEW = re.compile(r"^(?:arxiv:\s*)?(\d{4}\.\d{4,5})(v\d+)?$", re.I)
_ARXIV_OLD = re.compile(r"^(?:arxiv:\s*)?([a-z-]+(?:\.[a-z]{2})?/\d{7})(v\d+)?$", re.I)
_PMCID = re.compile(r"^(?:pmcid:\s*)?(pmc\d+)$", re.I)
_PMID = re.compile(r"^(?:pmid:\s*)?(\d{1,9})$", re.I)
_ARXIV_PATH = re.compile(r"^/(?:abs|pdf|html)/(.+?)(?:\.pdf)?/?$")
_PMC_PATH = re.compile(r"/(PMC\d+)", re.I)
# a chapter's id on ncbi's bookshelf, which goes into its page's address
BOOKSHELF_ID = re.compile(r"NBK\d{1,9}")
BOOKSHELF = "https://www.ncbi.nlm.nih.gov/books/"
# what a publisher's path puts after a doi: /full, /abstract, /pdf, .pdf
_DOI_TAIL = re.compile(r"(?:/(?:full|abstract|pdf|epdf|summary|meta|references|figures)|\.pdf|[.,;:)\]])+$", re.I)

# set while the paper tool or open_copy reads: a candidate on a publisher's
# host must not start another open-copy search inside this one
_IN_PAPER = contextvars.ContextVar("weltsuche_in_paper", default=False)
# an elsevier pii in an article url: sciencedirect's /pii/S0140673620301835,
# cell's and the lancet's /PIIS0140-6736(20)30183-5 with its punctuation
_PII_IN_URL = re.compile(r"/(?:pii/|PII)([SB][0-9X()\-]{16,24})", re.I)
_PII = re.compile(r"[SB][0-9X]{16}", re.I)


class Unusable(ValueError):
    """the id or url names no paper weltsuche can look up."""


class PaperReply(BaseModel):
    """`paper`: a paper's metadata and its text. `fulltext_url` is where the
    text came from and `fulltext_via` the route that found it; without an
    open copy `text` is empty and `error` says so with the doi, and `tried`
    names every route with its reason."""
    id: str
    doi: str = ""
    pmid: str = ""
    pmcid: str = ""
    arxiv: str = ""
    title: str = ""
    authors: list[str] = Field(default_factory=list)
    journal: str = ""
    date: str = ""
    abstract: str = ""
    license: str = ""
    oa_status: str = ""
    fulltext_url: str = ""
    fulltext_via: str = ""
    notes: list[str] = Field(default_factory=list)
    tried: list[str] = Field(default_factory=list)
    error: str = ""
    chars_total: int = 0
    offset: int = 0
    chars_returned: int = 0
    truncated: bool = False
    next_offset: int | None = None
    text: str = ""


# -- ids ------------------------------------------------------------------------------

@dataclass
class Ident:
    """what was asked for: kind is doi, pmid, pmcid, arxiv or url."""
    kind: str
    value: str


def clean_doi(doi):
    """a doi as registries take it: decoded, without what a url or a
    sentence puts after it."""
    doi = unquote(doi).strip()
    while True:
        cut = _DOI_TAIL.sub("", doi)
        if cut == doi:
            return doi
        doi = cut


def doi_in(text):
    """the first doi in a text or url, cleaned; "" without one."""
    m = DOI_RE.search(text or "")
    return clean_doi(m.group(1)) if m else ""


def identify(value):
    """the Ident of a doi, pmid, pmcid, arxiv id or url; Unusable for
    anything else."""
    v = " ".join((value or "").split())
    if not v:
        raise Unusable("paper: give a doi, a pmid, a pmcid, an arxiv id or an article url")
    low = v.lower()
    for prefix in ("doi:", "https://doi.org/", "http://doi.org/", "https://dx.doi.org/", "http://dx.doi.org/", "doi.org/"):
        rest = unquote(v[len(prefix):]).strip()
        if low.startswith(prefix) and DOI_RE.match(rest):
            return Ident("doi", clean_doi(rest))
    if DOI_RE.match(v):
        return Ident("doi", clean_doi(v))
    for regex, kind in ((_ARXIV_NEW, "arxiv"), (_ARXIV_OLD, "arxiv"), (_PMCID, "pmcid"), (_PMID, "pmid")):
        m = regex.match(v)
        if m:
            return Ident(kind, m.group(1).upper() if kind == "pmcid" else m.group(1))
    if not low.startswith(("http://", "https://")):
        raise Unusable(f"paper: {v!r} is no doi (10.xxxx/...), pmid, pmcid (PMC...), arxiv id (2101.01234) or http(s) url")
    try:
        parts = urlsplit(v)
    except ValueError as e:
        # "https://[::1/" raised out of the paper tool, which never raises (tests/test_fuzz.py, 2026-11-25)
        raise Unusable(f"paper: {v!r} is no url that can be read ({e})") from None
    host = (parts.hostname or "").lower().removeprefix("www.")
    if host in ("doi.org", "dx.doi.org") and doi_in(parts.path):
        return Ident("doi", doi_in(parts.path))
    if host in ("arxiv.org", "export.arxiv.org"):
        m = _ARXIV_PATH.match(parts.path)
        if m and (_ARXIV_NEW.match(m.group(1)) or _ARXIV_OLD.match(m.group(1))):
            return Ident("arxiv", (_ARXIV_NEW.match(m.group(1)) or _ARXIV_OLD.match(m.group(1))).group(1))
    if host == "pubmed.ncbi.nlm.nih.gov" and re.fullmatch(r"/\d+/?", parts.path):
        return Ident("pmid", parts.path.strip("/"))
    if host in ("pmc.ncbi.nlm.nih.gov", "ncbi.nlm.nih.gov", "europepmc.org") and _PMC_PATH.search(parts.path):
        return Ident("pmcid", _PMC_PATH.search(parts.path).group(1).upper())
    if host == "europepmc.org" and re.fullmatch(r"/(?:article|abstract)/MED/\d+/?", parts.path, re.I):
        return Ident("pmid", parts.path.rstrip("/").rsplit("/", 1)[1])
    return Ident("url", v)


def pmcid(value):
    """a pmcid as PMC and its digits: openalex gives the digits alone."""
    digits = re.sub(r"(?i)^pmc", "", (value or "").strip())
    return f"PMC{digits}" if digits.isdigit() else ""


def shadow(url):
    host = (urlsplit(url).hostname or "").lower()
    return any(s in host for s in SHADOW_HOSTS)


def publisher(url):
    host = (urlsplit(url).hostname or "").lower()
    return any(host == p or host.endswith("." + p) for p in PUBLISHERS)


# -- the article page's own metadata ------------------------------------------------

def _scholarly(obj):
    """the json-ld objects that describe an article, nested @graph included."""
    if isinstance(obj, list):
        for o in obj:
            yield from _scholarly(o)
    elif isinstance(obj, dict):
        kinds = obj.get("@type")
        kinds = kinds if isinstance(kinds, list) else [kinds]
        if any(isinstance(k, str) and ("Article" in k or k == "ScholarlyArticle") for k in kinds):
            yield obj
        if "@graph" in obj:
            yield from _scholarly(obj["@graph"])


def _ld_name(value):
    if isinstance(value, dict):
        # a name given as an array (schema.org allows one) reached the reply's
        # authors as a list and raised a ValidationError out of the paper tool
        value = value.get("name")
    return value if isinstance(value, str) else ""


def page_meta(html):
    """the article's metadata from a page's head: highwire's citation_*
    tags (google scholar's), dublin core, prism and json-ld. keys: title,
    authors, journal, date, doi, pmid, arxiv, abstract, license, pdf_url,
    fulltext_url; missing ones absent."""
    tree = HTMLParser(html[:600_000])
    tags = {}
    for m in tree.css("meta[name], meta[property]"):
        name = (m.attributes.get("name") or m.attributes.get("property") or "").strip().lower()
        content = (m.attributes.get("content") or "").strip()
        if name and content:
            tags.setdefault(name, []).append((content, (m.attributes.get("scheme") or "").lower()))

    def first(*names):
        return next((tags[n][0][0] for n in names if n in tags), "")

    meta = {"title": first("citation_title", "dc.title", "og:title"),
            "authors": [c for c, _ in tags.get("citation_author") or tags.get("dc.creator") or []],
            "journal": first("citation_journal_title", "prism.publicationname", "citation_conference_title"),
            "date": first("citation_publication_date", "citation_date", "dc.date", "citation_online_date",
                          "prism.publicationdate"),
            "doi": clean_doi(first("citation_doi", "prism.doi", "dc.identifier.doi")).removeprefix("doi:"),
            "pmid": first("citation_pmid"), "arxiv": first("citation_arxiv_id"),
            "abstract": first("citation_abstract", "dc.description"),
            "license": first("dc.rights", "citation_license"),
            "pdf_url": first("citation_pdf_url"), "fulltext_url": first("citation_fulltext_html_url")}
    if not meta["doi"]:
        meta["doi"] = next((doi_in(c) for c, scheme in tags.get("dc.identifier") or []
                            if scheme == "doi" or doi_in(c)), "")
    for script in tree.css('script[type="application/ld+json"]'):
        try:
            data = jsonshape.read(script.text() or "")
        except ValueError:
            continue
        for art in _scholarly(data):
            authors = art.get("author") or []
            authors = authors if isinstance(authors, list) else [authors]
            found = {"title": _ld_name(art.get("headline")) or _ld_name(art.get("name")),
                     "authors": [a for a in (_ld_name(x) for x in authors) if a],
                     "journal": _ld_name(art.get("isPartOf")) or _ld_name(art.get("publisher")),
                     "date": art.get("datePublished") or "",
                     "doi": doi_in(json.dumps(art.get("identifier") or art.get("sameAs") or art.get("@id") or "")),
                     "abstract": art.get("abstract") or art.get("description") or "",
                     "license": _ld_name(art.get("license"))}
            for k, v in found.items():
                # a list only for the authors: a datePublished given as an array
                # raised a ValidationError out of the paper tool (2026-11-28)
                if v and isinstance(v, list if k == "authors" else str) and not meta.get(k):
                    meta[k] = v
    return {k: v for k, v in meta.items() if v}


# -- requests ---------------------------------------------------------------------------

class RouteFailed(Exception):
    """a route answered, but not with what it was asked for. `passing`: for
    a reason a later try may not meet (a rate limit, a server's fault, the
    network), so a search it left empty is not kept as a definite none."""

    def __init__(self, message, passing=False):
        super().__init__(message)
        self.passing = passing


# a page's error a later try may not meet: a rate limit, a server's fault,
# the network, a deadline (fetch's wording, and _send's)
_PASSING = re.compile(r"^(?:http (?:429|5\d\d)\b|network error|timed out|rate limited|resting \d)")


async def _send(rt, url, params=None, **send):
    """one api request through the fetch session, spaced per host unless
    `send` names its bucket (and gap, spaced): the response, whatever its
    status; RouteFailed for a refusal, a wall, a rest or the network."""
    try:
        return await rt.http.request("fetch", "GET", url, lang="en", document=False, check=False, params=params,
                                     **{"bucket": f"fetch:{urlsplit(url).hostname}", **send})
    except net.UnsafeUrl as e:
        raise RouteFailed(f"refused: {e}") from e
    except net.Blocked as e:
        # net.Http.request raises Blocked for a toll it cannot pay, whatever
        # check says: it raised out of resolve and open_copy (2026-11-28)
        raise RouteFailed(f"blocked: {e}") from e
    except net.Resting as e:
        # the bucket's breaker opened while this request waited for its slot
        raise RouteFailed(str(e), passing=True) from e
    except RequestException as e:
        raise RouteFailed(f"network error: {net.describe(e)}", passing=True) from e


def _answer(resp, as_json=True):
    """the json object of an api's answer, or its text; RouteFailed for
    anything else."""
    if resp.status_code != 200:
        raise RouteFailed(f"http {resp.status_code}", passing=resp.status_code == 429 or resp.status_code >= 500)
    if not as_json:
        return resp.text
    try:
        out = resp.json()
    except ValueError as e:
        raise RouteFailed(f"http 200 but not json ({resp.headers.get('content-type') or 'no content type'})") from e
    if not isinstance(out, dict):
        raise RouteFailed(f"answered a json {type(out).__name__}, not an object")
    return out


async def _get(rt, url, params=None, as_json=True, **send):
    """one api request through the fetch session, spaced per host: the json,
    or the text; RouteFailed with its reason for anything else."""
    return _answer(await _send(rt, url, params, **send), as_json)


def _rest_s(rt, retry_after):
    """how long a 429 rests its bucket: the server's own number, else
    BREAKER_RATE_LIMIT_S, at most BREAKER_BLOCK_S, as engines.run rests an
    engine."""
    rest = retry_after if retry_after is not None else rt.config.BREAKER_RATE_LIMIT_S
    return min(rest, rt.config.BREAKER_BLOCK_S)


# -- metadata from the registries --------------------------------------------------

def _crossref_date(item):
    for key in ("published-print", "published-online", "issued", "created"):
        parts = ((item.get(key) or {}).get("date-parts") or [[]])[0] or []
        if parts and all(isinstance(p, int) for p in parts):
            return "-".join(f"{p:02d}" for p in parts)
    return ""


def crossref_meta(item):
    authors = [a.get("name") or " ".join(p for p in (a.get("given"), a.get("family")) if p)
               for a in item.get("author") or []]
    lic = next((x.get("URL") for x in item.get("license") or [] if x.get("content-version") in ("vor", "am")),
               (item.get("license") or [{}])[0].get("URL") if item.get("license") else "")
    return {"title": plain(" ".join((item.get("title") or [""])[:1])), "authors": [a for a in authors if a],
            "journal": plain(" ".join((item.get("container-title") or [""])[:1])), "date": _crossref_date(item),
            "doi": item.get("DOI") or "", "abstract": plain(item.get("abstract") or ""), "license": lic or ""}


def openalex_meta(w):
    ids = w.get("ids") or {}
    loc = w.get("primary_location") or {}
    best = w.get("best_oa_location") or {}
    # an authorship without a name came through as "" ("A, , C"), which
    # crossref_meta drops (review 2026-11-27)
    names = ((a.get("author") or {}).get("display_name") for a in w.get("authorships") or [])
    return {"title": plain(w.get("title") or w.get("display_name") or ""),
            "authors": [n for n in names if n],
            "journal": (loc.get("source") or {}).get("display_name") or "", "date": w.get("publication_date") or "",
            "doi": (w.get("doi") or "").removeprefix("https://doi.org/"),
            "pmid": (ids.get("pmid") or "").rstrip("/").rsplit("/", 1)[-1] if ids.get("pmid") else "",
            "pmcid": pmcid((ids.get("pmcid") or "").rstrip("/").rsplit("/", 1)[-1]),
            "abstract": openalex_abstract(w.get("abstract_inverted_index")),
            "license": best.get("license") or loc.get("license") or "",
            "oa_status": (w.get("open_access") or {}).get("oa_status") or ""}


def openalex_links(w):
    """(label, url) of openalex's open copies: the best location first, its
    pdf before its landing page, then every other open location."""
    out = []
    locs = [w.get("best_oa_location") or {}] + [l for l in w.get("locations") or [] if l.get("is_oa")]
    for i, loc in enumerate(locs):
        name = (loc.get("source") or {}).get("display_name") or urlsplit(loc.get("landing_page_url") or "").hostname or "?"
        label = "openalex best_oa_location" if i == 0 else f"openalex location ({name})"
        for key in ("pdf_url", "landing_page_url"):
            if loc.get(key):
                out.append((f"{label} {key}", loc[key]))
    return out


def europepmc_meta(r):
    names = [a.strip() for a in (r.get("authorString") or "").rstrip(".").split(",") if a.strip()]
    journal = ((r.get("journalInfo") or {}).get("journal") or {}).get("title") or r.get("journalTitle") or ""
    # a chapter of a book on ncbi's bookshelf: livertox's hydrocodone (pmid
    # 31644010) has bookid NBK548700 (2026-11-29), which goes into an address
    shelf = r.get("bookid")
    return {"title": plain(r.get("title") or "").rstrip("."), "authors": names, "journal": journal,
            "date": r.get("firstPublicationDate") or r.get("pubYear") or "", "doi": r.get("doi") or "",
            "pmid": r.get("pmid") or "", "pmcid": pmcid(r.get("pmcid") or ""),
            "abstract": plain(r.get("abstractText") or ""), "license": r.get("license") or "",
            "bookshelf": shelf if isinstance(shelf, str) and BOOKSHELF_ID.fullmatch(shelf) else ""}


_ATOM = {"a": "http://www.w3.org/2005/Atom", "arxiv": "http://arxiv.org/schemas/atom"}


def arxiv_meta(xml):
    try:
        entry = ElementTree.fromstring(xml).find("a:entry", _ATOM)
    except ElementTree.ParseError as e:
        raise RouteFailed(f"arxiv: not an atom feed ({e})") from e
    if entry is None or "/api/errors" in entry.findtext("a:id", "", _ATOM):
        raise RouteFailed("arxiv: no such id")
    return {"title": " ".join(entry.findtext("a:title", "", _ATOM).split()),
            "authors": [a.findtext("a:name", "", _ATOM) for a in entry.findall("a:author", _ATOM)],
            "journal": "arXiv" + (f" · {entry.findtext('arxiv:journal_ref', '', _ATOM)}"
                                  if entry.findtext("arxiv:journal_ref", "", _ATOM) else ""),
            "date": entry.findtext("a:published", "", _ATOM)[:10],
            "doi": entry.findtext("arxiv:doi", "", _ATOM).strip(),
            "abstract": " ".join(entry.findtext("a:summary", "", _ATOM).split())}


def merge(*metas):
    """one metadata dict: each field from the first source that has it."""
    out = {}
    for m in metas:
        for k, v in (m or {}).items():
            if v and not out.get(k):
                out[k] = v
    return out


# -- full text: jats --------------------------------------------------------------------

def _tag(el):
    return el.tag.rsplit("}", 1)[-1] if isinstance(el.tag, str) else ""


def _squash(el):
    return " ".join("".join(el.itertext()).split())


def _row(tr):
    """a table row as one line, its cells between bars."""
    return "| " + " | ".join(_squash(c) for c in tr if _tag(c) in ("th", "td")) + " |"


def jats_parts(xml):
    """(front, body) of a jats article (pmc's xml) as text: the front its
    title and abstract, the body each section's title and paragraphs, each
    table a line a row with its footnotes, and the acknowledgements;
    references, figures' images and the metadata block left out."""
    try:
        root = ElementTree.fromstring(xml)
    except ElementTree.ParseError as e:
        raise RouteFailed(f"not jats xml ({e})") from e
    # a <break/> parts two lines of a cell: "SARS-CoV.<break/>Use 100 nM" read "SARS-CoV.Use 100 nM"
    for el in root.iter():
        if _tag(el) == "break":
            el.tail = " " + (el.tail or "")
    front, body = [], []

    def walk(el, out):
        for child in el:
            tag = _tag(child)
            if tag in ("title", "p"):
                line = _squash(child)
                if line:
                    out.append(line)
            elif tag == "table":
                # a table's caption alone came out: pmc's xml of a primer paper read as the
                # paper without its primers (PMC6988269, 2026-11-28)
                rows = [_row(tr) for tr in child.iter() if _tag(tr) == "tr"]
                if rows:
                    out.append("\n".join(rows))
            elif tag in ("sec", "abstract", "trans-abstract", "boxed-text", "list", "list-item", "fig", "table-wrap",
                         "caption", "statement", "disp-quote", "app", "app-group", "ack", "alternatives",
                         "table-wrap-foot", "fn-group", "fn"):
                walk(child, out)

    title = root.find(".//front//article-title")
    if title is not None:
        front.append(_squash(title))
    for abstract in root.findall(".//front//abstract"):
        front.append("Abstract")
        walk(abstract, front)
    main = root.find(".//body")
    if main is not None:
        walk(main, body)
    back = root.find(".//back")
    if back is not None:
        for ack in back.findall("ack"):
            walk(ack, body)
    return "\n\n".join(front), "\n\n".join(body)


def jats_text(xml):
    """a jats article (pmc's xml) as text: its front, then its body
    (jats_parts)."""
    return "\n\n".join(part for part in jats_parts(xml) if part)


async def pmc_jats(rt, pmc, failed, spaced=True, europe=True):
    """(label, front, body) of the pmc article `pmc` from its jats xml:
    ncbi's efetch first (0.4 s), europe pmc's fullTextXML second (28 s for
    one article and a 500 after 12 s for another, 2026-11-28); None when
    neither holds its body, each failure handed to failed(line, passing).
    `spaced=False` for efetch asked right after a request to its host (a
    pubmed record's read), which would wait the host's whole gap;
    `europe=False` for efetch alone (the pmc page's reader, which the
    paper tool reads after both failed)."""
    sources = [("pmc jats xml (ncbi efetch)", "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi",
                {"db": "pmc", "id": pmc.removeprefix("PMC")}, spaced)]
    if europe:
        sources.append(("europe pmc full text (jats xml)",
                        f"https://www.ebi.ac.uk/europepmc/webservices/rest/{pmc}/fullTextXML", None, True))
    for label, url, params, in_turn in sources:
        try:
            front, body = await asyncio.to_thread(jats_parts, await _get(rt, url, params, as_json=False,
                                                                         spaced=in_turn))
        except RouteFailed as e:
            failed(f"{label}: {pmc}: {e}", e.passing)
            continue
        if len(body) >= JATS_BODY_MIN_CHARS:
            return label, front, body
        # a publisher that keeps its text out of pmc's xml leaves the front matter only
        failed(f"{label}: {pmc}: thin, {len(body)} characters past its title and abstract", False)
    return None


# -- full text: ncbi's bookshelf -------------------------------------------------------

# a bookshelf page's block of text is read a line per heading, paragraph and
# list item; what a reader is not shown is left out
_SHELF_LINES = frozenset(("h1", "h2", "h3", "h4", "h5", "h6", "p", "li", "dt", "dd", "caption"))
_SHELF_SKIP = frozenset(("script", "style", "noscript", "img", "button", "form", "input", "select"))


def _shelf_words(node):
    return " ".join(node.text(deep=True, separator="").split())


def bookshelf_text(html):
    """the chapter an ncbi bookshelf page holds: the block it marks as its
    text (itemprop="text"), each heading, paragraph and list item a
    paragraph, each table a line a row; "" when the page has no such block
    (a check for robots in its place). around that block the page is the
    bookshelf's: the book's citation before it, "Similar articles", the
    pubchem links and the reader's recent activity after it (NBK548700,
    its archived page of 2026-05-09)."""
    body = HTMLParser(html).css_first('[itemprop="text"]')
    if body is None:
        return ""
    out = []

    def walk(node):
        for child in node.iter():
            style = (child.attributes.get("style") or "").replace(" ", "").lower()
            if child.tag in _SHELF_SKIP or "display:none" in style:
                continue
            if child.tag == "table":
                rows = ["| " + " | ".join(_shelf_words(c) for c in tr.iter() if c.tag in ("th", "td")) + " |"
                        for tr in child.css("tr")]
                if rows:
                    out.append("\n".join(rows))
            elif child.tag in _SHELF_LINES:
                line = _shelf_words(child)
                if line:
                    out.append(line)
            else:
                walk(child)

    walk(body)
    return "\n\n".join(out)


async def bookshelf_chapter(read, shelf):
    """(text, the address it was read from, the read's notes) of the chapter
    `shelf` (NBK548700) on ncbi's bookshelf: its page's html, read by
    read(url) as a Page, through bookshelf_text. RouteFailed, passing for a
    reason a later try may not meet, when the page fails or holds no
    chapter. e-utilities have no text of it (efetch db=books answers the
    ids alone). the page answered weltsuche, curl and the jina reader with
    a recaptcha check, and an hour later a new session with the chapter; the
    wayback machine's copy of 2026-10-04 was the check, the one of
    2026-05-09 the chapter (seen 2026-11-29)."""
    url = f"{BOOKSHELF}{shelf}/"
    try:
        page = await read(url)
    except Exception as e:  # the read's own failure, a route's like any other (as in _Reader.take), logged
        log.exception("papers: reading %s", url)
        raise RouteFailed(f"{url}: {net.bug(e)}") from e
    if page.error:
        raise RouteFailed(f"{url}: {page.error}", _PASSING.match(page.error) is not None)
    text = await asyncio.to_thread(bookshelf_text, page.text)
    if not text:
        raise RouteFailed(f"{page.via or url}: no chapter in the page ({len(page.text):,} characters of html)")
    return text, page.via or url, page.notes


# -- the search ----------------------------------------------------------------------

@dataclass
class Found:
    """what resolve found: the merged metadata, the text and where it came
    from, notes and every failed route; `step` the route being asked, which
    a timeout's reply names. `passing`: a route or a registry failed for a
    reason a later try may not meet. `shell`: the article page's address when
    it was a script shell (SCRIPT_LOADED). `shadows`: the shadow libraries
    were asked (they take a doi)."""
    meta: dict = field(default_factory=dict)
    text: str = ""
    source: str = ""
    route: str = ""
    kind: str = ""
    notes: list = field(default_factory=list)
    tried: list = field(default_factory=list)
    step: str = ""
    passing: bool = False
    shell: str = ""
    shadows: bool = False

    def none_found(self):
        """what a search that ended without the text found, for its reply."""
        if self.shadows:
            return "no open copy, and no shadow library had one"
        return "no open copy, and with no doi known no shadow library was asked"

    def fail(self, line, passing=False):
        self.tried.append(line)
        self.passing = self.passing or passing


def _short_paper(text):
    """whether a text too short to be a paper by its length is one by its
    structure: a reference list (REFERENCES_MIN entries under a heading)
    after an introduction and a discussion, or after BODY_MIN_CHARS of a body
    with no abstract heading."""
    heads = list(_REFERENCES_HEADING.finditer(text))
    if not heads:
        return False
    body, references = text[:heads[-1].start()], text[heads[-1].end():]
    if len(_REFERENCE_ENTRY.findall(references)) < REFERENCES_MIN:
        return False
    if _INTRODUCTION.search(body) and _DISCUSSION.search(body):
        return True
    return len(body) >= BODY_MIN_CHARS and not _ABSTRACT_HEADING.search(body)


def paywalled(text):
    """the reason an article page is no full text, or ""."""
    if len(text) < FULL_TEXT_MIN_CHARS and not _short_paper(text):
        return f"thin: {len(text)} characters, an abstract page or a stub"
    low = text[:PAYWALL_MAX_CHARS].lower()
    if len(text) < PAYWALL_MAX_CHARS:
        offer = next((p for p in PAYWALL if p in low), "")
        if offer:
            return f"paywalled: the page offers {offer!r}"
    loading = SCRIPT_LOADED.search(text)
    if loading:
        return f"a shell: the page says {loading.group(0).strip()!r} where its script puts the article"
    return ""


_NOT_WORD = re.compile(r"[\W_]+")
# the head of a copy its title must be in, and the title words compared
TITLE_HEAD_CHARS = 2500
TITLE_WORDS = 8


def _words_of(text):
    # nfkc: a pdf's ligatures (the "ﬁ" of "ﬁcult") as the letters they are
    return _NOT_WORD.sub(" ", unicodedata.normalize("NFKC", text).lower()).split()


def carries_title(text, title):
    """whether a copy found by search is this paper: its title, word for
    word (the first TITLE_WORDS words), at the head of the copy. most of the
    title's words anywhere in the first pages took a paper that cites it in
    its opening lines for the paper itself (2026-11-25)."""
    words = _words_of(title or "")[:TITLE_WORDS]
    if len(words) < 3:
        return False
    return f" {' '.join(words)} " in f" {' '.join(_words_of(text[:TITLE_HEAD_CHARS]))} "


class _Reader:
    """reads candidate pages, once each, and records why each failed."""

    def __init__(self, read, found):
        self.read, self.found, self.seen = read, found, set()

    def key(self, url):
        p = urlsplit(url)
        return (p.netloc.lower().removeprefix("www."), p.path.rstrip("/"), p.query)

    async def take(self, label, url, check_title=False, rescue=False, shadow_ok=False):
        """True when `url` held the full text, which then is in found.
        `rescue`: with fetch's rescues, for a route worth their time.
        `shadow_ok`: allow shadow library hosts (used by the deliberate
        shadow routes in resolve(); never set by the author-copy search)."""
        # an api's object in place of its url, or a url urlsplit refuses
        # ("https://[::1/x.pdf"), raised out of the whole paper read
        # (tests/test_fuzz.py, 2026-11-25)
        if not isinstance(url, str) or not url.startswith(("http://", "https://")):
            return False
        if net.holds_onion(url):
            # an onion address an api or a page names went to fetch, which read
            # it through tor, starting tor for an address nobody asked for
            # (review 2026-11-27); not named here, as vet_url names none
            self.found.tried.append(f"{label}: refused, an onion address, read through tor only when it is asked "
                                    f"for itself")
            return False
        try:
            k, refused = self.key(url), (False if shadow_ok else shadow(url))
        except ValueError:
            self.found.tried.append(f"{label}: {url[:200]}: not a url that can be read")
            return False
        if refused:
            self.found.tried.append(f"{label}: {url}: refused, a shadow library")
            return False
        if k in self.seen:
            return False
        self.seen.add(k)
        try:
            page = await self.read(url, rescue)
        except Exception as e:  # one route's failure; the others go on, logged with its traceback
            log.exception("papers: reading %s", url)
            self.found.tried.append(f"{label}: {url}: {net.bug(e)}")
            return False
        if page.error:
            # a shadow library's mirror fails on the network on most days: counted, it kept every search
            # without a copy from the cache
            self.found.fail(f"{label}: {url}: {page.error}", not shadow_ok and _PASSING.match(page.error) is not None)
            return False
        why = paywalled(page.text)
        if why:
            self.found.tried.append(f"{label}: {url}: {why}")
            return False
        if check_title and not carries_title(page.text, self.found.meta.get("title")):
            self.found.tried.append(f"{label}: {url}: not this paper (its title is not in the copy's first pages)")
            return False
        self.found.text, self.found.source, self.found.route, self.found.kind = page.text, page.via or page.url, label, page.kind
        self.found.notes.extend(page.notes)
        return True


async def _extracted_article(html, url):
    """an article page's html as fetch extracts it, a Page: in fetch's
    extraction worker, killed at its bound like every page fetch reads
    (fetch._extracted). in a thread of the server a page whose extraction
    runs away held it past every deadline (review 2026-11-28)."""
    return await fetch._extracted(url, url, 200, "text/html; charset=utf-8", html.encode("utf-8", "replace"), "", False)


def _meta_of(found, label, read, data):
    """`read`(data), the metadata of one source's answer: None without one,
    and None with a note when the answer has another shape than its api
    documents. a europe pmc authorString that was an object raised out of
    the whole paper read (tests/test_fuzz.py, 2026-11-25)."""
    if not data:
        return None
    try:
        with answer_shape(RouteFailed):
            meta = read(data)
            wrong = next((k for k, v in meta.items() if not isinstance(v, str)
                          and not (isinstance(v, list) and all(isinstance(x, str) for x in v))), None)
            if wrong:
                raise RouteFailed(f"the answer has another shape than its api documents ({wrong} is a json "
                                  f"{type(meta[wrong]).__name__})")
            return meta
    except RouteFailed as e:
        found.notes.append(f"metadata: {label}: {e}")
        return None


def _open_locations(found, openalex):
    """openalex_links of an openalex answer; [] and the reason in `tried`
    when it has none, or when the answer has another shape."""
    try:
        with answer_shape(RouteFailed):
            links = openalex_links(openalex)
            if not links:
                found.tried.append(f"openalex: no open location ({(openalex.get('open_access') or {}).get('oa_status') or 'closed'})")
            return links
    except RouteFailed as e:
        found.tried.append(f"openalex: {e}")
        return []


async def _meta_step(found, label, work):
    try:
        return await work
    except RouteFailed as e:
        found.notes.append(f"metadata: {label}: {e}")
        found.passing = found.passing or e.passing
    except Exception as e:  # metadata from one source; the others go on, logged with its traceback
        log.exception("papers: %s", label)
        found.notes.append(f"metadata: {label}: {net.bug(e)}")
    return None


async def _europepmc(rt, query):
    data = await _get(rt, "https://www.ebi.ac.uk/europepmc/webservices/rest/search",
                      {"query": query, "format": "json", "resultType": "core", "pageSize": 1})
    # a record that is no object raised out of resolve, which reads its doi
    # before _meta_of checks its shape (2026-11-28)
    with answer_shape(RouteFailed):
        results = (data.get("resultList") or {}).get("result") or []
        if not results:
            raise RouteFailed(f"no record for {query}")
        if not isinstance(results[0], dict):
            raise RouteFailed(f"the answer has another shape than its api documents (its record is a json "
                              f"{type(results[0]).__name__})")
        return results[0]


# a work's lookup waits in the openalex engine's queue and rests with its
# breaker (OPENALEX): a research call's doi lookups went out beside its
# openalex searches, and openalex answered 429 (2026-11-28). one a second:
# a lookup costs nothing of the day's budget, only the per-second limits
# apply to it (endpoint_costs_usd singleton 0, help.openalex.org/api/
# authentication, read 2026-11-28)
OPENALEX_GAP_S = 1.0
# the queue a lookup goes out in while the engine rests for a limit of its
# searches alone (OPENALEX_SEARCH_LIMITS), rested by the lookups' own 429
OPENALEX_LOOKUPS = "fetch:api.openalex.org"
# the engine's rests for limits that hold for its searches alone, in the
# engine's words (engines/openalex.py): the day's budget, which a lookup
# costs none of (x-ratelimit-credits-used 0, x-ratelimit-remaining as before
# it, seen live 2026-11-28), the per-second limits of heavy searches, and the
# 429 without a reason that keyless searches get while openalex's search is
# under heavy load (help.openalex.org/api/errors, read 2026-11-28); a work's
# lookup 4 s after such a search's 429 got a 200 (2026-11-28). the limit of
# every request, requests_per_second, rests the lookups with the searches
OPENALEX_SEARCH_LIMITS = (*(OPENALEX_LIMITS[k] for k in ("daily_budget", "broad_boolean_query", "wide_or_filter",
                                                        "semantic_search")),
                          "while its search is under heavy load")


async def _openalex(rt, key):
    breakers = rt.http.breakers
    is_open, reason, left = await breakers.status(OPENALEX)
    # net rests the bucket itself once a lookup's answer says the credits are spent (net.quota_rest), under its
    # own words: that is the day's budget too, and lookups cost none of it
    own = is_open and (reason.startswith(net.QUOTA_SPENT) or any(limit in reason for limit in OPENALEX_SEARCH_LIMITS))
    if is_open and not own:
        raise RouteFailed(f"resting {left}s with the openalex engine: {reason}", passing=True)
    queue = OPENALEX_LOOKUPS if own else OPENALEX
    own_key = rt.config.OPENALEX_API_KEY
    # a key of one's own lifts the keyless budget the engine shares (engines/openalex.py)
    resp = await _send(rt, f"https://api.openalex.org/works/{key}", gap=OPENALEX_GAP_S, bucket=queue,
                       extra_headers={"Authorization": f"Bearer {own_key}"} if own_key else None)
    if resp.status_code == 429:
        # the queue it went out in rests: the engine's, or the lookups' own while the engine rests for its searches
        await breakers.open(queue, _rest_s(rt, net.retry_after_s(resp.headers.get("retry-after"))),
                            "http 429 from api.openalex.org, to a paper's lookup")
    return _answer(resp)


# core's keyless api: 10 requests a minute and 100 a day for an address
# (api.core.ac.uk/docs/v3, read 2026-11-28; x-ratelimit-limit 10 seen
# 2026-11-25). a batch of papers rests it once x-ratelimit-remaining is 0,
# until its x-ratelimit-retry-after (an iso time) or for a window, before
# the 429
CORE_BUCKET = "fetch:api.core.ac.uk"
CORE_WINDOW_S = 60


async def _core(rt, doi):
    breakers = rt.http.breakers
    is_open, reason, left = await breakers.status(CORE_BUCKET)
    if is_open:
        raise RouteFailed(f"resting {left}s: {reason}", passing=True)
    resp = await _send(rt, "https://api.core.ac.uk/v3/search/works/", {"q": f'doi:"{doi}"', "limit": 3})
    if resp.status_code == 429:
        # a spent window on a 200 is rested by net's quota reader before the 429 comes; a 429 rests the
        # window core names (x-ratelimit-retry-after), else its documented minute
        rest = net.quota_rest(resp.headers)
        await breakers.open(CORE_BUCKET, _rest_s(rt, math.ceil(rest[0]) if rest else CORE_WINDOW_S),
                            "http 429 from api.core.ac.uk")
    return _answer(resp)


async def _crossref(rt, doi):
    return (await _get(rt, f"https://api.crossref.org/works/{quote(doi, safe='/')}")).get("message") or {}


def pii_in(url):
    """the elsevier pii an article url names, as crossref keeps it
    (S0140673620301835); "" without one."""
    m = _PII_IN_URL.search(url or "")
    pii = re.sub(r"[()\-]", "", m.group(1)).upper() if m else ""
    return pii if _PII.fullmatch(pii) else ""


async def _doi_of_pii(rt, pii):
    """the doi crossref holds for an elsevier pii: elsevier deposits it as
    the work's alternative-id (S0140673620301835 gave 10.1016/s0140-6736(20)
    30183-5, 2026-11-26). RouteFailed when crossref names none."""
    data = await _get(rt, "https://api.crossref.org/works", {"filter": f"alternative-id:{pii}", "rows": 2,
                                                             "select": "DOI"})
    # an item that was a bare string raised AttributeError out of resolve and
    # open_copy, and fetch answered with an internal error (2026-11-28)
    with answer_shape(RouteFailed):
        dois = {clean_doi(i.get("DOI") or "") for i in (data.get("message") or {}).get("items") or ()} - {""}
    if len(dois) != 1:
        raise RouteFailed(f"crossref holds {len(dois) or 'no'} works for the pii {pii}")
    return dois.pop()


async def _arxiv(rt, arxiv_id):
    return arxiv_meta(await _get(rt, "https://export.arxiv.org/api/query", {"id_list": arxiv_id}, as_json=False))


class _Registries:
    """crossref, openalex and europe pmc asked at once: each route waits for
    the answers it needs only, and found.meta is merged anew from what came
    (crossref first, then openalex, europe pmc, the arxiv api, the page's
    tags, what a route found). waiting for all three held an open copy back
    25 s behind a slow europe pmc search after openalex had named it
    (2026-11-28)."""

    def __init__(self, found, ids, asks, others, epmc=None):
        self.found, self.ids, self.others, self.extra = found, ids, others, {}
        self.metas = {"europe pmc": _meta_of(found, "europe pmc", europepmc_meta, epmc)}
        self.answers = {}
        self.reads = {name: read for name, (read, _) in asks.items()}
        self.tasks = {name: asyncio.ensure_future(_meta_step(found, name, work)) for name, (_, work) in asks.items()}
        self._merge()

    def pending(self, *names):
        return [name for name in (names or list(self.tasks)) if name in self.tasks]

    async def wait(self, *names):
        """the answers of `names`, every registry's without, merged."""
        for name in self.pending(*names):
            self.answers[name] = await self.tasks[name]
            del self.tasks[name]
            self.metas[name] = _meta_of(self.found, name, self.reads[name], self.answers[name])
        self._merge()

    def add(self, **meta):
        """metadata a route found (biorxiv's licence), kept through later merges."""
        self.extra.update(meta)
        self._merge()

    def _merge(self):
        m = self.metas
        self.found.meta = merge(self.ids, m.get("crossref"), m.get("openalex"), m.get("europe pmc"), *self.others,
                                self.extra)
        self.found.meta["doi"] = clean_doi(self.found.meta.get("doi") or "")

    def close(self):
        """the answers that came meanwhile merged, the registries still
        asked cancelled."""
        for name, task in list(self.tasks.items()):
            if task.done() and not task.cancelled():
                del self.tasks[name]
                self.answers[name] = task.result()
                self.metas[name] = _meta_of(self.found, name, self.reads[name], self.answers[name])
            else:
                task.cancel()
        self._merge()


async def resolve(rt, ident, read, read_raw=None, skip=(), found=None):
    """the metadata and, where one is open, the full text of the paper
    `ident` names. `read(url, rescue, raw=False)` reads a candidate as a
    Page (raw: its html, which the shadow libraries' pages are parsed in),
    `read_raw(url)` an article page's html (None: the article page is not
    read, open_copy has read it); `skip` names urls already read. never
    raises for a route's failure: each lands in `tried`. `found` is filled
    as the routes answer, so a caller's timeout keeps what came back before
    it. the paper tool (read_raw) waits for every registry's metadata for
    its reply; open_copy only for what the routes need."""
    found = Found() if found is None else found
    reader = _Reader(read, found)
    reader.seen.update(reader.key(u) for u in skip if u)
    ids = {"doi": "", "pmid": "", "pmcid": "", "arxiv": ""}
    if ident.kind in ids:
        ids[ident.kind] = ident.value
    # the ids as they are found, until the merge below: a timeout's reply
    # carried no doi, even for a doi asked for (review 2026-11-27)
    found.meta = ids
    page_info = {}

    # 1. the article page: an url, or the doi's landing page
    if read_raw is not None and ident.kind in ("url", "doi"):
        page_info = await _article_page(found, reader, ident, ids, read_raw)

    # an elsevier article url names its pii only, and its page is often walled
    pii = pii_in(ident.value) if ident.kind == "url" and not ids["doi"] else ""
    if pii:
        found.step = "crossref (the doi of the elsevier pii)"
        try:
            ids["doi"] = await _doi_of_pii(rt, pii)
        except RouteFailed as e:
            found.fail(f"crossref (the doi of the elsevier pii): {e}", e.passing)

    # 2. the ids the others give: europe pmc maps pmid and pmcid to the doi, arxiv's api its own
    epmc = arxiv = None
    if ids["pmid"] or ids["pmcid"]:
        q = f"EXT_ID:{ids['pmid']} AND SRC:MED" if ids["pmid"] else f"PMCID:{ids['pmcid']}"
        found.step = "europe pmc (the ids)"
        epmc = await _meta_step(found, "europe pmc", _europepmc(rt, q))
        if epmc:
            ids["doi"] = ids["doi"] or epmc.get("doi") or ""
    if ids["arxiv"]:
        found.step = "arxiv's api"
        arxiv = await _meta_step(found, "arxiv api", _arxiv(rt, ids["arxiv"]))
        if arxiv:
            ids["doi"] = ids["doi"] or arxiv.get("doi") or ""

    # 3. the registries by doi (or by pmid when no doi is known), all at once
    asks = {}
    if ids["doi"]:
        asks["crossref"] = (crossref_meta, _crossref(rt, ids["doi"]))
        asks["openalex"] = (openalex_meta, _openalex(rt, f"doi:{ids['doi']}"))
        if epmc is None and not ids["arxiv"]:
            asks["europe pmc"] = (europepmc_meta, _europepmc(rt, f'DOI:"{ids["doi"]}"'))
    elif ids["pmid"]:
        asks["openalex"] = (openalex_meta, _openalex(rt, f"pmid:{ids['pmid']}"))
    if not ids["doi"] and not any(ids.values()) and not page_info:
        found.notes.append("metadata: no doi, pmid or arxiv id found on the page, so the registries were not asked")
    registries = _Registries(found, ids, asks, (arxiv, page_info), epmc)
    try:
        if not found.text:
            await _routes(rt, found, reader, registries, page_info)
        if read_raw is not None:
            found.step = "the registries (crossref, openalex, europe pmc)"
            if not found.text:
                await registries.wait()
            else:
                # with the text in hand, a slow registry's metadata is not worth its wait: europe pmc's search
                # timed out after 25 s behind nejm's full article page (2026-11-28)
                try:
                    async with asyncio.timeout(META_WAIT_S):
                        await registries.wait()
                except TimeoutError:
                    found.notes.extend(f"metadata: {name}: not waited for past {META_WAIT_S:g}s once the full text "
                                       f"was in (papers.META_WAIT_S)" for name in registries.pending())
    finally:
        registries.close()
    return found


async def _article_page(found, reader, ident, ids, read_raw):
    """route 1, the article page (the url asked for, or the doi's landing
    page): its tags, its ids into `ids`, and its text as the paper's when
    it holds it; a pub2web shell read through its site reader. the tags."""
    article_url = ident.value if ident.kind == "url" else f"https://doi.org/{ident.value}"
    reader.seen.add(reader.key(article_url))
    found.step = f"the article page ({article_url})"
    raw = await read_raw(article_url)
    if raw.error:
        found.fail(f"article page: {article_url}: {raw.error}", _PASSING.match(raw.error) is not None)
        return {}
    page_info = {}
    # a pdf or another document: raw gives its extracted text
    article = raw
    if raw.kind == "raw":
        page_info = page_meta(raw.text)
        article = await _extracted_article(raw.text, raw.via or article_url)
    text, kind = article.text, article.kind
    where = raw.via or article_url
    ids["doi"] = ids["doi"] or page_info.get("doi") or doi_in(raw.via or "") or doi_in(article_url)
    ids["pmid"] = ids["pmid"] or page_info.get("pmid", "")
    ids["arxiv"] = ids["arxiv"] or page_info.get("arxiv", "")
    # an extraction past its bound, or a page that shows nothing without javascript, says so in its error
    why = article.error or paywalled(text)
    if not why:
        found.text, found.source, found.route, found.kind = text, where, "article page", kind
        return page_info
    found.tried.append(f"article page: {where}: {why}")
    if SCRIPT_LOADED.search(text):
        found.shell = where
        if pub2web.article(where):
            # the site reader reads the article as the page's script does, its tables in place
            found.step = f"the article through the pub2web reader ({where})"
            page = await reader.read(where, False)
            why = page.error or paywalled(page.text)
            if not why:
                found.text, found.source, found.route, found.kind = page.text, where, "pub2web full text", page.kind
                found.notes.extend(page.notes)
            else:
                found.fail(f"pub2web full text: {where}: {why}", bool(page.error) and _PASSING.match(why) is not None)
    return page_info


async def _routes(rt, found, reader, registries, page_info):
    """the routes past the article page, in order, until one holds the full
    text, which is then in `found`."""
    # a chapter of a book on ncbi's bookshelf, which no other route holds:
    # livertox's records came back without a text (2026-11-28). read like
    # the pmc page, its rescues included (bookshelf_chapter)
    shelf = found.meta.get("bookshelf", "")
    if shelf:
        found.step = f"ncbi's bookshelf ({shelf})"
        try:
            text, source, notes = await bookshelf_chapter(lambda u: reader.read(u, True, raw=True), shelf)
        except RouteFailed as e:
            found.fail(f"ncbi bookshelf: {e}", e.passing)
        else:
            found.text, found.source, found.route, found.kind = text, source, "ncbi bookshelf", "article"
            found.notes.extend(notes)
            return

    # the article page's own pointers to its full text
    found.step = "the article page's citation_fulltext_html_url and citation_pdf_url"
    for key, label in (("fulltext_url", "citation_fulltext_html_url"), ("pdf_url", "citation_pdf_url")):
        if page_info.get(key) and await reader.take(label, page_info[key]):
            return

    # openalex's open locations, as soon as openalex answered
    found.step = "openalex"
    await registries.wait("openalex")
    openalex = registries.answers.get("openalex")
    if openalex:
        found.step = "openalex's open locations"
        for label, url in _open_locations(found, openalex):
            if await reader.take(label, url):
                return
    doi, arxiv_id = found.meta.get("doi", ""), found.meta.get("arxiv", "")

    # semantic scholar's open pdf. an answer of another shape than the api
    # documents (openAccessPdf as a string) raised out of resolve, and fetch's
    # open copy lost the page it had read to an internal error (review 2026-11-27)
    s2_key = f"DOI:{doi}" if doi else f"PMID:{found.meta['pmid']}" if found.meta.get("pmid") else \
        f"ARXIV:{arxiv_id}" if arxiv_id else ""
    if s2_key:
        found.step = "semantic scholar"
        try:
            s2_own = rt.config.SEMANTICSCHOLAR_API_KEY
            s2 = await _get(rt, f"https://api.semanticscholar.org/graph/v1/paper/{quote(s2_key, safe=':/')}",
                            {"fields": "openAccessPdf,isOpenAccess"},
                            extra_headers={"x-api-key": s2_own} if s2_own else None)
            with answer_shape(RouteFailed):
                pdf = (s2.get("openAccessPdf") or {}).get("url")
        except RouteFailed as e:
            found.fail(f"semantic scholar: {e}", e.passing)
        else:
            if not pdf:
                found.tried.append("semantic scholar: no openAccessPdf")
            elif await reader.take("semantic scholar openAccessPdf", pdf):
                return

    # a pmc article's jats xml, then pmc's own page, whose cookie wall wants
    # the rescues. europe pmc is waited for here, for the pmcid openalex may lack
    if not found.meta.get("pmcid") and registries.pending("europe pmc"):
        found.step = "europe pmc (the pmcid)"
        await registries.wait("europe pmc")
    pmc = found.meta.get("pmcid", "")
    if pmc:
        found.step = f"pmc ({pmc})"
        got = await pmc_jats(rt, pmc, found.fail)
        if got:
            label, front, body = got
            found.text, found.route, found.kind = "\n\n".join(p for p in (front, body) if p), label, "paper"
            found.source = f"https://pmc.ncbi.nlm.nih.gov/articles/{pmc}/"
            return
        if await reader.take("pmc", f"https://pmc.ncbi.nlm.nih.gov/articles/{pmc}/", rescue=True):
            return
    else:
        found.tried.append("pmc: not a pmc article (no pmcid)")

    # biorxiv and medrxiv preprints
    if doi.startswith("10.1101/"):
        found.step = "biorxiv and medrxiv"
        for server in ("biorxiv", "medrxiv"):
            try:
                data = await _get(rt, f"https://api.biorxiv.org/details/{server}/{doi}")
                with answer_shape(RouteFailed):
                    versions = data.get("collection") or []
                    latest = versions[-1] if versions else {}
                    version, lic = latest.get("version") or 1, latest.get("license") or ""
            except RouteFailed as e:
                found.fail(f"{server} api: {e}", e.passing)
                continue
            if not versions:
                found.tried.append(f"{server} api: no such preprint")
                continue
            base = f"https://www.{server}.org/content/{doi}v{version}"
            # a licence of another type than text ended the reply as a validation error
            registries.add(license=lic if isinstance(lic, str) else "")
            if await reader.take(f"{server} full text", base + ".full") or await reader.take(f"{server} pdf", base + ".full.pdf"):
                return
            break

    # arxiv's html, then its pdf
    if arxiv_id:
        found.step = "arxiv's html and pdf"
        if await reader.take("arxiv html", f"https://arxiv.org/html/{arxiv_id}") or \
                await reader.take("arxiv pdf", f"https://arxiv.org/pdf/{arxiv_id}"):
            return

    # core's aggregation of repositories
    if doi:
        found.step = "core"
        try:
            core = await _core(rt, doi)
            with answer_shape(RouteFailed):
                hits = core.get("results") or []
                # a fullText or downloadUrl that is no string ended the reply as a validation error
                texts = [t for t in (h.get("fullText") for h in hits) if isinstance(t, str)]
                urls = [u for u in (h.get("downloadUrl") for h in hits) if u and isinstance(u, str)]
        except RouteFailed as e:
            found.fail(f"core: {e}", e.passing)
        else:
            best = max(texts, key=len, default="")
            if best and not paywalled(best):
                found.text, found.route, found.kind = best, "core full text", "paper"
                found.source = next((u for u in urls), f"https://core.ac.uk/search?q=doi:{quote(doi)}")
                return
            if not urls:
                found.tried.append("core: no full text or download link")
            for url in urls:
                if await reader.take("core download", url):
                    return

    # shadow library routes: sci-hub's mirrors, libgen and anna's archive,
    # looked up at once (_shadow_copy). reader.take uses shadow_ok=True here:
    # these are deliberate reads of known shadow urls, not links from search
    # results or publisher pages.
    if doi:
        found.step, found.shadows = "the shadow libraries (sci-hub, libgen, anna's archive)", True
        lookups = [(f"sci-hub ({m.split('//', 1)[-1]})", _scihub_pdf_url(reader.read, doi, m)) for m in _SCIHUB_MIRRORS]
        lookups += [("libgen scimag", _libgen_scimag_url(reader.read, doi)),
                    *((f"anna's archive ({h.split('//', 1)[-1]})", _annas_archive_url(reader.read, doi, found.meta.get("title", ""), h))
                      for h in _ANNAS_HOSTS)]
        if await _shadow_copy(found, reader, lookups):
            return
    else:
        found.tried.append("shadow libraries: not asked, no doi known")

    # an author's copy, found by the exact title, which every registry's answer may give
    found.step = "the registries (the title)"
    await registries.wait()
    title = found.meta.get("title", "")
    if title and len(query_tokens(title)) >= 3:
        found.step = "an author's copy (the search for its title)"
        try:
            reply = await search.search(rt, f'"{title}"', lang="en", filetype="pdf", max_results=8)
            pdfs = [h.url for h in reply.results if not shadow(h.url) and reader.key(h.url) not in reader.seen]
            if not pdfs:
                found.tried.append(f"author copies: the search for \"{title}\" as pdf found none")
            for url in pdfs[:AUTHOR_COPIES]:
                if await reader.take("author copy (search)", url, check_title=True):
                    return
        except Exception as e:  # the last route; its failure is named, logged with its traceback
            log.exception("papers: author copy search")
            found.tried.append(f"author copies: search failed: {type(e).__name__}: {e}")
    elif not title:
        found.tried.append("author copies: no title known to search for")


# -- readers ------------------------------------------------------------------------------

async def _cached_read(rt, url, rescue=False, raw=False, within=None, route=None, why=None):
    """one page through fetch's cache, turns and in-flight sharing; `within`
    seconds at most when given, below FETCH_DEADLINE_S, named `why` in
    fetch's messages (search.with_limits); `route` as fetch takes it."""
    if within is not None:
        rt = search.with_limits(rt, FETCH_DEADLINE_S=min(float(rt.config.FETCH_DEADLINE_S), within), why=why)
    url, lang, route = fetch._normalized(url, None, route)
    page, _ = await fetch._page(rt, url, lang, raw, route, rescue, False)
    return page


# the browser is begun for a shell only with this much of PAPER_DEADLINE_S
# left: its first start takes about 10 s, a page about as long again
RENDER_MIN_S = 20


async def _rendered(rt, found, until):
    """the paper tool's last route: the article page that was a script
    shell (found.shell) as a real browser renders it, judged by paywalled
    as the article page is. a shell with no copy anywhere else ended without
    its text while fetch's open copy read it through the browser
    (2026-11-28). `until`: the loop's time the paper tool's deadline falls
    on."""
    if "browser" not in rt.config.FETCH_RESCUE:
        found.tried.append('browser: not tried, FETCH_RESCUE leaves out "browser"')
        return
    left = until - asyncio.get_running_loop().time() - fetch.DEADLINE_MARGIN_S
    if left < RENDER_MIN_S:
        found.fail(f"browser: not tried, {max(0.0, left):.0f}s were left of PAPER_DEADLINE_S", True)
        return
    found.step = f"the article page in a real browser ({found.shell})"
    page = await _cached_read(rt, found.shell, within=left, route="browser",
                              why="what was left of papers.PAPER_DEADLINE_S")
    why = page.error or paywalled(page.text)
    if why:
        found.fail(f"browser: {found.shell}: {why}", bool(page.error) and _PASSING.match(why) is not None)
        return
    # the browser names its read "browser" in via when it ended on the address it was sent to
    source = page.via if page.via.startswith(("http://", "https://")) else found.shell
    found.text, found.source, found.route, found.kind = page.text, source, "browser", page.kind
    found.notes.extend(page.notes)


async def _article_read(rt, url):
    """the article page's html, its rescues included, within ARTICLE_READ_S."""
    return await _cached_read(rt, url, rescue=True, raw=True, within=ARTICLE_READ_S, why="papers.ARTICLE_READ_S")


# a shadow library's lookup gets this long: one after another, the mirrors
# took 40 s and 59 s of a research call's open copies, libgen.is 22.7 s of
# it to fail its connection (measured by the research round, 2026-11-28)
SHADOW_LOOKUP_S = 10


async def _shadow_copy(found, reader, lookups):
    """True when a pdf a shadow library's lookup names holds the paper,
    which is then in found. the lookups ((label, coroutine giving the pdf's
    url or raising RouteFailed)) run at once, each within SHADOW_LOOKUP_S,
    and their urls are read as they come; once one of sci-hub's pdfs was
    read, its other mirrors' are passed over: they serve the same file."""
    tasks = [asyncio.ensure_future(asyncio.wait_for(work, SHADOW_LOOKUP_S)) for _, work in lookups]
    labels = {task: label for task, (label, _) in zip(tasks, lookups)}
    order = {task: i for i, task in enumerate(tasks)}
    pending, scihub_read = set(tasks), False
    try:
        while pending:
            done, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
            # in the lookups' order: tried keeps one order whatever finished first
            for task in sorted(done, key=order.__getitem__):
                label = labels[task]
                try:
                    url = task.result()
                except TimeoutError:
                    found.tried.append(f"{label}: no answer within {SHADOW_LOOKUP_S:g}s (papers.SHADOW_LOOKUP_S)")
                    continue
                except RouteFailed as e:
                    found.tried.append(str(e))
                    continue
                if label.startswith("sci-hub"):
                    if scihub_read:
                        continue
                    scihub_read = True
                if await reader.take(label, url, shadow_ok=True):
                    return True
        return False
    finally:
        for task in pending:
            task.cancel()


async def _scihub_pdf_url(read, doi, mirror):
    """fetch a sci-hub mirror's page for `doi`; return the embedded pdf url
    or raise RouteFailed when the paper is not on that mirror or the mirror
    is unreachable. `read` is the same (url, rescue) -> Page function used
    by resolve()'s reader."""
    host = mirror.split("//", 1)[-1]
    # raw: the embed and the buttons are markup, which a read's text has none of
    page = await read(f"{mirror}/{doi}", False, True)
    if page.error:
        raise RouteFailed(f"sci-hub ({host}): {page.error}")
    if not page.text:
        raise RouteFailed(f"sci-hub ({host}): empty page")
    # the page has an <embed> or <iframe> for the pdf; try several selectors
    tree = HTMLParser(page.text or "")
    for sel in ("#pdf", "embed[type*='pdf']", "embed[src*='.pdf']",
                "iframe[src*='.pdf']", "embed[src]", "iframe[src]"):
        node = tree.css_first(sel)
        if node:
            src = node.attributes.get("src") or ""
            if src and (".pdf" in src.lower() or "/downloads/" in src):
                if src.startswith("//"):
                    src = "https:" + src
                elif src.startswith("/"):
                    src = mirror + src
                return src
    # download button: <button onclick="location.href='//...pdf'">
    for btn in tree.css("button[onclick]"):
        onclick = btn.attributes.get("onclick") or ""
        m = re.search(r"""location\.href\s*=\s*['"]([^'"]+)['"]""", onclick)
        if m:
            src = m.group(1)
            if src.startswith("//"):
                src = "https:" + src
            elif src.startswith("/"):
                src = mirror + src
            return src
    raise RouteFailed(f"sci-hub ({host}): page loaded but no pdf link found")


async def _libgen_scimag_url(read, doi):
    """try libgen's scimag get.php redirect for `doi`; return the file url
    or raise RouteFailed when the doi is not in the library. `read` is the
    same (url, rescue) -> Page function used by resolve()'s reader."""
    get_url = f"{_LIBGEN_HOST}/scimag/get.php?doi={quote(doi)}"
    page = await read(get_url, False, True)
    # get.php redirects to the file or answers an html page; a redirect
    # followed by fetch leaves the final url in page.via
    if page.text and len(page.text) >= FULL_TEXT_MIN_CHARS:
        return page.via or get_url
    if page.via and page.via != get_url:
        # redirect happened but the file was thin; return the redirect target
        # so reader.take can judge it properly
        return page.via
    # get.php answered the library's own html: search for the article
    search_url = f"{_LIBGEN_HOST}/scimag/?q={quote(doi, safe='')}"
    page = await read(search_url, False, True)
    if page.error:
        raise RouteFailed(f"libgen scimag: {page.error}")
    if not page.text:
        raise RouteFailed(f"libgen scimag: empty search page for doi {doi!r}")
    tree = HTMLParser(page.text)
    for a in tree.css("td a[href*='get.php'], td a[href*='/scimag/']"):
        href = a.attributes.get("href") or ""
        if "get.php" in href or "doi=" in href:
            if not href.startswith("http"):
                href = _LIBGEN_HOST + ("" if href.startswith("/") else "/") + href
            return href
    raise RouteFailed(f"libgen scimag: doi {doi!r} not in search results")


async def _annas_archive_url(read, doi, title, host):
    """search anna's archive for `doi` (or `title` as fallback); return the
    first usable download url or raise RouteFailed. `read` is the same
    (url, rescue) -> Page function used by resolve()'s reader."""
    q = doi or (f'"{title}"' if title else "")
    if not q:
        raise RouteFailed("anna's archive: no doi or title to search for")
    search_url = f"{host}/search?q={quote(q, safe='')}&content=journals"
    page = await read(search_url, False, True)
    if page.error:
        raise RouteFailed(f"anna's archive ({host.split('//', 1)[-1]}): {page.error}")
    if not page.text:
        raise RouteFailed("anna's archive: empty search page")
    tree = HTMLParser(page.text)
    # each result links /md5/<hash>; check the first few
    md5s = [(a.attributes.get("href") or "").split("/md5/")[-1].strip("/")
            for a in tree.css("a[href*='/md5/']")]
    md5s = list(dict.fromkeys(m for m in md5s if m))[:3]
    if not md5s:
        raise RouteFailed(f"anna's archive ({host.split('//', 1)[-1]}): no results for {q!r}")
    for md5 in md5s:
        item_page = await read(f"{host}/md5/{md5}", False, True)
        if item_page.error or not item_page.text:
            continue
        item_tree = HTMLParser(item_page.text)
        # fast_download links are the preferred route
        for link in item_tree.css("a[href*='fast_download']"):
            href = link.attributes.get("href") or ""
            if href:
                return href if href.startswith("http") else host + href
        # any direct pdf or file link
        for link in item_tree.css("a[href$='.pdf'], a[href*='/download/']"):
            href = link.attributes.get("href") or ""
            if href and href.startswith("http"):
                return href
    raise RouteFailed(f"anna's archive ({host.split('//', 1)[-1]}): no download link found for {q!r}")


def _sliced(text, offset, max_chars):
    piece = text[offset:offset + max_chars]
    end = offset + len(piece)
    return piece, end < len(text), end if end < len(text) else None


async def paper(rt, id_or_url, focus=None, max_chars=None, offset=0):
    """the paper tool: metadata and the open full text, sliced like fetch
    (offset, max_chars) or cut to the passages about `focus`. never raises."""
    asked = str(id_or_url or "").strip()
    if net.holds_onion(asked):
        # resolve sent what an onion page says on to the clear web: its
        # citation_pdf_url read from this machine, its doi to the registries,
        # its title to the search engines, and its text into the cache (review
        # 2026-11-27)
        return PaperReply(id=asked, error="refused: an onion address is read through tor by fetch; the paper tool "
                                          "asks clear-web registries and search engines")
    try:
        ident = identify(asked)
    except Unusable as e:
        return PaperReply(id=asked, error=str(e))
    # registries and search hits pick the candidates: a github.com one was read with the gh login, and its
    # private text landed under the key below, which no login scopes (review 2026-12-17)
    rt = search.with_limits(rt, GITHUB_AUTH="none")
    # v2: a v1 entry can hold a pub2web shell as the paper's text (SCRIPT_LOADED), or a pmc paper's jats text
    # without its tables. v3: a v2 entry can hold a candidate read with the gh login (see above)
    key = f"paper|v3|{ident.kind}|{ident.value}"
    cached = await rt.cache.get(key, rt.config.CACHE_TTL_S)
    timed_out = False
    if cached:
        found = Found(**cached)
    else:
        # made here, so a timeout keeps the metadata and the routes asked
        found = Found()
        token = _IN_PAPER.set(True)
        try:
            async with asyncio.timeout(PAPER_DEADLINE_S) as deadline:
                found = await resolve(rt, ident, lambda u, rescue, raw=False: _cached_read(rt, u, rescue, raw),
                                      read_raw=lambda u: _article_read(rt, u), found=found)
                if not found.text and found.shell:
                    await _rendered(rt, found, deadline.when())
        except TimeoutError:
            timed_out = True
        finally:
            _IN_PAPER.reset(token)
        if found.text and not timed_out:
            try:
                await rt.cache.put(key, found.__dict__)
            except Exception as e:  # noqa: BLE001 - the paper is read; only the next call misses the cache
                log.warning("papers: %s could not be cached (%s: %s)", key, type(e).__name__, e)
    meta = found.meta
    abstract = meta.get("abstract", "")
    reply = PaperReply(
        id=asked, doi=meta.get("doi", ""), pmid=meta.get("pmid", ""), pmcid=meta.get("pmcid", ""),
        arxiv=meta.get("arxiv", ""), title=meta.get("title", ""), authors=list(meta.get("authors") or [])[:AUTHORS_MAX],
        journal=meta.get("journal", ""), date=meta.get("date", ""),
        abstract=abstract if len(abstract) <= ABSTRACT_MAX_CHARS else abstract[:ABSTRACT_MAX_CHARS - 1] + "…",
        license=meta.get("license", ""), oa_status=meta.get("oa_status", ""), fulltext_url=found.source,
        fulltext_via=found.route, notes=list(found.notes), tried=list(found.tried))
    if len(meta.get("authors") or []) > AUTHORS_MAX:
        reply.notes.append(f"authors: the first {AUTHORS_MAX} of {len(meta['authors'])}")
    if cached:
        reply.notes.append("read from the cache (CACHE_TTL_S)")
    stopped = f"after {PAPER_DEADLINE_S}s (papers.PAPER_DEADLINE_S) while asking {found.step}"
    if not found.text:
        what = f"doi {meta['doi']}" if meta.get("doi") else f"{ident.kind} {ident.value}"
        reply.error = (f"timed out {stopped}; the routes after it were not reached, tried names the ones that failed "
                       f"before; worth one retry" if timed_out else
                       f"no full text found for {what}: {found.none_found()}; every route is in tried; the metadata "
                       f"and abstract above are what is open")
        return reply
    if timed_out:
        reply.notes.append(f"the search stopped {stopped}: the metadata may lack what the later sources give")
    text = found.text
    max_chars = max(200, int(max_chars)) if max_chars else int(rt.config.FETCH_MAX_CHARS)
    offset = max(0, int(offset or 0))
    reply.chars_total, reply.offset = len(text), offset
    if focus:
        passages, more, note = await fetch._focused(text, focus, max_chars)
        reply.notes.append(note)
        if passages is not None:
            reply.text, reply.chars_returned, reply.truncated = passages, len(passages), more
            return reply
    piece, cut, nxt = _sliced(text, offset, max_chars)
    reply.text, reply.chars_returned, reply.truncated, reply.next_offset = piece, len(piece), cut, nxt
    return reply


# -- fetch's open copy ------------------------------------------------------------------

def wants_copy(url, page):
    """whether fetch should look for an open copy behind this page: a
    publisher's article page (or a doi link) that failed, is thin, paywalled
    or a script shell (SCRIPT_LOADED), and no table or figure page of one."""
    if not publisher(url) or _PART_PAGE.match(urlsplit(url).path):
        return False
    return bool(page.error) or bool(paywalled(page.text))


def _arxiv_page(url):
    """the Ident of the arxiv paper an arxiv address names, None for any other address."""
    try:
        ident = identify(url)
    except Unusable:
        return None
    return ident if ident.kind == "arxiv" else None


async def open_copy(rt, url, lang, page, within=None):
    """the open full text of the paper behind a paywalled or thin publisher
    page or a script shell (SCRIPT_LOADED), read in its place (url stays the
    page asked for, via names the copy). a shell with no open copy is read
    through the browser, which runs its script. without either, the page as
    it was, with a note and the routes in tried, partial when the fetch's
    deadline cut the search, for a shell, and when a registry or a route
    failed for a reason that may pass (Found.passing). runs inside fetch's
    read of `url`: candidates are read without rescues and without fetch's
    turns, which the read of `url` holds already. a page read inside a paper
    search comes back partial, unsearched. `within`: the seconds it may take,
    the browser's read included."""
    if _IN_PAPER.get():
        # a candidate the paper tool reads, under fetch's own cache key: no
        # search inside its search, and not cached, as a later plain fetch of
        # the page got it from the cache without its open copy (review 2026-11-28)
        return page.model_copy(update={"partial": True})
    why = page.error or paywalled(page.text)
    # bounded by what fetch has left: past its deadline the read of `url`
    # answered "timed out" in place of the page it had read (review 2026-11-27)
    until = None if within is None else asyncio.get_running_loop().time() + within
    # an arxiv abstract page names its paper by the arxiv id in its address: its abstract alone came back
    # (2026-11-28), and arxiv's html and pdf hold the paper. its page's datacite doi is no registry's work
    arxiv = _arxiv_page(url)
    doi = "" if arxiv else (doi_in(url) or doi_in(page.via) or doi_in(page.text[:20000]))
    pii = "" if doi or arxiv else (pii_in(url) or pii_in(page.via))
    if pii:
        # a walled sciencedirect page names its pii only, and got a note and
        # no open copy (2026-11-26): crossref maps the pii to the doi
        try:
            async with asyncio.timeout_at(until):
                doi = await _doi_of_pii(rt, pii)
        except RouteFailed as e:
            return page.with_note(f"{why}; no doi in the address or the page, and crossref gave none for its "
                                  f"elsevier pii {pii} ({e}), so no open copy was looked for")
        except TimeoutError:
            # partial: a page the deadline cut off its open copy was cached for a day (review 2026-11-28)
            return page.model_copy(update={"partial": True}).with_note(
                f"{why}; no doi in the address or the page, and crossref gave none for its elsevier pii {pii} before "
                f"the fetch's deadline ({fetch._DEADLINE_NAME.get()}), so no open copy was looked for")
    asked = arxiv or (Ident("doi", doi) if doi else None)
    if asked is None:
        return page.with_note(f"{why}; no doi found in the address or the page, so no open copy was looked for "
                              f"(the paper tool takes the article's doi)")
    named = f"{asked.kind} {asked.value}"
    token = _IN_PAPER.set(True)
    rescue = fetch._RESCUE.set(False)

    async def read(u, rescue, raw=False):
        # no rescues inside fetch's own read of `url`, whatever the route asks
        u, _, _ = fetch._normalized(u, None, None)
        return await fetch._read(rt, u, lang, raw)

    found, timed_out = Found(), False
    try:
        async with asyncio.timeout_at(until):
            found = await resolve(rt, asked, read, skip=(url, page.via), found=found)
    except TimeoutError:
        timed_out = True
    finally:
        fetch._RESCUE.reset(rescue)
        _IN_PAPER.reset(token)
    tried = [*page.tried, f"article page: {page.via or url}: {why}", *found.tried]
    if not found.text:
        # "a copy": the search asks the shadow libraries too, as none_found says
        said = (f"the search for a copy of {named} stopped at the fetch's deadline ({fetch._DEADLINE_NAME.get()}) "
                f"while asking {found.step}; tried names the routes that failed before" if timed_out else
                f"no copy of {named} found: {found.none_found()} (see tried)")
        shell, rendered = bool(SCRIPT_LOADED.search(page.text)), False
        if shell and not timed_out and fetch._RESCUE.get() and "browser" in rt.config.FETCH_RESCUE:
            # a shell with no copy elsewhere (annualreviews' open reviews,
            # 2026-11-28) came back as the shell: a browser runs its script,
            # within the time given: a site route that calls this ends before
            # fetch's race of routes does
            try:
                async with asyncio.timeout_at(until):
                    better = await fetch._rescue(search.with_limits(rt, FETCH_RESCUE=["browser"]), url, lang, False,
                                                 False, page, list(tried), beat=page)
            except TimeoutError:
                better = page.model_copy(update={"tried": [*tried, f"browser: stopped at the fetch's deadline "
                                                                   f"({fetch._DEADLINE_NAME.get()})"]})
            # no more text than the shell: the browser failed, and its tried says why
            rendered = len(better.text.strip()) > len(page.text.strip())
            still = paywalled(better.text) if rendered else ""
            if rendered and not still:
                return better.with_note(f"the article page was {why}; {said}, so a real browser ran its script",
                                        *found.notes)
            tried = [*better.tried, *([f"browser: {still}"] if still else [])]
        notes = [*page.notes, said, *found.notes]
        if shell and not rendered:
            notes.append("fetch with route='browser' runs the page's script, which puts the article in")
        # partial, so not cached: the deadline cut the search, a shell no
        # browser read, whose article a later read may get (the cut page was
        # cached for a day, review 2026-11-28), or a registry or a route that
        # failed for a reason that may pass: such a search was kept a day as a
        # definite none (2026-11-28)
        partial = page.partial or timed_out or shell or found.passing
        return page.model_copy(update={"tried": tried, "notes": notes, "partial": partial})
    meta = found.meta
    authors = list(meta.get("authors") or [])
    return Page(url=url, via=found.source, status=200, kind=found.kind or "article",
                # the page's own title when no registry gave one before the copy was found
                title=meta.get("title") or page.title,
                author=", ".join(authors[:3]) + (" et al." if len(authors) > 3 else ""),
                date=meta.get("date", ""), sitename=meta.get("journal", ""), description=meta.get("abstract", ""),
                notes=[f"the article page was {why}; this is the open copy of {named} found through {found.route}",
                       *([f"the doi is crossref's for the elsevier pii {pii} in the address"] if pii else []),
                       *found.notes], tried=tried, text=found.text)
