"""`links`: the links of a page (to walk a site, find its pdfs, its
downloads, the next page of a listing), or the urls of a site's sitemap
(to map a site without reading it). the page is read like any fetch, walls,
rescues and all, as raw html."""

import re
from urllib.parse import urljoin, urlsplit, urlunsplit

from selectolax.parser import HTMLParser

from . import fetch as fetch_mod
from .models import Link, LinksReply

MAX_LINKS = 300
SITEMAP_MAX = 2000
_LOC = re.compile(r"<loc>\s*([^<\s]+)\s*</loc>", re.I)


def _same_site(a, b):
    ha, hb = (urlsplit(a).hostname or "").lower(), (urlsplit(b).hostname or "").lower()
    ha, hb = ha.removeprefix("www."), hb.removeprefix("www.")
    return ha == hb or ha.endswith("." + hb) or hb.endswith("." + ha)


def _matcher(match):
    if not match:
        return lambda url, text: True
    try:
        rx = re.compile(match, re.I)
    except re.error:
        low = match.lower()
        return lambda url, text: low in url.lower() or low in text.lower()
    return lambda url, text: bool(rx.search(url) or rx.search(text))


def extract(html, base, match=None, same_site=False):
    """(links, total) of a page: absolute http(s) urls without fragments,
    each once, with its anchor text; filtered by `match` (a regex or plain
    words, against url and text) and `same_site`."""
    tree = HTMLParser(html)
    base_tag = tree.css_first("base[href]")
    if base_tag is not None:
        base = urljoin(base, base_tag.attributes.get("href") or "")
    ok = _matcher(match)
    out, seen = [], set()
    for a in tree.css("a[href]"):
        href = (a.attributes.get("href") or "").strip()
        if not href or href.startswith(("javascript:", "mailto:", "tel:", "#", "data:")):
            continue
        url = urljoin(base, href)
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https"):
            continue
        url = urlunsplit(parts._replace(fragment=""))
        if url in seen:
            continue
        seen.add(url)
        text = " ".join((a.text(separator=" ") or a.attributes.get("title") or "").split())[:160]
        if same_site and not _same_site(url, base):
            continue
        if ok(url, text):
            out.append(Link(url=url, text=text))
    return out, len(seen)


async def links(rt, url, match=None, same_site=False, max_links=100, sitemap=False, lang=None):
    max_links = max(1, min(int(max_links or 100), MAX_LINKS))
    if sitemap:
        return await _sitemap(rt, url, match, max_links)
    page = await fetch_mod.fetch(rt, url, lang, max_chars=4_000_000, raw=True)
    if page.error:
        return LinksReply(url=url, error=page.error, notes=[*page.notes, *(f"tried {t}" for t in page.tried)])
    found, total = extract(page.text, page.via if page.via.startswith("http") else url, match, same_site)
    notes = [f"{total} distinct links on the page, {len(found)} match"
             + (f", the first {max_links} shown (raise max_links, or narrow with match)" if len(found) > max_links else "")]
    if page.notes:
        notes += page.notes
    return LinksReply(url=url, via=page.via, total=len(found), links=found[:max_links], notes=notes)


async def _sitemap(rt, url, match, max_links):
    """the urls of a site's sitemap: robots.txt's Sitemap lines, else
    /sitemap.xml; sitemap indexes are followed one level (up to 5 children)."""
    parts = urlsplit(url if "://" in url else "https://" + url)
    root = f"{parts.scheme}://{parts.netloc}"
    notes, maps = [], []
    robots = await fetch_mod.fetch(rt, root + "/robots.txt", max_chars=200_000, raw=True)
    if not robots.error:
        maps = [line.split(":", 1)[1].strip() for line in robots.text.splitlines()
                if line.lower().startswith("sitemap:")]
    if not maps:
        # docs sites often keep their sitemap under their own path
        # (docs.astral.sh/uv/sitemap.xml), not at the root
        base = parts.path.rstrip("/")
        maps = list(dict.fromkeys([*( [f"{root}{base}/sitemap.xml"] if base else []), root + "/sitemap.xml",
                                   root + "/sitemap_index.xml"]))
        notes.append(f"no Sitemap line in robots.txt; tried {', '.join(m.removeprefix(root) for m in maps)}")
    ok = _matcher(match)
    urls, seen_maps = [], set()
    queue = list(maps[:5])
    while queue and len(urls) < SITEMAP_MAX:
        sm = queue.pop(0)
        if sm in seen_maps:
            continue
        seen_maps.add(sm)
        page = await fetch_mod.fetch(rt, sm, max_chars=8_000_000, raw=True)
        if page.error:
            notes.append(f"{sm}: {page.error}")
            continue
        locs = _LOC.findall(page.text)
        if not locs:
            notes.append(f"{sm}: no <loc> entries (not a sitemap)")
            continue
        if "<sitemapindex" in page.text[:2000].lower():
            children = [loc for loc in locs if ok(loc, "")] or locs
            queue.extend(children[:5])
            notes.append(f"{sm} is an index of {len(locs)} sitemaps; read {min(5, len(locs))}")
            continue
        urls.extend(loc for loc in locs if ok(loc, ""))
    if not urls and not notes:
        notes.append("the sitemap lists no urls")
    found = list(dict.fromkeys(urls))
    notes.insert(0, f"{len(found)} urls from {len(seen_maps)} sitemap(s)"
                 + (f", the first {max_links} shown" if len(found) > max_links else ""))
    return LinksReply(url=url, via=", ".join(sorted(seen_maps))[:300], total=len(found),
                      links=[Link(url=u) for u in found[:max_links]], notes=notes,
                      error="" if found else "no sitemap urls found (see notes)")
