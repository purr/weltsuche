"""tagesschau and the ard's regional broadcasters through the search api of
the tagesschau app (no login; tagesschau.api.bund.dev documents it): the
stories and videos of the last 30 days that mention the query. a story's
hit is its broadcaster's own page (tagesschau.de, swr.de, rbb24.de ...)
with the kicker, the first sentence and the date; a video's is its page on
tagesschau.de, the snippet naming its mp4 or hls stream, which a
transcriber reads.

the api reaches back 30 days (its documented query holds
dateTime_dt:[NOW-30DAY TO NOW]; the oldest of four hits for "Merkel" was 29
days old, 2026-11-28) and has no date filter: `time` day and week are
applied to the hits, month and year cover its whole window. a page holds at
most 30 results (pageSize 1-30, its documentation). videos were 22 of 30
for "Bundestag" (2026-11-28), so the stories, whose pages are text to read,
come first."""

from datetime import datetime, timezone

from .common import answer_shape, api_json, hits_of, since_date

NAME = "tagesschau"
HOME = "https://www.tagesschau.de/"
API = "https://www.tagesschau.de/api2u/search/"
# the page of a video the api gives no web address for, as searxng's
# tagesschau engine builds it; it opened for a national and a regional
# video (2026-11-28)
VIDEO_PAGE = "https://www.tagesschau.de/multimedia/video/{id}.html"
PAGE = 30

PARAMS = {"time": ("day", "week", "month", "year")}
# the api matches the whole article text, which a hit shows only the start of
HIDDEN_MATCHES = True

# a video's progressive mp4 files, smallest first: a transcript needs the
# sound only. a regional video had its hls playlist alone (2026-11-28)
_STREAMS = ("h264s", "h264m", "h264l", "h264xl")
_PLAYLIST = "adaptivestreaming"


def _when(value):
    """the api's local time ("2026-11-26T10:22:00.000+01:00") in utc."""
    when = datetime.fromisoformat(value)
    return when.astimezone(timezone.utc) if when.tzinfo else when.replace(tzinfo=timezone.utc)


def to_hit(item, since=None):
    when = _when(item["date"])
    if since is not None and when.date() < since:
        return None
    stamp = f"{when:%Y-%m-%d %H:%M} UTC"
    if item.get("type") == "video":
        streams = item.get("streams") or {}
        mp4 = next((streams[k] for k in _STREAMS if streams.get(k)), "")
        stream = f"mp4 {mp4}" if mp4 else f"stream {streams[_PLAYLIST]}" if streams.get(_PLAYLIST) else ""
        facts, url = ["video", stamp, stream], VIDEO_PAGE.format(id=item["sophoraId"])
    else:
        facts = [item.get("topline") or "", item.get("firstSentence") or "", stamp]
        url = item.get("shareURL") or item.get("detailsweb") or ""
    return {"title": item["title"], "url": url, "snippet": " · ".join(f for f in facts if f)}


def parse(data, since=None):
    """the hits of a search answer, stories before videos, each group in the
    api's order (newest first); those older than `since` (a date) left out."""
    with answer_shape():
        # read strictly: an empty answer has its searchResults list too (seen
        # 2026-11-28), so one without it is drift, not "no results"
        items = data["searchResults"]
        # stories first: a story's page is text to read, a video needs a transcript
        ordered = sorted(items, key=lambda item: isinstance(item, dict) and item.get("type") == "video")
    return hits_of(NAME, ordered, lambda item: to_hit(item, since))


async def search(http, query, lang, region, n, params=None):
    since = (params or {}).get("time")
    data = await api_json(http, NAME, API, query, lang=lang,
                          params={"searchText": query, "pageSize": PAGE, "resultPage": 0})
    return parse(data, since_date(since) if since in ("day", "week") else None)[:n]
