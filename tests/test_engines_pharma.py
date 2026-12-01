"""offline tests of the medical and pharmacology engines: trials, drug
labels, genes, proteins, compounds, ligand-target pharmacology,
drug-disease associations, drug-gene interactions, pharmacogenomics and
adverse event reports. each parser against a small answer captured live
and trimmed (tests/pages/<engine>/), or one written in the api's shape. no
network. run: uv run --frozen pytest -q tests/test_engines_pharma.py"""

import csv
import io
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.helpers import (PAGES, NullCache, QueueHttp, QuietBreakers, check_renamed_and_empty, config, json_resp,
                           run)
from weltsuche import net
from weltsuche import engines as engines_mod
from weltsuche.engines import (
    chembl,
    clinicaltrials,
    clinpgx,
    dgidb,
    ema,
    faers,
    iuphar,
    ncbi_gene,
    openfda,
    opentargets,
    pubchem,
    rxclass,
    rxnorm,
    uniprot,
)
from weltsuche.engines.common import NeedsLogin, ParseError


def page(engine, name):
    return (PAGES / engine / name).read_text(encoding="utf-8")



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


def test_openfda_links_the_label_on_dailymed():
    (hit,) = [openfda.to_hit(r) for r in json.loads(page("openfda", "label.json"))["results"]]
    assert hit == {
        "title": "BALVERSA (erdafitinib)",
        "url": "https://dailymed.nlm.nih.gov/dailymed/drugInfo.cfm?setid=2a8aa5c0-6c92-4566-8c45-e8f4d1fc20ee",
        "snippet": "Janssen Products, LP label · effective 2025-11-17 · oral · indications and usage: BALVERSA is "
                   "indicated for the treatment of adult patients with locally advanced or metastatic urothelial "
                   "carcinoma (mUC) with susceptible FGFR3 genetic alterations whose disease has progressed on or "
                   "after at least one l…"}


def test_openfda_asks_for_the_labels_named_so_first():
    assert openfda.searches("pembrolizumab") == [
        'openfda.brand_name:"pembrolizumab" openfda.generic_name:"pembrolizumab"', '"pembrolizumab"']
    assert openfda.searches("erdafitinib FGFR3") == [
        'openfda.brand_name:"erdafitinib FGFR3" openfda.generic_name:"erdafitinib FGFR3"', '"erdafitinib FGFR3"',
        '"erdafitinib" AND "FGFR3"']
    # asked once, "pembrolizumab" gave pomalidomide's label first and keytruda's
    # not among the first ten (2026-11-28)
    keytruda = {"set_id": "9333c79b", "openfda": {"brand_name": ["KEYTRUDA"], "generic_name": ["PEMBROLIZUMAB"]}}
    pomalidomide = {"set_id": "0169dbda", "openfda": {"generic_name": ["POMALIDOMIDE"]}}
    http = QueueHttp(json_resp(200, json.dumps({"results": [keytruda]})),
                     json_resp(200, json.dumps({"results": [pomalidomide, keytruda]})))
    hits = run(openfda.search(http, "pembrolizumab", "en", None, 5))
    assert [h["title"] for h in hits] == ["KEYTRUDA (pembrolizumab)", "POMALIDOMIDE"]
    assert [params["limit"] for _, params in http.sent] == [5, 4]
    # a step that fills the hits is the last
    http = QueueHttp(json_resp(200, json.dumps({"results": [keytruda, pomalidomide]})))
    assert len(run(openfda.search(http, "pembrolizumab", "en", None, 2))) == 2 and len(http.sent) == 1


def test_openfda_takes_only_a_field_value_pair_as_its_own_syntax():
    # any colon passed the words as they were, "diabetes:" read as a field
    assert openfda.searches("Type 2 diabetes: metformin")[-1] == '"Type" AND "2" AND "diabetes" AND "metformin"'
    assert openfda.searches("COVID-19: vaccine myocarditis")[1] == '"COVID-19 vaccine myocarditis"'
    assert openfda.searches("_exists_:boxed_warning") == ["_exists_:boxed_warning"]
    assert openfda.searches("openfda.brand_name:balversa") == ["openfda.brand_name:balversa"]


def test_openfda_no_match_is_no_results_but_another_404_is_not():
    no_match = '{"error":{"code":"NOT_FOUND","message":"No matches found!"}}'
    assert run(openfda.search(QueueHttp(json_resp(404, no_match), json_resp(404, no_match)),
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


def test_ncbi_gene_asks_for_the_genes_the_query_names():
    # esearch alone answered "erdafitinib" with HIF1A and P4HA2, whose generifs
    # mention the drug (2026-11-28)
    assert ncbi_gene.term("erdafitinib FGFR3") == (
        "(erdafitinib FGFR3) AND (erdafitinib FGFR3[DIS] OR erdafitinib FGFR3[TITL] OR erdafitinib[GENE] OR "
        "FGFR3[GENE])")
    assert ncbi_gene.term(" type  2 diabetes ") == (
        "(type 2 diabetes) AND (type 2 diabetes[DIS] OR type 2 diabetes[TITL] OR type[GENE] OR diabetes[GENE])")
    # e-utilities' own syntax goes as it is
    assert ncbi_gene.term("BRCA1[sym] AND human[orgn]") == "BRCA1[sym] AND human[orgn]"
    assert ncbi_gene.term('"growth factor receptor"') == '"growth factor receptor"'
    # its words in latin script name the genes: e-utilities drops the others,
    # and searched "メトホルミン[DIS]" as the word dis (2026-11-28)
    assert ncbi_gene.term("EGFR 阻害剤") == "(EGFR 阻害剤) AND (EGFR[DIS] OR EGFR[TITL] OR EGFR[GENE])"
    http = QueueHttp()
    assert ncbi_gene.term("メトホルミン") == "" and run(ncbi_gene.search(http, "メトホルミン", "ja", None, 5)) == []
    assert http.sent == []
    # what e-utilities answered that term (2026-11-28), trimmed: a 200 that
    # lists the phrases it did not find, which is no error
    http = QueueHttp(json_resp(200, page("ncbi_gene", "esearch.json")), json_resp(200, page("ncbi_gene", "esummary.json")))
    hits = run(ncbi_gene.search(http, "erdafitinib FGFR3", "en", None, 5))
    assert [(h["title"], h["url"]) for h in hits] == [("FGFR3 (fibroblast growth factor receptor 3)",
                                                       "https://www.ncbi.nlm.nih.gov/gene/2261")]
    assert http.sent[0][1]["term"] == (
        "(erdafitinib FGFR3) AND (erdafitinib FGFR3[DIS] OR erdafitinib FGFR3[TITL] OR erdafitinib[GENE] OR "
        "FGFR3[GENE])")
    assert run(ncbi_gene.search(QueueHttp(), "  ", "en", None, 5)) == []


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


def _activity(value, target, tid, pchembl, organism: str | None = "Homo sapiens", relation="="):
    return {"standard_type": "IC50", "standard_relation": relation, "standard_value": value, "standard_units": "nM",
            "target_pref_name": target, "target_chembl_id": tid, "target_organism": organism, "pchembl_value": pchembl}


def _ligand(name, cid, value, pchembl, kind="IC50"):
    return {"molecule_chembl_id": cid, "molecule_pref_name": name, "standard_type": kind, "standard_relation": "=",
            "standard_value": value, "standard_units": "nM", "pchembl_value": pchembl}


NO_ACTIVITIES = json.dumps({"page_meta": {"total_count": 0}, "activities": []})
# what drug_indication answered a disease it holds no row of (mesh_heading "type 2 diabetes", 2026-11-29)
NO_INDICATIONS = page("chembl", "t2d_indications_mesh.json")


def test_chembl_puts_the_best_activity_on_each_named_target_on_the_first_molecule():
    http = QueueHttp(
        json_resp(200, json.dumps({"molecules": [
            {"molecule_chembl_id": "CHEMBL3545376", "pref_name": "ERDAFITINIB", "max_phase": "4.0",
             "molecule_type": "Small molecule", "first_approval": 2019,
             "molecule_properties": {"full_molformula": "C25H30N6O2", "full_mwt": "446.56"}},
            {"molecule_chembl_id": "CHEMBL3948043", "pref_name": None, "max_phase": None}]})),
        json_resp(200, json.dumps({"targets": [
            {"target_chembl_id": "CHEMBL4066", "pref_name": "Fibroblast growth factor receptor 3",
             "organism": "Mus musculus", "target_type": "SINGLE PROTEIN"},
            {"target_chembl_id": "CHEMBL2742", "pref_name": "Fibroblast growth factor receptor 3",
             "organism": "Homo sapiens", "target_type": "SINGLE PROTEIN"}]})),
        # what chembl answered for erdafitinib, best first (2026-11-28): a placeholder
        # target, and a second paper on the same target
        json_resp(200, json.dumps({"activities": [
            _activity("0.035", "Unchecked", "CHEMBL612545", "10.46", None),
            _activity("0.066000", "Fibroblast growth factor receptor 3", "CHEMBL2742", "10.18"),
            _activity("0.31", "Fibroblast growth factor receptor 3", "CHEMBL2742", "9.51"),
            _activity("10000.0", "Fibroblast growth factor receptor 3", "CHEMBL4066", None, "Mus musculus", ">")]})),
        json_resp(200, json.dumps({"mechanisms": [{"mechanism_of_action": "Fibroblast growth factor receptor inhibitor",
                                                   "molecule_chembl_id": "CHEMBL3545376",
                                                   "parent_molecule_chembl_id": "CHEMBL3545376"}]})),
        json_resp(200, json.dumps({"activities": [_ligand("FUTIBATINIB", "CHEMBL3701238", "0.9", "9.05"),
                                                  _ligand("ERDAFITINIB", "CHEMBL3545376", "3.0", "8.52")]})))
    # a query that names a molecule is asked for no disease
    hits = run(chembl.search(http, "erdafitinib FGFR3", "en", None, 5))
    # the query names the molecule: it leads, and the two kinds take turns;
    # the human protein comes first of the targets
    assert [h["url"].rsplit("/", 1)[1] for h in hits] == ["CHEMBL3545376", "CHEMBL2742", "CHEMBL3948043", "CHEMBL4066"]
    assert hits[0]["snippet"] == ("CHEMBL3545376 · Small molecule · approved · first approved 2019 · C25H30N6O2 "
                                  "446.56 Da · Fibroblast growth factor receptor inhibitor · IC50 0.066 nM on Fibroblast "
                                  "growth factor receptor 3 (pChEMBL 10.18); IC50 > 10000 nM on Fibroblast growth factor "
                                  "receptor 3 (Mus musculus)")
    assert hits[1]["snippet"] == ("CHEMBL2742 · target · single protein · Homo sapiens · best measured: Futibatinib: "
                                  "IC50 0.9 nM (pChEMBL 9.05); Erdafitinib: IC50 3 nM (pChEMBL 8.52)")
    assert hits[3]["snippet"] == "CHEMBL4066 · target · single protein · Mus musculus"
    # asked for the first molecule, on the targets the query names
    assert {k: http.sent[2][1][k] for k in ("molecule_chembl_id", "target_chembl_id__in", "limit")} == {
        "molecule_chembl_id": "CHEMBL3545376", "target_chembl_id__in": "CHEMBL2742,CHEMBL4066", "limit": 50}
    assert http.sent[3] == ("https://www.ebi.ac.uk/chembl/api/data/mechanism.json", {
        "parent_molecule_chembl_id__in": "CHEMBL3545376", "order_by": "parent_molecule_chembl_id", "limit": 1000,
        "only": "parent_molecule_chembl_id,mechanism_of_action"})
    # and for the named molecules measured on the first human protein
    assert {k: http.sent[4][1][k] for k in ("target_chembl_id", "molecule_pref_name__isnull", "order_by")} == {
        "target_chembl_id": "CHEMBL2742", "molecule_pref_name__isnull": "false", "order_by": "-pchembl_value"}


def test_chembl_names_the_best_measured_molecules_of_the_first_human_protein_target():
    # what chembl answered "EGFR" (2026-11-28), trimmed: five molecules found by
    # their synonyms, two protein-protein interactions and mouse EGFR before
    # the human protein, and zalutumumab, an antibody, without activities;
    # no disease's efo term or mesh heading holds EGFR (2026-11-29)
    http = QueueHttp(json_resp(200, page("chembl", "egfr_molecules.json")),
                     json_resp(200, page("chembl", "egfr_targets.json")), json_resp(200, NO_INDICATIONS),
                     json_resp(200, NO_INDICATIONS), json_resp(200, NO_ACTIVITIES),
                     json_resp(200, NO_ACTIVITIES), json_resp(200, page("chembl", "egfr_mechanisms.json")),
                     json_resp(200, page("chembl", "egfr_ligands.json")))
    hits = run(chembl.search(http, "EGFR", "en", None, 5))
    # no molecule is named so: the targets lead, and the two kinds take turns
    assert [h["title"] for h in hits] == [
        "Epidermal growth factor receptor", "Zalutumumab", "Epidermal growth factor receptor", "Depatuxizumab",
        "EGFR/PPP1CA", "CHEMBL4068839", "CCN2-EGFR", "Tak-186", "Protein cereblon/Epidermal growth factor receptor",
        "Mavelertinib"]
    assert hits[0] == {
        "title": "Epidermal growth factor receptor", "url": "https://www.ebi.ac.uk/chembl/explore/target/CHEMBL203",
        "snippet": "CHEMBL203 · target · single protein · Homo sapiens · best measured: Mobocertinib: IC50 0.01 nM "
                   "(pChEMBL 11.00); Neratinib: IC50 0.02 nM (pChEMBL 10.70); Osimertinib: IC50 0.02 nM (pChEMBL "
                   "10.70); Erlotinib: IC50 0.029 nM (pChEMBL 10.54); Canertinib: IC50 0.04 nM (pChEMBL 10.40)"}
    assert hits[1]["snippet"] == "CHEMBL2107861 · Antibody · phase 3 · Epidermal growth factor receptor erbB1 antagonist"
    assert [p.get(f"{field}__icontains") for _, p in http.sent[2:4] for field in ("efo_term", "mesh_heading")
            if f"{field}__icontains" in p] == ["EGFR", "EGFR"]
    assert http.sent[7][1]["target_chembl_id"] == "CHEMBL203"


def test_chembl_asks_nothing_for_a_query_without_latin_letters():
    # chembl's names are latin: "メトホルミン" found dexmethylphenidate and estetrol (2026-11-28)
    http = QueueHttp()
    assert run(chembl.search(http, "メトホルミン", "ja", None, 5)) == [] and http.sent == []


def test_chembl_says_so_when_none_of_its_activities_is_on_the_named_targets():
    # "erdafitinib FGFR" named mouse FGFR4 first, and the activities on it came back empty (2026-11-28)
    http = QueueHttp(
        json_resp(200, json.dumps({"molecules": [{"molecule_chembl_id": "CHEMBL3545376", "pref_name": "ERDAFITINIB",
                                                  "max_phase": "4.0"}]})),
        json_resp(200, json.dumps({"targets": [
            {"target_chembl_id": "CHEMBL3839", "pref_name": "Fibroblast growth factor receptor 4",
             "organism": "Mus musculus", "target_type": "SINGLE PROTEIN"},
            {"target_chembl_id": "CHEMBL2111391", "pref_name": "Fibroblast growth factor receptor",
             "organism": "Mus musculus", "target_type": "PROTEIN FAMILY"}]})),
        json_resp(200, NO_ACTIVITIES),
        json_resp(200, json.dumps({"activities": [
            _activity("0.054", "Fibroblast growth factor receptor 2", "CHEMBL4142", "10.27"),
            _activity("0.066", "Fibroblast growth factor receptor 3", "CHEMBL2742", "10.18")]})),
        json_resp(200, json.dumps({"mechanisms": []})), json_resp(200, NO_ACTIVITIES))
    hits = run(chembl.search(http, "erdafitinib FGFR", "en", None, 5))
    assert hits[0]["snippet"] == (
        "CHEMBL3545376 · approved · none measured on Fibroblast growth factor receptor 4 (Mus musculus) (+1); best: "
        "IC50 0.054 nM on Fibroblast growth factor receptor 2 (pChEMBL 10.27); IC50 0.066 nM on Fibroblast growth "
        "factor receptor 3 (pChEMBL 10.18)")
    assert http.sent[2][1]["target_chembl_id__in"] == "CHEMBL3839,CHEMBL2111391"
    assert "target_chembl_id__in" not in http.sent[3][1]
    # a query that names no protein asks once, on any target: "urothelial
    # carcinoma" named five carcinoma cell lines (2026-11-28); here no
    # indication holds it either
    cell_line = {"target_chembl_id": "CHEMBL614812", "pref_name": "Bladder carcinoma cell", "organism": "Homo sapiens",
                 "target_type": "CELL-LINE"}
    http = QueueHttp(json_resp(200, json.dumps(CHEMBL_MOLECULES)), json_resp(200, json.dumps({"targets": [cell_line]})),
                     json_resp(200, NO_INDICATIONS), json_resp(200, NO_INDICATIONS),
                     json_resp(200, json.dumps({"activities": []})), json_resp(200, json.dumps({"mechanisms": []})))
    assert run(chembl.search(http, "urothelial carcinoma", "en", None, 5))[0]["snippet"] == "CHEMBL3545376 · approved"
    assert len(http.sent) == 6 and "target_chembl_id__in" not in http.sent[4][1]


CHEMBL_MOLECULES = {"molecules": [{"molecule_chembl_id": "CHEMBL3545376", "pref_name": "ERDAFITINIB", "max_phase": "4.0"}]}
CHEMBL_TARGETS = {"targets": [{"target_chembl_id": "CHEMBL2742", "pref_name": "Fibroblast growth factor receptor 3",
                               "organism": "Homo sapiens", "target_type": "SINGLE PROTEIN"}]}


@pytest.mark.parametrize("activities", [json_resp(500, "busy"), json_resp(400, "unknown filter"),
                                        json_resp(200, "<html>maintenance</html>"),
                                        json_resp(200, json.dumps({"activity": []}))])
def test_chembl_keeps_its_molecules_and_targets_when_the_activities_fail(activities):
    # the third request only adds detail: its server error or changed answer
    # cost the hits already in hand
    http = QueueHttp(json_resp(200, json.dumps(CHEMBL_MOLECULES)), json_resp(200, json.dumps(CHEMBL_TARGETS)), activities,
                     json_resp(200, json.dumps({"mechanisms": []})), activities)
    assert run(chembl.search(http, "erdafitinib FGFR3", "en", None, 5)) == [
        {"title": "Erdafitinib", "url": "https://www.ebi.ac.uk/chembl/explore/compound/CHEMBL3545376",
         "snippet": "CHEMBL3545376 · approved"},
        {"title": "Fibroblast growth factor receptor 3", "url": "https://www.ebi.ac.uk/chembl/explore/target/CHEMBL2742",
         "snippet": "CHEMBL2742 · target · single protein · Homo sapiens"}]


def test_chembl_asks_a_salts_mechanisms_by_its_parent():
    # what chembl answered "alogliptin benzoate" (2026-11-30): the salt first,
    # its mechanism under its parent alogliptin
    salt = {"molecule_chembl_id": "CHEMBL227529", "pref_name": "ALOGLIPTIN BENZOATE", "max_phase": "4.0",
            "molecule_hierarchy": {"active_chembl_id": "CHEMBL376359", "molecule_chembl_id": "CHEMBL227529",
                                   "parent_chembl_id": "CHEMBL376359"}}
    http = QueueHttp(json_resp(200, json.dumps({"molecules": [salt]})), json_resp(200, json.dumps({"targets": []})),
                     json_resp(200, NO_ACTIVITIES), json_resp(200, json.dumps({"mechanisms": [
                         {"mechanism_of_action": "Dipeptidyl peptidase IV inhibitor",
                          "molecule_chembl_id": "CHEMBL227529", "parent_molecule_chembl_id": "CHEMBL376359"}]})))
    hits = run(chembl.search(http, "alogliptin benzoate", "en", None, 5))
    assert hits[0]["snippet"] == "CHEMBL227529 · approved · Dipeptidyl peptidase IV inhibitor"
    assert [p["parent_molecule_chembl_id__in"] for u, p in http.sent if u.endswith("mechanism.json")] == ["CHEMBL376359"]


def test_chembl_mechanisms_of_one_drug_do_not_crowd_out_the_others():
    # review 2026-12-01: a page sized to the parents over unordered rows let one drug's many
    # mechanisms fill it, and the next drug showed none
    rows = [*({"parent_molecule_chembl_id": "CHEMBL9", "mechanism_of_action": f"mechanism {i}"} for i in range(20)),
            {"parent_molecule_chembl_id": "CHEMBL1", "mechanism_of_action": "Kinase inhibitor"}]

    class Chembl:
        async def request(self, name, method, url, params=None, **kw):
            # as chembl pages: its own order unless order_by names one, cut at limit
            picked = sorted(rows, key=lambda r: r[params["order_by"]]) if "order_by" in params else rows
            return json_resp(200, json.dumps({"mechanisms": picked[:params["limit"]]}))

    found = run(chembl.mechanisms(Chembl(), "q", ["CHEMBL9", "CHEMBL1"]))
    assert found == {"CHEMBL9": ["mechanism 0", "mechanism 1", "mechanism 2"], "CHEMBL1": ["Kinase inhibitor"]}


def test_chembl_keeps_its_activities_when_the_mechanisms_fail():
    http = QueueHttp(json_resp(200, json.dumps(CHEMBL_MOLECULES)), json_resp(200, json.dumps(CHEMBL_TARGETS)),
                     json_resp(200, json.dumps({"activities": [
                         _activity("0.066", "Fibroblast growth factor receptor 3", "CHEMBL2742", "10.18")]})),
                     json_resp(503, "busy"), json_resp(503, "busy"))
    assert [h["snippet"] for h in run(chembl.search(http, "erdafitinib FGFR3", "en", None, 5))] == [
        "CHEMBL3545376 · approved · IC50 0.066 nM on Fibroblast growth factor receptor 3 (pChEMBL 10.18)",
        # the target's molecules failed too, and its hit stays
        "CHEMBL2742 · target · single protein · Homo sapiens"]


@pytest.mark.parametrize("limited", [2, 4], ids=["the activities", "the target's molecules"])
def test_chembl_rate_limit_on_a_detail_still_rests_it(limited):
    answers = [json_resp(200, json.dumps(CHEMBL_MOLECULES)), json_resp(200, json.dumps(CHEMBL_TARGETS)),
               json_resp(200, NO_ACTIVITIES), json_resp(200, json.dumps({"mechanisms": []})), json_resp(200, NO_ACTIVITIES)]
    answers[limited] = json_resp(429, "slow down")
    with pytest.raises(net.RateLimited, match="http 429"):
        run(chembl.search(QueueHttp(*answers), "erdafitinib FGFR3", "en", None, 5))


def test_chembl_lists_under_another_key_are_drift_and_its_empty_answer_is_none():
    http = QueueHttp(json_resp(200, json.dumps({"results": [{"molecule_chembl_id": "CHEMBL1"}]})),
                     json_resp(200, json.dumps({"targets": []})))
    with pytest.raises(ParseError, match="another shape than its api documents"):
        run(chembl.search(http, "x", "en", None, 5))
    # what chembl answered a query without a match (seen 2026-11-28)
    http = QueueHttp(json_resp(200, json.dumps({"molecules": [], "page_meta": {"total_count": 0}})),
                     json_resp(200, json.dumps({"page_meta": {"total_count": 0}, "targets": []})),
                     json_resp(200, NO_INDICATIONS), json_resp(200, NO_INDICATIONS))
    assert run(chembl.search(http, "x", "en", None, 5)) == []


def _t2d_answers():
    """what chembl answered "type 2 diabetes" (2026-11-29), trimmed: molecules
    and targets of no bearing on it, its indications by efo term (374, here
    fourteen) and by mesh heading (none, as mesh writes "Diabetes Mellitus,
    Type 2"), then the first five drugs' molecules and mechanisms."""
    return [json_resp(200, page("chembl", name)) for name in (
        "t2d_molecules.json", "t2d_targets.json", "t2d_indications_efo.json", "t2d_indications_mesh.json",
        "t2d_indicated_molecules.json", "t2d_indicated_mechanisms.json")]


def test_chembl_names_the_drugs_indicated_for_a_disease_the_query_names():
    # it gave botulinum toxin type A and CAMKK1 (2026-11-28)
    http = QueueHttp(*_t2d_answers())
    hits = run(chembl.search(http, "type 2 diabetes", "en", None, 5))
    assert [(h["title"], h["snippet"]) for h in hits] == [
        ("Albiglutide", "CHEMBL2107841 · Protein · for type 2 diabetes mellitus: approved · first approved 2014 · "
                        "Glucagon-like peptide 1 receptor agonist"),
        ("Dapagliflozin", "CHEMBL429910 · Small molecule · for type 2 diabetes mellitus: approved · first approved "
                          "2012 · C21H25ClO6 408.88 Da · Sodium/glucose cotransporter 2 inhibitor"),
        ("Liraglutide", "CHEMBL4084119 · Protein · for type 2 diabetes mellitus: approved · first approved 2009 · "
                        "C172H265N43O51 3751.26 Da · Glucagon-like peptide 1 receptor agonist"),
        ("Ticagrelor", "CHEMBL398435 · Small molecule · for type 2 diabetes mellitus: approved · first approved 2010 · "
                       "C23H28F2N6O4S 522.58 Da · Purinergic receptor P2Y12 negative allosteric modulator"),
        # its mechanism is on its benzoate, CHEMBL227529: asked by its own id it had none (2026-11-29)
        ("Alogliptin", "CHEMBL376359 · Small molecule · for type 2 diabetes mellitus: approved · first approved 2013 · "
                       "C18H21N5O2 339.40 Da · Dipeptidyl peptidase IV inhibitor")]
    url = "https://www.ebi.ac.uk/chembl/api/data/"
    fields = "parent_molecule_chembl_id,molecule_chembl_id,max_phase_for_ind,efo_term,mesh_heading"
    assert http.sent[2:] == [
        (url + "drug_indication.json", {"efo_term__icontains": "type 2 diabetes", "order_by": [
            "-max_phase_for_ind", "drugind_id"], "only": fields, "limit": 100}),
        (url + "drug_indication.json", {"mesh_heading__icontains": "type 2 diabetes", "order_by": [
            "-max_phase_for_ind", "drugind_id"], "only": fields, "limit": 100}),
        (url + "molecule.json", {"molecule_chembl_id__in": "CHEMBL2107841,CHEMBL429910,CHEMBL4084119,CHEMBL398435,"
                                                           "CHEMBL376359", "limit": 5, "only": chembl._MOLECULE}),
        (url + "mechanism.json", {"parent_molecule_chembl_id__in": "CHEMBL2107841,CHEMBL429910,CHEMBL4084119,"
                                                                   "CHEMBL398435,CHEMBL376359",
                                  "order_by": "parent_molecule_chembl_id", "limit": 1000,
                                  "only": "parent_molecule_chembl_id,mechanism_of_action"})]


def test_chembl_puts_the_searchs_own_hits_after_a_diseases_drugs():
    # a disease with fewer drugs than hits asked for: the search's molecules
    # and targets follow, a protein target first, without their details
    rows = json.loads(page("chembl", "t2d_indications_efo.json"))
    rows["drug_indications"] = [r for r in rows["drug_indications"] if r["parent_molecule_chembl_id"] == "CHEMBL429910"]
    answers = _t2d_answers()
    answers[2] = json_resp(200, json.dumps(rows))
    answers[4] = json_resp(200, json.dumps({"molecules": [m for m in json.loads(
        page("chembl", "t2d_indicated_molecules.json"))["molecules"] if m["molecule_chembl_id"] == "CHEMBL429910"]}))
    hits = run(chembl.search(QueueHttp(*answers), "type 2 diabetes", "en", None, 4))
    assert [h["title"] for h in hits] == ["Dapagliflozin", "Calcium/calmodulin-dependent protein kinase kinase 1",
                                          "Botulinum toxin type a", "Calcium/calmodulin-dependent protein kinase kinase 2"]
    assert hits[1]["snippet"] == "CHEMBL5256 · target · single protein · Homo sapiens"


def test_chembl_puts_the_indicated_drugs_the_molecule_search_found_first_within_their_phase():
    # "migraine": in chembl's order methysergide, valproic acid and celecoxib
    # came first, and sumatriptan and rizatriptan, the molecule search's first
    # two, past the tenth drug (2026-11-29)
    def row(parent, phase, molecule=None):
        return {"parent_molecule_chembl_id": parent, "molecule_chembl_id": molecule or parent,
                "max_phase_for_ind": phase, "efo_term": "migraine disorder"}

    rows = [row("CHEMBL1065", "4.0"), row("CHEMBL109", "4.0"), row("CHEMBL128", "4.0", "CHEMBL1200596"),
            row("CHEMBL905", "4.0"), row("CHEMBL3989", "3.0")]
    # rizatriptan benzoate's id stands for rizatriptan; a phase 3 drug the search found stays after the approved
    searched = ["CHEMBL3989", "CHEMBL1200596", "CHEMBL905", "CHEMBL99999"]
    assert list(chembl.indicated(rows, 4, searched).items()) == [
        ("CHEMBL128", ("migraine disorder", "approved")), ("CHEMBL905", ("migraine disorder", "approved")),
        ("CHEMBL1065", ("migraine disorder", "approved")), ("CHEMBL109", ("migraine disorder", "approved"))]
    assert list(chembl.indicated(rows, 5)) == ["CHEMBL1065", "CHEMBL109", "CHEMBL128", "CHEMBL905", "CHEMBL3989"]


def test_chembl_names_an_indicated_drug_by_its_id_when_its_molecule_fails():
    answers = _t2d_answers()
    answers[4] = json_resp(503, "busy")
    hits = run(chembl.search(QueueHttp(*answers), "type 2 diabetes", "en", None, 2))
    assert [(h["title"], h["snippet"]) for h in hits] == [
        ("CHEMBL2107841", "CHEMBL2107841 · for type 2 diabetes mellitus: approved · Glucagon-like peptide 1 receptor "
                          "agonist"),
        ("CHEMBL429910", "CHEMBL429910 · for type 2 diabetes mellitus: approved · Sodium/glucose cotransporter 2 "
                         "inhibitor")]


@pytest.mark.parametrize("query, terms, kept, disease", [
    ("type 2 diabetes", ["type 2 diabetes mellitus"], ["type 2 diabetes mellitus"], True),
    ("migraine", ["migraine disorder"], ["migraine disorder"], True),
    # asthma starts a word of status asthmaticus
    ("asthma", ["asthma", "Status Asthmaticus"], ["asthma", "Status Asthmaticus"], True),
    # a gene that names a disease's kind: the disease's drugs, not the gene's target, would lead
    ("HER2", ["HER2 Positive Breast Carcinoma"], ["HER2 Positive Breast Carcinoma"], False),
    # gallbladder cancer holds the letters of the query, not its words
    ("bladder cancer", ["gallbladder cancer", "urinary bladder cancer"], ["urinary bladder cancer"], True),
    ("bladder cancer", ["gallbladder cancer"], [], False),
    # a target's symbol under five letters is a whole word: MET started methemoglobinemia, ALK alkaptonuria
    # and RET retinoblastoma, whose drugs then led over the target's ligands (review 2026-11-29)
    ("MET", ["methemoglobinemia", "metastatic melanoma"], [], False),
    ("ALK", ["alkaptonuria"], [], False),
    ("RET", ["retinoblastoma"], [], False),
], ids=["t2d", "migraine", "asthma", "her2", "urinary bladder", "gallbladder", "met", "alk", "ret"])
def test_chembl_takes_a_disease_whose_term_is_the_query_near_enough(query, terms, kept, disease):
    answer = json.dumps({"drug_indications": [{"parent_molecule_chembl_id": f"CHEMBL{i}", "max_phase_for_ind": "4.0",
                                               "efo_term": term, "mesh_heading": ""} for i, term in enumerate(terms)]})
    rows = run(chembl.indications(QueueHttp(json_resp(200, answer), json_resp(200, NO_INDICATIONS)), query))
    assert ([r["efo_term"] for r in rows], chembl._names_disease(query, rows)) == (kept, disease)


def test_chembl_asks_for_no_disease_a_molecules_name_holds():
    # "insulin" named insulin human first, and chembl has "insulin resistance"
    molecules = {"molecules": [{"molecule_chembl_id": "CHEMBL1201631", "pref_name": "INSULIN HUMAN", "max_phase": "4.0"}]}
    http = QueueHttp(json_resp(200, json.dumps(molecules)), json_resp(200, json.dumps({"targets": []})),
                     json_resp(200, NO_ACTIVITIES), json_resp(200, json.dumps({"mechanisms": []})))
    assert [h["title"] for h in run(chembl.search(http, "insulin", "en", None, 5))] == ["Insulin human"]
    assert "drug_indication.json" not in " ".join(url for url, _ in http.sent)


@pytest.mark.parametrize("failure", [json_resp(500, "busy"), json_resp(200, json.dumps({"indications": []}))],
                         ids=["server error", "another shape"])
def test_chembl_keeps_its_search_when_the_indications_fail(failure):
    answers = _t2d_answers()[:2] + [failure, json_resp(200, NO_INDICATIONS), json_resp(200, NO_ACTIVITIES),
                                    json_resp(200, NO_ACTIVITIES), json_resp(200, json.dumps({"mechanisms": []})),
                                    json_resp(200, NO_ACTIVITIES)]
    hits = run(chembl.search(QueueHttp(*answers), "type 2 diabetes", "en", None, 3))
    assert [h["title"] for h in hits[:3]] == ["Calcium/calmodulin-dependent protein kinase kinase 1",
                                              "Botulinum toxin type a",
                                              "Calcium/calmodulin-dependent protein kinase kinase 2"]
    # a rate limit still rests the engine
    answers = _t2d_answers()
    answers[2] = json_resp(429, "slow down")
    with pytest.raises(net.RateLimited, match="http 429"):
        run(chembl.search(QueueHttp(*answers), "type 2 diabetes", "en", None, 3))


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



def test_pubchem_shows_the_name_a_compound_was_found_by_when_its_title_is_another():
    # "paracetamol overdose" found the record titled Acetaminophen, whose snippet showed none of the query's words:
    # the merge's weighting of records then sank it from 4th to 31st of 31 (review 2026-11-29)
    missing = json_resp(404, '{"Fault":{"Code":"PUGREST.NotFound","Message":"No CID found"}}')
    found = json_resp(200, json.dumps({"PropertyTable": {"Properties": [
        {"CID": 1983, "MolecularFormula": "C8H9NO2", "MolecularWeight": "151.16", "Title": "Acetaminophen"}]}}))
    (hit,) = run(pubchem.search(QueueHttp(missing, found), "paracetamol overdose", "en", None, 5))
    assert hit["snippet"] == "found as paracetamol · CID 1983 · C8H9NO2 · 151.16 g/mol"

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
    # pubmed maps a query to mesh terms and searches abstracts: "vacuna dengue eficacia"
    # came back as one english title and was dropped as a decoy (2026-11-28)
    ("pubmed", "vacuna dengue eficacia", "Efficacy of a tetravalent dengue vaccine in children"),
    ("openfda", "hepatotoxicity", "TYLENOL (acetaminophen)"),
    ("ema", "antineoplastic", "Keytruda"),
    ("iuphar", "balversa", "Erdafitinib"),    # trade name matched server-side
    ("opentargets", "balversa", "ERDAFITINIB"),  # associated via synonym
]


@pytest.mark.parametrize("name, query, title", _UNSHOWN_MATCHES, ids=[n for n, _, _ in _UNSHOWN_MATCHES])
def test_an_api_hit_that_matched_through_a_field_it_does_not_show_is_no_decoy(monkeypatch, name, query, title):
    async def search(http, q, lang, region, n, params=None):
        return [{"title": title, "url": f"{engines_mod.MODULES[name].HOME}record/1", "snippet": ""}]

    monkeypatch.setattr(engines_mod.MODULES[name], "search", search)
    hits, status = run(engines_mod.run(name, None, QuietBreakers(), NullCache(), config(), query, "en", "us", 5))
    assert (status.ok, status.note, [h.title for h in hits]) == (True, "", [title])


# an answer whose result list went under another key, and the answer each api
# gave a query without a match (seen 2026-11-28): the first is drift, the
# second no results. read as .get(key) or [], both were no results
_RENAMED_AND_EMPTY = [
    (clinicaltrials, {"data": [{"protocolSection": {}}]}, {"studies": []}),
    (uniprot, {"entries": [{"primaryAccession": "P22607"}]}, {"results": []}),
    (ncbi_gene, {"header": {"type": "esearch"}, "result": {"idlist": ["2261"]}},
     {"header": {"type": "esearch", "version": "0.3"}, "esearchresult": {"count": "0", "idlist": []}}),
]


@pytest.mark.parametrize("mod,renamed,empty", _RENAMED_AND_EMPTY, ids=[m.NAME for m, _, _ in _RENAMED_AND_EMPTY])
def test_a_result_list_under_another_key_is_drift_not_no_results(mod, renamed, empty):
    check_renamed_and_empty(mod, renamed, empty)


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


def _ema(name, substance, day, status="Authorised", area="", copy="", category="Human", indication=""):
    return {"category": category, "name_of_medicine": name, "active_substance": substance,
            "international_non_proprietary_name_common_name": substance.split(";")[0], "medicine_status": status,
            "therapeutic_area_mesh": area, "marketing_authorisation_date": day, "therapeutic_indication": indication,
            "generic": "Yes" if copy == "generic" else "No", "biosimilar": "Yes" if copy == "biosimilar" else "No"}


@pytest.mark.parametrize("query, records, order", [
    # in the report's order: a biosimilar before the original (2026-11-28)
    ("adalimumab", [_ema("Idacio", "adalimumab", "02/04/2019", copy="biosimilar"), _ema("Humira", "adalimumab", "08/09/2003"),
                    _ema("Hulio", "adalimumab", "17/09/2018", copy="biosimilar")], ["Humira", "Hulio", "Idacio"]),
    # the originals of each drug before the copies of one of them
    ("trastuzumab", [_ema("Ontruzant", "trastuzumab", "15/11/2017", copy="biosimilar"),
                     _ema("Enhertu", "trastuzumab deruxtecan", "18/01/2021"), _ema("Herceptin", "trastuzumab", "28/08/2000")],
     ["Herceptin", "Enhertu", "Ontruzant"]),
    # authorised before withdrawn, whatever the dates
    ("imatinib", [_ema("Imatinib Koanaa", "imatinib mesilate", "22/09/2021", "Withdrawn", copy="generic"),
                  _ema("Imatinib Accord", "imatinib", "30/06/2013", copy="generic"), _ema("Glivec", "imatinib", "07/11/2001"),
                  _ema("Ruvise", "imatinib", "", "Application withdrawn")],
     ["Glivec", "Imatinib Accord", "Imatinib Koanaa", "Ruvise"]),
    # the medicines of the substance asked for before its combinations
    ("sitagliptin", [_ema("Janumet", "sitagliptin;metformin hydrochloride", "16/07/2008"),
                     _ema("Sitagliptin SUN", "sitagliptin fumarate", "09/12/2021", copy="generic"),
                     _ema("Januvia", "sitagliptin phosphate monohydrate", "20/03/2007")],
     ["Januvia", "Sitagliptin SUN", "Janumet"]),
    # the disease as a therapeutic area, its type number included, before a mention in an indication
    ("type 2 diabetes", [_ema("Micardis", "telmisartan", "16/12/1998", area="Hypertension",
                              indication="patients with type 2 diabetes mellitus with target organ damage"),
                         _ema("Teizeild", "teplizumab", "05/06/2025", area="Diabetes Mellitus, Type 1",
                              indication="to delay type 1 diabetes"),
                         _ema("Januvia", "sitagliptin", "20/03/2007", area="Diabetes Mellitus, Type 2")],
     ["Januvia", "Micardis", "Teizeild"]),
    # a medicine for people before one for animals
    ("insulin", [_ema("ProZinc", "insulin human", "19/07/2013", category="Veterinary"),
                 _ema("Fiasp", "insulin aspart", "09/01/2017")], ["Fiasp", "ProZinc"]),
], ids=["original first", "originals before copies", "authorised first", "one substance first", "area first",
        "human first"])
def test_ema_orders_the_records_that_match_alike(query, records, order):
    assert [r["name_of_medicine"] for r in ema.match(records, query, 5)] == order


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


# thirteen records of the report of 2026-11-29, their fields trimmed to those read
EMA_REPORT = json.loads(page("ema", "report_trimmed.json"))["data"]


@pytest.mark.parametrize("query, order", [
    # yervoy is for tumours "with no sensitising EGFR mutation", stivarga after
    # "an anti-EGFR therapy", fotivda names VEGFR; in the report's order by
    # date tagrisso came fourth
    ("EGFR", ["Tagrisso", "Erbitux", "Yervoy", "Stivarga", "Fotivda"]),
    # "her" is in mabthera and in nearly every indication's "other"
    ("HER2", ["Kadcyla", "Herceptin", "MabThera"]),
    # pemazyre's indication names FGFR2, balversa's FGFR3
    ("FGFR3", ["Balversa", "Pemazyre"]),
    # a therapeutic area counts as the names do: the refused tacquell and the
    # withdrawn application oncept melanoma, named so, led
    ("melanoma", ["Yervoy", "Tacquell", "Oncept Melanoma"]),
], ids=["egfr", "her2", "fgfr3", "melanoma"])
def test_ema_ranks_a_match_by_where_it_stands_and_an_indication_by_how_much_it_is_about_the_query(query, order):
    assert [r["name_of_medicine"] for r in ema.match(EMA_REPORT, query, 5)][:len(order)] == order


def test_ema_weighs_only_the_mentions_of_a_population_the_medicine_is_for():
    # the phrasings of the report (2026-11-29): each but the last is no
    # population the medicine is for, and VEGFR is no mention of EGFR
    said = ["with no EGFR, ALK or ROS1 aberrations", "who do not have EGFR mutant NSCLC",
            "without EGFR activating mutations", "after an anti-EGFR therapy", "for EGFR-negative tumours",
            "Patients with EGFR mutant NSCLC should also have received targeted therapy", "for VEGFR-driven tumours",
            "for EGFR-expressing colorectal cancer"]
    records = [_ema(f"M{i}", "x", "01/01/2020", indication=text) for i, text in enumerate(said)]
    assert [r["name_of_medicine"] for r in ema.match(records, "EGFR", 10)] == ["M7", "M0", "M1", "M2", "M3", "M4",
                                                                                "M5", "M6"]


def test_ema_finds_a_query_of_short_words_by_its_hyphenated_whole():
    # query_tokens keeps none of "PD-L1", and the search found nothing (2026-11-29)
    keytruda = _ema("Keytruda", "pembrolizumab", "17/07/2015", indication="tumours express PD-L1 with a CPS >= 10")
    other = _ema("Other", "x", "01/01/2020", indication="the l1 vertebra")
    assert ema.match([other, keytruda], "PD-L1", 5) == [keytruda]


def test_ema_keeps_a_hyphenated_whole_next_to_other_words():
    # review 2026-12-01: the whole stood in only when query_tokens kept nothing, so "PD-L1 inhibitor"
    # searched "inhibitor" alone and any kinase inhibitor came first
    keytruda = _ema("Keytruda", "pembrolizumab", "17/07/2015",
                    indication="tumours express PD-L1; a checkpoint inhibitor")
    other = _ema("Other", "x", "01/01/2020", indication="a kinase inhibitor, inhibitor of inhibitor pathways")
    assert ema.match([other, keytruda], "PD-L1 inhibitor", 5) == [keytruda]


def test_ema_matches_a_short_acronym_as_a_whole_word():
    # "ALK" matched inside alkindi and "alkylating" (2026-11-29)
    alecensa = _ema("Alecensa", "alectinib", "16/02/2017", indication="ALK-positive advanced non-small cell lung cancer")
    alkindi = _ema("Alkindi", "hydrocortisone", "09/02/2018", indication="adrenal insufficiency")
    alkylating = _ema("Busulfex", "busulfan", "09/07/2003", indication="after an alkylating agent")
    assert ema.match([alkindi, alkylating, alecensa], "ALK", 5) == [alecensa]
    # a holder named so matches, after a medicine for ALK: eurneffy, of ALK-Abelló, led (2026-11-30)
    eurneffy = {**_ema("Eurneffy", "epinephrine", "22/08/2024", indication="emergency treatment of anaphylaxis"),
                "marketing_authorisation_developer_applicant_holder": "ALK-Abelló A/S"}
    assert ema.match([eurneffy, alecensa], "ALK", 5) == [alecensa, eurneffy]
    # a word in lower case still matches inside a name
    assert ema.match([alkindi, alecensa], "alk", 5) == [alkindi, alecensa]


def test_ema_reads_the_inn_of_a_record_that_names_no_active_substance():
    # 93 of 2,765 records left active_substance empty (2026-11-29): counted
    # as none, bavencio came before every medicine it tied with
    bavencio = {**_ema("Bavencio", "", "18/09/2017", area="Urinary Bladder Neoplasms"),
                "international_non_proprietary_name_common_name": "avelumab"}
    javlor = _ema("Javlor", "vinflunine", "21/09/2009", area="Urinary Bladder Neoplasms")
    assert [r["name_of_medicine"] for r in ema.match([bavencio, javlor], "bladder", 5)] == ["Javlor", "Bavencio"]
    assert ema.to_hit(bavencio)["snippet"] == "authorised · avelumab · Urinary Bladder Neoplasms · authorised 2017-09-18"


# -- iuphar ---------------------------------------------------------------------------------

DATA = "https://www.guidetopharmacology.org/DATA/"
FRESH = {"db": None, "at": 0.0, "retry_at": 0.0}


def guide_files():
    """the guide's three files, trimmed to a few ligands and targets (captured
    2026-11-28, release 2026.3.1)."""
    return {f: (PAGES / "iuphar" / f).read_bytes() for f in iuphar.FILES}


def guide_rows(file):
    with open(PAGES / "iuphar" / file, encoding="utf-8", newline="") as fh:
        fh.readline()
        return list(csv.DictReader(fh))


def file_answer(url, status=200, ctype="text/csv", body=None):
    """the guide's answer for one of its files: tests/pages/iuphar/ holds them."""
    body = (PAGES / "iuphar" / url.rsplit("/", 1)[1]).read_bytes() if body is None else body
    return SimpleNamespace(status_code=status, url=url, text="", content=body, headers={"content-type": ctype})


class GuideHttp:
    """net.Http as an engine has it: each request answered by `answer(url)`,
    a body past the request's max_bytes refused as net.Http refuses it, the
    data folder `data_dir`."""

    def __init__(self, data_dir, answer=file_answer):
        self.data_dir, self.answer, self.urls = data_dir, answer, []

    async def request(self, name, method, url, max_bytes=None, **kw):
        self.urls.append(url)
        resp = self.answer(url)
        if max_bytes is not None and len(resp.content) > max_bytes:
            raise net.TooLarge(f"{url} answered more than {max_bytes} bytes; not read further")
        return resp


def test_iuphar_formats_an_affinity_line():
    row = {"Affinity Units": "pIC50", "Affinity Median": "8.520000457763672", "Original Affinity Units": "IC50",
           "Original Affinity Median nm": "3.0199999809265137", "Original Affinity Relation": "="}
    assert iuphar.affinity(row) == "IC50 3.02 nM (pIC50 8.52)"
    # a relation on the nM value turns around on its negative log
    assert iuphar.affinity({**row, "Affinity Median": "7.0", "Original Affinity Median nm": "100.0",
                            "Original Affinity Relation": "<"}) == "IC50 < 100 nM (pIC50 > 7)"
    assert iuphar.affinity({"Affinity Units": "pKi", "Affinity High": "9.399999618530273",
                            "Affinity Low": "8.399999618530273", "Original Affinity Units": "Ki",
                            "Original Affinity Low nm": "3.9800000190734863",
                            "Original Affinity High nm": "0.39800000190734863",
                            "Original Affinity Relation": "="}) == "Ki 0.398–3.98 nM (pKi 8.4–9.4)"
    # a study that gave no nM value, and one without a measure
    assert iuphar.affinity({"Affinity Units": "pKi", "Affinity Low": "9.1", "Affinity High": "9.7",
                            "Original Affinity Units": ""}) == "pKi 9.1–9.7"
    assert iuphar.affinity({"Affinity Units": "-", "Original Affinity Units": "-"}) == ""
    assert [iuphar.action(t, a) for t, a in (("Inhibitor", "Inhibition"), ("Agonist", "Full agonist"),
                                              ("Allosteric modulator", "Positive"), ("Antibody", "Binding"),
                                              ("None", "None"), ("Channel blocker", "None"))] == [
        "inhibitor", "full agonist", "positive allosteric modulator", "antibody (binding)", "", "channel blocker"]
    rows = {(r["Ligand"], r["Target Gene Symbol"]): r for r in guide_rows("interactions.csv")}
    assert iuphar.line(iuphar.interaction(rows["5-hydroxytryptamine", "HTR1A"])) == (
        "HTR1A (Human): full agonist, pKi 9.1–9.7, PMID 1386736, 9760039 (+4)")
    assert iuphar.line(iuphar.interaction(rows["infigratinib", "FGFR3"])) == (
        "FGFR3 (Human, primary target): inhibitor, IC50 1 nM (pIC50 9), PMID 21936542")
    assert iuphar.line(iuphar.interaction(rows["infigratinib", "FGFR3"]), "ligand") == (
        "infigratinib (approved, Human): inhibitor, IC50 1 nM (pIC50 9), PMID 21936542")


def test_iuphar_parses_the_guides_files():
    db = iuphar.Database(guide_files())
    assert db.version == "GtoPdb Version: 2026.3.1 - published: 2026-10-12"
    assert (len(db.ligands), len(db.targets)) == (7, 9)
    # the guide writes html into its names
    assert db.ligands["9039"]["synonyms"][0] == "Balversa®"
    # a target of two families has a row for each; the first is kept
    assert db.targets["2760"]["family"] == "CD molecules"
    assert [ia.target for ia in db.of_ligand["9039"]] == ["1808", "1809", "1810", "1811", "1813"]


def _without_rows(text):
    version, header, _ = text.split("\n", 2)
    return f"{version}\n{header}\n"


@pytest.mark.parametrize("file, edit, error", [
    ("ligands.csv", lambda t: t.replace('"Synonyms"', '"Aliases"'), "ligands.csv lacks the columns Synonyms"),
    ("interactions.csv", lambda t: t.split("\n", 1)[1], "interactions.csv does not open with the guide's version"),
    ("targets_and_families.csv", _without_rows, "the guide's files hold no targets"),
    ("approved_drug_detailed_interactions.csv", lambda t: t.replace('"Clinical Use Comment"', '"Comment"'),
     "approved_drug_detailed_interactions.csv lacks the columns Clinical Use Comment"),
    ("approved_drug_detailed_interactions.csv", _without_rows, "the guide's files hold no clinical uses"),
])
def test_iuphar_files_of_another_shape_are_drift(file, edit, error):
    files = guide_files()
    files[file] = edit(files[file].decode("utf-8")).encode("utf-8")
    with pytest.raises(ParseError, match=error):
        iuphar.Database(files)


def test_iuphar_finds_a_ligand_by_its_brand_name_and_synonyms():
    db = iuphar.Database(guide_files())
    assert db.search("balversa", 5) == [{
        "title": "erdafitinib",
        "url": "https://web.archive.org/web/20260801/https://www.guidetopharmacology.org/GRAC/LigandDisplayForward"
               "?ligandId=9039",
        "snippet": "GtoPdb ligand 9039 · synthetic organic · approved · also Balversa®, JNJ 42756493 · 5 targets: "
                   "FGFR1 (Human): inhibitor, IC50 1.14 nM (pIC50 8.94); FGFR2 (Human): inhibitor, IC50 2.29 nM "
                   "(pIC50 8.64); FGFR3 (Human): inhibitor, IC50 3.02 nM (pIC50 8.52); FGFR4 (Human): inhibitor, "
                   "IC50 5.62 nM (pIC50 8.25); KDR (Human): inhibitor, IC50 36.3 nM (pIC50 7.44)"}]
    assert [h["title"] for h in db.search("JNJ-42756493", 5)] == ["erdafitinib"]
    assert [h["title"] for h in db.search("Keytruda", 5)] == ["pembrolizumab"]
    # the synonym asked for is named first. a hyphen splits no query: "MK" is
    # a synonym of mevalonate kinase
    assert db.search("MK-3475", 5) == [{
        "title": "pembrolizumab",
        "url": "https://web.archive.org/web/20260801/https://www.guidetopharmacology.org/GRAC/LigandDisplayForward"
               "?ligandId=7499",
        "snippet": "GtoPdb ligand 7499 · antibody · approved · also MK-3475, Keytruda®, lambrolizumab · 1 target: "
                   "PDCD1 (Human, primary target): antibody (binding), Kd ~ 0.1 nM (pKd ~ 10)"}]
    # the words of a longer name, within one of its names
    assert [h["title"] for h in db.search("TNF alpha", 5)] == ["tumour necrosis factor shed form (Human)"]
    # a query that is a name as a whole: what its parts name ("MK") is left out
    assert [h["title"] for h in db.search("MK 3475", 5)] == ["pembrolizumab"]
    assert [h["title"] for h in db.search("MK-3475 PDCD1", 5)] == ["pembrolizumab", "programmed cell death 1 (CD279)"]


def _with_rows(files, file, rows):
    """`files` with `rows` ({column: value}) added to `file` of the guide."""
    text = files[file].decode("utf-8")
    columns = next(csv.reader([text.split("\n")[1]]))
    out = io.StringIO()
    csv.DictWriter(out, columns, quoting=csv.QUOTE_ALL, lineterminator="\n").writerows(rows)
    return {**files, file: (text.rstrip("\n") + "\n" + out.getvalue()).encode("utf-8")}


def test_iuphar_takes_the_approved_ligands_whose_name_ends_with_a_one_word_query():
    # no ligand is named "statin", so it held 1 of 5 (2026-11-28)
    names = {"2955": ("simvastatin", "true"), "2949": ("atorvastatin", "true"), "2739": ("lovastatin", "true"),
             "5180": ("cilastatin", "true"), "4251": ("nystatin", "true"), "9999": ("examplestatin", "")}
    files = _with_rows(guide_files(), "ligands.csv", [
        {"Ligand ID": lid, "Name": name, "Type": "Synthetic organic", "Approved": approved}
        for lid, (name, approved) in names.items()])
    acting = [(lid, "639", "HMGCR") for lid in ("2955", "2949", "2739", "9999")] + [("5180", "1234", "DPEP1")]
    files = _with_rows(files, "interactions.csv", [
        {"Target": gene, "Target ID": tid, "Target Gene Symbol": gene, "Target Species": "Human", "Ligand ID": lid,
         "Ligand": names[lid][0], "Approved": names[lid][1], "Type": "Inhibitor", "Action": "Inhibition"}
        for lid, tid, gene in acting])
    db = iuphar.Database(files)
    # those acting on the target most of them share first, the unapproved one left out
    assert [h["title"] for h in db.search("statin", 10)] == ["lovastatin", "simvastatin", "atorvastatin", "cilastatin",
                                                             "nystatin"]
    # a ligand's name as a whole is no end of others' names
    assert [h["title"] for h in db.search("lovastatin", 10)] == ["lovastatin"]
    # nor a word shorter than SUFFIX_MIN
    assert db.search("atin", 10) == []


def test_iuphar_matches_every_word_within_one_name():
    # pooled over its names, CELSR2's words held "growth factor receptor 3" (seen 2026-11-28)
    targets = {"179": ["CELSR2", "multiple epidermal growth factor-like domains 3",
                       "adhesion G protein-coupled receptor C2"],
               "1810": ["fibroblast growth factor receptor 3", "FGFR3"]}
    index = iuphar._index(targets, lambda names: names)
    assert iuphar.matches(index, targets.get, "growth factor receptor 3") == {"1810": (1, -0.8)}
    assert iuphar.matches(index, targets.get, "fgfr3") == {"1810": (0, 0.0)}


def test_iuphar_finds_a_target_and_the_ligands_acting_on_it():
    db = iuphar.Database(guide_files())
    assert db.search("FGFR3", 5) == [{
        "title": "fibroblast growth factor receptor 3",
        "url": "https://web.archive.org/web/20260801/https://www.guidetopharmacology.org/GRAC/ObjectDisplayForward"
               "?objectId=1810",
        "snippet": "GtoPdb target 1810 · catalytic receptor · Type V RTKs: FGF (fibroblast growth factor) receptor "
                   "family · gene FGFR3 · UniProt P22607 · 4 ligands: futibatinib (approved, Human): inhibitor, "
                   "IC50 0.5 nM (pIC50 9.3); infigratinib (approved, Human): inhibitor, IC50 1 nM (pIC50 9), PMID "
                   "21936542; erdafitinib (approved, Human): inhibitor, IC50 3.02 nM (pIC50 8.52); pemigatinib "
                   "(approved, Human): inhibitor, IC50 < 100 nM (pIC50 > 7)"}]
    # a synonym of FGFR3, then a drug whose clinical use names it
    assert [h["title"] for h in db.search("achondroplasia", 5)] == ["fibroblast growth factor receptor 3", "infigratinib"]
    # a ligand and a target in one query: the ligand first, and each names the other first
    ligand, target = db.search("erdafitinib FGFR3", 5)
    assert ligand["snippet"].split(" · 5 targets: ")[1].startswith("FGFR3 (Human): inhibitor, IC50 3.02 nM")
    assert target["snippet"].split(" · 4 ligands: ")[1].startswith("erdafitinib (approved, Human): inhibitor")


def test_iuphar_finds_the_approved_drugs_whose_clinical_use_names_a_disease():
    db = iuphar.Database(guide_files())
    # a sentence that states an approval or a use first, then the sentence that comes first in the use
    assert db.search("cholangiocarcinoma", 5)[0] == {
        "title": "futibatinib",
        "url": "https://web.archive.org/web/20260801/https://www.guidetopharmacology.org/GRAC/LigandDisplayForward"
               "?ligandId=9786",
        "snippet": "GtoPdb ligand 9786 · synthetic organic · approved · also Lytgobi®, FGFR-IN-1, TAS 120 · use: EMA "
                   "orpahn designation was issued in April 2019, which authorised futibatinib as a treatment for "
                   "cholangiocarcinoma (biliary tract cancer). · 4 targets: FGFR3 (Human): inhibitor, IC50 0.5 nM "
                   "(pIC50 9.3); FGFR2 (Human): inhibitor, IC50 1.1 nM (pIC50 8.96); FGFR4 (Human): inhibitor, IC50 "
                   "3.4 nM (pIC50 8.47); FGFR1 (Human): inhibitor, IC50 3.6 nM (pIC50 8.44)"}
    assert [h["title"] for h in db.search("cholangiocarcinoma", 5)] == ["futibatinib", "pemigatinib", "infigratinib"]
    # infigratinib was only investigated for it, erdafitinib and pembrolizumab approved for it;
    # a long sentence is cut between words
    hits = db.search("urothelial carcinoma", 5)
    assert [h["title"] for h in hits] == ["erdafitinib", "pembrolizumab", "infigratinib"]
    assert hits[0]["snippet"].split(" · use: ")[1].split(" · ")[0] == (
        "Erdafitinib was granted FDA approval in April 2019, as a treatment for patients with locally "
        "advanced/metastatic bladder cancer (urothelial carcinoma) that carries FGFR2/3 genetic alterations, and "
        "that has progressed…")
    # british and american spelling alike, a plural as its singular; a word
    # far into its sentence is quoted from a little before it
    hits = db.search("tumors", 5)
    assert [h["title"] for h in hits] == ["pemigatinib", "pembrolizumab", "infigratinib", "futibatinib"]
    assert hits[1]["snippet"].split(" · use: ")[1].split(" · ")[0] == (
        "…instability-high (MSI-H) or mismatch repair deficient (dMMR) solid tumors (notably in any tissue) that "
        "have progressed following prior treatment and who have no satisfactory alternative treatment options, or "
        "with MSI-H…")
    # a word in more than COMMON_SHARE of the uses ("treatment" and "of", in
    # these five) need not be in the sentence
    assert [h["title"] for h in db.search("treatment of melanoma", 5)] == ["pembrolizumab"]


def test_iuphar_reads_a_clinical_use_as_plain_text():
    ligands = {"9039": {"name": "erdafitinib"}}
    assert iuphar._use_text('Combined with <Ligand id=9039/> in Balversa&reg; <Reference id=37607/>, see <a href='
                            '"https://example.com/">here</a>.<br>A viral load of <100,000 copies/mL<sub>2</sub>.'
                            '<Ligand id=1/>', ligands) == (
        "Combined with erdafitinib in Balversa®, see here. A viral load of <100,000 copies/mL2.")


ALL_FILES = [DATA + "ligands.csv", DATA + "targets_and_families.csv", DATA + "interactions.csv",
             DATA + "approved_drug_detailed_interactions.csv"]


def _age(folder, seconds):
    """make the stored files `seconds` older."""
    for f in iuphar.FILES:
        st = (folder / f).stat()
        os.utime(folder / f, (st.st_atime - seconds, st.st_mtime - seconds))


def test_iuphar_downloads_its_files_once(monkeypatch, tmp_path):
    monkeypatch.setattr(iuphar, "_state", dict(FRESH))
    http = GuideHttp(tmp_path)
    assert [h["title"] for h in run(iuphar.search(http, "balversa", "en", None, 5))] == ["erdafitinib"]
    assert [h["title"] for h in run(iuphar.search(http, "FGFR3", "en", None, 5))] == [
        "fibroblast growth factor receptor 3"]
    assert http.urls == ALL_FILES
    # kept in the data folder as downloaded
    assert {f: (tmp_path / "iuphar" / f).read_bytes() for f in iuphar.FILES} == guide_files()
    # and again once they are older than REFRESH_S
    iuphar._state["at"] -= iuphar.REFRESH_S + 60
    _age(tmp_path / "iuphar", iuphar.REFRESH_S + 60)
    assert [h["title"] for h in run(iuphar.search(http, "keytruda", "en", None, 5))] == ["pembrolizumab"]
    assert len(http.urls) == 8


def test_iuphar_reads_the_files_another_process_stored(monkeypatch, tmp_path):
    monkeypatch.setattr(iuphar, "_state", dict(FRESH))
    run(iuphar.search(GuideHttp(tmp_path), "balversa", "en", None, 5))
    # a process that starts afresh: nothing in memory, the files in the data folder
    monkeypatch.setattr(iuphar, "_state", dict(FRESH))
    http = GuideHttp(tmp_path, answer=lambda url: pytest.fail(f"downloaded {url} again"))
    assert [h["title"] for h in run(iuphar.search(http, "keytruda", "en", None, 5))] == ["pembrolizumab"]
    assert http.urls == []
    # a stored copy past REFRESH_S is downloaded anew
    monkeypatch.setattr(iuphar, "_state", dict(FRESH))
    _age(tmp_path / "iuphar", iuphar.REFRESH_S + 60)
    http = GuideHttp(tmp_path)
    run(iuphar.search(http, "keytruda", "en", None, 5))
    assert http.urls == ALL_FILES


def test_a_second_iuphar_process_reads_the_stored_files_without_a_download(monkeypatch, tmp_path):
    monkeypatch.setattr(iuphar, "_state", dict(FRESH))
    run(iuphar.search(GuideHttp(tmp_path), "balversa", "en", None, 5))
    code = ("import asyncio, sys; from types import SimpleNamespace; from weltsuche.engines import iuphar\n"
            "async def refuse(*a, **kw): raise AssertionError('downloaded')\n"
            "http = SimpleNamespace(data_dir=sys.argv[1], request=refuse)\n"
            "print([h['title'] for h in asyncio.run(iuphar.search(http, 'keytruda', 'en', None, 5))])")
    done = subprocess.run([sys.executable, "-c", code, str(tmp_path)], capture_output=True, text=True, timeout=120,
                          cwd=Path(__file__).resolve().parent.parent, check=False)
    assert (done.returncode, done.stdout.strip()) == (0, "['pembrolizumab']"), done.stderr[-2000:]


@pytest.mark.parametrize("damage", [
    lambda folder: (folder / "interactions.csv").unlink(),
    lambda folder: (folder / "ligands.csv").write_bytes(b"x" * 50_001),
    lambda folder: (folder / "ligands.csv").write_bytes(b"not the guide's file"),
], ids=["missing", "too big", "not its csv"])
def test_iuphar_downloads_anew_over_a_stored_copy_that_is_not_whole(monkeypatch, tmp_path, damage):
    monkeypatch.setattr(iuphar, "_state", dict(FRESH))
    run(iuphar.search(GuideHttp(tmp_path), "balversa", "en", None, 5))
    damage(tmp_path / "iuphar")
    monkeypatch.setattr(iuphar, "_state", dict(FRESH))
    monkeypatch.setattr(iuphar, "FILE_MAX_BYTES", 50_000)
    http = GuideHttp(tmp_path)
    assert [h["title"] for h in run(iuphar.search(http, "keytruda", "en", None, 5))] == ["pembrolizumab"]
    assert http.urls == ALL_FILES


def test_iuphar_files_of_two_releases_are_drift():
    files = guide_files()
    files["interactions.csv"] = files["interactions.csv"].replace(b"2026.3.1", b"2026.4", 1)
    with pytest.raises(ParseError, match="the guide's files are of different releases"):
        iuphar.Database(files)


def busy(url):
    return file_answer(url, 503, "text/html", b"")


def test_iuphar_answers_from_a_stored_copy_while_a_refresh_fails(monkeypatch, tmp_path):
    monkeypatch.setattr(iuphar, "_state", dict(FRESH))
    run(iuphar.search(GuideHttp(tmp_path), "balversa", "en", None, 5))
    _age(tmp_path / "iuphar", iuphar.REFRESH_S + 60)
    # a process that starts with a copy past REFRESH_S, while the guide is down
    monkeypatch.setattr(iuphar, "_state", dict(FRESH))
    http = GuideHttp(tmp_path, busy)
    assert [h["title"] for h in run(iuphar.search(http, "keytruda", "en", None, 5))] == ["pembrolizumab"]
    assert http.urls == [DATA + "ligands.csv"] and iuphar._state["retry_at"] > time.time()


def test_iuphar_answers_from_its_copy_while_a_refresh_fails(monkeypatch, tmp_path):
    held = iuphar.Database(guide_files())
    monkeypatch.setattr(iuphar, "_state", {**FRESH, "db": held, "at": time.time() - iuphar.REFRESH_S - 60})
    http = GuideHttp(tmp_path, busy)
    assert [h["title"] for h in run(iuphar.search(http, "balversa", "en", None, 5))] == ["erdafitinib"]
    assert http.urls == [DATA + "ligands.csv"]
    # tried again after RETRY_S, not on each search
    run(iuphar.search(http, "keytruda", "en", None, 5))
    assert len(http.urls) == 1
    iuphar._state["retry_at"] -= iuphar.RETRY_S
    run(iuphar.search(http, "keytruda", "en", None, 5))
    assert len(http.urls) == 2
    # a copy past STALE_MAX_S does not answer, and neither does none
    iuphar._state.update(at=time.time() - iuphar.STALE_MAX_S - 60, retry_at=0.0)
    with pytest.raises(net.Unavailable, match="http 503"):
        run(iuphar.search(http, "balversa", "en", None, 5))
    monkeypatch.setattr(iuphar, "_state", dict(FRESH))
    with pytest.raises(net.Unavailable, match="http 503"):
        run(iuphar.search(http, "balversa", "en", None, 5))


@pytest.mark.parametrize("answer, error, match", [
    (lambda url: file_answer("https://www.guidetopharmacology.org/login.jsp", ctype="text/html;charset=utf-8",
                             body=b"<html>Login to GtoPdb</html>"),
     NeedsLogin, "the guide's ligands.csv now redirects to its login page"),
    (lambda url: file_answer(url, body=b"x" * 2001), ParseError,
     r"ligands.csv has more than FILE_MAX_BYTES \(2000\) bytes"),
], ids=["login", "too big"])
def test_iuphar_keeps_no_answer_that_is_not_its_file(monkeypatch, tmp_path, answer, error, match):
    monkeypatch.setattr(iuphar, "_state", dict(FRESH))
    monkeypatch.setattr(iuphar, "FILE_MAX_BYTES", 2000)
    with pytest.raises(error, match=match):
        run(iuphar.search(GuideHttp(tmp_path, answer), "balversa", "en", None, 5))
    assert iuphar._state["db"] is None and not (tmp_path / "iuphar").exists()


# -- opentargets ---------------------------------------------------------------------------

class PostHttp:
    """answers each request with the next of `answers`, recording each url
    and json body."""

    def __init__(self, *answers):
        self.answers, self.sent = list(answers), []

    async def request(self, name, method, url, **kw):
        self.sent.append((url, kw.get("json_body")))
        return self.answers.pop(0)


# hits as the platform answered "erdafitinib" and "urothelial carcinoma" (2026-11-28), trimmed
OT_HITS = {"data": {"search": {"hits": [
    {"id": "CHEMBL3545376", "entity": "drug", "name": "ERDAFITINIB", "category": ["Small molecule"],
     "description": "Small molecule drug with a maximum clinical stage of Approval (across all indications), with 4 "
                    "approved and 14 investigational indications."},
    {"id": "ENSG00000160867", "entity": "target", "name": "FGFR4", "category": ["protein_coding"],
     "description": "fibroblast growth factor receptor 4"},
    {"id": "MONDO_0040679", "entity": "disease", "name": "urothelial carcinoma",
     "category": ["cancer or benign tumor", "urinary system disorder"],
     "description": "A malignant neoplasm derived from the transitional epithelium of the urinary tract."},
    {"id": "ENSG00000068078", "entity": "target", "name": "FGFR3", "category": ["protein_coding"],
     "description": "fibroblast growth factor receptor 3"}]}}}
OT_DETAILS = {"data": {
    "drug": {"mechanismsOfAction": {"rows": [{"mechanismOfAction": "Fibroblast growth factor receptor inhibitor"}]}},
    "target": {"associatedDiseases": {"count": 595, "rows": [{"disease": {"name": "cancer"}, "score": 0.7301},
                                                             {"disease": {"name": "rhabdomyosarcoma"}, "score": 0.6}]}},
    "disease": {"associatedTargets": {"count": 5334, "rows": [
        {"target": {"approvedSymbol": "FGFR3"}, "score": 0.69036},
        {"target": {"approvedSymbol": "CD274"}, "score": 0.6529}]}}}}


def test_opentargets_names_the_description_and_the_associations_of_the_first_hits():
    http = PostHttp(json_resp(200, json.dumps(OT_HITS)), json_resp(200, json.dumps(OT_DETAILS)))
    hits = run(opentargets.search(http, "erdafitinib", "en", None, 5))
    assert [h["snippet"] for h in hits] == [
        "drug · Small molecule · Small molecule drug with a maximum clinical stage of Approval (across all "
        "indications), with 4 approved and 14 investigational indications. · Fibroblast growth factor receptor "
        "inhibitor",
        "target · protein coding · fibroblast growth factor receptor 4 · associated diseases (595): cancer 0.73, "
        "rhabdomyosarcoma 0.60",
        "disease · cancer or benign tumor, urinary system disorder · A malignant neoplasm derived from the "
        "transitional epithelium of the urinary tract. · associated targets (5,334): FGFR3 0.69, CD274 0.65",
        # only the first target of the answer gets its associations
        "target · protein coding · fibroblast growth factor receptor 3"]
    assert hits[2]["url"] == "https://platform.opentargets.org/disease/MONDO_0040679"
    # the first hit of each kind, asked for in one request, its ids as variables
    url, body = http.sent[1]
    assert (url, body["variables"]) == (opentargets.API, {"drug": "CHEMBL3545376", "target": "ENSG00000160867",
                                                          "disease": "MONDO_0040679"})
    assert body["query"].startswith("query Details($drug: String!, $target: String!, $disease: String!) {")


def test_opentargets_names_no_highlights():
    # the highlights repeated the name in <em> tags or quoted another entity (2026-11-28)
    assert opentargets._to_hit({"id": "MONDO_0005221", "entity": "disease", "name": "renal pelvis urothelial carcinoma",
                                "highlights": ["renal pelvis <em>urothelial</em> <em>carcinoma</em>",
                                               "NUT midline <em>carcinoma</em> family member 1"],
                                "description": None}) == {
        "title": "renal pelvis urothelial carcinoma", "url": "https://platform.opentargets.org/disease/MONDO_0005221",
        "snippet": "disease"}


@pytest.mark.parametrize("answer", [json_resp(500, "busy"), json_resp(200, json.dumps({"errors": [{"message": "x"}]}))])
def test_opentargets_keeps_its_hits_when_the_associations_fail(answer):
    http = PostHttp(json_resp(200, json.dumps(OT_HITS)), answer)
    hits = run(opentargets.search(http, "erdafitinib", "en", None, 5))
    assert [h["title"] for h in hits] == ["ERDAFITINIB", "FGFR4", "urothelial carcinoma", "FGFR3"]
    assert hits[1]["snippet"] == "target · protein coding · fibroblast growth factor receptor 4"


def test_opentargets_empty_hits_list_is_no_results():
    http = PostHttp(json_resp(200, json.dumps({"data": {"search": {"hits": []}}})))
    assert run(opentargets.search(http, "xqzwvplork", "en", None, 5)) == []
    assert len(http.sent) == 1


def test_opentargets_refused_query_is_drift_not_no_results():
    # graphql answers a field its schema dropped at http 200, with errors and no data
    http = PostHttp(json_resp(200, json.dumps({"errors": [{"message": "Cannot query field 'highlights' on type "
                                                                       "'SearchResult'."}]})))
    with pytest.raises(ParseError, match="Cannot query field 'highlights'"):
        run(opentargets.search(http, "FGFR3", "en", None, 5))


def test_uniprot_puts_human_entries_first():
    # "FGFR3" gave the zebrafish entry before the human one (2026-11-28)
    def entry(acc, organism):
        return {"primaryAccession": acc, "organism": {"scientificName": organism}}

    answer = {"results": [entry("Q9I8X3", "Danio rerio"), entry("P22607", "Homo sapiens"),
                          entry("O42127", "Xenopus laevis"), entry("Q61851", "Mus musculus")]}
    hits = run(uniprot.search(QueueHttp(json_resp(200, json.dumps(answer))), "FGFR3", "en", None, 5))
    assert [h["title"] for h in hits] == ["P22607", "Q9I8X3", "O42127", "Q61851"]
    # a query that names its organism keeps uniprot's order
    hits = run(uniprot.search(QueueHttp(json_resp(200, json.dumps(answer))), "FGFR3 organism_id:7955", "en", None, 5))
    assert [h["title"] for h in hits] == ["Q9I8X3", "P22607", "O42127", "Q61851"]


def test_clinicaltrials_asks_for_the_most_relevant_studies_first():
    # unsorted, "pembrolizumab" gave an aml study and a liver cancer study of
    # another antibody first (2026-11-28)
    http = QueueHttp(json_resp(200, json.dumps({"studies": []})))
    run(clinicaltrials.search(http, "pembrolizumab", "en", None, 5))
    assert http.sent[0][1] == {"query.term": "pembrolizumab", "pageSize": 5, "fields": clinicaltrials._FIELDS,
                               "sort": "@relevance"}


# -- dgidb, clinpgx, faers ------------------------------------------------------------------

def test_dgidb_names_genes_of_a_drug_and_drugs_of_a_gene_approved_first():
    # what dgidb answered the engine's query for "erdafitinib FGFR3" (2026-11-28), trimmed
    http = PostHttp(json_resp(200, page("dgidb", "search.json")))
    assert run(dgidb.search(http, "erdafitinib FGFR3", "en", None, 5)) == [
        {"title": "Erdafitinib", "url": "https://dgidb.org/drugs/rxcui:2123125",
         "snippet": "drug · approved · 7 genes: FGFR3 (inhibitor; 8 sources, 3 papers); FGFR1 (inhibitor; 7 sources, "
                    "3 papers); FGFR2 (inhibitor; 6 sources, 3 papers); FGFR4 (inhibitor; 3 sources); CYP2C9 (2 "
                    "sources); COL3A1 (1 source)"},
        {"title": "FGFR3", "url": "https://dgidb.org/genes/hgnc:3690",
         "snippet": "gene · fibroblast growth factor receptor 3 · 7 drugs, approved first: Infigratinib (approved): "
                    "inhibitor; 10 sources, 3 papers; Erdafitinib (approved): inhibitor; 8 sources, 3 papers; "
                    "Nintedanib esylate (approved): inhibitor; 7 sources, 2 papers; Ponatinib (approved): inhibitor; "
                    "5 sources, 3 papers; Dovitinib: inhibitor; 11 sources, 3 papers; Fexagratinib: inhibitor; 5 "
                    "sources, 3 papers"}]
    # one request for the whole query and each of its words
    assert http.sent[0][1]["variables"] == {"names": ["erdafitinib FGFR3", "erdafitinib", "FGFR3"]}


def test_dgidb_refused_query_is_drift_and_no_match_is_no_results():
    http = PostHttp(json_resp(200, json.dumps({"errors": [{"message": "Field 'drugs' doesn't exist"}]})))
    with pytest.raises(ParseError, match="Field 'drugs' doesn't exist"):
        run(dgidb.search(http, "erdafitinib", "en", None, 5))
    # what dgidb answered "urothelial carcinoma" (2026-11-28)
    http = PostHttp(json_resp(200, json.dumps({"data": {"drugs": {"nodes": []}, "genes": {"nodes": []}}})))
    assert run(dgidb.search(http, "urothelial carcinoma", "en", None, 5)) == []


CLINPGX_NONE = json.dumps({"status": "fail", "data": {"errors": [{"message": "No results matching criteria."}]}})


def test_clinpgx_names_guidelines_then_labels_then_clinical_annotations_by_level():
    http = QueueHttp(*[json_resp(200, page("clinpgx", f"{name}.json"))
                       for name in ("chemical", "guidelines", "labels", "summaries")])
    hits = run(clinpgx.search(http, "codeine", "en", None, 10))
    assert [h["url"].removeprefix("https://www.clinpgx.org/") for h in hits] == [
        "guidelineAnnotation/PA166104996", "guidelineAnnotation/PA166104970", "labelAnnotation/PA166184126",
        "labelAnnotation/PA166160226", "summaryAnnotation/1183616718", "summaryAnnotation/1451288200",
        "summaryAnnotation/1446903007"]
    assert hits[0]["snippet"] == (
        "CPIC guideline · CYP2D6 · dosing recommendation · In the CPIC Dosing Guideline, alternate non-tramadol "
        "analgesics are recommended for CYP2D6 ultrarapid and poor metabolizers. A label recommended age- or "
        "weight-specific dose of codeine is warranted for CYP2D6 normal and intermediate metabolizers.")
    assert hits[2]["snippet"].startswith("Swissmedic drug label · Actionable PGx · CYP2D6 · The Swiss drug label")
    assert hits[6] == {
        "title": "rs7439366 (UGT2B7); codeine (level 3 Dosage)",
        "url": "https://www.clinpgx.org/summaryAnnotation/1446903007",
        "snippet": "clinical annotation, level 3 · Dosage · UGT2B7 · Patients with the CC genotype may require an "
                   "increased dose of codeine as compared to patients with the TT genotype. Other genetic and "
                   "clinical factors may also influence dose of codeine.; No information is available for the CT "
                   "genotype."}
    assert [params for _, params in http.sent[1:]] == [
        {"relatedChemicals.accessionId": "PA449088", "view": "base"}] * 3
    assert [url.rsplit("/", 1)[1] for url, _ in http.sent] == ["chemical", "guidelineAnnotation", "label",
                                                               "summaryAnnotation"]


def test_clinpgx_looks_a_query_up_as_a_gene_when_no_drug_has_its_name():
    http = QueueHttp(json_resp(404, CLINPGX_NONE),
                     json_resp(200, json.dumps({"data": [{"objCls": "Gene", "id": "PA28129", "symbol": "FGFR3"}],
                                                "status": "success"})),
                     json_resp(404, CLINPGX_NONE), json_resp(200, page("clinpgx", "labels.json")),
                     json_resp(404, CLINPGX_NONE))
    assert len(run(clinpgx.search(http, "fgfr3", "en", None, 10))) == 2
    assert http.sent[1] == ("https://api.clinpgx.org/v1/data/gene", {"symbol": "FGFR3", "view": "base"})
    assert [params for _, params in http.sent[2:]] == [
        {"relatedGenes.accessionId": "PA28129", "view": "base"}, {"relatedGenes.symbol": "FGFR3", "view": "base"},
        {"location.genes.symbol": "FGFR3", "view": "base"}]
    # a word that is no gene symbol is not asked as one: "urothelial carcinoma" asks three drug names
    http = QueueHttp(*[json_resp(404, CLINPGX_NONE)] * 3)
    assert run(clinpgx.search(http, "urothelial carcinoma", "en", None, 10)) == []
    assert [params["name"] for _, params in http.sent] == ["urothelial carcinoma", "urothelial", "carcinoma"]


def test_faers_counts_the_reports_and_their_reactions():
    http = QueueHttp(json_resp(200, page("faers", "reactions.json")), json_resp(200, page("faers", "serious.json")))
    assert run(faers.search(http, "erdafitinib", "en", None, 5)) == [{
        "title": "Erdafitinib: adverse event reports (FAERS)",
        "url": "https://api.fda.gov/drug/event.json?search=patient.drug.openfda.generic_name%3A%22erdafitinib%22+"
               "patient.drug.openfda.brand_name%3A%22erdafitinib%22&count=patient.reaction.reactionmeddrapt.exact",
        "snippet": "1,247 reports name it, 919 serious (74%) · top reactions: death 272, off label use 104, diarrhoea "
                   "100, stomatitis 82, onycholysis 58, fatigue 53, hyperphosphataemia 53, nail disorder 53, dry "
                   "mouth 46, nail discolouration 45 · openfda data of 2026-10-28 · unverified reports, no proof of "
                   "cause"}]
    # spaced and rested with openfda: one allowance of 1,000 requests a day
    assert http.buckets == ["openfda", "openfda"]


def test_faers_tries_the_words_when_the_query_names_no_drug():
    no_match = json_resp(404, '{"error":{"code":"NOT_FOUND","message":"No matches found!"}}')
    http = QueueHttp(no_match, json_resp(200, page("faers", "reactions.json")),
                     json_resp(200, page("faers", "serious.json")), no_match)
    (hit,) = run(faers.search(http, "erdafitinib FGFR3", "en", None, 5))
    assert hit["title"] == "Erdafitinib: adverse event reports (FAERS)"
    assert [params["search"].split('"')[1] for _, params in http.sent] == [
        "erdafitinib FGFR3", "erdafitinib", "erdafitinib", "FGFR3"]
    # any other answer than "no matches" is judged as such
    with pytest.raises(net.Rejected, match="http 400"):
        run(faers.search(QueueHttp(json_resp(400, '{"error":{"code":"BAD_REQUEST"}}')), "xqzvw", "en", None, 5))


# -- rxnorm, rxclass ------------------------------------------------------------------------

def rxnav(engine, *names):
    """the answers rxnav gave (2026-11-28), trimmed (tests/pages/<engine>/)."""
    return QueueHttp(*[json_resp(200, page(engine, name)) for name in names])


def test_rxnorm_names_the_drug_a_misspelt_or_foreign_name_stands_for():
    http = rxnav("rxnorm", "approximate_acetominophen.json", "related_161.json")
    assert run(rxnorm.search(http, "acetominophen", "en", None, 5)) == [{
        "title": "acetaminophen", "url": "https://mor.nlm.nih.gov/RxNav/search?searchBy=RXCUI&searchTerm=161",
        # the oldest concepts first: tylenol among the first brands, not the 73rd
        "snippet": "RxNorm 161 · ingredient · brands: Percocet, Fioricet, Panadol, Tylenol, Anacin AF, Bupap (+2) · in "
                   "combinations: acetaminophen / caffeine, acetaminophen / dihydrocodeine, acetaminophen / "
                   "brompheniramine / phenylpropanolamine, acetaminophen / butalbital / caffeine, acetaminophen / "
                   "caffeine / pyrilamine, acetaminophen / dichloralphenazone / isometheptene (+2) · forms: Chewable "
                   "Tablet, Disintegrating Oral Tablet, Extended Release Oral Tablet, Oral Capsule, Injection, Oral Film"}]
    assert http.sent == [("https://rxnav.nlm.nih.gov/REST/approximateTerm.json", {"term": "acetominophen", "maxEntries": 20}),
                         ("https://rxnav.nlm.nih.gov/REST/rxcui/161/related.json", {"tty": "IN MIN BN DF"})]
    # drugbank's german name of aspirin: the hit is named as rxnorm names it, and says what matched
    (hit,) = run(rxnorm.search(rxnav("rxnorm", "approximate_acetylsalicylsaeure.json", "related_1191.json"),
                               "Acetylsalicylsäure", "de", None, 5))
    assert (hit["title"], hit["snippet"].split(" · brands: ")[0]) == (
        "aspirin", "RxNorm 1191 · ingredient · matched Acetylsalicylsäure (drugbank)")
    # a brand names its ingredients
    (hit,) = run(rxnorm.search(rxnav("rxnorm", "approximate_lipitor.json", "related_153165.json"), "Lipitor", "en", None, 5))
    assert (hit["title"], hit["snippet"]) == ("Lipitor", "RxNorm 153165 · brand name · ingredients: atorvastatin · "
                                                         "forms: Oral Tablet")


def test_rxnorm_takes_only_a_best_match_close_to_the_query():
    # "migraine": its best matches withhold their names, and the brand Migratine ranked tenth
    http = rxnav("rxnorm", "approximate_migraine.json")
    assert run(rxnorm.search(http, "migraine", "en", None, 5)) == [] and len(http.sent) == 1
    assert [rxnorm.close(q, name) for q, name in (
        ("acetominophen", "acetaminophen"), ("ibuprofin", "Ibuprofen"), ("statin", "Bio-Statin"),
        ("metformin", "metformin Pill"), ("zocor 10 mg", "simvastatin 10 MG [Zocor]"),
        ("zocor 20 mg", "simvastatin 10 MG [Zocor]"))] == [True, True, False, False, True, False]
    # what rxnav answered a term without a match (2026-11-28), and an answer of another shape
    assert run(rxnorm.search(QueueHttp(json_resp(200, '{"approximateGroup": {"inputTerm": null}}')), "qxzvwplorkt",
                             "en", None, 5)) == []
    with pytest.raises(ParseError, match="another shape than its api documents"):
        run(rxnorm.search(QueueHttp(json_resp(200, '{"candidates": []}')), "aspirin", "en", None, 5))


def test_rxclass_names_a_drugs_classes_and_a_diseases_drugs():
    http = QueueHttp(json_resp(200, "{}"), json_resp(200, page("rxclass", "bydrugname_lipitor.json")))
    # the brand's ingredient; its salts', its products' and snomed ct's classes left out
    assert run(rxclass.search(http, "Lipitor", "en", None, 5)) == [{
        "title": "atorvastatin: drug classes", "url": "https://rxnav.nlm.nih.gov/REST/rxclass/class/byRxcui.json?rxcui=83367",
        "snippet": "RxNorm 83367 · ATC: C10AA HMG CoA reductase inhibitors · class: HMG-CoA Reductase Inhibitor · "
                   "mechanism: Hydroxymethylglutaryl-CoA Reductase Inhibitors · effect: Decreased Cholesterol Synthesis · "
                   "may treat: Coronary Artery Disease, Hypercholesterolemia, Hyperlipoproteinemias, Hypertriglyceridemia "
                   "· may prevent: Coronary Artery Disease · pharmacokinetics: Hepatic Metabolism · contraindicated with: "
                   "Drug Hypersensitivity, Lactation, Liver Diseases, Pregnancy, Liver Failure"}]
    http = QueueHttp(json_resp(200, page("rxclass", "byname_type2diabetes.json")), json_resp(200, "{}"),
                     json_resp(200, page("rxclass", "members_type2diabetes.json")))
    assert run(rxclass.search(http, "type 2 diabetes", "en", None, 5)) == [{
        "title": "Diabetes Mellitus, Type 2",
        "url": "https://rxnav.nlm.nih.gov/REST/rxclass/classMembers.json?classId=D003924&relaSource=MEDRT&rela=may_treat",
        "snippet": "disease D003924 · 12 drugs (MEDRT may_treat): albiglutide, alogliptin, canagliflozin, colesevelam, "
                   "dapagliflozin, dulaglutide, empagliflozin, linagliptin, lixisenatide, pramlintide, tolazamide, "
                   "tolbutamide"}]
    assert http.sent[2] == ("https://rxnav.nlm.nih.gov/REST/rxclass/classMembers.json",
                            {"classId": "D003924", "relaSource": "MEDRT", "rela": "may_treat", "ttys": "IN"})


def _class(cid, name, kind):
    return {"classId": cid, "className": name, "classType": kind}


def test_rxclass_asks_no_members_of_a_drugs_own_class_nor_of_a_snomed_class():
    named = {"rxclassMinConceptList": {"rxclassMinConcept": [
        _class("D008687", "Metformin", "CHEM"), _class("96302009", "Biguanide-containing product", "DISPOS")]}}
    drug = {"rxclassDrugInfoList": {"rxclassDrugInfo": [
        {"minConcept": {"rxcui": "6809", "name": "metformin", "tty": "IN"},
         "rxclassMinConceptItem": _class("A10BA", "Biguanides", "ATC1-4"), "rela": "", "relaSource": "ATC"}]}}
    http = QueueHttp(json_resp(200, json.dumps(named)), json_resp(200, json.dumps(drug)))
    assert [(h["title"], h["snippet"]) for h in run(rxclass.search(http, "metformin", "en", None, 5))] == [
        ("metformin: drug classes", "RxNorm 6809 · ATC: A10BA Biguanides")]
    assert len(http.sent) == 2
    # an answer of another shape is drift; {} is what rxclass answers when nothing matches
    with pytest.raises(ParseError, match="rxclass answered without rxclassMinConceptList"):
        run(rxclass.search(QueueHttp(json_resp(200, '{"classes": []}'), json_resp(200, "{}")), "x", "en", None, 5))


EPC = "https://rxnav.nlm.nih.gov/REST/rxclass/allClasses.json"
NOTHING = json_resp(200, "{}")


@pytest.fixture
def epc_list(monkeypatch):
    """rxclass's list of epc classes as it answered (2026-11-29), trimmed to 23 classes, not yet downloaded."""
    monkeypatch.setattr(rxclass, "_epc", {"at": 0.0, "classes": [], "words": {}})
    return json_resp(200, page("rxclass", "allclasses_epc.json"))


@pytest.mark.parametrize("query, classes", [
    # rxclass's spelling of "statin" was nystatin, and no class's name holds it (2026-11-28)
    ("statin", ["HMG-CoA Reductase Inhibitor"]),
    ("statins", ["HMG-CoA Reductase Inhibitor"]),
    # a class whose name holds the words, not their letters: no beta2-adrenergic or beta lactamase class
    ("beta blockers", ["beta-Adrenergic Blocker"]),
    ("ACE inhibitor", ["Angiotensin Converting Enzyme Inhibitor"]),
    ("SGLT-2 inhibitors", ["Sodium-Glucose Cotransporter 2 Inhibitor"]),
    # the closest first: the fewest words
    ("calcium channel blockers", ["Calcium Channel Blocker", "Dihydropyridine Calcium Channel Blocker"]),
    ("type 2 diabetes", []),
    # a plural of an abbreviation that ends in "is" is its singular too (review 2026-11-29)
    ("SSRIs", ["Serotonin Reuptake Inhibitor"]),
    ("SNRIs", ["Serotonin and Norepinephrine Reuptake Inhibitor"]),
], ids=["statin", "statins", "beta blockers", "ace inhibitor", "sglt2", "calcium channel", "a disease", "ssris",
        "snris"])
def test_rxclass_finds_the_class_a_colloquial_name_stands_for(epc_list, query, classes):
    http = QueueHttp(epc_list)
    found, words = run(rxclass._classes(http, query))
    assert [c["className"] for c in rxclass.epc_classes(found, words, query)] == classes
    assert http.sent == [(EPC, {"classTypes": "EPC"})]


def test_rxclass_asks_for_a_colloquial_class_s_members(epc_list):
    # "statin" answered {} to class/byName and class/byDrugName (2026-11-28)
    http = QueueHttp(NOTHING, NOTHING, epc_list, json_resp(200, page("rxclass", "members_statin.json")), NOTHING,
                     NOTHING, NOTHING)
    assert run(rxclass.search(http, "statin", "en", None, 5)) == [{
        "title": "HMG-CoA Reductase Inhibitor",
        "url": "https://rxnav.nlm.nih.gov/REST/rxclass/classMembers.json?classId=N0000175589&relaSource=DAILYMED&"
               "rela=has_EPC",
        "snippet": "established pharmacologic class N0000175589 · 7 drugs (DAILYMED has_EPC): atorvastatin, fluvastatin, "
                   "lovastatin, pitavastatin, pravastatin, rosuvastatin, simvastatin"}]
    # the list is downloaded once: the next colloquial class asks for its members alone
    assert [h["title"] for h in run(rxclass.search(http, "beta blocker", "en", None, 5))] == ["beta-Adrenergic Blocker"]
    assert [url for url, _ in http.sent].count(EPC) == 1


def test_rxclass_asks_for_the_classes_of_the_drug_rxnorm_spells_a_name_as(epc_list):
    # "atorvastatine" is no drug rxclass knows; rxnorm's approximateTerm (2026-11-29) names atorvastatin
    http = QueueHttp(NOTHING, NOTHING, epc_list, json_resp(200, page("rxnorm", "approximate_atorvastatine.json")),
                     json_resp(200, page("rxclass", "bydrugname_atorvastatin.json")))
    (hit,) = run(rxclass.search(http, "atorvastatine", "en", None, 5))
    assert (hit["title"], hit["snippet"].split(" · may treat")[0]) == (
        "atorvastatin: drug classes", "RxNorm 83367 · ATC: C10AA HMG CoA reductase inhibitors · class: HMG-CoA "
        "Reductase Inhibitor · mechanism: Hydroxymethylglutaryl-CoA Reductase Inhibitors · effect: Decreased "
        "Cholesterol Synthesis")
    assert http.sent[3:] == [
        ("https://rxnav.nlm.nih.gov/REST/approximateTerm.json", {"term": "atorvastatine", "maxEntries": 20}),
        ("https://rxnav.nlm.nih.gov/REST/rxclass/class/byDrugName.json", {"drugName": "atorvastatin"})]
    # a name rxnorm finds nothing close to asks nothing more ("migraine", 2026-11-28)
    http = QueueHttp(NOTHING, NOTHING, json_resp(200, page("rxnorm", "approximate_migraine.json")))
    assert run(rxclass.search(http, "migraine", "en", None, 5)) == [] and len(http.sent) == 3


def test_rxclass_class_list_without_classes_is_drift_not_no_results(epc_list):
    # kept as no classes, it found no class for any query and was downloaded again for each search
    with pytest.raises(ParseError, match="holds no class"):
        run(rxclass.search(QueueHttp(NOTHING, NOTHING, json_resp(200, '{"rxclassMinConceptList": {}}')), "statin",
                           "en", None, 5))
    with pytest.raises(ParseError, match="rxclass answered without rxclassMinConceptList"):
        run(rxclass.search(QueueHttp(NOTHING, NOTHING, json_resp(200, '{"classes": []}')), "statin", "en", None, 5))


@pytest.mark.parametrize("mod", [dgidb, clinpgx, faers, rxnorm, rxclass],
                         ids=["dgidb", "clinpgx", "faers", "rxnorm", "rxclass"])
def test_a_new_engines_hit_that_names_one_word_of_a_longer_query_is_no_decoy(monkeypatch, mod):
    # engines.run wants two words of a three-word query in some hit of a results page
    async def search(http, q, lang, region, n, params=None):
        return [{"title": "Pembrolizumab", "url": f"{mod.HOME}record/1", "snippet": ""}]

    monkeypatch.setitem(engines_mod.MODULES, mod.NAME, mod)
    monkeypatch.setattr(mod, "search", search)
    hits, status = run(engines_mod.run(mod.NAME, None, QuietBreakers(), NullCache(), config(),
                                       "pembrolizumab adverse events", "en", "us", 5))
    assert (status.ok, status.note, [h.title for h in hits]) == (True, "", ["Pembrolizumab"])
