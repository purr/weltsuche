# weltsuche

web search and page reading for claude code. one plugin gives claude 23
tools: search dozens of engines in any language, read the pages behind
walls, and pull papers, files, code and maps, each answer with the routes
it tried when something failed.

```sh
git clone https://github.com/purr/weltsuche
claude plugin marketplace add ./weltsuche
claude plugin install weltsuche@weltsuche
```

## what it does

- **search** google, ecosia, duckduckgo, brave, bing, yahoo, startpage, wikipedia and
  each language's own engines (baidu, so.com, yandex, naver, daum, seznam),
  merged and ranked. sets for science, medicine, pharmacology, law, news,
  video, books, code, packages and shops are one word away
  (`engines: ["science"]`).
- **research** in one call: up to 8 searches, then the best pages read, with
  only the passages that matter (`focus`). a thin search asks the wider
  `deep` set by itself.
- **read** articles, forum threads, pdfs (ocr for scans), office files,
  feeds and json apis. reddit, x, youtube transcripts, instagram, tiktok and
  bluesky are read through their apis or public frontends. a page that
  refuses gets other browser profiles, a reader, a real browser
  (camoufox) and the archives, and the reply lists every route that failed.
- **papers**: `paper` takes a doi, pmid or arxiv id and finds the full text,
  open copies first.
- **more**: files on web servers (`find_files`, `crawl`), a site's own search,
  google maps and flights, software projects and the inside of any repository
  or package, raw requests and a page's api calls (`http_request`, `inspect`),
  onion search through tor.

claude writes the queries in the languages worth asking; weltsuche never
translates. the skills that ship with the plugin tell claude when to go
wider or deeper.

## install

needs [claude code](https://code.claude.com/docs/en/setup),
[uv](https://docs.astral.sh/uv/) and git. uv brings python 3.13+ and every
dependency.

1. install uv if `uv --version` does not answer, then open a new terminal:

   ```sh
   curl -LsSf https://astral.sh/uv/install.sh | sh                      # macos, linux
   powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"   # windows
   ```

2. add the plugin and build its environment once:

   ```sh
   git clone https://github.com/purr/weltsuche
   claude plugin marketplace add ./weltsuche
   claude plugin install weltsuche@weltsuche
   claude mcp list
   ```

   `claude mcp list` should show `plugin:weltsuche:weltsuche ... Connected`
   (about 15 s the first time).

3. start a new claude code session.

as a plain mcp server for claude code or another client, without the plugin:

```sh
claude mcp add weltsuche -- uvx --from git+https://github.com/purr/weltsuche weltsuche serve
```

update with `git pull` and a new session. uninstall with
`claude plugin uninstall weltsuche@weltsuche`.

## the tools

| tool | does |
|---|---|
| `research` | up to 8 searches and the best pages they found, read, in one call |
| `search`, `search_many` | one or several searches across engines, merged and ranked |
| `fetch`, `fetch_many` | one page or up to 10 as text, with `focus` for the passages about a few words |
| `paper` | a paper's metadata and full text from a doi, pmid, pmcid, arxiv id or url |
| `links`, `crawl` | a page's links or sitemap; a walk over a site or an open directory |
| `find_files` | manuals, datasheets and other documents sitting on web servers |
| `site_search` | a site's own search box, with a `site:` fallback |
| `dork_search`, `dorks` | ready operator sets, and what each engine is sent for a query |
| `suggest` | autocomplete from 21 engines and shops: how people phrase a thing |
| `places`, `place_details`, `route`, `distance_matrix`, `flights` | maps, directions and fares, keyless |
| `find_projects`, `repo` | software for an idea or alternatives to one; files and grep inside any repository or package |
| `http_request`, `inspect` | one raw request through the same sessions; the api calls a page makes, with replays |
| `engines_status` | what rests after a rate limit, the cache, the browser, tor |

every call answers within 110 s (`CALL_DEADLINE_S`), before claude code
moves it to the background; what did not finish is named, with `next` calls
for the rest. every parameter and failure: [docs/reference.md](docs/reference.md#the-tools).

a search, as claude sends it and gets it back (cut):

```json
{"query": "rust async runtime", "engines": ["crates", "wikipedia"], "max_results": 4}
```

```json
{"query":"rust async runtime","lang":"en","region":"us","results":[{"title":"tokio","url":"https://crates.io/crates/tokio","snippet":"An event-driven, non-blocking I/O platform ... · v1.54.1 · 334,982,612 downloads in 90 days","engines":["crates"]}, ...],"engines":[{"engine":"crates","ok":true,"count":10},{"engine":"wikipedia","ok":true,"count":10}],"summary":"4 results from crates, wikipedia"}
```

## safety and privacy

- every tool reads; only `http_request` can send POST, PUT, PATCH or DELETE,
  because that is its job.
- only public http and https addresses: local and private ones are refused
  on every redirect hop and in the browser too.
- one client that behaves like one person: spacing per site, rests after a
  refusal, no captcha solving, no proxies.
- two rescues send a url elsewhere: the jina reader and the archives. a url
  holding a login, a secret parameter or a token in its path goes to
  neither. drop `"jina"` from `FETCH_RESCUE` to keep every read between you
  and the site.
- no account or api key is needed. three keys are optional
  (`MARGINALIA_API_KEY`, `SEMANTICSCHOLAR_API_KEY`, `OPENALEX_API_KEY`).
- onion results and pages pass ahmia's abuse list and a filter for child
  sexual abuse material.

## configure

weltsuche writes `config.py` into its data folder on first start, every
setting commented out with its default; remove the `# ` to change one.
`weltsuche/config.example.py` explains each key, and
[docs/reference.md](docs/reference.md#settings) lists them all.

the data folder: `~/.claude/plugins/data/weltsuche-weltsuche` for the plugin,
`~/.local/share/weltsuche` for uvx, `data/` for a checkout; `--data DIR`
picks another.

## from a terminal

```sh
uv run python -m weltsuche search "拓品 DX5 II 评测" --lang zh
uv run python -m weltsuche fetch https://example.com --focus "domain"
uv run python -m weltsuche call research '{"queries": [{"query": "uv workspaces"}], "read": 2}'
uv run python -m weltsuche status
uv run python -m weltsuche check
```

`call TOOL 'JSON'` runs any tool and prints what claude would get. in
windows powershell 5.1 the inner quotes need a backslash (`'{\"query\": \"x\"}'`).
tests: `uv run pytest` (offline). lint: `uvx ruff@0.17.6 check`.

## if something does not work

| symptom | what to do |
|---|---|
| weltsuche shows as failed right after installing | run `claude mcp list` once in a terminal, then reconnect it in `/mcp` |
| `uv: command not found` | open a new terminal and restart claude code |
| a page comes back with `error` | its `tried` lists every route and why it failed |
| engines `resting` | a rate limit or captcha; they come back by themselves (`status` lists them) |
| anything else | `weltsuche.log` in the data folder has every request, error and call time |

## more

- [docs/reference.md](docs/reference.md): every tool, engine, setting and failure
- [docs/knowledge.md](docs/knowledge.md): why it is built this way, what each site does to a plain client
- [TODO.md](TODO.md): what is still open

## licence

mit, see [LICENSE](LICENSE). what the engines return stays under its
sources' terms. bundled third-party data and its licences:
[THIRD_PARTY.md](THIRD_PARTY.md).

the rxnorm and rxclass engines: "This product uses publicly available data
from the U.S. National Library of Medicine (NLM), National Institutes of
Health, Department of Health and Human Services; NLM is not responsible for
the product and does not endorse or recommend this or any other product."
