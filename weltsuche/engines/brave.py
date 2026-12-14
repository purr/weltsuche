"""brave search, own index. country and safesearch travel as cookies.

since 2026-11 brave links every organic hit through its own redirect,
`/go/v1/<token>`, in the html and in the svelte payload alike. the token is
encrypted; the payload's `meta_url` holds only the host and a breadcrumb of
the path, without the query string and at times the page's own breadcrumb
titles instead. a browser with javascript never sends the token: a head
script turns each link into `/go/v1#<token>` and resolves it with a wasm blind
evaluation (meta url-cloak-wasm, seen 2026-11-30). a GET of `/go/v1/<token>`
answers 302 to the target when a results page is its referer, and without one
a 200 "check this link" page with the target in `a.destination`.

the hits keep the absolute redirect url, unresolved. brave's http 429 is a
captcha it schedules for the ip ("flagged as being suspicious"), and resolving
the redirects made up to 7 requests of every search. what that costs: a brave
hit has no known host (search.REDIRECTS), so it merges with no other engine's
hit for the same page and drops out of a sites= search; files.resolve_redirect
resolves one when it is opened, a single click. the browser path keeps them
the same way: all 1,912 brave hits in a plugin cache were /go/v1/ links
(2026-12-09).
"""

from urllib.parse import urlencode

from selectolax.lexbor import LexborHTMLParser
from selectolax.parser import HTMLParser

from .. import net
from ..text import strip
from .common import HitsResult, ParseError, find_correction, safe_value, settle, text

NAME = "brave"
HOME = "https://search.brave.com/"
URL = "https://search.brave.com/search"
REDIRECT = "/go/v1/"


def _title(node, a):
    t = node.css_first(".search-snippet-title") or node.css_first(".title")
    if t is not None:
        return t.attributes.get("title") or text(t)
    return text(a)


def _snippet(node):
    # generic hits: .generic-snippet .content; review hits with a rating
    # (2026-11) carry their text in a bare .line-clamp-2 instead
    for sel in (".generic-snippet .content", ".snippet-description", ".snippet-content", ".description",
                ".result-content .line-clamp-2", ".content"):
        d = node.css_first(sel)
        if d is not None and text(d):
            return text(d)
    return ""


def parse(html):
    """organic hits as dicts; `url` may still be a relative /go/v1/ redirect,
    which `search` makes absolute."""
    tree = HTMLParser(html)
    hits = []
    for node in tree.css("div.snippet"):
        # the ai answer box and news/video/cluster blocks are also
        # div.snippet; only data-type="web" is an organic hit
        if node.attributes.get("data-type") != "web":
            continue
        a = node.css_first("a[href^='http']") or node.css_first(f"a[href^='{REDIRECT}']")
        if a is None:
            continue
        href = a.attributes.get("href") or ""
        hits.append({"title": _title(node, a), "url": href, "snippet": _snippet(node)})
    if not hits:
        # brave's script bundle carries these phrases on every page, so only
        # the page's visible text counts (found in review 2026-09-29).
        # text.strip on a lexbor tree: strip_tags freed the matches inside
        # a match twice, a double free in the modest backend (2026-10-20)
        page = LexborHTMLParser(html)
        scope = page.body or page.root
        strip(scope, "script, style, noscript, template")
        low = text(scope).lower()
        if "no results found" in low or "not many great matches" in low:
            return []
        if len(html) > 20000:
            raise ParseError("no div.snippet[data-type=web] with a link on a full page")
    return hits


PARAMS = {"time": ("day", "week", "month", "year")}
# safe search, its `safesearch` cookie (strict, moderate, off); moderate is
# brave's default and what is sent without a level
SAFE = {"off": "off", "moderate": "moderate", "strict": "strict"}


def query_params(query, params):
    """the query string of a search, sent by search() and opened by browser_url()."""
    q = {"q": query, "source": "web"}
    if (params or {}).get("time"):
        q["tf"] = "p" + params["time"][0]  # pd, pw, pm, py
    return q


async def search(http, query, lang, region, n, params=None):
    # "all" is brave's own setting for results from every country
    cookies = {"country": region or "all", "safesearch": safe_value(SAFE, params) or "moderate", "useLocation": "0"}
    resp = await http.get(NAME, URL, lang=lang, referer=HOME, params=query_params(query, params), cookies=cookies,
                          check=False)
    if resp.status_code == 429 and "schedule a captcha" in (resp.text or ""):
        # its 429 page says the ip is flagged for a captcha, which held 33 to
        # 77 minutes (2026-11-30): a block, not a 600 s pause whose probes
        # only kept running into it
        raise net.Blocked(f"brave: captcha scheduled for this address (http 429 from {URL})")
    corrected = find_correction(resp.text)
    hits = HitsResult(settle(resp, parse, query)[:n])
    hits.corrected = corrected
    # no GET of the redirects here: a javascript browser never sends one, they
    # made 3 to 7 requests of each search, and brave's captcha 429 fell on the
    # ip after 25 to 55 requests within minutes to an hour, fresh sessions too
    # (logs 2026-11-25 to 11-30, probes 2026-11-30)
    for h in hits:
        if h["url"].startswith(REDIRECT):
            h["url"] = "https://search.brave.com" + h["url"]
    return hits


def browser_url(query, lang, region, params=None):
    """the results page, for the real browser when this client is blocked
    (engines.run). its hits link through /go/v1/ there too; engines.run makes
    them absolute against the page, and such a redirect still opens the hit.
    the country rides in a cookie, which a url cannot set."""
    return f"{URL}?{urlencode(query_params(query, params))}"
