# weltsuche

multilingual search and page reading for local MCP clients and the terminal.
search public websites, papers, files, repositories and maps. search saved
documentation offline. the default sources need no API key.

## run from a checkout

```sh
git clone https://github.com/purr/weltsuche
cd weltsuche
uv run --frozen weltsuche serve
```

the server offers all 20 tools over stdio by default. `--compact` is optional
for clients that only need `search`, `fetch` and `engines_status`.
see [client setup](docs/install.md#stdio-clients) for a working configuration
(`mcpServers` json and Codex).

ordinary searches start with web engines. you can also connect
[your own SearXNG](docs/reference.md#private-searxng) or
[search saved pages](docs/reference.md#local-search) offline with Turso.

## Claude Code plugin

run these commands from the parent of the checkout.

```sh
claude plugin marketplace add ./weltsuche
claude plugin install weltsuche@weltsuche
claude mcp list   # builds its environment once, about 15 s
```

the plugin needs Claude Code, [uv](https://docs.astral.sh/uv/) and git.

## what it does

- **searches** google, ecosia, duckduckgo, brave, bing, yahoo, startpage and
  each language's own engines (baidu, so.com, yandex, naver, daum, seznam),
  merged and ranked, plus sets for science, medicine, law, news, video,
  social posts, books, code, packages and shops.
- **reads** articles, forum threads, pdfs (ocr for scans) and office files.
  reddit, x, youtube transcripts, instagram, tiktok and bluesky go through
  their apis or public frontends. a page that refuses gets other browser
  profiles, a reader, a real browser (camoufox) and the archives, and the
  reply names every route that failed.
- **searches and reads** in one call: up to 8 searches, then the best
  pages read, only the passages that matter.
- **finds** a paper's full text from a doi, documents on web servers, the
  inside of any repository or package, places, routes and flights, and the
  api calls a page makes.

the client chooses the query languages. weltsuche does no translation.
the server's instructions, and in Claude Code the plugin's session hook,
tell the client to search before answering from memory and to look for an
existing project before writing code for a job others have solved.

## against bot walls

the 61 pages of [sharp-search's benchmark](https://github.com/Belluxx/sharp-search/blob/main/tests/bots.py),
each behind a commercial bot check, read once on 2026-12-03 from a vpn exit
address. sites judge the address too, so another network gets other numbers.
the run is the eval category `walls` ([evals/README.md](evals/README.md)).

| bot check | page read | its text holds the page's own phrase |
|---|--:|--:|
| cloudflare | 15/16 | 13/16 |
| akamai | 8/8 | 8/8 |
| datadome | 11/11 | 11/11 |
| perimeterx | 6/6 | 6/6 |
| kasada | 3/3 | 3/3 |
| aws waf | 3/3 | 3/3 |
| imperva | 2/2 | 2/2 |
| anubis | 3/3 | 3/3 |
| fastly | 0/1 | 0/1 |
| in-house (reddit, linkedin, amazon, google, bing, ...) | 8/8 | 6/8 |
| **all** | **59/61** | **55/61** |

the two pages not read come back as errors that name the wall:
scrapingcourse.com's cloudflare challenge held off every route, and jstor
answered with a fastly challenge (its real browser and the jina reader both
got http 404 behind it). four pages were read without the benchmark's
phrase in their text: quora, idealista, linkedin's logged-out company page
and bing, whose text holds results but not the phrase as written.

## the tools

| tool | does |
|---|---|
| `search` | up to 8 searches across engines, merged and ranked; with `read`, the best pages they found read in the same call |
| `fetch` | up to 10 pages as text, `focus` for the passages about a few words |
| `paper` | a paper's metadata and full text from a doi, pmid, pmcid, arxiv id or url |
| `links`, `find_files` | a page's links or sitemap, with `depth` a walk over a site or an open directory; documents on web servers |
| `site_search`, `dork_search`, `suggest` | a site's own search, operator sets, autocomplete from 21 engines |
| `places`, `place_details`, `route`, `distance_matrix`, `flights` | maps, directions and fares |
| `find_projects`, `repo` | software for an idea; files and grep inside any repository or package |
| `http_request`, `inspect` | one raw request through the same sessions; the api calls a page makes |
| `download` | files through aria2c, with progress and sha256, listed, paused, resumed and removed by `action`; magnet links and torrents, with file picks, once switched on |
| `browse` | click, type and scroll through a page in the real browser by the refs of its snapshot |
| `engines_status` | what rests after a rate limit, the cache, the browser, tor |

every call answers within 110 s and names what did not finish, with the
calls for the rest. every parameter and failure: [docs/reference.md](docs/reference.md#the-tools).

## safety and privacy

- `inspect` can save a network capture and cookies on disk and prune older
  captures. treat the data directory as private. ordinary reads can cache
  content and index text under the public directories in `LOCAL_SOURCES`.
- `download` saves files into the folder
  the model picks on this machine (else `~/Downloads/weltsuche`) and never
  opens or runs them (with `action` remove and `delete_files` it deletes a
  download's own files and nothing else in its folder), and `browse`, whose
  clicks can submit a form. only `http_request` can send POST, PUT,
  PATCH or DELETE itself.
- a finished download carries windows' mark of the web, and a program among
  its files is flagged in the reply.
- `browse` types into no password field (`BROWSE_PASSWORDS` is off) and
  never clicks or types into a captcha.
- torrents, the onion engines and onion pages are off until you switch them
  on: the plugin's setting "torrents and onion" in `/config`, or
  `TORRENTS_AND_ONION = True` in config.py. torrent peers see your ip
  address: bittorrent never goes through tor.
- only public http and https addresses, checked on every redirect hop and
  in the browser.
- one client that behaves like one person: spacing per engine and site,
  rests after a refusal, no captcha solving, no proxies.
- to disable automatic requests to the jina reader and web archives, remove
  `"jina"`, `"wayback"` and `"archive_today"` from `FETCH_RESCUE`. signed-in
  GitHub reads keep paths out of these services by default, including files
  opened through a PDF viewer.
- onion results pass ahmia's abuse list and a filter for child sexual abuse
  material.

## more

- [docs/install.md](docs/install.md): install, configure, terminal, troubleshooting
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
