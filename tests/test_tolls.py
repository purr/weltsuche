"""offline tests of the tolls (tolls.py), anubis's challenge kinds and payment
(anubis.py), and the toll payment, warm-up and cookie import in net.Http. no
network: the sessions, navigate and dns vetting are stand-ins.
run: uv run --frozen pytest -q tests/test_tolls.py"""

import asyncio
import hashlib
import json
import time
from types import SimpleNamespace
from urllib.parse import parse_qsl, urlsplit

import pytest

from tests.helpers import HANDOFF, PUBLIC_IP, config, quick, run
from weltsuche import anubis, net, tolls


@pytest.fixture(autouse=True)
def instant(monkeypatch):
    """no real waits, and dns-free vetting: ip literals are vetted for real,
    names pass (the tests' hosts are made up). a request that would reach
    the network fails the test instead of going out."""
    async def no_sleep(seconds):
        return None

    async def offline(self, *a, **kw):
        raise AssertionError(f"an offline test reached the network: {a[:2]}")

    monkeypatch.setattr(net.AsyncSession, "request", offline)

    async def vet(url):
        net.check_scheme(url)
        host = urlsplit(url).hostname
        try:
            net.vet_ip(url, host)
        except ValueError:
            return host, 443, [PUBLIC_IP]  # a host name: no dns in tests, a public address stands in
        return host, 443, [host]

    monkeypatch.setattr(tolls, "_sleep", no_sleep)
    monkeypatch.setattr(anubis, "_sleep", no_sleep)
    monkeypatch.setattr(net, "vet_url", vet)


# -- real-looking pages ---------------------------------------------------------------

AKAMAI = """<!DOCTYPE html>
<html lang="en"><head>
<meta http-equiv="refresh" content="5; URL='/s?k=thinkpad+t14&bm-verify=AAQAAAAJ_____8xYk-TOKEN'" />
<title>&nbsp;</title>
<script> var i = 1764031234; var j = i + Number("4921" + "38076"); </script>
</head><body>
<div style="display:none"></div>
<script>
    var xhr = new XMLHttpRequest();
    xhr.open("POST", "/_sec/verify?provider=interstitial", false);
    xhr.setRequestHeader("Content-Type", "application/json");
    xhr.send(JSON.stringify({"bm-verify": "AAQAAAAJ_____8xYk-TOKEN", "pow": j}));
    window.location.reload();
</script>
</body></html>"""


AKAMAI_POW = 1764031234 + 492138076


AMAZON_BUTTON = """<!doctype html><html lang="de-de" class="a-no-js"><head><meta charset="utf-8">
<title dir="ltr">Amazon.de</title><link rel="stylesheet" href="https://images-eu.ssl-images-amazon.com/images/G/01/AUIClients/AmazonUI.secure.min._V1_.css"></head>
<body><div class="a-container a-padding-double-large" style="min-width:350px;padding:44px 0 !important">
<div class="a-row a-spacing-medium a-text-center"><i class="a-icon a-logo"></i></div>
<div class="a-box a-alert a-alert-info a-spacing-base"><div class="a-box-inner"><i class="a-icon a-icon-alert"></i>
<h4>Klicke auf die Schaltfläche unten, um mit dem Einkauf fortzufahren</h4></div></div>
<div class="a-section"><div class="a-box a-color-offset-background"><div class="a-box-inner a-padding-extra-large">
<form method="get" action="/errors/validateCaptcha" name="">
<input type=hidden name="amzn" value="xGKbwW0nTnfP4Bq7rA2JfA==" /><input type=hidden name="amzn-r" value="&#047;s?k=thinkpad+t14" />
<input type=hidden name="field-keywords" value="KXMRTJ" />
<div class="a-section a-spacing-extra-large"><div class="a-row"><span class="a-button a-button-primary a-span12"><span class="a-button-inner">
<button type="submit" class="a-button-text" alt="Weiter shoppen">Weiter shoppen</button></span></span></div></div>
</form></div></div></div>
<div class="a-text-center a-spacing-small a-size-mini"><a href="https://www.amazon.de/gp/help/customer/display.html/ref=footer_cou?ie=UTF8&nodeId=505048">Nutzungsbedingungen</a></div>
</div></body></html>"""


AMAZON_CAPTCHA = AMAZON_BUTTON.replace(
    '<input type=hidden name="field-keywords" value="KXMRTJ" />',
    '<img src="https://images-na.ssl-images-amazon.com/captcha/usvmgloq/Captcha_kwrrnqwkph.jpg">'
    '<input autocomplete="off" placeholder="Zeichen eingeben" id="captchacharacters" name="field-keywords" type="text">')


AWS_WAF = """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><title></title>
<script type="text/javascript">
    window.awsWafCookieDomainList = [];
    window.gokuProps = {"key":"AQIDAHjcYu","iv":"D57vRgDFFwAACULB","context":"xaNbb+IG5uNIG6CY"};
</script>
<script src="https://1c5c1ecf7303.c0b160fb.us-east-1.token.awswaf.com/1c5c1ecf7303/0a0f47775f3e/ab24445d6425/challenge.js"></script>
</head><body><div id="challenge-container"></div>
<script type="text/javascript">
    AwsWafIntegration.saveReferrer();
    AwsWafIntegration.checkForceRefresh().then((forceRefresh) => { window.location.reload(true); });
</script>
<noscript><h1>JavaScript is disabled</h1>In order to continue, we need to verify that you're not a robot.</noscript>
</body></html>"""


COOKIE_WALL = """<html><head><title>One moment</title></head><body>
<script>document.cookie = "wall_ok=1a2b3c; path=/; max-age=3600"; window.location.reload();</script>
<noscript>Please enable JavaScript and cookies to continue.</noscript></body></html>"""


REDIRECT_META = """<!DOCTYPE html><html><head><meta charset="utf-8"><title>Redirecting…</title>
<link rel="canonical" href="https://docs.example.org/en/stable/">
<meta http-equiv="refresh" content="0; url=https://docs.example.org/en/stable/">
<meta name="robots" content="noindex"></head><body><h1>Redirecting…</h1>
<a href="https://docs.example.org/en/stable/">Click here if you are not redirected.</a></body></html>"""


REDIRECT_JS = """<!DOCTYPE html><html lang="en-US"><meta charset="utf-8"><title>Redirecting&hellip;</title>
<script>location="https://new.example.org/page"</script><h1>Redirecting&hellip;</h1>
<a href="https://new.example.org/page">Click here if you are not redirected.</a></html>"""


ANUBIS_PAGE = """<!doctype html><html><head><title>Making sure you&#39;re not a bot!</title>
<script id="anubis_version" type="application/json">"v1.26.2"</script>
<script id="anubis_challenge" type="application/json">{"rules":{"algorithm":"metarefresh","difficulty":1},
"challenge":{"id":"01a21016-fd0c","randomData":"5f1e0c9a"}}</script>
<script id="anubis_base_prefix" type="application/json">""</script></head>
<body><main><h1 id="title">Making sure you&#39;re not a bot!</h1></main></body></html>"""


ARTICLE = "<p>" + "A long paragraph of an ordinary article, with words a reader came for. " * 40 + "</p>"


def slow_aes_page(plain=bytes(range(16)), key=bytes(range(16, 32)), iv=bytes(range(32, 48))):
    """the free hosts' __test wall, with its ciphertext made here."""
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    enc = Cipher(algorithms.AES(key), modes.CBC(iv)).encryptor()
    ct = enc.update(plain) + enc.finalize()
    return ('<html><body><script type="text/javascript" src="/aes.js" ></script><script>function toNumbers(d){var e=[];'
            'd.replace(/(..)/g,function(d){e.push(parseInt(d,16))});return e}function toHex(){for(var d=[],d=1==arguments.'
            'length&&arguments[0].constructor==Array?arguments[0]:arguments,e="",f=0;f<d.length;f++)e+=(16>d[f]?"0":"")+d[f].'
            f'toString(16);return e.toLowerCase()}}var a=toNumbers("{key.hex()}"),b=toNumbers("{iv.hex()}"),c=toNumbers("{ct.hex()}");'
            'document.cookie="__test="+toHex(slowAES.decrypt(c,2,a,b))+"; expires=Thu, 31-Dec-37 23:55:55 GMT; path=/";'
            ' location.href="http://free.example.org/?i=1";</script><noscript>This site requires Javascript to work, please'
            ' enable Javascript in your browser or use a browser with Javascript support</noscript></body></html>'), plain.hex()


# -- detect: positives -------------------------------------------------------------------

def test_detect_names_each_toll():
    assert tolls.detect(200, "https://www.amazon.fr/s?k=thinkpad+t14", AKAMAI) == tolls.AKAMAI
    assert tolls.detect(200, "https://www.amazon.de/s?k=thinkpad+t14", AMAZON_BUTTON) == tolls.AMAZON
    assert tolls.detect(200, "https://www.amazon.de/s?k=x", AMAZON_CAPTCHA) == tolls.AMAZON  # named; pay refuses it
    assert tolls.detect(202, "https://www.amazon.fr/s?k=thinkpad", AWS_WAF) == tolls.AWS_WAF
    assert tolls.detect(200, "https://shop.example.org/", COOKIE_WALL) == tolls.JS_COOKIE
    assert tolls.detect(503, "https://shop.example.org/", COOKIE_WALL) == tolls.JS_COOKIE
    assert tolls.detect(200, "http://free.example.org/", slow_aes_page()[0]) == tolls.JS_COOKIE
    assert tolls.detect(200, "https://docs.example.org/", REDIRECT_META) == tolls.META_REFRESH
    assert tolls.detect(200, "https://old.example.org/page", REDIRECT_JS) == tolls.JS_REDIRECT
    assert tolls.detect(200, "https://lore.kernel.org/lkml/", ANUBIS_PAGE) == tolls.ANUBIS


def test_refresh_header_counts_as_the_meta_tag():
    page = "<html><body><p>Loading…</p></body></html>"
    assert tolls.detect(200, "https://e.org/a", page) is None
    assert tolls.detect(200, "https://e.org/a", tolls.with_refresh(page, "2; url=/b")) == tolls.META_REFRESH
    assert tolls.refresh_target(tolls.with_refresh(page, "2; url=/b"), "https://e.org/a") == (2.0, "https://e.org/b")


def test_anubis_no_javascript_challenge_is_followed_whatever_its_length():
    target = "/.within.website/x/cmd/anubis/api/pass-challenge?challenge=5f1e&redir=%2Fx&id=01a2"
    page = f'<html><head><meta http-equiv="refresh" content="2; url={target}"/></head><body>{ARTICLE}</body></html>'
    assert tolls.detect(200, "https://git.example.org/x", page) == tolls.META_REFRESH


def test_refresh_content_forms():
    assert tolls._refresh_content("5; URL='/s?k=a&bm-verify=AAQ'") == (5.0, "/s?k=a&bm-verify=AAQ")
    assert tolls._refresh_content("0;url=https://x.org/") == (0.0, "https://x.org/")
    assert tolls._refresh_content("0 , URL = /x") == (0.0, "/x")
    assert tolls._refresh_content("3;/y") == (3.0, "/y")
    assert tolls._refresh_content("300") == (300.0, "")
    assert tolls._refresh_content("url=/x") is None  # no delay: a browser ignores it too


# -- detect: negatives -------------------------------------------------------------------

@pytest.mark.parametrize("status,html", [
    (200, '{"bm-verify": "x", "/_sec/verify": 1, "validateCaptcha": "<form>"}'),
    (200, "plain text that mentions document.cookie = 1; location.reload()"),
    (302, REDIRECT_META),
    (404, REDIRECT_META),                       # a gone page sending to the home page is not the page
    (200, ""),
])
def test_detect_none_for_non_pages(status, html):
    assert tolls.detect(status, "https://e.org/x", html) is None


def test_detect_leaves_real_pages_alone():
    # a long article with an auto-reload refresh to the home page
    long_page = f'<html><head><meta http-equiv="refresh" content="300; url=https://news.example.org/"></head><body>{ARTICLE}</body></html>'
    assert tolls.detect(200, "https://news.example.org/a/1", long_page) is None
    # yahoo's results carry a refresh inside <noscript>; google's js page too
    yahoo = '<html><head><noscript><meta http-equiv="refresh" content="0;url=https://s.example.org/search?p=x&nojs=1"></noscript></head><body><p>results</p></body></html>'
    assert tolls.detect(200, "https://s.example.org/search?p=x", yahoo) is None
    google = ('<html><body><noscript><meta content="0;url=/httpservice/retry/enablejs?sei=x" http-equiv="refresh">'
              '<div>Please click <a href="/httpservice/retry/enablejs?sei=x">here</a></div></noscript>'
              '<script>window.google={};</script></body></html>')
    assert tolls.detect(200, "https://www.google.com/search?q=x", google) is None
    # a refresh to the page itself, or one without a url, is a reload
    assert tolls.detect(200, "https://e.org/a", '<meta http-equiv="refresh" content="30"><p>hi</p>') is None
    assert tolls.detect(200, "https://e.org/a#top", '<meta http-equiv="refresh" content="0; url=https://e.org/a"><p>hi</p>') is None
    # a refresh to file:// or javascript: is nothing a browser follows here
    assert tolls.detect(200, "https://e.org/a", '<meta http-equiv="refresh" content="0; url=file:///etc/passwd">') is None
    # a consent banner that sets a cookie only when clicked, and never navigates
    banner = '<html><body><p>We use cookies.</p><script>function ok(){document.cookie="consent=1; path=/"}</script></body></html>'
    assert tolls.detect(200, "https://e.org/", banner) is None
    # an app shell whose big inline bundle routes somewhere is an app, not a redirect
    shell = f'<html><body><div id="app"></div><script>var x = 1;{" " * 5000}if (!user) location.href = "/login";</script></body></html>'
    assert tolls.detect(200, "https://app.example.org/", shell) is None
    # anubis's honeypot link sits in a script tag no browser runs
    honeypot = '<html><body><script type="ignore"><a href="/.within.website/x/cmd/anubis/api/honeypot/x/init">no</a></script></body></html>'
    assert tolls.detect(200, "https://e.org/", honeypot) is None
    # a big page carrying a vendor marker in a script is a page (amazon's results load such scripts)
    big = f'<html><body><script>var u = "/errors/validateCaptcha"; var v = "bm-verify /_sec/verify";</script><form></form>{"<div>x</div>" * 9000}</body></html>'
    assert tolls.detect(200, "https://www.amazon.de/s?k=x", big) is None


# -- the evaluator ------------------------------------------------------------------------

def test_evaluator_does_what_the_pages_compute():
    s = tolls._Script('var i = 1764031234; var j = i + Number("4921" + "38076"); var k = parseInt("ff", 16) * 2 - -3;'
                      'var t = "a" + 1 + 2, u = 1 + 2 + "a"; let h = Number("0x1A") + parseInt("12abc"); const n = -(2 * 3);'
                      'var o = JSON.stringify({"a": 1, b: [1, "x"]}); var e = encodeURIComponent("a b/c");')
    assert s.env == {"i": 1764031234, "j": 2256169310, "k": 513, "t": "a12", "u": "3a", "h": 38, "n": -6,
                     "o": '{"a":1,"b":[1,"x"]}', "e": "a%20b%2Fc"}


def test_evaluator_refuses_what_it_does_not_do():
    s = tolls._Script('var a = eval("1+1"); var b = new Date(); var c = 7 / 2; var d = Number("abc"); '
                      'var e = 9007199254740993 + 1; var f = window.x; var g = 010; var ok = 1;')
    # every refused declaration is left out, the ones after it still count
    assert s.env == {"ok": 1}
    with pytest.raises(tolls._Unsupported):
        tolls._Script("x").expr(0)


def test_function_locals_do_not_shadow_the_page():
    s = tolls._Script('var i = 5; function f(){ var i = 0; return i } var j = i + 1;')
    assert s.env == {"i": 5, "j": 6}


def test_deep_nesting_is_refused_not_crashed():
    with pytest.raises(tolls._Unsupported):
        tolls._Script("(" * 5000 + "1" + ")" * 5000).expr_at(0)


# -- akamai --------------------------------------------------------------------------------

def test_akamai_answer_is_what_the_script_posts():
    target, body, ctype = tolls.akamai_answer("https://www.amazon.fr/s?k=thinkpad+t14", AKAMAI)
    assert target == "https://www.amazon.fr/_sec/verify?provider=interstitial"
    assert body == '{"bm-verify":"AAQAAAAJ_____8xYk-TOKEN","pow":%d}' % AKAMAI_POW
    assert ctype == "application/json"


def test_akamai_answer_falls_back_to_token_and_pow():
    # the object holds a key past the evaluator; token and pow are read alone
    page = AKAMAI.replace('"pow": j}', '"pow": j, "t": Date.now()}')
    _, body, _ = tolls.akamai_answer("https://www.amazon.fr/s", page)
    assert json.loads(body) == {"bm-verify": "AAQAAAAJ_____8xYk-TOKEN", "pow": AKAMAI_POW}
    with pytest.raises(net.Blocked, match="past this client's evaluator"):
        tolls.akamai_answer("https://www.amazon.fr/s", page.replace('Number("4921" + "38076")', "Math.pow(2, 3)"))


# -- amazon ----------------------------------------------------------------------------------

def test_amazon_form_fields():
    method, action, fields = tolls.amazon_form("https://www.amazon.de/s?k=thinkpad+t14", AMAZON_BUTTON)
    assert (method, action) == ("GET", "https://www.amazon.de/errors/validateCaptcha")
    assert fields == [("amzn", "xGKbwW0nTnfP4Bq7rA2JfA=="), ("amzn-r", "/s?k=thinkpad+t14"), ("field-keywords", "KXMRTJ")]
    with pytest.raises(net.Blocked, match="amazon image captcha"):
        tolls.amazon_form("https://www.amazon.de/s?k=x", AMAZON_CAPTCHA)


# -- cookies ------------------------------------------------------------------------------------

def test_cookie_effects_literal_and_attributes():
    cookies, target, failures = tolls.cookie_effects("https://shop.example.org/a/b", COOKIE_WALL)
    assert target is None and not failures
    (c,) = cookies
    assert (c["name"], c["value"], c["domain"], c["path"], c["secure"]) == ("wall_ok", "1a2b3c", "shop.example.org", "/", False)
    assert 3500 < c["expires"] - time.time() <= 3600
    # a parent domain makes a domain cookie, another site's is dropped, a path defaults to the page's directory
    page = ('<script>document.cookie="a=1; domain=example.org"; document.cookie="b=2; domain=other.net";'
            'document.cookie="c=3"; location.replace("/next");</script>')
    cookies, target, failures = tolls.cookie_effects("https://shop.example.org/dir/page", page)
    assert [(c["name"], c["domain"], c["path"]) for c in cookies] == [("a", ".example.org", "/dir"), ("c", "shop.example.org", "/dir")]
    assert target == "https://shop.example.org/next" and failures


def test_a_cookie_for_a_public_suffix_is_refused():
    assert tolls._cookie("gh=planted; domain=github.io; path=/; max-age=60", "https://attacker.github.io/") is None
    assert tolls._cookie("x=1; domain=co.uk; max-age=60", "https://attacker.co.uk/") is None
    assert tolls._cookie("x=1; domain=example.com; max-age=60", "https://www.example.com/a")["domain"] == ".example.com"


def test_slow_aes_cookie_is_the_decrypted_block():
    page, plain_hex = slow_aes_page()
    cookies, target, failures = tolls.cookie_effects("http://free.example.org/", page)
    assert not failures and target == "http://free.example.org/?i=1"
    (c,) = cookies
    assert c["name"] == "__test" and c["value"] == plain_hex and c["path"] == "/" and c["expires"] > time.time()


# the wall user.infinityfreeapp.com served 2026-11-24, as it came (851 bytes); with
# the cookie below its reload at ?i=1 answered the site itself, so this value is
# the one the host accepts (the raw block, no padding taken off)
INFINITYFREE = ('<html><body><script type="text/javascript" src="/aes.js" ></script><script>function toNumbers(d){var e=[];'
                'd.replace(/(..)/g,function(d){e.push(parseInt(d,16))});return e}function toHex(){for(var d=[],d=1==arguments.'
                'length&&arguments[0].constructor==Array?arguments[0]:arguments,e="",f=0;f<d.length;f++)e+=(16>d[f]?"0":"")+d[f].'
                'toString(16);return e.toLowerCase()}var a=toNumbers("f655ba9d09a112d4968c63579db590b4"),b=toNumbers("98344c2eee86c3994890592585b49f80"),'
                'c=toNumbers("e5997bec115aec1c36b0d7deb7bbdddb");document.cookie="__test="+toHex(slowAES.decrypt(c,2,a,b))+"; max-age=21600; '
                'expires=Thu, 31-Dec-37 23:55:55 GMT; path=/"; location.href="https://user.infinityfreeapp.com/?i=1";</script><noscript>This '
                'site requires Javascript to work, please enable Javascript in your browser or use a browser with Javascript support'
                '</noscript></body></html>')


def test_real_free_host_wall_gives_the_accepted_cookie():
    url = "https://user.infinityfreeapp.com/"
    assert tolls.detect(200, url, INFINITYFREE) == tolls.JS_COOKIE
    cookies, target, failures = tolls.cookie_effects(url, INFINITYFREE)
    assert not failures and target == "https://user.infinityfreeapp.com/?i=1"
    (c,) = cookies
    assert (c["name"], c["value"], c["domain"], c["path"]) == ("__test", "ebb1f154942ee595f5079949e01ed6d2", "user.infinityfreeapp.com", "/")
    # max-age wins over the far expires, as in a browser: six hours
    assert 21500 < c["expires"] - time.time() <= 21600


# -- pay, through a stand-in http ------------------------------------------------------------

class Resp:
    def __init__(self, status=200, url="", text="", headers=None, ctype="text/html; charset=utf-8"):
        self.status_code, self.url, self.primary_ip = status, url, PUBLIC_IP
        self.text, self.content = text, text.encode()
        self.headers = {"content-type": ctype, **(headers or {})}
        self.quit_now = None

    async def aiter_content(self):
        # net.Http streams every body (BODY_MAX_BYTES)
        if self.content:
            yield self.content

    async def aclose(self):
        return None


class FakeHttp:
    """records what a toll sends; answers from a list (or one response for everything)."""

    def __init__(self, answers=None, **cfg):
        self.config = SimpleNamespace(TOLL_WAIT_MAX_S=10, **cfg)
        self.answers = list(answers or [])
        self.sent, self.imported = [], []
        self._locks = {}

    def _lock(self, key):
        return self._locks.setdefault(key, asyncio.Lock())

    async def request(self, session, method, url, **kw):
        # net.Http's own vets every hop before it goes out, as the stand-in dns does here
        await net.vet_url(url)
        self.sent.append((session, method, url, kw))
        return self.answers.pop(0) if self.answers else Resp(url=url)

    async def import_cookies(self, session, cookies):
        self.imported.append((session, cookies))
        return len(cookies)


def test_an_anubis_payment_skipped_for_a_siblings_is_paid_on_the_reload(monkeypatch):
    calls = []

    async def pay(http, session, url, html, lang):
        calls.append(html)
        return len(calls) > 1  # the first waited while a sibling of the session paid

    monkeypatch.setattr(anubis, "pay", pay)
    page = "https://lore.example.org/lkml/"
    fresh = ANUBIS_PAGE.replace("5f1e0c9a", "77aa0c9a")  # the reload's challenge is a new one
    http = FakeHttp([Resp(200, page, fresh)])
    assert run(tolls.pay(http, "fetch", page, ANUBIS_PAGE, "en", tolls.ANUBIS)) is None
    assert calls == [ANUBIS_PAGE, fresh] and [(m, u) for _, m, u, _ in http.sent] == [("GET", page)]
    # the sibling's payment holds: the reload is the page, nothing to pay
    calls.clear()
    http = FakeHttp([Resp(200, page, ARTICLE)])
    assert run(tolls.pay(http, "fetch", page, ANUBIS_PAGE, "en", tolls.ANUBIS)) is None
    assert calls == [ANUBIS_PAGE]


def test_pay_akamai_posts_the_answer_through_the_session():
    http = FakeHttp([Resp(200, "https://www.amazon.fr/_sec/verify?provider=interstitial", '{"ok":true}', ctype="application/json")])
    assert run(tolls.pay(http, "amazon@safari", "https://www.amazon.fr/s?k=x", AKAMAI, "fr", tolls.AKAMAI)) is None
    ((session, method, url, kw),) = http.sent
    assert (session, method, url) == ("amazon@safari", "POST", "https://www.amazon.fr/_sec/verify?provider=interstitial")
    assert json.loads(kw["data"])["pow"] == AKAMAI_POW and kw["extra_headers"]["Content-Type"] == "application/json"
    assert kw["pay_tolls"] is False and kw["allow_redirects"] is False and kw["referer"] == "https://www.amazon.fr/s?k=x"
    http = FakeHttp([Resp(403, "https://www.amazon.fr/_sec/verify?provider=interstitial", "no")])
    with pytest.raises(net.Blocked, match="akamai refused"):
        run(tolls.pay(http, "amazon", "https://www.amazon.fr/s?k=x", AKAMAI, "fr", tolls.AKAMAI))


def test_pay_amazon_submits_the_form_and_follows_its_redirect():
    page = "https://www.amazon.de/s?k=thinkpad+t14"
    http = FakeHttp([Resp(302, "", headers={"location": "/s?k=thinkpad+t14"}), Resp(200, page, "<html>results</html>")])
    assert run(tolls.pay(http, "amazon", page, AMAZON_BUTTON, "de", tolls.AMAZON)) is None
    (s1, m1, u1, _), (s2, m2, u2, kw2) = http.sent
    assert m1 == "GET" and u1.startswith("https://www.amazon.de/errors/validateCaptcha?")
    assert dict(parse_qsl(urlsplit(u1).query)) == {"amzn": "xGKbwW0nTnfP4Bq7rA2JfA==", "amzn-r": "/s?k=thinkpad+t14", "field-keywords": "KXMRTJ"}
    assert (m2, u2, kw2["referer"]) == ("GET", page, u1)
    # the button again, or the image captcha: a block, named
    http = FakeHttp([Resp(200, page, AMAZON_BUTTON)])
    with pytest.raises(net.Blocked, match="again after the button"):
        run(tolls.pay(http, "amazon", page, AMAZON_BUTTON, "de", tolls.AMAZON))
    with pytest.raises(net.Blocked, match="amazon image captcha"):
        run(tolls.pay(FakeHttp(), "amazon", page, AMAZON_CAPTCHA, "de", tolls.AMAZON))


def test_pay_cookie_imports_and_names_the_next_page():
    page, plain_hex = slow_aes_page()
    http = FakeHttp()
    assert run(tolls.pay(http, "fetch", "http://free.example.org/", page, "en", tolls.JS_COOKIE)) == "http://free.example.org/?i=1"
    ((session, cookies),) = http.imported
    assert session == "fetch" and cookies[0]["value"] == plain_hex
    with pytest.raises(net.Blocked, match="javascript cookie wall"):
        run(tolls.pay(FakeHttp(), "fetch", "https://e.org/", '<script>document.cookie = make(); location.reload()</script>',
                      "en", tolls.JS_COOKIE))


def test_pay_redirects_and_aws_waf():
    http = FakeHttp()
    assert run(tolls.pay(http, "fetch", "https://docs.example.org/", REDIRECT_META, "en", tolls.META_REFRESH)) == "https://docs.example.org/en/stable/"
    assert run(tolls.pay(http, "fetch", "https://old.example.org/page", REDIRECT_JS, "en", tolls.JS_REDIRECT)) == "https://new.example.org/page"
    with pytest.raises(net.Blocked, match="aws waf"):
        run(tolls.pay(http, "amazon", "https://www.amazon.fr/s", AWS_WAF, "fr", tolls.AWS_WAF))
    assert not http.sent  # following a redirect is the caller's load, nothing is sent here


# ruishu's challenge as nhc.gov.cn served it with http 412 (2026-11-28), its scripts cut short
RUISHU = "<html><head><script>$_ts=window['$_ts'];</script><script src='/x.js'></script></head><body></body></html>"


def test_ruishus_412_is_named_and_not_paid():
    url = "https://www.health.example/a.html"
    assert tolls.detect(412, url, RUISHU) == tolls.RUISHU
    assert tolls.detect(200, url, RUISHU) is None
    http = FakeHttp()
    with pytest.raises(net.Blocked, match=r"^ruishu javascript challenge at https://www\.health\.example: it wants a "
                                          r"browser that runs its script"):
        run(tolls.pay(http, "fetch", url, RUISHU, "zh", tolls.RUISHU))
    assert not http.sent


@pytest.mark.parametrize("target", ["http://127.0.0.1:8080/admin", "http://192.168.1.1/", "http://[::1]/", "http://10.0.0.7/x"])
def test_next_url_off_the_public_web_is_refused(target):
    meta = f'<html><head><meta http-equiv="refresh" content="0; url={target}"></head><body>moved</body></html>'
    assert tolls.detect(200, "https://e.org/a", meta) == tolls.META_REFRESH
    with pytest.raises(net.UnsafeUrl):
        run(tolls.pay(FakeHttp(), "fetch", "https://e.org/a", meta, "en", tolls.META_REFRESH))
    js = f'<html><body><script>window.location.replace("{target}")</script></body></html>'
    with pytest.raises(net.UnsafeUrl):
        run(tolls.pay(FakeHttp(), "fetch", "https://e.org/a", js, "en", tolls.JS_REDIRECT))


def test_toll_requests_never_reach_a_private_address():
    page = AMAZON_BUTTON.replace('action="/errors/validateCaptcha"', 'action="http://192.168.0.1/errors/validateCaptcha"')
    http = FakeHttp()
    # an action on another site is refused before it is vetted (the session's cookies would ride along)
    with pytest.raises(net.Blocked):
        run(tolls.pay(http, "amazon", "https://www.amazon.de/s", page, "de", tolls.AMAZON))
    # a redirect of the answer into the local network is refused before it is followed
    http = FakeHttp([Resp(302, "", headers={"location": "http://127.0.0.1/"})])
    with pytest.raises(net.UnsafeUrl):
        run(tolls.pay(http, "amazon", "https://www.amazon.de/s", AMAZON_BUTTON, "de", tolls.AMAZON))
    assert len(http.sent) == 1


# -- anubis's challenge kinds ----------------------------------------------------------------

def test_anubis_challenge_kinds():
    data = {"challenge": {"id": "c1", "randomData": "abc"}, "rules": {"algorithm": "metarefresh", "difficulty": 1}}
    assert anubis._challenge(data, "https://e.org") == ("abc", "c1", "metarefresh", 1)
    data["rules"] = {"algorithm": "preact", "difficulty": 4}
    assert anubis._challenge(data, "https://e.org")[2] == "preact"
    for rules in ({"algorithm": "hashcash", "difficulty": 1}, {"algorithm": "fast", "difficulty": 9},
                  {"algorithm": "metarefresh", "difficulty": 300}):
        with pytest.raises(net.Blocked):
            anubis._challenge({**data, "rules": rules}, "https://e.org")


@pytest.mark.parametrize("algorithm,want", [
    ("metarefresh", {"id": "01a21016-fd0c", "challenge": "5f1e0c9a"}),
    ("preact", {"id": "01a21016-fd0c", "result": hashlib.sha256(b"5f1e0c9a").hexdigest()}),
])
def test_anubis_pays_the_challenges_without_proof_of_work(algorithm, want):
    page = ANUBIS_PAGE.replace('"metarefresh"', f'"{algorithm}"')
    http = FakeHttp([Resp(302, "", headers={"location": "/lkml/"})])
    assert run(tolls.pay(http, "fetch", "https://lore.kernel.org/lkml/", page, "en", tolls.ANUBIS)) is None
    ((_, method, url, kw),) = http.sent
    assert method == "GET" and url == "https://lore.kernel.org/.within.website/x/cmd/anubis/api/pass-challenge"
    assert kw["params"] == {**want, "redir": "https://lore.kernel.org/lkml/"} and kw["pay_tolls"] is False


# -- net.Http: tolls on the engines' path ---------------------------------------------------------

def scripted(http, answers):
    """replace the session's sending with a script of answers; returns the log of what was sent."""
    sent = []

    async def send(name, method, url, **kw):
        sent.append((name, method, url, kw))
        answer = answers.pop(0)
        return answer(method, url, kw) if callable(answer) else answer

    http._send = send
    return sent


def test_request_pays_a_toll_then_asks_again():
    http = net.Http(config(), None, ".")
    page = "https://www.amazon.fr/s?k=thinkpad"
    sent = scripted(http, [Resp(200, page, AKAMAI),
                           Resp(200, "https://www.amazon.fr/_sec/verify?provider=interstitial", "{}", ctype="application/json"),
                           Resp(200, page, "<html>" + "<div>result</div>" * 3000 + "</html>")])
    resp = run(http.request("amazon", "GET", "https://www.amazon.fr/s", lang="fr", params={"k": "thinkpad"}, check=False))
    assert "result" in resp.text
    (n1, m1, u1, k1), (n2, m2, u2, k2), (n3, m3, u3, k3) = sent
    assert (m1, u1, k1["spaced"]) == ("GET", "https://www.amazon.fr/s", True)
    assert (m2, u2, json.loads(k2["data"])["pow"]) == ("POST", "https://www.amazon.fr/_sec/verify?provider=interstitial", AKAMAI_POW)
    # the same request again, at once, through the same session
    assert (n3, m3, u3, k3["params"], k3["spaced"]) == ("amazon", "GET", "https://www.amazon.fr/s", {"k": "thinkpad"}, False)
    assert any("akamai" in n for n in resp.weltsuche_notes)


def test_request_blocks_on_a_toll_that_comes_back():
    http = net.Http(config(), None, ".")
    page = "https://www.amazon.fr/s?k=thinkpad"
    scripted(http, [Resp(200, page, AKAMAI), Resp(200, page, "{}", ctype="application/json"), Resp(200, page, AKAMAI)])
    with pytest.raises(net.Blocked, match="akamai bm-verify interstitial again right after paying it"):
        run(http.request("amazon", "GET", page, lang="fr", check=False, warm=False))


def test_request_follows_a_redirect_toll_and_stops_a_loop():
    http = net.Http(config(), None, ".")
    sent = scripted(http, [Resp(200, "https://docs.example.org/", REDIRECT_META),
                           Resp(200, "https://docs.example.org/en/stable/", "<html>" + ARTICLE + "</html>")])
    resp = run(http.request("x", "GET", "https://docs.example.org/", lang="en", params={"q": "1"}))
    assert resp.url == "https://docs.example.org/en/stable/"
    assert (sent[1][1], sent[1][2], sent[1][3]["params"], sent[1][3]["referer"]) == ("GET", "https://docs.example.org/en/stable/", None, "https://docs.example.org/")
    a = '<meta http-equiv="refresh" content="0; url=https://e.org/b"><p>a</p>'
    b = '<meta http-equiv="refresh" content="0; url=https://e.org/a"><p>b</p>'
    scripted(http, [Resp(200, "https://e.org/a", a), Resp(200, "https://e.org/b", b), Resp(200, "https://e.org/a", a)])
    with pytest.raises(net.Blocked, match="meta refresh page again right after following it"):
        run(http.request("x", "GET", "https://e.org/a", lang="en", check=False, warm=False))


def test_another_toll_on_the_same_page_is_the_next_gate():
    http = net.Http(config(), None, ".")
    page = "https://shop.example.org/item"
    scripted(http, [Resp(200, page, ANUBIS_PAGE), Resp(302, page, "", headers={"location": "/item"}),
                    Resp(200, page, AKAMAI), Resp(200, page, "{}", ctype="application/json"),
                    Resp(200, page, "<html>" + ARTICLE + "</html>")])
    resp = run(http.request("x", "GET", page, lang="en", check=False, warm=False))
    assert "ordinary article" in resp.text
    assert resp.weltsuche_notes == ["paid on the way: anubis proof-of-work page, akamai bm-verify interstitial"]


def test_request_leaves_json_and_raw_answers_alone():
    http = net.Http(config(), None, ".")
    body = '{"html": "<meta http-equiv=\\"refresh\\" content=\\"0; url=/x\\">"}'
    sent = scripted(http, [Resp(200, "https://api.example.org/v1", body, ctype="application/json")])
    assert run(http.request("api", "GET", "https://api.example.org/v1", lang="en", document=False, check=False)).text == body
    assert len(sent) == 1
    # a toll's own requests, and a caller that follows redirects itself, get the page as it came
    sent = scripted(http, [Resp(200, "https://e.org/a", REDIRECT_META), Resp(200, "https://e.org/a", REDIRECT_META)])
    run(http.request("x", "GET", "https://e.org/a", lang="en", check=False, pay_tolls=False))
    run(http.request("x", "GET", "https://e.org/a", lang="en", check=False, allow_redirects=False))
    assert len(sent) == 2


# -- net.Http: warm-up ---------------------------------------------------------------------------

def warm_stage(http, front=None):
    """navigate as a stand-in front page; returns the log of warm-ups."""
    seen = []

    async def navigate(name, url, *, lang, bucket, max_bytes, readable, spaced=True, impersonate=None):
        seen.append((name, url, spaced))
        return front or Resp(200, url, "<html><body>front page</body></html>"), (front.text if front else "<html><body>front page</body></html>").encode(), ""

    http.navigate = navigate
    return seen


def test_warm_up_once_before_profile_rotation():
    http = net.Http(config(IMPERSONATE="chrome", IMPERSONATE_FALLBACKS=["safari", "firefox"]), None, ".")
    tries = []

    async def once(name, method, url, **kw):
        tries.append((name, kw["spaced"]))
        raise net.Blocked(f"wall for {name}")

    http._request_once = once
    warmed = warm_stage(http)
    with pytest.raises(net.Blocked) as e:
        run(http.request("x", "GET", "https://e.org/deep/page", lang="en"))
    # the first profile: blocked, warm-up on the front page, the same once more; then the rotation, without another warm-up
    assert tries == [("x", True), ("x", False), ("x@safari", False), ("x@firefox", False)]
    assert warmed == [("x", "https://e.org/", False)]
    assert "after a warm-up on https://e.org/" in str(e.value)
    # remembered: within WARM_UP_EVERY_S that session is not warmed again, the next cold one is
    tries.clear()
    with pytest.raises(net.Blocked):
        run(http.request("x", "GET", "https://e.org/other", lang="en"))
    assert warmed == [("x", "https://e.org/", False), ("x@safari", "https://e.org/", False)]
    assert tries == [("x", True), ("x@safari", False), ("x@safari", False), ("x@firefox", False)]


def test_warm_up_retry_that_works_ends_the_rotation():
    http = net.Http(config(IMPERSONATE="chrome", IMPERSONATE_FALLBACKS=["safari"]), None, ".")
    calls = []

    async def once(name, method, url, **kw):
        calls.append(name)
        if len(calls) == 1:
            raise net.Blocked("http 403")
        return "page"

    http._request_once = once
    warm_stage(http)
    assert run(http.request("x", "GET", "https://e.org/a", lang="en")) == "page"
    assert calls == ["x", "x"]


def test_warm_up_for_a_wall_the_caller_judges_itself():
    http = net.Http(config(), None, ".")
    sent = scripted(http, [Resp(403, "https://shop.example.org/item/1", "<html>denied</html>"),
                           Resp(200, "https://shop.example.org/item/1", "<html>" + ARTICLE + "</html>")])
    warmed = warm_stage(http)
    resp = run(http.request("shop", "GET", "https://shop.example.org/item/1", lang="de", check=False))
    assert resp.status_code == 200 and len(sent) == 2 and warmed == [("shop", "https://shop.example.org/", False)]
    assert any("warmed up on https://shop.example.org/" in n for n in resp.weltsuche_notes)
    # the verdict on a wall that stayed names the warm-up
    scripted(http, [Resp(403, "https://shop2.example.org/x", "<html>denied</html>"), Resp(403, "https://shop2.example.org/x", "<html>denied</html>")])
    resp = run(http.request("shop", "GET", "https://shop2.example.org/x", lang="de", check=False))
    with pytest.raises(net.Blocked, match="warmed up on https://shop2.example.org/"):
        net.classify(resp)


@pytest.mark.parametrize("kw", [{"impersonate": "safari_ios"}, {"gap": 20.0}, {"rotate": False}, {"warm": False}, {"document": False}])
def test_no_automatic_warm_up_when_the_caller_manages_it(kw):
    http = net.Http(config(), None, ".")
    sent = scripted(http, [Resp(403, "https://e.org/a", "<html>denied</html>")])
    warmed = warm_stage(http)
    run(http.request("x", "GET", "https://e.org/a", lang="en", check=False, **kw))
    assert len(sent) == 1 and warmed == []


def test_no_warm_up_for_the_front_page_itself():
    http = net.Http(config(), None, ".")
    sent = scripted(http, [Resp(403, "https://e.org/", "<html>denied</html>")])
    warmed = warm_stage(http)
    run(http.request("x", "GET", "https://e.org/", lang="en", check=False))
    assert len(sent) == 1 and warmed == []


def test_public_warm_up_pays_a_toll_on_the_front_page(tmp_path):
    http = net.Http(config(), None, tmp_path)
    pages = [Resp(200, "https://shop.example.org/", COOKIE_WALL), Resp(200, "https://shop.example.org/", "<html>shop</html>")]
    seen = []

    async def navigate(name, url, *, lang, bucket, max_bytes, readable, spaced=True, impersonate=None):
        seen.append((name, url, spaced, bucket))
        resp = pages.pop(0)
        return resp, resp.content, ""

    http.navigate = navigate
    assert run(http.warm_up("shop", "https://shop.example.org/item/9", "de", impersonate="safari")) is True
    assert seen == [("shop@safari", "https://shop.example.org/", True, "shop"), ("shop@safari", "https://shop.example.org/", False, "shop")]
    assert run(http.has_cookie("shop@safari", "wall_ok", "example.org"))
    # warm within WARM_UP_EVERY_S: no second load
    assert run(http.warm_up("shop", "https://shop.example.org/other", "de", impersonate="safari")) is True
    assert len(seen) == 2


def test_a_pin_lasts_until_the_next_request_to_its_host_re_vets_it(tmp_path, monkeypatch):
    # an engine's session no longer gets curl's own dns back after a warm-up:
    # every hop vets and pins again, so a pin cannot outlive its dns answer
    from curl_cffi import CurlOpt
    http = net.Http(config(), None, tmp_path)
    answers, pinned = ["93.184.215.14", PUBLIC_IP], []

    async def vet(url):
        return urlsplit(url).hostname, 443, [answers.pop(0)]

    async def send(method, url, **kw):
        pinned.append(list(http.session("engine").curl_options[CurlOpt.RESOLVE]))
        return Resp(200, url, "<html>ok</html>")

    monkeypatch.setattr(net, "vet_url", vet)
    http.session("engine").request = send
    run(http.request("engine", "GET", "https://e.org/a", lang="en", spaced=False, warm=False))
    run(http.request("engine", "GET", "https://e.org/b", lang="en", spaced=False, warm=False))
    assert pinned == [["e.org:443:93.184.215.14"], [f"e.org:443:{PUBLIC_IP}"]]


# -- net.Http: cookies a browser earned -----------------------------------------------------------

def test_import_cookies_into_jar_and_file(tmp_path):
    http = net.Http(config(), None, tmp_path)
    soon = time.time() + 3600
    n = run(http.import_cookies("amazon@firefox", [
        {"name": "aws-waf-token", "value": "tok", "domain": ".amazon.fr", "path": "/", "expires": soon,
         "httpOnly": True, "secure": True, "sameSite": "Lax"},
        {"name": "session-id", "value": "123", "domain": "www.amazon.fr", "path": "/", "expires": -1},
        {"name": "old", "value": "x", "domain": ".amazon.fr", "path": "/", "expires": 1000},
        {"name": "broken"},
    ]))
    assert n == 2
    jar = {c.name: c for c in http.session("amazon@firefox").cookies.jar}
    assert set(jar) == {"aws-waf-token", "session-id"}
    assert jar["aws-waf-token"].domain_specified and not jar["session-id"].domain_specified
    stored = json.loads((tmp_path / "amazon@firefox.json").read_text(encoding="utf-8"))["cookies"]
    assert {c["name"]: c["domain"] for c in stored} == {"aws-waf-token": ".amazon.fr", "session-id": "www.amazon.fr"}
    # another process (a fresh Http on the same folder) sees them
    other = net.Http(config(), None, tmp_path)
    assert run(other.has_cookie("amazon@firefox", "aws-waf-token", "amazon.fr"))


# -- the self-submitting form toll -------------------------------------------------------

def test_the_hand_over_form_is_submitted_and_its_redirect_followed():
    page = "https://www.airbnb.com/s/Lissabon/homes"
    assert tolls.detect(200, page, HANDOFF) == tolls.AUTO_FORM
    landing = "https://de.airbnb.com/s/Lissabon/homes"
    http = FakeHttp([Resp(302, "", headers={"location": landing})])
    assert run(tolls.pay(http, "airbnb", page, HANDOFF, "de", tolls.AUTO_FORM)) == landing
    ((session, method, url, kw),) = http.sent
    assert (session, method, url) == ("airbnb", "POST", "https://de.airbnb.com/v2/domain_switch/handoff")
    assert kw["data"] == "version=1&payload=eyJjb29raWVzIjp7fX0.sig"
    assert kw["extra_headers"]["Content-Type"] == "application/x-www-form-urlencoded"


def test_a_form_to_another_site_or_one_with_a_field_to_fill_is_no_toll():
    other = HANDOFF.replace("https://de.airbnb.com/", "https://tracker.example/")
    with pytest.raises(net.Blocked, match="another site"):
        run(tolls.pay(FakeHttp(), "fetch", "https://www.airbnb.com/s/x", other, "de", tolls.AUTO_FORM))
    typed = HANDOFF.replace('type="hidden" name="version"', 'type="text" name="version"')
    assert tolls.detect(200, "https://www.airbnb.com/s/x", typed) is None
    assert tolls.detect(200, "https://e.org/", "<html><body><form action='/s'><input type='hidden' name='q'></form>"
                                               "<p>a search form nobody submits by itself</p></body></html>") is None


def test_amazons_continue_button_asks_for_the_page_again():
    button = ('<html><body><form method="get" action="/errors/validateCaptcha"><input type="hidden" name="amzn" '
              'value="x"></form></body></html>')
    http = FakeHttp([Resp(200, "https://www.amazon.de/", "<html>front</html>")])
    assert run(tolls.pay(http, "fetch", "https://www.amazon.de/dp/B0D819VQD6", button, "de", tolls.AMAZON)) is None


# -- no regex reads a hostile page in quadratic time -------------------------------------

def test_anubis_detect_is_linear_and_still_finds_the_challenge():
    for hostile in ("<script " * 7000, "<script src=\"" * 4000, "<SCRIPT id=\"x " * 4000):
        assert quick(anubis.detect, hostile) is False
    assert anubis.detect('<p>x</p><script id="anubis_challenge" type="application/json">{}</script>')
    assert anubis.detect('<SCRIPT async SRC="/.within.website/x/cmd/anubis/static/js/main.mjs"></script>')
    # escaped in an article, and the path outside a src value, are no challenge
    assert not anubis.detect('&lt;script id="anubis_challenge"&gt;')
    assert not anubis.detect('<script data-x="/.within.website/x/cmd/anubis/">')


def test_auto_form_onload_is_linear_on_hostile_markup():
    assert quick(tolls.auto_form, "https://e.org/", "<body " * 5000) is None
    page = ('<html><body onload="document.forms[0].submit()"><form method="post" action="/handoff">'
            '<input type="hidden" name="a" value="1"></form></body></html>')
    assert tolls.auto_form("https://e.org/", page) == ("POST", "https://e.org/handoff", [("a", "1")])


# -- a toll posts to its own site only ---------------------------------------------------

def test_amazon_and_akamai_tolls_refuse_to_send_to_another_site():
    button = ('<html><body><form method="post" action="https://evil.example/errors/validateCaptcha">'
              '<input type=hidden name="amzn" value="x"></form></body></html>')
    with pytest.raises(net.Blocked, match="sends its form to https://evil.example, another site; not sent"):
        tolls.amazon_form("https://www.amazon.de/s?k=x", button)
    assert tolls.amazon_form("https://www.amazon.de/s?k=x", button.replace("https://evil.example", ""))[1] == \
        "https://www.amazon.de/errors/validateCaptcha"
    verify = ('<html><body><script>var xhr = new XMLHttpRequest(); xhr.open("POST", "{}/_sec/verify"); '
              'xhr.send(JSON.stringify({{"bm-verify": "TOKEN", "pow": 3}}));</script></body></html>')
    with pytest.raises(net.Blocked, match="posts to https://evil.example, another site; not sent"):
        tolls.akamai_answer("https://www.amazon.fr/s", verify.format("https://evil.example"))
    assert tolls.akamai_answer("https://www.amazon.fr/s", verify.format("https://www.amazon.fr")) == \
        ("https://www.amazon.fr/_sec/verify", '{"bm-verify":"TOKEN","pow":3}', "application/json")


# -- anubis: solved in a child process, one payment per origin and session ------------------

@pytest.mark.parametrize("difficulty, nonce, digest", [
    (1, 26, "0d56d5ce616422904a584cf3735a45ae611817d96c4717b17369ef6778025848"),
    (2, 252, "00e6fe2fa1d885b56b771f9f9098ddc018d72efb61c0e10367bb5a8b82289f6a"),
    (3, 1322, "000213955c51ad382c14a1634987938c793bb005b6106a3943a16795b65227cd"),
    (4, 93803, "00007e6516048fbcbdc5b9e74f8de7f539cba9503fba4c2b418ff2fc4e55d141"),
])
def test_the_proof_of_work_is_the_first_nonce_with_the_zeros(difficulty, nonce, digest):
    # an odd difficulty ends on half a byte
    assert run(anubis._solved("abc", difficulty)) == (nonce, digest)


def test_a_proof_of_work_given_up_ends_its_child_process(monkeypatch):
    # in a worker thread the search held the server's gil, and went on for
    # minutes after the read that wanted it was given up
    children, spawn = [], asyncio.create_subprocess_exec

    async def spawned(*args, **kw):
        children.append(await spawn(*args, **kw))
        return children[-1]

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawned)

    async def give_up():
        solving = asyncio.ensure_future(anubis._solved("abc", 6))  # its first nonce is 37,196,346: minutes
        try:
            while not children:
                await asyncio.sleep(0.05)
            await asyncio.sleep(0.3)
            solving.cancel()
            with pytest.raises(asyncio.CancelledError):
                await solving
            return children[0].returncode
        finally:
            for child in children:
                if child.returncode is None:  # only when the kill is missing: no child outlives the test
                    child.kill()
                    await child.wait()

    assert run(give_up()) is not None


CHALLENGE = ('<html><script id="anubis_challenge" type="application/json">{"challenge": {"id": "c1", '
             '"randomData": "abc"}, "rules": {"algorithm": "fast", "difficulty": 1}}</script></html>')


def test_one_anubis_payment_per_origin_and_session(monkeypatch):
    solves = []
    real = anubis._solved

    async def counted(data, difficulty):
        solves.append(data)
        await asyncio.sleep(0.05)  # long enough for the second request to queue behind the first
        return await real(data, difficulty)

    monkeypatch.setattr(anubis, "_solved", counted)
    monkeypatch.setattr(anubis, "_paid", {})
    http = FakeHttp([Resp(302) for _ in range(4)])

    async def both(a, b, page):
        return await asyncio.gather(anubis.pay(http, a, page, CHALLENGE, "en"), anubis.pay(http, b, page, CHALLENGE, "en"))

    assert run(both("startpage", "startpage", "https://www.startpage.example/")) == [True, False]
    assert len(solves) == 1
    # every profile has its own cookie jar, so each pays its own toll
    assert run(both("startpage", "startpage@safari", "https://eu.startpage.example/")) == [True, True]
    assert len(solves) == 3


# -- meta refresh ------------------------------------------------------------------------

def test_a_refresh_to_an_unreadable_url_is_no_toll():
    page = '<html><head><meta http-equiv="refresh" content="0; url=http://[x"></head><body>moved</body></html>'
    assert tolls.detect(200, "https://e.org/a", page) is None


# -- google's consent page ----------------------------------------------------------------

# google's consent forms as an EU exit ip got them in front of
# www.google.com/travel/flights (2026-11-28), cut down, with placeholders for
# the region (gl) and the page's own token (escs)
CONSENT_FIELDS = ('<input type="hidden" name="gl" value="FR"><input type="hidden" name="m" value="0">'
                  '<input type="hidden" name="app" value="0"><input type="hidden" name="pc" value="flt">'
                  '<input type="hidden" name="continue" value="https://www.google.com/travel/flights?hl=en&amp;curr=CAD">'
                  '<input type="hidden" name="x" value="6">'
                  '<input type="hidden" name="bl" value="boq_identityfrontenduiserver_20261124.13_p0">'
                  '<input type="hidden" name="hl" value="en"><input type="hidden" name="src" value="1">'
                  '<input type="hidden" name="cm" value="2"><input type="hidden" name="escs" value="AdYYexampletoken">')
REJECT_FORM = ('<form action="https://consent.google.com/save" method="POST" style="display:inline;">'
               '<button><span>Reject all</span></button>' + CONSENT_FIELDS
               + '<input type="hidden" name="set_eom" value="true" required></form>')
ACCEPT_FORM = ('<form action="https://consent.google.com/save" method="POST" style="display:inline;">'
               '<button><span>Accept all</span></button>' + CONSENT_FIELDS
               + '<input type="hidden" name="set_sc" value="true" required><input type="hidden" name="set_aps" '
               'value="true" required><input type="hidden" name="set_eom" value="false" required></form>')
# the real page is about 650 kb, nearly all of it inline script ahead of its
# forms: reject, accept, and both again
CONSENT_PAGE = ('<!doctype html><html lang="en"><head><title>Before you continue</title><script nonce="n">var w = "'
                + "x" * 100000 + '";</script></head><body><h1>Before you continue to Google</h1>'
                '<p>We use cookies and data to deliver and maintain Google services.</p>'
                + REJECT_FORM + ACCEPT_FORM + ACCEPT_FORM + REJECT_FORM + "</body></html>")
CONSENT_URL = ("https://consent.google.com/m?continue=https://www.google.com/travel/flights?hl%3Den%26curr%3DCAD"
               "&gl=FR&m=0&pc=flt&cm=2&hl=en&src=1")
REJECT_ALL = [("gl", "FR"), ("m", "0"), ("app", "0"), ("pc", "flt"),
              ("continue", "https://www.google.com/travel/flights?hl=en&curr=CAD"), ("x", "6"),
              ("bl", "boq_identityfrontenduiserver_20261124.13_p0"), ("hl", "en"), ("src", "1"), ("cm", "2"),
              ("escs", "AdYYexampletoken"), ("set_eom", "true")]


def test_googles_consent_page_is_told_by_its_host_at_any_length():
    # its forms sit past MAX_CHARS: it was read as no toll (2026-11-27)
    assert tolls.detect(200, CONSENT_URL, CONSENT_PAGE) == tolls.GOOGLE_CONSENT
    for url in ("https://www.google.com/travel/flights", "https://consent.google.com.example.org/m",
                "https://consent.example.org/m"):
        assert tolls.detect(200, url, CONSENT_PAGE) is None
    # without a "reject all" form it is no page this client answers
    assert tolls.detect(200, CONSENT_URL, CONSENT_PAGE.replace(REJECT_FORM, "")) is None


def test_the_consent_form_sent_is_reject_all():
    assert tolls.google_consent_form(CONSENT_URL, CONSENT_PAGE) == ("https://consent.google.com/save", REJECT_ALL)
    # told by set_eom=true wherever it stands: "accept all" first changes nothing
    swapped = CONSENT_PAGE.replace(REJECT_FORM + ACCEPT_FORM, ACCEPT_FORM + REJECT_FORM, 1)
    assert tolls.google_consent_form(CONSENT_URL, swapped)[1] == REJECT_ALL


def test_paying_googles_consent_presses_reject_all_and_follows_the_redirect_back():
    back = "https://www.google.com/travel/flights?hl=en&curr=CAD"
    http = FakeHttp([Resp(303, "", headers={"location": back})])
    assert run(tolls.pay(http, "flights@safari", CONSENT_URL, CONSENT_PAGE, "en", tolls.GOOGLE_CONSENT)) == back
    ((session, method, url, kw),) = http.sent
    assert (session, method, url) == ("flights@safari", "POST", "https://consent.google.com/save")
    assert parse_qsl(kw["data"]) == REJECT_ALL
    assert kw["extra_headers"] == {"Content-Type": "application/x-www-form-urlencoded", "Origin": "https://consent.google.com"}
    assert (kw["referer"], kw["allow_redirects"], kw["pay_tolls"]) == (CONSENT_URL, False, False)


def test_a_consent_page_that_cannot_be_answered_is_a_named_block():
    with pytest.raises(net.Blocked, match="consent page at https://consent.google.com without its 'reject all' form"):
        run(tolls.pay(FakeHttp(), "flights", CONSENT_URL, CONSENT_PAGE.replace(REJECT_FORM, ""), "en",
                      tolls.GOOGLE_CONSENT))
    http = FakeHttp()
    elsewhere = CONSENT_PAGE.replace("https://consent.google.com/save", "https://consent.example.org/save")
    with pytest.raises(net.Blocked, match="posts to https://consent.example.org, another site; not sent"):
        run(tolls.pay(http, "flights", CONSENT_URL, elsewhere, "en", tolls.GOOGLE_CONSENT))
    assert not http.sent
    http = FakeHttp([Resp(400, "https://consent.google.com/save", "bad request")])
    with pytest.raises(net.Blocked, match="consent page at https://consent.google.com was answered with http 400"):
        run(tolls.pay(http, "flights", CONSENT_URL, CONSENT_PAGE, "en", tolls.GOOGLE_CONSENT))


# the other form of the page (consent.google.com/c/o, 877 kb, 2026-11-28),
# cut down: a javascript app without a form, whose <noscript> refresh sends a
# browser without javascript to /ml
ML_URL = ("https://consent.google.com/ml?continue=https://www.google.com/travel/flights?hl%3Den%26curr%3DCAD"
          "&gl=FR&m=0&pc=flt&cm=2&hl=en&src=1")
CONSENT_JS_URL = "https://consent.google.com/c/o?continue=https://www.google.com/travel/flights?hl%3Den%26curr%3DCAD&hl=en"
CONSENT_JS = ('<!doctype html><html lang="en" dir="ltr"><head><base href="https://consent.google.com/">'
              '<noscript><meta http-equiv="refresh" content="0;URL=\'' + ML_URL.replace("&", "&amp;") + '\'"></noscript>'
              '<title>Before you continue to Google</title><script nonce="n">var w = "' + "x" * 100000
              + '";</script></head><body><div><button>Reject all</button><button>Accept all</button></div></body></html>')


def test_the_javascript_consent_page_is_answered_on_its_no_script_page():
    assert tolls.google_consent_form(CONSENT_JS_URL, CONSENT_JS) is None
    assert tolls.google_consent_fallback(CONSENT_JS_URL, CONSENT_JS) == ML_URL
    assert tolls.detect(200, CONSENT_JS_URL, CONSENT_JS) == tolls.GOOGLE_CONSENT
    back = "https://www.google.com/travel/flights?hl=en&curr=CAD"
    http = FakeHttp([Resp(200, ML_URL, CONSENT_PAGE), Resp(303, "", headers={"location": back})])
    assert run(tolls.pay(http, "flights", CONSENT_JS_URL, CONSENT_JS, "en", tolls.GOOGLE_CONSENT)) == back
    (_, m1, u1, k1), (_, m2, u2, k2) = http.sent
    assert (m1, u1, k1["referer"]) == ("GET", ML_URL, CONSENT_JS_URL)
    assert (m2, u2, k2["referer"], parse_qsl(k2["data"])) == ("POST", "https://consent.google.com/save", ML_URL, REJECT_ALL)
    # that page failing is named with its own status, so it never reads as a consent page google changed
    http = FakeHttp([Resp(503, ML_URL, "")])
    with pytest.raises(net.Blocked, match="its page for browsers without javascript answered http 503"):
        run(tolls.pay(http, "flights", CONSENT_JS_URL, CONSENT_JS, "en", tolls.GOOGLE_CONSENT))


def test_a_no_script_refresh_off_the_consent_host_is_not_followed():
    away = CONSENT_JS.replace("https://consent.google.com/ml", "https://www.example.org/ml")
    assert tolls.google_consent_fallback(CONSENT_JS_URL, away) is None
    assert tolls.detect(200, CONSENT_JS_URL, away) is None


def test_a_refresh_in_a_comment_inside_the_no_script_is_not_followed():
    # a browser never sees it; a copy of refresh_target's loop followed it (review 2026-11-28)
    commented = CONSENT_JS.replace("<noscript>", '<noscript><!-- <meta http-equiv="refresh" content="0;url=/old"> -->', 1)
    assert tolls.google_consent_fallback(CONSENT_JS_URL, commented) == ML_URL


# -- google's consent page in front of a request through net.Http -------------------------

# the real page is 650 to 880 kb (2026-11-27/28), far past TOLL_MAX_BYTES
BIG_CONSENT = CONSENT_PAGE.replace("x" * 100000, "x" * 700000)


def test_googles_consent_page_is_read_for_its_toll_up_to_a_megabyte():
    # read up to TOLL_MAX_BYTES, it was never seen, and a request through net.Http got the page itself
    assert net.toll_html(Resp(200, CONSENT_URL, BIG_CONSENT)) == BIG_CONSENT
    assert net.toll_html(Resp(200, "https://www.google.com/travel/flights", BIG_CONSENT)) == ""
    assert net.toll_html(Resp(200, CONSENT_URL, BIG_CONSENT + "x" * 400000)) == ""


def test_a_paid_consent_is_asked_again_without_the_callers_own_socs():
    # curl sends a caller's SOCS as a host-only cookie ahead of the one google's
    # answer set, google reads the first, and the consent page came back
    # (/travel/flights, 2026-11-27)
    http = net.Http(config(), None, ".")
    back = "https://www.google.com/search?q=x"

    def save(method, url, kw):
        http.session("google").cookies.set("SOCS", "CAISNQgDEitib3E", domain=".google.com")
        return Resp(303, url, "", headers={"location": back})

    sent = scripted(http, [Resp(200, CONSENT_URL, BIG_CONSENT), save,
                           Resp(200, back, "<html>" + "<div>result</div>" * 3000 + "</html>")])
    stand_ins = {"SOCS": "CAESHAgBEhIaAB", "CONSENT": "PENDING+987"}
    resp = run(http.request("google", "GET", "https://www.google.com/search", lang="en", params={"q": "x"},
                            cookies=stand_ins, check=False, warm=False))
    assert "result" in resp.text and resp.weltsuche_notes == ["paid on the way: google consent page"]
    (_, m1, _, k1), (_, m2, u2, _), (_, m3, u3, k3) = sent
    assert (m1, k1["cookies"]) == ("GET", stand_ins)
    assert (m2, u2) == ("POST", "https://consent.google.com/save")
    assert (m3, u3, k3["cookies"]) == ("GET", back, {"CONSENT": "PENDING+987"})
