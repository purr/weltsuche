"""git's smart http protocol: pkt-lines, the refs (ls-refs of version 2,
the advertisement of version 0), a ref resolved to its commit, and one
fetch of a pack to a file."""

import difflib
import re
from collections import deque
from dataclasses import dataclass, field

from curl_cffi.requests.exceptions import RequestException

from .. import net
from . import transport  # _send is called through the module, so a test can replace it in one place
from .limits import MAX_DOWNLOAD_BYTES, MAX_PACK_OBJECTS
from .models import GitError, _Failed, _TooBig
from .source import _HEX40
from .transport import _FileSink, _NET_ERRORS, _why


FLUSH, DELIM = b"0000", b"0001"
_GIT_POST = {"Git-Protocol": "version=2", "Content-Type": "application/x-git-upload-pack-request",
             "Accept": "application/x-git-upload-pack-result"}


def pkt(data):
    """one pkt-line: four hex digits of length (their own included), then
    the payload."""
    data = data.encode() if isinstance(data, str) else data
    return f"{len(data) + 4:04x}".encode() + data


def pkt_lines(buf):
    """(length, payload) of each pkt-line of a whole response; lengths 0, 1
    and 2 are flush, delim and response-end."""
    out, i = [], 0
    while i + 4 <= len(buf):
        try:
            n = int(buf[i:i + 4], 16)
        except ValueError:
            raise GitError(f"not a git answer (byte {i}: {bytes(buf[i:i + 12])!r})") from None
        if n < 4:
            out.append((n, b""))
            i += 4
            continue
        out.append((n, bytes(buf[i + 4:i + n])))
        i += n
    return out


@dataclass
class Refs:
    """what a git server says about a repository: its default branch, the
    commit of each branch and tag (annotated tags peeled), whether it can
    leave blobs out of a fetch (`filter`, which a big repository needs) and
    fetch one commit without its history (`shallow`)."""
    base: str
    v2: bool
    head: str = ""
    head_sha: str = ""
    branches: dict = field(default_factory=dict)
    tags: dict = field(default_factory=dict)
    filter: bool = False
    shallow: bool = True
    # refs whose object id was not 40 hex digits: left out
    skipped: int = 0


def parse_ls_refs(refs, lines):
    """fill `refs` from ls-refs lines: <oid> <name>[ symref-target:<t>]
    [ peeled:<oid>]. an id that is not 40 hex digits is left out (and
    counted): it would go into the fetch request and into urls."""
    for n, payload in lines:
        if n < 4:
            continue
        if payload.startswith(b"ERR "):
            raise GitError(f"{refs.base}: {payload[4:].decode('utf-8', 'replace').strip()}")
        parts = payload.decode("utf-8", "replace").rstrip("\n").split(" ")
        if len(parts) < 2:
            continue
        oid, name, attrs = parts[0], parts[1], parts[2:]
        if not _HEX40.fullmatch(oid) and not (name == "HEAD" and oid == "unborn"):
            refs.skipped += 1
            continue
        peeled = next((a.split(":", 1)[1] for a in attrs if a.startswith("peeled:")), "")
        peeled = peeled if _HEX40.fullmatch(peeled) else ""
        target = next((a.split(":", 1)[1] for a in attrs if a.startswith("symref-target:")), "")
        if name == "HEAD":
            refs.head_sha = oid if _HEX40.fullmatch(oid) else ""
            refs.head = target.removeprefix("refs/heads/")
        elif name.startswith("refs/heads/"):
            refs.branches[name[11:]] = oid
        elif name.startswith("refs/tags/"):
            refs.tags[name[10:]] = peeled or oid
    if not refs.head_sha and refs.head:
        refs.head_sha = refs.branches.get(refs.head, "")
    return refs


def parse_v0(base, lines):
    """Refs out of a protocol v0 advertisement (a server without v2)."""
    refs = Refs(base=base, v2=False)
    first = True
    for n, payload in lines:
        if n < 4 or payload.startswith(b"# service="):
            continue
        line, _, caps = payload.rstrip(b"\n").partition(b"\0")
        if first:
            first = False
            words = caps.decode("utf-8", "replace").split()
            refs.filter, refs.shallow = "filter" in words, "shallow" in words
            for w in words:
                if w.startswith("symref=HEAD:"):
                    refs.head = w.split(":", 1)[1].removeprefix("refs/heads/")
        oid, _, name = line.decode("utf-8", "replace").partition(" ")
        if not _HEX40.fullmatch(oid):
            refs.skipped += 1
            continue
        if name == "HEAD":
            refs.head_sha = oid
        elif name.startswith("refs/heads/"):
            refs.branches[name[11:]] = oid
        elif name.startswith("refs/tags/"):
            tag = name[10:]
            if tag.endswith("^{}"):
                refs.tags[tag[:-3]] = oid  # the commit an annotated tag points at
            else:
                refs.tags.setdefault(tag, oid)
    if not refs.head_sha and refs.head:
        refs.head_sha = refs.branches.get(refs.head, "")
    return refs


async def ls_refs(rt, src):
    """the Refs of a repository from the first smart-http base that answers
    as a git server; GitError naming every try otherwise."""
    tried = []
    for base in src.git_bases():
        try:
            r = await transport._send(rt, "GET", f"{base}/info/refs?service=git-upload-pack", cap=16_000_000,
                            headers={"Git-Protocol": "version=2", "Accept": "*/*"})
        except _NET_ERRORS as e:
            tried.append(f"{base}: {_why(e)}")
            if isinstance(e, (RequestException, TimeoutError, net.UnsafeUrl)):
                # the host itself did not answer (or may not be asked): the
                # other spelling is on the same host, and would wait as long
                break
            continue
        ctype = (r.headers.get("content-type") or "").lower()
        if r.status in (401, 403, 404):
            tried.append(f"{base}: http {r.status} (no such repository, or a private one)")
            continue
        if r.status != 200 or "git-upload-pack" not in ctype:
            tried.append(f"{base}: http {r.status} {ctype or 'without a content type'}, not a git server's answer")
            continue
        lines = pkt_lines(r.body)
        if not any(p.rstrip(b"\n") == b"version 2" for _, p in lines):
            return parse_v0(base, lines)
        caps = {}
        for n, payload in lines:
            if n >= 4:
                key, _, value = payload.decode("utf-8", "replace").rstrip("\n").partition("=")
                caps[key] = value
        if caps.get("object-format", "sha1") != "sha1":
            raise GitError(f"{base}: a {caps['object-format']} repository; this reader knows sha-1 git only")
        fetch_caps = caps.get("fetch", "").split()
        body = (pkt("command=ls-refs\n") + DELIM + pkt("peel\n") + pkt("symrefs\n") + pkt("ref-prefix HEAD\n")
                + pkt("ref-prefix refs/heads/\n") + pkt("ref-prefix refs/tags/\n") + FLUSH)
        try:
            r = await transport._send(rt, "POST", f"{base}/git-upload-pack", data=body, cap=32_000_000, spaced=False,
                            headers=_GIT_POST)
        except _NET_ERRORS as e:
            raise GitError(f"{base}: ls-refs: {_why(e)}") from None
        if r.status != 200:
            raise GitError(f"{base}: ls-refs answered http {r.status}")
        refs = Refs(base=base, v2=True, filter="filter" in fetch_caps, shallow="shallow" in fetch_caps)
        return parse_ls_refs(refs, pkt_lines(r.body))
    raise GitError("no git server answered: " + "; ".join(tried))


def _ref_name(ref):
    """a ref as a branch or tag name: refs/heads/main is main."""
    return ref.strip().removeprefix("refs/heads/").removeprefix("refs/tags/")


def resolve_ref(refs, src, ref):
    """(ref name, commit, kind, path the url names) of what was asked: the
    `ref` argument, the url's ref, its tree/blob segments split at the
    longest branch or tag name they start with, or the default branch."""
    names = {**{k: ("tag", v) for k, v in refs.tags.items()}, **{k: ("branch", v) for k, v in refs.branches.items()}}
    tail_ref, path = "", src.file
    if src.tail:
        for i in range(len(src.tail), 0, -1):
            cand = "/".join(src.tail[:i])
            if cand in names:
                tail_ref, path = cand, "/".join(src.tail[i:])
                break
        else:
            tail_ref, path = src.tail[0], "/".join(src.tail[1:])
    # a `ref` argument wins over the url's, and the url's path still counts
    asked = (ref or src.ref or tail_ref).strip()
    if not asked or asked == "HEAD":
        if not refs.head_sha:
            raise _Failed(f"{src.label}: the repository is empty (no default branch to read)")
        return refs.head or "HEAD", refs.head_sha, "default branch", path
    name = _ref_name(asked)
    if name in names:
        kind, sha = names[name]
        return name, sha, "default branch" if name == refs.head else kind, path
    low = name.lower()
    if _HEX40.fullmatch(low):
        return low, low, "commit", path
    if re.fullmatch(r"[0-9a-f]{7,39}", low):
        tips = {sha for _, sha in names.values()} | ({refs.head_sha} if refs.head_sha else set())
        hit = [sha for sha in tips if sha.startswith(low)]
        if len(hit) == 1:
            return low, hit[0], "commit", path
        raise _Failed(f"{name} looks like a short commit id; git fetches a commit by its full 40-character id "
                      f"(the host's page of the commit shows it)")
    close = difflib.get_close_matches(name, list(names), n=5, cutoff=0.5)
    some = ", ".join(close or sorted(refs.branches)[:8])
    raise _Failed(f"{src.label} has no branch or tag {name!r}"
                  + (f"; {'close names' if close else 'branches'}: {some}" if some else ""))


class _PackSink:
    """a git fetch answer, demultiplexed while it streams: section lines
    (shallow-info, acknowledgments) are read, the pack's side band 1 goes
    to `out`, band 2 (progress) is dropped, band 3 is the server's error.
    the pack header names the object count first; past `max_objects` the
    transfer stops (_TooBig) before any file arrives."""

    def __init__(self, out, v2, max_objects=None):
        self.out, self.v2, self.max_objects = out, v2, max_objects
        self.buf = bytearray()
        self.in_pack = False
        self.head = bytearray()
        self.objects = None
        self.size = 0
        # the last lines before the pack, for an error that names them: a
        # server that sends millions of lines first must not fill memory
        self.lines = deque(maxlen=16)

    async def write(self, data):
        self.size += len(data)
        self.buf += data
        i, buf = 0, self.buf
        while len(buf) - i >= 4:
            try:
                n = int(buf[i:i + 4], 16)
            except ValueError:
                raise GitError(f"the fetch answer is not git's ({bytes(buf[i:i + 16])!r})") from None
            if n < 4:
                i += 4
                continue
            if len(buf) - i < n:
                break
            await self._line(bytes(buf[i + 4:i + n]))
            i += n
        del buf[:i]

    async def _line(self, payload):
        if not self.in_pack:
            text = payload.rstrip(b"\n")
            self.lines.append(text[:200])
            if text.startswith(b"ERR "):
                raise GitError(f"the git server refused: {text[4:].decode('utf-8', 'replace')}")
            # v2 names the section; v0 sends the pack after its NAK or ACK
            if text == b"packfile" or (not self.v2 and (text == b"NAK" or text.startswith(b"ACK "))):
                self.in_pack = True
            return
        band, data = payload[:1], payload[1:]
        if band == b"\x01":
            if self.objects is None:
                self.head += data[:12 - len(self.head)]
                if len(self.head) >= 12:
                    if bytes(self.head[:4]) != b"PACK":
                        raise GitError(f"the fetch answer carries no pack ({bytes(self.head)!r})")
                    self.objects = int.from_bytes(self.head[8:12], "big")
                    if self.max_objects is not None and self.objects > self.max_objects:
                        raise _TooBig(self.size, self.max_objects, self.objects)
            await self.out.write(data)
        elif band == b"\x03":
            raise GitError(f"the git server failed: {data.decode('utf-8', 'replace').strip()}")


async def fetch_pack(rt, refs, wants, dest, *, deepen, filter_spec=None, cap=None, max_objects=None, deadline_s=None):
    """the objects `wants` names as a pack file at `dest`: a commit with
    deepen=True (one commit and its files, as `git clone --depth 1`), blob
    ids without. (pack bytes, object count). progress is asked for on
    purpose: a server that takes long to compute a big pack sends progress
    meanwhile, which keeps curl's low-speed limit from cutting the wait.
    GitError, _TooBig, TimeoutError or RequestException otherwise; `dest`
    may then hold a partial file, which the caller deletes."""
    if refs.v2:
        args = ["ofs-delta"] + (["deepen 1"] if deepen else []) + \
               ([f"filter {filter_spec}"] if filter_spec else []) + [f"want {w}" for w in wants] + ["done"]
        body = pkt("command=fetch\n") + DELIM + b"".join(pkt(a + "\n") for a in args) + FLUSH
        headers = _GIT_POST
    else:
        caps = "side-band-64k ofs-delta" + (" shallow" if deepen else "") + (" filter" if filter_spec else "")
        lines = [f"want {wants[0]} {caps}\n"] + [f"want {w}\n" for w in wants[1:]]
        lines += (["deepen 1\n"] if deepen else []) + ([f"filter {filter_spec}\n"] if filter_spec else [])
        body = b"".join(pkt(x) for x in lines) + FLUSH + pkt("done\n")
        headers = {k: v for k, v in _GIT_POST.items() if k != "Git-Protocol"}
    out = _FileSink(dest)
    sink = _PackSink(out, refs.v2, MAX_PACK_OBJECTS if max_objects is None else min(max_objects, MAX_PACK_OBJECTS))
    try:
        r = await transport._send(rt, "POST", f"{refs.base}/git-upload-pack", data=body, sink=sink, headers=headers,
                        cap=MAX_DOWNLOAD_BYTES if cap is None else cap, deadline_s=deadline_s)
    finally:
        await out.close()
    if r.status != 200:
        said = " ".join(r.body[:300].decode("utf-8", "replace").split())
        raise GitError(f"fetch answered http {r.status}" + (f": {said}" if said else ""))
    if not sink.in_pack or sink.objects is None:
        raise GitError("the fetch answer ended without a pack ("
                       + "; ".join(x.decode("utf-8", "replace") for x in list(sink.lines)[-4:]) + ")")
    return out.size, sink.objects
