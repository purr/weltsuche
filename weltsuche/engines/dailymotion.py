"""dailymotion videos through its public data api (no key, no login):
title, uploader, length, views and upload date, by relevance. `time` is
the upload-date range (created_after, a unix time)."""

import time as _time
from urllib.parse import quote

from .common import SINCE_DAYS, answer_shape, api_json, clock, epoch_date, hits_of, plain

NAME = "dailymotion"
HOME = "https://www.dailymotion.com/"
API = "https://api.dailymotion.com/videos"

PARAMS = {"time": ("day", "week", "month", "year")}
FIELDS = "id,title,description,owner.screenname,duration,views_total,created_time,url"


def parse(data):
    with answer_shape():
        return hits_of(NAME, data["list"], to_hit)


def to_hit(video):
    if not video.get("id") or not video.get("title"):
        return None
    views = video.get("views_total")
    facts = [video.get("owner.screenname") or "", epoch_date(video.get("created_time")), clock(video.get("duration")),
             f"{views:,} views" if isinstance(views, int) else "",
             " ".join(plain(video.get("description") or "").split())[:200]]
    url = video.get("url")
    # an address off dailymotion, or no address, gives the video's own page
    url = url if isinstance(url, str) and url.startswith(HOME) else f"{HOME}video/{quote(str(video['id']), safe='')}"
    return {"title": video["title"], "url": url,
            "snippet": " · ".join(f for f in facts if f)}


async def search(http, query, lang, region, n, params=None):
    q = {"search": query, "fields": FIELDS, "sort": "relevance", "limit": min(max(n, 20), 100)}
    since = (params or {}).get("time")
    if since:
        q["created_after"] = int(_time.time()) - SINCE_DAYS[since] * 86400
    return parse(await api_json(http, NAME, API, query, lang=lang, params=q))[:n]
