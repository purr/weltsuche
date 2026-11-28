# weltsuche reference

everything the [readme](../README.md) leaves out: the skill's files, where
things live, the tools and their failures, how pages are read, the engines
and their filters, how weltsuche stays welcome, every setting, tools that
complement it, and the layout of the repository. why it is built this way:
[knowledge.md](knowledge.md).

## the skill

the general skill is five files, so claude pays only for what a task needs,
and eight topic skills sit beside it, each loaded only for its kind of task:

| file | loaded |
|---|---|
| `skills/weltsuche/SKILL.md` | when the skill is used: what the tools do, depth, where to look, the method, errors and retries, what to do when weltsuche cannot, pdfs |
| `skills/weltsuche/operators.md` | when claude needs search operators: what each engine understands (checked against their own help pages and live), examples by purpose |
| `skills/weltsuche/dorks.md` | when an operator's effect matters: the matrix measured per engine on 2026-11-24, how weltsuche rewrites operators, the presets |
| `skills/weltsuche/playbooks.md` | for one kind of task: travel, shops, science, social media, china, korea and japan, code, news |
| `skills/weltsuche/sources.md` | when the engines are not enough: where answers live by topic, sites with no engine here |
| `skills/weltsuche-files/SKILL.md` | documents on servers: find_files, crawl, the file presets, files in a repository |
| `skills/weltsuche-travel/SKILL.md` | flights, stays, places, routes and travel times |
| `skills/weltsuche-shopping/SKILL.md` | prices, used and sold, the shopping set per language and its params |
| `skills/weltsuche-projects/SKILL.md` | find_projects, repo, the code and package sets |
| `skills/weltsuche-social/SKILL.md` | posts and threads: what fetch reads per site, how to find them |
| `skills/weltsuche-science/SKILL.md` | the science and medical sets, the paper tool, supplements |
| `skills/weltsuche-legal/SKILL.md` | the legal set, queries in the court's language, reading a decision |
| `skills/weltsuche-news/SKILL.md` | the news set, dates, archived pages |

## where things live

| what | where |
|---|---|
| the plugin: mcp server `weltsuche`, skills `weltsuche:weltsuche` and `weltsuche:weltsuche-<topic>` | loaded in place from this checkout (a local-directory marketplace) |
| python environment, config.py, state, cache, cookies, log | `${CLAUDE_PLUGIN_DATA}` (`~/.claude/plugins/data/...`), kept across plugin updates |
| python itself, if the machine has none | uv's managed pythons |

`uv run python -m weltsuche status` in this folder prints the data folder of a
checkout; the plugin's own is `~/.claude/plugins/data/weltsuche-weltsuche`
(`${CLAUDE_PLUGIN_DATA}`): `uv run python -m weltsuche --data
~/.claude/plugins/data/weltsuche-weltsuche status` shows its state.

## the tools

tool calls run concurrently: the model can fetch several pages at once, and
each answer is a model from `weltsuche/models.py`, sent without fields that
still hold their default. a call with an argument the tool does not take, or
one that does not fit, is refused with `rejected: the arguments do not fit`
and the tool's field names, instead of running the defaults
(`server._misfit`). a reply of fetch, fetch_many, search, search_many,
research, site_search, find_files or http_request that failed or found
nothing carries `next`
(`nextcalls.py`): at most 4 calls worth making, each a tool name and its
arguments (another fetch route, the deep set, a query without a filter,
a search for a page's title). a route the reply already tried is never
suggested, and for a url that holds a secret, an onion address or a local
name nothing is suggested that would send it to an archive, the reader or
a search engine; the browser route still is, as it reads from this machine.
an onion search's reply carries no `next`, since no clear-web search or
autocomplete gets an onion query, and neither does a search that every
engine refused. a failed page's suggested search uses the words of its
address, since the title it showed is the error's or the wall's.

| tool | what it does |
|---|---|
| `research(queries, read, focus, max_chars, per_site, results)` | up to 8 searches (`MAX_QUERIES`) and the best `read` pages they found (6 by default, up to 30), read round-robin over the searches so every language gets read, at most `per_site` pages from one site (a google news link counts under the publisher its snippet names), a search limited to `sites` included: a caller who wants more of one site sets `per_site`. a search engine's own results page is not read (baidu's are `www.baidu.com/s?`, `m.baidu.com/s?` and `baidu.com/s?`; a `baijiahao.baidu.com/s?id=` article is read like any page). `focus` (`"auto"` uses each page's own query) returns only the passages that matter; without it a page that fits its share comes whole and a longer one as its passages for its query: for the words of the query that neither the hit's title nor the page's own title carries when those name more passages than fit, else for the whole query, so a pdf's cover, contents and method pages do not fill the share. when the titles carry every word of the query, the page's opening passage (`[at 0]`) comes first and its passages for the whole query fill the rest; the page's last note says which it got. a page that could not be read (it has an `error`; walls are errors) keeps its `error` and `tried` and gives its place to the next result not read, in the same round-robin order and `per_site` cap, one each, so `pages` can hold more than `read` entries; `skipped` then opens with `<url>: could not be read (see its page), replaced by the next result: <url>`, and the result read in its place loses its `past read=N` line. these reads begin only with 50 s of `FETCH_MANY_DEADLINE_S` left (`research.REPLACE_MIN_S`, 20 s, plus the 30 s of `REFOCUS_WAIT_S` kept for the passages; 20 s when `focus` and `max_chars` are both given, as no second read follows); with less, the failed page's notes say `research: too little was left of FETCH_MANY_DEADLINE_S to read the next result in its place: <url>`. every result not read is in `skipped` with the reason, and `summary` counts them: `...; K could not be read (see each page's error and tried), R of them replaced by the next results (see skipped); U results not read (see skipped)`, where U leaves out the replacement lines. the whole call, searches included, ends within `FETCH_MANY_DEADLINE_S` (240 s); with pages to read its searches end 60 s before that (`research.READ_MIN_S`). |
| `search(query, lang, region, engines, max_results, params, sites, exclude_sites, filetype, time, read, focus)` | one query, several engines in parallel, merged and ranked, best first. a hit several engines agree on ranks higher. `lang` may be a tag like `zh-TW` (which also sets the region), a language name (`"german"`) or left out: a query in chinese, japanese, korean, russian, hebrew, arabic, greek or thai script then gets that language, any other `DEFAULT_LANG`. `engines` names engines or sets; an unknown name is listed in the reply after the engines that ran. `sites` and `exclude_sites` become each web engine's operators, and every engine's hits are checked against them and against a `site:` or `-site:` typed into the query, whichever engine listed them: a hit off the sites is left out. the one exception is an engine's own unresolved redirect links (google `/url?`, brave `/go/v1/`, so360 `/link`), which stay. an engine that ignored the operators says so in its status (`1 of 3 hits left out by the site and file type filters; google ignored site: for 1 of them`). a site matches its host in either spelling, unicode or punycode, and a typed `site:` stays out of wikipedia's query and off its articles. `filetype` is checked on every engine's hits. `time` goes only to the engines with a date filter (`time` in their `PARAMS`): `summary` names the engines without one, an engine's status a value it takes but cannot apply (bing: every value, yahoo and bing_news: `year`), and hits carry no date to check. `read=N` answers as `research` does for this one query, with research's defaults: 8 results, at most 2 pages from one site. `engines` in the reply says per engine who answered, from the cache or not, and why the others did not; `summary` names them in one line. |
| `search_many(queries)` | up to 8 searches at once, results only. the call ends within 2 x `SEARCH_ENGINE_DEADLINE_S` (120 s); a query not started by then answers `not started within ...`. |
| `fetch(url, lang, max_chars, offset, raw, focus, rescue, route, fresh)` | one slice of a page's text with title, author, date and the page's own description, in the shape `kind` names (the readme's "reply shapes"); `next_offset` continues a long page. `focus` (a few words, up to 200 characters) returns only the passages that mention the most of them, in page order, each marked `[at N]` with its offset. a word joined by underscores (`E_Sarbeco_F`, `WHO_AM_I`) counts whole as well as by its parts, so a focus of such a word alone (`a_b`) matches passages instead of answering that it has no word of three letters or more. the passages of a numbered reference list (two or more entries like `[19] FINK, CHRISTIAN: ...`, `7. Corman, Müller, Costabel, ... 2012` or `1. Smith, J. & ...`) come after every other passage that matches, however many of the words they hold. research, paper and find_files pick their passages the same way. `rescue=false` answers with the first failure; `route` forces one way (`direct`, `wayback`, `archive_today`, `jina`, `browser`); `fresh` skips the cache. `url` is the address to cite, `via` what was actually read, `notes` what the text is and lacks, `tried` the routes that failed first, `error` why nothing could be read, `partial` that the page is incomplete for a reason that may pass, `cached` that it came from the cache. see "reading pages". |
| `fetch_many(requests)` | up to 10 pages (`MAX_PAGES`) in one call: the way to read urls already in hand (search hits, links on a page). each entry is a full fetch call. a request without its own `max_chars` gets a share of a fixed text budget (`FETCH_MANY_BUDGET_CHARS`, 48,000 characters), never more than `FETCH_MAX_CHARS`, so asking for more urls at once returns less of each; `focus` on each cuts that further, and the reply is kept under `FETCH_MANY_REPLY_MAX_CHARS` (64,000). one url's failure never drops the others' pages. `focus` is applied only within the call's deadline: past it a page comes back without focus, with a note that says so. |
| `links(url, match, same_site, max_links, sitemap)` | a page's links with their anchor text (up to 300), filtered by a regex or plain words, or with `sitemap` the site's sitemap urls (robots.txt `Sitemap` lines, `/sitemap.xml`), each with its `lastmod`. the page is read as `fetch` reads it. |
| `crawl(url, depth, max_pages, max_links, match, prefer, same_site, lang, fresh)` | a site walked breadth first from one page (depth up to 4, up to 60 pages, 1,000 links), or an open directory listing (apache, nginx, iis, s3, gcs) with sizes and dates; login, admin and cart pages and key files are skipped. an apache listing's view links (`?C=M;O=A`) are matched case-sensitively, as apache writes them. |
| `find_files(query, filetypes, langs, sites, max_results, read, focus, scan_pages, crawl_dirs, fresh)` | documents on web servers: file dorks over the engines that take them (up to 4 types, 3 languages, 5 sites), download links checked by their headers, result pages opened for their links to files, open directories walked, and the folder of each found file asked whether it lists itself. key, credential, config, log and dump types are refused. |
| `site_search(site, query, max_results, read, focus, method, lang, fresh)` | one site's own search (discourse, phpbb, xenforo, vbulletin, invision, smf, discuz, flarum, nodebb, mediawiki, wordpress, shopify, woocommerce, magento, algolia, read the docs, sphinx, mkdocs, lemmy, mastodon, opensearch, a search form), with web engines and `site:` when it fails. soft hyphens and direction marks are stripped from titles and snippets. a site whose host cannot be read (`http://[::1`) answers `not searched: Invalid IPv6 URL`. |
| `dork_search(preset, query, lang, region, engines, types, time, limit, max_results)` | a ready operator set (`files`, `directories`, `docs`, `papers`, `forums`, `reviews`, `discussions`, `news`), each query on one engine in its dialect, within about 100 s. |
| `dorks(query, engines)` | what each operator means and the exact query each web engine is sent; no network. |
| `suggest(query, lang, region, engines, alphabet, max_per_engine, fresh)` | autocomplete from google, bing, duckduckgo, yahoo, yahoo japan, brave, qwant, ecosia, baidu, so360, yandex, naver, daum, seznam, youtube, bilibili, amazon, ebay, taobao, wikipedia and google trends, ranked by how many engines agree. a query longer than 200 characters is cut at a word boundary only when that keeps at least 100 of them, else at 200. |
| `places(query, near, radius_m, max_results, lang, region, fresh)`, `place_details(place, popular_times, lang, region, fresh)` | google maps without a key (openstreetmap when google refuses): up to 60 places with rating, address, hours and coordinates; one place in full with its reviews. "near me", "near me now", "nearby", "in my area" and "in der Nähe" count as near me (google's guess of this machine's position, said in the reply); "car park" searches parking. a google consent page in front of a maps request (from an EU exit ip) is answered with its "reject all" form and the request sent again; the stand-in consent cookies (`maps.CONSENT_COOKIES`) go out only while the session holds no SOCS cookie of its own. |
| `route(origin, destination, mode, via, lang, region, fresh)`, `distance_matrix(origins, destinations, mode, lang, fresh)` | directions (up to 8 stops) with google's live-traffic time, alternatives and a maps link; travel times for up to 10 by 10 pairs; when the routers fail, every cell carries the table's error. route's google directions answer google's consent page as places does (distance_matrix asks openstreetmap's routers only). |
| `flights(origin, destination, date, return_date, adults, children, seat, max_stops, currency, lang, max_results, airlines, max_price, fresh)` | google flights fares, times, legs with flight numbers and planes, the cheapest and the best (up to 60), and the url to open. `cheapest` is over every itinerary found and says when it is outside the list shown. a negative `max_price`, or an airline code that is neither 2-character iata nor `STAR_ALLIANCE`, `ONEWORLD`, `SKYTEAM`, answers `not searched: ...`; a search stops after 100 s or 2 network faults. from an EU exit ip google's consent page is answered with "reject all" once per profile session, and its SOCS cookie stays in the session's cookie file; a consent page that cannot be answered, or comes back, ends the search with an error saying no further profile was asked. a toll net could not pay is a wall for that profile (`a wall on the way: ...`), not an internal error. |
| `find_projects(query, like, kinds, langs, max_results)` | software for an idea, or alternatives to a project, from github, gitlab, codeberg, gitee, npm, crates.io, pypi, awesome lists, show hn, alternativeto and reddit, merged by repository. |
| `repo(url, action, path, glob, pattern, ref, max_results, context, line, offset, max_chars, case_sensitive, literal, fresh)` | inside one repository (any git host), an archive url or a package (`npm:`, `pypi:`, `crates:`): overview, tree, files by glob, read, grep, through git's own protocol without a login. `case_sensitive` and `literal` (the pattern as plain text) shape grep. read cuts a line too long for one reply; `next_offset` reads on, and an `offset` inside a long line starts there. an `http://` url of a self-hosted forge is read over http, the known forges always over https. grep through grep.app: `total` counts the matching lines in the files read, `matched_files` is grep.app's count of files. a file link to a path that does not exist names close matches; a path an archive holds twice is listed once (the last copy, as an unpacker writes it) with a note. |
| `paper(id_or_url, focus, max_chars, offset)` | a paper's metadata (title, authors, journal, date, doi, pmid, pmcid, arxiv id, abstract, licence) and its legally open full text, from a doi (doi.org links too), a pmid, a pmcid, an arxiv id or an article url. metadata comes from the article page's citation_*, dc.*, prism.* tags and json-ld, crossref, openalex, europe pmc and arxiv's api; an elsevier url that names only its pii gets its doi from crossref. the full text is looked for in this order: the article page (not when it is under 8,000 characters, a paywall or a script shell that says `Full text loading...`; `tried` then names it, as in `article page: <url>: a shell: the page says 'Full text loading...' where its script puts the article`) and its citation_fulltext_html_url and citation_pdf_url, openalex's open locations, semantic scholar's openAccessPdf, a pmc article's jats xml (ncbi efetch, then europe pmc; each table a line a row, with its footnotes) and its pmc page, biorxiv and medrxiv, arxiv's html then pdf, core, and an author's copy found by searching the exact title as a pdf (kept only when the copy opens with that title). `fulltext_url` and `fulltext_via` say where the text came from, `tried` every route that failed. shadow libraries are never asked or read, and unpaywall is not asked (its api wants an email address in every request). without an open copy `error` says so and the metadata and abstract still come back. `focus`, `offset`, `max_chars` and `next_offset` work as in fetch. within 110 s (`papers.PAPER_DEADLINE_S`), of which the article page's read, its rescues included, gets at most 40 s (`papers.ARTICLE_READ_S`), so the registries and the open copies still get their turn behind a walled publisher page. a call that runs out of time keeps the doi, the metadata found so far and `tried`, its error names the route it stopped at, and it is not cached. an api answer of another shape than its docs (semantic scholar, biorxiv and medrxiv, core) is a line in `tried`, and openalex authorships without a name are left out of `authors`. an id or url that holds an onion address is refused at once (`refused: an onion address is read through tor by fetch; the paper tool asks clear-web registries and search engines`), and an onion address that a registry or the page names as a copy is never read: `tried` says `<route>: refused, an onion address, read through tor only when it is asked for itself`. |
| `http_request(url, method, params, headers, cookies, form, json_body, body, profile, session, fresh_session, warmup, follow_redirects, as_, find, json_path, max_chars, offset, response_id)` | one raw request through the browser sessions: the api a page loads its data from, a form posted back, a flow over several calls in one cookie jar. `as_` reads the answer as `auto`, `text`, `html` or `json`; `follow_redirects=false` returns a redirect as it is; `fresh_session` empties the session's jars first; `json_path` and `find` pick parts of a long answer, and `response_id` reads a kept answer again (30 minutes) without sending anything. the one tool that sends headers the model chose and the only one that can change something on a server (POST, PUT, PATCH, DELETE). on another origin, of the caller's headers only `Accept`, `Accept-Language`, `Content-Type`, `Referer` and `User-Agent` go on, and credentials never do. the reply leaves out `set-cookie` values (`cookies_set` names the cookies). a `Host` header naming an address or a name of this machine or the local network is refused. an answer that echoes a withheld value, or a `{cookie:NAME}` value of 8 or more characters (`request.MASK_MIN_CHARS`), shows the placeholder in its place, in its json-escaped (php's `\/` too), percent-encoded and html-escaped spellings as well, also when it is read again through `response_id`. a secure cookie is never filled into a plain http request (`... a secure cookie, which goes out over https only`). a body that holds a withheld value goes to no other origin: neither an http redirect nor a toll's page (a meta refresh) that leads to another origin is followed with it, and the refusal names both origins. |
| `inspect(url, wait_s, match, max_calls)` | the page loaded in the real browser (the same request vetting as the browser route), and the xhr and fetch calls its scripts make while it loads and for `wait_s` after (6 s by default, at most 30; the watch ends early once nothing has been in flight for 2.5 s). each call: method, url, request headers, a body excerpt, status, content type, size, and for a json answer its top-level keys and an excerpt; `match` keeps the calls whose url matches a regex, `max_calls` (20, at most 50) caps the list. each call carries `replay`, the `http_request` arguments that send it again in a session whose jar holds the browser's cookies for the hosts called. cookie values never appear: a header that echoes a cookie becomes `{cookie:NAME}`, and any other value that looks like a credential (an authorization header, a field named like a secret, a jwt) becomes `{withheld:NAME}` and is listed in `withheld`. a cookie of another site that a script carries in a call is withheld as `{withheld:NAME}` too, an authorization header is always withheld whole, and so are multipart fields named like a secret. the json excerpt of each answer shows its credential-like and cookie-valued fields as `<withheld>`; the secret-named query values of the `Referer` and of `final_url` show as `…`, `final_url` drops its fragment, and json nested past about 1,000 levels is neither shown nor replayed (named in `withheld`). the values are kept in this process's memory only, and `http_request` fills them in for that session and the origin (scheme, host and port) each was captured on, nowhere else: a `{withheld:NAME}` sent to the same host over another scheme or port is refused. onion addresses are refused; a url that carries a login or a secret-named parameter is opened in the browser only, with a note. |
| `engines_status(detail)` | what rests (engines, hosts, frontend instances, the browser, spacing) and for how long, the cache, whether the browser is ready; a per-store breaker such as `amazon:amazon.de` is listed as an engine (`what: "engine"`); `detail: "engines"` also lists every engine, every set's members and the filters each engine takes. |

an exception inside weltsuche comes back as an answer that names the tool and
the failure, and its traceback goes to `weltsuche.log` in the data folder; it
never ends as a bare "error executing tool". replies are plain text content,
not mcp structured content, so claude reads the compact json once, unescaped.
a reply with the web's words opens with the key `untrusted`, a warning not
to follow instructions found in it; `search_many` and `fetch_many` answer
`{"untrusted": ..., "searches": [...]}` and `{"untrusted": ..., "pages":
[...]}`. every tool declares `anthropic/maxResultSizeChars` 200,000
(`server.REPLY_MAX_CHARS`): claude code saves an undeclared tool's reply to
a file once it is longer than 50,000 characters, and each tool's own size
target stays under the declared one.

several `fetch` calls sent in one turn run at the same time too, and the
first design relied on that instead of a batch tool. measured usage showed
the model never sends them together: across 35 sessions, 204 fetch calls came
one per turn, each waiting for its reply, while `search_many`, which takes a
list, was used as a list every time. a tool shaped as a list gets batched; an
instruction to call a single-url tool several times does not. hence
`fetch_many`. what costs tokens is still the text, which `focus` cuts.

every failure tells the model whether a retry can help:

| failure | the model sees | retry |
|---|---|---|
| engine rate limit (429, github, stack exchange quota) | `rate limited, resting Ns, retry after that` | after N seconds |
| engine server error (5xx) | `server error, resting Ns, retry after that` | after N seconds (`Retry-After`, else `BREAKER_RATE_LIMIT_S`) |
| engine network error (timeout, dns, reset) | `network error, resting Ns, retry after that` | after `BREAKER_NETWORK_S` |
| captcha, challenge, 403 | `blocked, resting 3600s` | after an hour, other engines meanwhile |
| a 4xx the query caused, an api's error message | `the engine rejected the query, rephrase or use another engine` | no; rephrase |
| github code search without a login | `needs a github login: ... gh auth login` | after the login, picked up within 5 minutes |
| markup drift, a weltsuche bug | `parser found nothing usable ...`, `internal error, a weltsuche bug`; for a full results page, or a feed that does not parse, the engine's `raw` holds its first 300 characters of visible text (never an onion engine's) | no |
| every web engine of a `search`, `search_many` or `research` search failed, or every engine of the global index it asked failed or found nothing while other web engines answered | `escalation: <why>` in `summary` (`escalation: every web engine asked failed`, `escalation: every engine of the global index failed or found nothing (startpage, duckduckgo) while baidu answered`), then `escalation <step>: ...` per step, with the step's engines (`deep`'s, `browser:<engine>`, `searxng:<host>`) in `engines` | the steps of `SEARCH_ESCALATION` ran already |
| the browser's first use | `the browser (camoufox, a download of about 1.3 gb, once) is still downloading after 90s; it goes on in the background, retry in a few minutes` | in a few minutes |
| page: network error, 429, 5xx | `network error, worth a retry later`, `http 503: ... retry in Ns` | once, later |
| page: incomplete (download out of time, failed transcript or readme, thin fallback) | `partial: true`, not cached | later, when the missing part matters |
| page: refused url, 404, not text, unreadable pdf | `refused: ...`, `http 404`, ... | no |

## reading pages

`fetch` loads a page the way a browser would and returns text, or an `error`
that says why not. errors are never cached, so a later try goes out again.

| case | what `fetch` does |
|---|---|
| `file://`, another scheme, localhost, a private or link-local address, a redirect to one | refused before the request; curl is then pinned to the addresses that passed, so a dns answer that changes in between (dns rebinding) cannot redirect the connection, and the address it connected to is checked again before any body is read. a fetched page can ask the model to fetch something; this keeps that on the public web |
| the browser route | a proxy auto-config file refuses connections to private, loopback and unresolvable addresses for every hop, popup and speculative connection; the browser does not preconnect or prefetch, and uses ipv4 only, so an ipv6-only site is not reached through it |
| anubis proof-of-work gate | paid, as a browser pays it, then the page is loaded. the toll requests are vetted like any page and never follow a redirect. no toll posts to another site |
| any other bot wall (a short page with a captcha, "prove your humanity" or "cookies must be enabled") | `error: blocked: the page is a bot wall`, with `raw_excerpt`: the first 300 characters of its visible text. a page or a reader's text of a few lines (up to 600 characters of visible text) with a captcha's words (人机验证, 请完成安全验证, подтвердите, что запросы отправляли вы) is one too (`blocked: the page is a bot wall (...)`, `jina: the page it rendered is a bot wall (...)`) and is rescued; 验证码, введите символы and я не робот do not count, since sign-in and contact forms show them |
| a page answered with http 412 (ruishu's javascript challenge on chinese government sites, bilibili's refusal of a session without its cookies) | the rescues, as for a 403. ruishu's challenge is named (`blocked: ruishu javascript challenge at ...`) and skips the warm-up and the other profiles, which meet it again; the reader, the browser and the archives follow |
| google's consent page (consent.google.com, in front of google pages from an EU exit ip) | answered with its "reject all" form the way a browser without javascript answers it (the javascript form of the page through its `<noscript>` page `/ml`), then the page asked for is loaded; the notes say `answered a google consent page on the way (google_consent)` |
| a page with no readable text (a javascript app shell or bot check) | `error: no readable text`, with `raw_excerpt` |
| a doi link or a publisher's article page (nejm, sciencedirect, springer, wiley, the lancet, nature, eurosurveillance, ...) that fails, is under 8,000 characters, is a paywall or is a script shell, whose own line says `Full text loading...` where its script puts the article (pub2web journals such as eurosurveillance and annual reviews). a table or figure page of an article (`/content/table/...`, `/content/figure/...`) is read as it is | the paper's open copy, found as `paper` finds it; `url` stays the page asked for, `via` names the copy, and a note says why (`the article page was a shell: the page says 'Full text loading...' where its script puts the article; ...`). a script shell with no open copy is read through the browser, which runs its script (with rescues on and `browser` in `FETCH_RESCUE`); `via` is then `browser`, or the address the browser ended on. otherwise the page as it came, with a note and the routes in `tried`; such a shell is not cached, and unless the browser rendered it a note says `route='browser'` runs its script. the copy gets what is left of `FETCH_DEADLINE_S` after the page: with less than 4 s left (`fetch.RESCUE_MIN_LEFT_S`) none is looked for, the page comes back partial (not cached) and a note says so; a search the deadline cuts returns the page as it came, not cached, with the routes asked so far in `tried` and a note naming where it stopped |
| a google news link (`news.google.com/rss/articles/...`) | the publisher's page it leads to, decoded through google's own batchexecute call, cited by the publisher's url with a note naming the google link; read as any page when it cannot be decoded. a link that decodes to an onion address is refused (`refused: the google news link leads to an onion address, which is read through tor only when it is asked for itself`). the link itself answered http 503 to a plain client (2026-11-26) |
| charset declared only in `<meta>` (kakaku.com, shift_jis) | decoded by that declaration, as a browser does |
| the article extractor keeps under a fifth of the visible text | the full visible text, with a note saying so (rfc 9110: 442,397 characters instead of 5,220). code blocks keep their indentation |
| a short line of running text whose words are links (anond.hatelabo.jp's keyword links, wiki links) | kept in the text: the extractor dropped every such line with two links or more as a link farm, so its links are unwrapped first (in fetch, fetch_many, research and paper). pages cached before are read again (fetch cache version 7) |
| an archived copy (the wayback rescue, `route='wayback'`) | the newest copy that is the page, out of the 200 newest captures of distinct content the site served with http 200: an html copy with under 500 characters of text is passed over, and so is every capture of about its size (within 1.5 times) in the archive's index, at most 3 copies read. notes name each copy passed over with its date and why, and how many captures were skipped as the same. when no copy read is more than thin, the newest thin one comes back with the note `every copy read was thin or failed; this is the newest thin one, maybe a placeholder: <dates and reasons>`, partial when an archive failure or the fetch's deadline cut the walk. an error after copies passed over names them (`(newer copies were not the page: ...)` after an archive failure, `(and so were the copies of ...)` otherwise) and the captures skipped as the same size or not read |
| very little text in a big html page | the text, a note that the page is built by javascript, and `description`, which often carries the gist |
| a pdf | its text, the first 300 pages, a note for unreadable pages; a scan without a text layer, a password-protected pdf and one larger than `FETCH_MAX_BYTES` are errors |
| an image, audio, video or archive | `error: not a text document`, known from the headers, so nothing is downloaded (a radio stream included) |
| a body past `FETCH_MAX_BYTES`, or one still downloading after `TIMEOUT_S` | the transfer is stopped there and the text is marked as cut |
| a site that walls off plain clients | read through its routes, below |
| a `.onion` address | read through tor only, in every format above, at most 8 mb held in memory; never cached, and neither is a page whose own address holds an onion address; never sent to a rescue, an archive, the reader or the browser (`route` other than `direct` is refused). the address is checked against ahmia's abuse list and the csam filter at every redirect hop, a redirect off `.onion` is refused, media is refused whatever its type says, and every text of the page and of the reply's slice is judged before it is shown. a tor2web gateway or an archive's copy of an onion page is refused: read the `.onion` address itself. first use downloads tor, and the page's notes say so; while tor starts, the error says how far it got and when to call again |

### walled sites and their routes

a plain client reads nothing from reddit (javascript bot check), x, instagram,
threads, bluesky and crates.io (javascript apps), youtube (a page whose only
text is its footer), tiktok (captcha), stack exchange (403), naver blog (the
post sits in a frame) or pubmed (a cookie check). each has routes, tried in
order: the site's own public api or embed where one exists, public frontends,
archives. the next route starts when one fails or takes longer than six
seconds (two at most at once); the first good answer wins. every route that
failed first is listed in `tried`.

| site | routes, in order (`sites/table.py`) | what comes back |
|---|---|---|
| reddit | reddit itself, redlib frontends, arctic shift archive, pullpush archive (the archives for posts only) | the post and its comment tree: from reddit itself the post page and up to 2 further comment pages (`REDDIT_MORE_PAGES`), in the page's own sort. the note names that sort (`131 of 22715 comments, sorted by Q&A`, `sorted by best`) and why the rest is unread: the page cap, with `?sort=top`, `new` or `old` in the url for another order, or a loader of a form the reader does not know, named and not sent. `N comments have more replies than shown` counts comments, not the button that loads the next top-level ones. redlib 2 of 7 instances answered (2026-09-29) |
| x / twitter (also fixupx.com, fxtwitter.com, vxtwitter.com, nitter.net links) | posts: fxtwitter api (v2, then v1), twitter's syndication api, vxtwitter api, nitter; profiles: fxtwitter, nitter, the syndication timeline; searches: fxtwitter's search api | text, counts, community note; nitter 1 of 7 (2026-09-29) |
| youtube | a video: youtube's player api; a channel, playlist or other page: its page data; then invidious | title, channel, views, description and the transcript (manual track in `lang`, else the auto-generated one) |
| instagram | the page's own data for posts and profiles, instagram's embed page for posts, kittygram frontends | a profile's bio, counts and latest posts; a post's caption and likes |
| tiktok | the page's data (videos and profiles), tiktok's oembed (videos) | caption, author, counts, sound; a profile's bio and counts |
| threads | threads' embed page for posts, the page's data for profiles | a post and its counts |
| bluesky | bluesky's public api, posts and profiles | a post and its replies, a profile |
| telegram (`t.me/channel/123`, `t.me/channel`) | the post's embed page; a channel's `t.me/s/` feed | a channel post's text, date and views (2026-10-03) |
| linkedin jobs (a job page, a job search) | linkedin's guest job api, then the page itself | a job ad, or the jobs a search lists; profiles and posts have no route |
| quora | quora's page data for a question page, then quetre | the question and its answers; quetre 0 of 22 (2026-09-29) |
| imdb (titles, names) | imdb's graphql api, then libremdb | a title's or person's facts; libremdb 0 of 23 (2026-09-29) |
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
| pubmed (`pubmed.ncbi.nlm.nih.gov/123/`) | ncbi's e-utilities | citation, title, authors and abstract (2026-10-03) |
| amazon product (`/dp/ASIN`, `/gp/product/ASIN`, any store) | the amazon engine's session | price, rating, availability, bullet points, description, details |
| airbnb room (`/rooms/ID` on any airbnb domain) | the room's page on airbnb.com, or on the airbnb host it hands the language over to: its own data and json-ld | kind, capacity, ratings, superhost, description; the price for dates is in the search results (2026-10-03) |
| any server with mastodon's paths (`/@user`, `/@user/123`) | the server's mastodon api, then the page itself | a post with its replies, or a profile's latest posts |

frontend instances come from libredirect's list
(`github.com/libredirect/instances`, refreshed daily, cached a day), after the
ones in `FRONTENDS_PREFERRED` (`redlib.catsarch.com` for reddit). an instance
that fails is skipped for six hours by every process; a 404 does not count,
since it speaks about the post, not the instance. a frontend's answer only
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
| duckduckgo | bing | every language except ko | html endpoint, honours a region code |
| brave | own | every language without a list of its own (not zh, ru, ko, cs, sk) | country as a cookie; rate-limits quickly when several sessions search |
| wikipedia | own | every language | the language edition's search api; its hits count half in the merge |
| baidu | own | zh | opens the homepage first for its cookie |
| yandex | own | ru | captchas sometimes; rests an hour when it does |
| naver | own | ko | korea's own search engine; read through the click-tracking attribute `data-heatmap-target`, since its class names change with every build |
| naver_blog | own | ko | naver's blog tab: korean reviews, buying advice and experience reports |
| yahoo | bing | every language except zh and ko | its own ranking of bing's index; answers only a safari fingerprint (chrome, firefox and android got an empty http 500, 2026-11-24) |
| so360 | own | zh | so.com, china's second engine; links through `so.com/link` |
| daum | own | ko | kakao's engine: tistory blogs, cafes and dcinside threads next to naver |
| seznam | own | cs, sk | czech and slovak pages the global engines rank far down |
| marginalia | own | nobody (in `deep`) | the small, text-heavy web; answers bot traffic with a wait page first |
| google | google | nobody (in `deep`) | www.google.com as an old opera mini phone sees it: every current browser gets a javascript-only page; often http 403 after one or two searches |
| bing | bing | nobody (in `deep`) | serves decoy results to clients it distrusts; the decoy check drops them, ask for it explicitly if you want to test it |

google answers every current browser with a javascript-only page; the
`google` engine reads the basic page google still serves old feature phones
and is often refused. startpage is the google index without that.

### code, package, developer, paper and vertical engines

none of these is a default: name them in `engines`, or name a set. a set
(`ENGINE_SETS`) stands for its engines in the search language, so
`engines: ["code"]` with `lang: "zh"` asks github and gitee. these indexes
match keywords, not sentences (github returns nothing unless every word
appears): 2 to 4 words work best.

| set | `*` | zh | ja | ko | ru | pt, es |
|---|---|---|---|---|---|---|
| `code` | github, codeberg, gitlab | github, gitee | | | | |
| `codesearch` | github_code, grepapp | | | | | |
| `dev` | hackernews, stackexchange | juejin, csdn, v2ex | qiita, zenn, stackexchange | velog | habr, stackexchange | stackexchange |
| `packages` | npm, crates | | | | | |
| `science` | pubmed, arxiv, openalex, crossref | | | | | |
| `medical` | pubmed, europepmc, clinicaltrials, openfda, ema, uniprot, ncbi_gene, chembl, pubchem | | | | | |
| `legal` | courtlistener, eurlex, bailii, rechtsinformationen | | | | | |
| `news` | google_news, bing_news | | | | | |
| `video` | youtube | youtube, bilibili | | | | |
| `images` | bing_images | | | | | |
| `books` | openlibrary | | | | | |

`legal` with `lang: "de"` is rechtsinformationen and eurlex.

the web sets: `deep` is every web engine that serves the language (for
questions the defaults found too little on), `forums` reddit and hacker
news, `shopping` the shops below, `onion` the onion engines further down. sets of your own go in `ENGINE_SETS` in
config.py, and a site whose own search is closed becomes a site engine in
`SITE_ENGINES`, for example `"forums_audio": ("startpage",
["audiosciencereview.com", "head-fi.org"])`: one request,
`site:audiosciencereview.com OR site:head-fi.org query`.

| engine | source | notes |
|---|---|---|
| github | github's repository search api | takes github's qualifiers: `topic:mcp language:rust stars:>100 pushed:>2026-01-01`; 30 searches a minute signed in, 10 anonymous |
| github_code | github's code search api | exact code; needs a github login (10 a minute) |
| grepapp | grep.app | exact code across a million github repositories, no login |
| codeberg | codeberg's api | forgejo repositories, most starred first |
| gitlab | gitlab.com's api | projects, most starred first |
| npm | the npm registry's search api | packages with version and weekly downloads |
| crates | crates.io's api | rust crates; asked with the session's browser fingerprint, since a plain client user agent gets http 403 (measured 2026-11-24) |
| gitee, gitcode | startpage with `site:gitee.com` / `site:gitcode.com` | site engines (`SITE_ENGINES`): gitee's own search answers anonymous clients with nothing. they rest with startpage |
| reddit | duckduckgo with `site:reddit.com` | a site engine: reddit's own search is behind a javascript check; `fetch` reads the threads |
| openalex | openalex's api | papers from every field, with citation counts and open-access links; about 100 searches a day per ip address without a key |
| crossref | crossref's api | the doi registry: every article, chapter and report a publisher registered |
| semanticscholar | semantic scholar's api | papers; in no set, name it in `engines` |
| hackernews | algolia's hacker news api | stories; a hit links to the discussion, the snippet names the story's link |
| stackexchange | the stack exchange api's excerpt search | stack overflow, or its ru, ja, pt and es edition by `lang`; links to the question, which `fetch` reads with its answers; 300 requests a day without a key, shared with `fetch` |
| qiita | qiita's search page (json inside) | japanese; best match first (the public api sorts by date) |
| zenn | zenn's search api | japanese articles |
| juejin, csdn | their search apis | chinese articles |
| v2ex | sov2ex | the chinese developer forum |
| habr | habr's search api | russian articles |
| velog | velog's graphql api | korean developer blogs |
| pubmed | ncbi's e-utilities | biomedical papers, most relevant first; `fetch` a hit for its abstract |
| arxiv | arxiv's export api (atom) | preprints; plain words must all appear (english stop words left out, since arxiv's index keeps none), arxiv's own syntax (`ti:`, `au:`, `cat:`, `AND`) passes as it is |
| europepmc | europe pmc's rest api | pubmed, pmc full texts, preprints, patents and guidelines; a hit says whether its full text is open, its pmcid and citation count |
| clinicaltrials | clinicaltrials.gov api v2 | one study a hit: nct number, phase, status, whether results are posted, conditions, interventions, sponsor, start, enrolment |
| openfda | api.fda.gov's drug labels | brand and generic name, maker, label date, boxed warning, indication; the link is the same label on dailymed. 1,000 keyless requests a day per address, 240 a minute. only a query that holds a field:value pair (`openfda.brand_name:keytruda`, `_exists_:boxed_warning`) is sent as openfda's own syntax; any other query, one with a colon between plain words included, has its words quoted and joined by AND |
| ema | the european medicines agency's daily json report of all medicines | ema's site search answers plain clients with a security gate (http 401, 2026-11-25), so the report (about 5 mb, 2,765 records on 2026-11-25) is downloaded twice a day and searched here: status, substance, therapeutic area, authorisation date, orphan, conditional and prime flags. a report without medicine records reads as markup drift (`parser found nothing usable ...`) |
| uniprot | rest.uniprot.org | proteins: accession, organism, genes, length, function; uniprot's own syntax (`gene:`, `reviewed:true`) passes |
| ncbi_gene | ncbi's e-utilities on db=gene | symbol, name, organism, location, aliases, summary; spaced in pubmed's request queue and rested with it, so the medical set keeps to e-utilities' 3 requests a second |
| chembl | chembl's rest api | molecules and targets, with the best measured ic50, ki, kd or ec50 of the first molecule: three requests per search. when the third (the first molecule's activities) fails with a server error, a 4xx, a timeout or a changed answer, the molecules and targets come back without activities; a 429 or a wall still rests chembl |
| pubchem | pug rest | looks compounds up by name: the whole query, then its longer words one by one ("erdafitinib FGFR3" finds erdafitinib); formula, weight, inchikey, smiles |
| courtlistener | courtlistener's results page | us opinions, federal and state, ranked by relevance. its rest api wants a token for search (v4 401, v3 403, 2026-11-25) |
| eurlex | eur-lex's quick search | eu law and the eu courts' case law in the 24 official languages; a hit names its celex number and links the text in the query's language. when eur-lex walls the plain client (aws waf's javascript challenge, http 202), its results page is read in the real browser, and the hits read that way link the english text |
| bailii | bailii's own search, behind an anubis toll the session pays | uk, irish and echr judgments with neutral citation, date and court |
| rechtsinformationen | rechtsinformationen.bund.de ("neuris", in its test phase) | the german federal courts' decisions that rechtsprechung-im-internet.de publishes, with the same document numbers; that portal's own search needs a form tied to its session |
| google_news | google news rss of the language and country | up to 100 articles with publisher and date; `time` becomes google's `when:` operator. links are google redirects, which `fetch` reads as the publisher's page. asked first as firefox (chrome got google's sorry page, 2026-11-26), at least 15 s apart (`ENGINE_GAPS`). dates in utc, from the feed's own offset |
| bing_news | bing news rss | the publishers' own links; `time` is bing's interval filter, which has no year. dates in utc, from the feed's own offset |
| youtube | innertube's search (the web client) | title, channel, duration, views, upload age; `time` is the upload-date filter. region cn is searched without a country: with `gl=CN` every search answered an error card (2026-11-26) |
| bilibili | the api bilibili's search page calls | title, uploader, duration, plays, upload date; asked from a session that opened bilibili.com first (cold: http 412). http 412 and the api codes -412 and -352 (risk control) rest it `BREAKER_BLOCK_S` as a block, the codes -799 and -509 (too many requests) as a rate limit |
| bing_images | the results bing's image page loads while scrolling | the page an image is on, the image's address and size. asked first as safari: chrome got empty answers and decoy images (2026-11-26) |
| openlibrary | open library's search api | authors, first year, editions, whether the internet archive lends or shows a scan, an isbn; `lang` prefers editions in that language |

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

the github login: with `GITHUB_AUTH = "gh"` (the default) weltsuche runs
`gh auth token` once per process, keeps the token in memory and sends it to
api.github.com only. without the github cli, or logged out, github searches
anonymously and `github_code` answers "needs a github login"; `gh auth login`
once fixes that. `check` says which mode is active.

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
  the slot is claimed in `state.json` under a lock shared by every
  weltsuche process before the wait, so several claude code sessions cannot
  fire at the same moment; fetches from different hosts do not wait for each
  other. a request whose engine was parked while it waited is not sent.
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
- a 429 or a 5xx rests the engine `BREAKER_RATE_LIMIT_S` (or `Retry-After`,
  up to `BREAKER_BLOCK_S`); a captcha, challenge page or 403 rests it
  `BREAKER_BLOCK_S`, a redirect loop `BREAKER_RATE_LIMIT_S`, a network error
  `BREAKER_NETWORK_S`. any other 4xx rests nothing: the query caused it.
  refusal phrases only
  count on a page that yielded no results, so a snippet quoting "captcha" does
  not park an engine. the news feeds and bing images are judged the same way:
  a "just a moment" or "verify you are human" page served with http 200 rests
  them `BREAKER_BLOCK_S`. before a block counts, the request goes out again at
  once under each profile of `IMPERSONATE_FALLBACKS` (own session and cookie
  jar each); only when all were refused does the engine rest, and a shop
  engine with a fallback (amazon, ebay, airbnb) answers through web engines
  with `site:` meanwhile. an engine's own requests rotate too
  (`net.ROTATE_ON_WALL`): engines read their answers themselves, and before
  that a wall under the first profile rested the engine with no other tried.
  google_news starts with firefox and bing_images with safari and rotate on
  from there; yahoo stays on safari, the one profile it answers. no captcha solving. the challenges it does
  answer ask for compute, not for a human: anubis's proof-of-work toll
  (startpage, and pages `fetch` reads), and reddit's javascript check,
  answered as its own script answers it (a token doubled into its form,
  `sites/reddit.reddit_answer`). other javascript bot checks are not
  answered; such sites are read through their routes, and `fetch`'s rescue
  chain (profiles, jina reader, the camoufox browser, wayback,
  archive.today, `FETCH_RESCUE`) takes every other refused page.
- a results page where no hit mentions the query is a decoy and is dropped,
  not cached. a shop that answers a query it has nothing for with its
  nearest matches (idealo, `LOOSE_MATCHES`) has found nothing instead: ok
  with no results, a "weak matches" note, `nothing found by idealo` in the
  summary, not cached. a json api that matches through fields its hits do
  not show (`HIDDEN_MATCHES`: pubchem, chembl, uniprot, ncbi_gene,
  clinicaltrials, europepmc, openfda, ema) is not judged for decoys.
- a parser that finds hits but no usable link reports markup drift, and so
  does an api answer without its documented result list
  (rechtsinformationen, clinicaltrials, europepmc, uniprot, openlibrary,
  chembl, ncbi_gene, pubmed); an empty list is no results. one entry of
  another shape than its api documents, or a hit whose title, url or
  snippet is no string, is left out with a line in weltsuche.log and the
  rest kept; the answer is drift only when no hit is left.
- a search of the `search`, `search_many` or `research` tool (`search` with
  `read` included) on which every web engine it asked failed runs the steps
  of `SEARCH_ESCALATION` within what is left of `SEARCH_ENGINE_DEADLINE_S`:
  the `deep` set's engines not asked yet, then one engine's results page in
  the real browser (`browser:<engine>`), then public searxng instances from
  searx.space's list (`searxng:<host>`, at most `SEARXNG_MAX_INSTANCES`).
  so does a search on which every engine of the global index it asked (the
  `deep` set's engines for every language, wikipedia aside: startpage,
  google, duckduckgo, brave, yahoo, bing, marginalia) failed or found
  nothing while other web engines answered (baidu and so360 for zh, yandex,
  naver, seznam, or wikipedia): its deep and browser steps then ask only the
  engines of the global index, and what they find is merged with the hits
  the search had. `SEARCH_ESCALATION_GLOBAL_INDEX = False` limits escalation
  to searches on which every web engine failed. a search that asks an onion
  engine never escalates to the clear web, also when it names clear-web
  engines next to the onion ones. the searches that dork_search,
  find_files, site_search's web fallback, find_projects and paper run for
  themselves do not escalate. the summary says why the search went on
  (`escalation: every web engine asked failed`, `escalation: every engine of
  the global index failed or found nothing (startpage, duckduckgo) while
  baidu, so360 answered`), and each step leaves a note of its own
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
- results and fetched pages are cached `CACHE_TTL_S` in `cache/`.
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
environment variables and no secrets; the github login stays with the github
cli.

| key | meaning |
|---|---|
| `ENGINES_BY_LANG` | engine list per language, `"*"` is the fallback |
| `REGION_BY_LANG` | default country per language; a language not listed is searched without one |
| `DEFAULT_LANG` | language when the caller gives none and the query's script does not tell: a lowercase code of 2 or 3 letters (`"en"`); anything else stops the start with a config error |
| `ENGINE_SETS` | named engine lists per language (`code`, `codesearch`, `dev`, `packages`, `science`, `medical`, `legal`, `deep`, `forums`, `onion`, `news`, `video`, `images`, `books`, `shopping`) a caller can pass in `engines` |
| `SITE_ENGINES` | sites searched through a web engine with `site:`: name -> (carrier engine, [domains]); a group of domains is one request, `site:a OR site:b query`, about eight domains at most |
| `SITE_GAP_S` | the least seconds between two `site:` queries on one carrier (15 s), before its own `ENGINE_GAP_S` |
| `SAFE_SEARCH` | `"off"`, `"moderate"` (each engine's own default) or `"strict"`, on brave, bing, bing_images, yahoo, startpage and yandex; `"off"` also has redlib show nsfw posts |
| `GITHUB_AUTH` | `"gh"` borrows the github cli's login, `"none"` stays anonymous |
| `MAX_RESULTS`, `PER_ENGINE_RESULTS` | merged results returned, results asked from each engine |
| `SEARCH_ENGINE_DEADLINE_S` | the longest one engine may take for one search, its queue included (60 s); past it the engine answers "timed out" and the others carry the query. a `site:` query whose turn on its carrier (`SITE_GAP_S`) would come later than this is not sent: it answers "not sent: ..." |
| `SEARCH_ESCALATION` | what a search of `search`, `search_many` or `research` does when every web engine it asked failed (or its global index did, see `SEARCH_ESCALATION_GLOBAL_INDEX`), step by step until one finds something: `"deep"`, `"browser"`, `"searxng"` (all three by default; `[]` for none). a step named twice stops the start (`SEARCH_ESCALATION: 'deep' named more than once; each step runs once`). see "how it stays welcome" |
| `SEARCH_ESCALATION_GLOBAL_INDEX` | `True` (default): a search whose engines of the global index all failed or found nothing while other web engines answered escalates too, its deep and browser steps asking only the global index; `False`: only a search on which every web engine failed escalates |
| `SEARXNG_MAX_INSTANCES` | the most public searxng instances one search asks, one after the other (3) |
| `ENGINE_GAP_S`, `JITTER_S` | spacing between requests to one engine or one host, random extra wait |
| `ENGINE_GAPS` | a wider gap between two searches of one engine, on top of `ENGINE_GAP_S` (brave and google_news 15 s); an engine's gap spaces each of its per-store breakers too (`ENGINE_GAPS["amazon"]` every amazon store). a turn, or a fallback carrier's turn, that would come past the engine's deadline is not sent: it answers "not sent: ..." |
| `BREAKER_RATE_LIMIT_S`, `BREAKER_BLOCK_S`, `BREAKER_NETWORK_S` | rest after a rate limit or server error, after a challenge page every profile met, after a network error |
| `CACHE_TTL_S` | cache lifetime, seconds |
| `CACHE_MAX_MB` | the most the cache may hold on disk (200 mb); the oldest entries go first, checked at start and while running. each entry lives as long as its reader's ttl; nothing is pruned by age at start |
| `TIMEOUT_S` | per request: a download is cut only when its server sends nothing for this long |
| `MEMORY_CAP_MB` | the most memory one process may commit (4096 mb): a job object on windows, `RLIMIT_DATA` on linux, nothing on macos; `serve` and every command but `check` run under it |
| `IMPERSONATE` | curl_cffi browser profile |
| `IMPERSONATE_FALLBACKS` | profiles a refused request goes out again under, each with its own cookie jar, before anything counts as blocked |
| `WARM_UP_EVERY_S` | how often one session may open a site's front page after meeting a wall, per host |
| `TOLL_WAIT_MAX_S` | the longest a meta refresh's own delay is waited out |
| `FETCH_MAX_CHARS` | default text per fetch reply, counted in latin-script characters: a page in a dense script (chinese, japanese, korean) gets about a quarter as many, for the same tokens |
| `FETCH_MAX_BYTES` | download cap for html and text |
| `PDF_MAX_BYTES` | the largest pdf fetch downloads (2 gb), kept on disk and read page by page |
| `PAGES_IN_FLIGHT` | page reads one process runs at once (8); past four times this many waiting, a new read is refused for a while |
| `FETCH_RESCUE` | the rescues a refused page goes through, in order: `warmup`, `profiles`, `jina`, `browser`, `wayback`, `archive_today` |
| `TOR` | `{}` (default): the tor expert bundle (`tor.BUNDLE_VERSION`, 16.0.3 with tor 0.4.9.17 on 2026-11-25), downloaded on first use from dist.torproject.org (archive.torproject.org when dist has dropped the version), its sha256 checked against the value pinned in tor.py, unpacked into `tor/` in the data folder and recorded in `tor/bundle.json`; builds for windows, linux and macos on x86_64 and aarch64 (windows x86_64 checked live). `{"command": ["path/to/tor", ...]}`: weltsuche starts that program. `{"socks": "127.0.0.1:9150"}`: a tor already running on this machine, a loopback address only. a tor weltsuche starts reads no torrc, keeps its state in `tor/data`, takes onion addresses only (`OnionTrafficOnly`), is spoken to over socks5h (no `.onion` name reaches dns), ends with weltsuche and stops after 10 minutes without use |
| `ONION_SEARCH_DEADLINE_S` | the longest one onion engine may take for one search (120 s) |
| `BROWSER_WAIT_S`, `BROWSER_CHALLENGE_S` | seconds a page gets in the browser for its scripts, and for a javascript challenge to solve itself |
| `FETCH_DEADLINE_S`, `FETCH_MANY_DEADLINE_S` | hard upper bounds for one fetch (120 s) and one fetch_many or research call (240 s), research's searches included |
| `CRAWL_DEADLINE_S` | hard upper bound for one crawl call (115 s, about 18 pages of one site) |
| `FILES_DEADLINE_S`, `FILES_ENGINE_BUDGET` | hard upper bound for one find_files call, its reads included (115 s); the most file dorks it sends one engine in one call (startpage 2, brave 1, ...; an engine not named gets 1) |
| `MAPS_DEADLINE_S` | hard upper bound for one places, place_details, route or distance_matrix call (100 s) |
| `FRONTENDS_PREFERRED` | frontend instances to try first, per libredirect key (`"redlib"`, `"nitter"`, ...) |
| `LOG_LEVEL` | `DEBUG`, `INFO`, `WARNING`, `ERROR` or `CRITICAL`; anything else stops the start with a config error. logs go to `weltsuche.log` in the data folder, rotated at start past 5 mb; `serve` also writes them to stderr, other commands only with `--debug` |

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
skills/weltsuche/     the skill: SKILL.md (when and how claude uses the tools); operators.md,
                      dorks.md, playbooks.md and sources.md (read only when needed)
skills/weltsuche-*/   the topic skills: files, travel, shopping, projects, social, science,
                      legal, news, each one SKILL.md
pyproject.toml        dependencies; uv.lock pins them
weltsuche/
  config.example.py   every setting with its default
  app.py              the command line (serve, search, fetch, call, status, check) and the
                      server's entry point
  server.py           the 23 mcp tools, their argument checks and error boundary, stdout hand-over
  models.py           every reply and state shape (pydantic), one definition each
  settings.py         config.py in the data folder, seeded from the example; config_faults
  search.py           fan-out, merge, rank; language from the script or a name; the escalation
  searxng.py          public searxng instances, the last escalation step
  nextcalls.py        the `next` field of a failed or empty reply
  research.py         searches plus the best pages read, round-robin, in one call
  fetch.py            page loading, walls, rescues, extraction, route racing, paging
  formats.py          pure readers: links, sitemaps, feeds, a page's embedded data, office
                      documents, csv, gzip, content-disposition names
  forums.py           forum threads post by post (xenforo, discourse, phpbb, invision)
  pdftext.py          a pdf's text page by page, within a time budget and bounded memory
  jsonshape.py        json from a server: anti-hijacking prefixes and jsonp, json_path, a big
                      answer shaped to fit a reply
  sites/              walled sites: their apis and embeds. one module per site or small group (reddit.py,
                      x.py, youtube.py, instagram.py with threads, codehosts.py for github and gitee,
                      shops.py for amazon and airbnb, pubmed.py, bilibili.py, weibo.py, mastodon.py, ...),
                      common.py the requests, answers, page data and route types they share, table.py
                      the route table and match
  papers.py           the paper tool, and the open copy fetch reads behind a paywalled, thin or script-shell article page
  frontends.py        public frontend instances: list, parking, relevance
  links.py            the links tool: a page's links, a site's sitemap
  crawl.py            the crawl tool: a site or an open directory walked breadth first
  files.py            find_files: documents on web servers
  sitesearch/         site_search: a site's own search. models.py the reply and method shapes, site.py the
                      site, charsets and url templates, opensearch.py, platforms.py (detection, algolia),
                      forms.py, htmlhits.py, feeds.py (feeds and json answers), indexes.py (local docs
                      indexes), run.py (discovery, the tries, caching, site_search)
  dorks.py            operators: parse, explain, rewrite per engine, the preset sets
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
  inspect_tool.py     inspect: a page's xhr and fetch calls in the browser, with their replays
  text.py             charset detection, visible text, shared text helpers
  net.py              curl_cffi sessions, cookies, spacing, block detection, url and redirect
                      vetting, the network state
  tolls.py            interstitials a browser passes on its own (cookie scripts, akamai, google's consent page, ...)
  anubis.py           the anubis proof-of-work toll, both protocol generations
  browser.py          camoufox, the real browser of the "browser" rescue and route
  proc.py             this process and its children: the memory cap, children that end with it
  tor.py              tor: the expert bundle's download and check, the child process, its socks sessions
  onion.py            onion services: the abuse list, the csam filter, onion engine requests and pages
  state.py            breakers, spacing and cache on disk, locked and atomic; the cache size cap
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

most engines have a parser test against a saved answer in
`tests/pages/<engine>/` or a small one written in the test, which fails
when the engine changes its markup, before a language goes silent. TODO.md
lists the engines without one. `tests/test_fuzz.py` gives every parser
random and hostile input and checks only that it raises nothing but its own
error types and stays within a time limit.
