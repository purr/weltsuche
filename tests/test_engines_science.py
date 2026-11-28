"""offline tests of the science, medical and legal engines: each parser
against a small answer captured live on 2026-11-25 and trimmed
(tests/pages/<engine>/), or one written in the api's shape. no network.
run: uv run --frozen pytest -q tests/test_engines_science.py"""

import json
from contextlib import asynccontextmanager
from datetime import date
from types import SimpleNamespace

import pytest

from tests.helpers import PAGES, Http, NullCache, QuietBreakers, config, rendered, resp, run
from weltsuche import browser, net, settings
from weltsuche import engines as engines_mod
from weltsuche.engines import (
    arxiv,
    bailii,
    chembl,
    clinicaltrials,
    courtlistener,
    crossref,
    ema,
    eurlex,
    europepmc,
    ncbi_gene,
    openalex,
    openfda,
    pubchem,
    pubmed,
    rechtsinformationen,
    uniprot,
)
from weltsuche.engines.common import ParseError


def page(engine, name):
    return (PAGES / engine / name).read_text(encoding="utf-8")


def json_resp(status, text, content=None):
    return SimpleNamespace(status_code=status, text=text, url="https://e.example/", content=content,
                           headers=SimpleNamespace(get=lambda k, d=None: d), json=lambda: json.loads(text))


class QueueHttp:
    """answers each request with the next of `answers`, recording the urls
    and the queue each request is spaced in (net.Http: its bucket, by default
    the engine's name)."""

    def __init__(self, *answers):
        self.answers, self.sent, self.buckets = list(answers), [], []

    async def request(self, name, method, url, **kw):
        self.sent.append((url, kw.get("params")))
        self.buckets.append(kw.get("bucket") or name)
        return self.answers.pop(0)

    async def get(self, name, url, **kw):
        return await self.request(name, "GET", url, **kw)


def test_the_sets_hold_only_known_engines_and_neither_is_a_default():
    cfg = settings._keys(settings.EXAMPLE)
    for name in ("medical", "legal"):
        for members in cfg["ENGINE_SETS"][name].values():
            assert set(members) <= set(engines_mod.MODULES)
    defaults = {e for names in cfg["ENGINES_BY_LANG"].values() for e in names}
    assert not defaults & {"clinicaltrials", "openfda", "ema", "chembl", "courtlistener", "eurlex", "bailii"}


# -- medical --------------------------------------------------------------------------------

def test_clinicaltrials_names_phase_status_results_and_who():
    first, second = [clinicaltrials.to_hit(s) for s in json.loads(page("clinicaltrials", "studies.json"))["studies"]]
    assert first == {
        "title": "A Study of Oral Erdafitinib in People With Recurrent Non-Invasive Bladder Cancer",
        "url": "https://clinicaltrials.gov/study/NCT04917809",
        "snippet": "NCT04917809 · phase 2 · active not recruiting · no results posted · conditions: Bladder Cancer, "
                   "Recurrent Bladder Cancer, FGFR3 Gene Mutation · interventions: Erdafitinib · Memorial Sloan "
                   "Kettering Cancer Center · start 2022-02-17 · 20 enrolled"}
    assert second["snippet"].startswith("NCT04963153 · early phase 1 · active not recruiting · results posted · "
                                        "conditions: Locally Advanced Bladder Urothelial Carcinoma, Locally Advanced "
                                        "Renal Pelvis Urothelial Carcinoma, Locally Advanced Ureter Urothelial "
                                        "Carcinoma, Locally Advanced Urethral Urothelial Carcinoma (+2)")


def test_openfda_quotes_each_word_and_links_the_label_on_dailymed():
    assert openfda.search_term("erdafitinib FGFR3") == '"erdafitinib" AND "FGFR3"'
    assert openfda.search_term("openfda.brand_name:balversa") == "openfda.brand_name:balversa"
    (hit,) = [openfda.to_hit(r) for r in json.loads(page("openfda", "label.json"))["results"]]
    assert hit == {
        "title": "BALVERSA (erdafitinib)",
        "url": "https://dailymed.nlm.nih.gov/dailymed/drugInfo.cfm?setid=2a8aa5c0-6c92-4566-8c45-e8f4d1fc20ee",
        "snippet": "Janssen Products, LP label · effective 2025-11-17 · oral · indications and usage: BALVERSA is "
                   "indicated for the treatment of adult patients with locally advanced or metastatic urothelial "
                   "carcinoma (mUC) with susceptible FGFR3 genetic alterations whose disease has progressed on or "
                   "after at least one l…"}


def test_openfda_takes_only_a_field_value_pair_as_its_own_syntax():
    # any colon passed the words as they were, "diabetes:" read as a field
    assert openfda.search_term("Type 2 diabetes: metformin") == '"Type" AND "2" AND "diabetes" AND "metformin"'
    assert openfda.search_term("COVID-19: vaccine myocarditis") == '"COVID-19" AND "vaccine" AND "myocarditis"'
    assert openfda.search_term("_exists_:boxed_warning") == "_exists_:boxed_warning"


def test_openfda_no_match_is_no_results_but_another_404_is_not():
    assert run(openfda.search(QueueHttp(json_resp(404, '{"error":{"code":"NOT_FOUND","message":"No matches found!"}}')),
                              "qxzvwplorkt", "en", None, 5)) == []
    with pytest.raises(net.Rejected, match="http 404"):
        run(openfda.search(QueueHttp(json_resp(404, "<html>gone</html>")), "x", "en", None, 5))


def test_uniprot_entry():
    hit = uniprot.to_hit({
        "entryType": "UniProtKB reviewed (Swiss-Prot)", "primaryAccession": "P22607", "uniProtkbId": "FGFR3_HUMAN",
        "organism": {"scientificName": "Homo sapiens"},
        "proteinDescription": {"recommendedName": {"fullName": {"value": "Fibroblast growth factor receptor 3"}}},
        "genes": [{"geneName": {"value": "FGFR3"}}], "sequence": {"length": 806},
        "comments": [{"commentType": "FUNCTION", "texts": [{"value": "Tyrosine-protein kinase."}]}]})
    assert hit == {"title": "Fibroblast growth factor receptor 3", "url": "https://www.uniprot.org/uniprotkb/P22607/entry",
                   "snippet": "P22607 FGFR3_HUMAN · Homo sapiens · gene FGFR3 · 806 aa · reviewed · Tyrosine-protein kinase."}
    assert "unreviewed" in uniprot.to_hit({"entryType": "UniProtKB unreviewed (TrEMBL)", "primaryAccession": "A0A1"})["snippet"]


def test_ncbi_gene_summary():
    hit = ncbi_gene.to_hit("2261", {"name": "FGFR3", "description": "fibroblast growth factor receptor 3",
                                    "organism": {"scientificname": "Homo sapiens"}, "chromosome": "4",
                                    "maplocation": "4p16.3", "otheraliases": "ACH, CD333",
                                    "summary": "This gene encodes a member of the FGFR family."})
    assert hit == {"title": "FGFR3 (fibroblast growth factor receptor 3)", "url": "https://www.ncbi.nlm.nih.gov/gene/2261",
                   "snippet": "gene id 2261 · Homo sapiens · 4p16.3 · aliases: ACH, CD333 · This gene encodes a "
                              "member of the FGFR family."}


def test_ncbi_gene_waits_in_pubmeds_queue():
    # e-utilities' 3 requests a second are one pool per address: in a queue
    # of their own, ncbi_gene's requests went out beside pubmed's
    http = QueueHttp(json_resp(200, json.dumps({"esearchresult": {"count": "2", "idlist": ["2261", "1"]}})),
                     json_resp(200, json.dumps({"result": {"uids": ["2261", "1"], "2261": {"name": "FGFR3"},
                                                           "1": {"name": ""}}})))
    hits = run(ncbi_gene.search(http, "FGFR3", "en", None, 5))
    # a record without a name (discontinued) is left out
    assert hits == [{"title": "FGFR3", "url": "https://www.ncbi.nlm.nih.gov/gene/2261", "snippet": "gene id 2261"}]
    assert http.buckets == ["pubmed", "pubmed"]


def test_chembl_puts_the_best_activities_on_the_first_molecule():
    http = QueueHttp(
        json_resp(200, json.dumps({"molecules": [
            {"molecule_chembl_id": "CHEMBL3545376", "pref_name": "ERDAFITINIB", "max_phase": "4.0",
             "molecule_type": "Small molecule", "first_approval": 2019,
             "molecule_properties": {"full_molformula": "C25H30N6O2", "full_mwt": "446.56"}},
            {"molecule_chembl_id": "CHEMBL3948043", "pref_name": None, "max_phase": None}]})),
        json_resp(200, json.dumps({"targets": [{"target_chembl_id": "CHEMBL2742", "pref_name": "Fibroblast growth factor "
                                           "receptor 3", "organism": "Homo sapiens", "target_type": "SINGLE PROTEIN"}]})),
        json_resp(200, json.dumps({"activities": [
            {"standard_type": "IC50", "standard_relation": "=", "standard_value": "0.066000", "standard_units": "nM",
             "target_pref_name": "Fibroblast growth factor receptor 3", "pchembl_value": "10.18"},
            {"standard_type": "IC50", "standard_relation": ">", "standard_value": "10000.0", "standard_units": "nM",
             "target_pref_name": "Fibroblast growth factor receptor 3", "pchembl_value": None}]})))
    hits = run(chembl.search(http, "erdafitinib FGFR3", "en", None, 5))
    assert [h["title"] for h in hits] == ["Erdafitinib", "CHEMBL3948043", "Fibroblast growth factor receptor 3"]
    assert hits[0]["snippet"] == ("CHEMBL3545376 · Small molecule · approved · first approved 2019 · C25H30N6O2 "
                                  "446.56 Da · IC50 0.066 nM on Fibroblast growth factor receptor 3 (pChEMBL 10.18); "
                                  "IC50 > 10000 nM on Fibroblast growth factor receptor 3")
    assert hits[2]["snippet"] == "CHEMBL2742 · target · single protein · Homo sapiens"
    # the activities asked for the first molecule on the first target
    assert http.sent[2][1]["molecule_chembl_id"] == "CHEMBL3545376" and http.sent[2][1]["target_chembl_id"] == "CHEMBL2742"


CHEMBL_MOLECULES = {"molecules": [{"molecule_chembl_id": "CHEMBL3545376", "pref_name": "ERDAFITINIB", "max_phase": "4.0"}]}
CHEMBL_TARGETS = {"targets": [{"target_chembl_id": "CHEMBL2742", "pref_name": "Fibroblast growth factor receptor 3",
                               "organism": "Homo sapiens", "target_type": "SINGLE PROTEIN"}]}


@pytest.mark.parametrize("activities", [json_resp(500, "busy"), json_resp(400, "unknown filter"),
                                        json_resp(200, "<html>maintenance</html>"),
                                        json_resp(200, json.dumps({"activity": []}))])
def test_chembl_keeps_its_molecules_and_targets_when_the_activities_fail(activities):
    # the third request only adds detail: its server error or changed answer
    # cost the hits already in hand
    http = QueueHttp(json_resp(200, json.dumps(CHEMBL_MOLECULES)), json_resp(200, json.dumps(CHEMBL_TARGETS)), activities)
    assert run(chembl.search(http, "erdafitinib FGFR3", "en", None, 5)) == [
        {"title": "Erdafitinib", "url": "https://www.ebi.ac.uk/chembl/explore/compound/CHEMBL3545376",
         "snippet": "CHEMBL3545376 · approved"},
        {"title": "Fibroblast growth factor receptor 3", "url": "https://www.ebi.ac.uk/chembl/explore/target/CHEMBL2742",
         "snippet": "CHEMBL2742 · target · single protein · Homo sapiens"}]


def test_chembl_rate_limit_on_the_activities_still_rests_it():
    http = QueueHttp(json_resp(200, json.dumps(CHEMBL_MOLECULES)), json_resp(200, json.dumps(CHEMBL_TARGETS)),
                     json_resp(429, "slow down"))
    with pytest.raises(net.RateLimited, match="http 429"):
        run(chembl.search(http, "erdafitinib FGFR3", "en", None, 5))


def test_chembl_lists_under_another_key_are_drift_and_its_empty_answer_is_none():
    http = QueueHttp(json_resp(200, json.dumps({"results": [{"molecule_chembl_id": "CHEMBL1"}]})),
                     json_resp(200, json.dumps({"targets": []})))
    with pytest.raises(ParseError, match="another shape than its api documents"):
        run(chembl.search(http, "x", "en", None, 5))
    # what chembl answered a query without a match (seen 2026-11-28)
    http = QueueHttp(json_resp(200, json.dumps({"molecules": [], "page_meta": {"total_count": 0}})),
                     json_resp(200, json.dumps({"page_meta": {"total_count": 0}, "targets": []})))
    assert run(chembl.search(http, "x", "en", None, 5)) == []


def test_pubchem_tries_the_words_when_the_query_is_no_name():
    assert pubchem.names("erdafitinib FGFR3 kinase inhibitor") == ["erdafitinib FGFR3 kinase inhibitor", "erdafitinib",
                                                                   "FGFR3"]
    missing = json_resp(404, '{"Fault":{"Code":"PUGREST.NotFound","Message":"No CID found"}}')
    found = json_resp(200, json.dumps({"PropertyTable": {"Properties": [
        {"CID": 67462786, "MolecularFormula": "C25H30N6O2", "MolecularWeight": "446.5", "ConnectivitySMILES": "CC(C)N",
         "InChIKey": "OLAHOMJCDNXHFI-UHFFFAOYSA-N", "Title": "Erdafitinib"}]}}))
    http = QueueHttp(missing, found)
    (hit,) = run(pubchem.search(http, "erdafitinib FGFR3", "en", None, 5))
    assert hit == {"title": "Erdafitinib", "url": "https://pubchem.ncbi.nlm.nih.gov/compound/67462786",
                   "snippet": "CID 67462786 · C25H30N6O2 · 446.5 g/mol · InChIKey OLAHOMJCDNXHFI-UHFFFAOYSA-N · "
                              "SMILES CC(C)N"}
    assert http.sent[0][0].startswith(
        "https://pubchem.ncbi.nlm.nih.gov/rest/pug/compound/name/erdafitinib%20FGFR3/property/")


# answers that matched through what their hit does not show: a synonym, a
# trade name, a disease note, a phenotype, an intervention's code, an
# abstract, a label section, a pharmacotherapeutic group
_UNSHOWN_MATCHES = [
    ("pubchem", "paracetamol", "Acetaminophen"),
    ("chembl", "tylenol", "PARACETAMOL"),
    ("uniprot", "achondroplasia", "Fibroblast growth factor receptor 3"),
    ("ncbi_gene", "achondroplasia", "FGFR3: fibroblast growth factor receptor 3"),
    ("clinicaltrials", "mk-3475", "Study of Pembrolizumab in Advanced Melanoma"),
    ("europepmc", "anosmia", "Smell and taste dysfunction in COVID-19"),
    ("openfda", "hepatotoxicity", "TYLENOL (acetaminophen)"),
    ("ema", "antineoplastic", "Keytruda"),
]


@pytest.mark.parametrize("name, query, title", _UNSHOWN_MATCHES, ids=[n for n, _, _ in _UNSHOWN_MATCHES])
def test_an_api_hit_that_matched_through_a_field_it_does_not_show_is_no_decoy(monkeypatch, name, query, title):
    async def search(http, q, lang, region, n, params=None):
        return [{"title": title, "url": f"{engines_mod.MODULES[name].HOME}record/1", "snippet": ""}]

    monkeypatch.setattr(engines_mod.MODULES[name], "search", search)
    hits, status = run(engines_mod.run(name, None, QuietBreakers(), NullCache(), config(), query, "en", "us", 5))
    assert (status.ok, status.note, [h.title for h in hits]) == (True, "", [title])


def test_europepmc_hit():
    hit = europepmc.to_hit({"id": "42941789", "source": "MED", "pmcid": "PMC13704757", "doi": "10.3390/ijms27209014",
                            "title": "pH-Responsive Erdafitinib Liposomes.", "authorString": "Liang H, Li G, Zhang W, Wu X.",
                            "journalTitle": "Int J Mol Sci", "pubYear": "2026", "isOpenAccess": "Y", "citedByCount": 0})
    assert hit == {"title": "pH-Responsive Erdafitinib Liposomes", "url": "https://europepmc.org/article/MED/42941789",
                   "snippet": "Int J Mol Sci · 2026 · Liang H, Li G, Zhang W et al. · open access · PMC13704757 · "
                              "doi 10.3390/ijms27209014 · 0 citations"}


def test_europepmc_reads_a_null_detail_and_leaves_out_an_entry_of_another_shape():
    # either of the last two failed the whole answer as drift
    answer = {"hitCount": 3, "resultList": {"result": [
        {"id": "1", "source": "MED", "title": "A study.", "journalTitle": "Int J Mol Sci", "pubYear": "2026"},
        {"id": "2", "source": "MED", "title": "A report.", "bookOrReportDetails": None, "pubYear": "2025"},
        "not a record"]}}
    assert run(europepmc.search(QueueHttp(json_resp(200, json.dumps(answer))), "x", "en", None, 5)) == [
        {"title": "A study", "url": "https://europepmc.org/article/MED/1", "snippet": "Int J Mol Sci · 2026"},
        {"title": "A report", "url": "https://europepmc.org/article/MED/2", "snippet": "2025"}]


# an answer whose result list went under another key, and the answer each api
# gave a query without a match (seen 2026-11-28): the first is drift, the
# second no results. read as .get(key) or [], both were no results
_RENAMED_AND_EMPTY = [
    (rechtsinformationen, {"@type": "hydra:Collection", "totalItems": 1, "items": [{"item": {"documentNumber": "K1"}}]},
     {"@type": "hydra:Collection", "totalItems": 0, "member": [], "view": {"next": None}}),
    (clinicaltrials, {"data": [{"protocolSection": {}}]}, {"studies": []}),
    (europepmc, {"hitCount": 1, "resultList": {"results": [{"id": "1"}]}},
     {"version": "6.9", "hitCount": 0, "resultList": {"result": []}}),
    (uniprot, {"entries": [{"primaryAccession": "P22607"}]}, {"results": []}),
    (ncbi_gene, {"header": {"type": "esearch"}, "result": {"idlist": ["2261"]}},
     {"header": {"type": "esearch", "version": "0.3"}, "esearchresult": {"count": "0", "idlist": []}}),
    (pubmed, {"header": {"type": "esearch"}, "result": {"idlist": ["1"]}},
     {"header": {"type": "esearch", "version": "0.3"}, "esearchresult": {"count": "0", "idlist": []}}),
]


@pytest.mark.parametrize("mod,renamed,empty", _RENAMED_AND_EMPTY, ids=[m.NAME for m, _, _ in _RENAMED_AND_EMPTY])
def test_a_result_list_under_another_key_is_drift_not_no_results(mod, renamed, empty):
    with pytest.raises(ParseError, match="another shape than its api documents"):
        run(mod.search(QueueHttp(json_resp(200, json.dumps(renamed))), "x", "de", None, 5))
    assert run(mod.search(QueueHttp(json_resp(200, json.dumps(empty))), "x", "de", None, 5)) == []


EMA_RECORDS = [
    {"category": "Human", "name_of_medicine": "Kerendia", "active_substance": "finerenone",
     "therapeutic_indication": "chronic kidney disease", "medicine_status": "Authorised"},
    {"category": "Human", "name_of_medicine": "Balversa", "medicine_status": "Authorised",
     "international_non_proprietary_name_common_name": "erdafitinib", "active_substance": "Erdafitinib",
     "therapeutic_area_mesh": "Urologic Neoplasms", "marketing_authorisation_date": "22/08/2024",
     "additional_monitoring": "Yes", "orphan_medicine": "No", "marketing_authorisation_developer_applicant_holder":
         "Janssen-Cilag International N.V.", "therapeutic_indication": "unresectable or metastatic urothelial "
         "carcinoma harbouring susceptible FGFR3 genetic alterations",
     "medicine_url": "https://www.ema.europa.eu/en/medicines/human/EPAR/balversa"},
    {"category": "Human", "name_of_medicine": "Padcev", "active_substance": "enfortumab vedotin",
     "therapeutic_indication": "urothelial carcinoma after an FGFR3 inhibitor such as erdafitinib",
     "medicine_status": "Authorised"},
]


def test_ema_ranks_every_word_first_then_the_name():
    assert [r["name_of_medicine"] for r in ema.match(EMA_RECORDS, "erdafitinib FGFR3", 5)] == ["Balversa", "Padcev"]
    assert ema.match(EMA_RECORDS, "kidney", 5) == [EMA_RECORDS[0]]
    assert ema.to_hit(EMA_RECORDS[1]) == {
        "title": "Balversa", "url": "https://www.ema.europa.eu/en/medicines/human/EPAR/balversa",
        "snippet": "authorised · Erdafitinib · Urologic Neoplasms · authorised 2024-08-22 · additional monitoring · "
                   "Janssen-Cilag International N.V. · unresectable or metastatic urothelial carcinoma harbouring "
                   "susceptible FGFR3 genetic alterations"}


def test_ema_downloads_its_catalogue_once(monkeypatch):
    monkeypatch.setattr(ema, "_catalogue", {"at": 0.0, "records": []})
    http = QueueHttp(json_resp(200, json.dumps({"meta": {"total_records": 3}, "data": EMA_RECORDS})))
    assert [h["title"] for h in run(ema.search(http, "erdafitinib", "en", None, 5))] == ["Balversa", "Padcev"]
    assert [h["title"] for h in run(ema.search(http, "finerenone", "en", None, 5))] == ["Kerendia"]
    assert [u for u, _ in http.sent] == [
        "https://www.ema.europa.eu/en/documents/report/medicines-output-medicines_json-report_en.json"]


def test_ema_report_without_records_is_drift_not_no_results(monkeypatch):
    # stored as no records, it answered every query "no results" and was
    # downloaded again for each search
    monkeypatch.setattr(ema, "_catalogue", {"at": 0.0, "records": []})
    renamed = json_resp(200, json.dumps({"meta": {"total_records": 3}, "results": EMA_RECORDS}))
    with pytest.raises(ParseError, match="the medicines report holds no medicine records"):
        run(ema.search(QueueHttp(renamed), "erdafitinib", "en", None, 5))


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


# -- crossref and openalex ---------------------------------------------------------------

def test_crossref_skips_components_and_strips_title_markup(monkeypatch):
    async def api_json(http, name, url, query, **kw):
        assert kw["params"]["filter"].startswith("from-pub-date:")
        return {"message": {"items": [
            {"type": "component", "DOI": "10.7717/peerj.1/table-1", "title": ["Table 1"]},
            {"type": "journal-article", "DOI": "10.1/x", "title": ["The <i>E. coli</i> genome"],
             "author": [{"name": "CRISPR Consortium"}], "issued": {"date-parts": [[2024, 3, 5]]},
             "is-referenced-by-count": 12}]}}

    monkeypatch.setattr(crossref, "api_json", api_json)
    (hit,) = run(crossref.search(None, "crispr off-target", "en", None, 5, {"time": "year"}))
    assert hit["title"] == "The E. coli genome" and hit["url"] == "https://doi.org/10.1/x"
    assert hit["snippet"] == "2024-03-05 · CRISPR Consortium · journal-article · 12 citations"


def test_openalex_names_a_spent_budget():
    http = Http(resp(429, "{}", "https://api.openalex.org/works",
                     {"x-ratelimit-remaining": "3", "x-ratelimit-reset": "3600"}))
    with pytest.raises(net.RateLimited, match="keyless daily budget") as e:
        run(openalex.search(http, "crispr", "en", None, 5))
    assert e.value.retry_after == 3600


def test_openalex_links_the_doi_and_names_the_free_copy():
    hit = openalex.to_hit({"doi": "https://doi.org/10.1/x", "display_name": "A <i>B</i>",
                           "open_access": {"oa_url": "https://arxiv.org/pdf/1"}})
    assert hit["url"] == "https://doi.org/10.1/x" and hit["title"] == "A B"
    assert hit["snippet"] == "0 citations · open access: https://arxiv.org/pdf/1"
