---
name: weltsuche-legal
description: use when a task needs case law or legislation - a court decision or judgment, an opinion, a citation, ecli or celex number, a docket or file number (aktenzeichen), eu regulations and directives, rulings of the court of justice of the eu, us federal or state opinions, uk, irish or echr judgments, german federal court decisions (bgh, bverwg, bfh, bag, bsg, bverfg), or what a court held on a question. tools - search with engines legal (courtlistener, eurlex, bailii, rechtsinformationen), fetch with focus on the decision, search with read for commentary.
---

# weltsuche: case law and legislation

`engines: ["legal"]` asks:

| engine | covers | search in |
|---|---|---|
| courtlistener | us opinions, federal and state | english |
| eurlex | eu treaties, regulations, directives, the cjeu and general court | any of the 24 eu languages; the hit links the text in the query's language (the english text when eur-lex walled the plain client and its page was read in the real browser) |
| bailii | england and wales, scotland, northern ireland, ireland, uk supreme court, privy council, echr | english |
| rechtsinformationen | german federal courts, the documents of rechtsprechung-im-internet.de | german |

with `lang: "de"` the set is rechtsinformationen and eurlex only. name a
single engine for the rest (`engines: ["courtlistener"]`). none of them
takes `time` or other params: put a year or court into the query.

## write in the court's language

a german decision is found by german legal words (`Mietminderung
Schimmel`, `§ 536 BGB`); an english paraphrase misses them. eu law is the same act
in every language, so query eurlex in the language you want to quote and
cite the celex number. file numbers and citations are the best query of
all: `VIII ZR 1/23`, `[2023] UKSC 42`, `C-311/18`, `ECLI:DE:BGH:2023:...`.

## reading a decision

decisions run long. `fetch` the hit's link with `focus` on the words of
the question or the section you need (`Leitsatz`, `Tenor`, `held`,
`operative part`), then read on with `offset` from the `[at N]` marks. for
many decisions at once, one `fetch` with focus on each.

commentary, blog posts and news about a ruling are in the web engines:
add a plain `search` query in the same language (beck-aktuell, lto.de
for de; law firm notes for uk and us).

## examples

german federal courts on a tenancy question:

```json
{"tool": "search", "queries": [{"query": "Mietminderung Schimmel Wohnung", "lang": "de", "engines": ["legal"], "max_results": 15}]}
```

the cjeu's schrems ii ruling, quoted in french:

```json
{"tool": "search", "queries": [{"query": "C-311/18 Facebook Ireland Schrems", "lang": "fr", "engines": ["eurlex"]}]}
```

a uk judgment, only its holding read:

```json
{"tool": "fetch", "requests": [{"url": "https://www.bailii.org/uk/cases/UKSC/2023/42.html", "focus": "held dismiss appeal"}]}
```

us opinions and commentary in one call:

```json
{"tool": "search", "queries": [
  {"query": "fair use transformative Warhol Goldsmith", "engines": ["courtlistener"]},
  {"query": "Warhol v. Goldsmith fair use analysis"}], "read": 4, "focus": "transformative purpose"}
```

## reporting

cite court, date and file number or ecli for every holding, link the
decision, and say when a text was a summary or a headnote rather than the
judgment itself.
