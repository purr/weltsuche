"""`research`: several searches and the best pages they found, read, in one
tool call. the turn a model spends reading the search results and picking
urls, and the second tool call to fetch them, are saved; with `focus` only
the passages that matter come back.

pages are picked round-robin across the searches (the first hit of every
search, then the second of every search, ...), so a question searched in four
languages reads sources of all four, at most `per_site` from one site (a
domain, or a doi link's registrant), and a page or paper the searches list
at several addresses once. a page that could not be read gives its place to
the next result in that order as soon as it fails, one each, while the
deadline leaves time for it; a result from a site that has walled one of
the pages by then gets no such place. so does a page that turns out to be
one read already under another address (two dois of one article), which is
left out. while the pages read leave a whole share of their text unused, a
search limited to sites reads its next hits past per_site. every result
that was not read is named in `skipped` with the reason.
"""

import asyncio
import datetime
import logging
import re
import time
from urllib.parse import urlsplit

from . import angles, net, nextcalls
from . import browser as browser_mod
from . import dorks as dorks_mod
from . import engines as engines_mod
from . import fetch as fetch_mod
from . import search as search_mod
from . import sites as sites_mod
from .engines import google_news
from .models import FetchRequest, Hit, ResearchReply, SearchReply, reply_json
from .text import chars_for

log = logging.getLogger("weltsuche.research")

READ_MAX = 30
# the page text one research reply carries by default, split over the pages
# read: at most PAGE_MAX_CHARS a page (30 pages get 4000 each; fit keeps the
# whole reply under REPLY_MAX_CHARS with the searches), and its part of the
# tokens these characters of english cost (text.tokens). in the tokens of
# 6000 english characters, the teardown and the forum post of evals
# obscure-redmi-buds4pro-teardown and obscure-clien-r-engine-washer (5,936
# and 4,846 characters) came as 1,880 and 1,995, without the passages the
# cases ask for; at read=4 a page's part is 7,500 tokens (_sized)
PAGES_BUDGET_CHARS = 120_000
# a page read by search gets at most as much as fetch gives it (FETCH_MAX_CHARS, a setting), and never more than
# this; 6000 until 2026-12-09
PAGE_MAX_CHARS = 12_000
# the longest reply as sent (models.reply_json): server.REPLY_MAX_CHARS, 200,000, the size server.py declares for
# search, less room for the untrusted line it puts in front (a test ties the two; research cannot import server,
# which imports it). 8 queries of 100 hits came to 683,000 characters, and 8 of 20 with read=10 to 224,000, which
# claude code saves to a file and shows the model a 2 kb preview of (review 2026-12-09)
REPLY_MAX_CHARS = 198_000
# the pages keep their share: a reply past REPLY_MAX_CHARS cuts its snippets to SNIPPET_CUT characters first,
# then each search's last hits down to HITS_KEPT, then the pages' text in proportion, in FIT_PASSES at most (fit)
SNIPPET_CUT = 280
HITS_KEPT = 10
FIT_PASSES = 6
# search hits that are not worth a page read: the engines' own pages, and
# video pages whose text is a player (youtube is read through its transcript
# route, so it stays)
_NOT_PAGES = ("google.com/search", "bing.com/search", "duckduckgo.com/", "startpage.com/", "yandex.ru/search",
              # baidu's results pages by host: "baidu.com/s?" also took baijiahao.baidu.com/s?id=, an
              # article (eval science-zh-diabetes-prevalence-guideline)
              "//www.baidu.com/s?", "//m.baidu.com/s?", "//baidu.com/s?")
# a page read without focus that is longer than its share comes as its
# passages for the query that found it, less its title's words when those
# name more passages than fit (_refocused): the first slice of a long pdf is
# its cover and contents (eval science-ja-salt-intake-2019-mhlw: the numbers
# asked for sat on pdf pages 24 and 25 of 41, past the 6000 characters read)
REFOCUS_WAIT_S = 30
# a thread's opening post, or a q&a page's question and best-scored answers, lead such a page's passages, in at
# most this part of its share (_lead); its passages for the query fill the rest. by the passages alone, the
# reddit thread of eval social-reddit-prod-db-first-day came as comments on "CTO" and "legal" without the post's
# story, and the stack overflow question of eval dev-so-err-0308010c without the answers that give the fix,
# which do not name the error. both leads fit half of a share of 6000 whole: the story is the 2,596 characters
# before the comments, and the fix sits in the best answer, 1,889 characters after a first passage of the
# question of 544 (2026-11-28)
LEAD_SHARE = 0.5
# research keeps FETCH_MANY_DEADLINE_S as a whole: with pages to read its
# searches end READ_MIN_S before it at the latest, and a second read
# (_sized, _refocused) is begun only with SECOND_READ_MIN_S left
READ_MIN_S = 60
SECOND_READ_MIN_S = 5
# the searches' share of a call shorter than READ_MIN_S leaves them: with
# FETCH_MANY_DEADLINE_S at 70 s they had 10 s, and most queries came back
# "not started" (log, 2026-11-30)
SEARCH_SHARE = 0.4
# the second reads keep at most this share of the call (REFOCUS_WAIT_S
# otherwise): at a call of 105 s, 30 s of it left the first reads 28 s
SECOND_READ_SHARE = 0.15
# one page read gets this long at most, so a walled page gives its slot to
# the next result instead of taking FETCH_DEADLINE_S (120 s) of the call
# (log, 2026-11-30: research p50 84 s, p90 134 s)
PAGE_READ_S = 45
# the reads in place of pages that could not be read, and the reads past
# per_site of a search limited to sites, begin only with REPLACE_MIN_S left
# past the REFOCUS_WAIT_S they keep for the second reads, when any can follow
REPLACE_MIN_S = 20
# after the first round, while time is left before the reads, a search of the
# default engines is asked from more angles (_angled), fused into it by
# reciprocal rank (angles.fuse): the deep set for a thin one (fewer than
# WIDEN_BELOW results: a thin answer cost the model a second call to widen it
# itself), and for one without site or file type operators the angles of
# angles.variants: the category its results name (angles.category_phrase) as
# "best <category> <year>", "<category> forum", "<category> review" and the
# query with "forum" on ANGLE_ENGINES fast web engines, and the category (else
# the query) with "experience" on the discussion lane; another language, the
# query with its own forum and review words; before those, a manual's pdf
# (ANGLE_PDF). the literal query of a product
# found shops, and the thread, the roundup and the forum threads asked for came
# only for these (2026-12-01). a call asks ANGLE_SEARCHES such searches at most,
# the first searches' first, since each costs requests of engines that
# rate-limit this client; 0 turns them off
ANGLE_SEARCHES = 8
ANGLE_ENGINES = 2
ANGLE_RESULTS = 20
WIDEN_BELOW = 3
# the least time worth the angles; less is left to the reads
ANGLE_MIN_S = 10
# the defaults of research, and of search with read=N, which runs it
PER_SITE = 2
RESULTS = 8
# skipped entries listed in a reply; the rest are counted
SKIPPED_SHOWN = 40
# the publisher's address in a google news hit's snippet, "Publisher (https://publisher.example) · date"
_PUBLISHER = re.compile(r"\((https?://[^\s()]+)\)")


def _site(hit):
    """the site a hit's page counts under for per_site: the registrable
    domain (news.bbc.com and www.bbc.com are one site, review 2026-11-24),
    and for a doi link its registrant, as fetch_many queues it
    (fetch.host_key: "doi.org/10.1056" is nejm's, "doi.org/10.1200" asco's).
    a google news link counts under the publisher its snippet names, whose
    page fetch reads: as google.com, read=6 read two of six such hits, each
    from another publisher (review 2026-11-27)."""
    try:
        publisher = _PUBLISHER.search(hit.snippet) if google_news.article_id(hit.url) else None
        url = publisher.group(1) if publisher else hit.url
        # as one site, doi.org, every doi link counted against one per_site: per_site=2 kept the third and
        # fourth paper of four publishers out (2026-11-28). host_key names a registrant after "doi.org/"
        key = fetch_mod.host_key(url)
        return key if "/" in key else browser_mod.site_of(url)
    except ValueError:
        # an engine's "http://[::1/x" raised out of the whole research call
        # (2026-11-27): no host, a site of its own
        return hit.url


def _past(url, read):
    return f"{url}: past read={read}"


def _keys(hit, titles):
    """what a hit counts as when research reads each page once: its address,
    its paper (search.hit_key) and the paper's title as the merge joins it
    (`titles`, search.title_keys). by its address alone, a paper that the
    searches list at pubmed's page and at doi.org is read twice; by its
    paper alone, so is one search's hit on pubmed's page without a doi and
    pubmed's own hit with the doi in another."""
    title = titles.get(id(hit))
    return {search_mod.normalize_url(hit.url), search_mod.hit_key(hit), *([title] if title else [])}


def _pages(searches, papers=frozenset()):
    """the page a hit of `searches` is, as a function of the hit: hits that
    share a key (_keys) are one page, and so are two that each share one
    with a third. by shared keys alone, web's hit on pubmed's page and
    crossref's doi.org link of one paper are two pages when pubmed's own
    hit, which names both, comes after them in pick's order. `papers`: the
    engines whose hits are papers (search._paper_engines)."""
    parent = {}

    def root(key):
        while parent.setdefault(key, key) != key:
            key = parent[key]
        return key

    # one paper's crossref hit with its doi in one search and its arxiv hit without one in another were two
    # pages, read twice (TODO.md, 2026-11-29; fixed 2026-11-30)
    titles = search_mod.title_keys([s.results for s in searches], papers)
    for s in searches:
        for hit in s.results:
            first, *rest = map(root, _keys(hit, titles))
            for key in rest:
                parent[key] = first
    return lambda hit: root(search_mod.hit_key(hit))


def _sensitive(url):
    try:
        # Google News RSS article IDs resemble tokens. Only exempt the public resolver path here.
        parts = urlsplit(url)
        if (parts.scheme == "https" and parts.netloc.lower() == "news.google.com" and not parts.fragment
                and re.fullmatch(r"/rss/articles/CBM[A-Za-z0-9_-]+", parts.path)):
            return fetch_mod._named_secret(url)
        return fetch_mod._holds_secret(url)
    except ValueError:
        return True


def _withheld(url):
    """pick's line for a link _sensitive keeps out of the reads: its host and
    first path segment when that holds no secret, never the token itself."""
    try:
        parts = urlsplit(url)
        shown = parts.hostname or ""
        first = next((seg for seg in parts.path.split("/") if seg), "")
        if first and not fetch_mod._holds_secret(f"https://{shown}/{first}"):
            shown += "/" + first
    except ValueError:
        return "a link that does not parse: not read"
    return f"{shown}/…: not read, its address carries a login, a secret or a token"


def pick(searches, read, per_site, papers=frozenset()):
    """(urls to read in order, each with the search that found it; skipped
    lines; spares: the urls past `read` that come next in the same order,
    per_site counted on, to read in place of pages that could not be read).
    round-robin over the searches' ranked results; `papers` as _pages
    takes it."""
    picked, seen, per, skipped, spares, withheld = [], set(), {}, [], [], set()
    queues = [list(s.results) for s in searches]
    page_of = _pages(searches, papers)
    origin = {}
    rank = 0
    while any(rank < len(q) for q in queues):
        for i, q in enumerate(queues):
            if rank >= len(q):
                continue
            hit: Hit = q[rank]
            page = page_of(hit)
            if page in seen:
                continue
            if _sensitive(hit.url):
                # named once per page, after the dedup: a generic line came once per search that listed it
                if page not in withheld:
                    withheld.add(page)
                    skipped.append(_withheld(hit.url))
                continue
            seen.add(page)
            if any(n in hit.url for n in _NOT_PAGES):
                skipped.append(f"{hit.url}: a search engine's own page")
                continue
            site = _site(hit)
            # a search limited to sites is capped too: read past per_site, its third recht.bund.de pdf, the trap
            # of eval general-de-geg-2023-bgbl, took the place of the page with the date asked for (2026-11-28).
            # a caller sets per_site for more of one site
            capped = per.get(site, 0) >= per_site
            if len(picked) >= read:
                skipped.append(_past(hit.url, read))
                if not capped:
                    per[site] = per.get(site, 0) + 1
                    spares.append(hit.url)
                    origin[hit.url] = searches[i]
                continue
            if capped:
                skipped.append(f"{hit.url}: per_site={per_site} already read from {site}")
                continue
            per[site] = per.get(site, 0) + 1
            picked.append(hit.url)
            origin[hit.url] = searches[i]
        rank += 1
    return picked, origin, skipped, spares


def _walled(url, page, site_of):
    """the sites on which `page`, read for `url`, walled this client off
    (fetch._refused: a bot wall, a 403 and its kin, an error page with a
    wall's marker; no page that is gone or a host that is down), [] when it
    is no wall. `site_of(url)`: the site `url` counts under."""
    if not (page.error and fetch_mod._refused(page)):
        return []
    if not page.via:
        return [site_of(url)]
    # under the site it led to: doi.org/10.1200/... walled as dailynews.ascopubs.org, and the next doi.org link
    # led to scienceopen.com (2026-11-28). a doi link's registrant leads to the same publisher again (_site)
    led = _site(Hit(title="", url=page.via))
    return [led, site_of(url)] if "/" in fetch_mod.host_key(url) else [led]


# pages with the same text are one page only past this length: a few words
# ("no results", a notice) are what two pages of one template share
SAME_TEXT_MIN_CHARS = 500


def _page_keys(page):
    """(key, why) of each way research knows `page` again under another
    address: the page a link led to (`via`, else its own address); for an
    api's page its answer at one api address, as that address alone names
    no page (youtube's player api reads every video, bluesky's thread api
    every post); and a text past SAME_TEXT_MIN_CHARS."""
    if page.kind == "api":
        out = [(("api", search_mod.normalize_url(page.via), page.text), f"both read from {page.via}")] if page.via else []
    else:
        at = page.via if page.via.startswith(("http://", "https://")) else page.url
        out = [(("at", search_mod.normalize_url(at)), f"both led to {at}")]
    if len(page.text) >= SAME_TEXT_MIN_CHARS:
        out.append((("text", page.text), "the same text"))
    return out


class _Once:
    """the pages one research call read, each by every way it is known
    again (_page_keys): a later page with one of them is one of those under
    another address. research knows a page by its hit's address and doi
    only, and the two dois of one article, 10.36469/001c.120954 and
    10.36469/jheor.2024.120954, led to one jheor.org page of 28,730
    characters, which was read twice; so was a stack exchange question
    under its address with and without its title's words, both through
    api.stackexchange.com/2.3/questions/69692842 (2026-11-28)."""

    def __init__(self):
        self.seen = {}
        # url -> (the url of the page it is, why)
        self.same = {}

    def landed(self, url, page):
        """records `page`, read for `url`: True when it is a page read
        before, which same[url] names."""
        if page.error or not page.text:
            return False
        keys = _page_keys(page)
        for seen, why in keys:
            other = self.seen.get(seen)
            if other is not None and other != url:
                self.same[url] = (other, why)
                return True
        for seen, _ in keys:
            self.seen.setdefault(seen, url)
        return False

    def line(self, url):
        other, why = self.same[url]
        return f"{url}: the same page as {other} ({why}), read once"

    def drop(self, *lists):
        """`lists` (requests, then their pages and the like, in step) without
        the entries of the pages read before; the first holds requests."""
        keep = [i for i, r in enumerate(lists[0]) if r.url not in self.same]
        return [[seq[i] for i in keep] for seq in lists]


def _next_hits(limited, n, page_of, allowed):
    """up to `n` (hit, search, sites) of the searches limited to sites in
    `limited` ((search, sites) pairs) that `allowed` lets through (pages not
    read yet, sites that walled none), one each of the pages `page_of`
    (_pages) names, the next one of each search in turn."""
    queues = [[h for h in s.results if not _sensitive(h.url) and not any(x in h.url for x in _NOT_PAGES)
               and allowed(h)] for s, _ in limited]
    out, seen = [], set()
    for rank in range(max(map(len, queues), default=0)):
        for (s, sites), queue in zip(limited, queues):
            if rank < len(queue) and len(out) < n and page_of(queue[rank]) not in seen:
                seen.add(page_of(queue[rank]))
                out.append((queue[rank], s, sites))
    return out


async def _read(rt, requests, seconds, replace=None):
    """fetch_many of `requests` within `seconds`, what is left of research's
    own deadline, not a fresh FETCH_MANY_DEADLINE_S, each page within
    PAGE_READ_S of it; `replace` as fetch_many takes it."""
    left = "what was left of research's FETCH_MANY_DEADLINE_S"
    reader = search_mod.with_limits(rt, why=left, FETCH_MANY_DEADLINE_S=seconds)
    page_s = min(seconds, PAGE_READ_S, float(rt.config.FETCH_DEADLINE_S))
    reader = search_mod.with_limits(reader, why=left if page_s == seconds else "research.PAGE_READ_S, a page's share",
                                    FETCH_DEADLINE_S=page_s)
    return await fetch_mod.fetch_many(reader, requests, replace=replace)


def _uncached(page):
    """whether a second read of `page` would read it anew: a partial page is
    kept nowhere but in the call's own pages (fetch.one_call), so inside a
    call it comes from there. a long pdf read in part stayed its first slice,
    though the call held its pages (2026-11-30)."""
    return page.partial and not fetch_mod.in_call()


async def _sized(rt, request, page, tokens, wait=REFOCUS_WAIT_S):
    """(request, page) with the share counted as fetch counts it, in tokens
    (text.chars_for): when `tokens` of its script (its part of
    PAGES_BUDGET_CHARS) hold less of it than it came with, it comes again
    from the page cache, shorter, at most `request.max_chars` characters. as
    it came when that changes nothing, or when a second read is no cache hit
    (partial, onion). waits `wait` seconds at most."""
    if page.error or _uncached(page) or not page.text or net.holds_onion(request.url):
        return request, page
    share = min(request.max_chars, chars_for(page.text, tokens))
    if share >= request.max_chars * 0.99 or len(page.text) <= share:
        return request, page
    request = request.model_copy(update={"max_chars": max(200, share)})
    try:
        again = await asyncio.wait_for(fetch_mod.fetch(rt, request.url, request.lang, request.max_chars,
                                                       focus=request.focus, rescue=request.rescue), wait)
    except TimeoutError:
        return request, page
    return request, (page if again.error else again)


def _untitled(query, names):
    """the words of `query` that none of `names` (the page's titles, byline,
    date and site name) carries, as a focus; "" when they carry them all.
    the title's words found the page, and on a long pdf's cover, contents
    and method pages they outranked the passage with the numbers asked for
    (eval science-ja-salt-intake-2019-mhlw)."""
    # counted as _focus counts them: with query_tokens alone E_Sarbeco_F was
    # no word, and the primer table lost its rank (eval science-corman-drosten-egene-primers)
    words = fetch_mod.focus_tokens
    left = words(query) - set().union(*map(words, names))
    # _focus splits the focus into tokens again: a word holding a pair of
    # characters a title has ("糖尿病流行病学" holds "糖尿") would bring it back
    kept = {t for t in left if words(t) <= left}
    # a word's own pairs come back with it: each word once, in the query's order
    pieces = set().union(*(words(t) - {t} for t in kept))
    low = query.lower()
    return " ".join(sorted(kept - pieces, key=lambda t: (low.find(t), t)))


# the line between a post and its comments in the texts of reddit's and hacker news's readers
# (sites/reddit._reddit_text, sites/hn.hn_text), then the first comment's line: indented when the first one
# on hacker news has no text left, which hn_text leaves out above its replies. github's issue reader counts
# them, `comments (N):` (sites/codehosts.github_issue_text; lead added 2026-11-30)
_COMMENTS = re.compile(r"\n\ncomments(?: \(\d+\))?:\n *- ")
# the header of an answer in the stack exchange reader's text, which has the answers best-scored first
# (sites/stack_exchange.stackexchange)
_ANSWER = re.compile(r"\n\nanswer \(score [^)\n]*\)\n")
# the headers of the first two posts in forums.thread's text: it numbers the posts of a thread's first page
# from #1, and those of a later page from their place in the thread
_FIRST_POST = re.compile(r"(?:^|\n\n)#1(?: · [^\n]*)?\n")
_SECOND_POST = re.compile(r"\n\n#2(?: · [^\n]*)?\n")


def _thread_shape(page):
    """how `page` leads its share (_lead): "forum" for a forum thread read
    post by post (forums.py), "comments" for a reddit or hacker news thread
    or a github issue read through their apis, "q&a" for a stack exchange
    question; "" for any other page."""
    if page.kind == "thread":
        return "forum"
    site = sites_mod.match(page.url) if page.kind == "api" else None
    return {"reddit": "comments", "hacker news": "comments", "github issue": "comments",
            "stack exchange": "q&a"}.get(site.name if site else "", "")


def _lead_parts(shape, text):
    """the (start, end) ranges of `text` that lead a page of `shape`
    (_thread_shape), in page order: a thread's opening post, which a forum
    thread has on its first page only; a q&a page's first passage of its
    question, then each of its answers. [] when no reply follows them: the
    post is then the page."""
    if shape == "forum":
        first = _FIRST_POST.search(text)
        second = _SECOND_POST.search(text, first.end()) if first else None
        return [(0, second.start())] if second else []
    if shape == "comments":
        comments = _COMMENTS.search(text)
        return [(0, comments.start())] if comments and comments.start() > 0 else []
    starts = [m.start() + 2 for m in _ANSWER.finditer(text)]
    if not starts:
        return []
    _, question = fetch_mod._passages(text[:starts[0]])[0]
    return [(0, len(question)), *zip(starts, [*starts[1:], len(text)])]


def _upto(text, start, end, room):
    """the end of the last passage (fetch._passages) of text[start:end]
    that ends within `room` characters of `start`; `start` when none does."""
    ends = (start + offset + len(passage) for offset, passage in fetch_mod._passages(text[start:end]))
    return max((e for e in ends if e - start <= room), default=start)


def _lead(shape, text, share):
    """(ranges, what) of the lead of a page of `shape` whose whole text is
    `text` (_lead_parts), in at most LEAD_SHARE of its `share`: a thread's
    opening post, cut at a passage boundary when it does not fit whole; a
    q&a page's first passage of its question, then its answers best-scored
    first while they fit whole, the best one cut so when it alone does not.
    None when there is none, or none fits. `what` names it for the note."""
    parts = _lead_parts(shape, text)
    room = int(share * LEAD_SHARE)
    # the part the lead is for, cut when it does not fit: the post, or the best answer. the answers after a
    # cut best one come whole while they fit: on stack overflow's 11227809 (2026-11-28) the best answer, 6945
    # characters, was cut to 2080, and the second, 250 (score 4767), fit the 339 left of the room
    main = 1 if shape == "q&a" else 0
    kept, cut = [], None
    for i, (start, end) in enumerate(parts):
        if end - start <= room:
            upto = end
        elif i == main:
            upto = _upto(text, start, end, room)
            cut = (upto - start, end - start)
        else:
            break
        if upto == start:
            break
        kept.append((start, upto))
        room -= upto - start
    if len(kept) <= main:
        return None
    if shape != "q&a":
        post = "its opening post" + (" (its first {} of {} characters)".format(*cut) if cut else "")
        return kept, f"a thread, so {post} comes first"
    answers = "best-scored answer" if len(kept) == 2 else f"{len(kept) - 1} best-scored answers"
    if cut:
        answers += (" (its first {} of {} characters)" if len(kept) == 2
                    else " (the first one's first {} of {} characters)").format(*cut)
    # a question of one passage runs on into its best answer: one range
    merged = [kept[0]]
    for start, end in kept[1:]:
        if merged[-1][1] == start:
            merged[-1] = (merged[-1][0], end)
        else:
            merged.append((start, end))
    return merged, f"a q&a page, so its question's first passage and its {answers} come first"


async def _for_query(read, better, size, query, focus, shown=()):
    """(reply, why) of the passages for `query` in `size` characters, none
    from the ranges `shown`, read by `read` as _passages_for does; None when
    `better` finds none better than the first slice. with `focus`, the words
    of the query that the page's titles lack: their passages, those that
    name more of the query first, when more of them name those words than
    fit."""
    if focus:
        again = await read(size, focus, shown=shown)
        if better(again) and again.truncated:
            # more passages name those words than fit: those that name more of the whole query come first. by
            # those words alone, a q&a page titled with its question, which left "python" of the query, gave
            # the share to the passages that name python in page order (TODO.md, 2026-11-28)
            again = await read(size, focus, query, shown)
            return (again, "its passages for the query that found it, without the words its title carries, "
                           "those that name more of the query first") if better(again) else None
    # with `focus`, its words matched no passage, or few that all fit: "folder" was all the titles left of the
    # steam issue's query, and its passages filled 2468 of 6000 characters without the rm -rf line that the
    # whole query's passages held (eval dev-steam-rm-rf-issue)
    again = await read(size, query, shown=shown)
    return (again, "its passages for the query that found it") if better(again) else None


async def _lead_of(read, page, share):
    """(ranges, text, what) of the lead (_lead) of `page`, a first slice,
    read whole from the page cache by `read`; None for a page that is no
    thread or q&a page, has no lead, or whose share leaves too little room
    past it."""
    shape = _thread_shape(page)
    if not shape:
        return None
    # the whole text: a q&a page's answers can start past its first slice
    whole = await read(page.chars_total, None)
    lead = _lead(shape, whole.text, share) if not whole.error and not whole.truncated else None
    if lead is None:
        return None
    ranges, what = lead
    text = "\n\n".join(f"[at {start}] {whole.text[start:end].strip()}" for start, end in ranges)
    # fetch sends 200 characters at least: past the lead they would overrun the share
    return (ranges, text, what) if share - len(text) - 2 >= 200 else None


async def _passages_for(rt, request, page, query, title):
    """(reply, why) of _refocused's reads from the page cache, or None when
    none is better than the first slice `page`: a focus that matched no
    passage, or every one, comes as the first slice. a thread or a q&a
    page comes with its lead first (_lead), then its passages for the query
    in the rest of its share."""

    def read(size, focus, then=None, shown=()):
        return fetch_mod.fetch(rt, request.url, request.lang, size, focus=focus, focus_then=then, focus_shown=shown,
                               rescue=request.rescue)

    def better(again):
        return not again.error and not page.text.startswith(again.text)

    share = request.max_chars
    titles = (title, page.title)
    # the words of its byline, date and site name are no content either: "johnson 2016", all that a paper's
    # titles left of its query, named its author line, its dates and its references, which on a page with a
    # long reference list fill the share past an abstract that repeats only the title's words (eval
    # science-mimic3-cohort-size)
    focus = _untitled(query, (*titles, page.author, page.date, page.sitename))
    if lead := await _lead_of(read, page, share):
        ranges, opening, what = lead
        found = await _for_query(read, better, share - len(opening) - 2, query, focus, ranges)
        # no passage past the lead names the query: the first slice opens with the lead anyway (a thread's), or
        # with its question (a q&a page's). a text that changed in between is not cut by another's ranges
        if found is None or found[0].chars_total != page.chars_total:
            return None
        again, why = found
        text = f"{opening}\n\n{again.text}"
        return (again.model_copy(update={"text": text, "chars_returned": len(text), "truncated": True}),
                f"{what}, then {why}")
    if focus:
        found = await _for_query(read, better, share, query, focus)
        return (found[0], f"these are {found[1]}") if found else None
    # its own text is what was asked for: replies that quote a post's
    # title outranked the post (eval social-hatena-hoikuen-ochita)
    carry = "its title carries" if not _untitled(query, titles) else "its title and its author, date or site name carry"
    why = f"{carry} the query that found it: its opening passage, then its passages for the query"
    again = await read(share, query)
    # the whole share first: room kept for an opening that _focus picks
    # itself cost the hacker news thread of eval social-hn-dropbox-curlftpfs two passages
    if not better(again) or again.text.startswith("[at 0] "):
        return (again, why) if better(again) else None
    opening = f"[at 0] {fetch_mod._passages(page.text)[0][1].strip()}"
    size = share - len(opening) - 2
    if size < 200:
        # fetch sends 200 characters at least, more than the share has
        # left: the first slice opens with that passage anyway
        return None
    again = await read(size, query)
    if not better(again):
        return None
    # a smaller share can fit the opening where the whole one took longer passages first
    if not again.text.startswith("[at 0] "):
        text = f"{opening}\n\n{again.text}"
        again = again.model_copy(update={"text": text, "chars_returned": len(text)})
    return again, why


async def _refocused(rt, request, page, query, title, wait=REFOCUS_WAIT_S):
    """`page`, a first slice, again as its passages for the words of `query`
    that its hit's `title`, its own title and its byline, date and site name
    do not carry, those that name more of the whole query first, read from
    the page cache; as its passages for the whole query when those words
    name no passage, or only passages that all fit.
    a query they carry whole names the page itself: then its opening passage
    comes first, and its passages for the query fill the rest of the share.
    a thread's opening post, or a q&a page's question and best answers, come
    first either way (_lead), and its passages fill the rest.
    `page` itself when that is no better: it fit its share, it is partial
    (not cached), json (focus does not apply), an onion page (never cached:
    a second read goes through tor again), or no passage mentions the query.
    waits `wait` seconds at most for its reads together."""
    # json is shaped whole: read again at a smaller share for the opening, it
    # came shaped anew behind "[at 0] " and no longer parsed (2026-11-28)
    if (page.error or _uncached(page) or not page.truncated or fetch_mod.holds_json(page)
            or net.holds_onion(request.url)):
        return page
    try:
        found = await asyncio.wait_for(_passages_for(rt, request, page, query, title), wait)
    except TimeoutError:
        return page.with_note(f"research: its passages for the query did not come within {wait:.0f} s "
                              "(REFOCUS_WAIT_S, or what was left of FETCH_MANY_DEADLINE_S); this is its first slice")
    if found is None:
        return page
    again, why = found
    return again.with_note(f"research: {page.chars_total} characters, more than its share of {request.max_chars}, "
                           f"and no focus given: {why}")


async def _fast_engines(rt, lang, region):
    """up to ANGLE_ENGINES web engines of the global index among `lang`'s
    defaults for an angle, google first: those that neither rest, are paced
    up after rate limits, nor keep their searches wider apart than
    ENGINE_GAP_S (brave), one of each index before a second of the same
    (search.index_of); then, when those are fewer, any other that does not
    rest. an eval run with google, startpage and yahoo resting found none of
    the first kind and asked no web angle at all; google and startpage both
    missed the roundup of peptide nasal sprays that yahoo ranked first for
    "best peptide nasal sprays 2026" (2026-12-01)."""
    config = rt.config
    index = search_mod._index_engines(config)
    names = sorted((e for e in search_mod.pick_engines(config, lang, None) if e in index), key=lambda e: e != "google")
    paced = await rt.breakers.paces()
    fast, slow = [], []
    for name in names:
        mod = engines_mod.MODULES.get(name)
        if mod is None:
            continue
        breaker = engines_mod.breaker_of(mod, name, region)
        if (await rt.breakers.status(breaker))[0]:
            continue
        quick = config.ENGINE_GAPS.get(name, config.ENGINE_GAP_S) <= config.ENGINE_GAP_S and breaker not in paced
        (fast if quick else slow).append(name)
    return [*_of_each_index(fast), *_of_each_index(slow)][:ANGLE_ENGINES]


def _of_each_index(names):
    """`names` reordered: one of each index first, then the rest."""
    first, seen = [], set()
    for name in names:
        if search_mod.index_of(name) not in seen:
            first.append(name)
            seen.add(search_mod.index_of(name))
    return [*first, *(n for n in names if n not in first)]


async def _angle_plans(rt, queries, searches):
    """[(index of the search, the query to ask, its engines, why)] of the
    angles of the searches of the default engines, at most ANGLE_SEARCHES,
    the first searches' first."""
    plans, fast = [], {}

    async def web(s):
        if (s.lang, s.region) not in fast:
            fast[(s.lang, s.region)] = await _fast_engines(rt, s.lang, s.region)
        return fast[(s.lang, s.region)]

    year = datetime.date.today().year
    for i, (q, s) in enumerate(zip(queries, searches)):
        if q.engines or s._direct or not (s.engines or s.results):
            continue
        if len(s.results) < WIDEN_BELOW:
            plans.append((i, q.query, ["deep"], f"{len(s.results)} results were few"))
        typed = dorks_mod.filters(q.query)
        if q.sites or q.filetype or typed["sites"] or typed["filetype"]:
            continue
        # the whole pool: the category in the first 8 alone was "nasal sprays" on a day google ranked
        # allergy sprays there, "peptide nasal sprays" in the first 30 (2026-12-01)
        phrase = angles.category_phrase(q.query, s._pool or s.results)
        tag = f"{s.lang}-{s.region}" if s.lang and s.region else s.lang
        # a manual's pdf comes first: the variants below ask for forums and reviews
        if rt.config.ANGLE_PDF and angles.names_document(q.query, tag):
            plans.append((i, f"{q.query} filetype:pdf", await web(s), ""))
        for text, where in angles.variants(q.query, phrase, year, tag):
            if where == "web":
                names = await web(s)
            else:
                names = search_mod.discussion_engines(rt.config, s.lang)
                if not names:
                    # DISCUSSION_ENGINES turned the lane off for the language
                    continue
            plans.append((i, text, names, ""))
    return plans[:ANGLE_SEARCHES]


def _angle_line(text, names, why, reply):
    """one angle's part of its search's summary."""
    asked = "the deep set, as " + why if why else ", ".join(names) or "no engine"
    if isinstance(reply, str):
        return f"{text!r} ({asked}): {reply}"
    failed = [e.engine for e in reply.engines if not e.ok or e.off_sites]
    return (f"{text!r} ({asked}): {len(reply.results)} results"
            + (f", no answer from {', '.join(failed)}" if failed else ""))


async def _angled(rt, queries, searches, left):
    """`searches` with the angles of each search of the default engines
    (_angle_plans) fused in by reciprocal rank, the search's own results
    first (angles.fuse), and the discussion quota held
    (search.with_discussions), within `left` seconds; each search's summary
    names the angles asked and what they added. a search whose engines the
    caller named is left as it came."""
    if left < ANGLE_MIN_S or ANGLE_SEARCHES <= 0:
        return searches
    plans = await _angle_plans(rt, queries, searches)
    if not plans:
        return searches
    bounded = search_mod.with_limits(rt, why="what was left of research's time before its reads",
                                     SEARCH_ENGINE_DEADLINE_S=max(1.0, left - 1))
    tasks = []
    for i, text, names, _ in plans:
        q, s = queries[i], searches[i]
        # one page of each engine: an angle adds candidates to fuse, a deep pool is the search's own
        tasks.append(asyncio.ensure_future(search_mod.search(
            bounded, text, s.lang, s.region or "all", names, min(q.max_results or RESULTS, ANGLE_RESULTS), q.params, q.sites,
            q.exclude_sites, q.filetype, q.time)) if names else None)
    if running := [t for t in tasks if t]:
        try:
            await asyncio.wait(running, timeout=left)
        finally:
            for task in running:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*running, return_exceptions=True)
    replies = []
    for task, (_, text, _, _) in zip(tasks, plans):
        if task is None:
            replies.append("not asked: every engine for it rests")
        elif task.cancelled():
            replies.append(f"no answer within the {left:.0f}s left before the reads")
        elif task.exception() is not None:
            # one angle's failure must not lose the search's own answer; logged, and its line says it is missing
            log.warning("research: angle %r failed: %s", text, net.describe(task.exception()))
            replies.append("failed (see the log)")
        else:
            replies.append(task.result())
    out = list(searches)
    for i in dict.fromkeys(i for i, *_ in plans):
        s, q = out[i], queries[i]
        mine = [(plan, reply) for plan, reply in zip(plans, replies) if plan[0] == i]
        found = [reply.results for _, reply in mine if not isinstance(reply, str)]
        leads = s.next
        # the deep retry goes only once a deep engine answered: a deep angle whose engines all failed within
        # research's shortened limit dropped the one lead left (review 2026-12-17). search.py drops its own
        # lead after any deep search, failed or not: there the retry would be the call just made
        if (q.max_results or RESULTS) <= ANGLE_RESULTS and any(
                names == ["deep"] and not isinstance(reply, str) and any(e.ok and not e.off_sites for e in reply.engines)
                for (_, _, names, _), reply in mine):
            leads = [c for c in leads if not (c.tool == "search" and c.args["queries"][0].get("engines") == ["deep"])]
        # the search's own list goes on past its cut with the rest of its pool, ranked as its engines ranked it
        shown = {search_mod.hit_key(h) for h in s.results}
        fused = angles.fuse([[*s.results, *(h for h in s._pool if search_mod.hit_key(h) not in shown)], *found],
                            query=q.query)
        size = q.max_results or RESULTS
        # the quota holds where search holds it: reddit's english threads took places of a german search's own
        moved = 0
        if s.lang in search_mod.DISCUSSION_QUOTA_LANGS:
            results, moved = search_mod.with_discussions(fused, size)
        else:
            results = fused[:size]
        # no result the search showed is lost: those the angles pushed past the cut follow it
        kept = {search_mod.hit_key(h) for h in results}
        later = [h for h in fused if search_mod.hit_key(h) in shown and search_mod.hit_key(h) not in kept]
        results = [*results, *later]
        short = search_mod._shortened(results)
        own = shown | {search_mod.hit_key(h) for h in s._pool}
        added = sum(search_mod.hit_key(h) not in own for h in results)
        lines = ", ".join(_angle_line(text, names, why, reply) for (_, text, names, why), reply in mine)
        out[i] = s.model_copy(update={
            "results": results,
            "next": leads,
            "summary": f"{s.summary}; angles: {lines}; {added} of the {len(results)} results came from them "
                       f"(reciprocal rank fusion)"
                       + (f", {len(later)} of this search's own past the first {size} after them" if later else "")
                       + f"; {sum(search_mod.discussion_url(h.url) for h in results)} of the {len(results)} are "
                         f"discussions"
                       + (f", {moved} kept in the first {size} by the quota of "
                          f"{search_mod.discussion_quota(size)}" if moved else "")
                       + (f"; {short}" if short else "")})
    return out


def _short(snippet):
    """`snippet` at SNIPPET_CUT characters at most."""
    return snippet if len(snippet) <= SNIPPET_CUT else snippet[:SNIPPET_CUT - 3] + "..."


def _kept(search, keep):
    """`search` with its first `keep` results, its summary saying how many were left out."""
    if keep >= len(search.results):
        return search
    return search.model_copy(update={"results": search.results[:keep], "summary": (
        f"{search.summary}; {len(search.results) - keep} more results left out to keep the reply under "
        f"REPLY_MAX_CHARS ({REPLY_MAX_CHARS:,} characters)")})


def _cut_page(page, size):
    """`page` with the first `size` characters of its text, its notes saying so."""
    if size >= len(page.text):
        return page
    update = {"text": page.text[:size], "chars_returned": size, "truncated": True}
    rest = "fetch it for the rest"
    # a slice kept its old next_offset, and a caller who read on from it skipped what the cut took (review 2026-12-09)
    if page.next_offset is not None:
        update["next_offset"] = page.offset + size
        rest = f"offset={page.offset + size} reads on (in place of offset={page.next_offset})"
    return page.model_copy(update=update).with_note(
        f"research: cut from {len(page.text):,} to {size:,} characters to keep the reply under REPLY_MAX_CHARS "
        f"({REPLY_MAX_CHARS:,}); {rest}")


def fit(reply):
    """`reply` (a ResearchReply) cut to REPLY_MAX_CHARS as sent, the pages
    kept first: its snippets to SNIPPET_CUT characters, then each search's
    last hits down to HITS_KEPT, then the pages' text in proportion. its
    summary names what was cut, and each search and page cut says so too."""
    size = len(reply_json(reply))
    if size <= REPLY_MAX_CHARS:
        return reply
    searches = [s.model_copy(update={"results": [h.model_copy(update={"snippet": _short(h.snippet)})
                                                 for h in s.results]}) for s in reply.searches]
    snipped = sum(len(h.snippet) > SNIPPET_CUT for s in reply.searches for h in s.results)
    hits = [len(s.results) for s in searches]
    keep, scale = list(hits), 1.0

    def cut():
        pages = [_cut_page(p, int(len(p.text) * scale)) for p in reply.pages]
        shorter = sum(a is not b for a, b in zip(pages, reply.pages))
        said = ", ".join(part for part, done in (
            (f"{snipped} snippets cut to {SNIPPET_CUT} characters", snipped),
            (f"{sum(hits) - sum(keep)} results left out (see the searches' summaries)", sum(hits) - sum(keep)),
            (f"{shorter} pages cut (see their notes)", shorter)) if done)
        out = reply.model_copy(update={
            "searches": [_kept(s, k) for s, k in zip(searches, keep)], "pages": pages,
            "summary": reply.summary + (f"; to keep the reply under REPLY_MAX_CHARS ({REPLY_MAX_CHARS:,} characters): "
                                        f"{said}" if said else "")})
        return out, len(reply_json(out))

    out, size = cut()
    while size > REPLY_MAX_CHARS and any(k > HITS_KEPT for k in keep):
        keep = [k if k <= HITS_KEPT else max(HITS_KEPT, int(k * REPLY_MAX_CHARS / size * 0.95)) for k in keep]
        out, size = cut()
    text = sum(len(p.text) for p in reply.pages)
    for _ in range(FIT_PASSES):
        shown = text * scale
        if size <= REPLY_MAX_CHARS or shown < 1:
            break
        # a cut page's note comes on top; a pass that leaves the reply over cuts again
        scale *= max(0, shown - (size - REPLY_MAX_CHARS) - REPLY_MAX_CHARS // 100) / shown
        out, size = cut()
    if size > REPLY_MAX_CHARS:
        log.warning("research: the reply is %d characters even cut, past REPLY_MAX_CHARS (%d)", size, REPLY_MAX_CHARS)
    return out


async def research(rt, queries, read=6, focus=None, max_chars=None, per_site=PER_SITE):
    """queries: models.Query objects. returns a ResearchReply within
    FETCH_MANY_DEADLINE_S as a whole: the searches, the reads and the second
    reads each took a deadline of their own, one after another, about 480 s
    (review 2026-11-25)."""
    config = rt.config
    total = float(config.FETCH_MANY_DEADLINE_S)
    end = time.monotonic() + total
    read = max(0, min(int(read if read is not None else 6), READ_MAX))
    # A local search must stay offline even when the caller accepts the
    # default six reads or batches it alongside an ordinary web query.
    offline = [any(e.strip().lower() == "local" for e in q.engines or []) for q in queries]
    if all(offline):
        read = 0
    per_site = max(1, int(per_site or PER_SITE))
    for q in queries:
        if not q.max_results:
            q.max_results = RESULTS
    search_s = search_mod.SEARCH_MANY_WAVES * float(config.SEARCH_ENGINE_DEADLINE_S)
    search_s = min(search_s, max(total * SEARCH_SHARE, total - READ_MIN_S) if read else total)
    searches: list[SearchReply] = await search_mod.search_many(rt, queries, deadline=search_s)
    search_mod.keep_partial(searches=searches, pages=[])
    if not read:
        # the hits are the answer, as fast as the engines give them: no angles, and no skipped line or
        # 280-character cut per hit, which listed every hit twice
        reply = ResearchReply(searches=searches, pages=[], skipped=[], summary=(
            f"{len(searches)} searches, {sum(len(s.results) for s in searches)} results; none read (read=0)"))
        reply.next = nextcalls.for_research(reply)
        # with 600-character snippets 8 queries of 30 hits went past REPLY_MAX_CHARS (review 2026-12-09)
        return fit(reply)
    # a search result can point to private GitHub content, including through a viewer.
    rt = search_mod.with_limits(rt, GITHUB_AUTH="none")
    searches = await _angled(rt, queries, searches, end - READ_MIN_S - time.monotonic())
    search_mod.keep_partial(searches=searches)
    papers = search_mod._paper_engines(config)
    readable = [s for s, local in zip(searches, offline) if not local]
    urls, origin, skipped, spares = pick(readable, read, per_site, papers)
    shared = not max_chars
    page_tokens = 0
    if shared and urls:
        # FETCH_MAX_CHARS bounds it as it bounds fetch: a literal 12,000 read past a smaller setting (review 2026-12-09)
        max_chars = max(800, min(PAGE_MAX_CHARS, int(config.FETCH_MAX_CHARS), PAGES_BUDGET_CHARS // len(urls)))
        # the same part of PAGES_BUDGET_CHARS in tokens: up to max_chars of a dense script (_sized)
        page_tokens = PAGES_BUDGET_CHARS // len(urls) // 4

    def request(url):
        s = origin[url]
        # focus: the caller's words, or "auto": the words of the query that
        # found the page, which is in the page's language
        f = s.query if (focus or "").strip().lower() == "auto" else focus
        # an authenticated search can name a private repository. its path must not reach a reader or archive.
        rescue = not fetch_mod._github(url) and not {"github", "github_code"}.intersection(hit_of(url).engines)
        return FetchRequest(url=url, lang=s.lang or None, max_chars=max_chars, focus=f or None, rescue=rescue)

    page_of = _pages(searches, papers)

    def hit_of(url):
        return next(h for h in origin[url].results if h.url == url)

    def site_of(url):
        return _site(hit_of(url))

    # a site that walled one page walls the next as a rule (dxy.cn/53111673 after dxy's captcha): its results
    # are passed over for the reads in place of pages that could not be read, as per_site passes over a site's
    walls = {}

    def note_walls(url, page):
        for site in _walled(url, page, site_of):
            walls.setdefault(site, url)

    # the reads keep REFOCUS_WAIT_S of the call's time for the second reads from the page cache, _sized (the
    # share counted) and _refocused (no focus), and nothing when neither can follow. given all of it, the first
    # read of a call like 2026-11-28's on erdafitinib ran to the call's end (a walled doi.org page took 117 s,
    # the next of that host the 110 s left) and nothing followed it (measured). with 45 s left, keeping 30 that
    # no second read would use left 15, too few to replace a failed page (review 2026-11-28)
    reserve = min(REFOCUS_WAIT_S, total * SECOND_READ_SHARE) if shared or not (focus or "").strip() else 0
    requests = [request(u) for u in urls]
    # a page that could not be read gives its place to the next result, one each: four walls were read while
    # the guideline's pdf sat in skipped as past read=4 (eval science-zh-diabetes-prevalence-guideline). it
    # does so as soon as it fails, in the slot it freed: read after all the pages, the replacements of a 412
    # and a 204 that failed within a second waited 77 s for one page's rescues (eval run 2026-11-28)
    first, unused, instead, late = set(urls), list(spares), {}, {}
    # a page read under another address is no new page either: it gives its place to the next result as a page
    # that could not be read does, and its line in skipped names the page it is (_Once)
    once = _Once()

    def replace(r, page):
        note_walls(r.url, page)
        if not once.landed(r.url, page) and not page.error:
            return None
        if r.url not in first:
            return None
        spare = next((u for u in unused if site_of(u) not in walls), None)
        if spare is None:
            return None
        unused.remove(spare)
        if end - time.monotonic() - reserve < REPLACE_MIN_S:
            late[r.url] = spare
            return None
        instead[r.url] = request(spare)
        return instead[r.url]

    def too_late(url):
        return f"too little was left of FETCH_MANY_DEADLINE_S to read the next result in its place: {late[url]}"

    got = await _read(rt, requests, max(1.0, end - time.monotonic() - reserve), replace) if requests else []
    pages = [p.with_note(f"research: {too_late(r.url)}") if r.url in late else p for r, p in zip(requests, got)]
    walled = {_past(u, read): f"{_past(u, read)}; not read in place of a page that could not be read: "
                              f"{site_of(u)} walled {walls[site_of(u)]} off (see its page)"
              for u in unused if site_of(u) in walls}
    skipped = [walled.get(line) or line for line in skipped]
    failed = [u for u in urls if u in instead]
    replaced = sum(1 for u in failed if u not in once.same)

    def in_place(url):
        said = once.line(url) if url in once.same else f"{url}: could not be read (see its page)"
        return f"{said}, replaced by the next result: {instead[url].url}"

    if failed:
        # fetch_many gives the pages read in place of others in the order replace named them
        read_in = dict(zip(instead, got[len(requests):]))
        more = [instead[u] for u in failed]
        pages += [read_in[u] for u in failed]
        requests += more
        urls += [r.url for r in more]
        past = {_past(r.url, read) for r in more}
        skipped = [line for line in skipped if line not in past]
    requests, pages, urls = once.drop(requests, pages, urls)
    search_mod.keep_partial(pages=list(pages))
    # a search limited to sites reads its hits past per_site while the pages read leave a whole share of their
    # text unused: curl.se's man page, the reference asked for, ranked 4th behind three short pages (eval
    # dev-curl-retry-all-errors). these pages come in addition, so they take no other search's place, as reading
    # such a search past per_site in pick did (docs/knowledge.md, "per_site caps every search"). a page read so
    # takes its text out of the room, a page that could not be read its whole share
    limited = [(s, q.sites) for q, s, local in zip(queries, searches, offline) if q.sites and not local]
    room = sum(max(0, r.max_chars - len(p.text)) for r, p in zip(requests, pages) if not p.error)
    past_cap = 0

    def noted(r, page):
        note_walls(r.url, page)
        once.landed(r.url, page)

    while (limited and urls and room >= max_chars
           and (left := end - time.monotonic() - reserve) >= REPLACE_MIN_S):
        taken = {page_of(hit_of(u)) for u in [*urls, *once.same]}
        hits = _next_hits(limited, room // max_chars, page_of,
                          lambda h: page_of(h) not in taken and _site(h) not in walls)
        if not hits:
            break
        for h, s, _ in hits:
            origin[h.url] = s
        more = [request(h.url) for h, _, _ in hits]
        got = await _read(rt, more, left, noted)
        read_now = {search_mod.normalize_url(r.url) for r in more}
        more, hits, got = once.drop(more, hits, got)
        pages += [p.with_note(f"research: read as one more page of its search limited to {', '.join(sites)}: the "
                              f"pages read before it left {room} characters of their shares unused")
                  for (_, _, sites), p in zip(hits, got)]
        requests += more
        urls += [r.url for r in more]
        past_cap += len(more)
        room -= sum(max_chars if p.error else len(p.text) for p in got)
        skipped = [line for line in skipped if search_mod.normalize_url(line.split(": ", 1)[0]) not in read_now]
    doubles = [once.line(u) + (f"; {too_late(u)}" if u in late else "") for u in once.same if u not in instead]

    def second_wait():
        """how long a second read may take now; 0 when too little is left."""
        left = end - time.monotonic()
        return min(REFOCUS_WAIT_S, left) if left >= SECOND_READ_MIN_S else 0

    if shared and pages and (wait := second_wait()):
        requests, pages = map(list, zip(*await asyncio.gather(*(_sized(rt, r, p, page_tokens, wait)
                                                                for r, p in zip(requests, pages)))))
    if not (focus or "").strip() and pages:
        if wait := second_wait():
            # the title each page was found under: _refocused leaves its words out
            titles = {u: hit_of(u).title for u in urls}
            pages = list(await asyncio.gather(*(_refocused(rt, r, p, origin[r.url].query, titles[r.url], wait)
                                                for r, p in zip(requests, pages))))
        else:
            pages = [p.with_note("research: no time was left of FETCH_MANY_DEADLINE_S for its passages for the "
                                 "query; this is its first slice") if p.truncated and not p.error else p
                     for p in pages]
    # the searches come back compact: the pages carry the text, the snippets
    # of what was read are not needed twice
    read_pages = {page_of(hit_of(u)) for u in urls}
    for s in searches:
        for h in s.results:
            h.snippet = "[read, see pages]" if page_of(h) in read_pages else _short(h.snippet)
    ok = [p for p in pages if not p.error]
    bad = [p for p in pages if p.error]
    twice, twice_replaced = len(once.same), len(failed) - replaced
    summary = (f"{len(searches)} searches, {sum(len(s.results) for s in searches)} results; "
               f"read {len(ok)} of {len(pages)} pages"
               + (f", {past_cap} of them read as more of the searches limited to sites (see their notes)"
                  if past_cap else "")
               + (f"; {len(bad)} could not be read (see each page's error and tried)" if bad else "")
               + (f", {replaced} of them replaced by the next results (see skipped)" if replaced else "")
               + (f"; {twice} left out as the same page as another"
                  + (f", {twice_replaced} of them replaced by the next results" if twice_replaced else "")
                  + " (see skipped)" if twice else "")
               + (f"; {len(skipped)} results not read (see skipped)" if skipped else ""))
    # a replacement's line names a page that is in pages, and a double's the page it is
    skipped = [*map(in_place, failed), *doubles, *skipped]
    # counted, not cut in silence (review 2026-11-25)
    if len(skipped) > SKIPPED_SHOWN:
        skipped = [*skipped[:SKIPPED_SHOWN], f"... and {len(skipped) - SKIPPED_SHOWN} more"]
    reply = ResearchReply(searches=searches, pages=pages, skipped=skipped, summary=summary)
    reply.next = nextcalls.for_research(reply)
    # the shares count page text only: 8 queries of 20 hits with read=10 came to 224,000 characters (review 2026-12-09)
    return fit(reply)
