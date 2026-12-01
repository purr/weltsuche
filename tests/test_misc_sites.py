"""offline tests of reddit's search through redlib's search page
(sites/reddit.py) and of the gitflic engine (engines/gitflic.py).
run: uv run --frozen pytest -q tests/test_misc_sites.py"""

import json
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest
from curl_cffi.requests.exceptions import RequestException

from tests.helpers import (
    PAGES, Http, MemCache, PageResp, QueueHttp, QuietBreakers, check_renamed_and_empty, config, json_resp, run,
)
from weltsuche import frontends
from weltsuche.engines import gitflic
from weltsuche.sites import ApiError
from weltsuche.sites import kinopoisk, reddit

# a live redlib search page (redlib.zanity.net, "python asyncio", 2026-11-28),
# cut to its sort form, three posts and its footer
REDLIB = (PAGES / "redlib" / "search.html").read_text(encoding="utf-8")

FIRST = "https://www.reddit.com/r/Python/comments/1xq2x06/internals_of_asyncio/"
SECOND = "https://www.reddit.com/r/learnpython/comments/1ol75e9/asyncio_async_await_is_singlethreaded_right/"
THIRD = "https://www.reddit.com/r/learnpython/comments/hyle08/learning_asyncio_is_the_most_frustrating/"

# redlib's page for a search that found nothing (templates/search.html)
NOTHING = '<html><body><form id="search_sort"><input name="q" value="x"></form><center>No posts were found.</center></body></html>'


def test_redlib_search_reads_each_post_with_its_reddit_address():
    posts, after, notices = reddit.redlib_search(REDLIB)
    assert [p["url"] for p in posts] == [FIRST, SECOND, THIRD]
    # the flair before the title links to a search, not to the post
    assert posts[0] == {"title": "Internals of Asyncio", "url": FIRST, "subreddit": "r/Python",
                        "author": "humbulani-ndou", "score": "76", "comments": "10", "date": "2026-11-07",
                        "text": "This article is a deep dive into the internals of the asyncio Python standard library. It "
                                "is written from a debugging perspective, stepping through the code line by line. "
                                "Article: internals of asyncio"}
    assert [(p["date"], p["score"], p["comments"]) for p in posts[1:]] == [("2025-10-31", "38", "18"),
                                                                          ("2020-07-27", "33", "15")]
    assert after == "MjQ=" and notices == []


def test_redlib_search_tells_an_empty_search_from_a_page_that_is_none():
    assert reddit.redlib_search(NOTHING) == ([], "", [])
    # an image captcha served with http 200 in front of the search
    assert reddit.redlib_search("<html><head><title>Prove You're Human</title></head><body><p>I'm a scraper</p>"
                                "<img id='challenge'></body></html>") is None


@pytest.mark.parametrize("url, path", [
    ("https://www.reddit.com/search/?q=python+asyncio", "/search?q=python+asyncio&type=link"),
    # a share key stays home; restrict_sr, sort and t go along
    ("https://old.reddit.com/r/Python/search?q=asyncio&restrict_sr=1&sort=new&t=week&share_id=abc",
     "/r/Python/search?q=asyncio&restrict_sr=1&sort=new&t=week&type=link"),
    ("https://www.reddit.com/search/?q=a&type=posts", "/search?q=a&type=link"),
    # communities, people, no query, no search at all: not this route's
    ("https://www.reddit.com/search/?q=python&type=sr", None),
    ("https://www.reddit.com/search/?q=python&type=user", None),
    ("https://www.reddit.com/search/?q=+", None),
    ("https://www.reddit.com/r/Python/", None),
    ("https://www.reddit.com/r/Python/comments/1xq2x06/internals_of_asyncio/", None),
])
def test_which_reddit_addresses_redlib_searches(url, path):
    assert reddit._reddit_search(urlsplit(url)) == path


CLOUDFLARE = ("<html><head><title>Just a moment...</title></head><body><script>window._cf_chl_opt={cvId:'3'}</script>"
              "</body></html>")


def _rt(instances, answer, **over):
    held = {frontends.LIST_CACHE_KEY: {"redlib": {"clearnet": instances}}}
    return SimpleNamespace(config=config(FRONTENDS_PREFERRED={}, **over), cache=MemCache(held),
                           breakers=QuietBreakers(), http=Http(answer))


def _redlib_error(status, said):
    return PageResp(status, f'<html><body><div id="error"><h1>{said}</h1></div></body></html>')


def _instances_answer(url):
    host = urlsplit(url).hostname
    if host == "wall.example":
        return PageResp(403, CLOUDFLARE)
    if host == "refused.example":
        return _redlib_error(404, "Reddit blocked this request (403 Forbidden)")
    if host == "limited.example":
        return _redlib_error(404, "DynamicSearch returned 429 Too Many Requests")
    if host == "gone.example":
        return _redlib_error(404, "Subreddit not found")
    if host == "down.example":
        raise RequestException("Failed to perform, curl: (7) Failed to connect to down.example port 443")
    if host == "captcha.example":
        return PageResp(200, CAPTCHA)
    return PageResp(200, NOTHING if "after=" in url else REDLIB)


# redlib.thepixora.com's answer to every search (2026-11-28), its text cut
CAPTCHA = ("<html><head><title>Prove You're Human</title></head><body><p>I'm a scraper</p>"
           "<p>Click the dog's NOSE.</p><img id='challenge'></body></html>")

INSTANCES = ["https://wall.example", "https://refused.example", "https://limited.example", "https://gone.example",
             "https://down.example", "https://captcha.example", "https://good.example"]


def test_a_reddit_search_is_read_off_the_first_redlib_instance_that_answers():
    rt = _rt(INSTANCES, _instances_answer)
    page = run(reddit.reddit_redlib(rt, "https://www.reddit.com/search/?q=python+asyncio", "en"))
    assert page.text.split("\n")[:5] == [
        "reddit search: python asyncio", "",
        "1. Internals of Asyncio (r/Python · u/humbulani-ndou · score 76 · 10 comments · 2026-11-07)",
        f"   {FIRST}",
        "   This article is a deep dive into the internals of the asyncio Python standard library. It is written from "
        "a debugging perspective, stepping through the code line by line. Article: internals of asyncio"]
    assert f"   {THIRD}" in page.text and page.via == "https://good.example/search?q=python+asyncio&type=link"
    assert page.notes[0] == "read through good.example, a public redlib frontend for reddit (its search page)"
    assert page.notes[1].startswith("6 redlib instances failed first: wall.example: blocked by ")
    assert ("refused.example: http 404: Reddit blocked this request (403 Forbidden); limited.example: http 404: "
            "DynamicSearch returned 429 Too Many Requests; gone.example: http 404: Subreddit not found; "
            "down.example: network error: ") in page.notes[1]
    assert page.notes[1].endswith("captcha.example: http 200, no redlib search page (\"Prove You're Human\")")
    assert page.notes[2:] == ["3 posts; fetch a post's url for its text and comments"] and not page.partial
    # the instances that failed rest; a 404 that names no refusal speaks
    # about the address, and every instance would say it
    assert [name for name, _, _ in rt.breakers.opened] == ["frontend:wall.example", "frontend:refused.example",
                                                           "frontend:limited.example", "frontend:down.example",
                                                           "frontend:captcha.example"]
    # the next page by the page's own cursor, from the instance that answered
    assert [u for u, _ in rt.http.sent][-2:] == ["https://good.example/search?q=python+asyncio&type=link",
                                                  "https://good.example/search?q=python+asyncio&type=link&after=MjQ="]
    assert all(kw.get("cookies") is None for _, kw in rt.http.sent)


def test_a_redlib_search_names_every_instance_when_none_answers():
    rt = _rt(INSTANCES[:2], _instances_answer, SAFE_SEARCH="off")
    with pytest.raises(ApiError) as e:
        run(reddit.reddit_redlib(rt, "https://www.reddit.com/r/Python/search?q=asyncio&restrict_sr=1", "en"))
    assert str(e.value).startswith("no redlib instance answered the search: wall.example: blocked by ")
    assert str(e.value).endswith("; refused.example: http 404: Reddit blocked this request (403 Forbidden)")
    # safe search off: redlib is asked to show nsfw posts
    assert [kw["cookies"] for _, kw in rt.http.sent] == [{"show_nsfw": "on"}] * 2


def test_a_redlib_search_that_found_nothing_or_lost_its_next_page_is_partial():
    rt = _rt(["https://good.example"], lambda url: PageResp(200, NOTHING))
    page = run(reddit.reddit_redlib(rt, "https://www.reddit.com/search/?q=qwxzv+plokm", "en"))
    assert page.text == "reddit search: qwxzv plokm\n\nno posts found" and page.partial
    assert page.notes[-1] == "the instance found no posts"

    rt = _rt(["https://good.example"], lambda url: PageResp(503, "<p>busy</p>") if "after=" in url else PageResp(200, REDLIB))
    page = run(reddit.reddit_redlib(rt, "https://www.reddit.com/search/?q=python+asyncio", "en"))
    assert page.partial and "the next posts could not be loaded (http 503)" in page.notes
    assert page.notes[-1] == "3 posts; redlib lists more on its next page; fetch a post's url for its text and comments"


# -- gitflic --------------------------------------------------------------------------------

# gitflic's project search for "телеграм бот" (2026-11-28), cut to three
# projects, the uuids replaced
GITFLIC = (PAGES / "gitflic" / "search.json").read_text(encoding="utf-8")


def test_gitflic_reads_its_own_project_search_best_matches_first():
    http = QueueHttp(json_resp(200, GITFLIC))
    hits = run(gitflic.search(http, "телеграм бот", "ru", None, 10))
    assert hits == [
        # a display title that only differs in case from the address says nothing more
        {"title": "cactusmanres/telegram_bot_calendar", "url": "https://gitflic.ru/project/cactusmanres/telegram_bot_calendar",
         "snippet": "Телеграм Бот с функцией календаря · ★0 · Python · updated 8 months ago"},
        # one that does is the only russian of the hit
        {"title": "qwertyzxcv/telegram-bot-dlya-rabotnikov-raznyh-firm",
         "url": "https://gitflic.ru/project/qwertyzxcv/telegram-bot-dlya-rabotnikov-raznyh-firm",
         "snippet": "Телеграм бот для работников разных фирм · ★0 · Markdown · updated 1 year ago"},
        {"title": "otto/telegramwifirelaypc", "url": "https://gitflic.ru/project/otto/telegramwifirelaypc",
         "snippet": "Телеграм WiFiRelayPC · \"Telegram_WiFi_Relay_PC\" - Защищённая система управления ПК через Телеграм "
                    "бота. · ★0 · C++ · topics: esp8266, arduino ide, управление пк, телеграм · updated 2 years ago"},
    ]
    assert http.sent == [("https://gitflic.ru/api/search/project",
                          {"q": "телеграм бот", "page": 0, "size": 10, "sort": "score", "direction": "DESC"})]


def test_gitflic_names_archived_and_mirrored_projects_and_skips_one_without_an_address():
    answer = {"projects": {"content": [
        {"title": "x", "alias": "x", "ownerAlias": "alice", "starsCount": 3, "archived": True, "mirror": True},
        {"title": "no owner", "alias": "y"}]}}
    hits = run(gitflic.search(QueueHttp(json_resp(200, json.dumps(answer))), "x", "en", None, 5))
    assert hits == [{"title": "alice/x", "url": "https://gitflic.ru/project/alice/x", "snippet": "★3 · archived · mirror"}]


def test_gitflic_drift_and_no_match():
    check_renamed_and_empty(gitflic, {"repositories": {"content": []}},
                            {"projects": {"links": [], "content": [], "page": {"size": 5, "totalElements": 0}}})


# -- kinopoisk ------------------------------------------------------------------------------

# live pages (2026-11-28) cut to their schema.org entry, rating badges and
# table of facts: film 326 and person 7987
KP_FILM = (PAGES / "kinopoisk" / "film.html").read_text(encoding="utf-8")
KP_PERSON = (PAGES / "kinopoisk" / "person.html").read_text(encoding="utf-8")

SSO = ("https://sso.passport.yandex.ru/push?retpath=https%3A%2F%2Fwww.kinopoisk.ru%2Ffilm%2F326%2F%3Futm_referrer"
       "%3Dorganic.kinopoisk.ru&uuid=00000000-0000-4000-8000-000000000000")


def test_kinopoisk_reads_a_film_from_its_schema_org_entry_and_its_table_of_facts():
    title, text = kinopoisk.kinopoisk_text(KP_FILM)
    assert title == "Побег из Шоушенка (The Shawshank Redemption)"
    lines = text.split("\n")
    assert lines[:4] == [
        "Побег из Шоушенка (The Shawshank Redemption)",
        "film · 1994 · 142 min · MPAA R · kinopoisk 9.111/10 (1,154,608 votes) · IMDb: 9.30 (3 268 842 оценки) · "
        "топ 250. Место — 1",
        "Год производства: 1994", "Страна: США"]
    # the values the page writes as links, joined as a person reads them
    assert "Сценарий: Фрэнк Дарабонт, Стивен Кинг" in lines
    assert "Художник: Теренс Марш, Питер Лэндсдаун Смит, Элизабет МакБрайд, ..." in lines
    assert "Бюджет: $25 000 000" in lines and "Время: 2 ч 22 мин" in lines
    assert lines[-3].startswith("cast: Тим Роббинс, Морган Фриман, Боб Гантон")
    assert lines[-2] == "" and lines[-1].startswith("Бухгалтер Энди Дюфрейн обвинён в убийстве собственной жены")


def test_kinopoisk_reads_a_person_and_refuses_a_page_without_either_source():
    title, text = kinopoisk.kinopoisk_text(KP_PERSON)
    assert title == "Тим Роббинс (Tim Robbins)"
    assert text.split("\n")[:4] == ["Тим Роббинс (Tim Robbins)", "person", "Карьера: Актер, Продюсер, Режиссер, Сценарист",
                                    "Рост: 1.94 м"]
    assert "Дата рождения: 16 октября, 1958 • Весы • 68 лет" in text
    assert kinopoisk.kinopoisk_text("<html><body><p>Кинопоиск</p></body></html>") is None
    # schema.org's list of types is no entry of this reader's, and no crash
    listed = '<script type="application/ld+json">{"@type": ["Movie"], "name": "x"}</script>'
    assert kinopoisk.kinopoisk_text(listed) is None


def _kp_rt(*answers):
    queue = list(answers)
    return SimpleNamespace(config=config(), http=Http(lambda url: queue.pop(0)))


def test_kinopoisk_asks_once_more_past_the_sso_redirect_and_does_not_follow_it():
    rt = _kp_rt(PageResp(302, "", headers={"location": SSO}),
                PageResp(200, KP_FILM, url="https://www.kinopoisk.ru/film/326/"))
    page = run(kinopoisk.kinopoisk_page(rt, "https://www.kinopoisk.ru/film/326?utm_source=x", "ru"))
    assert page.text.startswith("Побег из Шоушенка (The Shawshank Redemption)\nfilm · 1994") and not page.error
    assert page.notes == ["read from kinopoisk's own page: its schema.org data and its table of facts",
                          "its first answer was a redirect to yandex's sso page; the cookie that set let the page through"]
    # the page's own address, its query left home; the sso hop is not taken
    assert [(u, kw.get("allow_redirects", True)) for u, kw in rt.http.sent] == [
        ("https://www.kinopoisk.ru/film/326/", False)] * 2


def test_kinopoisk_takes_the_error_page_a_visitor_without_its_cookies_gets_first():
    # kinopoisk's answers to a client without its cookies (2026-11-28)
    rt = _kp_rt(PageResp(504, "<title>500 - Матрица перезагружается</title>"),
                PageResp(302, "", headers={"location": SSO}),
                PageResp(200, KP_FILM, url="https://www.kinopoisk.ru/film/326/"))
    page = run(kinopoisk.kinopoisk_page(rt, "https://www.kinopoisk.ru/film/326/", "ru"))
    assert page.title == "Побег из Шоушенка (The Shawshank Redemption)" and not page.error
    assert [kw.get("allow_redirects", True) for _, kw in rt.http.sent] == [False, False, False]
    # a second error page is kinopoisk failing, not a new visitor's welcome
    rt = _kp_rt(PageResp(504, "<p>Матрица перезагружается</p>"), PageResp(504, "<p>Матрица перезагружается</p>"))
    with pytest.raises(ApiError) as e:
        run(kinopoisk.kinopoisk_page(rt, "https://www.kinopoisk.ru/film/326/", "ru"))
    assert str(e.value) == "http 504" and len(rt.http.sent) == 2


def test_kinopoisk_says_when_it_keeps_sending_to_the_sso_page_or_has_no_such_film():
    rt = _kp_rt(*[PageResp(302, "", headers={"location": SSO})] * 3)
    with pytest.raises(ApiError) as e:
        run(kinopoisk.kinopoisk_page(rt, "https://www.kinopoisk.ru/film/326/", "ru"))
    assert e.value.status == 403 and str(e.value).startswith("kinopoisk kept sending this client to yandex's sso page")
    rt = _kp_rt(PageResp(302, "", headers={"location": SSO}), PageResp(200, "<p>sso</p>", url=SSO))
    with pytest.raises(ApiError) as e:
        run(kinopoisk.kinopoisk_page(rt, "https://www.kinopoisk.ru/film/326/", "ru"))
    assert e.value.status == 403 and "yandex's sso page again" in str(e.value)
    rt = _kp_rt(PageResp(404, "<p>Страница не найдена</p>", url="https://www.kinopoisk.ru/film/1/"))
    with pytest.raises(ApiError) as e:
        run(kinopoisk.kinopoisk_page(rt, "https://www.kinopoisk.ru/film/1/", "ru"))
    assert str(e.value) == "http 404: kinopoisk has no film 1" and e.value.status == 404


@pytest.mark.parametrize("url, found", [
    ("https://www.kinopoisk.ru/film/326/", ("film", "326")),
    ("https://www.kinopoisk.ru/series/464963", ("series", "464963")),
    ("https://www.kinopoisk.ru/name/7987/", ("name", "7987")),
    ("https://www.kinopoisk.ru/film/326/reviews/", None),
    ("https://www.kinopoisk.ru/lists/movies/top250/", None),
])
def test_which_kinopoisk_addresses_the_reader_takes(url, found):
    assert kinopoisk.kinopoisk_title(urlsplit(url)) == found
