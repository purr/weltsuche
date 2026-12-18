"""Source selection for the search tool, before spending its web budget."""

import asyncio
import math
import re
from urllib.parse import urlsplit

from . import dorks
from .corpus import LOOKUP_TIMEOUT, words_of
from .models import EngineStatus, SearchReply

CATALOGS = {
    "openlibrary.org": "openlibrary", "pubmed.ncbi.nlm.nih.gov": "pubmed",
    "clinicaltrials.gov": "clinicaltrials", "arxiv.org": "arxiv",
    "github.com": "github", "npmjs.com": "npm", "crates.io": "crates",
}
# a timed out publisher gets this long to answer from its saved copy
FALLBACK_GRACE_S = 1.0


def _title_score(title, phrase, wanted):
    """Keep exact API names ahead of overview pages, even with opaque page paths."""
    title = title.strip().casefold()
    if len(wanted) < 2:
        return 0
    if title == phrase:
        return .8
    # A dotted reference may spell "work group runner" as tasks.WorkGroupRunner.
    if "." in title and title.rsplit(".", 1)[1].replace("_", "") == "".join(phrase.split()):
        return .6
    words = set(words_of(title))
    return .25 * len(words & wanted) / max(1, len(words | wanted))


def _rank(query, lists, limit):
    """Collapse anchor variants and reward exact symbol names across indexes."""
    wanted = set(words_of(query))
    phrase = query.strip().casefold()
    scores, distinct = {}, {}
    for hits in lists:
        for i, hit in enumerate(hits):
            url = hit.url
            if url in distinct:
                first = distinct[url]
                first.engines.extend(e for e in hit.engines if e not in first.engines)
                continue
            distinct[url] = hit
            address = urlsplit(url)
            stem = address.path.rsplit("/", 1)[-1].rsplit(".", 1)[0].casefold()
            parts = stem.split(".")
            match = len(wanted.intersection(words_of(stem))) / max(1, len(wanted))
            context = len(wanted.intersection(words_of(address.netloc))) / max(1, len(wanted))
            # A public module function often has a shorter name than methods on its related classes.
            module_match = len(parts) == 2 and parts[-1] in wanted and len(wanted) > 1
            scores[url] = (_title_score(hit.title, phrase, wanted)
                           + 1 / (i + 3) + .25 * match + .4 * (stem.replace("-", " ") == phrase or stem == phrase)
                           + .2 * module_match
                           + .15 * (parts[-1] in wanted) + .25 * context - .027 * math.log2(len(parts)))
    return sorted(distinct.values(), key=lambda h: -scores[h.url])[:limit]


def _choose(sources, query, lang, sites, exclude, automatic):
    from .search import _on
    words = set(words_of(query))
    eligible = [r for r in sources if (not sites or _on(r, sites)) and not _on(r, exclude)]
    if automatic and sites and not all(any(urlsplit(r).hostname == site for r in eligible) for site in sites):
        return []

    def score(root):
        _, language, keys = sources[root]
        return 2 * len(words.intersection(k.casefold() for k in keys)) + (language == lang)

    ranked = sorted(eligible, key=score, reverse=True)
    if automatic and not sites:
        # Keep general questions on the web. A bare brand or a long
        # sentence mentioning a library is weak evidence of an API lookup.
        if len(words) < 2 or len(words) > 8 or not re.search(r"\w[._]\w|\b(?:api|docs?|documentation)\b", query, re.I):
            return []
        ranked = [r for r in ranked if score(r) >= 2]
    return ranked


async def lookup(rt, query, lang, region, mode, limit, params, sites, exclude, filetype, time, *,
                 automatic=False, budget=None):
    """A missing automatic route leaves the normal web path unchanged."""
    from .search import _domain
    online = mode == "docs"
    corpus = getattr(rt, "corpus", None)

    def unavailable(reason):
        if automatic:
            return None
        status = EngineStatus(engine=mode, ok=False, count=0, note=reason)
        return SearchReply(query=query, lang=lang, region=region, results=[], engines=[status], summary=reason)

    if not corpus or not corpus.sources:
        return unavailable("no LOCAL_SOURCES configured")
    if params or time or any(t.kind != dorks.WORD or t.sign for t in dorks.tokenize(query)):
        return unavailable("use plain words with sites, exclude_sites or filetype. No time, params or query operators")
    sites = list(filter(None, map(_domain, sites or [])))
    exclude = list(filter(None, map(_domain, exclude or [])))
    filetype = (filetype or "").strip().lower().lstrip(".")
    words = words_of(query)
    if not words:
        return unavailable("no searchable terms")
    roots = _choose(corpus.sources, query, lang, sites, exclude, automatic)
    if not roots:
        return unavailable("no configured source within the requested sites")
    publishers = [r for r in roots if corpus.sources[r][0] != "pages"]
    # Bound active work even for a large personal catalog. The query stays
    # here. Only a fixed publisher file is retrieved, never a search URL.
    selected = publishers[:3]
    if budget is None:
        budget = rt.config.SEARCH_ENGINE_DEADLINE_S
    candidates = max(limit, 25)
    jobs = {f"docs:{root}": asyncio.create_task(corpus.publisher(root, query, candidates, online, filetype))
            for root in selected}
    jobs["local"] = asyncio.create_task(corpus.pages(words, roots, candidates, filetype))
    try:
        _, late = await asyncio.wait(jobs.values(), timeout=budget)
        for task in late:
            # only an expired budget should pause later clients.
            task.cancel(LOOKUP_TIMEOUT)
        if late:
            # the saved copy a timed out publisher falls back to was parsed again, 8x past a budget of 0.3 s
            await asyncio.wait(late, timeout=FALLBACK_GRACE_S)
    finally:
        for task in jobs.values():
            task.cancel()
        await asyncio.gather(*jobs.values(), return_exceptions=True)
    lists, statuses = [], []
    for engine, task in jobs.items():
        if task.cancelled() or task.exception() is not None:
            note = "index lookup timed out" if task.cancelled() else type(task.exception()).__name__
            statuses.append(EngineStatus(engine=engine, ok=False, count=0, note=note))
            continue
        hits, status = task.result()
        statuses.append(status)
        lists.append(hits)
    results = _rank(query, lists, limit)
    summary = f"{mode}: {len(results)} results, {len(selected)} of {len(publishers)} publisher indexes selected"
    if failed := [s.engine for s in statuses if not s.ok]:
        summary += ", unavailable: " + ", ".join(failed)
    if not online:
        summary += ", offline (no page reads)"
    return SearchReply(query=query, lang=lang, region=region, results=results, engines=statuses, summary=summary)
