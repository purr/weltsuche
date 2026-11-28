"""x: the fxtwitter and vxtwitter apis, twitter's syndication api and timeline, nitter's paths."""

import math
import re
from urllib.parse import parse_qs, quote, unquote, urlencode, urlsplit

from curl_cffi.requests.exceptions import RequestException

from .. import net
from ..engines.common import answer_shape
from .common import REPLIES_MAX, ApiError, _html, _int, _iso, _js_value, _json, _line, _n, _path_with, api_page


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


# an answer of another shape than the api documents is the route's ApiError
# (tests/test_fuzz.py, 2026-11-25)
@answer_shape(ApiError)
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


# an answer of another shape than the api documents is the route's ApiError
# (tests/test_fuzz.py, 2026-11-25)
@answer_shape(ApiError)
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
