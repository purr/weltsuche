"""daum, korea's second search engine (kakao). its total search mixes web
documents, tistory blogs, cafes and dcinside threads: korean reports and
discussion that naver keeps to its own blogs. results are web components
(`c-title data-href=...`), rendered server-side."""

from selectolax.parser import HTMLParser

from .common import ParseError, settle, text

NAME = "daum"
HOME = "https://www.daum.net/"
URL = "https://search.daum.net/search"

_SNIPPET = ("c-contents-desc", "c-contents-desc-sub", "c-summary", "c-contents")


def parse(html):
    tree = HTMLParser(html)
    hits, seen = [], set()
    for title in tree.css("c-title[data-href]"):
        url = title.attributes.get("data-href") or ""
        host = url.split("/")[2] if url.startswith("http") else ""
        if not host or host.endswith("daum.net") or host.endswith("kakao.com") or url in seen:
            continue
        seen.add(url)
        box = title.parent
        snippet = None
        for tag in _SNIPPET:
            snippet = box.css_first(tag) if box is not None else None
            if snippet is not None:
                break
        hits.append({"title": text(title), "url": url, "snippet": text(snippet)})
    if not hits and "c-title" not in html and len(html) > 60000:
        raise ParseError("no c-title results on a full page")
    return hits


async def search(http, query, lang, region, n):
    resp = await http.get(NAME, URL, lang=lang, referer=HOME, params={"w": "tot", "q": query}, check=False)
    return settle(resp, parse, query)[:n]
