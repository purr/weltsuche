---
name: weltsuche-files
description: use when a task needs a document that sits on a web server rather than a web page - a manual, datasheet, service or repair manual, catalogue, price list, part-number or cross-reference table, spec sheet, internal pdf, xls or docx, an open directory listing ("index of"), an s3 bucket, or files committed in a repository - or when the user gives a part number, oem number or model code and wants its documents in any language. tools - find_files, links (with depth for a walk), dork_search (files, directories, docs presets), repo files glob, fetch.
---

# weltsuche: documents on servers

the general method is in the `weltsuche` skill; this one is for files.

| need | call |
|---|---|
| a document by what it carries (part number, model, title) | `find_files` |
| every file under a folder or site you already know | `links` with `depth` (an open directory, a downloads page, a file's url walks its folder) |
| the links of one page, filtered | `links` with `match` (`\.pdf$`, `manual\|handbuch`) |
| one operator set spread over the engines | `dork_search` preset `files`, `directories` or `docs` |
| documents committed in a repository | `repo` action `files` with a glob |
| the text of a found file | `fetch` (pdf, docx, xlsx, pptx, odt, csv); `focus` for one fact |

## find_files

`query` is the words the document itself carries: `"0445110183 DLLA"`,
`"STM32F103 datasheet"`, never a question and never a url. one call runs the
file dorks, checks download links by their headers, opens result pages for
their file links and walks open directories, then asks each found file's
folder whether it lists itself. `found_by` says which route found a file.

`langs` matters more than anything else. latin script defaults to the
server's default language, so pass the countries that make or use the part:
a bosch injector `["de", "en", "ru"]`, a chinese chip `["zh", "en"]`, a
japanese machine `["ja", "en"]`. at most 3. `filetypes` takes up to 4 (xls
also finds xlsx). `read: 3` reads the best files and returns the passages
for `focus`.

key, credential, config, log and database-dump types are refused.

## links with depth

breadth first from one page, on one host, listing files without
downloading them. `depth` 0 reads the start page alone (a listing with its
sizes and dates). about 16 pages
fit in one call (6 s a page per host); `timed_out` says the walk was cut and
a second call goes on from the cache. `match` filters the reply, not the
walk; `prefer` reads pages whose url or link text name its words first.

## examples

a part number in three languages, reading the best two pdfs:

```json
{"tool": "find_files", "query": "0445110183", "filetypes": ["pdf", "xls"], "langs": ["de", "en", "ru"], "read": 2, "focus": "0445110183 DLLA"}
```

an open directory found by the first call, listed two levels deep:

```json
{"tool": "links", "url": "https://example.com/downloads/manuals/", "depth": 2, "match": "\\.(pdf|zip)$", "max_pages": 18}
```

manuals in the language's own words (`docs` writes "bedienungsanleitung",
"handbuch" and so on for de):

```json
{"tool": "dork_search", "preset": "docs", "query": "Siemens S7-1200", "lang": "de"}
```

pdfs committed in a repository:

```json
{"tool": "repo", "url": "owner/repo", "action": "files", "glob": "**/*.pdf"}
```

## when it stays thin

- `suggest` the part number per language: shops and forums type it with
  other separators (`0 445 110 183`), and the spaced form finds other files.
- `queries_run` (find_files) and `runs` (dork_search) show what each engine
  was sent.
- a scan with no text layer: `download` it into the scratchpad (its `folder`) and read it
  with the Read tool (the `weltsuche` skill, section pdfs).
- say which routes ran (`queries_run`) when nothing came back.
