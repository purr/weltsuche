"""offline tests of the science literature and legal engines: each parser
against a small answer captured live on 2026-11-25 and trimmed
(tests/pages/<engine>/), or one written in the api's shape. no network. the
medical and pharmacology engines are in tests/test_engines_pharma.py.
run: uv run --frozen pytest -q tests/test_engines_science.py"""

import asyncio
import json
from contextlib import asynccontextmanager
from datetime import date
from urllib.parse import parse_qsl, urlsplit

import pytest

from tests.helpers import (PAGES, Http, NullCache, QueueHttp, QuietBreakers, check_renamed_and_empty, config,
                           json_resp, rendered, resp, run)
from weltsuche import browser, net, settings
from weltsuche import engines as engines_mod
from weltsuche.engines import (
    arxiv,
    bailii,
    courtlistener,
    crossref,
    eurlex,
    europepmc,
    openalex,
    pubmed,
    rechtsinformationen,
    semanticscholar,
)
from weltsuche.engines.common import ParseError, QueryError, query_tokens


def page(engine, name):
    return (PAGES / engine / name).read_text(encoding="utf-8")



def test_the_sets_hold_only_known_engines_and_neither_is_a_default():
    cfg = settings._keys(settings.EXAMPLE)
    for name in ("medical", "legal"):
        for members in cfg["ENGINE_SETS"][name].values():
            assert set(members) <= set(engines_mod.MODULES)
    defaults = {e for names in cfg["ENGINES_BY_LANG"].values() for e in names}
    assert not defaults & {"clinicaltrials", "openfda", "ema", "chembl", "courtlistener", "eurlex", "bailii"}


def test_europepmc_asks_for_abstracts_and_names_a_preprints_server():
    # a live core answer of 2026-11-28, trimmed: a paper, its psyarxiv
    # preprint and a correction without an abstract
    http = QueueHttp(json_resp(200, page("europepmc", "long-covid-fatigue.json")))
    paper, preprint, correction = run(europepmc.search(http, "long covid fatigue", "en", None, 10))
    assert http.sent[0][1]["resultType"] == "core"
    assert paper == {
        "title": "Somatosensory processing in long COVID fatigue and its relations with physiological and psychological "
                 "factors",
        "url": "https://europepmc.org/article/MED/42789376", "doi": "10.1113/ep093600",
        "snippet": "We aimed to quantify somatosensory processing in long COVID and interactions between somatosensory "
                   "processing, fatigability, fatigue, autonomic function, mood and illness beliefs. Eighty-eight "
                   "participants (44 long COVID and 44 controls) we · Exp Physiol · 2026 · Thomas B, "
                   "Pattinson R, Cunningham G et al. · open access · PMC13614499 · 1 citations"}
    # its abstract comes as html; the server's name stands where a journal would
    assert preprint["snippet"].startswith("We aimed to quantify somatosensory processing in long COVID")
    assert preprint["snippet"].endswith(" · PsyArXiv · 2026 · Thomas B, pattinson r, Cunningham G et al. · "
                                        "0 citations · preprint")
    assert preprint["doi"] == "10.31234/osf.io/tey2a_v3"
    assert correction["snippet"] == "BMJ Open · 2025 · open access · PMC11808889 · 0 citations"


def test_europepmc_reads_a_null_detail_and_leaves_out_an_entry_of_another_shape():
    # either of the last two failed the whole answer as drift
    answer = {"hitCount": 3, "resultList": {"result": [
        {"id": "1", "source": "MED", "title": "A study.", "journalInfo": {"journal": {"medlineAbbreviation": "Int J Mol Sci"}},
         "pubYear": "2026", "doi": "10.3390/IJMS1"},
        {"id": "2", "source": "MED", "title": "A report.", "bookOrReportDetails": None, "pubYear": "2025"},
        "not a record"]}}
    assert run(europepmc.search(QueueHttp(json_resp(200, json.dumps(answer))), "x", "en", None, 5)) == [
        {"title": "A study", "url": "https://europepmc.org/article/MED/1", "snippet": "Int J Mol Sci · 2026",
         "doi": "10.3390/IJMS1"},
        {"title": "A report", "url": "https://europepmc.org/article/MED/2", "snippet": "2025", "doi": ""}]


# an answer whose result list went under another key, and the answer each api
# gave a query without a match (seen 2026-11-28): the first is drift, the
# second no results. read as .get(key) or [], both were no results
_RENAMED_AND_EMPTY = [
    (rechtsinformationen, {"@type": "hydra:Collection", "totalItems": 1, "items": [{"item": {"documentNumber": "K1"}}]},
     {"@type": "hydra:Collection", "totalItems": 0, "member": [], "view": {"next": None}}),
    (europepmc, {"hitCount": 1, "resultList": {"results": [{"id": "1"}]}},
     {"version": "6.9", "hitCount": 0, "resultList": {"result": []}}),
    (pubmed, {"header": {"type": "esearch"}, "result": {"idlist": ["1"]}},
     {"header": {"type": "esearch", "version": "0.3"}, "esearchresult": {"count": "0", "idlist": []}}),
    (crossref, {"status": "ok", "message": {"total-results": 1, "results": [{"DOI": "10.1/x", "title": ["x"]}]}},
     {"status": "ok", "message-type": "work-list", "message-version": "1.0.0",
      "message": {"facets": {}, "total-results": 0, "items": [], "items-per-page": 40,
                  "query": {"start-index": 0, "search-terms": "qxzvwplorkt zzyqv"}}}),
]


@pytest.mark.parametrize("mod,renamed,empty", _RENAMED_AND_EMPTY, ids=[m.NAME for m, _, _ in _RENAMED_AND_EMPTY])
def test_a_result_list_under_another_key_is_drift_not_no_results(mod, renamed, empty):
    check_renamed_and_empty(mod, renamed, empty)


# -- legal ------------------------------------------------------------------------------------

def test_courtlistener_results_page():
    first, second = courtlistener.parse(page("courtlistener", "search.html"))
    assert first == {
        "title": "Versata Software, Inc. v. Callidus Software Inc. (D. Del. 2013)",
        "url": "https://www.courtlistener.com/opinion/8725194/versata-software-inc-v-callidus-software-inc/",
        "snippet": "date filed May 16th, 2013 · status Published · citations 944 F. Supp. 2d 357, 2013 WL 2111672 · "
                   "docket number Civ. No. 12-931-SLR · cited by 1 opinion · …Judge. I. INTRODUCTION On July 19, "
                   "2012, Versata Software, Inc. and Versata Development Group …"}
    assert second["snippet"] == "date filed August 1st, 2024"


def test_courtlistener_empty_page_is_no_results_and_a_changed_page_is_drift():
    assert courtlistener.parse(page("courtlistener", "empty.html") + "<!--" + "x" * 50000 + "-->") == []
    with pytest.raises(ParseError):
        courtlistener.parse("<html><body>" + "<div>x</div>" * 5000 + "</body></html>")


def test_eurlex_result_links_the_text_in_the_search_language():
    (hit,) = eurlex.parse(page("eurlex", "search.html"), "de")
    assert hit == {
        "title": "Regulation (EU) 2016/679 of the European Parliament and of the Council of 27 April 2016 on the "
                 "protection of natural persons with regard to the processing of personal data (General Data "
                 "Protection Regulation)",
        "url": "https://eur-lex.europa.eu/legal-content/DE/TXT/?uri=CELEX:32016R0679",
        "snippet": "CELEX 32016R0679 · Regulation · European Parliament, Council of the European Union · 27/04/2016; "
                   "Date of signature · In force · OJ L 119, 4.5.2016, pp. 1–88"}
    assert eurlex.parse(page("eurlex", "empty.html") + "<!--" + "x" * 70000 + "-->") == []
    with pytest.raises(ParseError):
        eurlex.parse("<html><body>" + "<p>x</p>" * 10000 + "</body></html>")


def test_eurlex_behind_aws_waf_is_read_through_the_real_browser(monkeypatch):
    # eur-lex answered a fresh session with aws waf's challenge under every
    # profile (http 202, 2026-11-28); without a results page for the browser
    # nothing else was tried and eurlex rested an hour
    renders = []

    class WalledHttp:
        async def get(self, name, url, **kw):
            return resp(202, "", url, {"x-amzn-waf-action": "challenge", "server": "CloudFront"})

        def _lock(self, bucket):
            return asyncio.Lock()

        @asynccontextmanager
        async def _slot(self, bucket, gap=None):
            yield

    async def render(rt, url, lang=None, **kw):
        renders.append(url)
        return rendered(url=url, final_url=url, html=page("eurlex", "search.html"))

    monkeypatch.setattr(browser, "render", render)
    monkeypatch.setattr(browser, "running", lambda: True)
    breakers = QuietBreakers()
    hits, status = run(engines_mod.run("eurlex", WalledHttp(), breakers, NullCache(), config(), "data protection",
                                       "de", "de", 5))
    assert renders == ["https://eur-lex.europa.eu/search.html?scope=EURLEX&text=data+protection&lang=de&type=quick&qid=1"]
    assert status.ok and [h.url for h in hits] == ["https://eur-lex.europa.eu/legal-content/EN/TXT/?uri=CELEX:32016R0679"]
    assert [(name, seconds) for name, seconds, _ in breakers.opened] == [("eurlex", 3600)]
    # a language eur-lex has no edition in is searched in english
    assert eurlex.browser_url("datenschutz", "ja", None) == ("https://eur-lex.europa.eu/search.html?scope=EURLEX&"
                                                             "text=datenschutz&lang=en&type=quick&qid=1")


def test_eurlex_browser_url_opens_the_query_search_sends():
    for lang in ("de", "ja"):
        http = Http(resp(200, "<html></html>", eurlex.URL))
        run(eurlex.search(http, "datenschutz", lang, None, 5))
        sent = list(http.sent[-1][1]["params"].items())
        assert parse_qsl(urlsplit(eurlex.browser_url("datenschutz", lang, None)).query) == sent, lang


def test_bailii_reads_utf8_titles_under_a_latin1_label_and_unescapes_twice():
    raw = page("bailii", "search.html").encode("utf-8")
    # what curl gives for a body labelled iso-8859-1: the utf-8 bytes as latin-1
    r = json_resp(200, raw.decode("latin-1"), content=raw)
    first, second = bailii.parse(bailii.body(r))
    assert first == {"title": "Bundesrepublik Deutschland (Boîte electronique judiciaire) (Right to erasure – "
                              "Judgment) [2023] EUECJ C-60/22 (04 May 2023)",
                     "url": "https://www.bailii.org/eu/cases/EUECJ/2023/C6022.html",
                     "snippet": "Court of Justice of the European Communities · ECLI:EU:C:2023:373, [2023] EUECJ C-60/22"}
    assert second["snippet"] == "High Court of Ireland Decisions · [1983] IEHC 1, [1984} ILRM 373"
    assert bailii.parse(page("bailii", "empty.html")) == []
    with pytest.raises(ParseError):
        bailii.parse("<html><body>Searching for: <b>x</b><p>new layout</p></body></html>")


def test_rechtsinformationen_decision():
    (hit,) = [rechtsinformationen.to_hit(m) for m in json.loads(page("rechtsinformationen", "search.json"))["member"]]
    assert hit == {
        "title": "BGH, Urteil vom 11. Juli 2012 - VIII ZR 138/11",
        "url": "https://testphase.rechtsinformationen.bund.de/v1/rechtsprechung/KORE314152012.html",
        "snippet": "BGH 8. Zivilsenat · Urteil · 2012-07-11 · VIII ZR 138/11 · Fristlose Kündigung des "
                   "Wohnraummietvertrages wegen Zahlungsverzugs: Verschulden des unberechtigt mindernden Mieters · "
                   "Im Dezember 2008 teilten die Beklagten den Klägerinnen mit, dass sich im Haus aufgrund baulicher "
                   "Mängel Schimmel und Kondenswasser bilde."}


# -- arxiv -------------------------------------------------------------------------------

def test_arxiv_query_drops_stop_words_and_adds_dates():
    today = date(2026, 11, 24)
    assert arxiv.search_query("attention is all you need", None, today) == "all:attention AND all:need"
    assert arxiv.search_query("is the", None, today) == "all:is AND all:the"
    assert arxiv.search_query("ti:foo AND au:bar", None, today) == "ti:foo AND au:bar"
    assert arxiv.search_query("a OR b", "week", today) == "(a OR b) AND submittedDate:[202611170000 TO 202611242359]"


def test_arxiv_feed():
    # a live answer of 2026-11-28, trimmed to two entries
    review, observation = arxiv.parse(page("arxiv", "qah.xml"))
    assert review == {
        "title": "Quantum anomalous Hall effect in magnetic topological insulators", "url": "https://arxiv.org/abs/1409.6715v4",
        "snippet": "The search for topologically non-trivial states of matter has become an important goal for condensed "
                   "matter physics. Here, we give a theoretical introduction to the quantum anomalous Hall (QAH) effect · "
                   "2014-09-23 · Jing Wang, Biao Lian, Shou-Cheng Zhang · cond-mat.mes-hall",
        # the doi arxiv registers for the preprint, without its version (2026-11-30)
        "doi": "10.48550/arXiv.1409.6715"}
    assert observation["snippet"].endswith(" · 2016-05-28 · Cui-Zu Chang, Jinsong Zhang, Xiao Feng et al. · cond-mat.mes-hall")
    old_style = ('<feed xmlns="http://www.w3.org/2005/Atom"><entry><id>http://arxiv.org/abs/hep-th/9901001v2</id>'
                 '<title>A</title><summary>b</summary></entry></feed>')
    assert arxiv.parse(old_style)[0]["doi"] == "10.48550/arXiv.hep-th/9901001"
    # arxiv answers a malformed query with one entry that explains it
    error = ('<feed xmlns="http://www.w3.org/2005/Atom"><entry><id>http://arxiv.org/api/errors#incorrect_id_format_for_x'
             '</id><title>Error</title><summary>incorrect id format for x</summary></entry></feed>')
    with pytest.raises(QueryError, match="incorrect id format for x"):
        arxiv.parse(error)
    with pytest.raises(ParseError):
        arxiv.parse("<html>maintenance")


# -- semantic scholar ---------------------------------------------------------------------

def test_semanticscholar_paper_and_its_doi():
    # paper objects of a live /paper/search/bulk answer of 2026-11-28, the
    # fields this engine asks /paper/search for: that endpoint answered this
    # client 429 three times that day
    http = QueueHttp(json_resp(200, page("semanticscholar", "oversmoothing-bulk.json")))
    gold, elided = run(semanticscholar.search(http, "graph neural network oversmoothing", "en", None, 5))
    assert http.sent[0][1]["fields"] == "title,url,year,abstract,authors,venue,citationCount,openAccessPdf,externalIds"
    assert gold == {
        "title": "Adaptive Improved GCNs and SAM Superpixels for Hyperspectral Image Classification",
        "url": "https://www.semanticscholar.org/paper/03de745856eefe6fc3938ec6b8ab1ca7e3edd9b3",
        "doi": "10.1109/JSTARS.2025.3604753",
        "snippet": "Hyperspectral image (HSI) classification with limited training samples is a challenging problem. "
                   "According to recent results, effectively exploiting the spatial–spectral information of the HSI is "
                   "crucial for HSI classification, even when th · 2025 · Lei Wang, Wen-Sheng Zhu, Shiwen Deng · IEEE "
                   "Journal of Selected Topics in Applied Earth Observations and Remote Sensing · 4 citations · pdf "
                   "https://doi.org/10.1109/jstars.2025.3604753"}
    # a publisher that elided the abstract leaves an empty pdf url, named nowhere
    assert elided["snippet"] == "2022 · Y. Liu, Jing Liu, Yi-Fan Li · Applied intelligence (Boston) · 15 citations"


# its relevance search's 429, as it answered this client on 2026-11-28
_S2_LIMITED = ("Too Many Requests. Please wait and try again or apply for a key for higher rate limits. "
               "https://www.semanticscholar.org/product/api#api-key-form")


def test_semanticscholar_asks_the_bulk_search_by_citations_when_the_relevance_search_is_limited():
    # /paper/search answered 429 while /paper/search/bulk answered 200, which
    # sends every paper that holds each word (329 here) and takes no limit
    http = QueueHttp(resp(429, _S2_LIMITED, semanticscholar.API, {"Content-Type": "text/html"}),
                     json_resp(200, page("semanticscholar", "oversmoothing-bulk-cited.json")))
    hits = run(semanticscholar.search(http, "graph neural network oversmoothing", "en", None, 2))
    fields = "title,url,year,abstract,authors,venue,citationCount,openAccessPdf,externalIds"
    assert http.sent == [
        ("https://api.semanticscholar.org/graph/v1/paper/search",
         {"query": "graph neural network oversmoothing", "fields": fields, "limit": 2}),
        ("https://api.semanticscholar.org/graph/v1/paper/search/bulk",
         {"query": "graph neural network oversmoothing", "fields": fields, "sort": "citationCount:desc"})]
    assert [h["title"] for h in hits] == ["PairNorm: Tackling Oversmoothing in GNNs",
                                          "Representing Long-Range Context for Graph Neural Networks with Global "
                                          "Attention"]
    assert hits[0]["doi"] == "10.48550/arXiv.1909.12223" and " · 647 citations · " in hits[0]["snippet"]


def test_semanticscholar_sends_a_key_of_ones_own_to_both_searches_and_none_without():
    def answer(url):
        if url == semanticscholar.API:
            return resp(429, _S2_LIMITED, url)
        return json_resp(200, page("semanticscholar", "oversmoothing-bulk-cited.json"))

    keyless = Http(answer)
    run(semanticscholar.search(keyless, "oversmoothing", "en", None, 2))
    assert [kw["extra_headers"] for _, kw in keyless.sent] == [None, None]
    keyed = Http(answer)
    keyed.config = config(SEMANTICSCHOLAR_API_KEY="own-key-123")
    run(semanticscholar.search(keyed, "oversmoothing", "en", None, 2))
    assert [(url, kw["extra_headers"]) for url, kw in keyed.sent] == [
        ("https://api.semanticscholar.org/graph/v1/paper/search", {"x-api-key": "own-key-123"}),
        ("https://api.semanticscholar.org/graph/v1/paper/search/bulk", {"x-api-key": "own-key-123"})]
    # left out of the sets, and the reason names the setting that lets it in
    assert "semanticscholar" not in config().ENGINE_SETS["science"]
    assert semanticscholar.LEFT_OUT.endswith("goes in SEMANTICSCHOLAR_API_KEY")


def test_semanticscholar_rests_when_both_searches_are_limited_and_a_server_error_is_no_429():
    both = QueueHttp(resp(429, _S2_LIMITED, semanticscholar.API), resp(429, _S2_LIMITED, semanticscholar.API))
    with pytest.raises(net.RateLimited):
        run(semanticscholar.search(both, "oversmoothing", "en", None, 5))
    assert len(both.sent) == 2
    failed = QueueHttp(resp(504, "Endpoint request timed out", semanticscholar.API))
    with pytest.raises(net.Unavailable):
        run(semanticscholar.search(failed, "oversmoothing", "en", None, 5))
    assert len(failed.sent) == 1


# -- pubmed ------------------------------------------------------------------------------

def test_pubmed_names_a_bookshelf_entrys_book_and_update_and_gives_the_doi():
    # live answers of 2026-11-28, trimmed to four records: a trial, the
    # livertox and lactmed entries (pubdate 2012 and 2006, the years their
    # books began) and a reimbursement report whose title is empty
    http = QueueHttp(json_resp(200, page("pubmed", "esearch-erdafitinib.json")),
                     json_resp(200, page("pubmed", "esummary-erdafitinib.json")))
    trial, livertox, lactmed, report = run(pubmed.search(http, "erdafitinib", "en", None, 4))
    assert [p["id"] for _, p in http.sent[1:]] == ["31340094,34633784,32352704,40674532"]
    # the doi has its field; the elocationid repeated it in the snippet
    assert trial == {"title": "Erdafitinib in Locally Advanced or Metastatic Urothelial Carcinoma.",
                     "url": "https://pubmed.ncbi.nlm.nih.gov/31340094/", "doi": "10.1056/NEJMoa1817323",
                     "snippet": "N Engl J Med · 2019 Jul 25 · Loriot Y, Necchi A, Park SH et al. · Clinical Trial, Phase "
                                "II, Journal Article, Multicenter Study, Randomized Controlled Trial, Research Support, "
                                "Non-U.S. Gov't"}
    assert livertox == {"title": "Erdafitinib.", "url": "https://pubmed.ncbi.nlm.nih.gov/34633784/", "doi": "",
                        "snippet": "LiverTox: Clinical and Research Information on Drug-Induced Liver Injury (ncbi "
                                   "bookshelf) · National Institute of Diabetes and Digestive and Kidney Diseases · "
                                   "updated 2022 Dec 1 · Review"}
    assert lactmed["snippet"] == ("Drugs and Lactation Database (LactMed®) (ncbi bookshelf) · National Institute of "
                                  "Child Health and Human Development · updated 2020 Apr 20 · Review")
    assert report["title"] == ("Erdafitinib (Balversa): Therapeutic area: Locally advanced unresectable or metastatic "
                               "urothelial carcinoma: Reimbursement Review")
    assert report["snippet"] == "ncbi bookshelf · Canadian Agency for Drugs and Technologies in Health · 2025 May · Review"


def test_pubmed_keeps_a_pii_when_no_doi_is_known():
    hit = pubmed.to_hit("1", {"title": "A trial.", "source": "Lancet", "pubdate": "2020", "elocationid": "pii: S0140-6736(20)1"})
    assert hit["snippet"] == "Lancet · 2020 · pii: S0140-6736(20)1" and hit["doi"] == ""


# -- crossref and openalex ---------------------------------------------------------------

def test_crossref_skips_components_and_strips_title_markup(monkeypatch):
    async def api_json(http, name, url, query, **kw):
        assert kw["params"]["filter"].startswith("from-pub-date:")
        return {"message": {"items": [
            {"type": "component", "DOI": "10.7717/peerj.1/table-1", "title": ["Table 1 CRISPR off-target sites"]},
            {"type": "journal-article", "DOI": "10.1/X", "title": ["The <i>E. coli</i> CRISPR off-target map"],
             "author": [{"name": "CRISPR Consortium"}], "issued": {"date-parts": [[2024, 3, 5]]},
             "is-referenced-by-count": 12}]}}

    monkeypatch.setattr(crossref, "api_json", api_json)
    (hit,) = run(crossref.search(None, "crispr off-target", "en", None, 5, {"time": "year"}))
    assert hit == {"title": "The E. coli CRISPR off-target map", "url": "https://doi.org/10.1/X", "doi": "10.1/X",
                   "snippet": "2024-03-05 · CRISPR Consortium · journal-article · 12 citations"}


def test_crossref_keeps_the_rows_on_the_querys_subject():
    # live 2026-11-28, trimmed: crossref's first 10 rows for this query held
    # no erdafitinib paper; of these 6 rows the two that name the query's
    # study words alone and a peer review titled after a dulaglutide paper go
    http = QueueHttp(json_resp(200, page("crossref", "erdafitinib.json")))
    hits = run(crossref.search(http, "erdafitinib clinical trial efficacy safety outcomes", "en", None, 10))
    assert http.sent[0][1]["rows"] == 40
    assert [h["doi"] for h in hits] == ["10.36469/001c.120954", "10.1038/s41571-023-00836-0", "10.1093/oncolo/oyag174"]
    # the jats headings ("Background") are no part of the abstract's text
    assert hits[0]["snippet"] == (
        "For patients with locally advanced or metastatic urothelial carcinoma (la/mUC), prognosis is poor and "
        "effective treatment options are limited. Erdafitinib is an oral fibroblast growth factor receptor (FGFR) "
        "kinase inhibitor approved by the · 2024-08-20 · Suzy Van Sanden, Ayman Youssef, Simona Baculea et al. · "
        "Journal of Health Economics and Outcomes Research · journal-article · 2 citations")
    assert run(crossref.search(QueueHttp(json_resp(200, page("crossref", "erdafitinib.json"))),
                               "erdafitinib clinical trial efficacy safety outcomes", "en", None, 2))[1]["doi"] == \
        "10.1038/s41571-023-00836-0"


def _work(title, venue=(), authors=(), **more):
    return {"type": "journal-article", "DOI": "10.1/x", "title": [title], "container-title": list(venue),
            "author": list(authors), **more}


def test_crossref_topic_rule_on_the_measured_queries():
    on_topic = crossref.on_topic
    physics = query_tokens("quantum anomalous Hall effect magnetic topological insulator")
    # a chapter of a book on the quantum hall effect names two subject words
    assert not on_topic(physics, _work("Quantum Hall Effect", ["Quantum Hall Effect"]))
    assert on_topic(physics, _work("Graphene as a Topological Insulator: Anomalous Hall Effect", ["Quantum Hall Effect"]))
    # an organisation as author names no subject word: the national cancer
    # institute's definition of an fgfr3 mutation is no bladder cancer paper
    gene = query_tokens("FGFR3 mutation bladder cancer prognosis")
    assert not on_topic(gene, _work("FGFR3 Gene Mutation", ["Definitions"], [{"name": "National Cancer Institute"}]))
    assert on_topic(gene, _work("FGFR3 – a Central Player in Bladder Cancer Pathogenesis?", ["Bladder Cancer"]))
    # an inflected word names the query's word; one of two subject words is half
    german = query_tokens("Klimawandel Auswirkungen auf die Landwirtschaft in Deutschland")
    assert on_topic(german, _work("§ 14 Auswirkungen des Klimawandels auf die Landwirtschaft"))
    assert not on_topic(german, _work("Klimawandel – Auswirkungen auf die psychische Gesundheit"))
    assert on_topic(query_tokens("erdafitinib retinopathy"), _work("Erdafitinib", subtitle=["Calcinosis cutis"]))
    # a japanese work keeps its japanese title in original-title
    japanese = query_tokens("糖尿病 食事療法 効果")
    assert on_topic(japanese, _work("", **{"original-title": ["糖尿病の食事療法"]}))
    assert not on_topic(japanese, _work("Theoretical Basis of Diet Therapy of Diabetes"))
    # an exact title, and a person's name and the year in it
    assert on_topic(query_tokens("Lowry 1951 Protein measurement with the Folin phenol reagent"),
                    _work("PROTEIN MEASUREMENT WITH THE FOLIN PHENOL REAGENT", ["Journal of Biological Chemistry"],
                          [{"given": "Oliver H.", "family": "Lowry"}], issued={"date-parts": [[1951, 11]]}))


def test_crossref_titles_its_peer_reviews_out_and_names_subtitles_and_original_titles():
    review = _work('Review for "Selective Detection of Tyrosine Kinase Inhibitor Erdafitinib"', type="peer-review")
    assert crossref.to_hit(review) is None
    assert crossref.to_hit(_work("Erdafitinib", subtitle=["Retinopathy : case report"]))["title"] == \
        "Erdafitinib: Retinopathy : case report"
    assert crossref.to_hit(_work("", **{"original-title": ["糖尿病の食事療法"]}))["title"] == "糖尿病の食事療法"
    both = {"type": "journal-article", "DOI": "10.2169/naika.114.1738",
            "title": ["12. Nutrition therapy for diabetes", "12．糖尿病の食事療法"]}
    assert crossref.to_hit(both)["title"] == "12. Nutrition therapy for diabetes (12．糖尿病の食事療法)"


def test_openalex_sends_a_key_of_ones_own_as_a_bearer_token_and_no_mailto():
    keyless = Http(json_resp(200, json.dumps({"results": []})))
    run(openalex.search(keyless, "crispr", "en", None, 5))
    _, kw = keyless.sent[0]
    assert kw["extra_headers"] is None and "mailto" not in kw["params"] and "api_key" not in kw["params"]
    # a key of one's own rides in the header, out of the url weltsuche.log shows
    keyed = Http(json_resp(200, json.dumps({"results": []})))
    keyed.config = config(OPENALEX_API_KEY="own-key-123")
    run(openalex.search(keyed, "crispr", "en", None, 5))
    _, kw = keyed.sent[0]
    assert kw["extra_headers"] == {"Authorization": "Bearer own-key-123"} and "api_key" not in kw["params"]


def test_openalex_names_a_spent_budget():
    http = Http(resp(429, "{}", "https://api.openalex.org/works",
                     {"x-ratelimit-remaining": "3", "x-ratelimit-reset": "3600"}))
    with pytest.raises(net.RateLimited, match="keyless daily budget") as e:
        run(openalex.search(http, "crispr", "en", None, 5))
    assert e.value.retry_after == 3600


def test_openalex_names_the_limit_its_429_gives():
    # the body's reason (help.openalex.org/api/errors, 2026-11-28): a
    # per-second limit rests the engine for the second it asks, and the
    # daily budget is named untouched
    per_second = json.dumps({"error": "Rate limit exceeded", "reason": "requests_per_second", "perSecondLimit": 10,
                             "retryAfter": 0.2, "dailyRemainingUsd": 0.096})
    http = Http(resp(429, per_second, "https://api.openalex.org/works",
                     {"retry-after": "1", "x-ratelimit-remaining": "960"}))
    with pytest.raises(net.RateLimited) as e:
        run(openalex.search(http, "crispr", "en", None, 5))
    assert str(e.value) == ("openalex: more requests a second than this address may send without a key, 10 a second; "
                            "the day's budget is not spent: 960 credits left, a search costs 10")
    assert e.value.retry_after == 1
    # without a reason: what openalex gives keyless searches under heavy
    # load; three such came 2026-11-28 with Retry-After 34 to 38 s
    http = Http(resp(429, '{"error": "Rate limit exceeded"}', "https://api.openalex.org/works",
                     {"retry-after": "35", "x-ratelimit-remaining": "980"}))
    with pytest.raises(net.RateLimited) as e:
        run(openalex.search(http, "crispr", "en", None, 5))
    assert str(e.value) == ("openalex: a 429 without a reason, which openalex gives keyless searches while its search "
                            "is under heavy load; the day's budget is not spent: 980 credits left, a search costs 10")
    # papers.py takes "daily budget" in the rest's reason for the spent budget
    assert "daily budget" not in str(e.value)
    assert e.value.retry_after == 35
    # the reason alone names a spent budget, and its rest runs to midnight utc
    http = Http(resp(429, '{"reason": "daily_budget", "retryAfter": 5}', "https://api.openalex.org/works",
                     {"x-ratelimit-reset": "41759"}))
    with pytest.raises(net.RateLimited, match="keyless daily budget of this address is spent; it resets") as e:
        run(openalex.search(http, "crispr", "en", None, 5))
    assert e.value.retry_after == 41759


def test_openalex_answer():
    # a live answer of 2026-11-28, trimmed to two works and four authors each
    http = Http(json_resp(200, page("openalex", "perovskite.json")))
    review, older = run(openalex.search(http, "perovskite solar cell stability degradation", "en", None, 2))
    assert http.sent[0][1]["params"]["select"].endswith("abstract_inverted_index")
    assert review == {
        "title": "Stability of Perovskite Solar Cells: Degradation Mechanisms and Remedies",
        "url": "https://doi.org/10.3389/felec.2021.712785", "doi": "https://doi.org/10.3389/felec.2021.712785",
        "snippet": "Inorganic–organic metal halide perovskite light harvester-based perovskite solar cells (PSCs) have come "
                   "to the limelight of solar cell research due to their rapid growth in efficiency. At present, "
                   "stability and reliability are challenging a · 2021-08-20 · Sayantan Mazumdar, Ying Zhao, Xiaodan "
                   "Zhang · Frontiers in Electronics · 243 citations · open access: "
                   "https://www.frontiersin.org/articles/10.3389/felec.2021.712785/pdf"}
    assert older["snippet"].endswith(" · Taame Abraha Berhe, Wei-Nien Joe Su, Ching‐Hsiang Chen et al. · Energy & "
                                     "Environmental Science · 1888 citations")


def test_openalex_links_the_doi_and_names_the_free_copy():
    hit = openalex.to_hit({"doi": "https://doi.org/10.1/X", "display_name": "A <i>B</i>",
                           "open_access": {"oa_url": "https://arxiv.org/pdf/1"}})
    # the doi as openalex gives it: models.Hit spells every engine's doi alike
    assert hit == {"title": "A B", "url": "https://doi.org/10.1/X", "doi": "https://doi.org/10.1/X",
                   "snippet": "0 citations · open access: https://arxiv.org/pdf/1"}
    assert openalex.to_hit({"display_name": "No doi", "id": "https://openalex.org/W1"})["doi"] == ""
