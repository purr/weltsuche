"""a git pack read: objects and deltas within their caps, commits and trees,
the tree of a commit walked into a listing, the blobs into the store's zip."""

import hashlib
import mmap
import re
import zipfile
import zlib
from collections import OrderedDict
from datetime import datetime, timedelta, timezone

from .limits import (
    INFLATE_MIN_BUDGET, INFLATE_RATIO, MAX_BLOB_BYTES, MAX_FETCH_BLOB_BYTES, MAX_FILES, MAX_LISTING_CHARS,
    MAX_OBJECT_BYTES, MAX_PACK_OBJECTS, MAX_PATH_CHARS, MAX_STORE_BYTES, MAX_TREE_DEPTH, MAX_TREE_VISITS,
)
from .models import Commit, PackError, _TooLarge
from .store import _Writer


_COMMIT, _TREE, _BLOB, _TAG, _OFS_DELTA, _REF_DELTA = 1, 2, 3, 4, 6, 7
_TYPE_NAME = {_COMMIT: b"commit", _TREE: b"tree", _BLOB: b"blob", _TAG: b"tag"}


def git_id(kind, data):
    """the git object id of `data` as an object of `kind` (1 commit, 2
    tree, 3 blob, 4 tag)."""
    h = hashlib.sha1(_TYPE_NAME[kind] + b" " + str(len(data)).encode() + b"\0")
    h.update(data)
    return h.hexdigest()


def apply_delta(base, delta, limit=None):
    """git's delta format: source and target size, then copy (from the base)
    and insert (literal) instructions. the result never grows past the size
    the delta announced (one copy instruction byte copies 64 kb, so a delta
    could otherwise make gigabytes before its size was checked), and a
    target past `limit` is _TooLarge before anything is made."""
    pos, n = 0, len(delta)

    def varint():
        nonlocal pos
        value = shift = 0
        while True:
            c = delta[pos]
            pos += 1
            value |= (c & 0x7F) << shift
            shift += 7
            if not c & 0x80:
                return value

    try:
        src_size, dst_size = varint(), varint()
        if src_size != len(base):
            raise PackError(f"a delta for a {src_size}-byte base was given {len(base)} bytes")
        if limit is not None and dst_size > limit:
            raise _TooLarge(f"a delta makes {dst_size:,} bytes")
        out = bytearray()
        while pos < n:
            op = delta[pos]
            pos += 1
            if op & 0x80:
                offset = size = 0
                for i in range(4):
                    if op & (1 << i):
                        offset |= delta[pos] << (8 * i)
                        pos += 1
                for i in range(3):
                    if op & (0x10 << i):
                        size |= delta[pos] << (8 * i)
                        pos += 1
                size = size or 0x10000
                if offset + size > len(base):
                    raise PackError("a delta copies past the end of its base")
                if len(out) + size > dst_size:
                    raise PackError(f"a delta writes past the {dst_size:,} bytes it announced")
                out += base[offset:offset + size]
            elif op:
                if len(out) + op > dst_size:
                    raise PackError(f"a delta writes past the {dst_size:,} bytes it announced")
                out += delta[pos:pos + op]
                pos += op
            else:
                raise PackError("a delta holds the reserved instruction 0")
    except IndexError:
        raise PackError("a delta is cut off") from None
    if len(out) != dst_size:
        raise PackError(f"a delta made {len(out)} bytes, not the {dst_size} it announced")
    return bytes(out)


class PackReader:
    """the objects of a git pack (version 2 or 3), deltas applied. `scan`
    reads every object once, in pack order, and hands each to a callback
    with its id; a delta's base comes from a cache of recent objects or is
    read again. ids are computed here (sha-1 of the object), so a pack
    needs no .idx file."""

    CACHE_BYTES = 96 << 20
    # git itself refuses deltas deeper than 4095
    MAX_CHAIN = 5000

    def __init__(self, buf, *, max_object=None, stop=None, budget=None):
        self.buf = buf
        if len(buf) < 32 or bytes(buf[:4]) != b"PACK":
            raise PackError("not a git pack (no PACK header)")
        version = int.from_bytes(buf[4:8], "big")
        if version not in (2, 3):
            raise PackError(f"pack version {version}; this reader knows 2 and 3")
        self.count = int.from_bytes(buf[8:12], "big")
        if self.count > MAX_PACK_OBJECTS:
            raise PackError(f"the pack holds {self.count:,} objects, more than the {MAX_PACK_OBJECTS:,} read here")
        self.at = {}       # offset -> (type, base, data offset, size)
        self.ids = {}      # object id -> offset
        self.cache = OrderedDict()
        self.cached = 0
        self.end = 12
        # objects bigger than this are inflated only to find their end, and
        # left out with every delta made from them (`dropped`, offsets)
        self.max_object = MAX_OBJECT_BYTES if max_object is None else max_object
        self.dropped = set()
        self.stop = stop
        # every byte inflated or made by a delta counts: past the budget the
        # scan stops, named, instead of inflating a bomb for minutes
        self.budget = max(INFLATE_MIN_BUDGET, INFLATE_RATIO * len(buf)) if budget is None else budget
        self.work = 0

    def _check(self, produced=0):
        self.work += produced
        if self.work > self.budget:
            raise PackError(f"the pack inflates to more than {self.budget / 1e9:.1f} gb, past what a pack of "
                            f"{len(self.buf) / 1e6:.1f} mb holds (a decompression bomb?); stopped")
        if self.stop is not None and self.stop.is_set():
            raise PackError("stopped")

    def _header(self, pos):
        buf, start = self.buf, pos
        c = buf[pos]
        pos += 1
        kind, size, shift = (c >> 4) & 7, c & 0x0F, 4
        while c & 0x80:
            c = buf[pos]
            pos += 1
            size |= (c & 0x7F) << shift
            shift += 7
        base = None
        if kind == _OFS_DELTA:
            c = buf[pos]
            pos += 1
            back = c & 0x7F
            while c & 0x80:
                c = buf[pos]
                pos += 1
                back = ((back + 1) << 7) | (c & 0x7F)
            base = start - back
            if not 12 <= base < start:
                raise PackError(f"the delta at byte {start} points outside the pack")
        elif kind == _REF_DELTA:
            base = bytes(buf[pos:pos + 20]).hex()
            pos += 20
        elif kind not in _TYPE_NAME:
            raise PackError(f"object type {kind} at byte {start}")
        return kind, base, pos, size

    def _inflate(self, pos, size, keep=True):
        """(data, end) of the zlib stream at `pos`, which must inflate to
        exactly `size` bytes. never more than `size` is made (zeros
        declared as 10 bytes inflated whole before, 150 mb held for a
        145 kb object, 2026-11-24), and output comes a few megabytes at a
        time; with keep=False it is only counted (data None)."""
        d = zlib.decompressobj()
        step = size + 64 if size < (1 << 20) else (1 << 20)
        parts, start, got, pending = [], pos, 0, b""
        try:
            while True:
                if not pending:
                    pending = self.buf[pos:pos + step]
                    if not pending:
                        raise PackError(f"the object at byte {start} is cut off")
                    pos += len(pending)
                    step = max(step, 1 << 16)
                before = len(pending)
                # max_length 0 means unlimited to zlib: always ask for one more
                data = d.decompress(pending, min(size - got, 4 << 20) + 1)
                pending = d.unconsumed_tail
                got += len(data)
                if got > size:
                    raise PackError(f"the object at byte {start} inflates past the {size:,} bytes it declares")
                self._check(len(data))
                if keep:
                    parts.append(data)
                if d.eof:
                    pos -= len(d.unused_data)
                    break
                if not data and len(pending) == before:
                    raise PackError(f"the object at byte {start} does not inflate")
        except zlib.error as e:
            raise PackError(f"the object at byte {start} does not inflate ({e})") from None
        if got != size:
            raise PackError(f"the object at byte {start} inflates to {got} bytes, not {size}")
        return (b"".join(parts) if keep else None), pos

    def _remember(self, offset, item):
        if offset in self.cache:
            return
        self.cache[offset] = item
        self.cached += len(item[1])
        while self.cached > self.CACHE_BYTES and len(self.cache) > 1:
            _, (_, old) = self.cache.popitem(last=False)
            self.cached -= len(old)

    def content(self, offset):
        """(type, data) of the object at `offset`, its delta chain applied."""
        chain, cur = [], offset
        while True:
            hit = self.cache.get(cur)
            if hit is not None:
                self.cache.move_to_end(cur)
                break
            if cur in self.dropped:
                raise _TooLarge(f"its base at byte {cur} was too big to keep")
            item = self.at.get(cur)
            if item is None:
                # an offset delta that points into the middle of an object
                # (a KeyError, reported as a weltsuche bug, before 2026-11-24)
                raise PackError(f"a delta names byte {cur} as its base, where no object starts")
            kind, base, data_at, size = item
            if kind in (_OFS_DELTA, _REF_DELTA):
                chain.append(cur)
                if len(chain) > self.MAX_CHAIN:
                    raise PackError(f"a delta chain longer than {self.MAX_CHAIN:,} (a loop in the pack)")
                cur = base if kind == _OFS_DELTA else self.ids.get(base)
                if cur is None:
                    raise PackError(f"the delta base {base} is not in the pack (a thin pack)")
                continue
            hit = (kind, self._inflate(data_at, size)[0])
            self._remember(cur, hit)
            break
        kind, data = hit
        for off in reversed(chain):
            _, _, data_at, size = self.at[off]
            data = apply_delta(data, self._inflate(data_at, size)[0], self.max_object)
            self._check(len(data))
            self._remember(off, (kind, data))
        return kind, data

    def scan(self, on_object, stop=None):
        """call on_object(id, type, data) for every object; returns how many.
        an object past max_object is left out (`dropped`), and so is every
        delta made from it."""
        if stop is not None:
            self.stop = stop
        pos, pending, seen = 12, [], 0
        try:
            for i in range(self.count):
                if i % 64 == 0:
                    self._check()
                start = pos
                kind, base, data_at, size = self._header(pos)
                self.at[start] = (kind, base, data_at, size)
                big = kind in _TYPE_NAME and size > self.max_object
                raw, pos = self._inflate(data_at, size, keep=not big)
                if big:
                    self.dropped.add(start)
                    continue
                if kind == _REF_DELTA and base not in self.ids:
                    pending.append((start, raw))
                    continue
                if kind in (_OFS_DELTA, _REF_DELTA):
                    try:
                        bkind, bdata = self.content(base if kind == _OFS_DELTA else self.ids[base])
                        raw = apply_delta(bdata, raw, self.max_object)
                    except _TooLarge:
                        self.dropped.add(start)
                        continue
                    kind = bkind
                    self._check(len(raw))
                self._found(start, kind, raw, on_object)
                seen += 1
        except (IndexError, ValueError, OverflowError) as e:
            raise PackError(f"the pack is cut off or malformed ({type(e).__name__})") from None
        except MemoryError:
            raise PackError("the pack needs more memory than there is to read") from None
        self.end = pos
        # ref deltas whose base came after them in the pack
        while pending:
            left = []
            for start, raw in pending:
                self._check()
                base = self.at[start][1]
                if base not in self.ids:
                    left.append((start, raw))
                    continue
                try:
                    bkind, bdata = self.content(self.ids[base])
                    made = apply_delta(bdata, raw, self.max_object)
                except _TooLarge:
                    self.dropped.add(start)
                    continue
                self._check(len(made))
                self._found(start, bkind, made, on_object)
                seen += 1
            if len(left) == len(pending):
                if self.dropped:
                    # their bases may be the objects too big to keep, whose
                    # ids are never computed: left out with them
                    self.dropped.update(start for start, _ in left)
                    break
                raise PackError(f"{len(left)} deltas name bases that are not in the pack (a thin pack)")
            pending = left
        return seen

    def _found(self, start, kind, data, on_object):
        oid = git_id(kind, data)
        self.ids[oid] = start
        self._remember(start, (kind, data))
        on_object(oid, kind, data)

    def verify(self):
        """the pack's trailing sha-1, over everything before it."""
        self._check()
        want = bytes(self.buf[self.end:self.end + 20])
        with memoryview(self.buf) as view:
            part = view[:self.end]
            try:
                got = hashlib.sha1(part).digest()
            finally:
                part.release()  # an mmap cannot close while a view of it lives
        if want != got:
            raise PackError("the pack's checksum does not match (a corrupt or cut-off download)")


def tree_entries(data):
    """(mode, name, id) of each entry of a tree object."""
    out, i, n = [], 0, len(data)
    try:
        while i < n:
            sp = data.index(b" ", i)
            nul = data.index(b"\0", sp)
            if nul + 21 > n:
                raise ValueError
            out.append((data[i:sp], data[sp + 1:nul], data[nul + 1:nul + 21].hex()))
            i = nul + 21
    except ValueError:
        raise PackError("a tree object is malformed") from None
    return out


def _who(raw):
    """(name, iso date) of an author or committer line, "Name <mail>
    1700000000 +0000", read from the right without a regex: a crafted line
    of " <" repeated made the old pattern quadratic, and a timestamp past
    the year 9999 raised OverflowError out of the pack reading (2026-11-24)."""
    raw = raw.strip()
    try:
        rest, stamp, tz = raw.rsplit(b" ", 2)
        if not (stamp.isdigit() and len(tz) == 5 and tz[:1] in b"+-" and tz[1:].isdigit() and rest.endswith(b">")):
            raise ValueError
        name = rest.rsplit(b" <", 1)[0] if b" <" in rest else b""
        offset = timedelta(hours=int(tz[1:3]), minutes=int(tz[3:5])) * (-1 if tz[:1] == b"-" else 1)
        return (name[:200].decode("utf-8", "replace"),
                datetime.fromtimestamp(int(stamp), timezone(offset)).isoformat())
    except (ValueError, OverflowError, OSError):
        return raw[:80].decode("utf-8", "replace"), ""


def parse_commit(oid, data):
    """(tree id, Commit) of a commit object."""
    head, _, message = data.partition(b"\n\n")
    tree, author, date = "", "", ""
    for line in head.split(b"\n"):
        if line.startswith(b"tree "):
            tree = line[5:].decode("ascii", "replace")
        elif line.startswith(b"author "):
            author, date = _who(line[7:])
    subject = message.decode("utf-8", "replace").strip().split("\n", 1)[0][:200]
    return tree, Commit(sha=oid, date=date, author=author, subject=subject)


def walk_tree(trees, root, notes):
    """[path, size, id, kind, target] of every file under the tree `root`,
    sorted by path: kind "f" a file (its size and text/binary kind are set
    from the store later), "l" a link (its blob is the target), "s" a
    submodule (a commit of another repository)."""
    out, stack = [], [(root, "", 0)]
    bad = deep = long_ = latin = visits = chars = 0
    missing = []
    while stack:
        oid, prefix, depth = stack.pop()
        data = trees.get(oid)
        if data is None:
            missing.append(prefix or "/")
            continue
        for mode, raw_name, child in tree_entries(data):
            try:
                name = raw_name.decode("utf-8")
            except UnicodeDecodeError:
                # a name in another encoding (latin-1 from an old import),
                # read byte for byte: "replace" made b"\xe9.txt" and
                # b"\xe8.txt" one path, and one of the files vanished
                name = raw_name.decode("latin-1")
                latin += 1
            if name in ("", ".", "..") or "/" in name:
                bad += 1
                continue
            path = prefix + name
            if len(path) > MAX_PATH_CHARS:
                long_ += 1
                continue
            visits += 1
            # git once wrote folders as 040000 (git fsck: zeroPaddedFilemode)
            if mode in (b"40000", b"040000"):
                if depth < MAX_TREE_DEPTH:
                    stack.append((child, path + "/", depth + 1))
                else:
                    deep += 1
            else:
                out.append([path, -1, child, "s" if mode == b"160000" else "l" if mode == b"120000" else "f", ""])
                chars += len(path)
        if len(out) > MAX_FILES or visits > MAX_TREE_VISITS or chars > MAX_LISTING_CHARS:
            # folders count too: a tree of folders only (git-bomb's shape,
            # ten of them on each of ten levels) never reached the file cap
            notes.append(f"more than {min(len(out), MAX_FILES):,} files, {visits:,} entries or "
                         f"{MAX_LISTING_CHARS // 1_000_000} million characters of paths; the listing stops there")
            break
    if missing:
        notes.append(f"{len(missing):,} folders are missing from the pack: " + ", ".join(missing[:5])
                     + (" …" if len(missing) > 5 else ""))
    if bad:
        notes.append(f"{bad} tree entries with impossible names were left out")
    if deep:
        notes.append(f"{deep:,} folders deeper than {MAX_TREE_DEPTH} levels were left out")
    if long_:
        notes.append(f"{long_:,} paths longer than {MAX_PATH_CHARS:,} characters were left out")
    if latin:
        notes.append(f"{latin:,} names are not utf-8; shown as latin-1")
    out.sort(key=lambda e: e[0])
    return out


def build_from_pack(pack_path, commit, zip_path, listing_only, stop=None):
    """(index fields, notes) of a fetched pack: its blobs into `zip_path`
    (none when `listing_only`), the commit's tree walked into entries."""
    notes, trees, commits, tags = [], {}, {}, {}
    writer = None if listing_only else _Writer(zip_path)
    try:
        with open(pack_path, "rb") as fh, mmap.mmap(fh.fileno(), 0, access=mmap.ACCESS_READ) as buf:
            reader = PackReader(buf, stop=stop)

            def on_object(oid, kind, data):
                if kind == _BLOB:
                    # past either cap a file is listed as not kept; read
                    # fetches it on its own
                    if writer is not None and len(data) <= MAX_BLOB_BYTES and writer.bytes + len(data) <= MAX_STORE_BYTES:
                        writer.put(oid, data)
                elif kind == _TREE:
                    trees[oid] = data
                elif kind == _COMMIT:
                    commits[oid] = data
                else:
                    tags[oid] = data

            reader.scan(on_object, stop)
            reader.verify()
            if reader.dropped:
                notes.append(f"{len(reader.dropped):,} objects in the pack were over {MAX_OBJECT_BYTES // 1_000_000} mb: "
                             f"read past, not kept (files among them are listed as not-kept)")
            reader = None  # it holds the mmap, which closes with this block
    finally:
        if writer is not None:
            writer.close()
    oid = commit
    for _ in range(4):  # an annotated tag points at its commit
        m = re.search(rb"^object ([0-9a-f]{40})", tags.get(oid, b""), re.M)
        if not m:
            break
        oid = m.group(1).decode()
    if oid not in commits:
        if len(commits) != 1:
            raise PackError(f"the commit {commit} is not in the pack ({len(commits)} commits are)")
        oid = next(iter(commits))
        notes.append(f"the pack holds commit {oid[:12]}, not the {commit[:12]} asked for; it is what is shown")
    root, info = parse_commit(oid, commits[oid])
    entries = walk_tree(trees, root, notes)
    ids = writer.ids if writer is not None else {}
    links = []
    for e in entries:
        have = ids.get(e[2])
        if e[3] == "f":
            if have is None:
                e[3] = "o"
            else:
                e[1], e[3] = have[0], "b" if have[1] else "f"
        elif e[3] == "l" and have is not None:
            e[1] = have[0]
            links.append(e)
    if links:
        with zipfile.ZipFile(zip_path) as z:
            for e in links:
                e[4] = z.read(e[2])[:4096].decode("utf-8", "replace")
    return {"commit": info.model_dump(), "sha": oid, "files": entries,
            "kept_bytes": writer.bytes if writer is not None else 0}, notes


def build_blob_zip(pack_path, zip_path, stop=None, max_object=None):
    """the blobs of a pack (fetched by id for a big repository) into a zip;
    ({id: (size, binary)}, how many were too big to keep: over
    MAX_FETCH_BLOB_BYTES, a file read on its own may be bigger than a
    pack's)."""
    writer = _Writer(zip_path)
    try:
        with open(pack_path, "rb") as fh, mmap.mmap(fh.fileno(), 0, access=mmap.ACCESS_READ) as buf:
            reader = PackReader(buf, stop=stop,
                                max_object=MAX_FETCH_BLOB_BYTES if max_object is None else max_object)
            reader.scan(lambda oid, kind, data: writer.put(oid, data) if kind == _BLOB else None, stop)
            reader.verify()
            dropped = len(reader.dropped)
            reader = None  # it holds the mmap, which closes with this block
    finally:
        writer.close()
    return dict(writer.ids), dropped
