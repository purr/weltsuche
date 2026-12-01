"""360 search (so.com), china's second web engine. its own index next to
baidu's, with csdn, jianshu, zhihu and cnblogs pages baidu ranks lower, and
it does not captcha a plain query the way sogou does (measured 2026-11-24).
a result links through so.com/link; the target is in `data-mdurl`."""

import re
from urllib.parse import urlencode

from selectolax.parser import HTMLParser

from .. import net
from .common import ParseError, settle, text

NAME = "so360"
HOME = "https://www.so.com/"
URL = "https://www.so.com/s"
# a resolver that misses www.so.com asks dns.google: the system's resolver failed it
# now and then while dns.google answered in 0.9 s (2026-11-30)
net.DOH_NAMES.add("so.com")

_OWN = re.compile(r"^https?://(?:[a-z]+\.)?so\.com/|^https?://[a-z.]*\.360\.cn/")
# the snippet ends with the result's domain and the "feedback" button
_TAIL = re.compile(r"\s*(?:\S+\.\S+\s*)?反馈\s*$")


def parse(html):
    tree = HTMLParser(html)
    if tree.css_first("div.no-result") or tree.css_first("#no-result"):
        return []
    hits = []
    for li in tree.css("li.res-list"):
        a = li.css_first("h3 a[href]")
        if a is None:
            continue
        url = a.attributes.get("data-mdurl") or a.attributes.get("data-url") or a.attributes.get("href") or ""
        # 360's own verticals (news, images, video boxes) are not web results
        if _OWN.search(url):
            continue
        snippet = (li.css_first("p.res-desc") or li.css_first("div.res-comm-con") or li.css_first("span.res-list-summary")
                   or li.css_first("div.res-rich"))
        hits.append({"title": text(a), "url": url, "snippet": _TAIL.sub("", text(snippet))})
    if not hits and len(html) > 30000:
        raise ParseError("no li.res-list h3 a on a full page")
    return hits


def query_params(query):
    """the query string of a search, sent by search() and opened by browser_url()."""
    return {"q": query}


async def search(http, query, lang, region, n):
    resp = await http.get(NAME, URL, lang=lang, referer=HOME, params=query_params(query), check=False)
    return settle(resp, parse, query)[:n]


def browser_url(query, lang, region, params=None):
    """the results page, for the real browser when this client is blocked
    (engines.run)."""
    return f"{URL}?{urlencode(query_params(query))}"
