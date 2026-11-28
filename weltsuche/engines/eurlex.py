"""eur-lex, the european union's law: treaties, regulations, directives,
decisions, the case law of the court of justice and the general court
(curia's judgments and opinions are in it), preparatory acts and the
official journal, through eur-lex's own quick search (html, no login). it
searches and answers in each of the 24 official languages. a hit is one
document: its celex number, form, author, date, legal status and journal
reference; the link reads the text in the query's language."""

from urllib.parse import urlencode

from selectolax.parser import HTMLParser

from .common import ParseError, settle, text

NAME = "eurlex"
HOME = "https://eur-lex.europa.eu/"
URL = "https://eur-lex.europa.eu/search.html"
DOC = "https://eur-lex.europa.eu/legal-content/{}/TXT/?uri=CELEX:{}"

# the official languages eur-lex is searched in; any other is searched in english
LANGS = frozenset("bg es cs da de et el en fr ga hr it lv lt hu mt nl pl pt ro sk sl fi sv".split())
_KEPT = ("Form:", "Author:", "Date of document:")
# eur-lex's page when nothing matches; its labels stay english whatever
# language is searched (the interface follows the session, 2026-11-25)
_NONE = "No results found."


def _facts(box):
    out = {}
    for dl in box.css("div.SearchResultData dl"):
        for dt in dl.css("dt"):
            dd = dt.next
            while dd is not None and dd.tag != "dd":
                dd = dd.next
            if dd is not None:
                out.setdefault(text(dt).strip(), text(dd))
    return out


def parse(html, lang="en"):
    tree = HTMLParser(html)
    hits = []
    for box in tree.css("div.SearchResult"):
        a = box.css_first("h2 a.title")
        if a is None:
            continue
        facts = _facts(box)
        celex = facts.get("CELEX number:", "")
        url = DOC.format(lang.upper(), celex) if celex else a.attributes.get("name") or ""
        status = box.css_first(".DocStatus")
        journal = box.css_first("p.textUnderTitle i")
        parts = [f"CELEX {celex}" if celex else "", *(facts[k] for k in _KEPT if facts.get(k)),
                 text(status) if status is not None else "",
                 # the journal reference without its list of languages
                 text(journal).split(" (")[0] if journal is not None else ""]
        hits.append({"title": text(a), "url": url, "snippet": " · ".join(p for p in parts if p)})
    if not hits and _NONE not in html and len(html) > 60000:
        raise ParseError("no div.SearchResult on a full page")
    return hits


def search_lang(lang):
    return lang if lang in LANGS else "en"


def query_params(query, lang):
    return {"scope": "EURLEX", "text": query, "lang": lang, "type": "quick", "qid": "1"}


async def search(http, query, lang, region, n):
    lang = search_lang(lang)
    resp = await http.get(NAME, URL, lang=lang, referer=HOME, check=False, params=query_params(query, lang))
    return settle(resp, lambda html: parse(html, lang), query)[:n]


def browser_url(query, lang, region, params=None):
    """the quick search's results page, for the real browser when every
    profile meets aws waf's javascript challenge (http 202, seen for a fresh
    session under all six on 2026-11-28): without it nothing was tried, and
    the legal set of a german search, rechtsinformationen and eurlex, lost
    eurlex for BREAKER_BLOCK_S (review 2026-11-27). parse reads it with its
    default language, so its links open the english text."""
    return f"{URL}?{urlencode(query_params(query, search_lang(lang)))}"
