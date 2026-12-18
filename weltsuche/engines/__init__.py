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
    RECORDS     bool, optional: its hits are a database's records (a compound,
                a protein, a drug label) found by a name or by fields they do
                not show; for a query of two words or more the merge weighs
                each by the share of the query's words it shows (search.merge)
    PARAMS      dict, optional, the filters it takes: name -> choices or kind
                (common.check_params); then search() takes them as `params`
    UNAPPLIED   dict, optional, name -> the choices of PARAMS it takes but
                cannot apply (yahoo: time "year"): not sent, named in the status
    SAFE        dict, optional, its values for the safe-search levels; then
                search() gets config.SAFE_SEARCH as params["safe"]
    ONION       bool, optional: an onion engine, asked through tor (onion.py).
                its query passes the csam filter first, its hits the abuse
                list and the filter; nothing of it is cached
    fallback_domain function(region) -> str or list, optional: its site, which
                web engines search with site: when its own search fails
                (_fallback); FALLBACK_LACKS, optional, says what those hits
                lack (default "the engine's live data")
    async def search(http, query, lang, region, n[, params][, end]) -> list[dict]
                `end`, when it takes one: the time.monotonic() by which run
                stops waiting for it (SEARCH_ENGINE_DEADLINE_S of the
                config the search runs under)

each raw hit is {"title", "url", "snippet"}; `run` turns them into
models.Hit. what the modules share (errors, `settle`, `api_json`) is in
common.py. an answer in which no hit mentions the query is a decoy when the
module read it off a results page, which it hands to common.settle: what a
site serves a client it distrusts. from an api it is an answer off the
query's topic, which found nothing.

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
import contextlib
import functools
import inspect
import json
import logging
import re
import time
from types import SimpleNamespace
from urllib.parse import parse_qs, urljoin, urlsplit, urlunsplit

from curl_cffi.requests.exceptions import RequestException, TooManyRedirects

from .. import browser, net, onion, state, tor
from ..models import EngineStatus, Hit
from ..text import excerpt, visible_text
from . import (ahmia, airbnb, amazon, arxiv, baidu, bing, brave, codeberg, crates, crossref, csdn, darksearch, daum,
               duckduckgo, ebay, ecosia, geizhals, github, github_code, gitlab, google, grepapp, hackernews, habr, idealo,
               juejin, kleinanzeigen,
               marginalia, naver, naver_blog, notevil, npm, openalex, pubmed, qiita, reddit, semanticscholar, seznam,
               so360, stackexchange, startpage, v2ex, velog, wikipedia, yahoo, yandex, zenn)
from . import bailii, chembl, clinicaltrials, courtlistener, ema, eurlex, europepmc, ncbi_gene, openfda, pubchem
from . import clinpgx, dgidb, faers, iuphar, opentargets, rxclass, rxnorm
from . import cyberleninka, datacite, dblp, hal, inspire, jstage, scielo, zbmath
from . import rechtsinformationen, uniprot
from . import bilibili, bing_images, bing_news, dnb, gdelt, google_news, internetarchive, openlibrary, openlibrary_inside
from . import gitflic, openverse, tagesschau, tiktok, wikicommons, youtube
from . import apibay, bitsearch, knaben, torrentscsv
from . import bitchute, brighteon, dailymotion, niconico, odysee, rumble, sepiasearch, vimeo
from . import bluesky, lemmy, mastodon
from .common import NeedsLogin, ParseError, QueryError, check_params, clean_hits, looks_relevant, settle

log = logging.getLogger("weltsuche.engines")

# every engine module by its NAME
MODULES = {m.NAME: m for m in (
    duckduckgo, bing, brave, startpage, google, ecosia, yahoo, marginalia, baidu, so360, yandex, naver, naver_blog, daum,
    seznam, wikipedia,
    github, github_code, grepapp, codeberg, gitlab, gitflic, npm, crates,
    hackernews, reddit, stackexchange, qiita, zenn, juejin, csdn, v2ex, habr, velog,
    pubmed, arxiv, openalex, crossref, semanticscholar, dblp, inspire, zbmath, datacite, hal, jstage, cyberleninka,
    scielo,
    europepmc, clinicaltrials, openfda, ema, uniprot, ncbi_gene, chembl, pubchem, iuphar, opentargets, dgidb, clinpgx,
    faers, rxnorm, rxclass,
    courtlistener, eurlex, bailii, rechtsinformationen,
    google_news, bing_news, gdelt, tagesschau, youtube, tiktok, bilibili, niconico, dailymotion, sepiasearch, odysee,
    rumble, vimeo, bitchute, brighteon, bluesky, lemmy, mastodon, bing_images, openverse, wikicommons,
    openlibrary, openlibrary_inside, internetarchive, dnb,
    amazon, ebay, kleinanzeigen, geizhals, idealo, airbnb,
    ahmia, darksearch, notevil,
    knaben, apibay, torrentscsv, bitsearch,
)}


def is_onion(name):
    """whether `name` is an onion engine (ONION), asked through tor."""
    return getattr(MODULES.get(name), "ONION", False)


TORRENT_ENGINES = frozenset(m.NAME for m in (knaben, apibay, torrentscsv, bitsearch))
SWITCHED_OFF = ("off: torrent and onion search is switched off (TORRENTS_AND_ONION in config.py, or the plugin's "
                "setting \"torrents and onion\")")


def switched_off(config, name):
    """whether engine `name` answers nothing in this run: a torrent or an
    onion engine while TORRENTS_AND_ONION is off."""
    return not config.TORRENTS_AND_ONION and (is_onion(name) or name in TORRENT_ENGINES)


def offered_sets(config):
    """the ENGINE_SETS names a model is told of: not one whose every engine
    is switched off (torrents, onion)."""
    return [s for s, by_lang in config.ENGINE_SETS.items()
            if not all(switched_off(config, e) for members in by_lang.values() for e in members)]


def reads_results_pages(mod):
    """whether an engine module reads results pages: it hands them to
    common.settle, where an api engine reads its json or xml itself."""
    return getattr(mod, "settle", None) is settle


def names(config):
    """every engine name: the modules, and the site engines `config` names."""
    return [*MODULES, *config.SITE_ENGINES, *(["searxng_local"] if config.LOCAL_SEARXNG_PORT else [])]


def left_out(config):
    """{engine: why} of the engines a module leaves out of every set
    (LEFT_OUT: they cannot answer this client now) and of those switched
    off, for engines_status."""
    return {name: SWITCHED_OFF if switched_off(config, name) else mod.LEFT_OUT for name, mod in MODULES.items()
            if switched_off(config, name) or getattr(mod, "LEFT_OUT", "")}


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


async def _site_search(carrier, domains, http, query, lang, region, n, params=None, *, public_only=False):
    """`query` on the sites through the carrier's index, all of them in one
    request; hits off the sites dropped, a link wrapper judged by its target.
    SiteIgnored when hits came back and none was on the sites."""
    kw = {"params": params} if params else {}
    if public_only:
        kw["public_only"] = True
    hits = await carrier.search(http, f"{_site_operators(domains)} {query}", lang, region, n, **kw)
    on_hosts = [h for h in hits if _on_site(h.get("url") or "", domains)]
    if hits and not on_hosts:
        raise SiteIgnored(f"{len(hits)} results, none on the sites: the engine ignored site:")
    unwrapped = [{**h, "url": _target(h["url"])} for h in on_hosts]
    return [h for h in unwrapped if _on_site(h["url"], domains)]


async def _take_turn(breakers, bucket, gap, end, what):
    """wait for the next slot of a spacing bucket of weltsuche's own, `gap`
    seconds (or a state.Pacing) after the one before it, claimed across
    processes in state.db. the engine's own request slot (ENGINE_GAP_S and
    the jitter) still follows. the bucket is no engine, so no breaker opens
    on it. a slot past `end` (time.monotonic) is not claimed: net.Resting,
    with `what` (the queue) and the gap it keeps in its words."""
    # what is left of the run, not a whole SEARCH_ENGINE_DEADLINE_S from now:
    # nine site: runs of three parallel searches queued up to 120 s ahead,
    # answered as timed out and still sent later, and a fallback carrier
    # claimed slots past the search's answer (reviews 2026-11-25)
    net.mark("queued")
    limit = end - time.monotonic()
    wait = await breakers.reserve(bucket, gap, limit) if limit > 0 else None
    if wait is None:
        raise net.Resting(f"not sent: {what} go out {await _apart(breakers, bucket, gap)}, and the queue has no "
                          f"turn within the {max(0.0, limit):.0f}s left of SEARCH_ENGINE_DEADLINE_S")
    slot = time.time() + wait
    try:
        await asyncio.sleep(wait)
    except asyncio.CancelledError:
        # a run that gave up waiting (its search's deadline, _run) gives its
        # turn back: kept, the engine's later searches queued behind a request
        # that never went out (2026-11-30)
        await breakers.release(bucket, slot, gap)
        raise


async def _apart(breakers, bucket, gap):
    """how far apart the turns of `bucket` go, for a message: "15s apart",
    or what pacing made of its floor."""
    if not isinstance(gap, state.Pacing):
        return f"{gap:.0f}s apart"
    pace = await breakers.pace(bucket)
    if pace is None or pace.gap_s <= gap.floor:
        return f"{gap.floor:.0f}s apart"
    return f"{pace.gap_s:.0f}s apart (paced up from {gap.floor:.0f}s after {strikes(pace.strikes)})"


def strikes(n):
    """"1 rate limit or block", "3 rate limits or blocks"."""
    return f"{n} rate limit or block" if n == 1 else f"{n} rate limits or blocks"


def _pacing(config, mod, breaker, engine):
    """the state.Pacing of `breaker`'s searches: their floor is the engine's
    ENGINE_GAPS (by the breaker, or by `engine` for a breaker of its own),
    at least the gap its requests keep (its own GAP_S, else ENGINE_GAP_S).
    None for an engine whose GAP_S is a table per login (github's): its api
    publishes its quota in the headers net reads (net.quota_rest)."""
    own = getattr(mod, "GAP_S", None)
    if own is not None and not isinstance(own, (int, float)):
        return None
    floor = max(config.ENGINE_GAPS.get(breaker) or config.ENGINE_GAPS.get(engine) or 0.0,
                float(config.ENGINE_GAP_S if own is None else own))
    return state.Pacing(floor, float(config.PACING_MAX_GAP_S), int(config.PACING_EASE_AFTER),
                        int(config.PACING_SETTLE_AFTER))


async def _spaced(breakers, config, mod, breaker, site_query, end, engine=None):
    """the turns a request of `breaker` (an engine of the module `mod`)
    waits for besides its own slot, up to `end` (time.monotonic): the site:
    bucket for a site: query, then the turn of its searches, paced
    (_pacing), or kept ENGINE_GAPS apart for an engine that is not paced."""
    # site: queries are spaced wider on a carrier: a burst of eight at
    # ENGINE_GAP_S drew startpage's captcha and duckduckgo's anomaly page
    # (2026-09-29)
    if site_query:
        await _take_turn(breakers, f"{breaker} site:", config.SITE_GAP_S, end,
                         f"the site: queries of {breaker} (SITE_GAP_S)")
    # brave answered 429 after four to eight searches 5 s apart
    # (2026-10-12), and after two or three 45-90 s apart (2026-11-24): a
    # fixed gap is a floor, and each rate limit or block doubles it.
    # by the engine's name too: amazon's breaker is one per store
    # (amazon:amazon.de), and ENGINE_GAPS["amazon"] spaced none of them (review 2026-11-27)
    pacing = _pacing(config, mod, breaker, engine)
    if pacing is not None:
        await _take_turn(breakers, state.turns(breaker), pacing, end, f"the searches of {breaker}")
        return
    gap = config.ENGINE_GAPS.get(breaker) or config.ENGINE_GAPS.get(engine)
    if gap:
        await _take_turn(breakers, state.turns(breaker), gap, end, f"the searches of {breaker} (ENGINE_GAPS)")


def _rest_s(config, e):
    """the rest of a rate limit or a server error: the server's own number,
    a Retry-After of 0 included, up to the longest rest weltsuche takes for
    a block."""
    return min(e.retry_after if e.retry_after is not None else config.BREAKER_RATE_LIMIT_S, config.BREAKER_BLOCK_S)


def _limit_reason(e):
    """the breaker's reason for a RateLimited: a rate limit paces the
    engine's turns (state.RATE_LIMITED), a server error says nothing about
    its pace."""
    return str(e) if isinstance(e, net.Unavailable) else f"{state.RATE_LIMITED}{e}"


def _rows(breakers):
    """strike and decoy streaks live only as long as their breaker store."""
    if not hasattr(breakers, "_engine_rows"):
        breakers._engine_rows = ({}, {})
    return breakers._engine_rows


async def strike(breakers, config, breaker, seconds, reason):
    """rest `breaker` `seconds` for a rate limit or a block, doubled for each
    strike in a row before it, up to BREAKER_MAX_REST_S (a longer rest the
    server named stays as it is). a strike more than its rest's own length
    after the last rest ended starts a new row. returns the seconds it rests.
    fixed rests let google draw a 403 every 300 s and brave a 429 every
    600 s for hours, each request keeping their limit alive (log of
    2026-11-27 to 11-30)."""
    streaks, _ = _rows(breakers)
    now = time.monotonic()
    count, until, last = streaks.get(breaker, (0, 0.0, 0.0))
    if now > until + last:
        count = 0
    grown = seconds if not count else max(seconds, min(seconds * 2 ** count, config.BREAKER_MAX_REST_S))
    grown = type(seconds)(grown)
    streaks[breaker] = (count + 1, now + grown, grown)
    await breakers.open(breaker, grown, reason)
    return grown


def answered(breakers, breaker):
    """`breaker` gave a real answer: its row of strikes and of decoys ends."""
    for row in _rows(breakers):
        row.pop(breaker, None)


async def _rest_limit(breakers, config, breaker, e):
    """(the seconds `breaker` rests for the RateLimited `e`, its words): a
    rate limit is a strike (strike), a server error a plain pause."""
    seconds = _rest_s(config, e)
    if isinstance(e, net.Unavailable):
        # a server error says nothing about this client: the rest of a passing
        # fault, not a rate limit's. one 502 among twelve 200s rested zbmath
        # 600 s (2026-11-30)
        if e.retry_after is None:
            seconds = min(config.BREAKER_NETWORK_S, config.BREAKER_BLOCK_S)
        await breakers.open(breaker, seconds, _limit_reason(e))
        return seconds, "server error"
    return await strike(breakers, config, breaker, seconds, _limit_reason(e)), "rate limited"


# carriers for the fallback of an engine whose own site refuses this client:
# the same query, `site:` the engine's domain, through web engines that index
# it. tried in this order, the first one with hits wins. google first: it
# held site: on 10 of 10 hits at about 0.3 s a search (2026-11-30); bing,
# which serves decoys to clients it distrusts, last
FALLBACK_CARRIERS = ("google", "duckduckgo", "startpage", "yahoo", "brave", "bing")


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
            await _spaced(breakers, config, carrier_mod, carrier, True, end)
            raw = await _site_search(carrier_mod, domains, http, query, lang, region, max(n * 2, 10), params)
        except net.Blocked as e:
            await strike(breakers, config, carrier, config.BREAKER_BLOCK_S, f"{state.BLOCKED}{e}")
            tried.append(f"{carrier}: blocked")
            continue
        except net.RateLimited as e:
            # a carrier's 429 rests and paces it as in run(): noted only, the
            # next fallback asked it again at once
            seconds, what = await _rest_limit(breakers, config, carrier, e)
            tried.append(f"{carrier}: {what}, resting {seconds}s")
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
            hits = clean_hits(raw, n)
            for hit in hits:
                hit._carrier = carrier
            return hits, f"{carrier} with {_site_operators(domains)}", tried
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
    with "blocked: " since 2026-11-24; older ones are read by their words.
    a rate limit's start with "rate limited: " since 2026-11-28 (pacing), and
    are read by the words after it, as before."""
    r = (reason or "").lower().strip()
    while r.startswith("resting "):
        # "resting 3500s: blocked: ..." as net.Resting words it
        r = r.split(": ", 1)[1] if ": " in r else ""
    r = r.removeprefix(state.RATE_LIMITED)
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
    `targets`)."""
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
    except Exception as e:  # logged with its traceback, named in the note
        log.warning("engines: the browser fallback failed", exc_info=True)
        return None, f"browser: {net.bug(e, 'internal error,')}"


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
    if http._lock(bucket).locked():
        # as search._browser_step passes over a page rendered for another
        # search: 127 of 140 startpage runs that timed out had queued here
        # behind one render after another during its captcha rest (log of
        # 2026-11-27 to 11-30)
        return None, "browser: busy rendering this engine's page for another search; not waited for"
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
        await breakers.open(bucket, config.BREAKER_RATE_LIMIT_S, f"{state.BLOCKED}the browser met {rendered.wall}")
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
    # sent, such a value filters nothing and the answer reads as filtered (review 2026-11-24)
    unapplied = [f"{k}={v}" for k, v in used.items() if v in getattr(mod, "UNAPPLIED", {}).get(k, ())]
    used = {k: v for k, v in used.items() if f"{k}={v}" not in unapplied}
    note = "; ".join(x for x in (f"not used by this engine: {', '.join(unused)}" if unused else "",
                                 f"not applied by this engine, which has no such filter: {', '.join(unapplied)}"
                                 if unapplied else "") if x)
    return used, note


async def _cached(cache, key, ttl, domains=()):
    raw = await cache.get(key, ttl)
    if raw is None:
        return None
    try:
        hits = [Hit.model_validate(h) for h in raw]
        if domains and any(not _on_site(_target(h.url), domains) for h in hits):
            return None
        return hits
    except (ValueError, TypeError) as e:
        log.warning("engines: cached hits for %s do not fit the model (%s); asking again", key[:80], e)
        return None


# how often a run past its deadline that has not reached a queue yet (a
# browser harvest, tor starting) is looked at again by _unsent_cut
UNSENT_RECHECK_S = 1.0


@contextlib.contextmanager
def _unsent_cut(end):
    """cancel the current task at `end` (time.monotonic) while its run
    (net.PROGRESS) waits in a queue and has sent nothing; `.done` says it was
    cut. a run still starting then is looked at again every
    UNSENT_RECHECK_S; one that sent a request is left alone."""
    loop = asyncio.get_running_loop()
    task = asyncio.current_task()
    progress = net.PROGRESS.get()
    cut = SimpleNamespace(done=False, handle=None)

    def check():
        if progress.phase == "queued":
            cut.done = True
            task.cancel()
        elif progress.phase == "starting":
            cut.handle = loop.call_later(UNSENT_RECHECK_S, check)

    cut.handle = loop.call_later(max(0.0, end - time.monotonic()), check)
    progress.on_sent = lambda: cut.handle.cancel()
    try:
        yield cut
    finally:
        cut.handle.cancel()
        progress.on_sent = None


async def run(name, http, breakers, cache, config, query, lang, region, n, params=None):
    """run one engine with breaker, spacing, cache and classification.
    returns (hits, EngineStatus); the status is what the model is shown.
    its requests rotate browser profiles on a wall too (net.ROTATE_ON_WALL):
    an engine reads its answers itself (check=False), and net.Http rotated
    only for check=True callers, so one walled fingerprint rested the engine."""
    token = net.ROTATE_ON_WALL.set(True)
    # search._flight sets the run's own; a caller that did not gets one here
    own = net.PROGRESS.set(net.Progress()) if net.PROGRESS.get() is None else None
    try:
        return await _run(name, http, breakers, cache, config, query, lang, region, n, params)
    finally:
        if own is not None:
            net.PROGRESS.reset(own)
        net.ROTATE_ON_WALL.reset(token)


async def cached_run(name, http, breakers, cache, config, query, lang, region, n, params=None):
    """when the engine queue is full, return a matching cache hit without taking a turn."""
    result = await _run(name, http, breakers, cache, config, query, lang, region, n, params, cache_only=True)
    return result if result is not None and result[1].cached else None


async def _local_search(breakers, config, query, lang, region, n, params):
    from .. import local_searxng as local

    def failed(note):
        return [], EngineStatus(engine=local.NAME, ok=False, count=0, note=note)

    port = config.LOCAL_SEARXNG_PORT
    if not port:
        return failed("local SearXNG port is missing or invalid")
    bucket = local.bucket(port)
    end = time.monotonic() + config.SEARCH_ENGINE_DEADLINE_S
    try:
        used, unused = _engine_params(local.NAME, local, params)
        resting, reason, left = await breakers.status(bucket)
        if not resting:
            await _spaced(breakers, config, local, bucket, bool(_SITE_OPERATOR.search(query)), end, local.NAME)
            # another client may have received a retry window while this request waited.
            resting, reason, left = await breakers.status(bucket)
        if resting:
            return failed(f"resting {left}s: {reason}")
    except (QueryError, net.Resting) as exc:
        return failed(str(exc))
    remaining = end - time.monotonic()
    if remaining <= 0:
        return failed("not sent: local SearXNG queue exceeded the search deadline")
    net.mark("sent")
    hits, status = await local.local_search(port, query, lang, n, min(10, remaining),
                                            safe_search=config.SAFE_SEARCH, time_range=used.get("time"), region=region)
    if wait := local.retry_after(status):
        prefix = state.RATE_LIMITED if local.rate_limited(status) else ""
        await breakers.open(bucket, wait, prefix + status.note)
    if unused:
        status.note = "; ".join(filter(None, (status.note, unused)))
    return hits, status


async def _run(name, http, breakers, cache, config, query, lang, region, n, params=None, *, cache_only=False):
    if name == "searxng_local":
        if cache_only:
            return None
        return await _local_search(breakers, config, query, lang, region, n, params)
    # when search.py stops waiting for this run: no queue turn is claimed and
    # no fallback carrier asked past it
    end = time.monotonic() + float(config.ONION_SEARCH_DEADLINE_S if is_onion(name)
                                   else config.SEARCH_ENGINE_DEADLINE_S)
    mods = MODULES
    site = config.SITE_ENGINES.get(name)
    if site:
        carrier, domains = site_engine(site)
        domains = list(dict.fromkeys(d.strip().lower().rstrip(".") for d in domains))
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
        # the other web engines: reddit's carrier duckduckgo (reddit was a site
        # engine then) rested after an anomaly page, and the forums set came
        # back empty while three other engines answered (2026-11-24)
        fallback_mod = SimpleNamespace(fallback_domain=lambda region: domains, FALLBACK_SKIP=(carrier,))
        # its filters are the carrier's (time), which applies them
        param_mod = mods[carrier]
    elif name in mods:
        # an engine that shares a site with another (naver_blog) rests with it
        ask, breaker, via = mods[name].search, breaker_of(mods[name], name, region), ""
        if "end" in inspect.signature(ask).parameters:
            # the run's own end: reddit split SEARCH_ENGINE_DEADLINE_S of
            # http.config, longer than a search search_many started late has (2026-11-30)
            ask = functools.partial(ask, end=end)
        browser_mod, browser_query, browser_keep = mods[name], query, None
        fallback_mod = param_mod = mods[name]
    else:
        return [], EngineStatus(engine=name, ok=False, count=0, note=f"unknown engine; known: {', '.join(names(config))}")
    if switched_off(config, name):
        return [], EngineStatus(engine=name, ok=False, count=0, note=SWITCHED_OFF)

    try:
        # a filter this engine does not take is named in its status, not silently dropped
        used, unused_note = _engine_params(name, param_mod, params)
    except QueryError as e:
        return [], EngineStatus(engine=name, ok=False, count=0, note=f"the engine rejected the query, rephrase or use another engine: {e}")
    if site:
        fallback_mod.FALLBACK_PARAMS = dict(used)
    elif "time" in used and getattr(fallback_mod, "fallback_domain", None):
        # a module's time goes to its site: fallback as a site engine's does
        # (reddit's): dropped, an unfiltered answer read as filtered
        fallback_mod = SimpleNamespace(fallback_domain=fallback_mod.fallback_domain,
                                       FALLBACK_KEEP=getattr(fallback_mod, "FALLBACK_KEEP", ()),
                                       FALLBACK_SKIP=getattr(fallback_mod, "FALLBACK_SKIP", ()),
                                       FALLBACK_PARAMS={"time": used["time"]})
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
    if site:
        # an alias can change sites or carrier while yesterday's results are still fresh.
        key = f"site-v1|{json.dumps([carrier, sorted(domains)])}|{key}"
    # an onion engine's query and hits are kept nowhere
    cacheable = not through_tor
    if param_mod is github_code and config.GITHUB_AUTH == "none":
        return [], EngineStatus(engine=name, ok=False, count=0, note="needs a github login")
    login = None
    if param_mod in (github, github_code):
        # scoped by the login sent, so signed-in hits never mix with anonymous ones; older keys mixed both
        login = await github.token(config)
        if login:
            # one scope per login, not one for all: an account switch served the previous account's hits
            key = github.cache_scope(login) + "|" + key
        elif param_mod is github:
            # asked anonymously, so a login gh finds meanwhile cannot reach the public scope
            ask = functools.partial(ask, public_only=True)
            key = github.cache_scope("") + "|" + key
        else:
            # code search answers only signed in: nothing to keep
            cacheable = False
    cached = await _cached(cache, key, config.CACHE_TTL_S, domains if site else ()) if cacheable else None
    if cached is not None:
        return cached, EngineStatus(engine=name, ok=True, count=len(cached), cached=True, note=unused_note)
    if cache_only:
        return None

    # an engine left out of the sets says why each time it fails (LEFT_OUT)
    left_out = getattr(mods.get(name), "LEFT_OUT", "")

    def failed(note):
        return [], EngineStatus(engine=name, ok=False, count=0,
                                note=note + via + (f"; {left_out}" if left_out else ""))

    async def rescued(note, blocked=False, weak=False):
        """the engine did not answer. when its client is blocked: its results
        page in the real browser (browser_url); then its site through web
        engines, when it has a fallback; otherwise the failure as it is,
        with what each of these said. `weak`: it answered with weak matches
        only, and without fallback hits that is an empty answer."""
        steps = []
        if blocked:
            reserve = BROWSER_MARGIN_S + (SITE_FALLBACK_S if getattr(fallback_mod, "fallback_domain", None) else 0)
            budget = min(BROWSER_MAX_S, end - time.monotonic() - reserve)
            hits, why = await _browser_search(browser_mod, http, breakers, config, browser_query, lang, region, n,
                                              used or None, f"browser:{breaker}", budget, browser_keep, query)
            if hits is not None:
                if hits and cacheable:
                    await cache.put(key, [h.model_dump() for h in hits])
                extra = "; ".join(x for x in (EMPTY_NOTE if not hits else "", unused_note) if x)
                return hits, EngineStatus(engine=name, ok=True, count=len(hits),
                                          note=f"own client blocked; read through a real browser ({clip(note, 140)})"
                                               + via + (f"; {extra}" if extra else ""))
            if why:
                steps.append(why)
        try:
            hits, how, tried = await _fallback(fallback_mod, http, breakers, config, query, lang, region, n, end)
        except Exception as e:  # run() calls this from its error handlers; one engine's fallback must not take the search down
            log.warning("engines: the site: fallback of %s failed", name, exc_info=True)
            hits, how, tried = None, "", [net.bug(e, "internal error,")]
        if hits and site:
            what = f"its carrier {site[0]} did not answer ({clip(note, 160)}); these are {how} results"
        elif hits:
            # what the hits lack is the module's (reddit's scores, a shop's
            # prices), and the filters its fallback did not carry are named:
            # a shop's price_max was dropped in silence (2026-11-30)
            carried = getattr(fallback_mod, "FALLBACK_PARAMS", None) or {}
            dropped = [f"{k}={v}" for k, v in used.items() if k != "safe" and k not in carried]
            lacks = getattr(param_mod, "FALLBACK_LACKS", "the engine's live data")
            what = (f"own search {'gave only weak matches' if weak else 'unavailable'} ({clip(note, 160)}); these are "
                    f"{how} results: titles and snippets as the web engines indexed them, without {lacks}"
                    + (f"; not applied there: {', '.join(dropped)}" if dropped else "") + "; fetch a hit for its page")
        if hits:
            return hits, EngineStatus(engine=name, ok=True, count=len(hits),
                                      note=what + "".join(f"; {s}" for s in [*tried, *steps]))
        if tried:
            steps.append(f"fallback: {', '.join(tried)}")
        if weak:
            return [], EngineStatus(engine=name, ok=True, count=0,
                                    note="; ".join(x for x in (note + via, *steps, unused_note) if x))
        return failed(note + "".join(f"; {s}" for s in steps))

    is_open, reason, left = await breakers.status(breaker)
    if is_open:
        return await rescued(f"resting {left}s: {reason}", blocked=block_rest(reason))

    started = time.monotonic()
    try:
        # a run still queued at its deadline is not sent: one whose search
        # had answered without it went out later anyway, holding its turn and
        # the turns behind it (57 such answers, log of 2026-11-27 to 11-30)
        with _unsent_cut(end) as cut:
            try:
                await _spaced(breakers, config, param_mod, breaker,
                              bool(site) or bool(_SITE_OPERATOR.search(query)), end, name)
                with github.pinned(login) if login is not None else contextlib.nullcontext():
                    result = await ask(http, query, lang, region, n)
            except asyncio.CancelledError:
                if not cut.done:
                    raise
                asyncio.current_task().uncancel()
                raise net.Resting(f"not sent: its turn in the queue of {breaker} did not come within "
                                  f"SEARCH_ENGINE_DEADLINE_S, and the search answered without it; the turn was "
                                  f"given back") from None
        # engines that detect a spelling correction set .corrected on the list;
        # others return a plain list and getattr gives ""
        corrected = getattr(result, "corrected", "")
        # an engine whose answer lost a part says so in .note (crates: one of
        # its two lists failed); such hits are not cached, the next search asks again
        partial = getattr(result, "note", "")
        hits = clean_hits(result, n)
    except net.Resting as e:
        # a sibling request of this search ran into a block meanwhile
        return await rescued(str(e), blocked=block_rest(str(e)))
    except net.RateLimited as e:
        seconds, what = await _rest_limit(breakers, config, breaker, e)
        # every failure below goes through rescued(): a site engine's other
        # carriers and a shop's site: fallback answer for a pause too
        return await rescued(f"{what}, resting {seconds}s, retry after that: {e}")
    except net.Blocked as e:
        seconds = await strike(breakers, config, breaker, config.BREAKER_BLOCK_S, f"{state.BLOCKED}{e}")
        return await rescued(f"blocked under every browser profile, resting {seconds}s: {e}", blocked=True)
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
    except Exception as e:  # one engine failing must not take the search down
        log.warning("engine %s failed for %r", name, query, exc_info=True)
        return await rescued(net.bug(e, "internal error,"))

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
    if not getattr(param_mod, "HIDDEN_MATCHES", False) and not looks_relevant(query, hits, corrected):
        if getattr(param_mod, "LOOSE_MATCHES", False):
            # a shop that answers any query with its nearest products (idealo
            # gave ZzzQuil gummies for "qxzqwvlkjh zzyq", 2026-11-25) found
            # nothing, as an empty answer does: ok and not cached. as a failure
            # it was listed as "no answer" with the site: hint a wall gets (review 2026-11-27)
            note = (f"weak matches: {len(hits)} results, none mentions the query; the engine answered with its "
                    f"nearest matches, which are left out")
            if getattr(fallback_mod, "fallback_domain", None):
                # its site through the web engines, as reddit's empty answer
                # gets: its weak matches came back empty without it (2026-11-30)
                answered(breakers, breaker)
                log.info("engine %s: %s", name, note)
                return await rescued(note, weak=True)
        elif not reads_results_pages(param_mod):
            # an api's answer off the query found nothing, as weak matches do:
            # inspire's two papers for "zero density estimate Riemann zeta
            # function" were named distrust of this client (2026-11-28). no rest,
            # as for a decoy: its next query may match
            note = f"off topic: {len(hits)} results, none mentions the query; left out"
        else:
            note = f"decoy: {len(hits)} results, none mentions the query; engine is not trusting this client"
            # a decoy is a refusal as a 403 is, and bing served 702 of them on
            # 2026-11-29 without a rest, each after its queue (about 25 s)
            _, decoys = _rows(breakers)
            decoys[breaker] = decoys.get(breaker, 0) + 1
            if decoys[breaker] >= config.DECOY_STRIKES:
                seconds = await strike(breakers, config, breaker, config.BREAKER_RATE_LIMIT_S,
                                       f"{state.BLOCKED}{decoys.pop(breaker)} decoys in a row (DECOY_STRIKES)")
                note += f"; {config.DECOY_STRIKES} in a row, resting {seconds}s"
            log.warning("engine %s: %s", name, note)
            return failed(note)
        answered(breakers, breaker)
        log.info("engine %s: %s", name, note)
        return [], EngineStatus(engine=name, ok=True, count=0, note="; ".join(x for x in (note + via, unused_note) if x))
    answered(breakers, breaker)
    if not hits:
        # not cached on purpose: an empty page is as often a hiccup as a real
        # "nothing found", and remembering a hiccup for a day would mute the
        # engine for every later session
        return hits, EngineStatus(engine=name, ok=True, count=0, note="; ".join(n for n in (EMPTY_NOTE, unused_note) if n))
    if not partial and cacheable:
        await cache.put(key, [h.model_dump() for h in hits])
    return hits, EngineStatus(engine=name, ok=True, count=len(hits),
                              note="; ".join(x for x in (partial, unused_note) if x))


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
