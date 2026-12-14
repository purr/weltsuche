"""`links`: the links of a page (to walk a site, find its pdfs, its
downloads, the next page of a listing), or the urls of a site's sitemap
(to map a site without reading it). the page is read like any fetch, walls,
rescues and all, as raw html."""

import asyncio
import html as html_mod
import json
import re
from urllib.parse import unquote, urljoin, urlsplit, urlunsplit

from selectolax.parser import HTMLParser

from . import fetch as fetch_mod
from . import formats
from . import request as request_mod
from .models import Link, LinksReply

MAX_LINKS = 300
# the page source links reads, in characters
SOURCE_MAX_CHARS = 4_000_000
SITEMAP_MAX = 2000
# sitemaps read from robots.txt, and children read from a sitemap index
SITEMAP_FILES = 5
LINK_TEXT_CHARS = 160
# a browser drops tabs and line breaks anywhere in a url
_URL_NOISE = re.compile(r"[\t\r\n]")
_WAYBACK = re.compile(r"^https?://web\.archive\.org/web/[^/]+/(https?://.+)$", re.I)
# a sitemap's <loc> and <lastmod> read by pattern, for xml that does not
# parse. the value is stripped afterwards: with \s* on both sides of a lazy
# [^<]*?, an unclosed <loc> before 3,000 spaces took 31 s (review 2026-11-25)
_SITEMAP_FIELD = re.compile(r"<(loc|lastmod)>(?:\s*<!\[CDATA\[([^<]*)\]\]>\s*|([^<]*))</(?:loc|lastmod)>", re.I)
_INDEX_ROOT = re.compile(r"<(?:[\w.-]+:)?(sitemapindex|urlset)[\s>]", re.I)


def _same_site(a, b):
    ha, hb = (urlsplit(a).hostname or "").lower(), (urlsplit(b).hostname or "").lower()
    ha, hb = ha.removeprefix("www."), hb.removeprefix("www.")
    return ha == hb or ha.endswith("." + hb) or hb.endswith("." + ha)


_REPEAT_AT = re.compile(r"[*+]|\{\d*(?:,\d*)?\}")


def backtracks(pattern):
    """whether a regular expression repeats a group that holds a repeat of
    its own ((a+)+, (\\w+\\s?)*, (.*x){2,}). on a link that does not match,
    such a pattern backtracks exponentially: (\\w+\\s?)+\\.pdf$ took 2.8 s
    on 24 letters (2026-11-24), and python's re holds the event loop, every
    other tool call included, all that time."""
    p = re.sub(r"\\.", "e", pattern)  # an escape is one plain atom
    p = re.sub(r"\[\^?\]?[^\]]*\]", "c", p)  # and so is a character class
    while m := re.search(r"\(([^()]*)\)", p):  # an innermost group
        holds = "\0" in m.group(1) or bool(_REPEAT_AT.search(m.group(1)))
        if holds and _REPEAT_AT.match(p, m.end()):
            return True
        p = p[: m.start()] + ("\0" if holds else "g") + p[m.end():]
    return False


# backtracks() misses quantifier chains and alternation (.*a.*b.*c.*\.pdf$ ran past 90 s on 900 characters,
# (a|aa)+\.pdf$ is exponential): a regex match runs in request's child python (security review 2026-12-01)
_MATCH_CHILD = """\
import json, re, sys
from urllib.parse import unquote
rx = re.compile(json.loads(sys.stdin.buffer.readline()), re.I)
hits = []
for line in sys.stdin.buffer:
    url, text = json.loads(line)
    hits.append(bool(rx.search(url) or rx.search(unquote(url)) or rx.search(text)))
sys.stdout.write(json.dumps(hits))
"""


class MatchStopped(Exception):
    """a regex `match` that ran past request.FIND_TIMEOUT_S or failed in its
    child; the message says why."""


class Matcher:
    """`match` as links, crawl and find_files filter by it: a regular
    expression when it has the marks of one (\\.pdf$, manual|handbuch), else
    plain words, any of which the url or the link text contains
    (case-insensitive). ValueError for an expression that backtracks (see
    backtracks)."""

    def __init__(self, match):
        self.text = str(match or "").strip()
        self.regex = None
        self.words = []
        if not self.text:
            return
        if re.search(r"[\\^$.|?*+()\[\]{}]", self.text):
            try:
                re.compile(self.text, re.I)
                self.regex = self.text
            except re.error:
                pass  # not a valid expression: taken as words
        if self.regex is not None:
            if backtracks(self.regex):
                raise ValueError("it repeats a group that repeats inside, like (a+)+ or (\\w+\\s?)*, which can make "
                                 "the regular expression run for minutes on one link; write it without, e.g. "
                                 "\\.pdf$, \\.(pdf|xls)$ or manual|handbuch")
            return
        self.words = [w.lower() for w in self.text.split() if w]

    async def which(self, pairs):
        """[whether it matches] per (url, text) of `pairs`; MatchStopped for a
        regex that did not end within request.FIND_TIMEOUT_S."""
        if not self.text:
            return [True] * len(pairs)
        if self.regex is None:
            return [any(w in f"{unquote(url)} {text or ''}".lower() for w in self.words) for url, text in pairs]
        if not pairs:
            return []
        payload = json.dumps(self.regex).encode() + b"\n" + b"".join(
            json.dumps([url, text or ""]).encode() + b"\n" for url, text in pairs)
        try:
            out = await request_mod.run_child(_MATCH_CHILD, payload)
        except TimeoutError:
            raise MatchStopped(f"match {self.text[:200]!r} stopped after {request_mod.FIND_TIMEOUT_S}s: the regular "
                               f"expression backtracks on these links (a chain like .*a.*b, or a repeated "
                               f"alternation like (a|aa)+); a narrower one (\\.pdf$, manual|handbuch) matches at "
                               f"once") from None
        except (request_mod.ChildUnstarted, request_mod.ChildFailed) as e:
            raise MatchStopped(f"match {self.text[:200]!r} could not be run: {e}") from None
        try:
            hits = json.loads(out)
        except ValueError:
            hits = None
        if not isinstance(hits, list) or len(hits) != len(pairs):
            raise MatchStopped(f"match {self.text[:200]!r}: its child answered {len(out)} unreadable bytes")
        return [bool(h) for h in hits]


def _joined(base, href):
    """(href resolved against base, its parts), or None for an href urllib
    cannot read (http://[::1, a host that fails nfkc): one such link lost a
    whole page's links before (2026-11-24)."""
    try:
        url = urljoin(base, href)
        return url, urlsplit(url)
    except ValueError:
        return None


def _link_text(a):
    """the anchor's text, else an image's alt, the aria-label, the title or
    an area's alt."""
    text = " ".join((a.text(separator=" ") or "").split())
    if not text:
        img = a.css_first("img[alt]")
        text = " ".join(((img.attributes.get("alt") if img is not None else None) or a.attributes.get("aria-label")
                         or a.attributes.get("title") or a.attributes.get("alt") or "").split())
    return text[:LINK_TEXT_CHARS]


def extract(html, base, same_site=False):
    """(links, total, malformed) of a page: absolute http(s) urls of its
    a[href] and area[href] without fragments, each once with the first text
    that is not empty (an image link first, its text link after), filtered
    by `same_site`; `malformed` counts the hrefs that could not be read, a
    <base> among them. <base href> counts only when it leads to http(s).
    a `match` filters them afterwards (Matcher.which)."""
    tree = HTMLParser(html)
    malformed = 0
    page = base.split("#", 1)[0]
    base_tag = tree.css_first("base[href]")
    if base_tag is not None:
        joined = _joined(base, _URL_NOISE.sub("", base_tag.attributes.get("href") or "").strip())
        if joined is None:
            malformed += 1  # the links resolve against the page itself
        elif joined[1].scheme in ("http", "https"):
            base = joined[0]
    texts = {}
    # one selector in page order: modest lists "a[href], area[href]" group by group
    for a in (n for n in tree.css("[href]") if n.tag in ("a", "area")):
        href = _URL_NOISE.sub("", a.attributes.get("href") or "").strip()
        if not href or href.startswith(("javascript:", "mailto:", "tel:", "#", "data:")):
            continue
        joined = _joined(base, href)
        if joined is None:
            malformed += 1
            continue
        url, parts = joined
        if parts.scheme not in ("http", "https"):
            continue
        url = urlunsplit(parts._replace(fragment=""))
        if "#" in href and url == page:
            continue  # a fragment of this very page
        if not texts.get(url):
            texts[url] = _link_text(a)
    out = [Link(url=url, text=text) for url, text in texts.items() if not same_site or _same_site(url, base)]
    return out, len(texts), malformed


def base_of(reply, url):
    """(the url a fetched page's links resolve against, how it was read).
    an archived copy keeps the original markup (wayback's id_ mode), so its
    links are resolved against the original url and lead to the live site."""
    via = reply.via or ""
    if not via.startswith(("http://", "https://")):
        return url, ""
    m = _WAYBACK.match(via)
    if m:
        return m.group(1), "an archived copy (web.archive.org)"
    host = (urlsplit(via).hostname or "").lower().removeprefix("www.")
    if host in fetch_mod.ARCHIVE_TODAY_NAMES:
        return url, "an archived copy (archive.today)"
    if host == "r.jina.ai":
        return url, "the jina reader"
    return via, ""


async def links(rt, url, match=None, same_site=False, max_links=100, sitemap=False, lang=None, fresh=False):
    max_links = max(1, min(int(max_links or 100), MAX_LINKS))
    try:
        ok = Matcher(match)
    except ValueError as e:
        return LinksReply(url=url, error=f"match {match!r} not used: {e}")
    if sitemap:
        return await _sitemap(rt, url, ok, max_links, fresh)
    page = await fetch_mod.fetch(rt, url, lang, max_chars=SOURCE_MAX_CHARS, raw=True, fresh=fresh)
    if page.error:
        return LinksReply(url=url, error=page.error, notes=[*page.notes, *(f"tried {t}" for t in page.tried)])
    found, total, malformed = await asyncio.to_thread(extract, page.text, base_of(page, url)[0], same_site)
    try:
        hits = await ok.which([(link.url, link.text) for link in found])
    except MatchStopped as e:
        return LinksReply(url=url, via=page.via, error=str(e))
    found = [link for link, hit in zip(found, hits) if hit]
    notes = [f"{total} distinct links on the page, {len(found)} match"
             + (f", the first {max_links} shown (raise max_links, or narrow with match)" if len(found) > max_links else "")]
    if malformed:
        notes.append(f"{malformed} href{'s' if malformed > 1 else ''} that are no readable url (like http://[::1) left out")
    if page.truncated:
        # fetch's own note pointed to an offset to read on from, which links
        # does not take (review 2026-11-25)
        notes.append(f"the page's source is longer than {SOURCE_MAX_CHARS:,} characters: links after that are not listed")
    notes += [n for n in page.notes if not (page.truncated and n.startswith("cut at "))]
    return LinksReply(url=url, via=page.via, total=len(found), links=found[:max_links], notes=notes)


def _sitemap_entries(xml):
    """(kind, [(loc, lastmod)]) of a sitemap, at most SITEMAP_MAX; ("", [])
    for none. xml that stops parsing early is read by pattern."""
    stopped = []
    read = formats.sitemap(xml, SITEMAP_MAX, stopped=stopped)
    kind, entries = read or ("", [])
    # a sitemap that parsed to its end holds what it read; every one was read
    # by pattern once more before formats said why it stopped (review
    # 2026-11-25)
    if not stopped:
        return kind, entries
    # sitemaps with a raw & in a url, an html entity or a php warning before
    # <?xml are common, and the xml parser stops at the first one: the
    # pattern read all their entries before the port (2026-11-25)
    found = []
    for m in _SITEMAP_FIELD.finditer(xml):
        value = html_mod.unescape((m.group(2) if m.group(2) is not None else m.group(3)).strip())
        if m.group(1).lower() == "lastmod":
            # a lastmod belongs to the loc before it in its entry
            if found and not found[-1][1]:
                found[-1] = (found[-1][0], value)
        elif value:
            if len(found) >= SITEMAP_MAX:
                break
            found.append((value, ""))
    if len(found) <= len(entries):
        return kind, entries
    root = _INDEX_ROOT.search(xml)
    return (root.group(1).lower() if root else "urlset"), found


async def _sitemap(rt, url, ok, max_links, fresh=False):
    """the urls of a site's sitemap: robots.txt's Sitemap lines, else
    /sitemap.xml; a sitemap index is followed one level (SITEMAP_FILES of
    its children, those that match first). the walk reads several files, so
    like fetch_many it answers within FETCH_MANY_DEADLINE_S, with what it
    read by then and what it did not."""
    parts = urlsplit(url if "://" in url else "https://" + url)
    root = f"{parts.scheme}://{parts.netloc}"
    budget = float(rt.config.FETCH_MANY_DEADLINE_S)
    loop = asyncio.get_running_loop()
    end = loop.time() + budget
    late = f"no answer within the walk's {budget:.0f} s (FETCH_MANY_DEADLINE_S)"

    async def read(target, max_chars, rescue=True):
        left = end - loop.time()
        if left <= 0:
            raise TimeoutError
        return await asyncio.wait_for(fetch_mod.fetch(rt, target, max_chars=max_chars, raw=True, rescue=rescue, fresh=fresh),
                                      left)

    # robots.txt and the guessed places are read without rescues: a 404 there
    # means no sitemap, and an archived copy of a removed one is not the
    # site's (docs.astral.sh, 2026-11-24: two 404s went on to web.archive.org
    # and archive.ph, 20 s for the call)
    notes, maps = [], []
    try:
        robots = await read(root + "/robots.txt", 200_000, rescue=False)
        why = f"robots.txt could not be read ({robots.error})" if robots.error else "no Sitemap line in robots.txt"
        if not robots.error:
            maps = list(dict.fromkeys(line.split(":", 1)[1].strip() for line in robots.text.splitlines()
                                      if line.strip().lower().startswith("sitemap:")))
    except TimeoutError:
        why = f"robots.txt: {late}"
    if len(maps) > SITEMAP_FILES:
        notes.append(f"robots.txt names {len(maps)} sitemaps; read the first {SITEMAP_FILES}, not "
                     + ", ".join(maps[SITEMAP_FILES:SITEMAP_FILES + 20]) + (" ..." if len(maps) > SITEMAP_FILES + 20 else ""))
    named = bool(maps)
    if not maps:
        # docs sites often keep their sitemap under their own path
        # (docs.astral.sh/uv/sitemap.xml), not at the root
        base = parts.path.rstrip("/")
        maps = list(dict.fromkeys([*( [f"{root}{base}/sitemap.xml"] if base else []), root + "/sitemap.xml",
                                   root + "/sitemap_index.xml"]))
        notes.append(f"{why}; tried {', '.join(m.removeprefix(root) for m in maps)}")
    urls, seen_maps = [], set()
    queue = [(m, 0) for m in maps[:SITEMAP_FILES]]
    while queue:
        if len(urls) >= SITEMAP_MAX:
            notes.append(f"stopped at {SITEMAP_MAX} urls (SITEMAP_MAX); not read: {', '.join(m for m, _ in queue)}")
            break
        sm, depth = queue.pop(0)
        if sm in seen_maps:
            continue
        seen_maps.add(sm)
        try:
            page = await read(sm, 8_000_000, rescue=named or depth > 0)
        except TimeoutError:
            notes.append(f"{sm}: {late}; not read either: {', '.join(m for m, _ in queue) or 'none'}")
            break
        if page.error:
            notes.append(f"{sm}: {page.error}")
            continue
        # formats.sitemap tells an index by its root in any namespace and
        # decodes entities: _LOC.findall kept &amp; in urls with a query and
        # missed an index behind a long prolog (2026-11-24)
        kind, entries = await asyncio.to_thread(_sitemap_entries, page.text)
        if not entries:
            notes.append(f"{sm}: no <loc> entries (not a sitemap)")
            continue
        locs = [loc for loc, _ in entries]
        if kind == "sitemapindex" and depth:
            notes.append(f"{sm}: an index inside an index, not followed (links with sitemap=true on its url reads it)")
            continue
        try:
            hits = await ok.which([(loc, "") for loc in locs])
        except MatchStopped as e:
            return LinksReply(url=url, via=", ".join(sorted(seen_maps))[:300], error=str(e), notes=notes)
        if kind == "sitemapindex":
            matching = [loc for loc, hit in zip(locs, hits) if hit]
            children = (matching or locs)[:SITEMAP_FILES]
            queue.extend((c, 1) for c in children)
            notes.append(f"{sm} is an index of {len(locs)} sitemaps"
                         + (f", {len(matching)} match" if ok.text else "") + f"; reading {', '.join(children)}")
            continue
        urls.extend(entry for entry, hit in zip(entries, hits) if hit)
    if not urls and not notes:
        notes.append("the sitemap lists no urls")
    found = {}
    for loc, lastmod in urls:
        found.setdefault(loc, lastmod)
    found = list(found.items())
    notes.insert(0, f"{len(found)} urls from {len(seen_maps)} sitemap(s)"
                 + (f", the first {max_links} shown" if len(found) > max_links else ""))
    return LinksReply(url=url, via=", ".join(sorted(seen_maps))[:300], total=len(found),
                      links=[Link(url=u, text=lastmod) for u, lastmod in found[:max_links]], notes=notes,
                      error="" if found else "no sitemap urls found (see notes)")
