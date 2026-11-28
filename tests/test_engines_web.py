"""offline tests of the web, news, video, image and book engines. the direct
google engine's html has the shape of google's basic page as an opera mini
user agent got it on 2026-11-24 (class names, the /url?q=<token> links, the
xpd cards), with made-up tokens; the news, video, image and book parsers read
small answers captured live (tests/pages/<engine>/, trimmed to the fields the
parser reads, tracking ids zeroed). no network.
run: uv run --frozen pytest -q tests/test_engines_web.py"""

import asyncio
import json
import re
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import unquote

import pytest
from curl_cffi.requests.exceptions import DNSError

from tests.helpers import GN_ID, GN_LINK, PAGES, Http, JsonResp, resp, run
from weltsuche import engines as engines_mod
from weltsuche import net
from weltsuche.engines import (
    baidu,
    bilibili,
    bing,
    bing_images,
    bing_news,
    brave,
    common,
    duckduckgo,
    google,
    google_news,
    naver,
    naver_blog,
    openlibrary,
    startpage,
    wikipedia,
    yahoo,
    yandex,
    youtube,
)
from weltsuche.engines.common import ParseError, QueryError


def page(path):
    return (PAGES / path).read_text(encoding="utf-8")


class BodyHttp:
    """records each request and answers it with `body`, http 200."""

    def __init__(self, body):
        self.body = body
        self.calls = []

    async def request(self, name, method, url, **kw):
        self.calls.append((method, url, kw))
        text = self.body if isinstance(self.body, str) else json.dumps(self.body)
        return SimpleNamespace(status_code=200, url=url, text=text, headers={"content-type": "application/json"},
                               json=lambda: json.loads(text))

    async def get(self, name, url, **kw):
        return await self.request(name, "GET", url, **kw)

    async def post(self, name, url, **kw):
        return await self.request(name, "POST", url, **kw)

    async def warm_up(self, name, url, lang, impersonate=None):
        self.calls.append(("WARM", url, {}))
        return True


# -- news -------------------------------------------------------------------------------------

def test_google_news_parse():
    hits = google_news.parse(page("google_news/search.xml"))
    assert [h["title"] for h in hits] == [
        "Volcano Watch — Four Years Later: Remembering Mauna Loa’s 2022 Eruption",
        "Hawaii's Kīlauea volcano erupts for 57th time, sending spectacular fountains of lava into the sky",
        "Kilauea volcano LIVE: Eruption in Hawaii",
    ]
    assert hits[0]["url"].startswith("https://news.google.com/rss/articles/CBMisAFBVV95cUxPN3Vp")
    assert hits[0]["snippet"] == "USGS (.gov) (https://www.usgs.gov) · 2026-11-24 02:37 UTC"
    assert hits[2]["snippet"] == "Daily Gate City (https://www.mississippivalleypublishing.com) · 2026-11-23 12:25 UTC"


def test_google_news_empty_and_drift():
    assert google_news.parse(page("google_news/empty.xml")) == []
    with pytest.raises(ParseError):
        google_news.parse("<html><body>sorry</body></html>")


def test_google_news_edition():
    assert google_news.edition("en", "us") == {"hl": "en-US", "gl": "US", "ceid": "US:en"}
    assert google_news.edition("zh", "tw") == {"hl": "zh-TW", "gl": "TW", "ceid": "TW:zh-Hant"}
    assert google_news.edition("de", "ch") == {"hl": "de", "gl": "CH", "ceid": "CH:de"}
    assert google_news.edition("sw", "") == {"hl": "sw"}


def test_google_news_request():
    http = BodyHttp(page("google_news/empty.xml"))
    asyncio.run(google_news.search(http, "volcano", "en", "us", 5, {"time": "month"}))
    _, url, kw = http.calls[0]
    assert url == "https://news.google.com/rss/search"
    assert kw["params"]["q"] == "volcano when:31d"
    # firefox first, not pinned: a wall under it goes on to the other profiles
    assert kw["prefer"] == "firefox" and "impersonate" not in kw


def test_bing_news_parse():
    hits = bing_news.parse(page("bing_news/search.xml"))
    assert [h["url"] for h in hits] == [
        "https://www.msn.com/en-us/news/other/the-remains-of-a-long-dead-volcano-on-mars-space-photo-of-the-day-for-nov-23-2026/ar-AA2i3L13",
        "https://www.msn.com/en-us/science/environmental-science/high-temperature-geothermal-project-under-oregon-volcano-aims-to-deliver-constant-power-across-the-united-states/vi-AA2ibPpV",
    ]
    assert hits[0]["snippet"] == "Just imagine the ancient, Martian lava flowing. · Space on MSN · 2026-11-23 07:00 UTC"
    # the second item's description repeats its title
    assert hits[1]["snippet"] == "Bright Side on MSN · 2026-11-25 05:00 UTC"


def test_bing_news_request():
    http = BodyHttp(page("bing_news/search.xml"))
    asyncio.run(bing_news.search(http, "volcano", "de", "at", 5, {"time": "week"}))
    params = http.calls[0][2]["params"]
    assert params == {"q": "volcano", "format": "rss", "setlang": "de", "cc": "AT", "qft": 'interval="8"'}


WALL = ("<html><head><title>Just a moment...</title></head><body><h1>Verify you are human</h1>"
        "<p>checking your browser before you go on</p></body></html>")


@pytest.mark.parametrize("mod", [bing_images, bing_news, google_news], ids=lambda m: m.NAME)
def test_a_refusal_page_at_http_200_is_a_block(mod):
    # read by the engine's own parser, it was "no results" (bing_images) or
    # markup drift (the feeds), and nothing rested
    with pytest.raises(net.Blocked, match="just a moment"):
        asyncio.run(mod.search(BodyHttp(WALL), "eiffel tower", "en", "us", 5))


@pytest.mark.parametrize("mod", [bing_news, google_news], ids=lambda m: m.NAME)
def test_a_feed_that_does_not_parse_keeps_its_page_for_the_status(mod):
    with pytest.raises(ParseError) as e:
        asyncio.run(mod.search(BodyHttp("<html><body>a new layout</body></html>"), "volcano", "en", "us", 5))
    assert e.value.page == "<html><body>a new layout</body></html>"


# -- video ------------------------------------------------------------------------------------

def test_youtube_parse():
    hits = youtube.parse(json.loads(page("youtube/search.json")))
    assert hits == [
        {"title": "Lava Fountains Erupt Overnight At Kilauea Volcano (Nov. 23, 2026)",
         "url": "https://www.youtube.com/watch?v=9CWhIoMfMsY",
         "snippet": "Big Island Video News · 1:56 · 22,725 views · 2 days ago · HAWAIʻI ISLAND - Episode 57 began at "
                    "12:15 a.m. HST on Monday, November 23, and ended at 6 a.m. after 5.8 hours of ..."},
        # a live stream: no length, viewers instead of views, no upload age
        {"title": "[V1cam] Kīlauea volcano, Hawaii (west Halemaʻumaʻu crater)",
         "url": "https://www.youtube.com/watch?v=HggWKlZv9yk",
         "snippet": "USGS · 657 watching · Live view of the eruption in Halemaʻumaʻu, from the northwest rim of the "
                    "caldera [V1cam]. This camera is a pan-tilt-zoom model ..."},
    ]


def test_youtube_without_videos_and_drift():
    assert youtube.parse(json.loads(page("youtube/no_edition.json"))) == []
    with pytest.raises(ParseError):
        youtube.parse({"responseContext": {}})


def test_youtube_filters():
    # the values youtube's own filter menu puts in the url's sp=
    assert youtube.search_params() == "EgIQAQ=="
    assert youtube.search_params("day") == "EgQIAhAB"
    assert youtube.search_params("week") == "EgQIAxAB"
    assert youtube.search_params("year") == "EgQIBRAB"


def test_youtube_request():
    http = BodyHttp(json.loads(page("youtube/search.json")))
    asyncio.run(youtube.search(http, "kilauea", "zh", "cn", 5))
    asyncio.run(youtube.search(http, "kilauea", "en", "us", 5))
    clients = [kw["json_body"]["context"]["client"] for _, _, kw in http.calls]
    assert "gl" not in clients[0] and clients[0]["hl"] == "zh"
    assert clients[1]["gl"] == "US"


def test_bilibili_parse():
    hits = bilibili.parse(json.loads(page("bilibili/search.json")))
    assert [h["title"] for h in hits] == [
        "【全12集】故宫 纪录片", "央视大型纪录片《故宫》The Palace Museum--2005年版（第一集：肇建紫禁城）"]
    assert hits[0] == {"title": "【全12集】故宫 纪录片", "url": "https://www.bilibili.com/video/BV1DC4HeTEpo",
                       "snippet": "huanying752 · 220:56 · 77,764 plays · 2024-09-12"}
    # bilibili writes 46 minutes 7 seconds as "46:7"
    assert hits[1]["snippet"].startswith("高胃酸Jim · 46:07 · 500,757 plays · 2022-03-02 · https://tv.cctv.com/")


def test_bilibili_refusals():
    with pytest.raises(net.Blocked):
        bilibili.parse({"code": -412, "message": "request was banned"})
    with pytest.raises(ParseError):
        bilibili.parse({"code": -400, "message": "bad request"})
    # risk control and its rate limit by bilibili's error codes, which read as
    # drift and rested nothing
    with pytest.raises(net.Blocked, match="code -352"):
        bilibili.parse({"code": -352, "message": "风控校验失败"})
    for code in (-799, -509):
        with pytest.raises(net.RateLimited, match=f"code {code}"):
            bilibili.parse({"code": code, "message": "请求过于频繁，请稍后再试"})


def test_bilibili_keeps_a_video_whose_pubdate_cannot_be_dated():
    # a pubdate in milliseconds lies past the year 50000, where windows raises
    # OSError; 10**20 raises OverflowError: either failed the whole search as
    # a weltsuche bug
    videos = [{"type": "video", "bvid": f"BV{i}", "title": "故宫", "pubdate": pubdate}
              for i, pubdate in enumerate((1700000000000, 10**20, 1700000000))]
    assert [h["snippet"] for h in bilibili.parse({"code": 0, "data": {"result": videos}})] == ["", "", "2023-11-14"]


def test_bilibili_http_412_is_a_block_not_drift():
    class Refused(BodyHttp):
        async def request(self, name, method, url, **kw):
            self.calls.append((method, url, kw))
            return SimpleNamespace(status_code=412, url=url, text='{"code":-412,"message":"请求被拦截"}',
                                   headers={"content-type": "application/json"})

    with pytest.raises(net.Blocked, match="http 412"):
        asyncio.run(bilibili.search(Refused({}), "故宫", "zh", "cn", 5))


def test_bilibili_warms_up_first():
    http = BodyHttp(json.loads(page("bilibili/search.json")))
    asyncio.run(bilibili.search(http, "故宫", "zh", "cn", 5, {"time": "week"}))
    assert [c[:2] for c in http.calls] == [("WARM", "https://www.bilibili.com/"),
                                           ("GET", "https://api.bilibili.com/x/web-interface/search/type")]
    params = http.calls[1][2]["params"]
    assert params["pubtime_end_s"] - params["pubtime_begin_s"] == 7 * 86400
    assert http.calls[1][2]["referer"] == "https://search.bilibili.com/"


# -- images -----------------------------------------------------------------------------------

def test_bing_images_parse():
    assert bing_images.parse(page("bing_images/async.html")) == [
        {"title": "Eiffel Tower | History, Height, & Facts | Britannica",
         "url": "https://www.britannica.com/topic/Eiffel-Tower-Paris-France",
         "snippet": "image https://cdn.britannica.com/54/75854-050-E27E66C0/Eiffel-Tower-Paris.jpg · 1056x1600"},
        {"title": "The Eiffel Tower - Paris France - Sunset - Skyline - Architecture ...",
         "url": "https://www.etsy.com/uk/listing/582252286/the-eiffel-tower-paris-france-sunset",
         "snippet": "image https://i.etsystatic.com/8026687/r/il/e16641/1436085510/il_fullxfull.1436085510_8o7t.jpg"
                    " · 1703x2578"},
    ]


def test_bing_images_empty_answers():
    assert bing_images.parse("<div></div>") == []
    with pytest.raises(ParseError):
        bing_images.parse("<html><body>" + "<div class='x'>filler</div>" * 2000 + "</body></html>")
    with pytest.raises(net.Blocked):
        asyncio.run(bing_images.search(BodyHttp(""), "eiffel tower", "en", "us", 5))


@pytest.mark.parametrize("m", ["{&quot;purl&quot;:", "null", "[1]"])
def test_bing_images_leaves_out_a_tile_without_json_metadata(m):
    # one such tile failed the whole page, as drift or as a weltsuche bug
    tile = f'<div class="imgpt"><a class="iusc" m="{m}" href="/images/search?view=detailV2"></a></div>'
    assert [h["url"] for h in bing_images.parse(tile + page("bing_images/async.html"))] == [
        "https://www.britannica.com/topic/Eiffel-Tower-Paris-France",
        "https://www.etsy.com/uk/listing/582252286/the-eiffel-tower-paris-france-sunset"]


# -- books ------------------------------------------------------------------------------------

def test_openlibrary_hits():
    docs = json.loads(page("openlibrary/search.json"))["docs"]
    assert [openlibrary.hit(d) for d in docs] == [
        {"title": "Der Zauberberg", "url": "https://openlibrary.org/works/OL14866824W",
         "snippet": "Thomas Mann · 1924 · 188 editions · full text on archive.org: "
                    "https://archive.org/details/magicmountaintra0000thom · isbn 067973645X"},
        {"title": "Der Zauberberg", "url": "https://openlibrary.org/works/OL38775217W",
         "snippet": "Thomas Mann · 1964 · 2 editions"},
        {"title": "Selbstkommentare: Der Zauberberg", "url": "https://openlibrary.org/works/OL14866866W",
         "snippet": "Thomas Mann · 1993 · borrowable on archive.org: https://archive.org/details/selbstkommentare00mann"
                    " · isbn 3596268958"},
    ]


def test_openlibrary_docs_under_another_key_are_drift_not_no_results():
    with pytest.raises(ParseError, match="another shape than its api documents"):
        asyncio.run(openlibrary.search(BodyHttp({"numFound": 1, "results": [{"key": "/works/OL1W"}]}), "x", "de", None, 5))
    # what open library answered a query without a match (seen 2026-11-28)
    empty = {"numFound": 0, "start": 0, "numFoundExact": True, "num_found": 0, "q": "x", "offset": None, "docs": []}
    assert asyncio.run(openlibrary.search(BodyHttp(empty), "x", "de", None, 5)) == []


# -- google news links and the google engine --------------------------------------------------

GN_ARTICLE = (f'<c-wiz><div jscontroller="aLI87" data-n-a-id="{GN_ID}" data-n-a-ts="1700000000" '
              'data-n-a-sg="AdwtSYtestsignature" data-n-dnlg="false"></div></c-wiz>')


GN_BATCH = (')]}\'\n\n[["wrb.fr","Fbv4je","[\\"garturlres\\",\\"https://www.example.com/news/1/an-article\\",1]",'
            'null,null,null,"generic"],["di",12],["af.httprm",12,"000000000000000000",19]]')


def test_a_google_news_link_decodes_to_the_publishers_address():
    sent = []

    class Http:
        def __init__(self, article=GN_ARTICLE):
            self.article = article

        async def get(self, name, url, **kw):
            sent.append(("GET", url, kw.get("params"), kw.get("prefer")))
            return SimpleNamespace(status_code=200, text=self.article, url=url, headers={}, content=self.article.encode())

        async def post(self, name, url, **kw):
            sent.append(("POST", url, kw.get("data"), kw.get("prefer")))
            return SimpleNamespace(status_code=200, text=GN_BATCH, url=url, headers={}, content=GN_BATCH.encode())

    assert google_news.article_id("https://news.google.com/articles/abc") == "abc"
    assert google_news.article_id("https://example.org/rss/articles/abc") == ""
    url = asyncio.run(google_news.publisher_url(Http(), GN_LINK, "de"))
    assert url == "https://www.example.com/news/1/an-article"
    assert sent[0] == ("GET", f"https://news.google.com/rss/articles/{GN_ID}",
                       {"hl": "de", "gl": "DE", "ceid": "DE:de"}, "firefox")
    method, where, body, _ = sent[1]
    assert (method, where) == ("POST", "https://news.google.com/_/DotsSplashUi/data/batchexecute")
    assert unquote(body) == (
        'f.req=[[["Fbv4je","[\\"garturlreq\\",[[\\"X\\",\\"X\\",[\\"X\\",\\"X\\"],null,null,1,1,\\"US:en\\",null,1,'
        'null,null,null,null,null,0,1],\\"X\\",\\"X\\",1,[1,1,1],1,1,null,0,0,null,0],'
        f'\\"{GN_ID}\\",1700000000,\\"AdwtSYtestsignature\\"]",null,"generic"]]]')
    # a page without the signature (a consent page, changed markup) is said so
    with pytest.raises(google_news.NotDecoded, match="carries no signature"):
        asyncio.run(google_news.publisher_url(Http("<html><body>consent</body></html>"), GN_LINK, "de"))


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


def google_resp(status, text="", url=google.URL, location=None):
    headers = {"location": location} if location else {}
    return SimpleNamespace(status_code=status, text=text, url=url, headers=SimpleNamespace(get=lambda k, d=None: headers.get(k.lower(), d)))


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
        return google_resp(302, location=loc) if loc else google_resp(200, "a redirect notice without location")


def test_search_resolves_tokens_and_sends_filters(monkeypatch):
    async def no_sleep(_):
        return None
    monkeypatch.setattr(google.asyncio, "sleep", no_sleep)
    http = FakeHttp(google_resp(200, PAGE, url=google.URL + "?q=x"),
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
            return google_resp(200, '<html><body>sending you to <a href="https://corrode.dev/blog/async/">it</a></body></html>')

    hits = asyncio.run(google.search(Notice(google_resp(200, PAGE, url=google.URL + "?q=x")), "rust async", "en", "", 10))
    assert hits[0]["url"] == "https://corrode.dev/blog/async/"


def test_search_keeps_redirect_when_resolution_fails(monkeypatch):
    async def no_sleep(_):
        return None
    monkeypatch.setattr(google.asyncio, "sleep", no_sleep)
    hits = asyncio.run(google.search(FakeHttp(google_resp(200, PAGE, url=google.URL + "?q=x")), "rust async", "en", "", 10))
    assert hits[0]["url"].startswith("https://www.google.com/url?")


def test_403_is_a_throttle_not_a_block():
    with pytest.raises(net.RateLimited) as e:
        asyncio.run(google.search(FakeHttp(google_resp(403, "<html>403. That's an error.</html>")), "x y z", "en", "", 10))
    assert e.value.retry_after == google.RATE_REST_S and not isinstance(e.value, net.Unavailable)


def test_sorry_redirect_is_a_block():
    with pytest.raises(net.Blocked):
        asyncio.run(google.search(FakeHttp(google_resp(200, "<html>unusual traffic</html>",
                                                url="https://www.google.com/sorry/index?continue=x")), "x y z", "en", "", 10))


def test_registered_as_dork_engine_in_deep():
    from weltsuche import engines, search, settings
    assert engines.MODULES["google"] is google
    assert "google" in search.DORK_ENGINES
    example = settings._keys(settings.EXAMPLE)
    assert "google" in example["ENGINE_SETS"]["deep"]["*"]
    assert "google" not in example["ENGINES_BY_LANG"]["*"]


FIXTURES = Path(__file__).parent / "fixtures" / "engines"


def _capture(name):
    path = FIXTURES / name
    if not path.exists():
        pytest.skip(f"no capture {name} in tests/fixtures/engines (gitignored; real result pages)")
    return path.read_text(encoding="utf-8")


# -- duckduckgo --------------------------------------------------------------------------

def test_ddg_unwrap_decodes_once():
    assert duckduckgo.unwrap("//duckduckgo.com/l/?uddg=https%3A%2F%2Fe.org%2Fa%250Ab") == "https://e.org/a%0Ab"
    assert duckduckgo.unwrap("//duckduckgo.com/l/?uddg=https%3A%2F%2Fe.org%2FC%252B%252B") == "https://e.org/C%2B%2B"


_DDG_END = '<div class="result--no-result"><span class="no-results">No results.</span></div>'


def _ddg_page(body):
    pad = 9400 - len(body) - len("<html><body></body></html>")
    return f"<html><body><!--{'x' * (pad - 7)}-->{body}</body></html>"


def test_ddg_empty_page_is_no_results_and_a_page_without_the_block_is_drift():
    page = _ddg_page(_DDG_END)
    assert len(page) == 9400 and duckduckgo.parse(page) == []
    with pytest.raises(ParseError):
        duckduckgo.parse(_ddg_page("<p>something else</p>"))
    hit = ('<div class="result"><a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fe.org%2F">E</a>'
           '<a class="result__snippet">snip</a></div>')
    assert duckduckgo.parse(_ddg_page(hit + _DDG_END)) == [{"title": "E", "url": "https://e.org/", "snippet": "snip"}]


# -- yahoo -------------------------------------------------------------------------------

def test_yahoo_refusals():
    with pytest.raises(net.RateLimited, match="yahoo's limit on one address") as e:
        run(yahoo.search(Http(resp(999, "", "https://search.yahoo.com/search", {"retry-after": "120"})),
                         "x", "en", "us", 5))
    assert e.value.retry_after == 120
    consent = resp(200, "<html>consent</html>", "https://guce.yahoo.com/consent?brandType=nonEu")
    with pytest.raises(net.Blocked, match="cookie-consent"):
        run(yahoo.search(Http(consent), "x", "en", "de", 5))
    with pytest.raises(ParseError, match="RU="):
        yahoo.unwrap("https://rd.search.yahoo.com/_ylt=x")


def test_yahoo_list_without_pager_is_no_results():
    empty = '<html><body><ol class="searchCenterMiddle"><li>an answer box</li></ol>' + "x" * 60000 + "</body></html>"
    assert yahoo.parse(empty) == []
    with pytest.raises(ParseError):
        yahoo.parse(empty.replace("</ol>", '</ol><div class="compPagination">2</div>'))


def test_yahoo_safe_search_only_when_asked():
    http = Http(resp(200, "<html></html>", "https://search.yahoo.com/search"))
    run(yahoo.search(http, "x", "en", "us", 5, {"safe": "off"}))
    run(yahoo.search(http, "x", "en", "us", 5))
    assert http.sent[0][1]["params"]["vm"] == "p" and "vm" not in http.sent[1][1]["params"]


# -- naver -------------------------------------------------------------------------------

def test_naver_reads_the_integrated_page():
    hits = naver.parse(_capture("naver-web.html"))
    assert len(hits) == 19
    assert hits[0] == {"title": "모나리자 - 나무위키", "url": "https://namu.wiki/w/%EB%AA%A8%EB%82%98%EB%A6%AC%EC%9E%90",
                       "snippet": hits[0]["snippet"]}
    assert hits[0]["snippet"].startswith("레오나르도 다빈치의 대표작 중 하나로")
    for h in hits:
        assert "네이버 메이트" not in h["title"] and "›" not in h["title"]
        assert not h["title"][:4].isdigit()  # a date such as "2023.12.05." is no title


def test_naver_blog_reads_the_blog_tab():
    hits = naver_blog.parse(_capture("naver-blog.html"))
    assert len(hits) == 30 and all(h["url"].startswith("https://blog.naver.com/") for h in hits)
    assert hits[0]["title"] == "모나리자 화가 이름, 다빈치? 나라와 소개까지 정리"


def test_naver_skips_boxes_outside_the_result_lists_and_styled_meta_lines():
    page = ('<div data-meta-ssuid="influencer"><a data-heatmap-target=".link" href="https://m.naver.com/">'
            '네이버 메이트 바로가기</a></div>'
            '<div data-meta-ssuid="web"><a data-heatmap-target=".link" href="https://e.org/">'
            '<span class="sds-comps-text-type-body3">2023.12.05.</span></a>'
            '<a data-heatmap-target=".link" href="https://e.org/"><span class="sds-comps-text-type-headline1">Title</span></a>'
            '<a data-heatmap-target=".link" href="https://e.org/"><span>the snippet</span></a></div>')
    assert naver.parse(page) == [{"title": "Title", "url": "https://e.org/", "snippet": "the snippet"}]


def test_naver_period_and_dialects():
    assert naver.period({"time": "week"}) == {"nso": "p:1w"} and naver.period(None) == {}
    # the blog tab takes the web tab's time filter
    assert common.check_params("naver_blog", naver_blog.PARAMS, {"time": "week"}) == ({"time": "week"}, [])


# -- brave and google: the visible-text check of a hitless page --------------------------

_NESTED = "<template><template><p>no results found</p></template></template><noscript><noscript>x</noscript></noscript>"


def test_brave_hitless_page_reads_only_visible_text():
    hit = ('<div class="snippet" data-type="web"><a href="https://e.org/"><div class="title">E</div></a>'
           '<div class="generic-snippet"><div class="content">c</div></div></div>')
    assert brave.parse(f"<html><body>{_NESTED}{hit}</body></html>") == [{"title": "E", "url": "https://e.org/", "snippet": "c"}]
    with pytest.raises(ParseError):
        brave.parse(f"<html><body>{_NESTED}{'<p>y</p>' * 5000}</body></html>")
    assert brave.parse(f"<html><body>{_NESTED}<p>No results found</p></body></html>") == []


def test_google_hitless_page_reads_only_visible_text():
    with pytest.raises(ParseError):
        google.parse("<html><body><noscript><p>did not match any documents</p><noscript>x</noscript></noscript>"
                     f"{'<p>y</p>' * 5000}</body></html>")
    assert google.parse(f"<html><body>{_NESTED}<p>Your search did not match any documents.</p></body></html>") == []


def test_brave_safe_search_cookie():
    http = Http(resp(200, "<html><body><p>No results found</p></body></html>", brave.URL))
    run(brave.search(http, "x", "en", "us", 5, {"safe": "off"}))
    run(brave.search(http, "x", "en", "us", 5))
    assert [kw["cookies"]["safesearch"] for _, kw in http.sent] == ["off", "moderate"]


# -- date filters ------------------------------------------------------------------------

def test_baidu_time_range(monkeypatch):
    monkeypatch.setattr(baidu.time, "time", lambda: 1_790_000_000.5)
    http = Http(resp(200, "<html>很抱歉，没有找到</html>", baidu.URL))
    run(baidu.search(http, "蒙娜丽莎", "zh", "cn", 5, {"time": "day"}))
    assert http.sent[0][1]["params"]["gpc"] == "stf=1789913600,1790000000|stftype=1"
    assert "gpc=stf%3D1789913600%2C1790000000%7Cstftype%3D1" in baidu.browser_url("x", "zh", "cn", {"time": "day"})


def test_yandex_date_operator(monkeypatch):
    monkeypatch.setattr(yandex, "since_date", lambda value: date(2026, 11, 17))
    assert yandex.dated("mona lisa", {"time": "week"}) == "mona lisa date:>20261116"
    assert yandex.dated("mona lisa", None) == "mona lisa"


def test_bing_and_startpage_safe_values_without_a_level_send_nothing():
    assert "adlt=off" in bing.browser_url("x", "en", "us", {"safe": "off"})
    assert "adlt" not in bing.browser_url("x", "en", "us")
    assert common.safe_value(yandex.SAFE, {"safe": "strict"}) == "2"
    assert common.safe_value(yandex.SAFE, {"safe": "nonsense"}) is None


def test_the_default_level_moderate_sends_what_was_sent_before():
    moderate = {"safe": "moderate"}
    for mod in (bing, yahoo, startpage):
        assert mod.browser_url("x", "en", "us", moderate) == mod.browser_url("x", "en", "us")
    assert common.safe_value(yandex.SAFE, moderate) is None
    http = Http(resp(200, "<html></html>", "https://search.yahoo.com/search"))
    run(yahoo.search(http, "x", "en", "us", 5, moderate))
    assert http.sent[0][1]["params"] == {"p": "x", "ei": "UTF-8", "nojs": "1"}


# -- wikipedia ---------------------------------------------------------------------------

def test_wikipedia_blames_the_edition_only_while_wikipedia_resolves(monkeypatch):
    class Down:
        async def get(self, *a, **kw):
            raise DNSError("could not resolve host")

    async def resolves(host):
        return True

    async def unresolved(host):
        return False

    monkeypatch.setattr(wikipedia, "_resolves", resolves)
    with pytest.raises(QueryError, match="there is no fil.wikipedia.org"):
        run(wikipedia.search(Down(), "x", "fil", None, 5))
    monkeypatch.setattr(wikipedia, "_resolves", unresolved)
    with pytest.raises(DNSError):
        run(wikipedia.search(Down(), "x", "en", None, 5))


# -- engines' time filter ----------------------------------------------------------------

def test_the_time_engines_take_each_period_and_no_other():
    for name in ("startpage", "duckduckgo", "brave", "bing", "yahoo"):
        mod = engines_mod.MODULES[name]
        for period in ("day", "week", "month", "year"):
            assert common.check_params(name, mod.PARAMS, {"time": period}) == ({"time": period}, []), name
        with pytest.raises(QueryError, match="does not fit"):
            common.check_params(name, mod.PARAMS, {"time": "decade"})


def test_bing_year_filter():
    assert re.fullmatch(r'ex1:"ez5_\d+_\d+"', bing._time_filter("year"))
    assert bing._time_filter("day") == 'ex1:"ez1"'


# -- yahoo's regional redirects ----------------------------------------------------------

def test_yahoo_unwraps_its_regional_redirects():
    wrapped = ("https://rd.search.yahoo.com/_ylt=AwrO;_ylu=Y29sbwM-/RV=2/RE=1/RO=10/"
               "RU=https%3a%2f%2fwww.bundestag.de%2fdokumente/RK=2/RS=abc-")
    assert yahoo.unwrap(wrapped) == "https://www.bundestag.de/dokumente"
    assert yahoo.unwrap("https://www.bundestag.de/") == "https://www.bundestag.de/"


# -- api answers of the wrong shape ------------------------------------------------------

@pytest.mark.parametrize("error, kind, words", [
    ({"code": "maxlag", "info": "Waiting for a database server"}, net.Unavailable,
     "wikipedia api error maxlag: Waiting for a database server"),
    ({"code": "internal_api_error_DBQueryError", "info": "x"}, net.Unavailable, "wikipedia api error internal_api_error_DBQueryError: x"),
    ({"code": "ratelimited", "info": "slow down"}, net.RateLimited, "wikipedia api error ratelimited: slow down"),
    ({"code": "srsearch-text-disabled", "info": "no"}, common.QueryError, "wikipedia api error srsearch-text-disabled: no"),
    ("bare text", common.QueryError, "wikipedia api error without a code: bare text"),
])
def test_wikipedia_api_errors_are_named_by_what_they_are(monkeypatch, error, kind, words):
    class Http:
        async def get(self, *args, **kwargs):
            return JsonResp({"error": error})

    with pytest.raises(kind) as e:
        run(wikipedia.search(Http(), "q", "en", "us", 5))
    assert type(e.value) is kind and str(e.value) == words
