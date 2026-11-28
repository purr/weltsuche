"""tiktok: the data its pages carry, and its oembed."""

import asyncio
import json
import re
from urllib.parse import quote, urlsplit

from .common import ApiError, _html, _iso, _json, _n, api_page, data_page


_TIKTOK_VIDEO = re.compile(r"^/@([^/]+)/(?:video|photo)/(\d+)")
_TIKTOK_PROFILE = re.compile(r"^/@([^/]+)/?$")


def _tiktok_video(parts):
    return _TIKTOK_VIDEO.match(parts.path) is not None


def tiktok_scope(html):
    """the __DEFAULT_SCOPE__ of a tiktok page's own data, {} when it has none."""
    m = re.search(r'<script[^>]*id="__UNIVERSAL_DATA_FOR_REHYDRATION__"[^>]*>(.*?)</script>', html, re.S)
    try:
        data = json.loads(m.group(1)) if m else {}
    except (ValueError, RecursionError):
        return {}
    # a json list there raised AttributeError (review 2026-11-25)
    scope = data.get("__DEFAULT_SCOPE__") if isinstance(data, dict) else None
    return scope if isinstance(scope, dict) else {}


def tiktok_text(scope):
    """(title, text, author, date) of a tiktok video or profile page's data;
    ApiError when the page says the video or account is gone."""
    if "webapp.video-detail" in scope:
        detail = scope["webapp.video-detail"] or {}
        if detail.get("statusCode") not in (0, None):
            raise ApiError(f"tiktok: {detail.get('statusMsg') or 'status ' + str(detail.get('statusCode'))}", 404)
        it = (detail.get("itemInfo") or {}).get("itemStruct") or {}
        a, st, music = it.get("author") or {}, it.get("statsV2") or it.get("stats") or {}, it.get("music") or {}
        lines = [f"{a.get('nickname', '')} (@{a.get('uniqueId', '')}) · {_iso(it.get('createTime'))} · "
                 f"{_n(st.get('playCount'))} plays · {_n(st.get('diggCount'))} likes · {_n(st.get('commentCount'))} comments · "
                 f"{_n(st.get('shareCount'))} shares · {_n(st.get('collectCount'))} saves",
                 "", it.get("desc") or "(no caption)"]
        if music.get("title"):
            lines.append(f"sound: {music['title']}" + (f" by {music['authorName']}" if music.get("authorName") else ""))
        if (it.get("video") or {}).get("duration"):
            lines.append(f"length: {it['video']['duration']} s")
        if it.get("locationCreated"):
            lines.append(f"posted from: {it['locationCreated']}")
        if it.get("suggestedWords"):
            lines.append("tiktok's related searches: " + ", ".join(it["suggestedWords"][:8]))
        return f"{a.get('nickname') or a.get('uniqueId', '')} on tiktok", "\n".join(lines), a.get("uniqueId", ""), _iso(it.get("createTime"))
    if "webapp.user-detail" in scope:
        detail = scope["webapp.user-detail"] or {}
        if detail.get("statusCode") not in (0, None):
            raise ApiError(f"tiktok: {detail.get('statusMsg') or 'status ' + str(detail.get('statusCode'))}", 404)
        info = detail.get("userInfo") or {}
        u, st = info.get("user") or {}, info.get("statsV2") or info.get("stats") or {}
        lines = [f"{u.get('nickname', '')} (@{u.get('uniqueId', '')})" + (" · verified" if u.get("verified") else ""),
                 f"followers {_n(st.get('followerCount'))} · following {_n(st.get('followingCount'))} · likes "
                 f"{_n(st.get('heartCount'))} · videos {_n(st.get('videoCount'))}", "", u.get("signature") or ""]
        if (u.get("bioLink") or {}).get("link"):
            lines.append(f"link: {u['bioLink']['link']}")
        return f"{u.get('nickname') or u.get('uniqueId', '')} on tiktok", "\n".join(lines).strip(), u.get("uniqueId", ""), ""
    raise ApiError("the page carries no video or profile data")


async def tiktok_page(rt, url, lang):
    """a tiktok video or profile from the data its page carries for its
    scripts: caption, author, counts, sound; a profile's bio and counts."""
    parts = urlsplit(url)
    target = "https://www.tiktok.com" + parts.path
    status, final, html = await _html(rt, target, lang)
    if status != 200:
        raise ApiError(f"http {status}", status)
    scope = await asyncio.to_thread(tiktok_scope, html)
    title, text, author, date = tiktok_text(scope)
    return data_page(url, final, text, ["read from the data tiktok's page carries for its scripts; comments and a "
                                        "profile's videos load by signed requests and are not included"],
                     title=title, author=author, date=date, sitename="tiktok")


async def tiktok_oembed(rt, url, lang):
    api = "https://www.tiktok.com/oembed"
    data = await _json(rt, api, {"url": url})
    if not data.get("title") and not data.get("author_name"):
        raise ApiError("no caption or author in the answer")
    text = f"{data.get('author_name', '')} ({data.get('author_url', '')})\n{data.get('title', '')}"
    return api_page(url, f"{api}?url={quote(url, safe='')}", text,
                    ["read through tiktok's oembed: the caption only (no comments, no transcript)"],
                    title=f"{data.get('author_name', '')} on tiktok", author=data.get("author_name", ""), sitename="tiktok")
