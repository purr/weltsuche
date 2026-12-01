"""offline checks of weltsuche/pdftext.py, legacyfonts.py and ocr.py on pdfs and images built
here: a clean page, a scan of two columns under a heading, a font whose unicode map points
into the private-use area, text pypdf runs together, pages past pypdf's share of the time, a
japanese layer spaced apart, a layer garbled in one reader and only laid out badly in the
other, the layout of ocr lines, and image files, also as fetch reads them in its extraction
worker; and on three real pages set in legacy hindi fonts (tests/pages/legacyhindi).
run: uv run --frozen pytest -q tests/test_pdftext.py"""

import asyncio
import io
import time
import zlib
from types import SimpleNamespace

import cv2
import numpy as np
import pypdfium2
import pytest
from PIL import Image
from pypdf import PageObject

from tests.helpers import PAGES
from weltsuche import extractworker, fetch, formats, legacyfonts, ocr, pdftext

HELVETICA = "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>"
LEFT = ["The council met on a cold morning.", "It voted to repair the old bridge.", "Work starts in the spring.",
        "The cost is shared by two towns.", "A new path for bikes is planned.", "Traffic will be slow for a month."]
RIGHT = ["Farmers asked for a later start.", "Their harvest needs the road.", "The council agreed to wait.",
         "Repairs will now begin in June.", "Signs will show the detour.", "Questions go to the town hall."]
TITLE = "Bridge Repair Approved"


class Pdf:
    """a pdf built object by object: pages of text in helvetica, or of one grey picture."""

    def __init__(self, catalog=""):
        self.objs, self.kids = [f"<< /Type /Catalog /Pages 2 0 R {catalog}>>".encode(), b""], []

    def add(self, obj):
        self.objs.append(obj if isinstance(obj, bytes) else obj.encode("latin-1"))
        return len(self.objs)

    def stream(self, data, extra=""):
        data = data if isinstance(data, bytes) else data.encode("latin-1")
        return self.add(f"<< /Length {len(data)} {extra}>>\nstream\n".encode() + data + b"\nendstream")

    def page(self, content, font=HELVETICA, image=None):
        resources = f"/Font << /F1 {self.add(font)} 0 R >>"
        if image is not None:
            resources += f" /XObject << /Im1 {image} 0 R >>"
        contents = self.stream(content)
        self.kids.append(self.add(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents {contents} 0 R "
                                  f"/Resources << {resources} >> >>"))

    def bytes(self):
        self.objs[1] = f"<< /Type /Pages /Kids [{' '.join(f'{k} 0 R' for k in self.kids)}] /Count {len(self.kids)} >>".encode()
        out, offsets = io.BytesIO(), []
        out.write(b"%PDF-1.4\n")
        for number, obj in enumerate(self.objs, 1):
            offsets.append(out.tell())
            out.write(f"{number} 0 obj\n".encode() + obj + b"\nendobj\n")
        xref = out.tell()
        out.write(f"xref\n0 {len(self.objs) + 1}\n0000000000 65535 f \n".encode())
        out.write("".join(f"{off:010d} 00000 n \n" for off in offsets).encode())
        out.write(f"trailer\n<< /Size {len(self.objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode())
        return out.getvalue()


def _lines(lines, x=72, y=700, size=12, step=20):
    return " ".join(f"1 0 0 1 {x} {y - step * i} Tm ({line}) Tj" for i, line in enumerate(lines))


def _text_pdf(*pages, font=HELVETICA):
    pdf = Pdf()
    for content in pages:
        pdf.page(f"BT /F1 12 Tf {content} ET", font)
    return pdf.bytes()


def _columns_page():
    """a heading over two columns 8 points apart, about a letter: the left column's ink ends at 256 pt
    (measured). the detector joined lines that close into one box (1925 patent, 2026-11-28)."""
    return (f"BT /F1 16 Tf 1 0 0 1 200 730 Tm ({TITLE}) Tj ET BT /F1 12 Tf {_lines(LEFT, x=72, y=690)} "
            f"{_lines(RIGHT, x=264, y=690)} ET")


def _scan(pdf_bytes, dpi=150):
    """every page of `pdf_bytes` as a grey picture without text: a scan."""
    doc = pypdfium2.PdfDocument(pdf_bytes)
    out = Pdf()
    for index in range(len(doc)):
        gray = doc[index].render(scale=dpi / 72, grayscale=True).to_numpy()
        height, width = gray.shape
        image = out.stream(zlib.compress(gray.tobytes()), f"/Type /XObject /Subtype /Image /Width {width} /Height {height} "
                                                          f"/ColorSpace /DeviceGray /BitsPerComponent 8 /Filter /FlateDecode ")
        out.page("q 612 0 0 792 0 0 cm /Im1 Do Q", image=image)
    doc.close()
    return out.bytes()


def _png(lines):
    """a png of `lines` as a pdf page draws them, cropped to the text."""
    doc = pypdfium2.PdfDocument(_text_pdf(_lines(lines)))
    image = doc[0].render(scale=150 / 72, grayscale=True).to_pil().crop((100, 100, 1100, 400))
    doc.close()
    out = io.BytesIO()
    image.save(out, format="PNG")
    return out.getvalue()


# -- text_fault ---------------------------------------------------------------------------

@pytest.mark.parametrize("text, why", [
    ("", "no text"),
    ("  \n ", "no text"),
    ("12", ""),
    # a court decision's last page: shift-jis bytes of 繁男） read as latin-1 (courts.go.jp, 2026-11-30)
    ("\x94É\x92j\x81j", "private-use or control characters"),
    ("\uf0b7 Note", ""),  # one bullet glyph mapped to private use
    ("The committee approved the budget on Tuesday after a long debate.", ""),
    ("Die Gemeinde prüft die Straßenbeleuchtung, größere Änderungen folgen im März.", ""),
    ("Les élèves étudient à l'école française depuis septembre dernier.", ""),
    ("Комитет утвердил бюджет во вторник после долгих споров.", ""),
    ("委員会は火曜日に予算を承認した。結果は下の表に示されている。", ""),
    ("위원회는 화요일에 예산을 승인했다. 결과는 아래 표에 나와 있다.", ""),
    ("(cid:12)(cid:7)(cid:44)(cid:9)(cid:3)(cid:18) report (cid:5)(cid:31)", "unmapped glyph codes"),
    ("".join(chr(0xE000 + ord(c)) for c in "The committee approved the budget"), "private-use or control characters"),
    ("Th\x00e c\x01omm\x02itt\x03ee app\x04rov\x05ed t\x06he bud\x07get", "private-use or control characters"),
    ("Ïðåäñåäàòåëü êîìèòåòà óòâåðäèë áþäæåò âî âòîðíèê", "mojibake"),
    ("MÃ¼ller und MÃ¶ller trafen MÃ¼nzer in MÃ¼nchen am Abend", "mojibake"),
    ("\n".join("Thecommitteeapproved"), "letters one per line"),
    (" ".join("The committee approved the budget"), "letters spaced apart"),
    ("ThecommitteeapprovedthebudgetonTuesday. Afteralongdebatethechairclosedthesession.", "words run together"),
    ("\n".join("町内会や地域行事などの活動への参加状況について"), ""),
])
def test_text_fault_names_what_is_broken(text, why):
    assert pdftext.text_fault(text) == why


# -- pdfs -----------------------------------------------------------------------------------

def test_a_sound_pdf_reads_as_pypdf_reads_it():
    data = _text_pdf(_lines(LEFT), _lines(RIGHT))
    text, title, notes, whole = pdftext.pdf_text(data, 30)
    assert text == "\n".join(LEFT) + "\n\n" + "\n".join(RIGHT)
    assert (title, notes, whole) == ("", [], True)


def test_a_scan_of_two_columns_is_read_by_ocr_column_after_column():
    started = time.monotonic()
    text, _, notes, whole = pdftext.pdf_text(_scan(_text_pdf(_columns_page())), 120)
    assert time.monotonic() - started < 90
    assert notes == ["page 1 read by ocr (pp-ocrv6 small), for want of a usable text layer (no text); ocr can "
                     "misread characters"]
    assert whole
    at = [text.find(line) for line in [TITLE, *LEFT, *RIGHT]]
    assert -1 not in at, text
    assert at == sorted(at), text


def test_a_font_mapped_to_private_use_is_read_by_ocr():
    # the font draws helvetica's letters, its unicode map points each at the private-use area
    pdf = Pdf()
    cmap = ("/CIDInit /ProcSet findresource begin 12 dict begin begincmap /CMapName /Broken def "
            "1 begincodespacerange <00> <FF> endcodespacerange 1 beginbfrange <20> <7E> <E020> endbfrange "
            "endcmap CMapName currentdict /CMap defineresource pop end end")
    font = f"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding /ToUnicode {pdf.stream(cmap)} 0 R >>"
    pdf.page(f"BT /F1 12 Tf {_lines(LEFT[:3])} ET", font)
    text, _, notes, _ = pdftext.pdf_text(pdf.bytes(), 120)
    assert text == "\n".join(LEFT[:3])
    assert notes == ["page 1 read by ocr (pp-ocrv6 small), for want of a usable text layer (private-use or control "
                     "characters); ocr can misread characters"]


def test_pdfium_reads_a_page_whose_words_pypdf_runs_together(monkeypatch):
    real = PageObject.extract_text
    monkeypatch.setattr(PageObject, "extract_text", lambda self, *a, **kw: real(self, *a, **kw).replace(" ", ""))
    text, _, notes, whole = pdftext.pdf_text(_text_pdf(_lines(LEFT)), 30)
    assert text == "\n".join(LEFT)
    assert notes == ["page 1 read from pdfium's text layer, as pypdf's text was words run together"]
    assert whole


def test_pdfium_reads_a_font_whose_glyph_ids_pypdf_takes_for_characters():
    # a 2009 court decision set in ms-mincho, a composite font with an identity encoding and no unicode map:
    # pypdf gave letters of a dozen scripts that text_fault took for text, pdfium the japanese by the font's
    # character collection, adobe-japan1 (courts.go.jp, 2026-11-28); these are its first ten glyph ids
    pdf = Pdf()
    cidfont = pdf.add("<< /Type /Font /Subtype /CIDFontType2 /BaseFont /MS-Mincho "
                      "/CIDSystemInfo << /Registry (Adobe) /Ordering (Japan1) /Supplement 4 >> /DW 1000 "
                      "/FontDescriptor << /Type /FontDescriptor /FontName /MS-Mincho /Flags 7 "
                      "/FontBBox [0 -141 1000 859] /ItalicAngle 0 /Ascent 859 /Descent -141 /CapHeight 859 /StemV 0 >> >>")
    font = f"<< /Type /Font /Subtype /Type0 /BaseFont /MS-Mincho /Encoding /Identity-H /DescendantFonts [{cidfont} 0 R] >>"
    pdf.page("BT /F1 12 Tf 72 700 Td <0e8a074509cd0802039b063a066b03620394027b> Tj ET", font)
    text, _, notes, whole = pdftext.pdf_text(pdf.bytes(), 30)
    assert (text, whole) == ("本件上告を棄却する。", True)
    assert notes == ["page 1 read from pdfium's text layer, as pypdf's text was a font's glyph ids read as letters"]


def _mincho_pdf(*lines):
    """a page of `lines`, each a list of adobe-japan1 glyph ids, in ms-mincho with an identity encoding, no
    unicode map and no embedded font: pdfium maps the ids to text but draws nothing, so ocr reads nothing."""
    pdf = Pdf()
    cidfont = pdf.add("<< /Type /Font /Subtype /CIDFontType2 /BaseFont /MS-Mincho "
                      "/CIDSystemInfo << /Registry (Adobe) /Ordering (Japan1) /Supplement 4 >> /DW 1000 "
                      "/FontDescriptor << /Type /FontDescriptor /FontName /MS-Mincho /Flags 7 "
                      "/FontBBox [0 -141 1000 859] /ItalicAngle 0 /Ascent 859 /Descent -141 /CapHeight 859 /StemV 0 >> >>")
    font = f"<< /Type /Font /Subtype /Type0 /BaseFont /MS-Mincho /Encoding /Identity-H /DescendantFonts [{cidfont} 0 R] >>"
    pdf.page("BT /F1 12 Tf 72 700 Td " + " 0 -20 Td ".join(f"<{''.join(ids)}> Tj" for ids in lines) + " ET", font)
    return pdf.bytes()


def test_pdfiums_text_with_names_spaced_apart_is_joined_not_dropped():
    # a court decision spaces the judges' names apart (遠　　　藤); pdfium's text was taken for "letters spaced apart",
    # ocr found nothing on a page whose font is not embedded, and pypdf's garbled text was kept (2026-11-28)
    ids = ["0e8a", "0745", "09cd", "0802", "039b", "063a", "066b", "0362", "0394", "027b"]  # 本件上告を棄却する。
    space = "0279"  # the ideographic space
    data = _mincho_pdf(ids, [space.join(ids)], [space.join(reversed(ids))])
    text, _, notes, _ = pdftext.pdf_text(data, 30)
    assert text == "本件上告を棄却する。\n本件上告を棄却する。\n。るす却棄を告上件本"
    assert notes == ["page 1: the text layer spaced characters apart; the spaces between chinese or japanese characters "
                     "are taken out",
                     "page 1 read from pdfium's text layer, as pypdf's text was a font's glyph ids read as letters"]


def _cid_latin(line):
    """the adobe-japan1 glyph ids of a line of ascii (ids 1 to 95 are ascii's printable characters)."""
    return [f"{ord(c) - 31:04x}" for c in line]


SPACED = ["The council met", "It voted today", "Work starts soon"]


@pytest.mark.parametrize("ocr_runs", [True, False])
def test_pdfiums_text_with_only_a_layout_fault_is_kept_over_pypdfs_garbled_text(monkeypatch, ocr_runs):
    # the court decision of 2026-11-28 had pypdf's text garbled, pdfium's with letters spaced apart and ocr
    # finding nothing on a page whose font is not embedded, and kept pypdf's garbage; latin letters stay spaced
    # after the join of chinese and japanese characters, so pdfium's text keeps its layout fault here
    if ocr_runs:
        monkeypatch.setattr(ocr.Reader, "read", lambda self, gray, ends: ("", ""))
    else:
        monkeypatch.setattr(ocr, "unavailable", lambda: "ocr is not available: onnxruntime not installed")
    data = _mincho_pdf(*(_cid_latin(" ".join(line)) for line in SPACED))
    text, _, notes, _ = pdftext.pdf_text(data, 30)
    assert text == "T h e c o u n c i l m e t\nI t v o t e d t o d a y\nW o r k s t a r t s s o o n"
    assert notes == ["page 1 read from pdfium's text layer (letters spaced apart), as pypdf's text was private-use or "
                     "control characters",
                     "page 1: ocr found no text" if ocr_runs else
                     "page 1 without a usable text layer (private-use or control characters) not read: ocr is not "
                     "available: onnxruntime not installed"]


def test_a_page_pypdf_cannot_read_shows_pdfiums_text_with_a_layout_fault(monkeypatch):
    def fail(self, *args, **kwargs):
        raise KeyError("/Contents")

    monkeypatch.setattr(PageObject, "extract_text", fail)
    monkeypatch.setattr(pdftext, "_pdfium_text", lambda doc, number: " ".join("\n".join(LEFT[:2])))
    monkeypatch.setattr(ocr.Reader, "read", lambda self, gray, ends: ("", ""))
    text, _, notes, _ = pdftext.pdf_text(_text_pdf(_lines(LEFT[:2])), 30)
    assert text == " ".join("\n".join(LEFT[:2]))
    assert notes == ["page 1 read from pdfium's text layer (letters spaced apart), as pypdf's text was unreadable by "
                     "pypdf", "page 1: ocr found no text"]


def test_pypdfs_text_with_a_layout_fault_is_kept_over_pdfiums_garbled_text(monkeypatch):
    # the other way round, pypdf's text stays: its characters are right, pdfium's are not
    real = PageObject.extract_text
    monkeypatch.setattr(PageObject, "extract_text", lambda self, *a, **kw: " ".join(real(self, *a, **kw)))
    monkeypatch.setattr(pdftext, "_pdfium_text", lambda doc, number: "".join(chr(0xE000 + ord(c)) for c in LEFT[0] * 3))
    monkeypatch.setattr(ocr, "unavailable", lambda: "ocr is not available: onnxruntime not installed")
    text, _, notes, _ = pdftext.pdf_text(_text_pdf(_lines(LEFT[:2])), 30)
    assert text == " ".join("\n".join(LEFT[:2]))
    assert notes == ["page 1 without a usable text layer (letters spaced apart) not read: ocr is not available: "
                     "onnxruntime not installed"]


def test_pdfium_reads_a_page_whose_lines_pypdf_broke_apart(monkeypatch):
    # a chinese legal code came out of pypdf a character or two per line on 54 of 60 pages (2026-11-28)
    real = PageObject.extract_text
    monkeypatch.setattr(PageObject, "extract_text",
                        lambda self, *a, **kw: "\n".join(w[i:i + 2] for w in real(self, *a, **kw).split() for i in range(0, len(w), 2)))
    text, _, notes, _ = pdftext.pdf_text(_text_pdf(_lines(LEFT)), 30)
    assert text == "\n".join(LEFT)
    assert notes == ["page 1 read from pdfium's text layer, as pypdf broke their lines apart"]


def test_pages_past_pypdfs_share_of_the_time_are_read_by_pdfium(monkeypatch):
    clock = iter([0.0, *[70.0] * 50])  # the start, then every check: past pypdf's 60 s of 100, within the 100
    monkeypatch.setattr(pdftext, "time", SimpleNamespace(monotonic=lambda: next(clock)))
    text, _, notes, whole = pdftext.pdf_text(_text_pdf(_lines(LEFT[:2]), _lines(RIGHT[:2])), 100)
    assert text == "\n".join(LEFT[:2]) + "\n\n" + "\n".join(RIGHT[:2])
    assert notes == ["pages 1-2 read from pdfium's text layer: pypdf had used its share of the time after 0 pages"]
    assert whole


def test_a_japanese_layer_spaced_apart_is_joined(monkeypatch):
    spaced = "も す る 。 け れ ど も ， 研 究 の 上 で は ， 絶 え ず 前 の 研 究 を 下 敷 き に 置 い て"
    monkeypatch.setattr(PageObject, "extract_text", lambda self, *a, **kw: spaced)
    text, _, notes, _ = pdftext.pdf_text(_text_pdf(_lines(LEFT[:1])), 30)
    assert text == "もする。けれども，研究の上では，絶えず前の研究を下敷きに置いて"
    assert notes == ["page 1: the text layer spaced characters apart; the spaces between chinese or japanese "
                     "characters are taken out"]


def test_a_scan_is_left_when_too_little_time_is_left_for_ocr():
    started = time.monotonic()
    text, _, notes, whole = pdftext.pdf_text(_scan(_text_pdf(_lines(LEFT[:2]))), 2)
    assert time.monotonic() - started < 10
    assert (text, whole) == ("", False)
    assert notes == ["page 1 without a usable text layer (no text) not read: ocr ran out of time"]


def _clocked_ocr(monkeypatch):
    """a clock the test moves, and an ocr that reads "ocr text" off any page and records its deadlines."""
    now, ends = [0.0], []
    monkeypatch.setattr(pdftext, "time", SimpleNamespace(monotonic=lambda: now[0]))
    monkeypatch.setattr(ocr, "unavailable", lambda: "")

    def read(self, gray, deadline):
        ends.append(deadline)
        return "ocr text", ""

    monkeypatch.setattr(ocr.Reader, "read", read)
    return now, ends


def test_pages_left_pending_when_pdfium_runs_out_of_time_are_left_for_the_next_read(monkeypatch):
    # review 2026-12-01: pdfium's pass ran out of time and returned before ocr, and the page already
    # pending was settled with no text and kept, never to be ocr'd
    now, ends = _clocked_ocr(monkeypatch)
    pdfium = pdftext._pdfium_text

    def timed(doc, number):
        if number == 3:
            now[0] = 100.0
        return pdfium(doc, number)

    monkeypatch.setattr(pdftext, "_pdfium_text", timed)
    read = pdftext.read_pdf(_scan(_text_pdf(*(_lines(LEFT[i:i + 1]) for i in range(4)))), 30, ["kept"])
    assert read.pages == ["kept", "ocr text"]
    assert len(ends) == 1


def test_a_read_that_goes_on_ocrs_its_first_page_when_pdfium_used_the_time(monkeypatch):
    # review 2026-12-01: pdfium's pass over the pages pypdf left took all the time, ocr never ran for
    # the read's first page, nothing new was kept and every fetch did the same work again
    now, ends = _clocked_ocr(monkeypatch)
    pypdf, pdfium = pdftext._page_text, pdftext._pdfium_text

    def page_text(page):
        now[0] = 20.0  # past pypdf's share of 30 s, within the 30
        return pypdf(page)

    def timed(doc, number):
        if number == 3:
            now[0] = 100.0
        return pdfium(doc, number)

    monkeypatch.setattr(pdftext, "_page_text", page_text)
    monkeypatch.setattr(pdftext, "_pdfium_text", timed)
    read = pdftext.read_pdf(_scan(_text_pdf(*(_lines(LEFT[i:i + 1]) for i in range(3)))), 30, ["kept"])
    assert read.pages == ["kept", "ocr text"]
    assert ends == [100.0 + pdftext.OCR_MIN_LEFT_S]


def test_a_scan_without_ocr_says_why(monkeypatch):
    monkeypatch.setattr(ocr, "unavailable", lambda: "ocr is not available: onnxruntime not installed")
    text, _, notes, whole = pdftext.pdf_text(_scan(_text_pdf(_lines(LEFT[:2]))), 30)
    assert (text, whole) == ("", True)
    assert notes == ["page 1 without a usable text layer (no text) not read: ocr is not available: onnxruntime not "
                     "installed"]


def test_form_fields_and_attached_files_follow_the_pages():
    # the catalog names objects 3 to 9, written first: the fields, then the files
    catalog = ("/AcroForm << /Fields [3 0 R 4 0 R 5 0 R] >> "
               "/Names << /EmbeddedFiles << /Names [(inner.pdf) 6 0 R (notes.txt) 8 0 R] >> >> ")
    pdf = Pdf(catalog)
    pdf.add("<< /FT /Tx /T (applicant) /V (Alice Example) >>")
    pdf.add("<< /FT /Btn /T (agree) /V /Yes >>")
    pdf.add("<< /FT /Tx /T (empty) /V () >>")
    inner = _text_pdf(_lines(RIGHT[:1]))
    pdf.add("<< /Type /Filespec /F (inner.pdf) /EF << /F 7 0 R >> >>")
    pdf.stream(inner, "/Type /EmbeddedFile ")
    pdf.add("<< /Type /Filespec /F (notes.txt) /EF << /F 9 0 R >> >>")
    pdf.stream(b"attached notes", "/Type /EmbeddedFile ")
    pdf.page(f"BT /F1 12 Tf {_lines(LEFT[:1])} ET")
    text, _, notes, whole = pdftext.pdf_text(pdf.bytes(), 30)
    assert text == (f"{LEFT[0]}\n\n## form fields\napplicant: Alice Example\nagree: Yes\n\n"
                    f"## attached file: inner.pdf\n{RIGHT[0]}\n\n## attached file: notes.txt\nattached notes")
    assert (notes, whole) == ([], True)


def test_an_attached_document_is_read_within_the_pdfs_time_with_its_notes(monkeypatch):
    # a djvu attached to a pdf was read on the djvu reader's own 30 s clock, past the 40 s at which fetch kills
    # the worker with the whole pdf, and its notes (that ocr read it) were dropped (review, 2026-11-29)
    calls = []

    def office_text(body, kind, max_chars, content_type="", deadline=None):
        calls.append((kind, deadline))
        return "a stanza read by ocr", "", ["page 1 read by ocr from the mask"]

    monkeypatch.setattr(formats, "office_text", office_text)
    pdf = Pdf("/Names << /EmbeddedFiles << /Names [(stanza.djvu) 3 0 R] >> >> ")
    pdf.add("<< /Type /Filespec /F (stanza.djvu) /EF << /F 4 0 R >> >>")
    pdf.stream((PAGES / "djvu" / "nora-stanza.djvu").read_bytes(), "/Type /EmbeddedFile ")
    pdf.page(f"BT /F1 12 Tf {_lines(LEFT[:1])} ET")
    started = time.monotonic()
    text, _, notes, _ = pdftext.pdf_text(pdf.bytes(), 20)
    finished = time.monotonic()
    assert text == (f"{LEFT[0]}\n\n## attached file: stanza.djvu\na stanza read by ocr\n"
                    f"(notes: page 1 read by ocr from the mask)")
    # the pdf's own end: 20 s after pdf_text began
    (kind, deadline), = calls
    assert kind == "djvu" and started + 20 <= deadline <= finished + 20


def test_a_blank_page_is_no_scan():
    pdf = Pdf()
    pdf.page("")
    assert pdftext.pdf_text(pdf.bytes(), 30) == ("", "", [], True)


# -- legacy hindi fonts -------------------------------------------------------------------------

def _lines_of(name):
    """the lines of a fixture's text, ocr off (a legacy hindi page never goes to it)."""
    text, _, notes, whole = pdftext.pdf_text((PAGES / "legacyhindi" / name).read_bytes(), 30)
    assert whole
    return [line.strip() for line in text.split("\n")], notes


def test_kruti_dev_010_reads_as_hindi():
    # page 1 of a district court's work list for 2023 (openoffice, kruti dev 010 with a text map):
    # https://cdnbbsr.s3waas.gov.in/s3ec0507845cd9aefa6cde3f8926d25138/uploads/2023/12/2023121294.pdf
    lines, notes = _lines_of("kruti-court-list.pdf")
    assert notes == ["page 1: text in the legacy hindi font kruti dev 010 turned into unicode"]
    assert "//कार्य विभाजन आदेश////कार्य विभाजन आदेश//" in lines
    assert "क्रमांक.........01.........../                              छतरपुर,दिनांक 02/01/2023" in lines
    # "eftLV", a space and "ªsV" came as three runs
    assert "3-छतरपुर, राजनगर स्थित मजिस्ट्रेट न्यायालयों से उत्पन्न आपराधिक" in lines
    assert "(म0प्र0)" in lines and "6-खाद्य सुरक्षा मानक अधिनियम से संबंधित अपील प्रकरण।" in lines


def test_devlys_010_reads_as_kruti_dev_010():
    # page 2 of a 2012 letter of the rajasthan state legal services authority (word, devlys 010, no text map):
    # https://cdnbbsr.s3waas.gov.in/s35065a82a3b4e103b6f33c206062dd768/uploads/2025/04/202504221437880032.pdf
    lines, notes = _lines_of("devlys-legal-letter.pdf")
    assert notes == ["page 1: text in the legacy hindi font devlys 010 turned into unicode"]
    # "fo’o": the curly quote is drawn श्; the latin words of another font stay as they are
    assert lines[0] == "विधि विश्व विद्यालय, ग्राम पंचायत अथवा Cluster of villages, नगर पालिका, नगर निगम,"
    assert "खोले जाने के लिये यह अपेक्षा की गई है कि एक कमरा, संबंधित  संस्था अथवा कार्यालय" in lines
    assert "वर्णित क्लिनिक पूर्णतः संबंधित जिला प्राधिकरण अथवा संबंधित तालुक विधिक सेवा समिति" in lines
    assert "5. प्रारम्भिक तौर पर वर्णित क्लिनिक के कार्य दिवस निम्नानुसार निर्धारित किये जाते है:-" in lines


def test_walkman_chanakya_905_reads_as_hindi():
    # page 1 of ncert's class 12 mathematics in hindi, chapter 6 (pagemaker, walkman chanakya 905):
    # https://ncert.nic.in/textbook/pdf/lhmh106.pdf
    lines, notes = _lines_of("walkman-ncert.pdf")
    assert notes == ["page 1: text in the legacy hindi font walkman chanakya 905 turned into unicode"]
    assert "6.1 भूमिका (Introduction)" in lines
    assert "अध्याय 5 में हमने संयुक्त फलनों, प्रतिलोम त्रिकोणमितीय फलनों, अस्पष्ट फलनों, चरघातांकीय फलनों" in lines
    assert "किसी बिंदु पर स्पर्श रेखा तथा अभिलंब की" in lines
    assert "अंतरालों को ज्ञात करने में भी अवकलज का उपयोग करेंगे, जिनमें एक फलन वर्धमान या ह्रासमान" in lines
    assert "With the Calculus as a key , Mathematics can be successfully applied" in lines[1]


@pytest.mark.parametrize("legacy, family, unicode", [
    ("dk;kZy;", "kruti dev 010", "कार्यालय"),  # the reph before its syllable
    ("fLFkfr", "kruti dev 010", "स्थिति"),  # the short i after its whole cluster
    ("dhfrZ", "kruti dev 010", "कीर्ति"),
    ("{ks=", "kruti dev 010", "क्षेत्र"),  # a half form and its bar before "ks"
    ("iM+rk", "kruti dev 010", "पड़ता"),
    ("fo’o", "devlys 010", "विश्व"),
    ("osQ fy,", "walkman chanakya 905", "के लिए"),  # the hook after the vowel sign
    ("¯cnq", "walkman chanakya 905", "बिंदु"),
    ("fpÉ", "walkman chanakya 905", "चिह्न"),
    ("Í.kkRed", "walkman chanakya 905", "ऋणात्मक"),
    ("ßkleku", "walkman chanakya 905", "ह्रासमान"),
    ("(fuEure)", "walkman chanakya 905", "(निम्नतम)"),  # walkman keeps parentheses where kruti dev has ; and द्ध
])
def test_legacy_text_turns_into_unicode(legacy, family, unicode):
    assert legacyfonts.to_unicode(legacy, family) == unicode


@pytest.mark.parametrize("hostile, family", [
    ("D" * 6000, "kruti dev 010"), (" " * 12_000 + "x", "kruti dev 010"), ("s" * 12_000 + "x", "kruti dev 010"),
    ("s" * 12_000 + "x", "walkman chanakya 905"),
])
def test_a_long_legacy_run_turns_in_linear_time(hostile, family):
    # four patterns backtracked over the rest of a run from every place in it, inside one re.sub that holds the
    # gil: 8,000 half forms took 9.2 s, and a one-page pdf of them 19 s past its 5 s deadline (review, 2026-11-29)
    started = time.monotonic()
    legacyfonts.to_unicode(hostile, family)
    assert time.monotonic() - started < 1.0


@pytest.mark.parametrize("base_font, family", [
    ("/ABCDEE+Kruti Dev 010", "kruti dev 010"), ("/BAAAAA+KrutiDev010Bold", "kruti dev 010"),
    ("/ABCDEE+DevLys 010", "devlys 010"), ("/AAWYJH+Walkman-Chanakya905Normal", "walkman chanakya 905"),
    ("/Kruti Dev 011", ""), ("/Mangal", ""), ("/Helvetica", ""), (None, ""),
])
def test_legacy_fonts_are_known_by_name(base_font, family):
    assert legacyfonts.font(base_font) == family


def test_only_runs_in_a_legacy_font_are_turned():
    # the same codes in helvetica stay latin, a form's kruti dev text turns once, and pypdf hands the form's
    # text over twice; a unicode devanagari font (mangal, mapped by its text map) reads as pypdf reads it
    pdf = Pdf()
    kruti = "<< /Type /Font /Subtype /TrueType /BaseFont /ABCDEE+Kruti#20Dev#20010 /Encoding /WinAnsiEncoding >>"
    cmap = ("/CIDInit /ProcSet findresource begin 12 dict begin begincmap /CMapName /Deva def "
            "1 begincodespacerange <00> <FF> endcodespacerange 1 beginbfrange <41> <43> <0915> endbfrange "
            "endcmap CMapName currentdict /CMap defineresource pop end end")
    mangal = f"<< /Type /Font /Subtype /TrueType /BaseFont /Mangal /ToUnicode {pdf.stream(cmap)} 0 R >>"
    form = pdf.stream("BT /F2 12 Tf 1 0 0 1 72 600 Tm (ftyk U;k;ky;) Tj ET",
                      f"/Type /XObject /Subtype /Form /BBox [0 0 612 792] /Resources << /Font << /F2 {pdf.add(kruti)} 0 R >> >> ")
    contents = pdf.stream("BT /F1 12 Tf 1 0 0 1 72 700 Tm (dk;kZy;) Tj /F3 12 Tf 1 0 0 1 72 680 Tm (dk;kZy;) Tj "
                          "/F4 12 Tf 1 0 0 1 72 660 Tm (ABC) Tj ET /Fm1 Do")
    pdf.kids.append(pdf.add(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents {contents} 0 R /Resources "
                            f"<< /Font << /F1 {pdf.add(kruti)} 0 R /F3 {pdf.add(HELVETICA)} 0 R /F4 {pdf.add(mangal)} 0 R >> "
                            f"/XObject << /Fm1 {form} 0 R >> >> >>"))
    text, _, notes, _ = pdftext.pdf_text(pdf.bytes(), 30)
    assert text == "कार्यालय\ndk;kZy;\nकखग\nजिला न्यायालय"
    assert notes == ["page 1: text in the legacy hindi font kruti dev 010 turned into unicode"]


def test_pypdf_reads_on_past_its_share_once_a_page_was_set_in_a_legacy_font(monkeypatch):
    # pdfium would give the second page's latin codes: "ftyk" for जिला
    clock = iter([0.0, 50.0, *[70.0] * 50])  # the start, page 1 within pypdf's 60 s of 100, then past them
    monkeypatch.setattr(pdftext, "time", SimpleNamespace(monotonic=lambda: next(clock)))
    kruti = "<< /Type /Font /Subtype /TrueType /BaseFont /KrutiDev010 /Encoding /WinAnsiEncoding >>"
    text, _, notes, whole = pdftext.pdf_text(_text_pdf(_lines(["dk;kZy;"]), _lines(["ftyk"]), font=kruti), 100)
    assert (text, whole) == ("कार्यालय\n\nजिला", True)
    assert notes == ["pages 1-2: text in the legacy hindi font kruti dev 010 turned into unicode"]


def test_a_page_without_a_legacy_font_reads_as_before():
    # a mangal page alone: pypdf's text, untouched, and no note
    pdf = Pdf()
    cmap = ("/CIDInit /ProcSet findresource begin 12 dict begin begincmap /CMapName /Deva def "
            "1 begincodespacerange <00> <FF> endcodespacerange 1 beginbfrange <41> <5A> <0915> endbfrange "
            "endcmap CMapName currentdict /CMap defineresource pop end end")
    pdf.page(f"BT /F1 12 Tf {_lines(['ABCDEFGHIJ KLMNOPQRST UVWXYZ'] * 3)} ET",
             f"<< /Type /Font /Subtype /TrueType /BaseFont /Mangal /ToUnicode {pdf.stream(cmap)} 0 R >>")
    text, _, notes, _ = pdftext.pdf_text(pdf.bytes(), 30)
    assert text == "\n".join(["कखगघङचछजझञ टठडढणतथदधन ऩपफबभम"] * 3)
    assert notes == []


# -- ocr layout -----------------------------------------------------------------------------

def _item(x0, y0, x1, y1, text):
    return (float(x0), float(y0), float(x1), float(y1)), text


def test_layout_reads_columns_after_a_heading_and_keeps_margin_numbers_on_their_line():
    items = [_item(150, 10, 850, 40, "Heading across both"),
             *[_item(40, 60 + 30 * i, 70, 85 + 30 * i, str(5 * (i + 1))) for i in range(0, 6, 2)],
             *[_item(75, 60 + 30 * i, 480, 88 + 30 * i, f"left {i}") for i in range(6)],
             *[_item(495, 60 + 30 * i, 900, 88 + 30 * i, f"right {i}") for i in range(6)]]
    assert ocr._layout(items) == ("Heading across both\n\n5 left 0\nleft 1\n15 left 2\nleft 3\n25 left 4\nleft 5\n\n"
                                  "right 0\nright 1\nright 2\nright 3\nright 4\nright 5")


def test_layout_keeps_lines_apart_whose_boxes_overlap():
    # a dense scan's boxes ran up to twice as high as its line pitch (1925 patent, 2026-11-28)
    items = [_item(50, 25 * i, 600, 25 * i + 50, f"line {i}") for i in range(8)]
    assert ocr._layout(items) == "\n".join(f"line {i}" for i in range(8))


def test_layout_reads_a_table_row_by_row():
    items = [_item(40 + 150 * c, 60 + 30 * r, 160 + 150 * c, 85 + 30 * r, f"r{r}c{c}") for r in range(4) for c in range(5)]
    assert ocr._layout(items) == "\n".join(" ".join(f"r{r}c{c}" for c in range(5)) for r in range(4))


def test_layout_reads_vertical_japanese_from_the_right():
    items = [_item(300, 10, 330, 200, "右の列"), _item(200, 10, 230, 150, "中の列"), _item(100, 10, 130, 180, "左の列")]
    assert ocr._layout(items) == "右の列\n中の列\n左の列"


def test_layout_reads_vertical_columns_whose_boxes_touch_from_the_right():
    # a 1907 novel's two-page spread (national diet library, 2026-11-28): neighbouring column boxes overlapped
    # by 3 to 10 px and their tops differed, and the columns came out in the order of their tops. these are
    # its boxes, x and y as the detector gave them; a page number below them and a heading above
    boxes = [(1201, 1237, 312), (1167, 1204, 312), (1134, 1170, 313), (1100, 1137, 312), (1069, 1104, 312),
             (1033, 1070, 334), (898, 939, 281), (865, 907, 280), (832, 875, 280), (801, 838, 302),
             (693, 725, 318), (659, 696, 286), (626, 662, 315)]
    items = [_item(x0, y0, x1, 1000, f"column {i}") for i, (x0, x1, y0) in enumerate(boxes)]
    items += [_item(700, 1010, 760, 1030, "15"), _item(300, 200, 1200, 240, "heading")]
    assert ocr._layout(items).split("\n") == ["heading", *(f"column {i}" for i in range(len(boxes))), "15"]


def test_a_line_across_a_column_gap_is_split_there():
    gray = np.full((200, 1000), 255, np.uint8)
    boxes = []
    for i in range(6):
        y = 20 + 30 * i
        gray[y + 5:y + 15, 50:480] = 0  # left column's ink
        gray[y + 5:y + 15, 496:950] = 0  # right column's, 16 px of white between
        boxes.append([[45, y], [955, y], [955, y + 20], [45, y + 20]])
    split = ocr._split_columns(gray, np.array(boxes, np.float32), np)
    assert len(split) == 12
    assert sorted({(int(b[0][0]), int(b[1][0])) for b in split}) == [(45, 480), (496, 955)]


def test_a_heading_is_not_cut_where_a_gap_between_its_letters_meets_the_columns_gap():
    # a skewed scan: each line's column gap sits 3 px further right, so the gap all lines share is one
    # pixel wide, and a heading's 3 px between two letters covers it (1925 patent, 2026-11-28)
    gray = np.full((260, 1000), 255, np.uint8)
    boxes = []
    for i in range(6):
        y = 60 + 30 * i
        gray[y + 5:y + 15, 50:480 + 3 * i] = 0
        gray[y + 5:y + 15, 496 + 3 * i:950] = 0
        boxes.append([[45, y], [955, y], [955, y + 20], [45, y + 20]])
    gray[15:25, 60:494] = 0  # the heading, blank from 494 to 496 only
    gray[15:25, 497:940] = 0
    boxes.insert(0, [[55, 10], [945, 10], [945, 30], [55, 30]])
    split = ocr._split_columns(gray, np.array(boxes, np.float32), np)
    assert len(split) == 13
    assert [int(b[1][0]) for b in split[:1]] == [945]  # the heading whole


# -- images ---------------------------------------------------------------------------------

def test_image_text_reads_a_png():
    text, notes = ocr.image_text(_png(LEFT[:2]), 60)
    assert (text, notes) == ("\n".join(LEFT[:2]), [])


def test_images_are_known_by_their_first_bytes():
    assert ocr.is_image(_png(LEFT[:1])[:64])
    assert ocr.is_image(b"RIFF\x10\x00\x00\x00WEBPVP8 ") and ocr.is_image(b"\xff\xd8\xff\xe0") and ocr.is_image(b"II*\x00")
    assert not ocr.is_image(b"%PDF-1.7") and not ocr.is_image(b"RIFF\x10\x00\x00\x00WAVEfmt ")
    assert ocr.is_image(b"BM6\x00\x0c\x00\x00\x00\x00\x006\x00") and not ocr.is_image(b"BMW owners report")


def test_image_text_refuses_what_it_should_not_decode():
    with pytest.raises(ocr.OcrError, match="not an image"):
        ocr.image_text(b"%PDF-1.4 not an image", 10)
    huge = io.BytesIO()
    Image.new("L", (1, 1)).save(huge, format="PNG")
    data = bytearray(huge.getvalue())
    data[16:24] = (8_000).to_bytes(4, "big") * 2  # the header declares 8,000 x 8,000 pixels
    data[29:33] = zlib.crc32(bytes(data[12:29])).to_bytes(4, "big")
    with pytest.raises(ocr.OcrError, match="past the 50,000,000 read here"):
        ocr.image_text(bytes(data), 10)


def _blank_png(width, height):
    out = io.BytesIO()
    Image.new("L", (width, height), 255).save(out, format="PNG")
    return out.getvalue()


@pytest.mark.parametrize("width, height", [(5000, 10), (20_000, 10), (262_142, 1), (1, 262_142)])
def test_a_strip_reaches_the_detector_no_longer_than_four_times_its_width(monkeypatch, width, height):
    # the detector scales a picture's short side to 736 px: a blank 5,000 x 10 strip, drawn 1600 x 3 and scaled to 30
    # px high first, took 3 gb of memory before numpy refused, and a 1 x 262,142 one had cv2 ask for 1.7 gb
    # (review, 2026-11-29). the detector is left out here: the picture it would get is the point
    shapes = []

    def detect(engine, img, op):
        shapes.append(img.shape[:2])
        return [], None

    monkeypatch.setattr(ocr, "_detect", detect)
    assert ocr.image_text(_blank_png(width, height), 10) == ("", [])
    (rows, cols), = shapes
    assert max(rows, cols) <= 4 * min(rows, cols) and max(rows, cols) <= ocr.PAGE_SIDE


@pytest.mark.parametrize("failure", [MemoryError(), cv2.error("Failed to allocate 1728000000 bytes")])
def test_a_picture_the_recognizer_cannot_take_is_an_ocr_error_with_its_size(monkeypatch, failure):
    def detect(engine, img, op):
        raise failure

    monkeypatch.setattr(ocr, "_detect", detect)
    with pytest.raises(ocr.OcrError, match="a picture of 1,000 x 500 pixels"):
        ocr.image_text(_blank_png(1000, 500), 10)


def test_a_page_ocr_cannot_take_is_left_with_a_note(monkeypatch):
    def fail(self, gray, ends):
        raise ocr.OcrError("ocr could not read a picture of 1,600 x 1 pixels (MemoryError)")

    monkeypatch.setattr(ocr.Reader, "read", fail)
    text, _, notes, whole = pdftext.pdf_text(_scan(_text_pdf(_lines(LEFT[:2]))), 30)
    assert (text, whole) == ("", True)
    assert notes == ["page 1: ocr could not read a picture of 1,600 x 1 pixels (MemoryError)"]


# -- images and scans as fetch reads them -----------------------------------------------------

def _document(body, ctype, url="https://e.org/a.png"):
    return fetch._document(url, url, 200, ctype, body, "", False)


def test_fetch_reads_an_image_by_ocr_by_its_type_or_its_bytes(monkeypatch):
    png = _png(LEFT[:2])
    for ctype in ("image/png", "application/octet-stream"):
        page = _document(png, ctype)
        assert (page.kind, page.text, page.error) == ("image", "\n".join(LEFT[:2]), "")
        assert page.notes == ["the text in the image, read by ocr; ocr can misread characters"]
    blank = io.BytesIO()
    Image.new("L", (300, 120), 255).save(blank, format="PNG")
    assert (_document(blank.getvalue(), "image/png").error, _document(blank.getvalue(), "image/png").text) == (
        "ocr found no text in the image", "")
    # an error page served as an image is told without loading ocr, which would load in the server's thread
    monkeypatch.setattr(ocr, "_load", lambda: pytest.fail("ocr was loaded for a page that is no image"))
    assert _document(b"<html><body>not found</body></html>", "image/png").error == (
        "the image is not read: it is no png, jpeg, webp, tiff, gif or bmp file (served as image/png)")


def test_fetch_says_why_a_scan_gave_no_text(monkeypatch):
    monkeypatch.setattr(ocr, "unavailable", lambda: "ocr is not available: onnxruntime not installed")
    page = _document(_scan(_text_pdf(_lines(LEFT[:2]))), "application/pdf", "https://e.org/scan.pdf")
    assert page.error == "the pdf gave no text: no text layer, and ocr read none (the notes say why)"
    assert page.notes == ["page 1 without a usable text layer (no text) not read: ocr is not available: onnxruntime "
                          "not installed"]


def test_a_job_that_names_the_ocr_folder_sets_it_where_it_is_read(monkeypatch, tmp_path):
    # a worker without it read a russian scan as 1,256 characters, 9,329 with the folder's recognizer (2026-11-28)
    monkeypatch.setattr(ocr, "_FOLDER", None)
    args = {"url": "https://e.org/a", "final": "https://e.org/a", "status": 200, "content_type": "text/plain",
            "cut": "", "raw": False}
    answer = extractworker._answer({"args": args, "spill": None, "ocr": str(tmp_path)}, b"plain words")
    assert ocr.folder() == tmp_path and answer["page"]["text"] == "plain words"


def _in_workers(make):
    """make() on a loop of its own, whose extraction workers have ended after it."""
    async def go():
        try:
            return await make()
        finally:
            await extractworker.pool(fetch.EXTRACT_WORKERS, fetch.EXTRACT_IDLE_S, fetch.EXTRACT_START_S).close()
    return asyncio.run(go())


def test_a_worker_reads_an_image_with_the_servers_ocr_folder_and_ends_after_it(monkeypatch, tmp_path):
    # one ocr'd pdf left a worker at about 0.5 gb of commit, kept while idle, and the pool keeps two (2026-11-28)
    monkeypatch.setattr(ocr, "_FOLDER", tmp_path)
    started, jobs = [], []
    start, send = extractworker._Worker.start.__func__, extractworker._Worker.send

    async def watched_start(cls):
        started.append(await start(cls))
        return started[-1]

    async def watched_send(self, job, body):
        jobs.append(job)
        return await send(self, job, body)

    monkeypatch.setattr(extractworker._Worker, "start", classmethod(watched_start))
    monkeypatch.setattr(extractworker._Worker, "send", watched_send)
    html = ("<html><body><article><p>" + "A paragraph of plain words. " * 3000 + "</p></article></body></html>").encode()
    assert len(html) > fetch.EXTRACT_THREAD_BYTES

    async def read():
        image = await fetch._extracted("https://e.org/a.png", "https://e.org/a.png", 200, "image/png", _png(LEFT[:2]),
                                       "", False)
        ended = await asyncio.wait_for(started[0].proc.wait(), 10)
        page = await fetch._extracted("https://e.org/b", "https://e.org/b", 200, "text/html; charset=utf-8", html, "",
                                      False)
        return image, ended, page, started[-1].alive

    image, ended, page, alive = _in_workers(read)
    assert (image.kind, image.text) == ("image", "\n".join(LEFT[:2]))
    # the worker that ran ocr ended once it answered (its stdin closed: exit 0); the page after it started
    # another, which stays for the next one
    assert ended == 0 and len(started) == 2 and alive and page.text.startswith("A paragraph of plain words.")
    assert [job["ocr"] for job in jobs] == [str(tmp_path)] * 2
