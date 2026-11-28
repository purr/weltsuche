"""youtube: the player api (facts, captions) and the data channel, playlist and results pages carry."""

import asyncio
import html as htmllib
import math
import re
from urllib.parse import parse_qs, parse_qsl, urlencode, urlsplit
from xml.etree import ElementTree

from curl_cffi.requests.exceptions import RequestException

from .. import net
from ..text import head_meta
from .common import (
    LIST_MAX, ApiError, _api_error, _find, _html, _int, _js_value, _json, _may_pass, _n, _path_with, _request, api_page,
    data_page,
)


# youtube's player api answers per client; the android client is the one
# whose caption urls work without a proof-of-origin token (the web client's
# came back empty, 2026-09-29). the version is the one that answered then.
YOUTUBE_CLIENT = {"clientName": "ANDROID", "clientVersion": "20.10.38"}

# a transcript is cut into paragraphs of about this many seconds, each opened
# with its timestamp, so a quote can be found in the video
TRANSCRIPT_PARAGRAPH_S = 30


def youtube_video(parts):
    host = parts.hostname or ""
    if host.endswith("youtu.be"):
        video = parts.path.strip("/").split("/")[0]
    elif parts.path.startswith(("/shorts/", "/live/", "/embed/")):
        video = parts.path.split("/")[2]
    else:
        video = parse_qs(parts.query).get("v", [""])[0]
    return video if re.fullmatch(r"[A-Za-z0-9_-]{11}", video or "") else None


def _invidious_path(parts):
    video = youtube_video(parts)
    return f"/watch?v={video}" if video else _path_with("list", "search_query")(parts)


def _pick_track(tracks, lang):
    """a manual track in `lang`, else the auto-generated one in `lang`, else
    the spoken language (the one youtube transcribed): its manual track when
    there is one, the auto-generated one otherwise; else the first."""
    def find(pred):
        return next((t for t in tracks if pred(t)), None)

    def base(t):
        return (t.get("languageCode") or "").split("-")[0]

    found = find(lambda t: base(t) == lang and t.get("kind") != "asr") or find(lambda t: base(t) == lang)
    if found:
        return found
    spoken = find(lambda t: t.get("kind") == "asr")
    if spoken:
        return find(lambda t: base(t) == base(spoken) and t.get("kind") != "asr") or spoken
    return tracks[0]


def _transcript(xml):
    """timed text xml to paragraphs of about TRANSCRIPT_PARAGRAPH_S seconds.
    ValueError when the answer is not timed text."""
    try:
        root = ElementTree.fromstring(xml)
    except ElementTree.ParseError as e:
        raise ValueError(f"not timed text: {e}") from e
    paragraphs, current, opened = [], [], None
    nodes = list(root.iter("text"))
    if not nodes and len(root):
        # the format asked for (fmt dropped) changed: srv3's <p> nodes read as an empty transcript
        raise ValueError(f"timed text without <text> nodes (it holds <{root[0].tag}>): youtube's format changed")
    for node in nodes:
        try:
            start = float(node.get("start") or 0)
        except ValueError:
            start = math.nan
        if not math.isfinite(start):
            # a start of "inf" raised OverflowError in the [m:ss] stamp
            # (review 2026-11-25): such a line stays in the paragraph before it
            start = opened or 0.0
        if opened is None:
            opened = start
        elif start - opened >= TRANSCRIPT_PARAGRAPH_S:
            paragraphs.append((opened, current))
            current, opened = [], start
        # the xml parser removed one layer of escaping; the text was escaped
        # before it went into the xml
        current.append(" ".join(htmllib.unescape(node.text or "").split()))
    if current:
        paragraphs.append((opened, current))
    return "\n".join(f"[{int(t) // 60}:{int(t) % 60:02d}] {' '.join(words)}" for t, words in paragraphs)


def _without_fmt(url):
    """a caption track's url without its fmt parameter, so the answer is the
    plain timed text _transcript reads. replace("&fmt=srv3", "") missed fmt
    as the first parameter and any other value (review 2026-11-25)."""
    parts = urlsplit(url)
    query = urlencode([(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k != "fmt"])
    return parts._replace(query=query).geturl()


async def _timed_text(rt, url, lang):
    """(transcript, reason it is missing, whether that failure may pass) of
    a caption track url. the url comes from the api's answer, so it is
    vetted like a route's own (_request)."""
    try:
        resp = await _request(rt, "GET", url, lang=lang, spaced=False, bucket="fetch:www.youtube.com")
        if resp.status_code != 200:
            raise _api_error(resp)
        body, reason, passing = resp.text, "" if resp.text else "http 200, 0 bytes", False
    except (RequestException, ApiError) as e:
        body, reason, passing = "", net.describe(e) if isinstance(e, RequestException) else str(e), _may_pass(e)
    try:
        return (_transcript(body) if body else ""), reason, passing
    except ValueError as e:
        return "", str(e), False


async def youtube_player(rt, url, lang):
    video = youtube_video(urlsplit(url))
    api = "https://www.youtube.com/youtubei/v1/player"
    data = await _json(rt, api, method="POST", json_body={"context": {"client": YOUTUBE_CLIENT}, "videoId": video})
    status = data.get("playabilityStatus") or {}
    details = data.get("videoDetails") or {}
    if status.get("status") != "OK" and not details:
        # a removed video (ERROR) is a 404, so that fetch sends it to the
        # archives only (every_gone); a private one asks for a login
        # (2026-10-31 copy, here since 2026-11-24)
        raise ApiError(f"{status.get('status', 'no playability status')}: {status.get('reason', '')}".rstrip(": "),
                       {"ERROR": 404, "LOGIN_REQUIRED": 401}.get(status.get("status")))
    length = _int(details.get("lengthSeconds")) or 0
    head = [
        details.get("title", ""),
        f"{details.get('author', '')} · {_n(details.get('viewCount'))} views · {length // 60}:{length % 60:02d}",
        "",
        details.get("shortDescription", ""),
    ]
    notes, partial = [], False
    tracks = (data.get("captions") or {}).get("playerCaptionsTracklistRenderer", {}).get("captionTracks") or []
    if tracks:
        track = _pick_track(tracks, lang)
        name = f"{track.get('languageCode')}{' auto-generated' if track.get('kind') == 'asr' else ''}"
        # youtube's own translation of a track (&tlang=) answered with
        # google's 429 "sorry" page while the track itself read (2026-11-24),
        # so it is not asked for: a refusal there costs the address standing
        # with google. a transcript in another language is a track in it
        transcript, reason, passing = await _timed_text(rt, _without_fmt(track["baseUrl"]), lang)
        if transcript:
            head += ["", f"transcript ({name}):", transcript]
            if (track.get("languageCode") or "").split("-")[0] != lang:
                notes.append(f"no transcript in {lang}; this is the {name} one")
        else:
            notes.append(f"the {name} transcript could not be read ({reason or 'no text in it'})")
            # a failed request may pass; an empty track, a refusal or a 404 will not
            partial = passing
        others = sorted({f"{t.get('languageCode')}{'-auto' if t.get('kind') == 'asr' else ''}" for t in tracks}
                        - {f"{track.get('languageCode')}{'-auto' if track.get('kind') == 'asr' else ''}"})
        if others:
            notes.append(f"other transcripts: {', '.join(others)} (fetch again with that lang)")
    else:
        notes.append("the video has no transcript")
    return api_page(url, f"{api} (android client)", "\n".join(head).strip(), ["read through youtube's player api", *notes],
                    partial=partial,
                    title=details.get("title", ""), author=details.get("author", ""), sitename="youtube")


def _yt_text(o):
    """the text of a youtube data text field (simpleText, runs or content)."""
    if isinstance(o, str):
        return o
    if not isinstance(o, dict):
        return ""
    if "simpleText" in o:
        return o["simpleText"]
    if "runs" in o:
        return "".join(r.get("text", "") for r in o["runs"] if isinstance(r, dict))
    return o.get("content") if isinstance(o.get("content"), str) else ""


_YT_ITEMS = ("lockupViewModel", "videoRenderer", "gridVideoRenderer", "playlistVideoRenderer", "shortsLockupViewModel",
             "reelItemRenderer", "channelRenderer")


def _yt_entry(d):
    """(url, title, facts) of one entry of a youtube list, or None."""
    if "lockupViewModel" in d:
        v = d["lockupViewModel"]
        meta = (v.get("metadata") or {}).get("lockupMetadataViewModel") or {}
        rows = ((meta.get("metadata") or {}).get("contentMetadataViewModel") or {}).get("metadataRows") or []
        facts = [_yt_text(p.get("text")) for r in rows for p in (r.get("metadataParts") or []) if isinstance(p, dict)]
        badges = _find(v.get("contentImage") or {}, lambda x: "thumbnailBadgeViewModel" in x, limit=1)
        if badges:
            facts.insert(0, badges[0]["thumbnailBadgeViewModel"].get("text") or "")
        cid = v.get("contentId") or ""
        kind = v.get("contentType") or ""
        url = f"https://www.youtube.com/playlist?list={cid}" if "PLAYLIST" in kind else f"https://www.youtube.com/watch?v={cid}"
        return url, _yt_text(meta.get("title")), facts
    if "shortsLockupViewModel" in d:
        v = d["shortsLockupViewModel"]
        vid = (((v.get("onTap") or {}).get("innertubeCommand") or {}).get("reelWatchEndpoint") or {}).get("videoId")
        over = v.get("overlayMetadata") or {}
        return (f"https://www.youtube.com/shorts/{vid}" if vid else ""), _yt_text(over.get("primaryText")), \
            [_yt_text(over.get("secondaryText"))]
    if "channelRenderer" in d:
        v = d["channelRenderer"]
        return (f"https://www.youtube.com/channel/{v.get('channelId')}", _yt_text(v.get("title")),
                [_yt_text(v.get("videoCountText")), _yt_text(v.get("subscriberCountText"))])
    key = next(k for k in _YT_ITEMS if k in d)
    v = d[key]
    vid = v.get("videoId") or ""
    facts = [_yt_text(v.get(k)) for k in ("lengthText", "viewCountText", "publishedTimeText", "ownerText", "shortBylineText")]
    title = _yt_text(v.get("title")) or _yt_text(v.get("headline"))
    return (f"https://www.youtube.com/watch?v={vid}" if vid else ""), title, facts


def youtube_listing(html):
    """(title, text) of a youtube channel, playlist or results page from the
    data it carries (ytInitialData), None when it carries none (a consent
    page, a changed page)."""
    data = _js_value(html, "var ytInitialData") or _js_value(html, 'window["ytInitialData"]')
    if not isinstance(data, dict):
        return None
    meta = data.get("metadata") or {}
    channel = meta.get("channelMetadataRenderer") or {}
    playlist = meta.get("playlistMetadataRenderer") or {}
    title = channel.get("title") or playlist.get("title") or head_meta(html).get("title") or "youtube"
    lines = [title]
    rows = _find(data.get("header") or {}, lambda d: "metadataRows" in d, limit=3)
    facts = [_yt_text(p.get("text")) for r in rows for row in r["metadataRows"] for p in (row.get("metadataParts") or [])
             if isinstance(p, dict)]
    if facts:
        lines.append(" · ".join(f for f in facts if f))
    description = channel.get("description") or playlist.get("description") or ""
    if description:
        lines += ["", description.strip()]
    entries, seen = [], set()
    for d in _find(data.get("contents") or {}, lambda d: any(k in d for k in _YT_ITEMS), limit=400):
        url, name, facts = _yt_entry(d)
        if url and url not in seen and name:
            seen.add(url)
            # owner and byline name the same channel on a results page
            entries.append(f"- {name} ({' · '.join(dict.fromkeys(f for f in facts if f))}) {url}")
    if not entries and len(lines) < 2:
        return None
    lines += ["", f"videos ({min(len(entries), LIST_MAX)} of those the page shows):" if entries else "no videos on the page"]
    lines += entries[:LIST_MAX]
    return title, "\n".join(lines)


_YT_CHANNEL = re.compile(r"^/(?:@[^/]+|channel/UC[\w-]{22}|c/[^/]+|user/[^/]+)/?$")


async def youtube_page(rt, url, lang):
    """a youtube channel, playlist or results page from the data the page
    carries for its scripts: the channel or playlist and its videos. a
    channel's front page is read as its videos tab."""
    parts = urlsplit(url)
    path = parts.path.rstrip("/") + "/videos" if _YT_CHANNEL.match(parts.path) else parts.path
    target = "https://www.youtube.com" + path + (f"?{parts.query}" if parts.query else "")
    status, final, html = await _html(rt, target, lang)
    if status != 200:
        raise ApiError(f"http {status}", status)
    if "consent." in (urlsplit(final).hostname or ""):
        raise ApiError("youtube asked for cookie consent first (consent.youtube.com)", 403)
    found = await asyncio.to_thread(youtube_listing, html)
    if found is None:
        raise ApiError("the page carries no channel, playlist or video data")
    title, text = found
    query = parse_qs(parts.query).get("search_query", [""])[0]
    if parts.path.rstrip("/") == "/results" and query:
        # a results page names no channel or playlist; its query is its title
        title = f"youtube search: {query}"
        text = text.replace("youtube\n", f"{title}\n", 1) if text.startswith("youtube\n") else text
    return data_page(url, final, text, ["read from the data youtube's page carries for its scripts (ytInitialData)",
                                        "a video's title, description and transcript: fetch its url"],
                     title=title, sitename="youtube")
