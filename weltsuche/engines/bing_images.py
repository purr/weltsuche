"""bing images through the results bing's image page loads as you scroll
(images/async, html, no login). each hit is the page the image is on, with
the image's own address, its size in pixels and bing's description in the
snippet.

asked as chrome, a fresh session got an empty answer (http 200, 0 bytes) and
the full results page got dog photos for a cathedral's name, bing's decoy for a
client it distrusts; asked as safari, three searches in a row got their own
images (2026-11-26)."""

import json

from selectolax.parser import HTMLParser

from .. import net
from .common import ParseError, safe_value, settle, text

NAME = "bing_images"
HOME = "https://www.bing.com/images"
URL = "https://www.bing.com/images/async"
# safari first, the other profiles after it on a wall
PROFILE = "safari"

# bing's adlt, as in engines/bing.py: moderate is its default and not sent
SAFE = {"off": "off", "strict": "strict"}
# bing serves the results in pages of 35
PAGE = 35


def parse(html):
    tree = HTMLParser(html)
    hits = []
    for link in tree.css("a.iusc"):
        try:
            meta = json.loads(link.attributes.get("m") or "")
        except ValueError:
            meta = None
        # one tile whose m is cut or not an object is left out: it failed the
        # whole page, as drift or (m="null") as a weltsuche bug (review
        # 2026-11-27); a full page without one image is still drift below
        if not isinstance(meta, dict) or not meta.get("purl") or not meta.get("murl"):
            continue
        box = link.parent
        size = text(box.css_first(".img_info span.nowrap")) if box is not None else ""
        title = " ".join((meta.get("t") or "").split())
        desc = " ".join((meta.get("desc") or "").split())
        facts = [f"image {meta['murl']}", size.replace("×", "x"), desc if desc != title else ""]
        hits.append({"title": title, "url": meta["purl"], "snippet": " · ".join(f for f in facts if f)})
    if not hits and len(html) > 20000:
        raise ParseError("no a.iusc with an image on a full page")
    return hits


async def search(http, query, lang, region, n, params=None):
    q = {"q": query, "first": 1, "count": PAGE, "mmasync": 1, "setlang": lang}
    if region:
        q["cc"] = region.upper()
    if safe_value(SAFE, params):
        q["adlt"] = safe_value(SAFE, params)
    resp = await http.get(NAME, URL, lang=lang, referer=HOME, check=False, prefer=PROFILE, params=q)
    if resp.status_code == 200 and not resp.text:
        raise net.Blocked("bing images: an empty answer (http 200, 0 bytes), how bing turns away a client it "
                          "does not trust")
    # settle, not a parse of its own: a refusal page served with http 200 is
    # judged by its words there, and read as "no results" here it rested
    # nothing (review 2026-11-27)
    return settle(resp, parse, query)[:n]
