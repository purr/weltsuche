# weltsuche: what we know

maintainer notes. the readme says how to install and use weltsuche; this file
says why it works the way it does: what every engine and site does to a plain
client, what was tried and dropped, which decisions were made and why, and
the gotchas that cost time. what is still open is in [TODO.md](../TODO.md).

everything here was measured from one connection between 2026-09-27 and
2026-10-03, except where a line names a later date (section 10 holds the
facts of 2026-10 and 2026-11, section 11 those of the round of 2026-11-25
and 2026-11-26; the facts of the rounds of 2026-11-28 and 2026-11-29 stand
in the sections they belong to, each with its date). sites change; the
dates matter.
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
- first, before claude code's own WebSearch, which stays the fallback: an
  english question to WebSearch returns english, mostly us sources, and it
  cannot reach reddit at all; weltsuche's english engines rest now and then
  after rate limits, and then WebSearch covers the gap.
- depth is decided per question (the skill's depth table): quick questions stay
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
| `serve` answers `initialize`, `ping` and the list requests from `<data>/tools.json` (boot.py, standard library only) while weltsuche imports, then hands every held message to the real server; the file is keyed by the package's files (size and time), the installed packages, the command line and config.py, and rewritten (with a `tools/list_changed`) when the real server's answers differ | claude code lists a plugin's tools only if `tools/list` answers within about 2 s; weltsuche builds in 3 s idle and 60 to 117 s on a machine at 100 % cpu, so it was "pending" in all 24 `claude -p` runs and 18 sent their first search to WebSearch. with tools.json, boot answers 0.03 to 0.05 s after it starts, and 3 of 3 runs showed it "connected" with 20 tools (measured 2026-12-09). the first session after an update or a config change builds first, and tools.json is written only once a server lived long enough to finish its build | 2026-12-09 |
| fetch of several pages gives them 130,000 characters of text together (`FETCH_MANY_BUDGET_CHARS`, was 48,000) in a reply of at most 150,000 (`FETCH_MANY_REPLY_MAX_CHARS`, was 64,000); a page that search reads gets up to 12,000 (`research.PAGE_MAX_CHARS`, was 6,000) of 120,000 (`PAGES_BUDGET_CHARS`, was 78,000) | ten pages in one fetch got about 4,800 characters each and the passages evals asked for sat past 6,000 characters (section on research); the limit is the 200,000 characters every tool declares (`server.REPLY_MAX_CHARS`; claude code takes a declared value up to 500,000), and the reply stays inline under it. the cost is context: a search with read 4 now carries up to 48,000 characters of page text | 2026-12-09 |
| a search reply is cut to 198,000 characters as sent (`research.REPLY_MAX_CHARS`, under the 200,000 `server.REPLY_MAX_CHARS` declares): snippets to 280 characters first, then each search's last results down to 10, then the pages' text in proportion; the deadline salvage goes through the same cut (`research.fit`) | measured with real envelopes: 8 queries of 100 hits came to 683,000 characters, 8 of 20 with read=10 to 224,000; past the declared size claude code saves the reply to a file and shows the model a 2 kb preview. the pages are cut last because they are what read was asked for | 2026-12-09 |
| weltsuche keeps `DISK_KEEP_FREE_MB` (2000) free on its data folder's drive: the cache stores nothing below it, the browser does not start and its install does not download (`state.short_of_room`) | each place weltsuche writes has its own cap (cache 200 mb, repos 4 gb and 7 days, captures 10, the log about 10 mb), but a cap does not know how full the drive is, and a leak no cap covers (the camoufox profiles a killed server left in the system temp: 84 of them, 7.4 gb, seen on a dev machine 2026-12-10) filled it unseen. the check is the second line behind the caps, never the fix for a leak | 2026-12-10 |
| `weltsuche.log` is opened on windows with `FILE_SHARE_DELETE` and append-only access (`server.open_log`), and rotated by whichever server first finds it past 5 mb at a write (`app.SharedLog`); one backup, `weltsuche.log.1` | the old rotation ran only at start and only if the rename succeeded, which python's `open()` (no delete sharing) prevented while any other server held the file: with overlapping claude code sessions it was skipped and the log grew about 1.35 mb a day (a live data folder, 2026-11-30 to 2026-12-10). one file per process would have changed the name docs, error replies and users know. measured 2026-12-10: four processes wrote 1.1 mb into one log with a 20 kb limit and left 37 kb on disk, no line torn. on ntfs a file other servers hold open with delete sharing can be deleted but not replaced by `os.replace` (WinError 5), so the old backup is deleted first, but never while a writer without that share holds the log itself (WinError 32) | 2026-12-10 |
| the playwright driver alone gets TEMP, TMP and TMPDIR pointing at `browser-tmp/<pid>-<start>/` in the data folder (`tempdirs.claim` wraps playwright's `_transport.get_driver_env`); os.environ stays as it is | the kill-on-close job in proc.py ends node before its own cleanup runs, so 36 of 78 servers that started the browser left a 50 to 134 mb profile in the system temp (logs 2026-11-30 to 2026-12-10). a folder of its own per process, held by a lock, lets the next start remove a dead server's profile without guessing; a live check on 2026-12-12 (a fetch through the browser, the server killed hard, a restart) found the profile in that folder and gone after the restart, with no firefox left running. a sweep skips a folder that changed within the hour, because a new server makes its folder before it takes the lock. on windows the rename to `.trash-*` fails while any file inside is open, so a firefox that outlived its server keeps its profile. the daily sweep of the system temp tells camoufox's profiles from stock playwright's (`compatibility.ini` names camoufox's install folder), but nothing on disk tells weltsuche's from another camoufox program's: playwright writes no user.js for a non-persistent launch and camoufox hands the prefs over in `CAMOU_PREFS`, so prefs.js holds none of `browser.PREFS` (seen in two killed runs' profiles 2026-12-11). since 2026-12-12 it removes only what weltsuche's own log proves, see the next row. its stamp is set once the scan is through: set first, a run that ended within the scan skipped the sweep for a day (seen live 2026-12-12) | 2026-12-11 |
| the legacy sweep removes a camoufox profile from the system temp only when the data folder's log proves it weltsuche's: its birth (`st_birthtime`) lies in the window (`browser: camoufox <v> started in <s>s`, from stamp - s - 1 s to stamp + 2 s, local time) of a launch that was its process's last and was followed by no `weltsuche stopped` of that pid, and that ended before `browser-tmp` was made (`tempdirs._legacy_until`: its birth, or now while it is missing); and no more firefox profiles were born in that stretch of overlapping windows than such launches were logged (`tempdirs.proven_births`). the rest stay and are counted in one info line | without this the sweep took any camoufox user's dead temp profile. playwright removes a profile when its browser closes, so only a launch whose process died with it live can have left one: an earlier launch of the same pid was closed before the next, and a clean stop closed the last (in the plugin log of 2026-12-12 this leaves 43 of 85 windows). a launch after browser-tmp was made claimed it (browser.py calls claim before the launch clock starts), so its window could only prove a stranger's profile; the window's end is compared, as its start lies 1 to 2 s before the real start. browser.py starts the clock before camoufox's gpu probe, so the probe and the launch both fall inside the logged length. measured 2026-12-12: a launch with the gpu probe makes 2 profiles (the probe's own close removes its one), a cached one makes 1; profiles were born 1.6 s or more after the window start and 0.99 s or more before the stamp's next second (5 launches here, 6 in a live log), so 1 s of slack covers the 1 s stamp resolution. a read-only run against a real temp folder proved all 6 profiles there from the plugin log and none from two other data folders' logs. only the last 64 mb of each log are read | 2026-12-12 |
| at start a thread sweeps `cookies/` (`net.sweep_cookies`): a jar whose cookies have all expired goes; a jar nothing wrote for 30 days (`JAR_IDLE_S`) goes unless it is http_request's (`request*`, browse's and inspect's hand-offs included); `browser-identity.json` stays; `.tmp-*.json` go after an hour; the `.lock` of a gone jar goes on windows only. fresh_session takes no lock for a jar that does not exist | the folder only grew: 1322 files in 15 days on a live data folder, a jar and a lock per session or site, expired cookies dropped only on a write. fresh_session's `file_lock` on a jar never written created a lone `.lock` each time. a dry run on a copy removed 82 expired jars and 378 lone locks (1322 to 862 files). 200 of its 289 browser jars hold a session cookie (-1) that never expires, so only the age rule bounds them; browser jars keep playwright's float expiries, which the sweep reads as times. request jars may hold a hand-made login (password logins and storage_state never reach disk), so they wait for their last cookie, a median of 359 days out. a jar goes under its lock taken without waiting (`tempdirs.Lock`, which fails while another process holds `state.file_lock`) and is judged again under it, so a jar renewed after the listing stays. on windows deleting a lock file another process holds fails with winerror 32 (probed 2026-12-12), so a lone lock is deleted only when nobody has it open; on posix the unlink succeeds under a waiter, which would then share the lock with a newcomer, so posix keeps them. measured on 1500 files: first sweep 1.4 s, then 72 ms | 2026-12-12 |
| an older pin's folder (`aria2/<version>`, `tor/<version>`) is removed only when every file in it opens for writing (`pinned._busy`), and it is moved to `.trash-<pid>-<version>` before `rmtree`; tor checks its exe again before each start and fetches its own pin when the folder is gone | the rename test does not work for a running program on windows. measured 2026-12-11: with a copied PING.EXE running from the folder, `os.rename` of the folder succeeded while `os.open(exe, O_RDWR)` failed with errno 13. linux refuses the write too (ETXTBSY); macos allows it, so there a running old tor's folder can go (not run on linux or macos). an older server whose tor idled while a newer pin's sweep ran kept the removed exe until this recheck | 2026-12-11 |
| screenshots are named `<pid>-<session>-<n>.png`, and a start removes those whose pid no longer runs (`browse.clear_shots`), pid-less older names after a day | a killed server never reaches `_end` or `close_all`, and a crash dropped the session's only list of its screenshots (browse `_failed`). servers share `browse/`, so the pid or the age decides, never the folder alone. 36 of 78 browser-starting servers ended without their shutdown code (logs 2026-11-30 to 2026-12-10) | 2026-12-11 |
| the json store of STATE_VERSION 1 (`state.json`, `state.json.lock`) is unlinked after the first successful `state.db` connect, the lock first, and only when `state.json` parses to an object with `version` 1 and no key but `version` and `engines` (what `models.StateFile` wrote); a lock with no `state.json` goes only while it is empty, as `file_lock` never writes to it | version 2 only renamed the suffix, so the dead file stayed (40 kb in a live data folder, 2026-12-10). grep on 2026-12-11: no code in the tree or the live copy reads it. `--data` may name any folder, and `state.json` is the usual name of a playwright storage-state login file: an unchecked unlink deleted one in a probe (2026-12-11). on windows a lock an old weltsuche still holds makes the unlink fail, and both stay until a later start; on posix the unlink goes through, and a version 1 process still running there loses its breakers | 2026-12-11 |
| temp leftovers of killed writes go after an hour (`state.STALE_TMP_S`): cache `.tmp-*.json` at trim, pinned `.part`/`.unpack-*`, ocr `.<model>.<pid>.part` | the same rule as repo prune and captures. a live write changes its file within seconds (model and archive downloads took 2 to 3 s, 2026-11-28), and each sweep checks `own_child`, so it never follows a link or junction out of its folder. pinned and ocr sweep before a download as well, and the cache trim lists its folder once: a server killed mid-download (36 of 78 in the logs) otherwise kept one `.part` per attempt until some later download got through, and a second glob took 200 to 300 ms at 50,000 entries (measured 2026-12-11) | 2026-12-11 |
| failures are never cached | a wall or a network error cached for a day hides the page from every later try | 2026-09-29 |
| spacing per engine for search, per host for fetch; the slot is reserved in `state.db` (sqlite, wal) in one transaction, in `state.json` under a lock file before 2026-11-28 | several claude code sessions share one ip and must not fire together | 2026-09-29 |
| breakers, spacing and pacing live in `state.db`, one sqlite file in wal mode, each read-modify-write one `begin immediate` transaction; `STATE_VERSION` 2, and a file of another version is emptied on open (the old `state.json` is left unread). the cache stays one json file per entry | measured 2026-11-28: three processes writing state at once, 200 slots and 20 rests each over 200 buckets: json under the lock file took 37.8 s, slots p50 19 ms, p95 1,016 ms, max 5.1 s, 31 of 600 waited over 0.5 s (msvcrt's `LK_LOCK` sleeps a whole second between tries); sqlite took 0.6 s, p50 0.1 ms, p95 0.3 ms, max 99 ms. one process: a json slot 3 to 33 ms (50 to 1,000 buckets), reading a file just replaced 16 to 35 ms (the first read of a new file on windows), sqlite 0.03 to 0.15 ms. no write was lost in either; 8 kills mid-write left both intact (json kept its old file and no temp file, sqlite passed integrity_check). a cache put replaces an entry whole and needs no transaction, and 200 mb of entries in one file would bring vacuum work | 2026-11-28 |
| `state.file_lock` polls `LK_NBLCK` every 1 to 20 ms on windows, up to `LOCK_WAIT_S` (10 s) | `LK_LOCK` retries once a second: in the same bench the polled lock cut the worst wait from 5.1 s to 1.1 s; cookie files and the cache trim still use the lock file | 2026-11-28 |
| wikipedia hits count half in the merge | its full-text search matches any article that mentions a query word | 2026-09-29 |
| refusal phrases only count on a results page that yielded no hits | a snippet quoting "captcha" parked wikipedia for an hour | 2026-09-29 |
| committed fixtures are scrubbed of cookies, tokens and the client ip | they are captures of real sessions | 2026-09-29 |
| lf line endings everywhere (`.gitattributes`) | the same bytes and diffs on every platform | 2026-09-29 |
| the plugin version lives in `pyproject.toml` and `plugin.json`; a test keeps them equal | json cannot reference toml | 2026-09-29 |
| code and developer sources are json apis, grouped in engine sets (`code`, `codesearch`, `dev`) per language, none a default | a web question must not pay for github; `site:` dorks through web engines get captcha-blocked in bursts | 2026-09-29 |
| the github engines borrow the github cli's login (`gh auth token`), in memory only, sent to api.github.com only | code search needs a login, and a developer who uses the github cli is already signed in; no token in config | 2026-09-29 |
| a repository's history, issues and pull requests go to the `gh` cli; its files and code to `repo` | the cli reads a repository directly; a search engine only finds it. `repo` reads files, trees and greps without a login and covers gitlab, codeberg, gitee and packages too | 2026-09-29; `repo` for files since it was added |
| search, fetch and suggest carry `anthropic/alwaysLoad` in their `_meta` (`server.UPFRONT_TOOLS`) and the plugin's server entry leaves `alwaysLoad` out, so the other tools wait behind tool search; until 2026-12-05 the server entry set `alwaysLoad: true` and loaded every tool. the server instructions name every tool and stay short (the skill carries the method) | with tool search, weltsuche's tools were deferred: headless sessions spent one or two extra turns in ToolSearch before the first search. the four tool schemas cost about 1.5k tokens up front; the instructions went from about 600 to 330. weighed again 2026-12-03 at 23 tools: their definitions are 59,634 characters (about 15k tokens) once pydantic's schema titles are stripped (63,697 with them); kept, since a deferred tool costs a research session a ToolSearch turn before its first search, and cutting the descriptions has no tool-choice eval to show it does no harm. 2026-12-05: claude code takes `anthropic/alwaysLoad` in a tool's `_meta`, and a server entry without `alwaysLoad` loads only the marked tools upfront (docs, code.claude.com/docs/en/mcp, "Mark a tool to load upfront or stay deferred", v2.1.287 or later): a research session's first call is search or fetch, so it costs no lookup turn, and the rest cost tokens only when looked up | 2026-09-29 |
| tools answer with text content only (`structured_output=False`) | fastmcp gives a tool returning `str` the output schema `{"result": string}` and sends the reply again as structured content, which claude code shows the model: the compact json arrived as a string inside json, every quote escaped | 2026-10-03 |
| `fetch_many(requests)`, a list-shaped fetch, next to `fetch`; a request without its own `max_chars` gets a share of a 48,000-character budget | the first decision was no batch tool: several `fetch` calls in one turn already run at once, a batch would save only each call's envelope. measured usage (2026-10-05, 35 sessions) overturned the premise: 204 fetch calls, every one alone in its turn, none sent together, with the skill saying "in one batch" all along; `search_many`, which takes a list, was used as a list every time. a tool shaped as a list gets batched, an instruction does not. the share is capped at `FETCH_MAX_CHARS`, so a short list costs what the same pages cost one by one. the budget counts text only, and the limit that cut the reply was not `MAX_MCP_OUTPUT_TOKENS` (25,000) but claude code's 50,000 characters, so the tool declares `anthropic/maxResultSizeChars` (`FETCH_MANY_REPLY_MAX_CHARS`, 64,000; 150,000 since 2026-12-09) | 2026-10-05 |
| a language without a `REGION_BY_LANG` entry is searched without a region | it fell back to `us`: a vietnamese query searched brave as if from the us and gave duckduckgo the invalid region `us-vi` | 2026-10-03 |
| no install scripts: uv's own installer, two `claude plugin` commands and `claude mcp list` | the scripts did little more; the one-time cleanup of a pre-plugin setup no longer applies | 2026-10-03 |
| nothing blocks the event loop: state.db, the cache and the cookie files (with their cross-process locks) are read and written in worker threads (`asyncio.to_thread`), the github cli runs as an asyncio subprocess, log records go through a `QueueListener` thread, and cpu work (extraction, pdf text, focus, the anubis toll) runs in threads too. no aiofiles or filelock: aiofiles is a thread pool as well, and filelock would replace a lock that works with one more dependency | one session's tool calls run on one loop: a lock held by another process (msvcrt retries ten seconds) or a slow disk stalled every concurrent call | 2026-10-03 |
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
| `paper` and fetch's copy of a paper ask the open routes first (the article page, openalex, semantic scholar, pmc, biorxiv and medrxiv, arxiv, core), then sci-hub's mirrors, libgen and anna's archive at once, each within 10 s (`papers.SHADOW_LOOKUP_S`), the first pdf that holds the paper winning, then an author's copy; `papers.SHADOW_HOSTS` keeps those hosts out of the author-copy search and of every link a page or a result names. unpaywall is not asked | an open copy found through openalex, pmc, preprint servers, core or an author's page is citable as it is, so it comes first; the shadow routes give a paper with no open copy its text. asked one after another, the mirrors took 40.3 s and 58.8 s of a research call's open copies, and libgen.is 22.7 s to fail its connection (2026-11-28), hence at once and bounded. unpaywall's api wants an email address in every request, and weltsuche sends nothing that names a person | 2026-11-25; the shadow routes 2026-11-28 (until then: never asked) |
| public searxng instances are the last step of `SEARCH_ESCALATION`, not an engine | most limiters refuse this client and format=json is off on nearly all (0 of 40 served json, 2026-11-24), but their html results pages still carry a search when every engine rests | 2026-11-26 |
| the skill tells claude to find where an answer lives, sites with no engine here included (`site:`, or the site's own search page through `fetch`), and to name such a site when it carried the answer | a site that keeps answering is a candidate engine; the skill went from about 1,900 to 1,060 words | 2026-10-03 |
| search first: the instructions, the skill and a SessionStart hook (`hooks/session-start.txt`) tell claude to start every task that depends on outside facts with a weltsuche search, also when it thinks it knows the answer, weltsuche before WebSearch and WebFetch, and to look for an existing project before writing code for a solved job | until then the stance was "search when memory may be stale, WebSearch or weltsuche, whichever reaches the answer": in the live user test of 2026-12-08 no run searched on the two questions whose answer sits in google's top 10 (a curl flag, a backoff library), and 5 of 6 plugin runs wrote code where a maintained library exists. the hook carries the stance because a plugin server is not connected when the first prompt is built (next row). the hook text and the instructions state it as facts: claude code's hook docs warn that orders in injected context can trigger its prompt-injection defenses. no SubagentStart hook: it fires on every subagent resume and on every message to an agent-team teammate, and the server's instructions reach a subagent anyway once it has connected (seen by a reviewer subagent, 2026-12-08) | 2026-12-08 (until then, from 2026-09-29: sized to the need, no search for what memory answers reliably) |
| the server's instructions and tools are not in the first turn of most sessions: claude code waits up to 2 s for a plugin server it is told to name (allowedTools, alwaysLoad) and not at all for others, and counts a server only once `tools/list` has answered; weltsuche needs about 3 s on an idle machine, so since 2026-12-09 boot.py answers from tools.json (the row on `serve` above) | agent sdk docs, connection timing (https://code.claude.com/docs/en/agent-sdk/mcp, read 2026-12-08); a probe with a stdlib server that answered `initialize` at once and `tools/list` after 8 s stayed "pending" with no instructions in the first turn | 2026-12-08 |
| a url with a token in its path (`fetch._token_path`) goes to no archive, reader or frontend, and its shape rule passes titles, part numbers (DLLA150P1566, 6ES7214-1AG40-0XB0), a number behind a short prefix (t20241017), git commits behind blob or tree, doi suffixes, piis and wayback stamps | the old rule took every part past 3 characters that mixed letters and digits for an id: 909 of 943 addresses from the logs were flagged, among them datasheets behind cloudflare that then lost the archives; the new rule flags 293, mostly hashes, uuids and base64 ids (measured 2026-12-08). splitting the policy (archives yes, reader no) was dropped: the archives keep and publish what they are sent, so they get public addresses only | 2026-12-08 |
| torrents, the torrent and onion engines and onion reads sit behind one switch, `TORRENTS_AND_ONION`, off by default; the plugin sets it from its userConfig option `torrents_and_onion` through `--set`, which wins over config.py. the gate is in the engine runner, `fetch._onion`, `downloads.parse_source` and `resume`, and aria2c's flags | the project goes public, and bittorrent shows the machine's ip address to every peer; a plain install should not offer it to the model unasked. one switch for both, as both reach material a user should opt into. a boolean userConfig default reached the server as `false` (json) in a `claude -p --plugin-dir` run with no prompt (2026-12-08), so `--set` reads its value as json | 2026-12-08 |
| 20 tools: `download(action)` took downloads, `browse(action)` took browse_open, browse_act and browse_close, `links` took crawl as `depth` (with max_pages and prefer; a walk's own defaults for same_site and max_links), and `dorks` went with its explain code. places, place_details, route, distance_matrix and dork_search stay as they are | 10 tools carried 0.9 % of 12,534 logged calls, and fewer names make the choice easier; links keeps its name (1,352 logged calls against 46 for crawl). the maps tools stay apart: in the live run of 2026-12-08 the model answered 7 of 10 naive maps prompts with them after the search-first instructions. dork_search stays: its forums, discussions, reviews and news presets have no home in find_files. the 16-tool plan (maps(action), the file presets into find_files) was not taken | 2026-12-09 |
| inspect keeps each capture on disk (`captures/<id>/`, the newest 10), the cookie and token values the page sent included in capture.har and cookies.txt; no reply shows them | `http_request(from_capture=...)` in a later process and other tools (landscape gap 15) need the calls as the browser sent them, as a browser's HAR export with its sensitive data does; the data folder's cookie files hold such values already | 2026-11-28 |
| onion._hops, tolls._send and request._exchange follow redirects themselves, not through `net.Http._follow` | each needs what `_follow` does not do: onion checks every hop against the abuse list through tor and refuses a redirect off .onion without naming the hop; tolls sends each hop as a full request, moves the Referer along the chain, turns a non-GET answered 301, 302 or 303 into a GET and fails as `Blocked`; request reports every hop in its reply, where `_follow` returns the last answer only | 2026-11-28 |
| the `forums` set asks the reddit engine, reddit's own search of posts through redlib's search page, in place of the site engine (duckduckgo with `site:reddit.com`); a thread famous on the web is found with `sites: ["reddit.com"]` on the web engines | reddit's own search ranks recent posts first and applies reddit's time filter (time=week: 10 of 10 hits within 7 days), while a thread famous on the web came 3rd there where duckduckgo's index put it first (2026-11-29). to be checked again with the social evals | 2026-11-29 |
| one `search(queries, read)` replaced `search`, `search_many` and `research`, and one `fetch(requests)` replaced `fetch` and `fetch_many`; the single-entry tools are gone, with no aliases | the pairs did the same work: in the session transcripts the list tools carried nearly every call, and the single ones were sent one per turn. the five definitions cost about 2,300 tokens more than the two. `read=0` (the default) answers with the hits alone and asks no angle, as search_many did; `max_results` is 8 by default everywhere | 2026-12-05 |
| a search with `read` whose query names a manual or datasheet also asks `<query> filetype:pdf` (`ANGLE_PDF`); autocomplete stays a tool the calling model uses for its keywords, and search never asks it by itself | an autocomplete angle was built and measured on 2026-12-05: 12 eval cases passed 9 with and 9 without it (it fired in none, their queries being longer than 6 words), and on "ремень ГРМ Приора" its suggestion "ремень грм приора 16 клапанов" brought two shop pages into the reads in place of a forum thread. the model that builds the queries also judges which suggestion fits the task, so the angle was removed the same day | 2026-12-05 |
| a download goes into any absolute folder on this machine the calling model picks; only network and device paths are refused | the model picks the folder for the task and the drive with room (`download` action list shows the free space); a list of allowed or denied folders was weighed after the review of 2026-12-05 and left out, as it would take that choice away. a share is refused because its path alone makes windows contact the host | 2026-12-06 |
| aria2c runs with `--continue=false`, `--follow-metalink=false` and its rpc secret in a 0600 conf file (`--conf-path`), and a finished file on windows gets a `Zone.Identifier` stream (zone 3) | aria2's manual: `--continue` resumes a file "started by a web browser or another program", any same-named file, while a download with its `.aria2` control file resumes either way; the manual asks for chmod 600 on a conf file that holds the secret, and on the command line every local process can read it; a metalink's mirrors are hosts nobody vetted (https://aria2.github.io/manual/en/html/aria2c.html, read 2026-12-05). the zone stream is written with `newline=""`: text mode wrote `\r\r\n` (seen in the test, 2026-12-05) | 2026-12-05 |
| the rescue that read a host's refused page goes first for its next refused page, kept in the shared cache for `FETCH_LEARN_TTL_S` (7 days from its last read); one that runs and fails is forgotten (one the deadline stopped is kept), an archive's read is never learned, and a failure that sends the archives first ignores it | a wall that a profile, the reader or the browser got past stays the same for days, and the default order spent its other rescues first each time (the warm-up and up to two profiles before the reader, `FETCH_RESCUE`); walls change, so what is learned expires and a failure drops it at once. the model's `route` overrides it | 2026-12-05 |

## 3. search engines

| engine | index | how it is asked | what goes wrong, and what weltsuche does |
|---|---|---|---|
| startpage | google | GET the homepage for the form's `sc` code, then POST `/sp/search` with a `preferences` cookie for language and region | a query without results answers with a `notice-noresults-empty` block; a payload with neither that nor a `web-google` block is markup drift. fronted by anubis v1.26.4 (`fast`, difficulty 4 to 5), served only some of the time; a fresh session often gets none. the toll sets `spchal-cookie-verification` (absolute `Expires`, 30 minutes) and `sp_pow` (`Max-Age=300`); the auth cookie `spchal-auth` lived minutes, not the week it once did. `/sp/captcha` means a block (1 h rest). all toll failures of 2026-09 were clock skew (see 6). a plain GET met the anubis toll on 2026-11-28; the parser test reads that page |
| duckduckgo | bing | `html.duckduckgo.com/html/?q=&kl=` | answers http 202 with an "anomaly" page when it wants a pause: 10 min rest; a challenge form or the anomaly modal served at http 200 is that rate limit too (2026-11-28). region codes have their own spellings (`us-en`, `jp-jp`, `tw-tzh`, `xa-ar`). a !bang anywhere in a query, or a backslash on its first word, makes the html endpoint send the search on to another site (`!w erdafitinib` to en.wikipedia.org, `\usepackage latex error` to overleaf.com; its help page: "Use \ to go directly to the first search result"); in single quotes, as searxng sends a bang, both came back as results pages (seen live 2026-11-28), so weltsuche quotes them (`duckduckgo.literal`) |
| brave | own | `search.brave.com/search`, country as a cookie | 429 quickly once several sessions search; its script bundle carries "no results found" on every page, so only the visible text is checked for it |
| wikipedia | own | the language edition's search api, json | never scanned for refusal phrases; weight 0.5 in the merge; a multi-word query can come back as unrelated articles, which the decoy check drops |
| baidu | own | opens the homepage first for a `BAIDUID` cookie, then `/s?wd=` | class names carry build hashes (`content-right_8Zs40`): match prefixes. aggregate cards have `mu="null"`: skipped. `wappass.baidu.com` or 百度安全验证 is a block |
| yandex | own | `yandex.ru/search/` for ru/uk/be/kk, else `yandex.com` | captchas readily (`showcaptcha`, `showcaptchafast` redirects): 1 h rest. alice widgets share the organic markup: skipped. foreign pages come wrapped in `tr-page.yandex.ru/translate?url=`: unwrapped. its touch page answered the first request of a capture with `showcaptchafast` (2026-11-28), so its parser test reads markup written in the test |
| naver, naver_blog | own | `search.naver.com/search.naver?where=web` and `?ssc=tab.blog.all` | class names are generated per build (`fender-ui_...`, random strings); the click-tracking attribute `data-heatmap-target` (`.link`, `.nblg`) names each result anchor. a result's anchors share its url: breadcrumb (with `›`), title, snippet. every anchor ends with "새 창 열림" (opens in a new window) for screen readers: removed. the blog tab marks tistory posts `.cblg` next to naver's own `.nblg` (2026-11-28); read by `.nblg` alone, 2 of 30 posts were lost (seen live 2026-11-28), so naver_blog reads both (`naver.parse(html, targets=...)`). the parser walks every `a[data-heatmap-target]` and keeps the marks it wants, since lexbor's `css("a, b")` returns every a before any b, out of page order (measured 2026-11-28) |
| bing | bing | `bing.com/search` | serves well-formed decoy results for another query to clients it distrusts ("framework 16 laptop review" came back as code::blocks downloads); not a default engine; the decoy check drops such pages. distrust shows as false empty pages too: "There are no results for erdafitinib phase 3 trial" (`li.b_no`) while duckduckgo had 10 (2026-11-28) |
| google | google | not an engine | javascript-only shell for plain clients, captcha on the third request |
| yahoo | bing | `search.yahoo.com/search?p=` (a region's own host otherwise), as safari | an empty results page has one shape on search.yahoo.com and de.search.yahoo.com: an organic list with only videos and "people also ask", no pager, no "no results" words; both read as no results (2026-11-28) |
| so360, daum | own | `so.com/s?q=`, `search.daum.net/search?w=tot&q=` | their text carries zero-width spaces: 5 of 6 daum snippets held runs of U+200B, and a so360 title held one between "泛" and "FGFR" (2026-11-28) |
| seznam | own | `search.seznam.cz/?q=` | a result's description block nests its notes (sitelinks, a shop's rating, "Neobsahuje <word>" for a word the page lacks): the description is the block's own text, without them (2026-11-28) |
| marginalia | own | `marginalia-search.com/search?query=` | answered a capture with its wait page twice in a row (2026-11-28), so its parser test reads markup written in the test |

code and developer engines, all measured 2026-09-29:

| engine | how it is asked | what to know |
|---|---|---|
| github | `api.github.com/search/repositories` | takes github's qualifiers (`topic:`, `language:`, `stars:>`, `pushed:>`, `in:readme`, `user:`). 30 searches a minute signed in, 10 anonymous; a 403 or 429 with `x-ratelimit-remaining: 0` rests until `x-ratelimit-reset`, not for an hour; 422 is a bad query (no rest); 401 is a rejected login (no rest: the login is forgotten only while it is still the one held, and the next search reads gh again; until 2026-12-17 it rested the engine an hour). an anonymous search answers `x-ratelimit-limit: 10` with `x-ratelimit-resource: search`; github's docs send `X-GitHub-Api-Version: 2026-03-10`, and the 2022-11-28 weltsuche sends still answered 200 (2026-11-28) |
| github_code | `api.github.com/search/code` with `text-match` | needs a login, 10 a minute; hits link to file pages at a commit sha. github's docs make `items` required; its parser test reads an answer of that documented shape, since a live capture needs a login (2026-11-28) |
| grepapp | `grep.app/api/search` | exact code, no login; plain curl gets a non-json answer, the browser fingerprint gets json. the snippet is a table of syntax-highlighted lines: read per `<pre>` without separators |
| codeberg | `codeberg.org/api/v1/repos/search`, sort by stars | forgejo api, no login. the repository search answered http 429, text/plain "Search and filtering is seeing a high influx of requests ... your search request will not be processed", to four tries over 40 minutes on 2026-11-28, while its `ratelimit: "baseline";r=1996;t=600` header left 1,996 of the address's 2,000 requests: load shedding, which others saw from september to november 2026 (news.ycombinator.com/item?id=49647069). its explore page served curl an iocaine decoy page (`x-backend-name: b_iocaine_output`) |
| gitlab | `gitlab.com/api/v4/projects?search=`, sort by stars | no login |
| gitee, gitcode | startpage with `site:` (`SITE_ENGINES`) | gitee's own search api answers anonymous clients with nothing; its repository and contents apis work without a login (see 4) |
| hackernews | `hn.algolia.com/api/v1/search?tags=story` | the hit is the discussion, the story's link goes in the snippet |
| qiita | the search page `qiita.com/search?q=&sort=rel`, json in `script[data-component-name=ArticleSearchSearchPage]` | the public api `/api/v2/items?query=` sorts by date and matches bodies: "Python 非同期" gave this week's unrelated articles, even with `stocks:>20`. a redesign of the search page reads as markup drift (`ParseError`); the api is the fallback to consider then. the page's json writes `<` and `>` as `\u003c` and `\u003e` (the saved page, 2026-11-28) |
| zenn | `zenn.dev/api/search?source=articles` | about 20 articles a page, without an excerpt (2026-11-28) |
| juejin | POST `api.juejin.cn/search_api/v1/search` | the result list mixes tags, users and courses with articles: only `article_info` entries count. it ignores `limit` (20 for 3, 2026-11-28) |
| csdn | `so.csdn.net/api/v3/search?t=blog` | titles and descriptions carry `<em>` highlights, urls carry tracking parameters; 30 a page (2026-11-28) |
| v2ex | `sov2ex.com/api/search` | the community's own search engine for v2ex |
| habr | `habr.com/kek/v2/articles/?query=&order=relevance` | ids in `publicationIds`, the rest in `publicationRefs`; `/ru/articles/{id}/` redirects to news and company posts |
| velog | POST `v2.velog.io/graphql`, `searchPosts` | the url slug is korean and needs percent-encoding |
| stackexchange | `api.stackexchange.com/2.3/search/excerpts`, site by `lang` | excerpts mark matches with `<span class="highlight">`: removed before the text is taken. answers link to their question, which `fetch` reads with its answers. `quota_max` is 300 a day per address (2026-11-28) |
| npm | `registry.npmjs.org/-/v1/search` | |
| crates | `crates.io/api/v1/crates?q=&per_page=&sort=`, twice: `sort=relevance` and `sort=recent-downloads` | asked with the session's browser fingerprint, which the api answers; a plain client's user agent got http 403 (measured 2026-11-24). its relevance put pyo3-async-runtimes, pyo3-async-runtimes-macros and azure_core first for "async runtime", tokio not among the first three (2026-11-28). since 2026-11-29 two lists, 20 crates each, 1 s apart; list entries carry `keywords: null` and `categories: null` (all 4,266 entries of 96 answers, 2026-11-29); `exact_match` marks the crate named as the query, and relevance puts it first |
| pubmed | `esearch.fcgi` for ids, then `esummary.fcgi` | two requests, the second without the gap. esummary names a paper's doi among its `articleids` (`idtype` doi). an ncbi bookshelf entry's pubdate is the year its book began (lactmed 2006, livertox 2012), its docdate the entry's own last update, which the snippet shows (2026-11-28) |
| arxiv | `export.arxiv.org/api/query`, atom xml | plain words are joined as `all:a AND all:b`, since arxiv ors them otherwise; a malformed query comes back as one entry whose id is `/api/errors` |

every code and developer json api answers a query without a match with its
result list present and empty (live, 2026-11-28): crates `{"crates": []}`,
csdn `result_vos: []`, github `items: []`, gitlab `[]`, hackernews
`hits: []`, juejin `data: []` with `err_no` 0, npm `objects: []`,
stackexchange `items: []`, sov2ex `hits: []`, zenn `articles: []`, qiita
`searchResult.items: []`; codeberg's list from gitea's search handler,
which writes it without omitempty, and github code search's from github's
docs, which make `items` required. so each engine reads its list strictly:
an answer without it is drift, an empty one no results, and a hit without
an address is left out.

shop and stay engines, measured 2026-10-03:

| engine | how it is asked | what goes wrong, and what weltsuche does |
|---|---|---|
| amazon | the store's front page once (cookies), then `/s?k=&low-price=&high-price=&s=` | a cold session gets http 503 "automated access" (amazon.de) or a "continue shopping" interstitial: both are walls (markers). sponsored hits are `AdHolder` and link through a click tracker: every hit is cited as `/dp/ASIN`. a brand can sit in an h2 of its own above the title: the longest h2 is the title. a search without matches leaves the result bar empty and fills the page with unrelated products: no results, not a decoy. `s=price-asc-rank` lists cheap accessories first |
| ebay | `/sch/i.html?_nkw=&_sop=&_udlo=&_udhi=&LH_ItemCondition=&LH_Sold=1&LH_Complete=1` | akamai bot manager (`bm_s` cookies): the first cold search answered, then 403 for every request, the front page included. a blocked engine rests an hour. the first two cards of a page are "shop on ebay" placeholders (`/itm/123456`). on 2026-11-28 ebay.com and ebay.de answered curl's chrome profile 403 again (1,892 and 1,894 bytes, one search each), from an address that web engines walled that day too |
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

tiktok search (measured 2026-12-04): the web search api
(`/api/search/item/full/`) answered a logged-out browser with an empty body,
and it wants X-Bogus, X-Gnarly and msToken signatures. the seo pages
`/discover/<keyword>` load their videos from `/api/seo/kap/video_list/`,
which answers a plain client with no cookie and no signature once
`app_name=tiktok_web`, `channel=tiktok_web` and `trafficType=0` are sent
(without them: status 5, invalid parameters). it takes only keywords tiktok
built a page for, as the page's slug: "leaky faucet" with a space came back
empty, "leaky-faucet" with 16 videos; an unknown slug is status 4 with
"server is currently unavailable". 30 a request; "sauerteig" ran out after
95, and each next page repeated 1 to 3 videos of the pages before. every
video carries `video.subtitleInfos`, webvtt tracks tiktok wrote with whisper
(`"Version": "8:whisper_lid"`), readable with no cookie; the video page's
data carries the same tracks and `claInfo.originalLanguageInfo` names the
spoken one. engine `tiktok`, transcripts in sites/tiktok.py. tried and
dropped: trying tiktok's search box suggestions (`/api/search/general/preview/`,
unsigned) for a query without a page. for "beste ramen in tokio mit
kindern" the suggestions that had a page were "wenn er gut mit kindern
umgehen kann" and "bestes instant ramen rezept", off the question.

video platforms with a keyless search api (measured 2026-12-05, each
answered "linux" and "raspberry pi" to a plain client): niconico's
snapshot api (`_context` must name a client, any name answered; no
relevance sort, `-viewCounter` as nicovideo sorts), dailymotion's data api
(a field it does not know is http 400 with the list of allowed ones),
sepiasearch's peertube index, odysee's lighthouse (`time_filter` today,
thisweek, thismonth, thisyear), bitchute's `api/beta/search/videos` (POST,
Origin bitchute.com; without `Accept: application/json` it answered django
rest framework's html page; sort `new` and `old` only, `relevance` is http
400) and brighteon's `api-v3/search` (60 a page, padded: "zzqxqzzq nothing"
answered 60 videos and a count of 10,000, "raspberry pi" raspberry
recipes, "pi" is ignored). odysee.com opens a video both as
`/<channel>/<name>:<claim id>` and as `/<name>:<claim id>`. rumble's
search page (`/search/video?q=`, `date=this-week` and the like) answered a
chrome fingerprint with its results on 2026-12-05, where a probe on
2026-12-04 had met a challenge page: engine `rumble` reads the page. vimeo's
search api (`api.vimeo.com/search`) answers 401 without the anonymous jwt
its page fetches from `vimeo.com/_next/viewer`. asked plainly, the viewer
answered one session with its jwt and the next minutes with cloudflare's
challenge under every profile, and camoufox met the same challenge
(2026-12-05): engine `vimeo` asks the viewer through the browser's cookies
and falls back to `site:vimeo.com` on the web engines. truth social wants a
login. social search, 2026-12-05: bluesky's `searchPosts` on `api.bsky.app`
answers keyless (`public.api.bsky.app` 403), lemmy.world's `/api/v3/search`
too, and mastodon's `/api/v2/search?type=statuses` answers a logged-out
client with `"statuses": []`, so engine `mastodon` reads the tag timeline
(`/api/v1/timelines/tag/<tag>`) of the query joined into one hashtag.

literature, pharmacology, news, image, book and code engines, measured
2026-11-28 unless a line says otherwise:

| engine | how it is asked | what to know |
|---|---|---|
| openalex | `api.openalex.org/works?search=` | keyless: 10 requests a second, 1 a second for a search with more than five AND, OR or NOT; a search costs 10 of the day's 1,000 credits, an error answer nothing, a single work's lookup nothing (only the per-second limits apply; help.openalex.org, read 2026-11-28). its 429s that day were single searches minutes apart with the budget nearly whole: keyless searches throttled under load, which spacing would not prevent, so `ENGINE_GAPS` has no openalex entry. a work's lookup 4 s after a search's 429 got a 200, while in a research call the doi lookups sent beside its searches drew 429s. a paper's lookups go on in a queue of their own while the engine rests for the spent budget, and since 2026-11-28 also while net's quota reader rests it (papers._openalex); the engine still reads its own 429's `x-ratelimit-remaining` and `reason` (engines/openalex.py), since net's quota reader needs a remaining header and a daily-budget 429 may come without one (TODO.md) |
| crossref | `api.crossref.org/works?query=&rows=&select=` | the public pool: one list request a second, one at a time (crossref's blog, in force since 2025-12-01). for "erdafitinib clinical trial efficacy safety outcomes" 6 of the first 10 hits were peer reviews of one dulaglutide paper, and 10 rows held no erdafitinib paper, 20 rows two, 40 rows five (in 0.7 s). on 8 queries of 20 rows labelled by hand, keeping a row that names half of the query's tokens and half of its subject tokens (the words of a kind of study, in 10 languages, set aside) raised the share on topic from 0.14 to 1.00 for a drug, 0.78 to 1.00 for a gene, 0.71 to 1.00 for physics, 0.25 to 0.80 for german and 0.90 to 0.95 for japanese, with no relevant row lost; 6 held-out queries of 40 rows lost none. a japanese title can stand only in `original-title` |
| europepmc | `.../europepmc/webservices/rest/search` | over five queries `resultType=core` answered in 0.3 to 31 s (median 10), `lite` in 0.5 to 38 s (median 19), core at 7 to 9 times the bytes. against pubmed's first 25 its results overlapped by 0, 2 and 0 and held 2, 4 and 1 preprints. if its latency stays this high, leave it out of the science set's `*` row |
| semanticscholar | `api.semanticscholar.org/graph/v1/paper/search` | `/paper/search` answered 429 three times while `/paper/search/bulk` answered 200 |
| dblp | `dblp.org/search/publ/api` | anubis (http 202) on dblp.org and both mirrors, paid by net.Http; dblp reads a query's words as prefixes joined by AND ("graph* neural* network* oversmoothing*") |
| inspire | `inspirehep.net/api/literature` | 15 requests in a 5 s window per address (github.com/inspirehep/rest-api-doc); the atlas higgs paper lists 2,932 authors and two records with every author's name came to 100 kb, so only the first author and the collaboration are asked for |
| zbmath | `api.zbmath.org/v1/document/_search` | a query without a match answers http 404 with "No results found" |
| datacite | `api.datacite.org/dois` | anonymous: 500 requests in 5 minutes (support.datacite.org); `fields[dois]` works, yet three records with a hundred creators came to 78 kb. zenodo registers a doi for every version of a record and one for all, so one dataset came twice ("glacier mass balance alps") |
| hal | `api.archives-ouvertes.fr/search/` | solr's json; a hit's hal page names the same pdf in its citation_pdf_url |
| jstage | `api.jstage.jst.go.jp/searchapi/do` (atom) | its manual (ver. 2.0, 2026-03-26): ERR_001 no result, WARN_002 past the cap, ERR_003 more requests at once than it takes. the full-text field found 188 papers for "perovskite solar cell stability" where the abstracts held 1, and 11,175 against 618 for "糖尿病 食事療法" |
| cyberleninka | POST `cyberleninka.ru/api/search` (json) | a plain post answered; an answer without a match has no `articles` key |
| scielo | `search.scielo.org/?output=rss` | the rss output worked until 2026-10-30; since then a bunny shield challenge (http 403, `cdn-challenge: true`) answers every plain client, so the engine asks crossref for scielo's crossref members (530, 2516, 2868) instead (2026-11-30). a real browser clears the challenge in about 4 s |
| gdelt | `api.gdeltproject.org/api/v2/doc/doc?mode=artlist&sort=hybridrel` | 1 of 12 requests answered; the other 11, 20 s to 3 minutes apart, got http 429 without a retry-after, each after 11 to 17 s, under curl's and chrome's fingerprints (3 of 5 in the sweep of 2026-11-24). its html error message at http 200 and its `{}` for no match were not seen live, and a year's timespan is unverified |
| tagesschau | `www.tagesschau.de/api2u/search/` | the last 30 days (its documented query holds `dateTime_dt:[NOW-30DAY TO NOW]`; the oldest of four hits for "Merkel" was 29 days old), pages of at most 30; videos were 22 of 30 hits for "Bundestag" |
| openverse | `api.openverse.org/v1/images/` | anonymous: 100 requests a minute, 1,000 a day, pages of 20 (`page_size` 50 answered http 401 "page_size may not exceed 20 for anonymous requests") |
| wikicommons | `commons.wikimedia.org/w/api.php` (formatversion 2) | a file's address carries `utm_` tracking parameters since 2026-11, cut from the hit |
| openlibrary_inside | `openlibrary.org/search/inside.json` | no page numbers (open library's code: "the FTS index has no page knowledge"); an answer whose phrase is in no book sets `all_words_fallback` and lists the books that hold the words anywhere; `limit` at most 100 (its api definition); an empty answer took 15 s, a phrase in 8 books 1.3 s |
| internetarchive | `archive.org/advancedsearch.php` | `(query) AND mediatype:texts` unless the query names a mediatype; an unbalanced quote answers at http 200 with "a structure was opened but not closed" |
| dnb | `services.dnb.de/sru/dnb` (sru, oai_dc) | keyless; `d-nb.info/<idn>` answers 303 to its `/about/html` page, `d-nb.info/<idn>/34` gave a dissertation's pdf; portal.dnb.de answered with an anubis page |
| iuphar | the guide's csv files under `/DATA/` | its pages went behind a login between 2026-08-18 and 2026-11-16 (the wayback machine: ligand 7499 answered 200, later 301); its rest api answers 401 without a key, and a fetch of ligandId=9039 gave the login page at http 200, so a hit links the archived copy nearest 2026-08-01. /DATA/ answers anyone: ligands.csv 6.88 mb, interactions.csv 7.56 mb, targets_and_families.csv 1.90 mb (release 2026.3.1 of 2026-10-12: 14,029 ligands, 3,304 targets, 24,968 interactions), read in about 3 s, its peak 48 mb. since 2026-11-28 the files are kept in the data folder (`iuphar/`), which every process reads them from, and downloaded again once older than 7 days (`iuphar.REFRESH_S`); not run live into a fresh data folder yet (TODO.md) |
| clinicaltrials | `clinicaltrials.gov/api/v2/studies` | unsorted unless `sort=@relevance` ("pembrolizumab" gave an aml study and another antibody's liver cancer study first) |
| openfda | `api.fda.gov/drug/label.json` | labels come in no order of relevance, about 1 mb each |
| chembl | `www.ebi.ac.uk/chembl/api/data/` | its target search for a disease returns cell-line targets ("urothelial carcinoma" named five carcinoma cell lines); an antibody has no pchembl activity, its mechanism of action says what it does (pembrolizumab) |
| opentargets | `api.platform.opentargets.org/api/v4/graphql` | `knownDrugs` is now `drugAndClinicalCandidates` |
| dgidb | `dgidb.org/api/graphql` | brand names are not matched ("balversa" finds nothing) |
| clinpgx | `api.clinpgx.org/v1/data/` | at most 2 requests a second, as its api page asks; each took about 0.8 s |
| gitflic | `gitflic.ru/api/search/project?q=&page=&size=&sort=&direction=` | keyless json; `sort` takes score, title, updated_at, created_at or star_count; a project's address is `/project/{ownerAlias}/{alias}` |

looked at on 2026-11-28 and not built: dailymed (the same spls openfda
serves), kegg (academic use only), bindingdb (overlaps chembl), pharos
(adds only the target development level); rxnorm and rxclass are the next
candidates, doaj waits for a check of its ranking, and google scholar was
not asked (TODO.md). of the two onion engines the earlier copy had, not
evil's clear-web-listed address (notevilugs2d6...) is on ahmia's abuse
list, and anubis (anubisrmxruiuxyw...) serves not evil v2's index with ads
that all link flagged addresses: neither was added. darksearch's footer
links one flagged address (its hits pass the abuse list as every onion hit
does).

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
a public searxng instance also needs its best hit to name a fifth of the
query's tokens (`searxng.SHARE_SHOWN`, 2026-12-09): search.hbubli.cc answered
a 13-token query for its first word alone (penny.de, a fishing shop), and
"first" on one of its pages made two tokens, the bar for every other engine.
of 906 cached web-engine lists for queries of 9+ tokens, 8 fell below a
fifth, most of them bing's or cjk queries whose two-character windows count
as many tokens (measured on the plugin's cache, 2026-12-09). the share
binds from 11 tokens on; `-word`s and the alternatives after the first of
an OR group do not count toward it, and an instance below it is skipped
for that query without resting, since the weak answer may be the
query's (review 2026-12-09).
a tie in `search.merge` and `angles.fuse` goes to the hit that shows more
of the query's terms (`hit_shows`), then to the engines' order: it went to
whichever list came first, an off-topic first hit too. replayed on 952
searches of the plugin's cache (2026-12-09), the first hit changed in 329,
each time to one that shows more of the query, and its share of the
query's terms rose from 0.469 to 0.575 on average (term overlap, not a
judged relevance).
since 2026-11-28 one paper is one hit: its doi is the key (`search.hit_key`),
as the apis give it (pubmed's esummary in `articleids` with `idtype` doi,
europe pmc's answers, openalex's as a whole `https://doi.org/` address).
`models.bare_doi` spells it in ascii lowercase, since doi names are
case-insensitive in ascii only (the doi handbook's numbering chapter, its
wayback copy of 2023-05-30, read 2026-11-28).

pacing (2026-11-28): every engine's searches take a turn in the bucket
`<breaker> searches` of state.db, at least its floor apart: its
`ENGINE_GAPS` entry, at least the gap its requests keep (its own `GAP_S`,
else `ENGINE_GAP_S`). a breaker opened with a reason that starts
`rate limited: ` or `blocked: ` (engines.run writes them for
`net.RateLimited` and `net.Blocked`) doubles that gap, up to
`PACING_MAX_GAP_S`; `PACING_EASE_AFTER` turns in a row without one halve
it. a server error, a network fault or a quota rest does not. github is
not paced (its `GAP_S` is a table per login, and its quota comes in its
headers). the strike rides in the reason because every breaker double in
the tests takes `open(name, seconds, reason)` and `reserve(name, gap,
limit)` only; `reserve` takes a `state.Pacing` as its gap.

quota headers (net.quota, read 2026-11-28): draft-ietf-httpapi-ratelimit-headers-12
(2026-11-20) writes `RateLimit: "default";a=0;w=50;c=1` (a available, w
seconds, c the request's cost); drafts -07 to -09 and hugging face write
`RateLimit: "api";r=0;t=55` with `RateLimit-Policy: "fixed window";"api";q=500;w=300`
(huggingface_hub issue 3553); gitlab's `RateLimit-Reset` is a unix time;
reddit's `x-ratelimit-reset` is seconds and its remaining reads like
"596.0" (reddit's data api wiki); discogs sends
`X-Discogs-Ratelimit-Remaining` over a moving minute and no reset
(discogs.com/developers). net.Http rests a request's bucket until the
reset when a non-429 answer says the quota is spent, at most
`BREAKER_BLOCK_S`, `QUOTA_WINDOW_S` (60 s) without a reset; a unix time is
read against the answer's Date. core's 429 is rested through the same
reader (`net.quota_rest`: its `x-ratelimit-retry-after`, else a minute).

facts of the third round of 2026-11-28 about engines (measured or seen live
that day):

- gdelt answered http 429 to 4 of 4 article searches 60 s apart, a body
  without a content type ("Please limit requests to one every 5 seconds");
  a too-short keyword came back at http 200 as text/html without markup, a
  query with no match as `{}`.
- semanticscholar's `/paper/search` answered 429 while `/paper/search/bulk`
  answered 200; bulk ignores `limit` (329 papers, 760 kb, 2.8 s for the
  oversmoothing query) and `/paper/batch` answered 429 too.
- scielo: articlemeta lists 36 collections; the portal links an article as
  `http://<collection site>/scielo.php?script=sci_arttext&pid=<pid>`. https
  failed for scielo.sld.cu (a self-signed certificate) and www.scielo.org.mx
  (no connection), and www.scielosp.org showed a bot wall (403).
- doaj's article search (`doaj.org/api/search/articles/{q}`, keyless, 2
  requests a second) held 13 on-topic articles in its top 5 over 8 queries
  (precision 0.33); joining the words with AND left 6 of the 8 top fives as
  they were.
- crates.io's relevance search missed tokio, reqwest and clap;
  `sort=recent-downloads` matches loosely (pyo3 came up for 4 unrelated
  queries).
- gitflic's api answers xml to a browser's Accept (application/xhtml+xml;
  `format=json` changes nothing); its html search page is
  `/search/project?q=`, and its guest front page has `gf-counted-input`, no
  `gf-icon`.
- seznam marks a word a result lacks with `a[data-e-a="missing-word"]`; on
  the saved page 3 of 4 results lacked a word, and the one complete match
  (ema's epar) came second.
- the guide to pharmacology's approved_drug_detailed_interactions.csv:
  3,768,953 bytes, 4,808 rows (one per drug and target) for 2,253 drugs, the
  same clinical use comment in every row of a drug; its column is "Ligand
  ID", not file_descriptions' "Ligand_id"; the four files parse in 3.7 to
  3.9 s of cpu, at most 51 mb.
- ncbi gene's `[DIS]` field ("Disease/Phenotype") includes drug response
  (metformin[DIS] gave ATM and C11orf65); e-utilities drops letters outside
  latin script, so a field tag after them is read as a word (メトホルミン
  gave "dis (distorted eye)").
- chembl: target_components made a five-target answer 270 kb; "EGFR" ranks
  CHEMBL203 fifth, and 41 of the 50 best measured rows of a target are
  unnamed compounds.
- ema's report held 2,765 records (1,879 authorised, 437 withdrawn, 288
  applications withdrawn; 398 generics, 198 biosimilars, 400 veterinary).
- rxnav: 20 requests a second per address, no key, a 12 to 24 hour cache
  asked for. approximateTerm ranks 1 as best, and no match answers
  `{"approximateGroup": {"inputTerm": null}}`; related.json wants its tty list
  space-separated (a literal "+" answers 400); class/byName matches a name or
  synonym exactly ("statin" gives {}).

facts of 2026-11-29 about engines (measured or seen live that day):

- reddit's search through redlib: of nine instances, redlib.hbubli.cc,
  utilibre.org and zanity.net served the search page; redlib.catsarch.com
  refused anubis's toll with http 403, safereddit.com and
  redlib.reallyaweso.me answered "Reddit blocked this request (403
  Forbidden)", redlib.cow.rip cloudflare's bot wall, redlib.nadeko.net a
  captcha at http 418 and redlib.thepixora.com an image captcha. hbubli runs
  Nachtalb/redlib 2026.1123.1, 7 posts a page with a base64 json cursor;
  utilibre and zanity list 25 a page, the next page's cursor `MjQ=`.
  reddit's search by new or by top matches any one word of the query, so
  the engine offers no sort; nonsense words get near matches
  (`LOOSE_MATCHES`). time=week: 10 of 10 hits within 7 days. the first
  search took 17.2 s past six failing instances, later ones 3.2 to 6.0 s.
  on topic in the top 10: the english eval query 7 (its thread 3rd),
  headphones 8, german "Wärmepumpe" 10, french "japonais" 10, exact phrases
  8 and 10.
- crates.io ANDs a query's words (plainto_tsquery) over name, keywords,
  description and readme, and its relevance ranks the 1,000 most downloaded
  matches by ts_rank_cd, then by recent downloads
  (src/controllers/krate/search.rs, read 2026-11-29): so the downloads list
  brought hashbrown, foldhash and nom for "logging". its MAX_PER_PAGE is
  100. labelled crates in the top 5, relevance alone against the two lists:
  round 3's 12 queries 4 against 21, 12 held out 4 against 19, 8 more held
  out 1 against 8, "rust ..." and "... library" variants of 8 queries 0
  against 11; the exact name first in all 16 probes. DOMINANT 2, and name
  and description only, were chosen by these measurements. one drop:
  hyperfine from 4th to 20th for "benchmark".
- the merge by title, 9 science searches with 415 hits: 18 hits without a
  doi (or with arxiv's) repeated another engine's title of six words or
  more, and each was the same paper by its authors (Kadiri, Lumley and Ng's
  2018 paper in jmaa and arXiv 2101.12263 among them). different dois under
  one title were other records: preprint versions v16 to v20, ssrn and
  zenodo copies, a congress abstract, and Cell Reports' paper
  10.1016/j.celrep.2013.10.007 with its erratum 10.1016/j.celrep.2013.11.036.
- record apis: their first hits for 9 medical questions were off topic in
  26 of 27 (wegovy the exception); weighed by the share of the query's
  words they show, 26 of the 27 left the top 6. a substring test is noisy
  ("line" in GlaxoSmithKline, "statin" in cilastatin), hence a word under
  five letters only at a word's start (common.tokens_shown). losses:
  "imatinib BCR-ABL" moved pubchem's Imatinib from 2nd to 8th and openfda's
  label out of the top 10, and "statin myopathy" raised Recarbrio
  (cilastatin).
- crossref answered 429 to the last 3 of about 15 minutes of science
  searches 25 s apart, after 5 lookups, two of them about 2 s apart.
- chembl's drug_indication has no /search (404); `only` works, and
  order_by can be given twice. rows: type 2 diabetes 374 (52 approved),
  breast cancer 892, asthma 296; EGFR, FGFR3 and BRAF none, HER2 22 ("HER2
  Positive Breast Carcinoma"). "bladder cancer" also matches "gallbladder
  cancer"; rheumatoid arthritis and lung cancer match only by efo term,
  depression better by mesh heading; with indication_refs an answer is about
  3 kb a row. molecule.json and mechanism.json take
  molecule_chembl_id__in. the top 5 before and after: "type 2 diabetes"
  CAMKK1, botulinum toxin A ... against albiglutide, dapagliflozin,
  liraglutide, ticagrelor, alogliptin; "breast cancer" BRCA1,
  aquacobalamin ... against sacituzumab govitecan, atezolizumab,
  everolimus, epirubicin, lapatinib; drug names as before.
- ema's report: 93 records without active_substance, 57 without substance
  and inn. the top 5 before and after: "EGFR" Erbitux, Avastin, Tarceva,
  Yervoy, Stivarga against Aumseqa, Rybrevant, Giotrif, Tagrisso, Lazcluze;
  "HER2" MabThera, Herceptin, Zypadhera, Imlygic, Spherox against Enhertu,
  Tukysa, Kadcyla, Nerlynx, Perjeta.
- rxclass: the epc list holds 762 classes in 68 kb. byName knows "SSRI",
  "DPP-4 inhibitors" and "ACE inhibitors" (the va's classes), not statin(s),
  beta blocker(s) or "ACE inhibitor"; its spelling suggestion for "statin"
  is nystatin, and all 45 approximateTerm candidates for "statin" are
  nystatin or its brands. before and after: "statin" nothing against
  HMG-CoA Reductase Inhibitor with its 7 drugs, "beta blocker" nothing
  against a class of 15, "ACE inhibitor" nothing against one of 14,
  "atorvastatine" nothing against atorvastatin's classes.
- forums beyond reddit (measured 2026-12-01 on google's search element,
  startpage and yahoo): "<topic> forum" in the query's language is what
  surfaces small forums. "peptide nasal sprays forum" gave threads on
  theironden, evolutionary.org, elitefitness, anabolicminds and
  peptidecritic; "semax nasal spray forum" on longecity, glp1forum,
  looksmax, thinksteroids and professionalmuscle. footprint dorks did not
  work there: `(inurl:forum OR inurl:thread OR inurl:viewtopic ...)` gave 0
  results on google and brave's redirect links only; "<topic> blog" gave
  vendor blogs (stemcodepeptides, pepedhub, americanpeptides), so research
  asks no blog angle. startpage serves google's index and duckduckgo and
  yahoo serve bing's: two angle engines of one index found the same pages,
  and yahoo alone had the peptide spray roundup first for "best peptide
  nasal sprays 2026". a search's first 8 hits are too few to read its
  category from: the same query gave "nasal sprays" from them and "peptide
  nasal sprays" from all 32 its engines returned, while the tail of that
  pool also held off-topic pages (instant coffee guides for a mushroom
  coffee query), hence the rule that a counted hit and the category keep a
  word that stands before the query's head noun.

## 4. walled sites and their routes

| site | a plain client gets | routes that work (2026-09-29) | tried and dropped |
|---|---|---|---|
| reddit | www: "prove your humanity" page, or a form its own script submits (solution = a token doubled); `.json`: 403; `old.reddit.com`: redirect to `/login?reason=lor2`; rss: 403 "blocked by network security" | reddit itself (answers its javascript check; the post page and 2 further comment pages, 2026-11-28: a comment fragment ends with a "View more comments" button, a form that posts a cursor, where the post page has a lazy loader, and a reader of the loader alone stopped after one page); redlib (2 of 7: redlib.catsarch.com, safereddit.com), whole thread with comments; arctic shift api (`/api/posts/ids`, `/api/comments/tree`), may lag new posts; pullpush api (100 comments). a search of posts (`/search`): reddit itself answered 403, and 3 of 9 redlib instances served their search page (redlib.hbubli.cc, utilibre.org, zanity.net; 2026-11-28), read as the posts with their reddit addresses | claude code's WebSearch and WebFetch are refused by reddit entirely |
| x | a javascript app | fxtwitter api (`api.fxtwitter.com/{user}/status/{id}`, `/status/{id}` for `x.com/i/status/...`, `/{user}` for a profile): text, counts, community note, quote, no replies; nitter (1 of 7, nitter.tiekoetter.com, later behind anubis) for timelines | `api.fixupx.com` (no such host: fixupx.com only serves embeds), vxtwitter api (cloudflare 403), xcancel (http 451), nitter instances behind anubis `preact` |
| youtube | the only text is the footer | youtube's player api `youtubei/v1/player` with the android client (`20.10.38`): title, channel, views, length, description, caption tracks; a track's `baseUrl` minus `&fmt=srv3` returns timed text (escaped twice); invidious html (2 of 7). once youtube retires that client version, the player api answers with a playability error and invidious carries: `YOUTUBE_CLIENT` (sites/youtube.py) then needs a current version | web client caption urls (empty: they need a proof-of-origin token), `WEB_EMBEDDED_PLAYER` and `TVHTML5_SIMPLY_EMBEDDED_PLAYER` clients (playability error), invidious captions api (empty) and comments api (500), piped (needs javascript). summaries: there is no public api; claude summarizes the transcript |
| instagram | a javascript app | kittygram (3 of 8; profile text, post captions), instagram's own `/p/{code}/embed/captioned/` | proxigram (0 of 5) |
| tiktok | a captcha wall | the page's own data (`__UNIVERSAL_DATA_FOR_REHYDRATION__`): a video's facts and the transcript of its webvtt caption track (2026-12-04), a profile's bio and counts; tiktok's oembed (`tiktok.com/oembed?url=`): a video's caption and author | `embed/v2` (500), proxitok (0 of 14) |
| threads | a javascript app (`og:description` holds the post) | `{post url}/embed`: the post and its counts | |
| bluesky | a javascript app (`og:description` holds the post) | `public.api.bsky.app/xrpc/app.bsky.feed.getPostThread`: the post and its replies | |
| stack exchange | 403 | the stack exchange api: question and 30 answers by votes; 300 requests a day per address without a key; honours `backoff` | anonymousoverflow (1 of 34 alive, 25 s per page) |
| medium | free posts read directly | libmedium (1 of 5) only when the direct read is thin or fails | scribe (mostly dead or behind bot checks) |
| telegram | `t.me/s/{channel}` reads directly; a single post's page holds only its preview | a post (`t.me/{channel}/{id}`) through its embed page `?embed=1`: text, date, views | |
| naver blog | the post sits in a frame the page builds by javascript (no readable text) | the mobile page `m.blog.naver.com/{id}/{post}` carries the post; `PostView.naver?blogId=&logNo=` maps to it too | |
| crates.io | a javascript app (73 characters of text) | `crates.io/api/v1/crates/{name}?include=default_version` for the facts; `/{version}/readme`, asked for json, names where the rendered readme lives | the full crate answer lists every version: 440 kb for serde |
| pubmed | a cookie check, http 203 "cookies must be enabled", whose script sets a cookie and reloads | ncbi's `efetch.fcgi?db=pubmed` as xml (since 2026-11-28): the record with its labelled abstract, mesh terms, substances, trial registrations and retractions, then the open pmc full text. efetch's pmc jats answered in 0.3 to 0.4 s, europe pmc's fullTextXML in 28 s for one article and with http 500 after 12 s for another; a `pmc-release` date in the xml is the end of an embargo; an unknown pmid answers an empty `PubmedArticleSet` at http 200 (2026-11-28) | efetch's text form (`rettype=abstract&retmode=text`): it puts every author, collaborator and affiliation before the abstract, and thor's record (37870920) came as 1,835 characters of names in a research read of 3,000, its abstract cut off (2026-11-28) |
| pmc | the article page and its pdf behind a javascript cookie wall; the jina reader read them (2026-11-28) | ncbi efetch's jats xml of the pmcid: title, abstract, body, tables as rows | |
| pub2web journals (eurosurveillance, microbiologyresearch, annual reviews and five more, `papers.PUB2WEB`) | a shell: "Full text loading..." where its script puts the article | #itemFullTextId's `data-fullTexturl` (lexbor lowercases attribute names: `data-fulltexturl`) answers with a signed docserver address, and the docserver with the article's html, whose tables are captions; each table's rows sit on its own page, `/content/table/<doi>.tN` (seen live on eurosurveillance, 2026-11-28) | |
| kinopoisk | a 504 "Матрица перезагружается" that sets cookies, then a 302 to `sso.passport.yandex.ru/push` that sets `disable_server_sso_redirect`, then the page at 200; the cookies hold (2026-11-28) | the page itself past those two hops, the sso hop never followed: its schema.org data (ld+json) and the `data-test-id` rows of its table of facts | following the redirect: yandex's sso page is javascript with no readable text (2026-10-05) |
| quora | captcha | the data the page pushes into its relay store (ported 2026-11-25) | quetre (0 of 22) |
| imdb | aws waf "verify that you're not a robot" | imdb's public graphql api, the one its pages load from (ported 2026-11-25) | libremdb (0 of 23) |
| bilibili | page metadata is a javascript template | the view and comment apis from a session that opened the home page first for buvid3 (ported 2026-11-25) | the api asked cold (412, "risk control") |
| zhihu, tieba | 403 | none | zhihu api (403, needs a signed header) |
| chinese government sites (nhc.gov.cn) | http 412 with ruishu's javascript challenge: a 3,987-byte page whose script (`$_ts`) builds the cookie the reload must carry (eval run 2026-11-27) | the jina reader read the page; the browser runs the script (2026-11-28) | the warm-up and the five other profiles: 412 again, about 6 s; tolls.RUISHU names the challenge, and fetch skips them |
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
  redlib breaks that rule: it serves its own failures as http 404 too, its
  error page titled `Error: <words>` ("Error: Reddit blocked this request
  (403 Forbidden)", "Error: DynamicSearch returned 429 Too Many Requests",
  seen 2026-11-28). since 2026-11-28 a 400, 404 or 410 whose page's title
  names a refusal (401, 403, 429, blocked, too many requests, rate limited;
  `frontends.upstream_refused`) parks the instance: six hours for a block,
  30 minutes for a 429.
- reddit ignores the slug: `/comments/{id}/anything/` resolves to the post.

facts of the third round of 2026-11-28 about walled sites and paper routes:

- autoopt.ru redirects a plain client to `/site/check?return_url=<the asked
  path>`, a captcha page titled "Проверка" (1,770 characters of html);
  fetch reads such an address as a wall and asks the archives first.
- annualreviews (pub2web): the raw page carries "Full text loading..." and
  `data-fullTexturl`; the reader got 85,280 characters and 2 of 3 tables
  (table 2's cells are pictures). its fragment lists the authors as
  "; ; ; " and indents its references. a paywalled pub2web article gives a
  guest no fragment (bentham's abstract page, 1,058 characters).
- ssrn: a Delivery.cfm pdf address cleared cloudflare's check after 20 s in
  camoufox, then redirected to the abstract page (1,793 characters), with
  the clearance cookie too.
- a camoufox start without the cached gpu probe took over 59 s, twice, with
  35 camoufox processes of other sessions running.
- shadow libraries for doi 10.2174/1381612825666190716110919: sci-hub.se and
  annas-archive.org did not resolve, sci-hub.ru and .wf answered a bot wall,
  .ee cloudflare's 403, .st loaded without a pdf link, libgen.is gave no
  answer within 10 s.
- openalex: a work's lookup costs no credits (the remaining count stayed at
  790), a search costs 10; help.openalex.org/api/errors names the
  heavy-search limits and the reasonless 429 under load as search-only, while
  requests_per_second counts every request.

facts of 2026-11-29 about walled sites and paper routes:

- ncbi's bookshelf: the livertox chapter NBK548700 read directly on
  2026-11-28 (http 200, 5,889 characters, about 800 of them ncbi's sidebar
  at the end). on 2026-11-29 its page answered a recaptcha check to curl,
  weltsuche and the jina reader; the rescues got the wayback machine's copy
  of 2026-05-09 in about 9 s, and an hour later a fresh session read the
  page directly. the wayback machine's copy of 2026-10-04 is the recaptcha
  page. efetch with db=books returns ids only; europe pmc's fullTextXML
  answers 500 for NBK ids, but its search record carries `bookid` and
  `hasBook`. fetch of pubmed/31644010 went from 856 to 5,383 characters,
  paper("31644010") from no text to 4,483 (fulltext_via ncbi bookshelf),
  and genereviews' NBK1152 came to 95,193 characters.

- **amazon's not-found page** (2026-11-29, live): a product address that
  does not exist (a guessed asin: amazon.de/dp/B0ZZZZZZZZ) answers http 404
  with amazon's own page, "Looking for something? ... not a functioning page
  on our site", linked `ref=cs_404_logo` and `ref=cs_404_link` in every
  store. like every amazon error page it carries the automated-access
  notice (api-services-support@amazon.com), which net.STRONG_MARKERS held as
  a wall marker, so a guessed asin read as "blocked: a bot wall" and sent a
  search the wrong way. net.challenge_marker now passes the notice over on
  that page (net.AMAZON_NOT_FOUND), and the product reader says there is no
  product at the address. amazon's real walls are the 503 automated-access
  page, the image captcha and the "continue shopping" interstitial; a
  second request the same day met aws waf's javascript challenge on the
  store's front page.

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
  the toll urls are vetted and never follow redirects. since 2026-11-28 a
  child process solves the toll (`python -I -c anubis._SOLVER`, tied to the
  server where the system allows it, and killed when the toll is given
  up): at difficulty 6, on the same
  nonce 2,305,738, three solves in a thread took 9.0, 17.7 and 34.6 s while
  the event loop's own work ran 1.6 to 3.1 times slower and its sleeps came
  up to 593 ms late (p99); in the child they took 9.8, 9.95 and 13.2 s, the
  loop's work 1.02 to 1.21 times slower, p99 78 to 135 ms (measured).
- **archive.today's names.** archive.ph was nxdomain through two resolvers,
  9.9.9.9 among them, while 1.1.1.1 and 8.8.8.8 answered (2026-11-24):
  archive.today's name servers answer resolvers that send no edns client
  subnet badly. dns.google's json api answered archive.ph in 0.09 s, with
  another address than the system's resolver gave, and a request pinned to
  that address (curl's `RESOLVE`) got archive.ph's front page at http 200
  under its own sni and host name (curl_cffi 0.16.3, 2026-11-28). every hop
  is resolved by `net.vet_url` before any request, so the fallback lives
  there: a name in `net.DOH_NAMES` (fetch adds archive.today's) that the
  system's resolver cannot find is asked of dns.google, its answer vetted
  and pinned like any other, and the page's notes name the resolver.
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
  `decompose()` on nested matches. its `text(separator=" ")` puts the
  separator between every two text nodes, inline ones too: `a <b>x</b>, y`
  reads `a  x , y` (selectolax 0.4, 2026-11-28). trafilatura judges a paragraph under 30
  characters (60 when it ends its block) by its links and drops one with two
  links or more, nearly all short, as a link farm: anond.hatelabo.jp's
  keyword links cost a post 6 of its 19 lines. a short paragraph of running
  text (more letters outside its links than in them) has its links unwrapped
  first (`fetch.LINK_TEST_MAX_CHARS`); a longer one keeps them, since
  readability and justext weigh links: with long paragraphs unwrapped too,
  wordpress.org/news came back as its footer widgets (nine pages measured,
  2026-11-28). the metadata is read before the unwrap, which drops a byline's
  `<a rel="author">` and the author with it (review 2026-11-28).
- **extraction in a worker process.** in a thread of the server the
  extraction ran on after fetch stopped waiting for it at 40 s, a
  pathological page for minutes, and every other call of the session
  waited for the gil meanwhile. since 2026-11-28 a body over 64 kb, a body
  kept on disk, a pdf and a gzip body are extracted in a child process
  (`extractworker.py`, `python -I`) that fetch kills 40 s after it has the
  body. measured that day: a worker started in 3.8 s, as importing
  weltsuche.fetch takes 3 to 4 s on a loaded machine; a warm one added 8 ms
  a page and held about 70 mb of private memory. ocr changes that: a fresh
  worker committed 65 mb, one reading a two-page scan by ocr 863 mb at its
  peak, and 504 mb stayed committed while it idled, so a worker that ran
  ocr ends after the job (ending one took 0.4 s; measured 2026-11-28). an
  image goes to a worker whatever its size. each job names the data
  folder's `ocr/`: without it a worker could not download the russian or
  korean recognizer, and a russian scan (su1000000a1) came to 1,256
  characters through the command line against 9,329 with it (2026-11-28).
- **thin pages.** under 500 characters from more than 20 kb of html is a
  javascript page: a note, and the meta description (smzdm's carried the whole
  argument). embeds are short by design and exempt.
- **downloads.** curl_cffi's streaming `aclose()` waits for the whole
  transfer: after a cut, `resp.quit_now.set()` makes curl abort at its next
  chunk; the read has an overall `TIMEOUT_S`; content types that are not text
  (audio, video, images, archives) are refused from the headers before any
  byte is read (a radio stream never ends).
- **pdf.** a cut pdf cannot be parsed (refused past `PDF_MAX_BYTES`, 2 gb,
  since pdfs are read from disk page by page; past `FETCH_MAX_BYTES`, 32 mb,
  before); "encrypted" pdfs mostly open with an empty password; a pdf that
  gives no text is an error, not an empty success (`the pdf gave no text: no
  text layer, and ocr read none`, since 2026-11-28); unreadable pages are
  counted in a note.
- **pdfium and ocr (2026-11-28).** pdftext reads a page from pdfium's text
  layer when pypdf gives it no text or text that is none (`(cid:)` codes,
  private-use, control characters or U+FFFD past 10 percent, mojibake, one
  letter a line, letters spaced apart, words run together; vertical cjk
  exempt; no false alarm on 175 good pages), and by ocr when pdfium's is bad
  too; pdfium also reads the pages pypdf does not reach in time, 5 to 12
  times faster, and a page of broken lines when its own lines are at least
  twice as long. ocr is rapidocr 3.10 on onnxruntime 1.32, each page drawn
  at 1600 px by pypdfium2 5.15. pp-ocrv6 small reads chinese, english,
  japanese and 46 latin-script languages; under it russian came back as
  blanks and korean as nothing, so pp-ocrv5's east slavic (7.9 mb) and
  korean (13.5 mb) recognizers download from modelscope on first use (both
  in 2 to 3 s), pinned by sha256. its 0/180 line classifier flipped hangul
  lines and is off, and pp-ocrv6 small's detector merges two columns about a
  letter apart (pp-ocrv5 mobile's does not), so lines are split at a column
  gap and read in xy-cut order. live: a uspto scan went from 0 to 12,928
  characters (4 pages by ocr, 35 s), cn1035458a from 0 to 4,084 characters
  of accurate chinese (43 s), a 1960 j-stage text layer "も す る 。" to
  "もする。けれども，", and a chinese civil code of broken lines came through
  pdfium as 115,684 characters (28 s). us pdfs on google patents carry
  google's ocr layer; cn and su ones (pdfsharp) and uspto's downloadPdf
  ones are images only. memory: one page at 1600 px took about 400 mb of
  working set and 330 mb of commit, pdfium's first render commits about 0.4
  gb that the process keeps, and after a pdf read by ocr about 0.5 gb stayed
  committed (peak about 1.0 gb). a dense page took about 25 s of one core
  under load; pp-ocrv6 tiny is 4 times faster but reads no kana.
- **legacy hindi fonts (2026-11-29).** pdfs set in kruti dev 010 and devlys
  010 (made with word, openoffice and aksharnaveen) draw श् at the codes 145
  and 146 ("fo’o" is विश्व, "U;k;k/kh’k" न्यायाधीश), where sil's
  KrutiDev010.map and technical hindi read ष्; sil gives kruti dev 011 the
  श् reading. the tables follow sil's KrutiDev010.map 1.3 and its draft
  W-C-905.map 0.61 (github.com/silnrsi/wsresources, scripts/Deva/legacy)
  and the technical hindi converters
  (github.com/sanskrit-coders/tech_hindi_font_converters); where they
  disagree, the glyphs real pdfs draw decided. ncert's books are set in
  Walkman-Chanakya905 (lhmh106.pdf, jhks101.pdf), which follows sil's draft
  above code 127; a 'Q' after a letter adds a hook (oQ क, iQ फ, mQ ऊ, jQ
  रु). font names seen: "BAAAAA+KrutiDev010" (truetype with a tounicode
  map), "ABCDEE+Kruti Dev 010" and "DevLys 010" (winansi, also type0
  identity-h with tounicode), "Walkman-Chanakya905Normal" and its Bold
  (type1, winansi); pypdf gives cp1252 characters for all of them, and
  pypdf 6.19's visitor_text passes a form's text twice. devanagari
  characters before and after: a chhatarpur court order (kruti dev, 32
  pages) 0 against 61,829; a rajasthan letter (devlys, 10 pages) 0 against
  16,344; a sirohi notice (devlys, kruti dev and mangal) 53 against 773; two
  apeda notices 0 against 968 and 0 against 1,365; ncert's maths chapter 6
  (walkman, 41 pages) 0 against 31,207 and its hindi chapter 1 (9 pages) 0
  against 5,337. 20 samples of round 3, 3 courts.go.jp pdfs and 3 hindi
  newspaper pdfs read the same before and after.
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
  looser pattern of a number, a capitalized word and a comma took numbered
  steps ("1. First, collect") and table rows ("1. Verstappen, Red Bull") for
  entries (2026-11-28). trafilatura writes an html reference list as "- "
  items (nature, mdpi), so list items count as entries too, next to `(1)`
  and `1)` numbering, ieee's initials first, apa (also unnumbered), gost's
  cyrillic, gb/t 7714's `[J]`, japanese names and a year wrapped onto the
  next line, each linear on a hostile line; mla, harvard and chicago
  entries are not known (a shortcut in the code). passages that mention as
  many distinct focus words rank by page order, no longer by their sum of
  mentions: on the cached mhlw pdf of eval science-ja-salt-intake-2019-mhlw
  that picks offsets 7618, 37244, 37799 and 38397, which hold 10.1g, 10.9
  and 280.5 (offline, 2026-11-28; the eval run after it is open).
- **research's refocus.** a long page read without focus comes as its
  passages for the words of its query that its titles lack only when those
  name more passages than fit, else as its passages for the whole query. on
  github's steam-for-linux issue 3671 (30,362 characters) "folder" was all
  the titles left: its 5 passages filled 2,468 of 6,000 characters without
  the rm -rf line, the whole query's passages (5,976) held it, and a merge
  of the two came to 3,683 without it (measured 2026-11-28). when those
  words name more passages than fit, those that name more of the whole
  query come first (focus_then); deciding that with focus_then on the first
  read broke both all-fit cases (offline, 2026-11-28).
- **research's opening.** a page whose titles carry its whole query is read
  at the whole share first and keeps that read when _focus picks the opening
  itself; room kept for the opening up front cost hacker news item 8863 two
  passages (5,656 against 5,998 characters, measured 2026-11-28).
- **research's lead (2026-11-29).** measured offline on the eval cache of
  2026-11-28: reddit thread 6ez8ag gained its story (0 of the 3 strings
  asked for against 3 of 3); stack overflow 69692842 came with its accepted
  answer whole, 78593700 with all 6 answers and the fix 2.7.4 (2,338
  against 3,413 of 6,000 characters); 10 other long pages came byte for
  byte as before. a stack overflow question often outruns a share alone
  (78905620: 7,438 characters, 78593700: 6,126). algolia's api orders
  hacker news comments otherwise than the item page (8863: BrandonM's
  curlftpfs comment at 6,436 of 26,606 characters). forums.py numbers a
  later phpbb page's posts from the url's `start` (start=20 gives #21) and
  leaves a later page without it unnumbered.
- **per_site caps every search.** a search limited to sites too: in a
  replay of the eval run's searches (2026-11-28), reading such a search past
  per_site changed 4 of 49 research calls, and general-de-geg-2023-bgbl read
  the 2026 amendment's pdf, its trap, in place of de.wikipedia. a caller
  who wants more of one site sets per_site.
- **research's time and walls.** in a research call on erdafitinib
  (read=12, 2026-11-28) the searches took 12.5 s and 8 pages were in by
  29.4 s, while doi.org/10.1200/adn.23.201420 (cloudflare in front of
  ascopubs) took 117 s: direct 1.0, warm-up 10.8, profiles 1.0, jina 0.4,
  the browser 60.1, wayback 2.3, archive.today 0.9 and the open copy 40.3 s.
  the next doi.org link (scienceopen) ran from 130 to 240 s (its rescue
  49.8 s, the browser 40.3 of them; the open copy 58.8 s, libgen.is a
  connect timeout of 22.7 s of them), two more doi.org links never started,
  and the passages of all 8 pages were picked at 240.0 s, 0.02 s past the
  call's end. since then the first read keeps the second reads' reserve,
  the shadow lookups run at once, and fetch_many reads the doi links of
  different registrants side by side. a doi.org link's wall belongs to the
  publisher it leads to: the failed page's `via` names it (ascopubs.org,
  scienceopen.com), and research counts the wall under that site. since
  2026-11-28 the wall also counts under the doi link's registrant
  (doi.org/10.1200), whose other links lead to the same publisher. a live
  call after the replacement moved into fetch_many (2026-11-28: pubmed,
  europepmc and crossref, 4 queries, read=12, per_site=4, focus) took 210 s
  of its 240; its fetch_many ran from 38.7 to 210.0 s, the whole 171.3 s it
  was given. doi.org/10.1200/adn.23.201420 failed at 155.7 s (403, "just a
  moment", through dailynews.ascopubs.org), and
  doi.org/10.1158/1538-7445.am2021-1928 started in its place at once, with
  54 s left, and did not finish. 0 of its 13 pages carried fetch_many's
  `focus not applied` note (8 of 12 in a call of the round before, earlier
  that day), so research's re-pick of their passages from the page cache
  was removed. since 2026-11-28 fetch_many hands back the pages read in
  place of others in the order `replace` named them, and research pairs
  them by place (before, in the order their reads started, two that
  failed together put them out of order).
- **one paper, one read.** research takes hits that share an address or a
  doi for one page, also through a third hit that names both: by shared
  keys alone, web's hit on pubmed's page and crossref's doi.org link of one
  paper were two pages when pubmed's own hit, which names both, came after
  them in pick's order (union-find over every search's hits, 2026-11-28).
  one article with two dois led to one page read twice (10.36469/001c.120954
  and 10.36469/jheor.2024.120954, the same jheor.org page of 28,730
  characters), and two stack overflow addresses of one question to one
  api read twice: since 2026-11-28 research knows each page by where it
  was read (`via`, else its address; an api page by its api address and
  its text, since youtube's player api answers every video at one
  address) and any page of 500 characters or more by its text too; a
  repeat gives its slot to the next spare, with a skipped line that names
  the page it repeats.
- **paper's routes (2026-11-28).** core's keyless api gives an address 100
  tokens a day and 10 a minute and no full text without a login, and names
  its reset in `x-ratelimit-retry-after` as an iso time (api.core.ac.uk's
  docs, read 2026-11-28). a single work's lookup costs nothing of
  openalex's daily budget (help.openalex.org/api/authentication).
- **the browser (2026-11-28).** cloudflare's interactive check (`cType:
  'interactive'`) is a captcha and is not waited on (`browser.CF_INTERACTIVE`);
  its managed check cleared after 18 s of an unchanged page on ssrn, so a
  10 s bound on an unchanged page was tried and taken out again. a warm-up
  whose front page stays a wall no longer reloads the page
  (redlib.cow.rip: 27 s, 59 s before). the browser reads a pdf that a page
  serves as an attachment download (arxiv and mdpi read; ssrn gave its
  abstract page; a pdf.js viewer showed only its interface strings, so
  since 2026-11-28 fetch reads a viewer's address as the pdf its `file`
  parameter names, `fetch._viewed_pdf`). ejournal.upi.edu is behind
  cloudflare for every profile, the jina reader and the browser
  (2026-11-28).
- **a pdf address that lands on its abstract page (2026-11-29).** ssrn's
  `Delivery.cfm?abstractid=3557504&mirid=1` answers 403 (cloudflare's
  check), which clears after 14 to 20 s, then a 302 to
  `papers.cfm?abstract_id=3557504` (200, html). that page's
  citation_pdf_url is `Delivery.cfm?abstractid=3557504`, and the href of its
  `a.button-link.primary` is the address asked for (in the wayback
  machine's copy of 2025-12-04 it was
  `Delivery.cfm/SSRN_ID3574729_code302968.pdf?...`); "Open PDF in Browser"
  adds `type=2`. playwright's pointer click on the button timed out after
  5 s, since onetrust's `.onetrust-pc-dark-filter` overlay takes the
  pointer events; a dom `element.click()` worked: a 302 to
  download.ssrn.com (an attachment), the download 1.1 s after the click,
  1,443,245 bytes of `%PDF-1.5`, and fetch with route=browser gave 59,176
  characters. BROWSER_CHALLENGE_S, 20 s, was exactly ssrn's check, so the
  page a check lets through now settles within what is left of the
  render's time (browser._visit).
- **a redirect to a sign-in form (2026-11-28).** the guide to
  pharmacology's deep links redirect to `/login.jsp`, which answers http
  200 with the title "GtoPdb Login", and fetch kept that form as the page.
  such a load is a wall now (`blocked: the link led to a sign-in page`,
  `fetch._signed_out`: the form's path, or a title that is the words of
  signing in), and the rescues ask the archives first, whose copies from
  before the login hold the page.
- **inspect's captures (2026-11-28).** `page.on("websocket")` with
  `framesent` and `framereceived` fires in camoufox 0.5.9 with playwright
  1.62 although the context routes websockets through
  `route_web_socket` (echo.websocket.org: 4 frames sent, 5 received, 9 in
  the HAR file). docsearch on playwright.dev queries at every keystroke:
  its first request to `-dsn.algolia.net` was aborted (NS_BINDING_ABORTED)
  and retried on `-3.algolianet.com` with 200; `search="locator"` with
  `wait_for="algolia"` captured 14 algolia calls, call 14 sent again through
  `from_capture` from new processes answered, with a patched body
  ("Fixtures"), and the call-14.py it wrote ran with 200; the algolia key
  was in no reply. the replay jar takes only cookies within the registrable
  domain of a host called (`inspect_tool._bound`); before, a cookie set for
  a public suffix could be imported.
- **inspect's script scan (2026-11-29, live).** playwright.dev serves
  `<script src=/assets/js/main.4f2f796b.js defer>` unquoted; its algolia
  config (`{indexName:"playwright-nodejs",appId:...,apiKey:...}`) is in
  main.js, while the page only preconnects to the dsn host, and a POST to
  /1/indexes/playwright-nodejs/query answered 200. typesense.org/docs
  (vitepress 1.6.4) carries its typesense config inline in
  `__VP_SITE_DATA__=JSON.parse("...")` with escaped quotes (host
  01brzocp328nd4xvp.a1.typesense.net, collection typesense_docs), and a GET
  of `.../documents/search?q=*&query_by=...` with X-TYPESENSE-API-KEY
  answered 200. pymeilisearch.docs.ansys.com carries a meilisearch config
  inline (`var HOST_URL`, `API_KEY`, `indexUid`, `docsSearchBar(...)`), whose
  host backend.search.pyansys.com does not resolve. www.galaxus.de serves
  its app from static03.galaxus.com (hence the rule for a site's name under
  another suffix), and its own host akamai bot manager's scripts.
  playwright.dev's main.js holds 743 "/api/" strings, every one a route of
  its docs. a leading `(?<![\w$])` lookbehind took `_CALL` from 114 to 282
  ms on 3 mb, so the name's start is checked after the match, and
  str.lower() of 3 mb of non-ascii text takes about 50 ms.
  scans: playwright.dev 4 requests, 669,354 characters, 18 s, 1 algolia key
  (its replay 200); in the browser's place, typesense's docs 5 requests,
  1.03 million characters, 24 s, 1 key (replay 200, `found` 37,303),
  pymeilisearch 9 requests, 1.79 million, 48 s, 1 key (its host does not
  resolve), galaxus.de 9 requests, 1.60 million, 46 s, 17 endpoints,
  allbirds.com 9 requests, 1.29 million, 49 s, 11 endpoints. the most
  hostile 3 mb took one pattern at most 539 ms, a whole scan_text 0.5 to
  1.1 s in a thread.

facts of the third round of 2026-11-28 about reading documents:

- djvu: the published djvu v3 specification's decoder figure is wrong in two
  places, shown on real files: the zp coder changes state on a
  most-probable decision only when that decision renormalizes, and a code
  equal to the boundary counts as the most-probable side. its printed state
  table has 8 ocr slips, and state 163 prints "0x011?" (0x0117, as an
  independent transcription, the djvu_zp crate, has it).
- iwork 2013 and later: text storages are message type 2001, field 3; sheet
  names type 2, field 1; table names type 6001, field 8; cell strings type
  6005 with list type 1 (pages 5, numbers 3 and keynote 6 files).
- korea's e-government framework serves every attachment as
  application/x-msdownload (an .hwp of mois.go.kr); fetch lets the bytes
  decide for that type.
- japanese court pdfs: a font without a ToUnicode map (ms-mincho, type0,
  identity-h) reads as glyph ids through pypdf; pdfium maps it, but draws
  nothing for a cjk font the file does not embed, so ocr cannot help there.
- ocr of vertical japanese: neighbouring column boxes overlap by 3 to 10 px,
  so columns group by an overlap of half the median column width.
- pp-ocrv6 tiny against small, cpu seconds and character error rate under
  load: the bert paper 45.0 against 110.5 s at 1.02 % both, a 1925 us patent
  scan 28.5 against 94.5 s at 8.6 % against 4.4 % (tiny detector and
  recognizer); small stays.
- visible_text's spacing between inline neighbours reads each element's
  last and first character from one walk (text._ends): asked element by
  element, text(deep=True) took 31 s for 20,000 nested spans (2026-11-24),
  and a first cache of letters instead of characters read "foo.bar" across
  two links as "foo .bar" (20,000 random pages compared, 2026-11-28).

facts of 2026-11-29 about reading documents:

- hwpx is a zip whose stored `mimetype` member comes first and holds
  application/hwp+zip; its sections are Contents/sectionN.xml. the spine
  and title in content.hpf cannot be trusted: a commission's release marked
  section0 `linear="no"`, and its titles were a template's "ㅇㅇ지주".
  fsc.go.kr serves .hwpx as application/octet-stream with a
  Content-Disposition name, and the .hwp and .hwpx of one release read the
  same (10,779 characters).
- numbers 2013: a row carries both copies of its cells, chosen by field 5
  of TileRowInfo; a tile's field 7 is unreliable (numbers-parser writes 0,
  with dummy pre-bnc buffers); rich-text cell storages sit in the
  Index/Tables/ archives; dates are seconds since 2001-01-01. numbers 2009:
  the first cell carries `sf:ct="0"`, and a formula caches its result in
  `sf:r`.
- djvu: the internet archive's derived djvu on wikimedia commons
  (bookofnewengla00drak) is iw44 alone, with no mask; dlibra serves indirect
  documents with separate .djbz dictionaries, as image/x.djvu; djvulibre's
  page decoder codes no pixels for library-only refinements. jb2 in pure
  python: a typical text page 0.12 to 0.8 s of cpu and 1 to 7 mb, a
  screenshot page of 7.1 million pixels 2.9 s. 1,500 mutated djvu files and
  3,000 mutated hwpx and numbers files raised nothing but DocumentError.
- rapidocr 3.10 shrinks a picture past its Global.max_side_len (2000)
  before detection. the 1907 ndl spread (pid 888727) at PAGE_SIDE 1600
  misread 33 of 814 characters in 4.6 s at a 409 mb peak, at 2000 32 in 5.0
  s at 559 mb, at 2400 (the cap raised) 33 in 7.4 s at 758 mb: 1600 stays.
- courts.go.jp's ms-mincho pdfs in 90msp-RKSJ-H are drawn blank by pdfium
  (0 dark pixels), and pypdf cannot decode them ("Advanced encoding
  /90msp-RKSJ-H not implemented").
- extraction against sharp-search's 61 walled pages (github.com/Belluxx/sharp-search,
  tests/bots.py; now the `walls` eval category), 2026-12-03 from a vpn exit:
  59 of 61 read, 52 with the page's own phrase in the text before these
  fixes, 55 after them (checked by `page_text`; the four read without it
  are quora, idealista, linkedin and bing, real pages whose text lacks the
  phrase as written). the misses were extraction, not walls:
  - vinted item pages came back as 13,816 characters of cookie consent:
    trafilatura took the consent dialog for the main text. a main text that
    holds no word of the page's title, while the visible text holds two and
    does not show it below them, gives way to the visible text
    (`fetch._misses_title`). over the 195 cached html pages it fires on 38:
    34 vinted items, rlsnet's "are you a health professional" modal (2) and
    fda.gov's front page (2). without the "below them" condition it also
    swapped an article under an `<h1>` outside it, whose text inflects the
    title's words or never repeats them, for the menus (2026-12-03).
  - lesswrong streams its post through react: the body sits in
    `<div hidden id="S:n">` and an inline `$RC("B:n","S:n")` moves it into
    place in the browser. `fetch._streamed_in_place` does that move before
    trafilatura reads the tree (`$RC`, `$RR` and `$RS`, as react's
    ReactFizzConfigDOM.js writes them; a pair whose spot is no `<template>`
    is left alone). `trafilatura.load_html` already dropped the `<!--/$-->`
    comment that ends the fallback, so the fallback ("loading", a skeleton)
    stays in the text after the part.
  - jstor answered a 321-character fastly client challenge whose text sits
    in `<noscript>`; its scripts load from `/_fs-ch-<id>/`, now a wall marker
    as the source quotes it (`"/_fs-ch-`), so a post that names the path is
    no wall.
  - pokemoncenter.com answered imperva's "pardon our interruption" page (616
    characters), read as the page until "made us think you were a bot"
    became a wall phrase.
  - the eval's first check (`all`) passed on every walls case whatever came
    back: fetch echoes the url and the `focus`, and 25 of the 61 phrases sit
    in their url. the cases now check `page_text`, the title and text of the
    pages read.
  - etsy's `<template>` tags are style-only shadow dom: reading them gains
    nothing (checked, dropped).
  - sharp-search sends a bot user agent to some sites; weltsuche sends a
    browser's on every request, so that route was not taken.

## 6. environment and platform gotchas

- **tor.** the expert bundle is pinned (`tor.BUNDLE_VERSION`, `tor.BUNDLES`):
  a new release means copying the new hashes from its
  `sha256sums-signed-build.txt` after `gpg --verify` of the `.asc` against
  EF6E286DDA85EA2A4BA7DE684E2C6E8793298290 (done for 16.0.3 on 2026-11-25,
  signing subkey 022DA248432D2A0E0F54E65E316C1FACD62D07D9). dist.torproject.org
  keeps current versions only; archive.torproject.org/tor-package-archive
  keeps all, and the download falls back there. the windows archive of
  16.0.3 is 23.8 mb and holds tor 0.4.9.17; a fresh bootstrap took 14 s, a
  warm one 6 to 12 s (measured 2026-11-25). windows x86_64 is the one
  platform run so far. the linux and macos bundles of 16.0.3 were checked
  offline on 2026-11-28, without a run: 33,776,202 bytes (linux x86_64) down to
  19,050,462 (macos aarch64), the other two 33,449,466 and 19,595,058; each
  sha256 matches tor.py and sha256sums-signed-build.txt, whose signature
  gpg reported as VALIDSIG 022DA248432D2A0E0F54E65E316C1FACD62D07D9 (the
  primary key EF6E286D...98290, signed 2026-11-24). each holds tor/tor
  (mode 0700) beside its libraries, data/geoip, geoip6, torrc-defaults and
  docs/, linux's a debug/ folder too. linux's tor has no rpath and needs
  libevent-2.1.so.7, libssl.so.3 and libcrypto.so.3 from tor/, libz.so.1
  from the system and glibc 2.17 (x86_64) or 2.27 (aarch64), so tor.py
  sets LD_LIBRARY_PATH; musl systems (alpine) cannot run it. macos's has
  openssl built in and loads @executable_path/libevent-2.1.7.dylib, so
  DYLD_LIBRARY_PATH changes nothing; arm64's is ad-hoc linker-signed
  without the hardened runtime, x86_64's unsigned; the oldest macos is
  10.15 (x86_64) and 11.0 (arm64). there is no linux-i686 bundle.
  `__OwningControllerProcess <pid>` on tor's command line has tor look for
  its owner every 15 s and exit cleanly once it is gone: 7.1 s after its
  owner ended, measured with tor 0.4.9.17 on windows (2026-11-28). on macos,
  where proc.py has no tie for children, that check is the only one.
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
  no SOCS of its own, flights never, and since 2026-11-28 the google engine
  likewise (`google.consent_cookies`), while net.Http reads a page on
  google's consent host for tolls up to `net.GATE_MAX_BYTES` (1 mb).
- **per-request cookies in curl_cffi 0.16.3.** cookies passed to one
  request (`cookies=`) go to curl as host-only cookies and never enter the
  session's jar, which takes only what curl reports as changed
  (`CURLINFO_COOKIECHANGES`, the Set-Cookie headers); curl then sends such a
  cookie next to the jar's domain cookie of the same name. that is how a
  stand-in SOCS shadowed the one google had set (read and measured
  2026-11-28); `net._unshadowed` drops a caller's cookie that a toll's
  answer has set.
- **asyncio subprocesses on windows.** a cancelled `communicate()` leaves
  the pipe transports open ("unclosed transport"); a second
  `communicate()` after `kill()` closes them (2026-11-28).
- **a venv's python on windows.** `.venv\Scripts\python.exe` is a launcher
  that starts the real interpreter as its child; killing the launcher ends
  that child too (2026-11-28). so an extraction worker's `proc.pid` is the
  launcher's, and the python doing the work is its child (2026-11-28).
- **camoufox's install folder.** camoufox 0.5.9 binds its install folder at
  import (multiversion.py lines 19 to 24, utils.py 32 to 33 and 205,
  `__main__.py` 44, geolocation.py 31), so setting
  `camoufox.pkgman.INSTALL_DIR` later moves nothing, and
  `remove_incompatible_data` deletes the folder when it holds files but no
  `.0.5_FLAG`; its download (webdl) has no timeout (read 2026-11-28). the
  install stays where camoufox puts it, and an existing one is reused.
- **pyright and pydantic.** pyright 1.1.408 does not see a positional
  default of pydantic's `Field`: `Field(0, exclude=True)` reads as required,
  `Field(default=0, ...)` does not; models.Query's positional defaults read
  the same (2026-11-28).
- **ocr's packages (2026-11-28).** onnxruntime 1.29 and later send
  telemetry unless `ORT_DISABLE_TELEMETRY=1` is set before it loads; its
  python call to turn it off does not stop it on linux (strata2signal,
  2026-09-28), and windows' official builds trace through etw, which the
  variable does not reach; ocr.py sets the variable at import and calls
  `disable_telemetry_events()` on first load. pdfium is not thread-safe
  across documents (pypdfium2's docs), so pdftext's pdfium calls share one
  lock (`pdftext._PDFIUM`). xlrd writes its warnings to stdout, the mcp
  server's channel, unless it is given a logfile.
- **several sessions, several servers.** every claude code session runs its
  own weltsuche process (several at once are common; the old launcher ran
  three python processes each). they share one ip, one state database
  (`state.db`; a json file under a lock file before 2026-11-28), one cookie
  jar per engine:
  - on windows `os.replace` onto a file another process has open raises
    PermissionError (28 percent of replaces with 2 writers and 3 readers in a
    test): writes retry, and every read-modify-write of a cookie file, and
    the cache's trim, holds a lock file (`msvcrt.locking`, `fcntl.flock` on
    linux); state.db's are sqlite transactions (section 2).
  - a state file that cannot be read must never be written back empty: that
    erased every open breaker for every process.
  - spacing slots are reserved (claimed and dated in one locked step, one
    transaction since 2026-11-28); reading the last time and writing the
    new one separately let processes fire at the same moment.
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
    their health; the install steps (readme, docs/install.md) use `claude mcp list` to build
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
- **ruff.** ruff 0.17.6's default rule set is 407 rules (2026-11-28).
  `ruff check --select RUF100` on its own reports every `noqa` as unused,
  since the rules they name are not selected then: RUF100 only means
  something next to the project's own rules, as plain `ruff check` runs it.
- **datetime.fromisoformat.** `fromisoformat("2024-01-01Z")` raises on
  python 3.12 and 3.14, while `"2024-01-01+00:00"` reads (checked on
  3.14.10, 2026-11-28): code that replaces `Z` by `+00:00` first keeps
  doing so, whatever ruff's FURB162 suggests.
- **git on windows.** `core.autocrlf` would give checkouts crlf; the repo
  pins lf. python's `Path.write_text` writes crlf on windows (text mode
  turns every `\n` into `\r\n`), so a script that writes a tracked file
  uses `write_bytes` (seen 2026-11-28).

facts of the third round of 2026-11-28 about the platform and its services:

- github's anonymous search answers `x-ratelimit-limit` 10 with
  `x-ratelimit-resource` search, and its reset is the answer's Date plus
  60 s. the contents api on searx/engines listed 257 entries (236,975
  bytes) against the core quota (53 of 60 left), up to 1,000 a folder.
- gitea's commit list carries `files` by default (30 commits, 78,120 bytes,
  `x-total-count` 544), and its author objects carry an email and a
  location: the drift watch keeps neither.
- 4get fixed its naver scraper on 2026-11-27, duckduckgo 11-21, brave 11-12
  and 11-13, baidu 11-11, startpage 11-08, google 10-28 to 10-31.
- camoufox 0.5.9: utils binds `host_gpu` from host_rendering and calls it by
  its own name (lines 809 and 1622); install_versioned deletes its folder
  when the download fails, and writes version.json before `set_active` and
  `.0.5_FLAG`.
- on windows a second file descriptor of one file in one process cannot
  take an `LK_NBLCK` lock the first one holds.
- pyright 1.1.408 types `vars(module)` as a MappingProxyType (write through
  `module.__dict__`).

facts of 2026-11-29 about the platform and its services:

- asyncio's timers on windows fire up to a clock tick (15.6 ms) early: the
  clock read after `asyncio.timeout` fired still showed time left, and the
  next redlib instance was asked (a test, 2026-11-29); sites/reddit.py ends
  its walk at the timeout itself.
- engines/reddit.py needs sites, and sites leads back to the engines
  (sites, fetch, papers, search, engines): imported at the top, it had
  search read engines.BROWSER_MIN_S before the engines had set it, so the
  engine imports sites on first use.
- curl_cffi 0.16.3 loads every cookie of a jar into curl's engine on each
  request (COOKIELIST), and curl picks them by domain, path and secure; a
  cookie with an empty domain gets the request's host.
- chromium keeps at most 3,300 cookies (kMaxCookies, cookie_monster.cc);
  rfc 6265bis holds a cookie's name and value to 4,096 octets together, an
  attribute to 1,024 and its life to 400 days (both read 2026-11-29).
- on windows os.readlink of a junction gives its target with the `\\?\`
  prefix, and creating a symlink without the privilege fails with
  WinError 1314.

- **hostile files and inputs, round 4's reviews** (2026-11-29, offline
  repros): random mutation (4,500 files) found none of the parser faults
  that built files did: references named again (a 7.8 kb numbers file whose
  tile list names one tile 1,000 times ran 70 s, now 0.11 s), marks placed
  off the page (a 94-byte djvu ran 50 s, now 0.03 s; jb2's zp coder writes
  100,000 copies of one mark in 55 bytes, 1,818 records a byte, real pages
  0.5 to 0.7), deep nesting (numbers 2009 cells, 70 to 114 s, now 2.8 s)
  and huge numbers in names (python's int() refuses more than 4,300
  digits). zipfile lets a member name appear twice and reads the last one.
  rapidocr fails on a picture under 32 px across at the size it reads it,
  and pads only wide pictures past 8:1: a 1600x3 strip became a 16000x4000
  canvas and 3 gb of commit, so ocr.py pads past 4:1 itself (about 720 mb
  now). the legacy hindi patterns were quadratic (9.2 s on 8,000
  characters) until possessive repeats and start anchors made them linear.
  masking a login value costs about 0.33 ms per character that is no ascii
  letter or digit to compile; 1,000 `{cookie:NAME}` values over a 60 kb
  answer froze the event loop 253 s before the caps (MASK_MAX_SECRETS,
  MASK_MAX_ESCAPES) and the compile in a thread. with curl_cffi 0.16.3 a
  Set-Cookie of the same name and path with Domain=a.example replaces the
  host-only cookie. inspect's script scan stalled the loop 11 s on a page
  naming 96,000 scripts until its weighing moved to a thread; re holds the
  gil for one whole search, so 3 mb of hostile text still stalls it up to
  0.5 s.

- **engines, 2026-11-30** (log of 2026-11-27 to 11-30, 4,800 calls): 88% of engine run time was waiting for
  turns, not http. google's basic page gave 403 to 43 of 43 searches (a chrome profile gets a 200 page that
  needs javascript); the engine moved to google's custom search element (cse.google.com/cse/element/v1 with
  blackle.com's cx and the token cse.js hands out, searxng's google_cse recipe), which answered 18 searches in
  a minute at 0.2 to 0.4 s with plain urls and honoured site:, filetype:, intitle: and date ranges; google is
  first in the default set again. marginalia's api answered "QPM Limit Exceeded" (429) on the shared key
  "public" twice; MARGINALIA_API_KEY takes a free key of one's own. brave's 429s came in runs of hours
  while each search sent 7 requests in seconds (6 redirect follow-ups). the 429 page says brave "decided to
  schedule a captcha" for the address after 25 to 55 requests within minutes to an hour, fresh sessions too; a
  javascript browser never requests /go/v1/ (its page resolves the token in wasm), so the engine now sends the
  search alone and keeps the /go/v1/ links, and the captcha 429 rests it as a block. marginalia's site shows a
  "wait a moment" page, so the engine reads its api (api2.marginalia-search.com). yahoo closes idle connections after about 60 s (now one retry on a fresh connection, no
  reuse past 50 s). startpage's search post never rotated profiles (it does now). the deep escalation step
  was useful in 5% of runs and the browser step in 82 to 88%, so the browser step goes first.

- **resolver, 2026-11-30**: the system's resolver answered every name that does not exist, and
  www.baidu.com, so.csdn.net, gitee.com and weibo.com, only after 11.2 s (servfail or timeout), while dns.google
  answered in 0.5 s. names in net.DOH_NAMES now ask dns.google first. the browser's pac file looks names up
  through the same resolver, so a page whose subresources name dead hosts loads 11 s slower per name.
- **codeberg, 2026-11-30**: its api answers anonymous searches http 429 under load whatever the client's quota;
  /explore/repos answers once net pays its js_cookie toll, and the engine goes there.
- **search_many, 2026-11-30**: three searches at a time left research's eighth search "not started" within its
  45 s; all eight now start at once and each engine's own queue spaces them.

## 7. operating it

- what is going on: `uv run python -m weltsuche status` (engines resting,
  cache, data folder), `... check`, `... fetch URL` (notes, `tried`, error),
  and `weltsuche.log` in the data folder (every request, every traceback).
- refreshing a saved page: capture it with the engine's own request and save
  `resp.text` under `tests/pages/{engine}/` (`PAGES` in tests/helpers.py),
  which is committed, so scrub it first: cookie values (`BAIDUID`,
  `yandexuid`), token and session values (`token":"..."` in any case,
  naver's `g_suid`/`g_puid`, bing's `IG` and `SID`, seznam's `sId`),
  startpage's form `sc` code, the client ip (`X-Real-Ip` in anubis
  challenges, baidu's `connIp` and `oriConnIp`, also as a plain integer,
  daum's `usrIp`), and the visitor's
  location, which result pages carry from geo-ip: coordinates (startpage
  `req_loc`, brave `geoLocation`, yandex weather links, yahoo's `geoid` and
  `ll`), city, region and country (startpage `gcs`/`gr`, brave
  `city`/`postal_code`/`user_location_label`, yandex `lr=` and
  `regionData`, bing's `RevIpCC`, yahoo's `_ylu`, which names its data
  centre), timezone. the yahoo, bing, daum and seznam fields turned up in
  the captures of 2026-11-28. replace values with neutral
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

- **drift watch.** `python -m weltsuche drift` lists what searxng's
  searx/engines and 4get's scrapers changed for the engines weltsuche shares
  since its last look (one keyless request to each api, state in drift.json
  in the data folder, exit 1 when an api failed): read it before debugging
  a parser. the first look on 2026-11-28 found 255 engine files, 38 shared,
  and 12 shared 4get commits.
- **a live copy.** the plugin runs from whatever directory the marketplace
  is declared at: a copy of the checkout, updated as a step of its own,
  keeps work in progress out of new sessions (2026-11-28: two fail-first
  checks that took a fix out left a module unimportable for 16 and 4 s; a
  session starting then would have had no weltsuche). moving it: the
  declared path is `extraKnownMarketplaces.<name>.source.path` in the user
  settings, and claude code's record of it, `source.path` and
  `installLocation` in ~/.claude/plugins/known_marketplaces.json, follows
  only after a session start (its docs: a declared marketplace whose source
  changed is fetched again in the background); `claude plugin marketplace
  update` kept the old path (2026-11-28). `claude plugin marketplace remove`
  uninstalls the plugin and deletes its data folder: never the way to move
  it. the data folder (`{plugin}-{marketplace}`) stays the same while the
  marketplace keeps its name.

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

- 2026-11-28: engines dblp, inspire, zbmath, datacite, hal, jstage,
  cyberleninka and scielo (literature), iuphar on the guide's open files,
  opentargets, dgidb, clinpgx and faers (pharmacology), gdelt, tagesschau,
  openverse, wikicommons, openlibrary_inside, internetarchive and dnb (news,
  images, books) and gitflic (code); the `pharmacology` set and the
  language rows of `science`; one paper one hit by its doi; the extraction
  worker; ocr and pdfium for pdfs and the old office formats (their
  packages went into pyproject.toml later that day); pubmed records with their pmc full
  text, pmc and pub2web readers, the shadow routes of the paper tool;
  kinopoisk, reddit search through redlib; archive.today's names over
  dns-over-https; anubis in a child process; the browser's download
  progress. later that day: pacing per engine and one reader of rate-limit
  headers, breakers and spacing in sqlite (`state.db`), inspect's capture
  store (HAR, cookies.txt, `from_capture`, websockets, `search`,
  `wait_for`), ocr for images, sign-in redirects as walls, research's
  replacements as soon as a page fails and one read per paper across
  searches, the deadlines of repo and suggest as settings. the facts stand
  in sections 3 to 7.

- 2026-11-29: the reddit engine on reddit's own search through redlib, in
  place of the site engine; crates on two lists; one paper one hit by its
  title too, and the record apis weighed by the query words their hits
  show; chembl's drugs for a disease, ema ranked by where a query matches,
  rxclass's colloquial class names, a bookshelf chapter's text in pubmed
  records and the paper tool; research's lead for threads and q&a pages;
  `storage_state` for http_request, `scripts` for inspect, the browser's
  click on a landing page's link to a pdf; legacy hindi fonts in pdfs,
  hwpx, numbers' cells and ocr of djvu masks. the facts stand in sections
  3 to 6.
- 2026-11-29 and 2026-11-30: three security reviews of the new tools and
  readers, each finding fixed with a test that failed first: the login
  session reworked to send to its login's sites alone and turned off by
  default (`LOGIN_IMPORT`), the script scan bounded and read from the
  rendered page, the readers of numbers, djvu, hwpx and legacy hindi fonts
  bounded; amazon's not-found page told from a wall (section 4).
- 2026-11-30: every tool call within `CALL_DEADLINE_S`, the rescue chain
  shortened and hedged, research's per-page bound, one read per page per
  call, the loop's heartbeat and a log line per call (section 12).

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

## 12. calls and their time (analysis of 2026-11-30)

from 10,464 real calls in session transcripts and weltsuche.log:

- claude code moves an mcp call that runs past 120 s to the background.
  25 to 32 calls were moved, and 20 of their results were never read. so
  every tool now answers within `CALL_DEADLINE_S` (110 s) with what it has
  and names the rest (server.py, `_within_call`).
- research took 84 s at the median and 134 s at p90, with
  `FETCH_MANY_DEADLINE_S` at 240 s. with more than 5 queries its median was
  124 s, with 3 or fewer 52 s; with read above 8 123 s, with read 4 or
  less 43 s. the skills now say 4 queries and read 4.
- research gave one walled page up to `FETCH_DEADLINE_S` (120 s) of a slot
  while spare results waited; a page now gets 45 s (`research.PAGE_READ_S`)
  and the next result its slot. at `FETCH_MANY_DEADLINE_S` 70 s, the
  searches got 10 s (70 less `READ_MIN_S`) and most queries came back "not
  started"; they now get at least 40% of the call.
- a site route that loads the page itself (`_attempts`, target equal to the
  url) ran the whole rescue chain inside the race of routes, and `_read`
  ran it again once the race was lost: a repro showed browser, wayback
  and archive_today twice each. the route now loads with rescue=False, as
  `_through` did.
- after a wall the five fallback profiles went out back to back, unspaced.
  safari won 56 of 70 profile rescues, the other four 14 together, and 176
  urls tried all five in vain. now two of other tls families (safari, then
  firefox), each after `JITTER_S`, and none for an hour on a host where
  both failed.
- pages of one host in a fetch_many wait for each other (one at a time per
  host): 17 s at the median against 3.7 s for mixed hosts. the spacing
  stays; the skills say to mix sites.
- 435 reads of a url came within 90 s of a read of the same url; one paper
  call read a publisher's page three times. a failed page is not cached,
  so each try went out again. within one call a page is now read once
  (`fetch.one_call`).
- seven processes stood still for 17 to 50 minutes (a pending request
  reported 1,805,866 ms: the event loop did not run), four right after an
  r.jina.ai read. the cause is unknown; `serve` now re-arms faulthandler's
  watchdog every second, so the next stall of 30 s writes every thread's
  stack to the log.
- how models used the tools: 147 likely guessed urls gave 404; shopping
  questions fetched amazon `/s?k=` pages 170 times in place of the shopping
  engines; with every web engine resting, 58 searches were sent again at
  once; site_search failed 33% of the time at about 45 s each; search_many
  and research calls were often larger than the time allows. the skills
  and tool descriptions now say what to do instead (skills/weltsuche/SKILL.md,
  "fast answers: the rules").

## 13. how the model writes queries (analysis of 2026-12-09)

from 8,198 search queries in session transcripts (2026-11-25 to 12-07,
80 % of them from subagents), nearly all sent under the older search
description that said only "write each query in the language whose sources
you want":

- the model rewrites the user's words (3 % of queries take half their
  terms from the prompt) and writes native-script queries (16 % cjk or
  cyrillic). it does not ask questions in natural language (0.1 %).
- the median query is 7 words, a third run past 8. first hits of 11+ word
  queries were on topic 18 of 30 times against 24 of 30 for 3 to 6 words
  (hand-judged; not significant at that size, p 0.16). bing reads only the
  first 10 terms (https://support.microsoft.com/en-us/bing/advanced-search-options).
- queries with two or more quoted phrases came back empty 49 % of the time
  (65 queries, most from two sessions), without quotes 18 %. queries pinned
  to one web engine were empty 50 of 100 times: when that engine rests,
  nothing answers.
- the weltsuche skill was loaded in 40 of 553 agent streams, suggest called
  5 times, and no `next` hint was followed (0 of 21). guidance that only a
  skill or `next` carries mostly does not arrive: the query rules now sit
  in the search description and the Query fields, which every agent sees.
- 6 % of queries repeat or nearly repeat one sent earlier in the session,
  73 % of those from another subagent: INSTRUCTIONS now has a brief name
  the queries already sent.

a/b on 2026-12-09 (scratch harness outside the repo, `claude -p
--plugin-dir`, sonnet and opus, 8 tasks built to invite stacked queries,
the tree before and after the new description): weltsuche queries went
from a median of 9 words to 6, past 8 words from 17 of 28 to 2 of 19,
quoted from 2 to 0. what still slipped: a value to check in the query
(a norm's published mean) and four rival products in one query. in 18 of 24 runs the first
search went to WebSearch, since the server was still connecting (fixed the
same day by tools.json, section 2); answer quality was not compared for that
reason.

outside research the rules follow: anthropic's research subagent prompt
asks for queries under 5 words, broad first, narrowed by result quality, no
repeats (https://github.com/anthropics/claude-cookbooks/blob/main/patterns/agents/prompts/research_subagent.md);
its multi-agent post names "overly long, specific queries that return few
results" as the agents' habit (https://www.anthropic.com/research/multi-agent-research-system).
