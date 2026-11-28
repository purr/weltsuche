"""`repo`: search inside a project without a login. one repository at one
ref (github, gitlab and its self-hosted kin, codeberg and other gitea or
forgejo hosts, gitee, sourcehut, bitbucket, gists, any host that serves git
over https), a plain .tar.gz / .zip url, or a published package (npm, pypi,
crates.io): its overview, tree, files by glob, one file with line numbers,
and grep with context.

how a repository is read (measured 2026-11-24):
- git's own protocol first: version 2 over https, the requests
  `git clone --depth 1` makes. ls-refs names the default branch and the
  commit of every branch and tag; one shallow fetch brings that commit's
  files as a pack. every forge serves this without a login and without an
  api budget, since every git client depends on it, while their archive
  downloads are walled: codeberg answers "please log in to download
  archives" (http 403), gitee's archive api wants a login (401), sourcehut
  puts archives behind a bot check (go-away, http 418). github's api allows
  60 anonymous requests an hour for the whole machine (14 were left when
  this was measured, other tools had spent the rest); git traffic is not
  counted against it. one shallow fetch of codeberg's forgejo: 14.5 mb,
  9,682 objects, 4 s.
- the pack is read here (objects, deltas, trees) into one zip of the file
  contents, each named by its git blob id, and an index of the paths.
  nothing from a repository is ever written under its own name: a path is a
  key, not a file system path, so `../` and absolute names lead nowhere, and
  a checkout's windows troubles (aux.c and con.h, names that differ only in
  case, `:` in a name, paths past 260 characters, the virus scanner opening
  90,000 small files one by one) never arise. links and submodules are
  listed, never followed.
- the host's archive (github's codeload tarball, gitlab's, bitbucket's)
  when the git route fails; a plain archive url and a package are read the
  same way.
- a big repository is not downloaded whole. the pack's header names its
  object count before any file arrives: past BIG_OBJECTS (torvalds/linux:
  103,033) or past MAX_DOWNLOAD_BYTES the fetch stops, and a tree-only
  fetch lists every path and blob id instead (3.1 mb and under a second for
  linux). an action then fetches by blob id only the files it needs: the
  readme, one file, a folder to grep. grep over the whole of such a
  repository goes to grep.app (github only), which indexes github's default
  branches.

every failure comes back in `error` with its reason; what was cut or left
out is said in `notes`. a stored copy answers for a day (REUSE_S) without
asking the host; after that the host is asked whether the ref moved.

what bounds the work (an attack pass, 2026-11-24): the whole call answers
within REPO_DEADLINE_S, and every download takes what is left of it. grep
runs in a child python process that is killed at its deadline: python's
re holds the gil, and (a+)+$ over 26 characters stopped the whole server
for 7 s from a worker thread. every pack, tar and zip is read through caps
on what it may inflate to and how many objects or members it may hold, so
a crafted one (a delta that copies 64 kb a thousand times, zeros declared
as ten bytes, a 200 mb pax header) is named and stopped instead of filling
memory. the regexes the overview runs over repository text are linear, and
globs are matched a name at a time, so no text can make them backtrack.
"""

import asyncio
import logging
import time

# the names this module's code reads; server.py takes repo and ACTIONS from
# here. the tests reach every other name through the submodule that owns it:
# a re-exported copy a test patched was one no module read (rp._send,
# rp.GREP_DEADLINE_S, review 2026-11-27)
from .actions import build_overview, overview_needs, read_file, tree_listing
from .download import fill, get_store
from .facts import host_facts
from .globs import _clean_path, matcher, split_globs
from .grep import compile_pattern, grep_isolated, grepapp
from .limits import (
    ACTIONS, FILES_DEFAULT, FILES_MAX, GIT_BLOB_LIMIT, GREP_DEFAULT, GREP_MAX, MAX_PATH_CHARS, MAX_PATTERN_CHARS,
    MAX_PER_FILE, MAX_REF_CHARS, MAX_URL_CHARS, READ_MAX_CHARS, REPLY_BUDGET_CHARS, REPO_DEADLINE_S, TREE_DEFAULT,
    TREE_MAX, _ENDS,
)
from .models import RepoReply, _Failed, _TooBroad
from .source import parse_source, web_file
from .store import _ext

log = logging.getLogger("weltsuche.repo")

# kinds a big repository's grep does not fetch: their contents are unknown
# until fetched, and these are never text
_BINARY_EXT = {
    ".png", ".jpg", ".jpeg", ".gif", ".bmp", ".ico", ".icns", ".webp", ".avif", ".tif", ".tiff", ".psd", ".pdf",
    ".zip", ".gz", ".tgz", ".bz2", ".xz", ".zst", ".7z", ".rar", ".jar", ".war", ".class", ".so", ".dll",
    ".dylib", ".exe", ".bin", ".o", ".a", ".lib", ".obj", ".pyc", ".whl", ".woff", ".woff2", ".ttf", ".otf",
    ".eot", ".mp3", ".mp4", ".m4a", ".wav", ".flac", ".ogg", ".webm", ".mov", ".avi", ".mkv", ".sqlite", ".db",
    ".npy", ".npz", ".pt", ".pth", ".onnx", ".h5", ".pkl", ".parquet", ".iso", ".img", ".dmg", ".deb", ".rpm",
    ".apk", ".msi", ".docx", ".xlsx", ".pptx", ".odt", ".ods", ".blend", ".fbx", ".glb", ".wasm", ".jks",
}


def _bounded(value, default, low, high):
    try:
        return max(low, min(int(value if value is not None else default), high))
    except (TypeError, ValueError, OverflowError):
        return default


def _arg(name, value):
    """a text argument as given, or None; a number becomes its digits.
    anything else is _Failed: a url given as a list raised AttributeError
    out of repo(), which must never raise (2026-11-24)."""
    if value is None or isinstance(value, str):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return str(value)
    raise _Failed(f"{name} must be text, not {type(value).__name__}")


async def repo(rt, url, action=None, path=None, pattern=None, ref=None, glob=None, max_results=None, context=2,
               offset=0, max_chars=None, line=None, case_sensitive=False, literal=False, fresh=False):
    """one action inside a repository, archive or package, as a RepoReply.
    `action`: overview (the default, or read when the url names a file and
    tree when it names a folder), tree, files (by glob), read (`path`, from
    `line` or character `offset`, up to `max_chars`), grep (`pattern`, a
    regex or with `literal` plain text, case-insensitive unless
    `case_sensitive`; `path` and `glob` narrow it, `context` lines around
    each match). `ref` a branch, tag or full commit id (a package's
    version); `fresh` downloads again. the call answers within
    REPO_DEADLINE_S. never raises: every failure comes back in `error`,
    named."""
    reply = RepoReply(action=action if isinstance(action, str) else "")
    try:
        url, action, path, pattern, ref = (_arg("url", url), _arg("action", action), _arg("path", path),
                                           _arg("pattern", pattern), _arg("ref", ref))
        if glob is not None and not isinstance(glob, (str, list, tuple)):
            raise _Failed(f"glob must be text or a list of globs, not {type(glob).__name__}")
        for name, value, cap in (("url", url, MAX_URL_CHARS), ("ref", ref, MAX_REF_CHARS), ("path", path, MAX_PATH_CHARS)):
            if value is not None and len(value) > cap:
                raise _Failed(f"{name} is {len(value):,} characters long, more than the {cap:,} a {name} can be")
        try:
            src = parse_source(url)
        except ValueError as e:
            return reply.model_copy(update={"error": f"not a repository: {e}"})
        # a url that names a path, without an action: read a file, list a
        # folder (decided once the listing says which it is)
        action = (action or "").strip().lower() or ("auto" if src.points_at else "overview")
        reply = reply.model_copy(update={"action": action, "repo": src.label, "url": src.web})
        if action not in ACTIONS and action != "auto":
            return reply.model_copy(update={"error": f"unknown action {action!r}: one of {', '.join(ACTIONS)}"})
        if action == "grep" and not (pattern or "").strip():
            return reply.model_copy(update={"error": "grep needs a pattern"})
        if action == "grep" and len(pattern) > MAX_PATTERN_CHARS:
            return reply.model_copy(update={"error": f"the pattern is longer than {MAX_PATTERN_CHARS:,} characters"})
        split_globs(glob)  # a glob that expands to too many patterns is named before anything is fetched
    except _Failed as e:
        return reply.model_copy(update={"error": str(e)})
    except Exception as e:  # the reply names the failure; the log keeps the traceback
        log.exception("repo: arguments %r", url)
        return reply.model_copy(update={"error": f"internal {type(e).__name__}: {e} (a weltsuche bug; the traceback "
                                                 f"is in weltsuche.log in the data folder)"})
    token = _ENDS.set(time.monotonic() + REPO_DEADLINE_S)
    try:
        async with asyncio.timeout(REPO_DEADLINE_S):
            return await _run(rt, src, reply, action, path, pattern, ref, glob, max_results, context, offset,
                              max_chars, line, case_sensitive, literal, fresh)
    except _Failed as e:
        return reply.model_copy(update={"error": str(e)})
    except TimeoutError:
        return reply.model_copy(update={"error": (
            f"not finished within {REPO_DEADLINE_S} s: a download or the search was slow. what finished is kept "
            f"(a stored copy or listing, files fetched so far) and the next call goes on from it; a download cut "
            f"short starts over. narrow with path or glob, or call again")})
    except Exception as e:  # the reply names the failure; the log keeps the traceback
        log.exception("repo: %s %s", action, url)
        return reply.model_copy(update={"error": f"internal {type(e).__name__}: {e} (a weltsuche bug; the traceback "
                                                 f"is in weltsuche.log in the data folder)"})
    finally:
        _ENDS.reset(token)


def _in_reader(store, fn, *args):
    with store.open() as reader:
        return fn(store, reader, *args)


async def _run(rt, src, reply, action, path, pattern, ref, glob, max_results, context, offset, max_chars, line,
               case_sensitive, literal, fresh):
    got = await get_store(rt, src, ref, fresh)
    store, notes = got.store, [*got.notes, *(n for n in got.store.meta.get("notes", []) if n)]
    sha = store.meta.get("sha", "")
    path = _clean_path(path if path is not None else got.url_path)
    line = _bounded(line, 0, 0, 10 ** 9) or src.line
    offset = _bounded(offset, 0, 0, 10 ** 12)
    if action == "auto":
        # a file link to a path the ref lacks is read, whose error names the
        # missing file and close names; as a listing it said "no folder"
        action = "read" if path in store.by_path or (path and src.points_at == "file") else "tree"
    reply = reply.model_copy(update={"ref": got.ref, "sha": sha, "via": got.via, "cached": got.cached, "action": action,
                                     "blob_url": web_file(src, sha, "{path}", "{line}") if sha else ""})
    if store.listing_only:
        notes.append("a big repository: the listing is complete; file sizes are unknown until a file is fetched")

    if action == "overview":
        facts = got.facts or await host_facts(rt, src)
        if facts.get("error"):
            notes.append(facts["error"])
        if store.listing_only:
            needs = overview_needs(store)  # a readme, a license, at most 12 manifests: never too broad
            store = await fill(rt, store, needs, notes, max_files=len(needs))
        ov = await asyncio.to_thread(_in_reader, store, build_overview, facts, notes)
        return reply.model_copy(update={"overview": ov, "total": ov.files, "notes": notes})

    if action in ("tree", "files"):
        default, high = (TREE_DEFAULT, TREE_MAX) if action == "tree" else (FILES_DEFAULT, FILES_MAX)
        limit = _bounded(max_results, default, 1, high)
        entries, total, cut = await asyncio.to_thread(tree_listing, store, path,
                                                      glob or ("**" if action == "files" else None), limit)
        if entries is None:
            what = (f"{path} is a file, not a folder (action read shows it)" if path in store.by_path
                    else f"no {'file or folder' if src.points_at == 'path' else 'folder'} {path!r} at this ref")
            return reply.model_copy(update={"error": what, "notes": notes})
        if not total:
            notes.append(f"no path under {path or '/'} matches {glob or '**'} ({len(store.entries):,} paths at this ref)")
        if total > len(entries):
            notes.append(f"{total:,} entries in scope, the first {len(entries):,} shown"
                         + ("" if glob or action == "files" else " (breadth first: whole upper levels before deeper ones)")
                         + (f", as many as fit the reply ({REPLY_BUDGET_CHARS:,} characters)" if cut else "")
                         + "; narrow with path or glob" + ("" if cut else ", or raise max_results"))
        return reply.model_copy(update={"tree": entries, "total": total, "notes": notes})

    if action == "read":
        if not path:
            return reply.model_copy(update={"error": "read needs a path (tree or files lists them)", "notes": notes})
        e = store.by_path.get(path)
        if e is not None and e.kind == "o" and not store.has(e.oid):
            store = await fill(rt, store, [e], notes, max_files=1)
        asked = _bounded(max_chars, rt.config.FETCH_MAX_CHARS, 200, 10 ** 9)
        max_chars = min(asked, READ_MAX_CHARS)
        if asked > max_chars:
            notes.append(f"max_chars is at most {READ_MAX_CHARS:,} per read (one reply); line= pages on")
        out, more, err = await asyncio.to_thread(_in_reader, store, read_file, src, sha, path, line, offset, max_chars)
        notes += more
        if err == "dir":
            entries, total, _ = await asyncio.to_thread(tree_listing, store, path, None, TREE_DEFAULT)
            notes.append(f"{path} is a folder: its listing instead (read takes a file)"
                         + (f"; {total:,} entries, the first {len(entries)} shown" if total > len(entries or []) else ""))
            return reply.model_copy(update={"action": "tree", "tree": entries or [], "total": total, "notes": notes})
        if err:
            return reply.model_copy(update={"error": err, "notes": notes})
        if out.truncated:
            notes.append(f"lines {out.start_line}-{out.end_line} of {out.lines_total}; "
                         + (f"line={out.next_line}" if out.next_line > out.end_line else f"offset={out.next_offset}")
                         + " reads on")
        return reply.model_copy(update={"file": out, "notes": notes})

    limit = _bounded(max_results, GREP_DEFAULT, 1, GREP_MAX)
    context = _bounded(context, 2, 0, 10)
    rx, note = compile_pattern(pattern, case_sensitive, literal)
    notes += [note] if note else []
    scope = matcher(path, glob)
    if store.listing_only:
        # in a thread: a big repository has a hundred thousand paths to test
        wanted = await asyncio.to_thread(lambda: [e for e in store.entries if e.kind == "o" and scope(e.path)
                                                  and _ext(e.path) not in _BINARY_EXT])
        try:
            store = await fill(rt, store, wanted, notes)
        except _TooBroad as e:
            # e.cap, the cap fill applied: this module's own copy of
            # ON_DEMAND_MAX_FILES named 3,000 when fill's was lowered (review 2026-11-27)
            if src.kind != "github":
                return reply.model_copy(update={"notes": notes, "error": (
                    f"{e.n:,} files in scope, more than the {e.cap:,} one grep of a big repository "
                    f"fetches; narrow with path (a folder) or glob")})
            notes.append(f"{e.n:,} files in scope, more than the {e.cap:,} one grep of a big repository "
                         f"fetches: searched through grep.app instead (path or glob narrows it to a local grep)")
            # total counts matching lines, as a local grep's does; grep.app
            # counts files, which went into total too (2026-11-25)
            matches, lines, files, more = await grepapp(rt, src, pattern, case_sensitive, literal or bool(note), path,
                                                        matcher(None, glob), limit, context)
            return reply.model_copy(update={"matches": matches, "total": lines, "matched_files": files,
                                            "notes": notes + more, "via": f"{got.via}; grep through grep.app"})
    res = await grep_isolated(store, rx, scope, context, limit)
    return reply.model_copy(update={"matches": res.matches, "total": res.total, "searched": res.searched,
                                    "matched_files": res.matched_files,
                                    "notes": notes + grep_notes(res, path, glob, pattern, case_sensitive)})


def grep_notes(res, path, glob, pattern, case_sensitive):
    """what a GrepResult's reply says beside its matches: what was skipped,
    cut or stopped, and why nothing was found."""
    notes = [res.note] if res.note else []
    notes += [f"{res.binary:,} binary files skipped"] if res.binary else []
    notes += [f"{res.not_kept:,} files in scope were not searched: not in the stored copy (over "
              f"{GIT_BLOB_LIMIT // 1_000_000} mb, or not fetched)"] if res.not_kept else []
    notes += [f"{res.capped_files} files have more than {MAX_PER_FILE} matching lines; the first {MAX_PER_FILE} "
              f"of each are shown"] if res.capped_files else []
    notes += [f"{res.total:,} matching lines, the first {len(res.matches)} shown"
              + (f" (as many as fit the reply, {REPLY_BUDGET_CHARS:,} characters; less context fits more)"
                 if res.over_budget else "")
              + "; narrow with path or glob" + ("" if res.over_budget else ", or raise max_results")] \
        if res.total > len(res.matches) else []
    notes += [res.stopped] if res.stopped else []
    notes += [f"{res.cross_line:,} files match only across a line break (the pattern has \\n, or \\s meets one); "
              f"grep shows matches within one line"] if res.cross_line else []
    if not res.searched:
        # a grep stopped in its first file searched none, and that says so
        # above: "no text file in scope" was false (live, 2026-11-24)
        if not res.stopped:
            notes.append("no text file in scope" + (f" (path {path!r}, glob {glob!r})" if path or glob else ""))
    elif not res.total:
        notes.append(f"no line matches {pattern!r} in the {res.searched:,} text files searched"
                     + ("" if case_sensitive else " (case-insensitive)"))
    return notes
