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

## picked after the audit of 2026-12-08

- whether switching "torrents and onion" in /config restarts the server
  with the new value. checked 2026-12-09: claude code passes the option as
  `TORRENTS_AND_ONION=true` (pluginConfigs `weltsuche@inline` in a `--settings`
  file, a `claude -p --plugin-dir` run), and with it engines_status (detail
  engines) lists no "off: " entry, 7 without it. how: switch it in /config
  in an interactive session, then engines_status with detail engines.

## search and reading

- the stalls (2026-11-29 to 11-30, 14 to 34 minutes, the last one 22:44 to
  23:13 on 11-30 in a research (now search with read) call): two replays of that call's pages ran
  through in 46 and 55 s. since 2026-11-30 a call answers at its deadline
  whatever its work does, and the heartbeat writes every thread's stack to
  weltsuche.log after 30 s of standstill. next: read those stacks after the
  next stall and fix the wait they show.
- google's search element answered "unusual traffic from your network"
  (its 429) during the evals of 2026-11-30, while startpage, duckduckgo,
  yandex and brave refused the same address. measure how many searches
  an hour it takes on its own, and set its GAP_S from that.
- brave's /go/v1/ links resolved in fetch (referer and a.destination) were
  checked offline only: brave held this address behind its captcha.

- call times, measured live (2026-11-30): the 110 s bound, the shorter
  rescue chain and research's 45 s a page were checked offline only. run
  the evals (`evals/run.py`) and read the `call <tool>: Ns` lines in
  weltsuche.log: research's p50 and p90 against 84 s and 134 s, how often
  a profile rescue still wins, how often the early reader wins.
- pages of one host in fetch and in search with read wait for each other (17 s
  median against 3.7 s mixed, 2026-11-30). research could read a spare of
  another host while one host's queue is long, without less spacing.

- tor on linux and macos, a real run (offline checks done 2026-11-28,
  docs/knowledge.md section 6): `python -m weltsuche --data <dir> call
  search '{"query": "privacy guide", "engines": ["onion"]}'` must download
  and unpack the bundle, leave tor/16.0.3/tor/tor at mode 0700, show tor's
  "running on Linux/Darwin" and "bootstrapped in" in weltsuche.log
  (LOG_LEVEL DEBUG), and get answers. linux: `LD_LIBRARY_PATH=<data>/tor/16.0.3/tor
  ldd <that>/tor` resolves the bundle's libevent, libssl and libcrypto and
  the system's libz; musl systems (alpine) cannot run it. macos: `otool -L`
  shows @executable_path/libevent-2.1.7.dylib, `codesign -dv` (arm64) shows
  adhoc,linker-signed, `xattr -l` shows no quarantine. after `kill -9` of
  weltsuche, tor is gone at once on linux (PR_SET_PDEATHSIG) and within
  15 s on macos (log: "Owning controller process has vanished").
- ocr misreads about 4 % of the meiji type on the 1907 spread from the
  national diet library (pid 888727, 26 vertical columns read in order): 33
  of 814 characters at PAGE_SIDE 1600, 32 at 2000 and 33 at 2400 (rapidocr's
  cap of 2000 raised for it), so PAGE_SIDE stays 1600 (measured 2026-11-29).
  among the misread: き, こ, the repetition mark 〳〵, 癪, 團 and 眼. how:
  measure ndlocr-lite (github.com/ndl-lab/ndlocr-lite, cc by 4.0) on the
  same spread.
- pp-ocrv6 tiny, measured 2026-11-28 against the small models: 2.3 to 3.3
  times less cpu and as good on clean renders, but twice the errors on a
  real scan (a 1925 us patent: 8.6 % against 4.4 %), so small stays. how:
  weigh tiny again only for pdfs whose text layer is broken but whose pages
  render clean.
- numbers' pre-bnc pop-ups show their index (2026-11-29); no pre-bnc file
  with a pop-up was at hand (numbers-parser's pre-bnc.numbers holds one text
  cell). how: find such a file, see which list (multipleChoiceListFormatTable,
  DataStore field 16) the index points into. also unchecked: a grey-only iw44
  picture (major & 0x80), decoded as 127 - y after djvulibre, met in no file.
- other legacy hindi fonts stay garbage: kruti dev 011, the chanakya and
  bhaskar newspaper layouts ("âÚU·¤æÚU" for सरकार), renamed fonts like
  ilovepdf's "CIDFont+F1"; a form's own legacy font is found only when the
  page's resources name one too; codes no real pdf showed follow sil's maps
  unchecked (walkman ‘ ’ Ä • Þ; kruti “ ”) (2026-11-29). how: one table per
  layout, checked against pdfium's rendered glyphs. left 2026-11-30: no pdf
  set in these fonts was found to check against (kruti dev 011 forbids
  embedding, so word writes it as bitmaps).
- gdelt is in no engine set since 2026-11-28 (4 of 4 searches 60 s apart got
  http 429) and is asked by name only. left: whether a year's timespan
  reaches past three months. how: one search with time=year on a day it
  answers.
- google's consent page through net.Http (http_request and the engines)
  was tested offline only (2026-11-28). how: from an EU exit ip, one search
  of the google engine should log "paid a google_consent toll" in
  weltsuche.log, and the next search send no CONSENT_COOKIES.
- google scholar is not checked: it answered the test client 429 in the
  sweeps of 2026-11-24 (landscape gap 6), and on 2026-11-28 the web engines
  were held back. how: at most three plain GETs of a results page on a day
  the web engines may be asked, then decide.
- doaj (open-access journals) is not an engine: on 8 queries labelled by
  hand its top 5 held 13 of 40 on-topic articles (precision 0.33, about 0.40
  when lenient; 2026-11-28). how: revisit only with a topic filter, as
  crossref's, that holds up on those queries (docs/knowledge.md section 3).
- crates.io, after the two lists built on 2026-11-29: (1) crates that name
  one query word and say the other differently are left out (papaya
  "hash-table" for "concurrent hashmap", askama without "engine", bcrypt
  "hash" for "hashing", hyper without "client"). letting in a crate that
  matches any one word found 61 labelled crates in the top 5 of 40 queries
  against 59, but put wry, egui and socket2 in and pushed salvo and pom
  out. how: label a fresh batch first, then try stemming the query word or
  a lower DOMINANT. (2) relevance-list crates naming no query word rise
  when sorted by downloads (hyperfine 4th to 20th on "benchmark"). putting
  them last measured +1 on 8 queries and 0 on 24, but may sink a crate
  found only through its keywords (ratatui for "tui"). how: the same fresh
  batch, with cases found through keywords alone. find_projects' crates source (projects.py
  _src_crates) still uses relevance alone, and the `keywords` it reads are
  null in crates.io's lists.
- brave may follow !bangs as duckduckgo does (not checked, 2026-11-28). how,
  on a day the web engines may be asked: `uv run --frozen python -m
  weltsuche --data <empty folder> --debug search "!w erdafitinib" --engines
  brave`, then `\usepackage latex error`; if weltsuche.log shows a final url
  off search.brave.com, quote bangs in engines/brave.py as
  duckduckgo.literal does.
- chembl orders a disease's drugs within one phase by drugind_id, after the
  ones its molecule search found, so "type 2 diabetes" has ticagrelor and
  omega-3 among its first ten (2026-11-29). ranking them by their
  indication_refs cost 162 kb for its 52 approved rows (measured), so it
  was not built. on 2026-11-30 no lighter request turned up: `only` with
  indication_refs.ref_type, indication_refs__ref_type or
  indication_refs.ref_id returns the whole refs (159,044 bytes each, as
  plain indication_refs), parent_molecule_chembl_id alone 4,467, and the
  api sends it without compression (no content-encoding). how: rank by
  indication_refs once a request that carries less of the rows is found.
- ncbi_gene gives no drug's target genes (FGFR3 for erdafitinib, TNF for
  adalimumab) since it keeps genes the query names (2026-11-28). not taken
  (2026-11-29): chembl, iuphar and opentargets carry those genes in the
  medical set (dgidb too in pharmacology), so ncbi_gene would list them a
  second time. revisit if a set without those engines needs them.
- paper's openalex lookups go on in their own queue while the engine rests
  for a search-only limit since 2026-11-28 (a lookup costs no credits,
  measured). how: on a day the engine rests for heavy load, grep a research
  call's weltsuche.log for api.openalex.org/works/doi and for rests of
  fetch:api.openalex.org.

- bluesky threads and x conversations are read without research's lead
  (github issues have it since 2026-11-30). how: a shape for each in
  research._thread_shape, keyed on where its reader's text ends the post.
- research's lead finds a thread's opening post and a q&a page's answers by
  the reader's text format (four layouts, tests/test_threads.py pins them);
  the readers could hand back those offsets on the page instead (review
  2026-11-29).

## tools

- aria2c's own requests are vetted once, before they start: the http
  address by `net.vet_url`, a magnet's trackers (`tr=`) by
  `downloads._vetted_trackers`. not vetted (review 2026-12-05): a redirect
  aria2c follows, a name that resolves to a local address when aria2c asks
  (dns rebinding), the trackers inside a .torrent file and the peers a
  tracker or the dht names. the fix is a local http proxy in weltsuche that
  vets every connect as fetch's hops do (`--all-proxy`, which http and
  https trackers take too; a udp tracker cannot go through it), plus
  `--bt-exclude-tracker=*` and the vetted announce list of a .torrent read
  by weltsuche itself. peers stay out of reach: bittorrent connects to
  whatever the swarm names, which is why torrents never go through tor.
- camoufox's first download is about 1.3 gb and takes 2,587,913,401 bytes
  on disk (under `%LOCALAPPDATA%\camoufox`, measured 2026-11-27). since
  2026-11-28 a read that needs the browser waits only while the download's
  pace says it ends in time, and the reply and engines_status show how far
  it got. the install stays out of the data folder: camoufox 0.5.9 binds
  its folder at import (multiversion.py, utils.py, `__main__.py`,
  geolocation.py), and `remove_incompatible_data` deletes that folder when
  it holds files but no `.0.5_FLAG` (read 2026-11-28). how, if the space
  matters: a folder of its own, changed in every module that binds it
  before camoufox is first imported, checked on a fresh install.
- a lighter javascript renderer than camoufox for pages without a wall:
  servo-fetch and Obscura measured on windows 2026-11-25 (gap 31a), neither
  added; if memory becomes the limit, wire Obscura over CDP behind a config
  switch, or run Lightpanda through wsl2 or docker.
- paper's author-copy route (a search for the exact title as a pdf) was
  checked against wikipedia's search only, the web engines being held back
  (2026-11-28). how: `uv run --frozen python -m weltsuche --data <folder>
  call paper '{"id_or_url": "10.2174/1381612825666190716110919"}'` with the
  default engines, which had no open and no shadow copy that day, and read
  the "author copy (search)" lines in `tried`.
- gap 12 (docs/landscape.md), whose rescue capture, `page_fetch` and
  endpoint summary were built on 2026-11-28 and its script scan and
  storage_state import on 2026-11-29: not worked out are eventsource
  streams and the json of other resource types, and patches inside a json
  array, which rfc 7396 replaces whole.
- live check of `inspect(url, scripts=true)` with a real camoufox render
  (not run 2026-11-29). since the second security review (2026-11-29) the
  scan reads Rendered.html after the render and never fetches the page
  itself, but it still asks for the page's scripts over curl; better: tap
  the browser's own script responses (no extra requests, lazily loaded
  chunks too). scan
  results are not kept in the capture (`inspect(capture=id)` does not list
  them). jsluice's sinks not read: location assignment, window.open, string
  fragments joined across +, EventSource and WebSocket urls. sitesearch
  could use own_script's rule for a site's name under another suffix; it
  stays on the registrable domain. the timing at SCRIPT_GAP_S 0.5 s is not
  measured.
- scriptscan matches in chunks of SCAN_CHUNK starting places since
  2026-11-30: a match whose attempt reads past SCAN_OVERLAP (8,192)
  characters from its window's last start (a longer whitespace run or
  next.js chunk list) may be lost. how: widen the overlap if a real bundle
  shows one.
- the login session (http_request's storage_state) is off unless
  `LOGIN_IMPORT = True`. two security reviews found holes that were fixed,
  and the code was reworked to one rule (a login session sends to its
  login's sites alone, pays no toll, warms up nowhere); a third review on
  2026-12-01 found six more (a login imported under a waiting call, tokens
  and codes shown, any file readable, {cookie:NAME} of the login in other
  headers, requires-python), fixed the same day. left by design or not
  built: secrets handed out under a name _SECRET_KEY misses (state,
  SAMLResponse, a token in page text) are shown; past LOGIN_MAX_SECRETS
  (100) the oldest is no longer masked in later replies; a withheld login
  secret cannot be sent back as {withheld:NAME} (how: keep them in
  _state.withheld for the session and origin); a link inside logins/ is
  followed wherever it points; echo spellings the mask
  does not know (letter escapes such as %41, javascript hex escapes,
  base64, a "+" read as a space); values with no letter or digit, or
  repeating past MASK_MAX_BORDER, masked only as written; linux autofs and
  mounted network shares not detected (how: the resolved path's file
  system type in /proc/self/mountinfo); on windows a component swapped
  between the walk and the open for a junction to a network share is
  caught after the open (GetFinalPathNameByHandleW, 2026-11-30), so the
  share was already asked (how: open each component relative to its
  folder's handle, NtCreateFile with RootDirectory); a walked path written
  with 8.3 short names is refused there, the opened file's path being the
  long one (how: GetLongPathNameW on the walked path first); GET, HEAD and
  OPTIONS (LOGIN_METHODS) can still change state on a site that serves
  actions over GET; masking at its bounds costs up to about 2.5 s of a
  reading thread a call; a login call's urls are kept out of tracebacks by
  a log record factory (request._login_record, 2026-11-30), queries only,
  as _logged writes them.
- live check owed: browser._visit's settle after a check that clears late
  (2026-11-29). how: fetch(route=browser) of an ssrn Delivery.cfm address
  from a data folder without browser-ssrn.com.json, on a day cloudflare
  checks; the notes should show the cleared challenge, then the click, then
  the pdf's text.
- live checks owed from 2026-11-28 (built and tested offline):
  `inspect(url, page_fetch=...)` and a rescue that still fails, in real
  camoufox, the capture it names listing the calls; and two weltsuche
  processes on a machine without camoufox, each fetching with route
  browser: the second shows "weltsuche process N downloads it" and never
  downloads.
- gap 15, a separate reverse-engineering mcp built from existing servers:
  not built (2026-11-29), as the evaluation of 2026-11-28 (nothing
  installed, docs/landscape.md gap 15) recommends no new mcp server now;
  mitmproxy2swagger as a command run when a spec is wanted, on inspect's
  capture.har; mitmproxy-mcp only once pypi carries 0.8.x, on python 3.13,
  per project; scrapling only if interactive chromium driving is needed.

## shops

- ebay.com and ebay.de walled this client on every route on 2026-11-25,
  and its chrome profile again on 2026-11-28 (one search each: http 403,
  1,892 and 1,894 bytes) from an ip that web engines walled that day too.
  retry on a rested ip before changing the routes. akamai answers 403 once
  it distrusts a client, and a way past it would need its sensor script,
  which a plain client cannot run (2026-10-03).
- ebay's "fewer words" cards after a search without exact matches may be
  read as hits (unverified, no such page saved): save one under
  `tests/pages/ebay/` and test the parser against it (no page could be had
  on 2026-11-28: both stores answered 403; the browser route was not
  tried).

## tests and evals

- evals/model.py records each query a model writes but not how its
  retries differ: whether a retry after a thin round changed one thing, as
  the search description asks (2026-12-09). how: per search call, diff each
  query against the closest query of the call before (words added and
  dropped, quotes, engines, lang) and count the retries that changed one.
- the parser tests of bing (its results page), yandex, marginalia and
  startpage read markup written in the test or a toll's page, since their
  pages walled the captures of 2026-11-28 (yandex's showcaptchafast,
  marginalia's wait page twice, startpage's anubis toll). how: one capture
  each on a rested ip, scrubbed as docs/knowledge.md section 7 says, in
  place of the written markup.
- naver's web test reads tests/fixtures/engines/naver-web.html, a
  gitignored capture, and skips on every other clone (2026-11-28). how: a
  scrubbed capture under tests/pages/naver/, as naver_blog has one.
- codeberg's repository search answered http 429, text/plain "Search and
  filtering is seeing a high influx of requests ... your search request will
  not be processed", to four tries over 40 minutes on 2026-11-28, while its
  `ratelimit` header showed 1996 of the address's 2000 requests left: load
  shedding. since 2026-11-30 such a search goes to codeberg's web search
  (tests/pages/codeberg/explore.html is a live capture). the api parser test
  still reads an answer written in the api's shape (_CODEBERG in
  tests/test_engines_dev.py). how: when the search answers, capture one
  through the engine's own request into tests/pages/codeberg/search.json,
  trimmed like the other dev fixtures, and read it in
  test_codeberg_reads_its_repository_search.
- github_code's parser test reads an answer written in github's documented
  shape, since a live capture needs a github login (2026-11-28). how:
  capture one where the github cli is logged in (GITHUB_AUTH "gh"),
  trimmed like the other dev fixtures.
- the ci (.github/workflows/tests.yml: `uv run --frozen pytest -q` on
  windows and linux, `uvx ruff@0.17.6 check` on linux, actions pinned to
  commits) has not run yet: it runs on the first push. fix what fails on
  linux there.

## code

- proc.py ties no child to weltsuche on macos (`proc.child_options`
  raises there, a shortcut marked in the code): tor has its own owner
  check (__OwningControllerProcess), while the grep worker and the find
  child have none, and neither have the anubis solver and the extraction
  worker, which end by their own deadline or when their stdin closes
  (2026-11-28). how: the kqueue NOTE_EXIT watcher that proc.py's shortcut
  comment names, once weltsuche runs on macos.

- disk use, what is left (2026-12-12). built, reviewed and tested on
  windows: the driver's own temp folder per process (tempdirs.py, also
  checked live: a killed server's profile was gone after the restart), the
  daily sweep of old camoufox profiles in the system temp, the shared log
  rotation, the free-space guard (`DISK_KEEP_FREE_MB`), and the sweeps of
  browse screenshots, cache .tmp files, old aria2 and tor versions, ocr
  .part files and the v1 state.json. open:
  - the cookie folder: swept at start since 2026-12-12
    (`net.sweep_cookies`). open: lock files stay on linux and macos. how:
    make `state.file_lock` check after flock that the file it locked is
    still the one at the path (fstat against stat, retry when not); then
    the sweep can delete a lock it holds. http_request's jars
    (`request*.json`, `request-browse-<id>` among them) stay until their
    last cookie expires, often a year. how, if they pile up: an age rule
    for the browse and inspect hand-offs that carry no hand-made login. a
    jar read on every request but never changed goes after 30 days and
    costs one toll page again. `state.file_lock` does not retry its open:
    when the windows sweep deletes a jar's lock in the instant a server
    opens it, that read or save is skipped with a warning, and a
    `fresh_session` that saw the jar a moment before fails with an error
    reply (reasoned, not seen). how: wrap the open in
    `state._retry_sharing`.
  - the legacy profile sweep proves profiles only from the log of its own
    data folder, and only launches that ended before that folder's
    `browser-tmp` was made. a profile from a launch logged in another data
    folder (a checkout, an inline plugin), or from a launch whose claim
    failed after browser-tmp existed, stays and shows in the "kept N"
    line. why: nothing else ties a temp profile to weltsuche. how, if it
    matters: read the other known data folders' logs the same way.
  - linux and macos are not run. macos lets a running program's file open
    for writing, so `pinned._busy` may take an older tor folder while that
    tor runs; the legacy profile sweep is windows only (`shortcut:` in
    tempdirs.sweep). how: run the tempdirs and pinned tests on a mac, and
    record which server uses which pin folder if that fails.
  - the live plugin copy (no tempdirs.py) still puts its profiles in
    the system temp: 6 profiles, about 710 mb, from 2026-12-11, all
    matched to its log. how: update it with the tested tree; the next
    sweeps then remove those 6 once they are a day idle.

## docs and release

- push to github after `gh auth login`.
