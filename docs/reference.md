# weltsuche reference

everything the [readme](../README.md) leaves out: the skill's files, where
things live, the tools and their failures, how pages are read, the engines
and their filters, how weltsuche stays welcome, every setting, tools that
complement it, and the layout of the repository. why it is built this way:
[knowledge.md](knowledge.md).

## the skill

the general skill is five files, so claude pays only for what a task needs,
and nine topic skills sit beside it, each loaded only for its kind of task:

| file | loaded |
|---|---|
| `skills/weltsuche/SKILL.md` | when the skill is used: what the tools do, depth, where to look, the method, errors and retries, what to do when weltsuche cannot, pdfs |
| `skills/weltsuche/operators.md` | when claude needs search operators: what each engine understands (checked against their own help pages and live), examples by purpose |
| `skills/weltsuche/dorks.md` | when an operator's effect matters: the matrix measured per engine on 2026-11-24, how weltsuche rewrites operators, the presets |
| `skills/weltsuche/playbooks.md` | for one kind of task: travel, shops, science, social media, china, korea and japan, code, news |
| `skills/weltsuche/sources.md` | when the engines are not enough: where answers live by topic, sites with no engine here |
| `skills/weltsuche-files/SKILL.md` | documents on servers: find_files, links with depth, the file presets, files in a repository |
| `skills/weltsuche-travel/SKILL.md` | flights, stays, places, routes and travel times |
| `skills/weltsuche-downloads/SKILL.md` | download: files and torrents onto disk, the folder, file selection, what comes back |
| `skills/weltsuche-shopping/SKILL.md` | prices, used and sold, the shopping set per language and its params |
| `skills/weltsuche-projects/SKILL.md` | find_projects, repo, the code and package sets |
| `skills/weltsuche-social/SKILL.md` | posts and threads: what fetch reads per site, how to find them |
| `skills/weltsuche-science/SKILL.md` | the science, medical and pharmacology sets, a recipe for a drug's or a topic's literature, the paper tool, supplements |
| `skills/weltsuche-legal/SKILL.md` | the legal set, queries in the court's language, reading a decision |
| `skills/weltsuche-news/SKILL.md` | the news set, dates, archived pages |

a hook (`hooks/hooks.json`) prints `hooks/session-start.txt`, about 1,700
characters, into every session at start, after `/clear` and after a
compaction: search first, also for what claude thinks it knows; look for
an existing project before writing code for a solved job; follow leads;
and how to find weltsuche's tools while its server is still starting. the
server's instructions say the same, but claude code builds the first
prompt before a plugin server has connected (2 s wait at most, weltsuche
needs about 3), so without the hook the first turn would not have them.
subagents get the server's instructions once it has connected. the hook
belongs to the Claude Code plugin; other MCP clients, Codex included, get
the stance from the server's instructions alone, which name no client's own
tools. with `--compact` they leave out the paragraph on existing projects,
since find_projects and repo are not offered then.

## where things live

| what | where |
|---|---|
| the plugin: mcp server `weltsuche`, skills `weltsuche:weltsuche` and `weltsuche:weltsuche-<topic>` | loaded in place from this checkout (a local-directory marketplace) |
| python environment, config.py, state (`state.db`), cache, cookies, log, the ocr recognizers that download on first use (`ocr/`), the guide to pharmacology's download files (`iuphar/`), inspect's captures (`captures/`), the browser's temp folders (`browser-tmp/`), the tool lists a start answers from (`tools.json`, `tools.compact.json` for `--compact`), the optional page index (`public-pages-turso-v1.db` with its `-wal` and `.lock`), one lock per publisher index refresh (`publisher-<hash>.lock`) | `${CLAUDE_PLUGIN_DATA}` (`~/.claude/plugins/data/...`), kept across plugin updates |
| the optional Turso driver (`node_modules/`, from `npm ci`) | the git checkout, beside the `weltsuche/` package folder; never in a uvx or wheel install |
| python itself, if the machine has none | uv's managed pythons |

each server's playwright driver keeps its firefox profile in
`browser-tmp/<pid>-<start>/` in the data folder, not in the system temp. a
clean close removes that folder, and a start removes the folders of servers
that ended without one. a folder stays while its server holds `.alive` and
for an hour after it last changed; a `.trash-*` folder is one a sweep is
removing. on windows a start also removes, once a day (the stamp
`browser-tmp/legacy-swept`, set when the sweep is through), camoufox's
`playwright_firefoxdev_profile-*` folders in the system temp that no process
uses, that nothing wrote to for a day and that this data folder's
`weltsuche.log` or `weltsuche.log.1` proves its own: a camoufox launch was
logged when the profile was made, it was its process's last launch and no
clean stop (`weltsuche stopped`) followed it, it ended before `browser-tmp`
was made (from then on the driver's profiles go there), and no more firefox
profiles were made then than such launches were logged. the empty
`playwright-artifacts-*` folder made with each goes too. other camoufox
programs' profiles look the same on disk, so a profile the log does not
prove stays, and the sweep logs how many it kept and their size
(`tempdirs: kept N camoufox temp profiles in ...`).
`tempdirs.legacy_profiles(temp, data_dir)` lists both kinds and removes
nothing.

the cookie files in `cookies/` (one `<session>[@profile].json` per curl
session, a `browser-<site>.json` per site the browser opened,
`browser-identity.json` with the browser's user agent, and a `.lock` beside
each) are swept at every start, in a thread of its own. a file whose cookies
have all expired goes. one nothing wrote for 30 days goes too, except
http_request's `request*.json`: they may hold a login made by hand and stay
until every cookie in them has expired. `browser-identity.json` always
stays. a file goes only under its lock, taken without waiting, so one
another server is reading or writing stays until the next start. on windows
the lock files of cookie files that are gone go as well, since an open lock
file cannot be deleted there; on linux and macos they stay, because deleting
one a server waits on would let two servers hold the same lock. `.tmp-*.json`
files of a killed write go after an hour.

`uv run python -m weltsuche status` in this folder prints the data folder of a
checkout; the plugin's own is `~/.claude/plugins/data/weltsuche-weltsuche`
(`${CLAUDE_PLUGIN_DATA}`): `uv run python -m weltsuche --data
~/.claude/plugins/data/weltsuche-weltsuche status` shows its state.

## web search

leave `engines` out to start with the language's web engines. a single
supported `sites` domain can add its native catalog in parallel. automatic
GitHub catalog searches use anonymous requests and return public repositories only.
the deep step of an escalation, extra queries and all pages selected by
`read` also run without the GitHub login. when `read` picks pages, a link
that does not parse or whose
address holds a recognized secret is not read, and `skipped` names it once
by its host and first path segment, never the token
(`www.notion.so/…: not read, its address carries a login, a secret or a
token`). a direct `fetch` of it still works.
when a plain, short search has enough relevant links from at least two
independent indexes and two hosts, weltsuche waits another
`SEARCH_FAST_GRACE_S` seconds (default 0.35). it checks the ranked results
again before returning early. slower providers appear as
still running and can finish in the background. the discussion lane
(`DISCUSSION_ENGINES`, reddit by default) gets 3 s more after that
(`search.LANE_GRACE_S`), so its threads still reach the page while a slow
redlib cannot hold the search to its whole limit. web results that arrive
during those seconds count too. whatever arrives after the check,
discussions and late web results alike, must pass the same relevance
check; results that came before it stay as they were. set
`SEARCH_FAST_GRACE_S` to 0 for the normal wait.
explicit engine choices, filters and larger requests keep
the normal wait.

### private SearXNG

to use an [existing SearXNG server](https://docs.searxng.org/admin/installation-docker.html),
enable `json` in [`search.formats`](https://docs.searxng.org/dev/search_api.html)
in its `settings.yml` and bind its host port to `127.0.0.1`. for example,
with port 8888, put `LOCAL_SEARXNG_PORT = 8888` in the weltsuche data
directory's `config.py` and restart weltsuche. the default 0 disables this
connection. weltsuche does not start the service.

ordinary web searches include the configured server. it repeats engines
weltsuche asks itself, so it adds no agreement bonus to a hit another
index lists too, only its vote if that is the better one
(`search.REPEATS_INDEXES`); a hit only it found counts as one index. to ask
just that
server for links, use the following call. it forwards the query to its
own web engines. the connection to `http://127.0.0.1:8888/search` uses
no proxy and follows no redirects. it sends the browser headers every
other weltsuche request sends (user agent, accept-language), since
searxng's limiter answers a bare client with http 429. an unavailable server is reported
separately from an empty search. requests to the same port share a pacing
limit. the supported `time` values are `day`, `week`, `month` and `year`.
rename any custom engine sets or aliases called `docs`, `local` or
`searxng_local` in `config.py`. these names are reserved.

```json
{"queries":[{"query":"SearXNG settings","engines":["searxng_local"]}],"read":0}
```

## local search

the `search` tool and command accept two additional modes. use one mode
alone in a query's `engines`. no new service, model download or key is needed.

| mode | sources and network behavior |
|---|---|
| `["docs"]` | request the configured public Sphinx or MkDocs index files as needed, then search them and saved pages here. the query stays on this machine. use `read=0` to skip opening result pages. |
| `["local"]` | only saved snapshots and the full text database. no index refresh, web search, angle or follow-up page read for that query. use this on every query in an offline batch. |
| omitted | start with the web. if there are no hits, try matching documentation for a named host or a symbol such as `numpy.reshape`. after provider failures, saved material can fill a gap within the remaining time, under the same test: a query of 2 to 8 words that names a symbol (`a.b`, `a_b`), api or docs and a source's keywords, or a `sites` domain that is a configured source. a general question stays on the web. |

native catalog hosts include `openlibrary.org`, `arxiv.org`, `pubmed.ncbi.nlm.nih.gov`,
`clinicaltrials.gov`, `github.com`, `npmjs.com` and `crates.io`. these catalog
requests send the search to that provider. use `local` for offline work.
public indexes cover only the configured directories. a miss or an
unavailable source cannot establish that the wider web has no results.
each publisher gets the remaining search time. completed results survive
a timeout at another publisher. if no source can run, the client gets an
error. a working source can return zero matches successfully.

`docs` and `local` accept plain words, `sites`, `exclude_sites` and `filetype`.
put domains in `sites` instead of writing `site:` in the search text.
the modes reject query operators, `params` and publication time filters.
`lang` helps choose among indexes. a snapshot date is the last check,
independent of the publication date.

```json
{"queries":[{"query":"TaskGroup","sites":["docs.python.org"],"engines":["docs"]}],"read":0}
```

the default sources are the public Python, NumPy and pytest documentation.
`LOCAL_SOURCES` in the data directory's `config.py` replaces that list.
each directory takes a format, a language and distinctive search words.
`pages` keeps eligible direct reads only. supply public, static directories
dedicated to public documents. avoid accounts, shared links and personal content.

```python
LOCAL_SOURCES = {
    "https://docs.python.org/3/": ("sphinx", "en", ["python", "asyncio"]),
    "https://example.org/manual/": ("mkdocs", "en", ["sample"]),
    "https://example.org/public/": ("pages", "en", []),
}
```

- up to three publisher indexes per query, chosen by scope, keyword matches
  and language. use `sites` to narrow a large list. each file is limited to
  12 MB. the normal disk cache keeps the URL, language, format key, SHA-256,
  timestamp and available validators. after one day `docs` tries to refresh
  the file. clients sharing a cache coordinate refreshes per index and
  wait 60 seconds before retrying a failed refresh. a lookup whose time runs out answers from the saved copy, labelled with its age and `index lookup timed out`, and waits at most 1 s more for it (`discovery.FALLBACK_GRACE_S`). a malformed replacement
  leaves the last usable snapshot available with a stale label. the cache
  size limit may evict a snapshot earlier.
- [optional Turso setup](install.md#optional-search-sources) enables
  `public-pages-turso-v1.db` under `--data`. its experimental full-text
  index gives titles extra weight. short CJK terms also match within words.
  it accepts up to 4,000 successful direct HTML or plain text reads,
  with URL, title, language, retrieval time and the first 32,000 characters.
  it skips redirects, raw reads, failed or partial reads and URLs with
  queries, fragments, encoded paths or recognized secrets. the default `LOCAL_INDEX_MB` is 64.
  temporary transaction files can take extra space. no migration or change
  to `state.db` is needed. a read queues the first 300 title characters and
  32,000 text characters and returns before the write. up to 64 URLs can
  wait. a newer read replaces the queued copy. clients sharing a database
  compare retrieval times before replacing a page. an exact tie keeps the
  first committed copy. at shutdown the queue gets 8 s to drain. an active
  write can finish after that, including up to 10 s waiting for the file
  lock and 6 s for the worker. the log reports dropped writes.
  when the worker fails, the `local` status gives its reason without paths,
  urls or query words (`Turso index unavailable (worker: ...)`).
- `LOCAL_INDEX_DAYS` defaults to 30. older records are excluded on lookup.
  expired pages leave the database on later writes. snapshots follow the
  cache eviction policy. `LOCAL_SOURCES = {}` disables collection and lookup
  and leaves existing files intact. keep the data directory private.

## the tools

tool calls run concurrently: the model can fetch several pages at once, and
each answer is a model from `weltsuche/models.py`, sent without fields that
still hold their default. a call with an argument the tool does not take, or
one that does not fit, is refused with `rejected: the arguments do not fit`
and the tool's field names, instead of running the defaults
(`server._misfit`). MCP marks rejected calls with `isError`. a partial
answer keeps successful results and identifies the failed providers.
the full and compact tool catalogs cache startup metadata in `tools.json`
and `tools.compact.json` respectively. `inspect` can write network captures
including cookies and keeps the ten most recent captures. opening an
existing capture uses its saved data. a reply of fetch, search, site_search,
find_files or http_request that failed or found nothing may carry `next`
(`nextcalls.py`): at most 4 calls worth making, each a tool name and its
arguments (another fetch route; for an empty search, site_search on its one
site, find_files for its filetype, the query without its filters, the deep
set and the english query with the search's filters kept, then suggest; a
search for a page's title). a route the reply already tried is never
suggested, and for a url that holds a secret or a local name nothing is
suggested that would send it to an archive, the reader or a search engine;
the browser route still is, as it reads from this machine. a failed onion
page gets no `next` at all, since fetch reads an onion address through tor
and refuses every route but `direct`, the call just made. an onion search's
reply carries no `next`, since no clear-web search or autocomplete gets an
onion query, and neither does a search that every engine refused. a failed
page's suggested search uses the words of its
address, since the title it showed is the error's or the wall's.

| tool | what it does |
|---|---|
| `search(queries, read, focus, max_chars, per_site)` | up to 8 searches (`MAX_QUERIES`) in one call, each query with its own `query`, `lang`, `region`, `engines`, `max_results`, `params`, `sites`, `exclude_sites`, `filetype` and `time`, all at once (`search.SEARCH_MANY_CONCURRENCY`, 8); a query not started within the call's time answers `not started within ...`. each query goes to several engines in parallel, merged and ranked, best first. a hit several independent indexes agree on ranks higher (startpage and ecosia count as google, duckduckgo and yahoo as bing: `search.SERVES_INDEX_OF`). one paper is one hit: a hit's `doi` (the literature engines name it; a doi.org or dx.doi.org address names its own) is its key, so pubmed's page, europe pmc's record and crossref's doi.org link of one paper come back as one result that names every engine, at the address and title of the engine that ranked it best, with the longest snippet and the doi in ascii lowercase; a hit without a doi at the address of one with it is that paper too. so is a hit without a doi from an engine of the `science` set (any language's row) whose title of six words or more (case, punctuation, entities and invisible marks aside) another engine of the set lists: it takes the doi the others carry, or joins those without one; a title that two dois of record carry (a paper and its erratum) joins nothing, nor does an engine's second hit of one title, and arxiv's preprint doi gives way to the paper's doi of record. for a query of two words or more (of three letters or more, stop words aside), a record api's hit (`RECORDS`: chembl, pubchem, iuphar, opentargets, dgidb, clinpgx, openfda, faers, ema, rxnorm, rxclass, uniprot, ncbi_gene) counts by the share of the query's words its title and snippet show, at least a tenth; a name of one word keeps every record's rank. `doi` is sent only on a hit that has one. `lang` may be a tag like `zh-TW` (which also sets the region), a language name (`"german"`) or left out: a query in chinese, japanese, korean, russian, hebrew, arabic, greek or thai script then gets that language, any other `DEFAULT_LANG`. `engines` names engines or sets; an unknown name is listed in the reply after the engines that ran. `sites` and `exclude_sites` become each web engine's operators, and every engine's hits are checked against them and against a `site:` or `-site:` typed into the query, whichever engine listed them: a hit off the sites is left out. the one exception is an engine's own unresolved redirect links (google `/url?`, brave `/go/v1/`, so360 `/link`), which stay. an engine that ignored the operators says so in its status (`1 of 3 hits left out by the site and file type filters; google ignored site: for 1 of them`). `summary` counts the hits left out over every engine and escalation step and names who ignored each operator (`3 hits left out by the site and file type filters (see engines); site: ignored by google`); an engine whose every hit was left out is named under `nothing found by`. a site matches its host in either spelling, unicode or punycode, and a typed `site:` stays out of wikipedia's query and off its articles. `filetype` is checked on every engine's hits. `time` goes only to the engines with a date filter (`time` in their `PARAMS`): `summary` names the engines without one, an engine's status a value it takes but cannot apply (bing: every value, yahoo and bing_news: `year`), and hits carry no date to check. a search with no `engines` named and no `filetype` (none typed either) asks the discussion lane too, and one limited to `sites` only when a lane engine's own site is among them (`sites: ["reddit.com"]` still asks reddit), the engines of `DISCUSSION_ENGINES` for its language (reddit), with the same query, in parallel and within the same deadlines; when the lane found anything, its first `max_results` hold at least 2 discussions, or a quarter of them when that is more (`search.DISCUSSION_SHARE`: 25 of 100) (a reddit post, a hacker news item, a stack exchange question, a page of a forum or q&a site the dork presets know, a forum thread's address: `/threads/`, `viewtopic.php`, `showthread.php`, a page below a folder of `/forum/` or `/forums/`, `index.php?threads/`, or any page but the front one of a host named `forum.`, `forums.`, `community.`, `board.`, `bbs.` or `discuss.`): the best-ranked ones past the cut take the places of the last other hits (`search.DISCUSSION_QUOTA`). the quota holds for english searches only (`search.DISCUSSION_QUOTA_LANGS`): reddit answers other languages with english threads mostly, which are merged as any other hits. `summary` says `discussion lane: reddit asked too; N of the results are discussions, M of them kept in the first K by the quota of Q`, or `... and found nothing`. the lane's answer does not count for the escalation or the next-step hint, which judge the engines the search was asked for. `max_results` is 8 by default (`research.RESULTS`) and 100 at most (`models.MAX_RESULTS_CAP`): past `PER_ENGINE_RESULTS`, google (its search element pages on) and reddit (redlib's next pages, two at most) are asked for that many, and every other engine stays on its first page, whose captchas count requests. past the 30th result a snippet is cut to 160 characters (`search.SNIPPETS_FULL`, `search.SNIPPET_SHORT_CHARS`) and `summary` says so. many results suit a survey or a hunt for an obscure post; a fact needs the default. `engines` in the reply says per engine who answered, from the cache or not, and why the others did not; `summary` names them in one line. with `read`, the best `read` pages the searches found (0 by default: the hits only, up to 30), read round-robin over the searches so every language gets read, at most `per_site` pages from one site (a google news link counts under the publisher its snippet names, a doi link under its registrant: `doi.org/10.1056` is nejm's), a search limited to `sites` included: a caller who wants more of one site sets `per_site`. hits that share an address or a doi are one page, also through a third hit that names both (web's hit on pubmed's page, crossref's doi.org link, pubmed's own hit): it is read once, and every listing of a page read shows `[read, see pages]`. a page two results lead to all the same (two dois of one article, two addresses of one stack overflow question, one api answer) is read once too: each page counts by where it was read (`via`, else its address; an api page by its api address and its text) and a page of 500 characters or more by its text as well, and a repeat gives its slot to the next spare result, with a `skipped` line that names the page it repeats. while the pages read leave a whole share unused, a search limited to `sites` reads more of its results past `per_site`, as many as the unused shares hold; such a page's last note says `research: read as one more page of its search limited to <sites>: ...`. a search engine's own results page is not read (baidu's are `www.baidu.com/s?`, `m.baidu.com/s?` and `baidu.com/s?`; a `baijiahao.baidu.com/s?id=` article is read like any page). without `max_chars`, a page gets at most `FETCH_MAX_CHARS` and never more than 12,000 characters (`research.PAGE_MAX_CHARS`) and its part of the tokens of 120,000 english characters (`research.PAGES_BUDGET_CHARS` over the pages read, at 4 characters a token: 7,500 tokens a page at read=4, 2,307 at 13 pages, 1,000 at 30), so a short page in a dense script (chinese, japanese, korean) comes whole while few pages are read. a reply past 198,000 characters (`research.REPLY_MAX_CHARS`, under the 200,000 the tool declares) has its snippets cut to 280 characters, then each search's last results down to 10, then the pages' text in proportion; the summary, each search's summary and each page's notes say what was cut, and a cut page's `next_offset` reads on from where the cut left it. a call cut at its deadline answers with what it had finished, cut the same way. `focus` (`"auto"` uses each page's own query) returns only the passages that matter; without it a page that fits its share comes whole and a longer one as its passages for its query: for the words of the query that neither the hit's title, the page's own title nor its byline, date or site name carries when those name more passages than fit, those that name more of the whole query first, else for the whole query, so a pdf's cover, contents and method pages do not fill the share. when the titles carry every word of the query, the page's opening passage (`[at 0]`) comes first and its passages for the whole query fill the rest; the page's last note says which it got. a thread or a q&a page leads with its own start either way, in at most half its share (`research.LEAD_SHARE`): a reddit or hacker news thread read through their apis and a forum thread's first page with its opening post, a stack exchange question with its question's first passage and its best-scored answers, whole while they fit; a post or best answer longer than that is cut at the last passage boundary that fits, and the passages for the query fill the rest from the text outside the lead. the note then reads `... a thread, so its opening post comes first, then ...` or `... a q&a page, so its question's first passage and its N best-scored answers come first, then ...`. a page that could not be read (it has an `error`; walls are errors) keeps its `error` and `tried` and gives its place to the next result not read as soon as it fails, in the slot its read freed, in the same round-robin order and `per_site` cap, one each (a page read in another's place is not replaced again), so `pages` can hold more than `read` entries, those read in place of others last; a result from a site that has walled one of the pages by then (the site the link led to, and a doi link's registrant) is passed over, its `skipped` line ending `; not read in place of a page that could not be read: <site> walled <url> off (see its page)`; `skipped` then opens with `<url>: could not be read (see its page), replaced by the next result: <url>`, and the result read in its place loses its `past read=N` line. such a read begins only with 50 s of `FETCH_MANY_DEADLINE_S` left at the moment the page fails (`research.REPLACE_MIN_S`, 20 s, plus the 30 s of `REFOCUS_WAIT_S` kept for the second reads, at most 15% of the call (`research.SECOND_READ_SHARE`); 20 s when `focus` and `max_chars` are both given, since no second read follows), and so do the reads past `per_site`; the first read keeps the same reserve. with less, the failed page's notes say `research: too little was left of FETCH_MANY_DEADLINE_S to read the next result in its place: <url>`. every result not read is in `skipped` with the reason, and `summary` counts them: `... read N of M pages, P of them read as more of the searches limited to sites (see their notes); K could not be read (see each page's error and tried), R of them replaced by the next results (see skipped); U results not read (see skipped)`, where U leaves out the replacement lines. the whole call, searches included, ends within `FETCH_MANY_DEADLINE_S` (240 s, cut to 105 s by `CALL_DEADLINE_S`); with pages to read its searches end 60 s before that (`research.READ_MIN_S`), or after 40% of it when that is longer (`research.SEARCH_SHARE`: a call of 105 s gives its searches 45 s, one of 70 s 28 s). one page gets 45 s at most (`research.PAGE_READ_S`); a page past it fails `timed out ... (research.PAGE_READ_S, a page's share)` and the next result takes its slot. with `read` (a search with `read=0` asks no angle), after the searches, while time is left before the reads (at least 10 s, `research.ANGLE_MIN_S`), a search of the default engines (no `engines` named) is asked from more angles, at most 8 searches a call, the first searches' first (`research.ANGLE_SEARCHES`, 0 turns them off): the `deep` set when it found fewer than 3 results (`research.WIDEN_BELOW`); and for one without `sites`, `filetype` or typed `site:` / `filetype:`, first `<query> filetype:pdf` for a query that names a manual or datasheet in its language's words or in english (`ANGLE_PDF`, `dorks.DOCS_WORDS`): inside a compound in german, dutch, the nordic languages, chinese, japanese, korean and thai (`Werkstatthandbuch`), else as a whole word, in english with a plural s (`manuals`, never `manually`), in another language with its ending inflected (`инструкцию`) (`angles._docs_word_in`), on the fast web engines below; then, in english (`angles.ANGLE_WORDS`) the category its results name (a phrase of two or three words that ends in the query's head noun, carries a word the query lacks and that at least 3 of the search's hits name, all its engines gave and not only those shown, counting only hits that name a word of the query before its head noun; one that keeps such a word first, then the query's own words (below), then one without; stop words, numbers and the d- and l- of l-threonate aside, and a place where another word of the query follows the head noun passed over: "semax oxytocin nasal spray" gives "peptide nasal sprays"; without one, a phrase of the query's own words that leaves out at least 2 of them: "force factor legion creatine gummies" gives "creatine gummies") as `best <category> <year>`, `<category> forum`, `<category> review` and `<query> forum` on 2 fast web engines (`research.ANGLE_ENGINES`: google first, then the next default of the global index that neither rests, is paced up nor is kept wider apart than `ENGINE_GAP_S`, one of another index before one of the same (`research.SERVES_INDEX_OF`: startpage serves google's, duckduckgo and yahoo bing's), then any other that does not rest; with none, the angle's line says `not asked: every engine for it rests`), and `<category> experience` on the discussion lane (`DISCUSSION_ENGINES`; `<query> forum` and `<query> experience` when no category was found; when the last word finds none and is an -ing word after a plural, as in "bone conduction headphones swimming", the plural is the head noun asked again); in another language, `<query>` with its own forum word and review word (`dorks.FORUM_WORDS`, `dorks.REVIEW_WORDS`, by language and region: `Kreatin Gummies Forum`, `Kreatin Gummies Test`, zh-TW's `論壇` and `評測`), none in a language with neither; an angle asks for 20 results at most (`research.ANGLE_RESULTS`), one page of google. their hits are fused into the search's own by reciprocal rank (k=60, `angles.RRF_K`), the search's own list going on past its cut with the rest of the hits its engines gave, the search's own first on a tie, and in english its first results keep the discussion quota (below). no result the search showed is lost: those the angles pushed past its first `results` follow them, so the list can be longer. the search's summary ends `; angles: '<query>' (<engines>): N results, ...; M of the K results came from them (reciprocal rank fusion), P of this search's own past the first R after them; D of the K are discussions, Q kept in the first R by the quota of S`, the parts after the first `;` only when they apply; an angle that did not answer in time says `no answer within the Ns left before the reads`. |
| `fetch(requests)` | up to 10 pages (`MAX_PAGES`) in one call: the way to read urls already in hand (search hits, links on a page). each entry is one page with its own `url`, `lang`, `max_chars`, `offset`, `raw`, `focus`, `rescue`, `route` and `fresh`. a request without its own `max_chars` gets a share of a fixed text budget (`FETCH_MANY_BUDGET_CHARS`, 130,000 characters), never more than `FETCH_MAX_CHARS`, so asking for more urls at once returns less of each; `focus` on each cuts that further, and the reply is kept under `FETCH_MANY_REPLY_MAX_CHARS` (150,000): the shares shrink first, then the requests' own `max_chars`, in proportion, each page so cut with a note `cut at FETCH_MANY_REPLY_MAX_CHARS (150,000 for the N pages of this fetch; their own max_chars cut in proportion): ...; offset=K reads on`. pages are read five at once, one per site: the doi links of one registrant (`doi.org/10.1056`) count as one site, those of others as others. a page's passages are picked as soon as it is in, while the others still load. one url's failure never drops the others' pages. `focus` is applied only within the call's deadline: past it a page comes back without focus, with a note that says so. each page comes back as one slice of its text with title, author, date and the page's own description, in the shape `kind` names (the readme's "reply shapes"); `next_offset` continues a long page. `focus` (a few words, up to 200 characters) returns only the passages that mention the most of them, in page order, each marked `[at N]` with its offset; once 3 passages name two or more of its words (`fetch.FOCUS_STRONG_MIN`), those naming only one are left out, and the note counts them. a word joined by underscores (`E_Sarbeco_F`, `WHO_AM_I`) counts whole as well as by its parts, so a focus of such a word alone (`a_b`) matches passages instead of answering that it has no word of three letters or more. passages that mention as many of the words come in page order. the passages of a reference list (two or more entries: numbered or a list item, `(1)` and `1)` too, as in `[19] FINK, CHRISTIAN: ...`, `7. Corman, Müller, Costabel, ... 2012`, `1. Smith, J. & ...`, `- Kelly, F. E., Fong, K. ... (2014).`; ieee's `[1] V. M. Corman, O. Landt, and ...`; apa's `Corman, V. M., ... (2020).`, also unnumbered; gost's `1. Иванов И. И., Петров П. П. ...`; gb/t 7714's `[1] 王明, 李华. 标题[J]. 期刊, 2020`; japanese `1) 山田太郎, 鈴木一郎: 題名 ... (2019)`; a year on the next line, as a pdf wraps an entry) come after every other passage that matches, however many of the words they hold. research, paper and find_files pick their passages the same way. `rescue=false` answers with the first failure; `route` forces one way (`direct`, `wayback`, `archive_today`, `jina`, `browser`); `fresh` skips the cache. `url` is the address to cite, `via` what was actually read, `notes` what the text is and lacks, `tried` the routes that failed first, `error` why nothing could be read, `partial` that the page is incomplete for a reason that may pass, `cached` that it came from the cache. see "reading pages". |
| `links(url, match, depth, max_pages, same_site, max_links, sitemap, prefer, lang, fresh)` | without `depth`: a page's links with their anchor text (100, at most 300), filtered by a regex or plain words, or with `sitemap` the site's sitemap urls (robots.txt `Sitemap` lines, `/sitemap.xml`), each with its `lastmod`; the page is read as `fetch` reads it. with `depth` (0 to 4): a site walked breadth first from the page (`max_pages` 20, up to 60; 300 links, up to 1,000; `same_site` on; `prefer` reads the pages that name its words first in each level), or an open directory listing (apache, nginx, iis, s3, gcs) with sizes and dates; login, admin and cart pages and key files are skipped. an apache listing's view links (`?C=M;O=A`) are matched case-sensitively, as apache writes them. `max_pages` or `prefer` without `depth`, more than 300 links without it, and `sitemap` with it are refused, naming why. |
| `find_files(query, filetypes, langs, sites, max_results, read, focus, scan_pages, crawl_dirs, fresh)` | documents on web servers: file dorks over the engines that take them (up to 4 types, 3 languages, 5 sites), download links checked by their headers, result pages opened for their links to files, open directories walked, and the folder of each found file asked whether it lists itself. key, credential, config, log and dump types are refused. |
| `site_search(site, query, max_results, read, focus, method, lang, fresh)` | one site's own search (discourse, phpbb, xenforo, vbulletin, invision, smf, discuz, flarum, nodebb, mediawiki, wordpress, shopify, woocommerce, magento, algolia, read the docs, sphinx, mkdocs, lemmy, mastodon, gitea and forgejo, gitlab, gitflic, opensearch, a search form), with web engines and `site:` when it fails. invisible marks (zero-width spaces, direction marks and isolates, the byte order mark) are stripped from titles and snippets; the zero-width (non-)joiners a persian or indic word is spelled with stay. a site whose host cannot be read (`http://[::1`) answers `not searched: Invalid IPv6 URL`. |
| `dork_search(preset, query, lang, region, engines, types, time, limit, max_results)` | a ready operator set (`files`, `directories`, `docs`, `papers`, `forums`, `reviews`, `discussions`, `news`), each query on one engine in its dialect, within about 100 s. |
| `suggest(query, lang, region, engines, alphabet, max_per_engine, fresh)` | autocomplete from google, bing, duckduckgo, yahoo, yahoo japan, brave, qwant, ecosia, baidu, so360, yandex, naver, daum, seznam, youtube, bilibili, amazon, ebay, taobao, wikipedia and google trends, ranked by how many engines agree. a query longer than 200 characters is cut at a word boundary only when that keeps at least 100 of them, else at 200. |
| `places(query, near, radius_m, max_results, lang, region, fresh)`, `place_details(place, popular_times, lang, region, fresh)` | google maps without a key (openstreetmap when google refuses): up to 60 places with rating, address, hours and coordinates; one place in full with its reviews. "near me", "near me now", "nearby", "in my area" and "in der Nähe" count as near me (google's guess of this machine's position, said in the reply); "car park" searches parking. a google consent page in front of a maps request (from an EU exit ip) is answered with its "reject all" form and the request sent again; the stand-in consent cookies (`maps.CONSENT_COOKIES`) go out only while the session holds no SOCS cookie of its own. |
| `route(origin, destination, mode, via, lang, region, fresh)`, `distance_matrix(origins, destinations, mode, lang, fresh)` | directions (up to 8 stops) with google's live-traffic time, alternatives and a maps link; travel times for up to 10 by 10 pairs; when the routers fail, every cell carries the table's error. route's google directions answer google's consent page as places does (distance_matrix asks openstreetmap's routers only). |
| `flights(origin, destination, date, return_date, adults, children, seat, max_stops, currency, lang, max_results, airlines, max_price, fresh)` | google flights fares, times, legs with flight numbers and planes, the cheapest and the best (up to 60), and the url to open. `cheapest` is over every itinerary found and says when it is outside the list shown. a negative `max_price`, or an airline code that is neither 2-character iata nor `STAR_ALLIANCE`, `ONEWORLD`, `SKYTEAM`, answers `not searched: ...`; a search stops after 100 s or 2 network faults. from an EU exit ip google's consent page is answered with "reject all" once per profile session, and its SOCS cookie stays in the session's cookie file; a consent page that cannot be answered, or comes back, ends the search with an error saying no further profile was asked. a toll net could not pay is a wall for that profile (`a wall on the way: ...`), not an internal error. |
| `find_projects(query, like, kinds, langs, max_results)` | software for an idea, or alternatives to a project, from github, gitlab, codeberg, gitee, npm, crates.io, pypi, awesome lists, show hn, alternativeto and reddit, merged by repository. |
| `repo(url, action, path, glob, pattern, ref, max_results, context, line, offset, max_chars, case_sensitive, literal, fresh)` | inside one repository (any git host), an archive url or a package (`npm:`, `pypi:`, `crates:`): overview, tree, files by glob, read, grep, through git's own protocol without a login. `case_sensitive` and `literal` (the pattern as plain text) shape grep. read cuts a line too long for one reply; `next_offset` reads on, and an `offset` inside a long line starts there. an `http://` url of a self-hosted forge is read over http, the known forges always over https. grep through grep.app: `total` counts the matching lines in the files read, `matched_files` is grep.app's count of files. a file link to a path that does not exist names close matches; a path an archive holds twice is listed once (the last copy, as an unpacker writes it) with a note. |
| `paper(id_or_url, focus, max_chars, offset)` | a paper's metadata (title, authors, journal, date, doi, pmid, pmcid, arxiv id, abstract, licence) and its full text, from a doi (doi.org links too), a pmid, a pmcid, an arxiv id or an article url. metadata comes from the article page's citation_*, dc.*, prism.* tags and json-ld, crossref, openalex, europe pmc and arxiv's api; an elsevier url that names only its pii gets its doi from crossref. the full text is looked for in this order: the article page (not when it is under 8,000 characters without a paper's structure, a reference list after an introduction and a discussion; not a paywall, nor a script shell that says `Full text loading...`; `tried` then names it, as in `article page: <url>: a shell: the page says 'Full text loading...' where its script puts the article`; a pub2web journal's page is read through its site reader), a chapter of a book on ncbi's bookshelf that europe pmc's record names (`bookid`), read from its page (`fulltext_via` `ncbi bookshelf`), the article page's citation_fulltext_html_url and citation_pdf_url, openalex's open locations, semantic scholar's openAccessPdf, a pmc article's jats xml (ncbi efetch, then europe pmc; each table a line a row, with its footnotes) and its pmc page, biorxiv and medrxiv, arxiv's html then pdf, core (rested by net's quota reader before its 429, once `x-ratelimit-remaining` is 0, until its `x-ratelimit-retry-after`; a 429 rests it until then too, else a minute), then sci-hub's mirrors, libgen and anna's archive, asked at once, each within 10 s (`papers.SHADOW_LOOKUP_S`), the first pdf that holds the paper winning, and an author's copy found by searching the exact title as a pdf (kept only when the copy opens with that title); a script shell with no copy anywhere is rendered in the browser last. crossref, openalex and europe pmc are asked at once, and once the text is in hand the registries still asked get 5 s more for their metadata (`papers.META_WAIT_S`). a work's lookup at openalex costs none of its day's budget, so it goes on in a queue of its own while the openalex engine rests for a spent budget or a spent quota; while the engine rests for any other 429 the lookup is not sent (`resting Ns with the openalex engine: ...` in `tried`). `fulltext_url` and `fulltext_via` say where the text came from, `tried` every route that failed. unpaywall is not asked (its api wants an email address in every request). without a copy `error` says what was searched (`no full text found for doi <doi>: no open copy, and no shadow library had one; every route is in tried; ...`, or `... no open copy, and with no doi known no shadow library was asked; ...`), and the metadata and abstract still come back. `focus`, `offset`, `max_chars` and `next_offset` work as in fetch. within 110 s (`papers.PAPER_DEADLINE_S`), of which the article page's read, its rescues included, gets at most 40 s (`papers.ARTICLE_READ_S`), so the registries and the open copies still get their turn behind a walled publisher page. a call that runs out of time keeps the doi, the metadata found so far and `tried`, its error names the route it stopped at, and it is not cached. an api answer of another shape than its docs (semantic scholar, biorxiv and medrxiv, core) is a line in `tried`, and openalex authorships without a name are left out of `authors`. an id or url that holds an onion address is refused at once (`refused: an onion address is read through tor by fetch; the paper tool asks clear-web registries and search engines`), and an onion address that a registry or the page names as a copy is never read: `tried` says `<route>: refused, an onion address, read through tor only when it is asked for itself`. |
| `http_request(url, method, params, headers, cookies, form, json_body, body, profile, session, fresh_session, warmup, follow_redirects, as_, find, json_path, max_chars, offset, response_id, from_capture, storage_state)` | one raw request through the browser sessions: the api a page loads its data from, a form posted back, a flow over several calls in one cookie jar. `as_` reads the answer as `auto`, `text`, `html` or `json`; `follow_redirects=false` returns a redirect as it is; `fresh_session` empties the session's jars first; `json_path` and `find` pick parts of a long answer, and `response_id` reads a kept answer again (30 minutes) without sending anything. the one tool that sends headers the model chose and the only one that can change something on a server (POST, PUT, PATCH, DELETE). on another origin, of the caller's headers only `Accept`, `Accept-Language`, `Content-Type`, `Referer` and `User-Agent` go on, and credentials never do. the reply leaves out `set-cookie` values (`cookies_set` names the cookies). a `Host` header naming an address or a name of this machine or the local network is refused. an answer that echoes a withheld value, or a `{cookie:NAME}` value of 8 or more characters (`request.MASK_MIN_CHARS`), shows the placeholder in its place, in its json-escaped (php's `\/` too), percent-encoded and html-escaped spellings as well, also when it is read again through `response_id`. an answer is watched for at most 200 such values (`MASK_MAX_SECRETS`: the `{cookie:NAME}` values of its headers, its withheld values, its login's) holding at most 8,192 characters a writer may escape (`MASK_MAX_ESCAPES`): a call past either is not sent, and one whose answers renew past them is not shown. a value with no letter or digit, or one that repeats itself past 16 characters, is masked only as it is written. a secure cookie is never filled into a plain http request (`... a secure cookie, which goes out over https only`). a body that holds a withheld value goes to no other origin: neither an http redirect nor a toll's page (a meta refresh) that leads to another origin is followed with it, and the refusal names both origins. `from_capture="<id>#<n>"` sends call n of an inspect capture again from disk, in any later process, with only the arguments given changed: `url` and `method` replace the captured ones; `params` and `headers` replace those of their names (null removes one); `json_body` merges into a captured json body as rfc 7396 says; `form` merges into a captured form; `body` replaces the body; `session` defaults to the capture's. its withheld values serve that call only, for the capture's session and the call's origin. a captured GET, HEAD, OPTIONS or POST goes out again (a POST with a note); a PUT, PATCH or DELETE only with `method` naming it. `storage_state=<path>` is off unless `LOGIN_IMPORT = True` in config.py (off, the call answers `not sent: storage_state is off: ...` before any file is opened). it takes a playwright storage state file in the data folder's `logins/` folder (made on the first such call; a relative path is taken there) or one `LOGIN_FILES` lists, and any other path is refused before anything is looked at, with the same error whether a file lies there or not (`not sent: storage_state: only a file in the data folder's logins folder, or one LOGIN_FILES in config.py lists, is read; this path is neither`). the file holds the caller's own logins (at most 5 mb; network, device, stream and macos automount paths are refused before anything is opened, also as the walk builds them (`/./net/host`, `/Users/../net/host`, a link to `../net/host`), and every link on the way is looked at before it is followed) and needs `session`, a jar of its own (not `request`). its cookies go into every profile's jar of that session, which keeps its cookies in memory and neither reads nor writes its cookie file until `fresh_session` ends the login (a request still out keeps the jar it went out with, so nothing its answer renews is saved); at most 8 sessions hold a login at once (`MAX_LOGIN_SESSIONS`). expired, partitioned, malformed and too repetitive cookies, and those for a public suffix, are left out and counted; localStorage is not imported. such a session sends to the login's sites alone (the registrable domains of its cookies): any other host, as the url, a redirect, a toll's page, a reader or an archive, is refused before anything is sent (`refused: <host> is on none of the sites of the session's login (...)`); it pays no toll and warms up nowhere (the page comes back as it is, with a note). each cookie goes only to its own domain and path. every reply of the session shows `{cookie:NAME}` where an answer echoes a login value of 8 characters or more, also one the answer itself renewed under another domain or path (as written, in json, percent-encoded once or twice, or as html and html5 character references), masked before anything is cut or paged; weltsuche.log keeps no query of its urls, in errors either. such a session sends only the methods in `LOGIN_METHODS` (GET, HEAD and OPTIONS by default), takes no `Host`, `Range` or `If-Range` header from the caller, and a `fresh_session` while one of its requests is out ends that request at its next hop. a login is not imported into a session that has a call out, counted from the moment the call reads the session's login (`not sent: session '<name>' has 1 call out: ...`), nor into a jar curl is sending a request from; a request of the session vetted without a login is checked again right before curl takes it, so it is never sent once a login came in (`refused: a login came into the session while this request was out: it is not sent`). a header of such a session names none of the login's own cookies as `{cookie:NAME}` (`not sent: header Referer names the cookie 'sid', one of the session's login ...`); other cookies of its jar it may. a value of 8 characters or more that an answer of the session hands out under a secret's name shows as `{withheld:NAME}`: query and fragment parameters of the url, its redirects and its `Location`, response headers, json fields at any depth, form fields, meta tags and a urlencoded body, where the name (camelCase, snake_case or kebab-case) ends in `token` or `secret`, or its last word is `code`, `ticket`, `session`, `sid`, `sessid`, `sessionid`, `csrf`, `xsrf`, `auth`, `authorization`, `jwt`, `password`, `passwd` or `apikey` (`access_token`, `idToken`, `X-CSRF-Token`, `authenticity_token`, `client_secret`, `PHPSESSID`, also `country_code`). the session's later replies withhold the newest 100 of them as well (`LOGIN_MAX_SECRETS`) until `fresh_session`; they are not sent back as `{withheld:NAME}`. a body cut short, or an http 206 part, shows a login value it begins or ends inside of (8 characters or more, as written) as `{cookie:NAME}`. |
| `inspect(url, wait_s, match, max_calls, wait_for, search, capture, part, page_fetch, scripts)` | the page loaded in the real browser (the same request vetting as the browser route), and the xhr and fetch calls its scripts make while it loads and for `wait_s` after (6 s by default, at most 30; the watch ends early once nothing has been in flight for 2.5 s). each call: method, url, request headers, a body excerpt, status, content type, size, and for a json answer its top-level keys and an excerpt; `match` keeps the calls whose url matches a regex, `max_calls` (20, at most 50) caps the list. each call carries `replay`, the `http_request` arguments that send it again in a session whose jar holds the browser's cookies for the hosts called. cookie values never appear: a header that echoes a cookie becomes `{cookie:NAME}`, and any other value that looks like a credential (an authorization header, a field named like a secret, a jwt) becomes `{withheld:NAME}` and is listed in `withheld`. a cookie of another site that a script carries in a call is withheld as `{withheld:NAME}` too, an authorization header is always withheld whole, and so are multipart fields named like a secret. the json excerpt of each answer shows its credential-like and cookie-valued fields as `<withheld>`; the secret-named query values of the `Referer` and of `final_url` show as `…`, `final_url` drops its fragment, and json nested past about 1,000 levels is neither shown nor replayed (named in `withheld`). the values are kept in this process's memory only, and `http_request` fills them in for that session and the origin (scheme, host and port) each was captured on, nowhere else: a `{withheld:NAME}` sent to the same host over another scheme or port is refused. onion addresses are refused; a url that carries a login or a secret-named parameter is opened in the browser only, with a note. `match` filters websockets too. `search` types the words into the page's search box (the searchbox role, then an input named q, query, search, s, keyword, keywords or term; a button named like search is pressed first when no box is visible) and presses Enter. `wait_for` holds the watch until a response whose url matches arrives, up to 30 s. websockets: up to 10, the first 200 frames each kept, 4 shown, a url cut at 2,000 characters. each inspect that opened a page is kept in `captures/<id>/` in the data folder (the reply's `capture` and `capture_dir`), the newest 10: capture.json, capture.har (HAR 1.2; bodies up to 1 mb each, 20 mb per capture with the frames), cookies.txt (Netscape's format, the site's cookies) and user-agent.txt. these files hold the real values; no reply shows them. `capture="id"` lists a capture again; `capture="id#n"` reads call n with `part` headers, body (past 6,000 characters to `body-<n>.*`), curl or python (written to `call-<n>.sh` or `.py` with the values). `page_fetch=url`: once loaded, the page fetches that api itself (GET, the browser's network stack, the page's cookies); the call is listed with its replay and capture, and a note gives its status or the script's cors error. the reply's `endpoints` sum up the calls by path (ids as `{id}`, tokens as `{token}`, the parameter names merged, the call numbers) and `auth` names the credential headers and cookie names each call sent, each line's path and parameter names cut at 600 characters (`SUMMARY_CHARS`), both left out last, after the calls, when the reply runs past its size; each call names its graphql operation and persisted-query hash (`graphql`) and, for a nested json answer, its key paths to depth 3 (`json_paths`). a browser rescue that still fails keeps the page's last 30 xhr and fetch calls as a capture of its own and names it in its error (`; the page's N xhr and fetch calls are kept in capture c...`). `scripts=true` also reads the page as the browser rendered it, after the render (which ends 8 s sooner for it; the page is not fetched again), and up to 8 of its own scripts (3 mb each; its registrable domain, its name under another suffix, `scriptscan.SCRIPT_CDNS`; 500 of a page's scripts weighed) within 40 s, each with the referer a browser sends. `script_endpoints` (at most 40): the urls given to fetch(), xhr's open(), axios, jquery and a client's get, post, put, patch or delete, with the method the code shows, and quoted paths with an /api/, /graphql or /v1/-like segment, written as `endpoints` writes them ({id} for a part added at run time, {host} for a base url in a variable), each with the script it was found in; a `replay` only for a get or a head whose whole url is known; an endpoint past 600 characters is left out and counted. `search_keys` (at most 5): algolia, typesense and meilisearch configs, their app id, host and index shown, each key paired with the host of its own config object (at a script's top the nearest host, unless the key is another object's member such as `maps.apiKey`), with the protocol, port, collection and fields nearest that host, the key given as `{withheld:NAME}`, which http_request fills in for that host alone, next to the values an earlier inspect kept for it. `scripts` lists what was read; a bound that cut what the scan read or kept (`SCRIPT_CANDIDATES_MAX`, `CANDIDATES_MAX`, `FINDS_MAX`, `KEYS_MAX`, `ALGOLIA_APPS_MAX`) is named in a note. a url that carries a login, a secret-named parameter or a token in its path is not scanned, nor a page that ends on one. when the browser cannot run, the same scan reads the page itself in its place while 8 s are left (`SCAN_WITHOUT_BROWSER`), but not at an address with a path segment of a token's shape (16 characters or more, letters and digits, and no title, part number, git commit, doi or wayback stamp), which a second read could spend. |
| `download(action, url, id, files, wait_s, folder, delete_files)` | an argument another action reads is refused, naming the actions it is for (`id is for list, pause, resume, select, remove, not add`). `add` (the default): an http(s) file, a magnet link or a `.torrent` address (the `torrents` engines' hits; an itorrents.net address becomes its magnet link) downloaded by aria2c into `folder`, the absolute folder on this machine the caller picks for the task and with room for the files (`list` shows each drive's free space; made when missing; a network or device path, `\\host\share`, `//host/share` or `\\?\`, is refused by its text before any lookup, and so is a folder whose links lead to one), else into a folder of its own, `<id>/` in `DOWNLOAD_DIR` (`~/Downloads/weltsuche` unless set). aria2c is weltsuche's own: on first use the official windows build of aria2 1.37.0 or abcfy2's static linux build (2.5 to 5.8 mb) is downloaded, checked against its pinned sha256 and unpacked into `aria2/` (the first use in a process removes older version folders no aria2c in them runs, and a killed download's `.part` and `.unpack-*` once an hour old); macos takes the aria2c on PATH (`brew install aria2`), `ARIA2_COMMAND` another. it runs as weltsuche's child on a free port of 127.0.0.1 with a random secret in a conf file only this user can read (`aria2/state/aria2.conf`, its only setting; never on the command line), takes no proxy variable, follows no metalink and continues a partial file only from its own `.aria2` control file (`--continue=false`), and stops 300 s after the last download or with weltsuche. a torrent's file list comes first: aria2c pauses the torrent once the list is in, `files` (numbered from 1) is selected, and then it starts, or it is `held` when the selection is past `DOWNLOAD_MAX_MB` or the drive's free space less `DOWNLOAD_KEEP_FREE_MB`; an http file past them is stopped once its length is known. the room is checked again on every refresh while a download runs, so an http file whose server sent no length is stopped once it passes, and the bytes the other running downloads on the same drive still await count as taken; a running torrent that no longer fits is paused and `held`, a `select` checks its room again. add's reply comes once the list is in or after `wait_s` (20 s, at most 90): id, status, folder, files with sizes, progress. an http address is vetted as fetch vets one (public hosts only, no login in it), and a magnet's trackers (`tr=`) on this machine or the local network are left out, each named in a note; aria2c's own redirects, a name that resolves elsewhere later and the trackers inside a .torrent are not (TODO.md). on windows every finished file carries the mark of the web (`Zone.Identifier`, zone 3, the http source as `HostUrl`), as a browser's download does. requests carry the user agent weltsuche's own requests send. torrent peers see this machine's ip address: bittorrent never goes through tor. a torrent uploads to its peers while it downloads (`DOWNLOAD_UPLOAD_KBPS`) and seeds nothing once complete (`DOWNLOAD_SEED_RATIO`). `list`: the free space of each drive (`space`) and every download, also those of other weltsuche processes, or the one `id`, with `wait_s` (0, at most 90) to wait for it to finish (`wait_s` without `id` is refused). `pause`, `resume`, `select` (a torrent's `files` again; a held torrent whose selection now fits starts) and `remove` (out of aria2c and the list; its files stay unless `delete_files`, which deletes the download's own files and aria2c's `.aria2` control files and nothing else in the folder, and the folder only when it was made for the download and is empty then). a download runs in the process that started it, which rewrites its record (`downloads/<id>.json` in the data folder) every 2 s; another process lists it as running there and refuses to act on it, and one whose record is 30 s old is `stopped`: `resume` starts it again here and aria2c goes on from the partial files, as it does for one that failed. once complete each file carries its sha256; nothing downloaded is opened or run, and a program among the files (`.exe`, `.msi`, `.bat`, `.ps1`, `.scr`, `.lnk`, `.jar`, `.apk`, `.dmg` and more, also behind a second extension like `film.mkv.exe`) is flagged in a note. |
| `browse(action, session, url, lang, ref, text, tab, offset)` | an argument the action does not read is refused, naming the actions that read it (`url is for open, goto, not click`), and so is a step or `close` without `session`. `open` (`url`, `lang`) opens the page in camoufox in a session of its own (one browser context: its tabs share cookies; the site's stored browser cookies are loaded, nothing it sets is written back) and answers with the page's aria snapshot (playwright's `mode="ai"`): roles, names and text, each element with a ref like `g1:e8`, `g1:f1e3` inside a frame. `session`, `tab`, `tabs`, `url`, `title`, `status`, `wall`, `next_offset` when the snapshot is past `BROWSE_SNAPSHOT_CHARS`. every request its pages make is vetted as a fetch's, a javascript challenge is waited out (`BROWSER_CHALLENGE_S`), a captcha or wall is named in `wall` and never touched, dialogs are dismissed and named, a download the page starts is cancelled and named for `download`, a popup becomes a tab (past `BROWSE_TABS` it is closed). at most `BROWSE_SESSIONS`; a session unused `BROWSE_IDLE_S` is closed by the next browse call. every other action is one step in `session`, answered with the snapshot after it: `view` (from `offset`), `click`, `hover`, `fill`, `type` (key by key; without `ref` into the focused element), `press` (`text` is the key: Enter, Tab, Control+a), `select` (an option by label or value), `check`, `uncheck`, `scroll` (to `ref`, or `text` up or down), `goto` (`url`; `tab` "new" opens a new tab), `back`, `forward`, `reload`, `wait` (for `text` to appear, up to `BROWSE_NAV_S`, else 2.5 s), `tab` (switch), `close_tab`, `screenshot` (a png `<pid>-<session>-<n>.png` in `browse/` of the data folder, deleted with the session or when the browser crashes, else by the next start once the process that took it has ended). the number after `g` is the tab's document: once the tab loaded another page, refs of the old one are refused, as is a ref not in the tab's last view. a ref inside a captcha (by its name, its frame's address, or an iframe's own address) is refused; a password field takes `fill`, `type` or `press` only with `BROWSE_PASSWORDS`. `type` and `press` without a ref go to the focused element, followed into its frames, and are refused the same way when that is a captcha's or a password field. an open whose page did not load ends its session. each step has `BROWSE_ACTION_S`, a page load `BROWSE_NAV_S`. `close` ends the session: its cookies go into the http_request session `browse-<id>` (profile `firefox`, camoufox being a firefox); the reply names it and the browser's user agent. after a password was typed (`BROWSE_PASSWORDS`) they go in as a login: in this process only, sent to their own sites alone |
| `engines_status(detail)` | what rests (engines, hosts, frontend instances, the browser, spacing) and for how long, which engines are paced wider than their floor (`paced`: the gap, the floor, the learned gap easing stops at, the strikes, the last reason), the cache, whether the browser is ready or how far its download has got; a per-store breaker such as `amazon:amazon.de` is listed as an engine (`what: "engine"`); `detail: "engines"` also lists every engine, every set's members and the filters each engine takes. |

an exception inside weltsuche comes back as an answer that names the tool and
the failure, and its traceback goes to `weltsuche.log` in the data folder; it
never ends as a bare "error executing tool". replies are plain text content,
not mcp structured content, so claude reads the compact json once, unescaped.
a reply with the web's words opens with the key `untrusted`, a warning not
to follow instructions found in it; `fetch` answers `{"untrusted": ...,
"pages": [...]}`. every tool declares `anthropic/maxResultSizeChars` 200,000
(`server.REPLY_MAX_CHARS`): claude code saves an undeclared tool's reply to
a file once it is longer than 50,000 characters, and each tool's own size
target stays under the declared one.

every call answers within `CALL_DEADLINE_S` (110 s): claude code moves a
call past 120 s to the background, and most results moved there were never
read (log, 2026-11-30). a call's limits (`FETCH_DEADLINE_S`,
`FETCH_MANY_DEADLINE_S`, `CRAWL_DEADLINE_S`, `FILES_DEADLINE_S`,
`MAPS_DEADLINE_S`, `SUGGEST_ALPHABET_DEADLINE_S`, `REPO_DEADLINE_S`,
`ONION_SEARCH_DEADLINE_S`, a search's two waves) are cut to 5 s less
(`search.CALL_REPLY_S`), so each tool stops with what it has and names the
rest (`not finished within the call's 105s`, `next`); a call still running
5 s past it (`server.CALL_GRACE_S`) answers `stopped after 115s
(CALL_DEADLINE_S and server.CALL_GRACE_S)` at once, whether or not its work
has wound down: search then answers with the searches and the pages it had
finished, the summary saying so; other
tools with the error alone. a page one call asks for twice
(two requests, a paper's routes, search's second reads) is read once,
failures included (`fetch.one_call`). each call leaves one line in
`weltsuche.log`: `call <tool>: <seconds>s, <outcome>` (ok, error, entries or
pages with how many failed, cut at the call's deadline, a bug), with no
query and no address.

several `fetch` calls sent in one turn run at the same time too, and the
first design relied on that instead of a batch tool. measured usage showed
the model never sends them together: across 35 sessions, 204 fetch calls came
one per turn, each waiting for its reply, while the search tool that took a
list was used as a list every time. a tool shaped as a list gets batched; an
instruction to call a single-url tool several times does not. hence `fetch`
takes a list of pages, and since 2026-12-05 `search` a list of queries, the
single-entry tools gone. what costs tokens is still the text, which `focus` cuts.

every failure tells the model whether a retry can help:

| failure | the model sees | retry |
|---|---|---|
| engine rate limit (429, github, stack exchange quota) | `rate limited, resting Ns, retry after that` | after N seconds |
| engine server error (5xx) | `server error, resting Ns, retry after that` | after N seconds (`Retry-After`, else `BREAKER_NETWORK_S`) |
| engine network error (timeout, dns, reset) | `network error, resting Ns, retry after that` | after `BREAKER_NETWORK_S` |
| captcha, challenge, 403 | `blocked, resting 3600s` | after an hour, other engines meanwhile |
| a 4xx the query caused, an api's error message | `the engine rejected the query, rephrase or use another engine` | no; rephrase |
| github code search without a login | `needs a github login: ... gh auth login` | after the login, picked up within 5 minutes |
| markup drift, a weltsuche bug | `parser found nothing usable ...`, `internal error, <type>: <message> (a weltsuche bug; the traceback is in weltsuche.log in the data folder)` (a tool's own error reads `internal <type>: <message> (...)`); for a full results page, or a feed that does not parse, the engine's `raw` holds its first 300 characters of visible text (never an onion engine's) | no |
| every web engine of a `search` search failed (or ignored the site operators it was sent on every hit), or every engine of the global index it asked failed or found nothing while other web engines answered | `escalation: <why>` in `summary` (`escalation: every web engine asked failed`, `escalation: every web engine asked failed or ignored the site operators (google)`, `escalation: every engine of the global index failed or found nothing (startpage, duckduckgo) while baidu answered`), then `escalation <step>: ...` per step, with the step's engines (`deep`'s, `browser:<engine>`, `searxng:<host>`) in `engines` | the steps of `SEARCH_ESCALATION` ran already |
| the browser's first use | `the browser (camoufox) is downloading, once: 300 of 1,266 mb (24%) in 2 min at 2.5 mb/s, about 6 min to go, then it is unpacked; ...`; a read waits for the download only while its pace says it ends in time | after the time it names |
| page: network error, 429, 5xx | `network error, worth a retry later`, `http 503: ... retry in Ns` | once, later |
| page: incomplete (download out of time, failed transcript or readme, thin fallback) | `partial: true`, not cached | later, when the missing part matters |
| page: refused url, 404, not text, unreadable pdf | `refused: ...`, `http 404`, ... | no |

## reading pages

`fetch` loads a page the way a browser would and returns text, or an `error`
that says why not. errors are never cached, so a later try goes out again.
a read whose time a caller lowered names what lowered it in its messages
instead of the setting: research's reads `what was left of research's
FETCH_MANY_DEADLINE_S`, site_search's `what was left of site_search's
110s`, paper's read of an article page `papers.ARTICLE_READ_S` (`timed out:
no route answered within 40s (papers.ARTICLE_READ_S); ...`).

| case | what `fetch` does |
|---|---|
| `file://`, another scheme, localhost, a private or link-local address, a redirect to one | refused before the request; curl is then pinned to the addresses that passed, so a dns answer that changes in between (dns rebinding) cannot redirect the connection, and the address it connected to is checked again before any body is read. a fetched page can ask the model to fetch something; this keeps that on the public web |
| a name the system's resolver cannot look up | asked over dns-over-https (dns.google, then cloudflare, then adguard, until one answers) before it counts as gone; the real browser looks names up over dns.google's dns-over-https first and the system's resolver after it; the domains of baidu, csdn, so.com, v2ex's search, gitee, weibo and archive.today are asked there first, as the system's resolver took 11 s to fail them (2026-11-30). the answer is vetted like any other |
| the browser route | a proxy auto-config file refuses connections to private, loopback and unresolvable addresses for every hop, popup and speculative connection; the browser does not preconnect or prefetch, and uses ipv4 only, so an ipv6-only site is not reached through it |
| a pdf address (one ending in .pdf, or one the page's citation_pdf_url names) that lands, in the browser, on an html page of its own site: ssrn's `Delivery.cfm` on the paper's abstract page once cloudflare's check clears | the page's one link to that document (of the links that name it, the one that adds the fewest query parameters) is clicked in the same tab, as a page's script clicks it, and the download or the inline pdf it brings is read in the page's place (2026-11-29); without such a link, or with no document within 15 s of the click (`browser.DOCUMENT_CLICK_S`), the page it landed on stands, with a note when its link was clicked |
| anubis proof-of-work gate | paid, as a browser pays it, then the page is loaded. the toll requests are vetted like any page and never follow a redirect. no toll posts to another site |
| any other bot wall (a short page with a captcha, "prove your humanity" or "cookies must be enabled") | `error: blocked: the page is a bot wall`, with `raw_excerpt`: the first 300 characters of its visible text. a page or a reader's text of a few lines (up to 600 characters of visible text) with a captcha's words (人机验证, 请完成安全验证, подтвердите, что запросы отправляли вы) is one too (`blocked: the page is a bot wall (...)`, `jina: the page it rendered is a bot wall (...)`) and is rescued; 验证码, введите символы and я не робот do not count, since sign-in and contact forms show them |
| a page answered with http 412 (ruishu's javascript challenge on chinese government sites, bilibili's refusal of a session without its cookies) | the rescues, as for a 403. ruishu's challenge is named (`blocked: ruishu javascript challenge at ...`) and skips the warm-up and the other profiles, which meet it again; the reader, the browser and the archives follow |
| google's consent page (consent.google.com, in front of google pages from an EU exit ip) | answered with its "reject all" form the way a browser without javascript answers it (the javascript form of the page through its `<noscript>` page `/ml`), then the page asked for is loaded; the notes say `answered a google consent page on the way (google_consent)` |
| a page with no readable text (a javascript app shell or bot check) | `error: no readable text`, with `raw_excerpt` |
| a doi link, a publisher's article page (nejm, sciencedirect, springer, wiley, the lancet, nature, eurosurveillance, ...) or an arxiv abstract page that fails, is under 8,000 characters without a paper's structure, is a paywall or is a script shell, whose own line says `Full text loading...` where its script puts the article (pub2web journals such as eurosurveillance and annual reviews, whose article pages their site reader reads first, see "walled sites"). a table or figure page of an article (`/content/table/...`, `/content/figure/...`) is read as it is | the paper's open copy, found as `paper` finds it; `url` stays the page asked for, `via` names the copy, and a note says why (`the article page was a shell: the page says 'Full text loading...' where its script puts the article; ...`). a script shell with no open copy is read through the browser, which runs its script (with rescues on and `browser` in `FETCH_RESCUE`); `via` is then `browser`, or the address the browser ended on. otherwise the page as it came, with a note and the routes in `tried`; such a shell is not cached, and unless the browser rendered it a note says `route='browser'` runs its script. a search that found no copy because a registry or a route failed for a reason that may pass (http 429, a server error, a network error) comes back partial, not cached. the copy gets what is left of `FETCH_DEADLINE_S` after the page: with less than 4 s left (`fetch.RESCUE_MIN_LEFT_S`) none is looked for, the page comes back partial (not cached) and a note says so; a search the deadline cuts returns the page as it came, not cached, with the routes asked so far in `tried` and a note naming where it stopped |
| a google news link (`news.google.com/rss/articles/...`) | the publisher's page it leads to, decoded through google's own batchexecute call, cited by the publisher's url with a note naming the google link; read as any page when it cannot be decoded. a link that decodes to an onion address is refused (`refused: the google news link leads to an onion address, which is read through tor only when it is asked for itself`). the link itself answered http 503 to a plain client (2026-11-26) |
| a link that redirects to a sign-in form (the guide to pharmacology's pages went to `/login.jsp`, titled "GtoPdb Login", at http 200, 2026-11-28) | a wall: `error: blocked: the link led to a sign-in page, <url>, not the page: the site wants its readers signed in; an archive may hold the page`, and the rescues ask the archives first. known by the form's address (a last path part login, logon, signin or authenticate, also with a hyphen, `wp-` or an extension: `/login.jsp`) or by a title that is the words of signing in (english, german, french, spanish, italian, russian, chinese, japanese, korean); a link to a sign-in page itself is read as it is |
| a link that redirects to a check for robots whose address names the page asked for (autoopt.ru sent a plain client to `/site/check?return_url=<the page>`, a captcha titled "Проверка", 2026-11-28) | a wall, like a sign-in redirect: `error: blocked: the link led to a check for robots, ...`, and the rescues ask the archives first. known by the last part of the final path (check, captcha, challenge, verify, antibot and the like, as a whole word) and a query value that is the asked path; in a short page's text "что вы не робот" and "confirm that you are not a robot" count as a wall too |
| a link that leads to a page of a site with routes of its own (a doi link to a pub2web article) | read by that site's routes before any rescue, cited as the link, with the note `the link led to <url>, read as <site> pages are` |
| a pdf.js viewer's address (`.../viewer.html?file=<pdf>`, as open journal systems shows an article's pdf) | the pdf its `file` parameter names, with the note `the pdf that the pdf.js viewer at this address shows, read from <url>`; the viewer's own page holds only its buttons and labels |
| charset declared only in `<meta>` (kakaku.com, shift_jis) | decoded by that declaration, as a browser does |
| the article extractor keeps under a fifth of the visible text | the full visible text, with a note saying so (rfc 9110: 442,397 characters instead of 5,220). code blocks keep their indentation |
| a short line of running text whose words are links (anond.hatelabo.jp's keyword links, wiki links) | kept in the text: the extractor drops every such line with two links or more as a link farm, so its links are unwrapped first (in fetch, search and paper) |
| an archived copy (the wayback rescue, `route='wayback'`) | the newest copy that is the page, out of the 200 newest captures of distinct content the site served with http 200: an html copy with under 500 characters of text is passed over, and so is every capture of about its size (within 1.5 times) in the archive's index, at most 3 copies read. notes name each copy passed over with its date and why, and how many captures were skipped as the same. when no copy read is more than thin, the newest thin one comes back with the note `every copy read was thin or failed; this is the newest thin one, maybe a placeholder: <dates and reasons>`, partial when an archive failure or the fetch's deadline cut the walk. an error after copies passed over names them (`(newer copies were not the page: ...)` after an archive failure, `(and so were the copies of ...)` otherwise) and the captures skipped as the same size or not read |
| very little text in a big html page | the text, a note that the page is built by javascript, and `description`, which often carries the gist |
| a pdf | its text page by page, for 35 s a fetch (`PDF_DEADLINE_S`). a longer pdf is read on by the next fetch of it: the pages read are kept a day by the pdf's bytes (`fetch._pdf_key`), the reply holds them and its first note says `pages 1-N of M read so far ...; more pages follow: each fetch of this url reads on from page N+1 ...` with the offset where its text ends, `next_offset` points there, and a focus searches the pages read by then; its form fields and attached files come with the last page (since 2026-11-30). each page: pypdf's text layer; pdfium's where pypdf's is broken (unmapped glyph codes, private-use or control characters, mojibake, letters one per line or spaced apart, words run together) or where pypdf ran out of its share of the time; text set in the legacy hindi fonts kruti dev 010, devlys 010 and walkman chanakya 905 turned into unicode; ocr for a scanned page (pp-ocrv6: chinese, english, japanese and latin scripts; the russian and korean recognizers download on first use into `ocr/` in the data folder, checked against their sha256); then its filled form fields and the text of its attached files (read on the pdf's clock, with their notes). the notes say which pages were read which way, and ocr's that it can misread characters. pdfium, ocr and their packages (pypdfium2, rapidocr, onnxruntime, pillow, numpy) are in pyproject.toml and the lock since 2026-11-28; onnxruntime has no wheel for macos on intel. a pdf none of whose pages gave text is `error: the pdf gave no text: no text layer, and ocr read none (the notes say why)`. a password-protected pdf and one larger than `PDF_MAX_BYTES` are errors |
| a page whose extraction runs away (trafilatura on a pathological page, a pdf that loops) | a body over 64 kb (`fetch.EXTRACT_THREAD_BYTES`) or kept on disk, a pdf (by its type, or %PDF- at its start), a gzip body and an image of any size are read in a worker process (`extractworker.py`, two at most, each ends after 300 s idle) that is killed 40 s after it has the body (`fetch.EXTRACT_DEADLINE_S`: a pdf or an image reads for 35 s, `PDF_DEADLINE_S`): `error: extracting the text took over 40s, and its worker process was killed; fetch with raw=true for the source`; an html page killed so is read again in a new worker as its whole visible text, with the note `... the search for the main text was stopped after 40s`. there is no cap on a page's links (until 2026-11-30 a page of over 5,000 skipped the extractor, and long wikipedia articles came back with their menus). a worker that ran ocr ends after that job, since ocr's models kept 504 mb of it committed (2026-11-28); a worker downloads and finds the ocr recognizers in the data folder's `ocr/`, as the server does. a smaller body is read in a thread, as before. without a worker process (no interpreter to start) the page is read in a thread and a note says so |
| an image: png, jpeg, webp, tiff (its first 20 pages), gif or bmp, known by its type or its first bytes | its text, read by ocr in a worker process: kind `image`, with the note `the text in the image, read by ocr; ocr can misread characters`; up to 32 mb (`ocr.IMAGE_MAX_BYTES`) and 50 megapixels (`ocr.IMAGE_MAX_PIXELS`), turned upright by its exif orientation; a picture more than four times as long as it is wide, or wide as it is high, is padded with white before ocr reads it, and one the recognizer cannot take is `error: the image is not read: ocr could not read a picture of W x H pixels (...)`. a picture with no text is `error: ocr found no text in the image`; a file that is no such image, one past 50 megapixels, and one read where ocr's packages are missing are `error: the image is not read: ...`, and one cut at 32 mb `error: too large: the image is incomplete (...)`. an onion page's images are never downloaded |
| audio, video or an archive | `error: not a text document (<type>); fetch reads html, text, json, feeds, pdf, office documents and images (by ocr)`, known from the headers, so nothing is downloaded (a radio stream included) |
| a body past `FETCH_MAX_BYTES`, or one still downloading after `TIMEOUT_S` | the transfer is stopped there and the text is marked as cut |
| a site that walls off plain clients | read through its routes, below |
| a `.onion` address | read through tor only, in every format above, at most 8 mb held in memory; never cached, and neither is a page whose own address holds an onion address; never sent to a rescue, an archive, the reader or the browser (`route` other than `direct` is refused). the address is checked against ahmia's abuse list and the csam filter at every redirect hop, a redirect off `.onion` is refused, media is refused whatever its type says, and every text of the page and of the reply's slice is judged before it is shown. a tor2web gateway or an archive's copy of an onion page is refused: read the `.onion` address itself. first use downloads tor, and the page's notes say so; while tor starts, the error says how far it got and when to call again |

### walled sites and their routes

a plain client reads nothing from reddit (javascript bot check), x, instagram,
threads, bluesky and crates.io (javascript apps), youtube (a page whose only
text is its footer), tiktok (captcha), stack exchange (403), naver blog (the
post sits in a frame), pubmed (a cookie check), pmc (a javascript cookie
wall), pub2web journals (a script shell) or kinopoisk (a redirect to
yandex's sso page). each has routes, tried in
order: the site's own public api or embed where one exists, public frontends,
archives. the next route starts when one fails or takes longer than six
seconds (two at most at once); the first good answer wins. every route that
failed first is listed in `tried`.

| site | routes, in order (`sites/table.py`) | what comes back |
|---|---|---|
| reddit | reddit itself, redlib's search page (a search of posts only), redlib frontends (anything but a search), arctic shift archive, pullpush archive (the archives for posts only) | the post and its comment tree: from reddit itself the post page and up to 2 further comment pages (`REDDIT_MORE_PAGES`), in the page's own sort. the note names that sort (`131 of 22715 comments, sorted by Q&A`, `sorted by best`) and why the rest is unread: the page cap, with `?sort=top`, `new` or `old` in the url for another order, or a loader of a form the reader does not know, named and not sent. `N comments have more replies than shown` counts comments, not the button that loads the next top-level ones. redlib 2 of 7 instances answered (2026-09-29). a search of posts (`reddit.com/search/?q=`): reddit itself, then redlib's search page, read as the posts with their reddit addresses; reddit's own search answered this client 403 and 3 of 9 redlib instances their search page (2026-11-28) |
| x / twitter (also fixupx.com, fxtwitter.com, vxtwitter.com, nitter.net links) | posts: fxtwitter api (v2, then v1), twitter's syndication api, vxtwitter api, nitter; profiles: fxtwitter, nitter, the syndication timeline; searches: fxtwitter's search api | text, counts, community note; nitter 1 of 7 (2026-09-29) |
| youtube | a video: youtube's player api; a channel, playlist or other page: its page data; then invidious | title, channel, views, description and the transcript (manual track in `lang`, else the auto-generated one) |
| instagram | the page's own data for posts and profiles, instagram's embed page for posts, kittygram frontends | a profile's bio, counts and latest posts; a post's caption and likes |
| tiktok | the page's data (videos and profiles), tiktok's oembed (videos) | caption, author, counts, sound and the transcript from tiktok's own captions (webvtt, in the spoken language); a profile's bio and counts |
| threads | threads' embed page for posts, the page's data for profiles | a post and its counts |
| bluesky | bluesky's public api, posts and profiles | a post and its replies, a profile |
| telegram (`t.me/channel/123`, `t.me/channel`) | the post's embed page; a channel's `t.me/s/` feed | a channel post's text, date and views (2026-10-03) |
| linkedin jobs (a job page, a job search) | linkedin's guest job api, then the page itself | a job ad, or the jobs a search lists; profiles and posts have no route |
| quora | quora's page data for a question page, then quetre | the question and its answers; quetre 0 of 22 (2026-09-29) |
| imdb (titles, names) | imdb's graphql api, then libremdb | a title's or person's facts; libremdb 0 of 23 (2026-09-29) |
| kinopoisk (films, series, people) | kinopoisk itself past yandex's sso redirect: its 504 sets cookies, the 302 to `sso.passport.yandex.ru/push` sets one more and is never followed, and the page then answers (2026-11-28) | name, ratings, the table of facts, cast, synopsis |
| pinterest pin | pinterest's widget api, then the page itself | board, pinner, saves, the link, the pin's title and description |
| weibo | weibo's mobile api (m.weibo.cn) | a post with its hot comments, or a user's profile and latest posts |
| bilibili video | bilibili's view and comment apis, from a session that opened bilibili.com first | the video's facts, description and most liked comments |
| hacker news item | algolia's hacker news api, then the page itself | the item and its whole comment tree |
| medium | the page itself, then libmedium | libmedium only when medium's own page is thin or fails |
| substack post (any substack host) | substack's post api, then the page itself | title, byline, date and body (a paid post: its free preview) |
| stack exchange (stack overflow and its ru/ja/pt/es editions, superuser, serverfault, askubuntu, *.stackexchange.com) | the stack exchange api | a question and up to 30 answers, best first; 300 requests a day without a key |
| a file on github, codeberg or gitlab (`/blob/`, `/src/`, `/-/blob/` urls) | the raw file | github's file page shows line numbers only, gitlab's is javascript |
| a github repository (`github.com/owner/repo`) | github's api (with the github cli's login when there is one), then the page itself | description, stars, forks, language, license, topics, last push, open issues, and the readme |
| a github issue or pull request | github's api, then the page itself | the opening post and its comments, without a pull request's review comments on the code |
| gitee | gitee's public api | a repository's facts and readme, or one file; every gitee page is a bot wall (http 405) |
| naver blog (`blog.naver.com/id/123`, `PostView.naver`) | the mobile page, `m.blog.naver.com` | the post itself (2026-10-03) |
| crates.io (`crates.io/crates/name`) | crates.io's api | description, version, downloads, repository and the readme (2026-10-03) |
| pubmed (`pubmed.ncbi.nlm.nih.gov/123/`) | ncbi's e-utilities (efetch xml) | citation, title, the first six authors, the abstract with its labels, keywords, mesh terms (the major ones starred), substances, publication types, trial registrations, retractions and ids, an ncbi bookshelf entry too; then the open pmc full text under `Full text (PMCx, open in pmc)`, from efetch's jats, then europe pmc's, within 15 s and at most half the time the fetch has left. an article still under embargo (pmc-release) is not asked for, and a full text that does not come in time leaves the record alone, marked partial (2026-11-28). a chapter of a book on ncbi's bookshelf (livertox, genereviews) comes with its text under `Chapter text (NBKx, ncbi bookshelf)`, read with fetch's rescues within 30 s (`CHAPTER_WAIT_S`); when that fails, the record comes alone with the reason in its notes (2026-11-29) |
| pmc (`pmc.ncbi.nlm.nih.gov/articles/PMC...`) | ncbi efetch's jats xml | title, abstract, body, tables as rows (2026-11-28) |
| pub2web journals (eurosurveillance, microbiologyresearch, annual reviews, ...) article pages | the article's fragment its page names, then each table's page | the article with its tables in place; without a fragment for a guest (a paywalled article), the paper's open copy (2026-11-28) |
| amazon product (`/dp/ASIN`, `/gp/product/ASIN`, any store) | the amazon engine's session | price, rating, availability, bullet points, description, details |
| airbnb room (`/rooms/ID` on any airbnb domain) | the room's page on airbnb.com, or on the airbnb host it hands the language over to: its own data and json-ld | kind, capacity, ratings, superhost, description; the price for dates is in the search results (2026-10-03) |
| any server with mastodon's paths (`/@user`, `/@user/123`) | the server's mastodon api, then the page itself | a post with its replies, or a profile's latest posts |

frontend instances come from libredirect's list
(`github.com/libredirect/instances`, refreshed daily, cached a day), after the
ones in `FRONTENDS_PREFERRED` (`redlib.catsarch.com` for reddit). an instance
that fails is skipped for six hours by every process; a 400, 404 or 410 does
not count, since it speaks about the post, not the instance, unless the
instance's own error page blames the site behind it, as redlib's does at
http 404 with a title such as `Error: Reddit blocked this request (403
Forbidden)` (six hours) or `Error: DynamicSearch returned 429 Too Many
Requests` (30 minutes; seen 2026-11-28). a frontend's answer only
counts when it mentions the url's own words, because some instances serve
their status page on every path.

a frontend gets the url's path and only the query keys it reads: redlib
`sort`, `t`, `q`, `restrict_sr`, `type`; nitter `q`, `f`; invidious, for
anything but a video, `list` and `search_query`; the others none. a url that
carries a share key (medium's `sk`, instagram's `igsh` and `igshid`,
reddit's `share_id` and `token`, x's `t`) or a login is never sent to a
public frontend.

notes a reader adds when it cannot show everything: hacker news `(N replies
nested past 11 levels not shown)`; bluesky `[deleted post]` and `[blocked
post]`; csv `rows from line N on not read: ...`; an office document `cut:
<part>: one xml node runs past 16,777,216 bytes`. weibo answers 404 only when
the post or the user does not exist, and a deleted telegram, instagram or
threads embed answers 404.

## engines

| engine | index | default for | notes |
|---|---|---|---|
| startpage | google | every language | pays startpage's anubis proof-of-work toll when asked (sha-256, difficulty 4 to 5, one to several seconds); the auth cookie lives minutes, so the toll comes round often. posts the same form a browser posts, with language and region |
| ecosia | google | the languages of the `"*"` row | ecosia's results page; every result there carries google's index (`provider="GOOGLE"`). it answered from a vpn exit address that google's search element, startpage, duckduckgo and brave all refused the same evening (2026-12-01), and one search in twelve met a cloudflare challenge, which the real browser route passes. takes `filetype:` and quotes; `site:` and `-site:` answer http 403, so they are not sent and its hits are filtered instead. one page of ten, no region, safe search or time filter |
| duckduckgo | bing | every language except ko | html endpoint, honours a region code; a !bang anywhere in the query or a backslash on its first word goes out in single quotes, as words: unquoted, duckduckgo sent the search on to another site (`!w erdafitinib` to en.wikipedia.org, 2026-11-28) |
| brave | own | every language without a list of its own (not zh, ru, ko, cs, sk) | country as a cookie; one request a search: its hits keep brave's `/go/v1/` links, which `fetch` resolves when a hit is read (a javascript browser never requests them, and each one counted toward the captcha brave puts on an address after 25 to 55 requests, 2026-11-30); that captcha rests it `BREAKER_BLOCK_S` |
| wikipedia | own | every language | the language edition's search api; its hits count half in the merge. it finds only articles holding every word, so a default search of more than 4 words (`MAX_WORDS`) leaves it out (its status says `not asked: ...`, the summary does not name it); named in `engines` it is asked |
| baidu | own | zh | opens the homepage first for its cookie |
| yandex | own | ru | captchas sometimes; rests an hour when it does |
| naver | own | ko | korea's own search engine; read through the click-tracking attribute `data-heatmap-target`, since its class names change with every build |
| naver_blog | own | ko | naver's blog tab: korean reviews, buying advice and experience reports, tistory posts among them |
| yahoo | bing | every language except zh and ko | its own ranking of bing's index; answers only a safari fingerprint (chrome, firefox and android got an empty http 500, 2026-11-24) |
| so360 | own | zh | so.com, china's second engine; links through `so.com/link` |
| daum | own | ko | kakao's engine: tistory blogs, cafes and dcinside threads next to naver |
| seznam | own | cs, sk | czech and slovak pages the global engines rank far down; a result seznam marks as lacking a query word (`a[data-e-a="missing-word"]`) goes after the complete matches, seznam's order kept among equals (2026-11-28) |
| marginalia | own | nobody (by name, or in a set once `MARGINALIA_API_KEY` holds a key of your own) | the small, text-heavy web, through its api; the shared key `public` answered http 429 to every probe of 2026-11-30 |
| google | google | every language (first in `*`; in `deep`) | google's custom search element (cse.google.com), the json an embedded google search box loads: plain target urls, `site:`, `filetype:`, `intitle:`, a date range and a region work; 0.2 to 0.4 s a search (2026-11-30). a search that wants more than 20 results pages on with `start=20, 40, ...` (20 a page, 1 s apart, 100 at most: `google.PAGES_MAX_RESULTS`), stops at a short page, and asks no next page with less than 3 s of its run left (`google.PAGE_MIN_S`; its status then says `google: N results, the next page was not asked: the search's time was up`) |
| bing | bing | nobody (in `deep`) | serves decoy results, or a no-results page, to clients it distrusts; the decoy check drops the decoys, ask for it explicitly if you want to test it |

www.google.com/search answers every current browser with a javascript-only
page and refused its basic page to this client (http 403, 2026-11-27 to 11-30).
the `google` engine asks the custom search element instead, as searxng's
`google_cse` does; startpage is a second door to the same index.

### code, package, developer, paper and vertical engines

none of these is a default: name them in `engines`, or name a set. a set
(`ENGINE_SETS`) stands for its engines in the search language, so
`engines: ["code"]` with `lang: "zh"` asks github and gitee. these indexes
match keywords, not sentences (github returns nothing unless every word
appears): 2 to 4 words work best.

| set | `*` | zh | ja | ko | ru | pt, es |
|---|---|---|---|---|---|---|
| `code` | github, codeberg, gitlab | github, gitee | | | github, gitflic, codeberg, gitlab | |
| `codesearch` | github_code, grepapp | | | | | |
| `dev` | hackernews, stackexchange | juejin, csdn, v2ex | qiita, zenn, stackexchange | velog | habr, stackexchange | stackexchange |
| `packages` | npm, crates | | | | | |
| `science` | pubmed, arxiv, openalex, crossref, europepmc, dblp, inspire, zbmath | | jstage, openalex, crossref, pubmed | | cyberleninka, openalex, crossref, pubmed | scielo, openalex, crossref, pubmed |
| `medical` | pubmed, europepmc, clinicaltrials, openfda, ema, uniprot, ncbi_gene, chembl, pubchem, iuphar, opentargets, clinpgx, rxclass | | | | | |
| `pharmacology` | chembl, pubchem, iuphar, opentargets, dgidb, clinpgx, openfda, faers, ema, rxnorm, rxclass | | | | | |
| `legal` | courtlistener, eurlex, bailii, rechtsinformationen | | | | | |
| `news` | google_news, bing_news | | | | | |
| `video` | youtube, tiktok, dailymotion, sepiasearch, odysee, rumble, vimeo, bitchute, brighteon | youtube, bilibili, tiktok, dailymotion, sepiasearch, odysee | youtube, niconico, tiktok, dailymotion, sepiasearch, odysee | | | |
| `social` | bluesky, lemmy, mastodon | | | | | |
| `images` | bing_images, openverse, wikicommons | | | | | |
| `books` | openlibrary, openlibrary_inside, internetarchive | | | | | |
| `torrents` | knaben, apibay, torrentscsv, bitsearch | | | | | |

`legal` with `lang: "de"` is rechtsinformationen and eurlex. `science` with
`lang: "fr"` is hal, openalex, crossref, pubmed and arxiv. `news` with
`lang: "de"` adds tagesschau (gdelt is asked by name only); `books` with
`lang: "de"` adds dnb. dblp, inspire and zbmath found nothing for
"erdafitinib FGFR3 urothelial carcinoma" (2026-11-28), so they add no noise
to a medical search in `science`; datacite is in no set (its records for
"ice core temperature" included pseudo-science uploads to zenodo,
2026-11-28).

the web sets: `deep` is every web engine that serves the language (for
questions the defaults found too little on), `forums` reddit (its own
search of posts, recent ones first; `sites: ["reddit.com"]` on the web
engines finds a thread famous on the web) and hacker news, `shopping` the shops below, `onion` the onion engines further down. sets of your own go in `ENGINE_SETS` in
config.py, and a site whose own search is closed becomes a site engine in
`SITE_ENGINES`, for example `"forums_audio": ("startpage",
["audiosciencereview.com", "head-fi.org"])`: one request,
`site:audiosciencereview.com OR site:head-fi.org query`.

| engine | source | notes |
|---|---|---|
| github | github's repository search api | takes github's qualifiers: `topic:mcp language:rust stars:>100 pushed:>2026-01-01`; 30 searches a minute signed in, 10 anonymous |
| github_code | github's code search api | exact code; needs a github login (10 a minute) |
| grepapp | grep.app | exact code across a million github repositories, no login |
| codeberg | codeberg's api; its web search (`/explore/repos`, its javascript cookie check paid) when the api turns the search away with http 429 under load | forgejo repositories, most starred first |
| gitlab | gitlab.com's api | projects, most starred first |
| gitflic | gitflic.ru's project search (the api its search page loads) | the russian code host; best match first (`sort=score`), the russian display title in the snippet when it is more than the project's alias; no login (2026-11-28) |
| npm | the npm registry's search api | packages with version and weekly downloads |
| crates | crates.io's api | rust crates; two lists a search (by relevance and by downloads in 90 days), one second apart as crates.io's policy asks, ordered by those downloads, the crate named as the query first. a crate of the downloads list joins when each word of the query (rust, crate and library aside) starts a word of its name or description, or some word does and it has twice the downloads of the relevance list's most used crate (`DOMINANT`). asked with the session's browser fingerprint, since a plain client user agent gets http 403 (measured 2026-11-24) |
| gitee, gitcode | startpage with `site:gitee.com` / `site:gitcode.com` | site engines (`SITE_ENGINES`): gitee's own search answers anonymous clients with nothing. they rest with startpage |
| reddit | reddit's own search of posts, read off public redlib instances' search page (instances and rests as for fetch) | a hit is the post on reddit with its subreddit, author, score, comment count, date and the start of its text; `time` is reddit's `t=`; no sort (by new or top, reddit matched any one word of the query, 2026-11-29); no language filter. its relevance favours recent posts: a thread famous on the web came 3rd where duckduckgo's index put it first (2026-11-29), and `sites: ["reddit.com"]` on the web engines finds such threads. near matches for a query reddit has nothing for are left out as weak matches (`LOOSE_MATCHES`). when no instance answers within half of `SEARCH_ENGINE_DEADLINE_S`, the web engines are asked with `site:reddit.com`, `time` kept. 3 of 9 instances answered (2026-11-28 and 2026-11-29) |
| openalex | openalex's api | papers from every field, with citation counts and open-access links; about 100 searches a day per ip address without a key (1,000 credits a day, 10 a search). a 429 names the limit it met, as the body's `reason` gives it: the day's budget, 10 requests a second, 1 a second for a search with more than five AND, OR or NOT, or, with no reason, keyless searches while openalex's search is under heavy load (help.openalex.org, read 2026-11-28) |
| crossref | crossref's api | the doi registry: every article, chapter and report a publisher registered. crossref matches any word and ranks loosely, so 4 rows are fetched for each hit wanted and a hit must name half of the query's words and half of its subject words (the words of a kind of study, such as trial, review or efficacy, do not count as subject) in its titles, subtitle, venue, abstract, authors' family names or year; on 8 queries labelled by hand the share of hits on topic rose from 0.14 to 1.00 for a drug and from 0.25 to 0.80 for a german query, and no relevant hit was lost (2026-11-28). peer reviews and a paper's tables and figures are left out. one list request a second in crossref's public pool |
| semanticscholar | semantic scholar's api | papers; in no set on the shared keyless pool, name it in `engines`, or put a free key of your own in `SEMANTICSCHOLAR_API_KEY` and add it to `science`. a 429 from its relevance search sends the same query to its bulk search: papers holding every word, most cited first (the relevance search answered 429 and the bulk one 200, 2026-11-28) |
| dblp | dblp's publication search api | computer science: journal articles, conference papers and arxiv preprints with their venue. every word has to appear, each as the start of a word, so 2 to 4 words work best. dblp.org and both its mirrors answer a client they do not know with an anubis proof-of-work page (http 202), which is paid as a browser pays it: the first search took 3.4 s, later ones under 3 s (2026-11-28) |
| inspire | inspire-hep's rest api | high-energy physics: papers, preprints, theses and conference contributions with arxiv ids, dois and citation counts, most relevant first; the snippet names the first author and the collaboration (the atlas higgs paper lists 2,932 authors). inspire's own syntax passes (`t observation of a new particle` searches the titles). a hit links its arxiv abstract, else its doi, else its inspire record. 15 requests in 5 s per address |
| zbmath | zbmath open's rest api | mathematics: journal articles, books and proceedings with their reviews, msc classes and doi or arxiv links; the query is zbmath's own search string. a search without a match answers http 404, read as no results (2026-11-28) |
| datacite | datacite's rest api | datasets, software, theses, preprints and reports with a doi (zenodo, figshare, dryad, pangaea, university repositories); zenodo's version dois of one record come as one hit. 500 requests in 5 minutes per address. in no set: name it in `engines` |
| hal | hal's search api | the french open archive of every field; a hit names its pdf when hal holds the full text and links its hal page, whose citation_pdf_url names the same pdf (2026-11-28) |
| jstage | j-stage's webapi (atom) | japanese journals, proceedings and reports, the query searched in their full texts, best score first ("perovskite solar cell stability" found 188 papers there and 1 in the abstracts, 2026-11-28), then the hits whose titles hold more of the query first, that order kept among equals: the full-text score put two papers that name the words in their bodies above the one whose title holds them all (2026-11-28); a work's title in the search language comes first |
| cyberleninka | the json api cyberleninka's search page posts to | russian open-access articles: abstract, journal, year, authors and the lists the journal is on (ВАК, Scopus); the article's page holds its full text |
| scielo | crossref's works api, limited to scielo's crossref members (530: brazil, public health, books, preprints; 2516: chile; 2868: spain), read like crossref; links the doi | search.scielo.org sits behind a bunny shield javascript challenge (http 403 to every plain client since 2026-10-30); collections that register their dois elsewhere (mexico, colombia, argentina, cuba, venezuela ...) are not found here. the portal itself still reads through `fetch` with `route="browser"`, which clears the challenge in about 4 s (seen 2026-11-30) |
| hackernews | algolia's hacker news api | stories; a hit links to the discussion, the snippet names the story's link |
| stackexchange | the stack exchange api's excerpt search | stack overflow, or its ru, ja, pt and es edition by `lang`; links to the question, which `fetch` reads with its answers; 300 requests a day without a key, shared with `fetch` |
| qiita | qiita's search page (json inside) | japanese; best match first (the public api sorts by date) |
| zenn | zenn's search api | japanese articles |
| juejin, csdn | their search apis | chinese articles |
| v2ex | sov2ex | the chinese developer forum; the snippets lose their markdown marks (images, links, headings, quotes, lists, emphasis, code) |
| habr | habr's search api | russian articles |
| velog | velog's graphql api | korean developer blogs |
| pubmed | ncbi's e-utilities | biomedical papers, most relevant first, and entries of the ncbi bookshelf (livertox, lactmed, health technology reports): `LiverTox: ... (ncbi bookshelf) · <publisher> · updated 2022 Dec 1 · Review`, the date the entry's last update. `fetch` a hit for its record: the abstract first, then the open pmc full text, or a bookshelf entry's chapter. 3 requests a second without a key |
| arxiv | arxiv's export api (atom) | preprints; plain words must all appear (english stop words left out, since arxiv's index keeps none), arxiv's own syntax (`ti:`, `au:`, `cat:`, `AND`) passes as it is |
| europepmc | europe pmc's rest api | pubmed, pmc full texts, preprints, patents and guidelines; a hit says whether its full text is open, its pmcid and citation count, and opens with its abstract (`resultType=core`, no slower than `lite` over five queries on 2026-11-28, at 7 to 9 times the bytes) |
| clinicaltrials | clinicaltrials.gov api v2 | one study a hit: nct number, phase, status, whether results are posted, conditions, interventions, sponsor, start, enrolment; most relevant first (`sort=@relevance`: unsorted, the api gave "pembrolizumab" an aml study first, 2026-11-28) |
| openfda | api.fda.gov's drug labels | brand and generic name, maker, label date, boxed warning, indication; the link is the same label on dailymed. 1,000 keyless requests a day per address, 240 a minute. openfda gives its matches in no order of relevance, so a search asks in steps, one to three requests, until it has its labels: the labels whose brand or generic name the query is, then those that hold it as a phrase, then those that hold every word ("pembrolizumab" asked once matched 90 labels without keytruda's among the first ten, 2026-11-28). a query that holds a field:value pair (`openfda.brand_name:keytruda`, `_exists_:boxed_warning`) is sent as openfda's own syntax, in one request |
| ema | the european medicines agency's daily json report of all medicines | ema's site search answers plain clients with a security gate (http 401, 2026-11-25), so the report (about 5 mb, 2,765 records on 2026-11-25) is downloaded twice a day and searched here: status, substance, therapeutic area, authorisation date, orphan, conditional and prime flags. a match in the names, therapeutic area, pharmacotherapeutic group, atc code or holder ranks above one found only in the indication. records that match a query alike come in this order: a therapeutic area that holds the query ("type 2" before "type 1"), authorised, opinion, suspended, gone, never authorised; human before veterinary; fewer substances; originals before generics and biosimilars; for a match in the indication alone, the indication most about the query (its mentions per character, leaving out those after no, not, without or anti and those before -negative or "should also have received": yervoy and stivarga, which name EGFR only in what they do not treat, left the first five for "EGFR", 2026-11-29); the earliest authorisation (humira leads adalimumab, januvia sitagliptin, 2026-11-28). a word of letters and digits counts whole (HER2, FGFR3), and outside a drug's names a word counts for the rank only where it starts a word (egfr not in VEGFR, alk not in "Dr. Falk Pharma"); a record without an active substance shows its inn. a report without medicine records reads as markup drift (`parser found nothing usable ...`) |
| uniprot | rest.uniprot.org | proteins: accession, organism, genes, length, function; human entries first unless the query names an organism ("FGFR3" gave the zebrafish entry before the human one, 2026-11-28); uniprot's own syntax (`gene:`, `organism_id:`, `reviewed:true`) passes |
| ncbi_gene | ncbi's e-utilities on db=gene | genes the query names by symbol, name or disease (the term asks `(q) AND (q[DIS] OR q[TITL] OR <word>[GENE] ...)`, so a gene that only mentions a drug stays out; a query without latin letters sends nothing): symbol, name, organism, location, aliases, summary; spaced in pubmed's request queue and rested with it, so the medical set keeps to e-utilities' 3 requests a second |
| chembl | chembl's rest api | molecules and targets, interleaved, a human single protein first among targets ("EGFR" leads with CHEMBL203 and its best measured named molecules: mobocertinib, neratinib, osimertinib, 2026-11-28); the first molecule with its mechanisms of action and its best measured ic50, ki, kd or ec50 on each target, strongest first, on the proteins the query names when it names some ("erdafitinib FGFR3"; cell lines and "Unchecked" targets left out): up to five requests, six when none of those proteins has a measured activity of it, and then its best on any target come with a note (`none measured on <target> (+n); best: ...`). when the activities or the mechanisms fail with a server error, a 4xx, a timeout or a changed answer, the molecules and targets come back without them; a 429 or a wall still rests chembl. a query that no molecule's name holds also asks chembl's drug_indication (by efo term and by mesh heading, two requests); when an indication's disease is the query (the query's words start the disease's words and make up at least half of them), its drugs lead, best phase first, each `for <disease>: <phase>` with its mechanisms of action (two requests in place of the first molecule's details), and the search's molecules and targets follow without their details ("type 2 diabetes": albiglutide, dapagliflozin, liraglutide; "migraine": the triptans, 2026-11-29). a drug's name costs the requests it did before, a gene ("EGFR") two more |
| pubchem | pug rest | looks compounds up by name: the whole query, then its longer words one by one ("erdafitinib FGFR3" finds erdafitinib); formula, weight, inchikey, smiles |
| iuphar | the iuphar/bps guide to pharmacology's open download files (`/DATA/`) | ligands by name, inn and synonyms, brand and code names among them ("balversa" and "jnj-42756493" find erdafitinib), targets by name, abbreviation, gene symbol and synonyms ("FGFR3"). a ligand's hit names its strongest interaction at each target: the action, the affinity in nM and as its negative log, the species and the pubmed ids; a target's hit names the ligands acting on it, approved drugs and endogenous ligands first. the guide's rest api answers http 401 without a key and its ligand, target and download pages redirect to a login (2026-11-28), so four csv files (20 mb; release 2026.3.1 of 2026-10-12) are downloaded on the first search, kept in the data folder (`iuphar/`) for every process, downloaded again once older than 7 days, and searched in memory. a query that names no ligand or target whole finds the approved drugs whose clinical use names it (approved_drug_detailed_interactions.csv: "type 2 diabetes" gives five drugs for it, each with its "use:" sentence) |
| opentargets | the open targets platform's graphql api | targets, diseases and drugs that match the query, each with its description and platform page; a second request adds the first target's most associated diseases, the first disease's most associated targets and the first drug's mechanisms of action. no key |
| dgidb | dgidb's graphql api | drug-gene interactions from 24 sources (chembl, the guide to pharmacology, civic, oncokb, clinpgx, drugbank, the fda's pharmacogenomic labels and more): the drugs and genes named by the query and by each of its words, in one request; a drug's hit names its genes, a gene's hit its drugs, approved drugs first, each with the interaction type and how many sources and papers back it. names are matched as dgidb normalises them; brand names are not ("balversa" finds nothing, 2026-11-28) |
| clinpgx | clinpgx's rest api (pharmgkb, cpic and pharmcat joined) | pharmacogenomics: the query is looked up as a drug, its first words too, else as a gene symbol; for the first found, its dosing guidelines (cpic, dpwg and others), the pharmacogenomic annotations of drug labels (fda, ema, pmda, health canada: "Testing Required", "Actionable PGx") and its clinical annotations by level of evidence (1A strongest), a hit each. four to nine requests, one after the other, at most 2 a second as clinpgx asks |
| rxnorm | the national library of medicine's rxnav (approximateTerm, then related) | the us drug concept a name, brand, misspelling or another source's synonym stands for ("acetominophen", "Lipitor", "Acetylsalicylsäure"), with its ingredients, brands, combinations and dose forms; two requests, no key |
| rxclass | rxnav's class api | a drug's atc class, pharmacologic class, mechanism, effect, the diseases it may treat or prevent and its contraindications (med-rt; snomed ct left out for its licence), or the member drugs of a class or disease it names ("type 2 diabetes": 55 drugs); 2 to 4 requests, no key. when byName and byDrugName find nothing, the query is looked up in the list of established pharmacologic classes (allClasses: 762 classes in 68 kb on 2026-11-29, downloaded once per 12 h and indexed by word): a short table of colloquial names first (statin, ACE inhibitor, ARB, SSRI, NSAID, PPI, triptan, DPP-4, SGLT2 ...), then the classes whose names hold the query's words ("beta blocker"), then rxnorm's spelling of the drug, asked through byDrugName ("atorvastatine") |
| faers | openfda's drug event endpoint | fda adverse event reports for a drug's generic or brand name (its first words too): how many reports name it, how many of them are serious, the reactions reported most often. reports are unverified and show no causation, and a drug named in one may be a suspect or a concomitant one. shares openfda's 1,000 keyless requests a day and rests with it |
| courtlistener | courtlistener's results page | us opinions, federal and state, ranked by relevance. its rest api wants a token for search (v4 401, v3 403, 2026-11-25) |
| eurlex | eur-lex's quick search | eu law and the eu courts' case law in the 24 official languages; a hit names its celex number and links the text in the query's language. when eur-lex walls the plain client (aws waf's javascript challenge, http 202), its results page is read in the real browser, and the hits read that way link the english text |
| bailii | bailii's own search, behind an anubis toll the session pays | uk, irish and echr judgments with neutral citation, date and court |
| rechtsinformationen | rechtsinformationen.bund.de ("neuris", in its test phase) | the german federal courts' decisions that rechtsprechung-im-internet.de publishes, with the same document numbers; that portal's own search needs a form tied to its session |
| google_news | google news rss of the language and country | up to 100 articles with publisher and date; `time` becomes google's `when:` operator. links are google redirects, which `fetch` reads as the publisher's page. asked first as firefox (chrome got google's sorry page, 2026-11-26), at least 15 s apart (`ENGINE_GAPS`). dates in utc, from the feed's own offset |
| bing_news | bing news rss | the publishers' own links; `time` is bing's interval filter, which has no year. dates in utc, from the feed's own offset |
| gdelt | gdelt's doc 2.0 api | news of every country in 65 languages, each article with its outlet, language, country and the time gdelt saw it. gdelt searches its english translations, so the query is english words and one query finds the outlets of every language ("flood sourcelang:german" found heute.at, bild.de and deutschlandfunk.de, 2026-11-28); its operators pass (`sourcelang:german`, `sourcecountry:austria`, `domain:`, `"a phrase"`, `(a OR b)`). `time` is its timespan; without one it searches its whole window, the last three months. it answered 11 of 12 requests 20 s to 3 minutes apart with http 429 (2026-11-28), hence 30 s in `ENGINE_GAPS` and a rest of `BREAKER_RATE_LIMIT_S` after each 429, and in no set since 2026-11-28 (4 of 4 searches 60 s apart got 429): ask it by name |
| tagesschau | the tagesschau app's search api | the ard's stories and videos of the last 30 days, stories first: a story's hit is its broadcaster's own page (tagesschau.de, swr.de, rbb24.de ...), a video's its page on tagesschau.de with the stream's address in the snippet, for a transcriber. no date filter of its own: `time` day and week are applied to the hits, month and year cover its whole window |
| youtube | innertube's search (the web client) | title, channel, duration, views, upload age; `time` is the upload-date filter. region cn is searched without a country: with `gl=CN` every search answered an error card (2026-11-26) |
| tiktok | the api tiktok's /discover/<keyword> pages call (no login, cookie or signature) | caption, author, upload date, length, plays, likes, comments; 30 a request, about 100 for a keyword. it searches tiktok's own keywords: the query goes as a discover page's slug (words joined by "-"), and a keyword without such a page is a query error that asks for a shorter one ("how to fix a leaky faucet" and "sauerteig" found one, "东京 拉面" did not, 2026-12-04). no `time` filter |
| bilibili | the api bilibili's search page calls | title, uploader, duration, plays, upload date; asked from a session that opened bilibili.com first (cold: http 412). http 412 and the api codes -412 and -352 (risk control) rest it `BREAKER_BLOCK_S` as a block, the codes -799 and -509 (too many requests) as a rate limit |
| niconico | niconico's snapshot search api | title, upload date, length, views, comments, mylists, likes, description; the most viewed first, as nicovideo's search sorts; `time` filters the upload date |
| dailymotion | dailymotion's public data api | title, uploader, upload date, length, views, description; by relevance; `time` filters the upload date |
| sepiasearch | sepiasearch.org, framasoft's index of the public peertube instances | title, channel and instance, publish date, length, views, likes, description; each hit's address is on its own instance, nsfw videos are left out; `time` filters the publish date |
| odysee | lighthouse, the search api odysee's page calls | title, channel, release date, length, views, description; nsfw claims left out; `time` is lighthouse's release-date filter |
| rumble | rumble's search page | title, channel (verified marked), upload date, length, views; the address without rumble's tracking query; `time` is the page's upload-date filter |
| bitchute | the api bitchute's search page calls | title, channel, publish date, length, views, description; the newest first (it refused sort `relevance` with http 400, 2026-12-05); no `time` filter |
| brighteon | the search api brighteon's page calls | title, channel, upload date, length, views, description; it pads its 60 a page with videos that match one word or none, so a hit must show every word of the query (the two-letter ones too) in its title, description or tags; no `time` filter |
| vimeo | api.vimeo.com's search, with the anonymous token vimeo's pages fetch from `vimeo.com/_next/viewer` (asked through the cookies the real browser earned on vimeo.com, kept until shortly before it expires) | title, uploader, upload date, length, plays, likes, description; by relevance; no `time` filter. when vimeo walls this machine off (cloudflare's challenge stood for the real browser too, 2026-12-05) it rests, and its videos come from web engines with `site:vimeo.com`, without length, plays and likes |
| bluesky | the appview's `searchPosts` (`api.bsky.app`, no login; `public.api.bsky.app` answered 403, 2026-12-04) | a post's text as the title (cut at 100 characters), author, date, likes, reposts, replies; the most engaged first; `time` keeps posts since that day |
| lemmy | lemmy.world's search api, which holds the posts of the instances it federates with | title, community, date, points, comments, the post's link and text; the top scored first; `time` is lemmy's top-of-the-period sort; nsfw and removed posts left out |
| mastodon | mastodon.social's public tag timeline | the query's letters and digits as one hashtag ("raspberry pi" is #raspberrypi), since mastodon's post search answers a logged-out client with nothing (2026-12-05); a post's text as the title, author, date, favourites, boosts, replies; the newest first; sensitive posts left out; no `time` filter |
| bing_images | the results bing's image page loads while scrolling | the page an image is on, the image's address and size. asked first as safari: chrome got empty answers and decoy images (2026-11-26) |
| openverse | openverse's api | openly licensed images (flickr, wikimedia commons, museums): a hit is the page the image is on, the snippet the image's address, size, licence, creator and source. anonymous clients get pages of 20 at most, 100 requests a minute and 1,000 a day (2026-11-28); a 5xx rests it as long as its retry-after asks (it answered 504 with 120 s twice, 2026-11-24). `SAFE_SEARCH = "off"` asks for mature images too |
| wikicommons | wikimedia commons' mediawiki api | freely licensed photos, drawings and maps (`filetype:bitmap\|drawing`: pdfs, videos and sounds left out): a hit is the file's page, the snippet the image's address, size, licence, author and description, in the search's language where the file page has one |
| openlibrary | open library's search api | authors, first year, editions, whether the internet archive lends or shows a scan, an isbn; `lang` prefers editions in that language |
| openlibrary_inside | open library's full-text search (`search/inside.json`) | passages inside scanned books: a quote finds the books that hold it, each with the passages around it, authors, year and whether anyone may read the scan. a query of two words or more is one phrase; the books open library offers when the phrase is in none (they hold the words anywhere) are left out. the index has no page numbers, so a hit opens the scan on archive.org with its search for the phrase. 1.3 to 15 s an answer; one request a second, shared with openlibrary, and it rests with it (2026-11-28) |
| internetarchive | archive.org's advanced search | texts (scanned books, magazines, newspapers, papers, manuscripts) by their catalogue record, with creators, year, language and the start of the description; a query that names a mediatype (`mediatype:audio`) searches that one instead. archive.org's lucene syntax passes (`title:(...)`, `creator:`, `AND`); the scans' full text is openlibrary_inside's |
| dnb | the german national library's sru interface | the catalogue for de, at and ch, books, journals and online publications since 1913: a hit is the record's permanent address (`d-nb.info/<idn>`), the snippet its creators, publisher, year, language, extent, an isbn and an online copy's address. plain words go as `woe all "<words>"` (the bare words "thomas mann zauberberg" found no record, `woe all` 750, 2026-11-28); the catalogue's own cql (`tit=`, `jhr=`, `sw=`) passes. newest records first |
| knaben | knaben's json api, which gathers the public trackers (the pirate bay, nyaa, 1337x and others) | name, size, seeders, leechers, date, the tracker it came from, magnet link; every word must be in the name (`search_type` 100%), best seeded first, what knaben marks unsafe left out. its fuzzy mode answered "ubuntu 24.04 desktop" with unrelated cracked software (2026-12-04) |
| apibay | the json api the pirate bay's pages call | name, size, seeders, leechers, upload date, the torrent's page on thepiratebay.org, magnet link |
| torrentscsv | torrents-csv's search api, an open database of torrents and their swarms | name, size, seeders, leechers, the date it was first seen, magnet link |
| bitsearch | bitsearch's json api, an index fed by the dht | name, size, seeders, leechers, the date it was indexed, its page on bitsearch.eu, magnet link |

the torrent engines match the words of a torrent's name, which often joins them with dots or dashes: "debian" found the same book on knaben, apibay and torrents-csv, "ubuntu 24.04 desktop" found ubuntu-24.04-desktop-amd64.iso on apibay and bitsearch alone (2026-12-04). a torrent's hit is its .torrent file in itorrents' cache (`itorrents.net/torrent/<INFOHASH>.torrent`), one address for every engine, so the merge joins the engines that list it; the snippet carries the magnet link.

### shop and stay engines

the `shopping` set is amazon and ebay, plus kleinanzeigen, geizhals and
idealo for `lang: "de"` and idealo for `fr`, `it` and `es`; airbnb is named
on its own. they take `params`, one vocabulary mapped to each
site's own filters (the search tool lists them per engine):

| engine | params | what to know |
|---|---|---|
| amazon | `price_min`, `price_max`, `sort` (relevance, price_asc, price_desc, newest, rating) | the region picks the store (de, at, ch: amazon.de, gb: amazon.co.uk, jp: amazon.co.jp); the session opens the store's front page first, since a cold one gets the automated-access page, and sets the store's own currency and language cookies (com, de, fr, es, it, nl; never a delivery address). a store that walls curl off (amazon.de and .fr answered aws waf's challenge, 2026-11-25) is asked with the cookies the real browser earned there. each store rests on its own (`amazon:amazon.de`). `price_asc` lists accessories first, so give `price_min` too; sponsored hits are marked |
| ebay | `price_min`, `price_max`, `sort` (relevance, price_asc, price_desc, newest, ending), `condition` (new, used), `sold` | `sold: true` lists what sold and for how much; akamai's bot manager answers 403 or its /splashui/challenge page, then the results page in the real browser is tried, and `site:ebay.de` on a web engine carries the search. on 2026-11-25 ebay.com and ebay.de walled every route. titles lose the screen-reader text ebay puts after them on every site, in its language ("Opens in a new window or tab", "S'ouvre dans une nouvelle fenêtre ...") |
| geizhals | `price_min`, `price_max`, `sort` (relevance, price_asc, price_desc) | germany and austria (at: geizhals.at); any other region gets geizhals.de with eu-wide offers. a hit is a product with its lowest price, offers and rating; the loose merchant offers geizhals lists for a query it has no product for are left out |
| idealo | `price_min`, `price_max`, `sort` (relevance, price_asc, price_desc) | the site of the region (de, at, fr, it, es, gb); catalogued products only, since single shop offers open through a POST form and have no address to cite. a query with no product gets idealo's nearest matches, which are left out with a "weak matches" note: idealo found nothing (`nothing found by idealo` in the summary), and the answer is not cached |
| kleinanzeigen | `price_min`, `price_max`, `location` (postcode or town), `radius_km`, `sort` (newest, price_asc) | the place becomes the site's own id through its place suggestions; paid "top" ads come first in every order; ad pages read well through `fetch` |
| airbnb | `checkin`, `checkout` (yyyy-mm-dd), `adults`, `children`, `price_min`, `price_max` (per night), `room_type` (entire, private, shared, hotel) | the query is the place; prices are totals for the stay, also without dates, when airbnb picks the stay; each snippet adds the first line of the price breakdown, the nights and the price of one (`7 nights x €127.29`). a language with an airbnb host of its own is asked on the host airbnb hands it over to, in that host's language and currency (german from an EU exit ip: the country domain); a hand-over to a host outside airbnb is never followed, and airbnb.com is asked in english instead. result links carry the dates |

a filter an engine does not take is named in its status ("not used by this
engine"); a value that does not fit is refused with the values that would.

with `GITHUB_AUTH = "gh"` (the default), weltsuche reads the GitHub CLI
login using `gh auth token`. the token stays in memory and goes only to
api.github.com. named GitHub engines, direct GitHub URLs in `fetch`,
`repo` and GitHub lookups in `find_projects` can use it. the process
remembers the login until GitHub rejects it with HTTP 401; the next call
then reads the login again, and the 401 rests no engine. restart the
server after switching CLI accounts.
without a login, repository searches run anonymously and `github_code`
requires `gh auth login`. a missing login is checked again after five minutes.

automatic catalog searches, extra queries and pages selected by `read`
stay anonymous, including in `find_files` and `site_search`. `paper`
reads every candidate anonymously. a PDF viewer
or a redirect from another site cannot borrow the GitHub login. `search`
reads GitHub hits directly. a failed read keeps the repository path out
of third-party readers, archives and suggested archive calls. so does a
direct GitHub URL in `fetch` read with the login: when it fails, only
github.com itself, other browser profiles and the browser route are tried,
and `next` offers only the browser route; `tried` names the held-back
routes, and `route` still sends the url to one on purpose.

`find_projects` accepts a private repository as an explicit `owner/repo`
or GitHub URL. if GitHub does not confirm that the repository is public,
other services receive only the caller's explicit search words. bare names
and links from other sites can select only confirmed public repositories.

running GitHub searches and cached answers use the account selected for
that request. the cache uses `public-v2` for anonymous GitHub results and
`member-v2-` plus 16 hex digits of the token's SHA-256 for a login.
older entries expire unused. signed-in pages stay out of the local page
index. anonymous code searches are never cached.

### onion engines

the `onion` set is ahmia, darksearch and notevil, asked through tor (`TOR`).
none of them is a default of any language. their queries, hits and pages are
cached nowhere, and weltsuche.log names neither the query nor more than the
first 16 letters of an onion address. each engine gets `ONION_SEARCH_DEADLINE_S`
(120 s): tor builds two sets of circuits per onion service, and on first use
it downloads and bootstraps first.

| engine | what to know |
|---|---|
| ahmia | at its own onion address, never ahmia.fi: the clear-web site would tie this machine's address to its onion searches. takes `time` (day, week, month, year: days since ahmia last saw the page). its search page needs a token from its front page, so a search is two requests |
| darksearch | a curated directory; a hit names its site by its onion host only |
| notevil | its own index; it timed out at the 45 s connect limit in 2 of 3 runs on 2026-11-25 and answered in the third |

the filter, the one block list weltsuche has, holds for onion services only:
a query to an onion engine that matches the csam word filter is never sent;
an onion hit (from any engine) whose address is on ahmia's abuse list
(ahmia.fi/blacklist/, md5 hashes of onion hosts) or whose title, address or
snippet matches the filter is left out, with a note; a flagged address in a
kept hit or a page is replaced by a mark. without a usable copy of the list
(fetched daily, kept in `abuse-list.json` in the data folder, used up to 7
days old) onion hits and pages are refused. clear-web pages and results are
not filtered.

`site:` restrictions ride on a web engine's index and cost one request of it
each. a burst of them got startpage and duckduckgo to answer with captchas,
and baidu captchas `site:` queries outright, so the site engines are few and
the code engines use apis.

## how it stays welcome

- one chrome fingerprint (curl_cffi impersonation) with a persistent cookie
  jar per engine, an accept-language matching the query and a referer from
  the engine's own page. the same one person, every time.
- at least `ENGINE_GAP_S` seconds between two requests to the same engine,
  and between two page fetches from the same host, plus a random `JITTER_S`.
  the slot is claimed in `state.db` (sqlite) in one transaction shared by
  every weltsuche process before the wait, so several claude code sessions
  cannot fire at the same moment; fetches from different hosts do not wait
  for each other. a request whose engine was parked while it waited is not
  sent.
- pacing: each search of an engine takes a turn at least its floor apart
  (`ENGINE_GAPS`, else its own api gap, else `ENGINE_GAP_S`); every rate
  limit (a 429, an anomaly page, yahoo's 999) or block (a captcha, a
  challenge) doubles that gap up to `PACING_MAX_GAP_S`, and
  every `PACING_EASE_AFTER` searches without one halve it again, but not
  below the learned gap (`learned_s`): twice a gap that struck after
  searches had gone through at it, too short for the address the searches
  come from. on a vpn address google refused for 80 minutes, then took 37
  searches in 8 minutes while ten in a row halved its gap from 16 s to 2 s,
  and refused again (2026-12-01). a strike on the first search after a rest
  teaches nothing: the address was refused, whatever the gap. every
  `PACING_SETTLE_AFTER` searches without a strike at the learned gap halve
  it and the learned gap once more, for an address that changed. a turn past the
  engine's deadline is not sent ("not sent: the searches of brave go out
  60s apart (paced up from 15s after 2 rate limits or blocks) ...").
  `engines_status` and `python -m weltsuche status` list the paced engines.
- quotas: an api answer whose rate-limit headers say the quota is spent
  (`RateLimit`, `RateLimit-Remaining`, `X-RateLimit-Remaining` 0 or less
  than the request's cost, as github, openalex, core, gitlab, hugging face
  and discogs send them) rests its engine or host until the reset they
  name, at most `BREAKER_BLOCK_S`, before the 429 comes.
- an api with a published limit is spaced by that limit instead, without
  jitter: github every 2 s signed in (30 searches a minute), every 6 s
  anonymous and for code search (10 a minute).
- cookie files in `cookies/` are shared too: before each request the
  file is merged into the session, and afterwards only what that request
  changed is written back, under the same kind of lock. a toll one session
  paid is not erased by another session's write.
- cookie lifetimes are counted on the server's clock, as chrome does: when the
  local clock is off, curl alone would drop a short-lived cookie on arrival.
  a cookie stored for one host stays host-only when it is read back, so the
  server can still replace or delete it.
- a 429 rests the engine `BREAKER_RATE_LIMIT_S` (or `Retry-After`, up to
  `BREAKER_BLOCK_S`); a 5xx and a network error rest it `BREAKER_NETWORK_S`
  (or the 5xx's `Retry-After`); a captcha, challenge page or 403 rests it
  `BREAKER_BLOCK_S`, a redirect loop `BREAKER_RATE_LIMIT_S`. any other 4xx rests nothing: the query caused it.
  refusal phrases only
  count on a page that yielded no results, so a snippet quoting "captcha" does
  not park an engine. the news feeds and bing images are judged the same way:
  a "just a moment" or "verify you are human" page served with http 200 rests
  them `BREAKER_BLOCK_S`. before a block counts, the request goes out again at
  once under each profile of `IMPERSONATE_FALLBACKS` (own session and cookie
  jar each); only when all were refused does the engine rest, and a shop
  engine with a fallback (amazon, ebay, airbnb) answers through web engines
  with `site:` meanwhile. an engine's own requests rotate too
  (`net.ROTATE_ON_WALL`): an engine reads its answers itself, and a GET still
  walled under the first profile goes out under the other profiles too.
  google_news starts with firefox and bing_images with safari and rotate on
  from there; yahoo stays on safari, the one profile it answers. no captcha
  solving. the challenges it does answer ask nothing of a person: anubis's
  proof-of-work toll (startpage, dblp, bailii, and pages `fetch` reads) asks
  for compute, which a child python process pays, so the server's own work
  goes on meanwhile; google's consent page (from an EU exit ip) gets its
  "reject all" form on every request through `net.Http`, http_request and
  the engines included (tested offline on 2026-11-28; no live check yet);
  and reddit's javascript check is answered as its own
  script answers it (a token doubled into its form,
  `sites/reddit.reddit_answer`). other
  javascript bot checks are not answered; such sites are read through their
  routes, and `fetch`'s rescue chain (profiles, jina reader, the camoufox
  browser, wayback, archive.today, `FETCH_RESCUE`) takes every other refused
  page. its profiles are two at most (`fetch.PROFILE_RESCUES`), each of
  another tls family than `IMPERSONATE` and than each other (safari, then
  firefox, from `IMPERSONATE_FALLBACKS`), each after a pause of `JITTER_S`;
  safari won 56 of 70 profile rescues, the other four 14 together, and 176
  urls had tried all five in vain (log, 2026-11-30). a host on which both
  failed is not asked under them again for an hour
  (`fetch.PROFILES_FAILED_TTL_S`; `tried` says `profiles: not asked: ...`).
  the rescue that read a refused page (a profile, the warm-up, the reader or
  the browser; never an archive, whose copy is old) goes first for the next
  refused page of the same host, in every weltsuche process, for
  `FETCH_LEARN_TTL_S` (7 days); the page's notes then say `rescue: <rescue>
  went first, as it read <host> before ...`, and each read by it starts
  its 7 days over. a learned rescue that ran and failed is dropped: the one
  that read the page instead is learned, or, when an archive or nothing
  read it, the default order comes back (`rescue: <rescue>, which read
  <host> before, did not read it this time; forgotten`); one the deadline
  stopped or never let begin is kept. a server failure, a host that cannot
  be reached or one that sends every client to a sign-in keeps the
  archives first, and a rescue that is not sent the url (a token in it) is
  never put first. `route` forces one way whatever was learned.
  the jina reader and the wayback machine's index lookup do not send this
  machine to the site, so they begin once the route ahead of them has run
  `fetch.HEDGE_AFTER_S` (6 s) without an answer; the reader's page wins as
  soon as it reads the page, the archive's copies are read in turn, and the
  browser and archive.today stay last. a site route that loads the page
  itself runs no rescues of its own: the rescues run once, after every
  route of the site failed.
- a results page where no hit mentions the query is a decoy and is dropped,
  not cached. an engine that answers a query it has nothing for with its
  nearest matches (idealo, reddit: `LOOSE_MATCHES`) has found nothing instead: ok
  with no results, a "weak matches" note, `nothing found by idealo` in the
  summary, not cached. a json api that matches through fields its hits do
  not show (`HIDDEN_MATCHES`: pubmed, pubchem, chembl, uniprot, ncbi_gene,
  clinicaltrials, europepmc, openfda, ema, iuphar, opentargets, dgidb,
  clinpgx, faers, rxnorm, rxclass, gdelt, tagesschau, openverse, wikicommons,
  internetarchive, dnb, and the full-text searches jstage, hal,
  cyberleninka and bailii, whose hits show a title and the start of an
  abstract) is not judged for decoys. the check matches a query word by its
  stem as well (5 letters or more, accents folded), so an inflected form
  ("сахарный" for "сахарного") counts. an api's answer in which no
  hit mentions the query (inspire, zbmath) is no decoy: ok with no results,
  an `off topic: N results, none mentions the query; left out` note,
  `nothing found by` it in the summary, not cached; neither it nor a decoy
  rests the engine.
- a parser that finds hits but no usable link reports markup drift, and so
  does an api answer without its documented result list
  (rechtsinformationen, clinicaltrials, europepmc, uniprot, openlibrary,
  chembl, ncbi_gene, pubmed, and since 2026-11-28 every code and developer
  api); an empty list is no results. one entry of another shape than its
  api documents, a hit without an address, or a hit whose title, url or
  snippet is no string, is left out with a line in weltsuche.log and the
  rest kept; the answer is drift only when no hit is left. a hit's `doi`
  that is no string is dropped and the hit kept.
- a search of the `search` tool (`search` with
  `read` included) on which every web engine it asked failed, or ignored the
  site operators it was sent on every hit whose address is known, runs the
  steps of `SEARCH_ESCALATION` within what is left of `SEARCH_ENGINE_DEADLINE_S`:
  one engine's results page in the real browser (`browser:<engine>`), then
  the `deep` set's engines not asked yet, then public searxng instances from
  searx.space's list (`searxng:<host>`, at most `SEARXNG_MAX_INSTANCES`).
  so does a search on which every engine of the global index it asked (the
  `deep` set's engines for every language, wikipedia aside: google,
  startpage, ecosia, duckduckgo, brave, yahoo, bing) failed or found
  nothing while other web engines answered (baidu and so360 for zh, yandex,
  naver, seznam, or wikipedia): its deep and browser steps then ask only the
  engines of the global index, and what they find is merged with the hits
  the search had. `SEARCH_ESCALATION_GLOBAL_INDEX = False` limits escalation
  to searches on which every web engine failed. a search that asks an onion
  engine never escalates to the clear web, also when it names clear-web
  engines next to the onion ones. the searches that dork_search,
  find_files, site_search's web fallback, find_projects and paper run for
  themselves do not escalate. the summary says why the search went on
  (`escalation: every web engine asked failed`, `escalation: every web engine
  asked failed or ignored the site operators (google)`, `escalation: every
  engine of the global index failed or found nothing (startpage, duckduckgo)
  while baidu, so360 answered`), and each step leaves a note of its own
  (`escalation deep: the deep set's google, yahoo, bing were asked: 10
  results`); a step still running at the end of `SEARCH_ENGINE_DEADLINE_S`
  is stopped there (`escalation <step>: stopped at the end of
  SEARCH_ENGINE_DEADLINE_S`).
- the browser step passes over an engine whose browser page rests or is
  being rendered for another search, and names it (`passed over: startpage
  (resting 500s), duckduckgo (rendered for another search now)`). its
  render takes at most `engines.BROWSER_MAX_S` (45 s), and its status names
  the filters it did not send, as an engine's own run does (`not used by
  this engine: ...`, `not applied by this engine, which has no such filter:
  time=year`). the hits of the browser and of the searxng instances pass the
  same site, file type and operator filters and the same onion screen
  (ahmia's abuse list, the csam filter) as an engine's own, with the same
  notes (`N of M hits left out by the site and file type filters`).
- a searxng instance is asked for its html results page until that page
  offers json; one whose json api then refuses is asked for its html page
  for a day, whatever the page offers. one that refuses or rate-limits
  rests like a public frontend; one the search ran out of time for does not
  (`...; it does not rest for it`). searx.space entries without a readable
  host are skipped, and a list that does not come in time ends the step
  (`searx.space's instance list did not come within the Ns left of the
  search`).
- results and fetched pages are cached `CACHE_TTL_S` in `cache/`. the trim at start also removes the `.tmp-*.json` of a write a kill cut short, once it is an hour old.
- robots.txt is not consulted, the same as a browser.

## settings

`config.example.py` lists every key with its default and a comment. weltsuche
copies it to `config.py` in its data folder on first start, with every
setting commented out; edit that copy, and remove the `# ` in front of a
setting to change it. a setting left commented keeps the current default, so
updates never need an edit, and a key weltsuche does not know is reported by
`check`. a value of the wrong shape (a string where a number belongs, a
language table without its `"*"` entry) stops the start with one error that
names the key, and so does `check`, which then exits 2. there are no
environment variables, and no key is needed; three api keys are optional
(`MARGINALIA_API_KEY`, `SEMANTICSCHOLAR_API_KEY`, `OPENALEX_API_KEY`, below).
the github login stays with the github cli.

| key | meaning |
|---|---|
| `ENGINES_BY_LANG` | engine list per language, `"*"` is the fallback |
| `ANGLE_PDF` | `True` (default): a search with `read` whose query names a manual or datasheet also asks `<query> filetype:pdf` as an angle. `False`: no such angle |
| `DISCUSSION_ENGINES` | the discussion lane: engines a search of the default engines asks too, per language (`"*"` is the fallback, and needed), `{"*": ["reddit"]}` by default; research's `experience` angle asks them too (its `forum` angles ask the web engines). `[]` for a language, or `{"*": []}`, turns the lane off. a name that is no engine stops the start (`DISCUSSION_ENGINES: 'redit' not an engine`) |
| `REGION_BY_LANG` | default country per language; a language not listed is searched without one |
| `DEFAULT_LANG` | language when the caller gives none and the query's script does not tell: a lowercase code of 2 or 3 letters (`"en"`); anything else stops the start with a config error |
| `ENGINE_SETS` | named engine lists per language (`code`, `codesearch`, `dev`, `packages`, `science`, `medical`, `pharmacology`, `legal`, `deep`, `forums`, `onion`, `news`, `video`, `images`, `books`, `shopping`) a caller can pass in `engines` |
| `SITE_ENGINES` | sites searched through a web engine with `site:`: name -> (carrier engine, [domains]); a group of domains is one request, `site:a OR site:b query`, about eight domains at most |
| `SITE_GAP_S` | the least seconds between two `site:` queries on one carrier (15 s), before its own `ENGINE_GAP_S` |
| `SAFE_SEARCH` | `"off"`, `"moderate"` (each engine's own default) or `"strict"`, on brave, bing, bing_images, yahoo, startpage, yandex and openverse (`"off"` only: mature images too); `"off"` also has redlib show nsfw posts |
| `GITHUB_AUTH` | `"gh"` uses the GitHub CLI login for named GitHub engines, direct GitHub fetches, repo and find_projects. `"none"` stays anonymous. automatic searches and their page reads always run anonymously |
| `MAX_RESULTS`, `PER_ENGINE_RESULTS` | merged results returned, results asked from each engine (google and reddit are asked for more when a caller wants more, up to 100) |
| `SEARCH_ENGINE_DEADLINE_S` | the longest one engine may take for one search, its queue included (60 s); past it the engine answers "timed out" and the others carry the query. a `site:` query whose turn on its carrier (`SITE_GAP_S`) would come later than this is not sent: it answers "not sent: ..." |
| `SEARCH_ESCALATION` | what a search of `search` does when every web engine it asked failed (or its global index did, see `SEARCH_ESCALATION_GLOBAL_INDEX`), step by step in the order listed until one finds something: `"browser"`, `"deep"`, `"searxng"` (all three, in that order, by default; `[]` for none). a step named twice stops the start (`SEARCH_ESCALATION: 'deep' named more than once; each step runs once`). see "how it stays welcome" |
| `SEARCH_ESCALATION_GLOBAL_INDEX` | `True` (default): a search whose engines of the global index all failed or found nothing while other web engines answered escalates too, its deep and browser steps asking only the global index; `False`: only a search on which every web engine failed escalates |
| `SEARXNG_MAX_INSTANCES` | the most public searxng instances one search asks, one after the other (3) |
| `LOCAL_SEARXNG_PORT` | optional [private SearXNG](#private-searxng) port on IPv4 loopback (0 disables it) |
| `SEARCH_FAST_GRACE_S` | extra wait once independent web engines fill a simple search (0.35 seconds, 0 disables early replies) |
| `ENGINE_GAP_S`, `JITTER_S` | spacing between requests to one engine or one host, random extra wait |
| `PACING_MAX_GAP_S`, `PACING_EASE_AFTER`, `PACING_SETTLE_AFTER` | pacing: the widest an engine's searches are spaced after rate limits and blocks (300 s), the searches without one that halve the gap again, down to the gap learned from a strike (10), and the searches without one that halve the learned gap once more (100) |
| `ENGINE_GAPS` | a wider gap between two searches of one engine, on top of `ENGINE_GAP_S` (brave and google_news 15 s, gdelt 30 s); an engine's gap spaces each of its per-store breakers too (`ENGINE_GAPS["amazon"]` every amazon store). a turn, or a fallback carrier's turn, that would come past the engine's deadline is not sent: it answers "not sent: ..." |
| `BREAKER_RATE_LIMIT_S`, `BREAKER_BLOCK_S`, `BREAKER_NETWORK_S` | rest after a rate limit or server error, after a challenge page every profile met, after a network error |
| `SUGGEST_ALPHABET_DEADLINE_S`, `SUGGEST_ENGINE_DEADLINE_S` | the longest a suggest call with `alphabet=true` takes (100 s, the probe in flight cut there too), and one engine of a suggest call (45 s) |
| `CACHE_TTL_S` | cache lifetime, seconds |
| `CACHE_MAX_MB` | the most the cache may hold on disk (200 mb); the oldest entries go first, checked at start and while running. each entry lives as long as its reader's ttl; nothing is pruned by age at start |
| `DISK_KEEP_FREE_MB` | room weltsuche leaves free on the drive of its data folder (2000 mb): below it the cache stores nothing (one warning in the log until there is room again), a browser does not start (it needs up to 150 mb, `browser.PROFILE_MB`) and its install does not download (2,600 mb, `browser.INSTALL_MB`), each with a reply that says how much is free. 0 checks nothing. downloads keep `DOWNLOAD_KEEP_FREE_MB` |
| `TIMEOUT_S` | per request: a download is cut only when its server sends nothing for this long |
| `MEMORY_CAP_MB` | the most memory one process may commit (4096 mb): a job object on windows, `RLIMIT_DATA` on linux, nothing on macos; `serve` and every command but `check` run under it |
| `IMPERSONATE` | curl_cffi browser profile |
| `IMPERSONATE_FALLBACKS` | profiles a refused request goes out again under, each with its own cookie jar, before anything counts as blocked |
| `WARM_UP_EVERY_S` | how often one session may open a site's front page after meeting a wall, per host |
| `TOLL_WAIT_MAX_S` | the longest a meta refresh's own delay is waited out |
| `SEARCH_QUEUE_GRACE_S` | once the other engines are done, a search waits this much longer (6 s) for an engine still waiting for its turn, then answers; that engine reads "still queued", the summary names it once among those with no turn in time (with the advice to ask again later or with fewer searches), and its run goes out and fills the cache only if its turn comes within `SEARCH_ENGINE_DEADLINE_S`, else it is not sent |
| `DECOY_STRIKES` | this many decoys in a row (3) rest an engine as a block |
| `BREAKER_MAX_REST_S` | rate limits or blocks in a row double the rest, up to this (14400 s) |
| `LOGIN_IMPORT` | `False` (default): `http_request(storage_state=...)` is refused, the error naming this setting. `True`: a playwright login file of your own goes into a session of its own, which then sends to its login's sites alone, pays no toll, warms up nowhere and shows `{cookie:NAME}` for the login's values and `{withheld:NAME}` for tokens, codes and csrf values its answers hand out; a page the model reads can still talk it into logged-in requests on those sites |
| `LOGIN_FILES` | the login files `storage_state` may name besides those in the data folder's `logins/` folder (`[]`), each a full path; any other path is refused before anything is opened, the same way whether a file lies there or not |
| `LOGIN_METHODS` | the methods a session that holds a login may send (`["GET", "HEAD", "OPTIONS"]`); any other is refused before it goes out (`not sent: a session that holds a login (storage_state) sends GET, HEAD and OPTIONS alone (LOGIN_METHODS) ...`) |
| `FETCH_MAX_CHARS` | default text per fetch reply, and the most of a page that search reads, counted in latin-script characters: a page in a dense script (chinese, japanese, korean) gets about a quarter as many, for the same tokens |
| `FETCH_MAX_BYTES` | download cap for html and text |
| `PDF_MAX_BYTES` | the largest pdf fetch downloads (2 gb), kept on disk and read page by page |
| `PAGES_IN_FLIGHT` | maximum active page reads per process (8), including cleanup. new reads are refused when running and waiting reads together reach four times this number. a read waiting for a turn is refused (`rate limited: all N turns ... stayed taken`) once less than `TIMEOUT_S` (at most a quarter of `FETCH_DEADLINE_S`) would be left for it |
| `FETCH_LEARN_TTL_S` | seconds the rescue that read a refused page goes first for the next refused page of its host (archives aside), `7 * 86400` by default, counted from its last read; a learned rescue that runs and fails is forgotten at once. `0` learns nothing |
| `FETCH_RESCUE` | the rescues a refused page goes through, in order: `warmup`, `profiles`, `jina`, `browser`, `wayback`, `archive_today` |
| `TOR` | `{}` (default): the tor expert bundle (`tor.BUNDLE_VERSION`, 16.0.3 with tor 0.4.9.17 on 2026-11-25), downloaded on first use from dist.torproject.org (archive.torproject.org when dist has dropped the version), its sha256 checked against the value pinned in tor.py, unpacked into `tor/` in the data folder and recorded in `tor/bundle.json`; the first use in a process removes the folders of older bundle versions no tor in them runs, and the `.part` archive and `.unpack-*` folder of a download a kill cut short once they are an hour old; builds for windows on x86_64 and for linux and macos on x86_64 and aarch64, 19 to 34 mb by platform (windows x86_64 run live; the linux and macos archives checked offline on 2026-11-28, not run there yet). `{"command": ["path/to/tor", ...]}`: weltsuche starts that program. `{"socks": "127.0.0.1:9150"}`: a tor already running on this machine, a loopback address only. a tor weltsuche starts reads no torrc, keeps its state in `tor/data`, takes onion addresses only (`OnionTrafficOnly`), is spoken to over socks5h (no `.onion` name reaches dns), ends with weltsuche (the system's tie where there is one, and tor's own check every 15 s that weltsuche still runs, the only one on macos) and stops after 10 minutes without use |
| `TORRENTS_AND_ONION` | `False` (default): `download` refuses magnet links and .torrent addresses (and `resume` a torrent started before), aria2c runs with `--follow-torrent=false --enable-dht=false` and no trackers, the torrents and onion engines answer "off", the `torrents` and `onion` sets leave `search`'s description, and `fetch` refuses onion addresses, so tor never starts. `True`: all of these. the plugin sets it from its own setting "torrents and onion" (`/config`) through `--set`, over config.py |
| `DOWNLOAD_DIR` | where a download goes when the caller picks no `folder`, one folder per download: `""` (default) is `~/Downloads/weltsuche` |
| `DOWNLOAD_MAX_MB` | the most one download may hold (20000): a torrent past it is held before any byte of content, an http file past it stopped |
| `DOWNLOAD_KEEP_FREE_MB` | room a download leaves free on its drive (2000) |
| `DOWNLOAD_SEED_RATIO` | `0.0` (default): a complete torrent uploads nothing more; `1.0` seeds until as much was uploaded as downloaded |
| `DOWNLOAD_UPLOAD_KBPS` | upload limit while torrents download, kb/s (200; 0 is none) |
| `DOWNLOAD_STALL_S` | a torrent with no byte coming for this long is stopped (600) |
| `DOWNLOAD_CONNECTIONS` | connections to one server for an http download, 1 to 16 (8) |
| `DOWNLOAD_TRACKERS` | open trackers asked for every torrent's peers; the engines' magnet links carry none |
| `ARIA2_COMMAND` | `[]` (default): weltsuche's own aria2c (macos: the one on PATH); or a program of your own, `["/usr/bin/aria2c"]` |
| `ONION_SEARCH_DEADLINE_S` | the longest one onion engine may take for one search (120 s) |
| `BROWSER_WAIT_S`, `BROWSER_CHALLENGE_S` | seconds a page gets in the browser for its scripts, and for a javascript challenge to solve itself |
| `BROWSE_SESSIONS`, `BROWSE_TABS` | browse sessions open at once (3), tabs in one (6) |
| `BROWSE_IDLE_S` | a browse session unused this long is closed by the next browse call (900) |
| `BROWSE_ACTION_S`, `BROWSE_NAV_S` | seconds one browse step (15) and one page load (45) may take |
| `BROWSE_SNAPSHOT_CHARS` | characters of a snapshot in one reply (30000); `next_offset` reads on |
| `BROWSE_PASSWORDS` | whether browse types into a password field (False) |
| `CALL_DEADLINE_S` | every tool call answers within it (110 s): the limits below are cut to it less 5 s, and a call still running 5 s past it answers with an error |
| `FETCH_DEADLINE_S`, `FETCH_MANY_DEADLINE_S` | hard upper bounds for one page (120 s) and one fetch or search call with `read` (240 s), its searches included; a tool call cuts both to `CALL_DEADLINE_S` less 5 s |
| `CRAWL_DEADLINE_S` | hard upper bound for one walk of links with depth (115 s); a tool call cuts it to `CALL_DEADLINE_S` less 5 s, 105 s, about 16 pages of one site |
| `FILES_DEADLINE_S`, `FILES_ENGINE_BUDGET` | hard upper bound for one find_files call, its reads included (115 s); the most file dorks it sends one engine in one call (startpage 2, brave 1, ...; an engine not named gets 1) |
| `MARGINALIA_API_KEY` | marginalia's api key: `public` (default) is the key everyone shares and is often over its limit; a free non-commercial key of your own comes on request from contact@marginalia-search.com, then name `marginalia` in a set |
| `SEMANTICSCHOLAR_API_KEY` | semantic scholar's api key, sent as `x-api-key`: `""` (default) asks in the pool all keyless clients share, whose relevance search often answers http 429 (2026-11-28, 2026-11-30); a free key of your own comes from the form on semanticscholar.org/product/api (1 request a second), then name `semanticscholar` in a set |
| `OPENALEX_API_KEY` | openalex's api key, sent as `Authorization: Bearer`: `""` (default) asks keyless, on one $0.10 daily budget shared by everyone on the ip address (about 100 searches); a free key from openalex.org/settings/api has $1 a day of its own. the `mailto` of the old polite pool is ignored since february 2026 and not sent |
| `MAPS_DEADLINE_S` | hard upper bound for one places, place_details, route or distance_matrix call (100 s) |
| `REPO_DEADLINE_S`, `REPO_DOWNLOAD_DEADLINE_S`, `REPO_GREP_DEADLINE_S`, `REPO_PDF_DEADLINE_S` | hard upper bound for one repo call (110 s), and within it for one download (75 s; a fetch too slow for it, on a host that can leave files out, is listed by a tree-only fetch that keeps 30 s for itself), one grep (60 s; its child process is stopped 2 s after it) and reading a pdf's text (40 s), each cut to what is left of the call. a call past `REPO_DEADLINE_S` answers `not finished within 110 s (REPO_DEADLINE_S): ...` and keeps what finished for the next call |
| `FRONTENDS_PREFERRED` | frontend instances to try first, per libredirect key (`"redlib"`, `"nitter"`, ...) |
| `LOG_LEVEL` | `DEBUG`, `INFO`, `WARNING`, `ERROR` or `CRITICAL`; anything else stops the start with a config error. logs go to `weltsuche.log` in the data folder, which every running server appends to. the server that finds it past 5 mb (`app.LOG_ROTATE_BYTES`) renames it to `weltsuche.log.1` (one backup, replaced each time; `weltsuche.log.lock` serializes the rename), and the other servers open the new file at their next line. a program that holds the log open without delete sharing (an older weltsuche, a text editor) holds the rotation off until it lets go, with one warning per server; `serve` also writes them to stderr, other commands only with `--debug`. `serve` re-arms faulthandler's watchdog every second (`server.HEARTBEAT_S`): when its event loop does not come round for 30 s (`server.STALL_S`), every thread's stack goes into the log, written by the watchdog's own thread, and a warning says how long it stood still once it runs again |

## works well with

weltsuche reads the public web without a browser, accounts or keys. these
fill what it leaves out (checked 2026-10-03; the install lines are copied
from each project's readme):

| tool | adds | key | install |
|---|---|---|---|
| [playwright mcp](https://github.com/microsoft/playwright-mcp) | a real browser: javascript-only pages, logins, forms | no | `claude mcp add playwright npx @playwright/mcp@latest` |
| [claude in chrome](https://code.claude.com/docs/en/chrome) | your own chrome with your logins | a paid claude plan | `claude --chrome` |
| [paper-search-mcp](https://github.com/openags/paper-search-mcp) | semantic scholar, openalex, crossref, core, europe pmc, biorxiv; open-access pdfs | no (optional ones raise limits) | `uv tool install paper-search-mcp`, then its readme's claude code skill |
| [context7](https://github.com/upstash/context7) | current, version-specific library docs | free key, 1,000 calls a month | `npx ctx7 setup` |
| [deepwiki](https://docs.devin.ai/work-with-devin/deepwiki-mcp) | a wiki and q&a over any public github repository | no | `claude mcp add -s user -t http deepwiki https://mcp.deepwiki.com/mcp` |
| [docling mcp](https://github.com/docling-project/docling-mcp) | pdf and office files to text with ocr, for scans weltsuche cannot read | no | `uvx --from docling-mcp docling-mcp-server --transport stdio` as an mcp server |
| [exa](https://github.com/exa-labs/exa-mcp-server) | neural search: finds pages by meaning | works without a key, rate-limited | `claude plugin install exa@claude-plugins-official` |

claude code's Read tool reads pdfs page by page too; ranges of pages need
poppler's `pdftoppm` on the PATH.

## how it is put together

why it is built this way, what every engine and site does to a plain client,
the decisions and the gotchas: [knowledge.md](knowledge.md). what is not
built yet or still open: [TODO.md](../TODO.md).

```
.claude-plugin/       plugin.json (the plugin, and how claude code starts its server: uv run ...
                      python -m weltsuche serve), marketplace.json (this repo as its marketplace)
hooks/                hooks.json and session-start.txt, the context it prints at session start
skills/weltsuche/     the skill: SKILL.md (when and how claude uses the tools); operators.md,
                      dorks.md, playbooks.md and sources.md (read only when needed)
skills/weltsuche-*/   the topic skills: files, travel, shopping, projects, social, science,
                      legal, news, each one SKILL.md
pyproject.toml        dependencies; uv.lock pins them
weltsuche/
  config.example.py   every setting with its default
  app.py              the command line (serve, search, fetch, call, status, check, drift) and
                      the server's entry point
  drift.py            the drift command: what searxng's engines and 4get's scrapers changed
                      for the engines weltsuche shares since the last look (drift.json)
  server.py           the 20 mcp tools, their argument checks and error boundary, stdout hand-over
  models.py           every reply and state shape (pydantic), one definition each
  settings.py         config.py in the data folder, seeded from the example; config_faults
  search.py           fan-out, merge, rank; language from the script or a name; the escalation;
                      the discussion lane and its quota
  searxng.py          public searxng instances, the last escalation step
  nextcalls.py        the `next` field of a failed or empty reply
  research.py         searches plus the best pages read, round-robin, in one call
  angles.py           research's second round: the category a search's results name, the
                      angle queries, reciprocal rank fusion
  fetch.py            page loading, walls, rescues, extraction, route racing, paging
  extractworker.py    a page's extraction in a worker process, killed at its bound, ended
                      after an ocr job
  formats.py          pure readers: links, sitemaps, feeds, a page's embedded data, office
                      documents (doc, xls, xlsb, ppt, hwp and hwpx too), djvu (text layer, or
                      ocr of jb2 masks), iwork with its table cells,
                      rtf, eml, mht, ipynb, xps, csv,
                      gzip, content-disposition names
  forums.py           forum threads post by post (xenforo, discourse, phpbb, invision)
  pdftext.py          a pdf's text page by page (pypdf, pdfium, ocr), its form fields and
                      attached files, within a time budget and bounded memory
  legacyfonts.py      text set in legacy hindi fonts (kruti dev 010, devlys 010, walkman
                      chanakya 905) turned into unicode
  ocr.py              text in pictures: a scanned pdf's pages and image files, on this machine
  jsonshape.py        json from a server: anti-hijacking prefixes and jsonp, json_path, a big
                      answer shaped to fit a reply
  sites/              walled sites: their apis and embeds. one module per site or small group (reddit.py,
                      x.py, youtube.py, instagram.py with threads, codehosts.py for github and gitee,
                      shops.py for amazon and airbnb, pubmed.py with pmc, pub2web.py, kinopoisk.py,
                      bilibili.py, weibo.py, mastodon.py, ...),
                      common.py the requests, answers, page data and route types they share, table.py
                      the route table and match
  papers.py           the paper tool, and the open copy fetch reads behind a paywalled, thin or script-shell article page
  frontends.py        public frontend instances: list, parking, relevance
  links.py            the links tool: a page's links, a site's sitemap
  crawl.py            links with depth: a site or an open directory walked breadth first
  files.py            find_files: documents on web servers
  sitesearch/         site_search: a site's own search. models.py the reply and method shapes, site.py the
                      site, charsets and url templates, opensearch.py, platforms.py (detection, algolia),
                      forms.py, htmlhits.py, feeds.py (feeds and json answers), indexes.py (local docs
                      indexes), run.py (discovery, the tries, caching, site_search)
  dorks.py            operators: parse, rewrite per engine, the preset sets
  suggest.py          autocomplete from many engines
  maps.py             places and routes: google maps, openstreetmap as the fallback
  flights.py          google flights
  projects.py         find_projects
  repo/               repo: inside a repository, archive or package through git's protocol.
                      __init__.py the tool, limits.py every cap and deadline, models.py, source.py (urls),
                      transport.py (requests to forges), gitproto.py (pkt-lines, refs, fetch), pack.py,
                      archive.py (tar and zip), store.py, globs.py, actions.py (tree, files, overview,
                      read), grep.py, grepworker.py (the grep child, stdlib only), facts.py (host and
                      registry), download.py (getting a stored copy)
  request.py          http_request: one raw request through the browser sessions
  inspect_tool.py     inspect: a page's xhr and fetch calls and websockets in the browser, with
                      their replays; the capture store (captures/<id>/) and from_capture
  scriptscan.py       the script scan: the api endpoints and public search keys a page and its
                      own scripts name, read without running them (inspect's scripts=true,
                      sitesearch's algolia discovery)
  text.py             charset detection, visible text, shared text helpers
  net.py              curl_cffi sessions, cookies, spacing, block detection, the quota reader
                      (rate-limit headers), url and redirect vetting, the network state
  tolls.py            interstitials a browser passes on its own (cookie scripts, akamai, google's consent page, ...)
  anubis.py           the anubis proof-of-work toll, both protocol generations
  browser.py          camoufox, the real browser of the "browser" rescue and route
  tempdirs.py         the playwright driver's own temp folder per process (browser-tmp/), swept at start
  browse.py           browse: sessions in camoufox, refs, the cookie hand-off
  proc.py             this process and its children: the memory cap, children that end with it
  tor.py              tor: the expert bundle, the child process, its socks sessions
  pinned.py           programs downloaded on first use (tor, aria2c): pinned sha256, unpack, record
  downloads.py        download: aria2c as a child, its json-rpc, the records of every download
  onion.py            onion services: the abuse list, the csam filter, onion engine requests and pages
  state.py            breakers, spacing and pacing in state.db (sqlite), the cache on disk, the
                      lock between processes; the cache size cap
  runtime.py          the per-process bundle of the above
  ui.py               terminal output for the command line
  engines/            one module per engine (NAME, HOME, search()); common.py what they share,
                      __init__.py the registry and the wrapper that runs one engine
tests/                the offline test suite (saved pages, no network): `uv run pytest`;
                      test_<module>.py per module, test_engines_<group>.py per engine group,
                      helpers.py the stand-ins they share, test_fuzz.py random input
evals/                live evaluation cases and their runner
docs/reference.md     this file: tools, failures, routes, engines, settings
docs/knowledge.md     maintainer notes: engines, sites, decisions, gotchas
docs/landscape.md     similar tools and the gap list behind TODO.md
TODO.md               what is not built yet or still open
```

every engine module has a parser test against a saved answer in
`tests/pages/<engine>/` or a small one written in the test (a grep of
`tests/` for each module, 2026-11-28), which fails when the engine changes
its markup, before a language goes silent. TODO.md lists the tests that read
markup written by hand, an answer in an api's documented shape, or a
gitignored capture (naver's web test, which skips on every other clone)
where a committed real capture belongs. `tests/test_fuzz.py` gives every parser
random and hostile input and checks only that it raises nothing but its own
error types and stays within a time limit.
