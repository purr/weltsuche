"""text in pictures, read on this machine without a key: the pages of a
scanned pdf (pdftext.py) and image files (image_text).

rapidocr runs paddleocr's models on onnxruntime. its wheel carries the
pp-ocrv6 small detector and recognizer, which read chinese, english,
japanese and 46 latin-script languages. a page they cannot read (russian
came back as blanks, korean as nothing, measured 2026-11-28) is read again
with pp-ocrv5's east slavic and korean recognizers, which download on first
use into ocr/ in the data directory (use_folder) and are checked against
their sha256.

the packages load with the first picture, not with weltsuche: they took 1.5
to 2 s and 45 mb (measured 2026-11-28), and most fetches read no picture.
everything is bounded: an image's pixels before it is decoded, its frames,
the size a picture is read at, and the caller's clock, checked between
steps; one step (a page's detection, a chunk of its lines) takes up to a few
seconds and cannot be stopped.
"""

import hashlib
import importlib.util
import io
import logging
import os
import platform
import re
import struct
import sys
import threading
import time
import unicodedata
from importlib.metadata import version
from pathlib import Path
from types import SimpleNamespace

from curl_cffi import requests as curl_requests
from curl_cffi.requests.exceptions import RequestException

from . import state

log = logging.getLogger("weltsuche.ocr")

# onnxruntime 1.29 and later report to microsoft from linux and macos unless
# this is set when the library loads, which reads it once (strata2signal's
# measurement of 2026-09-28 and onnxruntime's privacy file); windows' events
# are switched off with disable_telemetry_events in _load
os.environ["ORT_DISABLE_TELEMETRY"] = "1"

# the long side of a page drawn for ocr, about 145 dpi for a4 and letter. on
# a 1925 patent's scan, 2000 px took 600 mb of memory at its peak and read
# no better, 1600 px 330 mb, and 1280 px misread more (measured 2026-11-28):
# the recognizer scales every line to 48 px high anyway. a 1907 two-page
# spread of vertical meiji type (ndl) misread 33 of its 814 characters at
# 1600 px and 33 at 2400, which took 7.4 s against 4.6 and 350 mb more at
# its peak (measured 2026-11-29). rapidocr shrinks a picture past its
# Global.max_side_len, 2000, before it reads it
PAGE_SIDE = 1600
# a page smaller than a4 is drawn at most this sharp
PAGE_DPI = 300
# a picture more than this many times longer than wide, or wider than high,
# is padded with white to this shape before the recognizer gets it: its
# detector scales the short side to 736 px (and rapidocr a side under 30 px
# to 30 first), so a blank 5,000 x 10 strip, drawn 1600 x 3, took 3 gb of
# memory before numpy refused, and a 1 x 262,142 one had cv2 ask for 1.7 gb
# (review, 2026-11-29). rapidocr pads a wide picture past 8:1 to 4:1 itself,
# but not a tall one, and not one it scaled up
MAX_ASPECT = 4
# pixels an image file may declare before it is decoded (a 10,000 x 5,000
# photo); a larger one is refused unread, as pillow refuses decompression bombs
IMAGE_MAX_PIXELS = 50_000_000
# the pages of a multi-page tiff that are read; a gif's or webp's later frames
# repeat its first picture
IMAGE_MAX_FRAMES = 20
# lines recognized in one call; the clock is checked between calls
REC_CHUNK = 12
# a line recognized with less confidence is left out (rapidocr's own default)
MIN_SCORE = 0.5
# characters a recognizer reads per box height of a line's length: latin
# text gave 2.3 to 2.8, chinese and japanese 1.2 to 1.5, a script the
# recognizer lacks under 0.1 (measured 2026-11-28). below this the page is
# read again with the other recognizers
FIT_DENSITY = 0.5

# rapidocr 3.10's own models (rapidocr/models in its wheel)
BUNDLED_DET = "PP-OCRv6_det_small.onnx"
BUNDLED_REC = "PP-OCRv6_rec_small.onnx"
# the recognizers for scripts the bundled one lacks: file, sha256 and size,
# from rapidocr 3.10.0's default_models.yaml; size and hash checked against a
# download on 2026-11-28
EXTRA = {
    "east slavic": ("eslav_PP-OCRv5_rec_mobile.onnx",
                    "08705d6721849b1347d26187f15a5e362c431963a2a62bfff4feac578c489aab", 7_911_802),
    "korean": ("korean_PP-OCRv5_rec_mobile.onnx",
               "cd6e2ea50f6943ca7271eb8c56a877a5a90720b7047fe9c41a2e541a25773c9b", 13_488_748),
}
MODEL_URL = "https://www.modelscope.cn/models/RapidAI/RapidOCR/resolve/v3.10.0/onnx/PP-OCRv5/rec/{}"
# a model download gets at most this long, and starts only with this much
# of the caller's time left: both models came in 2 to 3 s (2026-11-28)
DOWNLOAD_MAX_S = 60
DOWNLOAD_MIN_LEFT_S = 10
# the file a model downloads into before it takes its name (_download)
_PART = re.compile(r"\..+\.onnx\.\d+\.part")

_PACKAGES = ("onnxruntime", "rapidocr", "numpy", "PIL", "cv2")
_IMAGE_FORMATS = {"PNG", "JPEG", "MPO", "WEBP", "TIFF", "GIF", "BMP"}
# the content types image_text reads, for fetch to download them
IMAGE_TYPES = frozenset({"image/png", "image/jpeg", "image/jpg", "image/pjpeg", "image/webp", "image/tiff",
                         "image/gif", "image/bmp", "image/x-ms-bmp"})
# an image file downloaded at most (a scanned a4 page at 600 dpi as png is
# about 10 mb; IMAGE_MAX_PIXELS bounds what is decoded)
IMAGE_MAX_BYTES = 32 << 20

# one picture at a time per process: rapidocr's objects keep per-call state,
# and onnxruntime spreads one inference over every core already
_LOCK = threading.Lock()
_DOWNLOAD = threading.Lock()
_LIB = None
_ENGINES = {}
_CHECKED = set()
_FOLDER = None


class OcrError(Exception):
    """a picture that cannot be read: not an image, too large, or ocr
    unavailable (the message says which)."""


def use_folder(path):
    """where the recognizers that download on first use are kept: ocr/ in
    the data directory, set once per process (app.run, and fetch's
    extraction worker from the folder its job names)."""
    global _FOLDER
    _FOLDER = Path(path)


def folder():
    """the folder use_folder set, or None: what a worker process is told."""
    return _FOLDER


def loaded():
    """whether this process loaded the ocr packages, which it keeps with
    their models and the pages it drew: fetch's extraction worker ends after
    a job that ran ocr (extractworker.serve)."""
    return _LIB is not None


def unavailable():
    """why ocr cannot run in this environment, or ""."""
    missing = [name for name in _PACKAGES if importlib.util.find_spec(name) is None]
    if not missing:
        return ""
    if "onnxruntime" in missing and sys.platform == "darwin" and platform.machine() == "x86_64":
        return "ocr is not available on macos on intel: onnxruntime builds no wheel for it"
    return f"ocr is not available: {', '.join(missing)} not installed"


def status():
    """one line for `weltsuche check`: the engine and where each recognizer
    stands; OcrError when ocr cannot run."""
    why = unavailable()
    if why:
        raise OcrError(why)
    lib = _load()
    for name in (BUNDLED_DET, BUNDLED_REC):
        if not (lib.models / name).is_file():
            raise OcrError(f"rapidocr {lib.rapidocr_version} lacks its model {name}")
    extra = []
    for label, (file, _, size) in EXTRA.items():
        there = _FOLDER is not None and (_FOLDER / file).is_file()
        extra.append(f"{label} {'downloaded' if there else f'downloads on first use ({size / 1e6:.0f} mb)'}")
    return (f"rapidocr {lib.rapidocr_version} on onnxruntime {lib.ort.__version__}, telemetry off; "
            f"pp-ocrv6 small (chinese, english, japanese, latin scripts); {', '.join(extra)}")


def _load():
    """the ocr packages, imported here on first use (see the module's note)."""
    global _LIB
    if _LIB is None:
        why = unavailable()
        if why:
            raise OcrError(why)
        import numpy
        import onnxruntime
        import rapidocr
        from PIL import Image, ImageOps
        from rapidocr import RapidOCR
        from cv2 import error as Cv2Error
        from rapidocr.ch_ppocr_det.utils import ResizeImgError as DetResizeError
        from rapidocr.inference_engine.onnxruntime.main import ONNXRuntimeError
        from rapidocr.main import RapidOCRError
        from rapidocr.utils.process_img import ResizeImgError

        # windows' official builds trace through etw; the environment
        # variable above does not reach them
        onnxruntime.disable_telemetry_events()
        # rapidocr writes its log lines to stderr through a handler of its
        # own, which a command's output would carry: they go to weltsuche's
        # log instead
        rapid_log = logging.getLogger("RapidOCR")
        rapid_log.handlers.clear()
        rapid_log.propagate = True
        _LIB = SimpleNamespace(np=numpy, ort=onnxruntime, Image=Image, ImageOps=ImageOps, RapidOCR=RapidOCR,
                               RapidOCRError=RapidOCRError, models=Path(rapidocr.__file__).parent / "models",
                               rapidocr_version=version("rapidocr"),
                               failures=(Cv2Error, DetResizeError, ONNXRuntimeError, RapidOCRError, ResizeImgError,
                                         MemoryError))
    return _LIB


def _engine(name, rec_path):
    """a rapidocr pipeline whose recognizer is `rec_path`; the detector of
    the bundled one is the only detector used."""
    lib = _load()
    if name not in _ENGINES:
        _ENGINES[name] = lib.RapidOCR(params={
            "Global.log_level": "critical",
            # its 0/180 line classifier turned korean lines upside down, which
            # then read as noise (measured 2026-11-28); pdfium draws a page
            # the right way up, /Rotate applied
            "Global.use_cls": False,
            "Det.model_path": str(lib.models / BUNDLED_DET),
            "Rec.model_path": str(rec_path),
        })
    return _ENGINES[name]


def _extra_model(label, ends):
    """(path of an extra recognizer, "") once it is on disk and checked,
    downloading it first when missing; (None, why) when it cannot be had."""
    file, sha, size = EXTRA[label]
    if _FOLDER is None:
        return None, f"the {label} recognizer downloads on first use, but no data folder was set"
    path = _FOLDER / file
    with _DOWNLOAD:
        if path in _CHECKED:
            return path, ""
        # before the download too: a kill mid-download left its .part until a later download got through (2026-12-11)
        _drop_stale_parts(_FOLDER)
        if path.is_file() and path.stat().st_size == size and _sha256(path) == sha:
            _CHECKED.add(path)
            return path, ""
        left = ends - time.monotonic()
        if left < DOWNLOAD_MIN_LEFT_S:
            return None, f"the {label} recognizer ({size / 1e6:.0f} mb) downloads on first use; too little time was left"
        url = MODEL_URL.format(file)
        try:
            _download(url, path, sha, size, min(DOWNLOAD_MAX_S, left - 3))
        except OcrError as e:
            return None, str(e)
        log.info("ocr: downloaded the %s recognizer (%.1f mb, sha256 checked) from %s", label, size / 1e6, url)
        _CHECKED.add(path)
        return path, ""


def _drop_stale_parts(folder):
    """remove the .part files of model downloads a kill cut short, older
    than state.STALE_TMP_S."""
    # a kill mid-download kept its .part beside the models for good (2026-12-10)
    for part in folder.glob(".*.part"):
        try:
            if _PART.fullmatch(part.name) and state.own_child(folder, part) and part.is_file() and state.stale(part):
                part.unlink()
        except FileNotFoundError:
            continue  # another process removed it first
        except OSError as e:
            log.info("ocr: could not remove the stale %s (%s); a later start tries again", part.name, e)


def _download(url, path, sha, size, timeout_s):
    """`url` into `path`, through a file of its own first: a second process
    or a kill mid-way never leaves a half model in place."""
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name(f".{path.name}.{os.getpid()}.part")
    digest, got = hashlib.sha256(), 0
    try:
        with curl_requests.Session(impersonate="chrome", timeout=timeout_s) as session:
            resp = session.get(url, stream=True)
            try:
                if resp.status_code != 200:
                    raise OcrError(f"the model at {url} answered http {resp.status_code}")
                with open(part, "wb") as fh:
                    for chunk in resp.iter_content():
                        got += len(chunk)
                        if got > size:
                            raise OcrError(f"the model at {url} runs past its {size:,} bytes")
                        digest.update(chunk)
                        fh.write(chunk)
            finally:
                resp.close()
        if got != size or digest.hexdigest() != sha:
            raise OcrError(f"the model from {url} does not match its pinned size and sha256 (got {got:,} bytes, "
                           f"{digest.hexdigest()})")
        os.replace(part, path)
    except RequestException as e:
        raise OcrError(f"the model at {url} could not be downloaded: {type(e).__name__}: {e}") from e
    finally:
        part.unlink(missing_ok=True)


def _sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


# -- reading -----------------------------------------------------------------

class Reader:
    """the pictures of one document, read in turn. the recognizer that fits
    the document's script is found on its first page that needs one and
    kept for the pages after it."""

    def __init__(self):
        self.model = "bundled"
        self.used = set()
        self.missing = {}

    def read(self, gray, ends):
        """(text, why it is incomplete or "") of a picture, a 2-d uint8 array
        of grey values; lines in reading order, columns one after another.
        OcrError, the picture's size named, for one the recognizer cannot
        take."""
        lib = _load()
        height, width = gray.shape
        try:
            return self._read(_within_aspect(gray, lib.np), ends)
        except lib.failures as e:
            last = str(e).strip().splitlines()[-1:] or [""]
            raise OcrError(f"ocr could not read a picture of {width:,} x {height:,} pixels "
                           f"({type(e).__name__}{': ' + last[0][:200] if last[0] else ''})") from e

    def _read(self, gray, ends):
        lib = _load()
        np = lib.np
        bgr = np.repeat(gray[:, :, None], 3, axis=2)
        with _LOCK:
            main = _engine("bundled", lib.models / BUNDLED_REC)
            img, op = main.preprocess_img(bgr)
            crops, det = _detect(main, img, op)
        if not crops:
            return "", ""
        boxes = det
        if not op.get("padding_1", {}).get("top"):
            split = _split_columns(img[:, :, 0], boxes, np)
            if split is not boxes:
                boxes = split
                with _LOCK:
                    crops = main.crop_text_regions(img, boxes)
        order = sorted(range(len(crops)), key=lambda i: -_room(boxes[i], np))
        sample = order[:REC_CHUNK]
        texts, scores = [""] * len(crops), [0.0] * len(crops)
        model, results = self._choose([crops[i] for i in sample], [boxes[i] for i in sample], ends, np)
        for i, (text, score) in zip(sample, results):
            texts[i], scores[i] = text, score
        rest = order[REC_CHUNK:]
        cut = ""
        for at in range(0, len(rest), REC_CHUNK):
            if time.monotonic() > ends:
                cut = f"cut short by the clock after {REC_CHUNK + at} of {len(crops)} lines"
                break
            chunk = rest[at:at + REC_CHUNK]
            with _LOCK:
                out = self._engine_of(model).recognize_txt([crops[i] for i in chunk])
            for i, text, score in zip(chunk, out.txts, out.scores):
                texts[i], scores[i] = text, float(score)
        self.used.add(model)
        items = [(_rect(boxes[i]), texts[i]) for i in range(len(crops))
                 if scores[i] >= MIN_SCORE and texts[i].strip()]
        return _layout(items), cut

    def _engine_of(self, model):
        lib = _load()
        if model == "bundled":
            return _engine("bundled", lib.models / BUNDLED_REC)
        return _engine(model, _FOLDER / EXTRA[model][0])

    def _choose(self, crops, boxes, ends, np):
        """(the recognizer for this page, its (text, score) for `crops`):
        the document's current one while its text fills the lines, else the
        best of every recognizer to be had."""
        tried = {}
        with _LOCK:
            out = self._engine_of(self.model).recognize_txt(crops)
        tried[self.model] = list(zip(out.txts, map(float, out.scores)))
        if _density(tried[self.model], boxes, np) >= FIT_DENSITY:
            return self.model, tried[self.model]
        for label in ("bundled", *EXTRA):
            if label in tried:
                continue
            if label != "bundled":
                path, why = _extra_model(label, ends)
                if path is None:
                    self.missing[label] = why
                    continue
            with _LOCK:
                out = self._engine_of(label).recognize_txt(crops)
            tried[label] = list(zip(out.txts, map(float, out.scores)))
        best = max(tried, key=lambda label: _density(tried[label], boxes, np, weighted=True))
        self.model = best
        return best, tried[best]


def _within_aspect(gray, np):
    """`gray` padded with white at its right or bottom to MAX_ASPECT; the
    same array when it is within it."""
    height, width = gray.shape
    rows, cols = max(height, -(-width // MAX_ASPECT)), max(width, -(-height // MAX_ASPECT))
    if (rows, cols) == (height, width):
        return gray
    return np.pad(gray, ((0, rows - height), (0, cols - width)), constant_values=255)


def _detect(engine, img, op):
    """(crops, boxes) of the text lines rapidocr's detector finds; ([], None)
    on a picture without text."""
    try:
        crops, det = engine.detect_and_crop(img, op)
    except _load().RapidOCRError:
        return [], None  # "the text detection result is empty": a picture without text
    return crops, det.boxes


def _room(box, np):
    """how many squares of the line's height fit along its length."""
    w = float(np.linalg.norm(box[1] - box[0]))
    h = float(np.linalg.norm(box[3] - box[0]))
    return max(w, h) / max(1.0, min(w, h))


def _density(results, boxes, np, weighted=False):
    """characters read per square of line height (see FIT_DENSITY),
    each counted by its line's score when `weighted`."""
    room = sum(_room(b, np) for b in boxes) or 1.0
    chars = sum(len(text.replace(" ", "")) * (score if weighted else 1) for text, score in results)
    return chars / room


def _rect(box):
    xs, ys = box[:, 0], box[:, 1]
    return float(xs.min()), float(ys.min()), float(xs.max()), float(ys.max())


# -- columns and reading order -------------------------------------------------

# lines that must run across a column gap before it is one: the bundled
# detector joined the lines of two columns 1.2 letters apart into single
# boxes (a 1925 patent's scan, 2026-11-28), and both columns then read as
# one text, line by line; a page with only a few such lines read them ahead
# of both columns
SPLIT_MIN_LINES = 5


def _split_columns(gray, boxes, np):
    """`boxes` with each line box that runs across a column gap split at it;
    the same object when there is none. a gap is a run of pixel columns in
    the middle three fifths of the text that is blank (or a rule) in every
    line crossing it but one in ten (a heading), and either at least
    SPLIT_MIN_LINES lines cross it, or three lines end before it and three
    begin after it."""
    out = boxes
    for _ in range(3):  # up to four columns
        rects = [_rect(b) for b in out]
        left, right = min(r[0] for r in rects), max(r[2] for r in rects)
        lo, hi = int(left + 0.2 * (right - left)), int(left + 0.8 * (right - left))
        if hi - lo < 10:
            return out
        crossing, blank, clear = np.zeros(hi - lo, int), np.zeros(hi - lo, int), {}
        for i, (x0, y0, x1, y1) in enumerate(rects):
            a, b = max(lo, int(x0) + 1), min(hi, int(x1) - 1)
            if b - a < 2:
                continue
            ink = (gray[int(y0):int(y1) + 1, a:b] < 128).mean(axis=0)
            ok = (ink == 0) | (ink > 0.9)  # nothing drawn, or a column rule
            crossing[a - lo:b - lo] += 1
            blank[a - lo:b - lo] += ok
            clear[i] = (a, ok)
        xs = np.arange(lo, hi)
        ends = np.searchsorted(np.sort([r[2] for r in rects]), xs, side="right")
        begins = len(rects) - np.searchsorted(np.sort([r[0] for r in rects]), xs, side="left")
        sides = (ends >= 3) & (begins >= 3) & (crossing >= 1)
        gap = ((crossing >= SPLIT_MIN_LINES) | sides) & (blank >= np.maximum(1, crossing - np.maximum(1, crossing // 10)))
        if not gap.any():
            return out
        # the run of gap columns that the most lines cross
        runs, start = [], None
        for x, on in enumerate([*gap.tolist(), False]):
            if on and start is None:
                start = x
            elif not on and start is not None:
                runs.append((int(crossing[start:x].max()), start + lo, x - 1 + lo))
                start = None
        _, g0, g1 = max(runs)
        split = []
        for i, (box, (x0, y0, x1, y1)) in enumerate(zip(out, rects)):
            a, ok = clear.get(i, (0, None))
            height = y1 - y0
            inside = ok[max(0, g0 - a):max(0, g1 + 1 - a)] if ok is not None else []
            if not (x0 + height < g0 and g1 < x1 - height) or not any(inside):
                split.append(box)
                continue
            # the box's own blank run where it meets the gap: on a skewed scan
            # each line's gap sat a little further along
            left = right = max(0, g0 - a) + int(np.argmax(inside))
            while left > 0 and ok[left - 1]:
                left -= 1
            while right + 1 < len(ok) and ok[right + 1]:
                right += 1
            if right - left + 1 < 0.2 * height:
                # two letters of a heading across the columns stood where the
                # gap runs: it was cut mid-word, "WA|SHINGTON" (2026-11-28)
                split.append(box)
                continue
            split += [_box(x0, y0, left + a, y1), _box(right + a + 1, y0, x1, y1)]
        if len(split) == len(out):
            return out
        out = np.array(split, dtype=np.float32)
    return out


def _box(x0, y0, x1, y1):
    return [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]


def _layout(items):
    """the text of (rect, text) items in reading order: horizontal text by
    columns and paragraphs (_blocks), each block's lines top to bottom;
    vertical text (japanese, chinese) column by column from the right."""
    if not items:
        return ""
    tall, flat = [], []
    for item in items:
        (x0, y0, x1, y1), _ = item
        (tall if (y1 - y0) > 1.5 * (x1 - x0) else flat).append(item)
    if len(tall) > len(items) / 2:
        # rapidocr turns a tall line to read it top to bottom. neighbouring
        # columns' boxes overlapped by 3 to 10 px on a dense page, and as one
        # group its columns came out in the order of their tops (a 1907
        # novel, 2026-11-28): a column is boxes that overlap by half a
        # column's width, as a column the detector split in two does
        width = sorted(r[2] - r[0] for r, _ in tall)[len(tall) // 2]
        columns = [text for column in reversed(_groups(tall, 0, -0.5 * width))
                   for _, text in sorted(column, key=lambda it: it[0][1])]
        # lines across the columns: a heading above them, a page number below
        top = min(r[1] for r, _ in tall)
        flat.sort(key=lambda it: it[0][1])
        return "\n".join([*(t for r, t in flat if r[3] <= top), *columns, *(t for r, t in flat if r[3] > top)])
    height = sorted(r[3] - r[1] for r, _ in items)[len(items) // 2]
    return "\n\n".join(_lines(block, height) for block in _blocks(items, height))


def _groups(items, axis, gap):
    """items in groups whose extents along `axis` (0: x, 1: y) overlap or
    lie less than `gap` apart, in order along the axis."""
    items = sorted(items, key=lambda it: it[0][axis])
    groups, end = [], None
    for item in items:
        start, stop = item[0][axis], item[0][axis + 2]
        if end is None or start > end + gap:
            groups.append([item])
            end = stop
        else:
            groups[-1].append(item)
            end = max(end, stop)
    return groups


def _blocks(items, height):
    """items as blocks in reading order, cut recursively: into columns where
    no line crosses (_columns), else into paragraphs at gaps of about a
    line's height."""
    columns = _columns(items, height)
    if len(columns) > 1:
        return [block for column in columns for block in _blocks(column, height)]
    paragraphs = _groups(items, 1, 0.9 * height)
    if len(paragraphs) > 1:
        return [block for p in paragraphs for block in _blocks(p, height)]
    bands = _bands(items, height)
    if len(bands) > 1:
        return [block for band in bands for block in _blocks(band, height)]
    return [items]


def _bands(items, height):
    """a region whose columns a few lines run across (a heading, a caption,
    lines a detector joined over the gap) cut into bands at those lines, so
    that the columns between them read one after the other. the gap is the
    place in the middle three fifths that the fewest lines cross by more
    than a line's height on both sides (_columns' slack), at most one in
    ten, with three lines or more on each side."""
    rects = [r for r, _ in items]
    left, right = min(r[0] for r in rects), max(r[2] for r in rects)
    lo, hi = left + 0.2 * (right - left), left + 0.8 * (right - left)

    def crosses(r, x):
        return r[0] < x - height and r[2] > x + height

    best = None
    for x in sorted({r[2] + 1 for r in rects if lo <= r[2] + 1 <= hi}):
        crossing = sum(crosses(r, x) for r in rects)
        if crossing <= 0.1 * len(rects) and (best is None or crossing < best[0]):
            if sum(r[2] <= x + height for r in rects) >= 3 and sum(r[0] >= x - height for r in rects) >= 3:
                best = (crossing, x)
    if best is None or not best[0]:
        return [items]
    x = best[1]
    bands, current = [], []
    for item in sorted(items, key=lambda it: it[0][1]):
        if crosses(item[0], x):
            if current:
                bands.append(current)
            bands.append([item])
            current = []
        else:
            current.append(item)
    if current:
        bands.append(current)
    return bands


def _columns(items, height):
    """items split where no line crosses, into parts that look like columns
    of text: each at least three lines and a quarter of the width. a
    narrower part joins its nearest neighbour (line numbers in a margin);
    where only narrow parts are, they are a table's columns, whose rows read
    better whole. a detector's box reached 30 px, most of a line's height,
    past its text into the next column (a 1925 patent's scan, 2026-11-28),
    so parts may overlap by a line's height."""
    parts = _groups(items, 0, -height)
    if len(parts) < 2:
        return parts
    width = max(r[2] for r, _ in items) - min(r[0] for r, _ in items)

    def span(part):
        return max(r[2] for r, _ in part) - min(r[0] for r, _ in part)

    while len(parts) > 1:
        narrow = next((i for i, p in enumerate(parts) if span(p) < 0.25 * width), None)
        if narrow is None:
            break
        gaps = [(min(r[0] for r, _ in parts[j]) - max(r[2] for r, _ in parts[j - 1]), j - 1)
                for j in (narrow, narrow + 1) if 0 < j < len(parts)]
        _, left = min(gaps)
        parts[left:left + 2] = [parts[left] + parts[left + 1]]
    return parts if len(parts) > 1 and all(len(p) >= 3 for p in parts) else [items]


def _lines(block, height):
    """a block's lines top to bottom, each line's pieces left to right."""
    lines = []
    for line in _rows(block, height):
        text = ""
        for _, piece in sorted(line, key=lambda it: it[0][0]):
            piece = piece.strip()
            text += piece if not text or (_cjk(text[-1]) and _cjk(piece[0])) else " " + piece
        lines.append(text)
    return "\n".join(lines)


def _rows(block, height):
    """the items of a block grouped into lines by their middles: boxes reach
    past their text, so the boxes of a line and the next overlapped by half
    their height on a dense scan (2026-11-28), while the middles of one
    line's pieces lie within a third of a line's height."""
    rows = []
    for item in sorted(block, key=lambda it: (it[0][1] + it[0][3]) / 2):
        middle = (item[0][1] + item[0][3]) / 2
        if rows and abs(middle - rows[-1][0]) <= 0.35 * height:
            row = rows[-1]
            row[1].append(item)
            row[0] = sum((r[1] + r[3]) / 2 for r, _ in row[1]) / len(row[1])
        else:
            rows.append([middle, [item]])
    return [row[1] for row in rows]


def _cjk(ch):
    """a chinese character or japanese kana: lines of them join without a space."""
    name = unicodedata.name(ch, "")
    return name.startswith(("CJK UNIFIED", "CJK COMPATIBILITY IDEOGRAPH", "HIRAGANA", "KATAKANA")) or ch in "、。「」，．・ー"


# -- image files ---------------------------------------------------------------

def is_image(head):
    """whether the first bytes `head` begin an image file image_text reads.
    a bmp's two letters stand at the start of text too: its reserved header
    bytes must be zero."""
    return (head.startswith((b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff", b"GIF87a", b"GIF89a", b"II*\x00", b"MM\x00*"))
            or (head[:4] == b"RIFF" and head[8:12] == b"WEBP")
            or (head[:2] == b"BM" and head[6:10] == b"\x00\x00\x00\x00"))


def page_scale(width, height):
    """the factor pdfium draws a page of `width` x `height` points with:
    PAGE_SIDE pixels on its long side, at most PAGE_DPI."""
    return min(PAGE_DPI / 72, PAGE_SIDE / max(width, height, 1.0))


def image_text(body, deadline_s):
    """(text, notes) of an image file in `body` (bytes or a binary file):
    png, jpeg, webp, tiff (each page, IMAGE_MAX_FRAMES at most), gif and bmp
    (the first frame). "" for a picture without text. OcrError for one that
    is not an image of these kinds, declares more than IMAGE_MAX_PIXELS, or
    when ocr cannot run here."""
    ends = time.monotonic() + deadline_s
    lib = _load()
    data = bytes(body) if isinstance(body, (bytes, bytearray)) else body.read(IMAGE_MAX_BYTES + 1)
    if len(data) > IMAGE_MAX_BYTES:
        raise OcrError(f"an image file past {IMAGE_MAX_BYTES >> 20} mb, the most read here")
    try:
        image = lib.Image.open(io.BytesIO(data))
    except (OSError, ValueError, SyntaxError, struct.error, lib.Image.DecompressionBombError) as e:
        raise OcrError(f"not an image that is read here ({type(e).__name__}: {e})") from e
    if image.format not in _IMAGE_FORMATS:
        raise OcrError(f"a {image.format} image is not read here")
    frames = getattr(image, "n_frames", 1) if image.format == "TIFF" else 1
    reader, parts, notes = Reader(), [], []
    for frame in range(min(frames, IMAGE_MAX_FRAMES)):
        if frame and time.monotonic() > ends:
            notes.append(f"read the first {frame} of {frames} pages of the tiff within {deadline_s:.0f} s")
            break
        try:
            image.seek(frame)
            gray = _gray(image, lib)
        except (OSError, ValueError, SyntaxError, struct.error, EOFError) as e:
            raise OcrError(f"the image does not decode ({type(e).__name__}: {e})") from e
        text, cut = reader.read(gray, ends)
        if cut:
            notes.append(f"page {frame + 1}: {cut}" if frames > 1 else cut)
        parts.append(f"## page {frame + 1}\n{text}" if frames > 1 and text else text)
    if frames > IMAGE_MAX_FRAMES:
        notes.append(f"the first {IMAGE_MAX_FRAMES} of {frames} pages of the tiff read")
    notes += reader.missing.values()
    return "\n\n".join(p for p in parts if p).strip(), notes


def _gray(image, lib):
    """the current frame as a 2-d array of grey values, upright by its exif
    orientation, at most PAGE_SIDE on its long side."""
    width, height = image.size
    if width * height > IMAGE_MAX_PIXELS:
        raise OcrError(f"an image of {width:,} x {height:,} pixels, past the {IMAGE_MAX_PIXELS:,} read here")
    if image.format == "JPEG":
        image.draft("L", (PAGE_SIDE, PAGE_SIDE))  # decoded at a fraction of its size where that still covers it
    image = lib.ImageOps.exif_transpose(image).convert("L")
    image.thumbnail((PAGE_SIDE, PAGE_SIDE))
    return lib.np.asarray(image)
