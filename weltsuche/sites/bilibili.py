"""bilibili: its view api and its comment api."""

import re
from urllib.parse import urlencode, urlsplit

from curl_cffi.requests.exceptions import RequestException

from .. import net
from ..engines.common import answer_shape
from .common import ApiError, _html, _int, _iso, _json, _line, _n, _warm, api_page


_BILIBILI_VIDEO = re.compile(r"^/video/(BV[0-9A-Za-z]{10}|av\d+)", re.I)
BILIBILI_API = "https://api.bilibili.com/x"


# an answer of another shape than the api documents is the route's ApiError
# (tests/test_fuzz.py, 2026-11-25)
@answer_shape(ApiError)
def bilibili_text(v, replies):
    """the text of a bilibili video's view answer and its top comments."""
    st = v.get("stat") or {}
    length = _int(v.get("duration")) or 0
    facts = ((v.get("owner") or {}).get("name", ""), _iso(v.get("pubdate")), f"{length // 60}:{length % 60:02d}",
             v.get("tname_v2") or v.get("tname") or "")
    lines = [v.get("title", ""), " · ".join(f for f in facts if f),
             f"views {_n(st.get('view'))} · likes {_n(st.get('like'))} · coins {_n(st.get('coin'))} · favourites "
             f"{_n(st.get('favorite'))} · danmaku {_n(st.get('danmaku'))} · comments {_n(st.get('reply'))} · shares {_n(st.get('share'))}",
             "", v.get("desc") or ""]
    pages = [p.get("part") for p in v.get("pages") or [] if isinstance(p, dict) and p.get("part")]
    if len(pages) > 1:
        lines += ["", "parts: " + " | ".join(pages[:30])]
    if replies:
        lines += ["", f"top comments ({len(replies)}):"]
    for r in replies:
        lines.append(f"- {(r.get('member') or {}).get('uname', '')} ({_n(r.get('like'))} likes): "
                     f"{_line((r.get('content') or {}).get('message'))}")
        for sub in (r.get("replies") or [])[:3]:
            lines.append(f"  - {(sub.get('member') or {}).get('uname', '')}: {_line((sub.get('content') or {}).get('message'))}")
    return "\n".join(lines)


BILIBILI_HOME = "https://www.bilibili.com/"


async def bilibili_video(rt, url, lang):
    """a bilibili video's facts and description through its view api, and
    its most liked comments through the comment api. the view api refuses a
    session without bilibili's cookies (http 412, "request was banned"),
    which its home page hands out (buvid3): the home page first, as a
    browser arrives, and once more when the api still refuses (2026-11-24:
    after the home page it answered 200)."""
    vid = _BILIBILI_VIDEO.match(urlsplit(url).path).group(1)
    params = {"bvid": vid} if vid[:2].upper() == "BV" else {"aid": vid[2:]}
    headers = {"Referer": BILIBILI_HOME}
    await _warm(rt, BILIBILI_HOME, "buvid3", "bilibili.com", lang)
    try:
        data = await _json(rt, f"{BILIBILI_API}/web-interface/view", params, headers=headers, lang="zh")
    except ApiError as e:
        if e.status != 412:
            raise
        await _html(rt, BILIBILI_HOME, lang)
        data = await _json(rt, f"{BILIBILI_API}/web-interface/view", params, headers=headers, lang="zh", spaced=False)
    if data.get("code") != 0 or not data.get("data"):
        raise ApiError(f"bilibili: {data.get('message') or 'no video'} (code {data.get('code')})",
                       404 if data.get("code") in (-404, 62002, 62004, 62012) else None)
    v = data["data"]
    notes, partial, replies = ["read through bilibili's view api: facts and description, the top comments"], False, []
    try:
        r = await _json(rt, f"{BILIBILI_API}/v2/reply", {"type": 1, "oid": v.get("aid"), "sort": 1, "ps": 20},
                        headers=headers, spaced=False, lang="zh")
        replies = [x for x in ((r.get("data") or {}).get("replies") or []) if isinstance(x, dict)]
    except (ApiError, RequestException) as e:
        notes.append(f"the comments could not be read ({e if isinstance(e, ApiError) else net.describe(e)})")
        partial = True
    return api_page(url, f"{BILIBILI_API}/web-interface/view?{urlencode(params)}", bilibili_text(v, replies), notes,
                    partial=partial, title=v.get("title", ""), author=(v.get("owner") or {}).get("name", ""),
                    date=_iso(v.get("pubdate")), sitename="bilibili")
