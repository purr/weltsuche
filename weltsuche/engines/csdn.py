"""csdn, china's largest developer blog site, through the search api its own
site uses (no login). titles come with <em> highlights and urls with
tracking parameters; both are removed."""

from urllib.parse import urlsplit

from .common import answer_shape, api_json, hits_of, plain

NAME = "csdn"
HOME = "https://www.csdn.net/"


def to_hit(item):
    parts = urlsplit(item.get("url") or "")
    facts = [plain(item.get("description"))[:200], f"{item.get('view', 0)} views", item.get("nickname") or ""]
    return {"title": plain(item.get("title")), "url": f"{parts.scheme}://{parts.netloc}{parts.path}",
            "snippet": " · ".join(f for f in facts if f)}


async def search(http, query, lang, region, n):
    data = await api_json(http, NAME, "https://so.csdn.net/api/v3/search", query, lang="zh",
                          params={"q": query, "t": "blog", "p": 1})
    with answer_shape():
        return hits_of(NAME, (data.get("result_vos") or [])[:n], to_hit)
