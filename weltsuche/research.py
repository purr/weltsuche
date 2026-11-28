"""`research`: several searches and the best pages they found, read, in one
tool call. the turn a model spends reading the search results and picking
urls, and the second tool call to fetch them, are saved; with `focus` only
the passages that matter come back.

pages are picked round-robin across the searches (the first hit of every
search, then the second of every search, ...), so a question searched in four
languages reads sources of all four, at most `per_site` from one domain. a
page that could not be read gives its place to the next result in that
order, one each, while the deadline leaves time for it. every result that
was not read is named in `skipped` with the reason.
"""

import asyncio
import logging
import re
import time

from . import browser as browser_mod
from . import fetch as fetch_mod
from . import net, nextcalls
from . import search as search_mod
from .engines import google_news
from .models import FetchRequest, Hit, ResearchReply, SearchReply
from .text import chars_for

log = logging.getLogger("weltsuche.research")

READ_MAX = 30
# the page text one research reply carries by default, split over the pages
# read (at most 6000 each): 30 pages get 2600 characters each, so the reply
# stays inline (server.REPLY_MAX_CHARS, 200,000) with the searches
PAGES_BUDGET_CHARS = 78000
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
# research keeps FETCH_MANY_DEADLINE_S as a whole: with pages to read its
# searches end READ_MIN_S before it at the latest, and a second read
# (_sized, _refocused) is begun only with SECOND_READ_MIN_S left
READ_MIN_S = 60
SECOND_READ_MIN_S = 5
# the reads in place of pages that could not be read begin only with
# REPLACE_MIN_S left past the REFOCUS_WAIT_S they keep for the second reads,
# when any can follow
REPLACE_MIN_S = 20
# the defaults of research, and of search with read=N, which runs it
PER_SITE = 2
RESULTS = 8
# skipped entries listed in a reply; the rest are counted
SKIPPED_SHOWN = 40
# the publisher's address in a google news hit's snippet, "Publisher (https://publisher.example) · date"
_PUBLISHER = re.compile(r"\((https?://[^\s()]+)\)")


def _site(hit):
    """the site a hit's page counts under for per_site: the registrable
    domain (news.bbc.com and www.bbc.com are one site, review 2026-11-24). a
    google news link counts under the publisher its snippet names, whose
    page fetch reads: as google.com, read=6 read two of six such hits, each
    from another publisher (review 2026-11-27)."""
    try:
        publisher = _PUBLISHER.search(hit.snippet) if google_news.article_id(hit.url) else None
        return browser_mod.site_of(publisher.group(1) if publisher else hit.url)
    except ValueError:
        # an engine's "http://[::1/x" raised out of the whole research call
        # (2026-11-27): no host, a site of its own
        return hit.url


def _past(url, read):
    return f"{url}: past read={read}"


def pick(searches, read, per_site):
    """(urls to read in order, each with the search that found it; skipped
    lines; spares: the urls past `read` that come next in the same order,
    per_site counted on, to read in place of pages that could not be read).
    round-robin over the searches' ranked results."""
    picked, seen, per, skipped, spares = [], set(), {}, [], []
    queues = [list(s.results) for s in searches]
    origin = {}
    rank = 0
    while any(rank < len(q) for q in queues):
        for i, q in enumerate(queues):
            if rank >= len(q):
                continue
            hit: Hit = q[rank]
            key = search_mod.normalize_url(hit.url)
            if key in seen:
                continue
            seen.add(key)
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


async def _read(rt, requests, seconds):
    """fetch_many of `requests` within `seconds`, what is left of research's
    own deadline, not a fresh FETCH_MANY_DEADLINE_S."""
    reader = search_mod.with_limits(rt, FETCH_MANY_DEADLINE_S=seconds,
                                    FETCH_DEADLINE_S=min(seconds, float(rt.config.FETCH_DEADLINE_S)))
    return await fetch_mod.fetch_many(reader, requests)


async def _sized(rt, request, page, wait=REFOCUS_WAIT_S):
    """(request, page) with the share counted as fetch counts it: in the
    tokens of `request.max_chars` english characters (text.chars_for), so a
    page in a dense script comes again from the page cache, shorter, at the
    same token cost. as it came when that changes nothing, or when a second
    read is no cache hit (partial, onion). waits `wait` seconds at most."""
    if page.error or page.partial or not page.text or net.holds_onion(request.url):
        return request, page
    share = chars_for(page.text, request.max_chars // 4)
    if share >= request.max_chars * 0.99 or len(page.text) <= share:
        return request, page
    request = request.model_copy(update={"max_chars": max(200, share)})
    try:
        again = await asyncio.wait_for(fetch_mod.fetch(rt, request.url, request.lang, request.max_chars,
                                                       focus=request.focus), wait)
    except TimeoutError:
        return request, page
    return request, (page if again.error else again)


def _untitled(query, titles):
    """the words of `query` that none of `titles` carries, as a focus; "" when
    they carry them all. the title's words found the page, and on a long
    pdf's cover, contents and method pages they outranked the passage with
    the numbers asked for (eval science-ja-salt-intake-2019-mhlw)."""
    # counted as _focus counts them: with query_tokens alone E_Sarbeco_F was
    # no word, and the primer table lost its rank (eval science-corman-drosten-egene-primers)
    words = fetch_mod.focus_tokens
    left = words(query) - set().union(*map(words, titles))
    # _focus splits the focus into tokens again: a word holding a pair of
    # characters a title has ("糖尿病流行病学" holds "糖尿") would bring it back
    kept = {t for t in left if words(t) <= left}
    # a word's own pairs come back with it: each word once, in the query's order
    pieces = set().union(*(words(t) - {t} for t in kept))
    low = query.lower()
    return " ".join(sorted(kept - pieces, key=lambda t: (low.find(t), t)))


async def _passages_for(rt, request, page, query, title):
    """(reply, why) of _refocused's reads from the page cache, or None when
    none is better than the first slice `page`: a focus that matched no
    passage, or every one, comes as the first slice."""

    def read(size, focus):
        return fetch_mod.fetch(rt, request.url, request.lang, size, focus=focus)

    def better(again):
        return not again.error and not page.text.startswith(again.text)

    share = request.max_chars
    if focus := _untitled(query, (title, page.title)):
        again = await read(share, focus)
        if better(again) and again.truncated:
            return again, "these are its passages for the query that found it, without the words its title carries"
        # the words left matched no passage, or few that all fit: "folder" was all the titles left of the
        # steam issue's query, and its passages filled 2468 of 6000 characters without the rm -rf line
        # that the whole query's passages held (eval dev-steam-rm-rf-issue)
        again = await read(share, query)
        return (again, "these are its passages for the query that found it") if better(again) else None
    # its own text is what was asked for: replies that quote a post's
    # title outranked the post (eval social-hatena-hoikuen-ochita)
    why = "its title carries the query that found it: its opening passage, then its passages for the query"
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
    that its hit's `title` and its own title do not carry, read from the page
    cache; as its passages for the whole query when those words name no
    passage, or only passages that all fit. a query its titles carry whole
    names the page itself: then its opening passage comes first, and its
    passages for the query fill the rest of the share. `page` itself when
    that is no better: it fit its share, it is partial (not cached), json
    (focus does not apply), an onion page (never cached: a second read goes
    through tor again), or no passage mentions the query. waits `wait`
    seconds at most for its reads together."""
    # json is shaped whole: read again at a smaller share for the opening, it
    # came shaped anew behind "[at 0] " and no longer parsed (2026-11-28)
    if (page.error or page.partial or not page.truncated or page.kind in fetch_mod._SHAPED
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


async def research(rt, queries, read=6, focus=None, max_chars=None, per_site=PER_SITE, results=RESULTS):
    """queries: models.Query objects. returns a ResearchReply within
    FETCH_MANY_DEADLINE_S as a whole: the searches, the reads and the second
    reads each took a deadline of their own, one after another, about 480 s
    (review 2026-11-25)."""
    config = rt.config
    total = float(config.FETCH_MANY_DEADLINE_S)
    end = time.monotonic() + total
    read = max(0, min(int(read if read is not None else 6), READ_MAX))
    per_site = max(1, int(per_site or PER_SITE))
    results = max(1, min(int(results or RESULTS), 30))
    for q in queries:
        if not q.max_results:
            q.max_results = results
    search_s = search_mod.SEARCH_MANY_WAVES * float(config.SEARCH_ENGINE_DEADLINE_S)
    search_s = min(search_s, max(1.0, total - READ_MIN_S) if read else total)
    searches: list[SearchReply] = await search_mod.search_many(rt, queries, deadline=search_s)
    urls, origin, skipped, spares = pick(searches, read, per_site)
    shared = not max_chars
    if shared and urls:
        max_chars = max(800, min(6000, PAGES_BUDGET_CHARS // len(urls)))

    def request(url):
        s = origin[url]
        # focus: the caller's words, or "auto": the words of the query that
        # found the page, which is in the page's language
        f = s.query if (focus or "").strip().lower() == "auto" else focus
        return FetchRequest(url=url, lang=s.lang or None, max_chars=max_chars, focus=f or None)

    requests = [request(u) for u in urls]
    pages = await _read(rt, requests, max(1.0, end - time.monotonic())) if requests else []
    # a page that could not be read gives its place to the next result, one
    # each: four walls were read while the guideline's pdf sat in skipped as
    # past read=4 (eval science-zh-diabetes-prevalence-guideline)
    instead = dict(zip((r.url for r, p in zip(requests, pages) if p.error), spares))
    replaced = 0
    # nothing is kept back when no second read can follow (_sized needs the share counted, _refocused
    # no focus): with 45 s left, the 30 kept left 15, too few to replace a failed page (review 2026-11-28)
    reserve = REFOCUS_WAIT_S if shared or not (focus or "").strip() else 0
    if instead and (left := end - time.monotonic() - reserve) >= REPLACE_MIN_S:
        more = [request(u) for u in instead.values()]
        pages += await _read(rt, more, left)
        requests += more
        urls += instead.values()
        replaced = len(more)
        past = {_past(u, read) for u in instead.values()}
        skipped = [*(f"{u}: could not be read (see its page), replaced by the next result: {s}"
                     for u, s in instead.items()), *(line for line in skipped if line not in past)]
    elif instead:
        pages = [p.with_note("research: too little was left of FETCH_MANY_DEADLINE_S to read the next result in its "
                             f"place: {instead[r.url]}") if r.url in instead else p for r, p in zip(requests, pages)]

    def second_wait():
        """how long a second read may take now; 0 when too little is left."""
        left = end - time.monotonic()
        return min(REFOCUS_WAIT_S, left) if left >= SECOND_READ_MIN_S else 0

    if shared and pages and (wait := second_wait()):
        requests, pages = map(list, zip(*await asyncio.gather(*(_sized(rt, r, p, wait)
                                                                for r, p in zip(requests, pages)))))
    if not (focus or "").strip() and pages:
        if wait := second_wait():
            # the title each page was found under: _refocused leaves its words out
            titles = {u: next(h.title for h in origin[u].results if h.url == u) for u in urls}
            pages = list(await asyncio.gather(*(_refocused(rt, r, p, origin[r.url].query, titles[r.url], wait)
                                                for r, p in zip(requests, pages))))
        else:
            pages = [p.with_note("research: no time was left of FETCH_MANY_DEADLINE_S for its passages for the "
                                 "query; this is its first slice") if p.truncated and not p.error else p
                     for p in pages]
    # the searches come back compact: the pages carry the text, the snippets
    # of what was read are not needed twice
    read_keys = {search_mod.normalize_url(u) for u in urls}
    for s in searches:
        for h in s.results:
            if search_mod.normalize_url(h.url) in read_keys:
                h.snippet = "[read, see pages]"
            elif len(h.snippet) > 280:
                h.snippet = h.snippet[:277] + "..."
    ok = [p for p in pages if not p.error]
    bad = [p for p in pages if p.error]
    summary = (f"{len(searches)} searches, {sum(len(s.results) for s in searches)} results; "
               f"read {len(ok)} of {len(pages)} pages"
               + (f"; {len(bad)} could not be read (see each page's error and tried)" if bad else "")
               + (f", {replaced} of them replaced by the next results (see skipped)" if replaced else "")
               # a replacement's line in skipped names a page that is in pages
               + (f"; {len(skipped) - replaced} results not read (see skipped)" if len(skipped) > replaced else ""))
    # counted, not cut in silence (review 2026-11-25)
    if len(skipped) > SKIPPED_SHOWN:
        skipped = [*skipped[:SKIPPED_SHOWN], f"... and {len(skipped) - SKIPPED_SHOWN} more"]
    reply = ResearchReply(searches=searches, pages=pages, skipped=skipped, summary=summary)
    reply.next = nextcalls.for_research(reply)
    return reply
