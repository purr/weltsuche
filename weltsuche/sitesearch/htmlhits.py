"""results out of an html results page, and the tests of what a page is (scripted, a challenge, thin)."""

import re
from html import unescape
from urllib.parse import parse_qsl, unquote, unquote_plus, urljoin, urlsplit, urlunsplit

from selectolax.lexbor import LexborHTMLParser

from .. import net
from ..engines.common import query_tokens
from ..text import strip
from .models import SiteHit
from .opensearch import _drop_scripts
from .site import _host, _on_site

# result links one results page yields at most, and the links read on it:
# one container of 5,000 links that all named the query took 18 s, its text
# read again for every link (2026-11-24)
HTML_HITS_MAX = 200
HTML_LINKS_MAX = 30_000
SNIPPET_CHARS = 300


_JUNK_TAGS = ["script", "style", "noscript", "template", "svg", "iframe"]
_BLOCK_TAGS = {"li", "article", "tr", "dd", "dt", "section"}
# words of a class or id that name a result's container, however the site
# spells them: search-result, result_item, SearchSnippet (pkg.go.dev)
_RESULT_WORDS = {"result", "results", "hit", "hits", "item", "items", "entry", "entries", "post", "posts", "topic",
                 "topics", "thread", "threads", "product", "products", "card", "cards", "row", "rows", "listing",
                 "snippet", "snippets", "record", "records", "teaser", "teasers"}
_WORD = re.compile(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])")


def _resultish(node):
    names = f"{node.attributes.get('class') or ''} {node.attributes.get('id') or ''}"
    return any(w.lower() in _RESULT_WORDS for w in _WORD.findall(names))
_PROFILE = re.compile(r"/(?:users?|members?|profiles?|authors?|u)/[^/?#]+/?$|memberlist\.php|member\.php|"
                      r"mode=viewprofile|/profile\.php|showuser=|[?&]u=\d+(?:&|$)", re.I)
# a result link carries the query in these to highlight it; that does not
# make it one of the search's own pages (pagination, sorting)
_HIGHLIGHT_KEYS = {"hilit", "highlight", "hl", "hilite", "highlight_terms", "srhighlight"}
_SKIP_HREF = ("javascript:", "mailto:", "tel:", "data:", "#")
_CHROME_ROLES = {"navigation", "search", "menu", "menubar", "toolbar"}

# result containers of platforms whose results page is known: (block, the
# title link inside it, the snippet inside it or None for the block's text)
HINTS = {
    "phpbb": [("div.search.post", "h3 a", "div.content"), ("li.row", "a.topictitle", None)],
    "mediawiki": [("li.mw-search-result", ".mw-search-result-heading a", ".searchresult")],
    "xenforo": [("li.block-row", ".contentRow-title a", ".contentRow-snippet")],
    "vbulletin": [("li.imodselector", "h3.searchtitle a, a.title", None), ("li.b-post", ".b-post__title a, h3 a", None)],
    "invision": [("li.ipsStreamItem", ".ipsStreamItem_title a, h2 a", ".ipsStreamItem_snippet")],
    "smf": [("div.search_results_posts", "h5 a, .topic_details a", ".list_posts, .post")],
    "mybb": [("tr.inline_row", "span.subject_old a, span.subject_new a, a.subject_old, a.subject_new", None)],
    "discuz": [("li.pbw", "h3 a", "p")],
    "magento": [("li.product-item", "a.product-item-link", ".price-box")],
    "woocommerce": [("li.product", "a.woocommerce-LoopProduct-link, h2 a", ".price")],
    "wordpress": [("article", ".entry-title a, h2 a, h1 a, h3 a", ".entry-summary, .entry-content, p")],
}


def _text(node):
    return " ".join((node.text(deep=True, separator=" ") or "").split()) if node is not None else ""


def _anchor_text(a):
    text = _text(a)
    if not text:
        text = (a.attributes.get("title") or a.attributes.get("aria-label") or "").strip()
    if not text:
        img = a.css_first("img[alt]")
        text = (img.attributes.get("alt") or "").strip() if img is not None else ""
    return " ".join(text.split())[:300]


def _absolute(href, base):
    href = (href or "").strip()
    if not href or href.lower().startswith(_SKIP_HREF):
        return ""
    try:
        url = urljoin(base, href)
    except ValueError:
        return ""  # a link urlsplit refuses ("http://[::1") raised out of html_hits (tests/test_fuzz.py, 2026-11-25)
    return clean_url(url) if url.startswith(("http://", "https://")) else ""


def _is_chrome(a):
    """whether a link sits in the page's chrome: its navigation, its top
    header or footer, a sidebar. a header inside an item (an article, a list
    entry, a row, <main>) is the item's own, a result's title: dropping it
    loses the result, keeping a stray menu link costs nothing, since a link
    must name the query to count."""
    p = a.parent
    inside = False
    while p is not None and p.tag not in ("html", "-undef"):
        role = (p.attributes.get("role") or "").lower()
        if p.tag in ("article", "main", "li", "tr", "dd") or role in ("main", "article", "listitem", "row"):
            inside = True
        if p.tag == "nav" or role in _CHROME_ROLES:
            return True
        if (p.tag in ("header", "footer", "aside") or role in ("banner", "contentinfo", "complementary")) and not inside:
            return True
        p = p.parent
    return False


def _block(a, own, texts):
    """the element holding one result around a link: the nearest list item,
    table row, article or result-like container that holds more than the
    link itself, within a few levels. `texts` caches each element's text
    for the page: links share ancestors, and a layout table holding the
    whole page would be read again for every link in it."""
    p, depth = a.parent, 0
    while p is not None and depth < 7 and p.tag not in ("body", "html", "-undef"):
        if p.tag in _BLOCK_TAGS or (p.tag in ("div", "dl") and _resultish(p)):
            if len(_cached_text(p, texts)) > len(own) + 15:
                return p
        p, depth = p.parent, depth + 1
    return a.parent


def _cached_text(node, texts):
    key = node.mem_id
    if key not in texts:
        texts[key] = _text(node)
    return texts[key]


# parameters that only show a page another way (a tab, an order, a page of
# comments): a link that differs from a hit by these alone is that hit
# again (pkg.go.dev's "imported by" tab under each result, 2026-11-24)
_VIEW_PARAMS = {"tab", "sort", "order", "orderby", "view", "ref", "ref_src", "source", "from", "hl", "lang", "page",
                "start", "offset", "limit", "fbclid", "gclid", "hilit", "highlight", "srhighlight"}


# a forum hands a visitor without cookies its session id in every link
# (phpbb's sid, vbulletin's s=<32 hex>): another reader's session, and a
# leak of the one weltsuche holds (forums.raspberrypi.com, 2026-11-24)
_SESSION_PARAMS = {"sid", "phpsessid", "sessionid", "session_id", "jsessionid", "oscsid", "zenid"}


def _drop_params(url, drop):
    """`url` without the query parameters `drop(name, raw value)` names, the
    others kept exactly as they were written: decoded and encoded again, a
    value in the page's own charset (4pda's cp1251 hl=%EF%F0...) came back
    as U+FFFD (2026-11-24)."""
    p = urlsplit(url)
    if not p.query:
        return url
    pairs = p.query.split("&")
    keep = [pair for pair in pairs if not drop(unquote_plus(pair.partition("=")[0]).lower(), pair.partition("=")[2])]
    return url if len(keep) == len(pairs) else urlunsplit((p.scheme, p.netloc, p.path, "&".join(keep), p.fragment))


def clean_url(url):
    """a result's url without the session it was served under."""
    url = _drop_params(url, lambda k, v: k in _SESSION_PARAMS or (k == "s" and bool(re.fullmatch(r"[0-9a-f]{32}", v, re.I))))
    p = urlsplit(url)
    path = re.sub(r";jsessionid=[^/?#]*", "", p.path, flags=re.I)
    return url if path == p.path else urlunsplit((p.scheme, p.netloc, path, p.query, p.fragment))


def _variant(url):
    p = urlsplit(url)
    keep = sorted((k, v) for k, v in parse_qsl(p.query, keep_blank_values=True)
                  if k.lower() not in _VIEW_PARAMS and not k.lower().startswith("utm_"))
    return (p.netloc.lower().removeprefix("www."), p.path.rstrip("/"), tuple(keep))


# parameters that carry a search's query; the highlight ones (hilit=) that
# result links of forums carry are not among them
_SEARCH_KEYS = {"q", "query", "search", "keywords", "keyword", "term", "terms", "searchterm", "search_query", "text",
                "kw", "wd", "srchtxt", "search_api_fulltext"}


def _searches(url, tokens):
    """whether a link runs a search itself (the query in its q=, search=,
    ...): the results page's offer to search elsewhere, never one of its
    results (python.org's "search the python docs" for the query, 2026-11-24)."""
    try:
        pairs = parse_qsl(urlsplit(url).query, keep_blank_values=True)
    except ValueError:
        return False
    return bool(tokens) and any(k.lower() in _SEARCH_KEYS and any(t in v.lower() for t in tokens) for k, v in pairs)


def _search_link(url, search_parts, tokens):
    """a link to the search's own pages (the next page, another sort, the
    form): the results page's path with the query in its parameters."""
    if search_parts is None:
        return False
    p = urlsplit(url)
    if p.netloc.lower().removeprefix("www.") != search_parts.netloc.lower().removeprefix("www.") or \
            p.path.rstrip("/") != search_parts.path.rstrip("/"):
        return False
    if not p.query:
        return True
    values = " ".join(v for k, v in parse_qsl(p.query, keep_blank_values=True) if k.lower() not in _HIGHLIGHT_KEYS).lower()
    return not tokens or any(t in values for t in tokens)


def _cut(text, size=SNIPPET_CHARS, tokens=()):
    """`text` cut to about `size` characters, around the first query word."""
    text = " ".join((text or "").split())
    if len(text) <= size:
        return text
    low = text.lower()
    pos = min((low.find(t) for t in tokens if t in low), default=0)
    start = max(0, pos - size // 3)
    start = text.rfind(" ", 0, start) + 1 if start else 0
    piece = text[start:start + size]
    end = piece.rfind(" ") if start + size < len(text) and " " in piece[size // 2:] else len(piece)
    return ("…" if start else "") + piece[:end].strip() + ("…" if start + end < len(text) else "")


def home_links(html, base):
    """(chrome urls, repeated short links url -> text) of the homepage: what
    a results page shares with it as navigation, not as results."""
    if not html:
        return set(), {}
    # lexbor and text.strip: strip_tags freed the matches inside a match
    # twice, a double free in the modest backend (2026-10-20)
    tree = LexborHTMLParser(html)
    strip(tree.body or tree.root, ", ".join(_JUNK_TAGS))
    chrome, repeated = set(), {}
    for a in tree.css("a[href]"):
        url = _absolute(a.attributes.get("href"), base)
        if not url:
            continue
        text = _anchor_text(a)
        if _is_chrome(a):
            chrome.add(url)
        elif text and len(text) <= 40:
            repeated.setdefault(url, text)
    return chrome, repeated


def _hinted(tree, base, hosts, hints):
    for block_css, title_css, snippet_css in hints:
        hits, seen = [], set()
        for block in tree.css(block_css):
            a = block.css_first(title_css)
            if a is None:
                continue
            url = _absolute(a.attributes.get("href"), base)
            title = _anchor_text(a)
            if not url or not title or url in seen or not _on_site(url, hosts):
                continue
            seen.add(url)
            snippet_node = block.css_first(snippet_css) if snippet_css else None
            snippet = _text(snippet_node) if snippet_node is not None else _text(block).replace(title, " ", 1)
            hits.append(SiteHit(title=title, url=url, snippet=_cut(snippet)))
            if len(hits) >= HTML_HITS_MAX:
                break
        if hits:
            return hits
    return []


def _about(hits, tokens):
    """whether any hit names a query word (title, snippet or url): a page
    of articles that names none is the site's "nothing found" with its
    latest posts below, not results (a wordpress theme, 2026-11-24)."""
    return not tokens or any(any(t in f"{h.title} {h.snippet} {unquote(h.url)}".lower() for t in tokens) for h in hits)


# search highlights inside a word: "<strong class="highlight">Attachment</strong>s"
# read as "Attachment s" (simplemachines.org, 2026-11-24). removed before
# the page is read, as plain() does for the engines' snippets
# no part of a match crosses a "<" or ">": with [^>]* and [^"']* a span ran
# over every later tag, and 32 kb of "<span" took 37 s (2026-11-25)
_HIGHLIGHT_TAGS = re.compile(r"</?(?:em|mark|b|strong)\b[^<>]*>", re.I)
_HIGHLIGHT_SPANS = re.compile(r"""<span\b[^<>]*\bclass\s*=\s*["'][^"'<>]*(?:highlight|hilit|searchmatch|search-match|search-term)"""
                              r"""[^"'<>]*["'][^<>]*>([^<]*)</span>""", re.I)


def unhighlight(html):
    return _HIGHLIGHT_TAGS.sub("", _HIGHLIGHT_SPANS.sub(r"\1", html))


NO_ECHO = "the page does not show the query back"
# elements looked at for the query's echo: the box, the title and the
# headings come first; a page of thousands of nested "result" elements would
# have its text read once per element
ECHO_NODES_MAX = 2000


def echoes(tree, query, anywhere=False):
    """whether a results page shows the query back: in a search box, its
    title, a heading, or a search or results element ("12 results for
    ..."). a server-rendered results page does; a javascript search page
    served without its results does not, and the static teasers on it that
    happen to name a query word are no results (docs.docker.com/search,
    2026-11-24: two "latest docs" cards taken for hits). `anywhere`: the
    page's whole text counts, for a page a browser rendered, where a typed
    search box keeps its value out of the markup."""
    q = " ".join(query.lower().split())
    if not q:
        return True
    for i, node in enumerate(tree.css("input[value], textarea, title, h1, h2, h3, [class*=search], [class*=result], [id*=search]")):
        if i >= ECHO_NODES_MAX:
            break
        value = node.attributes.get("value") if node.tag == "input" else node.text(deep=True, separator=" ")
        if value and q in " ".join(unescape(value).lower().split()):
            return True
    body = tree.body if anywhere else None
    return body is not None and q in " ".join(body.text(deep=True, separator=" ").lower().split())


def html_hits(html, page_url, query, hosts=None, home=None, family="", search_url="", echo="strong"):
    """(hits, why none) of a results page: the links on the site that name
    the query (in their text, their url, or the result block around them),
    one per result block, in the page's order; the page's navigation, the
    homepage's repeated links, the search's own pagination and people's
    profiles left out. a platform whose results markup is known (HINTS) is
    read by that first; any other page must show the query back before its
    links count (`echo`: "strong" in a box, title or heading; "anywhere"
    in its text, for a rendered page; "" not at all). `why` is a note when
    there are hits: what of the page was left unread (HTML_HITS_MAX,
    HTML_LINKS_MAX)."""
    tokens = query_tokens(query) or {w for w in query.lower().split() if w}
    hosts = [h.removeprefix("www.") for h in (hosts or [_host(page_url)]) if h]
    # lexbor and text.strip: strip_tags freed the matches inside a match
    # twice, a double free in the modest backend (2026-10-20)
    tree = LexborHTMLParser(unhighlight(html))
    base_tag = tree.css_first("base[href]")
    base = urljoin(page_url, base_tag.attributes.get("href") or "") if base_tag is not None else page_url
    strip(tree.body or tree.root, ", ".join(_JUNK_TAGS))
    if family in HINTS:
        # the page's echo vouches for nothing here: "nothing found for
        # zzqx" shows the query too, above the latest posts
        hits = _hinted(tree, base, hosts, HINTS[family])
        if hits and _about(hits, tokens):
            return hits, ""
    if echo and not echoes(tree, query, anywhere=echo == "anywhere"):
        where = "anywhere in its text" if echo == "anywhere" else "in a search box, the title or a heading"
        return [], f"{NO_ECHO} ({where}): a javascript search page, or one that ignored it"
    chrome, repeated = home or (set(), {})
    search_parts = urlsplit(search_url) if search_url else None
    blocks, order, texts = {}, [], {}
    counts = {"links": 0, "navigation": 0, "off the site": 0, "own": 0}
    unread = 0
    for a in tree.css("a[href]"):
        if counts["links"] >= HTML_LINKS_MAX:
            unread += 1
            continue
        url = _absolute(a.attributes.get("href"), base)
        if not url:
            continue
        counts["links"] += 1
        if not _on_site(url, hosts):
            counts["off the site"] += 1
            continue
        text = _anchor_text(a)
        if len(text) < 2:
            continue
        if _is_chrome(a) or url in chrome or repeated.get(url) == text:
            counts["navigation"] += 1
            continue
        if url.split("#")[0] == (search_url or "").split("#")[0] or _search_link(url, search_parts, tokens) \
                or _searches(url, tokens):
            counts["own"] += 1
            continue
        if _PROFILE.search(url):
            continue
        block = _block(a, text, texts)
        key = block.mem_id
        if key not in blocks:
            blocks[key] = (block, [])
            order.append(key)
        low = text.lower()
        blocks[key][1].append((url, text, sum(t in low for t in tokens), any(t in unquote(url).lower() for t in tokens), a))
    hits, seen = [], set()

    def add(url, title, snippet):
        key = _variant(url.split("#")[0])
        if key not in seen:
            seen.add(key)
            hits.append(SiteHit(title=title, url=url, snippet=_cut(snippet, tokens=tokens)))

    for key in order:
        if len(hits) >= HTML_HITS_MAX:
            break
        block, found = blocks[key]
        titled = [f for f in found if f[2]]
        if len(titled) >= 2:
            # a list of results in one container: each link that names the
            # query is one, its parent's text the snippet unless the parent
            # is the whole list (that text belongs to every link in it)
            for url, text, _, _, a in titled:
                around = _cached_text(a.parent, texts) if a.parent is not None else ""
                add(url, text, around.replace(text, " ", 1) if len(around) <= 4 * SNIPPET_CHARS else "")
                if len(hits) >= HTML_HITS_MAX:
                    break
            continue
        block_text = _cached_text(block, texts)
        if titled:
            url, text = titled[0][:2]
            add(url, text, block_text.replace(text, " ", 1))
            continue
        # no link names the query, but the block's text (a post's body) or a
        # link's url does: its first substantial link is the result's title
        low = block_text.lower()
        if len(found) <= 8 and len(block_text) <= 2000 and (any(t in low for t in tokens) or any(f[3] for f in found)):
            first = next((f for f in found if len(f[1]) >= 12 and not f[1].replace(" ", "").replace(".", "").isdigit()), None)
            if first is not None:
                add(first[0], first[1], block_text.replace(first[1], " ", 1))
    if hits:
        cut = []
        if len(hits) >= HTML_HITS_MAX:
            cut.append(f"the page lists more results; the first {HTML_HITS_MAX} were read")
        if unread:
            cut.append(f"{unread} of its links after the first {HTML_LINKS_MAX} were not looked at")
        return hits, "; ".join(cut)
    left = counts["links"] - counts["off the site"] - counts["navigation"] - counts["own"]
    return [], (f"no result links that mention the query ({counts['links']} links: {counts['navigation']} navigation, "
                f"{counts['off the site']} off the site, {counts['own']} the search's own pages, {max(0, left)} "
                f"others without the query)")


# a tag; an unclosed "<" ends at the next one ("<[^>]+>" was quadratic on a
# run of "<", 2026-11-25)
_TAG = re.compile(r"<[^<>]+>")
_JS_SHELL = ("__next_data__", 'id="__next"', 'id="root"', 'id="app"', "ng-version", "data-reactroot", "window.__nuxt__",
             "enable javascript", "requires javascript", "javascript is disabled", "you need to enable javascript")


def looks_scripted(html):
    """whether a page that gave no results looks built by javascript (an app
    shell): a real browser may read what this client cannot."""
    low = html[:300_000].lower()
    text = len(_TAG.sub(" ", _drop_scripts(low)).split())
    return any(m in low for m in _JS_SHELL) or text < 150


# what a bot wall or a javascript challenge says on a page served with http
# 200, which fetch hands back as the page: pypi's "client challenge"
# (fastly, /_fs-ch-...), community.mybb.com's "please refresh to continue"
# (a reload once a cookie is set), both 2026-11-24. taken for the site's
# answer, such a page made every probe "not here", and the site was
# remembered as having no search for NONE_TTL_S. an app's <noscript>
# ("please enable javascript") is no refusal and does not count: mastodon's
# homepage says so above an api that answers plain clients. nor does
# cloudflare's /cdn-cgi/challenge-platform/ script, which it puts into
# ordinary pages too (community.nodebb.org's sign-in page, 2026-11-24); its
# challenge itself carries cf_chl (net.STRONG_MARKERS)
_CHALLENGE_PHRASES = ("client challenge", "please refresh to continue", "refresh the page to continue",
                      "checking if the site connection", "ddos-guard", "/_fs-ch-", "verify you are a human",
                      "attention required!", "one more step")
# a page of a few lines that reloads itself or sets a cookie by script: the
# check before the site (mybb's was 358 characters), not the site
_RELOADS = re.compile(r"""location\.reload|location\.replace\(|location\.href\s*=|window\.location\s*=|document\.cookie\s*="""
                      r"""|http-equiv\s*=\s*["']?refresh""", re.I)
# a challenge page shows a few lines; a page with more text than this is the
# site's own, whatever phrase it holds
CHALLENGE_MAX_TEXT = 1500


def _shown(html):
    """the visible words of a page, roughly and fast: scripts, styles and
    tags dropped."""
    return " ".join(_TAG.sub(" ", _drop_scripts(html[:400_000])).split())


def challenge(html):
    """the marker that makes an answer a bot wall or a javascript challenge
    instead of the site's answer, or "": only a page of a few lines counts."""
    text = html or ""
    if not text.lstrip().startswith("<") and "<html" not in text[:2000].lower():
        return ""
    if len(_shown(text)) > CHALLENGE_MAX_TEXT:
        return ""
    # the strong markers only: "captcha" is on every sign-in page that
    # says "protected by recaptcha", and a sign-in page is no wall to wait out
    low = text[:200_000].lower()
    return next((p for p in (*net.STRONG_MARKERS, *_CHALLENGE_PHRASES) if p in low), "")


def thin_home(html):
    """the reason a homepage is a wall in front of the site, not the site,
    or "": a challenge (challenge()), or a page of a few lines and hardly a
    link whose script reloads it or sets a cookie. an app's empty shell is
    the site's own page: its markup names the platform as well as any."""
    marker = challenge(html)
    if marker:
        return f"a bot wall or javascript challenge ({marker})"
    links = len(re.findall(r"<a\s[^<>]*href", html[:600_000], re.I))
    if links < 3 and len(_shown(html)) < 400 and _RELOADS.search(html[:50_000]):
        return "a bot wall: a page of a few lines that reloads itself or sets a cookie by script"
    return ""
