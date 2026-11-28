"""bluesky: its public api for a post with its replies and a profile with its latest posts."""

import re
from urllib.parse import urlsplit

from curl_cffi.requests.exceptions import RequestException

from .. import net
from ..engines.common import answer_shape
from .common import ApiError, _json, _line, _n, api_page


BLUESKY_REPLY_DEPTH = 6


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


# an answer of another shape than the api documents is the route's ApiError
# (tests/test_fuzz.py, 2026-11-25)
@answer_shape(ApiError)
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
