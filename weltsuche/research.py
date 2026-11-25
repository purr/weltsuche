"""`research`: several searches and the best pages they found, read, in one
tool call. the turn a model spends reading the search results and picking
urls, and the second tool call to fetch them, are saved; with `focus` only
the passages that matter come back.

pages are picked round-robin across the searches (the first hit of every
search, then the second of every search, ...), so a question searched in four
languages reads sources of all four, at most `per_site` from one domain.
every result that was not read is named in `skipped` with the reason.
"""

import asyncio
import logging
import time

from . import browser as browser_mod
from . import fetch as fetch_mod
from . import net
from . import search as search_mod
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
              "baidu.com/s?")
# a page read without focus that is longer than its share comes as its
# passages for the query that found it: the first slice of a long pdf is its
# cover and contents (eval science-ja-salt-intake-2019-mhlw: the numbers asked
# for sat on pdf pages 24 and 25 of 41, past the 6000 characters read)
REFOCUS_WAIT_S = 30
# research keeps FETCH_MANY_DEADLINE_S as a whole: with pages to read its
# searches end READ_MIN_S before it at the latest, and a second read
# (_sized, _refocused) is begun only with SECOND_READ_MIN_S left
READ_MIN_S = 60
SECOND_READ_MIN_S = 5
# the defaults of research, and of search with read=N, which runs it
PER_SITE = 2
RESULTS = 8
# skipped entries listed in a reply; the rest are counted
SKIPPED_SHOWN = 40


def pick(searches, read, per_site):
    """(urls to read in order, each with the query that found it; skipped
    lines). round-robin over the searches' ranked results."""
    picked, seen, per, skipped = [], set(), {}, []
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
            # the registrable domain: news.bbc.com and www.bbc.com are one site (review 2026-11-24)
            site = browser_mod.site_of(hit.url)
            if len(picked) >= read:
                skipped.append(f"{hit.url}: past read={read}")
                continue
            if per.get(site, 0) >= per_site:
                skipped.append(f"{hit.url}: per_site={per_site} already read from {site}")
                continue
            per[site] = per.get(site, 0) + 1
            picked.append(hit.url)
            origin[hit.url] = searches[i]
        rank += 1
    return picked, origin, skipped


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


async def _refocused(rt, request, page, query, wait=REFOCUS_WAIT_S):
    """`page`, a first slice, again as its passages for `query`, read from the
    page cache; `page` itself when that is no better: it fit its share, it is
    partial (not cached), an onion page (never cached: a second read goes
    through tor again), or no passage mentions the query. waits `wait`
    seconds at most."""
    if page.error or page.partial or not page.truncated or net.holds_onion(request.url):
        return page
    try:
        again = await asyncio.wait_for(fetch_mod.fetch(rt, request.url, request.lang, request.max_chars, focus=query),
                                       wait)
    except TimeoutError:
        return page.with_note(f"research: its passages for the query did not come within {wait:.0f} s "
                              "(REFOCUS_WAIT_S, or what was left of FETCH_MANY_DEADLINE_S); this is its first slice")
    if again.error or again.text == page.text:
        return page
    return again.with_note(f"research: {page.chars_total} characters, more than its share of {request.max_chars}, "
                           "and no focus given: these are its passages for the query that found it")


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
    urls, origin, skipped = pick(searches, read, per_site)
    shared = not max_chars
    if shared and urls:
        max_chars = max(800, min(6000, PAGES_BUDGET_CHARS // len(urls)))
    requests = []
    for url in urls:
        s = origin[url]
        # focus: the caller's words, or "auto": the words of the query that
        # found the page, which is in the page's language
        f = s.query if (focus or "").strip().lower() == "auto" else focus
        requests.append(FetchRequest(url=url, lang=s.lang or None, max_chars=max_chars, focus=f or None))
    pages = []
    if requests:
        # what the searches left, not a fresh FETCH_MANY_DEADLINE_S
        left = max(1.0, end - time.monotonic())
        reader = search_mod.with_limits(rt, FETCH_MANY_DEADLINE_S=left,
                                        FETCH_DEADLINE_S=min(left, float(config.FETCH_DEADLINE_S)))
        pages = await fetch_mod.fetch_many(reader, requests)

    def second_wait():
        """how long a second read may take now; 0 when too little is left."""
        left = end - time.monotonic()
        return min(REFOCUS_WAIT_S, left) if left >= SECOND_READ_MIN_S else 0

    if shared and pages and (wait := second_wait()):
        requests, pages = map(list, zip(*await asyncio.gather(*(_sized(rt, r, p, wait)
                                                                for r, p in zip(requests, pages)))))
    if not (focus or "").strip() and pages:
        if wait := second_wait():
            pages = list(await asyncio.gather(*(_refocused(rt, r, p, origin[r.url].query, wait)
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
               + (f"; {len(skipped)} results not read (see skipped)" if skipped else ""))
    # counted, not cut in silence (review 2026-11-25)
    if len(skipped) > SKIPPED_SHOWN:
        skipped = [*skipped[:SKIPPED_SHOWN], f"... and {len(skipped) - SKIPPED_SHOWN} more"]
    return ResearchReply(searches=searches, pages=pages, skipped=skipped, summary=summary)
