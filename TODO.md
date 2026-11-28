# todo

what is not built yet, with why and how. the research behind most of it,
with endpoints and measurements, is in docs/landscape.md (gaps 1 to 31).

## older patches

the patches of 2026-10-03 to 2026-10-31 from an earlier copy of weltsuche
were ported on 2026-11-25. not taken:

- `serve --http` (hosting.py: streamable http with a bearer token, one
  loopback bind address): the plugin and the documented clients use
  stdio; port it when a client needs http.
- render.py's plain-text reply format, written for weak self-hosted models:
  the replies stay compact json, which claude code reads and evals/run.py
  parses. its safety parts were ported.

## search and reading

- more onion engines: the earlier copy also had notevil2 and anubis_onion
  (the notevil result template, onion addresses in its engines/). check
  each live through tor and against ahmia's abuse list before adding it.
- tor on linux and macos: the bundle table has their hashes and tor.py sets
  LD_LIBRARY_PATH / DYLD_LIBRARY_PATH, but neither was run. run
  `python -m weltsuche call search '{"query": "privacy guide", "engines":
  ["onion"]}'` there once and fix what fails.
- duckduckgo answered "no div.result on a full page" for some queries
  (2026-11-24): find out whether its markup changed or an anomaly page is
  misread.
- yahoo: search.yahoo.com's empty results page reads as a parse error,
  de.search.yahoo.com's as "no results".
- archive.today: archive.ph did not resolve through every resolver
  (2026-11-24); look the archive names up over dns-over-https when the
  system resolver fails (gap 2).
- wayback with raw=true: a copy's thinness is judged on its html source, so
  an outage page's raw html (kilobytes, and no javascript note in raw mode)
  is still returned; the netscape eval case passes only without raw. how:
  in fetch._wayback, judge a copy of kind "raw" by
  len(visible_text(page.text)) against THIN_CHARS, with a raw variant of
  the RELEASE_INDEX stub test.
- eval run 2026-11-25: 48 of 66 (73%), smoke 20 of 20. most failures had
  every web engine resting at once (startpage captcha, duckduckgo anomaly,
  brave 429, yahoo closing connections) after a day of live runs; rerun
  on a rested ip before judging the cases.
- text.visible_text is quadratic for deeply nested inline elements: 20,000
  nested spans took 31 s (measured 2026-11-24).
- news: gdelt (one english query finds outlets in every language) and
  tagesschau's search api for german (gap 8, endpoints there).
- images: openverse (cc licences per image; rest it on 504) and wikimedia
  commons next to bing_images (gap 25).
- books: open library's search inside books (`/search/inside.json`, a
  quote finds the page of a scan), the internet archive's advancedsearch
  and the dnb's sru for de, at and ch (gap 22).
- the decoy check takes a corrected typo for a decoy: an engine that
  answers "pytohn" with pages about python has no hit naming the query's
  word, so `engines.common.looks_relevant` drops its page (review
  2026-10-03, still so on 2026-11-27). read the engine's own "showing
  results for" line where it has one and judge the hits against that query
  as well.
- a page's `date` is the extractor's guess when the page names none:
  wikipedia's world war ii article got 2001-11-10 (2026-10-05). keep it
  only when the page's metadata or json-ld names it, as
  `fetch._backed_author` does for the author.
- the text extraction has no time bound of its own: `fetch` stops waiting
  for `_document` after 40 s, but the thread runs on (a pathological page
  takes minutes). run the extraction in a child process that is killed at
  the bound, as repo's grep runs in grepworker.py.
- trafilatura took 80 s on 3.2 mb of html made of 60,000 short paragraphs
  of two links each ("Reply | Quote"), which is under EXTRACT_MAX_CHARS
  (4,000,000), in a thread that holds the gil; 60,000 short paragraphs of
  running text took 15.6 s (measured 2026-11-28). how: bound
  the extractor by the page's link count as well as its size: count `<a `
  in the html before load_html, and past a measured limit take the
  visible-text path with its note, with a test like
  test_a_huge_page_is_its_visible_text_without_the_extractor.
- short anond.hatelabo.jp posts still lose their whole body: trafilatura's
  div pass with backtracking drops a div under 100 characters with three or
  more children as soon as any of its links has text, here the h3's ■
  permalink. with the case page's body swapped for a two-line post, both
  lines were gone, with the link unwrapping and without it (offline,
  2026-11-28). how: in fetch._extract, when the page declares the post's
  body (the meta itemprop="text" of the item that carries the page's
  headline, or json-ld articleBody) and the extract lacks its lines, put
  the declared body in front with a note; test it with a hand-written
  two-line post page.
- trafilatura splits citation_author tags written "Last, First" into
  separate names: a page with citation_author "Vaswani, Ashish" and
  "Shazeer, Noam" comes back with the author "Vaswani; Ashish; Shazeer;
  Noam" (offline 2026-11-28; tests/pages/papers/highwire.html has such
  tags). how: in fetch._meta, when the page declares citation_author tags,
  take them as written, joined by "; ", over trafilatura's author. then
  _extract can pass extract_metadata's document for pages with no article
  text too, as the huge-page branch does; until then such a page keeps its
  head-only metadata.
- focus's reference lists: fetch._REFERENCE knows numbered latin-script
  entries only (din capitals, dotted initials, three names with a year or
  "et al"), a shortcut marked in the code. widen it when an eval meets an
  unnumbered apa list, "(1)" numbering, ieee entries with initials first
  ("[1] A. Smith,"), a cyrillic or cjk list, or pdf vancouver entries whose
  year wraps to the next line: one more alternative in _REFERENCE, a case
  in test_focus_ranks_a_reference_list_after_the_passage_that_answers, a
  look-alike that cites nothing in
  test_focus_keeps_numbered_lists_that_cite_nothing_in_their_rank, and a
  timing check on a hostile line if the shape repeats.
- eval science-ja-salt-intake-2019-mhlw: on the real pdf (mhlw
  000687163.pdf, 76,417 characters) at research's 2,433-character share for
  japanese, the passage with "食塩摂取量の平均値は10.1g" (offset 37799) holds
  the same 9 distinct focus words as the four passages above it and ranks
  5th on the sum of mentions (9 against 19 to 46, from tables that repeat
  the words), so only 4 passages fit and the 10.1g the case asks for is not
  in the page text; 10.9 and 280.5 are (measured 2026-11-28). ranking equal
  distinct counts by page order instead of the sum would fit 7618, 37244,
  37799 and 38397, all three numbers among them (worked out by hand from
  the passage sizes, not run). it is a fetch._focus change: run the evals
  before and after it.
- browser.challenge (browser.py) looks for every browser.CAPTCHA_MARKERS
  word on a page of up to WALL_MAX_CHARS (2,000) visible characters, before
  fetch._wall: luosimao.com's captcha product page (926 characters, 人机验证
  six times, measured 2026-11-28) would come back from the browser route as
  "still a bot wall in a real browser", and a page with a login box reads
  as a wall once it is under 2,000 characters (douyin's note page, 2,241
  characters with 验证码登录 in the browser on 2026-11-25, was just over).
  how: in challenge(), look for CAPTCHA_MARKERS only when len(visible) <=
  WEAK_WALL_MAX_CHARS, imported from fetch next to WALL_MAX_CHARS and
  _wall; so.com's one-line "请输入验证码以便正常访问" (SO360_CAPTCHA in
  tests/test_browser.py) stays a wall. add a test that a 900-character page
  about 人机验证 at an ordinary address is no wall, after weighing whether
  real captcha pages of 600 to 2,000 characters show up in the browser.
- reddit listings: a next-posts page that reddit answers with its wall at
  http 200 ends the walk in `_reddit_listing_page` (sites/reddit.py) as if
  the listing had no more: no note, and partial stays false, so the short
  list is cached for a day. the comment walk in `reddit_site` reports such
  an answer since 2026-11-28. how: after the status check,
  `_reddit_wall(resp.text)` adds "the next posts could not be loaded (http
  200, '<phrase>')", sets partial and stops, with a route test in
  tests/test_sites.py. an empty 200 answer may be a listing's real last
  page (not checked): look at one live before treating it as a failure too.
- research's refocus with one broad word left: when the titles take all
  but one generic word of the query (a q&a page titled with the question
  leaves "python"), the passages rank by that word alone. how: let
  fetch._focus take a second token set and rank by the leftover words
  first and by all of the query's words second, then pass both from
  research._refocused.
- research's refocus keeps the passages for the words a page's titles lack
  whenever those name more passages than fit, also when the words are
  metadata, such as an author and a year in a paper's query ("johnson 2016"
  in eval science-mimic3-cohort-size): a page with a long reference list
  would fill the share with the author line, the dates and the references,
  and an abstract that repeats only the title's words stays out. on
  nature's mimic-iii page the 5 passages fit (2026-11-28), so the eval
  holds; ranking the leftover words first and the whole query second does
  not lift such an abstract either, since it names no leftover word. how:
  tell metadata words (a year, a name the hit's author field carries) from
  content words before the titles are subtracted.
- research: start a page's replacement as soon as that page fails, not
  after the whole first fetch_many: in the eval run the 412 and 204 pages
  failed within a second while one page's rescue chain ran 77 s, and their
  replacements waited for it. how: read the first round page by page
  through fetch_mod.fetch with research's own concurrency and its one host
  at a time queue (or give fetch_many an on-done hook), and start the next
  spare when a page comes back with an error; keep the one-each bound and
  the REFOCUS_WAIT_S reserve.
- research: pass over spares from a site whose page just failed with a
  wall: a site that walls one page usually walls the next (dxy.cn/53111673
  after dxy's captcha), so that replacement is likely a wasted read. how:
  before pairing, drop the spares whose _site is among the failed pages'
  sites, as per_site drops them, with the reason in their skipped lines.
- research's token-sized share drops the passages a chinese or korean page
  is read for: `research._sized` gives a page the token cost of a
  6000-character english share (text.chars_for), so at read=4 the
  5,936-character 52audio teardown of eval obscure-redmi-buds4pro-teardown
  got about 1,880 characters and the 4,846-character clien post of
  obscure-clien-r-engine-washer 1,995, and focus 'auto' kept 3 of their 11
  and 9 passages. ranked by the query's words, the passages with the facts
  asked for came after those that repeat more of them: the SoC and the cell
  (8th and 9th under the query that names no fact, the cell 10th under the
  other) and the reassembly step (7th). both cases failed in the runs of
  2026-11-25 07:43 and 2026-11-27, and passed at the flat share in the run
  of 2026-11-25 04:08, which gave the 52audio page 10 of its 11 passages
  and the clien post all 9. how: size the share in `_sized` by the reply's
  budget in tokens, PAGES_BUDGET_CHARS split over the pages read, with the
  6000 characters kept as the cap, so a short page in a dense script comes
  whole while few pages are read and the pages together still cost no more
  tokens than PAGES_BUDGET_CHARS of english. at read=4 that is 4,875 tokens
  a page, and both pages fit whole (worked out from the measured shares,
  not run); the cost is that such a page takes up to four times the tokens
  of an english one when few pages are read. test it with a 4,000-character
  chinese page that comes whole among four pages and is cut among 13, and
  run the evals before and after it.
- research reads each search's hits in the engines' order, at most per_site
  from one site, so a site's reference page that ranks below its short
  pages is not read: in eval dev-curl-retry-all-errors the search limited
  to curl.se put curl.se/docs/manpage.html, whose --retry-all-errors entry
  holds both 'combine with --fail' and 'Added in 7.71.0', 4th in four runs
  from 2026-11-25 to 2026-11-28 (7th in a live check), behind cvssource's
  retry.md, CURLINFO_RETRY_AFTER.html and optionswhen.html. read=3 took the
  first two of them and everything.curl.dev's retry.html; the three came
  whole, 5,748 characters against shares of 18,000, and per_site=2 keeps a
  larger read from the man page too. how: while the pages read leave a
  whole share unused, read the next hit of each search limited to sites,
  past per_site, one round at a time within the call's deadline, each such
  page with a note that says why it was read; in those four runs that reads
  optionswhen.html and then the man page (worked out from the saved
  replies, not run; at 7th place it is not reached). these reads add pages
  and take no other search's place, unlike reading such a search past
  per_site in place of the other searches' pages, which read the trap of
  general-de-geg-2023-bgbl (docs/knowledge.md, "per_site caps every
  search"). test it with a site search whose first two hits are short pages
  and whose fourth holds the focus words, and run the evals before and
  after it.
- search summary: the hits the escalation steps' filters leave out (deep,
  browser, searxng) and the engines that ignored site: show only in each
  engine's status. the summary's "N hits left out by the site and file
  type filters (see engines)" counts the search's own engines only, and
  the salt case's nta.go.jp drop happened in the deep step. how: _deep_step
  needs its sub-searches' filter count and ignoring engines, through a
  field on SearchReply (models.py) or search() returning them next to the
  reply; the browser and searxng steps add theirs from their _enforced
  calls.
- escalation: an engine whose every resolved hit was off the sites it was
  sent still counts as answered, so a search where only that engine
  answered ends empty without the deep step, and its next calls suggest the
  deep set. site engines treat "no hit on the sites" as SiteIgnored already
  and let another carrier take the query. how: let _enforced report that
  it dropped all of an engine's hits for an ignored operator, and have
  _escalation count that engine as failed.
- a difficulty-6 anubis toll keeps the gil busy for about 50 s in a worker
  thread (`anubis.solve`): solve it in a child process.
- brave answered 429 even to searches 45 to 90 s apart (2026-11-24, in
  config.example.py), so its 15 s in `ENGINE_GAPS` is only a floor: pacing
  that adapts per engine (gap 18).
- kinopoisk.ru film pages redirect to `sso.passport.yandex.ru/push`, a
  javascript page, and read as "no readable text" (2026-10-05). no route
  yet: `inspect` a film page for the api it loads its data from.
- not checked yet: reddit search through redlib's search page, and
  gitflic.ru (a russian code host) as an engine or a site engine.
- a read whose time a caller lowered names the wrong setting: research,
  sitesearch/run.py and papers lower FETCH_DEADLINE_S through `with_limits`,
  and fetch's timeout message still says "within 40s (FETCH_DEADLINE_S)"
  while FETCH_DEADLINE_S is 120. papers.py rewrites its own message
  (`_article_read`, a workaround); the fix is for `with_limits` to carry the
  name of the limit it applied, and fetch to name that one (2026-11-28).

## tools

- paper: CORE's keyless api answers 10 requests per window per address
  (x-ratelimit-limit 10, seen 2026-11-25). paper asks it once per paper;
  read `x-ratelimit-remaining` and rest it before the 429 when a batch of
  papers runs.
- paper and fetch's open copy decide "paywalled" by length
  (papers.FULL_TEXT_MIN_CHARS 8,000, PAYWALL_MAX_CHARS 30,000, a shortcut
  in the code): a short letter can read as an abstract. replace it with a
  structural check (methods, references, sections) when short papers are
  reported as abstracts.
- pub2web's own full text: a shell (eurosurveillance, annual reviews) names
  its article's fragment in #itemFullTextId's data-fullTexturl
  (`/deliver/fulltext/<journal>/<vol>/<issue>/<file>.html?itemId=/content/<doi>&mimeType=html&fmt=ahah`,
  signed by its docserver), and each table sits at
  `/content/table/<doi>.tN` (seen 2026-11-28). for
  10.2807/1560-7917.ES.2020.25.3.2000045 a plain get of the fragment
  returned table 1's caption but not its rows, and a plain get of .t1 the E
  gene rows. why: fetch could read the publisher's html directly, tables
  included, without the open-copy detour, also for a paper with no open
  copy, which needs the browser now (route='browser' renders the article
  with table 1 inline, camoufox, seen live 2026-11-28). how: a site reader
  in weltsuche/sites/ for pub2web hosts that reads the page, follows
  data-fullTexturl on the same host and session, puts each table's
  /content/table/ answer in place of its link, and falls back to the open
  copy. not built yet because openalex names eurosurveillance's own pdf as
  best_oa_location.
- paper and fetch's open copy wait for all three registries at once
  (`asyncio.gather` over crossref, openalex and europe pmc in
  `papers.resolve`): on 2026-11-28 (a fetch of the eurosurveillance article
  address) europe pmc's metadata search used its whole 25 s timeout, so the
  open copy came 25 s after openalex had named it, and in research
  (`FETCH_MANY_DEADLINE_S`) that leaves the open copies little time. how:
  go on with openalex's open locations as soon as it answers and wait for
  europe pmc only for the pmcid it adds, or give its metadata request a
  shorter timeout inside open_copy, where only that pmcid matters.
- `papers.PUBLISHERS` names eurosurveillance.org of the pub2web journals
  (annualreviews.org is in it as a publisher), so the others get the open
  copy through a doi link only, not when a search hit links their article
  page. a web search for the placeholder lines ("Full text loading..." with
  "Article metrics loading", 2026-11-28) found them on
  microbiologyresearch.org, benthamdirect.com, aup-online.com,
  intellectdiscover.com, brepolsonline.net and publicationsncte.org. how:
  add each host once a raw read shows the line, with one wants_copy test
  per host.
- paper: a script shell (`papers.SCRIPT_LOADED`) with no open copy anywhere
  else ends in "no legally open full text found", while fetch's open copy
  reads such a page through the browser (2026-11-28). how:
  `papers.resolve` takes the browser's render of the article page as its
  last route, judged by `paywalled` as the article page is.
- fetch's open copy: a search that found nothing because a registry or a
  route failed for a reason that may pass (http 429, a server error, a
  network error) is cached for a day like a definite none; only a deadline
  cut and a script shell come back partial (2026-11-28). how: mark the page
  partial when such a failure is in `tried` or in the metadata notes.
- http_request and the engines' requests through net.Http do not answer
  google's consent page: net.toll_html reads a page for tolls only up to
  TOLL_MAX_BYTES (256 kb), and the page is 650 to 880 kb, so
  net._pass_tolls never sees it; flights and maps pay it themselves
  (maps._past_consent), fetch through its 1 mb gate. how: let
  net.toll_html read pages on consent.google.* up to fetch's
  GATE_MAX_BYTES, and have engines/google.py send CONSENT_COOKIES only
  while the session holds no SOCS of its own, as maps._google_get does, or
  the answer's SOCS is shadowed and the toll reads as refused.
- fetch sees google's /c/o consent page (877 kb) only while it stays under
  GATE_MAX_BYTES (1 mb); if google's page grows past that, fetch reads it
  as the page again. how: let fetch._gate_html take pages on the consent
  host past GATE_MAX_BYTES, or raise the cap for that host only.
- camoufox's first download is about 1.3 gb and takes 2,587,913,401 bytes
  on disk (under `%LOCALAPPDATA%\camoufox`, measured 2026-11-27), which
  `browser.DOWNLOAD_WAIT_S` (90 s) cannot cover: the first read that needs
  the browser answers "still downloading". open: a longer wait or a
  progress note in the reply, and the install moved into the data folder by
  setting `camoufox.pkgman.INSTALL_DIR` before the first launch (whether
  every camoufox code path reads it at call time is unverified).
- a lighter javascript renderer than camoufox for pages without a wall:
  servo-fetch and Obscura measured on windows 2026-11-25 (gap 31a), neither
  added; if memory becomes the limit, wire Obscura over CDP behind a config
  switch, or run Lightpanda through wsl2 or docker.
- fetch_many counts only the pages without their own `max_chars` against
  its reply limit (`FETCH_MANY_REPLY_MAX_CHARS`, 64,000): ten long pages
  asked with `max_chars` 20,000 each made a reply of 202,521 characters in
  an offline run on 2026-11-27 (51,001 without `max_chars`), and claude
  code saves such a reply to a file instead of showing it (found in the
  review of 2026-10-05). cut the explicit sizes in proportion when the
  measured reply passes the limit, and say so in each page's note (gap 16).
- inspect's heavier half (gap 12): a capture store with HAR files,
  `http_request(from_capture=...)`, websocket frames, `search=` that types
  into the page's search box.
- a separate reverse-engineering mcp built from existing servers, to which
  weltsuche hands its evidence (gap 15).

## shops

- ebay.com and ebay.de walled this client on every route on 2026-11-25
  (curl under every profile, curl with the browser's cookies, then the
  browser's own render). retry on a rested ip before changing the routes.
  akamai answers 403 once it distrusts a client, and a way past it would
  need its sensor script, which a plain client cannot run (2026-10-03).
- ebay's "fewer words" cards after a search without exact matches may be
  read as hits (unverified, no such page saved): save one under
  `tests/pages/ebay/` and test the parser against it.
- amazon rests per store (`amazon:amazon.de`), but dorks.py and files.py
  plan their requests against one `amazon` breaker: give their planning the
  per-store breaker too, so a walled amazon.de does not skip amazon.com.
- airbnb's hand-over behind another toll: net.Http.request should follow a
  self-submitting form to the hosts its caller names (airbnb.HOSTS) by
  sending the same request there. today a refresh or an akamai page in
  front of the hand-over makes net refuse the hand-over as a block, and the
  engine rests an hour; any other toll costs one request more (the shortcut
  comment in engines/airbnb.load; shown by an offline run 2026-11-27, not
  seen live). how: a `hand_over` argument to Http.request
  (`hand_over=airbnb.HOSTS`), passed through _request_once to _pass_tolls,
  where an AUTO_FORM whose action is on another site and whose host
  fullmatches it is answered by sending the same request (method, path,
  query, params) to that host at once, without posting the form, so no
  cookies ride a form to another site; every other cross-site form stays
  the Blocked that tolls._submit raises. engines/airbnb.load then shrinks
  to one http.get with `hand_over=HOSTS` and loses its shortcut comment,
  and the refresh case of
  test_airbnb_asks_once_without_a_hand_over_and_has_other_tolls_paid
  (tests/test_engines_shops.py) expects two sends, not three.
- airbnb.parse: the fields other than the price breakdown (primaryLine,
  the listing name, mapPrimaryLine, badges, title, the base64 listing id)
  raise AttributeError or TypeError on a drifted shape, such as a string
  where an object belongs, and the whole search then fails as "internal
  error, a weltsuche bug". how: check each field with isinstance as
  _stay_line does, or skip the result that drifted.

## tests and evals

- engines without a parser test (traced on 2026-11-27: the engine
  functions the suite enters without tests/test_fuzz.py): arxiv, bing,
  codeberg, crates, csdn, daum, github, github_code, gitlab, hackernews,
  juejin, marginalia, npm, pubmed, qiita, semanticscholar, seznam, so360,
  stackexchange, startpage, v2ex, yandex and zenn. naver_blog's only one
  reads a capture in the gitignored tests/fixtures/ and skips on every
  other clone. one small test each, against a scrubbed answer under
  `tests/pages/<engine>/` or one written in the test, like duckduckgo's and
  yahoo's in tests/test_engines_web.py.
- no item title in tests/pages/bing_news/search.xml has a letter outside
  ascii, so how the parser decodes one is not under test (2026-11-27; its
  copyright line is edited by hand). recapture it from bing
  news rss for a german or french query (setlang=de with cc=DE, or
  setlang=fr with cc=FR), saved as the answer's bytes and scrubbed like the
  other fixtures: one live request.
- no ci yet: run `uv run --frozen pytest -q` on push for windows and linux.
- run the 66 eval cases and fix what fails.

## code

- module constants that could be config keys: suggest.py's
  ALPHABET_DEADLINE_S and ENGINE_DEADLINE_S, repo/limits.py's
  REPO_DEADLINE_S, DOWNLOAD_DEADLINE_S, GREP_DEADLINE_S and PDF_DEADLINE_S.
- one shared helper for the "internal X ... (a weltsuche bug)" message:
  56 copies of it in weltsuche/ (2026-11-25), each worded by hand.
- 99 `# noqa` comments (94 in weltsuche/, 5 in tests/ and evals/, counted
  2026-11-27) and no linter configured in pyproject.toml: pick a linter
  and its rules, then keep the comments it needs and drop the rest.
- redirect following is written three times: projects._http,
  repo/transport._send and net.navigate. one helper in net.py, with its hop
  vetting, for all three.
- text.py as the home of INVISIBLE_CHARS and CONTROL_CHARS: they live in
  projects.py (sitesearch/platforms.py and sitesearch/run.py import them
  from there), and fetch.py (`_CONTROL`) and dorks.py (`_INVISIBLE`) keep
  tables of their own.
- the engines' browser_url rebuilds the query dict their search() builds:
  build it once and pass it to both.
- state.py keeps breakers, spacing and the cache in json files under a
  file lock; consider sqlite (one file, transactions across processes).

## docs and release

- a licence is not chosen yet; pick one before the repository goes public.
- push to github after `gh auth login`.
