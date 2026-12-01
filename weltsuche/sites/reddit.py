"""reddit: its own pages past its javascript check, redlib's search page, and the arctic shift and pullpush archives."""

import asyncio
import html as htmllib
import re
import time
from typing import NamedTuple
from urllib.parse import parse_qs, parse_qsl, urlencode, urljoin, urlsplit

from curl_cffi.requests.exceptions import RequestException
from selectolax.parser import HTMLParser

from .. import frontends, net
from ..text import decode_html, head_meta, visible_text
from .common import LIST_MAX, ApiError, _cookie, _html, _iso, _json, _line, _request, api_page


REDDIT_COMMENT_DEPTH = 8


# reddit's post page carries its first 25 or so comments, the next page (a
# browser loads it on scrolling) about ten more, and the one after it (a
# "View more comments" click) about a hundred: 25, 10 and 96 on a large
# thread (2026-11-28)
REDDIT_MORE_PAGES = 2


# the page's names of the comment sorts reddit's menu calls best and Q&A
# (seen 2026-11-28); any other is shown as its name in lowercase
_SORTS = {"CONFIDENCE": "best", "QA": "Q&A"}


REDDIT = "https://www.reddit.com"

_REDDIT_POST = re.compile(r"/comments/([a-z0-9]+)", re.I)


def _reddit_post(parts):
    m = _REDDIT_POST.search(parts.path)
    return m.group(1).lower() if m else None


def _reddit_text(post, comments, archived=True):
    """post then comments, one line per comment, indented by depth."""
    lines = [
        f"r/{post.get('subreddit', '')} · u/{post.get('author', '')} · score {post.get('score', '?')} · "
        f"{post.get('num_comments', '?')} comments · {post.get('date') or _iso(post.get('created_utc'))}",
        htmllib.unescape(post.get("title", "")),
        htmllib.unescape(post.get("selftext") or post.get("url") or ""),
        "",
        "comments:" if comments else ("no comments archived" if archived else "no comments on the page"),
    ]
    for depth, c in comments:
        body = " ".join(htmllib.unescape(c.get("body", "")).split())
        lines.append(f"{'  ' * depth}- u/{c.get('author', '')} ({c.get('score', '?')}): {body}")
    return "\n".join(lines)


def reddit_check(html):
    """whether a reddit answer is its javascript check: a page whose only
    content is a form its own script fills in and submits."""
    head = html[:20000]
    return 'name="js_challenge"' in head and "jsc_token" in head


# the script doubles a token: `await(async e=>e+e)("88104599fc177c32")`
_REDDIT_SOLVE = re.compile(r"\(\s*async\s*\(?\s*(\w+)\s*\)?\s*=>\s*\1\s*\+\s*\1\s*\)\s*\(\s*\"([^\"]+)\"\s*\)")


def reddit_answer(html):
    """(form action, fields) that answer reddit's javascript check: its
    script puts the token doubled into the form's `solution` and submits the
    form with the page's own query appended (seen 2026-11-24). ValueError
    when the check has another shape: it is then not answered blind."""
    m = _REDDIT_SOLVE.search(html)
    form = HTMLParser(html).css_first("form")
    if m is None or form is None:
        raise ValueError("reddit's javascript check has a new shape (no doubled token or no form); not answered")
    fields = []
    for node in form.css("input[name]"):
        name = node.attributes.get("name") or ""
        fields.append((name, m.group(2) * 2 if name == "solution" else node.attributes.get("value") or ""))
    if "solution" not in dict(fields):
        raise ValueError("reddit's javascript check has no solution field; not answered")
    return form.attributes.get("action") or "", fields


def reddit_thread(html):
    """(post, comments, deeper) from a reddit post page or a "more comments"
    fragment: the post as a dict shaped like the archives' (None in a
    fragment), each comment as (depth, dict), and how many comments have
    replies the page leaves for a click."""
    tree = HTMLParser(html)
    post = None
    node = tree.css_first("shreddit-post")
    if node is not None:
        a = node.attributes
        # the post's own text node; the slot around it also holds a "read
        # more" button
        body_node = (node.css_first(f'[id="{a.get("id")}-post-rtjson-content"]') if a.get("id") else None) \
            or node.css_first('[slot="text-body"]')
        body = visible_text(body_node.html) if body_node is not None else ""
        href = a.get("content-href") or ""
        if href and "/comments/" not in href:
            body = f"{body}\nlink: {href}" if body else f"link: {href}"
        stats = tree.css_first("shreddit-comment-tree-stats")
        post = {"subreddit": (a.get("subreddit-prefixed-name") or "").removeprefix("r/"),
                "author": a.get("author") or "[deleted]", "score": a.get("score") or "?",
                "num_comments": a.get("comment-count") or "?", "date": (a.get("created-timestamp") or "")[:10],
                "title": a.get("post-title") or "", "selftext": body,
                # the page's comment order (CONFIDENCE, QA, ...); a thread can
                # set its own, an AMA Q&A
                "sort": (stats.attributes.get("sort") or "") if stats is not None else ""}
    comments = []
    for c in tree.css("shreddit-comment"):
        a = c.attributes
        thing = a.get("thingid") or ""
        body_node = c.css_first(f'[id="{thing}-comment-rtjson-content"]') if thing else None
        if body_node is not None:
            body = visible_text(body_node.html)
        else:
            body = "[deleted]" if (a.get("author") or "[deleted]") == "[deleted]" else "[no text: removed, or an image]"
        try:
            depth = int(a.get("depth") or 0)
        except ValueError:
            depth = 0
        if depth <= REDDIT_COMMENT_DEPTH:
            comments.append((depth, {"author": a.get("author") or "[deleted]", "score": a.get("score") or "?", "body": body}))
    # a fragment's "View more comments" button is an action partial too, but
    # it loads the next top-level comments, no comment's replies (2026-11-28)
    deeper = sum(1 for p in tree.css('faceplate-partial[loading="action"]')
                 if "/more-comments/" in (p.attributes.get("src") or "") and not _top_level(p))
    return post, comments, deeper


def _top_level(node):
    """whether a faceplate-partial loads the thread's next top-level comments:
    the post page's loader, or the button a fragment ends with."""
    query = (node.attributes.get("src") or "").partition("?")[2]
    return node.attributes.get("id") == "top-level-more-comments-partial" or "top-level=1" in query.split("&")


def reddit_more(html):
    """(method, path, form fields) of the loader of the next top-level
    comments in a post page or a fragment, None when the page has no more:
    the post page's loads on scrolling, a fragment's is its "View more
    comments" button (loading="action"), which went unseen, so the walk
    stopped after one page (2026-11-28). its hidden inputs are the form."""
    node = next((p for p in HTMLParser(html).css("faceplate-partial") if _top_level(p)), None)
    if node is None:
        return None
    fields = {i.attributes.get("name") or "": i.attributes.get("value") or "" for i in node.css("input[name]")}
    return (node.attributes.get("method") or "GET").upper(), node.attributes.get("src") or "", fields


def reddit_listing(html):
    """the posts a reddit listing page shows (a subreddit, a search, a user):
    dicts with title and url, and score, comments, author and date where the
    page has them."""
    tree = HTMLParser(html)
    out, seen = [], set()

    def add(item):
        if item["url"] and item["url"] not in seen:
            seen.add(item["url"])
            out.append(item)

    for p in tree.css("shreddit-post"):
        a = p.attributes
        add({"title": a.get("post-title") or "", "url": urljoin(REDDIT, a.get("permalink") or ""),
             "subreddit": a.get("subreddit-prefixed-name") or "", "author": a.get("author") or "",
             "score": a.get("score"), "comments": a.get("comment-count"), "date": (a.get("created-timestamp") or "")[:10]})
    for link in tree.css('a[data-testid="post-title"]'):
        href = link.attributes.get("href") or ""
        if "/comments/" in href:
            add({"title": link.text(strip=True) or link.attributes.get("aria-label") or "", "url": urljoin(REDDIT, href)})
    for c in tree.css("shreddit-profile-comment"):
        href = c.attributes.get("href") or ""
        if not href:
            continue
        # the thread's title rides in the link's label: "Thread for spez's
        # comment on <title>"
        label = next((a.attributes.get("aria-label") or "" for a in c.css("a[aria-label]")
                      if (a.attributes.get("aria-label") or "").startswith("Thread for")), "")
        thread = label.split(" comment on ", 1)[1] if " comment on " in label else ""
        body = c.css_first("div.md")
        when = c.css_first("faceplate-timeago")
        text = _line(visible_text(body.html))[:500] if body is not None else ""
        add({"title": f"comment on {thread!r}: {text}" if thread else f"comment: {text or '(its text loads by script)'}",
             "url": urljoin(REDDIT, href), "date": ((when.attributes.get("ts") or "") if when is not None else "")[:10]})
    return out


def reddit_more_posts(html):
    """the path of the loader of a listing's next posts (a subreddit's, a
    profile's or a search's), None when the page has none."""
    for p in HTMLParser(html).css("faceplate-partial"):
        src = p.attributes.get("src") or ""
        if (p.attributes.get("method") or "GET").upper() == "GET" and (
                "-more-posts/" in src or src.startswith("/svc/shreddit/search/")):
            return src
    return None


def _reddit_listing_title(parts, html):
    segs = [s for s in parts.path.split("/") if s]
    query = parse_qs(parts.query)
    if segs[:1] == ["search"] or "search" in segs[2:3]:
        where = f" in r/{segs[1]}" if segs[:1] == ["r"] and len(segs) > 1 else ""
        return f"reddit search{where}: {query.get('q', [''])[0]}"
    if segs[:1] in (["user"], ["u"]) and len(segs) > 1:
        return f"u/{segs[1]}" + (f" · {segs[2]}" if len(segs) > 2 else "")
    if segs[:1] == ["r"] and len(segs) > 1:
        sort = segs[2] if len(segs) > 2 else "hot"
        return f"r/{segs[1]} · {sort}" + (f" ({query['t'][0]})" if query.get("t") else "")
    return head_meta(html).get("title") or "reddit"


def _reddit_wall(html):
    """the phrase of a reddit page that refuses this client, or None: its
    recaptcha page ("prove your humanity") or the network block."""
    low = html[:30000].lower()
    return next((w for w in ("prove your humanity", "blocked by network security") if w in low), None)


async def _reddit_load(rt, target, lang):
    """(final url, html, whether reddit's javascript check was answered) of
    a page on www.reddit.com. a session's very first request got the
    recaptcha page, and the next one, carrying the cookie that page set
    (edgebucket), the javascript check, which is answered (2026-11-24): so
    after that page the read is tried once more. ApiError for a refusal or a
    missing page."""
    answered = False
    for attempt in (1, 2):
        status, final, html = await _html(rt, target, lang, spaced=attempt == 1)
        if reddit_check(html):
            try:
                action, fields = reddit_answer(html)
            except ValueError as e:
                raise ApiError(str(e), 403) from e
            dest = urljoin(REDDIT, action or urlsplit(target).path)
            if urlsplit(dest).hostname != "www.reddit.com":
                raise ApiError(f"reddit's javascript check sends the answer off reddit ({dest}); not followed", 403)
            # the form's fields, then the page's own query, as its script appends it
            params = fields + parse_qsl(urlsplit(target).query, keep_blank_values=True)
            status, final, html = await _html(rt, dest, lang, params=params, referer=target, spaced=False)
            answered, final = True, target
            if reddit_check(html):
                raise ApiError("reddit's javascript check came back right after it was answered", 403)
        if not _reddit_wall(html) or answered:
            break
    wall = _reddit_wall(html)
    if wall:
        raise ApiError(f"http {status}: reddit refused this client ({wall!r}" + (" after its javascript check was answered)"
                                                                                  if answered else ", twice)"), 403)
    if status != 200:
        raise ApiError(f"http {status}" + (": no such post, subreddit or user" if status == 404 else ""), status)
    return final, html, answered


async def _reddit_listing_page(rt, url, final, html, how, lang):
    """a listing as its posts: the page's own, then up to REDDIT_MORE_PAGES
    pages of the loader a browser calls on scrolling, LIST_MAX in all."""
    items = await asyncio.to_thread(reddit_listing, html)
    title = _reddit_listing_title(urlsplit(url), html)
    if not items:
        text = await asyncio.to_thread(visible_text, html)
        if len(text) < 200:
            raise ApiError("reddit's page lists no posts and carries little text", 404)
        return api_page(url, final, text, [how, "no list of posts on the page; this is its visible text"],
                        title=title, sitename="reddit")
    notes, partial, pages = [how], False, 0
    loader = await asyncio.to_thread(reddit_more_posts, html)
    while loader and pages < REDDIT_MORE_PAGES and len(items) < LIST_MAX:
        try:
            resp = await rt.http.request("fetch", "GET", urljoin(REDDIT, loader), lang=lang, document=False, check=False,
                                         spaced=False, referer=final, bucket="fetch:www.reddit.com",
                                         extra_headers={"Accept": "text/vnd.reddit.partial+html, text/html;q=0.9"})
        except RequestException as e:
            notes.append(f"the next posts could not be loaded ({net.describe(e)})")
            partial = True
            break
        if resp.status_code != 200:
            notes.append(f"the next posts could not be loaded (http {resp.status_code})")
            partial = True
            break
        wall = _reddit_wall(resp.text)
        if wall:
            notes.append(f"the next posts could not be loaded (http 200, {wall!r})")
            partial = True
            break
        known = {it["url"] for it in items}
        items += [it for it in await asyncio.to_thread(reddit_listing, resp.text) if it["url"] not in known]
        loader = await asyncio.to_thread(reddit_more_posts, resp.text)
        pages += 1
    more = "; reddit lists more on scrolling" if loader or len(items) > LIST_MAX else ""
    notes.append(f"{min(len(items), LIST_MAX)} posts{more}; fetch a post's url for its text and comments")
    return api_page(url, final, "\n".join([title, "", *_post_lines(items)]), notes, partial=partial, title=title,
                    sitename="reddit")


def post_facts(it):
    """a listed post's subreddit, author, score, comment count and date, as
    far as the list shows them, joined by " · "."""
    facts = [f"{it['subreddit']}" if it.get("subreddit") else "", f"u/{it['author']}" if it.get("author") else "",
             f"score {it['score']}" if it.get("score") else "", f"{it['comments']} comments" if it.get("comments") else "",
             it.get("date") or ""]
    return " · ".join(f for f in facts if f)


def _post_lines(items):
    """the lines of a list of posts, LIST_MAX at most: each post's title and
    facts, its address, and the start of its text where the list shows it."""
    lines = []
    for i, it in enumerate(items[:LIST_MAX], 1):
        facts = post_facts(it)
        lines.append(f"{i}. {htmllib.unescape(it['title'])}" + (f" ({facts})" if facts else ""))
        lines.append(f"   {it['url']}")
        if it.get("text"):
            lines.append(f"   {it['text']}")
    return lines


# the post searches redlib's search page runs: posts ("link"; new reddit's
# urls say "posts"). a search of communities, people or comments is left to
# the redlib frontend, which reads its page as it is
_REDLIB_TYPES = ("", "link", "posts")
_REDLIB_KEYS = ("q", "sort", "t", "restrict_sr")

# instances a search tries, more than frontends.MAX_TRIES: no reddit route
# comes after it, and the failures are quick. of nine instances 3 answered,
# the first of them 7th in the order tried (2026-11-28); each one that
# failed rests, so the next search starts at one that works
REDLIB_TRIES = 8

# the cookie that has redlib show nsfw posts, sent only when SAFE_SEARCH is
# "off": without it redlib answers an nsfw post, subreddit or user with its
# 403 landing page and hides nsfw posts from listings (2026-10-31 copy)
REDLIB_UNFILTERED = (("show_nsfw", "on"),)

# a redlib error page that blames reddit's answer to the instance, not the
# address: "DynamicSearch returned 429 Too Many Requests" and "Reddit
# blocked this request (403 Forbidden)", both served as http 404 (2026-11-28)
_REDLIB_REFUSED = re.compile(r"\b(?:429|403)\b|blocked|too many requests|rate limit", re.I)

# "Nov 07 2026, 10:04:24 UTC", the title of a post's age on redlib's pages
_REDLIB_DATE = re.compile(r"\b([A-Z][a-z]{2}) (\d{1,2}) (\d{4})\b")
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
_NEXT = re.compile(r"[?&\s]after=([^&\s\"']+)")


def _reddit_search(parts):
    """the path with query that asks a redlib instance's search page for a
    reddit search of posts (/search?q=, /r/<sub>/search?q=), None for any
    other address."""
    segs = [s for s in parts.path.split("/") if s]
    if segs != ["search"] and not (len(segs) == 3 and segs[0] == "r" and segs[2] == "search"):
        return None
    pairs = parse_qsl(parts.query, keep_blank_values=True)
    query = dict(pairs)
    if not query.get("q", "").strip() or query.get("type", "") not in _REDLIB_TYPES:
        return None
    kept = [(k, v) for k, v in pairs if k in _REDLIB_KEYS]
    return "/" + "/".join(segs) + "?" + urlencode([*kept, ("type", "link")])


def _redlib_date(title):
    m = _REDLIB_DATE.search(title or "")
    if m is None or m.group(1) not in _MONTHS:
        return ""
    return f"{m.group(3)}-{_MONTHS.index(m.group(1)) + 1:02d}-{int(m.group(2)):02d}"


def redlib_search(html):
    """(posts, the cursor of the next page, the page's notices) of a redlib
    search page, None for a page that is none (a wall served with http 200,
    an image captcha). a post is a dict as reddit_listing gives one, with the
    start of its text."""
    tree = HTMLParser(html)
    if tree.css_first("#search_sort") is None:
        return None
    posts = []
    for p in tree.css("div.post"):
        link = next((a for a in p.css("h2.post_title a") if "/comments/" in (a.attributes.get("href") or "")), None)
        if link is None:
            continue
        sub, author, age = p.css_first("a.post_subreddit"), p.css_first("a.post_author"), p.css_first("span.created")
        score, comments, body = p.css_first("div.post_score"), p.css_first("a.post_comments"), p.css_first("div.post_body")
        count = re.match(r"\d[\d,]*", (comments.attributes.get("title") or "") if comments is not None else "")
        posts.append({"title": link.text(strip=True), "url": urljoin(REDDIT, link.attributes.get("href") or ""),
                      "subreddit": sub.text(strip=True) if sub is not None else "",
                      "author": author.text(strip=True).removeprefix("u/") if author is not None else "",
                      "score": (score.attributes.get("title") or "").strip() if score is not None else "",
                      "comments": count.group(0) if count else "",
                      "date": _redlib_date(age.attributes.get("title")) if age is not None else "",
                      "text": _line(visible_text(body.html))[:300] if body is not None else ""})
    nxt = next((a for a in tree.css("footer a[accesskey]") if a.attributes.get("accesskey") == "N"), None)
    after = _NEXT.search(nxt.attributes.get("href") or "") if nxt is not None else None
    notices = [t for t in (_line(n.text()) for n in tree.css(".listing_warn")) if t]
    return posts, after.group(1) if after else "", notices


def _redlib_failure(status, url, html, headers):
    """(why an instance's answer is no search page, whether it is the
    instance's fault): its error page's own words, a wall's name, else the
    status and the page's title. a 404 that names no refusal speaks about
    the address (no such subreddit), as frontends.park_reason has it."""
    error = HTMLParser(html).css_first("#error h1")
    said = _line(error.text()) if error is not None else ""
    marker = net.challenge_marker(status, url, html, headers=headers)
    if said:
        why = f"http {status}: {said[:200]}"
    elif marker:
        why = net.wall_error(status, marker, headers)
    else:
        # an image captcha at http 200 ("Prove You're Human", 2026-11-28) has
        # no marker of a wall, only its title
        title = _line(head_meta(html).get("title"))[:80]
        why = f"http {status}" + (", no redlib search page" if status == 200 else "") + (f" ({title!r})" if title else "")
    return why, status not in (400, 404, 410) or bool(_REDLIB_REFUSED.search(said))


async def _redlib_answer(rt, url, lang, cookies, spaced=True):
    """(what redlib_search reads off the page, or None; why not; whether the
    instance is to blame) for one redlib search page."""
    try:
        resp = await _request(rt, "GET", url, lang=lang, document=True, cookies=cookies, spaced=spaced)
    except net.Resting as e:
        return None, str(e), False
    except (net.Blocked, ApiError) as e:
        return None, f"blocked: {e}" if isinstance(e, net.Blocked) else str(e), True
    except RequestException as e:
        return None, f"network error: {net.describe(e)}", True
    html = decode_html(resp.content or b"", resp.headers.get("content-type") or "")
    found = await asyncio.to_thread(redlib_search, html) if resp.status_code == 200 else None
    if found is not None:
        return found, "", False
    return None, *_redlib_failure(resp.status_code, str(resp.url), html, resp.headers)


def _left(until):
    """the seconds left before `until` (time.monotonic), None for no bound."""
    return None if until is None else until - time.monotonic()


class RedlibPosts(NamedTuple):
    """a reddit search of posts as redlib_posts read it."""
    posts: list       # dicts as redlib_search gives them
    more: bool        # the instance lists more than these
    via: str          # the search page read
    notes: list       # which instance answered, its notices, what failed first
    partial: bool     # a next page failed to load


async def redlib_posts(rt, path, lang, want=LIST_MAX, until=None):
    """a reddit search of posts (`path`, as _reddit_search builds it) read
    off the search page of public redlib instances, as RedlibPosts.
    instances are tried in turn, REDLIB_TRIES at most; one that failed rests
    as frontends.park says, and the next read passes it by. the answering
    instance's next pages are read while fewer than `want` posts came,
    REDDIT_MORE_PAGES at most. nothing is sent past `until`
    (time.monotonic), and a request still waiting then is given up. ApiError
    naming each instance and why when none answered."""
    try:
        ready, listed = await frontends.instances(rt, "redlib")
    except (RequestException, net.UnsafeUrl) as e:
        said = net.describe(e) if isinstance(e, RequestException) else str(e)
        raise ApiError(f"the list of public redlib servers could not be loaded ({said})") from e
    cookies = dict(REDLIB_UNFILTERED) if rt.config.SAFE_SEARCH == "off" else None
    failed = []
    # (instance, answer) of the first instance whose page held no posts
    empty = None

    def none_answered():
        return ApiError("no redlib instance answered the search: " + ("; ".join(failed) if failed else listed or "none listed"))

    for instance in ready[:REDLIB_TRIES]:
        host, left = urlsplit(instance).hostname, _left(until)
        if left is not None and left <= 0:
            failed.append("the others were not asked: the search's time for redlib was up")
            raise none_answered()
        # one that a search beside this one (search_many) parked since the
        # list was read is passed by: it failed there a moment ago
        if not await frontends.ready(rt, [instance]):
            failed.append(f"{host}: resting after a failure meanwhile")
            continue
        try:
            async with asyncio.timeout(left):
                found, why, fault = await _redlib_answer(rt, instance + path, lang, cookies)
        except TimeoutError:
            # the caller's clock, which says nothing about the instance (curl's
            # own timeout is a RequestException). the walk ends with it:
            # asyncio fires a timer up to a clock tick early (15.6 ms on
            # windows), so the clock read after it still showed time left and
            # the next instance was asked (test 2026-11-29)
            failed.append(f"{host}: not answered within the {left:.0f}s the search had left for redlib, "
                          "and no other was asked")
            raise none_answered() from None
        if found is not None and found[0]:
            break
        if found is not None:
            # no posts: a search that found nothing, or an instance whose reddit
            # access dried up, which shows the same page. the next one is asked:
            # a dried instance first in the list emptied every search (review 2026-11-29)
            empty = empty or (instance, found)
            failed.append(f"{host}: no posts")
            continue
        failed.append(f"{host}: {why}")
        if fault:
            await frontends.park(rt, instance, why)
    else:
        if empty is None:
            raise none_answered()
        instance, found = empty
    items, after, notices = found
    notes = [f"read through {urlsplit(instance).hostname}, a public redlib frontend for reddit (its search page)", *notices]
    if failed:
        notes.append(f"{len(failed)} redlib instances failed first: {'; '.join(failed)}"[:600])
    partial, pages = False, 0
    while after and pages < REDDIT_MORE_PAGES and len(items) < want:
        left = _left(until)
        try:
            if left is not None and left <= 0:
                raise TimeoutError
            async with asyncio.timeout(left):
                next_page, why, _ = await _redlib_answer(rt, f"{instance}{path}&after={after}", lang, cookies,
                                                         spaced=False)
        except TimeoutError:
            notes.append("the next posts were not loaded: the search's time for redlib was up")
            partial = True
            break
        if next_page is None:
            notes.append(f"the next posts could not be loaded ({why})")
            partial = True
            break
        known = {it["url"] for it in items}
        items += [it for it in next_page[0] if it["url"] not in known]
        after, pages = next_page[1], pages + 1
    return RedlibPosts(items, bool(after) or len(items) > want, instance + path, notes, partial)


async def reddit_redlib(rt, url, lang):
    """a reddit search of posts read off the search page of public redlib
    instances (redlib_posts), as the list of posts with their reddit
    addresses (the redlib frontend route reads that page as bare text,
    without them), up to LIST_MAX as reddit's own listing is read."""
    found = await redlib_posts(rt, _reddit_search(urlsplit(url)), lang)
    title = _reddit_listing_title(urlsplit(url), "")
    if not found.posts:
        # not cached: an instance whose reddit answers dried up shows the
        # same page as a search that found nothing
        return api_page(url, found.via, f"{title}\n\nno posts found", [*found.notes, "the instance found no posts"],
                        partial=True, title=title, sitename="reddit")
    more = "; redlib lists more on its next page" if found.more else ""
    notes = [*found.notes, f"{min(len(found.posts), LIST_MAX)} posts{more}; fetch a post's url for its text and comments"]
    return api_page(url, found.via, "\n".join([title, "", *_post_lines(found.posts)]), notes, partial=found.partial,
                    title=title, sitename="reddit")


async def reddit_site(rt, url, lang):
    """a reddit page from reddit itself: a post with its comments (the
    page's own and REDDIT_MORE_PAGES more pages of them), or a listing
    (subreddit, search, user) as the posts it shows."""
    parts = urlsplit(url)
    target = REDDIT + (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
    final, html, answered = await _reddit_load(rt, target, lang)
    how = "read from reddit itself" + (" after answering its javascript check" if answered else "")
    if _reddit_post(parts) is None:
        return await _reddit_listing_page(rt, url, final, html, how, lang)
    post, comments, deeper = await asyncio.to_thread(reddit_thread, html)
    if post is None:
        raise ApiError("reddit's page carries no post: removed, or the page changed", 404)
    notes, partial, pages = [how], False, 0
    left = "reddit has more on further pages"
    loader = await asyncio.to_thread(reddit_more, html)
    while loader and pages < REDDIT_MORE_PAGES:
        method, path, fields = loader
        # both of reddit's loaders post a cursor to its comment service
        # (2026-11-28); one of another form is named, not sent blind
        if method != "POST" or not path.startswith("/svc/shreddit/more-comments/") or "cursor" not in fields:
            left = (f"reddit has more behind a loader this reader does not know ({method} {path[:100]}, "
                    f"fields: {', '.join(fields)[:60] or 'none'}), not followed")
            break
        try:
            resp = await rt.http.request(
                "fetch", "POST", urljoin(REDDIT, path), lang=lang, document=False, check=False, spaced=False,
                data={**fields, "csrf_token": _cookie(rt, "csrf_token", "reddit.com")}, referer=final,
                bucket="fetch:www.reddit.com",
                extra_headers={"Accept": "text/vnd.reddit.partial+html, text/html;q=0.9", "Origin": REDDIT})
        except RequestException as e:
            notes.append(f"the next comments could not be loaded ({net.describe(e)})")
            partial = True
            break
        if resp.status_code != 200:
            notes.append(f"the next comments could not be loaded (http {resp.status_code})")
            partial = True
            break
        _, more, more_deeper = await asyncio.to_thread(reddit_thread, resp.text)
        # reddit's wall comes with http 200: an answer without comments ended the walk as if the thread had no more
        if not more:
            wall = _reddit_wall(resp.text)
            notes.append("the next comments could not be loaded (http 200, "
                         f"{repr(wall) if wall else 'no comments in the answer'})")
            partial = True
            break
        comments += more
        deeper += more_deeper
        pages += 1
        loader = await asyncio.to_thread(reddit_more, resp.text)
    if loader:
        if pages == REDDIT_MORE_PAGES:
            left = (f"reddit has more on further pages; the read stops after {pages} of them "
                    "(?sort=top, new or old in the url reads another order)")
        # the page's own order: "best first" was said of a Q&A thread (2026-11-28)
        order = _SORTS.get(post["sort"], post["sort"].lower())
        notes.append(f"{len(comments)} of {post['num_comments']} comments" + (f", sorted by {order}" if order else "")
                     + f"; {left}")
    if deeper:
        notes.append(f"{deeper} comments have more replies than shown (reddit loads those on a click)")
    return api_page(url, final, _reddit_text(post, comments, archived=False), notes, partial=partial,
                    title=post["title"], author=post["author"], date=post["date"], sitename="reddit")


def _walk_arctic(children, depth, out):
    for child in children or []:
        if child.get("kind") != "t1" or depth > REDDIT_COMMENT_DEPTH:
            continue
        data = child.get("data", {})
        out.append((depth, data))
        replies = data.get("replies")
        if isinstance(replies, dict):
            _walk_arctic(replies.get("data", {}).get("children"), depth + 1, out)


async def reddit_arctic(rt, url, lang):
    post_id = _reddit_post(urlsplit(url))
    base = "https://arctic-shift.photon-reddit.com/api"
    posts = (await _json(rt, f"{base}/posts/ids", {"ids": post_id})).get("data") or []
    if not posts:
        raise ApiError(f"post {post_id} is not in its archive (yet)", 404)
    tree = await _json(rt, f"{base}/comments/tree", {"link_id": post_id, "limit": 1000})
    comments = []
    _walk_arctic(tree.get("data"), 0, comments)
    post = posts[0]
    missing = post.get("num_comments") and len(comments) < post["num_comments"]
    return api_page(url, f"{base}/posts/ids?ids={post_id}", _reddit_text(post, comments),
                    ["read through the arctic shift reddit archive",
                     f"{len(comments)} of {post['num_comments']} comments archived" if missing else ""],
                    title=htmllib.unescape(post.get("title", "")), author=post.get("author", ""),
                    date=_iso(post.get("created_utc")), sitename="reddit")


async def reddit_pullpush(rt, url, lang):
    post_id = _reddit_post(urlsplit(url))
    base = "https://api.pullpush.io/reddit/search"
    posts = (await _json(rt, f"{base}/submission/", {"ids": post_id})).get("data") or []
    if not posts:
        raise ApiError(f"post {post_id} is not in its archive", 404)
    flat = await _json(rt, f"{base}/comment/", {"link_id": post_id, "size": 100})
    children = {}
    for c in flat.get("data") or []:
        children.setdefault(c.get("parent_id", ""), []).append(c)
    comments = []

    def walk(parent, depth):
        for c in sorted(children.get(parent, []), key=lambda c: -(c.get("score") or 0)):
            if depth <= REDDIT_COMMENT_DEPTH:
                comments.append((depth, c))
                walk(f"t1_{c.get('id')}", depth + 1)

    walk(f"t3_{post_id}", 0)
    post = posts[0]
    return api_page(url, f"{base}/submission/?ids={post_id}", _reddit_text(post, comments),
                    ["read through the pullpush reddit archive (at most 100 comments)"],
                    title=htmllib.unescape(post.get("title", "")), author=post.get("author", ""),
                    date=_iso(post.get("created_utc")), sitename="reddit")
