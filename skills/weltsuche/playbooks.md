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
- trains and buses: `search` with `read` in the country's language (de: bahn.de,
  flixbus; it: trenitalia, italo; fr: sncf-connect; jp: jorudan, navitime).

## travel: stays

- `search` with the query `{query: "<place>", engines: ["airbnb"], params:
  {checkin, checkout, adults, children, price_min, price_max, room_type}}`: the query is the
  place. the prices are totals for the stay, also without dates (airbnb then
  picks the stay), and each snippet names the nights and the price of one
  (`7 nights x €127.29`); `price_min` and `price_max` are per night.
- `fetch` a room url (`/rooms/<id>`) for its facts, rules, reviews summary.
- hotels: `search` with `read`, `sites: ["booking.com"]` plus the local language;
  booking pages are read through the rescue chain (often the browser route).
- for a shortlist: research the neighbourhood (safety, noise, transport) in
  the local language on forums; reddit `r/<city>` threads.

## shops and prices

- `["shopping"]` per language and region: amazon and ebay everywhere,
  kleinanzeigen, geizhals and idealo for de, idealo for fr, it and es.
  amazon .com and .co.jp answer directly; an eu store that walls curl off
  is asked with the real browser's cookies, and when that fails too the
  engine answers through web engines with `site:amazon.de` hits (titles
  without live prices). ebay: akamai often refuses (on 2026-11-25 ebay.com
  and .de walled every route); same fallback, `/itm/` hits. kleinanzeigen
  answers directly (`location`, `radius_km`).
- lowest price over many merchants: geizhals (de, at) and idealo (de, at,
  fr, it, es, gb) as engines, `sort: "price_asc"`. idealo answers a query
  it has no product for with near matches, which are left out with a
  "weak matches" note: it found nothing. no engine: kakaku.com (ja),
  smzdm.com (zh), danawa.com (ko), pricespy.
- live price of one product: `fetch` its page (a link from a result, never
  a built one) with `fresh=true`; when that is walled, the rescue chain
  tries the browser. a shop's search page (`/s?k=`) is no way to prices:
  the engines above parse the offers.
- `sold=true` on ebay: what things really sold for.
- amazon `price_asc` lists accessories first: give `price_min`.
- kleinanzeigen's paid top ads come first in every order: skip them when
  sorting by price or date.
- reviews and reports of a product, supplement or tool: its names find
  shops; search the category too ("best <category> <year>", "<category>
  review", "<category> reddit") in the same call. see "stretch the query"
  in SKILL.md.

## science and medicine

- `search` with `read` and `engines: ["science"]` (pubmed, arxiv, openalex, crossref,
  europe pmc, dblp, inspire, zbmath; the language's own journals for ja, ru,
  fr, es and pt) plus a web query; openalex gives citation counts and
  open-access links. a drug, gene or condition: `["medical"]` (trials, us
  and eu labels, proteins, compounds, targets next to pubmed and europe
  pmc); one compound or target: `["pharmacology"]` (affinities,
  interactions, pharmacogenomics, adverse event reports). the literature on
  a drug, angle by angle: the `weltsuche-science` skill.
- full text: `paper` with the doi, pmid, pmcid, arxiv id or article url
  tries every route itself (article page, openalex, semantic scholar, pmc,
  biorxiv/medrxiv, arxiv, core, then sci-hub's mirrors, libgen and anna's
  archive, then an author's copy) and lists them in `tried`. `focus` for
  the one number you need.
- guidelines and labels: sources.md (medicine row). zh, ru, de, ja sources
  often carry trials and reports english search misses.

## social media and forums

- reddit: `fetch` any thread: reddit itself first (the post page and up to
  2 more comment pages, in the thread's own sort; `?sort=top`, `new` or
  `old` in the url reads another order, and `focus` finds a comment far
  down), then redlib frontends and the archives. `engines: ["reddit"]` is
  reddit's own search of posts, read through redlib (recent posts first,
  `time` day to year); `sites: ["reddit.com"]` on the web engines finds a
  thread famous on the web; `fetch` on a
  `reddit.com/search/?q=` url reads the posts through redlib's search page,
  since reddit's own search page refuses this client. reddit's own `.json`
  endpoints are closed since 2026-05.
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
- videos: `engines: ["video"]` searches youtube, tiktok, dailymotion, peertube (sepiasearch), odysee, rumble, vimeo, bitchute and brighteon; niconico for ja, bilibili for zh, with
  `time` as the upload date where the platform filters by it; `fetch` a hit for its transcript.
- linkedin: company and job pages read directly; profiles and posts mostly
  need a login: use search snippets.

## china, korea, japan, russia

- zh: `search` with lang zh (baidu, so.com, startpage); `["dev"]` for
  juejin/csdn/v2ex. zhihu question pages need a login (403 to every client
  and the browser): use the search snippets, zhuanlan articles via the
  browser route, or the same topic on other sites. bilibili: the `video`
  set searches it for zh, `fetch` reads video pages.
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

- `engines: ["news"]` (google news and bing news of the language and
  country; tagesschau for de; gdelt by name) with `time: "day"` / `"week"`
  (bing news has no year filter); `fresh=true` on fetches. a google news
  hit is a google redirect: `fetch` reads it as the publisher's page.
- several languages: the same story is covered differently per country.

## dated information

checked live 2026-11-25.

- results from a period: `time` (`day`, `week`, `month`, `year`) on any
  search; startpage, google, duckduckgo, brave, yandex, baidu, naver and
  yahoo (not `year`) apply it, bing applies none. `summary` names the
  engines without a date filter (wikipedia, marginalia), an engine's status
  a value it could not apply; the hits of both can be of any age.
  a range goes into the query: `after:2024-09-01 before:2024-12-31` for
  startpage and google, `date:20240901..20241231` for yandex, `year>2025`
  for marginalia ([dorks.md](dorks.md) has the rest). startpage's snippets
  open with the page's date (`Oct 7, 2024 ...`).
- a page's own date: `fetch` returns `date` next to `title`, from the page's
  metadata or, when the page names none, the extractor's guess: check it in
  the text before citing it. an archived copy's `notes` give the capture's
  date.
- a page as it was on a day: `fetch` on `https://web.archive.org/web/<yyyymmdd>/<url>`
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
- archive.today: `fetch` on `https://archive.ph/newest/<url>` reads its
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

1. read `tried`: which routes failed and why, and `next`: the calls worth
   making now.
2. `route="browser"` if the browser was not tried (javascript pages, walls).
   a page that loads its content from an api: `inspect` it, then replay the
   call with `http_request`.
3. another url for the same content, found on the page or in a result:
   the mobile site (`m.`), an amp or print view, the site's api or rss, an
   embed, the archive (`route="wayback"`), a mirror or a frontend.
4. search the page's title in quotes: someone quoted or mirrored it.
5. tell the user what stayed out of reach and why.
