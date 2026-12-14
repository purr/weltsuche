---
name: weltsuche-projects
description: use before writing code for a job others have solved (a parser, a file format, an api client, a protocol, a named algorithm, a tool), and when a task needs software that exists outside this repository - a library, tool, app or framework for an idea, alternatives to a named project, which projects are maintained, stars and last push, a package on npm, pypi or crates.io, or what is inside someone else's repository, archive or published package (its readme, file tree, a file, where a function or string appears) without cloning it, or where an exact identifier or error message appears in public code, including chinese projects on gitee. tools - find_projects (query, like), repo (overview, tree, files, read, grep), search with engines code, codesearch, packages, dev.
---

# weltsuche: projects and code

three tools, by how much you already know:

1. an idea, no names yet: `find_projects` with `query`.
2. a project you want to replace: `find_projects` with `like`.
3. one repository or package in hand: `repo`.

`search` with engine sets fills the gaps: `["code"]` (github, codeberg,
gitlab; github and gitee for `zh`; github, gitflic, codeberg and gitlab for
`ru`), `["codesearch"]` (github_code, which
needs the github login, and grepapp for an exact string with no login),
`["packages"]` (npm, crates), `["dev"]` (what developers write per language:
hacker news and stack overflow, juejin, csdn and v2ex for zh, qiita and zenn
for ja, velog for ko, habr for ru). they match keywords; a sentence finds
little. run code and dev in english and chinese at least: chinese projects
live on gitee and in csdn posts that an english query misses.

## find_projects

`query` is 2 to 5 keywords in the project's language; github qualifiers
work (`language:rust`, `stars:>100`). `like` takes a repository url,
`owner/repo`, a package page, a homepage or a bare name. `langs` adds up to
4 more wordings, as codes or as `{code: query}` (`{"zh": "电子书阅读器"}`),
and `zh` adds gitee. `kinds` narrows the sources: `repos`, `packages`,
`lists` (awesome lists), `discussions` (show hn, reddit), `alternatives`
(alternativeto), or single names. each project carries stars, last push,
licence, `sources` and `why`; `notes` names every source that failed. it
takes 10 to 90 s uncached.

## repo

`url` is `owner/repo` for github, any forge's repository, file or folder
url (gitlab, codeberg, gitea, forgejo, gitee, sourcehut, bitbucket, gist),
a `.tar.gz` or `.zip`, or `npm:name@1.2.3`, `pypi:name==1.2`,
`crates:name`. `ref` picks a branch, tag or commit. it reads over git's own
protocol, so spent api limits do not stop it, and the copy is kept a day.

| action | what comes back | arguments |
|---|---|---|
| overview (default) | description, licence, languages, readme excerpt, top-level tree, manifests, last commit | |
| tree | paths with sizes | `path`, `max_results` (200) |
| files | paths matching a glob | `glob` (`**/*.pdf`, `*.{ts,tsx}`, `!tests/**`) |
| read | one file with line numbers, pdfs as text | `path`, `line` or `offset`, `max_chars` |
| grep | matches with context lines | `pattern`, `path`, `glob`, `literal`, `case_sensitive`, `context` |

on github with a login, `gh` is faster for issues and releases:
`gh issue list -R O/R --search "..."`, `gh release list -R O/R`.

## examples

alternatives to a project, with chinese wording added:

```json
{"tool": "find_projects", "like": "koreader/koreader", "langs": {"zh": "电子书阅读器"}}
```

an idea, packages only:

```json
{"tool": "find_projects", "query": "pdf table extraction", "kinds": ["packages"]}
```

where a published package handles a setting, without installing it:

```json
{"tool": "repo", "url": "pypi:httpx", "action": "grep", "pattern": "def _merge_cookies", "context": 4}
```

an error string in public code and in what developers write, english and
chinese in one call:

```json
{"tool": "search", "queries": [
  {"query": "\"cannot reuse already awaited coroutine\"", "engines": ["codesearch"]},
  {"query": "cannot reuse already awaited coroutine", "lang": "en", "engines": ["dev"]},
  {"query": "cannot reuse already awaited coroutine 报错", "lang": "zh", "engines": ["dev"]}]}
```
