"""niconico videos through its snapshot search api (no key, no login):
title, length, views, comments, mylists, likes and upload date, the most
viewed first, as nicovideo's own search sorts by default. the api asks for a
`_context` naming the client; any name answered (2026-12-05). `time` is the
upload-date range."""

from urllib.parse import quote

from .common import ParseError, answer_shape, api_json, clock, hits_of, iso_day, plain, since_date

NAME = "niconico"
HOME = "https://www.nicovideo.jp/"
API = "https://snapshot.search.nicovideo.jp/api/v2/snapshot/video/contents/search"

PARAMS = {"time": ("day", "week", "month", "year")}
FIELDS = "contentId,title,description,viewCounter,commentCounter,mylistCounter,likeCounter,lengthSeconds,startTime"


def parse(data):
    with answer_shape():
        meta = data.get("meta") or {}
        if meta.get("status") != 200:
            raise ParseError(f"niconico: status {meta.get('status')}: {meta.get('errorMessage', '')}")
        return hits_of(NAME, data.get("data") or [], to_hit)


def to_hit(video):
    if not video.get("contentId") or not video.get("title"):
        return None
    counts = [f"{video[k]:,} {word}" for k, word in (("viewCounter", "views"), ("commentCounter", "comments"),
                                                     ("mylistCounter", "mylists"), ("likeCounter", "likes"))
              if isinstance(video.get(k), int)]
    facts = [iso_day(video.get("startTime")), clock(video.get("lengthSeconds")), *counts,
             " ".join(plain(video.get("description") or "").split())[:200]]
    return {"title": video["title"], "url": f"{HOME}watch/{quote(str(video['contentId']), safe='')}",
            "snippet": " · ".join(f for f in facts if f)}


async def search(http, query, lang, region, n, params=None):
    q = {"q": query, "targets": "title,description,tags", "fields": FIELDS, "_sort": "-viewCounter",
         "_limit": min(max(n, 20), 100), "_context": "web"}
    since = (params or {}).get("time")
    if since:
        q["filters[startTime][gte]"] = f"{since_date(since)}T00:00:00+00:00"
    return parse(await api_json(http, NAME, API, query, lang="ja", params=q))[:n]
