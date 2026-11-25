"""google, direct: www.google.com/search as an old opera mini phone sees it.

google answers every current browser with a javascript-only page since
2025-01 (measured 2026-11-24 for every curl_cffi profile, `gbv=1` and
`udm=14`: all javascript). it still serves a basic xhtml results page to old
feature phones: an opera mini 5 user agent with the consent cookies that
googlesearch-python sends (CONSENT=PENDING+987, SOCS=CAESHAgBEhIaAB) got
real results with titles, dates and snippets on 2026-11-24. what did not:
lynx ("your browser isn't supported anymore"), searxng's recipe of the day
(`adtest=on&adtest-useragent=SAMSUNG-GT-S5230&adtest=preview`) and a samsung
user agent (both http 403 from this ip).

the page lists every hit through `/url?q=<opaque token>`; the target address
is nowhere on the page. one GET of that link without following it answers
302 with the real address, as a click would (measured 2026-11-24: github,
docs.rs, reddit, embassy.dev came back that way). from the fourth such click
on one results page google answered 200 with a page of its own instead of
the 302, so the first RESOLVE_MAX hits are resolved, a pause apart, a 200
page is searched for its target (meta refresh, else its first link off
google), and the rest keep the absolute redirect url, which leads to the
page when fetched.

google throttles this route per ip, in windows of a few minutes: on
2026-11-24, six searches 90 s apart passed three times and answered http 403
("your client does not have permission") three times, through weltsuche's
chrome-tls session and through a plain one alike. a 403 is a throttle here,
not a ban: it rests the engine RATE_REST_S, and startpage carries google's
index meanwhile (the two shared 8 of 9 hits for the same query). that is why
google is in the `deep` set and not a default.
"""

import asyncio
import logging
import random
import re
from urllib.parse import parse_qs, urlsplit

from selectolax.lexbor import LexborHTMLParser
from selectolax.parser import HTMLParser

from .. import net
from ..maps import CONSENT_COOKIES
from ..text import strip
from .common import ParseError, settle, text

log = logging.getLogger("weltsuche.engines.google")

NAME = "google"
HOME = "https://www.google.com/"
URL = "https://www.google.com/search"

# the user agent google still serves the basic page to (see above); opera
# mini sends no client hints and no fetch metadata, and its version strings
# rotate a little so every request is not byte-identical
OPERA_MINI = ("Opera/9.80 (J2ME/MIDP; Opera Mini/{mini}/{build}; U; {lang}) Presto/2.8.119 Version/11.10")
_MINI = ("5.1.21214", "5.1.22296", "5.1.21595")
_BUILD = ("28.2725", "28.3392", "27.1407")

PARAMS = {"time": ("day", "week", "month", "year")}

# a 403 on this route lifted within two to five minutes (see above)
RATE_REST_S = 300
# /url clicks per results page that answered 302 before google switched to
# its own 200 page (see above)
RESOLVE_MAX = 3

# google's words for an empty search, english and a few others
_NO_RESULTS = ("did not match any documents", "no results found for", "keine übereinstimmenden dokumente",
               "ergab keine treffer", "aucun document ne correspond", "に一致する情報は見つかりませんでした",
               "找不到和您查询的", "не найдено ни одного документа")


def user_agent(lang):
    return OPERA_MINI.format(mini=random.choice(_MINI), build=random.choice(_BUILD), lang=(lang or "en")[:2])


def _target(href):
    """the real url when the redirect carries it in plain (`q=https://...`),
    else None (an opaque token: resolve it)."""
    q = parse_qs(urlsplit(href).query).get("q", [""])[0]
    return q if q.startswith(("http://", "https://")) else None


def _card(a):
    """the result block around a hit's link: the nearest ancestor of class
    `xpd` (google's basic markup has used it for years), else two levels up."""
    node = a.parent
    for _ in range(4):
        if node is None:
            break
        if "xpd" in (node.attributes.get("class") or "").split():
            return node
        node = node.parent
    return a.parent.parent if a.parent is not None and a.parent.parent is not None else a


def parse(html):
    tree = HTMLParser(html)
    hits = []
    for a in tree.css('a[href^="/url?"]'):
        h3 = a.css_first("h3")
        if h3 is None:
            continue
        href = a.attributes.get("href") or ""
        title = text(h3)
        if not title:
            continue
        shown = text(a)
        host = shown.replace(title, "", 1).strip()
        card_text = text(_card(a))
        snippet = card_text.replace(shown, "", 1).strip() if shown and shown in card_text else card_text
        target = _target(href)
        hits.append({"title": title, "url": target or "https://www.google.com" + href, "snippet": snippet,
                     "host": host})
    if not hits:
        # text.strip on a lexbor tree: strip_tags freed the matches inside
        # a match twice, a double free in the modest backend (2026-10-20)
        page = LexborHTMLParser(html)
        scope = page.body or page.root
        strip(scope, "script, style, noscript")
        low = text(scope).lower()
        if any(m in low for m in _NO_RESULTS):
            return []
        if "isn't supported anymore" in low or "update your browser" in low:
            raise ParseError("google refuses this user agent now (\"update your browser\"): the opera mini route needs a new agent")
        if len(html) > 30000:
            raise ParseError("no /url? link with an h3 on a full page")
    return hits


async def _resolve(http, href, referer, lang, ua):
    """the target of one /url? redirect, or None when it does not say."""
    try:
        resp = await http.request(NAME, "GET", href, lang=lang, referer=referer, check=False, rotate=False,
                                  allow_redirects=False, spaced=False, cookies=CONSENT_COOKIES,
                                  extra_headers={"User-Agent": ua, "Accept": "*/*"})
    except Exception as e:  # noqa: BLE001 - one hit's redirect must not cost the others
        log.info("google: redirect failed: %s", net.describe(e))
        return None
    location = resp.headers.get("location") or ""
    if resp.status_code in (301, 302, 303, 307, 308) and location.startswith("http"):
        # google sometimes answers with its own "redirect notice" page url
        inner = _target(location) if _on_google(location) else None
        return inner or location
    if resp.status_code == 200:
        found = notice_target(resp.text or "")
        if found:
            return found
    log.info("google: redirect answered %d without a usable location", resp.status_code)
    return None


def _on_google(url):
    host = (urlsplit(url).hostname or "").lower()
    return host.startswith("google.") or ".google." in host or host.endswith(("gstatic.com", "googleusercontent.com"))


_REFRESH_URL = re.compile(r"url\s*=\s*(.+)$", re.I)


def notice_target(html):
    """the address a google page in place of a redirect points to: its meta
    refresh, else the first link that leaves google (a "redirect notice"
    page names the target as its one outside link). None when it has none."""
    tree = HTMLParser(html)
    for meta in tree.css("meta[http-equiv]"):
        if (meta.attributes.get("http-equiv") or "").lower() == "refresh":
            content = meta.attributes.get("content") or ""
            m = _REFRESH_URL.search(content)
            rest = m.group(1).strip().strip("'\"") if m else ""
            if rest.startswith("/url?"):
                rest = _target(rest) or ""
            if rest.startswith("http") and not _on_google(rest):
                return rest
    for a in tree.css("a[href]"):
        href = (a.attributes.get("href") or "").strip()
        if href.startswith("/url?"):
            href = _target(href) or ""
        if href.startswith(("http://", "https://")) and not _on_google(href):
            return href
    return None


async def search(http, query, lang, region, n, params=None):
    ua = user_agent(lang)
    q = {"q": query, "hl": lang or "en", "num": min(max(n + 2, 10), 20), "start": 0}
    if region:
        q["gl"] = region
    if (params or {}).get("time"):
        q["tbs"] = "qdr:" + params["time"][0]  # d, w, m, y
    resp = await http.get(NAME, URL, lang=lang, referer=HOME, params=q, cookies=CONSENT_COOKIES, check=False, rotate=False,
                          extra_headers={"User-Agent": ua, "Accept": "*/*"})
    if resp.status_code == 403 and "/sorry/" not in str(resp.url):
        raise net.RateLimited(f"google: http 403 from {URL} (google throttles its basic page per ip; "
                              f"startpage carries google's index meanwhile)", RATE_REST_S)
    hits = settle(resp, parse, query)[:n]
    referer = str(resp.url)
    pending = [h for h in hits if h["url"].startswith("https://www.google.com/url?")]
    for i, h in enumerate(pending[:RESOLVE_MAX]):
        if i:
            await asyncio.sleep(random.uniform(0.5, 1.1))
        target = await _resolve(http, h["url"], referer, lang, ua)
        if target:
            h["url"] = target
    for h in hits:
        h.pop("host", None)
    return hits
