"""mastodon: any server's own api for a post or a profile."""

import re
from urllib.parse import urlencode, urlsplit

from curl_cffi.requests.exceptions import RequestException

from .. import net
from ..engines.common import answer_shape
from ..text import visible_text
from .common import REPLIES_MAX, ApiError, _line, _may_pass, _n, _vetted_json, api_page


_MASTODON_STATUS = re.compile(r"^/@([A-Za-z0-9_.]+)(?:@[A-Za-z0-9_.-]+)?/(\d{6,20})/?$")
_MASTODON_PROFILE = re.compile(r"^/@([A-Za-z0-9_.]+)(?:@([A-Za-z0-9_.-]+))?/?$")


# an answer of another shape than the api documents is the route's ApiError
# (tests/test_fuzz.py, 2026-11-25)
@answer_shape(ApiError)
def mastodon_status_lines(s):
    """one mastodon status as lines: who and when, content warning, text,
    media descriptions, poll, link card, counts."""
    acct = s.get("account") or {}
    lines = [f"{acct.get('display_name') or acct.get('username', '')} (@{acct.get('acct', '')}) · {(s.get('created_at') or '')[:10]}"]
    if isinstance(s.get("reblog"), dict):
        lines[0] += " · boosted:"
        return lines + mastodon_status_lines(s["reblog"])
    if s.get("spoiler_text"):
        lines.append(f"content warning: {s['spoiler_text']}")
    lines.append(visible_text(s.get("content") or "") or "")
    for m in s.get("media_attachments") or []:
        if isinstance(m, dict) and m.get("description"):
            lines.append(f"[{m.get('type', 'media')}: {_line(m['description'])}]")
    poll = s.get("poll") or {}
    if poll.get("options"):
        lines.append("poll: " + "; ".join(f"{o.get('title')} ({_n(o.get('votes_count'))})" for o in poll["options"]))
    card = s.get("card") or {}
    if card.get("title"):
        lines.append(f"link: {card['title']} ({card.get('url', '')})")
    lines.append(f"replies {_n(s.get('replies_count'))} · boosts {_n(s.get('reblogs_count'))} · favourites "
                 f"{_n(s.get('favourites_count'))}")
    return lines


async def mastodon_page(rt, url, lang):
    """a post with its replies, or a profile with its latest posts, through
    the mastodon api of the server the url names (every hop vetted)."""
    parts = urlsplit(url)
    origin = f"https://{parts.hostname}" + (f":{parts.port}" if parts.port else "")
    status = _MASTODON_STATUS.match(parts.path)
    notes, partial = [f"read through the mastodon api of {parts.hostname}, the server the url names"], False
    if status:
        sid = status.group(2)
        s = await _vetted_json(rt, f"{origin}/api/v1/statuses/{sid}", lang)
        if not s.get("id"):
            raise ApiError("not a mastodon post (no id in the answer)", 404)
        lines = mastodon_status_lines(s)
        try:
            ctx = await _vetted_json(rt, f"{origin}/api/v1/statuses/{sid}/context", lang, spaced=False)
            above = [x for x in ctx.get("ancestors") or [] if isinstance(x, dict)]
            below = [x for x in ctx.get("descendants") or [] if isinstance(x, dict)]
            if above:
                lines = [f"in reply to ({len(above)} posts above it):"] + [
                    f"- @{(x.get('account') or {}).get('acct', '')}: {_line(visible_text(x.get('content') or ''))}" for x in above] + [""] + lines
            if below:
                lines += ["", f"replies ({len(below)}):"] + [
                    f"- @{(x.get('account') or {}).get('acct', '')} ({(x.get('created_at') or '')[:10]}): "
                    f"{_line(visible_text(x.get('content') or ''))}" for x in below[:REPLIES_MAX * 2]]
        # a network error escaped as a route failure and lost the post (review
        # 2026-11-25); one that may pass (a fault, a 429, a 5xx) marks it partial
        except (ApiError, RequestException) as e:
            notes.append(f"the replies could not be read ({e if isinstance(e, ApiError) else net.describe(e)})")
            partial = _may_pass(e)
        acct = s.get("account") or {}
        return api_page(url, f"{origin}/api/v1/statuses/{sid}", "\n".join(lines), notes, partial=partial,
                        title=f"{acct.get('display_name') or acct.get('acct', '')} on {parts.hostname}",
                        author=acct.get("acct", ""), date=(s.get("created_at") or "")[:10], sitename=parts.hostname)
    user, server = _MASTODON_PROFILE.match(parts.path).groups()
    acct = await _vetted_json(rt, f"{origin}/api/v1/accounts/lookup?{urlencode({'acct': f'{user}@{server}' if server else user})}", lang)
    if not acct.get("id"):
        raise ApiError("not a mastodon profile (no id in the answer)", 404)
    lines = [f"{acct.get('display_name') or acct.get('username', '')} (@{acct.get('acct', '')})",
             f"followers {_n(acct.get('followers_count'))} · following {_n(acct.get('following_count'))} · posts "
             f"{_n(acct.get('statuses_count'))} · joined {(acct.get('created_at') or '')[:10]}", "",
             visible_text(acct.get("note") or "")]
    for f_ in acct.get("fields") or []:
        if isinstance(f_, dict):
            lines.append(f"{f_.get('name')}: {_line(visible_text(f_.get('value') or ''))}")
    try:
        posts = await _vetted_json(rt, f"{origin}/api/v1/accounts/{acct['id']}/statuses?limit=20&exclude_replies=true",
                                   lang, spaced=False, listing=True)
        lines += ["", f"latest posts ({len(posts)}):"]
        for s in posts:
            if isinstance(s, dict):
                lines.append(f"- {(s.get('created_at') or '')[:10]} {_line(' '.join(mastodon_status_lines(s)[1:-1]))[:400]} "
                             f"{s.get('url') or ''}")
    except (ApiError, RequestException) as e:
        notes.append(f"the latest posts could not be read ({e if isinstance(e, ApiError) else net.describe(e)})")
        partial = _may_pass(e)
    return api_page(url, f"{origin}/api/v1/accounts/lookup?acct={user}", "\n".join(lines), notes, partial=partial,
                    title=f"{acct.get('display_name') or user} on {parts.hostname}", author=acct.get("acct", ""),
                    sitename=parts.hostname)
