"""weibo: the m.weibo.cn api, after its visitor system hands out cookies."""

import re
import time
from urllib.parse import urlencode, urlsplit

from curl_cffi.requests.exceptions import RequestException

from .. import net
from ..text import visible_text
from .common import ApiError, _api_error, _line, _n, api_page


WEIBO_MOBILE = "https://m.weibo.cn"
_WEIBO_STATUS = re.compile(r"^/(?:\d{5,}|detail|status)/([A-Za-z0-9]{9}|\d{16})/?$")
_WEIBO_USER = re.compile(r"^/(?:u/|profile/)?(\d{5,})/?$")


def _weibo_status(parts):
    m = _WEIBO_STATUS.match(parts.path)
    return m.group(1) if m else None


def _weibo_user(parts):
    m = _WEIBO_USER.match(parts.path)
    return m.group(1) if m else None


async def _weibo_visitor(rt, page, page_url, return_url):
    """answer weibo's visitor system as its page's script does: genvisitor2
    hands out a visitor's cookies (SUB, SUBP; seen 2026-11-24)."""
    host = (urlsplit(page_url).hostname or "").lower()
    if not host.endswith((".weibo.cn", ".weibo.com")):
        raise ApiError(f"weibo sent the read to {host}; not followed", 403)
    rid = re.search(r'request_id\s*=\s*"([0-9a-f]+)"', page)
    ver = re.search(r"ver=(\d{8})", page)
    resp = await rt.http.request("fetch", "POST", f"https://{host}/visitor/genvisitor2", lang="zh", document=False,
                                 check=False, referer=page_url, spaced=False, bucket=f"fetch:{host}",
                                 data={"cb": "visitor_gray_callback", "ver": ver.group(1) if ver else "20250916",
                                       "request_id": rid.group(1) if rid else "", "tid": "", "from": "weibo",
                                       "webdriver": "false", "rid": str(int(time.time() * 1000)), "return_url": return_url})
    if resp.status_code != 200 or '"retcode":20000000' not in resp.text.replace(" ", ""):
        raise ApiError(f"weibo's visitor system refused a visitor (http {resp.status_code}: {_line(resp.text)[:160]})", 403)


# what weibo's msg says of a post or user that is not there: "该微博不存在"
# (errno 20101, extra "target weibo does not exist!", seen live
# 2026-11-25), and a deleted one's "已被作者删除"
_WEIBO_GONE = ("不存在", "删除")


async def _weibo_json(rt, api, params, *, spaced=True):
    """an m.weibo.cn api answer; a session without a visitor's cookies is sent
    to weibo's visitor system first, which is answered once here."""
    headers = {"X-Requested-With": "XMLHttpRequest", "MWeibo-Pwa": "1"}
    for attempt in (1, 2):
        resp = await rt.http.request("fetch", "GET", api, lang="zh", document=False, check=False, params=params,
                                     extra_headers=headers, referer=WEIBO_MOBILE + "/", spaced=spaced and attempt == 1,
                                     bucket="fetch:m.weibo.cn")
        if "passport.weibo" in (urlsplit(str(resp.url)).hostname or "") or "Sina Visitor System" in resp.text[:2000]:
            if attempt == 2:
                raise ApiError("weibo's visitor system came back after it was answered", 403)
            await _weibo_visitor(rt, resp.text, str(resp.url), f"{api}?{urlencode(params)}")
            continue
        if resp.status_code != 200:
            raise _api_error(resp)
        try:
            data = resp.json()
        except ValueError as e:
            raise ApiError(f"http 200 but not json ({resp.headers.get('content-type')})") from e
        if not isinstance(data, dict):
            # a json list raised AttributeError (review 2026-11-25)
            raise ApiError(f"weibo answered a json {type(data).__name__}, not an object")
        if data.get("ok") != 1:
            # only weibo's own "does not exist" is a 404 (that sends fetch to
            # the archives alone); a rate limit or a login wall was one too
            msg = str(data.get("msg") or "not ok")
            gone = any(w in msg for w in _WEIBO_GONE) or "not exist" in str(data.get("extra") or "")
            raise ApiError(f"weibo: {msg}", 404 if gone else None)
        return data
    raise ApiError("weibo's visitor system was not passed")


def _weibo_text(html_text):
    return _line(visible_text(f"<p>{html_text}</p>")) if html_text else ""


def weibo_post_lines(mblog):
    """a weibo post (mblog) as lines: who and when, the text, the post it
    reposts, the counts."""
    user = mblog.get("user") or {}
    lines = [f"{user.get('screen_name', '')} · {mblog.get('created_at', '')}" + (f" · {mblog['source']}" if mblog.get("source") else ""),
             mblog.get("long_text") or _weibo_text(mblog.get("text"))]
    if mblog.get("pics"):
        lines.append(f"[{len(mblog['pics'])} images]")
    rt_ = mblog.get("retweeted_status")
    if isinstance(rt_, dict):
        lines.append(f"reposting @{(rt_.get('user') or {}).get('screen_name', '')}: {_weibo_text(rt_.get('text'))}")
    lines.append(f"reposts {_n(mblog.get('reposts_count'))} · comments {_n(mblog.get('comments_count'))} · likes "
                 f"{_n(mblog.get('attitudes_count'))}")
    return lines


async def weibo_page(rt, url, lang):
    """a weibo post with its hot comments, or a user's profile and latest
    posts, through the m.weibo.cn api weibo's mobile site loads from."""
    parts = urlsplit(url)
    status_id = _weibo_status(parts)
    notes, partial = ["read through weibo's mobile api (m.weibo.cn) as a visitor"], False
    if status_id:
        data = (await _weibo_json(rt, f"{WEIBO_MOBILE}/statuses/show", {"id": status_id})).get("data") or {}
        if not data.get("id"):
            raise ApiError(f"no weibo post {status_id}", 404)
        if data.get("isLongText"):
            try:
                ext = await _weibo_json(rt, f"{WEIBO_MOBILE}/statuses/extend", {"id": data["id"]}, spaced=False)
                data["long_text"] = _weibo_text((ext.get("data") or {}).get("longTextContent"))
            except (ApiError, RequestException):
                notes.append("the long text could not be read; the start of the post follows")
                partial = True
        lines = weibo_post_lines(data)
        try:
            hot = await _weibo_json(rt, f"{WEIBO_MOBILE}/comments/hotflow",
                                    {"id": data["id"], "mid": data["id"], "max_id_type": 0}, spaced=False)
            comments = ((hot.get("data") or {}).get("data")) or []
            if comments:
                lines += ["", f"hot comments ({len(comments)}):"]
                lines += [f"- {(c.get('user') or {}).get('screen_name', '')} ({_n(c.get('like_count'))} likes): "
                          f"{_weibo_text(c.get('text'))}" for c in comments if isinstance(c, dict)]
        except (ApiError, RequestException) as e:
            notes.append(f"the comments could not be read ({e if isinstance(e, ApiError) else net.describe(e)})")
        user = (data.get("user") or {}).get("screen_name", "")
        return api_page(url, f"{WEIBO_MOBILE}/statuses/show?id={status_id}", "\n".join(lines), notes, partial=partial,
                        title=f"{user} on weibo", author=user, sitename="weibo")
    uid = _weibo_user(parts)
    info = await _weibo_json(rt, f"{WEIBO_MOBILE}/api/container/getIndex", {"type": "uid", "value": uid})
    user = (info.get("data") or {}).get("userInfo") or {}
    lines = [f"{user.get('screen_name', uid)}" + (f" · {user['verified_reason']}" if user.get("verified_reason") else ""),
             f"followers {_n(user.get('followers_count'))} · following {_n(user.get('follow_count'))} · posts "
             f"{_n(user.get('statuses_count'))}", "", user.get("description") or ""]
    try:
        feed = await _weibo_json(rt, f"{WEIBO_MOBILE}/api/container/getIndex",
                                 {"type": "uid", "value": uid, "containerid": f"107603{uid}"}, spaced=False)
        cards = [c.get("mblog") for c in (feed.get("data") or {}).get("cards") or [] if isinstance(c, dict) and c.get("mblog")]
        lines += ["", f"latest posts ({len(cards)}):"]
        for m in cards:
            lines.append(f"- {m.get('created_at', '')} {_weibo_text(m.get('text'))[:300]} ({_n(m.get('attitudes_count'))} likes) "
                         f"https://m.weibo.cn/detail/{m.get('id')}")
    except (ApiError, RequestException) as e:
        notes.append(f"the latest posts could not be read ({e if isinstance(e, ApiError) else net.describe(e)})")
        partial = True
    return api_page(url, f"{WEIBO_MOBILE}/api/container/getIndex?type=uid&value={uid}", "\n".join(lines), notes,
                    partial=partial, title=f"{user.get('screen_name', uid)} on weibo", author=user.get("screen_name", ""),
                    sitename="weibo")
