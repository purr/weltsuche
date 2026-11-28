---
name: weltsuche-science
description: use when a task depends on papers or biomedical data - a study, its full text, a doi, pmid, pmcid or arxiv id, a preprint, citation counts, supplementary tables or data files, clinical trials and their status or results, a drug label, boxed warning or eu authorisation, a gene, protein or compound, a medical or scientific claim to check, or what was known at a given date. tools - paper, search with engines science and medical (pubmed, arxiv, openalex, crossref, europepmc, clinicaltrials, openfda, ema, uniprot, ncbi_gene, chembl, pubchem), research, links, fetch with focus.
---

# weltsuche: science and medicine

## finding

| set | engines | for |
|---|---|---|
| `["science"]` | pubmed, arxiv, openalex, crossref | papers of every field; openalex gives citation counts and open-access links |
| `["medical"]` | pubmed, europepmc, clinicaltrials, openfda, ema, uniprot, ncbi_gene, chembl, pubchem | a drug, gene or condition: papers, trials, us and eu labels, proteins, compounds |

`semanticscholar` is in no set (its keyless pool often answers 429): name
it in `engines` when you want it. these engines match keywords, so query
`"erdafitinib FGFR3"` rather than a question. pubmed, arxiv, openalex and crossref
take `time`. a web query in the same call catches guidelines, news and
reviews; zh, ru, de and ja sources carry trials and reports that english
search misses.

## reading: the paper tool

`paper` takes `id_or_url`: a doi (`10.1056/NEJMoa1817323`, doi.org links
too), a pmid, a pmcid (`PMC...`), an arxiv id (`1706.03762`) or an article
url. it returns the metadata (title, authors, journal, date, abstract,
licence) and the legally open full text, looked for on the article page,
openalex's open locations, semantic scholar, europe pmc and pmc,
biorxiv/medrxiv, arxiv, core, and an author's pdf found by the exact title.
`fulltext_url` and `fulltext_via` say where it came from. no shadow
libraries: without an open copy `error` says so and the abstract still
comes back. `focus` returns only the passages with your words; `offset`
and `next_offset` page through. under `focus` a numbered reference list
ranks after every other passage that matches and can be left out of the
share: to read a citation or the paper's own references, fetch again
without `focus` from the `[at N]` offset of a reference passage. `fetch` on
a paywalled publisher page or a doi link reads the open copy the same way,
and so does a page whose script loads the article (`Full text loading...`);
with no open copy the browser renders it.

## supplementary material

tables and data often sit only in the supplement. list it with `links` on
the article page (pmc keeps it under `/bin/`), then `fetch` the files:
fetch reads pdf, docx, xlsx, csv and pptx.

## dated research

what was known on a day: `time` on the search, a date range in the query
(`after:2024-09-01 before:2024-12-31` for startpage and google), the
`date` fetch returns (from a page's metadata, or the extractor's guess when
the metadata names none), and the archived page as it
was (`fetch("https://web.archive.org/web/<yyyymmdd>/<url>")`). the full
recipe with the wayback cdx call is "dated information" in the
`weltsuche` skill's playbooks.md.

## examples

trials and labels for a drug in one call:

```json
{"tool": "search", "query": "erdafitinib urothelial", "engines": ["medical"], "max_results": 20}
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
{"tool": "research", "queries": [
  {"query": "vitamin d supplementation covid mortality meta-analysis", "engines": ["science"], "time": "year"},
  {"query": "维生素D 新冠 死亡率 荟萃分析", "lang": "zh"},
  {"query": "Vitamin D COVID Sterblichkeit Metaanalyse", "lang": "de"}], "read": 6, "focus": "auto"}
```

## reporting

give each claim its paper with doi and year, say whether it is a trial, a
meta-analysis or an observation, and which full texts stayed closed.
