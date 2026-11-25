"""sites that wall off plain clients, and every route that still reads them.

a plain client reads little or nothing from reddit (a javascript check), x,
instagram, threads, tiktok and bluesky (javascript apps), youtube (a page
whose only text is its footer), stack exchange (403), quora (a javascript
shell), imdb (aws waf) or zhihu (403 behind a javascript cookie check). each
site below lists its routes in order of preference: the site's own data (its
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
             video's caption, author, counts and sound; a profile's bio and
             counts. tiktok's oembed now answers without the caption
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
             give the citation and abstract as text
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

import asyncio
import base64
import html as htmllib
import json
import math
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Callable
from urllib.parse import parse_qs, parse_qsl, quote, unquote, urlencode, urljoin, urlsplit
from xml.etree import ElementTree

from curl_cffi.requests.exceptions import RequestException
from selectolax.parser import HTMLParser

from . import net
from .engines import airbnb, amazon, github
from .engines.common import ParseError
from .models import Page
from .text import decode_html, head_meta, visible_text

# youtube's player api answers per client; the android client is the one
# whose caption urls work without a proof-of-origin token (the web client's
# came back empty, 2026-09-29). the version is the one that answered then.
YOUTUBE_CLIENT = {"clientName": "ANDROID", "clientVersion": "20.10.38"}

# a transcript is cut into paragraphs of about this many seconds, each opened
# with its timestamp, so a quote can be found in the video
TRANSCRIPT_PARAGRAPH_S = 30

REDDIT_COMMENT_DEPTH = 8
BLUESKY_REPLY_DEPTH = 6
HN_COMMENT_DEPTH = 10

# reddit's post page carries its first 25 or so comments; each "more
# comments" page a browser loads on scrolling adds about ten more
REDDIT_MORE_PAGES = 2

# entries shown from a listing (a subreddit, a profile's posts, a channel's
# videos, a job search) and replies shown under one post
LIST_MAX = 40
REPLIES_MAX = 40

# -- answers ------------------------------------------------------------------

def api_page(url, via, text, notes, **meta):
    """a page read through an api: `url` is what the model cites, `via` the
    api asked, `notes` which api it was and what the answer leaves out."""
    return Page(url=url, via=via, status=200, content_type="application/json", kind="api",
                text=text, notes=[n for n in notes if n], **meta)


def data_page(url, via, text, notes, **meta):
    """a page read from the data a site's own html carries for its scripts
    (the json a javascript app renders from), not from its visible text."""
    return Page(url=url, via=via, status=200, content_type="text/html", kind="data",
                text=text, notes=[n for n in notes if n], **meta)


class ApiError(Exception):
    """an api answered, but not with the data asked for. the route runner in
    fetch.py reports it under the route's name."""

    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


def _may_pass(e):
    """whether a side request's failure (a readme, a transcript) may pass, so
    that the page without it is partial and not cached: a network failure, a
    rate limit or a server error may; a refusal, a 404 or an answer that
    cannot be read will not. a refused crates readme was marked partial and
    so read again on every fetch (review 2026-10-30, here since 2026-11-24)."""
    if isinstance(e, RequestException):
        return True
    return isinstance(e, ApiError) and e.status is not None and (e.status == 429 or e.status >= 500)


def _iso(ts):
    if not ts:
        return ""
    try:
        return datetime.fromtimestamp(float(ts), timezone.utc).date().isoformat()
    # a site's timestamp of inf, nan or 1e20 raised out of the read; windows
    # gives OSError for years past 3000 (review 2026-11-25)
    except (OverflowError, ValueError, OSError):
        return ""


def _n(value):
    """a count as a person reads it (12,446,863); '?' when there is none, and
    a count the site already wrote out ("12K") as it is."""
    if value is None or value == "":
        return "?"
    try:
        return f"{int(float(value)):,}"
    # OverflowError: a count of "inf" (review 2026-11-25)
    except (TypeError, ValueError, OverflowError):
        return str(value)


def _int(value):
    """a whole number a site sent (a duration, an indent), None for one that
    is none: int() raised on "3:20", "inf" and "nan" and the route failed as
    a weltsuche bug (review 2026-11-25)."""
    try:
        n = float(value)
    except (TypeError, ValueError):
        return None
    return int(n) if math.isfinite(n) else None


def _line(text):
    """text folded into one line."""
    return " ".join(str(text or "").split())


def _api_error(resp):
    """ApiError for an api answer other than 200: the status, what the api
    said when it says it in json (stack exchange's throttle message, github's
    reason), and whether a retry can help."""
    status = resp.status_code
    try:
        body = resp.json()
    except ValueError:
        # an html or empty error page: the status says enough, unless it is
        # a wall in front of the api, which was read as "busy, worth a retry
        # later" (review 2026-10-30, here since 2026-11-24)
        body = None
        wall = _wall(resp, status)
        if wall:
            return wall
    said = (body.get("error_message") or body.get("message") or "") if isinstance(body, dict) else ""
    text = f"http {status}" + (f": {' '.join(str(said).split())[:200]}" if said else "")
    wait = _rate_limit_s(resp.headers)
    if status == 403 and wait is not None:
        # github answers its rate limit with a json 403 and
        # x-ratelimit-remaining: 0 (docs.github.com, rest "rate limits"); read
        # as a refusal, a repository was cached a day without its readme
        # (review 2026-10-30). a 429 it is, for _may_pass and fetch
        status = 429
    if status == 429 or status >= 500:
        text += f"; retry in {wait}s" if wait else "; worth a retry later"
    return ApiError(text, status)


def _wall(resp, status):
    """ApiError("blocked: ...") when an answer that is no json is a bot
    wall (its phrases, its url or a vendor's header), else None."""
    marker = net.challenge_marker(status, str(resp.url), resp.text, headers=resp.headers)
    if not marker:
        return None
    return ApiError(f"blocked: {net.wall_error(status, marker, resp.headers).removeprefix('blocked ')}", status)


def _rate_limit_s(headers):
    """the seconds an api's rate limit headers ask to wait, None when they
    say none is reached: Retry-After, else x-ratelimit-remaining 0 with
    x-ratelimit-reset in epoch seconds (github's convention, and others')."""
    if headers.get("retry-after"):
        return net.retry_after_s(headers.get("retry-after"))
    if (headers.get("x-ratelimit-remaining") or "").strip() != "0":
        return None
    reset = (headers.get("x-ratelimit-reset") or "").strip()
    # isdigit alone took "²", and int() refuses past 4300 digits: either one
    # turned a rate limit into an internal error (2026-11-24)
    readable = reset.isascii() and reset.isdigit() and len(reset) <= 12
    return max(0, int(reset) - int(time.time())) if readable else 0


async def _request(rt, method, url, *, lang="en", document=False, bucket=None, **kw):
    """one request through the fetch session, spaced per host, every
    redirect hop vetted by net.Http.request. a route's url, and where it
    redirects, come from the url asked for or from an api's answer
    (youtube's caption track, crates.io's readme), and curl had followed a
    302 to 127.0.0.1 or the lan unvetted (research 2026-10-30, here since
    2026-11-24). UnsafeUrl becomes ApiError("refused: ..."), which the route
    runner in fetch.py reports under the route's name."""
    try:
        return await rt.http.request("fetch", method, url, lang=lang, document=document, check=False,
                                     bucket=bucket or f"fetch:{urlsplit(url).hostname}", **kw)
    except net.UnsafeUrl as e:
        raise ApiError(f"refused: {e}") from e


async def _json(rt, url, params=None, *, method="GET", json_body=None, headers=None, spaced=True, data=None,
                listing=False, referer=None, lang="en"):
    """one api request through the fetch session, spaced per api host. the
    decoded json object (a list too with `listing`); ApiError for any other
    answer, RequestException for a network failure. `spaced=False` for the
    second call of one page read (the answers after the question), which
    would otherwise wait the full gap behind the first."""
    resp = await _request(rt, method, url, lang=lang, params=params, json_body=json_body, data=data,
                          extra_headers=headers, spaced=spaced, referer=referer)
    if resp.status_code != 200:
        raise _api_error(resp)
    try:
        out = resp.json()
    except ValueError as e:
        # a wall served with http 200 in front of the api is named as one
        # (review 2026-10-30, here since 2026-11-24)
        wall = _wall(resp, 200)
        if wall:
            raise wall from e
        raise ApiError(f"http 200 but not json ({resp.headers.get('content-type', 'no content type')})") from e
    if not isinstance(out, dict) and not (listing and isinstance(out, list)):
        raise ApiError(f"answered a json {type(out).__name__}, not an object")
    return out


async def _text(rt, url, params=None, *, headers=None, spaced=True):
    """one api request that answers with text rather than json, through the
    fetch session, spaced per api host; ApiError for anything but http 200
    with a body."""
    resp = await _request(rt, "GET", url, params=params, extra_headers=headers, spaced=spaced)
    if resp.status_code != 200:
        raise _api_error(resp)
    if not resp.text.strip():
        raise ApiError("http 200 with an empty body", 200)
    return resp.text


async def _html(rt, url, lang, *, params=None, headers=None, referer=None, spaced=True):
    """(status, final url, html) of a page asked for the way a browser asks
    for a document, through the fetch session (its cookies kept and saved),
    spaced per host. only for urls a route builds on a fixed public host: a
    host taken from the url being read goes through _vetted_json."""
    resp = await _request(rt, "GET", url, lang=lang, document=True, params=params, referer=referer,
                          extra_headers=headers, spaced=spaced)
    return resp.status_code, str(resp.url), decode_html(resp.content or b"", resp.headers.get("content-type") or "")


async def _vetted_json(rt, url, lang, *, spaced=True, listing=False):
    """json from a host the url being read names (a mastodon server): loaded
    as fetch loads a page, every hop vetted and curl pinned to the vetted
    addresses, so a url cannot point an api read at this machine or the
    local network (see net.Http.navigate)."""
    try:
        resp, body, cut = await rt.http.navigate("fetch", url, lang=lang, bucket=f"fetch:{urlsplit(url).hostname}",
                                                 max_bytes=lambda ctype: (rt.config.FETCH_MAX_BYTES, "FETCH_MAX_BYTES"),
                                                 readable=lambda ctype: True,
                                                 spaced=spaced)
    except net.UnsafeUrl as e:
        raise ApiError(f"refused: {e}") from e
    if resp.status_code != 200:
        raise ApiError(f"http {resp.status_code}", resp.status_code)
    if cut:
        raise ApiError(f"the answer is incomplete ({cut})")
    try:
        out = json.loads(body)
    # RecursionError: json nested past python's reader (200,000 [ in a row),
    # which failed as a weltsuche bug (review 2026-11-25)
    except (ValueError, RecursionError) as e:
        raise ApiError(f"http 200 but not json ({resp.headers.get('content-type') or 'no content type'})") from e
    if not isinstance(out, dict) and not (listing and isinstance(out, list)):
        raise ApiError(f"answered a json {type(out).__name__}, not an object")
    return out


def _cookie(rt, name, domain):
    """the value of a cookie the fetch session holds for `domain`, or ''."""
    for c in rt.http.session("fetch").cookies.jar:
        if c.name == name and (c.domain or "").lstrip(".").endswith(domain):
            return c.value or ""
    return ""


async def _warm(rt, home, cookie, domain, lang):
    """the first visit a browser makes: the site's home page, loaded once
    when the fetch session holds none of its cookies yet, so the page asked
    for next arrives with the cookies the site hands every new visitor (the
    owner's warm-up flow: main page first, then the page). true when it
    loaded the home page."""
    if await rt.http.has_cookie("fetch", cookie, domain):
        return False
    await _html(rt, home, lang)
    return True


# -- data a page carries for its scripts ----------------------------------------

# the opening tag only, its attributes bounded: `(.*?)</script>` scanned to
# the end of the page from every opening tag that is never closed, and an
# unbounded [^>]* from every "<script" without a ">": 2.7 s on 32 kb
# (review 2026-11-25)
_JSON_SCRIPT = re.compile(r'<script\b[^>]{0,2000}?\btype="application/json"[^>]{0,2000}>')


def json_scripts(html):
    """every json value a page embeds in <script type="application/json">:
    the data meta's apps (instagram, threads, facebook) and tiktok render
    from. scripts that do not parse are passed over."""
    out, at = [], 0
    while m := _JSON_SCRIPT.search(html, at):
        end = html.find("</script>", m.end())
        if end < 0:
            break  # no script after this one is closed either
        at = end + len("</script>")
        try:
            out.append(json.loads(html[m.end():end]))
        except (ValueError, RecursionError):
            continue  # a script of that type holding something else (or nested past the reader): not data
    return out


def _find(obj, pred, limit=2000):
    """the dicts anywhere inside `obj` for which pred(d) holds, in document
    order (nested matches included)."""
    found, stack = [], [obj]
    while stack and len(found) < limit:
        o = stack.pop()
        if isinstance(o, dict):
            try:
                hit = pred(o)
            except (AttributeError, TypeError, KeyError):
                hit = False  # a dict of another shape than the predicate expects
            if hit:
                found.append(o)
            stack.extend(reversed(list(o.values())))
        elif isinstance(o, list):
            stack.extend(reversed(o))
    return found


def _js_value(html, marker):
    """the json value assigned right after `marker` in a page's script
    (`var ytInitialData = {...};`), read exactly by the json decoder rather
    than cut out by a pattern; None when the page has none."""
    i = html.find(marker)
    if i < 0:
        return None
    start = min((j for j in (html.find("{", i), html.find("[", i)) if j >= 0), default=-1)
    if start < 0:
        return None
    try:
        value, _ = json.JSONDecoder().raw_decode(html, start)
    except (ValueError, RecursionError):
        return None  # RecursionError: nested past python's json reader, as in json_scripts
    return value


def _meta(html, *names):
    """the content of the first <meta> of these names or properties, read
    from the whole document: pinterest writes its head after 1.2 mb of
    script (2026-11-24). cpu work on a big page: call it in a thread."""
    tree = HTMLParser(html)
    for name in names:
        node = tree.css_first(f'meta[property="{name}"]') or tree.css_first(f'meta[name="{name}"]')
        if node is not None and (node.attributes.get("content") or "").strip():
            return htmllib.unescape(node.attributes["content"].strip())
    return ""


# -- routes -------------------------------------------------------------------

def _always(parts):
    return True


@dataclass(frozen=True)
class Api:
    """the site's own api, or a public service that wraps it."""
    label: str
    read: Callable            # async (rt, url, lang) -> models.Page; raises ApiError
    applies: Callable = _always


@dataclass(frozen=True)
class Frontend:
    """a libredirect frontend; `path` maps the url onto an instance.
    `cookies` ((name, value) pairs) go with every request to its instances,
    `unfiltered_cookies` only when SAFE_SEARCH is "off"."""
    key: str
    path: Callable
    applies: Callable = _always
    cookies: tuple = ()
    unfiltered_cookies: tuple = ()


@dataclass(frozen=True)
class Load:
    """a page loaded like any other: the site itself (`url` the identity) or
    its embed page. `thin_is_weak`: a thin answer is kept only as a last
    resort, the next route is tried. `short`: the page is short by design
    (an embed), which says nothing about javascript. `gone`: (html) -> why
    the page is the embed of a post that is gone, "" for a post's; such a
    page is a 404, not the post."""
    label: str
    url: Callable
    applies: Callable = _always
    thin_is_weak: bool = False
    short: bool = False
    gone: Callable | None = None


def _embed_error(css):
    """a Load's `gone` for an embed that shows a deleted post as an error box
    under http 200 (`css` selects the box): telegram's "Post not found",
    instagram's "the post may have been removed", threads' "Thread not
    available", each in the page's language (seen live 2026-11-25). the box
    came back as the post (review 2026-11-25)."""
    def gone(html):
        box = HTMLParser(html).css_first(css)
        if box is None:
            return ""
        return " ".join(box.text(deep=True, separator=" ").split()) or "the embed shows its error box"
    return gone


@dataclass(frozen=True)
class Site:
    name: str
    hosts: tuple
    routes: tuple
    # whether the page text mentions the url's path words (see
    # frontends.relevant). a youtube url's only word is the video id.
    words_in_text: bool = True
    match: Callable | None = field(default=None, compare=False)


# -- reddit -------------------------------------------------------------------

REDDIT = "https://www.reddit.com"

_REDDIT_POST = re.compile(r"/comments/([a-z0-9]+)", re.I)


def _reddit_post(parts):
    m = _REDDIT_POST.search(parts.path)
    return m.group(1).lower() if m else None


def _reddit_text(post, comments, archived=True):
    """post then comments, one line per comment, indented by depth."""
    lines = [
        f"r/{post.get('subreddit', '')} · u/{post.get('author', '')} · score {post.get('score', '?')} · "
        f"{post.get('num_comments', '?')} comments · {post.get('date') or _iso(post.get('created_utc'))}",
        htmllib.unescape(post.get("title", "")),
        htmllib.unescape(post.get("selftext") or post.get("url") or ""),
        "",
        "comments:" if comments else ("no comments archived" if archived else "no comments on the page"),
    ]
    for depth, c in comments:
        body = " ".join(htmllib.unescape(c.get("body", "")).split())
        lines.append(f"{'  ' * depth}- u/{c.get('author', '')} ({c.get('score', '?')}): {body}")
    return "\n".join(lines)


def reddit_check(html):
    """whether a reddit answer is its javascript check: a page whose only
    content is a form its own script fills in and submits."""
    head = html[:20000]
    return 'name="js_challenge"' in head and "jsc_token" in head


# the script doubles a token: `await(async e=>e+e)("88104599fc177c32")`
_REDDIT_SOLVE = re.compile(r"\(\s*async\s*\(?\s*(\w+)\s*\)?\s*=>\s*\1\s*\+\s*\1\s*\)\s*\(\s*\"([^\"]+)\"\s*\)")


def reddit_answer(html):
    """(form action, fields) that answer reddit's javascript check: its
    script puts the token doubled into the form's `solution` and submits the
    form with the page's own query appended (seen 2026-11-24). ValueError
    when the check has another shape: it is then not answered blind."""
    m = _REDDIT_SOLVE.search(html)
    form = HTMLParser(html).css_first("form")
    if m is None or form is None:
        raise ValueError("reddit's javascript check has a new shape (no doubled token or no form); not answered")
    fields = []
    for node in form.css("input[name]"):
        name = node.attributes.get("name") or ""
        fields.append((name, m.group(2) * 2 if name == "solution" else node.attributes.get("value") or ""))
    if "solution" not in dict(fields):
        raise ValueError("reddit's javascript check has no solution field; not answered")
    return form.attributes.get("action") or "", fields


def reddit_thread(html):
    """(post, comments, deeper) from a reddit post page or a "more comments"
    fragment: the post as a dict shaped like the archives' (None in a
    fragment), each comment as (depth, dict), and how many comments have
    replies the page leaves for a click."""
    tree = HTMLParser(html)
    post = None
    node = tree.css_first("shreddit-post")
    if node is not None:
        a = node.attributes
        # the post's own text node; the slot around it also holds a "read
        # more" button
        body_node = (node.css_first(f'[id="{a.get("id")}-post-rtjson-content"]') if a.get("id") else None) \
            or node.css_first('[slot="text-body"]')
        body = visible_text(body_node.html) if body_node is not None else ""
        href = a.get("content-href") or ""
        if href and "/comments/" not in href:
            body = f"{body}\nlink: {href}" if body else f"link: {href}"
        post = {"subreddit": (a.get("subreddit-prefixed-name") or "").removeprefix("r/"),
                "author": a.get("author") or "[deleted]", "score": a.get("score") or "?",
                "num_comments": a.get("comment-count") or "?", "date": (a.get("created-timestamp") or "")[:10],
                "title": a.get("post-title") or "", "selftext": body}
    comments = []
    for c in tree.css("shreddit-comment"):
        a = c.attributes
        thing = a.get("thingid") or ""
        body_node = c.css_first(f'[id="{thing}-comment-rtjson-content"]') if thing else None
        if body_node is not None:
            body = visible_text(body_node.html)
        else:
            body = "[deleted]" if (a.get("author") or "[deleted]") == "[deleted]" else "[no text: removed, or an image]"
        try:
            depth = int(a.get("depth") or 0)
        except ValueError:
            depth = 0
        if depth <= REDDIT_COMMENT_DEPTH:
            comments.append((depth, {"author": a.get("author") or "[deleted]", "score": a.get("score") or "?", "body": body}))
    deeper = sum(1 for p in tree.css('faceplate-partial[loading="action"]') if "/more-comments/" in (p.attributes.get("src") or ""))
    return post, comments, deeper


def reddit_more(html):
    """(path, cursor) of the loader of the next top-level comments in a post
    page or a fragment, None when the page has no more."""
    node = HTMLParser(html).css_first("faceplate-partial#top-level-more-comments-partial")
    if node is None:
        return None
    src = node.attributes.get("src") or ""
    cursor = node.css_first('input[name="cursor"]')
    if not src.startswith("/svc/shreddit/more-comments/") or cursor is None:
        return None
    return src, cursor.attributes.get("value") or ""


def reddit_listing(html):
    """the posts a reddit listing page shows (a subreddit, a search, a user):
    dicts with title and url, and score, comments, author and date where the
    page has them."""
    tree = HTMLParser(html)
    out, seen = [], set()

    def add(item):
        if item["url"] and item["url"] not in seen:
            seen.add(item["url"])
            out.append(item)

    for p in tree.css("shreddit-post"):
        a = p.attributes
        add({"title": a.get("post-title") or "", "url": urljoin(REDDIT, a.get("permalink") or ""),
             "subreddit": a.get("subreddit-prefixed-name") or "", "author": a.get("author") or "",
             "score": a.get("score"), "comments": a.get("comment-count"), "date": (a.get("created-timestamp") or "")[:10]})
    for link in tree.css('a[data-testid="post-title"]'):
        href = link.attributes.get("href") or ""
        if "/comments/" in href:
            add({"title": link.text(strip=True) or link.attributes.get("aria-label") or "", "url": urljoin(REDDIT, href)})
    for c in tree.css("shreddit-profile-comment"):
        href = c.attributes.get("href") or ""
        if not href:
            continue
        # the thread's title rides in the link's label: "Thread for spez's
        # comment on <title>"
        label = next((a.attributes.get("aria-label") or "" for a in c.css("a[aria-label]")
                      if (a.attributes.get("aria-label") or "").startswith("Thread for")), "")
        thread = label.split(" comment on ", 1)[1] if " comment on " in label else ""
        body = c.css_first("div.md")
        when = c.css_first("faceplate-timeago")
        text = _line(visible_text(body.html))[:500] if body is not None else ""
        add({"title": f"comment on {thread!r}: {text}" if thread else f"comment: {text or '(its text loads by script)'}",
             "url": urljoin(REDDIT, href), "date": ((when.attributes.get("ts") or "") if when is not None else "")[:10]})
    return out


def reddit_more_posts(html):
    """the path of the loader of a listing's next posts (a subreddit's, a
    profile's or a search's), None when the page has none."""
    for p in HTMLParser(html).css("faceplate-partial"):
        src = p.attributes.get("src") or ""
        if (p.attributes.get("method") or "GET").upper() == "GET" and (
                "-more-posts/" in src or src.startswith("/svc/shreddit/search/")):
            return src
    return None


def _reddit_listing_title(parts, html):
    segs = [s for s in parts.path.split("/") if s]
    query = parse_qs(parts.query)
    if segs[:1] == ["search"] or "search" in segs[2:3]:
        where = f" in r/{segs[1]}" if segs[:1] == ["r"] and len(segs) > 1 else ""
        return f"reddit search{where}: {query.get('q', [''])[0]}"
    if segs[:1] in (["user"], ["u"]) and len(segs) > 1:
        return f"u/{segs[1]}" + (f" · {segs[2]}" if len(segs) > 2 else "")
    if segs[:1] == ["r"] and len(segs) > 1:
        sort = segs[2] if len(segs) > 2 else "hot"
        return f"r/{segs[1]} · {sort}" + (f" ({query['t'][0]})" if query.get("t") else "")
    return head_meta(html).get("title") or "reddit"


def _reddit_wall(html):
    """the phrase of a reddit page that refuses this client, or None: its
    recaptcha page ("prove your humanity") or the network block."""
    low = html[:30000].lower()
    return next((w for w in ("prove your humanity", "blocked by network security") if w in low), None)


async def _reddit_load(rt, target, lang):
    """(final url, html, whether reddit's javascript check was answered) of
    a page on www.reddit.com. a session's very first request got the
    recaptcha page, and the next one, carrying the cookie that page set
    (edgebucket), the javascript check, which is answered (2026-11-24): so
    after that page the read is tried once more. ApiError for a refusal or a
    missing page."""
    answered = False
    for attempt in (1, 2):
        status, final, html = await _html(rt, target, lang, spaced=attempt == 1)
        if reddit_check(html):
            try:
                action, fields = reddit_answer(html)
            except ValueError as e:
                raise ApiError(str(e), 403) from e
            dest = urljoin(REDDIT, action or urlsplit(target).path)
            if urlsplit(dest).hostname != "www.reddit.com":
                raise ApiError(f"reddit's javascript check sends the answer off reddit ({dest}); not followed", 403)
            # the form's fields, then the page's own query, as its script appends it
            params = fields + parse_qsl(urlsplit(target).query, keep_blank_values=True)
            status, final, html = await _html(rt, dest, lang, params=params, referer=target, spaced=False)
            answered, final = True, target
            if reddit_check(html):
                raise ApiError("reddit's javascript check came back right after it was answered", 403)
        if not _reddit_wall(html) or answered:
            break
    wall = _reddit_wall(html)
    if wall:
        raise ApiError(f"http {status}: reddit refused this client ({wall!r}" + (" after its javascript check was answered)"
                                                                                  if answered else ", twice)"), 403)
    if status != 200:
        raise ApiError(f"http {status}" + (": no such post, subreddit or user" if status == 404 else ""), status)
    return final, html, answered


async def _reddit_listing_page(rt, url, final, html, how, lang):
    """a listing as its posts: the page's own, then up to REDDIT_MORE_PAGES
    pages of the loader a browser calls on scrolling, LIST_MAX in all."""
    items = await asyncio.to_thread(reddit_listing, html)
    title = _reddit_listing_title(urlsplit(url), html)
    if not items:
        text = await asyncio.to_thread(visible_text, html)
        if len(text) < 200:
            raise ApiError("reddit's page lists no posts and carries little text", 404)
        return api_page(url, final, text, [how, "no list of posts on the page; this is its visible text"],
                        title=title, sitename="reddit")
    notes, partial, pages = [how], False, 0
    loader = await asyncio.to_thread(reddit_more_posts, html)
    while loader and pages < REDDIT_MORE_PAGES and len(items) < LIST_MAX:
        try:
            resp = await rt.http.request("fetch", "GET", urljoin(REDDIT, loader), lang=lang, document=False, check=False,
                                         spaced=False, referer=final, bucket="fetch:www.reddit.com",
                                         extra_headers={"Accept": "text/vnd.reddit.partial+html, text/html;q=0.9"})
        except RequestException as e:
            notes.append(f"the next posts could not be loaded ({net.describe(e)})")
            partial = True
            break
        if resp.status_code != 200:
            notes.append(f"the next posts could not be loaded (http {resp.status_code})")
            partial = True
            break
        known = {it["url"] for it in items}
        items += [it for it in await asyncio.to_thread(reddit_listing, resp.text) if it["url"] not in known]
        loader = await asyncio.to_thread(reddit_more_posts, resp.text)
        pages += 1
    lines = [title, ""]
    for i, it in enumerate(items[:LIST_MAX], 1):
        facts = [f"{it['subreddit']}" if it.get("subreddit") else "", f"u/{it['author']}" if it.get("author") else "",
                 f"score {it['score']}" if it.get("score") else "", f"{it['comments']} comments" if it.get("comments") else "",
                 it.get("date") or ""]
        facts = " · ".join(f for f in facts if f)
        lines.append(f"{i}. {htmllib.unescape(it['title'])}" + (f" ({facts})" if facts else ""))
        lines.append(f"   {it['url']}")
    more = "; reddit lists more on scrolling" if loader or len(items) > LIST_MAX else ""
    notes.append(f"{min(len(items), LIST_MAX)} posts{more}; fetch a post's url for its text and comments")
    return api_page(url, final, "\n".join(lines), notes, partial=partial, title=title, sitename="reddit")


async def reddit_site(rt, url, lang):
    """a reddit page from reddit itself: a post with its comments (the
    page's own and REDDIT_MORE_PAGES more pages of them), or a listing
    (subreddit, search, user) as the posts it shows."""
    parts = urlsplit(url)
    target = REDDIT + (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
    final, html, answered = await _reddit_load(rt, target, lang)
    how = "read from reddit itself" + (" after answering its javascript check" if answered else "")
    if _reddit_post(parts) is None:
        return await _reddit_listing_page(rt, url, final, html, how, lang)
    post, comments, deeper = await asyncio.to_thread(reddit_thread, html)
    if post is None:
        raise ApiError("reddit's page carries no post: removed, or the page changed", 404)
    notes, partial, pages = [how], False, 0
    loader = await asyncio.to_thread(reddit_more, html)
    while loader and pages < REDDIT_MORE_PAGES:
        path, cursor = loader
        try:
            resp = await rt.http.request(
                "fetch", "POST", urljoin(REDDIT, path), lang=lang, document=False, check=False, spaced=False,
                data={"cursor": cursor, "csrf_token": _cookie(rt, "csrf_token", "reddit.com")}, referer=final,
                bucket="fetch:www.reddit.com",
                extra_headers={"Accept": "text/vnd.reddit.partial+html, text/html;q=0.9", "Origin": REDDIT})
        except RequestException as e:
            notes.append(f"the next comments could not be loaded ({net.describe(e)})")
            partial = True
            break
        if resp.status_code != 200:
            notes.append(f"the next comments could not be loaded (http {resp.status_code})")
            partial = True
            break
        _, more, more_deeper = await asyncio.to_thread(reddit_thread, resp.text)
        comments += more
        deeper += more_deeper
        pages += 1
        loader = await asyncio.to_thread(reddit_more, resp.text)
    if loader:
        notes.append(f"{len(comments)} of {post['num_comments']} comments, best first; reddit has more on further pages")
    if deeper:
        notes.append(f"{deeper} comments have more replies than shown (reddit loads those on a click)")
    return api_page(url, final, _reddit_text(post, comments, archived=False), notes, partial=partial,
                    title=post["title"], author=post["author"], date=post["date"], sitename="reddit")


def _walk_arctic(children, depth, out):
    for child in children or []:
        if child.get("kind") != "t1" or depth > REDDIT_COMMENT_DEPTH:
            continue
        data = child.get("data", {})
        out.append((depth, data))
        replies = data.get("replies")
        if isinstance(replies, dict):
            _walk_arctic(replies.get("data", {}).get("children"), depth + 1, out)


async def reddit_arctic(rt, url, lang):
    post_id = _reddit_post(urlsplit(url))
    base = "https://arctic-shift.photon-reddit.com/api"
    posts = (await _json(rt, f"{base}/posts/ids", {"ids": post_id})).get("data") or []
    if not posts:
        raise ApiError(f"post {post_id} is not in its archive (yet)", 404)
    tree = await _json(rt, f"{base}/comments/tree", {"link_id": post_id, "limit": 1000})
    comments = []
    _walk_arctic(tree.get("data"), 0, comments)
    post = posts[0]
    missing = post.get("num_comments") and len(comments) < post["num_comments"]
    return api_page(url, f"{base}/posts/ids?ids={post_id}", _reddit_text(post, comments),
                    ["read through the arctic shift reddit archive",
                     f"{len(comments)} of {post['num_comments']} comments archived" if missing else ""],
                    title=htmllib.unescape(post.get("title", "")), author=post.get("author", ""),
                    date=_iso(post.get("created_utc")), sitename="reddit")


async def reddit_pullpush(rt, url, lang):
    post_id = _reddit_post(urlsplit(url))
    base = "https://api.pullpush.io/reddit/search"
    posts = (await _json(rt, f"{base}/submission/", {"ids": post_id})).get("data") or []
    if not posts:
        raise ApiError(f"post {post_id} is not in its archive", 404)
    flat = await _json(rt, f"{base}/comment/", {"link_id": post_id, "size": 100})
    children = {}
    for c in flat.get("data") or []:
        children.setdefault(c.get("parent_id", ""), []).append(c)
    comments = []

    def walk(parent, depth):
        for c in sorted(children.get(parent, []), key=lambda c: -(c.get("score") or 0)):
            if depth <= REDDIT_COMMENT_DEPTH:
                comments.append((depth, c))
                walk(f"t1_{c.get('id')}", depth + 1)

    walk(f"t3_{post_id}", 0)
    post = posts[0]
    return api_page(url, f"{base}/submission/?ids={post_id}", _reddit_text(post, comments),
                    ["read through the pullpush reddit archive (at most 100 comments)"],
                    title=htmllib.unescape(post.get("title", "")), author=post.get("author", ""),
                    date=_iso(post.get("created_utc")), sitename="reddit")


# -- x ------------------------------------------------------------------------

FXTWITTER = "https://api.fxtwitter.com"

# /jack/status/20, /i/status/20, /i/web/status/20, /jack/statuses/20/photo/1
_X_STATUS = re.compile(r"^/(?:i/web/|i/|([A-Za-z0-9_]{1,15})/)status(?:es)?/(\d{2,20})")
_X_PROFILE = re.compile(r"^/([A-Za-z0-9_]{1,15})(?:/(?:with_replies|media|highlights|articles|likes))?/?$")
_X_RESERVED = {"home", "explore", "search", "i", "settings", "messages", "notifications", "login", "signup", "tos",
               "privacy", "hashtag", "intent", "share", "compose", "jobs", "lists", "communities", "logout"}


def _x_status(parts):
    """(screen name or "", post id) of an x post url, else None."""
    m = _X_STATUS.match(parts.path)
    return (m.group(1) or "", m.group(2)) if m else None


def _x_profile(parts):
    m = _X_PROFILE.match(parts.path)
    return m.group(1) if m and m.group(1).lower() not in _X_RESERVED else None


def _x_search(parts):
    """the query of an x search or hashtag url, else None."""
    if parts.path.rstrip("/") == "/search":
        return parse_qs(parts.query).get("q", [""])[0].strip() or None
    m = re.match(r"^/hashtag/([^/?#]+)", parts.path)
    return "#" + unquote(m.group(1)) if m else None


def _to_radix(value, radix=36):
    """javascript's Number.prototype.toString(radix) for a finite double, as
    v8 writes it (DoubleToRadixCString): the shortest digits that read back
    as the same double, rounded half to even."""
    digits = "0123456789abcdefghijklmnopqrstuvwxyz"
    negative = value < 0
    value = abs(value)
    integer = math.floor(value)
    fraction = value - integer
    delta = max(math.nextafter(0.0, 1.0), 0.5 * (math.nextafter(value, math.inf) - value))
    frac, dot = [], False
    if fraction >= delta:
        dot = True
        while True:
            fraction *= radix
            delta *= radix
            digit = int(fraction)
            frac.append(digit)
            fraction -= digit
            if fraction > 0.5 or (fraction == 0.5 and digit & 1):
                if fraction + delta > 1:
                    # round up, carrying through the digits written so far
                    while True:
                        if not frac:
                            integer += 1
                            dot = False
                            break
                        d = frac.pop()
                        if d + 1 < radix:
                            frac.append(d + 1)
                            break
                    break
            if fraction < delta:
                break
    integer = float(integer)
    low = []
    # digits past a double's precision are written as zeros
    while integer / radix >= 2 ** 53:
        integer /= radix
        low.append("0")
    high = []
    while True:
        rem = math.fmod(integer, radix)
        high.append(digits[int(rem)])
        integer = (integer - rem) / radix
        if not integer > 0:
            break
    out = "".join(reversed(high)) + "".join(low)
    if dot:
        out += "." + "".join(digits[d] for d in frac)
    return ("-" if negative else "") + out


def syndication_token(tweet_id):
    """the token cdn.syndication.twimg.com's tweet-result asks for: twitter's
    embed script sends ((id / 1e15) * Math.PI).toString(36) with every "0"
    and "." removed. ported from v8 and checked against node on 3,510 ids
    (2026-11-24); that day the endpoint answered a wrong token as well, so
    the right one is sent in case it starts checking."""
    return _to_radix(int(tweet_id) / 1e15 * math.pi).replace("0", "").replace(".", "")


def _fx_date(s):
    return _iso(s.get("created_timestamp")) or (s.get("created_at") or "")


def _fx_status_lines(s):
    """one fxtwitter v2 post as lines: who and when, the text, media
    descriptions, a poll, a link card, the quoted post, a community note,
    the counts."""
    if not isinstance(s, dict):
        return []
    if s.get("type") == "tombstone":
        return [f"[a post that is not available: {s.get('reason') or s.get('message') or 'unavailable'}]"]
    a = s.get("author") or {}
    lines = [f"{a.get('name', '')} (@{a.get('screen_name', '')}) · {s.get('created_at', '')}"]
    if (s.get("reposted_by") or {}).get("screen_name"):
        lines[0] += f" · reposted by @{s['reposted_by']['screen_name']}"
    if (s.get("replying_to") or {}).get("screen_name"):
        lines.append(f"replying to @{s['replying_to']['screen_name']}")
    article = s.get("article") or {}
    if article.get("title"):
        lines.append(f"article: {article['title']}" + (f" — {article['preview_text']}" if article.get("preview_text") else ""))
    if s.get("text"):
        lines.append(s["text"])
    media = s.get("media") or {}
    for m in media.get("all") or media.get("photos") or []:
        alt = m.get("altText") or m.get("alt_text")
        if alt:
            lines.append(f"[{m.get('type', 'media')}: {_line(alt)}]")
        elif m.get("type") == "video" and _int(m.get("duration")):
            lines.append(f"[video, {round(float(m['duration']))} s]")
    poll = s.get("poll") or {}
    if poll.get("choices"):
        choices = "; ".join(f"{c.get('label')} {c.get('percentage')}%" for c in poll["choices"])
        lines.append(f"poll ({_n(poll.get('total_votes'))} votes, {poll.get('time_left_en') or 'closed'}): {choices}")
    card = s.get("card") or {}
    if card.get("title"):
        lines.append(f"link: {card['title']}" + (f" — {_line(card['description'])}" if card.get("description") else "")
                     + (f" ({card['url']})" if card.get("url") else ""))
    quote = s.get("quote")
    if isinstance(quote, dict):
        lines.append("quoting:")
        lines += [f"  {line}" for line in _fx_status_lines(quote)]
    note = s.get("community_note") or {}
    if note.get("text"):
        lines.append(f"community note: {note['text']}")
    views = _n(s.get("views")) if s.get("views") is not None else "not shown"
    lines.append(f"replies {_n(s.get('replies'))} · reposts {_n(s.get('reposts'))} · quotes {_n(s.get('quotes'))} · "
                 f"likes {_n(s.get('likes'))} · views {views}")
    return lines


def _fx_reply_line(r):
    a = r.get("author") or {}
    return f"- @{a.get('screen_name', '')} ({_n(r.get('likes'))} likes, {_fx_date(r)}): {_line(r.get('text'))}"


def x_conversation_text(data):
    """(text, title, author, date) of an fxtwitter v2 /2/conversation answer:
    the thread the post belongs to, first post first, then the replies."""
    st = data.get("status")
    if not isinstance(st, dict) or st.get("type") == "tombstone":
        # a status that is a string or a list raised AttributeError (review 2026-11-25)
        gone = st if isinstance(st, dict) else {}
        why = gone.get("reason") or gone.get("message") or data.get("message") or "no post in the answer"
        raise ApiError(f"the post is not available: {why}", data.get("code") or 404)
    thread = sorted((t for t in data.get("thread") or [] if isinstance(t, dict) and t.get("type") != "tombstone"),
                    key=lambda t: t.get("created_timestamp") or 0)
    lines = []
    if len(thread) > 1:
        lines.append(f"a thread of {len(thread)} posts, the first first:")
        for t in thread:
            # the post asked for is printed from `status`, the fullest copy
            focal = t.get("id") == st.get("id")
            lines += ["", "▶ the post asked for:" if focal else "---"] + _fx_status_lines(st if focal else t)
    else:
        lines += _fx_status_lines(st)
    replies = [r for r in data.get("replies") or [] if isinstance(r, dict) and r.get("type") != "tombstone"]
    if replies:
        lines += ["", f"replies ({min(len(replies), REPLIES_MAX)} shown of {_n(st.get('replies'))}, most liked first):"]
        lines += [_fx_reply_line(r) for r in replies[:REPLIES_MAX]]
    a = st.get("author") or {}
    return "\n".join(lines), f"{a.get('name', '')} on x", a.get("screen_name", ""), _fx_date(st)


async def x_fxtwitter(rt, url, lang):
    """a post, the thread it belongs to and its top replies through
    fxtwitter's v2 api (/2/conversation; github.com/FxEmbed/FxEmbed)."""
    _, status = _x_status(urlsplit(url))
    api = f"{FXTWITTER}/2/conversation/{status}"
    text, title, author, date = x_conversation_text(await _json(rt, api))
    return api_page(url, api, text, ["read through the fxtwitter api (v2 conversation): the post, its thread and "
                                     "its most liked replies"],
                    title=title, author=author, date=date, sitename="x")


def _tweet_text(t):
    author = t.get("author") or {}
    lines = [
        f"{author.get('name', '')} (@{author.get('screen_name', '')}) · {t.get('created_at', '')}",
        t.get("text", ""),
    ]
    for m in ((t.get("media") or {}).get("all") or []):
        if m.get("altText"):
            lines.append(f"[{m.get('type', 'media')}: {m['altText']}]")
    if t.get("quote"):
        q = t["quote"]
        lines.append(f"quoting @{(q.get('author') or {}).get('screen_name', '')}: {q.get('text', '')}")
    if t.get("community_note"):
        lines.append(f"community note: {(t['community_note'] or {}).get('text', '')}")
    lines.append(f"replies {t.get('replies', '?')} · reposts {t.get('retweets', '?')} · likes {t.get('likes', '?')} · views {t.get('views', '?')}")
    if t.get("replying_to"):
        lines.insert(1, f"replying to @{t['replying_to']}")
    return "\n".join(lines)


async def x_fxtwitter_status(rt, url, lang):
    user, status = _x_status(urlsplit(url)) or ("", "")
    # the screen name is optional to fxtwitter; x.com/i/status/<id> has none
    api = f"{FXTWITTER}/{user}/status/{status}" if user else f"{FXTWITTER}/status/{status}"
    data = await _json(rt, api)
    tweet = data.get("tweet")
    if not tweet:
        raise ApiError(data.get("message") or "no tweet in the answer", data.get("code"))
    author = tweet.get("author") or {}
    return api_page(url, api, _tweet_text(tweet),
                    ["read through the fxtwitter api (v1); the post only, replies are not included"],
                    title=f"{author.get('name', '')} on x", author=author.get("screen_name", ""),
                    date=_iso(tweet.get("created_timestamp")), sitename="x")


def x_syndication_text(data):
    """(text, title, author, date) of a syndication tweet-result answer."""
    if data.get("__typename") == "TweetTombstone" or not data.get("text"):
        tomb = ((data.get("tombstone") or {}).get("text") or {}).get("text")
        raise ApiError(f"the post is not available{': ' + tomb if tomb else ' (deleted, private or age-restricted)'}", 404)
    user = data.get("user") or {}
    text = data["text"]
    shown = data.get("display_text_range")
    if isinstance(shown, list) and len(shown) == 2:
        text = text[shown[0]:shown[1]]
    lines = [f"{user.get('name', '')} (@{user.get('screen_name', '')}) · {data.get('created_at', '')}"]
    if data.get("in_reply_to_screen_name"):
        lines.append(f"replying to @{data['in_reply_to_screen_name']}")
    lines.append(((data.get("note_tweet") or {}).get("text")) or text)
    for m in data.get("mediaDetails") or []:
        if m.get("ext_alt_text"):
            lines.append(f"[{m.get('type', 'media')}: {_line(m['ext_alt_text'])}]")
    card = ((data.get("card") or {}).get("binding_values") or {})
    if (card.get("title") or {}).get("string_value"):
        lines.append(f"link: {card['title']['string_value']}")
    q = data.get("quoted_tweet")
    if isinstance(q, dict) and q.get("text"):
        lines.append(f"quoting @{(q.get('user') or {}).get('screen_name', '')}: {q['text']}")
    lines.append(f"replies {_n(data.get('conversation_count'))} · likes {_n(data.get('favorite_count'))}")
    return "\n".join(lines), f"{user.get('name', '')} on x", user.get("screen_name", ""), (data.get("created_at") or "")[:10]


async def x_syndication(rt, url, lang):
    """a post through twitter's own syndication api, the one its embeds use."""
    _, status = _x_status(urlsplit(url))
    api = "https://cdn.syndication.twimg.com/tweet-result"
    data = await _json(rt, api, {"id": status, "token": syndication_token(status), "lang": "en"})
    text, title, author, date = x_syndication_text(data)
    return api_page(url, f"{api}?id={status}", text,
                    ["read through twitter's syndication api (the one its embeds use): the post and its counts, no replies"],
                    title=title, author=author, date=date, sitename="x")


async def x_vxtwitter(rt, url, lang):
    """a post through the vxtwitter api (api.vxtwitter.com)."""
    user, status = _x_status(urlsplit(url))
    api = f"https://api.vxtwitter.com/{user or 'i'}/status/{status}"
    data = await _json(rt, api)
    if not data.get("text") and not data.get("tweetID"):
        raise ApiError(data.get("error") or "no post in the answer", 404)
    lines = [f"{data.get('user_name', '')} (@{data.get('user_screen_name', '')}) · {data.get('date', '')}", data.get("text", "")]
    if isinstance(data.get("qrt"), dict):
        lines.append(f"quoting @{data['qrt'].get('user_screen_name', '')}: {data['qrt'].get('text', '')}")
    lines.append(f"replies {_n(data.get('replies'))} · reposts {_n(data.get('retweets'))} · likes {_n(data.get('likes'))}")
    return api_page(url, api, "\n".join(lines), ["read through the vxtwitter api: the post only"],
                    title=f"{data.get('user_name', '')} on x", author=data.get("user_screen_name", ""), sitename="x")


def _x_profile_lines(u):
    return [f"{u.get('name', '')} (@{u.get('screen_name', '')})" + (" · protected" if u.get("protected") else ""),
            u.get("description", ""),
            " · ".join(f for f in (u.get("location") or "", ((u.get("website") or {}).get("display_url") or "")
                                   if isinstance(u.get("website"), dict) else "") if f),
            f"followers {_n(u.get('followers'))} · following {_n(u.get('following'))} · posts "
            f"{_n(u.get('statuses', u.get('tweets')))} · likes {_n(u.get('likes'))} · joined {u.get('joined', '?')}"]


def _x_timeline_line(s, user=None):
    """one post of a timeline as a line; on `user`'s timeline another
    author's post is a repost, in a search (no user) the author is named."""
    a = s.get("author") or {}
    if user is None:
        who = f"@{a.get('screen_name', '')}: "
    else:
        who = "" if (a.get("screen_name") or "").lower() == user.lower() else f"repost of @{a.get('screen_name', '')}: "
    return (f"- {_fx_date(s)} {who}{_line(s.get('text'))} ({_n(s.get('likes'))} likes, {_n(s.get('replies'))} replies) "
            f"{s.get('url', '')}")


async def x_fxtwitter_profile(rt, url, lang):
    """a profile and its latest posts through fxtwitter's api: /2/profile,
    or v1's /{user} when v2 says 404 (it did for jack and elonmusk,
    2026-11-24), then /2/profile/{user}/statuses."""
    user = _x_profile(urlsplit(url))
    try:
        u = (await _json(rt, f"{FXTWITTER}/2/profile/{user}")).get("user")
    except ApiError as e:
        if e.status != 404:
            raise
        u = None
    if not u:
        data = await _json(rt, f"{FXTWITTER}/{user}", spaced=False)
        u = data.get("user")
        if not u:
            raise ApiError(data.get("message") or "no user in the answer", data.get("code") or 404)
    lines, notes, partial = [line for line in _x_profile_lines(u) if line], [], False
    try:
        tl = await _json(rt, f"{FXTWITTER}/2/profile/{user}/statuses", {"count": 20}, spaced=False)
        posts = [s for s in tl.get("results") or [] if isinstance(s, dict) and s.get("type") == "status"]
        lines += ["", f"latest posts ({len(posts)}):"] + [_x_timeline_line(s, user) for s in posts]
    except (ApiError, RequestException) as e:
        notes.append(f"the latest posts could not be read ({e if isinstance(e, ApiError) else net.describe(e)})")
        partial = True
    return api_page(url, f"{FXTWITTER}/2/profile/{user}", "\n".join(lines),
                    ["read through the fxtwitter api: the profile and its latest posts", *notes], partial=partial,
                    title=f"{u.get('name', '')} on x", author=u.get("screen_name", ""), sitename="x")


async def x_fxtwitter_search(rt, url, lang):
    """posts matching an x search or hashtag through fxtwitter's /2/search
    (503, "unavailable due to current API limitations", on 2026-11-24)."""
    parts = urlsplit(url)
    q = _x_search(parts)
    feed = "latest" if parse_qs(parts.query).get("f", [""])[0] == "live" else "top"
    api = f"{FXTWITTER}/2/search"
    data = await _json(rt, api, {"q": q, "feed": feed, "count": 30})
    posts = [s for s in data.get("results") or [] if isinstance(s, dict) and s.get("type") == "status"]
    if not posts:
        raise ApiError(f"no posts for {q!r}", 404)
    lines = [f"x search: {q} ({feed})", ""] + [_x_timeline_line(s) for s in posts]
    return api_page(url, f"{api}?q={quote(q)}", "\n".join(lines), ["read through the fxtwitter search api"],
                    title=f"{q} on x", sitename="x")


def _nitter_path(parts):
    """a nitter path for an x url: a search or hashtag as nitter's search,
    anything else as it is, with only the query keys nitter reads."""
    q = _x_search(parts)
    if q is not None:
        return "/search?" + urlencode({"f": "tweets", "q": q})
    return _path_with("q", "f")(parts)


async def x_syndication_profile(rt, url, lang):
    """a profile's latest posts through twitter's syndication timeline (the
    profile embed); it answered 429 to the first request on 2026-11-24."""
    user = _x_profile(urlsplit(url))
    api = f"https://syndication.twitter.com/srv/timeline-profile/screen-name/{user}"
    status, final, html = await _html(rt, api, "en")
    if status != 200:
        raise ApiError(f"http {status}" + ("; the timeline embed is rate limited for this address" if status == 429 else ""),
                       status)
    data = _js_value(html, 'id="__NEXT_DATA__"')
    data = data if isinstance(data, dict) else {}
    entries = (((data.get("props") or {}).get("pageProps") or {}).get("timeline") or {}).get("entries") or []
    # {"content": null} raised AttributeError (review 2026-11-25)
    tweets = [(e.get("content") or {}).get("tweet") for e in entries if isinstance(e, dict)]
    tweets = [t for t in tweets if isinstance(t, dict)]
    if not tweets:
        raise ApiError("the timeline embed lists no posts")
    lines = [f"@{user}: latest posts ({len(tweets)})", ""]
    for t in tweets:
        lines.append(f"- {(t.get('created_at') or '')[:16]} @{(t.get('user') or {}).get('screen_name', '')}: "
                     f"{_line(t.get('full_text') or t.get('text'))} ({_n(t.get('favorite_count'))} likes)")
    return api_page(url, api, "\n".join(lines), ["read through twitter's syndication timeline (the profile embed)"],
                    title=f"@{user} on x", author=user, sitename="x")


# -- youtube ------------------------------------------------------------------

def youtube_video(parts):
    host = parts.hostname or ""
    if host.endswith("youtu.be"):
        video = parts.path.strip("/").split("/")[0]
    elif parts.path.startswith(("/shorts/", "/live/", "/embed/")):
        video = parts.path.split("/")[2]
    else:
        video = parse_qs(parts.query).get("v", [""])[0]
    return video if re.fullmatch(r"[A-Za-z0-9_-]{11}", video or "") else None


def _invidious_path(parts):
    video = youtube_video(parts)
    return f"/watch?v={video}" if video else _path_with("list", "search_query")(parts)


def _pick_track(tracks, lang):
    """a manual track in `lang`, else the auto-generated one in `lang`, else
    the spoken language (the one youtube transcribed): its manual track when
    there is one, the auto-generated one otherwise; else the first."""
    def find(pred):
        return next((t for t in tracks if pred(t)), None)

    def base(t):
        return (t.get("languageCode") or "").split("-")[0]

    found = find(lambda t: base(t) == lang and t.get("kind") != "asr") or find(lambda t: base(t) == lang)
    if found:
        return found
    spoken = find(lambda t: t.get("kind") == "asr")
    if spoken:
        return find(lambda t: base(t) == base(spoken) and t.get("kind") != "asr") or spoken
    return tracks[0]


def _transcript(xml):
    """timed text xml to paragraphs of about TRANSCRIPT_PARAGRAPH_S seconds.
    ValueError when the answer is not timed text."""
    try:
        root = ElementTree.fromstring(xml)
    except ElementTree.ParseError as e:
        raise ValueError(f"not timed text: {e}") from e
    paragraphs, current, opened = [], [], None
    nodes = list(root.iter("text"))
    if not nodes and len(root):
        # the format asked for (fmt dropped) changed: srv3's <p> nodes read as an empty transcript
        raise ValueError(f"timed text without <text> nodes (it holds <{root[0].tag}>): youtube's format changed")
    for node in nodes:
        try:
            start = float(node.get("start") or 0)
        except ValueError:
            start = math.nan
        if not math.isfinite(start):
            # a start of "inf" raised OverflowError in the [m:ss] stamp
            # (review 2026-11-25): such a line stays in the paragraph before it
            start = opened or 0.0
        if opened is None:
            opened = start
        elif start - opened >= TRANSCRIPT_PARAGRAPH_S:
            paragraphs.append((opened, current))
            current, opened = [], start
        # the xml parser removed one layer of escaping; the text was escaped
        # before it went into the xml
        current.append(" ".join(htmllib.unescape(node.text or "").split()))
    if current:
        paragraphs.append((opened, current))
    return "\n".join(f"[{int(t) // 60}:{int(t) % 60:02d}] {' '.join(words)}" for t, words in paragraphs)


def _without_fmt(url):
    """a caption track's url without its fmt parameter, so the answer is the
    plain timed text _transcript reads. replace("&fmt=srv3", "") missed fmt
    as the first parameter and any other value (review 2026-11-25)."""
    parts = urlsplit(url)
    query = urlencode([(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k != "fmt"])
    return parts._replace(query=query).geturl()


async def _timed_text(rt, url, lang):
    """(transcript, reason it is missing, whether that failure may pass) of
    a caption track url. the url comes from the api's answer, so it is
    vetted like a route's own (_request)."""
    try:
        resp = await _request(rt, "GET", url, lang=lang, spaced=False, bucket="fetch:www.youtube.com")
        if resp.status_code != 200:
            raise _api_error(resp)
        body, reason, passing = resp.text, "" if resp.text else "http 200, 0 bytes", False
    except (RequestException, ApiError) as e:
        body, reason, passing = "", net.describe(e) if isinstance(e, RequestException) else str(e), _may_pass(e)
    try:
        return (_transcript(body) if body else ""), reason, passing
    except ValueError as e:
        return "", str(e), False


async def youtube_player(rt, url, lang):
    video = youtube_video(urlsplit(url))
    api = "https://www.youtube.com/youtubei/v1/player"
    data = await _json(rt, api, method="POST", json_body={"context": {"client": YOUTUBE_CLIENT}, "videoId": video})
    status = data.get("playabilityStatus") or {}
    details = data.get("videoDetails") or {}
    if status.get("status") != "OK" and not details:
        # a removed video (ERROR) is a 404, so that fetch sends it to the
        # archives only (every_gone); a private one asks for a login
        # (2026-10-31 copy, here since 2026-11-24)
        raise ApiError(f"{status.get('status', 'no playability status')}: {status.get('reason', '')}".rstrip(": "),
                       {"ERROR": 404, "LOGIN_REQUIRED": 401}.get(status.get("status")))
    length = _int(details.get("lengthSeconds")) or 0
    head = [
        details.get("title", ""),
        f"{details.get('author', '')} · {_n(details.get('viewCount'))} views · {length // 60}:{length % 60:02d}",
        "",
        details.get("shortDescription", ""),
    ]
    notes, partial = [], False
    tracks = (data.get("captions") or {}).get("playerCaptionsTracklistRenderer", {}).get("captionTracks") or []
    if tracks:
        track = _pick_track(tracks, lang)
        name = f"{track.get('languageCode')}{' auto-generated' if track.get('kind') == 'asr' else ''}"
        # youtube's own translation of a track (&tlang=) answered with
        # google's 429 "sorry" page while the track itself read (2026-11-24),
        # so it is not asked for: a refusal there costs the address standing
        # with google. a transcript in another language is a track in it
        transcript, reason, passing = await _timed_text(rt, _without_fmt(track["baseUrl"]), lang)
        if transcript:
            head += ["", f"transcript ({name}):", transcript]
            if (track.get("languageCode") or "").split("-")[0] != lang:
                notes.append(f"no transcript in {lang}; this is the {name} one")
        else:
            notes.append(f"the {name} transcript could not be read ({reason or 'no text in it'})")
            # a failed request may pass; an empty track, a refusal or a 404 will not
            partial = passing
        others = sorted({f"{t.get('languageCode')}{'-auto' if t.get('kind') == 'asr' else ''}" for t in tracks}
                        - {f"{track.get('languageCode')}{'-auto' if track.get('kind') == 'asr' else ''}"})
        if others:
            notes.append(f"other transcripts: {', '.join(others)} (fetch again with that lang)")
    else:
        notes.append("the video has no transcript")
    return api_page(url, f"{api} (android client)", "\n".join(head).strip(), ["read through youtube's player api", *notes],
                    partial=partial,
                    title=details.get("title", ""), author=details.get("author", ""), sitename="youtube")


def _yt_text(o):
    """the text of a youtube data text field (simpleText, runs or content)."""
    if isinstance(o, str):
        return o
    if not isinstance(o, dict):
        return ""
    if "simpleText" in o:
        return o["simpleText"]
    if "runs" in o:
        return "".join(r.get("text", "") for r in o["runs"] if isinstance(r, dict))
    return o.get("content") if isinstance(o.get("content"), str) else ""


_YT_ITEMS = ("lockupViewModel", "videoRenderer", "gridVideoRenderer", "playlistVideoRenderer", "shortsLockupViewModel",
             "reelItemRenderer", "channelRenderer")


def _yt_entry(d):
    """(url, title, facts) of one entry of a youtube list, or None."""
    if "lockupViewModel" in d:
        v = d["lockupViewModel"]
        meta = (v.get("metadata") or {}).get("lockupMetadataViewModel") or {}
        rows = ((meta.get("metadata") or {}).get("contentMetadataViewModel") or {}).get("metadataRows") or []
        facts = [_yt_text(p.get("text")) for r in rows for p in (r.get("metadataParts") or []) if isinstance(p, dict)]
        badges = _find(v.get("contentImage") or {}, lambda x: "thumbnailBadgeViewModel" in x, limit=1)
        if badges:
            facts.insert(0, badges[0]["thumbnailBadgeViewModel"].get("text") or "")
        cid = v.get("contentId") or ""
        kind = v.get("contentType") or ""
        url = f"https://www.youtube.com/playlist?list={cid}" if "PLAYLIST" in kind else f"https://www.youtube.com/watch?v={cid}"
        return url, _yt_text(meta.get("title")), facts
    if "shortsLockupViewModel" in d:
        v = d["shortsLockupViewModel"]
        vid = (((v.get("onTap") or {}).get("innertubeCommand") or {}).get("reelWatchEndpoint") or {}).get("videoId")
        over = v.get("overlayMetadata") or {}
        return (f"https://www.youtube.com/shorts/{vid}" if vid else ""), _yt_text(over.get("primaryText")), \
            [_yt_text(over.get("secondaryText"))]
    if "channelRenderer" in d:
        v = d["channelRenderer"]
        return (f"https://www.youtube.com/channel/{v.get('channelId')}", _yt_text(v.get("title")),
                [_yt_text(v.get("videoCountText")), _yt_text(v.get("subscriberCountText"))])
    key = next(k for k in _YT_ITEMS if k in d)
    v = d[key]
    vid = v.get("videoId") or ""
    facts = [_yt_text(v.get(k)) for k in ("lengthText", "viewCountText", "publishedTimeText", "ownerText", "shortBylineText")]
    title = _yt_text(v.get("title")) or _yt_text(v.get("headline"))
    return (f"https://www.youtube.com/watch?v={vid}" if vid else ""), title, facts


def youtube_listing(html):
    """(title, text) of a youtube channel, playlist or results page from the
    data it carries (ytInitialData), None when it carries none (a consent
    page, a changed page)."""
    data = _js_value(html, "var ytInitialData") or _js_value(html, 'window["ytInitialData"]')
    if not isinstance(data, dict):
        return None
    meta = data.get("metadata") or {}
    channel = meta.get("channelMetadataRenderer") or {}
    playlist = meta.get("playlistMetadataRenderer") or {}
    title = channel.get("title") or playlist.get("title") or head_meta(html).get("title") or "youtube"
    lines = [title]
    rows = _find(data.get("header") or {}, lambda d: "metadataRows" in d, limit=3)
    facts = [_yt_text(p.get("text")) for r in rows for row in r["metadataRows"] for p in (row.get("metadataParts") or [])
             if isinstance(p, dict)]
    if facts:
        lines.append(" · ".join(f for f in facts if f))
    description = channel.get("description") or playlist.get("description") or ""
    if description:
        lines += ["", description.strip()]
    entries, seen = [], set()
    for d in _find(data.get("contents") or {}, lambda d: any(k in d for k in _YT_ITEMS), limit=400):
        url, name, facts = _yt_entry(d)
        if url and url not in seen and name:
            seen.add(url)
            # owner and byline name the same channel on a results page
            entries.append(f"- {name} ({' · '.join(dict.fromkeys(f for f in facts if f))}) {url}")
    if not entries and len(lines) < 2:
        return None
    lines += ["", f"videos ({min(len(entries), LIST_MAX)} of those the page shows):" if entries else "no videos on the page"]
    lines += entries[:LIST_MAX]
    return title, "\n".join(lines)


_YT_CHANNEL = re.compile(r"^/(?:@[^/]+|channel/UC[\w-]{22}|c/[^/]+|user/[^/]+)/?$")


async def youtube_page(rt, url, lang):
    """a youtube channel, playlist or results page from the data the page
    carries for its scripts: the channel or playlist and its videos. a
    channel's front page is read as its videos tab."""
    parts = urlsplit(url)
    path = parts.path.rstrip("/") + "/videos" if _YT_CHANNEL.match(parts.path) else parts.path
    target = "https://www.youtube.com" + path + (f"?{parts.query}" if parts.query else "")
    status, final, html = await _html(rt, target, lang)
    if status != 200:
        raise ApiError(f"http {status}", status)
    if "consent." in (urlsplit(final).hostname or ""):
        raise ApiError("youtube asked for cookie consent first (consent.youtube.com)", 403)
    found = await asyncio.to_thread(youtube_listing, html)
    if found is None:
        raise ApiError("the page carries no channel, playlist or video data")
    title, text = found
    query = parse_qs(parts.query).get("search_query", [""])[0]
    if parts.path.rstrip("/") == "/results" and query:
        # a results page names no channel or playlist; its query is its title
        title = f"youtube search: {query}"
        text = text.replace("youtube\n", f"{title}\n", 1) if text.startswith("youtube\n") else text
    return data_page(url, final, text, ["read from the data youtube's page carries for its scripts (ytInitialData)",
                                        "a video's title, description and transcript: fetch its url"],
                     title=title, sitename="youtube")


# -- instagram, threads -----------------------------------------------------------

INSTAGRAM = "https://www.instagram.com"

_INSTAGRAM_POST = re.compile(r"^/(?:[A-Za-z0-9_.]+/)?(p|reels?|tv)/([A-Za-z0-9_-]{5,})")
_INSTAGRAM_PROFILE = re.compile(r"^/([A-Za-z0-9_.]{1,30})/?$")
_INSTAGRAM_RESERVED = {"explore", "accounts", "about", "developer", "legal", "direct", "stories", "reels", "reel", "p",
                       "tv", "web", "api", "graphql", "challenge", "emails", "session", "privacy", "terms", "lite",
                       "directory", "topics", "locations", "tags", "ar", "press", "jobs", "blog"}


def _instagram_profile(parts):
    m = _INSTAGRAM_PROFILE.match(parts.path)
    return m.group(1) if m and m.group(1).lower() not in _INSTAGRAM_RESERVED else None


def _instagram_kind(kind):
    return "reel" if kind.startswith("reel") else kind


def _instagram_embed(parts):
    m = _INSTAGRAM_POST.match(parts.path)
    if m is None:
        raise ApiError("not an instagram post url")
    return f"{INSTAGRAM}/{_instagram_kind(m.group(1))}/{m.group(2)}/embed/captioned/"


def _caption(media):
    cap = media.get("caption")
    if isinstance(cap, dict):
        return cap.get("text") or ""
    return cap if isinstance(cap, str) else ""


def meta_post(html, code):
    """(title, text, author, date) of a post on an instagram or threads post
    page, from the relay data the page carries; None when it carries none."""
    media = None
    for blob in json_scripts(html):
        found = _find(blob, lambda d: d.get("code") == code and "taken_at" in d and d.get("taken_at"), limit=1)
        if found:
            media = found[0]
            break
    if media is None:
        return None
    user = media.get("user") or media.get("owner") or {}
    facts = [f"@{user.get('username', '')}" + (f" ({user['full_name']})" if user.get("full_name") else ""),
             _iso(media.get("taken_at")), f"{_n(media.get('like_count'))} likes",
             f"{_n(media.get('comment_count'))} comments" if media.get("comment_count") is not None else "",
             f"{_n(media.get('play_count') or media.get('view_count'))} plays" if (media.get("play_count") or media.get("view_count")) else "",
             (media.get("location") or {}).get("name") or ""]
    lines = [" · ".join(f for f in facts if f), "", _caption(media)]
    for item in [media, *(media.get("carousel_media") or [])]:
        alt = item.get("accessibility_caption") if isinstance(item, dict) else None
        if alt:
            lines.append(f"[image: {_line(alt)}]")
    # {"user": null} raised AttributeError (review 2026-11-25)
    tags = [(t.get("user") or {}).get("username") for t in ((media.get("usertags") or {}).get("in") or []) if isinstance(t, dict)]
    if any(tags):
        lines.append("tagged: " + ", ".join(f"@{t}" for t in tags if t))
    comments = []
    for blob in json_scripts(html):
        comments += _find(blob, lambda d: isinstance(d.get("text"), str) and "created_at" in d and isinstance(d.get("user"), dict)
                          and ("comment_like_count" in d or "child_comment_count" in d), limit=200)
    seen, shown = set(), []
    for c in comments:
        key = (c["user"].get("username"), c["text"])
        if key not in seen:
            seen.add(key)
            shown.append(f"- @{c['user'].get('username', '')} ({_iso(c.get('created_at'))}): {_line(c['text'])}")
    if shown:
        lines += ["", f"comments ({len(shown)} the page carries of {_n(media.get('comment_count'))}):"] + shown[:REPLIES_MAX]
    name = user.get("full_name") or user.get("username") or ""
    return f"{name} on instagram", "\n".join(lines).strip(), user.get("username", ""), _iso(media.get("taken_at"))


def instagram_profile(html, username):
    """(title, text) of an instagram profile page from the relay data it
    carries: the profile's facts and the latest posts; None when the page
    carries no data for it."""
    want = username.lower()
    user = {}
    posts, seen = [], set()
    for blob in json_scripts(html):
        for d in _find(blob, lambda d: str(d.get("username", "")).lower() == want
                       and ("biography" in d or "follower_count" in d or "edge_followed_by" in d)):
            user.update({k: v for k, v in d.items() if v not in (None, "", [], {})})
        for d in _find(blob, lambda d: isinstance(d.get("code"), str) and "caption" in d
                       and str((d.get("user") or d.get("owner") or {}).get("username", "")).lower() == want):
            if d["code"] not in seen:
                seen.add(d["code"])
                posts.append(d)
    described = _meta(html, "og:description", "description")
    if not user and not posts:
        return None
    lines = [f"{user.get('full_name', '')} (@{user.get('username', username)})"
             + (" · verified" if user.get("is_verified") else "") + (" · private" if user.get("is_private") else "")]
    if user.get("follower_count") is not None:
        lines.append(f"followers {_n(user.get('follower_count'))} · following {_n(user.get('following_count'))}"
                     + (f" · posts {_n(user.get('media_count'))}" if user.get("media_count") else ""))
    elif described:
        lines.append(described)
    if user.get("biography"):
        lines += ["", user["biography"]]
    for link in user.get("bio_links") or []:
        if isinstance(link, dict) and link.get("url"):
            lines.append(f"link: {link.get('title') or ''} {link['url']}".replace("  ", " "))
    if posts:
        lines += ["", f"latest posts ({len(posts)}):"]
        for p in posts[:LIST_MAX]:
            kind = "reel" if p.get("product_type") == "clips" else "p"
            when = _iso(p.get("taken_at")) or (re.search(r" on ([A-Z][a-z]+ \d{1,2}, \d{4})", p.get("accessibility_caption") or "")
                                               or [None, ""])[1]
            lines.append(f"- {when} {INSTAGRAM}/{kind}/{p['code']}/ {_line(_caption(p))[:400]}".replace("  ", " "))
    return f"{user.get('full_name') or username} (@{username}) on instagram", "\n".join(lines)


async def instagram_page(rt, url, lang):
    """a post, reel or profile from the data instagram's own page carries for
    logged-out visitors. a session without instagram's cookies loads the
    home page first, as a browser arriving there would."""
    parts = urlsplit(url)
    post = _INSTAGRAM_POST.match(parts.path)
    user = None if post else _instagram_profile(parts)
    target = f"{INSTAGRAM}/{_instagram_kind(post.group(1))}/{post.group(2)}/" if post else f"{INSTAGRAM}/{user}/"
    warmed = await _warm(rt, INSTAGRAM + "/", "csrftoken", "instagram.com", lang)
    status, final, html = await _html(rt, target, lang, referer=INSTAGRAM + "/" if warmed else None)
    if status == 404:
        raise ApiError("http 404: no such post or account", 404)
    if status != 200:
        raise ApiError(f"http {status}", status)
    if "/accounts/login" in urlsplit(final).path or "/challenge" in urlsplit(final).path:
        raise ApiError(f"instagram sent the read to {urlsplit(final).path} (a login wall for this client)", 401)
    if post:
        found = await asyncio.to_thread(meta_post, html, post.group(2))
        if found is None:
            raise ApiError("the post page carries no post data (a login wall, or the page changed)")
        title, text, author, date = found
        return data_page(url, final, text, ["read from the data instagram's post page carries for logged-out visitors"],
                         title=title, author=author, date=date, sitename="instagram")
    found = await asyncio.to_thread(instagram_profile, html, user)
    if found is None:
        raise ApiError("the profile page carries no profile data (a login wall, or the page changed)")
    title, text = found
    return data_page(url, final, text, ["read from the data instagram's profile page carries: its facts and the "
                                        "latest posts; fetch a post's url for its caption and comments"],
                     title=title, author=user, sitename="instagram")


_THREADS_POST = re.compile(r"^/@[^/]+/post/([A-Za-z0-9_-]+)")
_THREADS_SHORT = re.compile(r"^/t/([A-Za-z0-9_-]+)")
_THREADS_PROFILE = re.compile(r"^/@([A-Za-z0-9_.]+)/?$")


def _threads_embed(parts):
    m = _THREADS_POST.match(parts.path) or _THREADS_SHORT.match(parts.path)
    if m is None:
        raise ApiError("not a threads post url")
    return f"https://www.threads.com{m.group(0).rstrip('/')}/embed"


def threads_profile(html, username):
    """(title, text) of a threads profile page: the line under its name
    (followers, threads) and the latest posts the page's data carries."""
    want = username.lower()
    posts, seen = [], set()
    for blob in json_scripts(html):
        for d in _find(blob, lambda d: isinstance(d.get("code"), str) and "caption" in d and d.get("taken_at")):
            if d["code"] not in seen:
                seen.add(d["code"])
                posts.append(d)
    described = _meta(html, "og:description", "description")
    if not posts and not described:
        return None
    lines = [_meta(html, "og:title") or f"@{username} on threads", described]
    if posts:
        lines += ["", f"latest posts ({len(posts)}):"]
    for p in posts[:LIST_MAX]:
        who = str((p.get("user") or {}).get("username", ""))
        replies = (p.get("text_post_app_info") or {}).get("direct_reply_count")
        lines.append(f"- {_iso(p.get('taken_at'))} " + ("" if who.lower() == want else f"@{who}: ")
                     + f"{_line(_caption(p))[:400]} ({_n(p.get('like_count'))} likes, {_n(replies)} replies) "
                     f"https://www.threads.com/@{who}/post/{p['code']}")
    return f"@{username} on threads", "\n".join(line for line in lines if line is not None)


async def threads_page(rt, url, lang):
    """a threads profile from its page's data: the line under its name and
    its latest posts."""
    user = _THREADS_PROFILE.match(urlsplit(url).path).group(1)
    target = f"https://www.threads.com/@{user}"
    status, final, html = await _html(rt, target, lang)
    if status != 200:
        raise ApiError(f"http {status}", status)
    found = await asyncio.to_thread(threads_profile, html, user)
    if found is None:
        raise ApiError("the profile page carries no profile data")
    title, text = found
    return data_page(url, final, text, ["read from the data threads' profile page carries; a post: fetch its url"],
                     title=title, author=user, sitename="threads")


# -- tiktok -------------------------------------------------------------------------

_TIKTOK_VIDEO = re.compile(r"^/@([^/]+)/(?:video|photo)/(\d+)")
_TIKTOK_PROFILE = re.compile(r"^/@([^/]+)/?$")


def _tiktok_video(parts):
    return _TIKTOK_VIDEO.match(parts.path) is not None


def tiktok_scope(html):
    """the __DEFAULT_SCOPE__ of a tiktok page's own data, {} when it has none."""
    m = re.search(r'<script[^>]*id="__UNIVERSAL_DATA_FOR_REHYDRATION__"[^>]*>(.*?)</script>', html, re.S)
    try:
        data = json.loads(m.group(1)) if m else {}
    except (ValueError, RecursionError):
        return {}
    # a json list there raised AttributeError (review 2026-11-25)
    scope = data.get("__DEFAULT_SCOPE__") if isinstance(data, dict) else None
    return scope if isinstance(scope, dict) else {}


def tiktok_text(scope):
    """(title, text, author, date) of a tiktok video or profile page's data;
    ApiError when the page says the video or account is gone."""
    if "webapp.video-detail" in scope:
        detail = scope["webapp.video-detail"] or {}
        if detail.get("statusCode") not in (0, None):
            raise ApiError(f"tiktok: {detail.get('statusMsg') or 'status ' + str(detail.get('statusCode'))}", 404)
        it = (detail.get("itemInfo") or {}).get("itemStruct") or {}
        a, st, music = it.get("author") or {}, it.get("statsV2") or it.get("stats") or {}, it.get("music") or {}
        lines = [f"{a.get('nickname', '')} (@{a.get('uniqueId', '')}) · {_iso(it.get('createTime'))} · "
                 f"{_n(st.get('playCount'))} plays · {_n(st.get('diggCount'))} likes · {_n(st.get('commentCount'))} comments · "
                 f"{_n(st.get('shareCount'))} shares · {_n(st.get('collectCount'))} saves",
                 "", it.get("desc") or "(no caption)"]
        if music.get("title"):
            lines.append(f"sound: {music['title']}" + (f" by {music['authorName']}" if music.get("authorName") else ""))
        if (it.get("video") or {}).get("duration"):
            lines.append(f"length: {it['video']['duration']} s")
        if it.get("locationCreated"):
            lines.append(f"posted from: {it['locationCreated']}")
        if it.get("suggestedWords"):
            lines.append("tiktok's related searches: " + ", ".join(it["suggestedWords"][:8]))
        return f"{a.get('nickname') or a.get('uniqueId', '')} on tiktok", "\n".join(lines), a.get("uniqueId", ""), _iso(it.get("createTime"))
    if "webapp.user-detail" in scope:
        detail = scope["webapp.user-detail"] or {}
        if detail.get("statusCode") not in (0, None):
            raise ApiError(f"tiktok: {detail.get('statusMsg') or 'status ' + str(detail.get('statusCode'))}", 404)
        info = detail.get("userInfo") or {}
        u, st = info.get("user") or {}, info.get("statsV2") or info.get("stats") or {}
        lines = [f"{u.get('nickname', '')} (@{u.get('uniqueId', '')})" + (" · verified" if u.get("verified") else ""),
                 f"followers {_n(st.get('followerCount'))} · following {_n(st.get('followingCount'))} · likes "
                 f"{_n(st.get('heartCount'))} · videos {_n(st.get('videoCount'))}", "", u.get("signature") or ""]
        if (u.get("bioLink") or {}).get("link"):
            lines.append(f"link: {u['bioLink']['link']}")
        return f"{u.get('nickname') or u.get('uniqueId', '')} on tiktok", "\n".join(lines).strip(), u.get("uniqueId", ""), ""
    raise ApiError("the page carries no video or profile data")


async def tiktok_page(rt, url, lang):
    """a tiktok video or profile from the data its page carries for its
    scripts: caption, author, counts, sound; a profile's bio and counts."""
    parts = urlsplit(url)
    target = "https://www.tiktok.com" + parts.path
    status, final, html = await _html(rt, target, lang)
    if status != 200:
        raise ApiError(f"http {status}", status)
    scope = await asyncio.to_thread(tiktok_scope, html)
    title, text, author, date = tiktok_text(scope)
    return data_page(url, final, text, ["read from the data tiktok's page carries for its scripts; comments and a "
                                        "profile's videos load by signed requests and are not included"],
                     title=title, author=author, date=date, sitename="tiktok")


async def tiktok_oembed(rt, url, lang):
    api = "https://www.tiktok.com/oembed"
    data = await _json(rt, api, {"url": url})
    if not data.get("title") and not data.get("author_name"):
        raise ApiError("no caption or author in the answer")
    text = f"{data.get('author_name', '')} ({data.get('author_url', '')})\n{data.get('title', '')}"
    return api_page(url, f"{api}?url={quote(url, safe='')}", text,
                    ["read through tiktok's oembed: the caption only (no comments, no transcript)"],
                    title=f"{data.get('author_name', '')} on tiktok", author=data.get("author_name", ""), sitename="tiktok")


# -- telegram, bluesky ----------------------------------------------------------------

_TELEGRAM_POST = re.compile(r"^/(?:s/)?([A-Za-z0-9_]{4,32})/(\d+)/?$")
_TELEGRAM_CHANNEL = re.compile(r"^/([A-Za-z0-9_]{4,32})/?$")
_TELEGRAM_RESERVED = {"share", "addstickers", "joinchat", "proxy", "socks", "login", "addtheme", "setlanguage", "iv"}


def _telegram_embed(parts):
    channel, post = _TELEGRAM_POST.match(parts.path).groups()
    return f"https://t.me/{channel}/{post}?embed=1"


def _telegram_channel(parts):
    m = _TELEGRAM_CHANNEL.match(parts.path)
    return m.group(1) if m and m.group(1).lower() not in _TELEGRAM_RESERVED else None


_BLUESKY_POST = re.compile(r"^/profile/([^/]+)/post/([a-z0-9]+)")
_BLUESKY_PROFILE = re.compile(r"^/profile/([^/]+)/?$")
BLUESKY_API = "https://public.api.bsky.app/xrpc"


# a reply that is no post: deleted, or by an account that blocks or is blocked
_BLUESKY_GONE = {"app.bsky.feed.defs#notFoundPost": "[deleted post]", "app.bsky.feed.defs#blockedPost": "[blocked post]"}


def _bluesky_lines(node, depth, out):
    if depth and not isinstance(node.get("post"), dict):
        # printed as "- @ ·  · 0 likes ...: " before (review 2026-11-25)
        out.append(f"{'  ' * depth}- {_BLUESKY_GONE.get(node.get('$type'), '[post not shown]')}")
        return
    post = node.get("post") or {}
    record = post.get("record") or {}
    author = (post.get("author") or {}).get("handle", "")
    counts = f"{post.get('likeCount', 0)} likes, {post.get('repostCount', 0)} reposts, {post.get('replyCount', 0)} replies"
    text = " ".join((record.get("text") or "").split())
    out.append(f"{'  ' * depth}- @{author} · {(record.get('createdAt') or '')[:10]} · {counts}: {text}" if depth
               else f"@{author} · {(record.get('createdAt') or '')[:10]} · {counts}\n{record.get('text', '')}\n\nreplies:")
    if depth < BLUESKY_REPLY_DEPTH:
        for reply in node.get("replies") or []:
            if isinstance(reply, dict):
                _bluesky_lines(reply, depth + 1, out)


async def bluesky_thread(rt, url, lang):
    m = _BLUESKY_POST.match(urlsplit(url).path)
    if m is None:
        raise ApiError("not a bluesky post url")
    actor, rkey = m.groups()
    api = f"{BLUESKY_API}/app.bsky.feed.getPostThread"
    data = await _json(rt, api, {"uri": f"at://{actor}/app.bsky.feed.post/{rkey}", "depth": BLUESKY_REPLY_DEPTH})
    thread = data.get("thread") or {}
    if "post" not in thread:
        raise ApiError(thread.get("$type") or "no post in the answer", 404)
    lines = []
    _bluesky_lines(thread, 0, lines)
    author = (thread["post"].get("author") or {}).get("handle", "")
    return api_page(url, api, "\n".join(lines), ["read through bluesky's public api, with replies"],
                    title=f"@{author} on bluesky", author=author,
                    date=((thread["post"].get("record") or {}).get("createdAt") or "")[:10], sitename="bluesky")


def bluesky_profile_text(profile, feed):
    """the text of a bluesky profile and its latest posts."""
    handle = profile.get("handle", "")
    lines = [f"{profile.get('displayName') or handle} (@{handle})",
             f"followers {_n(profile.get('followersCount'))} · follows {_n(profile.get('followsCount'))} · posts "
             f"{_n(profile.get('postsCount'))} · joined {(profile.get('createdAt') or '')[:10]}",
             "", profile.get("description") or ""]
    items = [f for f in feed.get("feed") or [] if isinstance(f, dict)]
    if items:
        lines += ["", f"latest posts ({len(items)}):"]
    for item in items:
        post = item.get("post") or {}
        record, author = post.get("record") or {}, (post.get("author") or {}).get("handle", "")
        # "$type": null raised AttributeError (review 2026-11-25)
        repost = "repost of @" + author + ": " if ((item.get("reason") or {}).get("$type") or "").endswith("reasonRepost") else ""
        rkey = (post.get("uri") or "").rsplit("/", 1)[-1]
        lines.append(f"- {(record.get('createdAt') or '')[:10]} {repost}{_line(record.get('text'))} "
                     f"({_n(post.get('likeCount'))} likes, {_n(post.get('replyCount'))} replies) "
                     f"https://bsky.app/profile/{author}/post/{rkey}")
    return "\n".join(lines)


async def bluesky_profile(rt, url, lang):
    """a bluesky profile and its latest posts through bluesky's public api."""
    actor = _BLUESKY_PROFILE.match(urlsplit(url).path).group(1)
    profile = await _json(rt, f"{BLUESKY_API}/app.bsky.actor.getProfile", {"actor": actor})
    notes, partial = ["read through bluesky's public api: the profile and its latest posts"], False
    try:
        feed = await _json(rt, f"{BLUESKY_API}/app.bsky.feed.getAuthorFeed",
                           {"actor": actor, "limit": 30, "filter": "posts_and_author_threads"}, spaced=False)
    except (ApiError, RequestException) as e:
        feed, partial = {}, True
        notes.append(f"the latest posts could not be read ({e if isinstance(e, ApiError) else net.describe(e)})")
    return api_page(url, f"{BLUESKY_API}/app.bsky.actor.getProfile?actor={actor}", bluesky_profile_text(profile, feed),
                    notes, partial=partial, title=f"{profile.get('displayName') or actor} on bluesky",
                    author=profile.get("handle", actor), sitename="bluesky")


# -- linkedin -----------------------------------------------------------------------

LINKEDIN = "https://www.linkedin.com"
_LINKEDIN_JOB = re.compile(r"^/jobs/view/(?:[^/]*?-)?(\d{6,})/?")
# filters of linkedin's job search that its guest api takes as they are
_LINKEDIN_SEARCH_KEYS = ("keywords", "location", "geoId", "distance", "f_TPR", "f_WT", "f_E", "f_JT", "f_C", "f_I",
                         "f_AL", "f_SB2", "sortBy", "start")


def _linkedin(url):
    host = (urlsplit(url).hostname or "").lower()
    return host == "linkedin.com" or host.endswith(".linkedin.com")


def _linkedin_job(parts):
    m = _LINKEDIN_JOB.match(parts.path)
    if m:
        return m.group(1)
    current = parse_qs(parts.query).get("currentJobId", [""])[0]
    return current if current.isdigit() else None


def _linkedin_search(parts):
    return parts.path.rstrip("/") in ("/jobs/search", "/jobs/search-results", "/jobs/collections")


def _text_of(node):
    return _line(node.text(separator=" ")) if node is not None else ""


def linkedin_job_text(html):
    """(title, text) of a job posting from linkedin's guest job api."""
    t = HTMLParser(html)
    title = _text_of(t.css_first("h2.top-card-layout__title") or t.css_first("h1.top-card-layout__title")
                     or t.css_first("h1.topcard__title"))
    if not title:
        return "", ""
    company = _text_of(t.css_first("a.topcard__org-name-link") or t.css_first("span.topcard__flavor"))
    bullets = [_text_of(n) for n in t.css("span.topcard__flavor--bullet")]
    facts = [company, bullets[0] if bullets else "", _text_of(t.css_first("span.posted-time-ago__text")),
             _text_of(t.css_first(".num-applicants__caption")), _text_of(t.css_first(".salary") or t.css_first(".compensation__salary"))]
    lines = [title, " · ".join(f for f in facts if f), ""]
    for item in t.css("li.description__job-criteria-item"):
        lines.append(f"{_text_of(item.css_first('h3'))}: {_text_of(item.css_first('span'))}")
    body = t.css_first("div.show-more-less-html__markup") or t.css_first("div.description__text")
    if body is not None:
        lines += ["", visible_text(body.html)]
    return title, "\n".join(lines).strip()


def linkedin_job_cards(html):
    """the jobs of a guest job search answer: (title, company, place, date, url)."""
    out = []
    for card in HTMLParser(html).css("div.base-search-card"):
        link = card.css_first("a.base-card__full-link") or card.css_first("a")
        when = card.css_first("time")
        url = (link.attributes.get("href") or "").split("?")[0] if link is not None else ""
        out.append((_text_of(card.css_first("h3.base-search-card__title")), _text_of(card.css_first("h4.base-search-card__subtitle")),
                    _text_of(card.css_first("span.job-search-card__location")),
                    (when.attributes.get("datetime") or _text_of(when)) if when is not None else "",
                    _text_of(card.css_first("span.job-search-card__salary-info")), url))
    return [c for c in out if c[0]]


async def linkedin_job(rt, url, lang):
    """a job posting through linkedin's guest job api, the one its public job
    pages load the posting from."""
    job = _linkedin_job(urlsplit(url))
    api = f"{LINKEDIN}/jobs-guest/jobs/api/jobPosting/{job}"
    status, final, html = await _html(rt, api, lang)
    if status != 200:
        raise ApiError(f"http {status}" + (": the posting is gone" if status in (404, 410) else ""), status)
    title, text = await asyncio.to_thread(linkedin_job_text, html)
    if not title:
        raise ApiError("the answer carries no job posting (expired or removed?)", 404)
    return api_page(url, api, text, ["read through linkedin's guest job api"], title=title, sitename="linkedin")


async def linkedin_jobs(rt, url, lang):
    """a linkedin job search through the guest job api its public search
    page pages through: 10 to 25 jobs from `start`, the url's filters kept."""
    parts = urlsplit(url)
    query = dict(parse_qsl(parts.query))
    params = {k: query[k] for k in _LINKEDIN_SEARCH_KEYS if k in query}
    params.setdefault("start", "0")
    api = f"{LINKEDIN}/jobs-guest/jobs/api/seeMoreJobPostings/search"
    status, final, html = await _html(rt, api, lang, params=params)
    if status != 200:
        raise ApiError(f"http {status}", status)
    cards = await asyncio.to_thread(linkedin_job_cards, html)
    if not cards:
        raise ApiError("no jobs for this search", 404)
    head = " ".join(f for f in (params.get("keywords", ""), f"in {params['location']}" if params.get("location") else "") if f)
    lines = [f"linkedin jobs: {head or 'search'} (from {params['start']})", ""]
    for title, company, place, date, salary, link in cards:
        facts = " · ".join(f for f in (company, place, date, salary) if f)
        lines.append(f"- {title} ({facts}) {link}")
    nxt = int(params["start"]) + len(cards) if str(params["start"]).isdigit() else None
    return api_page(url, f"{api}?{urlencode(params)}", "\n".join(lines),
                    ["read through linkedin's guest job api", f"{len(cards)} jobs; the next ones: the same url with "
                     f"start={nxt}" if nxt is not None else ""], title=f"{head or 'jobs'} on linkedin", sitename="linkedin")


# -- quora, imdb, pinterest -------------------------------------------------------------

_JS_PUSH = re.compile(r'\.push\(("(?:[^"\\]|\\.)*")\)')


def _quora_rich(blob):
    """the text of quora's rich text: a json document of sections of spans."""
    try:
        doc = json.loads(blob) if isinstance(blob, str) else blob
    except (ValueError, RecursionError):
        return blob if isinstance(blob, str) else ""
    if not isinstance(doc, dict):
        return str(doc)
    paragraphs = []
    for section in doc.get("sections") or []:
        text = "".join(s.get("text", "") for s in section.get("spans") or [] if isinstance(s, dict))
        if text.strip():
            # an indent of "x" raised, one of 10**9 would build 2 gb of spaces
            indent = min(max(_int(section.get("indent")) or 0, 0), 10)
            paragraphs.append(("> " if section.get("quoted") else "") + ("  " * indent) + text)
    return "\n".join(paragraphs)


def quora_answers(html, slug):
    """(question, answers) a quora question page pushes into its relay store:
    the answers to the question at `slug` (the page also carries answers to
    related questions; those are left out), each a dict."""
    question, answers, seen = "", [], set()
    for m in _JS_PUSH.finditer(html):
        try:
            data = json.loads(json.loads(m.group(1)))
        except (ValueError, RecursionError):
            continue  # a push of something that is not json data
        if not question:
            for q in _find(data, lambda d: d.get("__typename") == "Question" and isinstance(d.get("title"), str)
                           and str(d.get("slug") or "").lower() == slug.lower(), limit=1):
                question = _quora_rich(q["title"])
        for a in _find(data, lambda d: d.get("__typename") == "Answer" and isinstance(d.get("content"), str)):
            if a.get("aid") in seen or a.get("isDeleted"):
                continue
            # an answer's link is /<slug>/answer/<author> or /<slug>/answers/<id>
            # (the one answer to Which-programming-language-should-I-start-
            # learning-with, which the filter dropped, 2026-11-24)
            if not str(a.get("permaUrl") or "").lower().startswith((f"/{slug.lower()}/answer/", f"/{slug.lower()}/answers/")):
                continue
            seen.add(a.get("aid"))
            names = ((a.get("author") or {}).get("names") or [{}])[0] or {}
            answers.append({"author": " ".join(n for n in (names.get("givenName"), names.get("familyName")) if n) or "anonymous",
                            "upvotes": a.get("numUpvotes"), "views": a.get("numViews"),
                            "date": _iso((a.get("creationTime") or 0) / 1e6), "text": _quora_rich(a["content"]),
                            "url": f"https://www.quora.com{a.get('permaUrl')}"})
    return question, answers


async def quora_page(rt, url, lang):
    """a quora question and its answers from the data the page pushes into
    its relay store for its scripts (the visible page is a javascript shell
    that says "something went wrong")."""
    parts = urlsplit(url)
    host = parts.hostname or "www.quora.com"
    target = f"https://{host}{parts.path}"
    status, final, html = await _html(rt, target, lang, params={"share": "1"})
    if status != 200:
        raise ApiError(f"http {status}", status)
    slug = urlsplit(final).path.strip("/").split("/")[0]
    question, answers = await asyncio.to_thread(quora_answers, html, slug)
    if not answers:
        raise ApiError("the page carries no answers to this question (a question without answers, a login wall, "
                       "or the page changed)", 404)
    question = question or head_meta(html).get("title") or slug.replace("-", " ")
    lines = [question, ""]
    for a in answers:
        lines += [f"answer by {a['author']} ({_n(a['upvotes'])} upvotes, {_n(a['views'])} views, {a['date']}) {a['url']}",
                  a["text"], ""]
    moved = "" if urlsplit(final).path.rstrip("/") == parts.path.rstrip("/") else f"quora sent the url to {final.split('?')[0]}"
    return data_page(url, final, "\n".join(lines).strip(),
                     [f"read from the data quora's question page carries: {len(answers)} "
                      f"answer{'' if len(answers) == 1 else 's'}, as many as the page loads first", moved],
                     title=question, sitename="quora")


_IMDB_TITLE = re.compile(r"^/(?:[a-z]{2}/)?title/(tt\d{7,})")
_IMDB_NAME = re.compile(r"^/(?:[a-z]{2}/)?name/(nm\d{7,})")
IMDB_API = "https://api.graphql.imdb.com/"
_IMDB_HEADERS = {"Content-Type": "application/json", "x-imdb-client-name": "imdb-web-next-localized",
                 "Origin": "https://www.imdb.com", "Referer": "https://www.imdb.com/"}
_IMDB_TITLE_QUERY = """query ($id: ID!) { title(id: $id) {
  titleText { text } originalTitleText { text } titleType { text } releaseYear { year endYear }
  runtime { seconds } certificate { rating } ratingsSummary { aggregateRating voteCount }
  metacritic { metascore { score } } plot { plotText { plainText } } genres { genres { text } }
  countriesOfOrigin { countries { text } } spokenLanguages { spokenLanguages { text } }
  directors: credits(first: 5, filter: { categories: ["director"] }) { edges { node { name { nameText { text } } } } }
  writers: credits(first: 5, filter: { categories: ["writer"] }) { edges { node { name { nameText { text } } } } }
  cast: credits(first: 15, filter: { categories: ["actor", "actress"] }) { edges { node { name { nameText { text } }
    ... on Cast { characters { name } } } } } } }"""
_IMDB_NAME_QUERY = """query ($id: ID!) { name(id: $id) {
  nameText { text } bio { text { plainText } } primaryProfessions { category { text } }
  knownFor(first: 8) { edges { node { title { id titleText { text } releaseYear { year } } } } } } }"""


def _imdb_names(credits):
    out = []
    for edge in (credits or {}).get("edges") or []:
        node = edge.get("node") or {}
        name = ((node.get("name") or {}).get("nameText") or {}).get("text") or ""
        roles = ", ".join(c.get("name", "") for c in node.get("characters") or [] if isinstance(c, dict))
        out.append(f"{name} ({roles})" if roles else name)
    return [n for n in out if n]


def imdb_title_text(t):
    """the text of an imdb title from its graphql answer."""
    year = t.get("releaseYear") or {}
    years = f"{year.get('year') or ''}" + (f"–{year['endYear']}" if year.get("endYear") else "")
    rating = t.get("ratingsSummary") or {}
    runtime = (t.get("runtime") or {}).get("seconds")
    facts = [(t.get("titleType") or {}).get("text") or "", years, f"{runtime // 60} min" if runtime else "",
             (t.get("certificate") or {}).get("rating") or "",
             f"imdb {rating['aggregateRating']}/10 ({_n(rating.get('voteCount'))} votes)" if rating.get("aggregateRating") else "",
             f"metascore {((t.get('metacritic') or {}).get('metascore') or {}).get('score')}" if (t.get("metacritic") or {}).get("metascore") else ""]
    original = (t.get("originalTitleText") or {}).get("text")
    title = (t.get("titleText") or {}).get("text") or ""
    lines = [title + (f" ({original})" if original and original != title else ""), " · ".join(f for f in facts if f)]
    genres = [g.get("text") for g in ((t.get("genres") or {}).get("genres") or []) if isinstance(g, dict) and g.get("text")]
    countries = [c.get("text") for c in ((t.get("countriesOfOrigin") or {}).get("countries") or [])
                 if isinstance(c, dict) and c.get("text")]
    languages = [s.get("text") for s in ((t.get("spokenLanguages") or {}).get("spokenLanguages") or [])
                 if isinstance(s, dict) and s.get("text")]
    for label, items in (("genres", genres), ("countries", countries), ("languages", languages),
                         ("directors", _imdb_names(t.get("directors"))), ("writers", _imdb_names(t.get("writers"))),
                         ("cast", _imdb_names(t.get("cast")))):
        if items:
            lines.append(f"{label}: {', '.join(items)}")
    plot = ((t.get("plot") or {}).get("plotText") or {}).get("plainText")
    if plot:
        lines += ["", plot]
    return title, "\n".join(lines)


def imdb_name_text(n):
    name = (n.get("nameText") or {}).get("text") or ""
    # imdb sends null for a missing category, node, title or year: each raised
    # AttributeError or printed "None" (review 2026-11-25)
    lines = [name, ", ".join((p.get("category") or {}).get("text") or "" for p in n.get("primaryProfessions") or []
                             if isinstance(p, dict))]
    known = []
    for edge in ((n.get("knownFor") or {}).get("edges") or []):
        title = ((edge.get("node") or {}).get("title") or {}) if isinstance(edge, dict) else {}
        if not title.get("id"):
            continue
        known.append(f"{(title.get('titleText') or {}).get('text') or ''} ({(title.get('releaseYear') or {}).get('year') or ''}) "
                     f"https://www.imdb.com/title/{title.get('id')}/")
    if known:
        lines += ["known for:"] + [f"- {k}" for k in known]
    bio = ((n.get("bio") or {}).get("text") or {}).get("plainText")
    if bio:
        lines += ["", bio]
    return name, "\n".join(line for line in lines if line)


async def imdb_page(rt, url, lang):
    """an imdb title or person through imdb's public graphql api, the one its
    own pages load from (the pages themselves sit behind aws waf)."""
    path = urlsplit(url).path
    title_id = _IMDB_TITLE.match(path)
    name_id = None if title_id else _IMDB_NAME.match(path)
    query, key, ident = (_IMDB_TITLE_QUERY, "title", title_id.group(1)) if title_id else (_IMDB_NAME_QUERY, "name", name_id.group(1))
    data = await _json(rt, IMDB_API, method="POST", json_body={"query": query, "variables": {"id": ident}},
                       headers=_IMDB_HEADERS)
    item = (data.get("data") or {}).get(key)
    if not item:
        said = "; ".join(_line(e.get("message")) for e in data.get("errors") or [] if isinstance(e, dict))[:300]
        raise ApiError(f"imdb has no {key} {ident}" + (f" ({said})" if said else ""), 404)
    title, text = (imdb_title_text if key == "title" else imdb_name_text)(item)
    return api_page(url, f"{IMDB_API} ({key} {ident})", text, ["read through imdb's public graphql api"],
                    title=title, sitename="imdb")


_PIN = re.compile(r"^/pin/(?:[^/]*--)?(\d{6,})/?")


def _pinterest(url):
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    return re.search(r"(^|\.)pinterest\.(?:com|[a-z]{2}|co\.[a-z]{2}|com\.[a-z]{2})$", host) is not None \
        and _PIN.match(parts.path) is not None


async def pinterest_pin(rt, url, lang):
    """a pin through pinterest's widget api (what its embeds load: board,
    pinner, saves, the link) and the pin page's own title and description
    (the widget api leaves both empty for an uploaded image)."""
    pin = _PIN.match(urlsplit(url).path).group(1)
    api = "https://widgets.pinterest.com/v3/pidgets/pins/info/"
    data = await _json(rt, api, {"pin_ids": pin})
    items = [d for d in data.get("data") or [] if isinstance(d, dict)]
    if not items:
        raise ApiError(f"no pin {pin} in the answer", 404)
    p = items[0]
    title = _line(p.get("title") or p.get("grid_title") or ((p.get("rich_metadata") or {}).get("title")))
    description = _line(p.get("description") or ((p.get("rich_metadata") or {}).get("description")))
    notes = ["read through pinterest's widget api"]
    if not title or not description:
        try:
            status, final, html = await _html(rt, f"https://www.pinterest.com/pin/{pin}/", lang)
            if status == 200:
                title = title or await asyncio.to_thread(_meta, html, "og:title")
                description = description or await asyncio.to_thread(_meta, html, "og:description", "description")
                notes.append("the title and description from the pin's page")
            else:
                notes.append(f"the pin's page answered http {status}; no title or description")
        except RequestException as e:
            notes.append(f"the pin's page could not be read for its title ({net.describe(e)})")
    pinner = p.get("native_creator") or p.get("pinner") or {}
    board = p.get("board") or {}
    lines = [title or "(a pin without a title)", description,
             " · ".join(f for f in (f"by {pinner.get('full_name')}" if pinner.get("full_name") else "",
                                    f"board {board.get('name')}" if board.get("name") else "",
                                    f"{_n(p.get('repin_count'))} saves" if p.get("repin_count") is not None else "") if f)]
    if p.get("link"):
        lines.append(f"links to: {p['link']}")
    elif p.get("domain"):
        lines.append(f"source: {p['domain']}")
    if board.get("url"):
        lines.append(f"board: https://www.pinterest.com{board['url']}")
    return api_page(url, f"{api}?pin_ids={pin}", "\n".join(line for line in lines if line), notes,
                    title=title, author=pinner.get("full_name", ""), sitename="pinterest")


# -- weibo, bilibili ---------------------------------------------------------------------

WEIBO_MOBILE = "https://m.weibo.cn"
_WEIBO_STATUS = re.compile(r"^/(?:\d{5,}|detail|status)/([A-Za-z0-9]{9}|\d{16})/?$")
_WEIBO_USER = re.compile(r"^/(?:u/|profile/)?(\d{5,})/?$")


def _weibo_status(parts):
    m = _WEIBO_STATUS.match(parts.path)
    return m.group(1) if m else None


def _weibo_user(parts):
    m = _WEIBO_USER.match(parts.path)
    return m.group(1) if m else None


async def _weibo_visitor(rt, page, page_url, return_url):
    """answer weibo's visitor system as its page's script does: genvisitor2
    hands out a visitor's cookies (SUB, SUBP; seen 2026-11-24)."""
    host = (urlsplit(page_url).hostname or "").lower()
    if not host.endswith((".weibo.cn", ".weibo.com")):
        raise ApiError(f"weibo sent the read to {host}; not followed", 403)
    rid = re.search(r'request_id\s*=\s*"([0-9a-f]+)"', page)
    ver = re.search(r"ver=(\d{8})", page)
    resp = await rt.http.request("fetch", "POST", f"https://{host}/visitor/genvisitor2", lang="zh", document=False,
                                 check=False, referer=page_url, spaced=False, bucket=f"fetch:{host}",
                                 data={"cb": "visitor_gray_callback", "ver": ver.group(1) if ver else "20250916",
                                       "request_id": rid.group(1) if rid else "", "tid": "", "from": "weibo",
                                       "webdriver": "false", "rid": str(int(time.time() * 1000)), "return_url": return_url})
    if resp.status_code != 200 or '"retcode":20000000' not in resp.text.replace(" ", ""):
        raise ApiError(f"weibo's visitor system refused a visitor (http {resp.status_code}: {_line(resp.text)[:160]})", 403)


# what weibo's msg says of a post or user that is not there: "该微博不存在"
# (errno 20101, extra "target weibo does not exist!", seen live
# 2026-11-25), and a deleted one's "已被作者删除"
_WEIBO_GONE = ("不存在", "删除")


async def _weibo_json(rt, api, params, *, spaced=True):
    """an m.weibo.cn api answer; a session without a visitor's cookies is sent
    to weibo's visitor system first, which is answered once here."""
    headers = {"X-Requested-With": "XMLHttpRequest", "MWeibo-Pwa": "1"}
    for attempt in (1, 2):
        resp = await rt.http.request("fetch", "GET", api, lang="zh", document=False, check=False, params=params,
                                     extra_headers=headers, referer=WEIBO_MOBILE + "/", spaced=spaced and attempt == 1,
                                     bucket="fetch:m.weibo.cn")
        if "passport.weibo" in (urlsplit(str(resp.url)).hostname or "") or "Sina Visitor System" in resp.text[:2000]:
            if attempt == 2:
                raise ApiError("weibo's visitor system came back after it was answered", 403)
            await _weibo_visitor(rt, resp.text, str(resp.url), f"{api}?{urlencode(params)}")
            continue
        if resp.status_code != 200:
            raise _api_error(resp)
        try:
            data = resp.json()
        except ValueError as e:
            raise ApiError(f"http 200 but not json ({resp.headers.get('content-type')})") from e
        if not isinstance(data, dict):
            # a json list raised AttributeError (review 2026-11-25)
            raise ApiError(f"weibo answered a json {type(data).__name__}, not an object")
        if data.get("ok") != 1:
            # only weibo's own "does not exist" is a 404 (that sends fetch to
            # the archives alone); a rate limit or a login wall was one too
            msg = str(data.get("msg") or "not ok")
            gone = any(w in msg for w in _WEIBO_GONE) or "not exist" in str(data.get("extra") or "")
            raise ApiError(f"weibo: {msg}", 404 if gone else None)
        return data
    raise ApiError("weibo's visitor system was not passed")


def _weibo_text(html_text):
    return _line(visible_text(f"<p>{html_text}</p>")) if html_text else ""


def weibo_post_lines(mblog):
    """a weibo post (mblog) as lines: who and when, the text, the post it
    reposts, the counts."""
    user = mblog.get("user") or {}
    lines = [f"{user.get('screen_name', '')} · {mblog.get('created_at', '')}" + (f" · {mblog['source']}" if mblog.get("source") else ""),
             mblog.get("long_text") or _weibo_text(mblog.get("text"))]
    if mblog.get("pics"):
        lines.append(f"[{len(mblog['pics'])} images]")
    rt_ = mblog.get("retweeted_status")
    if isinstance(rt_, dict):
        lines.append(f"reposting @{(rt_.get('user') or {}).get('screen_name', '')}: {_weibo_text(rt_.get('text'))}")
    lines.append(f"reposts {_n(mblog.get('reposts_count'))} · comments {_n(mblog.get('comments_count'))} · likes "
                 f"{_n(mblog.get('attitudes_count'))}")
    return lines


async def weibo_page(rt, url, lang):
    """a weibo post with its hot comments, or a user's profile and latest
    posts, through the m.weibo.cn api weibo's mobile site loads from."""
    parts = urlsplit(url)
    status_id = _weibo_status(parts)
    notes, partial = ["read through weibo's mobile api (m.weibo.cn) as a visitor"], False
    if status_id:
        data = (await _weibo_json(rt, f"{WEIBO_MOBILE}/statuses/show", {"id": status_id})).get("data") or {}
        if not data.get("id"):
            raise ApiError(f"no weibo post {status_id}", 404)
        if data.get("isLongText"):
            try:
                ext = await _weibo_json(rt, f"{WEIBO_MOBILE}/statuses/extend", {"id": data["id"]}, spaced=False)
                data["long_text"] = _weibo_text((ext.get("data") or {}).get("longTextContent"))
            except (ApiError, RequestException):
                notes.append("the long text could not be read; the start of the post follows")
                partial = True
        lines = weibo_post_lines(data)
        try:
            hot = await _weibo_json(rt, f"{WEIBO_MOBILE}/comments/hotflow",
                                    {"id": data["id"], "mid": data["id"], "max_id_type": 0}, spaced=False)
            comments = ((hot.get("data") or {}).get("data")) or []
            if comments:
                lines += ["", f"hot comments ({len(comments)}):"]
                lines += [f"- {(c.get('user') or {}).get('screen_name', '')} ({_n(c.get('like_count'))} likes): "
                          f"{_weibo_text(c.get('text'))}" for c in comments if isinstance(c, dict)]
        except (ApiError, RequestException) as e:
            notes.append(f"the comments could not be read ({e if isinstance(e, ApiError) else net.describe(e)})")
        user = (data.get("user") or {}).get("screen_name", "")
        return api_page(url, f"{WEIBO_MOBILE}/statuses/show?id={status_id}", "\n".join(lines), notes, partial=partial,
                        title=f"{user} on weibo", author=user, sitename="weibo")
    uid = _weibo_user(parts)
    info = await _weibo_json(rt, f"{WEIBO_MOBILE}/api/container/getIndex", {"type": "uid", "value": uid})
    user = (info.get("data") or {}).get("userInfo") or {}
    lines = [f"{user.get('screen_name', uid)}" + (f" · {user['verified_reason']}" if user.get("verified_reason") else ""),
             f"followers {_n(user.get('followers_count'))} · following {_n(user.get('follow_count'))} · posts "
             f"{_n(user.get('statuses_count'))}", "", user.get("description") or ""]
    try:
        feed = await _weibo_json(rt, f"{WEIBO_MOBILE}/api/container/getIndex",
                                 {"type": "uid", "value": uid, "containerid": f"107603{uid}"}, spaced=False)
        cards = [c.get("mblog") for c in (feed.get("data") or {}).get("cards") or [] if isinstance(c, dict) and c.get("mblog")]
        lines += ["", f"latest posts ({len(cards)}):"]
        for m in cards:
            lines.append(f"- {m.get('created_at', '')} {_weibo_text(m.get('text'))[:300]} ({_n(m.get('attitudes_count'))} likes) "
                         f"https://m.weibo.cn/detail/{m.get('id')}")
    except (ApiError, RequestException) as e:
        notes.append(f"the latest posts could not be read ({e if isinstance(e, ApiError) else net.describe(e)})")
        partial = True
    return api_page(url, f"{WEIBO_MOBILE}/api/container/getIndex?type=uid&value={uid}", "\n".join(lines), notes,
                    partial=partial, title=f"{user.get('screen_name', uid)} on weibo", author=user.get("screen_name", ""),
                    sitename="weibo")


_BILIBILI_VIDEO = re.compile(r"^/video/(BV[0-9A-Za-z]{10}|av\d+)", re.I)
BILIBILI_API = "https://api.bilibili.com/x"


def bilibili_text(v, replies):
    """the text of a bilibili video's view answer and its top comments."""
    st = v.get("stat") or {}
    length = _int(v.get("duration")) or 0
    facts = ((v.get("owner") or {}).get("name", ""), _iso(v.get("pubdate")), f"{length // 60}:{length % 60:02d}",
             v.get("tname_v2") or v.get("tname") or "")
    lines = [v.get("title", ""), " · ".join(f for f in facts if f),
             f"views {_n(st.get('view'))} · likes {_n(st.get('like'))} · coins {_n(st.get('coin'))} · favourites "
             f"{_n(st.get('favorite'))} · danmaku {_n(st.get('danmaku'))} · comments {_n(st.get('reply'))} · shares {_n(st.get('share'))}",
             "", v.get("desc") or ""]
    pages = [p.get("part") for p in v.get("pages") or [] if isinstance(p, dict) and p.get("part")]
    if len(pages) > 1:
        lines += ["", "parts: " + " | ".join(pages[:30])]
    if replies:
        lines += ["", f"top comments ({len(replies)}):"]
    for r in replies:
        lines.append(f"- {(r.get('member') or {}).get('uname', '')} ({_n(r.get('like'))} likes): "
                     f"{_line((r.get('content') or {}).get('message'))}")
        for sub in (r.get("replies") or [])[:3]:
            lines.append(f"  - {(sub.get('member') or {}).get('uname', '')}: {_line((sub.get('content') or {}).get('message'))}")
    return "\n".join(lines)


BILIBILI_HOME = "https://www.bilibili.com/"


async def bilibili_video(rt, url, lang):
    """a bilibili video's facts and description through its view api, and
    its most liked comments through the comment api. the view api refuses a
    session without bilibili's cookies (http 412, "request was banned"),
    which its home page hands out (buvid3): the home page first, as a
    browser arrives, and once more when the api still refuses (2026-11-24:
    after the home page it answered 200)."""
    vid = _BILIBILI_VIDEO.match(urlsplit(url).path).group(1)
    params = {"bvid": vid} if vid[:2].upper() == "BV" else {"aid": vid[2:]}
    headers = {"Referer": BILIBILI_HOME}
    await _warm(rt, BILIBILI_HOME, "buvid3", "bilibili.com", lang)
    try:
        data = await _json(rt, f"{BILIBILI_API}/web-interface/view", params, headers=headers, lang="zh")
    except ApiError as e:
        if e.status != 412:
            raise
        await _html(rt, BILIBILI_HOME, lang)
        data = await _json(rt, f"{BILIBILI_API}/web-interface/view", params, headers=headers, lang="zh", spaced=False)
    if data.get("code") != 0 or not data.get("data"):
        raise ApiError(f"bilibili: {data.get('message') or 'no video'} (code {data.get('code')})",
                       404 if data.get("code") in (-404, 62002, 62004, 62012) else None)
    v = data["data"]
    notes, partial, replies = ["read through bilibili's view api: facts and description, the top comments"], False, []
    try:
        r = await _json(rt, f"{BILIBILI_API}/v2/reply", {"type": 1, "oid": v.get("aid"), "sort": 1, "ps": 20},
                        headers=headers, spaced=False, lang="zh")
        replies = [x for x in ((r.get("data") or {}).get("replies") or []) if isinstance(x, dict)]
    except (ApiError, RequestException) as e:
        notes.append(f"the comments could not be read ({e if isinstance(e, ApiError) else net.describe(e)})")
        partial = True
    return api_page(url, f"{BILIBILI_API}/web-interface/view?{urlencode(params)}", bilibili_text(v, replies), notes,
                    partial=partial, title=v.get("title", ""), author=(v.get("owner") or {}).get("name", ""),
                    date=_iso(v.get("pubdate")), sitename="bilibili")


# -- mastodon, hacker news, substack -----------------------------------------------------------

_MASTODON_STATUS = re.compile(r"^/@([A-Za-z0-9_.]+)(?:@[A-Za-z0-9_.-]+)?/(\d{6,20})/?$")
_MASTODON_PROFILE = re.compile(r"^/@([A-Za-z0-9_.]+)(?:@([A-Za-z0-9_.-]+))?/?$")


def _mastodon(url):
    # a host under a site's own (alice.medium.com/@alice) has mastodon's
    # paths too: its /api/v1 was asked first (review 2026-11-25)
    host = _host(url)
    if any(host.endswith("." + h) for site in SITES for h in site.hosts):
        return False
    path = urlsplit(url).path
    return _MASTODON_STATUS.match(path) is not None or _MASTODON_PROFILE.match(path) is not None


def mastodon_status_lines(s):
    """one mastodon status as lines: who and when, content warning, text,
    media descriptions, poll, link card, counts."""
    acct = s.get("account") or {}
    lines = [f"{acct.get('display_name') or acct.get('username', '')} (@{acct.get('acct', '')}) · {(s.get('created_at') or '')[:10]}"]
    if isinstance(s.get("reblog"), dict):
        lines[0] += " · boosted:"
        return lines + mastodon_status_lines(s["reblog"])
    if s.get("spoiler_text"):
        lines.append(f"content warning: {s['spoiler_text']}")
    lines.append(visible_text(s.get("content") or "") or "")
    for m in s.get("media_attachments") or []:
        if isinstance(m, dict) and m.get("description"):
            lines.append(f"[{m.get('type', 'media')}: {_line(m['description'])}]")
    poll = s.get("poll") or {}
    if poll.get("options"):
        lines.append("poll: " + "; ".join(f"{o.get('title')} ({_n(o.get('votes_count'))})" for o in poll["options"]))
    card = s.get("card") or {}
    if card.get("title"):
        lines.append(f"link: {card['title']} ({card.get('url', '')})")
    lines.append(f"replies {_n(s.get('replies_count'))} · boosts {_n(s.get('reblogs_count'))} · favourites "
                 f"{_n(s.get('favourites_count'))}")
    return lines


async def mastodon_page(rt, url, lang):
    """a post with its replies, or a profile with its latest posts, through
    the mastodon api of the server the url names (every hop vetted)."""
    parts = urlsplit(url)
    origin = f"https://{parts.hostname}" + (f":{parts.port}" if parts.port else "")
    status = _MASTODON_STATUS.match(parts.path)
    notes, partial = [f"read through the mastodon api of {parts.hostname}, the server the url names"], False
    if status:
        sid = status.group(2)
        s = await _vetted_json(rt, f"{origin}/api/v1/statuses/{sid}", lang)
        if not s.get("id"):
            raise ApiError("not a mastodon post (no id in the answer)", 404)
        lines = mastodon_status_lines(s)
        try:
            ctx = await _vetted_json(rt, f"{origin}/api/v1/statuses/{sid}/context", lang, spaced=False)
            above = [x for x in ctx.get("ancestors") or [] if isinstance(x, dict)]
            below = [x for x in ctx.get("descendants") or [] if isinstance(x, dict)]
            if above:
                lines = [f"in reply to ({len(above)} posts above it):"] + [
                    f"- @{(x.get('account') or {}).get('acct', '')}: {_line(visible_text(x.get('content') or ''))}" for x in above] + [""] + lines
            if below:
                lines += ["", f"replies ({len(below)}):"] + [
                    f"- @{(x.get('account') or {}).get('acct', '')} ({(x.get('created_at') or '')[:10]}): "
                    f"{_line(visible_text(x.get('content') or ''))}" for x in below[:REPLIES_MAX * 2]]
        # a network error escaped as a route failure and lost the post (review
        # 2026-11-25); one that may pass (a fault, a 429, a 5xx) marks it partial
        except (ApiError, RequestException) as e:
            notes.append(f"the replies could not be read ({e if isinstance(e, ApiError) else net.describe(e)})")
            partial = _may_pass(e)
        acct = s.get("account") or {}
        return api_page(url, f"{origin}/api/v1/statuses/{sid}", "\n".join(lines), notes, partial=partial,
                        title=f"{acct.get('display_name') or acct.get('acct', '')} on {parts.hostname}",
                        author=acct.get("acct", ""), date=(s.get("created_at") or "")[:10], sitename=parts.hostname)
    user, server = _MASTODON_PROFILE.match(parts.path).groups()
    acct = await _vetted_json(rt, f"{origin}/api/v1/accounts/lookup?{urlencode({'acct': f'{user}@{server}' if server else user})}", lang)
    if not acct.get("id"):
        raise ApiError("not a mastodon profile (no id in the answer)", 404)
    lines = [f"{acct.get('display_name') or acct.get('username', '')} (@{acct.get('acct', '')})",
             f"followers {_n(acct.get('followers_count'))} · following {_n(acct.get('following_count'))} · posts "
             f"{_n(acct.get('statuses_count'))} · joined {(acct.get('created_at') or '')[:10]}", "",
             visible_text(acct.get("note") or "")]
    for f_ in acct.get("fields") or []:
        if isinstance(f_, dict):
            lines.append(f"{f_.get('name')}: {_line(visible_text(f_.get('value') or ''))}")
    try:
        posts = await _vetted_json(rt, f"{origin}/api/v1/accounts/{acct['id']}/statuses?limit=20&exclude_replies=true",
                                   lang, spaced=False, listing=True)
        lines += ["", f"latest posts ({len(posts)}):"]
        for s in posts:
            if isinstance(s, dict):
                lines.append(f"- {(s.get('created_at') or '')[:10]} {_line(' '.join(mastodon_status_lines(s)[1:-1]))[:400]} "
                             f"{s.get('url') or ''}")
    except (ApiError, RequestException) as e:
        notes.append(f"the latest posts could not be read ({e if isinstance(e, ApiError) else net.describe(e)})")
        partial = _may_pass(e)
    return api_page(url, f"{origin}/api/v1/accounts/lookup?acct={user}", "\n".join(lines), notes, partial=partial,
                    title=f"{acct.get('display_name') or user} on {parts.hostname}", author=acct.get("acct", ""),
                    sitename=parts.hostname)


def _hn_item(parts):
    item = parse_qs(parts.query).get("id", [""])[0]
    return item if parts.path.rstrip("/") == "/item" and item.isdigit() else None


def hn_text(item):
    """a hacker news story (or comment) and its comment tree from algolia's
    item api."""
    lines = []
    if item.get("title"):
        lines.append(item["title"])
    lines.append(" · ".join(f for f in (f"{_n(item.get('points'))} points" if item.get("points") is not None else "",
                                        f"by {item.get('author')}" if item.get("author") else "",
                                        (item.get("created_at") or "")[:10], item.get("url") or "") if f))
    if item.get("text"):
        lines += ["", visible_text(item["text"])]
    count, deeper = [0], [0]

    def walk(children, depth):
        for c in children or []:
            if not isinstance(c, dict):
                continue
            if c.get("text"):
                count[0] += 1
                lines.append(f"{'  ' * depth}- {c.get('author') or '[deleted]'} ({(c.get('created_at') or '')[:10]}): "
                             f"{_line(visible_text(c['text']))}")
            if depth < HN_COMMENT_DEPTH:
                walk(c.get("children"), depth + 1)
            else:
                deeper[0] += _hn_count(c.get("children"))

    lines += ["", "comments:"]
    walk(item.get("children"), 0)
    if not count[0]:
        lines[-1] = "no comments"
    if deeper[0]:
        # they were left out without a word (review 2026-11-25)
        lines.append(f"({deeper[0]} replies nested past {HN_COMMENT_DEPTH + 1} levels not shown)")
    return "\n".join(lines), count[0]


def _hn_count(children):
    """the comments with text in a subtree, counted without recursion (a
    thread can nest deeper than python's stack)."""
    n, stack = 0, [children]
    while stack:
        for c in stack.pop() or []:
            if isinstance(c, dict):
                n += bool(c.get("text"))
                stack.append(c.get("children"))
    return n


async def hn_page(rt, url, lang):
    """a hacker news item and its whole comment tree through algolia's hn api."""
    item_id = _hn_item(urlsplit(url))
    api = f"https://hn.algolia.com/api/v1/items/{item_id}"
    item = await _json(rt, api)
    if not item.get("id"):
        raise ApiError(f"no item {item_id}", 404)
    text, count = hn_text(item)
    return api_page(url, api, text, [f"read through algolia's hacker news api: {count} comments, threaded"],
                    title=item.get("title") or f"hacker news item {item_id}", author=item.get("author") or "",
                    date=(item.get("created_at") or "")[:10], sitename="hacker news")


_SUBSTACK_POST = re.compile(r"^/p/([a-z0-9-]+)/?$")


def _substack(url):
    parts = urlsplit(url)
    return (parts.hostname or "").lower().endswith(".substack.com") and _SUBSTACK_POST.match(parts.path) is not None


async def substack_post(rt, url, lang):
    """a substack post through its publication's own post api: title,
    byline, date and the body as text (a paid post: its free preview)."""
    parts = urlsplit(url)
    slug = _SUBSTACK_POST.match(parts.path).group(1)
    api = f"https://{parts.hostname}/api/v1/posts/{slug}"
    p = await _json(rt, api)
    body = visible_text(p.get("body_html") or "") if p.get("body_html") else ""
    notes = ["read through the substack post api"]
    if not body:
        body = p.get("truncated_body_text") or ""
        notes.append(f"a {p.get('audience') or 'paid'} post: only its free preview is public")
    if not body:
        raise ApiError("the answer carries no post body", 404)
    bylines = ", ".join(b.get("name", "") for b in p.get("publishedBylines") or [] if isinstance(b, dict))
    lines = [p.get("title") or slug, p.get("subtitle") or "",
             " · ".join(f for f in (bylines, (p.get("post_date") or "")[:10], f"{_n(p.get('reaction_count'))} likes",
                                    f"{_n(p.get('comment_count'))} comments") if f), "", body]
    return api_page(url, api, "\n".join(line for line in lines if line is not None), notes, title=p.get("title") or "",
                    author=bylines, date=(p.get("post_date") or "")[:10], sitename=parts.hostname)


# -- stack exchange -----------------------------------------------------------

_SE_SITES = {
    "stackoverflow.com": "stackoverflow", "superuser.com": "superuser", "serverfault.com": "serverfault",
    "askubuntu.com": "askubuntu", "mathoverflow.net": "mathoverflow", "stackapps.com": "stackapps",
}
_SE_QUESTION = re.compile(r"^/(?:questions|q)/(\d+)")


def stackexchange_target(url):
    """(api site name, question id) for a stack exchange question url, else None.
    covers the localized stack overflows (ru., ja., pt., es.) and *.stackexchange.com."""
    parts = urlsplit(url)
    host = (parts.hostname or "").lower().removeprefix("www.")
    site = _SE_SITES.get(host)
    if site is None and host.count(".") == 2 and host.endswith((".stackoverflow.com", ".stackexchange.com")):
        site = host.removesuffix(".com") if host.endswith(".stackoverflow.com") else host.removesuffix(".stackexchange.com")
    m = _SE_QUESTION.match(parts.path)
    return (site, m.group(1)) if site and m else None


async def _se_backoff(rt, api, *answers):
    """the api asks for a pause with `backoff` seconds; the next request to
    it waits that long (the breaker makes it answer "resting")."""
    backoff = max((_int(x.get("backoff")) or 0 for x in answers), default=0)
    if backoff > 0:
        await rt.breakers.open(f"fetch:{urlsplit(api).hostname}", backoff, "the stack exchange api asked for a pause")


async def stackexchange(rt, url, lang):
    """a question and its answers, best first, through the official api. the
    sites answer plain clients with 403 (measured 2026-09-29); the api serves
    300 requests a day per address without a key."""
    site, question_id = stackexchange_target(url) or ("", "")
    api = f"https://api.stackexchange.com/2.3/questions/{question_id}"
    params = {"site": site, "filter": "withbody"}
    q = await _json(rt, api, params)
    # the 404 first: the answers of a question that is not there spent a
    # request of the day's 300 (review 2026-11-25)
    if not q.get("items"):
        await _se_backoff(rt, api, q)
        raise ApiError(f"no question {question_id} on {site}", 404)
    a = await _json(rt, api + "/answers", {**params, "sort": "votes", "order": "desc", "pagesize": 30}, spaced=False)
    await _se_backoff(rt, api, q, a)
    question = q["items"][0]
    parts = [f"question (score {question.get('score')}; tags: {', '.join(question.get('tags', []))})", visible_text(question.get("body", ""))]
    answers = a.get("items", [])
    for answer in answers:
        parts.append(f"answer (score {answer.get('score')}{'; accepted' if answer.get('is_accepted') else ''})")
        parts.append(visible_text(answer.get("body", "")))
    # "answer_count": null failed the comparison below (review 2026-11-25)
    total = _int(question.get("answer_count"))
    total = len(answers) if total is None else total
    shown = f"{len(answers)} of {total} answers, best first" if total > len(answers) else f"{len(answers)} answers"
    return api_page(url, f"{api}?site={site}", "\n\n".join(parts),
                    [f"read through the stack exchange api, {shown} (api quota left today: {a.get('quota_remaining')})"],
                    title=htmllib.unescape(question.get("title", "")),
                    author=htmllib.unescape((question.get("owner") or {}).get("display_name", "")),
                    date=_iso(question.get("creation_date")), sitename=site)


# -- code hosts ---------------------------------------------------------------

def raw_file_url(url):
    """the raw file behind a file page on github, codeberg or gitlab, else
    None. the path after the repository is kept whole, so a branch name with
    a slash in it maps as it is."""
    parts = urlsplit(url)
    host = (parts.hostname or "").lower().removeprefix("www.")
    segs = parts.path.split("/")  # "", owner, repo, kind, ref, path...
    if host == "github.com" and len(segs) > 5 and segs[3] in ("blob", "raw"):
        return "https://raw.githubusercontent.com/" + "/".join(segs[1:3] + segs[4:])
    if host == "codeberg.org" and len(segs) > 6 and segs[3] == "src":
        return "https://codeberg.org/" + "/".join(segs[1:3] + ["raw"] + segs[4:])
    if host == "gitlab.com" and "/-/blob/" in parts.path:
        return "https://gitlab.com" + parts.path.replace("/-/blob/", "/-/raw/", 1)
    return None


def _gitee_parts(parts):
    """(owner, repo, ref, file path) of a gitee url; ref and path are "" for
    the repository's front page, None for any other page."""
    segs = parts.path.rstrip("/").split("/")
    if len(segs) == 3:
        return segs[1], segs[2], "", ""
    if len(segs) > 5 and segs[3] == "blob":
        return segs[1], segs[2], segs[4], "/".join(segs[5:])
    return None


def _base64_text(item):
    return base64.b64decode(item.get("content") or "").decode("utf-8", "replace")


async def _readme(rt, url, host, headers=None):
    """(readme text, note, partial) of a repository whose facts were just
    read; one whose readme request failed for a reason that may pass is
    partial, so it is not cached (_may_pass)."""
    try:
        item = await _json(rt, url, headers=headers, spaced=False)
        return _base64_text(item), f"the repository's facts and readme, read through {host}'s api", False
    except ApiError as e:
        return "", f"the repository's facts through {host}'s api; no readme ({e})", _may_pass(e)
    except RequestException as e:
        return "", f"the repository's facts through {host}'s api; the readme could not be read ({net.describe(e)})", True


def _github_repo(parts):
    """(owner, repo) of a github repository's front page, else None. a
    reserved path of the same shape (/topics/mcp) fails at the api, and
    the page is then read as it is."""
    host = (parts.hostname or "").lower().removeprefix("www.")
    segs = parts.path.strip("/").split("/")
    if host == "github.com" and len(segs) == 2 and all(segs):
        return segs[0], segs[1].removesuffix(".git")
    return None


async def github_repo(rt, url, lang):
    """a github repository's facts and readme through github's api, signed in
    with the github cli's login when there is one (engines/github.py). the
    page itself shows the readme amid navigation, without license or push
    date, and a model reading raw api json paged through it in slices."""
    owner, repo = _github_repo(urlsplit(url)) or ("", "")
    api = f"https://api.github.com/repos/{owner}/{repo}"
    headers = await github.headers(rt.config)
    info = await _json(rt, api, headers=headers)
    license_id = (info.get("license") or {}).get("spdx_id")
    facts = [info.get("description") or "", f"★{info.get('stargazers_count', 0):,}", f"{info.get('forks_count', 0):,} forks",
             info.get("language") or "", f"license {license_id}" if license_id else "no license file",
             "topics: " + ", ".join(info["topics"]) if info.get("topics") else "",
             f"pushed {(info.get('pushed_at') or '')[:10]}", "archived" if info.get("archived") else "",
             f"{info.get('open_issues_count', 0)} open issues and pull requests"]
    readme, note, partial = await _readme(rt, api + "/readme", "github", headers)
    return api_page(url, api, " · ".join(f for f in facts if f) + ("\n\n" + readme if readme else ""), [note],
                    title=info.get("full_name") or f"{owner}/{repo}", sitename="github",
                    date=(info.get("pushed_at") or "")[:10], partial=partial)


_GITHUB_ISSUE = re.compile(r"^/([^/]+)/([^/]+)/(issues|pull)/(\d+)/?$")


def _github_issue(url):
    parts = urlsplit(url)
    if (parts.hostname or "").lower().removeprefix("www.") != "github.com":
        return None
    m = _GITHUB_ISSUE.match(parts.path)
    return m.groups() if m else None


def github_issue_text(issue, comments):
    """an issue or pull request and its comments as text."""
    labels = ", ".join(lb.get("name", "") for lb in issue.get("labels") or [] if isinstance(lb, dict))
    kind = "pull request" if issue.get("pull_request") else "issue"
    merged = (issue.get("pull_request") or {}).get("merged_at")
    lines = [f"{issue.get('title', '')} ({kind} #{issue.get('number')})",
             " · ".join(f for f in (("merged " + merged[:10]) if merged else issue.get("state", ""),
                                    f"by @{(issue.get('user') or {}).get('login', '')}",
                                    (issue.get("created_at") or "")[:10], f"labels: {labels}" if labels else "",
                                    f"{_n(issue.get('comments'))} comments") if f), "", (issue.get("body") or "").strip()]
    if comments:
        lines += ["", f"comments ({len(comments)}):"]
    for c in comments:
        body = (c.get("body") or "").strip().replace("\n", "\n    ")
        lines.append(f"- @{(c.get('user') or {}).get('login', '')} ({(c.get('created_at') or '')[:10]}): {body}")
    return "\n".join(lines)


async def github_issue(rt, url, lang):
    """an issue or a pull request's conversation through github's api: the
    opening post and its comments (a pull request's review comments on the
    code are not included)."""
    owner, repo, kind, number = _github_issue(url)
    api = f"https://api.github.com/repos/{owner}/{repo}/issues/{number}"
    headers = await github.headers(rt.config)
    issue = await _json(rt, api, headers=headers)
    notes, partial, comments = [f"read through github's api: the {'pull request' if issue.get('pull_request') else 'issue'} "
                                "and its comments"], False, []
    if issue.get("comments"):
        try:
            comments = await _json(rt, api + "/comments", {"per_page": 100}, headers=headers, spaced=False, listing=True)
            if issue["comments"] > len(comments):
                notes.append(f"the first {len(comments)} of {issue['comments']} comments")
        except (ApiError, RequestException) as e:
            notes.append(f"the comments could not be read ({e if isinstance(e, ApiError) else net.describe(e)})")
            partial = True
    if issue.get("pull_request"):
        notes.append("review comments on the code are not included")
    return api_page(url, api, github_issue_text(issue, [c for c in comments if isinstance(c, dict)]), notes,
                    partial=partial, title=f"{issue.get('title', '')} · {owner}/{repo}#{number}",
                    author=(issue.get("user") or {}).get("login", ""), date=(issue.get("created_at") or "")[:10],
                    sitename="github")


async def gitee_api(rt, url, lang):
    """a gitee repository (its facts and readme) or one file, through gitee's
    public api (no login)."""
    owner, repo, ref, path = _gitee_parts(urlsplit(url)) or ("", "", "", "")
    api = f"https://gitee.com/api/v5/repos/{owner}/{repo}"
    if path:
        item = await _json(rt, f"{api}/contents/{quote(path)}", {"ref": ref})
        return api_page(url, f"{api}/contents/{path}?ref={ref}", _base64_text(item),
                        [f"the file {path} at {ref}, read through gitee's api"], title=f"{owner}/{repo}: {path}", sitename="gitee")
    info = await _json(rt, api)
    facts = [info.get("description") or "", f"★{info.get('stargazers_count', 0)}", info.get("language") or "",
             f"updated {(info.get('updated_at') or '')[:10]}", f"license {info.get('license')}" if info.get("license") else ""]
    readme, note, partial = await _readme(rt, f"{api}/readme", "gitee")
    return api_page(url, api, " · ".join(f for f in facts if f) + ("\n\n" + readme if readme else ""), [note],
                    title=info.get("full_name") or f"{owner}/{repo}", sitename="gitee",
                    date=(info.get("updated_at") or "")[:10], partial=partial)


# -- naver blog, crates.io, pubmed ----------------------------------------------

_NAVER_BLOG_POST = re.compile(r"^/([A-Za-z0-9_-]+)/(\d+)/?$")


def _naver_blog_post(parts):
    """(blog, post number) of a naver blog post url, either spelling, else None."""
    m = _NAVER_BLOG_POST.match(parts.path)
    if m:
        return m.groups()
    query = parse_qs(parts.query)
    blog, post = query.get("blogId", [""])[0], query.get("logNo", [""])[0]
    return (blog, post) if blog and post.isdigit() else None


# a crate, at a version or not, and its tabs (/versions, /dependencies),
# which are read as the crate: a tab name is no version
_CRATE = re.compile(r"^/crates/([A-Za-z0-9_-]+)(?:/(\d[^/]*))?(?:/[a-z_]+)?/?$")


async def crates_page(rt, url, lang):
    """a crate's facts and readme through crates.io's api."""
    name, version = _CRATE.match(urlsplit(url).path).groups()
    api = f"https://crates.io/api/v1/crates/{name}"
    crate = (await _json(rt, api, {"include": "default_version"})).get("crate") or {}
    version = version or crate.get("default_version") or crate.get("max_version") or ""
    facts = [crate.get("description") or "", f"v{version}" if version else "",
             f"{crate.get('downloads') or 0:,} downloads", crate.get("repository") or "",
             f"updated {(crate.get('updated_at') or '')[:10]}"]
    try:
        # asked for json, the readme endpoint answers with where the
        # rendered readme lives
        # no headers: the custom user agent they held went on 2026-11-24 and
        # left an undefined name here, a NameError on every crate's readme
        where = (await _json(rt, f"{api}/{version}/readme", spaced=False)).get("url")
        if not where:
            raise ApiError("the readme answer names no url")
        readme = visible_text(await _text(rt, where, spaced=False))
        note, partial = "the crate's facts and readme, read through crates.io's api", False
    except ApiError as e:
        readme, note, partial = "", f"the crate's facts through crates.io's api; no readme ({e})", _may_pass(e)
    except RequestException as e:
        readme, note, partial = "", f"the crate's facts through crates.io's api; the readme could not be read ({net.describe(e)})", True
    return api_page(url, api, " · ".join(" ".join(f.split()) for f in facts if f) + ("\n\n" + readme if readme else ""),
                    [note], title=f"{name} {version}".strip(), sitename="crates.io",
                    date=(crate.get("updated_at") or "")[:10], partial=partial)


_PUBMED_ID = re.compile(r"^/(\d+)/?$")


async def pubmed_abstract(rt, url, lang):
    """a pubmed record as text through ncbi's e-utilities: citation, title,
    authors, abstract."""
    pmid = _PUBMED_ID.match(urlsplit(url).path).group(1)
    api = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi"
    text = (await _text(rt, api, {"db": "pubmed", "id": pmid, "rettype": "abstract", "retmode": "text"})).strip()
    # the record opens with its citation, then the title, each a paragraph
    paragraphs = [" ".join(p.split()) for p in text.split("\n\n")]
    return api_page(url, f"{api}?db=pubmed&id={pmid}&rettype=abstract", text,
                    ["read through ncbi's e-utilities: the citation and abstract, not the full paper"],
                    title=paragraphs[1] if len(paragraphs) > 1 else "", sitename="pubmed")


# -- amazon, airbnb ----------------------------------------------------------

_AMAZON_HOST = re.compile(r"^(?:www\.)?amazon\.(?:com|de|co\.uk|fr|it|es|nl|se|pl|com\.be|com\.tr|co\.jp|ca|com\.mx|"
                          r"com\.br|com\.au|in|ae|sa|sg|eg)$")
_AMAZON_ASIN = re.compile(r"/(?:dp|gp/product|gp/aw/d)/([A-Z0-9]{10})(?:[/?]|$)")
_AIRBNB_HOST = re.compile(r"^(?:www\.)?airbnb\.(?:com|[a-z]{2}|co\.[a-z]{2}|com\.[a-z]{2})$")
_AIRBNB_ROOM = re.compile(r"^/rooms/(\d+)")


def amazon_asin(url):
    """(store, asin) of an amazon product url, else None. the store is always
    https://www.amazon.<tld>/, the form the engine's session knows: a link
    without www. crashed it (found in review 2026-10-03)."""
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    found = _AMAZON_ASIN.search(parts.path) if _AMAZON_HOST.match(host) else None
    return (f"https://www.{host.removeprefix('www.')}/", found.group(1)) if found else None


def airbnb_room_url(url):
    """the room page an airbnb room url stands for, else None: the room id and
    the url's query on airbnb.com, whose rooms are the same on every airbnb
    domain. the url itself is never requested: this route reads through the
    engine's session, which fetch's vetting does not guard, and
    http://airbnb.localhost:6379/rooms/1 must not lead off the public web
    (found in review 2026-10-03)."""
    parts = urlsplit(url)
    if not _AIRBNB_HOST.match((parts.hostname or "").lower()):
        return None
    room = _AIRBNB_ROOM.match(parts.path)
    return f"{airbnb.HOME}rooms/{room.group(1)}" + (f"?{parts.query}" if parts.query else "") if room else None


async def amazon_product(rt, url, lang):
    store, asin = amazon_asin(url)
    title, text = await amazon.product(rt.http, f"{store}dp/{asin}", lang)
    if not title:
        raise ApiError("amazon showed no product: an interstitial, or the product is gone")
    return api_page(url, f"{store}dp/{asin}", text,
                    ["read through weltsuche's amazon session: price, rating, availability, bullet points, description "
                     "and details as amazon shows them to a visitor of this store"],
                    title=title, sitename=store.split("www.")[-1].strip("/"))


async def airbnb_room(rt, url, lang):
    room = airbnb_room_url(url)
    resp = await rt.http.get(airbnb.NAME, room, lang=lang, referer=airbnb.HOME)
    try:
        title, text = airbnb.room_text(resp.text)
    except ParseError as e:
        # the page's data changed shape: a route's failure, not a weltsuche bug
        raise ApiError(f"the room page's data cannot be read: {e}") from e
    if not title:
        raise ApiError("the room page carries no listing data: the room is gone, or the page changed")
    return api_page(url, room, text, ["read from the room page's own data: facts, ratings and description; "
                                      "the price for given dates is in the search results"],
                    title=title, sitename="airbnb")


# -- the table ----------------------------------------------------------------

def _path_with(*keys):
    """the path for a frontend instance with only the query `keys` it needs:
    a share link's query (reddit's share_id, instagram's igsh, x's s and t,
    utm_*) names who shared it, and it went to every public instance tried
    (review 2026-11-25)."""
    def path(parts):
        kept = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k in keys]
        return parts.path + (f"?{urlencode(kept)}" if kept else "")
    return path


def _identity(parts):
    return parts.geturl()


def _is_post(regex):
    return lambda parts: regex.match(parts.path) is not None


SITES = (
    Site("reddit", ("reddit.com",), (
        Api("reddit itself", reddit_site),
        # without show_nsfw redlib answers an nsfw post, subreddit or user
        # with its 403 landing page, which parked up to MAX_TRIES instances
        # for 6 h, and hides nsfw posts from listings (2026-10-31 copy). an
        # instance run with REDLIB_SFW_ONLY refuses them anyway
        Frontend("redlib", _path_with("sort", "t", "q", "restrict_sr", "type"), unfiltered_cookies=(("show_nsfw", "on"),)),
        Api("arctic shift archive", reddit_arctic, applies=lambda p: _reddit_post(p) is not None),
        Api("pullpush archive", reddit_pullpush, applies=lambda p: _reddit_post(p) is not None),
    )),
    Site("x", ("x.com", "twitter.com", "fixupx.com", "fxtwitter.com", "vxtwitter.com", "nitter.net"), (
        Api("fxtwitter api", x_fxtwitter, applies=lambda p: _x_status(p) is not None),
        Api("fxtwitter api v1", x_fxtwitter_status, applies=lambda p: _x_status(p) is not None),
        Api("twitter syndication api", x_syndication, applies=lambda p: _x_status(p) is not None),
        Api("vxtwitter api", x_vxtwitter, applies=lambda p: _x_status(p) is not None),
        Api("fxtwitter api", x_fxtwitter_profile, applies=lambda p: _x_profile(p) is not None),
        Api("fxtwitter search api", x_fxtwitter_search, applies=lambda p: _x_search(p) is not None),
        Frontend("nitter", _nitter_path),
        Api("twitter syndication timeline", x_syndication_profile, applies=lambda p: _x_profile(p) is not None),
    )),
    Site("youtube", ("youtube.com", "youtu.be"), (
        Api("youtube player api", youtube_player, applies=lambda p: youtube_video(p) is not None),
        Api("youtube page data", youtube_page, applies=lambda p: youtube_video(p) is None and p.path not in ("", "/")),
        Frontend("invidious", _invidious_path),
    ), words_in_text=False),
    Site("instagram", ("instagram.com",), (
        Api("instagram page data", instagram_page,
            applies=lambda p: _INSTAGRAM_POST.match(p.path) is not None or _instagram_profile(p) is not None),
        # no web_profile_info route: it answers 404 to every logged-out client (2026-11-24), and the hedge
        # in fetch._race sent that dead request beside every slow page-data read
        Load("instagram embed", _instagram_embed, applies=_is_post(_INSTAGRAM_POST), short=True,
             gone=_embed_error(".ebmMessage")),
        Frontend("kittygram", _path_with()),
    )),
    Site("tiktok", ("tiktok.com",), (
        Api("tiktok page data", tiktok_page, applies=lambda p: _tiktok_video(p) or _TIKTOK_PROFILE.match(p.path) is not None),
        Api("tiktok oembed", tiktok_oembed, applies=_tiktok_video),
    )),
    Site("threads", ("threads.net", "threads.com"), (
        Load("threads embed", _threads_embed,
             applies=lambda p: _THREADS_POST.match(p.path) is not None or _THREADS_SHORT.match(p.path) is not None, short=True,
             gone=_embed_error(".EmbedError")),
        Api("threads page data", threads_page, applies=_is_post(_THREADS_PROFILE)),
    )),
    Site("telegram", ("t.me", "telegram.me"), (
        Load("telegram embed", _telegram_embed, applies=_is_post(_TELEGRAM_POST), short=True,
             gone=_embed_error(".tgme_widget_message_error")),
        Load("telegram channel feed", lambda p: f"https://t.me/s/{_telegram_channel(p)}",
             applies=lambda p: _telegram_channel(p) is not None),
    )),
    Site("bluesky", ("bsky.app",), (
        Api("bluesky api", bluesky_thread, applies=_is_post(_BLUESKY_POST)),
        Api("bluesky api", bluesky_profile, applies=_is_post(_BLUESKY_PROFILE)),
    )),
    Site("linkedin", (), (
        Api("linkedin guest job api", linkedin_job, applies=lambda p: _linkedin_job(p) is not None),
        Api("linkedin guest job search", linkedin_jobs,
            applies=lambda p: _linkedin_search(p) and _linkedin_job(p) is None),
        Load("linkedin itself", _identity, applies=lambda p: _linkedin_job(p) is not None or _linkedin_search(p)),
    ), match=_linkedin),
    Site("quora", (), (
        Api("quora page data", quora_page, applies=lambda p: p.path.strip("/").count("/") == 0 and p.path.strip("/") != ""),
        Frontend("quetre", _path_with()),
    ), match=lambda url: re.search(r"(^|\.)quora\.com$", (urlsplit(url).hostname or "").lower()) is not None),
    Site("imdb", ("imdb.com",), (
        Api("imdb graphql api", imdb_page,
            applies=lambda p: _IMDB_TITLE.match(p.path) is not None or _IMDB_NAME.match(p.path) is not None),
        Frontend("libremdb", _path_with()),
    )),
    Site("pinterest pin", (), (
        Api("pinterest widget api", pinterest_pin),
        Load("pinterest itself", _identity),
    ), words_in_text=False, match=_pinterest),
    Site("weibo", ("weibo.com", "weibo.cn"), (
        Api("weibo mobile api", weibo_page,
            applies=lambda p: _weibo_status(p) is not None or _weibo_user(p) is not None),
    )),
    Site("bilibili", ("bilibili.com",), (
        Api("bilibili api", bilibili_video, applies=_is_post(_BILIBILI_VIDEO)),
    )),
    Site("hacker news", ("news.ycombinator.com",), (
        Api("algolia hn api", hn_page, applies=lambda p: _hn_item(p) is not None),
        Load("hacker news itself", _identity, applies=lambda p: _hn_item(p) is not None),
    )),
    Site("medium", ("medium.com",), (
        Load("medium itself", _identity, thin_is_weak=True),
        Frontend("libMedium", _path_with()),
    )),
    Site("substack", (), (
        Api("substack post api", substack_post),
        Load("substack itself", _identity),
    ), match=_substack),
    Site("stack exchange", (), (
        Api("stack exchange api", stackexchange),
    ), match=lambda url: stackexchange_target(url) is not None),
    Site("code file", (), (
        Load("raw file", lambda p: raw_file_url(p.geturl())),
    ), match=lambda url: raw_file_url(url) is not None),
    Site("github repository", (), (
        Api("github api", github_repo),
        Load("github itself", _identity),
    ), match=lambda url: _github_repo(urlsplit(url)) is not None),
    Site("github issue", (), (
        Api("github api", github_issue),
        Load("github itself", _identity),
    ), match=lambda url: _github_issue(url) is not None),
    Site("gitee", ("gitee.com",), (
        Api("gitee api", gitee_api, applies=lambda p: _gitee_parts(p) is not None),
    )),
    Site("naver blog", ("blog.naver.com",), (
        Load("naver blog mobile page", lambda p: "https://m.blog.naver.com/{}/{}".format(*_naver_blog_post(p)),
             applies=lambda p: _naver_blog_post(p) is not None),
    )),
    Site("crates.io", ("crates.io",), (
        Api("crates.io api", crates_page, applies=lambda p: _CRATE.match(p.path) is not None),
    )),
    Site("amazon product", (), (
        Api("amazon product page", amazon_product),
    ), words_in_text=False, match=lambda url: amazon_asin(url) is not None),
    Site("airbnb room", (), (
        Api("airbnb room data", airbnb_room),
    ), words_in_text=False, match=lambda url: airbnb_room_url(url) is not None),
    Site("pubmed", ("pubmed.ncbi.nlm.nih.gov",), (
        Api("ncbi e-utilities", pubmed_abstract, applies=lambda p: _PUBMED_ID.match(p.path) is not None),
    )),
    # any other server whose paths look like mastodon's (/@user, /@user/<id>):
    # its own api first, the page itself when it is no mastodon server.
    # last, so every site above keeps its own /@ paths (medium, tiktok, ...)
    Site("mastodon", (), (
        Api("mastodon api", mastodon_page),
        Load("the page itself", _identity),
    ), match=_mastodon),
)

# host prefixes that pick a variant of the same site
_VARIANTS = ("www.", "m.", "mobile.", "old.", "new.", "np.")


def _host(url):
    host = (urlsplit(url).hostname or "").lower()
    for prefix in _VARIANTS:
        if host.startswith(prefix):
            return host[len(prefix):]
    return host


def match(url):
    """the site `url` belongs to, or None."""
    host = _host(url)
    return next((s for s in SITES if (s.match(url) if s.match else host in s.hosts)), None)


def applicable(site, url):
    """the site's routes that can read this kind of url, in order."""
    parts = urlsplit(url)
    return [route for route in site.routes if route.applies(parts)]
