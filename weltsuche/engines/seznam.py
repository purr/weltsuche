"""seznam, the czech search engine with its own index: czech and slovak
pages that the global engines rank far down. the css classes are hashed and
change; the result links carry a stable `data-e-a="heading"`."""

from selectolax.parser import HTMLParser

from .common import ParseError, plain, settle, text

NAME = "seznam"
HOME = "https://www.seznam.cz/"
URL = "https://search.seznam.cz/"


def _own_text(block):
    """a text block's words without those of the blocks inside it."""
    html = block.html
    for inner in block.css("div[data-n-id]"):
        if inner.mem_id != block.mem_id:
            html = html.replace(inner.html, "", 1)
    return plain(html)


def _description(box):
    """a result's description: the longest of its outermost text blocks,
    read without the blocks inside them. the description block holds the
    sitelinks, a shop's rating and the "Neobsahuje <word>" note of a query
    word the page lacks, and 8 of 10 snippets ended in them (seen live
    2026-11-28); once they stood beside it, as blocks of their own."""
    blocks = box.css("div[data-n-id]")
    inner = {n.mem_id for b in blocks for n in b.css("div[data-n-id]") if n.mem_id != b.mem_id}
    return max((_own_text(b) for b in blocks if b.mem_id not in inner), key=len, default="")


def parse(html):
    """the results, those seznam marks as lacking fewer query words first,
    in its order otherwise. it marks a page without one of the words
    ("Neobsahuje fáze", a[data-e-a="missing-word"]) and ranks it as high: on
    "erdafitinib studie fáze 3" three of four saved results lacked a word,
    the one off the topic lacked "erdafitinib", and the only one with every
    word, ema's epar, came second (2026-11-28)."""
    tree = HTMLParser(html)
    found, seen = [], set()
    for a in tree.css('a[data-e-a="heading"][href]'):
        url = a.attributes.get("href") or ""
        if not url.startswith("http") or url in seen:
            continue
        seen.add(url)
        h3 = a.parent
        box = h3.parent if h3 is not None else None
        missing = len(box.css('a[data-e-a="missing-word"]')) if box is not None else 0
        found.append((missing, {"title": text(a), "url": url, "snippet": _description(box) if box is not None else ""}))
    if not found and len(html) > 60000 and "data-e-a" not in html:
        raise ParseError('no a[data-e-a="heading"] on a full page')
    return [hit for _, hit in sorted(found, key=lambda f: f[0])]


async def search(http, query, lang, region, n):
    resp = await http.get(NAME, URL, lang=lang, referer=HOME, params={"q": query}, check=False)
    return settle(resp, parse, query)[:n]
