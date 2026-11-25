"""offline tests of the real-browser layer (weltsuche/browser.py) and of the
engines' browser fallback (engines/__init__.py): no network, no browser.
run: uv run --frozen pytest -q tests/test_browser.py"""

import asyncio
import time
from contextlib import asynccontextmanager
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest
from playwright.async_api import Error as PlaywrightError

from weltsuche import browser, net, settings
from weltsuche import engines as engines_mod
from weltsuche.engines.common import ParseError
from weltsuche.models import Page


def config(**over):
    defaults = settings._keys(settings.EXAMPLE)
    return SimpleNamespace(**{**defaults, **over})


def rendered(**over):
    base = dict(url="https://e.org/s?q=x", final_url="https://e.org/s?q=x", status=200, html="", cookies=[],
                user_agent="ua", notes=[])
    return browser.Rendered(**{**base, **over})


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


# -- the engines' browser fallback -----------------------------------------------------------

def test_block_rest():
    assert engines_mod.block_rest("blocked: challenge page from https://yandex.ru/ (challenge redirect)")
    assert engines_mod.block_rest("resting 3500s: blocked: chrome: challenge page; safari: http 403")
    # older reasons, before the "blocked: " prefix
    assert engines_mod.block_rest("challenge page from https://x/ (captcha)")
    assert engines_mod.block_rest("startpage captcha at https://www.startpage.com/sp/captcha")
    assert not engines_mod.block_rest("http 429 from https://search.brave.com/search")
    assert not engines_mod.block_rest("http 503 from https://x/")
    assert not engines_mod.block_rest("redirect loop")
    assert not engines_mod.block_rest("ConnectTimeout: timed out")
    assert not engines_mod.block_rest("")


def test_browser_parser_fills_base_and_leaves_defaults():
    def shop_parse(html, base="https://www.amazon.com/"):
        return [{"title": "t", "url": f"{base}dp/1", "snippet": ""}]

    def needs_more(html, region):
        return []

    def with_default(html, target=".link"):
        return [{"title": target, "url": "https://x.org/", "snippet": ""}]

    p = engines_mod.browser_parser(SimpleNamespace(parse=shop_parse), "https://www.amazon.de/s?k=x")
    assert p("")[0]["url"] == "https://www.amazon.de/dp/1"
    assert engines_mod.browser_parser(SimpleNamespace(parse=needs_more), "https://e.org/") is None
    assert engines_mod.browser_parser(SimpleNamespace(parse=with_default), "https://e.org/")("")[0]["title"] == ".link"
    assert engines_mod.browser_parser(SimpleNamespace(), "https://e.org/") is None


def test_browser_hits_falls_back_to_the_served_html_and_drops_ads():
    def parse(html):
        if "rewritten" in html:
            raise ParseError("no div.snippet on a full page")
        return [{"title": "ad", "url": "https://yabs.yandex.ru/count/abc", "snippet": "q"},
                {"title": "hit", "url": "/go/v1/token", "snippet": "q"},
                {"title": "off", "url": "https://other.org/x", "snippet": "q"}]

    r = rendered(final_url="https://search.brave.com/search?q=q", html="rewritten dom", source="served html")
    hits, problems = engines_mod.browser_hits(parse, r, 10)
    assert [h.url for h in hits] == ["https://search.brave.com/go/v1/token", "https://other.org/x"]
    assert problems and problems[0].startswith("rendered:")
    hits, _ = engines_mod.browser_hits(parse, r, 10, keep=lambda u: "brave.com" in u)
    assert [h.url for h in hits] == ["https://search.brave.com/go/v1/token"]
    # neither version parses: None, with both reasons
    hits, problems = engines_mod.browser_hits(parse, rendered(html="rewritten", source="rewritten too"), 10)
    assert hits is None and len(problems) == 2
    # a page that says "no results": an empty answer, not a failure
    hits, _ = engines_mod.browser_hits(lambda html: [], rendered(html="<p>nothing</p>"), 10)
    assert hits == []


class _Breakers:
    def __init__(self, open_=None):
        self.open_ = dict(open_ or {})
        self.opened = []

    async def status(self, name):
        return (True, self.open_[name], 900) if name in self.open_ else (False, "", 0)

    async def reserve(self, name, gap, limit=None):
        return 0.0

    async def open(self, name, seconds, reason):
        self.opened.append((name, reason))
        if seconds:
            self.open_[name] = reason


class _Cache:
    def __init__(self):
        self.put_keys = []

    async def get(self, key, ttl):
        return None

    async def put(self, key, value):
        self.put_keys.append(key)


class _Http:
    def __init__(self):
        self.slots = []

    @asynccontextmanager
    async def _slot(self, bucket, gap=None):
        self.slots.append((bucket, gap))
        yield


def _engine(monkeypatch, *, search_error=None, fallback_domain=None, render=None):
    """a fake web engine 'fake' whose own search fails with `search_error`,
    with a browser_url, and the browser module stubbed."""
    calls = {"render": [], "fallback": []}

    async def search(http, query, lang, region, n):
        raise search_error

    mod = SimpleNamespace(NAME="fake", HOME="https://fake.org/", search=search,
                          browser_url=lambda q, lang, region, params: f"https://fake.org/s?q={q}",
                          parse=lambda html: [{"title": "tokio runtime", "url": "https://hit.org/1", "snippet": ""}])
    if fallback_domain:
        mod.fallback_domain = lambda region: fallback_domain
    monkeypatch.setitem(engines_mod.MODULES, "fake", mod)

    async def fake_render(rt, url, lang=None, **kw):
        calls["render"].append((url, kw))
        if render is not None:
            return render(url)
        return rendered(url=url, final_url=url, html="<html>results</html>")

    async def fake_fallback(m, http, breakers, cfg, query, lang, region, n, end=None):
        calls["fallback"].append(query)
        return None, "", ["duckduckgo: no fake.org hits"]

    monkeypatch.setattr(browser, "render", fake_render)
    monkeypatch.setattr(browser, "running", lambda: True)
    monkeypatch.setattr(engines_mod, "_fallback", fake_fallback)
    return calls


def _run(breakers, cache, cfg=None, query="tokio runtime", http=None):
    return asyncio.run(engines_mod.run("fake", http or _Http(), breakers, cache, cfg or config(), query, "en", "us", 5))


def test_blocked_engine_is_read_through_the_browser(monkeypatch):
    calls = _engine(monkeypatch, search_error=net.Blocked("challenge page from https://fake.org/ (captcha)"))
    breakers, cache, http = _Breakers(), _Cache(), _Http()
    hits, status = _run(breakers, cache, http=http)
    assert status.ok and [h.url for h in hits] == ["https://hit.org/1"]
    assert status.note.startswith("own client blocked; read through a real browser")
    assert calls["render"][0][0] == "https://fake.org/s?q=tokio runtime"
    # bounded inside the engine deadline, spaced in its own bucket, cached
    assert calls["render"][0][1]["budget_s"] <= engines_mod.BROWSER_MAX_S
    assert http.slots == [("browser:fake", None)] and len(cache.put_keys) == 1
    # the block itself is recorded as one
    assert breakers.opened[0][0] == "fake" and breakers.opened[0][1].startswith("blocked: ")
    assert not calls["fallback"]


def test_resting_after_a_block_tries_the_browser_but_a_rate_limit_does_not(monkeypatch):
    calls = _engine(monkeypatch, search_error=AssertionError("not asked while resting"))
    hits, status = _run(_Breakers({"fake": "blocked: challenge page"}), _Cache())
    assert status.ok and calls["render"]
    calls["render"].clear()
    hits, status = _run(_Breakers({"fake": "http 429 from https://fake.org/"}), _Cache())
    assert not status.ok and not calls["render"] and "resting" in status.note


def test_browser_failure_then_site_fallback_in_order(monkeypatch):
    def walled(url):
        return rendered(url=url, final_url="https://fake.org/showcaptcha", wall="challenge redirect")

    calls = _engine(monkeypatch, search_error=net.Blocked("http 403"), fallback_domain="fake.org", render=walled)
    breakers = _Breakers()
    hits, status = _run(breakers, _Cache())
    assert not status.ok and calls["render"] and calls["fallback"] == ["tokio runtime"]
    # what each step said, in order: the block, the browser, the site: fallback
    note = status.note
    assert note.index("blocked under every browser profile") < note.index("browser: still a wall") < note.index("fallback:")
    # the browser's own turn rests now, apart from the engine's
    assert ("browser:fake", "blocked: the browser met challenge redirect") in breakers.opened


def test_browser_not_tried_without_time_left(monkeypatch):
    calls = _engine(monkeypatch, search_error=net.Blocked("http 403"))
    hits, status = _run(_Breakers(), _Cache(), cfg=config(SEARCH_ENGINE_DEADLINE_S=10))
    assert not status.ok and not calls["render"] and "browser: not tried" in status.note


def test_a_bug_in_the_browser_path_is_a_note_not_a_crash(monkeypatch):
    calls = _engine(monkeypatch, search_error=net.Blocked("http 403"))

    def broken(q, lang, region, params):
        raise KeyError("region table")

    engines_mod.MODULES["fake"].browser_url = broken
    hits, status = _run(_Breakers(), _Cache())
    assert not status.ok and "browser: internal error" in status.note and calls["fallback"]


def test_browser_decoy_is_not_an_answer(monkeypatch):
    calls = _engine(monkeypatch, search_error=net.Blocked("http 403"))
    hits, status = _run(_Breakers(), _Cache(), query="something else entirely")
    assert not status.ok and "browser: decoy" in status.note


def test_site_engine_browser_fallback_uses_the_carrier_with_site(monkeypatch):
    calls = _engine(monkeypatch, search_error=net.Blocked("http 403"))

    def on_and_off_site(url):
        return rendered(url=url, final_url=url, html="<html>x</html>")

    mod = engines_mod.MODULES["fake"]
    mod.parse = lambda html: [{"title": "tokio runtime", "url": "https://www.reddit.com/r/rust/1", "snippet": ""},
                              {"title": "tokio runtime", "url": "https://hit.org/1", "snippet": ""}]
    cfg = config(SITE_ENGINES={"fakesite": ("fake", "reddit.com")})
    hits, status = asyncio.run(engines_mod.run("fakesite", _Http(), _Breakers(), _Cache(), cfg, "tokio runtime",
                                               "en", "us", 5))
    assert status.ok and [h.url for h in hits] == ["https://www.reddit.com/r/rust/1"]
    assert calls["render"][0][0] == "https://fake.org/s?q=site:reddit.com tokio runtime"


def test_every_browser_url_builds(monkeypatch):
    for name in ("yandex", "baidu", "startpage", "brave", "bing", "duckduckgo", "yahoo", "so360"):
        mod = engines_mod.MODULES[name]
        url = mod.browser_url("rust async", "en", "us", None)
        assert url.startswith("https://") and "rust" in url, name
        assert engines_mod.browser_parser(mod, url) is not None, name
    assert "with_date=w" in engines_mod.MODULES["startpage"].browser_url("x", "de", "de", {"time": "week"})
    assert "tf=pd" in engines_mod.MODULES["brave"].browser_url("x", "en", "", {"time": "day"})
    assert "df=m" in engines_mod.MODULES["duckduckgo"].browser_url("x", "en", "us", {"time": "month"})
    assert engines_mod.MODULES["yandex"].browser_url("x", "ru", "ru", None).startswith("https://yandex.ru/search/?")
