"""what the site modules share: requests, answers, the data a page carries for its scripts, route types."""

import html as htmllib
import math
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from urllib.parse import parse_qsl, urlencode, urlsplit

from curl_cffi.requests.exceptions import RequestException
from selectolax.parser import HTMLParser

from .. import jsonshape, net
from ..models import Page
from ..text import decode_html


# entries shown from a listing (a subreddit, a profile's posts, a channel's
# videos, a job search) and replies shown under one post
LIST_MAX = 40
REPLIES_MAX = 40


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
    # gives OSError for years past 3000 (review 2026-11-25); TypeError: a list
    # or an object as the timestamp (tests/test_fuzz.py, 2026-11-25)
    except (OverflowError, ValueError, OSError, TypeError):
        return ""


# a transcript is cut into paragraphs of about this many seconds, each opened
# with its timestamp, so a quote can be found in the video
TRANSCRIPT_PARAGRAPH_S = 30


def timed_paragraphs(cues):
    """(start seconds, text) cues as paragraphs of about TRANSCRIPT_PARAGRAPH_S
    seconds, each opened with its [m:ss]. a cue without a finite start stays
    in the paragraph before it: a start of "inf" raised OverflowError in the
    stamp (review 2026-11-25)."""
    paragraphs, current, opened = [], [], None
    for start, text in cues:
        if not math.isfinite(start):
            start = opened or 0.0
        if opened is None:
            opened = start
        elif start - opened >= TRANSCRIPT_PARAGRAPH_S:
            paragraphs.append((opened, current))
            current, opened = [], start
        current.append(text)
    if current:
        paragraphs.append((opened, current))
    return "\n".join(f"[{int(t) // 60}:{int(t) % 60:02d}] {' '.join(words)}" for t, words in paragraphs)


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
    if listing:
        if not isinstance(out, (dict, list)):
            raise ApiError(f"answered a json {type(out).__name__}, not an object")
        return out
    if not isinstance(out, dict):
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
        out = jsonshape.read(body)
    # TooDeep: json nested past the reader (200,000 [ in a row), which
    # failed as a weltsuche bug (review 2026-11-25)
    except ValueError as e:
        raise ApiError(f"http 200 but not json ({resp.headers.get('content-type') or 'no content type'})") from e
    if listing:
        if not isinstance(out, (dict, list)):
            raise ApiError(f"answered a json {type(out).__name__}, not an object")
        return out
    if not isinstance(out, dict):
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
            out.append(jsonshape.read(html[m.end():end]))
        except ValueError:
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
        value, _ = jsonshape.raw_read(html, start)
    except ValueError:
        return None  # TooDeep: nested past the json reader, as in json_scripts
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
