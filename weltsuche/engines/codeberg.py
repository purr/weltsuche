"""codeberg, the forgejo forge of the free-software community, through its
repository search api (no login), most starred matches first, else through
its web search.

codeberg turns anonymous api searches away under load with http 429 and a
text ("search and filtering is seeing a high influx of requests ..."), while
its ratelimit header shows the client's own quota nearly untouched (r=1998 of
2000 per 600 s): every search, with or without sort and includeDesc, from
chrome, on 2026-11-30. its web search (/explore/repos, sorted the same way)
answered then, once net paid its javascript cookie check (js_cookie), so a
refused api search goes there."""

from urllib.parse import urlencode

from selectolax.parser import HTMLParser

from .. import net
from .common import ParseError, answer_shape, api_json, hits_of, settle, text

NAME = "codeberg"
HOME = "https://codeberg.org/"
API = "https://codeberg.org/api/v1/repos/search"
WEB = "https://codeberg.org/explore/repos"


def to_hit(repo):
    facts = [repo.get("description") or "", f"★{repo.get('stars_count', 0)}", repo.get("language") or ""]
    if repo.get("updated_at"):
        facts.append("updated " + repo["updated_at"][:10])
    return {"title": repo.get("full_name", ""), "url": repo.get("html_url", ""),
            "snippet": " · ".join(f for f in facts if f)}


def parse(html):
    """hits of the web search's repository list (forgejo's .flex-item rows),
    with the facts the api's hits carry."""
    tree = HTMLParser(html)
    hits = []
    for item in tree.css(".flex-list > .flex-item"):
        names = item.css(".flex-item-title a.name")
        if not names:
            continue
        path = names[-1].attributes.get("href") or ""
        labels = [a.attributes.get("aria-label") or "" for a in item.css(".flex-item-trailing a")]
        stars = next((label.split()[0] for label in labels if label.endswith(" stars")), "0")
        language = next((text(a) for a in item.css(".flex-item-trailing a") if "language=" in
                         (a.attributes.get("href") or "")), "")
        bodies = [text(b) for b in item.css(".flex-item-body")]
        description = next((b for b in bodies if not b.startswith("Updated ")), "")
        when = item.css_first("relative-time")
        facts = [description, f"★{stars}", language]
        if when is not None and when.attributes.get("datetime"):
            facts.append("updated " + (when.attributes.get("datetime") or "")[:10])
        hits.append({"title": "/".join(text(a) for a in names), "url": HOME.rstrip("/") + path,
                     "snippet": " · ".join(f for f in facts if f)})
    if not hits and tree.css_first(".flex-list") is None and len(html) > 20000:
        raise ParseError("no repository list (.flex-list) on a full page")
    return hits


async def search(http, query, lang, region, n):
    try:
        data = await api_json(http, NAME, API, query,
                              params={"q": query, "limit": n, "includeDesc": "true", "sort": "stars", "order": "desc"})
    except net.RateLimited as e:
        if isinstance(e, net.Unavailable):
            raise
        # the api's 429 is codeberg's load, not this client's quota (see above): its web search answers
        resp = await http.get(NAME, f"{WEB}?{urlencode({'q': query, 'sort': 'moststars'})}", lang=lang, referer=HOME,
                              check=False, spaced=False)
        return settle(resp, parse, query)[:n]
    with answer_shape():
        # read strictly: an empty answer has its data list too (gitea's search handler, read
        # 2026-11-28, when codeberg answered http 429), so one without it is drift, not "no results"
        return hits_of(NAME, data["data"], to_hit)
