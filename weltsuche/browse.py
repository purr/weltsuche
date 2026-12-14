"""interactive browsing in weltsuche's camoufox, the browse tool: open opens
a page in a session of its own, the steps between click, type, select,
scroll and go on by the element refs of the page's aria snapshot, close
ends the session and hands its cookies to http_request.

a session is one browser context: its tabs share cookies, the site's stored
browser cookies are loaded at the start, and nothing it sets is written back
to the cookie files the other routes use. every request its pages make is
vetted as a fetch's (browser._guarded_context). refs are playwright's aria
refs ("e8", "f1e3" inside a frame), shown with the tab's document generation
("g2:e8"): once a tab loaded a new document, the refs of the old one are
refused at once, never matched to whatever now carries that ref. a password
field is typed into only with BROWSE_PASSWORDS; a captcha is reported and
never clicked or typed into; a download the page starts is cancelled and
named, for the download tool."""

import asyncio
import logging
import os
import re
import secrets
import time
from pathlib import Path
from typing import Literal, get_args

from curl_cffi.requests.exceptions import RequestException

from . import browser, net, proc, state
from . import request as request_mod
from .models import BrowseReply, BrowseTab

log = logging.getLogger("weltsuche.browse")

# the browse tool's actions: open and close a session, and the steps in it (ACTIONS)
Step = Literal["open", "view", "click", "hover", "fill", "type", "press", "select", "check", "uncheck", "scroll", "goto",
               "back", "forward", "reload", "wait", "tab", "close_tab", "screenshot", "close"]
ACTIONS = tuple(a for a in get_args(Step) if a not in ("open", "close"))
_NEEDS_REF = ("click", "hover", "fill", "select", "check", "uncheck")
_NAVIGATES = ("goto", "back", "forward", "reload")

_REF = re.compile(r"g(\d+):((?:f\d+)?e\d+)")
_SNAPSHOT_REF = re.compile(r"\[ref=((?:f\d+)?e\d+)\]")
# a captcha's frame or element: a click or a key there is a person's to give
_CAPTCHA = re.compile(r"captcha|recaptcha|hcaptcha|turnstile|challenges\.cloudflare\.com|challenge-platform|arkoselabs|"
                      r"funcaptcha|geetest|not a robot|kein roboter|pas un robot|no soy un robot|security check|"
                      r"verify you are human|human verification", re.I)
# the focused element of the page, through its frames: [its type, its frame's address], for type and press
# without a ref (_focused)
_FOCUSED = """() => { const e = document.activeElement;
  return [(e && e.type || '').toLowerCase(), e && e.tagName === 'IFRAME' ? (e.src || 'iframe') : '', location.href]; }"""
# the page's scripts get this long to fetch what an action changed
SETTLE_S = 2.5
# how long one aria snapshot may take
SNAPSHOT_S = 10
# a camoufox session's cookies ride on curl's firefox fingerprint (as inspect's)
HANDOFF_PROFILE = "firefox"
# a screenshot's name in browse/: the pid of the process whose session took
# it, the session, its number. one named before the pid went in has only
# its age to tell a dead session's, and goes after LEGACY_SHOT_S
_SHOT = re.compile(r"(?:(\d+)-)?[0-9a-f]{8}-\d+\.png")
LEGACY_SHOT_S = 86400


class Refused(Exception):
    """an action refused or failed; its message is the reply's error."""


class _Session:
    def __init__(self, sid, context, guard):
        self.id, self.context, self.guard = sid, context, guard
        self.tabs = {}  # tab id: page
        self.ids = {}  # page: tab id
        self.generation = {}  # page: count of documents it loaded
        self.statuses = {}  # page: status of its last main document
        self.snapshots = {}  # page: the last snapshot, refs as playwright writes them
        self.current = ""
        self.used = time.monotonic()
        self.lock = asyncio.Lock()
        self.notes = []
        self.next_tab = 1
        self.shots = []
        self.password_typed = False
        self.max_tabs = 1
        # a tab weltsuche opens itself (goto into tab "new"), which is no popup to note
        self.opening = False

    def adopt(self, page):
        """a page of the context (the first one, a popup) as a tab, made
        current; past max_tabs it is closed and named. a page adopted
        already (new_page's own call, then the context's event) stays one tab."""
        if page in self.ids:
            return
        if len(self.tabs) >= self.max_tabs:
            self.notes.append(f"a popup to {page.url[:120]} was closed: the session holds {self.max_tabs} tabs "
                              f"(BROWSE_TABS); close_tab one first")
            asyncio.ensure_future(_quietly(page.close()))
            return
        tid = f"t{self.next_tab}"
        self.next_tab += 1
        self.tabs[tid], self.ids[page], self.generation[page] = page, tid, 1
        self.guard.tabs[page] = _Refusals()
        if self.current and not self.opening:
            self.notes.append(f"the page opened tab {tid} ({page.url[:120]}); it is the current tab now")
        self.current = tid
        page.on("domcontentloaded", lambda: self._new_document(page))
        page.on("response", lambda resp: self._response(page, resp))
        page.on("dialog", lambda dialog: asyncio.ensure_future(self._dialog(dialog)))
        page.on("download", lambda download: asyncio.ensure_future(self._download(download)))
        page.on("close", lambda: self._closed(page))

    def _new_document(self, page):
        self.generation[page] = self.generation.get(page, 0) + 1
        self.snapshots.pop(page, None)

    def _response(self, page, resp):
        try:
            if resp.request.resource_type == "document" and resp.frame == page.main_frame:
                self.statuses[page] = resp.status
        except Exception:  # noqa: BLE001 - a response of a frame that is gone is none of the tab's
            pass

    async def _dialog(self, dialog):
        self.notes.append(f"a {dialog.type} dialog was dismissed: {dialog.message[:200]}")
        await _quietly(dialog.dismiss())

    async def _download(self, download):
        self.notes.append(f"the page started a download of {download.suggested_filename!r} from "
                          f"{download.url[:300]}; it was cancelled, the download tool fetches it")
        await _quietly(download.cancel())

    def _closed(self, page):
        tid = self.ids.pop(page, None)
        self.tabs.pop(tid, None)
        self.guard.tabs.pop(page, None)
        if tid == self.current:
            self.current = next(reversed(self.tabs), "")

    def page(self, tid=None):
        tid = tid or self.current
        page = self.tabs.get(tid)
        if page is None:
            raise Refused(f"no tab {tid!r} in session {self.id}; its tabs are {', '.join(self.tabs) or 'none'}")
        return page


class _Refusals:
    """what browser._count_refusal writes for a page: why the guard refused
    its requests, and its last main-frame navigation."""

    def __init__(self):
        self.refused, self.left = [], ""


async def _quietly(work):
    try:
        await work
    except Exception:  # noqa: BLE001 - the page or dialog is gone already: nothing left to do
        pass


class Browsing:
    """the browse sessions of one process."""

    def __init__(self, rt):
        self.rt = rt
        self.sessions = {}
        self.shot_dir = Path(rt.data_dir) / "browse"
        if self.shot_dir.is_dir():
            clear_shots(self.shot_dir)

    @property
    def config(self):
        return self.rt.config

    async def open(self, url, lang=None):
        await self._reap()
        if len(self.sessions) >= self.config.BROWSE_SESSIONS:
            return BrowseReply(error=f"refused: {len(self.sessions)} sessions are open ({', '.join(self.sessions)}), "
                                     f"BROWSE_SESSIONS; close one first (browse action close)")
        try:
            await net.vet_url(url)
        except (net.UnsafeUrl, RequestException) as e:
            # a name that does not resolve is curl's DNSError, no UnsafeUrl: it ended the call as a bug
            return BrowseReply(error=f"refused: {e}")
        try:
            missing = await browser.ensure_installed(keep_free_mb=self.config.DISK_KEEP_FREE_MB)
            if missing:
                return BrowseReply(error=missing)
            b = await browser._browser(self.rt, time.monotonic() + browser.START_TIMEOUT_S)
            locale = net.accept_language(lang or "en").split(",")[0]
            context, guard = await browser._guarded_context(b, locale)
        except (net.UnsafeUrl, browser.BrowserError) as e:
            return BrowseReply(error=str(e))
        site = browser.site_of(url)
        stored = await asyncio.to_thread(browser._read_site_cookies, browser._cookie_path(self.rt, site))
        await browser._add_cookies(context, stored, site)
        session = _Session(secrets.token_hex(4), context, guard)
        session.max_tabs = self.config.BROWSE_TABS
        self.sessions[session.id] = session
        context.on("page", session.adopt)
        async with session.lock:
            try:
                page = await context.new_page()
                session.adopt(page)  # the context's page event may come later
                notes = await self._goto(session, page, url)
                return await self._view(session, page, notes=notes)
            except (*browser._errors(), Refused, browser.BrowserError) as e:
                reply = await self._failed(session, e)
                if not reply.tabs:
                    # nothing was loaded: a session left open filled BROWSE_SESSIONS with nothing to browse
                    await self._drop(session)
                    reply.session = ""
                return reply
            except BaseException:
                await self._drop(session)
                raise

    async def _drop(self, session):
        """end a session open could not load a page in, unless the browser's crash ended it already."""
        if self.sessions.pop(session.id, None) is not None:
            await self._end(session)

    async def act(self, sid, action, ref=None, text=None, url=None, tab=None, offset=0):
        await self._reap()
        session = self.sessions.get(sid or "")
        if session is None:
            return BrowseReply(session=sid or "", error=f"no browse session {sid!r}; open ones: "
                                                        f"{', '.join(self.sessions) or 'none'}; browse action open starts one")
        async with session.lock:
            session.used = time.monotonic()
            try:
                return await self._act(session, action, ref, text, url, tab, offset)
            except Refused as e:
                if session.current not in session.tabs:
                    return BrowseReply(session=session.id, error=str(e))
                return await self._view(session, session.page(), error=str(e))
            except (*browser._errors(), browser.BrowserError) as e:
                return await self._failed(session, e)

    async def _act(self, session, action, ref, text, url, tab, offset):
        timeout = float(self.config.BROWSE_ACTION_S) * 1000
        if action == "tab":
            session.current = session.ids[session.page(tab)]
            return await self._view(session, session.page())
        if action == "close_tab":
            page = session.page(tab)
            if len(session.tabs) == 1:
                raise Refused("refused: that is the session's last tab; browse action close ends the session")
            await page.close()
            session._closed(page)
            return await self._view(session, session.page(), notes=[f"tab {tab or 'current'} closed"])
        if action == "goto" and tab == "new":
            if len(session.tabs) >= session.max_tabs:
                raise Refused(f"refused: the session holds {session.max_tabs} tabs (BROWSE_TABS); close_tab one first")
            session.opening = True
            try:
                fresh = await session.context.new_page()
                # the context's page event may come after new_page returns; adopted here as weltsuche's own
                session.adopt(fresh)
            finally:
                session.opening = False
            tab = session.ids.get(fresh)
            if tab is None:
                raise Refused(f"refused: the session holds {session.max_tabs} tabs (BROWSE_TABS); close_tab one first")
        page = session.page(tab)
        session.current = session.ids[page]
        notes = []
        if action == "view":
            return await self._view(session, page, offset=offset)
        if action == "screenshot":
            return await self._screenshot(session, page)
        if action == "goto":
            if not url:
                raise Refused("refused: goto needs url")
            notes = await self._goto(session, page, url)
            return await self._view(session, page, notes=notes)
        if action in _NAVIGATES:
            nav = {"back": page.go_back, "forward": page.go_forward, "reload": page.reload}[action]
            resp = await nav(timeout=float(self.config.BROWSE_NAV_S) * 1000, wait_until="domcontentloaded")
            if resp is None and action != "reload":
                notes.append(f"no page to go {action} to")
            notes += await self._settled(page)
            return await self._view(session, page, notes=notes)
        if action == "wait":
            if text:
                try:
                    await page.get_by_text(text).first.wait_for(timeout=float(self.config.BROWSE_NAV_S) * 1000)
                except browser._errors()[1]:
                    notes.append(f"{text!r} did not appear within {self.config.BROWSE_NAV_S}s")
            else:
                await asyncio.sleep(SETTLE_S)
            return await self._view(session, page, notes=notes)
        if action == "scroll" and not ref:
            down = (text or "down").lower() != "up"
            await page.mouse.wheel(0, 900 if down else -900)
            notes += await self._settled(page)
            return await self._view(session, page, notes=notes)
        if action in ("type", "press", "select") and not text:
            raise Refused(f"refused: {action} needs text ({'the key: Enter, Tab, ArrowDown, Control+a' if action == 'press' else 'the option label or value' if action == 'select' else 'what to type'})")
        if action not in ACTIONS:
            raise Refused(f"refused: no action {action!r}; the actions are {', '.join(ACTIONS)}")
        if action not in _NEEDS_REF and not ref:
            # type and press without a ref go to the element that has the focus, checked as a ref's element is
            await self._focused(session, page)
            await (page.keyboard.type(text, delay=40) if action == "type" else page.keyboard.press(text))
        else:
            locator = await self._element(session, page, ref, action)
            if action == "click":
                await locator.click(timeout=timeout)
            elif action == "hover":
                await locator.hover(timeout=timeout)
            elif action == "fill":
                await locator.fill(text or "", timeout=timeout)
            elif action == "type":
                await locator.press_sequentially(text, delay=40, timeout=timeout)
            elif action == "press":
                await locator.press(text, timeout=timeout)
            elif action == "select":
                await locator.select_option(text, timeout=timeout)
            elif action in ("check", "uncheck"):
                await getattr(locator, action)(timeout=timeout)
            else:  # scroll to the element
                await locator.scroll_into_view_if_needed(timeout=timeout)
        notes += await self._settled(session.page())
        return await self._view(session, session.page(), notes=notes)

    async def _element(self, session, page, ref, action):
        """the locator of a view's ref, refused when it is stale, a captcha's,
        or a password field (unless BROWSE_PASSWORDS)."""
        m = _REF.fullmatch((ref or "").strip())
        if m is None:
            raise Refused(f"refused: {action} needs ref, one of the view's refs (like g2:e8), not {ref!r}")
        generation, aria = int(m[1]), m[2]
        if generation != session.generation.get(page):
            raise Refused(f"refused: ref {ref} is of an earlier page of this tab (the page is g"
                          f"{session.generation.get(page)} now); take a ref of the view below")
        line = next((ln for ln in (session.snapshots.get(page) or "").splitlines() if f"[ref={aria}]" in ln), None)
        if line is None:
            raise Refused(f"refused: ref {ref} is not in the last view of this tab; take a ref of the view below")
        locator = page.locator(f"aria-ref={aria}")
        try:
            kind, where, src = await locator.evaluate(
                "e => [(e.type || '').toLowerCase(), e.ownerDocument.location.href, "
                "e.tagName === 'IFRAME' ? (e.src || '') : '']", timeout=float(self.config.BROWSE_ACTION_S) * 1000)
        except browser._errors()[0] as e:
            if browser._crashed(e):
                raise
            raise Refused(f"ref {ref} is no longer on the page ({browser._first_line(e)}); take a ref of the view "
                          f"below") from None
        # an iframe's own element names its captcha only in its address
        if _CAPTCHA.search(line) or _CAPTCHA.search(where) or _CAPTCHA.search(src):
            raise Refused(f"refused: {ref} is part of a captcha; weltsuche never solves or clicks one. a person solves "
                          f"it in their own browser, or another route reads the page")
        if kind == "password" and action in ("fill", "type", "press"):
            self._password(session)
        return locator

    def _password(self, session):
        if not self.config.BROWSE_PASSWORDS:
            raise Refused("refused: a password field; typing into one is off (BROWSE_PASSWORDS). a login is the "
                          "user's to do in their own browser")
        session.password_typed = True

    async def _focused(self, session, page):
        """refuse a key typed into the focused element when it is a captcha's
        or a password field: a click on a ref focused it, and type or press
        without a ref then went past the checks of _element. the focus is
        followed into frames, where the captcha widgets live."""
        frame = page.main_frame
        for _ in range(8):  # frames nest a few deep at most; a page that nests more is refused below
            try:
                kind, src, where = await frame.evaluate(_FOCUSED)
            except browser._errors()[0] as e:
                if browser._crashed(e):
                    raise
                raise Refused(f"refused: the focused element cannot be checked ({browser._first_line(e)}); give "
                              f"ref") from None
            if _CAPTCHA.search(src) or _CAPTCHA.search(where):
                raise Refused("refused: the focus is in a captcha; weltsuche never solves or types into one")
            if not src:
                if kind == "password":
                    self._password(session)
                return
            inner = None
            for child in frame.child_frames:
                try:
                    # only the frame on the focus's way holds a document with the focus
                    if await child.evaluate("() => document.hasFocus()"):
                        inner = child
                        break
                except browser._errors()[0] as e:
                    if browser._crashed(e):
                        raise
                    continue  # a frame gone meanwhile holds no focus
            if inner is None:
                return  # the focused frame has no document yet, which takes no keys
            frame = inner
        raise Refused("refused: the focus is nested too deep in frames to check; give ref")

    async def _goto(self, session, page, url):
        """load `url` in the tab, and wait out a javascript challenge on it.
        the notes on the load."""
        try:
            await net.vet_url(url)
        except (net.UnsafeUrl, RequestException) as e:
            raise Refused(f"refused: {e}") from None
        error, timeout = browser._errors()
        notes = []
        refusals = session.guard.tabs.get(page)
        if refusals is not None:
            refusals.left = ""
        try:
            await page.goto(url, timeout=float(self.config.BROWSE_NAV_S) * 1000, wait_until="domcontentloaded")
        except timeout:
            notes.append(f"still loading after {self.config.BROWSE_NAV_S}s (BROWSE_NAV_S); shown as it stands")
        except error as e:
            if browser._crashed(e):
                raise
            if refusals is not None and refusals.left:
                raise Refused(f"refused: the page led off the public web ({refusals.left})") from None
            failure = browser._net_failure(net.brief_url(url), str(e))
            raise Refused(failure or f"the page did not load: {browser._first_line(e)}") from None
        return notes + await self._settled(page)

    async def _settled(self, page):
        """the page after an action: its scripts given SETTLE_S, a javascript
        challenge on it BROWSER_CHALLENGE_S to clear itself."""
        if page.is_closed():
            return []
        await browser._settle(page, SETTLE_S)
        end = time.monotonic() + float(self.config.BROWSER_CHALLENGE_S)
        wall = await self._wall(page)
        waited = False
        while wall and browser.waits(wall) and time.monotonic() < end:
            waited = True
            await asyncio.sleep(browser.POLL_S)
            wall = await self._wall(page)
        return [f"waited for a javascript challenge to clear; {'it stands: ' + wall if wall else 'it cleared'}"] \
            if waited else []

    async def _wall(self, page):
        try:
            html = await asyncio.wait_for(page.content(), browser.READ_S)
        except (TimeoutError, browser._errors()[0]) as e:
            if isinstance(e, browser._errors()[0]) and browser._crashed(e):
                raise
            return ""  # mid-navigation: the next look reads the new page
        return browser.challenge(0, page.url, html)

    async def _view(self, session, page, offset=0, notes=(), error=""):
        """the reply: the tab's page as an aria snapshot, refs with its
        generation, cut at BROWSE_SNAPSHOT_CHARS from `offset`."""
        reply = BrowseReply(session=session.id, tab=session.ids.get(page, ""), error=error,
                            notes=[*notes, *session.notes])
        session.notes.clear()
        reply.tabs = [BrowseTab(id=tid, url=p.url, current=tid == session.current) for tid, p in session.tabs.items()]
        reply.url, reply.status = page.url, session.statuses.get(page, 0)
        error_types = browser._errors()
        try:
            reply.title = await page.title()
            snapshot = await page.locator("body").aria_snapshot(mode="ai", timeout=SNAPSHOT_S * 1000)
        except error_types as e:
            if browser._crashed(e):
                raise
            reply.notes.append(f"no snapshot of the page ({browser._first_line(e)}); view again in a moment")
            return reply
        session.snapshots[page] = snapshot
        generation = session.generation.get(page, 1)
        shown = _SNAPSHOT_REF.sub(lambda m: f"[ref=g{generation}:{m[1]}]", snapshot)
        limit = int(self.config.BROWSE_SNAPSHOT_CHARS)
        part = shown[offset:offset + limit]
        if offset + limit < len(shown):
            # cut at a line, so no ref is cut in half
            cut = part.rfind("\n")
            part = part[:cut] if cut > limit // 2 else part
            reply.next_offset = offset + len(part) + 1
        reply.snapshot = part
        wall = await self._wall(page)
        if wall:
            reply.wall = wall
            if not browser.waits(wall):
                reply.notes.append("the page is a wall or a captcha: weltsuche never solves or clicks one; fetch "
                                   "with its rescues, or a person in their own browser, gets past it")
        refusals = session.guard.tabs.get(page)
        if refusals is not None and refusals.refused:
            reply.notes.append(f"{len(refusals.refused)} of the page's requests were refused: they led off the "
                               f"public web")
            refusals.refused.clear()
        for tab in reply.tabs:
            if tab.current:
                tab.title = reply.title
        return reply

    async def _screenshot(self, session, page):
        self.shot_dir.mkdir(parents=True, exist_ok=True)
        path = self.shot_dir / f"{os.getpid()}-{session.id}-{len(session.shots) + 1}.png"
        await page.screenshot(path=str(path), timeout=float(self.config.BROWSE_ACTION_S) * 1000)
        session.shots.append(path)
        reply = await self._view(session, page)
        reply.screenshot = str(path)
        reply.notes.append("the screenshot is deleted when the session closes")
        return reply

    async def close(self, sid):
        session = self.sessions.pop(sid or "", None)
        if session is None:
            return BrowseReply(session=sid or "", error=f"no browse session {sid!r}; open ones: "
                                                        f"{', '.join(self.sessions) or 'none'}")
        async with session.lock:
            return await self._end(session)

    async def _end(self, session):
        """close the session, its cookies first into the http_request session
        browse-<id>: a login typed in it (BROWSE_PASSWORDS) stays in this
        process and goes to its sites alone (net.Http.import_cookies)."""
        reply = BrowseReply(session=session.id, notes=list(session.notes))
        name = f"browse-{session.id}"
        try:
            cookies = await session.context.cookies()
            if session.tabs:
                reply.user_agent = await browser._user_agent(self.rt, session.page())
            jar = self.rt.http.session_name(request_mod.jar_name(name), HANDOFF_PROFILE)
            taken = await self.rt.http.import_cookies(jar, cookies, login=session.password_typed)
            if taken:
                reply.cookies_session = name
                reply.notes.append(f"{taken} cookies of the session went to http_request: session {name!r} with "
                                   f"profile {HANDOFF_PROFILE!r} sends them, user_agent the browser's"
                                   + (", to the login's sites alone, in this process only" if session.password_typed
                                      else ""))
        except Exception as e:  # noqa: BLE001 - a context the browser lost has no cookies to hand on
            reply.notes.append(f"its cookies were not handed on ({browser._first_line(e)})")
        await _quietly(session.context.close())
        _remove_shots(session)
        reply.notes.append("the session is closed")
        return reply

    async def _failed(self, session, e):
        if browser._crashed(e):
            self.sessions.pop(session.id, None)
            await _quietly(session.context.close())
            # the crash dropped the session, and with it the only list of its screenshots (2026-12-10)
            _remove_shots(session)
            return BrowseReply(session=session.id, error=f"the browser closed ({browser._first_line(e)}); the session "
                                                         f"is gone, browse action open starts a new one")
        if isinstance(e, (Refused, browser.BrowserError)):
            return BrowseReply(session=session.id, error=str(e))
        if isinstance(e, browser._errors()[1]):
            message = f"timed out: {browser._first_line(e)}"
        elif isinstance(e, browser._errors()[0]):
            message = f"the action failed: {browser._first_line(e)}"
        else:
            raise e  # not a browser's failure: _answer names it as a bug
        if session.current in session.tabs:
            return await self._view(session, session.page(), error=message)
        return BrowseReply(session=session.id, error=message)

    async def _reap(self):
        """close the sessions unused for BROWSE_IDLE_S."""
        now = time.monotonic()
        for sid, session in list(self.sessions.items()):
            if now - session.used > float(self.config.BROWSE_IDLE_S) and not session.lock.locked():
                self.sessions.pop(sid, None)
                log.info("browse: session %s idle %.0fs, closed", sid, now - session.used)
                await self._end(session)

    async def close_all(self):
        """end every session, at the end of the process."""
        for sid in list(self.sessions):
            session = self.sessions.pop(sid)
            await _quietly(session.context.close())
            _remove_shots(session)


def _remove_shots(session):
    for path in session.shots:
        try:
            path.unlink(missing_ok=True)
        except OSError as e:
            # open in a reader on windows: once this process ended, clear_shots at a later start removes it
            log.info("browse: could not remove the screenshot %s (%s)", path.name, e)


def clear_shots(directory):
    """remove the screenshots in `directory` whose process ended without
    closing their session (a kill, a crash), and say how many. the folder is
    every process's: one whose process still runs stays."""
    # a killed process never reached _end or close_all, so its screenshots stayed for good (2026-12-10)
    removed = 0
    try:
        entries = list(Path(directory).iterdir())
    except OSError as e:
        # Browsing is made in the runtime's constructor: a folder that cannot be listed stopped the server (2026-12-11)
        log.info("browse: could not look for old screenshots (%s); a later start tries again", e)
        return removed
    for path in entries:
        found = _SHOT.fullmatch(path.name)
        try:
            if not found or not state.own_child(directory, path) or not path.is_file():
                continue
            pid = found[1]
            held = proc.alive(int(pid)) if pid else time.time() - path.lstat().st_mtime <= LEGACY_SHOT_S
            if held:
                continue
            path.unlink()
            removed += 1
        except FileNotFoundError:
            # another server's start removed it first, nothing is left to retry (2026-12-11)
            continue
        except OSError as e:
            log.info("browse: could not remove the screenshot %s (%s); a later start tries again", path.name, e)
    if removed:
        # the count was returned to a caller that drops it, so no log ever showed it (2026-12-11)
        log.info("browse: removed %d screenshots of ended processes", removed)
    return removed
