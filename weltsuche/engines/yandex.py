"""yandex, through its mobile results page (`/search/touch/`) as safari on an
iphone.

the desktop page (`/search/`) answered every desktop fingerprint, chrome,
firefox, safari and edge, on yandex.ru, yandex.com and ya.ru, with its
captcha on the first request, from an ip that no other engine refused
(2026-11-24). the touch page, asked for by an iphone safari
fingerprint, answered the same queries from the same ip with results; a
desktop fingerprint asking for the touch page got the captcha too, so it is
the pair that counts. its results are `div.serp-item` cards, the desktop's
were `li.serp-item`; the parser takes both. yandex.com.tr captchaed the
touch page as well, so turkish goes through yandex.com."""

import time
from datetime import timedelta
from urllib.parse import parse_qs, urlencode, urlsplit

from selectolax.parser import HTMLParser

from .common import ParseError, safe_value, settle, since_date, text

NAME = "yandex"
HOME = "https://yandex.com/"
# the curl_cffi fingerprint yandex's touch page lets through (see above)
IMPERSONATE = "safari_ios"
# yandex burns a client that asks often (about 20 requests in a few minutes
# turned the touch page into a captcha too, 2026-11-24): spaced wide
GAP_S = 20.0

# `time` as yandex's own operator date:>yyyymmdd (the date a page was added,
# yandex's help "поиск по дате, языку и типу файла"), in the form dorks.py
# writes for an after: date, so both paths agree. not checked on a results
# page: the one try drew the captcha (2026-11-24), and so did one touch-page
# request for "climate summit date:>20261123" (2026-11-30)
PARAMS = {"time": ("day", "week", "month", "year")}
# safe search, the family setting in yandex's `yp` cookie:
# yp=<expiry>.sp.family:0 off, 1 moderate (the default), 2 family, with the
# colon literal as 4get sends it (searxng's old sp.family%3A0 went out under
# a cookie named "cookie", searxng commit 77d07c8); not checked on a results
# page (captcha, 2026-11-24). a url cannot set it, so the browser rescue
# keeps yandex's default
# no moderate: it is the engine's default, so SAFE_SEARCH=moderate (the
# default) sends nothing and the request stays the one sent before; with
# it every search carried a parameter it never had (review 2026-11-24)
SAFE = {"off": "0", "strict": "2"}

# yandex's own widgets (the alice ai answer, its services) share the organic
# markup; they are not web results
_OWN = ("yandex.ru/alice", "yandex.com/alice", "ya.ru/alice")


def unwrap(url):
    """yandex lists some foreign pages through its own translator
    (tr-page.yandex.ru/translate?lang=en-ru&url=<page>): the source is the
    page itself, an english techradar review in the case that was seen."""
    parts = urlsplit(url)
    if parts.netloc.startswith("tr-page.yandex.") and parts.path.startswith("/translate"):
        return parse_qs(parts.query).get("url", [url])[0]
    return url


def parse(html):
    tree = HTMLParser(html)
    hits = []
    for node in tree.css("li.serp-item, div.serp-item"):
        a = node.css_first("a.OrganicTitle-Link") or node.css_first("h2 a") or node.css_first("a[href^='http']")
        if a is None:
            continue
        url = unwrap(a.attributes.get("href") or "")
        if any(own in url for own in _OWN):
            continue
        title = node.css_first("h2") or a
        desc = (node.css_first(".OrganicTextContentSpan") or node.css_first(".Organic-ContentWrapper")
                or node.css_first(".TextContainer") or node.css_first(".text-container"))
        hits.append({
            "title": text(title),
            "url": url,
            "snippet": text(desc),
        })
    if not hits:
        low = html.lower()
        if "ничего не нашлось" in low or "nothing found" in low:
            return []
        if len(html) > 20000:
            raise ParseError("no .serp-item on a full page")
    return hits


def dated(query, params):
    """the query with the date operator of a `time` in `params`: date:> is
    exclusive, so it names the day before the first day kept."""
    if not (params or {}).get("time"):
        return query
    return f"{query} date:>{since_date(params['time']) - timedelta(days=1):%Y%m%d}"


def site(lang):
    return "https://yandex.ru" if lang in ("ru", "uk", "be", "kk") else "https://yandex.com"


def query_params(query, lang, params):
    """the query string of a search, sent by search() and opened by browser_url()."""
    return {"text": dated(query, params), "lang": lang}


async def search(http, query, lang, region, n, params=None):
    host = site(lang)
    family = safe_value(SAFE, params)
    cookies = {"yp": f"{int(time.time()) + 365 * 86400}.sp.family:{family}"} if family else None
    resp = await http.get(NAME, f"{host}/search/touch/", lang=lang, referer=host + "/", impersonate=IMPERSONATE,
                          gap=GAP_S, params=query_params(query, lang, params), cookies=cookies, check=False)
    return settle(resp, parse, query)[:n]


def browser_url(query, lang, region, params=None):
    """the desktop results page, for the real browser when this client is
    blocked (engines.run). the browser is a desktop firefox, and the desktop
    page is what one opens; `parse` reads its li.serp-item cards."""
    return f"{site(lang)}/search/?{urlencode(query_params(query, lang, params))}"
