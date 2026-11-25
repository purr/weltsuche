"""darksearch, a curated onion directory with a search, through tor
(onion.py). a result names its site by its onion host only."""

from selectolax.lexbor import LexborHTMLParser

from .. import onion
from .common import ParseError, settle, text

NAME = "darksearch"
HOME = "http://darkzqtmbdeauwq5mzcmgeeuhet42fhfjj4p5wbak3ofx2yqgecoeqyd.onion/"
URL = HOME + "search"
ONION = True


def parse(html):
    tree = LexborHTMLParser(html)
    hits = []
    for node in tree.css(".single-res"):
        host = text(node.css_first(".onion"))
        if not host:
            continue
        hits.append({"title": text(node.css_first(".title")), "url": f"http://{host}/",
                     "snippet": text(node.css_first(".desc"))})
    if not hits:
        if "no results found" in text(tree.body).lower():
            return []
        if len(html) > 20000:
            raise ParseError("no .single-res on a full page")
    return hits


async def search(http, query, lang, region, n):
    resp = await onion.of(http).engine_page(NAME, URL, lang=lang, params={"q": query}, referer=HOME,
                                            wait_s=onion.ENGINE_WAIT_S)
    return settle(resp, parse, query)[:n]
