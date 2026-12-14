# dorks: operators per engine, measured

write operators in google's syntax. weltsuche rewrites them for every engine
it asks (`weltsuche/dorks.py`, `translate`): each engine gets what it
honours, what one cannot take is left out with a note in its status line,
and a `site:`, `-site:` or `filetype:` restriction it cannot take is enforced
on its hits instead. plain words are never changed. measured through
weltsuche's own search on 2026-11-24 (method at the end); engines change, so
a status line that says "left out" is the current truth for that engine.

## write it like this

| to find | write | what the engines get |
|---|---|---|
| one site, or a section of it | `site:docs.rs`, `site:reddit.com/r/headphones` | honoured by every engine measured; yandex gets a section as `url:reddit.com/r/headphones/*`; baidu (it captchas `site:`) gets the words and only hits on the site are kept; wikipedia drops it. a pasted `site:https://docs.rs/` and a chinese `site：zhihu.com` count too |
| not that site | `-site:pinterest.com` | honoured where measured; baidu and daum (it ignored `-site:`, half its hits were on the excluded site): filtered after the search. a query of exclusions only leaves those two nothing to search: they are skipped, the note says so |
| several sites | `(site:docs.rs OR site:crates.io)` | yandex, baidu, so360 get `\|`; naver, daum and seznam (an OR of sites gave each an empty page; brackets alone are fine) and marginalia the first alternative, the note names the rest. `-(a OR b)` needs no OR: they get `-a -b` |
| a file type | `filetype:pdf`, not `ext:` | `ext:` found 0.6 pdfs on startpage against 0.9, and got an empty page from duckduckgo and yahoo: weltsuche sends `filetype:`; yandex `mime:pdf`; so360, naver, daum and marginalia ignore it: they get the word `pdf` and only `.pdf` hits are kept. `filetype:pdf OR filetype:doc` is no filter there (each side only words). yahoo's `filetype:` is strict: a query whose every word no pdf holds got an empty page |
| a word in the title | `intitle:changelog`, `intitle:"release notes"` | startpage, baidu, so360 and wikipedia honour it (wikipedia counts redirect titles); duckduckgo and yahoo lose the whole term, word and all, and naver answers with an empty page: those get the plain word; yandex gets `title:` |
| a word in the address | `inurl:changelog` | duckduckgo ignores it, yahoo answers with an empty page, so360 with a video box: they get the plain word |
| a word in the text | `intext:word` | bing and brave get `inbody:`; yahoo keeps `intext:`; duckduckgo and yahoo lose an `inbody:` term, so it never goes to them |
| an exact phrase | `"..."` | every engine; duckduckgo is strict (no exact match, no results), yahoo relaxes to the words |
| without a word | `-word`, `-"phrase"` | every engine measured; brave, bing and wikipedia also read `NOT word`, the others get `-word` |
| either | `A OR B` | as for several sites |
| a date range | `after:2025-06-01`, `before:2017-01-01` | google and startpage; yandex `date:>20250601`; marginalia `year>2025`; duckduckgo and yahoo read them as words ("before", "2017"), so they and brave get their freshness filter (`time`: day, week, month, and year except on yahoo) when the date is recent enough, else nothing, with a note; bing gets nothing, since its freshness filter came back unapplied (2026-11-24). a negated date (`-after:`) or one side of an OR stays as typed for google only: elsewhere it has no form and is left out |
| a language, a country | the `lang` and `region` arguments | brave `lang:`/`loc:`, bing `language:`/`loc:` and yandex `lang:` (ru uk be en fr de kk tt tr) keep the operators; the others drop them and the note says to pass `lang`/`region` |

## the matrix

one query per operator per engine through `search(rt, query, lang, None,
[engine], 10)`, 20 to 150 s apart. **ok** the hits hold the restriction
(share of them; `intitle:`/`inurl:` against a control query without the
operator); **part** most do; **ign** the words came back, the restriction
did not; **breaks** an empty page, a video box, or the term vanished with
its word; **ans** answered, the effect cannot be seen in results; **?** the
engine refused this client during the run (captcha, 429, decoys); **·** not
asked there.

| operator | startpage | google | ddg | brave | bing | yahoo | yandex | baidu | so360 | naver | daum | seznam | marginalia | wiki |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| `site:` | ok 1.00 | ok 1.00 | ok 1.00 | ok 1.00 | ? | ok 1.00 | ? | ? (captcha 2026-10-03) | ok 1.00 | ok 1.00 | ok 1.00 | ok 1.00 | ok 1.00 | breaks |
| `-site:` | ok 1.00 | ok 1.00 | ok 1.00 | · | ? | ok 1.00 | ? | · | ok 1.00 | ok 0.00* | ign 0.50* | ok 0.00* | ok | · |
| `filetype:pdf` | ok 0.90 | ok 1.00 | ok 1.00 | ok 0.83 | ? | ok 1.00 (de 1.00*) | ? | ? | ign 0.00 | ign 0.00 | ign 0.00* | ok 0.89 (cs 0.80*) | ign 0.00 | · |
| `ext:pdf` | part 0.60 | ok 1.00 | breaks | ok 1.00 | ? | breaks | · | · | · | · | · | · | · | · |
| `intitle:` | ok 1.00 (0.20) | ok 1.00 (0.60) | breaks 0.00 (0.40) | ? | ? | breaks 0.00 (0.71; de 0.00 (0.14)*) | ? | ok 1.00 (0.43) | ok 1.00 (0.43) | breaks | · | · | · | ok |
| `inurl:` | ? | ign 0.30 (0.40) | ign 0.30 (0.30) | ? | ? | breaks | ? | ? | breaks | · | · | · | · | · |
| `intext:` | ? | · | ans | · | ? | ans | · | · | · | · | · | · | · | · |
| `inbody:` | · | · | breaks | ? | ? | breaks | · | · | · | · | · | · | · | · |
| `"phrase"` | ? | ? | ok, strict | ? | · | part, relaxes | ? | ? | ? | ans | ans | ans | ok 0.56 | · |
| `-word` | ? | ? | ok | ? | · | ok | ? | ? | ? | part 0.90 | ok | part 0.80 | ok | ok |
| `OR` | ?† | ? | ok 1.00 | ?† | · | ok 1.00 | · | · | · | · | breaks* | breaks* | · | · |
| `\|` | ? | · | ok 1.00 | · | · | · | ? | · | ? | breaks | breaks* | · | · | · |
| `( )` alone | · | · | · | · | · | · | · | · | · | · | ok* | ok* | · | · |
| `incategory:` | · | · | · | · | · | · | · | · | · | · | · | · | · | ok 1.00 (de)* |
| `after:` | ? | ? | ign, words | · | · | ign, words | ? | · | · | · | · | · | · | · |
| `before:` | ? | ? | ign, words | · | · | ign, words | · | · | · | · | · | · | · | · |

(numbers in brackets: the control query's share; * the second pass of
2026-11-24, other queries and languages: korean `제주도 맛집` on daum and naver,
czech `svíčková` and `pračka návod k obsluze` on seznam, german
`Fairphone 5 Testbericht` and `Waschmaschine Bedienungsanleitung` on
de.search.yahoo.com, `incategory:Rheinbrücke Köln` on de.wikipedia; the
`-site:` cells are hits on the excluded site for a query that names it.)
marginalia's own `tld:edu`
held (1.00 of the hits on .edu) and `year>2020` answered; its other operators
are from its search help: `year<`/`year=`, `links:`, `browse:`, `ip:`,
`file:`, `format:`, `generator:`, `js:`, `special:`, no OR, no brackets. the
`?` cells of startpage, google, brave, bing and yandex follow each engine's
own documentation in the rewrite rules. † startpage, duckduckgo and brave
each answered eight `site:` joined by `OR` on 2026-10-12 (the 2026-10-31
copy's notes); not remeasured here. duckduckgo gave no hit for `asyncio
taskgroup (site:docs.python.org OR site:stackoverflow.com) -site:reddit.com`
and seven on-site hits for the same without brackets (2026-10-30); a
recheck on 2026-11-24 drew its anomaly page, so its dialect keeps the
brackets and notes the finding.

## blocks met while measuring

| engine | what it did (2026-11-24) |
|---|---|
| startpage | its captcha after 7 operator queries 30 s apart, resting an hour |
| so360 | qcaptcha after 6 queries 20 s apart |
| yandex | its captcha on the first request (yandex.ru) |
| baidu | its captcha at the third query, 60 s apart |
| google | (2026-11-30, through its search element) nine operator queries 5 s apart, no refusal |
| brave | http 429 after two or three searches 45 to 90 s apart (each search also opened six redirects; its captcha falls on the address after 25 to 55 requests, 2026-11-30) |
| duckduckgo | its anomaly page after 11 queries 60 s apart; again on the first request 35 minutes later (19:34) |
| bing | decoys: one generic list for different operator queries |
| marginalia | its wait page for 35 minutes (the pause it asks for did not lift it); then seven queries 60 s apart passed |

so: one or two operator queries per engine per minute. spread a dork set over
the engines rather than sending it all to one: search sends every query
of a set to every engine it names (a files set is 7 queries), and
`dorks.dork_search` does the spreading.

## presets

`dork_search` with `preset`, `query` and `lang` (and `types` for files,
`limit` for the first N queries, `engines` to spread over, `time`) runs one
set built for a purpose, best query first: each query on one engine, the
least asked first and among those the one whose dialect keeps most of it,
wikipedia and resting engines left out, everything within 100 s. `runs` says
what each engine was sent and did, and what did not answer by then is listed
as such. one live run (german
`docs` for `Siemens iQ500 Waschmaschine`, 3 queries on startpage, duckduckgo
and brave, 2026-11-24): 6.6 s, 29 distinct hits, 14 of the best 20 pdfs.

no preset targets passwords, keys or other secrets,
configuration, backup or log files, login or admin pages, or vulnerable
systems. `files`, `directories` and `docs` refuse a query or file type that
would, in 30-odd languages and however the words are joined (`wifi_passwords`,
`db_backup_2024`, `Passwortliste`), and say what to use instead; every preset
refuses operators of the query that aim there (`filetype:sql`, `ext:env`,
`inurl:wp-login.php`, `intitle:phpmyadmin`).

| preset | builds |
|---|---|
| `files` | `filetype:` per family (pdf; doc, docx; xls, xlsx, csv; ppt, pptx; txt), `inurl:pdf`, `"index of" pdf`; `types` picks among documents, data, maps and drawings |
| `directories` | `intitle:"index of"` with "parent directory", "last modified" and the file types |
| `forums` | thread and topic urls (`inurl:forum`, `viewtopic`, `showthread` ...), the big forums of the language, reddit |
| `docs` | manual, user guide and datasheet in the language's own words (Bedienungsanleitung, руководство, 说明书, 取扱説明書, 사용설명서 ...) as pdf |
| `papers` | pdfs; arxiv, researchgate, academia.edu; semantic scholar, pubmed, europe pmc; the language's repositories (cyberleninka, cnki, j-stage, dbpia, hal, scielo ...); theses |
| `reviews` | `intitle:review` and the language's review, test and comparison words; owners on reddit |
| `discussions` | reddit, hacker news, stack exchange, forum urls, the language's q&a sites (zhihu, ptt, 5ch, kin.naver, pikabu ...) |
| `news` | the language's big newsrooms, news and article urls; pair with `time` week or month |

## retired operators

`related:` (google retired it in 2023), `cache:` (2024: fetch with
`route="wayback"` instead), `info:` (search `site:` instead) and `link:`
(2017; marginalia's `links:` lists pages linking to a domain) are left out
everywhere, with that advice in the note. `AROUND(n)` and number ranges
(`100..200`) are google's only and are left out elsewhere; so is a lone `*`.
a query left with nothing an engine can read (`cache:docs.rs` alone) skips
that engine: the rewrite's query is empty and its note says why.

## other engines' operators

any engine's syntax works in the query and is translated for the others:
yandex `mime:`, `host:`, `domain:`, `title:`, `url:...*`, `date:>20250101`,
`date:20250101..20250601`; bing and brave `inbody:`, `lang:`/`language:`,
`loc:`; marginalia `tld:`, `year>2020`. `host:` becomes `site:`, `domain:by`
`site:by`, `date:` `after:`/`before:`. code, paper and shop engines (github
qualifiers, arxiv `ti:`) keep their own syntax and get the query as typed.

## method

each operator once per engine, with a query whose hits show whether it held:
`site:` all hits on the site; `-site:` none on a site the query names
(`asyncio docs.python.org -site:python.org`); `filetype:pdf` pdf urls;
`intitle:`/`inurl:` the word in titles or urls against the control query
`tokio changelog`; `"phrase"` the reversed pangram ("lazy dog jumps over the
quick brown fox": honoured quotes return it, ignored ones the usual order);
`-word` `python tutorial -w3schools`; `OR` two sites; dates on
blog.rust-lang.org, whose urls carry the day. shares count the hits whose
urls resolved (on 2026-11-24 google resolved three per page, brave six; google now gives plain
urls and brave none).
