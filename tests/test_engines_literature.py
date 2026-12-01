"""offline tests of the literature engines added on 2026-11-28 (dblp,
inspire, zbmath, datacite, hal, jstage, cyberleninka, scielo): each parser against
a live answer of that day, trimmed and kept under tests/pages/<engine>/,
and each api's answer to a query without a match. no network.
run: uv run --frozen pytest -q tests/test_engines_literature.py"""

import json

import pytest

from tests.helpers import PAGES, Http, QueueHttp, json_resp, run
from weltsuche import net
from weltsuche.engines import cyberleninka, datacite, dblp, hal, inspire, jstage, scielo, zbmath
from weltsuche.engines.common import ParseError, QueryError


def page(engine, name):
    return (PAGES / engine / name).read_text(encoding="utf-8")


def answered(mod, engine, name, query, n=10, lang="en"):
    http = QueueHttp(json_resp(200, page(engine, name)))
    return http, run(mod.search(http, query, lang, None, n))


# what each api answered a query without a match on 2026-11-28, and an
# answer whose result list went under another key, which is drift
_EMPTY_AND_RENAMED = [
    (dblp, {"result": {"query": "qxzvwplorkt* zzyqv*", "status": {"@code": "200", "text": "OK"},
                       "hits": {"@total": "0", "@computed": "0", "@sent": "0", "@first": "0"}}},
     {"result": {"hits": {"@total": "1", "@sent": "1", "hits": [{"info": {"title": "x"}}]}}}),
    (inspire, {"hits": {"hits": [], "total": 0}, "links": {}}, {"hits": {"results": [{"metadata": {}}], "total": 1}}),
    (datacite, {"data": [], "meta": {"total": 0, "totalPages": 0, "page": 1}, "links": {}},
     {"records": [{"id": "10.1/x"}], "meta": {"total": 1}}),
    (hal, {"response": {"numFound": 0, "start": 0, "maxScore": 0.0, "numFoundExact": True, "docs": []}},
     {"response": {"numFound": 1, "documents": [{"title_s": ["x"]}]}}),
    (cyberleninka, {"found": 0, "agg_term": None, "agg_year": None, "agg_journal": None, "agg_age": [], "agg_cat": None},
     {"found": 1, "items": [{"name": "x"}]}),
]


@pytest.mark.parametrize("mod,empty,renamed", _EMPTY_AND_RENAMED, ids=[m.NAME for m, _, _ in _EMPTY_AND_RENAMED])
def test_no_match_is_no_results_and_a_renamed_list_is_drift(mod, empty, renamed):
    assert run(mod.search(QueueHttp(json_resp(200, json.dumps(empty))), "qxzvwplorkt zzyqv", "en", None, 5)) == []
    with pytest.raises(ParseError, match="another shape than its api documents"):
        run(mod.search(QueueHttp(json_resp(200, json.dumps(renamed))), "x", "en", None, 5))


def test_dblp_cites_the_venue_and_links_the_electronic_edition():
    http, hits = answered(dblp, "dblp", "oversmoothing.json", "graph neural network oversmoothing", 4)
    assert http.sent[0][1] == {"q": "graph neural network oversmoothing", "format": "json", "h": 4, "c": 0}
    preprint, article, conference, _ = hits
    assert preprint == {"title": "On the Complexity of Optimal Graph Rewiring for Oversmoothing and Oversquashing in "
                                 "Graph Neural Networks",
                        "url": "https://doi.org/10.48550/arXiv.2603.26140", "doi": "10.48550/ARXIV.2603.26140",
                        "snippet": "CoRR abs/2603.26140 · 2026 · Mostafa Haghir Chehreghani · Informal and Other "
                                   "Publications · open access"}
    # one author as an object, several as a list; "Di Jin 0001" is dblp's
    # way of telling namesakes apart
    assert article["snippet"] == "Inf. Sci. 746: 123437 · 2026 · Renbiao Wang, Di Jin, Zhizhi Yu · Journal Articles"
    # a paper without a doi links to its proceedings
    assert conference["url"].startswith("https://proceedings.iclr.cc/paper_files/paper/2026/hash/")
    assert conference["doi"] == ""


def test_dblp_reads_a_single_hit_given_as_an_object():
    one = {"result": {"hits": {"@total": "1", "@sent": "1", "hit": {"info": {
        "authors": {"author": {"@pid": "1/1", "text": "Ada Lovelace"}}, "title": "Notes.", "venue": "Sketch",
        "year": "1843", "url": "https://dblp.org/rec/x"}}}}}
    assert run(dblp.search(QueueHttp(json_resp(200, json.dumps(one))), "notes", "en", None, 5)) == [
        {"title": "Notes", "url": "https://dblp.org/rec/x", "snippet": "Sketch · 1843 · Ada Lovelace", "doi": ""}]


def test_inspire_links_the_arxiv_copy_and_names_the_journal():
    http, (bilayer, disorder, _) = answered(inspire, "inspire", "qah.json",
                                            "quantum anomalous hall effect topological insulator", 3)
    assert "first_author.full_name" in http.sent[0][1]["fields"]
    assert "authors.full_name" not in http.sent[0][1]["fields"]
    assert bilayer == {
        "title": "Bilayer Haldane model: From trivial band insulator to fractionalized quantum anomalous Hall insulator",
        "url": "https://arxiv.org/abs/1804.01996", "doi": "10.1103/PhysRevB.98.125145",
        "snippet": "Motivated by work on the bulk topological proximity effect and the topological bootstrap, we consider "
                   "two coupled layers of quantum anomalous Hall (QAH) insulators with opposite signs of time-reversal "
                   "breaking, which leads to a trivial band · Phys.Rev.B 98, 125145 · 2018-04-05 · Sopheak Sorn · "
                   "arXiv:1804.01996 · article · 7 citations"}
    # without an arxiv id the doi is the link; "Yi, Xiao-Xia" reads as a name
    assert disorder["url"] == "https://doi.org/10.1088/1361-648X/adc0d9"
    assert " · Xiao-Xia Yi et al. · " in disorder["snippet"]


def test_inspire_names_the_collaboration_over_its_first_author():
    hit = inspire.to_hit({"metadata": {"titles": [{"title": "Observation of a new particle"}], "author_count": 2932,
                                       "first_author": {"full_name": "Aad, Georges"},
                                       "collaborations": [{"value": "ATLAS"}], "control_number": 1124337}})
    assert hit == {"title": "Observation of a new particle", "url": "https://inspirehep.net/literature/1124337",
                   "snippet": "ATLAS Collaboration", "doi": ""}


def test_zbmath_gives_the_review_and_reads_no_match_as_no_results():
    http, (conditions, survey, _) = answered(zbmath, "zbmath", "riemann.json", "Riemann hypothesis zeros", 3)
    assert http.sent[0][1] == {"search_string": "Riemann hypothesis zeros", "page": 0, "results_per_page": 3}
    # a review zbmath may not show is left out; "Csordas, George" reads as one person
    assert conditions == {"title": "Necessary and sufficient conditions and the Riemann hypothesis",
                          "url": "https://zbmath.org/4160870", "doi": "10.1016/0196-8858(90)90013-O",
                          "snippet": "Adv. Appl. Math. 11, No. 3, 328-357 (1990) · George Csordas, Richard S. Varga · "
                                     "msc 11M26 · journal article · zbl 0707.11062"}
    # the pointer to the proceedings volume is no part of the review
    assert survey["snippet"].startswith("The paper gives an excellent survey on relations between primes, quantum chaos")
    nothing = json.dumps({"result": None, "status": {"execution": "Entry not found!...", "execution_bool": False,
                                                     "internal_code": "successful access. No results found.",
                                                     "status_code": 404}})
    assert run(zbmath.search(QueueHttp(json_resp(404, nothing)), "qxzvwplorkt", "en", None, 5)) == []
    with pytest.raises(net.Rejected, match="http 404"):
        run(zbmath.search(QueueHttp(json_resp(404, "<html>moved</html>")), "x", "en", None, 5))


def test_datacite_keeps_one_of_a_records_version_dois():
    http, hits = answered(datacite, "datacite", "glacier.json", "glacier mass balance Alps", 3)
    assert http.sent[0][1]["fields[dois]"] == "doi,titles,creators,publisher,publicationYear,types,descriptions,url,version"
    # zenodo's two dois of one dataset, alike in title and snippet, are one hit
    assert [h["doi"] for h in hits] == ["10.5281/zenodo.24499702", "10.7939/r3zp3w79t"]
    assert hits[1] == {
        "title": "Interactive Modelling of Glacier Climatic Mass Balance in the Karakoram Range",
        "url": "https://ualberta.scholaris.ca/handle/123456789/80842", "doi": "10.7939/r3zp3w79t",
        "snippet": "Glacier behaviour in the Karakoram region of the greater Himalaya shows strong spatial and temporal "
                   "heterogeneity and, in some areas, anomalous trends compared with glaciers elsewhere in High Asia. "
                   "Knowledge of the mass balance fluctuations · Dissertation · University of Alberta Library · 2015 · "
                   "Collier, Sarah E"}
    assert hits[0]["snippet"].endswith(" · Dataset · Zenodo · 2026 · Karlijn Ploeg, Ann Rowan, Peter Almond et al.")


def test_hal_names_the_pdf_and_the_kind_of_work():
    http, (thesis, _, chapter) = answered(hal, "hal", "climat.json", "changement climatique agriculture", 3, "fr")
    assert http.sent[0][1]["rows"] == 3
    assert thesis["url"] == "https://hal.inrae.fr/tel-02809359v1" and thesis["doi"] == ""
    assert thesis["snippet"].endswith(" · 2012 · Aida Nefzi · thesis · pdf: https://hal.inrae.fr/tel-02809359/document")
    assert chapter == {
        "title": "Les agricultures familiales face au changement climatique : un potentiel d'adaptation par "
                 "l'agroécologie",
        "url": "https://hal.science/hal-05293546v1", "doi": "",
        "snippet": "Si les enjeux du changement climatique pour l’agriculture sont relativement connus, peu de travaux "
                   "analysent en profondeur ou de manière systématique l’importance et les implications des formes et "
                   "des structures de production — depuis les a · 2025 · Jean-Michel Sourisseau, Jean-François Le Coq "
                   "· book chapter · pdf: https://hal.science/hal-05293546/document"}


def test_jstage_puts_the_search_languages_title_first():
    feed = (PAGES / "jstage" / "diabetes-diet.xml").read_bytes()
    burden, uric = jstage.parse(feed, "ja")
    assert burden == {"title": "老年糖尿病患者の食事療法の負担感について (Burden of Dietary Therapy on Elderly Patients with "
                               "Diabetes Mellitus)",
                      "url": "https://www.jstage.jst.go.jp/article/geriatrics1964/32/12/32_12_804/_article/-char/ja/",
                      "snippet": "日本老年医学会雑誌 32(12) p. 804 · 1995 · 荒木 厚, 出雲 祐二, 井上 潤一郎 et al.",
                      "doi": "10.3143/geriatrics.32.804"}
    # a work with a japanese title only keeps it in an english search
    assert jstage.parse(feed, "en")[1]["title"] == "糖尿病患者における高尿酸血症の病態について"
    assert jstage.parse(feed, "en")[0]["snippet"] == ("Nippon Ronen Igakkai Zasshi. Japanese Journal of Geriatrics "
                                                      "32(12) p. 804 · 1995 · Atsushi Araki, Yuuji Izumo, "
                                                      "Jun-ichiro Inoue et al.")
    (perovskite,) = jstage.parse((PAGES / "jstage" / "perovskite.xml").read_bytes(), "en")
    assert perovskite["url"] == "https://www.jstage.jst.go.jp/article/matertrans/65/9/65_MT-N2024002/_article"


_STATUS = ('<?xml version="1.0" encoding="UTF-8"?><feed xmlns="http://www.w3.org/2005/Atom"><result>'
           '<status>{0}</status><message>{1}</message></result></feed>')


def test_jstage_reads_its_status_codes():
    # the manual's codes: ERR_001 is a search without a match
    assert jstage.parse(_STATUS.format("ERR_001", "ERR_001")) == []
    with pytest.raises(net.RateLimited, match="ERR_003"):
        jstage.parse(_STATUS.format("ERR_003", "ERR_003"))
    with pytest.raises(QueryError, match="ERR_012:text"):
        jstage.parse(_STATUS.format("ERR_012", "ERR_012:text"))
    with pytest.raises(net.Unavailable):
        jstage.parse(_STATUS.format("SYS_ERR_009", ""))
    with pytest.raises(ParseError):
        jstage.parse("<html>maintenance</html>")


def test_jstage_searches_the_full_text():
    http = QueueHttp(json_resp(200, "", content=(PAGES / "jstage" / "perovskite.xml").read_bytes()))
    (hit,) = run(jstage.search(http, "perovskite solar cell stability", "en", None, 5))
    assert http.sent[0][1] == {"service": 3, "text": "perovskite solar cell stability", "count": 5}
    assert hit["doi"] == "10.2320/matertrans.MT-N2024002"


def _jstage_feed(*articles):
    entries = "".join(f"<entry><article_title><ja><![CDATA[{title}]]></ja></article_title><article_link><ja>"
                      f"https://www.jstage.jst.go.jp/article/geriatrics1964/32/12/{code}/_article/-char/ja/</ja>"
                      f"</article_link></entry>" for code, title in articles)
    return ('<?xml version="1.0" encoding="UTF-8"?><feed xmlns="http://www.w3.org/2005/Atom" '
            'xmlns:prism="http://prismstandard.org/namespaces/basic/2.0/"><result><status>0</status></result>'
            f'{entries}</feed>').encode()


def test_jstage_lifts_the_titles_that_hold_the_most_query_words():
    # the webapi's order for this query on 2026-11-28: its full-text score put
    # two papers without 食事療法 ahead of the one whose title holds every word
    feed = _jstage_feed(("32_12_797", "老年糖尿病患者の糖尿病負担感の規定要因"),
                        ("32_12_786", "老年者糖尿病における糖尿病総合負担度スケール作成の試み"),
                        ("32_12_804", "老年糖尿病患者の食事療法の負担感について"))
    hits = run(jstage.search(QueueHttp(json_resp(200, "", content=feed)), "老年糖尿病患者 食事療法 負担感", "ja", None, 3))
    assert [h["url"].split("/")[7] for h in hits] == ["32_12_804", "32_12_797", "32_12_786"]
    # titles that hold as many words keep the webapi's order, a latin query's too
    saved = (PAGES / "jstage" / "diabetes-diet.xml").read_bytes()
    hits = run(jstage.search(QueueHttp(json_resp(200, "", content=saved)), "diabetes dietary therapy", "en", None, 5))
    assert [h["doi"] for h in hits] == ["10.3143/geriatrics.32.804", jstage.parse(saved, "en")[1]["doi"]]
    hits = run(jstage.search(QueueHttp(json_resp(200, "", content=feed)), "老年 負担", "ja", None, 3))
    assert [h["url"].split("/")[7] for h in hits] == ["32_12_797", "32_12_786", "32_12_804"]


def test_cyberleninka_posts_the_query_and_links_the_article():
    http = Http(json_resp(200, page("cyberleninka", "vitamin-d.json")))
    status, tyumen, adults = run(cyberleninka.search(http, "дефицит витамина D распространенность", "ru", None, 3))
    ((url, sent),) = http.sent
    assert url == "https://cyberleninka.ru/api/search"
    assert sent["json_body"] == {"mode": "articles", "q": "дефицит витамина D распространенность", "size": 3, "from": 0}
    assert status == {
        "title": "СТАТУС ВИТАМИНА D У ЖИТЕЛЕЙ РОССИЙСКОЙ ФЕДЕРАЦИИ, ЕГО ВОЗРАСТНЫЕ ОСОБЕННОСТИ И ВЗАИМОСВЯЗЬ С УРОВНЕМ "
                 "ПАРАТИРЕОИДНОГО ГОРМОНА",
        "url": "https://cyberleninka.ru/article/n/status-vitamina-d-u-zhiteley-rossiyskoy-federatsii-ego-vozrastnye-"
               "osobennosti-i-vzaimosvyaz-s-urovnem-paratireoidnogo-gormona",
        "snippet": "Отмечена высокая распространенность выраженного дефицита витамина D у лиц младше 20 лет и старше 80 лет. "
                   "· Архивъ внутренней медицины · 2024 · Д. А. Мармалюк, Г. Е. Рунова, И. В. Глинкина et al. · "
                   "Scopus, ВАК"}
    # the search highlights (<b>) are gone; an article without an abstract still names its journal
    assert "<b>" not in tyumen["snippet"]
    assert adults["snippet"] == "Кардиоваскулярная терапия и профилактика · 2021 · Кушникова И. П. · Scopus, ВАК, RSCI"


def test_scielo_asks_crossref_for_scielos_members_only():
    # live 2026-11-30, trimmed to 5 rows: search.scielo.org answered with a
    # bunny shield challenge, so scielo is crossref limited to its members
    http = QueueHttp(json_resp(200, page("scielo", "cambio-climatico.json")))
    hits = run(scielo.search(http, "cambio climático agricultura", "es", None, 3))
    assert [h["url"] for h in hits] == ["https://doi.org/10.4067/s0718-34292015000200001",
                                        "https://doi.org/10.7476/9789978108178.0008",
                                        "https://doi.org/10.1590/scielopreprints.11396"]
    assert hits[0]["title"] == ("Agricultura en el Desierto: ¿una utopía del ayer o una realidad ante el cambio "
                                "climático?")
    assert hits[0]["snippet"] == "2015-05 · José Gregorio Delatorre Herrera · Idesia (Arica) · journal-article · 1 citations"
    url, params = http.sent[0]
    assert url == "https://api.crossref.org/works"
    assert params["filter"] == "member:530,member:2516,member:2868"
    assert params["query"] == "cambio climático agricultura" and params["rows"] == 12
    # crossref's public pool takes one request at a time: queued with the crossref engine
    assert http.buckets == ["crossref"]
