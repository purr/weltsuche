"""public searxng instances: the last step of SEARCH_ESCALATION (search.py),
for a web search on which every web engine failed, or every engine of the
global index failed or found nothing (SEARCH_ESCALATION_GLOBAL_INDEX).

the instance list is searx.space's instances.json, cached a day. it does not
say which instances answer format=json, and asking one that does not drew a
429 or 403 from its limiter (priv.au, failsearx.culturanerd.it and
search.ethibox.fr, seen live 2026-11-26), so an instance is asked for its
html results page until that page offers the json download (an input
name="format" value="json", as search.lumy.live's did); from then on, for a
day, it is asked for json, and back on the html page at once, for a day,
when its api refuses all the same (searxng.website, 2026-11-26). an instance
that refuses, rate-limits, walls or fails rests the way a public frontend
does (frontends.park), and the next one on the list is asked,
SEARXNG_MAX_INSTANCES at most per search; one that ran out of the search's
time does not rest.
"""

import asyncio
import logging
import math
import re
from urllib.parse import urlsplit

from curl_cffi.requests.exceptions import RequestException
from selectolax.parser import HTMLParser

from . import frontends, net
from .engines.common import ParseError, clean_hits, hit_shows, looks_relevant, text, wanted_tokens
from .models import EngineStatus
from .text import decode_html

log = logging.getLogger("weltsuche.searxng")

LIST_URL = "https://searx.space/data/instances.json"
LIST_KEY = "searxng|instances"
JSON_KEY = "searxng|json|{}"
# the list, and what an instance was found to answer, are kept a day
KEEP_S = 86400
# an instance is asked only with this many seconds of the search left
MIN_LEFT_S = 5
SESSION = "searxng"
# an instance's best hit names at least this share of the query's terms
# (query_tokens). search.hbubli.cc answered a 13-word query for its first
# word alone (penny.de, a fishing shop), and one generic word on one page
# ("first") cleared looks_relevant's bar of two (2026-12-09). the share
# binds from 11 terms on; below that it asks no more than looks_relevant.
# of 906 cached web-engine lists for queries of 9 terms or more, 8 fell
# below it (2026-12-09)
SHARE_SHOWN = 0.2
# the alternatives after the first of an OR group are no terms a page has to
# name, as a -word is not (wanted_tokens): counted, they refused on-topic
# answers to "bosch (noise OR rattle OR ...)" (review 2026-12-09)
_OR_TAIL = re.compile(r'(?:\s+OR\s+(?:"[^"]*"|\S+))+')
# an instance's results page or json; a third party's answer is read no
# further (security review 2026-12-01)
SEARCH_MAX_BYTES = 4_000_000
_SAFE = {"off": "0", "moderate": "1", "strict": "2"}


class _Refused(Exception):
    """the instance did not answer with results: the reason it rests for,
    unless `park` is false (the search's own time ran out)."""

    def __init__(self, reason, park=True):
        super().__init__(reason)
        self.park = park


def _number(value, default):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else default


def _obj(value):
    """`value` when it is a json object, else {}: a field of another shape reads as missing."""
    return value if isinstance(value, dict) else {}


def ranked(data):
    """the instance urls of searx.space's list worth asking, best first: on
    the clear web over https, answering http 200 without an error, by the
    share of searx.space's own test searches that worked, then the month's
    uptime, then how fast the front page came; the url breaks ties."""
    out = []
    for url, info in _obj(_obj(data).get("instances")).items():
        if not (isinstance(url, str) and url.startswith("https://") and isinstance(info, dict)):
            continue
        try:
            host = urlsplit(url).hostname
        except ValueError:
            host = None
        if not host:
            # "https://[x" raised out of frontends.ready on every search the
            # list stayed cached, a day (review 2026-11-27)
            continue
        http = _obj(info.get("http"))
        if info.get("network_type") != "normal" or http.get("status_code") != 200 or info.get("error"):
            continue
        timing = _obj(info.get("timing"))
        search = _obj(timing.get("search"))
        first = _obj(_obj(timing.get("initial")).get("all"))
        uptime = _obj(info.get("uptime"))
        out.append((-_number(search.get("success_percentage"), 0), -_number(uptime.get("uptimeMonth"), 0),
                    _number(first.get("value"), 99.0), url.rstrip("/")))
    return [url for *_, url in sorted(out)]


def parse_html(html):
    """(raw hits, whether the page offers the json download) of a searxng
    results page; ParseError for a page that is none (no #urls list)."""
    tree = HTMLParser(html)
    if tree.css_first("#urls") is None:
        raise ParseError("no #urls results list: not a searxng results page")
    hits = []
    for article in tree.css("article.result"):
        link = article.css_first("h3 a")
        if link is not None:
            hits.append({"title": text(link), "url": link.attributes.get("href") or "",
                         "snippet": text(article.css_first("p.content"))})
    return hits, tree.css_first('input[name="format"][value="json"]') is not None


def parse_json(data):
    """raw hits of a searxng json answer; ParseError when it holds no results list."""
    results = data.get("results") if isinstance(data, dict) else None
    if not isinstance(results, list):
        raise ParseError("a json answer without a results list")
    return [{"title": str(r.get("title") or ""), "url": str(r.get("url") or ""), "snippet": str(r.get("content") or "")}
            for r in results if isinstance(r, dict)]


def _language(lang, region):
    return f"{lang}-{region.upper()}" if lang and region else lang or "all"


async def _instances(rt):
    """(instance urls best first, a note when the list could not be had)."""
    data = await rt.cache.get(LIST_KEY, KEEP_S)
    if not isinstance(data, dict):
        try:
            resp = await rt.http.request("fetch", "GET", LIST_URL, lang="en", document=False, check=False,
                                         bucket=f"fetch:{urlsplit(LIST_URL).hostname}")
        except (RequestException, net.Blocked, net.Resting, net.UnsafeUrl) as e:
            return [], f"searx.space's instance list could not be loaded: {net.describe(e)}"
        try:
            data = resp.json() if resp.status_code == 200 else None
        except ValueError:
            data = None
        if not isinstance(data, dict):
            return [], f"searx.space's instance list answered http {resp.status_code} without its json"
        await rt.cache.put(LIST_KEY, data)
    urls = ranked(data)
    return urls, "" if urls else "searx.space lists no instance on the clear web that answers"


async def _ask(rt, instance, query, lang, region, time_range, n, budget, json_ok=True):
    """the instance's hits for `query`; _Refused with why when it gave none.
    `json_ok=False` asks for the html page whatever the instance offered."""
    loop = asyncio.get_running_loop()
    end = loop.time() + budget
    host = urlsplit(instance).hostname or instance
    # True: asked for json; False: its json api refused, html for KEEP_S;
    # None: not known yet, html until the page offers json
    mark = await rt.cache.get(JSON_KEY.format(host), KEEP_S)
    as_json = json_ok and mark is True
    args = {"q": query, "language": _language(lang, region), "safesearch": _SAFE.get(rt.config.SAFE_SEARCH, "1")}
    if time_range:
        args["time_range"] = time_range
    if as_json:
        args["format"] = "json"
    try:
        async with asyncio.timeout(budget):
            resp = await rt.http.request(SESSION, "GET", f"{instance}/search", lang=lang, referer=f"{instance}/",
                                         params=args, check=False, bucket=f"searxng:{host}",
                                         max_bytes=SEARCH_MAX_BYTES)
    except TimeoutError:
        # the search's own time ran out: parked as a network error, a working
        # instance rested 600 s in every process (review 2026-11-27)
        raise _Refused(f"no answer within the {budget:.0f}s left of the search", park=False) from None
    except RequestException as e:
        raise _Refused(f"network error: {net.describe(e)}") from None
    except (net.Blocked, net.UnsafeUrl) as e:
        raise _Refused(f"blocked: {e}") from None
    except net.TooLarge as e:
        raise _Refused(str(e)) from None
    marker = net.wall_marker(resp, query)
    if as_json and (resp.status_code != 200 or marker):
        # a results page that offers the json download said nothing of the
        # api's limiter: searxng.website's answered format=json with http
        # 403 (2026-11-26). json no more, with or without the time for its
        # html page, which is asked at once
        await rt.cache.put(JSON_KEY.format(host), False)
        left = end - loop.time()
        if left < MIN_LEFT_S:
            raise _Refused(f"its json api refused (http {resp.status_code}) and {max(0.0, left):.0f}s were left "
                           f"for its html page", park=False)
        return await _ask(rt, instance, query, lang, region, time_range, n, left, json_ok=False)
    if resp.status_code == 429:
        raise _Refused("http 429: its limiter asks for a pause")
    if marker:
        raise _Refused(f"blocked: a wall ({marker})")
    if resp.status_code != 200:
        raise _Refused(f"http {resp.status_code}")
    try:
        if as_json:
            raw = parse_json(resp.json())
        else:
            page = decode_html(resp.content or b"", resp.headers.get("content-type") or "")
            raw, offers = await asyncio.to_thread(parse_html, page)
            if offers and mark is None:
                # never over a refusal: marked again by the page that offers
                # it, every search sent format=json first, the request that
                # trips searxng's limiters (review 2026-11-27)
                await rt.cache.put(JSON_KEY.format(host), True)
        return clean_hits(raw, n)
    except (ParseError, ValueError) as e:
        raise _Refused(f"refused: {e}") from None


async def search(rt, query, lang, region, n, time_range, budget):
    """([("searxng:<host>", hits)] or [], [EngineStatus], notes) of `query`
    through public searxng instances, within `budget` seconds: the
    instances asked one after another, resting ones passed over, until one
    gives hits or SEARXNG_MAX_INSTANCES were asked. every instance asked
    has a status under the same name."""
    loop = asyncio.get_running_loop()
    end = loop.time() + budget
    try:
        # a slow list took the search past its deadline (review 2026-11-27)
        async with asyncio.timeout(budget):
            urls, note = await _instances(rt)
    except TimeoutError:
        urls, note = [], f"searx.space's instance list did not come within the {budget:.0f}s left of the search"
    notes = [note] if note else []
    ready = await frontends.ready(rt, urls)
    if urls and not ready:
        notes.append(f"all {len(urls)} searxng instances are resting after failures")
    limit = max(1, int(rt.config.SEARXNG_MAX_INSTANCES))
    statuses = []
    for instance in ready[:limit]:
        left = end - loop.time()
        if left < MIN_LEFT_S:
            notes.append(f"searxng: no time left of SEARCH_ENGINE_DEADLINE_S for {instance} and after")
            break
        label = f"searxng:{urlsplit(instance).hostname}"
        try:
            hits = await _ask(rt, instance, query, lang, region, time_range, n, left)
            if not looks_relevant(query, hits):
                raise _Refused(f"refused: a decoy, {len(hits)} results of which none mentions the query")
            terms, named = len(wanted_tokens(_OR_TAIL.sub("", query))), wanted_tokens(query)
            best = max((hit_shows(named, h) for h in hits), default=0)
            # this query's answer was weak, the instance may answer the next one well: it does
            # not rest 6 h for it, as it does for a decoy that names no query word (review 2026-12-09)
            if hits and best < math.ceil(terms * SHARE_SHOWN):
                raise _Refused(f"refused: its best result names {best} of the query's {terms} terms", park=False)
        except _Refused as e:
            log.info("searxng: %s: %s", instance, e)
            if not e.park:
                statuses.append(EngineStatus(engine=label, ok=False, count=0, note=f"{e}; it does not rest for it"))
                continue
            await frontends.park(rt, instance, str(e))
            statuses.append(EngineStatus(engine=label, ok=False, count=0, note=f"{e}; it rests like a public frontend"))
            continue
        statuses.append(EngineStatus(engine=label, ok=True, count=len(hits),
                                     note="" if hits else "no results on this instance"))
        if hits:
            return [(label, hits)], statuses, notes
    return [], statuses, notes
