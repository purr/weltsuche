"""`research`: several searches and the best pages they found, read, in one
tool call. the turn a model spends reading the search results and picking
urls, and the second tool call to fetch them, are saved; with `focus` only
the passages that matter come back.

pages are picked round-robin across the searches (the first hit of every
search, then the second of every search, ...), so a question searched in four
languages reads sources of all four, at most `per_site` from one domain.
every result that was not read is named in `skipped` with the reason.
"""

import logging
from urllib.parse import urlsplit

from . import fetch as fetch_mod
from . import search as search_mod
from .models import FetchRequest, Hit, ResearchReply, SearchReply

log = logging.getLogger("weltsuche.research")

READ_MAX = 15
# search hits that are not worth a page read: the engines' own pages, and
# video pages whose text is a player (youtube is read through its transcript
# route, so it stays)
_NOT_PAGES = ("google.com/search", "bing.com/search", "duckduckgo.com/", "startpage.com/", "yandex.ru/search",
              "baidu.com/s?")


def _site(url):
    host = (urlsplit(url).hostname or "").lower()
    parts = host.split(".")
    return ".".join(parts[-3:]) if len(parts) > 2 and len(parts[-2]) <= 3 else ".".join(parts[-2:])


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
            site = _site(hit.url)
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


async def research(rt, queries, read=6, focus=None, max_chars=None, per_site=2, results=8):
    """queries: models.Query objects. returns a ResearchReply."""
    read = max(0, min(int(read if read is not None else 6), READ_MAX))
    per_site = max(1, int(per_site or 2))
    results = max(1, min(int(results or 8), 30))
    for q in queries:
        if not q.max_results:
            q.max_results = results
    searches: list[SearchReply] = await search_mod.search_many(rt, queries)
    urls, origin, skipped = pick(searches, read, per_site)
    requests = []
    for url in urls:
        s = origin[url]
        # focus: the caller's words, or "auto": the words of the query that
        # found the page, which is in the page's language
        f = s.query if (focus or "").strip().lower() == "auto" else focus
        requests.append(FetchRequest(url=url, lang=s.lang or None, max_chars=max_chars, focus=f or None))
    pages = await fetch_mod.fetch_many(rt, requests) if requests else []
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
    return ResearchReply(searches=searches, pages=pages, skipped=skipped[:40], summary=summary)
