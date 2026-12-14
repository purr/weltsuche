---
name: weltsuche-social
description: use when a task needs what people post or say - a reddit thread and its comments, an x or twitter post or profile, a youtube video's transcript, an instagram, tiktok, threads, bluesky, mastodon or telegram post or channel, a hacker news or stack overflow discussion, bilibili or weibo, owner reports and experiences, or a thread on a forum (discourse, phpbb, xenforo, vbulletin) that web search indexes badly. tools - fetch on the post urls, search with engines forums, reddit, social, video, youtube, bilibili, site_search on a forum, dork_search forums and discussions presets.
---

# weltsuche: social media and forums

finding and reading are two steps. find the posts with a search, then read
them with one `fetch`: these sites wall off plain clients, and fetch reads
each through its api, embed page or a public frontend. `url` in the reply
stays the original to cite; `via` names what was read.

## reading, by site

| url | what fetch returns |
|---|---|
| reddit thread | the post and its comments: the post page and up to 2 more pages through reddit's own loader, in the thread's own sort, which the note names (`?sort=top`, `new` or `old` in the url reads another order; `focus` finds a comment far down a big thread); archives (arctic shift, pullpush) for removed posts |
| subreddit, user page | the posts it lists: the page's own and up to 2 more pages |
| reddit search (`reddit.com/search/?q=`) | the posts it finds with their reddit addresses, through redlib's search page: reddit's own search answered this client 403 (2026-11-28) |
| x post or profile | the post with its thread and top replies, or a profile with its latest posts (fxtwitter, syndication, nitter) |
| youtube video | title, channel, views, description, the full transcript; `lang` picks the transcript language. channels and playlists too |
| instagram profile or post | bio, counts, the latest 12 posts; a post's caption, likes and the first comments. older posts and stories need a login |
| tiktok video or profile | caption, author, counts, sound |
| threads | the post and its counts, no replies; or a profile's latest posts with their like and reply counts |
| bluesky, mastodon | the post with replies, or a profile's latest posts |
| telegram | a post as `t.me/<channel>/<id>`, a channel as `t.me/s/<channel>` |
| hacker news item | the story with its whole comment tree |
| stack exchange question | question and answers through the api (300 requests a day keyless) |
| bilibili, weibo | video facts and comments; weibo through m.weibo.cn |

zhihu and xiaohongshu have no route: use search snippets. linkedin
profiles are a login wall; company and job pages read.

## finding

- people write about a product, supplement, tool or health topic under its
  category, not its brand names: search the category phrase too, with
  "best", "review", "experience" or "reddit" ("peptide nasal sprays
  reddit" beside "semax oxytocin nasal spray"). a search of the default
  engines asks reddit by itself and keeps 2 threads (a quarter of a long
  list) among its results, and `search` adds the category, "forum" and
  "experience" angles for an english query, the forum and review words of
  other languages (see "stretch the query" in the weltsuche skill).
- small forums (xenforo, phpbb, discourse boards of one hobby or one
  substance) come up for the topic with the word "forum" in the query's
  language ("peptide nasal sprays forum", "Kreatin Gummies Forum"): google
  answered that with threads of eight forums no plain query showed. reddit
  is one forum of many; ask beyond it.
- `engines: ["forums"]` asks reddit and hacker news. `["reddit"]` alone is
  reddit's own search of posts (recent posts first, `time` day to year);
  `sites: ["reddit.com"]` on the web engines finds a thread famous on the
  web; `fetch` of a reddit search url
  (`https://www.reddit.com/search/?q=...`) lists up to 40 posts.
- `engines: ["video"]` is youtube, tiktok, dailymotion, peertube (sepiasearch), odysee, rumble, vimeo, bitchute and brighteon; niconico for ja, bilibili for zh; `time` filters
  by upload date where the platform does.
- `engines: ["social"]` searches bluesky posts, lemmy posts and a mastodon
  hashtag (the query's words joined: "raspberry pi" is #raspberrypi).
- x has no working search here: `sites: ["x.com"]` on the web engines.
- `dork_search` preset `forums` (thread urls of the language's big forums)
  or `discussions` (reddit, hn, stack exchange and the language's q&a sites).
- the language's own places: 5ch (ja), pikabu (ru), tieba (zh), naver blog
  and cafe (ko), dcinside (ko).

## a forum the engines miss

first `search` with `sites: ["the forum's domain"]`; it answers in
seconds. when that comes back thin, `site_search` runs the forum's own
search (discourse, phpbb, xenforo, vbulletin, invision, smf, discuz,
flarum, nodebb, lemmy, mastodon). the first search of a site takes 10 to
70 s and a third of them failed (2026-11-30); `how` says which search
answered.

## examples

threads about a problem, then the best ones read:

```json
{"tool": "search", "queries": [
  {"query": "sony wh-1000xm5 hinge crack", "engines": ["forums"]},
  {"query": "WH-1000XM5 ヒンジ 割れ", "lang": "ja", "sites": ["5ch.net", "kakaku.com"]}], "read": 4, "focus": "hinge crack ヒンジ"}
```

several posts at once:

```json
{"tool": "fetch", "requests": [
  {"url": "https://www.reddit.com/r/headphones/comments/abc123/"},
  {"url": "https://x.com/example/status/1234567890"},
  {"url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ", "lang": "en", "focus": "battery"}]}
```

a discourse forum's own search, two threads read:

```json
{"tool": "site_search", "site": "discuss.python.org", "query": "free threading wheels", "read": 2}
```

## reporting

self-reports are unverified experience. count how many independent
posters report the same thing, give the date of each post, and weigh it
against tests or papers where they exist.
