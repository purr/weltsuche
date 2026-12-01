"""j-stage, the japan science and technology agency's platform of japanese
journals, proceedings and reports, many with their full text, through its
webapi (atom xml, no key; a limit on simultaneous requests,
answered as ERR_003; "j-stage webapi ご利用マニュアル" ver. 2.0,
2026-03-26, read 2026-11-28). a work has a japanese and often an english
title; the one in the search language comes first.

the query goes to the full-text field, `text`: "perovskite solar cell
stability" found 188 papers there and 1 in the abstracts, "糖尿病 食事療法"
11,175 and 618 (2026-11-28); results come best score first."""

from xml.etree import ElementTree

from .. import net
from .common import ParseError, QueryError, plain, query_tokens

NAME = "jstage"
HOME = "https://www.jstage.jst.go.jp/"
API = "https://api.jstage.jst.go.jp/searchapi/do"
# the query goes to the full text, which a hit does not show: 8 of 10 hits
# for "Kolmogorov Arnold network" named none of its words (2026-11-30)
HIDDEN_MATCHES = True

_NS = {"a": "http://www.w3.org/2005/Atom", "prism": "http://prismstandard.org/namespaces/basic/2.0/"}
# the manual's status codes: a result, more results than it returns, none
_ANSWERS = ("0", "WARN_002")
_NONE = "ERR_001"


def _pair(entry, tag, lang):
    """(the text in the search language, the other) of an <en>/<ja> pair."""
    node = entry.find(f"a:{tag}", _NS)
    if node is None:
        return "", ""
    en, ja = (plain(node.findtext(f"a:{t}", "", _NS)) for t in ("en", "ja"))
    return (ja, en) if lang == "ja" else (en, ja)


def to_hit(entry, lang):
    first, other = _pair(entry, "article_title", lang)
    title = f"{first} ({other})" if first and other and first != other else first or other
    link, alt = _pair(entry, "article_link", lang)
    journal, journal_other = _pair(entry, "material_title", lang)
    names = []
    author = entry.find("a:author", _NS)
    if author is not None:
        side = author.find("a:ja" if lang == "ja" else "a:en", _NS)
        if side is None or not len(side):
            side = author.find("a:en" if lang == "ja" else "a:ja", _NS)
        names = [n.text.strip() for n in (side if side is not None else []) if n.text and n.text.strip()]
    prism = {t: (entry.findtext(f"prism:{t}", "", _NS) or "").strip()
             for t in ("volume", "number", "startingPage", "doi")}
    volume = prism["volume"] + (f"({prism['number']})" if prism["volume"] and prism["number"] else "")
    page = f"p. {prism['startingPage']}" if prism["startingPage"] else ""
    where = " ".join(x for x in (journal or journal_other, volume, page) if x)
    facts = [where, (entry.findtext("a:pubyear", "", _NS) or "").strip(),
             ", ".join(names[:3]) + (" et al." if len(names) > 3 else "")]
    return {"title": title, "url": link or alt, "snippet": " · ".join(f for f in facts if f), "doi": prism["doi"]}


def parse(xml, lang="en"):
    try:
        root = ElementTree.fromstring(xml)
    except ElementTree.ParseError as e:
        raise ParseError(f"not an atom feed: {e}") from e
    status = (root.findtext("a:result/a:status", None, _NS) or "").strip()
    if status == _NONE:
        return []
    if status == "ERR_003":
        raise net.RateLimited("jstage: ERR_003, more requests at once than the webapi takes")
    if status.startswith("SYS_ERR"):
        raise net.Unavailable(f"jstage: {status}, a fault of the webapi itself")
    if status not in _ANSWERS:
        message = (root.findtext("a:result/a:message", "", _NS) or "").strip()
        if status.startswith("ERR_"):
            raise QueryError(f"jstage: {message or status}")
        raise ParseError(f"jstage: no status the manual names ({status!r})")
    return [to_hit(e, lang) for e in root.findall("a:entry", _NS)]


def by_title(hits, query):
    """the hits whose titles hold the most of the query's words first; the
    webapi's order stays among equals (a stable sort)."""
    tokens = query_tokens(query)
    return sorted(hits, key=lambda h: -sum(t in h["title"].lower() for t in tokens))


async def search(http, query, lang, region, n):
    resp = await http.request(NAME, "GET", API, lang=lang, document=False, check=False,
                              params={"service": 3, "text": query, "count": n})
    net.classify(resp, query, markers=False)
    # the full-text score put two papers without 食事療法 ahead of the one
    # whose title holds every word of "老年糖尿病患者 食事療法 負担感", 32_12_804
    # (eval case science-ja-jstage-elderly-diabetes-diet-burden, 2026-11-28)
    return by_title(parse(resp.content, lang), query)
