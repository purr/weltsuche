"""fan a query out to several engines, merge and rank what comes back."""

import asyncio
import difflib
import logging
import re
from types import SimpleNamespace
from urllib.parse import parse_qsl, urlencode, urlsplit

from . import dorks as dorks_mod
from . import engines, net
from .engines.common import word_count
from .models import EngineStatus, SearchReply

log = logging.getLogger("weltsuche.search")

_TRACKING = ("utm_", "fbclid", "gclid", "yclid", "mc_cid", "mc_eid", "_ga", "ref_src", "spm", "srsltid")

# host labels that only pick a variant of the same page (www., the mobile
# site). dropped anywhere left of the registrable name, so post.m.smzdm.com
# and post.smzdm.com, which both engines listed for one article, merge.
_VARIANT_LABELS = ("www", "m", "mobile")

SEARCH_MANY_CONCURRENCY = 3
# a search_many call ends within this many SEARCH_ENGINE_DEADLINE_S, and a
# search with less than SEARCH_START_MIN_S left of it is not started
SEARCH_MANY_WAVES = 2
SEARCH_START_MIN_S = 10

# site engines asked by one search: each is a site: query on a carrier that
# also serves plain searches, and one batch of forum searches rested all
# three carriers (2026-10-30)
SITE_ENGINES_PER_SEARCH = 3

# runs of one engine running or waiting in this process, 2 x the 8 queries
# one call may carry: past it a new run is refused at once, since runs that
# outlive their deadline (below) would otherwise pile up behind its spacing
ENGINE_QUEUED = 16

# engine runs going on now, by (id(runtime), engine, lang, region, n, query,
# params). a run past SEARCH_ENGINE_DEADLINE_S is shielded, not cancelled:
# wait_for cancelled it and its answer was lost, so the same search asked
# again started from nothing (2026-10-30). it lands in engines.run's cache,
# and the same run asked meanwhile joins it. Runtime.close cancels its own.
_INFLIGHT = {}

# binary documents ignore their query (cache busters, trackers): one research
# call read x.pdf and x.pdf?s as two pages. text formats keep it (.md?plain=1)
_STATIC_FILES = (".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".odt", ".ods", ".odp", ".rtf",
                 ".epub", ".djvu", ".zip", ".7z", ".rar", ".jpg", ".jpeg", ".png", ".gif", ".webp")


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
    if path.lower().endswith(_STATIC_FILES):
        return host + path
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


# language names a model passes for `lang` as readily as codes, english and
# native, and the country codes it mistakes for language codes ("jp"), each
# to the tag parse_lang reads. 'chinese' cut to three letters was 'chi'.
# norwegian is nb, the code REGION_BY_LANG and startpage know
LANGUAGE_NAMES = {
    "english": "en", "chinese": "zh", "mandarin": "zh", "中文": "zh", "汉语": "zh", "simplified chinese": "zh-cn",
    "traditional chinese": "zh-tw", "繁體中文": "zh-tw", "cantonese": "zh-hk", "japanese": "ja", "日本語": "ja",
    "korean": "ko", "한국어": "ko", "russian": "ru", "русский": "ru", "ukrainian": "uk", "українська": "uk",
    "german": "de", "deutsch": "de", "french": "fr", "français": "fr", "francais": "fr", "spanish": "es",
    "español": "es", "espanol": "es", "portuguese": "pt", "português": "pt", "portugues": "pt",
    "brazilian portuguese": "pt-br", "italian": "it", "italiano": "it", "dutch": "nl", "nederlands": "nl",
    "polish": "pl", "polski": "pl", "turkish": "tr", "türkçe": "tr", "czech": "cs", "čeština": "cs",
    "swedish": "sv", "svenska": "sv", "danish": "da", "dansk": "da", "norwegian": "nb", "norsk": "nb",
    "finnish": "fi", "suomi": "fi", "hungarian": "hu", "magyar": "hu", "greek": "el", "ελληνικά": "el",
    "hebrew": "he", "עברית": "he", "arabic": "ar", "العربية": "ar", "persian": "fa", "farsi": "fa",
    "فارسی": "fa", "hindi": "hi", "हिन्दी": "hi", "thai": "th", "ไทย": "th", "vietnamese": "vi",
    "tiếng việt": "vi", "indonesian": "id", "bahasa indonesia": "id",
    "jp": "ja", "cn": "zh", "kr": "ko", "tw": "zh-tw", "hk": "zh-hk", "gr": "el", "ua": "uk", "cz": "cs",
    "il": "he", "br": "pt-br", "dk": "da",
}

# the language a query's script gives away, checked in this order: kana
# before han, since japanese writes both; at least two letters of the script,
# so a symbol (π, μ) in an english query does not make it greek
_SCRIPTS = (
    ("ja", re.compile("[぀-ヿ]")),
    ("ko", re.compile("[ᄀ-ᇿ㄰-㆏가-힯]")),
    ("zh", re.compile("[㐀-䶿一-鿿豈-﫿]")),
    ("ru", re.compile("[Ѐ-ӿ]")),
    ("he", re.compile("[֐-׿]")),
    ("ar", re.compile("[؀-ۿ]")),
    ("el", re.compile("[Ͱ-Ͽ]")),
    ("th", re.compile("[฀-๿]")),
)


def lang_code(lang):
    """`lang` as a tag parse_lang reads: a language name ("chinese",
    "deutsch") or a country code taken for a language ("jp") becomes its
    code; anything else is passed on as given."""
    text = (lang or "").strip()
    return LANGUAGE_NAMES.get(text.lower(), text)


def script_lang(query):
    """the language a query's script gives away, or "" for latin and other
    scripts. any cyrillic reads as ru and arabic script as ar: the reply's
    note names the guess so a caller can correct it."""
    return next((lang for lang, script in _SCRIPTS if len(script.findall(query)) >= 2), "")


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
    # letters only: the code reaches Accept-Language, wikipedia's host and
    # google's user agent, and 'e\nx' went into them as it was (review 2026-10-30)
    code = re.sub(r"[^a-z]", "", subtags[0])[:3] or config.DEFAULT_LANG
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
        scored = set()
        for rank, hit in enumerate(hits):
            key = normalize_url(hit.url)
            if key in scored:
                # one engine listing a page twice (www. and bare, a tracking
                # query) scored it twice and outranked pages two engines agreed on (review 2026-11-25)
                continue
            scored.add(key)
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
DORK_ENGINES = {"startpage", "google", "duckduckgo", "brave", "bing", "yahoo", "yandex", "so360", "marginalia",
                "naver", "seznam", "daum", "baidu"}
TIMES = ("day", "week", "month", "year")


def _domain(d):
    """the host a domain filter names, or "": without scheme, 'site:', path,
    port, a leading 'www.' or '*.' and trailing dots. 'site:github.com' was
    matched as a host and every hit dropped (2026-10-30). never raises;
    _not_bare says whether the entry was more than a host."""
    d = (d or "").strip().lower().removeprefix("site:")
    # a query or fragment ends the host too: 'reddit.com?x=1' was kept whole
    # and matched no hit (review 2026-11-24)
    d = re.split(r"[/?#]", d.split("://", 1)[-1], maxsplit=1)[0].rsplit("@", 1)[-1]
    d = d.split("]", 1)[0].lstrip("[") if d.startswith("[") else d.split(":", 1)[0]
    d = d.rstrip(".").removeprefix("*.")
    return d[4:] if d.startswith("www.") else d


# one label of a host name: letters (any script), digits, '_' and inner '-'
_LABEL = re.compile(r"(?!-)[\w-]+(?<!-)")


def _not_bare(entry):
    """why a domain filter entry is no bare host, or "". a path had widened
    'reddit.com/r/x' to all of reddit without a word (2026-10-30)."""
    text = (entry or "").strip()
    host = _domain(text)
    if any(c.isspace() for c in text):
        return "has blank space in it"
    if not host:
        return "names no host"
    parts = re.split(r"[/?#]", text.split("://", 1)[-1], maxsplit=1)
    if len(parts) > 1 and parts[1].strip("/?#"):
        return "is not a bare domain"
    # 'a.com,b.com', '"github.com"', '*' and '-site:x.com' passed as hosts
    # and every hit was dropped by a filter nothing could match (review 2026-11-24)
    if ":" not in host and not all(_LABEL.fullmatch(label) for label in host.split(".")):
        return "is no host name"
    return ""


def _on(url, domains):
    try:
        host = (urlsplit(url).hostname or "").lower()
    except ValueError:
        # 'http://[::1' raised out of the whole query (2026-10-30): no host, on no domain
        return False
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


def _of_type(url, filetype):
    """whether a hit's url names the file type: its extension, a path segment
    (arxiv.org/pdf/2310.06825, plone's x.pdf/view) or a query value
    (?format=pdf), the extensionless pdf links engines return for filetype:."""
    try:
        parts = urlsplit(url)
    except ValueError:
        # 'http://[::1/x.pdf' raised "Invalid IPv6 URL" out of the whole query
        # under a filetype filter (review 2026-11-25), as in _on
        return False
    path = parts.path.lower()
    if path.endswith("." + filetype) or f".{filetype}/" in path or filetype in path.split("/"):
        return True
    return any(v.lower() == filetype or v.lower().endswith("." + filetype) for _, v in parse_qsl(parts.query))


def _filtered(hits, sites, exclude, filetype):
    out = []
    for h in hits:
        if sites and not _on(h.url, sites):
            continue
        if exclude and _on(h.url, exclude):
            continue
        if filetype and not _of_type(h.url, filetype):
            continue
        out.append(h)
    return out


async def search(rt, query, lang=None, region=None, engines_arg=None, max_results=None, params=None,
                 sites=None, exclude_sites=None, filetype=None, time=None):
    config = rt.config
    notes = []
    if not lang:
        # without a lang every query was searched as english
        lang = script_lang(query)
        if lang:
            notes.append(f"lang {lang}: from the query's script")
    lang, region = parse_lang(config, lang_code(lang), region)

    def refused(summary, statuses=()):
        return SearchReply(query=query, lang=lang, region=region, results=[], engines=list(statuses), summary=summary)

    if not query.strip():
        # sent on, an empty query came back from the engines as drift or as
        # their errors
        return refused("empty query: nothing was searched")
    for label, entries in (("sites", sites), ("exclude_sites", exclude_sites)):
        for entry in entries or []:
            why = _not_bare(entry) if (entry or "").strip() else ""
            if why:
                like = _domain(entry) if why == "is not a bare domain" else "example.com"
                return refused(f"{label}: {entry!r} {why}; give the host only, like {like}; nothing was searched")
    known = {*engines.names(config), *config.ENGINE_SETS}
    given = list(dict.fromkeys(n for n in ((g or "").strip().lower() for g in engines_arg or []) if n))
    unknown = [_unknown(config, n) for n in given if n not in known]
    asked_for = [n for n in given if n in known]
    if given and not asked_for:
        # the defaults in their place would answer another question than the
        # one asked (code, papers, shops) without a word
        return refused(f"nothing was searched: no engine or set named {', '.join(map(repr, given))} (see engines)",
                       unknown)
    names, skipped = _left_out(config, pick_engines(config, lang, asked_for),
                               {n for n in asked_for if n not in config.ENGINE_SETS}, query)
    n_each = max(1, int(config.PER_ENGINE_RESULTS))
    max_results = max(1, int(max_results or config.MAX_RESULTS))
    weights = {name: getattr(mod, "WEIGHT", 1.0) for name, mod in engines.MODULES.items()}
    sites = [d for d in map(_domain, sites or []) if d]
    exclude = [d for d in map(_domain, exclude_sites or []) if d]
    filetype = (filetype or "").strip().lower().lstrip(".") or None
    params = dict(params or {})
    if time:
        t = str(time).strip().lower()
        if t in TIMES:
            params["time"] = t
        else:
            notes.append(f"time={time!r} ignored: one of {', '.join(TIMES)}")
    dork = dorked(query, sites, exclude, filetype)

    def takes_time(name):
        # a site engine has no module: its carrier's PARAMS are its own, and
        # time=week never reached reddit's carrier (review 2026-11-25)
        carrier = (config.SITE_ENGINES.get(name) or (name, None))[0]
        return "time" in (getattr(engines.MODULES.get(carrier), "PARAMS", None) or {})

    def engine_params(name):
        # the freshness filter is only sent to the engines that take it: for
        # the others it would be listed as "not used" on every status line
        timed = takes_time(name)
        return {k: v for k, v in params.items() if k != "time" or timed} or None

    deadline = float(config.SEARCH_ENGINE_DEADLINE_S)

    async def bounded(name):
        # the query's operators in the engine's own dialect; what it cannot
        # take comes back as filters on its hits (dorks.py)
        carrier = (config.SITE_ENGINES.get(name) or (name, None))[0]
        rw = dorks_mod.rewrite(dork if name in DORK_ENGINES else query, carrier)
        if not rw.query:
            return [], EngineStatus(engine=name, ok=True, count=0, note="; ".join(rw.notes)), rw
        asked = engine_params(name)
        if rw.params.get("time") and takes_time(name) and not (asked or {}).get("time"):
            asked = {**(asked or {}), "time": rw.params["time"]}
        task = _flight(rt, name, rw.query, lang, region, n_each, asked)
        if task is None:
            return [], EngineStatus(engine=name, ok=False, count=0, note=(
                f"rate limited here: {ENGINE_QUEUED} runs of {name} are running or waiting in this process; "
                f"use other engines meanwhile, or call again later with fewer queries")), rw
        # one engine's queue (spacing behind sibling searches), toll or slow
        # answer never holds the whole search: past the deadline it answers
        # as timed out and the others carry the query, while its run goes on
        # tor is slower: an onion engine's two hops of circuits, and on first
        # use tor's download and bootstrap
        limit, setting = ((float(config.ONION_SEARCH_DEADLINE_S), "ONION_SEARCH_DEADLINE_S") if engines.is_onion(name)
                          else (deadline, "SEARCH_ENGINE_DEADLINE_S"))
        try:
            hits, status = await asyncio.wait_for(asyncio.shield(task), limit)
        except TimeoutError:
            log.warning("engine %s: no answer within %.0fs for %r", name, limit,
                        "(an onion search)" if engines.is_onion(name) else query)
            return [], EngineStatus(engine=name, ok=False, count=0, note=(
                f"timed out after {limit:.0f}s ({setting}): the engine or its queue was too slow; "
                f"the others carried the query; its run goes on: the same search asked again gets its answer "
                f"from the cache")), rw
        if rw.notes:
            status = status.model_copy(update={"note": "; ".join(n for n in (status.note, *rw.notes) if n)})
        return hits, status, rw

    results = await asyncio.gather(*(bounded(name) for name in names))
    # an engine is trusted with the site restrictions it was sent; only what
    # its dialect could not take is filtered here, so brave's unresolved
    # redirects stay (review 2026-11-24). an engine without a dialect got the
    # typed operators as typed and the arguments not at all: both hold there.
    # file types hold everywhere: filetype:pdf brought 10 to 17% other pages
    # on startpage and brave (measured 2026-11-24)
    typed = dorks_mod.filters(query)
    per_engine, statuses, cut = [], [], 0
    for hits, status, rw in results:
        dialect, got_args = rw.engine in dorks_mod.DIALECTS, status.engine in DORK_ENGINES
        only = list(dict.fromkeys(rw.sites + ([] if got_args else sites) + ([] if dialect else typed["sites"])))
        out = list(dict.fromkeys(rw.exclude_sites + ([] if got_args else exclude)
                                 + ([] if dialect else typed["exclude_sites"])))
        kind = filetype or typed["filetype"] or rw.filetype or None
        kept = _filtered(hits, only, out, kind) if (only or out or kind) else hits
        if len(kept) < len(hits):
            cut += len(hits) - len(kept)
            note = f"{len(hits) - len(kept)} of {len(hits)} hits left out by the site and file type filters"
            status = status.model_copy(update={"note": "; ".join(n for n in (status.note, note) if n)})
        per_engine.append((status.engine, kept))
        statuses.append(status)
    # a clear-web engine's onion results pass the abuse list and the csam
    # filter too; an onion engine's passed them in engines.run. all at once:
    # one after another, each could wait onion.SCREEN_WAIT_S for the list (review 2026-11-25)
    unscreened = [i for i, (name, kept) in enumerate(per_engine)
                  if not engines.is_onion(name) and any(net.holds_onion(h.url) for h in kept)]
    for i, (kept, screened) in zip(unscreened, await asyncio.gather(
            *(rt.onion.screen(per_engine[i][1], onion_engine=False) for i in unscreened))):
        per_engine[i] = (per_engine[i][0], kept)
        if screened:
            statuses[i] = statuses[i].model_copy(update={"note": "; ".join(n for n in (statuses[i].note, screened) if n)})
    if cut:
        notes.append(f"{cut} hits left out by the site and file type filters (see engines)")
    if params.get("time"):
        # takes_time, which reads a site engine's carrier: by its own module,
        # which it has none of, reddit was named as not applying time=week (review 2026-11-25)
        undated = [n for n in names if not takes_time(n)]
        if undated:
            notes.append(f"time={params['time']} not applied by {', '.join(undated)} (no date filter there)")
    merged = merge(per_engine, max_results, weights)

    answered = [s.engine for s in statuses if s.ok and s.count]
    # names only: why each engine did not answer is in its status already
    empty = [s.engine for s in statuses if s.ok and not s.count]
    failed = [s.engine for s in statuses if not s.ok]
    left = [s.engine for s in (*unknown, *skipped)]
    if not merged and not any(s.ok for s in statuses):
        hint = _site_hint(config, lang, region, statuses)
        if hint:
            notes.append(hint)
    return SearchReply(
        query=query, lang=lang, region=region, results=merged, engines=[*statuses, *unknown, *skipped],
        summary=f"{len(merged)} results from {', '.join(answered) or 'no engine'}"
                + (f"; nothing found by {', '.join(empty)}" if empty else "")
                + (f"; no answer from {', '.join(failed)} (see engines)" if failed else "")
                + (f"; left out: {', '.join(left)} (see engines)" if left else "")
                + (f"; searched as {dork!r} on the web engines" if dork != query else "")
                + "".join(f"; {n}" for n in notes),
    )


def _unknown(config, name):
    """the status of an engine name that is neither an engine nor a set:
    the nearest names (a typo), else the set names. engines.run answered it
    with the whole catalog of names (2026-10-30)."""
    close = difflib.get_close_matches(name, [*engines.names(config), *config.ENGINE_SETS], n=3, cutoff=0.6)
    hint = f"did you mean {' or '.join(close)}?" if close else f"sets: {', '.join(config.ENGINE_SETS)};"
    return EngineStatus(engine=name, ok=False, count=0,
                        note=f"no engine or set named {name!r}; {hint} engines_status lists them all")


def _left_out(config, names, named, query):
    """(the engines to ask, [EngineStatus] of those left out): the site
    engines past SITE_ENGINES_PER_SEARCH, and an engine with MAX_WORDS
    (wikipedia, which finds only pages holding every word) for a longer
    query unless the caller named it itself (`named`; a set does not count)."""
    site_engines = [e for e in names if e in config.SITE_ENGINES]
    skipped = [EngineStatus(engine=e, ok=False, count=0, note=(
        f"a search runs at most {SITE_ENGINES_PER_SEARCH} site engines; name it in another query"))
        for e in site_engines[SITE_ENGINES_PER_SEARCH:]]
    words = word_count(query)
    for e in names:
        limit = getattr(engines.MODULES.get(e), "MAX_WORDS", None)
        if limit and words > limit and e not in named:
            # no count in the note: chinese counts a word per two characters,
            # and "6 words" for five terms read as a miscount (trial 2026-10-30)
            skipped.append(EngineStatus(engine=e, ok=False, count=0, note=(
                f"query too long: it finds only pages holding every word; name it with at most {limit} words")))
    out = {s.engine for s in skipped}
    return [e for e in names if e not in out], skipped


def flight_owner(rt):
    """the id runtime.close cancels a flight by. a wrapper with limits of its
    own (_Bounded, made by with_limits) counts as the runtime it wraps: keyed by the
    wrapper, its runs outlived close, and a later wrapper at the same
    address joined them (review 2026-11-25)."""
    return id(getattr(rt, "_rt", rt))


def _flight(rt, name, query, lang, region, n, params):
    """the run of one engine query: the one going on now, or a new one; None
    when ENGINE_QUEUED runs of the engine are running or waiting already."""
    loop = asyncio.get_running_loop()
    key = (flight_owner(rt), name, lang, region, n, query, tuple(sorted((k, str(v)) for k, v in (params or {}).items())))
    task = _INFLIGHT.get(key)
    if task is not None and task.get_loop() is loop:
        return task
    if sum(k[:2] == key[:2] and t.get_loop() is loop for k, t in _INFLIGHT.items()) >= ENGINE_QUEUED:
        return None
    task = asyncio.ensure_future(engines.run(name, rt.http, rt.breakers, rt.cache, rt.config, query, lang, region,
                                             n, params))
    _INFLIGHT[key] = task

    def landed(t):
        if _INFLIGHT.get(key) is t:
            del _INFLIGHT[key]
        if not t.cancelled() and t.exception() is not None:
            # retrieved here, or a run nobody waits for any more fails unlogged
            log.warning("engine %s: run for %r failed: %s", name, query, net.describe(t.exception()))
    task.add_done_callback(landed)
    return task


def _site_hint(config, lang, region, statuses):
    """the next step of a search no engine answered: a web search of the
    site of the first failed engine that is no default of the language. its
    site for the region before HOME: by HOME a german ebay search named
    site:ebay.com and grepapp site:grep.app (review 2026-10-31). not for an
    engine that timed out, which is slow, not walled: 'site:bing.com' for a
    slow engine sent the model elsewhere (live check 2026-10-31). not for an
    onion engine either: the web engines do not index its site, and the hint
    named site:<its .onion address> (seen live 2026-11-25)."""
    defaults = set(config.ENGINES_BY_LANG.get(lang) or config.ENGINES_BY_LANG["*"])
    for s in statuses:
        if s.ok or s.engine in defaults or s.note.startswith("timed out") or engines.is_onion(s.engine):
            continue
        host = _home(config, s.engine, region)
        if host:
            return f"search with no engines named and site:{host} in the query"
    return ""


def _home(config, name, region):
    if name in config.SITE_ENGINES:
        # site_engine reads both shapes: [1][0] of ("startpage", "x.org")
        # was its first letter (review 2026-11-24)
        domains = engines.site_engine(config.SITE_ENGINES[name])[1]
        return domains[0] if domains else ""
    mod = engines.MODULES.get(name)
    if hasattr(mod, "fallback_domain"):
        return mod.fallback_domain(region)
    url = mod.site(region) if hasattr(mod, "site") else getattr(mod, "HOME", "")
    return (urlsplit(url).hostname or "").removeprefix("www.") if url else ""


class _Bounded:
    """the runtime with some of its config's time limits lowered for one
    call's work; the rest (sessions, cache, breakers) is the runtime's own.
    flight_owner and runtime.close see the runtime it wraps."""

    def __init__(self, rt, config):
        self._rt = rt
        self.config = config

    def __getattr__(self, name):
        return getattr(self._rt, name)


def with_limits(rt, **limits):
    """`rt` with the config values in `limits` (FETCH_MANY_DEADLINE_S,
    SEARCH_ENGINE_DEADLINE_S, ...) in place of its own."""
    return _Bounded(getattr(rt, "_rt", rt), SimpleNamespace(**{**vars(rt.config), **limits}))


async def search_many(rt, queries, concurrency=SEARCH_MANY_CONCURRENCY, deadline=None):
    """queries: server.Query objects. run `concurrency` at a time; engines
    within one query run in parallel anyway. the whole call ends within
    `deadline` seconds (SEARCH_MANY_WAVES x SEARCH_ENGINE_DEADLINE_S when
    None): a search started late gets what is left for its engines, and one
    with less than SEARCH_START_MIN_S left is not started and says so."""
    config = rt.config
    engine_s = float(config.SEARCH_ENGINE_DEADLINE_S)
    limit = float(deadline) if deadline is not None else SEARCH_MANY_WAVES * engine_s
    loop = asyncio.get_running_loop()
    end = loop.time() + limit
    sem = asyncio.Semaphore(concurrency)

    def failed(q, summary):
        return SearchReply(query=q.query, lang=q.lang or "", region=q.region or "", results=[], engines=[],
                           summary=summary)

    async def one(q):
        # the wait for a turn counts too: eight queries three at a time took
        # three waves of SEARCH_ENGINE_DEADLINE_S, unbounded (review 2026-11-25)
        try:
            await asyncio.wait_for(sem.acquire(), max(0.0, end - loop.time() - SEARCH_START_MIN_S))
        except TimeoutError:
            return failed(q, f"not started within {limit:.0f}s: this call's {len(queries)} searches run {concurrency} "
                             f"at a time and the others took the time; ask it again on its own or with fewer queries")
        try:
            left = end - loop.time()
            run_rt = rt if left >= max(engine_s, float(config.ONION_SEARCH_DEADLINE_S)) else with_limits(
                rt, SEARCH_ENGINE_DEADLINE_S=min(engine_s, left),
                ONION_SEARCH_DEADLINE_S=min(float(config.ONION_SEARCH_DEADLINE_S), left))
            return await search(run_rt, q.query, q.lang, q.region, q.engines, q.max_results, q.params,
                                q.sites, q.exclude_sites, q.filetype, q.time)
        except Exception as e:  # one query's failure must not lose the others' answers; logged with its traceback
            log.exception("search_many: %r", q.query)
            return failed(q, f"internal error, a weltsuche bug (the traceback is in weltsuche.log): {net.describe(e)}")
        finally:
            sem.release()

    return await asyncio.gather(*(one(q) for q in queries))
