"""zenn, japan's developer articles and books, through the search api its own
site uses (no login)."""

from .common import answer_shape, api_json, hits_of

NAME = "zenn"
HOME = "https://zenn.dev/"


def to_hit(article):
    user = (article.get("user") or {}).get("username", "")
    facts = [f"{article.get('liked_count', 0)} likes", (article.get("published_at") or "")[:10], f"by {user}" if user else ""]
    # the path read strictly: an article without it was a hit linking zenn's front page (test 2026-11-28)
    return {"title": article.get("title") or "", "url": "https://zenn.dev" + article["path"],
            "snippet": " · ".join(f for f in facts if f)}


async def search(http, query, lang, region, n):
    data = await api_json(http, NAME, "https://zenn.dev/api/search", query, lang="ja",
                          params={"q": query, "source": "articles"})
    with answer_shape():
        # read strictly: an empty answer has its articles list too (seen 2026-11-28), so
        # one without it is drift, not "no results"
        return hits_of(NAME, data["articles"][:n], to_hit)
