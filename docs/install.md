# install, configure, run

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

## configure

weltsuche writes `config.py` into its data folder on first start, every
setting commented out with its default; remove the `# ` to change one.
`weltsuche/config.example.py` explains each key, and
[reference.md](reference.md#settings) lists them all.

the data folder: `~/.claude/plugins/data/weltsuche-weltsuche` for the plugin,
`~/.local/share/weltsuche` for uvx, `data/` for a checkout; `--data DIR`
picks another. `--set KEY=VALUE` (before the command, the value as json:
`--set TORRENTS_AND_ONION=true`) sets one key for that run, over config.py.

the server also keeps its tool list there, in `tools.json`, and answers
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
uv run python -m weltsuche fetch https://example.com --focus "domain"
uv run python -m weltsuche call search '{"queries": [{"query": "uv workspaces"}], "read": 2}'
uv run python -m weltsuche status
uv run python -m weltsuche check
```

`call TOOL 'JSON'` runs any tool and prints what claude would get. in
windows powershell 5.1 the inner quotes need a backslash (`'{\"query\": \"x\"}'`).
tests: `uv run pytest` (offline). lint: `uvx ruff@0.17.6 check`.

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
