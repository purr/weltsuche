"""tar and zip archives read into the store's zip member by member, through
caps on what they may unpack to; nothing is extracted under its own name."""

import bz2
import gzip
import lzma
import stat
import tarfile
import zipfile
import zlib
from collections import Counter
from datetime import datetime, timezone

from .. import formats
from .limits import (
    MAX_BLOB_BYTES, MAX_FILES, MAX_LISTING_CHARS, MAX_PATH_CHARS, MAX_STORE_BYTES, MAX_UNPACKED_BYTES,
    TAR_HEADER_MAX_BYTES,
)
from .models import Commit, PackError
from .pack import _BLOB, git_id
from .source import _HEX40
from .store import _Writer, _is_binary


try:
    from compression import zstd as _zstd  # python 3.14; a .tar.zst needs it
except ImportError:
    _zstd = None


def _text_name(name):
    """(a tar member's name as text, whether it was not utf-8). tarfile
    decodes bytes that are not utf-8 as lone surrogates, which no json can
    hold: the index write of a tarball with latin-1 names failed with an
    internal UnicodeEncodeError (2026-11-24). such a folder or file name is
    read as latin-1, byte for byte, as the tree walk reads one."""
    try:
        name.encode("utf-8")
        return name, False
    except UnicodeEncodeError:
        parts = []
        for seg in name.encode("utf-8", "surrogateescape").split(b"/"):
            try:
                parts.append(seg.decode("utf-8"))
            except UnicodeDecodeError:
                parts.append(seg.decode("latin-1"))
        return "/".join(parts), True


def member_path(name):
    """an archive member's name as a repository path; None for one that
    climbs out of the archive ("..") or names nothing."""
    if "\0" in name:
        return None
    parts = []
    for p in name.replace("\\", "/").split("/"):
        if p in ("", "."):
            continue
        if p == "..":
            return None
        parts.append(p)
    return "/".join(parts) or None


def _strip_top(entries):
    """drop the one folder every member sits in (github's repo-<sha>/, npm's
    package/, an sdist's name-version/)."""
    tops = {e[0].split("/", 1)[0] for e in entries}
    if len(tops) != 1 or any("/" not in e[0] for e in entries):
        return ""
    top = tops.pop()
    for e in entries:
        e[0] = e[0][len(top) + 1:]
    return top


def build_from_archive(archive_path, zip_path, stop=None):
    """(index fields, notes) of a downloaded .tar.* or .zip: regular files
    into the zip, links listed with their targets (never followed); devices,
    fifos, names that climb out (..) and encrypted members skipped and
    counted. nothing is extracted to the disk under its own name."""
    notes, skipped, entries, meta = [], Counter(), [], {}
    kind = _sniff(archive_path)
    # a tar is known by its first bytes before a zip is looked for at its
    # end: a .tar holding a zip test fixture near its end was read as that
    # zip, and its own files were gone (2026-11-24)
    is_zip = kind == "zip" or (not kind and zipfile.is_zipfile(archive_path))
    writer = _Writer(zip_path)
    try:
        if is_zip:
            try:
                _zip_members(archive_path, writer, entries, skipped, notes, stop)
            except _ZIP_ERRORS as e:
                raise PackError(f"not a readable zip archive ({type(e).__name__}: {e})") from None
        else:
            try:
                _tar_members(archive_path, kind, writer, entries, skipped, meta, notes, stop)
            except _TAR_ERRORS as e:
                raise PackError(f"not a readable tar or zip archive ({type(e).__name__}: {e})") from None
    finally:
        writer.close()
    # members that name one path (a/./b and a/b, a\b, a name given twice)
    # were listed twice; the last wins, as an unpacker writes it
    unique = list({e[0]: e for e in entries}.values())
    if len(unique) < len(entries):
        skipped["earlier members whose path a later member repeats"] += len(entries) - len(unique)
        entries = unique
    top = _strip_top(entries)
    notes += [f"{n:,} {reason} skipped" for reason, n in skipped.items()]
    comment = meta.get("comment", "")
    sha = comment if _HEX40.fullmatch(comment) else ""
    commit = Commit(sha=sha, date=meta.get("date", "")).model_dump() if sha else None
    entries.sort(key=lambda e: e[0])
    return {"commit": commit, "sha": sha, "files": entries, "kept_bytes": writer.bytes, "top": top}, notes


def _amount(n):
    """a byte count to read: 3.0 gb, 64 mb, 512 kb."""
    return f"{n / 1e9:.1f} gb" if n >= 1e9 else f"{n / 1e6:.0f} mb" if n >= 1e6 else f"{n / 1e3:.0f} kb"


def _past_cap(name):
    return f"the archive unpacks to more than {_amount(MAX_UNPACKED_BYTES)}; members from {name[:200]} on were not read"


def _sniff(path):
    """what an archive is, by its first bytes: gz, bz2, xz, zst, zip, tar,
    or "" (an old tar without the ustar mark, or a zip behind a stub)."""
    with open(path, "rb") as fh:
        head = fh.read(512)
    for magic, kind in ((b"\x1f\x8b", "gz"), (b"BZh", "bz2"), (b"\xfd7zXZ\x00", "xz"), (b"\x28\xb5\x2f\xfd", "zst"),
                        (b"PK\x03\x04", "zip"), (b"PK\x05\x06", "zip")):
        if head.startswith(magic):
            return kind
    return "tar" if head[257:262] == b"ustar" else ""


class _Unpacked:
    """a tar's decompressed stream, read through two caps: MAX_UNPACKED_BYTES
    in all, and TAR_HEADER_MAX_BYTES of tar's own headers between two
    members (a pax header of 200 mb is a bomb, not a header; tarfile reads
    one whole). allow(n) opens the window for a member's n bytes. PackError
    past either cap, or once `stop` is set."""

    def __init__(self, fh, stop):
        self.fh, self.stop = fh, stop
        self.total = 0
        self.window = TAR_HEADER_MAX_BYTES

    def allow(self, n):
        self.window = n + TAR_HEADER_MAX_BYTES

    def read(self, n=-1):
        data = self.fh.read(1 << 20 if n is None or n < 0 else min(n, 4 << 20))
        self.total += len(data)
        self.window -= len(data)
        if self.total > MAX_UNPACKED_BYTES:
            raise PackError(f"the archive unpacks to more than {_amount(MAX_UNPACKED_BYTES)} (a bomb?); stopped")
        if self.window < 0:
            raise PackError(f"a tar header of more than {_amount(TAR_HEADER_MAX_BYTES)} (a bomb, not a header); stopped")
        if self.stop is not None and self.stop.is_set():
            raise PackError("stopped")
        return data


def _decompressed(path, kind):
    if kind == "gz":
        return gzip.open(path, "rb")
    if kind == "bz2":
        return bz2.open(path, "rb")
    if kind == "xz":
        return lzma.open(path, "rb")
    if kind == "zst":
        if _zstd is None:
            raise PackError("a .tar.zst needs python 3.14 (compression.zstd) to be read")
        return _zstd.open(path, "rb")
    return open(path, "rb")  # closed with the tar below


def _tar_members(path, kind, writer, entries, skipped, meta, notes, stop):
    """the members of a tar, read once in order from a stream this module
    decompresses itself, so the caps of _Unpacked hold for every byte
    tarfile asks for (its own "r|*" read anything it was given)."""
    chars = not_utf8 = 0
    with _decompressed(path, kind) as raw:
        capped = _Unpacked(raw, stop)
        with tarfile.open(fileobj=capped, mode="r|") as tar:
            for i, m in enumerate(tar):
                if i % 64 == 0 and stop is not None and stop.is_set():
                    raise PackError("stopped")
                size = max(0, m.size) if m.isreg() else 0
                if capped.total + size > MAX_UNPACKED_BYTES:
                    # stopped before the member is skipped: skipping means
                    # inflating it, and a 2 gb member of zeros took 20 s
                    notes.append(_past_cap(m.name))
                    break
                capped.allow(size + 511)
                text, latin = _text_name(m.name)
                not_utf8 += latin
                name = member_path(text)
                if name is None:
                    skipped["members with names outside the archive (..)"] += 1
                    continue
                if len(name) > MAX_PATH_CHARS:
                    skipped[f"members with paths longer than {MAX_PATH_CHARS:,} characters"] += 1
                    continue
                if m.isreg():
                    if m.size > MAX_BLOB_BYTES or writer.bytes + m.size > MAX_STORE_BYTES:
                        entries.append([name, m.size, "", "o", ""])
                    else:
                        data = tar.extractfile(m).read()
                        oid = git_id(_BLOB, data)
                        writer.put(oid, data)
                        entries.append([name, len(data), oid, "b" if _is_binary(data) else "f", ""])
                        if not meta.get("date") and m.mtime:
                            # git archive stamps every member with the commit's time
                            try:
                                meta["date"] = datetime.fromtimestamp(m.mtime, timezone.utc).isoformat()
                            except (ValueError, OverflowError, OSError):
                                pass  # a time past the year 9999 is no date to show
                elif m.issym() or m.islnk():
                    target = _text_name(m.linkname[:4096])[0]
                    entries.append([name, len(target), "", "l", target])
                elif not m.isdir():
                    skipped["devices, fifos and other special members"] += 1
                    continue
                else:
                    continue
                chars += len(name)
                if len(entries) >= MAX_FILES or chars > MAX_LISTING_CHARS:
                    skipped[f"members past the first {len(entries):,} (or {MAX_LISTING_CHARS // 1_000_000} million "
                            f"characters of paths)"] += 1
                    break
            # git archive writes the commit id into the pax global header
            meta["comment"] = str(tar.pax_headers.get("comment", "")).strip()
    if not_utf8:
        notes.append(f"{not_utf8:,} member names are not utf-8; shown as latin-1")


_ZIP_ERRORS = (zipfile.BadZipFile, RuntimeError, NotImplementedError, zlib.error, EOFError, OSError, ValueError)
_TAR_ERRORS = (tarfile.TarError, EOFError, zlib.error, OSError, lzma.LZMAError, ValueError) + \
    ((_zstd.ZstdError,) if _zstd is not None else ())
# zipfile reads the whole central directory into memory and makes an object
# of every member before the first is read: a 300 mb zip of members that all
# point at one tiny file would hold millions of them
MAX_ZIP_DIRECTORY_BYTES = 64_000_000


def _zip_members(path, writer, entries, skipped, notes, stop):
    with open(path, "rb") as fh:
        directory = formats.zip_directory_size(fh)
    if directory is not None and directory > MAX_ZIP_DIRECTORY_BYTES:
        raise PackError(f"the zip's directory is {directory / 1e6:.0f} mb (millions of members), more than the "
                        f"{MAX_ZIP_DIRECTORY_BYTES // 1_000_000} mb read here")
    # a zip is held to tar's cap on what it unpacks to in all (security review 2026-12-01)
    chars = unpacked = 0
    with zipfile.ZipFile(path) as z:
        for i, info in enumerate(z.infolist()):
            if stop is not None and i % 16 == 0 and stop.is_set():
                raise PackError("stopped")
            if info.is_dir():
                continue
            name = member_path(info.filename)
            if name is None:
                skipped["members with names outside the archive (..)"] += 1
                continue
            if len(name) > MAX_PATH_CHARS:
                skipped[f"members with paths longer than {MAX_PATH_CHARS:,} characters"] += 1
                continue
            chars += len(name)
            if chars > MAX_LISTING_CHARS:
                skipped[f"members past {MAX_LISTING_CHARS // 1_000_000} million characters of paths"] += 1
                break
            mode = (info.external_attr >> 16) & 0xFFFF
            if stat.S_ISLNK(mode):
                try:
                    # z.read inflated a whole member before the cut: 200 mb of zeros peaked at 459 mb
                    # (security review 2026-12-01)
                    with z.open(info) as fh:
                        target = fh.read(4096).decode("utf-8", "replace")
                except _ZIP_ERRORS:
                    target = ""  # the target is only shown; the link is listed either way
                entries.append([name, len(target), "", "l", target])
                continue
            if stat.S_IFMT(mode) not in (0, stat.S_IFREG):
                skipped["devices, fifos and other special members"] += 1
                continue
            if info.flag_bits & 0x1:
                skipped["encrypted members"] += 1
                continue
            if info.file_size > MAX_BLOB_BYTES or writer.bytes + info.file_size > MAX_STORE_BYTES:
                entries.append([name, info.file_size, "", "o", ""])
                continue
            budget = MAX_UNPACKED_BYTES - unpacked
            if info.file_size > budget:
                notes.append(_past_cap(info.filename))
                break
            try:
                with z.open(info) as fh:
                    # bounded: a member's header may lie about its size
                    data = fh.read(min(MAX_BLOB_BYTES, budget) + 1)
            except _ZIP_ERRORS as e:
                skipped[f"unreadable members ({type(e).__name__})"] += 1
                continue
            unpacked += len(data)
            if unpacked > MAX_UNPACKED_BYTES:
                notes.append(_past_cap(info.filename))
                break
            if len(data) > MAX_BLOB_BYTES:
                entries.append([name, len(data), "", "o", ""])
                continue
            oid = git_id(_BLOB, data)
            writer.put(oid, data)
            entries.append([name, len(data), oid, "b" if _is_binary(data) else "f", ""])
            if len(entries) >= MAX_FILES:
                skipped[f"members past the first {MAX_FILES:,}"] += 1
                break
