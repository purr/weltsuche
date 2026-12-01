"""pubmed: a record through ncbi's e-utilities, read from efetch's xml: the
citation, title, authors, abstract with its section labels, keywords, mesh
terms, publication types and ids, then the open full text of its pmc
article, or the text of a book chapter (livertox's) from its page on ncbi's
bookshelf. efetch's text form put every author, collaborator and
affiliation before the abstract: thor's record (37870920) came back as
1,835 characters of names in a research read of 3,000, its abstract cut off
(2026-11-28)."""

import asyncio
import re
from dataclasses import dataclass, field
from datetime import date
from urllib.parse import urlsplit
from xml.etree import ElementTree

from .. import fetch, papers
from ..engines.common import answer_shape
from ..models import Page
from .common import ApiError, _text, api_page

_PUBMED_ID = re.compile(r"^/(\d+)/?$")
# a pmc article's address, its pdf's too: pmc.ncbi.nlm.nih.gov/articles/PMC9909824/ and the older
# www.ncbi.nlm.nih.gov/pmc/articles/PMC9909824/
_PMC_ARTICLE = re.compile(r"^/(?:pmc/)?articles/(PMC\d+)(?:/|/pdf/[^/]+)?$", re.I)
EFETCH = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi"
# the xml of one record: thor's, with 121 investigators and 18 affiliations,
# had 55,906 bytes, a meta-analysis with its 48 references 28,295 (2026-11-28)
RECORD_MAX_CHARS = 2_000_000
# authors named before "et al.", and the entries one list shows
AUTHORS_SHOWN = 6
TERMS_SHOWN = 20
# the pmc full text is waited for this long at most, and never past what the
# fetch's race of routes has left (fetch.route_left): efetch's jats answered
# in 0.4 s, europe pmc's in 28 s and with a 500 after 12 s (2026-11-28)
FULLTEXT_WAIT_S = 15
# a pmc article's own address is read from its jats xml within this, at most
# what the race of routes has left: its page is a javascript cookie wall a
# plain client reads only through the jina reader (seen live 2026-11-28)
PMC_WAIT_S = 30
# a book chapter's page on ncbi's bookshelf is read within this, at most what
# the race of routes has left: a recaptcha check stood before it in one read
# of two, whose text came from the wayback machine after the warm-up and five
# profiles had met the check, 9 s in; the browser, before the wayback machine
# in FETCH_RESCUE, starts in about 10 s (measured 2026-11-29)
CHAPTER_WAIT_S = 30

_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
# the links between records that change what one is worth; comments are left out
_CORRECTIONS = {"RetractionIn": "Retraction in", "RetractionOf": "Retraction of", "ErratumIn": "Erratum in",
                "ExpressionOfConcernIn": "Expression of concern in", "UpdateIn": "Update in"}


@dataclass
class Record:
    """a pubmed record as text, and what the page and the full text need of it."""
    text: str
    title: str = ""
    authors: list = field(default_factory=list)
    date: str = ""
    pmcid: str = ""
    # when pmc releases the article (an embargo), iso
    released: str = ""
    # a book chapter's id on ncbi's bookshelf (NBK548700)
    shelf: str = ""


def _words(el):
    """an element's text, its inline markup (<i>, <sup>) read through, in one line."""
    return " ".join("".join(el.itertext()).split()) if el is not None else ""


def _date(el):
    """(as pubmed shows it, iso) of a date element: Year, Month, Day or a MedlineDate ("2023 Nov-Dec")."""
    if el is None:
        return "", ""
    year, month, day = (_words(el.find(k)) for k in ("Year", "Month", "Day"))
    if not year:
        medline = _words(el.find("MedlineDate"))
        return medline, medline[:4] if medline[:4].isdigit() else ""
    number = int(month) if month.isdigit() else next((i for i, m in enumerate(_MONTHS, 1)
                                                      if month[:3].lower() == m.lower()), 0)
    if not 1 <= number <= 12:
        return " ".join(p for p in (year, month) if p), year
    shown, iso = f"{year} {_MONTHS[number - 1]}", f"{year}-{number:02d}"
    if day.isdigit() and 1 <= int(day) <= 31:
        shown, iso = f"{shown} {int(day)}", f"{iso}-{int(day):02d}"
    return shown, iso


def _authors(holder):
    """(people as pubmed names them, "Loriot Y", and the collective names) of an AuthorList's holder."""
    people, groups = [], []
    for a in holder.findall("AuthorList/Author") if holder is not None else ():
        group = _words(a.find("CollectiveName"))
        if group:
            groups.append(group)
            continue
        name = " ".join(p for p in (_words(a.find("LastName")), _words(a.find("Initials")), _words(a.find("Suffix")))
                        if p)
        if name:
            people.append(name)
    return people, groups


def _byline(people, groups):
    shown = ", ".join(people[:AUTHORS_SHOWN]) + (", et al." if len(people) > AUTHORS_SHOWN else "")
    return "; ".join(p for p in (shown, *groups) if p)


def _abstract(holder):
    """the abstract's paragraphs, each with its label (BACKGROUND: ...)."""
    out = []
    for part in holder.findall("Abstract/AbstractText") if holder is not None else ():
        text, label = _words(part), (part.get("Label") or "").strip()
        if text:
            out.append(f"{label}: {text}" if label else text)
    return out


def _listed(name, terms):
    terms = [t for t in terms if t]
    if not terms:
        return ""
    more = f" ({len(terms) - TERMS_SHOWN} more)" if len(terms) > TERMS_SHOWN else ""
    return f"{name}: {'; '.join(terms[:TERMS_SHOWN])}{more}"


def _mesh(citation):
    out = []
    for heading in citation.findall("MeshHeadingList/MeshHeading"):
        descriptor = heading.find("DescriptorName")
        major = any(el.get("MajorTopicYN") == "Y" for el in heading)
        out.append(_words(descriptor) + ("*" if major else ""))
    return out


def _ids(id_list):
    """{IdType: id} of an ArticleIdList (pubmed, pmc, doi, pii, mid, bookaccession)."""
    return {el.get("IdType"): _words(el) for el in (id_list if id_list is not None else ()) if _words(el)}


def _released(data):
    for when in data.findall("History/PubMedPubDate") if data is not None else ():
        if when.get("PubStatus") == "pmc-release":
            return _date(when)[1]
    return ""


def _journal_record(entry):
    citation = entry.find("MedlineCitation")
    article = citation.find("Article")
    journal = article.find("Journal")
    issue = journal.find("JournalIssue")
    shown, iso = _date(issue.find("PubDate"))
    name = (_words(citation.find("MedlineJournalInfo/MedlineTA")) or _words(journal.find("ISOAbbreviation"))
            or _words(journal.find("Title")))
    volume, number = _words(issue.find("Volume")), _words(issue.find("Issue"))
    pages = _words(article.find("Pagination/MedlinePgn")) or _words(article.find("Pagination/StartPage"))
    ids = _ids(entry.find("PubmedData/ArticleIdList"))
    doi = ids.get("doi") or next((_words(e) for e in article.findall("ELocationID") if e.get("EIdType") == "doi"), "")
    epub, _ = _date(article.find("ArticleDate"))
    cite = f"{name}. {shown}" if name else shown
    if volume:
        cite += f";{volume}" + (f"({number})" if number else "")
    cite += (f":{pages}" if pages else "") + "."
    cite += (f" doi: {doi}." if doi else "") + (f" Epub {epub}." if epub and epub != shown else "")
    title = _words(article.find("ArticleTitle")) or _words(article.find("VernacularTitle"))
    people, groups = _authors(article)
    banks = [_words(b.find("DataBankName")) + " "
             + ", ".join(_words(n) for n in b.findall("AccessionNumberList/AccessionNumber"))
             for b in article.findall("DataBankList/DataBank")]
    corrections = [f"{_CORRECTIONS[c.get('RefType')]}: {_words(c.find('RefSource'))}"
                   for c in citation.findall("CommentsCorrectionsList/CommentsCorrections")
                   if c.get("RefType") in _CORRECTIONS]
    facts = [_listed("Keywords", [_words(k) for k in citation.findall("KeywordList/Keyword")]),
             _listed("MeSH terms", _mesh(citation)),
             _listed("Substances", [_words(c) for c in citation.findall("ChemicalList/Chemical/NameOfSubstance")]),
             _listed("Publication types", [_words(t) for t in article.findall("PublicationTypeList/PublicationType")]),
             _listed("Registered", banks), *corrections[:TERMS_SHOWN],
             " | ".join(f"{label}: {ids[key]}" for key, label in (("pubmed", "PMID"), ("pmc", "PMCID")) if ids.get(key))
             + (f" | DOI: {doi}" if doi else "")]
    paragraphs = [cite, title, _byline(people, groups), *(_abstract(article) or ["No abstract in the record."]),
                  "\n".join(f for f in facts if f)]
    return Record(text="\n\n".join(p for p in paragraphs if p), title=title, authors=people + groups, date=iso,
                  pmcid=papers.pmcid(ids.get("pmc", "")), released=_released(entry.find("PubmedData")))


def _book_record(entry):
    doc = entry.find("BookDocument")
    book = doc.find("Book")
    book_title = _words(book.find("BookTitle"))
    title = _words(doc.find("ArticleTitle")) or book_title
    shown, iso = _date(book.find("PubDate"))
    updated, updated_iso = _date(doc.find("ContributionDate"))
    if not updated:
        updated, updated_iso = _date(doc.find("DateRevised"))
    publisher = ": ".join(p for p in (_words(book.find("Publisher/PublisherLocation")),
                                      _words(book.find("Publisher/PublisherName"))) if p)
    cite = (f"In: {book_title}." if title != book_title else f"{book_title}.") + (f" {publisher};" if publisher else "")
    cite += (f" {shown}." if shown else "") + (f" Updated {updated}." if updated else "")
    ids = {**_ids(entry.find("PubmedBookData/ArticleIdList")), **_ids(doc.find("ArticleIdList"))}
    people, groups = _authors(doc)
    shelf = ids.get("bookaccession", "")
    facts = [_listed("Keywords", [_words(k) for k in doc.findall("KeywordList/Keyword")]),
             _listed("Sections", [_words(s) for s in doc.findall("Sections/Section/SectionTitle")]),
             _listed("Publication types", [_words(t) for t in doc.findall("PublicationType")]),
             " | ".join(f"{label}: {ids[key]}" for key, label in (("pubmed", "PMID"), ("bookaccession", "Bookshelf ID"),
                                                                  ("doi", "DOI")) if ids.get(key))]
    paragraphs = [cite, title, _byline(people, groups), *(_abstract(doc) or ["No abstract in the record."]),
                  "\n".join(f for f in facts if f)]
    # the id goes into the chapter's address
    return Record(text="\n\n".join(p for p in paragraphs if p), title=title, authors=people + groups,
                  date=updated_iso or iso, shelf=shelf if papers.BOOKSHELF_ID.fullmatch(shelf) else "")


def record(xml):
    """the Record of efetch's xml for one pubmed id; None when the answer
    holds no record (efetch's answer to an id it does not know)."""
    try:
        root = ElementTree.fromstring(xml)
    except ElementTree.ParseError as e:
        raise ApiError(f"efetch's xml does not parse ({e})") from e
    with answer_shape(ApiError):
        entry = root.find("PubmedArticle")
        if entry is not None:
            return _journal_record(entry)
        entry = root.find("PubmedBookArticle")
        return _book_record(entry) if entry is not None else None


async def _full_text(rt, rec):
    """(the body of the record's open pmc article, the route's label, notes,
    partial): "" and why without one, partial when that may pass."""
    if rec.released > date.today().isoformat():
        return "", "", [f"{rec.pmcid} is under embargo in pmc until {rec.released}: the record alone"], False
    failures = []
    wait = fetch.route_left(FULLTEXT_WAIT_S)
    try:
        async with asyncio.timeout(wait):
            got = await papers.pmc_jats(rt, rec.pmcid, lambda line, passing: failures.append((line, passing)),
                                        spaced=False)
    except TimeoutError:
        tried = "".join(f"; {line}" for line, _ in failures)
        return "", "", [f"the open full text of {rec.pmcid} did not come within {round(wait, 1):g}s (FULLTEXT_WAIT_S, or "
                        f"what the fetch's routes had left){tried}: the record alone; paper('{rec.pmcid}') reads it"], True
    if got is None:
        said = "; ".join(line for line, _ in failures)
        return "", "", [f"no full text of {rec.pmcid} came from pmc's xml ({said}): the record alone; "
                        f"paper('{rec.pmcid}') asks the other routes"], any(passing for _, passing in failures)
    label, _, body = got
    return body, label, [], False


async def _chapter(rt, rec, lang):
    """(the text of the record's chapter on ncbi's bookshelf, where it was
    read, notes, partial): "" and why without it, partial when that may
    pass. its page is read as fetch reads a page, its rescues included,
    within CHAPTER_WAIT_S."""
    page = f"{papers.BOOKSHELF}{rec.shelf}/"
    wait = fetch.route_left(CHAPTER_WAIT_S)

    # annotated: fetch._read calls itself, and its type was not inferred
    async def read(u) -> Page:
        u, _, _ = fetch._normalized(u, None, None)
        return await fetch._read(rt, u, lang, True)

    try:
        async with asyncio.timeout(wait):
            body, source, notes = await papers.bookshelf_chapter(read, rec.shelf)
    except TimeoutError:
        return "", "", [f"a chapter of a book on ncbi's bookshelf, whose page {page} did not come within "
                        f"{round(wait, 1):g}s (CHAPTER_WAIT_S, or what the fetch's routes had left): the record "
                        f"alone; a fetch of that page reads it by itself"], True
    except papers.RouteFailed as e:
        return "", "", [f"a chapter of a book on ncbi's bookshelf, whose page did not give its text ({e}): the "
                        f"record alone"], e.passing
    return body, source, notes, False


async def pubmed_record(rt, url, lang):
    """a pubmed record through ncbi's e-utilities (efetch's xml) as text,
    and after it the open full text of its pmc article when it has one, or
    the text of its chapter when it is a chapter of a book on ncbi's
    bookshelf (a livertox record)."""
    pmid = _PUBMED_ID.match(urlsplit(url).path).group(1)
    xml = await _text(rt, EFETCH, {"db": "pubmed", "id": pmid, "retmode": "xml"})
    if len(xml) > RECORD_MAX_CHARS:
        raise ApiError(f"efetch's xml of {pmid} runs past {RECORD_MAX_CHARS:,} characters (RECORD_MAX_CHARS)")
    rec = await asyncio.to_thread(record, xml)
    if rec is None:
        raise ApiError(f"pubmed holds no record {pmid}", 404)
    what = "the pubmed record (citation, title, authors, abstract, keywords, mesh terms, publication types, ids)"
    text, notes, partial = rec.text, [f"read through ncbi's e-utilities: {what}, not the full paper"], False
    if rec.pmcid:
        body, label, said, partial = await _full_text(rt, rec)
        notes += said
        if body:
            heading = f"Full text ({rec.pmcid}, open in pmc)"
            notes[0] = (f"read through ncbi's e-utilities: {what} first, then from character {len(text) + 2:,} "
                        f"(the line {heading!r}) the open full text of {rec.pmcid} from {label}")
            text = f"{text}\n\n{heading}\n\n{body}"
    elif rec.shelf:
        body, source, said, partial = await _chapter(rt, rec, lang)
        notes += said
        if body:
            heading = f"Chapter text ({rec.shelf}, ncbi bookshelf)"
            notes[0] = (f"read through ncbi's e-utilities: {what} first, then from character {len(text) + 2:,} "
                        f"(the line {heading!r}) the text of the book chapter {rec.shelf} from its page on ncbi's "
                        f"bookshelf ({source})")
            text = f"{text}\n\n{heading}\n\n{body}"
    authors = rec.authors
    return api_page(url, f"{EFETCH}?db=pubmed&id={pmid}&retmode=xml", text, notes,
                    title=rec.title.removesuffix("."), sitename="pubmed", date=rec.date, partial=partial,
                    author=", ".join(authors[:3]) + (" et al." if len(authors) > 3 else ""))


def pmc_article(url):
    """the pmcid of a pmc article's address, None for any other."""
    parts = urlsplit(url)
    host = (parts.hostname or "").lower().removeprefix("www.")
    if host not in ("pmc.ncbi.nlm.nih.gov", "ncbi.nlm.nih.gov"):
        return None
    m = _PMC_ARTICLE.match(parts.path)
    # the old host keeps its articles under /pmc/ only
    return m.group(1).upper() if m and (host == "pmc.ncbi.nlm.nih.gov" or parts.path.startswith("/pmc/")) else None


async def pmc_record(rt, url, lang):
    """a pmc article through ncbi's e-utilities: its jats xml as text, the
    title and abstract, then the body (papers.pmc_jats)."""
    pmc = pmc_article(url)
    failures = []
    try:
        async with asyncio.timeout(fetch.route_left(PMC_WAIT_S)):
            got = await papers.pmc_jats(rt, pmc, lambda line, passing: failures.append((line, passing)),
                                        europe=False)
    except TimeoutError:
        raise ApiError(f"pmc's jats xml of {pmc} did not come within the time this read has "
                       f"(PMC_WAIT_S, or what the fetch's routes had left)") from None
    if got is None:
        said = "; ".join(line for line, _ in failures)
        raise ApiError(f"pmc's xml holds no full text of {pmc} ({said})",
                       503 if any(passing for _, passing in failures) else None)
    label, front, body = got
    text = "\n\n".join(part for part in (front, body) if part)
    return api_page(url, f"https://pmc.ncbi.nlm.nih.gov/articles/{pmc}/", text,
                    [f"read through ncbi's e-utilities: {pmc} from {label}, its title, abstract and body, each table a "
                     f"line a row; references left out"], title=front.split("\n\n", 1)[0], sitename="pmc")
