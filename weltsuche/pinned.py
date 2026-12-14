"""programs weltsuche downloads on first use, tor (tor.py) and aria2c
(downloads.py): an archive from a pinned address, checked against its pinned
sha256, unpacked into a folder of its own and recorded in bundle.json, so a
later start finds it in place and downloads nothing."""

import asyncio
import hashlib
import logging
import os
import platform
import re
import shutil
import sys
import tarfile
import time
import zipfile
from dataclasses import dataclass
from pathlib import Path

from curl_cffi.requests import AsyncSession
from curl_cffi.requests.exceptions import RequestException

from . import net, state

log = logging.getLogger("weltsuche.pinned")

RECORD_VERSION = 1

# a folder of root that a pin names its version by ("1.37.0", "16.0.3")
_VERSION = re.compile(r"\d+(?:\.\d+)+")
# what a kill in the middle of ensure leaves: the archive and the staging folder
_LEFTOVER = re.compile(r"\..+\.\d+\.part|\.unpack-\d+")
# the name an older pin's folder is moved aside under before it is removed
_TRASH = ".trash-"


def platform_key(system=None, machine=None):
    """(os, cpu) as the builds name them, for this machine by default."""
    system = (system or sys.platform).lower()
    os_name = "windows" if system.startswith("win") else "macos" if system == "darwin" else \
        "linux" if system.startswith("linux") else system
    cpu = (machine or platform.machine()).lower()
    cpu = {"amd64": "x86_64", "x64": "x86_64", "arm64": "aarch64"}.get(cpu, cpu)
    return os_name, cpu


class Refusal(Exception):
    """a failure whose message is the reply's error, as it is: a program is
    downloading, starting or broken; an onion address is flagged; the abuse
    list is not usable (onion.py)."""


@dataclass(frozen=True)
class Build:
    """one platform's archive of a program."""
    what: str  # the program as messages name it: "the tor bundle"
    long_name: str  # as the first use's note names it: "the tor expert bundle 16.0.3"
    file: str  # the archive's file name, .tar.gz or .zip
    sha256: str
    sources: tuple[str, ...]  # the folders the archive is in, tried in order
    program: str  # the program's path inside the unpacked archive
    folder: str  # the folder of root it is unpacked into: the version
    max_bytes: int
    hint: str = ""  # what the caller can do instead when the download fails


class Pinned:
    """a program in `root` (a folder of the data directory), downloaded,
    checked and unpacked on first use. a subclass names its build."""

    def __init__(self, config, root, http):
        self.config = config
        self.root = Path(root)
        self.http = http
        self.record_path = self.root / "bundle.json"
        self._tidied = False

    def build(self) -> Build:
        """this machine's build; Refusal for a platform there is none for."""
        raise NotImplementedError

    def program(self):
        """the program of the unpacked archive, or None when this build is
        not unpacked (or its record names another archive)."""
        try:
            record = state.read_json(self.record_path, RECORD_VERSION)
        except state.StateUnavailable as e:
            raise Refusal(f"refused: the record of {self.build().what} cannot be read: {e}") from e
        build = self.build()
        if not record or record.get("file") != build.file or record.get("sha256") != build.sha256:
            return None
        exe = self._exe(build)
        return exe if exe.is_file() else None

    def _exe(self, build):
        return self.root / build.folder / build.program

    async def ensure(self):
        """(the program, what was done: "" when it was in place, else a line
        on the download). Refusal naming the failed step."""
        exe = await asyncio.to_thread(self.program)
        if exe is not None:
            await self._tidy()
            return exe, ""
        build = self.build()
        self.root.mkdir(parents=True, exist_ok=True)
        # a kill mid-download left its .part and .unpack-* until some later download got through (2026-12-11)
        await self._tidy()
        archive = self.root / f".{build.file}.{os.getpid()}.part"
        started = time.monotonic()
        try:
            url, size = await self._download(build.file, archive)
            got = await asyncio.to_thread(sha256_of, archive)
            if got != build.sha256:
                raise Refusal(f"refused: {build.what} from {url} does not match its pinned sha256 (got {got}, want "
                              f"{build.sha256}); nothing was unpacked")
            await asyncio.to_thread(self._unpack, archive)
        finally:
            archive.unlink(missing_ok=True)
        # the unpacked file itself: program() also wants the record, written below
        exe = self._exe(build)
        if not exe.is_file():
            raise Refusal(f"refused: {build.what} {build.file} unpacked, but holds no program at {build.program}")
        await asyncio.to_thread(state.write_json_atomic, self.record_path, {
            "version": RECORD_VERSION, "bundle": build.folder, "file": build.file, "sha256": build.sha256,
            "url": url, "bytes": size, "unpacked": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())})
        note = (f"first use: downloaded {build.long_name} ({size / 1e6:.1f} mb, sha256 checked) from {url} into "
                f"{self.root.name}/ in the data directory in {time.monotonic() - started:.0f}s")
        log.info("%s: %s", self.root.name, note)
        return exe, note

    async def _tidy(self):
        """sweep root once per process: once the program is found in place,
        or before it is downloaded."""
        if not self._tidied:
            self._tidied = True
            await asyncio.to_thread(sweep, self.root, self.build().folder)

    async def _download(self, name, archive):
        """(url, bytes) of the archive `name` written to `archive`, from the
        first of the build's sources that has it."""
        build = self.build()
        failures = []
        headers = self.http.headers("en")
        async with AsyncSession(impersonate=self.config.IMPERSONATE, timeout=self.config.TIMEOUT_S,
                                trust_env=False, allow_redirects=True) as session:
            for source in build.sources:
                url = source + name
                try:
                    resp = await session.get(url, headers=headers, stream=True)
                    try:
                        if resp.status_code != 200:
                            failures.append(f"{url}: http {resp.status_code}")
                            continue
                        with open(archive, "wb") as fh:
                            size, cut = await net._read(resp, build.max_bytes, self.config.TIMEOUT_S, fh)
                    finally:
                        await net._close(resp, url)
                except RequestException as e:
                    failures.append(f"{url}: {net.describe(e)}")
                    continue
                if cut:
                    failures.append(f"{url}: {cut}")
                    continue
                return url, size
        raise Refusal(f"network error: {build.long_name} could not be downloaded: {'; '.join(failures)}; try again "
                      f"later{', ' + build.hint if build.hint else ''}")

    def _unpack(self, archive):
        """unpack `archive` into its folder of root, through a folder of its
        own first: a second process unpacking at the same time, or a kill
        mid-way, never leaves a half program in place."""
        build = self.build()
        staging = self.root / f".unpack-{os.getpid()}"
        target = self.root / build.folder
        shutil.rmtree(staging, ignore_errors=True)
        try:
            if build.file.endswith(".zip"):
                _unzip(archive, staging)
            else:
                with tarfile.open(archive, "r:gz") as tar:
                    # "data": no absolute paths, no links out of the folder, no
                    # device files, whatever the archive holds
                    tar.extractall(staging, filter="data")
        except (tarfile.TarError, zipfile.BadZipFile, OSError, EOFError) as e:
            shutil.rmtree(staging, ignore_errors=True)
            raise Refusal(f"refused: {build.what} does not unpack: {type(e).__name__}: {e}") from e
        if target.exists():
            if self._exe(build).is_file():
                # a parallel unpack of the same checked archive put it there whole (os.replace below), and its
                # program may be running: deleting a running program fails half-way on windows and broke the folder
                shutil.rmtree(staging, ignore_errors=True)
                return
            shutil.rmtree(target, ignore_errors=True)  # one without its program is no whole unpack
        try:
            os.replace(staging, target)
        except OSError:
            if not target.is_dir():
                raise
            shutil.rmtree(staging, ignore_errors=True)  # another process put the same program there first


def _unzip(archive, folder):
    """a zip into `folder`, each file with the mode the archive gives it:
    zipfile keeps no exec bit, and the linux builds of aria2c carry 0755.
    zipfile itself drops absolute paths and ".." from the names."""
    with zipfile.ZipFile(archive) as z:
        for info in z.infolist():
            path = Path(z.extract(info, folder))
            mode = (info.external_attr >> 16) & 0o777
            if mode and not info.is_dir():
                os.chmod(path, mode)


def sweep(root, current):
    """remove from `root` what earlier pins and cut-short downloads left:
    the folders of pins older than `current` (once no program in them runs),
    the ones moved aside for that before, and the archives and staging
    folders of downloads older than state.STALE_TMP_S. a folder of a newer
    pin stays, for the newer weltsuche that may share the data directory.
    nothing else in root is touched; a failure is logged and a later start
    tries again."""
    # a pin bump kept the old version folder, and a kill kept .part and .unpack-* leftovers, for good (2026-12-10)
    root = Path(root)
    try:
        entries = list(root.iterdir())
    except OSError as e:
        log.warning("%s: could not look for leftovers (%s)", root.name, e)
        return
    newest = _version(current)
    for path in entries:
        name = path.name
        try:
            if not state.own_child(root, path):
                continue
            if _LEFTOVER.fullmatch(name):
                if not state.stale(path):
                    continue
                if path.is_dir():
                    shutil.rmtree(path)
                else:
                    path.unlink()
                continue
            version = _version(name)
            older = newest is not None and version is not None and version < newest
            if not path.is_dir() or not (older or name.startswith(_TRASH)):
                continue
            if _busy(path):
                log.info("%s: %s stays, a program in it runs", root.name, name)
                continue
            if older:
                # moved aside first: no start finds a half-removed folder under the pin's name
                aside = root / f"{_TRASH}{os.getpid()}-{name}"
                os.rename(path, aside)
                path = aside
            shutil.rmtree(path)
            log.info("%s: removed %s", root.name, name)
        except FileNotFoundError:
            continue  # another process's sweep took it first
        except OSError as e:
            log.warning("%s: could not remove %s (%s); a later start tries again", root.name, name, e)


def _version(name):
    return tuple(int(part) for part in name.split(".")) if _VERSION.fullmatch(name) else None


def _busy(folder):
    """whether a file in `folder` cannot be opened for writing, which windows
    and linux refuse for a running program (windows for a loaded library
    too). renaming the folder tells nothing: windows renamed one whose
    program was running (measured 2026-12-10)."""
    for top, dirs, files in os.walk(folder):
        dirs[:] = [d for d in dirs if not (os.path.islink(sub := os.path.join(top, d)) or os.path.isjunction(sub))]
        for file in files:
            path = os.path.join(top, file)
            if os.path.islink(path):
                continue
            try:
                os.close(os.open(path, os.O_RDWR))  # opened and closed, nothing written
            except OSError:
                return True
    return False


def sha256_of(path):
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()
