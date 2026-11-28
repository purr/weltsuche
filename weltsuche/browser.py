"""a real browser, for the pages nothing lighter reads: camoufox (a firefox
build with a consistent, human fingerprint, no webdriver flag), headless.

used as the last rescue of a fetch (FETCH_RESCUE "browser"), by
`fetch(route="browser")`, by engines whose own client is blocked
(engines/__init__.py), and to hand a site's cookies to the curl client
(`harvest`).

one browser per process, started on first use and kept; it claims this
machine's own os, so its user agent stays the same from one process to the
next and the canvas it draws is its own. each site (registrable domain:
zhihu.com, ebay.de) gets one context for the life of the process, so what a
site hands out (a passed challenge, a session cookie) is there for its next
page, as in a person's browser. its cookies are also kept in
data/cookies/browser-<site>.json and loaded into the next process's context.
at most MAX_CONTEXTS sites are kept; the one used longest ago is closed
first.

a render loads the page and, while it still looks like a challenge
(cloudflare's "just a moment", akamai's bm-verify, zhihu's __zse_ck 403,
anubis, "checking your browser"), gives its scripts up to BROWSER_CHALLENGE_S
to solve it and reload. a page that is still a wall, a 403 or a sign-in
redirect is warmed up for, the way a person arrives: the site's front page in
the same context, a moment there, then the page again. the status reported
is the last main-frame document response's, the url the page's own. until
2026-11-24 the first response's status was reported, so a challenge the
browser had passed (zhihu's 403, which reloads) still came back as http 403.

the browser binary is downloaded by camoufox itself on first use, once:
about 1.3 gb to download and 2.4 gb on disk (docs/landscape.md, measured
2026-11-27); `uv run python -m camoufox fetch` does it by hand.
"""

import asyncio
import base64
import collections
import dataclasses
import ipaddress
import json
import logging
import random
import re
import sys
import time
import warnings
from http.cookiejar import Cookie
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from tld import get_fld
from tld.helpers import project_dir

from . import net, state
from .models import Page
from .text import visible_text

log = logging.getLogger("weltsuche.browser")

# renders at once; a browser tab costs memory, and a toll page costs cpu
SLOTS = 2

# the first read that needs the browser downloads it (about 1.3 gb) and waits
# this long for it, less than a first download takes: it goes on in the
# background and the reply says to try again
DOWNLOAD_WAIT_S = 90

# sites whose context (cookies, storage, cache) is kept at once
MAX_CONTEXTS = 8

# one render, warm-up and challenge waits included, ends after this long
# unless the caller bounds it itself (the engines pass what is left of their
# deadline). the renders of 2026-11-24 took 6 to 37 s (zhihu: a challenge, a
# warm-up and the page again); the bound leaves the archives after the
# browser in FETCH_RESCUE room inside FETCH_DEADLINE_S
RENDER_BUDGET_S = 60

# how often a page that still looks like a challenge is looked at again
POLL_S = 0.75

# a start that failed is not tried again for this long: each read would wait
# for the same failure
START_RETRY_S = 60

# the longest a start may take. the first of a process probes the gpu, in a
# firefox of its own: 12 of 13.7 s, the launch itself 1.3 s (measured
# 2026-11-24). the probe's answer is kept on disk (_cache_gpu_probe)
START_TIMEOUT_S = 90

# how long one read of the rendered html may take: a page script that never
# yields keeps the browser from answering, and the read had no bound of its
# own before 2026-11-24 (as in the 2026-10-31 copy)
READ_S = 10
# a read the deadline found mid-navigation: how long the navigation may take
# to settle, and the pause before the one read after it
NAVIGATION_SETTLE_S = 3
NAVIGATION_PAUSE_S = 0.5

# the most characters of html a page hands back, rendered or served
MAX_HTML_CHARS = 4_000_000

# a step of a render (a page load, a warm-up) is not begun with less time
# left than this; the render answers with what it has, saying so
MIN_STEP_S = 6

# a page built by script that shows less text than this after settling gets
# up to twice BROWSER_WAIT_S more to fill in (an app shell, a feed)
THIN_TEXT = 200

# a wall that still stands after this long of waiting for its script gets
# its button pressed, if it has one (see _PRESS)
PRESS_AFTER_S = 5

COOKIE_VERSION = 1
GPU_CACHE_TTL_S = 7 * 86400

# javascript challenges that solve themselves in a real browser and then
# reload or redirect to the page. on a short page one of these means: wait.
# lower-case, looked for in the rendered html
CHALLENGE_MARKERS = (
    # zhihu: a 403 whose script sets __zse_ck and reloads (2026-11-24)
    'id="zh-zse-ck"', "zh-zse-ck",
    # cloudflare's interstitial. its bot-management script on ordinary pages
    # (/cdn-cgi/challenge-platform/scripts/jsd/) is no challenge, not listed
    "_cf_chl_opt", "cf-chl-", "cf_chl_", "challenge-error-text", "just a moment",
    # akamai bot manager: the bm-verify interstitial and the sec-cpt page
    "bm-verify", "/_sec/verify", "sec-if-cpt-container", "/_sec/cp_challenge",
    # anubis proof of work (bugs.winehq.org, startpage)
    'id="anubis_challenge"', "/.within.website/x/cmd/anubis/",
    # imperva, datadome's device check, aws waf, sucuri, ddos-guard, vercel
    "_incapsula_resource", "captcha-delivery.com", "awswafintegration", "aws-waf-token",
    "sucuri_cloudproxy_js", "ddos-guard", "vercel security checkpoint",
    "checking your browser", "verifying you are human", "please wait while we verify",
    # yandex's browser check at /showcaptchafast: "wait a few seconds, the
    # site opens by itself after the check" (2026-11-24, the desktop page)
    "tmgrdfrend", "проверка браузера",
)

# captchas for a person, recognised by their words on a short page: never
# waited on. so.com sent the browser to qcaptcha.so.com ("请输入验证码",
# 2026-11-24), which read as an empty results page before these
CAPTCHA_MARKERS = ("验证码", "人机验证", "请完成安全验证", "я не робот", "подтвердите, что запросы отправляли вы",
                   "введите символы")

# walls no script clears by itself: a captcha for a person, a plain refusal.
# the render does not wait on them (the warm-up still runs)
_NO_WAIT = ("challenge redirect", "captcha", "access denied", "unusual traffic", "are you a robot",
            "prove your humanity", "smartcaptcha", "px-captcha", "wappass.baidu.com", "百度安全验证",
            *CAPTCHA_MARKERS)

# a host or path that is a captcha page: qcaptcha.so.com, /showcaptcha
_CAPTCHA_URL = re.compile(r"captcha", re.I)

# the one button of a wall that a click answers without a person: brave's
# "verify" starts a proof of work its own script computes ("verifying you're
# not a bot", 2026-11-24: http 429 to the browser's first search, after the
# warm-up too), amazon's "continue shopping" submits the form that sets its
# session. pressed only on a page judged a wall, never on a page itself
_PRESS = re.compile(r"^\s*(?:verify|continue|continue shopping|weiter shoppen|weiter einkaufen|proceed|"
                    r"i am human|i'm human)\s*$", re.I)

# statuses a challenge or a refusal answers with
WALL_STATUSES = (401, 403, 429, 503)
# statuses worth a warm-up; a 429 is a pace, which more requests only lengthen
WARMUP_STATUSES = (401, 403, 503)

# a path or host that is a sign-in or a human check, not the page asked for
_LOGIN_PATH = re.compile(
    r"(?:^|[/_.-])(?:log-?in|sign-?in|sign_in|sign-?up|logon|authenticate|auth|sso|unhuman|captcha|"
    r"showcaptcha|verify|challenge|sorry|checkpoint)(?:$|[/_.?-])", re.I)

# firefox's own error page for a load that failed (a host that does not
# resolve, a refused connection): dmoz.org came back as that page, read as a
# page built by javascript (2026-11-24). its codes, as playwright names them
_NET_ERRORS = {
    "NS_ERROR_UNKNOWN_HOST": "the host does not resolve (dns)",
    "NS_ERROR_CONNECTION_REFUSED": "the connection was refused",
    "NS_ERROR_NET_TIMEOUT": "the connection timed out",
    "NS_ERROR_NET_RESET": "the connection was reset",
    "NS_ERROR_NET_INTERRUPT": "the connection was interrupted",
    "NS_ERROR_OFFLINE": "the browser is offline",
}
_NET_ERROR = re.compile(r"\b(NS_ERROR_[A-Z_]+|SSL_ERROR_[A-Z_]+|SEC_ERROR_[A-Z_]+)\b")
_LOGIN_HOST = ("login.", "signin.", "accounts.", "account.", "passport.", "auth.", "sso.", "wappass.")

_state = {"loop": None, "cm": None, "browser": None, "download": None, "lock": None, "slots": None,
          "contexts": collections.OrderedDict(), "starting": None, "start_failed": None, "ua": ""}


class BrowserError(Exception):
    """the browser could not render the page; the message says why, and
    what to do when something can be done."""


@dataclasses.dataclass
class Rendered:
    """one page as the browser ended on it.

    `status` is the last main-frame document response's (redirects skipped),
    `final_url` the page's own url. `html` is the rendered dom, `source` the
    html that response carried, before scripts changed it (brave rewrites
    its result links in the dom, 2026-11-24; a parser written for the served
    page reads `source`). a document that is no html (a pdf, json, plain
    text) comes in `body` with its `content_type` instead, `cut` saying when
    it was cut. `cookies` are the browser's cookies for the site (playwright
    cookie dicts). `wall` is what still made the page a challenge, a refusal
    or a sign-in page after every wait and the warm-up ("" for the page
    itself). `notes` say what the render did (a challenge that cleared, a
    warm-up, a page read before it finished loading)."""
    url: str
    final_url: str
    status: int
    html: str
    cookies: list
    user_agent: str
    notes: list
    content_type: str = "text/html"
    body: bytes = b""
    cut: str = ""
    wall: str = ""
    source: str = ""


# -- pure helpers -------------------------------------------------------------

_PSL = {"get_fld": None, "tried": False}


def _public_suffix_list():
    """tld's get_fld, when its bundled list is there. tld downloads the list
    itself when its file is missing; that is never wanted here, so a missing
    file means the heuristic instead."""
    if not _PSL["tried"]:
        _PSL["tried"] = True
        if Path(project_dir("res/effective_tld_names.dat.txt")).exists():
            # the first call loads the list, with codecs.open, which python
            # 3.14 deprecates: tld's warning, not ours
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", DeprecationWarning)
                get_fld("example.com", fail_silently=True)
            _PSL["get_fld"] = get_fld
    return _PSL["get_fld"]


# second-level labels under a country code that are suffixes themselves
# (amazon.co.uk, yahoo.co.jp, ebay.com.au), for when the public suffix list
# is not at hand
_SLD = {"co", "com", "net", "org", "gov", "edu", "ac", "ne", "or", "go", "gob", "mil"}


def site_of(url):
    """the registrable domain of `url` (www.zhihu.com and zhuanlan.zhihu.com:
    zhihu.com; a.b.co.uk: b.co.uk; user.github.io stays itself): one browser
    context and one cookie file each. an ip address or a single-label host
    is its own site."""
    host = (urlsplit(url if "//" in url else f"//{url}").hostname or "").lower().rstrip(".")
    if not host:
        return ""
    try:
        ipaddress.ip_address(host)
        return host
    except ValueError:
        pass  # a name, not an address
    get_fld = _public_suffix_list()
    if get_fld is not None:
        try:
            fld = get_fld(host, fix_protocol=True, fail_silently=True)
        except Exception:  # noqa: BLE001 - a host tld cannot read gets the heuristic
            fld = None
        if fld:
            return fld.lower()
    labels = host.split(".")
    if len(labels) >= 3 and labels[-2] in _SLD and len(labels[-1]) == 2:
        return ".".join(labels[-3:])
    return ".".join(labels[-2:])


def origin_of(url):
    """the front page of url's host: https://www.zhihu.com/question/1 gives
    https://www.zhihu.com/."""
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}/"


def _same_page(a, b):
    pa, pb = urlsplit(a), urlsplit(b)
    return (((pa.hostname or "").lower(), pa.path.rstrip("/"), pa.query)
            == ((pb.hostname or "").lower(), pb.path.rstrip("/"), pb.query))


def login_redirect(asked, final):
    """whether the browser ended on a sign-in or human-check page in place of
    `asked` (zhihu sent its question pages to /account/unhuman?need_login=true
    and on to /signin, 2026-11-24). a url that asked for such a page itself
    was not redirected away from anything."""
    a, f = urlsplit(asked), urlsplit(final)
    if _same_page(asked, final):
        return False
    if _LOGIN_PATH.search(f.path) and not _LOGIN_PATH.search(a.path):
        return True
    fh, ah = (f.hostname or "").lower(), (a.hostname or "").lower()
    return fh != ah and fh.startswith(_LOGIN_HOST) and not ah.startswith(_LOGIN_HOST)


def challenge(status, url, html, visible=None):
    """why a rendered page is still a challenge, a refusal or a wall, or ""
    for the page itself. pure, so a saved page can be judged in a test.

    the markers count on a short page only (an article may quote "just a
    moment", and cloudflare's bot script rides on ordinary pages). a
    javascript check is named first, even at a captcha's url (yandex runs
    one at /showcaptchafast): it is waited on, a captcha is not. then a
    captcha's url, a captcha's words, a wall's phrases, a refusal status."""
    from .fetch import WALL_MAX_CHARS, _wall  # fetch imports this module; the import waits for the call
    html = html or ""
    if visible is None:
        visible = visible_text(html)
    short = len(visible) <= WALL_MAX_CHARS
    low = html[:60000].lower()
    if short:
        marker = next((m for m in CHALLENGE_MARKERS if m in low), None)
        if marker:
            return marker
    url_marker = net.challenge_marker(200, url, "")
    if url_marker:
        return url_marker
    if not short:
        return ""
    # a short page at a captcha's address; a long one there is an article
    # about captchas (wikipedia's CAPTCHA)
    parts = urlsplit(url or "")
    if _CAPTCHA_URL.search(f"{parts.hostname or ''}{parts.path}"):
        return "captcha redirect"
    text = visible.lower()
    marker = next((m for m in CAPTCHA_MARKERS if m in text), None)
    if marker:
        return marker
    wall = _wall(html, visible)
    if wall:
        return wall
    if status in WALL_STATUSES:
        return f"http {status}"
    return ""


def waits(wall):
    """whether a wall can clear by itself while the page's script runs: a
    javascript challenge can, a captcha for a person or a plain refusal
    cannot (datadome's device check rides on captcha-delivery.com and can)."""
    if not wall:
        return False
    if wall == "captcha-delivery.com":
        return True
    return not any(w in wall for w in _NO_WAIT)


def can_change(html):
    """whether a page can turn into another by itself: it runs a script or
    refreshes. a static 403 without either is waited for in vain."""
    low = (html or "").lower()
    return "<script" in low or 'http-equiv="refresh"' in low or "http-equiv=refresh" in low


def to_jar(c):
    """a playwright cookie as an entry of net.Http's cookie files (name,
    value, domain, path, expires, secure). a session cookie (expires -1)
    gets no expiry; a domain cookie keeps its leading dot and a host-only one
    has none, which is curl's convention too."""
    expires = c.get("expires")
    return {"name": c["name"], "value": c.get("value", ""), "domain": c.get("domain", ""),
            "path": c.get("path") or "/", "expires": int(expires) if expires and expires > 0 else None,
            "secure": bool(c.get("secure"))}


def jar_cookie(entry):
    """a cookie-file entry as an http.cookiejar.Cookie for a curl_cffi jar,
    set the way net.Http._apply_cookies sets one (domain_specified only for
    a domain cookie: curl reads it as "include subdomains")."""
    domain = entry.get("domain", "")
    return Cookie(
        version=0, name=entry["name"], value=entry["value"], port=None, port_specified=False,
        domain=domain, domain_specified=domain.startswith("."), domain_initial_dot=domain.startswith("."),
        path=entry.get("path") or "/", path_specified=True, secure=bool(entry.get("secure")),
        expires=entry.get("expires"), discard=False, comment=None, comment_url=None, rest={},
    )


def for_site(cookies, site):
    """the cookies of `site` and its subdomains, out of a context's whole jar."""
    out = []
    for c in cookies:
        domain = (c.get("domain") or "").lower().lstrip(".")
        if domain == site or domain.endswith("." + site):
            out.append(c)
    return out


_COOKIE_KEYS = ("name", "value", "domain", "path", "expires", "httpOnly", "secure", "sameSite")


def clean_cookie(c, now=None):
    """a stored cookie as add_cookies takes it, or None when it is no cookie
    or has expired. a session cookie (no expiry) is kept: the challenge
    state of a site often lives in one."""
    if not isinstance(c, dict) or not c.get("name") or not c.get("domain"):
        return None
    out = {k: c[k] for k in _COOKIE_KEYS if k in c}
    out.setdefault("value", "")
    out.setdefault("path", "/")
    expires = out.get("expires")
    if not isinstance(expires, (int, float)) or isinstance(expires, bool) or expires <= 0:
        out["expires"] = -1
    elif expires < (now if now is not None else time.time()):
        return None
    if out.get("sameSite") not in ("Strict", "Lax", "None"):
        out.pop("sameSite", None)
    return out


def _key(c):
    return (c.get("domain", ""), c.get("path", "/"), c.get("name", ""))


def merge_cookies(stored, changed, removed):
    """the cookie file after one render: `stored` as other processes left
    it, minus what this render saw removed, plus what it set or changed."""
    out = {_key(c): c for c in stored if isinstance(c, dict)}
    for k in removed:
        out.pop(k, None)
    for c in changed:
        out[_key(c)] = c
    return [c for c in (clean_cookie(c) for c in out.values()) if c]


def _host_os():
    """camoufox's name for this machine's os, which the identity claims."""
    if sys.platform.startswith("win"):
        return "windows"
    return "macos" if sys.platform == "darwin" else "linux"


# -- installing and starting --------------------------------------------------

# camoufox and playwright are imported where they are used: camoufox alone
# took 1.7 s to import, about 40% of a server start that may never open a
# browser (measured 2026-11-25)

def _installed():
    try:
        from camoufox.pkgman import installed_verstr  # lazy: start-up time, see above
        return bool(installed_verstr())
    except Exception:  # noqa: BLE001 - any failure means "not usable yet"
        return False


def _download():
    """camoufox's own fetch: the browser build and its fingerprint data."""
    from camoufox.pkgman import CamoufoxFetcher  # lazy: start-up time
    CamoufoxFetcher().install()


def _shared():
    """this event loop's browser state. another event loop (a test, a script
    that runs asyncio.run twice) cannot use the first one's browser, whose
    pipes belong to that loop: it starts its own."""
    loop = asyncio.get_running_loop()
    if _state["loop"] is not loop:
        _state.update(loop=loop, cm=None, browser=None, download=None, lock=asyncio.Lock(),
                      slots=asyncio.Semaphore(SLOTS), contexts=collections.OrderedDict(), starting=None,
                      start_failed=None)
    return _state


def running():
    """whether this process's browser is up (a render then needs no start)."""
    b = _state["browser"]
    try:
        return b is not None and _state["loop"] is asyncio.get_running_loop() and b.is_connected()
    except RuntimeError:
        return False


async def ensure_installed(wait_s=DOWNLOAD_WAIT_S):
    """'' when the browser is ready, otherwise why not (the download runs
    once per process, in a worker thread, and survives this call)."""
    if _installed():
        return ""
    s = _shared()
    if s["download"] is None or (s["download"].done() and s["download"].exception()):
        log.info("browser: camoufox not downloaded yet; downloading it now (once, about 1.3 gb)")
        s["download"] = asyncio.ensure_future(asyncio.to_thread(_download))
    try:
        await asyncio.wait_for(asyncio.shield(s["download"]), max(0.1, wait_s))
    except TimeoutError:
        return (f"the browser (camoufox, a download of about 1.3 gb, once) is still downloading after "
                f"{wait_s:.0f}s; it goes on in the background, retry in a few minutes")
    except Exception as e:  # noqa: BLE001 - the reply names the fault
        return f"downloading the browser failed: {type(e).__name__}: {e}; run `uv run python -m camoufox fetch` in the weltsuche folder"
    return "" if _installed() else "the browser download finished but camoufox does not find it; run `uv run python -m camoufox fetch`"


def _cache_gpu_probe(path):
    """keep camoufox's gpu probe on disk. to claim the gpu this machine
    really renders with, camoufox starts a firefox of its own once per
    process and reads webgl's renderer: 12 s of every process's first render
    (measured 2026-11-24). the answer changes with the hardware or the build
    only, so it is kept a week per build, mode and display. any fault here
    leaves camoufox's own probe in place."""
    from camoufox import utils as cu  # lazy: start-up time
    original = getattr(cu, "host_gpu", None)
    if original is None or getattr(original, "_weltsuche_cached", False):
        return

    def cached(*args, **kwargs):
        if len(args) != 4 or kwargs:
            # another camoufox than the one this was written for (0.5.9)
            return original(*args, **kwargs)
        executable_path, headless, env, prefs = args
        try:
            gfx = sorted((k, str(v)) for k, v in dict(prefs or {}).items() if "gfx" in k or "webgl" in k)
            display = (dict(env or {}).get("DISPLAY"), dict(env or {}).get("WAYLAND_DISPLAY"))
        except (TypeError, ValueError, AttributeError):
            return original(*args)
        key = f"{executable_path}|{bool(headless)}|{display}|{gfx}"
        try:
            hit = ((state.read_json(path, 1) or {}).get("probes") or {}).get(key)
            if hit and time.time() - hit.get("at", 0) < GPU_CACHE_TTL_S:
                return tuple(hit["gpu"]) if hit.get("gpu") else None
        except (state.StateUnavailable, OSError, TypeError, ValueError, AttributeError) as e:
            log.info("browser: gpu probe cache unreadable (%s); probing", e)
        gpu = original(*args)
        try:
            with state.file_lock(path):
                obj = state.read_json(path, 1) or {}
                probes = obj.get("probes") if isinstance(obj.get("probes"), dict) else {}
                probes[key] = {"gpu": list(gpu) if gpu else None, "at": time.time()}
                state.write_json_atomic(path, {"version": 1, "probes": probes})
        except (state.StateUnavailable, OSError) as e:
            log.info("browser: could not keep the gpu probe (%s)", e)
        return gpu

    cached._weltsuche_cached = True
    cu.host_gpu = cached


async def _browser(rt, deadline):
    """this process's browser, started when there is none (or the last one
    died). the start runs as a task of its own, bound by START_TIMEOUT_S: a
    caller whose time runs out first (an engine near its deadline) stops
    waiting, and the start goes on for the next one. BrowserError when it
    does not start, or not in the caller's time."""
    s = _shared()
    async with s["lock"]:
        b = s["browser"]
        if b is not None:
            if b.is_connected():
                return b
            log.warning("browser: the browser is gone (crashed or closed); starting a new one")
            await _drop(s)
        failed = s["start_failed"]
        if failed and time.monotonic() - failed[0] < START_RETRY_S:
            raise BrowserError(failed[1])
        if s["starting"] is None:
            from camoufox.async_api import AsyncCamoufox  # lazy: start-up time
            await asyncio.to_thread(_cache_gpu_probe, Path(rt.http.cookie_dir).parent / "browser-gpu.json")
            cm = AsyncCamoufox(headless=True, humanize=False, block_webrtc=True, i_know_what_im_doing=True,
                               os=_host_os(), enable_cache=True, firefox_user_prefs=PREFS)
            task = asyncio.ensure_future(asyncio.wait_for(cm.__aenter__(), START_TIMEOUT_S))
            s["starting"] = (cm, task, time.monotonic())
        cm, task, started = s["starting"]
    try:
        browser = await asyncio.wait_for(asyncio.shield(task), max(0.1, deadline - time.monotonic()))
    except TimeoutError:
        if not task.done():
            raise BrowserError(f"the browser is still starting ({time.monotonic() - started:.0f}s so far) and this "
                               f"read had no time left to wait; it goes on starting, retry in a moment") from None
        reason = f"camoufox did not start within {START_TIMEOUT_S}s; retry in a minute"
        await _start_failed(s, task, reason)
        raise BrowserError(reason) from None
    except Exception as e:  # noqa: BLE001 - the reply names the fault
        msg = str(e)
        if any(w in msg.lower() for w in ("fetch", "not installed", "executable", "doesn't exist")):
            reason = f"the camoufox browser is not downloaded; run `uv run python -m camoufox fetch` once ({type(e).__name__})"
        else:
            log.error("browser: start failed: %s", msg, exc_info=e)
            reason = f"camoufox did not start: {type(e).__name__}: {_first_line(e)}"
        await _start_failed(s, task, reason)
        raise BrowserError(reason) from e
    async with s["lock"]:
        if s["starting"] is not None and s["starting"][1] is task:
            s["starting"] = None
            s["cm"], s["browser"], s["start_failed"] = cm, browser, None
            log.info("browser: camoufox %s started in %.1fs", getattr(browser, "version", "?"), time.monotonic() - started)
    return browser


async def _start_failed(s, task, reason):
    """remember a start that failed (START_RETRY_S), once, for every caller
    that waited on it."""
    async with s["lock"]:
        if s["starting"] is not None and s["starting"][1] is task:
            s["starting"] = None
            s["start_failed"] = (time.monotonic(), reason)


async def _drop(s):
    """forget a dead browser and its contexts (their cookies were saved
    after each render)."""
    cm, s["cm"], s["browser"] = s["cm"], None, None
    s["contexts"].clear()
    if cm is not None:
        try:
            await asyncio.wait_for(cm.__aexit__(None, None, None), 10)
        except Exception:  # noqa: BLE001 - a dead browser's teardown may fail too; nothing left to keep
            log.info("browser: teardown of the old browser failed", exc_info=True)


async def _drop_after_crash(s, browser, e):
    log.warning("browser: the browser died (%s); starting it again", _first_line(e))
    async with s["lock"]:
        # a sibling render may have started the next browser already
        if s["browser"] is browser:
            await _drop(s)


async def close():
    """close every context and the browser, at the end of the process."""
    s = _state
    try:
        same_loop = s["loop"] is asyncio.get_running_loop()
    except RuntimeError:
        same_loop = False
    contexts = list(s["contexts"].values())
    s["contexts"].clear()
    cm, s["cm"], s["browser"] = s["cm"], None, None
    starting, s["starting"] = s["starting"], None
    if not same_loop:
        return  # the loop that owned them is gone, and their pipes with it
    if starting is not None:
        # a start nobody waits for any more: stopped, and torn down by
        # camoufox's own __aenter__, which cleans up after any failure
        start_cm, task, _ = starting
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        if cm is None and task.done() and not task.cancelled() and task.exception() is None:
            cm = start_cm
    for site in contexts:
        try:
            await asyncio.wait_for(site.context.close(), 5)
        except Exception:  # noqa: BLE001 - shutting down; the browser goes next anyway
            log.info("browser: closing the %s context failed", site.key, exc_info=True)
    if cm is not None:
        try:
            await asyncio.wait_for(cm.__aexit__(None, None, None), 15)
        except Exception:  # noqa: BLE001 - shutting down; logged
            log.exception("browser: close failed")


# -- per-site contexts ----------------------------------------------------------

class _Site:
    """one site's context, kept for the life of the process."""

    def __init__(self, key, context, locale, path, guard):
        self.key, self.context, self.locale, self.path, self.guard = key, context, locale, path, guard
        self.busy = 0


def _cookie_path(rt, site):
    return Path(rt.http.cookie_dir) / f"browser-{site}.json"


def _read_site_cookies(path):
    try:
        with state.file_lock(path):
            obj = state.read_json(path, COOKIE_VERSION)
    except (state.StateUnavailable, OSError) as e:
        # the site may make the browser pass its challenge again; worth
        # knowing, not worth failing the render
        log.warning("browser: cannot read %s (%s); starting the site without its cookies", path.name, e)
        return []
    return [c for c in (clean_cookie(c) for c in (obj or {}).get("cookies", [])) if c]


def _write_site_cookies(path, changed, removed, user_agent):
    """merge what one render changed into the site's cookie file, leaving
    what other processes stored meanwhile (the way net.Http.save_cookies
    does for the curl jars)."""
    try:
        with state.file_lock(path):
            obj = state.read_json(path, COOKIE_VERSION) or {}
            cookies = merge_cookies(obj.get("cookies", []), changed, removed)
            state.write_json_atomic(path, {"version": COOKIE_VERSION, "user_agent": user_agent or obj.get("user_agent", ""),
                                           "saved": time.time(), "cookies": cookies})
    except (state.StateUnavailable, OSError) as e:
        log.warning("browser: could not save %s (%s)", path.name, e)


async def _add_cookies(context, cookies, key):
    if not cookies:
        return
    try:
        await context.add_cookies(cookies)
        return
    except Exception as e:  # noqa: BLE001 - one malformed cookie fails the whole call; then one by one
        log.info("browser: %s cookies did not load at once (%s); one by one", key, _first_line(e))
    loaded = 0
    for c in cookies:
        try:
            await context.add_cookies([c])
            loaded += 1
        except Exception:  # noqa: BLE001 - that cookie is left out; the others still help
            pass
    log.info("browser: %s: %d of %d stored cookies loaded", key, loaded, len(cookies))


# every request a page in the browser makes (its own load, a redirect, a
# script's navigation, an image, a fetch, a websocket) has its address vetted
# like a fetch's (net.vet_url), and one off the public web is dropped: a
# page that walls curl sent the browser on to http://192.168.1.1/ by script,
# and the browser read that page back as the one fetched; a redirect and an
# <img> reached the address before anything checked (review 2026-11-24). a
# host's verdict is kept GUARD_TTL_S. dns rebinding against the browser's
# own lookup stays possible; the main frame's addresses are vetted after
# the load too (_vet). routing turns playwright's http cache off, and
# service workers are blocked so that none fetches past the guard
GUARD_TTL_S = 60
_INNER_SCHEMES = ("data", "blob", "about", "chrome", "resource")

# the verdict on a host that does not resolve in weltsuche's own lookup. its
# requests are failed as a dns failure: firefox resolved such names itself,
# so a name that failed python's lookup and answered firefox's with
# 127.0.0.1 or a lan address went out unchecked (the rule curl got in audit
# 2026-10-12, here since 2026-11-24). rebinding where python's lookup gets a
# public address and firefox's a private one stays open for subresources
UNRESOLVED = "unresolved"

# firefox follows a redirect without asking the route again: playwright's
# route sees the first url of a chain only, and a 302 to 127.0.0.1, an
# <img>'s 302 to it too, were sent unvetted (playwright 1.62, camoufox 158,
# 2026-11-25; route.fetch(max_redirects=0) and fulfill did not help, firefox
# followed the fulfilled 302 unrouted as well). a proxy auto-config file is
# asked for every connection firefox makes, each hop, popup and speculative
# one included: one to an address off the public web, or to a name that does
# not resolve, goes to a dead proxy and is never sent. ipv6 is off in the
# browser, so the ipv4 ranges below (every one ipaddress.is_global calls
# not global, and multicast, as net.vet_ip refuses) cover what it connects to
OFF_WEB_V4 = (("0.0.0.0", "255.0.0.0"), ("10.0.0.0", "255.0.0.0"), ("100.64.0.0", "255.192.0.0"),
              ("127.0.0.0", "255.0.0.0"), ("169.254.0.0", "255.255.0.0"), ("172.16.0.0", "255.240.0.0"),
              ("192.0.0.0", "255.255.255.0"), ("192.0.2.0", "255.255.255.0"), ("192.168.0.0", "255.255.0.0"),
              ("198.18.0.0", "255.254.0.0"), ("198.51.100.0", "255.255.255.0"), ("203.0.113.0", "255.255.255.0"),
              ("224.0.0.0", "224.0.0.0"))
_DEAD_PROXY = "PROXY 127.0.0.1:1"
_PAC = f"""function FindProxyForURL(url, host) {{
  var ip = dnsResolve(host), nets = {json.dumps(OFF_WEB_V4)};
  if (!ip || ip.indexOf(":") != -1) return "{_DEAD_PROXY}";
  for (var i = 0; i < nets.length; i++) if (isInNet(ip, nets[i][0], nets[i][1])) return "{_DEAD_PROXY}";
  return "DIRECT";
}}"""
PREFS = {
    "network.proxy.type": 2,
    "network.proxy.autoconfig_url": "data:application/x-ns-proxy-autoconfig;base64,"
                                    + base64.b64encode(_PAC.encode()).decode(),
    # firefox sends localhost past any proxy, and may try direct when every proxy failed
    "network.proxy.allow_hijacking_localhost": True,
    "network.proxy.no_proxies_on": "",
    "network.proxy.failover_direct": False,
    "network.dns.disableIPv6": True,
    # no lookups or connections a page only hints at (<link rel=preconnect>,
    # dns-prefetch, link prefetch, the predictor): they skip the route
    "network.http.speculative-parallel-limit": 0,
    "network.dns.disablePrefetch": True,
    "network.dns.disablePrefetchFromHTTPS": True,
    "network.predictor.enabled": False,
    "network.prefetch-next": False,
    "network.early-hints.preconnect.enabled": False,
}


class _Guard:
    """the vetting verdicts of one context's requests, by scheme, host and
    port, and the tabs whose refusals it counts (a context is shared by every
    page of its site, so refusals are kept per tab)."""

    def __init__(self):
        self.verdicts = {}
        self.pending = {}
        self.tabs = {}

    async def why(self, url):
        """why `url` may not be asked for, UNRESOLVED when its host does not
        resolve, or "" when it may."""
        scheme = urlsplit(url).scheme.lower()
        if scheme in _INNER_SCHEMES:
            return ""
        if scheme in ("ws", "wss"):
            url = ("https" if scheme == "wss" else "http") + url[len(scheme):]
        if net.holds_onion(url):
            # judged whole, never by its host's verdict: an archive's copy of
            # a flagged onion page passed with the archive host's (review
            # 2026-10-31)
            return await _judge(url)
        parts = urlsplit(url)
        try:
            key = (parts.scheme.lower(), (parts.hostname or "").lower(), parts.port)
        except ValueError as e:
            return f"{url[:100]}: {e}"
        hit = self.verdicts.get(key)
        if hit is not None and time.monotonic() - hit[0] < GUARD_TTL_S:
            return hit[1]
        # one lookup for the requests a page sends at once to a new host
        task = self.pending.get(key)
        if task is None:
            task = self.pending[key] = asyncio.ensure_future(_judge(url))
            task.add_done_callback(lambda t: self.pending.pop(key) if self.pending.get(key) is t else None)
        why = await asyncio.shield(task)
        self.verdicts[key] = (time.monotonic(), why)
        return why


async def _judge(url):
    try:
        _, _, addresses = await net.vet_url(url)
    except net.UnsafeUrl as e:
        return str(e)
    except net.DNSError:
        return UNRESOLVED
    return "" if addresses else UNRESOLVED


async def _verdict(guard, url):
    try:
        return await guard.why(url)
    except Exception as e:  # noqa: BLE001 - a fault in the vetting refuses the request: none goes out unvetted
        log.warning("browser: vetting %s failed (%s); refused", url[:120], _first_line(e), exc_info=True)
        return f"vetting failed ({type(e).__name__})"


def _count_refusal(guard, request, why):
    """note a refusal on the tab that sent `request`; a main-frame navigation
    is kept apart, so that _visit can say the page led off the public web."""
    if not guard.tabs:
        return  # no page of this context is being rendered
    error, _ = _errors()
    try:
        frame = request.frame
        tab = guard.tabs.get(frame.page)
        main = request.is_navigation_request() and frame.parent_frame is None
    except error:
        return  # a service worker's request has no frame, and service workers are blocked
    if tab is not None:
        tab.refused.append(why)
        if main:
            tab.left = why


async def _guard_request(guard, route):
    url = route.request.url
    why = await _verdict(guard, url)
    if why == UNRESOLVED:
        log.debug("browser: %s does not resolve; failed as a dns failure", net.cut_onions(url[:120]))
    elif why:
        log.warning("browser: refused a request to %s: %s", net.cut_onions(url[:120]), why)
        _count_refusal(guard, route.request, why)
    try:
        if why == UNRESOLVED:
            await route.abort("namenotresolved")
        else:
            await (route.abort() if why else route.continue_())
    except Exception:  # noqa: BLE001 - the page or its context closed meanwhile: the request is moot
        log.debug("browser: request %s ended before it was answered", net.cut_onions(url[:120]))


async def _guard_socket(guard, ws):
    why = await _verdict(guard, ws.url)
    if why:
        if why == UNRESOLVED:
            log.debug("browser: websocket host of %s does not resolve; closed", net.cut_onions(ws.url[:120]))
        else:
            log.warning("browser: refused a websocket to %s: %s", net.cut_onions(ws.url[:120]), why)
        try:
            await ws.close(code=1008, reason="refused")
        except Exception:  # noqa: BLE001 - the page closed meanwhile: the socket is moot
            log.debug("browser: websocket %s ended before it was refused", net.cut_onions(ws.url[:120]))
        return
    ws.connect_to_server()


async def _guarded_context(browser, locale):
    """a new context whose every request and websocket goes through the
    guard, and that guard."""
    context = await browser.new_context(locale=locale, service_workers="block")
    guard = _Guard()
    await context.route("**/*", lambda route: _guard_request(guard, route))
    await context.route_web_socket("**/*", lambda ws: _guard_socket(guard, ws))
    return context, guard


async def _site(rt, browser, url, lang):
    """the context of url's site, made (with its stored cookies) when there
    is none; past MAX_CONTEXTS the least recently used idle one is closed."""
    s = _shared()
    key = site_of(url)
    site = s["contexts"].get(key)
    if site is not None:
        s["contexts"].move_to_end(key)
        return site
    locale = net.accept_language(lang or "en").split(",")[0]
    context, guard = await _guarded_context(browser, locale)
    path = _cookie_path(rt, key)
    stored = await asyncio.to_thread(_read_site_cookies, path)
    await _add_cookies(context, stored, key)
    site = s["contexts"].get(key)
    if site is not None:
        # another render made it meanwhile: one context per site
        await context.close()
        s["contexts"].move_to_end(key)
        return site
    site = s["contexts"][key] = _Site(key, context, locale, path, guard)
    log.info("browser: context for %s (%s, %d stored cookies)", key, locale, len(stored))
    for old_key in list(s["contexts"]):
        if len(s["contexts"]) <= MAX_CONTEXTS:
            break
        old = s["contexts"][old_key]
        if old.busy or old is site:
            continue
        del s["contexts"][old_key]
        try:
            await old.context.close()
        except Exception:  # noqa: BLE001 - a context that does not close is dropped anyway
            log.info("browser: closing the %s context failed", old_key, exc_info=True)
    return site


async def _snapshot(context):
    return {_key(c): c for c in await context.cookies()}


async def _save(site, before, user_agent):
    try:
        after = await _snapshot(site.context)
    except Exception as e:  # noqa: BLE001 - a context that died has nothing to save; the next one starts fresh
        log.info("browser: %s cookies not saved: %s", site.key, _first_line(e))
        return
    changed = [c for k, c in after.items() if before.get(k) != c]
    removed = before.keys() - after.keys()
    if changed or removed:
        await asyncio.to_thread(_write_site_cookies, site.path, changed, removed, user_agent)


# -- one page -------------------------------------------------------------------

class _Tab:
    """a page, and what its main frame was answered: every document response
    of a main-frame navigation, and a download when one started. dialogs are
    dismissed and popups closed, both noted. `refused` holds why the guard
    refused each of its requests, `left` why it refused the last main-frame
    navigation of the current visit."""

    def __init__(self, page):
        self.page = page
        self.responses = []
        self.download = None
        self.dismissed = []
        self.refused = []
        self.left = ""
        page.on("response", self._on_response)
        page.on("download", self._on_download)
        page.on("dialog", self._on_dialog)
        page.on("popup", self._on_popup)

    def _on_response(self, resp):
        try:
            if resp.request.resource_type != "document" or resp.frame != self.page.main_frame:
                return
        except Exception:  # noqa: BLE001 - a response of a frame or worker that is gone is none of the page's
            return
        self.responses.append(resp)

    async def _on_download(self, download):
        self.download = download.suggested_filename or download.url
        try:
            await download.cancel()
        except Exception:  # noqa: BLE001 - a download that cannot be cancelled ends with the context
            pass

    async def _on_dialog(self, dialog):
        self.dismissed.append(f"{dialog.type}: {dialog.message[:80]}")
        try:
            await dialog.dismiss()
        except Exception:  # noqa: BLE001 - a dialog that is gone needs no answer
            pass

    async def _on_popup(self, popup):
        self.dismissed.append(f"popup {popup.url[:80]}")
        try:
            await popup.close()
        except Exception:  # noqa: BLE001 - a popup that closed itself is fine
            pass

    def last(self):
        """the last main-frame document response that is no redirect (or the
        last redirect, when nothing came after it); None before any."""
        final = [r for r in self.responses if not 300 <= r.status < 400]
        return (final or self.responses or [None])[-1]


@dataclasses.dataclass
class _View:
    final_url: str
    status: int
    content_type: str
    html: str
    body: bytes
    cut: str
    wall: str
    notes: list
    source: str = ""


def _errors():
    from playwright.async_api import Error, TimeoutError as Timeout  # lazy: start-up time
    return Error, Timeout


def _first_line(e):
    text = str(e).strip()
    return (text.splitlines()[0] if text else type(e).__name__)[:200]


def _crashed(e):
    if type(e).__name__ == "TargetClosedError":
        return True
    msg = str(e).lower()
    return any(w in msg for w in ("has been closed", "target closed", "browser closed", "connection closed",
                                  "browser has disconnected", "pipe closed"))


async def _content(tab, until):
    """the rendered dom; a page in the middle of a navigation (a challenge
    reloading) is asked again until `until`, and once more past it when the
    read then finds it still navigating, after a wait of NAVIGATION_SETTLE_S
    at most. each read has READ_S. playwright serializes the dom in its
    utility world, out of the page scripts' reach, so content() is kept over
    an evaluate in the page's own world."""
    error, _ = _errors()
    last = False
    while True:
        try:
            async with asyncio.timeout(READ_S):
                return await tab.page.content()
        except TimeoutError:
            raise BrowserError(f"the page's scripts kept the browser from answering for {READ_S} s") from None
        except error as e:
            if last or tab.page.is_closed() or _crashed(e):
                raise
            if time.monotonic() >= until:
                # a navigation that began as the time ran out ended a harvest
                # with "Page.content: Unable to retrieve content because the
                # page is navigating" (2026-11-25): one more read once it settled
                if "navigating" not in str(e).lower():
                    raise
                last = True
            log.debug("browser: content not readable yet (%s)", _first_line(e))
            wait_s = NAVIGATION_SETTLE_S if last else max(0.5, until - time.monotonic())
            try:
                await tab.page.wait_for_load_state("domcontentloaded", timeout=wait_s * 1000)
            except error:
                await asyncio.sleep(0.3)
            if last:
                # the old document's state answers at once while the new one
                # is not committed yet
                await asyncio.sleep(NAVIGATION_PAUSE_S)


async def _settle(page, seconds):
    """give the page's scripts up to `seconds` to fetch what they build the
    page from; a page that never goes quiet is read as it stands."""
    if seconds <= 0:
        return
    error, _ = _errors()
    try:
        await page.wait_for_load_state("networkidle", timeout=seconds * 1000)
    except error as e:
        if _crashed(e):
            raise
        # still busy (an ad, a long poll): read as it stands


async def _vet(tab, url):
    """refuse a page the browser was redirected to off the public web: its
    url, and the address each main-frame response came from."""
    await net.vet_url(tab.page.url if tab.page.url.startswith("http") else url)
    for resp in list(tab.responses):
        try:
            addr = await resp.server_addr()
        except Exception:  # noqa: BLE001 - no address known (the cache, a closed response): its url was vetted
            continue
        if addr and addr.get("ipAddress"):
            net.vet_ip(resp.url, addr["ipAddress"])


def _status_of(tab, default):
    resp = tab.last()
    return resp.status if resp is not None else default


def _ctype(resp):
    return ((resp.headers.get("content-type") if resp is not None else "") or "").split(";")[0].strip().lower()


async def _document_view(tab, resp, status, ctype, notes, host, max_bytes):
    """a pdf (which the browser shows in pdf.js), json or text: the document
    itself out of the response, not the viewer around it."""
    error, _ = _errors()
    try:
        body = await resp.body()
    except error as e:
        if _crashed(e):
            raise
        raise BrowserError(f"{ctype} at {host} could not be read out of the browser ({_first_line(e)}); "
                           f"fetch it without route='browser'") from None
    cut = ""
    if len(body) > max_bytes:
        body, cut = body[:max_bytes], f"cut at {max_bytes} bytes (FETCH_MAX_BYTES)"
    return _View(tab.page.url, status, ctype, "", body, cut, "", notes)


def _net_failure(host, text):
    """the BrowserError text of a network failure firefox names in `text`
    (a goto's error), or ""."""
    m = _NET_ERROR.search(text or "")
    if m is None:
        return ""
    code = m.group(1)
    what = _NET_ERRORS.get(code) or ("a tls error" if code.startswith(("SSL_", "SEC_")) else "the load failed")
    return f"{host}: {what} ({code})"


async def _visit(tab, url, end, challenge_s, settle_s, nav_s, max_bytes, referer=None, again=True):
    """load `url` in the tab and wait out a challenge on it. a _View;
    BrowserError when nothing came back at all, or only firefox's error
    page. a wall whose button was pressed and that landed elsewhere has
    `url` loaded once more (`again`)."""
    error, timeout_error = _errors()
    page = tab.page
    notes = []
    tab.responses.clear()
    tab.download = None
    tab.left = ""
    host = urlsplit(url).hostname or url
    timeout = max(1.0, min(nav_s, end - time.monotonic()))
    try:
        await page.goto(url, wait_until="domcontentloaded", timeout=timeout * 1000, referer=referer)
    except timeout_error:
        if not tab.responses:
            raise BrowserError(f"{host} sent nothing within {timeout:.0f}s; worth a retry later") from None
        notes.append(f"the page did not finish loading within {timeout:.0f}s; read as it stood")
    except error as e:
        msg = _first_line(e)
        if _crashed(e):
            raise
        if tab.left:
            # the guard refused the document itself (a redirect hop, a
            # script's navigation): read() answers "refused:", which fetch
            # takes as final, where "could not load" sent it on to the
            # archives (2026-11-24)
            raise net.UnsafeUrl(f"the page led off the public web: {tab.left}") from None
        if "NS_ERROR_PROXY_CONNECTION_REFUSED" in msg:
            # PREFS' dead proxy: a hop the route never saw, not sent
            raise net.UnsafeUrl(f"{host} led to an address off the public web, or to a name that does not resolve, "
                                "past its first url (a redirect); not sent") from None
        if tab.download or "download" in msg.lower():
            raise BrowserError(_download_reason(tab, url)) from None
        failure = _net_failure(host, msg)
        if failure and all(300 <= r.status < 400 for r in tab.responses):
            # nothing but redirects came before it: firefox's own upgrade of
            # http://www.dmoz.org/ to https, then a host that does not resolve
            raise BrowserError(failure) from None
        if not tab.responses:
            raise BrowserError(f"the browser could not load {host}: {msg}") from None
        # a challenge that reloads interrupts the first navigation
        notes.append(f"the first load was cut short ({msg}); read what followed")
    if tab.download:
        raise BrowserError(_download_reason(tab, url))
    await _settle(page, min(settle_s, end - time.monotonic()))
    await _vet(tab, url)

    resp = tab.last()
    status = resp.status if resp is not None else 0
    ctype = _ctype(resp)
    if resp is not None and ctype and "html" not in ctype:
        return await _document_view(tab, resp, status, ctype, notes, host, max_bytes)

    html = await _content(tab, min(end, time.monotonic() + 10))
    if "neterror-page-title" in html[:4000]:
        code = (parse_qs(urlsplit(page.url).query).get("e") or ["?"])[0] if page.url.startswith("about:") else "?"
        raise BrowserError(f"{host}: the browser showed its own error page in place of the page (the load failed: {code})")
    wall = await asyncio.to_thread(challenge, status, page.url, html)
    pressed = ""
    if wall and not (waits(wall) and can_change(html)) and end - time.monotonic() > MIN_STEP_S:
        # nothing on the page will move by itself: its button, if it has one
        pressed = await _press(tab)
        if pressed:
            notes.append(f"pressed the wall's {pressed!r} button (a check the browser answers by itself)")
    if wall and ((waits(wall) and can_change(html)) or pressed) and end - time.monotonic() > 1:
        seen, started, first, first_status = len(tab.responses), time.monotonic(), wall, status
        stop = min(end, started + challenge_s)
        # a page is only taken once it holds still: a challenge that has just
        # reloaded shows an empty document for a moment
        while time.monotonic() < stop:
            await asyncio.sleep(POLL_S)
            try:
                html = await _content(tab, stop)
            except error as e:
                if _crashed(e):
                    raise
                continue
            status = _status_of(tab, status)
            if await asyncio.to_thread(challenge, status, page.url, html):
                if not pressed and time.monotonic() - started >= PRESS_AFTER_S and stop - time.monotonic() > MIN_STEP_S:
                    # a wall that waits on a click rather than a script
                    # (amazon's continue-shopping page)
                    pressed = await _press(tab)
                    if pressed:
                        notes.append(f"pressed the wall's {pressed!r} button after {time.monotonic() - started:.0f}s")
                continue
            await _settle(page, min(settle_s, stop - time.monotonic()))
            html = await _content(tab, min(end, time.monotonic() + 10))
            status = _status_of(tab, status)
            wall = await asyncio.to_thread(challenge, status, page.url, html)
            if not wall:
                break
        waited = time.monotonic() - started
        if wall:
            notes.append(f"still {wall!r} after {waited:.0f}s of waiting for its script")
        else:
            notes.append(f"a challenge ({first!r}, http {first_status}) cleared after {waited:.0f}s in the browser")
            if len(tab.responses) == seen and status in WALL_STATUSES:
                # the script replaced the page without a navigation: that
                # status is the challenge's, not the page's
                notes.append(f"the first answer was http {status}, a challenge its script replaced with the page")
                status = 200
        await _vet(tab, url)
        resp = tab.last()
        if not wall and resp is not None and _ctype(resp) and "html" not in _ctype(resp):
            # the challenge stood in front of a pdf or another document
            return await _document_view(tab, resp, status, _ctype(resp), notes, host, max_bytes)
        landed = page.url
        if pressed and not wall and again and not _same_page(landed, url) and end - time.monotonic() > MIN_STEP_S:
            # the button's form can land elsewhere (amazon's continue button
            # on its front page, 2026-11-24): the page asked for once more,
            # with the cookies the button set
            view = await _visit(tab, url, end, challenge_s, settle_s, nav_s, max_bytes, referer, again=False)
            view.notes[:0] = [*notes, f"the button led to {landed[:100]}; loaded the page asked for again"]
            return view
    elif not wall and can_change(html):
        # an app shell: its script fills it in after the load
        visible = await asyncio.to_thread(visible_text, html)
        stop = min(end, time.monotonic() + 2 * settle_s)
        while len(visible) < THIN_TEXT and time.monotonic() < stop:
            await asyncio.sleep(POLL_S)
            try:
                html = await _content(tab, stop)
            except error as e:
                if _crashed(e):
                    raise
                continue
            visible = await asyncio.to_thread(visible_text, html)
        status = _status_of(tab, status)
    if tab.dismissed:
        notes.append(f"dismissed {len(tab.dismissed)} dialog(s) or popup(s): {'; '.join(tab.dismissed[:2])}")
        tab.dismissed.clear()
    # the page may have moved on since the last check (an app shell's script,
    # a challenge's reload): no dom is read from a page that is not vetted
    await _vet(tab, url)
    source = ""
    resp = tab.last()
    if resp is not None:
        try:
            source = await resp.text()
        except Exception as e:  # noqa: BLE001 - no body kept for it (a replaced navigation): the dom stands alone
            if _crashed(e):
                raise
            log.debug("browser: the served html of %s is not available (%s)", host, _first_line(e))
    for what, text in (("its html", html), ("its served html", source)):
        if len(text) > MAX_HTML_CHARS:
            notes.append(f"{what} was cut at {MAX_HTML_CHARS:,} of {len(text):,} characters")
    return _View(page.url, status, ctype or "text/html", html[:MAX_HTML_CHARS], b"", "", wall, notes,
                 source[:MAX_HTML_CHARS])


async def _press(tab):
    """press the one button of a wall page that answers it (see _PRESS);
    its label, or "" when there is none to press."""
    error, _ = _errors()
    try:
        button = tab.page.get_by_role("button", name=_PRESS).first
        if not await button.count():
            return ""
        label = " ".join((await button.inner_text(timeout=1000)).split())
        await button.click(timeout=3000)
        return label
    except error as e:
        if _crashed(e):
            raise
        log.info("browser: the wall's button could not be pressed (%s)", _first_line(e))
        return ""


def _download_reason(tab, url):
    name = str(tab.download or url)
    if name.lower().split("?")[0].endswith(".pdf"):
        return "pdf: the browser was handed a file download; use fetch without route='browser' (it reads pdfs itself)"
    return f"the url is a file download ({name[:80]}), which the browser does not read; use fetch without route='browser'"


def _write_identity(path, ua):
    try:
        with state.file_lock(path):
            state.write_json_atomic(path, {"version": 1, "user_agent": ua, "seen": time.time()})
    except (state.StateUnavailable, OSError) as e:
        log.info("browser: could not keep the user agent (%s)", e)


async def _user_agent(rt, page):
    s = _shared()
    if s["ua"]:
        return s["ua"]
    try:
        ua = await page.evaluate("navigator.userAgent")
    except Exception:  # noqa: BLE001 - asked again on the next render
        return ""
    s["ua"] = ua
    await asyncio.to_thread(_write_identity, Path(rt.http.cookie_dir) / "browser-identity.json", ua)
    return ua


async def user_agent(rt):
    """the browser's user agent: this process's, or the last one any process
    saw ("" before the browser ever ran). a curl session that sends cookies
    harvested from the browser should send it too (see harvest)."""
    if _state["ua"]:
        return _state["ua"]
    try:
        obj = await asyncio.to_thread(state.read_json, Path(rt.http.cookie_dir) / "browser-identity.json", 1)
    except state.StateUnavailable:
        return ""
    return (obj or {}).get("user_agent", "")


async def _render_on(rt, site, url, lang, warmup, challenge_s, end, tap=None):
    config = rt.config
    settle_s = float(config.BROWSER_WAIT_S)
    nav_s = float(config.TIMEOUT_S) + 15
    max_bytes = int(config.FETCH_MAX_BYTES)

    async def visit(target, referer=None):
        return await _visit(tab, target, end, challenge_s, settle_s, nav_s, max_bytes, referer)

    before = await _snapshot(site.context)
    page = await site.context.new_page()
    tab = _Tab(page)
    site.guard.tabs[page] = tab
    if tap is not None:
        tap.attach(page)
    ua = ""
    try:
        ua = await _user_agent(rt, page)
        view = await visit(url)
        notes = list(view.notes)
        locale = net.accept_language(lang or "en").split(",")[0]
        if locale != site.locale:
            notes.append(f"the browser kept its {site.locale} locale for {site.key} (one identity per site)")
        signin = not view.body and login_redirect(url, view.final_url)
        if warmup and not view.body and (view.wall or signin or view.status in WARMUP_STATUSES):
            why = view.wall or (f"a sign-in page ({view.final_url[:100]})" if signin else f"http {view.status}")
            origin = origin_of(url)
            if end - time.monotonic() < 2 * MIN_STEP_S:
                notes.append(f"first render: {why}; no time left to warm up on {origin}")
            else:
                try:
                    if not _same_page(origin, url):
                        front = await visit(origin)
                        notes.append(f"first render: {why}; warmed up on {origin} (http {front.status}"
                                     f"{', ' + front.wall if front.wall else ''}) and loaded the page again")
                        # a person looks at the front page a moment before going on
                        await asyncio.sleep(min(random.uniform(1.0, 2.5), max(0.0, end - time.monotonic() - MIN_STEP_S)))
                        again = await visit(url, referer=origin)
                    else:
                        notes.append(f"first render: {why}; loaded it again with the cookies it set")
                        again = await visit(url)
                except (BrowserError, net.UnsafeUrl) as e:
                    # a front page whose redirect the guard refused is a failed
                    # warm-up: as a refusal it ended the read as final and kept
                    # the archives from being tried (2026-11-24)
                    notes.append(f"the warm-up failed ({e}); the first render stands")
                else:
                    view = again
                    notes.extend(view.notes)
                    signin = not view.body and login_redirect(url, view.final_url)
        if tap is not None:
            await tap.linger(page, end)
        if tab.refused:
            notes.append(f"{len(tab.refused)} of its requests were refused: they led off the public web")
        cookies = await site.context.cookies()
    finally:
        site.guard.tabs.pop(page, None)
        try:
            await page.close()
        except Exception:  # noqa: BLE001 - a page of a dead context is gone already
            pass
        await _save(site, before, ua)
    wall = view.wall or (f"a sign-in page ({view.final_url[:120]})" if signin else "")
    return Rendered(url=url, final_url=view.final_url, status=view.status, html=view.html,
                    cookies=for_site(cookies, site.key), user_agent=ua, notes=notes,
                    content_type=view.content_type, body=view.body, cut=view.cut, wall=wall, source=view.source)


async def render(rt, url, lang=None, *, warmup=True, wait_s=None, budget_s=None, tap=None):
    """`url` rendered in the browser, as a Rendered. `wait_s` is how long a
    challenge on the page may take to clear (BROWSER_CHALLENGE_S), `budget_s`
    the bound of the whole render, warm-up included (RENDER_BUDGET_S).
    `warmup=False` takes the first render as it is. `tap` watches the page:
    tap.attach(page) before the first load, `await tap.linger(page, end)`
    after the last, while the page is still open (inspect_tool's capture).

    raises net.UnsafeUrl for a url off the public web (the page's own
    redirects included) and BrowserError when nothing could be rendered: not
    installed, not started, no answer, a file download. a page that is still
    a wall after every wait comes back with `wall` set, not as an error."""
    await net.vet_url(url)
    challenge_s = float(wait_s if wait_s is not None else rt.config.BROWSER_CHALLENGE_S)
    budget = float(budget_s if budget_s is not None else RENDER_BUDGET_S)
    end = time.monotonic() + budget
    missing = await ensure_installed(min(DOWNLOAD_WAIT_S, budget))
    if missing:
        raise BrowserError(missing)
    s = _shared()
    error, _ = _errors()
    async with s["slots"]:
        for attempt in (1, 2):
            browser = await _browser(rt, end)
            try:
                site = await _site(rt, browser, url, lang)
            except error as e:
                if attempt == 1 and (_crashed(e) or not browser.is_connected()):
                    await _drop_after_crash(s, browser, e)
                    continue
                raise BrowserError(f"the browser could not open a page: {_first_line(e)}") from None
            site.busy += 1
            try:
                return await _render_on(rt, site, url, lang, warmup, challenge_s, end, tap)
            except error as e:
                if _crashed(e) or not browser.is_connected():
                    if attempt == 1 and end - time.monotonic() > 2 * MIN_STEP_S:
                        await _drop_after_crash(s, browser, e)
                        continue
                    raise BrowserError(f"the browser closed during the render ({_first_line(e)}); "
                                       f"the next read starts it again") from None
                raise BrowserError(f"the render failed: {_first_line(e)}") from None
            finally:
                site.busy -= 1
    raise BrowserError("the browser closed twice during the render; retry later")


# -- what the rest of weltsuche calls -------------------------------------------------

async def read(rt, url, lang, raw, document, *, warmup=True):
    """the page rendered by the browser, as a Page built by `document` (the
    fetch module's _document). failures come back in `error`: "refused:" off
    the public web, "blocked:" a wall or a sign-in page that stayed one after
    the waits and the warm-up, "browser route:" no render at all."""
    try:
        r = await render(rt, url, lang, warmup=warmup)
    except net.UnsafeUrl as e:
        return Page(url=url, error=f"refused: {e}")
    except net.DNSError as e:
        # vet_url raises it for a name that does not resolve; it ended the
        # route as an internal error (review 2026-11-25)
        return Page(url=url, error=f"network error: {net.describe(e)}")
    except BrowserError as e:
        return Page(url=url, error=f"browser route: {e}")
    host = urlsplit(r.final_url).hostname or ""
    notes = [f"rendered in a real browser (camoufox, {host})", *r.notes]
    via = r.final_url if r.final_url != url else ""
    if r.wall:
        via = _bare(via)
        if r.wall.startswith("a sign-in page"):
            error = (f"blocked: the site sends a real browser to {r.wall[2:]} instead: it shows this page to "
                     f"accounts only (the notes say what the browser tried)")
        else:
            error = f"blocked: still a bot wall in a real browser ({r.wall}); the notes say what it tried"
        return Page(url=url, via=via, status=r.status, notes=notes, error=error)
    body = r.body or r.html.encode("utf-8")
    ctype = r.content_type if r.body else "text/html; charset=utf-8"
    page = await asyncio.to_thread(document, url, r.final_url, r.status, ctype, body, r.cut, raw)
    if page.error:
        return page.model_copy(update={"via": _bare(page.via), "notes": [*notes, *page.notes]})
    return page.model_copy(update={"via": via or "browser", "notes": [*notes, *page.notes]})


def _bare(url):
    """where a failed read ended, without its query and fragment: the
    address is worth naming, its tokens are not, and a model took a long
    captcha address for one to open (2026-10-31 copy, here since
    2026-11-24)."""
    return urlsplit(url)._replace(query="", fragment="").geturl() if url else url


async def harvest(rt, url, session, lang=None, *, warmup=True, budget_s=None):
    """render `url` (usually the site's front page) and copy the browser's
    cookies for that site into the curl session named `session`; returns how
    many were copied. raises BrowserError when the browser met a wall itself
    (its cookies would not pass either) or could not render, net.UnsafeUrl
    off the public web.

    the cookies belong to a firefox: send them from a firefox session with
    the browser's own user agent, or the site sees a cookie change hands:
        name = rt.http.session_name("ebay", "firefox")     # "ebay@firefox"
        await browser.harvest(rt, "https://www.ebay.de/", name)
        await rt.http.get("ebay", url, lang="de", impersonate="firefox",
                          extra_headers={"User-Agent": await browser.user_agent(rt)})
    """
    r = await render(rt, url, lang, warmup=warmup, budget_s=budget_s)
    if r.wall:
        raise BrowserError(f"the browser met {r.wall} on {url} itself; its cookies would not pass either")
    if not r.cookies:
        return 0
    importer = getattr(rt.http, "import_cookies", None)
    if importer is not None:
        # net.Http.import_cookies takes the browser's own cookie shape
        taken = await importer(session, r.cookies)
    else:
        s = rt.http.session(session)
        before = net._snapshot(s.cookies.jar)
        for entry in (to_jar(c) for c in r.cookies):
            s.cookies.jar.set_cookie(jar_cookie(entry))
        await rt.http.save_cookies(session, before)
        taken = len(r.cookies)
    log.info("browser: harvested %d of %d cookies of %s into %s", taken, len(r.cookies), site_of(url), session)
    return taken


def summary():
    """one line on the browser's state, for a status reply."""
    if not _installed():
        return "not downloaded yet (downloads itself on first use)"
    if not running():
        return "ready (starts on first use)"
    sites = list(_state["contexts"])
    return f"running, contexts for {', '.join(sites[:MAX_CONTEXTS])}" if sites else "running"
