"""offline tests of the direct google engine (engines/google.py): no network.
the html below has the shape of google's basic page as an opera mini user
agent got it on 2026-11-24 (class names, the /url?q=<token> links, the xpd
cards), with made-up tokens. run: uv run --frozen pytest -q tests/test_google.py"""

import asyncio
from types import SimpleNamespace

import pytest

from weltsuche import net
from weltsuche.engines import google
from weltsuche.engines.common import ParseError


def card(token, title, host, snippet):
    return (f'<div><div data-hveid="CAgQAA"><div class="Gx5Zad xpd pkphOe EtOod"><div class="sHTlR lQigmf">'
            f'<a href="/url?opi=89978449&amp;q={token}&amp;sa=U&amp;uoh=3&amp;ved=2ahTEST&amp;usg=AOvTEST" data-ved="2ahTEST">'
            f'<div class="rdSCGb"><div class="pQyidf"><h3 class="zBAuLc l97dzf"><div class="ilUpNd UFvD1 aSRlid">{title}</div></h3></div>'
            f'<div class="AKfAgb"><div class="ilUpNd BamJPe aSRlid XR4uSe">{host}</div></div></div></a></div>'
            f'<div class="lQigmf"><div><div class="ilUpNd H66NU aSRlid"><span class="UK5aid MDvRSc">Jul 30, 2026</span>'
            f'<span class="UK5aid MDvRSc"> · </span>{snippet}</div></div></div></div></div></div>')


PAGE = ("<html><head><title>q - Google Search</title></head><body>"
        '<div class="JKlLNc lQigmf"><a href="/url?opi=89978449&amp;q=https://support.google.com/websearch%3Fp%3Dai_overviews&amp;sa=U">'
        "<span>Learn more</span></a></div>"
        + card("CAESXAHEtoken1", "The State of Async Rust: Runtimes", "corrode.dev", "The only difference is the await keyword.")
        + card("https://tokio.rs/tokio/tutorial", "Async in depth | Tokio", "tokio.rs", "Tokio is a runtime for writing reliable apps.")
        + card("CAESlgEBtoken3", "Why are async runtimes so big? : r/rust", "www.reddit.com", "An async runtime doesn't have to be big.")
        + "</body></html>")


def test_parse_cards():
    hits = google.parse(PAGE)
    assert [h["title"] for h in hits] == ["The State of Async Rust: Runtimes", "Async in depth | Tokio",
                                          "Why are async runtimes so big? : r/rust"]
    # an opaque token stays an absolute google redirect (resolved later); a
    # plain target is unwrapped at once; the ai-overview "learn more" link
    # (no h3) is not a hit
    assert hits[0]["url"].startswith("https://www.google.com/url?opi=89978449&q=CAESXAHEtoken1")
    assert hits[1]["url"] == "https://tokio.rs/tokio/tutorial"
    assert hits[0]["host"] == "corrode.dev"
    assert "The only difference is the await keyword." in hits[0]["snippet"]
    assert "Jul 30, 2026" in hits[0]["snippet"] and "corrode.dev" not in hits[0]["snippet"]


def test_parse_no_results_and_refusals():
    assert google.parse("<html><body><p>Your search - zzqx - did not match any documents.</p>" + "x" * 40000 + "</body></html>") == []
    with pytest.raises(ParseError, match="update your browser"):
        google.parse('<html><body><div class="RBdMVb">Update your browser</div><span>Your browser isn\'t supported anymore.</span></body></html>')
    with pytest.raises(ParseError, match="no /url"):
        google.parse("<html><body>" + "<div>nothing</div>" * 5000 + "</body></html>")


class Resp(SimpleNamespace):
    pass


def resp(status, text="", url=google.URL, location=None):
    headers = {"location": location} if location else {}
    return Resp(status_code=status, text=text, url=url, headers=SimpleNamespace(get=lambda k, d=None: headers.get(k.lower(), d)))


class FakeHttp:
    def __init__(self, search_resp, redirects=None):
        self.search_resp = search_resp
        self.redirects = redirects or {}
        self.gets, self.resolved = [], []

    async def get(self, name, url, **kw):
        self.gets.append((url, kw))
        return self.search_resp

    async def request(self, name, method, url, **kw):
        self.resolved.append(url)
        assert kw["allow_redirects"] is False and kw["spaced"] is False
        loc = self.redirects.get(url.split("q=")[1].split("&")[0])
        return resp(302, location=loc) if loc else resp(200, "a redirect notice without location")


def test_search_resolves_tokens_and_sends_filters(monkeypatch):
    async def no_sleep(_):
        return None
    monkeypatch.setattr(google.asyncio, "sleep", no_sleep)
    http = FakeHttp(resp(200, PAGE, url=google.URL + "?q=x"),
                    {"CAESXAHEtoken1": "https://corrode.dev/blog/async/",
                     # google's own redirect notice: the target is its q
                     "CAESlgEBtoken3": "https://www.google.com/url?q=https://www.reddit.com/r/rust/comments/abc/&sa=U"})
    hits = asyncio.run(google.search(http, "rust async runtimes", "en", "us", 10, {"time": "week"}))
    assert [h["url"] for h in hits] == ["https://corrode.dev/blog/async/", "https://tokio.rs/tokio/tutorial",
                                        "https://www.reddit.com/r/rust/comments/abc/"]
    assert all("host" not in h for h in hits)
    url, kw = http.gets[0]
    assert kw["params"]["tbs"] == "qdr:w" and kw["params"]["gl"] == "us" and kw["params"]["hl"] == "en"
    assert kw["params"]["q"] == "rust async runtimes"  # dorks travel inside q untouched
    assert "Opera Mini" in kw["extra_headers"]["User-Agent"] and kw["cookies"]["CONSENT"].startswith("PENDING")
    assert kw["rotate"] is False and kw["check"] is False
    assert len(http.resolved) == 2  # the plain target needed no request


def test_notice_target():
    notice = ('<html><head><title>Redirect Notice</title></head><body><a href="https://www.google.com/">Google</a>'
              '<div>The previous page is sending you to <a href="https://smol.rs/docs/">https://smol.rs/docs/</a>.</div>'
              '<a href="https://support.google.com/x">help</a></body></html>')
    assert google.notice_target(notice) == "https://smol.rs/docs/"
    refresh = '<html><head><meta http-equiv="Refresh" content="0;URL=\'https://docs.rs/smol\'"></head></html>'
    assert google.notice_target(refresh) == "https://docs.rs/smol"
    assert google.notice_target('<a href="/url?q=https://tokio.rs/&sa=U">x</a>') == "https://tokio.rs/"
    assert google.notice_target("<html><body><a href='https://accounts.google.com/x'>sign in</a></body></html>") is None


def test_search_reads_target_off_a_200_page(monkeypatch):
    async def no_sleep(_):
        return None
    monkeypatch.setattr(google.asyncio, "sleep", no_sleep)

    class Notice(FakeHttp):
        async def request(self, name, method, url, **kw):
            self.resolved.append(url)
            return resp(200, '<html><body>sending you to <a href="https://corrode.dev/blog/async/">it</a></body></html>')

    hits = asyncio.run(google.search(Notice(resp(200, PAGE, url=google.URL + "?q=x")), "rust async", "en", "", 10))
    assert hits[0]["url"] == "https://corrode.dev/blog/async/"


def test_search_keeps_redirect_when_resolution_fails(monkeypatch):
    async def no_sleep(_):
        return None
    monkeypatch.setattr(google.asyncio, "sleep", no_sleep)
    hits = asyncio.run(google.search(FakeHttp(resp(200, PAGE, url=google.URL + "?q=x")), "rust async", "en", "", 10))
    assert hits[0]["url"].startswith("https://www.google.com/url?")


def test_403_is_a_throttle_not_a_block():
    with pytest.raises(net.RateLimited) as e:
        asyncio.run(google.search(FakeHttp(resp(403, "<html>403. That's an error.</html>")), "x y z", "en", "", 10))
    assert e.value.retry_after == google.RATE_REST_S and not isinstance(e.value, net.Unavailable)


def test_sorry_redirect_is_a_block():
    with pytest.raises(net.Blocked):
        asyncio.run(google.search(FakeHttp(resp(200, "<html>unusual traffic</html>",
                                                url="https://www.google.com/sorry/index?continue=x")), "x y z", "en", "", 10))


def test_registered_as_dork_engine_in_deep():
    from weltsuche import engines, search, settings
    assert engines.MODULES["google"] is google
    assert "google" in search.DORK_ENGINES
    example = settings._keys(settings.EXAMPLE)
    assert "google" in example["ENGINE_SETS"]["deep"]["*"]
    assert "google" not in example["ENGINES_BY_LANG"]["*"]
