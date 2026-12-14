"""offline tests of the walled-site routes (sites/) and frontend parking
(frontends.py): no network. the samples are tiny synthetic copies of the
shapes the sites served on 2026-11-24; real captures, when a checkout has
them, sit in tests/fixtures/sites/ (gitignored) and are read by the tests at
the end, skipped when absent."""

import asyncio
import json
import re
import time
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest
from curl_cffi.requests.exceptions import RequestException

from tests.helpers import HANDOFF, PUBLIC_IP, PageResp, config, run
from weltsuche import fetch as fetch_mod
from weltsuche import frontends, net, papers, sites
from weltsuche.models import Page
from weltsuche.sites import bilibili as sites_bilibili
from weltsuche.sites import bluesky as sites_bluesky
from weltsuche.sites import codehosts as sites_codehosts
from weltsuche.sites import common as sites_common
from weltsuche.sites import crates as sites_crates
from weltsuche.sites import hn as sites_hn
from weltsuche.sites import imdb as sites_imdb
from weltsuche.sites import instagram as sites_instagram
from weltsuche.sites import linkedin as sites_linkedin
from weltsuche.sites import mastodon as sites_mastodon
from weltsuche.sites import pinterest as sites_pinterest
from weltsuche.sites import pub2web as sites_pub2web
from weltsuche.sites import pubmed as sites_pubmed
from weltsuche.sites import quora as sites_quora
from weltsuche.sites import reddit as sites_reddit
from weltsuche.sites import shops as sites_shops
from weltsuche.sites import stack_exchange as sites_stack_exchange
from weltsuche.sites import table as sites_table
from weltsuche.sites import telegram as sites_telegram
from weltsuche.sites import tiktok as sites_tiktok
from weltsuche.sites import weibo as sites_weibo
from weltsuche.sites import x as sites_x
from weltsuche.sites import youtube as sites_youtube

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "sites"


# -- which site and which routes -------------------------------------------------

ROUTES = [
    ("https://www.reddit.com/r/LocalLLaMA/comments/1y4kikk/how_the_memory/", "reddit",
     ["reddit itself", "redlib", "arctic shift archive", "pullpush archive"]),
    ("https://old.reddit.com/r/LocalLLaMA/top/?t=week", "reddit", ["reddit itself", "redlib"]),
    ("https://www.reddit.com/search/?q=python+asyncio", "reddit", ["reddit itself", "redlib search"]),
    ("https://www.reddit.com/search/?q=python&type=sr", "reddit", ["reddit itself", "redlib"]),
    ("https://www.reddit.com/user/spez/", "reddit", ["reddit itself", "redlib"]),
    ("https://x.com/jack/status/20", "x",
     ["fxtwitter api", "fxtwitter api v1", "twitter syndication api", "vxtwitter api", "nitter"]),
    ("https://twitter.com/i/web/status/20", "x",
     ["fxtwitter api", "fxtwitter api v1", "twitter syndication api", "vxtwitter api", "nitter"]),
    ("https://x.com/jack/status/20/photo/1", "x",
     ["fxtwitter api", "fxtwitter api v1", "twitter syndication api", "vxtwitter api", "nitter"]),
    ("https://x.com/jack", "x", ["fxtwitter api", "nitter", "twitter syndication timeline"]),
    ("https://x.com/jack/with_replies", "x", ["fxtwitter api", "nitter", "twitter syndication timeline"]),
    ("https://x.com/search?q=weltsuche&f=live", "x", ["fxtwitter search api", "nitter"]),
    ("https://x.com/hashtag/ai", "x", ["fxtwitter search api", "nitter"]),
    ("https://x.com/explore", "x", ["nitter"]),
    ("https://www.youtube.com/watch?v=dQw4w9WgXcQ", "youtube", ["youtube player api", "invidious"]),
    ("https://youtu.be/dQw4w9WgXcQ", "youtube", ["youtube player api", "invidious"]),
    ("https://www.youtube.com/shorts/m92d_hmNQVI", "youtube", ["youtube player api", "invidious"]),
    ("https://www.youtube.com/@veritasium", "youtube", ["youtube page data", "invidious"]),
    ("https://www.youtube.com/playlist?list=PLL03Y2G6kvdv7denAwWEffCn1EqQoaAyI", "youtube",
     ["youtube page data", "invidious"]),
    ("https://www.instagram.com/p/Df147tCiAyB/", "instagram", ["instagram page data", "instagram embed", "kittygram"]),
    ("https://www.instagram.com/reels/DfAWxdIFmVB/", "instagram",
     ["instagram page data", "instagram embed", "kittygram"]),
    ("https://www.instagram.com/natgeo/", "instagram", ["instagram page data", "kittygram"]),
    ("https://www.instagram.com/explore/", "instagram", ["kittygram"]),
    ("https://www.tiktok.com/@scout2015/video/6718335390845095173", "tiktok", ["tiktok page data", "tiktok oembed"]),
    ("https://www.tiktok.com/@scout2015", "tiktok", ["tiktok page data"]),
    ("https://www.threads.net/@zuck/post/DgHQuRJm8lC", "threads", ["threads embed"]),
    ("https://www.threads.com/t/DaXyDxejejm", "threads", ["threads embed"]),
    ("https://www.threads.net/@zuck", "threads", ["threads page data"]),
    ("https://t.me/telegram/459", "telegram", ["telegram embed"]),
    ("https://t.me/s/durov", "telegram", []),
    ("https://t.me/durov", "telegram", ["telegram channel feed"]),
    ("https://bsky.app/profile/bsky.app/post/3n2xthjwiac22", "bluesky", ["bluesky api"]),
    ("https://bsky.app/profile/bsky.app", "bluesky", ["bluesky api"]),
    ("https://de.linkedin.com/jobs/view/senior-dev-at-cornelsen-4493786404", "linkedin",
     ["linkedin guest job api", "linkedin itself"]),
    ("https://www.linkedin.com/jobs/search?keywords=python&location=Berlin", "linkedin",
     ["linkedin guest job search", "linkedin itself"]),
    ("https://www.linkedin.com/jobs/search?keywords=python&currentJobId=4493786404", "linkedin",
     ["linkedin guest job api", "linkedin itself"]),
    ("https://www.linkedin.com/company/anthropicresearch", "linkedin", []),
    ("https://www.quora.com/What-is-the-best-way-to-learn-Python", "quora", ["quora page data", "quetre"]),
    ("https://de.quora.com/Was-ist-Python", "quora", ["quora page data", "quetre"]),
    ("https://www.imdb.com/title/tt0111161/", "imdb", ["imdb graphql api", "libremdb"]),
    ("https://m.imdb.com/name/nm0000151/", "imdb", ["imdb graphql api", "libremdb"]),
    ("https://www.kinopoisk.ru/film/326/", "kinopoisk", ["kinopoisk itself"]),
    ("https://ca.pinterest.com/pin/4591419948582433856/", "pinterest pin", ["pinterest widget api", "pinterest itself"]),
    ("https://www.pinterest.com/pin/same-day-sourdough-bread-recipe--44262008833733266/", "pinterest pin",
     ["pinterest widget api", "pinterest itself"]),
    ("https://weibo.com/1669879400/RsTC0eJGa", "weibo", ["weibo mobile api"]),
    ("https://m.weibo.cn/detail/5368869603512186", "weibo", ["weibo mobile api"]),
    ("https://weibo.com/u/1669879400", "weibo", ["weibo mobile api"]),
    ("https://www.bilibili.com/video/BV1atse6EEfx/", "bilibili", ["bilibili api"]),
    ("https://www.bilibili.com/video/av170001", "bilibili", ["bilibili api"]),
    ("https://news.ycombinator.com/item?id=1", "hacker news", ["algolia hn api", "hacker news itself"]),
    ("https://cameronrwolfe.substack.com/p/ai-agents", "substack", ["substack post api", "substack itself"]),
    ("https://github.com/astral-sh/uv/issues/1", "github issue", ["github api", "github itself"]),
    ("https://github.com/astral-sh/uv/pull/1000", "github issue", ["github api", "github itself"]),
    ("https://github.com/astral-sh/uv", "github repository", ["github api", "github itself"]),
    ("https://github.com/astral-sh/uv/blob/main/README.md", "code file", ["raw file"]),
    ("https://mastodon.social/@Gargron/117668170666021230", "mastodon", ["mastodon api", "the page itself"]),
    ("https://mas.to/@Jgbird", "mastodon", ["mastodon api", "the page itself"]),
    ("https://mastodon.social/@Gargron@mastodon.social", "mastodon", ["mastodon api", "the page itself"]),
    ("https://medium.com/@karpathy/software-2-0-a64152b37c35", "medium", ["medium itself", "libMedium"]),
    ("https://stackoverflow.com/questions/231767/what-does", "stack exchange", ["stack exchange api"]),
    ("https://pubmed.ncbi.nlm.nih.gov/37870920/", "pubmed", ["ncbi e-utilities"]),
    ("https://pmc.ncbi.nlm.nih.gov/articles/PMC9909824/", "pmc", ["ncbi e-utilities (pmc jats)"]),
    ("https://www.ncbi.nlm.nih.gov/pmc/articles/PMC9909824/", "pmc", ["ncbi e-utilities (pmc jats)"]),
    ("https://pmc.ncbi.nlm.nih.gov/articles/PMC11224843/pdf/nihms-2003920.pdf", "pmc", ["ncbi e-utilities (pmc jats)"]),
    ("https://www.eurosurveillance.org/content/10.2807/1560-7917.ES.2020.25.3.2000045", "pub2web", ["pub2web full text"]),
    ("https://www.microbiologyresearch.org/content/journal/ijsem/10.1099/ijsem.0.006096", "pub2web",
     ["pub2web full text"]),
    ("https://www.annualreviews.org/content/journals/10.1146/annurev-virology-091919-104009", "pub2web",
     ["pub2web full text"]),
]


@pytest.mark.parametrize("url,name,labels", ROUTES)
def test_routes(url, name, labels):
    site = sites.match(url)
    assert site is not None and site.name == name, url
    assert [getattr(r, "label", None) or r.key for r in sites.applicable(site, url)] == labels


def test_no_route_for_plain_pages():
    assert sites.match("https://example.org/@someone/not-a-number") is None
    assert sites.match("https://example.org/plain/page") is None
    # a pub2web journal's table page, and brepols' doi links, are read as any publisher's page
    assert sites.match("https://www.eurosurveillance.org/content/table/10.2807/1560-7917.ES.2020.25.3.2000045.t1") is None
    assert sites.match("https://www.brepolsonline.net/doi/10.1484/J.VMS.5.142570") is None
    # ncbi's other pages
    assert sites.match("https://www.ncbi.nlm.nih.gov/books/NBK548700/") is None
    assert sites.match("https://pmc.ncbi.nlm.nih.gov/search/?term=erdafitinib") is None
    # /@ paths of the sites that own them do not fall to the mastodon route
    assert sites.match("https://www.youtube.com/@veritasium").name == "youtube"
    assert sites.match("https://www.tiktok.com/@scout2015").name == "tiktok"


def test_route_targets():
    parts = urlsplit("https://www.instagram.com/reels/DfAWxdIFmVB/")
    assert sites_instagram._instagram_embed(parts) == "https://www.instagram.com/reel/DfAWxdIFmVB/embed/captioned/"
    assert sites_instagram._threads_embed(urlsplit("https://www.threads.net/t/DaXyDxejejm/")) == "https://www.threads.com/t/DaXyDxejejm/embed"
    assert sites_x._x_status(urlsplit("https://x.com/i/status/20")) == ("", "20")
    assert sites_x._x_status(urlsplit("https://x.com/jack/statuses/20")) == ("jack", "20")
    assert sites_x._x_search(urlsplit("https://x.com/hashtag/KI")) == "#KI"
    assert sites_x._nitter_path(urlsplit("https://x.com/search?q=a%20b&f=live")) == "/search?f=tweets&q=a+b"
    assert sites_x._nitter_path(urlsplit("https://x.com/jack/status/20")) == "/jack/status/20"
    assert sites_linkedin._linkedin_job(urlsplit("https://www.linkedin.com/jobs/view/4493786404/")) == "4493786404"
    assert sites_weibo._weibo_status(urlsplit("https://m.weibo.cn/status/RsTC0eJGa")) == "RsTC0eJGa"
    assert sites_weibo._weibo_user(urlsplit("https://m.weibo.cn/profile/1669879400")) == "1669879400"
    assert sites_hn._hn_item(urlsplit("https://news.ycombinator.com/item?id=42")) == "42"
    assert sites_telegram._telegram_channel(urlsplit("https://t.me/share")) is None


# -- the syndication token ------------------------------------------------------------

def test_syndication_token_known_ids():
    # computed by node (v8) with twitter's own expression on 2026-11-24:
    # ((id / 1e15) * Math.PI).toString(36).replace(/(0+|\.)/g, '')
    assert sites_x.syndication_token("20") == "6dq1a2xwd93"
    assert sites_x.syndication_token("1585341984679469056") == "3uchycv2wqc"
    assert sites_x.syndication_token("2041171245027541434") == "4y4j11tx4k"
    assert sites_x.syndication_token("1") == "bhi2ay3f28n"
    assert sites_x.syndication_token("999999999999999999") == "2f9lc2ug9mm"


@pytest.mark.parametrize("value,radix,expected", [
    (0.1, 36, "0.3lllllllllm"), (1 / 3, 36, "0.c"), (123.456, 36, "3f.gez4w97ry"), (2 ** 60, 36, "8rc4kbdvss00"),
    (255.5, 16, "ff.8"), (0.5, 2, "0.1"), (1e21, 36, "5v1j4f4ds7c000"), (-7.25, 36, "-7.9"),
    (0.000001, 36, "0.0001ogs5wo29m8"), (35, 36, "z"), (1797693.1348623156, 36, "12j3x.4us4wif"),
])
def test_to_radix_matches_javascript(value, radix, expected):
    # (value).toString(radix) in node, 2026-11-24
    assert sites_x._to_radix(float(value), radix) == expected


# -- reddit -------------------------------------------------------------------------------

REDDIT_CHECK = """<!DOCTYPE html><html><head><title>Reddit</title><script nonce="x">
document.addEventListener("DOMContentLoaded",async function(){var e=document.forms[0],n=(e.onsubmit=function(t){return!0},
await(async e=>e+e)("88104599fc177c32"));e.elements.namedItem("solution").value=n,e.requestSubmit()},{once:!0});
</script></head><body><main></main>
<form hidden method="GET" action="/r/x/comments/abc/a_title/">
<input type="hidden" name="solution" /><input type="hidden" name="js_challenge" value="1"/>
<input type="hidden" name="jsc_token" value="tok"/><input type="hidden" name="jsc_orig_r" value=""/></form></body></html>"""


REDDIT_POST = """<html><head><title>Reddit - The heart of the internet</title></head><body>
<shreddit-post id="t3_abc" post-title="A title" author="alice" score="10" comment-count="120"
  created-timestamp="2026-11-24T18:16:46.780000+0000" subreddit-prefixed-name="r/x"
  permalink="/r/x/comments/abc/a_title/" content-href="https://example.org/a">
  <div slot="text-body"><div id="t3_abc-post-rtjson-content"><p>Body text.</p></div><button>Read more</button></div>
</shreddit-post>
<shreddit-comment-tree-stats total-comments="120" sort="QA"></shreddit-comment-tree-stats>
<shreddit-comment thingid="t1_c1" author="dave" score="5" depth="0">
  <div slot="comment"><div id="t1_c1-comment-rtjson-content"><p>First comment.</p></div></div>
  <shreddit-comment thingid="t1_c2" author="carol" score="2" depth="1">
    <div slot="comment"><div id="t1_c2-comment-rtjson-content"><p>A reply.</p></div></div>
  </shreddit-comment>
  <faceplate-partial loading="action" method="post" src="/svc/shreddit/more-comments/x/t3_abc?startingDepth=2"></faceplate-partial>
</shreddit-comment>
<shreddit-comment thingid="t1_c9" author="[deleted]" score="1" depth="0"></shreddit-comment>
<faceplate-partial id="top-level-more-comments-partial" loading="lazy" method="post"
  src="/svc/shreddit/more-comments/x/t3_abc?top-level=1&amp;comments-remaining=1">
  <input type="hidden" name="cursor" value="CUR"></faceplate-partial>
</body></html>"""


REDDIT_MORE = """<shreddit-comment thingid="t1_c3" author="dave" score="1" depth="0">
<div id="t1_c3-comment-rtjson-content"><p>A later comment.</p></div></shreddit-comment>"""


def _reddit_fragment(author, cursor):
    """a "more comments" fragment of the shape reddit served on 2026-11-28:
    a comment with a loader of its replies, then the "View more comments"
    button for the next top-level comments, whose form is `cursor`."""
    return f"""<shreddit-comment thingid="t1_{author}" author="{author}" score="3" depth="0">
<div id="t1_{author}-comment-rtjson-content"><p>A comment by {author}.</p></div>
<faceplate-partial loading="action" method="post" slot="children"
  src="/svc/shreddit/more-comments/x/t3_abc?startingDepth=1&amp;commentParentPositions=4">
  <input type="hidden" name="cursor" value="replies"></faceplate-partial></shreddit-comment>
<faceplate-partial class="more-comments-partial" loading="action" tabindex="0" method="post"
  src="/svc/shreddit/more-comments/x/t3_abc?top-level=1&amp;rootCommentOffset=4&amp;commentPositionOffset=5">
  <input type="hidden" name="cursor" value="{cursor}">
  <button type="button"><span>View more comments</span></button></faceplate-partial>"""


REDDIT_WALL = "<html><head><title>Reddit - Prove your humanity</title></head><body><h1>Prove your humanity</h1></body></html>"


REDDIT_LISTING = """<html><head><title>Reddit - The heart of the internet</title></head><body>
<shreddit-post post-title="Post one" permalink="/r/x/comments/p1/one/" subreddit-prefixed-name="r/x" author="a"
  score="3" comment-count="1" created-timestamp="2026-11-20T00:00:00.000000+0000"></shreddit-post>
<shreddit-profile-comment href="/user/a/comments/p2/comment/c2/?context=3">
  <a aria-label="Thread for a's comment on Some thread" href="/user/a/comments/p2/comment/c2/?context=3"></a>
  <faceplate-timeago ts="2026-11-21T10:00:00.000Z"></faceplate-timeago>
  <div class="md"><p>What a commenter said.</p></div></shreddit-profile-comment>
<faceplate-partial loading="programmatic" method="GET" src="/svc/shreddit/community-more-posts/hot/?after=x&amp;name=x"></faceplate-partial>
</body></html>"""


def test_reddit_check_and_answer():
    assert sites_reddit.reddit_check(REDDIT_CHECK)
    assert not sites_reddit.reddit_check(REDDIT_POST)
    action, fields = sites_reddit.reddit_answer(REDDIT_CHECK)
    assert action == "/r/x/comments/abc/a_title/"
    assert dict(fields) == {"solution": "88104599fc177c32" * 2, "js_challenge": "1", "jsc_token": "tok", "jsc_orig_r": ""}
    # a check of another shape is not answered blind
    with pytest.raises(ValueError):
        sites_reddit.reddit_answer(REDDIT_CHECK.replace("e=>e+e", "e=>e.split('').reverse().join('')"))


def test_reddit_thread_and_loader():
    post, comments, deeper = sites_reddit.reddit_thread(REDDIT_POST)
    assert post["title"] == "A title" and post["subreddit"] == "x" and post["date"] == "2026-11-24"
    assert post["selftext"] == "Body text.\nlink: https://example.org/a" and post["sort"] == "QA"
    assert [(d, c["author"], c["body"]) for d, c in comments] == [
        (0, "dave", "First comment."), (1, "carol", "A reply."), (0, "[deleted]", "[deleted]")]
    assert deeper == 1
    assert sites_reddit.reddit_more(REDDIT_POST) == (
        "POST", "/svc/shreddit/more-comments/x/t3_abc?top-level=1&comments-remaining=1", {"cursor": "CUR"})
    assert sites_reddit.reddit_more(REDDIT_MORE) is None
    text = sites_reddit._reddit_text(post, comments)
    assert "r/x · u/alice · score 10 · 120 comments · 2026-11-24" in text and "  - u/carol (2): A reply." in text


def test_reddit_fragment_ends_with_the_next_comments_button():
    # a fragment loads its next comments from a "View more comments" button
    # where the post page has a lazy partial: the button was not found, and
    # it was counted as a comment with more replies
    fragment = _reddit_fragment("erin", "NEXT")
    assert sites_reddit.reddit_more(fragment) == (
        "POST", "/svc/shreddit/more-comments/x/t3_abc?top-level=1&rootCommentOffset=4&commentPositionOffset=5",
        {"cursor": "NEXT"})
    _, comments, deeper = sites_reddit.reddit_thread(fragment)
    assert [(d, c["author"], c["body"]) for d, c in comments] == [(0, "erin", "A comment by erin.")]
    assert deeper == 1


def test_reddit_listing():
    items = sites_reddit.reddit_listing(REDDIT_LISTING)
    assert items[0]["url"] == "https://www.reddit.com/r/x/comments/p1/one/" and items[0]["score"] == "3"
    assert items[1]["title"] == "comment on 'Some thread': What a commenter said." and items[1]["date"] == "2026-11-21"
    assert sites_reddit.reddit_more_posts(REDDIT_LISTING) == "/svc/shreddit/community-more-posts/hot/?after=x&name=x"


def test_reddit_listing_wall_at_200_sets_partial_and_names_the_phrase():
    # reddit's wall page comes with http 200: the listing walk ended on it
    # without a note and kept partial=False (2026-11-28)
    http = _Http([
        (lambda m, u, kw: m == "GET" and "r/learnpython" in u, lambda m, u, kw: _Resp(u, REDDIT_LISTING)),
        (lambda m, u, kw: m == "GET" and "community-more-posts" in u, lambda m, u, kw: _Resp(u, REDDIT_WALL)),
    ])
    page = asyncio.run(sites_reddit.reddit_site(
        _rt(http), "https://www.reddit.com/r/learnpython/", "en"))
    assert page.partial
    assert any("the next posts could not be loaded (http 200, 'prove your humanity')" in n for n in page.notes)
    title = sites_reddit._reddit_listing_title(urlsplit("https://www.reddit.com/r/LocalLLaMA/top/?t=week"), "")
    assert title == "r/LocalLLaMA · top (week)"
    assert sites_reddit._reddit_listing_title(urlsplit("https://www.reddit.com/search/?q=curl"), "") == "reddit search: curl"


# -- a fake http for the flows ----------------------------------------------------------------------

class _Headers(dict):
    def get(self, key, default=None):
        return super().get(key.lower(), default)

    def get_list(self, key):
        value = self.get(key)
        return [value] if value else []


class _Resp:
    def __init__(self, url, body="", status=200, ctype="text/html; charset=utf-8"):
        self.url, self.status_code, self.text = url, status, body
        self.content = body.encode("utf-8")
        self.headers = _Headers({"content-type": ctype})

    def json(self):
        return json.loads(self.text)


class _Http:
    """answers requests from a list of (predicate, response maker), in order;
    every call is kept for the test to look at."""

    def __init__(self, answers, cookies=()):
        self.answers, self.calls = list(answers), []
        self.jar = [SimpleNamespace(name=n, domain=d, value=v) for n, d, v in cookies]

    async def request(self, name, method, url, **kw):
        self.calls.append((method, url, kw))
        for i, (pred, make) in enumerate(self.answers):
            if pred(method, url, kw):
                self.answers.pop(i)
                return make(method, url, kw)
        raise AssertionError(f"unexpected request {method} {url}")

    async def has_cookie(self, name, cookie, domain=None):
        return True

    def session(self, name):
        return SimpleNamespace(cookies=SimpleNamespace(jar=self.jar))

    async def navigate(self, name, url, **kw):
        self.calls.append(("NAVIGATE", url, kw))
        for i, (pred, make) in enumerate(self.answers):
            if pred("GET", url, kw):
                self.answers.pop(i)
                resp = make("GET", url, kw)
                return resp, resp.content, ""
        raise AssertionError(f"unexpected navigation {url}")


def _rt(http):
    return SimpleNamespace(http=http, config=SimpleNamespace(FETCH_MAX_BYTES=1_000_000))


def test_reddit_route_answers_the_check_and_loads_more_comments():
    url = "https://old.reddit.com/r/x/comments/abc/a_title/?sort=top"
    http = _Http([
        (lambda m, u, kw: m == "GET" and not kw.get("params"), lambda m, u, kw: _Resp(u, REDDIT_CHECK)),
        (lambda m, u, kw: m == "GET" and kw.get("params"), lambda m, u, kw: _Resp(u + "?solution=x", REDDIT_POST)),
        (lambda m, u, kw: m == "POST", lambda m, u, kw: _Resp(u, REDDIT_MORE, ctype="text/vnd.reddit.partial+html")),
    ], cookies=[("csrf_token", ".reddit.com", "csrf1")])
    page = asyncio.run(sites_reddit.reddit_site(_rt(http), url, "en"))
    first, answer, more = http.calls
    assert first[1] == "https://www.reddit.com/r/x/comments/abc/a_title/?sort=top"
    # the form's fields, then the page's own query, as reddit's script sends them
    assert answer[1] == "https://www.reddit.com/r/x/comments/abc/a_title/"
    assert answer[2]["params"] == [("solution", "88104599fc177c32" * 2), ("js_challenge", "1"), ("jsc_token", "tok"),
                                   ("jsc_orig_r", ""), ("sort", "top")]
    assert answer[2]["spaced"] is False
    assert more[2]["data"] == {"cursor": "CUR", "csrf_token": "csrf1"}
    assert "after answering its javascript check" in page.notes[0]
    assert "u/dave (1): A later comment." in page.text and page.via == first[1]
    assert not page.partial


def test_reddit_route_tries_again_after_the_captcha_page_and_then_says_so():
    calls = []

    def wall(m, u, kw):
        calls.append(u)
        return _Resp(u, REDDIT_WALL)

    http = _Http([(lambda m, u, kw: True, wall), (lambda m, u, kw: True, wall)])
    with pytest.raises(sites.ApiError) as e:
        asyncio.run(sites_reddit.reddit_site(_rt(http), "https://www.reddit.com/r/x/", "en"))
    assert len(calls) == 2 and "prove your humanity" in str(e.value) and e.value.status == 403


def test_reddit_route_follows_the_view_more_comments_button_up_to_the_cap(monkeypatch):
    # the walk stopped after the first fragment, and said nothing: a fragment
    # ends with a "View more comments" button where the post page has a lazy
    # loader (2026-11-28)
    monkeypatch.setattr(sites_reddit, "REDDIT_MORE_PAGES", 2)
    http = _Http([
        (lambda m, u, kw: m == "GET", lambda m, u, kw: _Resp(u, REDDIT_POST)),
        (lambda m, u, kw: m == "POST" and kw["data"]["cursor"] == "CUR",
         lambda m, u, kw: _Resp(u, _reddit_fragment("erin", "NEXT"))),
        (lambda m, u, kw: m == "POST" and kw["data"]["cursor"] == "NEXT",
         lambda m, u, kw: _Resp(u, _reddit_fragment("frank", "LAST"))),
    ], cookies=[("csrf_token", ".reddit.com", "csrf1")])
    page = asyncio.run(sites_reddit.reddit_site(_rt(http), "https://www.reddit.com/r/x/comments/abc/a_title/", "en"))
    assert [(u, kw["data"]) for m, u, kw in http.calls if m == "POST"] == [
        ("https://www.reddit.com/svc/shreddit/more-comments/x/t3_abc?top-level=1&comments-remaining=1",
         {"cursor": "CUR", "csrf_token": "csrf1"}),
        ("https://www.reddit.com/svc/shreddit/more-comments/x/t3_abc?top-level=1&rootCommentOffset=4&commentPositionOffset=5",
         {"cursor": "NEXT", "csrf_token": "csrf1"})]
    assert "\n- u/erin (3): A comment by erin.\n- u/frank (3): A comment by frank." in page.text
    assert page.notes == [
        "read from reddit itself",
        "5 of 120 comments, sorted by Q&A; reddit has more on further pages; the read stops after 2 of them "
        "(?sort=top, new or old in the url reads another order)",
        "3 comments have more replies than shown (reddit loads those on a click)"]
    assert not page.partial


@pytest.mark.parametrize("button, named", [
    ('<faceplate-partial loading="action" method="get" src="/svc/shreddit/more-comments/x/t3_abc?top-level=1&amp;page=2">'
     '<input type="hidden" name="cursor" value="NEXT"></faceplate-partial>',
     "GET /svc/shreddit/more-comments/x/t3_abc?top-level=1&page=2, fields: cursor"),
    ('<faceplate-partial loading="action" method="post" src="/svc/shreddit/comment-page/x/t3_abc?top-level=1">'
     '<input type="hidden" name="cursor" value="NEXT"></faceplate-partial>',
     "POST /svc/shreddit/comment-page/x/t3_abc?top-level=1, fields: cursor"),
    ('<faceplate-partial loading="action" method="post" src="/svc/shreddit/more-comments/x/t3_abc?top-level=1&amp;after=c3">'
     '<input type="hidden" name="after" value="c3"></faceplate-partial>',
     "POST /svc/shreddit/more-comments/x/t3_abc?top-level=1&after=c3, fields: after"),
])
def test_reddit_route_names_a_comments_loader_it_does_not_know(button, named):
    # a loader of another form is not sent blind, and the stop is said
    http = _Http([
        (lambda m, u, kw: m == "GET", lambda m, u, kw: _Resp(u, REDDIT_POST.replace('sort="QA"', 'sort="CONFIDENCE"'))),
        (lambda m, u, kw: m == "POST", lambda m, u, kw: _Resp(u, REDDIT_MORE + button)),
    ])
    page = asyncio.run(sites_reddit.reddit_site(_rt(http), "https://www.reddit.com/r/x/comments/abc/a_title/", "en"))
    assert [m for m, u, kw in http.calls] == ["GET", "POST"]
    assert page.notes[1] == ("4 of 120 comments, sorted by best; reddit has more behind a loader this reader does not "
                             f"know ({named}), not followed")


@pytest.mark.parametrize("body, status, said", [
    ("busy", 503, "the next comments could not be loaded (http 503)"),
    # reddit's wall comes with http 200: the walk ended on it, or on an empty
    # answer, as on the thread's last page, and said nothing
    (REDDIT_WALL, 200, "the next comments could not be loaded (http 200, 'prove your humanity')"),
    ("", 200, "the next comments could not be loaded (http 200, no comments in the answer)"),
])
def test_reddit_route_says_when_the_next_comments_fail(body, status, said):
    http = _Http([(lambda m, u, kw: m == "GET", lambda m, u, kw: _Resp(u, REDDIT_POST)),
                  (lambda m, u, kw: m == "POST", lambda m, u, kw: _Resp(u, body, status=status))])
    page = asyncio.run(sites_reddit.reddit_site(_rt(http), "https://www.reddit.com/r/x/comments/abc/a_title/", "en"))
    assert page.partial
    assert page.notes[1:3] == [said, "3 of 120 comments, sorted by Q&A; reddit has more on further pages"]


@pytest.mark.parametrize("post_page, counted", [
    # a post page without the comment tree's stats has no order to name
    (REDDIT_POST.replace('<shreddit-comment-tree-stats total-comments="120" sort="QA"></shreddit-comment-tree-stats>', ""),
     "3 of 120 comments; reddit has more on further pages"),
    # an order reddit's menu has no name for is shown as its name in lowercase
    (REDDIT_POST.replace('sort="QA"', 'sort="NEW"'),
     "3 of 120 comments, sorted by new; reddit has more on further pages"),
])
def test_reddit_route_names_the_order_of_the_comments_when_the_page_has_one(post_page, counted):
    http = _Http([(lambda m, u, kw: m == "GET", lambda m, u, kw: _Resp(u, post_page)),
                  (lambda m, u, kw: m == "POST", lambda m, u, kw: _Resp(u, "busy", status=503))])
    page = asyncio.run(sites_reddit.reddit_site(_rt(http), "https://www.reddit.com/r/x/comments/abc/a_title/", "en"))
    assert page.notes[2] == counted


# -- x ---------------------------------------------------------------------------------------------

def _status(sid, text, likes=1, user="jack", ts=1666809958, **kw):
    return {"type": "status", "id": sid, "text": text, "likes": likes, "replies": 2, "reposts": 3, "quotes": 0,
            "created_at": "Wed Oct 26 18:45:58 +0000 2022", "created_timestamp": ts,
            "author": {"name": user.title(), "screen_name": user}, "url": f"https://x.com/{user}/status/{sid}", **kw}


def test_x_conversation_text():
    data = {"code": 200, "status": _status("2", "second", media={"all": [{"type": "photo", "altText": "a cat"}]},
                                           community_note={"text": "context"}),
            "thread": [_status("1", "first", ts=1), _status("2", "second", ts=2)],
            "replies": [_status("9", "a reply", likes=7, user="dave")]}
    text, title, author, date = sites_x.x_conversation_text(data)
    assert text.index("first") < text.index("▶ the post asked for:") < text.index("second")
    assert "[photo: a cat]" in text and "community note: context" in text
    assert "- @dave (7 likes, 2022-10-26): a reply" in text
    assert (title, author) == ("Jack on x", "jack")
    with pytest.raises(sites.ApiError):
        sites_x.x_conversation_text({"code": 404, "status": {"type": "tombstone", "reason": "deleted"}})


def test_x_syndication_text():
    data = {"__typename": "Tweet", "text": "hello world https://t.co/x", "display_text_range": [0, 11],
            "user": {"name": "A", "screen_name": "a"}, "created_at": "2022-10-26T18:45:58.000Z",
            "favorite_count": 3, "conversation_count": 1, "mediaDetails": [{"type": "photo", "ext_alt_text": "alt"}]}
    text, title, author, date = sites_x.x_syndication_text(data)
    assert text.splitlines()[1] == "hello world" and "[photo: alt]" in text and date == "2022-10-26"
    with pytest.raises(sites.ApiError):
        sites_x.x_syndication_text({"__typename": "TweetTombstone"})


def test_x_profile_falls_back_to_v1_when_v2_says_404():
    v1 = {"code": 200, "user": {"name": "jack", "screen_name": "jack", "followers": 5, "tweets": 9}}
    tl = {"code": 200, "results": [_status("7", "a repost", user="emcross")]}
    http = _Http([
        (lambda m, u, kw: u.endswith("/2/profile/jack"),
         lambda m, u, kw: _Resp(u, '{"code":404,"message":"User not found"}', 404, "application/json")),
        (lambda m, u, kw: u.endswith("/jack"), lambda m, u, kw: _Resp(u, json.dumps(v1), ctype="application/json")),
        (lambda m, u, kw: u.endswith("/statuses"), lambda m, u, kw: _Resp(u, json.dumps(tl), ctype="application/json")),
    ])
    page = asyncio.run(sites_x.x_fxtwitter_profile(_rt(http), "https://x.com/jack", "en"))
    assert "posts 9" in page.text and "repost of @emcross: a repost" in page.text and not page.partial


# -- instagram, threads, tiktok, youtube --------------------------------------------------------------

def _scripts(*objs):
    return "".join(f'<script type="application/json" data-sjs>{json.dumps(o)}</script>' for o in objs)


INSTAGRAM_POST = "<html><head></head><body>" + _scripts({"require": [["x", {"__bbox": {"result": {"data": {
    "xig_polaris_media": {"code": "ABCDE", "taken_at": 1795000000, "like_count": 12, "comment_count": 2,
                          "caption": {"text": "A caption"}, "user": {"username": "nat", "full_name": "Nat"},
                          "location": {"name": "Berlin"}, "accessibility_caption": "Photo of a cat",
                          "comments_connection": {"edges": [{"node": {"text": "nice", "created_at": 1795000100,
                                                                      "user": {"username": "x"}, "comment_like_count": 1}}]}}}}}}]]}) \
    + "</body></html>"


INSTAGRAM_PROFILE = '<html><head><meta property="og:description" content="1M Followers, 2 Following, 30 Posts"></head><body>' \
    + _scripts({"a": {"xig_user_by_username": {"username": "nat", "full_name": "Nat", "biography": "bio here",
                                               "follower_count": 1000, "following_count": 2, "is_verified": True}}},
               {"edges": [{"node": {"code": "P1", "caption": {"text": "first post"}, "user": {"username": "nat"},
                                    "accessibility_caption": "Photo by Nat on November 17, 2026.",
                                    "product_type": "carousel_container"}}]}) + "</body></html>"


def test_instagram_post_and_profile():
    title, text, author, date = sites_instagram.meta_post(INSTAGRAM_POST, "ABCDE")
    assert text.splitlines()[0] == "@nat (Nat) · 2026-11-18 · 12 likes · 2 comments · Berlin"
    assert "A caption" in text and "[image: Photo of a cat]" in text and "- @x (2026-11-18): nice" in text
    assert (title, author, date) == ("Nat on instagram", "nat", "2026-11-18")
    assert sites_instagram.meta_post(INSTAGRAM_POST, "OTHER") is None
    title, text = sites_instagram.instagram_profile(INSTAGRAM_PROFILE, "nat")
    assert "Nat (@nat) · verified" in text and "followers 1,000 · following 2" in text and "bio here" in text
    assert "- November 17, 2026 https://www.instagram.com/p/P1/ first post" in text
    assert sites_instagram.instagram_profile("<html></html>", "nat") is None


def test_threads_profile():
    html = '<html><head><meta property="og:title" content="Zuck (@zuck) on Threads">' \
           '<meta property="og:description" content="5.8M Followers"></head><body>' + _scripts(
               {"x": [{"code": "T1", "caption": {"text": "a thread"}, "taken_at": 1795500007, "like_count": 7,
                       "user": {"username": "zuck"}, "text_post_app_info": {"direct_reply_count": 3}}]}) + "</body></html>"
    title, text = sites_instagram.threads_profile(html, "zuck")
    assert "5.8M Followers" in text
    assert "- 2026-11-24 a thread (7 likes, 3 replies) https://www.threads.com/@zuck/post/T1" in text


def _tiktok(scope):
    return f'<script id="__UNIVERSAL_DATA_FOR_REHYDRATION__" type="application/json">{json.dumps({"__DEFAULT_SCOPE__": scope})}</script>'


def test_tiktok_video_profile_and_gone():
    video = {"webapp.video-detail": {"statusCode": 0, "itemInfo": {"itemStruct": {
        "desc": "cats #pets", "createTime": "1564234358", "author": {"uniqueId": "scout", "nickname": "Scout"},
        "stats": {"playCount": 10, "diggCount": 2, "commentCount": 1, "shareCount": 0, "collectCount": "3"},
        "music": {"title": "original sound", "authorName": "tiff"}, "video": {"duration": 10}}}}}
    title, text, author, date = sites_tiktok.tiktok_text(sites.tiktok_scope(_tiktok(video)))
    assert "Scout (@scout) · 2019-07-27 · 10 plays · 2 likes" in text and "cats #pets" in text and author == "scout"
    profile = {"webapp.user-detail": {"statusCode": 0, "userInfo": {"user": {"uniqueId": "scout", "nickname": "Scout",
                                                                            "signature": "pets"},
                                                                   "stats": {"followerCount": 9000000}}}}
    assert "followers 9,000,000" in sites_tiktok.tiktok_text(sites.tiktok_scope(_tiktok(profile)))[1]
    with pytest.raises(sites.ApiError):
        sites_tiktok.tiktok_text(sites.tiktok_scope(_tiktok({"webapp.video-detail": {"statusCode": 10204, "statusMsg": "gone"}})))
    with pytest.raises(sites.ApiError):
        sites_tiktok.tiktok_text({})


def _tiktok_captioned(tracks, spoken="deu-DE"):
    video = {"webapp.video-detail": {"statusCode": 0, "itemInfo": {"itemStruct": {
        "desc": "brot", "createTime": "1757860892", "author": {"uniqueId": "alice", "nickname": "Alice"},
        "video": {"duration": 97, "subtitleInfos": tracks,
                  "claInfo": {"originalLanguageInfo": {"language": spoken, "languageCode": "de"}}}}}}}
    return _tiktok(video)


_CDN = "https://v16-webapp.tiktokcdn-eu.com/"
_VTT = ("WEBVTT\n\n00:00:00.021 --> 00:00:01.581\nich habe sehr schlechte Nachrichten\n\n"
        "00:00:31.000 --> 00:00:32.000\nzweite\nZeile\n")


def _tiktok_http(html, vtt_answer):
    return _Http([(lambda m, u, kw: u.startswith("https://www.tiktok.com/"), lambda m, u, kw: _answer(u, html, ctype="text/html")),
                  (lambda m, u, kw: u.startswith(_CDN), vtt_answer)])


def test_tiktok_video_reads_the_captions_in_its_spoken_language():
    html = _tiktok_captioned([{"LanguageCodeName": "eng-US", "Url": _CDN + "en"}, {"LanguageCodeName": "deu-DE", "Url": _CDN + "de"}])
    english = "WEBVTT\n\n00:00.000 --> 00:01.000\nenglish\n"
    http = _tiktok_http(html, lambda m, u, kw: _answer(u, _VTT if u.endswith("/de") else english, ctype="text/plain"))
    page = asyncio.run(sites_tiktok.tiktok_page(_rt(http), "https://www.tiktok.com/@alice/video/1", "en"))
    assert page.text.endswith("transcript (deu-DE, tiktok's own captions):\n"
                              "[0:00] ich habe sehr schlechte Nachrichten\n[0:31] zweite Zeile")
    assert "english" not in page.text


def test_tiktok_video_without_readable_captions_says_why():
    track = [{"LanguageCodeName": "deu-DE", "Url": _CDN + "de"}]
    http = _tiktok_http(_tiktok_captioned(track), lambda m, u, kw: _answer(u, "<html>denied</html>", ctype="text/html"))
    page = asyncio.run(sites_tiktok.tiktok_page(_rt(http), "https://www.tiktok.com/@alice/video/1", "en"))
    assert "transcript" not in page.text and "the deu-DE transcript could not be read (not webvtt:" in " ".join(page.notes)
    page = asyncio.run(sites_tiktok.tiktok_page(_rt(_tiktok_http(_tiktok_captioned([]), _refuse)),
                                                "https://www.tiktok.com/@alice/video/1", "en"))
    assert "the video has no captions on tiktok: no transcript" in page.notes


def test_vtt_transcript_reads_hours_short_stamps_and_settings():
    vtt = ("\ufeffWEBVTT\n\n1\n00:05.000 --> 00:06.000 align:start\nearly\n\n"
           "01:00:02.500 --> 01:00:04.000\nlate\n")
    assert sites_tiktok.vtt_transcript(vtt) == "[0:05] early\n[60:02] late"
    # entities and cue tags are the cue's markup, not its words
    tagged = "WEBVTT\n\n00:01.000 --> 00:02.000\n<v Bob><c.yellow>Tom &amp; Jerry</c></v>\n"
    assert sites_tiktok.vtt_transcript(tagged) == "[0:01] Tom & Jerry"
    with pytest.raises(ValueError, match="not webvtt"):
        sites_tiktok.vtt_transcript("{}")


def test_youtube_listing():
    data = {"metadata": {"channelMetadataRenderer": {"title": "Chan", "description": "About chan"}},
            "header": {"pageHeaderRenderer": {"content": {"metadataRows": [{"metadataParts": [
                {"text": {"content": "@chan"}}, {"text": {"content": "1M subscribers"}}]}]}}},
            "contents": {"tabs": [{"items": [{"lockupViewModel": {
                "contentId": "abcdefghijk", "contentType": "LOCKUP_CONTENT_TYPE_VIDEO",
                "metadata": {"lockupMetadataViewModel": {"title": {"content": "A video"}, "metadata": {
                    "contentMetadataViewModel": {"metadataRows": [{"metadataParts": [
                        {"text": {"content": "1.2M views"}}, {"text": {"content": "2 days ago"}}]}]}}}},
                "contentImage": {"thumbnailViewModel": {"overlays": [{"thumbnailBadgeViewModel": {"text": "10:01"}}]}}}},
                {"videoRenderer": {"videoId": "zyxwvutsrqp", "title": {"runs": [{"text": "Old video"}]},
                                   "viewCountText": {"simpleText": "5 views"}}}]}]}}
    html = f"<script>var ytInitialData = {json.dumps(data)};</script>"
    title, text = sites_youtube.youtube_listing(html)
    assert title == "Chan" and "@chan · 1M subscribers" in text and "About chan" in text
    assert "- A video (10:01 · 1.2M views · 2 days ago) https://www.youtube.com/watch?v=abcdefghijk" in text
    assert "- Old video (5 views) https://www.youtube.com/watch?v=zyxwvutsrqp" in text
    assert sites_youtube.youtube_listing("<html>consent</html>") is None


def test_pick_track_prefers_the_language_then_the_spoken_one_by_a_person():
    tracks = [{"languageCode": "en"}, {"languageCode": "en", "kind": "asr"}, {"languageCode": "de-DE"}]
    assert sites._pick_track(tracks, "de")["languageCode"] == "de-DE"
    # no french track: the english one a person wrote, not the machine's
    assert sites._pick_track(tracks, "fr") == {"languageCode": "en"}
    assert sites._pick_track([{"languageCode": "ja", "kind": "asr"}], "fr")["languageCode"] == "ja"
    assert sites._pick_track([{"languageCode": "ko"}], "fr")["languageCode"] == "ko"


# -- linkedin, quora, imdb, pinterest ---------------------------------------------------------------

LINKEDIN_JOB = """<section class="top-card-layout"><h2 class="top-card-layout__title">Python Developer</h2>
<a class="topcard__org-name-link">Acme GmbH</a><span class="topcard__flavor topcard__flavor--bullet">Berlin, Germany</span>
<span class="posted-time-ago__text">1 day ago</span><figcaption class="num-applicants__caption">31 applicants</figcaption>
</section><ul><li class="description__job-criteria-item"><h3>Employment type</h3><span>Full-time</span></li></ul>
<div class="show-more-less-html__markup"><p>We build things.</p><ul><li>Python</li></ul></div>"""


LINKEDIN_CARDS = """<li><div class="base-card base-search-card" data-entity-urn="urn:li:jobPosting:1">
<a class="base-card__full-link" href="https://de.linkedin.com/jobs/view/python-dev-1?refId=x">Python Dev</a>
<h3 class="base-search-card__title">Python Dev</h3><h4 class="base-search-card__subtitle"> Acme </h4>
<span class="job-search-card__location">Berlin</span><time datetime="2026-11-23">1 day ago</time></div></li>"""


def test_linkedin_job_and_cards():
    title, text = sites_linkedin.linkedin_job_text(LINKEDIN_JOB)
    assert title == "Python Developer"
    assert "Acme GmbH · Berlin, Germany · 1 day ago · 31 applicants" in text and "Employment type: Full-time" in text
    assert "We build things." in text
    assert sites_linkedin.linkedin_job_text("<html></html>") == ("", "")
    assert sites_linkedin.linkedin_job_cards(LINKEDIN_CARDS) == [
        ("Python Dev", "Acme", "Berlin", "2026-11-23", "", "https://de.linkedin.com/jobs/view/python-dev-1")]


def _rich(text):
    return json.dumps({"sections": [{"spans": [{"text": text, "modifiers": {}}], "type": "plain", "indent": 0}]})


def test_quora_answers_keep_this_question_only():
    def answer(aid, slug, text):
        return {"answer": {"__typename": "Answer", "aid": aid, "content": _rich(text), "permaUrl": f"/{slug}/answer/Ann",
                           "numUpvotes": 3, "numViews": 10, "creationTime": 1600000000000000, "isDeleted": False,
                           "author": {"names": [{"givenName": "Ann", "familyName": "B"}]}}}
    data = {"data": {"question": {"__typename": "Question", "title": _rich("How to learn?"), "slug": "How-to-learn",
                                  "answers": {"edges": [{"node": answer(1, "How-to-learn", "Practice.")},
                                                        {"node": answer(2, "Other-question", "Elsewhere.")}]}}}}
    html = "<script>window.ansFrontendGlobals.data.inlineQueryResults.results['k'].push(" \
           + json.dumps(json.dumps(data)) + ");</script>"
    question, answers = sites_quora.quora_answers(html, "How-to-learn")
    assert question == "How to learn?"
    assert [(a["author"], a["text"], a["date"]) for a in answers] == [("Ann B", "Practice.", "2020-09-13")]


def test_imdb_title_and_name_text():
    title = {"titleText": {"text": "Film"}, "originalTitleText": {"text": "Der Film"}, "titleType": {"text": "Movie"},
             "releaseYear": {"year": 1994}, "runtime": {"seconds": 8520}, "ratingsSummary": {"aggregateRating": 9.3, "voteCount": 10},
             "genres": {"genres": [{"text": "Drama"}]}, "plot": {"plotText": {"plainText": "A plot."}},
             "cast": {"edges": [{"node": {"name": {"nameText": {"text": "Tim"}}, "characters": [{"name": "Andy"}]}}]}}
    name, text = sites_imdb.imdb_title_text(title)
    assert name == "Film" and "Film (Der Film)" in text and "Movie · 1994 · 142 min · imdb 9.3/10 (10 votes)" in text
    assert "cast: Tim (Andy)" in text and text.endswith("A plot.")
    person = {"nameText": {"text": "Morgan"}, "primaryProfessions": [{"category": {"text": "Actor"}}],
              "knownFor": {"edges": [{"node": {"title": {"id": "tt1", "titleText": {"text": "Seven"}, "releaseYear": {"year": 1995}}}}]}}
    name, text = sites_imdb.imdb_name_text(person)
    assert name == "Morgan" and "- Seven (1995) https://www.imdb.com/title/tt1/" in text


def test_pinterest_urls():
    assert sites_pinterest._pinterest("https://www.pinterest.de/pin/123456789/")
    assert sites_pinterest._pinterest("https://in.pinterest.com/pin/9640586698921617/")
    assert not sites_pinterest._pinterest("https://www.pinterest.com/ersame3/sour-dough/")
    assert not sites_pinterest._pinterest("https://pinterest.evil.example/pin/123456789/")


def test_meta_reads_a_head_written_late():
    html = "<html><body>" + "x" * 400_000 + '<meta property="og:title" content="Late &amp; found"></body></html>'
    assert sites_common._meta(html, "og:title") == "Late & found"


# -- weibo, bilibili, mastodon, hacker news, github, bluesky ------------------------------------------

WEIBO_VISITOR = """<html><head><title>Sina Visitor System</title></head><body><script>
var request_id = "0123456789abcdef0123456789abcdef"; ufp.util.postData('x', 'cb=visitor_gray_callback&ver=20250916&request_id=')
</script></body></html>"""


def test_weibo_answers_the_visitor_system_once():
    status = {"ok": 1, "data": {"id": "5368869603512186", "text": "<span>hello</span> weibo", "created_at": "Tue Nov 24",
                                "user": {"screen_name": "dear"}, "reposts_count": 1, "comments_count": 2,
                                "attitudes_count": 3}}
    hot = {"ok": 1, "data": {"data": [{"text": "nice", "user": {"screen_name": "fan"}, "like_count": 5}]}}
    http = _Http([
        (lambda m, u, kw: m == "GET" and "statuses/show" in u,
         lambda m, u, kw: _Resp("https://visitor.passport.weibo.cn/visitor/visitor?entry=sinawap", WEIBO_VISITOR)),
        (lambda m, u, kw: m == "POST" and u == "https://visitor.passport.weibo.cn/visitor/genvisitor2",
         lambda m, u, kw: _Resp(u, 'window.visitor_gray_callback && visitor_gray_callback({"retcode":20000000,"msg":"succ"});')),
        (lambda m, u, kw: m == "GET" and "statuses/show" in u, lambda m, u, kw: _Resp(u, json.dumps(status), ctype="application/json")),
        (lambda m, u, kw: m == "GET" and "hotflow" in u, lambda m, u, kw: _Resp(u, json.dumps(hot), ctype="application/json")),
    ])
    page = asyncio.run(sites_weibo.weibo_page(_rt(http), "https://weibo.com/1669879400/RsTC0eJGa", "zh"))
    post = http.calls[1]
    assert post[2]["data"]["request_id"] == "0123456789abcdef0123456789abcdef" and post[2]["data"]["ver"] == "20250916"
    assert "hello weibo" in page.text and "- fan (5 likes): nice" in page.text


def test_bilibili_text():
    v = {"title": "A video", "owner": {"name": "up"}, "pubdate": 1795168800, "duration": 1266, "tname": "",
         "stat": {"view": 10, "like": 2}, "desc": "about it", "pages": [{"part": "p1"}]}
    replies = [{"member": {"uname": "fan"}, "like": 4, "content": {"message": "great"},
                "replies": [{"member": {"uname": "other"}, "content": {"message": "agreed"}}]}]
    text = sites_bilibili.bilibili_text(v, replies)
    assert text.splitlines()[1] == "up · 2026-11-20 · 21:06"
    assert "- fan (4 likes): great" in text and "  - other: agreed" in text


def test_mastodon_reads_only_through_vetted_navigation():
    status = {"id": "1234567", "created_at": "2026-11-23T10:00:00Z", "content": "<p>hello <b>fediverse</b></p>",
              "account": {"acct": "g", "display_name": "G"}, "replies_count": 1, "reblogs_count": 0, "favourites_count": 2,
              "media_attachments": [{"type": "image", "description": "a photo"}]}
    ctx = {"ancestors": [], "descendants": [{"account": {"acct": "r"}, "created_at": "2026-11-23", "content": "<p>re</p>"}]}
    http = _Http([
        (lambda m, u, kw: u.endswith("/statuses/1234567"),
         lambda m, u, kw: _Resp(u, json.dumps(status), ctype="application/json")),
        (lambda m, u, kw: u.endswith("/context"), lambda m, u, kw: _Resp(u, json.dumps(ctx), ctype="application/json")),
    ])
    page = asyncio.run(sites_mastodon.mastodon_page(_rt(http), "https://mastodon.example/@g/1234567", "en"))
    assert all(c[0] == "NAVIGATE" for c in http.calls)
    assert "hello fediverse" in page.text and "[image: a photo]" in page.text and "- @r (2026-11-23): re" in page.text


def test_vetted_json_turns_a_refusal_into_a_route_failure():
    class Refusing(_Http):
        async def navigate(self, name, url, **kw):
            raise net.UnsafeUrl(f"{url}: 127.0.0.1 is a loopback address")

    with pytest.raises(sites.ApiError) as e:
        asyncio.run(sites_common._vetted_json(_rt(Refusing([])), "http://localhost/api/v1/statuses/1", "en"))
    assert str(e.value).startswith("refused:")


def test_hn_text_threads_comments():
    item = {"id": 1, "title": "Y Combinator", "points": 57, "author": "pg", "created_at": "2006-10-09T18:21:51Z",
            "url": "http://ycombinator.com", "children": [
                {"author": "sama", "created_at": "2006-10-09", "text": "<p>first</p>", "children": [
                    {"author": "pg", "created_at": "2006-10-09", "text": "second", "children": []}]},
                {"author": None, "text": None, "children": []}]}
    text, count = sites_hn.hn_text(item)
    assert count == 2 and "- sama (2006-10-09): first" in text and "  - pg (2006-10-09): second" in text


def test_github_issue_text():
    issue = {"title": "Bug", "number": 7, "state": "closed", "user": {"login": "a"}, "created_at": "2023-10-05T00:00:00Z",
             "labels": [{"name": "bug"}], "comments": 1, "body": "it breaks", "pull_request": {"merged_at": "2023-10-06T00:00:00Z"}}
    text = sites_codehosts.github_issue_text(issue, [{"user": {"login": "b"}, "created_at": "2023-10-06", "body": "fixed\nnow"}])
    assert text.splitlines()[0] == "Bug (pull request #7)" and "merged 2023-10-06 · by @a" in text
    assert "- @b (2023-10-06): fixed\n    now" in text


def test_bluesky_profile_text():
    profile = {"handle": "a.bsky.social", "displayName": "A", "followersCount": 3, "description": "about"}
    feed = {"feed": [{"post": {"uri": "at://did:plc:x/app.bsky.feed.post/3abc", "author": {"handle": "b.bsky.social"},
                               "record": {"text": "boosted", "createdAt": "2026-11-23T00:00:00Z"}, "likeCount": 4},
                      "reason": {"$type": "app.bsky.feed.defs#reasonRepost"}}]}
    text = sites_bluesky.bluesky_profile_text(profile, feed)
    assert "A (@a.bsky.social)" in text
    assert "- 2026-11-23 repost of @b.bsky.social: boosted (4 likes, ? replies) https://bsky.app/profile/b.bsky.social/post/3abc" in text


def test_find_and_js_value():
    blob = {"a": [{"code": "x", "caption": 1}, {"b": {"code": "y", "caption": 2}}]}
    assert [d["code"] for d in sites_common._find(blob, lambda d: "caption" in d)] == ["x", "y"]
    assert sites_common._js_value('<script>var ytInitialData = {"a": [1, "};"]};</script>', "ytInitialData") == {"a": [1, "};"]}
    assert sites_common._js_value("<script>nothing</script>", "ytInitialData") is None


# -- api answers: refused hops, walls, rate limits, side requests ---------------------------------------

def _answer(url, body, status=200, ctype="application/json", **headers):
    resp = _Resp(url, body, status, ctype)
    resp.headers.update({k.replace("_", "-"): v for k, v in headers.items()})
    return resp


def _refuse(m, u, kw):
    raise net.UnsafeUrl(f"{u}: 127.0.0.1 is a loopback address; fetch reads the public web only")


CRATE = json.dumps({"crate": {"description": "a crate", "default_version": "1.0.0", "downloads": 5,
                              "updated_at": "2026-11-20T00:00:00Z"}})


def test_a_route_whose_request_is_refused_answers_refused():
    http = _Http([(lambda m, u, kw: True, _refuse)])
    with pytest.raises(sites.ApiError) as e:
        asyncio.run(sites_crates.crates_page(_rt(http), "https://crates.io/crates/serde", "en"))
    assert str(e.value).startswith("refused: https://crates.io/api/v1/crates/serde: 127.0.0.1 is a loopback")


def test_a_wall_in_front_of_an_api_is_named_as_one():
    html = "<html><head><title>Attention Required</title></head><body>one moment</body></html>"
    http = _Http([(lambda m, u, kw: True, lambda m, u, kw: _answer(u, html, 403, "text/html", cf_mitigated="challenge"))])
    with pytest.raises(sites.ApiError) as e:
        asyncio.run(sites._json(_rt(http), "https://api.example.com/v1/x"))
    assert str(e.value) == "blocked: by cloudflare's bot wall (http 403, 'cf-mitigated: challenge')"
    assert e.value.status == 403
    # and served with http 200
    page = "<html><head><title>Just a moment...</title></head><body></body></html>"
    http = _Http([(lambda m, u, kw: True, lambda m, u, kw: _answer(u, page, 200, "text/html"))])
    with pytest.raises(sites.ApiError) as e:
        asyncio.run(sites._json(_rt(http), "https://api.example.com/v1/x"))
    assert str(e.value) == "blocked: by a bot wall (http 200, 'just a moment')"


def test_githubs_rate_limit_is_a_429_with_its_wait():
    body = json.dumps({"message": "API rate limit exceeded for 192.0.2.1."})
    resp = _answer("https://api.github.com/repos/a/b/readme", body, 403, x_ratelimit_remaining="0",
                   x_ratelimit_reset=str(int(time.time()) + 120))
    e = sites_common._api_error(resp)
    assert e.status == 429 and str(e).startswith("http 403: API rate limit exceeded for 192.0.2.1.; retry in 1")
    assert int(str(e).rsplit("retry in ", 1)[1].rstrip("s")) in (119, 120)
    assert sites_common._may_pass(e)
    # a 403 with requests left is a refusal
    resp = _answer("https://api.github.com/repos/a/b", json.dumps({"message": "Forbidden"}), 403,
                   x_ratelimit_remaining="12")
    assert sites_common._api_error(resp).status == 403 and str(sites_common._api_error(resp)) == "http 403: Forbidden"


def test_a_rate_limit_reset_that_is_no_number_is_a_limit_without_a_wait():
    body = json.dumps({"message": "API rate limit exceeded"})
    for reset in ("²", "9" * 5000, "soon"):
        e = sites_common._api_error(_answer("https://api.github.com/repos/a/b", body, 403, x_ratelimit_remaining="0",
                                     x_ratelimit_reset=reset))
        assert e.status == 429 and str(e) == "http 403: API rate limit exceeded; worth a retry later"


def test_which_side_request_failures_may_pass():
    assert sites_common._may_pass(sites.ApiError("http 503", 503))
    assert sites_common._may_pass(sites.ApiError("http 429", 429))
    assert sites_common._may_pass(net.RequestException("curl: (28) timed out"))
    assert not sites_common._may_pass(sites.ApiError("http 403", 403))
    assert not sites_common._may_pass(sites.ApiError("http 404", 404))
    assert not sites_common._may_pass(sites.ApiError("refused: 127.0.0.1"))


@pytest.mark.parametrize("status,partial", [(403, False), (404, False), (503, True)])
def test_a_crate_whose_readme_fails_is_partial_only_when_that_may_pass(status, partial):
    http = _Http([
        (lambda m, u, kw: u.endswith("/serde"), lambda m, u, kw: _answer(u, CRATE)),
        (lambda m, u, kw: u.endswith("/readme"), lambda m, u, kw: _answer(u, json.dumps({"errors": []}), status)),
    ])
    page = asyncio.run(sites_crates.crates_page(_rt(http), "https://crates.io/crates/serde", "en"))
    assert page.partial is partial and f"no readme (http {status}" in page.notes[0]


def test_a_crate_with_its_readme():
    http = _Http([
        (lambda m, u, kw: u.endswith("/serde"), lambda m, u, kw: _answer(u, CRATE)),
        (lambda m, u, kw: u.endswith("/readme"),
         lambda m, u, kw: _answer(u, json.dumps({"url": "https://static.crates.io/readmes/serde/serde-1.0.0.html"}))),
        (lambda m, u, kw: u.startswith("https://static.crates.io/"),
         lambda m, u, kw: _answer(u, "<h1>serde</h1><p>a framework</p>", ctype="text/html")),
    ])
    page = asyncio.run(sites_crates.crates_page(_rt(http), "https://crates.io/crates/serde", "en"))
    assert "a framework" in page.text and not page.partial and page.title == "serde 1.0.0"


@pytest.mark.parametrize("playability,status", [("ERROR", 404), ("LOGIN_REQUIRED", 401), ("UNPLAYABLE", None)])
def test_youtube_playability_gives_the_status(playability, status):
    body = json.dumps({"playabilityStatus": {"status": playability, "reason": "This video is unavailable"}})
    http = _Http([(lambda m, u, kw: True, lambda m, u, kw: _answer(u, body))])
    with pytest.raises(sites.ApiError) as e:
        asyncio.run(sites_youtube.youtube_player(_rt(http), "https://www.youtube.com/watch?v=dQw4w9WgXcQ", "en"))
    assert e.value.status == status and str(e.value) == f"{playability}: This video is unavailable"


def _player(track_answer):
    body = json.dumps({"playabilityStatus": {"status": "OK"}, "videoDetails": {"title": "a video", "author": "alice"},
                       "captions": {"playerCaptionsTracklistRenderer": {"captionTracks": [
                           {"languageCode": "en", "baseUrl": "https://www.youtube.com/api/timedtext?v=x&fmt=srv3"}]}}})
    return _Http([(lambda m, u, kw: m == "POST", lambda m, u, kw: _answer(u, body)),
                  (lambda m, u, kw: "timedtext" in u, track_answer)])


def test_a_transcript_failure_makes_the_video_partial_only_when_it_may_pass():
    page = asyncio.run(sites_youtube.youtube_player(_rt(_player(_refuse)), "https://www.youtube.com/watch?v=x", "en"))
    assert not page.partial and "transcript could not be read (refused:" in " ".join(page.notes)
    busy = _player(lambda m, u, kw: _answer(u, "", 503, "text/plain"))
    page = asyncio.run(sites_youtube.youtube_player(_rt(busy), "https://www.youtube.com/watch?v=x", "en"))
    assert page.partial and "transcript could not be read (http 503; worth a retry later)" in " ".join(page.notes)


def test_redlib_asks_for_nsfw_posts_only_unfiltered():
    redlib = next(r for s in sites_table.SITES for r in s.routes if isinstance(r, sites_common.Frontend) and r.key == "redlib")
    assert redlib.unfiltered_cookies == (("show_nsfw", "on"),) and redlib.cookies == ()


# -- frontends: how long a failed instance rests ---------------------------------------------------------

@pytest.mark.parametrize("reason,seconds", [
    ("network error, worth a retry later: Timeout: curl: (28) Operation timed out after 25001 milliseconds",
     frontends.FRONTEND_REST_NETWORK_S),
    ("network error, worth a retry later: RequestException: curl: (56) Recv failure: Connection reset by peer",
     frontends.FRONTEND_REST_NETWORK_S),
    ("network error, worth a retry later: DNSError: curl: (6) Could not resolve host: nitter.poast.org.",
     frontends.FRONTEND_REST_NETWORK_S),
    ("network error, worth a retry later: SSLError: curl: (60) SSL certificate problem", frontends.FRONTEND_REST_DEAD_S),
    ("http 502: the server is busy or failing, worth a retry later", frontends.FRONTEND_REST_BUSY_S),
    ("http 429: the server is busy or failing, retry in 30s", frontends.FRONTEND_REST_BUSY_S),
    ("blocked: the page is a bot wall ('is checking your connection'), not the content", frontends.FRONTEND_REST_S),
    ("an unrelated page (the instance answers every path with the same page)", frontends.FRONTEND_REST_S),
    ("http 451", frontends.FRONTEND_REST_S),
    ("resting 30s: the stack exchange api asked for a pause", 0),
    ("internal KeyError: 'x' (a weltsuche bug; the traceback is in weltsuche.log in the data folder)", 0),
])
def test_rest_by_kind_of_failure(reason, seconds, monkeypatch):
    monkeypatch.setattr(net, "network_state", lambda: ("unknown", "no requests yet"))
    assert frontends.rest_s(reason)[0] == seconds


def test_an_unreachable_instance_is_a_dead_host_only_while_the_network_works(monkeypatch):
    dns = "network error: Could not resolve host: x"
    state = ["unknown"]
    monkeypatch.setattr(net, "network_state", lambda: (state[0], ""))
    assert frontends.rest_s(dns) == (600, "network")
    assert frontends.rest_s("network error: Failed to connect to x port 443: Connection refused") == (600, "network")
    state[0] = "dns_down"
    assert frontends.rest_s(dns) == (600, "network")
    state[0] = "ok"
    assert frontends.rest_s(dns) == (6 * 3600, "dead host")
    # a bad certificate is the instance's whatever the network does
    state[0] = "offline"
    assert frontends.rest_s("network error: SSLError: curl: (60) SSL certificate problem") == (6 * 3600, "dead host")


def test_park_opens_the_breaker_for_the_reasons_time_only():
    opened = []

    class Breakers:
        async def open(self, name, seconds, reason):
            opened.append((name, seconds, reason))

    rt = SimpleNamespace(breakers=Breakers())
    asyncio.run(frontends.park(rt, "https://nitter.example", "network error, worth a retry later: Timeout: x timed out"))
    asyncio.run(frontends.park(rt, "https://nitter.example", "resting 5s: busy"))
    assert opened == [("frontend:nitter.example", frontends.FRONTEND_REST_NETWORK_S,
                       "network: network error, worth a retry later: Timeout: x timed out")]
    assert frontends.FRONTEND_REST_NETWORK_S < frontends.FRONTEND_REST_BUSY_S < frontends.FRONTEND_REST_S


# redlib's error page, as its instances served it with http 404 (redlib.reallyaweso.me and safereddit.com,
# 2026-11-28), trimmed to its title and its error box
REDLIB_ERROR = ('<!DOCTYPE html><html lang="en" class="fixed_navbar"><head><title>Error: {said}</title>'
                '<meta name="description" content="View on Redlib, an alternative private front-end to Reddit."></head>'
                '<body><main><div id="error"><h1>{said}</h1><p class="error_detail">error decoding response body for '
                'uri (https://gql-fed.reddit.com/): EOF while parsing a value at line 1 column 0</p></div></main>'
                '</body></html>')


@pytest.mark.parametrize("said, seconds", [
    ("Reddit blocked this request (403 Forbidden)", frontends.FRONTEND_REST_S),
    ("DynamicSearch returned 429 Too Many Requests", frontends.FRONTEND_REST_BUSY_S),
])
def test_a_redlib_failure_served_as_a_404_rests_its_instance(said, seconds, monkeypatch):
    # park_reason took redlib's own failures for deleted posts, and the redlib routes kept asking those instances
    monkeypatch.setattr(net, "network_state", lambda: ("ok", ""))
    url = "https://redlib.example/r/rust/comments/1abc/tokio_runtime/"
    page = fetch_mod._document(url, url, 404, "text/html; charset=utf-8", REDLIB_ERROR.format(said=said).encode(), "",
                               False)
    assert page.error == f"http 404 ({said})"
    assert frontends.park_reason(page) == page.error and frontends.rest_s(page.error)[0] == seconds
    opened = []

    class Breakers:
        async def open(self, name, seconds, reason):
            opened.append((name, seconds))

    asyncio.run(fetch_mod._park(SimpleNamespace(breakers=Breakers()), "https://redlib.example", page, page.error))
    assert opened == [("frontend:redlib.example", seconds)]


def test_a_404_for_a_post_that_is_gone_rests_no_instance():
    url = "https://redlib.example/r/rust/comments/1abc/tokio_runtime/"
    for body in (b"<html><head><title>Error: Post not found</title></head><body>gone</body></html>", b"not found"):
        page = fetch_mod._document(url, url, 404, "text/html", body, "", False)
        assert page.error == "http 404" and frontends.park_reason(page) is None
    # the search route's own failure line rests an instance as long as its words say
    assert frontends.rest_s("http 404: DynamicSearch returned 429 Too Many Requests") == (
        frontends.FRONTEND_REST_BUSY_S, "busy")


def test_expected_tokens_skip_route_words():
    assert frontends.expected_tokens("https://x.com/search?q=a") == set()
    assert frontends.expected_tokens("https://www.reddit.com/r/rust/comments/1abc/tokio_runtime/") == {"rust", "tokio", "runtime"}


# -- real captures, when the checkout has them ---------------------------------------------------------------

def _fixture(name):
    path = FIXTURES / name
    if not path.exists():
        pytest.skip(f"no capture {path.name} in tests/fixtures/sites (gitignored; captured 2026-11-24)")
    return path.read_text(encoding="utf-8")


def test_capture_reddit_thread():
    post, comments, _ = sites_reddit.reddit_thread(_fixture("reddit-post.html"))
    assert post["title"] and len(comments) >= 20


def test_capture_reddit_check():
    action, fields = sites_reddit.reddit_answer(_fixture("reddit-check.html"))
    assert action.startswith("/r/") and len(dict(fields)["solution"]) == 32


def test_capture_instagram():
    assert sites_instagram.meta_post(_fixture("instagram-post.html"), "Df147tCiAyB")[1].count("\n- @") >= 5
    assert "latest posts (12)" in sites_instagram.instagram_profile(_fixture("instagram-profile.html"), "natgeo")[1]


def test_capture_tiktok_youtube_linkedin_quora():
    assert "plays" in sites_tiktok.tiktok_text(sites.tiktok_scope(_fixture("tiktok-video.html")))[1]
    assert sites_youtube.youtube_listing(_fixture("youtube-channel.html"))[1].count("https://www.youtube.com/watch?v=") >= 20
    assert sites_linkedin.linkedin_job_text(_fixture("linkedin-job.html"))[0]
    assert len(sites_linkedin.linkedin_job_cards(_fixture("linkedin-jobs.html"))) >= 5
    html = _fixture("quora-question.html")
    slug = "As-an-intermediate-Python-programmer-how-can-I-take-my-skills-to-the-next-level"
    assert sites_quora.quora_answers(html, slug)[1]


def test_capture_fxtwitter_conversation():
    data = json.loads(_fixture("fxtwitter-conversation.json"))
    assert "replies (" in sites_x.x_conversation_text(data)[0]


def test_capture_query_of_the_answer_url():
    # the reddit answer keeps the page's query after the form's fields
    q = parse_qs("solution=a&js_challenge=1&jsc_token=t&jsc_orig_r=&t=week")
    assert q["t"] == ["week"]


# -- review of 2026-11-25: route answers of odd shapes ---------------------------------------

def _weibo_answer(body):
    return _Http([(lambda m, u, kw: True, lambda m, u, kw: _answer(u, json.dumps(body, ensure_ascii=False)))])


@pytest.mark.parametrize("body, message, status", [
    ({"ok": 0, "errno": "20101", "msg": "该微博不存在", "extra": "target weibo does not exist!"}, "weibo: 该微博不存在", 404),
    ({"ok": 0, "msg": "请求过于频繁"}, "weibo: 请求过于频繁", None),
    ([1], "weibo answered a json list, not an object", None),
])
def test_weibo_says_404_only_for_what_is_not_there(body, message, status):
    with pytest.raises(sites.ApiError) as e:
        asyncio.run(sites_weibo._weibo_json(_rt(_weibo_answer(body)), "https://m.weibo.cn/statuses/show", {"id": "x"}))
    assert (str(e.value), e.value.status) == (message, status)


def test_mastodon_replies_that_fail_on_the_network_leave_the_post_partial():
    from curl_cffi.requests.exceptions import RequestException

    def down(m, u, kw):
        raise RequestException("Timeout: curl: (28) Operation timed out")

    status = {"id": "1234567", "created_at": "2026-11-23T10:00:00Z", "content": "<p>hello</p>", "account": {"acct": "g"}}
    http = _Http([(lambda m, u, kw: u.endswith("/statuses/1234567"), lambda m, u, kw: _Resp(u, json.dumps(status), ctype="application/json")),
                  (lambda m, u, kw: u.endswith("/context"), down)])
    page = asyncio.run(sites_mastodon.mastodon_page(_rt(http), "https://mastodon.example/@g/1234567", "en"))
    assert page.partial and "hello" in page.text
    assert page.notes[-1].startswith("the replies could not be read (")


def test_stack_exchange_asks_no_answers_for_a_question_that_is_not_there():
    http = _Http([(lambda m, u, kw: True, lambda m, u, kw: _answer(u, json.dumps({"items": [], "quota_remaining": 299})))])
    with pytest.raises(sites.ApiError) as e:
        asyncio.run(sites_stack_exchange.stackexchange(_rt(http), "https://stackoverflow.com/questions/1/x", "en"))
    assert (str(e.value), e.value.status) == ("no question 1 on stackoverflow", 404)
    assert len(http.calls) == 1


def test_stack_exchange_answer_count_null():
    q = {"items": [{"title": "q", "body": "<p>b</p>", "answer_count": None, "tags": []}]}
    a = {"items": [{"score": 1, "body": "<p>a</p>"}], "quota_remaining": 298}
    http = _Http([(lambda m, u, kw: u.endswith("/answers"), lambda m, u, kw: _answer(u, json.dumps(a))),
                  (lambda m, u, kw: True, lambda m, u, kw: _answer(u, json.dumps(q)))])
    page = asyncio.run(sites_stack_exchange.stackexchange(_rt(http), "https://stackoverflow.com/questions/1/x", "en"))
    assert page.notes == ["read through the stack exchange api, 1 answers (api quota left today: 298)"]


def test_youtube_counts_that_are_no_number():
    body = json.dumps({"playabilityStatus": {"status": "OK"},
                       "videoDetails": {"title": "v", "author": "a", "viewCount": "lots", "lengthSeconds": "inf"}})
    http = _Http([(lambda m, u, kw: True, lambda m, u, kw: _answer(u, body))])
    page = asyncio.run(sites_youtube.youtube_player(_rt(http), "https://www.youtube.com/watch?v=x", "en"))
    assert page.text.splitlines()[1] == "a · lots views · 0:00"


def test_syndication_timeline_with_an_empty_entry():
    data = {"props": {"pageProps": {"timeline": {"entries": [
        {"content": None}, {"content": {"tweet": {"created_at": "2026-11-25T10:00", "full_text": "hi",
                                                  "user": {"screen_name": "jack"}, "favorite_count": 3}}}]}}}}
    html = f'<script id="__NEXT_DATA__" type="application/json">{json.dumps(data)}</script>'
    http = _Http([(lambda m, u, kw: True, lambda m, u, kw: _Resp(u, html))])
    page = asyncio.run(sites_x.x_syndication_profile(_rt(http), "https://x.com/jack", "en"))
    assert page.text == "@jack: latest posts (1)\n\n- 2026-11-25T10:00 @jack: hi (3 likes)"


def test_instagram_tag_without_a_user():
    post = INSTAGRAM_POST.replace('"location"', '"usertags": {"in": [{"user": null}, {"user": {"username": "b"}}]}, "location"')
    _, text, _, _ = sites_instagram.meta_post(post, "ABCDE")
    assert "tagged: @b" in text


# -- odd values in the sites' answers and urls -------------------------------------------

def test_json_nested_past_the_reader_is_no_route_bug():
    deep = "[" * 200_000
    assert sites_common.json_scripts(f'<script type="application/json">{deep}</script>') == []
    assert sites_common._js_value(f"var x = {deep};", "var x") is None
    assert sites.tiktok_scope(f'<script id="__UNIVERSAL_DATA_FOR_REHYDRATION__">{deep}</script>') == {}
    assert sites.tiktok_scope('<script id="__UNIVERSAL_DATA_FOR_REHYDRATION__">[1]</script>') == {}


def test_json_scripts_is_linear_on_unclosed_tags():
    page ='<script type="application/json">{"a": 1}</script>' + '<script type="application/json">' * 4000
    started = time.monotonic()
    assert sites_common.json_scripts(page) == [{"a": 1}]
    assert time.monotonic() - started < 0.5


def test_caption_url_loses_fmt_wherever_it_stands():
    assert sites_youtube._without_fmt("https://www.youtube.com/api/timedtext?fmt=srv3&v=x&lang=en") == \
        "https://www.youtube.com/api/timedtext?v=x&lang=en"
    assert sites_youtube._without_fmt("https://www.youtube.com/api/timedtext?v=x&fmt=json3") == \
        "https://www.youtube.com/api/timedtext?v=x"


def test_transcript_reads_odd_starts_and_names_a_changed_format():
    xml = '<transcript><text start="0">one</text><text start="inf">two</text><text start="31">three</text></transcript>'
    assert sites_youtube._transcript(xml) == "[0:00] one two\n[0:31] three"
    with pytest.raises(ValueError, match="youtube's format changed"):
        sites_youtube._transcript('<timedtext format="3"><body><p t="0">one</p></body></timedtext>')


def test_counts_and_numbers_that_are_none():
    assert sites_common._n(float("inf")) == "inf"
    assert sites_common._n("12K") == "12K"
    assert sites_common._int("3:20") is None and sites_common._int("nan") is None and sites_common._int("42.7") == 42


def test_frontends_get_only_the_keys_they_need():
    parts = urlsplit("https://www.reddit.com/r/x/top/?t=week&share_id=abc&utm_source=share")
    assert sites_common._path_with("sort", "t", "q", "restrict_sr", "type")(parts) == "/r/x/top/?t=week"
    assert sites_common._path_with()(urlsplit("https://www.instagram.com/p/x/?igsh=abc")) == "/p/x/"
    assert sites_x._nitter_path(urlsplit("https://x.com/jack/status/20?s=20&t=abc")) == "/jack/status/20"


def test_bluesky_replies_that_are_gone_say_so():
    thread = {"post": {"author": {"handle": "a"}, "record": {"text": "hi", "createdAt": "2026-11-25"}},
              "replies": [{"$type": "app.bsky.feed.defs#notFoundPost", "uri": "at://x", "notFound": True},
                          {"$type": "app.bsky.feed.defs#blockedPost", "uri": "at://y", "blocked": True}]}
    out = []
    sites_bluesky._bluesky_lines(thread, 0, out)
    assert out[1:] == ["  - [deleted post]", "  - [blocked post]"]
    feed = {"feed": [{"post": {"author": {"handle": "a"}, "record": {"text": "x"}}, "reason": {"$type": None}}]}
    assert "repost of" not in sites_bluesky.bluesky_profile_text({"handle": "a"}, feed)


def test_hn_counts_the_comments_it_does_not_show():
    leaf = {"text": "deep", "author": "z", "children": [{"text": "deeper", "author": "y", "children": []}]}
    node = leaf
    for depth in range(sites_hn.HN_COMMENT_DEPTH + 1):
        node = {"text": f"c{depth}", "author": "x", "children": [node]}
    text, count = sites_hn.hn_text({"title": "t", "children": [node]})
    assert count == sites_hn.HN_COMMENT_DEPTH + 1
    assert text.endswith(f"(2 replies nested past {sites_hn.HN_COMMENT_DEPTH + 1} levels not shown)")


@pytest.mark.parametrize("css, html, why", [
    (".tgme_widget_message_error", '<div class="tgme_widget_message_error" dir="auto">Post not found</div>',
     "Post not found"),
    (".ebmMessage", '<div class="ebmMessage">Entweder funktioniert der Link nicht oder der Beitrag wurde entfernt.</div>',
     "Entweder funktioniert der Link nicht oder der Beitrag wurde entfernt."),
    (".EmbedError", '<div class="EmbedError"><svg></svg><span class="ErrorText">Thread not available</span></div>',
     "Thread not available"),
])
def test_an_embed_of_a_deleted_post_is_gone(css, html, why):
    by_label = {r.label: r for s in sites_table.SITES for r in s.routes if isinstance(r, sites.Load)}
    route = next(r for r in by_label.values() if r.gone is not None and r.gone(html))
    assert route.gone(html) == why
    assert route.gone('<div class="tgme_widget_message_text">a post</div><div class="ebmMessageX"></div>') == ""
    assert {by_label[k].gone is not None for k in ("telegram embed", "instagram embed", "threads embed")} == {True}


def test_a_null_here_and_there_is_read_as_missing():
    assert sites_imdb.imdb_name_text({"nameText": {"text": "A"}, "primaryProfessions": [{"category": None}],
                                 "knownFor": {"edges": [None, {"node": None},
                                                        {"node": {"title": {"id": "tt1", "titleText": {"text": None},
                                                                            "releaseYear": None}}}]}}) == \
        ("A", "A\nknown for:\n-  () https://www.imdb.com/title/tt1/")
    with pytest.raises(sites.ApiError, match="no post in the answer"):
        sites_x.x_conversation_text({"status": "gone"})


def test_a_host_under_a_sites_own_is_no_mastodon_server():
    assert sites.match("https://alice.medium.com/@alice") is None
    assert sites.match("https://mastodon.example/@alice").name == "mastodon"


def test_quora_indent_of_odd_values():
    doc = json.dumps({"sections": [{"indent": "x", "spans": [{"text": "a"}]}, {"indent": 10 ** 9, "spans": [{"text": "b"}]}]})
    assert sites_quora._quora_rich(doc) == "a\n" + "  " * 10 + "b"


def test_bilibili_and_fxtwitter_durations_that_are_no_number():
    text = sites_bilibili.bilibili_text({"title": "t", "duration": "3:20"}, [])
    assert "0:00" in text
    lines = sites_x._fx_status_lines({"text": "x", "author": {}, "media": {"all": [{"type": "video", "duration": "n/a"}]}})
    assert not any(line.startswith("[video") for line in lines)


# -- timestamps --------------------------------------------------------------------------

@pytest.mark.parametrize("ts", [float("inf"), "nan", 1e20, 1e12, "soon"])
def test_a_timestamp_past_any_calendar_is_no_date(ts):
    assert sites_common._iso(ts) == ""


def test_a_timestamp_is_its_day():
    assert sites_common._iso(1700000000) == "2023-11-14"


# -- bilibili's warm-up, quora permalinks, airbnb hosts ----------------------------------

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

    # _html is looked up in common (the warm-up) and in bilibili (the retry)
    monkeypatch.setattr(sites_common, "_html", home)
    monkeypatch.setattr(sites_bilibili, "_html", home)
    monkeypatch.setattr(sites_bilibili, "_json", api)
    rt = SimpleNamespace(http=SimpleNamespace(has_cookie=has_cookie), config=config())
    page = run(sites_bilibili.bilibili_video(rt, "https://www.bilibili.com/video/BV1GJ411x7h7", "zh"))
    assert not page.error and page.title == "t"
    assert calls == ["home", "api", "home", "api", "api"]


def test_quora_answers_under_answers_permalinks_are_kept():
    slug = "Which-programming-language-should-I-start-learning-with"
    rich = json.dumps({"sections": [{"spans": [{"text": "Start with Python."}], "indent": 0}]})
    data = {"answer": {"__typename": "Answer", "aid": 1, "content": rich, "permaUrl": f"/{slug}/answers/1477743879508882",
                       "author": {"names": [{"givenName": "Ann"}]}, "creationTime": 1600000000000000}}
    html = "<script>x.push(" + json.dumps(json.dumps(data)) + ");</script>"
    _, answers = sites_quora.quora_answers(html, slug)
    assert [a["text"] for a in answers] == ["Start with Python."]


def test_an_airbnb_room_link_on_any_airbnb_host_is_the_room_on_airbnb_com():
    # language hosts had no route: es.airbnb.com came from a site: fallback
    assert sites_shops.airbnb_room_url("https://es.airbnb.com/rooms/11112222?adults=2") == (
        "https://www.airbnb.com/rooms/11112222?adults=2")
    assert sites_shops.airbnb_room_url("https://fr.airbnb.ca/rooms/33334444") == "https://www.airbnb.com/rooms/33334444"
    assert sites_shops.airbnb_room_url("http://airbnb.localhost:6379/rooms/1") is None
    assert sites_shops.airbnb_room_url("https://airbnb.example.org/rooms/1") is None


def _airbnb_room_page(title):
    """a room page of airbnb's shape (hand-written): its data script alone."""
    metadata = {"sharingConfig": {"title": title, "propertyType": "Wohnung", "personCapacity": 2},
                "loggingContext": {"eventDataLogging": {"roomType": "Entire home/apt"}}}
    data = {"niobeClientData": [["StaysPdpSections:{}", {"data": {"presentation": {"stayProductDetailPage": {
        "sections": {"metadata": metadata}}}}}]]}
    return f'<html><body><script id="data-deferred-state-0" type="application/json">{json.dumps(data)}</script></body></html>'


def test_an_airbnb_room_is_read_on_the_host_airbnb_hands_its_language_over_to(monkeypatch, tmp_path):
    # from an EU exit IP www.airbnb.com hands a german request over to the
    # country domain, another site, whose form tolls refuses to post: the
    # room failed with that refusal under every profile (2026-11-28)
    async def vet(url):
        return urlsplit(url).hostname, 443, [PUBLIC_IP]  # no dns in tests

    async def offline(self, *a, **kw):
        raise RequestException("an offline test")

    monkeypatch.setattr(net, "vet_url", vet)
    monkeypatch.setattr(net.AsyncSession, "request", offline)
    http, sent = net.Http(config(), None, tmp_path), []
    answers = [HANDOFF.replace("de.airbnb.com", "www.airbnb.fr"), _airbnb_room_page("Helle Wohnung am Fluss")]

    async def send(name, method, url, **kw):
        sent.append((method, url, kw["lang"]))
        return PageResp(200, answers.pop(0), url)

    http._send = send
    page = run(sites_shops.airbnb_room(SimpleNamespace(http=http), "https://fr.airbnb.ca/rooms/11112222?adults=2", "de"))
    assert sent == [("GET", "https://www.airbnb.com/rooms/11112222?adults=2", "de"),
                    ("GET", "https://www.airbnb.fr/rooms/11112222?adults=2", "de")]
    assert (page.title, page.via, page.text) == ("Helle Wohnung am Fluss", "https://www.airbnb.fr/rooms/11112222?adults=2",
                                                 "Helle Wohnung am Fluss\nWohnung · Entire home/apt · up to 2 guests")


# -- pubmed -------------------------------------------------------------------------------

PUBMED = Path(__file__).resolve().parent / "pages" / "pubmed"
EFETCH = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi"
PUBMED_SAID = ("read through ncbi's e-utilities: the pubmed record (citation, title, authors, abstract, keywords, "
               "mesh terms, publication types, ids)")


def _efetch(db, body, status=200):
    return (lambda m, u, kw: u == EFETCH and (kw.get("params") or {}).get("db") == db,
            lambda m, u, kw: _Resp(u, body, status, "text/xml; charset=UTF-8"))


def _pubmed(name):
    return (PUBMED / name).read_text(encoding="utf-8")


def test_a_pubmed_record_reads_its_abstract_and_not_its_collaborators():
    # efetch's text form gave thor's record as 1,835 characters of names, its abstract cut off (2026-11-28)
    http = _Http([_efetch("pubmed", _pubmed("thor.xml"))])
    page = run(sites_pubmed.pubmed_record(_rt(http), "https://pubmed.ncbi.nlm.nih.gov/37870920/", "en"))
    paragraphs = page.text.split("\n\n")
    assert paragraphs[:3] == [
        "N Engl J Med. 2023 Nov 23;389(21):1961-1971. doi: 10.1056/NEJMoa2308849. Epub 2023 Oct 21.",
        "Erdafitinib or Chemotherapy in Advanced or Metastatic Urothelial Carcinoma.",
        "Loriot Y, Matsubara N, Park SH, Huddart RA, Burgess EF, Houede N, et al.; THOR Cohort 1 Investigators"]
    assert [p.split(":")[0] for p in paragraphs[3:7]] == ["BACKGROUND", "METHODS", "RESULTS", "CONCLUSIONS"]
    assert paragraphs[3].startswith("BACKGROUND: Erdafitinib is a pan-fibroblast growth factor receptor (FGFR) "
                                    "inhibitor approved")
    # the collaborators (121 investigators) and the affiliations are left out
    assert all(name not in page.text for name in ("Cutuli", "Korbenfeld", "Gustave Roussy"))
    assert paragraphs[7].split("\n") == [
        "MeSH terms: Adult; Humans; Antibodies, Monoclonal, Humanized*; Antineoplastic Combined Chemotherapy "
        "Protocols; Carcinoma, Transitional Cell*; Docetaxel; Urinary Bladder Neoplasms*; Immune Checkpoint "
        "Inhibitors; Receptors, Fibroblast Growth Factor*; Antineoplastic Agents*; Pyrazoles; Quinoxalines; Vinblastine",
        "Substances: Antibodies, Monoclonal, Humanized; Docetaxel; Immune Checkpoint Inhibitors; Receptors, Fibroblast "
        "Growth Factor; Antineoplastic Agents; erdafitinib; Pyrazoles; Quinoxalines; vinflunine; Vinblastine",
        "Publication types: Clinical Trial, Phase III; Comparative Study; Journal Article; Randomized Controlled Trial",
        "Registered: ClinicalTrials.gov NCT03390504",
        "PMID: 37870920 | DOI: 10.1056/NEJMoa2308849"]
    assert (page.title, page.author, page.date, page.sitename, page.partial) == (
        "Erdafitinib or Chemotherapy in Advanced or Metastatic Urothelial Carcinoma",
        "Loriot Y, Matsubara N, Park SH et al.", "2023-11-23", "pubmed", False)
    assert page.notes == [f"{PUBMED_SAID}, not the full paper"]
    # no pmcid, so no full text asked for
    assert [kw["params"] for _, _, kw in http.calls] == [{"db": "pubmed", "id": "37870920", "retmode": "xml"}]


def test_a_pubmed_record_with_an_open_pmc_article_has_its_full_text_after_the_abstract(monkeypatch):
    monkeypatch.setattr(papers, "JATS_BODY_MIN_CHARS", 50)
    jats = (Path(__file__).resolve().parent / "pages" / "papers" / "jats.xml").read_text(encoding="utf-8")
    http = _Http([_efetch("pubmed", _pubmed("erdafitinib_meta_analysis.xml")), _efetch("pmc", jats)])
    page = run(sites_pubmed.pubmed_record(_rt(http), "https://pubmed.ncbi.nlm.nih.gov/36776367/", "en"))
    record, full = page.text.split("\n\nFull text (PMC9909824, open in pmc)\n\n")
    # the abstract first, so a read without focus opens with it
    assert record.split("\n\n")[3].startswith("OBJECTIVE: This review aimed to comprehensively analyze the safety")
    assert record.endswith("Keywords: FGFR; central serous chorioretinopathy; erdafitinib; hyperphosphatemia; "
                           "urothelial carcinoma\nPublication types: Systematic Review; Journal Article\n"
                           "PMID: 36776367 | PMCID: PMC9909824 | DOI: 10.3389/fonc.2022.907377")
    # the article's body only: its title and abstract are the record's
    assert full == ("Introduction\n\nCoronaviruses are a group of enveloped viruses (Cui et al., 2019).\n\n"
                    "Daily reported cases.\n\nMethods\n\nWe fitted a model.")
    assert page.notes == [f"{PUBMED_SAID} first, then from character {len(record) + 2:,} (the line 'Full text "
                          f"(PMC9909824, open in pmc)') the open full text of PMC9909824 from pmc jats xml (ncbi efetch)"]
    assert not page.partial
    # pmc's xml asked right after the record, without the host's gap
    assert [(kw["params"], kw["spaced"]) for _, _, kw in http.calls] == [
        ({"db": "pubmed", "id": "36776367", "retmode": "xml"}, True), ({"db": "pmc", "id": "9909824"}, False)]


def test_a_pubmed_full_text_that_does_not_come_in_time_leaves_the_record_alone_and_partial(monkeypatch):
    monkeypatch.setattr(sites_pubmed, "FULLTEXT_WAIT_S", 0.2)

    class Slow(_Http):
        async def request(self, name, method, url, **kw):
            if (kw.get("params") or {}).get("db") == "pmc":
                await asyncio.sleep(30)
            return await super().request(name, method, url, **kw)

    page = run(sites_pubmed.pubmed_record(_rt(Slow([_efetch("pubmed", _pubmed("erdafitinib_meta_analysis.xml"))])),
                                          "https://pubmed.ncbi.nlm.nih.gov/36776367/", "en"))
    assert "Full text (" not in page.text and page.text.endswith("DOI: 10.3389/fonc.2022.907377")
    assert page.partial
    assert page.notes == [f"{PUBMED_SAID}, not the full paper",
                          "the open full text of PMC9909824 did not come within 0.2s (FULLTEXT_WAIT_S, or what the "
                          "fetch's routes had left): the record alone; paper('PMC9909824') reads it"]


def test_a_pubmed_record_under_embargo_in_pmc_asks_for_no_full_text():
    xml = _pubmed("erdafitinib_meta_analysis.xml").replace(
        '<PubMedPubDate PubStatus="pmc-release"><Year>2022</Year>', '<PubMedPubDate PubStatus="pmc-release"><Year>2999</Year>')
    http = _Http([_efetch("pubmed", xml)])
    page = run(sites_pubmed.pubmed_record(_rt(http), "https://pubmed.ncbi.nlm.nih.gov/36776367/", "en"))
    assert page.notes[1:] == ["PMC9909824 is under embargo in pmc until 2999-01-01: the record alone"]
    assert len(http.calls) == 1 and not page.partial


CHAPTER = "https://www.ncbi.nlm.nih.gov/books/NBK548700/"
CHAPTER_HEADING = "Chapter text (NBK548700, ncbi bookshelf)"
# the page as the wayback machine kept it (2026-05-09), trimmed to the
# bookshelf's citation, the chapter and two of the portlets beside it
CHAPTER_ARCHIVED = "https://web.archive.org/web/20260509144051id_/https://www.ncbi.nlm.nih.gov/books/NBK548700/"
CHAPTER_PAGE = Page(url=CHAPTER, via=CHAPTER_ARCHIVED, status=200, kind="raw",
                    text=(PUBMED / "bookshelf_NBK548700.html").read_text(encoding="utf-8"),
                    notes=["read from an archived copy on web.archive.org of 2026-05-09; the live page refused or "
                           "failed, and the copy may be older than it"])


def _bookshelf(monkeypatch, answer):
    """fetch's read of a chapter's page answered by answer(url, raw), each read kept."""
    asked = []

    async def read(rt, url, lang, raw):
        asked.append((url, raw))
        return await answer(url, raw)

    monkeypatch.setattr(fetch_mod, "_read", read)
    return asked


async def _chapter_page(url, raw):
    return CHAPTER_PAGE


def _livertox():
    page = run(sites_pubmed.pubmed_record(_rt(_Http([_efetch("pubmed", _pubmed("livertox_hydrocodone.xml"))])),
                                          "https://pubmed.ncbi.nlm.nih.gov/31644010/", "en"))
    record = page.text.split(f"\n\n{CHAPTER_HEADING}\n\n")[0]
    paragraphs = record.split("\n\n")
    assert paragraphs[:2] == ["In: LiverTox: Clinical and Research Information on Drug-Induced Liver Injury. Bethesda "
                              "(MD): National Institute of Diabetes and Digestive and Kidney Diseases; 2012. Updated "
                              "2020 Nov 24.", "Hydrocodone"]
    assert paragraphs[2].startswith("Hydrocodone is a semisynthetic, moderately potent, orally available opioid")
    assert paragraphs[3] == ("Sections: OVERVIEW; PRODUCT INFORMATION; CHEMICAL FORMULA AND STRUCTURE\n"
                             "Publication types: Review\nPMID: 31644010 | Bookshelf ID: NBK548700")
    assert (page.title, page.date) == ("Hydrocodone", "2020-11-24")
    return page, record


def test_a_livertox_record_has_its_chapters_text_after_the_record(monkeypatch):
    # its record held the abstract alone, and named the chapter's address in a note (2026-11-28)
    asked = _bookshelf(monkeypatch, _chapter_page)
    page, record = _livertox()
    chapter = page.text.split(f"\n\n{CHAPTER_HEADING}\n\n")[1].split("\n\n")
    assert chapter[:3] == ["OVERVIEW", "Introduction", "Hydrocodone is a semisynthetic, moderately potent, orally "
                           "available opioid that, in combination with acetaminophen, is widely used for treatment of "
                           "acute or chronic pain, and in combination with antihistamines or anticholinergics used to "
                           "treat cough. Hydrocodone by itself has not been linked to serum enzyme elevations during "
                           "therapy or to clinically apparent liver injury, but the combination with acetaminophen has "
                           "been linked to many cases of acute liver failure due to unintentional overdose with "
                           "acetaminophen."]
    assert chapter[8:11] == ["Likelihood score: E (unlikely cause of clinically apparent liver injury).",
                             "References on the safety and potential hepatotoxicity of hydrocodone are given in the "
                             "Overview section of the Opioids.", "Drug Class: Opioids"]
    # a table a line a row, and the bookshelf's page around the chapter left out
    assert chapter[-2:] == ["CHEMICAL FORMULA AND STRUCTURE", "| DRUG | CAS REGISTRY NO. | MOLECULAR FORMULA | "
                            "STRUCTURE |\n| Hydrocodone | 125-29-1 | C18-H21-N-O3 |  |"]
    assert all(chrome not in page.text for chrome in ("Similar articles", "Recent Activity", "Show details",
                                                        "View in own window"))
    assert page.notes == [f"{PUBMED_SAID} first, then from character {len(record) + 2:,} (the line "
                          f"'{CHAPTER_HEADING}') the text of the book chapter NBK548700 from its page on ncbi's "
                          f"bookshelf ({CHAPTER_ARCHIVED})", CHAPTER_PAGE.notes[0]]
    assert asked == [(CHAPTER, True)] and not page.partial


@pytest.mark.parametrize("answer, said, partial", [
    # what the page answered weltsuche, curl and the jina reader (2026-11-29)
    (Page(url=CHAPTER, error="blocked: the page is a bot wall ('checking your browser'), not the content"),
     f"{CHAPTER}: blocked: the page is a bot wall ('checking your browser'), not the content", False),
    (Page(url=CHAPTER, error="http 503"), f"{CHAPTER}: http 503", True),
    # a page without the chapter's block of text
    (Page(url=CHAPTER, via=CHAPTER, status=200, kind="raw",
          text="<html><body><p>Checking your browser</p></body></html>"),
     f"{CHAPTER}: no chapter in the page (54 characters of html)", False),
], ids=["wall", "server error", "no chapter"])
def test_a_livertox_record_whose_chapter_page_fails_comes_alone_and_says_why(monkeypatch, answer, said, partial):
    async def failing(url, raw):
        return answer

    _bookshelf(monkeypatch, failing)
    page, record = _livertox()
    assert page.text == record
    assert page.notes == [f"{PUBMED_SAID}, not the full paper", f"a chapter of a book on ncbi's bookshelf, whose page "
                          f"did not give its text ({said}): the record alone"]
    assert page.partial is partial


def test_a_livertox_chapter_that_does_not_come_in_time_leaves_the_record_alone_and_partial(monkeypatch):
    monkeypatch.setattr(sites_pubmed, "CHAPTER_WAIT_S", 0.2)

    async def slow(url, raw):
        await asyncio.sleep(30)

    _bookshelf(monkeypatch, slow)
    page, record = _livertox()
    assert page.text == record and page.partial
    assert page.notes[1:] == [f"a chapter of a book on ncbi's bookshelf, whose page {CHAPTER} did not come within 0.2s "
                              f"(CHAPTER_WAIT_S, or what the fetch's routes had left): the record alone; a fetch of "
                              f"that page reads it by itself"]


def test_a_bookshelf_id_that_is_no_chapters_is_not_read(monkeypatch):
    # the id goes into the page's address
    asked = _bookshelf(monkeypatch, _chapter_page)
    xml = _pubmed("livertox_hydrocodone.xml").replace(">NBK548700<", ">NBK548700/../../x<")
    page = run(sites_pubmed.pubmed_record(_rt(_Http([_efetch("pubmed", xml)])),
                                          "https://pubmed.ncbi.nlm.nih.gov/31644010/", "en"))
    assert asked == [] and page.notes == [f"{PUBMED_SAID}, not the full paper"]


def test_an_id_pubmed_does_not_know_is_a_404():
    # efetch's answer to 999999999 (2026-11-28)
    empty = ('<?xml version="1.0" ?>\n<!DOCTYPE PubmedArticleSet PUBLIC "-//NLM//DTD PubMedArticle, 1st January '
             '2025//EN" "https://dtd.nlm.nih.gov/ncbi/pubmed/out/pubmed_250101.dtd">\n<PubmedArticleSet></PubmedArticleSet>\n')
    with pytest.raises(sites_common.ApiError) as e:
        run(sites_pubmed.pubmed_record(_rt(_Http([_efetch("pubmed", empty)])),
                                       "https://pubmed.ncbi.nlm.nih.gov/999999999/", "en"))
    assert (str(e.value), e.value.status) == ("pubmed holds no record 999999999", 404)


# -- pub2web ------------------------------------------------------------------------------

PUB2WEB = Path(__file__).resolve().parent / "pages" / "pub2web"
ES_URL = "https://www.eurosurveillance.org/content/10.2807/1560-7917.ES.2020.25.3.2000045"
ES_FRAGMENT = ("https://www.eurosurveillance.org/deliver/fulltext/eurosurveillance/25/3/eurosurv-25-3-5.html?itemId=/"
               "content/10.2807/1560-7917.ES.2020.25.3.2000045&mimeType=html&fmt=ahah")


def _pub2web(name):
    return (PUB2WEB / name).read_text(encoding="utf-8")


def _eurosurveillance(t2_status):
    """eurosurveillance's answers as they came on 2026-11-28, table 2's page answering t2_status."""
    return [(lambda m, u, kw: u == ES_URL, lambda m, u, kw: _Resp(u, _pub2web("eurosurveillance_article.html"))),
            (lambda m, u, kw: u == ES_FRAGMENT, lambda m, u, kw: _Resp(u, _pub2web("eurosurveillance_fulltext.txt"))),
            (lambda m, u, kw: u.startswith("https://www.eurosurveillance.org/docserver/ahah/fulltext/"),
             lambda m, u, kw: _Resp(u, _pub2web("eurosurveillance_docserver.html"))),
            (lambda m, u, kw: u.endswith(".t1"), lambda m, u, kw: _Resp(u, _pub2web("eurosurveillance_t1.html"))),
            (lambda m, u, kw: u.endswith(".t2"), lambda m, u, kw: _Resp(u, "", t2_status))]


@pytest.mark.parametrize("t2_status, partial", [(503, True), (404, False)])
def test_a_pub2web_article_is_read_as_its_script_reads_it_with_its_tables_in_place(t2_status, partial):
    http = _Http(_eurosurveillance(t2_status))
    page = run(sites_pub2web.pub2web_article(_rt(http), ES_URL, "en"))
    assert page.text.startswith("Detection of 2019 novel coronavirus (2019-nCoV) by real-time RT-PCR\nVictor M Corman; "
                                "Olfert Landt; Marco Kaiser;")
    # table 1's rows from its table page after its caption: the fragment held the caption alone
    assert ("\nTable 1 . ***. Primers and probes, real-time RT-PCR for 2019 novel coronavirus\n"
            "| Assay/use | Oligonucleotide | Sequence a | Concentration b |\n"
            "| RdRP gene | RdRp_SARSr-F | GTGARATGGTCATGTGTGGCGG | Use 600 nM per reaction |\n") in page.text
    assert "\n| E gene | E_Sarbeco_F | ACAGGTACGTTAATAGTTAATAGCGT | Use 400 nM per reaction |\n" in page.text
    # table 2 failed: its caption stands
    assert "\nTable 2.\nTests of known respiratory viruses and bacteria in clinical samples" in page.text
    # the fragment's chrome: every section's menu, the thumbnails, the affiliations, the correspondence footnote
    assert all(chrome not in page.text for chrome in ("Go to section", "Click to view", "Universite d Aix-Marseille",
                                                      "@"))
    assert (page.url, page.via, page.kind, page.title, page.partial) == (
        ES_URL, ES_FRAGMENT, "article", "Detection of 2019 novel coronavirus (2019-nCoV) by real-time RT-PCR", partial)
    assert page.notes == ["read as the page's script reads it: the article from its pub2web fragment, 1 of 2 tables "
                          "put in place from their table pages",
                          f"table t2 could not be read (http {t2_status}); its caption stands in its place"]
    # the fragment, its docserver and the tables as the page's script asks for them: on its host, right after it
    asked = [(u.split("?")[0].rsplit("/", 1)[-1], kw.get("spaced"), kw.get("referer")) for _, u, kw in http.calls]
    assert asked == [("1560-7917.ES.2020.25.3.2000045", True, None), ("eurosurv-25-3-5.html", False, ES_URL),
                     ("eurosurv-25-3-5.html", False, ES_URL), ("1560-7917.ES.2020.25.3.2000045.t1", False, ES_URL),
                     ("1560-7917.ES.2020.25.3.2000045.t2", False, ES_URL)]


def test_an_annual_reviews_fragment_gets_its_authors_and_its_references_on_one_line():
    # annual reviews' fragment lists its authors as "; ; ; " and indents each reference to a table in its link, which
    # came back as "(\nTable 1\n)" (seen live 2026-11-28, annurev-pharmtox-032823-122811)
    text = sites_pub2web.article_text(_pub2web("annualreviews_docserver.html"), {},
                                      ["Renske H. Olie", "Kristien Winckers", "Bianca Rocca", "Hugo ten Cate"])
    assert text.startswith("Oral Anticoagulants Beyond Warfarin\nRenske H. Olie; Kristien Winckers; Bianca Rocca; "
                           "Hugo ten Cate\nABSTRACT\nDirect oral anticoagulants (DOACs)")
    assert ("pharmacokinetics (PK) of DOACs (Table 1) led to different ways" in text
            and "renal function (Tables 1 and 2), without the need" in text)
    # a list that names its authors keeps them
    assert sites_pub2web.article_text(_pub2web("eurosurveillance_docserver.html"), {}, ["Someone Else"]).startswith(
        "Detection of 2019 novel coronavirus (2019-nCoV) by real-time RT-PCR\nVictor M Corman; Olfert Landt;")


def test_a_pub2web_table_of_pictures_says_so():
    # annual reviews' table 2 of annurev-pharmtox-032823-122811 marks each cell with a coloured picture (written in
    # its page's shape, seen live 2026-11-28)
    pictures = ('<div class="table-container"><table class="html-fulltext-inline-table"><tbody><tr>'
                '<td class="entry"><span><img src="/docserver/fulltext/x/t2-01.gif"></span></td>'
                '<td class="entry"><span><img src="/docserver/fulltext/x/t2-02.gif"></span></td></tr></tbody></table></div>')
    http = _Http([(lambda m, u, kw: True, lambda m, u, kw: _Resp(u, pictures))])
    assert run(sites_pub2web._table(_rt(http), ES_URL, "/content/table/10.2807/x.t2", "en")) == (
        "", "its cells hold pictures, no text", False)
    http = _Http([(lambda m, u, kw: True, lambda m, u, kw: _Resp(u, "<p>no table here</p>"))])
    assert run(sites_pub2web._table(_rt(http), ES_URL, "/content/table/10.2807/x.t2", "en")) == (
        "", "no table on its page", False)


def test_a_pub2web_article_without_a_fragment_for_a_guest_gets_its_open_copy(monkeypatch):
    # a paywalled article's page names no fragment
    shell = re.sub(r'<div id="itemFullTextId".*?</div>', "", _pub2web("eurosurveillance_article.html"), flags=re.S)
    asked, given = [], []

    async def open_copy(rt, url, lang, page, within=None):
        asked.append((url, papers.paywalled(page.text), within))
        given.append(page)
        return page.model_copy(update={"via": "https://repo.example/copy.pdf", "text": "the open copy"})

    monkeypatch.setattr(papers, "open_copy", open_copy)
    http = _Http([(lambda m, u, kw: u == ES_URL, lambda m, u, kw: _Resp(u, shell))])
    page = run(sites_pub2web.pub2web_article(_rt(http), ES_URL, "en"))
    assert (page.text, page.via) == ("the open copy", "https://repo.example/copy.pdf")
    # without the line its script puts the article in place of, which it has none of for a guest: no shell, so the
    # open copy runs no browser on it and says nothing of one (benthamdirect's 10.2174/1381612825666190716110919,
    # seen live 2026-11-28)
    assert asked == [(ES_URL, "thin: 1306 characters, an abstract page or a stub", 60)]
    assert not papers.SCRIPT_LOADED.search(given[0].text)
    assert given[0].notes == ["the article page names no full text for a guest (no pub2web fragment): a paywalled "
                              "article's abstract page"]


def test_a_pmc_article_is_read_from_its_jats_xml(monkeypatch):
    # its page is a javascript cookie wall that a plain client read through the jina reader only (2026-11-28)
    monkeypatch.setattr(papers, "JATS_BODY_MIN_CHARS", 50)
    jats = (Path(__file__).resolve().parent / "pages" / "papers" / "jats.xml").read_text(encoding="utf-8")
    http = _Http([_efetch("pmc", jats)])
    page = run(sites_pubmed.pmc_record(_rt(http), "https://pmc.ncbi.nlm.nih.gov/articles/PMC7029158/", "en"))
    assert page.text == papers.jats_text(jats)
    assert page.text.startswith("An updated estimation of the risk of transmission of the novel coronavirus (2019-nCov)"
                                "\n\nAbstract\n\n")
    assert (page.title, page.via, page.sitename) == (
        "An updated estimation of the risk of transmission of the novel coronavirus (2019-nCov)",
        "https://pmc.ncbi.nlm.nih.gov/articles/PMC7029158/", "pmc")
    assert page.notes == ["read through ncbi's e-utilities: PMC7029158 from pmc jats xml (ncbi efetch), its title, "
                          "abstract and body, each table a line a row; references left out"]
    # efetch alone: europe pmc's slow copy is the paper tool's, which reads this page after it
    assert [kw["params"] for _, _, kw in http.calls] == [{"db": "pmc", "id": "7029158"}]


def test_a_pmc_article_whose_xml_holds_no_body_fails_for_the_rescues():
    front = ("<article><front><article-meta><title-group><article-title>A study</article-title></title-group>"
             "<abstract><p>We studied it.</p></abstract></article-meta></front><body><p>The publisher of this article "
             "does not allow downloading of the full text in XML form.</p></body></article>")
    with pytest.raises(sites_common.ApiError) as e:
        run(sites_pubmed.pmc_record(_rt(_Http([_efetch("pmc", front)])),
                                    "https://www.ncbi.nlm.nih.gov/pmc/articles/PMC1234567/", "en"))
    assert str(e.value) == ("pmc's xml holds no full text of PMC1234567 (pmc jats xml (ncbi efetch): PMC1234567: thin, "
                            "86 characters past its title and abstract)")
