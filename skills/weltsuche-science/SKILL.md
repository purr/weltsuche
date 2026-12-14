---
name: weltsuche-science
description: use when a task depends on papers or biomedical data - a study, its full text, a doi, pmid, pmcid or arxiv id, a preprint, citation counts, supplementary tables or data files, clinical trials and their status or results, a drug label, boxed warning or eu authorisation, a drug's targets, affinities, interactions, pharmacogenomics or adverse event reports, a gene, protein or compound, a medical or scientific claim to check, the literature on a drug or topic, or what was known at a given date. tools - paper, search with engines science, medical and pharmacology (pubmed, europepmc, crossref, openalex, arxiv, dblp, inspire, zbmath, clinicaltrials, openfda, faers, ema, chembl, pubchem, iuphar, dgidb, clinpgx, opentargets, uniprot, ncbi_gene) with read, links, fetch with focus.
---

# weltsuche: science and medicine

## finding

| set | engines | for |
|---|---|---|
| `["science"]` | pubmed, arxiv, openalex, crossref, europepmc, dblp, inspire, zbmath; for `ja` jstage, `ru` cyberleninka, `fr` hal (and arxiv), `es` and `pt` scielo, each with openalex, crossref and pubmed | papers of every field |
| `["medical"]` | pubmed, europepmc, clinicaltrials, openfda, ema, uniprot, ncbi_gene, chembl, pubchem, iuphar, opentargets, clinpgx, rxclass | a drug, gene or condition: papers, trials, us and eu labels, proteins, compounds, targets, pharmacogenomics |
| `["pharmacology"]` | chembl, pubchem, iuphar, opentargets, dgidb, clinpgx, openfda, faers, ema, rxnorm, rxclass | one compound or target: structure, affinities, interactions, pharmacogenomics, labels, adverse event reports, eu status |

| engine | what it is for |
|---|---|
| pubmed | biomedical papers, most relevant first; ncbi bookshelf entries (livertox, lactmed) too |
| europepmc | pubmed plus pmc full texts, preprints, patents and guidelines; the abstract opens each snippet |
| crossref | every doi a publisher registered; a hit must name half of the query's subject words |
| openalex | every field and language, citation counts, open-access links; about 100 searches a day |
| arxiv, dblp, inspire, zbmath | preprints; computer science (every word must appear); high-energy physics (inspire's own syntax works); mathematics with its reviews |
| jstage, cyberleninka, hal, scielo | japanese, russian, french, latin american and iberian journals, many with full texts |
| datacite, semanticscholar | in no set, name them: datasets and software with a doi (zenodo); semantic scholar, whose keyless pool often answers 429 |
| clinicaltrials | trials: phase, status, whether results are posted; most relevant first |
| openfda, faers | us drug labels (boxed warning, indication); fda adverse event reports (how many, how many serious, the reactions reported most often; unverified, no causation) |
| ema | eu medicines: status, substance, orphan and conditional flags |
| chembl, iuphar | measured affinities: chembl's best ic50, ki, kd or ec50 per target with the mechanisms of action; the guide to pharmacology's strongest affinity per target (nM and pX, pubmed ids), found by name, inn, brand or code name, and the approved drugs whose clinical use names a disease ("type 2 diabetes"); a target query ("EGFR") gives chembl's best measured named drugs on it, a disease query ("migraine") the drugs chembl lists for it, best phase first |
| dgidb, opentargets | drug-gene interactions from 24 sources (no brand names); target-disease associations and a drug's mechanisms |
| clinpgx | pharmacogenomics: cpic and dpwg guidelines, the pgx level of drug labels, clinical annotations by level of evidence |
| pubchem, uniprot, ncbi_gene | a compound by name (formula, weight, smiles); proteins, human first; the genes a query names by symbol, name or disease |
| rxnorm, rxclass | us drug names: the concept a brand, misspelling or foreign name stands for ("Lipitor", "acetominophen", "Acetylsalicylsäure") with ingredients and dose forms; a drug's atc and pharmacologic class, mechanism and the diseases it may treat, or the drugs of a class or disease (colloquial class names too: "statin", "beta blocker") |

these engines match keywords, so query `erdafitinib FGFR3` rather than a
question. pubmed, arxiv, openalex and crossref take `time`; the others do
not, and `summary` names them. one paper that several engines list comes
back as one hit with its `doi`, and so does one listed without a doi, by
its title. a web query in the same call catches
guidelines, news and reviews; zh, ru, de and ja sources carry trials and
reports that english search misses.

## the literature on a drug or a topic

to find it as completely as the engines allow:

1. one `search` call with a keyword query per angle: the substance
   alone; the substance with each trial's name; with the indication; with
   the mechanism or resistance; with pharmacokinetics; with adverse events.
2. each on `engines: ["pubmed", "europepmc", "crossref"]` with
   `max_results` up to 30.
3. `["pharmacology"]` (and `clinicaltrials`) once, for the targets,
   affinities, labels, trials and adverse event reports.
4. count the distinct dois; a query that adds none ends the round. a trial
   name or a resistance mutation the results name is the next angle.
5. `paper` for each full text that matters. `fetch` on a pubmed hit returns
   the record first (abstract, mesh terms, trial registrations) and the
   open pmc full text after it, or a bookshelf chapter's text (livertox).
6. grow from the papers that fit: their mesh terms go back to pubmed as
   `term[mh]` (field tags in [operators.md](../weltsuche/operators.md)),
   their references are read as below, and the papers that cite them come
   from openalex: `fetch` on
   `https://api.openalex.org/works?filter=cites:W2741809807&sort=publication_date:desc`
   with the paper's openalex id (`https://api.openalex.org/works/doi:<doi>`
   gives it), from https://help.openalex.org/how-to/api-recipes/.

`search` with `read` reads papers the same way: `per_site` counts a doi link under
its registrant (`doi.org/10.1056` is nejm's), so `per_site: 2` reads two
papers of each publisher, and a paper the searches list at several
addresses (its pubmed page, its doi.org link) is read once, every listing
of it marked `[read, see pages]`. a page that fails, a publisher's wall
among them, gives its place to the next result as soon as it fails,
passing over the results of any publisher that has walled a page by then.

```json
{"tool": "search", "queries": [
  {"query": "erdafitinib", "engines": ["pubmed", "europepmc", "crossref"], "max_results": 30},
  {"query": "erdafitinib THOR", "engines": ["pubmed", "europepmc", "crossref"], "max_results": 30},
  {"query": "erdafitinib urothelial carcinoma", "engines": ["pubmed", "europepmc", "crossref"], "max_results": 30},
  {"query": "erdafitinib FGFR3 resistance", "engines": ["pubmed", "europepmc", "crossref"], "max_results": 30},
  {"query": "erdafitinib pharmacokinetics", "engines": ["pubmed", "europepmc", "crossref"], "max_results": 30},
  {"query": "erdafitinib adverse events", "engines": ["pubmed", "europepmc", "crossref"], "max_results": 30},
  {"query": "erdafitinib", "engines": ["pharmacology", "clinicaltrials"], "max_results": 20}]}
```

## reading: the paper tool

`paper` takes `id_or_url`: a doi (`10.1056/NEJMoa1817323`, doi.org links
too), a pmid, a pmcid (`PMC...`), an arxiv id (`1706.03762`) or an article
url. it returns the metadata (title, authors, journal, date, abstract,
licence) and the full text, looked for on the article page, a book chapter
on ncbi's bookshelf, openalex's open locations, semantic scholar, europe
pmc and pmc, biorxiv/medrxiv, arxiv and
core, then sci-hub's mirrors, libgen and anna's archive (asked at once, each
within 10 s), then an author's pdf found by the exact title; an article page
whose script loads the article is rendered in the browser last.
`fulltext_url` and `fulltext_via` say where the text came from. without any
copy `error` says so and the abstract still comes back. `focus` returns
only the passages with your words; `offset` and `next_offset` page through.
under `focus` a reference list (numbered, apa, ieee, gost, gb/t 7714 ...)
ranks after every other passage that matches and can be left out of the
share: to read a citation or the paper's own references, fetch again
without `focus` from the `[at N]` offset of a reference passage. `fetch` on
a paywalled publisher page or a doi link reads the same copy, and so does a
page whose script loads the article (`Full text loading...`); with no copy
the browser renders it.

## supplementary material

tables and data often sit only in the supplement. list it with `links` on
the article page (pmc keeps it under `/bin/`), then `fetch` the files:
fetch reads pdf, docx, xlsx, csv and pptx.

## dated research

what was known on a day: `time` on the search, a date range in the query
(`after:2024-09-01 before:2024-12-31` for startpage and google), the
`date` fetch returns (only when the page's metadata declares one: a meta
tag, json-ld or a `<time datetime>` element), and the archived page as it
was (`fetch` on `https://web.archive.org/web/<yyyymmdd>/<url>`). the full
recipe with the wayback cdx call is "dated information" in the
`weltsuche` skill's playbooks.md.

## examples

trials and labels for a drug in one call:

```json
{"tool": "search", "queries": [{"query": "erdafitinib urothelial", "engines": ["medical"], "max_results": 20}]}
```

one paper, only the passages with the primary endpoint:

```json
{"tool": "paper", "id_or_url": "10.1056/NEJMoa1817323", "focus": "primary end point hazard ratio"}
```

the supplement of a pmc article:

```json
{"tool": "links", "url": "https://pmc.ncbi.nlm.nih.gov/articles/PMC7095418/", "match": "/bin/|supplement|\\.(xlsx|docx|zip|csv)$"}
```

a claim checked across languages, papers next to the web:

```json
{"tool": "search", "queries": [
  {"query": "vitamin d supplementation covid mortality meta-analysis", "engines": ["science"], "time": "year"},
  {"query": "维生素D 新冠 死亡率 荟萃分析", "lang": "zh"},
  {"query": "Vitamin D COVID Sterblichkeit Metaanalyse", "lang": "de"}], "read": 4, "focus": "auto"}
```

## reporting

give each claim its paper with doi and year, say whether it is a trial, a
meta-analysis or an observation, which full texts stayed closed, and where
a full text came from (`fulltext_via`).
