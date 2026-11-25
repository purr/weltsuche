"""habr, the russian-language developer community, through its rss search
(no login). the search api its own site used, /kek/v2/articles/, answered
every query with http 400 "Bad Request Url"; the rss search answered 200
with 20 items (2026-11-24)."""

import email.utils
from urllib.parse import urlsplit, urlunsplit
from xml.etree import ElementTree

from .common import ParseError, plain, settle

NAME = "habr"
HOME = "https://habr.com/"
RSS = "https://habr.com/rss/search/"
_CREATOR = "{http://purl.org/dc/elements/1.1/}creator"


def _date(value):
    try:
        return email.utils.parsedate_to_datetime(value).date().isoformat()
    except (TypeError, ValueError):
        return ""  # an item without a readable date still names its article


def parse(xml):
    """hits of an rss search answer. each item's link carries utm_
    parameters; its guid is the bare article url."""
    try:
        channel = ElementTree.fromstring(xml).find("channel")
    except ElementTree.ParseError as e:
        raise ParseError(f"the rss search answered no xml ({e})") from e
    if channel is None:
        raise ParseError("the rss search answered xml without a channel")
    hits = []
    for item in channel.findall("item"):
        p = urlsplit((item.findtext("guid") or item.findtext("link") or "").strip())
        facts = [plain(item.findtext("description") or "")[:200], (item.findtext(_CREATOR) or "").strip(),
                 _date(item.findtext("pubDate"))]
        hits.append({"title": (item.findtext("title") or "").strip(), "url": urlunsplit((p.scheme, p.netloc, p.path, "", "")),
                     "snippet": " · ".join(f for f in facts if f)})
    return hits


async def search(http, query, lang, region, n):
    resp = await http.get(NAME, RSS, lang="ru", referer=HOME, document=False, check=False,
                          params={"q": query, "order_by": "relevance", "target_type": "posts", "hl": "ru", "fl": "ru"},
                          extra_headers={"Accept": "application/rss+xml,application/xml;q=0.9,*/*;q=0.8"})
    return settle(resp, parse, query)[:n]
