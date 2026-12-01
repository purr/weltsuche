"""hacker news through algolia's public search api: stories people build and
discuss. a hit links to the discussion; the snippet names the story's link."""

from .common import answer_shape, api_json, hits_of

NAME = "hackernews"
HOME = "https://news.ycombinator.com/"


def to_hit(story):
    facts = [f"{story.get('points', 0)} points", f"{story.get('num_comments', 0)} comments",
             (story.get("created_at") or "")[:10]]
    if story.get("url"):
        facts.append(f"links to {story['url']}")
    # the id read strictly: a story without it was a hit linking item?id=None (test 2026-11-28)
    return {"title": story.get("title") or "", "url": f"https://news.ycombinator.com/item?id={story['objectID']}",
            "snippet": " · ".join(f for f in facts if f)}


async def search(http, query, lang, region, n):
    data = await api_json(http, NAME, "https://hn.algolia.com/api/v1/search", query,
                          params={"query": query, "tags": "story", "hitsPerPage": n})
    with answer_shape():
        # read strictly: an empty answer has its hits list too (seen 2026-11-28), so
        # one without it is drift, not "no results"
        return hits_of(NAME, data["hits"], to_hit)
