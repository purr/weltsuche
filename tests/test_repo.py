"""offline checks of weltsuche/repo/: url parsing, git's pkt-lines and
refs, the pack reader (synthetic packs with both delta kinds), archives
(tar and zip with hostile members), globs, read and grep, the overview,
the guarded request loop, and the whole tool against a fake git server
(one download, then the stored copy; a big repository listed first and
fetched file by file). no network."""

import asyncio
import collections
import gzip
import hashlib
import io
import json
import os
import re
import tarfile
import threading
import time
import tracemalloc
import zipfile
import zlib
from itertools import pairwise
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest
from curl_cffi import CurlOpt

from tests.helpers import (FakeRepo, MemCache, QuietBreakers, _obj_header, _ofs, _tar, _varint, config, make_delta,
                           make_pack, make_pdf, tree)
from weltsuche import net, ocr, pdftext
from weltsuche import repo as rp

# -- urls ----------------------------------------------------------------------

@pytest.mark.parametrize("url, want", [
    ("purr/weltsuche", ("github", "github.com", "purr/weltsuche", "", (), "", "")),
    ("https://github.com/purr/weltsuche.git", ("github", "github.com", "purr/weltsuche", "", (), "", "")),
    ("git@github.com:purr/weltsuche.git", ("github", "github.com", "purr/weltsuche", "", (), "", "")),
    ("https://github.com/o/r/blob/feature/x/src/a.py#L12", ("github", "github.com", "o/r", "", ("feature", "x", "src", "a.py"), "", "file")),
    ("https://github.com/o/r/tree/main/docs", ("github", "github.com", "o/r", "", ("main", "docs"), "", "dir")),
    ("https://github.com/o/r/commit/0123456789abcdef0123456789abcdef01234567", ("github", "github.com", "o/r", "0123456789abcdef0123456789abcdef01234567", (), "", "")),
    ("https://github.com/o/r/releases/tag/v1.2", ("github", "github.com", "o/r", "v1.2", (), "", "")),
    ("https://github.com/o/r/archive/refs/tags/v2.0.tar.gz", ("github", "github.com", "o/r", "v2.0", (), "", "")),
    ("https://raw.githubusercontent.com/o/r/main/README.md", ("github", "github.com", "o/r", "", ("main", "README.md"), "", "file")),
    ("https://codeload.github.com/o/r/tar.gz/main", ("github", "github.com", "o/r", "main", (), "", "")),
    ("https://gitlab.com/gitlab-org/gitlab-runner", ("gitlab", "gitlab.com", "gitlab-org/gitlab-runner", "", (), "", "")),
    ("https://gitlab.com/a/b/c/-/blob/main/x/y.go", ("gitlab", "gitlab.com", "a/b/c", "", ("main", "x", "y.go"), "", "file")),
    ("https://gitlab.gnome.org/GNOME/gtk/-/tree/main/gdk", ("gitlab", "gitlab.gnome.org", "GNOME/gtk", "", ("main", "gdk"), "", "dir")),
    ("https://codeberg.org/forgejo/forgejo", ("gitea", "codeberg.org", "forgejo/forgejo", "", (), "", "")),
    ("https://codeberg.org/forgejo/forgejo/src/branch/forgejo/models/repo.go", ("gitea", "codeberg.org", "forgejo/forgejo", "", ("forgejo", "models", "repo.go"), "", "path")),
    ("https://codeberg.org/o/r/src/commit/0123456789abcdef0123456789abcdef01234567/a/b.c", ("gitea", "codeberg.org", "o/r", "0123456789abcdef0123456789abcdef01234567", (), "a/b.c", "path")),
    ("https://codeberg.org/o/r/archive/v1.0.tar.gz", ("gitea", "codeberg.org", "o/r", "v1.0", (), "", "")),
    ("https://git.sr.ht/~sircmpwn/scdoc/tree/master/item/src/main.c", ("sourcehut", "git.sr.ht", "~sircmpwn/scdoc", "master", (), "src/main.c", "path")),
    ("https://bitbucket.org/tildeslash/monit/src/master/README", ("bitbucket", "bitbucket.org", "tildeslash/monit", "", ("master", "README"), "", "path")),
    ("https://gitee.com/mindspore/mindspore/blob/master/README.md", ("gitee", "gitee.com", "mindspore/mindspore", "", ("master", "README.md"), "", "file")),
    ("https://gist.github.com/someone/0123abcd", ("git", "gist.github.com", "0123abcd", "", (), "", "")),
    ("https://git.example.org/team/tool/tree/dev/lib", ("git", "git.example.org", "team/tool", "", ("dev", "lib"), "", "dir")),
    ("https://git.kernel.org/pub/scm/git/git.git", ("git", "git.kernel.org", "pub/scm/git/git", "", (), "", "")),
])
def test_parse_source(url, want):
    s = rp.source.parse_source(url)
    assert (s.kind, s.domain, s.path, s.ref, s.tail, s.file, s.points_at) == want


def test_parse_source_packages_archives_and_refusals():
    s = rp.source.parse_source("npm:@scope/pkg@1.2.3")
    assert (s.kind, s.path, s.version) == ("npm", "@scope/pkg", "1.2.3")
    assert (rp.source.parse_source("pypi:Requests==2.32.0").path, rp.source.parse_source("pypi:Requests==2.32.0").version) == ("requests", "2.32.0")
    assert rp.source.parse_source("https://crates.io/crates/serde/1.0.200").version == "1.0.200"
    assert rp.source.parse_source("https://www.npmjs.com/package/@types/node/v/20.1.0").path == "@types/node"
    a = rp.source.parse_source("https://example.org/pub/tool-1.0.tar.gz")
    assert (a.kind, a.archive_url) == ("archive", "https://example.org/pub/tool-1.0.tar.gz")
    assert rp.source.parse_source("https://github.com/o/r/blob/main/a.py#L40").line == 40
    for bad in ("", "file:///etc/passwd", "nothing", "https://github.com/onlyowner"):
        with pytest.raises(ValueError):
            rp.source.parse_source(bad)


# -- pkt-lines and refs ----------------------------------------------------------

def test_ls_refs_v2_and_resolution():
    body = (rp.gitproto.pkt("a" * 40 + " HEAD symref-target:refs/heads/main\n") + rp.gitproto.pkt("a" * 40 + " refs/heads/main\n")
            + rp.gitproto.pkt("b" * 40 + " refs/heads/feature/x\n") + rp.gitproto.pkt("c" * 40 + " refs/tags/v1 peeled:" + "d" * 40 + "\n")
            + rp.gitproto.FLUSH)
    refs = rp.gitproto.parse_ls_refs(rp.gitproto.Refs(base="https://h/o/r.git", v2=True), rp.gitproto.pkt_lines(body))
    assert (refs.head, refs.head_sha) == ("main", "a" * 40)
    assert refs.branches == {"main": "a" * 40, "feature/x": "b" * 40}
    assert refs.tags == {"v1": "d" * 40}  # the annotated tag, peeled to its commit
    src = rp.source.parse_source("https://github.com/o/r/blob/feature/x/src/a.py")
    assert rp.gitproto.resolve_ref(refs, src, None) == ("feature/x", "b" * 40, "branch", "src/a.py")
    # a ref argument wins over the url's, which still names the path
    assert rp.gitproto.resolve_ref(refs, src, "v1") == ("v1", "d" * 40, "tag", "src/a.py")
    plain = rp.source.parse_source("o/r")
    assert rp.gitproto.resolve_ref(refs, plain, None) == ("main", "a" * 40, "default branch", "")
    assert rp.gitproto.resolve_ref(refs, plain, "main")[2] == "default branch"
    assert rp.gitproto.resolve_ref(refs, plain, "v1")[:3] == ("v1", "d" * 40, "tag")
    assert rp.gitproto.resolve_ref(refs, plain, "e" * 40)[:3] == ("e" * 40, "e" * 40, "commit")
    assert rp.gitproto.resolve_ref(refs, plain, "bbbbbbb")[1] == "b" * 40  # a unique short id of a tip
    with pytest.raises(rp.models._Failed) as e:
        rp.gitproto.resolve_ref(refs, plain, "featur/x")
    assert "feature/x" in str(e.value)
    with pytest.raises(rp.models._Failed):
        rp.gitproto.resolve_ref(refs, plain, "1234567")  # a short id that names no tip
    with pytest.raises(rp.models._Failed):
        rp.gitproto.resolve_ref(rp.gitproto.Refs(base="x", v2=True), plain, None)  # an empty repository


def test_ls_refs_v0_advertisement():
    first = ("a" * 40 + " HEAD\0multi_ack shallow filter symref=HEAD:refs/heads/trunk agent=git/2\n").encode()
    body = (rp.gitproto.pkt("# service=git-upload-pack\n") + rp.gitproto.FLUSH + rp.gitproto.pkt(first) + rp.gitproto.pkt("a" * 40 + " refs/heads/trunk\n")
            + rp.gitproto.pkt("c" * 40 + " refs/tags/v2\n") + rp.gitproto.pkt("d" * 40 + " refs/tags/v2^{}\n") + rp.gitproto.FLUSH)
    refs = rp.gitproto.parse_v0("https://h/r", rp.gitproto.pkt_lines(body))
    assert (refs.head, refs.head_sha, refs.filter, refs.shallow) == ("trunk", "a" * 40, True, True)
    assert refs.tags == {"v2": "d" * 40}
    with pytest.raises(rp.models.GitError):
        rp.gitproto.pkt_lines(b"<html>not git</html>")


# -- synthetic packs -----------------------------------------------------------------

def test_pack_reader_resolves_both_delta_kinds(tmp_path):
    base = b"the quick brown fox jumps over the lazy dog. " * 20
    d1, t1 = make_delta(base, [("insert", b"THE "), ("copy", 4, 300), ("insert", b"!")])
    d2, t2 = make_delta(t1, [("copy", 10, 100), ("insert", b" -- second generation")])
    d3, t3 = make_delta(base, [("copy", 0, 50)])
    base_id = rp.pack.git_id(3, base)
    pack = make_pack([("obj", 3, base), ("ofs", 0, d1), ("ofs", 1, d2),
                      ("ref", rp.pack.git_id(3, t2), make_delta(t2, [("copy", 0, 20)])[0]),  # its base comes earlier
                      ("ref", base_id, d3)])
    seen = {}
    reader = rp.pack.PackReader(pack)
    reader.scan(lambda oid, kind, data: seen.__setitem__(oid, (kind, data)))
    reader.verify()
    for want in (base, t1, t2, t3, t2[:20]):
        assert seen[rp.pack.git_id(3, want)] == (3, want)
    # a cut-off pack and a broken checksum are named, never read as whole
    with pytest.raises(rp.models.PackError):
        rp.pack.PackReader(pack[:40]).scan(lambda *a: None)
    broken = rp.pack.PackReader(pack[:-1] + bytes([pack[-1] ^ 1]))
    broken.scan(lambda *a: None)
    with pytest.raises(rp.models.PackError):
        broken.verify()


def test_pack_ref_delta_before_its_base():
    base = b"base contents " * 30
    delta, target = make_delta(base, [("copy", 0, 40), ("insert", b" changed")])
    pack = make_pack([("ref", rp.pack.git_id(3, base), delta), ("obj", 3, base)])
    seen = {}
    rp.pack.PackReader(pack).scan(lambda oid, kind, data: seen.__setitem__(oid, data))
    assert seen[rp.pack.git_id(3, target)] == target
    thin = make_pack([("ref", "ab" * 20, delta)])
    with pytest.raises(rp.models.PackError):
        rp.pack.PackReader(thin).scan(lambda *a: None)


def test_build_from_pack_walks_the_tree(tmp_path):
    fake = FakeRepo({"README.md": b"# demo\n\nA demo project for tests of the repo tool, long enough.\n",
                     "link": b"README.md", "src/a.py": b"def anubis():\n    return 1\n",
                     "src/blob.bin": b"\x00\x01binary"}, sub="f" * 40)
    pack_path = tmp_path / "p.pack"
    pack_path.write_bytes(fake.pack())
    fields, notes = rp.pack.build_from_pack(pack_path, fake.sha, tmp_path / "s.zip", False)
    files = {e[0]: e for e in fields["files"]}
    assert set(files) == {"README.md", "link", "src/a.py", "src/blob.bin", "lib"}
    assert any("impossible names" in n for n in notes)
    assert files["src/a.py"][3] == "f" and files["src/a.py"][1] == 27
    assert files["src/blob.bin"][3] == "b"
    assert files["link"][3:] == ["l", "README.md"]
    assert files["lib"][2:4] == ["f" * 40, "s"]
    assert fields["commit"]["subject"] == "add things" and fields["commit"]["date"].startswith("2023-11-14T17:13:20-05:00")
    # a tree-only pack lists the same paths, none kept
    pack_path.write_bytes(fake.pack(blobs=False))
    fields, _ = rp.pack.build_from_pack(pack_path, fake.sha, tmp_path / "t.zip", True)
    assert {e[0]: e[3] for e in fields["files"]}["src/a.py"] == "o"


# -- the fetch stream -------------------------------------------------------------------

def _sideband(pack, band=1, size=1000):
    return b"".join(rp.gitproto.pkt(bytes([band]) + pack[i:i + size]) for i in range(0, len(pack), size))


class _Out:
    def __init__(self):
        self.data = bytearray()

    async def write(self, data):
        self.data += data


def _feed(sink, data, step):
    async def go():
        for i in range(0, len(data), step):
            await sink.write(data[i:i + step])
    asyncio.run(go())


def test_pack_sink_demultiplexes_at_any_chunk_size():
    pack = FakeRepo({"a.txt": b"x" * 5000}).pack()
    answer = (rp.gitproto.pkt("shallow-info\n") + rp.gitproto.pkt("shallow " + "a" * 40 + "\n") + rp.gitproto.DELIM + rp.gitproto.pkt("packfile\n")
              + rp.gitproto.pkt(b"\x02Enumerating objects: 3, done.\n") + _sideband(pack) + rp.gitproto.FLUSH)
    for step in (1, 7, 4096, len(answer)):
        out = _Out()
        sink = rp.gitproto._PackSink(out, True)
        _feed(sink, answer, step)
        assert bytes(out.data) == pack and sink.objects == 4  # commit, two trees, one blob
    with pytest.raises(rp.models._TooBig):
        _feed(rp.gitproto._PackSink(_Out(), True, max_objects=3), answer, 4096)
    with pytest.raises(rp.models.GitError):
        _feed(rp.gitproto._PackSink(_Out(), True), rp.gitproto.pkt("ERR upload-pack: not our ref\n"), 64)
    with pytest.raises(rp.models.GitError):
        _feed(rp.gitproto._PackSink(_Out(), True), rp.gitproto.pkt("packfile\n") + rp.gitproto.pkt(b"\x03fatal: out of memory\n"), 64)
    # v0: the pack follows the NAK
    out = _Out()
    _feed(rp.gitproto._PackSink(out, False), rp.gitproto.pkt("shallow " + "a" * 40 + "\n") + rp.gitproto.FLUSH + rp.gitproto.pkt("NAK\n") + _sideband(pack), 333)
    assert bytes(out.data) == pack


# -- archives ----------------------------------------------------------------------------

def test_tar_archive_is_read_safely(tmp_path):
    sha = "ab" * 20
    data = _tar([("proj-1/", "dir", b""), ("proj-1/README", "file", b"hello\n"), ("proj-1/src/x.c", "file", b"int x;\n"),
                 ("proj-1/up", "link", b"../../etc/passwd"), ("proj-1/../evil.sh", "file", b"rm -rf /\n"),
                 ("proj-1/dev", "dev", b""), ("proj-1/pipe", "fifo", b"")], pax={"comment": sha})
    path = tmp_path / "a.tar.gz"
    path.write_bytes(data)
    fields, notes = rp.archive.build_from_archive(path, tmp_path / "s.zip")
    files = {e[0]: e for e in fields["files"]}
    assert set(files) == {"README", "src/x.c", "up"} and fields["top"] == "proj-1"
    assert files["up"][3:] == ["l", "../../etc/passwd"]  # listed, never followed
    assert fields["sha"] == sha and fields["commit"]["sha"] == sha
    assert any("outside the archive" in n for n in notes) and any("special members" in n for n in notes)
    with zipfile.ZipFile(tmp_path / "s.zip") as z:
        assert z.read(files["README"][2]) == b"hello\n"
    # nothing was written under a member's own name
    assert sorted(p.name for p in tmp_path.iterdir()) == ["a.tar.gz", "s.zip"]


def test_zip_archive_is_read_safely(tmp_path):
    path = tmp_path / "a.zip"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("pkg/", b"")
        z.writestr("pkg/mod.py", b"print('hi')\n")
        z.writestr("pkg\\win.txt", b"backslashes\n")
        z.writestr("../escape.txt", b"no\n")
        link = zipfile.ZipInfo("pkg/link")
        link.external_attr = 0o120777 << 16
        z.writestr(link, b"mod.py")
    fields, notes = rp.archive.build_from_archive(path, tmp_path / "s.zip")
    files = {e[0]: e for e in fields["files"]}
    assert set(files) == {"mod.py", "win.txt", "link"}
    assert files["link"][3:] == ["l", "mod.py"]
    assert any("outside the archive" in n for n in notes)
    bad = tmp_path / "b.tar.gz"
    bad.write_bytes(b"\x1f\x8b not really")
    with pytest.raises(rp.models.PackError):
        rp.archive.build_from_archive(bad, tmp_path / "t.zip")


# -- globs, read, grep -------------------------------------------------------------------------

def test_globs():
    ok = rp.globs.matcher(None, "**/*.pdf")
    assert ok("docs/Manual.PDF") and ok("a.pdf") and not ok("a.pdfx")
    ok = rp.globs.matcher(None, "*.py")  # no slash: the name at any depth
    assert ok("x.py") and ok("a/b/x.py") and not ok("a/b/x.pyc")
    ok = rp.globs.matcher(None, "src/*.c")
    assert ok("src/a.c") and not ok("src/sub/a.c") and not ok("lib/src/a.c")
    ok = rp.globs.matcher(None, "*.{md,rst}, !CHANGELOG.md")
    assert ok("README.md") and ok("doc/x.rst") and not ok("CHANGELOG.md")
    ok = rp.globs.matcher("src", "*.h")
    assert ok("src/a.h") and ok("src/sub/b.h") and not ok("include/c.h")
    ok = rp.globs.matcher(None, "docs/")
    assert ok("docs/a/b.txt") and not ok("src/docs.txt")
    assert rp.globs.matcher(None, "file[0-9].txt")("file3.txt") and not rp.globs.matcher(None, "file[!0-9].txt")("file3.txt")


def test_slice_text():
    text = "".join(f"line {i}\n" for i in range(1, 101))
    body, total, first, last, nxt, nxt_off, note = rp.actions.slice_text(text, None, 0, 60)
    assert total == 100 and first == 1 and body.splitlines()[0] == "  1\tline 1"
    assert nxt == last + 1 and text[nxt_off:].startswith(f"line {nxt}\n")
    body, *_ = rp.actions.slice_text(text, 50, 0, 30)
    assert body.startswith(" 50\tline 50")
    body, _, first, *_ = rp.actions.slice_text(text, None, text.index("line 70"), 30)
    assert first == 70
    long = "a" * 500 + "b" * 500
    body, total, first, last, nxt, nxt_off, note = rp.actions.slice_text(long, None, 0, 200)
    assert (total, first, last, nxt, nxt_off) == (1, 1, 1, 1, 198) and body == "1\t" + "a" * 198 + " …"
    assert note == "line 1 is 1,000 characters long; its characters 1 to 198 are shown, offset=198 reads on"
    # an offset inside a long line reads on from there; its start came back
    # for every offset, and the reply said nothing was cut
    body, total, first, last, nxt, nxt_off, note = rp.actions.slice_text(long, None, 396, 200)
    assert (first, last, nxt, nxt_off) == (1, 1, 1, 594) and body == "1\t" + "a" * 104 + "b" * 94 + " …"
    body, total, first, last, nxt, nxt_off, note = rp.actions.slice_text(long + "\nend\n", None, 990, 200)
    assert (body, first, last, nxt, nxt_off) == ("1\t" + "b" * 10 + "\n2\tend", 1, 2, None, None)
    assert note == "line 1 is shown from its character 991"
    # a line exactly as long as one row is whole, from its start
    body, *_, nxt_off, note = rp.actions.slice_text("c" * 198 + "\n", None, 50, 200)
    assert body == "1\t" + "c" * 198 and nxt_off is None and note == ""


def _archive_store(tmp_path, files):
    path = tmp_path / "in.tar.gz"
    path.write_bytes(_tar([(f"top/{k}", "file", v) for k, v in files.items()]))
    fields, notes = rp.archive.build_from_archive(path, tmp_path / "files.zip.tmp")
    folder = tmp_path / "store"
    folder.mkdir()
    return rp.store.publish(folder, fields, notes, tmp_path / "files.zip.tmp", {"label": "test", "kind": "archive", "notes": []})


def test_grep_and_read(tmp_path):
    many = "".join("anubis here\n" if i % 2 else "nothing\n" for i in range(40))
    toll = b"import os\n\ndef pay_anubis(page):\n    # Anubis wants a proof of work\n    return page\n"
    store = _archive_store(tmp_path, {
        "src/toll.py": toll,
        "src/many.txt": many.encode(), "img.png": b"\x89PNG\r\n\x1a\n\x00\x00anubis",
        "docs/notes.md": b"nothing to see\n"})
    src = rp.source.parse_source("https://example.org/x.tar.gz")
    rx, note = rp.grep.compile_pattern("anubis", False, False)
    with store.open() as reader:
        res = rp.grep.grep_store(store, reader, rx, rp.globs.matcher(None, None), 1, 50)
    assert res.binary == 1 and res.matched_files == 2 and res.searched == 3
    assert res.total == 2 + 20 and res.capped_files == 1
    first = res.matches[0]
    assert (first.path, first.line) == ("src/many.txt", 2) and first.before == ["nothing"] and first.after == ["nothing"]
    assert [m.line for m in res.matches if m.path == "src/toll.py"] == [3, 4]
    rx, _ = rp.grep.compile_pattern("Anubis", True, False)
    with store.open() as reader:
        assert rp.grep.grep_store(store, reader, rx, rp.globs.matcher("src", "*.py"), 0, 50).total == 1
    rx, note = rp.grep.compile_pattern("pay_anubis(", False, False)  # no valid regex: plain text
    assert note and rx.search("x = pay_anubis(page)")
    with store.open() as reader:
        out, notes, err = rp.actions.read_file(store, reader, src, "", "src/toll.py", 3, 0, 12000)
        assert not err and out.start_line == 3 and out.text.startswith("3\tdef pay_anubis")
        assert out.lines_total == 5 and not out.truncated
        out, notes, err = rp.actions.read_file(store, reader, src, "", "img.png", None, 0, 12000)
        assert out.kind == "binary" and "png image" in notes[0]
        _, _, err = rp.actions.read_file(store, reader, src, "", "src/tol.py", None, 0, 12000)
        assert "did you mean" in err and "src/toll.py" in err
        assert rp.actions.read_file(store, reader, src, "", "src", None, 0, 12000)[2] == "dir"
    entries, total, cut = rp.actions.tree_listing(store, "", None, 3)
    assert total == 6 and [e.path for e in entries] == ["docs/", "src/", "img.png"] and not cut
    assert entries[1].files == 2 and entries[1].size == len(many) + len(toll)
    entries, total, _ = rp.actions.tree_listing(store, "", "**/*.md", 10)
    assert [e.path for e in entries] == ["docs/notes.md"] and total == 1
    assert rp.actions.tree_listing(store, "nowhere", None, 10) == (None, 0, False)
    # the reply budget cuts long lists, and says so
    entries, total, cut = rp.actions.tree_listing(store, "", None, 100, budget=150)
    assert cut and len(entries) == 2 and total == 6
    rx, _ = rp.grep.compile_pattern("anubis", False, False)
    with store.open() as reader:
        res = rp.grep.grep_store(store, reader, rx, rp.globs.matcher(None, None), 2, 50, budget=300)
    assert res.over_budget and 0 < len(res.matches) < 5 and res.total == 22


# -- the overview -----------------------------------------------------------------------------------

def test_manifests_license_readme():
    m = rp.actions.parse_manifest("package.json", json.dumps({
        "name": "x", "version": "1.0.0", "description": "an x", "license": "MIT", "scripts": {"build": "tsc"},
        "dependencies": {"a": "^1"}, "devDependencies": {"b": "^2"}, "bin": {"x": "cli.js"}}).encode())
    assert (m.kind, m.name, m.version, m.license, m.dependencies, m.scripts) == ("npm", "x", "1.0.0", "MIT", ["a"], ["build"])
    assert m.extra["dev dependencies"] == "b" and m.extra["bin"] == "x"
    m = rp.actions.parse_manifest("pyproject.toml", b'[project]\nname = "weltsuche"\nversion = "0.3.0"\n'
                                            b'requires-python = ">=3.11"\ndependencies = ["mcp>=1.20,<2", "curl_cffi>=0.11"]\n')
    assert (m.name, m.dependencies, m.extra["requires-python"]) == ("weltsuche", ["mcp", "curl_cffi"], ">=3.11")
    m = rp.actions.parse_manifest("crates/a/Cargo.toml", b'[package]\nname = "a"\nversion.workspace = true\nedition = "2021"\n'
                                                 b'[dependencies]\nserde = "1"\n')
    assert (m.name, m.version, m.dependencies, m.extra["edition"]) == ("a", "workspace", ["serde"], "2021")
    m = rp.actions.parse_manifest("go.mod", b"module example.org/x\n\ngo 1.22\n\nrequire (\n\tgithub.com/a/b v1.2.3\n"
                                    b"\tgolang.org/x/net v0.20.0 // indirect\n)\n")
    assert (m.name, m.dependencies, m.extra["go"]) == ("example.org/x", ["github.com/a/b", "golang.org/x/net"], "1.22")
    assert rp.actions.parse_manifest("README.md", b"x") is None
    with pytest.raises(ValueError):
        rp.actions.parse_manifest("package.json", b"{broken")
    assert rp.actions.identify_license("MIT License\n\nPermission is hereby granted, free of charge, to any person") == "MIT"
    assert rp.actions.identify_license("  GNU GENERAL PUBLIC LICENSE\n  Version 3, 29 June 2007") == "GPL-3.0"
    assert rp.actions.identify_license("GNU LESSER GENERAL PUBLIC LICENSE Version 2.1") == "LGPL-2.1"
    assert rp.actions.identify_license("SPDX-License-Identifier: GPL-2.0 WITH Linux-syscall-note\n") == "GPL-2.0 WITH Linux-syscall-note"
    readme = ('<p align="center"><img src="logo.png"></p>\n[![ci](https://x/b.svg)](https://x) ![v](https://y/v.svg)\n'
              "# Tool\n\nUse `Vec<T>` here.\n")
    assert rp.actions.readme_excerpt(readme) == "# Tool\n\nUse `Vec<T>` here."
    rst = (".. image:: https://img.shields.io/pypi/v/six.svg\n   :target: https://pypi.org/project/six/\n   :alt: six\n\n"
           "Six is a Python 2 and 3 compatibility library.\n")
    assert rp.actions.readme_excerpt(rst) == "Six is a Python 2 and 3 compatibility library."


def test_build_overview(tmp_path):
    store = _archive_store(tmp_path, {
        "README.md": b"# demo\n\nA demo project that shows what the overview reads from a repository.\n",
        "LICENSE": b"MIT License\n\nPermission is hereby granted, free of charge, to any person obtaining a copy",
        "package.json": b'{"name": "demo", "version": "2.0.0", "dependencies": {"left-pad": "1"}}',
        "src/index.ts": b"export const x = 1;\n" * 50, "src/util.js": b"module.exports = 1;\n",
        "Dockerfile": b"FROM scratch\n", "node_modules/dep/index.js": b"x" * 5000})
    with store.open() as reader:
        ov = rp.actions.build_overview(store, reader, {"facts": ["★3"]})
    assert ov.description.startswith("A demo project") and ov.license == "MIT (LICENSE)"
    assert ov.readme == "README.md" and ov.manifests[0].name == "demo" and ov.facts == ["★3"]
    # node_modules is not the project's code: its 5,000 bytes do not count
    assert list(ov.languages) == ["TypeScript", "JavaScript", "Dockerfile"]
    assert "Dockerfile (Dockerfile)" in ov.also and ov.files == 7
    assert {e.path for e in ov.top_level_tree} >= {"src/", "node_modules/", "README.md"}


# -- the guarded request loop ---------------------------------------------------------------------

class _FakeResp:
    def __init__(self, status, headers=None, chunks=(), ip="93.184.216.34"):
        self.status_code, self.headers, self._chunks, self.primary_ip = status, headers or {}, list(chunks), ip
        self.quit_now, self.url = None, ""

    async def aiter_content(self):
        for c in self._chunks:
            yield c

    async def aclose(self):
        pass


class _FakeSession:
    def __init__(self, script):
        self.script, self.calls, self.curl_options = list(script), [], {}
        # a jar object of its own, as curl's is: net counts the requests out per jar
        self.cookies = SimpleNamespace(jar=object())

    async def request(self, method, url, headers=None, data=None, allow_redirects=None, stream=None, timeout=None,
                      **kw):
        assert allow_redirects is False and stream is True
        self.calls.append((method, url, dict(headers or {})))
        answer = self.script.pop(0)
        answer.url = answer.url or url  # curl's effective url
        return answer


def _http(session):
    # net.Http's own redirect follower and hop (vetting, pins, the
    # connected-address check) on a stand-in with its pin list
    http = SimpleNamespace(session=lambda name: session, headers=lambda lang, referer=None, document=True: {},
                           _pins={}, _pins_held=collections.Counter(),
                           # no repo session holds a login (net.Http._within_login, which _hop asks first)
                           _confined=SimpleNamespace(get=lambda jar: None))
    http._within_login = lambda s, url: net.Http._within_login(http, s, url)
    http.confines = lambda jar: False
    http._out = collections.Counter()
    http._login_gate = lambda s, jar, url: net.Http._login_gate(http, s, jar, url)
    http._pin = lambda host, port, addresses: net.Http._pin(http, host, port, addresses)
    http._hop = lambda s, method, url, **kw: net.Http._hop(http, s, method, url, **kw)
    http._follow = lambda s, method, url, allow_redirects=True, **kw: net.Http._follow(http, s, method, url,
                                                                                       allow_redirects, **kw)
    return http


def test_send_vets_every_hop_and_keeps_secrets_on_their_host(monkeypatch):
    vetted = []

    async def vet(url):
        vetted.append(url)
        host = urlsplit(url).hostname
        if host == "10.0.0.1":
            raise net.UnsafeUrl(f"{url}: private")
        return host, 443, ["93.184.216.34"]

    monkeypatch.setattr(net, "vet_url", vet)
    s = _FakeSession([_FakeResp(301, {"location": "https://other.example/next"}), _FakeResp(200, {}, [b"ok", b"!"])])
    rt = SimpleNamespace(config=config(), http=_http(s), breakers=QuietBreakers())
    r = asyncio.run(rp.transport._send(rt, "GET", "https://api.github.com/x", headers={"Authorization": "Bearer t"}))
    assert r.body == b"ok!" and r.url == "https://other.example/next"
    assert vetted == ["https://api.github.com/x", "https://other.example/next"]
    assert "Authorization" in s.calls[0][2] and "Authorization" not in s.calls[1][2]
    assert any("other.example:443:93.184.216.34" in e for e in s.curl_options[CurlOpt.RESOLVE])
    # a redirect into the local network is refused before it goes out
    s = _FakeSession([_FakeResp(302, {"location": "https://10.0.0.1/admin"})])
    rt = SimpleNamespace(config=config(), http=_http(s), breakers=QuietBreakers())
    with pytest.raises(net.UnsafeUrl):
        asyncio.run(rp.transport._send(rt, "GET", "https://example.org/a"))
    assert len(s.calls) == 1
    # a body past its cap stops the transfer
    s = _FakeSession([_FakeResp(200, {}, [b"x" * 600, b"x" * 600])])
    rt = SimpleNamespace(config=config(), http=_http(s), breakers=QuietBreakers())
    with pytest.raises(rp.models._TooBig):
        asyncio.run(rp.transport._send(rt, "GET", "https://example.org/big", cap=1000))


# -- the whole tool against a fake git server -------------------------------------------------------

class FakeServer:
    """answers _send as a v2 git server (with filter and shallow) holding
    one FakeRepo, and github's api and grep.app."""

    def __init__(self, fake):
        self.fake, self.calls = fake, []

    async def __call__(self, rt, method, url, *, headers=None, data=None, cap=8_000_000, sink=None, bucket=None,
                       gap=None, spaced=True, deadline_s=None):
        self.calls.append((method, url, data))
        if url.endswith("/info/refs?service=git-upload-pack"):
            body = (rp.gitproto.pkt("# service=git-upload-pack\n") + rp.gitproto.FLUSH + rp.gitproto.pkt("version 2\n") + rp.gitproto.pkt("ls-refs=unborn\n")
                    + rp.gitproto.pkt("fetch=shallow wait-for-done filter\n") + rp.gitproto.pkt("object-format=sha1\n") + rp.gitproto.FLUSH)
            return rp.transport._Resp(200, {"content-type": "application/x-git-upload-pack-advertisement"}, body, url)
        if url.endswith("/git-upload-pack") and b"command=ls-refs" in data:
            body = (rp.gitproto.pkt(f"{self.fake.sha} HEAD symref-target:refs/heads/main\n") + rp.gitproto.pkt(f"{self.fake.sha} refs/heads/main\n")
                    + rp.gitproto.FLUSH)
            return rp.transport._Resp(200, {"content-type": "application/x-git-upload-pack-result"}, body, url)
        if url.endswith("/git-upload-pack"):
            lines = [p.decode().strip() for n, p in rp.gitproto.pkt_lines(data) if n >= 4]
            wants = [x.split()[1] for x in lines if x.startswith("want ")]
            if "deepen 1" in lines:
                pack = self.fake.pack(blobs="filter blob:none" not in lines)
            else:
                pack = self.fake.pack(only=set(wants))
            answer = rp.gitproto.pkt("packfile\n") + _sideband(pack, size=97) + rp.gitproto.FLUSH
            for i in range(0, len(answer), 50):
                await sink.write(answer[i:i + 50])
            return rp.transport._Resp(200, {}, b"", url)
        if "api.github.com" in url:
            body = json.dumps({"description": "a fake repository", "stargazers_count": 42, "forks_count": 1,
                               "license": {"spdx_id": "MIT"}, "topics": ["mcp"]}).encode()
            return rp.transport._Resp(200, {"content-type": "application/json"}, body, url)
        if "grep.app" in url:
            snippet = ('<table><tr data-line="6"><td><pre>{</pre></td></tr><tr data-line="7"><td><pre>call '
                       '<mark>anubis</mark>()</pre></td></tr><tr data-line="8"><td><pre>}</pre></td></tr>'
                       '<tr data-line="40"><td><pre>far away</pre></td></tr></table>')
            body = json.dumps({"hits": {"total": 1, "hits": [{"path": "src/far.c", "content": {"snippet": snippet}}]}})
            return rp.transport._Resp(200, {"content-type": "application/json"}, body.encode(), url)
        return rp.transport._Resp(404, {}, b"not here", url)


def _rt(tmp_path, **over):
    return SimpleNamespace(config=config(**over), data_dir=tmp_path, cache=MemCache(), breakers=QuietBreakers(),
                           http=None)


@pytest.fixture(autouse=True)
def repo_settings():
    """the settings a repo() call sets for its parts (limits.CONFIG), for
    the parts the tests call on their own."""
    token = rp.limits.CONFIG.set(config())
    yield
    rp.limits.CONFIG.reset(token)


FILES = {"README.md": b"# fake\n\nA fake repository that the repo tool reads in its offline tests.\n",
         "src/main.py": b"import os\n\ndef anubis_toll():\n    return 'anubis'\n",
         "src/data.json": b'{"anubis": true}\n', "pyproject.toml": b'[project]\nname = "fake"\nversion = "1.0"\n'}


def test_repo_downloads_once_then_reads_the_stored_copy(tmp_path, monkeypatch):
    server = FakeServer(FakeRepo(FILES))
    monkeypatch.setattr(rp.transport, "_send", server)
    rt = _rt(tmp_path)
    r = asyncio.run(rp.repo(rt, "https://github.com/o/r"))
    assert not r.error, r.error
    assert r.action == "overview" and r.ref == "main" and r.sha == server.fake.sha and not r.cached
    assert r.overview.description == "a fake repository" and "★42" in r.overview.facts and r.overview.license == "MIT"
    assert r.overview.manifests[0].name == "fake" and r.overview.last_commit.subject == "add things"
    assert r.via.startswith("git: shallow fetch") and r.blob_url == f"https://github.com/o/r/blob/{server.fake.sha}/{{path}}#L{{line}}"
    fetches = [c for c in server.calls if c[1].endswith("git-upload-pack") and b"command=fetch" in (c[2] or b"")]
    assert len(fetches) == 1
    before = len(server.calls)
    g = asyncio.run(rp.repo(rt, "github.com/o/r", "grep", pattern="anubis", glob="*.py"))
    assert len(server.calls) == before and g.cached  # the stored copy, no request
    assert (g.total, g.matched_files, g.searched) == (2, 1, 1) and g.matches[0].line == 3
    t = asyncio.run(rp.repo(rt, "o/r", "tree"))
    assert [e.path for e in t.tree][:2] == ["src/", "README.md"] and t.total == 5
    f = asyncio.run(rp.repo(rt, "https://github.com/o/r/blob/main/src/main.py#L3"))
    assert f.action == "read" and f.file.text.startswith("3\tdef anubis_toll") and not f.error
    files = asyncio.run(rp.repo(rt, "o/r", "files", glob="**/*.json"))
    assert [e.path for e in files.tree] == ["src/data.json"]
    # an empty answer says what was searched
    none = asyncio.run(rp.repo(rt, "o/r", "files", glob="**/*.pdf"))
    assert none.tree == [] and any("no path under / matches **/*.pdf" in n for n in none.notes)
    miss = asyncio.run(rp.repo(rt, "o/r", "grep", pattern="nowhere-to-be-found"))
    assert miss.total == 0 and any("no line matches" in n and "4 text files" in n for n in miss.notes)
    # no download is left half-written
    assert not list((tmp_path / "repos").rglob("*.tmp"))
    # fresh: downloaded again
    again = asyncio.run(rp.repo(rt, "o/r", "tree", fresh=True))
    assert not again.cached and len([c for c in server.calls if b"command=fetch" in (c[2] or b"")]) == 2


def test_parallel_calls_download_once(tmp_path, monkeypatch):
    server = FakeServer(FakeRepo(FILES))
    monkeypatch.setattr(rp.transport, "_send", server)
    rt = _rt(tmp_path)

    async def both():
        return await asyncio.gather(rp.repo(rt, "https://github.com/o/r", "overview"),
                                    rp.repo(rt, "https://github.com/o/r", "grep", pattern="anubis"))

    ov, g = asyncio.run(both())
    assert not ov.error and not g.error and g.total == 3
    assert len([c for c in server.calls if b"command=fetch" in (c[2] or b"")]) == 1
    # a url naming another ref of the same branch shares the copy too
    r = asyncio.run(rp.repo(rt, "https://github.com/o/r", "read", path="README.md", ref="main"))
    assert not r.error and r.cached and "has not moved" in r.via


def test_big_repository_is_listed_then_fetched_file_by_file(tmp_path, monkeypatch):
    server = FakeServer(FakeRepo(FILES))
    monkeypatch.setattr(rp.transport, "_send", server)
    monkeypatch.setattr(rp.download, "BIG_OBJECTS", 3)
    rt = _rt(tmp_path)
    t = asyncio.run(rp.repo(rt, "https://codeberg.org/o/r", "tree"))
    assert not t.error, t.error
    assert "tree-only fetch" in t.via and any("big repository" in n for n in t.notes)
    assert {e.path: e.size for e in t.tree}["README.md"] is None  # sizes come with the files
    f = asyncio.run(rp.repo(rt, "https://codeberg.org/o/r", "read", path="src/main.py"))
    assert not f.error, f.error
    assert "anubis_toll" in f.file.text
    blob_fetches = [c for c in server.calls if b"command=fetch" in (c[2] or b"") and b"deepen" not in c[2]]
    assert len(blob_fetches) == 1 and server.fake.sha.encode() not in blob_fetches[0][2]
    g = asyncio.run(rp.repo(rt, "https://codeberg.org/o/r", "grep", pattern="anubis", path="src"))
    assert g.total == 3 and g.matched_files == 2
    ov = asyncio.run(rp.repo(rt, "https://codeberg.org/o/r", "overview"))
    assert ov.overview.readme == "README.md" and ov.overview.manifests[0].name == "fake"
    # a src/ url that names a file reads it
    f = asyncio.run(rp.repo(rt, "https://codeberg.org/o/r/src/branch/main/src/data.json"))
    assert f.action == "read" and '"anubis"' in f.file.text


def test_too_broad_grep_of_a_big_repository_says_what_narrows_it(tmp_path, monkeypatch):
    monkeypatch.setattr(rp.transport, "_send", FakeServer(FakeRepo(FILES)))
    monkeypatch.setattr(rp.download, "BIG_OBJECTS", 3)
    monkeypatch.setattr(rp.download, "ON_DEMAND_MAX_FILES", 1)
    rt = _rt(tmp_path)
    # the overview fetches its few files whatever the cap; the code it did
    # not fetch has no size yet, so languages are counted by files
    ov = asyncio.run(rp.repo(rt, "https://codeberg.org/o/r"))
    assert not ov.error, ov.error
    assert ov.overview.readme == "README.md" and any("counted by files" in f for f in ov.overview.facts)
    g = asyncio.run(rp.repo(rt, "https://codeberg.org/o/r", "grep", pattern="anubis"))
    # the cap the fetch applied, in the message too
    assert g.error == ("2 files in scope, more than the 1 one grep of a big repository fetches; narrow with path (a "
                       "folder) or glob")


def test_big_github_repository_greps_through_grepapp(tmp_path, monkeypatch):
    server = FakeServer(FakeRepo(FILES))
    monkeypatch.setattr(rp.transport, "_send", server)
    monkeypatch.setattr(rp.download, "BIG_OBJECTS", 3)
    monkeypatch.setattr(rp.download, "ON_DEMAND_MAX_FILES", 1)
    g = asyncio.run(rp.repo(_rt(tmp_path), "https://github.com/o/r", "grep", pattern="anubis"))
    assert not g.error, g.error
    assert [(m.path, m.line, m.text) for m in g.matches] == [("src/far.c", 7, "call anubis()")]
    # the snippet's neighbouring lines are the context; line 40 is not a neighbour
    assert (g.matches[0].before, g.matches[0].after) == (["{"], ["}"])
    assert "grep.app" in g.via and any("grep.app" in n for n in g.notes)
    assert any("80" not in n and "objects in the pack, more than 3" in n for n in g.notes)


def test_failures_are_named(tmp_path, monkeypatch):
    rt = _rt(tmp_path)
    assert "not a repository" in asyncio.run(rp.repo(rt, "nothing at all")).error
    assert "unknown action" in asyncio.run(rp.repo(rt, "o/r", "explode")).error
    assert "needs a pattern" in asyncio.run(rp.repo(rt, "o/r", "grep")).error

    async def down(rt_, method, url, **kw):
        if "codeload" in url:
            return rp.transport._Resp(503, {"content-type": "text/plain"}, b"busy", url)
        return rp.transport._Resp(404, {"content-type": "text/plain"}, b"", url)

    monkeypatch.setattr(rp.transport, "_send", down)
    r = asyncio.run(rp.repo(rt, "https://github.com/o/r"))
    # every route is named: both git spellings, then the archive
    assert "r.git: http 404" in r.error and "codeload.github.com" in r.error and "http 503" in r.error

    async def boom(rt_, method, url, **kw):
        raise ZeroDivisionError("a bug")

    monkeypatch.setattr(rp.transport, "_send", boom)
    r = asyncio.run(rp.repo(rt, "https://codeberg.org/o/r", fresh=True))
    assert r.error.startswith("internal ZeroDivisionError") and "weltsuche.log" in r.error


def test_package_spec_reads_the_registry_tarball(tmp_path, monkeypatch):
    tgz = _tar([("package/package.json", "file", b'{"name": "left-pad", "version": "1.3.0"}'),
                ("package/index.js", "file", b"module.exports = leftPad;\n")])

    async def registry(rt_, method, url, *, sink=None, **kw):
        if url.startswith("https://registry.npmjs.org/left-pad/latest"):
            body = json.dumps({"version": "1.3.0", "description": "pad", "dist": {"tarball": "https://registry.npmjs.org/left-pad/-/left-pad-1.3.0.tgz"}})
            return rp.transport._Resp(200, {"content-type": "application/json"}, body.encode(), url)
        if url.endswith(".tgz"):
            await sink.write(tgz)
            return rp.transport._Resp(200, {"content-type": "application/octet-stream"}, b"", url)
        return rp.transport._Resp(404, {}, b"", url)

    monkeypatch.setattr(rp.transport, "_send", registry)
    r = asyncio.run(rp.repo(_rt(tmp_path), "npm:left-pad", "overview"))
    assert not r.error, r.error
    assert r.ref == "1.3.0" and r.overview.description == "pad" and r.overview.manifests[0].name == "left-pad"


def test_prune_keeps_recent_and_fits_the_budget(tmp_path, monkeypatch):
    root = tmp_path / "repos"
    names = {k: rp.store._slug(f"git|h/o/{k}|HEAD") for k in ("old", "mid", "new")}
    for key, age, size in (("old", 8 * 86400, 10), ("mid", 3600, 600), ("new", 60, 600)):
        d = root / names[key]
        d.mkdir(parents=True)
        (d / "index.json").write_bytes(b"x" * size)
        os.utime(d / "index.json", (time.time() - age, time.time() - age))
        tmp = rp.download._tmp(d, ".pack")
        tmp.write_bytes(b"partial")
        os.utime(tmp, (time.time() - 7200, time.time() - 7200))
    monkeypatch.setattr(rp.store, "DISK_BUDGET_BYTES", 1000)
    assert rp.store.prune(root) == 2
    assert [p.name for p in root.iterdir()] == [names["new"]] and not list(root.rglob("*.tmp"))


# -- the attacker's pass (2026-11-24): each test is a bug that was found and fixed ----------------

def _store_of(tmp_path, files):
    d = tmp_path / f"s{time.time_ns()}"
    d.mkdir(parents=True)
    return _archive_store(d, files)


def test_wrong_argument_types_come_back_as_errors(tmp_path):
    # a url given as a list or a number, a pattern as a list: repo() raised
    # AttributeError, and it must never raise
    rt = _rt(tmp_path)
    for kw in ({"url": 123}, {"url": ["o/r"]}, {"url": None}, {"url": "o/r", "action": "grep", "pattern": ["x"]},
               {"url": "o/r", "glob": 5}, {"url": "o/r", "action": 3}):
        r = asyncio.run(rp.repo(rt, **kw))
        assert r.error and "internal" not in r.error, (kw, r.error)


def test_a_host_name_no_request_can_carry_is_named(tmp_path):
    # a dns label past 63 characters: the idna codec raised UnicodeError out
    # of vet_url, reported as a weltsuche bug. no request may go out
    s = _FakeSession([])
    rt = SimpleNamespace(config=config(), http=_http(s), breakers=QuietBreakers(), data_dir=tmp_path, cache=MemCache())
    r = asyncio.run(rp.repo(rt, "https://" + "a" * 70 + ".example/o/r"))
    assert "not a usable host name" in r.error and "internal" not in r.error and not s.calls


def test_globs_cannot_backtrack_or_raise():
    for g in ("[!]", "[z-a].txt", "x[", "[]]"):  # [!] and [z-a] raised re.error
        rp.globs.matcher(None, g)("a/b.txt")
    t = time.perf_counter()
    ok = rp.globs.matcher(None, "**/a/**/a/**/a/**/b")  # took 9 s on a 400-character path
    assert not ok("a/" * 2000 + "x") and ok("a/x/a/a/y/b")
    star = rp.globs.matcher(None, "*a*a*a*a*a*b")
    assert not star("a" * 5000) and star("xaxaxaxaxab")
    assert time.perf_counter() - t < 1.0
    with pytest.raises(rp.models._Failed):
        rp.globs.split_globs("{a,b}" * 20)  # a million patterns
    assert rp.globs.split_globs("{a}" * 1200) == ["a" * 1200]  # RecursionError before
    r = asyncio.run(rp.repo(SimpleNamespace(), "o/r", "files", glob="{a,b}" * 20))
    assert "expands to more than" in r.error


def _ofs_into_the_middle():
    base = b"x" * 1000
    d, _ = make_delta(base, [("copy", 0, 10)])
    body = bytearray(make_pack([("obj", 3, base), ("obj", 3, b"y" * 50)])[:-20])
    body[8:12] = (3).to_bytes(4, "big")
    start = len(body)
    body += _obj_header(6, len(d)) + _ofs(start - 15) + zlib.compress(d)
    return bytes(body + hashlib.sha1(body).digest())


def test_pack_bombs_stop_early_and_small():
    base = bytes(range(256)) * 256
    # one copy instruction byte copies 64 kb: 655 bytes of pack made 197 mb
    bomb = make_pack([("obj", 3, base), ("ofs", 0, _varint(len(base)) + _varint(10) + b"\x80" * 5000)])
    zeros = bytearray(b"PACK" + (2).to_bytes(4, "big") + (1).to_bytes(4, "big"))
    zeros += _obj_header(3, 10) + zlib.compress(b"\0" * 50_000_000, 9)  # declares 10 bytes
    zeros = bytes(zeros + hashlib.sha1(zeros).digest())
    middle = _ofs_into_the_middle()  # a KeyError, reported as a weltsuche bug
    many = make_pack([("obj", 3, bytes([i]) * 1_000_000) for i in range(40)])
    tracemalloc.start()
    try:
        for pack, words in ((bomb, "writes past"), (zeros, "inflates past"), (middle, "where no object starts")):
            with pytest.raises(rp.models.PackError, match=words):
                rp.pack.PackReader(pack).scan(lambda *a: None)
        with pytest.raises(rp.models.PackError, match="decompression bomb"):
            rp.pack.PackReader(many, budget=10_000_000).scan(lambda *a: None)
        stop = threading.Event()
        stop.set()
        with pytest.raises(rp.models.PackError, match="stopped"):
            rp.pack.PackReader(many).scan(lambda *a: None, stop)
        _, top = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert top < 30e6


def test_objects_too_big_to_keep_are_read_past(tmp_path, monkeypatch):
    big, small = b"b" * 5000, b"kept\n"
    d, _ = make_delta(big, [("copy", 0, 100), ("insert", b"!")])
    grow, _ = make_delta(small, [("insert", b"z" * 127)] * 10)  # a delta whose result is too big
    pack = make_pack([("obj", 3, big), ("ofs", 0, d), ("obj", 3, small), ("ref", rp.pack.git_id(3, big), d),
                      ("ofs", 2, grow)])
    seen = {}
    reader = rp.pack.PackReader(pack, max_object=1000)
    reader.scan(lambda oid, kind, data: seen.__setitem__(oid, data))
    reader.verify()
    # the big blob, both deltas made from it (one names its base by an id
    # that was never computed: not a thin pack) and the delta that grows
    assert list(seen.values()) == [small] and len(reader.dropped) == 4
    monkeypatch.setattr(rp.pack, "MAX_OBJECT_BYTES", 1000)
    fake = FakeRepo({"README.md": b"# r\n", "src/big.bin": b"\1" * 5000})
    (tmp_path / "p.pack").write_bytes(fake.pack())
    fields, notes = rp.pack.build_from_pack(tmp_path / "p.pack", fake.sha, tmp_path / "s.zip", False)
    assert {e[0]: e[3] for e in fields["files"]}["src/big.bin"] == "o" and any("read past" in n for n in notes)
    # a file fetched on its own past MAX_FETCH_BLOB_BYTES is named, not held
    (tmp_path / "b.pack").write_bytes(fake.pack(only={rp.pack.git_id(3, b"\1" * 5000)}))
    assert rp.pack.build_blob_zip(tmp_path / "b.pack", tmp_path / "b.zip", max_object=1000) == ({}, 1)


def test_tree_walk_names_every_limit(monkeypatch):
    blob = rp.pack.git_id(3, b"x\n")

    def chain(levels, leaf):
        trees, child = {}, leaf
        for i in range(levels):
            cid = rp.pack.git_id(2, child)
            trees[cid] = child
            child = tree((b"40000", f"d{i}", cid))
        trees[rp.pack.git_id(2, child)] = child
        return trees, rp.pack.git_id(2, child)

    monkeypatch.setattr(rp.pack, "MAX_TREE_DEPTH", 5)
    trees, root = chain(8, tree((b"100644", "leaf.txt", blob)))
    notes = []
    assert rp.pack.walk_tree(trees, root, notes) == [] and any("deeper than 5 levels" in n for n in notes)  # was silent
    # folders only, ten on each of four levels: the file cap never ended it
    monkeypatch.setattr(rp.pack, "MAX_TREE_VISITS", 300)
    trees, child = {}, tree()
    for _ in range(4):
        cid = rp.pack.git_id(2, child)
        trees[cid] = child
        child = tree(*[(b"40000", f"d{i}", cid) for i in range(10)])
    root = rp.pack.git_id(2, child)
    trees[root] = child
    notes = []
    assert rp.pack.walk_tree(trees, root, notes) == [] and any("the listing stops there" in n for n in notes)
    # a folder written as 040000; names that are not utf-8; a path too long
    monkeypatch.setattr(rp.pack, "MAX_PATH_CHARS", 30)
    sub = tree((b"100644", "a.txt", blob))
    names = (b"100644 \xe9.txt\0" + bytes.fromhex(blob) + b"100644 \xe8.txt\0" + bytes.fromhex(blob)
             + b"040000 old\0" + bytes.fromhex(rp.pack.git_id(2, sub)) + b"100644 " + b"n" * 40 + b"\0" + bytes.fromhex(blob))
    trees = {rp.pack.git_id(2, sub): sub, rp.pack.git_id(2, names): names}
    notes = []
    out = rp.pack.walk_tree(trees, rp.pack.git_id(2, names), notes)
    assert [e[0] for e in out] == ["old/a.txt", "è.txt", "é.txt"]
    assert any("not utf-8" in n for n in notes) and any("longer than 30" in n for n in notes)


def test_hostile_author_lines_neither_stall_nor_raise():
    t = time.perf_counter()
    assert rp.pack._who(b" <" * 200_000 + b" 1 +0000x")[1] == ""  # the old pattern was quadratic
    assert time.perf_counter() - t < 0.5
    assert rp.pack._who(b"A U Thor <a@b> 99999999999999999999 -0500")[1] == ""  # OverflowError out of the pack reading
    assert rp.pack._who(b"A U Thor <a@b> 1700000000 +9999")[1] == ""
    assert rp.pack._who(b"A U Thor <a@example.org> 1700000000 -0500") == ("A U Thor", "2023-11-14T17:13:20-05:00")
    _, c = rp.pack.parse_commit("c" * 40, b"tree " + b"a" * 40 + b"\nauthor X <x@y> 99999999999999999999 +0000\n\nsubj\n")
    assert c.subject == "subj" and c.date == ""


def test_tar_bombs_are_stopped_by_name(tmp_path, monkeypatch):
    # a pax header of 300 kb with a 64 kb cap (a 1.9 mb .tar.gz held 400 mb)
    monkeypatch.setattr(rp.archive, "TAR_HEADER_MAX_BYTES", 64_000)
    raw = io.BytesIO()
    with gzip.GzipFile(fileobj=raw, mode="wb") as gz:
        info = tarfile.TarInfo("././@PaxHeader")
        info.type, info.size = tarfile.XHDTYPE, 300_000
        gz.write(info.tobuf(format=tarfile.USTAR_FORMAT) + b"9" * 300_000 + b"\0" * (512 - 300_000 % 512) + b"\0" * 1024)
    (tmp_path / "pax.tar.gz").write_bytes(raw.getvalue())
    with pytest.raises(rp.models.PackError, match="tar header"):
        rp.archive.build_from_archive(tmp_path / "pax.tar.gz", tmp_path / "pax.zip")
    # a member whose skipping would unpack past the cap is not inflated at
    # all (a 2 gb member of zeros took 20 s to skip)
    monkeypatch.setattr(rp.archive, "MAX_UNPACKED_BYTES", 1_000_000)
    (tmp_path / "big.tar.gz").write_bytes(_tar([("top/a.txt", "file", b"first\n"), ("top/big.bin", "file", b"\0" * 2_000_000),
                                                ("top/z.txt", "file", b"last\n")]))
    fields, notes = rp.archive.build_from_archive(tmp_path / "big.tar.gz", tmp_path / "big.zip")
    assert [e[0] for e in fields["files"]] == ["a.txt"]
    assert any("members from top/big.bin on were not read" in n for n in notes)
    stop = threading.Event()
    stop.set()
    with pytest.raises(rp.models.PackError, match="stopped"):
        rp.archive.build_from_archive(tmp_path / "big.tar.gz", tmp_path / "big2.zip", stop)
    # a plain .tar that holds a zip near its end is the tar, not that zip
    zipped = io.BytesIO()
    with zipfile.ZipFile(zipped, "w") as z:
        z.writestr("inner.txt", b"x")
    plain = io.BytesIO()
    with tarfile.open(fileobj=plain, mode="w") as tar:
        for name, payload in (("top/README", b"hello\n"), ("top/tests/fixture.zip", zipped.getvalue())):
            info = tarfile.TarInfo(name)
            info.size = len(payload)
            tar.addfile(info, io.BytesIO(payload))
    (tmp_path / "fixture.tar").write_bytes(plain.getvalue())
    fields, _ = rp.archive.build_from_archive(tmp_path / "fixture.tar", tmp_path / "fixture.zip")
    assert sorted(e[0] for e in fields["files"]) == ["README", "tests/fixture.zip"]
    # a zip whose directory is past the cap is refused before zipfile reads it
    monkeypatch.setattr(rp.archive, "MAX_ZIP_DIRECTORY_BYTES", 100)
    with zipfile.ZipFile(tmp_path / "many.zip", "w") as z:
        for i in range(20):
            z.writestr(f"f{i}.txt", b"x")
    with pytest.raises(rp.models.PackError, match="directory"):
        rp.archive.build_from_archive(tmp_path / "many.zip", tmp_path / "many.out.zip")


def test_what_a_server_sends_besides_a_pack_is_bounded():
    sink = rp.gitproto._PackSink(_Out(), True)
    _feed(sink, rp.gitproto.pkt("x\n") * 50_000, 4096)  # every line was kept
    assert len(sink.lines) <= 16
    body = asyncio.run(rp.transport._body(_FakeResp(500, {}, [b"e" * 1_000_000] * 30), rp.limits.MAX_DOWNLOAD_BYTES, _Out(), 30))
    assert len(body) == rp.limits.ERROR_BODY_BYTES  # a 30 mb error page was held whole

    class Slow(_FakeResp):
        async def aiter_content(self):
            while True:
                await asyncio.sleep(0.05)
                yield b"x"

    with pytest.raises(rp.models._Slow, match="did not finish within 1 s"):
        asyncio.run(rp.transport._body(Slow(200), 10_000_000, None, 0.6))


def test_answers_of_another_shape_cost_only_their_part(tmp_path, monkeypatch):
    server = FakeServer(FakeRepo(FILES))
    api = {"body": b"[1, 2]"}

    async def send(rt_, method, url, **kw):
        if "api.github.com" in url:
            return rp.transport._Resp(200, {"content-type": "application/json"}, api["body"], url)
        if "grep.app" in url:
            return rp.transport._Resp(200, {"content-type": "application/json"}, b'{"hits": [1, 2]}', url)
        if "registry.npmjs.org" in url:
            return rp.transport._Resp(200, {"content-type": "application/json"}, b'{"dist": "not an object"}', url)
        return await server(rt_, method, url, **kw)

    monkeypatch.setattr(rp.transport, "_send", send)
    # each was an internal error, and the overview was lost with the facts
    for body in (b"[1, 2]", b'{"description": ["a", "list"], "pushed_at": 5}', b"<html>200</html>"):
        api["body"] = body
        r = asyncio.run(rp.repo(_rt(tmp_path / str(len(body))), "https://github.com/o/r"))
        assert not r.error and r.overview and any("facts" in n for n in r.notes), r.error
    r = asyncio.run(rp.repo(_rt(tmp_path / "npm"), "npm:left-pad"))
    assert "shape this reader does not know" in r.error and "internal" not in r.error
    monkeypatch.setattr(rp.download, "BIG_OBJECTS", 3)
    monkeypatch.setattr(rp.download, "ON_DEMAND_MAX_FILES", 1)
    r = asyncio.run(rp.repo(_rt(tmp_path / "big"), "https://github.com/o/r", "grep", pattern="anubis"))
    assert not r.error and any("grep.app page 1 answered in a shape" in n for n in r.notes)


def test_overview_parsers_stay_linear_on_hostile_files(tmp_path):
    # each of these froze the server: the regexes ran in a worker thread,
    # which holds the gil (pom.xml's was cubic: 4,000 spaces took 90 s)
    files = {"README.md": b"# x\n\n" + b"<!--" * 50_000,
             "go.mod": b"module example.org/x\n" + b"a." * 100_000 + b"\nrequire github.com/a/b v1.2.3\n",
             "pom.xml": b"<project><artifactId>" + b" " * 50_000 + b"x" + b"<parent>" * 20_000 + b"</project>",
             "LICENSE": b"SPDX-License-Identifier:" + b" " * 3000 + b"MIT\n",
             "package.json": b"[" * 100_000 + b"]" * 100_000,
             ".gitmodules": b"\n" * 300_000 + b'[submodule "lib"]\n\tpath = lib\n\turl = https://example.org/lib.git\n'}
    fake = FakeRepo(files, sub="f" * 40)
    (tmp_path / "p.pack").write_bytes(fake.pack())
    fields, notes = rp.pack.build_from_pack(tmp_path / "p.pack", fake.sha, tmp_path / "s.zip", False)
    (tmp_path / "store").mkdir()
    store = rp.store.publish(tmp_path / "store", fields, notes, tmp_path / "s.zip", {"label": "t", "kind": "git", "notes": []})
    t = time.perf_counter()
    with store.open() as reader:
        ov = rp.actions.build_overview(store, reader, {}, [])
    assert time.perf_counter() - t < 3
    assert ov.license == "MIT (LICENSE)" and ov.submodules == [f"lib -> https://example.org/lib.git @ {'f' * 12}"]
    assert any(a.startswith("package.json (unreadable: TooDeep: nested deeper") for a in ov.also)  # lost the overview
    go = next(m for m in ov.manifests if m.kind == "go")
    assert go.dependencies == ["github.com/a/b"]
    assert rp.actions.parse_manifest("pom.xml", b"<project><parent><artifactId>p</artifactId></parent><artifactId> me </artifactId>"
                             b"<dependencies><artifactId>dep</artifactId></dependencies></project>").name == "me"


def test_grep_counts_crlf_lines_and_names_cross_line_matches(tmp_path, monkeypatch):
    store = _store_of(tmp_path, {"crlf.txt": b"foo\r\nbar\r\n", "multi.txt": b"foo\nbar\n"})
    rx, _ = rp.grep.compile_pattern("foo$", False, False)
    with store.open() as reader:
        res = rp.grep.grep_store(store, reader, rx, rp.globs.matcher(None, None), 0, 50)
    assert sorted(m.path for m in res.matches) == ["crlf.txt", "multi.txt"]  # $ missed every crlf line
    rx, _ = rp.grep.compile_pattern("foo\\nbar", False, False)
    with store.open() as reader:
        res = rp.grep.grep_store(store, reader, rx, rp.globs.matcher(None, None), 0, 50)
    assert (res.total, res.matched_files, res.cross_line) == (0, 0, 2)  # matched_files said 2, with nothing shown
    monkeypatch.setattr(rp.transport, "_send", FakeServer(FakeRepo({"a.txt": b"foo\nbar\n"})))
    r = asyncio.run(rp.repo(_rt(tmp_path), "o/r", "grep", pattern="foo\\nbar"))
    assert r.matched_files == 0 and any("across a line break" in n for n in r.notes)


def test_a_regex_that_backtracks_is_stopped_and_the_server_goes_on(tmp_path, monkeypatch):
    # (a+)+$ over 26 characters stopped the event loop for 7 s; over 40 it
    # would never end. the grep runs in a child process now
    monkeypatch.setattr(rp.transport, "_send", FakeServer(FakeRepo({"a_first.txt": b"needle aaa\n", "b_evil.txt": b"a" * 40 + b"!\n"})))
    # the kill's clock runs from before the child's interpreter starts, which
    # took over a second on a loaded machine: with the 2 s grace the kill came
    # before the child reached b_evil.txt (review 2026-11-27)
    monkeypatch.setattr(rp.grep, "GREP_KILL_GRACE_S", 5)

    async def go():
        stamps = []

        async def tick():
            while True:
                stamps.append(time.monotonic())
                await asyncio.sleep(0.05)

        ticker = asyncio.create_task(tick())
        t = time.monotonic()
        r = await rp.repo(_rt(tmp_path, REPO_GREP_DEADLINE_S=1), "o/r", "grep", pattern="(a+)+$|needle")
        took = time.monotonic() - t
        ticker.cancel()
        return r, took, max(b - a for a, b in pairwise(stamps))

    r, took, gap = asyncio.run(go())
    assert gap < 1.0 and took < 30, (gap, took)
    assert any("ran past" in n and "b_evil.txt" in n for n in r.notes), r.notes
    assert [(m.path, m.line) for m in r.matches] == [("a_first.txt", 1)]  # what came before the stop is kept


def test_a_cancelled_grep_takes_its_child_along(tmp_path, monkeypatch):
    monkeypatch.setattr(rp.transport, "_send", FakeServer(FakeRepo({"evil.txt": b"a" * 40 + b"!\n"})))
    started, real = [], asyncio.create_subprocess_exec

    async def spy(*a, **kw):
        proc = await real(*a, **kw)
        started.append(proc)
        return proc

    monkeypatch.setattr(rp.grep.asyncio, "create_subprocess_exec", spy)

    async def go():
        task = asyncio.create_task(rp.repo(_rt(tmp_path), "o/r", "grep", pattern="(a+)+$"))
        while not started:
            await asyncio.sleep(0.05)
        await asyncio.sleep(0.5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        return started[0].returncode

    assert asyncio.run(go()) is not None  # killed and reaped, not left running


def test_the_call_ends_at_its_deadline(tmp_path, monkeypatch):
    async def stuck(rt_, method, url, **kw):
        await asyncio.sleep(3600)

    monkeypatch.setattr(rp.transport, "_send", stuck)
    t = time.monotonic()
    r = asyncio.run(rp.repo(_rt(tmp_path, REPO_DEADLINE_S=1.5), "o/r"))
    assert time.monotonic() - t < 4 and "not finished within 1.5 s (REPO_DEADLINE_S)" in r.error


def test_deadlines_fit_two_minutes():
    cfg = config()
    assert (cfg.REPO_DEADLINE_S, cfg.REPO_DOWNLOAD_DEADLINE_S, cfg.REPO_GREP_DEADLINE_S, cfg.REPO_PDF_DEADLINE_S) ==         (110, 75, 60, 40)
    assert cfg.REPO_DEADLINE_S <= 115 and cfg.REPO_DOWNLOAD_DEADLINE_S + rp.limits.LISTING_RESERVE_S <= cfg.REPO_DEADLINE_S
    assert cfg.REPO_GREP_DEADLINE_S + rp.limits.GREP_KILL_GRACE_S < cfg.REPO_DEADLINE_S
    assert cfg.REPO_PDF_DEADLINE_S < cfg.REPO_DEADLINE_S


def test_a_part_reads_the_deadline_of_its_call():
    token = rp.limits.CONFIG.set(config(REPO_GREP_DEADLINE_S=7, REPO_PDF_DEADLINE_S=500))
    try:
        assert rp.limits.setting("REPO_GREP_DEADLINE_S") == 7.0
        # outside a call the whole REPO_DEADLINE_S is left
        assert rp.limits.deadline("REPO_PDF_DEADLINE_S") == 110.0
    finally:
        rp.limits.CONFIG.reset(token)


def test_a_full_fetch_that_is_too_slow_becomes_a_listing(tmp_path, monkeypatch):
    server = FakeServer(FakeRepo(FILES))

    async def send(rt_, method, url, *, data=None, **kw):
        if data and b"command=fetch" in data and b"blob:limit" in data:
            raise rp.models._Slow(42, 5_000_000)
        return await server(rt_, method, url, data=data, **kw)

    monkeypatch.setattr(rp.transport, "_send", send)
    r = asyncio.run(rp.repo(_rt(tmp_path), "https://codeberg.org/o/r", "read", path="src/main.py"))
    assert not r.error, r.error
    assert "tree-only fetch" in r.via and "anubis_toll" in r.file.text
    assert any("too slow" in n and "42 s" in n for n in r.notes)


def test_a_stored_copy_is_reused_without_parsing_its_index_again(tmp_path, monkeypatch):
    monkeypatch.setattr(rp.transport, "_send", FakeServer(FakeRepo(FILES)))
    rt = _rt(tmp_path)
    asyncio.run(rp.repo(rt, "o/r", "tree"))
    calls, real = [], rp.store.state.read_json
    monkeypatch.setattr(rp.store.state, "read_json", lambda p, v: calls.append(str(p)) or real(p, v))
    for _ in range(3):
        assert asyncio.run(rp.repo(rt, "o/r", "tree")).cached
    assert not [c for c in calls if c.endswith("index.json")]  # every reuse touched it, and it was parsed again
    r = asyncio.run(rp.repo(rt, "o/r", "tree", path="src/main.py"))
    assert "is a file, not a folder" in r.error


@pytest.mark.parametrize("url, domain, path", [
    ("https://git.example.org:3000/team/tool", "git.example.org:3000", "team/tool"),
    ("ssh://git@git.example.org:2222/team/tool.git", "git.example.org", "team/tool"),
    ("git://git.example.org:9418/team/tool.git", "git.example.org", "team/tool"),
    ("https://gitlab.example.org:8443/a/b/-/tree/main/src", "gitlab.example.org:8443", "a/b"),
    ("https://www.example.org/team/tool.git", "www.example.org", "team/tool"),
    ("https://www.github.com/o/r", "github.com", "o/r"),
    ("https://codeberg.org:443/o/r", "codeberg.org", "o/r"),
])
def test_urls_keep_where_the_repository_is(url, domain, path):
    # the port was dropped (the requests went to 443), ssh's port read as the
    # owner, www. dropped from hosts that are no known forge
    s = rp.source.parse_source(url)
    assert (s.domain, s.path) == (domain, path)
    assert all(b.startswith(f"https://{domain}/{path}") for b in s.git_bases())


def test_the_overview_names_what_it_leaves_out(tmp_path):
    files = {f"f{i:03}.txt": b"x\n" for i in range(150)}
    files.update({f"pkg{i:02}/package.json": b'{"name": "p%d"}' % i for i in range(14)})
    files.update({f"code.{ext}": b"x" * 10 for ext in ("py", "go", "rs", "c", "java", "rb", "php", "lua", "zig", "nim",
                                                         "dart", "kt")})
    store = _store_of(tmp_path, files)
    notes = []
    with store.open() as reader:
        ov = rp.actions.build_overview(store, reader, {}, notes)
    assert any("entries at the top level, the first 120" in n for n in notes)  # cut without a word
    assert any("14 manifests" in n for n in notes) and len(ov.manifests) == 12
    assert "other" in ov.languages and abs(sum(ov.languages.values()) - 100) < 1


def test_reading_a_file_of_millions_of_lines_stays_small():
    text = "x\n" * 2_000_000
    tracemalloc.start()
    try:
        body, total, first, last, nxt, nxt_off, _ = rp.actions.slice_text(text, 1_500_000, 0, 100)
        _, top = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert top < 5e6 and total == 2_000_000 and first == 1_500_000 and body.startswith("1500000\tx")
    assert text[nxt_off:].startswith("x\n") and nxt == last + 1
    body, total, first, *_ = rp.actions.slice_text("a\r\nbb\r\nccc\r\n", None, 5, 100)
    assert (first, total, body) == (2, 3, "2\tbb\n3\tccc")


def test_a_utf8_file_reads_as_utf8_whatever_it_mentions(tmp_path):
    store = _store_of(tmp_path, {"doc.md": '<meta charset="utf-16">\n# Überschrift\n'.encode()})
    with store.open() as reader:
        out, _, err = rp.actions.read_file(store, reader, rp.source.parse_source("https://example.org/x.tar.gz"), "", "doc.md", None, 0, 1000)
    assert not err and out.lines_total == 2 and "Überschrift" in out.text  # it was one line of utf-16 nonsense


def test_a_busy_file_is_waited_for_and_named_if_it_stays_busy(tmp_path, monkeypatch):
    monkeypatch.setattr(rp.transport, "_send", FakeServer(FakeRepo(FILES)))
    real, hits = os.replace, []

    def flaky(a, b):
        if len(hits) < 2:
            hits.append(1)
            raise PermissionError(32, "The process cannot access the file because it is being used by another process")
        return real(a, b)

    monkeypatch.setattr(rp.store.os, "replace", flaky)
    assert not asyncio.run(rp.repo(_rt(tmp_path / "a"), "o/r", "tree")).error  # an internal error before
    monkeypatch.setattr(rp.store, "REPLACE_RETRY_S", 0.1)

    def busy(a, b):
        raise PermissionError(32, "busy")

    monkeypatch.setattr(rp.store.os, "replace", busy)
    r = asyncio.run(rp.repo(_rt(tmp_path / "b"), "o/r", "tree"))
    assert "could not be written" in r.error and "internal" not in r.error


def test_rate_limit_rests_at_most_an_hour(tmp_path, monkeypatch):
    async def limited(rt_, method, url, **kw):
        return rp.transport._Resp(403, {"x-ratelimit-remaining": "0", "x-ratelimit-reset": str(int(time.time()) + 10 ** 9)}, b"{}", url)

    monkeypatch.setattr(rp.transport, "_send", limited)
    rt = _rt(tmp_path)
    assert "spent" in asyncio.run(rp.facts.host_facts(rt, rp.source.parse_source("o/r")))["error"]
    assert rt.breakers.opened[0][1] <= 3600  # 32 years before


def test_github_facts_are_cached_per_login(tmp_path, monkeypatch):
    login, sent = ["token-of-alice"], []

    async def token(config):
        return login[0]

    async def answer(rt_, method, url, headers=None, **kw):
        sent.append(headers["Authorization"])
        body = json.dumps({"description": "seen by " + headers["Authorization"][7:]}).encode()
        return rp.transport._Resp(200, {}, body, url)

    monkeypatch.setattr(rp.facts.github_engine, "token", token)
    monkeypatch.setattr(rp.transport, "_send", answer)
    rt, src = _rt(tmp_path), rp.source.parse_source("o/r")
    assert asyncio.run(rp.facts.host_facts(rt, src))["description"] == "seen by token-of-alice"
    login[0] = "token-of-carol"
    assert asyncio.run(rp.facts.host_facts(rt, src))["description"] == "seen by token-of-carol"
    login[0] = "token-of-alice"
    assert asyncio.run(rp.facts.host_facts(rt, src))["description"] == "seen by token-of-alice"
    assert sent == ["Bearer token-of-alice", "Bearer token-of-carol"]


def test_github_facts_stay_anonymous_when_a_login_appears_during_lookup(tmp_path, monkeypatch):
    rt, src = _rt(tmp_path, GITHUB_AUTH="gh"), rp.source.parse_source("o/r")
    login = {"value": "", "at": time.monotonic()}
    monkeypatch.setattr(rp.facts.github_engine, "_token", login)

    async def lookup(key, ttl):
        login["value"] = "placeholder"
        return rt.cache.data.get(key)

    async def answer(rt_, method, url, headers=None, **kw):
        desc = "private" if "Authorization" in headers else "public"
        return rp.transport._Resp(200, {}, json.dumps({"description": desc}).encode(), url)

    monkeypatch.setattr(rt.cache, "get", lookup)
    monkeypatch.setattr(rp.transport, "_send", answer)
    assert asyncio.run(rp.facts.host_facts(rt, src))["description"] == "public"
    assert asyncio.run(rp.facts.host_facts(rt, src))["description"] == "private"


def test_a_login_never_follows_to_http_or_another_port(monkeypatch):
    async def vet(url):
        p = urlsplit(url)
        return p.hostname, p.port or (443 if p.scheme == "https" else 80), ["93.184.216.34"]

    monkeypatch.setattr(net, "vet_url", vet)
    for target in ("http://api.github.com/y", "https://api.github.com:8443/y"):
        s = _FakeSession([_FakeResp(302, {"location": target}), _FakeResp(200, {}, [b"ok"])])
        rt = SimpleNamespace(config=config(), http=_http(s), breakers=QuietBreakers())
        asyncio.run(rp.transport._send(rt, "GET", "https://api.github.com/x", headers={"Authorization": "Bearer t"}))
        assert "Authorization" in s.calls[0][2] and "Authorization" not in s.calls[1][2], target


def test_refs_with_ids_that_are_no_ids_are_left_out():
    body = (rp.gitproto.pkt("a" * 40 + " refs/heads/main\n") + rp.gitproto.pkt("x\nfilter blob:none refs/heads/evil\n")
            + rp.gitproto.pkt("zz refs/tags/v1 peeled:yy\n") + rp.gitproto.FLUSH)
    refs = rp.gitproto.parse_ls_refs(rp.gitproto.Refs(base="b", v2=True), rp.gitproto.pkt_lines(body))
    assert refs.branches == {"main": "a" * 40} and not refs.tags and refs.skipped == 2


def test_a_host_that_does_not_answer_is_asked_once(tmp_path, monkeypatch):
    calls = []

    async def down(rt_, method, url, **kw):
        calls.append(url)
        raise rp.transport.RequestException("Failed to connect to git.example.org port 443 after 25000 ms: Timeout was reached")

    monkeypatch.setattr(rp.transport, "_send", down)
    r = asyncio.run(rp.repo(_rt(tmp_path), "https://git.example.org/team/tool"))
    assert len(calls) == 1 and "network error" in r.error  # the .git spelling and the plain one each waited


def test_pdf_pages_stop_at_their_deadline(monkeypatch):
    from pypdf import PdfWriter
    w = PdfWriter()
    for _ in range(3):
        w.add_blank_page(100, 100)
    buf = io.BytesIO()
    w.write(buf)
    text, note, whole = rp.actions._pdf_text(buf.getvalue(), deadline_s=-1)
    assert not whole and "the first 0 of 3 pages" in note
    # read through pdftext: the clock checked before each page, the second past the deadline
    clock = iter([0.0, 0.0, *[100.0] * 10])
    monkeypatch.setattr(pdftext, "time", SimpleNamespace(monotonic=lambda: next(clock)))
    text, note, whole = rp.actions._pdf_text(buf.getvalue())
    assert not whole and note == "read the first 1 of 3 pages within 40 s; the rest took too long"
    rp.actions._pdf_text_cached("p" * 40, buf.getvalue(), -1)
    assert "p" * 40 not in rp.actions._PDF_TEXTS  # a text cut short by the clock is not kept


def test_a_pdf_that_gives_no_text_says_so_in_fetchs_words_and_why_in_its_notes(tmp_path, monkeypatch):
    # repo answered "the pdf has no text layer (a scan?)" while pdftext reads a scan by ocr (2026-11-28)
    pytest.importorskip("pypdfium2")  # pdftext's second pass over a page without text
    monkeypatch.setattr(ocr, "unavailable", lambda: "ocr is not available: onnxruntime not installed")
    stream = "BT /F1 12 Tf 72 720 Td (scan) Tj ET"
    # the page draws a box and holds no text, as a scan does: the same length keeps the offsets of the xref
    scan = make_pdf(["scan"]).replace(stream.encode(), "0.5 g 72 600 300 100 re f".ljust(len(stream)).encode())
    store = _store_of(tmp_path, {"docs/scan.pdf": scan})
    with store.open() as reader:
        out, notes, err = rp.actions.read_file(store, reader, rp.source.parse_source("https://example.org/x.tar.gz"),
                                               "", "docs/scan.pdf", None, 0, 1000)
    assert out is None
    assert err == "docs/scan.pdf: the pdf gave no text: no text layer, and ocr read none (the notes say why)"
    assert notes == ["page 1 without a usable text layer (no text) not read: ocr is not available: onnxruntime not "
                     "installed"]


def test_locks_belong_to_their_event_loop(tmp_path):
    async def take():
        return rp.download._lock(tmp_path)

    assert asyncio.run(take()) is not asyncio.run(take())


@pytest.mark.parametrize("url", [
    "https://github.com/facebook/zstd/releases/download/v1.5.6/zstd-1.5.6.tar.zst",
    "https://gitee.com/o/r/releases/download/v1/r-1.zip",
    "https://bitbucket.org/o/r/downloads/r-1.0.tar.gz",
    "https://gitlab.com/o/r/uploads/0123abcd/r-1.0.tar.gz",
    "https://gitlab.com/o/r/-/releases/v1/downloads/r.tar.gz",
])
def test_a_release_asset_is_that_file_not_the_repository(url):
    # github's was read as the default branch of facebook/zstd
    s = rp.source.parse_source(url)
    assert (s.kind, s.archive_url) == ("archive", url)


def test_forge_source_archives_still_name_a_ref():
    assert rp.source.parse_source("https://github.com/o/r/archive/refs/tags/v2.0.tar.gz").ref == "v2.0"
    assert rp.source.parse_source("https://bitbucket.org/o/r/get/main.tar.gz").ref == "main"
    assert rp.source.parse_source("https://github.com/o/r/blob/main/dist/x.tar.gz").points_at == "file"


def test_a_grep_stopped_in_its_first_file_does_not_claim_there_was_nothing_to_search():
    # live on purr/weltsuche, (\w+\s?)+$ was stopped in the first file and the
    # reply also said "no text file in scope"
    stopped = rp.grep.GrepResult(matches=[], stopped="the pattern ran past 10 s in or after a.json and was stopped")
    notes = rp.grep_notes(stopped, "", None, r"(\w+\s?)+$", False)
    assert notes == [stopped.stopped]
    assert rp.grep_notes(rp.grep.GrepResult(matches=[]), "src", "*.c", "x", False) == ["no text file in scope (path 'src', glob '*.c')"]


def test_a_tarball_with_latin1_names_is_read(tmp_path, monkeypatch):
    # tarfile turns bytes that are not utf-8 into lone surrogates; the index
    # write failed with an internal UnicodeEncodeError
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz", format=tarfile.GNU_FORMAT, encoding="latin-1") as tar:
        for name in ("top/caf\u00e9.txt", "top/ok.txt"):
            info = tarfile.TarInfo(name)
            info.size = 3
            tar.addfile(info, io.BytesIO(b"hi\n"))
        link = tarfile.TarInfo("top/link")
        link.type, link.linkname = tarfile.SYMTYPE, "caf\u00e9.txt"
        tar.addfile(link)

    async def send(rt_, method, url, *, sink=None, **kw):
        await sink.write(buf.getvalue())
        return rp.transport._Resp(200, {"content-type": "application/gzip"}, b"", url)

    monkeypatch.setattr(rp.transport, "_send", send)
    r = asyncio.run(rp.repo(_rt(tmp_path), "https://example.org/old-1.0.tar.gz", "tree"))
    assert not r.error, r.error
    assert [(e.path, e.target) for e in r.tree] == [("café.txt", ""), ("link", "café.txt"), ("ok.txt", "")]
    assert any("not utf-8" in n for n in r.notes) and r.model_dump_json()


def test_huge_arguments_are_refused_by_size(tmp_path):
    rt = _rt(tmp_path)
    for kw in ({"url": "a" * 5_000_000}, {"url": "o/r", "ref": "x" * 5_000_000}, {"url": "o/r", "path": "y" * 5_000_000}):
        r = asyncio.run(rp.repo(rt, **kw))
        assert "characters long" in r.error and len(r.error) < 200, r.error[:200]  # it echoed 5 mb


def test_a_redirect_loop_is_a_named_failure(tmp_path, monkeypatch):
    # as a GitError only the git route caught it: an archive that redirected
    # forever was reported as a weltsuche bug
    async def vet(url):
        return urlsplit(url).hostname, 443, ["93.184.216.34"]

    class Loop(_FakeSession):
        async def request(self, method, url, **kw):
            self.calls.append(url)
            return _FakeResp(302, {"location": url})

    monkeypatch.setattr(net, "vet_url", vet)
    s = Loop([])
    rt = SimpleNamespace(config=config(), http=_http(s), breakers=QuietBreakers(), data_dir=tmp_path, cache=MemCache())
    r = asyncio.run(rp.repo(rt, "https://example.org/x-1.0.tar.gz"))
    assert "more than 8 redirects" in r.error and "internal" not in r.error and len(s.calls) == 9


def test_a_pack_of_too_many_objects_is_refused_at_its_header(tmp_path, monkeypatch):
    # about 520 bytes each in the reader: 23 million tiny objects in 300 mb
    # would have taken 12 gb, and only filter-capable hosts had an object cap
    monkeypatch.setattr(rp.pack, "MAX_PACK_OBJECTS", 3)
    monkeypatch.setattr(rp.gitproto, "MAX_PACK_OBJECTS", 3)
    pack = FakeRepo({"a.txt": b"a\n", "b.txt": b"b\n"}).pack()  # a commit, two trees, two blobs
    with pytest.raises(rp.models.PackError, match="more than the 3 read here"):
        rp.pack.PackReader(pack)
    answer = rp.gitproto.pkt("packfile\n") + _sideband(pack) + rp.gitproto.FLUSH

    async def send(rt_, method, url, *, sink=None, **kw):
        await sink.write(answer)
        return rp.transport._Resp(200, {}, b"", url)

    monkeypatch.setattr(rp.transport, "_send", send)
    with pytest.raises(rp.models._TooBig, match="5 objects in the pack, more than 3"):
        asyncio.run(rp.gitproto.fetch_pack(SimpleNamespace(), rp.gitproto.Refs(base="https://h/r.git", v2=True), ["a" * 40],
                                  tmp_path / "p.pack", deepen=True))


def test_prune_deletes_only_what_this_module_made(tmp_path):
    # a junction (or link) planted in repos/ made prune empty the folder it
    # pointed to, outside the store
    victim = tmp_path / "victim"
    victim.mkdir()
    (victim / "precious.txt").write_text("keep me")
    root = tmp_path / "repos"
    root.mkdir()
    planted = root / rp.store._slug("git|h/o/r|HEAD")
    if os.name == "nt":
        import _winapi
        _winapi.CreateJunction(str(victim), str(planted))
    else:
        os.symlink(victim, planted)
    old = time.time() - 30 * 86400
    os.utime(victim / "precious.txt", (old, old))
    # and a real stored copy that holds a file this module never writes
    mine = root / rp.store._slug("git|h/o/s|HEAD")
    mine.mkdir()
    for name in ("index.json", "notes-of-the-user.txt"):
        (mine / name).write_text("x")
        os.utime(mine / name, (old, old))
    (root / "not-a-store").mkdir()
    rp.store.prune(root)
    assert (victim / "precious.txt").read_text() == "keep me"
    assert [p.name for p in mine.iterdir()] == ["notes-of-the-user.txt"] and (root / "not-a-store").exists()


def test_a_host_without_an_address_is_not_asked_unpinned(monkeypatch):
    # when dns fails here, curl once resolved on its own, and the address
    # was checked only after the request went out; vet_url raises instead
    async def no_dns(url):
        raise net.DNSError(f"could not resolve host {urlsplit(url).hostname}")

    monkeypatch.setattr(net, "vet_url", no_dns)
    s = _FakeSession([])
    rt = SimpleNamespace(config=config(), http=_http(s), breakers=QuietBreakers())
    with pytest.raises(net.DNSError, match="could not resolve host rebind.example"):
        asyncio.run(rp.transport._send(rt, "GET", "https://rebind.example/x"))
    assert not s.calls


def test_patterns_re_cannot_compile_are_searched_as_text():
    # re raises RecursionError and OverflowError for these, not re.error
    for pattern in ("(" * 3000 + ")" * 3000, "a{4294967296}"):
        rx, note = rp.grep.compile_pattern(pattern, False, False)
        assert "searched as plain text" in note and rx.search("x" + pattern)


# -- review fixes, 2026-11-25 ------------------------------------------------------

def test_grep_reads_a_latin1_file_as_read_does(tmp_path):
    store = _store_of(tmp_path, {"de.txt": "Straße\nGrüße aus Köln\n".encode("cp1252")})
    rx, _ = rp.grep.compile_pattern("Grüße", False, False)
    with store.open() as reader:
        res = rp.grep.grep_store(store, reader, rx, rp.globs.matcher(None, None), 0, 10)
    # decoded as utf-8 with replacement, the umlaut never matched
    assert [(m.path, m.line, m.text) for m in res.matches] == [("de.txt", 2, "Grüße aus Köln")]


def test_members_of_one_path_are_listed_once(tmp_path):
    path = tmp_path / "a.zip"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("pkg/a.txt", b"first\n")
        z.writestr("pkg/./a.txt", b"second\n")
        z.writestr("pkg/b.txt", b"b\n")
    fields, notes = rp.archive.build_from_archive(path, tmp_path / "s.zip")
    assert [e[0] for e in fields["files"]] == ["a.txt", "b.txt"]
    with zipfile.ZipFile(tmp_path / "s.zip") as z:
        assert z.read(fields["files"][0][2]) == b"second\n"
    assert "1 earlier members whose path a later member repeats skipped" in notes


class _BranchServer(FakeServer):
    """FakeServer with a second branch, dev, and a grep.app answer of two
    matching lines in a result of five files."""

    async def __call__(self, rt, method, url, *, data=None, sink=None, **kw):
        if url.endswith("/git-upload-pack") and b"command=ls-refs" in (data or b""):
            self.calls.append((method, url, data))
            body = (rp.gitproto.pkt(f"{self.fake.sha} HEAD symref-target:refs/heads/main\n")
                    + rp.gitproto.pkt(f"{self.fake.sha} refs/heads/main\n") + rp.gitproto.pkt(f"{self.fake.sha} refs/heads/dev\n") + rp.gitproto.FLUSH)
            return rp.transport._Resp(200, {"content-type": "application/x-git-upload-pack-result"}, body, url)
        if "grep.app" in url:
            self.calls.append((method, url, data))
            snippet = ('<table><tr data-line="3"><td><pre><mark>anubis</mark> a</pre></td></tr>'
                       '<tr data-line="4"><td><pre><mark>anubis</mark> b</pre></td></tr></table>')
            body = json.dumps({"hits": {"total": 5, "hits": [{"path": "src/far.c", "content": {"snippet": snippet}}]}})
            return rp.transport._Resp(200, {"content-type": "application/json"}, body.encode(), url)
        return await super().__call__(rt, method, url, data=data, sink=sink, **kw)


def test_a_ref_spelled_refs_heads_reuses_the_stored_copy(tmp_path, monkeypatch):
    server = _BranchServer(FakeRepo(FILES))
    monkeypatch.setattr(rp.transport, "_send", server)
    rt = _rt(tmp_path)
    first = asyncio.run(rp.repo(rt, "o/r", "tree", ref="dev"))
    assert not first.error and first.ref == "dev" and not first.cached
    before = len(server.calls)
    again = asyncio.run(rp.repo(rt, "o/r", "tree", ref="refs/heads/dev"))
    # the stored copy answers before the refs are asked for (cached or not)
    assert again.cached and again.ref == "dev" and len(server.calls) == before
    assert "fresh=true downloads it again" in again.via and "has not moved" not in again.via


def test_a_file_link_to_a_missing_path_names_the_file(tmp_path, monkeypatch):
    monkeypatch.setattr(rp.transport, "_send", FakeServer(FakeRepo(FILES)))
    r = asyncio.run(rp.repo(_rt(tmp_path), "https://github.com/o/r/blob/main/src/mian.py"))
    assert r.action == "read" and r.error == "no file 'src/mian.py' at this ref; did you mean: src/main.py"


def test_grepapp_total_counts_lines_not_files(tmp_path, monkeypatch):
    server = _BranchServer(FakeRepo(FILES))
    monkeypatch.setattr(rp.transport, "_send", server)
    monkeypatch.setattr(rp.download, "BIG_OBJECTS", 3)
    monkeypatch.setattr(rp.download, "ON_DEMAND_MAX_FILES", 1)
    g = asyncio.run(rp.repo(_rt(tmp_path), "https://github.com/o/r", "grep", pattern="anubis"))
    assert not g.error, g.error
    assert (g.total, g.matched_files, len(g.matches)) == (2, 5, 2)
    assert "grep.app: 5 files match, 1 of them read (ten per page), with 2 matching lines" in g.notes


def test_the_transport_is_patched_where_it_is_called():
    # the package re-exported _send: a test that patched rp._send replaced a
    # name no module calls, and the real transport went on to run
    assert not hasattr(rp, "_send") and callable(rp.transport._send)


def test_a_patch_of_a_name_the_package_does_not_read_fails_at_once(monkeypatch):
    # re-exported, the patch went to a copy grep never read, and the test waited its grep deadline
    with pytest.raises(AttributeError):
        monkeypatch.setattr(rp, "LISTING_RESERVE_S", 1)
    with pytest.raises(AttributeError):
        monkeypatch.setattr(rp, "MAX_DOWNLOAD_BYTES", 1)


def test_a_long_line_is_cut_around_its_match_by_both_greps():
    text = "a" * 30 + "needle" + "b" * 30
    assert rp.grepworker.cut(text, 12, re.search("needle", text)) == "… aaaaneedlebb …"
    assert (rp.grepworker.cut("x" * 20, 5), rp.grepworker.cut("short", 12)) == ("xxxxx …", "short")
    # grep.app's lines go through the same cut, their line end dropped first:
    # selectolax reads a raw \r as \n, an encoded &#13; stays \r
    rows = "".join(f'<tr data-line="{n}"><td><pre>{t}</pre></td></tr>' for n, t in (
        (1, "x" * 300), (2, "head&#13;"), (3, "<mark>needle</mark> " + "y" * 300), (4, "tail\r")))
    page = {"hits": {"total": 1, "hits": [{"path": "a.txt", "content": {"snippet": f"<table>{rows}</table>"}}]}}
    matches = []
    rp.grep._grepapp_page(page, lambda path: True, matches, 5, 2)
    assert (matches[0].text, matches[0].before, matches[0].after) == (
        "needle " + "y" * 293 + " …", ["x" * 200 + " …", "head"], ["tail"])


# -- plain http forges, the reader thread, the grep child --------------------------------

def test_a_plain_http_forge_keeps_its_scheme():
    src = rp.source.parse_source("http://git.example.org:3000/alice/proj")
    assert (src.kind, src.domain, src.path, src.scheme) == ("git", "git.example.org:3000", "alice/proj", "http")
    assert src.git_bases() == ["http://git.example.org:3000/alice/proj.git", "http://git.example.org:3000/alice/proj"]
    assert src.web == "http://git.example.org:3000/alice/proj"
    assert src.label == "http://git.example.org:3000/alice/proj"
    gitea = rp.source.parse_source("http://git.example.org/alice/proj/src/branch/main/a.go")
    assert rp.source.archive_urls(gitea, "main", "") == ["http://git.example.org/alice/proj/archive/main.tar.gz"]
    assert rp.source.raw_file(gitea, "abc", "a.go") == "http://git.example.org/alice/proj/raw/commit/abc/a.go"
    lab = rp.source.parse_source("http://gitlab.example.org/g/p")
    assert lab.git_bases()[0] == "http://gitlab.example.org/g/p.git"
    # known forges stay on https
    hub = rp.source.parse_source("http://github.com/o/r")
    assert (hub.web, hub.label, hub.git_bases()[0]) == ("https://github.com/o/r", "github.com/o/r",
                                                        "https://github.com/o/r.git")
    assert rp.source.parse_source("https://git.example.org/alice/proj").label == "git.example.org/alice/proj"


def test_a_cancel_waits_for_the_reader_thread():
    stop, let_go = threading.Event(), threading.Event()

    def reader():
        while not stop.wait(0.01):
            pass
        time.sleep(0.2)  # closing its files
        let_go.set()

    async def main():
        task = asyncio.ensure_future(rp.download._in_thread(stop, reader))
        await asyncio.sleep(0.1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        # the caller's finally deletes the temp files only now
        return let_go.is_set()

    assert asyncio.run(main()) is True


def test_grep_worker_is_tied_to_the_server(tmp_path, monkeypatch):
    seen = {}

    async def spawn(*args, **kw):
        seen.update(kw)
        raise OSError("no child here")
    monkeypatch.setattr(rp.grep.proc_mod, "child_options", lambda: {"start_new_session": "tie"})
    monkeypatch.setattr(rp.grep.asyncio, "create_subprocess_exec", spawn)
    path = tmp_path / "in.tar.gz"
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        info = tarfile.TarInfo("top/a.txt")
        info.size = 6
        tar.addfile(info, io.BytesIO(b"anubis"))
    path.write_bytes(buf.getvalue())
    fields, notes = rp.archive.build_from_archive(path, tmp_path / "f.zip.tmp")
    folder = tmp_path / "store"
    folder.mkdir()
    store = rp.store.publish(folder, fields, notes, tmp_path / "f.zip.tmp", {"label": "t", "kind": "archive", "notes": []})
    rx, _ = rp.grep.compile_pattern("anubis", False, False)
    res = asyncio.run(rp.grep.grep_isolated(store, rx, rp.globs.matcher(None, None), 0, 10, deadline_s=5))
    assert seen.get("start_new_session") == "tie" and res.total == 1


def test_a_zip_reads_a_links_target_bounded_and_unpacks_to_tars_cap(tmp_path, monkeypatch):
    # a symlink member was inflated whole before its target was cut to 4096 bytes, and a zip had no cap
    # on what it unpacks to in all (security review 2026-12-01)
    raw = io.BytesIO()
    with zipfile.ZipFile(raw, "w", zipfile.ZIP_DEFLATED) as z:
        link = zipfile.ZipInfo("top/link")
        link.external_attr = (0o120777 << 16)
        z.writestr(link, b"target/" + b"\0" * 30_000_000)
        z.writestr("top/a.txt", b"first\n")
        z.writestr("top/big.bin", b"\0" * 2_000_000)
        z.writestr("top/z.txt", b"last\n")
    (tmp_path / "bomb.zip").write_bytes(raw.getvalue())
    monkeypatch.setattr(rp.archive, "MAX_UNPACKED_BYTES", 1_000_000)
    tracemalloc.start()
    try:
        fields, notes = rp.archive.build_from_archive(tmp_path / "bomb.zip", tmp_path / "out.zip")
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert peak < 5_000_000
    assert [(e[0], e[3]) for e in fields["files"]] == [("a.txt", "f"), ("link", "l")]
    assert fields["files"][1][4].startswith("target/")
    assert "the archive unpacks to more than 1 mb; members from top/big.bin on were not read" in notes
