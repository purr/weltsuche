"""odysee (lbry) videos through lighthouse, the search api odysee's own page
calls (no key, no login): title, channel, length, views and release date.
nsfw claims are left out. `time` is lighthouse's release-date filter."""

from urllib.parse import quote

from .common import answer_shape, api_json, clock, hits_of, iso_day

NAME = "odysee"
HOME = "https://odysee.com/"
API = "https://lighthouse.odysee.tv/search"

PARAMS = {"time": ("day", "week", "month", "year")}
TIME_FILTER = {"day": "today", "week": "thisweek", "month": "thismonth", "year": "thisyear"}
INCLUDE = "channel,title,description,duration,release_time,view_cnt,name,claimId"


def parse(data):
    with answer_shape():
        return hits_of(NAME, data, to_hit)


def to_hit(claim):
    if not claim.get("name") or not claim.get("claimId") or not claim.get("title"):
        return None
    # odysee.com/<channel>/<name>:<claim id> and /<name>:<claim id> both
    # opened the video (2026-12-05)
    path = f"{quote(str(claim['name']), safe='')}:{quote(str(claim['claimId']), safe='')}"
    if claim.get("channel"):
        path = f"{quote(str(claim['channel']), safe='@')}/{path}"
    views = claim.get("view_cnt")
    facts = [claim.get("channel") or "", iso_day(claim.get("release_time")), clock(claim.get("duration")),
             f"{views:,} views" if isinstance(views, int) else "",
             " ".join((claim.get("description") or "").split())[:200]]
    return {"title": claim["title"], "url": f"{HOME}{path}", "snippet": " · ".join(f for f in facts if f)}


async def search(http, query, lang, region, n, params=None):
    q = {"s": query, "size": min(max(n, 20), 50), "from": 0, "mediaType": "video", "nsfw": "false",
         "include": INCLUDE}
    since = (params or {}).get("time")
    if since:
        q["time_filter"] = TIME_FILTER[since]
    return parse(await api_json(http, NAME, API, query, lang=lang, params=q, expect=list))[:n]
