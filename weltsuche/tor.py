"""tor, the way to onion services (onion.py). config.py's TOR picks the tor:

- {} (the default): weltsuche's own. on first use it downloads the official
  tor expert bundle (BUNDLE_VERSION, 19 to 34 mb by platform) from
  dist.torproject.org, checks its sha256 against BUNDLES, unpacks it into
  tor/ in the data directory and records what it did in tor/bundle.json.
  nothing to install.
- {"command": [".../tor.exe", ...]}: a tor program of the caller's.
- {"socks": "127.0.0.1:9150"}: a tor already running (tor browser's),
  started by its owner. weltsuche cannot see its bootstrap, and its port may
  take clear-web hosts, which onion.py never asks it for.

a tor weltsuche starts is its child and opens no console window. it ends
with weltsuche twice over: the system ends it (proc.child_options: the job
object on windows, PR_SET_PDEATHSIG on linux), and tor itself exits within
OWNER_CHECK_S once weltsuche's process is gone (__OwningControllerProcess).
on macos, where proc.py has no tie, that check is the only one. it reads no
torrc of anyone's, keeps its state in tor/data in the data directory (where
it caches the network's directory between starts) and listens on a free port
of 127.0.0.1 that takes onion services only (OnionTrafficOnly: tor itself
refuses any other host, so no clear-web request can leave through an exit
relay). it stops after IDLE_S without use and in `close`.

curl_cffi speaks socks5h to it: the host name goes to tor as a name and is
never looked up on this machine, so no .onion name reaches a dns resolver.
"""

import asyncio
import collections
import hashlib
import ipaddress
import logging
import os
import platform
import re
import shlex
import shutil
import socket
import subprocess
import sys
import tarfile
import time
from contextlib import asynccontextmanager
from pathlib import Path

from curl_cffi.requests import AsyncSession
from curl_cffi.requests.exceptions import RequestException

from . import net, proc, state

log = logging.getLogger("weltsuche.tor")

# the tor expert bundle weltsuche downloads, and the sha256 of its archive
# per platform. the hashes are copied from the release's
# sha256sums-signed-build.txt, whose signature (.asc) gpg verified against the
# tor browser developers' key EF6E286DDA85EA2A4BA7DE684E2C6E8793298290
# (signing subkey 022DA248432D2A0E0F54E65E316C1FACD62D07D9) on 2026-11-25. a
# new version: replace the version and every hash the same way
BUNDLE_VERSION = "16.0.3"
BUNDLES = {
    ("windows", "x86_64"): ("windows-x86_64", "b70cabe2b93b5b1fd144466e42afaabe7a1a470228912657b3b5776e9cb7a9f1"),
    ("linux", "x86_64"): ("linux-x86_64", "a3fae0d3c263b81ba09e3446bd2af92bc9f8f6edf5bd8f16ab666c6140dc29f7"),
    ("linux", "aarch64"): ("linux-aarch64", "4252a9635fa7c9ab65bb26568364f76adaf0b7f23a1e60448c2d855afdd3f57b"),
    ("macos", "x86_64"): ("macos-x86_64", "57b86966733bc1abf7f2aedaad95a94f4dd79517bdadf9028260f2ac97204a8a"),
    ("macos", "aarch64"): ("macos-aarch64", "0afc78ae11288edd5e5cbb6f3ca45ede0505f275aabd95ccccd620630ee59e28"),
}
# where a version lives: dist keeps the current releases only, the archive
# every one (both answered for 16.0.3 on 2026-11-25)
BUNDLE_SOURCES = ("https://dist.torproject.org/torbrowser/{v}/", "https://archive.torproject.org/tor-package-archive/torbrowser/{v}/")
# the archives of 16.0.3 are 19.1 mb (macos aarch64) to 33.8 mb (linux
# x86_64), windows x86_64's 23.8 mb; a body past this is no bundle
BUNDLE_MAX_BYTES = 64 << 20
BUNDLE_RECORD_VERSION = 1

# a started tor with no use for this long is stopped; a restart with the
# directory cached in its data directory takes a few seconds
IDLE_S = 600
# the longest a start may take to bootstrap before it is given up and tor
# stopped; the next use starts it again
BOOT_LIMIT_S = 300
# how long a stopped tor gets to end before it is killed
STOP_S = 5
# lines of tor's warnings kept to explain a failed start
OUTPUT_LINES = 5
# when to call again after "tor is starting": about a fresh bootstrap
STARTING_RETRY_S = 15
# how long a connection through tor may take to open: for an onion service
# that is tor finding it and building the circuits to it. a fresh tor took
# over 25 s for two of four onion engines at once (2026-10-31 copy); a warm
# one 1 to 14 s
CONNECT_S = 45
# how often tor looks for the process named by __OwningControllerProcess,
# and exits once it is gone: every 15 s on every platform (tor's
# src/lib/evloop/procmon.c, poll_interval_tv; man page: "Polling interval is
# 15 seconds")
OWNER_CHECK_S = 15
# the most of one line of tor's output kept to explain a failed start; a
# loader's line names two paths in the data folder
PROBLEM_MAX_CHARS = 500
# tor's log lines (Log notice stdout): "... [notice] Bootstrapped 45%
# (requesting_descriptors): Asking for relay descriptors" (tor 0.4.9)
_BOOTSTRAPPED = re.compile(r"Bootstrapped (\d+)%[^:]*: (.*)")
_PROBLEM = re.compile(r"\[(?:warn|err)\] (.*)")
_LOG_LINE = re.compile(r"\[(?:debug|info|notice|warn|err)\] ")
# its first line: "[notice] Tor 0.4.9.16 (git-...) running on Windows 10 ..."
_VERSION = re.compile(r"\[notice\] Tor (\d+(?:\.\d+)+\S*) .*running on")


class Refusal(Exception):
    """a failure whose message is the reply's error, as it is: tor is
    starting, downloading or broken; an onion address is flagged; the abuse
    list is not usable (onion.py)."""


def platform_key(system=None, machine=None):
    """(os, cpu) as BUNDLES names them, for this machine by default."""
    system = (system or sys.platform).lower()
    os_name = "windows" if system.startswith("win") else "macos" if system == "darwin" else \
        "linux" if system.startswith("linux") else system
    cpu = (machine or platform.machine()).lower()
    cpu = {"amd64": "x86_64", "x64": "x86_64", "arm64": "aarch64"}.get(cpu, cpu)
    return os_name, cpu


def setup_fault(setup):
    """why TOR has no shape this module runs with, else "": {} (the bundle),
    a command (a list of strings), or the socks port of a tor on this
    machine. a socks address elsewhere is refused: every onion page would
    cross the network to it unencrypted."""
    shapes = '{} (weltsuche\'s own tor), {"command": ["path to tor", ...]} or {"socks": "127.0.0.1:9150"}'
    if setup == {}:
        return ""
    if not isinstance(setup, dict) or len(setup) != 1 or not ({"command", "socks"} & setup.keys()):
        return f"TOR is {setup!r}; it takes {shapes}"
    if "command" in setup:
        command = setup["command"]
        if isinstance(command, list) and command and all(isinstance(a, str) and a for a in command):
            return ""
        return f"TOR's command is {command!r}; it takes a list of strings, the program first"
    host, _, port = str(setup["socks"]).rpartition(":")
    try:
        if ipaddress.ip_address(host.strip("[]")).is_loopback and 0 < int(port) < 65536:
            return ""
    except ValueError:
        pass  # no address and port: the fault below says what it takes
    return f"TOR's socks is {setup['socks']!r}; it takes a loopback address and port of a tor on this machine"


class Bundle:
    """the tor expert bundle in `root` (tor/ in the data directory):
    downloaded, checked and unpacked on first use."""

    def __init__(self, config, root, http):
        self.config = config
        self.root = Path(root)
        self.http = http
        self.record_path = self.root / "bundle.json"

    def spec(self):
        """(file name, sha256) of this machine's archive; Refusal for a
        platform the tor project builds no bundle for."""
        key = platform_key()
        if key not in BUNDLES:
            raise Refusal(f"refused: the tor expert bundle has no build for {key[0]} on {key[1]} (builds: "
                          f"{', '.join('/'.join(k) for k in BUNDLES)}); set TOR in config.py to a tor of your own "
                          f'({{"command": [...]}} or {{"socks": "127.0.0.1:9150"}})')
        name, sha = BUNDLES[key]
        return f"tor-expert-bundle-{name}-{BUNDLE_VERSION}.tar.gz", sha

    def program(self):
        """the tor program of the unpacked bundle, or None when this version
        is not unpacked (or its record says another archive)."""
        try:
            record = state.read_json(self.record_path, BUNDLE_RECORD_VERSION)
        except state.StateUnavailable as e:
            raise Refusal(f"refused: tor's bundle record cannot be read: {e}") from e
        name, sha = self.spec()
        if not record or record.get("file") != name or record.get("sha256") != sha:
            return None
        return self._exe() if self._exe().is_file() else None

    def _exe(self):
        return self.root / BUNDLE_VERSION / "tor" / ("tor.exe" if os.name == "nt" else "tor")

    async def ensure(self):
        """(the tor program, what was done: "" when it was in place, else a
        line on the download). Refusal naming the failed step."""
        exe = await asyncio.to_thread(self.program)
        if exe is not None:
            return exe, ""
        name, sha = self.spec()
        self.root.mkdir(parents=True, exist_ok=True)
        archive = self.root / f".{name}.{os.getpid()}.part"
        started = time.monotonic()
        try:
            url, size = await self._download(name, archive)
            got = await asyncio.to_thread(_sha256, archive)
            if got != sha:
                raise Refusal(f"refused: the tor bundle from {url} does not match its pinned sha256 (got {got}, want "
                              f"{sha}); nothing was unpacked")
            await asyncio.to_thread(self._unpack, archive)
        finally:
            archive.unlink(missing_ok=True)
        # the unpacked file itself: program() also wants the record, written below
        exe = self._exe()
        if not exe.is_file():
            raise Refusal(f"refused: the tor bundle {name} unpacked, but holds no tor program at tor/{exe.name}")
        await asyncio.to_thread(state.write_json_atomic, self.record_path, {
            "version": BUNDLE_RECORD_VERSION, "bundle": BUNDLE_VERSION, "file": name, "sha256": sha, "url": url,
            "bytes": size, "unpacked": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())})
        note = (f"first use: downloaded the tor expert bundle {BUNDLE_VERSION} ({size / 1e6:.1f} mb, sha256 checked) "
                f"from {url} into tor/ in the data directory in {time.monotonic() - started:.0f}s")
        log.info("tor: %s", note)
        return exe, note

    async def _download(self, name, archive):
        """(url, bytes) of `name` written to `archive`, from the first
        BUNDLE_SOURCES that has it."""
        failures = []
        headers = self.http.headers("en")
        async with AsyncSession(impersonate=self.config.IMPERSONATE, timeout=self.config.TIMEOUT_S,
                                trust_env=False, allow_redirects=True) as session:
            for source in BUNDLE_SOURCES:
                url = source.format(v=BUNDLE_VERSION) + name
                try:
                    resp = await session.get(url, headers=headers, stream=True)
                    try:
                        if resp.status_code != 200:
                            failures.append(f"{url}: http {resp.status_code}")
                            continue
                        with open(archive, "wb") as fh:
                            size, cut = await net._read(resp, BUNDLE_MAX_BYTES, self.config.TIMEOUT_S, fh)
                    finally:
                        await net._close(resp, url)
                except RequestException as e:
                    failures.append(f"{url}: {net.describe(e)}")
                    continue
                if cut:
                    failures.append(f"{url}: {cut}")
                    continue
                return url, size
        raise Refusal(f"network error: the tor expert bundle {BUNDLE_VERSION} could not be downloaded: "
                      f"{'; '.join(failures)}; try again later, or set TOR in config.py to a tor of your own")

    def _unpack(self, archive):
        """unpack `archive` into root/BUNDLE_VERSION, through a folder of its
        own first: a second process unpacking at the same time, or a kill
        mid-way, never leaves a half bundle in place."""
        staging = self.root / f".unpack-{os.getpid()}"
        target = self.root / BUNDLE_VERSION
        shutil.rmtree(staging, ignore_errors=True)
        try:
            with tarfile.open(archive, "r:gz") as tar:
                # "data": no absolute paths, no links out of the folder, no
                # device files, whatever the archive holds
                tar.extractall(staging, filter="data")
        except (tarfile.TarError, OSError, EOFError) as e:
            shutil.rmtree(staging, ignore_errors=True)
            raise Refusal(f"refused: the tor bundle does not unpack: {type(e).__name__}: {e}") from e
        if target.exists():
            # an earlier or a parallel unpack of the same checked archive
            shutil.rmtree(target, ignore_errors=True)
        try:
            os.replace(staging, target)
        except OSError:
            if not target.is_dir():
                raise
            shutil.rmtree(staging, ignore_errors=True)  # another process put the same bundle there first


def _sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


class Tor:
    """the tor this process uses: started on first use, stopped when idle
    and in `close`."""

    def __init__(self, config, data_dir, http):
        self.config = config
        self.root = Path(data_dir) / "tor"
        self.data_dir = self.root / "data"
        self.bundle = Bundle(config, self.root, http)
        self._child = None
        self._reader = None
        self._session = None
        self._port = None
        self._percent = 0
        self._summary = ""
        self._version = ""
        self._problems = collections.deque(maxlen=OUTPUT_LINES)
        self._ready = asyncio.Event()
        self._started = 0.0
        self._lock = asyncio.Lock()
        self._uses = 0
        self._idle = None
        self._stopping = None
        self._download = None
        # what the first use after a download tells its reply, once
        self._notice = ""

    @asynccontextmanager
    async def use(self, wait_s=None):
        """a curl_cffi session through tor for one page or search. Refusal
        when tor is broken, or not ready within `wait_s` seconds (None:
        within BOOT_LIMIT_S of its start), its download and start going on
        meanwhile."""
        self._uses += 1
        if self._idle is not None:
            self._idle.cancel()
            self._idle = None
        try:
            yield await self._up(wait_s)
        finally:
            self._uses -= 1
            if self._uses == 0 and self._child is not None:
                self._idle = asyncio.get_running_loop().call_later(IDLE_S, self._idle_stop)

    def take_notice(self):
        """the line on a download this process made, for the first reply
        after it; "" after that."""
        notice, self._notice = self._notice, ""
        return notice

    def starting(self):
        """the error of a call that met tor still starting, or None."""
        if self._child is None or self._ready.is_set():
            return None
        return (f"tor is starting: bootstrapped {self._percent}% ({self._summary or 'starting'}); call again in "
                f"{STARTING_RETRY_S} s, tor goes on starting meanwhile")

    def status(self):
        """tor's state in a few words, for the status tool."""
        setup = self.config.TOR
        if "socks" in setup:
            return f"uses the tor at {setup['socks']}, started by its owner"
        if self._child is None:
            if "command" in setup:
                return "not running; starts on first use"
            try:
                there = self.bundle.program() is not None
            except Refusal as e:
                return str(e)
            return ("not running; the bundled tor starts on first use" if there else
                    f"not downloaded yet: the tor expert bundle {BUNDLE_VERSION} downloads on first use")
        version = f"tor {self._version} " if self._version else ""
        if self._ready.is_set():
            return f"{version}ready on 127.0.0.1:{self._port}"
        return f"{version}starting: bootstrapped {self._percent}% ({self._summary or 'starting'})"

    async def close(self):
        """stop a started tor; the runtime calls it on exit."""
        if self._idle is not None:
            self._idle.cancel()
            self._idle = None
        if self._download is not None and not self._download.done():
            self._download.cancel()
        async with self._lock:
            await self._stop()

    def _idle_stop(self):
        self._idle = None
        # kept: the loop holds tasks weakly, and a collected one never runs
        self._stopping = asyncio.ensure_future(self._stop_if_idle())

    async def _stop_if_idle(self):
        async with self._lock:
            if self._uses == 0:
                log.info("tor: stopping, idle %ds", IDLE_S)
                await self._stop()

    async def _up(self, wait_s):
        setup = self.config.TOR
        if "socks" in setup:
            if self._session is None:
                self._session = _session(self.config, setup["socks"])
            return self._session
        loop = asyncio.get_running_loop()
        until = None if wait_s is None else loop.time() + wait_s
        bundled = "command" not in setup
        command = [str(await self._program(until))] if bundled else setup["command"]
        async with self._lock:
            if self._child is not None and self._reader is not None and self._reader.done():
                log.warning("tor: it had ended (code %s): %s", self._child.returncode,
                            " | ".join(self._problems) or "no warning")
                await self._stop()
            if self._child is None:
                await self._start(command, bundled)
        await self._bootstrapped(None if until is None else until - loop.time())
        session = self._session
        if session is None:
            # stopped between the bootstrap and here: by close, or by an
            # idle stop that another use's end scheduled
            raise Refusal("network error: tor stopped while this call waited for it; call again")
        return session

    async def _program(self, until):
        """the bundled tor program, downloaded once by one task that the
        calls share; Refusal when it fails, or is not done by `until`."""
        if self._download is None or (self._download.done() and (self._download.cancelled()
                                                                   or self._download.exception() is not None)):
            self._download = asyncio.ensure_future(self.bundle.ensure())
        task = self._download
        timeout = None if until is None else max(0.0, until - asyncio.get_running_loop().time())
        await asyncio.wait({task}, timeout=timeout)
        if not task.done():
            raise Refusal(f"tor is downloading: first use fetches the tor expert bundle {BUNDLE_VERSION} (19 to 34 mb by "
                          f"platform) from dist.torproject.org; call again in {STARTING_RETRY_S} s, the download goes on "
                          f"meanwhile")
        exe, note = task.result()
        if note:
            self._notice = note
            # the next use finds the program on disk; the note goes out once
            self._download = None
        return exe

    async def _start(self, command, bundled):
        # a port free now; the bind is closed again for tor to take, and in
        # that moment another program could take it: tor then ends and says so
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        self.data_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        argv = [*command,
                # no torrc of anyone's: both are named here and do not exist
                "-f", str(self.data_dir / "torrc"), "--defaults-torrc", str(self.data_dir / "torrc-defaults"),
                "--ignore-missing-torrc",
                "--DataDirectory", str(self.data_dir),
                "--SocksPort", f"127.0.0.1:{port} OnionTrafficOnly",
                "--ClientOnly", "1", "--AvoidDiskWrites", "1", "--Log", "notice stdout",
                # tor's own tie to this process: it exits within
                # OWNER_CHECK_S once this process is gone, also when the
                # system's tie is missing or weltsuche was killed (tor
                # 0.4.9.17 exited 7 s after its owner, seen 2026-11-28)
                "__OwningControllerProcess", str(os.getpid())]
        program = Path(command[0])
        geoip = program.parent.parent / "data"
        if (geoip / "geoip").is_file():
            # the bundle's own geoip files; without them tor looks in a
            # system folder and warns
            argv += ["--GeoIPFile", str(geoip / "geoip"), "--GeoIPv6File", str(geoip / "geoip6")]
        options = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
        if bundled and platform_key()[0] == "linux":
            # linux's tor has no rpath or runpath and needs libevent-2.1.so.7,
            # libssl.so.3 and libcrypto.so.3 from its own folder; macos's
            # loads @executable_path/libevent-2.1.7.dylib and needs no loader
            # path (both read from the 16.0.3 bundles' binaries, 2026-11-28)
            options["env"] = {**os.environ, "LD_LIBRARY_PATH": str(program.parent)}
        try:
            tie = proc.child_options()
        except OSError as e:
            # macos has no system tie (proc.py), and windows none when
            # proc.contain failed; refused here, tor never started there
            # (found reading the code, 2026-11-28). its own check above
            # still ends it with weltsuche
            log.warning("tor: not tied to weltsuche by the system (%s); tor's own check ends it within %d s of "
                        "weltsuche's end", e, OWNER_CHECK_S)
            tie = {}
        try:
            child = await asyncio.create_subprocess_exec(
                *argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, **options, **tie)
        except OSError as e:
            raise Refusal(f"refused: tor did not start: {shlex.join(argv)}: {e}; check TOR in weltsuche's config.py") from e
        self._child, self._port = child, port
        self._percent, self._summary = 0, ""
        self._problems.clear()
        self._ready = asyncio.Event()
        self._started = asyncio.get_running_loop().time()
        self._reader = asyncio.ensure_future(self._read_output(child, self._ready))
        self._session = _session(self.config, f"127.0.0.1:{port}")
        log.info("tor: started on port %d: %s", port, shlex.join(argv))

    async def _read_output(self, child, ready):
        """tor's output: its version, its bootstrap, its warnings and any
        line that is not tor's own (the loader's). ends when tor does."""
        async for line in child.stdout:
            text = line.decode("utf-8", "replace").rstrip()
            log.debug("tor: %s", text)
            version = _VERSION.search(text)
            if version:
                self._version = version.group(1)
                continue
            done = _BOOTSTRAPPED.search(text)
            if done:
                self._percent, self._summary = int(done.group(1)), done.group(2).strip()
                if self._percent >= 100 and not ready.is_set():
                    ready.set()
                    log.info("tor %s: bootstrapped in %.1fs", self._version,
                             asyncio.get_running_loop().time() - self._started)
                continue
            problem = _PROBLEM.search(text)
            if problem:
                self._problems.append(problem.group(1)[:PROBLEM_MAX_CHARS])
            elif text and not _LOG_LINE.search(text):
                # no line of tor's own: the loader's when tor cannot start
                # ("error while loading shared libraries", dyld's "Library not
                # loaded"), which left a failed start saying "no warning"
                self._problems.append(text[:PROBLEM_MAX_CHARS])

    async def _bootstrapped(self, wait_s):
        """return once tor is bootstrapped; Refusal when it ended, when its
        start passed BOOT_LIMIT_S (tor then stopped) or `wait_s` passed."""
        ready, reader = self._ready, self._reader
        if ready.is_set() or reader is None:
            return
        loop = asyncio.get_running_loop()
        limit = self._started + BOOT_LIMIT_S
        until = limit if wait_s is None else min(limit, loop.time() + max(0.0, wait_s))
        waiter = asyncio.ensure_future(ready.wait())
        try:
            # FIRST_COMPLETED: by default asyncio.wait waits for both, and
            # tor's output ends only when tor does, so the first use waited
            # until tor ended, bootstrapped long before (2026-10-31 copy)
            await asyncio.wait({waiter, reader}, timeout=max(0.0, until - loop.time()),
                               return_when=asyncio.FIRST_COMPLETED)
        finally:
            waiter.cancel()
        if ready.is_set():
            return
        if reader.done():
            child = self._child
            if child is not None:
                try:
                    # its exit code comes a moment after the end of its output
                    await asyncio.wait_for(child.wait(), 1)
                except TimeoutError:
                    pass  # no code yet: _stop below ends it, and the message says so
            code = child.returncode if child is not None else None
            why = " | ".join(self._problems) or "no warning"
            async with self._lock:
                if self._reader is reader:
                    await self._stop()
            raise Refusal(f"refused: tor ended while starting (code {code}): {why}; weltsuche.log has tor's output "
                          f"(LOG_LEVEL DEBUG)")
        if loop.time() >= limit:
            percent, summary = self._percent, self._summary
            async with self._lock:
                if self._reader is reader:
                    await self._stop()
            raise Refusal(f"network error: tor did not bootstrap within {BOOT_LIMIT_S} s: it stopped at {percent}% "
                          f"({summary or 'starting'}) and was ended; check this machine's network, the next call "
                          f"starts tor anew")
        raise Refusal(self.starting() or "network error: tor stopped while this call waited for it; call again")

    async def _stop(self):
        child, reader, session = self._child, self._reader, self._session
        self._child = self._reader = self._session = self._port = None
        if session is not None:
            await session.close()
        if child is None:
            return
        if child.returncode is None:
            try:
                child.terminate()
                await asyncio.wait_for(child.wait(), STOP_S)
            except ProcessLookupError:
                pass  # it ended on its own meanwhile, which is all this wants
            except TimeoutError:
                child.kill()
                await child.wait()
        if reader is not None:
            reader.cancel()


def _session(config, address):
    """a session through the tor at `address`: socks5h, so tor gets the host
    name and nothing is looked up here; its cookies live in memory only and
    go when it does; no proxy from the environment; redirects left to the
    caller, which keeps them on .onion. TIMEOUT_S counts once the
    connection is open."""
    return AsyncSession(impersonate=config.IMPERSONATE, timeout=(CONNECT_S, config.TIMEOUT_S),
                        proxy=f"socks5h://{address}", allow_redirects=False, trust_env=False)
