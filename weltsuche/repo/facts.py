"""facts from the host or the registry: github's api, the forge's own page,
the version of a package."""

import json
import logging
import re
import time
from urllib.parse import quote

from ..engines import github as github_engine
from . import transport  # _send is called through the module, so a test can replace it in one place
from .limits import API_REST_MAX_S, FACTS_TTL_S
from .models import _Failed
from .transport import _NET_ERRORS, _json_get, _why

log = logging.getLogger("weltsuche.repo")


def _s(value):
    """a text field of an answer from the network: a string, or "" for
    anything else (a description that is a list made the Overview model
    raise, 2026-11-24)."""
    return value if isinstance(value, str) else ""


def _n(value):
    return f"{value:,}" if isinstance(value, int) else str(value)


def _github_facts(d):
    facts = [f"★{_n(d.get('stargazers_count', 0))}", f"{_n(d.get('forks_count', 0))} forks"]
    if d.get("topics"):
        facts.append("topics: " + ", ".join(d["topics"][:10]))
    if d.get("homepage"):
        facts.append(f"homepage {d['homepage']}")
    if d.get("archived"):
        facts.append("archived")
    if d.get("fork") and (d.get("parent") or {}).get("full_name"):
        facts.append(f"fork of {d['parent']['full_name']}")
    if d.get("pushed_at"):
        facts.append(f"pushed {d['pushed_at'][:10]}")
    facts.append(f"{_n(d.get('open_issues_count', 0))} open issues and pull requests")
    lic = (d.get("license") or {}).get("spdx_id") or ""
    return {"description": d.get("description") or "", "facts": facts,
            "license": lic if lic != "NOASSERTION" else ""}


async def _github_api(rt, src, login):
    """github's repository facts: one api request, signed in with the github
    cli's login when there is one (engines/github.py); a spent limit rests
    the bucket until github's reset instead of asking again."""
    with github_engine.pinned(login):
        headers = await github_engine.headers(rt.config)
    signed = "Authorization" in headers
    r = await transport._send(rt, "GET", f"https://api.github.com/repos/{src.path}", headers=headers, cap=4_000_000,
                    bucket="repo:api.github.com", gap=github_engine.GAP_S["github"][0 if signed else 1])
    if r.status in (403, 429):
        reset, retry = r.headers.get("x-ratelimit-reset") or "", r.headers.get("retry-after") or ""
        if r.headers.get("x-ratelimit-remaining") == "0" or retry.isdigit() or r.status == 429:
            wait = int(retry) if retry.isdigit() else max(60, int(reset) - int(time.time())) if reset.isdigit() else 600
            wait = min(wait, API_REST_MAX_S)
            why = f"github's api limit ({'signed in' if signed else '60 anonymous requests an hour for this machine'}) is spent"
            await rt.breakers.open("repo:api.github.com", wait, why)
            raise _Failed(f"{why}; it resets in {max(1, wait // 60)} min (`gh auth login` raises it to 5,000 an hour)")
    if r.status == 401:
        github_engine.reject(login)
    if r.status == 404:
        raise _Failed("github api: no such repository, or a private one")
    if r.status != 200:
        raise _Failed(f"github api: http {r.status}")
    return _github_facts(json.loads(r.body))


async def host_facts(rt, src):
    """{description, license, facts} from the host's api, cached for a day;
    {"error": why} when the api refused."""
    if src.kind not in ("github", "gitlab", "gitea", "gitee", "bitbucket"):
        return {}
    # signed in, github's facts can hold a private repository: one cache scope per login
    login = await github_engine.token(rt.config) if src.kind == "github" else ""
    scope = github_engine.cache_scope(login) if src.kind == "github" else "public-v1"
    key = f"repo-facts|v2|{scope}|{src.kind}|{src.domain}|{src.path}"
    hit = await rt.cache.get(key, FACTS_TTL_S)
    if hit is not None:
        return hit
    try:
        if src.kind == "github":
            out = await _github_api(rt, src, login)
        elif src.kind == "gitlab":
            d = await _json_get(rt, f"{src.origin}/api/v4/projects/{quote(src.path, safe='')}?license=true",
                                what=f"{src.domain} api")
            facts = [f"★{_n(d.get('star_count', 0))}", f"{_n(d.get('forks_count', 0))} forks"]
            facts += [f"topics: {', '.join(d['topics'][:10])}"] if d.get("topics") else []
            facts += [f"active {d['last_activity_at'][:10]}"] if d.get("last_activity_at") else []
            facts += ["archived"] if d.get("archived") else []
            parent = (d.get("forked_from_project") or {}).get("path_with_namespace")
            facts += [f"fork of {parent}"] if parent else []
            lic = d.get("license") or {}
            out = {"description": d.get("description") or "", "facts": facts,
                   "license": lic.get("nickname") or lic.get("name") or ""}
        elif src.kind == "gitea":
            d = await _json_get(rt, f"{src.origin}/api/v1/repos/{src.path}", what=f"{src.domain} api")
            facts = [f"★{_n(d.get('stars_count', 0))}", f"{_n(d.get('forks_count', 0))} forks"]
            facts += [f"topics: {', '.join(d['topics'][:10])}"] if d.get("topics") else []
            facts += [f"website {d['website']}"] if d.get("website") else []
            facts += [f"updated {d['updated_at'][:10]}"] if d.get("updated_at") else []
            facts += ["archived"] if d.get("archived") else []
            facts += [f"mirror of {d['original_url']}"] if d.get("mirror") and d.get("original_url") else []
            out = {"description": d.get("description") or "", "facts": facts, "license": ""}
        elif src.kind == "gitee":
            d = await _json_get(rt, f"https://gitee.com/api/v5/repos/{src.path}", what="gitee api")
            facts = [f"★{_n(d.get('stargazers_count', 0))}", f"{_n(d.get('forks_count', 0))} forks"]
            facts += [f"homepage {d['homepage']}"] if d.get("homepage") else []
            facts += [f"pushed {d['pushed_at'][:10]}"] if d.get("pushed_at") else []
            out = {"description": d.get("description") or "", "facts": facts, "license": d.get("license") or ""}
        else:
            d = await _json_get(rt, f"https://api.bitbucket.org/2.0/repositories/{src.path}", what="bitbucket api")
            facts = [f for f in (f"language {d['language']}" if d.get("language") else "",
                                 f"updated {d['updated_on'][:10]}" if d.get("updated_on") else "",
                                 f"website {d['website']}" if d.get("website") else "") if f]
            out = {"description": d.get("description") or "", "facts": facts, "license": ""}
    except (_Failed, *_NET_ERRORS) as e:
        return {"error": f"the host's facts (stars, topics) are missing: {_why(e)}"}
    except Exception as e:  # noqa: BLE001 - an answer of another shape costs the facts, never the overview
        # a json list, a number where a date was, html with status 200: each
        # was an internal error that lost the whole overview (2026-11-24)
        log.warning("repo: %s facts unreadable: %s: %s", src.label, type(e).__name__, e)
        return {"error": f"the host's facts (stars, topics) are missing: its api answered in a shape this "
                         f"reader does not know ({type(e).__name__}: {str(e)[:120]})"}
    out = {"description": _s(out.get("description")), "facts": [str(f) for f in out.get("facts", [])],
           "license": _s(out.get("license"))}
    await rt.cache.put(key, out)
    return out


async def resolve_package(rt, src, version):
    """(archive url, version, facts) of a published package, from its
    registry's json api."""
    version = (version or src.version or "").strip()
    if version and not re.fullmatch(r"[\w.+~^<>=*| -]{1,100}", version):
        raise _Failed(f"{version[:80]!r} is not a version")
    if src.kind == "npm":
        d = await _json_get(rt, f"https://registry.npmjs.org/{src.path.replace('/', '%2F')}/"
                                f"{quote(version, safe='') if version else 'latest'}", what="npm registry")
        repo_ = d.get("repository")
        repo_ = repo_.get("url", "") if isinstance(repo_, dict) else repo_ or ""
        facts = [f for f in (f"repository {repo_}" if repo_ else "", f"homepage {d['homepage']}" if d.get("homepage") else "") if f]
        lic = d.get("license") if isinstance(d.get("license"), str) else ""
        return ((d.get("dist") or {}).get("tarball") or "", str(d.get("version") or version),
                {"description": d.get("description") or "", "facts": facts, "license": lic})
    if src.kind == "pypi":
        d = await _json_get(rt, f"https://pypi.org/pypi/{src.path}/{quote(version, safe='') + '/' if version else ''}json",
                            what="pypi")
        info, files = d.get("info") or {}, d.get("urls") or []
        sdist = [f for f in files if f.get("packagetype") == "sdist"]
        wheels = sorted((f for f in files if f.get("packagetype") == "bdist_wheel"),
                        key=lambda f: ("none-any" not in (f.get("filename") or ""), f.get("filename") or ""))
        pick = (sdist or wheels or [{}])[0]
        facts = [f"{k} {v}" for k, v in list((info.get("project_urls") or {}).items())[:4]]
        facts += [f"requires python {info['requires_python']}"] if info.get("requires_python") else []
        facts += [f"no source distribution; this is the wheel {pick.get('filename')}"] \
            if pick.get("packagetype") == "bdist_wheel" else []
        return pick.get("url") or "", str(info.get("version") or version), {
            "description": info.get("summary") or "", "facts": facts,
            "license": (info.get("license_expression") or info.get("license") or "")[:80]}
    d = await _json_get(rt, f"https://crates.io/api/v1/crates/{src.path}", what="crates.io")
    crate = d.get("crate") or {}
    version = version or crate.get("max_stable_version") or crate.get("default_version") or crate.get("max_version") or ""
    facts = [f for f in (f"repository {crate['repository']}" if crate.get("repository") else "",
                         f"{_n(crate.get('downloads') or 0)} downloads") if f]
    version = str(version)
    url = f"https://static.crates.io/crates/{src.path}/{src.path}-{quote(version, safe='+')}.crate" if version else ""
    return url, version, {"description": crate.get("description") or "", "facts": facts, "license": ""}
