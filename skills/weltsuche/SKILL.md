---
name: weltsuche
description: deep multilingual research with the weltsuche mcp tools: web, code, shop, news, medical, legal and paper search with pages read (research, search, fetch, links, paper), documents on web servers (find_files, crawl), a site's own search, dorks and autocomplete (site_search, dork_search, dorks, suggest), repositories and projects (repo, find_projects), maps, routes and flights, raw api requests and a page's api calls (http_request, inspect), next to WebSearch, WebFetch and gh. use it on your own when a task depends on facts outside this repository - a product, price, flight, place, hardware, medicine, science, what people report, a library's current api, a dependency's error message, a cve, a datasheet or manual, an old version of a page, an obscure forum post or repo - and when the user says research, look up, google, find, compare, names another country or language, or WebSearch came back thin or blocked. not when the repository, its docs or the installed packages answer it.
---

# weltsuche

weltsuche gives you a search engine of your own: many engines in every
language, dorks, and page reading that does not take no for an answer.

- `research`: several searches AND the best pages they found, read, in ONE
  call. the default for any question that needs sources.
- `search` / `search_many`: results only, across many engines at once
  (google through startpage and on its own, duckduckgo, brave, bing, yahoo,
  baidu, so.com, yandex, naver, daum, seznam, wikipedia ...), merged and
  ranked. marginalia is in no set: ask it by name (in a set once
  `MARGINALIA_API_KEY` holds a key of your own).
- `fetch` / `fetch_many`: pages as text, pdfs included, walled sites through
  their apis and frontends (reddit with comments, x, youtube with transcript,
  instagram, tiktok, threads, bluesky, telegram, stack exchange, github).
  a paywalled publisher page or a doi link comes back as the paper's text
  from `paper`'s routes, a pubmed page as its record and then its open pmc
  full text, a google news link as the publisher's page.
- `paper`: a doi, pmid, pmcid, arxiv id or article url in, the metadata and
  the full text out (the open routes first, then sci-hub's mirrors, libgen
  and anna's archive), with every route tried.
- `links`: a page's links (filtered by a regex), or a site's whole sitemap.
- `flights`: google flights, real prices and times, one call.
- `find_files`: documents on web servers (manuals, datasheets, catalogues,
  part-number tables, internal pdfs): file dorks, open directories and the
  folders of found files. `crawl`: walk a site or an open directory and list
  its files.
- `site_search`: a site's own search (forums, wikis, shops, docs sites).
- `dork_search`: a ready operator set (files, docs, papers, forums,
  reviews, news) spread over the engines; `dorks` shows what each engine is
  sent for a query.
- `suggest`: autocomplete from many engines: the words people really type
  in a language and market.
- `places`, `place_details`, `route`: google maps, with openstreetmap when
  google refuses. `distance_matrix`: openstreetmap's routers only (transitous
  for transit), so its driving times carry no live traffic.
- `find_projects`: software for an idea, or alternatives to a project,
  from github, gitlab, codeberg, gitee, registries, awesome lists, show hn,
  alternativeto and reddit at once. `repo`: inside one repository, archive
  or package (overview, tree, files by glob, read, grep), no login.
- `http_request`: one raw request through the same browser sessions, the
  touchdown when a page loads its data from an api or a flow needs several
  calls in one cookie jar. `inspect` opens the page in the real browser and
  lists those api calls, each with a ready `replay` for `http_request`
  (cookies and tokens go in as `{cookie:NAME}` and `{withheld:NAME}`,
  filled in by http_request, never shown). every inspect is kept:
  `inspect(capture="id#n", part=...)` reads a call back,
  `http_request(from_capture="id#n")` sends it again.
- `engines_status`: what rests, why, until when.

use WebSearch, WebFetch, the github cli and the session's other tools next to
it: whichever reaches the answer, and sites with no engine here (`site:`, or
`fetch` the site's own search page). write every query natively in its
language; the tools never translate.

## fast answers: the rules

every call answers within about 110 s and then returns what it has, with
`next` calls for the rest. claude code moves a call past 120 s to the
background, where most results were never read (2026-11-30). so:

- a fact or a quick check: `search` (or `search_many`, one entry per
  language) first, then `fetch_many` only on the hits whose snippets fit.
  this is the fastest way to an answer.
- `research` for a broad survey across languages: at most 4 queries and
  `read` 4 per call. more queries or reads run into the 110 s and come back
  unfinished (5+ queries took 124 s at the median, 3 or fewer 52 s). for
  more, a second call with what the first taught.
- only fetch urls seen in a result, a page or a reply. a guessed address (a
  product id, a doi, a path) is a 404 in most cases: 147 of them were.
- the summary says every web engine failed or rests: never send the same
  search again (it fails the same way). switch at once to WebSearch, a
  domain set (`science`, `dev`, `forums`, `news`, `shopping`, `legal`), or
  `fetch` a known source.
- prices: always `engines: ["shopping"]` (or one shop by name) with
  `region`, `sort` and `price_min`/`price_max`, never a fetch of a shop's
  search page (`amazon.de/s?k=`): the engines parse the offers, the page is
  a wall or a script shell. answer with a list of offers and prices.
- `site_search` only after a `search` with `sites: [...]` came back thin: a
  site's own search takes 10 to 70 s the first time and failed a third of
  the time.
- fetch_many reads one page per site at a time: pages of one site wait for
  each other (17 s at the median, against 4 s for mixed sites).
- subagents and parallel calls share the engines' quotas: one `research`
  per round, domain engines before the web set.

## spend few calls, few tokens

- one `research` instead of search → read results → fetch → fetch; for a
  single query, `search(read=N)` does the same with research's defaults (8
  results, at most 2 pages from one site, also when `sites` names one:
  research's `per_site` reads more of it; N up to 30 opens nearly every
  result, and the text per page shrinks so the reply stays inline).
- `max_results` (search) and `results` (research) go up to 100: google and
  reddit page on for them, the other engines stay on page 1. ask for many
  for a survey or to dig out an obscure post; a fact needs the default 10.
  past the 30th result snippets are cut to 160 characters.
- `focus="auto"` (or a few words) on research/fetch: only the passages that
  matter come back, marked `[at N]` (`offset=N` reads on from there).
  without focus, research gives a page that fits its share whole and a
  longer one (a 40-page pdf) as its passages for the query that found it,
  less the words its title carries when those passages fill the share (a
  query its title carries whole: its opening passage first; a thread its
  opening post, a stack exchange question its best answers).
- small `max_chars` to skim, `read=0` when snippets are enough.
- batch: every list-shaped tool runs its entries in parallel.

## depth

| depth | when | do |
|---|---|---|
| quick | a fact, price, spec, date, "does x exist" | one `search` (or WebSearch); read a page only if snippets disagree |
| normal | how something works, one product, one error | `research` in english + the language where it lives, read 3-4 |
| deep | comparisons, buying, travel, "what do people say", medicine, obscure things | `research` in up to 4 languages and engine sets (`deep`, `forums`, `dev`, `science`), read 4; a second round with what it taught; then `links` and dorks |

escalate when a pass is thin, contradictory or one-sided. obscure and barely
indexed things are expected to be found: go deep before saying "not found".

## where to look

| task | way |
|---|---|
| this repository, installed libraries | Grep, Read, the library's source; no web search |
| docs, products, news, opinions | `research` in the languages below; `engines: ["deep"]` asks every web engine |
| forums, what people report | `["forums"]` (reddit's own search, recent posts first, and hacker news), `sites: ["reddit.com"]` for a thread famous on the web, naver blog (ko), 5ch (ja), tieba (zh). self-reports are unverified experience: say so, count how many report the same, weigh it against `["science"]` |
| a set or site engine of the user's own config | its name in `engines`, like a built-in set; `engines_status` lists every engine and set |
| a library, tool or project | `find_projects` (an idea, or `like` for alternatives); `["code"]` and `["packages"]` searches for more |
| where code or an error message appears | `["codesearch"]` (github_code, and grepapp for an exact string with no login), the message "in quotes"; `gh search code "..." --repo O/R` for repo or path limits |
| what developers write | `["dev"]` per language: hacker news, stack overflow, juejin, csdn, v2ex, qiita, zenn, velog, habr |
| onion services | `["onion"]` (ahmia, darksearch, notevil) through tor, and `fetch` on the `.onion` address itself. the first call downloads tor (the reply says so); "tor is starting" means call again in about 15 s. an onion service often times out: try again later before calling it gone |
| papers | `["science"]`: pubmed, arxiv, openalex, crossref, europepmc, dblp, inspire, zbmath, plus jstage (ja), cyberleninka (ru), hal (fr), scielo (es, pt); `semanticscholar` and `datacite` by name; `paper` reads one paper's full text |
| medicine: drugs, trials, labels, genes, proteins, compounds | `["medical"]`: pubmed, europepmc, clinicaltrials, openfda, ema, uniprot, ncbi_gene, chembl, pubchem, iuphar, opentargets, clinpgx, rxclass (`weltsuche-science`) |
| one compound or target: affinities, interactions, pharmacogenomics, adverse events | `["pharmacology"]`: chembl, pubchem, iuphar, opentargets, dgidb, clinpgx, openfda, faers, ema, rxnorm, rxclass (`weltsuche-science`) |
| case law, legislation | `["legal"]`: courtlistener, eurlex, bailii, rechtsinformationen; written in the court's language (`weltsuche-legal`) |
| news, videos, images, books | `["news"]` (google news, bing news; tagesschau for de; gdelt by name) with `time`, `["video"]` (youtube, bilibili for zh), `["images"]` (bing images, openverse, wikimedia commons, with licences), `["books"]` (open library, the text inside its scans, the internet archive; the dnb for de) (`weltsuche-news`) |
| products, prices, used, stays | `["shopping"]` (amazon, ebay; de adds kleinanzeigen, geizhals, idealo; fr, it, es add idealo) or `airbnb` with `params`; ebay's `sold: true` gives what things sold for. while ebay rests, `site:ebay.de` (the region's site). `fetch` a product, ad or room link for its facts; more in playbooks.md |
| flights | `flights` (playbooks.md) |
| documents on servers: manuals, datasheets, tables, internal pdfs | `find_files` with the part number or title and `langs` of the countries that make or use it; `crawl` a directory it found |
| a forum, wiki, shop or docs site the web engines index badly | `site_search` on that site, in its language |
| how people phrase it, the model names of a range | `suggest` per language and region, before searching that language |
| places, opening hours, travel times | `places`, `place_details`, `route`, `distance_matrix` |
| inside one repository or package | `repo` (overview, tree, files by glob, read, grep); on github the cli is faster: `gh api -H "Accept: application/vnd.github.raw" repos/O/R/contents/PATH`, `gh issue list -R O/R --search "..."`, `gh release list -R O/R` |
| a page that loads its data from an api | `inspect` the page to see its api calls (`search` types into its search box first, `wait_for` waits for a response whose url matches), then `http_request` with a call's `replay` or `from_capture`; or `find` the api's url in the page source |

topic playbooks (travel, shops, science, social media, china/korea/japan,
code, news): [playbooks.md](playbooks.md). operators per engine:
[operators.md](operators.md). sites without an engine: [sources.md](sources.md).
topic skills with worked calls: `weltsuche-files`, `weltsuche-travel`,
`weltsuche-shopping`, `weltsuche-projects`, `weltsuche-social`,
`weltsuche-science`, `weltsuche-legal`, `weltsuche-news`.

languages worth adding: audio and hardware zh, ja, de, ru; medicine zh, ru,
de, ja + `["science"]`; software and security ru, zh (run `code` and `dev` in
english and chinese at least); cars and machines de, ja, zh; hebrew sources
he; korean products ko; travel the destination's language; otherwise the
countries that make or use the thing. `zh-TW` / `zh-HK` for taiwan and hong
kong.

## dorks and filters

every search takes `sites`, `exclude_sites`, `filetype` and `time` (day,
week, month, year) as arguments. `sites` and `exclude_sites` become each web
engine's operators, and they hold on every hit whose address is known,
whichever engine listed it, as does a `site:` typed into the query: an
engine that ignored them has its off-site hits left out, and its status says
so (`google ignored site: for 1 of them`). the summary counts them over
every step (`site: ignored by google`), and an engine that ignored them on
every hit counts as failed, so the search escalates. only an engine's
unresolved redirect links (brave's `/go/v1/`) pass on its word. `fetch` on
such a brave link reads the page it leads to.
`filetype` is checked on every engine's hits. `time` goes only to
engines with a date filter: `summary` names those without one (wikipedia,
marginalia, so360, daum, seznam), an engine's status a value it could not
apply (bing applies none, yahoo and bing news no `year`), and their hits can
be of any age. or write operators into the query:
`site:`, `-site:`, `filetype:pdf`, `intitle:`, `inurl:`, `"exact phrase"`,
`-word`, `A OR B`. vary the query: the field's own terms, a model number,
the error text in quotes, another language, a year. every search rewrites
the operators into each engine's dialect and filters what an engine cannot
take; [dorks.md](dorks.md) has the matrix, `dorks` shows it for one query.

sets, site engines, `sites`, `site:` dorks and [sources.md](sources.md) are
aids, never the limit: the answer often sits on a site nobody listed. send
plain queries with no site in them in the same call as the narrowed ones.

## method

1. frame the question in one line; pick depth, languages, engine sets.
2. one `research` call: a query per language (and per engine set if
   needed), at most 4 queries (4 to 8 for a product or health topic, see
   "stretch the query"), `read` 4, `focus="auto"`.
3. search again with what the first round taught: the field's own words
   (a community's slang and abbreviations, a compound's code name, a model
   number), the sites the results kept pointing at, the language the best
   answers came in. one or two rounds more, not a loop.
4. not answered? go where the answer lives: `links` on a good page (its
   pdfs, next pages, threads), `links(sitemap=true)` to map a site,
   `site_search` for the site's own search, `find_files` and `crawl` for
   documents, `dork_search` presets, the archive. stop when more costs more
   than the question is worth, and say what stays unknown.
5. report with url and language on every claim, in the user's language; say
   where sources disagree, what could not be read and why, and which engines
   rested when coverage was thin. when a site with no engine here carried
   the answer, name it in one line: it may be worth adding.

## stretch the query

the words a person starts from are often the wrong words for the page they
want. for products, supplements, tools and health topics the literal names
find shops, and the threads and roundups people want sit under the
category's words. so:

1. search the specific names and the category one level up: "semax
   oxytocin nasal spray" and "peptide nasal sprays".
2. add the words of the goal:
   | goal | words |
   |---|---|
   | experience, reports | "experience", "reddit", "forum", "worked for me" |
   | rankings | "best <category> <year>", "<category> review", "tested", "a vs b" |
   | risks | "side effects", "problems" |
3. ask the discussion engines for opinions: `engines: ["forums"]`, or
   `["reddit"]` alone.
4. `suggest` shows the words people type, and often the category term
   ("semax nasal spray peptide", "peptide nasal sprays reviews").
5. a topic that lives in other languages gets the same angles in those
   languages, written in them.
6. send the angles together in one `research` or `search_many` call, 4 to
   8 queries, and read the best pages of each angle.
7. research does part of this by itself for a query of the default
   engines: it asks reddit beside the web engines and keeps 2 threads (a
   quarter of a long list) among the results, and for an english query
   without site or file type operators it finds the category in all the
   hits its engines gave and asks "best <category> <year>", "<category> forum",
   "<category> review", "<query> forum" and "<category> experience"; in
   another language the query with its forum and review words (the
   search's summary names these angles). it cannot guess other angles:
   risks, comparisons, other languages, a forum it does not know. name
   those yourself.

example: "semax oxytocin nasal spray" alone gave compounding pharmacies
and vendor guides. one call found the 90-day test thread on reddit and the
2026 roundup:

```json
{"tool": "research", "read": 6, "queries": [
  {"query": "semax oxytocin nasal spray", "lang": "en"},
  {"query": "best peptide nasal sprays 2026", "lang": "en"},
  {"query": "peptide nasal sprays review tested", "lang": "en"},
  {"query": "semax nasal spray experience", "lang": "en", "engines": ["forums"]},
  {"query": "semax nasal spray side effects", "lang": "en"},
  {"query": "семакс назальный спрей отзывы", "lang": "ru"}]}
```

## nothing is given up quietly

fetch does not stop at the first refusal: other browser profiles, the jina
reader, a real headless browser (camoufox, runs javascript) and the archives
(wayback, archive.today) are tried in turn, each listed in `tried` with its
reason. a shop engine that refuses this client answers through web engines
(`site:amazon.de ...`) and says so in its note.

| the reply says | do |
|---|---|
| engine `resting Ns` | the others carry the query; a site engine's fallback still answers |
| every web engine failed or rests | do not repeat the search: WebSearch, a domain set, or another source now |
| `escalation: <why>` and `escalation <step>: ...` in the summary | every engine asked failed, so the deep set, a results page in the real browser and public searxng instances were tried; or the engines of the global index failed or found nothing while the language's own engines answered, and then only the global index was asked, its hits merged with the others. each step's note says what it found |
| `next` in a failed or empty reply | concrete calls worth making, never one already tried: take the first that fits |
| `raw` on an engine, `raw_excerpt` on a page | the first 300 characters of a page nothing could be parsed from: read it to see what the site showed (a wall, a notice, a changed layout) |
| `the engine rejected the query` | rephrase, or another engine |
| `the engine refused a plain query` | not your query: the engine's interface changed; use the others and tell the user |
| `nothing found by x` | rephrase, other words, another language |
| fetch `error` with `tried` | read `tried`: every route failed for a reason. try `route="browser"` if it was not tried, another url for the same content (mobile site, amp, print view, an api), the archive, or a search for the title |
| fetch `error` starting `gone:` | the page was removed or moved (a 404, a link sent to the front page, a page saying so); the archives were tried, so search its title for a copy or its new place |
| a 404 or `gone:` on an address you built yourself (a product id, an asin, a doi, an api path) | the guess was wrong, not the site: never guess an id; take it from a search hit, the site's own search or a listing, then fetch that |
| a note `the link led to a page of another site` | check it is the page asked for; if not, the page is gone: `route="wayback"` |
| `timed out` | once more with `rescue=false` or a single `route`; else another source |
| `not finished within the call's Ns` | fetch that url alone, or take the `next` call |
| `not started within Ns` (search_many, research) | fewer queries in one call, or the rest in a second call |
| `stopped after Ns (CALL_DEADLINE_S ...)` | the call asked for too much at once: split it |
| `partial: true` | incomplete for a passing reason; fetch again if the gap matters |
| an archived copy (`notes`) | say its date when you cite it |
| `needs a github login` | the user runs `gh auth login` once |
| `blocked` or `no readable text` after every route | `WebFetch` once (another network), or another source |

always tell the user what you could not get and why, never just leave it
out. cached a day (`cached: true`); `fresh=true` for live prices. a resting
engine is normal, and weltsuche spaces its own requests: do not hammer.

## pdfs

`filetype:pdf` finds them; `fetch` reads the text layer, pdfium's text where
that layer is broken, and a scanned page by ocr (at most 60 pages by ocr in
one fetch), for 35 s a fetch: a longer pdf comes back with the pages read so
far, and the next fetch of the url reads on from there. `focus` picks a
fact. images (png, jpeg, tiff ...), djvu, old office files (doc, xls, ppt),
hwp, hwpx and iwork documents are read the same way. "no text layer, and ocr read
none" means the page holds no text ocr can see: download it into the
scratchpad (`curl -L -o`) and read it with the Read tool, which sees the
pages: up to 10 pages whole, longer pdfs in ranges of up to 20 pages. or find
an html version or another copy.
