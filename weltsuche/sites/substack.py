"""substack: a publication's own post api."""

import re
from urllib.parse import urlsplit

from ..text import visible_text
from .common import ApiError, _json, _n, api_page


_SUBSTACK_POST = re.compile(r"^/p/([a-z0-9-]+)/?$")


def _substack(url):
    parts = urlsplit(url)
    return (parts.hostname or "").lower().endswith(".substack.com") and _SUBSTACK_POST.match(parts.path) is not None


async def substack_post(rt, url, lang):
    """a substack post through its publication's own post api: title,
    byline, date and the body as text (a paid post: its free preview)."""
    parts = urlsplit(url)
    slug = _SUBSTACK_POST.match(parts.path).group(1)
    api = f"https://{parts.hostname}/api/v1/posts/{slug}"
    p = await _json(rt, api)
    body = visible_text(p.get("body_html") or "") if p.get("body_html") else ""
    notes = ["read through the substack post api"]
    if not body:
        body = p.get("truncated_body_text") or ""
        notes.append(f"a {p.get('audience') or 'paid'} post: only its free preview is public")
    if not body:
        raise ApiError("the answer carries no post body", 404)
    bylines = ", ".join(b.get("name", "") for b in p.get("publishedBylines") or [] if isinstance(b, dict))
    lines = [p.get("title") or slug, p.get("subtitle") or "",
             " · ".join(f for f in (bylines, (p.get("post_date") or "")[:10], f"{_n(p.get('reaction_count'))} likes",
                                    f"{_n(p.get('comment_count'))} comments") if f), "", body]
    return api_page(url, api, "\n".join(line for line in lines if line is not None), notes, title=p.get("title") or "",
                    author=bylines, date=(p.get("post_date") or "")[:10], sitename=parts.hostname)
