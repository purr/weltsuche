"""downloads through aria2c (the download tool): http(s)
files, magnet links and .torrent files, into the folder the caller picks
(`folder`: the model knows the task and can see where there is room), else
into a folder of its own under DOWNLOAD_DIR, which is ~/Downloads/weltsuche
unless set: where a person looks for what was downloaded.

aria2c is weltsuche's own, as tor is (tor.py): on first use the official
windows build or a static linux build is downloaded, checked against its
pinned sha256 and unpacked into aria2/ in the data directory. macos has no
build to pin: there it is the aria2c on PATH (brew install aria2).
ARIA2_COMMAND names another. it runs as this process's child: started by
the first download, ended with weltsuche (proc.child_options, and its own
--stop-with-process where the system gives no tie) and after IDLE_S with
nothing to do. it answers json-rpc on a free port of 127.0.0.1 with a
random secret, and reads no aria2.conf and no proxy variable.

a download belongs to the process that runs it. its record,
downloads/<id>.json in the data directory, says what it is and how far it got, rewritten
every TICK_S, so any process lists every download. a running one whose
record has not been rewritten for STALE_S runs nowhere (its process
ended): resume starts it again in the process asked, and aria2c goes on
from the partial files and their .aria2 control files.

a torrent's file list comes first (--pause-metadata): the files picked are
selected before any byte of content, and a torrent whose selection is past
DOWNLOAD_MAX_MB or the free space less DOWNLOAD_KEEP_FREE_MB is held, an
http file whose length is past them stopped. nothing downloaded is opened
or run; a file that is a program is flagged. peers see this machine's ip
address: bittorrent never goes through weltsuche's tor."""

import asyncio
import logging
import os
import re
import secrets
import shutil
import socket
import subprocess
import time
from pathlib import Path
from urllib.parse import unquote, urlsplit

import certifi
from curl_cffi.requests import AsyncSession
from curl_cffi.requests.exceptions import RequestException

from . import net, pinned, proc, state
from .engines.common import TORRENT_FILE
from .models import Download, DownloadFile
from .pinned import Refusal, platform_key
from .text import human_size

log = logging.getLogger("weltsuche.downloads")

# aria2c 1.37.0, the release of 2023-11-15 and the latest on 2026-12-04.
# windows: the official build (sha256 measured twice, 2026-12-04); linux:
# abcfy2/aria2-static-build's musl static builds (github's asset digests,
# matched by a download 2026-12-04). each: (folder, archive, sha256, program)
ARIA2_VERSION = "1.37.0"
_OFFICIAL = f"https://github.com/aria2/aria2/releases/download/release-{ARIA2_VERSION}/"
_STATIC = f"https://github.com/abcfy2/aria2-static-build/releases/download/{ARIA2_VERSION}/"
BUILDS = {
    ("windows", "x86_64"): (_OFFICIAL, "aria2-1.37.0-win-64bit-build1.zip",
                            "67d015301eef0b612191212d564c5bb0a14b5b9c4796b76454276a4d28d9b288",
                            "aria2-1.37.0-win-64bit-build1/aria2c.exe"),
    ("linux", "x86_64"): (_STATIC, "aria2-x86_64-linux-musl_static.zip",
                          "e0a09b12ef67f35f8a8e4fdddbec851d235b7c31da549d0578bff459032b499a", "aria2c"),
    ("linux", "aarch64"): (_STATIC, "aria2-aarch64-linux-musl_static.zip",
                           "0c681a89a40e0f82d1f5137608e86257eb0af201459c002941ea098f2b8c26b6", "aria2c"),
}
# the archives are 2.5 mb (windows) to 5.8 mb (linux aarch64)
BUILD_MAX_BYTES = 32 << 20

# how often this process asks aria2c how its downloads stand and rewrites
# their records; a record older than STALE_S is a download no process runs
TICK_S = 2.0
STALE_S = 30.0
# a record older than this is not taken over while its process still runs (_take_over); past it that process
# refreshed nothing for so long that its downloads are taken for stopped
HUNG_S = 300.0
# aria2c with no download running is stopped after this long
IDLE_S = 300.0
# how long aria2c may take to answer its first call
START_S = 10.0
RPC_TIMEOUT_S = 10.0
RECORD_VERSION = 1
# the most files of one download a reply lists
FILES_SHOWN = 100
# a fresh dht has no peers to ask: without an entry point a magnet's file
# list stalled 80 s, with this one it came in 2 s (2026-12-04)
DHT_ENTRY = "dht.transmissionbt.com:6881"
RUNNING = ("metadata", "waiting", "active", "paused", "held")
# what aria2c's tellStatus is asked for
_KEYS = ["gid", "status", "totalLength", "completedLength", "downloadSpeed", "uploadSpeed", "numSeeders",
         "connections", "errorCode", "errorMessage", "followedBy", "files", "bittorrent"]
# files a person runs rather than reads; one in a download is flagged
PROGRAMS = {".exe", ".msi", ".bat", ".cmd", ".com", ".scr", ".pif", ".ps1", ".vbs", ".vbe", ".js", ".jse", ".wsf",
            ".hta", ".lnk", ".jar", ".dll", ".sys", ".cpl", ".reg", ".sh", ".run", ".bin", ".appimage", ".apk",
            ".dmg", ".pkg", ".app", ".deb", ".rpm"}
_BTIH = re.compile(r"xt=urn:btih:([0-9A-Fa-f]{40}|[A-Za-z2-7]{32})(?:&|$)")
_ITORRENTS = re.compile(re.escape(TORRENT_FILE).replace(r"\{\}", r"([0-9A-Fa-f]{40})"))


class Aria2Error(Refusal):
    """aria2c refused a call: its own message."""


class Build(pinned.Pinned):
    def build(self):
        key = platform_key()
        if key not in BUILDS:
            raise Refusal(f"refused: weltsuche has no aria2c build for {key[0]} on {key[1]} (builds: "
                          f"{', '.join('/'.join(k) for k in BUILDS)}); set ARIA2_COMMAND in config.py to an aria2c "
                          f"of your own")
        source, file, sha, program = BUILDS[key]
        return pinned.Build(what="aria2c", long_name=f"aria2c {ARIA2_VERSION}", file=file, sha256=sha,
                            sources=(source,), program=program, folder=ARIA2_VERSION, max_bytes=BUILD_MAX_BYTES,
                            hint="or set ARIA2_COMMAND in config.py to an aria2c of your own")


def program_flag(path):
    """why the file at `path` is flagged, or "": a program, also one that
    hides behind a second extension (film.mp4.exe)."""
    suffixes = [s.lower() for s in Path(path).suffixes]
    if not suffixes or suffixes[-1] not in PROGRAMS:
        return ""
    # a second extension of letters ("film.mkv.exe"), not a version ("tool-1.2.3.exe")
    disguise = len(suffixes) > 1 and suffixes[-2] not in PROGRAMS and re.fullmatch(r"\.[a-z][a-z0-9]{1,4}", suffixes[-2])
    hidden = f", named to pass for a {suffixes[-2]} file" if disguise else ""
    return (f"a program ({suffixes[-1]}){hidden}: weltsuche never opens or runs it; run it only if a program is what "
            f"you meant to get")


TORRENTS_OFF = ("refused: torrents are switched off (TORRENTS_AND_ONION in config.py, or the plugin's setting "
                "\"torrents and onion\"); an http(s) file downloads as it is")


def parse_source(url, torrents):
    """(what aria2c is given, whether it is a torrent) for a download's
    url; Refusal for anything but a magnet link or an http(s) address
    without a login in it, and for a torrent unless `torrents`. a .torrent
    address of itorrents.net (the torrent engines' hit) becomes its magnet
    link: the site answers clients with a challenge page."""
    url = url.strip()
    if any(ord(c) < 0x20 or c == "\x7f" for c in url):
        raise Refusal("refused: the address holds control characters")
    if url.lower().startswith("magnet:?"):
        if not torrents:
            raise Refusal(TORRENTS_OFF)
        if not _BTIH.search(url):
            raise Refusal("refused: a magnet link needs xt=urn:btih: with a 40-character hex or 32-character base32 "
                          "infohash")
        return url, True
    itorrents = _ITORRENTS.fullmatch(url)
    if itorrents:
        if not torrents:
            raise Refusal(TORRENTS_OFF)
        return f"magnet:?xt=urn:btih:{itorrents.group(1).upper()}", True
    try:
        parts = urlsplit(url)
    except ValueError as e:
        raise Refusal(f"refused: not an address that can be downloaded ({e})") from None
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise Refusal("refused: download takes an http(s) address, a magnet link or a .torrent address")
    if parts.username or parts.password:
        raise Refusal("refused: the address holds a user name or password; weltsuche sends no logins to aria2c")
    torrent = parts.path.lower().endswith(".torrent")
    if torrent and not torrents:
        raise Refusal(TORRENTS_OFF)
    return url, torrent


async def _user_agent(config):
    """the user agent weltsuche's own requests send (curl_cffi as
    IMPERSONATE), read off one request to a socket of this process, so
    aria2c's requests carry the same one instead of "aria2/1.37.0"."""
    got = asyncio.get_running_loop().create_future()

    async def answer(reader, writer):
        head = await reader.readuntil(b"\r\n\r\n")
        if not got.done():
            got.set_result(head.decode("latin-1"))
        writer.write(b"HTTP/1.1 204 No Content\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(answer, "127.0.0.1", 0)
    try:
        async with AsyncSession(impersonate=config.IMPERSONATE, trust_env=False) as session:
            await session.get(f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}/", timeout=5)
    finally:
        server.close()
    for line in (await got).split("\r\n"):
        name, _, value = line.partition(":")
        if name.lower() == "user-agent":
            return value.strip()
    raise Refusal(f"refused: curl_cffi as {config.IMPERSONATE!r} sent no user agent")


class Downloads:
    """the downloads in DOWNLOAD_DIR; aria2c runs for this process's."""

    def __init__(self, config, data_dir, http):
        self.config = config
        self.root = Path(config.DOWNLOAD_DIR or Path.home() / "Downloads" / "weltsuche").expanduser()
        self.jobs_dir = Path(data_dir) / "downloads"
        self.build = Build(config, Path(data_dir) / "aria2", http)
        self._state_dir = Path(data_dir) / "aria2" / "state"
        # this process's downloads, by id: their records
        self._jobs = {}
        self._child = None
        self._rpc = ""
        self._secret = ""
        self._session = None
        self._watcher = None
        self._lock = asyncio.Lock()
        self._tick_lock = asyncio.Lock()

    # -- the tools --------------------------------------------------------

    async def add(self, url, files=None, wait_s=20.0, folder=None):
        """start downloading `url` into `folder` (an absolute path, made when
        missing; else a folder of its own under DOWNLOAD_DIR); its Download
        once a torrent's file list is in, or after `wait_s`."""
        source, torrent = parse_source(url, self.config.TORRENTS_AND_ONION)
        if folder is not None:
            folder = await asyncio.to_thread(_local_folder, folder)
        if files and not torrent:
            raise Refusal("refused: files picks the files of a torrent; this address is no magnet link or .torrent")
        if files and any(i < 1 for i in files):
            raise Refusal("refused: files are numbered from 1, as a torrent's file list shows them")
        dropped = []
        if source.startswith("magnet:"):
            source, dropped = await _vetted_trackers(source)
        else:
            try:
                await net.vet_url(source)
            except (net.UnsafeUrl, RequestException) as e:
                raise Refusal(f"refused: {e}") from e
        notes = await self._up() + dropped
        job_id = secrets.token_hex(4)
        folder = folder or self.root / job_id
        made = not await asyncio.to_thread(folder.exists)
        try:
            await asyncio.to_thread(folder.mkdir, parents=True, exist_ok=True)
        except OSError as e:
            raise Refusal(f"refused: the folder {folder} cannot be made: {e}") from e
        try:
            gid = await self._call("addUri", [source], {"dir": str(folder)})
        except Refusal:
            if made:
                await asyncio.to_thread(folder.rmdir)
            raise
        job = {"version": RECORD_VERSION, "id": job_id, "source": source, "torrent": torrent, "gid": gid,
               "select": sorted(set(files or [])), "started": False, "user_paused": False, "made_folder": made,
               "view": {"id": job_id, "source": source, "status": "metadata" if torrent else "waiting",
                        "folder": str(folder)}}
        self._jobs[job_id] = job
        # before the wait: a call cancelled while waiting left a running download that nothing refreshed
        self._ensure_watcher()
        log.info("downloads: %s started: %s", job_id, source[:200])
        until = time.monotonic() + max(0.0, wait_s)
        while True:
            await self._tick()
            if job["view"]["status"] != "metadata" or time.monotonic() >= until:
                break
            await asyncio.sleep(min(TICK_S, max(0.0, until - time.monotonic())))
        view = self._view(job)
        view.notes = notes + view.notes
        if view.status == "metadata":
            view.notes.append(f"the torrent's file list did not come within {wait_s:.0f} s; it goes on, and "
                              f"download action list with id {job_id} shows it")
        return view

    async def list(self, job_id=None, wait_s=0.0):
        """every download, or the one `job_id`; with `wait_s`, once that one
        is no longer running or the time is up."""
        if job_id:
            _check_id(job_id)
        until = time.monotonic() + max(0.0, wait_s)
        while True:
            await self._tick()
            views = await asyncio.to_thread(self._views)
            if job_id:
                views = [v for v in views if v.id == job_id]
                if not views:
                    raise Refusal(f"refused: no download with id {job_id!r}")
            if not job_id or views[0].status not in RUNNING or time.monotonic() >= until:
                return views
            await asyncio.sleep(min(TICK_S, max(0.0, until - time.monotonic())))

    async def act(self, action, job_id, files=None, delete_files=False):
        """pause, resume, select (a torrent's files) or remove the download
        `job_id`; its Download after it."""
        _check_id(job_id)
        job = self._jobs.get(job_id)
        if action == "resume" and (job is None or job["view"]["status"] not in RUNNING):
            return await self._take_over(job_id)
        if action == "remove":
            return await self._remove(job_id, delete_files)
        if job is None or job["view"]["status"] not in RUNNING:
            raise Refusal(self._not_running(job_id))
        async with self._tick_lock:
            if action == "pause":
                job["user_paused"] = True
                await self._call("forcePause", job["gid"])
            elif action == "resume":
                job["user_paused"] = False
                if job["view"]["status"] == "held":
                    raise Refusal(f"refused: {job['view'].get('error', 'the download is held')}")
                await self._call("unpause", job["gid"])
            elif action == "select":
                if not job["torrent"] or job["view"]["status"] == "metadata":
                    raise Refusal("refused: select picks the files of a torrent whose file list is in")
                if not files or any(i < 1 for i in files):
                    raise Refusal("refused: select needs files, numbered from 1 as the download's files show them")
                job["select"] = sorted(set(files))
                await self._call("changeOption", job["gid"], {"select-file": ",".join(map(str, job["select"]))})
                # the room is checked again on the next refresh: more files selected on a running torrent
                # were never checked against DOWNLOAD_MAX_MB and the free space
                job["started"] = False
        await self._tick()
        return self._view(job)

    async def close(self):
        """stop aria2c; this process's running downloads are left as
        stopped, for resume. the runtime calls it on exit."""
        if self._watcher is not None:
            self._watcher.cancel()
        for job in self._jobs.values():
            if job["view"]["status"] in RUNNING:
                job["view"].update(status="stopped", progress=_share(job["view"].get("done", 0), job["view"].get("size", 0)))
                await asyncio.to_thread(self._write, job)
        async with self._lock:
            await self._stop()

    def space(self):
        """free space by drive, for the caller to pick a folder with room:
        each drive windows lists, else the home folder's and the root's."""
        places = os.listdrives() if os.name == "nt" else [str(Path.home()), "/"]
        free = {}
        for place in places:
            try:
                free[place] = f"{human_size(shutil.disk_usage(place).free)} free"
            except OSError:
                pass  # a drive with no medium or a network share that does not answer: no room to offer
        return free

    def status(self):
        """aria2c's state in a few words, for engines_status."""
        running = sum(j["view"]["status"] in RUNNING for j in self._jobs.values())
        if self._child is None:
            return "not running; starts with the first download"
        return f"running ({self._rpc.split('/')[2]}), {running} downloads of this process running"

    # -- aria2c ------------------------------------------------------------

    async def _up(self):
        """aria2c running and answering; the notes of a first-use download."""
        async with self._lock:
            if self._child is not None and self._child.returncode is None:
                return []
            await self._stop()
            command, note = await self._program()
            await self._start(command)
            return [note] if note else []

    async def _program(self):
        if self.config.ARIA2_COMMAND:
            return list(self.config.ARIA2_COMMAND), ""
        if platform_key()[0] == "macos":
            found = shutil.which("aria2c")
            if not found:
                raise Refusal("refused: weltsuche downloads no aria2c on macos; install it with `brew install aria2`, "
                              "or set ARIA2_COMMAND in config.py")
            return [found], ""
        exe, note = await self.build.ensure()
        return [str(exe)], note

    async def _start(self, command):
        c = self.config
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        secret = secrets.token_hex(32)
        await asyncio.to_thread(self._state_dir.mkdir, mode=0o700, parents=True, exist_ok=True)
        await asyncio.to_thread(self.jobs_dir.mkdir, parents=True, exist_ok=True)
        seeding = f"--seed-ratio={c.DOWNLOAD_SEED_RATIO}" if c.DOWNLOAD_SEED_RATIO > 0 else "--seed-time=0"
        # the rpc secret goes in a file only this user reads: on the command line any local process could read it
        conf = self._state_dir / "aria2.conf"
        await asyncio.to_thread(_write_private, conf, f"rpc-secret={secret}\n")
        # --continue=false: a partial file goes on only from its own .aria2 control file. with true, aria2c
        # appended to any same-named file it found in a folder the caller picked. no metalink is followed:
        # its mirror list would send aria2c to hosts no one vetted
        argv = [*command, f"--conf-path={conf}", "--enable-rpc", "--rpc-listen-all=false", f"--rpc-listen-port={port}",
                f"--dir={self.root}", "--continue=false", "--allow-overwrite=false",
                "--auto-file-renaming=true", "--file-allocation=none",
                f"--max-connection-per-server={c.DOWNLOAD_CONNECTIONS}", f"--split={c.DOWNLOAD_CONNECTIONS}",
                "--pause-metadata=true", f"--follow-torrent={str(c.TORRENTS_AND_ONION).lower()}",
                f"--enable-dht={str(c.TORRENTS_AND_ONION).lower()}", "--follow-metalink=false", seeding,
                f"--max-overall-upload-limit={c.DOWNLOAD_UPLOAD_KBPS}K", f"--bt-stop-timeout={c.DOWNLOAD_STALL_S}",
                f"--dht-entry-point={DHT_ENTRY}", f"--dht-file-path={self._state_dir / 'dht.dat'}",
                f"--dht-file-path6={self._state_dir / 'dht6.dat'}", f"--user-agent={await _user_agent(c)}",
                # aria2c's own tie: it ends once this process is gone, also on
                # macos, where proc.child_options has none
                f"--stop-with-process={os.getpid()}", "--console-log-level=error", "--summary-interval=0",
                "--enable-color=false", f"--log={self._state_dir / 'aria2.log'}", "--log-level=warn"]
        # switched off, an http file that turns out a .torrent is kept as a file, and no peer is asked
        if c.DOWNLOAD_TRACKERS and c.TORRENTS_AND_ONION:
            argv.append(f"--bt-tracker={','.join(c.DOWNLOAD_TRACKERS)}")
        if platform_key()[0] == "linux":
            # the static build looks for no system certificate store of its own
            argv.append(f"--ca-certificate={certifi.where()}")
        # weltsuche's own requests take no proxy from the environment, nor do aria2c's
        env = {k: v for k, v in os.environ.items() if k.lower() not in ("http_proxy", "https_proxy", "all_proxy",
                                                                       "ftp_proxy", "no_proxy")}
        options = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
        try:
            tie = proc.child_options()
        except OSError as e:
            log.warning("downloads: aria2c not tied to weltsuche by the system (%s); its --stop-with-process ends it", e)
            tie = {}
        try:
            child = await asyncio.create_subprocess_exec(*argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                                         stderr=subprocess.DEVNULL, env=env, **options, **tie)
        except OSError as e:
            raise Refusal(f"refused: aria2c did not start ({command[0]}): {e}; check ARIA2_COMMAND in config.py") from e
        self._child, self._secret = child, secret
        self._rpc = f"http://127.0.0.1:{port}/jsonrpc"
        self._session = AsyncSession(trust_env=False, timeout=RPC_TIMEOUT_S, response_class=net.JsonResponse)
        until = time.monotonic() + START_S
        while True:
            try:
                version = await self._call("getVersion")
                log.info("downloads: aria2c %s answers on port %d", version.get("version"), port)
                return
            except Refusal as e:
                if child.returncode is not None or time.monotonic() >= until:
                    why = f"it ended (code {child.returncode})" if child.returncode is not None else \
                        f"it did not answer within {START_S:.0f} s ({e})"
                    await self._stop()
                    raise Refusal(f"refused: aria2c did not start: {why}; its log is "
                                  f"{self._state_dir / 'aria2.log'}") from e
                await asyncio.sleep(0.1)

    async def _call(self, method, *params):
        if self._session is None:
            raise Refusal("network error: aria2c is not running")
        body = {"jsonrpc": "2.0", "id": "w", "method": f"aria2.{method}", "params": [f"token:{self._secret}", *params]}
        try:
            data = (await self._session.post(self._rpc, json=body)).json()
        except (RequestException, ValueError) as e:
            raise Refusal(f"network error: aria2c did not answer {method}: {e}") from e
        if "error" in data:
            raise Aria2Error(f"refused: aria2c: {data['error'].get('message', data['error'])}")
        return data["result"]

    async def _stop(self):
        child = self._child
        if child is not None and child.returncode is None:
            try:
                await self._call("forceShutdown")
                await asyncio.wait_for(child.wait(), 5)
            except (Refusal, TimeoutError):
                try:
                    child.kill()
                except ProcessLookupError:
                    pass  # it ended on its own meanwhile, which is all this wants
                await child.wait()
        if self._session is not None:
            await self._session.close()
        self._child = self._session = None

    # -- following the downloads ---------------------------------------------

    def _ensure_watcher(self):
        if self._watcher is None or self._watcher.done():
            self._watcher = asyncio.ensure_future(self._watch())

    async def _watch(self):
        """refresh this process's downloads every TICK_S; stop aria2c after
        IDLE_S with none running."""
        idle_since = None
        while True:
            await asyncio.sleep(TICK_S)
            try:
                await self._tick()
            except Exception:  # logged; the next tick tries again, and the tools say what fails
                log.exception("downloads: refreshing failed")
            if any(j["view"]["status"] in RUNNING for j in self._jobs.values()):
                idle_since = None
                continue
            idle_since = idle_since or time.monotonic()
            if time.monotonic() - idle_since >= IDLE_S:
                async with self._lock:
                    log.info("downloads: stopping aria2c, idle %.0fs", IDLE_S)
                    await self._stop()
                return

    async def _tick(self):
        async with self._tick_lock:
            running = [j for j in self._jobs.values() if j["view"]["status"] in RUNNING]
            if running and (self._child is None or self._child.returncode is not None):
                code = None if self._child is None else self._child.returncode
                for job in running:
                    job["view"].update(status="stopped", progress=_share(job["view"].get("done", 0), job["view"].get("size", 0)),
                                       error=f"aria2c ended (code {code}); resume goes on from the partial files")
            try:
                for job in running:
                    if job["view"]["status"] not in RUNNING:
                        continue
                    try:
                        await self._refresh(job)
                    except Aria2Error as e:
                        job["view"].update(status="error", error=str(e))
                    except Refusal as e:
                        # aria2c did not answer this once: the next tick asks again, and the other downloads go on
                        log.warning("downloads: %s not refreshed: %s", job["id"], e)
            finally:
                # every record's beat is written, so no other process takes a running one for stopped
                for job in running:
                    await asyncio.to_thread(self._write, job)

    async def _refresh(self, job):
        st = await self._call("tellStatus", job["gid"], _KEYS)
        if st.get("followedBy"):
            # the magnet's file list or the .torrent file is in; aria2c paused
            # the torrent it made of it (--pause-metadata)
            job["gid"] = st["followedBy"][0]
            job["torrent"] = True
            if job["select"]:
                await self._call("changeOption", job["gid"], {"select-file": ",".join(map(str, job["select"]))})
            st = await self._call("tellStatus", job["gid"], _KEYS)
        view = job["view"]
        # an http file has no path until its server answered
        files = [f for f in st.get("files") or [] if f.get("path")]
        metadata = any(f.get("path", "").startswith("[METADATA]") for f in files)
        folder = Path(view["folder"])
        shown = [DownloadFile(index=int(f["index"]), path=_relative(f.get("path", ""), folder),
                              size=int(f.get("length", 0)), done=int(f.get("completedLength", 0)),
                              selected=f.get("selected") == "true").model_dump()
                 for f in files if not metadata]
        selected = [f for f in shown if f["selected"]]
        size, done = sum(f["size"] for f in selected), sum(f["done"] for f in selected)
        name = ((st.get("bittorrent") or {}).get("info") or {}).get("name") or (shown[0]["path"] if shown else "")
        view.update(name=name, size=size, done=done, files=shown)
        status = st["status"]
        if metadata:
            view["status"] = "metadata"
        elif status == "error":
            view.update(status="error", error=f"aria2c: {st.get('errorMessage') or 'failed'} (code "
                                                f"{st.get('errorCode')})")
        elif status == "complete":
            await self._finish(job)
        elif status == "removed":
            view.update(status="error", error="aria2c removed it")
        elif not job["started"] and size:
            # when the size is known (and again after select): a torrent waits for this paused, an http file runs
            # meanwhile
            job["started"] = True
            why = await asyncio.to_thread(self._past_room, job, size, done)
            if why:
                await self._out_of_room(job, why, status)
            else:
                view.pop("error", None)
                if status == "paused" and not job["user_paused"]:
                    await self._call("unpause", job["gid"])
                view["status"] = "paused" if job["user_paused"] else "active"
        else:
            view["status"] = "held" if view["status"] == "held" else {"active": "active", "waiting": "waiting",
                                                                    "paused": "paused"}.get(status, status)
            # on every refresh too: an http file without a content-length has no size to check up front, and the
            # other downloads fill the same drive
            why = await asyncio.to_thread(self._past_room, job, max(size, done), done) if status == "active" else ""
            if why:
                await self._out_of_room(job, why, status)
        if view["status"] == "complete":
            return
        view["progress"] = _share(done, size)
        if view["status"] == "active" and size:
            peers = f", {st['numSeeders']} seeders" if job["torrent"] and "numSeeders" in st else ""
            view["progress"] += (f", {human_size(int(st.get('downloadSpeed', 0)))}/s{peers}, "
                                 f"{st.get('connections', 0)} connections")

    def _past_room(self, job, size, done):
        """why `size` bytes of `job` do not fit, "" when they do. the bytes
        the other running downloads on the same drive still await count as
        taken: two that each fit alone filled the drive together."""
        # mb as human_size counts them, so the error names the limit as set
        cap = self.config.DOWNLOAD_MAX_MB << 20
        if size > cap:
            return f"its {human_size(size)} are past DOWNLOAD_MAX_MB ({human_size(cap)})"
        folder = Path(job["view"]["folder"])
        drive = folder.stat().st_dev
        others = 0
        for other in self._jobs.values():
            v = other["view"]
            if other is not job and v["status"] in ("active", "waiting", "paused") and other["started"]:
                try:
                    same = Path(v["folder"]).stat().st_dev == drive
                except OSError:
                    continue  # its folder is gone: it writes nothing more there
                others += max(0, v.get("size", 0) - v.get("done", 0)) if same else 0
        free = shutil.disk_usage(folder).free - (self.config.DOWNLOAD_KEEP_FREE_MB << 20) - others
        if size - done > free:
            taken = f", less the {human_size(others)} the other downloads there still await" if others else ""
            return (f"the {human_size(size - done)} still to come need more than the {human_size(max(0, free))} free "
                    f"on the drive less DOWNLOAD_KEEP_FREE_MB{taken}")
        return ""

    async def _out_of_room(self, job, why, status):
        """hold a torrent (paused, its files kept for a smaller select) or
        stop an http file that does not fit (_past_room)."""
        view = job["view"]
        if job["torrent"]:
            if status == "active":
                await self._call("forcePause", job["gid"])
            began = "before any byte of content" if not view.get("done") else "mid-way"
            view.update(status="held", error=f"held {began}: {why}; pick fewer files with download action select, "
                                             f"or raise DOWNLOAD_MAX_MB in config.py")
        else:
            await self._call("forceRemove", job["gid"])
            view.update(status="error", error=f"stopped: {why}; raise DOWNLOAD_MAX_MB in config.py for it")

    async def _finish(self, job):
        view = job["view"]
        folder = Path(view["folder"])

        def check():
            for f in view["files"]:
                path = folder / f["path"]
                if f["selected"] and path.is_file():
                    f["sha256"] = pinned.sha256_of(path)
                    f["flag"] = program_flag(path)
                    if os.name == "nt":
                        _mark_of_the_web(path, job["source"])

        await asyncio.to_thread(check)
        view["status"] = "complete"
        view["progress"] = f"{human_size(view['size'])} complete"
        try:
            await self._call("removeDownloadResult", job["gid"])
        except Aria2Error:
            pass  # aria2c no longer holds the result: nothing to clear
        log.info("downloads: %s complete, %s", job["id"], human_size(view["size"]))

    # -- records -------------------------------------------------------------

    def _write(self, job):
        state.write_json_atomic(self.jobs_dir / f"{job['id']}.json",
                                {**job, "pid": os.getpid(), "beat": time.time()})

    def _records(self):
        """every download's record, by id; this process's from memory."""
        records = {}
        for path in sorted(self.jobs_dir.glob("*.json")) if self.jobs_dir.is_dir() else []:
            try:
                record = state.read_json(path, RECORD_VERSION)
            except state.StateUnavailable as e:
                log.warning("downloads: %s cannot be read: %s", path.name, e)
                continue
            if record and record.get("id") == path.stem:
                records[path.stem] = record
        return {**records, **self._jobs}

    def _views(self):
        return [self._view(r) for r in self._records().values()]

    def _view(self, record):
        view = Download(**record["view"])
        if record["id"] not in self._jobs and view.status in RUNNING:
            if time.time() - record.get("beat", 0) > STALE_S:
                view.status, view.progress = "stopped", _share(view.done, view.size)
                view.notes.append("its weltsuche process ended; resume goes on from the partial files")
            else:
                view.notes.append(f"runs in another weltsuche process (pid {record.get('pid')})")
        if len(view.files) > FILES_SHOWN:
            view.notes.append(f"the first {FILES_SHOWN} of its {len(view.files)} files are listed")
            view.files = view.files[:FILES_SHOWN]
        for f in view.files:
            if f.flag:
                view.notes.append(f"file {f.index} ({f.path}) is {f.flag}")
        return view

    def _not_running(self, job_id):
        record = self._records().get(job_id)
        if record is None:
            return f"refused: no download with id {job_id!r}"
        view = self._view(record)
        if view.status in RUNNING:
            return f"refused: download {job_id} runs in another weltsuche process (pid {record.get('pid')})"
        return f"refused: download {job_id} is {view.status}"

    async def _take_over(self, job_id):
        """resume a stopped or failed download in this process: aria2c is
        given its source again and goes on from the partial files."""
        path = self.jobs_dir / f"{job_id}.json"
        with state.file_lock(path):
            record = self._records().get(job_id)
            if record is None:
                raise Refusal(f"refused: no download with id {job_id!r}")
            view = self._view(record)
            if view.status not in ("stopped", "error"):
                raise Refusal(self._not_running(job_id) if view.status in RUNNING else
                              f"refused: download {job_id} is {view.status}; a stopped or failed one resumes")
            # a torrent started before the switch went off
            if record["torrent"] and not self.config.TORRENTS_AND_ONION:
                raise Refusal(TORRENTS_OFF)
            pid, beat = record.get("pid"), record.get("beat", 0)
            if (view.status == "stopped" and pid != os.getpid() and time.time() - beat < HUNG_S
                    and proc.alive(pid)):
                # a process whose loop stalled past STALE_S still runs its aria2c: a second one would write the
                # same files
                raise Refusal(f"refused: download {job_id} belongs to weltsuche process {pid}, which still runs but "
                              f"has not refreshed it for {time.time() - beat:.0f} s; try again after {HUNG_S:.0f} s")
            notes = await self._up()
            gid = await self._call("addUri", [record["source"]], {"dir": record["view"]["folder"]})
            record = {**record, "gid": gid, "started": False}
            record["view"] = {**record["view"], "status": "metadata" if record["torrent"] else "waiting"}
            record["view"].pop("error", None)
            self._jobs[job_id] = record
            await asyncio.to_thread(self._write, record)
        self._ensure_watcher()
        await self._tick()
        view = self._view(record)
        view.notes = notes + view.notes
        return view

    async def _remove(self, job_id, delete_files):
        job = self._jobs.get(job_id)
        if job is None:
            record = self._records().get(job_id)
            if record is None:
                raise Refusal(f"refused: no download with id {job_id!r}")
            if self._view(record).status in RUNNING:
                raise Refusal(self._not_running(job_id))
            job = record
        elif job["view"]["status"] in RUNNING:
            async with self._tick_lock:
                for method in ("forceRemove", "removeDownloadResult"):
                    try:
                        await self._call(method, job["gid"])
                    except Aria2Error:
                        pass  # gone already, or no result yet to clear: the download is out of aria2c either way
        self._jobs.pop(job_id, None)
        folder = Path(job["view"]["folder"])
        await asyncio.to_thread((self.jobs_dir / f"{job_id}.json").unlink, missing_ok=True)
        view = Download(id=job_id, source=job["source"], status="removed", folder=str(folder))
        if delete_files:
            gone = await asyncio.to_thread(_delete, folder, [f["path"] for f in job["view"].get("files", [])],
                                           job.get("made_folder", False))
            view.notes.append(f"{gone} of its files deleted" + (", and the folder made for it" if
                                                                  not folder.exists() else ""))
        else:
            view.notes.append(f"its files stay in {folder}")
        return view


def _delete(folder, paths, made_folder):
    """delete the download's own files in `folder` and aria2c's control
    files next to them, never anything else there (the caller may have
    picked a folder that holds other files); the folder too when this
    module made it and it is empty then. the number of files deleted."""
    gone = 0
    for rel in paths:
        path = folder / rel
        # a path the torrent names that leads out of the folder is not touched
        if not path.resolve().is_relative_to(folder.resolve()):
            continue
        for p in (path, path.with_name(path.name + ".aria2")):
            if p.is_file():
                p.unlink()
                gone += p == path
        for parent in path.parents:
            if parent == folder or not parent.is_relative_to(folder):
                break
            try:
                parent.rmdir()  # a torrent's own subfolder, once empty
            except OSError:
                break  # not empty: other files of the caller's stay
    if made_folder:
        try:
            folder.rmdir()
        except OSError:
            pass  # not empty: other files stay, and so does the folder
    return gone


def _check_id(job_id):
    """Refusal unless `job_id` has the shape add gives (it names a record file)."""
    if not isinstance(job_id, str) or not re.fullmatch(r"[0-9a-f]{8}", job_id):
        raise Refusal(f"refused: no download with id {job_id!r}; ids are 8 hex characters, as download answers")


def _local_folder(folder):
    """the absolute folder on this machine that `folder` names, resolved;
    Refusal for a relative path and for a network or device path (\\\\host\\share,
    //host/share, \\\\?\\ and \\\\.\\), judged by its text before any call could
    reach out to that host."""
    text = str(folder).strip()
    if text[:2] in ("\\\\", "//", "\\/", "/\\"):
        raise Refusal(f"refused: folder must be a folder on this machine, not a network or device path ({text!r})")
    path = Path(text).expanduser()
    if not path.is_absolute():
        raise Refusal(f"refused: folder must be an absolute path, not {text!r}")
    resolved = path.resolve()
    # a link in the path can lead to a share as well
    if str(resolved)[:2] in ("\\\\", "//"):
        raise Refusal(f"refused: folder {text!r} leads to a network or device path ({resolved})")
    return resolved


async def _vetted_trackers(magnet):
    """(the magnet link without its trackers (tr=) on hosts this machine
    must not send to, notes naming those dropped): aria2c announces to
    every tracker of a magnet, and a tracker on the local network or this
    machine would be sent requests there. a tracker whose name does not
    resolve stays: aria2c cannot reach it either.
    shortcut: names are checked once here; a name that resolves elsewhere
    when aria2c asks (dns rebinding) and the trackers inside a .torrent are
    not, until aria2c's traffic goes through a vetting proxy (TODO.md)."""
    head, _, query = magnet.partition("?")
    kept, dropped = [], []
    for pair in query.split("&"):
        name, _, value = pair.partition("=")
        if name.lower() == "tr":
            tracker = unquote(value)
            try:
                parts = urlsplit(tracker)
                if parts.scheme not in ("http", "https", "udp") or not parts.hostname:
                    raise net.UnsafeUrl(f"{tracker}: not an http, https or udp tracker")
                await net.vet_url(f"http://{parts.netloc}/")
            except (net.UnsafeUrl, ValueError) as e:
                dropped.append(f"tracker {tracker[:120]} left out of the magnet link: {e}")
                continue
            except RequestException:
                pass  # a name that does not resolve here: aria2c's own lookup fails as well
        kept.append(pair)
    return f"{head}?{'&'.join(kept)}", dropped


def _write_private(path, text):
    """`text` into `path`, readable by this user alone (0600 where the system has modes)."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    if os.name != "nt":
        os.chmod(path, 0o600)  # a file left from before keeps the mode it had: os.open's mode is for new files


def _mark_of_the_web(path, source):
    """windows' mark of the web on a finished file, as a browser writes it
    (zone 3, the internet): smartscreen and office's protected view then
    treat it as downloaded. a drive without alternate data streams (fat32,
    exfat) takes no mark; that is logged, and the file's `flag` still warns
    of a program."""
    lines = ["[ZoneTransfer]", "ZoneId=3"]
    if source.startswith(("http://", "https://")):
        lines.append(f"HostUrl={source}")
    try:
        # newline="": text mode on windows wrote each \r\n as \r\r\n
        with open(f"{path}:Zone.Identifier", "w", encoding="utf-8", newline="") as f:
            f.write("\r\n".join(lines) + "\r\n")
    except OSError as e:
        log.warning("downloads: %s takes no mark of the web: %s", path, e)


def _share(done, size):
    return f"{human_size(done)} of {human_size(size)} ({100 * done // size}%)" if size else ""


def _relative(path, folder):
    try:
        return Path(path).relative_to(folder).as_posix()
    except ValueError:
        return Path(path).name
