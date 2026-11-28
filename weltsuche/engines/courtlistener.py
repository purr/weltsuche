"""courtlistener, the free law project's archive of us court opinions
(federal and state, millions of them), searched through its own results
page. its rest api wants a token for search (v4: 401 "authentication
credentials were not provided", v3: 403 for anonymous users, 2026-11-25),
and its atom feed of a search is sorted by date only; the results page is
open and ranked by relevance. a hit is one opinion: court and year, date
filed, status, citations, docket number and the matching passage."""

from urllib.parse import urljoin

from selectolax.parser import HTMLParser

from .common import ParseError, settle, text

NAME = "courtlistener"
HOME = "https://www.courtlistener.com/"

# the meta-data headers of a result kept in its snippet, in this order
_KEPT = ("Date Filed:", "Status:", "Citations:", "Docket Number:")


def parse(html):
    tree = HTMLParser(html)
    hits = []
    for art in tree.css("article"):
        a = art.css_first("h3 a[href]")
        if a is None:
            continue
        # the result link carries the query (?q=...&type=o); the opinion's own address is without it
        url = urljoin(HOME, (a.attributes.get("href") or "").split("?")[0])
        facts = {}
        for block in art.css("div.inline-block"):
            head, value = block.css_first(".meta-data-header"), block.css_first(".meta-data-value")
            if head is not None and value is not None:
                facts[text(head).strip()] = text(value)
        cited = next((text(x) for x in art.css("a[href^='/?q=cites']")), "")
        passage = " ".join(text(p) for p in art.css(".col-md-offset-half p") if text(p) not in ("Lead Opinion",))
        parts = [f"{k.rstrip(':').lower()} {facts[k]}" for k in _KEPT if facts.get(k)] + [cited.lower(), passage]
        hits.append({"title": text(a), "url": url, "snippet": " · ".join(p for p in parts if p)})
    # its page when nothing matches: "Your search — ... — had no results."
    if not hits and len(html) > 40000 and "had no results" not in html:
        raise ParseError("no <article> results on a full page")
    return hits


async def search(http, query, lang, region, n):
    resp = await http.get(NAME, HOME, lang="en", referer=HOME, params={"q": query, "type": "o"}, check=False)
    return settle(resp, parse, query)[:n]
