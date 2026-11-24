---
name: weltsuche
description: deep multilingual web, code, shop, travel and paper research with the weltsuche mcp tools (research, search, search_many, fetch, fetch_many, links, flights), one aid next to WebSearch, WebFetch and the github cli. use it on your own when a task depends on facts outside this repository - a product, price, flight, stay, hardware, medicine, science, what people report, a library's current api or changelog, a dependency's error message, a cve, prior art, an obscure forum post or repo - and especially when the user says research, look up, google, find, compare, names another country or language, or WebSearch came back thin, us-only or blocked. not when the repository, its docs or the installed packages answer it.
---

# weltsuche

weltsuche gives you a search engine of your own: many engines in every
language, dorks, and page reading that does not take no for an answer.

- `research`: several searches AND the best pages they found, read, in ONE
  call. the default for any question that needs sources.
- `search` / `search_many`: results only, across many engines at once
  (google via startpage, duckduckgo, brave, bing, yahoo, baidu, so.com,
  yandex, naver, daum, seznam, marginalia, wikipedia ...), merged and ranked.
- `fetch` / `fetch_many`: pages as text, pdfs included, walled sites through
  their apis and frontends (reddit with comments, x, youtube with transcript,
  instagram, tiktok, threads, bluesky, telegram, stack exchange, github).
- `links`: a page's links (filtered by a regex), or a site's whole sitemap.
- `flights`: google flights, real prices and times, one call.
- `engines_status`: what rests, why, until when.

use WebSearch, WebFetch, the github cli and the session's other tools next to
it: whichever reaches the answer. write every query natively in its language;
the tools never translate.

## spend few calls, few tokens

- one `research` instead of search → read results → fetch → fetch.
- `focus="auto"` (or a few words) on research/fetch: only the passages that
  matter come back, marked `[at N]` (`offset=N` reads on from there).
- small `max_chars` to skim, `read=0` when snippets are enough.
- batch: every list-shaped tool runs its entries in parallel.

## depth

| depth | when | do |
|---|---|---|
| quick | a fact, price, spec, date, "does x exist" | one `search` (or WebSearch); read a page only if snippets disagree |
| normal | how something works, one product, one error | `research` in english + the language where it lives, read 3-4 |
| deep | comparisons, buying, travel, "what do people say", medicine, obscure things | `research` in 3-5 languages and engine sets (`deep`, `forums`, `dev`, `science`), read 6-10, then follow `links` and dorks |

escalate when a pass is thin, contradictory or one-sided. obscure and barely
indexed things are expected to be found: go deep before saying "not found".

## where to look

| task | way |
|---|---|
| this repository, installed libraries | Grep, Read, the library's source; no web search |
| docs, products, news, opinions | `research` in the languages below; `engines: ["deep"]` asks every web engine |
| forums, what people report | `["forums"]` (reddit, hacker news), `sites: ["reddit.com"]`, naver blog (ko), 5ch (ja), tieba (zh) |
| a library, tool or project | `["code"]` (github, codeberg, gitlab; gitee for zh), `["packages"]` (npm, crates.io) |
| where code or an error message appears | `["codesearch"]`, the message "in quotes"; `gh search code "..."` |
| what developers write | `["dev"]` per language: hacker news, stack overflow, juejin, csdn, v2ex, qiita, zenn, velog, habr |
| papers | `["science"]`: pubmed, arxiv, openalex, crossref; `semanticscholar` by name |
| products, prices, used, stays | `["shopping"]` (amazon, ebay, kleinanzeigen) or `airbnb` with `params` |
| flights | `flights` (playbooks.md) |
| one github repository | `gh api repos/O/R/...`, `gh issue list -R O/R --search "..."` |

topic playbooks (travel, shops, science, social media, china/korea/japan,
code, news): [playbooks.md](playbooks.md). operators per engine:
[operators.md](operators.md). sites without an engine: [sources.md](sources.md).

languages worth adding: audio and hardware zh, ja, de, ru; medicine zh, ru,
de, ja + `["science"]`; software and security ru, zh; cars and machines de,
ja, zh; korean products ko; travel the destination's language; otherwise the
countries that make or use the thing. `zh-TW` / `zh-HK` for taiwan and hong
kong.

## dorks and filters

every search takes `sites`, `exclude_sites`, `filetype`, `time` (day, week,
month, year) as arguments: they become operators for the web engines and are
enforced on every engine's results. or write operators into the query:
`site:`, `-site:`, `filetype:pdf`, `intitle:`, `inurl:`, `"exact phrase"`,
`-word`, `A OR B`. vary the query: the field's own terms, a model number,
the error text in quotes, another language, a year.

## method

1. frame the question in one line; pick depth, languages, engine sets.
2. one `research` call: a query per language (and per engine set if
   needed), `read` 4-10, `focus="auto"`.
3. not answered? go where the answer lives: `links` on a good page (its
   pdfs, next pages, threads), `links(sitemap=true)` to map a site, the
   site's own search page through `fetch`, `site:` dorks, the archive.
4. report with url and language on every claim, in the user's language; say
   where sources disagree, what could not be read and why.

## nothing is given up quietly

fetch does not stop at the first refusal: other browser profiles, the jina
reader, a real headless browser (camoufox, runs javascript) and the archives
(wayback, archive.today) are tried in turn, each listed in `tried` with its
reason. a shop engine that refuses this client answers through web engines
(`site:amazon.de ...`) and says so in its note.

| the reply says | do |
|---|---|
| engine `resting Ns` | the others carry the query; a site engine's fallback still answers |
| `the engine rejected the query` | rephrase, or another engine |
| `nothing found by x` | rephrase, other words, another language |
| fetch `error` with `tried` | read `tried`: every route failed for a reason. try `route="browser"` if it was not tried, another url for the same content (mobile site, amp, print view, an api), the archive, or a search for the title |
| `timed out` | once more with `rescue=false` or a single `route`; else another source |
| `not finished within the call's Ns` | fetch that url alone |
| `partial: true` | incomplete for a passing reason; fetch again if the gap matters |
| an archived copy (`notes`) | say its date when you cite it |
| `needs a github login` | the user runs `gh auth login` once |

always tell the user what you could not get and why, never just leave it
out. cached a day (`cached: true`); `fresh=true` for live prices.

## pdfs

`filetype:pdf` finds them; `fetch` reads the text layer (300 pages), `focus`
picks a fact. "no text layer" means a scan: download it (`curl -L -o`) and
read it with the Read tool, which sees the pages.
