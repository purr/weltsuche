"""youtube videos through innertube's search, the api youtube's own web page
calls (no key, no login): title, channel, duration, views and the upload
age youtube writes ("vor 2 Jahren"), in the language and country asked.
`time` is youtube's upload-date filter.

the web client is the one whose answer carries videoRenderer items with all
of these; sites/youtube.py talks to the player api as the android client,
whose search answer is shaped differently."""

import base64

from .. import net
from .common import ParseError, answer_shape, decode_json, hits_of

NAME = "youtube"
HOME = "https://www.youtube.com/"
API = "https://www.youtube.com/youtubei/v1/search?prettyPrint=false"

# a web client version built 2025-11-20 (the date in it); youtube's search api
# answered it on 2026-11-26. a current one is the INNERTUBE_CLIENT_VERSION of
# any youtube page (its ytcfg)
WEB_CLIENT = {"clientName": "WEB", "clientVersion": "2.20251120.01.00"}

# countries youtube has no edition for: asked with gl=CN it answered every
# search with its "出了点问题" (something went wrong) card and no video, and
# without a gl with videos (2026-11-26)
NO_EDITION = {"cn"}

PARAMS = {"time": ("day", "week", "month", "year")}
# youtube's filter message (field 2 of the search params): field 1 the
# upload date (2 today, 3 this week, 4 this month, 5 this year), field 2
# the kind of result, 1 for videos
UPLOAD_DATE = {"day": 2, "week": 3, "month": 4, "year": 5}


def search_params(since=None):
    """the base64 `params` of a video search, with an upload-date filter."""
    filters = (bytes((0x08, UPLOAD_DATE[since])) if since else b"") + bytes((0x10, 0x01))
    return base64.b64encode(bytes((0x12, len(filters))) + filters).decode()


def _text(value):
    """innertube's text: {"simpleText": ...} or {"runs": [{"text": ...}]}."""
    value = value or {}
    raw = value.get("simpleText") or "".join(r.get("text", "") for r in value.get("runs") or [])
    # descriptions end in a no-break space and "..."
    return " ".join(raw.split())


def parse(data):
    try:
        sections = data["contents"]["twoColumnSearchResultsRenderer"]["primaryContents"]["sectionListRenderer"]["contents"]
    except (KeyError, TypeError):
        raise ParseError("no twoColumnSearchResultsRenderer section list in the answer") from None
    with answer_shape():
        items = [item for section in sections for item in (section.get("itemSectionRenderer") or {}).get("contents") or []]
        return hits_of(NAME, items, to_hit)


def to_hit(item):
    video = item.get("videoRenderer")
    if not video or not video.get("videoId"):
        return None
    snippets = video.get("detailedMetadataSnippets") or [{}]
    # a live stream has no length; its view count says "watching"
    facts = [_text(video.get("ownerText") or video.get("longBylineText")), _text(video.get("lengthText")),
             _text(video.get("viewCountText")), _text(video.get("publishedTimeText")),
             _text(snippets[0].get("snippetText"))]
    return {"title": _text(video.get("title")), "url": f"{HOME}watch?v={video['videoId']}",
            "snippet": " · ".join(f for f in facts if f)}


async def search(http, query, lang, region, n, params=None):
    country = {"gl": region.upper()} if region and region not in NO_EDITION else {}
    client = {**WEB_CLIENT, "hl": lang, **country}
    body = {"context": {"client": client}, "query": query, "params": search_params((params or {}).get("time"))}
    resp = await http.post(NAME, API, lang=lang, referer=HOME, document=False, check=False, json_body=body)
    net.classify(resp, query, markers=False)
    return parse(decode_json(resp, query))[:n]
