"""offline tests of the paper tool: ids, the article page's tags, jats,
the paywall and title checks, the route order and fetch's open copy. no
network: the registries are canned answers, pages are stand-ins."""

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.helpers import MemCache, NullCache, config, run
from weltsuche import net, papers
from weltsuche.models import Page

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
SHELL_TEXT = papers._article(SHELL, SHELL_URL)[0]


def test_a_page_whose_script_loads_the_article_is_a_shell_not_the_paper():
    text, _ = papers._article(SHELL, SHELL_URL)
    assert papers.paywalled(text) == "a shell: the page says 'Full text loading...' where its script puts the article"
    # a review's reference list puts its shell past the 30,000 characters the paywall offers are looked for in
    text, _ = papers._article(_shell(300), SHELL_URL)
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

    def __init__(self, answers):
        self.answers, self.sent, self.params = answers, [], []

    async def request(self, name, method, url, **kw):
        self.sent.append(url)
        self.params.append((url, kw.get("params")))
        for prefix, answer in self.answers.items():
            if url.startswith(prefix):
                if isinstance(answer, Exception):
                    raise answer
                return answer
        return _resp(404, {"error": "not found"})


JATS = (PAGES / "jats.xml").read_text(encoding="utf-8")


DOI = "10.1016/j.idm.2020.02.001"


def _rt(answers):
    return SimpleNamespace(http=Http(answers), config=SimpleNamespace(CACHE_TTL_S=60, FETCH_MAX_CHARS=1000))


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
    async def read(url, rescue):
        seen.append((url, rescue))
        return Page(url=url, error="http 403 (cf-mitigated: challenge)")
    return read


def test_resolve_falls_through_the_routes_to_pmc_jats(monkeypatch):
    monkeypatch.setattr(papers, "FULL_TEXT_MIN_CHARS", 100)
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
    assert found.tried == ["openalex: no open location (closed)", "semantic scholar: no openAccessPdf",
                           "pmc: not a pmc article (no pmcid)", "core: http 429",
                           'author copies: the search for "An updated estimation of the risk of transmission" as pdf '
                           'found none']


def test_resolve_reads_the_open_copy_behind_a_shell():
    async def read_raw(url):
        return Page(url=url, via=SHELL_URL, status=200, kind="raw", text=SHELL)

    async def read(url, rescue):
        if url == "https://www.sciencedirect.com/x/pdf":
            return Page(url=url, kind="pdf",
                        text="An updated estimation of the risk of transmission\n" + "Methods. " * 1000)
        return Page(url=url, error="http 404")

    found = run(papers.resolve(_rt(_registries()), papers.Ident("doi", DOI), read, read_raw=read_raw))
    assert (found.route, found.source) == ("openalex best_oa_location pdf_url", "https://www.sciencedirect.com/x/pdf")
    assert found.tried == [f"article page: {SHELL_URL}: a shell: the page says 'Full text loading...' where its "
                           f"script puts the article"]


def test_paper_reply_without_an_open_copy_says_so_with_the_doi(monkeypatch):
    async def resolve(rt, ident, read, read_raw=None, skip=(), found=None):
        return papers.Found(meta={"doi": DOI, "title": "T"}, tried=["openalex: no open location (closed)"])

    monkeypatch.setattr(papers, "resolve", resolve)
    rt = SimpleNamespace(cache=NullCache(), config=SimpleNamespace(CACHE_TTL_S=60, FETCH_MAX_CHARS=1000))
    reply = run(papers.paper(rt, DOI))
    assert reply.error == (f"no legally open full text found for doi {DOI}: every route is in tried; the metadata "
                           f"and abstract above are what is open")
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
    assert rt.cache.puts == [f"paper|v2|doi|{DOI}"]


# -- fetch's open copy ------------------------------------------------------------------------

def test_wants_copy_only_for_failed_or_thin_publisher_pages():
    walled = Page(url="https://doi.org/10.1/x", error="http 403 (cf-mitigated: challenge)")
    assert papers.wants_copy("https://doi.org/10.1/x", walled)
    assert papers.wants_copy("https://www.nejm.org/doi/full/10.1056/x", Page(url="u", text="Abstract " * 100))
    assert not papers.wants_copy("https://www.nejm.org/doi/full/10.1056/x", Page(url="u", text="w " * 9000))
    assert not papers.wants_copy("https://example.com/blog", walled)


def test_a_shell_behind_a_doi_or_on_eurosurveillance_wants_the_open_copy():
    shell = Page(url=SHELL_URL, text=papers._article(SHELL, SHELL_URL)[0])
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

    monkeypatch.setattr(papers.fetch, "_load", load)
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
    assert page.notes == ["the search for an open copy of doi 10.1000/x stopped at the fetch's deadline "
                          "(FETCH_DEADLINE_S) while asking openalex's open locations; tried names the routes that "
                          "failed before"]


def test_an_open_copy_search_that_found_none_is_cached(monkeypatch):
    async def resolve(rt, ident, read, read_raw=None, skip=(), found=None):
        found.tried.append("openalex: no open location (closed)")
        return found

    cache = MemCache()
    page = _read_page(monkeypatch, THIN, resolve, cache)
    assert (page.partial, list(cache.data)) == (False, ["key"])
    assert page.notes == ["no legally open copy of doi 10.1000/x found (see tried)"]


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
    url = "https://www.eurosurveillance.org/content/10.2807/1560-7917.ES.2020.25.3.2000045"

    async def load(rt, url, lang, raw, **kw):
        return Page(url=url, status=200, text=SHELL_TEXT)

    async def resolve(*a, **kw):
        raise AssertionError("an open copy was looked for inside the paper's own search")

    monkeypatch.setattr(papers.fetch, "_load", load)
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
        return papers.Found(meta={"title": "A study of examples"}, tried=["openalex: no open location (closed)"])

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
                         f"the article page was {SHELL_SAID}; no legally open copy of doi 10.1000/shell.1 found (see "
                         f"tried), so a real browser ran its script"]


def test_a_shell_the_browser_could_not_read_comes_back_partial(monkeypatch):
    said = ["no legally open copy of doi 10.1000/shell.1 found (see tried)"]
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
    assert found.text == ""
    assert found.tried == ["openalex: no open location (closed)", f"semantic scholar: {shape}",
                           "pmc: not a pmc article (no pmcid)", f"biorxiv api: {shape}",
                           f"medrxiv full text: {medrxiv}.full: http 403 (cf-mitigated: challenge)",
                           f"medrxiv pdf: {medrxiv}.full.pdf: http 403 (cf-mitigated: challenge)", f"core: {shape}"]
    # a licence that is no string would end the reply as a validation error
    assert found.meta["license"] == ""


def test_a_europe_pmc_record_of_another_shape_is_a_note(monkeypatch):
    # resolve read the doi of a record that was a string, and the paper tool raised
    monkeypatch.setattr(papers, "FULL_TEXT_MIN_CHARS", 100)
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
    assert reply.error == ("no legally open full text found for url https://journal.example/article/1: every route "
                           "is in tried; the metadata and abstract above are what is open")


def test_openalex_authorships_without_a_name_are_left_out():
    work = {"authorships": [{"author": {"display_name": "A. Author"}}, {"author": None},
                            {"author": {"display_name": None}}]}
    assert papers.openalex_meta(work)["authors"] == ["A. Author"]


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
    # named by the limit that cut it: FETCH_DEADLINE_S is 120 here
    assert reply.tried[0] == (f"article page: https://doi.org/{DOI}: timed out: no route answered within 1s "
                              f"(papers.ARTICLE_READ_S); worth one retry, or route='wayback' / 'jina' / 'browser', "
                              f"or another source")
    assert reply.fulltext_via == "pmc jats xml (ncbi efetch)" and not reply.error
    assert any(u.startswith("https://api.crossref.org/works/") for u in rt.http.sent)


@pytest.mark.parametrize("error, said", [
    ("timed out: no route answered within 40s (FETCH_DEADLINE_S); worth one retry",
     "timed out: no route answered within 40s (papers.ARTICLE_READ_S); worth one retry"),
    # a read of the page that fetch began under its own 140 s, which this one joined
    ("timed out: no route answered within 140s (FETCH_DEADLINE_S); worth one retry",
     "timed out: no route answered within 140s (FETCH_DEADLINE_S); worth one retry"),
])
def test_the_article_page_names_the_limit_that_cut_it(monkeypatch, error, said):
    async def cached_read(rt, url, rescue=False, raw=False, within=None):
        return Page(url=url, error=error)

    monkeypatch.setattr(papers, "_cached_read", cached_read)
    page = run(papers._article_read(SimpleNamespace(config=config(FETCH_DEADLINE_S=140)), "https://doi.org/10.1000/x"))
    assert page.error == said
