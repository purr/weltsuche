# weltsuche reference

everything the [readme](../README.md) leaves out: the skill's files, where
things live, the tools and their failures, how pages are read, the engines
and their filters, how weltsuche stays welcome, every setting, tools that
complement it, and the layout of the repository. why it is built this way:
[knowledge.md](knowledge.md).

## the skill

the skill is five files, so claude pays only for what a task needs:

| file | loaded |
|---|---|
| `skills/weltsuche/SKILL.md` | when the skill is used: what the tools do, depth, where to look, the method, errors and retries, what to do when weltsuche cannot, pdfs |
| `skills/weltsuche/operators.md` | when claude needs search operators: what each engine understands (checked against their own help pages and live), examples by purpose |
| `skills/weltsuche/dorks.md` | when an operator's effect matters: the matrix measured per engine on 2026-11-24, how weltsuche rewrites operators, the presets |
| `skills/weltsuche/playbooks.md` | for one kind of task: travel, shops, science, social media, china, korea and japan, code, news |
| `skills/weltsuche/sources.md` | when the engines are not enough: where answers live by topic, sites with no engine here |

## where things live

| what | where |
|---|---|
| the plugin: mcp server `weltsuche`, skill `weltsuche:weltsuche` | loaded in place from this checkout (a local-directory marketplace) |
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
(`server._misfit`).

| tool | what it does |
|---|---|
| `research(queries, read, focus, max_chars, per_site, results)` | up to 8 searches (`MAX_QUERIES`) and the best `read` pages they found (6 by default, up to 30), read round-robin over the searches so every language gets read, at most `per_site` pages from one site. `focus` (`"auto"` uses each page's own query) returns only the passages that matter; without it a page that fits its share comes whole and a longer one as its passages for its query. every result not read is in `skipped` with the reason. the whole call, searches included, ends within `FETCH_MANY_DEADLINE_S` (240 s); with pages to read its searches end 60 s before that (`research.READ_MIN_S`). |
| `search(query, lang, region, engines, max_results, params, sites, exclude_sites, filetype, time, read, focus)` | one query, several engines in parallel, merged and ranked, best first. a hit several engines agree on ranks higher. `lang` may be a tag like `zh-TW` (which also sets the region), a language name (`"german"`) or left out: a query in chinese, japanese, korean, russian, hebrew, arabic, greek or thai script then gets that language, any other `DEFAULT_LANG`. `engines` names engines or sets; an unknown name is listed in the reply after the engines that ran. `sites`, `exclude_sites`, `filetype` and `time` become each engine's operators and are enforced on every engine's hits. `read=N` answers as `research` does for this one query, with research's defaults: 8 results, at most 2 pages from one site. `engines` in the reply says per engine who answered, from the cache or not, and why the others did not; `summary` names them in one line. |
| `search_many(queries)` | up to 8 searches at once, results only. the call ends within 2 x `SEARCH_ENGINE_DEADLINE_S` (120 s); a query not started by then answers `not started within ...`. |
| `fetch(url, lang, max_chars, offset, raw, focus, rescue, route, fresh)` | one slice of a page's text with title, author, date and the page's own description, in the shape `kind` names (the readme's "reply shapes"); `next_offset` continues a long page. `focus` (a few words, up to 200 characters) returns only the passages that mention the most of them, in page order, each marked `[at N]` with its offset. `rescue=false` answers with the first failure; `route` forces one way (`direct`, `wayback`, `archive_today`, `jina`, `browser`); `fresh` skips the cache. `url` is the address to cite, `via` what was actually read, `notes` what the text is and lacks, `tried` the routes that failed first, `error` why nothing could be read, `partial` that the page is incomplete for a reason that may pass, `cached` that it came from the cache. see "reading pages". |
| `fetch_many(requests)` | up to 10 pages (`MAX_PAGES`) in one call: the way to read urls already in hand (search hits, links on a page). each entry is a full fetch call. a request without its own `max_chars` gets a share of a fixed text budget (`FETCH_MANY_BUDGET_CHARS`, 48,000 characters), never more than `FETCH_MAX_CHARS`, so asking for more urls at once returns less of each; `focus` on each cuts that further, and the reply is kept under `FETCH_MANY_REPLY_MAX_CHARS` (64,000). one url's failure never drops the others' pages. `focus` is applied only within the call's deadline: past it a page comes back without focus, with a note that says so. |
| `links(url, match, same_site, max_links, sitemap)` | a page's links with their anchor text (up to 300), filtered by a regex or plain words, or with `sitemap` the site's sitemap urls (robots.txt `Sitemap` lines, `/sitemap.xml`), each with its `lastmod`. the page is read as `fetch` reads it. |
| `crawl(url, depth, max_pages, max_links, match, prefer, same_site, lang, fresh)` | a site walked breadth first from one page (depth up to 4, up to 60 pages, 1,000 links), or an open directory listing (apache, nginx, iis, s3, gcs) with sizes and dates; login, admin and cart pages and key files are skipped. an apache listing's view links (`?C=M;O=A`) are matched case-sensitively, as apache writes them. |
| `find_files(query, filetypes, langs, sites, max_results, read, focus, scan_pages, crawl_dirs, fresh)` | documents on web servers: file dorks over the engines that take them (up to 4 types, 3 languages, 5 sites), download links checked by their headers, result pages opened for their links to files, open directories walked, and the folder of each found file asked whether it lists itself. key, credential, config, log and dump types are refused. |
| `site_search(site, query, max_results, read, focus, method, lang, fresh)` | one site's own search (discourse, phpbb, xenforo, vbulletin, invision, smf, discuz, flarum, nodebb, mediawiki, wordpress, shopify, woocommerce, magento, algolia, read the docs, sphinx, mkdocs, lemmy, mastodon, opensearch, a search form), with web engines and `site:` when it fails. soft hyphens and direction marks are stripped from titles and snippets. |
| `dork_search(preset, query, lang, region, engines, types, time, limit, max_results)` | a ready operator set (`files`, `directories`, `docs`, `papers`, `forums`, `reviews`, `discussions`, `news`), each query on one engine in its dialect, within about 100 s. |
| `dorks(query, engines)` | what each operator means and the exact query each web engine is sent; no network. |
| `suggest(query, lang, region, engines, alphabet, max_per_engine, fresh)` | autocomplete from google, bing, duckduckgo, yahoo, yahoo japan, brave, qwant, ecosia, baidu, so360, yandex, naver, daum, seznam, youtube, bilibili, amazon, ebay, taobao, wikipedia and google trends, ranked by how many engines agree. a query longer than 200 characters is cut at a word boundary only when that keeps at least 100 of them, else at 200. |
| `places(query, near, radius_m, max_results, lang, region, fresh)`, `place_details(place, popular_times, lang, region, fresh)` | google maps without a key (openstreetmap when google refuses): up to 60 places with rating, address, hours and coordinates; one place in full with its reviews. "near me", "near me now", "nearby", "in my area" and "in der Nähe" count as near me (google's guess of this machine's position, said in the reply); "car park" searches parking. |
| `route(origin, destination, mode, via, lang, region, fresh)`, `distance_matrix(origins, destinations, mode, lang, fresh)` | directions (up to 8 stops) with google's live-traffic time, alternatives and a maps link; travel times for up to 10 by 10 pairs; when the routers fail, every cell carries the table's error. |
| `flights(origin, destination, date, return_date, adults, children, seat, max_stops, currency, lang, max_results, airlines, max_price, fresh)` | google flights fares, times, legs with flight numbers and planes, the cheapest and the best (up to 60), and the url to open. `cheapest` is over every itinerary found and says when it is outside the list shown. a negative `max_price`, or an airline code that is neither 2-character iata nor `STAR_ALLIANCE`, `ONEWORLD`, `SKYTEAM`, answers `not searched: ...`; a search stops after 100 s or 2 network faults. |
| `find_projects(query, like, kinds, langs, max_results)` | software for an idea, or alternatives to a project, from github, gitlab, codeberg, gitee, npm, crates.io, pypi, awesome lists, show hn, alternativeto and reddit, merged by repository. |
| `repo(url, action, path, glob, pattern, ref, max_results, context, line, offset, max_chars, case_sensitive, literal, fresh)` | inside one repository (any git host), an archive url or a package (`npm:`, `pypi:`, `crates:`): overview, tree, files by glob, read, grep, through git's own protocol without a login. `case_sensitive` and `literal` (the pattern as plain text) shape grep. read cuts a line too long for one reply; `next_offset` reads on, and an `offset` inside a long line starts there. an `http://` url of a self-hosted forge is read over http, the known forges always over https. grep through grep.app: `total` counts the matching lines in the files read, `matched_files` is grep.app's count of files. a file link to a path that does not exist names close matches; a path an archive holds twice is listed once (the last copy, as an unpacker writes it) with a note. |
| `http_request(url, method, params, headers, cookies, form, json_body, body, profile, session, fresh_session, warmup, follow_redirects, as_, find, json_path, max_chars, offset, response_id)` | one raw request through the browser sessions: the api a page loads its data from, a form posted back, a flow over several calls in one cookie jar. `as_` reads the answer as `auto`, `text`, `html` or `json`; `follow_redirects=false` returns a redirect as it is; `fresh_session` empties the session's jars first; `json_path` and `find` pick parts of a long answer, and `response_id` reads a kept answer again (30 minutes) without sending anything. the one tool that sends headers the model chose and the only one that can change something on a server (POST, PUT, PATCH, DELETE). on another origin, of the caller's headers only `Accept`, `Accept-Language`, `Content-Type`, `Referer` and `User-Agent` go on, and credentials never do. the reply leaves out `set-cookie` values (`cookies_set` names the cookies). a `Host` header naming an address or a name of this machine or the local network is refused. |
| `engines_status(detail)` | what rests (engines, hosts, frontend instances, the browser, spacing) and for how long, the cache, whether the browser is ready; `detail: "engines"` also lists every engine, every set's members and the filters each engine takes. |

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
| markup drift, a weltsuche bug | `parser found nothing usable ...`, `internal error, a weltsuche bug` | no |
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
| any other bot wall (a short page with a captcha, "prove your humanity" or "cookies must be enabled") | `error: blocked: the page is a bot wall` |
| a page with no readable text (a javascript app shell or bot check) | `error: no readable text` |
| charset declared only in `<meta>` (kakaku.com, shift_jis) | decoded by that declaration, as a browser does |
| the article extractor keeps under a fifth of the visible text | the full visible text, with a note saying so (rfc 9110: 442,397 characters instead of 5,220). code blocks keep their indentation |
| very little text in a big html page | the text, a note that the page is built by javascript, and `description`, which often carries the gist |
| a pdf | its text, the first 300 pages, a note for unreadable pages; a scan without a text layer, a password-protected pdf and one larger than `FETCH_MAX_BYTES` are errors |
| an image, audio, video or archive | `error: not a text document`, known from the headers, so nothing is downloaded (a radio stream included) |
| a body past `FETCH_MAX_BYTES`, or one still downloading after `TIMEOUT_S` | the transfer is stopped there and the text is marked as cut |
| a site that walls off plain clients | read through its routes, below |
| a `.onion` address | read through tor only, in every format above, at most 8 mb held in memory; never cached, never sent to a rescue, an archive, the reader or the browser (`route` other than `direct` is refused). the address is checked against ahmia's abuse list and the csam filter at every redirect hop, a redirect off `.onion` is refused, media is refused whatever its type says, and every text of the page and of the reply's slice is judged before it is shown. a tor2web gateway or an archive's copy of an onion page is refused: read the `.onion` address itself. first use downloads tor, and the page's notes say so; while tor starts, the error says how far it got and when to call again |

### walled sites and their routes

a plain client reads nothing from reddit (javascript bot check), x, instagram,
threads, bluesky and crates.io (javascript apps), youtube (a page whose only
text is its footer), tiktok (captcha), stack exchange (403), naver blog (the
post sits in a frame) or pubmed (a cookie check). each has routes, tried in
order: the site's own public api or embed where one exists, public frontends,
archives. the next route starts when one fails or takes longer than six
seconds (two at most at once); the first good answer wins. every route that
failed first is listed in `tried`.

| site | routes, in order | measured 2026-09-29 |
|---|---|---|
| reddit | redlib frontends, arctic shift archive, pullpush archive | redlib 2 of 7 instances; the archives give the post and its comment tree |
| x / twitter (also fixupx.com, fxtwitter.com links) | posts: fxtwitter api, then nitter; profiles: nitter, then fxtwitter's profile | fxtwitter: text, counts, community note, no replies; nitter 1 of 7 |
| youtube | youtube's player api, then invidious | title, channel, views, description and the transcript (manual track in `lang`, else the auto-generated one); invidious 2 of 7 |
| instagram | kittygram frontends, instagram's embed page | a post's caption and likes |
| tiktok | tiktok's oembed | a video's caption; profiles have no route (proxitok 0 of 14) |
| threads | threads' embed page | a post and its counts |
| bluesky | bluesky's public api | a post and its replies |
| telegram (`t.me/channel/123`) | the post's embed page | a channel post's text, date and views (measured 2026-10-03) |
| naver blog (`blog.naver.com/id/123`, `PostView.naver`) | the mobile page, `m.blog.naver.com` | the post itself (measured 2026-10-03) |
| crates.io (`crates.io/crates/name`) | crates.io's api | description, version, downloads, repository and the readme (measured 2026-10-03) |
| pubmed (`pubmed.ncbi.nlm.nih.gov/123/`) | ncbi's e-utilities | citation, title, authors and abstract (measured 2026-10-03) |
| medium | the page itself, then libmedium | libmedium only when medium's own page is thin or fails |
| stack exchange (stack overflow and its ru/ja/pt/es editions, superuser, serverfault, askubuntu, *.stackexchange.com) | the stack exchange api | a question and up to 30 answers, best first; 300 requests a day without a key |
| a file on github, codeberg or gitlab (`/blob/`, `/src/`, `/-/blob/` urls) | the raw file | github's file page shows line numbers only, gitlab's is javascript |
| a github repository (`github.com/owner/repo`) | github's api (with the github cli's login when there is one), then the page itself | description, stars, forks, language, license, topics, last push, open issues, and the readme |
| gitee | gitee's public api | a repository's facts and readme, or one file; every gitee page is a bot wall (http 405) |
| amazon product (`/dp/ASIN`, `/gp/product/ASIN`, any store) | the amazon engine's session | price, rating, availability, bullet points, description, details; a cold session gets an interstitial instead (measured 2026-10-03) |
| airbnb room (`/rooms/ID` on any airbnb domain) | the room's page on airbnb.com: its own data and json-ld | kind, capacity, ratings, superhost, description; the price for dates is in the search results (measured 2026-10-03) |

frontend instances come from libredirect's list
(`github.com/libredirect/instances`, refreshed daily, cached a day), after the
ones in `FRONTENDS_PREFERRED` (`redlib.catsarch.com` for reddit). an instance
that fails is skipped for six hours by every process; a 404 does not count,
since it speaks about the post, not the instance. a frontend's answer only
counts when it mentions the url's own words, because some instances serve
their status page on every path. quora (quetre 0 of 22) and imdb (libremdb
0 of 23) have no route and come back as `blocked` or with their http error.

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

### code, package, developer and paper engines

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

the web sets: `deep` is every web engine that serves the language (for
questions the defaults found too little on), `forums` reddit and hacker
news, `shopping` the shops below. sets of your own go in `ENGINE_SETS` in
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

### shop and stay engines

the `shopping` set is amazon and ebay, plus kleinanzeigen for `lang: "de"`;
airbnb is named on its own. they take `params`, one vocabulary mapped to each
site's own filters (the search tool lists them per engine):

| engine | params | what to know |
|---|---|---|
| amazon | `price_min`, `price_max`, `sort` (relevance, price_asc, price_desc, newest, rating) | the region picks the store (de: amazon.de, gb: amazon.co.uk, jp: amazon.co.jp); the session opens the store's front page first, since a cold one gets the automated-access page; `price_asc` lists accessories first, so give `price_min` too; sponsored hits are marked |
| ebay | `price_min`, `price_max`, `sort` (relevance, price_asc, price_desc, newest, ending), `condition` (new, used), `sold` | `sold: true` lists what sold and for how much; akamai's bot manager answers 403 after a few requests and ebay then rests an hour; meanwhile `site:ebay.de` on startpage finds listings |
| kleinanzeigen | `price_min`, `price_max`, `location` (postcode or town), `radius_km`, `sort` (newest, price_asc) | the place becomes the site's own id through its place suggestions; paid "top" ads come first in every order; ad pages read well through `fetch` |
| airbnb | `checkin`, `checkout` (yyyy-mm-dd), `adults`, `children`, `price_min`, `price_max` (per night), `room_type` (entire, private, shared, hotel) | the query is the place; prices are totals for the dates (per night without dates); result links carry the dates |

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
  not park an engine. before a block counts, the request goes out again at
  once under each profile of `IMPERSONATE_FALLBACKS` (own session and cookie
  jar each); only when all were refused does the engine rest, and a shop
  engine with a fallback (amazon, ebay, airbnb) answers through web engines
  with `site:` meanwhile. no captcha solving. the one challenge it does
  answer is anubis's proof-of-work toll (startpage, and pages `fetch`
  reads), which asks for compute, not for a human. javascript bot checks
  (reddit's) are not answered; such sites are read through their routes,
  and `fetch`'s rescue chain (profiles, jina reader, the camoufox browser,
  wayback, archive.today, `FETCH_RESCUE`) takes every other refused page.
- a results page where no hit mentions the query is a decoy and is dropped,
  not cached. a parser that finds hits but no usable link reports markup
  drift, not "no results".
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
| `ENGINE_SETS` | named engine lists per language (`code`, `codesearch`, `dev`, `packages`, `science`, `deep`, `forums`, `onion`, `shopping`) a caller can pass in `engines` |
| `SITE_ENGINES` | sites searched through a web engine with `site:`: name -> (carrier engine, [domains]); a group of domains is one request, `site:a OR site:b query`, about eight domains at most |
| `SITE_GAP_S` | the least seconds between two `site:` queries on one carrier (15 s), before its own `ENGINE_GAP_S` |
| `SAFE_SEARCH` | `"off"`, `"moderate"` (each engine's own default) or `"strict"`, on brave, bing, yahoo, startpage and yandex; `"off"` also has redlib show nsfw posts |
| `GITHUB_AUTH` | `"gh"` borrows the github cli's login, `"none"` stays anonymous |
| `MAX_RESULTS`, `PER_ENGINE_RESULTS` | merged results returned, results asked from each engine |
| `SEARCH_ENGINE_DEADLINE_S` | the longest one engine may take for one search, its queue included (60 s); past it the engine answers "timed out" and the others carry the query. a `site:` query whose turn on its carrier (`SITE_GAP_S`) would come later than this is not sent: it answers "not sent: ..." |
| `ENGINE_GAP_S`, `JITTER_S` | spacing between requests to one engine or one host, random extra wait |
| `ENGINE_GAPS` | a wider gap between two searches of one engine, on top of `ENGINE_GAP_S` (brave 15 s). a turn, or a fallback carrier's turn, that would come past the engine's deadline is not sent: it answers "not sent: ..." |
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
the decisions, the gotchas and the open issues: [knowledge.md](knowledge.md).

```
.claude-plugin/       plugin.json (the plugin, and how claude code starts its server: uv run ...
                      python -m weltsuche serve), marketplace.json (this repo as its marketplace)
skills/weltsuche/     the skill: SKILL.md (when and how claude uses the tools); operators.md,
                      dorks.md, playbooks.md and sources.md (read only when needed)
pyproject.toml        dependencies; uv.lock pins them
weltsuche/
  config.example.py   every setting with its default
  app.py              the command line (serve, search, fetch, call, status, check) and the
                      server's entry point
  server.py           the 21 mcp tools, their argument checks and error boundary, stdout hand-over
  models.py           every reply and state shape (pydantic), one definition each
  settings.py         config.py in the data folder, seeded from the example; config_faults
  search.py           fan-out, merge, rank; language from the script or a name
  research.py         searches plus the best pages read, round-robin, in one call
  fetch.py            page loading, walls, rescues, extraction, route racing, paging
  formats.py          pure readers: links, sitemaps, feeds, a page's embedded data, office
                      documents, csv, gzip, content-disposition names
  forums.py           forum threads post by post (xenforo, discourse, phpbb, invision)
  pdftext.py          a pdf's text page by page, within a time budget and bounded memory
  jsonshape.py        json from a server: anti-hijacking prefixes and jsonp, json_path, a big
                      answer shaped to fit a reply
  sites.py            walled sites: their apis and embeds, and the route table
  frontends.py        public frontend instances: list, parking, relevance
  links.py            the links tool: a page's links, a site's sitemap
  crawl.py            the crawl tool: a site or an open directory walked breadth first
  files.py            find_files: documents on web servers
  sitesearch.py       site_search: a site's own search
  dorks.py            operators: parse, explain, rewrite per engine, the preset sets
  suggest.py          autocomplete from many engines
  maps.py             places and routes: google maps, openstreetmap as the fallback
  flights.py          google flights
  projects.py         find_projects
  repo.py             repo: inside a repository, archive or package through git's protocol
  request.py          http_request: one raw request through the browser sessions
  text.py             charset detection, visible text, shared text helpers
  net.py              curl_cffi sessions, cookies, spacing, block detection, url and redirect
                      vetting, the network state
  tolls.py            interstitials a browser passes on its own (cookie scripts, akamai, ...)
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
tests/                the offline test suite (saved pages, no network): `uv run pytest`
evals/                live evaluation cases and their runner
docs/reference.md     this file: tools, failures, routes, engines, settings
docs/knowledge.md     maintainer notes: engines, sites, decisions, gotchas, open issues
```

each engine has a parser test against a saved result page: when an engine
changes its markup, the matching test fails before a language quietly goes
silent.
