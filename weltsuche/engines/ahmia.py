"""ahmia, the onion search engine of the tor project's circle, through tor at
its own onion address (onion.AHMIA_ONION): its clear-web site would tie this
machine's address to its onion searches. it filters csam itself, and every
hit passes onion.py's screen too (ONION). its search page wants a token from
its front page, a hidden field whose name and value both change (ahmia-site's
views.py, rotating_field_names and generate_token, read 2026-10-31; still so,
seen live 2026-11-25); without it the search redirects home."""

import re
from urllib.parse import unquote

from selectolax.lexbor import LexborHTMLParser

from .. import onion
from .common import SINCE_DAYS, ParseError, settle, text

NAME = "ahmia"
HOME = onion.AHMIA_ONION
URL = HOME + "search/"
# its hits are onion addresses, screened against the abuse list (onion.py)
ONION = True
# `d`: days since the page was last seen (ahmia's filter_hits_by_time)
PARAMS = {"time": ("day", "week", "month", "year")}

_TOKEN = re.compile(r'<input type="hidden" name="([0-9a-z]+)" value="([0-9a-z]+)"')


def parse(html):
    tree = LexborHTMLParser(html)
    hits = []
    for node in tree.css("li.result"):
        a = node.css_first("h4 a")
        href = (a.attributes.get("href") or "") if a is not None else ""
        # the target is the rest of the href, as written: it is not escaped,
        # so a query of its own would split under parse_qs
        _, found, target = href.partition("redirect_url=")
        if not found:
            continue
        hits.append({"title": text(a), "url": unquote(target), "snippet": text(node.css_first("p"))})
    if not hits:
        if tree.css_first("#noResults") is not None:
            return []
        if len(html) > 20000:
            raise ParseError("no li.result on a full page")
    return hits


async def search(http, query, lang, region, n, params=None):
    site = onion.of(http)
    home = await site.engine_page(NAME, HOME, lang=lang, wait_s=onion.ENGINE_WAIT_S)
    token = _TOKEN.search(home.text)
    if token is None:
        settle(home, lambda _: [], query)  # a wall or an error page says so
        raise ParseError("no search token on ahmia's front page")
    args = {"q": query, token.group(1): token.group(2)}
    if params and params.get("time"):
        args["d"] = SINCE_DAYS[params["time"]]
    resp = await site.engine_page(NAME, URL, lang=lang, params=args, referer=HOME, spaced=False)
    return settle(resp, parse, query)[:n]
