"""ocr.py's recognizer downloads on disk, offline.
run: uv run --frozen pytest -q tests/test_ocr.py"""

import hashlib
import os
import time

from weltsuche import ocr


def test_a_checked_model_clears_the_parts_of_killed_downloads_after_an_hour(tmp_path, monkeypatch):
    monkeypatch.setattr(ocr, "EXTRA", {"test": ("t.onnx", hashlib.sha256(b"model").hexdigest(), 5)})
    monkeypatch.setattr(ocr, "_FOLDER", tmp_path)
    monkeypatch.setattr(ocr, "_CHECKED", set())
    (tmp_path / "t.onnx").write_bytes(b"model")
    for name in (".t.onnx.123.part", ".t.onnx.456.part", ".notes.part", "other.onnx"):
        (tmp_path / name).write_bytes(b"x")
    hour_old = time.time() - 3700
    for name in (".t.onnx.123.part", ".notes.part", "other.onnx"):
        os.utime(tmp_path / name, (hour_old, hour_old))
    os.utime(tmp_path / ".t.onnx.456.part", (time.time() - 3500, time.time() - 3500))
    assert ocr._extra_model("test", time.monotonic() + 100) == (tmp_path / "t.onnx", "")
    assert sorted(p.name for p in tmp_path.iterdir()) == [".notes.part", ".t.onnx.456.part", "other.onnx", "t.onnx"]


def test_a_model_download_clears_the_parts_of_killed_downloads_first(tmp_path, monkeypatch):
    monkeypatch.setattr(ocr, "EXTRA", {"test": ("t.onnx", hashlib.sha256(b"model").hexdigest(), 5)})
    monkeypatch.setattr(ocr, "_FOLDER", tmp_path)
    monkeypatch.setattr(ocr, "_CHECKED", set())
    for name in (".t.onnx.123.part", ".t.onnx.456.part"):
        (tmp_path / name).write_bytes(b"x")
    hour_old = time.time() - 3700
    os.utime(tmp_path / ".t.onnx.123.part", (hour_old, hour_old))
    seen = []

    def cut_short(url, path, sha, size, timeout_s):
        seen.append(sorted(p.name for p in tmp_path.iterdir()))
        raise ocr.OcrError("the model could not be downloaded: cut short")

    monkeypatch.setattr(ocr, "_download", cut_short)
    assert ocr._extra_model("test", time.monotonic() + 100) == (None, "the model could not be downloaded: cut short")
    assert seen == [[".t.onnx.456.part"]]
