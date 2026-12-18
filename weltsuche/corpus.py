"""A bounded index of public pages and reusable indexes from their publishers."""

import asyncio
import hashlib
import json
import logging
import math
import os
import platform
import re
import subprocess
import sys
import sysconfig
import time
import unicodedata
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urljoin, urlsplit

from . import fetch, net, state
from .models import EngineStatus, Hit

log = logging.getLogger("weltsuche.corpus")
FILES = {"sphinx": "searchindex.js", "mkdocs": "search/search_index.json"}
DAY = 86400
MAX_BYTES = 12_000_000
MAX_PAGES = 4000
LOOKUP_TIMEOUT = object()
WORKER = Path(__file__).with_name("turso_pages.mjs")
DRIVER = WORKER.parent.parent / "node_modules" / "@tursodatabase" / "database" / "package.json"
TEXT_CHARS = 32_000
# writes waiting behind the node worker; a fetch never waits for them
# 8 dropped pages for good in a burst of reads (a write takes about 0.18 s)
MAX_QUEUED_WRITES = 64
CLOSE_GRACE_S = 8.0
# Plain public paths only. No encoded delimiters, userinfo, queries, or
# high-entropy path segments such as opaque share links.
_DIRECTORY = re.compile(r"https://(?:[a-z0-9][a-z0-9-]*\.)+[a-z]{2,}/(?:[\w.-]+/)*", re.ASCII)
_PATH = re.compile(r"[\w./~-]*", re.ASCII)
_OPAQUE = re.compile(r"[a-zA-Z0-9_-]{32,}")


def source_faults(config):
    for key in ("LOCAL_INDEX_MB", "LOCAL_INDEX_DAYS"):
        value = getattr(config, key)
        if type(value) is not int or not 1 <= value <= 4096:
            yield f"{key} must be a whole number between 1 and 4096"
    for root, (kind, lang, words) in config.LOCAL_SOURCES.items():
        if (not _DIRECTORY.fullmatch(root) or not valid_path(root)
                or urlsplit(root).hostname.endswith((".localhost", ".local", ".internal", ".onion"))):
            yield "LOCAL_SOURCES requires a public https directory ending in /"
        if kind not in (*FILES, "pages") or not re.fullmatch("[a-z]{2,3}", lang):
            yield "LOCAL_SOURCES takes sphinx, mkdocs or pages and a lowercase language code"
        if any(not re.fullmatch(r"\w+", word) for word in words):
            yield "LOCAL_SOURCES keywords must be single words"


def _node():
    """node from an absolute PATH entry, never from the working folder."""
    # shutil.which on windows tries the working folder first, so a planted node.cmd there ran
    name = "node.exe" if os.name == "nt" else "node"
    for entry in os.environ.get("PATH", "").split(os.pathsep):
        if entry and os.path.isabs(entry):
            candidate = os.path.join(entry, name)
            if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
                return candidate
    return None


def _target():
    """the napi target the driver's index.js loads on this machine, such as win32-x64-msvc."""
    machine = platform.machine().lower()
    if not machine and sys.platform == "win32":
        # some stdio clients omit PROCESSOR_ARCHITECTURE
        machine = sysconfig.get_platform().removeprefix("win-").lower()
    arch = {"amd64": "x64", "x86_64": "x64", "aarch64": "arm64"}.get(machine, machine)
    if sys.platform == "win32":
        return f"win32-{arch}-msvc"
    if sys.platform.startswith("linux"):
        return f"linux-{arch}-" + ("gnu" if platform.libc_ver()[0] == "glibc" else "musl")
    return f"{sys.platform}-{arch}"


def _driver_fault(config):
    if not config.LOCAL_SOURCES:
        return "LOCAL_SOURCES is empty"
    if not (DRIVER.is_file() and WORKER.is_file()):
        return "optional Turso driver not installed"
    # npm skips the optional native package on a platform the lockfile does not list
    target = _target()
    native = f"turso.{target}.node"
    if not any(p.is_file() for p in (DRIVER.parent / native, DRIVER.parent.parent / f"database-{target}" / native)):
        return f"optional Turso driver has no native binding for {target}"
    return ""


class WorkerError(subprocess.SubprocessError):
    """the reason the node worker gave, without paths, urls, quoted values or query words."""


def _reason(stderr, path, hidden):
    text = stderr.decode("utf-8", "replace")
    for name in {str(path), path.as_posix()}:
        text = text.replace(name, path.name)
    text = re.sub(r"https?://\S+", "<url>", text)
    text = re.sub(r"\"[^\"]*\"|'[^']*'", '"..."', text)
    for word in filter(None, hidden):
        # whole words only: a one-letter query word garbled every reason it hid inside
        text = re.sub(rf"(?<!\w){re.escape(word)}(?!\w)", "...", text, flags=re.IGNORECASE)
    return " ".join(text.split())[:200] or "no reason given"


def _why(exc):
    return f"worker: {exc}" if isinstance(exc, WorkerError) else type(exc).__name__


def valid_path(url):
    try:
        path = urlsplit(url).path
    except ValueError:
        return False
    return (len(url) <= 1024 and not any(c in url for c in "?#\r\n\t")
            and _PATH.fullmatch(path) and not _OPAQUE.search(path)
            and not {"..", "."}.intersection(path.split("/")) and "//" not in path
            and not fetch._holds_secret(url))


def _eligible(url, roots, filetype):
    from .search import _of_type
    return any(url.startswith(root) for root in roots) and valid_path(url) and (not filetype or _of_type(url, filetype))


def words_of(text):
    return list(dict.fromkeys(re.findall(r"[^\W_]+", text.casefold())))[:16]


def _fold(text):
    if text.isascii():
        return text.lower()
    # Strip Latin accents only. For example, Japanese か and が must stay distinct.
    letters = unicodedata.normalize("NFC", text.casefold())
    return re.sub(r"[À-žḀ-ỿ]", lambda m: unicodedata.normalize("NFD", m[0])[0], letters)


def _excerpt(text, words):
    folded = _fold(text)
    index = min((pos for w in words if (pos := folded.find(w)) >= 0), default=0)
    if index and len(folded) != len(text):
        # A case-folded ß occupies two characters. Find the original offset.
        lo, hi = 0, len(text)
        while hi - lo > 32:
            mid = (lo + hi) // 2
            if len(_fold(text[:mid])) < index:
                lo = mid
            else:
                hi = mid
        index = lo
    start = max(0, index - 100)
    return text[start:start + 400]


def _digest(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@dataclass
class Snapshot:
    data: object
    stamp: float
    digest: str
    etag: str
    modified: str


class _QueuedPage:
    def __init__(self, page, stamp=None):
        self.url = page.url
        self.title = page.title[:300]
        self.text = page.text[:TEXT_CHARS]
        self.stamp = time.time() if stamp is None else stamp


def _parse(kind, text, stamp, etag, modified, root):
    from .sitesearch.indexes import _parse_index, sphinx_references
    data = _parse_index(kind, text)
    if kind == "sphinx":
        names = data["docnames"]

        def usable_reference(doc):
            return (type(doc) is int and 0 <= doc < len(names) and isinstance(names[doc], str)
                    and names[doc] and valid_path(root + names[doc] + ".html"))

        if not isinstance(names, list) or not any(map(usable_reference, sphinx_references(data))):
            raise ValueError("no searchable document references")
    else:
        # urljoin can reject a single malformed location after a successful JSON parse.
        usable = []
        for doc in data:
            try:
                url = urljoin(root, doc.url).partition("#")[0]
            except ValueError:
                continue
            if (re.search(r"[^\W_]", doc.title) or re.search(r"[^\W_]", doc.text)) and url.startswith(root) and valid_path(url):
                usable.append(doc)
        if not usable:
            raise ValueError("no usable document locations")
        data = usable
    return Snapshot(data, stamp, _digest(text), etag, modified)


def _cached(record, url, lang, kind, ttl):
    if not isinstance(record, dict) or record.get("url") != url or record.get("lang") != lang:
        return None
    stamp, text = record.get("stamp"), record.get("text")
    now = time.time()
    if type(stamp) not in (int, float) or not 0 <= stamp <= now or now - stamp > ttl:
        return None
    if not isinstance(text, str) or len(text) > MAX_BYTES or _digest(text) != record.get("sha256"):
        return None
    return _parse(kind, text, stamp, record.get("etag"), record.get("modified"), url.removesuffix(FILES[kind]))


def _label(lang, snapshot, issue=""):
    age = int(time.time() - snapshot.stamp) // DAY
    return f"{lang}, checked {age}d ago" + (", stale" if age else "") + (f", {issue}" if issue else "")


def _headers(snapshot):
    headers = {}
    if snapshot:
        for name, value in (("If-None-Match", snapshot.etag), ("If-Modified-Since", snapshot.modified)):
            if isinstance(value, str) and re.fullmatch(r"[ -~]{1,512}", value):
                headers[name] = value
    return headers


@asynccontextmanager
async def _refresh_lock(path, cache):
    if not state.own_child(path.parent, str(path) + ".lock"):
        raise ValueError("unexpected publisher lock location")
    lock = state.file_lock(path)
    acquired = asyncio.get_running_loop().run_in_executor(None, lock.__enter__)
    pending = acquired

    async def put(key, value):
        nonlocal pending
        pending = cache.start_put(key, value)
        try:
            return await asyncio.shield(pending)
        except asyncio.CancelledError as exc:
            if exc.args == (LOOKUP_TIMEOUT,):
                # Use the fallback grace to publish the new copy. A second cancel ends only the wait.
                await asyncio.wait({pending})
            raise

    def release(task):
        if task is not acquired and not task.cancelled():
            task.exception()
        if not acquired.cancelled() and acquired.exception() is None:
            lock.__exit__(None, None, None)

    try:
        await asyncio.shield(acquired)
        yield put
    finally:
        # Neither the lookup deadline nor a second cancellation stops a worker thread.
        if pending.done():
            release(pending)
        else:
            pending.add_done_callback(release)


async def _finish_write(write):
    # a cancelled thread keeps writing. hold the lock until its replacement is complete.
    job = asyncio.create_task(write)
    try:
        return await asyncio.shield(job)
    except asyncio.CancelledError:
        await asyncio.gather(job, return_exceptions=True)
        raise


class Corpus:
    def __init__(self, directory, config, cache, http):
        self.path = directory.absolute() / "public-pages-turso-v1.db"
        # the status note names the real cause: no driver, no binding for this platform or no node
        self.node, self.fault = None, _driver_fault(config)
        if not self.fault:
            self.node = _node()
            self.fault = "" if self.node else "Node.js not found on PATH"
        self.config, self.cache, self.http = config, cache, http
        self.sources = config.LOCAL_SOURCES
        self.ttl = config.LOCAL_INDEX_DAYS * DAY
        self._snapshots = {}
        self._locks = {}
        self._writer = asyncio.Lock()
        self._slots = asyncio.Semaphore(3)
        self._pending = {}
        self._drainer = None

    async def remember(self, page, lang, *, stamp=None):
        """Only direct, complete, ordinary page reads on configured roots. Returns at once."""
        if (not self.node or page.error or page.partial or page.status != 200 or not page.text[:TEXT_CHARS].strip()
                or page.via not in ("", page.url) or not page.content_type.lower().startswith(("text/html", "text/plain"))
                or not any(page.url.startswith(root) for root in self.sources) or not valid_path(page.url)):
            return
        # a fetch waited for every node write (about 0.18 s, one at a time): the write goes on in the background
        if page.url not in self._pending and len(self._pending) >= MAX_QUEUED_WRITES:
            log.warning("public pages: write dropped for %s (backlog full)", page.url)
            return
        # a slow cache write may put an older read behind a newer one.
        now = time.time()
        stamp = now if stamp is None else stamp
        pending = self._pending.get(page.url)
        # a nan stamp failed every comparison, replaced a newer queued read and then broke the worker's json
        if not -math.inf < stamp <= now or (pending and stamp < pending[0].stamp <= now):
            return
        self._pending[page.url] = (_QueuedPage(page, stamp), lang or "")
        if self._drainer is None or self._drainer.done():
            self._drainer = asyncio.create_task(self._drain())

    async def _drain(self):
        while self._pending:
            async with self._writer:
                url = next(iter(self._pending))
                page, lang = self._pending.pop(url)
                # an uncaught type ended as "task exception was never retrieved"; each failure is logged, the queue goes on
                failure, = await asyncio.gather(_finish_write(asyncio.to_thread(self._write, page, lang)),
                                                return_exceptions=True)
            if isinstance(failure, Exception):
                log.warning("public pages: write skipped for %s (%s)", urlsplit(url).hostname, _why(failure))

    async def close(self):
        """Let queued writes finish for a while, then drop the rest."""
        drainer = self._drainer
        # a task of an earlier event loop cannot be awaited on this one
        if drainer is None or drainer.done() or drainer.get_loop() is not asyncio.get_running_loop():
            return
        _, late = await asyncio.wait({drainer}, timeout=CLOSE_GRACE_S)
        if late:
            # a write in progress still completes (_finish_write); only the pages behind it are lost
            drainer.cancel()
            await asyncio.gather(drainer, return_exceptions=True)
            log.warning("public pages: %d queued writes dropped at close", len(self._pending))
            self._pending.clear()

    def _turso(self, **args):
        # The worker receives document contents only on stdin. No shell, inherited
        # NODE_OPTIONS, secrets, or dynamic download at runtime.
        env = {k: v for k, v in os.environ.items() if k.upper() in ("SYSTEMROOT", "WINDIR", "TMP", "TEMP", "PATH")}
        # All clients share the same WAL. Keep the lock in the worker thread
        # until Node exits, including when a caller has already cancelled.
        for suffix in ("", ".lock", "-wal", "-shm"):
            if not state.own_child(self.path.parent, str(self.path) + suffix):
                raise ValueError("unexpected page index location")
        with state.file_lock(self.path):
            now = time.time()
            payload = json.dumps(dict(path=str(self.path), now=now, since=now - self.ttl, **args)).encode()
            result = subprocess.run([self.node, str(WORKER)], input=payload, capture_output=True,
                                    env=env, timeout=6, check=False,
                                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if result.returncode:
            # node can print paths and source excerpts to stderr before the worker even starts.
            if not result.stdout.startswith(b"error:"):
                raise WorkerError("worker failed without a diagnostic")
            hidden = [args["url"], args["title"]] if "url" in args else args.get("words", [])
            raise WorkerError(_reason(result.stdout[6:], self.path, hidden))
        return json.loads(result.stdout)

    def _write(self, page, lang):
        if not state.short_of_room(self.path, self.config.DISK_KEEP_FREE_MB, 2):
            self._turso(url=page.url, title=page.title, body=page.text, lang=lang, stamp=page.stamp,
                        heading=_fold(page.title), words=_fold(page.text),
                        maxPages=MAX_PAGES, bytes=self.config.LOCAL_INDEX_MB << 20)

    def _lookup(self, words, roots, limit, filetype):
        hits, issues = [], []
        available = False
        if self.node and self.path.exists():
            now = time.time()
            terms = [_fold(w) for w in words]
            try:
                # older databases may contain URLs that are no longer eligible.
                for offset in range(0, MAX_PAGES, limit):
                    rows = self._turso(words=terms, roots=roots, limit=limit, offset=offset, filetype=filetype)
                    available = True
                    for url, title, body, lang, stamp in rows:
                        if not _eligible(url, roots, filetype):
                            continue
                        note = f"indexed {int(max(0, now-stamp))//DAY}d ago {lang}".strip()
                        hits.append(Hit(url=url, title=title or url, snippet=f"[{note}] {_excerpt(body, terms)}",
                                        engines=["local"]))
                    if len(hits) >= limit or len(rows) < limit:
                        break
            except (OSError, ValueError, TypeError, subprocess.SubprocessError) as exc:
                issues.append(f"Turso index unavailable ({_why(exc)})")
        return hits[:limit], issues, available

    async def pages(self, words, roots, limit, filetype=""):
        async with self._writer:
            hits, issues, available = await asyncio.to_thread(self._lookup, words, roots, limit, filetype)
        note = "saved public pages" if hits else "no matching saved pages"
        notes = [note if available else "no usable page index", *issues]
        if self.fault:
            notes.append(self.fault)
        return hits, EngineStatus(engine="local", ok=available, count=len(hits), cached=available,
                                  note=", ".join(notes))

    async def _load(self, root, online):
        """One refresh per root. Revalidate after a day and label older copies."""
        kind, lang, _ = self.sources[root]
        url = root + FILES[kind]
        key = f"publisher-v1|{lang}|{kind}|{url}"
        old = self._snapshots.get(root)
        if old and 0 <= time.time() - old.stamp < DAY:
            return old, True, f"{lang}, checked 0d ago"
        if online:
            # another client may have refreshed the file while this one waited.
            path = self.path.parent / ("publisher-" + _digest(key)[:32])
            try:
                async with _refresh_lock(path, self.cache) as put:
                    return await self._snapshot(root, url, key, put)
            except state.LockTimeout:
                snapshot, cached, note = await self._snapshot(root, url, key)
                return snapshot, cached, note + ", refresh lock timed out"
        return await self._snapshot(root, url, key)

    async def _snapshot(self, root, url, key, put=None):
        kind, lang, _ = self.sources[root]
        record = await self.cache.get(key, self.ttl)
        try:
            old = await asyncio.to_thread(_cached, record, url, lang, kind, self.ttl)
        except (TypeError, ValueError, AttributeError, RecursionError):
            old = None
        if old:
            # a refresh cut by the lookup timeout leaves this parse to publisher's fallback
            self._keep(root, old)
        cached, issue = True, ""
        refresh = put is not None and (not old or time.time() - old.stamp >= DAY)
        if refresh:
            issue = await self.cache.get("failed|" + key, 60) or ""
        if refresh and not issue:
            try:
                headers = _headers(old)
                bucket = "fetch:" + urlsplit(root).hostname
                async with asyncio.timeout(min(10, self.config.SEARCH_ENGINE_DEADLINE_S)):
                    response = await self.http.get("docs-" + _digest(root)[:16], url, lang=lang, document=False,
                                                   extra_headers=headers, max_bytes=MAX_BYTES, check=False,
                                                   allow_redirects=False, pay_tolls=False, rotate=False,
                                                   warm=False, bucket=bucket)
                if old and headers and response.status_code == 304:
                    old.stamp = time.time()
                    record["stamp"] = old.stamp
                elif response.status_code == 200 and len(response.content) <= MAX_BYTES:
                    text = response.content.decode("utf-8")
                    old = await asyncio.to_thread(_parse, kind, text, time.time(), response.headers.get("etag"),
                                                  response.headers.get("last-modified"), root)
                    record = dict(url=url, lang=lang, stamp=old.stamp, text=text, sha256=old.digest,
                                  etag=old.etag, modified=old.modified)
                    cached = False
                else:
                    issue = f"HTTP {response.status_code}"
                    if response.status_code in (429, 503):
                        wait = net.retry_after_s(response.headers.get("retry-after"))
                        if wait or response.status_code == 429:
                            await self.http.breakers.open(bucket, wait or self.config.BREAKER_RATE_LIMIT_S, issue)
            except asyncio.CancelledError as exc:
                # discovery cancels a late refresh with this marker: the next client waits, publisher serves the copy
                if exc.args == (LOOKUP_TIMEOUT,):
                    await put("failed|" + key, "index lookup timed out")
                raise
            except Exception as exc:  # noqa: BLE001 - retain usable snapshots on network and parse failures
                issue = type(exc).__name__
            if issue:
                await put("failed|" + key, issue)
            else:
                # The parsed update is usable even if the caller times out during the write.
                self._keep(root, old)
                if await put(key, record) is False:
                    issue = "disk cache unavailable"
        if not old or not 0 <= time.time() - old.stamp <= self.ttl:
            return None, False, issue or "no saved index"
        self._keep(root, old)
        return old, cached, _label(lang, old, issue)

    def _keep(self, root, snapshot):
        self._snapshots[root] = snapshot
        while len(self._snapshots) > 3:
            del self._snapshots[next(iter(self._snapshots))]

    async def publisher(self, root, query, limit, online, filetype=""):
        name = "docs:" + root
        kind, lang, _ = self.sources[root]
        before = self._snapshots.get(root)
        try:
            async with AsyncExitStack() as held:
                # the one handler for the lookup timeout covers the slot wait too: a lookup queued there got 0 results.
                try:
                    await held.enter_async_context(self._slots)
                    async with self._locks.setdefault(root, asyncio.Lock()):
                        snapshot, cached, note = await self._load(root, online)
                except asyncio.CancelledError as exc:
                    if not online or exc.args != (LOOKUP_TIMEOUT,):
                        raise
                    # serve the saved copy without waiting for a slot, a lock or another client's refresh.
                    asyncio.current_task().uncancel()
                    old = self._snapshots.get(root)
                    # only a copy stored during this lookup: an older one in memory beat a fresher copy on
                    # disk when the timeout hit while that was being parsed (fix review 2026-12-17)
                    if old and old is not before and 0 <= time.time() - old.stamp <= self.ttl:
                        snapshot, cached, note = old, True, _label(lang, old)
                    else:
                        snapshot, cached, note = await self._load(root, False)
                    note += ", index lookup timed out"
                hits = []
                if snapshot:
                    from .sitesearch.indexes import docs_search, sphinx_search
                    lookup = sphinx_search if kind == "sphinx" else docs_search
                    seen = set()

                    def accept(url):
                        url = url.partition("#")[0]
                        if url in seen or not _eligible(url, (root,), filetype):
                            return False
                        seen.add(url)
                        return True

                    listed, _ = await asyncio.to_thread(lookup, snapshot.data, query, limit, root, accept=accept)
                    for row in listed:
                        url = row.url.partition("#")[0]
                        hits.append(Hit(url=url, title=row.title[:300], snippet=row.snippet, engines=[name]))
                return hits, EngineStatus(engine=name, ok=bool(snapshot), count=len(hits), cached=cached, note=note)
        except Exception as exc:  # noqa: BLE001 - a malformed publisher must not lose another one's results
            return [], EngineStatus(engine=name, ok=False, count=0, note=type(exc).__name__)
