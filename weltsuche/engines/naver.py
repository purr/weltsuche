"""naver, korea's own search engine, through its web results page.

naver's class names are generated per build, so the parser reads the
click-tracking attribute `data-heatmap-target` instead, which names what an
anchor is (".link" on the web tab, ".nblg" and tistory's ".cblg" on the blog
tab), and groups a result's anchors by their url: the site's name and
breadcrumb, a date, the title, then the snippet. which of them an anchor is
shows in the text style of naver's design system (`sds-comps-text-type-*`),
a fixed name like the heatmap attribute.

since october 2026 `where=web` gets the integrated page: its blocks say
`tab.nx.all` where the web tab of 2026-10-03 said `tab.web.all`, and it
mixes blog and cafe posts (section "review", the blog tab's own list) into
the web results (section "web")."""

import re

from selectolax.parser import HTMLParser

from .common import ParseError, settle, text

NAME = "naver"
HOME = "https://www.naver.com/"
URL = "https://search.naver.com/search.naver"

# the period of naver's search options, `nso=p:1w` (searxng's naver engine;
# a day of 모나리자 held posts of that day, 2026-10-30)
PARAMS = {"time": ("day", "week", "month", "year")}
_PERIOD = {"day": "1d", "week": "1w", "month": "1m", "year": "1y"}

# "opens in a new window", a screen-reader suffix on every result anchor
_NEW_WINDOW = "새 창 열림"
# "there are no search results"
_NO_RESULTS = "검색결과가 없습니다"
# the sections that are result lists. the integrated page also holds an
# "influencer" (ai pick) box whose only `.link` anchor is "네이버 메이트
# 바로가기" (go to naver mate), and it was the top hit (found 2026-10-30)
_LISTS = ("web", "review")
# body2 sets the site's name and breadcrumb, body3 a date or a link to a
# naver service; neither is a title or a snippet. the breadcrumb was once
# told by its "›", but a site's front page shows no "›" ("ryansommer.com
# full.ryansommer.com" came out as a title), and on the integrated page a
# date comes first ("2023.12.05." as a title, found 2026-10-30)
_NOT_TEXT = ("body2", "body3")
_TEXT_TYPE = re.compile(r"sds-comps-text-type-(\w+)")


def _text_type(a):
    """the design-system text style of an anchor's text, "" without one."""
    styled = a.css_first('[class*="sds-comps-text-type-"]')
    m = _TEXT_TYPE.search(styled.attributes.get("class") or "") if styled is not None else None
    return m.group(1) if m else ""


def _section(a):
    """the section (`data-meta-ssuid`) nearest around an anchor, "" outside
    any. walked up by hand: lexbor's `:is()` missed nested anchors, and a
    selector list yields an anchor once per list it sits in."""
    node = a.parent
    while node is not None and "data-meta-ssuid" not in node.attributes:
        node = node.parent
    return (node.attributes.get("data-meta-ssuid") or "") if node is not None else ""


def parse(html, targets=(".link",)):
    """the results of a page whose result anchors carry one of the marks in
    `targets` (".link" on the web tab), in page order."""
    groups = {}
    # every marked anchor in one pass, its mark checked here: lexbor's css("a, b") returns all the matches of a
    # before any of b (measured 2026-11-28), which put the blog tab's tistory posts (.cblg) behind naver's own
    for a in HTMLParser(html).css("a[data-heatmap-target]"):
        if a.attributes.get("data-heatmap-target") not in targets:
            continue
        href = a.attributes.get("href") or ""
        if not href.startswith("http") or _section(a) not in _LISTS:
            continue
        words = text(a).replace(_NEW_WINDOW, "").strip()
        parts = groups.setdefault(href, [])
        if words and _text_type(a) not in _NOT_TEXT:
            parts.append(words)
    hits = [{"title": parts[0], "url": href, "snippet": parts[1] if len(parts) > 1 else ""}
            for href, parts in groups.items() if parts]
    if not hits:
        if _NO_RESULTS in html:
            return []
        if len(html) > 20000:
            marks = "/".join(targets)
            raise ParseError(f'no a[data-heatmap-target] of {marks} in a {"/".join(_LISTS)} section on a full page')
    return hits


def period(params):
    """the search options of a `time` in `params`, for the web and the blog
    tab alike (the blog tab with p:1d held only posts of hours ago, without
    it weeks and months old ones, 2026-10-31)."""
    return {"nso": f"p:{_PERIOD[params['time']]}"} if (params or {}).get("time") else {}


async def search(http, query, lang, region, n, params=None):
    args = {"where": "web", "query": query, **period(params)}
    resp = await http.get(NAME, URL, lang="ko", referer=HOME, params=args, check=False)
    return settle(resp, parse, query)[:n]
