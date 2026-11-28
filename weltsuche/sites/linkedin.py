"""linkedin: jobs through its guest job api."""

import asyncio
import re
from urllib.parse import parse_qs, parse_qsl, urlencode, urlsplit

from selectolax.parser import HTMLParser

from ..text import visible_text
from .common import ApiError, _html, _line, api_page


LINKEDIN = "https://www.linkedin.com"
_LINKEDIN_JOB = re.compile(r"^/jobs/view/(?:[^/]*?-)?(\d{6,})/?")
# filters of linkedin's job search that its guest api takes as they are
_LINKEDIN_SEARCH_KEYS = ("keywords", "location", "geoId", "distance", "f_TPR", "f_WT", "f_E", "f_JT", "f_C", "f_I",
                         "f_AL", "f_SB2", "sortBy", "start")


def _linkedin(url):
    host = (urlsplit(url).hostname or "").lower()
    return host == "linkedin.com" or host.endswith(".linkedin.com")


def _linkedin_job(parts):
    m = _LINKEDIN_JOB.match(parts.path)
    if m:
        return m.group(1)
    current = parse_qs(parts.query).get("currentJobId", [""])[0]
    return current if current.isdigit() else None


def _linkedin_search(parts):
    return parts.path.rstrip("/") in ("/jobs/search", "/jobs/search-results", "/jobs/collections")


def _text_of(node):
    return _line(node.text(separator=" ")) if node is not None else ""


def linkedin_job_text(html):
    """(title, text) of a job posting from linkedin's guest job api."""
    t = HTMLParser(html)
    title = _text_of(t.css_first("h2.top-card-layout__title") or t.css_first("h1.top-card-layout__title")
                     or t.css_first("h1.topcard__title"))
    if not title:
        return "", ""
    company = _text_of(t.css_first("a.topcard__org-name-link") or t.css_first("span.topcard__flavor"))
    bullets = [_text_of(n) for n in t.css("span.topcard__flavor--bullet")]
    facts = [company, bullets[0] if bullets else "", _text_of(t.css_first("span.posted-time-ago__text")),
             _text_of(t.css_first(".num-applicants__caption")), _text_of(t.css_first(".salary") or t.css_first(".compensation__salary"))]
    lines = [title, " · ".join(f for f in facts if f), ""]
    for item in t.css("li.description__job-criteria-item"):
        lines.append(f"{_text_of(item.css_first('h3'))}: {_text_of(item.css_first('span'))}")
    body = t.css_first("div.show-more-less-html__markup") or t.css_first("div.description__text")
    if body is not None:
        lines += ["", visible_text(body.html)]
    return title, "\n".join(lines).strip()


def linkedin_job_cards(html):
    """the jobs of a guest job search answer: (title, company, place, date, url)."""
    out = []
    for card in HTMLParser(html).css("div.base-search-card"):
        link = card.css_first("a.base-card__full-link") or card.css_first("a")
        when = card.css_first("time")
        url = (link.attributes.get("href") or "").split("?")[0] if link is not None else ""
        out.append((_text_of(card.css_first("h3.base-search-card__title")), _text_of(card.css_first("h4.base-search-card__subtitle")),
                    _text_of(card.css_first("span.job-search-card__location")),
                    (when.attributes.get("datetime") or _text_of(when)) if when is not None else "",
                    _text_of(card.css_first("span.job-search-card__salary-info")), url))
    return [c for c in out if c[0]]


async def linkedin_job(rt, url, lang):
    """a job posting through linkedin's guest job api, the one its public job
    pages load the posting from."""
    job = _linkedin_job(urlsplit(url))
    api = f"{LINKEDIN}/jobs-guest/jobs/api/jobPosting/{job}"
    status, final, html = await _html(rt, api, lang)
    if status != 200:
        raise ApiError(f"http {status}" + (": the posting is gone" if status in (404, 410) else ""), status)
    title, text = await asyncio.to_thread(linkedin_job_text, html)
    if not title:
        raise ApiError("the answer carries no job posting (expired or removed?)", 404)
    return api_page(url, api, text, ["read through linkedin's guest job api"], title=title, sitename="linkedin")


async def linkedin_jobs(rt, url, lang):
    """a linkedin job search through the guest job api its public search
    page pages through: 10 to 25 jobs from `start`, the url's filters kept."""
    parts = urlsplit(url)
    query = dict(parse_qsl(parts.query))
    params = {k: query[k] for k in _LINKEDIN_SEARCH_KEYS if k in query}
    params.setdefault("start", "0")
    api = f"{LINKEDIN}/jobs-guest/jobs/api/seeMoreJobPostings/search"
    status, final, html = await _html(rt, api, lang, params=params)
    if status != 200:
        raise ApiError(f"http {status}", status)
    cards = await asyncio.to_thread(linkedin_job_cards, html)
    if not cards:
        raise ApiError("no jobs for this search", 404)
    head = " ".join(f for f in (params.get("keywords", ""), f"in {params['location']}" if params.get("location") else "") if f)
    lines = [f"linkedin jobs: {head or 'search'} (from {params['start']})", ""]
    for title, company, place, date, salary, link in cards:
        facts = " · ".join(f for f in (company, place, date, salary) if f)
        lines.append(f"- {title} ({facts}) {link}")
    nxt = int(params["start"]) + len(cards) if str(params["start"]).isdigit() else None
    return api_page(url, f"{api}?{urlencode(params)}", "\n".join(lines),
                    ["read through linkedin's guest job api", f"{len(cards)} jobs; the next ones: the same url with "
                     f"start={nxt}" if nxt is not None else ""], title=f"{head or 'jobs'} on linkedin", sitename="linkedin")
