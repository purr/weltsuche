"""stack exchange: its api for a question and its answers."""

import html as htmllib
import re
from urllib.parse import urlsplit

from ..text import visible_text
from .common import ApiError, _int, _iso, _json, api_page


_SE_SITES = {
    "stackoverflow.com": "stackoverflow", "superuser.com": "superuser", "serverfault.com": "serverfault",
    "askubuntu.com": "askubuntu", "mathoverflow.net": "mathoverflow", "stackapps.com": "stackapps",
}
_SE_QUESTION = re.compile(r"^/(?:questions|q)/(\d+)")


def stackexchange_target(url):
    """(api site name, question id) for a stack exchange question url, else None.
    covers the localized stack overflows (ru., ja., pt., es.) and *.stackexchange.com."""
    parts = urlsplit(url)
    host = (parts.hostname or "").lower().removeprefix("www.")
    site = _SE_SITES.get(host)
    if site is None and host.count(".") == 2 and host.endswith((".stackoverflow.com", ".stackexchange.com")):
        site = host.removesuffix(".com") if host.endswith(".stackoverflow.com") else host.removesuffix(".stackexchange.com")
    m = _SE_QUESTION.match(parts.path)
    return (site, m.group(1)) if site and m else None


async def _se_backoff(rt, api, *answers):
    """the api asks for a pause with `backoff` seconds; the next request to
    it waits that long (the breaker makes it answer "resting")."""
    backoff = max((_int(x.get("backoff")) or 0 for x in answers), default=0)
    if backoff > 0:
        await rt.breakers.open(f"fetch:{urlsplit(api).hostname}", backoff, "the stack exchange api asked for a pause")


async def stackexchange(rt, url, lang):
    """a question and its answers, best first, through the official api. the
    sites answer plain clients with 403 (measured 2026-09-29); the api serves
    300 requests a day per address without a key."""
    site, question_id = stackexchange_target(url) or ("", "")
    api = f"https://api.stackexchange.com/2.3/questions/{question_id}"
    params = {"site": site, "filter": "withbody"}
    q = await _json(rt, api, params)
    # the 404 first: the answers of a question that is not there spent a
    # request of the day's 300 (review 2026-11-25)
    if not q.get("items"):
        await _se_backoff(rt, api, q)
        raise ApiError(f"no question {question_id} on {site}", 404)
    a = await _json(rt, api + "/answers", {**params, "sort": "votes", "order": "desc", "pagesize": 30}, spaced=False)
    await _se_backoff(rt, api, q, a)
    question = q["items"][0]
    parts = [f"question (score {question.get('score')}; tags: {', '.join(question.get('tags', []))})", visible_text(question.get("body", ""))]
    answers = a.get("items", [])
    for answer in answers:
        parts.append(f"answer (score {answer.get('score')}{'; accepted' if answer.get('is_accepted') else ''})")
        parts.append(visible_text(answer.get("body", "")))
    # "answer_count": null failed the comparison below (review 2026-11-25)
    total = _int(question.get("answer_count"))
    total = len(answers) if total is None else total
    shown = f"{len(answers)} of {total} answers, best first" if total > len(answers) else f"{len(answers)} answers"
    return api_page(url, f"{api}?site={site}", "\n\n".join(parts),
                    [f"read through the stack exchange api, {shown} (api quota left today: {a.get('quota_remaining')})"],
                    title=htmllib.unescape(question.get("title", "")),
                    author=htmllib.unescape((question.get("owner") or {}).get("display_name", "")),
                    date=_iso(question.get("creation_date")), sitename=site)
