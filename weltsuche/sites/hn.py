"""hacker news: algolia's item api, a story with its comment tree."""

from urllib.parse import parse_qs, urlsplit

from ..engines.common import answer_shape
from ..text import visible_text
from .common import ApiError, _json, _line, _n, api_page


HN_COMMENT_DEPTH = 10


def _hn_item(parts):
    item = parse_qs(parts.query).get("id", [""])[0]
    return item if parts.path.rstrip("/") == "/item" and item.isdigit() else None


# an answer of another shape than the api documents is the route's ApiError
# (tests/test_fuzz.py, 2026-11-25)
@answer_shape(ApiError)
def hn_text(item):
    """a hacker news story (or comment) and its comment tree from algolia's
    item api."""
    lines = []
    if item.get("title"):
        lines.append(item["title"])
    lines.append(" · ".join(f for f in (f"{_n(item.get('points'))} points" if item.get("points") is not None else "",
                                        f"by {item.get('author')}" if item.get("author") else "",
                                        (item.get("created_at") or "")[:10], item.get("url") or "") if f))
    if item.get("text"):
        lines += ["", visible_text(item["text"])]
    count, deeper = [0], [0]

    def walk(children, depth):
        for c in children or []:
            if not isinstance(c, dict):
                continue
            if c.get("text"):
                count[0] += 1
                lines.append(f"{'  ' * depth}- {c.get('author') or '[deleted]'} ({(c.get('created_at') or '')[:10]}): "
                             f"{_line(visible_text(c['text']))}")
            if depth < HN_COMMENT_DEPTH:
                walk(c.get("children"), depth + 1)
            else:
                deeper[0] += _hn_count(c.get("children"))

    lines += ["", "comments:"]
    walk(item.get("children"), 0)
    if not count[0]:
        lines[-1] = "no comments"
    if deeper[0]:
        # they were left out without a word (review 2026-11-25)
        lines.append(f"({deeper[0]} replies nested past {HN_COMMENT_DEPTH + 1} levels not shown)")
    return "\n".join(lines), count[0]


def _hn_count(children):
    """the comments with text in a subtree, counted without recursion (a
    thread can nest deeper than python's stack)."""
    n, stack = 0, [children]
    while stack:
        for c in stack.pop() or []:
            if isinstance(c, dict):
                n += bool(c.get("text"))
                stack.append(c.get("children"))
    return n


async def hn_page(rt, url, lang):
    """a hacker news item and its whole comment tree through algolia's hn api."""
    item_id = _hn_item(urlsplit(url))
    api = f"https://hn.algolia.com/api/v1/items/{item_id}"
    item = await _json(rt, api)
    if not item.get("id"):
        raise ApiError(f"no item {item_id}", 404)
    text, count = hn_text(item)
    return api_page(url, api, text, [f"read through algolia's hacker news api: {count} comments, threaded"],
                    title=item.get("title") or f"hacker news item {item_id}", author=item.get("author") or "",
                    date=(item.get("created_at") or "")[:10], sitename="hacker news")
