# playbooks by topic

how to get each kind of answer with the fewest calls, and what each site does
to a plain client. measured 2026-11-24; sites change.

## travel: flights

- `flights(origin, destination, date, return_date, adults, children, seat,
  max_stops, currency)`: google flights, real prices, times, airlines, stops.
  iata codes; several airports comma-separated (`"VIE,BTS"`). it returns the
  google flights url, give it to the user.
- flexible dates: one `flights` call per date in parallel (they are
  independent tool calls in one turn), then compare the cheapest.
- budget airlines missing from google (ryanair sometimes): `search` the
  airline's site with `sites: ["ryanair.com"]`, or `fetch` its fare page.
- trains and buses: `research` in the country's language (de: bahn.de,
  flixbus; it: trenitalia, italo; fr: sncf-connect; jp: jorudan, navitime).

## travel: stays

- `search(query="<place>", engines=["airbnb"], params={checkin, checkout,
  adults, children, price_min, price_max, room_type})`: the query is the
  place. prices are for the dates given; without dates there are none.
- `fetch` a room url (`/rooms/<id>`) for its facts, rules, reviews summary.
- hotels: `research` with `sites: ["booking.com"]` plus the local language;
  booking pages are read through the rescue chain (often the browser route).
- for a shortlist: research the neighbourhood (safety, noise, transport) in
  the local language on forums; reddit `r/<city>` threads.

## shops and prices

- `["shopping"]` per region: amazon (.com/.co.jp answer directly; the eu
  stores often wall this client off: then the engine answers through web
  engines with `site:amazon.de` hits, titles without live prices), ebay
  (akamai often refuses: same fallback, `/itm/` hits), kleinanzeigen (de,
  answers directly, `location`, `radius_km`).
- live price of one product: `fetch` its page with `fresh=true`; when that is
  walled, the rescue chain tries the browser; else the price comparison
  sites: geizhals.de/.at, idealo.de (de), kakaku.com (ja), smzdm.com (zh),
  danawa.com (ko), pricespy. `fetch("https://geizhals.de/?fs=<query>")`
  reads its listing directly.
- `sold=true` on ebay: what things really sold for.
- amazon `price_asc` lists accessories first: give `price_min`.

## science and medicine

- `research` with `engines: ["science"]` (pubmed, arxiv, openalex, crossref)
  plus a web query; openalex gives citation counts and open-access links.
- full text: the doi page, then arxiv/pmc/the open-access link from openalex,
  then `filetype:pdf "<title>"`. `focus` for the one number you need.
- guidelines and labels: sources.md (medicine row). zh, ru, de, ja sources
  often carry trials and reports english search misses.

## social media and forums

- reddit: `fetch` any thread (redlib frontends, comments included);
  `engines: ["reddit"]` or `sites: ["reddit.com"]` to find threads. reddit's
  own `.json` endpoints are closed since 2026-05.
- x / twitter: `fetch` a post url (fxtwitter api, then nitter); a profile
  reads its recent posts. search x through `sites: ["x.com"]`.
- youtube: `fetch` a video: title, description, the full transcript
  (`lang` picks the transcript language).
- instagram, tiktok, threads, bluesky, telegram (`t.me/<channel>/<id>`):
  `fetch` the url.
- linkedin: company and job pages read directly; profiles and posts mostly
  need a login: use search snippets.

## china, korea, japan, russia

- zh: `research` with lang zh (baidu, so.com, startpage); `["dev"]` for
  juejin/csdn/v2ex. zhihu question pages need a login (403 to every client
  and the browser): use the search snippets, zhuanlan articles via the
  browser route, or the same topic on other sites. bilibili: `fetch` reads
  video pages.
- ko: naver + naver blog + daum answer by default; reviews live on naver blog
  and tistory.
- ja: startpage + yahoo with lang ja; 5ch, kakaku reviews, note.com, zenn,
  qiita.
- ru: yandex (spaced wide, rests after a captcha), startpage, yahoo; habr,
  pikabu, 4pda.

## code and errors

- an error message: `search` it "in quotes" with `["codesearch"]` and
  `["dev"]`, plus `sites: ["github.com"]` for issues; `gh search issues`.
- a library: `["code"]` and `["packages"]`; then `fetch` the repo url
  (facts + readme) and its docs; `links` on the docs page to find the api
  reference; `links(sitemap=true)` to map the docs.

## news and fresh things

- `time: "day"` / `"week"` on every query, `fresh=true` on fetches.
- several languages: the same story is covered differently per country.

## when a page will not come

1. read `tried`: which routes failed and why.
2. `route="browser"` if the browser was not tried (javascript pages, walls).
3. another url for the same content: the mobile site (`m.`), an amp or
   print view, the site's api or rss, an embed, the archive
   (`route="wayback"`), a mirror or a frontend.
4. search the page's title in quotes: someone quoted or mirrored it.
5. tell the user what stayed out of reach and why.
