"""the stored copies on disk: the zip of file contents, the index, loading,
publishing and pruning."""

import hashlib
import logging
import os
import re
import secrets
import threading
import time
import zipfile
from collections import Counter, OrderedDict
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from .. import state
from .limits import DISK_BUDGET_BYTES, KEEP_S, REPLACE_RETRY_S, STORE_VERSION
from .models import _Failed

log = logging.getLogger("weltsuche.repo")


def _is_binary(data):
    return b"\0" in data[:8192]


class _Writer:
    """file contents into a zip, each once, named by its git blob id; a
    binary one carries the member comment "b"."""

    def __init__(self, path):
        self.path = Path(path)
        self.zip = zipfile.ZipFile(self.path, "w", allowZip64=True)
        self.ids = {}
        self.bytes = 0

    def put(self, oid, data):
        if oid in self.ids:
            return
        binary = _is_binary(data)
        info = zipfile.ZipInfo(oid, date_time=(1980, 1, 1, 0, 0, 0))
        info.compress_type = zipfile.ZIP_DEFLATED
        info.comment = b"b" if binary else b""
        self.zip.writestr(info, data, compresslevel=1)
        self.ids[oid] = (len(data), binary)
        self.bytes += len(data)

    def close(self):
        self.zip.close()


@dataclass(frozen=True)
class _Entry:
    path: str
    size: int
    oid: str
    kind: str  # f text, b binary, o not kept, l link, s submodule
    target: str = ""


class _Store:
    """a stored copy: its index (parsed once per change of the file) and the
    zips that hold the contents (the main one, and for a big repository the
    blobs fetched since)."""

    def __init__(self, folder, index, extra):
        self.folder = Path(folder)
        self.meta = {k: v for k, v in index.items() if k != "files"}
        self.entries = [_Entry(*e) for e in index["files"]]
        self.by_path = {e.path: e for e in self.entries}
        self.extra = extra  # id -> (zip name, size, binary) of blobs fetched later
        self._dirs = None

    @property
    def listing_only(self):
        return bool(self.meta.get("listing_only"))

    def has(self, oid):
        return bool(oid) and oid in self.extra

    def size_of(self, e):
        if e.size >= 0:
            return e.size
        got = self.extra.get(e.oid)
        return got[1] if got else -1

    def kind_of(self, e):
        """an entry's kind, the blobs fetched since counted in."""
        if e.kind == "o" and e.oid in self.extra:
            return "b" if self.extra[e.oid][2] else "f"
        return e.kind

    def open(self):
        return _Reader(self)

    def dirs(self):
        """({folder: (subfolders, file entries)}, {folder: (files, bytes,
        files of unknown size)}), made once per store."""
        if self._dirs is None:
            # each folder of a path is a slice of it, found by its slashes:
            # joining the parts again for every level was quadratic in the
            # depth (2026-11-24)
            children = {"": (set(), [])}
            count, size, unknown = Counter(), Counter(), Counter()
            for e in self.entries:
                path, n = e.path, self.size_of(e)
                parent, cut, folders = "", path.find("/"), [""]
                while cut >= 0:
                    d = path[:cut]
                    if d not in children:
                        children[d] = (set(), [])
                        children[parent][0].add(d)
                    folders.append(d)
                    parent, cut = d, path.find("/", cut + 1)
                children[parent][1].append(e)
                for d in folders:
                    count[d] += 1
                    if n >= 0:
                        size[d] += n
                    else:
                        unknown[d] += 1
            self._dirs = ({d: (sorted(sub), files) for d, (sub, files) in children.items()},
                          {d: (count[d], size[d], unknown[d]) for d in count})
        return self._dirs


class _Reader:
    """the store's zips, opened for one action in its worker thread."""

    def __init__(self, store):
        self.store = store
        self.zips = {}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        for z in self.zips.values():
            z.close()
        self.zips.clear()

    def blob(self, oid):
        """the bytes of a blob; None when no zip holds it."""
        if not oid:
            return None
        names = [n for n in (self.store.meta.get("store"), (self.store.extra.get(oid) or ("",))[0]) if n]
        for name in names:
            z = self.zips.get(name)
            if z is None:
                try:
                    z = self.zips[name] = zipfile.ZipFile(self.store.folder / name)
                except FileNotFoundError:
                    # a download with fresh=true replaced this copy meanwhile:
                    # the file reads as missing, and the reply says so
                    continue
            try:
                return z.read(oid)
            except KeyError:
                continue
        return None


_STORES = OrderedDict()
_STORES_LOCK = threading.Lock()


def _ext(path):
    return PurePosixPath(path).suffix.lower()


def _slug(key):
    base = re.sub(r"[^A-Za-z0-9._-]+", "_", key.split("|", 1)[-1])[:72].strip("._")
    return f"{base}-{hashlib.sha1(key.encode()).hexdigest()[:10]}"


def load_store(folder):
    """the _Store of a folder; None when it has no readable index of this
    version (an older version is discarded and downloaded again). cached
    per process while the index and the fetched-blob zips stay as they are."""
    folder = Path(folder)
    index_path = folder / "index.json"
    try:
        mtime = index_path.stat().st_mtime_ns
        extras = sorted(folder.glob("blobs-*.zip"))
        sig = (mtime, tuple((p.name, p.stat().st_size) for p in extras))
    except OSError:
        return None  # no index yet, or a zip pruned while it was listed: as no stored copy
    with _STORES_LOCK:
        hit = _STORES.get(str(folder))
        if hit is not None and hit[0] == sig:
            _STORES.move_to_end(str(folder))
            return hit[1]
    try:
        index = state.read_json(index_path, STORE_VERSION)
    except state.StateUnavailable as e:
        log.warning("repo: %s unreadable (%s); downloading again", index_path, e)
        return None
    if index is None or not isinstance(index.get("files"), list):
        return None
    if index.get("store") and not (folder / index["store"]).exists():
        log.warning("repo: %s names %s, which is gone; downloading again", index_path, index["store"])
        return None
    extra = {}
    for p in extras:
        try:
            with zipfile.ZipFile(p) as z:
                for info in z.infolist():
                    extra[info.filename] = (p.name, info.file_size, info.comment == b"b")
        except (zipfile.BadZipFile, OSError) as e:
            # a zip still being written by another process, or a broken one:
            # its blobs are fetched again when needed
            log.info("repo: skipping %s (%s)", p.name, e)
    store = _Store(folder, index, extra)
    with _STORES_LOCK:
        _STORES[str(folder)] = (sig, store)
        while len(_STORES) > 6:
            _STORES.popitem(last=False)
    return store


def publish(folder, fields, notes, zip_tmp, meta):
    """move the new zip into place and write the index; the zips of the copy
    it replaces are deleted unless another process holds one open."""
    folder = Path(folder)
    name = ""
    index = {"version": STORE_VERSION, **meta, **fields, "store": "", "created": time.time(),
             "notes": [*meta.get("notes", []), *notes]}
    try:
        if zip_tmp is not None:
            name = f"files-{int(time.time())}-{secrets.token_hex(3)}.zip"
            _replace(zip_tmp, folder / name)
        index["store"] = name
        state.write_json_atomic(folder / "index.json", index)
    except OSError as e:
        raise _Failed(f"the stored copy could not be written ({type(e).__name__}: {e}); call again") from None
    _checked(folder)
    for old in [*folder.glob("files-*.zip"), *folder.glob("blobs-*.zip")]:
        if old.name != name:
            try:
                old.unlink()
            except OSError:
                pass  # another process reads it right now; prune removes it once it is free
    with _STORES_LOCK:
        _STORES.pop(str(folder), None)
    return load_store(folder)


def _checked(folder):
    """note that the host confirmed this copy just now (its age restarts)."""
    try:
        (Path(folder) / "checked").touch()
    except OSError as e:
        log.info("repo: could not mark %s as checked (%s); it is checked again sooner", folder, e)


def _age(store):
    """seconds since the copy was downloaded or the host last confirmed it."""
    try:
        checked = (store.folder / "checked").stat().st_mtime
    except OSError:
        checked = 0.0
    return time.time() - max(float(store.meta.get("created") or 0), checked)


def _replace(src, dst):
    """os.replace, retried for REPLACE_RETRY_S: on windows a virus scanner
    or the search indexer opens a file the moment it is written, and the
    move fails with a sharing violation until it lets go (an internal error
    before 2026-11-24)."""
    ends, delay = time.monotonic() + REPLACE_RETRY_S, 0.02
    while True:
        try:
            return os.replace(src, dst)
        except PermissionError:
            if time.monotonic() > ends:
                raise
            time.sleep(delay)
            delay = min(delay * 2, 0.25)


def _used(folder):
    """mark a stored copy as used: prune deletes the least recently used. a
    file of its own: touching index.json changed the signature load_store
    keys its cache on, so every reuse parsed the index again (2026-11-24)."""
    try:
        (Path(folder) / "used").touch()
    except OSError:
        pass  # only the pruning order suffers


def _last_use(d, files):
    stamps = [p.stat().st_mtime for p in (d / "index.json", d / "used") if p.exists()]
    return max(stamps) if stamps else max((p.stat().st_mtime for p in files), default=0)


_LAST_PRUNE = [0.0]

# what prune may delete: folders named as _slug names them, and in them the
# files this module writes (the index, its marks, the zips, temp files of a
# download and of an atomic json write)
_STORE_DIR = re.compile(r"[A-Za-z0-9._-]*-[0-9a-f]{10}")
_STORE_FILE = re.compile(r"index\.json|checked|used|(?:files|blobs)-\d+-[0-9a-f]{6}\.zip|\.[0-9a-f]{12}\.[a-z]+\.tmp"
                         r"|\.tmp-[^/\\]*\.json")


def _own_folder(root, d):
    """whether `d` is a stored copy this module made: a real folder right
    under `root` (no link or junction that leads elsewhere) with a name of
    _slug's. a junction planted in repos/ made prune empty the folder it
    pointed to (2026-11-24)."""
    try:
        if d.is_symlink() or (hasattr(d, "is_junction") and d.is_junction()) or not d.is_dir():
            return False
        return bool(_STORE_DIR.fullmatch(d.name)) and d.resolve().parent == root.resolve()
    except OSError:
        return False


def _own_files(d):
    """the files of a stored copy that this module wrote: regular files (no
    links) with the names it gives them."""
    return [p for p in d.iterdir() if _STORE_FILE.fullmatch(p.name) and p.is_file() and not p.is_symlink()]


def prune(root, now=None):
    """delete stored copies unused for KEEP_S, then the least recently used
    until all fit DISK_BUDGET_BYTES, and the leftovers of killed downloads.
    only what this module made is deleted (_own_folder, _own_files); a
    folder that holds anything else keeps it, and stays. returns how many
    folders went."""
    now = now or time.time()
    root = Path(root)
    if not root.exists():
        return 0
    folders = []
    for d in root.iterdir():
        if not _own_folder(root, d):
            continue
        try:
            busy = False
            for tmp in [p for p in _own_files(d) if p.name.endswith(".tmp")]:
                if now - tmp.stat().st_mtime > 3600:
                    tmp.unlink()
                else:
                    busy = True  # a download into this folder is running
            if busy:
                continue
            files = _own_files(d)
            size = sum(p.stat().st_size for p in files)
            used = _last_use(d, files)
        except OSError:
            continue  # being written by another process right now
        folders.append((used, size, d))
    folders.sort()
    total, gone = sum(f[1] for f in folders), 0
    for used, size, d in folders:
        if now - used <= KEEP_S and total <= DISK_BUDGET_BYTES:
            continue
        try:
            for p in _own_files(d):
                p.unlink()
            d.rmdir()
            total -= size
            gone += 1
        except OSError as e:
            log.info("repo: could not prune %s (%s)", d.name, e)
    return gone
