"""bitchute videos through the api bitchute's own search page calls (no
login): title, channel, length, views and publish date, the newest first.
the api answers json only to a request that asks for it (Accept) from
bitchute's origin; without the Accept header it sent django rest
framework's html page, and sort "relevance" was refused with http 400
(2026-12-05). no `time` filter."""

from urllib.parse import quote

from .common import answer_shape, api_json, hits_of, iso_day, plain

NAME = "bitchute"
HOME = "https://www.bitchute.com/"
API = "https://api.bitchute.com/api/beta/search/videos"
HEADERS = {"Origin": "https://www.bitchute.com", "Referer": HOME, "Accept": "application/json"}


def parse(data):
    with answer_shape():
        return hits_of(NAME, data["videos"], to_hit)


def to_hit(video):
    if not video.get("video_id") or not video.get("video_name"):
        return None
    views = video.get("view_count")
    facts = [(video.get("channel") or {}).get("channel_name") or "", iso_day(video.get("date_published")),
             video.get("duration") if isinstance(video.get("duration"), str) else "",
             f"{views:,} views" if isinstance(views, int) else "",
             " ".join(plain(video.get("description") or "").split())[:200]]
    return {"title": video["video_name"], "url": f"{HOME}video/{quote(str(video['video_id']), safe='')}/",
            "snippet": " · ".join(f for f in facts if f)}


async def search(http, query, lang, region, n, params=None):
    body = {"offset": 0, "limit": min(max(n, 20), 50), "query": query, "sensitivity_id": "normal", "sort": "new"}
    return parse(await api_json(http, NAME, API, query, lang=lang, method="POST", json_body=body,
                                headers=HEADERS))[:n]
