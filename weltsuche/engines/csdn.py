"""csdn, china's largest developer blog site, through the search api its own
site uses (no login). titles come with <em> highlights and urls with
tracking parameters; both are removed."""

from urllib.parse import urlsplit

from .. import net
from .common import answer_shape, api_json, hits_of, plain

NAME = "csdn"
HOME = "https://www.csdn.net/"
# a resolver that misses so.csdn.net asks dns.google: the system's resolver timed
# out on it after 11 s while dns.google answered in 0.5 s (2026-11-30)
net.DOH_NAMES.add("csdn.net")


def to_hit(item):
    parts = urlsplit(item.get("url") or "")
    facts = [plain(item.get("description"))[:200], f"{item.get('view', 0)} views", item.get("nickname") or ""]
    return {"title": plain(item.get("title")), "url": f"{parts.scheme}://{parts.netloc}{parts.path}",
            "snippet": " · ".join(f for f in facts if f)}


async def search(http, query, lang, region, n):
    data = await api_json(http, NAME, "https://so.csdn.net/api/v3/search", query, lang="zh",
                          params={"q": query, "t": "blog", "p": 1})
    with answer_shape():
        # read strictly: an empty answer has its result_vos list too (seen 2026-11-28), so
        # one without it is drift, not "no results"
        return hits_of(NAME, data["result_vos"][:n], to_hit)
