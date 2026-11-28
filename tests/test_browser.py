"""offline tests of the real-browser layer (weltsuche/browser.py): no network,
and no browser except in one test, which serves its pages from the route and
counts connections to a server on 127.0.0.1 (skipped while camoufox is not
downloaded). run: uv run --frozen pytest -q tests/test_browser.py"""

import asyncio
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest
from playwright.async_api import Error as PlaywrightError

from tests.helpers import PUBLIC_IP, config, rendered, run
from weltsuche import browser, net
from weltsuche.models import Page

# -- is it still a challenge? ---------------------------------------------------------

ZHIHU_403 = ('<html><head><meta id="zh-zse-ck" content="001_x"><script src="https://static.zhihu.com/zse-ck/v3.js">'
             '</script></head><body></body></html>')


CLOUDFLARE = ("<html><head><title>Just a moment...</title><script>window._cf_chl_opt={cvId:'3'}</script></head>"
              "<body><div id='challenge-error-text'>Enable JavaScript and cookies to continue</div></body></html>")


YANDEX_CHECK = ("<html><head><title>Верификация</title><script src='/tmgrdfrend.fp.js'></script></head><body>"
                "Проверка браузера перед переходом на yandex.ru. Подождите несколько секунд</body></html>")


SO360_CAPTCHA = ("<html><head><title>访问异常页面</title><script src='https://s.ssl.qhres2.com/x.js'></script></head>"
                 "<body>请输入验证码以便正常访问</body></html>")


ARTICLE = "<html><body><article>" + "<p>a long article about waiting. just a moment, please. " * 300 + "</p></article></body></html>"


def test_challenge_recognises_javascript_checks():
    assert browser.challenge(403, "https://www.zhihu.com/question/1", ZHIHU_403) == 'id="zh-zse-ck"'
    assert browser.challenge(403, "https://www.glassdoor.com/", CLOUDFLARE) == "_cf_chl_opt"
    # yandex's browser check sits at a captcha url and is still waited on
    wall = browser.challenge(200, "https://yandex.ru/showcaptchafast?d=1", YANDEX_CHECK)
    assert wall == "tmgrdfrend" and browser.waits(wall)
    assert browser.waits('id="zh-zse-ck"') and browser.waits("_cf_chl_opt")


def test_challenge_recognises_captchas_that_are_not_waited_on():
    wall = browser.challenge(200, "https://qcaptcha.so.com/?ret=https%3A%2F%2Fwww.so.com%2Fs", SO360_CAPTCHA)
    assert wall == "captcha redirect" and not browser.waits(wall)
    # the words alone, at an ordinary address
    wall = browser.challenge(200, "https://www.so.com/s?q=x", SO360_CAPTCHA)
    assert wall == "验证码" and not browser.waits(wall)
    assert browser.challenge(200, "https://yandex.ru/showcaptcha?x", "<p>robot?</p>") == "challenge redirect"
    assert not browser.waits("challenge redirect") and not browser.waits("captcha")
    # datadome's device check rides on captcha-delivery.com and clears by itself
    assert browser.waits("captcha-delivery.com")


def test_challenge_leaves_real_pages_alone():
    assert browser.challenge(200, "https://e.org/article", ARTICLE) == ""
    # a long page at a captcha's address is an article about captchas
    assert browser.challenge(200, "https://en.wikipedia.org/wiki/CAPTCHA", ARTICLE) == ""
    assert browser.challenge(200, "https://e.org/", "<html><body><p>short and fine</p></body></html>") == ""
    # a 404 is no wall: the page is gone, waiting does not bring it back
    assert browser.challenge(404, "https://e.org/x", "<p>not found</p>") == ""


def test_refusal_status_on_a_short_page_and_whether_it_can_change():
    static = "<html><body><h1>403 Forbidden</h1></body></html>"
    assert browser.challenge(403, "https://e.org/", static) == "http 403"
    assert not browser.can_change(static)
    assert browser.can_change(ZHIHU_403)
    assert browser.can_change('<meta http-equiv="refresh" content="0;url=/x">')


def test_login_redirect():
    q = "https://www.zhihu.com/question/20899988"
    assert browser.login_redirect(q, "https://www.zhihu.com/account/unhuman?type=U4E3Z1&need_login=true")
    assert browser.login_redirect(q, "https://www.zhihu.com/signin?next=%2Fquestion%2F20899988")
    assert browser.login_redirect("https://github.com/a/b/settings", "https://github.com/login?return_to=x")
    assert browser.login_redirect("https://www.baidu.com/s?wd=x", "https://wappass.baidu.com/static/captcha/tuxing.html")
    # asked for a sign-in page itself, or the same page with a slash
    assert not browser.login_redirect("https://www.zhihu.com/signin", "https://www.zhihu.com/signin/")
    assert not browser.login_redirect("https://www.reddit.com/r/x", "https://www.reddit.com/r/x/")
    # a word that only contains "auth"
    assert not browser.login_redirect("https://e.org/blog", "https://e.org/blog/authors")


# -- sites, origins, cookies -------------------------------------------------------------

def test_site_of_is_the_registrable_domain():
    assert browser.site_of("https://www.zhihu.com/question/1") == "zhihu.com"
    assert browser.site_of("https://zhuanlan.zhihu.com/p/1") == "zhihu.com"
    assert browser.site_of("https://a.b.co.uk/x") == "b.co.uk"
    assert browser.site_of("https://www.amazon.co.jp/dp/x") == "amazon.co.jp"
    assert browser.site_of("https://search.brave.com/search?q=x") == "brave.com"
    assert browser.site_of("https://user.github.io/") == "user.github.io"
    assert browser.site_of("http://127.0.0.1:8080/x") == "127.0.0.1"
    assert browser.site_of("ebay.de") == "ebay.de"


def test_site_of_without_the_public_suffix_list(monkeypatch):
    monkeypatch.setitem(browser._PSL, "tried", True)
    monkeypatch.setitem(browser._PSL, "get_fld", None)
    assert browser.site_of("https://www.ebay.co.uk/x") == "ebay.co.uk"
    assert browser.site_of("https://www.zhihu.com/") == "zhihu.com"


def test_origin_of():
    assert browser.origin_of("https://www.zhihu.com/question/1?x=2#y") == "https://www.zhihu.com/"
    assert browser.origin_of("http://e.org:8080/a/b") == "http://e.org:8080/"


def test_cookie_conversion_for_curl():
    session = {"name": "s", "value": "1", "domain": ".ebay.de", "path": "/", "expires": -1, "httpOnly": True,
               "secure": True, "sameSite": "None"}
    host_only = {"name": "h", "value": "2", "domain": "www.ebay.de", "path": "/x", "expires": 1900000000.7,
                 "secure": False}
    a, b = browser.to_jar(session), browser.to_jar(host_only)
    assert a == {"name": "s", "value": "1", "domain": ".ebay.de", "path": "/", "expires": None, "secure": True}
    assert b["expires"] == 1900000000 and b["domain"] == "www.ebay.de"
    ca, cb = browser.jar_cookie(a), browser.jar_cookie(b)
    # a domain cookie includes subdomains, a host-only one does not (curl's reading)
    assert ca.domain_specified and ca.domain_initial_dot and ca.expires is None
    assert not cb.domain_specified and cb.path == "/x"


def test_clean_and_merge_cookies():
    now = 1_800_000_000
    keep = {"name": "a", "value": "1", "domain": ".e.org", "path": "/", "expires": now + 60, "sameSite": "Lax",
            "partitionKey": "x"}
    assert browser.clean_cookie(keep, now) == {k: v for k, v in keep.items() if k != "partitionKey"}
    assert browser.clean_cookie({**keep, "expires": now - 1}, now) is None
    assert browser.clean_cookie({**keep, "sameSite": "weird"}, now).get("sameSite") is None
    assert browser.clean_cookie({**keep, "expires": None}, now)["expires"] == -1
    assert browser.clean_cookie({"name": "x"}, now) is None
    stored = [{"name": "a", "value": "old", "domain": ".e.org", "path": "/"},
              {"name": "gone", "value": "1", "domain": ".e.org", "path": "/"},
              {"name": "other", "value": "kept", "domain": ".e.org", "path": "/"}]
    merged = browser.merge_cookies(stored, [{"name": "a", "value": "new", "domain": ".e.org", "path": "/"}],
                                   {(".e.org", "/", "gone")})
    assert {c["name"]: c["value"] for c in merged} == {"a": "new", "other": "kept"}


def test_for_site_keeps_the_site_and_its_subdomains():
    jar = [{"name": "a", "domain": ".ebay.de"}, {"name": "b", "domain": "www.ebay.de"},
           {"name": "c", "domain": ".doubleclick.net"}, {"name": "d", "domain": "notebay.de"}]
    assert [c["name"] for c in browser.for_site(jar, "ebay.de")] == ["a", "b"]


def test_site_cookie_file_round_trip(tmp_path):
    path = tmp_path / "browser-e.org.json"
    c1 = {"name": "cf_clearance", "value": "x", "domain": ".e.org", "path": "/", "expires": time.time() + 3600,
          "httpOnly": True, "secure": True, "sameSite": "None"}
    browser._write_site_cookies(path, [c1], set(), "Mozilla/5.0 test")
    # another process stored one meanwhile; a later render removes cf_clearance
    c2 = {"name": "s", "value": "1", "domain": "www.e.org", "path": "/", "expires": -1}
    browser._write_site_cookies(path, [c2], set(), "")
    assert {c["name"] for c in browser._read_site_cookies(path)} == {"cf_clearance", "s"}
    browser._write_site_cookies(path, [], {(".e.org", "/", "cf_clearance")}, "")
    assert [c["name"] for c in browser._read_site_cookies(path)] == ["s"]
    assert '"user_agent":"Mozilla/5.0 test"' in path.read_text(encoding="utf-8")


def test_harvest_imports_through_net(monkeypatch, tmp_path):
    cookies = [{"name": "bm_s", "value": "1", "domain": ".ebay.de", "path": "/", "expires": -1, "secure": True}]

    async def fake_render(rt, url, lang=None, **kw):
        return rendered(url=url, final_url=url, cookies=cookies)

    monkeypatch.setattr(browser, "render", fake_render)
    http = net.Http(config(), None, tmp_path)
    rt = SimpleNamespace(config=config(), http=http)
    assert asyncio.run(browser.harvest(rt, "https://www.ebay.de/", "ebay@firefox")) == 1
    assert [c.name for c in http.session("ebay@firefox").cookies.jar] == ["bm_s"]
    assert (tmp_path / "ebay@firefox.json").exists()


def test_harvest_refuses_a_wall(monkeypatch):
    async def fake_render(rt, url, lang=None, **kw):
        return rendered(wall="captcha", cookies=[{"name": "x", "value": "1", "domain": ".e.org"}])

    monkeypatch.setattr(browser, "render", fake_render)
    with pytest.raises(browser.BrowserError):
        asyncio.run(browser.harvest(SimpleNamespace(config=config(), http=None), "https://e.org/", "e"))


# -- starting the browser ----------------------------------------------------------------------

def test_gpu_probe_is_kept_on_disk(monkeypatch, tmp_path):
    cu = pytest.importorskip("camoufox.utils")
    probes = []

    def probe(executable_path, headless, env, prefs, *more):
        probes.append(executable_path)
        return ("Vendor", "Renderer")

    monkeypatch.setattr(cu, "host_gpu", probe)
    path = tmp_path / "browser-gpu.json"
    browser._cache_gpu_probe(path)
    assert cu.host_gpu("ff.exe", True, {}, {"webgl.force-enabled": True}) == ("Vendor", "Renderer")
    # once kept, the next process (here: the same wrapper) does not probe again
    assert cu.host_gpu("ff.exe", True, {}, {"webgl.force-enabled": True}) == ("Vendor", "Renderer")
    assert probes == ["ff.exe"] and path.exists()
    # another build is probed for itself; a call of another shape goes straight through
    cu.host_gpu("other.exe", True, {}, {})
    cu.host_gpu("x", True, {}, {}, "extra")
    assert probes == ["ff.exe", "other.exe", "x"]


class _FakeBrowser:
    version = "test"

    def is_connected(self):
        return True


def _fake_camoufox(monkeypatch, enter):
    api = pytest.importorskip("camoufox.async_api")
    entered = []

    class FakeCamoufox:
        def __init__(self, **kw):
            pass

        async def __aenter__(self):
            entered.append(1)
            return await enter()

        async def __aexit__(self, *a):
            pass

    monkeypatch.setattr(api, "AsyncCamoufox", FakeCamoufox)
    monkeypatch.setattr(browser, "_cache_gpu_probe", lambda path: None)
    return entered


def test_a_start_failure_is_remembered(monkeypatch, tmp_path):
    async def boom():
        raise RuntimeError("no display")

    entered = _fake_camoufox(monkeypatch, boom)
    rt = SimpleNamespace(http=SimpleNamespace(cookie_dir=tmp_path / "cookies"))

    async def go():
        errors = []
        for _ in range(2):
            with pytest.raises(browser.BrowserError) as e:
                await browser._browser(rt, time.monotonic() + 10)
            errors.append(str(e.value))
        return errors

    errors = asyncio.run(go())
    assert errors[0] == errors[1] and "RuntimeError: no display" in errors[0]
    assert len(entered) == 1  # the second read did not wait for the same failure


def test_a_hurried_caller_leaves_the_start_running(monkeypatch, tmp_path):
    async def slow():
        await asyncio.sleep(0.3)
        return _FakeBrowser()

    entered = _fake_camoufox(monkeypatch, slow)
    rt = SimpleNamespace(http=SimpleNamespace(cookie_dir=tmp_path / "cookies"))

    async def go():
        with pytest.raises(browser.BrowserError) as e:
            await browser._browser(rt, time.monotonic() + 0.05)
        assert "still starting" in str(e.value)
        b = await browser._browser(rt, time.monotonic() + 5)
        again = await browser._browser(rt, time.monotonic() + 5)
        await browser.close()
        return b, again

    b, again = asyncio.run(go())
    assert isinstance(b, _FakeBrowser) and again is b and len(entered) == 1


# -- read(): what fetch gets ---------------------------------------------------------------

def _document_spy(calls):
    def document(url, final, status, content_type, body, cut, raw, short=False, retry_after=None):
        calls.append((final, status, content_type, body[:5], cut))
        return Page(url=url, status=status, text="the page text " * 20)
    return document


def test_read_reports_a_standing_wall_as_blocked(monkeypatch):
    async def fake_render(rt, url, lang=None, **kw):
        return rendered(url=url, final_url="https://www.zhihu.com/signin", wall="a sign-in page (https://www.zhihu.com/signin)",
                        notes=["first render: ...; warmed up on https://www.zhihu.com/"])

    monkeypatch.setattr(browser, "render", fake_render)
    calls = []
    page = asyncio.run(browser.read(SimpleNamespace(config=config()), "https://www.zhihu.com/question/1", "zh", False,
                                    _document_spy(calls)))
    assert page.error.startswith("blocked:") and "accounts only" in page.error and not calls
    assert page.via == "https://www.zhihu.com/signin" and any("warmed up" in n for n in page.notes)


def test_read_passes_the_final_status_and_a_pdf_body(monkeypatch):
    async def fake_render(rt, url, lang=None, **kw):
        if url.endswith(".pdf"):
            return rendered(url=url, final_url=url, content_type="application/pdf", body=b"%PDF-1.5 ...")
        return rendered(url=url, final_url=url, status=200, html="<html><body>ok</body></html>",
                        notes=["a challenge ('id=\"zh-zse-ck\"', http 403) cleared after 4s in the browser"])

    monkeypatch.setattr(browser, "render", fake_render)
    calls = []
    page = asyncio.run(browser.read(SimpleNamespace(config=config()), "https://e.org/a", "en", False, _document_spy(calls)))
    assert not page.error and calls[0][1] == 200 and calls[0][2].startswith("text/html")
    assert page.via == "browser" and any("cleared" in n for n in page.notes)
    asyncio.run(browser.read(SimpleNamespace(config=config()), "https://e.org/a.pdf", "en", False, _document_spy(calls)))
    assert calls[1][2] == "application/pdf" and calls[1][3] == b"%PDF-"


def test_read_names_a_browser_failure(monkeypatch):
    async def fake_render(rt, url, lang=None, **kw):
        raise browser.BrowserError("pdf: the browser was handed a file download; use fetch without route='browser'")

    monkeypatch.setattr(browser, "render", fake_render)
    page = asyncio.run(browser.read(SimpleNamespace(config=config()), "https://e.org/x", "en", False, _document_spy([])))
    assert page.error.startswith("browser route: pdf:")


def test_read_refuses_the_local_network():
    page = asyncio.run(browser.read(SimpleNamespace(config=config()), "http://127.0.0.1/admin", "en", False,
                                    _document_spy([])))
    assert page.error.startswith("refused:")


def test_read_names_where_a_wall_ended_without_its_tokens(monkeypatch):
    async def fake_render(rt, url, lang=None, **kw):
        return rendered(url=url, final_url="https://e.org/captcha?token=abc#x", wall="captcha redirect")

    monkeypatch.setattr(browser, "render", fake_render)
    page = asyncio.run(browser.read(SimpleNamespace(config=config()), "https://e.org/a", "en", False, _document_spy([])))
    assert page.error.startswith("blocked:") and page.via == "https://e.org/captcha"


# -- the guard: unresolved hosts, onion addresses, refusals per page, bounded reads ---------

ONION = "abcdefghijklmnopqrstuvwxyz234567abcdefghijklmnopqrstuvwx.onion"


@pytest.fixture
def vetted(monkeypatch):
    """net.vet_url without the network: ip literals and onion addresses go to
    the real one (neither needs a lookup), names answer from a table."""
    real = net.vet_url
    lookups = []

    async def fake_vet_url(url):
        host = urlsplit(url).hostname or ""
        if net.holds_onion(url) or host.replace(".", "").isdigit():
            return await real(url)
        lookups.append(host)
        await asyncio.sleep(0.01)
        if host == "nowhere.example":
            raise net.DNSError(f"could not resolve host {host}: [Errno 11001] getaddrinfo failed")
        if host == "empty.example":
            return host, 443, []
        return host, 443, ["93.184.216.34"]

    monkeypatch.setattr(net, "vet_url", fake_vet_url)
    return lookups


class FakeFrame:
    def __init__(self, page, parent=None):
        self.page, self.parent_frame = page, parent


class FakeRoute:
    def __init__(self, url, calls, frame=None, navigation=False):
        self.calls = calls
        self.request = SimpleNamespace(url=url, frame=frame, is_navigation_request=lambda: navigation)

    async def abort(self, error_code=None):
        self.calls.append(("abort", self.request.url, error_code))

    async def continue_(self):
        self.calls.append(("continue", self.request.url, None))


def test_a_host_that_does_not_resolve_is_failed_as_a_dns_failure(vetted, caplog):
    guard, calls = browser._Guard(), []
    with caplog.at_level("DEBUG", logger="weltsuche.browser"):
        asyncio.run(browser._guard_request(guard, FakeRoute("https://nowhere.example/pixel.gif", calls)))
        asyncio.run(browser._guard_request(guard, FakeRoute("https://empty.example/app.js", calls)))
        asyncio.run(browser._guard_request(guard, FakeRoute("https://e.org/app.js", calls)))
    assert calls == [("abort", "https://nowhere.example/pixel.gif", "namenotresolved"),
                     ("abort", "https://empty.example/app.js", "namenotresolved"),
                     ("continue", "https://e.org/app.js", None)]
    assert [r.levelname for r in caplog.records if "resolve" in r.getMessage()] == ["DEBUG", "DEBUG"]
    assert not [r for r in caplog.records if r.levelname == "WARNING"]
    # the verdict is kept like any other
    assert asyncio.run(guard.why("https://nowhere.example/other")) == "unresolved"
    assert vetted == ["nowhere.example", "empty.example", "e.org"]

    closed = []

    class Socket:
        url = "wss://nowhere.example/live"

        async def close(self, code=None, reason=None):
            closed.append(code)

        def connect_to_server(self):
            closed.append("connected")

    asyncio.run(browser._guard_socket(guard, Socket()))
    assert closed == [1008]


def test_an_ip_literal_is_still_vetted_as_an_address(vetted):
    guard = browser._Guard()
    assert "private or reserved" in asyncio.run(guard.why("http://10.0.0.7/admin"))
    assert "loopback" in asyncio.run(guard.why("http://127.0.0.1:8080/"))
    assert vetted == []


def test_concurrent_requests_to_a_new_host_share_one_lookup(vetted):
    guard = browser._Guard()

    async def three():
        return await asyncio.gather(*(guard.why(f"https://cdn.example/{i}.png") for i in range(3)))

    assert asyncio.run(three()) == ["", "", ""]
    assert vetted == ["cdn.example"]


def test_an_onion_address_is_refused_after_its_host_was_allowed(vetted):
    guard = browser._Guard()
    assert asyncio.run(guard.why("https://web.archive.org/web/2/https://example.com/")) == ""
    why = asyncio.run(guard.why(f"https://web.archive.org/web/2/http://{ONION}/"))
    assert why.startswith("an onion address is read through tor only")
    assert vetted == ["web.archive.org"]


class FakePage:
    """a page whose load is a redirect hop the guard refuses, or that loads
    `html`; `content` may never return."""

    def __init__(self, guard, calls, *, refuse=None, html="", hang=False):
        self.guard, self.calls, self.refuse, self.html, self.hang = guard, calls, refuse, html, hang
        self.url = "about:blank"
        self.main_frame = FakeFrame(self)

    def on(self, event, handler):
        pass

    def is_closed(self):
        return False

    async def goto(self, url, **kw):
        if self.refuse:
            await browser._guard_request(self.guard, FakeRoute(url, self.calls, self.main_frame, navigation=True))
            # an image of the first page, then the redirect hop
            await browser._guard_request(self.guard, FakeRoute("http://192.168.1.1/x.png", self.calls,
                                                               FakeFrame(self, self.main_frame)))
            await browser._guard_request(self.guard, FakeRoute(self.refuse, self.calls, self.main_frame, navigation=True))
            raise PlaywrightError("Page.goto: NS_ERROR_FAILURE")
        self.url = url

    async def wait_for_load_state(self, *a, **kw):
        pass

    async def content(self):
        if self.hang:
            await asyncio.sleep(60)
        return self.html


def _tab(page):
    tab = browser._Tab(page)
    page.guard.tabs[page] = tab
    return tab


def test_a_refused_main_frame_navigation_is_a_refusal(vetted, monkeypatch):
    calls, tabs = [], []

    async def fake_render(rt, url, lang=None, **kw):
        guard = browser._Guard()
        tabs.append(_tab(FakePage(guard, calls, refuse="http://10.0.0.7/login")))
        await browser._visit(tabs[0], url, time.monotonic() + 30, 5, 0, 10, 1000)

    monkeypatch.setattr(browser, "render", fake_render)
    page = asyncio.run(browser.read(SimpleNamespace(config=config()), "https://e.org/a", "en", False, _document_spy([])))
    assert page.error.startswith("refused: the page led off the public web: http://10.0.0.7/login: 10.0.0.7 is a "
                                 "private or reserved address")
    # the frame's image counts as a refusal, the navigation is what failed the page
    assert len(tabs[0].refused) == 2 and tabs[0].left.startswith("http://10.0.0.7/login")
    assert [c[0] for c in calls] == ["continue", "abort", "abort"]


def test_a_page_whose_scripts_hold_the_browser_ends_after_read_s(monkeypatch):
    monkeypatch.setattr(browser, "READ_S", 0.2)
    tab = browser._Tab(FakePage(browser._Guard(), [], hang=True))
    started = time.monotonic()
    with pytest.raises(browser.BrowserError, match="the page's scripts kept the browser from answering for 0.2 s"):
        asyncio.run(browser._content(tab, time.monotonic() + 30))
    assert time.monotonic() - started < 2


class NavigatingPage(FakePage):
    """a page whose first `failures` reads meet a navigation in progress."""

    def __init__(self, failures):
        super().__init__(browser._Guard(), [], html="<html><body>settled</body></html>")
        self.failures, self.waits = failures, []

    async def wait_for_load_state(self, state, timeout=None):
        self.waits.append((state, timeout))

    async def content(self):
        if self.failures:
            self.failures -= 1
            raise PlaywrightError("Page.content: Unable to retrieve content because the page is navigating and "
                                  "changing the content.")
        return self.html


def test_a_read_at_the_deadline_mid_navigation_is_tried_once_more(monkeypatch):
    monkeypatch.setattr(browser, "NAVIGATION_PAUSE_S", 0)
    page = NavigatingPage(failures=1)
    # the deadline has passed, and a "navigating" error still gets one more read
    assert asyncio.run(browser._content(browser._Tab(page), time.monotonic() - 1)) == "<html><body>settled</body></html>"
    assert page.waits == [("domcontentloaded", 3000)]
    # once, not again: a page that keeps navigating fails the read
    with pytest.raises(PlaywrightError, match="is navigating"):
        asyncio.run(browser._content(browser._Tab(NavigatingPage(failures=2)), time.monotonic() - 1))


def test_rendered_html_is_cut_at_four_million_characters(vetted):
    html = "<html><body><p>" + "x" * 5_000_000 + "</p></body></html>"
    tab = _tab(FakePage(browser._Guard(), [], html=html))
    view = asyncio.run(browser._visit(tab, "https://e.org/long", time.monotonic() + 30, 5, 0, 10, 1000))
    assert len(view.html) == 4_000_000 and view.html.startswith("<html><body><p>xxx")
    assert "its html was cut at 4,000,000 of 5,000,033 characters" in view.notes


def test_a_warm_up_that_leads_off_the_public_web_leaves_the_first_render_standing(monkeypatch):
    async def fake_visit(tab, url, *a, **kw):
        if url == "https://e.org/":
            tab.refused.append("http://10.0.0.7/sso: 10.0.0.7 is a private or reserved address")
            raise net.UnsafeUrl("the page led off the public web: http://10.0.0.7/sso")
        return browser._View(url, 403, "text/html", "<p>just a moment</p>", b"", "", "just a moment", [])

    async def nothing(*a, **kw):
        return {}

    async def no_cookies():
        return []

    page = FakePage(browser._Guard(), [])
    page.close = nothing
    site = SimpleNamespace(key="e.org", locale="en-US", guard=browser._Guard(),
                           context=SimpleNamespace(new_page=lambda: _ready(page), cookies=no_cookies))
    monkeypatch.setattr(browser, "_visit", fake_visit)
    for name in ("_snapshot", "_save", "_user_agent"):
        monkeypatch.setattr(browser, name, nothing)
    r = asyncio.run(browser._render_on(SimpleNamespace(config=config()), site, "https://e.org/a", "en", True, 5,
                                       time.monotonic() + 60))
    assert r.wall == "just a moment" and r.final_url == "https://e.org/a"
    assert any(n.startswith("the warm-up failed (the page led off the public web: http://10.0.0.7/sso)")
               for n in r.notes)
    assert "1 of its requests were refused: they led off the public web" in r.notes
    assert site.guard.tabs == {}


async def _ready(value):
    return value


# -- the browser -------------------------------------------------------------------------

def test_the_browser_guard_refuses_the_local_network():
    guard = browser._Guard()
    assert run(guard.why("data:text/html,hello")) == ""
    assert "private or reserved" in run(guard.why("http://192.168.1.1/admin"))
    assert "loopback" in run(guard.why("ws://127.0.0.1:8080/socket"))
    assert run(guard.why(f"https://{PUBLIC_IP}/")) == ""

    calls = []

    class Route:
        def __init__(self, url):
            self.request = SimpleNamespace(url=url)

        async def abort(self, error_code=None):
            calls.append(("abort", self.request.url))

        async def continue_(self):
            calls.append(("continue", self.request.url))

    run(browser._guard_request(guard, Route("http://10.0.0.7/x")))
    run(browser._guard_request(guard, Route(f"https://{PUBLIC_IP}/app.js")))
    assert calls == [("abort", "http://10.0.0.7/x"), ("continue", f"https://{PUBLIC_IP}/app.js")]


def test_the_browser_names_a_host_that_does_not_resolve():
    assert (browser._net_failure("www.dmoz.org", "Page.goto: NS_ERROR_UNKNOWN_HOST")
            == "www.dmoz.org: the host does not resolve (dns) (NS_ERROR_UNKNOWN_HOST)")
    assert browser._net_failure("e.org", "Page.goto: Timeout 30000ms exceeded") == ""
    assert browser.login_redirect("https://www.amazon.com/dp/B08N5WRWNW", "https://www.amazon.com/checkpoint/continue?token=x")


# -- the browser sends no hop or hint off the public web ---------------------------------

class _Counted(ThreadingHTTPServer):
    def __init__(self):
        self.connections, self.paths = 0, []
        server = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                server.paths.append(self.path)
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.end_headers()
                self.wfile.write(b"<p>lan</p>")

            def log_message(self, *a):
                pass

        super().__init__(("127.0.0.1", 0), Handler)

    def verify_request(self, request, client_address):
        self.connections += 1
        return True


@pytest.mark.skipif(not browser._installed(), reason="the camoufox browser is not downloaded")
def test_the_browser_sends_no_redirect_hop_or_preconnect_into_the_lan(tmp_path, monkeypatch):
    # camoufox's gpu probe starts a firefox of its own first (about 25 s); none here
    monkeypatch.setattr(pytest.importorskip("camoufox.utils"), "host_gpu", lambda *a, **kw: None)
    lan = _Counted()
    threading.Thread(target=lan.serve_forever, daemon=True).start()
    target = f"http://127.0.0.1:{lan.server_address[1]}"
    pages = {
        "http://start.example/": dict(status=302, headers={"Location": f"{target}/hop"}),
        "http://page.example/": dict(status=200, content_type="text/html", body=(
            '<link rel="preconnect" href="' + target + '"><link rel="dns-prefetch" href="//router.lan">'
            '<img src="http://img.example/r"><p>public</p>')),
        "http://img.example/r": dict(status=302, headers={"Location": f"{target}/img"}),
    }

    async def scenario():
        rt = SimpleNamespace(http=SimpleNamespace(cookie_dir=str(tmp_path / "cookies")))
        b = await browser._browser(rt, time.monotonic() + 120)
        try:
            context = await b.new_context()
            # the route answers the made-up public hosts; what firefox does
            # past them (the redirect hops, the preconnect) is its own
            await context.route("**/*", lambda route: route.fulfill(**pages[route.request.url])
                                if route.request.url in pages else route.continue_())
            tab = browser._Tab(await context.new_page())
            with pytest.raises(net.UnsafeUrl) as refused:
                await browser._visit(tab, "http://start.example/", time.monotonic() + 30, 0, 0, 15, 10 ** 6)
            await tab.page.goto("http://page.example/", timeout=15000)
            await asyncio.sleep(1.5)
            return str(refused.value), await tab.page.content()
        finally:
            await browser.close()

    try:
        why, html = asyncio.run(scenario())
    finally:
        lan.shutdown()
    assert why == ("start.example led to an address off the public web, or to a name that does not resolve, past "
                   "its first url (a redirect); not sent")
    assert "<p>public</p>" in html
    assert (lan.connections, lan.paths) == (0, [])


def test_the_pac_ranges_are_the_addresses_vet_ip_refuses():
    import ipaddress

    nets = [ipaddress.ip_network(f"{a}/{m}") for a, m in browser.OFF_WEB_V4]
    for address in ("0.0.0.0", "10.1.2.3", "100.64.0.1", "127.0.0.1", "169.254.169.254", "172.31.255.255",
                    "192.0.0.8", "192.0.2.1", "192.168.1.1", "198.18.0.1", "198.51.100.7", "203.0.113.9",
                    "224.0.0.1", "240.0.0.1", "255.255.255.255"):
        assert any(ipaddress.ip_address(address) in n for n in nets), address
    for address in ("93.184.216.34", "1.1.1.1", "8.8.8.8", "172.32.0.1", "100.128.0.1", "198.20.0.1"):
        assert not any(ipaddress.ip_address(address) in n for n in nets), address


# -- dns failures in the browser route ---------------------------------------------------

def test_a_name_that_does_not_resolve_is_a_network_error_in_the_browser_route(monkeypatch):
    async def fake_render(rt, url, lang=None, **kw):
        raise net.DNSError("could not resolve host no-such-host.invalid: [Errno 11001] getaddrinfo failed")

    monkeypatch.setattr(browser, "render", fake_render)
    page = asyncio.run(browser.read(SimpleNamespace(config=config()), "https://no-such-host.invalid/", "en", False,
                                    lambda *a, **kw: None))
    assert page.error == ("network error: DNSError: could not resolve host no-such-host.invalid: "
                          "[Errno 11001] getaddrinfo failed")
