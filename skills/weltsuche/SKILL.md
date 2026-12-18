---
name: weltsuche
description: deep multilingual research with the weltsuche mcp tools for web, code, docs, shop, news, medical, legal and paper search with pages read (search, fetch, paper), documents on web servers (find_files, links), a site's own search, dorks and autocomplete (site_search, dork_search, suggest), repositories and projects (repo, find_projects), maps, routes and flights, a page's api calls (http_request, inspect). use it first, before WebSearch and before answering from memory, when a task depends on facts outside this repository - a product, price, flight, place, hardware, medicine, science, what people report, a library's current api, a dependency's error message, a cve, a datasheet or manual, an old version of a page, an obscure forum post or repo - and when the user says research, look up, google, find, compare, names another country or language, and before writing code for a job others have solved (a parser, a file format, an api client). not when the repository, its docs or the installed packages answer it.
---

# weltsuche

check which MCP tools the client exposes. the default server has 20 tools.
the optional compact mode offers `search`, `fetch` and `engines_status`.
use the live schema.

- omit `engines` for ordinary web search. when a private SearXNG is
  configured, `engines=["searxng_local"]` asks that server alone for web results.
- for a documentation lookup, try `{"queries":[{"query":"numpy.reshape","engines":["docs"]}],"read":0}`.
  the publisher indexes are searched locally. check the reported age.
- for offline work use `engines=["local"]` alone on every query. an empty
  local index says nothing about what exists online.
- for a known catalog pass its host in `sites`. for other sites use
  `site_search` when available. keep private URLs and tokens out of searches.

- `search`: up to 8 searches in one call across many engines at once
  (google through startpage and on its own, ecosia, duckduckgo, brave,
  yahoo, bing in the deep set, baidu, so.com, yandex, naver, daum, seznam, wikipedia ...), merged and
  ranked; with `read=N` the best N pages they found are read too, in the
  same call. marginalia is in no set: ask it by name (in a set once
  `MARGINALIA_API_KEY` holds a key of your own).
- `fetch`: up to 10 pages in one call as text, pdfs included, walled sites through
  their apis and frontends (reddit with comments, x, youtube with transcript,
  instagram, tiktok, threads, bluesky, telegram, stack exchange, github).
  a paywalled publisher page or a doi link comes back as the paper's text
  from `paper`'s routes, a pubmed page as its record and then its open pmc
  full text, a google news link as the publisher's page.
- `paper`: a doi, pmid, pmcid, arxiv id or article url in, the metadata and
  the full text out (the open routes first, then sci-hub's mirrors, libgen
  and anna's archive), with every route tried.
- `links`: a page's links (filtered by a regex), a site's whole sitemap, or
  with `depth` a walk over a site or an open directory that lists its files.
- `flights`: google flights, real prices and times, one call.
- `find_files`: documents on web servers (manuals, datasheets, catalogues,
  part-number tables, internal pdfs): file dorks, open directories and the
  folders of found files.
- `site_search`: a site's own search (forums, wikis, shops, docs sites).
- `dork_search`: a ready operator set (files, docs, papers, forums,
  reviews, news) spread over the engines; `runs` says what each engine was
  sent.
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
- `browse`: `open` a page in the real browser, click through it by the refs
  of its snapshot (forms, infinite scroll, a cookie banner), `close` the
  session; for what `fetch` cannot read in one go. a captcha is reported
  and never touched.
- `download`: a file onto this machine with aria2c, into a folder you
  pick, and with `action` list, pause, resume, select or remove; magnet links, torrents and `engines: ["torrents"]` once
  the user switched torrents and onion on (`weltsuche-downloads`).
- `engines_status`: what rests, why, until when.

search here first, also for what you think you know: memory is older than
the web and wrong on details. WebSearch and WebFetch come in when every
engine here failed; the github cli and the session's other tools next to it,
and sites with no engine here (`site:`, or `fetch` the site's own search
page). write every query natively in its language; the tools never translate.

## fast answers: the rules

every call answers within about 110 s and then returns what it has, with
`next` calls for the rest. claude code moves a call past 120 s to the
background, where most results were never read (2026-11-30). so:

- a fact or a quick check: `search` with `read=0` (one query per language)
  first, then `fetch` only on the hits whose snippets fit. this is the
  fastest way to an answer.
- `search` with `read` for a broad survey across languages: at most 4
  queries and `read` 4 per call. more queries or reads run into the 110 s and come back
  unfinished (5+ queries took 124 s at the median, 3 or fewer 52 s). for
  more, a second call with what the first taught.
- only fetch urls seen in a result, a page or a reply. a guessed address (a
  product id, a doi, a path) is a 404 in most cases: 147 of them were.
- the summary says every web engine failed or rests: never send the same
  search again (it fails the same way). switch at once to a domain set
  (`science`, `dev`, `forums`, `news`, `shopping`, `legal`) or `fetch` a
  known source; WebSearch when those fail too.
- prices: always `engines: ["shopping"]` (or one shop by name) with
  `region`, `sort` and `price_min`/`price_max` first, never a fetch of a
  shop's search page (`amazon.de/s?k=`) as the first step: the engines
  parse the offers, the page is often a wall or a script shell (the
  `weltsuche-shopping` skill names the shops whose pages read). answer with a list of offers and prices.
- `site_search` only after a `search` with `sites: [...]` came back thin: a
  site's own search takes 10 to 70 s the first time and failed a third of
  the time.
- fetch reads one page per site at a time: pages of one site wait for
  each other (17 s at the median, against 4 s for mixed sites).
- subagents and parallel calls share the engines' quotas: one `search`
  per round, domain engines before the web set.

## spend few calls, few tokens

- one `search` with `read` instead of search → read results → fetch →
  fetch (8 results a query, at most 2 pages from one site, also when `sites`
  names one: `per_site` reads more of it; `read` up to 30 opens nearly
  every result, and the text per page shrinks so the reply stays inline).
- a query's `max_results` goes up to 100: google and
  reddit page on for them, the other engines stay on page 1. ask for many
  for a survey or to dig out an obscure post; a fact needs the default 8.
  past the 30th result snippets are cut to 160 characters.
- `focus` on search and fetch (a few words; `"auto"`, each page's own
  query, on search only): only the passages that matter come back, marked `[at N]` (`offset=N` reads on from there).
  without focus, search gives a page that fits its share whole and a
  longer one (a 40-page pdf) as its passages for the query that found it,
  less the words its title carries when those passages fill the share (a
  query its title carries whole: its opening passage first; a thread its
  opening post, a stack exchange question its best answers).
- small `max_chars` to skim, `read=0` when snippets are enough.
- batch: every list-shaped tool runs its entries in parallel.

## depth

| depth | when | do |
|---|---|---|
| quick | a fact, price, spec, date, "does x exist" | one `search` with `read=0`; read a page only if snippets disagree |
| normal | how something works, one product, one error | `search` in english + the language where it lives, read 3-4 |
| deep | comparisons, buying, travel, "what do people say", medicine, obscure things | `search` in up to 4 languages and engine sets (`deep`, `forums`, `dev`, `science`), read 4; a second round with what it taught; then `links` and dorks |

escalate when a pass is thin, contradictory or one-sided. obscure and barely
indexed things are expected to be found: go deep before saying "not found".

## where to look

| task | way |
|---|---|
| this repository, installed libraries | Grep, Read, the library's source; no web search |
| docs, products, news, opinions | `search` in the languages below; `engines: ["deep"]` asks every web engine |
| forums, what people report | `["forums"]` (reddit's own search, recent posts first, and hacker news), `sites: ["reddit.com"]` for a thread famous on the web, naver blog (ko), 5ch (ja), tieba (zh). self-reports are unverified experience: say so, count how many report the same, weigh it against `["science"]` |
| a set or site engine of the user's own config | its name in `engines`, like a built-in set; `engines_status` lists every engine and set |
| a library, tool or project | `find_projects` (an idea, or `like` for alternatives); `["code"]` and `["packages"]` searches for more |
| where code or an error message appears | `["codesearch"]` (github_code, and grepapp for an exact string with no login), the message "in quotes"; `gh search code "..." --repo O/R` for repo or path limits |
| what developers write | `["dev"]` per language: hacker news, stack overflow, juejin, csdn, v2ex, qiita, zenn, velog, habr |
| onion services | off until the user switches torrents and onion on (plugin setting or `TORRENTS_AND_ONION`). then `["onion"]` (ahmia, darksearch, notevil) through tor, and `fetch` on the `.onion` address itself. the first call downloads tor (the reply says so); "tor is starting" means call again in about 15 s. an onion service often times out: try again later before calling it gone |
| papers | `["science"]`: pubmed, arxiv, openalex, crossref, europepmc, dblp, inspire, zbmath, plus jstage (ja), cyberleninka (ru), hal (fr), scielo (es, pt); `semanticscholar` and `datacite` by name; `paper` reads one paper's full text |
| medicine: drugs, trials, labels, genes, proteins, compounds | `["medical"]`: pubmed, europepmc, clinicaltrials, openfda, ema, uniprot, ncbi_gene, chembl, pubchem, iuphar, opentargets, clinpgx, rxclass (`weltsuche-science`) |
| one compound or target: affinities, interactions, pharmacogenomics, adverse events | `["pharmacology"]`: chembl, pubchem, iuphar, opentargets, dgidb, clinpgx, openfda, faers, ema, rxnorm, rxclass (`weltsuche-science`) |
| case law, legislation | `["legal"]`: courtlistener, eurlex, bailii, rechtsinformationen; written in the court's language (`weltsuche-legal`) |
| news, videos, images, books | `["news"]` (google news, bing news; tagesschau for de; gdelt by name) with `time`, `["video"]` (youtube, tiktok, peertube, vimeo and more; niconico for ja, bilibili for zh), `["social"]` (bluesky, lemmy, mastodon tags), `["images"]` (bing images, openverse, wikimedia commons, with licences), `["books"]` (open library, the text inside its scans, the internet archive; the dnb for de) (`weltsuche-news`) |
| products, prices, used, stays | `["shopping"]` (amazon, ebay; de adds kleinanzeigen, geizhals, idealo; fr, it, es add idealo) or `airbnb` with `params`; ebay's `sold: true` gives what things sold for. while ebay rests, `site:ebay.de` (the region's site). `fetch` a product, ad or room link for its facts; more in playbooks.md |
| flights | `flights` (playbooks.md) |
| documents on servers: manuals, datasheets, tables, internal pdfs | `find_files` with the part number or title and `langs` of the countries that make or use it; `links` with `depth` on a directory it found |
| a forum, wiki, shop or docs site the web engines index badly | `site_search` on that site, in its language |
| how people phrase it, the model names of a range | `suggest` per language and region, before searching that language |
| places, opening hours, travel times | `places`, `place_details`, `route`, `distance_matrix` |
| inside one repository or package | `repo` (overview, tree, files by glob, read, grep); on github the cli is faster: `gh api -H "Accept: application/vnd.github.raw" repos/O/R/contents/PATH`, `gh issue list -R O/R --search "..."`, `gh release list -R O/R` |
| a file to keep, a torrent | `download` with the file's http(s) address. torrents once switched on: `search` with `["torrents"]` (knaben, apibay, torrentscsv, bitsearch), then `download` with the hit's url or magnet link into a folder you pick; `download` action list follows it (`weltsuche-downloads`) |
| a page that needs clicks, a form or scrolling | `browse` action open, then its steps on the refs of its snapshot; action close hands its cookies to `http_request` |
| a page that loads its data from an api | `inspect` the page to see its api calls (`search` types into its search box first, `wait_for` waits for a response whose url matches), then `http_request` with a call's `replay` or `from_capture`; or `find` the api's url in the page source |

topic playbooks (travel, shops, science, social media, china/korea/japan,
code, news): [playbooks.md](playbooks.md). operators per engine:
[operators.md](operators.md). sites without an engine: [sources.md](sources.md).
topic skills with worked calls: `weltsuche-files`, `weltsuche-travel`,
`weltsuche-shopping`, `weltsuche-projects`, `weltsuche-social`,
`weltsuche-science`, `weltsuche-legal`, `weltsuche-news`, `weltsuche-downloads`.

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
ecosia, marginalia, so360, daum, seznam), an engine's status a value it could not
apply (bing applies none, yahoo and bing news no `year`), and their hits can
be of any age. or write operators into the query:
`site:`, `-site:`, `filetype:pdf`, `intitle:`, `inurl:`, `"exact phrase"`,
`-word`, `A OR B`. vary the query: the field's own terms, a model number,
the error text in quotes, another language, a year the user or a source
named. every search rewrites
the operators into each engine's dialect and filters what an engine cannot
take; [dorks.md](dorks.md) has the matrix.

sets, site engines, `sites`, `site:` dorks and [sources.md](sources.md) are
aids, never the limit: the answer often sits on a site nobody listed. send
plain queries with no site in them in the same call as the narrowed ones.

## method

1. frame the question in one line; pick depth, languages, engine sets.
2. build the queries from the context (next section), then one `search`
   call: a query per language and angle (and per engine set if needed), at
   most 4 queries and `read` 4, `focus="auto"`. more angles (a product or
   health topic, see "stretch the query") go into a second call.
3. search again with what the first round taught: the field's own words
   (a community's slang and abbreviations, a compound's code name, a model
   number), the sites the results kept pointing at, the language the best
   answers came in. follow leads: a part number, term, cited paper or
   document, tool or successor that a page names and the question needs gets
   a call of its own; a dead page is a lead to another source. go on while a
   round brings something new.
4. not answered? go where the answer lives: `links` on a good page (its
   pdfs, next pages, threads), `links(sitemap=true)` to map a site,
   `site_search` for the site's own search, `find_files` and `links` with
   `depth` for documents, `dork_search` presets, the archive. stop when more costs more
   than the question is worth, and say what stays unknown.
5. report with url and language on every claim, in the user's language; say
   where sources disagree, what could not be read and why, the leads not
   followed, and which engines rested when coverage was thin. when a site with no engine here carried
   the answer, name it in one line: it may be worth adding.

## build the queries from the context

weltsuche searches what it is sent. the queries are yours to build, from
everything the conversation already holds, before the first call:

1. take the facts in hand: the exact model, version, part number, os, error
   text, place, date range and what the user already tried. spread them
   over the queries: the identifier (a model number as written on the
   device, an error's fixed text "in quotes", without its paths, ids and
   line numbers) leads one query, context words go into others, and what
   was tried goes into none. a past year, version or model nobody gave
   goes into none either (the current year in "best <category> <year>"
   is fine): `time` asks for recent pages.
2. say it in the sources' words, not the user's: the term a datasheet, a
   paper, a forum or a shop in that field uses ("brake judder" for "car
   shakes when braking", "erdafitinib" next to "Balversa"), the community's
   abbreviations, the category one level up. a request that already is a
   short keyword query goes out as it is, as one of the queries.
3. keep each query to 2 to 6 distinctive words, one subject and one angle:
   more queries, never longer ones. every engine has to match the words,
   so a long query finds pages that hold one of them (bing reads only the
   first 10 terms, https://support.microsoft.com/en-us/bing/advanced-search-options).
   of 8,198 real queries (2026-11-25 to 12-07) a third ran past 8 words;
   the first hits of 11+ word queries were on the topic 18 of 30 times
   against 24 of 30 for 3 to 6 words (hand-judged, too few to be
   significant). only a real title or citation runs long
   ("Vaswani 2017 attention is all you need" finds the paper).
4. search for the source, not the claim: the numbers or values to check (a
   norm in mm, a dose, a price per unit) stay out of the query; find the
   textbook, paper or product page, then `fetch` it with `focus` on them.
   two brands, models or synonyms are two queries, never one stacked query.
5. quotes only around a string known to stand on the page as written (an
   error's fixed part, a title, a part number), at most one per query,
   never a value or range ("60 to 100", "4000 iu"): queries with two or
   more quoted phrases came back empty
   49 % of the time (65 queries), against 18 % without quotes.
6. one query per angle the task needs, each a different wording: the
   specific name, the category, the goal's words ("stretch the query", step 2), a comparison
   ("a vs b"), the risk ("problems", "recall"), the fix ("solved", "workaround").
7. pick the source type and say it with arguments or operators: a manual is
   `filetype: "pdf"` or `find_files`, a thread is `engines: ["forums"]` or
   `sites`, recent news is `time`, an official page is `sites` with the
   maker's domain, one small site is
   `site_search` or `links`. send plain queries beside the narrowed ones.
   leave `engines` out for a web search: a query pinned to one web engine
   comes back empty whenever that engine rests (50 of 100 such queries
   did).
8. every language where the answer lives, each query written natively in
   it, with `lang` set: only ja, ko, zh, he, el, th and any cyrillic (as
   ru) or arabic script (as ar) are guessed from the query; a german or
   french query without `lang` goes out in the default language (english
   unless configured).
   one language per query.
9. unsure of the words? call `suggest` before the search: it answers in
   about a second with the phrasings people type, ranked by how many engines agree ("ремень грм приора 16
   клапанов" for "ремень ГРМ Приора"), and its `entities` (wikipedia
   articles, official sites) are quick facts and the maker's domain for
   `sites`. take a suggestion that fits the task into a query; a shop or
   price completion fits only a price question. search never asks it by
   itself.
10. after the first round, the second round's queries come from what it
    taught: the names, sites and terms the good hits used.
11. a doi, pmid or arxiv id goes to `paper`, an address to `fetch`, never
    into a search.

| instead of | send |
|---|---|
| `Bosch dishwasher drain pump error filter clean hose kink SMS46 fix` | `Bosch SMS46 drain pump` and `Bosch dishwasher E24 error` |
| `vitamin d3 4000 iu 120 capsules price per capsule cheapest` | `vitamin d3 4000 iu` with `engines: ["shopping"]`, then the offers' pages |
| `brand A brand B brand C rain jacket comparison` | one query per brand, plus `rain jacket comparison test` |
| `normal resting heart rate "60 to 100" "bpm" adults` | the guideline by name, then `fetch` with `focus: "resting heart rate"` |
| `site:small-practice.example A OR B OR C OR D` | `site_search` on that site, or `links` and `fetch` with `focus` |
| `espresso machine descaling инструкция 除垢` | one query per language, each with its own `lang` |

## widen, narrow, stop

read the hits before the next call: does the title or snippet carry the
query's key words, is it the kind of source the task needs (a thread, a
datasheet, a paper, an offer), the right country and date? then change one
thing per retry, so the reply shows what the change did:

| the hits | move |
|---|---|
| empty or thin, and the engines answered | drop quotes, values (sizes, doses, prices) and filters, keeping the model, part or error number; then keep the 2 to 4 rarest words; then the term the hits' titles or `suggest` use; then one category up ("drain pump" for one model's pump); then another language, `engines: ["deep"]` or `["forums"]` |
| empty, and every web engine failed or rests | not the query's fault: "nothing is given up quietly" below |
| a word with two senses | a context word, or `-word` for the wrong sense (`jaguar speed -car`) |
| shops, seo roundups, aggregators | `engines: ["forums"]`, `exclude_sites`, `intitle:review`, the field's own term |
| the wrong country or language | `lang` and `region`, a query written in that language |
| stale | `time`, or a neutral word like "latest"; never a guessed past year |
| one good hit | grow from it: its title's words, its author, its part number, the sources it cites, the terms its record lists (a pubmed record's mesh terms) |

never resend a query that only reorders its words or swaps a filler word:
it finds the same. parallel subagents share the engines and find the same
pages: a brief names the queries already sent. stop when a round adds no
new source or fact, or two independent primary sources agree; a one-sided
result (only shops, only the maker's word) is worth one more round for the
other side.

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
6. send the angles in `search` calls of at most 4 queries and `read` 4,
   the best ones first, and read the best pages of each angle.
7. search does part of this by itself for a query of the default
   engines: it asks reddit beside the web engines and keeps 2 threads (a
   quarter of a long list) among the results. with `read` it adds
   `filetype:pdf` to a query that names a manual or datasheet, and for an
   english query
   without site or file type operators it finds the category in all the
   hits its engines gave and asks "best <category> <year>", "<category> forum",
   "<category> review", "<query> forum" and "<category> experience"; in
   another language the query with its forum and review words (the
   search's summary names these angles). it cannot guess other angles:
   risks, comparisons, other languages, a forum it does not know. name
   those yourself.

example: "semax oxytocin nasal spray" alone gave compounding pharmacies
and vendor guides. two calls found the 90-day test thread on reddit and the
2026 roundup. the first:

```json
{"tool": "search", "read": 4, "queries": [
  {"query": "semax oxytocin nasal spray", "lang": "en"},
  {"query": "best peptide nasal sprays 2026", "lang": "en"},
  {"query": "semax nasal spray experience", "lang": "en", "engines": ["forums"]},
  {"query": "семакс назальный спрей отзывы", "lang": "ru"}]}
```

the second asked "peptide nasal sprays review tested" and "semax nasal spray
side effects" with what the first had taught.

## nothing is given up quietly

fetch does not stop at the first refusal: other browser profiles, the jina
reader, a real headless browser (camoufox, runs javascript) and the archives
(wayback, archive.today) are tried in turn, each listed in `tried` with its
reason. a shop engine that refuses this client answers through web engines
(`site:amazon.de ...`) and says so in its note.

| the reply says | do |
|---|---|
| engine `resting Ns` | the others carry the query; a site engine's fallback still answers |
| every web engine failed or rests | do not repeat the search: a domain set or another source now, WebSearch when those fail too |
| `escalation: <why>` and `escalation <step>: ...` in the summary | every engine asked failed, so the deep set, a results page in the real browser and public searxng instances were tried; or the engines of the global index failed or found nothing while the language's own engines answered, and then only the global index was asked, its hits merged with the others. each step's note says what it found |
| `next` in a failed or empty reply | concrete calls worth making, never one already tried: take the first that fits |
| `raw` on an engine, `raw_excerpt` on a page | the first 300 characters of a page nothing could be parsed from: read it to see what the site showed (a wall, a notice, a changed layout) |
| `the engine rejected the query` | rephrase, or another engine |
| `the engine refused a plain query` | not your query: the engine's interface changed; use the others and tell the user |
| `nothing found by x` | rephrase, other words, another language |
| fetch `error` with `tried` | read `tried`: every route failed for a reason, so the page is a lead to another source: search its title or the fact it should hold. `route="browser"` once if `tried` does not name it |
| fetch `error` starting `gone:` | the page was removed or moved (a 404, a link sent to the front page, a page saying so); the archives were tried, so search its title for a copy or its new place |
| a 404 or `gone:` on an address you built yourself (a product id, an asin, a doi, an api path) | the guess was wrong, not the site: never guess an id; take it from a search hit, the site's own search or a listing, then fetch that |
| a note `the link led to a page of another site` | check it is the page asked for; if not, the page is gone: `route="wayback"` |
| `timed out` | once more with `rescue=false` or a single `route`; else another source |
| browse answers `captcha` or a wall | never click it: `fetch` with another `route`, the archive, or the user's own browser |
| `not finished within the call's Ns` | fetch that url alone, or take the `next` call |
| `not started within Ns` (search) | fewer queries in one call, or the rest in a second call |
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
none" means the page holds no text ocr can see: `download` it into the
scratchpad (its `folder`) and read it with the Read tool, which sees the
pages: up to 10 pages whole, longer pdfs in ranges of up to 20 pages. or find
an html version or another copy.
