"""the table of walled sites with their routes, and the lookup of a url's site."""

import re
from urllib.parse import urlsplit

from .common import Api, Frontend, Load, Site, _embed_error, _identity, _is_post, _path_with
from .bilibili import _BILIBILI_VIDEO, bilibili_video
from .bluesky import _BLUESKY_POST, _BLUESKY_PROFILE, bluesky_profile, bluesky_thread
from .codehosts import _gitee_parts, _github_issue, _github_repo, gitee_api, github_issue, github_repo, raw_file_url
from .crates import _CRATE, crates_page
from .hn import _hn_item, hn_page
from .imdb import _IMDB_NAME, _IMDB_TITLE, imdb_page
from .instagram import (
    _INSTAGRAM_POST, _THREADS_POST, _THREADS_PROFILE, _THREADS_SHORT, _instagram_embed, _instagram_profile,
    _threads_embed, instagram_page, threads_page,
)
from .kinopoisk import kinopoisk_page, kinopoisk_title
from .linkedin import _linkedin, _linkedin_job, _linkedin_search, linkedin_job, linkedin_jobs
from .mastodon import _MASTODON_PROFILE, _MASTODON_STATUS, mastodon_page
from .naver import _naver_blog_post
from .pinterest import _pinterest, pinterest_pin
from .pub2web import article as _pub2web, pub2web_article
from .pubmed import _PUBMED_ID, pmc_article, pmc_record, pubmed_record
from .quora import quora_page
from .reddit import (
    REDLIB_UNFILTERED, _reddit_post, _reddit_search, reddit_arctic, reddit_pullpush, reddit_redlib, reddit_site,
)
from .shops import airbnb_room, airbnb_room_url, amazon_asin, amazon_product
from .stack_exchange import stackexchange, stackexchange_target
from .substack import _substack, substack_post
from .telegram import _TELEGRAM_POST, _telegram_channel, _telegram_embed
from .tiktok import _TIKTOK_PROFILE, _tiktok_video, tiktok_oembed, tiktok_page
from .weibo import _weibo_status, _weibo_user, weibo_page
from .x import (
    _nitter_path, _x_profile, _x_search, _x_status, x_fxtwitter, x_fxtwitter_profile, x_fxtwitter_search,
    x_fxtwitter_status, x_syndication, x_syndication_profile, x_vxtwitter,
)
from .youtube import _invidious_path, youtube_page, youtube_player, youtube_video


def _mastodon(url):
    # a host under a site's own (alice.medium.com/@alice) has mastodon's
    # paths too: its /api/v1 was asked first (review 2026-11-25)
    host = _host(url)
    if any(host.endswith("." + h) for site in SITES for h in site.hosts):
        return False
    path = urlsplit(url).path
    return _MASTODON_STATUS.match(path) is not None or _MASTODON_PROFILE.match(path) is not None


SITES = (
    Site("reddit", ("reddit.com",), (
        Api("reddit itself", reddit_site),
        # a search of posts: redlib's search page read as posts with their reddit addresses (2026-11-28)
        Api("redlib search", reddit_redlib, applies=lambda p: _reddit_search(p) is not None),
        # without show_nsfw redlib answers an nsfw post, subreddit or user
        # with its 403 landing page, which parked up to MAX_TRIES instances
        # for 6 h, and hides nsfw posts from listings (2026-10-31 copy). an
        # instance run with REDLIB_SFW_ONLY refuses them anyway
        Frontend("redlib", _path_with("sort", "t", "q", "restrict_sr", "type"), applies=lambda p: _reddit_search(p) is None,
                 unfiltered_cookies=REDLIB_UNFILTERED),
        Api("arctic shift archive", reddit_arctic, applies=lambda p: _reddit_post(p) is not None),
        Api("pullpush archive", reddit_pullpush, applies=lambda p: _reddit_post(p) is not None),
    )),
    Site("x", ("x.com", "twitter.com", "fixupx.com", "fxtwitter.com", "vxtwitter.com", "nitter.net"), (
        Api("fxtwitter api", x_fxtwitter, applies=lambda p: _x_status(p) is not None),
        Api("fxtwitter api v1", x_fxtwitter_status, applies=lambda p: _x_status(p) is not None),
        Api("twitter syndication api", x_syndication, applies=lambda p: _x_status(p) is not None),
        Api("vxtwitter api", x_vxtwitter, applies=lambda p: _x_status(p) is not None),
        Api("fxtwitter api", x_fxtwitter_profile, applies=lambda p: _x_profile(p) is not None),
        Api("fxtwitter search api", x_fxtwitter_search, applies=lambda p: _x_search(p) is not None),
        Frontend("nitter", _nitter_path),
        Api("twitter syndication timeline", x_syndication_profile, applies=lambda p: _x_profile(p) is not None),
    )),
    Site("youtube", ("youtube.com", "youtu.be"), (
        Api("youtube player api", youtube_player, applies=lambda p: youtube_video(p) is not None),
        Api("youtube page data", youtube_page, applies=lambda p: youtube_video(p) is None and p.path not in ("", "/")),
        Frontend("invidious", _invidious_path),
    ), words_in_text=False),
    Site("instagram", ("instagram.com",), (
        Api("instagram page data", instagram_page,
            applies=lambda p: _INSTAGRAM_POST.match(p.path) is not None or _instagram_profile(p) is not None),
        # no web_profile_info route: it answers 404 to every logged-out client (2026-11-24), and the hedge
        # in fetch._race sent that dead request beside every slow page-data read
        Load("instagram embed", _instagram_embed, applies=_is_post(_INSTAGRAM_POST), short=True,
             gone=_embed_error(".ebmMessage")),
        Frontend("kittygram", _path_with()),
    )),
    Site("tiktok", ("tiktok.com",), (
        Api("tiktok page data", tiktok_page, applies=lambda p: _tiktok_video(p) or _TIKTOK_PROFILE.match(p.path) is not None),
        Api("tiktok oembed", tiktok_oembed, applies=_tiktok_video),
    )),
    Site("threads", ("threads.net", "threads.com"), (
        Load("threads embed", _threads_embed,
             applies=lambda p: _THREADS_POST.match(p.path) is not None or _THREADS_SHORT.match(p.path) is not None, short=True,
             gone=_embed_error(".EmbedError")),
        Api("threads page data", threads_page, applies=_is_post(_THREADS_PROFILE)),
    )),
    Site("telegram", ("t.me", "telegram.me"), (
        Load("telegram embed", _telegram_embed, applies=_is_post(_TELEGRAM_POST), short=True,
             gone=_embed_error(".tgme_widget_message_error")),
        Load("telegram channel feed", lambda p: f"https://t.me/s/{_telegram_channel(p)}",
             applies=lambda p: _telegram_channel(p) is not None),
    )),
    Site("bluesky", ("bsky.app",), (
        Api("bluesky api", bluesky_thread, applies=_is_post(_BLUESKY_POST)),
        Api("bluesky api", bluesky_profile, applies=_is_post(_BLUESKY_PROFILE)),
    )),
    Site("linkedin", (), (
        Api("linkedin guest job api", linkedin_job, applies=lambda p: _linkedin_job(p) is not None),
        Api("linkedin guest job search", linkedin_jobs,
            applies=lambda p: _linkedin_search(p) and _linkedin_job(p) is None),
        Load("linkedin itself", _identity, applies=lambda p: _linkedin_job(p) is not None or _linkedin_search(p)),
    ), match=_linkedin),
    Site("quora", (), (
        Api("quora page data", quora_page, applies=lambda p: p.path.strip("/").count("/") == 0 and p.path.strip("/") != ""),
        Frontend("quetre", _path_with()),
    ), match=lambda url: re.search(r"(^|\.)quora\.com$", (urlsplit(url).hostname or "").lower()) is not None),
    Site("imdb", ("imdb.com",), (
        Api("imdb graphql api", imdb_page,
            applies=lambda p: _IMDB_TITLE.match(p.path) is not None or _IMDB_NAME.match(p.path) is not None),
        Frontend("libremdb", _path_with()),
    )),
    Site("kinopoisk", ("kinopoisk.ru",), (
        Api("kinopoisk itself", kinopoisk_page, applies=lambda p: kinopoisk_title(p) is not None),
    )),
    Site("pinterest pin", (), (
        Api("pinterest widget api", pinterest_pin),
        Load("pinterest itself", _identity),
    ), words_in_text=False, match=_pinterest),
    Site("weibo", ("weibo.com", "weibo.cn"), (
        Api("weibo mobile api", weibo_page,
            applies=lambda p: _weibo_status(p) is not None or _weibo_user(p) is not None),
    )),
    Site("bilibili", ("bilibili.com",), (
        Api("bilibili api", bilibili_video, applies=_is_post(_BILIBILI_VIDEO)),
    )),
    Site("hacker news", ("news.ycombinator.com",), (
        Api("algolia hn api", hn_page, applies=lambda p: _hn_item(p) is not None),
        Load("hacker news itself", _identity, applies=lambda p: _hn_item(p) is not None),
    )),
    Site("medium", ("medium.com",), (
        Load("medium itself", _identity, thin_is_weak=True),
        Frontend("libMedium", _path_with()),
    )),
    Site("substack", (), (
        Api("substack post api", substack_post),
        Load("substack itself", _identity),
    ), match=_substack),
    Site("stack exchange", (), (
        Api("stack exchange api", stackexchange),
    ), match=lambda url: stackexchange_target(url) is not None),
    Site("code file", (), (
        Load("raw file", lambda p: raw_file_url(p.geturl())),
    ), match=lambda url: raw_file_url(url) is not None),
    Site("github repository", (), (
        Api("github api", github_repo),
        Load("github itself", _identity),
    ), match=lambda url: _github_repo(urlsplit(url)) is not None),
    Site("github issue", (), (
        Api("github api", github_issue),
        Load("github itself", _identity),
    ), match=lambda url: _github_issue(url) is not None),
    Site("gitee", ("gitee.com",), (
        Api("gitee api", gitee_api, applies=lambda p: _gitee_parts(p) is not None),
    )),
    Site("naver blog", ("blog.naver.com",), (
        Load("naver blog mobile page", lambda p: "https://m.blog.naver.com/{}/{}".format(*_naver_blog_post(p)),
             applies=lambda p: _naver_blog_post(p) is not None),
    )),
    Site("crates.io", ("crates.io",), (
        Api("crates.io api", crates_page, applies=lambda p: _CRATE.match(p.path) is not None),
    )),
    Site("amazon product", (), (
        Api("amazon product page", amazon_product),
    ), words_in_text=False, match=lambda url: amazon_asin(url) is not None),
    Site("airbnb room", (), (
        Api("airbnb room data", airbnb_room),
    ), words_in_text=False, match=lambda url: airbnb_room_url(url) is not None),
    Site("pubmed", ("pubmed.ncbi.nlm.nih.gov",), (
        Api("ncbi e-utilities", pubmed_record, applies=lambda p: _PUBMED_ID.match(p.path) is not None),
    )),
    # an article's page and its pdf: a javascript cookie wall, read by the jina reader only (2026-11-28)
    Site("pmc", (), (
        Api("ncbi e-utilities (pmc jats)", pmc_record),
    ), match=lambda url: pmc_article(url) is not None),
    # an article page only: a pub2web journal's other pages (a table's, brepols' /doi/ links) are read as
    # any publisher's page, the open copy behind them included
    Site("pub2web", (), (
        Api("pub2web full text", pub2web_article),
    ), match=_pub2web),
    # any other server whose paths look like mastodon's (/@user, /@user/<id>):
    # its own api first, the page itself when it is no mastodon server.
    # last, so every site above keeps its own /@ paths (medium, tiktok, ...)
    Site("mastodon", (), (
        Api("mastodon api", mastodon_page),
        Load("the page itself", _identity),
    ), match=_mastodon),
)

# host prefixes that pick a variant of the same site
_VARIANTS = ("www.", "m.", "mobile.", "old.", "new.", "np.")


def _host(url):
    host = (urlsplit(url).hostname or "").lower()
    for prefix in _VARIANTS:
        if host.startswith(prefix):
            return host[len(prefix):]
    return host


def match(url):
    """the site `url` belongs to, or None."""
    host = _host(url)
    return next((s for s in SITES if (s.match(url) if s.match else host in s.hosts)), None)


def applicable(site, url):
    """the site's routes that can read this kind of url, in order."""
    parts = urlsplit(url)
    return [route for route in site.routes if route.applies(parts)]
