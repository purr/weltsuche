"""the paper tool: a paper's metadata and a legally open full text, from a
doi, a pmid, a pmcid, an arxiv id or an article url. also the open copy
fetch reads in place of a paywalled or thin publisher page, or a script
shell (SCRIPT_LOADED), with open_copy.

metadata comes from the article page's own tags (citation_*, dc.*, prism.*,
json-ld), crossref, openalex, europe pmc and arxiv's api. the full text is
looked for in this order, each route that fails named in `tried` with its
reason:

  1. the article page itself, when it holds the paper (nejm's page for
     10.1056/NEJMoa1817323 carried all 47,520 characters, 2026-11-25), and
     its citation_fulltext_html_url and citation_pdf_url
  2. openalex: best_oa_location, then the other open locations
  3. semantic scholar's openAccessPdf
  4. a pmc article's jats xml (ncbi efetch, then europe pmc), then the pmc page
  5. biorxiv and medrxiv (doi 10.1101/...): the api's latest version
  6. arxiv: the html version, then the pdf
  7. core (api.core.ac.uk): its keyless search answers 10 requests per
     window per address (x-ratelimit-limit 10, seen 2026-11-25)
  8. an author's copy: weltsuche's own search for "<exact title>" as pdf,
     a copy kept only when it carries the title

shadow libraries are never asked or read (SHADOW_HOSTS), and every request
goes out as a person's browser sends it. unpaywall is not asked: its api
wants an email address in every request.
"""

import asyncio
import contextvars
import json
import logging
import re
import unicodedata
from dataclasses import dataclass, field
from urllib.parse import quote, unquote, urlsplit
from xml.etree import ElementTree

from curl_cffi.requests.exceptions import RequestException
from pydantic import BaseModel, Field
from selectolax.parser import HTMLParser

from . import fetch, net, search
from .engines.common import answer_shape, plain, query_tokens
from .engines.openalex import abstract as openalex_abstract
from .models import Page

log = logging.getLogger("weltsuche.papers")

# a text this long is a paper, shorter is an abstract page or a stub. the
# shortest full papers read on 2026-11-25 had 14,000 characters (a pmc
# letter); an abstract page carries 1,500 to 6,000.
# shortcut: one length for every kind of paper, a letter of 3 pages may
# fall under it; upgrade to a structural check (methods, references) if
# short papers are reported as abstracts
FULL_TEXT_MIN_CHARS = 8000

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

# the whole paper tool within this; fetch's own deadline bounds each read
PAPER_DEADLINE_S = 110
# the article page's read, its rescues included, within this share of
# PAPER_DEADLINE_S: a walled publisher page ran its rescues up to
# FETCH_DEADLINE_S (120 s), past the whole tool's 110 s, before crossref or
# openalex was asked (review 2026-11-27)
ARTICLE_READ_S = 40
# author copies read from the pdf search, at most
AUTHOR_COPIES = 2
# metadata kept in a reply
AUTHORS_MAX = 25
ABSTRACT_MAX_CHARS = 3000

# shadow libraries: never asked, never read, whatever links to them
SHADOW_HOSTS = ("sci-hub", "scihub", "libgen", "library.lol", "annas-archive", "z-lib", "zlibrary", "singlelogin",
                "booksc", "1lib", "b-ok", "pdfdrive", "freefullpdf")

# publisher hosts whose article pages fetch reads with an open copy behind
# them when the page itself is paywalled, thin or a script shell
# (SCRIPT_LOADED; open_copy)
PUBLISHERS = ("doi.org", "dx.doi.org", "nejm.org", "sciencedirect.com", "link.springer.com", "onlinelibrary.wiley.com",
              "tandfonline.com", "academic.oup.com", "journals.sagepub.com", "jamanetwork.com", "thelancet.com",
              "cell.com", "nature.com", "science.org", "pubs.acs.org", "ieeexplore.ieee.org", "dl.acm.org",
              "journals.lww.com", "bmj.com", "karger.com", "thieme-connect.com", "cambridge.org",
              "iopscience.iop.org", "pnas.org", "ahajournals.org", "ascopubs.org", "aacrjournals.org",
              "acpjournals.org", "liebertpub.com", "degruyter.com", "emerald.com", "annualreviews.org",
              "jci.org", "physiology.org", "pubs.rsc.org", "aip.scitation.org", "pubs.aip.org", "journals.aps.org",
              "ascelibrary.org", "worldscientific.com", "mdpi.com", "frontiersin.org", "plos.org", "elifesciences.org",
              # its article pages are pub2web shells (SCRIPT_LOADED); search hits link the article page itself
              "eurosurveillance.org")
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
            data = json.loads(script.text() or "")
        except (ValueError, RecursionError):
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
    """a route answered, but not with what it was asked for."""


async def _get(rt, url, params=None, as_json=True):
    """one api request through the fetch session, spaced per host: the json,
    or the text; RouteFailed with its reason for anything else."""
    try:
        resp = await rt.http.request("fetch", "GET", url, lang="en", document=False, check=False, params=params,
                                     bucket=f"fetch:{urlsplit(url).hostname}")
    except net.UnsafeUrl as e:
        raise RouteFailed(f"refused: {e}") from e
    except net.Blocked as e:
        # net.Http.request raises Blocked for a toll it cannot pay, whatever
        # check says: it raised out of resolve and open_copy (2026-11-28)
        raise RouteFailed(f"blocked: {e}") from e
    except RequestException as e:
        raise RouteFailed(f"network error: {net.describe(e)}") from e
    if resp.status_code != 200:
        raise RouteFailed(f"http {resp.status_code}")
    if not as_json:
        return resp.text
    try:
        out = resp.json()
    except ValueError as e:
        raise RouteFailed(f"http 200 but not json ({resp.headers.get('content-type') or 'no content type'})") from e
    if not isinstance(out, dict):
        raise RouteFailed(f"answered a json {type(out).__name__}, not an object")
    return out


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
    return {"title": plain(r.get("title") or "").rstrip("."), "authors": names, "journal": journal,
            "date": r.get("firstPublicationDate") or r.get("pubYear") or "", "doi": r.get("doi") or "",
            "pmid": r.get("pmid") or "", "pmcid": pmcid(r.get("pmcid") or ""),
            "abstract": plain(r.get("abstractText") or ""), "license": r.get("license") or ""}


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


def jats_text(xml):
    """a jats article (pmc's xml) as text: title, abstract, then each
    section's title and paragraphs, and each table a line a row with its
    footnotes; references, figures' images and the metadata block left out."""
    try:
        root = ElementTree.fromstring(xml)
    except ElementTree.ParseError as e:
        raise RouteFailed(f"not jats xml ({e})") from e
    # a <break/> parts two lines of a cell: "SARS-CoV.<break/>Use 100 nM" read "SARS-CoV.Use 100 nM"
    for el in root.iter():
        if _tag(el) == "break":
            el.tail = " " + (el.tail or "")
    out = []

    def walk(el):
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
                walk(child)

    title = root.find(".//front//article-title")
    if title is not None:
        out.append(_squash(title))
    for abstract in root.findall(".//front//abstract"):
        out.append("Abstract")
        walk(abstract)
    body = root.find(".//body")
    if body is not None:
        walk(body)
    back = root.find(".//back")
    if back is not None:
        for ack in back.findall("ack"):
            walk(ack)
    return "\n\n".join(out)


# -- the search ----------------------------------------------------------------------

@dataclass
class Found:
    """what resolve found: the merged metadata, the text and where it came
    from, notes and every failed route; `step` the route being asked, which
    a timeout's reply names."""
    meta: dict = field(default_factory=dict)
    text: str = ""
    source: str = ""
    route: str = ""
    kind: str = ""
    notes: list = field(default_factory=list)
    tried: list = field(default_factory=list)
    step: str = ""


def paywalled(text):
    """the reason an article page is no full text, or ""."""
    if len(text) < FULL_TEXT_MIN_CHARS:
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

    async def take(self, label, url, check_title=False, rescue=False):
        """True when `url` held the full text, which then is in found.
        `rescue`: with fetch's rescues, for a route worth their time."""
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
            k, refused = self.key(url), shadow(url)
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
        except Exception as e:  # noqa: BLE001 - one route's failure; the others go on, logged with its traceback
            log.exception("papers: reading %s", url)
            self.found.tried.append(f"{label}: {url}: internal {type(e).__name__}: {e}")
            return False
        if page.error:
            self.found.tried.append(f"{label}: {url}: {page.error}")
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


def _article(html, url):
    """(text, kind) of an article page's html, as fetch extracts it."""
    text, _, _, _, kind = fetch._extract(html, url)
    return text, kind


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
    except Exception as e:  # noqa: BLE001 - metadata from one source; the others go on, logged with its traceback
        log.exception("papers: %s", label)
        found.notes.append(f"metadata: {label}: internal {type(e).__name__}: {e}")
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


async def _openalex(rt, key):
    return await _get(rt, f"https://api.openalex.org/works/{key}")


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


async def resolve(rt, ident, read, read_raw=None, skip=(), found=None):
    """the metadata and, where one is open, the full text of the paper
    `ident` names. `read(url)` reads a candidate as a Page, `read_raw(url)`
    an article page's html (None: the article page is not read, open_copy
    has read it); `skip` names urls already read. never raises for a
    route's failure: each lands in `tried`. `found` is filled as the routes
    answer, so a caller's timeout keeps what came back before it."""
    found = Found() if found is None else found
    reader = _Reader(read, found)
    reader.seen.update(reader.key(u) for u in skip if u)
    ids = {"doi": "", "pmid": "", "pmcid": "", "arxiv": ""}
    if ident.kind in ids:
        ids[ident.kind] = ident.value
    # the ids as they are found, until the merge below: a timeout's reply
    # carried no doi, even for a doi asked for (review 2026-11-27)
    found.meta = ids
    page_info, article_text, article_url = {}, "", ""

    # 1. the article page: an url, or the doi's landing page
    if read_raw is not None and ident.kind in ("url", "doi"):
        article_url = ident.value if ident.kind == "url" else f"https://doi.org/{ident.value}"
        reader.seen.add(reader.key(article_url))
        found.step = f"the article page ({article_url})"
        raw = await read_raw(article_url)
        if raw.error:
            found.tried.append(f"article page: {article_url}: {raw.error}")
        else:
            if raw.kind == "raw":
                page_info = page_meta(raw.text)
                article_text, article_kind = await asyncio.to_thread(_article, raw.text, raw.via or article_url)
            else:
                # a pdf or another document: raw gives its extracted text
                article_text, article_kind = raw.text, raw.kind
            ids["doi"] = ids["doi"] or page_info.get("doi") or doi_in(raw.via or "") or doi_in(article_url)
            ids["pmid"] = ids["pmid"] or page_info.get("pmid", "")
            ids["arxiv"] = ids["arxiv"] or page_info.get("arxiv", "")
            why = paywalled(article_text)
            if not why:
                found.text, found.source, found.route, found.kind = article_text, raw.via or article_url, "article page", article_kind
            else:
                found.tried.append(f"article page: {raw.via or article_url}: {why}")

    # an elsevier article url names its pii only, and its page is often walled
    pii = pii_in(ident.value) if ident.kind == "url" and not ids["doi"] else ""
    if pii:
        found.step = "crossref (the doi of the elsevier pii)"
        try:
            ids["doi"] = await _doi_of_pii(rt, pii)
        except RouteFailed as e:
            found.tried.append(f"crossref (the doi of the elsevier pii): {e}")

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

    # 3. the registries by doi (or by pmid when no doi is known)
    found.meta = merge(ids, arxiv, page_info)
    found.step = "the registries (crossref, openalex, europe pmc)"
    crossref = openalex = None
    jobs = {}
    if ids["doi"]:
        jobs["crossref"] = _meta_step(found, "crossref", _crossref(rt, ids["doi"]))
        jobs["openalex"] = _meta_step(found, "openalex", _openalex(rt, f"doi:{ids['doi']}"))
        if epmc is None and not ids["arxiv"]:
            jobs["epmc"] = _meta_step(found, "europe pmc", _europepmc(rt, f'DOI:"{ids["doi"]}"'))
    elif ids["pmid"]:
        jobs["openalex"] = _meta_step(found, "openalex", _openalex(rt, f"pmid:{ids['pmid']}"))
    got = dict(zip(jobs, await asyncio.gather(*jobs.values())))
    crossref, openalex = got.get("crossref"), got.get("openalex")
    epmc = epmc or got.get("epmc")
    # the ids asked for first: openalex wrote PMC7029158 as 7029158 (2026-11-25)
    found.meta = merge(ids, _meta_of(found, "crossref", crossref_meta, crossref),
                       _meta_of(found, "openalex", openalex_meta, openalex),
                       _meta_of(found, "europe pmc", europepmc_meta, epmc), arxiv, page_info)
    found.meta["doi"] = clean_doi(found.meta.get("doi") or "")
    if not ids["doi"] and not any(ids.values()) and not page_info:
        found.notes.append("metadata: no doi, pmid or arxiv id found on the page, so the registries were not asked")
    if found.text:
        return found
    doi, pmc, arxiv_id = found.meta.get("doi", ""), found.meta.get("pmcid", ""), found.meta.get("arxiv", "")

    # the article page's own pointers to its full text
    found.step = "the article page's citation_fulltext_html_url and citation_pdf_url"
    for key, label in (("fulltext_url", "citation_fulltext_html_url"), ("pdf_url", "citation_pdf_url")):
        if page_info.get(key) and await reader.take(label, page_info[key]):
            return found

    # openalex's open locations
    if openalex:
        found.step = "openalex's open locations"
        for label, url in _open_locations(found, openalex):
            if await reader.take(label, url):
                return found

    # semantic scholar's open pdf. an answer of another shape than the api
    # documents (openAccessPdf as a string) raised out of resolve, and fetch's
    # open copy lost the page it had read to an internal error (review 2026-11-27)
    s2_key = f"DOI:{doi}" if doi else f"PMID:{found.meta['pmid']}" if found.meta.get("pmid") else \
        f"ARXIV:{arxiv_id}" if arxiv_id else ""
    if s2_key:
        found.step = "semantic scholar"
        try:
            s2 = await _get(rt, f"https://api.semanticscholar.org/graph/v1/paper/{quote(s2_key, safe=':/')}",
                            {"fields": "openAccessPdf,isOpenAccess"})
            with answer_shape(RouteFailed):
                pdf = (s2.get("openAccessPdf") or {}).get("url")
        except RouteFailed as e:
            found.tried.append(f"semantic scholar: {e}")
        else:
            if not pdf:
                found.tried.append("semantic scholar: no openAccessPdf")
            elif await reader.take("semantic scholar openAccessPdf", pdf):
                return found

    # a pmc article's jats xml: ncbi's efetch first (1.3 s), europe pmc's
    # fullTextXML second (24.8 s and a 25 s timeout for one article,
    # 2026-11-25); then pmc's own page, whose cookie wall wants the rescues
    if pmc:
        found.step = f"pmc ({pmc})"
        sources = (("pmc jats xml (ncbi efetch)", "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi",
                    {"db": "pmc", "id": pmc.removeprefix("PMC")}),
                   ("europe pmc full text (jats xml)",
                    f"https://www.ebi.ac.uk/europepmc/webservices/rest/{pmc}/fullTextXML", None))
        for label, url, params in sources:
            try:
                text = await asyncio.to_thread(jats_text, await _get(rt, url, params, as_json=False))
            except RouteFailed as e:
                found.tried.append(f"{label}: {pmc}: {e}")
                continue
            if len(text) >= FULL_TEXT_MIN_CHARS:
                found.text, found.route, found.kind = text, label, "paper"
                found.source = f"https://pmc.ncbi.nlm.nih.gov/articles/{pmc}/"
                return found
            # a publisher that keeps its text out of pmc's xml leaves the front matter only
            found.tried.append(f"{label}: {pmc}: thin, {len(text)} characters")
        if await reader.take("pmc", f"https://pmc.ncbi.nlm.nih.gov/articles/{pmc}/", rescue=True):
            return found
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
                found.tried.append(f"{server} api: {e}")
                continue
            if not versions:
                found.tried.append(f"{server} api: no such preprint")
                continue
            base = f"https://www.{server}.org/content/{doi}v{version}"
            # a licence of another type than text ended the reply as a validation error
            found.meta["license"] = found.meta.get("license") or (lic if isinstance(lic, str) else "")
            if await reader.take(f"{server} full text", base + ".full") or await reader.take(f"{server} pdf", base + ".full.pdf"):
                return found
            break

    # arxiv's html, then its pdf
    if arxiv_id:
        found.step = "arxiv's html and pdf"
        if await reader.take("arxiv html", f"https://arxiv.org/html/{arxiv_id}") or \
                await reader.take("arxiv pdf", f"https://arxiv.org/pdf/{arxiv_id}"):
            return found

    # core's aggregation of repositories
    if doi:
        found.step = "core"
        try:
            core = await _get(rt, "https://api.core.ac.uk/v3/search/works/", {"q": f'doi:"{doi}"', "limit": 3})
            with answer_shape(RouteFailed):
                hits = core.get("results") or []
                # a fullText or downloadUrl that is no string ended the reply as a validation error
                texts =[t for t in (h.get("fullText") for h in hits) if isinstance(t, str)]
                urls = [u for u in (h.get("downloadUrl") for h in hits) if u and isinstance(u, str)]
        except RouteFailed as e:
            found.tried.append(f"core: {e}")
        else:
            best = max(texts, key=len, default="")
            if len(best) >= FULL_TEXT_MIN_CHARS:
                found.text, found.route, found.kind = best, "core full text", "paper"
                found.source = next((u for u in urls), f"https://core.ac.uk/search?q=doi:{quote(doi)}")
                return found
            if not urls:
                found.tried.append("core: no full text or download link")
            for url in urls:
                if await reader.take("core download", url):
                    return found

    # an author's copy, found by the exact title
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
                    return found
        except Exception as e:  # noqa: BLE001 - the last route; its failure is named, logged with its traceback
            log.exception("papers: author copy search")
            found.tried.append(f"author copies: search failed: {type(e).__name__}: {e}")
    elif not title:
        found.tried.append("author copies: no title known to search for")
    return found


# -- readers ------------------------------------------------------------------------------

async def _cached_read(rt, url, rescue=False, raw=False, within=None):
    """one page through fetch's cache, turns and in-flight sharing; `within`
    seconds at most when given, below FETCH_DEADLINE_S."""
    if within is not None:
        rt = search.with_limits(rt, FETCH_DEADLINE_S=min(float(rt.config.FETCH_DEADLINE_S), within))
    url, lang, route = fetch._normalized(url, None, None)
    page, _ = await fetch._page(rt, url, lang, raw, route, rescue, False)
    return page


async def _article_read(rt, url):
    """the article page's html, its rescues included, within ARTICLE_READ_S."""
    page = await _cached_read(rt, url, rescue=True, raw=True, within=ARTICLE_READ_S)
    # fetch names its own setting for the time it was given: the page timed out "within 40s
    # (FETCH_DEADLINE_S)" with FETCH_DEADLINE_S at 120, and raising that changed nothing (review
    # 2026-11-28). matched with the number, as a read that fetch began under its own limit, and
    # this one joined, keeps that name
    cut = f" {ARTICLE_READ_S:.0f}s (FETCH_DEADLINE_S)"
    if cut in page.error and ARTICLE_READ_S < float(rt.config.FETCH_DEADLINE_S):
        named = page.error.replace(cut, f" {ARTICLE_READ_S:.0f}s (papers.ARTICLE_READ_S)")
        page = page.model_copy(update={"error": named})
    return page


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
    # v2: a v1 entry can hold a pub2web shell as the paper's text (SCRIPT_LOADED), or a pmc paper's jats text
    # without its tables
    key = f"paper|v2|{ident.kind}|{ident.value}"
    cached = await rt.cache.get(key, rt.config.CACHE_TTL_S)
    timed_out = False
    if cached:
        found = Found(**cached)
    else:
        # made here, so a timeout keeps the metadata and the routes asked
        found = Found()
        token = _IN_PAPER.set(True)
        try:
            async with asyncio.timeout(PAPER_DEADLINE_S):
                found = await resolve(rt, ident, lambda u, rescue: _cached_read(rt, u, rescue),
                                      read_raw=lambda u: _article_read(rt, u), found=found)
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
                       f"no legally open full text found for {what}: every route is in tried; the metadata and "
                       f"abstract above are what is open")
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


async def open_copy(rt, url, lang, page, within=None):
    """the open full text of the paper behind a paywalled or thin publisher
    page or a script shell (SCRIPT_LOADED), read in its place (url stays the
    page asked for, via names the copy). a shell with no open copy is read
    through the browser, which runs its script. without either, the page as
    it was, with a note and the routes in tried, partial when the fetch's
    deadline cut the search and for a shell. runs inside fetch's read of
    `url`: candidates are read without rescues and without fetch's turns,
    which the read of `url` holds already. a page read inside a paper search
    comes back partial, unsearched."""
    if _IN_PAPER.get():
        # a candidate the paper tool reads, under fetch's own cache key: no
        # search inside its search, and not cached, as a later plain fetch of
        # the page got it from the cache without its open copy (review 2026-11-28)
        return page.model_copy(update={"partial": True})
    why = page.error or paywalled(page.text)
    # bounded by what fetch has left: past its deadline the read of `url`
    # answered "timed out" in place of the page it had read (review 2026-11-27)
    until = None if within is None else asyncio.get_running_loop().time() + within
    doi = doi_in(url) or doi_in(page.via) or doi_in(page.text[:20000])
    pii = "" if doi else (pii_in(url) or pii_in(page.via))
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
                f"the fetch's deadline (FETCH_DEADLINE_S), so no open copy was looked for")
    if not doi:
        return page.with_note(f"{why}; no doi found in the address or the page, so no open copy was looked for "
                              f"(the paper tool takes the article's doi)")
    token = _IN_PAPER.set(True)
    rescue = fetch._RESCUE.set(False)

    async def read(u, rescue):
        # no rescues inside fetch's own read of `url`, whatever the route asks
        u, _, _ = fetch._normalized(u, None, None)
        return await fetch._read(rt, u, lang, False)

    found, timed_out = Found(), False
    try:
        async with asyncio.timeout_at(until):
            found = await resolve(rt, Ident("doi", doi), read, skip=(url, page.via), found=found)
    except TimeoutError:
        timed_out = True
    finally:
        fetch._RESCUE.reset(rescue)
        _IN_PAPER.reset(token)
    tried = [*page.tried, f"article page: {page.via or url}: {why}", *found.tried]
    if not found.text:
        said = (f"the search for an open copy of doi {doi} stopped at the fetch's deadline (FETCH_DEADLINE_S) while "
                f"asking {found.step}; tried names the routes that failed before" if timed_out else
                f"no legally open copy of doi {doi} found (see tried)")
        shell, rendered = bool(SCRIPT_LOADED.search(page.text)), False
        if shell and not timed_out and fetch._RESCUE.get() and "browser" in rt.config.FETCH_RESCUE:
            # a shell with no copy elsewhere (annualreviews' open reviews,
            # 2026-11-28) came back as the shell: a browser runs its script
            better = await fetch._rescue(search.with_limits(rt, FETCH_RESCUE=["browser"]), url, lang, False, False,
                                         page, list(tried), beat=page)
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
        # partial, so not cached: the deadline cut the search, or a shell no
        # browser read, whose article a later read may get; the cut page was
        # cached for a day (review 2026-11-28)
        return page.model_copy(update={"tried": tried, "notes": notes, "partial": page.partial or timed_out or shell})
    meta = found.meta
    authors = list(meta.get("authors") or [])
    return Page(url=url, via=found.source, status=200, kind=found.kind or "article",
                title=meta.get("title", ""), author=", ".join(authors[:3]) + (" et al." if len(authors) > 3 else ""),
                date=meta.get("date", ""), sitename=meta.get("journal", ""), description=meta.get("abstract", ""),
                notes=[f"the article page was {why}; this is the open copy of doi {doi} found through {found.route}",
                       *([f"the doi is crossref's for the elsevier pii {pii} in the address"] if pii else []),
                       *found.notes], tried=tried, text=found.text)
