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
- raw fallback: when an engine's parser finds nothing usable, return an
  excerpt of the raw page (EngineStatus.raw, Page.raw_excerpt), so the
  model can still read it.
- escalation: a search on which every engine failed asks the `deep` set,
  then the browser route.
- verticals as engines and sets: google news and bing news rss, youtube
  search (innertube), bing images, google books, open library (gaps 8, 22
  and 25).
- engines read their answers themselves (check=False), and net.Http
  rotates browser profiles only for check=True callers: rotate on an
  engine's wall too.
- duckduckgo answered "no div.result on a full page" for some queries
  (2026-11-24): find out whether its markup changed or an anomaly page is
  misread.
- yahoo: search.yahoo.com's empty results page reads as a parse error,
  de.search.yahoo.com's as "no results".
- archive.today: archive.ph did not resolve through every resolver
  (2026-11-24); look the archive names up over dns-over-https when the
  system resolver fails (gap 2).
- wayback picks the newest snapshot; for a host that died long ago it can be
  a javascript placeholder (home.netscape.com newsrelease558 of 2021: 106
  characters, "Will be right back..."; eval run 2026-11-25). when the
  newest copy is thin, try the oldest ones around the page's own time.
- eval run 2026-11-25: 48 of 66 (73%), smoke 20 of 20. most failures had
  every web engine resting at once (startpage captcha, duckduckgo anomaly,
  brave 429, yahoo closing connections) after a day of live runs; rerun
  on a rested ip before judging the cases.
- text.visible_text is quadratic for deeply nested inline elements: 20,000
  nested spans took 31 s (measured 2026-11-24).

## tools

- `inspect`: capture the xhr and fetch json calls of a page in the browser
  and replay them through http_request (gap 12).
- a lighter javascript renderer than camoufox for pages without a wall:
  servo-fetch and Obscura measured on windows 2026-11-25 (gap 31a), neither
  added; if memory becomes the limit, wire Obscura over CDP behind a config
  switch, or run Lightpanda through wsl2 or docker.
- a separate reverse-engineering mcp built from existing servers, to which
  weltsuche hands its evidence (gap 15).

## shops

- a geizhals engine, live checks of kleinanzeigen and airbnb, and
  tests/test_shops.py.
- amazon.fr answered its 503 refusal page after the akamai toll was paid
  and accepted, and showed the same page to the real browser; amazon.de
  answered 503 as well (2026-11-24). read prices through price comparison
  sites (geizhals, idealo) and archived product pages.
- ebay.com answered the cookie-harvested curl session with its
  /splashui/challenge interstitial (2026-11-24): run the browser harvest on
  ebay.com itself, as for ebay.de.

## tests and evals

- fuzz tests: random input to every parser; nothing may raise or hang.
- the tests are grouped by when they were written (test_fixes.py,
  test_review_*.py, test_*_salvage.py): regroup them by module.
- no ci yet: run `uv run --frozen pytest -q` on push for windows and linux.
- run the 66 eval cases and fix what fails.

## code

- module constants that could be config keys: suggest.py's
  ALPHABET_DEADLINE_S and ENGINE_DEADLINE_S, repo.py's REPO_DEADLINE_S,
  DOWNLOAD_DEADLINE_S, GREP_DEADLINE_S and PDF_DEADLINE_S.
- split the three largest modules into packages: repo.py (4,277 lines: the
  git wire protocol, the pack reader, the archive readers, the grep worker),
  sitesearch.py (3,560) and sites.py (3,139), measured 2026-11-25.
- one shared helper for the "internal X ... (a weltsuche bug)" message:
  56 copies of it in weltsuche/ (2026-11-25), each worded by hand.
- 94 `# noqa` comments (90 in weltsuche/, 4 in tests/ and evals/) and no
  linter configured in pyproject.toml: pick a linter and its rules, then
  keep the comments it needs and drop the rest.
- redirect following is written three times: projects._http, repo._send
  and net.navigate. one helper in net.py, with its hop vetting, for all
  three.
- text.py as the home of INVISIBLE_CHARS and CONTROL_CHARS: they live in
  projects.py (sitesearch.py imports them from there), and fetch.py
  (`_CONTROL`) and dorks.py (`_INVISIBLE`) keep tables of their own.
- the engines' browser_url rebuilds the query dict their search() builds
  (11 engines have one): build it once and pass it to both.
- state.py keeps breakers, spacing and the cache in json files under a
  file lock; consider sqlite (one file, transactions across processes).

## docs and release

- topic skills as separate plugin skills: files, travel, shopping,
  projects, social.
- a licence is not chosen yet; pick one before the repository goes public.
- push to github after `gh auth login`.
