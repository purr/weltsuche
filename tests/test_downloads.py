"""downloads offline: what a download takes, how its torrent's file list,
limits and completion are followed, and how records of other processes
read. aria2c is a stand-in that answers its json-rpc calls from a script."""

import hashlib
import io
import json
import os
import time
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.helpers import config, run
from weltsuche import downloads, pinned, settings
from weltsuche.pinned import Refusal

HASH = "7ACF8FB590B2060DD9C3146EF770169D593433B0"
MAGNET = f"magnet:?xt=urn:btih:{HASH}&dn=debian.iso"
# the id every download gets here, so a scripted answer can name its folder
JOB = "0000abcd"


@pytest.fixture(autouse=True)
def _fixed_id(monkeypatch):
    monkeypatch.setattr(downloads.secrets, "token_hex", lambda n: JOB)


class FakeAria2:
    """aria2c's json-rpc: tellStatus answers from `statuses` by gid, every
    call is kept in `calls`."""

    def __init__(self, statuses):
        self.statuses = statuses
        self.calls = []

    async def __call__(self, method, *params):
        self.calls.append((method, *params))
        if method == "addUri":
            return "g1"
        if method == "tellStatus":
            return self.statuses[params[0]]
        return "OK"


def _downloads(tmp_path, statuses, **over):
    d = downloads.Downloads(config(**{"DOWNLOAD_DIR": str(tmp_path / "dl"), "TORRENTS_AND_ONION": True, **over}),
                            tmp_path, http=None)
    aria2 = FakeAria2(statuses)
    d._call = aria2
    d._child = SimpleNamespace(returncode=None)

    async def up():
        return []

    d._up = up
    d._ensure_watcher = lambda: None
    return d, aria2


def _file(index, path, length, done=0, selected=True):
    return {"index": str(index), "path": path, "length": str(length), "completedLength": str(done),
            "selected": "true" if selected else "false"}


def _torrent(folder, status="paused", done=0):
    return {"status": status, "totalLength": "0", "completedLength": str(done), "downloadSpeed": "0",
            "numSeeders": "4", "connections": "9", "bittorrent": {"info": {"name": "pack"}},
            "files": [_file(1, f"{folder}/pack/film.mkv", 300 << 20, done), _file(2, f"{folder}/pack/film.mkv.exe", 1 << 20),
                      _file(3, f"{folder}/pack/extras.mkv", 900 << 20)]}


def _metadata_then(tmp_path, torrent_status):
    folder = (tmp_path / "dl" / JOB).as_posix()
    return {"g1": {"status": "complete", "followedBy": ["g2"], "files": [_file(1, f"[METADATA]{HASH}", 0)]},
            "g2": torrent_status(folder)}


# -- what a download takes --------------------------------------------------------------

def test_sources_a_download_takes_and_refuses():
    assert downloads.parse_source(f"  {MAGNET} ", True) == (MAGNET, True)
    # the torrent engines' hit: itorrents answers clients with a challenge page
    assert downloads.parse_source(f"https://itorrents.net/torrent/{HASH.lower()}.torrent", True) == (
        f"magnet:?xt=urn:btih:{HASH}", True)
    assert downloads.parse_source("https://example.com/a/b.TORRENT?x=1", True) == (
        "https://example.com/a/b.TORRENT?x=1", True)
    assert downloads.parse_source("https://example.com/f.iso", True) == ("https://example.com/f.iso", False)
    for url, why in (("file:///etc/passwd", "takes an http.s. address"),
                     ("ftp://example.com/f", "takes an http.s. address"),
                     ("https://alice:pw@example.com/f", "user name or password"),
                     ("magnet:?xt=urn:btih:12345", "40-character hex"),
                     ("https://example.com/a\r\nX-Y: z", "control characters")):
        with pytest.raises(Refusal, match=why):
            downloads.parse_source(url, True)


def test_switched_off_no_torrent_is_taken_but_an_http_file_is(tmp_path):
    assert downloads.parse_source("https://example.com/f.iso", False) == ("https://example.com/f.iso", False)
    for url in (MAGNET, f"https://itorrents.net/torrent/{HASH.lower()}.torrent", "https://example.com/a/b.torrent"):
        with pytest.raises(Refusal, match="torrents are switched off"):
            downloads.parse_source(url, False)
    d, aria2 = _downloads(tmp_path, {}, TORRENTS_AND_ONION=False)
    with pytest.raises(Refusal, match="torrents are switched off"):
        run(d.add(MAGNET))
    assert aria2.calls == []


def test_a_program_is_flagged_also_behind_a_second_extension():
    assert downloads.program_flag("pack/film.mkv") == ""
    assert downloads.program_flag("setup.EXE").startswith("a program (.exe): weltsuche never opens or runs it")
    assert downloads.program_flag("film.mkv.exe").startswith("a program (.exe), named to pass for a .mkv file")
    # a version number before the extension is no disguise
    assert "named to pass" not in downloads.program_flag("tool-1.2.3.exe")


def test_download_refuses_files_for_an_http_address(tmp_path):
    d, aria2 = _downloads(tmp_path, {})
    with pytest.raises(Refusal, match="files picks the files of a torrent"):
        run(d.add("https://example.com/f.iso", files=[1]))
    assert aria2.calls == []


# -- following a torrent ------------------------------------------------------------------

def test_a_torrent_gets_its_picked_files_and_starts_once_its_list_is_in(tmp_path):
    d, aria2 = _downloads(tmp_path, _metadata_then(tmp_path, _torrent))
    view = run(d.add(MAGNET, files=[3, 1, 3], wait_s=0))
    assert ("changeOption", "g2", {"select-file": "1,3"}) in aria2.calls
    assert aria2.calls[-1] == ("unpause", "g2")
    assert view.status == "active" and view.name == "pack"
    assert [(f.index, f.path) for f in view.files] == [(1, "pack/film.mkv"), (2, "pack/film.mkv.exe"),
                                                         (3, "pack/extras.mkv")]
    # the record every process reads
    record = json.loads((tmp_path / "downloads" / f"{view.id}.json").read_text(encoding="utf-8"))
    assert record["gid"] == "g2" and record["pid"] == os.getpid() and record["view"]["status"] == "active"


def test_a_torrent_past_the_limit_is_held_before_any_byte_until_fewer_files_fit(tmp_path):
    # the fake ignores select-file, so the three files' 1201 mb stand against a limit of 1000
    d, aria2 = _downloads(tmp_path, _metadata_then(tmp_path, _torrent), DOWNLOAD_MAX_MB=1000)
    view = run(d.add(MAGNET, wait_s=0))
    assert view.status == "held"
    assert view.error.startswith("held before any byte of content: its 1.17 GB are past DOWNLOAD_MAX_MB (1000.0 MB)")
    assert "unpause" not in [c[0] for c in aria2.calls]
    with pytest.raises(Refusal, match="held before any byte"):
        run(d.act("resume", view.id))
    # picking fewer files checks the room again: now the selection fits
    aria2.statuses["g2"]["files"][2]["selected"] = "false"
    view = run(d.act("select", view.id, files=[1, 2]))
    assert ("changeOption", "g2", {"select-file": "1,2"}) in aria2.calls
    assert view.status == "active" and view.size == 301 << 20 and view.error == ""


def test_an_http_file_past_the_limit_is_stopped_once_its_length_is_known(tmp_path, monkeypatch):
    async def vetted(url):
        return "example.com", 443, ["192.0.2.1"]

    monkeypatch.setattr(downloads.net, "vet_url", vetted)
    folder = (tmp_path / "dl" / JOB).as_posix()
    d, aria2 = _downloads(tmp_path, {"g1": {"status": "active", "totalLength": str(2 << 20), "completedLength": "0",
                                            "files": [_file(1, f"{folder}/big.iso", 2 << 20)]}}, DOWNLOAD_MAX_MB=1)
    view = run(d.add("https://example.com/big.iso", wait_s=0))
    assert ("forceRemove", "g1") in aria2.calls
    assert view.status == "error" and view.error.startswith("stopped: its 2.0 MB are past DOWNLOAD_MAX_MB (1.0 MB)")


def test_an_http_file_without_a_length_is_stopped_once_it_passes_the_limit(tmp_path, monkeypatch):
    async def vetted(url):
        return "example.com", 443, ["192.0.2.1"]

    monkeypatch.setattr(downloads.net, "vet_url", vetted)
    folder = (tmp_path / "dl" / JOB).as_posix()
    # no content-length: its size stays 0 while the bytes come
    d, aria2 = _downloads(tmp_path, {"g1": {"status": "active", "totalLength": "0", "completedLength": str(2 << 20),
                                            "files": [_file(1, f"{folder}/stream.bin", 0, done=2 << 20)]}},
                          DOWNLOAD_MAX_MB=1)
    view = run(d.add("https://example.com/stream.bin", wait_s=0))
    assert ("forceRemove", "g1") in aria2.calls
    assert view.status == "error" and view.error.startswith("stopped: its 2.0 MB are past DOWNLOAD_MAX_MB (1.0 MB)")


def test_the_room_counts_what_the_other_downloads_on_the_drive_still_await(tmp_path, monkeypatch):
    d, _ = _downloads(tmp_path, {}, DOWNLOAD_KEEP_FREE_MB=0)
    monkeypatch.setattr(downloads.shutil, "disk_usage", lambda p: SimpleNamespace(free=500 << 20))
    tmp_path.joinpath("a").mkdir()
    job = {"id": "aaaaaaaa", "started": False, "view": {"status": "waiting", "folder": str(tmp_path / "a")}}
    assert d._past_room(job, 300 << 20, 0) == ""
    d._jobs["bbbbbbbb"] = {"id": "bbbbbbbb", "started": True, "view": {
        "status": "active", "folder": str(tmp_path), "size": 400 << 20, "done": 100 << 20}}
    assert d._past_room(job, 300 << 20, 0) == (
        "the 300.0 MB still to come need more than the 200.0 MB free on the drive less DOWNLOAD_KEEP_FREE_MB, "
        "less the 300.0 MB the other downloads there still await")


def test_magnet_trackers_on_this_machine_or_the_local_network_are_left_out(tmp_path, monkeypatch):
    async def vetted(url):
        if "192.168." in url or "127.0.0.1" in url:
            raise downloads.net.UnsafeUrl(f"{url}: a local address")
        return "tracker.example", 80, ["192.0.2.7"]

    monkeypatch.setattr(downloads.net, "vet_url", vetted)
    magnet = (f"{MAGNET}&tr=udp%3A%2F%2Ftracker.example%3A1337%2Fannounce&tr=http%3A%2F%2F192.168.1.1%3A80%2Fannounce"
              "&tr=http://127.0.0.1:6969/announce&tr=file:///etc/passwd")
    d, aria2 = _downloads(tmp_path, {"g1": {"status": "active", "files": [_file(1, f"[METADATA]{HASH}", 0)]}})
    view = run(d.add(magnet, wait_s=0))
    sent = next(c[1][0] for c in aria2.calls if c[0] == "addUri")
    assert sent == f"{MAGNET}&tr=udp%3A%2F%2Ftracker.example%3A1337%2Fannounce"
    assert [n.split(":")[0] for n in view.notes[:3]] == ["tracker http"] * 2 + ["tracker file"]


def test_an_unpacked_program_already_in_place_is_kept(tmp_path):
    class Program(pinned.Pinned):
        def build(self):
            return pinned.Build(what="x", long_name="x 1", file="x.zip", sha256="0", sources=(), program="x",
                                folder="1", max_bytes=1)

    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("x", b"new")
    path = tmp_path / "x.zip"
    path.write_bytes(archive.getvalue())
    # a parallel unpack's program, maybe running: deleting it failed half-way on windows
    (tmp_path / "1").mkdir()
    (tmp_path / "1" / "x").write_bytes(b"running")
    Program(config(), tmp_path, http=None)._unpack(path)
    assert (tmp_path / "1" / "x").read_bytes() == b"running"
    assert [p.name for p in tmp_path.iterdir() if p.name.startswith(".unpack")] == []
    # one without its program is no whole unpack, and is replaced
    (tmp_path / "1" / "x").unlink()
    Program(config(), tmp_path, http=None)._unpack(path)
    assert (tmp_path / "1" / "x").read_bytes() == b"new"


def test_a_complete_download_reports_each_files_sha256_and_flags_a_program(tmp_path):
    d, aria2 = _downloads(tmp_path, _metadata_then(tmp_path, _torrent))
    view = run(d.add(MAGNET, wait_s=0))
    folder = Path(view.folder) / "pack"
    folder.mkdir(parents=True)
    (folder / "film.mkv").write_bytes(b"film")
    (folder / "film.mkv.exe").write_bytes(b"MZ")
    aria2.statuses["g2"] = {**_torrent(Path(view.folder).as_posix(), status="complete")}
    aria2.statuses["g2"]["files"][2]["selected"] = "false"
    view = run(d.list(view.id))[0]
    assert view.status == "complete" and view.progress == "301.0 MB complete"
    assert [f.sha256 for f in view.files] == [hashlib.sha256(b"film").hexdigest(), hashlib.sha256(b"MZ").hexdigest(), ""]
    assert view.files[1].flag.startswith("a program (.exe), named to pass for a .mkv file")
    assert any(n.startswith("file 2 (pack/film.mkv.exe) is a program") for n in view.notes)
    assert ("removeDownloadResult", "g2") in aria2.calls
    if os.name == "nt":
        # windows' mark of the web, as a browser writes it
        mark = (folder / "film.mkv.exe:Zone.Identifier").read_text(encoding="utf-8")
        assert mark.splitlines() == ["[ZoneTransfer]", "ZoneId=3"]


# -- records of other processes ---------------------------------------------------------

def _record(tmp_path, job_id, beat, status="active", folder=None):
    jobs = tmp_path / "downloads"
    jobs.mkdir(parents=True, exist_ok=True)
    (jobs / f"{job_id}.json").write_text(json.dumps({
        "version": 1, "id": job_id, "source": MAGNET, "torrent": True, "gid": "g9", "select": [], "started": True,
        "user_paused": False, "pid": 4242, "beat": beat,
        "view": {"id": job_id, "source": MAGNET, "status": status, "folder": str(folder or tmp_path / "dl" / job_id),
                 "files": [{"index": 1, "path": "pack/film.mkv", "size": 1, "done": 1}], "size": 100, "done": 40, "progress": "40 B of 100 B (40%), 9 KB/s"}}), encoding="utf-8")


def test_a_download_of_another_process_is_running_there_or_stopped_once_its_record_is_stale(tmp_path, monkeypatch):
    monkeypatch.setattr(downloads.proc, "alive", lambda pid: False)
    _record(tmp_path, "aaaaaaaa", time.time())
    _record(tmp_path, "bbbbbbbb", time.time() - downloads.STALE_S - 5)
    d, aria2 = _downloads(tmp_path, {})
    views = {v.id: v for v in run(d.list())}
    assert views["aaaaaaaa"].status == "active" and views["aaaaaaaa"].notes == [
        "runs in another weltsuche process (pid 4242)"]
    assert views["bbbbbbbb"].status == "stopped" and views["bbbbbbbb"].progress == "40 B of 100 B (40%)"
    for action in ("pause", "resume", "remove"):
        with pytest.raises(Refusal, match="runs in another weltsuche process"):
            run(d.act(action, "aaaaaaaa"))
    # the stopped one resumes here, into its own folder
    aria2.statuses["g1"] = {"status": "active", "files": [_file(1, f"[METADATA]{HASH}", 0)]}
    view = run(d.act("resume", "bbbbbbbb"))
    assert ("addUri", [MAGNET], {"dir": str(tmp_path / "dl" / "bbbbbbbb")}) in aria2.calls
    assert view.status == "metadata"


def test_a_stale_record_whose_process_still_runs_is_not_taken_over(tmp_path, monkeypatch):
    monkeypatch.setattr(downloads.proc, "alive", lambda pid: pid == 4242)
    _record(tmp_path, "bbbbbbbb", time.time() - downloads.STALE_S - 5)
    d, aria2 = _downloads(tmp_path, {})
    with pytest.raises(Refusal, match="still runs but has not refreshed it"):
        run(d.act("resume", "bbbbbbbb"))
    assert "addUri" not in [c[0] for c in aria2.calls]
    # past HUNG_S that process refreshed nothing for too long: its download is taken over
    _record(tmp_path, "bbbbbbbb", time.time() - downloads.HUNG_S - 5)
    aria2.statuses["g1"] = {"status": "active", "files": [_file(1, f"[METADATA]{HASH}", 0)]}
    assert run(d.act("resume", "bbbbbbbb")).status == "metadata"


@pytest.mark.parametrize("job_id", ["../x", "0000ABCD", "0000abc", "0000abcd.json", ""])
def test_an_id_not_shaped_as_download_gives_it_is_refused(tmp_path, job_id):
    d, _ = _downloads(tmp_path, {})
    with pytest.raises(Refusal, match="ids are 8 hex characters"):
        run(d.act("remove", job_id, delete_files=True))
    if job_id:
        with pytest.raises(Refusal, match="ids are 8 hex characters"):
            run(d.list(job_id))


def test_remove_keeps_the_files_unless_asked_and_deletes_only_the_downloads_own(tmp_path):
    picked = tmp_path / "picked"
    _record(tmp_path, "cccccccc", 0, status="complete", folder=picked)
    _record(tmp_path, "dddddddd", 0, status="complete", folder=picked)
    (picked / "pack").mkdir(parents=True)
    for name in ("pack/film.mkv", "pack/film.mkv.aria2", "notes.txt"):
        (picked / name).write_bytes(b"x")
    d, _ = _downloads(tmp_path, {})
    kept = run(d.act("remove", "cccccccc"))
    assert kept.notes == [f"its files stay in {picked}"]
    gone = run(d.act("remove", "dddddddd", delete_files=True))
    # the caller's own file in the folder it picked stays, and so does the folder
    assert gone.notes == ["1 of its files deleted"]
    assert sorted(p.relative_to(picked).as_posix() for p in picked.rglob("*")) == ["notes.txt"]
    assert sorted(p.name for p in (tmp_path / "downloads").iterdir()) == []


def test_download_goes_into_the_folder_the_caller_picks(tmp_path):
    d, aria2 = _downloads(tmp_path, {"g1": {"status": "active", "files": [_file(1, f"[METADATA]{HASH}", 0)]}})
    with pytest.raises(Refusal, match="folder must be an absolute path"):
        run(d.add(MAGNET, folder="films", wait_s=0))
    # a share or device path is refused by its text, before anything could reach out to the host
    def reached(path, *a, **k):
        raise AssertionError(f"{path} was looked up on the file system")

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(downloads.Path, "resolve", reached)
        patch.setattr(downloads.Path, "exists", reached)
        for share in (r"\\fileserver\films", "//fileserver/films", r"\\?\C:\films", r"\\.\pipe\x"):
            with pytest.raises(Refusal, match="network or device path"):
                run(d.add(MAGNET, folder=share, wait_s=0))
    view = run(d.add(MAGNET, folder=str(tmp_path / "films" / "new"), wait_s=0))
    assert ("addUri", [MAGNET], {"dir": str(tmp_path / "films" / "new")}) in aria2.calls
    assert view.folder == str(tmp_path / "films" / "new") and (tmp_path / "films" / "new").is_dir()


# -- aria2c itself ----------------------------------------------------------------------

def test_every_aria2c_build_is_pinned_and_unzips_with_its_programs_mode(tmp_path, monkeypatch):
    assert set(downloads.BUILDS) == {("windows", "x86_64"), ("linux", "x86_64"), ("linux", "aarch64")}
    assert downloads.BUILDS[("windows", "x86_64")][2] == \
        "67d015301eef0b612191212d564c5bb0a14b5b9c4796b76454276a4d28d9b288"
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as z:
        info = zipfile.ZipInfo("aria2c")
        info.external_attr = 0o100755 << 16
        z.writestr(info, b"program")
    path = tmp_path / "a.zip"
    path.write_bytes(archive.getvalue())
    modes, chmod = {}, os.chmod

    def spy(p, mode, *a, **k):
        modes[Path(p).name] = mode
        return chmod(p, mode, *a, **k)

    monkeypatch.setattr(os, "chmod", spy)
    pinned._unzip(path, tmp_path / "out")
    assert (tmp_path / "out" / "aria2c").read_bytes() == b"program" and modes == {"aria2c": 0o755}


def test_download_settings_aria2c_would_refuse_stop_the_start():
    faults = settings.config_faults(config(DOWNLOAD_CONNECTIONS=17, DOWNLOAD_STALL_S=600.5, ARIA2_COMMAND=[""]))
    assert "DOWNLOAD_CONNECTIONS must be a whole number from 1 to 16" in faults
    assert "DOWNLOAD_STALL_S must be a whole number >= 0" in faults
    assert "ARIA2_COMMAND takes a list of strings, the program first" in faults
    assert settings.config_faults(config()) == []
