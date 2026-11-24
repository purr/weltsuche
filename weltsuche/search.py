"""fan a query out to several engines, merge and rank what comes back."""

import asyncio
import logging
from urllib.parse import parse_qsl, urlencode, urlsplit

from . import engines, net
from .models import EngineStatus, SearchReply

log = logging.getLogger("weltsuche.search")

_TRACKING = ("utm_", "fbclid", "gclid", "yclid", "mc_cid", "mc_eid", "_ga", "ref_src", "spm", "srsltid")

# host labels that only pick a variant of the same page (www., the mobile
# site). dropped anywhere left of the registrable name, so post.m.smzdm.com
# and post.smzdm.com, which both engines listed for one article, merge.
_VARIANT_LABELS = ("www", "m", "mobile")


def normalize_url(url):
    """the same page under two spellings is one hit."""
    try:
        p = urlsplit(url)
    except ValueError:
        return url
    labels = p.netloc.lower().split(".")
    host = ".".join(label for i, label in enumerate(labels)
                    if not (label in _VARIANT_LABELS and len(labels) - i > 2))
    path = p.path.rstrip("/") or "/"
    query = [(k, v) for k, v in parse_qsl(p.query, keep_blank_values=True) if not k.lower().startswith(_TRACKING)]
    return host + path + ("?" + urlencode(sorted(query)) if query else "")


def pick_engines(config, lang, engines_arg):
    """the engines of one search: the caller's names, where a set name
    (ENGINE_SETS) stands for its engines in `lang`; without names, the
    language's defaults. order kept, repeats dropped."""
    out = []
    for given in engines_arg or []:
        name = (given or "").strip().lower()
        members = config.ENGINE_SETS.get(name)
        for engine in (members.get(lang) or members["*"]) if members is not None else [name]:
            if engine and engine not in out:
                out.append(engine)
    # no names, or only empty ones: the language's defaults
    return out or list(config.ENGINES_BY_LANG.get(lang) or config.ENGINES_BY_LANG["*"])


def parse_lang(config, lang, region):
    """(lang, region) from what the caller passed. a tag like "zh-TW",
    "zh-Hant-HK" or "pt_BR" gives both: the language, and the region when
    none was passed, so traditional-chinese sources are not searched from
    mainland china; "zh-Hant" alone means taiwan. three-letter languages
    ("fil", "haw") stay whole: cut to two letters they named another
    language. a language REGION_BY_LANG does not know, or a region that is
    no country code ("all"), gives no region (""), which the engines read as
    "any country"."""
    subtags = (lang or config.DEFAULT_LANG).strip().lower().replace("_", "-").split("-")
    code = subtags[0][:3] or config.DEFAULT_LANG
    if not region:
        region = next((s for s in subtags[1:] if len(s) == 2 and s.isalpha()), "")
        if not region and "hant" in subtags[1:]:
            region = "tw"
    region = (region or config.REGION_BY_LANG.get(code) or "").strip().lower()
    return code, region if len(region) == 2 and region.isalpha() else ""


def merge(per_engine, max_results, weights=None):
    """per_engine: list of (engine_name, [Hit]). reciprocal-rank fusion with a
    bonus for agreement between engines; `weights` scales an engine's hits.
    returns new Hit objects with `engines` set, best first."""
    weights = weights or {}
    merged, scores = {}, {}
    for name, hits in per_engine:
        weight = weights.get(name, 1.0)
        for rank, hit in enumerate(hits):
            key = normalize_url(hit.url)
            entry = merged.get(key)
            if entry is None:
                entry = merged[key] = hit.model_copy(update={"engines": []})
                scores[key] = 0.0
            scores[key] += weight / (rank + 1)
            if name not in entry.engines:
                entry.engines.append(name)
            if len(hit.snippet) > len(entry.snippet):
                entry.snippet = hit.snippet
            if not entry.title and hit.title:
                entry.title = hit.title
    order = sorted(merged, key=lambda k: scores[k] * (1.0 + 0.5 * (len(merged[k].engines) - 1)), reverse=True)
    return [merged[k] for k in order[:max_results]]


# engines whose query language takes google-style operators (site:,
# -site:, filetype:, quotes, OR); the others get the bare query and their
# results are filtered here instead
DORK_ENGINES = {"startpage", "duckduckgo", "brave", "bing", "yahoo", "yandex", "so360", "marginalia", "naver",
                "seznam", "daum", "baidu"}
TIMES = ("day", "week", "month", "year")


def _domain(d):
    d = (d or "").strip().lower()
    d = d.split("://", 1)[-1].split("/", 1)[0]
    return d[4:] if d.startswith("www.") else d


def _on(url, domains):
    host = (urlsplit(url).hostname or "").lower()
    return any(host == d or host.endswith("." + d) for d in domains)


def dorked(query, sites, exclude, filetype):
    """the query with the operators for `sites`, `exclude` and `filetype`
    added, as google, bing and duckduckgo read them."""
    q = query
    if sites:
        q += " " + (f"site:{sites[0]}" if len(sites) == 1 else "(" + " OR ".join(f"site:{s}" for s in sites) + ")")
    for s in exclude:
        q += f" -site:{s}"
    if filetype:
        q += f" filetype:{filetype}"
    return q


def _filtered(hits, sites, exclude, filetype):
    out = []
    for h in hits:
        if sites and not _on(h.url, sites):
            continue
        if exclude and _on(h.url, exclude):
            continue
        if filetype:
            path = urlsplit(h.url).path.lower()
            if not (path.endswith("." + filetype) or f".{filetype}?" in h.url.lower()):
                continue
        out.append(h)
    return out


async def search(rt, query, lang=None, region=None, engines_arg=None, max_results=None, params=None,
                 sites=None, exclude_sites=None, filetype=None, time=None):
    config = rt.config
    lang, region = parse_lang(config, lang, region)
    if not query.strip():
        # sent on, an empty query came back from the engines as drift or as
        # their errors
        return SearchReply(query=query, lang=lang, region=region, results=[], engines=[],
                           summary="empty query: nothing was searched")
    names = pick_engines(config, lang, engines_arg)
    n_each = max(1, int(config.PER_ENGINE_RESULTS))
    max_results = max(1, int(max_results or config.MAX_RESULTS))
    weights = {name: getattr(mod, "WEIGHT", 1.0) for name, mod in engines.MODULES.items()}
    sites = [d for d in map(_domain, sites or []) if d]
    exclude = [d for d in map(_domain, exclude_sites or []) if d]
    filetype = (filetype or "").strip().lower().lstrip(".") or None
    notes = []
    params = dict(params or {})
    if time:
        t = str(time).strip().lower()
        if t in TIMES:
            params["time"] = t
        else:
            notes.append(f"time={time!r} ignored: one of {', '.join(TIMES)}")
    dork = dorked(query, sites, exclude, filetype)

    def engine_params(name):
        # the freshness filter is only sent to the engines that take it: for
        # the others it would be listed as "not used" on every status line
        allowed = getattr(engines.MODULES.get(name), "PARAMS", None) or {}
        return {k: v for k, v in params.items() if k != "time" or "time" in allowed} or None

    deadline = float(getattr(config, "SEARCH_ENGINE_DEADLINE_S", 60))

    async def bounded(name):
        # one engine's queue (spacing behind sibling searches), toll or slow
        # answer never holds the whole search: past the deadline it answers
        # as timed out and the others carry the query
        try:
            return await asyncio.wait_for(
                engines.run(name, rt.http, rt.breakers, rt.cache, config, dork if name in DORK_ENGINES else query,
                            lang, region, n_each, engine_params(name)), deadline)
        except TimeoutError:
            log.warning("engine %s: no answer within %.0fs for %r", name, deadline, query)
            return [], EngineStatus(engine=name, ok=False, count=0,
                                    note=f"timed out after {deadline:.0f}s (SEARCH_ENGINE_DEADLINE_S): the engine "
                                         f"or its queue was too slow; the others carried the query, worth a retry later")

    results = await asyncio.gather(*(bounded(name) for name in names))
    per_engine = [(status.engine, _filtered(hits, sites, exclude, filetype) if (sites or exclude or filetype) else hits)
                  for hits, status in results]
    statuses = [status for _, status in results]
    if params.get("time"):
        undated = [n for n in names if "time" not in (getattr(engines.MODULES.get(n), "PARAMS", None) or {})]
        if undated:
            notes.append(f"time={params['time']} not applied by {', '.join(undated)} (no date filter there)")
    merged = merge(per_engine, max_results, weights)

    answered = [s.engine for s in statuses if s.ok and s.count]
    # names only: why each engine did not answer is in its status already
    empty = [s.engine for s in statuses if s.ok and not s.count]
    failed = [s.engine for s in statuses if not s.ok]
    return SearchReply(
        query=query, lang=lang, region=region, results=merged, engines=statuses,
        summary=f"{len(merged)} results from {', '.join(answered) or 'no engine'}"
                + (f"; nothing found by {', '.join(empty)}" if empty else "")
                + (f"; no answer from {', '.join(failed)} (see engines)" if failed else "")
                + (f"; searched as {dork!r} on the web engines" if dork != query else "")
                + "".join(f"; {n}" for n in notes),
    )


async def search_many(rt, queries, concurrency=3):
    """queries: server.Query objects. run `concurrency` at a time; engines
    within one query run in parallel anyway."""
    sem = asyncio.Semaphore(concurrency)

    async def one(q):
        async with sem:
            try:
                return await search(rt, q.query, q.lang, q.region, q.engines, q.max_results, q.params,
                                    q.sites, q.exclude_sites, q.filetype, q.time)
            except Exception as e:  # one query's failure must not lose the others' answers; logged with its traceback
                log.exception("search_many: %r", q.query)
                return SearchReply(query=q.query, lang=q.lang or "", region=q.region or "", results=[], engines=[],
                                   summary=f"internal error, a weltsuche bug (the traceback is in weltsuche.log): {net.describe(e)}")

    return await asyncio.gather(*(one(q) for q in queries))
