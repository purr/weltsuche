"""code hosts: file pages read as raw files, github repositories and issues, gitee's api."""

import base64
import re
from urllib.parse import quote, urlsplit

from curl_cffi.requests.exceptions import RequestException

from .. import net
from ..engines import github
from ..engines.common import answer_shape
from .common import ApiError, _json, _may_pass, _n, api_page


def raw_file_url(url):
    """the raw file behind a file page on github, codeberg or gitlab, else
    None. the path after the repository is kept whole, so a branch name with
    a slash in it maps as it is."""
    parts = urlsplit(url)
    host = (parts.hostname or "").lower().removeprefix("www.")
    segs = parts.path.split("/")  # "", owner, repo, kind, ref, path...
    if host == "github.com" and len(segs) > 5 and segs[3] in ("blob", "raw"):
        return "https://raw.githubusercontent.com/" + "/".join(segs[1:3] + segs[4:])
    if host == "codeberg.org" and len(segs) > 6 and segs[3] == "src":
        return "https://codeberg.org/" + "/".join(segs[1:3] + ["raw"] + segs[4:])
    if host == "gitlab.com" and "/-/blob/" in parts.path:
        return "https://gitlab.com" + parts.path.replace("/-/blob/", "/-/raw/", 1)
    return None


def _gitee_parts(parts):
    """(owner, repo, ref, file path) of a gitee url; ref and path are "" for
    the repository's front page, None for any other page."""
    segs = parts.path.rstrip("/").split("/")
    if len(segs) == 3:
        return segs[1], segs[2], "", ""
    if len(segs) > 5 and segs[3] == "blob":
        return segs[1], segs[2], segs[4], "/".join(segs[5:])
    return None


def _base64_text(item):
    return base64.b64decode(item.get("content") or "").decode("utf-8", "replace")


async def _github_json(rt, url, *args, headers, **options):
    try:
        return await _json(rt, url, *args, headers=headers, **options)
    except ApiError as exc:
        if exc.status == 401:
            github.reject(headers.get("Authorization", "").removeprefix("Bearer "))
        raise


async def _readme(rt, url, host, headers=None):
    """(readme text, note, partial) of a repository whose facts were just
    read; one whose readme request failed for a reason that may pass is
    partial, so it is not cached (_may_pass)."""
    try:
        request = _github_json if host == "github" else _json
        item = await request(rt, url, headers=headers, spaced=False)
        return _base64_text(item), f"the repository's facts and readme, read through {host}'s api", False
    except ApiError as e:
        rejected = e.status == 401 and host == "github" and "Authorization" in headers
        return "", f"the repository's facts through {host}'s api; no readme ({e})", rejected or _may_pass(e)
    except RequestException as e:
        return "", f"the repository's facts through {host}'s api; the readme could not be read ({net.describe(e)})", True


def _github_repo(parts):
    """(owner, repo) of a github repository's front page, else None. a
    reserved path of the same shape (/topics/mcp) fails at the api, and
    the page is then read as it is."""
    host = (parts.hostname or "").lower().removeprefix("www.")
    segs = parts.path.strip("/").split("/")
    if host == "github.com" and len(segs) == 2 and all(segs):
        return segs[0], segs[1].removesuffix(".git")
    return None


async def github_repo(rt, url, lang):
    """a github repository's facts and readme through github's api, signed in
    with the github cli's login when there is one (engines/github.py). the
    page itself shows the readme amid navigation, without license or push
    date, and a model reading raw api json paged through it in slices."""
    owner, repo = _github_repo(urlsplit(url)) or ("", "")
    api = f"https://api.github.com/repos/{owner}/{repo}"
    headers = await github.headers(rt.config)
    info = await _github_json(rt, api, headers=headers)
    license_id = (info.get("license") or {}).get("spdx_id")
    facts = [info.get("description") or "", f"★{info.get('stargazers_count', 0):,}", f"{info.get('forks_count', 0):,} forks",
             info.get("language") or "", f"license {license_id}" if license_id else "no license file",
             "topics: " + ", ".join(info["topics"]) if info.get("topics") else "",
             f"pushed {(info.get('pushed_at') or '')[:10]}", "archived" if info.get("archived") else "",
             f"{info.get('open_issues_count', 0)} open issues and pull requests"]
    readme, note, partial = await _readme(rt, api + "/readme", "github", headers)
    return api_page(url, api, " · ".join(f for f in facts if f) + ("\n\n" + readme if readme else ""), [note],
                    title=info.get("full_name") or f"{owner}/{repo}", sitename="github",
                    date=(info.get("pushed_at") or "")[:10], partial=partial)


_GITHUB_ISSUE = re.compile(r"^/([^/]+)/([^/]+)/(issues|pull)/(\d+)/?$")


def _github_issue(url):
    parts = urlsplit(url)
    if (parts.hostname or "").lower().removeprefix("www.") != "github.com":
        return None
    m = _GITHUB_ISSUE.match(parts.path)
    return m.groups() if m else None


# an answer of another shape than the api documents is the route's ApiError
# (tests/test_fuzz.py, 2026-11-25)
@answer_shape(ApiError)
def github_issue_text(issue, comments):
    """an issue or pull request and its comments as text."""
    labels = ", ".join(lb.get("name", "") for lb in issue.get("labels") or [] if isinstance(lb, dict))
    kind = "pull request" if issue.get("pull_request") else "issue"
    merged = (issue.get("pull_request") or {}).get("merged_at")
    lines = [f"{issue.get('title', '')} ({kind} #{issue.get('number')})",
             " · ".join(f for f in (("merged " + merged[:10]) if merged else issue.get("state", ""),
                                    f"by @{(issue.get('user') or {}).get('login', '')}",
                                    (issue.get("created_at") or "")[:10], f"labels: {labels}" if labels else "",
                                    f"{_n(issue.get('comments'))} comments") if f), "", (issue.get("body") or "").strip()]
    if comments:
        lines += ["", f"comments ({len(comments)}):"]
    for c in comments:
        body = (c.get("body") or "").strip().replace("\n", "\n    ")
        lines.append(f"- @{(c.get('user') or {}).get('login', '')} ({(c.get('created_at') or '')[:10]}): {body}")
    return "\n".join(lines)


async def github_issue(rt, url, lang):
    """an issue or a pull request's conversation through github's api: the
    opening post and its comments (a pull request's review comments on the
    code are not included)."""
    owner, repo, kind, number = _github_issue(url)
    api = f"https://api.github.com/repos/{owner}/{repo}/issues/{number}"
    headers = await github.headers(rt.config)
    issue = await _github_json(rt, api, headers=headers)
    notes, partial, comments = [f"read through github's api: the {'pull request' if issue.get('pull_request') else 'issue'} "
                                "and its comments"], False, []
    if issue.get("comments"):
        try:
            comments = await _github_json(rt, api + "/comments", {"per_page": 100}, headers=headers,
                                          spaced=False, listing=True)
            if issue["comments"] > len(comments):
                notes.append(f"the first {len(comments)} of {issue['comments']} comments")
        except (ApiError, RequestException) as e:
            notes.append(f"the comments could not be read ({e if isinstance(e, ApiError) else net.describe(e)})")
            partial = True
    if issue.get("pull_request"):
        notes.append("review comments on the code are not included")
    return api_page(url, api, github_issue_text(issue, [c for c in comments if isinstance(c, dict)]), notes,
                    partial=partial, title=f"{issue.get('title', '')} · {owner}/{repo}#{number}",
                    author=(issue.get("user") or {}).get("login", ""), date=(issue.get("created_at") or "")[:10],
                    sitename="github")


async def gitee_api(rt, url, lang):
    """a gitee repository (its facts and readme) or one file, through gitee's
    public api (no login)."""
    owner, repo, ref, path = _gitee_parts(urlsplit(url)) or ("", "", "", "")
    api = f"https://gitee.com/api/v5/repos/{owner}/{repo}"
    if path:
        item = await _json(rt, f"{api}/contents/{quote(path)}", {"ref": ref})
        return api_page(url, f"{api}/contents/{path}?ref={ref}", _base64_text(item),
                        [f"the file {path} at {ref}, read through gitee's api"], title=f"{owner}/{repo}: {path}", sitename="gitee")
    info = await _json(rt, api)
    facts = [info.get("description") or "", f"★{info.get('stargazers_count', 0)}", info.get("language") or "",
             f"updated {(info.get('updated_at') or '')[:10]}", f"license {info.get('license')}" if info.get("license") else ""]
    readme, note, partial = await _readme(rt, f"{api}/readme", "gitee")
    return api_page(url, api, " · ".join(f for f in facts if f) + ("\n\n" + readme if readme else ""), [note],
                    title=info.get("full_name") or f"{owner}/{repo}", sitename="gitee",
                    date=(info.get("updated_at") or "")[:10], partial=partial)
