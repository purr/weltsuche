"""grep over a stored copy, in a child process that runs grepworker.py, and
over grep.app for a big github repository."""

import asyncio
import json
import logging
import re
import subprocess
import sys
from dataclasses import dataclass
from urllib.parse import quote

from selectolax.parser import HTMLParser

from .. import proc as proc_mod
from . import grepworker
from .limits import (
    CONTEXT_CLIP, GREPAPP_GAP_S, GREP_KILL_GRACE_S, LINE_CLIP, MAX_PER_FILE, REPLY_BUDGET_CHARS,
    deadline, setting,
)
from .models import RepoMatch, _Failed
from .transport import _NET_ERRORS, _json_get, _why

log = logging.getLogger("weltsuche.repo")


def compile_pattern(pattern, case_sensitive, literal):
    """(regex, note): a pattern that is no valid regex is searched as plain
    text, and the note says so. it is compiled here to know that; it runs
    in a child process (grep_isolated), since a regex that backtracks holds
    the gil of whatever thread runs it."""
    flags = re.MULTILINE | (0 if case_sensitive else re.IGNORECASE)
    if literal:
        return re.compile(re.escape(pattern), flags), ""
    try:
        return re.compile(pattern, flags), ""
    except (re.error, RecursionError, OverflowError) as e:
        # re raises RecursionError for 3,000 nested groups and OverflowError
        # for a{4294967296}, not re.error: both were internal errors
        return re.compile(re.escape(pattern), flags), (f"the pattern is no valid regex ({type(e).__name__}: "
                                                       f"{str(e)[:120]}); searched as plain text")


@dataclass
class GrepResult:
    matches: list
    total: int = 0
    searched: int = 0
    matched_files: int = 0
    binary: int = 0
    not_kept: int = 0
    capped_files: int = 0
    stopped: str = ""
    chars: int = 0
    over_budget: bool = False
    # files the whole text matched while no single line did (a pattern
    # with \n, or \s across a line break): counted, not shown
    cross_line: int = 0
    note: str = ""


def _grep_plan(store, rx, scope, context, limit, deadline_s, budget):
    """(GrepResult with the binary and not-kept files counted, the worker's
    job, the zips it reads by index)."""
    res, zips, index, files = GrepResult(matches=[]), [], {}, []

    def zip_of(name):
        if name not in index:
            index[name] = len(zips)
            zips.append(str(store.folder / name))
        return index[name]

    main = store.meta.get("store")
    for e in store.entries:
        if not scope(e.path):
            continue
        kind = store.kind_of(e)
        if kind == "b":
            res.binary += 1
        elif kind == "o":
            res.not_kept += 1
        elif kind == "f":
            extra = store.extra.get(e.oid)
            files.append([e.path, e.oid, ([zip_of(main)] if main else []) + ([zip_of(extra[0])] if extra else [])])
    job = {"pattern": rx.pattern, "flags": int(rx.flags), "files": files, "context": context, "limit": limit,
           "per_file": MAX_PER_FILE, "budget": budget, "deadline_s": deadline_s, "clip": LINE_CLIP,
           "clip_context": CONTEXT_CLIP}
    return res, job, zips


class _GrepCollector:
    """the worker's events into a GrepResult; what a stopped worker found
    is kept."""

    def __init__(self, res, job):
        self.res, self.files, self.deadline_s = res, job["files"], job["deadline_s"]
        self.at, self.searched_before, self.done = -1, 0, False

    def __call__(self, event):
        kind, r = event[0], self.res
        if kind == "at":
            self.at, self.searched_before = event[1], event[2]
        elif kind == "file":
            _, path, count, hits = event
            r.total += count
            r.matched_files += 1
            r.capped_files += count > MAX_PER_FILE
            r.matches += [RepoMatch(path=path, line=h[0], text=h[1], before=h[2], after=h[3]) for h in hits]
        elif kind == "done":
            t = event[1]
            r.searched, r.not_kept = t["searched"], r.not_kept + t["not_kept"]
            r.cross_line, r.chars, r.over_budget = t["cross"], t["chars"], t["over"]
            if t["stopped"]:
                r.stopped = (f"stopped after {self.deadline_s:.0f} s at {t['stopped']} with {t['searched']:,} files "
                             f"searched; narrow with path or glob")
            self.done = True

    def stopped(self, seconds):
        """the worker was stopped from outside: inside one file, for longer
        than its own deadline."""
        r = self.res
        r.searched = self.searched_before
        where = self.files[self.at][0] if 0 <= self.at < len(self.files) else "the first file"
        r.stopped = (f"the pattern ran past {seconds:.0f} s in or after {where} and was stopped, with "
                     f"{r.searched:,} files searched: a regex that backtracks (nested repeats like (a+)+ or "
                     f"(\\w+\\s?)+$) can take hours on one line; simplify it, or use literal=true")


def grep_store(store, reader, rx, scope, context, limit, deadline_s=None, budget=None):
    """every line of every text file in scope that `rx` matches: the first
    `limit` with context (at most MAX_PER_FILE per file, within `budget`
    characters), all counted. patterns match within one line. this runs the
    worker in the calling thread; grep_isolated runs it in a child process,
    which a pattern that backtracks cannot hold up."""
    budget = REPLY_BUDGET_CHARS if budget is None else budget
    deadline_s = setting("REPO_GREP_DEADLINE_S") if deadline_s is None else deadline_s
    res, job, _ = _grep_plan(store, rx, scope, context, limit, deadline_s, budget)
    collect = _GrepCollector(res, job)
    grepworker._grep_worker(job, lambda oid, where: reader.blob(oid), collect)
    return res


def _grep_here(store, rx, scope, context, limit, deadline_s, budget):
    with store.open() as reader:
        return grep_store(store, reader, rx, scope, context, limit, deadline_s, budget)


async def grep_isolated(store, rx, scope, context, limit, deadline_s=None, budget=None):
    """grep_store in a child python process, killed GREP_KILL_GRACE_S after
    its deadline: a regex that backtracks costs its own call and process,
    never the server's event loop. what it found before a kill is kept and
    the stop is named. without a child process (no interpreter to start)
    the grep runs in a thread, and a note says so."""
    deadline_s = deadline("REPO_GREP_DEADLINE_S", 3) if deadline_s is None else deadline_s
    budget = REPLY_BUDGET_CHARS if budget is None else budget
    res, job, zips = await asyncio.to_thread(_grep_plan, store, rx, scope, context, limit, deadline_s, budget)
    if not job["files"]:
        return res
    try:
        if not sys.executable:
            raise OSError("sys.executable is empty")
        payload = json.dumps({**job, "zips": zips}).encode()
        try:
            # tied to the server's life like every child of weltsuche: an
            # orphan on a backtracking pattern would run on for hours
            tie = proc_mod.child_options()
        except OSError as e:
            # untied it still ends: at its own deadline between files, or by
            # the kill below while the server runs
            log.warning("repo: the grep worker is not tied to the server's life (%s)", e)
            tie = {}
        proc = await asyncio.create_subprocess_exec(sys.executable, "-I", grepworker.__file__,
                                                    stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                                                    stderr=asyncio.subprocess.PIPE, limit=16 << 20,
                                                    # no console window when the server runs without one
                                                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), **tie)
    except (OSError, NotImplementedError, ValueError, TypeError) as e:
        log.warning("repo: no child process for grep (%s); grepping in a thread", e)
        res = await asyncio.to_thread(_grep_here, store, rx, scope, context, limit, deadline_s, budget)
        res.note = (f"grep ran inside the server (no child process: {type(e).__name__}: {e}); a pattern that "
                    f"backtracks would hold every other call up")
        return res
    collect, err = _GrepCollector(res, job), bytearray()

    async def drain_stderr():
        while chunk := await proc.stderr.read(65536):
            err.extend(chunk[:max(0, 65536 - len(err))])

    drain = asyncio.create_task(drain_stderr())
    try:
        async with asyncio.timeout(deadline_s + GREP_KILL_GRACE_S):
            proc.stdin.write(payload)
            await proc.stdin.drain()
            proc.stdin.close()
            while line := await proc.stdout.readline():
                try:
                    collect(json.loads(line))
                except (ValueError, TypeError, IndexError, KeyError) as e:
                    log.warning("repo: grep worker line unreadable (%s): %r", e, line[:200])
                    break
            await proc.wait()
    except TimeoutError:
        collect.stopped(deadline_s + GREP_KILL_GRACE_S)
    except (BrokenPipeError, ConnectionResetError) as e:
        log.warning("repo: grep worker closed its pipe (%s)", e)
    finally:
        if proc.returncode is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass  # it ended by itself in the meantime
            try:
                async with asyncio.timeout(5):
                    await proc.wait()
            except TimeoutError:
                log.warning("repo: the grep worker (pid %s) did not end within 5 s of being killed", proc.pid)
        # its last words (a traceback) arrive before the pipe closes
        _, pending = await asyncio.wait({drain}, timeout=2)
        for task in pending:
            task.cancel()
    if not collect.done and not res.stopped:
        last = (err.decode("utf-8", "replace").strip().splitlines() or ["no message"])[-1][:300]
        res.stopped = f"grep's worker process failed (exit {proc.returncode}): {last}"
    return res


def _grepapp_page(d, scope, matches, limit, context):
    """the matches of one grep.app answer into `matches`; (its files, the
    count of files that match, the matching lines its snippets mark in
    scope). a snippet is a table of numbered lines with
    the matches marked, and its unmarked neighbours are the context. an
    answer of another shape raises (the caller names it): a json list there
    was an internal error (2026-11-24)."""
    files, total, marks = d["hits"]["hits"] or [], int(d["hits"].get("total") or 0), 0
    for h in files:
        path = str(h.get("path") or "")
        if not scope(path):
            continue
        rows = []
        for tr in HTMLParser(str((h.get("content") or {}).get("snippet") or "")).css("tr"):
            pre, number = tr.css_first("pre"), tr.attributes.get("data-line") or ""
            if pre is not None and number.isdigit():
                # selectolax reads a raw \r as \n and only &#13; as \r: a strip of
                # \r alone left the lines of a crlf file ending in \n (2026-11-28)
                rows.append((int(number), pre.text(separator="").rstrip("\r\n"), tr.css_first("mark") is not None))
        marks += sum(1 for _, _, marked in rows if marked)
        for i, (n, text, marked) in enumerate(rows):
            if marked and len(matches) < limit:
                matches.append(RepoMatch(
                    path=path, line=n, text=grepworker.cut(text, LINE_CLIP),
                    before=[grepworker.cut(t, CONTEXT_CLIP)
                            for m, t, _ in rows[max(0, i - context):i] if n - context <= m < n],
                    after=[grepworker.cut(t, CONTEXT_CLIP)
                           for m, t, _ in rows[i + 1:i + 1 + context] if n < m <= n + context]))
    return files, total, marks


async def grepapp(rt, src, pattern, case_sensitive, literal, prefix, scope, limit, context):
    """(matches, matching lines in the files read, files matching, notes)
    from grep.app's index of a github
    repository's default branch: the way to grep a repository too big to
    fetch whole. a page holds ten files; three pages are read."""
    params = {"q": pattern, "f.repo": src.path, **({} if literal else {"regexp": "true"}),
              **({"case": "true"} if case_sensitive else {}), **({"f.path": prefix.rstrip("/") + "/"} if prefix else {})}
    matches, total, seen, lines = [], 0, 0, 0
    notes = ["searched grep.app's index of the default branch (it may lag the repository by days)"]
    for page in (1, 2, 3):
        query = "&".join(f"{k}={quote(str(v), safe='')}" for k, v in {**params, "page": page}.items())
        try:
            d = await _json_get(rt, f"https://grep.app/api/search?{query}", bucket="repo:grep.app", gap=GREPAPP_GAP_S,
                                what="grep.app")
        except (_Failed, *_NET_ERRORS) as e:
            notes.append(f"grep.app page {page}: {_why(e)}")
            break
        try:
            files, total, marks = _grepapp_page(d, scope, matches, limit, context)
        except Exception as e:  # noqa: BLE001 - an answer of another shape is a note, not an internal error
            notes.append(f"grep.app page {page} answered in a shape this reader does not know "
                         f"({type(e).__name__}: {str(e)[:120]})")
            break
        seen, lines = seen + len(files), lines + marks
        if len(files) < 10 or len(matches) >= limit:
            break
    notes.append(f"grep.app: {total:,} files match, {seen} of them read (ten per page), with {lines:,} matching lines")
    return matches, lines, total, notes
