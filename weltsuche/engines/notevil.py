"""not evil, an onion search engine, through tor (onion.py), at HOME.
checked through tor on 2026-11-28, two other doors to it were left out: the
address the clear-web page notevil.website gives (notevilugs2d6…) is on
ahmia's abuse list, and anubis (anubisrmxruiuxyw…) serves this same index,
the same hits for the same query, with ads that all link addresses on that
list."""

from selectolax.lexbor import LexborHTMLParser

from .. import onion
from .common import ParseError, settle, text

NAME = "notevil"
HOME = "http://notevilcdlnwra7bbxio2rnrrpxyecw6dvodqeelvujf66ja3ssbdcid.onion/"
URL = HOME + "search"
ONION = True


def parse(html):
    """results of its "custom-result" template: a block whose title links to
    the engine's own vote page and whose url line names the site, or an item
    that is a link to the site itself."""
    tree = LexborHTMLParser(html)
    hits = []
    for node in tree.css(".custom-result-item"):
        href = node.attributes.get("href") or ""
        url = href if node.tag == "a" and href.startswith("http") else text(node.css_first(".custom-result-url"))
        if url and "://" not in url:
            url = "http://" + url
        hits.append({"title": text(node.css_first(".custom-result-title")), "url": url,
                     "snippet": text(node.css_first(".custom-result-description"))})
    if not hits:
        if "no results" in text(tree.body).lower():
            return []
        if len(html) > 5000:
            raise ParseError("no .custom-result-item on a full page")
    return hits


async def search(http, query, lang, region, n):
    resp = await onion.of(http).engine_page(NAME, URL, lang=lang, params={"search": query}, referer=HOME,
                                            wait_s=onion.ENGINE_WAIT_S)
    return settle(resp, parse, query)[:n]
