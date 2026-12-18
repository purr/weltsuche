"""github repositories through github's search api. the query may carry
github's own qualifiers: topic:mcp (the tags people give repos),
language:rust, stars:>100, in:readme, user:name, pushed:>2026-01-01.

signed in with the github cli's login when there is one (GITHUB_AUTH = "gh"):
`gh auth token` is read once per process, kept in memory only and sent to
api.github.com only. signed in, search allows 30 requests a minute and
github_code works; anonymous, 10 a minute and no code search (measured
2026-09-29). a developer who uses the github cli is already signed in;
this makes the same login serve weltsuche.
"""

import asyncio
import contextlib
import contextvars
import hashlib
import logging
import shutil
import time
import weakref

from .. import net
from .common import NeedsLogin, QueryError, answer_shape, decode_json, hits_of, since_date

log = logging.getLogger("weltsuche.engines.github")

NAME = "github"
HOME = "https://github.com/"
API = "https://api.github.com"

# `time` as github's own qualifier, pushed:>=yyyy-mm-dd: repositories with a
# push in the period (the last push, not the creation)
PARAMS = {"time": ("day", "week", "month", "year")}

# seconds between two searches, (signed in, anonymous), from github's search
# limits: 30 a minute signed in, 10 anonymous, code search 10 and signed in
# only (docs.github.com, rest/search). each engine spaces by its own limit,
# not ENGINE_GAP_S: a search_many in three languages asks github within 4 s
# instead of about 12.
GAP_S = {"github": (2.0, 6.0), "github_code": (6.0, 6.0)}

# a missing login is looked for again after this long, so `gh auth login`
# takes effect without restarting the server
TOKEN_RECHECK_S = 300

_token = {}
_token_locks = weakref.WeakKeyDictionary()
_login = contextvars.ContextVar("github_login", default=None)


@contextlib.contextmanager
def pinned(login):
    """keep a request and its child tasks on the login that selected their cache key."""
    reset = _login.set(login)
    try:
        yield
    finally:
        _login.reset(reset)


def reject(login):
    # a late 401 for a previous account must leave the new one alone.
    if login and _token.get("value") == login:
        _token.clear()


# how long `gh auth token` may take before weltsuche searches anonymously
GH_TIMEOUT_S = 20


async def read_gh_token():
    """the github cli's token, "" without the cli or a login. an asyncio
    subprocess: the other tool calls go on while gh answers."""
    gh = shutil.which("gh")
    if gh is None:
        log.info("github: no gh cli on PATH; searching anonymously")
        return ""
    try:
        proc = await asyncio.create_subprocess_exec(gh, "auth", "token", "--hostname", "github.com",
                                                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    except OSError as e:
        log.warning("github: gh could not be started (%s); searching anonymously", e)
        return ""
    try:
        out, err = await asyncio.wait_for(proc.communicate(), GH_TIMEOUT_S)
    except TimeoutError:
        proc.kill()
        await proc.wait()
        log.warning("github: gh auth token took more than %ds; searching anonymously", GH_TIMEOUT_S)
        return ""
    if proc.returncode != 0:
        log.info("github: gh is not logged in (%s); searching anonymously", " ".join(err.decode(errors="replace").split())[:120])
        return ""
    return out.decode(errors="replace").strip()


def current(config):
    """the known login, "" for anonymous or None while a CLI lookup is due."""
    if config.GITHUB_AUTH != "gh":
        return ""
    if (login := _login.get()) is not None:
        return login
    if _token.get("value") or time.monotonic() - _token.get("at", 0.0) <= TOKEN_RECHECK_S:
        return _token.get("value")
    return None


async def token(config):
    """read the CLI login once per process, retrying a missing login after five minutes."""
    login = current(config)
    if login is None:
        # one read at a time: concurrent first calls each started `gh auth
        # token` (review 2026-11-25). a lock per event loop, since one bound to
        # a finished loop raises on the next
        lock = _token_locks.setdefault(asyncio.get_running_loop(), asyncio.Lock())
        async with lock:
            login = current(config)
            if login is None:
                login = await read_gh_token()
                _token["value"] = login
                _token["at"] = time.monotonic()
    return login


def cache_scope(login):
    """the cache scope of a github answer asked with `login` (the token sent,
    "" anonymous): one scope per login, named by a short sha256 of the token,
    never the token itself. engines, fetch and find_projects all take it from
    here, so their scopes cannot disagree."""
    # "member-v1" only said some login was sent: after a gh account switch the
    # shared disk cache served the previous account's private answers
    return "member-v2-" + hashlib.sha256(login.encode()).hexdigest()[:16] if login else "public-v2"


def _raise_for(resp, login):
    """github's refusals: a rate limit (403 or 429 with no requests left or
    a retry-after) rests the engine until github's reset, not for an hour."""
    status = resp.status_code
    if status in (403, 429):
        retry = resp.headers.get("retry-after") or ""
        reset = resp.headers.get("x-ratelimit-reset") or ""
        if retry.isdigit() or resp.headers.get("x-ratelimit-remaining") == "0":
            wait = int(retry) if retry.isdigit() else max(1, int(reset) - int(time.time())) if reset.isdigit() else None
            raise net.RateLimited(f"github search limit reached ({'signed in' if login else 'anonymous'})", wait)
        if status == 403:
            # a secondary rate limit, which github asks to wait out for a
            # minute at least; parked for an hour as a block, it was not
            raise net.RateLimited("github refused (http 403): a secondary rate limit", 60)
    if status == 401:
        # forget the token so the next call reads gh's login again instead of
        # resending the rejected one. NeedsLogin rests no breaker: as
        # net.Blocked a stale login's 401 rested the shared github engine for
        # an hour, for the next login and anonymous searches too (review 2026-12-17)
        reject(login)
        raise NeedsLogin("github rejected the gh login (http 401); run gh auth refresh")
    if status == 422:
        try:
            said = resp.json()
        except ValueError:
            said = {}  # no json body; the status says enough
        # a list or null body raised AttributeError, a weltsuche bug in the status (review 2026-11-25)
        message = said.get("message", "") if isinstance(said, dict) else ""
        raise QueryError(f"github: {message or 'unprocessable query'}")
    net.classify(resp, markers=False)


async def headers(config, accept="application/vnd.github+json"):
    """the headers of a request to api.github.com, and to nowhere else:
    signed in when a login is available."""
    return _headers(await token(config) if config is not None else "", accept)


def _headers(auth, accept):
    out = {"Accept": accept, "X-GitHub-Api-Version": "2022-11-28"}
    if auth:
        out["Authorization"] = f"Bearer {auth}"
    return out


async def api(http, engine, path, params, *, accept="application/vnd.github+json", require_login=False, anonymous=False):
    """one github api GET for `engine` (a key of GAP_S, which is also its
    spacing bucket), signed in when possible; the decoded json."""
    login = "" if anonymous else await token(http.config)
    if require_login and not login:
        raise NeedsLogin(f"needs a github login: install the github cli and run gh auth login; weltsuche "
                         f"looks for it again within {TOKEN_RECHECK_S // 60} minutes")
    resp = await http.request(NAME, "GET", API + path, lang="en", document=False, check=False, params=params,
                              extra_headers=_headers(login, accept), bucket=engine, gap=GAP_S[engine][0 if login else 1])
    _raise_for(resp, login)
    return decode_json(resp)


def to_hit(repo):
    facts = [repo.get("description") or "", f"★{repo.get('stargazers_count', 0):,}", repo.get("language") or ""]
    if repo.get("topics"):
        facts.append("topics: " + ", ".join(repo["topics"][:8]))
    if repo.get("pushed_at"):
        facts.append("pushed " + repo["pushed_at"][:10])
    return {"title": repo.get("full_name", ""), "url": repo.get("html_url", ""),
            "snippet": " · ".join(f for f in facts if f)}


async def search(http, query, lang, region, n, params=None, *, public_only=False):
    if (params or {}).get("time"):
        query = f"{query} pushed:>={since_date(params['time']).isoformat()}"
    data = await api(http, NAME, "/search/repositories", {"q": query, "per_page": n}, anonymous=public_only)
    with answer_shape():
        # read strictly: an empty answer has its items list too (seen 2026-11-28), so
        # one without it is drift, not "no results"
        items = data["items"]
        if public_only:
            items = [r for r in items if r.get("private") is False and r.get("visibility", "public") == "public"]
        return hits_of(NAME, items, to_hit)
