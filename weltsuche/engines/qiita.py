"""qiita, japan's developer articles, through its own search page, which
carries the results as json for its react component, best match first. the
public api (/api/v2/items) sorts by date: for "Python 非同期" it answered
with this week's articles that merely mention both words (2026-09-29)."""

import json

from selectolax.parser import HTMLParser

from .common import ParseError, answer_shape, hits_of, plain, settle

NAME = "qiita"
HOME = "https://qiita.com/"
URL = "https://qiita.com/search"


def to_hit(item):
    tags = ", ".join(t.get("name", "") for t in item.get("tags") or [])
    facts = [plain(item.get("snippet"))[:200], f"{item.get('likesCount', 0)} likes",
             (item.get("createdAt") or "")[:10], f"tags: {tags}" if tags else ""]
    # the address read strictly: an item without its author or uuid was a hit
    # linking qiita.com//items/None (test 2026-11-28)
    return {"title": plain(item.get("title")),
            "url": f"https://qiita.com/{item['author']['urlName']}/items/{item['uuid']}",
            "snippet": " · ".join(f for f in facts if f)}


def parse(html):
    node = HTMLParser(html).css_first('script[data-component-name="ArticleSearchSearchPage"]')
    if node is None:
        if len(html) > 20000:
            raise ParseError("no ArticleSearchSearchPage payload on a full page")
        return []
    try:
        payload = json.loads(node.text())
    # RecursionError: a payload nested deeper than json reads went past settle
    # as a weltsuche bug, as it did in decode_json (test 2026-11-28)
    except (ValueError, RecursionError) as e:
        raise ParseError(f"the search payload is not json: {e}") from e
    if not isinstance(payload, dict):
        # a list or null raised AttributeError, a weltsuche bug in the status (review 2026-11-25)
        raise ParseError(f"the search payload is a json {type(payload).__name__}, not an object")
    # through hits_of: an item of another shape raised AttributeError past
    # settle, a weltsuche bug (test 2026-11-28). read strictly: an empty page
    # has its searchResult.items too (seen 2026-11-28), so a payload without
    # them is drift, not "no results"
    with answer_shape():
        return hits_of(NAME, payload["searchResult"]["items"], to_hit)


async def search(http, query, lang, region, n):
    resp = await http.get(NAME, URL, lang="ja", referer=HOME, params={"q": query, "sort": "rel"}, check=False)
    return settle(resp, parse, query)[:n]
