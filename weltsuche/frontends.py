"""public frontend instances: where they come from, which are resting, and
whether an answer is about the page asked for. which sites use which
frontend, and the paths they map to, are in sites/table.py.

instances come and go (anonymousoverflow: 1 of 34 answered on 2026-09-29), so
none is hard-coded. the list is libredirect's data.json, which its maintainers
refresh daily; it is cached for a day. instances named in FRONTENDS_PREFERRED
come first. an instance that fails is parked (a breaker named
"frontend:<host>", shared by every process) for as long as its failure is
likely to last (rest_s), so later reads skip it.
"""

import logging
import re
from urllib.parse import urlsplit

from . import net

log = logging.getLogger("weltsuche.frontends")

LIST_URL = "https://raw.githubusercontent.com/libredirect/instances/main/data.json"
LIST_CACHE_KEY = "frontends|libredirect"

# how long a failed instance is skipped, by the kind of failure. a wall, a
# refusal or an unrelated page (an instance that answers every path alike)
# does not change within the day, nor does a bad certificate. a timeout or a
# reset may be this machine's network or the instance's passing load, and a
# server error or a 429 passes too: six hours for any of those parked
# working instances after one slow answer (the open issue of 2026-11-24). a
# dns or connect failure is a dead host only while this machine's network
# is known to work (net.network_state): one local outage had parked every
# instance it met for six hours (review 2026-10-03, here since 2026-11-24)
FRONTEND_REST_S = 6 * 3600
FRONTEND_REST_DEAD_S = 6 * 3600
FRONTEND_REST_BUSY_S = 1800
FRONTEND_REST_NETWORK_S = 600

# instances tried per frontend per read; other routes of the site come after.
# most redlib and nitter instances sat behind walls on 2026-11-24 and fail
# in a second, so a fourth try costs little
MAX_TRIES = 4

# path words every url of a kind shares; they say nothing about the content
_STOP = {"comments", "status", "statuses", "watch", "shorts", "video", "videos", "questions", "wiki", "user", "users",
         "posts", "post", "reel", "reels", "search", "hashtag", "profile", "explore"}

# network failures in curl's own words (net.describe keeps them): a tls
# error belongs to the instance; a dns or connect failure to the instance
# or to this machine's network
_TLS = ("certificate", "ssl", "tls connect")
_UNREACHABLE = ("could not resolve", "dnserror", "no route to host", "connection refused", "failed to connect")
# a pace or a server failure, the instance's own or the site's answer to it
# that its error page quotes ("DynamicSearch returned 429 Too Many Requests")
_BUSY = re.compile(r"\bhttp (?:429|5\d\d)\b|\b429 too many requests\b")

# redlib serves its own failures as http 404 whatever went wrong, its title
# and heading saying what reddit answered the instance: "Error: Reddit
# blocked this request (403 Forbidden)", "Error: DynamicSearch returned 429
# Too Many Requests" (seen 2026-11-28). such a 404 is the instance's
# failure, not a post that is gone, and park_reason never parked it
_UPSTREAM_REFUSED = re.compile(
    r"<title>\s*Error:\s*([^<]{0,200}?\b(?:40[13]|429|blocked|too many requests|rate limited)\b[^<]{0,200}?)\s*</title>",
    re.I)


def rest_s(reason):
    """(seconds, kind) an instance rests after failing for `reason`, a fetch
    error or a judge's verdict; (0, kind) when the failure says nothing about
    the instance (a bucket already resting, a weltsuche bug)."""
    r = (reason or "").lower()
    if r.startswith(("resting", "internal")) or "extracting the text took" in r:
        return 0, "not the instance's fault"
    if r.startswith("network error") or "timed out" in r or "timeout" in r:
        if any(d in r for d in _TLS):
            return FRONTEND_REST_DEAD_S, "dead host"
        if any(d in r for d in _UNREACHABLE) and net.network_state()[0] == "ok":
            return FRONTEND_REST_DEAD_S, "dead host"
        return FRONTEND_REST_NETWORK_S, "network"
    if _BUSY.search(r):
        return FRONTEND_REST_BUSY_S, "busy"
    return FRONTEND_REST_S, "refused or unrelated"


def expected_tokens(url):
    """the words of the url's path that a page about it shows: path pieces
    (split at / - _ .) made of four or more letters in one case. ids are left
    out: a page shows its title, not its id, and an id is never a clean word
    (1umaxso, 2041171245027541434, instagram's DW90CiWiSim or DaVfopGlKhE).
    a url with nothing but ids gives no tokens and is not judged by them
    (found 2026-09-29: x.com/i/status/<id> parked every nitter instance, an
    instagram shortcode parked a working kittygram)."""
    pieces = re.split(r"[/_.\-]+", urlsplit(url).path)
    return {p.lower() for p in pieces
            if len(p) >= 4 and p.isalpha() and (p.islower() or p.isupper()) and p.lower() not in _STOP}


def relevant(page, tokens):
    """false when the page mentions none of the url's words: an instance that
    answers every path with its status or home page."""
    if not tokens:
        return True
    blob = f"{page.title} {page.text}".lower()
    return any(t in blob for t in tokens)


def upstream_refused(html):
    """the words with which a frontend's error page says the site behind it
    refused or paced the instance (redlib's), or None; fetch puts them in a
    failed page's error, "http 404 (Reddit blocked this request ...)"."""
    m = _UPSTREAM_REFUSED.search(html[:20000])
    return " ".join(m.group(1).split()) if m else None


def park_reason(page):
    """why the instance that gave this failed answer should rest, or None
    when the answer speaks about the post, not the instance (a 404 is what
    every instance says about a deleted post; parking them all for it would
    wall the site off). a 404 whose error names a refusal, a wall's marker
    or the site's answer to the instance (upstream_refused), is the
    instance's."""
    if page.status in (400, 404, 410) and not (page.error or "").startswith(f"http {page.status} ("):
        return None
    return page.error


def _bucket(instance):
    return f"frontend:{urlsplit(instance).hostname}"


async def park(rt, instance, reason):
    """rest the instance for as long as its failure is likely to last."""
    seconds, kind = rest_s(reason)
    if seconds:
        await rt.breakers.open(_bucket(instance), seconds, f"{kind}: {reason}"[:300])


async def ready(rt, urls):
    """the instances of `urls` that are not resting, in their order."""
    resting = {name for name, b in (await rt.breakers.all()).items() if b.open}
    return [u for u in urls if _bucket(u) not in resting]


async def _instance_list(rt):
    """libredirect's data.json and a note; ({}, reason) when it cannot be had."""
    data = await rt.cache.get(LIST_CACHE_KEY, rt.config.CACHE_TTL_S)
    if isinstance(data, dict):
        return data, ""
    host = urlsplit(LIST_URL).hostname
    try:
        resp = await rt.http.request("fetch", "GET", LIST_URL, lang="en", document=False, check=False, bucket=f"fetch:{host}")
        data = resp.json() if resp.status_code == 200 else None
    # RecursionError: json nested past python's reader, which raised out of
    # every frontend read and the reddit engine as a weltsuche bug
    except (ValueError, RecursionError) as e:
        return {}, f"the libredirect instance list is not json ({e}); only FRONTENDS_PREFERRED was tried"
    if not isinstance(data, dict):
        return {}, f"the libredirect instance list answered http {resp.status_code}; only FRONTENDS_PREFERRED was tried"
    await rt.cache.put(LIST_CACHE_KEY, data)
    return data, ""


async def instances(rt, key):
    """(instance urls to try, preferred first and resting ones left out;
    a note when the list is incomplete or nothing is left to try).
    network errors loading the list propagate to the caller."""
    data, note = await _instance_list(rt)
    entry = data.get(key)
    if data and not isinstance(entry, dict):
        note = f"libredirect lists no {key!r} frontend"
    listed = entry.get("clearnet", []) if isinstance(entry, dict) else []
    # the list is outside input: an entry that is no web address (a number,
    # an object) raised AttributeError, and a string in place of the list
    # was read letter by letter as instances
    listed = [u for u in listed if isinstance(u, str) and u.startswith(("https://", "http://"))] \
        if isinstance(listed, list) else []
    urls = [u.rstrip("/") for u in dict.fromkeys([*rt.config.FRONTENDS_PREFERRED.get(key, []), *listed])]
    left = await ready(rt, urls)
    if not left:
        why = f"all {len(urls)} {key} instances are resting after failures" if urls else f"no {key} instance is known"
        note = "; ".join(n for n in (note, why) if n)
    return left, note
