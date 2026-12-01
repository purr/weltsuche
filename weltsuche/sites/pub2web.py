"""pub2web journals (eurosurveillance, the microbiology society, annual
reviews and others on ingenta's platform): an article page is a shell whose
script puts the article in. its #itemFullTextId names the article's fragment
in data-fullTexturl; that address answers with a signed docserver address,
and the docserver with the article's html, each table in it a caption whose
rows sit on the table's own page (/content/table/<doi>.t1). seen live on
eurosurveillance 2026-11-28: the fragment's table 1 was its caption, the
table page the e gene's rows. read here as the script reads it, each table
put in place, on the same host and in the same session; without a fragment
for a guest (a paywalled article), the open copy (papers.open_copy)."""

import asyncio
import re
from urllib.parse import urljoin, urlsplit

from curl_cffi.requests.exceptions import RequestException
from selectolax.lexbor import LexborHTMLParser

from .. import fetch, net, papers
from ..models import Page
from ..text import decode_html, strip, visible_text
from .common import ApiError, _html, _request

# an article's address: /content/<doi>, /content/journal/<code>/<doi> or
# /content/journals/[<code>/]<doi>. its table and figure pages
# (/content/table/<doi>.t1) are no article
ARTICLE = re.compile(r"^/content/(?:journals?/(?:[\w.-]+/)?)?10\.\d{4,9}/\S+$", re.I)

# tables read from their pages for one article, at most
TABLES_MAX = 20
# the open copy of an article without a fragment is looked for this long at
# most, within what the fetch's race of routes has left (fetch.route_left)
OPEN_COPY_S = 60

# what the script asks for the fragment with: an xhr of the article page
_XHR = {"Accept": "text/html, */*; q=0.01", "X-Requested-With": "XMLHttpRequest"}
# the fragment's chrome: every section's "go to section" menu, figure
# thumbnails ("click to view"), affiliation marks, the affiliations and the
# correspondence footnote, and the issn and doi block the page's head repeats
_CHROME = (".dropDownMenu, .menuButton, .clearer, .image, .au-label, ul.affiliations, .author-footnote, "
           "ul.article-header-metadata")


def article(url):
    """whether `url` is an article page of a pub2web journal (papers.PUB2WEB)."""
    parts = urlsplit(url)
    host = (parts.hostname or "").lower().removeprefix("www.")
    return host in papers.PUB2WEB and ARTICLE.match(parts.path) is not None


def fragment_url(html):
    """the address #itemFullTextId names for the article's fragment, "" when
    the page names none (a guest gets none for a paywalled article)."""
    node = LexborHTMLParser(html).css_first("#itemFullTextId[data-fullTexturl]")
    # the parser keeps an attribute's name in lower case
    return (node.attributes.get("data-fulltexturl") or "").strip() if node is not None else ""


def _rows(table_html):
    """the rows of the first table of a table page, a line each, its cells
    between bars; None for a page without a table."""
    table = LexborHTMLParser(table_html).css_first(".table-container table") or \
        LexborHTMLParser(table_html).css_first("table")
    if table is None:
        return None
    rows = []
    for tr in table.css("tr"):
        cells = [" ".join(c.text(deep=True, separator=" ").split()) for c in tr.css("th, td")]
        if any(cells):
            rows.append("| " + " | ".join(cells) + " |")
    return "\n".join(rows)


def article_text(fragment, tables, authors=()):
    """the text of a docserver fragment with its chrome left out, each
    table's rows (tables: data-webId -> rows) after its caption, and
    `authors` (the page's citation tags) in place of an author list that
    names none: annual reviews' lists "; ; ; " (seen live 2026-11-28)."""
    tree = LexborHTMLParser(fragment)
    body = tree.body or tree.root
    strip(body, _CHROME)
    for listed in body.css("ul.authors"):
        if authors and not any(c.isalpha() for c in listed.text(deep=True)):
            listed.replace_with("; ".join(authors))
    # a reference's own line breaks: annual reviews indents the link in each, and "(Table 1)" came back as
    # "(", "Table 1" and ")" on three lines (seen live 2026-11-28)
    for ref in body.css(".xref"):
        ref.replace_with(" ".join(ref.text(deep=True).split()))
    for holder in body.css("[data-webId]"):
        rows = tables.get(holder.attributes.get("data-webid") or "")
        if rows:
            caption = " ".join(holder.text(deep=True, separator=" ").split())
            holder.replace_with(f"\n{caption}\n{rows}\n")
    return visible_text(body.html or "")


async def _xhr(rt, url, lang, referer):
    """(status, text) of a request the page's script makes on its own host,
    right after the page: no gap of its own."""
    resp = await _request(rt, "GET", url, lang=lang, referer=referer, extra_headers=_XHR, spaced=False)
    return resp.status_code, decode_html(resp.content or b"", resp.headers.get("content-type") or "")


def _same_host(url, base):
    if (urlsplit(url).hostname or "").lower() != (urlsplit(base).hostname or "").lower():
        raise ApiError(f"the fragment leads off the article's host ({urlsplit(url).hostname})")
    return url


async def _fragment(rt, page_url, fragment, lang):
    """(the article's html, the fragment's address) through its fragment:
    the signed docserver address its answer names, then the docserver."""
    asked = _same_host(urljoin(page_url, fragment), page_url)
    status, answer = await _xhr(rt, asked, lang, page_url)
    if status != 200:
        raise ApiError(f"the fragment answered http {status}", status)
    signed = answer.strip()
    if signed.startswith(("http://", "https://", "/")) and "<" not in signed:
        status, answer = await _xhr(rt, _same_host(urljoin(asked, signed), page_url), lang, page_url)
        if status != 200:
            raise ApiError(f"the fragment's docserver answered http {status}", status)
    if not answer.strip():
        raise ApiError("the fragment answered with an empty body", 200)
    return answer, asked


async def _table(rt, page_url, web_id, lang):
    """the rows of one table from its page; ("", why, may pass) when it fails."""
    try:
        status, html = await _xhr(rt, _same_host(urljoin(page_url, web_id), page_url), lang, page_url)
    except (RequestException, net.Blocked, ApiError) as e:
        said = net.describe(e) if isinstance(e, RequestException) else str(e)
        return "", said, isinstance(e, RequestException)
    if status != 200:
        return "", f"http {status}", status == 429 or status >= 500
    rows = await asyncio.to_thread(_rows, html)
    if rows is None:
        return "", "no table on its page", False
    # annual reviews' table 2 of annurev-pharmtox-032823-122811 marks its cells with pictures (seen live 2026-11-28)
    return (rows, "", False) if rows else ("", "its cells hold pictures, no text", False)


async def pub2web_article(rt, url, lang):
    """a pub2web article as its page's script reads it: the fragment, its
    tables in place; the open copy for a page without a fragment."""
    status, final, html = await _html(rt, url, lang)
    if status != 200:
        raise ApiError(f"http {status}", status)
    # the shell's text through fetch's bounded extraction, as the paper tool reads article pages
    shell_page = await papers._extracted_article(html, final)
    shell, kind = shell_page.text, shell_page.kind
    meta, fragment = await asyncio.to_thread(lambda: (papers.page_meta(html), fragment_url(html)))
    authors = meta.get("authors") or []
    head = dict(url=url, status=200, content_type="text/html", title=meta.get("title", ""), date=meta.get("date", ""),
                author=", ".join(authors[:3]) + (" et al." if len(authors) > 3 else ""),
                sitename=meta.get("journal", ""))
    page = Page(**head, via=final if final != url else "", kind=kind, text=shell)
    if fragment:
        try:
            body, asked = await _fragment(rt, final, fragment, lang)
        except (RequestException, net.Blocked, ApiError) as e:
            said = net.describe(e) if isinstance(e, RequestException) else str(e)
            page = page.with_note(f"the article's pub2web fragment could not be read ({said})")
        else:
            ids = list(dict.fromkeys(
                n.attributes.get("data-webid") for n in LexborHTMLParser(body).css('[data-webId^="/content/table/"]')))
            got = await asyncio.gather(*(_table(rt, final, i, lang) for i in ids[:TABLES_MAX]))
            tables = {i: rows for i, (rows, _, _) in zip(ids, got) if rows}
            notes = ["read as the page's script reads it: the article from its pub2web fragment"
                     + (f", {len(tables)} of {len(ids)} tables put in place from their table pages" if ids else "")]
            notes += [f"table {i.rsplit('.', 1)[-1]} could not be read ({why}); its caption stands in its place"
                      for i, (_, why, _) in zip(ids, got) if why]
            if len(ids) > TABLES_MAX:
                notes.append(f"tables past the first {TABLES_MAX} (TABLES_MAX) keep their captions only")
            text = await asyncio.to_thread(article_text, body, tables, authors)
            return Page(**head, via=asked, kind="article", text=text, notes=notes,
                        partial=any(passing for _, _, passing in got))
    if papers.wants_copy(url, page):
        if not fragment:
            # a guest gets no fragment of a paywalled article (benthamdirect's 10.2174/1381612825666190716110919,
            # seen live 2026-11-28): the page's script has no article to put in, so its line goes, and the open copy
            # neither renders the page in the browser nor says a browser would put the article in
            page = page.model_copy(update={"text": papers.SCRIPT_LOADED.sub("", page.text).strip()}).with_note(
                "the article page names no full text for a guest (no pub2web fragment): a paywalled article's "
                "abstract page")
        return await papers.open_copy(rt, url, lang, page, fetch.route_left(OPEN_COPY_S))
    return page
