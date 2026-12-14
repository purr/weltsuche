"""the touchdown: one raw http request through weltsuche's browser sessions,
for the moment a site refuses search and fetch and the model goes on by
hand. call the json api a page uses, send the headers a site wants
(instagram's X-IG-App-ID), or walk a flow of several steps (open a page,
read its token, post the form) in a cookie jar that lives on between calls
of the same `session` name, and between weltsuche processes: it is a cookie
file like every other session's (cookies/request-<session>[@profile].json).

what it does beyond a plain http client, and why:
- the url and every redirect hop are vetted and pinned by net.Http (_hop:
  vet_url, RESOLVE, the connected address checked again with vet_ip, the
  ports browsers refuse, the host as punycode, the form curl looks its pin
  up by); redirects are followed here, never by curl. a page can ask the
  model to request something, and http://169.254.169.254/ or a router at
  192.168.1.1 must not be what it gets. only http(s), no Host header naming
  a private address, no line breaks in headers, bodies capped both ways.
- the headers a browser sends for what the request is: a page load
  (navigate) or a page script's request (fetch/xhr: cors), told from the
  method, the body and the headers given. a header the caller gives wins;
  null drops one. credentials (and headers filled from a host's cookies)
  stay with their origin: a redirect or a toll's page that leads to another
  host does not carry them on.
- a GET that meets a bot wall goes out again under the other browser
  profiles (each its own cookie jar); a toll on the way (anubis, akamai, a
  cookie script: tolls.py) is paid. the profile that got through is the
  session's first choice from then on, so the later steps of a flow keep
  the cookies it earned.
- the answer comes as json (trimmed to max_chars with its structure kept and
  every cut marked; json_path picks a part), as a page's visible text with
  its forms and meta tokens (a csrf field to post back), or as the raw
  source; `find` returns the places in the raw body that match a regex (a key
  in a script bundle). an answer not shown whole carries a `response_id`:
  passing it back reads the same answer again (another offset, view, find,
  json_path) without sending the request twice, which matters for a POST.
- `storage_state` brings the caller's own logins, when LOGIN_IMPORT is on: a
  playwright storage state file in the data folder's logins/ or listed in
  LOGIN_FILES, read once (_load_login: a
  local regular file, no network or device path, every path the walk builds
  judged before it is looked at, strict json of playwright's shape,
  bounded). its cookies go into the jars of a session of its own (not the
  default) for every profile, as a login (net.Http.logins): in memory alone,
  the session's cookie file neither read nor written while the process
  runs; requests to the login's sites alone, any other host refused before
  anything is sent (net.Http._hop); no toll paid and no warm-up. curl sends
  each cookie only to its own domain and path, and a reply shows
  {cookie:NAME} where an answer echoes a value of the login, renewed or
  not, masked before anything of the answer is cut, paged or decoded
  further (review 2026-11-29), and {withheld:NAME} where it hands out a
  value under a secret's name, a token, a code or a csrf field, masked in
  the session's later replies too (_keep_secrets, review 2026-12-01).
- what an answer can do to this process is bounded: a `find` regex runs in a
  child python that is killed past FIND_TIMEOUT_S (python's re holds the gil
  while it matches), the reading of a body runs in daemon threads of its
  own, the json shown stops at jsonshape.JSON_MAX_DEPTH levels, and the whole reply
  fits REPLY_MAX_CHARS whatever the server sent. an answer is masked for at
  most MASK_MAX_SECRETS values with MASK_MAX_ESCAPES characters to spell
  escaped, their patterns compiled in such a thread (_ready_mask).
- never raises: every failure is named in `error` (dns, timeout, tls,
  refused, an http status with an excerpt of its body, a wall) and every cut
  in `notes`.
"""

import asyncio
import contextlib
import contextvars
import ctypes
import functools
import json as jsonlib
import logging
import math
import ntpath
import os
import re
import secrets
import stat
import sys
import threading
import time
import warnings
import weakref
from collections import Counter, OrderedDict
from dataclasses import dataclass, field
from html.entities import html5
from http import HTTPStatus
from io import BytesIO
from typing import Any, cast
from urllib.parse import parse_qsl, unquote, urlencode, urljoin, urlsplit, urlunsplit

from curl_cffi import CurlECode, CurlOpt
from curl_cffi.requests.exceptions import ImpersonateError, RequestException
from pydantic import BaseModel, Field, PrivateAttr
from selectolax.parser import HTMLParser

from . import fetch as fetch_mod
from . import formats, jsonshape, net, nextcalls, state, tolls
from . import proc as proc_mod
from .models import URL_MAX_CHARS, NextCall
from .jsonshape import NAME_CHARS, XSSI, PathError, clip, dumps, parse_json, parse_path, pick, scrub, shape
from .text import decode_html, visible_text

if sys.platform == "win32":
    import msvcrt
    from ctypes import wintypes

log = logging.getLogger("weltsuche.request")

METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS")
# the methods a browser sends again on its own: only these go out once more
# under another profile after a wall, or after a toll. a POST sent twice can
# order, post or delete twice
SAFE_METHODS = ("GET", "HEAD", "OPTIONS")
VIEWS = ("auto", "text", "html", "json")

# the largest answer read: this tool is for apis and pages, not downloads
# (fetch reads pdfs up to FETCH_MAX_BYTES, which lowers this when smaller).
# curl's MAXFILESIZE counts the decoded bytes: a gzip or zstd body that
# unpacks to 200 mb stopped at 5 mb in a second (measured 2026-11-24)
MAX_BYTES = 5_000_000
# the largest body sent: one the model wrote into a tool call
MAX_UPLOAD_BYTES = 1_000_000
MIN_CHARS, MAX_CHARS, DEFAULT_CHARS = 200, 60_000, 20_000
# the longest reply: max_chars of body plus the envelope (headers, forms,
# notes). server.py declares it on the tool (anthropic/maxResultSizeChars),
# or claude code saves a reply past 50,000 characters to a file and shows a
# preview (see fetch.FETCH_MANY_REPLY_MAX_CHARS). _fit holds every reply to
# it: 3,000 response headers made a reply of 412,000 characters, twelve big
# forms one of 2.4 million (measured 2026-11-24)
REPLY_MAX_CHARS = 80_000
# what the fields beside the body may take before _fit cuts them
ENVELOPE_CHARS = 20_000

# answers kept for response_id: in memory, for the session that asked (one
# weltsuche process per claude code session), never on disk: a 5 mb answer
# per truncated reply would pile up in the data folder for days
KEEP_S = 1800
KEEP_MAX_CHARS = 20_000_000
KEEP_MAX_ANSWERS = 40

HEADER_VALUE_CHARS = 400
MAX_HEADERS_SHOWN, HEADERS_CHARS = 60, 10_000
MAX_REQUEST_HEADERS = 64
MAX_HEADER_NAME = 256
REQUEST_HEADER_CHARS = 8192
MAX_COOKIES = 50
MAX_COOKIES_SHOWN = 50
# a browser keeps a cookie whose name and value hold 4096 octets at most (rfc
# 6265bis, read 2026-11-29): a storage_state cookie's name and value together,
# and the value the cookies argument gives, are held to as many characters
COOKIE_CHARS = 4096
# storage_state: the file, the path that names it, and what of it is taken.
# chromium keeps at most 3300 cookies in all (cookie_monster.cc's
# kMaxCookies), rfc 6265bis an attribute such as a path of 1024 octets and a
# cookie's life of 400 days (both read 2026-11-29)
STATE_MAX_BYTES = 5_000_000
STATE_PATH_CHARS = 1024
STATE_MAX_COOKIES = 3300
STATE_MAX_ORIGINS = 1000
COOKIE_PATH_CHARS = 1024
DOMAIN_CHARS = 253
COOKIE_MAX_AGE_S = 400 * 86400
# the links (junctions, symlinks) followed on the way to the file, as posix's SYMLOOP_MAX
STATE_MAX_LINKS = 40
EXCERPT_CHARS = 300
FIND_CONTEXT = 160
FIND_MAX_MATCHES = 2000
FIND_MAX_PATTERN = 1000
MAX_FORMS, MAX_FIELDS, FIELD_CHARS = 10, 60, 300
MAX_BUTTONS = 20
# every form's names and values together: past this the rest is left out
FORMS_CHARS = 12_000
MAX_TOKENS = 12
URL_CHARS = 2000
HOP_URL_CHARS = 300
# the reading of a body (decoding, the visible text, json) has no time bound
# of its own; the reply does not wait past this for it
RENDER_TIMEOUT_S = 40
# the reading runs in daemon threads of its own, not the executor that
# cookie files, breakers and the cache share: deeply nested inline tags make
# text.visible_text quadratic (31 s for 20,000 nested spans, measured
# 2026-11-24), and such a thread runs on past RENDER_TIMEOUT_S. twenty of
# them would have held every shared worker. past this many still running, a
# reply says so at once instead of starting another
RENDER_OVERDUE_MAX = 3
# a find regex runs in a child python, killed past FIND_TIMEOUT_S. python's
# re holds the gil while it matches: in a thread, a pattern that backtracks
# without end ((a+)+$, or .*x along a minified bundle's one long line) froze
# the whole server, its event loop and every deadline with it (measured
# 2026-11-24: one loop tick in 5 s for (a+)+$ on 25 characters; on 40 it
# would have run for hours). a killed process ends whatever it does
FIND_TIMEOUT_S = 15
# finds of one event loop running at once; another waits for a free one
FIND_CHILDREN = 3
_SESSION = re.compile(r"[a-z0-9][a-z0-9_.-]{0,39}")
_PROFILE = re.compile(r"[a-z][a-z0-9_]{1,30}")
_RESPONSE_ID = re.compile(r"r[0-9a-f]{10}")
# rfc 9110's token: what a header or cookie name may be made of
_TOKEN = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+")
_HOST_VALUE = re.compile(r"(?:[A-Za-z0-9.-]+|\[[0-9A-Fa-f:.]+\])(?::(\d{1,5}))?")
# framing and connection headers are curl's to write: a Content-Length that
# disagrees with the body, or a Transfer-Encoding beside it, makes a request
# that a server and a proxy in front of it read differently (request
# smuggling), and over http/2 they are not allowed at all
_CURL_WRITES = frozenset(("content-length", "transfer-encoding", "connection", "keep-alive", "proxy-connection",
                          "upgrade", "te", "trailer", "expect"))
# net.Http.headers writes these with this case. a caller's "accept" next to
# its "Accept" in one dict went out as two headers, so a caller's name that
# matches one takes its spelling
_CANONICAL = {h.lower(): h for h in ("Accept", "Accept-Language", "Upgrade-Insecure-Requests", "Sec-Fetch-Dest",
                                     "Sec-Fetch-Mode", "Sec-Fetch-Site", "Sec-Fetch-User", "Referer", "Origin",
                                     "Content-Type")}
# a header value may name a cookie of the session's jar: {cookie:csrftoken}.
# django, laravel and instagram want their csrf cookie echoed in a header
# (X-CSRFToken, X-XSRF-TOKEN), and the replies name cookies only, so their
# values (a session's secrets) stay out of the model's context; this sends
# the value without it passing through the model
_COOKIE_REF = re.compile(r"\{cookie:([!#$%&'*+.^_`|~0-9A-Za-z-]+)\}")
# a value inspect withheld from its reply: {withheld:NAME} in the url, params,
# a header or a body, filled from what inspect kept for the session and the
# origin (scheme, host, port) it captured it on. a public search key
# (algolia's x-algolia-api-key) was withheld with no way to send it back, so a
# replay failed (2026-11-26)
_WITHHELD_REF = re.compile(r"\{withheld:([A-Za-z0-9_.-]{1,80})\}")
# a cookie value filled into a header ({cookie:NAME}) is masked in the reply
# from this length on: a shorter one ("1", "de") stands in every page
MASK_MIN_CHARS = 8
# the values one answer is watched for: the cookies its headers name, the
# withheld values it sends and its login's for the sites it went to. a call
# past it is not sent, or its answer not shown, as it could not all be checked
MASK_MAX_SECRETS = 200
# the characters of those values that their other spellings escape (every
# one but an ascii letter or digit), summed: each costs about 0.33 ms to
# compile (measured 2026-11-29), and 200 values of 64 such characters held
# the event loop 4.6 s before their patterns were compiled in a thread
# (_ready_mask). a call past it is refused as one past MASK_MAX_SECRETS
MASK_MAX_ESCAPES = 8192
# a secret whose repeats are longer than this (its longest border, a part that
# both begins and ends some beginning of it: "&&&…", "abab…") gets no regex
# search of its spellings, whose backtracking runs along every repeat: one
# of "&" * 999 + "x" over 60 kb of "&" held the event loop for seconds
# (review 2026-11-29). a login value of that kind is not imported; any other
# secret of that kind is masked as it is written, not in its other spellings
MASK_MAX_BORDER = 16
# the sessions of one process that may hold a login (storage_state) at once
MAX_LOGIN_SESSIONS = 8
# the folder of the data folder whose files storage_state reads, besides
# LOGIN_FILES (_login_path)
LOGINS_FOLDER = "logins"
# a name of a field, parameter or header whose value a login session's reply
# shows as {withheld:NAME} (_secret_name, its words joined by "_"): its last
# word, or a word ending in token or secret
_SECRET_KEY = re.compile(r"(?:^|_)(?:\w*token|\w*secret|code|ticket|session|\w*sess_?id|\w*session_?id|sid|csrf|xsrf|"
                         r"auth|authorization|jwt|password|passwd|api_?key)$")
# the secrets a login session's answers handed out (_keep_secrets) that its
# later replies are masked for, the newest kept: with the login's cookies
# well within MASK_MAX_SECRETS
LOGIN_MAX_SECRETS = 100
# the paths macos's autofs mounts a host for as soon as they are looked at
# (its -hosts map at /net, and /Network): a network path by another name
_AUTOMOUNTS = ("/net/", "/network/") if sys.platform == "darwin" else ()
# a storage_state cookie's fields as playwright writes them
# (BrowserContext.storage_state, 1.62), each with the json kind it must have
_STATE_FIELDS = {"name": str, "value": str, "domain": str, "path": str, "expires": float, "httpOnly": bool,
                 "secure": bool, "sameSite": str}
_KIND_NAMES = {str: "text", float: "a finite number", bool: "true or false"}
_SAME_SITE = ("Strict", "Lax", "None")
# a cookie's domain as browsers keep it: a host name in ascii (punycode) or an
# ipv4 address, with a leading dot for a domain cookie
_COOKIE_DOMAIN = re.compile(r"\.?[a-z0-9_-]+(?:\.[a-z0-9_-]+)*")
# a junction's target as os.readlink gives it, \\?\D:\... (measured
# 2026-11-29): a local drive in the long form
_LONG_LOCAL = re.compile(r"\\\\\?\\(?=[A-Za-z]:\\)")
_DRIVE_REMOTE = 4  # GetDriveTypeW's answer for a network drive
_NETWORK_PATH = ("refused: storage_state names a network or device path (\\\\server\\share, //server/share, "
                 "\\\\?\\, \\\\.\\, a network drive); only a file on this machine's own disks is read: on windows, "
                 "opening a network path sends the account's login hash (ntlm) to that machine")


def _named_references():
    """each character html's named references write, with the names (html5's,
    html 4's among them) without their ";", which a parser does not always need."""
    named = {}
    for name, text in html5.items():
        if len(text) == 1:
            named.setdefault(text, set()).add(name.rstrip(";"))
    return {ch: sorted(names) for ch, names in named.items()}


# php's htmlentities(ENT_HTML5) writes "+" as &plus;, "/" as &sol; and "=" as
# &equals;, names html 4's codepoint2name does not know (review 2026-11-29)
_NAMED = _named_references()

_MODE_NOTE = {
    "page": "sent as a page load (sec-fetch-mode navigate)",
    "script": "sent as a page script's request (sec-fetch-mode cors)",
}

# the failure kinds of curl's error codes, as the reply names them
_KINDS = {code: kind for name, kind in (
    ("COULDNT_RESOLVE_HOST", "dns"), ("COULDNT_RESOLVE_PROXY", "proxy"), ("COULDNT_CONNECT", "refused"),
    ("OPERATION_TIMEDOUT", "timeout"), ("SSL_CONNECT_ERROR", "tls"), ("PEER_FAILED_VERIFICATION", "tls"),
    ("SSL_CERTPROBLEM", "tls"), ("SSL_CIPHER", "tls"), ("SSL_CACERT_BADFILE", "tls"), ("SSL_ISSUER_ERROR", "tls"),
    ("SSL_PINNEDPUBKEYNOTMATCH", "tls"), ("SSL_INVALIDCERTSTATUS", "tls"), ("ECH_REQUIRED", "tls"),
    ("GOT_NOTHING", "empty reply"), ("SEND_ERROR", "reset"), ("RECV_ERROR", "reset"), ("HTTP2", "http2"),
    ("HTTP2_STREAM", "http2"), ("HTTP3", "http3"), ("QUIC_CONNECT_ERROR", "quic"), ("PARTIAL_FILE", "cut short"),
    ("BAD_CONTENT_ENCODING", "encoding"), ("WEIRD_SERVER_REPLY", "protocol"), ("URL_MALFORMAT", "url"),
    ("UNSUPPORTED_PROTOCOL", "url"), ("FILESIZE_EXCEEDED", "too large"),
) for code in [getattr(CurlECode, name, None)] if code is not None}
# kinds a retry may get past; tls, reset and an empty reply also go to
# another profile: a site that cuts one fingerprint's handshake off may let
# another through
_TRANSIENT = frozenset(("timeout", "reset", "empty reply", "http2", "http3", "quic", "cut short"))
_PROFILE_FAULTS = frozenset(("tls", "reset", "empty reply", "http2"))

_TOKEN_META = re.compile(r"csrf|xsrf|token|nonce|api[-_]?key|app[-_]?id|client[-_]?id", re.I)
# the search a find runs in its child python: stdlib only (-I -S), the text
# on stdin after one line of json, the spans back as json
_FIND_CHILD = """\
import json, re, sys
spec = json.loads(sys.stdin.buffer.readline())
text = sys.stdin.buffer.read().decode("utf-8", "surrogatepass")
spans, more = [], False
for m in re.compile(spec["regex"], re.I).finditer(text):
    if len(spans) >= spec["limit"]:
        more = True
        break
    spans.append((m.start(), m.end()))
sys.stdout.write(json.dumps({"spans": spans, "more": more}))
"""


# -- the reply ----------------------------------------------------------------

class Form(BaseModel):
    """an html form as a browser would submit it: `fields` is what it sends
    (hidden inputs included, checked boxes only, a select's chosen option),
    `buttons` its named submit buttons (a browser sends the one clicked).
    post `fields` back as `form`, to `action`, with `method`."""
    action: str
    method: str = "get"
    id: str = ""
    enctype: str = ""
    fields: dict[str, str | list[str]] = Field(default_factory=dict)
    buttons: dict[str, str] = Field(default_factory=dict)


with warnings.catch_warnings():
    # the field is called json, the name the tool's callers use; it shadows
    # BaseModel.json, pydantic's v1 method that nothing here calls
    warnings.filterwarnings("ignore", message='Field name "json"', category=UserWarning)

    class HttpReply(BaseModel):
        """one http exchange. `status`, `url` (the last one, after
        `redirects`) and `headers` (every response header, long values cut)
        are what the server said. the body is in `json` (a json answer) or
        `text` (a page's visible text, the raw source, or what `find`
        found), `title`, `forms` and `tokens` for an html page. `size` is
        the body in bytes; `truncated` with `next_offset` or `response_id`
        says how to read on. `cookies_set` names the cookies the answers set
        (the session's jar keeps them). `error` says why there is no usable
        answer, `notes` what was done and cut, `tried` the browser profiles
        that met a wall first."""
        status: int | None = None
        url: str = ""
        method: str = ""
        error: str = ""
        redirects: list[str] = Field(default_factory=list)
        content_type: str = ""
        size: int = 0
        title: str = ""
        json: Any = None
        text: str = ""
        chars_total: int = 0
        truncated: bool = False
        next_offset: int | None = None
        response_id: str = ""
        forms: list[Form] = Field(default_factory=list)
        tokens: dict[str, str] = Field(default_factory=dict)
        cookies_set: list[str] = Field(default_factory=list)
        headers: dict[str, str | list[str]] = Field(default_factory=dict)
        notes: list[str] = Field(default_factory=list)
        tried: list[str] = Field(default_factory=list)
        profile: str = ""
        session: str = ""
        timing_ms: int = 0
        # calls worth making after a failure or an error status (nextcalls.for_http)
        next: list[NextCall] = Field(default_factory=list)
        # where `text` starts in the text it pages (offset), when it is a
        # page of one: _fit moves next_offset by it when it cuts the text
        _page_start: int | None = PrivateAttr(default=None)
        # the call went through a jar that holds a login: no query of its urls in weltsuche.log
        _login: bool = PrivateAttr(default=False)


class _Refused(Exception):
    """the request is not sent: an argument is wrong, or leads off the public
    web. the message is the reply's error, after "not sent: "."""


class _Busy(Exception):
    """RENDER_OVERDUE_MAX readings of earlier answers are still running."""


# -- per process state ----------------------------------------------------------

@dataclass
class _State:
    # jar name -> the browser profile that last got an answer through
    sticky: dict = field(default_factory=dict)
    # response_id -> (when, the kept answer)
    kept: OrderedDict = field(default_factory=OrderedDict)
    # jar name -> the session names this process used for it (one per
    # profile, an explicit one like chrome124 included): fresh_session
    # empties every one of them
    jars: dict = field(default_factory=dict)
    # (session, origin) -> {name: value} inspect withheld from its reply
    withheld: dict = field(default_factory=dict)
    # jar name -> the (site, name) of each cookie a storage_state put into it,
    # its site the registrable domain: their values, as their sites renew
    # them, are masked in every reply of the session (_hold_login), no other
    # cookie's
    logins: dict = field(default_factory=dict)
    # jar name -> {value: "{withheld:NAME}"} of what the login's answers handed
    # out under a secret's name (_login_secrets): masked in every later reply
    # of the session too, the newest LOGIN_MAX_SECRETS kept
    secrets: dict = field(default_factory=dict)
    # session (jar name) -> its calls out at the moment (_sending)
    sending: Counter = field(default_factory=Counter)


# keyed by the process's net.Http, so a test's runtime starts with nothing
_STATES = weakref.WeakKeyDictionary()


def _state(rt):
    if rt.http not in _STATES:
        _STATES[rt.http] = _State()
    return _STATES[rt.http]


def keep_withheld(rt, session, origin, values):
    """keep the values inspect withheld from its reply (name -> value) for
    the replays of `session` to `origin` (scheme://host[:port], as
    _origin_of writes it) alone: keyed by the host, a value captured over
    https went out over plain http, and to another port of the host (review
    2026-11-27). a new capture replaces them. in memory only: a value lives
    as long as the process."""
    _state(rt).withheld[(session, origin)] = dict(values)


def _hold(filled, value, placeholder):
    """`value` into `filled` under its placeholder, and the value decoded
    when it was captured encoded; _masked writes every spelling of either
    as the placeholder (_spelled). an empty value is held under no
    spelling: replaced everywhere, "" wrote the placeholder between every
    two characters."""
    for base in {value, unquote(value)} - {""}:
        filled[base] = placeholder


class _Filled(dict):
    """each value a call sent mapped to its placeholder (_hold), with the
    patterns its mask compiled for it, kept for that call alone: shared
    caches of 1,024 patterns were evicted by more than about 5 calls masked
    at once, each compiling its patterns again for every field (2026-11-30)."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.text_patterns: dict[str, re.Pattern[str]] = {}
        self.bytes_patterns: dict[str, re.Pattern[bytes]] = {}

    def text_pattern(self, secret) -> re.Pattern[str]:
        pattern = self.text_patterns.get(secret)
        if pattern is None:
            pattern = self.text_patterns[secret] = _text_pattern(secret)
        return pattern

    def bytes_pattern(self, secret) -> re.Pattern[bytes]:
        pattern = self.bytes_patterns.get(secret)
        if pattern is None:
            pattern = self.bytes_patterns[secret] = _bytes_pattern(secret)
        return pattern


def _spelled(secret):
    """the regex source of every spelling an echo of `secret` takes: each
    character as it is, or escaped the way json (\\u002B, \\/, \\n), a url
    (%2B, + for a space) or html (&#43;, &#x2B;, &amp;) writes it, the hex in
    either case; ascii letters and digits as they are, since no writer
    escapes them (a group for each made a 1,500-character jwt compile in
    0.28 s, 0.01 s without, measured 2026-11-28). a list of whole spellings
    missed the writers that escape some characters only (.net's json writes
    "+" as \\u002B, gson "=" as \\u003d, python's quote keeps "/"), and the
    raw views showed the value (review 2026-11-28). compiled for text and
    for bytes by _text_pattern and _bytes_pattern, kept by each call's
    _Filled."""
    parts = []
    for ch in secret:
        if ch.isascii() and ch.isalnum():
            parts.append(ch)
            continue
        code = ord(ch)
        units = ch.encode("utf-16-be", "surrogatepass").hex()
        octets = ch.encode("utf-8", "surrogatepass")
        # a numeric reference's ";" is optional to an html parser (&#43 is "+"),
        # and a url carried in another url's query is percent-encoded twice
        # (%252B): both passed the mask (review 2026-11-29)
        alts = {re.escape(ch), "".join(r"\\u(?i:%s)" % units[i:i + 4] for i in range(0, len(units), 4)),
                "".join("%%(?i:%02x)" % b for b in octets), "".join("%%25(?i:%02x)" % b for b in octets),
                "&#0*%d;?" % code, "&#(?i:x0*%x);?" % code}
        short = jsonlib.dumps(ch)[1:-1]
        if len(short) == 2:  # json's \" \\ \n and the like
            alts.add(re.escape(short))
        if ch == "/":
            alts.add(r"\\/")  # php's json_encode
        elif ch == " ":
            alts.add(r"\+")  # a form's space
        if ch in _NAMED:
            alts.add("&(?:%s);?" % "|".join(_NAMED[ch]))
        parts.append("(?:%s)" % "|".join(sorted(alts)))
    return "".join(parts)


def _text_pattern(secret) -> re.Pattern[str]:
    return re.compile(_spelled(secret))


def _bytes_pattern(secret) -> re.Pattern[bytes]:
    return re.compile(_spelled(secret).encode("utf-8", "surrogatepass"))


@functools.lru_cache(maxsize=1024)
def _anchor(secret):
    """the longest run of ascii letters and digits in `secret`: every
    spelling _spelled matches holds it as it is, so a text without it holds
    no echo of the secret ("" for a secret without a letter or digit)."""
    return max(re.findall(r"[A-Za-z0-9]+", secret), key=len, default="")


@functools.lru_cache(maxsize=4096)
def _border(text):
    """the longest border of any beginning of `text`: a part that both
    begins and ends it (knuth, morris and pratt's prefix function). long for
    text that repeats itself ("&&&…", "abab…"), a few characters for a
    token."""
    fail, k = [0] * len(text), 0
    for i in range(1, len(text)):
        while k and text[i] != text[k]:
            k = fail[k - 1]
        if text[i] == text[k]:
            k += 1
        fail[i] = k
    return max(fail, default=0)


def _withheld_for(rt, session, origin, capture_values):
    """the values a {withheld:NAME} of a call of `session` to `origin` may
    name: what inspect kept in this process, and `capture_values`
    ({(session, origin): {name: value}}, a capture's own values that
    http_request(from_capture=) rebuilt from disk), which win. passed per
    call, not kept: a capture read back must not replace what a later
    inspect of the site kept."""
    return {**_state(rt).withheld.get((session, origin), {}), **(capture_values or {}).get((session, origin), {})}


def _filled(held, session, origin, value, filled, where):
    """`value` (a string, or a list or object of them) with every
    {withheld:NAME} replaced by its value in `held` (_withheld_for's, for
    `session` and `origin`); `filled` maps each value sent to its
    placeholder, for the reply's mask. _Refused for a name `held` lacks."""
    if isinstance(value, dict):
        return {k: _filled(held, session, origin, v, filled, where) for k, v in value.items()}
    if isinstance(value, list):
        return [_filled(held, session, origin, v, filled, where) for v in value]
    if not isinstance(value, str) or "{withheld:" not in value:
        return value

    def sub(m):
        if m.group(1) not in held:
            raise _Refused(f"{where} names the withheld value {m.group(1)!r}, which inspect kept for no call of "
                           f"session {session!r} to {origin} in this process; inspect the page again, or send "
                           f"its call with from_capture='<capture>#<n>', which takes the capture's own values")
        _hold(filled, held[m.group(1)], m.group(0))
        return held[m.group(1)]
    return _WITHHELD_REF.sub(sub, value)


def _masked_text(text: str, filled) -> str:
    """`text` with every withheld value sent written as its placeholder
    again, in each spelling _spelled matches, the longest first. a secret is
    looked for only in a text that holds its _anchor, a scan at memchr's
    pace: 300 secrets over 5 mb took 3.3 s of regex before (measured
    2026-11-29). one that repeats itself past MASK_MAX_BORDER, or holds no
    letter or digit to look for first (every text took its regex, review
    2026-11-29), is replaced only as it is written."""
    for secret in sorted(filled, key=len, reverse=True):
        anchor = _anchor(secret)
        if anchor and anchor not in text:
            continue
        if _as_written(secret):
            text = text.replace(secret, filled[secret])
        else:
            text = filled.text_pattern(secret).sub(lambda m, p=filled[secret]: p, text)
    return text


def _masked_bytes(data: bytes, filled) -> bytes:
    """_masked_text of bytes, its spellings in utf-8."""
    for secret in sorted(filled, key=len, reverse=True):
        anchor = _anchor(secret).encode()
        if anchor and anchor not in data:
            continue
        placeholder = filled[secret].encode("utf-8")
        if _as_written(secret):
            data = data.replace(secret.encode("utf-8", "surrogatepass"), placeholder)
        else:
            data = filled.bytes_pattern(secret).sub(lambda m, p=placeholder: p, data)
    return data


def _masked_edges(data: bytes, filled, head):
    """`data`, a body cut short, with a beginning of a value it ends in (as
    written, MASK_MIN_CHARS or more) written as the value's placeholder, and
    with `head` (a part of a body, http 206) an end of one it begins with
    too: two ranges that split a login's echo between them showed it whole
    to a caller that joined them (review 2026-11-30)."""
    for secret in sorted(filled, key=len, reverse=True):
        value, placeholder = secret.encode("utf-8", "surrogatepass"), filled[secret].encode("utf-8")
        for k in range(min(len(value) - 1, len(data)), MASK_MIN_CHARS - 1, -1):
            if data[-k] == value[0] and data.endswith(value[:k]):
                data = data[:-k] + placeholder
                break
        for k in range(min(len(value) - 1, len(data)), MASK_MIN_CHARS - 1, -1) if head else ():
            if data[k - 1] == value[-1] and data.startswith(value[-k:]):
                data = placeholder + data[k:]
                break
    return data


def _login_headers(caller):
    """_Refused for a header a session that holds a login takes from no
    caller: Host sent its cookies, for the url's host, to another tenant
    behind the same front end, and two Range reads of an echo split it
    where the mask saw neither half whole (review 2026-11-30)."""
    named = sorted({k for k in caller if k.lower() in ("host", "range", "if-range")})
    if named:
        raise _Refused(f"a session that holds a login (storage_state) takes no {', '.join(named)} header from the "
                       f"caller")


def _login_method(rt, method):
    """_Refused for a method a session that holds a login may not send
    (LOGIN_METHODS): a page the model reads could talk it into a logged-in
    POST on the login's own sites (2026-11-30)."""
    allowed = [str(m).strip().upper() for m in rt.config.LOGIN_METHODS]
    if method not in allowed:
        listed = ", ".join(allowed[:-1]) + " and " + allowed[-1] if len(allowed) > 1 else "".join(allowed) or "nothing"
        raise _Refused(f"a session that holds a login (storage_state) sends {listed} alone (LOGIN_METHODS); "
                       f"{method} is not among them")


def _as_written(secret):
    """whether `secret` is masked only as it is written (_masked_text)."""
    return not _anchor(secret) or _border(secret) > MASK_MAX_BORDER


def _escapes(secret):
    """the characters of `secret` that _spelled spells escaped too: none for one masked as written."""
    return 0 if _as_written(secret) else sum(1 for ch in secret if not (ch.isascii() and ch.isalnum()))


def _compile_masks(filled, secrets):
    for secret in secrets:
        filled.text_pattern(secret)


async def _ready_mask(filled):
    """_Refused past MASK_MAX_SECRETS values or MASK_MAX_ESCAPES escaped
    characters to watch an answer for; else the text pattern of each,
    compiled in a reading thread of its own within RENDER_TIMEOUT_S, for
    the masks the event loop runs (the reply's url, headers, redirects):
    compiled there, 200 values of 64 punctuation characters held it 4.6 s
    (measured 2026-11-29)."""
    _check_secrets(filled)
    secrets = [secret for secret in filled if not _as_written(secret)]
    if not secrets:
        return
    try:
        await _offload(RENDER_TIMEOUT_S, _compile_masks, filled, secrets)
    except TimeoutError:
        raise _Refused(f"preparing the check of the answer for the {len(filled)} values it may echo took over "
                       f"{RENDER_TIMEOUT_S}s") from None
    except _Busy as e:
        raise _Refused(f"preparing the check of the answer for the values it may echo: {e} earlier answers are "
                       f"still being read, each past RENDER_TIMEOUT_S; retry in a few minutes") from None


def _masked(value, filled):
    """`value` (any part of a reply, or an answer's bytes) masked as
    _masked_text masks a text, every string inside it too."""
    if isinstance(value, str):
        return _masked_text(value, filled)
    if isinstance(value, bytes):
        return _masked_bytes(value, filled)
    if isinstance(value, list):
        return [_masked(v, filled) for v in value]
    if isinstance(value, dict):
        return {_masked(k, filled): _masked(v, filled) for k, v in value.items()}
    if isinstance(value, BaseModel):
        return value.model_copy(update={k: _masked(getattr(value, k), filled) for k in type(value).model_fields})
    return value


def _masked_reply(reply, filled):
    """a copy of `reply`, every field masked for `filled`."""
    return reply.model_copy(update={name: _masked(getattr(reply, name), filled) for name in type(reply).model_fields})


async def _mask_reply(reply, filled):
    """`reply` masked for `filled` in a reading thread of its own, within
    RENDER_TIMEOUT_S: on the event loop, 1,000 cookie references held it for
    254 s (review 2026-11-29). a reply not masked in that time is answered
    without anything the server said (fails closed)."""
    if not filled:
        return
    try:
        masked = await _offload(RENDER_TIMEOUT_S, _masked_reply, reply, filled)
    except (TimeoutError, _Busy):
        masked = HttpReply(method=reply.method, session=reply.session, profile=reply.profile,
                           error=f"not shown: checking the answer for the values it may echo (cookies its headers "
                                 f"name, withheld values, a login) took over {RENDER_TIMEOUT_S}s")
    for name in type(reply).model_fields:
        setattr(reply, name, getattr(masked, name))


def jar_name(session):
    """the net.Http session (and cookie file) name of a request session.
    not request:<name>: the name is the cookie file's, and on windows a colon
    in a file name is an alternate data stream; os.replace refused it with
    WinError 123 (measured 2026-11-24), so the cookies never reached the file
    and the next process started without them."""
    return "request" if session == "request" else f"request-{session}"


# -- arguments ---------------------------------------------------------------------

def _bounds(max_chars, offset, view, notes):
    try:
        want = DEFAULT_CHARS if max_chars is None else int(max_chars)
        offset = max(0, int(offset or 0))
    except (TypeError, ValueError, OverflowError):
        raise _Refused("max_chars and offset are whole numbers") from None
    chars = min(MAX_CHARS, max(MIN_CHARS, want))
    if chars != want:
        notes.append(f"max_chars {want} is outside {MIN_CHARS}..{MAX_CHARS}; {chars} used")
    view = str(view or "auto").strip().lower()
    if view not in VIEWS:
        raise _Refused(f"as_ {clip(view, 40)!r}: one of {', '.join(VIEWS)}")
    return chars, offset, view


def _method(method):
    m = str(method or "GET").strip().upper()
    if m not in METHODS:
        raise _Refused(f"method {clip(m, 20)!r}: one of {', '.join(METHODS)}")
    return m


def _session(session):
    s = str(session or "request").strip().lower()
    if not _SESSION.fullmatch(s):
        raise _Refused(f"session {clip(session, 60)!r}: 1 to 40 letters, digits, '_', '.' or '-' (it names the "
                       f"cookie jar)")
    return s


def _profile(profile):
    if profile is None or not str(profile).strip():
        return None
    p = str(profile).strip().lower()
    if not _PROFILE.fullmatch(p):
        raise _Refused(f"profile {clip(profile, 40)!r} is no browser name (chrome, safari, firefox, edge, "
                       f"chrome_android, safari_ios, tor, or a version such as chrome124)")
    return p


def _scalar(value):
    """a param or form value as text: true/false as json writes them, an
    object or list as compact json (graphql's `variables`), null as empty."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (dict, list)):
        try:
            return jsonlib.dumps(value, ensure_ascii=False, separators=(",", ":"))
        except (TypeError, ValueError, RecursionError):
            return str(value)  # a value json cannot write (a set inside): its python text
    return str(value)


def _pairs(values, what):
    """(name, value) pairs of a params or form object; a list repeats its name."""
    if not isinstance(values, dict):
        raise _Refused(f"{what} must be an object of name: value")
    out = []
    for name, value in values.items():
        for item in value if isinstance(value, list) else [value]:
            out.append((str(name), _scalar(item)))
    return out


def _split(url):
    """(urlsplit's parts, the port) of `url`; _Refused for one it cannot
    read ("http://[::1", a netloc that nfkc turns into "@" or "/"), which
    reached the reply as "internal ValueError ... a weltsuche bug" before
    (2026-11-24)."""
    try:
        parts = urlsplit(url)
        return parts, parts.port
    except ValueError as e:
        raise _Refused(f"the url {clip(url)!r} cannot be read: {e}") from None


def _host_of(url):
    try:
        return urlsplit(url).hostname or "?"
    except ValueError:
        return "?"


def _checked(url):
    """`url` as it goes out: http(s), a host, no fragment, the host in
    ascii (net.ascii_host, which net.Http applies to every hop: curl looks a
    RESOLVE pin up by the punycode form), so the reply names the url as it
    was sent. the ports browsers refuse, the vetting and the pin are
    net.Http._hop's, on every hop. _Refused otherwise."""
    parts, port = _split(url)
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https"):
        raise _Refused(f"refused: only http and https are requested, not {clip(scheme, 20) or 'a url without a scheme'}")
    host = parts.hostname
    if not host:
        raise _Refused("the url has no host")
    if any(c.isspace() for c in parts.netloc):
        raise _Refused(f"the url's host {clip(parts.netloc)!r} holds a space")
    try:
        url = net.ascii_host(urlunsplit((scheme, parts.netloc, parts.path or "/", parts.query, "")))
    except net.UnsafeUrl as e:
        raise _Refused(str(e)) from None
    return url


def _target(url, params):
    """the url to request: http(s) only, a public port, `params` added to
    its query (after the ones it has), the fragment dropped (no browser
    sends it). "example.com/x" is taken as https, as an address bar does."""
    url = str(url or "").strip()
    if not url:
        raise _Refused("no url")
    if len(url) > URL_MAX_CHARS:
        raise _Refused(f"the url is {len(url):,} characters long; at most {URL_MAX_CHARS:,} are sent")
    if any(ord(c) < 0x20 or ord(c) == 0x7F for c in url):
        raise _Refused("the url holds control characters (a line break, a tab)")
    head = url.split("/")[0]
    if "://" not in url and not url.lower().startswith(("http:", "https:")) and "." in head:
        url = "https://" + url
    parts, _ = _split(url)
    query = parts.query
    if params:
        extra = urlencode(_pairs(params, "params"))
        query = f"{query}&{extra}" if query and extra else (query or extra)
    return _checked(urlunsplit((parts.scheme, parts.netloc, parts.path, query, "")))


def _caller_headers(headers):
    """the caller's headers: names checked, values free of line breaks and
    within latin-1 (what curl_cffi encodes them as), the case of
    net.Http.headers' names taken, those curl writes itself dropped; null
    keeps a header from being sent. (headers, notes)."""
    if headers is None:
        return {}, []
    if not isinstance(headers, dict):
        raise _Refused("headers must be an object of name: value")
    if len(headers) > MAX_REQUEST_HEADERS:
        raise _Refused(f"{len(headers)} headers; at most {MAX_REQUEST_HEADERS} are sent")
    out, notes, seen = {}, [], {}
    for name, value in headers.items():
        name = str(name).strip()
        if len(name) > MAX_HEADER_NAME or not _TOKEN.fullmatch(name):
            raise _Refused(f"header name {clip(name, 60)!r} is not an http header name (letters, digits, - and a "
                           f"few marks, at most {MAX_HEADER_NAME})")
        low = name.lower()
        if low in _CURL_WRITES:
            notes.append(f"header {name} not sent: curl writes it from the body and the connection")
            continue
        if value is not None:
            value = value if isinstance(value, str) else _scalar(value)
            if any(c in value for c in "\r\n\0"):
                raise _Refused(f"header {name}: its value holds a line break or a NUL")
            if len(value) > REQUEST_HEADER_CHARS:
                raise _Refused(f"header {name}: {len(value):,} characters; at most {REQUEST_HEADER_CHARS:,}")
            try:
                value.encode("latin-1")
            except UnicodeEncodeError:
                raise _Refused(f"header {name}: characters outside latin-1; percent-encode them") from None
            value = value.strip()
        if low in seen:
            notes.append(f"header {name} given twice; the last value is sent")
            del out[seen[low]]
        key = _CANONICAL.get(low, name)
        seen[low] = key
        out[key] = value
    return out, notes


async def _vet_host(value):
    """a Host header may name no address on this machine or the local network.
    the connection goes where the url says either way (vetted), but a server
    that routes by Host (a reverse proxy) could pass the request on there."""
    m = _HOST_VALUE.fullmatch(value)
    if not m or (m.group(1) and int(m.group(1)) > 65535):
        raise _Refused(f"the Host header {clip(value, 80)!r} is no host name (host or host:port)")
    try:
        await net.vet_url(f"http://{value}/")
    except (net.UnsafeUrl, ValueError) as e:
        raise _Refused(f"refused: the Host header names a private or local address ({e})") from None
    except net.DNSError:
        # vet_url raises for a name that resolves nowhere since 2026-11-25; such
        # a name points at no private address, as before, when it returned none.
        # one only a local network knows (db.internal) is what a reverse proxy
        # routes to inside, and passed (review 2026-11-25)
        name = urlsplit(f"http://{value}/").hostname or ""
        if net.local_name(name):
            raise _Refused(f"refused: the Host header names {clip(name, 80)!r}, a name only a local network "
                           "knows") from None


def _payload(method, body, json_value, form):
    """(bytes to send or None, their content type or None)."""
    given = [n for n, v in (("body", body), ("json", json_value), ("form", form)) if v is not None]
    if len(given) > 1:
        raise _Refused(f"give one of body, json, form, not {' and '.join(given)}")
    if not given:
        return None, None
    if method == "HEAD":
        raise _Refused("a HEAD request carries no body")
    if body is not None:
        if not isinstance(body, str):
            raise _Refused("body is text; send json as `json`, a form as `form`")
        data, ctype = body.encode("utf-8"), "text/plain;charset=UTF-8"  # what fetch() sends with a string body
    elif json_value is not None:
        try:
            # allow_nan off: NaN and Infinity are no json, and went out as such
            text = jsonlib.dumps(json_value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        except (TypeError, ValueError, RecursionError) as e:
            # a python caller's set ended the call as an internal TypeError (2026-11-24)
            raise _Refused(f"json is no json value (objects, lists, strings, numbers, true, false, null): "
                           f"{clip(e)}") from None
        data, ctype = text.encode("utf-8"), "application/json"
    else:
        data, ctype = urlencode(_pairs(form, "form")).encode("ascii"), "application/x-www-form-urlencoded"
    if len(data) > MAX_UPLOAD_BYTES:
        raise _Refused(f"the body is {len(data):,} bytes; at most {MAX_UPLOAD_BYTES:,} are sent")
    return data, ctype


def _cookie_args(cookies):
    if cookies is None:
        return {}
    if not isinstance(cookies, dict):
        raise _Refused("cookies must be an object of name: value")
    if len(cookies) > MAX_COOKIES:
        raise _Refused(f"{len(cookies)} cookies; at most {MAX_COOKIES}")
    out = {}
    for name, value in cookies.items():
        name, value = str(name).strip(), _scalar(value)
        if len(name) > MAX_HEADER_NAME or not _TOKEN.fullmatch(name):
            raise _Refused(f"cookie name {clip(name, 60)!r} is not one a browser keeps")
        if any(c in value for c in ";\r\n\0") or len(value) > COOKIE_CHARS:
            raise _Refused(f"cookie {name}: a value holds no ';', line break or NUL, and at most {COOKIE_CHARS} "
                           f"characters")
        try:
            value.encode("latin-1")
        except UnicodeEncodeError:
            raise _Refused(f"cookie {name}: characters outside latin-1; percent-encode them") from None
        out[name] = value
    return out


# -- storage_state: the caller's own logins ------------------------------------------

@dataclass
class _Login:
    """what a storage_state file gives: `cookies` as net.Http.import_cookies
    takes them, the reasons the others were left out (a Counter), the
    origins whose localStorage is not imported, the fields not read."""
    cookies: list
    skipped: Counter
    origins: int
    unread: list


def _network_path(path):
    """whether `path` names a share or a device rather than a file on this
    machine's disks: \\\\server\\share and //server/share, \\\\?\\ and \\\\.\\
    (devices, pipes, volumes) and nt's own \\??\\, and on macos the paths
    autofs mounts a host for (_AUTOMOUNTS). told from the text alone, before
    anything is opened."""
    head = path[:4].replace("/", "\\")
    if head.startswith(("\\\\", "\\??\\")):
        return True
    unix = path.replace("\\", "/").lower()
    return any(unix.startswith(mount) or unix == mount.rstrip("/") for mount in _AUTOMOUNTS)


def _local_drive(drive):
    """_Refused for a windows drive that is a network share (a mapped drive)."""
    if sys.platform == "win32" and drive and ctypes.windll.kernel32.GetDriveTypeW(drive + "\\") == _DRIVE_REMOTE:
        raise _Refused(_NETWORK_PATH)


def _parts(path):
    drive, rest = os.path.splitdrive(path)
    return drive, [p for p in re.split(r"[\\/]+", rest) if p]


def _resolved(path):
    """(the file `path` names, with every link on the way replaced by its
    target, its os.lstat). the walk goes from the root one name at a time:
    os.lstat opens no link it meets, and a link's target (os.readlink) is
    judged before any path through it is opened, so a junction or symlink
    that points at a share is refused without a connection to it."""
    drive, todo = _parts(path)
    current, links = drive + os.sep, 0
    while todo:
        name = todo.pop(0)
        if name == ".":
            continue
        if name == "..":
            current = os.path.dirname(current)
            continue
        candidate = os.path.join(current, name)
        if _network_path(candidate):
            # /./net/host, /Users/../net/host, a link to ../../net/host: judged
            # as the walk builds them, before autofs mounts one (review 2026-11-29)
            raise _Refused(_NETWORK_PATH)
        st = _lstat(candidate)
        if not (stat.S_ISLNK(st.st_mode) or os.path.isjunction(candidate)):
            current = candidate
            continue
        links += 1
        if links > STATE_MAX_LINKS:
            raise _Refused(f"storage_state: more than {STATE_MAX_LINKS} links on the way to the file")
        try:
            target = os.readlink(candidate)
        except OSError as e:
            raise _Refused(f"storage_state: a link on the way cannot be read ({e.strerror or type(e).__name__})") from None
        if _LONG_LOCAL.match(target):
            target = target[4:]
        if _network_path(target):
            raise _Refused(_NETWORK_PATH + " (a link on the way points there)")
        drive, names = _parts(os.path.join(current, target))
        _local_drive(drive)
        current, todo = drive + os.sep, names + todo
    return current, _lstat(current)


def _lstat(path):
    try:
        return os.lstat(path)
    except FileNotFoundError:
        raise _Refused("storage_state: there is no file at that path") from None
    except OSError as e:
        raise _Refused(f"storage_state: the path cannot be followed ({e.strerror or type(e).__name__})") from None


def _allowed_login(path, home, listed):
    """whether the absolute, normalized `path` lies inside the folder `home`
    (the data folder's logins/) or is one of the files `listed` (LOGIN_FILES)."""
    key = os.path.normcase(path)
    folder = os.path.normcase(os.path.normpath(home))
    try:
        if key != folder and os.path.commonpath([key, folder]) == folder:
            return True
    except ValueError:
        pass  # on another drive than the folder: not inside it
    return _listed_login(path, listed)


def _listed_login(path, listed):
    """whether the absolute, normalized `path` is one of the files `listed` (LOGIN_FILES)."""
    key = os.path.normcase(path)
    return any(key == os.path.normcase(os.path.normpath(os.path.expanduser(str(f)))) for f in listed)


def _login_path(text, home, listed):
    """the storage_state file as a path on this machine's own disks, with
    its os.lstat; _Refused for anything else, judged before it is opened.
    a relative path is taken inside `home`, and a path neither inside it nor
    one of `listed` (_allowed_login) is refused alike whatever lies there."""
    raw = str(text).strip()
    if len(raw) > STATE_PATH_CHARS:
        raise _Refused(f"storage_state: the path is {len(raw):,} characters; at most {STATE_PATH_CHARS:,}")
    if not raw or any(ord(c) < 0x20 or ord(c) == 0x7F for c in raw):
        raise _Refused("storage_state: give the path of a file, without line breaks or other control characters")
    path = os.path.expanduser(raw)
    if _network_path(path):
        raise _Refused(_NETWORK_PATH)
    path = os.path.normpath(os.path.join(home, path))
    # any file the model named was read, and a missing one told apart from an unreadable one (review 2026-12-01)
    if not _allowed_login(path, home, listed):
        raise _Refused("storage_state: only a file in the data folder's logins folder, or one LOGIN_FILES in "
                       "config.py lists, is read; this path is neither")
    if sys.platform == "win32" and ntpath.isreserved(path):
        raise _Refused("refused: storage_state names a device or a file stream (CON, NUL, COM1, name:stream), "
                       "no file")
    _local_drive(os.path.splitdrive(path)[0])
    resolved, st = _resolved(path)
    # a link inside logins/ led the read to any file: where the walk ends is judged too, the folder's own
    # links resolved alike; a file LOGIN_FILES lists stays allowed as listed (security review 2026-12-01)
    if not _listed_login(path, listed) and not any(
            _allowed_login(resolved, folder, listed) for folder in (home, _resolved(home)[0])):
        raise _Refused("storage_state: the path leads by a link out of the data folder's logins folder, to no "
                       "file LOGIN_FILES in config.py lists; it is not read")
    return resolved, st


def _read_login_file(path, st):
    """the bytes of the regular file `path` (its os.lstat `st`), read from
    one open of it: at most STATE_MAX_BYTES. a pipe, a device or a folder is
    refused before it is opened (a fifo's open waits for a writer) and,
    should one have taken the file's place since, once it is open."""
    if not stat.S_ISREG(st.st_mode):
        raise _Refused("storage_state names no regular file (a folder, a pipe or a device)")
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags)
    except OSError as e:
        raise _Refused(f"storage_state: the file cannot be opened ({e.strerror or type(e).__name__})") from None
    try:
        opened = os.fstat(fd)
        if not stat.S_ISREG(opened.st_mode):
            raise _Refused("storage_state names no regular file (a folder, a pipe or a device)")
        # a component swapped for a link or junction between the walk and the open
        # led the open elsewhere, unseen (2026-11-30)
        if sys.platform == "win32" and os.path.normcase(_opened_path(fd)) != os.path.normcase(path):
            raise _Refused("storage_state: the file opened is not the one the path led to when it was checked (a "
                           "link or junction on the way changed meanwhile)")
        if opened.st_size > STATE_MAX_BYTES:
            raise _Refused(f"storage_state: the file is {opened.st_size:,} bytes; at most {STATE_MAX_BYTES:,} are read")
        chunks, size = [], 0
        while size <= STATE_MAX_BYTES:
            # os.read takes a buffer of the size asked for at once: 5 mb for a
            # file of a few kb failed with MemoryError on a machine short of
            # memory (seen 2026-11-29)
            chunk = os.read(fd, min(1 << 16, STATE_MAX_BYTES + 1 - size))
            if not chunk:
                break
            chunks.append(chunk)
            size += len(chunk)
    finally:
        os.close(fd)
    if size > STATE_MAX_BYTES:
        raise _Refused(f"storage_state: the file grew past {STATE_MAX_BYTES:,} bytes while it was read")
    return b"".join(chunks)


def _opened_path(fd):
    """the path windows opened `fd` at, every link on the way followed
    (GetFinalPathNameByHandleW); _Refused for a network path."""
    get = ctypes.WinDLL("kernel32", use_last_error=True).GetFinalPathNameByHandleW
    get.argtypes = [wintypes.HANDLE, wintypes.LPWSTR, wintypes.DWORD, wintypes.DWORD]
    get.restype = wintypes.DWORD
    buf = ctypes.create_unicode_buffer(32_768)
    n = get(msvcrt.get_osfhandle(fd), buf, len(buf), 0)  # FILE_NAME_NORMALIZED, VOLUME_NAME_DOS
    if not n or n >= len(buf):
        raise _Refused(f"storage_state: where the opened file lies cannot be read (windows error "
                       f"{ctypes.get_last_error()})")
    final = buf.value
    if final.upper().startswith("\\\\?\\UNC\\"):
        raise _Refused(_NETWORK_PATH + " (the file opened lies there)")
    return final.removeprefix("\\\\?\\")


def _no_constant(name):
    raise ValueError(f"{name} is no json number")


def _unique_keys(pairs):
    keys = [k for k, _ in pairs]
    if len(set(keys)) != len(keys):
        raise ValueError("an object names one key twice")
    return dict(pairs)


def _strict_json(raw):
    """the json value of the file's bytes, read strictly: utf-8, no NaN or
    Infinity, no key twice in an object. the errors name where the file
    went wrong, never what it holds."""
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as e:
        raise _Refused(f"storage_state: the file is no utf-8 text (byte {e.start:,})") from None
    try:
        return jsonshape.read(text, parse_constant=_no_constant, object_pairs_hook=_unique_keys)
    except jsonlib.JSONDecodeError as e:
        raise _Refused(f"storage_state: the file is no json ({e.msg}: line {e.lineno}, column {e.colno})") from None
    except jsonshape.TooDeep:
        raise _Refused("storage_state: the file nests deeper than python's json reader goes") from None
    except ValueError as e:  # _no_constant's, _unique_keys', or a number of more than 4,300 digits
        raise _Refused(f"storage_state: the file is no strict json ({clip(e, 160)})") from None


def _kind_ok(value, kind):
    if kind is bool:
        return isinstance(value, bool)
    if kind is float:
        try:
            return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
        except OverflowError:
            return False  # an integer too large for a float (1e400 written out): ended the call as an internal error
    return isinstance(value, kind)


def _sendable(text):
    """whether a cookie's name, value or path can stand in a Cookie header
    and curl's cookie line: no control character (a tab would split the
    line), no ';', and utf-8 can write it (a lone surrogate cannot)."""
    if any(ord(c) < 0x20 or ord(c) == 0x7F or c == ";" for c in text):
        return False
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _left_out(c, now):
    """why a browser would not send the checked cookie `c`, or ""."""
    name, value, domain, path = c["name"], c["value"], c["domain"].strip().lower(), c["path"]
    if c.get("partitionKey"):
        return "partitioned (a browser sends them only under another site's page)"
    if 0 < c["expires"] <= now:
        return "expired"
    if not name or "=" in name or len(name) + len(value) > COOKIE_CHARS or not (_sendable(name) and _sendable(value)):
        return "with a name or value no Cookie header carries"
    if not path.startswith("/") or len(path) > COOKIE_PATH_CHARS or not _sendable(path):
        return "with a path no browser keeps"
    if len(domain) > DOMAIN_CHARS or not _COOKIE_DOMAIN.fullmatch(domain):
        return "with a domain no browser keeps"
    if domain.startswith(".") and not net.cookie_domain_ok("x" + domain, domain[1:]):
        # a cookie for every site under com, co.uk or github.io: no browser keeps one
        return "for a public suffix"
    if len(value) >= MASK_MIN_CHARS and _border(value) > MASK_MAX_BORDER:
        # its echo could be masked only as it is written (_masked): left out, it cannot leak
        return "with a value too repetitive to watch answers for"
    return ""


def _checked_entry(c, where, fields):
    """_Refused unless `c` is an object holding each of `fields` (name: kind)
    with its kind; names the field, never its value."""
    if not isinstance(c, dict):
        raise _Refused(f"storage_state: {where} is no object")
    for key, kind in fields.items():
        if key not in c:
            raise _Refused(f"storage_state: {where} has no {key}")
        if not _kind_ok(c[key], kind):
            raise _Refused(f"storage_state: {where}.{key} is not {_KIND_NAMES[kind]}")


def _login(doc):
    """a parsed storage state as a _Login; _Refused for json of another shape."""
    if not isinstance(doc, dict) or "cookies" not in doc:
        raise _Refused("storage_state: the file is no playwright storage state (an object with cookies and origins)")
    cookies, origins = doc["cookies"], doc.get("origins", [])
    if not isinstance(cookies, list) or not isinstance(origins, list):
        raise _Refused("storage_state: cookies and origins are lists")
    if len(cookies) > STATE_MAX_COOKIES:
        raise _Refused(f"storage_state: {len(cookies):,} cookies; at most {STATE_MAX_COOKIES:,} (a browser keeps no more)")
    if len(origins) > STATE_MAX_ORIGINS:
        raise _Refused(f"storage_state: {len(origins):,} origins; at most {STATE_MAX_ORIGINS:,}")
    unread = {k for k in doc if k not in ("cookies", "origins")}
    for i, o in enumerate(origins):
        _checked_entry(o, f"origins[{i}]", {"origin": str})
        entries = o.get("localStorage", [])
        if not isinstance(entries, list):
            raise _Refused(f"storage_state: origins[{i}].localStorage is no list")
        for j, entry in enumerate(entries):
            _checked_entry(entry, f"origins[{i}].localStorage[{j}]", {"name": str, "value": str})
        unread |= {k for k in o if k not in ("origin", "localStorage")}
    out, skipped, now = [], Counter(), time.time()
    for i, c in enumerate(cookies):
        _checked_entry(c, f"cookies[{i}]", _STATE_FIELDS)
        if c["sameSite"] not in _SAME_SITE:
            raise _Refused(f"storage_state: cookies[{i}].sameSite is none of {', '.join(_SAME_SITE)}")
        unread |= {k for k in c if k not in _STATE_FIELDS and k != "partitionKey"}
        why = _left_out(c, now)
        if why:
            skipped[why] += 1
            continue
        expires = c["expires"]
        out.append({"name": c["name"], "value": c["value"], "domain": c["domain"].strip().lower(), "path": c["path"],
                    "expires": -1 if expires <= 0 else min(expires, now + COOKIE_MAX_AGE_S), "secure": c["secure"]})
    return _Login(out, skipped, len(origins), sorted(unread))


def _load_login(text, home, listed):
    """the storage_state file `text` names, read and checked (_login_path,
    _read_login_file, _strict_json, _login): runs in a worker thread. `home`
    is the data folder's logins folder, made here if it is missing, and
    `listed` LOGIN_FILES."""
    os.makedirs(home, mode=0o700, exist_ok=True)
    return _login(_strict_json(_read_login_file(*_login_path(text, home, listed))))


def _profile_jars(rt, base, profile):
    """the jar names of the session `base` under every browser profile, and
    under `profile` when one is forced (chrome124): those its requests use."""
    return {rt.http.session_name(base, p) for p in [*rt.http.profiles(), *([profile] if profile else [])]}


def _login_room(rt, base):
    """_Refused when MAX_LOGIN_SESSIONS other sessions hold a login: each
    keeps a copy of its file's cookies in every profile's jar for the life
    of the process."""
    holding = {name.split("@", 1)[0] for name in _state(rt).logins}
    if base not in holding and len(holding) >= MAX_LOGIN_SESSIONS:
        raise _Refused(f"{len(holding)} sessions hold a login in this process already (MAX_LOGIN_SESSIONS); "
                       f"fresh_session=true on one of them ends its login")


async def _import_login(rt, base, profile, login):
    """the storage_state's cookies into every jar of the session, as a login
    (net.Http.logins: in memory alone, sent to the login's sites alone),
    each jar remembering the site and name of every cookie of the login:
    _hold_login masks those, renewed under another domain or path too."""
    names = _profile_jars(rt, base, profile)
    keys = {(net._site_of(c["domain"].lstrip(".")), c["name"]) for c in login.cookies}
    for name in sorted(names):
        await rt.http.import_cookies(name, login.cookies, login=True)
        _state(rt).logins.setdefault(name, set()).update(keys)
    _state(rt).jars.setdefault(base, set()).update(names)


def _count(n, word):
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def _login_notes(session, login, sites):
    """the notes of a login put into `session`, which now sends to `sites` (net.Http.logins) alone."""
    domains = _unique(c["domain"] for c in login.cookies)
    notes = [f"storage_state: {_count(len(login.cookies), 'cookie')} for {_count(len(domains), 'domain')} "
             f"({_names(domains, 12) or 'none'}) put into the jars of session {session!r} for this process alone: "
             f"they, and every cookie their sites set in this session, stay in memory and are never written to disk; "
             f"curl sends each only to its own domain and path, as a browser does, and a reply shows {{cookie:NAME}} "
             f"where an answer echoes a value. the session sends to {_names(sorted(sites), 12) or 'no site'} alone "
             f"from now on (another host is refused before anything is sent), pays no toll and warms up nowhere"]
    if login.skipped:
        notes.append("storage_state: not imported: " + "; ".join(f"{n} {why}" for why, n in login.skipped.items()))
    if login.origins:
        notes.append(f"storage_state: the localStorage of {_count(login.origins, 'origin')} is not imported: "
                     f"http_request runs no page script that would read it")
    if login.unread:
        notes.append(f"storage_state: fields not read: {_names(login.unread)}")
    return notes


def _login_of(rt, sname):
    """the login the jar `sname` holds, as (the site and name of each of its
    cookies, the jar, the secrets its answers handed out), or None. taken as
    a request goes out: fresh_session replaces the session
    (net.Http.drop_session) and forgets the login, and the values the
    request's answer renews land in the jar it went out with, which the
    reply is masked for."""
    keys = _state(rt).logins.get(sname)
    if not keys:
        return None
    return keys, rt.http.session(sname).cookies.jar, _state(rt).secrets.setdefault(sname, {})


def _login_refs(caller, login):
    """_Refused for a {cookie:NAME} of one of the login's own cookies (_login_of's
    `login`): its value went into a header the caller chose, a Referer or
    another one a site or a proxy logs (review 2026-12-01)."""
    own = {name for _, name in login[0]}
    for name, value in caller.items():
        refs = _COOKIE_REF.findall(value) if isinstance(value, str) else []
        taken = next((ref for ref in refs if ref in own), None)
        if taken is not None:
            raise _Refused(f"header {name} names the cookie {clip(taken, NAME_CHARS)!r}, one of the session's login "
                           f"(storage_state): a login's cookies go out in the Cookie header alone")


@contextlib.contextmanager
def _sending(rt, base):
    """counts a call of the session `base` out while it lasts: a login is not
    imported into a session with one out (_run)."""
    _state(rt).sending[base] += 1
    try:
        yield
    finally:
        _state(rt).sending[base] -= 1
        if not _state(rt).sending[base]:
            del _state(rt).sending[base]


def _hold_login(login, sites, filled):
    """into `filled`, which masks the reply, the values the jar of `login`
    (_login_of's) holds of its cookies for `sites` (registrable domains,
    the call's): those of a site and a name a storage_state put into the
    jar, whatever domain or path a renewal gave them. a login never passed
    through the model, and an answer that echoes it (an api's request log, a
    page that prints its session) shows {cookie:NAME} instead. a site's
    other cookies are none of them: one a site set, of "&" * 999 + "x", held
    the event loop for seconds (review 2026-11-29). held before a request
    goes out and again once its answers came (_run, _reread): a site renews
    its session cookie in the answer that echoes it, a token refresh or an
    sso redirect, and keyed by its domain and path a renewal under Domain=
    went unmasked (review 2026-11-29). the secrets the login's answers
    handed out (_keep_secrets) are held whatever the site."""
    if login is None:
        return
    keys, jar, handed = login
    for value, placeholder in list(handed.items()):
        _hold(filled, value, placeholder)
    of = {}
    for c in jar:
        if len(c.value or "") < MASK_MIN_CHARS:
            continue
        domain = (c.domain or "").lstrip(".").lower()
        if domain not in of:
            of[domain] = net._site_of(domain)
        if of[domain] in sites and (of[domain], c.name) in keys:
            _hold(filled, c.value or "", "{cookie:%s}" % c.name)


def _secret_name(name):
    """whether the field, parameter or header `name` (any case, camelCase,
    snake_case or kebab-case) names a secret: access_token, idToken, jwt,
    code, X-CSRF-Token, PHPSESSID, client_secret, apiKey and the like."""
    words = re.sub(r"[^a-z0-9]+", "_", re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", str(name)).lower()).strip("_")
    return _SECRET_KEY.search(words) is not None


def _handed_out(body, content_type, urls, headers):
    """{value: "{withheld:NAME}"} of what an answer of a login session hands
    out under a secret's name (_secret_name), MASK_MIN_CHARS or more: the
    query and fragment parameters of `urls` (the hops, the redirects' and the
    Location header's targets), the response `headers`, and in the body a
    json value's fields at any depth, an html page's form fields and meta
    tags, or a urlencoded text. a pure function for a reading thread
    (_keep_secrets)."""
    found = {}

    def take(name, value):
        if isinstance(value, str) and len(value) >= MASK_MIN_CHARS and _secret_name(name):
            found[value] = "{withheld:%s}" % (re.sub(r"[^A-Za-z0-9_.-]", "_", str(name))[:80] or "secret")

    for url in urls:
        try:
            parts = urlsplit(url)
        except ValueError:
            continue  # a url urlsplit cannot read carries no parameter it could name
        for piece in (parts.query, parts.fragment):
            for name, value in parse_qsl(piece):
                take(name, value)
    for name, value in headers:
        take(name, value)
    kind, raw, value, _ = _classify(body, content_type, _Filled())
    if kind == "json":
        todo = [value]
        while todo:
            item = todo.pop()
            pairs = item.items() if isinstance(item, dict) else enumerate(item) if isinstance(item, list) else ()
            for name, v in pairs:
                if isinstance(v, (dict, list)):
                    todo.append(v)
                elif isinstance(name, str):
                    take(name, v)
    elif kind == "html":
        tree = HTMLParser(raw)
        for el in tree.css("input[name], textarea[name]"):
            take(el.attributes.get("name") or "", el.attributes.get("value") if el.tag == "input" else el.text())
        for m in tree.css("meta[content]"):
            a = m.attributes
            take(a.get("name") or a.get("property") or a.get("http-equiv") or "", a.get("content"))
    elif kind == "text" and len(raw) <= FORMS_CHARS * 8 and "=" in raw and not any(ch.isspace() for ch in raw.strip()):
        for name, v in parse_qsl(raw.strip()):  # an oauth token endpoint's urlencoded answer
            take(name, v)
    return found


async def _keep_secrets(login, ex, filled):
    """the secrets an answer of the login session `login` (_login_of's) hands
    out (_handed_out) into `filled`, which masks the reply, and into the
    session's own list, which masks every later reply of it (_hold_login):
    the newest LOGIN_MAX_SECRETS. a bearer token in an api's json, an oauth
    code in a redirect and a csrf token in a form went to the model as they
    were (review 2026-12-01). _Refused when the answer cannot be read for
    them within RENDER_TIMEOUT_S."""
    resp = ex.resp
    urls = [ex.url, *(url for hop in ex.hops for url in hop[1:])]
    headers, ctype = [], ""
    if resp is not None:
        headers = [(k, v or "") for k, v in resp.headers.multi_items() if k.lower() != "set-cookie"]
        urls.append(resp.headers.get("location") or "")
        ctype = resp.headers.get("content-type") or ""
    try:
        found = await _offload(RENDER_TIMEOUT_S, _handed_out, ex.body, ctype, urls, headers)
    except TimeoutError:
        raise _Refused(f"reading the answer for the secrets it hands out took over {RENDER_TIMEOUT_S}s") from None
    except _Busy as e:
        raise _Refused(f"reading the answer for the secrets it hands out: {e} earlier answers are still being read, "
                       f"each past RENDER_TIMEOUT_S; retry in a few minutes") from None
    handed = login[2]
    for value, placeholder in found.items():
        if filled.get(value, placeholder) != placeholder:
            continue  # a cookie of the login or a withheld value: masked under its own name already
        handed.pop(value, None)
        handed[value] = placeholder
        _hold(filled, value, placeholder)
    for value in list(handed)[:max(0, len(handed) - LOGIN_MAX_SECRETS)]:
        del handed[value]


def _check_secrets(filled):
    """_Refused past MASK_MAX_SECRETS values to watch an answer for (the
    cookie references of the call's headers, the withheld values it sends
    and its login's cookies), or past MASK_MAX_ESCAPES characters of theirs
    to spell escaped. 1,000 cookie references made one call take 295 s, 254
    of them on the event loop (review 2026-11-29)."""
    if len(filled) > MASK_MAX_SECRETS:
        raise _Refused(f"{len(filled)} values to watch the answer for (the cookies its headers name, withheld "
                       f"values, the session's login), more than the {MASK_MAX_SECRETS} an answer is checked for "
                       f"(MASK_MAX_SECRETS); fresh_session=true ends a login")
    escapes = sum(_escapes(secret) for secret in filled)
    if escapes > MASK_MAX_ESCAPES:
        raise _Refused(f"the values to watch the answer for (the cookies its headers name, withheld values, the "
                       f"session's login) hold {escapes:,} characters a writer may escape, more than the "
                       f"{MASK_MAX_ESCAPES:,} an answer is checked for (MASK_MAX_ESCAPES); fresh_session=true ends "
                       f"a login")


def _sites_of(ex):
    """the registrable domains an exchange's requests went to: its last url and every redirect's."""
    return {net._site_of(_host_of(u)) for u in [ex.url, *(h[1] for h in ex.hops), *(h[2] for h in ex.hops)]}


@dataclass
class _Find:
    """a `find` and, once searched, where it matched."""
    text: str                 # as the caller wrote it, for the notes
    regex: str                # what the child compiles: the text, escaped when it is no regex
    spans: list | None = None  # (start, end) of each match; None while unsearched or when the search failed
    more: bool = False        # FIND_MAX_MATCHES reached: there are more
    why: str = ""             # why there are no spans


def _finder(find):
    """(a _Find or None, a note). a pattern that is no regex is searched as
    plain text, and the note says so."""
    if find is None or not str(find):
        return None, ""
    text = str(find)
    if len(text) > FIND_MAX_PATTERN:
        # cut silently to 300 characters before (2026-11-24): another pattern
        # than the one asked for, or none at all
        raise _Refused(f"find is {len(text):,} characters; at most {FIND_MAX_PATTERN:,}")
    try:
        re.compile(text, re.I)
        return _Find(text, text), ""
    except (re.error, OverflowError, ValueError, RecursionError) as e:
        return _Find(text, re.escape(text)), f"find {clip(text)!r} is no regex ({e}); searched as plain text"


# -- headers a browser sends -------------------------------------------------------

def _origin_of(url):
    """scheme://host[:port] of `url`, as an Origin header writes it; "null"
    (a browser's opaque origin) for one without a scheme or a host, or one
    urlsplit cannot read: a caller's Referer "http://x:abc/" ended the call
    as an internal ValueError before (2026-11-24)."""
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return "null"
    host = parts.hostname or ""
    if not parts.scheme or not host:
        return "null"
    if ":" in host:
        host = f"[{host}]"
    default = {"http": 80, "https": 443}.get(parts.scheme)
    return f"{parts.scheme}://{host}" + (f":{port}" if port and port != default else "")


def _registrable(host):
    """the last two labels of a host, three under a country code's second
    level (co.uk, com.au, co.jp): near enough to the public suffix list for a
    Sec-Fetch-Site header."""
    labels = (host or "").lower().rstrip(".").split(".")
    if len(labels) >= 3 and len(labels[-1]) == 2 and labels[-2] in ("co", "com", "net", "org", "gov", "ac", "edu",
                                                                     "ne", "or", "go"):
        return ".".join(labels[-3:])
    return ".".join(labels[-2:])


def _fetch_site(referer, url):
    a = _origin_of(referer)
    if a != "null" and a == _origin_of(url):
        return "same-origin"
    try:
        ra, rb = urlsplit(referer), urlsplit(url)
    except ValueError:
        return "cross-site"
    if ra.scheme == rb.scheme and ra.hostname and _registrable(ra.hostname) == _registrable(rb.hostname):
        return "same-site"
    return "cross-site"


def _mode(method, caller, body_kind):
    """"page" for what a browser sends as a page load (a GET, a form post),
    "script" for what only a page's script sends: another method, a json or
    text body, a custom x- header (X-IG-App-ID, X-CSRFToken), an Accept
    that does not ask for html."""
    if method not in ("GET", "HEAD", "POST") or body_kind in ("body", "json"):
        return "script"
    names = {k.lower() for k in caller}
    accept = next((v for k, v in caller.items() if k.lower() == "accept" and v), "")
    if any(n.startswith("x-") for n in names) or (accept and "html" not in accept.lower()):
        return "script"
    return "page"


def _hop_headers(mode, method, url, caller, ctype):
    """the extra headers of one request, on top of net.Http.headers: the
    ones a browser sends for this kind of request, then the caller's (which
    win; None drops one)."""
    out = {}
    if mode == "script":
        # neither fetch() nor XMLHttpRequest sends these; net.Http.headers puts
        # them on every request, a client a site can tell from a browser
        out["Upgrade-Insecure-Requests"] = None
        out["Sec-Fetch-User"] = None
    if mode == "script" or method == "POST":
        # a script runs on, and a form is posted from, a page of the site:
        # its front page stands in for it unless the caller names the page
        out["Referer"] = _origin_of(url) + "/"
    referer = caller["Referer"] if "Referer" in caller else out.get("Referer")
    site = _fetch_site(referer, url) if referer else "none"
    out["Sec-Fetch-Site"] = site
    if method not in ("GET", "HEAD") or (mode == "script" and site != "same-origin"):
        # a browser names the page's origin on every post and every
        # cross-origin script request
        out["Origin"] = _origin_of(referer) if referer else _origin_of(url)
    if ctype:
        out["Content-Type"] = ctype
    out.update(caller)
    return out


# the caller's headers that go on to another origin: what a browser sends to
# any host. a header named like no credential (X-Api-Key, Private-Token,
# X-Auth-Token) went on to every host a redirect named (review 2026-11-25)
CARRIED_ACROSS = frozenset(("accept", "accept-language", "content-type", "referer", "user-agent"))


def _carry(caller, from_url, to_url, drops):
    """(the caller's headers a request to `to_url` carries on from one to
    `from_url`, the names left behind): credentials and the headers filled
    from the first host's cookies (`drops`, lower-case) stay with its
    origin, as in a browser. a toll's page that led to another host (a meta
    refresh, a script redirect) went there with all of them, Authorization
    and the jar's csrf token included (found 2026-11-24). of the rest, only
    CARRIED_ACROSS goes on, and a None that keeps a default from being sent."""
    if _origin_of(to_url) == _origin_of(from_url) != "null":
        return caller, []
    kept = {k: v for k, v in caller.items()
            if v is None or (k.lower() in CARRIED_ACROSS and k.lower() not in drops)}
    return kept, [k for k in caller if k not in kept]


# -- one exchange --------------------------------------------------------------------

@dataclass
class _Exchange:
    url: str
    method: str
    resp: Any = None
    body: bytes = b""
    cut: str = ""            # why the body is incomplete
    error: str = ""          # why there is no usable answer
    kind: str = ""           # the failure's kind: dns, timeout, tls, refused ...
    toll: str = ""           # a toll that stood in the way and was not got past
    # the last request that went out: its headers, body and content type
    # (a redirect may have turned a POST into a GET without its body)
    caller: dict = field(default_factory=dict)
    data: Any = None
    ctype: Any = None
    # (status, from, to) of each redirect followed, the urls whole: cut only
    # once the reply is masked (_hop_line), a cut one showed part of a login's value
    hops: list = field(default_factory=list)
    cookies: list = field(default_factory=list)
    notes: list = field(default_factory=list)
    # the cookie jar the call went out with (_run): a login's stays its, also
    # once fresh_session replaced the session meanwhile
    jar: Any = None


def _hop_line(hop, filled):
    """a redirect of `reply.redirects`: its urls masked, then cut (review 2026-11-29)."""
    status, a, b = hop
    return f"{status} {clip(_masked_text(a, filled), HOP_URL_CHARS)} -> {clip(_masked_text(b, filled), HOP_URL_CHARS)}"


def _set_cookie_names(resp):
    out = []
    for raw in resp.headers.get_list("set-cookie"):
        # a cookie is named only by what stands before "=" in its first
        # part: "TOKEN; Path=/" came back named "TOKEN; Path", its value
        # (2026-10-30 copy's review)
        first = (raw or "").split(";", 1)[0]
        name = first.split("=", 1)[0].strip() if "=" in first else ""
        if not name:
            if first.strip():
                out.append("(a cookie without a name)")
            continue
        low = raw.lower()
        gone = "max-age=0" in low or "expires=thu, 01 jan 1970" in low or "expires=thu, 01-jan-1970" in low
        name = clip(name, NAME_CHARS)
        out.append(f"{name} (deleted)" if gone else name)
    return out


def _network_error(e, profile):
    """(the error text of a failed request, its kind)."""
    if isinstance(e, ImpersonateError):
        return (f"profile {profile!r} is no browser curl_cffi impersonates: chrome, safari, firefox, edge, "
                f"chrome_android, safari_ios, tor, or a version such as chrome124, safari184, firefox147"), "profile"
    kind = _KINDS.get(getattr(e, "code", 0), "network")
    retry = "; worth a retry later" if kind in _TRANSIENT else ""
    return f"{kind}: {net.describe(e)}{retry}", kind


def _partial(e, max_bytes, timeout_s, method):
    """(response, why its body is cut, error) when curl stopped a transfer
    whose answer had begun: past the size cap, or out of time. (None, "", "")
    for any other failure."""
    resp = getattr(e, "response", None)
    code = getattr(e, "code", 0)
    if resp is None or not getattr(resp, "status_code", 0):
        return None, "", ""
    if code == CurlECode.FILESIZE_EXCEEDED:
        if method == "HEAD":
            # a HEAD has no body, but curl held its content-length against the
            # cap all the same and refused the headers that were the point:
            # "too large" for a 100 mb file's size (measured 2026-11-24)
            return resp, "", ""
        if resp.content:
            return resp, f"cut at {max_bytes:,} bytes, the most a request reads (MAX_BYTES): the body is longer", ""
        length = resp.headers.get("content-length") or "more than that"
        return resp, "", (f"too large: the body is {clip(length, 30)} bytes (content-length), over the "
                          f"{max_bytes:,} a request reads; a Range header (bytes=0-999999) asks for a part of it")
    if code == CurlECode.OPERATION_TIMEDOUT and resp.content:
        return resp, f"cut after {timeout_s}s of downloading (TIMEOUT_S): the body is longer", ""
    return None, "", ""


async def _exchange(rt, base, profile, method, url, caller, data, ctype, mode, follow, spaced, max_bytes,
                    bound=frozenset(), via="", withheld=False, jar=None):
    """one request and the redirects after it, each hop checked (_checked);
    net.Http vets and pins it before it is sent and checks it again once
    connected. a
    redirect turns a POST into a GET as browsers do (301/302/303), and drops
    what was meant for the first host when it leads to another: credentials,
    and the headers in `bound` (lower-case names), filled from that host's
    cookies. `via` says what led to `url` in a refusal of it (a toll's page).
    `withheld`: the url or body carries values inspect withheld, which stay
    out of weltsuche.log and off any other origin. a session that holds a
    login sends to its sites alone: a hop to another one is refused before it
    goes out (net.Http._hop), and the answer is the redirect before it.
    `jar` is the login's cookie jar the call was vetted with (_login_of), or
    None for a call vetted as a plain one: every hop goes out under it
    (net.LOGIN_JAR), so a fresh_session meanwhile ends the exchange at its
    next hop, and so does a login imported meanwhile into a jar `jar` is
    None for."""
    caller = dict(caller)
    ex = _Exchange(url=url, method=method, caller=caller, data=data, ctype=ctype, jar=jar)
    sname = rt.http.session_name(base, profile)
    _state(rt).jars.setdefault(base, set()).add(sname)
    drops = net.CROSS_ORIGIN_DROPS | bound
    for hop in range(net.MAX_REDIRECTS + 1):
        led = " (a redirect led there)" if hop else via
        try:
            url = _checked(url)
        except _Refused as e:
            ex.error, ex.kind = f"refused: {str(e).removeprefix('refused: ')}{led}", "refused"
            return ex
        host = _host_of(url)
        # the reply names the last request that went out, not a hop net.Http
        # refused before it was sent (the error and `redirects` name that one)
        sent = ex.url, ex.method, ex.caller, ex.data, ex.ctype
        ex.url, ex.method, ex.caller, ex.data, ex.ctype = url, method, caller, data, ctype
        # curl stops a transfer past this (a known content-length at once, a
        # chunked one when it gets there) and hands back what it had
        rt.http.session(sname).curl_options[CurlOpt.MAXFILESIZE_LARGE] = max_bytes
        # None for a login's jar: nothing of its answer is saved, also once fresh_session ended it meanwhile
        before = rt.http.snapshot(sname)
        cut = error = ""
        token = net.LOGIN_JAR.set(jar)
        try:
            # with `impersonate` given, net.Http neither rotates nor warms up,
            # and with allow_redirects off it pays no toll: this function
            # does all three, hop by hop
            resp = await rt.http.request(base, method, url, lang="en", data=data, document=mode == "page",
                                         check=False, allow_redirects=False,
                                         extra_headers=_hop_headers(mode, method, url, caller, ctype if data is not None else None),
                                         spaced=spaced and hop == 0, bucket=f"fetch:{host}", impersonate=profile,
                                         log_query=not withheld)
        except net.Resting as e:
            ex.error, ex.kind = f"resting: {e}; fetch:{host} was parked after a refusal, retry after that", "resting"
            return ex
        except net.UnsafeUrl as e:
            # refused by net.Http before the hop was sent, or after it
            # connected to an address that is not public: no answer either way
            ex.url, ex.method, ex.caller, ex.data, ex.ctype = sent
            ex.error, ex.kind = f"refused: {str(e).removeprefix('refused: ')}{led}", "refused"
            return ex
        except net.DNSError:
            # nothing goes out to a name that does not resolve here: curl's
            # own lookup could get another answer than the one vetted
            ex.url, ex.method, ex.caller, ex.data, ex.ctype = sent
            ex.error, ex.kind = f"dns: {host} does not resolve (looked up before sending)", "dns"
            return ex
        except RequestException as e:
            resp, cut, error = _partial(e, max_bytes, rt.config.TIMEOUT_S, method)
            if resp is None:
                ex.error, ex.kind = _network_error(e, profile)
                return ex
            # curl raised for this answer, so net.Http._hop never checked the
            # address it connected to (2026-11-25)
            try:
                net.vet_ip(url, resp.primary_ip)
            except net.UnsafeUrl as e:
                ex.error, ex.kind = f"refused: {e} (curl connected there; the answer was dropped)", "refused"
                return ex
            # curl raised for this answer (cut at the cap, out of time), so
            # net.Http._send never wrote back the cookies it set: the jar had
            # them, the next process did not
            await rt.http.save_cookies(sname, before)
        finally:
            net.LOGIN_JAR.reset(token)
        ex.resp, ex.body, ex.cut = resp, resp.content or b"", cut
        ex.cookies += _set_cookie_names(resp)
        if error:
            ex.error, ex.kind = error, "too large"
            return ex
        location = (resp.headers.get("location") or "").strip()
        if not (follow and resp.status_code in net.REDIRECTS and location):
            return ex
        try:
            nxt = urljoin(url, location)
        except ValueError as e:
            # "Location: http://[x" ended the call as an internal error, the
            # redirect's answer lost (2026-11-24). not cut here: the reply is
            # masked first, and _fit cuts it after
            ex.hops.append((resp.status_code, url, location))
            ex.error, ex.kind = (f"refused: the http {resp.status_code} redirect to {location!r} cannot be "
                                 f"read ({e}); not followed"), "refused"
            return ex
        ex.hops.append((resp.status_code, url, nxt))
        if (resp.status_code in (301, 302) and method == "POST") or (resp.status_code == 303 and method not in ("GET", "HEAD")):
            ex.notes.append(f"http {resp.status_code} turned the {method} into a GET without its body, as browsers do")
            method, data, ctype = "GET", None, None
            caller = {k: v for k, v in caller.items() if k.lower() not in net.BODY_HEADERS}
        if withheld and data is not None and _origin_of(nxt) != _origin_of(url):
            ex.error, ex.kind = (f"refused: the http {resp.status_code} redirect to {clip(_origin_of(nxt), NAME_CHARS)} "
                                 f"would carry the body, which holds a value withheld for {_origin_of(url)}; not "
                                 f"followed"), "refused"
            return ex
        caller, gone = _carry(caller, url, nxt, drops)
        if gone:
            ex.notes.append(f"not carried on to {clip(_host_of(nxt), NAME_CHARS)}: {', '.join(gone)} (meant for {host})")
        url = nxt
    # the url whole: the reply is masked before _fit cuts it
    ex.error, ex.kind = f"too many redirects: more than {net.MAX_REDIRECTS}, the last to {url}", "redirects"
    return ex


async def _pay_tolls(rt, base, profile, ex, again, filled, withheld=False):
    """the answer after paying the tolls `ex` ran into (tolls.py), each
    through the session and followed by the request again at once (`again`,
    given the next url and the exchange so far), as net.Http._pass_tolls
    does for the requests whose redirects curl follows (here _exchange vets
    every hop). GET only: a toll in the way of a POST is reported, never
    paid by sending the POST twice. a toll that cannot be paid, or is back
    right after its payment, is left in `ex.toll`. `filled` masks the
    withheld values in the log; `withheld`: the url or body carries some,
    and a body holding them goes to no other origin, as in _exchange. a
    session that holds a login pays no toll: a payment's own redirects
    posted the toll's form on to the login's site, its cookies with it
    (review 2026-11-29); the toll's page is the answer, with a note."""
    sname = rt.http.session_name(base, profile)
    login = sname in _state(rt).logins or rt.http.confines(ex.jar)
    paid, seen = [], set()
    while ex.resp is not None and ex.method == "GET" and not ex.error:
        html = net.toll_html(ex.resp)
        try:
            kind = tolls.detect(ex.resp.status_code, ex.url, html) if html else None
        except Exception as e:  # noqa: BLE001 - detect reads hostile pages: a fault there is no toll, the page is the answer
            # a meta refresh to "http://[x" made urljoin raise inside detect,
            # which ended the call as an internal error (2026-11-24)
            log.warning("request: reading %s for a toll failed: %s: %s", _logged(_masked_text(ex.url, filled), login),
                        type(e).__name__, _log_text(_masked_text(str(e), filled), login))
            ex.notes.append(f"the page could not be read for a toll ({type(e).__name__}: "
                            f"{clip(_masked_text(str(e), filled))}); taken as it is")
            break
        if kind is None:
            break
        what = tolls.describe(kind)
        if login:
            ex.notes.append(f"the {what} at {_host_of(ex.url)} is not {'paid' if kind in tolls.PAID else 'followed'}: "
                            f"a session that holds a login (storage_state) pays no toll and follows none; its page "
                            f"is the answer")
            break
        if (paid and kind in tolls.PAID and kind == paid[-1]) or ex.url in seen:
            ex.toll = f"the {what} again right after {'paying' if kind in tolls.PAID else 'following'} it"
            break
        if len(paid) >= net.MAX_TOLLS:
            ex.toll = f"still a toll after {len(paid)} in a row ({', '.join(paid)}): the {what}"
            break
        seen.add(ex.url)
        try:
            next_url = await tolls.pay(rt.http, sname, ex.url, html, "en", kind, bucket=f"fetch:{_host_of(ex.url)}")
        except (net.Blocked, net.UnsafeUrl) as e:
            ex.toll = f"the {what}, not paid: {e}"
            break
        except RequestException as e:
            ex.toll = f"the {what}, not paid: network error: {net.describe(e)}"
            break
        except Exception as e:  # a fault in paying a toll ends the payments, not the request
            log.exception("request: paying the %s at %s failed", kind, _logged(_masked_text(ex.url, filled), login))
            ex.toll = f"the {what}, not paid: {net.bug(e)}"
            break
        paid.append(kind)
        target = next_url or ex.url
        if withheld and ex.data is not None and _origin_of(target) != _origin_of(ex.url):
            # a meta refresh to another host got the body, a withheld value in
            # it, sent there; only an http redirect was refused (review 2026-11-27)
            ex.error, ex.kind = (f"refused: the {what} leads to {clip(_origin_of(target), NAME_CHARS)}, and asking "
                                 f"again there would carry the body, which holds a value withheld for "
                                 f"{_origin_of(ex.url)}; not followed"), "refused"
            break
        nxt = await again(target, ex)
        nxt.hops = [*ex.hops, *nxt.hops]
        nxt.cookies = [*ex.cookies, *nxt.cookies]
        nxt.notes = [*ex.notes, f"paid the {what} at {_host_of(ex.url)} and asked again", *nxt.notes]
        ex = nxt
    return ex


def _wall(ex):
    """why the answer is a bot wall, or "": a toll that was not got past, or
    net.wall_marker's verdict (a 403, a challenge redirect, a refusal phrase
    on a page as small as a wall). only an html page (or an undeclared body)
    is a wall: a 403 in json, plain text or xml is the server's own answer,
    which another browser profile gets the same. httpbin's "Forbidden
    redirect target" (403, text/plain) sent all six profiles in a burst
    before this (2026-11-24)."""
    if ex.toll:
        return ex.toll
    resp = ex.resp
    if resp is None or ex.error:
        return ""
    ctype = (resp.headers.get("content-type") or "").split(";")[0].strip().lower()
    if ctype and "html" not in ctype:
        return ""
    return net.wall_marker(resp) or ""


# -- reading the answer -------------------------------------------------------------

def _texty(ctype):
    return (not ctype or ctype.startswith("text/") or "json" in ctype or "xml" in ctype or "javascript" in ctype
            or ctype in ("application/x-www-form-urlencoded", "application/graphql", "application/ecmascript",
                         "application/csv", "application/yaml", "application/x-yaml", "application/toml"))


def _looks_text(body):
    head = body[:4096]
    if b"\0" in head:
        return False
    try:
        head.decode("utf-8")
    except UnicodeDecodeError as e:
        return e.start >= len(head) - 3  # a character cut at the end of the sample
    return True


def _is_html(ctype, body):
    if "html" in ctype:
        return True
    if ctype in ("", "text/plain", "application/octet-stream"):
        return body[:1024].lstrip().lower().startswith((b"<!doctype html", b"<html"))
    return False


def _binary_note(body, ctype, filled):
    head = _masked_bytes(body[:4096], filled)
    note = (f"a binary body ({clip(ctype, 80) or 'no content type'}, {len(body):,} bytes), not shown as text; "
            f"it starts with {head[:16].hex(' ')}")
    if "pdf" in ctype or body[:5] == b"%PDF-":
        note += "; a pdf: fetch reads its text"
    return note


def _classify(body, content_type, filled):
    """(kind, raw text, parsed json or None, notes) of a body. kind is
    "empty", "binary", "json", "html" or "text". the text is masked for
    `filled` once it is unpacked and decoded, before any view, page or cut
    is made of it: masked as bytes, a gzip body sent without saying so was
    unpacked after the mask (review 2026-11-29). this runs in _render's
    thread, within RENDER_TIMEOUT_S: a mask that does not end in that time
    leaves the reply without its body."""
    ctype = content_type.split(";")[0].strip().lower()
    notes = []
    if not body:
        return "empty", "", None, notes
    if body[:2] == b"\x1f\x8b":
        unpacked, why = formats.gunzip(BytesIO(body), MAX_BYTES)
        unpacked = unpacked.getvalue()
        if unpacked:
            body = unpacked
            notes.append("the body came gzip-packed without saying so (no content-encoding); unpacked here"
                         + (f"; {why} (MAX_BYTES)" if why else ""))
    if not _texty(ctype):
        if not _looks_text(body):
            return "binary", "", None, [*notes, _binary_note(body, ctype, filled)]
        notes.append(f"served as {clip(ctype, 80)}, but the bytes are text: shown as text")
    raw = _masked_text(decode_html(body, content_type), filled)
    if "json" in ctype or raw.lstrip("\ufeff \t\r\n")[:1] in ("{", "[") or XSSI.match(raw):
        try:
            value, note = parse_json(raw)
            return "json", raw, value, [*notes, *([note] if note else [])]
        except ValueError as e:
            if "json" in ctype:
                notes.append(f"declared json, but it does not parse ({e}); shown as text")
    return ("html" if _is_html(ctype, body) else "text"), raw, None, notes


def _parsed(kind, raw):
    """(kind, raw, value, notes) of a kept answer, as _classify gave them."""
    if kind != "json":
        return kind, raw, None, []
    try:
        return kind, raw, parse_json(raw)[0], []
    except ValueError as e:
        return "text", raw, None, [f"the kept json does not parse again ({e}); shown as text"]


def _pieces(raw, spans, max_chars):
    """(pieces, places, cut): the places of `spans` in `raw`, each with
    FIND_CONTEXT characters around it (places that touch are one), as
    "[at N] ..." within max_chars; `cut` is the start of a place that was
    longer than max_chars and is shown cut, else None."""
    places = []
    for start, end in spans:
        a, b = max(0, start - FIND_CONTEXT), min(len(raw), end + FIND_CONTEXT)
        if places and a <= places[-1][1]:
            places[-1][1] = max(places[-1][1], b)
        else:
            places.append([a, b])
    pieces, size, cut = [], 0, None
    for a, b in places:
        piece = f"[at {a}] " + " ".join(raw[a:b].split())
        if size + len(piece) > max_chars:
            if not pieces:
                # one place longer than max_chars was cut without a word,
                # truncated false (2026-11-24)
                pieces.append(piece[:max_chars])
                cut = a
            break
        pieces.append(piece)
        size += len(piece) + 2
    return pieces, len(places), cut


def _join_url(base, ref):
    """urljoin, or `ref` as it is when urljoin cannot read it (a form's
    action "http://[x" made the page's reading fail, 2026-11-24)."""
    try:
        return urljoin(base, ref)
    except ValueError:
        return ref


def _forms(tree, page_url, filled):
    """(the forms as a browser would submit them, how many the page has,
    whether FORMS_CHARS cut them): at most MAX_FORMS forms, MAX_FIELDS
    fields and MAX_BUTTONS buttons each, every name and value cut, all
    within FORMS_CHARS. a value is masked for `filled` before it is cut: a
    login value in a hidden field, its references decoded by the parser,
    showed its first 300 characters (review 2026-11-29)."""
    base = page_url
    tag = tree.css_first("base[href]")
    if tag is not None:
        base = _join_url(page_url, tag.attributes.get("href") or "")
    found = tree.css("form")
    out, budget = [], [FORMS_CHARS]
    for f in found[:MAX_FORMS]:
        if budget[0] <= 0:
            break
        a = f.attributes
        fields, buttons, count, pressed = {}, {}, 0, 0

        def add(name, value):
            nonlocal count
            count += 1
            if count > MAX_FIELDS or budget[0] <= 0:
                return
            name, value = clip(name, NAME_CHARS), _masked_text(value, filled)
            value = value if len(value) <= FIELD_CHARS else f"{value[:FIELD_CHARS]}…(+{len(value) - FIELD_CHARS} chars)"
            budget[0] -= len(name) + len(value) + 6
            if name in fields:
                prev = fields[name]
                fields[name] = [*prev, value] if isinstance(prev, list) else [prev, value]
            else:
                fields[name] = value

        def press(name, value):
            nonlocal pressed
            pressed += 1
            if pressed <= MAX_BUTTONS and budget[0] > 0:
                name, value = clip(name, NAME_CHARS), clip(_masked_text(value, filled), NAME_CHARS)
                budget[0] -= len(name) + len(value) + 6
                buttons[name] = value

        for el in f.css("input, select, textarea, button"):
            attrs = el.attributes
            name = attrs.get("name")
            if not name or "disabled" in attrs:
                continue
            kind = (attrs.get("type") or "").lower()
            if el.tag == "button":
                if kind in ("", "submit"):
                    press(name, attrs.get("value") or "")
                continue
            if el.tag == "select":
                options = el.css("option")
                chosen = [o for o in options if "selected" in o.attributes] or options[:1]
                for o in chosen if "multiple" in attrs else chosen[:1]:
                    v = o.attributes.get("value")
                    add(name, v if v is not None else o.text(strip=True))
                continue
            if el.tag == "textarea":
                add(name, el.text(deep=True))
                continue
            kind = kind or "text"
            if kind in ("submit", "image"):
                press(name, attrs.get("value") or "")
                continue
            if kind in ("button", "reset", "file") or (kind in ("checkbox", "radio") and "checked" not in attrs):
                continue
            v = attrs.get("value")
            add(name, v if v is not None else ("on" if kind in ("checkbox", "radio") else ""))
        if count > MAX_FIELDS:
            fields["…"] = f"+{count - MAX_FIELDS} more fields (as_='html' shows the form)"
        if pressed > len(buttons):
            # past MAX_BUTTONS they were left out without a word (2026-11-24)
            buttons["…"] = f"+{pressed - len(buttons)} more buttons (as_='html' shows the form)"
        action = _masked_text(_join_url(base, a.get("action") or "") or page_url, filled)
        budget[0] -= min(len(action), URL_CHARS)
        out.append(Form(action=clip(action, URL_CHARS), method=clip((a.get("method") or "get").strip().lower(), 20),
                        id=clip(a.get("id") or a.get("name") or "", NAME_CHARS), enctype=clip(a.get("enctype") or "", NAME_CHARS),
                        fields=fields, buttons=buttons))
    return out, len(found), budget[0] <= 0


def _tokens(tree, filled):
    """(meta tags that carry a token a script sends back: csrf-token, an app
    id; how many more there are past MAX_TOKENS), each masked for `filled`
    before it is cut."""
    out, more = {}, 0
    for m in tree.css("meta"):
        a = m.attributes
        name = a.get("name") or a.get("property") or a.get("http-equiv") or ""
        content = a.get("content")
        if name and content and _TOKEN_META.search(name):
            if len(out) >= MAX_TOKENS:
                more += 1
                continue
            out[clip(name, NAME_CHARS)] = clip(_masked_text(content, filled), FIELD_CHARS)
    return out, more


def _page(text, offset, max_chars):
    piece = text[offset:offset + max_chars]
    end = offset + len(piece)
    more = end < len(text)
    return piece, len(text), more, end if more else None


def _present(kind, raw, value, page_url, view, max_chars, offset, find, steps, path_text, filled):
    """the reply's body fields (json, text, title, forms, tokens, paging)
    and notes for a decoded answer, as `view`, `find` (searched already)
    and json_path ask. what the html's parser decodes (the visible text, the
    title, a form's fields) is masked for `filled` again before it is cut or
    paged: markup between the parts of a login value, or a reference the
    mask of the raw text missed, joined it up after the mask, and paging cut
    it in two halves that each passed (review 2026-11-29)."""
    out: dict[str, Any] = {"notes": []}
    notes = out["notes"]
    if kind == "html":
        tree = HTMLParser(raw)
        title = tree.css_first("title")
        if title is not None:
            out["title"] = clip(_masked_text(" ".join(title.text().split()), filled), 300)
        out["forms"], total, over = _forms(tree, page_url, filled)
        if over:
            notes.append(f"forms cut at {FORMS_CHARS:,} characters of names and values (FORMS_CHARS); as_='html' "
                         f"shows them whole")
        if total > len(out["forms"]):
            notes.append(f"{total} forms on the page, the first {len(out['forms'])} listed")
        out["tokens"], more = _tokens(tree, filled)
        if more:
            # past MAX_TOKENS they were left out without a word (2026-11-24)
            notes.append(f"{more} more meta tokens on the page, not listed (find or as_='html' shows them)")
    if view == "json" and kind != "json":
        try:
            value, note = parse_json(raw, jsonp=True)
            kind = "json"
            if note:
                notes.append(note)
        except ValueError as e:
            notes.append(f"as_='json': the body is no json ({e}); shown as text")
    if find is not None:
        shown = clip(find.text)
        if find.spans is None:
            notes.append(f"{find.why}; the body follows")
        elif find.spans:
            pieces, places, cut = _pieces(raw, find.spans, max_chars)
            out.update(text="\n\n".join(pieces), chars_total=len(raw), truncated=len(pieces) < places or cut is not None)
            notes.append(f"find {shown!r}: {len(find.spans)}{'+' if find.more else ''} matches in {places} places of "
                         f"the raw body, {len(pieces)} shown; [at N] is where a place starts (as_='html' with "
                         f"offset=N reads on from there)"
                         + (f"; the place at {cut} is longer than max_chars and cut" if cut is not None else ""))
            return out
        else:
            notes.append(f"find {shown!r}: no match in the {len(raw):,} characters of the raw body; the body follows")
    if kind == "json" and view in ("auto", "json"):
        if steps:
            try:
                value = pick(value, steps)
            except PathError as e:
                notes.append(f"json_path {clip(path_text)!r}: {e}; the whole answer follows")
                path_text = ""
        else:
            path_text = ""
        if value is None:
            notes.append("the json is null" + (f" at {clip(path_text)}" if path_text else ""))
        hint = None if "[*]" in path_text else path_text
        shaped, cut, note = shape(value, max_chars, hint)
        if note:
            notes.append(note)
        if shaped is not None or not cut:
            out.update(json=shaped, truncated=cut)
            if offset:
                notes.append("offset pages text: a json answer is cut with json_path (as_='text' pages its raw text)")
            return out
        try:
            text = dumps(value)
        except (RecursionError, ValueError):
            text = raw
            notes.append("the json is too deep to write out again: its raw text is paged")
    else:
        if steps:
            notes.append(f"json_path applies to a json answer; this one is {kind}")
        if kind == "html" and view in ("auto", "text"):
            text = _masked_text(visible_text(raw), filled)
            if not text.strip():
                notes.append("no visible text: the page is built by javascript; as_='html' shows its source, "
                             "find searches it")
        else:
            text = raw
    piece, total, more, nxt = _page(text, offset, max_chars)
    out.update(text=piece, chars_total=total, truncated=more, next_offset=nxt, _page_start=offset)
    if offset and offset >= total:
        notes.append(f"offset {offset} is past the end ({total:,} characters)")
    elif more:
        notes.append(f"cut at max_chars: offset={nxt} reads on")
    return out


# the reading's daemon threads past their time: tokens of the ones still running
_OVERDUE = set()
_OVERDUE_LOCK = threading.Lock()


def _settle(fut, result, error):
    if fut.done():
        return  # the call stopped waiting (its time ran out)
    if error is not None:
        fut.set_exception(error)
    else:
        fut.set_result(result)


async def _offload(timeout, work, *args):
    """`work(*args)` in a daemon thread of its own, awaited for at most
    `timeout` seconds: TimeoutError past it, the thread left to finish and
    counted until it does; _Busy when RENDER_OVERDUE_MAX are counted. a
    daemon thread holds no shared worker, and no process exit waits for it."""
    if timeout <= 0:
        raise TimeoutError
    with _OVERDUE_LOCK:
        if len(_OVERDUE) >= RENDER_OVERDUE_MAX:
            raise _Busy(len(_OVERDUE))
    loop = asyncio.get_running_loop()
    fut = loop.create_future()
    token, done = object(), [False]

    def run():
        result = error = None
        try:
            result = work(*args)
        except BaseException as e:  # noqa: BLE001 - handed to the awaiting call, which reports it
            error = e
        with _OVERDUE_LOCK:
            done[0] = True
            _OVERDUE.discard(token)
        try:
            loop.call_soon_threadsafe(_settle, fut, result, error)
        except RuntimeError:
            pass  # the event loop is gone: nobody waits for this answer any more

    threading.Thread(target=run, name="weltsuche-request-read", daemon=True).start()
    try:
        return await asyncio.wait_for(fut, timeout)
    except BaseException:
        # out of time, or the call cancelled: the thread runs on, counted
        with _OVERDUE_LOCK:
            if not done[0]:
                _OVERDUE.add(token)
        raise


def _python():
    """the interpreter a find's child runs: the base one behind a venv (a
    venv's python.exe on windows is a launcher that starts it), which is all
    a stdlib-only child (-I -S) needs."""
    base = getattr(sys, "_base_executable", "") or ""
    return base if base and os.path.isfile(base) else sys.executable


_FIND_SLOTS = weakref.WeakKeyDictionary()  # event loop -> semaphore of its running finds


def _find_slot():
    loop = asyncio.get_running_loop()
    if loop not in _FIND_SLOTS:
        _FIND_SLOTS[loop] = asyncio.Semaphore(FIND_CHILDREN)
    return _FIND_SLOTS[loop]


def _kill(proc, close=False):
    """end a find's child at once. `close` also closes its pipes, for a call
    that is cancelled and does not wait to reap it: they were left open, and
    the event loop warned of an unclosed transport later (2026-11-24)."""
    try:
        proc.kill()
    except ProcessLookupError:
        pass  # it ended on its own meanwhile
    transport = getattr(proc, "_transport", None) if close else None
    if transport is not None:
        transport.close()


class ChildUnstarted(Exception):
    """a regex child that could not be started; the message says why."""


class ChildFailed(Exception):
    """a regex child that ended with an error; the message is its last line."""


async def run_child(code, payload):
    """the stdout of `code` run in a child python (-I -S) with `payload` on
    its stdin, at most FIND_CHILDREN of them at once per event loop. the
    child is killed past FIND_TIMEOUT_S (TimeoutError) or when the call is
    cancelled. a find and links' match regexes run here: python's re holds
    the gil, so no thread ends a pattern that backtracks."""
    async with _find_slot():
        try:
            # tied to this process (tor's children are): a regex that never
            # ends kept its child busy after weltsuche was gone (review 2026-11-25)
            tie = proc_mod.child_options()
        except OSError as e:
            # untied it still ends by the kill below while the server runs
            log.warning("request: the regex child is not tied to the server's life (%s)", e)
            tie = {}
        try:
            proc = await asyncio.create_subprocess_exec(
                _python(), "-I", "-S", "-c", code, stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, **tie)
        except (OSError, NotImplementedError, RuntimeError) as e:
            raise ChildUnstarted(f"{type(e).__name__}: {clip(e)}") from None
        try:
            out, err = await asyncio.wait_for(proc.communicate(payload), FIND_TIMEOUT_S)
        except TimeoutError:
            _kill(proc)
            await proc.wait()
            raise
        except BaseException:
            _kill(proc, close=True)  # the call ran out of time or was cancelled: its search goes with it
            raise
    if proc.returncode != 0:
        last = (err or b"").decode("utf-8", "replace").strip().splitlines()[-1:] or [f"exit code {proc.returncode}"]
        raise ChildFailed(clip(last[0], 300))
    return out


async def _search(raw, find):
    """fill find.spans with where find.regex matches `raw` (at most
    FIND_MAX_MATCHES, find.more when there are more), searched in a child
    python that is killed past FIND_TIMEOUT_S, or when the call is cancelled
    (its deadline); find.why says why there are no spans."""
    payload = jsonlib.dumps({"regex": find.regex, "limit": FIND_MAX_MATCHES}).encode() + b"\n" + raw.encode(
        "utf-8", "surrogatepass")
    try:
        out = await run_child(_FIND_CHILD, payload)
    except ChildUnstarted as e:
        find.why = f"find could not start its search ({e})"
        return
    except TimeoutError:
        find.why = (f"find {clip(find.text)!r} stopped after {FIND_TIMEOUT_S}s: the regex backtracks without "
                    f"end on this body (a nested repeat like (a+)+, or .* along one long line); a narrower "
                    f"pattern (a literal start, [^\"]* for .*) finds at once")
        return
    except ChildFailed as e:
        find.why = f"find {clip(find.text)!r} failed in its search: {e}"
        return
    try:
        result = jsonlib.loads(out)
        find.spans = [(int(a), int(b)) for a, b in result["spans"]]
        find.more = bool(result["more"])
    except (ValueError, KeyError, TypeError) as e:
        find.why = f"find {clip(find.text)!r}: its search answered something unreadable ({e})"


async def _render(first, args, page_url, view, max_chars, offset, find, steps, path_text, filled):
    """(the reply's body fields, kind, raw) of an answer: `first(*args)`
    (_classify of a fresh body, _parsed of a kept one) and _present in
    daemon threads, `find` searched in a child process between them, all
    within RENDER_TIMEOUT_S; both mask for `filled`, so a mask that does not
    end in time leaves the reply without its body. a reading that runs out
    of time is named in "error"; the call's deadline cancels this instead,
    and http_request answers that one."""
    ends = time.monotonic() + RENDER_TIMEOUT_S
    try:
        kind, raw, value, notes = await _offload(ends - time.monotonic(), first, *args)
        if kind in ("empty", "binary"):
            asked = [n for n, v in (("find", find), ("json_path", steps), ("as_", view != "auto")) if v]
            if asked:
                # a find on a png was dropped without a word before (2026-11-24)
                notes.append(f"{', '.join(asked)} not applied: they read a text body, and this one is {kind}")
            return {"notes": notes}, kind, ""
        if find is not None:
            # the search has its own limit (FIND_TIMEOUT_S): its time is not
            # the reading's, which a stopped search used up before the body
            # was shown (2026-11-24)
            searched = time.monotonic()
            await _search(raw, find)
            ends += time.monotonic() - searched
        out = await _offload(ends - time.monotonic(), _present, kind, raw, value, page_url, view, max_chars, offset,
                             find, steps, path_text, filled)
    except TimeoutError:
        # _offload's own limit. caught here, not in http_request, which took
        # a slow reading for the call's deadline before
        return {"error": f"reading the answer took over {RENDER_TIMEOUT_S}s (a huge or deeply nested page); "
                         f"as_='html' (the source as it is), find, or a smaller max_chars"}, "slow", ""
    except _Busy as e:
        return {"error": f"reading the answer: {e} earlier answers are still being read, each past "
                         f"RENDER_TIMEOUT_S (pages that are slow to read); retry in a few minutes"}, "busy", ""
    out["notes"] = [*notes, *out["notes"]]
    return out, kind, raw


def _response_headers(resp, filled):
    """(the response headers, names lower-case, a repeated one as a list;
    notes). values are masked for `filled`, then cut at HEADER_VALUE_CHARS
    (cut first, a 600-character login value echoed in a header showed its
    first 400, review 2026-11-29), and past MAX_HEADERS_SHOWN headers or
    HEADERS_CHARS characters the rest are only named. set-cookie is left
    out: its values are the session's secrets, which never enter the reply
    (cookies_set names them); it showed them whole (review 2026-11-25)."""
    out, notes, size, cut, left = {}, [], 0, 0, []
    for name, value in resp.headers.multi_items():
        if name.lower() == "set-cookie":
            continue
        key, value = clip(name.lower(), NAME_CHARS), _masked_text(value or "", filled)
        if len(value) > HEADER_VALUE_CHARS:
            value = f"{value[:HEADER_VALUE_CHARS]}…(+{len(value) - HEADER_VALUE_CHARS} chars)"
            cut += 1
        if (key not in out and len(out) >= MAX_HEADERS_SHOWN) or size + len(key) + len(value) > HEADERS_CHARS:
            left.append(key)
            continue
        size += len(key) + len(value) + 6
        if key in out:
            prev = out[key]
            out[key] = [*prev, value] if isinstance(prev, list) else [prev, value]
        else:
            out[key] = value
    if cut:
        notes.append(f"{cut} header values longer than {HEADER_VALUE_CHARS} characters are cut")
    if left:
        names = list(dict.fromkeys(left))
        notes.append(f"{len(left)} more response headers not shown (past {MAX_HEADERS_SHOWN} headers or "
                     f"{HEADERS_CHARS:,} characters): {', '.join(clip(n, 40) for n in names[:20])}"
                     f"{' …' if len(names) > 20 else ''}")
    return out, notes


def _retry_after(resp):
    """seconds the answer's Retry-After asks for, or None. net.retry_after_s
    hands int() whatever is digits: 5,000 of them, or "²" (str.isdigit says
    yes), ended the call as an internal ValueError (2026-11-24)."""
    try:
        return net.retry_after_s(resp.headers.get("retry-after"))
    except (ValueError, OverflowError):
        return None


def _status_error(resp, excerpt, filled):
    status = resp.status_code
    # masked before it is cut: a reason that echoed a login's value showed its first part (review 2026-11-29)
    reason = clip(_masked_text((getattr(resp, "reason", "") or "").strip(), filled), 80)
    if not reason:
        try:
            reason = HTTPStatus(status).phrase
        except ValueError:
            reason = ""  # a status no rfc names (999): the number says it
    text = f"http {status}" + (f" {reason}" if reason else "")
    if status == 429 or status >= 500:
        wait = _retry_after(resp)
        text += ": the server asks for a pause" if status == 429 else ": the server failed"
        text += f", retry in {wait}s" if wait is not None else ", worth a retry later"
    return text + (f": {excerpt}" if excerpt else "")


def _excerpt(reply):
    s = dumps(reply.json) if reply.json is not None else " ".join(reply.text.split())
    return s[:EXCERPT_CHARS] + ("…" if len(s) > EXCERPT_CHARS else "")


def _unique(names):
    return list(dict.fromkeys(names))


def _jar_cookies(rt, sname, host):
    """the cookies the session holds for `host`, the most specific domain first."""
    found = []
    for c in rt.http.session(sname).cookies.jar:
        domain = (c.domain or "").lstrip(".").lower()
        if domain and (host == domain or host.endswith("." + domain)):
            found.append(c)
    return sorted(found, key=lambda c: -len(c.domain.lstrip(".")))


def _held(rt, sname, host):
    """the names of the cookies the session holds for `host`."""
    return _unique(c.name for c in _jar_cookies(rt, sname, host))


def _names(names, n=30):
    """cookie names for a note: at most n, each cut."""
    return ", ".join(clip(x, 60) for x in names[:n]) + (f" and {len(names) - n} more" if len(names) > n else "")


async def _fill_cookie_refs(rt, sname, host, https, caller, filled):
    """(the caller's headers with every {cookie:NAME} replaced by the value
    the session's jar holds for `host`, the names of the headers filled). a
    secure cookie goes into an https request only, as a browser sends it: its
    value went into a header sent over plain http (review 2026-11-27). each
    value of MASK_MIN_CHARS or more sent goes into `filled`, so an echo of it
    shows the reference: an answer that echoed it showed the value (review
    2026-11-27). the cookie file is merged into the jar first, as before any
    request of the session. _Refused, naming what the jar holds, for a
    cookie it lacks."""
    if not any(isinstance(v, str) and "{cookie:" in v for v in caller.values()):
        return caller, frozenset()
    await rt.http._sync_cookies(sname)
    values, secure = {}, set()
    for c in _jar_cookies(rt, sname, host):
        if c.secure and not https:
            secure.add(c.name)
        else:
            values.setdefault(c.name, c.value or "")
    out, bound = {}, set()
    for name, value in caller.items():
        if isinstance(value, str) and "{cookie:" in value:
            refs = _COOKIE_REF.findall(value)
            missing = [n for n in refs if n not in values]
            if missing and missing[0] in secure:
                raise _Refused(f"header {name} names the cookie {clip(missing[0], NAME_CHARS)!r}, a secure cookie, "
                               f"which goes out over https only")
            if missing:
                raise _Refused(f"header {name} names the cookie {clip(missing[0], NAME_CHARS)!r}, which the "
                               f"session's jar does not hold for {host} (it holds: {_names(list(values)) or 'none'}); "
                               f"warmup=true or a first request to the site may set it")
            for ref in refs:
                if len(values[ref]) >= MASK_MIN_CHARS:
                    _hold(filled, values[ref], "{cookie:%s}" % ref)
            value = _COOKIE_REF.sub(lambda m: values[m.group(1)], value)
            bound.add(name.lower())
        out[name] = value
    return out, frozenset(bound)


# -- the session's jar ---------------------------------------------------------------

def _remove_cookie_files(paths):
    removed = 0
    for path in paths:
        # file_lock creates its .lock: a jar never written left a lone one, which the cookie sweep deletes (2026-12-12)
        if not path.exists():
            continue
        with state.file_lock(path):
            if path.exists():
                path.unlink()
                removed += 1
    return removed


async def _drop_jars(rt, base, profile):
    """empty every cookie jar of the session (one per browser profile, and
    every other one this process used for it, like an explicit chrome124):
    in memory, on disk, and the warm-ups net.Http remembers for them (a
    fresh jar warmed up half an hour ago is not warm). a storage_state's
    login goes with them, and the jars keep their cookie files again. each
    jar is a new one (net.Http.drop_session): a request still out with the
    old one lands what its answer sets there, where nothing reads it."""
    names = _profile_jars(rt, base, profile) | _state(rt).jars.get(base, set())
    for name in names:
        rt.http.drop_session(name)
        _state(rt).logins.pop(name, None)
        _state(rt).secrets.pop(name, None)
    _state(rt).sticky.pop(base, None)
    directory = rt.http.cookie_dir
    paths = [rt.http._cookie_path(base), *sorted(directory.glob(f"{base}@*.json"))] if directory.exists() else []
    return await asyncio.to_thread(_remove_cookie_files, paths)


def _candidates(rt, profile, base):
    if profile:
        return [profile]
    order = rt.http.profiles()
    first = _state(rt).sticky.get(base)
    return [first, *(p for p in order if p != first)] if first in order else order


# -- kept answers -----------------------------------------------------------------------

def _keep(rt, reply, kind, raw, filled):
    """keep an answer for response_id, with the values its reply was masked
    for (`filled`); returns its id. the oldest go first past
    KEEP_MAX_ANSWERS or KEEP_MAX_CHARS."""
    kept = _state(rt).kept
    now = time.time()
    for rid in [r for r, (at, _) in kept.items() if now - at > KEEP_S]:
        del kept[rid]
    rid = "r" + secrets.token_hex(5)
    meta = reply.model_dump(include={"status", "url", "method", "redirects", "content_type", "size",
                                     "cookies_set", "headers", "profile", "session"})
    kept[rid] = (now, {"kind": kind, "raw": raw[:KEEP_MAX_CHARS], "filled": dict(filled), **meta})
    while len(kept) > KEEP_MAX_ANSWERS or (len(kept) > 1 and sum(len(e["raw"]) for _, e in kept.values()) > KEEP_MAX_CHARS):
        kept.popitem(last=False)
    return rid


async def _reread(rt, reply, rid, view, max_chars, offset, find, steps, path_text, filled):
    """the reply from a kept answer: nothing is sent. `filled` takes the
    values the answer was masked for, which http_request masks this reply
    for too: a view that decodes the answer (as_='json' reading "\\u0041"
    as "A") showed a value the mask of its bytes had missed (review
    2026-11-27)."""
    if not _RESPONSE_ID.fullmatch(rid):
        reply.error = f"not read: {clip(rid, 40)!r} is no response_id this tool hands out"
        return reply
    entry = _state(rt).kept.get(rid)
    if entry is None or time.time() - entry[0] > KEEP_S:
        reply.error = (f"no kept answer {rid}: answers are kept {KEEP_S // 60} minutes in the weltsuche process "
                       f"that got them; send the request again")
        return reply
    at, kept = entry
    filled.update(kept["filled"])
    # the login as it stands now: renewed since, its new value may be what the kept answer shows
    _hold_login(_login_of(rt, rt.http.session_name(jar_name(kept["session"]), kept["profile"])),
                {net._site_of(_host_of(kept["url"]))}, filled)
    try:
        await _ready_mask(filled)
    except _Refused as e:
        reply.error = f"not shown: {e}"
        filled.clear()  # nothing of the answer is in the reply: no mask to run past the bounds (_unmasked)
        return reply
    for key in ("status", "url", "method", "redirects", "content_type", "size", "cookies_set", "headers", "profile",
                "session"):
        setattr(reply, key, kept[key])
    out, _, _ = await _render(_parsed, (kept["kind"], kept["raw"]), kept["url"], view, max_chars, offset, find,
                              steps, path_text, filled)
    _fill(reply, out)
    reply.response_id = rid
    reply.notes.insert(0, f"read from the answer kept as {rid} ({time.time() - at:.0f}s old); nothing was sent")
    return reply


def _fill(reply, out):
    for key, value in out.items():
        if key == "notes":
            reply.notes.extend(value)
        else:
            setattr(reply, key, value)


# -- the reply's size ------------------------------------------------------------------------

def _size(reply):
    return len(reply.model_dump_json(exclude_defaults=True))


def _sanitize(reply):
    """every string of `reply` with its lone surrogates as U+FFFD, for a
    reply pydantic cannot write: a field this module did not clean at its
    source must not take the whole answer with it."""
    start = reply._page_start
    fresh = HttpReply.model_validate(scrub(reply.model_dump()))
    for key in HttpReply.model_fields:
        setattr(reply, key, getattr(fresh, key))
    reply._page_start = start
    reply.notes.append("characters json cannot hold (lone surrogates) are written as U+FFFD")


def _cut_notes(reply):
    if len(reply.notes) > 30 or any(len(n) > 300 for n in reply.notes):
        more = len(reply.notes) - 30
        reply.notes = [clip(n, 300) for n in reply.notes[:30]] + ([f"+{more} more notes left out to fit the reply"]
                                                                  if more > 0 else [])


def _cut_forms(reply):
    if not reply.forms:
        return
    kept, size = [], 0
    for f in reply.forms:
        size += len(f.model_dump_json(exclude_defaults=True))
        if size > 4000:
            break
        kept.append(f)
    if len(kept) < len(reply.forms):
        reply.notes.append(f"{len(reply.forms) - len(kept)} of {len(reply.forms)} forms left out to fit the reply; "
                           f"as_='html' shows the page's source")
        reply.forms = kept


def _cut_headers(reply):
    if len(reply.headers) > 15 or len(dumps(reply.headers)) > 4000:
        n = len(reply.headers)
        reply.headers = {k: clip(v, 200) if isinstance(v, str) else [clip(x, 200) for x in v[:5]]
                         for k, v in list(reply.headers.items())[:15]}
        reply.notes.append(f"response headers cut to the first {len(reply.headers)} of {n}, values to 200 "
                           f"characters, to fit the reply")


def _cut_rest(reply):
    reply.cookies_set = reply.cookies_set[:20]
    reply.tokens = dict(list(reply.tokens.items())[:6])
    if len(reply.redirects) > 4:
        reply.redirects = [*reply.redirects[:2], f"… {len(reply.redirects) - 4} more", *reply.redirects[-2:]]
    reply.tried = [clip(t, 200) for t in reply.tried]
    reply.error, reply.url, reply.title = clip(reply.error, 1500), clip(reply.url, 500), clip(reply.title, 200)
    reply.notes.append("cookies_set, tokens, redirects, tried and the error cut to fit the reply")


def _fit(reply):
    """`reply` cut to REPLY_MAX_CHARS as json, the most a reply is (server.py
    declares it). the fields beside the body are capped where they are made,
    but together they can still be much, and json writes a control
    character as six (60,000 of them made a reply of 360,000 characters,
    2026-11-24): past the limit the envelope is cut to ENVELOPE_CHARS first,
    then the body to what is left, each cut noted."""
    try:
        size = _size(reply)
    except Exception:  # noqa: BLE001 - pydantic's refusal of a string (a lone surrogate): every string is cleaned
        _sanitize(reply)
        size = _size(reply)
    if size <= REPLY_MAX_CHARS:
        return
    text, value = reply.text, reply.json
    reply.text, reply.json = "", None
    for cut in (_cut_notes, _cut_forms, _cut_headers, _cut_rest):
        if _size(reply) <= ENVELOPE_CHARS:
            break
        cut(reply)
    reply.text, reply.json = text, value
    if _size(reply) <= REPLY_MAX_CHARS:
        return
    room = REPLY_MAX_CHARS - 500  # for the note this adds
    if text:
        lo, hi = 0, len(text)
        while lo < hi:
            mid = (lo + hi + 1) // 2
            reply.text = text[:mid]
            if _size(reply) <= room:
                lo = mid
            else:
                hi = mid - 1
        reply.text, reply.truncated = text[:lo], True
        if reply._page_start is not None:
            reply.next_offset = reply._page_start + lo
        reply.notes.append(f"the text is cut to {lo:,} of these {len(text):,} characters to fit the reply "
                           f"({REPLY_MAX_CHARS:,} characters of json, which writes a control character as six and a "
                           f"quote as two)" + (f"; offset={reply.next_offset} reads on" if reply._page_start is not None
                                               else ""))
    elif value is not None:
        reply.json = None
        room_json = room - _size(reply)
        for chars in (room_json, room_json // 2, room_json // 4, MIN_CHARS):
            shaped, _, _ = shape(value, max(MIN_CHARS, chars), None)
            if shaped is None:
                continue
            reply.json = shaped
            if _size(reply) <= room:
                reply.truncated = True
                reply.notes.append("the json is trimmed further to fit the reply (REPLY_MAX_CHARS); json_path picks "
                                   "a part")
                return
        reply.json = None
        reply.truncated = True
        reply.notes.append("the json does not fit the reply even trimmed: json_path picks a part (response_id "
                           "reads the answer again)")


# -- the tool ------------------------------------------------------------------------------

async def http_request(rt, url, method: str | None = "GET", headers=None, params=None, body=None, json=None,
                       form=None, profile=None, session: str | None = "request", warmup=False, follow_redirects=True,
                       max_chars=DEFAULT_CHARS, offset=0, fresh_session=False, as_="auto", find=None,
                       json_path=None, cookies=None, response_id=None, capture_values=None, storage_state=None):
    """one http request as an HttpReply; never raises.

    `method` GET, POST, PUT, PATCH, DELETE, HEAD or OPTIONS. `headers` an
    object of name: value (null keeps a header from being sent); a value
    may hold {cookie:NAME}, filled from the session's jar when the request
    goes out (a csrf cookie echoed as X-CSRFToken), never shown. `params`
    is added to the url's query (a list repeats a name, an object goes as
    json). at most one body: `body` (text), `json` (any json value) or `form`
    (an object, sent urlencoded). `cookies` (name: value) go into the
    session's jar for the url's host before the request.

    `session` names the cookie jar, which lives on between calls (and
    processes); `fresh_session` empties it first. `profile` forces one
    browser fingerprint; without it a GET that meets a wall is sent again
    under the other profiles, and the one that got through is used first for
    the session's next requests. `warmup` opens the site's front page first,
    as a person arrives (at most once per session and host in
    WARM_UP_EVERY_S). `follow_redirects` false returns a redirect as it is.

    the body: `as_` "auto" (json as json, a page as its visible text with its
    title, forms and meta tokens, anything else as text), "text", "html" (the
    raw source) or "json" (parsed whatever the content type says). `find` a
    regex: only the places of the raw body that match, with some context.
    `json_path` (data.items[0].name, items[2:5], items[*].id) picks a part of
    a json answer. `max_chars` is the most body text or json shown, `offset`
    where text starts. `response_id` from an earlier reply reads that answer
    again (with other offset, as_, find, json_path, max_chars) without
    sending anything; the other arguments are then not used.
    `capture_values` gives a {withheld:NAME} its value for this call alone
    (_withheld_for): inspect_tool.replay passes a capture's, read from disk.
    `storage_state` is the path of a playwright storage state file in the
    data folder's logins/ (a relative one is taken there) or listed in
    LOGIN_FILES, the caller's own logins: its cookies go into every jar of the
    session (after `fresh_session`), which must be one of its own and keeps
    them in memory alone from then on; its localStorage is not imported
    (_load_login, _import_login)."""
    # a login call's tracebacks keep no url query in weltsuche.log (_login_record)
    in_login = _IN_LOGIN_CALL.set(False)
    try:
        started = time.monotonic()
        reply = HttpReply(url=clip(str(url or "").strip(), URL_CHARS), method=clip(str(method or "GET").strip().upper(), 20))
        stage = ["preparing the request"]
        deadline = float(rt.config.FETCH_DEADLINE_S)
        filled = _Filled()
        try:
            async with asyncio.timeout(deadline):
                await _run(rt, reply, stage, url, method, headers, params, body, json, form, profile, session, warmup,
                           follow_redirects, max_chars, offset, fresh_session, as_, find, json_path, cookies,
                           response_id, filled, capture_values, storage_state)
        except TimeoutError:
            reply.error = (f"timeout: no answer within {deadline:.0f}s (FETCH_DEADLINE_S) while {clip(stage[0])}; "
                           f"worth one retry")
        except Exception as e:  # the reply names the failure; the log keeps the traceback
            # masked: reply.url is the url as it went out, withheld values and all,
            # which net._short blanks only under a secret's name (review 2026-11-27)
            log.exception("request: %s %s", reply.method, _logged(_masked_text(reply.url, filled), reply._login))
            reply.error = net.bug(e)
        # whatever path the call took: no withheld value reaches the reply
        await _mask_reply(reply, filled)
        try:
            _fit(reply)
        except Exception:  # the reply goes out as it is; the log says why it could not be cut
            log.exception("request: fitting the reply of %s %s", reply.method, _logged(reply.url, reply._login))
        reply.timing_ms = int((time.monotonic() - started) * 1000)
        if reply.error or (reply.status or 0) >= 400:
            reply.next = nextcalls.for_http(reply, method=reply.method, warmup=bool(warmup),
                                            private=fetch_mod.private_url(reply.url))
        error = _log_text(reply.error, reply._login)[:120]
        log.info("request: %s %s -> %s in %dms%s", reply.method, _logged(reply.url, reply._login),
                 reply.status if reply.status is not None else "no answer", reply.timing_ms,
                 f" ({error})" if error else "")
        return reply
    finally:
        _IN_LOGIN_CALL.reset(in_login)


# a url's query where an error names a url
_QUERY = re.compile(r"\?[^\s'\"()]*")
# whether the call under way sends through a session that holds a login (_run sets it)
_IN_LOGIN_CALL = contextvars.ContextVar("weltsuche_request_in_login_call", default=False)
_plain_record = logging.getLogRecordFactory()


def _login_record(*args, **kwargs):
    """a log record, whose traceback, in a call through a session that holds
    a login, names its urls without their query, as _log_text writes an
    error: an internal fault's traceback held them whole (2026-11-30). a
    record factory, not a filter: a logger's filter misses its children's
    records, and a handler's is app.py's to add."""
    record = _plain_record(*args, **kwargs)
    if record.exc_info and _IN_LOGIN_CALL.get():
        record.exc_text = _log_text(logging.Formatter().formatException(record.exc_info), True)
    return record


logging.setLogRecordFactory(_login_record)


def _unmasked(reply, asked, filled):
    """`reply` of a call refused before it was sent or shown, made one that
    needs no mask: its url the one `asked`, before withheld values filled
    it, and no profile's try. `filled` is emptied, so http_request masks
    nothing: a mask over values past MASK_MAX_SECRETS or MASK_MAX_ESCAPES
    compiled their patterns all the same, 4.3 s for a call it refused
    (measured 2026-11-29)."""
    reply.url, reply.tried = asked, []
    filled.clear()


def _logged(url, login):
    """`url` for weltsuche.log (net._short); without its query in a session
    that holds a login, where an echo of the login the mask missed would
    stand (review 2026-11-29)."""
    return net._short(url.split("?", 1)[0] if login else url)


def _log_text(text, login):
    """an error's text for weltsuche.log: in a session that holds a login,
    the urls in it without their query, as _logged writes a url."""
    return _QUERY.sub("?…", text) if login else text


async def _run(rt, reply, stage, url, method, headers, params, body, json_value, form, profile, session, warmup,
               follow, max_chars, offset, fresh_session, view, find, json_path, cookies, response_id, filled,
               capture_values, storage_state):
    notes = reply.notes
    asked = reply.url  # the url as the caller wrote it, a {withheld:NAME} in it not filled in
    try:
        max_chars, offset, view = _bounds(max_chars, offset, view, notes)
        find, find_note = _finder(find)
        path_text = "" if json_path is None else str(json_path).strip()
        steps = parse_path(path_text) if path_text else None
    except (_Refused, PathError) as e:
        reply.error = f"not sent: {e}"
        return
    if find_note:
        notes.append(find_note)
    if response_id:
        stage[0] = "reading a kept answer"
        await _reread(rt, reply, str(response_id).strip(), view, max_chars, offset, find, steps, path_text, filled)
        if storage_state is not None:
            notes.append("storage_state not read: response_id reads a kept answer and sends nothing")
        return
    # a lone surrogate (a "\ud800" escape in the tool call's json) has no
    # utf-8: a body, form or param holding one ended the call as an internal
    # UnicodeEncodeError (2026-11-24). it goes out as U+FFFD, as a browser
    # writes it
    url, headers, params, body, json_value, form, cookies = (
        scrub(x) for x in (url, headers, params, body, json_value, form, cookies))
    try:
        method = _method(method)
        session = _session(session)
        if storage_state is not None and not rt.config.LOGIN_IMPORT:
            raise _Refused("storage_state is off: LOGIN_IMPORT = True in the data folder's config.py turns it on, "
                           "for a login file of your own (config.example.py says what a login session may do)")
        if storage_state is not None and session == "request":
            # every plain call's jar: a hostile page's url, or a redirect, got the
            # logged-in page into a reply (review 2026-11-29)
            raise _Refused("storage_state needs session, a jar of the login's own: the default one (request) is "
                           "every plain call's")
        profile = _profile(profile)
        # withheld values are kept per origin: by host, one captured over https
        # went out over plain http and to the host's other ports (review 2026-11-27)
        home = _origin_of(_target(url, None))
        values = _withheld_for(rt, session, home, capture_values)
        url, params, body, json_value, form = (_filled(values, session, home, v, filled, where) for v, where in (
            (url, "the url"), (params, "params"), (body, "body"), (json_value, "json"), (form, "form")))
        in_url_or_body = bool(filled)
        held_headers = {k for k, v in headers.items() if isinstance(v, str) and "{withheld:" in v} \
            if isinstance(headers, dict) else set()
        headers = _filled(values, session, home, headers, filled, "a header")
        target = _target(url, params)
        if filled and _origin_of(target) != home:
            raise _Refused("a withheld value may fill the query, never the scheme, host or port")
        caller, header_notes = _caller_headers(headers)
        data, ctype = _payload(method, body, json_value, form)
        jar_cookies = _cookie_args(cookies)
        host_header = next((v for k, v in caller.items() if k.lower() == "host" and v), None)
        if host_header:
            await _vet_host(host_header)
        # read last, once every other argument passed: nothing is opened for a call refused anyway
        login = None if storage_state is None else await asyncio.to_thread(
            _load_login, storage_state, os.path.join(rt.http.data_dir, LOGINS_FOLDER), list(rt.config.LOGIN_FILES))
    except _Refused as e:
        reply.error = str(e) if str(e).startswith("refused:") else f"not sent: {e}"
        return
    reply.method, reply.url, reply.session = method, target, session
    notes.extend(header_notes)
    base = jar_name(session)
    host = (urlsplit(target).hostname or "").lower()
    max_bytes = min(MAX_BYTES, int(rt.config.FETCH_MAX_BYTES))

    if login is not None:
        try:
            _login_room(rt, base)
            if _state(rt).sending[base]:
                # one of its calls, vetted without a login, went out with the login's cookies (review 2026-12-01)
                raise _Refused(f"session {session!r} has {_count(_state(rt).sending[base], 'call')} out: a login goes "
                               f"into a session with none out; retry once they are answered")
        except _Refused as e:
            reply.error = f"not sent: {e}"
            return
    if fresh_session:
        stage[0] = "emptying the session's cookie jars"
        removed = await _drop_jars(rt, base, profile)
        notes.append(f"fresh session: the cookie jars of {session!r} were emptied ({removed} cookie files removed)")
    if login is not None:
        stage[0] = "putting the storage_state's cookies into the session's jars"
        try:
            await _import_login(rt, base, profile, login)
        except net.JarBusy as e:
            reply.error = f"not sent: {e}"
            return
        notes.extend(_login_notes(session, login, rt.http.logins.get(rt.http.session_name(base, profile), ())))
    body_kind = "body" if body is not None else "json" if json_value is not None else "form" if form is not None else ""
    mode = _mode(method, caller, body_kind)
    notes.append(_MODE_NOTE[mode])
    rotate = profile is None and method in SAFE_METHODS
    candidates = _candidates(rt, profile, base)
    if not rotate:
        candidates = candidates[:1]
    front = _origin_of(target) + "/"
    warm = bool(warmup) and front != target
    if warmup and not warm:
        notes.append("no warm-up: the url is the site's front page itself")

    ex, wall, used, login_of = None, "", candidates[0], None
    for i, p in enumerate(candidates):
        used = p
        sname = rt.http.session_name(base, p)
        login = sname in _state(rt).logins
        if login:
            _IN_LOGIN_CALL.set(True)
        _state(rt).jars.setdefault(base, set()).add(sname)
        if jar_cookies:
            stage[0] = f"putting cookies into the jar of {sname}"
            secure = target.startswith("https:")
            await rt.http.import_cookies(sname, [{"name": k, "value": v, "domain": host, "path": "/", "secure": secure}
                                                 for k, v in jar_cookies.items()])
        if warm and login:
            if i == 0:
                notes.append("no warm-up: a session that holds a login (storage_state) warms up nowhere")
        elif warm:
            stage[0] = f"warming up on {front} as {p}"
            try:
                ok = await rt.http.warm_up(base, target, "en", impersonate=p)
            except net.Resting as e:
                ok, why = False, str(e)
            except Exception as e:  # noqa: BLE001 - a warm-up is a courtesy: its failure is named and the request goes on
                log.warning("request: warm-up on %s as %s failed: %s: %s", front, p, type(e).__name__, e)
                ok, why = False, f"{type(e).__name__}: {clip(e)}"
            else:
                why = "" if ok else "a wall, an error status or a network fault (weltsuche.log names it)"
            held = _held(rt, sname, host)
            notes.append(f"warm-up on {front} as {p}: " + (
                "done (now or within WARM_UP_EVERY_S)" if ok else f"no good answer: {why}; the request went on without it")
                + (f"; the jar holds cookies for {host}: {_names(held)}" if held else ""))
        # counted out before its login is read: one counted only once vetted let a login in while it
        # awaited its cookie refs (review 2026-12-01)
        with _sending(rt, base):
            try:
                # before anything goes out: what the call's site can echo of the login, and the room to check it all
                login_of = _login_of(rt, sname)
                if login_of is not None:
                    _login_headers(caller)
                    _login_method(rt, method)
                    _login_refs(caller, login_of)
                # after the warm-up, whose cookies may be the ones named
                sent, bound = await _fill_cookie_refs(rt, sname, host, target.startswith("https:"), caller, filled)
                _hold_login(login_of, {net._site_of(host)}, filled)
                await _ready_mask(filled)
            except _Refused as e:
                reply.profile, reply.error = p, f"not sent: {e}"
                _unmasked(reply, asked, filled)
                return
            # headers that carry a withheld value stay with its host, as cookie-filled ones do
            bound |= {str(k).strip().lower() for k in held_headers}
            stage[0] = f"{method} {target} as {p}"

            async def again(next_url, last, p=p, bound=bound):
                # the request as it last went out, to the page a toll leads to: a
                # POST a redirect turned into a GET stays a GET (asking a toll's
                # page again sent the POST with its body to the page the POST
                # had redirected to, 2026-11-24), and what belongs to the last
                # origin stays there (_carry)
                carried, gone = _carry(last.caller, last.url, next_url, net.CROSS_ORIGIN_DROPS | bound)
                nxt = await _exchange(rt, base, p, last.method, next_url, carried, last.data, last.ctype, mode,
                                      follow, False, max_bytes, bound, via=" (a toll's page led there)",
                                      withheld=in_url_or_body, jar=last.jar)
                if gone:
                    nxt.notes.insert(0, f"not carried on to {clip(_host_of(next_url), NAME_CHARS)}: "
                                        f"{', '.join(gone)} (meant for {_host_of(last.url)})")
                return nxt

            # the first try is spaced even after a warm-up: the warm-up loads the
            # front page in the session's own bucket, so the host's bucket has
            # not seen it, and with spacing off every call after the first warm-up
            # (warm within WARM_UP_EVERY_S, so no load at all) went out in a
            # burst (2026-11-24)
            ex = await _exchange(rt, base, p, method, target, sent, data, ctype, mode, follow, i == 0, max_bytes,
                                 bound, withheld=in_url_or_body, jar=None if login_of is None else login_of[1])
            ex = await _pay_tolls(rt, base, p, ex, again, filled, withheld=in_url_or_body)
        wall = _wall(ex)
        if i + 1 < len(candidates) and (wall or (ex.resp is None and ex.kind in _PROFILE_FAULTS)):
            # masked before it is cut, part of a login's value standing in it (review 2026-11-29)
            reply.tried.append(clip(_masked_text(f"{p}: " + (f"a wall ({wall})" if wall else ex.error), filled), 500))
            # masked: net._short blanks a withheld value only under a secret's name (review 2026-11-27)
            log.info("request: %s %s met %s as %s, trying %s", method, _logged(_masked_text(target, filled), login),
                     wall or ex.kind, p, candidates[i + 1])
            continue
        break

    ex = cast(_Exchange, ex)  # the loop ran: _candidates names one profile at least
    reply._login = login_of is not None
    try:
        # the login's values as the answers left them: renewed in the very answer that echoes them,
        # also once a fresh_session meanwhile ended the login (_login_of)
        _hold_login(login_of, _sites_of(ex), filled)
        if login_of is not None:
            await _keep_secrets(login_of, ex, filled)
        await _ready_mask(filled)
    except _Refused as e:
        reply.profile, reply.error = used, f"not shown: {e}"
        _unmasked(reply, asked, filled)
        return
    # masked before they are cut: a cut one showed part of a login's value (review 2026-11-29)
    reply.profile, reply.method, reply.url = used, ex.method, clip(_masked_text(ex.url, filled), URL_CHARS)
    reply.redirects = [_hop_line(h, filled) for h in ex.hops]
    notes.extend(ex.notes)
    if ex.resp is None:
        reply.error = ex.error
        return
    if not wall:
        _state(rt).sticky[base] = used
    resp = ex.resp
    reply.status = resp.status_code
    reply.headers, header_notes = _response_headers(resp, filled)
    notes.extend(header_notes)
    content_type = resp.headers.get("content-type") or ""
    reply.content_type = clip(content_type, 200)
    names = _unique(ex.cookies)
    reply.cookies_set = names[:MAX_COOKIES_SHOWN]
    if len(names) > MAX_COOKIES_SHOWN:
        notes.append(f"{len(names) - MAX_COOKIES_SHOWN} more cookies set, not listed (the session's jar keeps them)")
    reply.size = len(ex.body)
    if ex.cut:
        notes.append(ex.cut)
    location = (resp.headers.get("location") or "").strip()
    if resp.status_code in net.REDIRECTS and location and not follow:
        notes.append(f"redirect not followed (follow_redirects is off): to "
                     f"{clip(_masked_text(_join_url(ex.url, location), filled), URL_CHARS)}")
    held = _held(rt, rt.http.session_name(base, used), host)
    if held:
        notes.append(f"the session's jar holds cookies for {host}: {_names(held)}")

    stage[0] = "reading the answer"
    if ex.cut or resp.status_code == 206:
        # a body cut short, or a part of one: a value it begins or ends inside of (review 2026-11-30)
        ex.body = _masked_edges(ex.body, filled, head=resp.status_code == 206)
    # an answer that echoes a withheld value or a cookie sent by its name
    # (an api's own request log) says its name instead, in each spelling
    # _spelled matches: _classify masks its text once it is decoded
    out, kind, raw = await _render(_classify, (ex.body, content_type, filled), ex.url, view, max_chars, offset, find,
                                   steps, path_text, filled)
    _fill(reply, out)
    if kind == "empty" and not ex.error:
        notes.append("HEAD: the headers only" if method == "HEAD" else "the body is empty")

    if ex.error:
        reply.error = ex.error
    elif reply.error:
        pass  # the answer came, but reading it ran out of time (_render says so)
    elif wall:
        every = f"under every profile tried ({', '.join([*(t.split(':', 1)[0] for t in reply.tried), used])})" \
            if reply.tried else f"as {used}"
        reply.error = (f"blocked: a bot wall ({clip(_masked_text(wall, filled), 300)}), http {resp.status_code}, "
                       f"{every}; its page follows. "
                       f"warmup=true, another profile, or fetch (a real browser, the archives) may get past it")
    elif resp.status_code >= 400:
        reply.error = _status_error(resp, _excerpt(reply), filled)
    # fitted before the keeping: a body cut only to fit the reply (json's
    # escapes) is kept too, so its next_offset reads on without sending the
    # request again. masked first: the kept answer's url and headers too
    await _mask_reply(reply, filled)
    _fit(reply)
    if not reply.error and kind in ("json", "html", "text") and (reply.truncated or kind == "html" or find or steps):
        reply.response_id = _keep(rt, reply, kind, raw, filled)
        notes.append(f"response_id {reply.response_id} reads this answer again (offset, as_, find, json_path) "
                     f"without sending the request; kept {KEEP_S // 60} minutes")
