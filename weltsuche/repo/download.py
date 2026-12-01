"""getting a stored copy: one reused, the git fetch, the archive download,
a package, and the files of a big repository fetched by blob id."""

import asyncio
import logging
import secrets
import threading
import time
import weakref
from dataclasses import asdict, dataclass, field
from pathlib import Path

from curl_cffi.requests.exceptions import RequestException

from .. import net
from . import transport  # _send is called through the module, so a test can replace it in one place
from .archive import build_from_archive
from .facts import _s, resolve_package
from .gitproto import Refs, _ref_name, fetch_pack, ls_refs, resolve_ref
from .limits import (
    BIG_OBJECTS, GIT_BLOB_LIMIT, LISTING_RESERVE_S, MAX_BLOB_BYTES, MAX_DOWNLOAD_BYTES,
    MAX_FETCH_BLOB_BYTES, MAX_LISTING_BYTES, ON_DEMAND_MAX_FILES, PRUNE_EVERY_S, REFS_TTL_S, REUSE_S,
    WANTS_PER_FETCH, WORKER_STOP_WAIT_S, _left, deadline,
)
from .models import Commit, GitError, PackError, _Failed, _Slow, _TooBig, _TooBroad
from .pack import build_blob_zip, build_from_pack
from .source import _PACKAGES, archive_urls
from .store import _LAST_PRUNE, _Store, _age, _checked, _replace, _slug, _used, load_store, prune, publish
from .transport import _FileSink, _NET_ERRORS, _why

log = logging.getLogger("weltsuche.repo")


@dataclass
class _Got:
    store: _Store
    ref: str
    ref_kind: str
    url_path: str
    via: str
    cached: bool
    notes: list
    facts: dict = field(default_factory=dict)


def _root(rt):
    return Path(rt.data_dir) / "repos"


def _ago(seconds):
    seconds = int(seconds)
    return f"{seconds // 3600} h" if seconds >= 3600 else f"{seconds // 60} min" if seconds >= 60 else f"{seconds} s"


def _tmp(folder, suffix):
    return Path(folder) / f".{secrets.token_hex(6)}{suffix}.tmp"


def _unlink(*paths):
    for p in paths:
        try:
            Path(p).unlink()
        except FileNotFoundError:
            pass  # never made, or already moved into place
        except OSError as e:
            log.warning("repo: could not delete %s (%s); prune removes it later", p, e)


async def _in_thread(stop, fn, *args):
    """asyncio.to_thread for a step that holds the temp files its caller's
    finally deletes. a cancel (the call's deadline) sets `stop` and waits,
    shielded, up to WORKER_STOP_WAIT_S for the thread to let go of them:
    windows deletes no file a thread still has open or mapped, so a cut
    download left its pack and zip behind, and prune took the folder for
    busy (2026-11-25)."""
    task = asyncio.ensure_future(asyncio.to_thread(fn, *args))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        stop.set()
        await asyncio.wait({task}, timeout=WORKER_STOP_WAIT_S)
        # the outcome is no one's now; retrieved so asyncio logs no error
        task.add_done_callback(lambda t: t.cancelled() or t.exception())
        raise


async def _load(folder):
    return await asyncio.to_thread(load_store, folder)


def _reused(store, folder, why):
    _used(folder)
    return f"stored copy ({store.meta.get('via', '?')}); {why}"


async def _maybe_prune(rt):
    if time.time() - _LAST_PRUNE[0] < PRUNE_EVERY_S:
        return
    _LAST_PRUNE[0] = time.time()
    gone = await asyncio.to_thread(prune, _root(rt))
    if gone:
        log.info("repo: pruned %d stored copies", gone)


async def _refs(rt, src, fresh):
    key = f"repo-refs|v1|{src.label}"
    hit = None if fresh else await rt.cache.get(key, REFS_TTL_S)
    if hit is not None:
        return Refs(**hit)
    refs = await ls_refs(rt, src)
    await rt.cache.put(key, asdict(refs))
    return refs


def _folder(rt, src, ref):
    return _root(rt) / _slug(f"git|{src.label}|{ref}")


# event loop -> {folder: lock}; keyed by the loop itself, weakly: an id()
# of a loop that ended can come back for a new one, whose waits would then
# meet a lock bound to the dead loop (RuntimeError)
_LOCKS = weakref.WeakKeyDictionary()


def _lock(folder):
    """one download into `folder` at a time in this process: a model sends
    an overview and a grep of a new repository together, and the second
    must wait for the first download and reuse it, not download again and
    delete the zip the first is reading. per event loop: a lock belongs to
    the loop it first waited on."""
    locks = _LOCKS.setdefault(asyncio.get_running_loop(), {})
    key = str(folder)
    if key not in locks:
        locks[key] = asyncio.Lock()
    return locks[key]


async def get_store(rt, src, ref, fresh):
    """the stored copy of what `src` and `ref` name: reused while younger
    than REUSE_S, kept when the host says the ref has not moved, otherwise
    downloaded. _Failed naming every route that was tried."""
    notes = []
    if src.kind in _PACKAGES:
        return await _get_package(rt, src, ref, fresh, notes)
    if src.kind == "archive":
        key = f"archive|{src.archive_url}"
        folder = _root(rt) / _slug(key)
        async with _lock(folder):
            store = None if fresh else await _load(folder)
            if store is not None and _age(store) < REUSE_S:
                return _Got(store, "", "archive", "", _reused(store, folder, f"{_ago(_age(store))} old"), True, notes)
            store = await _download_archive(rt, src, folder, key, [src.archive_url], {"ref": "", "ref_kind": "archive"},
                                            notes)
        return _Got(store, "", "archive", "", store.meta.get("via", ""), False, notes)
    # spelled as resolve_ref stores it: refs/heads/x missed the stored copy
    # of x, and every call asked the host again
    asked = _ref_name(ref or src.ref or "")
    if not src.tail and not fresh:
        folder = _folder(rt, src, asked or "HEAD")
        store = await _load(folder)
        if store is not None and _age(store) < REUSE_S:
            return _Got(store, store.meta.get("ref", asked), store.meta.get("ref_kind", ""), src.file,
                        _reused(store, folder, f"{_ago(_age(store))} old, fresh=true downloads it again"), True, notes)
    try:
        refs = await _refs(rt, src, fresh)
    except (GitError, *_NET_ERRORS) as e:
        return await _archive_instead(rt, src, asked, fresh, notes, f"git: {_why(e)}")
    if refs.skipped:
        notes.append(f"{refs.skipped:,} refs the server named with ids that are not 40 hex digits were left out")
    name, sha, kind, url_path = resolve_ref(refs, src, ref)
    # the default branch is stored under HEAD however it was asked for, so
    # an overview and a file link of the same branch share one copy
    folder = _folder(rt, src, "HEAD" if kind == "default branch" else name)
    async with _lock(folder):
        store = await _load(folder)
        if store is not None and store.meta.get("sha") == sha and not fresh:
            await asyncio.to_thread(_checked, folder)
            return _Got(store, name, kind, url_path, _reused(store, folder, f"{name} has not moved since"), True, notes)
        if store is not None and store.meta.get("sha") != sha:
            notes.append(f"{name} moved from {str(store.meta.get('sha'))[:12]} to {sha[:12]} since the stored copy; "
                         f"downloaded again")
        store = await _download_git(rt, src, refs, name, sha, kind, folder, notes)
    return _Got(store, name, kind, url_path, store.meta.get("via", ""), False, notes)


async def _archive_instead(rt, src, asked, fresh, notes, why):
    """the host's archive when its git server could not be asked; a stored
    copy younger than REUSE_S answers instead (whether the ref moved cannot
    be asked)."""
    urls = archive_urls(src, asked, "")
    if not urls:
        raise _Failed(f"{src.label}: {why}")
    folder = _folder(rt, src, asked or "HEAD")
    async with _lock(folder):
        store = None if fresh else await _load(folder)
        if store is not None and _age(store) < REUSE_S:
            notes.append(f"{why}; the stored copy answers")
            return _Got(store, store.meta.get("ref", asked), store.meta.get("ref_kind", ""), src.file,
                        _reused(store, folder, f"{_ago(_age(store))} old"), True, notes)
        notes.append(f"{why}; read the host's archive instead")
        store = await _download_archive(rt, src, folder, f"git|{src.label}|{asked or 'HEAD'}", urls,
                                        {"ref": asked or "HEAD", "ref_kind": "archive"}, notes)
    return _Got(store, asked or "HEAD", "archive", src.file, store.meta.get("via", ""), False, notes)


async def _download_git(rt, src, refs, name, sha, kind, folder, notes):
    """one shallow fetch into a stored copy; a big repository as a listing
    (a tree-only fetch) whose files come by blob id when an action needs
    them; the host's archive when the git route fails."""
    await _maybe_prune(rt)
    folder.mkdir(parents=True, exist_ok=True)
    pack, zip_tmp, stop = _tmp(folder, ".pack"), _tmp(folder, ".zip"), threading.Event()
    meta = {"key": f"git|{src.label}|{name}", "label": src.label, "kind": src.kind, "ref": name, "ref_kind": kind,
            "sha": sha, "git": {"base": refs.base, "v2": refs.v2, "filter": refs.filter}, "notes": []}
    started = time.monotonic()
    try:
        try:
            # a host that can leave files out keeps time for a listing: a full
            # fetch that is too slow becomes a tree-only one, not a failure
            size, objects = await fetch_pack(rt, refs, [sha], pack, deepen=refs.shallow,
                                             filter_spec=f"blob:limit={GIT_BLOB_LIMIT}" if refs.filter else None,
                                             max_objects=BIG_OBJECTS if refs.filter else None,
                                             deadline_s=deadline("REPO_DOWNLOAD_DEADLINE_S",
                                                                 LISTING_RESERVE_S if refs.filter else 10))
            fields, more = await _in_thread(stop, build_from_pack, pack, sha, zip_tmp, False, stop)
            omitted = sum(1 for e in fields["files"] if e[3] == "o")
            if omitted:
                more.append(f"{omitted} files over {GIT_BLOB_LIMIT // 1_000_000} mb (or past the store's caps) were not "
                            f"downloaded (kind not-kept); read fetches one on its own")
            via = (f"git: shallow fetch of {sha[:12]} from {refs.base} ({objects:,} objects, {size / 1e6:.1f} mb, "
                   f"{time.monotonic() - started:.0f} s)")
            return await _in_thread(stop, publish, folder, fields, more, zip_tmp, {**meta, "via": via})
        except (_TooBig, _Slow) as e:
            if not refs.filter:
                if isinstance(e, _Slow):
                    raise  # the archive is tried below, with the time that is left
                raise _Failed(f"{src.label} is too big to download here ({e}), and its git server cannot leave "
                              f"files out of a fetch; read single files with fetch (raw urls) or search it with the "
                              f"code search engines") from None
            notes.append((f"a big repository ({e})" if isinstance(e, _TooBig) else f"the full download was too slow ({e})")
                         + ": listed by a tree-only fetch; files are fetched by blob id when an action needs them")
            _unlink(pack, zip_tmp)
            try:
                size, objects = await fetch_pack(rt, refs, [sha], pack, deepen=refs.shallow, filter_spec="blob:none",
                                                 cap=MAX_LISTING_BYTES,
                                                 deadline_s=deadline("REPO_DOWNLOAD_DEADLINE_S", 8))
            except _TooBig as again:
                raise _Failed(f"{src.label} is too big even to list: the tree-only fetch passed "
                              f"{MAX_LISTING_BYTES / 1e6:.0f} mb ({again})") from None
            fields, more = await _in_thread(stop, build_from_pack, pack, sha, zip_tmp, True, stop)
            via = (f"git: tree-only fetch of {sha[:12]} from {refs.base} ({objects:,} objects, {size / 1e6:.1f} mb); "
                   f"files are fetched by blob id when an action needs them")
            return await asyncio.to_thread(publish, folder, fields, more, None,
                                           {**meta, "via": via, "listing_only": True})
    except (GitError, PackError, TimeoutError, net.UnsafeUrl, net.Resting, OSError) as e:
        # OSError: curl's errors are OSErrors, and so is a full disk (it was
        # an internal error)
        _unlink(pack, zip_tmp)
        urls = archive_urls(src, name, sha)
        if not urls:
            raise _Failed(f"{src.label}: the git fetch failed: {_why(e)}") from None
        notes.append(f"the git fetch failed ({_why(e)}); read the host's archive instead")
        return await _download_archive(rt, src, folder, meta["key"], urls,
                                       {"ref": name, "ref_kind": kind, "sha_hint": sha}, notes)
    finally:
        stop.set()  # a reader thread past a timeout stops at its next check
        _unlink(pack, zip_tmp)


async def _download_archive(rt, src, folder, key, urls, extra, notes):
    """an archive (tar.* or zip) into a stored copy; every url that failed
    is named when none works."""
    await _maybe_prune(rt)
    folder.mkdir(parents=True, exist_ok=True)
    tried = []
    for url in urls:
        tmp, zip_tmp, stop = _tmp(folder, ".archive"), _tmp(folder, ".zip"), threading.Event()
        try:
            out = _FileSink(tmp)
        except OSError as e:
            raise _Failed(f"{src.label}: the download could not be stored ({type(e).__name__}: {e})") from None
        started = time.monotonic()
        try:
            try:
                r = await transport._send(rt, "GET", url, cap=MAX_DOWNLOAD_BYTES, sink=out, deadline_s=_left(8),
                                headers={"Accept": "application/octet-stream,application/gzip,application/zip,*/*"})
            finally:
                await out.close()
            ctype = (r.headers.get("content-type") or "").lower()
            if r.status != 200:
                said = " ".join(r.body[:300].decode("utf-8", "replace").split())
                tried.append(f"{url}: http {r.status}" + (f" ({said[:160]})" if said and "html" not in ctype else ""))
                continue
            if "text/html" in ctype:
                tried.append(f"{url}: an html page instead of an archive (a login or bot wall)")
                continue
            fields, more = await _in_thread(stop, build_from_archive, tmp, zip_tmp, stop)
            fields["sha"] = fields.get("sha") or extra.get("sha_hint", "")
            if fields["commit"] is None and fields["sha"]:
                fields["commit"] = Commit(sha=fields["sha"]).model_dump()
            meta = {"key": key, "label": src.label, "kind": src.kind, "git": None, "notes": [],
                    **{k: v for k, v in extra.items() if k != "sha_hint"},
                    "via": f"archive {url} ({out.size / 1e6:.1f} mb, {time.monotonic() - started:.0f} s)"}
            return await _in_thread(stop, publish, folder, fields, more, zip_tmp, meta)
        except (*_NET_ERRORS, PackError, OSError) as e:
            tried.append(f"{url}: {_why(e)}")
        finally:
            stop.set()
            _unlink(tmp, zip_tmp)
    raise _Failed(f"{src.label}: no archive could be read: " + "; ".join(tried) + "".join(f"; {n}" for n in notes))


async def _get_package(rt, src, ref, fresh, notes):
    want = (ref or src.version or "").strip()
    key = f"{src.kind}|{src.path}|{want or 'latest'}"
    folder = _root(rt) / _slug(key)
    async with _lock(folder):
        store = None if fresh else await _load(folder)
        if store is not None and _age(store) < REUSE_S:
            return _Got(store, store.meta.get("ref", want), "version", "", _reused(store, folder, f"{_ago(_age(store))} old"),
                        True, notes, facts=store.meta.get("facts") or {})
        try:
            url, version, facts = await resolve_package(rt, src, want)
        except (_Failed, *_NET_ERRORS) as e:
            raise _Failed(f"{src.label}: the registry could not be asked: {_why(e)}") from None
        except Exception as e:  # noqa: BLE001 - an answer of another shape is named, not an internal error
            raise _Failed(f"{src.label}: the registry answered in a shape this reader does not know "
                          f"({type(e).__name__}: {str(e)[:120]})") from None
        if not isinstance(url, str) or not url.startswith(("https://", "http://")):
            raise _Failed(f"{src.label}" + (f" {want}" if want else "") + ": the registry names no file to download"
                          + (f" (it named {str(url)[:80]!r})" if url else ""))
        version = str(version)
        facts = {"description": _s(facts.get("description")), "facts": [str(f) for f in facts.get("facts", [])],
                 "license": _s(facts.get("license"))}
        store = await _download_archive(rt, src, folder, key, [url],
                                        {"ref": version, "ref_kind": "version", "facts": facts}, notes)
    return _Got(store, version, "version", "", store.meta.get("via", ""), False, notes, facts=facts)


async def fill(rt, store, entries, notes, max_files=None):
    """fetch by blob id the files of `entries` the store does not hold (a
    big repository's, or one too big for the first fetch); returns the
    store with them. _TooBroad past `max_files` (ON_DEMAND_MAX_FILES)."""
    max_files = ON_DEMAND_MAX_FILES if max_files is None else max_files
    if not any(e.kind == "o" and e.oid and not store.has(e.oid) for e in entries):
        return store
    async with _lock(store.folder):
        # a parallel call may have fetched some of them meanwhile
        store = await _load(store.folder) or store
        need = list(dict.fromkeys(e.oid for e in entries if e.kind == "o" and e.oid and not store.has(e.oid)))
        if not need:
            return store
        git = store.meta.get("git") or {}
        if not git:
            notes.append(f"{len(need)} files were not kept from the archive (each over "
                         f"{MAX_BLOB_BYTES // 1_000_000} mb, or past the store's caps)")
            return store
        if not git.get("filter"):
            notes.append(f"{len(need)} files are not in the stored copy, and this host's git server cannot send single files")
            return store
        if len(need) > max_files:
            raise _TooBroad(len(need), max_files)
        refs, fetched = Refs(base=git["base"], v2=bool(git.get("v2"))), 0
        for i in range(0, len(need), WANTS_PER_FETCH):
            batch = need[i:i + WANTS_PER_FETCH]
            pack, zip_tmp, stop = _tmp(store.folder, ".pack"), _tmp(store.folder, ".zip"), threading.Event()
            try:
                size, _ = await fetch_pack(rt, refs, batch, pack, deepen=False, cap=MAX_DOWNLOAD_BYTES - fetched,
                                           deadline_s=deadline("REPO_DOWNLOAD_DEADLINE_S", 5))
                fetched += size
                _, dropped = await _in_thread(stop, build_blob_zip, pack, zip_tmp, stop)
                if dropped:
                    notes.append(f"{dropped} files over {MAX_FETCH_BLOB_BYTES // 1_000_000} mb are too big to read "
                                 f"here; their raw urls serve them")
                await _in_thread(stop, _replace, zip_tmp,
                                       store.folder / f"blobs-{int(time.time())}-{secrets.token_hex(3)}.zip")
            except _TooBig as e:
                notes.append(f"the files to fetch passed {MAX_DOWNLOAD_BYTES / 1e6:.0f} mb ({e}); the rest were not fetched")
                break
            except (GitError, PackError, RequestException, TimeoutError, net.UnsafeUrl, net.Resting, OSError) as e:
                notes.append(f"fetching {len(batch)} files by blob id failed: {_why(e)}")
                break
            finally:
                stop.set()  # a reader thread past a deadline stops at its next check
                _unlink(pack, zip_tmp)
        return await _load(store.folder) or store
