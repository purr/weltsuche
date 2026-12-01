"""offline tests of the drift watch (weltsuche/drift.py): what searxng and 4get
changed in the engines weltsuche shares with them, read from trimmed captures
of their apis (2026-11-28, tests/pages/drift/: the 4get commits without their
authors). run: uv run --frozen pytest -q tests/test_drift.py"""

import asyncio
import copy
import json
from types import SimpleNamespace

import pytest

from tests.helpers import PAGES, Http, PageResp, config
from weltsuche import app, drift, engines

LISTING = json.loads((PAGES / "drift" / "searxng-engines.json").read_text(encoding="utf-8"))
COMMITS = json.loads((PAGES / "drift" / "4get-commits.json").read_text(encoding="utf-8"))

# 2026-11-20 10:00 utc
LOOKED = 1795168800.0
SINCE = "the last look (2026-11-20 10:00 utc)"


@pytest.fixture
def ours(monkeypatch):
    """the engines weltsuche has, as far as these tests go: a fixed set, so a
    new engine elsewhere changes none of the counts below."""
    names = ("brave", "duckduckgo", "google", "naver", "so360", "semanticscholar", "youtube", "startpage", "wikipedia")
    monkeypatch.setattr(engines, "MODULES", {n: None for n in names})


def _rt(listing=LISTING, commits=COMMITS, github=None):
    def answer(url):
        if url.startswith("https://api.github.com/"):
            return github or PageResp(200, json.dumps(listing), url, {"content-type": "application/json"}, listing)
        return PageResp(200, json.dumps(commits), url, {"content-type": "application/json"}, commits)

    return SimpleNamespace(config=config(), http=Http(answer))


def _look(rt, tmp_path):
    return asyncio.run(drift.watch(rt, tmp_path))


def _last(tmp_path, files=None, newest=None):
    """drift.json as a look on LOOKED left it."""
    record = {"version": 1, "searxng": {"looked": LOOKED, "files": files if files is not None else drift.searxng_files(LISTING)},
              "4get": {"looked": LOOKED, "newest": newest or COMMITS[0]["sha"]}}
    (tmp_path / "drift.json").write_text(json.dumps(record), encoding="utf-8")


def test_the_first_look_records_searxng_and_lists_4gets_commits_for_shared_engines(tmp_path, ours):
    rt = _rt()
    report = _look(rt, tmp_path)
    assert not report.failed
    assert report.lines[:2] == [
        ("info", "searxng", "first look: 255 engine files in searx/engines, 10 of them for engines weltsuche has too; "
                            "the next look names those that changed"),
        ("info", "4get", "first look: the 30 newest commits, 11 of them for engines weltsuche has too")]
    assert report.lines[2] == ("info", "4get naver", "2026-11-27 naver fix kyaaa saranghae (scraper/naver.php) "
                               "https://git.lolcat.ca/lolcat/4get/commit/e03c582f74f440b4b381284588b077afda4dfe9a")
    assert report.lines[3][:2] == ("info", "4get duckduckgo") and "(scraper/ddg.php)" in report.lines[3][2]
    # one commit for three engines; baidu's (not one of ours here) is left out
    assert ("info", "4get brave, google, youtube") in [line[:2] for line in report.lines]
    assert len(report.lines) == 13 and not any("baidu" in line[1] for line in report.lines)
    kept = json.loads((tmp_path / "drift.json").read_text(encoding="utf-8"))
    assert kept["4get"]["newest"] == "e03c582f74f440b4b381284588b077afda4dfe9a"
    assert len(kept["searxng"]["files"]) == 255
    assert kept["searxng"]["files"]["brave.py"] == next(e["sha"] for e in LISTING if e["name"] == "brave.py")
    # keyless, one request each, through the sessions' own buckets
    assert [(url, kw.get("params"), kw.get("bucket")) for url, kw in rt.http.sent] == [
        ("https://api.github.com/repos/searxng/searxng/contents/searx/engines", None, "drift:api.github.com"),
        ("https://git.lolcat.ca/api/v1/repos/lolcat/4get/commits", {"limit": 30}, "drift:git.lolcat.ca")]
    assert "Authorization" not in rt.http.sent[0][1]["extra_headers"]


def test_a_later_look_names_what_changed_since_the_last_one(tmp_path, ours):
    files = drift.searxng_files(LISTING)
    files["brave.py"] = "0" * 40  # brave.py changed upstream since then
    files["1337x.py"] = "1" * 40
    files["mojeek_old.py"] = "2" * 40  # a file upstream removed since
    del files["360search.py"]  # a file upstream added since
    # the last look saw 4get up to "duckduckgo fix": two commits came after it
    _last(tmp_path, files=files, newest=COMMITS[2]["sha"])
    report = _look(_rt(), tmp_path)
    assert report.lines == [
        ("info", "searxng", f"4 engine files changed in searx/engines since {SINCE}, 2 of them for engines weltsuche "
                            "has too; the others: 1337x.py, mojeek_old.py"),
        ("warn", "searxng brave", "brave.py changed: https://github.com/searxng/searxng/commits/master/searx/engines/"
                                  "brave.py"),
        ("warn", "searxng so360", "360search.py is new: https://github.com/searxng/searxng/commits/master/searx/engines/"
                                  "360search.py"),
        ("info", "4get", f"2 commits since {SINCE}, 1 of them for engines weltsuche has too"),
        ("warn", "4get naver", "2026-11-27 naver fix kyaaa saranghae (scraper/naver.php) "
                               "https://git.lolcat.ca/lolcat/4get/commit/e03c582f74f440b4b381284588b077afda4dfe9a")]
    kept = json.loads((tmp_path / "drift.json").read_text(encoding="utf-8"))
    assert kept["searxng"]["files"] == drift.searxng_files(LISTING) and kept["4get"]["newest"] == COMMITS[0]["sha"]


def test_a_look_with_nothing_new_says_so(tmp_path, ours):
    _last(tmp_path)
    report = _look(_rt(), tmp_path)
    assert report.lines == [("ok", "searxng", f"no engine file in searx/engines changed since {SINCE}"),
                            ("ok", "4get", f"no commit since {SINCE}")]


def test_more_commits_than_one_look_reads_are_said(tmp_path, ours):
    _last(tmp_path, newest="f" * 40)
    report = _look(_rt(), tmp_path)
    assert report.lines[1] == ("info", "4get", f"more than 30 commits since {SINCE}, the newest 30 read; 11 of them for "
                                               "engines weltsuche has too")


def test_a_source_that_fails_keeps_its_last_look(tmp_path, ours):
    _last(tmp_path, newest=COMMITS[2]["sha"])
    spent = PageResp(403, '{"message": "API rate limit exceeded"}', "https://api.github.com/x", {
        "content-type": "application/json", "x-ratelimit-remaining": "0", "x-ratelimit-reset": str(int(LOOKED) + 600),
        "date": "Fri, 20 Nov 2026 10:00:00 GMT"})
    report = _look(_rt(github=spent), tmp_path)
    assert report.failed
    assert report.lines[0] == ("fail", "searxng", "api.github.com answered http 403 (x-ratelimit-remaining 0, reset "
                                                  "in 600s); its last look is kept")
    assert report.lines[1][1] == "4get"
    kept = json.loads((tmp_path / "drift.json").read_text(encoding="utf-8"))
    assert kept["searxng"]["looked"] == LOOKED and kept["4get"]["newest"] == COMMITS[0]["sha"]


def test_answers_of_another_shape_are_drift_of_the_api_itself(tmp_path, ours):
    report = _look(_rt(listing={"message": "Not Found"}, commits=[{"sha": "x"}]), tmp_path)
    assert report.failed and report.lines == [
        ("fail", "searxng", "api.github.com answered http 200 with a json dict, not the list its api gives; its last "
                            "look is kept"),
        ("fail", "4get", "git.lolcat.ca: the answer has another shape than its api documents (KeyError: 'commit'); "
                         "its last look is kept")]
    assert json.loads((tmp_path / "drift.json").read_text(encoding="utf-8")) == {"version": 1}


def test_the_drift_command_prints_the_look_and_fails_when_a_source_failed(tmp_path, monkeypatch, capsys):
    async def watch(rt, data_dir):
        report = drift.Report()
        report.add("warn", "4get naver", "2026-11-27 naver fix")
        report.add("fail", "searxng", "api.github.com answered http 403")
        report.failed = True
        return report

    monkeypatch.setattr(drift, "watch", watch)
    monkeypatch.setattr(app.proc, "contain", lambda mb: None)
    assert app.run(["--data", str(tmp_path), "drift"]) == app.FAILED
    out = [line.split() for line in capsys.readouterr().out.splitlines()]
    assert out == [["!", "4get", "naver", "2026-11-27", "naver", "fix"],
                   ["✗", "searxng", "api.github.com", "answered", "http", "403"]]


def test_two_looks_in_a_row_on_one_answer_change_nothing(tmp_path, ours):
    _look(_rt(), tmp_path)
    first = json.loads((tmp_path / "drift.json").read_text(encoding="utf-8"))
    again = _look(_rt(copy.deepcopy(LISTING), copy.deepcopy(COMMITS)), tmp_path)
    assert [line[0] for line in again.lines] == ["ok", "ok"]
    assert json.loads((tmp_path / "drift.json").read_text(encoding="utf-8"))["searxng"]["files"] == first["searxng"]["files"]


def test_a_hand_edited_last_look_of_another_shape_is_no_look(tmp_path, ours):
    (tmp_path / "drift.json").write_text(json.dumps({"version": 1, "searxng": "x", "4get": {"looked": LOOKED, "newest": 5}}),
                                         encoding="utf-8")
    report = _look(_rt(), tmp_path)
    assert not report.failed and report.lines[0][2].startswith("first look: 255 engine files")
    assert report.lines[1][2].startswith(f"more than 30 commits since {SINCE}")
