"""sites that wall off plain clients, and every route that still reads them.

a plain client reads little or nothing from reddit (a javascript check), x,
instagram, threads, tiktok and bluesky (javascript apps), youtube (a page
whose only text is its footer), stack exchange (403), quora (a javascript
shell), imdb (aws waf) or zhihu (403 behind a javascript cookie check). each
site in table.py lists its routes in order of preference: the site's own data (its
public api, the json its own page carries for its scripts, its embed page),
then public frontends (frontends.py), then archives. `fetch` runs them
through `_race`: the next route starts when one fails or is slow, the first
good answer wins, and every failure is named in the reply.

measured 2026-11-24:
  reddit     reddit itself: a session without reddit's cookies gets a
             javascript check (a form whose script doubles a token into its
             `solution` field and submits it), answered here; the post page
             then carries the post and its first 25 or so comments, and its
             "more comments" loader (a post with the page's cursor and the
             csrf cookie) the next pages. subreddits, search and user pages
             read the same way. old.reddit sends logged-out readers to
             /login; .json and rss: 403. redlib: catsarch pays anubis
             (difficulty 1); most others sit behind cloudflare or go-away
             (argon2 proof of work, a meta refresh). arctic shift and
             pullpush archives: a post and its comments
  x          fxtwitter's v2 api: /2/conversation (the post, its thread, the
             top replies), /2/profile and /2/profile/{u}/statuses (a profile
             and its latest posts; /2/profile answered 404 for accounts its
             v1 /{u} has), /2/search (503, "unavailable"); fxtwitter v1;
             twitter's syndication api (cdn.syndication.twimg.com, with the
             token its embed script computes; a wrong token passed too);
             vxtwitter (cloudflare 403); nitter (tiekoetter pays anubis,
             xcancel is suspended, poast is gone); the syndication timeline
             (429 on the first request)
  youtube    youtube's player api (android client): title, channel, views,
             description, caption tracks and their text (a track's own
             translation, &tlang=, answered google's 429 "sorry" page);
             channel, playlist and results pages from the data the page
             carries (ytInitialData). invidious
  instagram  instagram's own post and profile pages carry their data for
             logged-out visitors: a post's caption, counts, place and first
             comments; a profile's bio, counts and 12 latest posts. the
             web_profile_info api answered 404 to every client tried; the
             embed page; kittygram
  tiktok     the page's own data (__UNIVERSAL_DATA_FOR_REHYDRATION__): a
             video's caption, author, counts, sound and the transcript of its
             caption track; a profile's bio and counts. tiktok's oembed now
             answers without the caption
  threads    the embed page of a post (/@user/post/ or /t/); a profile from
             its page's data (the latest posts)
  bluesky    bluesky's public api: a post with its replies, a profile with
             its latest posts
  telegram   a post through its embed page; a channel through t.me/s/
  linkedin   jobs through linkedin's guest job api (a posting, a search);
             company pages read under another browser profile (999 under
             chrome); a person's profile is a login wall for every client
  quora      the question page's relay data (the answers, pushed as json)
  imdb       imdb's public graphql api (api.graphql.imdb.com); the page is
             an aws waf challenge
  kinopoisk  a film, series or person page past yandex's sso redirect, read
             from the page's schema.org data and its table of facts
  pinterest  pinterest's widget api (board, pinner, saves) and the pin
             page's own title and description
  weibo      the m.weibo.cn api, after weibo's visitor system hands out a
             visitor's cookies (genvisitor2), as its script does
  bilibili   bilibili's view api and its comment api
  mastodon   any server's own api for a post (/@user/<id>) and a profile
  hn         algolia's item api: a story with its whole comment tree
  github     issues and pull requests through github's api
  substack   a publication's own post api
  medium     reads directly; libmedium when it does not
  stack ex.  the stack exchange api (300 requests a day without a key)
  code file  a file page on github, codeberg or gitlab is read as the raw
             file (github's shows line numbers only, gitlab's is javascript)
  gitee      a bot wall (http 405) on every page; its public api reads a
             repository (facts and readme) and a file
  naver blog the post sits in a frame the page builds by javascript; the
             mobile page (m.blog.naver.com) carries the post itself
  crates.io  a javascript app; its api reads a crate's facts and readme
  pubmed     a cookie check (http 203) for plain clients; ncbi's e-utilities
             give the record as xml (citation, authors, abstract, mesh terms,
             ids), and pmc's jats xml the open full text after it
  pmc        an article's page and pdf are a javascript cookie wall (2026-11-28);
             its jats xml through efetch gives title, abstract and body
  pub2web    eurosurveillance, the microbiology society, annual reviews and
             others: the article page is a shell its script fills from a
             fragment (data-fullTexturl), each table from its own page; read
             the same way, the open copy for a page without a fragment
  amazon     a product page shows a session it does not know an interstitial;
             read through the amazon engine's session (engines/amazon.py)
  airbnb     a room page is a javascript app; its data (facts, ratings) and
             its json-ld (description) are read (engines/airbnb.py)
no route found: zhihu (every page and api answers 403 with a javascript
cookie check, zse-ck, or asks for a signed request), xiaohongshu (a login
wall; it redirects to rednote.com), facebook (the page's text is built by
javascript; the reader and the browser rescues read a page's intro). a site
not listed here is read directly.
"""

# what fetch.py and code that embeds weltsuche import; a test patches a
# private helper in the submodule that calls it, so the patch reaches it
from .common import Api, ApiError, Load, _html, _json, _request
from .table import applicable, match
from .tiktok import tiktok_scope
from .youtube import YOUTUBE_CLIENT, _pick_track, youtube_video

__all__ = ["YOUTUBE_CLIENT", "Api", "ApiError", "Load", "_html", "_json", "_pick_track", "_request", "applicable",
           "match", "tiktok_scope", "youtube_video"]
