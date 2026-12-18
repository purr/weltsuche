"""the server's first seconds, on the standard library alone.

claude code waits about 2 s for a plugin server's `tools/list` before turn
one; weltsuche takes 3 s to import on an idle machine and 20 to 30 s on a
busy one, so its tools came after the first search had gone elsewhere
(18 of 24 runs, 2026-12-09). `start()` runs before anything else is
imported: it answers `initialize`, `ping` and the list requests from the
tools.json the last start wrote, holds every other message, and
`Boot.handoff()` gives the held ones to the real server once it is built.
the real server is asked for its own answers right after it takes over,
and tools.json is rewritten whenever they differ, so a stale file costs one
start a `notifications/tools/list_changed`.
"""

import functools
import hashlib
import json
import logging
import os
import queue
import sys
import sysconfig
import threading
import time
import tomllib
from pathlib import Path

PACKAGE = Path(__file__).resolve().parent


def _checkout_version():
    # a --target install can sit next to another project's manifest and private data
    try:
        with (PACKAGE.parent / "pyproject.toml").open("rb") as f:
            project = tomllib.load(f).get("project")
    except (OSError, ValueError):
        return None
    if isinstance(project, dict) and project.get("name") == "weltsuche":
        version = project.get("version")
        if isinstance(version, str) and version:
            return version
    return None


_CHECKOUT_VERSION = _checkout_version()
DEFAULT_DATA = (PACKAGE.parent / "data" if _CHECKOUT_VERSION
                else Path.home() / ".local" / "share" / "weltsuche")

CACHE_FILE = "tools.json"
CACHE_VERSION = 1
# the requests answered from tools.json: the ones a client sends at connect, without a cursor
LISTS = ("tools/list", "prompts/list", "resources/list", "resources/templates/list")
# the id of a list request the real server is asked for tools.json; its answer goes to no client
PROBE = "weltsuche-boot:"
_POLL_S = 0.01
_ERROR_BROKEN_PIPE = 109

BOOT = None

log = logging.getLogger("weltsuche.boot")


@functools.cache
def package_version():
    # a checkout can be ahead of its editable install or have no distribution metadata yet
    if _CHECKOUT_VERSION:
        return _CHECKOUT_VERSION
    from importlib.metadata import version
    return version("weltsuche")


def client_id(mid):
    """keep string request ids, even the probe names themselves, out of the internal namespace."""
    return PROBE + mid if isinstance(mid, str) and mid.startswith(PROBE) else mid


def _cache_file(argv):
    # clients sharing one data directory can use different catalogs without evicting each other's copy
    return "tools.compact.json" if "--compact" in argv else CACHE_FILE


def command(argv):
    """the command of a weltsuche command line, past its options."""
    takes_value = {"--data", "--set"}
    skip = False
    for arg in argv:
        if skip:
            skip = False
        elif arg in takes_value:
            skip = True
        elif not arg.startswith("-"):
            return arg
    return ""


def _data_dir(argv):
    for i, arg in enumerate(argv):
        if arg == "--data" and i + 1 < len(argv):
            return Path(argv[i + 1])
        if arg.startswith("--data="):
            return Path(arg.partition("=")[2])
    return DEFAULT_DATA


def cache_key(argv, data_dir):
    """what the tool list depends on: the code (every file of the package by
    size and time), the installed packages, the command line and config.py."""
    h = hashlib.sha256(repr((CACHE_VERSION, package_version(), sys.version, argv)).encode())
    for root, dirs, files in os.walk(PACKAGE):
        dirs[:] = sorted(d for d in dirs if d != "__pycache__")
        for name in sorted(files):
            try:
                st = os.stat(os.path.join(root, name))
            except FileNotFoundError:
                continue  # removed since the walk listed it (an editor's temp file, a copy in progress) (review 2026-12-09)
            h.update(f"{os.path.relpath(os.path.join(root, name), PACKAGE)}|{st.st_size}|{st.st_mtime_ns}\n".encode())
    h.update(str(os.stat(sysconfig.get_paths()["purelib"]).st_mtime_ns).encode())
    try:
        h.update((data_dir / "config.py").read_bytes())
    except FileNotFoundError:
        h.update(b"no config")
    return h.hexdigest()


def _windows_peek():
    """bytes waiting on a stdin pipe, without a blocking read: -1 when the
    pipe is closed, None when stdin is no pipe (a file, a console)."""
    import ctypes  # stdlib; windows only, so not at the top
    import msvcrt
    from ctypes import wintypes
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    handle = wintypes.HANDLE(msvcrt.get_osfhandle(0))

    def peek():
        avail = wintypes.DWORD()
        if kernel32.PeekNamedPipe(handle, None, 0, None, ctypes.byref(avail), None):
            return avail.value
        return -1 if ctypes.get_last_error() == _ERROR_BROKEN_PIPE else None
    return peek


class Boot:
    """stdin and stdout of the server for its whole life: lines in through a
    reader thread, answered here until `handoff`, then passed on."""

    def __init__(self, argv, data_dir, cached=None, key=None, read=None, write=None, peek=None):
        """without a `key` (a server started without `start()`) tools.json is neither read nor written."""
        self.argv, self.data_dir, self.cached, self.key = argv, data_dir, cached, key
        self._cache_file = _cache_file(argv)
        self.started = time.monotonic()
        self.notes = []
        self.answered_at = None
        self._had_config = (data_dir / "config.py").is_file()
        self._read = read or (lambda n: os.read(0, n))
        self._write = write or self._write_fd
        self._peek = peek
        self._lock = threading.Lock()
        self._out = threading.Lock()
        self._held = []
        self._inbox = queue.Queue()
        self._handed = False
        # set once the server is built: a blocking read on the stdin pipe made a dll's load wait for the
        # client's next byte, holding the windows loader lock meanwhile (serve() in server.py, 2026-12-08)
        self.blocking = threading.Event()
        self._init_id = None
        self._init_answered = False
        self._captured = {}
        self._pending = {}
        self._versions = ([], "")

    # the client side

    def start_reader(self):
        threading.Thread(target=self._reader, name="weltsuche-stdin", daemon=True).start()

    def _read_some(self):
        while self._peek and not self.blocking.is_set():
            n = self._peek()
            if n is None:
                break
            if n < 0:
                return b""
            if n:
                return self._read(n)
            time.sleep(_POLL_S)
        return self._read(65536)

    def _reader(self):
        buf = b""
        try:
            while chunk := self._read_some():
                buf += chunk
                *lines, buf = buf.split(b"\n")
                for line in lines:
                    if line.strip():
                        self._take(line)
            if buf.strip():
                self._take(buf)
        finally:
            # a failed read still ends stdin for the server, else it waits on it forever (review 2026-12-09)
            self._take(None)

    def _take(self, line):
        with self._lock:
            if self._handed:
                self._inbox.put(line)
            elif line is None or not self._answered(line):
                self._held.append(line)

    def _answered(self, line):
        # an exception in _answer killed the reader thread, so no later line and no eof reached the server (review 2026-12-09)
        try:
            return self._answer(line)
        except (OSError, ValueError, LookupError, TypeError, AttributeError) as e:
            self.notes.append(f"boot: answering {line[:200]!r} failed ({e!r}); the server answers it")
            return False

    def _answer(self, line):
        """answers `line` from tools.json; false to hold it for the server."""
        try:
            msg = json.loads(line)
        except ValueError:
            return False  # the server answers it with its parse error
        if not isinstance(msg, dict) or "id" not in msg:
            return False  # a notification or a stray answer keeps its place in the order
        method, params = msg.get("method"), msg.get("params") or {}
        if not isinstance(params, dict) or not isinstance(method, (str, type(None))):
            # malformed: the server answers it with its error; a list as method broke the lookup below (review 2026-12-09)
            return False
        if method == "initialize":
            self._init_id = client_id(msg["id"])
            if not self.cached:
                return False
            result = dict(self.cached["initialize"])
            asked = params.get("protocolVersion")
            result["protocolVersion"] = asked if asked in self.cached["protocols"] else self.cached["latest"]
            self.send({"jsonrpc": "2.0", "id": msg["id"], "result": result})
            self._init_answered = True
            self.answered_at = time.monotonic()
            # the server sees the client's initialize too; its answer goes nowhere
            return False
        if method == "ping":
            self.send({"jsonrpc": "2.0", "id": msg["id"], "result": {}})
            return True
        if (self._init_answered and method in self.cached.get("lists", {})
                and not set(params) - {"_meta"}):
            self.send({"jsonrpc": "2.0", "id": msg["id"], "result": self.cached["lists"][method]})
            return True
        return False

    def send(self, msg):
        self.send_line(json.dumps(msg, ensure_ascii=False, separators=(",", ":")))

    def send_line(self, text):
        with self._out:
            self._write((text + "\n").encode("utf-8"))

    @staticmethod
    def _write_fd(data):
        while data:
            data = data[os.write(1, data):]

    # the server side

    def handoff(self, protocols, latest):
        """the held lines (None at the end once stdin closed) and the queue
        the rest arrives on; from here on every line goes to the server."""
        self._versions = (list(protocols), latest)
        with self._lock:
            self._handed = True
            held, self._held = self._held, []
        self.blocking.set()
        took = time.monotonic() - self.started
        for note in self.notes:
            log.info(note)
        if self.answered_at is not None:
            waiting = sum(h is not None for h in held) - 1  # the client's initialize, answered already
            log.info(f"boot: initialize and the tool list answered from {self._cache_file} after "
                              f"{self.answered_at - self.started:.2f}s; the server took over after {took:.1f}s "
                              f"with {waiting} messages held")
        else:
            log.info(f"boot: no usable {self._cache_file}; the server answered from the start, built after {took:.1f}s")
        return held, self._inbox

    def probes(self, init_id):
        """the list requests the server is asked right after the client's
        `initialize` (request `init_id`) has gone to it."""
        # an initialize that came after the handoff was never seen by _answer
        self._init_id = init_id
        if self.key is None:
            return []
        self._pending = {PROBE + m: m for m in LISTS}
        return [{"jsonrpc": "2.0", "id": mid, "method": m} for mid, m in self._pending.items()]

    def passes(self, mid, result):
        """whether the server's answer to request `mid` (None for its own
        requests and notifications) goes to the client; answers to the
        probes and to an initialize answered here are kept for tools.json
        instead. `result` is None for an error."""
        if mid is None:
            return True
        if mid == self._init_id:
            if result is not None:
                self._captured["initialize"] = result
            passes = not self._init_answered
        elif mid in self._pending:
            self._captured[self._pending.pop(mid)] = result
            passes = False
        else:
            return True
        if self.key is not None and "initialize" in self._captured and all(m in self._captured for m in LISTS):
            self._save()
        return passes

    def _save(self):
        init = dict(self._captured.pop("initialize"))
        init.pop("protocolVersion", None)
        lists = {m: r for m in LISTS if (r := self._captured.pop(m)) is not None}
        protocols, latest = self._versions
        fresh = {"version": CACHE_VERSION, "initialize": init, "lists": lists, "protocols": protocols, "latest": latest}
        old = dict(self.cached or {})
        old.pop("key", None)
        if old == fresh:
            return
        if self._init_answered:
            log.warning(f"boot: {self._cache_file} was stale, the client got the old tool list and a list_changed")
            if old.get("lists", {}).get("tools/list") != lists.get("tools/list"):
                self.send({"jsonrpc": "2.0", "method": "notifications/tools/list_changed"})
        # config.py, created by this start, is part of the next start's key
        key = self.key if self._had_config else cache_key(self.argv, self.data_dir)
        path = self.data_dir / self._cache_file
        tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
        try:
            tmp.write_text(json.dumps({**fresh, "key": key}, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, path)
        except OSError as e:
            # on windows the replace fails while another start reads tools.json; the tmp file stayed (review 2026-12-09)
            try:
                tmp.unlink(missing_ok=True)
            except OSError as gone:
                log.warning(f"boot: could not remove {tmp}: {gone}")
            log.warning(f"boot: could not write {path}: {e}; the next start builds before it answers")


def _load(path, key):
    """tools.json when it was written for this key, else None and why."""
    try:
        cached = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None, ""
    except (OSError, ValueError) as e:
        return None, f"boot: {path} unreadable ({e}); building first"
    if not isinstance(cached, dict) or cached.get("version") != CACHE_VERSION or cached.get("key") != key:
        return None, f"boot: {path} was written for other code or settings; building first"
    shape = {"initialize": dict, "lists": dict, "protocols": list, "latest": str}
    if not all(isinstance(cached.get(k), t) for k, t in shape.items()):
        # a damaged file made the reader thread raise on every start with this key (review 2026-12-09)
        return None, f"boot: {path} is damaged; building first, then writing it again"
    return cached, ""


def start(argv):
    """for `serve`: reads stdin from here on and answers what tools.json
    can answer. any other command is left alone."""
    global BOOT
    if command(argv) != "serve":
        return None
    data_dir = _data_dir(argv)
    key = cache_key(argv, data_dir)
    cached, note = _load(data_dir / _cache_file(argv), key)
    BOOT = Boot(argv, data_dir, cached, key, peek=_windows_peek() if os.name == "nt" else None)
    if note:
        BOOT.notes.append(note)
    BOOT.start_reader()
    return BOOT
