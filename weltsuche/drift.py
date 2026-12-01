"""the drift watch: what searxng and 4get changed in the engines weltsuche
shares with them since the last look, to read before a parser that broke is
debugged (docs/landscape.md gap 18).

    python -m weltsuche drift

one keyless request to each. github's contents api lists searxng's
searx/engines with each file's git blob sha; the shas are kept in drift.json
in the data folder, and the next look names the files whose sha changed,
that are new and that went. 4get's gitea api (git.lolcat.ca) lists its
newest commits with the files each touched; a look names those since the
newest one the last look saw that touch the scraper of an engine weltsuche
has, the first look those among the newest. both answers seen live
2026-11-28 (tests/pages/drift/): 257 files under searx/engines, each with
its name, path, sha, size and type; 30 of 4get's 544 commits, each with its
sha, html_url, commit message and dates, and files (filename, status).
"""

import asyncio
import dataclasses
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

from curl_cffi.requests.exceptions import RequestException

from . import engines, net, state
from .engines.common import ParseError, answer_shape, decode_json

# github's contents api lists up to 1,000 entries of a folder (its docs); searx/engines held 257
SEARXNG = "https://api.github.com/repos/searxng/searxng/contents/searx/engines"
SEARXNG_HISTORY = "https://github.com/searxng/searxng/commits/master/searx/engines/"
FOURGET = "https://git.lolcat.ca/api/v1/repos/lolcat/4get/commits"
FOURGET_COMMITS = 30
# upstream file names (without .py or .php) of engines weltsuche has under
# another name; any other one is shared when its name is a weltsuche engine's
SEARXNG_NAMES = {"360search": "so360", "google_cse": "google", "semantic_scholar": "semanticscholar", "youtube_noapi": "youtube"}
FOURGET_NAMES = {"ddg": "duckduckgo", "yt": "youtube"}
# the listing came to 236,975 bytes, 4get's 30 commits to 78,120 (2026-11-28)
MAX_BYTES = 4_000_000
SUBJECT_CHARS = 120
# the other changed searxng files a look names at most
OTHERS_SHOWN = 12
STATE_FILE = "drift.json"
STATE_VERSION = 1


class WatchError(Exception):
    """an upstream api that did not answer as it documents; the message says how."""


@dataclasses.dataclass
class Report:
    """what a look found, as ui lines (kind: ok, info, warn or fail; a label;
    the detail), and whether an upstream could not be looked at."""
    lines: list = dataclasses.field(default_factory=list)
    failed: bool = False

    def add(self, kind, label, detail):
        self.lines.append((kind, label, detail))


@dataclasses.dataclass
class Commit:
    sha: str
    day: str
    subject: str
    files: list
    url: str


def _ours(name, renamed):
    """the weltsuche engine an upstream file name (without its suffix) is, or ''."""
    name = renamed.get(name, name)
    return name if name in engines.MODULES else ""


def searxng_files(listing):
    """name -> git blob sha of the engine modules in a contents listing of
    searx/engines: its python files, __init__.py left out."""
    with answer_shape():
        return {e["name"]: e["sha"] for e in listing
                if e["type"] == "file" and e["name"].endswith(".py") and not e["name"].startswith("_")}


def fourget_commits(listing):
    """the commits of a gitea commit list, newest first as it lists them."""
    with answer_shape():
        return [Commit(sha=c["sha"], day=str(c["commit"]["committer"]["date"])[:10],
                       subject=(str(c["commit"]["message"]).strip().splitlines() or [""])[0][:SUBJECT_CHARS],
                       files=[str(f["filename"]) for f in c.get("files") or []], url=c["html_url"])
                for c in listing]


def scrapers(commit):
    """{weltsuche engine: 4get scraper file} of each scraper/<name>.php a commit touched."""
    out = {}
    for name in commit.files:
        if name.startswith("scraper/") and name.endswith(".php"):
            engine = _ours(name[len("scraper/"):-len(".php")], FOURGET_NAMES)
            if engine:
                out.setdefault(engine, name)
    return dict(sorted(out.items()))


def _since(last):
    looked = datetime.fromtimestamp(float(last.get("looked") or 0), timezone.utc)
    return f"the last look ({looked:%Y-%m-%d %H:%M} utc)"


async def _get(rt, url, params=None, headers=None):
    """the json list an upstream api answers; WatchError for any other answer."""
    host = urlsplit(url).hostname
    resp = await rt.http.request("drift", "GET", url, lang="en", document=False, check=False, params=params,
                                 extra_headers=headers, bucket=f"drift:{host}", max_bytes=MAX_BYTES)
    if resp.status_code != 200:
        # github's own message names this machine's address; its status and quota say enough
        spent = net.quota_rest(resp.headers)
        raise WatchError(f"{host} answered http {resp.status_code}" + (f" ({spent[1]})" if spent else ""))
    try:
        return decode_json(resp, expect=list)
    except ParseError as e:
        raise WatchError(f"{host} {e}") from None


def _read(url, parse, data):
    """parse(data), its answer of another shape (ParseError) a WatchError
    that names the host."""
    try:
        return parse(data)
    except ParseError as e:
        raise WatchError(f"{urlsplit(url).hostname}: {e}") from None


async def _searxng(rt, last, report):
    files = _read(SEARXNG, searxng_files, await _get(rt, SEARXNG, headers={"Accept": "application/vnd.github+json"}))
    now = {"looked": time.time(), "files": files}
    if not last:
        shared = [n for n in files if _ours(n[:-3], SEARXNG_NAMES)]
        report.add("info", "searxng", f"first look: {len(files)} engine files in searx/engines, {len(shared)} of them for "
                                      f"engines weltsuche has too; the next look names those that changed")
        return now
    before = last.get("files") if isinstance(last.get("files"), dict) else {}
    moved = ([(n, "changed") for n in sorted(files) if n in before and before[n] != files[n]]
             + [(n, "is new") for n in sorted(files) if n not in before]
             + [(n, "is gone") for n in sorted(before) if n not in files])
    if not moved:
        report.add("ok", "searxng", f"no engine file in searx/engines changed since {_since(last)}")
        return now
    shared = [(n, what, _ours(n[:-3], SEARXNG_NAMES)) for n, what in moved if _ours(n[:-3], SEARXNG_NAMES)]
    others = [n for n, _ in moved if not _ours(n[:-3], SEARXNG_NAMES)]
    named = ", ".join(others[:OTHERS_SHOWN]) + (f" and {len(others) - OTHERS_SHOWN} more" if len(others) > OTHERS_SHOWN else "")
    report.add("info", "searxng", f"{len(moved)} engine files changed in searx/engines since {_since(last)}, "
                                  f"{len(shared)} of them for engines weltsuche has too"
                                  + (f"; the others: {named}" if others else ""))
    for name, what, engine in shared:
        report.add("warn", f"searxng {engine}", f"{name} {what}: {SEARXNG_HISTORY}{name}")
    return now


async def _fourget(rt, last, report):
    commits = _read(FOURGET, fourget_commits, await _get(rt, FOURGET, params={"limit": FOURGET_COMMITS}))
    if not commits:
        raise WatchError("git.lolcat.ca listed no commit")
    if not last:
        fresh, kind = commits, "info"
        head = f"first look: the {len(commits)} newest commits,"
    else:
        seen = next((i for i, c in enumerate(commits) if c.sha == last.get("newest")), None)
        fresh, kind = commits[:seen], "warn"
        if not fresh:
            report.add("ok", "4get", f"no commit since {_since(last)}")
            return {"looked": time.time(), "newest": commits[0].sha}
        head = (f"more than {len(commits)} commits since {_since(last)}, the newest {len(commits)} read;" if seen is None
                else f"{len(fresh)} commits since {_since(last)},")
    touched = [(c, scrapers(c)) for c in fresh]
    touched = [(c, found) for c, found in touched if found]
    report.add("info", "4get", f"{head} {len(touched)} of them for engines weltsuche has too")
    for c, found in touched:
        report.add(kind, f"4get {', '.join(found)}", f"{c.day} {c.subject} ({', '.join(found.values())}) {c.url}")
    return {"looked": time.time(), "newest": commits[0].sha}


async def watch(rt, data_dir):
    """one look at both upstreams, compared with the last one, which
    drift.json in `data_dir` keeps and this one replaces; an upstream that
    could not be looked at keeps its last look."""
    path = Path(data_dir) / STATE_FILE
    report = Report()
    try:
        last = await asyncio.to_thread(state.read_json, path, STATE_VERSION) or {}
    except state.StateUnavailable as e:
        report.failed = True
        report.add("fail", "drift", f"{path} cannot be read ({e}); nothing was looked at")
        return report
    now = {}
    for source, look in (("searxng", _searxng), ("4get", _fourget)):
        # the file is this module's, but a hand may have edited it: a look of another shape is no look
        before = last.get(source) if isinstance(last.get(source), dict) else None
        try:
            now[source] = await look(rt, before, report)
        except WatchError as e:
            report.failed = True
            report.add("fail", source, f"{e}; its last look is kept")
        except (net.Blocked, net.RateLimited, net.Rejected, net.Resting, net.TooLarge, net.UnsafeUrl,
                RequestException) as e:
            report.failed = True
            report.add("fail", source, f"{net.describe(e)}; its last look is kept")
        if source not in now and before is not None:
            now[source] = before
    await asyncio.to_thread(state.write_json_atomic, path, {"version": STATE_VERSION, **now})
    return report
