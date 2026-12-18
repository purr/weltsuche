"""http that looks like a person at a browser.

one curl_cffi session per engine (and one for page fetches), each impersonating
the same chrome build with a persistent cookie jar, an accept-language that
matches the language being searched, and a referer that says the request came
from the engine's own page. requests to one bucket (an engine, or one host for
page fetches) are spaced and jittered.

a block is not the end: a challenge page or 403 is retried at once under the
other browser profiles (IMPERSONATE_FALLBACKS: safari, firefox, chrome on
android ...), each with its own cookie jar, and only when every profile was
refused does the breaker in `state.py` rest the engine. fetch goes further
(archives, readers; see fetch.py). a 429 still means a pause: hammering a rate
limit only lengthens it.

before any of that, what a browser gets past without a person is got past
here too (`request`, every engine and api call):
- tolls (tolls.py): an interstitial a browser answers by itself (anubis,
  akamai's bm-verify, amazon's "continue shopping" button, a javascript
  cookie, a meta refresh or javascript redirect of a short page) is paid
  through the same session, and the request goes out again at once. a toll
  that is back right after its payment is a block, named.
- warm-up: a session that runs into a wall first opens the site's front
  page, as a person who lands on a wall does, keeps the cookies it is given
  there, and asks once more, before another browser profile is tried (at
  most once per session and host in WARM_UP_EVERY_S). a block it could not
  get past says that the warm-up was tried.
"""

import asyncio
import collections
import contextvars
import email.utils
import io
import ipaddress
import itertools
import json
import logging
import math
import os
import random
import re
import socket
import stringprep
import tempfile
import threading
import time
import unicodedata
import weakref
from collections import deque
from collections.abc import Callable
from contextlib import asynccontextmanager, contextmanager, nullcontext
from datetime import datetime, timezone
from http.cookiejar import Cookie
from http.cookies import CookieError, SimpleCookie
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote, urljoin, urlsplit, urlunsplit

from curl_cffi import CurlECode, CurlOpt
from curl_cffi.requests import AsyncSession, Response
from curl_cffi.requests.exceptions import ConnectionError as CurlConnectionError
from curl_cffi.requests.exceptions import DNSError, RequestException, SSLError, Timeout, TooManyRedirects

from . import jsonshape, state, tempdirs
from .jsonshape import clip
from .text import decode_html

log = logging.getLogger("weltsuche.net")


def _invalid_constant(value):
    raise ValueError(f"invalid JSON number: {value}")


class JsonResponse(Response):
    # curl_cffi auto-selects orjson when installed. its key cache can confuse fields (PYSEC-2026-4403).
    def json(self, **kwargs):
        charset = (self.charset_encoding or "utf-8").lower().replace("_", "-")
        body = self.content if charset.startswith(("utf-", "utf8", "utf16", "utf32")) else self.text
        kwargs.setdefault("parse_constant", _invalid_constant)
        return jsonshape.read(body, **kwargs)


# set by engines.run for its requests: a check=False GET that meets a clear
# wall (wall_marker) goes out again under the other browser profiles, as a
# check=True request's block does. off elsewhere: fetch rotates profiles as
# a rescue of its own, and http_request decides per call
ROTATE_ON_WALL = contextvars.ContextVar("weltsuche_rotate_on_wall", default=False)
# set by request._exchange around each hop of a login's request: the cookie
# jar the request went out with. a hop whose session has another jar by then
# (fresh_session replaced it, Http.drop_session) is refused in _hop: looked
# up by name again, later hops went out unconfined, an off-site redirect
# followed with a code in its url (review 2026-11-30). unset, a hop through
# a jar that holds a login is refused too: the login came in after the
# request was vetted without one (review 2026-12-01)
LOGIN_JAR = contextvars.ContextVar("weltsuche_login_jar", default=None)


class Progress:
    """where an engine's run stands, for the search that waits for it
    (search.py sets one in the run's context, PROGRESS): "starting", then
    "queued" while it waits for a turn of a queue (engines._take_turn, a
    request slot), "sent" from its first request on. `on_sent` is called
    once, when it goes out."""

    def __init__(self):
        self.phase = "starting"
        self.on_sent = None

    def queued(self):
        if self.phase != "sent":
            self.phase = "queued"

    def sent(self):
        if self.phase != "sent":
            self.phase = "sent"
            if self.on_sent is not None:
                self.on_sent()


PROGRESS = contextvars.ContextVar("weltsuche_progress", default=None)


def mark(phase):
    """the run's Progress (PROGRESS) moved to `phase` ("queued", "sent"),
    when the request belongs to one."""
    progress = PROGRESS.get()
    if progress is not None:
        getattr(progress, phase)()


# a connection idle this long is not used again (curl's MAXAGE_CONN, 118 s
# by default): yahoo closed its end after about a minute of silence, and the
# next search on the kept connection failed with "Connection closed
# abruptly" 131 times and rested yahoo BREAKER_NETWORK_S (log of 2026-11-27
# to 11-30)
IDLE_REUSE_S = 50

ACCEPT_LANGUAGE = {
    "en": "en-US,en;q=0.9",
    "de": "de-DE,de;q=0.9,en-US;q=0.7,en;q=0.6",
    "zh": "zh-CN,zh;q=0.9,en;q=0.6",
    "ru": "ru-RU,ru;q=0.9,en;q=0.6",
    "he": "he-IL,he;q=0.9,en;q=0.6",
    "ja": "ja-JP,ja;q=0.9,en;q=0.6",
    "ko": "ko-KR,ko;q=0.9,en;q=0.6",
    "fr": "fr-FR,fr;q=0.9,en;q=0.6",
    "es": "es-ES,es;q=0.9,en;q=0.6",
    "it": "it-IT,it;q=0.9,en;q=0.6",
    "pt": "pt-BR,pt;q=0.9,en;q=0.6",
    "ar": "ar-SA,ar;q=0.9,en;q=0.6",
    "tr": "tr-TR,tr;q=0.9,en;q=0.6",
    "pl": "pl-PL,pl;q=0.9,en;q=0.6",
    "nl": "nl-NL,nl;q=0.9,en;q=0.6",
    "uk": "uk-UA,uk;q=0.9,ru;q=0.7,en;q=0.6",
}

# amazon's automated-access notice stands in every amazon error page, its own
# not-found page too ("Looking for something? ... not a functioning page",
# linked ref=cs_404_logo and ref=cs_404_link in every store): there it is no
# wall, and a guessed asin read as "blocked" sent a search the wrong way (2026-11-29)
AMAZON_NOTICE = "api-services-support@amazon.com"
AMAZON_NOT_FOUND = "ref=cs_404_"

# phrases that mean "you are a bot, go away", lower-cased. a page containing
# one of these is a block, not a result, and the engine gets a long rest.
# STRONG markers never appear on a genuine results page, so they count at any
# page size. WEAK ones ("captcha" is a perfectly good search term) count only
# when the page is small, which a challenge page always is.
STRONG_MARKERS = (
    'id="anubis_challenge"', "/.within.website/x/cmd/anubis/", "verifying your request", "just a moment",
    "cf-chl", "cf_chl", "unusual traffic", "are you a robot", "verify you are human",
    "wappass.baidu.com", "百度安全验证", "smartcaptcha", "checking your browser",
    "please enable javascript and cookies to continue", "prove your humanity",
    # amazon: the automated-access page (http 503) and the "continue
    # shopping" interstitial it serves a session it does not know yet
    AMAZON_NOTICE, "click the button below to continue shopping",
    "klicke auf die schaltfläche unten, um mit dem einkauf fortzufahren",
    # walls a reader (r.jina.ai) brought back as text, 2026-11-24: amazon's
    # checkpoint page, cloudflare's managed challenge, zeit.de's block page
    'please click the "continue shopping" button', "performing security verification",
    "verifies you are not a bot", "ihre anfrage wurde blockiert",
)
WEAK_MARKERS = ("captcha", "access denied")
# script and style contents, dropped before the weak markers are looked for
_SCRIPTS = re.compile(r"<(script|style)\b.*?</\1\s*>", re.S)

# the bot-wall vendors and the response headers that give them away, read
# 2026-10-30 in each vendor's docs or in answers quoted from it. a "wall"
# header comes only with a challenge, so it makes an answer a wall whatever
# its status (aws waf's challenge is a 202, its captcha a 405). datadome's
# x-dd-b counts on an error status only: its integrations may pass it on with
# an allowed page (unsure, not seen). a "front" header comes with every answer
# through the vendor: it names who refused, never makes a wall by itself, and
# says nothing about a 503 (cloudflare's own 5xx pages are the origin's
# trouble). sources:
#   cloudflare  cf-mitigated: challenge on every challenge page, cf-ray on every
#               answer (developers.cloudflare.com: cloudflare-challenges/
#               challenge-types/challenge-pages/detect-response,
#               fundamentals/reference/http-headers)
#   aws waf     x-amzn-waf-action: challenge (202) or captcha (405)
#               (docs.aws.amazon.com/waf/latest/developerguide/
#               waf-captcha-and-challenge-actions.html)
#   datadome    x-dd-b on a challenge (docs.datadome.co/docs/sdk-android),
#               x-datadome: protected (docs.datadome.co/reference/validate-request)
#   akamai      server: AkamaiGHost on its 403 "access denied" page (answers
#               quoted in github.com/timdorr/tesla-api/discussions/501 and
#               forum reports; no akamai doc found)
#   sucuri      x-sucuri-id and server: Sucuri/Cloudproxy on every answer
#               (docs.sucuri.net, website-firewall/troubleshooting/
#               investigating-cache-headers)
#   imperva     x-iinfo on every answer (thales' imperva docs, caching settings)
# (vendor, header, a value it must contain or "" for any, what it proves)
VENDOR_HEADERS = (
    ("cloudflare", "cf-mitigated", "challenge", "wall"),
    ("aws waf", "x-amzn-waf-action", "", "wall"),
    ("datadome", "x-dd-b", "", "error wall"),
    ("cloudflare", "cf-ray", "", "front"),
    ("datadome", "x-datadome", "", "front"),
    ("akamai", "server", "akamaighost", "front"),
    ("sucuri", "x-sucuri-id", "", "front"),
    ("imperva", "x-iinfo", "", "front"),
)

# a browser follows this many redirects before giving up; so does `navigate`
MAX_REDIRECTS = 8
REDIRECTS = (301, 302, 303, 307, 308)

# the ports every browser refuses to send http to (the fetch standard's "bad
# port" list): smtp, ssh, irc and the like. a request body there is another
# protocol's command, and a page must not get one sent through weltsuche.
# refused on every hop (Http._hop): checked on the first url only, a
# redirect to :25 was followed (2026-11-24)
BAD_PORTS = frozenset((
    0, 1, 7, 9, 11, 13, 15, 17, 19, 20, 21, 22, 23, 25, 37, 42, 43, 53, 69, 77, 79, 87, 95, 101, 102, 103, 104,
    109, 110, 111, 113, 115, 117, 119, 123, 135, 137, 139, 143, 161, 179, 389, 427, 465, 512, 513, 514, 515, 526,
    530, 531, 532, 540, 548, 554, 556, 563, 587, 601, 636, 989, 990, 993, 995, 1719, 1720, 1723, 2049, 3659,
    4045, 4190, 5060, 5061, 6000, 6566, 6665, 6666, 6667, 6668, 6669, 6679, 6697, 10080,
))
# what a browser does not carry on to another origin on a redirect: the
# credentials meant for the first one (github's token rides in
# authorization), and a Host header naming it. the api keys some engines
# send in headers of their own (semantic scholar's x-api-key, marginalia's
# api-key) are such credentials too (review 2026-11-30)
CROSS_ORIGIN_DROPS = frozenset(("authorization", "proxy-authorization", "cookie", "host", "x-api-key", "api-key"))
# what a browser drops with the body when a redirect turns a POST into a GET
BODY_HEADERS = frozenset(("content-type", "content-encoding", "content-language", "content-location", "origin"))

# hosts whose vetted addresses stay pinned (curl RESOLVE), the most recent
# ones. every request hands curl the whole list, which grew by one line per
# host a process ever read (found in audit 2026-10-12)
MAX_PINS = 256

# names asked over dns-over-https first; any other name is asked there only
# when the system's resolver cannot find it. the modules that read them add
# them (fetch adds archive.today's). archive.ph was NXDOMAIN through two resolvers, 9.9.9.9
# among them, while 1.1.1.1 and 8.8.8.8 answered (2026-11-24, gap 2 of
# docs/landscape.md): archive.today's name servers answer resolvers that send
# no edns client subnet badly. dns.google's json api answered archive.ph in
# 0.09 s, and a request pinned to that address (RESOLVE) got archive.ph's front
# page under its own sni and host name (seen 2026-11-28). a name stands for its
# subdomains too: the system's resolver timed out after 11 s or
# answered servfail on names served from china (so.csdn.net, www.sov2ex.com,
# www.baidu.com) while dns.google answered each in 0.5 s (2026-11-30), and the
# engines that search there add their domains. gitee.com and weibo.com failed
# the same way (11 s, gaierror, 2026-11-30) and are read by several modules
# (repo, projects, sites, the gitee site engine), so they are named here. a
# listed name asks dns.google first: the system resolver's 11 s before every
# such lookup were the slowest step of a csdn or baidu search
DOH_NAMES = {"gitee.com", "weibo.com"}
# dns-over-https json apis, asked in turn until one answers: dns.google,
# cloudflare and adguard answered www.ozon.ru there; quad9's json port 5053
# timed out from here (2026-11-30)
DOH_URLS = ("https://dns.google/resolve", "https://cloudflare-dns.com/dns-query", "https://dns.adguard-dns.com/resolve")
DOH_TIMEOUT_S = 5.0
# host -> the resolver whose answer its last lookup took, for a reply to name
FOUND_OVER_DOH = {}


def _asks_doh(name):
    """whether `name` or a domain above it is in DOH_NAMES."""
    labels = name.split(".")
    return any(".".join(labels[i:]) in DOH_NAMES for i in range(len(labels)))


# a doh answer kept this long at most (its ttl when shorter): every hop of a
# listed host asked again, two queries over a new tls session each time
DOH_CACHE_S = 300
# names never sent to a public resolver: a local network's own (review 2026-12-01)
_LOCAL_SUFFIXES = (".local", ".lan", ".internal", ".home.arpa", ".localdomain", ".intranet", ".corp")
_doh_cache = {}


async def _doh_addresses(host):
    """(the A and AAAA addresses of `host`, the resolver's host) from the
    first of DOH_URLS that gives a final answer (NOERROR or NXDOMAIN); ([], "")
    when none names an address or none answers within DOH_TIMEOUT_S, which
    is logged. a single-label or local-network name is never asked."""
    if "." not in host or host.endswith(_LOCAL_SUFFIXES):
        return [], ""
    kept = _doh_cache.get(host)
    if kept and kept[0] > time.monotonic():
        return kept[1], kept[2]
    # no proxy from the environment, as Http.session (security review 2026-12-01)
    async with AsyncSession(impersonate="chrome", trust_env=False, response_class=JsonResponse) as s:
        for url in DOH_URLS:
            try:
                answers = await asyncio.gather(*(s.get(url, params={"name": host, "type": kind}, timeout=DOH_TIMEOUT_S,
                                                       headers={"accept": "application/dns-json"})
                                                 for kind in ("A", "AAAA")))
                parsed = [r.json() for r in answers]
                # a servfail (2) or refusal is this resolver's, not the name's: the next may answer
                # (review 2026-12-01)
                if any(a.get("Status") not in (0, 3) for a in parsed):
                    log.info("net: %s over dns-over-https (%s): status %s", host, url,
                             [a.get("Status") for a in parsed])
                    continue
                found, ttls = [], []
                for answer, number, version in zip(parsed, (1, 28), (4, 6)):
                    for record in answer.get("Answer") or []:
                        if isinstance(record, dict) and record.get("type") == number:
                            # a data field that is no address of its type is left out: it ended the
                            # resolve with a ValueError out of vet_ip (security review 2026-12-01)
                            try:
                                if ipaddress.ip_address(str(record.get("data"))).version != version:
                                    continue
                            except ValueError:
                                continue
                            found.append(record["data"])
                            ttls.append(int(record.get("TTL") or DOH_CACHE_S))
            except (RequestException, ValueError, AttributeError, KeyError, TypeError) as e:
                # the next resolver may answer; none leaves the system resolver's failure to stand
                log.info("net: %s over dns-over-https (%s): %s", host, url, e)
                continue
            resolver = urlsplit(url).hostname or url
            _doh_cache[host] = (time.monotonic() + min([DOH_CACHE_S, *ttls]), found, resolver)
            return found, resolver
    return [], ""

# tolls paid for one request at most (a meta refresh to an anubis page to
# the page, say); a fourth in a row is a block
MAX_TOLLS = 3
# an answer longer than this is never read for a toll: toll pages are a few
# kilobytes (tolls.MAX_CHARS), and decoding a big download to look is waste
TOLL_MAX_BYTES = 256_000
# google's consent page is read for its toll up to this size, as fetch reads
# its gates: the page is 650 to 880 kb (2026-11-27/28), so under
# TOLL_MAX_BYTES no request through Http ever answered it
GATE_MAX_BYTES = 1_000_000
# a warm-up reads at most this much of a front page: its cookies come with
# the headers, the body only matters for a toll on the front page itself
WARM_MAX_BYTES = 3_000_000

# a Set-Cookie Expires is an absolute time on the server's clock. chrome
# shifts it by the difference between the server's clock (the Date header)
# and the local one; curl does not, so when the local clock runs ahead, a
# cookie meant to live 30 minutes arrives already expired and curl drops it.
# seen 2026-09-29: with a local clock an hour ahead, startpage's anubis
# verification cookie vanished on arrival, and every toll payment failed with
# "cookies appear to be disabled" (http 500), parking startpage for an hour.
SKEW_TOLERANCE_S = 60

# a session cookie (no expiry) lives as long as the browser that holds it. in
# a cookie file, which every later process reads, it is kept this long after
# it was set, not for ever (review 2026-11-24: a toll's session cookie was
# reloaded by every process after it)
SESSION_COOKIE_KEEP_S = 12 * 3600


class Blocked(Exception):
    """the engine served a challenge or refused us. rest for BREAKER_BLOCK_S."""


class RateLimited(Exception):
    """429 or an equivalent. rest for retry-after or BREAKER_RATE_LIMIT_S."""

    def __init__(self, message, retry_after=None):
        super().__init__(message)
        self.retry_after = retry_after


class Unavailable(RateLimited):
    """a server error (5xx): says nothing about this client. a short rest,
    as the server asks (Retry-After) or for BREAKER_NETWORK_S."""


class Rejected(Exception):
    """a 4xx other than 403 and 429 (400, 404, 414, 422, ...): the request,
    usually the query, was refused. no rest: the next query may be fine.
    `status`: the http status."""

    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


class Resting(Exception):
    """the bucket's breaker opened while this request waited for its slot (a
    sibling request of the same search was refused). not a new failure: the
    request is not sent into a block that is already known. `left`: seconds
    of rest left."""

    def __init__(self, message, left=None):
        super().__init__(message)
        self.left = left


class UnsafeUrl(Exception):
    """the url leads off the public web: another scheme, this machine, the
    local network. a fetched page can ask the model to fetch something, and
    `file://` or `http://192.168.1.1/` must not be something it can ask for."""


class JarBusy(Exception):
    """a login put into a session (Http.import_cookies) while one of its
    requests is out: refused, nothing imported."""


class OffLogin(UnsafeUrl):
    """a request of a session that holds a login (Http.logins) to a host of
    none of the login's sites: refused before anything is sent."""


class TooLarge(Exception):
    """an answer longer than its request's max_bytes: not read past it, and
    nothing of it kept."""


def ascii_url(url):
    """`url` as a browser sends it in a referer: a url with non-ascii
    characters gets its idn host in punycode, the rest percent-encoded
    (escapes already there kept), and loses its login and fragment."""
    # a referer with a cyrillic reddit path raised UnicodeEncodeError in curl_cffi's
    # latin-1 header encoding, and the read fell to a frontend (eval 2026-12-06)
    if url.isascii():
        return url
    parts = urlsplit(url)
    netloc = (parts.hostname or "").encode("idna").decode("ascii") + (f":{parts.port}" if parts.port else "")
    safe = "/:?[]@!$&'()*+,;=%~"
    return urlunsplit((parts.scheme, netloc, quote(parts.path, safe), quote(parts.query, safe), ""))


def accept_language(lang):
    """the Accept-Language header for a language code, of letters and
    hyphens only: the model passes `lang`, and three characters of it, a
    line break among them, reached the header as they were (found in review
    2026-10-30); no header is the model's to write."""
    lang = re.sub(r"[^a-z-]", "", (lang or "").lower()) or "en"
    return ACCEPT_LANGUAGE.get(lang, f"{lang},en;q=0.7")


_CURL_NOISE = re.compile(r"^Failed to perform, |curl: \(\d+\) |\s*See https://curl\.se/\S+ first for more details\.?")


def describe(e):
    """an exception as one short line for a reply: curl_cffi's boilerplate
    ("Failed to perform, curl: (28) ... See https://curl.se/... for more
    details") is dropped, it was most of every network error the model was
    shown, and "curl" meant nothing to it (weak-model trial 2026-10-30)."""
    return f"{type(e).__name__}: {_CURL_NOISE.sub('', str(e))}"


# the most of an unexpected exception's message a reply shows; the log keeps it whole
BUG_SAID_CHARS = 500


def bug(e, lead="internal"):
    """an exception no code path expected, as a reply or a note names it:
    `lead`, its type and its message on one line (the type alone when it
    has none, as a bare TimeoutError), and that it is a weltsuche bug whose
    traceback the caller wrote to the log. the notes and errors of engines,
    search, suggest and the dork tools lead with "internal error,"."""
    said = " ".join(_CURL_NOISE.sub("", str(e)).split())
    said = f": {clip(said, BUG_SAID_CHARS)}" if said else ""
    return f"{lead} {type(e).__name__}{said} (a weltsuche bug; the traceback is in weltsuche.log in the data folder)"


# -- network health -----------------------------------------------------------
#
# whether this machine's network looks down, read from the requests weltsuche
# sends anyway, never by asking a third party. a request either got an http
# answer (any status), or failed at network level: its name did not resolve,
# no connection could be made, or nothing came back within TIMEOUT_S. the
# rule (network_state): when at least NETWORK_MIN_HOSTS distinct hosts failed
# at network level within the last NETWORK_WINDOW_S seconds, in requests
# that started after the last answer arrived, the network looks down:
# "dns_down" when every one of them failed to resolve, "offline" when any
# failed to connect or timed out. a host that answers clears it at once. a
# request counts by when it started, not when it failed: counted by its end,
# three slow pages of one fetch call read as "offline" though a fourth had
# just loaded (found in review 2026-10-30). dns failures while other hosts
# answer are read as those hosts' trouble (a typo, a dead domain), never as
# this machine's dns: the two cannot be told apart without asking a third
# party. the evidence line counts the hosts and never names them: a host
# name is whatever a page or a model wrote (found in review 2026-10-30: a
# page planted text there through three made-up host names). requests made
# inside the browser (camoufox) are not counted.
NETWORK_WINDOW_S = 60
NETWORK_MIN_HOSTS = 3
_DOWN = {"dns_down": "could not be resolved", "offline": "could not be reached"}


# what curl says when a kept connection was closed by the other end: no
# answer at all, or the connection dropped while sending or reading
_DROPPED = (CurlECode.GOT_NOTHING, CurlECode.SEND_ERROR, CurlECode.RECV_ERROR)


def dropped_connection(e):
    """whether the request failed because its connection was closed under
    it ("Connection closed abruptly", an empty reply), not because the host
    is unreachable, its name unknown or its tls refused."""
    if not isinstance(e, CurlConnectionError) or isinstance(e, (DNSError, SSLError, Timeout)):
        return False
    return getattr(e, "code", None) in _DROPPED or "closed abruptly" in str(e).lower()


def network_kind(e):
    """"dns", "connect" or "timeout" for a request exception that means no
    answer came back at all; None for any other (a tls failure, a reset
    after connecting: the host was reached, or nothing was sent)."""
    if isinstance(e, DNSError):
        return "dns"
    if isinstance(e, Timeout):
        return "timeout"
    if isinstance(e, RequestException) and e.code == CurlECode.COULDNT_CONNECT:
        return "connect"
    return None


class Health:
    """the recent outcomes of this process's requests, by host."""

    def __init__(self):
        # (monotonic time it ended, its start's turn, its end's turn, host,
        # network_kind or None for an answer), oldest first. the turns order
        # starts and ends: the clock does not, windows' monotonic clock
        # ticks every 15.6 ms, and a whole fetch of stand-ins fits in one
        self._events = deque()
        self._turns = itertools.count()

    def start(self):
        """the turn of a request starting now, for `note`."""
        return next(self._turns)

    def note(self, url, kind, started=None):
        """how the request to `url` whose start took the turn `started`
        (now when None) ended: an answer (`kind` None) or a network_kind."""
        now, ended = time.monotonic(), next(self._turns)
        self._events.append((now, ended if started is None else started, ended,
                             (urlsplit(url).hostname or "").lower(), kind))
        while self._events[0][0] < now - NETWORK_WINDOW_S:
            self._events.popleft()

    def state(self):
        """(state, one line of evidence): "offline" or "dns_down" by the rule
        above, "ok" when a host answered within the window, "unknown" when
        nothing in it tells."""
        recent = [e for e in self._events if e[0] >= time.monotonic() - NETWORK_WINDOW_S]
        answers = [ended for _, _, ended, _, kind in recent if kind is None]
        last_answer = max(answers, default=-1)
        failed = {}
        for _, started, _, host, kind in recent:
            if kind is not None and started > last_answer:
                failed[host] = kind
        if len(failed) >= NETWORK_MIN_HOSTS:
            state = "dns_down" if all(kind == "dns" for kind in failed.values()) else "offline"
            # what was seen, never "this machine's dns looks down": three
            # names that do not exist read the same (review 2026-10-31)
            return state, (f"{len(failed)} hosts {_DOWN[state]} in the last {NETWORK_WINDOW_S} s "
                           f"and no host answered since")
        if answers:
            hosts = {host for _, _, _, host, kind in recent if kind is None}
            return "ok", f"{len(hosts)} hosts answered in the last {NETWORK_WINDOW_S} s"
        if failed:
            return "unknown", (f"{len(failed)} hosts failed at network level in the last {NETWORK_WINDOW_S} s "
                               f"and none answered: too few to tell")
        return "unknown", f"no request in the last {NETWORK_WINDOW_S} s to judge by"


# one per process: the network is this machine's, whichever session or Http
# instance sent the request
HEALTH = Health()


def network_state():
    """(state, evidence) of this machine's network as this process's requests
    found it: "ok", "offline", "dns_down" or "unknown", and one line saying
    why (see Health.state)."""
    return HEALTH.state()


@contextmanager
def _noted(url):
    """note in HEALTH how the request to `url` inside the block ended: an
    answer, or a failure at network level; other failures say neither."""
    started = HEALTH.start()
    try:
        yield
    except RequestException as e:
        kind = network_kind(e)
        if kind:
            HEALTH.note(url, kind, started)
        raise
    HEALTH.note(url, None, started)


def retry_after_s(value):
    """seconds a Retry-After header asks to wait (delay-seconds or an
    http-date), None when there is none or it cannot be read."""
    value = (value or "").strip()
    if value.isascii() and value.isdigit():
        # isdigit alone took "²", and int() refuses past 4300 digits: both raised for every 429 (2026-11-24)
        return int(value) if len(value) <= 9 else None
    if not value:
        return None
    try:
        return max(0, int(email.utils.parsedate_to_datetime(value).timestamp() - time.time()))
    except (TypeError, ValueError):
        return None  # an unreadable date: the caller's own rest applies


# -- api quotas ---------------------------------------------------------------
#
# what an answer's rate-limit headers say is left of its quota, and when it
# comes back. the shapes read (2026-11-28):
#   RateLimit: "default";a=0;w=50;c=1   draft-ietf-httpapi-ratelimit-headers-12
#                (2026-11-20): a available, w the seconds within which no
#                more may be used, c the request's cost
#   RateLimit: "api";r=0;t=55           drafts -07 to -09, as hugging face
#                sends it: r left, t seconds to the reset (huggingface_hub
#                issue 3553)
#   RateLimit-Policy: "api";q=500;w=300 the quota and its window: the reset
#                when no other header names one
#   RateLimit-Remaining, RateLimit-Reset  the drafts before -07 (seconds);
#                gitlab (a unix time, docs.gitlab.com "user and ip rate limits")
#   X-RateLimit-Remaining, -Reset       github (a unix time), openalex
#                (credits, seconds to midnight utc, X-RateLimit-Credits-Used
#                the request's cost; engines/openalex.py), reddit (remaining
#                as "596.0", seconds; reddit's data api wiki)
#   X-RateLimit-Retry-After             core (an iso time, papers.py, seen 2026-11-25)
#   X-Discogs-Ratelimit-Remaining       discogs: a moving minute, no reset
#                (discogs.com/developers)
# a reset of 10**9 or more is a unix time (2001 on) on the server's clock,
# the answer's Date; a smaller one is seconds from now.

# the start of a breaker's reason when a quota rests it (Http._rest_on_quota)
QUOTA_SPENT = "quota spent: "
# the rest of a spent quota whose headers name no reset and no window: the
# minute core and discogs count in
QUOTA_WINDOW_S = 60
# a rate-limit header longer than this is read no further
QUOTA_HEADER_MAX_CHARS = 512
_EPOCH = 10 ** 9
# jina's x-ratelimit-reset is a unix time in milliseconds: read as seconds, its rest said "reset in
# 1794360931735s" (2026-12-01)
_EPOCH_MS = 10 ** 12
_QUOTA_NUMBER = re.compile(r"\d{1,15}(?:\.\d{1,9})?")
_QUOTA_PARAM = re.compile(r";\s*([a-z]+)\s*=\s*(\d{1,15})")
# (the header of what is left, the headers of its reset, the header of the request's cost)
_QUOTA_HEADERS = (
    ("ratelimit-remaining", ("ratelimit-reset",), None),
    ("x-ratelimit-remaining", ("x-ratelimit-reset", "x-ratelimit-retry-after"), "x-ratelimit-credits-used"),
    ("x-discogs-ratelimit-remaining", (), None),
)


class Quota(collections.namedtuple("Quota", "header remaining cost reset_s")):
    """what one rate-limit header says: `remaining` in the api's units,
    `cost` of the request that drew the answer (None when unsaid), seconds
    until the quota is back (`reset_s`, None when unsaid)."""

    @property
    def spent(self):
        # a request that cost nothing (an openalex lookup) is never refused for the credits
        return self.remaining < self.cost if self.cost is not None else self.remaining <= 0


def _quota_number(value):
    value = (value or "").strip()
    return float(value) if _QUOTA_NUMBER.fullmatch(value) else None


def _reset_s(value, now):
    """the seconds until the moment a reset header names: seconds from
    now, a unix time, an iso time or an http date; None when it names
    none that can be read."""
    value = (value or "").strip()
    number = _quota_number(value)
    if number is not None:
        if number >= _EPOCH_MS:
            return number / 1000 - now
        return number - now if number >= _EPOCH else number
    if not value:
        return None
    try:
        when = datetime.fromisoformat(value)
    except ValueError:
        return retry_after_s(value)  # an http date, or nothing readable
    return (when if when.tzinfo else when.replace(tzinfo=timezone.utc)).timestamp() - now


def quota(headers):
    """the Quota an answer's rate-limit headers name (the shapes above),
    the spent one or the tightest when they name several; None when they
    name none."""
    def get(name):
        return (headers.get(name) or "")[:QUOTA_HEADER_MAX_CHARS] if name else ""

    try:
        # reset times are on the server's clock
        now = email.utils.parsedate_to_datetime(get("date")).timestamp()
    except (TypeError, ValueError):
        now = time.time()
    policy = [dict(_QUOTA_PARAM.findall(item.lower())) for item in get("ratelimit-policy").split(",")]
    window = next((float(p["w"]) for p in policy if "w" in p), None)
    found = []
    for item in get("ratelimit").split(","):
        p = dict(_QUOTA_PARAM.findall(item.lower()))
        left = p.get("a", p.get("r"))
        if left is not None:
            reset = p.get("w") if "a" in p else p.get("t")
            found.append(Quota("RateLimit", float(left), float(p["c"]) if "c" in p else None,
                               float(reset) if reset is not None else window))
    for left_name, reset_names, cost_name in _QUOTA_HEADERS:
        left = _quota_number(get(left_name))
        if left is not None:
            reset = next((r for r in (_reset_s(get(n), now) for n in reset_names) if r is not None), window)
            found.append(Quota(left_name, left, _quota_number(get(cost_name)), reset))
    return min([q for q in found if q.spent] or found, key=lambda q: q.remaining, default=None)


def quota_rest(headers):
    """(seconds, what) when the quota an answer's headers name is spent:
    none left, or less than the request it answered cost. the seconds until
    its reset (QUOTA_WINDOW_S when no header names one); None while some is
    left, the reset has come, or no header names a quota."""
    q = quota(headers)
    if q is None or not q.spent:
        return None
    seconds = QUOTA_WINDOW_S if q.reset_s is None else q.reset_s
    if seconds <= 0:
        return None
    cost = f" (a request costs {q.cost:g})" if q.cost else ""
    return seconds, f"{q.header} {q.remaining:g}{cost}, reset in {seconds:.0f}s"


def challenge_marker(status, url, text, query="", headers=None):
    """the marker that makes this page a refusal, or None for a real page:
    a challenge url, a refusal phrase, a vendor's wall header (wall_header),
    or a bare "http 403". pure, so a saved page can be tested without a
    response object.

    a phrase the query itself contains is skipped: a search for "captcha
    solver" returns a page full of the word captcha because it quotes the
    query back, and parking the engine an hour for that would be wrong.

    the phrases and headers come before the 403: checked after it, a
    cloudflare, datadome or akamai wall read as a bare "http 403", and a 503
    challenge with no phrase known here as a busy server (found in research
    2026-10-30).
    """
    url = (url or "").lower()
    # yandex's captcha is a redirect to /showcaptcha, so the url is checked;
    # the word is not a text marker: every mediawiki page (wikipedia,
    # wiktionary) carries "wgConfirmEditForceShowCaptcha" in its config, and
    # a short one (a stub, a redirect page) was blocked as a bot wall for it
    # (found 2026-10-05)
    # startpage's captcha is a redirect to /sp/captcha: read as a wall, its
    # search goes out under the other profiles (2026-11-30)
    if "showcaptcha" in url or "wappass.baidu.com" in url or "/sorry/" in url or "startpage.com/sp/captcha" in url:
        return "challenge redirect"
    # typographic quotes as plain ones: amazon's page says “continue shopping”
    head = (text or "")[:20000].lower().replace("“", '"').replace("”", '"').replace("’", "'")
    q = (query or "").lower()
    # amazon's own not-found page carries its notice too (AMAZON_NOT_FOUND)
    not_found = status == 404 and AMAZON_NOT_FOUND in head
    for marker in STRONG_MARKERS:
        if marker in head and marker not in q and not (not_found and marker == AMAZON_NOTICE):
            return marker
    if len(head) < 12000:
        # weak markers are words a wall shows. a script's config or a captcha
        # widget's site key is not a wall: "wgConfirmEditForceShowCaptcha"
        # sits in every mediawiki page's config (found 2026-10-05)
        shown = _SCRIPTS.sub(" ", head)
        for marker in WEAK_MARKERS:
            if marker in shown and marker not in q:
                return marker
    header = wall_header(status, headers)
    if header:
        return header
    if status == 403:
        return "http 403"
    return None


def _vendor_header(headers, kinds):
    """(vendor, "header: value") of the first VENDOR_HEADERS entry of one of
    `kinds` that `headers` carry, or None."""
    for vendor, name, value, kind in VENDOR_HEADERS:
        got = (headers or {}).get(name) if kind in kinds else None
        if got and value in got.lower():
            return vendor, f"{name}: {got[:40]}"
    return None


def wall_header(status, headers):
    """"header: value" of a vendor header that makes this answer a wall
    (see VENDOR_HEADERS), or None."""
    found = _vendor_header(headers, ("wall", "error wall") if status >= 400 else ("wall",))
    return found[1] if found else None


def wall_vendor(headers):
    """the vendor whose wall an answer with these headers is, "" when they
    name none."""
    found = _vendor_header(headers, ("wall", "error wall", "front"))
    return found[0] if found else ""


def wall_error(status, marker, headers):
    """the message of an answer that is a bot wall: whose wall, when the
    headers name the vendor, and what gave it away. a 403 read as a bare
    "http 403" and a 503 challenge as "the server is busy, worth a retry
    later", which invited retries into the same wall (found in research
    2026-10-30)."""
    vendor = wall_vendor(headers)
    seen = f"http {status}" + (f", {marker!r}" if marker != f"http {status}" else "")
    who = f"{vendor}'s bot wall" if vendor else "a bot wall" if marker != "http 403" else "the site"
    return f"blocked by {who} ({seen})"


def classify(resp, query="", markers=True):
    """raise Blocked, RateLimited, Unavailable or Rejected when a response is
    not a real answer. `markers=False` judges by status and url only: a
    results page that parsed into hits is an answer, whatever phrase a
    snippet on it contains.

    only a challenge, a captcha or a 403 is a block (an hour's rest). a 5xx
    is the server's trouble and a 4xx the request's: both used to park the
    engine for an hour as "blocked", which told the model a passing fault
    was a refusal (found in review 2026-10-03)."""
    status = resp.status_code
    where = brief_url(resp.url)
    if status == 429:
        raise RateLimited(f"http 429 from {where}", retry_after_s(resp.headers.get("retry-after")))
    # an error page is no results page: its text is judged whatever
    # `markers` says (amazon's 503 is a bot wall, not a server fault)
    marker = challenge_marker(status, str(resp.url), resp.text if markers or status >= 400 else "", query,
                              resp.headers)
    if marker:
        # what was done to get this answer (a warm-up, tolls paid) belongs in
        # the verdict: "blocked" alone would hide that it was tried
        done = "; ".join(getattr(resp, "weltsuche_notes", ()))
        vendor = wall_vendor(resp.headers)
        raise Blocked(f"{vendor + ' ' if vendor else ''}challenge page from {where} ({marker})"
                      + (f"; {done}" if done else ""))
    if status == 202:
        # no search answers a get with 202. duckduckgo's "anomaly" page asks
        # for a pause; aws waf's challenge is a 202 too, which is why this
        # comes after the wall check: checked first, it read as a 600 s rate
        # limit instead of a named wall (review 2026-10-30)
        what = " (anomaly page)" if "duckduckgo" in (urlsplit(str(resp.url)).hostname or "") else ""
        raise RateLimited(f"http 202{what} from {where}")
    if status >= 500:
        raise Unavailable(f"http {status} from {where}", retry_after_s(resp.headers.get("retry-after")))
    if status >= 400:
        raise Rejected(f"http {status} from {where}", status)


def brief_url(url, n=120):
    """`url` as scheme://host/path for a message: the query of a challenge
    redirect says nothing the model can act on, and yandex's showcaptcha
    carried about 1,300 characters of it into every note (2026-11-24)."""
    url = str(url)
    p = urlsplit(url)
    out = f"{p.scheme}://{p.netloc}{p.path}" if p.scheme and p.netloc else url
    return out if len(out) <= n else out[: n - 1] + "…"


def _html_type(resp):
    """whether `resp` declares html (or nothing): the only answers a wall or
    a toll page comes as."""
    ctype = (resp.headers.get("content-type") or "").split(";")[0].strip().lower()
    return not ctype or "html" in ctype


# a wall is a few kilobytes; a results page or an article is far more
WALL_MAX_BYTES = 20000


def wall_marker(resp, query=""):
    """the marker that makes `resp` a bot wall a warm-up may get past, or
    None. stricter than classify, since it judges answers whose caller reads
    them itself (check=False): a 403, a challenge redirect, or a refusal
    phrase on a page as small as a wall (WALL_MAX_BYTES), never a phrase in
    a full results page."""
    small = _html_type(resp) and len(resp.content or b"") <= WALL_MAX_BYTES
    return challenge_marker(resp.status_code, str(resp.url), resp.text if small else "", query, resp.headers)


def toll_html(resp):
    """the text of `resp` when it may be a toll page (html or undeclared, not
    over TOLL_MAX_BYTES, on google's consent host not over GATE_MAX_BYTES),
    else "". a Refresh header goes in front as the meta tag it stands for, so
    detect and pay see it as a browser does."""
    from . import tolls  # tolls imports net; imported here, on first use
    if not _html_type(resp):
        return ""
    size = len(resp.content or b"")
    if not size or size > (GATE_MAX_BYTES if tolls.consent_host(str(resp.url)) else TOLL_MAX_BYTES):
        return ""
    return tolls.with_refresh(resp.text, resp.headers.get("refresh"))


def _note(resp, text):
    """remember on a response what was done to get it (a warm-up, tolls
    paid), for the verdict classify gives on it."""
    try:
        resp.weltsuche_notes = [*getattr(resp, "weltsuche_notes", ()), text]
    except AttributeError:
        pass  # a response object that takes no attributes: only the note is lost


def _origin(url):
    """the front page of `url`'s site, or None for a url without a host."""
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}/" if parts.scheme and parts.netloc else None


def _origin_key(url):
    # the netloc as written, not .port: a redirect to port 99999 raised
    # ValueError there (found in review 2026-10-30). "a.example" and
    # "a.example:443" count as two origins, which only drops more headers
    parts = urlsplit(url)
    return parts.scheme.lower(), parts.netloc.lower()


def _page_key(url):
    p = urlsplit(url)
    return p.scheme.lower(), p.netloc.lower(), p.path or "/", p.query


def _htmlish(ctype):
    """navigate's `readable` for a warm-up: html, xml or undeclared."""
    return not ctype or "html" in ctype or "xml" in ctype


def clock_skew(resp):
    """local clock minus the server's, in seconds; 0 without a usable Date."""
    date = resp.headers.get("date")
    if not date:
        return 0.0
    try:
        return time.time() - email.utils.parsedate_to_datetime(date).timestamp()
    except (TypeError, ValueError):
        # a malformed Date header: no correction, which is what curl does anyway
        return 0.0


def _site_of(host):
    """the registrable domain of `host` (browser.site_of, which holds the
    public suffix list)."""
    from .browser import site_of  # browser imports net; imported here, on first use
    return site_of(host)


def cookie_domain_ok(host, domain):
    """whether a cookie with the Domain attribute `domain` (no leading dot)
    may be kept from `host`, as a browser judges it: the host is the domain
    or under it, and the domain is no wider than the host's registrable
    domain (no public suffix: com, co.uk, github.io)."""
    if host != domain and not host.endswith("." + domain):
        return False
    site = _site_of(host)
    return domain == site or domain.endswith("." + site)


def restore_skewed_cookies(jar, resp):
    """put back the cookies curl dropped as expired only because the local
    clock disagrees with the server's, with their lifetime counted from now.
    returns how many were restored. see SKEW_TOLERANCE_S. only cookies a
    browser would keep from that host (cookie_domain_ok) and that curl did
    drop: any fetched page's Set-Cookie with Domain=reddit.com and a skewed
    Date was put into the fetch jar, and sent to reddit (review 2026-11-24)."""
    skew = clock_skew(resp)
    if abs(skew) < SKEW_TOLERANCE_S:
        return 0
    now = time.time()
    host = (urlsplit(str(resp.url)).hostname or "").lower()
    held = {(c.domain, c.path, c.name) for c in jar}
    restored = 0
    for raw in resp.headers.get_list("set-cookie"):
        morsels = SimpleCookie()
        try:
            morsels.load(raw)
        except CookieError:
            # curl_cffi's own parser skips such a header the same way; curl
            # did not store it either, so there is nothing to restore
            continue
        for name, m in morsels.items():
            if m["max-age"] or not m["expires"]:
                continue  # a relative lifetime or a session cookie needs no correction
            try:
                expires = email.utils.parsedate_to_datetime(m["expires"]).timestamp() + skew
            except (TypeError, ValueError):
                continue  # an unreadable date: curl kept or dropped it on its own terms
            if expires <= now:
                continue  # expired on the server's clock too: a deletion, honour it
            named = m["domain"].lower().lstrip(".")
            if named and not cookie_domain_ok(host, named):
                continue  # another site's cookie, or a public suffix's: a browser refuses it, curl did too
            domain = "." + named if named else host
            path = m["path"] or "/"
            if (domain, path, name) in held:
                continue  # curl kept it: nothing to restore
            jar.set_cookie(Cookie(
                version=0, name=name, value=m.value, port=None, port_specified=False,
                domain=domain, domain_specified=bool(named), domain_initial_dot=domain.startswith("."),
                path=path, path_specified=True, secure=bool(m["secure"]),
                expires=int(expires), discard=False, comment=None, comment_url=None, rest={},
            ))
            restored += 1
    if restored:
        log.debug("cookies: restored %d from %s, local clock %+.0fs off the server's", restored, host, skew)
    return restored


_NAT64 = ipaddress.ip_network("64:ff9b::/96")


def _carried_ipv4(addr):
    """the ipv4 address an ipv6 one carries: ipv4-mapped ::ffff:a.b.c.d,
    ipv4-compatible ::a.b.c.d, nat64's 64:ff9b::/96 and 6to4's 2002::/16.
    ipaddress calls the last three global, and [::127.0.0.1] passed vetting
    while curl tried to connect (2026-11-24)."""
    if not isinstance(addr, ipaddress.IPv6Address):
        return None
    if addr.ipv4_mapped or addr.sixtofour:
        return addr.ipv4_mapped or addr.sixtofour
    if addr in _NAT64 or (int(addr) >> 32 == 0 and int(addr) > 1):
        return ipaddress.IPv4Address(int(addr) & 0xFFFFFFFF)
    return None


def vet_ip(url, ip):
    """raise UnsafeUrl unless `ip` is a public address, and so is the ipv4
    address an ipv6 one carries."""
    if not ip:
        raise UnsafeUrl(f"{url}: no address to check")
    addr = ipaddress.ip_address(ip.split("%")[0])
    carried = _carried_ipv4(addr)
    for a in (addr, carried) if carried else (addr,):
        if not a.is_global or a.is_multicast:
            kind = "loopback" if a.is_loopback else "private or reserved"
            inside = f" (it carries {a})" if a is carried else ""
            raise UnsafeUrl(f"{url}: {ip}{inside} is a {kind} address; fetch reads the public web only")


def numeric_host(host):
    """the dotted address of a host written as a number curl reads as ipv4
    (2130706433, 0x7f000001, 0177.0.0.1, 127.1), or None for a name.
    windows' getaddrinfo knows none of these forms, so vet_url had left them
    to curl, and curl connected to 127.0.0.1 (2026-11-24)."""
    if not re.fullmatch(r"[0-9a-fx.]+", host or "", re.I):
        return None
    try:
        return socket.inet_ntoa(socket.inet_aton(host))
    except OSError:
        return None  # hex letters and dots that are no number ("cafe.de"): a name


# names that public dns never answers and dev setups use (rfc 6761, 6762,
# 8375, icann's name collision list): only this machine or its network can
# resolve them
LOCAL_SUFFIXES = (".local", ".localhost", ".localdomain", ".internal", ".intranet", ".lan", ".home", ".home.arpa",
                  ".corp", ".private", ".test")


def local_name(host):
    """whether the name `host` is one only a local network knows: a single
    label (intranet, printer) or one under LOCAL_SUFFIXES."""
    host = host.rstrip(".").lower()
    return "." not in host or host.endswith(LOCAL_SUFFIXES)

# U+3002, which idna, and so python's resolver and curl, read as a full stop
# too; nfkc makes "." of U+FF0E and U+3002 of U+FF61
_IDEOGRAPHIC_STOP = str.maketrans({"。": "."})
# a v3 onion address's 56 base32 letters, however written after them: v2
# addresses (16 letters) were retired in 2021 and reach nothing. not only
# before ".onion": gateways write them as a label of their own host
# (<v3>.tor2web.org, <v3>.darknet.to, <v3>-onion.example, <v3>.оnion with a
# cyrillic о), which read a flagged onion's pages as a clear-web page past
# the abuse list and sent the letters to the resolver (review 2026-10-31).
# no clear-web host has such a label; a token of exactly 56 such characters
# in a path or query is taken for an address too, and refused with it
_V3_LABEL = re.compile(r"(?<![a-z0-9])[a-z2-7]{56}(?![a-z0-9])", re.I)
_TRAILING_JUNK = re.compile(r"[^a-z0-9]+$")
# what a host name holds once decoded (ascii_host): letters, digits, "-",
# "." and the "_" some real names carry
_HOST_NAME = re.compile(r"[a-z0-9_.-]+")


def _canonical(text):
    """`text` as a resolver, curl or tor may read a name in it:
    percent-decoded (a few rounds, for an encoded "%"), idna's ignored
    characters dropped (soft hyphen, zero-width ones), case-folded as idna's
    nameprep does, nfkc (full-width letters), lowercase, every full stop a
    "."."""
    for _ in range(3):
        decoded = unquote(text)
        if decoded == text:
            break
        text = decoded
    text = "".join(c for c in text if not stringprep.in_table_b1(c))
    # casefold, not lower alone: idna reads "ß" as "ss", so a gateway host
    # spelled with "ß" was no onion host here (review 2026-10-31)
    return unicodedata.normalize("NFKC", text.casefold()).translate(_IDEOGRAPHIC_STOP).lower()


def onion_addresses(text):
    """every v3 onion address ("<56 letters>.onion") `text`, a url, holds
    anywhere, in any spelling a resolver, curl or tor may read (_canonical),
    with or without ".onion" after its letters (_V3_LABEL); each once."""
    return list(dict.fromkeys(label + ".onion" for label in _V3_LABEL.findall(_canonical(text or ""))))


def onion_host(url):
    """whether `url`'s host is under .onion or holds an onion address in any
    spelling: read through tor only, and as the .onion address itself, never
    looked up by this machine's resolver. a host that holds one is a tor2web
    gateway (<v3>.onion.ly), which read a flagged onion's pages as a
    clear-web page past the abuse list, or a near spelling ("<v3>.onion%20",
    "<v3>。onion"), which went to the resolver and archive.org (review
    2026-10-31)."""
    try:
        host = urlsplit(url).hostname or ""
    except ValueError:
        # a netloc urlsplit cannot read (a bracket that holds no address):
        # judged by all its text
        return bool(onion_addresses(url))
    host = _canonical(host)
    return _TRAILING_JUNK.sub("", host).endswith(".onion") or _V3_LABEL.search(host) is not None


def holds_onion(url):
    """whether `url` holds an onion address anywhere: its host is under
    .onion or holds one (onion_host), or its userinfo, path or query does
    (an archive's or a gateway's copy of an onion page)."""
    return onion_host(url) or bool(onion_addresses(url))


def cut_onions(text):
    """`text` with each onion address's letters cut to the first 16, for
    weltsuche.log: it named onion addresses whole, flagged ones included
    (review 2026-10-31)."""
    return _V3_LABEL.sub(lambda m: m.group()[:16] + "…", text or "")


def ascii_host(url):
    """`url` with its host in ascii (idna). vetted and pinned as python
    spells it, a non-ascii host was looked up again by curl in its own
    spelling ("faß" as "fass"), which missed the pin and let a second dns
    answer send the request into the lan (found in review 2026-10-31).
    percent-encoding in the host is decoded first: curl decodes it before
    it resolves the name or looks for a pin, so "%64ecoded.example" was
    vetted and pinned under one name and resolved by curl, unpinned, under
    another (review 2026-10-31). UnsafeUrl for a host that is no valid name,
    or that decodes to characters no host name holds."""
    try:
        parts = urlsplit(url)
        host = parts.hostname or ""
    except ValueError as e:
        # "http://[x" (2026-11-24): a refusal, not an internal error
        raise UnsafeUrl(f"{url}: not a url that can be read ({e})") from e
    # no host, or an onion one: vet_url refuses both, the onion one without
    # naming it. an ipv6 address in brackets is no name
    if not host or ":" in host or onion_host(url):
        return url
    try:
        name = unquote(host, errors="strict")
        if not name.isascii():
            name = name.encode("idna").decode("ascii")
    except UnicodeError as e:
        raise UnsafeUrl(f"{url}: its host is not a valid name ({e})") from e
    name = name.lower()
    if not _HOST_NAME.fullmatch(name):
        raise UnsafeUrl(f"{url}: its host holds characters no host name holds")
    if name == host:
        return url
    userinfo, _, rest = parts.netloc.rpartition("@")
    port = rest[rest.rfind(":"):] if ":" in rest else ""
    netloc = (userinfo + "@" if userinfo else "") + name + port
    return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))


def check_scheme(url):
    """UnsafeUrl unless `url` is http or https."""
    scheme = urlsplit(url).scheme
    if scheme not in ("http", "https"):
        raise UnsafeUrl(f"{url}: only http and https are fetched, not {scheme or 'a url without a scheme'}")


async def vet_url(url):
    """(host, port, vetted addresses) for an http(s) url whose host resolves
    to public addresses only; UnsafeUrl otherwise, curl_cffi's DNSError when
    the name does not resolve. a lookup that failed here was once handed to
    curl to resolve on its own, unpinned: a name server that failed the
    first lookup and answered the second with 127.0.0.1 got the request sent
    there, and only the check of the connected address after it kept the
    answer out (found in audit 2026-10-12)."""
    try:
        parts = urlsplit(url)
    except ValueError as e:
        # "https://[x" raised ValueError past every caller that catches
        # UnsafeUrl (tests/test_fuzz.py, 2026-11-25)
        raise UnsafeUrl(f"{url[:200]}: not a url that can be read ({e})") from None
    check_scheme(url)
    if holds_onion(url):
        # before any lookup: a .onion name sent to the system resolver leaks
        # the onion service asked for to the dns server (rfc 7686). the
        # address is not named: it may be one an abuse list flags. one in
        # the path or query too: a redirect, a meta refresh or a script led
        # to an archive's or a gateway's copy of a flagged onion page, read
        # as a clear-web page (review 2026-10-31)
        raise UnsafeUrl("an onion address is read through tor only and as the .onion address itself, never through "
                        "a clear-web host, a page's redirect or an engine's answer")
    host = parts.hostname
    if not host:
        raise UnsafeUrl(f"{url}: no host")
    try:
        port = parts.port or (443 if parts.scheme == "https" else 80)
    except ValueError as e:
        raise UnsafeUrl(f"{url}: {e}") from e
    number = numeric_host(host)
    if number is not None:
        # before any lookup: curl reads 2130706433 as 127.0.0.1 whatever a
        # name server answers for it, and windows asked dns about it first
        # (review 2026-11-25)
        vet_ip(url, number)
        return host, port, [number]
    name = host.lower().rstrip(".")
    listed = _asks_doh(name)
    found, resolver = await _doh_addresses(name) if listed else ([], "")
    try:
        if found:
            # vetted below like any answer, and pinned by _hop as any address is
            FOUND_OVER_DOH[name] = resolver
            infos = [(None, None, None, "", (address, port)) for address in found]
        else:
            infos = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as e:
        # any name the system's resolver failed is asked over doh before it
        # counts as gone: the system's resolver failed www.ozon.ru,
        # microsite.bosch.com.cn and static1.tianyancha.com, which exist, and
        # fetch called them dead names (evals 2026-11-30)
        found, resolver = ([], "") if listed else await _doh_addresses(name)
        if not found:
            raise DNSError(f"could not resolve host {host}: {e}; dns-over-https ({', '.join(urlsplit(u).hostname or u for u in DOH_URLS)}) "
                           f"did not know it either") from e
        FOUND_OVER_DOH[name] = resolver
        infos = [(None, None, None, "", (address, port)) for address in found]
    except UnicodeError as e:
        # the resolver's idna step refuses an empty or over-long label
        # ("a..example"); it ended a read as an internal error (2026-11-24)
        raise UnsafeUrl(f"{url}: not a usable host name ({e})") from e
    addresses = list(dict.fromkeys(info[4][0] for info in infos))
    for address in addresses:
        vet_ip(url, address)
    return host, port, addresses


def _resolve_entry(host, port, addresses):
    """a curl RESOLVE line: host:port:addr[,addr], ipv6 in brackets. None for
    a host that is an address itself: there is no dns to rebind, and curl
    cannot parse an ipv6 host in that place; one such line made every later
    request of the session fail with curl error 49 (found in review
    2026-10-03)."""
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return f"{host}:{port}:" + ",".join(f"[{a}]" if ":" in a else a for a in addresses)
    return None


async def _read(resp, max_bytes, stall_s, sink, total_s=None, keep=None, cap=""):
    """write the body of a streamed response into the binary file `sink`;
    returns its size and why it was cut ("" when whole).

    the download goes on while data keeps coming, so a big page on a slow
    server arrives whole: a deadline of TIMEOUT_S for the whole body cut
    such pages while they were still arriving (2026-11-24, from the
    2026-10-31 copy). it is cut when the server sends nothing for `stall_s`,
    after `total_s` (BODY_MAX_S) in all, when the connection breaks, keeping
    what arrived, and at max_bytes. without the total, a server sending a
    byte a second kept a read going for years (found in review 2026-10-30).
    the transfer is then stopped (quit_now): without the stop curl keeps
    downloading into memory and aclose() waits for all of it; a radio
    stream never ends (found in review 2026-09-29: still reading 8 s after a
    1 mb cut). nothing arrived at all is a network error (Timeout or the
    exception), not an empty page. `keep`, asked once with the first
    SNIFF_BYTES, may stop the download there: a body worth nothing (a binary
    file served as octet-stream)."""
    size, cut = 0, ""
    loop = asyncio.get_running_loop()
    total_s = BODY_MAX_S if total_s is None else total_s
    ends = loop.time() + total_s
    deadline = min(loop.time() + stall_s, ends)
    try:
        async with asyncio.timeout_at(deadline) as idle:
            async for chunk in resp.aiter_content():
                deadline = min(loop.time() + stall_s, ends)
                idle.reschedule(deadline)
                sink.write(chunk[:max_bytes - size])
                head_was = size
                size += len(chunk)
                if size >= max_bytes:
                    # the setting that set this cap: a pdf cut at PDF_MAX_BYTES
                    # was said to be cut at FETCH_MAX_BYTES (review 2026-11-25)
                    cut = f"cut at {max_bytes} bytes" + (f" ({cap})" if cap else "")
                    break
                if keep is not None and head_was < SNIFF_BYTES <= size:
                    sink.seek(0)
                    head = sink.read(SNIFF_BYTES)
                    sink.seek(0, io.SEEK_END)
                    if not keep(head):
                        cut = "not downloaded past its first bytes: not worth reading"
                        break
    except TimeoutError as e:
        if not size:
            raise Timeout(f"no data for {stall_s:.0f}s (TIMEOUT_S)") from e
        # the deadline that fired, not the clock: asyncio runs a timer due
        # within one clock tick (15.6 ms on windows), so loop.time() can
        # still read under `ends` when the total limit fired
        cut = (f"{_SLOW_CUT} {size} bytes: the download took longer than {total_s:.0f}s in all (BODY_MAX_S)"
               if deadline >= ends else
               f"{_SLOW_CUT} {size} bytes: the server sent nothing more for {stall_s:.0f}s (TIMEOUT_S)")
    # curl's own stall limit (under a byte a second for TIMEOUT_S, which
    # curl_cffi sets on a streamed request) may fire first and lands here
    except RequestException as e:
        if not size:
            raise
        cut = f"{_SLOW_CUT} {size} bytes: the connection broke ({describe(e)})"
    if cut:
        _stop(resp)
    return min(size, max_bytes), cut


# a body up to this size is held in memory, a bigger one in a file of the
# spill folder (navigate's `spill`): a big pdf costs disk, not memory
SPOOL_MEMORY_BYTES = 8_000_000

# the bound of a request() body whose caller names no max_bytes. curl
# buffered a whole decoded body before: an answer of gigabytes from a third
# party (a searxng instance) went into memory (security review 2026-12-01)
BODY_MAX_BYTES = 64 << 20

# the longest one body may take to arrive, however steadily it comes. a 128
# mb page needs about 450 kb/s to arrive whole, a 2 gb pdf about 7 mb/s
BODY_MAX_S = 300

# the first bytes of a body that navigate's `sniff` judges it by
SNIFF_BYTES = 4096

_SLOW_CUT = "cut after"


def slow_cut(cut):
    """whether a `cut` from navigate means the download stalled, ran out of
    time or broke, which the next try may not: such a page is incomplete for
    a passing reason and not cached."""
    return cut.startswith(_SLOW_CUT)


def clear_spill(directory):
    """remove the spill files navigate's reads left behind, and say how
    many. a file of a read that ended is gone already (windows deletes it on
    close, linux never gives it a name); this finds those of a power cut.
    the folder is weltsuche's own, in the data directory: in the system's
    temp folder they were a download to disk anywhere."""
    removed = 0
    for path in Path(directory).iterdir():
        try:
            path.unlink()
            removed += 1
        except OSError:
            pass  # another process's read holds it open; it goes when that read ends
    return removed


# the cookies folder only grew (1319 files in 15 days), so a jar nothing wrote this long goes (2026-12-12)
JAR_IDLE_S = 30 * 86400
# http_request's jars (request.jar_name) may hold a login made by hand: they wait for every cookie to expire (2026-12-12)
LOGIN_JARS = "request"
# not a jar: the browser's user agent, which every later process reads (browser.user_agent) (2026-12-12)
KEPT_FILES = frozenset(("browser-identity.json", "browser-identity.json.lock"))


def _live_cookie(c, now):
    """whether a stored cookie is still sent: a session cookie (no expiry, or
    the browser's -1) or one that expires after `now`."""
    if not isinstance(c, dict):
        return False  # every reader skips it
    expires = c.get("expires")
    return not isinstance(expires, (int, float)) or isinstance(expires, bool) or expires <= 0 or expires > now


def _jar_verdict(path, now):
    """why the cookie file `path` may go ("expired", "idle"), or None: it
    stays, is no jar weltsuche wrote, or cannot be read right now."""
    try:
        mtime = path.lstat().st_mtime
        obj = json.loads(path.read_bytes())
    except (OSError, ValueError):
        return None
    if not isinstance(obj, dict) or obj.get("version") != 1 or not isinstance(obj.get("cookies"), list):
        return None
    if not any(_live_cookie(c, now) for c in obj["cookies"]):
        return "expired"
    if not path.name.startswith(LOGIN_JARS) and now - mtime > JAR_IDLE_S:
        return "idle"
    return None


def _drop_jar(path, now):
    """remove the jar `path` when it may go, under its lock, taken without
    waiting: a process that reads or writes it now keeps it until the next
    start. (why, bytes) when it went, else None."""
    lock = tempdirs.Lock(f"{path}.lock")
    if not lock.take():
        return None
    try:
        # judged again under the lock: a writer may have renewed it since the listing
        why = _jar_verdict(path, now)
        if why is None:
            return None
        size = path.lstat().st_size
        path.unlink()
    finally:
        lock.release()
    return why, size


def _drop_lock(path):
    """remove the lock file `path` of a jar that is gone; True when it went.
    windows only: a lock that any process holds or waits on is open there,
    and an open file cannot be unlinked. on posix the unlink succeeds under a
    waiter, which then holds a lock on a file no later process opens, so two
    would hold "the same" lock: posix keeps its lock files (2026-12-12)."""
    if os.name != "nt":
        return False
    try:
        path.unlink()
    except FileNotFoundError:
        return False
    except PermissionError:
        return False  # in use right now; the next start looks again
    return True


def sweep_cookies(directory, now=None):
    """bound the cookies folder: remove the jars whose cookies have all
    expired, those nothing wrote for JAR_IDLE_S (not LOGIN_JARS), the .lock
    files of jars that are gone (windows, see _drop_lock) and the temp files
    of a killed write. returns the counts by kind and the bytes freed."""
    directory = Path(directory)
    now = time.time() if now is None else now
    out = collections.Counter()
    if not directory.is_dir():
        return out
    with os.scandir(directory) as listing:
        # regular files alone, no link or junction: nothing outside the folder is read
        entries = [Path(e.path) for e in listing if e.name not in KEPT_FILES and e.is_file(follow_symlinks=False)]
    for path in entries:
        try:
            if path.name.startswith(".tmp-") and path.suffix == ".json":
                if state.stale(path) and state.own_child(directory, path):
                    size = path.lstat().st_size
                    path.unlink()
                    out["temp"] += 1
                    out["bytes"] += size
            elif path.suffix == ".json" and _jar_verdict(path, now) and state.own_child(directory, path):
                gone = _drop_jar(path, now)
                if gone:
                    out[gone[0]] += 1
                    out["bytes"] += gone[1]
                    if _drop_lock(Path(f"{path}.lock")):
                        out["locks"] += 1
        except FileNotFoundError:
            continue  # another process's sweep or write removed it first
        except OSError as e:
            log.info("cookies: could not remove %s (%s); the next start tries again", path.name, e)
    for path in entries:
        if path.name.endswith(".json.lock") and not os.path.lexists(path.with_suffix("")):
            try:
                if state.own_child(directory, path) and _drop_lock(path):
                    out["locks"] += 1
            except OSError as e:
                log.info("cookies: could not remove %s (%s); the next start tries again", path.name, e)
    return out


def _sweep_cookies_logged(directory):
    started = time.monotonic()
    try:
        out = sweep_cookies(directory)
    except Exception:  # housekeeping off the server's path: a fault must never reach a tool call; the next start retries
        log.warning("cookies: the sweep of %s failed", directory, exc_info=True)
        return
    if out["expired"] or out["idle"] or out["temp"] or out["locks"]:
        log.info("cookies: removed %d jars whose cookies had expired, %d unused for %d days, %d temp files and %d "
                 "locks of gone jars, %.2f mb, in %.2f s", out["expired"], out["idle"], JAR_IDLE_S // 86400,
                 out["temp"], out["locks"], out["bytes"] / 1e6, time.monotonic() - started)


def start_cookie_sweep(directory):
    """sweep_cookies in a thread of its own: it never holds up the server's start."""
    try:
        threading.Thread(target=_sweep_cookies_logged, args=(directory,), name="weltsuche-cookie-sweep",
                         daemon=True).start()
    except RuntimeError as e:  # no thread to be had: the next start retries
        log.warning("cookies: the sweep did not start (%s)", e)


def _stop(resp):
    """tell curl to abort a streamed transfer at its next chunk."""
    if resp.quit_now is not None:
        resp.quit_now.set()


async def _close(resp, url):
    """close a streamed response. a server that sends nothing more never
    reaches the abort, and curl only gives up at its low-speed limit; the
    tool call does not wait for that."""
    try:
        async with asyncio.timeout(5):
            await resp.aclose()
    except TimeoutError:
        log.warning("net: %s did not close within 5s; curl drops it at its low-speed limit", _short(url))


class Http:
    """sessions, cookies, spacing. one instance per process."""

    def __init__(self, config, breakers, cookie_dir):
        self.config = config
        self.breakers = breakers
        self.cookie_dir = Path(cookie_dir)
        # the data directory, which the runtime's cookie folder sits in:
        # where an engine keeps the files it downloads (iuphar's), so every
        # process shares one copy
        self.data_dir = self.cookie_dir.parent
        # where a body past SPOOL_MEMORY_BYTES is kept while it is read
        # (navigate's `spill`), next to the cookies in the data directory;
        # made on first use, emptied of a power cut's leftovers here
        self.spill_dir = self.data_dir / "spill"
        if self.spill_dir.is_dir():
            clear_spill(self.spill_dir)
        self._sessions = {}
        self._locks = {}
        # (host, port) -> RESOLVE line of the addresses last vetted for it,
        # the most recent last (_pin), and how many requests in _hop still
        # wait for curl to apply theirs
        self._pins = {}
        self._pins_held = collections.Counter()
        # sessions by id -> how many of their requests are being sent again on
        # a new connection (_hop): FRESH_CONNECT stays set while one is
        self._fresh = collections.Counter()
        # tor and the abuse list, set by the runtime when tor is on; the
        # onion engines reach them through the client they are handed
        self.onion = None
        # the runtime's cache, set by the runtime: the reddit engine reads
        # the frontend instance list fetch keeps there (frontends.py)
        self.cache: state.Cache | None = None
        # (session, host) -> (when, whether it worked) of the last warm-up;
        # in memory: a new process warms up again, which costs one request
        self._warmed = {}
        # jar name -> the sites (registrable domains) of the login a
        # storage_state put into it (import_cookies' login). such a jar's
        # cookies live in this process alone, its cookie file neither read
        # nor written, and it sends to those sites alone, pays no toll and
        # warms up nowhere (_hop, _request_once, _warm)
        self.logins = {}
        # the cookie jar of each of those sessions -> its login's sites: every
        # request carries its jar into _hop, so the rule holds for each route,
        # and a session drop_session replaced keeps it for its requests still out
        self._confined = weakref.WeakKeyDictionary()
        # cookie jar -> its requests handed to curl and not yet answered (_hop): a login comes into none of them
        self._out = collections.Counter()
        # the login sessions drop_session replaced, each closed once its
        # requests still out are past FETCH_DEADLINE_S (_close_retired), or at close()
        self._retired = []
        self._closing = set()

    def _lock(self, bucket):
        if bucket not in self._locks:
            self._locks[bucket] = asyncio.Lock()
        return self._locks[bucket]

    @asynccontextmanager
    async def _slot(self, bucket, gap=None):
        """hold `bucket` for one page load: claim its next slot across all
        processes, wait for it plus jitter, and go, unless its breaker opened
        while waiting (a queued request of the same search_many must not go
        out into a block its sibling just ran into). `gap` is an api's own
        documented limit, which replaces ENGINE_GAP_S and the jitter: the
        jitter is there to look like a person to web engines, and an api
        with a published limit does not judge timing."""
        mark("queued")
        async with self._lock(bucket):
            step = self.config.ENGINE_GAP_S if gap is None else gap
            wait = await self.breakers.reserve(bucket, step)
            slot = time.time() + wait
            jitter = random.uniform(*self.config.JITTER_S) if gap is None else 0.0
            log.debug("net: %s waiting %.1fs", bucket, wait + jitter)
            try:
                await asyncio.sleep(wait + jitter)
            except asyncio.CancelledError:
                # a run that gave up before its slot came (engines.run past its
                # deadline) gives the slot back (2026-11-30)
                await self.breakers.release(bucket, slot, step)
                raise
            is_open, reason, left = await self.breakers.status(bucket)
            if is_open:
                raise Resting(f"resting {left}s: {reason}", left)
            mark("sent")
            yield

    def profiles(self):
        """browser profiles to try in order: the configured one first, then
        IMPERSONATE_FALLBACKS. a site that walls one fingerprint off often
        lets another through (amazon, ebay, zhihu, cloudflare sites)."""
        out = [self.config.IMPERSONATE]
        for p in self.config.IMPERSONATE_FALLBACKS:
            if p not in out:
                out.append(p)
        return out

    def session_name(self, name, impersonate=None):
        """the session and cookie-jar name for `name` under a browser profile:
        another profile is its own session (`name@profile`), since cookies a
        site set for one fingerprint look odd under another."""
        if not impersonate or impersonate == self.config.IMPERSONATE or "@" in name:
            return name
        return f"{name}@{impersonate}"

    def session(self, name):
        """the session `name` (see session_name), made on first use. its
        cookies come from the cookie file before every request
        (_sync_cookies)."""
        profile = name.split("@", 1)[1] if "@" in name else self.config.IMPERSONATE
        if name not in self._sessions:
            self._sessions[name] = AsyncSession(
                impersonate=profile,
                response_class=JsonResponse,
                timeout=self.config.TIMEOUT_S,
                allow_redirects=True,
                max_redirects=MAX_REDIRECTS,
                # no proxy from http_proxy and the like (curl_cffi 0.16.3
                # trusts them by default): behind one, the address curl
                # connects to is the proxy's, every check of it moot, and the
                # proxy resolves names past the pins (review 2026-10-31).
                # weltsuche uses no proxies
                trust_env=False,
                # http(s) only, whatever a url or a redirect names
                curl_options={CurlOpt.PROTOCOLS_STR: "http,https", CurlOpt.MAXAGE_CONN: IDLE_REUSE_S},
            )
        return self._sessions[name]

    # -- cookies ---------------------------------------------------------

    def _cookie_path(self, name):
        return self.cookie_dir / f"{name}.json"

    async def _sync_cookies(self, name):
        """the session with the cookie file merged in, and a snapshot of its
        jar. every weltsuche process (one per claude code session) shares the
        file: it is read before each request and only what that request
        changed is written back (save_cookies). writing whole jars let the
        last writer erase the rest: measured 2026-09-29 with five sessions, a
        paid winehq anubis toll vanished from fetch.json within minutes. the
        file is read in a worker thread; the jar is changed here, on the
        loop, where the session is used.

        the read waits for this process's own saves of the file (one lock per
        session), and a cookie the jar changed while the file was read keeps
        the jar's value: another request of the session may have finished
        meanwhile, and the older file brought back a cookie its server had
        just deleted (found in review 2026-10-03).

        the file of a session that holds a login (Http.logins) is not read,
        and its snapshot is None, which save_cookies writes nothing for: what
        a request of the login brings stays in memory even when fresh_session
        ends the login before the answer comes. the login is looked for again
        once the lock is held: an import that brought one in while this waited
        had its cookie replaced by an older one of the file (review
        2026-11-29)."""
        s = self.session(name)
        if name in self.logins:
            return s, None
        async with self._lock(f"cookies:{name}"):
            if name in self.logins:
                return s, None
            await self._merge_file(name, s)
        return s, _snapshot(s.cookies.jar)

    async def _merge_file(self, name, s):
        """the cookie file merged into the jar of `s`; the caller holds the session's lock."""
        held = _snapshot(s.cookies.jar)
        stored = await asyncio.to_thread(self._read_cookies, name)
        now = _snapshot(s.cookies.jar)
        moved = {k for k in held.keys() | now.keys() if held.get(k) != now.get(k)}
        self._apply_cookies(name, s, stored, skip=moved)

    def drop_session(self, name):
        """empty the session `name` and forget its warm-ups. a session that
        holds a login is replaced instead: its next request gets a new one,
        with an empty jar and no login, and the old one stays with the
        requests still out with it, so what their answers set lands in a jar
        nothing reads again. emptied in place, a login request still out
        renewed its cookie into the jar fresh_session had freed of the
        login, and the next answer wrote it to the file (review 2026-11-29).
        any other session is emptied in place: replaced, each kept its curl
        session and connections for the process's life (review 2026-11-30)."""
        old = self._sessions.get(name)
        if name in self.logins and old is not None:
            del self._sessions[name]
            self._retire(old)
        elif old is not None:
            old.cookies.clear()
        self.logins.pop(name, None)
        for key in [k for k in self._warmed if k[0] == name]:
            del self._warmed[key]

    def _retire(self, s):
        """keep `s` for the requests still out with it, closed once they are
        past FETCH_DEADLINE_S, the most any of them lasts (http_request's
        deadline); without a running loop, at close()."""
        self._retired.append(s)
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return  # no loop to wait on: close() closes it
        task = loop.create_task(self._close_retired(s))
        self._closing.add(task)
        task.add_done_callback(self._closing.discard)

    async def _close_retired(self, s):
        await asyncio.sleep(float(self.config.FETCH_DEADLINE_S) + 5)
        if s in self._retired:
            self._retired.remove(s)
            await s.close()

    def snapshot(self, name):
        """the jar of the session `name` as save_cookies compares it, or None
        for a session that holds a login (nothing of it is saved)."""
        return None if name in self.logins else _snapshot(self.session(name).cookies.jar)

    def _logged(self, name, url, log_query=True):
        """`url` as weltsuche.log shows it (_short): without its query and
        fragment for `log_query=False`, and for a session that holds a
        login, whose redirect that carried the login on in its query was
        logged whole (review 2026-11-29)."""
        url = str(url)
        if not log_query or name in self.logins:
            url = url.split("#", 1)[0].split("?", 1)[0]
        return _short(url)

    def _read_cookies(self, name):
        """the cookies stored for `name`; none when the file is missing or
        cannot be read."""
        path = self._cookie_path(name)
        try:
            with state.file_lock(path):
                obj = state.read_json(path, 1)
        except (state.StateUnavailable, OSError) as e:
            # a session without the stored cookies still works, it may just
            # pay a toll again; worth knowing, not worth failing the request
            log.warning("cookies: cannot read %s (%s); going ahead with the session's own", path.name, e)
            return []
        return (obj or {}).get("cookies", [])

    def _apply_cookies(self, name, s, stored, skip):
        """put the stored cookies into the session's jar, except those whose
        (domain, path, name) is in `skip`."""
        n = 0
        for c in stored:
            try:
                if c.get("expires") and c["expires"] < time.time():
                    continue
                if (c.get("domain", ""), c.get("path", "/"), c["name"]) in skip:
                    continue
                # curl names a domain cookie with a leading dot and a host-only
                # one without, and curl_cffi hands domain_specified to curl as
                # "include subdomains". set from the mere presence of a domain,
                # every host-only cookie came back as a domain cookie, which a
                # host-only Set-Cookie can no longer replace or delete:
                # startpage's sp_return outlived its deletion and every request
                # redirected in a loop (2026-10-03)
                s.cookies.jar.set_cookie(Cookie(
                    version=0, name=c["name"], value=c["value"], port=None, port_specified=False,
                    domain=c.get("domain", ""), domain_specified=str(c.get("domain", "")).startswith("."),
                    domain_initial_dot=str(c.get("domain", "")).startswith("."),
                    path=c.get("path", "/"), path_specified=True, secure=bool(c.get("secure")),
                    expires=c.get("expires"), discard=False, comment=None, comment_url=None, rest={},
                ))
                n += 1
            except (KeyError, TypeError, ValueError, AttributeError) as e:
                log.warning("cookies: skipping a bad entry in %s.json: %s", name, e)
        log.debug("cookies: %s loaded %d", name, n)

    async def save_cookies(self, name, before):
        """merge into the cookie file what changed in the session's jar since
        the snapshot `before`: cookies set or changed are written, cookies
        the server removed are dropped, everything else in the file (stored by
        other processes meanwhile) is left as it is. nothing is written for a
        snapshot of None (a request of a session that held a login), nor for
        a session that holds one once the lock is held: an answer saved while
        a login came in wrote the login's cookies to the file (review
        2026-11-29)."""
        s = self._sessions.get(name)
        if s is None or before is None or name in self.logins:
            return
        async with self._lock(f"cookies:{name}"):
            if name in self.logins:
                return
            after = _snapshot(s.cookies.jar)
            changed = {k: v for k, v in after.items() if before.get(k) != v}
            removed = before.keys() - after.keys()
            if changed or removed:
                await asyncio.to_thread(self._write_cookies, name, changed, removed)

    def _write_cookies(self, name, changed, removed):
        path = self._cookie_path(name)
        try:
            with state.file_lock(path):
                obj = state.read_json(path, 1) or {"cookies": []}
                stored = {(c.get("domain", ""), c.get("path", "/"), c.get("name", "")): c for c in obj.get("cookies", [])}
                for key in removed:
                    stored.pop(key, None)
                now = time.time()
                for (domain, cpath, cname), (value, expires, secure) in changed.items():
                    stored[(domain, cpath, cname)] = {"name": cname, "value": value, "domain": domain, "path": cpath,
                                                      "expires": expires or int(now + SESSION_COOKIE_KEEP_S),
                                                      "secure": secure}
                cookies = [c for c in stored.values() if not c.get("expires") or c["expires"] > now]
                state.write_json_atomic(path, {"version": 1, "cookies": cookies})
        except (state.StateUnavailable, OSError) as e:
            # the response is already here and correct; only the next process
            # misses these cookies
            log.warning("cookies: could not save %s (%s)", path.name, e)

    async def import_cookies(self, name, cookies, *, login=False):
        """put `cookies` into the jar of the session `name` and into its
        cookie file; returns how many were taken. each cookie is a dict the
        way a browser exports it (playwright's shape: name, value, domain,
        path, expires, secure; expires -1 or 0 for a session cookie). a
        domain with a leading dot is a domain cookie, one without is
        host-only, as curl names them. what a real browser earned (an aws
        waf or cloudflare token, akamai's session cookies, a toll's cookie)
        then rides on the session's plain requests. an expired cookie, or
        one without a name or domain, is skipped and logged.

        `login`: the cookies are a login's (http_request's storage_state).
        the cookie file is merged in one last time, and from then on the
        session's cookies live in this process alone, these and every one its
        servers set, and it sends to the sites of these cookies alone
        (Http.logins). the login comes in under the session's lock, so a
        request of it that waits there meanwhile neither reads the file over
        the login nor writes the login to it."""
        cookies = list(cookies or ())
        if login:
            sites = frozenset(_site_of(str(c.get("domain") or "").strip().lower().lstrip(".")) for c in cookies) - {""}
            s, before = self.session(name), None
            async with self._lock(f"cookies:{name}"):
                # a request out reads the jar when curl takes it, after its login was vetted (review 2026-12-01)
                if self._out[s.cookies.jar]:
                    raise JarBusy(f"session {name!r} has {self._out[s.cookies.jar]} request(s) out: a login goes into "
                                  f"a session with none out; retry once they are answered")
                if name not in self.logins:
                    await self._merge_file(name, s)
                self.logins[name] = self.logins.get(name, frozenset()) | sites
                self._confined[s.cookies.jar] = self.logins[name]
        else:
            s, before = await self._sync_cookies(name)
        now, taken = time.time(), 0
        for c in cookies:
            try:
                cname = str(c["name"])
                domain = str(c.get("domain") or "").strip().lower()
                if not cname or not domain:
                    log.warning("cookies: %s: not importing a cookie without a name or domain (%r)", name, cname)
                    continue
                expires = c.get("expires")
                expires = None if expires is None or float(expires) <= 0 else int(float(expires))
                if expires is not None and expires <= now:
                    continue  # expired before it arrived; a browser would drop it too
                s.cookies.jar.set_cookie(Cookie(
                    version=0, name=cname, value=str(c.get("value") or ""), port=None, port_specified=False,
                    domain=domain, domain_specified=domain.startswith("."), domain_initial_dot=domain.startswith("."),
                    path=str(c.get("path") or "/"), path_specified=True, secure=bool(c.get("secure")),
                    expires=expires, discard=expires is None, comment=None, comment_url=None, rest={},
                ))
                taken += 1
            except (KeyError, TypeError, ValueError, AttributeError) as e:
                log.warning("cookies: %s: skipping a cookie that cannot be imported: %s", name, e)
        await self.save_cookies(name, before)
        log.info("cookies: %s imported %d of %d", name, taken, len(cookies))
        return taken

    async def close(self):
        for task in list(self._closing):
            task.cancel()
        for s in [*self._sessions.values(), *self._retired]:
            await s.close()
        self._sessions.clear()
        self._retired.clear()

    # -- requests --------------------------------------------------------

    def headers(self, lang, referer=None, *, document=True):
        h = {
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,image/apng,*/*;q=0.8,application/signed-exchange;v=b3;q=0.7"
            if document else "application/json,text/plain,*/*",
            "Accept-Language": accept_language(lang),
            "Upgrade-Insecure-Requests": "1",
            "Sec-Fetch-Dest": "document" if document else "empty",
            "Sec-Fetch-Mode": "navigate" if document else "cors",
            "Sec-Fetch-Site": "same-origin" if referer else "none",
            "Sec-Fetch-User": "?1",
        }
        if referer:
            h["Referer"] = ascii_url(referer)
        return h

    async def request(self, name, method, url, *, lang, referer=None, params=None, data=None, json_body=None,
                      document=True, cookies=None, check=True, allow_redirects=True, extra_headers=None,
                      spaced=True, query="", bucket=None, gap=None, impersonate=None, prefer=None, rotate=True,
                      pay_tolls=True, warm=None, log_query=True, hand_over=None, max_bytes=None, idempotent=False):
        """one request; a toll on the way is paid (tolls.py, see
        _request_once). on a block (challenge page, captcha, 403) the
        session first warms up on the site's front page and asks once more,
        then the same request goes out under each other browser profile
        (IMPERSONATE_FALLBACKS), right away, before anything is reported as
        blocked. the Blocked raised when every try failed names each one.
        an answer whose rate-limit headers say the quota is spent rests the
        bucket until their reset (_rest_on_quota). `max_bytes` (else
        BODY_MAX_BYTES) bounds the body: it streams, and past the bound
        TooLarge is raised and nothing of it kept; a body that stalls or
        breaks off is a Timeout.

        `impersonate` forces one profile: rotation and the automatic warm-up
        are off, the caller manages its fingerprints (it can call warm_up).
        `prefer` is the profile tried first, the others after it on a wall,
        as for the configured one.
        `rotate=False` turns both off too, and so does a caller's own `gap`:
        an engine spaced that carefully (yandex) is not sent two extra
        requests in a burst. with `check=False` the caller judges the answer
        itself, but a clear wall (wall_marker) still gets the warm-up and one
        more try, whose answer the caller then judges; inside an engine's run
        (ROTATE_ON_WALL) a GET still walled then goes out under the other
        profiles too, and the last answer goes back; so does a POST the
        caller marks `idempotent` (a search sent as a form, startpage's).
        `warm` forces the warm-up on or off; `pay_tolls=False` takes the
        answer as it comes (a toll's own requests). `log_query=False` keeps
        the url's query out of weltsuche.log (an onion engine's query sent
        over the clear web; review 2026-10-31). `hand_over`, a compiled
        pattern of host names (airbnb.HOSTS): a page that hands the visitor
        over to one of them with a form that submits itself is answered by
        the same request to that host (_pass_tolls).

        every hop is vetted and pinned (_hop), and the redirects are followed
        here (_follow), not by curl, which followed them unvetted: a 302 to
        127.0.0.1 or the lan from a route's api (research 2026-10-30) or an
        engine's api (review 2026-10-30) made weltsuche call a local service.
        UnsafeUrl when a hop leads off the public web, before any request
        goes there; curl_cffi's DNSError when a hop's name does not
        resolve."""
        # startpage's search is a POST: never rotated, one profile's captcha
        # rested it BREAKER_BLOCK_S, which is meant for a wall under every
        # profile (2026-11-30)
        walls = not check and ROTATE_ON_WALL.get() and gap is None and (method in ("GET", "HEAD") or idempotent)
        # an engine's own first profile (google news: firefox) was a pin, so a
        # wall under it rested the engine with no other profile tried
        order = [prefer, *(p for p in self.profiles() if p != prefer)] if prefer else self.profiles()
        profiles = [impersonate] if impersonate else (order if rotate and (check or walls) else order[:1])
        if warm is None:
            warm = rotate and impersonate is None and gap is None and document and allow_redirects
        kw: dict[str, Any] = dict(lang=lang, referer=referer, params=params, data=data, json_body=json_body, document=document,
                  cookies=cookies, check=check, allow_redirects=allow_redirects, extra_headers=extra_headers,
                  query=query, bucket=bucket or name, gap=gap, pay_tolls=pay_tolls, log_query=log_query,
                  hand_over=hand_over, max_bytes=max_bytes)
        failures, warmed = [], not warm
        for i, profile in enumerate(profiles):
            session = self.session_name(name, profile)
            try:
                resp = await self._request_once(session, method, url, spaced=spaced and i == 0, **kw)
            except Blocked as e:
                reason = str(e)
                if not warmed and self._cold(session, url, params):
                    warmed = True  # one warm-up per call: a burst of them is what a bot sends
                    resp, reason = await self._retry_warm(session, method, url, reason, kw)
                    if resp is not None:
                        return resp
                failures.append(f"{profile}: {reason}")
                if i + 1 < len(profiles):
                    log.info("net: %s blocked as %s, trying %s", name, profile, profiles[i + 1])
                continue
            if not check:
                marker = wall_marker(resp, query)
                if marker and not warmed and self._cold(session, url, params):
                    warmed = True
                    retry, reason = await self._retry_warm(session, method, url, f"a wall ({marker})", kw)
                    if retry is not None:
                        resp, marker = retry, wall_marker(retry, query)
                    else:
                        # the warm-up failed or its retry hit a toll it could
                        # not pay: the first answer goes on, saying so, for
                        # the caller's own verdict
                        _note(resp, reason)
                if marker and i + 1 < len(profiles):
                    failures.append(f"{profile}: a wall ({marker})")
                    log.info("net: %s met a wall as %s, trying %s", name, profile, profiles[i + 1])
                    continue
                if failures:
                    _note(resp, f"after a wall under {', '.join(f.split(': ', 1)[0] for f in failures)}")
            return resp
        raise Blocked("; ".join(failures) if len(failures) > 1 else failures[0].split(": ", 1)[1])

    async def _request_once(self, name, method, url, *, lang, referer=None, params=None, data=None, json_body=None,
                            document=True, cookies=None, check=True, allow_redirects=True, extra_headers=None,
                            spaced=True, query="", bucket=None, gap=None, pay_tolls=True, log_query=True,
                            hand_over=None, max_bytes=None):
        """one spaced, jittered request through the session `name`, with the
        tolls on the way paid (_pass_tolls; not for `pay_tolls=False`, nor
        when the caller follows redirects itself).

        `name` picks the session and cookie jar (an engine, or "fetch");
        `bucket` the spacing, default the same name (an api host gets its
        own, so reading one api does not wait for another); `gap` an api's
        documented spacing instead of ENGINE_GAP_S (see _slot). `spaced=False`
        is for the follow-up requests of one page load (paying a toll, then
        loading the page it guarded), which a browser sends without a pause.
        raises Blocked / RateLimited when `check` is on and the answer is not
        a real page; `query` keeps a page that quotes it from counting as a
        refusal. the caller decides what to do with that; for engines the
        wrapper in `engines/__init__.py` opens the breaker. a toll that cannot
        be paid, or is back right after its payment, raises Blocked whatever
        `check` says: the answer is a wall either way.
        """
        send: dict[str, Any] = dict(lang=lang, referer=referer, params=params, data=data, json_body=json_body,
                                    document=document, cookies=cookies, extra_headers=extra_headers, bucket=bucket,
                                    gap=gap, log_query=log_query, max_bytes=max_bytes)
        resp = await self._send(name, method, url, allow_redirects=allow_redirects, spaced=spaced, **send)
        # HTML follow-ups can change origin outside the HTTP redirect loop.
        credentials = any(k.lower() in CROSS_ORIGIN_DROPS for k in extra_headers or ())
        if pay_tolls and allow_redirects and name not in self.logins and not credentials:
            resp = await self._pass_tolls(name, method, url, resp, send, hand_over)
        if resp.status_code != 429:
            await self._rest_on_quota(bucket or name, resp)
        if check:
            classify(resp, query)
        return resp

    async def _rest_on_quota(self, bucket, resp):
        """rest `bucket` until the reset an answer's rate-limit headers name
        when they say its quota is spent (quota_rest), at most
        BREAKER_BLOCK_S: the next request then waits in _slot instead of
        drawing the 429 (core answered a batch of papers so, 2026-11-25). a
        429 is left to its caller, which reads the reason in its body
        (openalex's daily budget); page loads go through navigate."""
        spent = quota_rest(resp.headers)
        if spent is None:
            return
        seconds, what = spent
        host = urlsplit(str(resp.url)).hostname or ""
        await self.breakers.open(bucket, max(1, min(math.ceil(seconds), int(self.config.BREAKER_BLOCK_S))),
                                 f"{QUOTA_SPENT}{what} from {host}")

    async def _send(self, name, method, url, *, lang, referer=None, params=None, data=None, json_body=None,
                    document=True, cookies=None, allow_redirects=True, extra_headers=None, spaced=True,
                    bucket=None, gap=None, log_query=True, max_bytes=None):
        """the request itself: headers, the slot, the cookie file merged in
        before and the changes written back after, also when a hop raised:
        the cookies of the hops before it arrived (request.py patched this
        gap for its own cut answers, 2026-11-24). the body is read here, as
        it streams, up to `max_bytes` or BODY_MAX_BYTES (_bounded)."""
        headers = self.headers(lang, referer, document=document)
        if extra_headers:
            headers.update(extra_headers)
        async with (self._slot(bucket or name, gap) if spaced else nullcontext()):
            mark("sent")
            s, before = await self._sync_cookies(name)
            # whether it went out as a login's: a fresh_session before the
            # answer came logged its url whole (review 2026-11-30)
            log_query = log_query and name not in self.logins
            started = time.monotonic()
            try:
                resp = await self._follow(s, method, url, allow_redirects, params=params, data=data, json=json_body,
                                          headers=headers, cookies=cookies, stream=True)
                await self._bounded(resp, BODY_MAX_BYTES if max_bytes is None else max_bytes)
            finally:
                await self.save_cookies(name, before)
            log.info("net: %s %s %s -> %d in %.1fs (%d bytes)", name, method, self._logged(name, resp.url, log_query),
                     resp.status_code, time.monotonic() - started, len(resp.content or b""))
        return resp

    async def _bounded(self, resp, max_bytes):
        """read the streamed `resp` whole into resp.content, up to
        `max_bytes`: TooLarge past it, a Timeout for a body that stalled,
        ran past BODY_MAX_S or broke off (_read keeps such a part, which is
        no answer here)."""
        sink = io.BytesIO()
        try:
            size, cut = await _read(resp, max_bytes + 1, self.config.TIMEOUT_S, sink)
        finally:
            await _close(resp, str(resp.url))
        if size > max_bytes:
            raise TooLarge(f"{brief_url(resp.url)} answered more than {max_bytes} bytes; not read further")
        if cut:
            raise Timeout(f"{brief_url(resp.url)}: {cut}")
        resp.content = sink.getvalue()

    def _pin(self, host, port, addresses):
        """remember the vetted `addresses` of (host, port) as the most recent
        pin, the oldest no request holds dropped past MAX_PINS; returns every pin for
        CurlOpt.RESOLVE. a host that is an address itself gets no pin
        (_resolve_entry)."""
        entry = _resolve_entry(host, port, addresses)
        if entry:
            self._pins.pop((host, port), None)
            self._pins[(host, port)] = entry
            # curl_cffi reads curl_options once a curl handle is free, so a
            # request waiting for one needs its pin in every later list:
            # evicted, it went out unpinned (review 2026-11-25)
            free = [k for k in self._pins if not self._pins_held[k]]
            for k in free[:max(0, len(self._pins) - MAX_PINS)]:
                del self._pins[k]
        return list(self._pins.values())

    def confines(self, jar):
        """whether the cookie jar `jar` is a login's, held to its sites (_within_login)."""
        return jar is not None and jar in self._confined

    def _within_login(self, s, url):
        """OffLogin when the session `s` holds a login and `url` is on none
        of its sites. every request of a session comes through _hop, so no
        route (a redirect, a toll's page or its own redirects, a warm-up, a
        rescue) sends a login's cookies, or a request it started, anywhere
        else: a toll's 307 posted on to the login's site, and a warm-up's
        redirect went there with its cookies (review 2026-11-29)."""
        jar = getattr(getattr(s, "cookies", None), "jar", None)
        sites = self._confined.get(jar) if jar is not None else None
        if sites is None:
            return
        try:
            host = (urlsplit(url).hostname or "").lower()
        except ValueError:
            host = ""  # no host to read: on none of the sites
        if _site_of(host) not in sites:
            named = ", ".join(sorted(sites)[:8]) + (f" and {len(sites) - 8} more" if len(sites) > 8 else "")
            raise OffLogin(f"{host or 'the address'} is on none of the sites of the session's login ({named}): a "
                           f"session that holds a login (storage_state) sends to those alone; not sent")

    def _login_gate(self, s, jar, url):
        """OffLogin when the request may not go out through the jar `jar`:
        it holds no longer the login LOGIN_JAR names, it holds a login the
        request was not vetted for, or `url` is off the login's sites."""
        want = LOGIN_JAR.get()
        if want is not None and jar is not want:
            raise OffLogin("fresh_session ended the session's login while this request was out: its next request "
                           "is not sent")
        # a login imported while a request vetted without one waited went out with its cookies (review 2026-12-01)
        if want is None and self.confines(jar):
            raise OffLogin("a login came into the session while this request was out: it is not sent")
        self._within_login(s, url)

    async def _hop(self, s, method, url, **kw):
        """one request to `url` through the session `s` that cannot leave the
        public web; redirects are the caller's to follow. the host is put in
        the spelling curl resolves (ascii_host), the url vetted before the
        request goes out (vet_url, a port browsers refuse too), curl pinned
        to exactly the addresses that passed (RESOLVE), so a dns answer that
        changes between the check and the connection (dns rebinding) cannot
        send it to a private address, and the address curl connected to is
        checked again (vet_ip): before any body is read when `stream` is on.
        a connection kept alive from an earlier request was vetted when it
        opened. a pin lasts until the next request to its host re-vets it.
        a jar that holds a login (confines) sends only under LOGIN_JAR set to
        it, as request._exchange sets it for a call vetted as a login's."""
        url = ascii_host(url)
        jar = getattr(getattr(s, "cookies", None), "jar", None)
        self._login_gate(s, jar, url)
        # a name that does not resolve here is a failure at network level too
        with _noted(url):
            host, port, addresses = await vet_url(url)
            if port in BAD_PORTS:
                raise UnsafeUrl(f"{url}: port {port} is one browsers never send http to (mail, ssh, chat and the like)")
            # the session applies curl_options to each new request. the list
            # holds every pin, so a request to another host that sets it
            # meanwhile only adds its own line. RESOLVE is a curl list option
            # and takes a list, whatever curl_cffi's str hint says (verified
            # 2026-09-29: pinned to 1.1.1.1, curl went there)
            # checked again with no await before the jar is counted out: a login imported while vet_url
            # ran went out with this plain request (review 2026-12-01)
            self._login_gate(s, jar, url)
            self._pins_held[(host, port)] += 1
            self._out[jar] += 1
            try:
                s.curl_options[CurlOpt.RESOLVE] = self._pin(host, port, addresses)
                try:
                    resp = await s.request(method, url, allow_redirects=False, **kw)
                except CurlConnectionError as e:
                    if method not in ("GET", "HEAD") or not dropped_connection(e):
                        raise
                    # a browser sends a request again on a new connection when
                    # the kept one turns out closed; this client rested the
                    # engine instead (yahoo, 131 times by 2026-11-30)
                    log.info("net: %s on %s; once more on a new connection", describe(e), brief_url(url))
                    resp = await self._fresh_request(s, method, url, kw)
            finally:
                self._pins_held[(host, port)] -= 1
                if not self._pins_held[(host, port)]:
                    del self._pins_held[(host, port)]
                self._out[jar] -= 1
                if not self._out[jar]:
                    del self._out[jar]
        try:
            vet_ip(url, resp.primary_ip)
        except UnsafeUrl:
            if kw.get("stream"):
                await _close(resp, url)
            raise
        restore_skewed_cookies(s.cookies.jar, resp)
        return resp

    async def _fresh_request(self, s, method, url, kw):
        """`s.request` with curl told to open a new connection for it."""
        self._fresh[id(s)] += 1
        s.curl_options[CurlOpt.FRESH_CONNECT] = 1
        try:
            return await s.request(method, url, allow_redirects=False, **kw)
        finally:
            self._fresh[id(s)] -= 1
            if not self._fresh[id(s)]:
                del self._fresh[id(s)]
                s.curl_options.pop(CurlOpt.FRESH_CONNECT, None)

    async def _follow(self, s, method, url, allow_redirects=True, *, hop=None, **kw):
        """`_hop`, or `hop` (a wrapper of it that takes the same arguments),
        along the redirects as a browser follows them; the one redirect
        follower of request, navigate and repo's transport. a 303 (but to a
        HEAD), or a 301 or 302 answering a POST, becomes a GET without a
        body or its headers (BODY_HEADERS); what was meant for the first
        origin (CROSS_ORIGIN_DROPS, the caller's cookies) does not go to
        another; `params` go with the first hop only, the target carries its
        own query; a streamed redirect is stopped and closed unread. a
        Location that cannot be read is UnsafeUrl, not an internal error
        ("Location: http://[x", 2026-11-24); TooManyRedirects past
        MAX_REDIRECTS."""
        hop = hop or self._hop
        for _ in range(MAX_REDIRECTS + 1):
            resp = await hop(s, method, url, **kw)
            location = resp.headers.get("location")
            if not allow_redirects or resp.status_code not in REDIRECTS or not location:
                return resp
            if kw.get("stream"):
                _stop(resp)
                await _close(resp, url)
            try:
                target = urljoin(url, location)
                same = _origin_key(target) == _origin_key(url)
            except ValueError as e:
                raise UnsafeUrl(f"{brief_url(url)}: the http {resp.status_code} redirect to {location[:200]!r} "
                                f"cannot be read ({e}); not followed") from e
            headers = kw.get("headers") or {}
            if (resp.status_code == 303 and method not in ("GET", "HEAD")) or (resp.status_code in (301, 302) and method == "POST"):
                method = "GET"
                headers = {k: v for k, v in headers.items() if k.lower() not in BODY_HEADERS}
                kw = {**kw, "data": None, "json": None}
            if not same:
                headers = {k: v for k, v in headers.items() if k.lower() not in CROSS_ORIGIN_DROPS}
                kw = {**kw, "cookies": None}
            url, kw = target, {**kw, "headers": headers, "params": None}
        raise TooManyRedirects(f"more than {MAX_REDIRECTS} redirects, last to {brief_url(url)}")

    async def _pass_tolls(self, name, method, url, resp, send, hand_over=None):
        """`resp`, or the answer after paying the tolls it is (tolls.py):
        each paid through the session `name`, then the same request again (or
        the page the toll points to) at once, as a browser goes on. a toll
        paid with something (a proof, a form, a cookie) that is back right
        after its payment, a refresh or redirect back to a page it was
        followed from before, or more than MAX_TOLLS in a row raises Blocked
        naming the toll. another kind of toll on the same page after a
        payment is the next gate, not a refusal (anubis, then akamai).

        a form that submits itself to hand the visitor over to a host that
        `hand_over` fullmatches is not posted: the same request (method,
        path, query, params) goes to that host at once, so no cookie rides a
        form to another site, and the rest of the load stays there. any other
        form to another site stays the Blocked tolls refuses it with. a
        cookie of the caller's that a payment set goes out as the payment set
        it (_unshadowed)."""
        from . import anubis, tolls  # both import net; imported here, on first use
        origin = _origin_key(url)
        paid, followed = [], set()
        while True:
            html = toll_html(resp)
            kind = tolls.detect(resp.status_code, str(resp.url), html) if html else None
            if kind is None:
                break
            page = str(resp.url)
            if kind in tolls.PAID and paid and kind == paid[-1]:
                raise Blocked(f"{tolls.describe(kind)} again right after paying it ({page})")
            if kind not in tolls.PAID and _page_key(page) in followed:
                raise Blocked(f"{tolls.describe(kind)} again right after following it: a loop back to {page}")
            if len(paid) >= MAX_TOLLS:
                raise Blocked(f"still a toll after {len(paid)} in a row ({', '.join(paid)}): {tolls.describe(kind)} at {page}")
            if kind not in tolls.PAID:
                followed.add(_page_key(page))
            held = _snapshot(self.session(name).cookies.jar)
            handed = _handed_to(page, html, hand_over) if kind == tolls.AUTO_FORM else None
            try:
                if kind == tolls.ANUBIS:
                    # a payment skipped because another request of this
                    # session paid while this one waited is a reload, not a
                    # payment: a challenge met on that reload is paid then
                    next_url, skipped = None, not await anubis.pay(self, name, page, html, send["lang"])
                elif handed:
                    # the caller's own request, on the host the form names
                    url, next_url, skipped = urlunsplit(urlsplit(url)._replace(netloc=handed)), None, False
                else:
                    next_url, skipped = await tolls.pay(self, name, page, html, send["lang"], kind,
                                                        bucket=send["bucket"]), False
            except UnsafeUrl as e:
                raise Blocked(f"{tolls.describe(kind)} at {page} leads off the public web; not followed: {e}") from e
            send = _unshadowed(send, held, self.session(name).cookies.jar)
            if send.get("cookies") and _origin_key(next_url or url) != origin:
                send = {**send, "cookies": None}
            if skipped:
                log.info("net: %s reloads %s: another request of the session paid its anubis toll", name,
                         self._logged(name, page))
            else:
                paid.append(kind)
                log.info("net: %s paid a %s toll at %s", name, kind, self._logged(name, page))
            if next_url is None:
                resp = await self._send(name, method, url, spaced=False, **send)
            else:
                resp = await self._send(name, "GET", next_url, spaced=False,
                                        **{**send, "referer": page, "params": None, "data": None, "json_body": None,
                                           "document": True})
        if paid:
            _note(resp, f"paid on the way: {', '.join(tolls.describe(k) for k in paid)}")
        return resp

    async def get(self, name, url, **kw):
        return await self.request(name, "GET", url, **kw)

    async def post(self, name, url, **kw):
        return await self.request(name, "POST", url, **kw)

    async def navigate(self, name, url, *, lang, bucket, max_bytes: int | Callable[[str], tuple[int, str]], readable,
                       spaced=True, impersonate=None, hops=None, cookies=None, sniff=None, spill=None):
        """load an arbitrary page for `fetch`, the way a browser does.

        redirects are followed by _follow rather than by curl, so every hop
        is vetted and pinned (_hop). each hop reads the cookie file first and
        writes its changes back as soon as its headers are in: saved once
        after the whole body, a read of the file by another request of the
        session meanwhile brought back a cookie this answer had just deleted
        (found in review 2026-10-03). the body is streamed (_read) up to
        `max_bytes` (an int, or a callable(content_type) giving (the int, the
        setting the cut note names)), and not
        read at all when `readable(content_type)` says it is not text;
        `sniff(content_type, url, first_bytes)`, asked once SNIFF_BYTES have
        arrived, stops it there when false. spacing is per `bucket` (one per
        host), not per session: two pages on two sites do not wait for each
        other. `hops`, a list, gets (url, status) of every hop in order, the
        last one included; `cookies` go with every hop besides the session's
        own (a frontend's settings). returns (response, body, cut): `body`
        the bytes, or, when `spill(content_type)` says so, a binary file
        rewound for the caller to close (in memory up to SPOOL_MEMORY_BYTES,
        then in the spill folder); `cut` says why it is incomplete ("" when
        whole).
        """
        name = self.session_name(name, impersonate)
        hops = [] if hops is None else hops

        async def hop(s, method, target, **kw):
            s, before = await self._sync_cookies(name)
            # a frontend's settings go with every hop of its load, the hops to another site too
            resp = await self._hop(s, method, target, **{**kw, "cookies": cookies})
            hops.append((target, resp.status_code))
            try:
                await self.save_cookies(name, before)
            except BaseException:
                await _close(resp, target)
                raise
            return resp

        async with (self._slot(bucket) if spaced else nullcontext()):
            started = time.monotonic()
            resp = await self._follow(self.session(name), "GET", url, hop=hop, headers=self.headers(lang), stream=True)
            url = hops[-1][0]
            # a 3xx without a Location is the answer, its body read whatever its type
            redirect = resp.status_code in REDIRECTS
            ctype = (resp.headers.get("content-type") or "").split(";")[0].strip().lower()
            sink = io.BytesIO()
            try:
                # inside the try: a spill folder that cannot be made left
                # the streamed answer open, still downloading (2026-11-24)
                if spill is not None and not redirect and spill(ctype):
                    sink = self._spooled()
                if redirect or readable(ctype):
                    limit, cap = max_bytes(ctype) if callable(max_bytes) else (max_bytes, "")
                    keep = None if sniff is None or redirect else (lambda head, c=ctype, u=url: sniff(c, u, head))
                    size, cut = await _read(resp, limit, self.config.TIMEOUT_S, sink, keep=keep, cap=cap)
                else:
                    _stop(resp)
                    size, cut = 0, f"not downloaded: {ctype}"
            except BaseException:
                sink.close()
                raise
            finally:
                await _close(resp, url)
            log.info("net: %s GET %s -> %d in %.1fs (%d bytes%s)", name, self._logged(name, url), resp.status_code,
                     time.monotonic() - started, size, f", {cut}" if cut else "")
            if isinstance(sink, io.BytesIO):
                body = sink.getvalue()
                sink.close()
            else:
                sink.seek(0)
                body = sink
            return resp, body, cut

    def _spooled(self):
        """a file for one body: in memory up to SPOOL_MEMORY_BYTES, then in
        the spill folder (Http.spill_dir)."""
        self.spill_dir.mkdir(parents=True, exist_ok=True)
        return tempfile.SpooledTemporaryFile(SPOOL_MEMORY_BYTES, dir=str(self.spill_dir))

    # -- warm-up ---------------------------------------------------------

    def _warm_every(self):
        return float(self.config.WARM_UP_EVERY_S)

    def _cold(self, session, url, params=None):
        """whether a warm-up may help a blocked request of `url` through
        `session`: the request is not for the front page itself (opening it
        again proves nothing), and the session has not warmed up on that host
        within WARM_UP_EVERY_S (a failed warm-up counts: trying it again at
        once would only repeat the refusal)."""
        origin = _origin(url)
        if origin is None or (not params and _page_key(origin) == _page_key(url)):
            return False
        last = self._warmed.get((session, (urlsplit(url).hostname or "").lower()))
        return last is None or time.time() - last[0] >= self._warm_every()

    async def warm_up(self, name, url, lang, impersonate=None):
        """open the front page of `url`'s site through the session `name`
        (under the browser profile `impersonate`) the way a person arrives
        before the page they want: no referer, the cookies it sets kept, a
        toll it asks for paid. true when the session is warm for that host:
        now, or by an earlier warm-up that worked within WARM_UP_EVERY_S.
        request() does this on its own when a request is blocked; an engine
        whose site wants it before the first request (amazon's stores) or a
        page fetch that hit a wall calls it itself. spaced like any request
        of the session's bucket."""
        session = self.session_name(name, impersonate)
        host = (urlsplit(url).hostname or "").lower()
        last = self._warmed.get((session, host))
        if last is not None and time.time() - last[0] < self._warm_every():
            return last[1]
        base = name.split("@", 1)[0]
        bucket = f"fetch:{host}" if base == "fetch" else base
        ok, note = await self._warm(session, url, lang, bucket, spaced=True)
        log.info("net: %s warmed up on %s: %s", session, _origin(url), note)
        return ok

    async def _warm(self, session, url, lang, bucket, spaced=False):
        """(worked, what happened) of opening the front page of `url`'s site
        through `session`; the failures as (False, why). loaded with
        navigate, so every hop is vetted like a page fetch's (the session
        may be "fetch", whose hosts are any on the web); a toll on the front
        page is paid once and the page loaded again for the cookies it then
        gives. the pins its hops leave are re-vetted by the next request to
        each host (_hop), so an engine's session keeps none of them for good."""
        from . import tolls  # tolls imports net; imported here, on first use
        if session in self.logins:
            # a front page's redirects and tolls led a login's warm-up to any
            # site, the login's cookies with it (review 2026-11-29)
            return False, "a session that holds a login (storage_state) warms up nowhere"
        origin = _origin(url)
        host = (urlsplit(url).hostname or "").lower()
        self._warmed[(session, host)] = (time.time(), False)

        async def load(target, spaced):
            resp, body, _ = await self.navigate(session, target, lang=lang, bucket=bucket or f"fetch:{host}",
                                                max_bytes=WARM_MAX_BYTES, readable=_htmlish, spaced=spaced)
            ctype = resp.headers.get("content-type") or ""
            html = decode_html(body, ctype) if body and _htmlish(ctype.split(";")[0].strip().lower()) else ""
            return resp, tolls.with_refresh(html, resp.headers.get("refresh")) if html else ""

        try:
            resp, html = await load(origin, spaced)
            kind = tolls.detect(resp.status_code, str(resp.url), html) if html else None
            paid = ""
            if kind:
                next_url = await tolls.pay(self, session, str(resp.url), html, lang, kind, bucket=bucket)
                resp, html = await load(next_url or str(resp.url), False)
                if html and tolls.detect(resp.status_code, str(resp.url), html) == kind:
                    return False, f"the front page's {tolls.describe(kind)} came back after paying it"
                paid = f", paid its {tolls.describe(kind)}"
        except (Blocked, UnsafeUrl) as e:
            return False, str(e)
        except RequestException as e:
            return False, describe(e)
        ok = resp.status_code < 400
        self._warmed[(session, host)] = (time.time(), ok)
        held = sum(1 for c in self.session(session).cookies.jar if host.endswith(c.domain.lstrip(".")))
        return ok, f"http {resp.status_code}{paid}, {held} cookies for {host}"

    async def _retry_warm(self, session, method, url, reason, kw):
        """the request again after its session warmed up on the site's front
        page: (answer, "") or (None, why it still failed, the warm-up named).
        a person who lands on a wall takes a moment before each click."""
        origin = _origin(url)
        await asyncio.sleep(random.uniform(*self.config.JITTER_S))
        ok, note = await self._warm(session, url, kw["lang"], kw["bucket"], spaced=False)
        if not ok:
            log.info("net: %s warm-up on %s failed: %s", session, origin, note)
            return None, f"{reason}; a warm-up on {origin} first failed: {note}"
        log.info("net: %s warmed up on %s (%s), asking again", session, origin, note)
        await asyncio.sleep(random.uniform(*self.config.JITTER_S))
        try:
            resp = await self._request_once(session, method, url, spaced=False, **kw)
        except Blocked as e:
            return None, f"{e} (also after a warm-up on {origin}: {note})"
        _note(resp, f"warmed up on {origin} first ({note})")
        return resp, ""

    async def has_cookie(self, name, cookie_name, domain=None):
        """whether the session `name` holds a cookie, the cookie file included;
        with `domain`, one set for that domain or a subdomain of it."""
        s, _ = await self._sync_cookies(name)
        # at a dot: "notamazon.fr" is no subdomain of "amazon.fr" (review 2026-11-25)
        return any(c.name == cookie_name and (domain is None or c.domain.lstrip(".") == domain
                                              or c.domain.endswith("." + domain))
                   for c in s.cookies.jar)


def _snapshot(jar):
    """(domain, path, name) -> (value, expires, secure) for every cookie."""
    return {(c.domain, c.path, c.name): (c.value, c.expires, bool(c.secure)) for c in jar}


def _unshadowed(send, before, jar):
    """`send` without those of the caller's cookies (send["cookies"]) whose
    name changed in `jar` since the snapshot `before`: what a toll's payment
    set goes out alone. curl sends a caller's cookie as a host-only one ahead
    of the jar's domain cookie of the same name, and google read the
    truncated SOCS of maps.CONSENT_COOKIES before the SOCS its consent
    answer set, and showed the consent page again (/travel/flights,
    2026-11-27)."""
    cookies = send.get("cookies")
    if not cookies:
        return send
    changed = {key[2] for key, value in _snapshot(jar).items() if before.get(key) != value}
    if not changed & set(cookies):
        return send
    return {**send, "cookies": {k: v for k, v in cookies.items() if k not in changed} or None}


def _handed_to(page, html, hosts):
    """the host the form that submits itself on `page` hands the visitor
    over to, when the compiled pattern `hosts` fullmatches it; None
    otherwise (also without `hosts`)."""
    from . import tolls  # tolls imports net; imported here, on first use
    found = tolls.auto_form(page, html) if hosts is not None else None
    host = (urlsplit(found[1]).hostname or "") if found else ""
    return host if host and hosts is not None and hosts.fullmatch(host) else None


# query parameters that carry a secret rather than name a page: a link shared
# with its access token, a signed download, a session. every failed url went
# to archive.org whole, logins and tokens included (2026-10-30 copy's
# review); the page they name is the same without them. the names a part
# match misses (phpsessid, accesstoken) are listed whole, and so are the
# share keys of medium (sk), instagram (igsh, igshid) and reddit (share_id),
# which went to public frontends (review 2026-11-25)
SECRET_PARAM = re.compile(r"(?:^|[_-])(?:token|key|secret|sig|signature|auth|password|passwd|pass|pwd|session|sess|"
                          r"sid|code|ticket|jwt|credential|otp|nonce|apikey|accesskey|sessionid|phpsessid|jsessionid|"
                          r"authtoken|accesstoken)s?(?:$|[_-])|^(?:x-amz-|x-goog-)|^(?:sk|igsh|igshid|share_id)$", re.I)
# x's share links carry the sharer's token as "t" (?s=20&t=...), a name too
# common elsewhere (a video's start time) to count on every site
_X_SITES = ("x.com", "twitter.com")


def secret_param(name, host):
    """whether the query parameter `name` of a url on `host` carries a secret."""
    host = (host or "").lower().rstrip(".")
    return SECRET_PARAM.search(name) is not None or (
        name == "t" and any(host == s or host.endswith("." + s) for s in _X_SITES))


_QUERY_PAIR = re.compile(r"([?&])([^=&#]*)=([^&#]*)")


def _short(url, n=110):
    """`url` for weltsuche.log: tracking parameters dropped, onion addresses
    cut (cut_onions) and the values of secret parameters (secret_param)
    blanked, which the log had kept whole (review 2026-11-25)."""
    url = re.sub(r"[?&](sc|rut|ei|ved|uddg)=[^&]*", "", url)
    try:
        host = urlsplit(url).hostname or ""
    except ValueError:
        host = ""  # a netloc urlsplit cannot read: judged by the names alone
    url = _QUERY_PAIR.sub(lambda m: f"{m[1]}{m[2]}=…" if secret_param(unquote(m[2]), host) else m[0], cut_onions(url))
    return url if len(url) <= n else url[: n - 1] + "…"
