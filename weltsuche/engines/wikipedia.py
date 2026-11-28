"""wikipedia's search api for the language edition asked for. structured json,
no parsing risk, and a good first stop when learning a topic."""

import asyncio
import html
import re
import socket
from urllib.parse import quote

from curl_cffi.requests.exceptions import DNSError

from .. import net
from .common import QueryError, answer_shape, decode_json, hits_of

NAME = "wikipedia"
HOME = None

# how much a hit counts when results from several engines are merged (1.0 is
# a web engine). wikipedia's full-text search lists any article that mentions
# a word of the query, so for a question-shaped query its hits are weak
# evidence: generic articles took ranks 2, 4 and 6 of 6 for a hebrew tariff
# query (measured 2026-09-29).
WEIGHT = 0.5

# a query of more words is not sent to wikipedia when it is one of the
# language's defaults; named by the caller, it is. its search finds only
# articles that hold every word, and the keyword lists and questions sent
# for the web engines found nothing in 1,810 of 2,490 searches (73 %, one
# host's log, 2026-10-30), from 55 % at one word to 77 % at eight. cutting a
# query to its first words only traded nothing for generic articles
MAX_WORDS = 4

_TAGS = re.compile(r"<[^>]+>")


async def _resolves(host):
    try:
        await asyncio.get_running_loop().getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    except OSError:  # gaierror included: the name does not resolve, which is the answer
        return False
    return True


# the api's error codes that are the server's state, not the query's
_BUSY = ("maxlag", "readonly")


def _api_error(error):
    """the exception for the api's error object. a RuntimeError reached the
    catch-all of engines.run as a weltsuche bug (review 2026-11-25)."""
    error = error if isinstance(error, dict) else {"info": error}
    code = str(error.get("code") or "")
    what = f"wikipedia api error {code or 'without a code'}: {error.get('info') or ''}".rstrip(": ")
    if code == "ratelimited":
        return net.RateLimited(what)
    if code in _BUSY or code.startswith("internal_api_error"):
        return net.Unavailable(what)
    return QueryError(what)


def to_hit(item, lang):
    title = item.get("title", "")
    return {
        "title": title,
        "url": f"https://{lang}.wikipedia.org/wiki/" + quote(title.replace(" ", "_")),
        "snippet": html.unescape(_TAGS.sub("", item.get("snippet", ""))),
    }


async def search(http, query, lang, region, n):
    url = f"https://{lang}.wikipedia.org/w/api.php"
    params = {
        "action": "query", "list": "search", "srsearch": query, "format": "json",
        "utf8": 1, "srlimit": n, "srprop": "snippet",
    }
    try:
        resp = await http.get(NAME, url, lang=lang, document=False, params=params, check=False)
    except DNSError as e:
        # no such language edition ("fil" is tl.wikipedia.org): a fault of
        # this query's language, not a reason to rest wikipedia for all. but
        # only while wikipedia itself resolves: with this machine's dns or
        # network down every name fails, and that read "there is no
        # en.wikipedia.org, rephrase" instead of a network error (2026-10-30)
        if not await _resolves("www.wikipedia.org"):
            raise
        raise QueryError(f"there is no {lang}.wikipedia.org") from e
    # a json answer has no challenge phrases to look for; a snippet mentioning
    # captcha must not park wikipedia (found in review 2026-09-29)
    net.classify(resp, query, markers=False)
    data = decode_json(resp, query)
    if "error" in data:
        raise _api_error(data["error"])
    with answer_shape():
        return hits_of(NAME, data.get("query", {}).get("search", []), lambda item: to_hit(item, lang))
