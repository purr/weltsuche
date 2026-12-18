# weltsuche evals

does weltsuche really find what deep research needs: numbers in papers,
obscure chinese, russian, japanese and korean blog posts, hidden pdfs on web
servers (datasheets, catalogues, which nozzle belongs to which injector),
reddit and x threads, youtube transcripts, shops, flights, stays, code and
error messages? this suite answers that with cases whose answers are known.

- `cases.jsonl`: verified cases, one json object per line, in eight
  categories (science, obscure, files, social, shops-travel, dev, general,
  walls) and four difficulties (easy, medium, hard, obscure). each case is a request
  as a person would ask it, the one to three tool calls a good model would
  make, and what a correct reply must contain.
- `run.py`: runs the cases against the real mcp tool layer, built in-process
  with the same `build(rt)` the server uses. argument validation, the tools
  and the json replies are exactly what claude code gets. besides the cases it
  draws random smoke checks.
- `results/`: one json file per run with every raw reply, and the run's log.
  not committed (`.gitignore`).

## run

in the checkout (from elsewhere, add `--directory <checkout>` after `uv run`):

```powershell
uv run --frozen python evals/run.py --sample 5
```

| option | what it does |
| --- | --- |
| `--sample N` | N random cases of the selection; `0` runs none (smoke checks only) |
| `--seed S` | seed of `--sample` and `--smoke`; without it a fresh one is drawn and printed |
| `--category C ...` | only these categories |
| `--id ID ...` | only these ids; shell patterns work (`'files-*'`) |
| `--difficulty D ...` | only these difficulties |
| `--smoke N` | also N random smoke checks |
| `--data DIR` | weltsuche's data directory (default `data/` in the checkout) |
| `--timeout S` | per-call timeout in seconds (default: the limits weltsuche's config sets for the call plus 30 s: a search of up to eight queries gets one search round, with `read` also the page reads and the refocus; 300 s for a tool without a known bound. for fetch, links, a search with `read` and the other tools that is longer than the server's own cut of every call at `CALL_DEADLINE_S` plus 5 s, for a search without `read` it is shorter) |
| `--min-pass R` | exit 1 when a pass rate is below R (default 0.7) |
| `--json OUT` | also write the full results to OUT |
| `--fresh` | ignore cache entries written before this run (nothing is deleted) |
| `--list` | list the selected cases (and, with `--smoke`, the checks the seed draws) and exit |
| `--validate` | check the selected cases against the live tool schemas and exit; no network |

examples:

```powershell
uv run --frozen python evals/run.py --sample 5 --seed 1234   # the same five cases again
uv run --frozen python evals/run.py --category files social
uv run --frozen python evals/run.py --id 'files-*' obscure-yazda-267-nozzle
uv run --frozen python evals/run.py --difficulty obscure --fresh
uv run --frozen python evals/run.py --sample 0 --smoke 20     # smoke checks only
uv run --frozen python evals/run.py --validate               # no network
```

## compare search with sharp-search

`compare_search.py` prints eight fixed cases offline. It takes the first
query and verified `evidence_url` from each selected entry in `cases.jsonl`.
Use an environment with the project's dependencies already installed.

```powershell
python evals/compare_search.py
```

For a live comparison, supply a trusted MCP stdio command after
`--sharp-search` as the last option. This example requires an existing
local [sharp-search](https://github.com/Belluxx/sharp-search) image.
Both servers will send public queries over the network.

```powershell
python evals/compare_search.py --live --sharp-search docker run -i --rm --pull=never ghcr.io/belluxx/sharp-search-mcp
```

Both servers get identical text and a limit of five. Weltsuche runs from
this checkout with fresh temporary data and `read=0`. Each server stays
open for the run. Calls run one at a time, alternating which server goes
first. Repeat with `--reverse` before `--sharp-search` to swap the order.
Keep the network and image version fixed. The default `--timeout 120`
applies separately to each startup and search.

The JSON report lists the server versions and seconds per search after initialization and tool
discovery. First searches can include engine startup. The paired median
uses only cases where both servers returned ranked URLs. A hit means the
expected URL ranked 1–5. Matching ignores HTTP vs HTTPS, www, trailing
slashes and fragments, and preserves query parameters. An encoded slash
inside a path segment stays distinct from a path separator. Other useful
sources can score a miss. Titles, snippets and answer boxes earn no hits.
Empty means no ranked URL. Explicit engine failure messages with no
results, tool errors and malformed replies count as errors. Timeouts
have their own count. Exit codes are 0 for a completed run, 1 for any
error or timeout during search and 2 for usage or session failures.
The report omits commands, raw replies and child logs.

## what a model does with the tools

`run.py` sends the calls written into each case. `model.py` gives the case's
task alone to `claude -p`, with this checkout as its plugin, and scores what
the model did with it:

- the answer: the case's `any`, `all`, `regex` and `hosts` checked on the
  model's final text, and `page_text` on the pages its tools returned
  (weltsuche's pages read without `error`, the text or snapshot browse, paper
  and http_request read, and what WebFetch gave back), so a `walls` case does
  not pass on the task's url repeated; `min_ok_pages` counts the case's own
  calls and is left out;
- the evidence: whether the case's `evidence_url` (host, path and query)
  came back in a tool result, where a page or reply that could not be read
  (an `error` or a `wall`), a failed call and the model's own arguments do
  not count, and whether the answer cites it (`null` when the task itself
  gives the url);
- the queries: each weltsuche query's words, quotes, numbers, pinned engines,
  `lang` and `sites`, and the median and the number of queries past 8 words
  over the run;
- the start: weltsuche's status in the session's init event and the first web
  tool the model called (weltsuche's, or WebSearch and WebFetch).

each case is a claude session and costs model usage, so start with a few:

```powershell
uv run --frozen python evals/model.py --sample 4 --seed 7
uv run --frozen python evals/model.py --id science-recovery-dexamethasone --model opus
```

it takes `--sample`, `--seed`, `--category`, `--id` and `--difficulty` as
run.py does, plus `--model` (default sonnet), `--timeout` (seconds per case,
default 900) and `--json OUT`. every run is written to
`results/model-<time>.json`, the answers included, after each case.

"wuerfeln": every random choice (`--sample`, `--smoke`) comes from one seed.
the run prints it at the start and the end, with the command line that
repeats it exactly.

the default data directory is the checkout's `data/`, which `python -m
weltsuche` uses too: cache, cookies and engine rests are shared with it, as
between any two weltsuche processes. pass `--data` with an empty folder for a
run of its own (weltsuche seeds a default config.py there), or `--fresh` to
keep the folder but not answer from what earlier runs cached.

## what the output says

one line per case: `PASS`, `FAIL` or `INVALID`, with `+CRASH` or `+HANG`
when a call raised, answered with something other than json, reported a
weltsuche bug, or did not answer within `--timeout`. for every case that did
not pass cleanly it prints:

- each check and what it found or missed (the hosts seen, the pages read);
- for every call: its time and status, every search with each engine's
  status and note, every page with its error, `tried` routes and notes, and
  the first 600 characters of the raw reply.

then a scoreboard per category and per difficulty, and one per kind of smoke
check. exit codes: 0 every check held; 1 a crash, a hang, or a pass rate
under `--min-pass`; 2 a broken cases file, a broken config, or nothing
selected; 130 interrupted (what ran is still scored and written).

`results/<utc time>.json` keeps the run: seed, command, weltsuche commit,
and for each case every call's arguments (placeholders resolved), time,
status and raw reply, with each check's outcome and context. a failure can
be studied from that file, by a person or a model, without running it again.
`results/<utc time>.log` is weltsuche's log of the same run.

## how a case is checked

- `any`: at least one of the strings, `all`: every one. both are
  case-insensitive substrings of the decoded text of every reply of the case:
  every string in the reply json, so titles, snippets, page text, notes,
  errors, `tried` lists, and also the echoed queries and urls.
- `page_text`: every one of the strings, case-insensitive, in the title or
  text of a page read without `error` (by the tools `min_ok_pages` counts).
  the echoed url, `focus` and notes do not count, so a wall that came back
  as a page fails it.
- `hosts`: at least one url field of the replies (a search result, a page
  read, a link) is on one of these hosts or below it; `www.` is ignored.
- `regex`: python `re.search` over the same text, as written: put `(?i)` or
  `(?s)` in it yourself.
- `min_ok_pages`: at least this many pages read without `error` by
  `search` with `read` and `fetch`.
- a case passes when every check holds. crashes and hangs are counted on
  their own and fail the run even when the answer was found.
- `"+Nd"` as any argument value becomes today + N days as yyyy-mm-dd, so
  flight and stay cases never expire.

`--validate` (also run before every case) checks a case's shape, compiles its
regex, and validates each call against the live tool: types and bounds, and
every argument name at every depth, because fastmcp ignores an unknown
argument silently.

## smoke checks

`--smoke N` draws N calls from built-in pools: a random engine or engine set
asked a random everyday word in one of 20 languages, a random url of about 50
sites (news, docs, forums, shops, social, pdfs, javascript apps, walled
pages, archives, government sites) read by `fetch`, two or three of them in
one `fetch`, or a page's `links`. there is no expected answer. a check
passes when the call answers valid json within the limits weltsuche's
config sets for it plus 30 s, and nothing fails or disappears without a word: every engine that
failed has a note, an engine that found nothing says so, every requested
engine has a status, every page has text or an error, `fetch` answers
every url. the scoreboard counts crashes, hangs and silent drops.

## the ground truth rule

every expected answer is established independently of weltsuche, never by
calling it: search the web and read the page yourself (a browser, curl,
WebSearch and WebFetch). keep a case only when you have seen the fact on a
real page, and put that page in `evidence_url`. prefer facts that stay:
numbers in papers, part numbers, historical facts, quotes in old posts, file
names on servers. for things that move (prices, flights, listings) check the
shape instead: a price pattern, an airline from a set, a listing url.

the `walls` cases are sharp-search's list of pages behind commercial bot
checks (cloudflare, akamai, datadome, perimeterx, kasada, aws waf, imperva,
anubis, fastly and sites' own), each with a phrase from the page's own
content that a block page lacks, checked by `page_text`. sites judge the
client's address too, so their score moves with the network: compare runs
from the same one.

```powershell
uv run --frozen python evals/run.py --category walls --fresh --min-pass 0
```

a failing case is information. do not change a case so that weltsuche
passes; change it only when its ground truth was wrong or has changed, and
say so in `notes`, with the date.

## add a case

1. find the answer yourself, by the rule above. note where it is, and the
   traps: near misses, older versions, wrong copies, pages that only render
   with javascript.
2. write the calls a good model would make: queries in the sources'
   language, dorks (`sites`, `filetype`), engine sets. at most three calls,
   `read` at most 8.
3. write what a correct reply must contain, not its wording:
   - variants: spacing, separators, scripts, full-width digits, no-break
     spaces;
   - nothing the queries or urls already contain: the reply echoes both;
   - nothing so short it matches by accident (`MIT` is inside `permitted`);
   - where the text arrives: a search snippet, or only the page body.
4. add one line to `cases.jsonl`: an id `<category>-<slug>`, unique.
5. run `--validate`, then `--id <the new id>`, and read what came back.

write invisible or look-alike characters as json escapes: `\u00a0` (no-break
space), `\u202f` (narrow no-break space), `\u2126` (ohm sign). editors and
copies turn them into a plain space and `Ω` without a trace, and the variant
is gone.

## case format

```json
{
  "id": "science-pile-dataset-size",
  "category": "science",
  "task": "the request in english, as a person would ask it",
  "lang": "en",
  "difficulty": "easy",
  "calls": [{"tool": "search", "args": {"queries": [{"query": "...", "lang": "en", "engines": ["science"]}], "read": 2}}],
  "expect": {"any": ["825 GiB", "825GiB"], "all": ["..."], "hosts": ["arxiv.org"], "regex": "(?i)\\b22\\s+diverse", "min_ok_pages": 1},
  "evidence_url": "https://arxiv.org/abs/2101.00027",
  "notes": "where the answer was seen, when, the traps, and why the expectations look as they do"
}
```

the tools and their arguments are the server's own (`search`, `fetch`,
`links`, `flights`); `--validate`
names any argument the live server would refuse or ignore.
