# similar tools and what weltsuche lacks

as of 2026-11-24; the state of the working tree and the gap statuses were
updated up to 2026-11-28.

this file merges four research sweeps run on 2026-11-24 (MCP servers and search tools like weltsuche; code and project search; browser capture and reverse-engineering tools; keyless vertical sources) and checks them against this working tree on the same day, uncommitted modules included. an item marked [unverified] was not tested by the sweep that found it, nor since. some sweep notes carry UTC dates and read 2026-11-25.

effort: S is one module and its tests, up to a day. M is several modules or a new tool, a few days. L is a week or more.

where: "inside" is weltsuche itself; "inside, opt-in" is off by default because the queries go to a third party; "plugin" is the skill and agent files; "separate MCP" stays out of this repository.

## state of the working tree

the sweeps of 2026-11-24 found 8 registered tools and the modules below unregistered. on 2026-11-25 `server.build` registered 21 tools, on 2026-11-26 23. on 2026-12-05 search_many and research merged into `search` (`queries`, `read`) and fetch_many into `fetch` (`requests`); with download, downloads and the three browse tools that made 25, and on 2026-12-09 download(action), browse(action), crawl as links' depth and the removed dorks made 20 (docs/knowledge.md, decisions). the list as of 2026-12-05:

| tools | module | state on 2026-11-28 |
|---|---|---|
| search, fetch, links, flights, engines_status | search.py, research.py, fetch.py, links.py, flights.py | registered |
| find_files, crawl | files.py, crawl.py | registered |
| site_search | sitesearch/ (a package since 2026-11-26) | registered |
| dork_search, dorks | dorks.py, skills/weltsuche/dorks.md | registered; search rewrites each engine's operators through `dorks.rewrite` |
| suggest (autocomplete, alphabet run) | suggest.py | registered |
| places, place_details, route, distance_matrix | maps.py | registered |
| repo (one repository: overview, tree, files, read, grep) | repo/ (a package since 2026-11-26) | registered |
| find_projects | projects.py | registered |
| http_request (the touchdown request) | request.py | registered |
| inspect (a page's xhr and fetch calls, with replays) | inspect_tool.py | registered 2026-11-26; websockets, `search`, `wait_for`, the capture store and `http_request(from_capture=...)` since 2026-11-28 |
| paper (metadata and the open full text) | papers.py | registered 2026-11-26; fetch uses it for paywalled publisher pages |
| the escalation's searxng step, the `next` field | searxng.py, nextcalls.py | used by search.py, and by the failed or empty replies of fetch, search, research, site_search, find_files and http_request |
| tolls: anubis, akamai bm-verify, amazon "continue shopping", js cookie, meta refresh, js redirect, self-submitting form, google consent page (reject all, since 2026-11-28) | tolls.py, anubis.py | used by net.py, fetch.py, request.py, maps.py and engines/airbnb.py |
| browser rescue, cookie harvest | browser.py | camoufox; records main-frame document responses, and the xhr and fetch calls and websockets through inspect's tap |

## checks made for this file

- grep.app's web API (`https://grep.app/api/search?q=impersonate&page=1`) answered 200 with JSON under the curl_cffi chrome, firefox and safari profiles. sweep 2 had seen HTTP 429 with a "Vercel Security Checkpoint" page, so the checkpoint comes and goes. `https://mcp.grep.app` answered `tools/list` with 200 and the `searchGitHub` tool.
- DNS: archive.ph was NXDOMAIN through two resolvers (9.9.9.9 among them) while 1.1.1.1 and 8.8.8.8 returned addresses; archive.today resolved.
- venv: curl_cffi 0.16.3, camoufox 0.5.9, playwright 1.62.0, mcp 1.30.0, trafilatura 2.2.0, selectolax 0.4.13, pypdf 6.19.0, pydantic 2.13.5. Python 3.14 with SQLite 3.50: an FTS5 table with the trigram tokenizer answered a substring MATCH.
- camoufox's browser download takes 2.41 GB under `%LOCALAPPDATA%\camoufox` (camoufox/pkgman.py sets `INSTALL_DIR` from platformdirs' `user_cache_dir`); browser.py said "about 100 mb" (status 2026-11-27: it says about 1.3 gb to download and 2.4 gb on disk).
- read in the code: `Hit` has no date field (models.py); research splits `PAGES_BUDGET_CHARS` (78,000 then, 120,000 since 2026-12-09) evenly over the pages it reads; `fetch._focus` ranks passages by how many focus words they contain; `browser._Tab` keeps main-frame document responses only; server.py imported none of the new modules then (it registers them since, see the table); `ENGINES_BY_LANG` has rows for `*`, zh, ru, ko, cs and sk; the yahoo engine sends Japanese queries to search.yahoo.com (Bing's index).

everything else comes from the sweeps.

## gap list

priority 1 is gaps 1 to 9, priority 2 is gaps 10 to 22, priority 3 is gaps 23 to 31.

### priority 1

#### 1. register the new modules as MCP tools, with a small schema

status 2026-11-26: the modules are registered (23 tools since paper and inspect) and search rewrites operators per engine through dorks.py. open: `TOOLS_ENABLED`, `HIDDEN_PARAMS`, moving the per-engine PARAMS out of the search description, and the schema token measurement.

why: nine modules exist (table above) and Claude can use none of them: server.py registers none of the tools in eight of them, and nothing calls dorks.py. the plugin sets `alwaysLoad: true`, so every tool schema is paid in every session; knowledge.md measured about 1.5k tokens for four tools, and the search description already inlines every engine's PARAMS and every engine set.

how:
- register find_files, crawl, site_search, suggest, places, place_details, route, repo, find_projects and http_request in `server.build`, with their pydantic Field descriptions and `anthropic/maxResultSizeChars` from each module's `REPLY_MAX_CHARS` (files 90,000, crawl 90,000, request 80,000). add the same as CLI subcommands with `--json`.
- wire `dorks.translate(query, engine)` into `search.search`, which today sends one google-style dork to every engine in `DORK_ENGINES` (dorks.py measured that duckduckgo and yahoo drop an `intitle:` term together with its word, yahoo answers `ext:` and `inurl:` with an empty page, and naver answers `intitle:` with one); offer `dorks.preset()` query sets through research or a small dorks tool. files.py keeps its own operator table (`MAIN_ENGINES`, `VARIANTS`, from operators.md of 2026-10-03) and search.py its `DORK_ENGINES` set: derive both from dorks.py's `MATRIX` (measured 2026-11-24), so the three cannot disagree.
- `TOOLS_ENABLED` and `HIDDEN_PARAMS` in config.example.py (Jina MCP's include_tools and exclude_tools, Kagi's `KAGI_HIDDEN_PARAMS`, Bright Data's `GROUPS`).
- move the per-engine PARAMS out of the search description into engines_status or a `describe(engine or set)` tool (mcp-omnisearch); hide `route="browser"` when camoufox is missing (open-webSearch).
- consider `url: str | list[str]` on fetch and `query: str | list[str]` on search in place of the `*_many` tools, as Jina MCP 1.10 and wigolo did; knowledge.md's 2026-10-05 finding (a list-shaped tool gets batched, an instruction does not) should carry over to a list-typed parameter [unverified].
- measure the schema tokens before and after; update README, reference.md, SKILL.md and config.example.py in the same change.

effort: M. where: inside (server.py, app.py, config.example.py, docs). from: Jina MCP, Kagi MCP, Bright Data MCP, mcp-omnisearch, open-webSearch, wigolo.

#### 2. archive.today rescue: archive.ph does not resolve here

status 2026-11-28: the dns-over-https fallback is done. `net.vet_url` asks dns.google's json api for a name in `net.DOH_NAMES` (fetch adds archive.today's names) when the system's resolver cannot find it, vets and pins the answer like any other, and the page's notes name the resolver; dns.google answered archive.ph in 0.09 s and a request pinned to that address got archive.ph's front page under its own sni (knowledge.md, section 5). open: the lower-trust note on archive.today's copies, keeping archive.today out of the browser route, and the other memento archives.

why: fetch.py builds `https://archive.ph/newest/{url}` (lines 603 and 982), and archive.ph was NXDOMAIN on some resolvers (see checks), so the last rescue fails on every page with a DNS error. the known cause (sweep 4): archive.today's name servers give bad answers to resolvers that send no EDNS Client Subnet. separately, English Wikipedia blacklisted the archive.today domains around 2026-02-20 after reports that its CAPTCHA page requested a blogger's site every 300 ms and that snapshots had been altered (heise, SC Media; not re-checked).

how:
- try the hosts of crawl.py's `_ARCHIVE_HOSTS` with archive.today first. on NXDOMAIN, resolve through DoH JSON (`GET https://dns.google/resolve?name=archive.ph&type=A`) and pin the address through the CURLOPT_RESOLVE vetting net.py already does; name the resolver as the cause in `tried`.
- mark such copies "archive.today, lower trust since 2026" in `notes`, and never open archive.today in the browser route, where its script would run.
- more Memento archives next to wayback: arquivo.pt (`/wayback/cdx?url=&output=json`, `/wayback/timemap/link/<url>`), the UK Web Archive (`https://www.webarchive.org.uk/wayback/archive/timemap/link/<url>`; about 17,800 mementos for bbc.co.uk/news), Ghostarchive (`https://ghostarchive.org/search?term=`), and `https://archive.org/wayback/available?url=&timestamp=` for one URL. the Memento TimeTravel aggregator is gone (LANL shut it down on 2025-09-05); MemGator (MIT, Go) lists TimeMap endpoints worth copying.

effort: S. where: inside (fetch.py, net.py). from: sweep 4 (archive entries), crawl.py.

#### 3. small fixes the sweeps turned up

why: each is a few lines and removes a silent failure or a wrong statement.

how:
- grep.app: keep the web API, which answers now, and add `https://mcp.grep.app` as the fallback: POST with `Accept: application/json, text/event-stream`, JSON-RPC `tools/call` of `searchGitHub` with {query, matchCase, matchWholeWords, useRegexp, repo, path, language[]}. the server is stateless; the reply is SSE `data:` lines holding `Repository: ... Path: ... --- Snippet 1 (Line N) ---` blocks. add "Vercel Security Checkpoint" to the block markers. this covers engines/grepapp.py and `repo/grep.grepapp()`.
- OpenAlex: since 2026-02-13 keyless calls share $0.10 a day per IP and a search costs $0.001, about 100 searches a day for every client on the network. read `x-ratelimit-remaining-usd` and `x-ratelimit-reset` on every answer and rest the engine below about $0.005 until the reset; resolve DOIs through `/works/doi:<doi>`, which the docs call free; offer an optional key in config.py, and never follow the notice's advice to request a key automatically (that sends an email address).
- curl_cffi 0.16.3 to 0.17.0 (2026-10-26, curl-impersonate 2.3.0): new targets chrome151 and chrome152, firefox153 to firefox155 and safari270. the pin `>=0.11,<1` allows it: `uv lock --upgrade-package curl_cffi`, then the tests.
- a per-host transport table in config: news.google.com answered the chrome profile with 503 "Sorry" six times and firefox and safari with 200 (sweep 4), so pin it to firefox (status 2026-11-26: the google_news engine starts with firefox, bing_images with safari, through an engine's own `PROFILE`; no table in config); ecosyste.ms answers browser user agents with 402 (projects.py sends curl's user agent to ecosyste.ms); Codeberg answers a Chrome/131 UA with 403 "old Chrome version", so forges get a neutral UA.
- camoufox: correct "about 100 mb" in browser.py (2.41 GB here; the camoufox-159 zip alone is 1,266 MB per sweep 3) and `DOWNLOAD_WAIT_S=90`, which cannot cover a first download (status 2026-11-27: browser.py says about 1.3 gb to download and 2.4 gb on disk; status 2026-11-28: a read that needs the browser waits only while the download's pace says it ends in time, and the reply and engines_status show how far it got). move the install into the data folder by setting `camoufox.pkgman.INSTALL_DIR` before the first launch (checked 2026-11-28: camoufox 0.5.9 binds the folder at import in four modules, and `remove_incompatible_data` deletes a folder that holds files but no `.0.5_FLAG`, so setting it later moves nothing; the install stays where camoufox puts it).

effort: S each. where: inside (engines/grepapp.py, repo/, engines/openalex.py, net.py, browser.py, uv.lock). from: sweeps 2, 3 and 4.

#### 4. search engines for social posts, videos and podcasts

status 2026-11-26: videos done: the `youtube` engine (innertube's search, the web client) and `bilibili` (warm session, search.bilibili.com as the referer) in the `video` set, bilibili for zh. open: the social search (bluesky, mastodon, lemmy, hacker news comments, pullpush), niconico and the other video sources, podcasts, broadcasters, the nitter health list. 2026-12-05: the `social` set (bluesky, lemmy, mastodon tags) and niconico, dailymotion, sepiasearch, odysee, rumble, vimeo, bitchute and brighteon in `video` are built; hacker news comments, pullpush, podcasts, broadcasters and the nitter health list stay open.

why: sites/ reads Reddit, X, YouTube, Instagram, TikTok, Threads, Bluesky, Telegram, Mastodon and Bilibili by URL, but finding the posts depends on `site:` dorks through web engines, which index social posts late and thinly.

how (two new engine sets, "social" and "video"):
- Bluesky: `GET https://api.bsky.app/xrpc/app.bsky.feed.searchPosts?q=&limit=25&sort=latest|top&lang=&since=&until=`. public.api.bsky.app answers searchPosts with 403. page with `until=<oldest indexedAt>`, since cursor paging without a login got 403 (reports from July to September 2026); keep an optional app-password login in config for the day keyless search closes.
- Mastodon: a logged-out `/api/v2/search?type=statuses` returns nothing. use `GET https://<instance>/api/v1/timelines/tag/<tag>?limit=40` and Tootfinder `GET https://www.tootfinder.ch/rest/api/search/<q>` (it indexes opted-in accounts only; cut the HTML appended after the JSON line).
- Lemmy: `GET https://lemmy.world/api/v3/search?q=&type_=Posts&sort=TopAll&limit=20`.
- Hacker News comments: the Algolia API with `tags=comment`; the engine searches stories today.
- Reddit: PullPush `https://api.pullpush.io/reddit/search/submission/?q=&size=25` answered, but knowledge.md dropped it on 2026-10-03 as a thin index that does not rank by relevance, so use it for recent posts in date order only. Arctic Shift search answered 422.
- YouTube (built 2026-11-26): InnerTube `POST https://www.youtube.com/youtubei/v1/search?prettyPrint=false` with `{"context":{"client":{"clientName":"WEB","clientVersion":"2.20251120.01.00","hl":"<lang>","gl":"<CC>"}},"query":"...","params":"EgIQAQ=="}`; results at `contents.twoColumnSearchResultsRenderer.primaryContents.sectionListRenderer.contents[].itemSectionRenderer.contents[].videoRenderer`. `params` `EgIoAQ==` keeps videos with subtitles, so a search with `read=N` reads transcripts through the existing player route. the upload-date sort (`CAISAhAB`) came back unsorted: sort on publishedTimeText. page 2 comes through the continuation token. fallback: `/results?search_query=&sp=EgIQAQ%253D%253D` with the `SOCS=CAI` cookie, whose ytInitialData sites/youtube.py already parses.
- Bilibili (built 2026-11-26): in one session, `GET https://www.bilibili.com/` first (it sets buvid3 and b_nut), then `GET https://api.bilibili.com/x/web-interface/search/type?search_type=video&keyword=&page=1&page_size=20` with `Referer: https://search.bilibili.com/` and 3 s or more between calls (3 of 3 answered code 0). knowledge.md's 412 of 2026-10-03 came without that warm-up. a non-JSON answer is risk control: rest 30 to 60 minutes. fallbacks: the signed `/x/web-interface/wbi/search/type` (w_rid and wts from the img_key and sub_key of `/x/web-interface/nav`, documented in bilibili-API-collect) or yt-dlp's `bilisearchN:` prefix.
- Niconico: `GET https://snapshot.search.nicovideo.jp/api/v2/snapshot/video/contents/search?q=&targets=title,description,tags&fields=contentId,title,description,viewCounter,startTime,lengthSeconds&_sort=-viewCounter&_limit=50&_context=<app name>`; a hit is `https://www.nicovideo.jp/watch/<contentId>`. SearXNG's niconico.py xpath no longer matches the HTML.
- more video: Dailymotion `https://api.dailymotion.com/videos?search=&fields=id,title,url,created_time,duration&limit=20`, SepiaSearch for PeerTube `https://sepiasearch.org/api/v1/search/videos?search=&count=20`, Bing videos `https://www.bing.com/videos/asyncv2?q=&async=content&first=0&count=35`, Sogou video `https://v.sogou.com/api/video/shortVideoV2?query=&page=1&pagesize=20`, iQiyi `https://mesh.if.iqiyi.com/portal/lw/search/homePageV3?key=&current_page=1&mode=1&source=input&pageNum=1&pageSize=25`.
- podcasts: iTunes Search `https://itunes.apple.com/search?term=&media=podcast&entity=podcast|podcastEpisode&country=&limit=50` (Apple documents about 20 calls a minute, so 3 s apart) and fyyd `https://api.fyyd.de/0.2/search/episode?term=`; episode text from the feed's `<podcast:transcript>` link [how many feeds carry it: unverified].
- public broadcasters: MediathekViewWeb `POST https://mediathekviewweb.de/api/query` (Content-Type text/plain, body `{"queries":[{"fields":["title","topic","description"],"query":"..."}],"sortBy":"timestamp","sortOrder":"desc","future":false,"offset":0,"size":20}`); `url_subtitle` is a TTML transcript (ARD, ZDF, ORF, SRF). media.ccc.de `https://api.media.ccc.de/public/events/search?q=`.
- nitter instances from `https://status.d420.de/api/v1/instances` (healthy, rss, ping_avg) in frontends.py in place of the static list. X sent cease-and-desist letters in August and September 2026 and the nitter repository was archived (reported), so expect churn.

effort: M (S per engine). where: inside (engines/, frontends.py, ENGINE_SETS). from: free-search-mcp, SearXNG (youtube_noapi, bilibili, niconico, mediathekviewweb, fyyd), Kagi MCP (podcasts), sweep 4.

#### 5. file discovery from archive and URL indexes

why: files.py finds documents through dorks, open directory listings and bucket listings next to found files, and crawl.py walks links. a file nothing links to any more, or one no engine indexed, stays invisible. archive indexes list the URLs they know for a host, with MIME types, without crawling it.

how (a discovery phase in files.py, and a `sources=` option on crawl and links):
- Wayback CDX: `GET https://web.archive.org/cdx/search/cdx?url=<host>/*&matchType=domain&output=json&fl=timestamp,original,mimetype,statuscode&filter=mimetype:application/pdf&filter=statuscode:200&collapse=urlkey&limit=500`. size the job with `&showNumPages=true` (python.org: 3,489 pages), then walk `&page=N`; read a hit as `https://web.archive.org/web/<timestamp>id_/<original>`. never ask the timemap for a whole site: one answer was 100 MB.
- arquivo.pt, full-text search over archived pages and PDFs: `GET https://arquivo.pt/textsearch?q=&type=pdf&from=2010&to=2015&maxItems=50&siteSearch=<host>`.
- Common Crawl: the newest index id from `https://index.commoncrawl.org/collinfo.json` (CC-MAIN-2026-47), then `/<id>-index?url=<host>/*&output=json&filter=mime:application/pdf`; a record by `Range: bytes=<offset>-<offset+length-1>` on `https://data.commoncrawl.org/<filename>`, which is also a copy of a page that walls clients. the index answered the test client 504 six times while another network got answers: at most 1 request a second, stop on 503 or 504, no retry loop.
- AlienVault OTX `https://otx.alienvault.com/api/v1/indicators/domain/<host>/url_list?limit=500&page=1`, urlscan `https://urlscan.io/api/v1/search/?q=domain:<host>&size=100`, and crt.sh `https://crt.sh/?q=%25.<host>&output=json` for subdomains (1.2 MB in 5.7 s for python.org: cache it).
- findfiles.net, a German file search engine: `https://findfiles.net/en/serp/{all|document|text|image|audio|video}/?query=&contentguard=contentguard.off&page=N` (HTML; SearXNG's findfiles.py parses it).
- path probing with soft-404 detection: request a random path first, fingerprint the 200 "not found" page, compare (Crawl4AI's DomainMapper).
- rank candidate URLs before reading them: BM25 over URL tokens (host labels, path segments, query keys, character n-grams) or over head metadata; drop asset, webpack-chunk and Wayback junk URLs (Crawl4AI's AsyncUrlSeeder).
- crawl options from Tavily's crawl schema: `select_paths` and `select_domains` as regex lists, `max_breadth` (links per page).
- reference code: lc/gau (MIT, Go; providers wayback, commoncrawl, otx, urlscan) and cdx_toolkit (Apache-2.0, Python).

effort: M. where: inside (files.py, crawl.py, links.py). from: Crawl4AI, SearXNG (findfiles), Tavily MCP, Firecrawl MCP (map), sweep 4 (archive and URL-discovery entry).

#### 6. science: full text, open-access PDFs, regional literature, citation graph

status 2026-11-26: partly done. the `europepmc` engine (in the new `medical` set) and the `paper` tool: metadata from citation tags, crossref, openalex, europe pmc and arxiv, and the open full text through the article page, openalex, semantic scholar, pmc's jats (ncbi efetch, then europe pmc), biorxiv and medrxiv, arxiv, core and an author's copy. unpaywall is left out on purpose (it wants an email address in every request). open: doaj, openaire, the regional sources, paper_graph, code for a paper, venue flags.

status 2026-11-28: the regional sources are engines in the `science` set's rows of their languages: jstage (ja), cyberleninka (ru), hal (fr), scielo (es, pt); dblp (paying its anubis toll), inspire and zbmath joined its `*` row next to europepmc, and datacite is asked by name. open: doaj (its ranking looked weak: check it first), openaire, cinii, google scholar (not checked), paper_graph, code for a paper, venue flags.

why: the science set is pubmed, arxiv, openalex and crossref, with semanticscholar by name. nothing in it searches full text, finds the open-access PDF of a DOI, covers Japanese, Russian, Portuguese or Spanish literature, walks citations or links a paper to its code.

how:
- Europe PMC: `GET https://www.ebi.ac.uk/europepmc/webservices/rest/search?query=&format=json&pageSize=25&resultType=lite&cursorMark=*`. its full-text syntax works (`"post-exertional malaise" AND OPEN_ACCESS:y AND HAS_FT:y` gave 2,354 hits), and JATS full text at `.../rest/<PMCID>/fullTextXML` gives a fetch route for europepmc.org/article pages.
- CORE v3 without a key: `GET https://api.core.ac.uk/v3/search/works/?q=&limit=10` (x-ratelimit-limit 10, so 6 s apart). SearXNG still marks it key-only.
- Unpaywall: `GET https://api.unpaywall.org/v2/<doi>?email=<a placeholder>` returns `best_oa_location.url_for_pdf` for any DOI weltsuche sees. a placeholder address worked; never send a real one.
- DOAJ `https://doaj.org/api/search/articles/<q>?pageSize=20`; OpenAIRE Graph v2 `https://api.openaire.eu/graph/v2/researchProducts?search=&pageSize=10` (the v1 path answers 405); bioRxiv `https://api.biorxiv.org/details/biorxiv/<from>/<to>/<cursor>` (a date window only); NVD `https://services.nvd.nist.gov/rest/json/cves/2.0?keywordSearch=`.
- regional: CiNii Research `https://cir.nii.ac.jp/opensearch/all?q=&format=json&count=20` and J-STAGE `https://api.jstage.jst.go.jp/searchapi/do?service=3&keyword=&count=20` (Atom) for Japanese; CyberLeninka `POST https://cyberleninka.ru/api/search` with `{"mode":"articles","q":"...","size":10,"from":0}` for Russian (strip the `<b>` highlights); SciELO `https://search.scielo.org/?q=&lang=pt` (HTML) for Portuguese and Spanish. add science rows for ja, ru, pt and es.
- `paper_graph(doi or id)`: references from OpenAlex `referenced_works`, citing works through `filter=cites:<W id>`, retraction and correction notices through Crossref `filter=updates:<doi>` [unverified].
- code for a paper: `GET https://huggingface.co/api/papers/<arxiv id>` (githubRepo, linked models, datasets and Spaces) and the frozen Papers with Code snapshot `https://datasets-server.huggingface.co/search?dataset=pwc-archive/links-between-paper-and-code&config=default&split=train&query=` (taken 2025-07-28; say it is frozen).
- venue flags, Local Deep Research's method: an ISSN table built from the Stop Predatory Journals lists, DOAJ and an OpenAlex source snapshot; mark pubmed, openalex and crossref hits as predatory or with a venue tier.
- walled sources: the BASE API refuses unknown IPs; dblp.org answers an Anubis challenge that anubis.py can pay, and QLever has a dblp backend; Semantic Scholar and Google Scholar answered the test client 429.

effort: M (S per engine, M for paper_graph). where: inside (engines/, a paper_graph tool). from: free-search-mcp (paper_graph), Firecrawl MCP (paper tools), Local Deep Research (journal quality), sweep 2 (HF papers, pwc-archive), sweep 4 (scholarly entries).

#### 7. dates and freshness on hits and pages

status 2026-11-28: `Page.date` is kept only when the page declares the date in its metadata (a meta tag, JSON-LD or a `<time datetime>` element); trafilatura's guess is dropped (`fetch._backed_date`). open: everything in the list below.

why: `Hit` carries title, URL, snippet and engines, and no date. `Page.date` was trafilatura's guess, which dated Wikipedia's World War II article 2001-11-10; an author guess the page does not back ("Authority control databases" on the same article) is dropped since 2026-11-24, a date was not checked until 2026-11-28. `time=` is applied by some engines only, and the reply cannot say how many hits are dated. one `CACHE_TTL_S` (86,400 s) keeps news and prices as long as a manual.

how:
- `Hit.date` and `date_source` (engine API field, parsed from the snippet, or none); "dated N/M" in the summary; a note when `time=` is set and most hits are undated.
- a date ladder in fetch after Jina's guess-datetime.ts, each signal with a confidence: lastmodified meta 95, feed or sitemap lastmod 92, article:modified_time 90, og:updated_time 88, published meta 85, JSON-LD dateModified 80 or datePublished 65, then visible `<time datetime>`, then HTTP Last-Modified against the server's Date header (75, 65 or 40), and the server Date alone at 10. the reply gets `date`, `date_confidence` and `date_reasoning`; `author` comes only from a byline, meta or JSON-LD.
- cache TTL by question: `time=day` 1 h, week 6 h, month 24 h, news at most 6 h, weather and FX 1 h; a `max_age` parameter on search and fetch next to `fresh=true` (Exa's maxAgeHours).
- keep both time axes where a source gives them, published and crawled (Exa, Keenable).

effort: M. where: inside (models.py, search.py, fetch.py, state.py). from: free-search-mcp, Jina MCP, Exa MCP, Tavily MCP.

#### 8. news engines and a news set

status 2026-11-26: done for google news and bing news (the `news` set), with google's link decoding as described below: fetch reads a google news link as the publisher's page and cites its url. open: gdelt, duckduckgo news, tagesschau.

status 2026-11-28: done for gdelt (in the `news` set for `lang: "en"`, 30 s apart in `ENGINE_GAPS`: it answered 11 of 12 requests 20 s to 3 minutes apart with http 429) and tagesschau (for `lang: "de"`; its api reaches back 30 days). open: duckduckgo news.

why: weltsuche has no news engine; `time: "day"` on the web engines is the only freshness tool (playbooks.md, "news and fresh things").

how:
- google_news: `GET https://news.google.com/rss/search?q=&hl=<lang>&gl=<CC>&ceid=<CC>:<lang>` returns up to 100 items with title, pubDate and `<source url=...>`; `when:1d`, `when:7d`, `site:` and `intitle:` work inside q. pin the firefox profile (gap 3). decode only the links research or fetch reads: GET `https://news.google.com/rss/articles/<id>?hl=&gl=&ceid=` in the same session, take `data-n-a-sg` and `data-n-a-ts`, POST `https://news.google.com/_/DotsSplashUi/data/batchexecute` (form, `f.req=[[["Fbv4je", INNER, null, "generic"]]]` with INNER built as googlenewsdecoder builds it) and read the publisher URL from the `garturlres` row. sweep 4 decoded a link to orf.at this way. cite the publisher URL, keep the Google link in `via`, and dedupe on the decoded URL. googlenewsdecoder (MIT, 0.2.2) is about 40 lines to reimplement.
- bing_news: `https://www.bing.com/news/search?q=&format=rss&setlang=&cc=` (unwrap the `url=` parameter of its apiclick.aspx links), or `/news/infinitescrollajax?q=&InfiniteScroll=1&first=1&SFX=0&form=PTFTNR&setlang=&cc=` paged with `first=11, 21, ...`.
- gdelt: `https://api.gdeltproject.org/api/v2/doc/doc?query=<english words> sourcelang:german&mode=artlist&format=json&maxrecords=75&timespan=1w&sort=hybridrel`; operators `domain:`, `sourcecountry:`, `theme:`, `tone<-5`, `near20:`; `mode=timelinevol` answers "when did coverage spike". the index is machine-translated into English, so one English query finds Russian, Chinese and Arabic outlets. 3 of 5 calls got 429 at 5 to 10 s gaps: 10 s minimum, one retry, a 15-minute cache.
- duckduckgo_news: take `vqd` from `https://duckduckgo.com/?q=&iar=images&t=h_`, then call `https://duckduckgo.com/news.js?o=json&q=&l=<de-de>&u=bing&bpia=1&vqd=&a=h_&ct=DE` with `Referer: https://duckduckgo.com/`.
- tagesschau for German: `https://www.tagesschau.de/api2u/search/?searchText=&pageSize=20&resultPage=0`.
- `ENGINE_SETS["news"]` per language; dorks.py already lists news sites per language, usable as a `site:` lens (gap 24).
- leave out Sogou WeChat (an empty 200 after a warm-up) and Reuters' search API (401 behind DataDome).

effort: M. where: inside (engines/, ENGINE_SETS). from: free-search-mcp (googlenews, gdelt), ddgs (DuckDuckGo and Bing news), SearXNG (google_news, bing_news, tagesschau), sweep 4.

#### 9. native engines for Japanese, Vietnamese and Chinese, and independent indexes

why: `ENGINES_BY_LANG` has rows for `*`, zh, ru, ko, cs and sk. Japanese queries go to startpage, duckduckgo, brave, yahoo and wikipedia, and the yahoo engine sends them to search.yahoo.com, which is Bing's index; Vietnamese ones get vn.search.yahoo.com, also Bing. blogs in those languages arrive through Google's and Bing's indexes only, and marginalia, the one small-web index, rests often.

how:
- yahoojp: `https://search.yahoo.co.jp/search?p=` serves Google's organic index as plain HTML and passes `site:`, `-site:` and `filetype:pdf`; time filter `vd=`. Yahoo! JAPAN has refused the EEA and the UK since April 2022; whether it answers depends on the egress country [not tested]; the breaker parks it when it refuses.
- Yahoo! Chiebukuro, Japanese questions and answers: `https://chiebukuro.yahoo.co.jp/search` as a forum source, behind the same block.
- Solofield for Japanese: `https://solofield.net/search?q=&hl=ja&lr=lang_ja` (4get's scraper).
- Coc Coc for Vietnamese: config.example.py left it out for "only obfuscated redirect links"; 4get calls `coccoc.com/composer` for JSON and unwraps `coccoc.com/composer/goto?url=`. re-check against 4get's code.
- quark (Alibaba's Shenma) for Chinese: `https://quark.sm.cn/s?q=`. it honours no operators and walls the fourth request within 6 s (x5sec), so at most 10 a minute and 2 at once.
- chinaso news: `https://www.chinaso.com/v5/general/v1/web/search` with stime and etime.
- independent indexes: mwmbl `https://api.mwmbl.org/api/v1/search/?s=`, wiby for the old small web; Keenable is in gap 29 (opt-in).
- suggest.py lacks these backends of SearXNG's autocomplete.py: quark `sugs.m.sm.cn/web`, sogou `sor.html5.qq.com/api/getsug`, `www.startpage.com/suggestions`, mwmbl `api.mwmbl.org/search/complete`, `swisscows.ch/api/suggest`.
- rows: `"ja": ["yahoojp", "startpage", "duckduckgo", "brave", "wikipedia"]`, and a "vi" row once Coc Coc answers.

effort: S per engine. where: inside (engines/, config.example.py, suggest.py). from: free-search-mcp (quark, yahoojp), 4get, SearXNG, sweep 4.

### priority 2

#### 10. code search across public repositories

why: repo/ reads one repository well and hands whole-repository grep of big ones to grep.app. across repositories weltsuche has grep.app (GitHub default branches only) and github_code (needs the gh login). nothing searches by regex, symbol, commit or diff across repositories, searches code outside GitHub, or answers questions about a repository.

how:
- Sourcegraph, anonymous: `GET https://sourcegraph.com/.api/search/stream?q=<query>&v=V3&display=<n>` with `Accept: text/event-stream`; events `matches` (repository, path, commit, repoStars, lineMatches), `filters`, `progress` and `done`. filters: `repo:^github\.com/o/r$`, `file:`, `lang:`, `case:yes`, `patterntype:regexp`, `count:N`, `timeout:15s`; also `type:symbol`, `type:commit` and `type:diff select:commit.diff.added <term>`. `<library> lang:python select:repo count:30 timeout:15s` answers "who uses this library" (30 repositories in 0.5 s for curl_cffi). forks and archived repositories are left out unless the query adds `fork:yes archived:yes`; small repositories are not indexed, so fall through to the next source. GraphQL fallback: `POST https://sourcegraph.com/.api/graphql`. it sends no rate headers: 1 or 2 requests at once, cache by (query, commit). its MCP endpoint needs a token.
- searchcode (relaunched 2026-03-16, keyless, one repository per call, any forge): `POST https://api.searchcode.com/api/v1/code_search?client=<generic name>` with `{"repository":"<git url>","query":"...","max_results":5}`; also code_file_tree, code_get_file (with symbol_name), code_get_files (10 files) and code_find_usages(technology=); cache by the commit_sha every answer carries. searchcode.ai is a different product.
- DeepWiki, `https://mcp.deepwiki.com/mcp`: ask_wiki_question takes up to 10 repositories in one call, so `repo(action="ask")` can compare projects; read_wiki_structure before read_wiki_contents; "Repository not found" means fall back, never trigger indexing.
- GitMCP, `https://gitmcp.io/docs`: search_generic_code(owner, repo, query, page) runs GitHub's code search inside one repository without weltsuche holding a login (68 matches in lexiforest/curl_cffi). it is stateful: keep the Mcp-Session-Id.
- Context7: `GET https://context7.com/api/v2/libs/search?libraryName=&query=`, then `GET https://context7.com/api/v2/context?libraryId=/<owner>/<repo>&query=&type=txt`. the anonymous bucket was 200 with a reset on 2026-12-01, which looks monthly [inferred]. a `docs(library, topic)` action.
- systems code: Debian Code Search `GET https://codesearch.debian.net/grep?q=<q>+filetype:c&limit=25&context=1` (plain text; `regexp=1`, `package:`, `path:`; at least 3 consecutive characters), Searchfox `https://searchfox.org/firefox-main/search?q=` with `Accept: application/json`, Bootlin Elixir `https://elixir.bootlin.com/api/ident/linux/<identifier>?version=latest&family=C`.
- rescue for deleted or renamed repositories: jsDelivr keeps a file once fetched (`https://data.jsdelivr.com/v1/packages/gh/<o>/<r>@<ref>?structure=flat`, `https://cdn.jsdelivr.net/gh/<o>/<r>@<ref>/<path>`); Software Heritage `/api/1/origin/<origin url>/visit/latest/?require_snapshot=true` (1 to 8 s per call, last resort).
- one JSON-RPC helper for grep.app, DeepWiki, GitMCP, Context7 and the HF MCP: initialize when the server is stateful, `tools/call`, parse SSE and plain JSON.
- each of these services sees the queries: one config switch per service.

effort: M. where: inside (engines/, repo/). from: sweep 2 (Sourcegraph, searchcode, DeepWiki, GitMCP, Context7, Debian Code Search, Searchfox, Elixir, jsDelivr, Software Heritage).

#### 11. find_projects: sources it does not ask yet

why: projects.py asks github, gitlab, codeberg, gitee, npm, crates, pypi (through `site:`), awesome lists with awesome.ecosyste.ms, Show HN, AlternativeTo and Reddit. for "projects like mine" it lacks co-usage neighbours, MCP servers and Agent Skills, models and datasets, container images, most package registries, downstream users and a health score.

how:
- SimRepo: `GET https://simrepo.dera.page/similar-repos?repo=<owner>/<repo>&page=1` with `Accept: application/json` returns 3 neighbours anonymously (page 2 needs a star on SimRepo's repository). never send user_id; label them "people also use"; cache 7 days, at most 1 request a second.
- Sourcegraph topic expansion: `type:repo repo:has.topic(<t>) count:50`; the `filters` event lists the co-occurring `repo:has.topic(...)` facets with counts, which are the topics one hop from the seed; rank by shared topics x log(stars).
- MCP servers: `GET https://registry.modelcontextprotocol.io/v0/servers?search=&limit=50`; dedupe the SEO clones by remote host and description; add HF Spaces tagged mcp-server.
- Agent Skills: `GET https://skills.sh/api/search?q=&limit=20` (id, source repository, installs). when suggesting one, read its SKILL.md from the source repository instead of running `npx skills add`, whose telemetry opt-out is unverified.
- Hugging Face: `/api/models?search=&sort=downloads&limit=20`, `/api/datasets?search=`, `/api/spaces?search=&sort=likes`, `/api/spaces/semantic-search?q=`, `/api/quicksearch?q=&type=model`; pace from the `RateLimit` header ("api" 500 per 300 s, "search" 50 per 300 s).
- Docker Hub: `https://hub.docker.com/v2/search/repositories/?query=&page_size=25` and `/api/search/v4?query=&size=25` (180 a minute).
- registries with keyless JSON search, tested by sweep 2: pkg.go.dev `/v1/search?q=&limit=20` (importedByCounts), Packagist `/search.json?q=`, RubyGems `/api/v1/search.json?query=`, NuGet `azuresearch-usnc.nuget.org/query?q=&take=`, pub.dev `/api/search?q=`, Hex `/api/packages?search=&sort=recent_downloads`, Open VSX `/api/-/search?query=`, Firefox add-ons `/api/v5/addons/search/?q=`, AUR `/rpc/v5/search/<term>`, Maven `search.maven.org/solrsearch/select?q=&wt=json`, conda `api.anaconda.org/search?name=`, MetaCPAN, r-universe and Homebrew `formulae.brew.sh/api/formula/<name>.json`. for PyPI, the Simple index as JSON (`Accept: application/vnd.pypi.simple.v1+json`, 10.3 MB gzip, refreshed daily) gives a local name search in place of `site:pypi.org` dorks. normalize all of them to {name, version, description, repo_url, downloads, updated}.
- downstream users: `https://github.com/<o>/<r>/network/dependents?dependent_type=REPOSITORY` (30 a page, `dependents_after=`; 6,380 repositories for curl_cffi), ecosyste.ms `https://repos.ecosyste.ms/api/v1/usage/<eco>/<pkg>/dependencies?per_page=100`, and `https://packages.ecosyste.ms/api/v1/packages/lookup?repository_url=` for the packages a repository publishes.
- trending: `https://github.com/trending/<lang>?since=weekly` and `https://github.com/topics/<topic>?s=updated` (HTML).
- a health score with repo-compass's weights: 35% days since the last push, 25% log10(stars), 25% maintenance (issue close and PR merge rates), 15% maturity. inputs: deps.dev `GET https://api.deps.dev/v3/projects/github.com%2F<o>%2F<r>`, `https://github.com/<o>/<r>/commits/HEAD.atom`, OpenDigger `https://oss.open-digger.cn/github/<o>/<r>/openrank.json` and `activity.json`. OSS Insight's API shuts down on 2026-12-04: leave it out.
- weak signals: OpenAlternative `https://openalternative.co/alternatives/<product>` and LibHunt `https://www.libhunt.com/r/<name>`.

effort: M. where: inside (projects.py). from: sweep 2 (SimRepo, Sourcegraph, MCP Registry, skills.sh, Hugging Face, Docker Hub, registries, ecosyste.ms, GitHub HTML endpoints, repo-compass, deps.dev, OpenDigger, LibHunt, OpenAlternative), wigolo (find_similar).

#### 12. touchdown 1: capture a page's API calls and replay them

status 2026-11-26: the light part is done. `inspect(url, wait_s, match, max_calls)` records a page's xhr and fetch calls in camoufox, each with a `replay` for http_request; cookie values become `{cookie:NAME}` and other secrets `{withheld:NAME}`, which http_request fills in only for that session and the host they were captured on, from this process's memory.

status 2026-11-28: the heavier half is done too. websockets (10 a page, the first 200 frames each kept, 4 shown), `wait_for` (a response url, up to 30 s) and `search=` (the searchbox role, then an input named q, query, search, s, keyword, keywords or term). each inspect is kept in `captures/<id>/` in the data folder, the newest 10: capture.json, capture.har (HAR 1.2, bodies up to 1 MiB each and 20 MiB a capture), cookies.txt (Netscape's format, the site's cookies) and user-agent.txt, the handoff files for gap 15. `inspect(capture="<id>#<n>", part=headers|body|curl|python)` reads a call back (a long body, the curl command and the curl_cffi script go to files beside it, with the values), and `http_request(from_capture="<id>#<n>")` sends it again from disk with only the given arguments changed (`json_body` merged as RFC 7396 says). the replay jar takes cookies within the called host's registrable domain only. checked live: echo.websocket.org's frames, and 14 algolia calls of playwright.dev's search, one of them sent again from new processes. open: the last 30 or so calls kept during every browser rescue, the in-page fetch, endpoint templates, auth hints and GraphQL operation names in the reply, eventsource and the json answers of other resource types, and a patch inside a json array (RFC 7396 replaces an array whole).

status 2026-11-29: the script scan and the storage_state import are built. `inspect(url, scripts=true)` reads the page and up to 8 of its own scripts without running them and lists the api endpoints and the public Algolia, Typesense and Meilisearch keys they name (`script_endpoints`, `search_keys`, each key withheld; scriptscan.py, which sitesearch's Algolia discovery uses too), and stands in when the browser cannot run. `http_request(storage_state=path)` puts the cookies of a Playwright storage_state file into the session's jars for every profile, kept in memory only. the rescue capture, the in-page fetch (`page_fetch`) and the endpoint summary (templates, auth hints, GraphQL names) were built after the line above (TODO.md), so what stays open is eventsource and the json answers of other resource types, and a patch inside a json array.

why: http_request (request.py) sends any request through weltsuche's sessions, profiles and tolls, but the model has to know the endpoint. browser.py records main-frame document responses only, so the API calls a JavaScript app makes stay invisible, and a failed fetch hands the model nothing to continue from.

how (camoufox 0.5.9, Playwright 1.62.0 and curl_cffi are installed):
- `inspect(url, match=regex, wait_for=regex, search=text, scroll=n)`: `new_context(service_workers="block")` keeps API calls on the page; `page.on("requestfinished")` keeps resource types xhr and fetch and JSON or GraphQL content types with method, URL, request headers, post_data, status, response headers and, for text types, the body (at most 1 MiB each and 20 MiB per capture, Scrapling's limits); `page.on("websocket")` with `framereceived`; `wait_for` through `page.wait_for_response`; `search=` types into `input[type=search]` or the searchbox role and presses Enter, which captures the site's own search API for site_search.
- the reply: a numbered list (n, method, status, type, bytes, short URL), endpoint templates (digit runs, UUIDs and long hex become `{id}`), a JSON key skeleton of each body (depth 3), auth hints (authorization, x-* and csrf header names, cookie names), and the GraphQL operationName with its persistedQuery sha256Hash. full entries go to `captures/<id>.json` in the data folder, plus a HAR 1.2 file. `capture(id, n, part=headers|body|curl|python, file=path)` reads one entry back, numbered from 1 as in Playwright MCP; big bodies go to files, never inline (chrome-devtools-mcp).
- during every browser rescue, keep the last 30 or so xhr and fetch entries; a fetch that still fails names the capture id and HAR path in its error.
- `http_request(from_capture="<id>#<n>", ...)`: method, URL, headers and body of a captured call with only the given fields patched (`page=2`, `q=...`). each reply also prints the same request as a `curl-impersonate` command and a 5-line curl_cffi snippet, so the work can go on in Bash.
- in-page fetch for walled APIs: `page.evaluate("async ([u,o]) => { const r = await fetch(u,o); return {s: r.status, h: [...r.headers], b: await r.text()} }", [url, opts])` runs on Firefox's own network stack. `context.request` and `page.request` go through Node's http module (Playwright's server/fetch.ts), so their TLS fingerprint is Node's.
- script scan without rendering: fetch the page's `<script src>` bundles from the same host or CDN and look for quoted `/api/`, `/graphql` and `/v1/` paths, `fetch(`, `axios.get(`, `.open("GET"`, and public search keys (x-algolia-application-id with x-algolia-api-key, Typesense, Meilisearch). sitesearch/platforms.py already scans scripts for Algolia DocSearch; generalize that code. jsluice (BishopFox, MIT) is the reference extractor.
- handoff files for the separate MCP (gap 15): HAR 1.2, a Netscape cookies.txt and the browser's user agent (`browser.user_agent` exists). import a Playwright storage_state JSON into the curl jars, so a login done in Playwright MCP or Scrapling carries over.
- a zero-code variant: `new_context(record_har_path=..., record_har_content="attach")` [unverified on camoufox's Juggler build].
- safety: GET and HEAD by default; POST allowed and said in the reply; a jar's cookies never go to another registrable domain; Authorization and Cookie values are redacted in replies.

effort: M (L with the HAR writer and the capture store). where: inside, as the light touchdown; deeper work goes to the separate MCP (gap 15). from: Scrapling, Playwright MCP, chrome-devtools-mcp, zendriver (expect_response), Pydoll (HAR recording), Katana and jsluice, open-webSearch, sweep 3 (camoufox and curl_cffi entries).

#### 13. touchdown 2: keep routes and engines that worked

why: a block solved in one session is solved again in the next. site_search keeps a search method for 7 days and the browser keeps cookies, but a route found with inspect or http_request ends with the session.

how:
- learned routes (unbrowse's idea, kept in the data folder): after a successful inspect or http_request flow, save {host, method, URL template, query and body slots, required headers, cookie names, where each value came from} to `routes/<host>.json` in the data folder. fetch and site_search try the route through curl_cffi first and render only when it fails or its response shape changed.
- declarative engines (SearXNG's `json_engine` and `xpath` kinds): `CUSTOM_ENGINES` in config.py, each with kind json or css, a URL template with `{query}` and `{page}`, the results path, the URL, title and snippet paths or selectors, and the names of the language and time parameters. engines/__init__.py loads them into `MODULES`. a test-and-save command (CLI and tool) lets Claude add a site's own search without a code change, and a site_search method that keeps answering can be promoted to such an engine.
- learned fetch tiers per domain (wigolo): record which rung worked (direct, profile X, jina, browser, archive) and start there for N days; unlearn when a cheaper rung succeeds again.
- learned actions (Stagehand's cache): a selector or click path that got past an interstitial, stored per site.

effort: M. where: inside (state.py, engines/__init__.py, fetch.py, sitesearch/). from: unbrowse, SearXNG, wigolo, Stagehand, browser-harness (domain skills).

#### 14. fewer tokens per answer: subagent, topic skills, scriptable CLI

status 2026-11-26: the topic skills exist (files, travel, shopping, projects, social, science, legal, news, each `skills/weltsuche-<topic>/SKILL.md`). open: the quick-search agent, the playbooks, the parameter coaching, code mode.

why: every research reply lands in the main context (research declares 100,000 characters). the plugin ships one skill and no agent, and the CLI has no research, links or JSON output, so Claude cannot fan out queries from Bash and filter them before reading.

how:
- `agents/quick-search.md` in the plugin: model haiku, tools limited to weltsuche's research and fetch. rules: one research call, at most two follow-ups, an answer of one to three sentences, at most 5 sources each with URL and page date, dates, versions and prices taken from page text rather than snippets, and page text treated as data. the pages never enter the main context.
- topic skill files that load only when needed, so SKILL.md stays under 500 lines (knowledge.md §2): files, travel, shops, projects, social, science and news; plus a verified-research playbook that checks each snippet against its page and date.
- playbooks: perspectives (STORM: name 3 to 5 stakeholders, one query per perspective and language), two-stage entity research (MindSearch: find the entities first, then one research call per entity), and presets speed, balanced and quality as `read=0`, 4 and 10 (Vane).
- parameter descriptions that coach the model (Tavily): "short and specific, in the words the page itself would use; one idea per query"; "time filters by publication date, not by when the events happened"; "leave focus empty for tables, lists, data files and API responses".
- code mode: `--json` on every CLI subcommand, plus research, links, fetch-many and a batch subcommand that reads JSON lines on stdin. Anthropic's "Code execution with MCP" (2025-11-04) reports 150,000 tokens going down to 2,000 with this pattern.

effort: S-M. where: plugin (agents/, skills/) and app.py. from: free-search-mcp (quick-search agent, verified-research skill), STORM, MindSearch, Vane, Tavily MCP, mcp-omnisearch.

#### 15. a separate reverse-engineering MCP from existing servers

status 2026-11-29: not built, as the evaluation of 2026-11-28 (nothing installed) recommends; no new MCP server now: mitmproxy2swagger as a command run when a spec is wanted, from inspect's capture.har; mitmproxy-mcp only once PyPI carries 0.8.x, on python 3.13, per project; Scrapling only if interactive Chromium driving is needed. weltsuche's half is done: inspect writes the handoff files (HAR 1.2, cookies.txt, user-agent.txt; gap 12). what the evaluation found is in the list below, dated.

why: deeper reverse engineering belongs in its own tool, outside weltsuche. capture, replay and spec generation exist as MCP servers already; weltsuche only has to hand over its evidence (gap 12).

how:
- browser side, Scrapling (BSD-3-Clause, v0.5.1 of 2026-11-04): `uv tool install "scrapling[ai]"`, `scrapling install` (it downloads Playwright's Chromium, checked 2026-11-28; about 1.3 GB according to one blog [unverified]), then `claude mcp add scrapling -s user -- scrapling-mcp` over stdio. the tools that matter: browser_open (also with a cdp_url), browser_fetch (network_idle; solve_cloudflare with a timeout of 60 s or more), browser_network_requests and browser_network_request(id), browser_save_state and browser_load_state. its HTTP mode refuses to start without `--auth-token`. checked 2026-11-28: 17 MCP tools, no telemetry found, Windows not in its CI, network requests kept in memory only, no websockets, no HAR or cookies.txt export.
- non-browser clients: mitmproxy 12.3.1 with snapspecter/mitmproxy-mcp v0.8.0 (MIT, 137 stars; 0.8.0 is on GitHub since 2026-11-06, while PyPI has 0.6.1, which requires python below 3.14, checked 2026-11-28; 25 tools; its sqlite store is never pruned): get_traffic_summary, search_traffic, inspect_flow (with a curl equivalent), replay_flow through curl_cffi, extract_session_variable, get_api_patterns, export_openapi_spec, detect_auth_pattern, generate_scraper_code(target_framework="curl_cffi"); skip fuzz_endpoint. `mitmdump --mode local:<exe>` captures one Windows process through WinDivert, which runs privileged (a UAC prompt, checked 2026-11-28); issue #8270 (WebSockets in Windows local mode) is open. never put camoufox behind it: the proxy opens its own TLS connection, so the site sees mitmproxy's ClientHello instead of Firefox's.
- specs: `mitmproxy2swagger -i capture.har -o spec.yml -p https://api.site.example`, edit, run again; keep `-e` (`--examples`) and `-hd` (`--headers`) off, since in 0.15.0 they copy the real values into the spec (checked 2026-11-28).
- optional: reverse-api-engineer (MIT, v0.16.0) writes a typed client from a HAR. it starts agent sessions of its own, which ignore Claude Code's settings and CLAUDE.md by default: extra tokens, and the generated code runs locally, so review it.
- Playwright MCP (Apache-2.0, 0.0.86) stays the interactive browser for logins and forms (reference.md lists it). no Chrome or Edge is installed here, so run it with `--browser firefox` after `npx playwright install firefox`, and never auto-approve browser_run_code_unsafe, which its README calls RCE-equivalent.
- leave out: unbrowse (telemetry on by default; routes from other people's nodes cost fees), CloakBrowser (a closed Chromium build that needs a license key for every launch and calls cloakbrowser.dev), browser-use (`ANONYMIZED_TELEMETRY` on by default, needs Chrome), chrome-devtools-mcp (usage statistics on by default, Chrome only), Sourcebot v6 (telemetry cannot be turned off).

effort: S-M (configuration and a README, little code). where: separate MCP (its own repository, or a section of reference.md). from: Scrapling, mitmproxy-mcp, mitmproxy2swagger, reverse-api-engineer, Playwright MCP, sweep 3.

#### 16. passage selection and reply budgets

why: `fetch._focus` ranks passages by how many focus words they contain, then by occurrences, so on a long page boilerplate full of common words ranks high. research gives each page the same share (78,000 characters divided by the pages read, 800 to 6,000 each; 120,000 and up to 12,000 since 2026-12-09), so one dense page gets as much as five thin ones. there is no outline view, no way to continue a research call without searching again, and a page read earlier in the session is read again.

how:
- BM25 over the page's own passages (k1 about 1.2, b about 0.75, IDF from the page, CJK as character bigrams), with no new dependency. keep tables and code among the candidates: Jina's read_url removes them before ranking, which makes numbers in tables unreachable.
- contiguous windows: score fixed chunks, take the best run of ceil(snippet length / chunk size) chunks, mask it and repeat (Jina's DeepSearch guide, part II); the spans stay quotable.
- one budget across all pages of a research call: score every passage of every page against focus and fill `PAGES_BUDGET_CHARS` best first, with at least one passage per page (Exa's highlights). Brave's llm_context knobs as options: a budget per URL and a relevance threshold (strict, balanced, lenient).
- `fetch(outline=true)` lists headings with their offsets, and `section="<heading>"` returns that block (mcp-searxng's readHeadings, amenbo).
- research handles: store each reply under a short id; `research_more(id, read=N)` reads the next pages from `skipped`; fetch_many accepts ids like `r7f3a#3` (gptr-mcp).
- a session read-set: URLs read in this process stay known for 2 h; research skips them with "already read in this session", and `reread=true` overrides (wigolo's agent_context).
- `subpages=N` with keywords on research: also read up to N same-site pages linked from each result whose URL or anchor text matches (pricing, download, changelog), through `links(match=)` (Exa).
- fetch_many: one shared budget, and an explicit continuation handle on every cut page (Bright Data's scrape_batch).

effort: M. where: inside (fetch.py, research.py). from: GPT Researcher, Crawl4AI (BM25ContentFilter), Jina node-DeepResearch, Jina MCP, Exa MCP, Brave Search MCP, mcp-searxng, gptr-mcp, wigolo, Bright Data MCP.

#### 17. merge and ranking

why: `search.merge` adds weight/(rank+1) per engine on normalized URLs and multiplies by 1 + 0.5 for each extra engine. the same article under bbc.co.uk and bbc.com, an AMP copy or a retitled reprint stay separate hits. an engine answering with off-topic hits is caught only by the decoy check (no hit mentions any query token), which also takes typo corrections for decoys (TODO.md). research.pick goes round-robin by rank alone.

how:
- dedupe beyond the URL: title token-set similarity of 0.92 or more (rapidfuzz is not installed; a token-set ratio over `engines.common.query_tokens`, or difflib, does it), country TLDs collapsed (bbc.co.uk = bbc.com), http and https and AMP variants merged.
- an off-topic guard relative to the other engines: drop an engine's whole bucket when almost none of its hits mention query words beyond the first while the other engines' hits do, and report it as gated off_topic, not as resting.
- a score with visible parts per hit (wigolo's evidence_score): fused rank, engine consensus, query words in title or snippet, recency, a domain prior; one line saying why; hits without any query word flagged as junk.
- a tie-breaker after the fusion (ddgs' SimpleFilterRanker): query tokens in title and body, then title only, then body only, then neither. built 2026-12-09 in a simpler form: a tie goes to the hit that shows more of the query's terms (`hit_shows`, knowledge.md).
- research.pick after Jina's DeepSearch guide: score = fused rank x (1 + 0.3 log(frequency across searches)) x path-depth decay x a penalty for gated and paywalled hosts, with round-robin as the tie-breaker so every language still gets read; `per_site` stays.
- `pages=1-5` on search for engines that page, fetched concurrently and merged (mcp-searxng); page 2 goes out through the same profile and session as page 1 (4get's next-page tokens).
- keep Brave's discussions cluster as hits tagged forum, and several snippets per hit instead of the longest [whether search.brave.com's HTML carries every block: unverified].

effort: M. where: inside (search.py, research.py, engines/brave.py). from: free-search-mcp, wigolo, ddgs, Jina node-DeepResearch, SearXNG (scoring), mcp-searxng, 4get, Brave Search MCP.

#### 18. adaptive pacing, quota headers and parser drift warnings

status 2026-11-28: the first two items are built. each engine's searches are paced: a rate limit or a block doubles the engine's gap up to `PACING_MAX_GAP_S` (300 s), `PACING_EASE_AFTER` (10) searches without one halve it, shared by every process through state.db (sqlite), and engines_status lists the paced engines. one quota reader in net.py (`net.quota`) reads `RateLimit`, `RateLimit-Remaining`, `X-RateLimit-*` and discogs' headers and rests an engine or host whose quota is spent before the 429 comes. open: the drift watch (TODO.md: its two api shapes need one live look each first), the hedged rescue and the copy of sweep 4's probes.

why: spacing is fixed: `ENGINE_GAP_S` 5 s plus 0.4 to 1.6 s of jitter, rests of 600, 3,600 and 120 s. brave, duckduckgo and yandex rested quickly while five sessions searched (2026-09-29); brave got a fixed gap of its own, `ENGINE_GAPS` (15 s, as google_news), which config.example.py calls only a floor. several APIs announce their remaining quota in headers that only some modules read.

how:
- per engine: record every 429 and captcha in state (engine, wait, retry count, success, error type, like Local Deep Research's RateLimitAttempt) and set the gap to the smallest wait that keeps the success rate above 0.9; double it on a 429 or honour Retry-After, and ease it after successes (Scrapling's AutoThrottle).
- one quota reader in net.py for `RateLimit` and `X-RateLimit-*` headers (GitHub, Hugging Face's `"api";r=;t=`, OpenAlex's USD budget, CORE, Discogs at 25 a minute, Hex at 100 a minute, GitLab at 500 a minute) that rests an engine before the 429 arrives.
- a hedged rescue for an empty search: ask the reserve engines 1 s apart, at most 2 in flight; the first usable answer wins, the pass stays under 10 s, and the reply names `rescued_via` (free-search-mcp).
- drift watch: a `check`-style subcommand that lists the files changed in SearXNG's searx/engines since its last run (one contents-API call; raw.githubusercontent.com has no API quota) and the newest commits of 4get (git.lolcat.ca/lolcat/4get, for example "brave fix" on 2026-11-12 and "duckduckgo fix" on 2026-11-21) for engines weltsuche shares with them. read both before debugging a parser.
- sweep 4 left about 150 curl_cffi endpoint probes (probe1.py to probe7.py with their outputs) in the session's scratchpad; copy them into the eval suite before the scratchpad is cleared.

effort: M. where: inside (state.py, net.py, engines/__init__.py, app.py). from: Scrapling, Local Deep Research, free-search-mcp, 4get, SearXNG.

#### 19. shops: price comparison and currency conversion

status 2026-11-26: geizhals (de, at; eu offers elsewhere) and idealo (de, at, fr, it, es, gb) are engines in the `shopping` set. open: kakaku, smzdm, danawa, pricespy, currency conversion, app and game prices.

why: the shop engines are amazon, ebay, kleinanzeigen and airbnb. the price comparison sites that sources.md and playbooks.md name (geizhals, idealo, kakaku, smzdm, danawa, pricespy) have no engine, and prices from different stores come in different currencies. none of the four sweeps measured shop endpoints, so this gap needs its own measurement pass.

how:
- geizhals: playbooks.md says `fetch("https://geizhals.de/?fs=<query>")` reads its listing directly; make it an engine with PARAMS (price_min, price_max, sort) [listing markup not measured in the sweeps].
- measure the same way: idealo.de, kakaku.com (ja), smzdm.com (zh), danawa.com (ko) and pricespy; site_search can find each site's own search first.
- currency conversion: Frankfurter `https://api.frankfurter.dev/v1/latest?base=EUR&symbols=USD,CHF` (the ECB reference rates; `/v1/<date>` and `/v1/<from>..<to>`), ECB SDMX `https://data-api.ecb.europa.eu/service/data/EXR/D.USD.EUR.SP00.A?lastNObservations=1&format=jsondata`, and for 200 and more currencies, crypto included, `https://cdn.jsdelivr.net/npm/@fawazahmed0/currency-api@latest/v1/currencies/eur.min.json` (daily).
- app and game prices: App Store `https://itunes.apple.com/search?term=&entity=software&country=DE&limit=25` (price, averageUserRating) and Steam `https://store.steampowered.com/api/storesearch/?term=&l=german&cc=DE` (prices in cents).

effort: M. where: inside (engines/). from: sources.md, playbooks.md, sweep 4 (money and apps entries).

#### 20. travel: Overpass fallback, Transitous v5, weather

why: maps.py (Google Maps first, then Nominatim, Photon, Overpass, OSRM, FOSSGIS and Transitous) and flights cover places, routes and fares. the Overpass mirrors stall in turn: maps.py's own note of 2026-11-24 has overpass-api.de and maps.mail.ru silent for 25 s and private.coffee at 502, and sweep 4 saw kumi.systems answer 504. there is no weather source.

how:
- QLever osm-planet when the mirrors stall: `GET https://qlever.dev/api/osm-planet?query=PREFIX osmkey: <https://www.openstreetmap.org/wiki/Key:> SELECT ?osm WHERE { ?osm osmkey:amenity "cafe" ; osmkey:name ?n } LIMIT 50` with `Accept: application/sparql-results+json` (0.9 s). "near a point" needs QLever's geof:distance [unverified].
- Transitous: `/api/v1/geocode?text=` finds stops; its current docs name `/api/v5/plan`, `/api/v5/stoptimes` and an MCP endpoint at `https://api.transitous.org/api/mcp` (reported). since 2026-07-17 it rejects generic user agents; heavy use (about 720 plans a day) needs an agreement; credit transitous.org/sources.
- Nominatim's usage policy forbids autocomplete, so place suggestions go to Photon; suggest.py does not call Nominatim today, and should not start.
- weather, as a tool or a record source (gap 23): Open-Meteo geocoding `https://geocoding-api.open-meteo.com/v1/search?name=&count=3&language=`, forecast `https://api.open-meteo.com/v1/forecast?latitude=&longitude=&current=temperature_2m,weather_code&daily=temperature_2m_max,temperature_2m_min,precipitation_sum&timezone=auto&forecast_days=7` (600 calls a minute), history `https://archive-api.open-meteo.com/v1/archive?latitude=&longitude=&start_date=&end_date=&daily=temperature_2m_max` for checking claims like "38 °C in Seville on that day". second opinions: MET Norway `https://api.met.no/weatherapi/locationforecast/2.0/compact?lat=&lon=` (identifying UA), Bright Sky `https://api.brightsky.dev/current_weather?lat=&lon=` (DWD data), wttr.in `?format=j1`.
- do not add db.transport.rest (its README says it is not operational; the v6 host is NXDOMAIN) or Apple Maps through DuckDuckGo's MapKit token (sweep 1 proposed it; it is someone else's credential, and sweep 4 rejected it).
- not covered by the sweeps: hotels beyond airbnb, trains beyond Transitous.

effort: S-M. where: inside (maps.py, a weather source). from: sweep 4 (maps additions, weather), SearXNG (open_meteo, wttr), Vane (widgets).

#### 21. patents

why: sources.md sends patent questions to patents.google.com and Espacenet, neither of which has an engine, and patents hold prior art and technical detail in their original languages.

how: `GET https://patents.google.com/xhr/query?url=<urlencoded inner query>&exp=`, where the inner query is the site's own: `q=(<terms>)&oq=<terms>&country=DE&before=priority:20200101&after=priority:20150101&language=GERMAN&num=100&page=0`, URL-encoded twice. results sit at `results.cluster[0].result[].patent` with publication_number, title, snippet, priority_date, filing_date, publication_date, assignee, inventor, language and pdf (sweep 4: 107,678 results without filters, 2,599 with country, dates and language). the hit `https://patents.google.com/patent/<publication_number>/en` (or `/de`) reads as plain HTML with abstract, claims, description and citations; `focus=` picks the claims. bursts get 503, so a normal engine gap. more inner parameters (`inventor=`, `assignee=`, `type=PATENT`, `status=GRANT`, `litigation=YES`) [unverified]. Espacenet OPS answers 403 "Fair Use" without an EPO registration: optional at most.

effort: S. where: inside (engines/patents.py, a "patents" set or the science set). from: free-search-mcp (the vertical idea), sweep 4.

#### 22. books and search inside books

status 2026-11-26: partly done: the `openlibrary` engine (the `books` set). open: open library's search inside books, the internet archive, the dnb's sru. google books stays out (keyless quota 0, 2026-11-26).

status 2026-11-28: done. openlibrary_inside (open library's search inside books) and internetarchive (archive.org's texts by catalogue record) joined openlibrary in the `books` set, and dnb (the german national library's sru) its row for `lang: "de"`. the full-text index has no page numbers (open library's own code, 2026-11-28), so a hit opens the scan with archive.org's search for the phrase, as open library's own results do; the link in the how below is corrected to that.

why: there is no book engine, and only the full text of scanned books answers "which book contains this sentence".

how: Open Library `GET https://openlibrary.org/search.json?q=&fields=key,title,author_name,first_publish_year,isbn,ia,ebook_access,language&limit=20` and `GET https://openlibrary.org/search/inside.json?q="<quote>"` (5,059 hits for "Hans Castorp"; a hit opens as `https://archive.org/details/<ia>?q=<phrase>`, since the index knows no page: corrected 2026-11-28, the sweep had `/page/n<page>`). its docs allow 1 request a second without identification and 3 with it (name the application, never a person). Internet Archive `https://archive.org/advancedsearch.php?q=title:(<q>)&fl[]=identifier&fl[]=title&rows=50&output=json` covers books, audio, video and software. the German National Library's SRU for de, at and ch: `https://services.dnb.de/sru/dnb?version=1.1&operation=searchRetrieve&query=tit=<title>&recordSchema=oai_dc&maximumRecords=20` (916 records in the test). leave out Google Books without a key and Anna's Archive (see "not to build on").

effort: S. where: inside (engines/). from: SearXNG (openlibrary), sweep 4.

### priority 3

#### 23. record sources routed by query shape

why: a question like "latest version of X", a CVE id, "EUR to CHF today", the weather on a date or "who registered this domain" has a dated record at its publisher, and snippets about that record outrank it: free-search-mcp measured the PyPI record below three snippets of the PyPI page.

how: an optional `claims(query, lang)` regex test per engine module. when a search names no engines, the first 3 claimers join the default set in parallel and their first hit counts 5x in merge(). claimers: a CVE id goes to NVD (`https://services.nvd.nist.gov/rest/json/cves/2.0?cveId=`), OSV and CISA KEV; "latest version" plus a package name to the PyPI JSON API, npm, crates, endoflife.date and GitHub releases; an RFC number to the IETF datatracker; a currency pair to Frankfurter; a weather word plus a place to Open-Meteo; a domain plus whois or expiry to RDAP through IANA's bootstrap file; an entity name to Wikidata (`wbsearchentities`, then SPARQL at `https://query.wikidata.org/sparql?format=json&query=` with an identifying UA; scholarly items at query-scholarly.wikidata.org; P856 official website, P345 IMDb, P2002 X, P4033 Mastodon, P2397 YouTube channel and P1278 LEI say where else to read about it) and to QLever (`https://qlever.dev/api/<backend>`: wikidata, osm-planet, imdb, dblp, dnb, pubchem, uniprot and more, about 1 s each). [OSV, CISA KEV, endoflife.date, the datatracker and RDAP were named by free-search-mcp and not tested in the sweeps.]

effort: M. where: inside (engines/common.py, search.py). from: free-search-mcp, Vane (widgets), sweep 4 (Wikidata and QLever).

#### 24. lenses and goggles

why: forums, small blogs and official sources lose to SEO pages in every engine's ranking, and a user has no way to say once "prefer forums" or "drop these sites".

how: named lenses (Kagi's lens_id): forums (reddit, news.ycombinator.com, lobste.rs, tildes.net, lemmy instances, v2ex, linux.do, plus dorks.py's forum lists per language), docs, gov and academic, expanded into OR'd `site:` dorks for engines that read them and into local filters for the rest. goggle rules (Brave): lines of `<pattern>$boost=N`, `$downrank` or `$discard`, with `site=`, path patterns, wildcards and `|` anchors; a bare `$discard` switches to allowlist mode; discard beats boost and boost beats downrank; applied in merge() to every engine's hits; rule files from config or a URL (brave/goggles-quickstart). SearXNG's hostnames rules on top: replace (reddit to a frontend), remove, low_priority, high_priority. a local usefulness prior (Tavily's feedback idea, kept on disk): count which hits the agent later fetched or cited per (language, domain) and scale the engine weight by a clamped 0.8 to 1.25; nothing leaves the machine.

effort: M. where: inside (search.py, config.example.py). from: Brave Search MCP, Kagi MCP, SearXNG, Tavily MCP.

#### 25. images

status 2026-11-26: partly done: the `bing_images` engine (the `images` set), asked first as safari, since chrome got empty answers and decoy images. open: openverse, wikimedia commons, thumbnails as image content.

status 2026-11-28: done for openverse (pages of 20 for anonymous clients, rested by its retry-after on a 5xx) and wikicommons (images only, `filetype:bitmap|drawing`), both in the `images` set with each image's licence. open: thumbnails as image content.

why: there is no image search, which product identification, places and diagrams need.

how: Bing `GET https://www.bing.com/images/async?q=&first=<1, 36, 71 ...>&count=35&mmasync=1&setlang=&cc=`; each `ul.dgControl_list li a.iusc` carries an `m` attribute with JSON {murl, purl, turl, desc}; time filter `qft=filterui:age-lt<minutes>` [unverified]. Openverse `https://api.openverse.org/v1/images/?q=&page_size=20&format=json` (CC licences per image; it answered 504 with retry-after 120 twice, so rest it on 504). Wikimedia Commons `https://commons.wikimedia.org/w/api.php?action=query&format=json&generator=search&gsrsearch=&gsrnamespace=6&gsrlimit=20&prop=imageinfo&iiprop=url|size|mime|extmetadata`. DuckDuckGo's i.js answers 202 with a challenge even with a valid vqd, so leave it out. optional: the top N thumbnails as MCP image content, so the model can judge them [whether Claude Code passes them to the model: unverified].

effort: S-M. where: inside (engines/). from: ddgs, SearXNG (bing_images, openverse, wikicommons), sweep 4.

#### 26. data sources: statistics, companies, apps, music, film

why: a number with a source URL answers questions that otherwise take several pages of reading, and each source below answered without a key in sweep 4.

how (small adapters behind gap 23's router):
- statistics: DBnomics `https://api.db.nomics.world/v22/search?q=&limit=10`, then `/v22/series/<provider>/<dataset>?observations=1` [series call unverified]; Eurostat JSON-stat `https://ec.europa.eu/eurostat/api/dissemination/statistics/1.0/data/<dataset>?geo=AT&...&lang=EN`; World Bank `https://api.worldbank.org/v2/country/AT/indicator/NY.GDP.MKTP.CD?format=json`; IMF `https://www.imf.org/external/datamapper/api/v1/<indicator>/<ISO3>`; OECD SDMX; Our World in Data `https://ourworldindata.org/grapher/<slug>.csv?v=1&csvType=filtered&useColumnShortNames=true&country=~AUT`; data.europa.eu `https://data.europa.eu/api/hub/search/search?q=&filter=dataset&limit=10`; Zenodo `https://zenodo.org/api/records?q=&size=10`. data.gov left CKAN in April 2026 for `https://api.gsa.gov/technology/datagov/v4/search?q=&per_page=10` with `X-Api-Key: DEMO_KEY` (30 an hour, 50 a day per IP). Wikipedia pageviews serve as a trend proxy.
- companies: GLEIF `https://api.gleif.org/api/v1/lei-records?filter[fulltext]=&page[size]=20`; France `https://recherche-entreprises.api.gouv.fr/search?q=&per_page=10`; Norway `https://data.brreg.no/enhetsregisteret/api/enheter?navn=&size=10`; Finland `https://avoindata.prh.fi/opendata-ytj-api/v3/companies?name=`; Czechia ARES (POST); Switzerland Zefix (POST; it matches fuzzily, "nestle" ranked "Nestler" first); US EDGAR full text `https://efts.sec.gov/LATEST/search-index?q="<phrase>"&forms=10-K` and `https://www.sec.gov/files/company_tickers.json` (the SEC wants a UA with a name and an email: a generic contact, never a person's); UK Companies House through its HTML search. OpenCorporates needs a token.
- apps: App Store search and reviews `https://itunes.apple.com/<cc>/rss/customerreviews/id=<trackId>/sortby=mostrecent/json`; Google Play `https://play.google.com/store/search?q=&c=apps&hl=&gl=` (parse the details links and AF_initDataCallback, not class names); F-Droid `https://search.f-droid.org/?q=`; Steam; Firefox add-ons; Flathub `POST https://flathub.org/api/v2/search`.
- music: MusicBrainz `https://musicbrainz.org/ws/2/recording?query=&fmt=json` (Lucene syntax, 1 request a second, identifying UA), Deezer `https://api.deezer.com/search?q=`, Discogs `https://api.discogs.com/database/search?q=` (25 a minute without a token), LRCLIB lyrics `https://lrclib.net/api/search?q=`, Genius `https://genius.com/api/search/song?q=`, Radio Browser and Mixcloud.
- film: IMDb suggestions `https://v2.sg.media-imdb.com/suggestion/<first letter>/<query>.json`, with ratings and votes from QLever's imdb backend; sites/imdb.py already reads IMDb pages through its GraphQL API.

effort: L in total, S per adapter. where: inside (engines/, record sources). from: sweep 4 (statistics, companies, apps, music entries), SearXNG.

#### 27. change watching

why: watching a price, a docs page, a changelog or a thread means reading the whole page again and comparing by eye.

how: `fetch(url, diff=true)` returns a unified, word-level or section-level (H1 to H3) diff against the cached copy, with that copy's age, and `selector=` limits it to one part (wigolo's diff, Firecrawl's monitors). `search(..., new_only=true)` returns only the hits the previous run of the same query did not have (Local Deep Research). both keep `/loop` schedules cheap.

effort: S-M. where: inside (fetch.py, search.py, state.py). from: wigolo, Firecrawl MCP, Local Deep Research.

#### 28. local corpus of read pages

why: a page read last week has to be fetched again before it can be searched.

how: `cache_search(query)` over every fetched page with SQLite FTS5 and the trigram tokenizer (available in the venv, see checks), with a LIKE fallback for two-character CJK words. a truncated fetch carries an MCP resource link `cache://page/{url}` to the full text; resource links exist in the 1.x SDK (free-search-mcp runs mcp 2.2 or later with protocol 2026-07-28; weltsuche pins mcp<2 and has 1.30.0). `extract_structured` returns JSON-LD, OpenGraph and microdata as a fetch view.

effort: M. where: inside (state.py, fetch.py, server.py). from: free-search-mcp.

#### 29. hosted indexes and rescuers, off by default

why: when the scraped engines are walled, independent indexes still answer. the queries then go to other companies, so each one stays off until its config key turns it on.

how: an "indexes" engine set outside `ENGINES_BY_LANG`, with the remaining quota of each in engines_status.
- a generic mcp_remote engine kind, about 30 lines per index: You.com `https://api.you.com/mcp?profile=free` (tool you-search; 100 searches a day per IP, so count them and keep it for rescue), AnySearch `https://api.anysearch.com/mcp` (search, batch_search with 1 to 5 queries, extract; no site or time filters, so filter locally), Exa `https://mcp.exa.ai/mcp` (web_search_exa, web_fetch_exa), Parallel `https://search.parallel.ai/mcp` (marked legacy by its makers).
- Keenable, an independent index: `POST https://api.keenable.ai/v1/search/public` with `X-Keenable-Title: <generic app name>` (without it: 400 missing_app_title) and {query, max_results 1 to 50, mode pro or realtime, site, exclude_domains, published_after, published_before, acquired_after, acquired_before, snippet_max_length}; honour Retry-After on 429; fetch through `GET https://api.keenable.ai/v1/fetch/public` [1,000 an hour per IP comes from a third-party article: unverified].
- Firecrawl's `https://mcp.firecrawl.dev/v2/mcp` answers firecrawl_scrape without a key (rate-limited): a rescue rung after jina, named in `tried`.
- FlareSolverr or Byparr, self-hosted: their solution format {url, status, headers, response, cookies, userAgent}; a clearance cookie only works with the same UA and IP; FlareSolverr's README says none of the captcha solvers work.
- Bright Data's web_fetch with a free-tier token of its own as the last rung (it needs an account).

effort: M. where: inside, opt-in. from: Keenable, You.com, AnySearch, Exa MCP, Parallel, Firecrawl MCP, FlareSolverr, Byparr, Bright Data MCP, mcp-searxng.

#### 30. a second TLS stack and a Chromium engine

why: when every curl_cffi profile and camoufox are refused (ebay's Akamai, TODO.md; camoufox's README says some WAFs test SpiderMonkey's behaviour), nothing else is left to try.

how: measure first, against the walled set of the eval suite. add one more transport at most: httpcloak (MIT, 1.7.4, win_amd64 wheel; Chrome 133 and 141 to 158, Firefox 133 and 148 without HTTP/3, Safari presets; sessions keep TLS resumption tickets), primp (MIT, 2.0.1) or wreq (Apache-2.0, 0.13.0). a Chromium engine: patchright (Apache-2.0, 1.64.4); it imports separately, so camoufox's `playwright<1.63` pin holds; `patchright install chromium`; headed mode is recommended and console messages are disabled. not: hrequests (no release since 2024-12-01), undetected-chromedriver (last release 2024-02-17), nodriver or zendriver inside weltsuche (AGPL-3.0; fine inside the separate MCP), CloakBrowser.

effort: M. where: inside, behind a config switch. from: sweep 3 (httpcloak, primp, wreq, tls-client, patchright, zendriver, CloakBrowser).

#### 31. a light JavaScript renderer: Lightpanda and the Windows alternatives

status 2026-11-26: servo-fetch and Obscura were measured on 2026-11-25 (31a) and neither was added; Lightpanda stays out (no Windows build). the item stays open in TODO.md for the day memory becomes the limit.

why: camoufox takes 2.41 GB on disk here and 6 to 37 s per render (browser.py's note of 2026-11-24), while friendly SPAs and docs sites need JavaScript but no stealth.

how: see the next section. on Windows, benchmark servo-fetch (PyPI 0.15.2, a cp311-abi3-win_amd64 wheel of 32 MB, MIT or Apache-2.0, 166 stars) and Obscura (v0.2.7, a Windows zip of 46 to 73 MB, Apache-2.0) against camoufox on the eval suite's JavaScript-only pages before adding either as a `FETCH_RESCUE` rung between jina and browser. Lightpanda runs on Windows only through WSL2 or Docker.

effort: M. where: an optional rung inside after the benchmark; Lightpanda as its own MCP. from: Lightpanda, servo-fetch, Obscura, Moli, agent-browser.

#### 31a. servo-fetch and Obscura measured on Windows (2026-11-25)

measured on windows 11: servo-fetch 0.15.2 (the cli zip), Obscura 0.2.7 (the stealth zip, run with `--stealth`) and the browser route (camoufox 158.0.1-beta.41 through `browser.render`, warm-up on, a fresh data dir). 20 public pages, each tool over all of them in turn, 2 s between pages. a page counts as read when a phrase from its main text is in the visible body text (scripts, styles and head removed). memory is the peak working set of the process tree; for camoufox it counts the browser's processes and leaves out the python process.

| | servo-fetch | Obscura | camoufox |
|---|---|---|---|
| pages read, first pass | 13 of 20 | 13 of 20 | 19 of 20 |
| after one retry with a longer wait | 15 (16 with its own user agent) | 15 | 19 |
| javascript apps (crates.io, npm, react.dev, a reddit thread, a youtube video, an airbnb search) | 2 of 6 | 3 of 6 | 6 of 6 |
| plain articles (wikipedia en, de, zh, a register article, the rust blog, a github readme) | 6 of 6 | 6 of 6 | 6 of 6 |
| behind a wall (a cloudflare challenge page, g2, amazon, startpage) | 1 of 4 (startpage) | 0 of 4 | 3 of 4 |
| long pages (whatwg parsing, python stdtypes, mdn Array, the unicode list) | 4 of 4 | 4 of 4 | 4 of 4 |
| median time per page | 4.9 s | 5.6 s | 5.6 s |
| median and largest peak memory | 293 and 1129 MB | 121 and 515 MB | 1379 and 2090 MB |
| start (example.com in a new process) | 0.8 to 2.0 s, 47 to 87 MB | 0.3 s, 30 MB | 29 s for the first render in a new data dir, 4 s for the next |
| on disk | 92 MB (zip 36 MB) | 165 MB (zip 77 MB) | 2.47 GB, plus 106 MB of playwright |

what failed, with the exact error:

- servo-fetch: crates.io came back as its Ember shell (9 kB, no text) with `--settle 1000`; `--settle 4000` read it in 4.9 s. reddit and amazon ended in `error: engine error: timeout waiting for JS evaluation` at 30 s (exit 70); with `-t 60` reddit was read in 17 s and amazon timed out again. youtube answered `Could not load the requested page: client error (SendRequest)` twice with a Firefox user agent, with exit 0 and that line as the page; with the default user agent `servo-fetch/0.15.2` it rendered in 12 s. airbnb crashed the process once (exit 0xC0000005); the retry rendered the search form without listings. g2 gave DataDome's empty 3 kB page and the challenge page cloudflare's "Performing security verification".
- Obscura: npm and the challenge page both stayed on cloudflare's "Performing security verification", also with `--wait 10`. g2 gave DataDome's 3 kB page. startpage stayed on its Anubis page ("Anubis could not load its JavaScript"), also with `--wait 10`. reddit and amazon ended in `navigation exceeded 30000ms deadline`; with `--timeout 60 --wait-until domcontentloaded` reddit was read in 45 s and amazon in 51 s. airbnb rendered the search form without listings, also with `--wait 10`.
- camoufox: g2 was still DataDome's captcha after 61 s (http 403, wall captcha-delivery.com).

what each one can set, checked against postman-echo.com/headers and a local socks5 relay that logs what the client asks for:

| | servo-fetch | Obscura |
|---|---|---|
| user agent | `--user-agent`; the default names servo-fetch | `--user-agent`; `--stealth` also sends Chrome 145 client hints, which contradict a Firefox user agent |
| locale | `-H "Accept-Language: ..."` reaches the server | Accept-Language stays en-US: no cli flag, and CDP Emulation.setUserAgentOverride did not change it |
| cookies | `--cookies` reads a netscape cookies.txt (sent), `--cookie-jar` writes one | over CDP (playwright's add_cookies was sent); the cli only dumps them |
| proxy | only the `HTTPS_PROXY` variable, always as an http CONNECT, also for `socks5h://`; tor would need its HTTPTunnelPort | `--proxy socks5h://...` hands the host name to the proxy |
| timeout | `-t`, exit 70 | `--timeout`, exit 1 |
| javascript | yes (SpiderMonkey) | yes (V8) |
| output | html, text, markdown, json (readability, with the final url) | html, text, markdown; `--eval location.href` gives the url |
| status, final url | no status anywhere; final url in `--format json` only; a network error exits 0 | not in the cli; `obscura serve` with playwright's `connect_over_cdp` returned 200, 404 and the url after a redirect |

neither source has telemetry (searched for telemetry, analytics, sentry and posthog); Obscura's stealth mode blocks tracker hosts. GitHub and OSV list no advisories for either. servo-fetch's python wheel (cp311-abi3-win_amd64) panics on Windows with `egl function was not loaded`: it ships `_native.pyd` without the `libEGL.dll` and `libGLESv2.dll` that the cli zip carries (servo-fetch PR #25 bundled them in the zip only). with the zip's folder on the dll path the wheel rendered example.com in 1.1 s.

verdict: neither becomes a rung for now. on pages without a wall neither is faster than a warm camoufox, and on the first pass they missed 4 and 3 of the 6 javascript apps that camoufox read. they save memory (Obscura's median peak is about a tenth of camoufox's) and camoufox's 25 s first start, but camoufox stays for the walls, so a rung adds a second engine instead of replacing one. if memory becomes the limit, Obscura is the one to wire: Apache-2.0, 37k stars, commits every day, real socks5h, and `obscura serve` with playwright's `connect_over_cdp` (playwright already comes with camoufox) gives status, final url, cookies and html. it would sit behind a config switch for hosts without a known wall and hand thin text or a challenge on to camoufox. the binary would come from the GitHub release, its sha256 checked against the asset digest in the releases API (Obscura publishes no .sha256 files; servo-fetch does).

## downloads, p2p, more video sources and browsing (planned 2026-12-04)

built 2026-12-04: the `tiktok` engine with transcripts on fetch, the `torrents` set (knaben, apibay, torrentscsv, bitsearch), and `download`/`downloads` on aria2c (downloads.py, docs/reference.md). the rest, in build order. each item was checked live on 2026-12-04 unless it says otherwise.

### managed downloads with aria2c (built 2026-12-04)

seen live 2026-12-04 with the windows build: aria2c downloaded and checked in 1 s on first use, a debian netinst magnet's file list in 2 to 6 s with the three open trackers, 6 mb/s, a torrent past DOWNLOAD_MAX_MB held before any byte, pause and resume, a stopped download resumed by a second runtime from its partial file (3.0 mb, then on).

the other aria2 mcp servers, read 2026-12-04 (github search "aria2 mcp server"): iavjkae/aria2-mcp, kinmeic/aria2-mcp, Ampiso4/aria2-mcp-server, CoconutHR/aria2-mcp-server and AlbedoFire/aria2c-mcp are thin wrappers over aria2's json-rpc that want a daemon started by hand (Ampiso4's and AlbedoFire's start one). Neko-Yukari/aria2-mcp starts its own detached daemon shared by every client (rpc.json with port and secret, a startup lock, --save-session), strips proxy variables from aria2c's environment and refuses urls with a login in them: weltsuche took the last two. nicholaswilde/aria2-mcp-rs (rust) checks for stalled downloads and low disk space and adds trackers to a stalled torrent (src/aria2/recovery.rs); weltsuche checks the free space before a download starts and gives every torrent the open trackers from the start. none of them downloads aria2c itself, picks a torrent's files before its content, or caps a download's size.


what: a `download` tool that takes an http(s) url, a magnet link or a .torrent address, and a `downloads` tool that lists, pauses, resumes and removes them, with progress, the files and their sha256 once done. a magnet's file list (BEP 9 metadata) comes first, so the caller can see the files and pick them (`select-file`) before any byte of content.

how:
- aria2c as weltsuche's child, the way tor.py runs tor: downloaded on first use and checked against a pinned sha256. windows x86_64: the official `aria2-1.37.0-win-64bit-build1.zip` from github.com/aria2/aria2 releases, 2,475,379 bytes, sha256 `67d015301eef0b612191212d564c5bb0a14b5b9c4796b76454276a4d28d9b288` (measured twice, 2026-12-04). linux: the musl static builds of github.com/abcfy2/aria2-static-build 1.37.0 (x86_64 sha256 `e0a09b12ef67f35f8a8e4fdddbec851d235b7c31da549d0578bff459032b499a`, aarch64 `0c681a89a40e0f82d1f5137608e86257eb0af201459c002941ea098f2b8c26b6`, github's asset digests). macos has no binary to pin: aria2c on PATH (homebrew), else an error that names `brew install aria2`.
- json-rpc on a free loopback port with a random `--rpc-secret`, through its own curl session (net.py refuses loopback). started on first use, stopped after an idle time and with weltsuche (proc.child_options).
- defaults: `--seed-time=0` (no upload once a download is complete, a setting turns seeding on), `--max-overall-upload-limit`, `--bt-stop-timeout` for dead swarms, `--file-allocation=none`, `-x`/`-s` connections per server for http. dht needs an entry point on a fresh start (`--dht-entry-point=dht.transmissionbt.com:6881`: without it the metadata stalled 80 s).
- files go to downloads/ in the data folder, one folder per download, a size cap from config, never opened or run; executables and double extensions in a media torrent are flagged in the reply.
- http(s) urls are vetted as fetch vets them before aria2c gets them; aria2c's own redirects are not vetted (a limit to name in the docs).
- the docs say that peers see the caller's ip address and that bittorrent never goes through weltsuche's tor (the tor project: trackers use udp, clients put the real address into their messages).

### soulseek (not built, decided 2026-12-04)

what: search the soulseek network and download from it with no setup. not built: a client without an account of its user's own is against the network's rules (below), and an optional slskd route that needs setup was not wanted.

how: a soulseek client needs an account; the server creates one on the first login with an unused name. the network's rules (slsknet.org/news/node/681, read 2026-12-04) keep "automated clients (robot/bot)" and scripts that do not implement the full client (chat, search, wishlist, download, upload, privileges) off the service and tolerate alternative clients that do; r/Soulseek reported a wave of agent accounts on 2026-11-25. the route that fits: talk to a full client the user runs with their own account, slskd's http api (agpl-3.0, a separate process; port 5030), configured in config.py. licence: aioslsk (pure python, 1.7.2 of 2026-11-17) is gpl-3.0, so importing it into this mit project is out.

### more video and social engines

built 2026-12-05: engines niconico, dailymotion, sepiasearch, odysee, rumble, bitchute and brighteon in the `video` set (niconico for ja, bilibili for zh), each live-checked with two queries. rumble's search page answered a chrome fingerprint that day. vimeo joined the `video` set the same day (the anonymous jwt of `vimeo.com/_next/viewer`, `site:vimeo.com` when cloudflare walls it), and bluesky, lemmy and mastodon tags form the `social` set.

keyless json apis that answered "linux" on 2026-12-04: niconico (`snapshot.search.nicovideo.jp/api/v2/snapshot/video/contents/search`, `_context` any client name), dailymotion (`api.dailymotion.com/videos?search=`), peertube through sepiasearch (`sepiasearch.org/api/v1/search/videos`), odysee (`lighthouse.odysee.tv/search`, hit `odysee.com/<channel>/<name>`), bitchute (`POST api.bitchute.com/api/beta/search/videos` with `Origin: https://www.bitchute.com`), brighteon (`www.brighteon.com/api-v3/search`), lemmy (`/api/v3/search`), mastodon tags (`/api/v1/timelines/tag/<tag>`), bluesky (`api.bsky.app/xrpc/app.bsky.feed.searchPosts`; public.api.bsky.app answered 403). walled: rumble and vimeo (challenge pages), truth social (login).

### browsing tools

built 2026-12-05 as three tools, browse_open, browse_act (view and tabs are actions) and browse_close, so the tool list grows by three, not five. live: wikipedia search filled and submitted, a link followed, back, a screenshot, a stale ref refused, 127.0.0.1 refused, github's password field refused, 25 cookies handed to http_request.

what: `browse_open`, `browse_act`, `browse_view`, `browse_tabs`, `browse_close` on the camoufox browser weltsuche has: a page as playwright's aria snapshot (`locator.aria_snapshot(mode="ai")`, playwright 1.59+) with element refs, steps by ref (click, fill, type, press, select, scroll, back, wait), the session's cookies handed to http_request at the end.

how (measured with weltsuche's venv, playwright 1.62.0 and camoufox 0.5.9, 2026-12-04): the snapshot works under camoufox (64 ms, 1,937 characters for 20 list items); `page.locator("aria-ref=e8")` resolves a ref (not public api in 1.62; `get_by_ref` came in 1.64, past camoufox's `playwright<1.63` pin). refs restart with each document, so each carries a generation (`g4:e8`) and an old one is refused at once. limits from config: sessions, tabs, idle time, action and navigation timeouts. every request and redirect vetted through `context.route`, downloads to the quarantine folder, password fields refused unless a setting allows them, captcha frames reported and never touched.

## lightpanda

recommendation: do not build Lightpanda into weltsuche now, and do not add it as an MCP on Windows without WSL2 or Docker.

- platform: release 1.0.5 (2026-11-20) ships Linux (x86_64 and aarch64, glibc 2.35 or newer) and macOS binaries only, and the PyPI package lightpanda 1.0.5 has macOS and manylinux wheels only. native Windows support is PR #3753, open since 2026-10-03; a maintainer wrote that Windows "wasn't a priority for now". on Windows it runs only inside WSL2 (which forwards localhost:9222) or Docker. without either, the first step is `wsl --install` (admin rights and a reboot).
- fit: it rejects any `--user-agent` that contains "Mozilla" and ignores CDP's Emulation.setUserAgentOverride, so every request says Lightpanda/X.Y and bot walls stay shut. walls are where weltsuche needs a browser most, and camoufox already renders JavaScript behind them. Lightpanda would only make unprotected JavaScript pages cheaper (its own benchmark: 9x faster and 16x less memory than headless Chrome).
- telemetry: on by default. it posts to telemetry.lightpanda.io and, since 1.0.1, records MCP tool calls and the client name. it is off whenever `LIGHTPANDA_DISABLE_TELEMETRY` is set to any value, so every launch must set it.
- licence: AGPL-3.0. as a separate process (CLI, CDP or MCP) none of its code is linked into weltsuche; do not vendor it.

if WSL2 is installed later, or weltsuche runs on Linux or macOS:

1. its own MCP, user scope: `claude mcp add lightpanda -s user -- wsl.exe -e env LIGHTPANDA_DISABLE_TELEMETRY=1 /home/<user>/lightpanda mcp --tools goto,markdown,links,tree,structuredData,evaluate`. it has 37 tools (`--list-tools` prints them), and `--port 9223` gives one isolated session per Mcp-Session-Id. none of its tools lists network requests.
2. a `FETCH_RESCUE` rung "lightpanda" before "browser", for pages that come back as a JavaScript shell or with no readable text, enabled only when the binary answers: `lightpanda fetch --json --dump markdown --strip-mode clutter --wait-until networkalmostidle --dump-max-bytes 400000 --block-private-networks --http-timeout 15000 <url>`, through `wsl.exe -e env LIGHTPANDA_DISABLE_TELEMETRY=1 ...` on Windows. `--dump structured_data` returns JSON-LD and OpenGraph, and `--cookie <cookies.txt>` hands over weltsuche's jar.
3. CDP for gap 12's capture: `lightpanda serve --host 127.0.0.1 --port 9222`, then Playwright's `chromium.connect_over_cdp("ws://127.0.0.1:9222")` (Playwright came with camoufox); its Network domain implements getResponseBody, getRequestPostData and the cookie calls. PandaScript (`lightpanda agent`, `/save`, then `lightpanda run script.js`) replays a recorded click-through without spending tokens.

| option | what it means | effect |
|---|---|---|
| L1 (recommended) | leave Lightpanda out; camoufox stays the only browser; look again when PR #3753 merges | nothing to install, nothing changes |
| L2 | install WSL2, add Lightpanda as its own MCP and the optional rescue rung | about 74 MB plus WSL; cheaper reads of friendly JavaScript pages |
| L3 | add Obscura natively as a rung (servo-fetch and Obscura measured 2026-11-25, 31a) | no WSL; about a tenth of camoufox's memory, no faster, missed 3 of 6 javascript apps |

## not to build on

| source | why not |
|---|---|
| Apple Maps POIs through DuckDuckGo's MapKit token | someone else's credential (sweep 1 proposed it, sweep 4 rejected it) |
| Google Books API without a key | 429 "Quota exceeded" twice; the shared anonymous quota has been near zero since September 2026 (reports from calibre-web users and others), and was 0 on 2026-11-26 |
| Anna's Archive | annas-archive.org NXDOMAIN (serverHold, January 2026), .li parked after deletion, .gl behind a DDoS-Guard 403; a US injunction in January 2026; fake mirrors |
| db.transport.rest | its README says the API is not operational; v6.db.transport.rest is NXDOMAIN |
| OSS Insight API | shuts down on 2026-12-04; its trending data has been empty since 2026-03-01 |
| libraries.io | every request needs an API key (401); ecosyste.ms covers the same data without one |
| uithub.com | needs OAuth now (401) |
| Memento TimeTravel aggregator | shut down on 2025-09-05; MemGator (MIT) is the self-hosted replacement |
| PyPI's /search/ page | a Fastly JavaScript challenge; use the Simple index JSON and `/pypi/<name>/json` |
| DuckDuckGo i.js (images) | 202 with a challenge even with a valid vqd |
| Sogou WeChat search, Reuters' search API | an empty 200 after a warm-up; 401 behind DataDome |
| Espacenet OPS, Podcast Index, OpenCorporates, the BASE API | need a registration, a key or an allowed IP |
| SearXNG public instances as a backend | 0 of 40 served JSON in weltsuche's own test; since 2026-11-26 their html results pages are the last step of `SEARCH_ESCALATION`, asked only when every web engine failed, or (since 2026-11-28, `SEARCH_ESCALATION_GLOBAL_INDEX`) every engine of the global index failed or found nothing while the language's own engines answered |
| unbrowse, CloakBrowser, Sourcebot v6 | telemetry on by default or impossible to turn off; CloakBrowser is a closed binary that needs a license key |
| browser-use, chrome-devtools-mcp | telemetry or usage statistics on by default, and both need Chrome, which is not installed |
| Stagehand | needs its own LLM key for every action while Claude is already the agent |
| hrequests, undetected-chromedriver | no release since 2024-12-01 and 2024-02-17 |

licences: SearXNG, 4get, wigolo, ecosyste.ms, swh-web, Lightpanda, nodriver and zendriver are AGPL-3.0. read them for endpoints and parameters and write weltsuche's own code, since copying their modules would put weltsuche under the AGPL. this repository has no LICENSE file yet, so choose one before borrowing code from the MIT and Apache-2.0 projects below (with their notices).

## tools reviewed

### MCP servers and search tools like weltsuche

| tool | what weltsuche can take (gaps) | licence | runs on | status |
|---|---|---|---|---|
| [free-search-mcp](https://github.com/sweetcornna/free-search-mcp) | the closest analog (keyless Python MCP and Claude Code plugin, 76 engines): record sources with claims(), date provenance, fuzzy dedup, off-topic guard, hedged rescue, quick-search agent, paper_graph, cache_search (3, 6, 7, 14, 17, 18, 23, 28) | MIT | Python 3.11+, uvx or plugin | v0.18.2 on 2026-11-17, 188 stars |
| [SearXNG](https://github.com/searxng/searxng) | engine recipes, 19 autocomplete backends, declarative engines, hostnames rules, scoring (4, 8, 9, 13, 17, 18, 24) | AGPL-3.0 | Linux, Docker | pushed 2026-11-23, 39.8k stars |
| [wigolo](https://github.com/KnockOutEZ/wigolo) | explainable scores, session read-set, find_similar, diff and watch, learned fetch tiers (11, 13, 16, 17, 27) | AGPL-3.0, commercial licence offered | Node 20+, about 1.5 GB | public beta, pushed 2026-11-24, about 5.6k stars |
| [Crawl4AI](https://github.com/unclecode/crawl4ai) | DomainMapper's 8 URL sources, URL scoring before reading, adaptive crawl stop, BM25 content filter (5, 16) | Apache-2.0 | Python with Playwright | v0.9.6 on 2026-11-20, 87.8k stars |
| [Scrapling](https://github.com/D4Vinci/Scrapling) | the separate MCP's browser side, network-history limits, AutoThrottle (12, 15, 18) | BSD-3-Clause | Python 3.10+, browsers through `scrapling install` | v0.5.1 on 2026-11-04, 105k stars |
| [Lightpanda](https://github.com/lightpanda-io/browser) | light renderer with CDP and MCP, not for walls (31, lightpanda section) | AGPL-3.0 | Linux and macOS; Windows only through WSL2 or Docker | 1.0.5 on 2026-11-20, 42.5k stars |
| [servo-fetch](https://github.com/konippi/servo-fetch) | a native-Windows light renderer with layout-aware extraction (31) | MIT or Apache-2.0 | Windows wheel, macOS, Linux | v0.15.2 on 2026-11-01, 166 stars |
| [Keenable](https://docs.keenable.ai/), with the hosted MCPs of You.com, AnySearch, Parallel and Exa | independent indexes as an opt-in rescue (29) | services proprietary; Keenable SDK MIT, AnySearch server Apache-2.0 | HTTPS | Keenable SDK pushed 2026-11-24 |
| [Jina MCP](https://github.com/jina-ai/MCP) | the date ladder, read_url(question) and its table caveat, tool filtering (1, 7, 16) | Apache-2.0 | hosted | pushed 2026-11-16, 923 stars |
| [Exa MCP](https://github.com/exa-labs/exa-mcp-server) | one highlight budget across results, two time axes, includeText, subpages (7, 16, 29) | MIT; API proprietary | hosted or npm | pushed 2026-11-21, 5.3k stars |
| [4get](https://git.lolcat.ca/lolcat/4get) | scrapers for Coc Coc, Solofield and Yahoo! JAPAN; its commit log as a drift warning (9, 17, 18) | AGPL-3.0-only | PHP | commits from 2026-11-12 to 2026-11-21 |
| [ddgs](https://github.com/deedy5/ddgs) | DuckDuckGo news, images and videos and Bing and Yahoo news endpoints; its disabled google and yandex backends as known dead ends; a tie-breaker (8, 17, 25) | MIT | Python, Windows | pushed 2026-10-23, 3.1k stars |
| [Tavily MCP](https://github.com/tavily-ai/tavily-mcp) | parameter coaching, crawl schema, a local feedback prior (5, 14, 24) | MIT; API proprietary | npx or hosted; key | pushed 2026-11-18, 2.5k stars |
| [Firecrawl MCP](https://github.com/firecrawl/firecrawl-mcp-server) | a keyless scrape rung, map, monitors, paper tool shapes (5, 6, 27, 29) | MIT (server) | hosted or npx | pushed 2026-11-24, 7.9k stars |
| [Brave Search MCP](https://github.com/brave/brave-search-mcp-server) | goggles, llm_context budget knobs, the discussions cluster (16, 17, 24) | MIT | npx or Docker; key | pushed 2026-11-24, 1.6k stars |
| [mcp-searxng](https://github.com/ihor-sokoliuk/mcp-searxng) | outline-first reading, `pages=1-5`, the FlareSolverr and Byparr option (16, 17, 29) | MIT | Node; a SearXNG instance | pushed 2026-11-24, 1.4k stars |
| [open-webSearch](https://github.com/Aas-ee/open-webSearch) | CDP attach to a running browser, browser-harvested cookies, hiding browser mode when it is missing (1, 12) | Apache-2.0 | Node; Windows documented | pushed 2026-11-14, 1.9k stars |
| [Local Deep Research](https://github.com/LearningCircuit/local-deep-research) | journal quality tiers, learned rate limits, new-since-last-run (6, 18, 27) | MIT | Python or Docker; SearXNG and an LLM | pushed 2026-11-25 (UTC), 9.6k stars |
| [GPT Researcher](https://github.com/assafelovic/gpt-researcher) and [gptr-mcp](https://github.com/assafelovic/gptr-mcp) | BM25 as the keyless context filter, research handles (16) | Apache-2.0; MIT | Python; LLM and search keys | gpt-researcher pushed 2026-11-23; gptr-mcp last pushed 2025-11-07 |
| [Jina node-DeepResearch](https://github.com/jina-ai/node-DeepResearch) | URL ranking signals, contiguous snippet windows (16, 17) | Apache-2.0 | Node; Jina and LLM keys | pushed 2026-11-13, 5.2k stars |
| [mcp-omnisearch](https://github.com/spences10/mcp-omnisearch) | code mode, progressive disclosure (1, 14) | MIT | Node 22.19+; provider keys | pushed 2026-11-24, 359 stars |
| [Kagi MCP](https://github.com/kagisearch/kagimcp) | hidden parameters, lenses, a podcasts vertical (1, 4, 24) | MIT | Python or hosted; paid key | pushed 2026-11-24, 575 stars |
| [Bright Data MCP](https://github.com/brightdata/brightdata-mcp) | a shared batch budget with continuation handles, tool groups, an optional last rung (1, 16, 29) | MIT (server) | npx or hosted; account | pushed 2026-11-24, 2.7k stars |
| [STORM](https://github.com/stanford-oval/storm), MindSearch, Open Deep Research | perspectives, two-stage entity research, compression (14) | MIT; Apache-2.0; MIT | Python; LLM keys | STORM pushed 2025-09-30; MindSearch stale; Open Deep Research archived |
| [Vane](https://github.com/ItzCrazyKns/Vane), formerly Perplexica | speed, balanced and quality presets; answer widgets (14, 23) | MIT | Docker or Node | pushed 2026-09-01, 38.3k stars |

### code and project search

| source | what weltsuche can take (gaps) | licence | access | status |
|---|---|---|---|---|
| [Sourcegraph public search](https://sourcegraph.com/search) | anonymous stream and GraphQL search: regex, symbols, commits, diffs, repository topics, select:repo (10, 11) | proprietary service; zoekt Apache-2.0 | HTTPS; its MCP needs a token | tested 2026-11-24 |
| [GitHub without a login](https://docs.github.com/en/rest/search/search) | codeload tarballs, tree-list and blob JSON, trending, topics, dependents, commit and release Atom feeds; code search needs a login (10, 11) | GitHub ToS; github-mcp-server MIT | HTTPS; core 60 an hour and search 10 a minute per IP | tested 2026-11-24; the undocumented endpoints can change |
| [searchcode](https://searchcode.com/) | search, tree, files and usages inside one repository on any forge (10) | proprietary; scc and cs MIT | REST or MCP, keyless | relaunched 2026-03-16, beta |
| [grep.app MCP](https://mcp.grep.app) | searchGitHub as the fallback of engines/grepapp.py (3) | proprietary | streamable HTTP MCP | answered tools/list on 2026-11-24 |
| [jsDelivr](https://www.jsdelivr.com/) and unpkg | file lists and reads without GitHub quota; permanent copies as a rescue (10) | free CDN | HTTPS | tested 2026-11-24 |
| [GitLab](https://docs.gitlab.com/api/) and Codeberg | anonymous project search, trees and archives; Codeberg's in-repository HTML search; the old-Chrome 403 (3, 11) | each forge's terms | HTTPS | tested 2026-11-24 |
| [DeepWiki MCP](https://mcp.deepwiki.com/mcp) | questions over up to 10 repositories, wiki structure (10) | proprietary; deepwiki-open MIT | MCP, no login for public repositories | DeepWiki 4.0.2 |
| [ecosyste.ms](https://ecosyste.ms/) | repository-to-packages lookup, dependents, keywords; 402 for browser UAs (11) | code AGPL-3.0 | 5,000 an hour per IP | tested 2026-11-24 |
| [awesome.ecosyste.ms](https://awesome.ecosyste.ms/) | awesome-list entries with their categories (projects.py uses it) | AGPL-3.0 | HTTPS | tested 2026-11-24 |
| [SimRepo](https://simrepo.dera.page/) | co-interest neighbours of a repository (11) | MIT up to 2026-08-05, GPL-3.0 after | 3 results anonymously | tested 2026-11-24 |
| [MCP Registry](https://registry.modelcontextprotocol.io/) and [skills.sh](https://skills.sh) | existing MCP servers and Agent Skills (11) | registry NOASSERTION; skills CLI MIT | HTTPS | tested 2026-11-24 |
| [Hugging Face Hub API](https://huggingface.co/docs/hub/api) | models, datasets, Spaces, papers; RateLimit headers (6, 11) | HF terms; hf-mcp-server MIT | HTTPS or MCP | tested 2026-11-24 |
| [HF Trending Papers](https://huggingface.co/papers/trending) and pwc-archive | paper-to-code links; the frozen Papers with Code snapshot (6) | pwc-archive CC-BY-SA-4.0 | HTTPS | snapshot of 2025-07-28 |
| [GitMCP](https://gitmcp.io/docs) | GitHub code search inside one repository without a login; llms.txt and README (10) | Apache-2.0 | stateful MCP | 1.1.0; repository last pushed 2026-05-08 |
| [Context7](https://context7.com/) | current library docs and snippets (10) | repository MIT; backend proprietary | REST or MCP; anonymous bucket of 200 | tested 2026-11-24 |
| [package registries](https://pypi.org/) | PyPI's Simple index JSON; keyless search in Go, Packagist, RubyGems, NuGet, pub.dev, Hex, Open VSX, AMO, AUR, Maven, conda, MetaCPAN, r-universe, Homebrew (11) | each registry's terms | HTTPS | tested 2026-11-24 |
| [Docker Hub](https://hub.docker.com/) | image search with pulls and stars (11) | Docker terms | 180 a minute | tested 2026-11-24 |
| [Debian Code Search](https://codesearch.debian.net/grep), Searchfox, Bootlin Elixir | regex search over all Debian sources, Firefox and the Linux kernel (10) | dcs licence [unverified]; Elixir AGPL-3.0 | plain text or JSON | tested 2026-11-24 |
| [Software Heritage](https://archive.softwareheritage.org/api/) | origin search across forges, rescue of deleted repositories (10) | swh-web AGPL-3.0 | 1 to 8 s per call | tested 2026-11-24 |
| [repo-compass](https://github.com/exordor/repo-compass) | the facet method and the health score for similar projects (11) | MIT | Claude Code plugin | 0 stars: a method reference, not a dependency |
| [repomix](https://github.com/yamadashy/repomix) | packing a repository and grepping the packed file; MCP mode (repo/ covers the reading) | MIT | Node 22+, git | v1.19.0, 29k stars |
| [gitingest](https://gitingest.com/) | a hosted repository digest (repo/ covers the reading) | MIT | REST | API tested 2026-11-24 |
| [boyter/cs](https://github.com/boyter/cs) | ranked local code search over an extracted repository (10) | MIT | Go binary, Windows zips | v3.2.0 on 2026-11-09 |
| [LibHunt](https://www.libhunt.com/) and OpenAlternative | weak "alternatives to" signals (11) | proprietary sites | HTML | checked 2026-11-24 |
| [OpenDigger](https://github.com/X-lab2017/open-digger) | OpenRank and activity per repository (11) | Apache-2.0 | static JSON | data of 2026-11-02 |

### browser, capture and reverse engineering

| tool | what weltsuche can take (gaps) | licence | runs on | status |
|---|---|---|---|---|
| [camoufox](https://github.com/daijro/camoufox) | already the browser rescue; its Playwright events carry gap 12's capture (3, 12) | MPL-2.0 (browser), MIT (package) | Windows builds; 2.41 GB here | browser v159.0-beta.43 on 2026-11-22, package 0.5.9 |
| [curl_cffi](https://github.com/lexiforest/curl_cffi) | the 0.17.0 upgrade; the curl-impersonate CLI for handing a request to Bash (3, 12) | MIT | Windows wheels | 0.17.0 on 2026-10-26 |
| [Playwright MCP](https://github.com/microsoft/playwright-mcp) | the network and storage tool shapes; the interactive browser (12, 15) | Apache-2.0 | Node; Firefox through `npx playwright install firefox` | 0.0.86 on 2026-11-18 |
| [chrome-devtools-mcp](https://github.com/ChromeDevTools/chrome-devtools-mcp) | bodies written to files, paged request lists (12) | Apache-2.0 | Node; Chrome only; usage statistics on by default | v1.14.0 on 2026-11-24 |
| [Obscura](https://github.com/h4ckf0r0day/obscura) and [Moli](https://github.com/lexmount/moli) | native-Windows light engines with CDP; Obscura also with MCP (31) | Apache-2.0 | Windows zips | Obscura v0.2.7 on 2026-11-13; Moli v1.1.27 on 2026-11-20 |
| [mitmproxy-mcp](https://github.com/snapspecter/mitmproxy-mcp) | the separate MCP's proxy side (15) | MIT | Python; the mitmproxy CA in the client | v0.8.0 on 2026-11-06, 137 stars |
| [reverse-api-engineer](https://github.com/kalil0321/reverse-api-engineer) | a typed API client from a HAR, optional (15) | MIT | Python 3.11+, Windows x64 | v0.16.0 on 2026-11-15 |
| [mitmproxy2swagger](https://github.com/alufers/mitmproxy2swagger) and har-to-openapi | HAR to OpenAPI; its path-template summary for inspect (12, 15) | MIT | Python; TypeScript | 0.15.0 on 2026-05-25 |
| [agent-browser](https://github.com/vercel-labs/agent-browser) | its network commands as reply wording; a native Windows exe with MCP (12, 31) | Apache-2.0 | Windows x64 | v0.44.0 on 2026-11-23 |
| [unbrowse](https://github.com/unbrowse-ai/unbrowse) | the learned-routes idea only; telemetry on by default (13) | Apache-2.0 | Windows installer | 13.21.0 |
| [patchright](https://github.com/Kaliiiiiiiiii-Vinyzu/patchright-python) | a Chromium engine for WAFs that probe Firefox (30) | Apache-2.0 | Windows wheels | 1.64.4 on 2026-11-02 |
| [zendriver](https://github.com/cdpdriver/zendriver), nodriver, SeleniumBase | the expect_response primitive (12) | AGPL-3.0; SeleniumBase MIT | needs Chrome | zendriver 0.18.0 on 2026-11-21 |
| [Pydoll](https://github.com/autoscrape-labs/pydoll) | the HAR recording API shape; requests from inside the browser session (12) | MIT | needs Chrome or Edge | 3.0.1 on 2026-11-08 |
| [httpcloak](https://github.com/sardanioss/httpcloak) | a second TLS stack (30) | MIT | Windows wheel | 1.7.4 on 2026-11-14 |
| [primp](https://github.com/deedy5/primp), wreq, tls-client | alternative impersonating clients (30) | MIT; Apache-2.0 | Windows wheels | primp 2.0.1 on 2026-09-13 |
| [Katana](https://github.com/projectdiscovery/katana), jsluice | endpoint discovery in JavaScript bundles (12) | MIT | Windows zips | v1.8.0 on 2026-10-05 |
| [FlareSolverr](https://github.com/FlareSolverr/FlareSolverr), Byparr | the harvest contract: cookies plus the same UA (12, 29) | MIT; Byparr GPL-3.0 | Windows zip; Docker | v3.5.2 on 2026-09-12 |
| [browser-harness](https://github.com/browser-use/browser-harness) | a raw escape hatch and self-written domain skills (13); telemetry on by default | MIT | Python; Chrome | browser-use 1.0.8 on 2026-11-22 |
| [Stagehand](https://github.com/browserbase/stagehand) | the cache of resolved actions (13) | MIT | needs Chrome and its own LLM key | npm 4.4.0 on 2026-11-04 |

### keyless vertical sources

all rows were checked by sweep 4 on 2026-11-24 unless the row says otherwise.

| source | for (gaps) | notes |
|---|---|---|
| [Google News RSS](https://news.google.com/rss/search?q=QUERY&hl=de&gl=DE&ceid=DE:de) with the googlenewsdecoder method | news (8) | firefox profile; batchexecute decode |
| [YouTube InnerTube search](https://www.youtube.com/youtubei/v1/search?prettyPrint=false) | video search with a subtitle filter (4) | WEB client, no key |
| [SearXNG engine sources](https://github.com/searxng/searxng/tree/master/searx/engines) | recipes and drift watch (18) | some recipes stale (niconico, core) |
| [Wayback CDX](https://web.archive.org/cdx/search/cdx), [arquivo.pt](https://arquivo.pt/), [UK Web Archive](https://www.webarchive.org.uk/), [Common Crawl index](https://index.commoncrawl.org/), [AlienVault OTX](https://otx.alienvault.com/), [urlscan](https://urlscan.io/), [crt.sh](https://crt.sh/) | file discovery and the archive rescue (2, 5) | Common Crawl throttled the test client; the parquet route not tested |
| [archive.today](https://archive.ph/) | archive rescue, lowest trust (2) | archive.ph NXDOMAIN on this resolver (checked for this file) |
| [Wikidata Query Service](https://query.wikidata.org/), [QLever](https://qlever.dev/) | facts, IMDb and dblp records, OSM fallback (20, 23, 26) | identifying UA |
| [OpenAlex](https://api.openalex.org/works?search=) | budget handling (3) | $0.10 a day per IP without a key |
| [Europe PMC](https://www.ebi.ac.uk/europepmc/webservices/rest/search), CORE, DOAJ, OpenAIRE, Unpaywall, CiNii, J-STAGE, CyberLeninka, SciELO, bioRxiv, NVD | science engines (6) | CORE about 10 a minute |
| [GDELT DOC 2.0](https://api.gdeltproject.org/api/v2/doc/doc) | cross-language news (8) | 10 s spacing; frequent 429 |
| [Bing News RSS](https://www.bing.com/news/search?q=QUERY&format=rss), DuckDuckGo news.js and v.js | news and video (4, 8) | vqd token for DuckDuckGo; i.js challenged |
| [Bilibili search API](https://api.bilibili.com/x/web-interface/search/type) | video search (4) | warm session, Referer, 3 s |
| [Niconico snapshot API](https://snapshot.search.nicovideo.jp/api/v2/snapshot/video/contents/search), Sogou video, iQiyi, Dailymotion, SepiaSearch, Bing videos | video search (4) | keyless JSON |
| [Open Library](https://openlibrary.org/search.json), Internet Archive, DNB SRU | books and search inside books (22) | identifying UA, 1 to 3 a second |
| [Google Patents xhr](https://patents.google.com/xhr/query) | patents (21) | double URL-encoding; 503 on bursts |
| [GLEIF](https://api.gleif.org/api/v1/lei-records), the FR, NO, FI, CZ and CH registers, SEC EDGAR, UK Companies House HTML | companies (26) | the SEC wants a contact in the UA |
| [DBnomics](https://api.db.nomics.world/v22/search), Eurostat, World Bank, IMF, OECD, OWID, data.europa.eu, Zenodo, HF datasets, data.gov v4 | statistics and datasets (26) | DEMO_KEY 30 an hour; the DBnomics series call not tested |
| [MediathekViewWeb](https://mediathekviewweb.de/api/query), tagesschau, media.ccc.de, INA | broadcaster video with subtitles, German news (4, 8) | text/plain JSON POST |
| [Bing images](https://www.bing.com/images/async?q=QUERY&first=1&count=35&mmasync=1), Openverse, Wikimedia Commons | images (25) | Openverse flaky |
| [Bluesky searchPosts](https://api.bsky.app/xrpc/app.bsky.feed.searchPosts), Mastodon tag timelines, Tootfinder, Lemmy, Discourse, the nitter health list, PullPush | social search (4) | public.api.bsky.app answers 403 |
| [Transitous](https://api.transitous.org/), QLever OSM, the Nominatim policy | travel (20) | a named UA is required |
| [Open-Meteo](https://api.open-meteo.com/v1/forecast), MET Norway, Bright Sky, wttr.in, DuckDuckGo forecast | weather (20) | 600 calls a minute |
| [Frankfurter](https://api.frankfurter.dev/v1/latest), ECB SDMX, fawazahmed0 currency-api, Yahoo chart, CoinGecko | currencies and quotes (19, 23) | Binance and Stooq refused the test client |
| [iTunes Search for podcasts](https://itunes.apple.com/search?media=podcast), fyyd | podcasts (4) | about 20 calls a minute |
| [App Store search](https://itunes.apple.com/search?entity=software), Google Play, F-Droid, Steam, AMO, Flathub, IMDb suggestions | apps, games and film (19, 26) | Google Play as HTML |
| [MusicBrainz](https://musicbrainz.org/ws/2/), Deezer, LRCLIB, Discogs, Genius, Radio Browser, Mixcloud | music (26) | MusicBrainz 1 a second |
