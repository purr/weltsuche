"""naver blog: the mobile page, which carries the post itself."""

import re
from urllib.parse import parse_qs


_NAVER_BLOG_POST = re.compile(r"^/([A-Za-z0-9_-]+)/(\d+)/?$")


def _naver_blog_post(parts):
    """(blog, post number) of a naver blog post url, either spelling, else None."""
    m = _NAVER_BLOG_POST.match(parts.path)
    if m:
        return m.groups()
    query = parse_qs(parts.query)
    blog, post = query.get("blogId", [""])[0], query.get("logNo", [""])[0]
    return (blog, post) if blog and post.isdigit() else None
