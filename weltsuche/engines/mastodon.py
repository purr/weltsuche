"""mastodon posts under a hashtag, through mastodon.social's public tag
timeline (no login), which holds the posts of the servers it federates with:
text, author, date, boosts and favourites, the newest first. mastodon's full
text search of posts answers a logged-out client with nothing ("statuses":
[] for "raspberry pi", 2026-12-05), so the query's words become one hashtag:
"raspberry pi" is #raspberrypi. no `time` filter."""

import unicodedata

from .common import QueryError, answer_shape, api_json, hits_of, iso_day, plain

NAME = "mastodon"
HOME = "https://mastodon.social/"
API = "https://mastodon.social/api/v1/timelines/tag/{}"


def hashtag(query):
    """the query's letters, digits and combining marks as one hashtag, any
    script: python's \\w drops the vowel signs of devanagari and arabic's
    diacritics ("हिन्दी" became "हनद"), which mastodon's tags keep."""
    return "".join(c for c in query.lstrip("#") if c.isalnum() or unicodedata.category(c)[0] == "M").lower()


def parse(data):
    with answer_shape():
        return hits_of(NAME, data, to_hit)


def to_hit(status):
    account = status.get("account") or {}
    url, text = status.get("url"), " ".join(plain(status.get("content") or "").split())
    if not isinstance(url, str) or not url.startswith("https://") or not text or status.get("sensitive"):
        return None
    counts = [f"{status[k]:,} {word}" for k, word in (("favourites_count", "favourites"), ("reblogs_count", "boosts"),
                                                      ("replies_count", "replies")) if isinstance(status.get(k), int)]
    facts = [f"{account.get('display_name') or account.get('acct')} (@{account.get('acct')})" if account.get("acct")
             else "", iso_day(status.get("created_at")), *counts]
    return {"title": text[:100] + ("…" if len(text) > 100 else ""), "url": url,
            "snippet": " · ".join(f for f in [*facts, text[:300]] if f)}


async def search(http, query, lang, region, n, params=None):
    tag = hashtag(query)
    if not tag:
        raise QueryError("mastodon searches a hashtag: the query has no letters or digits for one")
    data = await api_json(http, NAME, API.format(tag), query, lang=lang, params={"limit": min(max(n, 20), 40)},
                          expect=list)
    return parse(data)[:n]
