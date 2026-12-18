# install, configure, run

## install

use [uv](https://docs.astral.sh/uv/) and git. uv brings python 3.13+ and
the dependencies. only the plugin steps require
[Claude Code](https://code.claude.com/docs/en/setup).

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

## stdio clients

from the checkout, run `uv sync --frozen` once. set the client's command to
the absolute path of `.venv/bin/python` (`.venv/Scripts/python.exe` on Windows).
pass each argument separately. for clients with an `mcpServers` section,
replace both paths in this example with absolute paths on your machine.

```json
{
  "mcpServers": {
    "weltsuche": {
      "command": "/path/to/weltsuche/.venv/bin/python",
      "args": ["-m", "weltsuche", "--data", "/path/to/private-data", "serve"]
    }
  }
}
```

for [Codex](https://learn.chatgpt.com/docs/extend/mcp?surface=cli), with the
checkout at `/path/to/weltsuche` (an absolute path):

```sh
codex mcp add weltsuche -- uv run --directory /path/to/weltsuche --frozen weltsuche serve
```

or the same as a table in `~/.codex/config.toml`:

```toml
[mcp_servers.weltsuche]
command = "uv"
args = ["run", "--frozen", "weltsuche", "serve"]
cwd = "/path/to/weltsuche"
```

both keep the data in the checkout's `data/`; for another folder put
`--data /path/to/private-data` before `serve`.

the client starts the process. use `tools/list` to check what it offers.
all 20 tools are available by default. for just `search`, `fetch` and
`engines_status`, append `--compact`. allow time for the first tool call even when the tool
list appears immediately. restart the server after updating the checkout.
the plugin, a checkout and a separately installed copy can run different versions.

## optional search sources

the standard web engines and publisher indexes work with the Python installation.
to index public pages you read, install [Node.js](https://nodejs.org/) and run
this command in the git checkout the server runs from, then restart it.

```sh
npm ci --ignore-scripts --no-audit --no-fund
```

`npm ci` installs exactly what `package-lock.json` pins and stops when it
and `package.json` disagree. the index needs such a checkout: weltsuche
looks for `node_modules/` next to its package folder, and a uvx or wheel
install has its package in site-packages, where npm never installs.

this installs the pinned [Turso](https://github.com/tursodatabase/turso)
Rust engine through its Node.js binding. the lockfile has native bindings
for windows x64, macos arm64 and linux x64 and arm64 (glibc). the `local`
engine's status names what is missing: the driver, its native binding for
this platform, or Node.js. node comes from an absolute `PATH` entry
(`node.exe` on windows), never from the working folder. the worker
runs locally and exits after each read or write. see [local search](reference.md#local-search)
for eligible pages and retention. [private SearXNG](reference.md#private-searxng)
is a separate option for web searches.

## configure

weltsuche writes `config.py` into its data folder on first start, every
setting commented out with its default; remove the `# ` to change one.
`weltsuche/config.example.py` explains each key, and
[reference.md](reference.md#settings) lists them all.

the data folder: `~/.claude/plugins/data/weltsuche-weltsuche` for the plugin,
`~/.local/share/weltsuche` for uvx, `data/` for a checkout; `--data DIR`
picks another. `--set KEY=VALUE` (before the command, the value as json:
`--set TORRENTS_AND_ONION=true`) sets one key for that run, over config.py.

the server also keeps its tool list there, in `tools.json`
(`tools.compact.json` with `--compact`), and answers
claude code's first requests from it while the rest of weltsuche loads, so
the tools are there in the session's first turn. the first session after
an update or a change to config.py loads everything before it answers,
and writes the file again once it has.

torrents, the onion engines and onion pages are off by default. the plugin
has its own setting for them, "torrents and onion" in claude code's
`/config`; it reaches the server as `--set TORRENTS_AND_ONION=...` and wins
over config.py. elsewhere, set `TORRENTS_AND_ONION = True` in config.py.

no account or api key is needed. three keys are optional:
`MARGINALIA_API_KEY`, `SEMANTICSCHOLAR_API_KEY`, `OPENALEX_API_KEY`.

## from a terminal

```sh
uv run python -m weltsuche search "拓品 DX5 II 评测" --lang zh
uv run --frozen weltsuche search "numpy.reshape" --engines docs
uv run --frozen weltsuche search "numpy.reshape" --engines local
uv run python -m weltsuche fetch https://example.com --focus "domain"
uv run python -m weltsuche call search '{"queries": [{"query": "uv workspaces"}], "read": 2}'
uv run python -m weltsuche status
uv run python -m weltsuche check
```

`search` and `call search` exit with code 1 when the search is rejected
or every source fails. a successful search returns 0 even if it finds no
matches or some sources fail.

`call TOOL 'JSON'` runs a tool and prints its reply. in
windows powershell 5.1 the inner quotes need a backslash (`'{\"query\": \"x\"}'`).
tests: `uv run pytest` (offline). lint: `uvx ruff@0.17.6 check`. the page
index tests skip without the turso driver; ci installs it with `npm ci` and
sets `WELTSUCHE_REQUIRE_TURSO=1`, so there a missing driver fails them.

a search, as claude sends it and gets it back (cut):

```json
{"queries": [{"query": "rust async runtime", "engines": ["crates", "wikipedia"], "max_results": 4}], "read": 0}
```

```json
{"searches":[{"query":"rust async runtime","lang":"en","region":"us","results":[{"title":"tokio","url":"https://crates.io/crates/tokio","snippet":"An event-driven, non-blocking I/O platform ... · v1.54.1 · 334,982,612 downloads in 90 days","engines":["crates"]}, ...],"engines":[{"engine":"crates","ok":true,"count":10},{"engine":"wikipedia","ok":true,"count":10}],"summary":"4 results from crates, wikipedia"}],"pages":[],"summary":"1 searches, 4 results; none read (read=0)"}
```

## if something does not work

| symptom | what to do |
|---|---|
| weltsuche shows as failed right after installing | run `claude mcp list` once in a terminal, then reconnect it in `/mcp` |
| `uv: command not found` | open a new terminal and restart claude code |
| a page comes back with `error` | its `tried` lists every route and why it failed |
| engines `resting` | a rate limit or captcha; they come back by themselves (`status` lists them) |
| anything else | `weltsuche.log` in the data folder has every request, error and call time; `weltsuche.log.1` the 5 mb before |
