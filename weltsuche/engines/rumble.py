"""rumble videos from its search page (no login): title, channel, upload
date, length and views. the page answered a browser fingerprint with its
results (2026-12-05). `time` is the page's upload-date filter."""

from urllib.parse import urljoin, urlsplit

from selectolax.parser import HTMLParser

from .common import ParseError, iso_day, settle, text

NAME = "rumble"
HOME = "https://rumble.com/"
URL = "https://rumble.com/search/video"

PARAMS = {"time": ("day", "week", "month", "year")}
DATE = {"day": "today", "week": "this-week", "month": "this-month", "year": "this-year"}


def parse(html):
    hits = []
    for entry in HTMLParser(html).css("li.video-listing-entry"):
        link, title = entry.css_first("a.video-item--a"), entry.css_first(".video-item--title")
        href = (link.attributes.get("href") or "") if link else ""
        if not href or title is None:
            continue
        # the link carries rumble's tracking query (e9s, sci): the video is the path
        url = urljoin(HOME, urlsplit(href).path)
        when, length = entry.css_first("time"), entry.css_first(".video-item--duration")
        views = entry.css_first(".video-item--views")
        facts = [_channel(entry), iso_day(when.attributes.get("datetime")) if when else "",
                 (length.attributes.get("data-value") or "") if length else "",
                 f"{text(views)} views" if views and text(views) else ""]
        hits.append({"title": text(title), "url": url, "snippet": " · ".join(f for f in facts if f)})
    if not hits and "video-listing-entry" not in html and len(html) > 100_000:
        raise ParseError("no li.video-listing-entry on a full page")
    return hits


def _channel(entry):
    """the channel's name, "(verified)" after it for rumble's badge: an svg
    in the name's element whose <title> "Verified" read as part of the name."""
    by = entry.css_first(".video-item--by .ellipsis-1")
    if by is None:
        return ""
    badge = by.css_first("svg")
    if badge is not None:
        badge.decompose()
    return f"{text(by)}{' (verified)' if badge is not None else ''}"


async def search(http, query, lang, region, n, params=None):
    q = {"q": query}
    since = (params or {}).get("time")
    if since:
        q["date"] = DATE[since]
    resp = await http.get(NAME, URL, lang=lang, referer=HOME, params=q, check=False)
    return settle(resp, parse, query)[:n]
