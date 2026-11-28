"""bing news through its rss output (no login), in the language and market
asked. `time` is bing's news interval filter, which the feed honours (a
past-24-hours search held only articles of the last day, 2026-11-26); bing
news has no year interval."""

from urllib.parse import parse_qs, urlsplit
from xml.etree import ElementTree

from .common import ParseError, plain, rss_date, settle

NAME = "bing_news"
HOME = "https://www.bing.com/news"
URL = "https://www.bing.com/news/search"

# bing's qft=interval="N": 7 the last 24 hours, 8 the last 7 days, 9 the last 30
INTERVALS = {"day": "7", "week": "8", "month": "9"}
PARAMS = {"time": ("day", "week", "month", "year")}
UNAPPLIED = {"time": ("year",)}


def unwrap(link):
    """the article's own address from bing's apiclick.aspx?...&url=<it>."""
    parts = urlsplit(link)
    if parts.path.endswith("/apiclick.aspx"):
        return parse_qs(parts.query).get("url", [link])[0]
    return link


def parse(xml):
    try:
        root = ElementTree.fromstring(xml)
    except ElementTree.ParseError as e:
        raise ParseError(f"not an rss feed: {e}") from e
    channel = root.find("channel")
    if channel is None:
        raise ParseError("an rss answer without a channel")
    hits = []
    for item in channel.findall("item"):
        # the namespace is the feed's own search url; matched by local name
        source = next((el.text or "" for el in item if el.tag.endswith("}Source")), "")
        title = " ".join((item.findtext("title") or "").split())
        description = plain(item.findtext("description") or "")
        # a video's description is often its title again, cut with "..."
        facts = [description if not description.startswith(title) else "", source.strip(),
                 rss_date(item.findtext("pubDate"))]
        hits.append({"title": title,
                     "url": unwrap((item.findtext("link") or "").strip()),
                     "snippet": " · ".join(f for f in facts if f)})
    return hits


async def search(http, query, lang, region, n, params=None):
    q = {"q": query, "format": "rss", "setlang": lang}
    if region:
        q["cc"] = region.upper()
    since = (params or {}).get("time")
    if since:
        q["qft"] = f'interval="{INTERVALS[since]}"'
    resp = await http.get(NAME, URL, lang=lang, referer=HOME, document=False, check=False, params=q)
    # settle: a refusal page served with http 200 is judged by its words, and
    # one that does not parse keeps its text for the status; parsed here it
    # read as markup drift and rested nothing (review 2026-11-27)
    return settle(resp, parse, query)[:n]
