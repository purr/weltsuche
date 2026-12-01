"""gitflic.ru, the russian code host, through the project search its own
search page loads (/api/search/project, no login, seen 2026-11-28). best
matches first: sort=score is what the page calls relevance."""

from urllib.parse import quote

from .common import answer_shape, api_json, hits_of

NAME = "gitflic"
HOME = "https://gitflic.ru/"
API = "https://gitflic.ru/api/search/project"


def to_hit(p):
    owner, alias = p.get("ownerAlias"), p.get("alias")
    if not owner or not alias:
        return None
    # the display title, when it is more than the alias: often the only
    # russian words of a hit ("Телеграм бот для работников разных фирм")
    title = p.get("title") or ""
    facts = [title if title.lower() != alias.lower() else "", p.get("description") or "",
             f"★{p.get('starsCount') or 0}", p.get("language") or ""]
    topics = [t.get("value") or "" for t in p.get("topics") or []]
    if any(topics):
        facts.append("topics: " + ", ".join(t for t in topics[:8] if t))
    facts += [flag for flag in ("archived", "mirror") if p.get(flag)]
    if p.get("updatedTimeAge"):
        facts.append("updated " + p["updatedTimeAge"])
    return {"title": f"{owner}/{alias}", "url": f"https://gitflic.ru/project/{quote(owner)}/{quote(alias)}",
            "snippet": " · ".join(f for f in facts if f)}


async def search(http, query, lang, region, n):
    data = await api_json(http, NAME, API, query, lang=lang,
                          params={"q": query, "page": 0, "size": n, "sort": "score", "direction": "DESC"},
                          headers={"Accept": "application/json, text/plain, */*"})
    with answer_shape():
        return hits_of(NAME, data["projects"]["content"], to_hit)
