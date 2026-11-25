"""regressions of the review of repo, projects, sitesearch, files and crawl
(2026-11-25): regexes that must stay linear on hostile pages, the url
scheme of a self-hosted forge, a download's reader thread on a cancel, the
grep worker's process tie, and helpers merged into one home. no network."""

import asyncio
import io
import tarfile
import threading
import time
from types import SimpleNamespace

import pytest

from weltsuche import crawl, files, projects
from weltsuche import repo as rp
from weltsuche import sitesearch as ss


def _fast(fn, arg, limit=1.0):
    started = time.perf_counter()
    out = fn(arg)
    assert time.perf_counter() - started < limit, f"{fn.__name__} took {time.perf_counter() - started:.1f} s"
    return out


# -- regexes on hostile pages ---------------------------------------------------

def test_script_blocks_are_dropped_in_linear_time():
    page = 'a<script src="x">var s = "</p>";</script>b<STYLE>p{}</style >c<noscript>on</noscript>d'
    assert ss._drop_scripts(page) == "a b c d"
    # an unclosed block stays, and a later closed one of another kind goes
    assert ss._drop_scripts("x<script>y<style>z</style>w") == "x<script>y w"
    # 64 kb of "<script" took 6 s with the regex
    assert _fast(ss._drop_scripts, "<script" * 150_000) == "<script" * 150_000
    assert _fast(ss._shown, "<html>" + "<script" * 50_000) == "<script" * 50_000
    assert _fast(ss.challenge, "<html><body>" + "<script" * 60_000) == ""
    assert _fast(ss.looks_scripted, "<p>" + "<style" * 50_000) is True
    # a homepage of 600 kb of "<a " was quadratic in its link count
    assert _fast(ss.thin_home, "<html>" + "<a " * 200_000) == ""


def test_highlight_spans_stay_linear():
    assert ss.unhighlight('At<span class="search-term">tach</span>ment <strong class="highlight">s</strong>') == "Attachment s"
    for unit in ('<span class="x', "<span ", '<span class="highlight', "<em"):
        # 32 kb took 37 s with [^>]* and [^"']*
        assert _fast(ss.unhighlight, unit * (256_000 // len(unit))).startswith(unit[:3])


def test_tags_and_searchmatch_stay_linear():
    assert ss._strip_tags("<b>a</b> &amp; <i>b</i>") == "a & b"
    assert _fast(ss._strip_tags, "<" * 400_000) == "<" * 400_000
    assert _fast(ss._shown, "<" * 400_000) == "<" * 400_000
    assert ss._SEARCHMATCH.sub(r"\1", 'a <span class="searchmatch">Wort</span> b') == "a Wort b"
    hostile = '<span class="searchmatch">' * 100_000
    assert _fast(lambda t: ss._SEARCHMATCH.sub(r"\1", t), hostile) == hostile


def test_s3_listing_stays_linear():
    base = "https://bucket.s3.amazonaws.com/"
    xml = ("<ListBucketResult><Contents><Key>a/b.pdf</Key><Size>2048</Size><LastModified>2024-01-02T03:04:05.000Z"
           "</LastModified></Contents><Contents><Key>broken</Key><Contents><Key>c.txt</Key><Size>5</Size></Contents>"
           "<CommonPrefixes><Prefix>docs/</Prefix></CommonPrefixes></ListBucketResult>")
    out = crawl._s3_entries(xml, base)
    assert [(e.name, e.is_dir, e.size) for e in out.values()] == [("b.pdf", False, "2 KB"), ("c.txt", False, "5 B"),
                                                                   ("docs/", True, "")]
    # 32 kb of unclosed <Contents> took 1.5 s; a listing is read up to 4 mb
    for hostile in ("<Contents>" * 400_000, "<Contents>" + "<Key>" * 800_000, "<Contents>" + "a" * 4_000_000,
                    "<CommonPrefixes><Prefix>" * 160_000):
        assert _fast(lambda t: crawl._s3_entries(t, base), hostile) == {}


# -- merged helpers --------------------------------------------------------------

def test_listing_view_queries_are_one_pattern():
    assert files._listing_url("https://h.example.org/pub/?C=M;O=A") == "https://h.example.org/pub/"
    assert files._listing_url("https://h.example.org/pub/?p=2") == "https://h.example.org/pub/?p=2"
    page = "https://h.example.org/pub/"
    assert crawl._listing_skip("https://h.example.org/pub/x/?C=S;O=D", "Size", page) == "sort"
    assert crawl._listing_skip("https://h.example.org/pub/x/?sort=name", "Name", page) == "sort"
    # apache writes its switches in capitals: a page's own ?p=2 is an entry
    assert crawl._listing_skip("https://h.example.org/pub/x/?p=2", "next", page) == ""


def test_cut_list_cuts_to_the_limit_and_keeps_ten():
    reply = crawl.CrawlReply(start="https://h.example.net/",
                             links=[{"url": f"https://h.example.net/{i:04}", "text": "x" * 50, "found_on": "https://h.example.net/"} for i in range(400)])
    size = len(crawl.reply_json(reply))
    kept, after = crawl.cut_list(reply, "links", size, size // 4)
    assert 10 <= len(kept) < 400 and after <= size // 4 and kept[0].url == "https://h.example.net/0000"
    kept, after = crawl.cut_list(reply, "links", size, 10)
    assert len(kept) == 10


def test_invisible_characters_have_one_set():
    assert ss.INVISIBLE_CHARS is projects.INVISIBLE_CHARS and ss.CONTROL_CHARS is projects.CONTROL_CHARS
    # the soft hyphen and direction marks are in the fuller set sitesearch had not
    assert projects.INVISIBLE_CHARS.sub("", "Ober­fläche‪​") == "Oberfläche"


def test_projects_api_json_has_no_lone_surrogates(monkeypatch):
    class Resp:
        status_code, url, headers = 200, "https://e.example.org/x", {}

        def __init__(self, content):
            self.content = content

    bodies = {"/s": b'{"name": "a\\ud800b"}', "/u16": '{"n": 1}'.encode("utf-16")}

    async def http(run, url, **kw):
        return Resp(bodies["/" + url.rsplit("/", 1)[1]])
    monkeypatch.setattr(projects, "_http", http)
    run = SimpleNamespace(rt=None, signed_in=False)
    assert asyncio.run(projects._api(run, "https://e.example.org/s")) == {"name": "a�b"}
    assert asyncio.run(projects._api(run, "https://e.example.org/u16")) == {"n": 1}


def test_sitesearch_json_too_deep_is_a_value_error():
    with pytest.raises(ValueError):
        ss.jsonshape.loads("[" * 100_000 + "]" * 100_000)


# -- repo -------------------------------------------------------------------------

def test_a_plain_http_forge_keeps_its_scheme():
    src = rp.parse_source("http://git.example.org:3000/alice/proj")
    assert (src.kind, src.domain, src.path, src.scheme) == ("git", "git.example.org:3000", "alice/proj", "http")
    assert src.git_bases() == ["http://git.example.org:3000/alice/proj.git", "http://git.example.org:3000/alice/proj"]
    assert src.web == "http://git.example.org:3000/alice/proj"
    assert src.label == "http://git.example.org:3000/alice/proj"
    gitea = rp.parse_source("http://git.example.org/alice/proj/src/branch/main/a.go")
    assert rp.archive_urls(gitea, "main", "") == ["http://git.example.org/alice/proj/archive/main.tar.gz"]
    assert rp.raw_file(gitea, "abc", "a.go") == "http://git.example.org/alice/proj/raw/commit/abc/a.go"
    lab = rp.parse_source("http://gitlab.example.org/g/p")
    assert lab.git_bases()[0] == "http://gitlab.example.org/g/p.git"
    # known forges stay on https
    hub = rp.parse_source("http://github.com/o/r")
    assert (hub.web, hub.label, hub.git_bases()[0]) == ("https://github.com/o/r", "github.com/o/r",
                                                        "https://github.com/o/r.git")
    assert rp.parse_source("https://git.example.org/alice/proj").label == "git.example.org/alice/proj"


def test_a_cancel_waits_for_the_reader_thread():
    stop, let_go = threading.Event(), threading.Event()

    def reader():
        while not stop.wait(0.01):
            pass
        time.sleep(0.2)  # closing its files
        let_go.set()

    async def main():
        task = asyncio.ensure_future(rp._in_thread(stop, reader))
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
    monkeypatch.setattr(rp.proc_mod, "child_options", lambda: {"start_new_session": "tie"})
    monkeypatch.setattr(rp.asyncio, "create_subprocess_exec", spawn)
    path = tmp_path / "in.tar.gz"
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        info = tarfile.TarInfo("top/a.txt")
        info.size = 6
        tar.addfile(info, io.BytesIO(b"anubis"))
    path.write_bytes(buf.getvalue())
    fields, notes = rp.build_from_archive(path, tmp_path / "f.zip.tmp")
    folder = tmp_path / "store"
    folder.mkdir()
    store = rp.publish(folder, fields, notes, tmp_path / "f.zip.tmp", {"label": "t", "kind": "archive", "notes": []})
    rx, _ = rp.compile_pattern("anubis", False, False)
    res = asyncio.run(rp.grep_isolated(store, rx, rp.matcher(None, None), 0, 10, deadline_s=5))
    assert seen.get("start_new_session") == "tie" and res.total == 1
