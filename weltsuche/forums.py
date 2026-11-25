"""forum threads read post by post.

a thread page is mostly chrome around its posts: navigation, a member card
per post (joined, posts, reputation), share and reaction buttons, "click to
expand..." under every quote. the article extractor kept 3,266 of 21,459
characters of a xenforo thread (2026-10-12), so the page came back as
its full visible text, chrome and all, with a member card's lines as the
author; of an ipb 3 thread it kept the text but dropped some posts whole,
and of a discourse thread every post's author and date. forum
software writes the same markup on every forum that runs it, so one reader
per software reads all of them, whatever the url. every reader gives the
same shape: the breadcrumb trail, the page, then each post opened with its
number, author, date and reactions, quotes as "> author: ..." lines.

markup each reader relies on, checked 2026-10-12:
- xenforo 2.2 and 2.3 (most small forums): `<html id="XF"
  data-template="thread_view">`; a post is `article.message[data-author]
  [data-content="post-ID"]`, its text `.message-body .bbWrapper` (the
  signature sits outside it), its date `.message-attribution-main
  time.u-dt[datetime]`, its number "#1" in `.message-attribution-opposite`;
  quotes `blockquote.bbCodeBlock--quote[data-quote][data-source="post: ID"]`;
  reactions `<bdi>` names in `.reactionsBar` plus "and N others".
- discourse, the view it serves
  clients without javascript: `<meta name="generator" content="Discourse
  ...">`; a post is `div.crawler-post[id="post_N"]` with
  `[itemprop=author] [itemprop=name]`, `.crawler-post-meta time[datetime]` and
  `div.post[itemprop=text]`; quotes `aside.quote[data-username][data-post=N]`;
  20 posts a page, the next one in `link[rel=next]`; no reactions in this view.
- invision power board 3: `<body id="ipboard_body">`; a post
  is `div.post_block[id="post_id_ID"]` (an ad slot is one with no ID) with `span.post_id a` ("#2"),
  `span.author`, `abbr.published[title]` and `div.post.entry-content`; quotes
  `blockquote.ipsBlockquote[data-author][data-cid=ID]`; "Page 2 of 5" in
  `.pagination .pagejump`.
- phpbb 3.2 and 3.3:
  `<body id="phpbb" class="section-viewtopic">`; a post is the
  `div[id="pID"]` around a `.content` (`div.post` in prosilver, another
  class in other themes), with its author's `.username` or
  `.username-coloured` and a `time[datetime]`; no post numbers, the page's
  offset is the url's `start`; quotes `blockquote` with the author's
  member link and `a[data-post-id]` in a `<cite>`; "page 1 of 1" in bold, or
  `li.active` and `a[rel=next]` in `.pagination`.
- invision community 4 and 5: `<body data-pagecontroller="topic">`; a post is
  `article[id="elComment_ID"]` with its author in
  `.ipsEntry__username .ipsUsername` (5) or `.cAuthorPane_author strong`
  (4), its date in a `time[datetime]` and its text in
  `[data-role=commentContent]`; no post numbers and a page size each forum
  sets, so posts are numbered on the first page only; quotes
  `blockquote.ipsQuote[data-ipsquote-username]
  [data-ipsquote-contentcommentid]`; reactions `.ipsReact_reactCount`.

not read here, so the article extractor reads them as before: vbulletin,
smf, mybb, discuz, flarum, nodebb, xenforo 1, and discourse's javascript app
view (what it serves a browser that runs scripts).
"""

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from urllib.parse import parse_qs, urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser

from .text import outermost, strip, tidy, visible_text

# a quote stands in the post's text as a placeholder while the text is
# taken, then comes back as its own "> " lines; private-use code points are
# rare in real text (text.py uses U+E000 and U+E001 for <pre> blocks)
_QUOTE_OPEN, _QUOTE_CLOSE = chr(0xE002), chr(0xE003)
_QUOTE = re.compile(f"{_QUOTE_OPEN}(\\d+){_QUOTE_CLOSE}")
# a digit first: "and ... others" matched no number and raised ValueError (2026-11-24)
_OTHERS = re.compile(r"and (\d[\d,.]*\s*[kKmM]?) others?\b")
# a count as a forum writes it: "1,234", "1.2K", "3M"
_COUNT = re.compile(r"(\d[\d,.]*)\s*([kKmM]?)")
_PAGE_OF = re.compile(r"page (\d+) of (\d+)", re.I)
_IPS_PAGE = re.compile(r"/page/(\d+)/?$")

# how much of a quoted post on the same page is kept in the reply that quotes it
QUOTE_EXCERPT_CHARS = 160

# what each known software's thread page carries, in any attribute quoting
# (an ipb 3 forum writes <body id='ipboard_body'>, a phpbb one
# <body id=phpbb>, seen 2026-10-12); a page with none of it is not parsed here at all, and
# every page fetch passes through. attribute names are case-blind in html:
# invisioncommunity.com writes data-pageController (seen live 2026-11-24),
# so that letter is spelled both ways; re.I, or a \b opening each branch,
# made the search of a 2 mb page cost 0.1 to 0.2 s, an attribute's leading
# whitespace 0.04 s
_SIGNS = re.compile(r"""(?:\sid=["']?(?:XF|ipboard_body|phpbb)|\scontent=["']?Discourse|\sdata-page[cC]ontroller=["']?topic)\b""")


@dataclass
class _Quotes:
    """how one software marks a quote: the selector; per quote node its
    author and the id of the post it quotes (functions of the node); the
    node inside it that holds its text; and what to drop from that text
    (phpbb writes "x wrote:" in a <cite> inside it)."""
    selector: str
    author: Callable
    source: Callable
    content: tuple = ()
    drop: tuple = ()


def _by(name):
    """a quote's author or source read from one of its attributes."""
    return lambda node: node.attributes.get(name) or ""


@dataclass
class _Thread:
    software: str
    posts: list                  # (number, author, date, reactions, text)
    trail: list = field(default_factory=list)
    title: str = ""              # when og:title names the site, not the thread
    page: int = 1
    pages: int = 0               # 0: not known
    next_url: str = ""


def _attr(tree, selector, name):
    node = tree.css_first(selector)
    return (node.attributes.get(name) or "").strip() if node is not None else ""


def _text(tree, selector):
    node = tree.css_first(selector)
    return " ".join(node.text().split()) if node is not None else ""


def _day(stamp):
    """the date of an iso timestamp (2025-04-04T06:23:08-0500)."""
    return stamp[:10] if re.match(r"\d{4}-\d{2}-\d{2}", stamp or "") else ""


def _digits(value):
    return re.sub(r"\D", "", value or "")


def _count(value):
    """a reaction count as written: "1.2K" was read as 12 by its digits
    (review 2026-11-25); 0 for none."""
    m = _COUNT.search(value or "")
    if m is None:
        return 0
    number, unit = m.groups()
    if not unit:
        return int(_digits(number))
    try:
        return round(float(number.replace(",", ".")) * (1_000 if unit in "kK" else 1_000_000))
    except ValueError:
        return int(_digits(number))  # "1.234.5K": no number float reads, its digits then


def _post_text(body, quotes, numbers):
    """the text of a post body, each quote as "> author: ..." lines. a quote
    of a post on the same page (`numbers`: post id -> number) is cut to its
    start and points to that post: replies quote whole posts, and a thread
    read whole repeated them several times over. a quote inside a quote is
    part of the outer one's text."""
    # the outer quotes, chosen before any is replaced: replacing one removes
    # the quotes inside it from the tree
    outer = outermost(body.css(quotes.selector), body)
    found = []
    for node in outer:
        content = next((n for n in (node.css_first(s) for s in quotes.content) if n is not None), node)
        author, source = " ".join(quotes.author(node).split()), numbers.get(_digits(quotes.source(node)))
        for selector in quotes.drop:
            strip(content, selector)
        lines = visible_text(content.html).splitlines() or [""]
        if source:
            start = " ".join(lines)
            cut = start[:QUOTE_EXCERPT_CHARS].rsplit(" ", 1)[0] + " …" if len(start) > QUOTE_EXCERPT_CHARS else start
            lines = [f"({source} above) {cut}"]
        lines[0] = f"{author}: {lines[0]}" if author else lines[0]
        found.append("\n".join(f"> {line}" for line in lines))
        node.replace_with(f"{_QUOTE_OPEN}{len(found) - 1}{_QUOTE_CLOSE}")
    text = visible_text(body.html)
    # the page can write the marks itself (&#xE002;9&#xE003;): one with no
    # quote behind it stays as written, it raised IndexError (2026-11-24)
    return tidy(_QUOTE.sub(lambda m: "\n" + found[int(m.group(1))] + "\n" if int(m.group(1)) < len(found) else m.group(0),
                           text)) if found else text


# -- xenforo 2 ------------------------------------------------------------------

_XF_QUOTES = _Quotes("blockquote.bbCodeBlock--quote", _by("data-quote"), _by("data-source"),
                     (".bbCodeBlock-expandContent", ".bbCodeBlock-content"))


def _xf_reactions(post):
    """'12 reactions (JFL, +1)', or "" for none."""
    bar = post.css_first(".reactionsBar")
    if bar is None:
        return ""
    more = _OTHERS.search(" ".join(bar.text().split()))
    count = len(bar.css("bdi")) + (_count(more.group(1)) if more else 0)
    if not count:
        return ""
    kinds = [k for k in (img.attributes.get("title") or img.attributes.get("alt") or "" for img in bar.css(".reactionSummary img")) if k]
    return f"{count} reaction{'s' if count > 1 else ''}" + (f" ({', '.join(kinds)})" if kinds else "")


def _xenforo(tree, url):
    found = []
    for post in tree.css('article.message[data-content^="post-"]'):
        body = post.css_first(".message-body .bbWrapper")
        if body is not None:
            number = next((a.text(strip=True) for a in post.css(".message-attribution-opposite a")
                           if a.text(strip=True).startswith("#")), "")
            found.append((post, body, number))
    numbers = {_digits(post.attributes.get("data-content")): number for post, _, number in found if number}
    posts = []
    for post, body, number in found:
        stamp = _attr(post, ".message-attribution-main time.u-dt", "datetime") or _attr(post, "time.u-dt", "datetime")
        posts.append((number, (post.attributes.get("data-author") or "").strip(), _day(stamp), _xf_reactions(post),
                      _post_text(body, _XF_QUOTES, numbers)))
    crumbs = tree.css_first(".p-breadcrumbs")
    trail = [" ".join(n.text().split()) for n in crumbs.css("li span[itemprop=name]")] if crumbs is not None else []
    thread = _Thread("xenforo", posts, trail)
    nav = tree.css_first(".pageNav-main")
    if nav is not None:
        here = nav.css_first(".pageNav-page--current")
        thread.page = int(here.text(strip=True)) if here is not None and here.text(strip=True).isdecimal() else 1
        thread.pages = max([int(t) for t in (n.text(strip=True) for n in nav.css("li")) if t.isdecimal()], default=thread.page)
    thread.next_url = _attr(tree, "link[rel=next]", "href")
    return thread


# -- discourse ------------------------------------------------------------------

_DISCOURSE_QUOTES = _Quotes("aside.quote", _by("data-username"), _by("data-post"), ("blockquote",))


def _discourse(tree, url):
    topic = _digits(urlsplit(url).path.rstrip("/").rsplit("/", 1)[-1])
    found = []
    for post in tree.css('div.crawler-post[id^="post_"]'):
        body = post.css_first("div.post[itemprop=text]")
        # a post with no number became "#", and a quote of another topic,
        # its data-post emptied below, pointed at it (2026-11-24)
        if body is not None and _digits(post.attributes.get("id")):
            found.append((post, body, f"#{_digits(post.attributes.get('id'))}"))
    # a quote names its post by number within its topic
    numbers = {number[1:]: number for _, _, number in found}
    posts = []
    for post, body, number in found:
        for quote in body.css(_DISCOURSE_QUOTES.selector):
            if (quote.attributes.get("data-topic") or topic) != topic:
                # a post of another topic is not on this page, whatever its number
                quote.attrs["data-post"] = ""
        posts.append((number, _text(post, "[itemprop=author] [itemprop=name]"),
                      _day(_attr(post, ".crawler-post-meta time[datetime]", "datetime")), "",
                      _post_text(body, _DISCOURSE_QUOTES, numbers)))
    page = parse_qs(urlsplit(url).query).get("page", ["1"])[0]
    return _Thread("discourse", posts, page=int(page) if page.isdecimal() else 1, next_url=_attr(tree, "link[rel=next]", "href"))


# -- invision power board 3 -----------------------------------------------------

_IPB3_QUOTES = _Quotes("blockquote.ipsBlockquote", _by("data-author"), _by("data-cid"))


def _ipb3(tree, url):
    found = []
    for post in tree.css('div.post_block[id^="post_id_"]'):
        body = post.css_first("div.post.entry-content")
        # an ad slot between the posts is a post block whose id has no number
        if body is not None and _digits(post.attributes.get("id")):
            found.append((post, body, _text(post, "span.post_id a")))
    numbers = {_digits(post.attributes.get("id")): number for post, _, number in found if number}
    posts = [(number, _text(post, "span.author"), _day(_attr(post, "abbr.published", "title")), "",
              _post_text(body, _IPB3_QUOTES, numbers)) for post, body, number in found]
    trail = [re.sub(r"^→\s*", "", " ".join(n.text().split())) for n in tree.css("#breadcrumb li")]
    thread = _Thread("invision power board 3", posts, list(dict.fromkeys(t for t in trail if t)))
    jump = _PAGE_OF.search(_text(tree, ".pagination .pagejump"))
    if jump:
        thread.page, thread.pages = int(jump.group(1)), int(jump.group(2))
    thread.next_url = _attr(tree, "link[rel=next]", "href")
    return thread


# -- phpbb 3 --------------------------------------------------------------------

def _phpbb_quote_author(node):
    cite = node.css_first("cite")
    member = cite.css_first('a[href*="memberlist"]') if cite is not None else None
    return member.text() if member is not None else ""


def _phpbb_quote_source(node):
    return _attr(node, "cite a[data-post-id]", "data-post-id")


_PHPBB_QUOTES = _Quotes("blockquote", _phpbb_quote_author, _phpbb_quote_source, drop=("cite",))


def _phpbb(tree, url):
    crumbs = tree.css_first(".breadcrumbs")
    thread = _Thread("phpbb", [], [" ".join(n.text().split()) for n in crumbs.css(".crumb")] if crumbs is not None else [],
                     _text(tree, "h2.topic-title"))
    nav = tree.css_first(".pagination")
    if nav is not None:
        here = nav.css_first("li.active")
        bold = [int(b.text(strip=True)) for b in nav.css("strong") if b.text(strip=True).isdecimal()]
        if here is not None and here.text(strip=True).isdecimal():
            thread.page = int(here.text(strip=True))
            thread.pages = max([int(t) for t in (n.text(strip=True) for n in nav.css("li")) if t.isdecimal()], default=thread.page)
        elif len(bold) == 2:
            # a single page says "page 1 of 1" in bold numbers
            thread.page, thread.pages = bold
        thread.next_url = _attr(nav, "a[rel=next]", "href")
    # phpbb numbers no post. `start` is the offset of this page's first one;
    # a link to a post (?p=ID) on a later page has none, and its posts are
    # left unnumbered rather than counted from 1 (a phpbb thread's page 174
    # came back as #1 to #5, 2026-10-12)
    start = parse_qs(urlsplit(url).query).get("start", [""])[0]
    # isdecimal: "²" (?start=%C2%B2) is a digit to isdigit and raised in int() (2026-11-24)
    offset = int(start) if start.isdecimal() else 0 if thread.page == 1 else None
    found = []
    # a post is the element with id "pID" around the post's .content: a
    # div.post in prosilver, a div.timeline-post in another theme
    for post in tree.css('div[id^="p"]'):
        body = post.css_first(".content")
        if body is not None and re.fullmatch(r"p\d+", post.attributes.get("id") or ""):
            found.append((post, body, f"#{offset + len(found) + 1}" if offset is not None else ""))
    numbers = {_digits(post.attributes.get("id")): number for post, _, number in found if number}
    thread.posts = [(number, _text(post, ".username, .username-coloured"), _day(_attr(post, "time[datetime]", "datetime")), "",
                     _post_text(body, _PHPBB_QUOTES, numbers)) for post, body, number in found]
    return thread


# -- invision community 4 and 5 ---------------------------------------------------

_IPS_QUOTES = _Quotes("blockquote.ipsQuote", _by("data-ipsquote-username"), _by("data-ipsquote-contentcommentid"),
                      (".ipsQuote_contents",))


def _ips_reactions(post):
    counts, kinds = 0, []
    for item in post.css(".ipsReact_reactCount"):
        spans = [s.text(strip=True) for s in item.css("span")]
        counts += _count(spans[-1]) if spans else 0
        kind = _attr(item, "img", "alt")
        if kind:
            kinds.append(kind)
    return f"{counts} reaction{'s' if counts > 1 else ''}" + (f" ({', '.join(kinds)})" if kinds else "") if counts else ""


def _invision(tree, url):
    page = _IPS_PAGE.search(urlsplit(url).path)
    page = int(page.group(1)) if page else 1
    found = [(post, body) for post in tree.css('article[id^="elComment_"]')
             if (body := post.css_first("[data-role=commentContent]")) is not None]
    # invision numbers no post, and how many a page holds is a forum's
    # setting: posts are numbered on the first page only
    numbers = {_digits(post.attributes.get("id")): f"#{i + 1}" for i, (post, _) in enumerate(found)} if page == 1 else {}
    posts = []
    for post, body in found:
        author = (_text(post, ".ipsEntry__username .ipsUsername") or _text(post, ".cAuthorPane_author strong")
                  or _text(post, "[itemprop=author] [itemprop=name]"))
        stamp = _attr(post, ".ipsComment_meta time", "datetime") or _attr(post, "time[datetime]", "datetime")
        posts.append((numbers.get(_digits(post.attributes.get("id")), ""), author, _day(stamp), _ips_reactions(post),
                      _post_text(body, _IPS_QUOTES, numbers)))
    thread = _Thread("invision community", posts, page=page)
    pages = _attr(tree, "ul.ipsPagination", "data-pages")
    thread.pages = int(pages) if pages.isdecimal() else 0
    thread.next_url = _attr(tree, "link[rel=next]", "href")
    return thread


# -- the reply --------------------------------------------------------------------

def _software(tree):
    """the reader for this page's forum software, or None."""
    root = tree.css_first("html")
    if root is not None and root.attributes.get("id") == "XF" and (root.attributes.get("data-template") or "").startswith("thread_view"):
        return _xenforo
    if _attr(tree, 'meta[name="generator"]', "content").startswith("Discourse") and tree.css_first("div.crawler-post"):
        return _discourse
    body = tree.body.attributes if tree.body is not None else {}
    if body.get("id") == "ipboard_body" and tree.css_first("div.post_block"):
        return _ipb3
    if body.get("id") == "phpbb" and "section-viewtopic" in (body.get("class") or ""):
        return _phpbb
    if body.get("data-pagecontroller") == "topic" and tree.css_first('article[id^="elComment_"]'):
        return _invision
    return None


def thread(html, url):
    """(text, meta, notes) of a forum thread page whose software is known,
    else None: the page is read like any other then."""
    if not _SIGNS.search(html):
        return None
    tree = LexborHTMLParser(html)
    reader = _software(tree)
    found = reader(tree, url) if reader else None
    if found is None or not found.posts:
        return None
    where = f"page {found.page} of {found.pages}" if found.pages > 1 else f"page {found.page}" if found.page > 1 else ""
    blocks = [" › ".join(t for t in found.trail if t), where]
    for number, author, date, reactions, text in found.posts:
        blocks.append(" · ".join(h for h in (number, author, date, reactions) if h) + "\n" + text)
    count = f"{len(found.posts)} post{'s' if len(found.posts) > 1 else ''}"
    opened = ["number" if any(post[0] for post in found.posts) else "", "author", "date",
              "reactions" if any(post[3] for post in found.posts) else ""]
    opened = [o for o in opened if o]
    note = (f"read as a forum thread ({found.software}): {count}, oldest first, each opened with its "
            f"{', '.join(opened[:-1])} and {opened[-1]}")
    if where:
        note += f"; {where}"
    if found.next_url and (not found.pages or found.page < found.pages):
        note += f"; the next page is {urljoin(url, found.next_url)}"
    meta = {
        "title": found.title or _attr(tree, 'meta[property="og:title"]', "content") or _text(tree, "title"),
        "author": found.posts[0][1] if found.page == 1 else "",
        "date": found.posts[0][2] if found.page == 1 else "",
        "sitename": _attr(tree, 'meta[property="og:site_name"]', "content"),
        "description": _attr(tree, 'meta[name="description"]', "content") or _attr(tree, 'meta[property="og:description"]', "content"),
    }
    return "\n\n".join(b for b in blocks if b), meta, [note]
