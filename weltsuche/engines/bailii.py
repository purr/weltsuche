"""bailii, the british and irish legal information institute: case law
and legislation of england and wales, scotland, northern ireland, ireland,
the uk supreme court and privy council, and the european court of human
rights, through its own search (html, no login; the site sits behind an
anubis proof of work, which the session pays). ranked by relevance. a hit
is one judgment: its neutral citation and date, the report citations and
the court it comes from."""

import html as htmllib
from urllib.parse import urljoin

from selectolax.parser import HTMLParser

from .common import ParseError, settle, text

NAME = "bailii"
HOME = "https://www.bailii.org/"
URL = "https://www.bailii.org/cgi-bin/lucy_search_1.cgi"
# it searches the judgments' full text and a hit shows a case name: its
# real answer to "negligence duty of care" named "negligence" alone in
# every title and was rested as a decoy (2026-11-30)
HIDDEN_MATCHES = True

# bailii's page when nothing matches
_NONE = "No results found."


def parse(html):
    tree = HTMLParser(html)
    hits = []
    for li in tree.css("ol > li"):
        a = li.css_first("a[href]")
        if a is None or "format.cgi" in (a.attributes.get("href") or ""):
            continue
        # "([1983] IEHC 1, [1984} ILRM 373; From High Court of Ireland Decisions; 67 KB)". some titles
        # come escaped twice ("&amp;#8211;"), and their ";" split the line
        small = htmllib.unescape(text(li.css_first("small"))).strip("()")
        parts = [p.strip() for p in small.split(";") if p.strip() and not p.strip().endswith("KB")]
        hits.append({"title": htmllib.unescape(text(a)), "url": urljoin(HOME, a.attributes.get("href") or ""),
                     "snippet": " · ".join(p.removeprefix("From ") for p in reversed(parts))})
    if not hits and "Searching for:" in html and _NONE not in html:
        raise ParseError("a results page without its <ol> of results")
    return hits


def body(resp):
    """the page's text. bailii declares iso-8859-1 but serves titles in
    utf-8 ("BoÃ®te" for "Boîte", 2026-11-25): utf-8 when the bytes are."""
    try:
        return (resp.content or b"").decode("utf-8")
    except UnicodeDecodeError:
        return resp.text


async def search(http, query, lang, region, n):
    resp = await http.get(NAME, URL, lang="en", referer=HOME, check=False,
                          params={"query": query, "method": "boolean", "sort": "rank", "show": 10 if n <= 10 else 50})
    return settle(resp, lambda _: parse(body(resp)), query)[:n]
