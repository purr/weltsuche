"""offline tests of the fixes after the live battery and the code review of
2026-11-24: javascript shells and thin pages, reader walls, front pages a
deep link is sent to, the wayback index, the self-submitting form toll,
cookie domains, pinned toll requests, the browser's request guard, the
engines' fallbacks and notes. no network: http, the routes and dns are
stand-ins (an ip literal is vetted for real, which needs no dns)."""

import asyncio
import email.utils
import json
import time
from http.cookiejar import CookieJar
from types import SimpleNamespace

import pytest
from curl_cffi import CurlOpt
from curl_cffi.requests import Headers
from curl_cffi.requests.exceptions import RequestException

from weltsuche import browser, maps, net, settings, sites, tolls
from weltsuche import engines as engines_mod
from weltsuche import fetch as fetch_mod
from weltsuche import links as links_mod
from weltsuche.engines import airbnb, common, habr, velog, yahoo
from weltsuche.models import FetchReply, Page

ARTICLE = ("Serde is a framework for serializing and deserializing Rust data structures efficiently and "
           "generically. ") * 12
PUBLIC_IP = "93.184.216.34"


def config(**over):
    return SimpleNamespace(**{**settings._keys(settings.EXAMPLE), "JITTER_S": (0, 0), **over})


def rt_with(**over):
    cfg = config(**over)
    return SimpleNamespace(config=cfg, http=net.Http(cfg, None, "."))


def run(coro):
    return asyncio.run(coro)


def doc(html, url="https://e.org/a", raw=False):
    return fetch_mod._document(url, url, 200, "text/html; charset=utf-8", html.encode(), "", raw)


# -- javascript shells, walls and gone pages in _document ------------------------------------------

@pytest.mark.parametrize("text", ["This page will only work with JavaScript enabled",
                                  "Something went wrong. Wait a moment and try again. Please enable Javascript "
                                  "and refresh the page to continue"])
def test_a_javascript_notice_is_no_page(text):
    page = doc(f"<html><body><p>{text}</p><script src='/app.js'></script></body></html>")
    assert page.error.startswith("no readable text: the page needs javascript")
    assert fetch_mod.rescuable(page) and fetch_mod._js_page(page)
    # the source asked for with raw is still the source
    assert not doc(f"<html><body><p>{text}</p></body></html>", raw=True).error


def test_a_tiny_page_that_runs_scripts_is_built_by_javascript():
    page = doc("<html><head><title>gtk</title><script src='/assets/app.js'></script></head>"
               "<body><div>gtk / Loading</div></body></html>")
    assert not page.error and fetch_mod._built_by_js(page)
    # a tiny static page is what it is
    assert not fetch_mod._built_by_js(doc("<html><body><p>Example Domain. This domain is for examples.</p></body></html>"))


@pytest.mark.parametrize("html", [
    "<html><body><p>Powered and protected by</p><a href='/p'>Privacy</a></body></html>",
    "<html><head><title>Verification Required</title></head><body><h1>Quick Verification</h1><p>Viewing this "
    "content requires a quick verification. Please type <b>banana</b> in the box below to continue:</p>"
    "<form method='get'><input type='text' name='anubis_answer'><button>Continue</button></form></body></html>",
])
def test_walls_the_battery_met_are_walls(html):
    assert doc(html).error.startswith("blocked: the page is a bot wall")


def test_bilibilis_missing_video_page_is_gone():
    page = doc("<html><body><div>视频去哪了呢？</div><p>3秒后回到首页</p></body></html>",
               url="https://www.bilibili.com/video/BV1GJ411x7h7")
    assert page.error.startswith("gone:") and fetch_mod._gone(page)


def test_a_host_that_does_not_resolve_is_not_worth_a_retry_later():
    e = RequestException("Failed to perform, curl: (6) Could not resolve host: www.dmoz.org. See "
                         "https://curl.se/libcurl/c/libcurl-errors.html first for more details.")
    said = fetch_mod.network_error(e)
    assert "does not resolve" in said and "retry later" not in said
    page = Page(url="u", error=said)
    assert fetch_mod.rescuable(page) and fetch_mod._dead(page) and fetch_mod._unreachable(page)


# -- the rescues ----------------------------------------------------------------------------

def test_a_thin_direct_page_is_rescued_and_beaten(monkeypatch):
    rt = rt_with(FETCH_RESCUE=["profiles", "jina"])
    thin = Page(url="https://gitlab.gnome.org/GNOME/gtk", text="gtk / Loading",
                notes=[f"only 13 characters of text in 900 bytes of html: {fetch_mod._JS_BUILT}"])

    async def load_once(rt_, url, lang, raw, short=False, profile=None, spaced=True, gone=None):
        return thin

    async def jina(rt_, url):
        return Page(url=url, via="https://r.jina.ai/" + url, text=ARTICLE, notes=["read through the jina reader"])

    monkeypatch.setattr(fetch_mod, "_load_once", load_once)
    monkeypatch.setattr(fetch_mod, "_jina", jina)
    page = run(fetch_mod._load(rt, thin.url, "en", False))
    assert page.text == ARTICLE and not page.partial
    assert page.tried == ["direct (chrome): thin: 13 characters, built by javascript"]

    async def failing(rt_, url):
        return Page(url=url, error="jina: empty answer")

    monkeypatch.setattr(fetch_mod, "_jina", failing)
    page = run(fetch_mod._load(rt, thin.url, "en", False))
    # nothing beat it: the thin page, not cached, the tries on record (no other profile for a shell)
    assert page.text == thin.text and page.partial
    assert page.tried == ["direct (chrome): thin: 13 characters, built by javascript", "jina reader: jina: empty answer"]
    # a site route's own load leaves the thin rescue to _read
    assert run(fetch_mod._load(rt, thin.url, "en", False, thin=False)) is thin
    # without rescues the shell comes back as it is, partial: not cached for a later fetch that may rescue it
    unrescued = run(fetch_mod._load(rt, thin.url, "en", False, rescue=False))
    assert unrescued.partial and unrescued.text == thin.text and not unrescued.tried


def test_after_a_refusal_a_short_shell_is_no_answer(monkeypatch):
    rt = rt_with(FETCH_RESCUE=["profiles", "jina"], IMPERSONATE_FALLBACKS=["safari", "firefox"])
    asked = []

    async def load_once(rt_, url, lang, raw, short=False, profile=None, spaced=True, gone=None):
        asked.append(profile)
        return Page(url=url, text="视频不见了 " + "x" * 80)

    async def jina(rt_, url):
        return Page(url=url, error="jina: http 451")

    monkeypatch.setattr(fetch_mod, "_load_once", load_once)
    monkeypatch.setattr(fetch_mod, "_jina", jina)
    first = Page(url="https://e.org/a", status=403, error="http 403")
    page = run(fetch_mod._rescue(rt, first.url, "en", False, False, first, ["direct (chrome): http 403"]))
    assert page.partial and any("fullest of the thin answers" in n for n in page.notes)
    # the other profile is not asked for the same shell
    assert asked == ["safari"]
    assert "profile firefox: not asked, profile safari read the same page thin" in page.tried


def test_a_rescued_answer_is_judged_by_its_text(monkeypatch):
    rt = rt_with(FETCH_RESCUE=["profiles"], IMPERSONATE_FALLBACKS=["safari"])

    async def load_once(rt_, url, lang, raw, short=False, profile=None, spaced=True, gone=None):
        return Page(url=url, text="Just a moment... " * 40)

    monkeypatch.setattr(fetch_mod, "_load_once", load_once)
    first = Page(url="https://e.org/a", status=403, error="http 403")
    page = run(fetch_mod._rescue(rt, first.url, "en", False, False, first, []))
    assert page.error == "http 403" and "bot wall ('just a moment')" in page.tried[0]


def _labels(rt, url, first, **kw):
    return [label for label, _ in fetch_mod._rescue_routes(rt, url, "en", False, False, first, **kw)]


def test_rescue_routes_for_server_failures_walls_in_4xx_and_dead_hosts(monkeypatch):
    rt = rt_with(FETCH_RESCUE=list(fetch_mod.RESCUES), IMPERSONATE_FALLBACKS=["safari"])
    # cloudflare's 522: the origin is down for every fingerprint; the archives first
    failing = Page(url="u", status=522, error="http 522: the server is busy or failing, worth a retry later")
    assert _labels(rt, "https://nowsecure.nl/", failing) == ["wayback", "archive.today", "jina reader", "browser"]
    # a 404 that carries amazon's robot marker is a refusal, not a page that is gone
    walled = Page(url="u", status=404, error="http 404 (api-services-support@amazon.com)")
    assert fetch_mod._refused(walled) and not fetch_mod._gone(walled)
    assert _labels(rt, "https://www.amazon.com/dp/B08N5WRWNW", walled)[:2] == ["warmup", "profile safari"]
    # a host that does not resolve: no browser on this machine, the archives first
    dns = Page(url="u", error="network error: the host does not resolve (DNSError: Could not resolve host: x.org)")
    assert _labels(rt, "http://x.org/a", dns) == ["wayback", "archive.today", "jina reader"]
    # a pace gets no other profile
    paced = Page(url="u", status=429, error="http 429: the server is busy or failing, worth a retry later")
    assert not any(label.startswith(("warmup", "profile")) for label in _labels(rt, "https://e.org/a", paced))


def test_every_site_route_saying_gone_sends_the_rescue_to_the_archives(monkeypatch):
    rt = rt_with()
    monkeypatch.setattr(fetch_mod.sites, "match", lambda url: SimpleNamespace(name="bilibili"))

    async def attempts(rt_, site, url, lang, raw):
        async def api():
            return Page(url=url, status=404, error="bilibili: 啥都木有 (code -404)")
        return [fetch_mod._Attempt("bilibili api", api, fetch_mod._judge_answer)], []

    firsts = []

    async def rescue(rt_, url, lang, raw, short, first, tried, beat=None):
        firsts.append(first)
        return first

    monkeypatch.setattr(fetch_mod, "_attempts", attempts)
    monkeypatch.setattr(fetch_mod, "_rescue", rescue)
    run(fetch_mod._read(rt, "https://www.bilibili.com/video/BV1GJ411x7h7", "zh", False))
    assert firsts[0].status == 404 and fetch_mod._gone(firsts[0])


# -- front pages ----------------------------------------------------------------------------

class Resp:
    def __init__(self, url, status, body, ctype="text/html; charset=utf-8"):
        self.url, self.status_code, self.body, self.headers = url, status, body, {"content-type": ctype}


def html_page(text):
    return f"<html><head><title>T</title></head><body><article><p>{text}</p></article></body></html>".encode()


class Site:
    """http.navigate as a table: `pages` maps a url to a function of (how many
    times it was asked before) -> Resp, whose own url is where it ended."""

    def __init__(self, pages):
        self.pages, self.loads = pages, []

    async def navigate(self, name, url, *, lang, bucket, max_bytes, readable, spaced=True, impersonate=None, **kw):
        n = self.loads.count(url)
        self.loads.append(url)
        resp = self.pages[url](n)
        return resp, resp.body, ""


def test_a_toll_that_lands_on_the_front_page_asks_for_the_page_again(monkeypatch):
    rt = rt_with()
    url, front = "https://www.amazon.de/Lenovo-ThinkPad/dp/B0D819VQD6", "https://www.amazon.de/"
    toll = b"<html><body><form action='/errors/validateCaptcha'></form></body></html>"
    site = Site({url: lambda n: Resp(url, 200, toll if n == 0 else html_page("ThinkPad T14 " + ARTICLE)),
                 front: lambda n: Resp(front, 200, html_page("Black Friday Woche " + ARTICLE))})
    rt.http.navigate = site.navigate

    async def pay(http, session, u, html, lang, kind, bucket=None):
        return front

    monkeypatch.setattr(tolls, "detect", lambda s, u, h: "amazon_continue" if "validateCaptcha" in h else None)
    monkeypatch.setattr(tolls, "pay", pay)
    page = run(fetch_mod._load_once(rt, url, "de", False))
    assert not page.error and "ThinkPad T14" in page.text
    assert site.loads == [url, front, url]


def test_a_deep_link_sent_to_a_front_page_is_gone():
    rt = rt_with()
    url = "http://www.geocities.com/SiliconValley/Park/6000/"
    site = Site({url: lambda n: Resp("https://www.yahoo.com/", 200, html_page("Yahoo " + ARTICLE))})
    rt.http.navigate = site.navigate
    page = run(fetch_mod._load_once(rt, url, "en", False))
    assert page.error.startswith("gone: the link leads to the front page https://www.yahoo.com/")
    assert fetch_mod._gone(page) and fetch_mod.rescuable(page)
    # a path that names a front page was sent nowhere
    for alias in ("https://e.org/index.html", "https://e.org/en/", "https://e.org/home", "https://e.org/"):
        assert not fetch_mod._sent_to_front(alias, "https://e.org/", 200), alias
    assert fetch_mod._sent_to_front("https://e.org/docs/page", "https://e.org/", 200)


# -- the wayback machine ----------------------------------------------------------------------

def test_wayback_reads_the_newest_capture_that_was_a_200(monkeypatch):
    rt = rt_with()
    url = "http://www.geocities.com/SiliconValley/Park/6000/"
    asked = []

    def serve(cdx):
        async def load_once(rt_, u, lang, raw, short=False, profile=None, spaced=True, gone=None):
            asked.append(u)
            if "/cdx/search/cdx?" in u:
                return cdx
            return Page(url=u, text=ARTICLE)
        return load_once

    monkeypatch.setattr(fetch_mod, "_load_once", serve(Page(url="c", kind="text", text=(
        "20050101000000 http://www.geocities.com:80/SiliconValley/Park/6000/\n"
        "20060420075212 http://www.geocities.com:80/SiliconValley/Park/6000/\n"))))
    page = run(fetch_mod._wayback(rt, url, False))
    assert "statuscode%3A200" in asked[0] and "collapse=digest" in asked[0] and "fastLatest=true" in asked[0]
    assert f"limit=-{fetch_mod.WAYBACK_TRIES}" in asked[0]
    assert asked[1] == "https://web.archive.org/web/20060420075212id_/http://www.geocities.com:80/SiliconValley/Park/6000/"
    assert not page.error and "of 2006-04-20" in page.notes[0]
    # the index lists none: no copy, and nothing else is loaded
    asked.clear()
    monkeypatch.setattr(fetch_mod, "_load_once", serve(Page(url="c", error=fetch_mod._EMPTY_DOC)))
    page = run(fetch_mod._wayback(rt, url, False))
    assert page.error.startswith("wayback: the archive holds no copy") and len(asked) == 1
    # the index fails: the newest copy of any status, saying so
    asked.clear()
    monkeypatch.setattr(fetch_mod, "_load_once", serve(Page(url="c", status=503, error="http 503")))
    page = run(fetch_mod._wayback(rt, url, False))
    assert asked[1] == f"https://web.archive.org/web/2id_/{url}"
    assert any(n.startswith("the archive's newest copy, whatever the site answered then") for n in page.notes)


def test_a_copy_that_is_the_sites_wall_gives_way_to_an_older_one(monkeypatch):
    rt = rt_with()
    url = "https://www.amazon.com/dp/B08N5WRWNW"

    async def load_once(rt_, u, lang, raw, short=False, profile=None, spaced=True, gone=None):
        if "/cdx/search/cdx?" in u:
            return Page(url=u, kind="text", text=f"20240604105805 {url}\n20251115061931 {url}\n")
        if "20251115061931" in u:
            return Page(url=u, error="blocked: the archived copy is the site's amazon 'continue shopping' page, not the page")
        return Page(url=u, text="Echo Dot " + ARTICLE)

    monkeypatch.setattr(fetch_mod, "_load_once", load_once)
    page = run(fetch_mod._wayback(rt, url, False))
    assert page.text.startswith("Echo Dot") and "of 2024-06-04" in page.notes[0]
    assert any(n.startswith("newer copies were not the page: 2025-11-15") for n in page.notes)


def test_an_archived_gate_is_not_paid_and_archive_today_tries_its_other_names(monkeypatch):
    rt = rt_with()
    copy = "https://web.archive.org/web/20260101000000id_/https://gitlab.freedesktop.org/mesa/mesa"
    gate = b'<html><body><script id="anubis_challenge" type="application/json">{}</script></body></html>'
    site = Site({copy: lambda n: Resp(copy, 200, gate)})
    rt.http.navigate = site.navigate
    page = run(fetch_mod._load_once(rt, copy, "en", False))
    assert page.error == "blocked: the archived copy is the site's anubis gate, not the page" and site.loads == [copy]

    asked = []

    async def archived(rt_, url, target, raw, label, spaced=True):
        asked.append(label)
        if label in ("archive.ph", "archive.li"):
            return Page(url=url, error=f"network error: the host does not resolve (Could not resolve host: {label})")
        return Page(url=url, via=target, text=ARTICLE)

    monkeypatch.setattr(fetch_mod, "_archived", archived)
    page = run(fetch_mod._archive_today(rt, "https://e.org/a", False))
    assert asked == ["archive.ph", "archive.li", "archive.md"] and page.text == ARTICLE
    assert page.notes[-1] == "archive.today read through archive.md: archive.ph, archive.li could not be reached"


def test_a_toll_in_a_raw_copy_stays_in_the_archive():
    here = "https://web.archive.org/web/20060420075212id_/http://www.geocities.com:80/SiliconValley/Park/6000/"
    assert (fetch_mod._in_archive(here, "http://www.mirc.com/index.html")
            == "https://web.archive.org/web/20060420075212id_/http://www.mirc.com/index.html")
    assert fetch_mod._in_archive("https://e.org/a", "https://e.org/b") == "https://e.org/b"


class MemoryCache:
    def __init__(self):
        self.data = {}

    async def get(self, key, ttl):
        return self.data.get(key)

    async def put(self, key, value):
        self.data[key] = value


def test_an_archived_copy_gets_its_own_key_and_rescue_false_never_reads_it(monkeypatch):
    rt = SimpleNamespace(config=config(), cache=MemoryCache())
    url = "http://www.dmoz.org/Computers/"
    reads = []

    async def archived(rt_, u, lang, raw):
        reads.append(u)
        return Page(url=u, via="https://web.archive.org/web/20170316171940id_/http://www.dmoz.org/Computers/", text=ARTICLE)

    monkeypatch.setattr(fetch_mod, "_read", archived)
    assert not run(fetch_mod.fetch(rt, url)).cached
    (key,) = rt.cache.data
    assert key.endswith("|archived")
    assert run(fetch_mod.fetch(rt, url)).cached and len(reads) == 1

    async def refused(rt_, u, lang, raw):
        reads.append(u)
        return Page(url=u, error="network error: the host does not resolve")

    monkeypatch.setattr(fetch_mod, "_read", refused)
    reply = run(fetch_mod.fetch(rt, url, rescue=False))
    assert reply.error and not reply.cached and len(reads) == 2


# -- the jina reader ----------------------------------------------------------------------------

class JinaHttp:
    def __init__(self, data):
        self.data, self.calls = {"code": 200, "data": data}, []

    async def get(self, name, url, **kw):
        self.calls.append((url, kw))
        return SimpleNamespace(status_code=200, text=json.dumps(self.data), json=lambda: self.data)


def _jina(data):
    rt = SimpleNamespace(config=config(), http=JinaHttp(data))
    return run(fetch_mod._jina(rt, "https://www.amazon.com/dp/B08N5WRWNW")), rt.http.calls


def test_jina_reports_what_the_site_answered_its_browser():
    page, calls = _jina({"title": "Forbidden", "text": "Forbidden", "httpStatus": 403})
    assert page.error == "jina: the site answered its browser with http 403 (Forbidden)"
    headers = calls[0][1]["extra_headers"]
    assert headers["Accept"] == "application/json" and headers["X-Timeout"] == "20"
    page, _ = _jina({"title": "Just a moment...", "text": "Performing security verification", "httpStatus": 200,
                     "warning": "This page maybe requiring CAPTCHA, please make sure you are authorized to access this page."})
    assert page.error.startswith("jina: the page it rendered asks for a captcha")


@pytest.mark.parametrize("text", [
    "Skip to\nMain content\n" + "Books\nComputers\nElectronics\n" * 90
    + "To continue, please click the “Continue shopping” button below.\nContinue shopping\nConditions of Use",
    "Ihre Anfrage wurde blockiert.\n\n" + "Wir schützen unsere Inhalte vor unbefugten Zugriffen. " * 55,
])
def test_jina_walls_longer_than_a_page_wall_are_walls(text):
    assert len(text) > fetch_mod.WALL_MAX_CHARS
    page, _ = _jina({"title": "Amazon.com", "text": text, "httpStatus": 200})
    assert page.error.startswith("jina: the page it rendered is a bot wall")


def test_jina_reads_a_page():
    page, _ = _jina({"title": "Echo Dot", "text": ARTICLE, "httpStatus": 200, "finalUrl": "https://www.amazon.com/dp/B08N5WRWNW"})
    assert not page.error and page.text == ARTICLE.strip() and page.title == "Echo Dot"


# -- the self-submitting form toll -------------------------------------------------------------------

HANDOFF = """<!DOCTYPE html>
<html>
<head><meta charset="utf-8"><title>Weiterleitung auf de.airbnb.com</title></head>
<body onload="document.forms[0].submit()">
<form method="POST" action="https://de.airbnb.com/v2/domain_switch/handoff">
<input type="hidden" name="version" value="1">
<input type="hidden" name="payload" value="eyJjb29raWVzIjp7fX0.sig">
<noscript><button type="submit">Weiterleitung auf de.airbnb.com</button></noscript>
</form>
</body>
</html>"""


class FormHttp:
    def __init__(self, answer):
        self.answer, self.sent = answer, []

    async def request(self, session, method, url, **kw):
        await net.vet_url(url)  # as net.Http vets every hop
        self.sent.append((session, method, url, kw))
        return self.answer


@pytest.fixture
def instant_tolls(monkeypatch):
    async def no_sleep(seconds):
        return None

    async def vet(url):
        net.check_scheme(url)
        return url.split("/")[2], 443, [PUBLIC_IP]

    monkeypatch.setattr(tolls, "_sleep", no_sleep)
    monkeypatch.setattr(net, "vet_url", vet)


def test_the_hand_over_form_is_submitted_and_its_redirect_followed(instant_tolls):
    page = "https://www.airbnb.com/s/Lissabon/homes"
    assert tolls.detect(200, page, HANDOFF) == tolls.AUTO_FORM
    landing = "https://de.airbnb.com/s/Lissabon/homes"
    http = FormHttp(SimpleNamespace(status_code=302, url="", headers={"location": landing}))
    assert run(tolls.pay(http, "airbnb", page, HANDOFF, "de", tolls.AUTO_FORM)) == landing
    ((session, method, url, kw),) = http.sent
    assert (session, method, url) == ("airbnb", "POST", "https://de.airbnb.com/v2/domain_switch/handoff")
    assert kw["data"] == "version=1&payload=eyJjb29raWVzIjp7fX0.sig"
    assert kw["extra_headers"]["Content-Type"] == "application/x-www-form-urlencoded"


def test_a_form_to_another_site_or_one_with_a_field_to_fill_is_no_toll(instant_tolls):
    other = HANDOFF.replace("https://de.airbnb.com/", "https://tracker.example/")
    with pytest.raises(net.Blocked, match="another site"):
        run(tolls.pay(FormHttp(None), "fetch", "https://www.airbnb.com/s/x", other, "de", tolls.AUTO_FORM))
    typed = HANDOFF.replace('type="hidden" name="version"', 'type="text" name="version"')
    assert tolls.detect(200, "https://www.airbnb.com/s/x", typed) is None
    assert tolls.detect(200, "https://e.org/", "<html><body><form action='/s'><input type='hidden' name='q'></form>"
                                               "<p>a search form nobody submits by itself</p></body></html>") is None


def test_airbnb_without_its_data_is_no_results_page_and_no_room():
    with pytest.raises(common.ParseError, match="no data-deferred-state"):
        airbnb.parse(HANDOFF)
    with pytest.raises(common.ParseError, match="not the room"):
        airbnb.room_text(HANDOFF)


def test_amazons_continue_button_asks_for_the_page_again(instant_tolls):
    button = ('<html><body><form method="get" action="/errors/validateCaptcha"><input type="hidden" name="amzn" '
              'value="x"></form></body></html>')
    http = FormHttp(SimpleNamespace(status_code=200, url="https://www.amazon.de/", text="<html>front</html>", headers={}))
    assert run(tolls.pay(http, "fetch", "https://www.amazon.de/dp/B0D819VQD6", button, "de", tolls.AMAZON)) is None


# -- cookies -----------------------------------------------------------------------------------

def test_a_cookie_for_a_public_suffix_is_refused():
    assert tolls._cookie("gh=planted; domain=github.io; path=/; max-age=60", "https://attacker.github.io/") is None
    assert tolls._cookie("x=1; domain=co.uk; max-age=60", "https://attacker.co.uk/") is None
    assert tolls._cookie("x=1; domain=example.com; max-age=60", "https://www.example.com/a")["domain"] == ".example.com"


def test_skewed_cookies_are_restored_only_for_their_own_site():
    server_now = time.time() - 3600
    date = email.utils.formatdate(server_now, usegmt=True)
    expires = email.utils.formatdate(server_now + 1800, usegmt=True)
    resp = SimpleNamespace(url="https://evil.example/page", headers=Headers([
        f"Date: {date}",
        f"Set-Cookie: csrf_token=planted; Domain=reddit.com; Expires={expires}; Path=/",
        f"Set-Cookie: own=1; Domain=evil.example; Expires={expires}; Path=/",
    ]))
    jar = CookieJar()
    assert net.restore_skewed_cookies(jar, resp) == 1
    assert [(c.domain, c.name) for c in jar] == [(".evil.example", "own")]
    # one curl kept is left as it is
    assert net.restore_skewed_cookies(jar, resp) == 0


def test_a_session_cookie_is_kept_in_the_file_for_hours_not_for_ever(tmp_path):
    http = net.Http(config(), None, tmp_path)
    http._write_cookies("fetch", {(".e.org", "/", "s"): ("v", None, False)}, set())
    (cookie,) = json.loads((tmp_path / "fetch.json").read_text(encoding="utf-8"))["cookies"]
    assert net.SESSION_COOKIE_KEEP_S - 60 < cookie["expires"] - time.time() <= net.SESSION_COOKIE_KEEP_S


# -- a toll's own requests go to vetted addresses only ---------------------------------------------------

def test_every_request_pins_and_vets_its_hop(tmp_path, monkeypatch):
    # a toll's request goes through net.Http.request, which vets and pins
    # every hop: a rebinding name sent akamai's post to 127.0.0.1 (review 2026-11-24)
    http = net.Http(config(), None, tmp_path)
    seen, ip = [], [PUBLIC_IP]

    async def vet(url):
        host = url.split("/")[2]
        if host == "nowhere.example":
            raise net.DNSError(f"could not resolve host {host}: no such name")
        return host, 443, [PUBLIC_IP]

    async def send(method, url, **kw):
        seen.append(list(http.session("amazon").curl_options[CurlOpt.RESOLVE]))
        return SimpleNamespace(primary_ip=ip[0], status_code=200, headers={}, url=url, content=b"", text="",
                               cookies=None)

    monkeypatch.setattr(net, "vet_url", vet)
    monkeypatch.setattr(net, "restore_skewed_cookies", lambda jar, resp: 0)
    http.session("amazon").request = send
    quiet = dict(lang="fr", check=False, spaced=False, warm=False, pay_tolls=False)
    run(http.request("amazon", "POST", "https://www.amazon.fr/_sec/verify", **quiet))
    assert seen == [[f"www.amazon.fr:443:{PUBLIC_IP}"]]
    # rebinding: curl connected somewhere the name did not resolve to when vetted
    ip[0] = "127.0.0.1"
    with pytest.raises(net.UnsafeUrl, match="loopback"):
        run(http.request("amazon", "POST", "https://rebind.example/admin", **quiet))
    # a name that does not resolve here is not asked at all
    with pytest.raises(net.DNSError, match="resolve"):
        run(http.request("amazon", "GET", "https://nowhere.example/", **quiet))
    assert len(seen) == 2


# -- the browser ---------------------------------------------------------------------------------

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


# -- engines ------------------------------------------------------------------------------------

class Breakers:
    def __init__(self, open_=None):
        self.open_ = dict(open_ or {})
        self.opened = []

    async def status(self, name):
        return (True, self.open_[name], 500) if name in self.open_ else (False, "", 0)

    async def reserve(self, name, gap, limit=None):
        return 0.0

    async def open(self, name, seconds, reason):
        self.opened.append(name)


class Cache:
    async def get(self, key, ttl):
        return None

    async def put(self, key, value):
        return None


def test_a_site_engine_whose_carrier_rests_goes_through_the_other_carriers(monkeypatch):
    async def bing(http, query, lang, region, n):
        assert query == "site:reddit.com framework laptop 16 worth it"
        return [{"title": "Framework 16 worth it?", "url": "https://www.reddit.com/r/framework/comments/1/", "snippet": ""},
                {"title": "off site", "url": "https://example.org/x", "snippet": ""}]

    monkeypatch.setitem(engines_mod.MODULES, "bing", SimpleNamespace(NAME="bing", search=bing))
    cfg = config(SITE_ENGINES={"reddit": ("duckduckgo", "reddit.com")})
    breakers = Breakers({"duckduckgo": "http 202 (anomaly page) from https://html.duckduckgo.com/html/"})
    hits, status = run(engines_mod.run("reddit", None, breakers, Cache(), cfg, "framework laptop 16 worth it", "en", "us", 5))
    assert status.ok and [h.url for h in hits] == ["https://www.reddit.com/r/framework/comments/1/"]
    assert "its carrier duckduckgo did not answer" in status.note and "bing with site:reddit.com" in status.note


def test_fallback_hits_lose_their_tracking_query_and_come_once(monkeypatch):
    async def ddg(http, query, lang, region, n):
        return [{"title": "a", "url": "https://www.ebay.de/itm/146579186800?_skw=thinkpad&hash=item1"},
                {"title": "b", "url": "https://www.ebay.de/itm/146579186800?itmmeta=01&itmprp=x"},
                {"title": "c", "url": "https://www.ebay.de/itm/146579186801"}]

    monkeypatch.setitem(engines_mod.MODULES, "duckduckgo", SimpleNamespace(NAME="duckduckgo", search=ddg))
    hits, how, tried = run(engines_mod._fallback(engines_mod.MODULES["ebay"], None, Breakers(), config(), "thinkpad",
                                                 "de", "de", 5))
    assert [h.url for h in hits] == ["https://www.ebay.de/itm/146579186800", "https://www.ebay.de/itm/146579186801"]


def test_yahoo_names_a_year_it_cannot_apply(monkeypatch):
    asked = []

    async def search(http, query, lang, region, n, params=None):
        asked.append(params)
        return [{"title": "rust async book", "url": "https://rust-lang.github.io/async-book/", "snippet": ""}]

    monkeypatch.setattr(engines_mod.MODULES["yahoo"], "search", search)
    hits, status = run(engines_mod.run("yahoo", None, Breakers(), Cache(), config(), "rust async", "en", "us", 5,
                                       {"time": "year"}))
    # yahoo takes SAFE_SEARCH since the port; the year still never goes out
    assert asked == [{"safe": "moderate"}] and "not applied by this engine, which has no such filter: time=year" in status.note


def test_bing_names_every_time_it_cannot_apply(monkeypatch):
    asked = []

    async def search(http, query, lang, region, n, params=None):
        asked.append(params)
        return [{"title": "rust async book", "url": "https://rust-lang.github.io/async-book/", "snippet": ""}]

    monkeypatch.setattr(engines_mod.MODULES["bing"], "search", search)
    for t in ("day", "week", "month", "year"):
        hits, status = run(engines_mod.run("bing", None, Breakers(), Cache(), config(), "rust async", "en", "us", 5,
                                           {"time": t}))
        assert f"not applied by this engine, which has no such filter: time={t}" in status.note
    assert all("time" not in (p or {}) for p in asked) and len(asked) == 4


def test_a_refused_plain_query_is_drift_not_the_query(monkeypatch):
    async def search(http, query, lang, region, n):
        raise net.Rejected("http 400 from https://habr.com/kek/v2/articles/")

    monkeypatch.setitem(engines_mod.MODULES, "fake", SimpleNamespace(NAME="fake", HOME="", search=search))
    _, status = run(engines_mod.run("fake", None, Breakers(), Cache(), config(), "асинхронный rust", "ru", "ru", 5))
    assert "interface has likely changed" in status.note
    _, status = run(engines_mod.run("fake", None, Breakers(), Cache(), config(), "rust site:habr.com", "ru", "ru", 5))
    assert "rephrase" in status.note


def test_notes_are_cut_at_a_clause():
    note = ("blocked under every browser profile, resting 3600s: amazon aws waf javascript challenge (the store "
            "wants a browser that runs its script) from https://www.amazon.de/s; fetch with route='browser' reads it")
    cut = engines_mod.clip(note, 160)
    assert len(cut) <= 162 and cut.endswith(" …") and not cut.endswith("fetch …")
    assert engines_mod.clip("short", 160) == "short"
    long_url = "https://yandex.ru/showcaptcha?" + "x" * 1300
    assert net.brief_url(long_url) == "https://yandex.ru/showcaptcha"


def test_relevance_is_judged_on_the_users_words():
    tokens = common.query_tokens("framework 16 laptop review (site:reddit.com OR site:notebookcheck.net) -site:pinterest.com")
    assert tokens == {"framework", "laptop", "review"}
    assert common.query_tokens('intitle:"beancount importer" filetype:pdf') == {"beancount", "importer"}
    decoy = [common.Hit(title="Play Plain Game - Free Daily Guessing Game", url="https://plaingame.app/", snippet="")]
    assert not common.looks_relevant("plain text accounting beancount importer", decoy)
    real = [common.Hit(title="beancount importer for plain text accounting", url="https://github.com/x/y", snippet="")]
    assert common.looks_relevant("plain text accounting beancount importer", real)
    # a query of one or two words still needs one of them
    assert common.looks_relevant("beancount", real)


def test_yahoo_unwraps_its_regional_redirects():
    wrapped = ("https://rd.search.yahoo.com/_ylt=AwrO;_ylu=Y29sbwM-/RV=2/RE=1/RO=10/"
               "RU=https%3a%2f%2fwww.bundestag.de%2fdokumente/RK=2/RS=abc-")
    assert yahoo.unwrap(wrapped) == "https://www.bundestag.de/dokumente"
    assert yahoo.unwrap("https://www.bundestag.de/") == "https://www.bundestag.de/"


def test_habr_reads_its_rss_search():
    xml = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:dc="http://purl.org/dc/elements/1.1/"><channel><title>x</title>
<item><title><![CDATA[DataFusion: точечные запросы]]></title>
<guid isPermaLink="true">https://habr.com/ru/companies/otus/articles/1106132/</guid>
<link>https://habr.com/ru/companies/otus/articles/1106132/?utm_source=habrahabr&amp;utm_medium=rss</link>
<description><![CDATA[<img src="x.jpg" /><p>DataFusion умеет обрабатывать большие объёмы данных.</p>]]></description>
<pubDate>Wed, 18 Nov 2026 19:36:09 GMT</pubDate><dc:creator><![CDATA[otus]]></dc:creator></item>
</channel></rss>"""
    (hit,) = habr.parse(xml)
    assert hit["url"] == "https://habr.com/ru/companies/otus/articles/1106132/"
    assert hit["title"].startswith("DataFusion") and "2026-11-18" in hit["snippet"] and "otus" in hit["snippet"]
    assert habr.parse("<rss><channel></channel></rss>") == []
    with pytest.raises(common.ParseError):
        habr.parse("<html>a wall</html")


def test_velog_snippets_are_unescaped(monkeypatch):
    async def api_json(http, name, url, query, **kw):
        return {"data": {"searchPosts": {"posts": [{"title": "a &amp; b", "url_slug": "s", "likes": 1,
                                                     "short_description": "https&#x3A;//github.com/FRONTENDSCHOOL5/final",
                                                     "user": {"username": "u"}}]}}}

    monkeypatch.setattr(velog, "api_json", api_json)
    (hit,) = run(velog.search(None, "react", "ko", "kr", 5))
    assert hit["title"] == "a & b" and hit["snippet"].startswith("https://github.com/FRONTENDSCHOOL5/final")


def test_amazon_and_ebay_render_their_results_page_in_the_browser():
    for name, start in (("amazon", "https://www.amazon.de/s?"), ("ebay", "https://www.ebay.de/sch/i.html?")):
        mod = engines_mod.MODULES[name]
        url = mod.browser_url("thinkpad t14", "de", "de", {"price_max": 900.0})
        assert url.startswith(start) and "thinkpad+t14" in url and "900" in url, name
        assert engines_mod.browser_parser(mod, url) is not None, name


# -- sites ---------------------------------------------------------------------------------------

def test_bilibili_opens_its_home_page_first_and_once_more_after_a_412(monkeypatch):
    calls = []

    async def has_cookie(name, cookie, domain=None):
        return False

    async def home(rt_, url, lang, **kw):
        calls.append("home")
        return 200, url, "<html></html>"

    answers = [sites.ApiError("http 412: request was banned", 412),
               {"code": 0, "data": {"aid": 7, "title": "t", "owner": {"name": "o"}, "stat": {}}}, {"data": {"replies": []}}]

    async def api(rt_, url, params=None, **kw):
        calls.append("api")
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(sites, "_html", home)
    monkeypatch.setattr(sites, "_json", api)
    rt = SimpleNamespace(http=SimpleNamespace(has_cookie=has_cookie), config=config())
    page = run(sites.bilibili_video(rt, "https://www.bilibili.com/video/BV1GJ411x7h7", "zh"))
    assert not page.error and page.title == "t"
    assert calls == ["home", "api", "home", "api", "api"]


def test_quora_answers_under_answers_permalinks_are_kept():
    slug = "Which-programming-language-should-I-start-learning-with"
    rich = json.dumps({"sections": [{"spans": [{"text": "Start with Python."}], "indent": 0}]})
    data = {"answer": {"__typename": "Answer", "aid": 1, "content": rich, "permaUrl": f"/{slug}/answers/1477743879508882",
                       "author": {"names": [{"givenName": "Ann"}]}, "creationTime": 1600000000000000}}
    html = "<script>x.push(" + json.dumps(json.dumps(data)) + ");</script>"
    _, answers = sites.quora_answers(html, slug)
    assert [a["text"] for a in answers] == ["Start with Python."]


# -- links ------------------------------------------------------------------------------------

def test_sitemap_probes_go_without_rescues(monkeypatch):
    seen = []

    def reply(url, error="", text=""):
        return FetchReply(url=url, error=error, text=text, chars_total=len(text), offset=0, chars_returned=len(text),
                          truncated=False)

    async def fake_fetch(rt_, url, lang=None, max_chars=None, offset=0, raw=False, focus=None, rescue=True, **kw):
        seen.append((url.removeprefix("https://docs.astral.sh"), rescue))
        if url.endswith("robots.txt") and robots:
            return reply(url, text="Sitemap: https://docs.astral.sh/uv/listed.xml\n")
        return reply(url, error="http 404")

    monkeypatch.setattr(links_mod.fetch_mod, "fetch", fake_fetch)
    rt = SimpleNamespace(config=config())
    robots = False
    run(links_mod.links(rt, "https://docs.astral.sh/uv/", sitemap=True))
    assert seen == [("/robots.txt", False), ("/uv/sitemap.xml", False), ("/sitemap.xml", False),
                    ("/sitemap_index.xml", False)]
    seen.clear()
    robots = True
    run(links_mod.links(rt, "https://docs.astral.sh/uv/", sitemap=True))
    # a sitemap robots.txt names is the site's own: read like any page
    assert seen == [("/robots.txt", False), ("/uv/listed.xml", True)]


# -- maps -------------------------------------------------------------------------------------

def test_googles_unusual_traffic_block_ends_the_tries():
    class Http:
        def __init__(self):
            self.profiles_asked = []

        def profiles(self):
            return ["chrome", "safari", "firefox", "chrome_android", "safari_ios", "edge"]

        async def get(self, name, url, **kw):
            self.profiles_asked.append(kw["impersonate"])
            return SimpleNamespace(url="https://www.google.com/sorry/index", status_code=429, text="unusual traffic",
                                   headers={})

    breakers = Breakers()
    rt = SimpleNamespace(http=Http(), breakers=breakers, config=SimpleNamespace(BREAKER_RATE_LIMIT_S=600))
    with pytest.raises(maps.MapsError, match="unusual traffic"):
        run(maps._google(rt, "/search", {"q": "cafe"}, "en", "places"))
    assert rt.http.profiles_asked == ["chrome"] and breakers.opened == [maps.GM_SESSION]
