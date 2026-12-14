"""lemmy posts, the fediverse's reddit, through lemmy.world's search api (no
login), which holds the posts of the instances it federates with: title,
community, score, comments, date and the post's link or text. the top scored
first; `time` is lemmy's top-of-the-period sort."""

from .common import answer_shape, api_json, hits_of, iso_day, plain

NAME = "lemmy"
HOME = "https://lemmy.world/"
API = "https://lemmy.world/api/v3/search"

PARAMS = {"time": ("day", "week", "month", "year")}
SORT = {"day": "TopDay", "week": "TopWeek", "month": "TopMonth", "year": "TopYear"}


def parse(data):
    with answer_shape():
        return hits_of(NAME, data["posts"], to_hit)


def to_hit(view):
    post, counts = view.get("post") or {}, view.get("counts") or {}
    community = view.get("community") or {}
    if not isinstance(post.get("id"), int) or not post.get("name") or post.get("nsfw") or post.get("removed"):
        return None
    numbers = [f"{counts[k]:,} {word}" for k, word in (("score", "points"), ("comments", "comments"))
               if isinstance(counts.get(k), int)]
    facts = [f"c/{community.get('name')}" if community.get("name") else "", iso_day(post.get("published")), *numbers,
             post.get("url") or "", " ".join(plain(post.get("body") or "").split())[:250]]
    return {"title": post["name"], "url": f"{HOME}post/{post['id']}", "snippet": " · ".join(f for f in facts if f)}


async def search(http, query, lang, region, n, params=None):
    since = (params or {}).get("time")
    q = {"q": query, "type_": "Posts", "sort": SORT[since] if since else "TopAll", "limit": min(max(n, 20), 50)}
    return parse(await api_json(http, NAME, API, query, lang=lang, params=q))[:n]
