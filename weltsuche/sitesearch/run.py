"""one site search run: discovery, the tries, the browser, algolia, caching, the web fallback and site_search."""

import asyncio
import inspect
import logging
import re
import time
from dataclasses import asdict, replace
from urllib.parse import quote, urljoin, urlsplit

from curl_cffi.requests.exceptions import DNSError, RequestException

from .. import browser as browser_mod
from .. import fetch as fetch_mod
from .. import jsonshape
from .. import net, nextcalls
from .. import search as search_mod
from ..models import FetchReply, FetchRequest, reply_json
from ..text import CONTROL_CHARS, decode_html
from .feeds import _parsed, gitflic_hits, rss_hits, usable
from .forms import defaults, form_methods, gitflic_method, pattern_methods
from .htmlhits import NO_ECHO, challenge, home_links, html_hits, looks_scripted, thin_home
from .indexes import docs_search, _parse_index, sphinx_search
from .models import _COUNT_CAP, _NOT_THERE, SIGN_IN, _Drift, Method, Outcome, SiteHit, SiteSearchReply
from .opensearch import _arr, _obj, opensearch_links, opensearch_methods, parse_opensearch, _str
from .platforms import algolia_config, algolia_hits, detect, script_urls
from .site import fill, _host, _origin_of, page_charset, _same_registrable, target

log = logging.getLogger("weltsuche.sitesearch")

# part of every cached reply's and method's key: raise when their shape or
# meaning changes, so older entries are not read back. replies 2: the entry
# carries its own ttl (a degraded answer is kept briefly). methods 2: walls
# and challenges no longer count as "not here", so the "none" entries of 1
# (community.mybb.com's, behind a reload wall) are not read back, nor the
# gitlab search of 1, which ordered a guest's hits by "similarity"
DOC_VERSION = 3  # earlier replies could include signed-in GitHub hits
METHOD_VERSION = 2
# how a site searches changes with a relaunch, not weekly
METHOD_TTL_S = 7 * 86400
# a forum moves within hours; a site search a few hours old is still fresh
RESULT_TTL_S = 6 * 3600
# an answer of the web engines given because the site's own search failed
# for a reason that may pass (a wall, a timeout, a 5xx, a pause): kept this
# long only, so the site's own search is asked again soon
DEGRADED_TTL_S = 15 * 60
# the whole call, the pages read included. a slow site, slow engines and
# read=3 made one call of 240 s (2026-11-24: 100 s own search, 60 s engines,
# the pages after with no bound at all); a model waits idle for all of it.
# it is config.py's CALL_DEADLINE_S, the bound every tool call keeps: a
# constant of its own here outlived a lower setting, and the server cut the
# call with a bare error (review 2026-11-30)
# the site's own search (discovery, its tries, browser renders) gets at most
# this, and never so much that the web engines get less than WEB_MIN_S and
# the pages (read>0) less than PAGES_MIN_S of the call
OWN_SEARCH_S = 70
WEB_MIN_S = 25
PAGES_MIN_S = 15
# the site's spelling suggestions are a nicety: never more than this
SUGGEST_S = 10
# the host's name looked up before anything goes out
VET_S = 20
# a fetch, a render or a try is not begun with less than this left
STEP_MIN_S = 4
# search requests one discovery sends: each costs a spaced request to the
# site (ENGINE_GAP_S apart), and a site that answers none of five tries is
# better asked through the web engines than hammered further
MAX_TRIES = 5
MAX_RESULTS = 100
READ_MAX = 10
# a site search takes keywords; a longer query is cut (at a word) with a
# note: 100,000 characters went out as a url of 300 kb (2026-11-24)
QUERY_MAX_CHARS = 300
# page text a reply with read>0 carries at most, split over the pages (as
# research does), so the reply stays inline; with the results it must fit
# REPLY_MAX_CHARS, the size server.py declares for the tool
PAGES_BUDGET_CHARS = 78000
REPLY_MAX_CHARS = 100_000
# scripts read to find an algolia docsearch config the page does not inline:
# a few on a hint (the word docsearch), more once the page preconnects to
# an algolia app (then the site surely searches there; tailwindcss.com,
# 2026-11-24, ships it in one of 15 hash-named next.js chunks). a week of
# searches then costs no request to the site at all
SCRIPT_SCAN_MAX = 3
SCRIPT_SCAN_KNOWN_APP = 8
HOME_MAX_CHARS = 3_000_000
JSON_MAX_CHARS = 10_000_000
# docs.python.org's searchindex.js was 5.6 mb on 2026-11-24
INDEX_MAX_CHARS = 40_000_000
FALLBACK_ENGINES = ("deep",)
# the algolia api states its own limits; it does not judge timing
ALGOLIA_GAP_S = 1.0

# what `method` can force: a platform's own api, one way of searching, or
# the web engines alone
FAMILIES = ("auto", "web", "opensearch", "discourse", "mediawiki", "wordpress", "woocommerce", "shopify", "phpbb",
            "vbulletin", "xenforo", "invision", "smf", "mybb", "discuz", "flarum", "nodebb", "lemmy", "mastodon",
            "gitea", "gitlab", "gitflic", "ghost", "magento", "prestashop", "algolia", "readthedocs", "sphinx", "mkdocs",
            "mdbook", "jsonindex", "form", "pattern")

# gitflic's own ui as gitflic.ru showed it (2026-11-28): its icon font on the
# app's pages, the classes of its forms on the front page a guest gets
_GITFLIC_UI = ("gf-icons-font", 'class="gf-icon ', "gf-counted-input", "gf-custom-checkbox")


def _gitflic(html, origin):
    """gitflic's project search, for a page of gitflic (gitflic.ru or a
    server of its own): its name and a class of its own ui in the page. the
    app's search form sends q to /search/project (2026-11-28)."""
    low = html.lower()
    if "gitflic" not in low or not any(m in low for m in _GITFLIC_UI):
        return []
    return [gitflic_method(origin + "/")]


# parsed indexes this process holds, by url: a docs index is downloaded
# once (fetch caches its text a day) and parsed once an hour, not per query.
# bounded by their text's size too: a parsed index takes several times its
# text in memory, and six of INDEX_MAX_CHARS would be gigabytes
_INDEXES = {}
_INDEX_KEEP_S = 3600
_INDEX_MAX = 6
_INDEX_HELD_CHARS = 60_000_000


# -- the run ----------------------------------------------------------------------------------

class _Run:
    """one site search: the site, the query, its deadlines, and what was
    learned and tried."""

    def __init__(self, rt, t, query, lang, n, fresh, end=None, read=0):
        self.rt, self.t, self.query, self.lang, self.n, self.fresh = rt, t, query, lang, n, fresh
        # search requests skip fetch's day-long page cache: RESULT_TTL_S is
        # the freshness of a site search. probes that replay saved answers
        # turn this off
        self.fresh_search = True
        self.tried, self.notes = [], []
        self.home_html, self.home_url, self.charset = "", t.home, ""
        # the site's address: where its homepage redirects when that is
        # another domain (bücher.de to www.buecher.de), else its own
        self.origin = t.origin
        self.suggest = ""
        # the homepage only opened in the real browser: the site walls off
        # plain clients, so its search pages go to the browser at once
        # instead of through every browser profile first (forums.raspberrypi
        # .com, 2026-11-24: http 403 for all six profiles, page and search)
        self.walled = False
        # the homepage was a wall that no browser got past: the probes went
        # out blind, and their "not here" says nothing of the site
        # (community.mybb.com served "please refresh to continue" and was
        # remembered as having no search, 2026-11-24)
        self.blind = False
        # a try failed for a reason that may pass (a wall, a timeout, a 5xx,
        # a pause, the time running out): the web engines' answer is then a
        # stand-in, kept DEGRADED_TTL_S only
        self.passing = False
        # the site's own search answered, with hits or with none (_search)
        self.answered = False
        self._home = None
        now = asyncio.get_running_loop().time()
        self.end = end if end is not None else now + _call_s(rt.config)
        reserve = PAGES_MIN_S if read else 0
        self.own_end = min(now + OWN_SEARCH_S, self.end - WEB_MIN_S - reserve)
        self.web_end = self.end - reserve

    def hosts(self, *urls):
        return list(dict.fromkeys(h for h in (self.t.host, _host(self.home_url), *map(_host, urls)) if h))

    def left(self, until=None):
        """seconds left of the own search (or until `until`, loop time)."""
        return (self.own_end if until is None else until) - asyncio.get_running_loop().time()

    def bounded(self, until=None):
        """the runtime for one fetch: FETCH_DEADLINE_S no longer than the
        time left."""
        cap = float(self.rt.config.FETCH_DEADLINE_S)
        return search_mod.with_limits(self.rt, FETCH_DEADLINE_S=min(cap, max(STEP_MIN_S, self.left(until) - 1)),
                                      why=_call_left(self.rt.config))

    def home(self):
        if self._home is None:
            self._home = home_links(self.home_html, self.home_url)
        return self._home


TIME_UP = "not asked: the time of the site's own search was up"


def _call_s(config):
    """the seconds one site_search call has, its pages included: what every
    tool's work has (search.call_work_s), so its reply fits the call too
    (review 2026-12-01)."""
    return search_mod.call_work_s(config)


def _call_left(config):
    """the words fetch's and the engines' messages name a limit by that
    this call lowered to the time it had left (search.with_limits' why)."""
    return f"what was left of site_search's {_call_s(config):g}s"


def _unasked(url, why=TIME_UP):
    return FetchReply(url=url, error=why, chars_total=0, offset=0, chars_returned=0, truncated=False)


async def _get(run, url, limit, *, search=False, rescue=False, until=None):
    """one page or api answer through fetch, as text (raw=True): vetted,
    walls named, tolls paid, charsets decoded, within the time left (fetch
    is handed it as its FETCH_DEADLINE_S). never raises."""
    if run.left(until) < STEP_MIN_S:
        return _unasked(url)
    return await fetch_mod.fetch(run.bounded(until), url, run.lang, max_chars=limit, raw=True, rescue=rescue,
                                 fresh=run.fresh or (search and run.fresh_search))


def _final(page, url):
    """the address relative links of an answer resolve against: where a
    redirect led, not an archive's or the browser's label."""
    via = page.via or ""
    if via.startswith(("http://", "https://")) and "web.archive.org" not in via and "archive.ph" not in via:
        return via
    return url


def _walled(page, html_kind):
    e = page.error or ""
    return e.startswith("blocked") or bool(re.match(r"http (403|503) \(", e)) or (html_kind and e.startswith("http 403")) \
        or "javascript" in e


def _paused(page):
    e = page.error or ""
    return page.status == 429 or e.startswith(("http 429", "resting"))


_DEAD_WORDS = ("timed out", "timeout", "could not connect", "couldn't connect", "connection refused", "no route to host",
               "could not resolve", "couldn't resolve")


def _dead(page):
    """whether the host did not answer at all (no connection, a timeout):
    its other search pages would only wait out the same silence, each up to
    TIMEOUT_S, so the tries end there."""
    e = (page.error or "").lower()
    return (e.startswith("network error") and any(w in e for w in _DEAD_WORDS)) or e.startswith("timed out:")


def _failure(page):
    reason = page.error or "no answer"
    if page.tried:
        reason += f" (then: {'; '.join(page.tried)[:400]})"
    return reason


def _in_browser(page):
    return any("real browser" in n for n in page.notes)


async def _fetch_answer(run, url, html_kind, rescue=True):
    """(answer, note, whether the browser read it). the rescues (other
    profiles, a real browser, archives) run only when the first try met a
    wall: a 404 from a probe is the answer."""
    page = await _get(run, url, JSON_MAX_CHARS, search=True)
    if rescue and page.error and _walled(page, html_kind) and not _paused(page):
        again = await _get(run, url, JSON_MAX_CHARS, search=True, rescue=True)
        if not again.error:
            return again, f"the plain read was refused ({page.error}); read after: {'; '.join(again.tried)[:300]}", \
                _in_browser(again)
        return again.model_copy(update={"error": f"{page.error}; rescues: {_failure(again)}"}), "", False
    return page, "", False


def _json(text):
    return jsonshape.loads(text)


def _walled_answer(page, what, human):
    """the Outcome of an answer that is a bot wall or a javascript challenge
    served with http 200, or None when it is the site's own answer. a wall
    is no "not here": a browser, or the next try, may get past it."""
    marker = challenge(page.text)
    if not marker:
        return None
    return Outcome(reason=f"a bot wall or javascript challenge instead of {what} ({marker})", search_url=human,
                   walled=True, js=True)


async def _attempt(run, m):
    """one method, as an Outcome. never raises: a bug in a reader is this
    method's failure, logged, and the next method goes on."""
    try:
        if m.kind == "algolia":
            return await _try_algolia(run, m)
        if m.kind in ("sphinx", "mkdocs", "mdbook", "jsonindex", "ghost"):
            return await _try_index(run, m)
        cap = _COUNT_CAP.get(m.kind)
        count = run.n if cap is None else min(run.n, cap)
        offsets = tuple(m.extra.get("offsets") or (1, 1))
        url = fill(m.url, run.query, count, m.encoding, run.lang, offsets)
        human = fill(m.human, run.query, count, m.encoding, run.lang, offsets) if m.human else (url if m.kind == "html" else "")
        browser_first = m.extra.get("browser") or run.walled
        if browser_first:
            out = await _try_browser(run, m, url)
            if out.ok or m.kind == "html":
                return replace(out, search_url=out.search_url if m.kind == "html" else human)
            # a json api the browser could not read: one plain try still
            run.tried.append(f"{m.label}: {out.reason}; asked plainly too")
        page, note, by_browser = await _fetch_answer(run, url, m.kind == "html", rescue=not run.walled)
        if page.error:
            return Outcome(reason=_failure(page), search_url=human, walled=_walled(page, m.kind == "html"),
                           pause=_paused(page), dead=_dead(page), js="javascript" in page.error,
                           definitive=page.status in _NOT_THERE and not page.tried)
        notes = [note] if note else []
        notes += [n for n in page.notes if "archived copy" in n]
        if m.kind == "html":
            final = _final(page, url)
            hits, why = await asyncio.to_thread(html_hits, page.text, final, run.query, run.hosts(final),
                                                await asyncio.to_thread(run.home), m.family, url,
                                                "anywhere" if by_browser else "strong")
            if not hits:
                walled = _walled_answer(page, "a results page", human)
                if walled is not None:
                    return walled
                no_echo = why.startswith(NO_ECHO)
                return Outcome(reason=why, search_url=human, js=no_echo or looks_scripted(page.text), definitive=no_echo)
            return Outcome(ok=True, hits=hits, search_url=human, notes=notes + ([why] if why else []), browser=by_browser)
        if m.kind == "rss":
            hits, is_feed = await asyncio.to_thread(rss_hits, page.text, _final(page, url))
            if not is_feed:
                return _walled_answer(page, "a feed", human) or Outcome(
                    reason=f"not an rss or atom feed ({page.content_type or 'no content type'})", search_url=human,
                    definitive=True)
            return Outcome(ok=True, hits=hits, search_url=human or url, notes=notes)
        if m.kind == "gitflic":
            # its api answers fetch's accept with xml, not json (2026-11-28)
            hits, total = await asyncio.to_thread(gitflic_hits, page.text, _final(page, url))
            return Outcome(ok=True, hits=hits, total=total, search_url=human, notes=notes)
        try:
            data = await asyncio.to_thread(_json, page.text)
        except ValueError as e:
            walled = _walled_answer(page, "json", human)
            if walled is None:
                return Outcome(reason=f"answered without json ({page.content_type or 'no content type'}, "
                                      f"{len(page.text)} characters: {str(e)[:80]})", search_url=human, definitive=True)
            if browser_first:
                return walled
            # a json api behind a challenge (served with 200, so fetch
            # rescued nothing): the browser passes it and hands the json over
            out = await _try_browser(run, m, url)
            if out.ok:
                return replace(out, search_url=human)
            return replace(walled, reason=f"{walled.reason}; in a real browser: {out.reason}")
        hits, total, more, suggestions = _parsed(m, data, run.query, run.n, base=_final(page, url))
        return Outcome(ok=True, hits=hits, total=total, notes=notes + more, suggestions=suggestions, search_url=human)
    except _Drift as e:
        return Outcome(reason=f"answered, but not as {m.family} does: {e}", definitive=True)
    except Exception as e:  # one method's bug must not end the search; logged with its traceback
        log.exception("site_search: %s on %s", m.label, run.t.home)
        return Outcome(reason=net.bug(e))


def _takes(fn, name):
    """whether `fn` accepts the keyword `name` (browser.render has budget_s
    now; a version without it must still be called right)."""
    try:
        params = inspect.signature(fn).parameters.values()
    except (TypeError, ValueError):
        return False
    return any(p.name == name or p.kind is inspect.Parameter.VAR_KEYWORD for p in params)


async def _in_real_browser(run, url, until=None):
    """(text, final url, content type, error) of `url` in the real browser:
    browser.render, which hands a json or text answer over as its body and a
    page as its rendered dom; fetch's browser route where the browser
    module has no render. bounded by the time left (RENDER_BUDGET_S is a
    minute of its own)."""
    left = run.left(until)
    if left < STEP_MIN_S:
        return "", url, "", "not rendered: the time of the site's own search was up"
    render = getattr(browser_mod, "render", None)
    if render is None:
        page = await fetch_mod.fetch(run.bounded(until), url, run.lang, max_chars=JSON_MAX_CHARS, raw=True, route="browser",
                                     fresh=True)
        return page.text, _final(page, url), page.content_type, page.error
    budget = {"budget_s": max(STEP_MIN_S, left - 1)} if _takes(render, "budget_s") else {}
    try:
        r = await render(run.rt, url, run.lang, **budget)
    except net.UnsafeUrl as e:
        return "", url, "", f"refused: {e}"
    except Exception as e:  # noqa: BLE001 - BrowserError and playwright's own errors are this route's answer
        return "", url, "", f"browser: {str(e).splitlines()[0][:300] if str(e) else type(e).__name__}"
    final = str(getattr(r, "final_url", "") or url)
    wall = str(getattr(r, "wall", "") or "")
    if wall.startswith(SIGN_IN):
        return "", final, "", f"sign-in: the site shows this to signed-in users only ({wall})"
    if wall:
        return "", final, "", f"blocked: still a wall in a real browser ({wall})"
    status = int(getattr(r, "status", 200) or 200)
    ctype = str(getattr(r, "content_type", "") or "text/html")
    body = getattr(r, "body", b"") or b""
    text = decode_html(body, ctype) if body else str(getattr(r, "html", "") or "")
    if status >= 400:
        return "", final, ctype, f"http {status} in a real browser"
    return text, final, ctype, ""


async def _try_browser(run, m, url):
    """the method's answer read in a real browser: a results page built by
    javascript, or any answer of a site that walls off plain clients."""
    text, final, ctype, error = await _in_real_browser(run, url)
    if error or not text.strip():
        # a sign-in page is the site's answer for a guest, not a wall: no
        # later try gets past it either
        return Outcome(reason=f"in a real browser: {error or 'an empty page'}", search_url=url,
                       pause="http 429" in error, definitive=error.startswith("sign-in"))
    note = "read in a real browser (camoufox): the site refuses plain clients, or builds its results with javascript"
    if m.kind == "html":
        hits, why = await asyncio.to_thread(html_hits, text, final, run.query, run.hosts(final),
                                            await asyncio.to_thread(run.home), m.family, url, "anywhere")
        if not hits:
            return Outcome(reason=f"rendered in a real browser, still {why}", search_url=url)
        return Outcome(ok=True, hits=hits, search_url=url, browser=True, notes=[note] + ([why] if why else []))
    if m.kind == "rss":
        hits, is_feed = await asyncio.to_thread(rss_hits, text, final)
        if not is_feed:
            return Outcome(reason=f"in a real browser: not an rss or atom feed ({ctype})", search_url=url)
        return Outcome(ok=True, hits=hits, search_url=url, browser=True, notes=[note])
    try:
        data = await asyncio.to_thread(_json, text)
    except ValueError:
        return Outcome(reason=f"in a real browser: answered without json ({ctype}, {len(text)} characters)", search_url=url)
    hits, total, more, suggestions = _parsed(m, data, run.query, run.n, base=final)
    return Outcome(ok=True, hits=hits, total=total, notes=[note, *more], suggestions=suggestions, browser=True)


async def _index(run, url, kind):
    """(the parsed index, error)."""
    held = _INDEXES.get(url)
    if held is not None and not run.fresh and time.monotonic() - held[0] < _INDEX_KEEP_S and held[1] == kind:
        return held[2], ""
    page = await _get(run, url, INDEX_MAX_CHARS, rescue=run.walled)
    if page.error:
        return None, _failure(page)
    if page.truncated:
        return None, f"the index is over {INDEX_MAX_CHARS} characters; not searched"
    try:
        data = await asyncio.to_thread(_parse_index, kind, page.text)
    except (ValueError, TypeError, AttributeError) as e:
        return None, f"the index does not parse: {str(e)[:200]}"
    _INDEXES[url] = (time.monotonic(), kind, data, len(page.text))
    while len(_INDEXES) > 1 and (len(_INDEXES) > _INDEX_MAX or sum(v[3] for v in _INDEXES.values()) > _INDEX_HELD_CHARS):
        _INDEXES.pop(min(_INDEXES, key=lambda k: _INDEXES[k][0]))
    return data, ""


async def _try_index(run, m):
    kind = "jsonindex" if m.kind == "jsonindex" else m.kind
    data, error = await _index(run, m.url, kind)
    human = fill(m.human, run.query, run.n) if m.human else ""
    if data is None:
        return Outcome(reason=error, search_url=human)
    root = m.extra.get("root") or run.t.home_dir
    if kind == "sphinx":
        hits, total = await asyncio.to_thread(sphinx_search, data, run.query, run.n, root, m.extra.get("suffix", ".html"),
                                              m.extra.get("builder", "html"))
    else:
        hits, total = await asyncio.to_thread(docs_search, data, run.query, run.n, root)
    return Outcome(ok=True, hits=hits, total=total, search_url=human,
                   notes=[f"searched the site's own index ({m.url}) here, as its search box does in the browser"])


async def _algolia_scan(run, m, html, page_url):
    """the docsearch config from the site's scripts, when the page names
    algolia but does not inline its key: SCRIPT_SCAN_MAX scripts on a hint,
    SCRIPT_SCAN_KNOWN_APP once the page names its algolia app."""
    found = dict(m.extra)
    budget = SCRIPT_SCAN_KNOWN_APP if found.get("app_id") else SCRIPT_SCAN_MAX
    for src in (await asyncio.to_thread(script_urls, html, page_url, run.origin))[:budget]:
        page = await _get(run, src, 8_000_000)
        if page.error:
            run.tried.append(f"algolia config in {src}: {page.error}")
            if page.error == TIME_UP:
                break
            continue
        cfg = await asyncio.to_thread(algolia_config, page.text)
        if cfg.get("api_key") and cfg.get("index") and (not found.get("app_id") or cfg["app_id"] == found["app_id"]
                                                        or not cfg.get("app_id")):
            found.update({k: v for k, v in cfg.items() if v})
            m.extra.update(found, scan=False, script=src)
            return True
    run.tried.append("algolia docsearch: the page names algolia"
                     + (f" (app {found['app_id']})" if found.get("app_id") else "")
                     + f", but no search key and index were found in it or its first {budget} scripts")
    return False


# the facets a docsearch index narrows by: the page's language, the docs
# version, docusaurus' per-version tag
_ALGOLIA_FACETS = ["language", "lang", "docusaurus_tag", "version", "docsearch_version"]


def docsearch_filters(facets, lang):
    """the facet filters a docs site's own search box sends (docusaurus'
    contextual search: the site's language, the current version): without
    them docusaurus.io answered "sidebar autogenerated" with the same page
    in every old version and in portuguese (2026-11-24). from the facet
    values the index reports; [] when it has none of them."""
    out = []
    facets = _obj(facets)
    for key in ("language", "lang"):
        values = [str(v) for v in _obj(facets.get(key))]
        if values:
            pick = (next((v for v in values if v.lower() == lang), None)
                    or next((v for v in values if v.lower().split("-")[0] == lang), None)
                    or next((v for v in values if v.lower() in ("en", "en-us")), None))
            if pick:
                out.append([f"{key}:{pick}"])
            break
    tags = [str(t) for t in _obj(facets.get("docusaurus_tag"))]
    if tags:
        # per docs plugin its newest release (docs-default-3.9.2); "-current"
        # is the unreleased "next" where a site keeps versions, so it counts
        # only without any; "default" is the blog and the plain pages
        newest = {}
        for t in tags:
            m = re.fullmatch(r"(docs-.+?)-(\d+(?:\.\d+)*)", t)
            if m:
                version = tuple(int(x) for x in m.group(2).split("."))
                if version > newest.get(m.group(1), ((), ""))[0]:
                    newest[m.group(1)] = (version, t)
        picked = [t for _, t in newest.values()] or [t for t in tags if t.endswith("-current")]
        picked += [t for t in tags if t == "default"]
        if picked:
            out.append([f"docusaurus_tag:{t}" for t in picked])
        return out
    for key in ("version", "docsearch_version"):
        values = [str(v) for v in _obj(facets.get(key))]
        pick = next((v for v in values if v.lower() in ("current", "latest", "stable")), None)
        if pick is None:
            numbered = [v for v in values if re.fullmatch(r"v?\d+(?:\.\d+)*", v)]
            pick = max(numbered, key=lambda v: tuple(int(x) for x in v.lstrip("v").split(".")), default=None)
        if pick:
            out.append([f"{key}:{pick}"])
            break
    return out


async def _algolia_post(run, url, headers, body):
    """(json, error) of one algolia query. redirects are not followed: the
    host was vetted, a hop it points to would not be (algolia's api never
    redirects)."""
    left = run.left()
    if left < STEP_MIN_S:
        return None, TIME_UP
    try:
        await net.vet_url(url)
        async with asyncio.timeout(left):
            resp = await run.rt.http.post("sitesearch", url, lang=run.lang, document=False, json_body=body,
                                          extra_headers=headers, check=False, allow_redirects=False,
                                          bucket="sitesearch:algolia", gap=ALGOLIA_GAP_S)
    except TimeoutError:
        return None, f"algolia did not answer within the {left:.0f}s left of the site's own search"
    except net.UnsafeUrl as e:
        return None, f"refused: {e}"
    except net.Resting as e:
        return None, str(e)
    except DNSError as e:
        # vet_url raises curl_cffi's DNSError for a name that does not resolve
        return None, f"{urlsplit(url).hostname} does not resolve here: {net.describe(e)}"
    except RequestException as e:
        return None, f"network error, worth a retry later: {net.describe(e)}"
    if resp.status_code >= 400:
        try:
            message = str((resp.json() or {}).get("message") or "")
        except ValueError:
            message = (resp.text or "")[:200]
        return None, f"algolia answered http {resp.status_code}: {message[:200]}"
    try:
        return resp.json(), ""
    except ValueError:
        return None, "algolia answered without json"


async def _try_algolia(run, m):
    app, key, index = m.extra.get("app_id", ""), m.extra.get("api_key", ""), m.extra.get("index", "")
    if not (re.fullmatch(r"[A-Z0-9]{8,12}", app) and re.fullmatch(r"[a-f0-9]{32}", key) and index):
        return Outcome(reason="no complete algolia config (app id, search key, index)")
    url = f"https://{app.lower()}-dsn.algolia.net/1/indexes/{quote(index, safe='')}/query"
    body = {"query": run.query, "hitsPerPage": min(run.n, _COUNT_CAP["algolia"]), "attributesToSnippet": ["content:40"],
            "snippetEllipsisText": "…", "highlightPreTag": "", "highlightPostTag": ""}
    headers = {"X-Algolia-Application-Id": app, "X-Algolia-API-Key": key, "Origin": run.t.origin,
               "Referer": run.home_url or run.t.origin + "/", "Sec-Fetch-Site": "cross-site"}
    human = fill(m.human, run.query, run.n) if m.human else ""
    filters = m.extra.get("facet_filters")
    notes = [f"algolia index {index!r}, the one the site's search box asks"]
    if filters is None:
        # the first search here also asks which facets the index has; the
        # filters chosen are kept with the method for the site's next searches
        data, error = await _algolia_post(run, url, headers, {**body, "facets": _ALGOLIA_FACETS})
        if data is None:
            return Outcome(reason=error, pause="http 429" in error)
        filters = m.extra["facet_filters"] = docsearch_filters(_obj(data).get("facets"), run.lang)
        if filters:
            narrowed, error = await _algolia_post(run, url, headers, {**body, "facetFilters": filters})
            if isinstance(narrowed, dict) and narrowed.get("hits"):
                data = narrowed
            else:
                notes.append(f"its facets {filters} found nothing ({error or 'no hits'}); every version and language shown")
    else:
        data, error = await _algolia_post(run, url, headers, {**body, "facetFilters": filters} if filters else body)
        if data is None:
            return Outcome(reason=error, pause="http 429" in error)
    if filters:
        notes.append("narrowed as the site's own search box does: " + ", ".join(" or ".join(map(str, f)) for f in filters))
    hits, total = algolia_hits(data, run.n)
    # an index that keeps paths only (/docs/intro): on the site's own address
    hits, dropped = usable(hits, run.home_url or run.t.home)
    return Outcome(ok=True, hits=hits, total=total, search_url=human, notes=notes + ([dropped] if dropped else []))


def _method_key(run):
    return f"sitesearch|method|v{METHOD_VERSION}|{run.t.key}"


async def _cache_get(rt, key, ttl):
    """rt.cache.get, any fault of the cache a miss (logged): a cache that
    cannot be read costs a search, never the answer."""
    try:
        return await rt.cache.get(key, ttl)
    except Exception as e:  # noqa: BLE001 - logged; the search goes on without the entry
        log.warning("site_search: the cache could not be read for %s (%s: %s)", key[:80], type(e).__name__, e)
        return None


async def _cache_put(rt, key, value):
    try:
        await rt.cache.put(key, value)
    except Exception as e:  # noqa: BLE001 - logged; only the next search misses it
        log.warning("site_search: %s could not be cached (%s: %s)", key[:80], type(e).__name__, e)


async def _cached_method(run):
    raw = await _cache_get(run.rt, _method_key(run), METHOD_TTL_S)
    if not isinstance(raw, dict) or not isinstance(raw.get("method"), dict):
        return None
    try:
        m = Method(**raw["method"])
    except (KeyError, TypeError):
        return None
    if not isinstance(m.extra, dict) or not isinstance(m.url, str):
        return None
    run.suggest = _str(raw.get("suggest"))
    return m


async def _forget(run, why):
    """the cached method answered "not here" (the site was relaunched on
    something else): dropped, so the next search finds the site's search
    again, or remembers that it has none. kept, it was asked first and failed
    on every query, each followed by a whole discovery (2026-11-24)."""
    await _cache_put(run.rt, _method_key(run), {"method": None, "dropped": time.time(), "why": why[:300]})


# a site where every way of searching answered "not here" (404s, pages
# that ignore the query) is not probed again for every query: its probes
# would only repeat. kept briefly, and only for such answers: a wall, a 5xx
# or a network error is never remembered
NONE_TTL_S = 6 * 3600


def _none_key(run):
    return f"sitesearch|none|v{METHOD_VERSION}|{run.t.key}"


async def _remember(run, m, out):
    """the method that answered, for the site's next searches; one that
    only the browser could read goes to the browser at once next time."""
    if out.browser and not m.extra.get("browser"):
        m = replace(m, extra={**m.extra, "browser": True})
    await _cache_put(run.rt, _method_key(run), {"method": asdict(m), "suggest": run.suggest, "found": time.time()})
    if run.fresh:
        # a search found again: an older "none usable here" is wrong now
        await _cache_put(run.rt, _none_key(run), None)


async def _home_in_browser(run, url, why):
    """(html, final url) of the homepage read again in the real browser,
    when the plain read was a wall (`why`, thin_home): the platform is told
    by what the browser shows, and the search pages go to the browser too.
    None when the browser could not get past it either: the probes then go
    out blind (run.blind), and their "not here" is not remembered."""
    text, final, _, error = await _in_real_browser(run, url)
    still = error or (thin_home(text) if text else "an empty page")
    if still:
        run.blind = True
        run.notes.append(f"the homepage is {why}; in a real browser too ({still[:200]}): the site's search was looked "
                         f"for blind, at the usual places")
        return None
    run.walled = True
    run.notes.append(f"the homepage was {why} to a plain client and opened in the real browser; the site's search "
                     f"pages are read there too")
    return text, final


async def _discover(run):
    """every way the site offers to search it, best first. never raises: a
    fault in reading the homepage's markup is in `tried`, and discovery goes
    on with what it has."""
    home = run.t.home
    page = await _get(run, home, HOME_MAX_CHARS, rescue=True)
    if page.error and not _paused(page) and not _dead(page) and home.rstrip("/") != run.t.origin:
        run.tried.append(f"the page given ({home}): {_failure(page)}; reading the site's root instead")
        home = run.t.origin + "/"
        page = await _get(run, home, HOME_MAX_CHARS, rescue=True)
    if page.error:
        run.tried.append(f"homepage: {_failure(page)}")
        run.passing = True
        return [], _paused(page)
    html = page.text
    run.home_html, run.home_url = html, _final(page, home)
    if any("archived copy" in n for n in page.notes):
        run.notes.append("the homepage was read from an archived copy (the live one refused); the site's search is still asked live")
    if _in_browser(page):
        run.walled = True
        run.notes.append("the site refuses plain clients (its homepage opened only in the real browser); its search pages "
                         "are read in the browser too")
    thin = thin_home(html)
    if thin and _in_browser(page):
        run.blind = True
        run.notes.append(f"the homepage is {thin}, even in the real browser: the site's search was looked for blind")
    elif thin:
        again = await _home_in_browser(run, run.home_url, thin)
        if again is not None:
            html, final = again
            run.home_html, run.home_url = html, final or run.home_url
            run._home = None
    # a site that moved to another domain is searched where it is now. a
    # redirect within its own domain keeps the site's address: gitlab.com
    # sends a guest's homepage to about.gitlab.com, and its api built there
    # answered 404 (2026-11-24); the rest of such a site still answers at home
    moved = not _same_registrable(run.home_url, run.t.origin)
    run.origin = (_origin_of(run.home_url) or run.t.origin) if moved else run.t.origin
    if moved:
        run.notes.append(f"{run.t.host} redirects to {_host(run.home_url)}: the site's search is looked for there")
    run.charset = page_charset(html)
    methods = []

    async def step(what, fn, *args):
        """one pure step of discovery in a thread; a fault is a line in tried."""
        try:
            return await asyncio.to_thread(fn, *args)
        except Exception as e:  # logged; discovery goes on with the other steps
            log.exception("site_search: %s of %s", what, run.home_url)
            run.tried.append(f"{what}: {net.bug(e)}")
            return None

    methods += await step("the homepage's platform", detect, html, run.home_url, run.origin, run.charset) or []
    methods += await step("the homepage's gitflic markers", _gitflic, html, run.origin) or []
    descriptors = await step("the homepage's opensearch links", opensearch_links, html, run.home_url) or []
    if len(descriptors) > 2:
        run.tried.append(f"opensearch: {len(descriptors)} descriptors announced, the first 2 read")
    for href in descriptors[:2]:
        if not _same_registrable(href, run.origin):
            run.tried.append(f"opensearch descriptor on another site ({href}): not followed")
            continue
        desc = await _get(run, href, 400_000)
        if desc.error:
            run.tried.append(f"opensearch descriptor {href}: {desc.error}")
            continue
        osd = await step(f"opensearch descriptor {href}", parse_opensearch, desc.text, _final(desc, href))
        if osd is None:
            continue
        found, suggest, skipped = opensearch_methods(osd, run.origin)
        methods += found
        run.tried += skipped
        run.suggest = run.suggest or suggest
        if not found and not suggest:
            run.tried.append(f"opensearch descriptor {href}: no usable template")
    for m in [m for m in methods if m.kind == "algolia" and m.extra.get("scan")]:
        await _algolia_scan(run, m, html, run.home_url)
    methods = [m for m in methods if m.kind != "algolia" or m.extra.get("api_key")]
    methods += await step("the homepage's search forms", form_methods, html, run.home_url, run.origin, run.charset) or []
    site = replace(run.t, origin=run.origin, home_dir=urljoin(run.home_url, "./")) if moved else run.t
    methods += pattern_methods(site)
    unique, seen = [], set()
    for m in methods:
        if m.ident() not in seen:
            seen.add(m.ident())
            unique.append(m)
    unique.sort(key=lambda m: m.priority)
    return unique, False


async def _own(run, family):
    """(outcome, method) of the site's own search, or (None, None) when no
    method answered. the method that answered is remembered for the site."""
    cached = None if run.fresh else await _cached_method(run)
    if cached is not None and family in ("auto", cached.family):
        out = await _attempt(run, cached)
        if out.ok:
            if out.browser and not cached.extra.get("browser"):
                await _remember(run, cached, out)
            return out, cached
        run.tried.append(f"{cached.label} (it worked here before): {out.reason}")
        if not out.definitive:
            run.passing = True
        if out.pause or out.dead:
            return out, cached
        if out.definitive:
            await _forget(run, out.reason)
    elif cached is None and family == "auto" and not run.fresh:
        none = await _cache_get(run.rt, _none_key(run), NONE_TTL_S)
        if isinstance(none, dict):
            try:
                ago = max(0, int((time.time() - float(none.get("found") or 0)) / 60))
            except (TypeError, ValueError):
                ago = 0
            run.tried.append(f"the site's own search: none usable here when looked for {ago} min ago "
                             f"({_str(none.get('why'))[:300]}); fresh=true looks again")
            return None, None
    methods, paused = await _discover(run)
    if paused:
        return Outcome(reason="the site asked for a pause", pause=True), None
    if family != "auto":
        chosen = [m for m in methods if m.family == family]
        if not chosen:
            chosen = defaults(run.t, family)
            if chosen:
                run.notes.append(f"method={family}: not recognised in the site's markup; tried at its usual place")
        methods = chosen
        if not methods:
            run.tried.append(f"method={family}: the site shows no sign of it, and it has no fixed place to try")
    tries, scripted, settled, cut = 0, None, [], False
    for i, m in enumerate(methods):
        if cached is not None and m.ident() == cached.ident():
            continue
        out_of_time = run.left() < STEP_MIN_S
        if tries >= MAX_TRIES or out_of_time:
            rest = [x.label for x in methods[i:]]
            why = "the site's own search ran out of time" if out_of_time else f"{MAX_TRIES} tries are the limit per discovery"
            run.tried.append(f"not tried, {why}: {', '.join(dict.fromkeys(rest))}")
            cut = True
            run.passing = run.passing or out_of_time
            break
        tries += 1
        out = await _attempt(run, m)
        if out.ok:
            # a method the caller forced answers this search only: the
            # site's own choice stays what discovery found best
            if family == "auto":
                await _remember(run, m, out)
            return out, m
        run.tried.append(f"{m.label}: {out.reason}")
        settled.append(out.definitive)
        if not out.definitive:
            run.passing = True
        if out.pause or out.dead:
            return out, m
        if scripted is None and m.kind == "html" and (out.js or out.walled):
            scripted = m
    if scripted is not None and not scripted.extra.get("browser") and not run.walled:
        m = replace(scripted, label=scripted.label + ", rendered in a real browser",
                    extra={**scripted.extra, "browser": True})
        out = await _attempt(run, m)
        if out.ok:
            if family == "auto":
                await _remember(run, m, out)
            return out, m
        run.tried.append(f"{m.label}: {out.reason}")
        rendered_nothing = out.reason.startswith("rendered in a real browser, still") or out.definitive
        settled.append(rendered_nothing)
        run.passing = run.passing or not rendered_nothing
    if family == "auto" and settled and all(settled) and not cut and not run.blind:
        await _cache_put(run.rt, _none_key(run), {"found": time.time(),
                                                  "why": "; ".join(t.split(":")[0] for t in run.tried[-len(settled):])})
    return None, None


async def _web(run, why):
    """the query on the site through the web engines (site:, the deep set),
    within what is left of the call: each engine is handed that as its
    SEARCH_ENGINE_DEADLINE_S, and answers or says it ran out of time."""
    left = run.left(run.web_end)
    if left < STEP_MIN_S:
        return Outcome(reason=f"the web engines were not asked: the call's {_call_s(run.rt.config):g}s were up")
    sites = [run.t.host]
    if not _same_registrable(run.home_url, run.t.origin) and _host(run.home_url):
        sites.append(_host(run.home_url))  # where the site redirects: the engines know it there
    cap = float(run.rt.config.SEARCH_ENGINE_DEADLINE_S)
    rt = search_mod.with_limits(run.rt, SEARCH_ENGINE_DEADLINE_S=min(cap, max(STEP_MIN_S, left - 2)), why=_call_left(run.rt.config))
    try:
        async with asyncio.timeout(left):
            reply = await search_mod.search(rt, run.query, run.lang, None, list(FALLBACK_ENGINES), run.n, None,
                                            sites=sites)
    except TimeoutError:
        return Outcome(reason=f"the web engines did not answer within the {left:.0f}s left of the call")
    except Exception as e:  # the fallback's bug must not lose what was tried; logged
        log.exception("site_search: web fallback for %s", run.t.home)
        return Outcome(reason=f"web engines: {net.bug(e)}")
    hits = [SiteHit(title=h.title or h.url, url=h.url, snippet=h.snippet) for h in reply.results]
    prefix = urlsplit(run.t.home_dir).path
    if prefix not in ("", "/"):
        # a docs version or a forum below a portal: its own pages first
        hits.sort(key=lambda h: not urlsplit(h.url).path.startswith(prefix))
    note = f"web engines with site:{' or site:'.join(sites)} ({why}): {reply.summary}"
    if not hits:
        return Outcome(reason=f"the web engines found nothing on {run.t.host} either: {reply.summary}", notes=[note])
    return Outcome(ok=True, hits=hits, notes=[note])


SUGGESTIONS_MAX = 10


async def _suggestions(run):
    """the site's own suggestions for the query (its opensearch suggestions
    template), when its search found little: other spellings, the names the
    site uses. a nicety: at most SUGGEST_S of what is left of the call, and
    never raises (a suggestions answer nested too deeply lost the whole
    reply with its results, 2026-11-24)."""
    if not run.suggest:
        return []
    until = min(run.web_end, asyncio.get_running_loop().time() + SUGGEST_S)
    try:
        page = await _get(run, fill(run.suggest, run.query, SUGGESTIONS_MAX), 200_000, search=True, until=until)
        if page.error:
            run.tried.append(f"suggestions: {page.error}")
            return []
        try:
            data = jsonshape.loads(page.text)
        except ValueError as e:
            run.tried.append(f"suggestions: not json ({str(e)[:80]})")
            return []
        words = [s.strip() for s in _arr(data[1]) if isinstance(s, str)] if isinstance(data, list) and len(data) >= 2 else []
        found = [s for s in dict.fromkeys(words) if s and s.lower() != run.query.lower()]
        if len(found) > SUGGESTIONS_MAX:
            run.tried.append(f"suggestions: {len(found)} given, the first {SUGGESTIONS_MAX} kept")
        return found[:SUGGESTIONS_MAX]
    except Exception as e:  # suggestions are a nicety; the reply stands without them; logged
        log.exception("site_search: suggestions of %s", run.t.home)
        run.tried.append(f"suggestions: {net.bug(e)}")
        return []


def _reply(run, out=None, method=None, how="", error=""):
    hits = list(out.hits) if out is not None else []
    notes = [*run.notes, *(out.notes if out is not None else [])]
    hits, dropped = usable(hits, run.home_url or run.t.home)
    if dropped:
        notes.append(dropped)
    if len(hits) > run.n:
        notes.append(f"{len(hits)} results, the first {run.n} shown (raise max_results for more)")
        hits = hits[:run.n]
    total = out.total if out is not None else None
    if total is not None and total > len(hits):
        notes.append(f"{total} results in all, {len(hits)} shown"
                     + ("; raise max_results or open search_url for the rest" if out and out.search_url else "; raise max_results for more"))
    return SiteSearchReply(site=run.t.home, query=run.query, how=how or (method.label if method else ""),
                           search_url=out.search_url if out is not None else "", total=total, results=hits,
                           suggestions=out.suggestions if out is not None else [], notes=list(dict.fromkeys(notes)),
                           tried=run.tried, error=error)


async def _search(run, family):
    if family == "web":
        out = await _web(run, "asked for: method='web'")
        return _reply(run, out, how="site: fallback (web engines)", error="" if out.ok else out.reason)
    own, method = None, None
    own_s = max(0.0, run.left())
    try:
        async with asyncio.timeout_at(run.own_end):
            own, method = await _own(run, family)
    except TimeoutError:
        run.passing = True
        run.tried.append(f"the site's own search: stopped after {own_s:.0f}s (discovery and tries together; the rest of "
                         f"the call's {_call_s(run.rt.config):g}s is for the web engines and the pages)")
    # the site's own search answered, found or not: a web answer after it
    # is the answer, not a stand-in for a search that failed
    run.answered = own is not None and own.ok
    if own is not None and own.ok and own.hits:
        return _reply(run, own, method)
    # an outcome that answered (ok) comes with the method that gave it (_own)
    label = method.label if method is not None else ""
    if family != "auto":
        # a method the caller chose answers for itself, found or not
        if own is not None and own.ok:
            reply = _reply(run, own, method)
            return reply.model_copy(update={"suggestions": reply.suggestions or await _suggestions(run),
                                            "notes": [*reply.notes, f"{label} found nothing; method='auto' also asks the web engines"]})
        return _reply(run, own, method, error=f"method={family} did not answer (see tried); method='auto' tries every way")
    if own is not None and own.ok:
        why = f"{label} found nothing"
    elif own is not None and own.pause:
        why = "the site asked for a pause"
    elif own is not None and own.dead:
        why = "the site did not answer (see tried)"
    else:
        why = "the site's own search could not be used (see tried)"
    web = await _web(run, why)
    suggestions = own.suggestions if own is not None else []
    if not web.ok or len(web.hits) < 3:
        suggestions = suggestions or await _suggestions(run)
    if own is not None and own.ok and own.search_url:
        run.notes.append(f"the site's own results page for the query (it found nothing): {own.search_url}")
    if web.ok:
        reply = _reply(run, web, how=f"site: fallback (web engines; {why})")
    else:
        run.tried.append(web.reason)
        error = (f"nothing found: {label} answered with no results, and the web engines found nothing on {run.t.host}"
                 if own is not None and own.ok else
                 f"no search of {run.t.host} answered: the site's own search could not be used and the web engines found "
                 f"nothing (see tried)")
        reply = _reply(run, own if own is not None and own.ok else None, method if own is not None and own.ok else None,
                       error=error)
        reply = reply.model_copy(update={"notes": [*reply.notes, *web.notes]})
    return reply.model_copy(update={"suggestions": suggestions})


# what a page's envelope (url, title, notes, tried) adds to the reply over
# its text, and the least text a page read is worth
PAGE_ENVELOPE_CHARS = 700
PAGE_MIN_CHARS = 500


async def _pages(rt, reply, read, focus, lang, end):
    """(pages, notes): the top `read` results read within what is left of
    the call (`end`, loop time). fetch_many is handed that as its deadline,
    so the pages read in time come back and each other one says why not;
    their share of text keeps the whole reply under REPLY_MAX_CHARS."""
    urls = list(dict.fromkeys(h.url for h in reply.results))[:read]
    if not urls:
        return [], []
    left = end - asyncio.get_running_loop().time()
    if left < STEP_MIN_S:
        return [], [f"the top {len(urls)} results were not read: the call's {_call_s(rt.config):g}s were up (fetch reads them)"]
    room = REPLY_MAX_CHARS - len(reply_json(reply)) - PAGE_ENVELOPE_CHARS * len(urls)
    share = max(PAGE_MIN_CHARS, min(6000, min(PAGES_BUDGET_CHARS, room) // len(urls)))
    wanted = reply.query if (focus or "").lower() == "auto" else focus
    requests = [FetchRequest.model_validate({"url": u, "lang": lang, "max_chars": share, "focus": wanted or None})
                for u in urls]
    cap = float(rt.config.FETCH_DEADLINE_S)
    bounded = search_mod.with_limits(rt, FETCH_MANY_DEADLINE_S=max(1.0, left - 2),
                                     FETCH_DEADLINE_S=min(cap, max(STEP_MIN_S, left - 2)), why=_call_left(rt.config))
    try:
        async with asyncio.timeout(left):
            pages = await fetch_mod.fetch_many(bounded, requests)
    except TimeoutError:
        return [], [f"the top {len(urls)} results could not be read within the {left:.0f}s left of the call "
                    f"(fetch reads them)"]
    late = {id(p) for p in pages if (p.error or "").startswith(("not finished within", "not started within"))}
    if not late:
        return pages, []
    why = f"not read within the {left:.0f}s left of site_search's {_call_s(rt.config):g}s; fetch it on its own"
    return ([p.model_copy(update={"error": why}) if id(p) in late else p for p in pages],
            [f"{len(late)} of the {len(urls)} pages were not read in time (see their error)"])


def _text_arg(value):
    """a text argument as a str: None as "", a list of strings as its parts
    joined (a model that sent ["a", "b"]), anything else as its str()."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, (list, tuple)):
        return " ".join(_text_arg(v) for v in value)
    return str(value)


def _count(value, default, lo, hi):
    """an integer argument within [lo, hi], `default` for none (or 0 where
    0 is no count); ValueError for what is no number (inf as well)."""
    if value is None or value == "" or value is False:
        return default
    try:
        n = int(value)
    except (TypeError, ValueError, OverflowError):
        try:
            n = int(float(value))
        except (TypeError, ValueError, OverflowError):
            raise ValueError(f"{value!r} is no number") from None
    return max(lo, min(n or default, hi))


def _flag(value):
    """a boolean argument: true, 1, "true", "yes"; "false" and "0" are false."""
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    return bool(value)


def _cached_reply(raw):
    """the reply kept in the cache, None when there is none, it is past its
    own ttl (a degraded answer is kept DEGRADED_TTL_S) or of another shape."""
    if not isinstance(raw, dict) or not isinstance(raw.get("reply"), dict):
        return None
    try:
        # float("") of a missing value raises as float(None) of a null one: no reply either way
        if time.time() - float(raw.get("stored", "")) > float(raw.get("ttl", "")):
            return None
        return SiteSearchReply.model_validate(raw["reply"]).model_copy(update={"cached": True})
    except (TypeError, ValueError):
        return None


async def site_search(rt, site, query, lang=None, max_results=20, read=0, focus=None, fresh=False, method=None):
    """search inside one website with its own search, as a SiteSearchReply.
    `site` a domain or url (a path picks a section: a docs version, a forum
    below a portal); `method` forces one way (FAMILIES: "web" for the web
    engines alone); `read=N` also reads the top N results (`focus` their
    passages, "auto" the query's words); `fresh` skips the caches and finds
    the method again. answers within CALL_DEADLINE_S, the pages included.
    never raises: every failure is in `error` and `tried`; a reply without
    results names the calls worth making next (`next`)."""
    rt = search_mod.with_limits(rt, GITHUB_AUTH="none")
    reply = await _site_search(rt, site, query, lang, max_results, read, focus, fresh, method)
    if reply.results:
        return reply
    # _host: a site target() refused keeps the caller's text, and urlsplit
    # raised out of site_search for "http://[::1" (review 2026-11-27)
    return reply.model_copy(update={"next": nextcalls.for_site_search(reply, _host(reply.site))})


async def _site_search(rt, site, query, lang, max_results, read, focus, fresh, method):
    loop = asyncio.get_running_loop()
    end = loop.time() + _call_s(rt.config)
    notes = []
    query = " ".join(CONTROL_CHARS.sub(" ", _text_arg(query)).split())
    if len(query) > QUERY_MAX_CHARS:
        head = query[:QUERY_MAX_CHARS + 1]
        cut = head.rsplit(" ", 1)[0] if " " in head else query[:QUERY_MAX_CHARS]
        notes.append(f"the query was cut to its first {len(cut)} of {len(query)} characters: a site search takes keywords")
        query = cut
    site = _text_arg(site)
    try:
        t = target(site)
    except ValueError as e:
        return SiteSearchReply(site=site[:300], query=query, error=f"not searched: {e}", notes=notes)
    if not query:
        return SiteSearchReply(site=t.home, query=query, error="empty query: nothing was searched", notes=notes)
    family = _text_arg(method).strip().lower() or "auto"
    if family not in FAMILIES:
        return SiteSearchReply(site=t.home, query=query, notes=notes,
                               error=f"not searched: method={method!r} is none of {', '.join(FAMILIES)}")
    try:
        n = _count(max_results, 20, 1, MAX_RESULTS)
        read = _count(read, 0, 0, READ_MAX)
    except ValueError as e:
        return SiteSearchReply(site=t.home, query=query, notes=notes,
                               error=f"not searched: max_results and read are numbers ({e})")
    given = _text_arg(lang).strip().lower().replace("_", "-").split("-")[0]
    if given and not re.fullmatch(r"[a-z]{2,3}", given):
        notes.append(f"lang={_text_arg(lang)[:20]!r} is no iso 639-1 code: the site's language was guessed instead")
        given = ""
    lang = given or fetch_mod.guess_lang(t.home) or "en"
    fresh = _flag(fresh)
    focus = _text_arg(focus).strip() or None
    try:
        async with asyncio.timeout(min(VET_S, _call_s(rt.config))):
            await net.vet_url(t.home)
    except net.UnsafeUrl as e:
        return SiteSearchReply(site=t.home, query=query, error=f"refused: {e}", notes=notes)
    except TimeoutError:
        return SiteSearchReply(site=t.home, query=query, notes=notes,
                               error=f"not searched: {t.host} did not resolve within {VET_S}s; worth a retry later")
    except RequestException as e:
        # vet_url raises curl_cffi's DNSError, an OSError, for a name that
        # does not resolve: it read as "no usable host name" (2026-11-24)
        return SiteSearchReply(site=t.home, query=query, notes=notes,
                               error=f"not searched: {t.host} does not resolve here ({net.describe(e)})")
    except (UnicodeError, ValueError, OSError) as e:
        # a host name dns cannot even look up (an empty or overlong label)
        return SiteSearchReply(site=t.home, query=query, notes=notes,
                               error=f"not searched: {t.host} is no usable host name ({e})")
    key = f"sitesearch|v{DOC_VERSION}|{t.key}|{t.home}|{lang}|{n}|{family}|{query}"
    reply = None if fresh else _cached_reply(await _cache_get(rt, key, RESULT_TTL_S))
    if reply is None:
        run = _Run(rt, t, query, lang, n, fresh, end, read)
        run.notes += notes
        try:
            async with asyncio.timeout_at(end):
                reply = await _search(run, family)
        except TimeoutError:
            reply = _reply(run, error=f"timed out after {_call_s(rt.config):g}s (see tried for what was done); worth one "
                                      f"retry, or method='web' for the web engines alone")
        except Exception as e:  # the reply names the failure; the log keeps the traceback
            log.exception("site_search: %s %r", t.home, query)
            reply = _reply(run, error=net.bug(e))
        if reply.results and not reply.error:
            # the web engines standing in for a site search that failed for
            # a reason that may pass: kept briefly, so the site is asked again
            degraded = reply.how.startswith("site: fallback (web engines;") and run.passing and not run.answered
            if degraded:
                reply = reply.model_copy(update={"notes": [*reply.notes, (
                    f"the site's own search failed for a reason that may pass (see tried); this answer of the web "
                    f"engines is kept {DEGRADED_TTL_S // 60} min only, then the site is asked again")]})
            await _cache_put(rt, key, {"stored": time.time(), "ttl": DEGRADED_TTL_S if degraded else RESULT_TTL_S,
                                       "reply": reply.model_dump(exclude={"pages"})})
    if read and reply.results:
        try:
            pages, page_notes = await _pages(rt, reply, read, focus, lang, end)
            reply = reply.model_copy(update={"pages": pages, "notes": [*reply.notes, *page_notes]})
        except Exception as e:  # the results stand without the pages; logged
            log.exception("site_search: reading the results of %s", t.home)
            reply = reply.model_copy(update={"notes": [*reply.notes, f"reading the results failed: {net.bug(e)}"]})
    return reply
