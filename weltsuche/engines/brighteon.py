"""brighteon videos through the search api its own page calls (no login):
title, channel, length, views and upload date. the api fills its page of 60
with videos that do not match: "zzqxqzzq nothing" answered 60 videos and a
count of 10,000 (2026-12-05), and it matches any one word: "raspberry pi"
answered raspberry cookies and cheesecake. so a hit is kept only when its
title, description or tags show every word of the query, the two-letter
ones too (but to, of, in and the like). no `time` filter."""

from urllib.parse import quote

from .common import answer_shape, api_json, hits_of, iso_day, plain, query_tokens, tokens_shown

NAME = "brighteon"
HOME = "https://www.brighteon.com/"
API = "https://www.brighteon.com/api-v3/search"


# two-letter words a title leaves out: "how to fix car door" found nothing for "Fix a car door"
SHORT_STOP = frozenset("to of in on is it at by an or be do as if so up we im zu am um an de la le en el et da di".split())


def parse(data, query=""):
    tokens = query_tokens(query) | {w for w in query.lower().split()
                                    if len(w) == 2 and w.isalnum() and w not in SHORT_STOP}

    def matched(video):
        # judged per entry: a filter over the list failed the whole answer on one entry that is no object
        if not isinstance(video, dict) or tokens_shown(tokens, _matched_text(video)) < len(tokens):
            return None
        return to_hit(video)

    with answer_shape():
        return hits_of(NAME, data["videos"], matched)


def _matched_text(video):
    tags = " ".join(t for t in video.get("tags") or [] if isinstance(t, str))
    return f"{video.get('title') or ''} {plain(video.get('description') or '')} {tags}".lower()


def to_hit(video):
    if not video.get("id") or not video.get("title"):
        return None
    info = video.get("addInfo") or {}
    views = video.get("videoView")
    facts = [info.get("channelName") or "", iso_day(video.get("createdAt")),
             info.get("duration") if isinstance(info.get("duration"), str) else "",
             f"{views:,} views" if isinstance(views, int) else "",
             " ".join(plain(video.get("description") or "").split())[:200]]
    return {"title": video["title"], "url": f"{HOME}{quote(str(video['id']), safe='')}", "snippet": " · ".join(f for f in facts if f)}


async def search(http, query, lang, region, n, params=None):
    data = await api_json(http, NAME, API, query, lang=lang, params={"query": query, "page": 1, "type": "videos"})
    return parse(data, query)[:n]
