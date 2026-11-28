"""inspect: open a page in the real browser and list the xhr and fetch calls
its scripts make, each with a ready http_request call that replays it.

the page is rendered by browser.render (the same vetting of every request,
the same per-site context, challenge waits and warm-up), with a tap that
records the page's xhr and fetch requests while it loads and for `wait_s`
after. each call comes with its method, url, request headers, a body
excerpt, status, content type, size and, for a json answer, its top-level
keys and a short excerpt.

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
the model seeing them.

never raises: every failure is named in `error`, every cut in `notes`.
"""

import asyncio
import json
import logging
import re
import time
from typing import Any
from urllib.parse import unquote, urlencode, urlsplit, urlunsplit

from pydantic import BaseModel, Field

from . import browser, net
from . import request as request_mod
from .fetch import _holds_secret
from .jsonshape import clip, dumps, parse_json, shape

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
# shortcut: `match` runs on each url cut to this length with python's re, which a
# pathological pattern can stall; run it in a child like request's find if models write such patterns
MATCH_URL_CHARS = 1000
# one call's request headers, body and response reads together
READ_S = 5.0
BODY_READ_MAX = 2_000_000
HEADER_SHOWN_CHARS = 300
BODY_EXCERPT_CHARS = 500
REPLAY_BODY_CHARS = 20_000
JSON_EXCERPT_CHARS = 600
JSON_KEYS = 40
# a value under a name like a secret is withheld from this length on (a
# country "code=de" is none); a cookie's value is matched from this length on
SECRET_VALUE_CHARS = 8
REPLY_TARGET_CHARS = 150_000
# camoufox is a firefox: its cookies ride on curl's firefox fingerprint
REPLAY_PROFILE = "firefox"
WITHHELD = "<withheld>"

_CAPTURED = ("xhr", "fetch")
# headers http_request writes itself for the profile and the kind of request
_LEFT_OUT = frozenset(("host", "accept-encoding", "accept-language", "cookie", "priority", "dnt", "sec-gpc",
                       "upgrade-insecure-requests", "pragma", "cache-control", "sec-fetch-dest", "sec-fetch-mode",
                       "sec-fetch-site", "sec-fetch-user")) | request_mod._CURL_WRITES
_ALWAYS_SECRET = frozenset(("authorization", "proxy-authorization"))
_SECRET_NAME = re.compile(r"csrf|xsrf|token|secret|session|signature|passw|jwt|api[-_]?key|access[-_]?key|"
                          r"(?:^|[-_])(?:auth|key|sig|sid)(?:$|[-_])", re.I)
_JWT = re.compile(r"eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.")
_COOKIE_NAME = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+")
_REF_UNSAFE = re.compile(r"[^A-Za-z0-9_.-]+")
_BOUNDARY = re.compile(r'boundary="?([^";]+)"?', re.I)
_PART_NAME = re.compile(r'\bname="([^"]*)"', re.I)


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


class Call(BaseModel):
    """one xhr or fetch call of the page, numbered in the order it was sent.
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
    json_keys: list[str] = Field(default_factory=list)
    json_excerpt: str = ""
    error: str = ""
    withheld: list[str] = Field(default_factory=list)
    replay: dict[str, Any] = Field(default_factory=dict)


class InspectReply(BaseModel):
    """`calls` the page's xhr and fetch calls that matched (at most
    max_calls); `seen` how many it made, `matched` how many of them matched.
    `session` is the http_request session the replays use, its jar holding
    the browser's cookies for the hosts called (`cookies_imported`)."""
    url: str
    final_url: str = ""
    status: int | None = None
    title: str = ""
    error: str = ""
    seen: int = 0
    matched: int = 0
    calls: list[Call] = Field(default_factory=list)
    session: str = ""
    cookies_imported: int = 0
    notes: list[str] = Field(default_factory=list)
    timing_ms: int = 0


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


class _Capture:
    """the tap browser.render calls: attach before the page loads, linger
    after, while the page is still open."""

    def __init__(self, pattern, max_calls, wait_s):
        self.pattern, self.max_calls, self.wait_s = pattern, max_calls, wait_s
        self._reset()

    def _reset(self):
        self.entries, self.by_request = [], {}
        self.seen = self.matched = 0
        self.in_flight, self.tasks = set(), set()
        self.last_event = time.monotonic()
        self.cookies, self.title, self.notes = [], "", []

    def attach(self, page):
        # a render that starts again after a crash attaches to its new page
        self._reset()
        page.on("request", self._on_request)
        page.on("requestfinished", self._on_finished)
        page.on("requestfailed", self._on_failed)

    def _on_request(self, request):
        if request.resource_type not in _CAPTURED or not request.url.startswith(("http:", "https:")):
            return
        self.seen += 1
        self.in_flight.add(request)
        self.last_event = time.monotonic()
        if self.pattern is not None and not self.pattern.search(request.url[:MATCH_URL_CHARS]):
            return
        self.matched += 1
        if len(self.entries) < self.max_calls:
            entry = _Entry(request)
            self.entries.append(entry)
            self.by_request[request] = entry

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
                if entry.status in net.REDIRECTS or (entry.size is not None and entry.size > BODY_READ_MAX):
                    return
                entry.answer = await resp.body()
                entry.size = len(entry.answer)
        except TimeoutError:
            entry.error = entry.error or f"its headers or answer were not readable within {READ_S:.0f}s"
        except error as e:
            # a body playwright keeps no copy of (a redirect, a page that moved on)
            entry.error = entry.error or f"its answer could not be read out of the browser ({browser._first_line(e)})"

    async def linger(self, page, end):
        error, _ = browser._errors()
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
            _, late = await asyncio.wait(tasks, timeout=max(0.5, min(READ_S + 1, end - time.monotonic())))
            for task in late:
                task.cancel()
            if late:
                self.notes.append(f"{len(late)} call(s) could not be read out of the browser in time")
        try:
            self.cookies = await page.context.cookies()
            self.title = await page.title()
        except error as e:
            if browser._crashed(e):
                raise
            self.notes.append(f"the browser's cookies were not readable ({browser._first_line(e)}); the replays "
                              f"go without them")


# -- turning a captured call into a reply entry ---------------------------------------

def _refs(entry, cookies):
    """(value, cookie name, fillable) for every cookie this call sent and
    every cookie the context holds, longest value first, so a value inside
    another is replaced last. fillable: http_request fills it for the call's
    url from the replay's jar ({cookie:NAME}). kept to the call's host, the
    value of the site's own cookie a script carried to another host was
    shown and replayed as it was (review 2026-11-27)."""
    parts = urlsplit(entry.url)
    host, https = (parts.hostname or "").lower(), parts.scheme == "https"
    out = {}
    for pair in (entry.headers.get("cookie") or "").split(";"):
        name, eq, value = pair.strip().partition("=")
        if eq and name:
            out.setdefault(value, (name, True))
    for c in cookies:
        value, name = c.get("value") or "", c.get("name") or ""
        fillable = _domain_matches(host, c.get("domain") or "") and (https or not c.get("secure"))
        if name and (value not in out or (fillable and not out[value][1])):
            out[value] = (name, fillable)
    return sorted(((v, n, f) for v, (n, f) in out.items() if len(v) >= SECRET_VALUE_CHARS),
                  key=lambda p: -len(p[0]))


def _domain_matches(host, domain):
    domain = domain.lower().lstrip(".")
    return bool(domain) and (host == domain or host.endswith("." + domain))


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
    """_scrub_json's pair, or None for json nested deeper than a walk of it
    goes: python's json reads 2,000 levels, and the walk's RecursionError
    ended the whole inspect as an internal error (measured 2026-11-27)."""
    try:
        return _scrub_json(value, refs, withheld, vault)
    except RecursionError:
        return None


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
            value = json.loads(text)
        except (ValueError, RecursionError):
            value = None  # RecursionError: 100,000 nested brackets, read as text below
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
    """(top-level keys, excerpt) of a json answer, or ((), ""): its values
    withheld as a request's are. an answer that carried a token or echoed a
    cookie's value showed it (review 2026-11-27); what it carries is kept
    for no replay."""
    if not entry.answer or not ("json" in entry.content_type or entry.answer.lstrip()[:1] in (b"{", b"[")):
        return [], ""
    try:
        value, _ = parse_json(entry.answer.decode("utf-8", "replace"))
    except ValueError:
        return [], ""
    if isinstance(value, dict):
        keys = [clip(k, 60) for k in list(value)[:JSON_KEYS]]
    elif isinstance(value, list):
        keys = [f"[{len(value)} items]"]
    else:
        keys = []
    pair = _scrubbed(value, refs, [], _Vault())
    if pair is None:
        withheld.append("json answer: nested too deep to look through for secrets; no excerpt")
        return keys, ""
    shown = pair[0]
    shaped, _, _ = shape(shown, JSON_EXCERPT_CHARS, "")
    return keys, clip(dumps(shaped) if shaped is not None else dumps(shown), JSON_EXCERPT_CHARS + 200)


def _call(n, entry, cookies, session, user_agent, vault):
    refs = _refs(entry, cookies)
    withheld = []
    shown_url, replay_url = _url(entry.url, refs, withheld, vault)
    shown, headers = _headers(entry, refs, withheld, vault)
    if user_agent and not any(k.lower() == "user-agent" for k in headers):
        headers["User-Agent"] = user_agent
    excerpt, body_args = _body(entry, refs, withheld, vault)
    keys, json_excerpt = _answer_json(entry, refs, withheld)
    replay = {"url": replay_url}
    if entry.method != "GET":
        replay["method"] = entry.method
    replay["headers"] = headers
    replay.update(body_args)
    replay.update(session=session, profile=REPLAY_PROFILE)
    return Call(n=n, type=entry.type, method=entry.method, url=shown_url, status=entry.status,
                content_type=entry.content_type, size=entry.size, request_headers=shown,
                cookies_sent=_cookie_names(entry), request_body=excerpt, json_keys=keys, json_excerpt=json_excerpt,
                error=entry.error, withheld=list(dict.fromkeys(withheld)), replay=replay)


def _session_for(url):
    name = f"inspect-{browser.site_of(url)}"[:40].rstrip(".-_")
    return name if request_mod._SESSION.fullmatch(name) else "inspect"


async def _import(rt, session, cookies, calls):
    """the browser's cookies for the hosts called, into the replay session's jar."""
    hosts = {(urlsplit(c.url).hostname or "").lower() for c in calls}
    wanted = [c for c in cookies if any(_domain_matches(h, c.get("domain") or "") for h in hosts)]
    if not wanted:
        return 0
    name = rt.http.session_name(request_mod.jar_name(session), REPLAY_PROFILE)
    return await rt.http.import_cookies(name, wanted)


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
        call.json_excerpt = ""
    reply.notes.append("json excerpts left out to fit the reply")
    dropped = 0
    while reply.calls and size() > REPLY_TARGET_CHARS:
        reply.calls.pop()
        dropped += 1
    if dropped:
        reply.notes.append(f"the last {dropped} calls left out to fit the reply; `match` narrows the list")


# -- the tool -------------------------------------------------------------------

async def inspect(rt, url, wait_s=None, match=None, max_calls=None):
    """the xhr and fetch calls `url` makes in the real browser, as an
    InspectReply; never raises."""
    started = time.monotonic()
    reply = InspectReply(url=clip(str(url or "").strip(), request_mod.URL_CHARS))
    deadline = float(rt.config.FETCH_DEADLINE_S)
    try:
        async with asyncio.timeout(deadline):
            await _run(rt, reply, url, wait_s, match, max_calls, deadline)
    except TimeoutError:
        reply.error = f"timeout: the page and its calls took longer than {deadline:.0f}s (FETCH_DEADLINE_S)"
    except Exception as e:  # the reply names the failure; the log keeps the traceback
        log.exception("inspect: %s", net._short(reply.url))
        reply.error = (f"internal {type(e).__name__}: {clip(e, 500)} (a weltsuche bug; the traceback is in "
                       f"weltsuche.log in the data folder)")
    reply.timing_ms = int((time.monotonic() - started) * 1000)
    log.info("inspect: %s -> %d calls in %dms%s", net._short(reply.url), len(reply.calls), reply.timing_ms,
             f" ({net.cut_onions(reply.error[:120])})" if reply.error else "")
    return reply


async def _run(rt, reply, url, wait_s, match, max_calls, deadline):
    notes = reply.notes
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
    pattern = None
    if match:
        if len(match) > MATCH_MAX_CHARS:
            reply.error = f"not opened: match is {len(match):,} characters; at most {MATCH_MAX_CHARS}"
            return
        try:
            pattern = re.compile(match)
        except re.error as e:
            reply.error = f"not opened: match {clip(match, 80)!r} is no regex ({e})"
            return
    if _holds_secret(target):
        notes.append("the url carries a login or a parameter named like a secret: opened in the browser only")

    capture = _Capture(pattern, cap, wait)
    try:
        r = await browser.render(rt, target, budget_s=deadline - 10, tap=capture)
    except net.UnsafeUrl as e:
        reply.error = f"refused: {e}"
        return
    except net.DNSError as e:
        reply.error = f"network error: {net.describe(e)}"
        return
    except browser.BrowserError as e:
        reply.error = f"browser: {e}"
        return
    # the page's own address keeps no secret either: a sign-in that ended on
    # ...?session_token= showed it (review 2026-11-27)
    reply.final_url = clip(_url(r.final_url, [], [], _Vault())[0], request_mod.URL_CHARS)
    reply.status = r.status
    reply.title = clip(capture.title, 200)
    reply.seen, reply.matched = capture.seen, capture.matched
    notes.extend(r.notes)
    notes.extend(capture.notes)
    reply.session = _session_for(target)
    # one vault per origin called: a value goes back to the scheme, host and
    # port it came from alone; by host, one captured over https went out over
    # plain http (review 2026-11-27)
    vaults = {}
    reply.calls = [_call(i, e, capture.cookies, reply.session, r.user_agent,
                         vaults.setdefault(request_mod._origin_of(e.url), _Vault()))
                   for i, e in enumerate(capture.entries, 1)]
    for origin, vault in vaults.items():
        request_mod.keep_withheld(rt, reply.session, origin, vault.values)
    if capture.matched > len(reply.calls):
        notes.append(f"{capture.matched - len(reply.calls)} more matching calls not listed (max_calls {cap})")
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
        if reply.calls:
            notes.append(f"{wall}; the calls it made are listed")
        else:
            reply.error = f"blocked: {wall}, and it made no matching call"
    elif not capture.seen:
        notes.append("the page made no xhr or fetch call while it was watched; a larger wait_s, or the page's "
                     "data is in its html (fetch with raw=true)")
    elif not reply.calls:
        notes.append(f"none of the page's {capture.seen} xhr and fetch calls matched {clip(match, 80)!r}")
    _fit(reply)

