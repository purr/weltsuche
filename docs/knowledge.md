# weltsuche: what we know

maintainer notes. the readme says how to install and use weltsuche; this file
says why it works the way it does: what every engine and site does to a plain
client, what was tried and dropped, which decisions were made and why, and
the gotchas that cost time. what is still open is in [TODO.md](../TODO.md).

everything here was measured from one connection between 2026-09-27 and
2026-10-03, except where a line names a later date (section 10 holds the
facts of 2026-10 and 2026-11, section 11 those of the round of 2026-11-25
and 2026-11-26). sites change; the dates matter.
when a number here and the code disagree, the code is newer.

## 1. goals

- an english question in, sources from every relevant language out, and the
  pages actually read, not just their snippets.
- claude does the translating: it writes each query natively. the tool never
  translates (a translation api would need a key, a dependency and another
  rate limit, and mangles jargon and brand names such as 拓品 for topping).
- one client that looks like a person at a browser: curl_cffi impersonation,
  a persistent cookie jar per profile, spacing and circuit breakers. a
  refusal is not the end (since 2026-11-24): the request goes out again under
  other browser profiles, and a page is looked for through the jina reader,
  a real browser and the archives before anything is reported as unreadable.
  no captcha solving. a proof-of-work toll (anubis) asks for compute, not
  for a human, and is paid.
- never silent: every engine, page or result that did not make it into a
  reply is named there with the reason (`engines[].note`, `tried`,
  `skipped`, `error`).
- run next to claude code's own WebSearch, not instead of it: an english
  question to WebSearch returns english, mostly us sources; weltsuche's
  english engines rest now and then after rate limits; each covers the
  other's gaps (WebSearch cannot reach reddit at all).
- depth is decided per question (the skill's step 0): quick questions stay
  quick; the full multilingual method only when it earns its time.

## 2. decisions

| decision | why | when |
|---|---|---|
| a claude code plugin (skill + mcp server), installed from this repo as its own marketplace | the documented way to ship an mcp server and a skill together; one install, loaded in place from the checkout, edits live after `/reload-plugins` | 2026-09-29 |
| uv runs the server (`uv run --directory ${CLAUDE_PLUGIN_ROOT} ... python -m weltsuche serve`) | claude code documents no dependency step for plugins; uv is the python mcp standard, builds the venv and even fetches python; replaces the earlier self-bootstrapping `main.py` launcher | 2026-09-29 |
| venv, config, state, cache, cookies and log in `${CLAUDE_PLUGIN_DATA}` | the plugin root is replaced on update; the data folder survives it | 2026-09-29 |
| `config.py` in the data folder, seeded from `config.example.py` with every setting commented out; a key not set keeps the example's current default | updates that add or change defaults need no edit (the first seeds were full copies: they set every key, and korean searches never got naver); there are no secrets, so seeding does not stop to ask | 2026-09-29, seed commented 2026-10-03 |
| no environment variables for configuration | one config file is the only place a setting lives; `UV_PROJECT_ENVIRONMENT` in `plugin.json` is uv's own plumbing, not a setting | 2026-09-27 |
| the mcp server is declared inline in `plugin.json` (`mcpServers`), not in a root `.mcp.json` | a root `.mcp.json` is also the project-scope mcp config of anyone working in this checkout: claude code asked to approve a second `weltsuche` server whose `${CLAUDE_PLUGIN_ROOT}` and `${CLAUDE_PLUGIN_DATA}` were unset, and it failed to connect | 2026-10-03 |
| every reply and state shape is a pydantic model (`models.py`), sent without default-valued fields | one definition per shape; shorter replies | 2026-09-29 |
| walled sites are read through routes raced in parallel: next route on failure or after 6 s, at most 2 at once, first good answer wins, failures listed in `tried` | redundancy without hammering; a degraded answer never looks clean | 2026-09-29 |
| reddit is read from reddit itself first, its javascript check answered as its own script answers it (a token doubled into its form, `sites/reddit.reddit_answer`), then through redlib and the archives | until 2026-11-24 the check was not answered and reddit was read through redlib and archives only; with the policy change of that day (a block is no longer final, section 9) the check, which asks for neither a person nor compute, is answered | 2026-09-29, changed 2026-11-24 |
| `redlib.catsarch.com` is the first redlib instance (`FRONTENDS_PREFERRED`) | it answered when most redlib instances did not; libredirect's list follows it | 2026-09-29 |
| frontend instances come from libredirect's daily `data.json`, never hard-coded | instances die weekly (anonymousoverflow: 1 of 34 alive) | 2026-09-29 |
| `fetch` reads only public http(s) pages | a fetched page can inject "fetch file:///..." or a lan address; the first version read local files | 2026-09-29 |
| failures are never cached | a wall or a network error cached for a day hides the page from every later try | 2026-09-29 |
| spacing per engine for search, per host for fetch; the slot is reserved in `state.json` under a lock file | several claude code sessions share one ip and must not fire together | 2026-09-29 |
| wikipedia hits count half in the merge | its full-text search matches any article that mentions a query word | 2026-09-29 |
| refusal phrases only count on a results page that yielded no hits | a snippet quoting "captcha" parked wikipedia for an hour | 2026-09-29 |
| committed fixtures are scrubbed of cookies, tokens and the client ip | they are captures of real sessions | 2026-09-29 |
| lf line endings everywhere (`.gitattributes`) | the same bytes and diffs on every platform | 2026-09-29 |
| the plugin version lives in `pyproject.toml` and `plugin.json`; a test keeps them equal | json cannot reference toml | 2026-09-29 |
| code and developer sources are json apis, grouped in engine sets (`code`, `codesearch`, `dev`) per language, none a default | a web question must not pay for github; `site:` dorks through web engines get captcha-blocked in bursts | 2026-09-29 |
| the github engines borrow the github cli's login (`gh auth token`), in memory only, sent to api.github.com only | code search needs a login, and a developer who uses the github cli is already signed in; no token in config | 2026-09-29 |
| deep github work (files, history, issues) goes to the `gh` cli, not to weltsuche | the cli reads a repository directly; a search engine only finds it | 2026-09-29 |
| the mcp server sets `alwaysLoad: true`, and the server instructions are short (the skill carries the method) | with tool search, weltsuche's tools were deferred: headless sessions spent one or two extra turns in ToolSearch before the first search. the four tool schemas cost about 1.5k tokens up front; the instructions went from about 600 to 330 | 2026-09-29 |
| tools answer with text content only (`structured_output=False`) | fastmcp gives a tool returning `str` the output schema `{"result": string}` and sends the reply again as structured content, which claude code shows the model: the compact json arrived as a string inside json, every quote escaped | 2026-10-03 |
| `fetch_many(requests)`, a list-shaped fetch, next to `fetch`; a request without its own `max_chars` gets a share of a 48,000-character budget | the first decision was no batch tool: several `fetch` calls in one turn already run at once, a batch would save only each call's envelope. measured usage (2026-10-05, 35 sessions) overturned the premise: 204 fetch calls, every one alone in its turn, none sent together, with the skill saying "in one batch" all along; `search_many`, which takes a list, was used as a list every time. a tool shaped as a list gets batched, an instruction does not. the share is capped at `FETCH_MAX_CHARS`, so a short list costs what the same pages cost one by one. the budget counts text only, and the limit that cut the reply was not `MAX_MCP_OUTPUT_TOKENS` (25,000) but claude code's 50,000 characters, so the tool declares `anthropic/maxResultSizeChars` (`FETCH_MANY_REPLY_MAX_CHARS`, 64,000) | 2026-10-05 |
| a language without a `REGION_BY_LANG` entry is searched without a region | it fell back to `us`: a vietnamese query searched brave as if from the us and gave duckduckgo the invalid region `us-vi` | 2026-10-03 |
| no install scripts: uv's own installer, two `claude plugin` commands and `claude mcp list` | the scripts did little more; the one-time cleanup of a pre-plugin setup no longer applies | 2026-10-03 |
| nothing blocks the event loop: state.json, the cache and the cookie files (with their cross-process locks) are read and written in worker threads (`asyncio.to_thread`), the github cli runs as an asyncio subprocess, log records go through a `QueueListener` thread, and cpu work (extraction, pdf text, focus, the anubis toll) runs in threads too. no aiofiles or filelock: aiofiles is a thread pool as well, and filelock would replace a lock that works with one more dependency | one session's tool calls run on one loop: a lock held by another process (msvcrt retries ten seconds) or a slow disk stalled every concurrent call | 2026-10-03 |
| every import at the top of its module; the engine helpers live in `engines/common.py`, so the registry in `engines/__init__.py` imports every engine module at the top without a cycle | the registry imported the modules inside a function to dodge that cycle | 2026-10-03 |
| korea gets naver and naver blog by default | korean reviews and experience reports live on naver blog, which other engines barely index | 2026-10-03 |
| an engine's answer is judged by its status: challenge, captcha or 403 rests it an hour (`Blocked`), 429 and 5xx as long as the server asks or `BREAKER_RATE_LIMIT_S` (`RateLimited`, `Unavailable`), any other 4xx not at all (`Rejected`, "rephrase"), a network error `BREAKER_NETWORK_S` | every 4xx and 5xx used to park the engine an hour as "blocked": the model took a passing server fault or its own malformed query for a refusal | 2026-10-03 |
| a page incomplete for a passing reason is `partial` and not cached; every fetch reply says whether it came from the cache (`cached`) | a download cut by `TIMEOUT_S`, a failed transcript or readme request, a thin fallback were kept for a day and served again with no sign | 2026-10-03 |
| config.py values are checked against the example's shapes at load | a string where a number belongs failed every search with a TypeError, and `check` crashed on it | 2026-10-03 |
| language tags keep three-letter languages whole and read script subtags (`zh-Hant` is taiwan) | `fil` was searched as finnish, `zh-Hant-TW` from mainland china | 2026-10-03 |
| api engines with a published limit space themselves by it, without jitter (github: 2 s signed in, 6 s anonymous and for code search) | `ENGINE_GAP_S` and the jitter exist to look like a person to web engines; github publishes its limits and counts requests, so a search_many in three languages waited about 12 s for github instead of 4 | 2026-09-30 |
| shop and stay engines take `params`: one vocabulary (price_min, price_max, sort, condition, sold, location, radius_km, checkin, checkout, adults, children, room_type), each engine declaring what it takes in `PARAMS`, checked in `common.check_params`, listed in the search tool's description from the modules | claude should not work out each site's url format, cookies and data layout again; a filter an engine does not take is named, a wrong value refused with the right ones | 2026-10-03 |
| the skill is split: SKILL.md stays loaded once used (and only its first 5,000 tokens survive a compaction), so the operator reference and the sites by topic are files claude reads only when needed | claude code docs, skills: "keep SKILL.md under 500 lines; move detailed reference material to separate files" | 2026-10-03 |
| search operators were checked per engine against each engine's own help page and live through weltsuche: `filetype:pdf` on startpage, duckduckgo and baidu, `site:` on startpage and naver, `intitle:`, github qualifiers, `filename:` in github code search, stack overflow `[tag]`, pubmed field tags, npm `keywords:`, arxiv fields; baidu captchas `site:` | the skill tells claude to dork, so it has to say what works where | 2026-10-03 |
| `paper` and fetch's open copy read only legally open copies: shadow libraries are never asked or read (`papers.SHADOW_HOSTS`), and unpaywall is not asked | an open copy found through openalex, pmc, preprint servers, core or an author's page is citable as it is; unpaywall's api wants an email address in every request, and weltsuche sends nothing that names a person | 2026-11-25 |
| public searxng instances are the last step of `SEARCH_ESCALATION`, not an engine | most limiters refuse this client and format=json is off on nearly all (0 of 40 served json, 2026-11-24), but their html results pages still carry a search when every engine rests | 2026-11-26 |
| the skill presents weltsuche as one aid among WebSearch, WebFetch, the github cli and the session's other tools, and tells claude to find where an answer lives, sites with no engine here included (`site:`, or the site's own search page through `fetch`), and to name such a site when it carried the answer | claude should not be glued to one tool, and a site that keeps answering is a candidate engine; the skill went from about 1,900 to 1,060 words | 2026-10-03 |
| the skill and the instructions tell claude to search on its own when a task depends on outside facts, sized to the need | claude should search on its own but stay fast: no search for what memory answers reliably, one search for a fact, the full method for comparisons | 2026-09-29 |

## 3. search engines

| engine | index | how it is asked | what goes wrong, and what weltsuche does |
|---|---|---|---|
| startpage | google | GET the homepage for the form's `sc` code, then POST `/sp/search` with a `preferences` cookie for language and region | a query without results answers with a `notice-noresults-empty` block; a payload with neither that nor a `web-google` block is markup drift. fronted by anubis v1.26.4 (`fast`, difficulty 4 to 5), served only some of the time; a fresh session often gets none. the toll sets `spchal-cookie-verification` (absolute `Expires`, 30 minutes) and `sp_pow` (`Max-Age=300`); the auth cookie `spchal-auth` lived minutes, not the week it once did. `/sp/captcha` means a block (1 h rest). all toll failures of 2026-09 were clock skew (see 6) |
| duckduckgo | bing | `html.duckduckgo.com/html/?q=&kl=` | answers http 202 with an "anomaly" page when it wants a pause: 10 min rest. region codes have their own spellings (`us-en`, `jp-jp`, `tw-tzh`, `xa-ar`) |
| brave | own | `search.brave.com/search`, country as a cookie | 429 quickly once several sessions search; its script bundle carries "no results found" on every page, so only the visible text is checked for it |
| wikipedia | own | the language edition's search api, json | never scanned for refusal phrases; weight 0.5 in the merge; a multi-word query can come back as unrelated articles, which the decoy check drops |
| baidu | own | opens the homepage first for a `BAIDUID` cookie, then `/s?wd=` | class names carry build hashes (`content-right_8Zs40`): match prefixes. aggregate cards have `mu="null"`: skipped. `wappass.baidu.com` or 百度安全验证 is a block |
| yandex | own | `yandex.ru/search/` for ru/uk/be/kk, else `yandex.com` | captchas readily (`showcaptcha`, `showcaptchafast` redirects): 1 h rest. alice widgets share the organic markup: skipped. foreign pages come wrapped in `tr-page.yandex.ru/translate?url=`: unwrapped |
| naver, naver_blog | own | `search.naver.com/search.naver?where=web` and `?ssc=tab.blog.all` | class names are generated per build (`fender-ui_...`, random strings); the click-tracking attribute `data-heatmap-target` (`.link`, `.nblg`) names each result anchor. a result's anchors share its url: breadcrumb (with `›`), title, snippet. every anchor ends with "새 창 열림" (opens in a new window) for screen readers: removed |
| bing | bing | `bing.com/search` | serves well-formed decoy results for another query to clients it distrusts ("framework 16 laptop review" came back as code::blocks downloads); not a default engine; the decoy check drops such pages |
| google | google | not an engine | javascript-only shell for plain clients, captcha on the third request |

code and developer engines, all measured 2026-09-29:

| engine | how it is asked | what to know |
|---|---|---|
| github | `api.github.com/search/repositories` | takes github's qualifiers (`topic:`, `language:`, `stars:>`, `pushed:>`, `in:readme`, `user:`). 30 searches a minute signed in, 10 anonymous; a 403 or 429 with `x-ratelimit-remaining: 0` rests until `x-ratelimit-reset`, not for an hour; 422 is a bad query (no rest); 401 is a revoked login (1 h rest, the token is read again after) |
| github_code | `api.github.com/search/code` with `text-match` | needs a login, 10 a minute; hits link to file pages at a commit sha |
| grepapp | `grep.app/api/search` | exact code, no login; plain curl gets a non-json answer, the browser fingerprint gets json. the snippet is a table of syntax-highlighted lines: read per `<pre>` without separators |
| codeberg | `codeberg.org/api/v1/repos/search`, sort by stars | forgejo api, no login |
| gitlab | `gitlab.com/api/v4/projects?search=`, sort by stars | no login |
| gitee, gitcode | startpage with `site:` (`SITE_ENGINES`) | gitee's own search api answers anonymous clients with nothing; its repository and contents apis work without a login (see 4) |
| hackernews | `hn.algolia.com/api/v1/search?tags=story` | the hit is the discussion, the story's link goes in the snippet |
| qiita | the search page `qiita.com/search?q=&sort=rel`, json in `script[data-component-name=ArticleSearchSearchPage]` | the public api `/api/v2/items?query=` sorts by date and matches bodies: "Python 非同期" gave this week's unrelated articles, even with `stocks:>20`. a redesign of the search page reads as markup drift (`ParseError`); the api is the fallback to consider then |
| zenn | `zenn.dev/api/search?source=articles` | |
| juejin | POST `api.juejin.cn/search_api/v1/search` | the result list mixes tags, users and courses with articles: only `article_info` entries count |
| csdn | `so.csdn.net/api/v3/search?t=blog` | titles and descriptions carry `<em>` highlights, urls carry tracking parameters |
| v2ex | `sov2ex.com/api/search` | the community's own search engine for v2ex |
| habr | `habr.com/kek/v2/articles/?query=&order=relevance` | ids in `publicationIds`, the rest in `publicationRefs`; `/ru/articles/{id}/` redirects to news and company posts |
| velog | POST `v2.velog.io/graphql`, `searchPosts` | the url slug is korean and needs percent-encoding |
| stackexchange | `api.stackexchange.com/2.3/search/excerpts`, site by `lang` | excerpts mark matches with `<span class="highlight">`: removed before the text is taken. answers link to their question, which `fetch` reads with its answers |
| npm | `registry.npmjs.org/-/v1/search` | |
| crates | `crates.io/api/v1/crates?q=` | asked with the session's browser fingerprint, which the api answers; a plain client's user agent got http 403 (measured 2026-11-24) |
| pubmed | `esearch.fcgi` for ids, then `esummary.fcgi` | two requests, the second without the gap |
| arxiv | `export.arxiv.org/api/query`, atom xml | plain words are joined as `all:a AND all:b`, since arxiv ors them otherwise; a malformed query comes back as one entry whose id is `/api/errors` |

shop and stay engines, measured 2026-10-03:

| engine | how it is asked | what goes wrong, and what weltsuche does |
|---|---|---|
| amazon | the store's front page once (cookies), then `/s?k=&low-price=&high-price=&s=` | a cold session gets http 503 "automated access" (amazon.de) or a "continue shopping" interstitial: both are walls (markers). sponsored hits are `AdHolder` and link through a click tracker: every hit is cited as `/dp/ASIN`. a brand can sit in an h2 of its own above the title: the longest h2 is the title. a search without matches leaves the result bar empty and fills the page with unrelated products: no results, not a decoy. `s=price-asc-rank` lists cheap accessories first |
| ebay | `/sch/i.html?_nkw=&_sop=&_udlo=&_udhi=&LH_ItemCondition=&LH_Sold=1&LH_Complete=1` | akamai bot manager (`bm_s` cookies): the first cold search answered, then 403 for every request, the front page included. a blocked engine rests an hour. the first two cards of a page are "shop on ebay" placeholders (`/itm/123456`) |
| kleinanzeigen | `/s-{place}/sortierung:preis/preis:{min}:{max}/{query}/k0l{place id}r{km}` | the place id comes from `s-ort-empfehlungen.json?query=`; class names are generated (tailwind), so an ad is read through `data-adid`, `data-href`, its json-ld and its visible lines; `sortierung:preis` is ascending, `preis-absteigend` does not exist; paid top ads come first |
| airbnb | `/s/{place}/homes?checkin=&checkout=&adults=&price_min=&price_max=&room_types[]=` | the results are json in `script#data-deferred-state-0`; a listing id is base64 `DemandStayListing:<id>`; price_min and price_max are per night. the shown price is a total for the stay, also without dates (a stay airbnb picks, 2026-11-24). under the total-price display an EU exit IP gets (displayPriceStyle REGULATED_TOTAL, 2026-11-27) the price line holds the total alone (`€847 total`), and the nights are only in structuredDisplayPrice.explanationData.priceDetails[0].items[0].description (`7 nights x €127.29`), which each snippet carries. www.airbnb.com hands an accept-language with a host of its own over to that host with a self-submitting form: to de.airbnb.com from another exit IP (2026-11-24), and from an EU exit IP to the country domain, which is another site (2026-11-27). tolls refuses a form to another site, and the engine rested an hour as blocked, so engines/airbnb.load asks the same path and params on the named host itself when HOSTS matches it; the room route (sites/shops.py) goes through it too (2026-11-28) |

airbnb's hosts, as engines/airbnb.HOSTS allows them: country domains
airbnb.<cc>, airbnb.co.<cc>, airbnb.com.<cc> and airbnb.cat (asked with
www.); language hosts of airbnb.com (de., zh., zh-t., es-l. and others);
language hosts of country domains (fr.airbnb.ca, fr.airbnb.be, fr.airbnb.ch,
it.airbnb.ch, de.airbnb.lu, ga.airbnb.ie, hi.airbnb.co.in, mt.airbnb.com.mt,
xh.airbnb.co.za). from https://www.searchapi.io/docs/parameters/airbnb/domain,
https://serpapi.com/airbnb-domains and
https://www.scrapingdog.com/documentation/airbnb-domains/ (read 2026-11-27).

checked 2026-10-03 and not added: pypi's search (a javascript challenge),
mojeek (a javascript challenge), dev.to's search endpoint (empty answers),
bilibili's search api (answered once, then 412; added on 2026-11-26 as the
`bilibili` engine, asked from a session that opened www.bilibili.com first
for its buvid3 cookie), reddit search through arctic
shift (needs a subreddit or an author) and pullpush (a thin index that does
not rank by relevance), lobste.rs (anubis, and small).

highlights: every engine's search highlights (`<em>`, `<b>`, `<mark>`,
`<strong>`) are removed before the text is taken (`engines.plain`, which
`text()` uses too). a space at every tag boundary keeps words in neighbouring
elements apart, but around a highlight it split chinese words and russian
compounds ("爬虫 的进阶", "Python -приложение"; csdn, habr, startpage,
baidu). parsing a results page still takes 8 to 45 ms.

`site:` dorks: a burst of eight `site:` probes (gitee, gitverse, ...) got
startpage to answer with `/sp/captcha-block` and duckduckgo with its 202
anomaly page, both resting for an hour; baidu captchas `site:` queries even
alone. site engines stay few and spaced as their carrier.

merging: reciprocal-rank fusion with a bonus for agreement between engines.
urls are normalized first: `www.`, `m.`, `mobile.` dropped anywhere left of the
registrable name (`post.m.smzdm.com` = `post.smzdm.com`), tracking parameters
(`utm_*`, `fbclid`, `srsltid`, ...) dropped. a page where no hit mentions a
query token (latin words of 3+ letters, numbers of 3+ digits, cjk bigrams) is
a decoy and is neither shown nor cached. two kinds of engine are not judged
so (2026-11-27): a shop that answers with its nearest products
(`LOOSE_MATCHES`, idealo) has found nothing, and a json api that matches
through fields its hits leave out (`HIDDEN_MATCHES`: pubchem answered
"paracetamol" with the record titled Acetaminophen) keeps its hits.

## 4. walled sites and their routes

| site | a plain client gets | routes that work (2026-09-29) | tried and dropped |
|---|---|---|---|
| reddit | www: "prove your humanity" page, or a form its own script submits (solution = a token doubled); `.json`: 403; `old.reddit.com`: redirect to `/login?reason=lor2`; rss: 403 "blocked by network security" | reddit itself (answers its javascript check; the post page and 2 further comment pages, 2026-11-28: a comment fragment ends with a "View more comments" button, a form that posts a cursor, where the post page has a lazy loader, and a reader of the loader alone stopped after one page); redlib (2 of 7: redlib.catsarch.com, safereddit.com), whole thread with comments; arctic shift api (`/api/posts/ids`, `/api/comments/tree`), may lag new posts; pullpush api (100 comments) | claude code's WebSearch and WebFetch are refused by reddit entirely |
| x | a javascript app | fxtwitter api (`api.fxtwitter.com/{user}/status/{id}`, `/status/{id}` for `x.com/i/status/...`, `/{user}` for a profile): text, counts, community note, quote, no replies; nitter (1 of 7, nitter.tiekoetter.com, later behind anubis) for timelines | `api.fixupx.com` (no such host: fixupx.com only serves embeds), vxtwitter api (cloudflare 403), xcancel (http 451), nitter instances behind anubis `preact` |
| youtube | the only text is the footer | youtube's player api `youtubei/v1/player` with the android client (`20.10.38`): title, channel, views, length, description, caption tracks; a track's `baseUrl` minus `&fmt=srv3` returns timed text (escaped twice); invidious html (2 of 7). once youtube retires that client version, the player api answers with a playability error and invidious carries: `YOUTUBE_CLIENT` (sites/youtube.py) then needs a current version | web client caption urls (empty: they need a proof-of-origin token), `WEB_EMBEDDED_PLAYER` and `TVHTML5_SIMPLY_EMBEDDED_PLAYER` clients (playability error), invidious captions api (empty) and comments api (500), piped (needs javascript). summaries: there is no public api; claude summarizes the transcript |
| instagram | a javascript app | kittygram (3 of 8; profile text, post captions), instagram's own `/p/{code}/embed/captioned/` | proxigram (0 of 5) |
| tiktok | a captcha wall | tiktok's oembed (`tiktok.com/oembed?url=`): a video's caption and author | `embed/v2` (500), proxitok (0 of 14); profiles have no route |
| threads | a javascript app (`og:description` holds the post) | `{post url}/embed`: the post and its counts | |
| bluesky | a javascript app (`og:description` holds the post) | `public.api.bsky.app/xrpc/app.bsky.feed.getPostThread`: the post and its replies | |
| stack exchange | 403 | the stack exchange api: question and 30 answers by votes; 300 requests a day per address without a key; honours `backoff` | anonymousoverflow (1 of 34 alive, 25 s per page) |
| medium | free posts read directly | libmedium (1 of 5) only when the direct read is thin or fails | scribe (mostly dead or behind bot checks) |
| telegram | `t.me/s/{channel}` reads directly; a single post's page holds only its preview | a post (`t.me/{channel}/{id}`) through its embed page `?embed=1`: text, date, views | |
| naver blog | the post sits in a frame the page builds by javascript (no readable text) | the mobile page `m.blog.naver.com/{id}/{post}` carries the post; `PostView.naver?blogId=&logNo=` maps to it too | |
| crates.io | a javascript app (73 characters of text) | `crates.io/api/v1/crates/{name}?include=default_version` for the facts; `/{version}/readme`, asked for json, names where the rendered readme lives | the full crate answer lists every version: 440 kb for serde |
| pubmed | a cookie check, http 203 "cookies must be enabled", whose script sets a cookie and reloads | ncbi's `efetch.fcgi?db=pubmed&rettype=abstract&retmode=text`: citation, title, authors, abstract | |
| quora | captcha | the data the page pushes into its relay store (ported 2026-11-25) | quetre (0 of 22) |
| imdb | aws waf "verify that you're not a robot" | imdb's public graphql api, the one its pages load from (ported 2026-11-25) | libremdb (0 of 23) |
| bilibili | page metadata is a javascript template | the view and comment apis from a session that opened the home page first for buvid3 (ported 2026-11-25) | the api asked cold (412, "risk control") |
| zhihu, tieba | 403 | none | zhihu api (403, needs a signed header) |
| chinese government sites (nhc.gov.cn) | http 412 with ruishu's javascript challenge: a 3,987-byte page whose script (`$_ts`) builds the cookie the reload must carry. 412 was not rescuable, so the page came back as `http 412` with nothing tried (eval run 2026-11-27) | the jina reader read the page; the browser runs the script (2026-11-28) | the warm-up and the five other profiles: 412 again, about 6 s; tolls.RUISHU names the challenge, and fetch skips them |
| reuters, fandom, genius, goodreads, tumblr | read directly | (no route needed) | neuters, breezewiki, dumb, biblioreads: not needed |
| github repository front pages | the readme amid navigation, no license or push date; a headless session paged through raw api json in eight slices instead | github's api: facts and readme in one reply (`github_repo` in sites/codehosts.py); a reserved path of the same shape (`/topics/x`) gets a 404 there and is read as a page | |
| github file pages (`/blob/`) | the page chrome and the line numbers, no code | the raw file at `raw.githubusercontent.com/{owner}/{repo}/{ref}/{path}`; codeberg `/src/` -> `/raw/`, gitlab `/-/blob/` -> `/-/raw/` | |
| gitee | http 405 behind its "nox" bot wall on every page; `raw.giteeusercontent.com` timed out | `gitee.com/api/v5/repos/{o}/{r}` (facts), `/readme` and `/contents/{path}?ref=` (base64), no login | |

the amazon product and airbnb room routes read through their engine's
session (sites/shops.py): while the engine rests after a block, those pages
are not read either, so `fetch` respects the block instead of walking
around it.

frontend rules learnt the hard way:

- some instances answer every path with their status or home page
  (`q.opnxng.com`, `d.opnxng.com`, `proxitok.r4fo.com`), so an answer only
  counts when it mentions the url's own words.
- those words must be clean: letters only, 4+, one case. ids are not words.
  treating `1umaxso`, a tweet id or an instagram shortcode (`DW90CiWiSim`) as
  words judged good instances "unrelated" and parked nitter and kittygram for
  six hours (found twice on 2026-09-29).
- a 404 speaks about the post (deleted), not the instance: never parked for it.
- reddit ignores the slug: `/comments/{id}/anything/` resolves to the post.

## 5. reading pages

- **url vetting.** http(s) only; every resolved address must be global
  (no loopback, private, link-local, cgnat, multicast; ipv4-mapped ipv6
  unwrapped); every redirect hop vetted before its request, and curl pinned
  to exactly the vetted addresses (`CURLOPT_RESOLVE`), so dns rebinding
  cannot move the connection; the address curl connected to is checked again
  before the body is read. a keep-alive connection reused later was vetted
  when it opened. curl_cffi types `curl_options` as `dict[CurlOpt, str]`, but
  list options like `RESOLVE` take a list (pinned to 1.1.1.1 on 2026-09-29,
  curl connected to 1.1.1.1).
- **bot walls at http 200.** only a short page can be one (under 2,000
  characters of visible text); strong phrases count in its source or text,
  weak ones ("captcha", "access denied") only in the text of a page under 600
  characters, never in its source (a comment form's recaptcha script is not a
  wall). observed walls: reddit ("prove your humanity"), anubis ("making sure
  you're not a bot"), imdb/aws waf ("verify that you're not a robot", with a
  curly apostrophe), frontend instances ("checking you are not a bot", "this
  verification process may take a while"). a 200 page is judged by its text
  alone: the url check for a challenge redirect (`/showcaptcha`, `/sorry/`,
  `wappass.baidu.com`) runs for engines and for a fetched page with an error
  status. yandex's captcha page stays a wall by "smartcaptcha" in its
  source; the word "showcaptcha" does not occur in it (a saved page, checked
  2026-10-05). "showcaptcha" must not come back as a text marker: every
  mediawiki page's config names `wgConfirmEditForceShowCaptcha`, and a short
  one (a stub, a redirect page) read as a wall for it. the price of skipping
  script and style contents: a small results page with no hits whose only
  "captcha" sits in a script is no block, so its engine answers "parser
  found nothing" and does not rest (no such page seen by 2026-10-05). a
  captcha's words for a person (browser.CAPTCHA_MARKERS: 人机验证, 请完成安全验证,
  подтвердите, что запросы отправляли вы) count like the weak markers: the
  jina reader's text of dxy.cn's captcha, 134 characters ending in
  "进行人机验证", came back as the page (2026-11-28). 验证码, введите символы and
  я не робот are left out: a zhihu article's login box (1,814 characters
  through jina, 2026-11-25), a form's captcha field and the russian title of
  a korean drama show them.
- **anubis.** two protocol generations: v1.15 (bugs.winehq.org) loads a
  script that POSTs `api/make-challenge` for `{challenge, rules}` and passes
  without an id; v1.26 (startpage) embeds `{challenge: {id, randomData, ...},
  rules}` in the page and wants the id back. the toll is `sha256(data +
  nonce)` with `difficulty` leading hex zeros; python manages about 0.35
  million hashes a second, so difficulty 6 costs about 50 s and 7 is refused,
  as is the `preact` algorithm. `anubis_base_prefix` comes from the page and
  could redirect the toll (`"@192.168.1.1/x"`): only a plain path is accepted,
  the toll urls are vetted and never follow redirects.
- **charset.** byte order mark, then the http header, then `<meta>` in the
  first 4 kb, then strict utf-8, then charset_normalizer on a sample.
  labels map to the whatwg supersets (`shift_jis` to cp932, `gb2312`/`gbk` to
  gb18030, `latin1` to cp1252, `euc-kr` to cp949, `big5` to big5hkscs).
  python accepts `hex` and `base64` as codec names but they are
  bytes-to-bytes: rejected. kakaku.com declares shift_jis only in `<meta>`.
- **extraction.** trafilatura's `bare_extraction` once, with metadata; its
  exhaustive date search took 9 of 11 seconds on rfc 9110 and is off. the
  article extractor kept 53 to 99 percent of normal pages' visible text but 1
  percent of rfc 9110 and 3 percent of a bugzilla page, so under 20 percent of
  more than 1,000 characters the full visible text is returned instead, with a
  note. `<pre>` blocks keep their layout (private-use placeholders survive the
  whitespace folding). selectolax: `strip_tags(recursive=True)`, not
  `decompose()` on nested matches. trafilatura judges a paragraph under 30
  characters (60 when it ends its block) by its links and drops one with two
  links or more, nearly all short, as a link farm: anond.hatelabo.jp's
  keyword links cost a post 6 of its 19 lines. a short paragraph of running
  text (more letters outside its links than in them) has its links unwrapped
  first (`fetch.LINK_TEST_MAX_CHARS`); a longer one keeps them, since
  readability and justext weigh links: with long paragraphs unwrapped too,
  wordpress.org/news came back as its footer widgets (nine pages measured,
  2026-11-28). the metadata is read before the unwrap, which drops a byline's
  `<a rel="author">` and the author with it (review 2026-11-28).
- **thin pages.** under 500 characters from more than 20 kb of html is a
  javascript page: a note, and the meta description (smzdm's carried the whole
  argument). embeds are short by design and exempt.
- **downloads.** curl_cffi's streaming `aclose()` waits for the whole
  transfer: after a cut, `resp.quit_now.set()` makes curl abort at its next
  chunk; the read has an overall `TIMEOUT_S`; content types that are not text
  (audio, video, images, archives) are refused from the headers before any
  byte is read (a radio stream never ends).
- **pdf.** a cut pdf cannot be parsed (refused past `FETCH_MAX_BYTES`, 32 mb);
  "encrypted" pdfs mostly open with an empty password; a scan without a text
  layer is an error, not an empty success; unreadable pages are counted in a
  note.
- **wayback's newest captures can all be one soft error.** five captures of
  yahoo's "will be right back" page (2019-07 to 2021-01, 1,925 to 2,887
  bytes in the cdx index; the copy 106 characters, built by javascript)
  stood in front of the eight of netscape's newsrelease558 (1998 to 2001,
  4,626 to 4,683 bytes), so the newest three captures were all that page
  and the walk stopped at the first, which had no error (cdx, 2026-11-28).
  fetch._wayback asks the index for 200 captures, passes over a thin html
  copy and every capture within 1.5 times its size (WAYBACK_SAME_SIZE: the
  template's own spread is 1.4997), and reads at most 3. only a thin copy's
  size counts: a wall's hid an older copy of about its size that was the
  page (review 2026-11-28).
- **focus and bibliographies.** a reference list's entries carry the
  authors, universities and title words a query names: a rostock
  dissertation's 27 reference passages held up to 5 of the query's 8 words,
  the abstract's continuation with the answer 2, and it ranked 15th of 88;
  a primer table ranked below the correspondence line and self-citations
  ("7. Corman, Müller, ..."). fetch._focus ranks a passage with two
  reference entries (fetch._REFERENCE) after every other match. query_tokens
  cut `E_Sarbeco_F` into "sarbeco", one word for the three primers, so a
  word joined by underscores counts whole too (fetch.focus_tokens). the
  pattern first proposed (a number, a capitalized word, a comma) also took
  numbered steps ("1. First, collect") and table rows ("1. Verstappen, Red
  Bull") for entries (2026-11-28).
- **research's refocus.** a long page read without focus comes as its
  passages for the words of its query that its titles lack only when those
  name more passages than fit, else as its passages for the whole query. on
  github's steam-for-linux issue 3671 (30,362 characters) "folder" was all
  the titles left: its 5 passages filled 2,468 of 6,000 characters without
  the rm -rf line, the whole query's passages (5,976) held it, and a merge
  of the two came to 3,683 without it (measured 2026-11-28).
- **research's opening.** a page whose titles carry its whole query is read
  at the whole share first and keeps that read when _focus picks the opening
  itself; room kept for the opening up front cost hacker news item 8863 two
  passages (5,656 against 5,998 characters, measured 2026-11-28).
- **per_site caps every search.** a search limited to sites was briefly
  read past per_site; in a replay of the eval run's searches (2026-11-28)
  that changed 4 of 49 research calls, and general-de-geg-2023-bgbl read
  the 2026 amendment's pdf, its trap, in place of de.wikipedia. a caller
  who wants more of one site sets per_site.

## 6. environment and platform gotchas

- **tor.** the expert bundle is pinned (`tor.BUNDLE_VERSION`, `tor.BUNDLES`):
  a new release means copying the new hashes from its
  `sha256sums-signed-build.txt` after `gpg --verify` of the `.asc` against
  EF6E286DDA85EA2A4BA7DE684E2C6E8793298290 (done for 16.0.3 on 2026-11-25,
  signing subkey 022DA248432D2A0E0F54E65E316C1FACD62D07D9). dist.torproject.org
  keeps current versions only; archive.torproject.org/tor-package-archive
  keeps all, and the download falls back there. the windows archive of
  16.0.3 is 23.8 mb and holds tor 0.4.9.17; a fresh bootstrap took 14 s, a
  warm one 6 to 12 s (measured 2026-11-25). only windows x86_64 was run;
  the linux and macos branches set the loader's library path and are
  unchecked.
- **ahmia's abuse list holds duckduckgo's onion**
  (duckduckgogg42xjoc72x3sjasowoarfbgcmvfimaftt6twagswzczad.onion, its md5 is
  in the list fetched 2026-11-25, 60,407 entries), so fetch refuses it. that
  is ahmia's data, not a matching bug; the tor project's onion
  (2gzyxa5ihm7nsggfxnu52rck2vv4rvmdlkiu3zzui5du4xyclen53wid.onion) is not
  listed and reads.

- **clock skew.** a local clock that runs ahead (a stopped time service)
  breaks startpage. curl drops a cookie whose
  absolute `Expires` is already past by the local clock; chrome corrects the
  expiry by the response's `Date` header. without the same correction
  (`net.restore_skewed_cookies`) every startpage toll failed with "cookies
  appear to be disabled" (http 500), and each failure parked startpage for an
  hour. `python -c` with a `Date` header comparison shows the skew.
- **host-only cookies.** curl names a domain cookie with a leading dot and a
  host-only one without, and curl_cffi hands a cookie's `domain_specified` to
  curl as "include subdomains". the cookie file stores the domain with or
  without the dot; reading it back with `domain_specified` set for every
  cookie turned startpage's host-only `sp_return` into a domain cookie that
  startpage's host-only deletion could no longer remove: every startpage
  request then redirected in a loop until it expired (2026-10-03).
- **google's consent page (an EU exit ip).** seen live 2026-11-27/28: an
  exit ip in the EU gets consent.google.com in front of google flights and
  other google pages, under every profile. it comes as /m (about 650 kb, its
  forms at the end) or /c/o (877 kb, a javascript app whose `<noscript>` meta
  refresh points to /ml, 34 kb, with forms); which one a session gets
  follows its cookies. "reject all" is the POST of its hidden fields with
  `set_eom=true` to https://consent.google.com/save, which answers 303 back
  to the continue url and sets an 87-character SOCS on .google.com. the
  truncated SOCS weltsuche sent as a stand-in (maps.CONSENT_COOKIES) passes
  /search, /search?tbm=map and /maps/preview/directions, but /travel/flights
  answered it with a 302 to the consent page; and a SOCS sent as a request
  cookie becomes a host-only www.google.com cookie that curl sends ahead of
  the jar's .google.com SOCS, so google read the truncated one and showed
  the page again after its answer. code: tolls.GOOGLE_CONSENT and
  maps._past_consent; maps sends the stand-in only while the session holds
  no SOCS of its own, flights never.
- **several sessions, several servers.** every claude code session runs its
  own weltsuche process (several at once are common; the old launcher ran
  three python processes each). they share one ip, one state file, one cookie jar
  per engine:
  - on windows `os.replace` onto a file another process has open raises
    PermissionError (28 percent of replaces with 2 writers and 3 readers in a
    test): writes retry, and every read-modify-write holds a lock file
    (`msvcrt.locking`, `fcntl.flock` on linux).
  - a state file that cannot be read must never be written back empty: that
    erased every open breaker for every process.
  - spacing slots are reserved (claimed and dated in one locked step);
    reading the last time and writing the new one separately let processes
    fire at the same moment.
  - cookie saves merge only what the request changed; whole-jar writes let
    the last writer erase a toll another session had paid.
- **editing a running server's code.** every module is imported at start, so
  a running server keeps the code it started with; `/reload-plugins` or a new
  session runs an edit. to test an edit from inside a running session,
  start a headless one: `claude -p "call the tool once and say what came
  back" --allowedTools mcp__plugin_weltsuche_weltsuche__fetch_many` runs a
  new server from the checkout and ends. a claim about a client limit needs
  a control in the same kind of session (2026-10-05: 8 pages from
  `fetch_many` arrived inline, a 51.5 kb reply from `fetch`, which declares
  no limit, was saved to a file).
- **claude code and mcp.**
  - claude code keeps only the startup lines of an mcp server's stderr: a
    failure mid-session leaves nothing, hence `weltsuche.log` in the data
    folder.
  - fastmcp turns a tool's exception into a bare `str(e)` and logs nothing:
    every tool has its own boundary that names the failure and logs the
    traceback.
  - tool calls run concurrently (the sdk starts a task per request):
    measured 8 fetches in 13 s against 42 s one by one.
  - `MAX_MCP_OUTPUT_TOKENS` defaults to 25,000; fetch pages are 12,000
    characters.
  - the limit a text reply meets first is its length: past 50,000
    characters claude code saves it to a file and shows the model a 2 kb
    preview, whatever its token count (48,000 characters of chinese arrived
    inline, 51,179 of english did not; measured 2026-10-05). a tool lifts
    that for itself with `_meta["anthropic/maxResultSizeChars"]` in its
    tools/list entry, up to 500,000, and the token limit then no longer
    applies to its text (claude code's docs, mcp, "raise the limit for a
    specific tool"). the key is claude code's own; what another mcp client
    does with a long reply was not checked.
  - `claude mcp get NAME` and `claude mcp list` start the servers to check
    their health; the readme's install steps use `claude mcp list` to build
    the plugin's environment once. `alwaysLoad` makes session start wait at
    most 5 seconds for a server, less than a first environment build.
  - a plugin from a local-directory marketplace runs its mcp server from the
    checkout (`${CLAUDE_PLUGIN_ROOT}` is the checkout's path, `claude mcp list`
    shows it); its data folder is
    `~/.claude/plugins/data/{plugin}-{marketplace}` and is deleted on
    uninstall unless `--keep-data`.
  - claude code's docs (plugins/loading, "in-place and copied plugins"):
    a relative-path plugin in a marketplace added from a local directory
    loads in place, skill included, and edits take effect at the next
    session start or `/reload-plugins` without a version bump. the install
    still writes a copy of the working tree (`.venv/` and `data/` included,
    about 125 mb) to `~/.claude/plugins/cache/weltsuche/weltsuche/{version}`
    and records it as `installPath`; nothing loads from it. an update marks
    the old copy `.orphaned_at` and removes it 14 days later.
- **uv.** a fresh environment takes about 16 s with a cold cache; hardlinks
  from uv's cache to a checkout on another drive fail and uv copies instead (10 s);
  the plugin's data folder sits in the home directory, normally on the
  same drive as uv's cache, and links. editors and claude code's
  language server need `[tool.pyright] venvPath/venv` to see uv's `.venv`.
- **git on windows.** `core.autocrlf` would give checkouts crlf; the repo
  pins lf.

## 7. operating it

- what is going on: `uv run python -m weltsuche status` (engines resting,
  cache, data folder), `... check`, `... fetch URL` (notes, `tried`, error),
  and `weltsuche.log` in the data folder (every request, every traceback).
- refreshing a saved page: capture it with the engine's own request and save
  `resp.text` under `tests/pages/{engine}/` (`PAGES` in tests/helpers.py),
  which is committed, so scrub it first: cookie values (`BAIDUID`,
  `yandexuid`), token and session values (`token":"..."` in any case,
  naver's `g_suid`/`g_puid`), startpage's form `sc` code, the client ip
  (`X-Real-Ip` in anubis challenges, baidu's `connIp` and `oriConnIp`, also
  as a plain integer), and the visitor's
  location, which result pages carry from geo-ip: coordinates (startpage
  `req_loc`, brave `geoLocation`, yandex weather links), city and region
  (startpage `gcs`/`gr`, brave `city`/`postal_code`/`user_location_label`,
  yandex `lr=` and `regionData`), timezone. replace values with neutral
  placeholders or zeros so the markup stays intact, then search the file
  for the place names again. `tests/fixtures/` and `tests/live/` are
  gitignored and stay on the machine that captured them: a test that reads
  them (`_capture` in test_engines_web.py) skips on every other clone.
- adding an engine: a module with `NAME`, `HOME`, optional `WEIGHT`,
  `BREAKER` and `PARAMS`, and `search()` that requests with `check=False` and returns
  `settle(resp, parse, query)`, or reads a json api through `api_json`; a
  saved page under `tests/pages/{engine}/` and a parser test; a place in
  `ENGINES_BY_LANG` or `ENGINE_SETS`, and the module in `engines.MODULES`.
  `check` rejects names that exist nowhere.
- the checkout and the plugin keep separate data folders (`data/` and
  `${CLAUDE_PLUGIN_DATA}`), so a breaker or cache in one is not seen by the
  other; the ip reputation behind them is shared all the same.
- adding a site route: a reader in its own module under `sites/` that
  returns a `Page` and raises `ApiError` for a wrong answer, an entry in
  `SITES` (`sites/table.py`) in order of preference, a test for its url
  matching.

## 8. open issues

open work, with why and how to build it, is in [TODO.md](../TODO.md).

## 9. timeline

- 2026-09-27: first version, a python project with a self-bootstrapping
  launcher, registered by hand as a user-scope mcp server.
- 2026-09-29: audit against claude code's WebSearch; url vetting, walls,
  charsets, extraction, per-host spacing, startpage (clock skew); public
  frontends, apis and route racing for walled sites; two independent reviews
  (24 findings, fixed); pydantic models; the plugin with uv; this repo.
  later that day: code and developer engines (github, github code search,
  grep.app, codeberg, gitlab, gitee and gitcode through startpage, hacker
  news, qiita, zenn, juejin, csdn, v2ex, habr, velog), engine sets, the
  github cli login, raw-file and gitee fetch routes, and tool routing in the
  skill. then: headless autonomy runs (`claude -p` with questions that never
  say "search"): both sessions invoked the skill on their own and used
  native chinese queries and the `code` set; fixes from what they showed:
  `alwaysLoad`, shorter instructions, a github repository route, no gap
  between the two api calls of one page read.
- 2026-10-03: review against claude code's plugin docs and a live check of
  every engine and route. fixed: the host-only cookie bug behind startpage's
  redirect loop, the root `.mcp.json` doubling as a broken project server,
  double-encoded tool replies, the `us` region fallback. added: naver and
  naver blog, stack overflow search, npm, crates.io, pubmed, arxiv, the
  `packages` and `science` sets, `fetch(focus=...)`, routes for telegram
  posts, naver blog posts, crates.io and pubmed. removed: the install
  scripts. the test fixtures were scrubbed of the visitor location result
  pages carry. then two independent reviews (error handling and retry
  semantics, correctness): an ipv6 url poisoned every later fetch of the
  process (curl RESOLVE), every 4xx and 5xx rested an engine an hour,
  degraded pages were cached, focus took 15 s on one long line and saw no
  word in hindi, language tags were cut to two letters, config values of
  the wrong type failed far from their cause; all fixed, each with a test
  where the cause was subtle.
  later that day: the shop and stay engines (amazon, ebay, kleinanzeigen,
  airbnb) with `params`, product and room routes, the skill split in three
  files, and no blocking file work on the event loop. a review of that work
  found the airbnb room route requesting look-alike hosts off the public
  web, amazon links without `www.` crashing, kleinanzeigen ads borrowing
  their neighbours' facts, prices of a million sent as `1e+06`, and a
  cookie file read that undid a newer deletion; all fixed, with tests.
- 2026-10-05: the session transcripts of 35 real uses were read for how the
  tools get called. `search_many` was used as designed (2 to 8 queries a
  call, en, de, zh, ja, ru, he, ko); `fetch` never was: 204 calls, one per
  turn, each waiting for its reply, though the skill asked for one batch
  since the start. added `fetch_many`. startpage's "parser found nothing"
  showed up repeatedly in those sessions but not in two live checks, so it
  is filed as intermittent, not fixed. testing `fetch_many` live found
  "showcaptcha" as a text marker blocking short mediawiki pages, whose
  config names `wgConfirmEditForceShowCaptcha`; it is a url check now, and
  the weak markers skip script and style contents. a review the same day
  found two faults in `fetch_many`: one or two urls got 48,000 or 24,000
  characters each, more than `fetch` gives, and a reply of 8 long pages
  (51,179 characters) was saved to a file by claude code, so no page
  arrived. the share is capped at `FETCH_MAX_CHARS` and the tool declares
  its own reply limit. what the review left open and is still open is in
  TODO.md.
- 2026-11-24: rebuilt from the last committed state (the earlier test
  suite and uncommitted patches were never in the repository; tests are
  committed now). policy
  change: a block is no longer final. measured that day: startpage sent
  every search to its block page because of our own 14-key `preferences`
  cookie (three keys pass), brave hides result urls behind `/go/v1/`
  redirects (resolved one by one, at most 6: ten at once earned a 429),
  amazon eu stores and ebay wall this ip under every profile (amazon.com
  and .co.jp answer), yandex answers only its touch page to safari_ios,
  nitter instances sit behind "gandalf" (was read as the page), zhihu
  question pages need a login for every client and a real browser, google
  direct gets its javascript page under every profile tried. added:
  profile rotation in net.py (IMPERSONATE_FALLBACKS); the fetch rescue
  chain (profiles, jina reader, camoufox, wayback, archive.today) with
  `rescue`, `route`, `fresh` and hard deadlines; shop engines answering
  through `site:` searches when walled; engines yahoo (safari only), so360,
  daum, seznam, marginalia, openalex, crossref, semanticscholar, reddit
  (site engine); sets `deep`, `forums`; `time`, `sites`, `exclude_sites`,
  `filetype` on every search; tools `research` and `links`; the skill's
  playbooks. rejected after live tests: mojeek, ecosia, qwant, presearch,
  sogou (captchas), mullvad leta (gone), metager (key), public searxng
  (0 of 40 served json), lightpanda (no native windows build).
- 2026-11-24 and 2026-11-25: the patches made between 2026-10-03 and
  2026-10-31 were lost; a copy of weltsuche 0.2.0 dated
  2026-10-31 survived (about 9,600 lines in 54 files on top of commit
  862a2eb, no tests). it was compared line by line with 0.3 and ported in
  17 packages, each with new tests: forum threads, office documents, feeds
  and sitemaps, json shaping, pdfs on disk page by page, redirect-hop
  vetting, the onion guard, the memory cap, the cache size cap, argument
  checks, the `call` command, safe search as a setting. where the copy did
  worse, 0.3's code stayed; the facts it carried are in section 10.

- 2026-11-25 and 2026-11-26: the feature round. tools `paper` and
  `inspect` (23 tools); fetch reads a paywalled publisher page or a doi
  link as the paper's open copy and a google news link as the publisher's
  page; sets `medical`, `legal`, `news`, `video`, `images`, `books`;
  geizhals and idealo in `shopping`; `SEARCH_ESCALATION` with public
  searxng instances as its last step; the `next` field on failed and empty
  replies; `EngineStatus.raw` and `Page.raw_excerpt`; engines rotate browser
  profiles on a wall; repo, sitesearch and sites split into packages; eight
  topic skills. dropped after live checks: google books (keyless quota 0,
  2026-11-26), openjur (a slider captcha). what each engine and site did is
  in section 11 and in reference.md.

## 10. facts carried over from the 2026-10-31 copy

each line carries the date it was measured or read.

- **libraries.**
  - pypdf 6.19.0 has `apply_configuration` and `Configuration.jbig2dec_binary`
    (`pypdf/_configuration.py`, exported in `pypdf/__init__.py`); with a
    jbig2dec binary on PATH it runs it in a temporary directory. checked
    2026-11-24, hence the `pypdf>=6.19` floor.
  - ripgrep skips `.venv` because uv writes `.venv/.gitignore` holding `*`:
    a directory search there finds nothing; grep the file path or pass
    `--no-ignore` (2026-11-24).
  - curl_cffi 0.16.3: `AsyncSession` defaults to `trust_env=True`, so
    `http_proxy`, `https_proxy` and `ALL_PROXY` apply unless turned off;
    `AsyncSession.request` takes no per-request `curl_options`, so `RESOLVE`
    pins are session-wide (read in its source, 2026-11-24).
  - selectolax 0.4.13 modest `strip_tags(recursive=True)` deletes every node
    of a tag, nested matches included: a double free. a `<nav>` inside a
    `<nav>` on rpcfast.com grew one server to 52 gb with the gil held
    (2026-10-20). decompose only the outermost match. lexbor names comment
    nodes `-comment`, modest `_comment`; `css_matches` is true for a node
    that merely contains a match.
  - trafilatura: about 2.1 s per mb of html up to 8 mb, 161 s for 32 mb,
    holding the gil up to 22.5 s at a time; of an 8 mb article it kept 784
    characters; metadata alone from the first 200,000 characters took
    0.16 s; lexbor's visible text of 32 mb took 3.6 s (2026-10-20).
    trafilatura 2.2.0 exports `extract_metadata(filecontent, default_url,
    date_config, extensive, author_blacklist)`.
  - pypdf: a 210 mb pdf of 200 scanned pages held 210 mb once read; clearing
    `reader.resolved_objects` every 25 pages kept the peak at 49 mb; after
    every page it was 7 to 65 % slower (2026-10-21).
  - python's `ipaddress` calls `64:ff9b::/96` (nat64) and `::/96`
    (ipv4-compatible) addresses global whatever ipv4 they carry (python
    3.14.10, 2026-11-24): `net.vet_ip` judges the carried ipv4.
  - mcp 1.30.0: fastmcp's argument models ignore unknown fields, so
    `{"engine": "github"}` ran the defaults silently (2026-10-30); it
    registers `call_tool` with `validate_input=False`, so a subclass sees the
    raw arguments (`server._Server`).
  - logging: `basicConfig` gives a `QueueHandler` without a formatter
    `LEVEL:name:message`, so the listener's lines carried level and name
    twice (reproduced 2026-11-24); a log call before logging is configured
    goes to the last-resort handler, which drops INFO.
  - windows' monotonic clock ticks every 15.6 ms, and asyncio before 3.13
    ran a timer due within one tick: a timeout handler compares the
    deadline that fired, not the clock. `int()` of a refresh delay with
    thousands of digits raises past the digit limit, and `'²'.isdigit()` is
    true while `int('²')` refuses it (2026-10-30).
- **pages and formats.**
  - forum threads (2026-10-12): trafilatura kept 3,266 of 21,459 characters
    of a xenforo thread, dropped whole posts of an ipb 3 thread and every
    author and date of a discourse thread. markers: xenforo 2.2/2.3 `<html
    id="XF" data-template="thread_view">`; discourse's crawler view, meta
    generator `Discourse` and `div.crawler-post` (20 posts a page); ipb 3
    `body#ipboard_body`; phpbb 3.2/3.3 `body#phpbb.section-viewtopic`;
    invision 4/5 `body[data-pagecontroller=topic]`. phpbb numbers no post
    on a `?p=ID` page.
  - index pages against articles (55 pages, 2026-10-31): articles had at
    most 57 % short or linked lines and 47 % such characters, index pages
    72 to 100 % of lines or 71 to 100 % of characters; the link-text share
    was 0.00 and 0.02 for a cheat sheet and a poem against 0.17 to 1.00 for
    index pages.
  - memory: an html page takes 9 times its size to read, 17 times with one
    emoji (python then stores 4 bytes a character); parsed json costs 24 to
    34 times its text, json-ld 39 times (2026-10-21, 2026-10-30).
  - zip bombs (2026-10-30): deflate packs at most about 1032:1, real office
    xml 10 to 100 times; zipfile reads the whole central directory before
    members can be counted and never unpacks past a member's declared size;
    bzip2 and lzma unpack a whole block per call. expat 2.4+ caps entity
    expansion and ElementTree resolves no external entity.
  - office files (reviews 2026-10-30/31): 40 docx headers of 1 mb took 17 s;
    a 3 kb epub naming one 1 mb chapter 200 times and a 2 kb pptx naming
    one slide 80 times took 34 s; a pptx slide of 900,000 empty shapes took
    5 s; a 4 million character sheet of 64 columns took 8.5 to 10.6 s.
  - excel dates (ecma-376 part 1, 18.8.30, read 2026-10-30): built-in number
    formats 14-17, 27-31, 34-36 and 50-58 are dates, 18-21, 32, 33, 45 and
    47 times, 22 date and time, 46 a duration; serials count from
    1899-12-30 with lotus' fake 1900-02-29, so serials below 60 shift a
    day; `date1904` adds 1462 days.
  - content types (2026-10-30/31): python's own feed came as
    `application/octet-stream`, a `download.php?id=5` document as
    `application/force-download`; apache `AddEncoding` serves `.xml.gz` as
    `application/x-gzip` with `Content-Encoding: x-gzip`, which curl
    decodes; file-examples.com's `.xlsx` and `.docx` addresses serve an html
    page whose script starts the download; csv arrives as `text/csv`,
    `application/csv`, `text/tab-separated-values`, `text/plain`,
    `application/vnd.ms-excel` or a vendor `+csv` type.
  - sitemaps.org caps one sitemap at 50 mib uncompressed. the old `<loc>`
    regex returned `&amp;` undecoded and lost cdata and prefixed tags
    (read 2026-11-24).
- **network.**
  - archives: every failed url once went to archive.org whole, logins and
    tokens included (review 2026-10-30); `fetch.asked_as` strips
    `user:pass@`, the fragment and secret-named query parameters, and lists
    sessionid, phpsessid, jsessionid, authtoken and accesstoken whole.
    archive.org answered a 429 on 2026-10-31.
  - dns: windows reports error 11001 both for a name that does not exist
    and for a lookup that failed; elsewhere `EAI_AGAIN` means "for now".
    three dead links in one call once read as a dead resolver (2026-10-30).
    a name server that failed the first lookup and answered the second with
    127.0.0.1 got the request when a failed lookup was handed to curl
    unpinned (2026-10-12): refuse instead.
  - pins: curl percent-decodes the host before it resolves it or looks up a
    pin, and looks a pin up by its ascii spelling, so pin the idna,
    percent-decoded name (2026-10-31; `bücher.test` measured 2026-11-24). a
    `RESOLVE` line for an ipv6 literal made every later request fail with
    curl error 49 (2026-10-03).
  - redirects: curl_cffi with `allow_redirects=True` followed a 302 to
    127.0.0.1 unvetted, from a site route's api and an engine's api
    (2026-10-30); `net.Http._hop` now vets and pins every hop.
  - bot-wall headers (each vendor's docs, 2026-10-30): cloudflare
    `cf-mitigated: challenge`; aws waf `x-amzn-waf-action` (challenge as
    http 202, captcha 405); datadome `x-dd-b`, `x-datadome: protected`;
    akamai `server: AkamaiGHost` on its 403 (forum reports); sucuri
    `x-sucuri-id`; imperva `x-iinfo`.
  - anubis: two overlapping payments for one origin void each other; all
    three startpage one-hour rests of 2026-10-12 followed overlapping
    solves. difficulty 6 averages about 17 million hashes, some 50 s at
    0.35 million a second; an abandoned solver thread hashed on for minutes.
  - claude code saves an mcp reply longer than 50,000 characters to a file
    unless the tool declares `anthropic/maxResultSizeChars` (taken up to
    500,000): 49,652 characters came through, 51,179 did not (2026-10-05).
  - most mcp clients fail a tool call after 60 to 120 s (the copy's notes,
    2026-10-31); claude code's own limit was not checked.
- **engines.**
  - brave answered http 429 after four to eight searches in a row 5 s apart
    (2026-10-12) and 5 times in 70 answers (2026-10-30): `ENGINE_GAPS`.
  - `site:` bursts: a batch of forum searches carried from carrier to
    carrier rested startpage, duckduckgo and brave for an hour (2026-10-30):
    `SITE_GAP_S`. startpage, duckduckgo and brave each answered eight sites
    joined by `OR` (2026-10-12); google reads only 32 words of a query.
  - duckduckgo: `asyncio taskgroup (site:docs.python.org OR
    site:stackoverflow.com) -site:reddit.com` gave no result, the same
    without brackets seven on-site hits (2026-10-30); brackets without a
    `-site:` measured fine on 2026-11-24. a second unquote of `uddg`
    decoded the target's own escapes (`%0A`, `C%2B%2B`); its no-results
    page also goes to clients it distrusts, so an empty answer is not
    cached.
  - wikipedia's search api found nothing for 1,810 of 2,490 searches in one
    log (73 %), from 55 % at one word to 77 % at eight: it matches only
    articles holding every word (2026-10-30).
  - naver (since october 2026): `where=web` returns the integrated page;
    results are the `data-meta-ssuid` sections `web` and `review`; an
    influencer box was the top hit; `nso=p:1d|1w|1m|1y` sets the period
    (2026-10-30/31).
  - npm ranks by text match alone since 2024-12-02: "http client" put a
    package last released in 2018 above axios, which came 7th (2026-10-30).
  - arxiv keeps no english stop words, so "attention is all you need" found
    nothing (2026-10-30; the eval case science-pile-dataset-size hit the
    same on 2026-11-24). its date filter is `submittedDate:[yyyymmddhhmm TO
    yyyymmddhhmm]` in gmt.
  - openalex without a key: $0.10 a day per ip address at $0.001 a search,
    reset at midnight utc; a 429 with `x-ratelimit-remaining` under 10 is
    the spent budget (help.openalex.org, 2026-10-30). crossref's keyless
    pool allows one list request a second, one at a time (from
    2025-12-01); type `component` is a paper's table or figure (2026-10-30).
  - yahoo: http 999 is its per-address limit; eu clients may get
    consent.yahoo.com or guce.yahoo.com; `vm=p` turns safe search off;
    adult results link through `rd.search.yahoo.com/.../RU=<target>/RK=`;
    an empty result is a full page with no pager (2026-10-30/31).
  - date filters (2026-10-30): baidu `gpc=stf=<from>,<to>|stftype=1` in unix
    seconds; yandex `date:>=yyyymmdd` (its help, not checked live); bing
    `filters=ex1:"ez1"` came back labelled "past 24 hours" with the same
    results (unapplied); pubmed `reldate` with `datetype=pdat` (not checked
    live).
  - safe-search switches (2026-10-31): brave cookie `safesearch`
    strict|moderate|off; bing `adlt` strict|demote|off; yahoo `vm` r|i|p;
    startpage `disable_family_filter` (cookie) and `qadf` (form)
    heavy|moderate|none; yandex `yp=<expiry>.sp.family:<0|1|2>`; duckduckgo's
    html endpoint, naver and baidu offer none a plain client can use.
  - redlib: the cookie `show_nsfw=on` lifts its nsfw gate; without it an
    nsfw post answers 403, which parks the instance, and nsfw posts vanish
    from listings (2026-10-31).
  - github rest: a json 403 with `x-ratelimit-remaining: 0` is the rate
    limit; read as a refusal, a repository was cached a day without its
    readme (2026-10-30).
  - frontends: parking network failures 6 h like dead hosts walled off every
    instance after one local outage (2026-10-03).
  - gitee's leave-site page `gitee.com/link?target=<url>` made 10 hits the
    gitee site engine cached (2026-10-30); a xenforo forum answered guests'
    searches with 403 while it served public threads to a plain client
    (2026-10-12).
  - head-fi.org still sends a plain client to `/bot/challenge` (seen
    2026-11-25): walled since 2026-10.
- **models and replies.**
  - weak-model trials (a self-hosted model, 2026-10-30/31): cli log lines on
    stderr were taken for part of the reply; "curl" in an error meant
    nothing; "the article extractor kept 326 of 5462 characters" read as if
    326 came back; "10 of 10 matching passages" read as a cut; a javascript
    notice in chinese and quotes.toscrape.com/js (30 characters of text)
    came back as articles; per-engine "unfinished (deadline)" lines without
    a next step left the model stuck.
  - reviews of 2026-10-30: a `<title>` of 195,000 characters came back whole
    (about 49,000 tokens); a search reply without `read` carried no
    untrusted warning; a page line `=== page 2 of 2` could open a fake reply
    block; 64 kb of focus on a 2 mb page took 17.7 s in a thread that cannot
    be stopped; a model-supplied `lang` with a line break reached the
    `Accept-Language` header.
- **process and platform.**
  - on 2026-10-20 a parser's c code ran away with the gil held and one
    server grew to 52 gb. a windows job object
    (`JOB_OBJECT_LIMIT_PROCESS_MEMORY` 0x100,
    `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE` 0x2000,
    `JOBOBJECT_EXTENDED_LIMIT_INFORMATION` through `SetInformationJobObject`
    class 9) caps one process and ties its children; on linux
    `RLIMIT_DATA` (`RLIMIT_AS` counts each thread's 64 mb malloc arena)
    (2026-10-30).
  - onion addresses (rend-spec-v3, read 2026-10-31): v3 = base32(pubkey 32
    bytes | sha3_256(".onion checksum" | pubkey | 0x03)[:2] | 0x03); the
    first 52 letters hold the key, so an address cut to 52 to 55 letters
    still names one service; v2 addresses were retired in 2021.
    `net.holds_onion` keeps them away from dns, the archives and jina.
  - lightpanda has no windows build (wsl2 or docker); its telemetry is on
    unless `LIGHTPANDA_DISABLE_TELEMETRY` is set; it rejects a
    `--user-agent` containing "Mozilla" (1.0.5) (2026-10-31).
  - playwright 1.62.0: `page.content()` serializes doctype plus outerHTML in
    the utility world, out of the page scripts' reach; `route.abort()` takes
    `namenotresolved` and `blockedbyclient` (2026-10-31).
  - test doubles: `tests/helpers.py` holds the shared ones (`config`,
    `MemCache`, `NullCache`, `QuietBreakers`); a breaker double the code
    spaces through needs a `reserve` method, as `QuietBreakers` has
    (2026-11-27).
  - code that embeds weltsuche imports more than its entry points, and a
    rename breaks it at import or at the first call: `settings.load(dir)`
    and `runtime.Runtime(cfg, dir)` with its `start`, `close`, `config`,
    `http.request`, `http.navigate`, `cache.get`, `cache.put`,
    `breakers.status` and `breakers.open`; `net.Blocked`, `RateLimited`,
    `Rejected`, `Resting`, `UnsafeUrl`, `describe` and `vet_url`;
    `state.Cache`, `frontends.park`, `models.reply_json`; and the sites
    helpers of the re-export block in `sites/__init__.py`, which in this
    repository only fetch.py and the tests read through the package. keep
    these names and their signatures (checked 2026-11-27).
  - opencode names an mcp tool `<server>_<tool>`, so the server
    instructions name no client's own tools (2026-10-31).

## 11. facts of the round of 2026-11-25 and 2026-11-26

- searx.space's checker fails the test search of most instances, so its
  success figure ranks instances weakly; and an instance whose page offers
  the json download (`input name="format" value="json"`) may still refuse
  its api: searxng.website did (2026-11-26). searxng.py asks the html page
  first and drops back to it when the api refuses.
- google news links no longer hold the publisher's url: the ids of 2026-11
  carry an `AU_yqL` token instead of a base64 address. decoding takes
  google's own call: the article page under `/rss/articles/` gives a
  signature and a timestamp, and batchexecute's `Fbv4je` answers with the
  url (2026-11-26).
- google news answered chrome with its 503 "sorry" page twice in a row on
  the rss feed while firefox and safari got the feed (2026-11-26), so the
  engine starts with firefox; two of four feed requests 7 s apart got its
  429 "sorry" page, hence `ENGINE_GAPS` 15 s.
- bing images decoys chrome: a fresh session got an empty http 200, the
  full results page dog photos for a cathedral's name; safari got the query's
  own images three times in a row (2026-11-26).
- europe pmc's `fullTextXML` took up to 25 s for one article, ncbi's
  efetch of the same jats about 1.3 s, so paper asks efetch first
  (2026-11-25).
- rechtsinformationen.bund.de (neuris, test phase) carries the federal
  courts' decisions of rechtsprechung-im-internet.de under the same
  document numbers, through an api that answers a plain get; the portal's
  own search needs a form tied to its session (sughashcode, 2026-11-25).
- courtlistener's rest api wants a token for search (v4 401, v3 403 for
  anonymous users, 2026-11-25); its results page is open and ranked by
  relevance, its atom feed sorted by date only.
- ema's site search answers plain clients with a security gate (http 401,
  "I'm human", 2026-11-25); the agency's daily json report of all medicines
  is open (about 5 mb, 2,765 records that day).
- openjur.de put a slider captcha in front of its search (2026-11-25): no
  engine. google books' keyless quota was 0 (2026-11-26): no engine.
- youtube answered every search with `gl=CN` with its "出了点问题" card and
  no video, and without a `gl` with videos (2026-11-26).
- amazon.nl answered this client in english until the store's own
  language cookie was set (2026-11-26); amazon.de and .fr answered curl
  with aws waf's challenge and the real browser with their pages
  (2026-11-25).
- ebay.com and ebay.de walled every route on 2026-11-25: curl under every
  profile got 403, curl with the browser's cookies passed twice and then met
  403 six times in seven minutes.
- geizhals.eu answered curl with cloudflare's managed challenge under every
  profile while .de and .at let safari through (2026-11-25). a query with no
  product gets uncategorised merchant offers ("qxzqwvlkjh zzyq" gave 30
  pillows, paints and tickets), which link to a bare number and are left
  out.
- core's keyless api answers 10 requests per window per address
  (x-ratelimit-limit 10, 2026-11-25).
- a pdf found by searching a paper's title was taken for the paper when
  most title words appeared in its first pages: a paper citing it in its
  opening lines matched. the copy must open with the title word for word
  (2026-11-25).
- an elsevier article url names only its pii; crossref keeps the doi under
  the work's alternative-id (S0140673620301835 gave
  10.1016/s0140-6736(20)30183-5, 2026-11-26).
