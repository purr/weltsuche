"""results out of feeds and the json answers of the platforms' apis."""

import re
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime
from html import unescape
from urllib.parse import quote, urljoin, urlsplit

from ..engines.common import plain, query_tokens
from .htmlhits import _TAG, _cut, _drop_params
from .models import _Drift, SiteHit
from .opensearch import _arr, has_dtd, _int, _local, _obj, _str, _visible
from .platforms import _find

def rss_hits(text, base):
    """(hits, whether it is a feed at all) of an rss or atom document."""
    body = re.sub(r"^\s*<\?xml[^>]*\?>", "", (text or "").lstrip("﻿"), count=1)
    if has_dtd(body):
        return [], False
    try:
        root = ET.fromstring(body)
    except ET.ParseError:
        return [], False
    if _local(root.tag) not in ("rss", "feed", "rdf"):
        return [], False
    hits = []
    for el in root.iter():
        if _local(el.tag) not in ("item", "entry"):
            continue
        title = link = summary = when = ""
        for child in el:
            tag = _local(child.tag)
            value = (child.text or "").strip()
            if tag == "title":
                title = value
            elif tag == "link":
                href = child.attrib.get("href")
                if href and child.attrib.get("rel", "alternate") == "alternate":
                    link = link or href
                elif value:
                    link = link or value
            elif tag in ("description", "summary", "content", "encoded") and not summary:
                summary = value
            elif tag in ("pubdate", "published", "updated", "date") and not when:
                when = value
        url = urljoin(base, link) if link else ""
        if url.startswith(("http://", "https://")):
            hits.append(SiteHit(title=plain(title) or url, url=url, snippet=_cut(plain(summary)), date=_date(when)))
    return hits, True


def _date(value):
    """yyyy-mm-dd of an iso or rfc 822 date, "" otherwise."""
    value = (value or "").strip()
    m = re.match(r"(\d{4}-\d{2}-\d{2})", value)
    if m:
        return m.group(1)
    try:
        return parsedate_to_datetime(value).date().isoformat()
    except (TypeError, ValueError, IndexError):
        return ""


def _rendered(value):
    if isinstance(value, dict):
        value = _str(value.get("rendered")) or _str(value.get("raw"))
    return plain(unescape(_str(value)))


def _strip_tags(text):
    return " ".join(unescape(_TAG.sub(" ", _str(text))).split())


def _id(value):
    """a json id (a number or a string) as text, "" for anything else."""
    return _str(value).strip() if isinstance(value, (int, str)) and not isinstance(value, bool) else ""


def parse_discourse(data, m, n):
    if not isinstance(data, dict) or not ("posts" in data or "topics" in data or "grouped_search_result" in data):
        raise _Drift("no posts or topics in the json (not a discourse search answer)")
    group = _obj(data.get("grouped_search_result"))
    if group.get("error"):
        raise _Drift(f"discourse refused the search: {_str(group['error'])[:200] or 'an error'}")
    topics = {}
    for t in map(_obj, _arr(data.get("topics"))):
        if _id(t.get("id")):
            topics[_id(t.get("id"))] = t
    base = (m.extra.get("base") or "").rstrip("/")

    def topic_url(t, tid):
        return f"{base}/t/{quote(_str(t.get('slug')) or 'topic', safe='-_.~%')}/{quote(tid, safe='')}"

    hits, seen = [], set()
    for p in map(_obj, _arr(data.get("posts"))):
        tid = _id(p.get("topic_id"))
        if not tid:
            continue
        t = topics.get(tid) or {}
        number = _int(p.get("post_number"), 1)
        url = topic_url(t, tid) + (f"/{number}" if number not in (None, 1) and number > 0 else "")
        if url in seen:
            continue
        seen.add(url)
        about = [f"by {_str(p.get('username'))}" if _str(p.get("username")) else "",
                 f"{_int(p.get('like_count'))} likes" if _int(p.get("like_count")) else "",
                 f"topic of {_int(t.get('posts_count'))} posts" if _int(t.get("posts_count")) else "",
                 "solved" if t.get("has_accepted_answer") is True else ""]
        about = ", ".join(a for a in about if a)
        blurb = plain(_str(p.get("blurb")))
        title = _str(t.get("title")) or _str(t.get("fancy_title")) or plain(_str(p.get("topic_title_headline")))
        hits.append(SiteHit(title=unescape(title), url=url, snippet=_cut(f"{about}: {blurb}" if about else blurb),
                            date=_str(p.get("created_at"))[:10]))
    # topics found by title with no post listed
    for tid, t in topics.items():
        url = topic_url(t, tid)
        if not any(h.url == url or h.url.startswith(url + "/") for h in hits):
            hits.append(SiteHit(title=unescape(_str(t.get("title"))), url=url,
                                snippet=f"topic of {_int(t.get('posts_count')) or '?'} posts", date=_str(t.get("created_at"))[:10]))
    notes = []
    if group.get("more_full_page_results") and n > len(hits):
        notes.append(f"discourse answers {len(hits)} results a page and has more; open search_url for the rest")
    return hits, None, notes, []


def parse_mediawiki(data, m, n):
    if not isinstance(data, dict):
        raise _Drift("not a json object")
    if data.get("error"):
        err = data["error"]
        err = f"{_str(err.get('code'))}: {_str(err.get('info'))}" if isinstance(err, dict) else _str(err) or "an error"
        raise _Drift(f"the wiki's api refused: {err}"[:300])
    q = data.get("query")
    if not isinstance(q, dict) or "search" not in q:
        raise _Drift("no query.search in the answer (not a mediawiki api)")
    general = _obj(q.get("general"))
    server = _str(general.get("server"))
    if server.startswith("//"):
        server = "https:" + server
    server = server or m.extra.get("api", "").split("/w/")[0]
    article = _str(general.get("articlepath")) or "/wiki/$1"
    redirects = {_str(r.get("from")): _str(r.get("to")) for r in map(_obj, _arr(q.get("redirects")))}
    elsewhere = {_str(i.get("title")) for i in map(_obj, _arr(q.get("interwiki")))}
    extracts = {_str(p.get("title")): " ".join(_str(p.get("extract")).split()) for p in map(_obj, _arr(q.get("pages")))}
    rows = [r for r in map(_obj, _arr(q.get("search"))) if _str(r.get("title"))]
    titles = {_str(r["title"]) for r in rows}
    hits, stubs = [], []
    for r in rows:
        title = _str(r["title"])
        snippet = plain(_SEARCHMATCH.sub(r"\1", _str(r.get("snippet"))))
        target_ = redirects.get(title) or (_find(r"^#redirect\s*\[\[\s*([^\]|#]+)", snippet) if
                                           snippet.lower().startswith("#redirect") else "")
        if target_:
            stubs.append(title)
            target_ = target_.strip()
            if target_ in titles or target_.replace("_", " ") in titles or target_ in elsewhere:
                continue  # the page it points to is a hit of its own, or on another wiki
            title, snippet = target_, f"(redirected from {title}) " + extracts.get(target_, "")
        elif snippet.startswith(("[[", "{{", "|", "=", "'")) or len(snippet) < 40:
            # basic search's snippet is the page's first lines of wikitext;
            # the lead in plain text where the wiki has TextExtracts
            snippet = extracts.get(title) or wikitext_plain(snippet)
        url = server + article.replace("$1", quote(title.replace(" ", "_"), safe="/:@!$*(),;~'"))
        section = _str(r.get("sectiontitle"))
        if section:
            url += "#" + quote(section.replace(" ", "_"), safe="/:@!$*(),;~'.")
        about = f"{_int(r.get('wordcount'))} words" if _int(r.get("wordcount")) and not target_ else ""
        hits.append(SiteHit(title=title + (f" § {section}" if section else ""), url=url,
                            snippet=_cut(f"{about}: {snippet}" if about and snippet else about or snippet),
                            date=_str(r.get("timestamp"))[:10]))
    info = _obj(q.get("searchinfo"))
    suggestions = [_str(info["suggestion"])] if _str(info.get("suggestion")) else []
    notes = [f"{len(stubs)} redirect pages among the hits shown as the page they lead to, or left out where that "
             f"page is a hit itself: {', '.join(stubs[:5])}"] if stubs else []
    return hits, _int(info.get("totalhits")), notes, suggestions


# [^<]*: (.*?) with re.S ran from every unclosed span to the end of the text
_SEARCHMATCH = re.compile(r'<span class="searchmatch">([^<]*)</span>')


def wikitext_plain(text):
    """the words of a wikitext snippet: categories, language links,
    templates and markup dropped, [[target|label]] as its label."""
    text = re.sub(r"\{\{[^{}]*\}\}", " ", text)
    text = re.sub(r"\[\[\s*(?:category|kategorie|catégorie|categoría|категория|[a-z]{2,3}(?:-[a-z]+)?)\s*:[^\]]*\]\]", " ", text, flags=re.I)
    text = re.sub(r"\[\[(?:[^\]|]*\|)?([^\]]*)\]\]", r"\1", text)
    text = re.sub(r"\[https?://\S+\s*([^\]]*)\]", r"\1", text)
    text = re.sub(r"'{2,}|={2,}|__[A-Z]+__|^\s*[*#:;|!]+", " ", text, flags=re.M)
    return " ".join(text.split())


def parse_wp_posts(data, m, n):
    if isinstance(data, dict) and data.get("code"):
        raise _Drift(f"wordpress api: {_str(data.get('code'))}: {plain(_str(data.get('message')))}"[:300])
    if not isinstance(data, list):
        raise _Drift("not a list of posts (not a wordpress rest answer)")
    hits = []
    for p in map(_obj, data):
        url = _str(p.get("link")) or _str(p.get("url"))
        if url.startswith(("http://", "https://")):
            subtype = _str(p.get("subtype"))
            kind = f"{subtype}: " if subtype and subtype != "post" else ""
            hits.append(SiteHit(title=_rendered(p.get("title")) or url, url=url,
                                snippet=_cut(kind + _rendered(p.get("excerpt"))), date=_str(p.get("date"))[:10]))
    return hits, None, [], []


def _minor_units(amount, digits):
    """an amount the store api gives in minor units ("1999", 2) as "19.99",
    "" when either is no number. the digits are bounded: 10 ** a number a
    server sent is a computation without end (10 ** 10 ** 30)."""
    value, digits = _int(amount), _int(digits, 0)
    if value is None or digits is None or not 0 <= digits <= 6:
        return ""
    return f"{value / 10 ** digits:.{digits}f}"


def parse_woo(data, m, n):
    if isinstance(data, dict) and data.get("code"):
        raise _Drift(f"woocommerce store api: {_str(data.get('code'))}: {_str(data.get('message'))}"[:300])
    if not isinstance(data, list):
        raise _Drift("not a list of products (not a woocommerce store answer)")
    hits = []
    for p in map(_obj, data):
        link = _str(p.get("permalink"))
        if not link:
            continue
        prices = _obj(p.get("prices"))
        price = _minor_units(prices.get("price"), prices.get("currency_minor_unit"))
        price = f"{price} {_str(prices.get('currency_code'))}".strip() if price else ""
        stock = "in stock" if p.get("is_in_stock") is True else "out of stock" if p.get("is_in_stock") is False else ""
        rating = _str(p.get("average_rating"))
        about = ", ".join(a for a in (price, stock, f"rated {rating}" if rating not in ("", "0", "0.00") else "") if a)
        text = _strip_tags(_str(p.get("short_description")) or _str(p.get("description")))
        hits.append(SiteHit(title=_strip_tags(_str(p.get("name"))), url=link,
                            snippet=_cut(f"{about}: {text}" if about else text)))
    return hits, None, [], []


def _clean_shop_url(url):
    """a shopify result without its tracking parameters (_pos, _sid, _ss)."""
    return _drop_params(url, lambda k, v: k.startswith("_"))


def parse_shopify(data, m, n):
    results = _obj(data.get("resources")).get("results") if isinstance(data, dict) else None
    if not isinstance(results, dict):
        raise _Drift("no resources.results in the json (not a shopify predictive search)")
    origin = m.url.split("/search/suggest.json")[0]
    currency = m.extra.get("currency") or ""
    hits = []
    for kind in ("products", "collections", "articles", "pages"):
        for r in map(_obj, _arr(results.get(kind))):
            link = _str(r.get("url"))
            if not link:
                continue
            about = []
            if kind == "products":
                price = _str(r.get("price")) or _str(r.get("price_min"))
                if price:
                    about.append(f"{price} {currency}".strip())
                was = _str(r.get("compare_at_price_max"))
                if was and was not in ("0", "0.00", price):
                    about.append(f"was {was}")
                about += [_str(r.get("vendor")), _str(r.get("type")) or _str(r.get("product_type")),
                          "sold out" if r.get("available") is False else ""]
            else:
                about.append(kind[:-1])
            about_text = ", ".join(a for a in about if a)
            body = _strip_tags(_str(r.get("body")) or _str(r.get("summary_html")))
            hits.append(SiteHit(title=_strip_tags(r.get("title")), url=_clean_shop_url(urljoin(origin + "/", link)),
                                snippet=_cut(f"{about_text}: {body}" if about_text and body else about_text or body),
                                date=_str(r.get("published_at"))[:10]))
    notes = ["shopify's predictive search answers at most 10 per kind; open search_url for the full list"] if len(hits) >= 10 else []
    return hits, None, notes, []


def parse_rtd(data, m, n):
    if not isinstance(data, dict) or not isinstance(data.get("results"), list):
        raise _Drift("no results list (not a read the docs search answer)")
    hits = []
    for r in map(_obj, data["results"]):
        base = _str(r.get("domain")).rstrip("/") + _str(r.get("path"))
        if not base:
            continue
        title = plain(_str(r.get("title")))
        blocks = [b for b in _arr(r.get("blocks")) if isinstance(b, dict)]
        if not blocks:
            hits.append(SiteHit(title=title, url=base))
        for b in blocks[:2]:
            highlights = _arr(_obj(b.get("highlights")).get("content"))
            snippet = plain(_str(highlights[0])) if highlights else plain(_str(b.get("content")))
            anchor = f"#{_str(b.get('id'))}" if _str(b.get("id")) else ""
            section = plain(_str(b.get("title")))
            hits.append(SiteHit(title=f"{title} › {section}" if section and section != title else title, url=base + anchor,
                                snippet=_cut(snippet)))
    return hits, _int(data.get("count")), [], []


def parse_lemmy(data, m, n):
    if not isinstance(data, dict) or "posts" not in data:
        raise _Drift("no posts in the json (not a lemmy search answer)")
    origin = m.url.split("/api/")[0]
    hits = []
    for v in map(_obj, _arr(data.get("posts"))):
        post, community, counts = _obj(v.get("post")), _obj(v.get("community")), _obj(v.get("counts"))
        pid = _id(post.get("id"))
        if not pid:
            continue
        about = ", ".join(a for a in (f"in {_str(community.get('name'))}" if _str(community.get("name")) else "",
                                      f"{_int(counts.get('score'))} points" if _int(counts.get("score")) is not None else "",
                                      f"{_int(counts.get('comments'))} comments" if _int(counts.get("comments")) is not None else "")
                          if a)
        body = " ".join(_str(post.get("body")).split())
        hits.append(SiteHit(title=_str(post.get("name")), url=f"{origin}/post/{quote(pid, safe='')}",
                            snippet=_cut(f"{about}: {body}" if body else about), date=_str(post.get("published"))[:10]))
    return hits, None, [], []


def parse_mastodon(data, m, n):
    if not isinstance(data, dict) or not any(k in data for k in ("statuses", "accounts", "hashtags")):
        raise _Drift("no statuses, accounts or hashtags (not a mastodon search answer)")
    hits = []
    statuses = [s for s in map(_obj, _arr(data.get("statuses"))) if _str(s.get("url"))]
    for s in statuses:
        who = _str(_obj(s.get("account")).get("acct"))
        text = _visible(s.get("content"))
        hits.append(SiteHit(title=_cut(text, 120) or _str(s["url"]), url=_str(s["url"]),
                            snippet=_cut(f"by @{who}: " + text), date=_str(s.get("created_at"))[:10]))
    for t in map(_obj, _arr(data.get("hashtags"))):
        if _str(t.get("url")):
            hits.append(SiteHit(title=f"#{_str(t.get('name'))}", url=_str(t["url"]), snippet="hashtag"))
    for a in map(_obj, _arr(data.get("accounts"))):
        if _str(a.get("url")):
            hits.append(SiteHit(title=f"{_str(a.get('display_name'))} (@{_str(a.get('acct'))})".strip(), url=_str(a["url"]),
                                snippet=_cut("account: " + _visible(a.get("note")))))
    notes = [] if statuses else ["mastodon searches posts only for signed-in users; these are accounts and hashtags"]
    return hits, None, notes, []


def parse_gitea(data, m, n):
    rows = data.get("data") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        raise _Drift("no data list (not a gitea/forgejo answer)")
    hits = []
    for r in map(_obj, rows):
        if _str(r.get("html_url")):
            about = ", ".join(a for a in (f"{_int(r.get('stars_count'), 0)} stars", _str(r.get("language"))) if a)
            hits.append(SiteHit(title=_str(r.get("full_name")), url=_str(r["html_url"]),
                                snippet=_cut(f"{about}: {_str(r.get('description'))}"), date=_str(r.get("updated_at"))[:10]))
    return hits, None, [], []


def gitflic_hits(text, base):
    """(hits, total) of gitflic's project search (/api/search/project). it
    answers a browser's accept with xml, as application/xhtml+xml, and
    format=json did not change that (2026-11-28); a project's page is
    /project/<owner>/<alias> on the server asked (`base`)."""
    body = (text or "").lstrip("﻿")
    if has_dtd(body):
        raise _Drift("a document type in the answer, which gitflic's api does not send")
    try:
        root = ET.fromstring(body)
    except ET.ParseError as e:
        raise _Drift(f"not xml ({e})") from None
    items = root.find("projects/content")
    if _local(root.tag) != "searchprojectsmodel" or items is None:
        raise _Drift("no projects/content (not gitflic's project search)")
    hits = []
    for p in items.findall("content"):
        owner, alias, title, age = ((p.findtext(k) or "").strip() for k in ("ownerAlias", "alias", "title", "updatedTimeAge"))
        if not owner or not alias:
            continue
        flags = [flag for flag in ("archived", "mirror") if (p.findtext(flag) or "").strip() == "true"]
        about = ", ".join(x for x in (f"{_int(p.findtext('starsCount'), 0)} stars", (p.findtext("language") or "").strip(),
                                      *flags, f"updated {age}" if age else "") if x)
        # the display title, when it is more than the alias, as the gitflic engine shows it
        words = " · ".join(x for x in (title if title.lower() != alias.lower() else "",
                                       (p.findtext("description") or "").strip()) if x)
        hits.append(SiteHit(title=f"{owner}/{alias}", url=urljoin(base, f"/project/{quote(owner)}/{quote(alias)}"),
                            snippet=_cut(f"{about}: {words}" if words else about)))
    return hits, _int(root.findtext("projects/page/totalElements"))


def parse_gitlab(data, m, n):
    if not isinstance(data, list):
        raise _Drift("not a list of projects (not a gitlab answer)")
    hits = []
    for r in map(_obj, data):
        if _str(r.get("web_url")):
            hits.append(SiteHit(title=_str(r.get("name_with_namespace")) or _str(r.get("path_with_namespace")),
                                url=_str(r["web_url"]),
                                snippet=_cut(f"{_int(r.get('star_count'), 0)} stars: {_str(r.get('description'))}"),
                                date=_str(r.get("last_activity_at"))[:10]))
    return hits, None, [], []


def parse_flarum(data, m, n):
    if not isinstance(data, dict) or not isinstance(data.get("data"), list):
        raise _Drift("no data list (not a flarum answer)")
    base = m.url.split("/api/")[0]
    posts = {(_str(i.get("type")), _id(i.get("id"))): i for i in map(_obj, _arr(data.get("included")))}
    hits = []
    for d in map(_obj, data["data"]):
        did = _id(d.get("id"))
        if not did:
            continue
        a = _obj(d.get("attributes"))
        rel = _obj(_obj(_obj(d.get("relationships")).get("mostRelevantPost")).get("data"))
        post = _obj(posts.get(("posts", _id(rel.get("id")))))
        body = _visible(_obj(post.get("attributes")).get("contentHtml"))
        # flarum 1.8 and 2 put the id in front of the slug themselves:
        # /d/22316-22316-how-to-fix... came of adding it again (2026-11-24)
        slug = _str(a.get("slug"))
        path = slug if slug == did or slug.startswith(did + "-") else f"{did}-{slug}".rstrip("-")
        comments = _int(a.get("commentCount"))
        hits.append(SiteHit(title=_str(a.get("title")), url=f"{base}/d/{quote(path, safe='-_.~%')}",
                            snippet=_cut(f"{comments if comments is not None else '?'} comments: {body}"),
                            date=_str(a.get("createdAt"))[:10]))
    return hits, None, [], []


def parse_nodebb(data, m, n):
    if not isinstance(data, dict) or "posts" not in data:
        raise _Drift("no posts in the json (not a nodebb answer)")
    base = (m.extra.get("base") or m.url.split("/api/")[0]).rstrip("/")
    hits = []
    for p in map(_obj, _arr(data.get("posts"))):
        pid = _id(p.get("pid"))
        if not pid:
            continue
        topic = _obj(p.get("topic"))
        hits.append(SiteHit(title=plain(_str(topic.get("title"))), url=f"{base}/post/{quote(pid, safe='')}",
                            snippet=_cut(_visible(p.get("content"))), date=_str(p.get("timestampISO"))[:10]))
    return hits, _int(data.get("matchCount")), [], []


_TITLE_KEYS = ("title", "name", "heading", "headline", "label", "subject")
_URL_KEYS = ("url", "link", "href", "permalink", "uri", "relpermalink", "path", "location", "html_url", "web_url")
_TEXT_KEYS = ("snippet", "excerpt", "summary", "description", "content", "body", "text", "blurb", "contents")


def _records(data, depth=0):
    """the list of objects in a json answer that look like results (a title
    and a url each), however deep (results, hits, items, data, posts ...)."""
    if isinstance(data, list):
        rows = [r for r in data if isinstance(r, dict)]
        if rows and any(any(k in r for k in _URL_KEYS) for r in rows[:5]):
            return rows
        return []
    if isinstance(data, dict) and depth < 3:
        for value in data.values():
            found = _records(value, depth + 1)
            if found:
                return found
    return []


def _pick(record, keys):
    for k in keys:
        v = record.get(k)
        if isinstance(v, dict):
            v = v.get("rendered") or v.get("value") or v.get("raw")
        if _str(v).strip():
            return _str(v)
    return ""


def parse_json(data, m, n):
    rows = _records(data)
    if not rows:
        raise _Drift("no list of results with urls in the json")
    base = m.url
    hits = []
    for r in rows:
        link = _pick(r, _URL_KEYS)
        url = urljoin(base, link) if link else ""
        if url.startswith(("http://", "https://")):
            hits.append(SiteHit(title=_strip_tags(_pick(r, _TITLE_KEYS)) or url, url=url,
                                snippet=_cut(_strip_tags(_pick(r, _TEXT_KEYS)))))
    return hits, None, [], []


def _parsed(m, data, query, n, base=""):
    """(hits, total, notes, suggestions) of a json answer by the method's
    reader. an api that orders by votes, not by fit (lemmy's TopAll put its
    release notes first for "rust async runtime" on lemmy.world,
    2026-11-24), has the hits whose titles hold more of the query moved up,
    its own order kept among equals. a hit's url relative to the api
    (`base`, else the method's url) is made absolute."""
    hits, total, notes, suggestions = PARSERS[m.kind](data, m, n)
    hits, dropped = usable(hits, base or m.url)
    if dropped:
        notes = [*notes, dropped]
    tokens = query_tokens(query)
    if m.kind in _BY_VOTES and tokens and len(hits) > 1:
        hits = sorted(hits, key=lambda h: -sum(t in h.title.lower() for t in tokens))
        notes = [*notes, "ordered by how many query words a title holds, then as the site ranked them (by votes)"]
    return hits, total, notes, suggestions


def usable(hits, base):
    """(the hits with an absolute http(s) url, a note on those left out):
    a relative url is resolved against `base` (an algolia index that keeps
    paths only), anything else (javascript:, mailto:, an empty url) cannot
    be opened or read and is counted out, not dropped silently."""
    out, bad = [], []
    for h in hits:
        url = h.url.strip()
        try:
            if url and base and not url.lower().startswith(("http://", "https://")) \
                    and not re.match(r"[a-z][a-z0-9+.-]*:", url, re.I):
                url = urljoin(base, url)
            ok = url.lower().startswith(("http://", "https://")) and bool(urlsplit(url).hostname)
        except ValueError:
            ok = False
        if ok:
            out.append(h if url == h.url else h.model_copy(update={"url": url}))
        else:
            bad.append(h.url[:60] or "(none)")
    note = (f"{len(bad)} results without a web address to open left out ({', '.join(bad[:3])})" if bad else "")
    return out, note


_BY_VOTES = {"lemmy"}

PARSERS = {"discourse": parse_discourse, "mediawiki": parse_mediawiki, "wp_posts": parse_wp_posts, "wp_search": parse_wp_posts,
           "woo_store": parse_woo, "shopify": parse_shopify, "rtd": parse_rtd, "lemmy": parse_lemmy,
           "mastodon": parse_mastodon, "gitea": parse_gitea, "gitlab": parse_gitlab, "flarum": parse_flarum,
           "nodebb": parse_nodebb, "json": parse_json}
