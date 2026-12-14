"""peertube videos through sepiasearch, framasoft's index of the public
peertube instances (no key, no login): title, channel and instance, length,
views, likes and publish date, each hit on its own instance. nsfw videos are
left out. `time` is the publish-date range."""

from .common import answer_shape, api_json, clock, hits_of, iso_day, since_date

NAME = "sepiasearch"
HOME = "https://sepiasearch.org/"
API = "https://sepiasearch.org/api/v1/search/videos"

PARAMS = {"time": ("day", "week", "month", "year")}


def parse(data):
    with answer_shape():
        return hits_of(NAME, data["data"], to_hit)


def to_hit(video):
    if not video.get("name") or not str(video.get("url") or "").startswith("https://"):
        return None
    channel = video.get("channel") or video.get("account") or {}
    who = f"{channel.get('displayName') or channel.get('name') or channel['host']} ({channel['host']})" if channel.get("host") else ""
    counts = [f"{video[k]:,} {k}" for k in ("views", "likes") if isinstance(video.get(k), int)]
    facts = [who, iso_day(video.get("publishedAt")), clock(video.get("duration")), *counts,
             " ".join((video.get("description") or "").split())[:200]]
    return {"title": video["name"], "url": video["url"], "snippet": " · ".join(f for f in facts if f)}


async def search(http, query, lang, region, n, params=None):
    q = {"search": query, "start": 0, "count": min(max(n, 20), 100), "sort": "-match", "nsfw": "false"}
    since = (params or {}).get("time")
    if since:
        q["startDate"] = f"{since_date(since)}T00:00:00Z"
    return parse(await api_json(http, NAME, API, query, lang=lang, params=q))[:n]
