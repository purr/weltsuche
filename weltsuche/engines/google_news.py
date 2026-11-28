"""google news through its rss search (no login): up to 100 articles of the
language and country edition, each with its publisher and date. `time` goes
into the query as google's own when: operator, which the feed honours (a
when:7d search gave only articles of the last 7 days, when:1y reached back
11 months, 2026-11-26).

an article's link is a news.google.com redirect: it opens in a browser, but
a plain client gets http 503 for it (2026-11-26), so the snippet names the
publisher's site too. fetch reads such a link as the publisher's page
(publisher_url): the link's id is no longer a base64 of the address (the
ids of 2026-11 hold an "AU_yqL" token), so it is google's own decoding, as
the news page's script does it: the article page under /rss/articles/ gives
a signature and a timestamp, batchexecute (Fbv4je) answers with the url."""

import json
import re
from urllib.parse import parse_qsl, quote, urlsplit
from xml.etree import ElementTree

from .. import net
from .common import ParseError, rss_date, settle

NAME = "google_news"
HOME = "https://news.google.com/"
URL = "https://news.google.com/rss/search"

# chrome's fingerprint got google's 503 "sorry" page twice in a row, while
# firefox and safari got the feed (2026-11-26): firefox first, the other
# profiles after it on a wall
PROFILE = "firefox"

PARAMS = {"time": ("day", "week", "month", "year")}
# when:1m found nothing; when:31d a month back (2026-11-26)
WHEN = {"day": "1d", "week": "7d", "month": "31d", "year": "1y"}

# editions whose language google writes with the country (it redirects
# hl=en&gl=US to hl=en-US and zh with CN to zh-CN, ceid CN:zh-Hans); asked
# that way, no redirect costs a second request
_HL = {"en": "en-{CC}", "zh": "zh-{CC}"}
_CEID_LANG = {"zh": {"CN": "zh-Hans", "SG": "zh-Hans", "TW": "zh-Hant", "HK": "zh-Hant"}}


# what the decoding reads and asks, as googlenewsdecoder 0.2.2 (MIT) does
ARTICLE_URL = "https://news.google.com/rss/articles/{id}"
BATCHEXECUTE = "https://news.google.com/_/DotsSplashUi/data/batchexecute"
_SIGNATURE = re.compile(r'data-n-a-sg="([^"]+)"')
_TIMESTAMP = re.compile(r'data-n-a-ts="([^"]+)"')
_CONTEXT = [["X", "X", ["X", "X"], None, None, 1, 1, "US:en", None, 1, None, None, None, None, None, 0, 1],
            "X", "X", 1, [1, 1, 1], 1, 1, None, 0, 0, None, 0]
_EDITION_KEYS = ("hl", "gl", "ceid")


class NotDecoded(Exception):
    """google news did not give the publisher's address for a link."""


def article_id(url):
    """the article id of a news.google.com /rss/articles/, /articles/ or
    /read/ link, else ""."""
    parts = urlsplit(url or "")
    path = parts.path.rstrip("/").split("/")
    if (parts.hostname or "").lower() == "news.google.com" and len(path) > 1 and path[-2] in ("articles", "read"):
        return path[-1]
    return ""


def signature(html):
    """(signature, timestamp) the article page carries, or None."""
    sg, ts = _SIGNATURE.search(html or ""), _TIMESTAMP.search(html or "")
    return (sg.group(1), ts.group(1)) if sg and ts else None


def batch_body(art_id, sig, ts):
    inner = ["garturlreq", _CONTEXT, art_id, int(ts) if ts.isdigit() else ts, sig]
    envelope = [[["Fbv4je", json.dumps(inner, separators=(",", ":")), None, "generic"]]]
    return f"f.req={quote(json.dumps(envelope, separators=(',', ':')))}"


def batch_url(text):
    """the publisher's url in a batchexecute answer, or ""."""
    body = (text or "").lstrip()
    if body.startswith(")]}'"):
        body = body[4:].lstrip()
    try:
        rows = json.loads(body)
    except ValueError:
        return ""
    for row in rows if isinstance(rows, list) else ():
        if isinstance(row, list) and len(row) >= 3 and row[0] == "wrb.fr" and isinstance(row[2], str):
            try:
                payload = json.loads(row[2])
            except ValueError:
                continue
            if isinstance(payload, list) and len(payload) > 1 and payload[0] == "garturlres":
                return payload[1] if isinstance(payload[1], str) else ""
    return ""


async def publisher_url(http, url, lang):
    """the publisher's address behind a google news link: two requests in
    the engine's session. NotDecoded says what was missing."""
    art = article_id(url)
    if not art:
        raise NotDecoded("not a google news article link")
    asked = {k: v for k, v in parse_qsl(urlsplit(url).query) if k in _EDITION_KEYS}
    page = await http.get(NAME, ARTICLE_URL.format(id=art), lang=lang, referer=HOME, check=False, prefer=PROFILE,
                          params={"hl": "en-US", "gl": "US", "ceid": "US:en", **asked})
    net.classify(page)
    found = signature(page.text)
    if found is None:
        raise NotDecoded(f"the article page (http {page.status_code}) carries no signature to decode the link with")
    resp = await http.post(NAME, BATCHEXECUTE, lang=lang, referer=HOME, document=False, check=False, spaced=False,
                           prefer=PROFILE, data=batch_body(art, *found),
                           extra_headers={"Content-Type": "application/x-www-form-urlencoded;charset=UTF-8"})
    net.classify(resp)
    target = batch_url(resp.text)
    if not target.startswith(("https://", "http://")):
        raise NotDecoded(f"batchexecute (http {resp.status_code}) gave no address for the link")
    return target


def edition(lang, region):
    """hl, gl and ceid for google's edition of `lang` in `region`; hl alone
    when no region is known, and google picks the country."""
    cc = (region or "").upper()
    if not cc:
        return {"hl": lang}
    hl = _HL.get(lang, lang).format(CC=cc)
    return {"hl": hl, "gl": cc, "ceid": f"{cc}:{_CEID_LANG.get(lang, {}).get(cc, lang)}"}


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
        source = item.find("source")
        publisher = (source.text or "").strip() if source is not None else ""
        title = " ".join((item.findtext("title") or "").split())
        # google appends " - <publisher>" to every title
        if publisher and title.endswith(f" - {publisher}"):
            title = title[: -len(publisher) - 3]
        site = source.get("url", "") if source is not None else ""
        facts = [f"{publisher} ({site})" if site else publisher, rss_date(item.findtext("pubDate"))]
        hits.append({"title": title, "url": (item.findtext("link") or "").strip(),
                     "snippet": " · ".join(f for f in facts if f)})
    return hits


async def search(http, query, lang, region, n, params=None):
    since = (params or {}).get("time")
    q = f"{query} when:{WHEN[since]}" if since else query
    resp = await http.get(NAME, URL, lang=lang, referer=HOME, document=False, check=False,
                          prefer=PROFILE, params={"q": q, **edition(lang, region)})
    # settle: a refusal page served with http 200 is judged by its words, and
    # one that does not parse keeps its text for the status; parsed here it
    # read as markup drift and rested nothing (review 2026-11-27)
    return settle(resp, parse, query)[:n]
