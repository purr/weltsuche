"""the `next` field of a failed or empty reply: a few concrete calls worth
making next, derived from what the reply says was tried and asked.

a route a reply already tried is not suggested again, and an address that
carries a secret (a share key, a login) or an onion address is never
suggested to a third party: no archive, no reader, no search engine gets
it; the browser route reads a secret one from this machine, as a direct
load does, and an onion page gets no next call, since fetch reads it
through tor only.
at most MAX calls, in a fixed order for the same reply, so the same failure
always suggests the same thing.
"""

import json
import posixpath
import re
from urllib.parse import urlsplit

from pydantic import ValidationError

from . import net
from .models import WORD_MAX_CHARS, FetchToolRequest, NextCall, Query

MAX = 4

# fetch's route names by the label its `tried` lines start with (fetch._rescue_routes)
_ROUTE_LABELS = {"wayback": "wayback", "archive.today": "archive_today", "jina reader": "jina", "browser": "browser"}
# fetch's routes in the order they are worth suggesting: the browser runs
# the page's javascript, the archives hold what the site no longer serves
_PAGE_ROUTES = ("browser", "wayback", "archive_today", "jina")
_GONE_ROUTES = ("wayback", "archive_today")
# replies whose fix is in their own arguments: they get no next call
_NOT_SENT = ("not sent", "not searched", "refused", "empty query", "rejected")


def calls(*entries):
    """NextCalls of (tool, args) entries, None ones left out, each call once,
    at most MAX."""
    out, seen = [], set()
    for entry in entries:
        if not entry:
            continue
        tool, args = _as_tool_args(*entry)
        try:
            if tool == "search":
                for query in args["queries"]:
                    Query.model_validate(query)
            elif tool == "fetch":
                for request in args["requests"]:
                    FetchToolRequest.model_validate(request)
        except ValidationError:
            # a URL or query derived from a page can exceed the tool's input limits.
            continue
        key = json.dumps([tool, args], sort_keys=True, ensure_ascii=False)
        if key not in seen:
            seen.add(key)
            out.append(NextCall(tool=tool, args=args))
        if len(out) >= MAX:
            break
    return out


def _as_tool_args(tool, args):
    """one search or one page, as the search and fetch tools take them: a
    list of queries, a list of requests."""
    if tool == "search" and "query" in args:
        return tool, {"queries": [args]}
    if tool == "fetch" and "url" in args:
        return tool, {"requests": [args]}
    return tool, args


def merged(*lists):
    """the calls of several replies' `next`, taken in turn from each list."""
    rows = [list(x) for x in lists if x]
    flat = [row[i] for i in range(max(map(len, rows), default=0)) for row in rows if i < len(row)]
    return calls(*((c.tool, c.args) for c in flat))


def _tried_routes(tried):
    """the fetch routes a page's `tried` lines name as tried to the end; a
    route stopped at the deadline or not begun counts as not tried."""
    out = set()
    for line in tried or ():
        label, _, why = line.partition(":")
        if "stopped at the fetch's deadline" in why or label.startswith("not tried"):
            continue
        if label.startswith("direct"):
            out.add("direct")
        elif label in _ROUTE_LABELS:
            out.add(_ROUTE_LABELS[label])
    return out


def page_words(url, title=""):
    """a search for the page: its title, else its host and the words of its
    path (no query: that is where tokens sit)."""
    if title.strip():
        return " ".join(title.split())[:200]
    parts = urlsplit(url)
    path = posixpath.splitext(parts.path)[0]
    words = [w for w in re.split(r"[/_.\-+%]+", path) if len(w) >= 3 and not w.isdigit()]
    return " ".join([(parts.hostname or "").removeprefix("www."), *words[-6:]]).strip()


def for_page(page, *, rescue=True, route="auto", private=False, jina=True):
    """the next calls for a page that failed or came back without text.
    `rescue` and `route` as the fetch was called; `private`: the url holds a
    secret or an onion address (no third party); `jina`: the reader is in
    FETCH_RESCUE."""
    if (page.text or "").strip() and not page.error:
        return []
    url = page.url
    error = page.error or ""
    if error.startswith(_NOT_SENT) or not url.startswith(("http://", "https://")):
        return []
    # fetch reads an onion address through tor only and refuses every route
    # but direct, which is the call just made: a timed-out onion page
    # suggested route=browser (seen 2026-11-28)
    if net.holds_onion(url):
        return []
    tried = _tried_routes(page.tried) | ({route} if route and route != "auto" else set())
    gone = page.status in (404, 410) or error.startswith("gone")
    entries = [("fetch", {"url": url}) if not rescue else None]
    for name in _GONE_ROUTES if gone else _PAGE_ROUTES:
        if name in tried or (private and name != "browser") or (name == "jina" and not jina):
            continue
        entries.append(("fetch", {"url": url, "route": name}))
    if not private:
        # a wall served with http 200 keeps the wall's own title ("Just a
        # moment..."), which was searched for in place of the page (review 2026-11-27)
        words = page_words(url, "" if page.error else page.title)
        if words:
            entries.append(("search", {"query": words}))
    return calls(*entries)


def for_search(reply, *, searched=True, deep_asked=False, sites=(), exclude_sites=(), filetype=None, time=None,
               params=None, max_results=None, unknown_only=False):
    """the next calls for a search that found nothing. `searched`: some
    engine was asked; `deep_asked`: the deep set's engines were among them;
    the filters as the search was called, carried into the deep retry and
    the english variant; `unknown_only`: nothing was searched because every
    engine name was unknown."""
    if reply.results or not reply.query.strip():
        return []
    # every engine refused the query itself (the csam filter of the onion
    # engines): its fix is in the arguments, and the clear web was offered it (review 2026-11-27)
    if reply.engines and all(s.note.startswith(_NOT_SENT) for s in reply.engines):
        return []
    # An omitted region restores the language's default on replay.
    base = {"query": reply.query, "lang": reply.lang, "region": reply.region or "all"}
    if not searched:
        return calls(("search", base)) if unknown_only else []
    filters = {k: v for k, v in dict(sites=sites, exclude_sites=exclude_sites, filetype=filetype, time=time,
                                     params=params).items() if v}
    size = {"max_results": max_results} if max_results else {}
    # these tools import search. read their limits here to avoid an import cycle.
    from . import files, sitesearch, suggest
    length = len(reply.query)
    # the leads beside the retry: an empty filtered search was a dead end with only the deep retry left
    return calls(
        ("site_search", {"site": sites[0], "query": reply.query})
        if len(sites) == 1 and length <= sitesearch.QUERY_MAX_CHARS else None,
        ("find_files", {"query": reply.query, "filetypes": [filetype]})
        if filetype and len(filetype) <= WORD_MAX_CHARS and length <= files.MAX_QUERY_CHARS else None,
        ("search", base) if filters else None,
        ("search", {**base, **filters, "engines": ["deep"], **size}) if not deep_asked else None,
        ("search", {"query": reply.query, "lang": "en", **filters, **size}) if reply.lang != "en" else None,
        ("suggest", base) if length <= suggest.MAX_QUERY_CHARS else None,
    )


def for_research(reply):
    """the next calls of a research call that read nothing: those of its
    searches and pages, in turn."""
    if any(not p.error and p.text for p in reply.pages):
        return []
    return merged(*(s.next for s in reply.searches), *(p.next for p in reply.pages))


def for_http(reply, *, method="GET", warmup=False, private=False):
    """the next calls for an http_request that failed or met an error
    status. only a GET or HEAD is suggested to fetch: another method would
    be sent again with a body."""
    if not reply.error and (reply.status or 0) < 400:
        return []
    error = reply.error or ""
    url = reply.url
    if error.startswith(_NOT_SENT) or not url.startswith(("http://", "https://")):
        return []
    readable = method.upper() in ("GET", "HEAD")
    walled = error.startswith("blocked") or reply.status in (401, 403, 451)
    gone = reply.status in (404, 410)
    # a retry goes in the call's own session, which holds its cookies and the
    # values inspect withheld: the default session refused a {withheld:NAME},
    # and fetch, which fills none, sent the placeholder itself (review 2026-11-28)
    session = {"session": reply.session} if reply.session not in ("", "request") else {}
    fetchable = readable and "{withheld:" not in url
    return calls(
        ("http_request", {"url": url, "warmup": True, **session}) if walled and readable and not warmup else None,
        ("fetch", {"url": url}) if fetchable and not private else None,
        ("fetch", {"url": url, "route": "wayback"}) if fetchable and gone and not private else None,
        ("fetch", {"url": url, "route": "browser"}) if fetchable and (walled or private) else None,
    )


def for_site_search(reply, host):
    """the next calls for a site_search that found nothing. `host`: the
    site's host name, for site: on the web engines."""
    if reply.results or (reply.error or "").startswith(_NOT_SENT):
        return []
    web = reply.how.startswith("site: fallback") or "web engines" in (reply.error or "")
    return calls(
        ("site_search", {"site": reply.site, "query": reply.query, "method": "web"}) if not web else None,
        ("search", {"query": reply.query, "sites": [host], "engines": ["deep"]}) if host else None,
        ("fetch", {"url": reply.search_url, "route": "browser"}) if reply.search_url else None,
        ("links", {"url": reply.site, "depth": 1, "prefer": reply.query}),
    )


def for_files(reply):
    """the next calls for a find_files call that found no file."""
    if reply.files or (reply.error or "").startswith(_NOT_SENT):
        return []
    langs = [lang.split("-", 1)[0] for lang in reply.langs]
    others = [lang for lang in ("en", "ru", "zh") if lang not in langs][:2]
    types = reply.filetypes or ["pdf"]
    # the first language and the new ones: with three asked (files.MAX_LANGS)
    # the new ones were cut off, and the call suggested was the one that had
    # found nothing (review 2026-11-28)
    return calls(
        ("find_files", {"query": reply.query, "filetypes": types, "langs": [*reply.langs[:1], *others]}) if others else None,
        ("dork_search", {"preset": "files", "query": reply.query, "types": types}),
        ("search", {"query": reply.query, "filetype": types[0], "engines": ["deep"]}),
    )
