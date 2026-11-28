"""the engine registry and the wrapper that runs one engine safely.

an engine module exports:

    NAME        str
    HOME        str, the referer a person would arrive from
    WEIGHT      float, optional, how much a hit counts in the merge (default 1.0)
    BREAKER     str, optional, the engine it rests and is spaced with (default NAME)
    breaker_for function(region) -> str, optional, the breaker of a search in
                that region in place of BREAKER (amazon: one per store)
    LOOSE_MATCHES bool, optional: it answers a query it has nothing for with
                its nearest matches (idealo), noted as weak matches, not a decoy
    HIDDEN_MATCHES bool, optional: a json api that matches a query through
                synonyms or fields its hits do not show (pubchem, uniprot);
                its hits are not judged for decoys, which results pages serve
    PARAMS      dict, optional, the filters it takes: name -> choices or kind
                (common.check_params); then search() takes them as `params`
    UNAPPLIED   dict, optional, name -> the choices of PARAMS it takes but
                cannot apply (yahoo: time "year"): not sent, named in the status
    SAFE        dict, optional, its values for the safe-search levels; then
                search() gets config.SAFE_SEARCH as params["safe"]
    ONION       bool, optional: an onion engine, asked through tor (onion.py).
                its query passes the csam filter first, its hits the abuse
                list and the filter; nothing of it is cached
    async def search(http, query, lang, region, n[, params]) -> list[dict]

each raw hit is {"title", "url", "snippet"}; `run` turns them into
models.Hit. what the modules share (errors, `settle`, `api_json`) is in
common.py.

besides the modules, config.SITE_ENGINES names site engines: one site, or a
group of sites, searched through a web engine's index with `site:`
restrictions, for sites whose own search is closed to plain clients (gitee
answers anonymous api searches with nothing, some forums answer guests with 403).
a group costs one request: `site:a OR site:b query`. the carrying engine's
breaker, spacing and filters (PARAMS) apply, and `site:` queries are spaced
wider still (config.SITE_GAP_S).

a web engine module may also export

    def browser_url(query, lang, region, params) -> str

the results page a browser would open for the query. when the engine's own
client is blocked (under every profile, or resting after such a block),
`run` renders that page in the real browser (browser.py) and reads it with
the module's `parse`, before the `site:` fallback of the shop engines.
"""

import asyncio
import functools
import inspect
import logging
import re
import time
from types import SimpleNamespace
from urllib.parse import parse_qs, urljoin, urlsplit, urlunsplit

from curl_cffi.requests.exceptions import RequestException, TooManyRedirects
from pydantic import ValidationError

from .. import browser, net, onion, tor
from ..models import EngineStatus, Hit
from ..text import excerpt, visible_text
from . import (ahmia, airbnb, amazon, arxiv, baidu, bing, brave, codeberg, crates, crossref, csdn, darksearch, daum,
               duckduckgo, ebay, geizhals, github, github_code, gitlab, google, grepapp, hackernews, habr, idealo,
               juejin, kleinanzeigen,
               marginalia, naver, naver_blog, notevil, npm, openalex, pubmed, qiita, semanticscholar, seznam, so360,
               stackexchange, startpage, v2ex, velog, wikipedia, yahoo, yandex, zenn)
from . import bailii, chembl, clinicaltrials, courtlistener, ema, eurlex, europepmc, ncbi_gene, openfda, pubchem
from . import rechtsinformationen, uniprot
from . import bilibili, bing_images, bing_news, google_news, openlibrary, youtube
from .common import NeedsLogin, ParseError, QueryError, check_params, clean_hits, looks_relevant

log = logging.getLogger("weltsuche.engines")

# every engine module by its NAME
MODULES = {m.NAME: m for m in (
    duckduckgo, bing, brave, startpage, google, yahoo, marginalia, baidu, so360, yandex, naver, naver_blog, daum,
    seznam, wikipedia,
    github, github_code, grepapp, codeberg, gitlab, npm, crates,
    hackernews, stackexchange, qiita, zenn, juejin, csdn, v2ex, habr, velog,
    pubmed, arxiv, openalex, crossref, semanticscholar,
    europepmc, clinicaltrials, openfda, ema, uniprot, ncbi_gene, chembl, pubchem,
    courtlistener, eurlex, bailii, rechtsinformationen,
    google_news, bing_news, youtube, bilibili, bing_images, openlibrary,
    amazon, ebay, kleinanzeigen, geizhals, idealo, airbnb,
    ahmia, darksearch, notevil,
)}


def is_onion(name):
    """whether `name` is an onion engine (ONION), asked through tor."""
    return getattr(MODULES.get(name), "ONION", False)


def names(config):
    """every engine name: the modules, and the site engines `config` names."""
    return [*MODULES, *config.SITE_ENGINES]


class SiteIgnored(QueryError):
    """a carrier answered a `site:` query with hits that are all off the
    sites: it ignored the operator. that is no "nothing found", so the other
    carriers may take the query."""


# a site's own "you are leaving this site" page, (host, path) -> the
# parameter that holds the target. such a page is on the site's host but
# shows another site: gitee.com/link?target=https%3A%2F%2Fnodejs.org... made
# 10 of the hits cached for gitee's site engine (2026-10-30). the engines'
# own wrappers (duckduckgo's uddg, bing's u, yandex's url, baidu's mu) are
# decoded by their parsers
_LINK_WRAPPERS = {("gitee.com", "/link"): "target"}

# an empty answer is not cached and says why: duckduckgo serves its
# no-results page to a client it distrusts for queries that do have results
# (review 2026-10-30)
EMPTY_NOTE = ("no results, not cached: an empty answer may be a passing refusal, not proof that nothing exists; "
              "retry later or ask another engine")

# a site: restriction in a query (search.py's sites), spaced as a site
# engine's query is; a -site: exclusion is not one
_SITE_OPERATOR = re.compile(r"(?:^|[\s(])site:\S")


def site_engine(value):
    """(carrier, [domains]) of a SITE_ENGINES value, (carrier, domain) or
    (carrier, [domains])."""
    carrier, domains = value
    return carrier, [domains] if isinstance(domains, str) else list(domains)


def _on_site(url, domains):
    host = (urlsplit(url).hostname or "").lower()
    return any(host == d or host.endswith("." + d) for d in domains)


def _target(url):
    """the address behind a site's link wrapper, else `url` itself."""
    parts = urlsplit(url)
    host = (parts.hostname or "").lower().removeprefix("www.")
    param = _LINK_WRAPPERS.get((host, parts.path.rstrip("/")))
    return parse_qs(parts.query).get(param, [url])[0] if param else url


def _site_operators(domains):
    # no brackets around the group: duckduckgo answered nothing with them
    # next to a -site: (2026-10-30); startpage, duckduckgo and brave each
    # took eight sites joined by OR (2026-10-12)
    return " OR ".join(f"site:{d}" for d in domains)


async def _site_search(carrier, domains, http, query, lang, region, n, params=None):
    """`query` on the sites through the carrier's index, all of them in one
    request; hits off the sites dropped, a link wrapper judged by its target.
    SiteIgnored when hits came back and none was on the sites."""
    kw = {"params": params} if params else {}
    hits = await carrier.search(http, f"{_site_operators(domains)} {query}", lang, region, n, **kw)
    on_hosts = [h for h in hits if _on_site(h.get("url") or "", domains)]
    if hits and not on_hosts:
        raise SiteIgnored(f"{len(hits)} results, none on the sites: the engine ignored site:")
    unwrapped = [{**h, "url": _target(h["url"])} for h in on_hosts]
    return [h for h in unwrapped if _on_site(h["url"], domains)]


async def _take_turn(breakers, bucket, gap, end, what):
    """wait for the next slot of a spacing bucket of weltsuche's own, `gap`
    seconds after the one before it, claimed across processes in state.json.
    the engine's own request slot (ENGINE_GAP_S and the jitter) still
    follows. the bucket is no engine, so no breaker opens on it. a slot past
    `end` (time.monotonic) is not claimed: net.Resting, with `what` (the
    queue and its setting) in its words."""
    # what is left of the run, not a whole SEARCH_ENGINE_DEADLINE_S from now:
    # nine site: runs of three parallel searches queued up to 120 s ahead,
    # answered as timed out and still sent later, and a fallback carrier
    # claimed slots past the search's answer (reviews 2026-11-25)
    limit = end - time.monotonic()
    wait = await breakers.reserve(bucket, gap, limit) if limit > 0 else None
    if wait is None:
        raise net.Resting(f"not sent: {what} go out {gap:.0f}s apart, and the queue has no turn within the "
                          f"{max(0.0, limit):.0f}s left of SEARCH_ENGINE_DEADLINE_S; the other engines carry the "
                          f"query, or call again later with fewer searches")
    await asyncio.sleep(wait)


async def _spaced(breakers, config, breaker, site_query, end, engine=None):
    """the turns a request of `breaker` waits for besides its own slot, up
    to `end` (time.monotonic): the site: bucket for a site: query, the
    ENGINE_GAPS bucket of the breaker, or of `engine` when its breaker has
    no gap of its own."""
    # site: queries are spaced wider on a carrier: a burst of eight at
    # ENGINE_GAP_S drew startpage's captcha and duckduckgo's anomaly page
    # (2026-09-29)
    if site_query:
        await _take_turn(breakers, f"{breaker} site:", config.SITE_GAP_S, end,
                         f"the site: queries of {breaker} (SITE_GAP_S)")
    # brave answered 429 after four to eight searches 5 s apart
    # (2026-10-12), and after two or three 45-90 s apart (2026-11-24).
    # by the engine's name too: amazon's breaker is one per store
    # (amazon:amazon.de), and ENGINE_GAPS["amazon"] spaced none of them (review 2026-11-27)
    gap = config.ENGINE_GAPS.get(breaker) or config.ENGINE_GAPS.get(engine)
    if gap:
        await _take_turn(breakers, f"{breaker} searches", gap, end, f"the searches of {breaker} (ENGINE_GAPS)")


# carriers for the fallback of an engine whose own site refuses this client:
# the same query, `site:` the engine's domain, through web engines that index
# it. tried in this order, the first one with hits wins
FALLBACK_CARRIERS = ("duckduckgo", "bing", "brave", "startpage", "yahoo")


def _bare(raw):
    """the hits with their urls cut to scheme, host and path, each url once:
    a product page is its path, and an index keeps whatever tracking query
    it saw (one ebay item came three times, with _skw, itmmeta and hash
    queries, 2026-11-24)."""
    out, seen = [], set()
    for h in raw:
        p = urlsplit((h.get("url") or "").strip())
        url = urlunsplit((p.scheme, p.netloc, p.path, "", ""))
        if url not in seen:
            seen.add(url)
            out.append({**h, "url": url})
    return out


async def _fallback(mod, http, breakers, config, query, lang, region, n, end=None):
    """(hits, how, tried) through FALLBACK_CARRIERS for an engine module with
    `fallback_domain(region)`, keeping only urls with one of its
    FALLBACK_KEEP path parts (amazon: /dp/), those without their query
    (_bare); carriers in its FALLBACK_SKIP are left out (a site engine's own
    carrier, which just failed). `fallback_domain` may give a list of domains
    (a site engine's group); FALLBACK_PARAMS are filters every carrier must
    apply (a site engine's time). (None, "", tried) when no carrier had any.
    no carrier is asked past `end` (time.monotonic; the run's deadline, by
    default SEARCH_ENGINE_DEADLINE_S from now)."""
    domain_of = getattr(mod, "fallback_domain", None)
    if mod is None or domain_of is None:
        return None, "", []
    if end is None:
        end = time.monotonic() + float(config.SEARCH_ENGINE_DEADLINE_S)
    domains = domain_of(region)
    domains = [domains] if isinstance(domains, str) else list(domains)
    where = domains[0] if len(domains) == 1 else f"its {len(domains)} sites"
    keep = getattr(mod, "FALLBACK_KEEP", ())
    skip = getattr(mod, "FALLBACK_SKIP", ())
    wanted = dict(getattr(mod, "FALLBACK_PARAMS", None) or {})
    tried = []
    for carrier in FALLBACK_CARRIERS:
        if carrier not in MODULES or carrier in skip:
            continue
        if time.monotonic() >= end:
            tried.append(f"{carrier} and after: not asked, nothing was left of SEARCH_ENGINE_DEADLINE_S")
            break
        is_open, reason, left = await breakers.status(carrier)
        if is_open:
            tried.append(f"{carrier} resting {left}s")
            continue
        carrier_mod = MODULES[carrier]
        # a site engine's filters (time=week) go to each carrier, and one that
        # cannot apply them is passed over: they were dropped in silence, and
        # an unfiltered answer read as filtered (review 2026-11-24)
        try:
            filters, unfit = check_params(carrier, getattr(carrier_mod, "PARAMS", None) or {}, wanted)
        except QueryError:
            filters, unfit = {}, list(wanted)
        unfit = [f"{k}={wanted[k]}" for k in unfit]
        unfit += [f"{k}={v}" for k, v in filters.items() if v in getattr(carrier_mod, "UNAPPLIED", {}).get(k, ())]
        if unfit:
            tried.append(f"{carrier}: cannot apply {', '.join(unfit)}")
            continue
        params = {**filters, **({"safe": config.SAFE_SEARCH} if hasattr(carrier_mod, "SAFE") else {})} or None
        try:
            # a fallback is a burst of site: queries too, and brave's gap holds
            # for them: they went out at ENGINE_GAP_S (review 2026-11-24)
            await _spaced(breakers, config, carrier, True, end)
            raw = await _site_search(carrier_mod, domains, http, query, lang, region, max(n * 2, 10), params)
        except net.Blocked as e:
            await breakers.open(carrier, config.BREAKER_BLOCK_S, f"blocked: {e}")
            tried.append(f"{carrier}: blocked")
            continue
        except SiteIgnored:
            tried.append(f"{carrier}: ignored site:")
            continue
        except Exception as e:  # noqa: BLE001 - a fallback carrier's failure only ends its own try
            tried.append(f"{carrier}: {net.describe(e)}")
            continue
        if keep:
            raw = _bare([h for h in raw if any(k in (h.get("url") or "") for k in keep)])
        if raw:
            return clean_hits(raw, n), f"{carrier} with {_site_operators(domains)}", tried
        tried.append(f"{carrier}: no {where} hits" if len(domains) == 1 else f"{carrier}: no hits on {where}")
    return None, "", tried


# the browser fallback (_browser_search) has to end inside
# SEARCH_ENGINE_DEADLINE_S, which search.py enforces from the start of `run`.
# a render is begun only with BROWSER_MIN_S left, BROWSER_START_S more when
# the browser still has to start (2 s with the gpu probe kept on disk, 14 s
# without it, measured 2026-11-24); it leaves BROWSER_MARGIN_S for the reply,
# SITE_FALLBACK_S more when a site: fallback is still to run after it, and
# takes at most BROWSER_MAX_S
BROWSER_MIN_S = 12
BROWSER_START_S = 6
BROWSER_MARGIN_S = 3
SITE_FALLBACK_S = 15
BROWSER_MAX_S = 45

# what a breaker that rests for a block was opened with; a rate limit, a
# server error, a redirect loop or a network fault is a pause instead, and
# more requests only lengthen a pause
_PAUSES = ("http 429", "http 202", "http 5", "redirect loop")
_BLOCKS = ("blocked", "challenge", "captcha", "anubis", "http 403", "refused", "wall")


def block_rest(reason):
    """whether a breaker's reason is a block (a challenge, a captcha, a 403
    under every profile): only then is the real browser tried. reasons start
    with "blocked: " since 2026-11-24; older ones are read by their words."""
    r = (reason or "").lower().strip()
    while r.startswith("resting "):
        # "resting 3500s: blocked: ..." as net.Resting words it
        r = r.split(": ", 1)[1] if ": " in r else ""
    if r.startswith("blocked"):
        return True
    if r.startswith(_PAUSES):
        return False
    return any(m in r for m in _BLOCKS)


def clip(text, n):
    """`text` cut to at most about `n` characters at the end of a clause (a
    "; ", ", ", ": " or " ("), not inside a word: the shop fallback's note
    ended "...runs aws's own script; fetch )" (2026-11-24)."""
    if len(text) <= n:
        return text
    cut = max(text.rfind(sep, 0, n) for sep in ("; ", ", ", ": ", " ("))
    return (text[:cut] if cut > n // 3 else text[:n].rsplit(" ", 1)[0]) + " …"


# what makes a query more than words: an operator (site:, "...", -word, OR)
_OPERATORS = re.compile(r"\b[a-z_]+:\S|[\"()|]|(?:^|\s)[-+]\S|\b(?:OR|AND|NOT)\b")


def _rejected(query, e):
    """the note of an engine that refused a query. a 4xx to a plain query
    is the engine's interface that changed, not the query: habr's api
    answered every query with http 400 "Bad Request Url", and the model was
    told to rephrase (2026-11-24). one with operators may be rephrased."""
    if isinstance(e, net.Rejected) and not _OPERATORS.search(query):
        return (f"the engine refused a plain query ({e}): its interface has likely changed (drift, a weltsuche fix), "
                f"not the query; the other engines carry it")
    return f"the engine rejected the query, rephrase or use another engine: {e}"


def browser_parser(mod, page_url):
    """the module's parse as a function of the html alone, or None when it
    needs an argument the browser path cannot know. `base` (amazon's and
    ebay's store, which their links are built on) is the rendered page's
    origin; any other argument keeps its default (airbnb's `stay`, naver's
    `target`)."""
    parse = getattr(mod, "parse", None)
    if parse is None:
        return None
    try:
        params = list(inspect.signature(parse).parameters.values())[1:]
    except (TypeError, ValueError):
        return parse  # a builtin or a wrapped callable: called with the html alone
    kwargs = {}
    for p in params:
        if p.kind in (p.VAR_POSITIONAL, p.VAR_KEYWORD):
            continue
        if p.name == "base":
            kwargs["base"] = browser.origin_of(page_url)
        elif p.default is p.empty:
            return None
    return functools.partial(parse, **kwargs) if kwargs else parse


async def _browser_search(*args, **kwargs):
    """_browser_try, whose own failure (a weltsuche bug) is this try's note:
    run() calls it from its error handlers, past its own catch-all, and one
    engine's fallback must not take the search down."""
    try:
        return await _browser_try(*args, **kwargs)
    except Exception as e:  # noqa: BLE001 - logged with its traceback, named in the note
        log.warning("engines: the browser fallback failed", exc_info=True)
        return None, f"browser: internal error, a weltsuche bug (the traceback is in weltsuche.log): {net.describe(e)}"


async def _browser_try(mod, http, breakers, config, query, lang, region, n, params, bucket, budget,
                       keep=None, judge_query=None):
    """(hits, why) for `query` read off the engine's results page rendered by
    the real browser. hits is None when it gave none, `why` saying so; ""
    when the module has no browser_url. `bucket` spaces and rests these
    renders apart from the engine's own client; `keep` filters hit urls (a
    site engine's domain); `judge_query` is what the decoy check looks for."""
    make_url = getattr(mod, "browser_url", None) if mod is not None else None
    if make_url is None:
        return None, ""
    need = BROWSER_MIN_S + (0 if browser.running() else BROWSER_START_S)
    if budget < need:
        return None, f"browser: not tried, {max(0, budget):.0f}s were left of SEARCH_ENGINE_DEADLINE_S and a render needs about {need}s"
    is_open, reason, left = await breakers.status(bucket)
    if is_open:
        return None, f"browser: resting {left}s ({reason})"
    try:
        url = make_url(query, lang, region, params)
    except QueryError as e:
        return None, f"browser: {e}"
    rt = SimpleNamespace(config=config, http=http, breakers=breakers)
    queued = time.monotonic()
    try:
        async with http._slot(bucket, getattr(mod, "GAP_S", None)):
            left_s = budget - (time.monotonic() - queued)
            if left_s < BROWSER_MIN_S:
                return None, f"browser: not tried, its turn came with {left_s:.0f}s left"
            wait_s = min(float(config.BROWSER_CHALLENGE_S), max(5.0, left_s / 3))
            rendered = await browser.render(rt, url, lang, budget_s=left_s, wait_s=wait_s)
    except net.Resting as e:
        return None, f"browser: {e}"
    except net.UnsafeUrl as e:
        return None, f"browser: refused: {e}"
    except net.DNSError as e:
        # vet_url's lookup failure, an internal error before (review 2026-11-25)
        return None, f"browser: {net.describe(e)}"
    except browser.BrowserError as e:
        return None, f"browser: {e}"
    if rendered.wall:
        # the browser's turn rests too, shorter than a block: its identity
        # is not the curl client's, and a captcha for this ip may pass
        await breakers.open(bucket, config.BREAKER_RATE_LIMIT_S, f"blocked: the browser met {rendered.wall}")
        return None, f"browser: still a wall in the browser ({rendered.wall}), its turn rests {config.BREAKER_RATE_LIMIT_S}s"
    if rendered.status >= 400:
        return None, f"browser: http {rendered.status} from {rendered.final_url[:100]}"
    parse = browser_parser(mod, rendered.final_url)
    if parse is None:
        return None, f"browser: {mod.NAME}'s parser needs more than the page"
    hits, problems = await asyncio.to_thread(browser_hits, parse, rendered, n, keep)
    if hits is None:
        return None, f"browser: the rendered page gave no usable results ({'; '.join(problems)})"
    if not looks_relevant(judge_query or query, hits):
        return None, f"browser: decoy, {len(hits)} results of which none mentions the query"
    log.info("engine %s: %d hits through the browser for %r", mod.NAME, len(hits), query)
    return hits, ""


# ad clicks a results page rendered in a browser carries among its hits:
# yandex's desktop page lists its ads as li.serp-item cards linking to
# yabs.yandex.ru/count/ (2026-11-24), which its parser, written for the touch
# page, takes for results; google's and bing's go through /aclk?, yahoo's
# through /cbclk/, duckduckgo's through y.js
_AD_LINKS = ("://yabs.yandex.", "://an.yandex.", "/aclk?", "/cbclk/", "duckduckgo.com/y.js")


def browser_hits(parse, rendered, n, keep=None):
    """(hits, problems) out of a rendered results page: the dom first, then
    the html as served, which the parsers were written against (brave's
    script rewrites its result links in the dom to /go/v1#token, which no
    parser reads, 2026-11-24). hits is None when neither gave any; an empty
    list is a page that says "no results". relative links (brave's /go/v1/
    redirects) are made absolute against the page: such a redirect still
    opens the hit, and fetch follows it. ad clicks (_AD_LINKS) are dropped."""
    problems, empty = [], False
    for label, html in (("rendered", rendered.html), ("as served", getattr(rendered, "source", ""))):
        if not html:
            continue
        try:
            raw = parse(html)
        except Exception as e:  # noqa: BLE001 - drift on one version of the page; the other may parse
            problems.append(f"{label}: {net.describe(e)}")
            continue
        raw = [{**h, "url": urljoin(rendered.final_url, (h.get("url") or "").strip())} for h in raw]
        ads = [h for h in raw if any(a in h["url"] for a in _AD_LINKS)]
        if ads:
            log.info("engines: %d ad clicks left out of a browser-rendered page", len(ads))
            raw = [h for h in raw if h not in ads]
        if keep is not None:
            found = len(raw)
            raw = [h for h in raw if keep(h["url"])]
            if found and not raw:
                # the carrier's page ignored site:, as SiteIgnored says for
                # its client; read as "no results" it kept the other carriers
                # from the query (review 2026-11-24)
                problems.append(f"{label}: {found} results, none on the sites: the engine ignored site:")
                continue
        try:
            hits = clean_hits(raw, n)
        except ParseError as e:
            problems.append(f"{label}: {e}")
            continue
        if hits:
            return hits, problems
        empty = True
    return ([], problems) if empty else (None, problems or ["no page to read"])


def breaker_of(mod, name, region):
    """the breaker an engine rests under for a search in `region`: its own
    breaker_for(region) (one per amazon store), its BREAKER, or its name."""
    pick = getattr(mod, "breaker_for", None)
    return pick(region) if pick is not None else getattr(mod, "BREAKER", name)


def browser_bucket(mod, name, region):
    """the bucket an engine's results pages in the real browser are spaced
    and rest under, apart from its own client."""
    return f"browser:{breaker_of(mod, name, region)}"


def _engine_params(name, mod, params):
    """(the filters of `params` the engine module is sent, a note on the
    others): those its PARAMS do not take, and the values it takes but
    cannot apply (UNAPPLIED, yahoo's time=year), are named, not sent.
    QueryError for a value check_params refuses."""
    used, unused = check_params(name, getattr(mod, "PARAMS", None) or {}, params)
    # a value the engine takes but cannot apply was dropped in silence before (review 2026-11-24)
    unapplied = [f"{k}={v}" for k, v in used.items() if v in getattr(mod, "UNAPPLIED", {}).get(k, ())]
    used = {k: v for k, v in used.items() if f"{k}={v}" not in unapplied}
    note = "; ".join(x for x in (f"not used by this engine: {', '.join(unused)}" if unused else "",
                                 f"not applied by this engine, which has no such filter: {', '.join(unapplied)}"
                                 if unapplied else "") if x)
    return used, note


async def _cached(cache, key, ttl):
    raw = await cache.get(key, ttl)
    if raw is None:
        return None
    try:
        return [Hit.model_validate(h) for h in raw]
    except (ValidationError, TypeError) as e:
        log.warning("engines: cached hits for %s do not fit the model (%s); asking again", key[:80], e)
        return None


async def run(name, http, breakers, cache, config, query, lang, region, n, params=None):
    """run one engine with breaker, spacing, cache and classification.
    returns (hits, EngineStatus); the status is what the model is shown.
    its requests rotate browser profiles on a wall too (net.ROTATE_ON_WALL):
    an engine reads its answers itself (check=False), and net.Http rotated
    only for check=True callers, so one walled fingerprint rested the engine."""
    token = net.ROTATE_ON_WALL.set(True)
    try:
        return await _run(name, http, breakers, cache, config, query, lang, region, n, params)
    finally:
        net.ROTATE_ON_WALL.reset(token)


async def _run(name, http, breakers, cache, config, query, lang, region, n, params=None):
    # when search.py stops waiting for this run: no queue turn is claimed and
    # no fallback carrier asked past it
    end = time.monotonic() + float(config.ONION_SEARCH_DEADLINE_S if is_onion(name)
                                   else config.SEARCH_ENGINE_DEADLINE_S)
    mods = MODULES
    site = config.SITE_ENGINES.get(name)
    if site:
        carrier, domains = site_engine(site)
        if carrier not in mods:
            return [], EngineStatus(engine=name, ok=False, count=0, note=f"SITE_ENGINES names an unknown carrier {carrier!r}")
        ask = functools.partial(_site_search, mods[carrier], domains)
        # a site engine rests and is spaced as its carrier: a block it runs
        # into is the carrier's block
        where = f"site:{domains[0]}" if len(domains) == 1 else f"{len(domains)} sites"
        breaker, via = carrier, f" (via {carrier}, {where})"
        # in the browser too: the carrier's results page, site: the domains
        browser_mod, browser_query = mods[carrier], f"{_site_operators(domains)} {query}"
        # a leave page is judged by its target here as in _site_search: the
        # browser path kept gitee.com/link?target=<another site> (review 2026-11-24)
        def browser_keep(url):
            return _on_site(_target(url), domains)
        # and when the carrier rests or fails, the same site: query through
        # the other web engines: reddit's carrier duckduckgo rested after an
        # anomaly page, and the forums set came back empty while three other
        # engines answered (2026-11-24)
        fallback_mod = SimpleNamespace(fallback_domain=lambda region: domains, FALLBACK_SKIP=(carrier,))
        # its filters are the carrier's (time), which applies them
        param_mod = mods[carrier]
    elif name in mods:
        # an engine that shares a site with another (naver_blog) rests with it
        ask, breaker, via = mods[name].search, breaker_of(mods[name], name, region), ""
        browser_mod, browser_query, browser_keep = mods[name], query, None
        fallback_mod = param_mod = mods[name]
    else:
        return [], EngineStatus(engine=name, ok=False, count=0, note=f"unknown engine; known: {', '.join(names(config))}")

    try:
        # a filter this engine does not take is named in its status, not silently dropped
        used, unused_note = _engine_params(name, param_mod, params)
    except QueryError as e:
        return [], EngineStatus(engine=name, ok=False, count=0, note=f"the engine rejected the query, rephrase or use another engine: {e}")
    if site:
        fallback_mod.FALLBACK_PARAMS = dict(used)
    # the safe-search level is weltsuche's setting, no caller's filter, so it
    # goes in past check_params, on the browser path too
    if hasattr(param_mod, "SAFE"):
        used["safe"] = config.SAFE_SEARCH
    if used:
        ask = functools.partial(ask, params=used)
    through_tor = is_onion(name)
    if through_tor and onion.query_refused(query):
        return [], EngineStatus(engine=name, ok=False, count=0, note=onion.query_refused(query))
    key = f"{name}|{lang}|{region}|{n}|{query}|{sorted(used.items())}"
    # an onion engine's query and hits are kept nowhere
    cached = None if through_tor else await _cached(cache, key, config.CACHE_TTL_S)
    if cached is not None:
        return cached, EngineStatus(engine=name, ok=True, count=len(cached), cached=True, note=unused_note)

    def failed(note):
        return [], EngineStatus(engine=name, ok=False, count=0, note=note + via)

    async def rescued(note, blocked=False):
        """the engine did not answer. when its client is blocked: its results
        page in the real browser (browser_url); then its site through web
        engines, when it has a fallback; otherwise the failure as it is,
        with what each of these said."""
        steps = []
        if blocked:
            reserve = BROWSER_MARGIN_S + (SITE_FALLBACK_S if getattr(fallback_mod, "fallback_domain", None) else 0)
            budget = min(BROWSER_MAX_S, end - time.monotonic() - reserve)
            hits, why = await _browser_search(browser_mod, http, breakers, config, browser_query, lang, region, n,
                                              used or None, f"browser:{breaker}", budget, browser_keep, query)
            if hits is not None:
                if hits:
                    await cache.put(key, [h.model_dump() for h in hits])
                extra = "; ".join(x for x in (EMPTY_NOTE if not hits else "", unused_note) if x)
                return hits, EngineStatus(engine=name, ok=True, count=len(hits),
                                          note=f"own client blocked; read through a real browser ({clip(note, 140)})"
                                               + via + (f"; {extra}" if extra else ""))
            if why:
                steps.append(why)
        try:
            hits, how, tried = await _fallback(fallback_mod, http, breakers, config, query, lang, region, n, end)
        except Exception as e:  # noqa: BLE001 - run() calls this from its error handlers; one engine's fallback must not take the search down
            log.warning("engines: the site: fallback of %s failed", name, exc_info=True)
            hits, how, tried = None, "", [f"internal error, a weltsuche bug (the traceback is in weltsuche.log): {net.describe(e)}"]
        if hits:
            what = (f"its carrier {site[0]} did not answer ({clip(note, 160)}); these are {how} results"
                    if site else f"own search unavailable ({clip(note, 160)}); these are {how} results: titles and "
                                 f"snippets only, no live prices or filters; fetch a hit for its page")
            return hits, EngineStatus(engine=name, ok=True, count=len(hits),
                                      note=what + "".join(f"; {s}" for s in [*tried, *steps]))
        if tried:
            steps.append(f"fallback: {', '.join(tried)}")
        return failed(note + "".join(f"; {s}" for s in steps))

    is_open, reason, left = await breakers.status(breaker)
    if is_open:
        return await rescued(f"resting {left}s: {reason}", blocked=block_rest(reason))

    started = time.monotonic()
    try:
        await _spaced(breakers, config, breaker, bool(site) or bool(_SITE_OPERATOR.search(query)), end, name)
        hits = clean_hits(await ask(http, query, lang, region, n), n)
    except net.Resting as e:
        # a sibling request of this search ran into a block meanwhile
        return await rescued(str(e), blocked=block_rest(str(e)))
    except net.RateLimited as e:
        # the server's own number, a Retry-After of 0 included, up to the
        # longest rest weltsuche takes for a block
        seconds = min(e.retry_after if e.retry_after is not None else config.BREAKER_RATE_LIMIT_S, config.BREAKER_BLOCK_S)
        await breakers.open(breaker, seconds, str(e))
        what = "server error" if isinstance(e, net.Unavailable) else "rate limited"
        # every failure below goes through rescued(): a site engine's other
        # carriers and a shop's site: fallback answer for a pause too
        return await rescued(f"{what}, resting {seconds}s, retry after that: {e}")
    except net.Blocked as e:
        await breakers.open(breaker, config.BREAKER_BLOCK_S, f"blocked: {e}")
        return await rescued(f"blocked under every browser profile, resting {config.BREAKER_BLOCK_S}s: {e}", blocked=True)
    except TooManyRedirects as e:
        # an engine that sends a client round in circles is not answering it;
        # asking again at once only repeats the circle (startpage did, after
        # its toll, until the cookie fix in net.Http._apply_cookies)
        await breakers.open(breaker, config.BREAKER_RATE_LIMIT_S, "redirect loop")
        return await rescued(f"redirect loop, resting {config.BREAKER_RATE_LIMIT_S}s: {net.describe(e)}")
    except SiteIgnored as e:
        # the carrier ignored site:, which says nothing about this client:
        # the other carriers take the query (search-site-ignored, 2026-11-24)
        log.info("engine %s: %s", name, e)
        return await rescued(str(e))
    except (QueryError, net.Rejected) as e:
        note = _rejected(query, e)
        (log.warning if note.startswith("the engine refused a plain query") else log.info)(
            "engine %s rejected %r: %s", name, query, e)
        return failed(note)
    except NeedsLogin as e:
        return failed(str(e))
    except tor.Refusal as e:
        # tor downloading, starting or broken, the engine's own address
        # flagged, no usable abuse list: said as it is, no rest
        return failed(str(e))
    except ParseError as e:
        log.warning("engine %s: %s", name, e)
        hits, status = await rescued(f"parser found nothing usable on a full page, markup may have changed: {e}")
        page = getattr(e, "page", "")  # common.settle keeps the page it could not parse
        # never an onion engine's: its page passed neither the abuse list nor
        # the csam filter, which every onion hit passes (review 2026-11-27)
        if page and not status.ok and not through_tor:
            status = status.model_copy(update={"raw": excerpt(await asyncio.to_thread(visible_text, page))})
        return hits, status
    except RequestException as e:
        # a timeout, a dns failure, a reset: the engine's network or this
        # one's. a short rest keeps a dead engine from adding TIMEOUT_S to
        # every search and is over before a passing fault matters
        await breakers.open(breaker, config.BREAKER_NETWORK_S, net.describe(e))
        return await rescued(f"network error, resting {config.BREAKER_NETWORK_S}s, retry after that: {net.describe(e)}")
    except Exception as e:  # noqa: BLE001 - one engine failing must not take the search down
        log.warning("engine %s failed for %r", name, query, exc_info=True)
        return await rescued(f"internal error, a weltsuche bug (the traceback is in weltsuche.log): {net.describe(e)}")

    # an onion engine's query is not written to weltsuche.log
    log.info("engine %s: %d hits in %.1fs for %r [%s/%s]", name, len(hits), time.monotonic() - started,
             "(an onion search)" if through_tor else query, lang, region)
    if through_tor:
        try:
            hits, screened = await onion.of(http).screen(hits, onion_engine=True)
        except tor.Refusal as e:
            return failed(str(e))
        notes = "; ".join(x for x in (onion.of(http).tor.take_notice(), screened, unused_note) if x)
        if not hits:
            return hits, EngineStatus(engine=name, ok=True, count=0, note="; ".join(x for x in (EMPTY_NOTE, notes) if x))
        return hits, EngineStatus(engine=name, ok=True, count=len(hits), note=notes)
    # a json api that matches through synonyms or fields its hits do not
    # show serves no decoys: pubchem answered "paracetamol" with the record
    # titled Acetaminophen, uniprot "achondroplasia" with FGFR3, and both
    # were dropped as decoys (review 2026-11-27)
    if not getattr(param_mod, "HIDDEN_MATCHES", False) and not looks_relevant(query, hits):
        if getattr(param_mod, "LOOSE_MATCHES", False):
            # a shop that answers any query with its nearest products (idealo
            # gave ZzzQuil gummies for "qxzqwvlkjh zzyq", 2026-11-25) found
            # nothing, as an empty answer does: ok and not cached. as a failure
            # it was listed as "no answer" with the site: hint a wall gets (review 2026-11-27)
            note = (f"weak matches: {len(hits)} results, none mentions the query; the engine answered with its "
                    f"nearest matches, which are left out")
            log.info("engine %s: %s", name, note)
            return [], EngineStatus(engine=name, ok=True, count=0, note="; ".join(x for x in (note + via, unused_note) if x))
        note = f"decoy: {len(hits)} results, none mentions the query; engine is not trusting this client"
        log.warning("engine %s: %s", name, note)
        return failed(note)
    if not hits:
        # not cached on purpose: an empty page is as often a hiccup as a real
        # "nothing found", and remembering a hiccup for a day would mute the
        # engine for every later session
        return hits, EngineStatus(engine=name, ok=True, count=0, note="; ".join(n for n in (EMPTY_NOTE, unused_note) if n))
    await cache.put(key, [h.model_dump() for h in hits])
    return hits, EngineStatus(engine=name, ok=True, count=len(hits), note=unused_note)


async def browser_run(name, http, breakers, config, query, lang, region, n, params, budget):
    """(hits, EngineStatus "browser:<name>") of a web engine's results page
    read in the real browser, its own client not asked: a step of a search
    on which every engine failed (search.py). `budget`: the seconds left."""
    mod = MODULES.get(name)
    label = f"browser:{name}"
    if getattr(mod, "browser_url", None) is None:
        return [], EngineStatus(engine=label, ok=False, count=0, note=f"{name} has no results page for the browser")
    try:
        # as run() does: a time=year yahoo cannot apply went out unnamed (review 2026-11-27)
        used, unused_note = _engine_params(name, mod, params)
    except QueryError as e:
        return [], EngineStatus(engine=label, ok=False, count=0, note=f"browser: {e}")
    if hasattr(mod, "SAFE"):
        used["safe"] = config.SAFE_SEARCH
    # at most a render's own bound, as run() gives one: the whole budget let
    # one render hold the search to its end (review 2026-11-27)
    hits, why = await _browser_search(mod, http, breakers, config, query, lang, region, n, used or None,
                                      browser_bucket(mod, name, region), min(BROWSER_MAX_S, budget))
    if hits is None:
        return [], EngineStatus(engine=label, ok=False, count=0, note="; ".join(x for x in (why, unused_note) if x))
    found = "" if hits else "the rendered page says it found nothing"
    return hits, EngineStatus(engine=label, ok=True, count=len(hits), note="; ".join(x for x in (found, unused_note) if x))
