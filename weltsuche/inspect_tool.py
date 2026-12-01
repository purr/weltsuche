"""inspect: open a page in the real browser and list the xhr and fetch calls
its scripts make, each with a ready http_request call that replays it, and
keep what it saw on disk for later.

the page is rendered by browser.render (the same vetting of every request,
the same per-site context, challenge waits and warm-up), with a tap that
records the page's xhr and fetch requests and its websockets while it loads
and for `wait_s` after. `search` first types words into the page's search
box and presses Enter, so the site's own search api is among the calls;
`wait_for` holds the watch until a response whose url it matches came. each
call comes with its method, url, request headers, a body excerpt, status,
content type, size and, for a json answer, its top-level keys and a short
excerpt; each websocket with its frames counted and the first ones shown.

what never reaches the reply: cookie values and anything that looks like a
credential, in the calls and in their answers. a header whose value is one
of the browser's cookies becomes {cookie:NAME} in the replay (http_request
fills it from its jar); any other value withheld (an authorization header,
a header, query parameter or body field named like a secret or holding a
cookie's value, a cookie of another site, a jwt) becomes {withheld:NAME},
named in `withheld`. the values are kept in the process, for the replay
session and the origin (scheme, host and port) each was captured on, and
http_request fills them in for that session and origin alone. the
browser's cookies for the hosts called go into the replay session's jar
(profile firefox, as camoufox is one), so the replay carries them without
the model seeing them; a cookie goes there only within the registrable
domain of a host called.

the capture store (gap 12 of docs/landscape.md): an inspect that opened a
page keeps it under captures/<id>/ in the data folder, the newest
CAPTURES_KEPT of them: capture.json (the page, every matching call up to
KEPT_CALLS with its request and response headers, the sockets, the
browser's cookies and user agent), capture.har (har 1.2: the calls with
their answers' bodies, at most ENTRY_BODY_MAX each and CAPTURE_BYTES_MAX
with the websocket frames in all) and, for other tools (gap 15),
cookies.txt (netscape format, the browser's cookies for the page's site
alone) and user-agent.txt. these files hold the cookie and token values the
page sent, as a browser's har export with sensitive data and the data
folder's cookie files do; no reply shows them. inspect(capture=id) lists a
capture again, capture=id#n reads call n back (its headers, its body, a
curl command or a curl_cffi script; the last three are written to files
beside it, the values in them), and http_request(from_capture=id#n) sends
call n again with only the arguments given there changed (replay).

never raises: every failure is named in `error`, every cut in `notes`.
"""

import asyncio
import base64
import collections
import json
import logging
import os
import re
import secrets
import shlex
import shutil
import sys
import time
from datetime import datetime, timezone
from itertools import pairwise
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, quote, unquote, urlencode, urlsplit, urlunsplit

import regex
from pydantic import BaseModel, Field, TypeAdapter

from . import browser, jsonshape, net, scriptscan
from . import request as request_mod
from .fetch import _TOKEN_SEGMENT, _named_secret, _token_path
from .jsonshape import clip, dumps, parse_json, shape
from .models import NextCall
from .text import decode_html

log = logging.getLogger("weltsuche.inspect")

# how long the page is watched after it loaded, by default and at most
WAIT_S = 6.0
MAX_WAIT_S = 30.0
# the watch ends early once no call has been in flight for this long
QUIET_S = 2.5
POLL_S = 0.25
MAX_CALLS = 20
MAX_CALLS_MAX = 50
MATCH_MAX_CHARS = 300
# `match` and `wait_for` run on each url cut to this length, each search at
# most MATCH_TIMEOUT_S: re had no limit, and a pattern that backtracks held
# the event loop on every url the page called (security review 2026-12-01)
MATCH_URL_CHARS = 1000
MATCH_TIMEOUT_S = 0.25
# one call's request headers, body and response reads together
READ_S = 5.0
HEADER_SHOWN_CHARS = 300
BODY_EXCERPT_CHARS = 500
REPLAY_BODY_CHARS = 20_000
JSON_EXCERPT_CHARS = 600
JSON_KEYS = 40
# a json answer's key paths (json_paths): the levels of keys and of lists
# read, and the most paths kept (docs/landscape.md gap 12: a key skeleton
# of depth 3)
JSON_DEPTH = 3
JSON_PATHS = 40
# a value under a name like a secret is withheld from this length on (a
# country "code=de" is none); a cookie's value is matched from this length on
SECRET_VALUE_CHARS = 8
REPLY_TARGET_CHARS = 150_000
# a line of `endpoints` (its method, host and path; its query's names) and
# of `auth` is cut to this, each part: 50 calls' paths of 20,000 characters
# kept the reply at 1,002,945 (second security review 2026-11-29). no longer
# than SCAN_URL_CHARS, so it never cuts a script endpoint's template
SUMMARY_CHARS = 600
# camoufox is a firefox: its cookies ride on curl's firefox fingerprint
REPLAY_PROFILE = "firefox"
WITHHELD = "<withheld>"

# the capture store: a body is read and kept up to ENTRY_BODY_MAX, a
# capture's bodies and websocket frames together up to CAPTURE_BYTES_MAX
# (scrapling's limits, 1 MiB and 20 MiB, docs/landscape.md gap 12), the
# matching calls up to KEPT_CALLS (the reply lists max_calls of them), the
# newest CAPTURES_KEPT captures
ENTRY_BODY_MAX = 1 << 20
CAPTURE_BYTES_MAX = 20 << 20
KEPT_CALLS = 100
CAPTURES_KEPT = 10
# a browser rescue (browser.read) keeps the last RESCUE_CALLS xhr and fetch
# calls of its page, their answers within RESCUE_BYTES_MAX, and waits at
# most RESCUE_READ_S past the render for the reads still in flight; a read
# that still fails keeps them as a capture and names it in its error (gap 12)
RESCUE_CALLS = 30
RESCUE_BYTES_MAX = 4 << 20
RESCUE_READ_S = 1.0
CAPTURE_VERSION = 1
CAPTURE_REF_CHARS = 20
_CAPTURE_ID = re.compile(r"c[0-9a-f]{8}")
_CAPTURE_REF = re.compile(r"(c[0-9a-f]{8})(?:#(\d{1,4}))?")
# a capture's folder half written (a process killed while writing) goes
# with the next capture written after this long
STALE_TMP_S = 3600
PARTS = ("headers", "body", "curl", "python")
# a body read back goes to a file from this many characters on, never
# inline; the reply then shows its start (a json one trimmed to this)
BODY_INLINE_CHARS = 6000
BODY_FILE_EXCERPT_CHARS = 1000
# a curl or python command writes a body longer than this to a file of its
# own: windows starts a program with at most 32,767 characters of arguments
SCRIPT_BODY_CHARS = 8000
COMMAND_SHOWN_CHARS = 30_000
RESPONSE_HEADERS_KEPT = 100
HEADER_KEPT_CHARS = 8192
# websockets: sockets kept per capture, frames kept per socket, characters
# (a binary frame's bytes) kept per frame, frames shown per socket
SOCKETS_MAX = 10
FRAMES_MAX = 200
FRAME_KEPT_CHARS = 16_384
FRAMES_SHOWN = 4
FRAME_SHOWN_CHARS = 200
# search=: the most characters typed, the pause between two keys, each
# step's bound and the whole typing's
SEARCH_MAX_CHARS = 200
SEARCH_KEY_DELAY_MS = 40
SEARCH_STEP_S = 3.0
SEARCH_S = 15.0
# page_fetch: the page's own fetch of a url, credentials as its scripts send
# them, on firefox's network stack (gap 12: an api that walls plain clients
# answers the page). a refused cors check of a call to another origin comes
# back as the script's error; the browser's answer is listed among the calls
PAGE_FETCH_S = 15.0
_IN_PAGE_FETCH = """async (url) => {
  try {
    const r = await fetch(url, {credentials: "include"});
    return {status: r.status};
  } catch (e) {
    return {error: String(e).slice(0, 200)};
  }
}"""
# the methods from_capture sends again without being named: what a page
# loads with, and a post (said in the reply); a captured put, patch or
# delete goes out only with its method given
REPLAYED = ("GET", "HEAD", "OPTIONS", "POST")
# the script scan (scriptscan.scan): its whole time, the page and its scripts
# together, within the deadline; with scripts=true it reads the page as the
# browser rendered it, after the render, which leaves it SCAN_MIN_S. in place
# of a browser that cannot run it reads the page itself, unasked
# (SCAN_WITHOUT_BROWSER), begun only with SCAN_MIN_S left. the reply lists
# SCAN_ENDPOINTS_MAX endpoints of what the scan found, the strongest first
SCAN_S = 40.0
SCAN_MIN_S = 8.0
SCAN_WITHOUT_BROWSER = True
SCAN_ENDPOINTS_MAX = 40
# what a hostile page names is cut short: a script's address shown to
# SCAN_SHOWN_CHARS, an endpoint whose url runs past SCAN_URL_CHARS left out,
# SEARCH_KEYS_MAX search keys listed (90 of them made a reply of 326,545
# characters, security review 2026-11-29)
SCAN_SHOWN_CHARS = 300
SCAN_URL_CHARS = 600
SEARCH_KEYS_MAX = 5
# the accept header of an endpoint's replay, axios' own: an api answers a
# script's request, which http_request then sends as a script would
SCAN_ACCEPT = "application/json, text/plain, */*"

_CAPTURED = ("xhr", "fetch")
# headers http_request writes itself for the profile and the kind of request
_LEFT_OUT = frozenset(("host", "accept-encoding", "accept-language", "cookie", "priority", "dnt", "sec-gpc",
                       "upgrade-insecure-requests", "pragma", "cache-control", "sec-fetch-dest", "sec-fetch-mode",
                       "sec-fetch-site", "sec-fetch-user")) | request_mod._CURL_WRITES
_ALWAYS_SECRET = frozenset(("authorization", "proxy-authorization"))
_SECRET_NAME = re.compile(r"csrf|xsrf|token|secret|session|signature|passw|jwt|api[-_]?key|access[-_]?key|"
                          r"(?:^|[-_])(?:auth|key|sig|sid)(?:$|[-_])", re.I)
_JWT = re.compile(r"eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.")
_JWT_WHOLE = re.compile(r"eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]*")
_COOKIE_NAME = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+")
_REF_UNSAFE = re.compile(r"[^A-Za-z0-9_.-]+")
_BOUNDARY = re.compile(r'boundary="?([^";]+)"?', re.I)
_PART_NAME = re.compile(r'\bname="([^"]*)"', re.I)
# where search= types: the page's search box by its role (an
# input[type=search] has it), then the names search fields carry; a site
# that shows its box behind a button (algolia docsearch's "Search") has
# that button pressed first
_SEARCH_NAMES = ("q", "query", "search", "s", "keyword", "keywords", "term")
_SEARCH_FIELDS = ", ".join(f"input[name={n}]" for n in _SEARCH_NAMES)
_SEARCH_BUTTON = re.compile(r"search|such|recherch|busca|cerca|zoek|szukaj|hledat|поиск|搜索|検索|검색", re.I)
# a path segment that is an id, written {id} in an endpoint: digits, a
# uuid, long hex, or a long run of letters and digits with both in it
_ID_SEGMENT = re.compile(r"\d+|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}|[0-9a-f]{16,}|"
                         r"(?=[\w-]*\d)(?=[\w-]*[a-z])[\w-]{20,}", re.I)
_GRAPHQL_OP = re.compile(r"\b(?:query|mutation|subscription)\s+([A-Za-z_]\w*)")


class _Vault:
    """the values withheld from one host's calls, each under the placeholder
    the replay carries ({withheld:NAME}), which http_request fills in."""

    def __init__(self):
        self.values = {}

    def ref(self, label, value):
        # one name for one value, wherever the call carries it
        for name, held in self.values.items():
            if held == value:
                return "{withheld:%s}" % name
        base = (_REF_UNSAFE.sub("-", label).strip("-.") or "value")[:60]
        name, n = base, 1
        while self.values.get(name, value) != value:
            n += 1
            name = f"{base}-{n}"
        self.values[name] = value
        return "{withheld:%s}" % name


class _Kept(dict):
    """one inspect's vaults by origin (as _calls gives them) that the script
    scan adds to: a vault it opens for an origin the calls did not reach
    starts with what keep_withheld holds there for the session, so keeping it
    keeps both. a query value the scan withheld replaced an earlier capture's
    header for that origin, whose replay was then refused (second security
    review 2026-11-29)."""

    def __init__(self, rt, session, vaults=()):
        super().__init__(vaults)
        self.held, self.session = request_mod._state(rt).withheld, session

    def setdefault(self, origin, vault=None, /):
        if origin not in self:
            vault = _Vault() if vault is None else vault
            vault.values = {**self.held.get((self.session, origin), {}), **vault.values}
            self[origin] = vault
        return self[origin]


class Call(BaseModel):
    """one xhr or fetch call of the page, numbered in the order it was sent.
    `graphql` names the graphql operation it sends. `json_paths` are the
    key paths of a nested json answer (items[].id), as json_path reads them.
    `replay` is the http_request call that sends it again."""
    n: int
    type: str
    method: str
    url: str
    status: int | None = None
    content_type: str = ""
    size: int | None = None
    request_headers: dict[str, str] = Field(default_factory=dict)
    cookies_sent: list[str] = Field(default_factory=list)
    request_body: str = ""
    graphql: str = ""
    json_keys: list[str] = Field(default_factory=list)
    json_paths: list[str] = Field(default_factory=list)
    json_excerpt: str = ""
    error: str = ""
    withheld: list[str] = Field(default_factory=list)
    replay: dict[str, Any] = Field(default_factory=dict)


class Socket(BaseModel):
    """a websocket the page opened: its frames counted whole, the first
    FRAMES_SHOWN shown (their values withheld as a call's are), every kept
    one in the capture's har."""
    n: int
    url: str
    sent: int = 0
    received: int = 0
    closed: bool = False
    error: str = ""
    frames: list[str] = Field(default_factory=list)


class ScriptEndpoint(BaseModel):
    """an api endpoint the page or its scripts name, read from their text
    without running them (the script scan): `template` as `endpoints` writes
    one (the method when the code shows it, {id} for a part the code adds at
    run time, {host} for a base url it names by a variable, the query's
    parameter names), `how` the code it was found in (fetch(, xhr open(,
    axios.get(, a quoted path), `found_in` the script or the page, `replay`
    the http_request call when the whole url is known."""
    template: str
    how: str = ""
    found_in: str = ""
    replay: dict[str, Any] = Field(default_factory=dict)


class SearchKey(BaseModel):
    """a public search key the page or its scripts carry: algolia's,
    typesense's or meilisearch's, shipped to every visitor's browser and
    read-only by design. its app id, host and index are shown, the key
    itself never; `replay` asks the index as the site's search box does,
    the key as {withheld:NAME}, which http_request fills in for that host
    alone. `note` says what was not found beside the key."""
    kind: str
    app_id: str = ""
    host: str = ""
    index: str = ""
    found_in: str = ""
    note: str = ""
    replay: dict[str, Any] = Field(default_factory=dict)


class InspectReply(BaseModel):
    """`calls` the page's xhr and fetch calls that matched (at most
    max_calls); `seen` how many it made, `matched` how many of them matched.
    `endpoints` the calls by endpoint (ids in the path as {id}, the query's
    parameter names), `auth` the headers named like credentials and the
    cookies they sent, each with the calls that sent it. `sockets` its
    websockets. `session` is the http_request session the replays use, its
    jar holding the browser's cookies for the hosts called
    (`cookies_imported`). `capture` is the id the capture is kept under, in
    `capture_dir`. with scripts=true, or when the browser cannot run, the
    script scan's `scripts` (what it read), `script_endpoints` and
    `search_keys`."""
    url: str
    final_url: str = ""
    status: int | None = None
    title: str = ""
    error: str = ""
    seen: int = 0
    matched: int = 0
    endpoints: list[str] = Field(default_factory=list)
    auth: list[str] = Field(default_factory=list)
    calls: list[Call] = Field(default_factory=list)
    sockets: list[Socket] = Field(default_factory=list)
    scripts: list[str] = Field(default_factory=list)
    script_endpoints: list[ScriptEndpoint] = Field(default_factory=list)
    search_keys: list[SearchKey] = Field(default_factory=list)
    session: str = ""
    cookies_imported: int = 0
    capture: str = ""
    capture_dir: str = ""
    notes: list[str] = Field(default_factory=list)
    timing_ms: int = 0


class CaptureReply(BaseModel):
    """one call of a capture read back from disk: nothing is opened or sent.
    `what` names the call; part headers gives `call` as inspect lists it
    (its headers shown, its replay) with `response_headers` and
    `cookies_set`; part body the answer in `body_json` or `body`, or its
    start there and all of it in `file`; part curl or python the command in
    `command`, secrets as the replay's placeholders, and in `file` the
    command with the values in them, to run."""
    capture: str
    part: str = ""
    path: str = ""
    error: str = ""
    what: str = ""
    call: Call | None = None
    response_headers: dict[str, str] = Field(default_factory=dict)
    cookies_set: list[str] = Field(default_factory=list)
    content_type: str = ""
    size: int | None = None
    body: str = ""
    body_json: Any = None
    command: str = ""
    file: str = ""
    notes: list[str] = Field(default_factory=list)
    timing_ms: int = 0


class _Unread(Exception):
    """a capture or a call of one that cannot be read back or sent again;
    the message is the reply's error, after "not read: " or "not sent: "."""


_Asked = collections.namedtuple("_Asked", "resource_type method url")
# what capture.json keeps of a call: all a replay and the har are made from
_RECORD = ("type", "method", "url", "headers", "body", "binary_body", "status", "content_type", "size", "error",
           "response_headers", "timing", "started", "kept")


class _Entry:
    def __init__(self, request):
        self.request = request
        self.type = request.resource_type
        self.method = request.method
        self.url = request.url
        self.headers = {}
        self.body = None
        self.binary_body = False
        self.status = None
        self.content_type = ""
        self.size = None
        self.answer = b""
        self.error = ""
        self.done = False
        self.response_headers = []
        self.timing = {}
        self.started = time.time()
        # why the answer's body is not in the capture, or ""
        self.kept = ""
        # let go of for a later call (a rescue keeps the last ones)
        self.dropped = False

    def record(self):
        return {k: getattr(self, k) for k in _RECORD}

    @classmethod
    def restored(cls, rec):
        """a call as capture.json keeps it; _Unread for a broken one."""
        try:
            entry = cls(_Asked(str(rec["type"]), str(rec["method"]), str(rec["url"])))
            entry.request = None
            for key in _RECORD[3:]:
                if key in rec:
                    setattr(entry, key, rec[key])
            entry.headers = {str(k).lower(): str(v) for k, v in dict(entry.headers or {}).items()}
            entry.response_headers = [(str(k), str(v)) for k, v in entry.response_headers or []]
        except (KeyError, TypeError, ValueError) as e:
            raise _Unread(f"its capture.json holds a call it cannot read ({type(e).__name__}: {clip(e, 120)})") from None
        entry.done = True
        return entry


class _Socket:
    """a websocket of the page while it is watched: frames counted, the
    first FRAMES_MAX kept (FRAME_KEPT_CHARS each)."""

    def __init__(self, url):
        self.url, self.started = url, time.time()
        self.sent = self.received = self.dropped = 0
        self.frames = []
        self.closed, self.error = False, ""

    def close(self):
        self.closed = True

    def fail(self, error):
        self.error = clip(error, 200)

    def record(self, frames=None):
        return {"url": self.url, "started": self.started, "sent": self.sent, "received": self.received,
                "dropped": self.dropped, "closed": self.closed, "error": self.error,
                "frames": self.frames if frames is None else self.frames[:frames]}

    @classmethod
    def restored(cls, rec):
        try:
            sock = cls(str(rec["url"]))
            sock.started = float(rec.get("started") or 0)
            sock.sent, sock.received = int(rec.get("sent") or 0), int(rec.get("received") or 0)
            sock.dropped = int(rec.get("dropped") or 0)
            sock.closed, sock.error = bool(rec.get("closed")), str(rec.get("error") or "")
            sock.frames = [f for f in rec.get("frames") or [] if isinstance(f, dict)]
        except (KeyError, TypeError, ValueError) as e:
            raise _Unread(f"its capture.json holds a websocket it cannot read ({type(e).__name__}: {clip(e, 120)})") \
                from None
        return sock


class _Capture:
    """the tap browser.render calls: attach before the page loads, linger
    after, while the page is still open. it keeps the first `calls_kept`
    matching calls (the last ones with `keep_last`), their answers and the
    websocket frames within `bytes_max`, and waits `read_wait_s` at most for
    the reads still in flight when the watch ends. `page_fetch` is a url the
    page fetches itself once it loaded."""

    def __init__(self, pattern, wait_s, wait_for=None, search=None, page_fetch=None):
        self.pattern, self.wait_s, self.wait_for, self.search = pattern, wait_s, wait_for, search
        self.page_fetch = page_fetch
        self.calls_kept, self.keep_last, self.bytes_max, self.read_wait_s = KEPT_CALLS, False, CAPTURE_BYTES_MAX, READ_S + 1
        self._reset()

    def _reset(self):
        self.entries, self.by_request, self.sockets = [], {}, []
        self.seen = self.matched = self.sockets_seen = self.sockets_left = 0
        self.in_flight, self.tasks = set(), set()
        self.last_event = time.monotonic()
        self.cookies, self.title, self.notes = [], "", []
        # bytes of bodies and frames read so far, against CAPTURE_BYTES_MAX
        self.kept_bytes = 0
        # the url of the first response wait_for matched, and when
        self.waited, self.waited_at = None, 0.0
        self.searched_from = ""
        self.page_url = ""
        self.started = time.time()
        # the arguments (match, wait_for) whose search ran out of time once
        self.spent = set()

    def _finds(self, rx, name, url):
        """whether `rx` finds in `url`. a search past MATCH_TIMEOUT_S spends
        the pattern: it finds nothing from then on, and a note says so."""
        if name in self.spent:
            return False
        try:
            return rx.search(url[:MATCH_URL_CHARS], timeout=MATCH_TIMEOUT_S) is not None
        except TimeoutError:
            self.spent.add(name)
            self.notes.append(f"{name} {clip(rx.pattern, 80)!r} ran past {MATCH_TIMEOUT_S}s on one url and was "
                              f"dropped: it matched nothing from then on (it backtracks, like .*a.*b.*c or (a|aa)+); "
                              f"a narrower pattern (/api/, graphql) matches at once")
            return False

    def attach(self, page):
        # a render that starts again after a crash attaches to its new page
        self._reset()
        page.on("request", self._on_request)
        page.on("requestfinished", self._on_finished)
        page.on("requestfailed", self._on_failed)
        page.on("response", self._on_response)
        page.on("websocket", self._on_socket)

    def _on_request(self, request):
        if request.resource_type not in _CAPTURED or not request.url.startswith(("http:", "https:")):
            return
        self.seen += 1
        self.in_flight.add(request)
        self.last_event = time.monotonic()
        if self.pattern is not None and not self._finds(self.pattern, "match", request.url):
            return
        self.matched += 1
        if len(self.entries) >= self.calls_kept:
            if not self.keep_last:
                return
            old = self.entries.pop(0)
            old.dropped = True
            self.by_request.pop(old.request, None)
            self.kept_bytes -= len(old.answer)
        entry = _Entry(request)
        self.entries.append(entry)
        self.by_request[request] = entry

    def _on_response(self, response):
        if self.wait_for is not None and self.waited is None and self._finds(self.wait_for, "wait_for", response.url):
            self.waited, self.waited_at = response.url, time.monotonic()
            self.last_event = time.monotonic()

    def _on_socket(self, ws):
        self.sockets_seen += 1
        self.last_event = time.monotonic()
        if self.pattern is not None and not self._finds(self.pattern, "match", ws.url):
            return
        if len(self.sockets) >= SOCKETS_MAX:
            self.sockets_left += 1
            return
        sock = _Socket(ws.url)
        self.sockets.append(sock)
        ws.on("framesent", lambda payload: self._frame(sock, "send", payload))
        ws.on("framereceived", lambda payload: self._frame(sock, "receive", payload))
        ws.on("close", lambda _ws: sock.close())
        ws.on("socketerror", sock.fail)

    def _frame(self, sock, kind, payload):
        self.last_event = time.monotonic()
        if kind == "send":
            sock.sent += 1
        else:
            sock.received += 1
        binary = not isinstance(payload, str)
        data = (base64.b64encode(bytes(payload[:FRAME_KEPT_CHARS])).decode("ascii") if binary
                else payload[:FRAME_KEPT_CHARS])
        if len(sock.frames) >= FRAMES_MAX or self.kept_bytes + len(data) > self.bytes_max:
            sock.dropped += 1
            return
        self.kept_bytes += len(data)
        sock.frames.append({"type": kind, "time": time.time(), "opcode": 2 if binary else 1, "data": data,
                            "cut": len(payload) > FRAME_KEPT_CHARS})

    def _ended(self, request, failure=""):
        self.in_flight.discard(request)
        self.last_event = time.monotonic()
        entry = self.by_request.get(request)
        if entry is None or entry.done:
            return
        entry.done = True
        if failure:
            entry.error = f"failed in the browser: {clip(failure, 200)}"
        task = asyncio.ensure_future(self._read(entry, answered=not failure))
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    def _on_finished(self, request):
        self._ended(request)

    def _on_failed(self, request):
        self._ended(request, request.failure or "no reason given")

    async def _read(self, entry, answered):
        error, _ = browser._errors()
        try:
            async with asyncio.timeout(READ_S):
                entry.headers = await entry.request.all_headers()
                try:
                    entry.body = entry.request.post_data
                except UnicodeDecodeError:
                    entry.binary_body = True
                if not answered:
                    return
                resp = await entry.request.response()
                if resp is None:
                    entry.error = entry.error or "no response"
                    return
                entry.status = resp.status
                entry.content_type = (resp.headers.get("content-type") or "").split(";")[0].strip().lower()
                length = resp.headers.get("content-length")
                entry.size = int(length) if length and length.isdigit() else None
                entry.response_headers = [(h["name"], clip(h["value"], HEADER_KEPT_CHARS))
                                          for h in (await resp.headers_array())[:RESPONSE_HEADERS_KEPT]]
                entry.timing = dict(entry.request.timing or {})
                if entry.status in net.REDIRECTS:
                    return
                expected = entry.size
                if expected is None:
                    # no content-length: body() pulled any size out of the browser before it was let go; the
                    # bytes the browser received say it first (security review 2026-12-01)
                    expected = (await entry.request.sizes()).get("responseBodySize")
                    if not isinstance(expected, int):
                        entry.kept = "its size is not known, and a body of no known size is not kept"
                        return
                if expected > ENTRY_BODY_MAX:
                    entry.kept = f"{expected:,} bytes, past the {ENTRY_BODY_MAX:,} a body is kept"
                    return
                if self.kept_bytes + expected > self.bytes_max:
                    entry.kept = f"past the {self.bytes_max:,} bytes a capture keeps of bodies and frames"
                    return
                answer = await resp.body()
                entry.size = len(answer)
                if len(answer) > ENTRY_BODY_MAX:
                    # no content-length told it before: read, then let go
                    entry.kept = f"{len(answer):,} bytes, past the {ENTRY_BODY_MAX:,} a body is kept"
                    return
                if entry.dropped:
                    return  # a later call took its place while it was read
                entry.answer = answer
                self.kept_bytes += len(answer)
        except TimeoutError:
            entry.error = entry.error or f"its headers or answer were not readable within {READ_S:.0f}s"
        except error as e:
            # a body playwright keeps no copy of (a redirect, a page that moved on)
            entry.error = entry.error or f"its answer could not be read out of the browser ({browser._first_line(e)})"

    async def _type_search(self, page, end):
        """type `search` into the page's search box and press Enter; notes
        say where, or why not."""
        error, _ = browser._errors()
        if end - time.monotonic() < 2 * SEARCH_STEP_S + 2:
            self.notes.append("search: no time left to type into the page")
            return
        step = SEARCH_STEP_S * 1000
        how = ""
        try:
            async with asyncio.timeout(min(SEARCH_S, end - time.monotonic() - 2)):
                box, how = await _search_box(page)
                if box is None:
                    button = page.get_by_role("button", name=_SEARCH_BUTTON).filter(visible=True).first
                    if await button.count():
                        await button.click(timeout=step)
                        await asyncio.sleep(0.5)
                        box, how = await _search_box(page)
                        how = f"{how}, behind its search button"
                if box is None:
                    self.notes.append(f"search: the page shows no search box (no searchbox role, no input named "
                                      f"{', '.join(_SEARCH_NAMES[:-1])} or {_SEARCH_NAMES[-1]}), not even behind a "
                                      f"search button")
                    return
                await box.click(timeout=step)
                await box.fill("", timeout=step)
                await box.press_sequentially(self.search, delay=SEARCH_KEY_DELAY_MS,
                                             timeout=step + len(self.search or "") * SEARCH_KEY_DELAY_MS)
                self.searched_from = page.url
                await box.press("Enter", timeout=step)
        except TimeoutError:
            self.notes.append(f"search: {how or 'the search box'} did not take the words within {SEARCH_S:.0f}s")
            return
        except error as e:
            if browser._crashed(e):
                raise
            self.notes.append(f"search: typing into {how or 'the page'} failed ({browser._first_line(e)})")
            return
        self.last_event = time.monotonic()
        self.notes.append(f"search: typed {clip(self.search, 80)!r} into {how} and pressed Enter")

    async def _fetch_in_page(self, page, end):
        """fetch page_fetch from inside the page, as its scripts fetch: on the
        browser's own network stack, with the page's cookies; the tap lists
        the call. notes say how it went."""
        error, _ = browser._errors()
        shown = clip(_url(self.page_fetch, [], [], _Vault())[0], 300)
        if end - time.monotonic() < 4:
            self.notes.append("page_fetch: no time left to fetch from the page")
            return
        try:
            async with asyncio.timeout(min(PAGE_FETCH_S, end - time.monotonic() - 2)):
                got = await page.evaluate(_IN_PAGE_FETCH, self.page_fetch)
        except TimeoutError:
            self.notes.append(f"page_fetch: {shown} gave the page no answer within {PAGE_FETCH_S:.0f}s")
            return
        except error as e:
            if browser._crashed(e):
                raise
            self.notes.append(f"page_fetch: the page could not fetch {shown} ({browser._first_line(e)})")
            return
        self.last_event = time.monotonic()
        if isinstance(got, dict) and got.get("error"):
            self.notes.append(f"page_fetch: the page's fetch of {shown} failed in its script ({clip(got['error'], 200)}): "
                              f"a call to another origin needs that api's cors consent; an answer that came is among "
                              f"the calls")
        else:
            self.notes.append(f"page_fetch: the page fetched {shown} itself (http "
                              f"{got.get('status') if isinstance(got, dict) else '?'})")

    async def linger(self, page, end):
        error, _ = browser._errors()
        if self.search:
            await self._type_search(page, end)
        if self.page_fetch:
            await self._fetch_in_page(page, end)
        if self.wait_for is not None:
            began, stop = time.monotonic(), min(end - 2, time.monotonic() + MAX_WAIT_S)
            while self.waited is None and time.monotonic() < stop:
                await asyncio.sleep(POLL_S)
            if self.waited is None:
                self.notes.append(f"no response matched wait_for {clip(self.wait_for.pattern, 80)!r} within "
                                  f"{time.monotonic() - began:.0f}s of waiting")
            else:
                self.notes.append(f"wait_for {clip(self.wait_for.pattern, 80)!r}: "
                                  f"{clip(_url(self.waited, [], [], _Vault())[0], 200)} answered")
        stop = min(end - 2, time.monotonic() + self.wait_s)
        while time.monotonic() < stop:
            if not self.in_flight and time.monotonic() - self.last_event >= QUIET_S:
                break
            await asyncio.sleep(POLL_S)
        pending = [e for e in self.entries if not e.done]
        for entry in pending:
            entry.done = True
            entry.error = f"no answer within the watch ({self.wait_s:.0f}s after the load)"
            task = asyncio.ensure_future(self._read(entry, answered=False))
            self.tasks.add(task)
            task.add_done_callback(self.tasks.discard)
        if self.tasks:
            tasks = list(self.tasks)
            _, late = await asyncio.wait(tasks, timeout=max(0.5, min(self.read_wait_s, end - time.monotonic())))
            for task in late:
                task.cancel()
            if late:
                self.notes.append(f"{len(late)} call(s) could not be read out of the browser in time")
        if self.searched_from:
            try:
                # the search's Enter may have begun a page load: its title and cookies come from the page it led to
                await page.wait_for_load_state("domcontentloaded", timeout=SEARCH_STEP_S * 1000)
            except error as e:
                if browser._crashed(e):
                    raise
        try:
            self.cookies = await page.context.cookies()
            self.title = await page.title()
            self.page_url = page.url
        except error as e:
            if browser._crashed(e):
                raise
            self.notes.append(f"the browser's cookies were not readable ({browser._first_line(e)}); the replays "
                              f"go without them")
        if self.searched_from and self.page_url and not browser._same_page(self.page_url, self.searched_from):
            self.notes.append(f"search: after Enter the page is at {clip(_url(self.page_url, [], [], _Vault())[0], 300)} "
                              f"(fetch reads it; an address that holds the words is the site's search url)")


class RescueTap(_Capture):
    """the tap of a browser rescue (browser.read): the page's last
    RESCUE_CALLS xhr and fetch calls, nothing watched past the render; a
    read that still fails keeps them (keep_rescue)."""

    def __init__(self):
        super().__init__(None, 0.0)
        self.calls_kept, self.keep_last, self.bytes_max, self.read_wait_s = (RESCUE_CALLS, True, RESCUE_BYTES_MAX,
                                                                             RESCUE_READ_S)


async def _search_box(page):
    """(the first visible search box of the page, how it was found), or
    (None, "")."""
    for how, loc in (("its searchbox", page.get_by_role("searchbox")),
                     ("its search field", page.locator(_SEARCH_FIELDS))):
        box = loc.filter(visible=True).first
        if await box.count():
            return box, how
    return None, ""


# -- turning a captured call into a reply entry ---------------------------------------

def _refs(url, cookie_header, cookies):
    """(value, cookie name, fillable) for every cookie a call to `url` sent
    (`cookie_header`) and every cookie the context holds, longest value
    first, so a value inside another is replaced last. fillable: http_request
    fills it for the call's url from the replay's jar ({cookie:NAME}). kept
    to the call's host, the value of the site's own cookie a script carried
    to another host was shown and replayed as it was (review 2026-11-27)."""
    parts = urlsplit(url)
    host, https = (parts.hostname or "").lower(), parts.scheme in ("https", "wss")
    out = {}
    for pair in (cookie_header or "").split(";"):
        name, eq, value = pair.strip().partition("=")
        if eq and name:
            out.setdefault(value, (name, True))
    for c in cookies:
        value, name = c.get("value") or "", c.get("name") or ""
        fillable = _bound(host, c.get("domain") or "") and (https or not c.get("secure"))
        if name and (value not in out or (fillable and not out[value][1])):
            out[value] = (name, fillable)
    return sorted(((v, n, f) for v, (n, f) in out.items() if len(v) >= SECRET_VALUE_CHARS),
                  key=lambda p: -len(p[0]))


def _domain_matches(host, domain):
    domain = domain.lower().lstrip(".")
    return bool(domain) and (host == domain or host.endswith("." + domain))


def _bound(host, domain):
    """whether a cookie of `domain` goes with calls to `host`: it matches the
    host, within the host's registrable domain. a cookie set for a public
    suffix (co.uk, github.io) matches every site under it, and the replay's
    jar would have sent it to them all; a jar's cookies never go to another
    registrable domain (gap 12)."""
    if not _domain_matches(host, domain):
        return False
    site, own = browser.site_of(host), domain.lower().lstrip(".")
    return own == site or own.endswith("." + site)


def _cookie_names(entry):
    names = [p.strip().partition("=")[0] for p in (entry.headers.get("cookie") or "").split(";")]
    return list(dict.fromkeys(n for n in names if n))


def _secret(name, value):
    low = name.lower()
    return (low in _ALWAYS_SECRET or bool(_JWT.search(value))
            or (len(value) >= SECRET_VALUE_CHARS and bool(_SECRET_NAME.search(low))))


def _with_refs(value, refs):
    """(`value` with every cookie value in it written as {cookie:NAME}, what
    it holds besides the cookie values, the names that could not be written
    so: a character a ref cannot hold, or a cookie the replay's jar cannot
    fill for the call)."""
    rest, unnamed = value, []
    for cv, cn, fillable in refs:
        if cv in value:
            rest = rest.replace(cv, "")
            if fillable and _COOKIE_NAME.fullmatch(cn):
                value = value.replace(cv, "{cookie:%s}" % cn)
            else:
                unnamed.append(cn)
    return value, rest, unnamed


def _headers(entry, refs, withheld, vault):
    """(the headers shown, the headers the replay sends)."""
    shown, replay = {}, {}
    for name, value in entry.headers.items():
        low = name.lower()
        if low == "cookie":
            continue
        sent = low not in _LEFT_OUT and not low.startswith("sec-ch-") and not low.startswith(":")
        if low == "referer":
            # its query is the page's: a ?session_token= was shown and replayed (review 2026-11-27)
            shown[name], url = _url(value, refs, withheld, vault, "referer")
            if sent:
                replay[name] = url
            continue
        filled, rest, unnamed = _with_refs(value, refs)
        # judged by what it holds besides the cookie values: an authorization
        # header that held a jwt next to a cookie's value was shown and
        # replayed whole, the cookie written as a ref (review 2026-11-27)
        if unnamed or _secret(low, rest):
            shown[name] = WITHHELD
            if sent:
                replay[name] = vault.ref(f"header.{low}", value)
            withheld.append(f"header {name}: value withheld" + (f" (holds the cookie {unnamed[0]})" if unnamed else "")
                            + (f"; the replay sends it as {replay[name]}" if sent else ""))
            continue
        shown[name] = clip(filled, HEADER_SHOWN_CHARS)
        if sent:
            replay[name] = filled
    return shown, replay


def _cookie_valued(value, refs):
    return any(cv in value for cv, _, _ in refs)


def _secret_field(name, value, refs):
    """whether the value of a json, form or multipart field is withheld:
    named like a secret (from SECRET_VALUE_CHARS on), or holding a cookie's
    value or a jwt."""
    return ((len(value) >= SECRET_VALUE_CHARS and (net.secret_param(name, "") or bool(_SECRET_NAME.search(name))))
            or _cookie_valued(value, refs) or bool(_JWT.search(value)))


def _url(url, refs, withheld, vault, label="query"):
    """(the url shown, the url the replay sends): a query parameter that
    looks like a credential or carries a cookie's value is shown as name=…
    and sent as {withheld:<label>.NAME}. a login in the address and the
    fragment are in neither."""
    parts = urlsplit(url)
    host = parts.hostname or ""
    netloc = parts.netloc.rpartition("@")[2]
    shown, sent = [], []
    for piece in parts.query.split("&") if parts.query else []:
        name, eq, value = piece.partition("=")
        plain = unquote(value)
        if eq and len(plain) >= SECRET_VALUE_CHARS and (net.secret_param(unquote(name), host)
                                                         or _cookie_valued(plain, refs) or _JWT.search(plain)):
            shown.append(f"{name}=…")
            ref = vault.ref(f"{label}.{unquote(name)}", value)
            sent.append(f"{name}={ref}")
            withheld.append(f"{label} parameter {clip(unquote(name), 60)}: value withheld; the replay sends it as {ref}")
            continue
        shown.append(piece)
        sent.append(piece)
    base = (parts.scheme, netloc, parts.path, "", "")
    return (urlunsplit(base[:3] + ("&".join(shown), "")), urlunsplit(base[:3] + ("&".join(sent), "")))


def _scrub_json(value, refs, withheld, vault, path=""):
    """(the json shown, the json the replay sends)."""
    if isinstance(value, dict):
        pairs = {k: _scrub_json(v, refs, withheld, vault, f"{path}.{k}" if path else str(k)) for k, v in value.items()}
        return {k: p[0] for k, p in pairs.items()}, {k: p[1] for k, p in pairs.items()}
    if isinstance(value, list):
        pairs = [_scrub_json(v, refs, withheld, vault, f"{path}[{i}]") for i, v in enumerate(value)]
        return [p[0] for p in pairs], [p[1] for p in pairs]
    if isinstance(value, str) and _secret_field(path.rpartition(".")[2], value, refs):
        ref = vault.ref(f"json.{path}", value)
        withheld.append(f"json body field {clip(path, 100)}: value withheld; the replay sends it as {ref}")
        return WITHHELD, ref
    return value, value


def _scrubbed(value, refs, withheld, vault):
    """_scrub_json's pair, or None for json nested deeper than JSON_MAX_DEPTH:
    the replay carries the value whole, and pydantic refuses to serialize a
    reply about 98 levels deep (measured 2026-12-01), so a deeper body broke
    the whole inspect reply."""
    if jsonshape.deeper_than(value, jsonshape.JSON_MAX_DEPTH):
        return None
    return _scrub_json(value, refs, withheld, vault)


def _scrub_text(text, refs):
    """`text` as a reply may show it: json with its values withheld as an
    answer's are, anything else with each cookie value and jwt in it
    written as <withheld>."""
    if text.lstrip()[:1] in ("{", "["):
        try:
            value, _ = parse_json(text)
        except ValueError:
            value = None
        if isinstance(value, (dict, list)):
            pair = _scrubbed(value, refs, [], _Vault())
            return dumps(pair[0]) if pair is not None else "(json nested too deep to look through for secrets)"
    for cv, _, _ in refs:
        text = text.replace(cv, WITHHELD)
    return _JWT_WHOLE.sub(WITHHELD, text)


def _multipart(text, boundary, refs, withheld, vault):
    """(shown, replayed) of a multipart/form-data body: each field that
    _secret_field withholds as <withheld> and as its {withheld:form.NAME}.
    only cookie values and jwts were taken out of one, so a password field
    was shown and replayed (review 2026-11-27)."""
    delimiter = "--" + boundary
    pieces = text.split(delimiter)
    shown, sent = pieces[:1], pieces[:1]
    for piece in pieces[1:]:
        head, sep, value = piece.partition("\r\n\r\n")
        name = _PART_NAME.search(head)
        content, end = (value[:-2], "\r\n") if value.endswith("\r\n") else (value, "")
        if sep and name and _secret_field(name.group(1), content, refs):
            ref = vault.ref(f"form.{name.group(1)}", content)
            withheld.append(f"form field {clip(name.group(1), 60)}: value withheld; the replay sends it as {ref}")
            shown.append(head + sep + WITHHELD + end)
            sent.append(head + sep + ref + end)
            continue
        shown.append(piece)
        sent.append(piece)
    return delimiter.join(shown), delimiter.join(sent)


def _body(entry, refs, withheld, vault):
    """(the excerpt shown, the replay's body arguments)."""
    if entry.binary_body:
        withheld.append("request body: binary, not shown and not in the replay")
        return "(a binary body)", {}
    text = entry.body
    if not text:
        return "", {}
    ctype = (entry.headers.get("content-type") or "").lower()
    boundary = _BOUNDARY.search(entry.headers.get("content-type") or "") if "multipart/form-data" in ctype else None
    args, value, held = {}, None, []
    if "json" in ctype or text.lstrip()[:1] in ("{", "["):
        try:
            value = jsonshape.read(text)
        except ValueError:
            value = None  # TooDeep: 100,000 nested brackets, read as text below
    shown = None
    if value is not None:
        pair = _scrubbed(value, refs, held, vault)
        if pair is None:
            withheld.append("request body: nested too deep to look through for secrets; not shown and not in the "
                            "replay")
            return "(a body nested too deep to look through)", {}
        scrubbed, replayed = pair
        if "json" in ctype:
            args = {"json_body": replayed}
        # algolia posts json as a form type, which spares it the cors
        # preflight: such a body goes as it was sent, unless a value was withheld
        if scrubbed != value:
            shown, text = dumps(scrubbed), dumps(replayed)
    if not args:
        if value is None and "x-www-form-urlencoded" in ctype:
            pieces, replayed = [], []
            for piece in text.split("&"):
                key, eq, raw = piece.partition("=")
                plain = unquote(raw.replace("+", " "))
                name = unquote(key.replace("+", " "))
                if eq and _secret_field(name, plain, refs):
                    ref = vault.ref(f"form.{name}", raw)
                    held.append(f"form field {clip(name, 60)}: value withheld; the replay sends it as {ref}")
                    pieces.append(urlencode({name: WITHHELD}))
                    replayed.append(f"{key}={ref}")
                    continue
                pieces.append(piece)
                replayed.append(piece)
            shown, text = "&".join(pieces), "&".join(replayed)
        elif value is None and boundary and f"--{boundary.group(1)}" in text:
            shown, text = _multipart(text, boundary.group(1), refs, held, vault)
        elif value is None and (_cookie_valued(text, refs) or _JWT.search(text)):
            found = {*(cv for cv, _, _ in refs if cv in text), *(m.group(0) for m in _JWT.finditer(text))}
            shown = text
            for secret in sorted(found, key=len, reverse=True):
                ref = vault.ref("body", secret)
                shown, text = shown.replace(secret, WITHHELD), text.replace(secret, ref)
            held.append("request body: a cookie's value or a token in it is withheld; the replay sends each as "
                        "{withheld:body...}")
        args = {"body": text}
    if len(text) > REPLAY_BODY_CHARS:
        # the replay goes without the body and sends none of its values: a note
        # that it sends one as {withheld:...} sat next to "not in the replay" (review 2026-11-28)
        held = [note.partition("; the replay sends")[0] for note in held]
        held.append(f"request body: {len(text):,} characters, past {REPLAY_BODY_CHARS:,}; not in the replay")
        args = {}
    withheld.extend(held)
    return clip(text if shown is None else shown, BODY_EXCERPT_CHARS), args


def _answer_json(entry, refs, withheld):
    """(top-level keys, key paths, excerpt) of a json answer, or ([], [],
    ""): its values withheld as a request's are. an answer that carried a
    token or echoed a cookie's value showed it (review 2026-11-27); what it
    carries is kept for no replay."""
    if not entry.answer or not ("json" in entry.content_type or entry.answer.lstrip()[:1] in (b"{", b"[")):
        return [], [], ""
    try:
        value, _ = parse_json(entry.answer.decode("utf-8", "replace"))
    except ValueError:
        return [], [], ""
    if isinstance(value, dict):
        keys = [clip(k, 60) for k in list(value)[:JSON_KEYS]]
    elif isinstance(value, list):
        keys = [f"[{len(value)} items]"]
    else:
        keys = []
    paths = _paths(value)
    pair = _scrubbed(value, refs, [], _Vault())
    if pair is None:
        withheld.append("json answer: nested too deep to look through for secrets; no excerpt")
        return keys, paths, ""
    shown = pair[0]
    shaped, _, _ = shape(shown, JSON_EXCERPT_CHARS, "")
    return keys, paths, clip(dumps(shaped) if shaped is not None else dumps(shown), JSON_EXCERPT_CHARS + 200)


def _paths(value):
    """the key paths of a json answer, JSON_DEPTH levels of keys and of
    lists deep, a list's first items read as one (items[].id), at most
    JSON_PATHS: what json_path reads, without a value. none for an answer
    whose keys are all at its top, which json_keys names."""
    out = []

    def walk(v, at, levels, lists):
        if len(out) >= JSON_PATHS:
            return
        if isinstance(v, list) and v and lists:
            items = {}
            for x in v[:5]:
                for k, sub in (x.items() if isinstance(x, dict) else ()):
                    items.setdefault(k, sub)
            walk(items or v[0], at + "[]", levels, lists - 1)
        elif isinstance(v, dict) and v and levels:
            for k, sub in list(v.items())[:JSON_KEYS]:
                walk(sub, jsonshape.join(at, k), levels - 1, lists)
        else:
            out.append(at + ("{…}" if isinstance(v, dict) and v else "[…]" if isinstance(v, list) and v else ""))

    walk(value, "", JSON_DEPTH, JSON_DEPTH)
    return out if any("." in p or "[" in p for p in out) else []


def _graphql(entry):
    """the graphql operation a call sends, "operation NAME" with its
    persisted query's sha256 after it, or "": read from its json body (of a
    batch, the first operation) or its query parameters (operationName,
    query, extensions)."""
    sent = _json_text(entry.body) if entry.body and not entry.binary_body else None
    if isinstance(sent, list):
        sent = next((x for x in sent if isinstance(x, dict)), None)
    if not isinstance(sent, dict):
        params = dict(parse_qsl(urlsplit(entry.url).query))
        sent = {k: params[k] for k in ("operationName", "query", "extensions") if k in params}
    extensions = sent.get("extensions")
    extensions = _json_text(extensions) if isinstance(extensions, str) else extensions
    persisted = extensions.get("persistedQuery") if isinstance(extensions, dict) else None
    sha = persisted.get("sha256Hash") if isinstance(persisted, dict) else None
    sha = sha if isinstance(sha, str) else ""
    name, query = sent.get("operationName"), sent.get("query")
    name = name if isinstance(name, str) else ""
    # a selection in braces: a search api's {"query": "words"} is no graphql
    selection = isinstance(query, str) and "{" in query
    if not (name or sha or selection):
        return ""
    if not name:
        found = _GRAPHQL_OP.search(query) if isinstance(query, str) else None
        name = found.group(1) if found else "(anonymous)"
    return f"operation {clip(name, 80)}" + (f", persisted query sha256 {clip(sha, 80)}" if sha else "")


def _endpoint(method, url):
    """(a call's endpoint, the names of its query parameters): its method,
    host and path, each id segment of the path written {id} and a token in
    it {token}."""
    parts = urlsplit(url)
    path = "/".join("{id}" if _ID_SEGMENT.fullmatch(s) else s for s in _JWT_WHOLE.sub("{token}", parts.path).split("/"))
    names = [clip(unquote(p.partition("=")[0]), 60) for p in parts.query.split("&") if p]
    return clip(f"{method} {parts.hostname or ''}{path}", SUMMARY_CHARS), list(dict.fromkeys(names))


def _numbered(ns):
    shown = ", ".join(map(str, ns[:10])) + (f" and {len(ns) - 10} more" if len(ns) > 10 else "")
    return f"call{'s' if len(ns) > 1 else ''} {shown}"


def _summary(reply):
    """the reply's endpoints (each with the query parameters its calls
    named and the calls) and auth hints (each header named like a
    credential and each cookie the calls sent, with the calls that sent
    it), from its calls as listed: no value goes into either."""
    endpoints, auth = {}, {}
    for call in reply.calls:
        head, names = _endpoint(call.method, call.url)
        found = endpoints.setdefault(head, ({}, []))
        found[0].update(dict.fromkeys(names))
        found[1].append(call.n)
        for name in call.request_headers:
            low = name.lower()
            if low in _ALWAYS_SECRET or _SECRET_NAME.search(low):
                auth.setdefault(f"header {low}", []).append(call.n)
        for name in call.cookies_sent:
            auth.setdefault(f"cookie {name}", []).append(call.n)
    reply.endpoints = [head + ("?" + clip("&".join(f"{n}=" for n in names), SUMMARY_CHARS) if names else "")
                       + f" ({_numbered(ns)})" for head, (names, ns) in endpoints.items()]
    reply.auth = [f"{clip(what, SUMMARY_CHARS)} ({_numbered(ns)})" for what, ns in auth.items()]


def _call(n, entry, cookies, session, user_agent, vault):
    refs = _refs(entry.url, entry.headers.get("cookie"), cookies)
    withheld = []
    shown_url, replay_url = _url(entry.url, refs, withheld, vault)
    shown, headers = _headers(entry, refs, withheld, vault)
    if user_agent and not any(k.lower() == "user-agent" for k in headers):
        headers["User-Agent"] = user_agent
    excerpt, body_args = _body(entry, refs, withheld, vault)
    keys, paths, json_excerpt = _answer_json(entry, refs, withheld)
    replay: dict[str, Any] = {"url": replay_url}
    if entry.method != "GET":
        replay["method"] = entry.method
    replay["headers"] = headers
    replay.update(body_args)
    replay.update(session=session, profile=REPLAY_PROFILE)
    if entry.method not in request_mod.METHODS:
        # the page names the method: no replay, command or script is made of one (security review 2026-12-01)
        withheld.append(f"method {clip(entry.method, 20)!r}: none http_request sends; no replay")
        replay = {}
    return Call(n=n, type=entry.type, method=entry.method, url=shown_url, status=entry.status,
                content_type=entry.content_type, size=entry.size, request_headers=shown,
                cookies_sent=_cookie_names(entry), request_body=excerpt, graphql=_graphql(entry), json_keys=keys,
                json_paths=paths, json_excerpt=json_excerpt,
                error=entry.error, withheld=list(dict.fromkeys(withheld)), replay=replay)


def _calls(entries, cookies, session, user_agent):
    """(the calls of `entries` numbered from 1, the vault of each origin they
    went to): one vault per origin, so a value goes back to the scheme, host
    and port it came from alone (by host, one captured over https went out
    over plain http, review 2026-11-27), and a capture read back names each
    value as the inspect reply did."""
    vaults = {}
    calls = [_call(i, e, cookies, session, user_agent, vaults.setdefault(request_mod._origin_of(e.url), _Vault()))
             for i, e in enumerate(entries, 1)]
    return calls, vaults


def _socket(n, sock, cookies):
    refs = _refs(sock.url, "", cookies)
    frames = []
    for f in sock.frames[:FRAMES_SHOWN]:
        data = str(f.get("data") or "")
        text = (f"(binary, {len(base64.b64decode(data, validate=False)):,} bytes kept)" if f.get("opcode") == 2
                else _scrub_text(data, refs))
        frames.append(("sent " if f.get("type") == "send" else "received ") + clip(text, FRAME_SHOWN_CHARS))
    # cut as reply.url is: _fit leaves sockets in, and a page's script writes their urls
    return Socket(n=n, url=clip(_url(sock.url, refs, [], _Vault())[0], request_mod.URL_CHARS), sent=sock.sent,
                  received=sock.received, closed=sock.closed, error=sock.error, frames=frames)


def _session_for(url):
    name = f"inspect-{browser.site_of(url)}"[:40].rstrip(".-_")
    return name if request_mod._SESSION.fullmatch(name) else "inspect"


async def _import(rt, session, cookies, calls):
    """the browser's cookies for the hosts called, into the replay session's
    jar: only those within a host's registrable domain (_bound)."""
    hosts = {(urlsplit(c.url).hostname or "").lower() for c in calls}
    wanted = [c for c in cookies if any(_bound(h, c.get("domain") or "") for h in hosts)]
    if not wanted:
        return 0
    name = rt.http.session_name(request_mod.jar_name(session), REPLAY_PROFILE)
    return await rt.http.import_cookies(name, wanted)


_LINE = TypeAdapter(str)


def _json_len(item):
    """the characters `item`, a model or a line, takes in the reply's json."""
    if isinstance(item, BaseModel):
        return len(item.model_dump_json(exclude_defaults=True))
    return len(_LINE.dump_json(item).decode())


def _drop_to_fit(reply, *lists):
    """pops the last items of `lists`, one list after the other, until the
    reply fits; returns how many went from each."""
    # each item measured once, the reply dumped once a list: a dump per dropped item was 50 dumps of up to
    # 50 mb on the event loop (2026-11-30)
    total = len(reply.model_dump_json(exclude_defaults=True))
    dropped = []
    for items in lists:
        n = len(items)
        if items and total > REPLY_TARGET_CHARS:
            sizes = [_json_len(i) for i in items]
            while items and total > REPLY_TARGET_CHARS:
                total -= sizes.pop() + (len(items) > 1)  # the item and its comma
                items.pop()
            if not items:  # the emptied list leaves the dump with its key
                total = len(reply.model_dump_json(exclude_defaults=True))
        dropped.append(n - len(items))
    return dropped


def _fit(reply):
    def size():
        return len(reply.model_dump_json(exclude_defaults=True))

    if size() <= REPLY_TARGET_CHARS:
        return
    for call in reply.calls:
        call.request_headers = {}
    reply.notes.append("request_headers left out to fit the reply (each replay still has the headers it sends)")
    if size() <= REPLY_TARGET_CHARS:
        return
    for call in reply.calls:
        call.json_excerpt, call.json_paths = "", []
    for sock in reply.sockets:
        sock.frames = []
    reply.notes.append("json excerpts and key paths and websocket frames left out to fit the reply")
    # what the page's scripts name goes before what the page did: a hostile page's scan pushed both of its
    # calls out of the reply (security review 2026-11-29)
    scanned = sum(_drop_to_fit(reply, reply.script_endpoints, reply.search_keys))
    if scanned:
        reply.notes.append(f"the last {scanned} script endpoints and search keys left out to fit the reply")
    dropped = sum(_drop_to_fit(reply, reply.calls))
    if dropped:
        reply.notes.append(f"the last {dropped} calls left out to fit the reply; `match` narrows the list"
                           + (f", inspect(capture='{reply.capture}#n') reads any of them" if reply.capture else ""))
    # the calls' summary last: it stayed whole once every call was left out (second security review 2026-11-29)
    summed = sum(_drop_to_fit(reply, reply.auth, reply.endpoints))
    if summed:
        reply.notes.append(f"the last {summed} auth hints and endpoints left out to fit the reply")


# -- the script scan in the reply ---------------------------------------------------

def _shown(url, page, n=request_mod.URL_CHARS):
    return "the page" if url == page else clip(_url(url, [], [], _Vault())[0], n)


def _replay_origin(url):
    """the origin http_request keeps a withheld value of `url` under, its host
    in idna as request._target writes it: kept under "bücher", a value was
    never filled (security review 2026-11-29). "" for a host that is no name."""
    try:
        return request_mod._origin_of(net.ascii_host(url))
    except net.UnsafeUrl:
        return ""


def _scan_endpoint(find, url, known, found_in, vaults, session):
    """a ScriptEndpoint of one find (url and known from scriptscan.resolved).
    a replay only for a get or a head: the method a script's text names is no
    reason to post, put or delete in the session that holds the site's
    cookies, as from_capture holds a captured put, patch or delete back. a
    value its query names like a secret is withheld as a call's is, into the
    vault of the origin its replay goes to, which is touched only then: an
    empty one replaced what an earlier inspect kept there (review 2026-11-29)."""
    held = _Vault()
    shown, sent = _url(url, [], [], held)
    origin = _replay_origin(url) if known else ""
    # a token in the path is no part of a url to show: the template has it as {token}
    replayed = bool(origin) and find.method in ("", "GET", "HEAD") and not _JWT.search(urlsplit(url).path)
    if replayed and held.values:
        # the origin's own vault, so a name it holds for another value is not taken again
        shown, sent = _url(url, [], [], vaults.setdefault(origin, _Vault()))
    head, names = _endpoint(find.method, shown)
    names = [n for n in names if "{" not in n]
    entry = ScriptEndpoint(template=head.strip() + ("?" + "&".join(f"{n}=" for n in names) if names else ""),
                           how=find.how, found_in=found_in)
    if replayed:
        entry.replay = {"url": sent, **({"method": "HEAD"} if find.method == "HEAD" else {}),
                        "headers": {"Accept": SCAN_ACCEPT}, "session": session, "profile": REPLAY_PROFILE}
    return entry


def _fullness(key):
    return sum(bool(v) for v in (key.key, key.index, key.query_by))


def _counted(n, word):
    return f"{n} {word}{'' if n == 1 else 's'}"


def _search_key(key, found_in, referer, vaults, session):
    """a SearchKey of one key: its replay asks the index as the site's search
    box does, the key written {withheld:NAME} and kept in the vault of the
    search host's origin alone."""
    entry = SearchKey(kind=key.kind, app_id=key.app_id, host=clip(key.host, 300), index=clip(key.index, 120),
                      found_in=found_in)
    headers = {"Referer": referer} if referer else {}
    if key.kind == "algolia":
        entry.host = f"{key.app_id.lower()}-dsn.algolia.net"
        missing = [what for what, value in (("search key", key.key), ("index", key.index)) if not value]
        url = f"https://{entry.host}/1/indexes/{quote(key.index, safe='')}/query"
        args = {"method": "POST", "json_body": {"query": "", "hitsPerPage": 5}}
        headers["X-Algolia-Application-Id"] = key.app_id
        name = "X-Algolia-API-Key"
    elif key.kind == "typesense":
        missing = [what for what, value in (("search key", key.key), ("collection", key.index),
                                            ("fields its search names (query_by)", key.query_by)) if not value]
        url = f"{key.host}/collections/{quote(key.index, safe='')}/documents/search"
        args = {"params": {"q": "*", "query_by": key.query_by, "per_page": 5}}
        name = "X-TYPESENSE-API-KEY"
    else:
        missing = [what for what, value in (("search key", key.key), ("index", key.index)) if not value]
        url = f"{key.host}/indexes/{quote(key.index, safe='')}/search"
        args = {"method": "POST", "json_body": {"q": "", "limit": 5}}
        name = "Authorization"
    origin = _replay_origin(url)
    if not origin:
        missing.append("host that is a name")
    if missing:
        entry.note = f"no {' and no '.join(missing)} found beside it in what the scan read: no replay"
        return entry
    ref = vaults.setdefault(origin, _Vault()).ref(f"{key.kind}.search-key", key.key)
    headers[name] = f"Bearer {ref}" if name == "Authorization" else ref
    entry.replay = {"url": url, **args, "headers": headers, "session": session, "profile": REPLAY_PROFILE}
    return entry


def _same_site(url, page_site):
    """whether `url` is on the page's site, told by its host's name alone: a
    public suffix lookup for each find cost the event loop 0.35 s on a
    scan's 2,700 finds (security review 2026-11-29)."""
    host = (urlsplit(url).hostname or "").lower()
    return host == page_site or host.endswith("." + page_site)


def _page_referer(page):
    """the page's origin as a browser sends it to another site's api, or ""."""
    try:
        return request_mod._origin_of(scriptscan.as_sent(page)) + "/"
    except net.UnsafeUrl:
        return ""


def _scanned(reply, found, vaults, session):
    """the script scan's Found into the reply: what it read, its endpoints
    (the strongest first and the page's own site before others, each
    template once, none the page called while watched, none whose url runs
    past SCAN_URL_CHARS, SCAN_ENDPOINTS_MAX at most) and its search keys
    (the fullest config of each, SEARCH_KEYS_MAX at most), their values
    withheld into `vaults` by the origin each replay goes to."""
    page_site = browser.site_of(found.page)
    for read in found.reads:
        size = f"{read.chars:,} characters" if not read.error else f"not read: {clip(read.error, 200)}"
        reply.scripts.append(f"{_shown(read.url, '', SCAN_SHOWN_CHARS)} ({size})")
    called = {_endpoint(c.method, c.url)[0] for c in reply.calls}
    called_paths = {head.partition(" ")[2] for head in called}
    ranked = []
    for i, (source, find) in enumerate(found.finds):
        url, known = scriptscan.resolved(find, found.page)
        if url:
            ranked.append((-find.strength, not _same_site(url, page_site), i, find, url, known, source))
    ranked.sort(key=lambda r: r[:3])
    templates, seen_called, left_out, too_long, relative = set(), 0, set(), 0, False
    for _, _, _, find, url, known, source in ranked:
        if len(url) > SCAN_URL_CHARS:
            too_long += 1
            continue
        if len(reply.script_endpoints) >= SCAN_ENDPOINTS_MAX:
            left_out.add((url, find.method))
            continue
        # written once with no vault to be judged, and again for the reply once it is listed
        entry = _scan_endpoint(find, url, known, "", {}, session)
        if entry.template in templates:
            continue
        templates.add(entry.template)
        head = entry.template.partition("?")[0]
        if head in called or (not find.method and head in called_paths):
            seen_called += 1
            continue
        relative = relative or (find.url.startswith(("/", ".")) and not find.url.startswith("//"))
        reply.script_endpoints.append(_scan_endpoint(find, url, known, _shown(source, found.page, SCAN_SHOWN_CHARS),
                                                     vaults, session))
    fullest = {}
    for source, key in found.keys:
        ident = (key.kind, key.app_id or key.host)
        if ident not in fullest or _fullness(key) > _fullness(fullest[ident][0]):
            fullest[ident] = (key, source)
    kept = sorted(fullest.values(), key=lambda pair: -_fullness(pair[0]))[:SEARCH_KEYS_MAX]
    referer = _page_referer(found.page)
    reply.search_keys = [_search_key(key, _shown(source, found.page, SCAN_SHOWN_CHARS), referer, vaults, session)
                         for key, source in kept]
    notes = reply.notes
    if found.error:
        notes.append(f"script scan: {clip(found.error, 500)}")
    read = [r for r in found.reads if not r.error]
    if read:
        notes.append(f"script scan: the page and {len(read) - 1} of its scripts read without running them "
                     f"({sum(r.chars for r in read):,} characters): {_counted(len(reply.script_endpoints), 'endpoint')} "
                     f"and {_counted(len(reply.search_keys), 'search key')} they name"
                     + (f"; {seen_called} more the page called while watched (see endpoints)" if seen_called else ""))
    notes.extend(f"script scan: {clip(n, 500)}" for n in found.notes)
    if left_out:
        notes.append(f"script scan: {_counted(len(left_out), 'more endpoint')} not listed (SCAN_ENDPOINTS_MAX "
                     f"{SCAN_ENDPOINTS_MAX}), the weakest finds last")
    if too_long:
        notes.append(f"script scan: {_counted(too_long, 'more endpoint')} not listed, the url past {SCAN_URL_CHARS} "
                     f"characters")
    if len(fullest) > SEARCH_KEYS_MAX:
        notes.append(f"script scan: {len(fullest) - SEARCH_KEYS_MAX} more search keys not listed (SEARCH_KEYS_MAX "
                     f"{SEARCH_KEYS_MAX}), the fullest configs first")
    if relative:
        notes.append("script scan: a path the scripts name without a host is the page's own, as fetch() and xhr "
                     "resolve it; a client with a base url of its own (axios' baseURL) sends it elsewhere")
    replays = [e.replay for e in (*reply.script_endpoints, *reply.search_keys) if e.replay]
    if replays:
        reply.session = session
    # with calls listed, their note on {withheld:NAME} speaks for these replays too
    if not reply.calls and any("{withheld:" in json.dumps(r) for r in replays):
        notes.append(f"script scan: each search key, and a value an endpoint's query names like a secret, is "
                     f"withheld; a replay sends it as {{withheld:NAME}}, which http_request fills in for session "
                     f"{session!r} and the host it was found for alone, while this weltsuche process runs")


# -- the capture store -----------------------------------------------------------

def _root(rt):
    return Path(rt.http.cookie_dir).parent / "captures"


def _iso(t):
    return datetime.fromtimestamp(t, timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _pairs_of(items):
    return [{"name": str(k), "value": str(v)} for k, v in items]


def _set_cookies(headers):
    out = []
    for name, value in headers:
        if name.lower() == "set-cookie":
            for line in value.split("\n"):
                cname, eq, cvalue = line.split(";", 1)[0].strip().partition("=")
                if eq and cname:
                    out.append((cname, cvalue))
    return out


def _timings(entry):
    """har's send, wait and receive of a call, from playwright's timing (ms
    after its startTime, -1 for what is not known)."""
    t = entry.timing or {}

    def span(a, b):
        x, y = t.get(a, -1), t.get(b, -1)
        return round(max(0.0, y - x), 3) if isinstance(x, (int, float)) and isinstance(y, (int, float)) \
            and x >= 0 and y >= 0 else 0.0
    return {"send": 0.0, "wait": span("requestStart", "responseStart"), "receive": span("responseStart", "responseEnd")}


def _content(body, entry):
    """har content of a call's answer: its text, a body no utf-8 reads as
    base64, or a comment on why it is not kept."""
    out = {"size": entry.size if entry.size is not None else 0, "mimeType": entry.content_type}
    if body:
        try:
            out["text"] = body.decode("utf-8")
        except UnicodeDecodeError:
            out["text"], out["encoding"] = base64.b64encode(body).decode("ascii"), "base64"
    elif entry.kept:
        out["comment"] = entry.kept
    return out


def _har_entry(entry, body):
    # playwright names no http version; har readers want one
    version = "HTTP/2" if any(k.startswith(":") for k in entry.headers) else "HTTP/1.1"
    timing = entry.timing or {}
    start = timing.get("startTime")
    started = start / 1000 if isinstance(start, (int, float)) and start > 0 else entry.started
    cookie_header = entry.headers.get("cookie") or ""
    sent_cookies = [(n, v) for n, eq, v in (p.strip().partition("=") for p in cookie_header.split(";")) if eq and n]
    request = {"method": entry.method, "url": entry.url, "httpVersion": version, "cookies": _pairs_of(sent_cookies),
               "headers": _pairs_of(entry.headers.items()),
               "queryString": _pairs_of(parse_qsl(urlsplit(entry.url).query, keep_blank_values=True)),
               "headersSize": -1, "bodySize": len(entry.body.encode("utf-8", "replace")) if entry.body else 0}
    if entry.body is not None:
        request["postData"] = {"mimeType": entry.headers.get("content-type", ""), "text": entry.body}
    elif entry.binary_body:
        request["postData"] = {"mimeType": entry.headers.get("content-type", ""), "text": "",
                               "comment": "a binary body, not kept"}
    location = next((v for k, v in entry.response_headers if k.lower() == "location"), "")
    response = {"status": entry.status or 0, "statusText": "", "httpVersion": version,
                "cookies": _pairs_of(_set_cookies(entry.response_headers)),
                "headers": _pairs_of(entry.response_headers), "content": _content(body, entry),
                "redirectURL": location, "headersSize": -1,
                "bodySize": entry.size if entry.size is not None else -1}
    timings = _timings(entry)
    out = {"pageref": "page_1", "startedDateTime": _iso(started), "time": round(sum(timings.values()), 3),
           "request": request, "response": response, "cache": {}, "timings": timings, "_resourceType": entry.type}
    if entry.error:
        out["_error"] = entry.error
    return out


def _har_socket(sock):
    # chrome's har export writes a websocket's frames as _webSocketMessages
    # (type send or receive, time in seconds, opcode 1 text or 2 binary)
    return {"pageref": "page_1", "startedDateTime": _iso(sock.started), "time": 0,
            "request": {"method": "GET", "url": sock.url, "httpVersion": "HTTP/1.1", "cookies": [], "headers": [],
                        "queryString": _pairs_of(parse_qsl(urlsplit(sock.url).query, keep_blank_values=True)),
                        "headersSize": -1, "bodySize": 0},
            "response": {"status": 0 if sock.error else 101, "statusText": "", "httpVersion": "HTTP/1.1",
                         "cookies": [], "headers": [], "content": {"size": 0, "mimeType": ""}, "redirectURL": "",
                         "headersSize": -1, "bodySize": 0},
            "cache": {}, "timings": {"send": 0, "wait": 0, "receive": 0}, "_resourceType": "websocket",
            "_webSocketMessages": [{"type": f["type"], "time": f["time"], "opcode": f["opcode"], "data": f["data"]}
                                   for f in sock.frames]}


def _har(page_url, title, started, entries, bodies, sockets):
    return {"log": {
        # the capture format's version: har readers only show it
        "version": "1.2", "creator": {"name": "weltsuche inspect", "version": str(CAPTURE_VERSION)},
        "pages": [{"startedDateTime": _iso(started), "id": "page_1", "title": title or page_url,
                   "pageTimings": {"onContentLoad": -1, "onLoad": -1}}],
        "entries": [*(_har_entry(e, b) for e, b in zip(entries, bodies)), *(_har_socket(s) for s in sockets)],
    }}


def _cookies_txt(cookies, site):
    """the browser's cookies for `site` alone in the netscape format curl,
    wget, yt-dlp and mitmproxy read. a session cookie has expiry 0, as curl
    writes it."""
    lines = ["# Netscape HTTP Cookie File", f"# the browser's cookies for {site}", ""]
    for c in browser.for_site(cookies, site):
        name, value, domain = str(c.get("name") or ""), str(c.get("value") or ""), str(c.get("domain") or "")
        if not name or not domain or any(ch in name + value + domain for ch in "\t\r\n"):
            continue
        expires = c.get("expires")
        expiry = int(expires) if isinstance(expires, (int, float)) and expires > 0 else 0
        lines.append("\t".join(("#HttpOnly_" + domain if c.get("httpOnly") else domain,
                                "TRUE" if domain.startswith(".") else "FALSE", str(c.get("path") or "/"),
                                "TRUE" if c.get("secure") else "FALSE", str(expiry), name, value)))
    return "\n".join(lines) + "\n"


def _kept_bodies(entries, sockets):
    """each entry's answer to keep in the har (None for none), in call
    order within CAPTURE_BYTES_MAX with the frames kept; an answer past it
    gets its `kept` reason."""
    total, out = sum(len(f["data"]) for s in sockets for f in s.frames), []
    for entry in entries:
        body = entry.answer or None
        if body is not None and total + len(body) > CAPTURE_BYTES_MAX:
            entry.kept, body = f"past the {CAPTURE_BYTES_MAX:,} bytes a capture keeps of bodies and frames", None
        total += len(body or b"")
        out.append(body)
    return out


def _write(path, text):
    """`text` to `path` as utf-8; a lone surrogate (a page's script can send
    one in a websocket frame) is written as its json escape, which only
    stands inside a json string."""
    path.write_bytes(text.encode("utf-8", "backslashreplace"))


def _prune(root, keep):
    """the captures past the newest `keep` (by when each was written)
    removed, and the half-written ones older than STALE_TMP_S."""
    found, now = [], time.time()
    for path in root.iterdir():
        try:
            if _CAPTURE_ID.fullmatch(path.name) and path.is_dir():
                found.append(((path / "capture.json").stat().st_mtime, path))
            elif path.name.startswith(".tmp-c") and now - path.stat().st_mtime > STALE_TMP_S:
                shutil.rmtree(path)
        except FileNotFoundError:
            continue  # another process removed it meanwhile, or never finished it: nothing to keep
        except OSError as e:
            log.warning("inspect: could not look at the old capture %s (%s)", path.name, e)
    found.sort(key=lambda pair: pair[0], reverse=True)
    for _, path in found[keep:]:
        try:
            shutil.rmtree(path)
        except OSError as e:
            log.warning("inspect: could not remove the old capture %s (%s)", path.name, e)


def _write_capture(root, meta, har, cookies_txt, user_agent):
    """a new capture folder with its four files, written whole before it
    takes its name (another process prunes complete captures only); (id,
    folder)."""
    root.mkdir(parents=True, exist_ok=True)
    _prune(root, CAPTURES_KEPT - 1)
    cid = "c" + secrets.token_hex(4)
    while (root / cid).exists():
        cid = "c" + secrets.token_hex(4)
    tmp = root / f".tmp-{cid}"
    tmp.mkdir()
    try:
        _write(tmp / "capture.json", json.dumps({**meta, "id": cid}, ensure_ascii=False))
        _write(tmp / "capture.har", json.dumps(har, ensure_ascii=False))
        _write(tmp / "cookies.txt", cookies_txt)
        _write(tmp / "user-agent.txt", user_agent + "\n")
        os.replace(tmp, root / cid)
    except BaseException:
        # the half-written folder has nothing worth keeping; a failure to remove it is left to the next _prune
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    return cid, root / cid


async def _keep(rt, reply, capture, r, target):
    """the capture written to the store; its id and folder go into the reply."""
    site = browser.site_of(target)
    bodies = _kept_bodies(capture.entries, capture.sockets)
    meta = {"version": CAPTURE_VERSION, "saved": time.time(), "url": target, "final_url": r.final_url,
            "status": r.status, "title": capture.title, "session": reply.session, "site": site,
            "user_agent": r.user_agent, "seen": capture.seen, "matched": capture.matched,
            "cookies": capture.cookies, "calls": [e.record() for e in capture.entries],
            "sockets": [s.record(FRAMES_SHOWN) for s in capture.sockets]}
    har = _har(target, capture.title, capture.started, capture.entries, bodies, capture.sockets)
    try:
        cid, folder = await asyncio.to_thread(_write_capture, _root(rt), meta, har,
                                              _cookies_txt(capture.cookies, site), r.user_agent or "")
    except (OSError, ValueError) as e:
        log.warning("inspect: the capture of %s was not kept: %s", net._short(target), e)
        reply.notes.append(f"the capture was not kept ({type(e).__name__}: {clip(e, 200)}); the calls above are all "
                           f"there is")
        return
    reply.capture, reply.capture_dir = cid, str(folder)
    reply.notes.append(f"capture {cid} is kept in capture_dir: capture.har (har 1.2), cookies.txt (netscape) and "
                       f"user-agent.txt for other tools, holding the cookie and token values no reply shows; "
                       f"inspect(capture='{cid}#n', part=headers|body|curl|python) reads call n back, "
                       f"http_request(from_capture='{cid}#n') sends it again with only the arguments given changed")


async def keep_rescue(rt, tap, r, url):
    """the calls a browser rescue's page made (`tap`, a RescueTap; `r` its
    Rendered), kept as a capture when its read failed: what the read's error
    says of them, or "" when the page made none or the capture could not be
    written (_keep logs why)."""
    if not tap.entries:
        return ""
    reply = InspectReply(url=url, session=_session_for(url))
    await _keep(rt, reply, tap, r, url)
    if not reply.capture:
        return ""
    last = "last " if tap.matched > len(tap.entries) else ""
    return (f"; the page's {last}{len(tap.entries)} xhr and fetch calls are kept in capture {reply.capture}: "
            f"inspect(capture='{reply.capture}') lists them with their replays, and "
            f"{Path(reply.capture_dir) / 'capture.har'} holds them")


def _parse_ref(text, need_n=False):
    """(capture id, call number or None) of "c1a2b3c4d" or "c1a2b3c4d#3"."""
    m = _CAPTURE_REF.fullmatch(text)
    if m is None:
        raise _Unread(f"{clip(text, 40)!r} names no capture: an id like c1a2b3c4d, or id#n for its call n")
    if need_n and m.group(2) is None:
        raise _Unread(f"{text!r} names a capture, not one of its calls: {text}#1 is its first call")
    return m.group(1), int(m.group(2)) if m.group(2) else None


def _load_meta(folder, cid):
    try:
        with open(folder / "capture.json", encoding="utf-8") as fh:
            meta = json.load(fh)
    except FileNotFoundError:
        raise _Unread(f"no capture {cid} in {folder.parent}: the newest {CAPTURES_KEPT} are kept; inspect the page "
                      f"again") from None
    except (OSError, ValueError, RecursionError) as e:
        raise _Unread(f"capture {cid}'s capture.json does not read ({type(e).__name__}: {clip(e, 120)})") from None
    if not isinstance(meta, dict) or meta.get("version") != CAPTURE_VERSION or not isinstance(meta.get("calls"), list):
        raise _Unread(f"capture {cid} was written by another version of weltsuche; inspect the page again")
    return meta


def _load_har(folder, cid):
    try:
        with open(folder / "capture.har", encoding="utf-8") as fh:
            return json.load(fh)["log"]["entries"]
    except FileNotFoundError:
        raise _Unread(f"capture {cid} has no capture.har any more") from None
    except (OSError, ValueError, RecursionError, KeyError, TypeError) as e:
        raise _Unread(f"capture {cid}'s capture.har does not read ({type(e).__name__}: {clip(e, 120)})") from None


def _upto(meta, cid, n):
    """the capture's calls 1 to n, restored."""
    calls = meta["calls"]
    if not 1 <= n <= len(calls):
        raise _Unread(f"capture {cid} kept no call" if not calls else
                      f"capture {cid} kept {len(calls)} calls; n is 1 to {len(calls)}")
    return [_Entry.restored(rec) for rec in calls[:n]]


def _cookies_of(meta):
    cookies = meta.get("cookies")
    return [c for c in cookies if isinstance(c, dict)] if isinstance(cookies, list) else []


def _age(saved):
    seconds = max(0, time.time() - float(saved or 0))
    return f"{seconds / 3600:.1f} h" if seconds >= 3600 else f"{seconds / 60:.0f} min"


def _what(call):
    return (f"{call.method} {call.url} -> " + (f"http {call.status}" if call.status is not None else "no answer")
            + (f", {call.content_type}" if call.content_type else "")
            + (f", {call.size:,} bytes" if call.size is not None else ""))


def _body_bytes(har_entry):
    """(the answer's bytes or None, why there are none)."""
    content = ((har_entry or {}).get("response") or {}).get("content") or {}
    text = content.get("text")
    if not isinstance(text, str):
        return None, str(content.get("comment") or "the browser handed over no body for it")
    if content.get("encoding") == "base64":
        try:
            return base64.b64decode(text), ""
        except ValueError as e:
            return None, f"its base64 does not read ({e})"
    return text.encode("utf-8", "surrogatepass"), ""


_SUFFIXES = (("json", ".json"), ("html", ".html"), ("xml", ".xml"), ("javascript", ".js"), ("csv", ".csv"))


def _body_part(reply, folder, n, raw, content_type, refs):
    """the answer, scrubbed as a reply shows it: inline when short, else in
    body-<n>.* beside the capture with its start inline."""
    reply.content_type, reply.size = content_type, len(raw)
    if not request_mod._texty(content_type) and not request_mod._looks_text(raw):
        path = folder / f"body-{n}.bin"
        path.write_bytes(raw)
        reply.file = str(path)
        reply.notes.append(f"a binary body ({len(raw):,} bytes), written to file as it came")
        return
    text = decode_html(raw, content_type)
    value = None
    if "json" in content_type or text.lstrip()[:1] in ("{", "["):
        try:
            value, _ = parse_json(text)
        except ValueError:
            value = None
    if isinstance(value, (dict, list)):
        pair = _scrubbed(value, refs, [], _Vault())
        if pair is None:
            reply.notes.append("the json is nested too deep to look through for secrets; shown as text")
        else:
            shown = pair[0]
            whole = dumps(shown)
            if len(whole) <= BODY_INLINE_CHARS:
                reply.body_json = shown
                return
            path = folder / f"body-{n}.json"
            _write(path, json.dumps(shown, ensure_ascii=False, indent=1))
            shaped, _, _ = shape(shown, BODY_FILE_EXCERPT_CHARS, "")
            reply.body_json, reply.file = shaped, str(path)
            reply.notes.append(f"the json is {len(whole):,} characters: all of it is in file (its secrets withheld "
                               f"as here), trimmed here; read it in parts or with jq")
            return
    shown = _scrub_text(text, refs)
    if len(shown) <= BODY_INLINE_CHARS:
        reply.body = shown
        return
    suffix = next((s for key, s in _SUFFIXES if key in content_type), ".txt")
    path = folder / f"body-{n}{suffix}"
    _write(path, shown)
    reply.body, reply.file = clip(shown, BODY_FILE_EXCERPT_CHARS), str(path)
    reply.notes.append(f"the body is {len(shown):,} characters: all of it is in file (cookie values and tokens "
                       f"withheld as here), its start here")


def _cookie_values(entry, cookies):
    """name -> value of the cookies a call carried, and of the context's
    cookies that go with its host."""
    out = {}
    for pair in (entry.headers.get("cookie") or "").split(";"):
        name, eq, value = pair.strip().partition("=")
        if eq and name:
            out.setdefault(name, value)
    host = (urlsplit(entry.url).hostname or "").lower()
    for c in cookies:
        if c.get("name") and _bound(host, c.get("domain") or ""):
            out.setdefault(c["name"], c.get("value") or "")
    return out


def _filled_in(value, withheld, cookies):
    """`value` with its {withheld:NAME} and {cookie:NAME} placeholders
    written as their values."""
    value = request_mod._WITHHELD_REF.sub(lambda m: withheld.get(m.group(1), m.group(0)), value)
    return request_mod._COOKIE_REF.sub(lambda m: cookies.get(m.group(1), m.group(0)), value)


def _curl(method, url, headers, body, body_file):
    # the method comes from the page: quoted like the rest (security review 2026-12-01)
    head = ("curl -sS --compressed" + (" -I" if method == "HEAD" else "" if method == "GET"
                                       else f" -X {shlex.quote(method)}")
            + " " + shlex.quote(url))
    lines = [head, *(f"-H {shlex.quote(f'{k}: {v}')}" for k, v in headers.items())]
    if body is not None:
        lines.append(f"--data-binary @{shlex.quote(str(body_file))}" if body_file else f"--data-raw {shlex.quote(body)}")
    return " \\\n  ".join(lines)


def _snippet(method, url, headers, body, body_file):
    data = ""
    if body is not None:
        data = f" data=open({str(body_file)!r}, 'rb').read()," if body_file else f" data={body!r}.encode(),"
    return "\n".join((
        "from curl_cffi import requests",
        "",
        f"r = requests.request({method!r}, {url!r}, headers={headers!r},{data} impersonate={REPLAY_PROFILE!r}, "
        f"allow_redirects=False)",
        "print(r.status_code, r.headers.get('content-type'))",
        "print(r.text[:3000])",
    ))


def _command_part(reply, folder, n, call, entry, vault, cookies, part):
    """the call as the replay sends it, as a curl command or a curl_cffi
    script: shown with the replay's placeholders, written to call-<n>.sh or
    .py with their values. the captured accept-language and cookies go
    with it, as the browser sent them; a redirect is shown, not followed, so
    no header goes on to another host."""
    replay = call.replay
    if not replay:
        raise _Unread(f"call {n} is a {clip(call.method, 20)!r}, a method no replay sends: no {part}")
    headers = dict(replay.get("headers") or {})
    lang = entry.headers.get("accept-language")
    if lang and not any(k.lower() == "accept-language" for k in headers):
        headers["accept-language"] = lang
    body = dumps(replay["json_body"]) if "json_body" in replay else replay.get("body")
    values = _cookie_values(entry, cookies)
    names = _cookie_names(entry)
    shown_headers = {**headers, **({"cookie": "; ".join(f"{name}=…" for name in names)} if names else {})}
    real_headers = {k: _filled_in(v, vault.values, values) for k, v in headers.items()}
    if entry.headers.get("cookie"):
        real_headers["cookie"] = entry.headers["cookie"]
    real_url = _filled_in(replay["url"], vault.values, values)
    real_body = None if body is None else _filled_in(body, vault.values, values)
    body_file = None
    if real_body is not None and len(real_body) > SCRIPT_BODY_CHARS:
        body_file = folder / f"call-{n}.body"
        body_file.write_bytes(real_body.encode("utf-8", "surrogatepass"))
    make = _curl if part == "curl" else _snippet
    shown = make(call.method, replay["url"], shown_headers, body, body_file)
    real = make(call.method, real_url, real_headers, real_body, body_file)
    if part == "curl":
        path = folder / f"call-{n}.sh"
        _write(path, f"#!/bin/sh\n# call {n} of capture {folder.name}, as the replay sends it\n{real}\n")
        reply.notes.append(f"the command shows the replay's placeholders; file has it with the values, to run in "
                           f"bash: sh {shlex.quote(str(path))}")
    else:
        path = folder / f"call-{n}.py"
        _write(path, f"# call {n} of capture {folder.name}, as the replay sends it\n{real}\n")
        reply.notes.append(f"the script shows the replay's placeholders; file has it with the values, to run with "
                           f"weltsuche's python, which has curl_cffi: {sys.executable} {path}")
    reply.command, reply.file = clip(shown, COMMAND_SHOWN_CHARS), str(path)


async def read_capture(rt, ref, part=None, max_calls=None):
    """a capture read back from disk (inspect's `capture`): the capture as an
    InspectReply for an id, call n as a CaptureReply for id#n. nothing is
    opened or sent; never raises."""
    started = time.monotonic()
    text = str(ref or "").strip()
    reply = CaptureReply(capture=clip(text, CAPTURE_REF_CHARS + 20), part=str(part or ""))
    try:
        cid, n = _parse_ref(text)
        folder = _root(rt) / cid
        reply.path = str(folder)
        meta = await asyncio.to_thread(_load_meta, folder, cid)
        if n is None:
            if part:
                raise _Unread(f"part reads one call: capture='{cid}#1' is the first")
            listed = await _listed(rt, meta, folder, cid, max_calls)
            listed.timing_ms = int((time.monotonic() - started) * 1000)
            return listed
        reply.part = part or "headers"
        if reply.part not in PARTS:
            raise _Unread(f"part {clip(part, 20)!r}: one of {', '.join(PARTS)}")
        await _one(reply, meta, folder, cid, n)
    except _Unread as e:
        reply.error = f"not read: {e}"
    except Exception as e:  # the reply names the failure; the log keeps the traceback
        log.exception("inspect: reading back %s", clip(text, 40))
        reply.error = net.bug(e)
    reply.timing_ms = int((time.monotonic() - started) * 1000)
    return reply


async def _listed(rt, meta, folder, cid, max_calls):
    """the capture as inspect's reply listed it, from disk; its replays'
    withheld values kept for this process (as a new inspect of the page
    would keep them)."""
    cookies, session = _cookies_of(meta), str(meta.get("session") or "inspect")
    entries = [_Entry.restored(rec) for rec in meta["calls"]]
    cap = MAX_CALLS if max_calls is None else max(1, min(MAX_CALLS_MAX, int(max_calls)))
    har = await asyncio.to_thread(_load_har, folder, cid)
    for entry, har_entry in zip(entries[:cap], har):
        body, _ = _body_bytes(har_entry)
        entry.answer = body or b""
    calls, vaults = _calls(entries[:cap], cookies, session, str(meta.get("user_agent") or ""))
    for origin, vault in vaults.items():
        request_mod.keep_withheld(rt, session, origin, vault.values)
    sockets = [_Socket.restored(s) for s in meta.get("sockets") or [] if isinstance(s, dict)]
    reply = InspectReply(url=clip(str(meta.get("url") or ""), request_mod.URL_CHARS),
                         final_url=clip(_url(str(meta.get("final_url") or ""), [], [], _Vault())[0],
                                        request_mod.URL_CHARS),
                         status=meta.get("status"), title=clip(str(meta.get("title") or ""), 200),
                         seen=int(meta.get("seen") or 0), matched=int(meta.get("matched") or 0), calls=calls,
                         sockets=[_socket(i, s, cookies) for i, s in enumerate(sockets, 1)], session=session,
                         capture=cid, capture_dir=str(folder))
    _summary(reply)
    reply.notes.append(f"read back from capture {cid}, made {_age(meta.get('saved'))} ago; nothing was opened, and "
                       f"the replays' withheld values are kept for this process again")
    if len(entries) > cap:
        reply.notes.append(f"{len(entries) - cap} more calls in the capture, not listed (max_calls {cap}); "
                           f"capture='{cid}#n' reads one")
    _fit(reply)
    return reply


async def _one(reply, meta, folder, cid, n):
    cookies = _cookies_of(meta)
    entries = _upto(meta, cid, n)
    calls, vaults = _calls(entries, cookies, str(meta.get("session") or "inspect"), str(meta.get("user_agent") or ""))
    call, entry = calls[-1], entries[-1]
    reply.capture, reply.what = f"{cid}#{n}", _what(call)
    refs = _refs(entry.url, entry.headers.get("cookie"), cookies)
    if reply.part == "headers":
        reply.call = call
        shown = {}
        for name, value in entry.response_headers:
            low = name.lower()
            if low == "set-cookie":
                continue
            held = _secret(low, value) or _cookie_valued(value, refs)
            text = WITHHELD if held else clip(value, HEADER_SHOWN_CHARS)
            shown[low] = f"{shown[low]}, {text}" if low in shown else text
        reply.response_headers = shown
        reply.cookies_set = list(dict.fromkeys(name for name, _ in _set_cookies(entry.response_headers)))
        return
    if reply.part == "body":
        har = await asyncio.to_thread(_load_har, folder, cid)
        raw, why = _body_bytes(har[n - 1] if n - 1 < len(har) else None)
        if raw is None:
            reply.notes.append(f"the answer's body is not in the capture: {why}")
            return
        await asyncio.to_thread(_body_part, reply, folder, n, raw, entry.content_type, refs)
        return
    vault = vaults[request_mod._origin_of(entry.url)]
    await asyncio.to_thread(_command_part, reply, folder, n, call, entry, vault, cookies, reply.part)


# -- from_capture: a captured call sent again ---------------------------------------------

def _merge_patch(target, patch):
    """rfc 7396's json merge patch: an object patch merges key by key, a
    null removes the key, anything else replaces."""
    if not isinstance(patch, dict):
        return patch
    out = dict(target) if isinstance(target, dict) else {}
    for key, value in patch.items():
        if value is None:
            out.pop(key, None)
        else:
            out[key] = _merge_patch(out.get(key), value)
    return out


def _json_text(text):
    """the json object or list `text` holds, or None."""
    if not isinstance(text, str) or text.lstrip()[:1] not in ("{", "["):
        return None
    try:
        return jsonshape.read(text)
    except ValueError:
        return None


def _without_params(url, names):
    """`url` without the query parameters named, the rest as captured."""
    parts = urlsplit(url)
    kept = [p for p in parts.query.split("&") if p and unquote(p.partition("=")[0].replace("+", " ")) not in names]
    return urlunsplit((parts.scheme, parts.netloc, parts.path, "&".join(kept), parts.fragment))


def _form_fields(text):
    """the fields of a urlencoded body, a repeated name as a list, its
    placeholders as they are (http_request fills them)."""
    out = {}
    for name, value in parse_qsl(text, keep_blank_values=True):
        if name in out:
            out[name] = [*out[name], value] if isinstance(out[name], list) else [out[name], value]
        else:
            out[name] = value
    return out


def _patched(cid, n, call, entry, given):
    """the request from_capture sends: call `n` as its replay sends it, with
    only what `given` names changed. _Unread for what it does not send."""
    replay, captured = call.replay, entry.method
    if not replay:
        raise _Unread(f"call {n} is a {clip(captured, 20)!r}, a method no replay sends")
    method = str(given.get("method") or captured).strip().upper()
    if "method" not in given and captured not in REPLAYED:
        raise _Unread(f"call {n} is a {captured}, sent again only with method={captured!r} given")
    for key in ("headers", "params", "form"):
        if key in given and not isinstance(given[key], dict):
            raise _Unread(f"{key} must be an object of name: value")
    url = str(given["url"]).strip() if "url" in given else replay["url"]
    params = None
    if "params" in given:
        # the named parameters go last, through http_request's params, which
        # fills a placeholder in them and encodes them; null removes one
        url = _without_params(url, set(given["params"]))
        params = {k: v for k, v in given["params"].items() if v is not None} or None
    headers = dict(replay.get("headers") or {})
    if "headers" in given:
        named = {str(k).strip().lower() for k in given["headers"]}
        headers = {**{k: v for k, v in headers.items() if k.lower() not in named}, **given["headers"]}
    body, json_value, form = replay.get("body"), replay.get("json_body"), None
    retyped = False
    if "body" in given:
        body, json_value = given["body"], None
    elif "json_body" in given:
        base = json_value if json_value is not None else _json_text(body)
        patch = given["json_body"]
        if isinstance(base, dict) and isinstance(patch, dict):
            try:
                merged = _merge_patch(base, patch)
            except RecursionError:
                raise _Unread("json_body is nested too deep to merge") from None
            if json_value is not None:
                json_value = merged
            else:
                body = dumps(merged)  # a json body under another type (algolia's form type) stays as it went
        else:
            retyped = json_value is None and body is not None
            body, json_value = None, patch
    elif "form" in given:
        ctype = next((str(v) for k, v in headers.items() if k.lower() == "content-type" and v), "").lower()
        if body is not None and "x-www-form-urlencoded" in ctype and _json_text(body) is None:
            fields = _form_fields(body)
            for key, value in given["form"].items():
                if value is None:
                    fields.pop(key, None)
                else:
                    fields[key] = value
            body, form = None, fields
        else:
            retyped = True
            body, json_value, form = None, None, given["form"]
    notes = []
    if method in ("GET", "HEAD") and captured not in ("GET", "HEAD") and not {"body", "json_body", "form"} & set(given):
        if body is not None or json_value is not None:
            notes.append(f"the captured body is left out: a {method} carries none")
        body = json_value = None
        retyped = True
    if retyped:
        # the body is of another kind now: http_request writes its type
        headers = {k: v for k, v in headers.items() if k.lower() != "content-type"}
    changed = [k for k in ("url", "method", "headers", "params", "body", "json_body", "form") if k in given]
    notes.insert(0, f"from_capture {cid}#{n}: the captured {captured} of {clip(call.url, 300)}, sent again "
                    + (f"with {', '.join(changed)} changed" if changed else "as the browser sent it"))
    if method not in request_mod.SAFE_METHODS:
        notes.append(f"a {method} sent again does again what it did: what it posted, ordered or deleted, once more")
    return {"url": url, "method": method, "headers": headers, "params": params, "body": body, "json": json_value,
            "form": form, "notes": notes}


def _retries(nexts, ref, given):
    """the next calls of a failed replay: an http_request retry as
    from_capture again, the placeholders its url carries being the
    capture's alone."""
    out = []
    for c in nexts:
        if c.tool == "http_request":
            out.append(NextCall(tool="http_request", args={"from_capture": ref, **given,
                                                           **{k: v for k, v in c.args.items() if k == "warmup"}}))
        else:
            out.append(c)
    return out


async def replay(rt, ref, *, url=None, method=None, headers=None, params=None, body=None, json=None, form=None,
                 session=None, profile=None, **rest):
    """http_request(from_capture=ref): call n of a capture sent again as its
    replay sends it, with only the arguments given changed: `url` and
    `method` replace the captured ones, `params` the query parameters of
    their names (null removes one), `headers` the headers of their names
    (null keeps one from being sent), `body` the body; `json` is merged into
    a captured json body (rfc 7396: null removes a key) and `form` into a
    captured form, or else replaces the body. a captured PUT, PATCH or
    DELETE goes out only with its method given. its withheld values go to
    the capture's session and the call's origin alone. `rest` goes to
    http_request as it is. never raises."""
    text = str(ref or "").strip()
    given = {k: v for k, v in (("url", url), ("method", method), ("headers", headers), ("params", params),
                               ("body", body), ("json_body", json), ("form", form), ("session", session),
                               ("profile", profile)) if v is not None}
    try:
        cid, n = _parse_ref(text, need_n=True)
        meta = await asyncio.to_thread(_load_meta, _root(rt) / cid, cid)
        entries = _upto(meta, cid, n)
        captured_session = str(meta.get("session") or "inspect")
        calls, vaults = _calls(entries, _cookies_of(meta), captured_session, str(meta.get("user_agent") or ""))
        call, entry = calls[-1], entries[-1]
        plan = _patched(cid, n, call, entry, given)
    except _Unread as e:
        return request_mod.HttpReply(url=clip(str(url or ""), request_mod.URL_CHARS),
                                     method=clip(str(method or ""), 20), error=f"not sent: from_capture {e}")
    except Exception as e:  # the reply names the failure; the log keeps the traceback
        log.exception("inspect: from_capture %s", clip(text, 40))
        return request_mod.HttpReply(error=net.bug(e))
    origin = request_mod._origin_of(entry.url)
    reply = await request_mod.http_request(
        rt, plan["url"], method=plan["method"], headers=plan["headers"], params=plan["params"], body=plan["body"],
        json=plan["json"], form=plan["form"], profile=profile or call.replay["profile"],
        session=session or captured_session, capture_values={(captured_session, origin): vaults[origin].values},
        **rest)
    reply.notes[:0] = plan["notes"]
    reply.next = _retries(reply.next, f"{cid}#{n}", given)
    return reply


# -- the tool -------------------------------------------------------------------

async def inspect(rt, url=None, wait_s=None, match=None, max_calls=None, wait_for=None, search=None, capture=None,
                  part=None, page_fetch=None, scripts=False):
    """the xhr and fetch calls `url` makes in the real browser, as an
    InspectReply; with `page_fetch`, a url the page fetches itself among
    them; with `scripts`, the endpoints and search keys its own scripts
    name besides (the script scan, which also stands in for a browser that
    cannot run); with `capture`, an earlier capture read back instead
    (read_capture). never raises."""
    if capture:
        reply = await read_capture(rt, capture, part, max_calls)
        unused = [k for k, v in (("url", url), ("match", match), ("wait_for", wait_for), ("search", search),
                                 ("page_fetch", page_fetch), ("scripts", scripts)) if v]
        if unused:
            reply.notes.append(f"{', '.join(unused)} not used: capture reads an earlier capture, nothing is opened")
        return reply
    started = time.monotonic()
    reply = InspectReply(url=clip(str(url or "").strip(), request_mod.URL_CHARS))
    deadline = float(rt.config.FETCH_DEADLINE_S)
    try:
        async with asyncio.timeout(deadline):
            await _run(rt, reply, url, wait_s, match, max_calls, wait_for, search, part, deadline, page_fetch,
                       bool(scripts))
    except TimeoutError:
        reply.error = f"timeout: the page and its calls took longer than {deadline:.0f}s (FETCH_DEADLINE_S)"
    except Exception as e:  # the reply names the failure; the log keeps the traceback
        log.exception("inspect: %s", net._short(reply.url))
        reply.error = net.bug(e)
    reply.timing_ms = int((time.monotonic() - started) * 1000)
    log.info("inspect: %s -> %d calls in %dms%s", net._short(reply.url), len(reply.calls), reply.timing_ms,
             f" ({net.cut_onions(reply.error[:120])})" if reply.error else "")
    return reply


class _NotOpened(Exception):
    """an argument keeps the page from being opened; the message is the reply's error."""


def _regex(text, name):
    if not text:
        return None
    if len(text) > MATCH_MAX_CHARS:
        raise _NotOpened(f"not opened: {name} is {len(text):,} characters; at most {MATCH_MAX_CHARS}")
    try:
        return regex.compile(text)  # its search takes a timeout (see MATCH_TIMEOUT_S)
    except regex.error as e:
        raise _NotOpened(f"not opened: {name} {clip(text, 80)!r} is no regex ({e})") from None


def _words(search):
    if search is None or not str(search).strip():
        return None
    words = " ".join(str(search).split())
    if len(words) > SEARCH_MAX_CHARS:
        raise _NotOpened(f"not opened: search is {len(words):,} characters; at most {SEARCH_MAX_CHARS}")
    return words


def _fetched(page_fetch):
    """the url page_fetch names, as inspect opens one; _NotOpened for one
    no page may fetch through weltsuche."""
    try:
        target = request_mod._target(page_fetch, None)
    except request_mod._Refused as e:
        raise _NotOpened(f"not opened: page_fetch: {str(e).removeprefix('refused: ')}") from None
    if net.holds_onion(target):
        raise _NotOpened("refused: page_fetch: an onion address is read through tor only (fetch); the browser does not "
                         "open it")
    return target


def _browser_only(url):
    """whether `url` goes to the browser alone, never to the script scan: it
    carries a login or a parameter named like a secret (fetch._named_secret),
    or a token in its path, a jwt or a token's shape after a segment named
    like a secret (/session/<id>). a one-time sign-in link (/auth/magic/
    eyJ...) passed _named_secret, and the scan would have spent it beside the
    browser (security review 2026-11-29); /auth/callback and /api-key/overview
    are pages of a docs site."""
    if _named_secret(url):
        return True
    path = urlsplit(url).path
    segments = [unquote(s) for s in path.split("/") if s]
    return bool(_JWT.search(path)) or any(_SECRET_NAME.search(name) and _TOKEN_SEGMENT.fullmatch(value)
                                          for name, value in pairwise(segments))


async def _without_browser(rt, reply, target, asked, end):
    """the script scan after a browser that could not run: the one asked
    for, or one in its place (SCAN_WITHOUT_BROWSER), begun while SCAN_MIN_S
    are left of the deadline (`end`, monotonic). it reads the page itself,
    after a browser that may have read it, so never at an address with a
    token's shape in its path: a one-time link with an opaque token passed
    _browser_only (second security review 2026-11-29)."""
    if not asked and not SCAN_WITHOUT_BROWSER:
        return
    # a slug with a number in it (getting-started-2024-guide) was skipped as a token (2026-11-30)
    if _browser_only(target) or _token_path(target):
        reply.notes.append("the page's scripts were not scanned in the browser's place: its address holds a token or "
                           "a secret, which a second read of the page could spend")
        return
    left = end - time.monotonic() - 2
    if left < SCAN_MIN_S:
        reply.notes.append(f"the page's scripts were not scanned in the browser's place: {max(0.0, left):.0f}s were "
                           f"left of the deadline")
        return
    reply.notes.append("the browser could not run (see error): the page and its own scripts were read without it "
                       "in its place (the script scan), which finds what their code names, not what it calls")
    session = _session_for(target)
    vaults = _Kept(rt, session)
    _scanned(reply, await scriptscan.scan(rt, target, min(SCAN_S, left)), vaults, session)
    for origin, vault in vaults.items():
        request_mod.keep_withheld(rt, session, origin, vault.values)


async def _scan_rendered(rt, reply, r, end):
    """the script scan of the page as the browser rendered it, its own
    scripts asked for outside the browser, or None with a note. the page is
    never read again: the scan's own read beside the browser could spend a
    one-time link (second security review 2026-11-29)."""
    html, page = r.html or r.source, r.final_url or r.url
    left = end - time.monotonic() - 10
    if not html:
        why = "the browser ended on no html page"
    elif _browser_only(page):
        why = "the address the page ended on carries a login, a secret or a token, which goes to the browser alone"
    elif left < SCAN_MIN_S:
        why = f"{max(0.0, left):.0f}s were left of the deadline"
    else:
        return await scriptscan.scan(rt, page, min(SCAN_S, left), html=html)
    reply.notes.append(f"the page's scripts were not scanned: {why}")
    return None


async def _run(rt, reply, url, wait_s, match, max_calls, wait_for, search, part, deadline, page_fetch=None,
               scripts=False):
    notes = reply.notes
    if not str(url or "").strip():
        reply.error = "not opened: give url (the page to open) or capture (an earlier capture to read back)"
        return
    try:
        target = request_mod._target(url, None)
    except request_mod._Refused as e:
        reply.error = str(e) if str(e).startswith("refused:") else f"not opened: {e}"
        return
    reply.url = clip(target, request_mod.URL_CHARS)
    if net.holds_onion(target):
        reply.error = "refused: an onion address is read through tor only (fetch); the browser does not open it"
        return
    wait = WAIT_S if wait_s is None else max(0.0, min(MAX_WAIT_S, float(wait_s)))
    cap = MAX_CALLS if max_calls is None else max(1, min(MAX_CALLS_MAX, int(max_calls)))
    try:
        pattern, waiting, words = _regex(match, "match"), _regex(wait_for, "wait_for"), _words(search)
        fetched = _fetched(page_fetch) if page_fetch else None
    except _NotOpened as e:
        reply.error = str(e)
        return
    if part:
        notes.append("part not used: it reads a call of an earlier capture (capture='id#n')")
    if _named_secret(target):
        notes.append("the url carries a login or a parameter named like a secret: opened in the browser only")
    if scripts and _browser_only(target):
        notes.append("scripts not used: the url carries a login, a secret or a token, which goes to the browser alone; "
                     "the script scan asks for the page's scripts outside it, the page's address their referer")
        scripts = False

    capture = _Capture(pattern, wait, waiting, words, fetched)
    end = time.monotonic() + deadline
    try:
        r = await browser.render(rt, target, budget_s=deadline - 10 - (SCAN_MIN_S if scripts else 0), tap=capture)
    except net.UnsafeUrl as e:
        reply.error = f"refused: {e}"
        return
    except net.DNSError as e:
        reply.error = f"network error: {net.describe(e)}"
        return
    except browser.BrowserError as e:
        reply.error = f"browser: {e}"
        await _without_browser(rt, reply, target, scripts, end)
        # the stand-in's reply went out unfitted: 262,244 characters (second security review 2026-11-29)
        _fit(reply)
        return
    found = await _scan_rendered(rt, reply, r, end) if scripts else None
    # the page's own address keeps no secret either: a sign-in that ended on
    # ...?session_token= showed it (review 2026-11-27)
    reply.final_url = clip(_url(r.final_url, [], [], _Vault())[0], request_mod.URL_CHARS)
    reply.status = r.status
    reply.title = clip(capture.title, 200)
    reply.seen, reply.matched = capture.seen, capture.matched
    notes.extend(r.notes)
    notes.extend(capture.notes)
    reply.session = _session_for(target)
    reply.calls, vaults = _calls(capture.entries[:cap], capture.cookies, reply.session, r.user_agent)
    _summary(reply)
    if found is not None:
        vaults = _Kept(rt, reply.session, vaults)
        _scanned(reply, found, vaults, reply.session)
    for origin, vault in vaults.items():
        request_mod.keep_withheld(rt, reply.session, origin, vault.values)
    reply.sockets = [_socket(i, s, capture.cookies) for i, s in enumerate(capture.sockets, 1)]
    if capture.sockets_left:
        notes.append(f"{capture.sockets_left} more websockets not kept (SOCKETS_MAX {SOCKETS_MAX})")
    if any(s.dropped for s in capture.sockets):
        notes.append(f"websocket frames past {FRAMES_MAX} a socket, or past the capture's bytes, are counted, not kept")
    if reply.calls:
        reply.cookies_imported = await _import(rt, reply.session, capture.cookies, reply.calls)
        notes.append(f"each replay is an http_request call: session {reply.session!r}, profile {REPLAY_PROFILE}, "
                     f"its jar holding the browser's cookies for the hosts called; a POST sent again posts again")
        if any(vault.values for vault in vaults.values()):
            notes.append(f"a {{withheld:NAME}} in a replay is filled in by http_request for session "
                         f"{reply.session!r} and the origin (scheme, host and port) the value came from, while this "
                         f"weltsuche process runs")
    if r.wall:
        wall = f"the page stayed a wall in the browser ({r.wall})"
        if reply.calls or reply.sockets:
            notes.append(f"{wall}; the calls it made are listed")
        else:
            reply.error = f"blocked: {wall}, and it made no matching call"
    elif not capture.seen and not capture.sockets_seen:
        notes.append("the page made no xhr or fetch call while it was watched; a larger wait_s, or the page's "
                     "data is in its html (fetch with raw=true)")
    elif not reply.calls and not reply.sockets:
        notes.append(f"none of the page's {capture.seen} xhr and fetch calls matched {clip(match, 80)!r}")
    await _keep(rt, reply, capture, r, target)
    kept = len(capture.entries)
    if kept > len(reply.calls):
        notes.append(f"{kept - len(reply.calls)} more matching calls are in the capture, not listed (max_calls {cap})"
                     + (f"; inspect(capture='{reply.capture}#n') reads one" if reply.capture else ""))
    if capture.matched > kept:
        notes.append(f"{capture.matched - kept} more matching calls were neither listed nor kept "
                     f"(KEPT_CALLS {KEPT_CALLS}); `match` narrows them")
    _fit(reply)
