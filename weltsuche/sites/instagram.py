"""instagram and threads: the data their pages carry, and their embed pages."""

import asyncio
import re
from urllib.parse import urlsplit

from .common import (
    LIST_MAX, REPLIES_MAX, ApiError, _find, _html, _iso, _line, _meta, _n, _warm, data_page, json_scripts,
)


INSTAGRAM = "https://www.instagram.com"

_INSTAGRAM_POST = re.compile(r"^/(?:[A-Za-z0-9_.]+/)?(p|reels?|tv)/([A-Za-z0-9_-]{5,})")
_INSTAGRAM_PROFILE = re.compile(r"^/([A-Za-z0-9_.]{1,30})/?$")
_INSTAGRAM_RESERVED = {"explore", "accounts", "about", "developer", "legal", "direct", "stories", "reels", "reel", "p",
                       "tv", "web", "api", "graphql", "challenge", "emails", "session", "privacy", "terms", "lite",
                       "directory", "topics", "locations", "tags", "ar", "press", "jobs", "blog"}


def _instagram_profile(parts):
    m = _INSTAGRAM_PROFILE.match(parts.path)
    return m.group(1) if m and m.group(1).lower() not in _INSTAGRAM_RESERVED else None


def _instagram_kind(kind):
    return "reel" if kind.startswith("reel") else kind


def _instagram_embed(parts):
    m = _INSTAGRAM_POST.match(parts.path)
    if m is None:
        raise ApiError("not an instagram post url")
    return f"{INSTAGRAM}/{_instagram_kind(m.group(1))}/{m.group(2)}/embed/captioned/"


def _caption(media):
    cap = media.get("caption")
    if isinstance(cap, dict):
        return cap.get("text") or ""
    return cap if isinstance(cap, str) else ""


def meta_post(html, code):
    """(title, text, author, date) of a post on an instagram or threads post
    page, from the relay data the page carries; None when it carries none."""
    media = None
    for blob in json_scripts(html):
        found = _find(blob, lambda d: d.get("code") == code and "taken_at" in d and d.get("taken_at"), limit=1)
        if found:
            media = found[0]
            break
    if media is None:
        return None
    user = media.get("user") or media.get("owner") or {}
    facts = [f"@{user.get('username', '')}" + (f" ({user['full_name']})" if user.get("full_name") else ""),
             _iso(media.get("taken_at")), f"{_n(media.get('like_count'))} likes",
             f"{_n(media.get('comment_count'))} comments" if media.get("comment_count") is not None else "",
             f"{_n(media.get('play_count') or media.get('view_count'))} plays" if (media.get("play_count") or media.get("view_count")) else "",
             (media.get("location") or {}).get("name") or ""]
    lines = [" · ".join(f for f in facts if f), "", _caption(media)]
    for item in [media, *(media.get("carousel_media") or [])]:
        alt = item.get("accessibility_caption") if isinstance(item, dict) else None
        if alt:
            lines.append(f"[image: {_line(alt)}]")
    # {"user": null} raised AttributeError (review 2026-11-25)
    tags = [(t.get("user") or {}).get("username") for t in ((media.get("usertags") or {}).get("in") or []) if isinstance(t, dict)]
    if any(tags):
        lines.append("tagged: " + ", ".join(f"@{t}" for t in tags if t))
    comments = []
    for blob in json_scripts(html):
        comments += _find(blob, lambda d: isinstance(d.get("text"), str) and "created_at" in d and isinstance(d.get("user"), dict)
                          and ("comment_like_count" in d or "child_comment_count" in d), limit=200)
    seen, shown = set(), []
    for c in comments:
        key = (c["user"].get("username"), c["text"])
        if key not in seen:
            seen.add(key)
            shown.append(f"- @{c['user'].get('username', '')} ({_iso(c.get('created_at'))}): {_line(c['text'])}")
    if shown:
        lines += ["", f"comments ({len(shown)} the page carries of {_n(media.get('comment_count'))}):"] + shown[:REPLIES_MAX]
    name = user.get("full_name") or user.get("username") or ""
    return f"{name} on instagram", "\n".join(lines).strip(), user.get("username", ""), _iso(media.get("taken_at"))


def instagram_profile(html, username):
    """(title, text) of an instagram profile page from the relay data it
    carries: the profile's facts and the latest posts; None when the page
    carries no data for it."""
    want = username.lower()
    user = {}
    posts, seen = [], set()
    for blob in json_scripts(html):
        for d in _find(blob, lambda d: str(d.get("username", "")).lower() == want
                       and ("biography" in d or "follower_count" in d or "edge_followed_by" in d)):
            user.update({k: v for k, v in d.items() if v not in (None, "", [], {})})
        for d in _find(blob, lambda d: isinstance(d.get("code"), str) and "caption" in d
                       and str((d.get("user") or d.get("owner") or {}).get("username", "")).lower() == want):
            if d["code"] not in seen:
                seen.add(d["code"])
                posts.append(d)
    described = _meta(html, "og:description", "description")
    if not user and not posts:
        return None
    lines = [f"{user.get('full_name', '')} (@{user.get('username', username)})"
             + (" · verified" if user.get("is_verified") else "") + (" · private" if user.get("is_private") else "")]
    if user.get("follower_count") is not None:
        lines.append(f"followers {_n(user.get('follower_count'))} · following {_n(user.get('following_count'))}"
                     + (f" · posts {_n(user.get('media_count'))}" if user.get("media_count") else ""))
    elif described:
        lines.append(described)
    if user.get("biography"):
        lines += ["", user["biography"]]
    for link in user.get("bio_links") or []:
        if isinstance(link, dict) and link.get("url"):
            lines.append(f"link: {link.get('title') or ''} {link['url']}".replace("  ", " "))
    if posts:
        lines += ["", f"latest posts ({len(posts)}):"]
        for p in posts[:LIST_MAX]:
            kind = "reel" if p.get("product_type") == "clips" else "p"
            when = _iso(p.get("taken_at")) or (re.search(r" on ([A-Z][a-z]+ \d{1,2}, \d{4})", p.get("accessibility_caption") or "")
                                               or [None, ""])[1]
            lines.append(f"- {when} {INSTAGRAM}/{kind}/{p['code']}/ {_line(_caption(p))[:400]}".replace("  ", " "))
    return f"{user.get('full_name') or username} (@{username}) on instagram", "\n".join(lines)


async def instagram_page(rt, url, lang):
    """a post, reel or profile from the data instagram's own page carries for
    logged-out visitors. a session without instagram's cookies loads the
    home page first, as a browser arriving there would."""
    parts = urlsplit(url)
    post = _INSTAGRAM_POST.match(parts.path)
    user = None if post else _instagram_profile(parts)
    target = f"{INSTAGRAM}/{_instagram_kind(post.group(1))}/{post.group(2)}/" if post else f"{INSTAGRAM}/{user}/"
    warmed = await _warm(rt, INSTAGRAM + "/", "csrftoken", "instagram.com", lang)
    status, final, html = await _html(rt, target, lang, referer=INSTAGRAM + "/" if warmed else None)
    if status == 404:
        raise ApiError("http 404: no such post or account", 404)
    if status != 200:
        raise ApiError(f"http {status}", status)
    if "/accounts/login" in urlsplit(final).path or "/challenge" in urlsplit(final).path:
        raise ApiError(f"instagram sent the read to {urlsplit(final).path} (a login wall for this client)", 401)
    if post:
        found = await asyncio.to_thread(meta_post, html, post.group(2))
        if found is None:
            raise ApiError("the post page carries no post data (a login wall, or the page changed)")
        title, text, author, date = found
        return data_page(url, final, text, ["read from the data instagram's post page carries for logged-out visitors"],
                         title=title, author=author, date=date, sitename="instagram")
    found = await asyncio.to_thread(instagram_profile, html, user)
    if found is None:
        raise ApiError("the profile page carries no profile data (a login wall, or the page changed)")
    title, text = found
    return data_page(url, final, text, ["read from the data instagram's profile page carries: its facts and the "
                                        "latest posts; fetch a post's url for its caption and comments"],
                     title=title, author=user, sitename="instagram")


_THREADS_POST = re.compile(r"^/@[^/]+/post/([A-Za-z0-9_-]+)")
_THREADS_SHORT = re.compile(r"^/t/([A-Za-z0-9_-]+)")
_THREADS_PROFILE = re.compile(r"^/@([A-Za-z0-9_.]+)/?$")


def _threads_embed(parts):
    m = _THREADS_POST.match(parts.path) or _THREADS_SHORT.match(parts.path)
    if m is None:
        raise ApiError("not a threads post url")
    return f"https://www.threads.com{m.group(0).rstrip('/')}/embed"


def threads_profile(html, username):
    """(title, text) of a threads profile page: the line under its name
    (followers, threads) and the latest posts the page's data carries."""
    want = username.lower()
    posts, seen = [], set()
    for blob in json_scripts(html):
        for d in _find(blob, lambda d: isinstance(d.get("code"), str) and "caption" in d and d.get("taken_at")):
            if d["code"] not in seen:
                seen.add(d["code"])
                posts.append(d)
    described = _meta(html, "og:description", "description")
    if not posts and not described:
        return None
    lines = [_meta(html, "og:title") or f"@{username} on threads", described]
    if posts:
        lines += ["", f"latest posts ({len(posts)}):"]
    for p in posts[:LIST_MAX]:
        who = str((p.get("user") or {}).get("username", ""))
        replies = (p.get("text_post_app_info") or {}).get("direct_reply_count")
        lines.append(f"- {_iso(p.get('taken_at'))} " + ("" if who.lower() == want else f"@{who}: ")
                     + f"{_line(_caption(p))[:400]} ({_n(p.get('like_count'))} likes, {_n(replies)} replies) "
                     f"https://www.threads.com/@{who}/post/{p['code']}")
    return f"@{username} on threads", "\n".join(line for line in lines if line is not None)


async def threads_page(rt, url, lang):
    """a threads profile from its page's data: the line under its name and
    its latest posts."""
    user = _THREADS_PROFILE.match(urlsplit(url).path).group(1)
    target = f"https://www.threads.com/@{user}"
    status, final, html = await _html(rt, target, lang)
    if status != 200:
        raise ApiError(f"http {status}", status)
    found = await asyncio.to_thread(threads_profile, html, user)
    if found is None:
        raise ApiError("the profile page carries no profile data")
    title, text = found
    return data_page(url, final, text, ["read from the data threads' profile page carries; a post: fetch its url"],
                     title=title, author=user, sitename="threads")
