"""offline tests of the web, news, video, image and book engines. the direct
google engine's html has the shape of google's basic page as an opera mini
user agent got it on 2026-11-24 (class names, the /url?q=<token> links, the
xpd cards), with made-up tokens; the other parsers read small answers captured
live (tests/pages/<engine>/, trimmed to the fields the parser reads, tracking
ids zeroed, and nothing left of where the visitor was), or markup written in
the test where the live answer was a wall, as its comment says. no network.
run: uv run --frozen pytest -q tests/test_engines_web.py"""

import asyncio
import base64
import json
import re
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qsl, unquote, urlencode, urlsplit

import pytest
from curl_cffi.requests.exceptions import DNSError

from tests.helpers import GN_ID, GN_LINK, PAGES, Http, JsonResp, QueueHttp, config, resp, run
from weltsuche import anubis, dorks, net
from weltsuche import engines as engines_mod
from weltsuche.engines import (
    apibay,
    baidu,
    bilibili,
    bing,
    bing_images,
    bing_news,
    bitchute,
    bitsearch,
    bluesky,
    brave,
    brighteon,
    common,
    dailymotion,
    daum,
    duckduckgo,
    ecosia,
    google_news,
    knaben,
    lemmy,
    marginalia,
    mastodon,
    naver,
    naver_blog,
    niconico,
    odysee,
    rumble,
    openlibrary,
    sepiasearch,
    seznam,
    so360,
    startpage,
    tiktok,
    torrentscsv,
    vimeo,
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


def test_bing_news_reads_a_german_feed():
    # bing news rss for "Blasenkrebs Studie", setlang=de and cc=DE
    # (2026-11-28): the answer's bytes, four of its eleven items kept, the
    # tid= and click ids zeroed. utf-8 by its content type: a letter of
    # latin-1 comes as a character reference (&#246;), a dash as its utf-8
    # bytes, and its copyright sign as the text "\xc2\xa9"
    raw = (PAGES / "bing_news" / "search-de.xml").read_bytes()
    assert b"Ausl&#246;ser" in raw and "Blasenkrebs – wie".encode() in raw
    hits = bing_news.parse(raw.decode("utf-8"))
    assert [h["title"] for h in hits] == [
        "Blasenkrebs durch Virus? Studie deckt bislang unbekannen Auslöser auf",
        "CG Oncology: Phase-3-Studie bei intermediärem Risiko und hochgradigem Ta-Blasenkrebs erreicht primären Endpunkt",
        "Muskelinvasiver Blasenkrebs: Keine gute Übereinstimmung zwischen klinischer und pathologischer Vollremission",
        "Krankenhaus Hamburg: Blasenkrebs – wie Wohnort und Heilungschance zusammenhängen",
    ]
    assert hits[0]["url"] == ("https://www.morgenpost.de/ratgeber-wissen/article410655192/"
                              "ursachen-blasenkrebs-forschung-studie-virus-ausloeser-praevention.html")
    assert hits[0]["snippet"] == ("Blasenkrebs betrifft in Deutschland mehr Menschen, als viele annehmen Forscher "
                                  "entdecken: Ein Virus könnte als möglicher ... · Morgenpost · 2025-12-17 06:35 UTC")
    # a description that opens with the title says nothing more
    assert hits[2]["snippet"] == "biermann-medizin.de · 2026-11-23 08:07 UTC"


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


def test_tiktok_parse():
    hits, more = tiktok.parse(json.loads(page("tiktok/video_list.json")))
    assert more and hits[0] == {
        "title": "ich setzte meinen eigenen Sauerteigstarter an…",
        "url": "https://www.tiktok.com/@zimbel.nastya/video/7549955023095221507",
        "snippet": "Nastya 🤍✨ (@zimbel.nastya) · 2025-09-14 · 1:37 · 323,300 plays · 15,800 likes · 118 comments · "
                   "ich setzte meinen eigenen Sauerteigstarter an… #sauerteig #sourdough #sauerteigstarter "
                   "#sourdoughstarter #discard"}
    assert hits[1]["title"] == "Chili Cheese Sauerteigbrot Anschnitt 🌶️"
    assert " · 2026-03-12 · 1:14 · 1,500,000 plays · " in hits[1]["snippet"]
    # a caption past 100 characters is cut at a word
    assert hits[2]["title"] == "Mitten in der Nacht ein Sauerteigbrot backen? 🍞✨ Du bist Bausparer:in. Du weißt es nur noch nicht. …"


def test_tiktok_refusals():
    # tiktok has no discover page for the keyword
    with pytest.raises(QueryError, match="no keyword page for '东京-拉面'"):
        tiktok.parse({"status_code": 4, "status_msg": "服务器当前不可用，请稍后重试。"}, "东京 拉面")
    with pytest.raises(ParseError, match="status 5"):
        tiktok.parse({"status_code": 5, "status_msg": "Invalid parameters"})


def test_tiktok_pages_on_and_drops_repeats():
    http = BodyHttp(json.loads(page("tiktok/video_list.json")))
    hits = asyncio.run(tiktok.search(http, "leaky  faucet", "en", "us", 50))
    # the second page held only videos of the first: no third request
    assert len(hits) == 3 and len(http.calls) == 2
    first, second = (kw["params"] for _, _, kw in http.calls)
    assert first["keyword"] == "leaky-faucet" and first["region"] == "US" and first["app_name"] == "tiktok_web"
    assert (first["offset"], second["offset"]) == (0, 30)


# -- video platforms --------------------------------------------------------------------------


def test_niconico_parse():
    hits = niconico.parse(json.loads(page("video/niconico.json")))
    assert hits[0]["url"] == "https://www.nicovideo.jp/watch/sm25394560"
    assert hits[0]["title"].startswith("Civilization: Beyond Earth")
    assert hits[0]["snippet"].startswith("2015-01-21 · 31:00 · 504,035 views · 8,722 comments · 3,444 mylists · "
                                         "161 likes · ")
    with pytest.raises(ParseError, match="status 400"):
        niconico.parse({"meta": {"status": 400, "errorMessage": "query parse error"}})


def test_dailymotion_parse():
    hits = dailymotion.parse(json.loads(page("video/dailymotion.json")))
    assert hits[0] == {"title": "Linux", "url": "https://www.dailymotion.com/video/x3u0si",
                       "snippet": "akeo94 · 2007-12-22 · 4:31 · 1,781 views"}


def test_sepiasearch_parse():
    hits = sepiasearch.parse(json.loads(page("video/sepiasearch.json")))
    assert hits[0]["url"] == "https://spectra.video/videos/watch/da5463ca-fbc7-4311-948a-356594d5c70a"
    assert hits[0]["snippet"].startswith("Trafotin (spectra.video) · 2025-05-11 · 10:39 · 1,086 views · 6 likes · "
                                         "People online complain")
    # a length past an hour
    assert " · 3:27:15 · " in hits[2]["snippet"]


def test_odysee_parse():
    hits = odysee.parse(json.loads(page("video/odysee.json")))
    assert hits[0]["url"] == ("https://odysee.com/@AlphaNerd/managing-processes-on-linux:"
                              "3eaba2ceee58d11cd44b719e7e74c53e8a5f0c28")
    assert hits[0]["snippet"].startswith("@AlphaNerd · 2026-11-21 · 14:44 · 550 views · In this video")
    # a claim without a channel opens by its name and claim id
    bare = odysee.parse([{"title": "A talk", "name": "a-talk", "claimId": "ab12"}])
    assert bare[0]["url"] == "https://odysee.com/a-talk:ab12"


def test_bitchute_parse():
    hits = bitchute.parse(json.loads(page("video/bitchute.json")))
    assert hits[0]["url"] == "https://www.bitchute.com/video/GnxOBPdP3Ht9/"
    # the description is html: its text, without the <p>
    assert hits[0]["snippet"].startswith('GNUBSD404 · 2026-12-04 · 7:48 · 22 views · This is another example of a '
                                         '"Quality" game on Linux')


def test_brighteon_keeps_only_videos_that_show_every_word():
    data = json.loads(page("video/brighteon.json"))
    hits = brighteon.parse(data, "linux")
    assert len(hits) == 4 and hits[0]["title"] == "Linux Pinephone"
    assert hits[0]["url"] == "https://www.brighteon.com/3d440c9c-deec-485e-9d80-bdca1da3bd9b"
    assert hits[0]["snippet"].startswith("Cahlen · 2022-10-20 · 21:10 · 313 views · The Pinephone is")
    assert [h["title"] for h in brighteon.parse(data, "linux pinephone")] == ["Linux Pinephone"]
    # brighteon matches any one word: "raspberry pi" answered raspberry recipes
    padded = {"videos": [{"id": "a", "title": "Raspberry Cookies"}, {"id": "b", "title": "Raspberry Pi 5 review"}]}
    # a short filler word need not show; one entry that is no object loses only itself
    door = {"videos": ["odd", {"id": "c", "title": "How to fix car door"}]}
    assert [h["title"] for h in brighteon.parse(door, "Fix a car door")] == ["How to fix car door"]
    assert [h["title"] for h in brighteon.parse(padded, "raspberry pi")] == ["Raspberry Pi 5 review"]


def test_rumble_parse():
    hits = rumble.parse(page("video/rumble.html"))
    # the address without rumble's tracking query
    assert hits[0] == {"title": "Gta 6 PC - 1440p - Windows and Linux - Stable high fps",
                       "url": "https://rumble.com/v7izwn4-gta-6-pc-1440p-windows-and-linux-stable-high-fps.html",
                       "snippet": "Slaktarn · 2026-11-27 · 2:36:14 · 19.5K views"}
    # the verified badge's <title> is not part of the channel's name
    assert hits[1]["snippet"] == "Rob Braxman Tech (verified) · 2026-11-11 · 22:09 · 5.27K views"

def test_vimeo_parse_and_token_expiry():
    # the shape api.vimeo.com/search answers with clip.* fields asked
    data = {"data": [{"clip": {"name": "Pi laptop", "link": "https://vimeo.com/504006511", "duration": 754,
                               "created_time": "2021-01-24T18:02:11+00:00", "user": {"name": "Alice"},
                               "description": "<p>a portable laptop</p>", "stats": {"plays": 1200},
                               "metadata": {"connections": {"likes": {"total": 31}}}}},
                     {"clip": {"name": "elsewhere", "link": "https://example.com/1"}}]}
    assert vimeo.parse(data) == [{"title": "Pi laptop", "url": "https://vimeo.com/504006511",
                                  "snippet": "Alice · 2021-01-24 · 12:34 · 1,200 plays · 31 likes · a portable laptop"}]
    # a jwt's exp claim, so the token is fetched again before it runs out
    payload = base64.urlsafe_b64encode(json.dumps({"exp": 1800000000}).encode()).decode().rstrip("=")
    assert vimeo.expiry(f"e30.{payload}.sig") == 1800000000
    assert vimeo.expiry("not a jwt") == 0
    assert vimeo.fallback_domain("de") == "vimeo.com"

def test_video_engines_send_their_time_filters(monkeypatch):
    monkeypatch.setattr(dailymotion._time, "time", lambda: 1_000_000_000)
    sent = {}
    for mod, body in ((niconico, {"meta": {"status": 200}, "data": []}), (dailymotion, {"list": []}),
                      (sepiasearch, {"data": []}), (odysee, [])):
        http = BodyHttp(body)
        asyncio.run(mod.search(http, "linux", "en", "us", 10, {"time": "week"}))
        sent[mod.NAME] = http.calls[0][2]["params"]
    assert sent["niconico"]["filters[startTime][gte]"].endswith("T00:00:00+00:00")
    assert sent["dailymotion"]["created_after"] == 1_000_000_000 - 7 * 86400
    assert sent["sepiasearch"]["startDate"].endswith("T00:00:00Z") and sent["sepiasearch"]["nsfw"] == "false"
    assert sent["odysee"]["time_filter"] == "thisweek"


def test_bitchute_asks_for_json_from_its_origin():
    http = BodyHttp(json.loads(page("video/bitchute.json")))
    asyncio.run(bitchute.search(http, "linux", "en", "us", 5))
    method, url, kw = http.calls[0]
    # without Accept the api answered its html page (2026-12-05)
    assert (method, url) == ("POST", "https://api.bitchute.com/api/beta/search/videos")
    assert kw["extra_headers"]["Accept"] == "application/json"
    assert kw["json_body"]["query"] == "linux"


# -- social -----------------------------------------------------------------------------------

def test_bluesky_parse_and_time():
    hits = bluesky.parse(json.loads(page("social/bluesky.json")))
    assert [h["url"] for h in hits] == ["https://bsky.app/profile/linuxiac.bsky.social/post/3n3ol2xwtnc2i",
                                        "https://bsky.app/profile/ultramarine-linux.org/post/3n3seedxjmc2n"]
    assert hits[1]["title"] == "raspberry pi 5"
    assert hits[1]["snippet"] == ("Ultramarine Linux (@ultramarine-linux.org) · 2026-12-03 · 3 likes · 0 reposts · "
                                  "0 replies · raspberry pi 5")
    assert hits[0]["title"].endswith("…") and len(hits[0]["title"]) == 101
    http = BodyHttp({"posts": []})
    asyncio.run(bluesky.search(http, "linux", "en", "us", 10, {"time": "week"}))
    assert http.calls[0][2]["params"]["since"].endswith("T00:00:00Z")


def test_lemmy_parse_skips_nsfw_and_removed():
    data = json.loads(page("social/lemmy.json"))
    hits = lemmy.parse(data)
    assert [h["url"] for h in hits] == ["https://lemmy.world/post/31348227", "https://lemmy.world/post/5889577"]
    assert hits[1]["snippet"] == ("c/linux · 2023-09-28 · 1,022 points · 258 comments · "
                                  "https://www.raspberrypi.com/news/introducing-raspberry-pi-5/")
    data["posts"][0]["post"]["nsfw"] = True
    data["posts"][1]["post"]["removed"] = True
    assert lemmy.parse(data) == []


def test_mastodon_hashtag_and_sensitive_posts():
    assert mastodon.hashtag("raspberry pi") == "raspberrypi"
    assert mastodon.hashtag("#Home_Lab 5") == "homelab5"
    assert mastodon.hashtag("树莓派") == "树莓派"
    # devanagari vowel signs are combining marks, which \w dropped
    assert mastodon.hashtag("हिन्दी समाचार") == "हिन्दीसमाचार"
    with pytest.raises(QueryError):
        asyncio.run(mastodon.search(BodyHttp([]), "?!", "en", "us", 10))
    data = json.loads(page("social/mastodon.json"))
    hits = mastodon.parse(data)
    assert [h["url"] for h in hits] == ["https://mastodon.social/@dhry/117730497271649792",
                                        "https://liliputing.com/mini-pcs-e-ink-tablets-and-a-linux-laptop-with-ryzen-ai-9-hx-470-liliputing-news-roundup/"]
    assert hits[1]["snippet"].startswith("Brad Linder (@liliputing_@liliputing.com) · 2026-12-04 · 1 favourites · ")
    data[0]["sensitive"] = True
    assert [h["url"] for h in mastodon.parse(data)] == [hits[1]["url"]]


# -- torrents ---------------------------------------------------------------------------------

_DEBIAN_BOOK = "https://itorrents.net/torrent/029830A40E0FD9ECA4CABB8F8C0E24A9E8C5A03F.torrent"


def test_torrent_engines_parse_to_one_address_per_torrent():
    hits = {m.NAME: m.parse(json.loads(page(f"torrents/{m.NAME}.json"))) for m in (knaben, apibay, torrentscsv, bitsearch)}
    # the same torrent on three engines is one address, so the merge joins them
    assert [h[0]["url"] for h in (hits["knaben"], hits["apibay"], hits["torrentscsv"])] == [_DEBIAN_BOOK] * 3
    assert hits["apibay"][0]["snippet"] == (
        "4.2 MB · 12 seeders, 2 leechers · 2025-02-18 · https://thepiratebay.org/description.php?id=78208216 · "
        "magnet:?xt=urn:btih:029830A40E0FD9ECA4CABB8F8C0E24A9E8C5A03F&dn=Mastering%20Debian%20Linux.%20From%20Beginner"
        "%20to%20Advanced%202024")
    # the trackers' html entities are decoded, in the title and the magnet's name
    assert hits["knaben"][1]["title"] == "The Debian Administrator's Handbook [Bullseye - 11] by Raphaël Hertzog EPUB"
    assert "listed on The Pirate Bay" in hits["knaben"][1]["snippet"]
    assert hits["torrentscsv"][1]["snippet"].startswith("16.23 GB · 4 seeders, 0 leechers · 2023-01-22 · magnet:")
    assert hits["bitsearch"][0] == {
        "title": "debian-13.7.0-amd64-netinst.iso",
        "url": "https://itorrents.net/torrent/7ACF8FB590B2060DD9C3146EF770169D593433B0.torrent",
        "snippet": "756.0 MB · 274 seeders, 26 leechers · 2026-11-03 · https://bitsearch.eu/torrent/6ae9ad00f20355a4b00411aa · "
                   "magnet:?xt=urn:btih:7ACF8FB590B2060DD9C3146EF770169D593433B0&dn=debian-13.7.0-amd64-netinst.iso"}


def test_torrent_engines_without_results():
    # apibay's answer to a search with nothing is one entry with id "0"
    assert apibay.parse([{"id": "0", "name": "No results returned", "info_hash": "0" * 40, "seeders": "0"}]) == []
    # the sentinel as an int id, and one entry that is no object, lose only themselves
    good = json.loads(page("torrents/apibay.json"))[0]
    assert len(apibay.parse([{"id": 0, "info_hash": "0" * 40}, good])) == 1
    assert knaben.parse({"hits": [], "total": {"value": 0}}) == []
    assert torrentscsv.parse({"torrents": [], "next": None}) == []
    with pytest.raises(ParseError):
        bitsearch.parse({"success": False})
    # a hash that is no v1 infohash makes no hit
    assert common.torrent_hit("x", "abc", 1, 0, 0) is None
    # a null or string count is no count: knaben's missing peers read "None leechers"
    hit = common.torrent_hit("x", "a" * 40, None, None, "5")
    assert "seeders" not in hit["snippet"] and "None" not in hit["snippet"]


def test_knaben_asks_by_seeders_and_leaves_out_what_it_marks_unsafe():
    http = BodyHttp(json.loads(page("torrents/knaben.json")))
    asyncio.run(knaben.search(http, "debian", "en", "us", 5))
    method, url, kw = http.calls[0]
    assert (method, url) == ("POST", "https://api.knaben.org/v1")
    assert kw["json_body"]["query"] == "debian" and kw["json_body"]["hide_unsafe"] is True
    assert kw["json_body"]["order_by"] == "seeders"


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


def test_ddg_reads_its_results_page():
    # the html endpoint's answer to "erdafitinib phase 3 trial" (2026-11-28):
    # four of its ten results kept, the rut= click hashes and the vqd token zeroed
    hits = duckduckgo.parse(page("duckduckgo/search.html"))
    assert [h["url"] for h in hits] == [
        "https://www.nejm.org/doi/full/10.1056/NEJMoa2308849",
        "https://ascopubs.org/doi/10.1200/JCO.2023.41.17_suppl.LBA4619",
        "https://pubmed.ncbi.nlm.nih.gov/42815410/",
        "https://clinicaltrials.gov/study/NCT03390504",
    ]
    assert hits[0]["title"] == "Erdafitinib or Chemotherapy in Advanced or Metastatic Urothelial ..."
    # the query's words come in <b> elements: "<b>phase</b> <b>3</b>" keeps its spaces
    assert hits[0]["snippet"].startswith("We conducted a global phase 3 trial of erdafitinib as compared with")


# -- ecosia ------------------------------------------------------------------------------

def test_ecosia_reads_its_results_page():
    # "peptide nasal spray forum" (2026-12-01): three of its ten google results, icons and element ids taken out
    hits = ecosia.parse(page("ecosia/results.html"))
    assert [h["url"] for h in hits] == ["https://cetaf.org/oxytocin-peptide-forum-spot/",
                                        "https://pmc.ncbi.nlm.nih.gov/articles/PMC9502087/",
                                        "https://cetaf.org/stg-peptide-forum-page/"]
    assert hits[0]["title"] == "oxytocin peptide forum - CETAF"
    assert hits[0]["snippet"].startswith("Oct 14, 2026 ... ... nasal sprays and subcutaneous injections.")
    # a page without results keeps its mainline; a full page without one is drift
    assert ecosia.parse('<div data-test-id="mainline"></div>' + " " * 6000) == []
    with pytest.raises(ParseError):
        ecosia.parse("<html><body>" + "<p>a cloudflare page</p>" * 400 + "</body></html>")


def test_ecosia_is_sent_no_site_operator_and_its_hits_are_filtered():
    # site: and -site: answered http 403 (2026-12-01)
    sent = dorks.rewrite("peptide spray site:reddit.com -site:x.org filetype:pdf", "ecosia")
    assert sent.query == "peptide spray filetype:pdf" and sent.sites == ["reddit.com"] and sent.exclude_sites == ["x.org"]
    http = Http(resp(200, page("ecosia/results.html"), ecosia.URL))
    assert len(run(ecosia.search(http, sent.query, "en", "us", 2))) == 2
    assert http.sent[0][1]["params"] == {"method": "index", "q": "peptide spray filetype:pdf"}


@pytest.mark.parametrize("query, sent", [
    ("!w erdafitinib", "'!w' erdafitinib"),
    ("erdafitinib !w", "erdafitinib '!w'"),
    ("\\usepackage latex error", "'\\usepackage' latex error"),
    ("latex \\frac fraction", "latex \\frac fraction"),
    ("yahoo! finance", "yahoo! finance"),
    ('"!important" css', '"!important" css'),
])
def test_ddg_quotes_what_it_would_take_for_a_jump(query, sent):
    # unquoted, "!w erdafitinib" went on to en.wikipedia.org and a backslash
    # on the first word to the first result (overleaf.com), whose pages the
    # parser took for drift; quoted, both were results pages (seen live 2026-11-28)
    http = Http(resp(200, page("duckduckgo/search.html"), duckduckgo.URL))
    run(duckduckgo.search(http, query, "en", "us", 5))
    assert http.sent[0][1]["params"]["q"] == sent
    assert urlencode({"q": sent}) in duckduckgo.browser_url(query, "en", "us")


def test_ddg_a_search_sent_on_to_another_site_is_the_query_not_drift():
    article = "<html><body>" + "<p>an encyclopedia article</p>" * 400 + "</body></html>"
    http = Http(resp(200, article, "https://en.wikipedia.org/wiki/Erdafitinib"))
    with pytest.raises(QueryError, match="on to en.wikipedia.org"):
        run(duckduckgo.search(http, "erdafitinib", "en", "us", 5))


# duckduckgo's bot check on the html endpoint as other clients met it (2026-08
# to 2026-11): the modal's words, and forms that post to anomaly.js, in a page
# of about 14,000 characters (the tokens here made up). past 12,000 characters
# net.classify reads no weak marker, so only the parser can tell it from drift
DDG_ANOMALY = ('<!DOCTYPE html><html lang="en"><head><title>DuckDuckGo</title></head><body>'
               '<div id="anomaly-modal" class="anomaly-modal__modal"><div class="anomaly-modal__title">Unfortunately, '
               'bots use DuckDuckGo too.</div><div class="anomaly-modal__description">Please complete the following '
               'challenge to confirm this search was made by a human.</div><div class="anomaly-modal__puzzle">Select '
               'all squares containing a duck</div></div>'
               '<form id="challenge-form" action="//duckduckgo.com/anomaly.js?sv=html&amp;cc=sre&amp;st=0&amp;gk=0'
               '&amp;q=x&amp;r=use" method="POST"></form>'
               f'<!--{"x" * 13500}--></body></html>')


def test_ddg_anomaly_page_at_http_200_rests_the_engine():
    # read as a results page it was markup drift, and nothing rested; at http
    # 202 net.classify rests the engine already
    with pytest.raises(net.RateLimited, match="anomaly page"):
        run(duckduckgo.search(Http(resp(200, DDG_ANOMALY, duckduckgo.URL)), "x", "en", "us", 5))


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


def test_yahoo_reads_its_results():
    # search.yahoo.com's answer to "erdafitinib phase 3 trial" (2026-11-28):
    # three of its seven results, the click tokens of the r.search.yahoo.com
    # links zeroed. the title is the h3's span.d-b, not the site's name and
    # breadcrumb above it; the address is the link's RU= target
    hits = yahoo.parse(page("yahoo/search.html"))
    assert [(h["title"], h["url"]) for h in hits] == [
        ("Erdafitinib or Chemotherapy in Advanced or Metastatic ...", "https://www.nejm.org/doi/full/10.1056/NEJMoa2308849"),
        ("Phase 3 THOR study: Results of erdafitinib (erda) versus ...",
         "https://ascopubs.org/doi/10.1200/JCO.2023.41.17_suppl.LBA4619"),
        ("Full enrollment results from cohort 1 of the phase III ...", "https://pubmed.ncbi.nlm.nih.gov/42815410/"),
    ]
    assert hits[0]["snippet"].startswith("Oct 20, 2023 · We conducted a global phase 3 trial of erdafitinib")


@pytest.mark.parametrize("name, url", [
    ("empty.html", "https://search.yahoo.com/search"),
    ("empty-de.html", "https://de.search.yahoo.com/search"),
])
def test_yahoo_pages_without_results_are_no_results(name, url):
    # what yahoo answered a quoted query nothing matches (2026-11-28): the
    # organic list holds answer boxes only, and the page has no pager and no
    # "no results" words. cut to that list, padded back past the size at which
    # a page without hits reads as drift (the real ones: 190 kb and more)
    empty = page(f"yahoo/{name}").replace("</body>", f"<!--{'x' * 60000}--></body>")
    assert yahoo.parse(empty) == []
    assert run(yahoo.search(Http(resp(200, empty, url)), "x", "en", "us", 5)) == []


def test_yahoo_safe_search_only_when_asked():
    http = Http(resp(200, "<html></html>", "https://search.yahoo.com/search"))
    run(yahoo.search(http, "x", "en", "us", 5, {"safe": "off"}))
    run(yahoo.search(http, "x", "en", "us", 5))
    assert http.sent[0][1]["params"]["vm"] == "p" and "vm" not in http.sent[1][1]["params"]


# -- marginalia --------------------------------------------------------------------------

class _KeptHttp(QueueHttp):
    """QueueHttp that keeps each request's headers too."""

    def __init__(self, *answers):
        super().__init__(*answers)
        self.headers = []

    async def request(self, name, method, url, **kw):
        self.headers.append(kw.get("extra_headers") or {})
        return await super().request(name, method, url, **kw)


def test_marginalia_asks_its_public_api_with_the_shared_key():
    # the shape of its api's answer as its api page shows it (read 2026-11-30)
    answer = {"query": "erdafitinib", "license": "CC-BY-NC-SA 4.0", "results": [
        {"url": "https://example.org/erdafitinib.html", "title": "Erdafitinib notes",
         "description": "A page on erdafitinib."}]}
    http = _KeptHttp(_json(200, answer))
    hits = run(marginalia.search(http, "erdafitinib", "en", "us", 5))
    assert hits == [{"title": "Erdafitinib notes", "url": "https://example.org/erdafitinib.html",
                     "snippet": "A page on erdafitinib."}]
    assert http.sent == [("https://api2.marginalia-search.com/search", {"query": "erdafitinib", "count": 5})]
    assert http.headers == [{"API-Key": "public"}]
    # a key of one's own (MARGINALIA_API_KEY) goes in its place
    http = _KeptHttp(_json(200, answer))
    http.config = config(MARGINALIA_API_KEY="own-key-123")
    run(marginalia.search(http, "erdafitinib", "en", "us", 5))
    assert http.headers == [{"API-Key": "own-key-123"}]


def test_marginalia_over_its_shared_key_limit_is_a_rate_limit():
    # its older api answered 503 when the shared key was spent (api page, 2026-11-30)
    with pytest.raises(net.RateLimited, match="api key is over its limit") as e:
        run(marginalia.search(QueueHttp(_json(503, {"error": "busy"})), "x", "en", "us", 5))
    assert not isinstance(e.value, net.Unavailable)
    with pytest.raises(net.Unavailable):
        run(marginalia.search(QueueHttp(_json(502, {})), "x", "en", "us", 5))


def test_marginalia_answer_without_its_results_list_is_drift():
    with pytest.raises(ParseError, match="another shape"):
        run(marginalia.search(QueueHttp(_json(200, {"query": "x", "result": []})), "x", "en", "us", 5))
    assert run(marginalia.search(QueueHttp(_json(200, {"query": "x", "results": []})), "x", "en", "us", 5)) == []


def _json(status, obj):
    text = json.dumps(obj)
    return SimpleNamespace(status_code=status, text=text, url="https://api2.marginalia-search.com/search",
                           content=text.encode(), headers=SimpleNamespace(get=lambda k, d=None: d),
                           json=lambda: json.loads(text))


# -- seznam ------------------------------------------------------------------------------

def test_seznam_reads_its_results_without_their_notes():
    # seznam's answer to "erdafitinib studie fáze 3" (2026-11-28), four of its
    # ten results, the ids of the search and of its links zeroed. a result's
    # description block holds its sitelinks, a shop's rating and the
    # "Neobsahuje fáze / Musí obsahovat fáze" note of a query word the page
    # lacks, and the snippets ended in them. the one page that holds every
    # word (ema's epar) comes first; seznam ranked it second, after a page
    # that lacks "fáze", and the page that lacks "erdafitinib" is off the topic
    hits = seznam.parse(page("seznam/search.html"))
    assert [h["url"] for h in hits] == [
        "https://www.ema.europa.eu/cs/documents/product-information/balversa-epar-product-information_cs.pdf",
        "https://drugslib.com/drugs/erdafitinib-5052/cs/",
        "https://www.parentproject.cz/blog/prehled-z-vyzkumu-brezenduben-2019",
        "https://www.lekarnaave.cz/pp-detail/5260790/balversa-3mg-tbl-flm-84-dk-no",
    ]
    assert hits[1]["title"] == "Použití erdafitinibu, vedlejší účinky a varování - cs"
    assert hits[1]["snippet"] == "V klinických studiích někteří lidé reagovali na erdafitinib, ale jsou zapotřebí další studie."
    assert hits[2]["snippet"] == ("Zdroj: https://musculardystrophynews.com/2019/04/05/"
                                  "sareptas-casimersen-shows-promising-results-phase-3-trial/")
    assert hits[3]["snippet"].startswith("Přípravek Balversa je určen k léčbě nádorových onemocnění, který obsahuje")
    assert not any("Neobsahuje" in h["snippet"] or "spokojených" in h["snippet"] for h in hits)


def test_seznam_puts_the_results_that_lack_more_query_words_after_the_others():
    # the drugslib page marked as lacking two words, the others one or none
    saved = page("seznam/search.html")
    note = 'data-e-a="missing-word" href="/?sId=00000000000000000000&amp;sourceid=web&amp;q=erdafitinib+studie+%22f%C3%A1ze%22+3'
    assert saved.count(note) == 1
    twice = saved.replace(note, note + '&amp;thru=missingWord">fáze</a><a tabindex="0" ' + note, 1)
    assert [h["url"].split("/")[2] for h in seznam.parse(twice)] == [
        "www.ema.europa.eu", "www.parentproject.cz", "www.lekarnaave.cz", "drugslib.com"]


# -- so360 -------------------------------------------------------------------------------

def test_so360_reads_its_results():
    # 360's answer to "厄达替尼 III期临床试验" (2026-11-28): three of its five web
    # results and its image box, styles dropped, the so.com/link tokens and
    # click hashes zeroed. a hit's address is its data-mdurl, not the so.com
    # redirect; the image box is 360's own and no result; the snippet loses
    # the domain and "反馈" (feedback) at its end
    hits = so360.parse(page("so360/search.html"))
    assert [(h["title"], h["url"]) for h in hits] == [
        ("强生泛FGFR抑制剂厄达替尼国内获批上市;全球第2款PROTAC药物进入III期阶段_腾讯新闻", "https://news.qq.com/rain/a/20250114A045KA00"),
        ("厄达替尼(博珂)的功效与作用,临床疗效分析【海得康海外医疗】", "https://www.headkonhc.com/edatini/71513.html"),
        ("厄达替尼治疗尿路上皮癌效果如何?2025年最新临床数据_海得康海外新特药",
         "https://www.headkonmed.com/headkonmed/vip_doc/30057907.html"),
    ]
    assert hits[0]["snippet"].endswith("的首个III期临床试验.1月13...")
    assert hits[2]["snippet"].startswith("2025年8月21日 - 2025年公布的III期THOR试验是厄达替尼疗效的关键证据")


# -- daum --------------------------------------------------------------------------------

def test_daum_reads_its_web_collection():
    # daum's answer to "얼다피티닙 3상 임상" (2026-11-28): its web collection
    # (dc TWA) held six naver blog posts and an advert; three cards kept,
    # thumbnails, share menus and click logs left out. a card's header links
    # the blog's front page, which is no result
    hits = daum.parse(page("daum/search.html"))
    assert [(h["title"], h["url"]) for h in hits] == [
        ("방광암 Bladder Cancer: 방광암 의료진·병원·약국·연구자 플랫폼 III", "https://blog.naver.com/juliaeyeinstitute/224450345781"),
        ("[방광암] 전이성 요로상피암 파드셉 키트루다 1차 병용요법 및 부작용 관리", "https://blog.naver.com/apuda_korea/224338211824"),
        ("얀센, 경구용 요로상피암 표적치료제 '발베사' 보험급여 적용 (3/1~)", "https://blog.naver.com/medifonews/224202352214"),
    ]
    assert hits[1]["snippet"].startswith("발버사(Balversa - 얼다피티닙)를 사용하는 근거가 됩니다.")


# -- bing --------------------------------------------------------------------------------

def test_bing_no_results_page():
    # what bing answered "erdafitinib phase 3 trial" from this client on
    # 2026-11-28 (duckduckgo, on bing's index, had ten results): its results
    # list in the page's nesting, the rest of the page (the visitor's ip
    # country and session ids in its scripts) left out
    empty = page("bing/no-results.html")
    assert bing.parse(empty) == []
    assert run(bing.search(Http(resp(200, empty, bing.URL)), "erdafitinib phase 3 trial", "en", "us", 10)) == []
    with pytest.raises(ParseError, match="no li.b_algo"):
        bing.parse(empty.replace('class="b_no"', 'class="b_x"') + "<!--" + "x" * 20000 + "-->")


def test_bing_reads_its_results_list():
    # markup written after bing's results list (li.b_algo, the title in h2 a,
    # the snippet in div.b_caption p): no real results page could be captured
    # on 2026-11-28, bing gave this client its no-results page
    wrapped = "https://www.bing.com/ck/a?!&amp;&amp;p=0&amp;u=a1aHR0cHM6Ly93d3cubmVqbS5vcmcvZG9pL2Z1bGwvMTAuMTA1Ni9ORUpNb2EyMzA4ODQ5&amp;ntb=1"
    results = ('<ol id="b_results"><li class="b_algo"><div class="b_tpcn"><a class="tilk" href="https://www.nejm.org/">'
               'NEJM</a></div><h2><a href="' + wrapped + '">Erdafitinib or Chemotherapy in Advanced or Metastatic '
               'Urothelial Carcinoma</a></h2><div class="b_caption"><p class="b_lineclamp2">We conducted a global '
               '<strong>phase 3 trial</strong> of erdafitinib.</p></div></li>'
               '<li class="b_ad"><h2><a href="https://www.bing.com/aclk?ld=0">an advert</a></h2></li>'
               '<li class="b_algo"><h2><a href="https://clinicaltrials.gov/study/NCT03390504">A Study of Erdafitinib'
               '</a></h2><div class="b_caption"><p>A Phase 3 Study.</p></div></li></ol>')
    assert bing.parse(results) == [
        {"title": "Erdafitinib or Chemotherapy in Advanced or Metastatic Urothelial Carcinoma",
         "url": "https://www.nejm.org/doi/full/10.1056/NEJMoa2308849",
         "snippet": "We conducted a global phase 3 trial of erdafitinib."},
        {"title": "A Study of Erdafitinib", "url": "https://clinicaltrials.gov/study/NCT03390504",
         "snippet": "A Phase 3 Study."},
    ]


# -- startpage ---------------------------------------------------------------------------

def test_startpage_toll_that_comes_back_after_paying_is_a_block(monkeypatch):
    # what startpage answered one GET of its results page on 2026-11-28:
    # anubis v1.26.4's toll (fast, difficulty 4) at http 200. its data scripts
    # kept, the client's address in the challenge's metadata replaced, the
    # challenge's id and random data zeroed. no payload, and not "no results"
    toll = page("startpage/anubis.html")
    assert anubis.detect(toll)
    with pytest.raises(ParseError, match="no UIStartpage.AppSerpWeb payload"):
        startpage.parse(toll)
    paid = []

    async def pay(http, name, url, html, lang):
        paid.append(url)
        return True

    monkeypatch.setattr(anubis, "pay", pay)
    monkeypatch.setattr(startpage, "_sc", {"code": "", "at": 0.0, "fields": {}})
    http = QueueHttp(resp(200, toll, startpage.HOME), resp(200, toll, startpage.HOME))
    with pytest.raises(net.Blocked, match="anubis challenge again right after paying it"):
        run(startpage.search(http, "erdafitinib phase 3 trial", "en", "us", 5))
    assert paid == [startpage.HOME] and len(http.sent) == 2


@pytest.mark.parametrize("wall", [
    # the captcha's query names the visitor's country and internet provider
    # (bc=, bi=), which went into every reply and the eval logs (2026-11-28)
    "https://www.startpage.com/sp/captcha?bc=DE&bi=Example+Provider+GmbH&be=1&bds_t=1764350000",
    "https://www.startpage.com/sp/error-pages/blocked?bc=DE&bi=Example+Provider+GmbH",
])
def test_startpage_names_its_walls_without_their_query(monkeypatch, wall):
    monkeypatch.setattr(startpage, "_sc", {"code": "", "at": 0.0, "fields": {}})
    with pytest.raises(net.Blocked) as caught:
        run(startpage.search(QueueHttp(resp(200, "<html></html>", wall)), "mona lisa", "en", "us", 5))
    note = str(caught.value)
    assert note.endswith(wall.split("?")[0]) and "?" not in note and "Provider" not in note
    assert engines_mod.block_rest(f"blocked: {note}")


class _ScriptHttp(Http):
    """answers each request with the next of `answers`, recording (url, kw)."""

    def __init__(self, *answers):
        super().__init__(None)
        self.answers = list(answers)

    async def request(self, name, method, url, **kw):
        self.sent.append((url, kw))
        return self.answers.pop(0)


_SP_HOME = ('<html><form id="search" action="/sp/search"><input type="hidden" name="sc" value="NEW">'
            '<input type="hidden" name="t" value="device"></form></html>')
_SP_BLOCKED = "https://www.startpage.com/sp/error-pages/blocked"


def test_startpage_sends_a_search_its_stale_form_got_blocked_once_more_with_a_fresh_one(monkeypatch):
    # a form code kept from an earlier search cost an hour's rest (2026-11-30)
    monkeypatch.setattr(startpage, "_sc", {"code": "OLD", "at": 1e12, "fields": {}})
    monkeypatch.setattr(startpage.time, "time", lambda: 1e12)
    http = _ScriptHttp(resp(200, "<html></html>", _SP_BLOCKED), resp(200, _SP_HOME, startpage.HOME),
                       resp(200, "<html>no results</html>", startpage.URL))
    assert run(startpage.search(http, "mona lisa", "en", "us", 5)) == []
    assert [(url, kw.get("data", {}).get("sc")) for url, kw in http.sent] == [
        (startpage.URL, "OLD"), (startpage.HOME, None), (startpage.URL, "NEW")]
    # the search is a POST that changes nothing: walled, it goes out under the other profiles
    assert all(kw["idempotent"] for _, kw in http.sent)


def test_startpage_rests_when_a_fresh_form_is_blocked_too(monkeypatch):
    monkeypatch.setattr(startpage, "_sc", {"code": "", "at": 0.0, "fields": {}})
    http = _ScriptHttp(resp(200, _SP_HOME, startpage.HOME), resp(200, "<html></html>", _SP_BLOCKED))
    with pytest.raises(net.Blocked, match="startpage refused the search"):
        run(startpage.search(http, "mona lisa", "en", "us", 5))
    assert len(http.sent) == 2


def test_brave_search_sends_no_redirect_requests():
    # the redirects resolved per search brought brave's captcha 429 on the ip (2026-11-30)
    snippets = "".join(f'<div class="snippet" data-type="web"><a href="/go/v1/t{i}"><div class="title">tokio {i}'
                       f'</div></a></div>' for i in range(3))
    plain = '<div class="snippet" data-type="web"><a href="https://plain.example/"><div class="title">p</div></a></div>'
    http = _ScriptHttp(resp(200, f"<html><body>{snippets}{plain}</body></html>", brave.URL))
    hits = run(brave.search(http, "tokio", "en", "us", 5))
    assert [h["url"] for h in hits] == ["https://search.brave.com/go/v1/t0", "https://search.brave.com/go/v1/t1",
                                        "https://search.brave.com/go/v1/t2", "https://plain.example/"]
    assert len(http.sent) == 1


def test_braves_captcha_429_is_a_block():
    # its 429 page: "flagged as being suspicious and Brave Search decided to schedule a captcha" (2026-11-30)
    page = "<html><body><p>... Brave Search decided to schedule a captcha ...</p></body></html>"
    with pytest.raises(net.Blocked, match="captcha scheduled"):
        run(brave.search(QueueHttp(resp(429, page, brave.URL)), "x", "en", "us", 5))
    # a plain 429 stays a rate limit
    with pytest.raises(net.RateLimited):
        run(brave.search(QueueHttp(resp(429, "<html>too many</html>", brave.URL)), "x", "en", "us", 5))


# -- yandex ------------------------------------------------------------------------------

def test_yandex_reads_its_cards():
    # markup written after the parser's reading of the touch page (div.serp-item
    # cards, a.OrganicTitle-Link, .OrganicTextContentSpan): its one live search
    # of 2026-11-28 drew the captcha. a page yandex's translator shows is the
    # page itself; alice's answer is no result
    cards = ('<html><body><div class="serp-item"><a class="OrganicTitle-Link" href="https://tr-page.yandex.ru/translate?'
             'lang=en-ru&amp;url=https%3A%2F%2Fwww.example.org%2Ferdafitinib"><h2>Эрдафитиниб: исследование III фазы</h2></a>'
             '<div class="OrganicTextContentSpan">Рандомизированное исследование.</div></div>'
             '<div class="serp-item"><a class="OrganicTitle-Link" href="https://yandex.ru/alice?q=x"><h2>Алиса</h2></a></div>'
             '</body></html>')
    assert yandex.parse(cards) == [{"title": "Эрдафитиниб: исследование III фазы", "url": "https://www.example.org/erdafitinib",
                                    "snippet": "Рандомизированное исследование."}]
    assert yandex.parse(f"<html><body><p>По вашему запросу ничего не нашлось</p>{'<p>x</p>' * 3000}</body></html>") == []
    with pytest.raises(ParseError, match="no .serp-item"):
        yandex.parse(f"<html><body>{'<p>x</p>' * 3000}</body></html>")


def test_yandex_captcha_redirect_is_a_block():
    # where the touch page sent "эрдафитиниб исследование III фазы" on
    # 2026-11-28 (its tokens made up here)
    captcha = resp(200, "<html><body><form>...</form></body></html>", "https://yandex.ru/showcaptchafast?d=0&retpath=0")
    with pytest.raises(net.Blocked, match="challenge redirect"):
        run(yandex.search(Http(captcha), "эрдафитиниб исследование III фазы", "ru", "ru", 5))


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
    # the blog tab's answer to "얼다피티닙 3상 임상" (2026-11-28), three of its
    # thirty posts kept (keep menus and buttons dropped): two naver blogs and
    # a tistory post, whose links are marked .cblg where naver's are .nblg;
    # read by .nblg alone, two of the thirty, tistory's, were lost. the blogs'
    # own name links and the image links ("새 창 열림" alone) are no title or snippet
    hits = naver_blog.parse(page("naver_blog/search.html"))
    assert [(h["title"], h["url"]) for h in hits] == [
        ("요로상피암에서 생존율에 미치는 얼다피티닙 (Erdafitinib, 발베사 Balversa)의 효과",
         "https://blog.naver.com/sjloveu2/223276370020"),
        ("얀센, 경구용 요로상피암 표적치료제 '발베사' 보험급여 적용 (3/1~)", "https://blog.naver.com/medifonews/224202352214"),
        ("희귀의약품 지정에 관한 규정 2021-001호 2021.1.4", "https://kimyakuk.tistory.com/15624572"),
    ]
    assert hits[0]["snippet"].startswith("얼다피티닙 (Erdafitinib, 발베사 Balversa)과 화학요법을 비교한 글로벌 3상 임상시험")
    assert hits[2]["snippet"].startswith("카르시노이드 종양과 관련하여 일어나는 조홍 및 설사와 같은 임상증상의 치료")
    assert not any("새 창 열림" in h["title"] + h["snippet"] for h in hits)


def test_naver_blog_reads_every_post_of_a_whole_blog_tab():
    # a whole blog tab, captured 2026-11-25 (gitignored): thirty posts, each with its title and snippet
    hits = naver_blog.parse(_capture("naver-blog.html"))
    assert len({h["url"] for h in hits}) == 30 and all(h["title"] and h["snippet"] for h in hits)


def test_naver_blog_keeps_the_page_order_across_both_marks():
    # lexbor's css("a, b") returns every match of a before any of b (measured
    # 2026-11-28): a selector list put tistory's posts behind naver's own
    post = ('<a data-heatmap-target="articleSourceJSX_title" href="https://{host}/">the blog\'s name</a>'
            '<a data-heatmap-target="{mark}" href="https://{host}/{n}">post {n}</a>'
            '<a data-heatmap-target="{mark}" href="https://{host}/{n}">snippet {n}</a>')
    page = ('<div data-meta-ssuid="review">' + post.format(host="a.tistory.com", mark=".cblg", n=1)
            + post.format(host="blog.naver.com/b", mark=".nblg", n=2) + "</div>")
    assert naver_blog.parse(page) == [{"title": "post 1", "url": "https://a.tistory.com/1", "snippet": "snippet 1"},
                                      {"title": "post 2", "url": "https://blog.naver.com/b/2", "snippet": "snippet 2"}]
    # the web tab reads its own mark alone
    assert naver.parse(page) == []
    full = page.replace("</div>", "<p>a line of the page</p>" * 1000 + "</div>")
    with pytest.raises(ParseError, match=r"^no a\[data-heatmap-target\] of \.link in a web/review section on a full page$"):
        naver.parse(full)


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


# -- what the real browser opens ---------------------------------------------------------

# the parameters only search() sends: how many results, and no script for this client
SEARCH_ONLY = {"baidu": ("rn", "tn"), "bing": ("count", "first"), "yahoo": ("nojs",)}
BROWSER_CASES = [("rust async", "en", "us", None), ("mona lisa", "de", "de", {"time": "week"}),
                 ("x y", "en", "", {"time": "day", "safe": "off"}),
                 ("北京 天气", "zh", "cn", {"time": "year", "safe": "strict"})]


@pytest.fixture
def frozen_clock(monkeypatch):
    monkeypatch.setattr(baidu.time, "time", lambda: 1_790_000_000.5)
    monkeypatch.setattr(yandex, "since_date", lambda value: date(2026, 11, 17))


def _sent(mod, query, lang, region, params):
    http = Http(resp(200, "<html></html>", getattr(mod, "URL", "https://search.yahoo.com/search")))
    run(mod.search(http, query, lang, region, 10, *(() if mod is so360 else (params,))))
    return list(http.sent[-1][1]["params"].items())


@pytest.mark.parametrize("mod", [baidu, bing, brave, duckduckgo, so360, yahoo, yandex], ids=lambda m: m.NAME)
def test_browser_url_opens_the_query_search_sends(frozen_clock, mod):
    for query, lang, region, params in BROWSER_CASES:
        sent = [(k, str(v)) for k, v in _sent(mod, query, lang, region, params) if k not in SEARCH_ONLY.get(mod.NAME, ())]
        assert parse_qsl(urlsplit(mod.browser_url(query, lang, region, params)).query) == sent, (mod.NAME, query)


def test_browser_urls_of_a_dated_search(frozen_clock):
    args = ("mona lisa", "de", "de", {"time": "week"})
    # where the parameters only search() sends sit among the others
    assert _sent(baidu, *args) == [("wd", "mona lisa"), ("ie", "utf-8"), ("rn", 10), ("tn", "baidu"),
                                   ("gpc", "stf=1789395200,1790000000|stftype=1")]
    assert _sent(bing, *args) == [("q", "mona lisa"), ("setlang", "de"), ("count", 10), ("first", 1), ("FORM", "QBLH"),
                                  ("cc", "DE"), ("mkt", "de-DE"), ("filters", 'ex1:"ez2"')]
    assert _sent(yahoo, *args) == [("p", "mona lisa"), ("ei", "UTF-8"), ("nojs", "1"), ("btf", "w")]
    assert baidu.browser_url(*args) == ("https://www.baidu.com/s?wd=mona+lisa&ie=utf-8"
                                        "&gpc=stf%3D1789395200%2C1790000000%7Cstftype%3D1")
    assert bing.browser_url(*args) == ("https://www.bing.com/search?q=mona+lisa&setlang=de&FORM=QBLH&cc=DE&mkt=de-DE"
                                       "&filters=ex1%3A%22ez2%22")
    assert brave.browser_url(*args) == "https://search.brave.com/search?q=mona+lisa&source=web&tf=pw"
    assert duckduckgo.browser_url(*args) == "https://html.duckduckgo.com/html/?q=mona+lisa&kl=de-de&df=w"
    assert so360.browser_url(*args) == "https://www.so.com/s?q=mona+lisa"
    assert yahoo.browser_url(*args) == "https://de.search.yahoo.com/search?p=mona+lisa&ei=UTF-8&btf=w"
    assert yandex.browser_url(*args) == "https://yandex.com/search/?text=mona+lisa+date%3A%3E20261116&lang=de"
    assert startpage.browser_url(*args) == ("https://www.startpage.com/sp/search?query=mona+lisa&cat=web"
                                            "&language=deutsch&lui=deutsch&with_date=w")


def test_startpage_posts_the_browser_urls_fields_with_its_form(monkeypatch):
    # the form's own fields first, then the query's; the sc code where the url names the web category
    monkeypatch.setattr(startpage, "_sc", {"code": "SC", "at": 1e12, "fields": {"t": "device", "extra": "1"}})
    monkeypatch.setattr(startpage.time, "time", lambda: 1e12)
    http = Http(resp(200, "<html></html>", startpage.URL))
    with pytest.raises(ParseError):
        run(startpage.search(http, "mona lisa", "de", "de", 10, {"time": "week", "safe": "strict"}))
    assert list(http.sent[0][1]["data"].items()) == [
        ("t", "device"), ("segment", "startpage.udog"), ("cat", "web"), ("abd", "0"), ("abe", "0"), ("abp", "0"),
        ("hsrc", "control-hero"), ("extra", "1"), ("query", "mona lisa"), ("sc", "SC"), ("language", "deutsch"),
        ("lui", "deutsch"), ("with_date", "w"), ("qadf", "heavy")]
    assert startpage.browser_url("mona lisa", "de", "de", {"time": "week", "safe": "strict"}) == (
        "https://www.startpage.com/sp/search?query=mona+lisa&cat=web&language=deutsch&lui=deutsch&with_date=w"
        "&qadf=heavy")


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
