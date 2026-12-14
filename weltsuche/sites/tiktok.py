"""tiktok: the data its pages carry, and its oembed."""

import asyncio
import html
import re
from urllib.parse import quote, urlsplit

from curl_cffi.requests.exceptions import RequestException

from .. import jsonshape, net
from .common import ApiError, _html, _iso, _json, _n, _text, api_page, data_page, timed_paragraphs


_TIKTOK_VIDEO = re.compile(r"^/@([^/]+)/(?:video|photo)/(\d+)")
_TIKTOK_PROFILE = re.compile(r"^/@([^/]+)/?$")
_VTT_CUE = re.compile(r"^(?:(\d+):)?(\d+):(\d+(?:\.\d+)?)\s+-->")


def _tiktok_video(parts):
    return _TIKTOK_VIDEO.match(parts.path) is not None


def tiktok_scope(html):
    """the __DEFAULT_SCOPE__ of a tiktok page's own data, {} when it has none."""
    m = re.search(r'<script[^>]*id="__UNIVERSAL_DATA_FOR_REHYDRATION__"[^>]*>(.*?)</script>', html, re.S)
    try:
        data = jsonshape.read(m.group(1)) if m else {}
    except ValueError:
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


def tiktok_caption_track(scope):
    """(webvtt url, language) of a video's caption track in the language
    spoken in it, else its first; None without one. tiktok writes these
    itself (whisper, its "Version" field said, 2026-12-04)."""
    def obj(value):
        return value if isinstance(value, dict) else {}

    # every level checked: a string where an object belongs lost the caption, author and counts read before it
    video = obj(obj(obj(obj(scope.get("webapp.video-detail")).get("itemInfo")).get("itemStruct")).get("video"))
    infos = video.get("subtitleInfos")
    tracks = [t for t in infos if isinstance(t, dict) and isinstance(t.get("Url"), str)
              and t["Url"].startswith("https://")] if isinstance(infos, list) else []
    if not tracks:
        return None
    spoken = obj(obj(video.get("claInfo")).get("originalLanguageInfo")).get("language")
    track = next((t for t in tracks if t.get("LanguageCodeName") == spoken), tracks[0])
    return track["Url"], track.get("LanguageCodeName") or "?"


def vtt_transcript(vtt):
    """webvtt as timed paragraphs; ValueError when the answer is not webvtt."""
    if not vtt.lstrip(chr(0xFEFF)).startswith("WEBVTT"):
        raise ValueError(f"not webvtt: {vtt[:40]!r}")
    cues, start, lines = [], None, []
    for line in [*vtt.splitlines(), ""]:
        m = _VTT_CUE.match(line)
        if m:
            start, lines = int(m.group(1) or 0) * 3600 + int(m.group(2)) * 60 + float(m.group(3)), []
        elif line.strip() and start is not None:
            # webvtt escapes & < > and carries <c>, <v> and timestamp tags in a cue
            lines.append(html.unescape(re.sub(r"<[^>]*>", "", line)).strip())
        elif start is not None:
            if lines:
                cues.append((start, " ".join(lines)))
            start = None
    return timed_paragraphs(cues)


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
    notes = ["read from the data tiktok's page carries for its scripts; comments and a profile's videos load by "
             "signed requests and are not included"]
    track = tiktok_caption_track(scope)
    if track:
        try:
            transcript = vtt_transcript(await _text(rt, track[0], spaced=False))
            text += f"\n\ntranscript ({track[1]}, tiktok's own captions):\n{transcript}"
        except (RequestException, ApiError, ValueError) as e:
            notes.append(f"the {track[1]} transcript could not be read "
                         f"({net.describe(e) if isinstance(e, RequestException) else e})")
    elif _tiktok_video(parts):
        notes.append("the video has no captions on tiktok: no transcript")
    return data_page(url, final, text, notes, title=title, author=author, date=date, sitename="tiktok")


async def tiktok_oembed(rt, url, lang):
    api = "https://www.tiktok.com/oembed"
    data = await _json(rt, api, {"url": url})
    if not data.get("title") and not data.get("author_name"):
        raise ApiError("no caption or author in the answer")
    text = f"{data.get('author_name', '')} ({data.get('author_url', '')})\n{data.get('title', '')}"
    return api_page(url, f"{api}?url={quote(url, safe='')}", text,
                    ["read through tiktok's oembed: the caption only (no comments, no transcript)"],
                    title=f"{data.get('author_name', '')} on tiktok", author=data.get("author_name", ""), sitename="tiktok")
