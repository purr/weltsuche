---
name: weltsuche-news
description: use when a task needs news or anything dated - what happened today, this week or in a period, recent coverage of a company, person or event, how different countries report a story, a press release, the date a page was published, an old or removed version of a page, an article that has since changed or gone (404), or a page as it looked on a given day in the wayback machine or archive.today. tools - search with engines news (google_news, bing_news, gdelt, tagesschau) and time, dork_search news preset, fetch with route wayback or archive_today, http_request on the wayback cdx api.
---

# weltsuche: news and archived pages

## news

`engines: ["news"]` asks google news and bing news of the query's
language and country; with `lang: "de"` also tagesschau, and gdelt
when named (`engines: ["gdelt"]`). `time` (`day`, `week`, `month`, `year`) works on all of them,
except that bing news has no year filter and says so; gdelt and tagesschau
reach back three months and 30 days, so a longer `time` covers their whole
window. google news links are google redirects with the publisher in the
snippet; bing news gives the publishers' own links. `fresh: true` on the
fetches skips the day-long cache.

gdelt searches its english translations of news in 65 languages: one
english query finds the outlets of every country, and its operators narrow
it (`flood sourcelang:german`, `sourcecountry:austria`, `domain:`). it
refuses most requests (11 of 12 and then 4 of 4 answered http 429 on
2026-11-28), so it is in no set; ask it by name and expect a rest. tagesschau gives the ard's stories
first, then videos whose snippet names the stream for a transcriber.

the same story reads differently per country: one query per language in
one call, each written natively, with `region` where a language has
several (`"de"` with `region: "at"`, `"zh-TW"`). `dork_search` preset
`news` targets the language's big newsrooms; pair it with `time`.

## dates

- a page's own date: `fetch` returns `date` from the page's metadata, or
  the extractor's guess from the page when its metadata names none: check
  it in the text before citing it.
- a google news or bing news hit names its date in utc, converted from the
  feed's own offset.
- results from a range: `after:2024-09-01 before:2024-12-31` in the query
  (startpage and google read it); [dorks.md](../weltsuche/dorks.md) says
  what each other engine gets.
- startpage snippets open with the page's date.

## archived pages

| need | call |
|---|---|
| a page that is gone or walled | `fetch` tries the archives itself; `route: "wayback"` or `"archive_today"` forces one |
| the page as it was on a day | `fetch` on `https://web.archive.org/web/<yyyymmdd>/<url>`, `via` names the capture taken |
| every capture with its date | `http_request` on `https://web.archive.org/cdx/search/cdx` |
| archive.today's newest copy | `fetch` on `https://archive.ph/newest/<url>` |
| archive.today's capture list | `http_request(url="https://archive.ph/timemap/<url>", find="<year>")` |

an archived copy says so in `notes` with its date: cite that date. a
wayback copy that comes back `partial` with the note "every copy read was
thin or failed" is the newest thin one, maybe the site's placeholder, and
the note names the captures it did not read: `route: "wayback"` gives the
walk the fetch's whole deadline, or list the captures with the cdx api and
fetch an older one by its date. the full recipe, with the cdx parameters
(`collapse`, `from`, `to`, `limit`), is "dated information" in the
`weltsuche` skill's playbooks.md.

## examples

a week of coverage in three countries:

```json
{"tool": "search", "queries": [
  {"query": "Volkswagen Werksschließung", "lang": "de", "engines": ["news"], "time": "week"},
  {"query": "Volkswagen plant closure", "lang": "en", "engines": ["news"], "time": "week"},
  {"query": "大众 工厂 关闭", "lang": "zh", "engines": ["news"], "time": "week"}], "read": 4, "focus": "auto"}
```

a page as it was in june 2019:

```json
{"tool": "fetch", "requests": [{"url": "https://web.archive.org/web/20190601/https://www.example.com/pricing"}]}
```

one capture a month during 2023, to see when a fact changed:

```json
{"tool": "http_request", "url": "https://web.archive.org/cdx/search/cdx", "params": {"url": "example.com/pricing", "output": "json", "fl": "timestamp,original,statuscode", "filter": "statuscode:200", "from": "2023", "to": "2023", "collapse": "timestamp:6"}}
```

a removed article through archive.today:

```json
{"tool": "fetch", "requests": [{"url": "https://www.example.com/news/2024/article", "route": "archive_today"}]}
```

## reporting

give every news claim its outlet, date and language. when outlets
disagree, show each version. say when a fact came from an archived copy
and the capture's date.
