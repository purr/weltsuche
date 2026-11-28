"""zenn, japan's developer articles and books, through the search api its own
site uses (no login)."""

from .common import answer_shape, api_json, hits_of

NAME = "zenn"
HOME = "https://zenn.dev/"


def to_hit(article):
    user = (article.get("user") or {}).get("username", "")
    facts = [f"{article.get('liked_count', 0)} likes", (article.get("published_at") or "")[:10], f"by {user}" if user else ""]
    return {"title": article.get("title") or "", "url": "https://zenn.dev" + (article.get("path") or ""),
            "snippet": " · ".join(f for f in facts if f)}


async def search(http, query, lang, region, n):
    data = await api_json(http, NAME, "https://zenn.dev/api/search", query, lang="ja",
                          params={"q": query, "source": "articles"})
    with answer_shape():
        return hits_of(NAME, (data.get("articles") or [])[:n], to_hit)
