"""browse.py without a browser: refs, their refusals and the snapshot's cut,
against stand-ins for playwright's page and locator."""

import asyncio
import os
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

from weltsuche import browse

SNAPSHOT = """- generic [ref=e1]:
  - textbox "Name" [ref=e5]
  - textbox "Pass" [ref=e7]
  - button "Go" [ref=e9]
  - iframe [ref=e11]:
    - checkbox "I'm not a robot" [ref=f1e2]"""


class Locator:
    def __init__(self, page, aria):
        self.page, self.aria = page, aria

    async def evaluate(self, script, timeout=None):
        return self.page.elements[self.aria]

    async def aria_snapshot(self, mode=None, timeout=None):
        return self.page.snapshot


class Page:
    url = "https://example.com/form"

    def __init__(self, snapshot=SNAPSHOT):
        self.snapshot = snapshot
        form = "https://example.com/form"
        self.elements = {"e5": ["text", form, ""], "e7": ["password", form, ""], "e9": ["submit", form, ""],
                         "e11": ["", form, "https://example.com/embed"], "f1e2": ["checkbox", form, ""]}

    def locator(self, selector):
        return Locator(self, selector.removeprefix("aria-ref="))

    async def title(self):
        return "Form"

    async def content(self):
        return "<html><body>" + "a form " * 200 + "</body></html>"


def browsing(**config):
    settings = {"BROWSE_ACTION_S": 5, "BROWSE_PASSWORDS": False, "BROWSE_SNAPSHOT_CHARS": 30000, **config}
    return browse.Browsing(SimpleNamespace(config=SimpleNamespace(**settings), data_dir="."))


def session_with(page, generation=2):
    session = browse._Session("abcd", context=None, guard=SimpleNamespace(tabs={}))
    session.tabs, session.ids, session.current = {"t1": page}, {page: "t1"}, "t1"
    session.generation[page] = generation
    session.snapshots[page] = page.snapshot
    return session


def element(b, session, page, ref, action="click"):
    return asyncio.run(b._element(session, page, ref, action))


def test_a_ref_of_the_current_page_resolves():
    page = Page()
    locator = element(browsing(), session_with(page), page, "g2:e9")
    assert locator.aria == "e9"


@pytest.mark.parametrize("ref, why", [
    ("e9", "needs ref"),  # without its generation
    ("g1:e9", "earlier page"),  # the tab loaded another document since
    ("g2:e99", "not in the last view"),
])
def test_refs_that_cannot_be_trusted_are_refused(ref, why):
    page = Page()
    with pytest.raises(browse.Refused, match=why):
        element(browsing(), session_with(page), page, ref)


def test_a_captcha_is_never_touched():
    page = Page()
    with pytest.raises(browse.Refused, match="captcha"):
        element(browsing(), session_with(page), page, "g2:f1e2")
    # a frame at a captcha's address, whatever its element is called
    page.elements["e9"][1] = "https://www.google.com/recaptcha/api2/anchor"
    with pytest.raises(browse.Refused, match="captcha"):
        element(browsing(), session_with(page), page, "g2:e9")


def test_an_iframe_whose_address_is_a_captchas_is_never_touched():
    page = Page()
    element(browsing(), session_with(page), page, "g2:e11")
    page.elements["e11"][2] = "https://challenges.cloudflare.com/cdn-cgi/challenge-platform/h/b/turnstile/if/ov2"
    with pytest.raises(browse.Refused, match="captcha"):
        element(browsing(), session_with(page), page, "g2:e11")


class Frame:
    """a frame whose focused element is `focused`: [type, an iframe's src or "", the frame's address]."""

    def __init__(self, focused, children=(), has_focus=True):
        self.focused, self.child_frames, self.has_focus = focused, list(children), has_focus

    async def evaluate(self, script):
        return self.has_focus if "hasFocus" in script else self.focused


def test_keys_without_a_ref_are_checked_where_the_focus_is():
    b, page = browsing(), Page()
    session = session_with(page)
    page.main_frame = Frame(["text", "", "https://example.com/form"])
    asyncio.run(b._focused(session, page))
    page.main_frame = Frame(["password", "", "https://example.com/form"])
    with pytest.raises(browse.Refused, match="BROWSE_PASSWORDS"):
        asyncio.run(b._focused(session, page))
    # the focus in a captcha's frame, followed past a frame without it
    widget = Frame(["checkbox", "", "https://www.google.com/recaptcha/api2/anchor"])
    page.main_frame = Frame(["", "https://example.com/embed", "https://example.com/form"],
                            [Frame(["", "", "https://ads.example/"], has_focus=False), widget])
    with pytest.raises(browse.Refused, match="captcha"):
        asyncio.run(b._focused(session, page))
    # a password field in a frame of the same site
    widget.focused = ["password", "", "https://example.com/login"]
    with pytest.raises(browse.Refused, match="BROWSE_PASSWORDS"):
        asyncio.run(b._focused(session, page))
    asyncio.run(browsing(BROWSE_PASSWORDS=True)._focused(session, page))
    assert session.password_typed


def test_a_password_field_takes_text_only_when_allowed():
    page = Page()
    session = session_with(page)
    with pytest.raises(browse.Refused, match="BROWSE_PASSWORDS"):
        element(browsing(), session, page, "g2:e7", "fill")
    # a click into it is no typing
    element(browsing(), session, page, "g2:e7", "click")
    assert not session.password_typed
    element(browsing(BROWSE_PASSWORDS=True), session, page, "g2:e7", "fill")
    # its cookies then go to http_request as a login's (in this process only)
    assert session.password_typed


def test_the_view_shows_refs_with_the_generation_and_cuts_at_a_line():
    page = Page("\n".join(f"- link \"item {i}\" [ref=e{i}]" for i in range(1, 400)))
    b = browsing(BROWSE_SNAPSHOT_CHARS=1000)
    session = session_with(page, generation=3)
    reply = asyncio.run(b._view(session, page))
    assert reply.snapshot.startswith('- link "item 1" [ref=g3:e1]')
    assert reply.snapshot.endswith("]") and 0 < len(reply.snapshot) <= 1000
    rest = asyncio.run(b._view(session, page, offset=reply.next_offset))
    # the next part starts with the line the first one stopped before
    assert rest.snapshot.startswith("- link") and rest.snapshot.splitlines()[0] not in reply.snapshot.splitlines()
    assert [t.id for t in reply.tabs] == ["t1"] and reply.title == "Form"


class TargetClosedError(Exception):
    """playwright's error once the browser is gone, by its name (browser._crashed)."""


class Context:
    async def close(self):
        raise TargetClosedError("Target page, context or browser has been closed")


def test_a_browser_crash_removes_the_sessions_screenshots(tmp_path):
    b = browse.Browsing(SimpleNamespace(config=SimpleNamespace(BROWSE_ACTION_S=5), data_dir=tmp_path))
    session = browse._Session("abcd0123", context=Context(), guard=None)
    b.sessions[session.id] = session
    (tmp_path / "browse").mkdir()
    session.shots = [tmp_path / "browse" / f"{os.getpid()}-abcd0123-{n}.png" for n in (1, 2)]
    for path in session.shots:
        path.write_bytes(b"png")
    reply = asyncio.run(b._failed(session, TargetClosedError("Target closed")))
    assert reply.error.startswith("the browser closed") and b.sessions == {}
    assert list((tmp_path / "browse").iterdir()) == []


def test_a_start_removes_the_screenshots_of_ended_processes_only(tmp_path):
    ended = subprocess.Popen([sys.executable, "-c", "pass"])
    ended.wait(timeout=30)
    shots = tmp_path / "browse"
    shots.mkdir()
    names = [f"{ended.pid}-abcd0123-1.png", f"{os.getpid()}-abcd0123-1.png", "abcd0123-1.png", "abcd0123-2.png",
             "notes.png", f"{ended.pid}-abcd0123-1.txt"]
    for name in names:
        (shots / name).write_bytes(b"png")
    day_old = time.time() - 86500
    os.utime(shots / "abcd0123-1.png", (day_old, day_old))
    browse.Browsing(SimpleNamespace(config=None, data_dir=tmp_path))
    assert sorted(p.name for p in shots.iterdir()) == sorted(
        [f"{os.getpid()}-abcd0123-1.png", "abcd0123-2.png", "notes.png", f"{ended.pid}-abcd0123-1.txt"])


def test_a_screenshot_another_start_removed_first_is_counted_out_not_logged_as_left(tmp_path, monkeypatch, caplog):
    ended = subprocess.Popen([sys.executable, "-c", "pass"])
    ended.wait(timeout=30)
    shots = tmp_path / "browse"
    shots.mkdir()
    for n in (1, 2):
        (shots / f"{ended.pid}-abcd0123-{n}.png").write_bytes(b"png")
    unlink = browse.Path.unlink

    def raced(self, missing_ok=False):
        unlink(self, missing_ok)
        if self.name.endswith("-1.png"):
            raise FileNotFoundError(2, "No such file or directory")  # the other start's sweep was first

    monkeypatch.setattr(browse.Path, "unlink", raced)
    with caplog.at_level("INFO", logger="weltsuche.browse"):
        assert browse.clear_shots(shots) == 1
    assert list(shots.iterdir()) == []
    assert [r.getMessage() for r in caplog.records] == ["browse: removed 1 screenshots of ended processes"]


def test_a_screenshot_folder_that_cannot_be_listed_never_stops_the_start(tmp_path, monkeypatch, caplog):
    (tmp_path / "browse").mkdir()
    listing = browse.Path.iterdir

    def refused(self):
        if self.name == "browse":
            raise PermissionError(13, "Access is denied")
        return listing(self)

    monkeypatch.setattr(browse.Path, "iterdir", refused)
    with caplog.at_level("INFO", logger="weltsuche.browse"):
        b = browse.Browsing(SimpleNamespace(config=None, data_dir=tmp_path))
    assert b.sessions == {}
    assert [r.getMessage() for r in caplog.records] == [
        "browse: could not look for old screenshots ([Errno 13] Access is denied); a later start tries again"]


def test_a_screenshot_named_with_a_pid_past_any_process_never_stops_the_start(tmp_path):
    shots = tmp_path / "browse"
    shots.mkdir()
    (shots / "99999999999-abcd0123-1.png").write_bytes(b"png")
    assert browse.clear_shots(shots) == 1
    assert list(shots.iterdir()) == []
