"""arxiv, the preprint server for physics, mathematics, computer science
and related fields, through its export api (atom xml, no login). arxiv asks
for one request every three seconds; ENGINE_GAP_S keeps more than that.

plain words must all appear (`all:a AND all:b`), english stop words left
out; a query in arxiv's own syntax (ti:, au:, abs:, cat:, AND, OR) is
passed as it is."""

import re
from datetime import datetime, timezone
from xml.etree import ElementTree

from .. import net
from .common import ParseError, QueryError, since_date

NAME = "arxiv"
HOME = "https://arxiv.org/"
API = "https://export.arxiv.org/api/query"

# `time` as arxiv's submittedDate:[yyyymmddhhmm TO yyyymmddhhmm] field, gmt
# (the api user manual)
PARAMS = {"time": ("day", "week", "month", "year")}

_NS = {"a": "http://www.w3.org/2005/Atom", "arxiv": "http://arxiv.org/schemas/atom"}
_OWN_SYNTAX = re.compile(r"\b(?:ti|au|abs|co|jr|cat|rn|id|all):|\b(?:AND|OR|ANDNOT)\b")
# an entry's id, its abstract page: the arxiv id without its version, new style (2305.16102) or old (hep-th/9901001)
_ID = re.compile(r"arxiv\.org/abs/(.+?)(?:v\d+)?$")
_TERM = re.compile(r'"[^"]+"|\S+')
# words arxiv's index does not keep: asked for as all:is or all:you, each
# had to appear, and "attention is all you need" found nothing (trial
# 2026-10-30; the eval science-pile-dataset-size hit the same, 2026-11-24)
_STOP = frozenset("a an and are as at be by for from has in is it its of on or that the this to was were will "
                  "with you your we our all can do not".split())


def search_query(query, since=None, today=None):
    """arxiv's search_query for a query and an optional `time` value."""
    if _OWN_SYNTAX.search(query):
        q = query
    else:
        terms = _TERM.findall(query)
        q = " AND ".join(f"all:{term}" for term in [t for t in terms if t.lower() not in _STOP] or terms)
    if not since:
        return q
    today = today or datetime.now(timezone.utc).date()
    # grouped: in "a OR b AND submittedDate:[...]" the date would bind to b
    return f"({q}) AND submittedDate:[{since_date(since, today):%Y%m%d}0000 TO {today:%Y%m%d}2359]"


def parse(xml):
    try:
        root = ElementTree.fromstring(xml)
    except ElementTree.ParseError as e:
        raise ParseError(f"not an atom feed: {e}") from e
    hits = []
    for entry in root.findall("a:entry", _NS):
        url = entry.findtext("a:id", "", _NS).strip()
        summary = " ".join(entry.findtext("a:summary", "", _NS).split())
        if "/api/errors" in url:
            # arxiv answers a malformed query with one entry that explains it
            raise QueryError(f"arxiv: {summary}")
        authors = [a.findtext("a:name", "", _NS) for a in entry.findall("a:author", _NS)]
        category = entry.find("arxiv:primary_category", _NS)
        facts = [summary[:200], entry.findtext("a:published", "", _NS)[:10],
                 ", ".join(authors[:3]) + (" et al." if len(authors) > 3 else ""),
                 category.get("term", "") if category is not None else ""]
        ident = _ID.search(url)
        # the doi arxiv registers for every preprint: without it an arxiv hit joined the same paper's hits of other
        # engines by its title alone (2026-11-30)
        hits.append({"title": " ".join(entry.findtext("a:title", "", _NS).split()),
                     "url": url.replace("http://", "https://", 1), "snippet": " · ".join(f for f in facts if f),
                     "doi": f"10.48550/arXiv.{ident.group(1)}" if ident else ""})
    return hits


async def search(http, query, lang, region, n, params=None):
    since = (params or {}).get("time")
    resp = await http.get(NAME, API, lang="en", document=False, check=False,
                          params={"search_query": search_query(query, since), "max_results": n, "sortBy": "relevance"})
    net.classify(resp, query, markers=False)
    return parse(resp.text)
