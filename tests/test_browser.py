"""offline tests of the real-browser layer (weltsuche/browser.py): no network,
and no browser except in one test, which serves its pages from the route and
counts connections to a server on 127.0.0.1 (skipped while camoufox is not
downloaded). run: uv run --frozen pytest -q tests/test_browser.py"""

import asyncio
import io
import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest
from playwright.async_api import Error as PlaywrightError

from tests.helpers import PUBLIC_IP, config, rendered, run
from weltsuche import browser, net, tempdirs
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
    # a product page about 人机验证 that exceeds WEAK_WALL_MAX_CHARS is not a wall:
    # captcha words only match pages shorter than that threshold
    captcha_product = ("<html><body><p>" + "人机验证是保护网站安全的重要技术手段。" * 40 + "</p></body></html>")
    assert len(browser.visible_text(captcha_product)) > 600
    assert browser.challenge(200, "https://luosimao.com/product", captcha_product) == ""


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

def _camoufox_probe(monkeypatch, probe):
    """`probe` as camoufox's own gpu probe: host_rendering's host_gpu, and the
    name camoufox.utils calls it by; camoufox.utils, returned."""
    hr = pytest.importorskip("camoufox.host_rendering")
    cu = pytest.importorskip("camoufox.utils")
    monkeypatch.setattr(hr, "host_gpu", probe)
    monkeypatch.setattr(cu, "host_gpu", probe)
    return cu


def test_gpu_probe_is_kept_on_disk(monkeypatch, tmp_path):
    probes = []

    def probe(executable_path, headless, env, prefs):
        # it answers None, no webgl: camoufox then claims no gpu, and looks up none of its own
        probes.append(executable_path)

    cu = _camoufox_probe(monkeypatch, probe)
    path = tmp_path / "browser-gpu.json"
    browser._cache_gpu_probe(path)
    browser._cache_gpu_probe(path)  # a second start of the process wraps it once
    # camoufox's own launch path asks for the gpu through utils' name for it:
    # (the host's os, no gpu claimed)
    options = {"executable_path": "ff.exe", "headless": True, "env": {}, "firefox_user_prefs": {}}
    assert cu.host_identity(options, None)[1] is None
    # once kept, the next process (here: the same wrapper) does not probe again
    assert cu.host_identity(options, None)[1] is None
    assert probes == ["ff.exe"] and path.exists()
    # by keyword too, as a camoufox release may call it
    assert cu.host_gpu(executable_path="ff.exe", headless=True, env={}, prefs={}) is None
    # another build is probed for itself
    cu.host_gpu("other.exe", True, {}, {})
    assert probes == ["ff.exe", "other.exe"]


def test_a_camoufox_whose_gpu_probe_changed_keeps_its_own(monkeypatch, tmp_path):
    def probe(executable_path, headless, env, prefs):
        return None

    def moved(executable_path, headless, env, prefs, display):
        return None

    cu = _camoufox_probe(monkeypatch, probe)
    # utils calls something else than host_rendering's probe
    monkeypatch.setattr(cu, "host_gpu", moved)
    browser._cache_gpu_probe(tmp_path / "browser-gpu.json")
    assert vars(cu)["host_gpu"] is moved
    # the probe takes other parameters than the cache was written for
    cu = _camoufox_probe(monkeypatch, moved)
    browser._cache_gpu_probe(tmp_path / "browser-gpu.json")
    assert vars(cu)["host_gpu"] is moved and not (tmp_path / "browser-gpu.json").exists()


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
    rt = SimpleNamespace(http=SimpleNamespace(cookie_dir=tmp_path / "cookies"), config=config(DISK_KEEP_FREE_MB=0))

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
    rt = SimpleNamespace(http=SimpleNamespace(cookie_dir=tmp_path / "cookies"), config=config(DISK_KEEP_FREE_MB=0))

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


def test_a_clean_close_removes_the_processes_browser_temp_folder(monkeypatch, tmp_path):
    _fake_camoufox(monkeypatch, _started_browser)
    _transport = pytest.importorskip("playwright._impl._transport")
    monkeypatch.setattr(_transport, "get_driver_env", _transport.get_driver_env)
    rt = SimpleNamespace(http=SimpleNamespace(cookie_dir=tmp_path / "cookies"), config=config(DISK_KEEP_FREE_MB=0))

    async def go():
        await browser._browser(rt, time.monotonic() + 5)
        # what the driver had not removed within close()'s cap
        (folder := tempdirs._own["dir"]).joinpath("playwright_firefoxdev_profile-AAAAAA").mkdir()
        during = sorted(os.listdir(folder))
        await browser.close()
        return folder, during

    folder, during = asyncio.run(go())
    assert folder.parent == tmp_path / "browser-tmp"
    assert during == [".alive", "playwright_firefoxdev_profile-AAAAAA"]
    assert os.listdir(tmp_path / "browser-tmp") == []


async def _started_browser():
    return _FakeBrowser()


@pytest.mark.skipif(not browser._installed(), reason="the camoufox browser is not downloaded")
def test_the_browsers_profile_lives_in_the_processes_own_folder(tmp_path, monkeypatch):
    # camoufox's gpu probe starts a firefox of its own first (about 25 s); none here
    monkeypatch.setattr(pytest.importorskip("camoufox.utils"), "host_gpu", lambda *a, **kw: None)
    _transport = pytest.importorskip("playwright._impl._transport")
    monkeypatch.setattr(_transport, "get_driver_env", _transport.get_driver_env)
    rt = SimpleNamespace(http=SimpleNamespace(cookie_dir=str(tmp_path / "cookies")), config=config(DISK_KEEP_FREE_MB=0))

    async def scenario():
        try:
            await browser._browser(rt, time.monotonic() + 120)
            return sorted(p.name.split("-")[0] for p in (tmp_path / "browser-tmp").glob("*/playwright*"))
        finally:
            await browser.close()

    assert asyncio.run(scenario()) == ["playwright", "playwright_firefoxdev_profile"]
    assert os.listdir(tmp_path / "browser-tmp") == []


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
        raise browser.BrowserError("the browser's download of x.pdf did not end within the render's time")

    monkeypatch.setattr(browser, "render", fake_render)
    page = asyncio.run(browser.read(SimpleNamespace(config=config()), "https://e.org/x", "en", False, _document_spy([])))
    assert page.error == "browser route: the browser's download of x.pdf did not end within the render's time"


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
        rt = SimpleNamespace(http=SimpleNamespace(cookie_dir=str(tmp_path / "cookies")), config=config(DISK_KEEP_FREE_MB=0))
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
            # the pac file looks up page.example and img.example: a resolver that takes 11 s to answer
            # nxdomain (seen 2026-11-30) spent 22 s of a 15 s goto on them
            await tab.page.goto("http://page.example/", timeout=45000)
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


# -- the first download ------------------------------------------------------------------

AFTER = "it goes on in the background of this weltsuche process (a restart starts it over)"


def test_the_download_note_says_how_far_the_browser_is_and_how_long_it_may_take():
    dl = browser._Download(began=100.0)
    assert browser.download_note(dl, 112.0) == (
        "the browser (camoufox, about 1.3 gb, downloaded once) is starting its download, 12s so far (camoufox looks "
        f"up its release on github first); {AFTER}: retry in a few minutes")
    # 300 mb in 120 s: 2.5 mb/s, so the other 966 mb take 386 s
    dl.first, dl.last, dl.got, dl.size = 105.0, 225.0, 300_000_000, 1_266_000_000
    assert browser.download_note(dl, 225.0) == (
        "the browser (camoufox) is downloading, once: 300 of 1,266 mb (24%) in 2 min at 2.5 mb/s, about 6 min to go, "
        f"then it is unpacked; {AFTER}: retry then")
    assert browser.download_note(dl, 286.0) == (
        "the browser (camoufox) download stalled at 300 of 1,266 mb (24%): no bytes for 61s, and camoufox's "
        "download has no timeout; restarting weltsuche starts it over")
    dl.got, dl.last = dl.size, 700.0
    assert browser.download_note(dl, 712.0) == (
        "the browser (camoufox) is downloaded (1,266 mb) and being unpacked, about 2.4 gb on disk, 12s so far; "
        f"{AFTER}: retry in a minute")
    # an answer without its size: no share and no time to go
    unsized = browser._Download(began=100.0, got=50_000_000, first=100.0, last=110.0)
    assert browser.download_note(unsized, 110.0) == (
        f"the browser (camoufox) is downloading, once: 50 mb in 10s at 5.0 mb/s, then it is unpacked; {AFTER}: retry then")


@pytest.fixture
def download_files(tmp_path, monkeypatch):
    """the download's lock and progress file, in tmp_path instead of beside
    camoufox's own folder."""
    files = (tmp_path / "Cache.weltsuche-download.lock", tmp_path / "Cache.weltsuche-download.json")
    monkeypatch.setattr(browser, "_download_files", lambda: files)
    return files


def _fake_download(monkeypatch, run_download, installed):
    monkeypatch.setattr(browser, "_installed", lambda: installed[0])
    monkeypatch.setattr(browser, "_download", run_download)
    monkeypatch.setattr(browser, "POLL_S", 0.05)
    monkeypatch.setattr(browser, "FOLLOW_S", 0.05)
    monkeypatch.setattr(browser, "DOWNLOAD_SAMPLE_S", 0.2)


def _theirs(progress_path, pid=4242, **fields):
    """the progress file another weltsuche process writes while it downloads:
    300 of 1,266 mb in 120 s, its last bytes just now (wall-clock times)."""
    now = time.time()
    record = {"version": 1, "pid": pid, "began": now - 125, "got": 300_000_000, "size": 1_266_000_000,
              "first": now - 120, "last": now, **fields}
    progress_path.write_text(json.dumps(record), encoding="utf-8")


def test_a_second_process_shows_the_first_ones_download_instead_of_downloading(monkeypatch, download_files):
    lock_path, progress_path = download_files
    downloads = []
    _fake_download(monkeypatch, downloads.append, [False])
    other = tempdirs.Lock(lock_path)
    assert other.take()  # another weltsuche process downloads: it holds the lock
    _theirs(progress_path)

    async def go():
        notes = [await browser.ensure_installed(0.3), browser.summary()]
        other.release()
        await browser._state["download"]
        return notes

    try:
        note, status = asyncio.run(go())
    finally:
        other.release()
    assert note == status == (
        "the browser (camoufox) is downloading, once: 300 of 1,266 mb (24%) in 2 min at 2.5 mb/s, about 6 min to go, "
        "then it is unpacked; weltsuche process 4242 downloads it, and this process goes on once it is in (or takes "
        "the download over if that one stops): retry then")
    # it let go without the browser in (it failed, or was killed): this process downloads it, once
    assert len(downloads) == 1


def test_a_download_publishes_its_progress_and_the_lock_goes_with_it(monkeypatch, download_files):
    lock_path, progress_path = download_files
    seen, installed = [], [False]

    def fetch(progress):
        # what another process reads meanwhile: the file written as the download began, rewritten at
        # most every PROGRESS_WRITE_S and at the last byte; and it cannot take the lock
        progress.update(1_000_000, 1_266_000_000)
        seen.append(json.loads(progress_path.read_text(encoding="utf-8")))
        progress.update(1_266_000_000, 1_266_000_000)
        seen.append(json.loads(progress_path.read_text(encoding="utf-8")))
        seen.append(tempdirs.Lock(lock_path).take())
        installed[0] = True

    _fake_download(monkeypatch, fetch, installed)
    assert asyncio.run(browser.ensure_installed(5)) == ""
    began, ended, taken = seen
    assert (began["pid"], began["got"], began["size"]) == (os.getpid(), 0, 0)
    assert (ended["pid"], ended["got"], ended["size"], taken) == (os.getpid(), 1_266_000_000, 1_266_000_000, False)
    assert time.time() - 5 < ended["last"] <= time.time()
    # done: no progress file left to mislead, and the lock is free
    other = tempdirs.Lock(lock_path)
    assert not progress_path.exists() and other.take()
    other.release()


def test_an_installed_browser_waits_for_a_download_that_still_holds_the_lock(monkeypatch, download_files):
    lock_path, progress_path = download_files
    _fake_download(monkeypatch, lambda progress: pytest.fail("downloaded"), [True])
    # ready at once, also for a caller with no time to wait, while no process downloads
    assert asyncio.run(browser.ensure_installed(0)) == ""
    # another process is still writing the install: camoufox would delete a folder it finds without
    # its .0.5_FLAG, which the install writes last (multiversion.remove_incompatible_data)
    other = tempdirs.Lock(lock_path)
    assert other.take()
    _theirs(progress_path, got=1_266_000_000)

    async def go():
        note = await browser.ensure_installed(0.2)
        other.release()
        return note, await browser.ensure_installed(5)

    try:
        note, after = asyncio.run(go())
    finally:
        other.release()
    assert note.startswith("the browser (camoufox) is downloaded (1,266 mb) and being unpacked") and after == ""


def test_the_download_files_sit_beside_camoufoxs_folder_not_in_it():
    pkgman = pytest.importorskip("camoufox.pkgman")
    folder = Path(pkgman.INSTALL_DIR)
    lock, progress = browser._download_files()
    assert (lock.parent, progress.parent) == (folder.parent, folder.parent)
    assert (lock.name, progress.name) == (folder.name + ".weltsuche-download.lock",
                                          folder.name + ".weltsuche-download.json")


def test_a_read_answers_at_once_when_the_download_will_not_end_in_its_time(monkeypatch, download_files):
    release = threading.Event()

    def slow(progress):
        progress.update(1_000_000, 1_266_000_000)
        release.wait(10)

    _fake_download(monkeypatch, slow, [False])

    async def go():
        started = time.monotonic()
        note = await browser.ensure_installed(30)
        took = time.monotonic() - started
        release.set()
        await browser._state["download"]
        return note, took

    note, took = asyncio.run(go())
    # 1 mb in a fraction of a second and nothing since, 1,265 mb to go: far
    # past the 30 s, said at once
    assert note.startswith("the browser (camoufox) is downloading, once: 1 of 1,266 mb (0%) in 0s at ")
    assert "to go, then it is unpacked" in note and took < 3


def test_a_read_waits_for_a_download_that_ends_in_its_time_and_names_a_failed_one(monkeypatch, download_files):
    installed = [False]

    def quick(progress):
        progress.update(600_000_000, 1_200_000_000)
        time.sleep(0.4)
        progress.update(1_200_000_000, 1_200_000_000)
        installed[0] = True

    _fake_download(monkeypatch, quick, installed)
    assert asyncio.run(browser.ensure_installed(30)) == ""

    calls = []

    def broken(progress):
        calls.append(1)
        raise RuntimeError("github answered 404")

    installed[0] = False
    _fake_download(monkeypatch, broken, installed)

    async def twice():
        return [await browser.ensure_installed(5), await browser.ensure_installed(5)]

    first, second = asyncio.run(twice())
    assert first == second == ("downloading the browser failed: RuntimeError: github answered 404; run "
                               "`uv run python -m camoufox fetch` in the weltsuche folder")
    # a failed download is begun again by the next read, not answered from memory
    assert len(calls) == 2


def test_the_download_reports_its_bytes_through_camoufoxs_own_fetch(monkeypatch):
    pkgman = pytest.importorskip("camoufox.pkgman")
    seen = []

    def fake_webdl(url, buffer=None, progress_callback=None, **kw):
        seen.append(url)
        progress_callback(65_536, 1_000_000)
        return buffer

    def fake_install(self):
        # camoufox 0.5.9's install_versioned: fetcher.download_file(temp_file, fetcher.url)
        self.download_file(io.BytesIO(), "https://example.invalid/camoufox.zip")

    monkeypatch.setattr(pkgman.CamoufoxFetcher, "__init__", lambda self, *a, **kw: None)
    monkeypatch.setattr(pkgman.CamoufoxFetcher, "install", fake_install)
    monkeypatch.setattr(pkgman, "webdl", fake_webdl)
    progress = browser._Download()
    browser._download(progress)
    assert seen == ["https://example.invalid/camoufox.zip"] and (progress.got, progress.size) == (65_536, 1_000_000)


def test_a_render_leaves_the_start_its_time_when_it_waits_for_the_download(monkeypatch):
    waited = []

    async def fake_ensure(wait_s, keep_free_mb=0):
        waited.append(wait_s)
        return "the browser (camoufox) is downloading"

    monkeypatch.setattr(browser, "ensure_installed", fake_ensure)
    rt = SimpleNamespace(config=config())
    for budget in (30, 200):
        with pytest.raises(browser.BrowserError, match="is downloading"):
            asyncio.run(browser.render(rt, f"https://{PUBLIC_IP}/", budget_s=budget))
    assert waited == [30 - browser.INSTALL_RESERVE_S, browser.DOWNLOAD_WAIT_S]


# -- a challenge that stays ----------------------------------------------------------------

def _walled_render(monkeypatch, views):
    """_render_on over fake visits: `views` maps an address to the view it
    gets; returns the render and the addresses visited."""
    visits = []

    async def fake_visit(tab, url, *a, **kw):
        visits.append(url)
        return views[url]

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
    return r, visits


def test_a_warm_up_whose_front_page_stays_a_wall_does_not_load_the_page_again(monkeypatch):
    refused = browser._View("https://e.org/a", 403, "text/html", "<html><body>Access denied</body></html>", b"", "",
                            "access denied", [])
    front = browser._View("https://e.org/", 403, "text/html", CLOUDFLARE, b"", "", "_cf_chl_opt", ["still '_cf_chl_opt'"])
    r, visits = _walled_render(monkeypatch, {"https://e.org/a": refused, "https://e.org/": front})
    assert visits == ["https://e.org/a", "https://e.org/"]
    assert r.wall == "access denied" and ("first render: access denied; warmed up on https://e.org/, a wall too "
                                          "(http 403, _cf_chl_opt), so the page was not loaded again") in r.notes


def test_a_javascript_challenge_that_stood_its_whole_wait_is_not_waited_out_again_on_the_front_page(monkeypatch):
    # the second wait took a walled ascopubs render to its whole RENDER_BUDGET_S, 60.1 s (2026-11-28)
    stays = browser._View("https://e.org/a", 403, "text/html", CLOUDFLARE, b"", "", "_cf_chl_opt", ["still '_cf_chl_opt'"])
    r, visits = _walled_render(monkeypatch, {"https://e.org/a": stays})
    assert visits == ["https://e.org/a"]
    assert r.wall == "_cf_chl_opt" and ("first render: _cf_chl_opt; not warmed up on https://e.org/: its challenge "
                                        "stood the whole wait on the page itself") in r.notes


# redlib.cow.rip's answer to every page (2026-11-28), its script cut to the
# options that name the check
CF_INTERACTIVE = ("<!DOCTYPE html><html lang=\"en-US\"><head><title>Just a moment...</title>"
                  "<meta http-equiv=\"refresh\" content=\"360\"></head><body><div class=\"main-wrapper\" role=\"main\">"
                  "<div class=\"main-content\"><noscript><div class=\"h2\"><span id=\"challenge-error-text\">Enable "
                  "JavaScript and cookies to continue</span></div></noscript></div></div><script>(function(){"
                  "window._cf_chl_opt = {cFPWv: 'g',cITimeS: '1795871158',cTplC:0,cTplO:0,cTplV:5,cType: 'interactive',"
                  "cvId: '3',cZone: 'redlib.cow.rip'};}());</script></body></html>")


class _NoButton:
    first = property(lambda self: self)

    async def count(self):
        return 0


class InteractivePage(FakePage):
    """cloudflare's interactive check on every read, with no button of its
    own in the page (its checkbox sits in turnstile's frame)."""

    def __init__(self):
        super().__init__(browser._Guard(), [], html=CF_INTERACTIVE)
        self.reads = 0

    async def content(self):
        self.reads += 1
        return CF_INTERACTIVE

    def get_by_role(self, role, name=None):
        return _NoButton()


def test_a_wall_that_waits_on_a_person_ends_the_visit_without_waiting(vetted):
    page = InteractivePage()
    started = time.monotonic()
    view = asyncio.run(browser._visit(_tab(page), "https://redlib.cow.rip/r/python", time.monotonic() + 60, 20, 0, 10, 1000))
    # BROWSER_CHALLENGE_S (20 here) was not waited out: one read, no polling
    assert view.wall == "cloudflare's interactive check (a captcha)" and time.monotonic() - started < 3
    assert page.reads == 1 and not any(n.startswith("still ") for n in view.notes)


def test_cloudflares_interactive_check_is_a_captcha_and_not_waited_on():
    wall = browser.challenge(403, "https://redlib.cow.rip/r/python", CF_INTERACTIVE)
    assert wall == "cloudflare's interactive check (a captcha)" and not browser.waits(wall)
    # its managed and non-interactive checks clear by themselves and are waited on
    for kind in ("managed", "non-interactive"):
        wall = browser.challenge(403, "https://e.org/", CF_INTERACTIVE.replace("'interactive'", f"'{kind}'"))
        assert wall == "_cf_chl_opt" and browser.waits(wall)


# -- a file the page hands over as a download ------------------------------------------------

class FakeDownload:
    def __init__(self, path, name="paper.pdf", hang=False):
        self.file, self.suggested_filename, self.hang = path, name, hang
        self.url = f"https://zenodo.example/records/1/files/{name}?download=1"
        self.steps = []
        # where playwright's browser writes the copy while it downloads
        self._artifact = SimpleNamespace(absolute_path=str(path))

    async def path(self):
        if self.hang:
            await asyncio.sleep(60)
        return self.file

    async def cancel(self):
        self.steps.append("cancel")

    async def delete(self):
        self.steps.append("delete")


class DownloadPage(FakePage):
    """a page whose load turns into a download, as playwright reports one:
    the download event, then goto's error."""

    def __init__(self, download):
        super().__init__(browser._Guard(), [])
        self.download, self.tab = download, None

    async def goto(self, url, **kw):
        self.tab.download = self.download
        raise PlaywrightError("Page.goto: Download is starting")


def _downloading(download):
    page = DownloadPage(download)
    page.tab = _tab(page)
    return page.tab


def test_a_file_the_page_hands_over_as_a_download_is_read_from_the_browsers_copy(tmp_path):
    copy = tmp_path / "copy"
    copy.write_bytes(b"%PDF-1.7 the paper" + b"x" * 100)
    download = FakeDownload(copy)
    view = asyncio.run(browser._visit(_downloading(download), "https://zenodo.example/records/1/files/paper.pdf?download=1",
                                      time.monotonic() + 30, 5, 0, 10, 1000))
    assert (view.content_type, view.body[:18], view.cut, view.wall) == ("application/pdf", b"%PDF-1.7 the paper", "", "")
    assert view.final_url == "https://zenodo.example/records/1/files/paper.pdf?download=1"
    assert view.notes == ["the page handed the browser 'paper.pdf' as a download; read from the browser's copy"]
    # the browser's copy does not stay behind
    assert download.steps == ["cancel", "delete"]
    # a copy past FETCH_MAX_BYTES is cut there
    view = asyncio.run(browser._visit(_downloading(FakeDownload(copy)), "https://zenodo.example/x",
                                      time.monotonic() + 30, 5, 0, 10, 50))
    assert len(view.body) == 50 and view.cut == "cut at 50 bytes (FETCH_MAX_BYTES)"


def test_a_download_that_does_not_end_in_the_renders_time_is_stopped(tmp_path):
    download = FakeDownload(tmp_path / "never", name="big.zip", hang=True)
    started = time.monotonic()
    with pytest.raises(browser.BrowserError, match="the browser's download of big.zip did not end within the render's time"):
        asyncio.run(browser._visit(_downloading(download), "https://e.org/big.zip", time.monotonic() + 1, 5, 0, 10, 1000))
    assert time.monotonic() - started < 5 and download.steps == ["cancel", "delete"]


# -- a pdf address that lands on an html page of its site ------------------------------------

DELIVERY = "https://papers.ssrn.com/sol3/Delivery.cfm?abstractid=3557504&mirid=1"
ABSTRACT = "https://papers.ssrn.com/sol3/papers.cfm?abstract_id=3557504"
# the abstract page DELIVERY landed on in camoufox once cloudflare's check
# cleared (2026-11-29): its citation_pdf_url, both pairs of buttons and a
# related paper's button, as the page wrote them, the rest cut
SSRN_PAGE = """<html><head>
<meta name="citation_pdf_url" content="https://papers.ssrn.com/sol3/Delivery.cfm?abstractid=3557504">
<title>Economic Effects of Coronavirus Outbreak (COVID-19) on the World Economy :: SSRN</title></head><body>
<div class="button-wrapper inline"><a href="Delivery.cfm?abstractid=3557504&amp;mirid=1" class="button-link primary "
 data-abstract-id='3557504' onclick='sendLeadBoxerEvent()'><span>Download This Paper</span></a></div>
<div class="button-wrapper inline"><a href="Delivery.cfm?abstractid=3557504&amp;mirid=1&amp;type=2"
 class="button-link secondary " data-abstract-id='3557504' onclick='sendLeadBoxerEvent()'><span>Open PDF in Browser</span></a></div>
<div class="abstract-text"><p>The coronavirus outbreak is first and foremost a human tragedy.</p></div>
<div class="button-wrapper inline"><a href="Delivery.cfm?abstractid=3557504&amp;mirid=1" class="button-link primary "
 data-abstract-id='3557504'><span>Download This Paper</span></a></div>
<div class="button-wrapper inline"><a href="Delivery.cfm?abstractid=3557504&amp;mirid=1&amp;type=2"
 class="button-link secondary "><span>Open PDF in Browser</span></a></div>
<a href="javascript:void(0);" class="button-link primary " onclick="trackEventsArticle('x','related-journal');">Follow</a>
<a href="https://papers.ssrn.com/sol3/Delivery.cfm?abstractid=3569844&amp;mirid=1" class="button-pdf svelte-1ttdw6m">Download PDF</a>
</body></html>"""
# the same buttons in the copy web.archive.org kept on 2025-12-04: a file
# name under Delivery.cfm
SSRN_2025 = SSRN_PAGE.replace("Delivery.cfm?abstractid=3557504&amp;",
                              "Delivery.cfm/SSRN_ID3574729_code302968.pdf?abstractid=3557504&amp;")
# an article page of the <article>/pdf pattern (the review's doclink_cases.py, 2026-11-29)
ARTICLE_PAGE = "https://journal.example/2073-4441/12/3/123"
ARTICLE_META = f'<meta name="citation_pdf_url" content="{ARTICLE_PAGE}/pdf">'


def test_a_pdf_address_that_landed_on_its_abstract_page_names_the_one_link_to_its_document():
    # the button is the address itself (2026-11-29), or a file name under it (2025)
    assert browser.document_link(DELIVERY, ABSTRACT, SSRN_PAGE) == ("Delivery.cfm?abstractid=3557504&mirid=1", DELIVERY)
    assert browser.document_link(DELIVERY, ABSTRACT, SSRN_2025) == (
        "Delivery.cfm/SSRN_ID3574729_code302968.pdf?abstractid=3557504&mirid=1",
        "https://papers.ssrn.com/sol3/Delivery.cfm/SSRN_ID3574729_code302968.pdf?abstractid=3557504&mirid=1")
    # the page's citation_pdf_url (what paper() asks for): the button that adds
    # mirid wins over "Open PDF in Browser", which adds type=2 too
    cited = "https://papers.ssrn.com/sol3/Delivery.cfm?abstractid=3557504"
    assert browser.document_link(cited, ABSTRACT, SSRN_PAGE) == ("Delivery.cfm?abstractid=3557504&mirid=1", DELIVERY)
    # a .pdf address is one by its name, whatever the page's meta says
    page = '<a href="/files/report.pdf?download=1">get it</a><a href="/files/other.pdf">other</a>'
    assert browser.document_link("https://e.org/files/report.pdf", "https://e.org/landing", page) == (
        "/files/report.pdf?download=1", "https://e.org/files/report.pdf?download=1")
    # links resolve against the page's <base>
    based = '<head><base href="https://e.org/files/"></head><a href="report.pdf?dl=1">get it</a>'
    assert browser.document_link("https://e.org/files/report.pdf", "https://e.org/landing", based) == (
        "report.pdf?dl=1", "https://e.org/files/report.pdf?dl=1")
    # a <base>, meta or href no url can be read from is passed over, as a browser does
    hostile = ('<head><base href="http://[x"><meta name="citation_pdf_url" content="http://[y"></head>'
               '<a href="http://[z">1</a><a href="/files/report.pdf?dl=1">2</a>')
    assert browser.document_link("https://e.org/files/report.pdf", "https://e.org/landing", hostile) == (
        "/files/report.pdf?dl=1", "https://e.org/files/report.pdf?dl=1")
    assert browser.document_link(DELIVERY, ABSTRACT, hostile) is None


@pytest.mark.parametrize("url, final_url, html", [
    # a page address (the abstract page itself) is no pdf address: its page stays the answer
    (ABSTRACT, ABSTRACT, SSRN_PAGE),
    # a page of another site
    (DELIVERY, "https://www.elsevier.com/landing", SSRN_PAGE),
    # neither .pdf nor named by the page's citation_pdf_url
    (DELIVERY, ABSTRACT, SSRN_PAGE.replace('name="citation_pdf_url"', 'name="citation_title"')),
    # only another paper's button
    ("https://papers.ssrn.com/sol3/Delivery.cfm?abstractid=1", ABSTRACT,
     SSRN_PAGE.replace('content="https://papers.ssrn.com/sol3/Delivery.cfm?abstractid=3557504"',
                       'content="https://papers.ssrn.com/sol3/Delivery.cfm?abstractid=1"')),
    # two links that add one parameter each: none is the obvious one
    ("https://e.org/a.pdf", "https://e.org/p", '<a href="/a.pdf?x=1">1</a><a href="/a.pdf?y=1">2</a>'),
    # another port, and a path that only begins like the address's
    ("https://e.org/a.pdf", "https://e.org/p", '<a href="https://e.org:8443/a.pdf">1</a><a href="/a.pdfx">2</a>'),
    # an address at the root: no path under it counts
    ("https://e.org/?doc=7", "https://e.org/p",
     '<meta name="citation_pdf_url" content="https://e.org/?doc=7"><a href="/any/page?doc=7">1</a>'),
    # an article page whose citation_pdf_url lies under its own path is no pdf address: its pdf link,
    # a sub-page or a review report was clicked (review 2026-11-29)
    (ARTICLE_PAGE, ARTICLE_PAGE, ARTICLE_META + '<a href="/2073-4441/12/3/123/pdf">Download PDF</a>'
                                                '<a href="/journal/water">Journal</a>'),
    (ARTICLE_PAGE, ARTICLE_PAGE, ARTICLE_META + '<a href="/2073-4441/12/3/123/pdf?version=1583">Download PDF</a>'
                                                '<a href="/2073-4441/12/3/123/notes">Notes</a>'),
    (ARTICLE_PAGE, ARTICLE_PAGE, ARTICLE_META + '<a href="/2073-4441/12/3/123/review_report">Review Report</a>'),
])
def test_no_link_is_clicked_for_a_page_address_another_site_or_no_obvious_link(url, final_url, html):
    assert browser.document_link(url, final_url, html) is None


class FakeAnswer:
    """a main-frame answer of a click: status, headers, body, the address it came from."""

    def __init__(self, status, ctype, body=b"", disposition=""):
        self.status, self._body, self.url = status, body, "https://download.ssrn.com/20/04/13/paper.pdf"
        self.headers = {"content-type": ctype, **({"content-disposition": disposition} if disposition else {})}

    async def server_addr(self):
        return {"ipAddress": PUBLIC_IP}

    async def body(self):
        return self._body


def _landing_render(monkeypatch, url, view, click, documents=True):
    """_render_on over a fake visit that answers `view`; the page's evaluate
    hands the tab to `click` (which plays what the click brings) and records
    each call. `documents` as read() asks for it. returns the render and the
    calls."""
    calls = []

    async def fake_visit(tab, target, *a, **kw):
        return view

    async def nothing(*a, **kw):
        return {}

    async def no_cookies():
        return []

    page = FakePage(browser._Guard(), [])
    page.close = nothing

    async def evaluate(script, arg):
        calls.append((script, arg))
        return click(site.guard.tabs[page])

    page.evaluate = evaluate
    site = SimpleNamespace(key="ssrn.com", locale="en-US", guard=browser._Guard(),
                           context=SimpleNamespace(new_page=lambda: _ready(page), cookies=no_cookies))
    monkeypatch.setattr(browser, "_visit", fake_visit)
    for name in ("_snapshot", "_save", "_user_agent"):
        monkeypatch.setattr(browser, name, nothing)
    r = asyncio.run(browser._render_on(SimpleNamespace(config=config()), site, url, "en", True, 5,
                                       time.monotonic() + 60, documents=documents))
    return r, calls


LANDED = browser._View(ABSTRACT, 200, "text/html", SSRN_PAGE, b"", "", "",
                       ["a challenge ('_cf_chl_opt', http 403) cleared after 16s in the browser"])


def test_a_render_that_is_no_read_clicks_nothing(vetted, monkeypatch):
    # inspect's render watches the page's calls, harvest's takes its cookies: a click navigated
    # the tab inspect was watching (review 2026-11-29)
    r, calls = _landing_render(monkeypatch, DELIVERY, LANDED, lambda tab: True, documents=False)
    assert calls == [] and (r.html, r.body) == (SSRN_PAGE, b"")


def test_read_asks_the_render_for_the_document(monkeypatch):
    asked = []

    async def fake_render(rt, url, lang=None, **kw):
        asked.append(kw)
        return rendered(url=url, final_url=url, content_type="application/pdf", body=b"%PDF-1.5 ...")

    monkeypatch.setattr(browser, "render", fake_render)
    asyncio.run(browser.read(SimpleNamespace(config=config()), DELIVERY, "en", False, _document_spy([])))
    assert asked[0]["documents"] is True


def test_the_link_is_clicked_in_the_same_tab_and_its_download_read(vetted, monkeypatch, tmp_path):
    copy = tmp_path / "copy"
    copy.write_bytes(b"%PDF-1.5 the paper")
    download = FakeDownload(copy, name="ssrn-3557504.pdf")

    def click(tab):
        # what ssrn's button brought on 2026-11-29: a 302 to download.ssrn.com and its pdf as an attachment
        tab.responses.append(FakeAnswer(200, "application/pdf", disposition="attachment; filename=ssrn-3557504.pdf"))
        tab.download = download
        return True

    r, calls = _landing_render(monkeypatch, DELIVERY, LANDED, click)
    assert calls == [(browser._CLICK_LINK, "Delivery.cfm?abstractid=3557504&mirid=1")]
    assert (r.body, r.content_type, r.wall) == (b"%PDF-1.5 the paper", "application/pdf", "")
    assert r.notes == ["a challenge ('_cf_chl_opt', http 403) cleared after 16s in the browser",
                       f"the pdf address landed on {ABSTRACT}; clicked its link to the document ({DELIVERY}) in the "
                       "same tab", "the page handed the browser 'ssrn-3557504.pdf' as a download; read from the "
                       "browser's copy"]
    assert download.steps == ["cancel", "delete"]


def test_an_inline_pdf_the_click_brings_is_read_from_its_answer(vetted, monkeypatch):
    def click(tab):
        tab.responses.append(FakeAnswer(200, "application/pdf", body=b"%PDF-1.7 inline"))
        return True

    r, calls = _landing_render(monkeypatch, DELIVERY, LANDED, click)
    assert len(calls) == 1 and (r.body, r.content_type) == (b"%PDF-1.7 inline", "application/pdf")


def test_a_click_that_brings_no_document_leaves_the_page_standing(vetted, monkeypatch):
    monkeypatch.setattr(browser, "DOCUMENT_CLICK_S", 0.3)

    def click(tab):
        tab.responses.append(FakeAnswer(403, "text/html"))
        return True

    r, calls = _landing_render(monkeypatch, DELIVERY, LANDED, click)
    assert len(calls) == 1 and (r.body, r.html, r.final_url) == (b"", SSRN_PAGE, ABSTRACT)
    assert r.notes[-1] == "no document came within 0.3s of the click (the last answer: http 403, text/html)"


class ClearingPage(FakePage):
    """cloudflare's check until `clears_at`, then the page it let through;
    `waits` holds (when, load state) of every wait for the page to settle."""

    def __init__(self, clears_at):
        super().__init__(browser._Guard(), [])
        self.clears_at, self.waits = clears_at, []

    async def content(self):
        return CLOUDFLARE if time.monotonic() < self.clears_at else ARTICLE

    async def wait_for_load_state(self, state=None, timeout=None, **kw):
        self.waits.append((time.monotonic(), state))


def test_a_check_that_clears_as_its_wait_ends_still_lets_its_page_settle(vetted):
    # ssrn's check cleared at 20 s of BROWSER_CHALLENGE_S's 20 and its page was read before it loaded (2026-11-29)
    started = time.monotonic()
    page = ClearingPage(started + 1.0)
    view = asyncio.run(browser._visit(_tab(page), DELIVERY, started + 30, 1.0, 2, 10, 10 ** 6))
    assert not view.wall and view.html == ARTICLE
    assert [state for when, state in page.waits if when >= page.clears_at] == ["networkidle"]


def test_a_page_address_is_read_as_it_is_and_nothing_is_clicked(vetted, monkeypatch):
    page = browser._View(ABSTRACT, 200, "text/html", SSRN_PAGE, b"", "", "", [])
    r, calls = _landing_render(monkeypatch, ABSTRACT, page, lambda tab: True)
    assert calls == [] and (r.html, r.body, r.notes) == (SSRN_PAGE, b"", [])


def test_a_download_past_max_bytes_is_stopped_while_it_runs(tmp_path):
    # the browser's copy had to finish before its first max_bytes were read: a page handing over
    # gigabytes filled the disk (security review 2026-12-01)
    copy = tmp_path / "copy"
    (tmp_path / "copy.part").write_bytes(b"%PDF-1.7 " + b"x" * 200)
    download = FakeDownload(copy, name="big.pdf", hang=True)
    started = time.monotonic()
    view = asyncio.run(browser._visit(_downloading(download), "https://e.org/big.pdf", time.monotonic() + 20, 5, 0,
                                      10, 50))
    assert time.monotonic() - started < 5 and download.steps == ["cancel", "delete"]
    assert view.body == b"%PDF-1.7 " + b"x" * 41 and view.cut == "cut at 50 bytes (FETCH_MAX_BYTES)"


def test_a_document_past_max_bytes_is_not_pulled_out_of_the_browser():
    # body() and text() read whole answers out of the browser before the cut (security review 2026-12-01)
    class Big(FakeAnswer):
        async def body(self):
            raise AssertionError("read whole")

        async def text(self):
            raise AssertionError("read whole")

    answer = Big(200, "application/pdf")
    answer.headers["content-length"] = "5000"
    tab = SimpleNamespace(page=SimpleNamespace(url="https://e.org/a.pdf"))
    with pytest.raises(browser.BrowserError, match=r"application/pdf at e.org is 5,000 bytes, past FETCH_MAX_BYTES "
                                                   r"\(1,000\); fetch it without route='browser'"):
        asyncio.run(browser._document_view(tab, answer, 200, "application/pdf", [], "e.org", 1000))
    answer.headers["content-length"] = "900"
    answer.body = FakeAnswer.body.__get__(answer)
    answer._body = b"x" * 900
    view = asyncio.run(browser._document_view(tab, answer, 200, "application/pdf", [], "e.org", 1000))
    assert view.body == b"x" * 900 and view.cut == ""


def test_a_served_html_past_max_bytes_is_not_pulled_out_of_the_browser(vetted):
    class Served(FakeAnswer):
        async def text(self):
            raise AssertionError("read whole")

    class Page(FakePage):
        async def goto(self, url, **kw):
            self.url = url
            answer = Served(200, "text/html")
            answer.headers["content-length"] = "5000"
            self.tab.responses.append(answer)

    page = Page(browser._Guard(), [], html="<html><body>" + "<p>words here</p>" * 200 + "</body></html>")
    page.tab = _tab(page)
    view = asyncio.run(browser._visit(page.tab, "https://e.org/", time.monotonic() + 30, 5, 0, 10, 1000))
    assert view.source == "" and "words here" in view.html
    assert "its served html (5,000 bytes, past FETCH_MAX_BYTES) was not read; the dom stands alone" in view.notes


def test_the_browser_starts_without_udp_transports(monkeypatch, tmp_path):
    # the pac file and the route guard see tcp alone: http/3 (quic) and webtransport went past both
    # (security review 2026-12-01)
    api = pytest.importorskip("camoufox.async_api")
    given = []

    class FakeCamoufox:
        def __init__(self, **kw):
            given.append(kw)

        async def __aenter__(self):
            raise RuntimeError("not started in a test")

        async def __aexit__(self, *a):
            pass

    monkeypatch.setattr(api, "AsyncCamoufox", FakeCamoufox)
    monkeypatch.setattr(browser, "_cache_gpu_probe", lambda path: None)
    rt = SimpleNamespace(http=SimpleNamespace(cookie_dir=tmp_path / "cookies"), config=config(DISK_KEEP_FREE_MB=0))
    with pytest.raises(browser.BrowserError):
        asyncio.run(browser._browser(rt, time.monotonic() + 10))
    prefs = given[0]["firefox_user_prefs"]
    assert (prefs["network.http.http3.enable"], prefs["network.webtransport.enabled"]) == (False, False)


def test_a_sites_cookie_file_name_holds_no_stream_separator(tmp_path):
    # an ipv6 site named browser-2001:db8::1.json, an alternate data stream on windows (security review 2026-12-01)
    rt = SimpleNamespace(http=SimpleNamespace(cookie_dir=tmp_path), config=config(DISK_KEEP_FREE_MB=0))
    site = browser.site_of("https://[2001:db8::1]/a")
    assert browser._cookie_path(rt, site).name == "browser-2001%3adb8%3a%3a1.json"
    assert browser._cookie_path(rt, browser.site_of("https://www.e.org/")).name == "browser-e.org.json"
    # a name tld reads as unicode keeps apart from one spelled with its escapes
    assert browser._cookie_path(rt, "bücher.example").name != browser._cookie_path(rt, "b%c3%bccher.example").name


def test_the_installed_check_runs_off_the_event_loop(monkeypatch):
    # its first import of camoufox loaded numpy on the event loop, which stood still 27 minutes (2026-12-01)
    monkeypatch.setattr(browser, "_installed", lambda: time.sleep(0.5) or True)
    monkeypatch.setattr(browser, "_elsewhere", lambda *a: None)
    monkeypatch.setattr(browser, "_download_files", lambda: ())
    monkeypatch.setattr(browser, "_state", {**browser._state, "ready": False, "download": None})

    async def scenario():
        ticks = 0

        async def tick():
            nonlocal ticks
            while True:
                await asyncio.sleep(0.05)
                ticks += 1

        ticker = asyncio.ensure_future(tick())
        said = await browser.ensure_installed()
        ticker.cancel()
        return said, ticks

    said, ticks = asyncio.run(scenario())
    assert said == "" and ticks >= 5

def test_a_full_drive_starts_no_browser(monkeypatch, tmp_path):
    async def start():
        pytest.fail("started")

    entered = _fake_camoufox(monkeypatch, start)
    monkeypatch.setattr(browser.state.shutil, "disk_usage", lambda p: SimpleNamespace(free=2100 << 20))
    rt = SimpleNamespace(http=SimpleNamespace(cookie_dir=tmp_path / "cookies"), config=config(DISK_KEEP_FREE_MB=2000))
    with pytest.raises(browser.BrowserError) as e:
        asyncio.run(browser._browser(rt, time.monotonic() + 10))
    assert str(e.value) == (
        f"the browser is not started: only 2,100 mb are free on the drive of {tmp_path}, and DISK_KEEP_FREE_MB keeps "
        f"2,000 mb free after the 150 mb this needs; free some space and retry")
    assert entered == []


def test_a_full_drive_starts_no_browser_download(monkeypatch, download_files, tmp_path):
    _fake_download(monkeypatch, lambda progress: pytest.fail("downloaded"), [False])
    monkeypatch.setattr(browser.state.shutil, "disk_usage", lambda p: SimpleNamespace(free=4000 << 20))
    assert asyncio.run(browser.ensure_installed(0.3, keep_free_mb=2000)) == (
        f"the browser (camoufox) is not downloaded: only 4,000 mb are free on the drive of {tmp_path}, and "
        f"DISK_KEEP_FREE_MB keeps 2,000 mb free after the 2,600 mb this needs; free some space and retry")

