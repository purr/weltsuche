"""bilibili videos through the search api bilibili's own search page calls
(no login, no signature): title, uploader, duration, plays and upload date.
the api answers a session that opened www.bilibili.com first (its buvid3
cookie) and sends search.bilibili.com as the referer; asked cold it answered
http 412 (2026-10-03), warmed up it answered with results (2026-11-26).
`time` is the api's upload-date range."""

import time as _time
from datetime import datetime, timezone

from .. import net
from .common import ParseError, SINCE_DAYS, answer_shape, decode_json, hits_of, plain

NAME = "bilibili"
HOME = "https://www.bilibili.com/"
API = "https://api.bilibili.com/x/web-interface/search/type"
REFERER = "https://search.bilibili.com/"

PARAMS = {"time": ("day", "week", "month", "year")}

# bilibili's codes for a session its risk control refuses for a while (-412
# request intercepted, -352 risk check failed) and for too many requests
# (-799, and -509 over the limit), from its published error codes. read as
# drift they rested nothing, and the next search walked into the same refusal
# (review 2026-11-27)
_REFUSED = (-412, -352)
_TOO_MANY = (-799, -509)


def parse(data):
    with answer_shape():
        code = data.get("code")
        if code != 0:
            said = f"code {code}, {data.get('message', '')}"
            if code in _REFUSED:
                raise net.Blocked(f"bilibili: risk control ({said})")
            if code in _TOO_MANY:
                raise net.RateLimited(f"bilibili: too many requests ({said})")
            raise ParseError(f"bilibili: code {code}: {data.get('message', '')}")
        return hits_of(NAME, (data.get("data") or {}).get("result") or [], to_hit)


def to_hit(video):
    if video.get("type") != "video" or not video.get("bvid"):
        return None
    facts = [video.get("author") or "", duration(video.get("duration") or ""),
             f"{video['play']:,} plays" if isinstance(video.get("play"), int) else "", _date(video.get("pubdate")),
             " ".join((video.get("description") or "").split())[:200]]
    return {"title": plain(video.get("title") or ""), "url": f"{HOME}video/{video['bvid']}",
            "snippet": " · ".join(f for f in facts if f)}


def duration(value):
    """bilibili's "31:4" as 31:04: it leaves the seconds unpadded."""
    minutes, sep, seconds = value.rpartition(":")
    return f"{minutes}:{seconds.zfill(2)}" if sep and seconds.isdigit() else value


def _date(epoch):
    if not isinstance(epoch, int) or epoch <= 0:
        return ""
    try:
        return f"{datetime.fromtimestamp(epoch, timezone.utc):%Y-%m-%d}"
    # a pubdate past what the platform can date (windows: past the year 3000,
    # OSError; 10**20, OverflowError) failed the whole search as a weltsuche bug
    except (OverflowError, ValueError, OSError):
        return ""


async def search(http, query, lang, region, n, params=None):
    # the warm-up is remembered per session for WARM_UP_EVERY_S: one front
    # page per session, not per search
    await http.warm_up(NAME, HOME, "zh")
    q = {"search_type": "video", "keyword": query, "page": 1, "page_size": max(n, 20)}
    since = (params or {}).get("time")
    if since:
        now = int(_time.time())
        q.update(pubtime_begin_s=now - SINCE_DAYS[since] * 86400, pubtime_end_s=now)
    resp = await http.get(NAME, API, lang="zh", referer=REFERER, document=False, check=False, params=q)
    if resp.status_code == 412:
        # how bilibili's risk control refuses a cold or distrusted session
        # (2026-10-03): as a plain 4xx it read as "its interface has likely
        # changed" and rested nothing (review 2026-11-27)
        raise net.Blocked(f"bilibili: risk control (http 412 from {net.brief_url(resp.url)})")
    net.classify(resp, query, markers=False)
    return parse(decode_json(resp, query))[:n]
