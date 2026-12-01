"""naver blog, where korean reviews, buying advice and experience reports
live, through naver's blog results tab. same page family as the web tab:
see naver.py for how it is read."""

import functools

from . import naver
from .common import settle
from .naver import HOME, URL
# the same site as the web tab: spaced and rested with it, so a korean
# search does not fire two requests at search.naver.com at once, and a block
# one of them meets rests both
from .naver import NAME as BREAKER
from .naver import period

NAME = "naver_blog"
# the web tab's filters: the blog tab takes the same search options
PARAMS = naver.PARAMS

# the tab lists other services' blog posts (tistory) too, their links marked
# .cblg where naver's own are .nblg: read by .nblg alone, 2 of 30 posts were
# lost (seen live 2026-11-28)
parse = functools.partial(naver.parse, targets=(".nblg", ".cblg"))


async def search(http, query, lang, region, n, params=None):
    resp = await http.get(NAME, URL, lang="ko", referer=HOME,
                          params={"ssc": "tab.blog.all", "query": query, **period(params)}, check=False, bucket=BREAKER)
    return settle(resp, parse, query)[:n]
