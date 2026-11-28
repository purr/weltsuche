"""tolls: the interstitials between a client and a page that a browser gets
past on its own, without a person, answered here the same way. anubis's
proof of work lives in anubis.py and is dispatched from here; this module
holds the others:

- akamai bot manager's `bm-verify` interstitial (amazon eu, many
  retailers): a small sum the page's script works out and posts to
  /_sec/verify, then the page again
- amazon's "continue shopping" / "weiter shoppen" page: a form with hidden
  fields and no puzzle, whose submit sets the session's cookies. the image
  captcha variant is not solved: Blocked("amazon image captcha")
- javascript cookie walls: `document.cookie = "..."; location.reload()`,
  and the slowAES "__test" wall of free web hosts, where the cookie is an
  aes-128-cbc decryption the page asks the browser to do
- a short page whose meta refresh (the tag, or a Refresh header) or plain
  javascript redirect points to the real page
- a page that submits its one form of hidden fields as it loads (airbnb's
  hand-over to its regional host), to a host of the same site only
- google's consent page (consent.google.com), which an EU exit ip gets in
  front of google flights and other google pages: its "reject all" form is
  sent as a press of that button would send it, and the page it redirects
  back to is loaded; the SOCS cookie the answer sets stays in the session
- aws waf's javascript challenge is named but not paid: it wants a browser
  that runs aws's script; the browser route can, and the cookies a browser
  earns go into a session with net.Http.import_cookies
- so is ruishu's, an http 412 whose script builds the cookie its reload
  must carry (chinese government sites)

no javascript runs. the few expressions these pages compute (integers,
+ - *, Number("..."+"..."), parseInt, string concatenation, JSON.stringify,
the slowAES helpers) go through a small evaluator that refuses everything
else; a page it cannot read is reported as a block naming what was missing,
never guessed at.

interface (net.Http.request pays tolls this way for every engine and api
request; fetch._load_once is meant to do the same for page loads):

    detect(status, url, html) -> kind or None
    await pay(http, session, url, html, lang, kind, bucket=None) -> next url or None

`pay` answers the toll through the session `session` (so the cookies it earns
stay with the client that asked) and returns the url to load next (None:
the same request again). when a toll cannot be paid it raises net.Blocked
naming why; a next url off the public web raises net.UnsafeUrl.
"""

import asyncio
import bisect
import html as html_mod
import json
import logging
import random
import re
import time
from http.cookiejar import http2time
from urllib.parse import quote, urlencode, urljoin, urlsplit, urlunsplit

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from selectolax.parser import HTMLParser

from . import anubis, browser, net

log = logging.getLogger("weltsuche.tolls")

ANUBIS = "anubis"
AWS_WAF = "aws_waf"
RUISHU = "ruishu"
AKAMAI = "akamai_bm_verify"
AMAZON = "amazon_continue"
JS_COOKIE = "js_cookie"
META_REFRESH = "meta_refresh"
JS_REDIRECT = "js_redirect"
AUTO_FORM = "auto_form"
GOOGLE_CONSENT = "google_consent"

#: every kind detect() names, in the order it looks for them
KINDS = (ANUBIS, GOOGLE_CONSENT, AWS_WAF, RUISHU, AKAMAI, AMAZON, JS_COOKIE, META_REFRESH, JS_REDIRECT, AUTO_FORM)

#: kinds paid with something the server checks (a proof, a form, a cookie):
#: one that is back right after its payment means the payment was refused.
#: the redirect kinds, the self-submitting form among them, are only
#: followed, so the same kind again is another hop, and a block only when it
#: leads back to a page already seen
PAID = frozenset((ANUBIS, GOOGLE_CONSENT, AKAMAI, AMAZON, JS_COOKIE))

_NAMES = {
    ANUBIS: "anubis proof-of-work page",
    GOOGLE_CONSENT: "google consent page",
    AWS_WAF: "aws waf javascript challenge",
    RUISHU: "ruishu javascript challenge",
    AKAMAI: "akamai bm-verify interstitial",
    AMAZON: "amazon 'continue shopping' page",
    JS_COOKIE: "javascript cookie wall",
    META_REFRESH: "meta refresh page",
    JS_REDIRECT: "javascript redirect page",
    AUTO_FORM: "self-submitting form page",
}

# detect() reads this much of a page for markers: every toll page seen so
# far fits in it (bm-verify about 2 kb, aws waf 2 kb, amazon's button page
# and anubis's about 4 to 8 kb, a redirect page under 1 kb; 2026-11-24)
HEAD_CHARS = 20000
# a page longer than this is no toll (anubis aside, which is told by its own
# script tag at any length): a results page or an article is far longer
MAX_CHARS = 64000
# the walls told by their shape rather than a vendor marker (cookie
# setters, refreshes, redirects) are small pages, and are only looked for
# in pages up to this long
SMALL_CHARS = 32000
# ... whose visible text is at most this long. a page with a refresh meta
# and a real article (yahoo's results carry a <noscript> refresh, docs
# sites an auto-reload) is a page, not a toll
MAX_VISIBLE_CHARS = 600
# a javascript redirect counts only in an inline script this short: a long
# script that navigates somewhere (a single-page app's router, a frame
# buster) is an application, not a redirect page
MAX_SCRIPT_CHARS = 4000
# ... and a cookie wall only in scripts this short: the slowAES wall's
# inline script is about 1 kb with its helpers, a literal cookie setter a
# line; an app's inline bundle that also sets a cookie is no wall
MAX_COOKIE_SCRIPT_CHARS = 8000

# statuses a cookie wall answers with: 200, ncbi's 203, and the 401, 403,
# 429 and 503 of anti-ddos front ends that set a cookie by script
_COOKIE_STATUSES = frozenset((*range(200, 300), 401, 403, 429, 503))

# a person reads the "continue shopping" page before pressing its button;
# akamai's script posts as soon as it runs (seconds, min and max)
CLICK_PAUSE_S = (0.8, 2.2)
SCRIPT_PAUSE_S = (0.15, 0.5)


def describe(kind):
    """a toll's kind in words, for a reply."""
    return _NAMES.get(kind, str(kind))


# -- reading a page ---------------------------------------------------------

_HIDDEN = re.compile(r"<(script|style|noscript|template|title|svg)\b[^>]*>.*?</\1\s*>|<!--.*?-->", re.I | re.S)
_TAG = re.compile(r"<[^>]*>")
_SPACE = re.compile(r"\s+")
_SCRIPT = re.compile(r"<script\b([^>]*)>(.*?)</script\s*>", re.I | re.S)
_UNSEEN = re.compile(r"<noscript\b[^>]*>.*?</noscript\s*>|<!--.*?-->|<script\b[^>]*>.*?</script\s*>", re.I | re.S)
_META = re.compile(r"<meta\b[^>]*>", re.I)
_ATTR = re.compile(r"""([^\s"'<>/=]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'>]+)))?""")
_TAG_NAME = re.compile(r"<\s*[\w:-]+")
_JS_TYPES = ("", "text/javascript", "application/javascript", "application/x-javascript", "text/ecmascript",
             "application/ecmascript", "module")


def visible_text(html):
    """the text a page shows, roughly: without tags, scripts, styles,
    <noscript> (a browser that runs scripts never shows it) and comments.
    cheap enough for every small page."""
    text = _TAG.sub(" ", _HIDDEN.sub(" ", html))
    return _SPACE.sub(" ", html_mod.unescape(text)).strip()


def _attrs(tag):
    """the attributes of one start tag: names lower-cased, values unescaped,
    the first of a repeated name kept (as a browser keeps it)."""
    out = {}
    m = _TAG_NAME.match(tag)
    body = tag[m.end() if m else 1:].rstrip(">").rstrip("/")
    for a in _ATTR.finditer(body):
        value = next((g for g in a.group(2, 3, 4) if g is not None), "")
        out.setdefault(a.group(1).lower(), html_mod.unescape(value))
    return out


def _scripts(html):
    """the bodies of the page's inline javascript, in page order. a script
    of another type (json data, a template, anubis's `type="ignore"`
    honeypot link) is no code."""
    out = []
    for m in _SCRIPT.finditer(html):
        attrs = _attrs(f"<script {m.group(1)}>")
        if "src" in attrs or attrs.get("type", "").strip().lower() not in _JS_TYPES:
            continue
        out.append(m.group(2))
    return out


def _page_key(url):
    """a url as the page it names: scheme and host lower-cased, no fragment,
    an empty path as "/"."""
    p = urlsplit(url)
    return p.scheme.lower(), p.netloc.lower(), p.path or "/", p.query


def same_page(a, b):
    return _page_key(a) == _page_key(b)


def _origin(url):
    p = urlsplit(url)
    return f"{p.scheme}://{p.netloc}"


_REFRESH = re.compile(r"\s*(\d*(?:\.\d*)?)\s*(?:[;,]\s*(?:url\s*=\s*)?(.*))?", re.I | re.S)


def _refresh_content(content):
    """(delay, target) of a refresh's content ("5; url=/x", "0;URL='x'",
    "3"), or None when it cannot be read. the target is "" for a plain
    reload."""
    m = _REFRESH.fullmatch(content or "")
    if not m:
        return None
    try:
        delay = float(m.group(1)) if m.group(1) not in ("", ".") else 0.0
    except ValueError:
        return None
    target = (m.group(2) or "").strip()
    if target[:1] in ("'", '"'):
        quote_char = target[0]
        target = target[1:]
        end = target.find(quote_char)
        target = target[:end] if end >= 0 else target
    return delay, target.strip()


def _join(base, ref):
    """`ref` resolved against `base` when it is an http(s) url, else None,
    also when urllib cannot read it: a refresh to "http://[x" raised
    ValueError inside detect(), which every response passes (2026-11-24)."""
    try:
        target = urljoin(base, ref)
        return target if urlsplit(target).scheme in ("http", "https") else None
    except ValueError:
        return None


def refresh_target(html, url):
    """(delay seconds, absolute target) of the page's meta refresh, or None.
    a refresh inside <noscript> does not count (a browser that runs scripts
    never sees it: google's results page has one to its "enable javascript"
    page), nor one inside a comment or a script, one that only reloads the
    page, or one to a scheme other than http(s)."""
    page = _UNSEEN.sub(" ", html[:MAX_CHARS])
    for tag in _META.findall(page):
        attrs = _attrs(tag)
        if attrs.get("http-equiv", "").strip().lower() != "refresh":
            continue
        parsed = _refresh_content(attrs.get("content", ""))
        if parsed is None or not parsed[1]:
            continue
        target = _join(url, parsed[1])
        if target and not same_page(target, url):
            return parsed[0], target
    return None


def with_refresh(html, header):
    """`html` with a Refresh response header written in front as the meta tag
    it stands for (a browser treats the two alike; anubis's no-javascript
    challenge sends either, at random)."""
    if not header:
        return html
    return f'<meta http-equiv="refresh" content="{html_mod.escape(header, quote=True)}">' + html


_COOKIE_SET = re.compile(r"(?<![\w$.])(?:window\s*\.\s*)?document\s*\.\s*cookie\s*=(?!=)")
_RELOAD = re.compile(r"(?<![\w$.])(?:(?:window|document|top|self)\s*\.\s*)?location\s*\.\s*reload\s*\(")
_NAVIGATE = re.compile(
    r"(?<![\w$.])(?:(?:window|document|top|self|parent)\s*\.\s*)?location"
    r"(?:\s*\.\s*href\s*=(?!=)|\s*=(?!=)|\s*\.\s*(?:replace|assign)\s*\()")


def _cookie_page(html):
    """whether the page's inline script sets a cookie and then moves on (a
    reload or a redirect): the shape of every javascript cookie wall."""
    scripts = [s for s in _scripts(html) if len(s) <= MAX_COOKIE_SCRIPT_CHARS]
    code = "\n".join(scripts)
    return bool(_COOKIE_SET.search(code)) and bool(_NAVIGATE.search(code) or _RELOAD.search(code))


def _navigation(code, script, url):
    """the absolute url the script sends the browser to, or None when it
    reloads the page or names its target by something the evaluator cannot
    work out (`location.href = location.href`: a reload too)."""
    for m in _NAVIGATE.finditer(code):
        try:
            value, _ = script.expr_at(m.end())
        except _Unsupported:
            continue
        if isinstance(value, str) and value.strip():
            target = _join(url, value.strip())
            if target:
                return target
    return None


def js_target(html, url):
    """the page a short inline script sends the browser to at once
    (`location.href = "..."`, `location.replace("...")`), or None."""
    for body in _scripts(html):
        if len(body) > MAX_SCRIPT_CHARS or not _NAVIGATE.search(body):
            continue
        target = _navigation(body, _Script(body), url)
        if target and not same_page(target, url):
            return target
    return None


# a page whose one job is to submit a form as it loads: airbnb.com answers a
# german accept-language with "weiterleitung auf de.airbnb.com", <body
# onload="document.forms[0].submit()"> and a post of two hidden fields to
# de.airbnb.com/v2/domain_switch/handoff (838 bytes, 2026-11-24). read as a
# page it was "no results", and the room behind it "gone"
_SUBMIT = re.compile(r"\.submit\s*\(\s*\)")
# [^<>], not [^>]: each "<body" then reads only up to the next tag, where
# "<body <body ..." made every one read to the end (3.4 s for 30 kB on the
# event loop, review 2026-11-25)
_ONLOAD = re.compile(r"""<body\b[^<>]*?\bonload\s*=\s*(?:"[^"]*\.submit\s*\(\s*\)|'[^']*\.submit\s*\(\s*\))""", re.I)
_BUTTONS = ("submit", "button", "image", "reset")


def auto_form(url, html):
    """(method, absolute action, fields) of the form a page submits by
    itself as it loads (its body's onload, or a short inline script, calls
    submit()), or None. only a page with one form whose fields are all
    hidden: a field a person fills in makes it no hand-over."""
    if not (_ONLOAD.search(html[:MAX_CHARS])
            or any(len(s) <= MAX_SCRIPT_CHARS and _SUBMIT.search(s) for s in _scripts(html))):
        return None
    forms = HTMLParser(html).css("form")
    if len(forms) != 1:
        return None
    fields = []
    for node in forms[0].css("input, select, textarea"):
        a = node.attributes
        kind = (a.get("type") or "text").strip().lower() if node.tag == "input" else node.tag
        if kind in _BUTTONS:
            continue
        if kind != "hidden":
            return None
        if a.get("name") and "disabled" not in a:
            fields.append((a["name"], a.get("value") or ""))
    action = _join(url, (forms[0].attributes.get("action") or "").strip())
    if action is None:
        return None
    method = (forms[0].attributes.get("method") or "get").strip().upper()
    return (method if method in ("GET", "POST") else "GET"), action, fields


# google's consent page, as an EU exit ip got it in front of
# www.google.com/travel/flights (2026-11-28), comes in two forms. /m: about
# 650 kb of inline script, then a "reject all" and an "accept all" form,
# twice each, every one posting its hidden fields to
# https://consent.google.com/save; "reject all" is the one with set_eom=true,
# "accept all" sends set_eom=false, set_sc and set_aps. /c/o (877 kb, one
# session got it on every visit): a javascript app without a form, whose
# <noscript> refresh sends a browser without javascript to /ml instead
def _consent_host(url):
    host = (urlsplit(url).hostname or "").lower()
    return host.startswith("consent.google.") and host == "consent." + browser.site_of(url)


def google_consent_form(url, html):
    """(absolute action, fields) of the "reject all" form on google's
    consent page (consent.google.com, or the consent host of a country's
    google), or None for any other page. it is the answer that needs no
    account and agrees to the least; google answers it with a redirect back
    to the page asked for and a SOCS cookie for its site (seen 2026-11-27)."""
    if not _consent_host(url):
        return None
    for form in HTMLParser(html).css("form"):
        if (form.attributes.get("method") or "").strip().lower() != "post":
            continue
        action = _join(url, (form.attributes.get("action") or "").strip())
        fields = [(a["name"], a.get("value") or "") for a in (node.attributes for node in form.css("input"))
                  if a.get("name") and (a.get("type") or "").strip().lower() == "hidden" and "disabled" not in a]
        if action and urlsplit(action).path == "/save" and ("set_eom", "true") in fields:
            return action, fields
    return None


_NOSCRIPT = re.compile(r"<noscript\b[^>]*>(.*?)</noscript\s*>", re.I | re.S)


def google_consent_fallback(url, html):
    """where google's consent page sends a browser without javascript: the
    target of a refresh inside its <noscript>, on the same consent host, or
    None. this client is such a browser, so the javascript form of the page
    is answered there (refresh_target leaves <noscript> out on purpose)."""
    if not _consent_host(url):
        return None
    for block in _NOSCRIPT.findall(html):
        # refresh_target, which skips a refresh inside a comment or a script of the block
        found = refresh_target(block, url)
        if found and urlsplit(found[1]).hostname == urlsplit(url).hostname:
            return found[1]
    return None


def detect(status, url, html):
    """the kind of toll this answer is, or None for a real page (or one no
    toll explains). pure and cheap enough for every response: vendor markers
    are looked for in the first HEAD_CHARS only, and the shape of a wall
    (visible text, scripts, refresh) only in pages under SMALL_CHARS. google's
    consent page is told by its host and read whole. json, plain text and
    redirects (3xx) are never tolls."""
    if not html:
        return None
    status = status or 200
    if 300 <= status < 400:
        return None
    head = html[:HEAD_CHARS]
    if head.lstrip("\ufeff \t\r\n")[:1] != "<":
        return None
    if anubis.detect(html):
        return ANUBIS
    # before the length cap: the consent page is ten times MAX_CHARS, its
    # forms at the end, and was read as no toll (2026-11-27)
    if google_consent_form(url, html) or google_consent_fallback(url, html):
        return GOOGLE_CONSENT
    if len(html) > MAX_CHARS:
        return None
    low = head.lower()
    # the challenge page itself, not the integration script a normal amazon
    # page may also load: that page is far over MAX_CHARS anyway
    if "awswafintegration" in low and ("challenge-container" in low or "gokuprops" in low):
        return AWS_WAF
    # a 412 whose script builds the cookie the reload must carry: the warm-up
    # and five other profiles met it again before the reader read the page
    # (nhc.gov.cn, 2026-11-28)
    if status == 412 and "$_ts" in low:
        return RUISHU
    if "bm-verify" in low and "/_sec/verify" in low:
        return AKAMAI
    if "validatecaptcha" in low and "<form" in low:
        return AMAZON
    if len(html) > SMALL_CHARS:
        return None
    refresh = refresh_target(html, url)
    if refresh and anubis.API + "pass-challenge" in urlsplit(refresh[1]).path:
        # anubis's challenge for clients without javascript: wait, then
        # refresh to its pass-challenge. its page explains anubis at length,
        # so it is told by the target, not by the length of the page
        return META_REFRESH
    if len(visible_text(html)) > MAX_VISIBLE_CHARS:
        return None
    if status in _COOKIE_STATUSES and _cookie_page(html):
        return JS_COOKIE
    if 200 <= status < 300:
        if refresh:
            return META_REFRESH
        if js_target(html, url):
            return JS_REDIRECT
        if auto_form(url, html):
            return AUTO_FORM
    return None


# -- a small javascript expression evaluator -------------------------------

class _Unsupported(Exception):
    """script past what the evaluator does. never a guess: the toll is then
    reported as one this client cannot pay, naming what stopped it."""


_TOKENS = re.compile(r"""
    (?P<space>\s+|//[^\n]*|/\*.*?(?:\*/|\Z))
  | (?P<num>0[xX][0-9a-fA-F]+|(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)
  | (?P<str>"(?:[^"\\\n]|\\.)*"|'(?:[^'\\\n]|\\.)*'|`(?:[^`\\]|\\.)*`)
  | (?P<name>[A-Za-z_$][\w$]*)
  | (?P<op>===|!==|==|!=|<=|>=|&&|\|\||=>|\+\+|--|\+=|-=|[-+*/%(),.;:=?<>!{}\[\]&|^~])
  | (?P<other>.)
""", re.X | re.S)

_ESCAPE = re.compile(r"\\(u\{[0-9a-fA-F]{1,6}\}|u[0-9a-fA-F]{4}|x[0-9a-fA-F]{2}|[0-7]{1,3}|\r\n|.)", re.S)
_SIMPLE_ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "b": "\b", "f": "\f", "v": "\v"}

# javascript numbers are doubles: integers past 2**53 are rounded there and
# not here, so a sum past it is refused rather than sent wrong
_SAFE_INT = 2 ** 53


def _unquote(token):
    """the value of a javascript string literal token."""
    body = token[1:-1]
    if token[0] == "`" and "${" in body:
        raise _Unsupported("a template string with substitutions")

    def one(m):
        e = m.group(1)
        if e[0] == "u":
            return chr(int(e[2:-1] if e[1] == "{" else e[1:], 16))
        if e[0] == "x":
            return chr(int(e[1:], 16))
        if e in _SIMPLE_ESCAPES:
            return _SIMPLE_ESCAPES[e]
        if e[0] in "01234567":
            return chr(int(e, 8))
        if e in ("\n", "\r\n", "\r", "\u2028", "\u2029"):
            return ""  # a line continuation
        return e

    return _ESCAPE.sub(one, body)


def _norm(v):
    if isinstance(v, bool):
        return int(v)
    if isinstance(v, float):
        if v != v or v in (float("inf"), float("-inf")):
            raise _Unsupported("a number that is not finite")
        if v.is_integer():
            v = int(v)
    if isinstance(v, int) and abs(v) > _SAFE_INT:
        raise _Unsupported("a number past 2**53, which a browser would round")
    return v


def _js_str(v):
    """javascript's String(v) for the values the evaluator makes."""
    if isinstance(v, str):
        return v
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        return str(int(v)) if v.is_integer() else repr(v)
    if isinstance(v, list):
        return ",".join(_js_str(x) for x in v)
    if v is None:
        return "null"
    raise _Unsupported(f"a {type(v).__name__} as a string")


def _to_num(v):
    if isinstance(v, (bool, int, float)):
        return _norm(v)
    if isinstance(v, str):
        return _number(v)
    raise _Unsupported(f"a {type(v).__name__} as a number")


def _number(v=0):
    """javascript's Number(v): a numeric string to its number, NaN refused."""
    if not isinstance(v, str):
        return _to_num(v)
    t = v.strip()
    if not t:
        return 0
    if re.fullmatch(r"[+-]?\d+", t):
        return _norm(int(t))
    if re.fullmatch(r"0[xX][0-9a-fA-F]+", t):
        return _norm(int(t, 16))
    if re.fullmatch(r"[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?", t):
        return _norm(float(t))
    raise _Unsupported(f"Number({v[:24]!r}) is NaN")


_DIGITS = "0123456789abcdefghijklmnopqrstuvwxyz"


def _parse_int(v, radix=None):
    """javascript's parseInt: the longest run of digits at the start."""
    s = _js_str(v).lstrip()
    sign = 1
    if s[:1] in ("+", "-"):
        sign, s = (-1 if s[0] == "-" else 1), s[1:]
    r = 0 if radix is None else int(_to_num(radix))
    if r == 0:
        r = 10
        if s[:2].lower() == "0x":
            r, s = 16, s[2:]
    elif r == 16 and s[:2].lower() == "0x":
        s = s[2:]
    if not 2 <= r <= 36:
        raise _Unsupported(f"parseInt with radix {r}")
    n = 0
    while n < len(s) and s[n].lower() in _DIGITS[:r]:
        n += 1
    if not n:
        raise _Unsupported(f"parseInt({_js_str(v)[:24]!r}) is NaN")
    return _norm(sign * int(s[:n], r))


def _add(a, b):
    """javascript's +: a string on either side concatenates."""
    if isinstance(a, (str, list)) or isinstance(b, (str, list)) or a is None or b is None:
        return _js_str(a) + _js_str(b)
    return _norm(_to_num(a) + _to_num(b))


def _to_numbers(v):
    """the slowAES walls' toNumbers: a hex string to a list of bytes."""
    s = _js_str(v)
    if len(s) % 2 or not re.fullmatch(r"[0-9a-fA-F]*", s):
        raise _Unsupported("toNumbers of a string that is not hex")
    return [int(s[i:i + 2], 16) for i in range(0, len(s), 2)]


def _to_hex(*args):
    """the slowAES walls' toHex: bytes (one list, or the arguments) as hex."""
    data = args[0] if len(args) == 1 and isinstance(args[0], list) else list(args)
    return "".join(f"{int(_to_num(b)) & 0xFF:02x}" for b in data)


def _slow_aes_decrypt(cipher, mode, key, iv):
    """slowAES.decrypt(cipher, mode, key, iv) as the free-host walls call it.
    mode 2 is cbc. the result is the raw plaintext, nothing taken off as
    padding: the walls decrypt one 16-byte block and hand it to toHex whole
    (the python ports that pass them do the same)."""
    if _to_num(mode) != 2:
        raise _Unsupported(f"slowAES mode {mode} (only 2, cbc, is known)")
    try:
        data, k, v = (bytes(int(_to_num(b)) & 0xFF for b in x) for x in (cipher, key, iv))
    except TypeError as e:
        raise _Unsupported("slowAES.decrypt of something that is not a byte list") from e
    if len(k) not in (16, 24, 32) or len(v) != 16 or not data or len(data) % 16:
        raise _Unsupported(f"slowAES.decrypt with a {len(k)}-byte key, {len(v)}-byte iv, {len(data)}-byte data")
    decryptor = Cipher(algorithms.AES(k), modes.CBC(v)).decryptor()
    return list(decryptor.update(data) + decryptor.finalize())


def _stringify(value, *_):
    try:
        return json.dumps(value, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError) as e:
        raise _Unsupported(f"JSON.stringify of {type(value).__name__}") from e


# the calls an expression may make; anything else is refused
_CALLS = {
    "Number": _number,
    "parseInt": _parse_int,
    "String": lambda v="": _js_str(v),
    "encodeURIComponent": lambda v="undefined": quote(_js_str(v), safe="-_.!~*'()"),
    "JSON.stringify": _stringify,
    "toNumbers": _to_numbers,
    "toHex": _to_hex,
    "slowAES.decrypt": _slow_aes_decrypt,
}


class _Script:
    """inline javascript as tokens, the top-level `var` / `let` / `const`
    declarations it makes (evaluated in page order where the evaluator can),
    and an evaluator for the expressions a toll needs: literals, names,
    + - * and unary minus, parentheses, object and array literals, and the
    calls in _CALLS."""

    def __init__(self, code):
        # tokens are (kind, text, brace depth, position, after a newline)
        toks, depth, newline = [], 0, False
        for m in _TOKENS.finditer(code):
            kind, text = m.lastgroup, m.group()
            if kind == "space":
                newline = newline or "\n" in text
                continue
            if text == "}":
                depth = max(0, depth - 1)
            toks.append((kind, text, depth, m.start(), newline))
            newline = False
            if text == "{":
                depth += 1
        self.toks = toks
        self._starts = [t[3] for t in toks]
        self.env = {}
        for i, (kind, text, depth, _, _) in enumerate(toks):
            # only the page's own level: a `var` inside a function body is
            # that function's, and the helpers' locals (slowAES's toNumbers
            # has `var e=[]`) must not shadow the page's values
            if kind == "name" and text in ("var", "let", "const") and depth == 0:
                self._declare(i + 1)

    def _tok(self, i):
        return self.toks[i] if 0 <= i < len(self.toks) else ("end", "", 0, -1, True)

    def _op(self, i):
        kind, text = self._tok(i)[:2]
        return text if kind == "op" else None

    def _ends(self, i):
        """whether the token at `i` ends the expression before it: a
        separator, a closing bracket, the end of the code, or a name on a new
        line (javascript's automatic semicolon). anything else (`7 / 2`, a
        `.method()` the evaluator stopped short of) means the expression
        goes on past what was evaluated, and its value is not the one read."""
        kind, text, _, _, newline = self._tok(i)
        return kind == "end" or (kind == "op" and text in (",", ";", "}", ")", "]")) or (newline and kind == "name")

    def _whole(self, i):
        """the value of the expression at token `i`, which must end there."""
        try:
            value, j = self.expr(i)
        except RecursionError as e:
            raise _Unsupported("an expression nested too deep") from e
        if not self._ends(j):
            raise _Unsupported(f"{self._tok(j)[1]!r} after an expression")
        return value, j

    def _declare(self, i):
        while self._tok(i)[0] == "name":
            name = self._tok(i)[1]
            if self._op(i + 1) == "=":
                try:
                    value, i = self._whole(i + 2)
                except _Unsupported:
                    return
                self.env[name] = value
            else:
                i += 1
            if self._op(i) != ",":
                return
            i += 1

    def expr_at(self, pos):
        """(value, next token index) of the expression starting at character
        `pos` of the code."""
        return self._whole(bisect.bisect_left(self._starts, pos))

    def expr(self, i):
        value, i = self._term(i)
        while self._op(i) in ("+", "-"):
            op = self._op(i)
            right, i = self._term(i + 1)
            value = _add(value, right) if op == "+" else _norm(_to_num(value) - _to_num(right))
        return value, i

    def _term(self, i):
        value, i = self._unary(i)
        while self._op(i) == "*":
            right, i = self._unary(i + 1)
            value = _norm(_to_num(value) * _to_num(right))
        return value, i

    def _unary(self, i):
        op = self._op(i)
        if op == "-":
            value, i = self._unary(i + 1)
            return _norm(-_to_num(value)), i
        if op == "+":
            value, i = self._unary(i + 1)
            return _to_num(value), i
        return self._primary(i)

    def _primary(self, i):
        kind, text = self._tok(i)[:2]
        if kind == "num":
            if re.fullmatch(r"0\d+", text):
                raise _Unsupported(f"the legacy octal literal {text}")
            if text[:2].lower() == "0x":
                return _norm(int(text, 16)), i + 1
            return _norm(float(text) if any(c in text for c in ".eE") else int(text)), i + 1
        if kind == "str":
            return _unquote(text), i + 1
        if kind == "name":
            names, i = [text], i + 1
            while self._op(i) == "." and self._tok(i + 1)[0] == "name":
                names.append(self._tok(i + 1)[1])
                i += 2
            dotted = ".".join(names)
            if self._op(i) == "(":
                args, i = self._list(i + 1, ")")
                call = _CALLS.get(dotted)
                if call is None:
                    raise _Unsupported(f"a call of {dotted}()")
                try:
                    return call(*args), i
                except (TypeError, ValueError, OverflowError) as e:
                    raise _Unsupported(f"{dotted}() with these arguments: {e}") from e
            if dotted in self.env:
                return self.env[dotted], i
            if dotted in ("true", "false"):
                return dotted == "true", i
            raise _Unsupported(f"the value of {dotted}")
        if kind == "op" and text == "(":
            value, i = self.expr(i + 1)
            if self._op(i) != ")":
                raise _Unsupported("an unclosed parenthesis")
            return value, i + 1
        if kind == "op" and text == "[":
            return self._list(i + 1, "]")
        if kind == "op" and text == "{":
            return self._object(i + 1)
        raise _Unsupported(f"{text or 'the end of the script'!r} in an expression")

    def _list(self, i, close):
        out = []
        if self._op(i) == close:
            return out, i + 1
        while True:
            value, i = self.expr(i)
            out.append(value)
            if self._op(i) == ",":
                i += 1
            elif self._op(i) == close:
                return out, i + 1
            else:
                raise _Unsupported(f"a list that does not end with {close!r}")

    def _object(self, i):
        out = {}
        while self._op(i) != "}":
            kind, text = self._tok(i)[:2]
            if kind == "str":
                key = _unquote(text)
            elif kind in ("name", "num"):
                key = text
            else:
                raise _Unsupported("an object key")
            if self._op(i + 1) != ":":
                raise _Unsupported("an object entry without a value")
            out[key], i = self.expr(i + 2)
            if self._op(i) == ",":
                i += 1
            elif self._op(i) != "}":
                raise _Unsupported("an object literal")
        return out, i + 1

    def _key_index(self, key):
        """the index of the first object key `key` (quoted or bare) followed
        by a colon, or None."""
        for i, (kind, text, _, _, _) in enumerate(self.toks):
            if self._op(i + 1) == ":" and ((kind == "str" and _unquote(text) == key) or (kind == "name" and text == key)):
                return i
        return None

    def object_with(self, key):
        """the evaluated object literal that has `key` among its keys."""
        i = self._key_index(key)
        if i is None:
            raise _Unsupported(f"no object with a {key!r} key")
        level = 0
        for j in range(i - 1, -1, -1):
            op = self._op(j)
            if op == "}":
                level += 1
            elif op == "{":
                if level == 0:
                    try:
                        return self._object(j + 1)[0]
                    except RecursionError as e:
                        raise _Unsupported("an object nested too deep") from e
                level -= 1
        raise _Unsupported(f"the {key!r} key outside an object")

    def value_of(self, key):
        """the evaluated value after the first `key:`."""
        i = self._key_index(key)
        if i is None:
            raise _Unsupported(f"no {key!r} key")
        return self._whole(i + 2)[0]


# -- akamai bm-verify ---------------------------------------------------------

_POST_OPEN = re.compile(r"""\.open\(\s*(["'])POST\1\s*,\s*(["'])(.+?)\2""", re.I | re.S)
_VERIFY_LITERAL = re.compile(r"""(["'])([^"'\n]*/_sec/verify[^"'\n]*)\1""")
_CONTENT_TYPE = re.compile(r"""setRequestHeader\(\s*(["'])content-type\1\s*,\s*(["'])(.+?)\2""", re.I)
_TOKEN = re.compile(r"""(["'])bm-verify\1\s*:\s*(["'])([^"'\s]+)\2""")


def akamai_answer(url, html):
    """(url to post to, body, content type) the bm-verify page's script
    sends: an object with the page's token and the sum it works out (seen
    on amazon.fr/.de/.it/.co.uk 2026-11-24: `var i = <int>; var j = i +
    Number("<digits>" + "<digits>")`, then `{"bm-verify": "<token>", "pow":
    j}` posted as json to /_sec/verify?provider=interstitial). raises
    net.Blocked naming what could not be read."""
    code = "\n;\n".join(_scripts(html))
    script = _Script(code)
    m = _POST_OPEN.search(code)
    path = m.group(3) if m else None
    if path is None:
        m = _VERIFY_LITERAL.search(code)
        path = m.group(2) if m else "/_sec/verify?provider=interstitial"
    target = _join(url, path)
    if target is None:
        raise net.Blocked(f"akamai bm-verify page at {_origin(url)} names a verify address that is no http(s) url")
    if browser.site_of(target) != browser.site_of(url):
        # the session's cookies for that site would ride along with a post
        # the page chose, as _pay_form refuses (review 2026-11-25)
        raise net.Blocked(f"akamai bm-verify page at {_origin(url)} posts to {_origin(target)}, another site; not sent")
    try:
        body = script.object_with("bm-verify")
    except _Unsupported as whole:
        # the object as a whole is past the evaluator (a key it cannot
        # work out): the two fields every version has, on their own
        token = _TOKEN.search(code)
        if token is None:
            raise net.Blocked(f"akamai bm-verify at {_origin(url)}: no token on the page ({whole})") from whole
        body = {"bm-verify": token.group(3)}
        if script._key_index("pow") is not None:
            try:
                body["pow"] = script.value_of("pow")
            except _Unsupported as e:
                raise net.Blocked(f"akamai bm-verify at {_origin(url)}: its sum is past this client's evaluator ({e}); "
                                  "the browser route runs the page's script") from e
    if not isinstance(body, dict) or not isinstance(body.get("bm-verify"), str) or not body["bm-verify"]:
        raise net.Blocked(f"akamai bm-verify at {_origin(url)}: the answer has no token")
    ctype = _CONTENT_TYPE.search(code)
    return target, _stringify(body), ctype.group(3) if ctype else "application/json"


async def _pay_akamai(http, session, url, html, lang, bucket):
    target, body, ctype = akamai_answer(url, html)
    await _pause(SCRIPT_PAUSE_S)
    resp = await _send(http, session, "POST", target, lang=lang, referer=url, data=body, document=False, bucket=bucket,
                       headers={"Content-Type": ctype, "Accept": "*/*", "Origin": _origin(url)})
    log.info("tolls: %s answered akamai bm-verify at %s -> http %d", session, _origin(url), resp.status_code)
    if resp.status_code >= 400:
        raise net.Blocked(f"akamai refused the bm-verify answer at {target}: http {resp.status_code}")


# -- amazon "continue shopping" ----------------------------------------------

def _captcha_image(tree):
    if tree.css_first("#captchacharacters") is not None:
        return True
    return any("captcha" in (img.attributes.get("src") or "").lower() for img in tree.css("img"))


def amazon_form(url, html):
    """(method, absolute action, fields) of amazon's "continue shopping"
    form, the fields as a browser submits them (hidden ones, and every other
    named field with its value). net.Blocked when the page wants its image
    captcha read: no person is asked, and no captcha service paid."""
    tree = HTMLParser(html)
    if _captcha_image(tree):
        raise net.Blocked("amazon image captcha: this client does not solve image captchas; another store, "
                          "the fallback search or a later try carry on")
    form = next((f for f in tree.css("form") if "validatecaptcha" in (f.attributes.get("action") or "").lower()), None)
    if form is None:
        raise net.Blocked(f"amazon 'continue shopping' page at {_origin(url)} without its form")
    method = (form.attributes.get("method") or "get").strip().upper()
    method = method if method in ("GET", "POST") else "GET"
    action = _join(url, (form.attributes.get("action") or "").strip())
    if action is None:
        raise net.Blocked(f"amazon 'continue shopping' page at {_origin(url)} posts to no http(s) url")
    if browser.site_of(action) != browser.site_of(url):
        # the session's cookies for that site would ride along with a form
        # the page chose, as _pay_form refuses (review 2026-11-25)
        raise net.Blocked(f"amazon 'continue shopping' page at {_origin(url)} sends its form to {_origin(action)}, "
                          "another site; not sent")
    fields = []
    for node in form.css("input, select, textarea"):
        a = node.attributes
        name = a.get("name")
        if not name or "disabled" in a:
            continue
        if node.tag == "input":
            kind = (a.get("type") or "text").strip().lower()
            if kind in ("submit", "button", "image", "reset", "file"):
                continue  # the continue button has no name; a named one would be sent only when clicked
            if kind in ("checkbox", "radio") and "checked" not in a:
                continue
            fields.append((name, a.get("value") or ("on" if kind in ("checkbox", "radio") else "")))
        elif node.tag == "select":
            chosen = node.css_first("option[selected]") or node.css_first("option")
            if chosen is not None:
                fields.append((name, chosen.attributes.get("value") or chosen.text(strip=True)))
        else:
            fields.append((name, node.text(deep=True, strip=False)))
    return method, action, fields


async def _pay_amazon(http, session, url, html, lang, bucket):
    method, action, fields = amazon_form(url, html)
    await _pause(CLICK_PAUSE_S)
    if method == "GET":
        # a get form's fields replace the action's own query, as a browser sends them
        target = urlunsplit(urlsplit(action)._replace(query=urlencode(fields), fragment=""))
        resp = await _send(http, session, "GET", target, lang=lang, referer=url, bucket=bucket)
    else:
        resp = await _send(http, session, "POST", action, lang=lang, referer=url, data=urlencode(fields), bucket=bucket,
                           headers={"Content-Type": "application/x-www-form-urlencoded", "Origin": _origin(url)})
    landed = str(resp.url)
    log.info("tolls: %s pressed amazon's continue button at %s -> http %d at %s", session, _origin(url),
             resp.status_code, net._short(landed))
    again = detect(resp.status_code, landed, resp.text)
    if again == AMAZON:
        if _captcha_image(HTMLParser(resp.text)):
            raise net.Blocked("amazon image captcha after the 'continue shopping' button")
        raise net.Blocked(f"amazon showed its 'continue shopping' page again after the button ({landed})")
    if resp.status_code >= 400:
        raise net.Blocked(f"amazon answered the 'continue shopping' button with http {resp.status_code} ({landed})")
    # the page asked for again, with the cookies the button set, wherever it
    # landed: following the landing read amazon.de's front page in place of
    # a product (2026-11-24)
    return None


# -- javascript cookies --------------------------------------------------------

def _default_path(path):
    """rfc 6265's default path of a cookie set by the page at `path`."""
    if not path.startswith("/") or path.count("/") == 1:
        return "/"
    return path[:path.rfind("/")]


def _cookie(text, url):
    """a `document.cookie = text` assignment as a cookie dict (Http.import_cookies'
    shape), or None for one a browser would not keep (no name, another
    site's domain, already expired, a deletion)."""
    parts = [p.strip() for p in text.split(";")]
    if not parts or "=" not in parts[0]:
        return None
    name, value = (s.strip() for s in parts[0].split("=", 1))
    if not name:
        return None
    page = urlsplit(url)
    host = (page.hostname or "").lower()
    domain, path, secure, max_age, expires = host, _default_path(page.path or "/"), False, None, None
    for attr in parts[1:]:
        key, _, val = attr.partition("=")
        key, val = key.strip().lower(), val.strip()
        if key == "path" and val.startswith("/"):
            path = val
        elif key == "domain" and val:
            d = val.lower().lstrip(".")
            # a browser refuses a cookie for another site, and one for a
            # public suffix: domain=github.io set from attacker.github.io
            # rode along to every github.io site the session read after it
            # (review 2026-11-24)
            if not net.cookie_domain_ok(host, d):
                return None
            domain = "." + d
        elif key == "max-age":
            try:
                max_age = int(val)
            except ValueError:
                continue  # a browser ignores an unreadable max-age, so does this
        elif key == "expires":
            expires = http2time(val)
        elif key == "secure":
            secure = True
    now = time.time()
    if max_age is not None:  # max-age wins over expires, as in a browser
        expires = now + max_age
    if expires is not None and expires <= now:
        return None
    return {"name": name, "value": value, "domain": domain, "path": path,
            "expires": int(expires) if expires is not None else -1, "secure": secure}


def cookie_effects(url, html):
    """(cookies, next url or None, what could not be read) of a page whose
    script sets cookies and moves on. the cookies are dicts for
    Http.import_cookies; the next url None means a reload."""
    code = "\n;\n".join(s for s in _scripts(html) if len(s) <= MAX_COOKIE_SCRIPT_CHARS)
    script = _Script(code)
    cookies, failures = [], []
    for m in _COOKIE_SET.finditer(code):
        try:
            value, _ = script.expr_at(m.end())
        except _Unsupported as e:
            failures.append(str(e))
            continue
        cookie = _cookie(_js_str(value), url)
        if cookie is not None:
            cookies.append(cookie)
        else:
            failures.append(f"{_js_str(value)[:40]!r} is no cookie a browser keeps")
    target = _navigation(code, script, url)
    return cookies, (None if target is None or same_page(target, url) else target), failures


async def _pay_cookie(http, session, url, html, lang):
    cookies, target, failures = cookie_effects(url, html)
    if not cookies:
        why = "; ".join(dict.fromkeys(failures))[:200] or "no cookie it sets could be read"
        raise net.Blocked(f"javascript cookie wall at {_origin(url)}: {why}; the browser route runs the page's script")
    taken = await http.import_cookies(session, cookies)
    log.info("tolls: %s set %d cookie(s) a script asked for at %s (%s)", session, taken, _origin(url),
             ", ".join(c["name"] for c in cookies))
    return None if target is None else await _vetted(target)


# -- forms: the self-submitting one, google's consent page ---------------------------

async def _submit(http, session, url, method, action, fields, *, lang, bucket, what, pause):
    """send a form of the page at `url` (method, absolute action, fields)
    as its browser would, and go where the answer redirects; None (the page
    again, with what the answer set) when it does not. only to a host of
    the page's own site: the session's cookies for any other site would ride
    along with a form the page chose. `what` names the form in errors."""
    if browser.site_of(action) != browser.site_of(url):
        raise net.Blocked(f"{what} at {_origin(url)} posts to {_origin(action)}, another site; not sent")
    await _pause(pause)
    if method == "GET":
        action = urlunsplit(urlsplit(action)._replace(query=urlencode(fields), fragment=""))
        resp = await _send(http, session, "GET", action, lang=lang, referer=url, bucket=bucket, follow=False)
    else:
        resp = await _send(http, session, "POST", action, lang=lang, referer=url, data=urlencode(fields), bucket=bucket,
                           headers={"Content-Type": "application/x-www-form-urlencoded", "Origin": _origin(url)},
                           follow=False)
    log.info("tolls: %s submitted %s at %s -> http %d", session, what, _origin(url), resp.status_code)
    if resp.status_code >= 400:
        raise net.Blocked(f"{what} at {_origin(url)} was answered with http {resp.status_code} ({_origin(action)})")
    location = resp.headers.get("location")
    if resp.status_code in (301, 302, 303, 307, 308) and location:
        target = _join(action, location)
        if target is None:
            raise net.Blocked(f"{what} at {_origin(url)} redirected to no http(s) url")
        return await _vetted(target)
    return None


async def _pay_form(http, session, url, html, lang, bucket):
    """submit the form a page submits as it loads (auto_form)."""
    found = auto_form(url, html)
    if found is None:
        raise net.Blocked(f"self-submitting form page at {_origin(url)} without a form of hidden fields")
    method, action, fields = found
    return await _submit(http, session, url, method, action, fields, lang=lang, bucket=bucket,
                         what="the self-submitting form", pause=SCRIPT_PAUSE_S)


async def _pay_consent(http, session, url, html, lang, bucket):
    """press "reject all" on google's consent page (google_consent_form),
    after the pause of a person who reads the page first. its javascript
    form holds no form to press: then on the page its <noscript> refresh
    names (google_consent_fallback), as a browser without javascript does."""
    found = google_consent_form(url, html)
    fallback = google_consent_fallback(url, html) if found is None else None
    if fallback is not None:
        resp = await _send(http, session, "GET", fallback, lang=lang, referer=url, bucket=bucket)
        if resp.status_code >= 400:
            raise net.Blocked(f"google consent page at {_origin(url)}: its page for browsers without javascript "
                              f"answered http {resp.status_code}")
        url, html = str(resp.url), resp.text or ""
        found = google_consent_form(url, html)
    if found is None:
        raise net.Blocked(f"google consent page at {_origin(url)} without its 'reject all' form (hidden fields "
                          "with set_eom=true posted to /save): google changed the page")
    action, fields = found
    return await _submit(http, session, url, "POST", action, fields, lang=lang, bucket=bucket,
                         what="the 'reject all' button of the google consent page", pause=CLICK_PAUSE_S)


# -- paying ------------------------------------------------------------------------

async def _sleep(seconds):
    """every wait of a toll goes through here (tests make it instant)."""
    await asyncio.sleep(seconds)


async def _pause(span):
    await _sleep(random.uniform(*span))


async def _vetted(url):
    """`url`, once it is known to lead to the public web (net.vet_url).
    a name that does not resolve here raises curl_cffi's DNSError, a network
    error for the caller as the load of `url` would have raised."""
    await net.vet_url(url)
    return url


async def _send(http, session, method, url, *, lang, referer, data=None, document=True, headers=None, bucket=None,
                follow=True):
    """one request of a toll's payment through `session`. net.Http.request
    vets every hop and pins curl to the addresses that passed: a toll page
    may name any address, and neither it nor its answer may send a request
    into the local network. redirects are followed here (`follow`), so each
    one keeps the referer of the hop before it. tolls and warm-ups are off
    for it (it is part of paying one)."""
    for _ in range(net.MAX_REDIRECTS + 1):
        resp = await http.request(session, method, url, lang=lang, referer=referer, data=data,
                                  document=document, extra_headers=headers, check=False, allow_redirects=False,
                                  spaced=False, bucket=bucket, rotate=False, pay_tolls=False, warm=False)
        location = resp.headers.get("location")
        if not follow or resp.status_code not in (301, 302, 303, 307, 308) or not location:
            return resp
        target = _join(url, location)
        if target is None:
            raise net.Blocked(f"a toll's answer at {_origin(url)} redirected to no http(s) url")
        referer, url = url, target
        if resp.status_code in (301, 302, 303) and method != "GET":
            # a browser turns a post answered with 301, 302 or 303 into a get of the new place
            method, data = "GET", None
            headers = {k: v for k, v in (headers or {}).items() if k.lower() not in ("content-type", "origin")}
    raise net.Blocked(f"a toll's answer at {_origin(url)} redirected more than {net.MAX_REDIRECTS} times")


def _wait_cap(http):
    return float(http.config.TOLL_WAIT_MAX_S)


async def pay(http, session, url, html, lang, kind, bucket=None):
    """answer the toll `kind` that `html` (served at `url`) is, through the
    session `session`; returns the url to load next, or None for the same
    request again. raises net.Blocked when the toll cannot be paid (naming
    why), net.UnsafeUrl when the next url leads off the public web."""
    if kind == ANUBIS:
        # a payment skipped because another request of the session paid
        # meanwhile is no payment: the page is loaded again and a challenge
        # still on it paid then. returned as paid, the caller's reload read
        # the next challenge as "came back after paying it" (2026-11-24)
        for _ in range(net.MAX_TOLLS):
            if await anubis.pay(http, session, url, html, lang):
                return None
            resp = await _send(http, session, "GET", url, lang=lang, referer=None, bucket=bucket)
            html = net.toll_html(resp)
            if not html or detect(resp.status_code, str(resp.url), html) != ANUBIS:
                return None
            url = str(resp.url)
        raise net.Blocked(f"anubis at {_origin(url)}: other requests of this session paid it {net.MAX_TOLLS} times "
                          "while this one waited, and the challenge stayed")
    if kind == AWS_WAF:
        raise net.Blocked(f"aws waf javascript challenge at {_origin(url)}: it wants a browser that runs aws's own "
                          "script; fetch with route='browser' reads such a page, or another source carries on")
    if kind == RUISHU:
        raise net.Blocked(f"ruishu javascript challenge at {_origin(url)}: it wants a browser that runs its script; "
                          "fetch with route='browser' reads such a page, or another source carries on")
    if kind == AKAMAI:
        await _pay_akamai(http, session, url, html, lang, bucket)
        return None
    if kind == AMAZON:
        return await _pay_amazon(http, session, url, html, lang, bucket)
    if kind == JS_COOKIE:
        return await _pay_cookie(http, session, url, html, lang)
    if kind == META_REFRESH:
        found = refresh_target(html, url)
        if found is None:
            raise net.Blocked(f"meta refresh page at {url} without a target to follow")
        delay, target = found
        # a browser waits the refresh's own delay; some walls check that it
        # did (anubis's no-javascript challenge: at least 0.8 s per point of
        # difficulty). a longer wait than TOLL_WAIT_MAX_S is cut to it
        await _sleep(max(0.0, min(delay, _wait_cap(http))))
        return await _vetted(target)
    if kind == JS_REDIRECT:
        target = js_target(html, url)
        if target is None:
            raise net.Blocked(f"javascript redirect page at {url} without a target to follow")
        return await _vetted(target)
    if kind == AUTO_FORM:
        return await _pay_form(http, session, url, html, lang, bucket)
    if kind == GOOGLE_CONSENT:
        return await _pay_consent(http, session, url, html, lang, bucket)
    raise net.Blocked(f"no way to answer a {kind!r} toll; the kinds known: {', '.join(KINDS)}")
