"""v2ex, the chinese forum where developers show what they built, through
sov2ex, the public search engine the community runs for it (no login)."""

from .common import answer_shape, api_json, hits_of

NAME = "v2ex"
HOME = "https://www.v2ex.com/"


def to_hit(hit):
    topic = hit.get("_source") or {}
    facts = [" ".join((topic.get("content") or "").split())[:200], f"{topic.get('replies', 0)} replies",
             (topic.get("created") or "")[:10]]
    return {"title": topic.get("title") or "", "url": f"https://www.v2ex.com/t/{topic.get('id')}",
            "snippet": " · ".join(f for f in facts if f)}


async def search(http, query, lang, region, n):
    data = await api_json(http, NAME, "https://www.sov2ex.com/api/search", query, lang="zh",
                          params={"q": query, "size": n})
    with answer_shape():
        return hits_of(NAME, data.get("hits") or [], to_hit)
