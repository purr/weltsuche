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
picks another.

no account or api key is needed. three keys are optional:
`MARGINALIA_API_KEY`, `SEMANTICSCHOLAR_API_KEY`, `OPENALEX_API_KEY`.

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

a search, as claude sends it and gets it back (cut):

```json
{"query": "rust async runtime", "engines": ["crates", "wikipedia"], "max_results": 4}
```

```json
{"query":"rust async runtime","lang":"en","region":"us","results":[{"title":"tokio","url":"https://crates.io/crates/tokio","snippet":"An event-driven, non-blocking I/O platform ... · v1.54.1 · 334,982,612 downloads in 90 days","engines":["crates"]}, ...],"engines":[{"engine":"crates","ok":true,"count":10},{"engine":"wikipedia","ok":true,"count":10}],"summary":"4 results from crates, wikipedia"}
```

## if something does not work

| symptom | what to do |
|---|---|
| weltsuche shows as failed right after installing | run `claude mcp list` once in a terminal, then reconnect it in `/mcp` |
| `uv: command not found` | open a new terminal and restart claude code |
| a page comes back with `error` | its `tried` lists every route and why it failed |
| engines `resting` | a rate limit or captcha; they come back by themselves (`status` lists them) |
| anything else | `weltsuche.log` in the data folder has every request, error and call time |
