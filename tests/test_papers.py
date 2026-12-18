"""offline tests of the paper tool: ids, the article page's tags, jats,
the paywall and title checks, the route order and fetch's open copy. no
network: the registries are canned answers, pages are stand-ins."""

import asyncio
import inspect
import json
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.helpers import MemCache, NullCache, QueueHttp, QuietBreakers, config, resp, run
from weltsuche import net, papers
from weltsuche.engines import openalex
from weltsuche.models import Page
from weltsuche.sites import codehosts

PAGES = Path(__file__).parent / "pages" / "papers"


@pytest.mark.parametrize("asked, kind, value", [
    ("10.1056/NEJMoa1817323", "doi", "10.1056/NEJMoa1817323"),
    ("doi:10.1056/NEJMoa1817323.", "doi", "10.1056/NEJMoa1817323"),
    ("https://doi.org/10.1016/S0140-6736(20)30183-5", "doi", "10.1016/S0140-6736(20)30183-5"),
    ("https://dx.doi.org/10.1000%2Fabc", "doi", "10.1000/abc"),
    ("arXiv:1706.03762", "arxiv", "1706.03762"),
    ("1706.03762v7", "arxiv", "1706.03762"),
    ("hep-th/9901001", "arxiv", "hep-th/9901001"),
    ("https://arxiv.org/pdf/1706.03762v5", "arxiv", "1706.03762"),
    ("pmc7029158", "pmcid", "PMC7029158"),
    ("https://www.ncbi.nlm.nih.gov/pmc/articles/PMC7029158/", "pmcid", "PMC7029158"),
    ("31340094", "pmid", "31340094"),
    ("https://pubmed.ncbi.nlm.nih.gov/31340094/", "pmid", "31340094"),
    ("https://europepmc.org/article/MED/31340094", "pmid", "31340094"),
    ("https://www.nejm.org/doi/full/10.1056/NEJMoa1817323", "url", "https://www.nejm.org/doi/full/10.1056/NEJMoa1817323"),
])
def test_identify_reads_every_kind_of_id(asked, kind, value):
    assert papers.identify(asked) == papers.Ident(kind, value)


def test_identify_refuses_what_names_no_paper():
    with pytest.raises(papers.Unusable, match="is no doi"):
        papers.identify("attention is all you need")


def test_a_doi_loses_what_a_publisher_path_puts_after_it():
    assert papers.doi_in("https://link.springer.com/content/pdf/10.1007/s00134-020-06294-x.pdf") == \
        "10.1007/s00134-020-06294-x"
    assert papers.doi_in("https://www.tandfonline.com/doi/full/10.1080/1/abstract") == "10.1080/1"


def test_pmcid_gets_its_prefix():
    # openalex writes the pmcid as its digits alone
    assert papers.pmcid("7029158") == "PMC7029158"
    assert papers.pmcid("PMC7029158") == "PMC7029158"
    assert papers.pmcid("") == ""
    assert papers.openalex_meta({"ids": {"pmcid": "https://www.ncbi.nlm.nih.gov/pmc/articles/7029158"}})["pmcid"] == \
        "PMC7029158"


def test_page_meta_reads_dublin_core_with_its_doi_scheme_and_json_ld():
    meta = papers.page_meta((PAGES / "article.html").read_text(encoding="utf-8"))
    assert meta == {"title": "Erdafitinib in Locally Advanced or Metastatic Urothelial Carcinoma",
                    "authors": ["Yohann Loriot", "Andrea Necchi"], "journal": "New England Journal of Medicine",
                    "date": "2019-07-25", "doi": "10.1056/NEJMoa1817323",
                    "abstract": "Alterations in the gene encoding FGFR are common in urothelial carcinoma.",
                    "license": "Copyright © 2019 Massachusetts Medical Society. All rights reserved."}


def test_page_meta_reads_highwire_tags():
    meta = papers.page_meta((PAGES / "highwire.html").read_text(encoding="utf-8"))
    assert meta == {"title": "Attention Is All You Need", "authors": ["Vaswani, Ashish", "Shazeer, Noam"],
                    "date": "2017/06/12", "arxiv": "1706.03762", "pdf_url": "https://arxiv.org/pdf/1706.03762"}


def test_jats_text_keeps_sections_and_captions_and_drops_references():
    text = papers.jats_text((PAGES / "jats.xml").read_text(encoding="utf-8"))
    assert text == ("An updated estimation of the risk of transmission of the novel coronavirus (2019-nCov)\n\n"
                    "Abstract\n\nThe basic reproduction number of an infectious agent is the average number of "
                    "infections one case can generate.\n\nIntroduction\n\nCoronaviruses are a group of enveloped "
                    "viruses (Cui et al., 2019).\n\nDaily reported cases.\n\nMethods\n\nWe fitted a model.")


def test_jats_text_keeps_a_tables_rows_and_footnotes():
    # as pmc's xml of a primer paper writes its tables (PMC6988269, 2026-11-28): a break in a cell,
    # footnotes as fn and as p, and a table in alternatives next to its image
    xml = ("<article><body><sec><title>Methods</title><p>The oligonucleotides are in Table 1.</p>"
           '<table-wrap id="t1"><label>Table 1</label><caption><title>Primers and probes</title></caption>'
           "<table><thead><tr><th>Oligonucleotide</th><th>Sequence</th><th>Concentration</th></tr></thead><tbody>"
           "<tr><td>E_Sarbeco_F</td><td>ACAGGTACGTTAATAGTTAATAGCGT</td><td>Use 400 nM per reaction</td></tr>"
           "<tr><td>RdRp_SARSr-P2</td><td>FAM-CAGGTGGAACCTCATCAGGAGATGC-BBQ</td>"
           "<td>Specific for 2019-nCoV.<break/>Use 100 nM per reaction</td></tr></tbody></table>"
           "<table-wrap-foot><fn id='tf1'><label>a</label><p>FAM: 6-carboxyfluorescein.</p></fn></table-wrap-foot>"
           '</table-wrap><table-wrap id="t2"><alternatives><graphic/><table><tbody><tr><td>N gene</td>'
           "<td>N_Sarbeco_F</td></tr></tbody></table></alternatives><table-wrap-foot><p>Final concentrations.</p>"
           "</table-wrap-foot></table-wrap></sec></body></article>")
    assert papers.jats_text(xml) == (
        "Methods\n\nThe oligonucleotides are in Table 1.\n\nPrimers and probes\n\n"
        "| Oligonucleotide | Sequence | Concentration |\n"
        "| E_Sarbeco_F | ACAGGTACGTTAATAGTTAATAGCGT | Use 400 nM per reaction |\n"
        "| RdRp_SARSr-P2 | FAM-CAGGTGGAACCTCATCAGGAGATGC-BBQ | Specific for 2019-nCoV. Use 100 nM per reaction |\n\n"
        "FAM: 6-carboxyfluorescein.\n\n| N gene | N_Sarbeco_F |\n\nFinal concentrations.")


def test_paywalled_names_thin_pages_and_offers():
    assert papers.paywalled("x" * 7999) == "thin: 7999 characters, an abstract page or a stub"
    assert papers.paywalled("Abstract. " + "y" * 9000 + " Access through your institution") == \
        "paywalled: the page offers 'access through your institution'"
    assert papers.paywalled("z" * 9000) == ""


# a pub2web article page as it comes without a browser (eurosurveillance's,
# 2026-11-28): menus, the abstract, the line its script replaces with the
# article, the address of the article's fragment and the references
SHELL_URL = "https://www.journal.example/content/10.1000/shell.1"


def _shell(refs):
    return ("<html><head><title>Journal | A study of examples</title></head><body>"
            '<div class="crumbs"><a href="/">Home</a> <a href="/j">Journal</a> <a href="/j/1">Volume 1</a></div>'
            "<h1>A study of examples</h1>"
            '<div class="abstract"><h2>Abstract</h2><p>Background: we studied examples. Methods: we counted them. '
            "Results: there were many. Conclusion: examples are common.</p></div>"
            '<div class="itemMetricsLoading"><p>Article metrics loading...</p></div>'
            '<div class="itemFullTextLoading"><img src="/images/spinner.gif" alt="Loading full text..." />'
            "<p>Full text loading...</p></div>"
            '<div id="itemFullTextId" class="itemFullTextHtml retrieveFullTextHtml hidden-js-div" '
            'data-fullTexturl="/deliver/fulltext/j/1/2/a.html?itemId=/content/10.1000/shell.1&amp;fmt=ahah">'
            "/deliver/fulltext/j/1/2/a.html?itemId=/content/10.1000/shell.1&amp;fmt=ahah</div><h2>References</h2><ul>"
            + "".join(f"<li>Author A, Author B, Author C. A study of example number {i} in a sample of patients. "
                      f"J Example. 2019;{i}(2):100-10. https://doi.org/10.1000/ref.{i}</li>" for i in range(1, refs + 1))
            + "</ul></body></html>")


SHELL = _shell(80)
SHELL_TEXT = run(papers._extracted_article(SHELL, SHELL_URL)).text


def test_a_page_whose_script_loads_the_article_is_a_shell_not_the_paper():
    text = run(papers._extracted_article(SHELL, SHELL_URL)).text
    assert papers.paywalled(text) == "a shell: the page says 'Full text loading...' where its script puts the article"
    # a review's reference list puts its shell past the 30,000 characters the paywall offers are looked for in
    text = run(papers._extracted_article(_shell(300), SHELL_URL)).text
    assert len(text) > 30000
    assert papers.paywalled(text) == "a shell: the page says 'Full text loading...' where its script puts the article"
    # an article that mentions the words, and the loading lines a rendered page keeps in its other tabs
    article = ("w " * 5000 + "\nThe journal's page said full text loading... until its script ran.\n"
               "Article metrics loading...\nData & Media loading...\n")
    assert papers.paywalled(article) == ""


def test_carries_title_wants_the_title_at_the_head_not_its_words_anywhere():
    title = "An updated estimation of the risk of transmission of the novel coronavirus (2019-nCov)"
    # a paper that cites it in its opening lines (found live 2026-11-25)
    citing = ("Why is it difficult to accurately predict the COVID-19 epidemic? An updated estimation of the "
              "transmission risk was given by Tang et al. for the novel coronavirus 2019-nCov ...")
    assert not papers.carries_title(citing, title)
    assert papers.carries_title("Infectious Disease Modelling 5 (2020)\nAn updated estimation of the risk of "
                                "transmission of the novel coronavirus (2019-nCov)\nBiao Tang", title)
    # a pdf's ligature
    assert papers.carries_title("Why is it diﬃcult to predict epidemics", "Why is it difficult to predict epidemics")


def test_openalex_links_put_the_best_location_and_its_pdf_first():
    work = {"best_oa_location": {"is_oa": True, "pdf_url": "https://a.example/p.pdf",
                                 "landing_page_url": "https://a.example/p", "source": {"display_name": "A"}},
            "locations": [{"is_oa": False, "landing_page_url": "https://closed.example/"},
                          {"is_oa": True, "landing_page_url": "https://repo.example/1", "source": {"display_name": "Repo"}}]}
    assert papers.openalex_links(work) == [
        ("openalex best_oa_location pdf_url", "https://a.example/p.pdf"),
        ("openalex best_oa_location landing_page_url", "https://a.example/p"),
        ("openalex location (Repo) landing_page_url", "https://repo.example/1"),
    ]


# -- the route order, with canned registries --------------------------------------------

def _resp(status, body):
    text = body if isinstance(body, str) else json.dumps(body)
    return SimpleNamespace(status_code=status, text=text, url="https://x.example/",
                           headers={"content-type": "application/json"}, json=lambda: json.loads(text))


class Http:
    """answers by url prefix: a response, or an exception it raises."""

    def __init__(self, answers, breakers=None):
        self.answers, self.sent, self.params, self.queues = answers, [], [], []
        self.breakers = breakers or QuietBreakers()

    async def request(self, name, method, url, **kw):
        self.sent.append(url)
        self.params.append((url, kw.get("params")))
        # the queue a request is spaced in (net.Http: its bucket, by default the session's name) and its gap
        self.queues.append((url, kw.get("bucket") or name, kw.get("gap")))
        for prefix, answer in self.answers.items():
            if url.startswith(prefix):
                if isinstance(answer, Exception):
                    raise answer
                # a registry that is slow to answer, as an async function
                return await answer() if inspect.iscoroutinefunction(answer) else answer
        return _resp(404, {"error": "not found"})


JATS = (PAGES / "jats.xml").read_text(encoding="utf-8")


DOI = "10.1016/j.idm.2020.02.001"


def _rt(answers, breakers=None):
    return SimpleNamespace(http=Http(answers, breakers), config=config(CACHE_TTL_S=60, FETCH_MAX_CHARS=1000))


def _registries(**over):
    answers = {
        "https://api.crossref.org/works/": _resp(200, {"message": {
            "DOI": DOI, "title": ["An updated estimation of the risk of transmission"],
            "author": [{"given": "Biao", "family": "Tang"}], "container-title": ["Infectious Disease Modelling"],
            "issued": {"date-parts": [[2020]]}}}),
        "https://api.openalex.org/works/": _resp(200, {
            "doi": f"https://doi.org/{DOI}", "ids": {"pmid": "https://pubmed.ncbi.nlm.nih.gov/32099934",
                                                    "pmcid": "https://www.ncbi.nlm.nih.gov/pmc/articles/7029158"},
            "best_oa_location": {"is_oa": True, "pdf_url": "https://www.sciencedirect.com/x/pdf"},
            "open_access": {"oa_status": "gold"}}),
        "https://www.ebi.ac.uk/europepmc/webservices/rest/search": _resp(200, {"resultList": {"result": []}}),
        "https://api.semanticscholar.org/": _resp(200, {"openAccessPdf": None}),
        "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi": _resp(200, JATS),
    }
    answers.update(over)
    return answers


def _refusing_reader(seen):
    async def read(url, rescue, raw=False):
        seen.append((url, rescue))
        return Page(url=url, error="http 403 (cf-mitigated: challenge)")
    return read


def test_resolve_falls_through_the_routes_to_pmc_jats(monkeypatch):
    monkeypatch.setattr(papers, "FULL_TEXT_MIN_CHARS", 100)
    monkeypatch.setattr(papers, "JATS_BODY_MIN_CHARS", 50)
    rt, seen = _rt(_registries()), []
    found = run(papers.resolve(rt, papers.Ident("doi", DOI), _refusing_reader(seen)))
    assert found.route == "pmc jats xml (ncbi efetch)"
    assert found.source == "https://pmc.ncbi.nlm.nih.gov/articles/PMC7029158/"
    assert found.text.startswith("An updated estimation of the risk of transmission of the novel coronavirus")
    assert found.tried == ["openalex best_oa_location pdf_url: https://www.sciencedirect.com/x/pdf: "
                           "http 403 (cf-mitigated: challenge)", "semantic scholar: no openAccessPdf"]
    # the openalex pdf, read once and without fetch's rescues
    assert seen == [("https://www.sciencedirect.com/x/pdf", False)]
    assert (found.meta["doi"], found.meta["pmid"], found.meta["pmcid"], found.meta["title"]) == (
        DOI, "32099934", "PMC7029158", "An updated estimation of the risk of transmission")
    # efetch is asked with the digits; europe pmc's slow xml is not asked once efetch answered
    assert ("https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi", {"db": "pmc", "id": "7029158"}) in \
        rt.http.params
    assert not any("fullTextXML" in u for u in rt.http.sent)


def test_resolve_names_every_route_when_nothing_is_open(monkeypatch):
    monkeypatch.setattr(papers, "FULL_TEXT_MIN_CHARS", 100)
    rt = _rt(_registries(**{
        "https://api.openalex.org/works/": _resp(200, {"doi": f"https://doi.org/{DOI}", "open_access": {"oa_status": "closed"}}),
        "https://api.core.ac.uk/": _resp(429, ""),
    }))

    async def search(rt, query, **kw):
        assert query == '"An updated estimation of the risk of transmission"' and kw["filetype"] == "pdf"
        return SimpleNamespace(results=[SimpleNamespace(url="https://sci-hub.example/x.pdf")])

    monkeypatch.setattr(papers.search, "search", search)
    found = run(papers.resolve(rt, papers.Ident("doi", DOI), _refusing_reader([])))
    assert found.text == ""
    # the shadow library routes (sci-hub mirrors, libgen, anna's archive) are
    # tried after core, each naming its failure before the author-copy search
    scihub_errors = [f"sci-hub ({m.split('//')[-1]}): http 403 (cf-mitigated: challenge)"
                     for m in papers._SCIHUB_MIRRORS]
    annas_errors = [f"anna's archive ({h.split('//')[-1]}): http 403 (cf-mitigated: challenge)" for h in papers._ANNAS_HOSTS]
    assert found.tried == (["openalex: no open location (closed)", "semantic scholar: no openAccessPdf",
                             "pmc: not a pmc article (no pmcid)", "core: http 429",
                             *scihub_errors,
                             "libgen scimag: http 403 (cf-mitigated: challenge)",
                             *annas_errors,
                             'author copies: the search for "An updated estimation of the risk of transmission" as pdf '
                             'found none'])


def test_resolve_reads_the_open_copy_behind_a_shell():
    async def read_raw(url):
        return Page(url=url, via=SHELL_URL, status=200, kind="raw", text=SHELL)

    async def read(url, rescue, raw=False):
        if url == "https://www.sciencedirect.com/x/pdf":
            return Page(url=url, kind="pdf",
                        text="An updated estimation of the risk of transmission\n" + "Methods. " * 1000)
        return Page(url=url, error="http 404")

    found = run(papers.resolve(_rt(_registries()), papers.Ident("doi", DOI), read, read_raw=read_raw))
    assert (found.route, found.source) == ("openalex best_oa_location pdf_url", "https://www.sciencedirect.com/x/pdf")
    assert found.tried == [f"article page: {SHELL_URL}: a shell: the page says 'Full text loading...' where its "
                           f"script puts the article"]


CHAPTER = "https://www.ncbi.nlm.nih.gov/books/NBK548700/"
CHAPTER_ARCHIVED = "https://web.archive.org/web/20260509144051id_/https://www.ncbi.nlm.nih.gov/books/NBK548700/"
# europe pmc's record of livertox's hydrocodone (pmid 31644010), trimmed (2026-11-29)
LIVERTOX = {"https://www.ebi.ac.uk/europepmc/webservices/rest/search":
            _resp(200, (PAGES / "europepmc_livertox.json").read_text(encoding="utf-8")),
            "https://api.openalex.org/works/": _resp(200, {"open_access": {"oa_status": "closed"}})}


def _shelf_reader(seen, page):
    async def read(url, rescue, raw=False):
        seen.append((url, rescue, raw))
        return page if url == CHAPTER else Page(url=url, error="http 404")
    return read


def test_resolve_reads_a_bookshelf_chapter_that_europe_pmc_names():
    # livertox's records had no full text: no doi, no pmcid, no open location (2026-11-28)
    seen, html = [], (Path(__file__).parent / "pages" / "pubmed" / "bookshelf_NBK548700.html").read_text(encoding="utf-8")
    chapter = Page(url=CHAPTER, via=CHAPTER_ARCHIVED, status=200, kind="raw", text=html,
                   notes=["read from an archived copy on web.archive.org of 2026-05-09"])
    rt = _rt(_registries(**LIVERTOX))
    found = run(papers.resolve(rt, papers.Ident("pmid", "31644010"), _shelf_reader(seen, chapter)))
    assert (found.route, found.source, found.kind) == ("ncbi bookshelf", CHAPTER_ARCHIVED, "article")
    assert found.text.startswith("OVERVIEW\n\nIntroduction\n\nHydrocodone is a semisynthetic, moderately potent")
    assert found.text.endswith("| Hydrocodone | 125-29-1 | C18-H21-N-O3 |  |") and "Similar articles" not in found.text
    assert (found.meta["bookshelf"], found.meta["title"]) == ("NBK548700", "Hydrocodone")
    assert found.notes == ["read from an archived copy on web.archive.org of 2026-05-09"] and found.tried == []
    # its page read once, with the rescues (a recaptcha check stood before it), and no later route asked
    assert seen == [(CHAPTER, True, True)]
    assert not any("semanticscholar" in u for u in rt.http.sent)


def test_a_bookshelf_chapter_whose_page_fails_is_named_in_tried_and_the_routes_go_on():
    seen = []
    wall = Page(url=CHAPTER, error="blocked: the page is a bot wall ('checking your browser'), not the content")
    found = run(papers.resolve(_rt(_registries(**LIVERTOX)), papers.Ident("pmid", "31644010"), _shelf_reader(seen, wall)))
    assert found.text == ""
    assert found.tried[:3] == [f"ncbi bookshelf: {CHAPTER}: blocked: the page is a bot wall ('checking your browser'), "
                               f"not the content", "openalex: no open location (closed)",
                               "semantic scholar: no openAccessPdf"]
    # a record that names no chapter, or one that is no id of the bookshelf's, asks no chapter
    record = json.loads((PAGES / "europepmc_livertox.json").read_text(encoding="utf-8"))
    for bookid in (None, "NBK548700/../x", 548700):
        record["resultList"]["result"][0]["bookid"] = bookid
        seen.clear()
        rt = _rt(_registries(**{**LIVERTOX, "https://www.ebi.ac.uk/europepmc/webservices/rest/search": _resp(200, record)}))
        found = run(papers.resolve(rt, papers.Ident("pmid", "31644010"), _shelf_reader(seen, wall)))
        assert not any(url.startswith(papers.BOOKSHELF) for url, _, _ in seen) and found.meta["title"] == "Hydrocodone"


def test_paper_reply_without_an_open_copy_says_so_with_the_doi(monkeypatch):
    async def resolve(rt, ident, read, read_raw=None, skip=(), found=None):
        return papers.Found(meta={"doi": DOI, "title": "T"}, tried=["openalex: no open location (closed)"],
                            shadows=True)

    monkeypatch.setattr(papers, "resolve", resolve)
    rt = SimpleNamespace(cache=NullCache(), config=SimpleNamespace(CACHE_TTL_S=60, FETCH_MAX_CHARS=1000))
    reply = run(papers.paper(rt, DOI))
    # the shadow libraries were asked too: "no legally open full text" said less than was searched (2026-11-28)
    assert reply.error == (f"no full text found for doi {DOI}: no open copy, and no shadow library had one; every "
                           f"route is in tried; the metadata and abstract above are what is open")
    assert reply.tried == ["openalex: no open location (closed)"] and reply.text == ""
    # a paper without its text is not cached
    assert rt.cache.puts == []


def test_paper_slices_the_text_like_fetch(monkeypatch):
    async def resolve(rt, ident, read, read_raw=None, skip=(), found=None):
        # 000001002...099: the text at the offset differs from the text at 0
        return papers.Found(meta={"doi": DOI}, text="".join(f"{i:03d}" for i in range(100)),
                            source="https://repo.example/p.pdf", route="openalex best_oa_location pdf_url")

    monkeypatch.setattr(papers, "resolve", resolve)
    rt = SimpleNamespace(cache=NullCache(), config=SimpleNamespace(CACHE_TTL_S=60, FETCH_MAX_CHARS=1000))
    reply = run(papers.paper(rt, f"https://doi.org/{DOI}", max_chars=250, offset=10))
    assert (reply.chars_total, reply.offset, reply.chars_returned, reply.truncated, reply.next_offset) == (
        300, 10, 250, True, 260)
    assert reply.text.startswith("030040050060") and reply.text.endswith("208308408508")
    assert reply.fulltext_url == "https://repo.example/p.pdf"
    assert rt.cache.puts == [f"paper|v3|doi|{DOI}"]


def test_paper_reads_a_github_candidate_without_the_login(monkeypatch):
    # a registry or a search hit picks the candidate: read signed in, a private repository's text was kept under
    # paper|v2|doi|... (v3 since), which no login scopes, and an anonymous call was served it (review 2026-12-17)
    sent = []

    async def read_api(rt, api, *args, headers=None, **kw):
        sent.append((headers or {}).get("Authorization"))
        if api.endswith("/readme"):
            raise codehosts.ApiError("http 404", 404)
        return {"full_name": "demo/project", "description": "MARKER " * 40}

    async def resolve(rt, ident, read, read_raw=None, skip=(), found=None):
        page = await read("https://github.com/demo/project", False)
        found.text, found.source = page.text, page.url
        return found

    monkeypatch.setattr(codehosts, "_json", read_api)
    monkeypatch.setattr(codehosts.github, "_token", {"value": "token-of-alice", "at": time.monotonic()})
    monkeypatch.setattr(papers, "resolve", resolve)
    rt = SimpleNamespace(config=config(GITHUB_AUTH="gh"), cache=MemCache())
    reply = run(papers.paper(rt, DOI))
    assert "MARKER" in reply.text
    assert sent == [None, None]
    assert not any(k.startswith("member-") for k in rt.cache.data)

# -- fetch's open copy ------------------------------------------------------------------------

def test_wants_copy_only_for_failed_or_thin_publisher_pages():
    walled = Page(url="https://doi.org/10.1/x", error="http 403 (cf-mitigated: challenge)")
    assert papers.wants_copy("https://doi.org/10.1/x", walled)
    assert papers.wants_copy("https://www.nejm.org/doi/full/10.1056/x", Page(url="u", text="Abstract " * 100))
    assert not papers.wants_copy("https://www.nejm.org/doi/full/10.1056/x", Page(url="u", text="w " * 9000))
    assert not papers.wants_copy("https://example.com/blog", walled)


def test_a_shell_behind_a_doi_or_on_eurosurveillance_wants_the_open_copy():
    shell = Page(url=SHELL_URL, text=SHELL_TEXT)
    assert papers.wants_copy("https://doi.org/10.2807/1560-7917.ES.2020.25.3.2000045", shell)
    # research reads the article page a search hit links
    assert papers.wants_copy("https://www.eurosurveillance.org/content/10.2807/1560-7917.ES.2020.25.3.2000045", shell)


def test_a_table_or_figure_page_of_an_article_is_read_as_it_is():
    # eurosurveillance's table page holds the rows asked for in 1,557 characters (2026-11-28)
    rows = Page(url="u", text="| E gene | E_Sarbeco_F | ACAGGTACGTTAATAGTTAATAGCGT | Use 400 nM per reaction |")
    doi = "10.2807/1560-7917.ES.2020.25.3.2000045"
    assert not papers.wants_copy(f"https://www.eurosurveillance.org/content/table/{doi}.t1", rows)
    assert not papers.wants_copy(f"https://www.eurosurveillance.org/content/figure/{doi}.f1", rows)
    assert papers.wants_copy(f"https://www.eurosurveillance.org/content/{doi}", rows)


def _read_page(monkeypatch, page, resolve, cache, **limits):
    """fetch's read of `page`'s url, its load a stand-in and resolve the one given."""
    async def load(rt, url, lang, raw, **kw):
        return page

    monkeypatch.setattr(papers.fetch, "_load_once", load)
    monkeypatch.setattr(papers, "resolve", resolve)
    rt = SimpleNamespace(config=config(**limits), cache=cache)
    return run(papers.fetch._read_page(rt, "key", page.url, "en", False, "auto", True))


THIN = Page(url="https://doi.org/10.1000/x", status=200, text="Abstract " * 100)


def test_an_open_copy_search_the_deadline_cuts_is_not_cached(monkeypatch):
    async def resolve(rt, ident, read, read_raw=None, skip=(), found=None):
        found.step = "openalex's open locations"
        await asyncio.sleep(30)  # registries that do not answer

    monkeypatch.setattr(papers.fetch, "DEADLINE_MARGIN_S", 0.5)
    monkeypatch.setattr(papers.fetch, "RESCUE_MIN_LEFT_S", 0.5)
    cache = MemCache()
    page = _read_page(monkeypatch, THIN, resolve, cache, FETCH_DEADLINE_S=2)
    assert (page.text, page.partial, cache.data) == ("Abstract " * 100, True, {})
    # the search asks the shadow libraries too: "a copy", as its other replies name what was searched
    assert page.notes == ["the search for a copy of doi 10.1000/x stopped at the fetch's deadline "
                          "(FETCH_DEADLINE_S) while asking openalex's open locations; tried names the routes that "
                          "failed before"]


def test_an_open_copy_search_that_found_none_is_cached(monkeypatch):
    async def resolve(rt, ident, read, read_raw=None, skip=(), found=None):
        found.tried.append("openalex: no open location (closed)")
        found.shadows = True
        return found

    cache = MemCache()
    page = _read_page(monkeypatch, THIN, resolve, cache)
    assert (page.partial, list(cache.data)) == (False, ["key"])
    assert page.notes == ["no copy of doi 10.1000/x found: no open copy, and no shadow library had one (see tried)"]


def test_a_pii_lookup_the_deadline_cuts_comes_back_partial(monkeypatch):
    async def get(rt, url, params=None, as_json=True):
        await asyncio.sleep(5)  # crossref not answering

    monkeypatch.setattr(papers, "_get", get)
    url = "https://www.sciencedirect.com/science/article/pii/S0140673620301835"
    out = run(papers.open_copy(None, url, "en", Page(url=url, status=200, text="Abstract " * 100), within=0.2))
    assert (out.partial, out.text) == (True, "Abstract " * 100)
    assert out.notes == ["thin: 900 characters, an abstract page or a stub; no doi in the address or the page, and "
                         "crossref gave none for its elsevier pii S0140673620301835 before the fetch's deadline "
                         "(FETCH_DEADLINE_S), so no open copy was looked for"]


def test_a_publisher_page_the_paper_tool_reads_is_not_cached_without_its_open_copy(monkeypatch):
    # a doi link: the article page itself is the pub2web reader's
    url = "https://doi.org/10.2807/1560-7917.ES.2020.25.3.2000045"

    async def load(rt, url, lang, raw, **kw):
        return Page(url=url, status=200, text=SHELL_TEXT)

    async def resolve(*a, **kw):
        raise AssertionError("an open copy was looked for inside the paper's own search")

    monkeypatch.setattr(papers.fetch, "_load_once", load)
    monkeypatch.setattr(papers, "resolve", resolve)
    rt = SimpleNamespace(config=config(), cache=MemCache())
    # a candidate read of the paper tool, under fetch's own cache key
    token = papers._IN_PAPER.set(True)
    try:
        page = run(papers._cached_read(rt, url))
    finally:
        papers._IN_PAPER.reset(token)
    assert (page.partial, page.notes, rt.cache.data) == (True, [], {})


# the shell once a browser ran its script: the article where the line was
RENDERED = SHELL_TEXT.replace("Full text loading...", "Introduction\n" + "We counted the examples one by one. " * 300)
SHELL_SAID = "a shell: the page says 'Full text loading...' where its script puts the article"


def _rendered(text):
    return lambda url: Page(url=url, via="browser", status=200, kind="article", text=text,
                            notes=["rendered in a real browser (camoufox, www.journal.example)"])


def _no_copy_then_render(monkeypatch, answer):
    """open_copy of the shell with no open copy anywhere, the browser
    answering answer(url); (reply, the urls the browser was sent)."""
    sent = []

    async def resolve(rt, ident, read, read_raw=None, skip=(), found=None):
        return papers.Found(meta={"title": "A study of examples"}, tried=["openalex: no open location (closed)"],
                            shadows=True)

    async def render(rt, url, lang, raw, document, **kw):
        sent.append(url)
        return answer(url)

    monkeypatch.setattr(papers, "resolve", resolve)
    monkeypatch.setattr(papers.fetch.browser, "read", render)
    shell = Page(url=SHELL_URL, status=200, kind="article", text=SHELL_TEXT)
    return run(papers.open_copy(SimpleNamespace(config=config()), SHELL_URL, "en", shell)), sent


def test_a_shell_with_no_open_copy_is_read_through_the_browser(monkeypatch):
    out, sent = _no_copy_then_render(monkeypatch, _rendered(RENDERED))
    assert sent == [SHELL_URL]
    assert (out.url, out.via, out.text, out.partial, out.error) == (SHELL_URL, "browser", RENDERED, False, "")
    assert out.tried == [f"article page: {SHELL_URL}: {SHELL_SAID}", "openalex: no open location (closed)"]
    assert out.notes == ["rendered in a real browser (camoufox, www.journal.example)",
                         f"the article page was {SHELL_SAID}; no copy of doi 10.1000/shell.1 found: no open copy, and "
                         f"no shadow library had one (see tried), so a real browser ran its script"]


def test_a_shell_the_browser_could_not_read_comes_back_partial(monkeypatch):
    said = ["no copy of doi 10.1000/shell.1 found: no open copy, and no shadow library had one (see tried)"]
    route = "fetch with route='browser' runs the page's script, which puts the article in"
    before = [f"article page: {SHELL_URL}: {SHELL_SAID}", "openalex: no open location (closed)"]
    # the script had not put the article in yet
    out, sent = _no_copy_then_render(monkeypatch, _rendered(SHELL_TEXT + "\nShare this article"))
    assert (sent, out.text, out.partial, out.notes) == ([SHELL_URL], SHELL_TEXT, True, said)
    assert out.tried == [*before, f"browser: {SHELL_SAID}"]
    # the browser failed: its reason is in tried, and the note names its route
    out, sent = _no_copy_then_render(monkeypatch, lambda url: Page(url=url, error="browser route: camoufox failed"))
    assert (sent, out.text, out.partial, out.notes) == ([SHELL_URL], SHELL_TEXT, True, [*said, route])
    assert out.tried == [*before, "browser: browser route: camoufox failed"]
    # fetch(rescue=False): no browser
    token = papers.fetch._RESCUE.set(False)
    try:
        out, sent = _no_copy_then_render(monkeypatch, _rendered(RENDERED))
    finally:
        papers.fetch._RESCUE.reset(token)
    assert (sent, out.text, out.partial, out.notes, out.tried) == ([], SHELL_TEXT, True, [*said, route], before)


def test_open_copy_without_a_doi_keeps_the_page_and_says_why():
    page = Page(url="https://www.sciencedirect.com/science/article/pii/S1", error="http 403")
    out = run(papers.open_copy(None, page.url, "en", page))
    assert out.error == "http 403"
    assert out.notes == ["http 403; no doi found in the address or the page, so no open copy was looked for "
                         "(the paper tool takes the article's doi)"]


def test_an_elsevier_pii_in_the_address_is_looked_up_for_its_doi(monkeypatch):
    assert papers.pii_in("https://www.sciencedirect.com/science/article/pii/S0140673620301835") == "S0140673620301835"
    lancet = "https://www.thelancet.com/journals/lancet/article/PIIS0140-6736(20)30183-5/fulltext"
    assert papers.pii_in(lancet) == "S0140673620301835"
    assert papers.pii_in("https://www.sciencedirect.com/science/article/pii/S1") == ""
    asked, resolved = [], []

    async def get(rt, url, params=None, as_json=True):
        asked.append((url, params))
        # crossref's answer, as it came on 2026-11-26
        return {"status": "ok", "message": {"total-results": 1, "items": [{"DOI": "10.1016/s0140-6736(20)30183-5"}]}}

    async def resolve(rt, ident, read, read_raw=None, skip=(), found=None):
        resolved.append(ident)
        return papers.Found(meta={"title": "Clinical features"}, text="full text", source="https://pmc.example/1",
                            route="openalex best_oa_location", kind="paper")

    monkeypatch.setattr(papers, "_get", get)
    monkeypatch.setattr(papers, "resolve", resolve)
    url = "https://www.sciencedirect.com/science/article/pii/S0140673620301835"
    out = run(papers.open_copy(None, url, "en", Page(url=url, error="http 403")))
    assert asked == [("https://api.crossref.org/works",
                      {"filter": "alternative-id:S0140673620301835", "rows": 2, "select": "DOI"})]
    assert resolved == [papers.Ident("doi", "10.1016/s0140-6736(20)30183-5")]
    assert (out.text, out.via, out.error) == ("full text", "https://pmc.example/1", "")
    assert out.notes[1] == "the doi is crossref's for the elsevier pii S0140673620301835 in the address"


@pytest.mark.parametrize("answer, why", [
    # net.Http.request raises Blocked for a toll it cannot pay, whatever check says
    (net.Blocked("anubis challenge again right after paying it"),
     "blocked: anubis challenge again right after paying it"),
    # crossref's items as bare strings
    (_resp(200, {"message": {"items": ["S0140673620301835"]}}),
     "the answer has another shape than its api documents (AttributeError: 'str' object has no attribute 'get')"),
])
def test_a_pii_lookup_that_fails_keeps_the_page_and_says_why(answer, why):
    # both raised out of open_copy, and fetch answered with an internal error in place of the page
    url = "https://www.sciencedirect.com/science/article/pii/S0140673620301835"
    out = run(papers.open_copy(_rt({"https://api.crossref.org/works": answer}), url, "en",
                               Page(url=url, error="http 403")))
    assert out.error == "http 403"
    assert out.notes == [f"http 403; no doi in the address or the page, and crossref gave none for its elsevier pii "
                         f"S0140673620301835 ({why}), so no open copy was looked for"]


def test_open_copy_reads_the_copy_in_place_of_the_page(monkeypatch):
    async def resolve(rt, ident, read, read_raw=None, skip=(), found=None):
        assert ident == papers.Ident("doi", "10.1000/x") and read_raw is None
        assert set(skip) == {"https://doi.org/10.1000/x", "https://pub.example/a"}
        return papers.Found(meta={"title": "T", "authors": ["A", "B", "C", "D"], "journal": "J", "date": "2020"},
                            text="full text", source="https://pmc.ncbi.nlm.nih.gov/articles/PMC1/",
                            route="pmc jats xml (ncbi efetch)", kind="paper", tried=["semantic scholar: http 429"])

    monkeypatch.setattr(papers, "resolve", resolve)
    page = Page(url="https://doi.org/10.1000/x", via="https://pub.example/a", error="http 403", tried=["direct: http 403"])
    out = run(papers.open_copy(None, page.url, "en", page))
    assert (out.url, out.via, out.text, out.author, out.error) == (
        "https://doi.org/10.1000/x", "https://pmc.ncbi.nlm.nih.gov/articles/PMC1/", "full text", "A, B, C et al.", "")
    assert out.tried == ["direct: http 403", "article page: https://pub.example/a: http 403", "semantic scholar: http 429"]
    assert out.notes == ["the article page was http 403; this is the open copy of doi 10.1000/x found through pmc jats "
                         "xml (ncbi efetch)"]


def test_shadow_libraries_are_never_read():
    found = papers.Found()
    reader = papers._Reader(None, found)
    assert not run(reader.take("openalex location", "https://sci-hub.se/10.1/x"))
    assert found.tried == ["openalex location: https://sci-hub.se/10.1/x: refused, a shadow library"]


# -- onion addresses, answers of another shape, the deadline ----------------------------------

ONION_ARTICLE = "http://" + "a" * 56 + ".onion/article/1"


def test_paper_refuses_an_onion_address_before_any_registry_or_cache(monkeypatch):
    async def resolve(*a, **kw):
        raise AssertionError("the onion page's doi and title went to the registries")

    class Cache:
        async def get(self, key, ttl):
            raise AssertionError("an onion address went into a cache key")

    monkeypatch.setattr(papers, "resolve", resolve)
    rt = SimpleNamespace(cache=Cache(), config=SimpleNamespace(CACHE_TTL_S=60, FETCH_MAX_CHARS=1000))
    reply = run(papers.paper(rt, ONION_ARTICLE))
    assert (reply.id, reply.text) == (ONION_ARTICLE, "")
    assert reply.error == ("refused: an onion address is read through tor by fetch; the paper tool asks clear-web "
                           "registries and search engines")


def test_an_onion_address_an_api_names_is_never_read():
    read = []

    async def reader(url, rescue):
        read.append(url)
        return Page(url=url, text="w " * 9000)

    found = papers.Found()
    taker = papers._Reader(reader, found)
    assert not run(taker.take("openalex best_oa_location pdf_url", "http://" + "d" * 56 + ".onion/copy.pdf"))
    # a gateway's copy carries the address in its query
    assert not run(taker.take("core download", "https://gateway.example/get?u=" + "e" * 56 + ".onion"))
    assert read == []
    assert found.tried == ["openalex best_oa_location pdf_url: refused, an onion address, read through tor only "
                           "when it is asked for itself", "core download: refused, an onion address, read through "
                           "tor only when it is asked for itself"]


def test_answers_of_another_shape_are_named_in_tried_not_raised(monkeypatch):
    monkeypatch.setattr(papers, "FULL_TEXT_MIN_CHARS", 100)
    doi = "10.1101/2020.01.01.000001"
    rt = _rt(_registries(**{
        "https://api.crossref.org/works/": _resp(200, {"message": {"DOI": doi, "title": ["A preprint"]}}),
        "https://api.openalex.org/works/": _resp(200, {"doi": f"https://doi.org/{doi}",
                                                       "open_access": {"oa_status": "closed"}}),
        "https://api.semanticscholar.org/": _resp(200, {"openAccessPdf": "https://x.example/p.pdf"}),
        "https://api.biorxiv.org/details/biorxiv/": _resp(200, {"collection": "not a list"}),
        "https://api.biorxiv.org/details/medrxiv/": _resp(200, {"collection": [{"version": 2,
                                                                                 "license": {"type": "cc_by"}}]}),
        "https://api.core.ac.uk/": _resp(200, {"results": {"fullText": "x"}}),
    }))
    found = run(papers.resolve(rt, papers.Ident("doi", doi), _refusing_reader([])))
    shape = "the answer has another shape than its api documents (AttributeError: 'str' object has no attribute 'get')"
    medrxiv = f"https://www.medrxiv.org/content/{doi}v2"
    scihub_errors = [f"sci-hub ({m.split('//')[-1]}): http 403 (cf-mitigated: challenge)"
                     for m in papers._SCIHUB_MIRRORS]
    annas_errors = [f"anna's archive ({h.split('//')[-1]}): http 403 (cf-mitigated: challenge)" for h in papers._ANNAS_HOSTS]
    assert found.text == ""
    assert found.tried == ["openalex: no open location (closed)", f"semantic scholar: {shape}",
                           "pmc: not a pmc article (no pmcid)", f"biorxiv api: {shape}",
                           f"medrxiv full text: {medrxiv}.full: http 403 (cf-mitigated: challenge)",
                           f"medrxiv pdf: {medrxiv}.full.pdf: http 403 (cf-mitigated: challenge)",
                           f"core: {shape}", *scihub_errors,
                           "libgen scimag: http 403 (cf-mitigated: challenge)",
                           *annas_errors]
    # a licence that is no string would end the reply as a validation error
    assert found.meta.get("license", "") == ""


def test_a_europe_pmc_record_of_another_shape_is_a_note(monkeypatch):
    # resolve read the doi of a record that was a string, and the paper tool raised
    monkeypatch.setattr(papers, "FULL_TEXT_MIN_CHARS", 100)
    monkeypatch.setattr(papers, "JATS_BODY_MIN_CHARS", 50)
    rt = _rt(_registries(**{"https://www.ebi.ac.uk/europepmc/webservices/rest/search":
                            _resp(200, {"resultList": {"result": ["PMC7029158"]}})}))
    found = run(papers.resolve(rt, papers.Ident("pmcid", "PMC7029158"), _refusing_reader([])))
    assert found.notes == ["metadata: europe pmc: the answer has another shape than its api documents (its record "
                           "is a json str)"]
    assert found.route == "pmc jats xml (ncbi efetch)"


def test_json_ld_values_of_another_type_are_left_out(monkeypatch):
    # schema.org allows an array for any value: a datePublished of two dates and an author whose
    # name was an array raised a ValidationError out of the paper tool
    ld = {"@type": "ScholarlyArticle", "headline": "A study of examples", "datePublished": ["2020-01-01", "2020-02-01"],
          "author": [{"@type": "Person", "name": ["Alice Example", "A. Example"]},
                     {"@type": "Person", "name": "Carol Example"}],
          "description": ["one", "two"]}
    html = (f'<html><head><script type="application/ld+json">{json.dumps(ld)}</script></head>'
            f"<body><p>x</p></body></html>")
    assert papers.page_meta(html) == {"title": "A study of examples", "authors": ["Carol Example"]}

    async def cached_read(rt, url, rescue=False, raw=False, **kw):
        return Page(url=url, status=200, kind="raw", text=html) if raw else Page(url=url, error="http 404")

    monkeypatch.setattr(papers, "_cached_read", cached_read)
    rt = _rt({})
    rt.cache = MemCache()
    reply = run(papers.paper(rt, "https://journal.example/article/1"))
    assert (reply.title, reply.authors, reply.date, reply.abstract) == ("A study of examples", ["Carol Example"], "", "")
    # without a doi the shadow libraries are not asked, and the reply says so
    assert reply.error == ("no full text found for url https://journal.example/article/1: no open copy, and with no "
                           "doi known no shadow library was asked; every route is in tried; the metadata and abstract "
                           "above are what is open")
    assert "shadow libraries: not asked, no doi known" in reply.tried


def test_openalex_authorships_without_a_name_are_left_out():
    work = {"authorships": [{"author": {"display_name": "A. Author"}}, {"author": None},
                            {"author": {"display_name": None}}]}
    assert papers.openalex_meta(work)["authors"] == ["A. Author"]


def test_the_article_page_is_extracted_within_fetchs_bound(monkeypatch):
    # the paper tool extracted it in a thread of the server, past every deadline on a page that runs away
    # (review 2026-11-28); fetch's extraction stops waiting at EXTRACT_DEADLINE_S
    monkeypatch.setattr(papers.fetch, "EXTRACT_DEADLINE_S", 0.2)

    def runaway(html, url, main_text=True):
        time.sleep(1.5)  # trafilatura on a pathological page
        raise AssertionError("the extraction was waited for")

    async def cached_read(rt, url, rescue=False, raw=False, **kw):
        return Page(url=url, status=200, kind="raw", text=SHELL) if raw else Page(url=url, error="http 404")

    monkeypatch.setattr(papers.fetch, "_extract", runaway)
    monkeypatch.setattr(papers, "_cached_read", cached_read)
    rt = _rt({})
    rt.cache = MemCache()

    async def timed():
        started = time.monotonic()
        return await papers.paper(rt, SHELL_URL), time.monotonic() - started

    reply, took = run(timed())
    assert took < 1.2
    assert reply.tried[0] == (f"article page: {SHELL_URL}: extracting the text took over 0.2s; fetch with raw=true "
                              f"for the source")


def test_a_paper_that_runs_out_of_time_keeps_its_doi_and_says_where_it_stopped(monkeypatch):
    monkeypatch.setattr(papers, "PAPER_DEADLINE_S", 0.3)

    async def cached_read(rt, url, rescue=False, raw=False, **kw):
        await asyncio.sleep(5)  # a walled publisher page's rescues

    monkeypatch.setattr(papers, "_cached_read", cached_read)
    rt = _rt(_registries())
    rt.cache = MemCache()
    reply = run(papers.paper(rt, "https://doi.org/10.1000/x"))
    assert (reply.doi, reply.text, reply.tried) == ("10.1000/x", "", [])
    assert reply.error == ("timed out after 0.3s (papers.PAPER_DEADLINE_S) while asking the article page "
                           "(https://doi.org/10.1000/x); the routes after it were not reached, tried names the ones "
                           "that failed before; worth one retry")
    assert rt.cache.data == {}


def test_the_article_page_gets_its_share_of_the_time_and_the_registries_are_asked(monkeypatch):
    monkeypatch.setattr(papers, "ARTICLE_READ_S", 1)
    monkeypatch.setattr(papers, "FULL_TEXT_MIN_CHARS", 100)
    monkeypatch.setattr(papers, "JATS_BODY_MIN_CHARS", 50)

    async def read(rt, url, lang, raw):
        if raw:
            await asyncio.sleep(30)  # the article page's rescues
        return Page(url=url, error="http 403")

    async def search(rt, query, **kw):
        return SimpleNamespace(results=[])

    monkeypatch.setattr(papers.fetch, "_read", read)
    monkeypatch.setattr(papers.search, "search", search)
    rt = SimpleNamespace(http=Http(_registries()), config=config(), cache=MemCache())
    reply = run(papers.paper(rt, f"https://doi.org/{DOI}"))
    # named by the limit that cut it, which fetch is handed as the why of its lowered FETCH_DEADLINE_S (120 here);
    # a read the paper's joins keeps the name of its own (tests/test_fetch.py)
    assert reply.tried[0] == (f"article page: https://doi.org/{DOI}: timed out: no route answered within 1s "
                              f"(papers.ARTICLE_READ_S); worth one retry, or route='wayback' / 'jina' / 'browser', "
                              f"or another source")
    assert reply.fulltext_via == "pmc jats xml (ncbi efetch)" and not reply.error
    assert any(u.startswith("https://api.crossref.org/works/") for u in rt.http.sent)


# -- a short paper's structure ----------------------------------------------------------------

def _refs(n):
    return "\n".join(f"{i}. Author A, Author B. A study of examples number {i}. J Example. 2019;{i}:100-10."
                     for i in range(1, n + 1))


LETTER = ("To the Editor:\n" + "We report an example that was seen in a clinic and followed for a whole year. " * 30
          + "\nReferences\n" + _refs(4))


def test_a_short_letter_or_paper_with_its_references_is_the_paper_not_an_abstract():
    # a letter of two pages read as an abstract by its length alone
    assert 2000 < len(LETTER) < papers.FULL_TEXT_MIN_CHARS
    assert papers.paywalled(LETTER) == ""
    short = ("Abstract\nWe studied examples.\nIntroduction\n" + "Examples are common. " * 40 + "\nMethods\nWe "
             "counted them.\n2. Discussion\n" + "They were many. " * 40 + "\nREFERENCES\n" + _refs(3))
    assert len(short) < papers.FULL_TEXT_MIN_CHARS and papers.paywalled(short) == ""


@pytest.mark.parametrize("text", [
    # an abstract page whose structured labels are headings, the paper's references under it
    "Abstract\nBackground\n" + "Examples are common. " * 40 + "\nMethods\nWe counted.\nResults\n" + "Many. " * 60
    + "\nConclusions\nThey are.\nReferences\n" + _refs(12),
    # an abstract under its heading, with a reference list
    "Abstract\n" + "We report examples. " * 120 + "\nReferences\n" + _refs(5),
    # a letter's body with two references only
    LETTER.replace(_refs(4), _refs(2)),
    # a body without a references heading
    LETTER.replace("\nReferences\n", "\n"),
])
def test_an_abstract_page_with_references_is_still_thin(text):
    assert papers.paywalled(text) == f"thin: {len(text)} characters, an abstract page or a stub"


def test_a_short_paper_behind_a_paywalls_offer_is_paywalled():
    assert papers.paywalled(LETTER + "\nAccess through your institution") == \
        "paywalled: the page offers 'access through your institution'"


# -- openalex's queue and breaker, core's window ------------------------------------------------

class Breakers(QuietBreakers):
    """the breakers of `open_` open, for 500 s with their reasons; every one opened is recorded."""

    def __init__(self, open_=None):
        super().__init__()
        self.open_ = dict(open_ or {})

    async def status(self, name):
        return (True, self.open_[name], 500) if name in self.open_ else (False, "", 0)


def test_a_papers_lookup_waits_in_the_openalex_engines_queue_and_its_429_rests_the_engine():
    rt = _rt({"https://api.openalex.org/works/": SimpleNamespace(status_code=429, text="", url="https://x.example/",
                                                                 headers={"retry-after": "7"}, json=dict)})
    with pytest.raises(papers.RouteFailed, match="^http 429$") as e:
        run(papers._openalex(rt, "doi:10.1000/x"))
    assert e.value.passing
    # one a second, in the engine's own queue
    assert rt.http.queues == [("https://api.openalex.org/works/doi:10.1000/x", "openalex", 1.0)]
    assert rt.http.breakers.opened == [("openalex", 7, "http 429 from api.openalex.org, to a paper's lookup")]


def test_a_resting_openalex_engine_rests_the_lookups_too_but_not_for_its_spent_day():
    rt = _rt({}, Breakers({"openalex": "http 429 from https://api.openalex.org/works"}))
    with pytest.raises(papers.RouteFailed) as e:
        run(papers._openalex(rt, "doi:10.1000/x"))
    assert str(e.value) == "resting 500s with the openalex engine: http 429 from https://api.openalex.org/works"
    assert e.value.passing and rt.http.sent == []
    # the engine's own words for a spent day: a lookup costs nothing of it, and goes out in a queue of its own
    with pytest.raises(net.RateLimited) as spent:
        run(openalex.search(QueueHttp(resp(429, headers={"x-ratelimit-remaining": "5"})), "x", "en", None, 5))
    rt = _rt({"https://api.openalex.org/works/": _resp(200, {"doi": "https://doi.org/10.1000/x"})},
             Breakers({"openalex": str(spent.value)}))
    assert run(papers._openalex(rt, "doi:10.1000/x")) == {"doi": "https://doi.org/10.1000/x"}
    assert rt.http.queues == [("https://api.openalex.org/works/doi:10.1000/x", "fetch:api.openalex.org", 1.0)]


@pytest.mark.parametrize("body, own", [
    # keyless searches while openalex's search is under heavy load get a 429 without a reason, and a work's lookup
    # 4 s after one got a 200 (2026-11-28); a heavy search's own limit
    ("", True),
    (json.dumps({"reason": "broad_boolean_query", "perSecondLimit": 1}), True),
    # the limit of every request of the address, and a limit not known here
    (json.dumps({"reason": "requests_per_second", "perSecondLimit": 10}), False),
    (json.dumps({"reason": "a_new_limit"}), False),
], ids=["heavy load", "heavy search", "per second", "unknown"])
def test_a_lookup_goes_on_in_a_queue_of_its_own_while_the_engine_rests_for_its_searches_alone(body, own):
    # the engine's rest in its own words: what its search raises for the 429
    with pytest.raises(net.RateLimited) as limited:
        run(openalex.search(QueueHttp(resp(429, text=body, headers={"x-ratelimit-remaining": "900", "retry-after": "30"})),
                            "x", "en", None, 5))
    work = "https://api.openalex.org/works/doi:10.1000/x"
    rt = _rt({"https://api.openalex.org/works/": _resp(200, {"doi": "https://doi.org/10.1000/x"})},
             Breakers({"openalex": f"rate limited: {limited.value}"}))
    if own:
        assert run(papers._openalex(rt, "doi:10.1000/x")) == {"doi": "https://doi.org/10.1000/x"}
        assert rt.http.queues == [(work, "fetch:api.openalex.org", 1.0)]
    else:
        with pytest.raises(papers.RouteFailed, match="^resting 500s with the openalex engine: rate limited: openalex: "):
            run(papers._openalex(rt, "doi:10.1000/x"))
        assert rt.http.sent == []


def test_a_lookups_429_in_its_own_queue_rests_that_queue_and_not_the_engine():
    heavy = "rate limited: openalex: a 429 without a reason, which openalex gives keyless searches while its search is " \
            "under heavy load"
    rt = _rt({"https://api.openalex.org/works/": SimpleNamespace(status_code=429, text="", url="https://x.example/",
                                                                 headers={"retry-after": "7"}, json=dict)},
             Breakers({"openalex": heavy}))
    with pytest.raises(papers.RouteFailed, match="^http 429$"):
        run(papers._openalex(rt, "doi:10.1000/x"))
    assert rt.http.breakers.opened == [("fetch:api.openalex.org", 7, "http 429 from api.openalex.org, to a paper's lookup")]


def _core_resp(status, **headers):
    return SimpleNamespace(status_code=status, text='{"results": []}', url="https://api.core.ac.uk/", headers=headers,
                           json=lambda: {"results": []})


def test_core_rests_once_its_window_is_spent_and_is_not_asked_meanwhile():
    # a 429 rests the window core names; a spent window on a 200 net's quota reader rests (tests/test_net.py)
    until = (datetime.now(timezone.utc) + timedelta(seconds=30)).strftime("%Y-%m-%dT%H:%M:%S+0000")
    rt = _rt({"https://api.core.ac.uk/": _core_resp(429, **{"x-ratelimit-remaining": "0",
                                                            "x-ratelimit-retry-after": until})})
    with pytest.raises(papers.RouteFailed, match="^http 429$"):
        run(papers._core(rt, "10.1000/x"))
    [(name, seconds, reason)] = rt.http.breakers.opened
    assert (name, reason) == ("fetch:api.core.ac.uk", "http 429 from api.core.ac.uk")
    assert 29 <= seconds <= 31
    # a 200 with nothing left is no 429: papers opens no breaker of its own
    rt = _rt({"https://api.core.ac.uk/": _core_resp(200, **{"x-ratelimit-remaining": "0"})})
    assert run(papers._core(rt, "10.1000/x")) == {"results": []}
    assert rt.http.breakers.opened == []
    # requests left in the window: no rest
    rt = _rt({"https://api.core.ac.uk/": _core_resp(200, **{"x-ratelimit-remaining": "3"})})
    run(papers._core(rt, "10.1000/x"))
    assert rt.http.breakers.opened == []
    # a 429 that names no time: core's window of a minute
    rt = _rt({"https://api.core.ac.uk/": _core_resp(429)})
    with pytest.raises(papers.RouteFailed, match="^http 429$"):
        run(papers._core(rt, "10.1000/x"))
    assert rt.http.breakers.opened == [("fetch:api.core.ac.uk", 60, "http 429 from api.core.ac.uk")]
    # resting: not asked
    rt = _rt({}, Breakers({"fetch:api.core.ac.uk": "x-ratelimit-remaining 0 from api.core.ac.uk"}))
    with pytest.raises(papers.RouteFailed, match="^resting 500s: x-ratelimit-remaining 0 from api.core.ac.uk$"):
        run(papers._core(rt, "10.1000/x"))
    assert rt.http.sent == []


# -- the registries at once, and failures that may pass ---------------------------------------

async def _copy_reader(url, rescue, raw=False):
    if url == "https://www.sciencedirect.com/x/pdf":
        return Page(url=url, kind="pdf", text="w " * 9000)
    return Page(url=url, error="http 404")


def test_the_open_copy_does_not_wait_for_a_slow_europe_pmc_once_openalex_named_it():
    async def slow():
        await asyncio.sleep(30)  # europe pmc's metadata search used its whole timeout (2026-11-28)
        return _resp(200, {"resultList": {"result": []}})

    rt = _rt(_registries(**{"https://www.ebi.ac.uk/europepmc/webservices/rest/search": slow}))
    started = time.monotonic()
    found = run(papers.resolve(rt, papers.Ident("doi", DOI), _copy_reader))
    assert time.monotonic() - started < 5
    assert (found.route, found.source) == ("openalex best_oa_location pdf_url", "https://www.sciencedirect.com/x/pdf")
    # crossref's answer, there meanwhile, is merged all the same
    assert found.meta["title"] == "An updated estimation of the risk of transmission"


def test_the_paper_tool_waits_for_every_registrys_metadata():
    async def slower():
        await asyncio.sleep(0.3)
        return _resp(200, {"resultList": {"result": [{"doi": DOI, "license": "cc by"}]}})

    async def read_raw(url):
        return Page(url=url, error="http 404")

    rt = _rt(_registries(**{"https://www.ebi.ac.uk/europepmc/webservices/rest/search": slower}))
    found = run(papers.resolve(rt, papers.Ident("doi", DOI), _copy_reader, read_raw=read_raw))
    assert (found.route, found.meta["license"]) == ("openalex best_oa_location pdf_url", "cc by")


def test_an_open_copy_search_a_rate_limit_left_empty_is_not_cached(monkeypatch):
    async def resolve(rt, ident, read, read_raw=None, skip=(), found=None):
        found.fail("semantic scholar: http 429", True)
        return found

    cache = MemCache()
    page = _read_page(monkeypatch, THIN, resolve, cache)
    assert (page.partial, cache.data, page.tried[-1]) == (True, {}, "semantic scholar: http 429")


@pytest.mark.parametrize("status, passing", [(429, True), (503, True), (404, False), (403, False)])
def test_an_api_answer_says_whether_its_failure_may_pass(status, passing):
    with pytest.raises(papers.RouteFailed) as e:
        papers._answer(_resp(status, ""))
    assert (str(e.value), e.value.passing) == (f"http {status}", passing)


def test_a_candidate_lost_to_the_network_may_pass_unless_it_is_a_shadow_librarys():
    async def read(url, rescue, raw=False):
        return Page(url=url, error="network error, worth a retry later: ConnectionError: reset")

    found = papers.Found()
    # a mirror that fails on the network on most days kept every search without a copy from the cache
    run(papers._Reader(read, found).take("sci-hub (sci-hub.example)", "https://sci-hub.example/x.pdf", shadow_ok=True))
    assert not found.passing
    run(papers._Reader(read, found).take("openalex best_oa_location pdf_url", "https://repo.example/x.pdf"))
    assert found.passing


# -- the shadow libraries at once ----------------------------------------------------------------

def test_the_shadow_lookups_run_at_once_and_the_first_pdf_wins(monkeypatch):
    monkeypatch.setattr(papers, "_SCIHUB_MIRRORS", ["https://sci-hub.a.example", "https://sci-hub.b.example"])
    doi = "10.1000/x"

    async def read(url, rescue, raw=False):
        if url.startswith("https://sci-hub.a.example"):
            await asyncio.sleep(30)  # a mirror whose connection hangs
        if url == f"https://sci-hub.b.example/{doi}":
            return Page(url=url, kind="raw", text='<html><body><embed type="application/pdf" src="/downloads/x.pdf">'
                                                  '</body></html>')
        if url == "https://sci-hub.b.example/downloads/x.pdf":
            return Page(url=url, kind="pdf", text="w " * 9000)
        return Page(url=url, error="http 404")

    found = papers.Found()
    lookups = [(f"sci-hub ({m.split('//')[1]})", papers._scihub_pdf_url(read, doi, m)) for m in papers._SCIHUB_MIRRORS]
    started = time.monotonic()
    assert run(papers._shadow_copy(found, papers._Reader(read, found), lookups))
    # well before the hanging mirror's SHADOW_LOOKUP_S (10 s)
    assert time.monotonic() - started < 3
    assert (found.route, found.source) == ("sci-hub (sci-hub.b.example)", "https://sci-hub.b.example/downloads/x.pdf")


def test_a_shadow_mirror_that_does_not_answer_in_time_is_named_in_tried(monkeypatch):
    monkeypatch.setattr(papers, "SHADOW_LOOKUP_S", 0.2)

    async def read(url, rescue, raw=False):
        await asyncio.sleep(30)

    found = papers.Found()
    lookups = [("sci-hub (sci-hub.a.example)", papers._scihub_pdf_url(read, "10.1000/x", "https://sci-hub.a.example"))]
    started = time.monotonic()
    assert not run(papers._shadow_copy(found, papers._Reader(read, found), lookups))
    assert time.monotonic() - started < 3
    assert found.tried == ["sci-hub (sci-hub.a.example): no answer within 0.2s (papers.SHADOW_LOOKUP_S)"]


# -- a shell: through its site reader, or a real browser -------------------------------------

async def _no_search(rt, query, **kw):
    return SimpleNamespace(results=[])


def test_the_paper_tool_renders_a_shell_with_no_open_copy_in_a_real_browser(monkeypatch):
    async def cached_read(rt, url, rescue=False, raw=False, within=None, route=None, why=None):
        if raw and url == "https://doi.org/10.1000/shell.1":
            return Page(url=url, via=SHELL_URL, status=200, kind="raw", text=SHELL)
        if route == "browser":
            assert url == SHELL_URL and within > papers.RENDER_MIN_S
            assert why == "what was left of papers.PAPER_DEADLINE_S"
            return Page(url=url, via="browser", status=200, kind="article", text=RENDERED,
                        notes=["rendered in a real browser (camoufox, www.journal.example)"])
        return Page(url=url, error="http 404")

    monkeypatch.setattr(papers, "_cached_read", cached_read)
    monkeypatch.setattr(papers.search, "search", _no_search)
    rt = _rt(_registries(**{"https://api.openalex.org/works/": _resp(200, {"open_access": {"oa_status": "closed"}})}))
    rt.cache = MemCache()
    reply = run(papers.paper(rt, "10.1000/shell.1"))
    assert (reply.fulltext_via, reply.fulltext_url, reply.error, reply.text) == ("browser", SHELL_URL, "",
                                                                                RENDERED[:1000])
    assert f"article page: {SHELL_URL}: {SHELL_SAID}" in reply.tried
    assert "rendered in a real browser (camoufox, www.journal.example)" in reply.notes


def test_the_paper_tool_reads_a_pub2web_shell_through_its_site_reader(monkeypatch):
    doi = "10.2807/1560-7917.ES.2020.25.3.2000045"
    url = f"https://www.eurosurveillance.org/content/{doi}"
    article = "Introduction\n" + "The E gene assay detected the virus in every sample. " * 300

    async def cached_read(rt, u, rescue=False, raw=False, within=None, route=None, why=None):
        if raw and u == f"https://doi.org/{doi}":
            return Page(url=u, via=url, status=200, kind="raw", text=SHELL)
        if not raw and u == url:
            return Page(url=u, via="https://www.eurosurveillance.org/deliver/fulltext/x.html", kind="article",
                        text=article, notes=["read as the page's script reads it"])
        return Page(url=u, error="http 404")

    monkeypatch.setattr(papers, "_cached_read", cached_read)
    rt = _rt(_registries())
    rt.cache = MemCache()
    reply = run(papers.paper(rt, doi))
    assert (reply.fulltext_via, reply.fulltext_url, reply.text) == ("pub2web full text", url, article[:1000])
    assert "read as the page's script reads it" in reply.notes


@pytest.mark.parametrize("url", [
    # article pages whose raw read showed pub2web's "Full text loading..." line (2026-11-28)
    "https://www.microbiologyresearch.org/content/journal/ijsem/10.1099/ijsem.0.006096",
    "https://www.benthamdirect.com/content/journals/cn/10.2174/1570159X2207240108224745",
    "https://www.aup-online.com/content/journals/10.5117/TvG2024.2.004.HERM",
    "https://intellectdiscover.com/content/journals/10.1386/dtr_00157_5",
    "https://www.brepolsonline.net/doi/10.1484/J.VMS.5.142570",
    "https://publicationsncte.org/content/journals/10.58680/elq202447130",
])
def test_a_pub2web_journals_shell_wants_its_open_copy(url):
    assert papers.wants_copy(url, Page(url=url, text=SHELL_TEXT))


def test_the_paper_tool_with_its_full_text_does_not_wait_long_for_a_slow_registry(monkeypatch):
    monkeypatch.setattr(papers, "META_WAIT_S", 0.2)

    async def slow():
        await asyncio.sleep(30)  # europe pmc timed out behind nejm's full article page (2026-11-28)
        return _resp(200, {"resultList": {"result": []}})

    async def read_raw(url):
        return Page(url=url, via="https://journal.example/full/1", status=200, kind="pdf", text="w " * 9000)

    rt = _rt(_registries(**{"https://www.ebi.ac.uk/europepmc/webservices/rest/search": slow}))
    started = time.monotonic()
    found = run(papers.resolve(rt, papers.Ident("doi", DOI), _copy_reader, read_raw=read_raw))
    assert time.monotonic() - started < 5
    assert (found.route, found.meta["title"]) == ("article page", "An updated estimation of the risk of transmission")
    assert found.notes == ["metadata: europe pmc: not waited for past 0.2s once the full text was in "
                           "(papers.META_WAIT_S)"]


def test_an_arxiv_abstract_page_gets_its_paper_by_its_arxiv_id(monkeypatch):
    asked = []

    async def resolve(rt, ident, read, read_raw=None, skip=(), found=None):
        asked.append(ident)
        return papers.Found(meta={"title": "Attention Is All You Need"}, text="w " * 9000, kind="article",
                            source="https://arxiv.org/html/1706.03762", route="arxiv html")

    monkeypatch.setattr(papers, "resolve", resolve)
    url = "https://arxiv.org/abs/1706.03762"
    # the abstract page came back alone (2026-11-28); it names arxiv's datacite doi, which no registry holds as a work
    page = Page(url=url, status=200, text="Attention Is All You Need\nAbstract: The dominant sequence transduction "
                                          "models.\nDOI: https://doi.org/10.48550/arXiv.1706.03762")
    assert papers.wants_copy(url, page)
    out = run(papers.open_copy(None, url, "en", page))
    assert asked == [papers.Ident("arxiv", "1706.03762")]
    assert (out.via, out.title, out.notes[0]) == (
        "https://arxiv.org/html/1706.03762", "Attention Is All You Need",
        f"the article page was thin: {len(page.text)} characters, an abstract page or a stub; this is the open copy of "
        f"arxiv 1706.03762 found through arxiv html")
    # a listing of arxiv is long, and no paper's page
    assert not papers.wants_copy("https://arxiv.org/list/cs.CL/recent", Page(url=url, text="w " * 9000))


def test_a_metadata_sources_bug_says_where_its_traceback_is():
    async def broken():
        raise KeyError("doi")
    found = SimpleNamespace(notes=[], passing=False)
    assert run(papers._meta_step(found, "crossref", broken())) is None
    assert found.notes == ["metadata: crossref: internal KeyError: 'doi' (a weltsuche bug; the traceback is in "
                           "weltsuche.log in the data folder)"]
