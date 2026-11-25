# playbooks by topic

how to get each kind of answer with the fewest calls, and what each site does
to a plain client. measured 2026-11-24; sites change.

## travel: flights

- `flights(origin, destination, date, return_date, adults, children, seat,
  max_stops, currency, airlines, max_price)`: google flights, real prices,
  times, airlines, stops, layovers, flight numbers, planes, co2. iata codes;
  several airports comma-separated (`"JFK,EWR"`), city codes (`"LON"`);
  airlines as codes or alliances (`ONEWORLD`). it returns the google flights
  url: give it to the user. a round trip lists the outbound options priced
  for the whole trip; the return choice is on the url.
- `cheapest` is the cheapest of every itinerary google returned, also when
  it is not among the `max_results` shown (the line says so). a negative
  `max_price` or an airline that is neither a 2-character iata code nor
  STAR_ALLIANCE, ONEWORLD or SKYTEAM answers "not searched: ..." at once. a
  search ends after 100 s or two network faults and says which.
- google sometimes answers several quick searches with a "verifying your
  session" check: the tool switches browser profile itself; if all are
  walled it says so and rests 90 s.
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
- kleinanzeigen's paid top ads come first in every order: skip them when
  sorting by price or date.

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
- instagram: `fetch` a profile (`instagram.com/natgeo/`) for its name,
  bio, follower and following counts, bio links and the latest 12 posts;
  `fetch` a post or reel url for its caption, likes, image alt text and the
  comments the page carries. both come from the data instagram's own page
  carries for logged-out visitors. the `web_profile_info` api the web app
  calls answers 404 to logged-out clients (www and i. hosts, web and
  android app ids, seen 2026-11-24), so a 404 there says nothing about the
  account. older posts, stories and follower lists need a login. one field
  the reader leaves out (a user id, a highlight title) comes straight from
  the page source with `http_request`:
  `http_request(url="https://www.instagram.com/natgeo/", warmup=true,
  find="\"(?:biography|follower_count|id)\":")` loads the home page first
  for instagram's cookies, then returns each match with its context.
- tiktok, threads, bluesky, telegram (`t.me/<channel>/<id>`): `fetch` the
  url.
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

## dated information

checked live 2026-11-25.

- results from a period: `time` (`day`, `week`, `month`, `year`) on any
  search; startpage, google, duckduckgo, brave, bing and yahoo apply it, and
  `summary` names the engines that did not (wikipedia has no date filter).
  a range goes into the query: `after:2024-09-01 before:2024-12-31` for
  startpage and google, `date:20240901..20241231` for yandex, `year>2025`
  for marginalia ([dorks.md](dorks.md) has the rest). startpage's snippets
  open with the page's date (`Oct 7, 2024 ...`).
- a page's own date: `fetch` returns `date` from the page's metadata next to
  `title`; an archived copy's `notes` give the capture's date.
- a page as it was on a day: `fetch("https://web.archive.org/web/<yyyymmdd>/<url>")`
  reads the capture nearest that day, and `via` names the one taken
  (`/web/20050601/http://www.python.org/` came back as `20050602021327`).
  `/web/<yyyy>/<url>` takes a year.
- every capture with its date: the wayback cdx api through `http_request`:
  `http_request(url="https://web.archive.org/cdx/search/cdx", params={"url":
  "python.org", "output": "json", "fl": "timestamp,original,statuscode",
  "filter": "statuscode:200", "from": "2005", "to": "2006", "collapse":
  "timestamp:6", "limit": "50"})` answers a header row, then one
  `[timestamp, original, statuscode]` row per capture. `collapse:
  "timestamp:6"` keeps one capture a month (8: one a day), `from` and `to`
  take yyyy up to yyyymmddhhmmss, `limit: "-3"` the newest three.
- archive.today: `fetch("https://archive.ph/newest/<url>")` reads its
  newest capture (`via` carries its timestamp);
  `http_request(url="https://archive.ph/timemap/<url>")` lists every
  capture as a link-format line with `datetime="..."`, oldest first
  (python.org's starts on 22 Oct 1997 and runs to 151,212 characters: pass
  `find` with the year you want, or `offset`). archive.ph does not resolve
  through every dns resolver; archive.is, archive.li and archive.md are the
  same archive.
- when a fact on a page changed: read the capture before and after the date
  in question, or one capture a year from the cdx list.

## when a page will not come

1. read `tried`: which routes failed and why.
2. `route="browser"` if the browser was not tried (javascript pages, walls).
3. another url for the same content: the mobile site (`m.`), an amp or
   print view, the site's api or rss, an embed, the archive
   (`route="wayback"`), a mirror or a frontend.
4. search the page's title in quotes: someone quoted or mirrored it.
5. tell the user what stayed out of reach and why.
