"""tiktok videos through the api tiktok's /discover/<keyword> pages call
(no login, no cookie, no signature): caption, author, date, length, plays,
likes and comments. tiktok's own search api answers a logged-out client
with an empty body, and its signed calls (X-Bogus, X-Gnarly) are out of
reach (2026-12-04).

the api searches tiktok's own keywords, the ones it builds discover pages
for: the query goes as that page's slug, its words joined by "-"
("sauerteig", "leaky-faucet", "how-to-fix-a-leaky-faucet" answered). a
keyword tiktok has no page for answers status 4 with "server is currently
unavailable" ("东京-拉面", 2026-12-04): a QueryError that names the cause.
tiktok's search box suggestions (/api/search/general/preview/, unsigned)
were no way out: for "beste ramen in tokio mit kindern" the ones with a page
were "wenn er gut mit kindern umgehen kann" and "bestes instant ramen
rezept" (2026-12-04). a web search with site:tiktok.com finds such videos."""

from urllib.parse import quote

from .common import ParseError, QueryError, answer_shape, api_json, clock, epoch_date, hits_of

NAME = "tiktok"
HOME = "https://www.tiktok.com/"
API = "https://www.tiktok.com/api/seo/kap/video_list/"

# what the discover page sends besides the keyword; without app_name,
# channel and trafficType the api answered status 5, invalid parameters
# (2026-12-04). 30 a page answered; more was not tried
FIXED = {"aid": "1988", "appId": "1233", "app_name": "tiktok_web", "channel": "tiktok_web", "trafficType": "0",
         "pageType": "7", "device_platform": "web_pc"}
MAX_PAGES = 3
PAGE = 30
# tiktok's status for a keyword it has no discover page for
NO_KEYWORD_PAGE = 4


def keyword(query):
    return "-".join(query.split())


def parse(data, query=""):
    with answer_shape():
        status = data.get("status_code")
        if status == NO_KEYWORD_PAGE:
            raise QueryError(f"tiktok has no keyword page for {keyword(query)!r}: it searches its own keywords "
                             "(one to a few words), so a shorter query may find one; a web search with "
                             "site:tiktok.com finds videos for a longer one")
        if status != 0:
            raise ParseError(f"tiktok: status {status}: {data.get('status_msg', '')}")
        return hits_of(NAME, data.get("videoList") or [], to_hit), bool(data.get("hasMore"))


def to_hit(video):
    author = video.get("author") or {}
    if not video.get("id") or not author.get("uniqueId"):
        return None
    caption = " ".join((video.get("desc") or "").split())
    stats = video.get("stats") or {}
    seconds = (video.get("video") or {}).get("duration")
    facts = [f"{author.get('nickname') or author['uniqueId']} (@{author['uniqueId']})", epoch_date(video.get("createTime")),
             clock(seconds),
             *(f"{stats[k]:,} {word}" for k, word in (("playCount", "plays"), ("diggCount", "likes"),
                                                     ("commentCount", "comments")) if isinstance(stats.get(k), int))]
    return {"title": _title(caption) or f"@{author['uniqueId']} on tiktok",
            "url": f"{HOME}@{quote(str(author['uniqueId']), safe='')}/video/{quote(str(video['id']), safe='')}",
            "snippet": " · ".join(f for f in [*facts, caption[:300]] if f)}


def _title(caption):
    """the caption's words before its hashtags, cut at 100 characters."""
    words = []
    for w in caption.split():
        if w.startswith("#") and words:
            break
        words.append(w)
    title = " ".join(words)
    return title if len(title) <= 100 else title[:99].rsplit(" ", 1)[0] + " …"


async def search(http, query, lang, region, n, params=None):
    hits, offset = {}, 0
    # at most MAX_PAGES requests, the later ones unspaced: a page that kept adding one video asked on for each
    while len(hits) < n and offset < PAGE * MAX_PAGES:
        q = {**FIXED, "keyword": keyword(query), "count": PAGE, "offset": offset, "app_language": lang,
             "region": (region or "").upper()}
        found, more = parse(await api_json(http, NAME, API, query, lang=lang, params=q, spaced=not offset), query)
        # the next page repeated videos of the one before (2026-12-04)
        new = {h["url"]: h for h in found if h["url"] not in hits}
        hits.update(new)
        offset += PAGE
        if not more or not new:
            break
    return list(hits.values())[:n]
