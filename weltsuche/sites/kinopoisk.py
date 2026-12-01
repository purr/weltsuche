"""kinopoisk: a film, series or person page past yandex's sso redirect, read
from the page's schema.org data and its table of facts."""

import asyncio
import json
import re
from urllib.parse import urlsplit

from selectolax.parser import HTMLParser

from ..text import decode_html
from .common import ApiError, _line, _n, _request, _wall, data_page

_KINOPOISK_PAGE = re.compile(r"^/(film|series|name)/(\d+)/?$")
_KINDS = {"Movie": "film", "TVSeries": "series", "Person": "person"}

# a new visitor's answers: the error page that hands out the visitor's
# cookies, the sso redirect, the page (kinopoisk_page)
KINOPOISK_TRIES = 3

# a value's text is joined from its links and spans: "Актер , Продюсер",
# "2011 ( 8 сезонов )" read "Актер, Продюсер" and "2011 (8 сезонов)"
_BEFORE = re.compile(r"\s+([,;:)»])")
_AFTER = re.compile(r"([(«])\s+")


def kinopoisk_title(parts):
    """(kind, id) of a kinopoisk film, series or person address, else None."""
    m = _KINOPOISK_PAGE.match(parts.path)
    return (m.group(1), m.group(2)) if m else None


def _passport(url):
    host = (urlsplit(url).hostname or "").lower()
    return host == "passport.yandex.ru" or host.endswith(".passport.yandex.ru")


def _fact(node):
    text = " ".join(node.text(separator=" ").split())
    return _AFTER.sub(r"\1", _BEFORE.sub(r"\1", text))


def kinopoisk_text(html):
    """(title, text) of a kinopoisk film, series or person page: its
    schema.org entry for the name, ratings, cast and synopsis, and its table
    of facts (year, countries, crew, budget, premieres; a person's career
    and birth), each row as the page labels it. None when the page has
    neither."""
    tree = HTMLParser(html)
    entry = {}
    for script in tree.css('script[type="application/ld+json"]'):
        try:
            data = json.loads(script.text() or "")
        except (ValueError, RecursionError):
            continue  # a broken entry; another may hold the film
        # schema.org allows a list of types, which no dict key can be
        if isinstance(data, dict) and isinstance(data.get("@type"), str) and data["@type"] in _KINDS:
            entry = data
            break
    # each row of facts is a block with a test id and two blocks in it, the
    # label and the value (seen 2026-11-28 on film, series and person pages)
    rows = []
    for row in tree.css("div[data-test-id]"):
        cells = [_fact(c) for c in row.iter() if c.tag == "div"]
        if len(cells) == 2 and all(cells):
            rows.append(f"{cells[0]}: {cells[1]}")
    if not entry and not rows:
        return None
    name, original = _line(entry.get("name")), _line(entry.get("alternativeHeadline") or entry.get("alternateName"))
    title = name + (f" ({original})" if original and original != name else "")
    rating = entry.get("aggregateRating") if isinstance(entry.get("aggregateRating"), dict) else {}
    imdb = tree.css_first(".film-sub-rating")
    spans = imdb.css("span") if imdb is not None else []
    top = next((a.attributes.get("aria-label") or "" for a in tree.css("a[href*='top250'][aria-label]")), "")
    facts = [_KINDS.get(entry.get("@type"), ""), _line(entry.get("datePublished")),
             f"{entry['timeRequired']} min" if str(entry.get("timeRequired") or "").isdigit() else "",
             _line(entry.get("contentRating")),
             f"kinopoisk {rating['ratingValue']}/10 ({_n(rating.get('ratingCount'))} votes)" if rating.get("ratingValue") else "",
             f"{_line(spans[0].text())} ({_line(spans[1].text())})" if len(spans) >= 2 else "", _line(top)]
    actors = [_line(a.get("name")) for a in entry.get("actor") or [] if isinstance(a, dict) and a.get("name")]
    lines = [title or "kinopoisk", " · ".join(f for f in facts if f), *rows,
             f"cast: {', '.join(actors)}" if actors else ""]
    lines = [line for line in lines if line]
    if _line(entry.get("description")):
        lines += ["", _line(entry["description"])]
    return title, "\n".join(lines)


async def kinopoisk_page(rt, url, lang):
    """a kinopoisk film, series or person page from kinopoisk itself. a new
    visitor's first answer is a redirect to yandex's sso page
    (sso.passport.yandex.ru/push, a javascript page) that sets
    disable_server_sso_redirect, and with that cookie the page itself
    answers; a visitor without any of its cookies gets an error page first
    (http 504, "Матрица перезагружается") that hands them out (both seen
    2026-11-28). so the sso redirect is not followed and the page is asked
    again, KINOPOISK_TRIES times at most."""
    kind, ident = kinopoisk_title(urlsplit(url))
    target = f"https://www.kinopoisk.ru/{kind}/{ident}/"
    bounced = False
    for attempt in range(KINOPOISK_TRIES):
        resp = await _request(rt, "GET", target, lang=lang, document=True, allow_redirects=False, spaced=attempt == 0)
        if 300 <= resp.status_code < 400 and _passport(resp.headers.get("location") or ""):
            bounced = True
        elif not (resp.status_code >= 500 and attempt == 0):
            break
    else:
        raise ApiError("kinopoisk kept sending this client to yandex's sso page; the page is not readable without it", 403)
    if 300 <= resp.status_code < 400:
        # a move on kinopoisk itself, followed
        resp = await _request(rt, "GET", target, lang=lang, document=True, spaced=False)
    final = str(resp.url)
    if _passport(final):
        raise ApiError("kinopoisk sent this client to yandex's sso page again; the page is not readable without it", 403)
    if resp.status_code != 200:
        wall = _wall(resp, resp.status_code)
        if wall:
            raise wall
        raise ApiError(f"http {resp.status_code}" + (f": kinopoisk has no {kind} {ident}" if resp.status_code == 404 else ""),
                       resp.status_code)
    html = decode_html(resp.content or b"", resp.headers.get("content-type") or "")
    read = await asyncio.to_thread(kinopoisk_text, html)
    if read is None:
        wall = _wall(resp, 200)
        if wall:
            raise wall
        raise ApiError(f"kinopoisk's page of {kind} {ident} carries neither its schema.org data nor its table of facts "
                       "(the page changed?)")
    title, text = read
    notes = ["read from kinopoisk's own page: its schema.org data and its table of facts"]
    if bounced:
        notes.append("its first answer was a redirect to yandex's sso page; the cookie that set let the page through")
    return data_page(url, final, text, notes, title=title, sitename="kinopoisk")
