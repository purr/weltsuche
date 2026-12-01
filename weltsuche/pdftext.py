"""the text of a pdf, page by page, within a time budget and bounded memory.
fetch and repo read pdfs through it.

pypdf reads each page first. a page it gives no text for, or text that is
no text (text_fault: unmapped glyph codes, private-use and control
characters, mojibake, letters one per line or spaced apart, words run
together), is read from pdfium's text layer when that one is sound, and else
by ocr from a picture of the page (ocr.py). pdfium also reads the pages
pypdf does not reach within its share of the time: it read the pdfs measured
on 2026-11-28 5 to 12 times faster, with words a line break hyphenated
joined again, while pypdf's text stays as it was wherever it was sound. the
runs of a page set in a legacy hindi font, which draws devanagari at the
codes of latin letters, are turned into unicode (legacyfonts.py), and the
page is kept so: pdfium reads the same latin codes, and ocr no devanagari.
the notes say which pages were read which way."""

import io
import re
import threading
import time
import unicodedata
import zlib
from dataclasses import dataclass

from pypdf import PdfReader, apply_configuration
from pypdf.errors import FileNotDecryptedError, PyPdfError
from pypdf.generic import NameObject

from . import formats, legacyfonts, ocr
from .text import decode_html

# pypdf keeps every object it has read, the data of each image a page shows
# included: a 210 mb pdf of 200 scanned pages held 210 mb once read. its
# cache is emptied every this many pages, and what a later page needs again
# is read again from the file: 49 mb peak for that pdf, and no slower on the
# postgresql manual (600 pages in 66 s either way); emptied after every page,
# the manual took 7 to 65 percent longer (measured 2026-10-21)
PDF_CACHE_PAGES = 25
# pypdf's share of the deadline; pdfium reads the pages it did not reach, and
# the rest of the time goes to the pages either reads badly
PYPDF_SHARE = 0.6
# an ocr page is begun only with this much time left: a dense page took 2 to
# 4 s on six cores (2026-11-28)
OCR_MIN_LEFT_S = 3.0
# pages read by ocr in one call at most, whatever the clock allows
OCR_MAX_PAGES = 60

# pdfium allows one call at a time in a process, across documents too
# (pypdfium2's documentation, "incompatibility with threading")
_PDFIUM = threading.Lock()

# pdfminer's spelling of a glyph code without a unicode mapping, which some
# pdfs carry as their text
_CID = re.compile(r"\(cid:\d+\)")
# a cp1252 reading of utf-8 text: "MÃ¼ller"
_UTF8_AS_1252 = re.compile("[\xc2\xc3][\x80-\xbf]")
# chinese and japanese: characters, kana, their punctuation and full-width forms
_CJK = "".join(f"{chr(a)}-{chr(b)}" for a, b in ((0x3000, 0x303F), (0x3040, 0x30FF), (0x3400, 0x4DBF), (0x4E00, 0x9FFF),
                                                (0xF900, 0xFAFF), (0xFF00, 0xFFEF)))
_CJK_SPACE = re.compile(f"(?<=[{_CJK}])[ {chr(0x3000)}]+(?=[{_CJK}])")
_LETTERS = re.compile(r"[^\W\d_]+")


@dataclass
class PdfRead:
    """a pdf read as far as its time allowed (read_pdf). `pages`: the text of
    each page shown, from page 1; `blocks`: its filled form fields and
    attached files, after the last page; `whole`: every page was read and
    none is worth reading again (pdf_text's flag)."""
    text: str
    title: str
    notes: list
    whole: bool
    total: int
    pages: list


def pdf_text(source, deadline_s):
    """(text, title, notes, whether every page was read) of the pdf in
    `source`, bytes or a seekable binary file: every page, as long as
    `deadline_s` lasts (a page of a crafted pdf can take seconds, and the
    thread it runs in cannot be stopped from outside), then its filled form
    fields and the text of the files attached to it (a portfolio's
    documents). FileNotDecryptedError for a pdf that needs a password;
    pypdf's own errors for a broken one."""
    read = _pdf(source, deadline_s, attached=True)
    return read.text, read.title, _with_cut(read, deadline_s), read.whole


def read_pdf(source, deadline_s, kept):
    """the pdf as pdf_text reads it, in a read that a later one goes on
    from: `kept` are the texts of pages 1 to n that former reads settled,
    which are not read again, and the read starts at page n + 1. its
    `pages` are the pages settled now, those before the first page left
    for the clock (unread, or left for ocr's time), and its text, notes and
    form fields cover those alone, so the next read's text starts with this
    one's. a 600-page manual took 66 s (2026-10-21), past any one fetch."""
    return _pdf(source, deadline_s, attached=True, kept=list(kept))


def _with_cut(read, deadline_s):
    """`read`'s notes, led by how far it got when its clock ran out."""
    if len(read.pages) < read.total:
        return [f"read the first {len(read.pages)} of {read.total} pages within {deadline_s:.0f} s; the rest took "
                f"too long", *read.notes]
    return read.notes


def _pdf(source, deadline_s, attached, kept=None):
    """a PdfRead: every page read as long as the clock allowed (pdf_text),
    or with `kept` the pages after them, settled pages only (read_pdf). the
    files attached to an attached pdf are left."""
    start = time.monotonic()
    ends, pypdf_ends = start + deadline_s, start + PYPDF_SHARE * deadline_s
    # jbig2 is an image codec, which text never needs: with a jbig2dec binary
    # on PATH, pypdf writes such a stream to a temporary folder to decode it
    with apply_configuration(jbig2dec_binary=None):
        reader = PdfReader(io.BytesIO(source) if isinstance(source, (bytes, bytearray)) else source)
        if reader.is_encrypted and not reader.decrypt(""):
            # most "encrypted" pdfs only restrict printing and open with an empty password
            raise FileNotDecryptedError("the pdf needs a password")
        total = len(reader.pages)
        # pages former reads settled stand in their places, so the page numbers below hold
        parts: list[str] = [*kept][:total] if kept else []
        faults, unreadable, joined_cjk, choppy, legacy = {}, [], [], [], {}
        first = len(parts) + 1
        for number in range(first, total + 1):
            page = reader.pages[number - 1]
            # pdfium reads a legacy hindi font's latin codes as they are: pypdf, which turns them, keeps the clock.
            # a read that goes on reads one page whatever the clock, so the next read never starts where it did
            if time.monotonic() > (ends if legacy else pypdf_ends) and (kept is None or number > first):
                break
            try:
                text, fonts = _page_text(page)
            except Exception as e:  # noqa: BLE001 - one unreadable page should not lose the document
                parts.append(f"[page unreadable: {type(e).__name__}]")
                unreadable.append(number)
                continue
            if fonts:
                # pdfium's text of these runs is the same latin garbage, and ocr reads no devanagari
                legacy[number] = fonts
                parts.append(text)
            else:
                text, why, joined = _judged(text)
                why = why or _glyph_ids(page)
                if joined:
                    joined_cjk.append(number)
                parts.append(text)
                # a page without a content stream is blank by construction, not a scan
                if why and (text.strip() or _has_content(page)):
                    faults[number] = why
                elif not why and _choppy(text):
                    choppy.append(number)
            if number % PDF_CACHE_PAGES == 0:
                reader.resolved_objects.clear()
        notes = []
        try:
            title = str((reader.metadata or {}).get("/Title") or "").strip()
        except Exception as e:  # noqa: BLE001 - pypdf raises many kinds for a broken info dictionary
            # a broken info dictionary raised here, after every page was
            # read, and the text was lost with it (review 2026-11-25); the
            # title is the only thing it gives
            title = ""
            notes.append(f"the pdf's title could not be read ({type(e).__name__})")
    read_by_pypdf = len(parts)
    later = Second(source, parts, faults, unreadable, total, ends, choppy, None if kept is None else first)
    if read_by_pypdf < total or faults or unreadable or choppy:
        later.run()
    # a page left for ocr's time is read again by the next read, and the pages after it with it
    shown = len(parts) if kept is None else min([len(parts), *(n - 1 for n in later.skipped)])

    def upto(numbers):
        return sorted(n for n in numbers if n <= shown)

    left_unread = upto(n for n in unreadable if n not in {*later.mended, *later.ocr_read, *later.kept})
    if left_unread:
        notes.append(f"{len(left_unread)} of {shown} pages could not be read")
    # a page pdfium read again keeps none of pypdf's text, but may have spaces of its own taken out
    joined_cjk = [n for n in joined_cjk if n not in {*later.rejoined, *later.mended, *later.ocr_read, *later.kept}]
    joined_cjk = upto([*joined_cjk, *later.joined])
    if joined_cjk:
        notes.append(f"{formats.page_runs(joined_cjk)}: the text layer spaced characters apart; the spaces "
                     f"between chinese or japanese characters are taken out")
    if upto(legacy):
        fonts = sorted(set().union(*(legacy[n] for n in upto(legacy))))
        notes.append(f"{formats.page_runs(upto(legacy))}: text in the legacy hindi font{'s' * (len(fonts) > 1)} "
                     f"{' and '.join(fonts)} turned into unicode")
    notes += later.notes(read_by_pypdf, upto)
    # a read that stops short leaves its form fields and attached files for the one that reaches the end
    blocks = _extras(reader, ends, notes, attached) if kept is None or shown == total else []
    # a page left for the clock, or read without a recognizer that failed to
    # download, may come out better on the next read
    whole = len(parts) == total and not later.skipped and not (later.reader and later.reader.missing)
    return PdfRead("\n\n".join([*parts[:shown], *blocks]).strip(), title, notes, whole, total, parts[:shown])


# what pypdf raises on a broken name tree, field or embedded file
_PYPDF_ERRORS = (PyPdfError, ValueError, KeyError, TypeError, AttributeError, IndexError, zlib.error)
# the files attached to one pdf that are read, and their bytes in all
ATTACHMENTS_MAX = 20
ATTACHMENTS_MAX_BYTES = 64 << 20
# form fields listed at most, and the characters of one value
FIELDS_MAX = 2000
FIELD_CHARS = 300


def _extras(reader, ends, notes, attached):
    """the blocks after a pdf's pages: its filled form fields, then the text
    of each file attached to it, when `attached`."""
    blocks = []
    try:
        fields = reader.get_fields() or {}
        lines = []
        for name, field in list(fields.items())[:FIELDS_MAX]:
            value = field.get("/V") if isinstance(field, dict) else None
            if isinstance(value, list):
                value = ", ".join(str(v) for v in value)
            elif isinstance(value, NameObject):
                value = value[1:]  # a check box's or a radio button's state: /Yes
            value = " ".join(str(value or "").split())
            if value and value != "Off":
                lines.append(f"{name}: {value[:FIELD_CHARS]}")
        if lines:
            blocks.append("## form fields\n" + "\n".join(lines))
    except _PYPDF_ERRORS as e:
        notes.append(f"the pdf's form fields could not be read ({type(e).__name__})")
    if not attached:
        return blocks
    try:
        files = [(name, data) for name, contents in reader.attachments.items() for data in contents]
    except _PYPDF_ERRORS as e:
        notes.append(f"the pdf's attached files could not be read ({type(e).__name__})")
        return blocks
    left = ATTACHMENTS_MAX_BYTES
    for index, (name, data) in enumerate(files[:ATTACHMENTS_MAX]):
        if time.monotonic() > ends or len(data) > left:
            notes.append(f"attached files from {name!r} on not read: past the time or {ATTACHMENTS_MAX_BYTES >> 20} mb "
                         f"in all")
            break
        left -= len(data)
        blocks.append(f"## attached file: {name}\n" + _attachment(name, data, ends))
    if len(files) > ATTACHMENTS_MAX:
        notes.append(f"the first {ATTACHMENTS_MAX} of {len(files)} attached files read")
    return blocks


def _attachment(name, data, ends):
    """the text of a file attached to a pdf: a pdf's pages, an office
    document's text, a text file's; else what it is."""
    if data.startswith(b"%PDF-"):
        left = max(0.0, ends - time.monotonic())
        try:
            read = _pdf(data, left, attached=False)
        except (FileNotDecryptedError, *_PYPDF_ERRORS) as e:
            return f"(a pdf that could not be read: {type(e).__name__})"
        attached_notes = _with_cut(read, left)
        return read.text + (f"\n(notes: {'; '.join(attached_notes)})" if attached_notes else "")
    kind = formats.office_kind("application/octet-stream", "", data[:4096], name)
    if kind:
        try:
            # on the pdf's clock: a djvu's ocr ran on its own 30 s, past the 40 s at which fetch kills the
            # worker with the whole pdf (review, 2026-11-29)
            text, _, attached_notes = formats.office_text(io.BytesIO(data), kind, formats.DOCUMENT_MAX_CHARS,
                                                          deadline=ends)
        except formats.DocumentError as e:
            return f"(a {kind} document that could not be read: {e})"
        return text + (f"\n(notes: {'; '.join(attached_notes)})" if attached_notes else "")
    if b"\0" not in data[:4096]:
        return decode_html(data[:formats.DOCUMENT_MAX_CHARS], "text/plain")
    return f"(a file of {len(data):,} bytes that is not read here)"


def _page_text(page):
    """(pypdf's text of `page`, the legacy hindi fonts whose runs in it were
    turned into unicode: legacyfonts). pypdf's visitor names the font of
    each run; the runs of one such font are turned together, with the
    spaces between them, as a word's parts set apart came as runs of their
    own ("eftLV", " ", "ªsV": मजिस्ट्रेट, a district court's list,
    2026-11-29). shortcut: only the fonts of the page's own resources are
    looked for, not a form's; look into forms once one shows such text."""
    if not any(legacyfonts.font(font.get("/BaseFont")) for font in _fonts(page)):
        return page.extract_text() or "", set()
    runs = []
    text = page.extract_text(visitor_text=lambda piece, cm, tm, font, size: runs.append((piece, font))) or ""
    out, group, family, used, at = [], [], "", set(), 0

    def flush():
        run = "".join(group)
        if family and run.strip():
            used.add(family)
        out.append(legacyfonts.to_unicode(run, family) if family else run)

    for piece, font in runs:
        # pypdf hands a form's text over twice, run by run and then whole, and the whole is not in the text
        if not text.startswith(piece, at):
            continue
        at += len(piece)
        name = legacyfonts.font(font.get("/BaseFont")) if font is not None else ""
        if name != family and (piece.strip() or not family):
            flush()
            group, family = [], name
        group.append(piece)
    flush()
    if at != len(text):
        return text, set()  # the runs do not add up to the text: it stays as pypdf read it
    return "".join(out), used


def _fonts(page):
    """the font dictionaries a page's resources name; none where pypdf
    cannot list them, and the text's own faults decide, as before."""
    try:
        fonts = [ref.get_object() for ref in (page["/Resources"]["/Font"] or {}).values()]
    except _PYPDF_ERRORS:
        return []
    return [font for font in fonts if isinstance(font, dict)]


def _glyph_ids(page):
    """"a font's glyph ids read as letters" when the page has a composite
    font (Type0) with an Identity encoding and no ToUnicode map: pypdf
    takes its glyph ids for characters. a 2009 court decision set so in
    ms-mincho came out as letters of a dozen scripts, which text_fault took
    for text, while pdfium maps them by the font's character collection
    (adobe-japan1) and read the japanese (courts.go.jp, 2026-11-28)."""
    for font in _fonts(page):
        if (font.get("/Subtype") == "/Type0" and "/ToUnicode" not in font
                and str(font.get("/Encoding", "")).startswith("/Identity")):
            return "a font's glyph ids read as letters"
    return ""


def _has_content(page):
    """whether a page draws anything: a blank page has no content stream."""
    try:
        contents = page.get_contents()
        return contents is not None and bool(contents.get_data().strip())
    except (PyPdfError, ValueError, KeyError, TypeError, AttributeError, zlib.error):
        return True  # a content stream pypdf cannot unpack still draws something, which pdfium may read


# text_fault's judgments of a text whose characters are right and only laid out badly
_LAYOUT_FAULTS = frozenset({"letters one per line", "letters spaced apart", "words run together"})


class Second:
    """the second pass over a pdf, with pdfium: the pages pypdf did not
    reach, and those whose text it read badly, from pdfium's text layer;
    where that is bad or empty too, by ocr. `parts` is pypdf's list of page
    texts, mended and extended in place. `first`: the first page of a read
    that goes on (read_pdf), read whatever the clock."""

    def __init__(self, source, parts, faults, unreadable, total, ends, choppy, first=None):
        self.source, self.parts, self.faults, self.total, self.ends = source, parts, faults, total, ends
        self.first = first
        self.unreadable, self.choppy, self.rejoined = unreadable, choppy, []
        self.pdfium, self.mended, self.ocr_read, self.ocr_empty, self.skipped = [], [], [], [], []
        self.no_ocr, self.reader, self.ocr_why, self.ocr_cut, self.joined = [], None, "", [], []
        self.kept = {}  # page -> the layout fault of pdfium's text, shown for want of better

    def run(self):
        wanted = sorted({*self.faults, *self.unreadable})
        if time.monotonic() > self.ends and self.first not in wanted:
            # left for the clock, not settled with the text found faulty (review 2026-12-01)
            self.skipped += wanted
            return
        import pypdfium2  # loaded for a pdf that needs it: 0.3 to 0.45 s and 10 mb (measured 2026-11-28)

        with _PDFIUM:
            doc = pypdfium2.PdfDocument(self.source)
        try:
            for number in self.choppy:
                if time.monotonic() > self.ends:
                    break
                text = _pdfium_text(doc, number)
                if not text_fault(text) and _line_length(text) >= 2 * _line_length(self.parts[number - 1]):
                    self.parts[number - 1] = text
                    self.rejoined.append(number)
            pending = []  # pages for ocr: (number, the text kept if ocr reads nothing)
            for index, number in enumerate(wanted):
                if number != self.first and time.monotonic() > self.ends:
                    # on to _ocr, which leaves those pending for the clock too: they were settled with
                    # their faulty text and kept (review 2026-12-01)
                    self.skipped += wanted[index:]
                    break
                text, why, joined = _judged(_pdfium_text(doc, number))
                if text.strip() and not why:
                    self.parts[number - 1] = text
                    self.mended.append(number)
                    self.joined += [number] if joined else []
                else:
                    pending.append((number, self._kept(number, text, why)))
            for number in range(len(self.parts) + 1, self.total + 1):
                if time.monotonic() > self.ends:
                    break
                text, why, joined = _judged(_pdfium_text(doc, number))
                self.parts.append(text)
                self.pdfium.append(number)
                self.joined += [number] if joined else []
                if why:
                    self.faults[number] = why
                    pending.append((number, text))
            self._ocr(doc, pending)
        finally:
            with _PDFIUM:
                doc.close()

    def _kept(self, number, text, why):
        """the text page `number` shows unless ocr reads it: pdfium's `text`
        when only its layout is at fault and pypdf's text is garbled, missing
        or unreadable, as its characters are right where pypdf's are not;
        else pypdf's. pypdf's garbled text was kept where pdfium's had its
        letters spaced apart and ocr found nothing (a court decision,
        2026-11-28)."""
        if why in _LAYOUT_FAULTS and self.faults.get(number) not in _LAYOUT_FAULTS:
            self.parts[number - 1] = text
            self.kept[number] = why
        return self.parts[number - 1]

    def _ocr(self, doc, pending):
        if not pending:
            return
        self.ocr_why = ocr.unavailable()
        if self.ocr_why:
            self.no_ocr = [n for n, _ in pending]
            return
        self.reader = ocr.Reader()
        for index, (number, kept) in enumerate(pending):
            # a read that goes on ocrs its first page whatever the clock: a pdfium pass that used the
            # time left settled nothing, and every fetch began the same read again (review 2026-12-01)
            forced = number == self.first
            late = not forced and time.monotonic() > self.ends - OCR_MIN_LEFT_S
            if late or len(self.ocr_read) + len(self.ocr_empty) >= OCR_MAX_PAGES:
                self.skipped += [n for n, _ in pending[index:]]
                return
            gray = _picture(doc, number)
            if gray is None:
                self.parts[number - 1] = kept  # a blank page: nothing drawn, nothing to read
                continue
            try:
                text, cut = self.reader.read(gray, max(self.ends, time.monotonic() + OCR_MIN_LEFT_S) if forced
                                             else self.ends)
            except ocr.OcrError as e:
                # a picture the recognizer cannot take loses that page's ocr, not the document's text
                self.parts[number - 1] = kept
                self.ocr_cut.append((number, str(e)))
                continue
            if cut:
                self.ocr_cut.append((number, cut))
            if text.strip():
                self.parts[number - 1] = text
                self.ocr_read.append(number)
                self.kept.pop(number, None)
            else:
                self.parts[number - 1] = kept
                self.ocr_empty.append(number)

    def notes(self, read_by_pypdf, upto):
        """what the second pass did to the pages `upto` keeps, for the
        reply's notes."""
        out = []
        rejoined, pdfium, mended = upto(self.rejoined), upto(self.pdfium), upto(self.mended)
        if rejoined:
            out.append(f"{formats.page_runs(rejoined)} read from pdfium's text layer, as pypdf broke their lines apart")
        if pdfium:
            out.append(f"{formats.page_runs(pdfium)} read from pdfium's text layer: pypdf had used its share of the time "
                       f"after {read_by_pypdf} pages")
        if mended:
            out.append(f"{formats.page_runs(mended)} read from pdfium's text layer, as pypdf's text was "
                       f"{self._why(mended)}")
        kept = upto(self.kept)
        if kept:
            layout = " / ".join(sorted({self.kept[n] for n in kept}))
            out.append(f"{formats.page_runs(kept)} read from pdfium's text layer ({layout}), as pypdf's text was "
                       f"{self._why(kept)}")
        ocr_read, ocr_empty = upto(self.ocr_read), upto(self.ocr_empty)
        if ocr_read:
            used = ", ".join(_MODEL_NAMES[m] for m in sorted(self.reader.used))
            out.append(f"{formats.page_runs(ocr_read)} read by ocr ({used}), for want of a usable text layer "
                       f"({self._why(ocr_read)}); ocr can misread characters")
        if ocr_empty:
            out.append(f"{formats.page_runs(ocr_empty)}: ocr found no text")
        shown = set(upto(n for n, _ in self.ocr_cut))
        out += [f"page {n}: {why}" for n, why in self.ocr_cut if n in shown]
        if self.reader is not None:
            out += self.reader.missing.values()
        no_ocr, skipped = upto(self.no_ocr), upto(self.skipped)
        if no_ocr:
            out.append(f"{formats.page_runs(no_ocr)} without a usable text layer ({self._why(no_ocr)}) not read: "
                       f"{self.ocr_why}")
        if skipped:
            out.append(f"{formats.page_runs(skipped)} without a usable text layer ({self._why(skipped)}) not read: "
                       f"ocr ran out of time")
        return out

    def _why(self, numbers):
        return " / ".join(sorted({self.faults.get(n, "unreadable by pypdf") for n in numbers}))


_MODEL_NAMES = {"bundled": "pp-ocrv6 small", "east slavic": "pp-ocrv5 east slavic", "korean": "pp-ocrv5 korean"}


def _picture(doc, number):
    """page `number` drawn in grey for ocr (ocr.page_scale), or None for a
    page that draws nothing."""
    with _PDFIUM:
        page = doc[number - 1]
        try:
            if next(page.get_objects(max_depth=1), None) is None:
                return None
            width, height = page.get_size()
            bitmap = page.render(scale=ocr.page_scale(width, height), grayscale=True)
            try:
                return bitmap.to_numpy().copy()
            finally:
                bitmap.close()
        finally:
            page.close()


def _pdfium_text(doc, number):
    """pdfium's text of page `number`: its line breaks as \\n, and the words
    it marks as hyphenated at a line's end (\\x02) joined."""
    with _PDFIUM:
        page = doc[number - 1]
        try:
            textpage = page.get_textpage()
            try:
                text = textpage.get_text_bounded()
            finally:
                textpage.close()
        finally:
            page.close()
    return text.replace("\r\n", "\n").replace("\r", "\n").replace("\x02", "")


def text_fault(text):
    """why a page's extracted text is no usable text, or "" when it is:
    "no text"; "unmapped glyph codes"; "private-use or control characters"
    (a font without a unicode map); "mojibake" (cyrillic read as latin-1,
    utf-8 read as cp1252); "letters one per line"; "letters spaced apart";
    "words run together". under 20 visible characters only their absence
    and odd characters (two at least) are judged. thresholds measured on
    2026-11-28 against good pdfs (a two-column paper, a japanese survey, a
    table report, slides, scans with a text layer) and pages built broken in
    tests/test_pdftext.py."""
    visible = [c for c in text if not c.isspace()]
    if not visible:
        return "no text"
    count = len(visible)
    if count >= 20 and len(_CID.findall(text)) * 8 > 0.1 * count:
        return "unmapped glyph codes"
    odd = sum(1 for c in visible if _odd(c))
    # a short page was not judged, and kept its shift-jis bytes read as latin-1, "\x94É\x92j\x81j" where
    # pdfium has 繁男） (courts.go.jp hanrei-pdf-52264, 2026-11-30); one odd glyph, a bullet, is no fault
    if odd > 0.1 * count and (count >= 20 or odd >= 2):
        return "private-use or control characters"
    if count < 20:
        return ""
    letters = [c for c in visible if c.isalpha()]
    if letters:
        latin1 = sum(1 for c in letters if "\xc0" <= c <= "\xff")
        if latin1 > 0.3 * len(letters) or len(_UTF8_AS_1252.findall(text)) > max(3, 0.02 * len(letters)):
            return "mojibake"
    lines = [line.strip() for line in text.split("\n") if line.strip()]
    # chinese and japanese table labels stand one character per line by
    # design (a japanese survey's page 37, 2026-11-28)
    single = sum(len(line) == 1 and line.isalpha() and not re.match(f"[{_CJK}]", line) for line in lines)
    if len(lines) >= 20 and single > 0.5 * len(lines):
        return "letters one per line"
    # tokens of lines that hold several: a column of single characters is the case above
    tokens = [t for line in lines if len(line.split()) >= 3 for t in line.split()]
    if len(tokens) >= 20 and sum(len(t) == 1 and t.isalpha() for t in tokens) > 0.6 * len(tokens):
        return "letters spaced apart"
    words = [w for w in _LETTERS.findall(text) if w.isascii()]
    if words and sum(len(w) for w in words if len(w) > 25) > 0.3 * sum(len(w) for w in words):
        return "words run together"
    return ""


def _choppy(text):
    """whether pypdf broke a page's lines apart: at least 10 lines, and more
    than 3 in 10 hold one or two characters. on a chinese legal code 54 of 60
    pages were, with pdfium's lines 2 to 4 times as long; on a two-column
    paper, a japanese survey, a table report, slides and a scan's text layer
    4 pages of 233 were, with pdfium's lines no longer (measured 2026-11-28)."""
    lines = [line.strip() for line in text.split("\n") if line.strip()]
    return len(lines) >= 10 and sum(len(line.replace(" ", "").replace(chr(0x3000), "")) <= 2 for line in lines) > 0.3 * len(lines)


def _line_length(text):
    lines = [line.strip() for line in text.split("\n") if line.strip()]
    return sum(map(len, lines)) / len(lines) if lines else 0.0


def _judged(text):
    """(text, why it is no usable text or "", whether spaces were taken
    out): text_fault's judgment, a layer that spaced chinese or japanese
    characters apart taken without those spaces when that makes it sound.
    a court decision spaces its judges' names apart (遠　　　藤), and
    pdfium's text of such a page was dropped for "letters spaced apart"
    (courts.go.jp, 2026-11-28)."""
    why = text_fault(text)
    if why == "letters spaced apart" and not text_fault(joined := _join_cjk(text)):
        return joined, "", True
    return text, why, False


def _join_cjk(text):
    """`text` without the spaces between chinese or japanese characters: an
    ocr layer from 2010s scanning spaced every character of a 1960 japanese
    article apart (j-stage, 2026-11-28), which no reader of japanese does."""
    return _CJK_SPACE.sub("", text)


def _odd(ch):
    """a character no font's text should map to: private use, control, the
    replacement character."""
    category = unicodedata.category(ch)
    return category in ("Co", "Cc", "Cs") or ch == "\N{REPLACEMENT CHARACTER}"
