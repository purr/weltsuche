"""bluesky posts through the appview's searchPosts (api.bsky.app, no login):
text, author, date, likes, reposts and replies, the most engaged first.
public.api.bsky.app answered the same search with 403 (2026-12-04).
`time` keeps posts since that day."""

from urllib.parse import quote

from .common import answer_shape, api_json, hits_of, iso_day, since_date

NAME = "bluesky"
HOME = "https://bsky.app/"
API = "https://api.bsky.app/xrpc/app.bsky.feed.searchPosts"

PARAMS = {"time": ("day", "week", "month", "year")}


def parse(data):
    with answer_shape():
        return hits_of(NAME, data["posts"], to_hit)


def to_hit(post):
    author, record = post.get("author") or {}, post.get("record") or {}
    uri, handle = post.get("uri") or "", author.get("handle")
    text = " ".join(str(record.get("text") or "").split())
    if not handle or "/app.bsky.feed.post/" not in uri or not text:
        return None
    counts = [f"{post[k]:,} {word}" for k, word in (("likeCount", "likes"), ("repostCount", "reposts"),
                                                    ("replyCount", "replies")) if isinstance(post.get(k), int)]
    facts = [f"{author.get('displayName') or handle} (@{handle})", iso_day(record.get("createdAt")), *counts]
    return {"title": text[:100] + ("…" if len(text) > 100 else ""),
            "url": f"{HOME}profile/{quote(str(handle), safe='')}/post/{quote(uri.rsplit('/', 1)[1], safe='')}",
            "snippet": " · ".join(f for f in [*facts, text[:300]] if f)}


async def search(http, query, lang, region, n, params=None):
    q = {"q": query, "limit": min(max(n, 25), 100), "sort": "top"}
    since = (params or {}).get("time")
    if since:
        q["since"] = f"{since_date(since)}T00:00:00Z"
    return parse(await api_json(http, NAME, API, query, lang=lang, params=q))[:n]
