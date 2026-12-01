"""offline checks of weltsuche/formats.py and pdftext.py: office readers on documents built
here with zipfile and a small ole2 writer (doc, xls, ppt, hwp), rtf, email, web archives,
notebooks, xps, djvu text layers (tests/pages/djvu: a page and a directory of a 1910 book
on wikimedia commons, public domain, its pictures left out), the zip caps, csv, gzip,
Content-Disposition names, the document sniff, sitemaps, feeds, embedded page data and
link words."""

import asyncio
import contextlib
import gzip
import hashlib
import io
import json
import random
import re
import struct
import time
import zipfile
import zlib
from datetime import datetime
from email.message import EmailMessage
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image
from pypdf import PageObject, PdfReader

from tests.helpers import R, S, W, _DATE_ROWS, _docx, _p, _rels, _xlsx, _zip, config, make_pdf
from weltsuche import fetch, formats, net, pdftext
from weltsuche.formats import DocumentError


def test_docx_reads_headings_lists_tables_notes_and_headers_once():
    text, _, notes = formats.office_text(_docx(), "docx", 100_000)
    assert notes == []
    assert text == ("# Intro\n\n- first item\n\nsee note[^1][^c3]\n\n|a|b|\n|---|---|\n|c|d|\n\n"
                    "## footnotes\n[^1]: the footnote\n\n## comments\n[^c3]: alice: a remark\n\n"
                    "## headers and footers\nRunning head")


def test_xlsx_reads_shared_strings_and_dates():
    text, _, _ = formats.office_text(_xlsx(_DATE_ROWS), "xlsx", 100_000)
    assert text == "## data\n|when|what|\n|---|---|\n|2023-03-15|TRUE|"


def test_xlsx_date1904_counts_from_1904():
    text, _, _ = formats.office_text(_xlsx(_DATE_ROWS, date1904=True), "xlsx", 100_000)
    assert "|2027-03-16|TRUE|" in text


def test_xlsx_keeps_64_of_70_columns():
    row = "<row>" + "".join(f"<c><v>{i}</v></c>" for i in range(70)) + "</row>"
    text, _, notes = formats.office_text(_xlsx(row), "xlsx", 100_000)
    header = text.split("\n")[1]
    assert header.count("|") == 65 and header.endswith("|63|")
    assert notes == ["sheet 'data': the first 64 columns"]


def test_pptx_reads_a_slide_named_twice_once():
    pres = (f'<p:presentation xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" {R}>'
            '<p:sldIdLst><p:sldId id="256" r:id="s1"/><p:sldId id="257" r:id="s2"/></p:sldIdLst></p:presentation>')
    slide = ('<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
             'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"><a:p><a:r><a:t>hello</a:t></a:r>'
             "</a:p></p:sld>")
    deck = _zip({"ppt/presentation.xml": pres,
                 "ppt/_rels/presentation.xml.rels": _rels(("s1", "slide", "slides/slide1.xml"),
                                                          ("s2", "slide", "slides/slide1.xml")),
                 "ppt/slides/slide1.xml": slide})
    text, _, notes = formats.office_text(deck, "pptx", 100_000)
    assert text == "## slide 1\nhello"
    assert notes == ["slide 2 names a part read before; such repeats are left out"]


def test_epub_reads_chapters_in_spine_order():
    opf = ('<package xmlns="http://www.idpf.org/2007/opf"><metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
           "<dc:title>A Book</dc:title></metadata><manifest>"
           '<item id="c1" href="one.xhtml"/><item id="c2" href="two.xhtml"/></manifest>'
           '<spine><itemref idref="c2"/><itemref idref="c1"/></spine></package>')
    book = _zip({"mimetype": "application/epub+zip",
                 "META-INF/container.xml": '<container><rootfiles><rootfile full-path="OEBPS/book.opf"/></rootfiles>'
                                           "</container>",
                 "OEBPS/book.opf": opf,
                 "OEBPS/one.xhtml": "<html><body><p>chapter one</p></body></html>",
                 "OEBPS/two.xhtml": "<html><body><p>chapter two</p></body></html>"})
    text, title, notes = formats.office_text(book, "epub", 100_000)
    assert (text, title, notes) == ("chapter two\n\nchapter one", "A Book", [])


def test_zip_bomb_is_refused():
    with pytest.raises(DocumentError, match="a zip bomb"):
        formats.office_text(_zip({"word/document.xml": b"\0" * (2 << 20)}), "docx", 100_000)


def test_zip_of_too_many_members_is_refused():
    with pytest.raises(DocumentError, match="10,001 files in the archive"):
        formats.office_text(_zip({str(i): b"" for i in range(10_001)}, zipfile.ZIP_STORED), "docx", 100_000)


def test_bzip2_member_is_refused():
    doc = _zip({"word/document.xml": f"<w:document {W}><w:body/></w:document>"}, zipfile.ZIP_BZIP2)
    with pytest.raises(DocumentError, match="zip method 12"):
        formats.office_text(doc, "docx", 100_000)


def test_an_unclosed_member_is_broken_xml():
    doc = _zip({"word/document.xml": f"<w:document {W}><w:body>{_p('half')}"})
    with pytest.raises(DocumentError, match="word/document.xml: broken xml"):
        formats.office_text(doc, "docx", 100_000)


def test_not_a_zip_is_refused():
    with pytest.raises(DocumentError, match="not a zip archive"):
        formats.office_text(io.BytesIO(b"plain bytes"), "docx", 100_000)


def test_zip_directory_size_reads_the_end_record():
    buf = _zip({"a.txt": "x"})
    assert formats.zip_directory_size(buf) == 51  # one directory entry: 46 fixed bytes and the 5-byte name
    assert formats.zip_directory_size(io.BytesIO(b"no zip")) is None


def test_semicolon_csv_becomes_a_table():
    text, _, _ = formats.office_text(io.BytesIO(b"a;b\n1;2\n"), "csv", 1000)
    assert text == "|a|b|\n|---|---|\n|1|2|"


def test_csv_keeps_the_declared_charset():
    # undeclared, these bytes are guessed as utf-16 (checked 2026-11-24)
    body = io.BytesIO("k,v\nM\u00fcller,\u00d6l\n".encode("cp1252"))
    text, _, _ = formats.office_text(body, "csv", 1000, "text/csv; charset=windows-1252")
    assert text == "|k|v|\n|---|---|\n|M\u00fcller|\u00d6l|"


def test_gunzip_reads_concatenated_members():
    out, why = formats.gunzip(io.BytesIO(gzip.compress(b"one ") + gzip.compress(b"two")), 1000)
    assert (out.read(), why) == (b"one two", "")


def test_gunzip_keeps_what_a_cut_stream_unpacked():
    packed = gzip.compress(bytes(range(256)) * 400)
    out, why = formats.gunzip(io.BytesIO(packed[:len(packed) // 2]), 10 ** 6)
    data = out.read()
    assert data and (bytes(range(256)) * 400).startswith(data)
    assert why.startswith(f"the gzip data breaks after {len(data):,} unpacked bytes")


def test_gunzip_reads_a_member_whose_magic_starts_one_byte_before_a_chunk_end():
    # a stored member of 65,535 bytes leaves the next member's first byte alone in the first 64 kib read
    first = gzip.compress(b"a" * 65_512, compresslevel=0, mtime=0)
    assert len(first) == formats._CHUNK - 1
    out, why = formats.gunzip(io.BytesIO(first + gzip.compress(b"b")), 10 ** 6)
    assert (len(out.read()), why) == (65_513, "")


def test_gunzip_says_the_limit():
    out, why = formats.gunzip(io.BytesIO(gzip.compress(b"x" * 5000)), 100)
    assert len(out.read()) == 100
    assert why == "unpacked up to 100 bytes, the most read from a gzip file"


def test_disposition_name_prefers_filename_star_and_strips_folders():
    assert formats.disposition_name("attachment; filename=\"a.txt\"; filename*=UTF-8''%C3%A4.csv") == "\u00e4.csv"
    assert formats.disposition_name('attachment; filename="C:\\\\docs\\\\report.xlsx"') == "report.xlsx"
    assert formats.disposition_name("") == ""


def test_office_kind_by_bytes():
    head = _docx().getvalue()[:4096]
    assert formats.office_kind("application/octet-stream", "https://example.com/download.php?id=5", head, "") == "docx"
    odt = _zip({"mimetype": "application/vnd.oasis.opendocument.text"}, zipfile.ZIP_STORED).getvalue()
    assert formats.office_kind("application/zip", "https://example.com/x", odt, "") == "odt"
    assert formats.office_kind("text/plain", "https://example.com/x", b"", "r.csv") == "csv"
    assert formats.office_kind("text/html", "https://example.com/a.docx", b"", "") is None


def test_sitemap_reads_cdata_entities_and_the_root():
    urlset = ('<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
              "<url><loc><![CDATA[https://example.com/a?x=1&y=2]]></loc><lastmod>2026-01-01</lastmod></url>"
              "<url><loc>https://example.com/b?x=1&amp;y=2</loc></url></urlset>")
    assert formats.sitemap(urlset) == ("urlset", [("https://example.com/a?x=1&y=2", "2026-01-01"),
                                                  ("https://example.com/b?x=1&y=2", "")])
    index = ("\ufeff\n<!--" + "x" * 3000 + '--><sm:sitemapindex xmlns:sm="http://www.sitemaps.org/schemas/sitemap/0.9">'
             "<sm:sitemap><sm:loc>https://example.com/s1.xml</sm:loc></sm:sitemap></sm:sitemapindex>")
    assert formats.sitemap(index) == ("sitemapindex", [("https://example.com/s1.xml", "")])
    assert formats.sitemap("<html></html>") is None


def test_sitemap_keeps_entries_before_a_break():
    cut = '<urlset><url><loc>https://example.com/a</loc></url><url><loc>https://example.com/b'
    assert formats.sitemap(cut) == ("urlset", [("https://example.com/a", "")])


def test_feed_resolves_xml_base_and_prefers_alternate():
    rss = ('<rss version="2.0"><channel xml:base="https://example.com/blog/"><item><title>One</title>'
           "<link>post/1</link><pubDate>Mon, 05 Jan 2026 10:00:00 +0000</pubDate>"
           "<description>&lt;p&gt;hi &lt;b&gt;there&lt;/b&gt;&lt;/p&gt;</description></item></channel></rss>")
    assert formats.feed(rss, "https://example.com/feed") == [
        {"title": "One", "url": "https://example.com/blog/post/1", "date": "2026-01-05T10:00:00+00:00",
         "summary": "hi there"}]
    atom = ('<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>Two</title>'
            '<link rel="self" href="https://example.com/self"/><link rel="alternate" href="/two"/>'
            "<updated>2026-02-01T00:00:00Z</updated></entry></feed>")
    item = formats.feed(atom, "https://example.com/atom.xml")[0]
    assert (item["url"], item["date"]) == ("https://example.com/two", "2026-02-01T00:00:00+00:00")
    assert formats.feed("<html/>") is None


def test_json_feed_reads_version_1_1():
    data = {"version": "https://jsonfeed.org/version/1.1",
            "items": [{"id": "1", "url": "/p/1", "title": "T", "content_text": "body"}]}
    assert formats.json_feed(data, "https://example.com/feed.json") == [
        {"title": "T", "url": "https://example.com/p/1", "date": "", "summary": "body"}]
    assert formats.json_feed({"items": []}) is None


def test_structured_finds_jsonld_next_data_and_window_state():
    html = ('<html><head><title>Page</title><meta property="og:title" content="OG">'
            '<script type="application/ld+json">{"@type": "Product", "name": "lamp"}</script>'
            '<script type="application/ld+json">{"broken": ,}</script>'
            '<script id="__NEXT_DATA__" type="application/json">{"props": {"n": 1}}</script>'
            "<script>window.__INITIAL_STATE__ = {\"cart\": [1, 2]}; start();</script>"
            "</head><body></body></html>")
    data = formats.structured(html, 10_000)
    assert data == {"jsonld": [{"@type": "Product", "name": "lamp"}], "opengraph": {"og:title": "OG"},
                    "meta": {"title": "Page"},
                    "embedded": {"__NEXT_DATA__": {"props": {"n": 1}}, "__INITIAL_STATE__": {"cart": [1, 2]}}}


def test_structured_counts_scripts_past_the_json_budget_and_cuts_parts():
    html = ('<script type="application/ld+json">[{"a": "' + "x" * 50 + '"}, {"b": 1}]</script>'
            '<script id="big" type="application/json">[' + "1," * 100 + "1]</script>")
    assert formats.structured(html, 40, json_chars=100) == {
        "cut": ["jsonld: 2 of 2 entries left out, past 40 characters of json"],
        "skipped": "1 scripts not read: past the 100 characters of json read from one page"}


def test_link_words_counts_link_texts_only():
    html = '<p>plain words</p><a href="/x">open menu</a> <a href="/y">menu</a><a>no href</a>'
    assert formats.link_words(html) == {"open": 1, "menu": 2}


def test_structured_skips_state_names_inside_json_already_read():
    # the second name sits in a string of the first value; the fourth in a
    # value that broke at foo
    html = '<script>window.__A__ = ["window.__B__ = 1"]; window.__C__ = ["window.__D__ = 2", foo]</script>'
    assert formats.structured(html) == {"embedded": {"__A__": ["window.__B__ = 1"]}}


def test_disposition_name_of_a_folder_is_none():
    assert formats.disposition_name('attachment; filename="a/.."') == ""
    assert formats.disposition_name("attachment; filename*=UTF-8''%2E%2E") == ""


def test_zip_errors_past_zipfile_own_are_document_errors():
    data = _docx().getvalue()
    version = bytearray(data)
    version[data.rfind(b"PK\x01\x02") + 6] = 0xFF  # the version needed to extract: 25.5
    with pytest.raises(DocumentError, match=r"a broken zip archive \(zip file version 25.5\)"):
        formats.office_text(io.BytesIO(bytes(version)), "docx", 1000)
    seek = bytearray(data)
    end = data.rfind(b"PK\x05\x06") + 16  # the directory's offset, 5000 past where it starts
    seek[end:end + 4] = (int.from_bytes(data[end:end + 4], "little") + 5000).to_bytes(4, "little")
    with pytest.raises(DocumentError, match="word/document.xml: negative seek value -5000"):
        formats.office_text(io.BytesIO(bytes(seek)), "docx", 1000)


def _book(*sheets):
    return _zip({
        "xl/workbook.xml": f"<workbook {S} {R}><sheets>"
                           + "".join(f'<sheet name="{name}" r:id="r{i}"/>' for i, (name, _) in enumerate(sheets))
                           + "</sheets></workbook>",
        "xl/_rels/workbook.xml.rels": _rels(*((f"r{i}", "worksheet", f"worksheets/{name}.xml")
                                              for i, (name, _) in enumerate(sheets))),
        **{f"xl/worksheets/{name}.xml": f"<worksheet {S}><sheetData>"
           + "".join(f"<row><c><v>{v}</v></c></row>" for v in values) + "</sheetData></worksheet>"
           for name, values in sheets},
    })


def test_xlsx_sheets_share_one_element_budget(monkeypatch):
    # each sheet: worksheet, sheetData and 3 elements a row
    monkeypatch.setattr(formats, "BOOK_MAX_ELEMENTS", 20)
    text, _, notes = formats.office_text(_book(("a", (1, 2, 3)), ("b", (4, 5, 6)), ("c", (7,))), "xlsx", 100_000)
    assert text == "## a\n|1|\n|---|\n|2|\n|3|\n\n## b\n|4|\n|---|\n|5|"
    assert notes == ["sheet 'b': the first 2 rows (the workbook's sheets past 20 xml elements)",
                     "sheets not read: 'c' (the sheets before came to 21 xml elements, past the cap of 20)"]


# -- xlsb ------------------------------------------------------------------------------------

def _brt(kind, data=b""):
    """a biff12 record: its type and size in 7-bit groups, the top bit saying more follow."""
    head = bytearray()
    for value, width in ((kind, 2), (len(data), 4)):
        for _ in range(width):
            head.append((value & 0x7F) | (0x80 if value > 0x7F else 0))
            value >>= 7
            if not value:
                break
    return bytes(head) + data


def _wstr(text):
    return len(text).to_bytes(4, "little") + text.encode("utf-16-le")


def _xcell(kind, col, value=b"", style=0):
    return _brt(kind, col.to_bytes(4, "little") + style.to_bytes(3, "little") + b"\0" + value)


def _xlsb(*rows, sheet_head=bytes(8)):
    """an xlsb: sheet "data" (its rows of cell records), a chart sheet "plot", shared strings, and a date
    format at cell format 1."""
    book = (_brt(153, bytes(12))  # the workbook's properties: dates from 1900
            + _brt(156, sheet_head + _wstr("rId1") + _wstr("data"))
            + _brt(156, sheet_head + _wstr("rId2") + _wstr("plot")))
    sheet = _brt(148, bytes(4) + (len(rows) - 1).to_bytes(4, "little") + bytes(8))  # its last row counts from 0
    for cells in rows:
        sheet += _brt(0, bytes(17)) + b"".join(cells)
    strings = b"".join(_brt(19, b"\0" + _wstr(s)) for s in ("name", "Größe"))
    styles = (_brt(44, (164).to_bytes(2, "little") + _wstr('yyyy\\-mm\\-dd;@')) + _brt(617)
              + _brt(47, bytes(4) + bytes(12)) + _brt(47, bytes(2) + (164).to_bytes(2, "little") + bytes(12))
              + _brt(618))
    return _zip({"xl/workbook.bin": book,
                 "xl/_rels/workbook.bin.rels": _rels(("rId1", "worksheet", "worksheets/sheet1.bin"),
                                                     ("rId2", "chartsheet", "chartsheets/sheet1.bin"),
                                                     ("rId3", "sharedStrings", "sharedStrings.bin"),
                                                     ("rId4", "styles", "styles.bin")),
                 "xl/worksheets/sheet1.bin": sheet, "xl/sharedStrings.bin": strings, "xl/styles.bin": styles})


def test_xlsb_reads_every_kind_of_cell_and_dates():
    row1 = [_xcell(7, 0, (0).to_bytes(4, "little")), _xcell(7, 1, (1).to_bytes(4, "little")),
            _xcell(6, 2, _wstr("inline")), _xcell(62, 3, b"\0" + _wstr("rich"))]
    row2 = [_xcell(2, 0, ((42 << 2) | 2).to_bytes(4, "little")),  # an rk integer
            _xcell(2, 1, ((1234 << 2) | 3).to_bytes(4, "little")),  # an rk integer over 100
            _xcell(2, 2, (struct.unpack("<Q", struct.pack("<d", 0.5))[0] >> 32).to_bytes(4, "little")),  # an rk double
            _xcell(5, 3, struct.pack("<d", 45000.0), style=1),  # a date
            _xcell(4, 4, b"\x01"), _xcell(3, 5, b"\x07"), _xcell(9, 6, struct.pack("<d", 2.5) + bytes(2)),
            _xcell(8, 7, _wstr("cached") + bytes(2)), _xcell(1, 8), _xcell(5, 70, struct.pack("<d", 1.0))]
    data = _xlsb(row1, row2)
    head = data.getvalue()[:4096]
    assert formats.office_kind("application/octet-stream", "https://example.com/get?id=9", head) == "xlsb"
    assert formats.office_kind("application/vnd.ms-excel.sheet.binary.macroEnabled.12", "https://example.com/x", b"") \
        == "xlsb"
    text, _, notes = formats.office_text(data, "xlsb", 10_000)
    assert text == ("## data\n|name|Größe|inline|rich|||||\n|---|---|---|---|---|---|---|---|\n"
                    "|42|12.34|0.5|2023-03-15|TRUE|#DIV/0!|2.5|cached|\n\n## plot\n(a chart or macro sheet, not read)")
    assert notes == ["sheet 'data': the first 64 columns"]


def test_xlsb_reads_an_excel_2007_beta_sheet_record_and_keeps_rows_before_a_cut():
    # excel 2007 beta 2 wrote 4 bytes more before a sheet record's strings (apache poi's Simple.xlsb)
    data = _xlsb([_xcell(6, 0, _wstr("first"))], [_xcell(6, 0, _wstr("second"))], sheet_head=bytes(12))
    assert formats.office_text(data, "xlsb", 10_000)[0].startswith("## data\n|first|\n|---|\n|second|\n\n## plot")
    with zipfile.ZipFile(data) as zf:
        members = {name: zf.read(name) for name in zf.namelist()}
    members["xl/worksheets/sheet1.bin"] = members["xl/worksheets/sheet1.bin"][:-3]  # the last record cut short
    text, _, notes = formats.office_text(_zip(members), "xlsb", 10_000)
    assert text.startswith("## data\n|first|\n|---|\n\n## plot")
    assert notes == ["sheet 'data': the first 1 rows of 2 (xl/worksheets/sheet1.bin: a record cut short)"]


def test_epub_chapters_share_one_byte_budget(monkeypatch):
    monkeypatch.setattr(formats, "EPUB_MAX_BYTES", 100)
    opf = ('<package xmlns="http://www.idpf.org/2007/opf"><manifest>'
           + "".join(f'<item id="c{i}" href="{i}.xhtml"/>' for i in range(3))
           + "</manifest><spine>" + "".join(f'<itemref idref="c{i}"/>' for i in range(3)) + "</spine></package>")
    book = _zip({"META-INF/container.xml": '<container><rootfiles><rootfile full-path="book.opf"/></rootfiles>'
                                           "</container>",
                 "book.opf": opf,
                 **{f"{i}.xhtml": f"<html><body><p>chapter {i}</p></body></html>" for i in range(3)}})
    text, _, notes = formats.office_text(book, "epub", 100_000)
    assert text == "chapter 0\n\nchapter 1"
    assert notes == ["chapters from 'c2' on not read: past 100 bytes of chapters"]


def _docx_of(body):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("word/document.xml", f"<w:document {W}><w:body>{body}</w:body></w:document>")
    return buf


# -- formats -----------------------------------------------------------------------------

def test_one_huge_text_node_is_cut_while_it_streams(monkeypatch):
    # the parser held a whole text node until it ended: 800 mib in one <w:t>
    monkeypatch.setattr(formats, "XML_MAX_NODE", 1000)
    monkeypatch.setattr(formats, "_CHUNK", 256)
    doc = _docx_of("<w:p><w:r><w:t>hello</w:t></w:r></w:p><w:p><w:r><w:t>" + "x" * 5000 + "</w:t></w:r></w:p>")
    text, _, notes = formats.office_text(doc, "docx", 100_000)
    assert text == "hello"
    assert notes == ["cut: word/document.xml: one xml node runs past 1,000 bytes"]


def test_a_csv_cell_past_the_field_limit_keeps_the_rows_before_it():
    body = b"a,b\n1,2\n3," + b"x" * 140_000 + b"\n5,6\n"
    text, _, notes = formats.office_text(io.BytesIO(body), "csv", 100_000)
    assert text == "|a|b|\n|---|---|\n|1|2|"
    assert notes == ["rows from line 3 on not read: field larger than field limit (131072)"]


def test_sitemap_and_feed_say_why_they_stopped():
    stopped = []
    cut = '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"><url><loc>https://example.com/a</loc></url><url><loc>x'
    assert formats.sitemap(cut, stopped=stopped) == ("urlset", [("https://example.com/a", "")])
    assert stopped == ["broken xml (no element found: line 1, column 114)"]
    stopped = []
    broken = "<rss><channel><item><title>one</title><link>https://example.com/1</link></item><item>&nbsp;</item>"
    assert [i["url"] for i in formats.feed(broken, stopped=stopped)] == ["https://example.com/1"]
    assert stopped == ["broken xml (undefined entity: line 1, column 85)"]
    whole = []
    formats.sitemap('<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"></urlset>', stopped=whole)
    assert whole == []


# -- pdfs --------------------------------------------------------------------------------

def test_a_pdf_whose_info_breaks_keeps_its_text(monkeypatch):
    class Page:
        def extract_text(self):
            return "page one"

    class Reader:
        is_encrypted, pages, resolved_objects, attachments = False, [Page()], {}, {}

        def __init__(self, source):
            pass

        def get_fields(self):
            return None

        @property
        def metadata(self):
            raise KeyError("/Info")

    monkeypatch.setattr(pdftext, "PdfReader", Reader)
    assert pdftext.pdf_text(b"%PDF", 10) == ("page one", "", ["the pdf's title could not be read (KeyError)"], True)


def test_every_page_of_a_pdf_is_read_with_jbig2_off_and_the_cache_emptied(monkeypatch):
    configured, cleared, read = [], [], []

    @contextlib.contextmanager
    def apply_configuration(**kw):
        configured.append(kw)
        yield

    class Counting(dict):
        def clear(self):
            cleared.append(len(read))
            super().clear()

    class Reader(PdfReader):
        def __init__(self, *a, **kw):
            super().__init__(*a, **kw)
            self.resolved_objects = Counting(self.resolved_objects)

    extract = PageObject.extract_text

    def counted(self, *a, **kw):
        read.append(1)
        return extract(self, *a, **kw)

    monkeypatch.setattr(pdftext, "apply_configuration", apply_configuration)
    monkeypatch.setattr(pdftext, "PdfReader", Reader)
    monkeypatch.setattr(PageObject, "extract_text", counted)
    text, _, notes, whole = pdftext.pdf_text(make_pdf([f"page {i}" for i in range(60)]), 30)
    assert whole and notes == [] and text.split("\n\n")[-1] == "page 59"
    assert configured == [{"jbig2dec_binary": None}] and cleared == [25, 50]


# -- documents read whole: rtf, eml, mht, ipynb ------------------------------------------

def test_rtf_reads_text_code_pages_unicode_fields_and_cells():
    rtf = (rb"{\rtf1\ansi\ansicpg1252{\fonttbl{\f0 Arial;}{\f1\fcharset204 Arial Cyr;}}{\*\generator Word;}"
           rb"{\info{\title Not text}}\f0 Caf\'e9 cr\'e8me\par {\f1 \'cf\'f0\'e8\'e2\'e5\'f2}\par "
           rb"\uc1\u8364?uro and \u-10179?\u-8704?\par {\pict\pngblip 89504e470d0a}"
           rb"{\field{\*\fldinst HYPERLINK \"https://example.com\"}{\fldrslt the link}}\par "
           rb"A1\cell B1\cell\row}")
    text, _, notes = formats.office_text(io.BytesIO(rtf), "rtf", 1000)
    assert text == ("Café crème\n\nПривет\n\n€uro and \U0001f600\n\n"
                    "the link\n\nA1 | B1")
    assert notes == []


def test_rtf_that_is_not_rtf_is_refused():
    with pytest.raises(DocumentError, match="not an rtf file"):
        formats.office_text(io.BytesIO(b"plain text"), "rtf", 1000)


def _mail():
    message = EmailMessage()
    message["From"], message["To"], message["Subject"] = "alice@example.com", "carol@example.com", "Quarterly figures"
    message["Date"] = "Mon, 05 Jan 2026 10:00:00 +0000"
    message.set_content("The figures are attached.\nRegards")
    message.add_alternative("<html><body><p>The figures are <b>attached</b>.</p></body></html>", subtype="html")
    message.add_attachment(b"%PDF-1.4 tiny", maintype="application", subtype="pdf", filename="figures.pdf")
    return message.as_bytes()


def test_eml_reads_headers_plain_body_and_attachment_names():
    text, title, _ = formats.office_text(io.BytesIO(_mail()), "eml", 10_000)
    assert title == "Quarterly figures"
    assert text == ("From: alice@example.com\nTo: carol@example.com\nDate: Mon, 05 Jan 2026 10:00:00 +0000\n"
                    "Subject: Quarterly figures\n\nThe figures are attached.\nRegards\n\n## attachments\n"
                    "- figures.pdf (application/pdf, 13 bytes)")


def test_mht_reads_the_page():
    mht = (b"MIME-Version: 1.0\r\nContent-Type: multipart/related; boundary=\"b\"; type=\"text/html\"\r\n\r\n--b\r\n"
           b"Content-Type: text/html; charset=\"utf-8\"\r\nContent-Transfer-Encoding: quoted-printable\r\n"
           b"Content-Location: https://example.com/page\r\n\r\n<html><head><title>Saved page</title></head><body>"
           b"<p>Gr=C3=BC=C3=9Fe aus Bern</p></body></html>\r\n--b\r\nContent-Type: image/png\r\n"
           b"Content-Transfer-Encoding: base64\r\nContent-Location: https://example.com/a.png\r\n\r\niVBORw0KGgo=\r\n"
           b"--b--\r\n")
    assert formats.office_kind("", "https://example.com/saved.mht", b"MIME-Version: 1.0") == "mht"
    text, title, _ = formats.office_text(io.BytesIO(mht), "mht", 10_000)
    assert (text, title) == ("Grüße aus Bern", "Saved page")


def test_ipynb_reads_cells_and_outputs():
    nb = {"nbformat": 4, "metadata": {"kernelspec": {"language": "python"}},
          "cells": [{"cell_type": "markdown", "source": ["# Fit\n", "A line fit."]},
                    {"cell_type": "code", "source": "import numpy as np\nnp.polyfit(x, y, 1)",
                     "outputs": [{"output_type": "stream", "text": ["fitting\n"]},
                                 {"output_type": "execute_result", "data": {"text/plain": "array([2., 1.])",
                                                                            "image/png": "iVBORw0KGgo="}},
                                 {"output_type": "error", "ename": "ValueError", "evalue": "bad x"}]}]}
    assert formats.office_kind("application/json", "https://example.com/fit.ipynb", b"") == "ipynb"
    text, title, _ = formats.office_text(io.BytesIO(json.dumps(nb).encode()), "ipynb", 10_000)
    assert title == "Fit"
    assert text == ("# Fit\nA line fit.\n\n```python\nimport numpy as np\nnp.polyfit(x, y, 1)\n```\n\noutput:\nfitting"
                    "\n\noutput:\narray([2., 1.])\n\noutput:\nValueError: bad x")


def test_a_notebook_past_its_cap_is_refused(monkeypatch):
    monkeypatch.setattr(formats, "NOTEBOOK_MAX_BYTES", 100)
    with pytest.raises(DocumentError, match="a ipynb file past 0 mb"):
        formats.office_text(io.BytesIO(b"{" + b" " * 200 + b"}"), "ipynb", 1000)


# -- xps -------------------------------------------------------------------------------------

XPS = 'xmlns="http://schemas.microsoft.com/xps/2005/06"'


def _xps_page(*runs):
    glyphs = "".join(f'<Glyphs OriginX="{x}" OriginY="{y}" UnicodeString="{t}"/>' for x, y, t in runs)
    return f'<FixedPage {XPS} Width="816" Height="1056">{glyphs}</FixedPage>'


def test_xps_reads_pages_in_the_document_order():
    xps = _zip({
        "_rels/.rels": '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                       '<Relationship Id="r0" Type="http://schemas.microsoft.com/xps/2005/06/fixedrepresentation" '
                       'Target="/FixedDocSeq.fdseq"/></Relationships>',
        "FixedDocSeq.fdseq": f'<FixedDocumentSequence {XPS}><DocumentReference Source="Documents/1/FixedDoc.fdoc"/>'
                             "</FixedDocumentSequence>",
        "Documents/1/FixedDoc.fdoc": f'<FixedDocument {XPS}><PageContent Source="Pages/2.fpage"/>'
                                     '<PageContent Source="Pages/1.fpage"/></FixedDocument>',
        "Documents/1/Pages/1.fpage": _xps_page((96, 100, "second page"), (96, 120, "{}{braces}")),
        "Documents/1/Pages/2.fpage": _xps_page((96, 100, "Annual"), (160, 100, "report"), (96, 130, "2026")),
    })
    head = xps.getvalue()[:4096]
    assert formats.office_kind("application/octet-stream", "https://example.com/get?id=1", head) == "xps"
    text, _, notes = formats.office_text(xps, "xps", 10_000)
    assert (text, notes) == ("## page 1\nAnnual report\n2026\n\n## page 2\nsecond page\n{braces}", [])


# -- ole2: doc, ppt, xls, hwp ----------------------------------------------------------------

def _le(value, size=4):
    return value.to_bytes(size, "little")


def _ole2(streams):
    """an ole2 compound file holding `streams` (name: bytes; "a/b" is stream b in storage a),
    each padded to 4096 bytes so that it lives in the big sectors."""
    sector, end, free, fat_mark = 512, 0xFFFFFFFE, 0xFFFFFFFF, 0xFFFFFFFD
    data, fat, starts = b"", [], {}
    for name, body in streams.items():
        body = body.ljust(max(4096, -(-len(body) // sector) * sector), b"\0")
        first, count = len(data) // sector, len(body) // sector
        fat += [first + i + 1 for i in range(count - 1)] + [end]
        starts[name] = (first, len(body))
        data += body
    storages = sorted({name.split("/")[0] for name in streams if "/" in name})
    entries = [("Root Entry", 5, end, 0), *[(s, 1, 0, 0) for s in storages],
               *[(name.split("/")[-1], 2, *starts[name]) for name in streams]]
    parents = [None, *[0] * len(storages),
               *[(1 + storages.index(n.split("/")[0])) if "/" in n else 0 for n in streams]]
    children = {i: [j for j, p in enumerate(parents) if p == i] for i in range(len(entries))}
    directory = b""
    for i, (name, kind, start, size) in enumerate(entries):
        siblings = children[parents[i]] if parents[i] is not None else [i]
        at = siblings.index(i)
        right = siblings[at + 1] if at + 1 < len(siblings) else free
        child = children[i][0] if children[i] else free
        encoded = (name + "\0").encode("utf-16-le")
        directory += (encoded.ljust(64, b"\0") + _le(len(encoded), 2) + bytes([kind, 1]) + _le(free) + _le(right)
                      + _le(child) + bytes(36) + _le(start) + _le(size, 8))
    directory = directory.ljust(-(-len(directory) // sector) * sector, b"\0")
    dir_first, dir_count = len(data) // sector, len(directory) // sector
    fat += [dir_first + i + 1 for i in range(dir_count - 1)] + [end]
    data += directory
    fat_count = -(-(len(fat) + 1) // 127)
    fat_first = len(data) // sector
    fat += [fat_mark] * fat_count
    fat_bytes = b"".join(_le(v) for v in fat).ljust(fat_count * sector, b"\xff")
    difat = [fat_first + i for i in range(fat_count)] + [free] * (109 - fat_count)
    header = (formats.OLE2_MAGIC + bytes(16) + _le(0x3E, 2) + _le(3, 2) + b"\xfe\xff" + _le(9, 2) + _le(6, 2)
              + bytes(6) + _le(0) + _le(fat_count) + _le(dir_first) + bytes(4) + _le(4096) + _le(end) + _le(0)
              + _le(end) + _le(0) + b"".join(_le(v) for v in difat))
    return io.BytesIO(header + data + fat_bytes)


def _word(pieces, ccp_text, ccp_ftn=0):
    """a WordDocument stream and its 1Table: `pieces` are (text, whether 8-bit) in order."""
    word = bytearray(0x800)
    word[0:2] = _le(0xA5EC, 2)
    word[0x0A:0x0C] = _le(0x0200, 2)  # the table stream is 1Table
    word[0x4C:0x50], word[0x50:0x54] = _le(ccp_text), _le(ccp_ftn)
    cps, pcds = [0], b""
    for text, compressed in pieces:
        at = len(word)
        word += text.encode("cp1252" if compressed else "utf-16-le")
        pcds += bytes(2) + _le((at * 2) | 0x40000000 if compressed else at) + bytes(2)
        cps.append(cps[-1] + len(text))
    plc = b"".join(_le(c) for c in cps) + pcds
    clx = b"\x01" + _le(3, 2) + b"abc" + b"\x02" + _le(len(plc)) + plc  # a property modifier, then the piece table
    word[0x1A2:0x1A6], word[0x1A6:0x1AA] = _le(0), _le(len(clx))
    return {"WordDocument": bytes(word), "1Table": clx}


def test_doc_reads_its_pieces_fields_cells_and_footnotes():
    body = "Grüße\r\x13 HYPERLINK \"https://example.com\" \x14the link\x15 here\rA1\x07B1\x07\x07"
    doc = _ole2(_word([(body[:10], False), (body[10:], True), ("a footnote\r", True)], len(body), 11))
    assert formats.office_kind("application/octet-stream", "https://example.com/x", doc.getvalue()[:4096]) == "doc"
    text, _, notes = formats.office_text(doc, "doc", 10_000)
    assert text == "Grüße\n\nthe link here\n\nA1 | B1\n\n## footnotes\na footnote"
    assert notes == []


def test_an_encrypted_doc_is_refused():
    streams = _word([("secret", True)], 6)
    word = bytearray(streams["WordDocument"])
    word[0x0A:0x0C] = _le(0x0300, 2)
    streams["WordDocument"] = bytes(word)
    with pytest.raises(DocumentError, match="an encrypted doc"):
        formats.office_text(_ole2(streams), "doc", 1000)


def _record(kind, body=b"", instance=0, container=False):
    return _le((instance << 4) | (0xF if container else 0), 2) + _le(kind, 2) + _le(len(body)) + body


def _chars(text):
    return _record(0x0FA0, text.encode("utf-16-le"))


def test_ppt_reads_slides_in_order_with_their_boxes_then_notes():
    # slide 2's record comes first in the stream; the persist directory says which record is which slide
    slides = _record(0x0FF0, _record(0x03F3, _le(1) + bytes(16)) + _chars("Title one\rsub line")
                     + _record(0x03F3, _le(2) + bytes(16)) + _record(0x0FA8, b"Second slide"), container=True)
    masters = _record(0x0FF0, _record(0x03F3, bytes(20)) + _chars("master text"), instance=1, container=True)
    head = _record(0x03E8, slides + masters, container=True) + _record(0x03F8, _chars("Click to edit"), container=True)
    second, first = _record(0x03EE, _chars("B box"), container=True), _record(0x03EE, _chars("A box"), container=True)
    loose = _record(0x03EE, _chars("Loose box"), container=True)
    directory = _record(0x1772, _le(1 | (2 << 20)) + _le(len(head) + len(second)) + _le(len(head)))
    stream = head + second + first + loose + _record(0x03F0, _chars("Say hello"), container=True) + directory
    text, _, _ = formats.office_text(_ole2({"PowerPoint Document": stream}), "ppt", 10_000)
    assert text == ("## slide 1\nTitle one\nsub line\nA box\n\n## slide 2\nSecond slide\nB box\n\n"
                    "## more text on the slides\nLoose box\n\n## speaker notes\nSay hello")


def _biff(kind, body):
    return _le(kind, 2) + _le(len(body), 2) + body


def _bof(kind):
    return _biff(0x0809, _le(0x0600, 2) + _le(kind, 2) + bytes(12))


def _xf(number_format):
    return _biff(0x00E0, bytes(2) + _le(number_format, 2) + bytes(16))


def _cell(row, col, xf):
    return _le(row, 2) + _le(col, 2) + _le(xf, 2)


def _xls_book():
    """a biff8 workbook: sheet "data" with a header row of shared strings, a number and a date."""
    sst = _biff(0x00FC, _le(2) * 2 + b"\x04\x00\x00name" + b"\x04\x00\x00when")
    sheet = (_bof(0x0010) + _biff(0x0200, _le(0) + _le(2) + _le(0, 2) + _le(2, 2) + bytes(2))
             + _biff(0x00FD, _cell(0, 0, 0) + _le(0)) + _biff(0x00FD, _cell(0, 1, 0) + _le(1))
             + _biff(0x0203, _cell(1, 0, 0) + struct.pack("<d", 42.0))
             + _biff(0x0203, _cell(1, 1, 16) + struct.pack("<d", 45000.0)) + _biff(0x000A, b""))

    def head(sheet_at):
        return (_bof(0x0005) + _biff(0x0042, _le(1200, 2)) + _biff(0x0031, bytes(14) + b"\x05\x00Arial") * 5
                + _xf(0) * 16 + _xf(14) + _biff(0x0085, _le(sheet_at) + b"\x00\x00\x04\x00data") + sst
                + _biff(0x000A, b""))
    return {"Workbook": head(len(head(0))) + sheet}


def test_xls_reads_sheets_with_shared_strings_and_dates():
    text, _, notes = formats.office_text(_ole2(_xls_book()), "xls", 10_000)
    assert (text, notes) == ("## data\n|name|when|\n|---|---|\n|42|2023-03-15|", [])


def _hwp_para(text):
    units = text.encode("utf-16-le")
    return _le(0x43 | (len(units) << 20)) + units


def test_hwp_reads_paragraphs_without_control_codes():
    header = b"HWP Document File".ljust(32, b"\0") + bytes([0, 0, 1, 5]) + _le(1)  # its sections are packed
    tab = "\t" + "\0" * 7  # a tab takes eight code units
    control = "\x0b" + "gso " + "\0" * 3  # an object's control: eight code units, no text
    section = _le(0x42) + _hwp_para("한국어" + tab + "문서\r") + _hwp_para(control + "second\r")
    packer = zlib.compressobj(9, zlib.DEFLATED, -15)
    body = packer.compress(section) + packer.flush()
    hwp = _ole2({"FileHeader": header.ljust(256, b"\0"), "BodyText/Section0": body})
    text, _, _ = formats.office_text(hwp, "hwp", 10_000)
    assert text == "한국어 문서\n\nsecond"
    # korea's e-government framework serves every download as application/x-msdownload (FileDown.do on
    # mois.go.kr, 2026-11-28), and fetch refused it unread
    url = "https://example.com/cmm/fms/FileDown.do?atchFileId=FILE_1&fileSn=0"
    page = fetch._document(url, url, 200, "application/x-msdownload", hwp.getvalue(), "", False)
    assert (page.kind, page.text, page.error) == ("document", "한국어 문서\n\nsecond", "")


def _hwp_record(tag, level, body):
    return _le(tag | level << 10 | len(body) << 20) + body


def _hwp_cell(row, col, *paragraphs):
    """a table cell: its list header at the table's level (paragraphs, then 2 bytes, its properties, then its
    column and row, as a ministry's file has them, 2026-11-28), its paragraphs a level deeper."""
    head = _le(len(paragraphs), 2) + bytes(2) + _le(0x04000020) + _le(col, 2) + _le(row, 2) + _le(1, 2) * 2 + bytes(18)
    return _hwp_record(0x48, 2, head) + b"".join(_hwp_record(0x42, 2, bytes(22)) + _hwp_record(0x43, 3, p.encode("utf-16-le"))
                                                 for p in paragraphs)


def test_hwp_tables_become_markdown_tables():
    # a ministry's press release (mois.go.kr, 2026-11-28): its schedule's cells came out one paragraph each
    table = _hwp_record(0x4D, 2, _le(0x04000006) + _le(2, 2) + _le(3, 2) + bytes(16))
    inner = _hwp_record(0x47, 3, b" lbt") + _hwp_record(0x4D, 4, _le(0) + _le(1, 2) + _le(2, 2) + bytes(16))
    inner += _hwp_record(0x48, 4, _le(1, 2) + bytes(6) + _le(0, 2) + _le(0, 2) + bytes(22)) + \
        _hwp_record(0x43, 5, "in".encode("utf-16-le"))
    inner += _hwp_record(0x48, 4, _le(1, 2) + bytes(6) + _le(1, 2) + _le(0, 2) + bytes(22)) + \
        _hwp_record(0x43, 5, "side".encode("utf-16-le"))
    section = (_hwp_record(0x42, 0, bytes(22)) + _hwp_record(0x43, 1, "Before the table\r".encode("utf-16-le"))
               + _hwp_record(0x47, 1, b" lbt") + table
               + _hwp_cell(0, 0, "시 간") + _hwp_cell(0, 1, "주요 내용") + _hwp_cell(0, 2, "비 고")
               + _hwp_cell(1, 0, "11:30～11:33") + _hwp_cell(1, 1, "▸개회", "(국민의례)")
               + _hwp_record(0x48, 2, _le(1, 2) + bytes(6) + _le(2, 2) + _le(1, 2) + bytes(22)) + inner
               + _hwp_record(0x42, 0, bytes(22)) + _hwp_record(0x43, 1, "After it\r".encode("utf-16-le")))
    header = b"HWP Document File".ljust(32, b"\0") + bytes([0, 0, 1, 5]) + _le(0)  # its sections unpacked
    hwp = _ole2({"FileHeader": header.ljust(256, b"\0"), "BodyText/Section0": section})
    text, _, _ = formats.office_text(hwp, "hwp", 10_000)
    assert text == ("Before the table\n\n|시 간|주요 내용|비 고|\n|---|---|---|\n|11:30～11:33|▸개회 (국민의례)|in side|"
                    "\n\nAfter it")


HWPX_NS = ('xmlns:hs="http://www.hancom.co.kr/hwpml/2011/section" '
           'xmlns:hp="http://www.hancom.co.kr/hwpml/2011/paragraph"')


def _hwpx_p(*runs):
    """a paragraph of runs, each run's xml as given."""
    return '<hp:p paraPrIDRef="0">' + "".join(f'<hp:run charPrIDRef="0">{r}</hp:run>' for r in runs) + "</hp:p>"


def _hwpx_cell(row, col, *paragraphs, span=(1, 1)):
    return (f'<hp:tc><hp:subList vertAlign="CENTER">{"".join(paragraphs)}</hp:subList>'
            f'<hp:cellAddr colAddr="{col}" rowAddr="{row}"/><hp:cellSpan colSpan="{span[0]}" rowSpan="{span[1]}"/></hp:tc>')


def _hwpx_table(*rows):
    return '<hp:tbl rowCnt="9" colCnt="9"><hp:sz width="1"/>' + "".join(f"<hp:tr>{r}</hp:tr>" for r in rows) + "</hp:tbl>"


def _hwpx_file(sections):
    """an hwpx package as Hancom writes one: its mimetype member first and stored, which is what tells it by its
    bytes, then the sections {number: paragraphs' xml}."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(zipfile.ZipInfo("mimetype"), "application/hwp+zip", zipfile.ZIP_STORED)
        zf.writestr("Contents/content.hpf", "<opf:package xmlns:opf='http://www.idpf.org/2007/opf/'><opf:metadata>"
                                            "<opf:title>ㅇㅇ지주</opf:title></opf:metadata></opf:package>")
        for number, body in sections.items():
            zf.writestr(f"Contents/section{number}.xml", f"<hs:sec {HWPX_NS}>{body}</hs:sec>")
    return buf


def test_hwpx_reads_paragraphs_tables_and_what_they_anchor_in_section_order():
    # shaped as the financial services commission's releases of 2026-11-26 and 27 are: a run's hp:t holds
    # inline marks, a table's cells their addresses, a merged cell spans; an object's sub-list holds its paragraphs
    note = '<hp:ctrl><hp:footNote number="1"><hp:subList><hp:p><hp:run><hp:t>* 15개 국내은행</hp:t></hp:run></hp:p>' \
           '</hp:subList></hp:footNote></hp:ctrl>'
    memo = ('<hp:ctrl><hp:fieldBegin type="MEMO"><hp:parameters cnt="1"><hp:stringParam name="Author">user'
            '</hp:stringParam></hp:parameters><hp:subList><hp:p><hp:run><hp:t>11월 4일까지 제출</hp:t></hp:run></hp:p>'
            '</hp:subList></hp:fieldBegin></hp:ctrl>')
    box = '<hp:rect><hp:drawText><hp:subList>' + _hwpx_p("<hp:t>상자 안의 글</hp:t>") + "</hp:subList></hp:drawText></hp:rect>"
    inner = _hwpx_table(_hwpx_cell(0, 0, _hwpx_p("<hp:t>하나</hp:t>")) + _hwpx_cell(0, 1, _hwpx_p("<hp:t>기업</hp:t>")))
    table = _hwpx_table(_hwpx_cell(0, 0, _hwpx_p("<hp:t>등 급</hp:t>"), span=(1, 2))
                        + _hwpx_cell(0, 1, _hwpx_p("<hp:t>은행</hp:t>"), span=(2, 1)),
                        _hwpx_cell(1, 1, _hwpx_p("<hp:t>시중</hp:t>")) + _hwpx_cell(1, 2, _hwpx_p("<hp:t>지방</hp:t>")),
                        _hwpx_cell(2, 0, _hwpx_p("<hp:t>최우수</hp:t>"), _hwpx_p("<hp:t>(1)</hp:t>"))
                        + _hwpx_cell(2, 1, _hwpx_p(inner)) + _hwpx_cell(2, 2, _hwpx_p("<hp:t>부산</hp:t>")))
    first = (_hwpx_p('<hp:secPr><hp:pagePr width="59528"/></hp:secPr><hp:ctrl><hp:colPr colCount="1"/></hp:ctrl>'
                     "<hp:t>2026년도 평가결과 발표</hp:t>")
             + _hwpx_p("<hp:t>’23년 6개<hp:fwSpace/>→<hp:fwSpace/>’24년 8개</hp:t>", "<hp:t><hp:lineBreak/></hp:t>",
                       '<hp:t>지방은행<hp:tab width="4000"/>최우수<hp:deleteBegin Id="2"/> 등급<hp:deleteEnd Id="2"/></hp:t>')
             + _hwpx_p("<hp:t>평가 대상은</hp:t>" + note + "<hp:t> 27개사</hp:t>")
             + _hwpx_p(table)
             + _hwpx_p("<hp:t>참가</hp:t>" + memo + "<hp:t> 신청서</hp:t>")
             # a chart and its ole copy came so (hwpxlib's HwpxTest1.hwpx): the second form is left
             + _hwpx_p(f"<hp:switch><hp:case>{box}</hp:case><hp:default>{box}</hp:default></hp:switch>")
             + _hwpx_p('<hp:dutmal posType="TOP"><hp:mainText>본말</hp:mainText><hp:subText>덧말</hp:subText></hp:dutmal>'))
    hwpx = _hwpx_file({0: first, 10: _hwpx_p("<hp:t>열한 번째 구역</hp:t>"), 2: _hwpx_p("<hp:t>세 번째 구역</hp:t>")})
    # the commission serves them as application/octet-stream, named .hwpx by Content-Disposition (2026-11-29)
    assert formats.office_kind("application/octet-stream", "https://example.com/getFile?no=1", hwpx.getvalue()[:4096]) \
        == "hwpx"
    assert formats.office_kind("application/octet-stream", "https://example.com/getFile", b"", "보도자료.hwpx") == "hwpx"
    assert formats.office_kind("application/hwp+zip", "https://example.com/x", b"") == "hwpx"
    assert "hwpx" in formats.DOCUMENT_KINDS
    text, title, notes = formats.office_text(hwpx, "hwpx", 10_000)
    assert (title, notes) == ("", [])  # a template's title ("ㅇㅇ지주") is no title
    assert text == ("2026년도 평가결과 발표\n\n’23년 6개 → ’24년 8개\n지방은행 최우수 등급\n\n평가 대상은 27개사\n\n* 15개 국내은행"
                    "\n\n|등 급|은행||\n|---|---|---|\n||시중|지방|\n|최우수 (1)|하나 기업|부산|\n\n참가 신청서\n\n"
                    "11월 4일까지 제출\n\n상자 안의 글\n\n본말\n\n세 번째 구역\n\n열한 번째 구역")
    with pytest.raises(DocumentError, match=r"^an hwpx package without its sections"):
        formats.office_text(_zip({"mimetype": "application/hwp+zip", "Contents/header.xml": "<a/>"}), "hwpx", 1000)


def test_hwpx_sections_share_one_element_budget(monkeypatch):
    monkeypatch.setattr(formats, "DECK_MAX_ELEMENTS", 10)
    hwpx = _hwpx_file({n: _hwpx_p(f"<hp:t>구역 {n}</hp:t>") * 2 for n in range(3)})  # 7 elements a section
    text, _, notes = formats.office_text(hwpx, "hwpx", 10_000)
    assert text == "구역 0\n\n구역 0\n\n구역 1\n\n구역 1"
    assert notes == ["sections after 2 not read: the sections came to 14 xml elements, past the cap of 10"]


def test_old_office_and_new_kinds_by_type_name_and_bytes():
    ole = formats.OLE2_MAGIC + bytes(100)
    assert formats.office_kind("application/msword", "https://example.com/a", b"") == "doc"
    assert formats.office_kind("application/vnd.ms-excel", "https://example.com/a.xls", b"") == "xls"
    assert formats.office_kind("application/vnd.ms-excel", "https://example.com/a.csv", b"") == "csv"
    assert formats.office_kind("application/vnd.ms-excel", "https://example.com/a", b"a,b\n1,2\n") == "csv"
    assert formats.office_kind("application/octet-stream", "https://example.com/deck.ppt", ole) == "ppt"
    assert formats.office_kind("application/octet-stream", "https://example.com/get", ole) == "doc"
    assert formats.office_kind("application/octet-stream", "https://example.com/get", b"{\\rtf1\\ansi x}") == "rtf"
    assert formats.office_kind("text/plain", "https://example.com/mail.eml", b"") == "eml"
    assert formats.office_kind("application/vnd.ms-word.document.macroEnabled.12", "https://example.com/a", b"") == "docx"
    assert formats.office_kind("application/octet-stream", "https://example.com/a.pptm", b"") == "pptx"
    assert formats.office_kind("application/json", "https://example.com/data.json", b"") is None
    assert {"doc", "xls", "ppt", "hwp", "rtf", "eml", "mht", "mhtml", "ipynb", "xps", "oxps", "docm", "pdf"} <= \
        formats.DOCUMENT_KINDS


# -- djvu ------------------------------------------------------------------------------------

DJVU = Path(__file__).parent / "pages" / "djvu"
# the contents page of the 1910 book: its INFO chunk and its text layer as the book holds them
CONTENTS = DJVU / "legends-contents.djvu"


def _chunks(*chunks):
    return b"".join(name + len(data).to_bytes(4, "big") + data + b"\0" * (len(data) & 1) for name, data in chunks)


def _form(kind, body):
    return b"FORM" + (4 + len(body)).to_bytes(4, "big") + kind + body


def _djvu_page(*chunks):
    """a page's FORM:DJVU: its INFO chunk, then `chunks` ((id, data) each)."""
    return _form(b"DJVU", _chunks((b"INFO", bytes(10)), *chunks))


def _txta(text):
    data = text.encode()
    return b"TXTa", len(data).to_bytes(3, "big") + data + b"\x01"


def test_djvu_reads_a_pages_text_layer():
    data = CONTENTS.read_bytes()
    assert formats.office_kind("application/octet-stream", "https://example.com/get?id=3", data[:4096]) == "djvu"
    assert formats.office_kind("image/vnd.djvu", "https://example.com/x", b"") == "djvu"
    assert formats.office_kind("application/octet-stream", "https://example.com/book.djv", b"") == "djvu"
    text, _, notes = formats.office_text(io.BytesIO(data), "djvu", 100_000)
    assert notes == []
    # each line of the contents is a paragraph of its own; a heading runs over two lines
    assert text.startswith("XU CONTENTS.\n\nHAMPTON AND PORTSMOUTH LEGENDS.\n\nPage\n\nHampton 319\n\n")
    assert "\n\nYORK, ISLES-OF-SHOALS, AND BOON-ISLAND\nLEGENDS.\n\nIsles of Shoals 345\n\n" in text
    assert text.endswith("\n\nThe Pilgrim Fathers. — Percival, Pierpont, Hemans, Sprague . . . 389")
    assert (len(text), text.count("\n\n")) == (1003, 31)


def test_djvu_bundled_pages_read_in_order_and_bare_pages_are_counted():
    contents = CONTENTS.read_bytes()[4:]
    components = [_djvu_page(_txta("First line \nsecond line \n\x1f\x1d\x0bNext paragraph \n\x00")), contents,
                  _djvu_page()]
    directory = (b"DIRM", b"\x81" + len(components).to_bytes(2, "big") + bytes(4 * len(components)))
    data = b"AT&T" + _form(b"DJVM", _chunks(directory) + b"".join(components))
    text, _, notes = formats.office_text(io.BytesIO(data), "djvu", 100_000)
    assert text.startswith("## page 1\nFirst line\nsecond line\n\nNext paragraph\n\n## page 2\nXU CONTENTS.\n\n")
    assert notes == ["page 3 without a text layer: no mask or picture that is read here"]
    # a download cut inside page 2: page 1 stands
    text, _, notes = formats.office_text(io.BytesIO(data[:data.find(b"TXTz") + 500]), "djvu", 100_000)
    assert text == "## page 1\nFirst line\nsecond line\n\nNext paragraph"
    assert notes == ["page 2: page 2's text layer: the file ends inside it (a cut download?)",
                     "the file ends inside page 2 (a cut download?)"]


def test_djvu_indirect_index_names_its_page_files():
    # the book's own directory (bzz-packed) with its bundled flag taken off
    with pytest.raises(DocumentError, match=r"^an indirect djvu document: this file is its index, and its 516 pages "
                                            r"are djvu files of their own in its folder \(bookofnewengla00drak_p0.djvu, "
                                            r"bookofnewengla00drak_p1.djvu, bookofnewengla00drak_p2.djvu, ...\), "
                                            r"each read on its own$"):
        formats.office_text(io.BytesIO((DJVU / "legends-index.djvu").read_bytes()), "djvu", 100_000)


def test_djvu_without_a_text_layer_says_so():
    # a page with no mask (jb2) and no picture (iw44), both of which are read by ocr (below)
    with pytest.raises(DocumentError, match=r"^its page has no text layer, nor a mask or picture that is read here$"):
        formats.office_text(io.BytesIO(b"AT&T" + _djvu_page()), "djvu", 100_000)
    with pytest.raises(DocumentError, match="not a djvu file"):
        formats.office_text(io.BytesIO(b"AT&TFORM\0\0"), "djvu", 100_000)


def test_djvu_text_layers_that_break_or_run_away_are_bounded(monkeypatch):
    data = CONTENTS.read_bytes()
    at = data.find(b"TXTz")
    stream = data[at + 8:at + 8 + int.from_bytes(data[at + 4:at + 8], "big")]

    def page(layer):
        return io.BytesIO(b"AT&T" + _djvu_page((b"TXTz", layer)))

    assert formats.office_text(page(stream[:822]), "djvu", 10_000)[2] == ["page 1: the bzz data ends early"]
    assert formats.office_text(page(stream[:-3]), "djvu", 10_000)[2] == [
        "page 1: a bzz block whose transform does not close"]
    # a stream whose first block claims 9 mb, past the format's 4 mb
    assert formats.office_text(page(random.Random(2).randbytes(4096)), "djvu", 10_000)[2] == [
        "page 1: a bzz block of 9,197,121 bytes after 0, past what is unpacked here"]
    # one that decodes on and on: the clock stops it
    monkeypatch.setattr(formats, "DJVU_DEADLINE_S", 1)
    started = time.monotonic()
    text, _, notes = formats.office_text(page(random.Random(0).randbytes(1 << 20)), "djvu", 10_000)
    assert time.monotonic() - started < 3
    assert (text, notes) == ("", ["pages from 1 on not read: their text layers took past 1 s"])


# pages of Poems of Nora May French (1910, public domain; wikimedia commons'
# Poems_Nora_May_French.djvu, sha1 624a9dd1465bd96e0bcf230ec4733bf70187bb15, made from the internet archive's
# poemsnoramay00frenrich), their text layers and pictures left out. nora-poems.djvu: the book's own directory
# and its first dictionary of marks (dict0010.iff), then page 7, whose mask says POEMS, where page 1 stood.
# nora-stanza.djvu: page 91 alone, the dictionary it includes (dict0100.iff) moved into it
POEMS, STANZA = DJVU / "nora-poems.djvu", DJVU / "nora-stanza.djvu"
# what page 91's own text layer says, and the page number under it, which the layer left out
VERSE = ("Traffic, and wakeful eyes of little lights;\nThe black crowd passing near; and far away\n"
         "A fading rose of sunset hanging low\nAbove the roofs of indigo and grey.")


def _stanza_mask(ends=None):
    """page 91's mask, decoded with its dictionary."""
    data = STANZA.read_bytes()
    iff = formats._Iff(io.BytesIO(data), len(data), ends or time.monotonic() + 60)
    parts = {name: iff.read(at, length, "") for name, at, length in iff.chunks(16, len(data))}
    dictionary = formats._Jb2(parts[b"Djbz"], iff.ends, None)
    dictionary.decode(page=False)
    page = formats._Jb2(parts[b"Sjbz"], iff.ends, lambda: dictionary.shapes)
    page.decode(page=True)
    return dictionary, page


def test_jb2_decodes_a_page_mask_with_its_dictionary():
    # decoded so, ocr reads the page's own text layer back word for word (below); the 2002 letter in djvulibre's
    # docs read back at 0.999 of its layer, and every page tried (13 in 4 files) ended its zp data 2 or 3
    # bytes past its chunk, as a decoder in step with the encoder does (2026-11-29)
    dictionary, page = _stanza_mask()
    assert (len(dictionary.shapes), page.width, page.height, len(page.shapes), len(page.blits)) == (217, 1050, 1863,
                                                                                                    231, 130)
    packed = b"".join(page.rows())  # 132 bytes a row, pixel 0 the first byte's highest bit
    assert (int.from_bytes(packed).bit_count(), hashlib.sha256(packed).hexdigest()) == (
        22093, "173c4de7763e2c7db6eb6832c02812b60511813d4267f71ee564ffd7ed14f197")


def test_djvu_pages_without_a_text_layer_are_read_by_ocr_of_their_masks():
    text, _, notes = formats.office_text(io.BytesIO(STANZA.read_bytes()), "djvu", 10_000)
    assert (text, notes) == (VERSE + "\n\n73", ["page 1 read by ocr from the mask (djvu's jb2), for want of a text "
                                                "layer; ocr can misread characters"])
    # a bundled document: its text layers first, then the masks of pages without one, each text where its page
    # stands; the dictionary a page includes is found through the directory
    poems = POEMS.read_bytes()
    pages = poems + CONTENTS.read_bytes()[4:] + _djvu_page()
    pages = pages[:8] + (len(pages) - 12).to_bytes(4, "big") + pages[12:]
    text, _, notes = formats.office_text(io.BytesIO(pages), "djvu", 100_000)
    assert text.startswith("## page 1\nPOEMS\n\n## page 2\nXU CONTENTS.\n\nHAMPTON AND PORTSMOUTH LEGENDS.\n\n")
    assert notes == ["page 1 read by ocr from the mask (djvu's jb2), for want of a text layer; ocr can misread "
                     "characters", "page 3 without a text layer: no mask or picture that is read here"]
    # dlibra's libraries serve djvu as image/x.djvu (wbc.poznan.pl, 2026-11-29), which fetch passed over
    assert formats.office_kind("image/x.djvu", "https://example.com/Content/400082/p0001.djvu", b"") == "djvu"


@pytest.mark.parametrize("flags, turned", [(0, None), (1, None), (6, Image.Transpose.ROTATE_90),
                                           (2, Image.Transpose.ROTATE_180), (5, Image.Transpose.ROTATE_270)])
def test_djvu_masks_go_to_ocr_turned_as_their_info_chunk_says(monkeypatch, flags, turned):
    # INFO's flags 6, 2 and 5 show the page a quarter counter-clockwise, half round and a quarter clockwise
    # (djvulibre's DjVuInfo); ocr read a sideways page as stored (2026-11-30)
    data = bytearray(STANZA.read_bytes())
    assert data[24:28] == b"\x04\x1a\x07\x47"  # INFO: 1,050 x 1,863
    data[33] = flags
    seen = []
    monkeypatch.setattr(formats.ocr, "image_text", lambda png, left: (seen.append(png), ("text", []))[1])
    assert formats.office_text(io.BytesIO(bytes(data)), "djvu", 10_000)[0] == "text"
    _, page = _stanza_mask()
    upright = Image.open(io.BytesIO(formats._png(page.rows(), page.width, page.height))).convert("L")
    shown = Image.open(io.BytesIO(seen[0])).convert("L")
    expected = upright if turned is None else upright.transpose(turned)
    assert (shown.size, shown.tobytes()) == (expected.size, expected.tobytes())
    assert shown.size == ((1863, 1050) if flags in (5, 6) else (1050, 1863))


def test_djvu_masks_left_unread_say_why(monkeypatch):
    monkeypatch.setattr(formats.ocr, "unavailable", lambda: "ocr is not available: onnxruntime not installed")
    with pytest.raises(DocumentError, match=r"^its page has no text layer, and its mask is not read: ocr is not "
                                            r"available: onnxruntime not installed$"):
        formats.office_text(io.BytesIO(STANZA.read_bytes()), "djvu", 10_000)
    monkeypatch.setattr(formats.ocr, "unavailable", lambda: "")
    monkeypatch.setattr(formats, "DJVU_OCR_MIN_LEFT_S", 1000)  # less time left than a page needs
    contents = CONTENTS.read_bytes()[4:]
    bundle = b"AT&T" + _form(b"DJVM", _chunks((b"DIRM", b"\x81\x00\x02" + bytes(8))) + contents
                             + _form(b"DJVU", STANZA.read_bytes()[16:]))
    text, _, notes = formats.office_text(io.BytesIO(bundle), "djvu", 100_000)
    assert text.startswith("## page 1\nXU CONTENTS.")
    assert notes == ["page 2 without a text layer not read: ocr ran out of time"]
    # a page alone whose marks are in a dictionary of its own file (an indirect document's page)
    monkeypatch.setattr(formats, "DJVU_OCR_MIN_LEFT_S", 0)
    page = b"AT&T" + _djvu_page((b"INCL", b"p0010.djbz"), (b"Sjbz", STANZA.read_bytes()[3890:3890 + 558]))
    with pytest.raises(DocumentError, match=r"^its page has no text layer, and its mask is not read: its marks are "
                                            r"in p0010.djbz, which this file does not hold \(a file of its own\)$"):
        formats.office_text(io.BytesIO(page), "djvu", 10_000)


def _indirect_page(include=b"p0010.djbz"):
    """page 91 as an indirect document's page file, its dictionary in a file of its own beside it (as dlibra
    serves them): (the page, the dictionary file)."""
    data = STANZA.read_bytes()
    page = b"AT&T" + _form(b"DJVU", _chunks((b"INFO", data[24:34]), (b"INCL", include), (b"Sjbz", data[3890:3890 + 558])))
    return page, b"AT&T" + _form(b"DJVI", _chunks((b"Djbz", data[42:42 + 3840])))


def _site(rt, pages):
    """http.navigate of `rt` answering each url in `pages` with (status, body, content type); the urls loaded are
    listed in the list returned."""
    loads = []

    async def navigate(name, url, **kw):
        loads.append(url)
        status, body, ctype = pages[url]
        return SimpleNamespace(url=url, status_code=status, headers={"content-type": ctype}), body, ""

    rt.http.navigate = navigate
    return loads


def test_fetch_hands_a_djvu_page_the_dictionary_file_it_includes():
    # a page of dlibra's indirect documents keeps its marks in p0010.djbz beside it and was not read (2026-11-30)
    page, dictionary = _indirect_page()
    url, beside = "https://example.com/Content/400082/p0011.djvu", "https://example.com/Content/400082/p0010.djbz"
    rt = SimpleNamespace(config=config(), http=net.Http(config(), None, "."))
    loads = _site(rt, {url: (200, page, "image/x.djvu"), beside: (200, dictionary, "image/x.djvu")})
    read = asyncio.run(fetch._load_once(rt, url, "en", False))
    assert (read.error, read.text) == ("", VERSE + "\n\n73")
    assert loads == [url, beside]
    # a dictionary that cannot be loaded is named, and the page says what it lacks
    _site(rt, {url: (200, page, "image/x.djvu"), beside: (404, b"gone", "text/html")})
    read = asyncio.run(fetch._load_once(rt, url, "en", False))
    assert read.notes[0] == "the file p0010.djbz the djvu page includes could not be loaded: http 404"
    assert read.error.endswith("its marks are in p0010.djbz, which this file does not hold (a file of its own)")
    # names that would reach past the page's folder are not followed
    assert formats.djvu_includes(_indirect_page(b"../x.djbz")[0]) == []
    assert formats.djvu_includes(_indirect_page(b"https://example.org/x.djbz")[0]) == []
    assert formats.djvu_includes(dictionary) == []


def test_jb2_streams_are_bounded(monkeypatch):
    data = STANZA.read_bytes()
    for cap, value, error in (("JB2_MAX_PIXELS", 1000, "a jb2 page of 1,050 x 1,863 pixels, past the 1,000 read here"),
                              ("JB2_MAX_CODED", 50_000, "jb2 marks of 50,226 pixels, past the 50,000 decoded here"),
                              ("JB2_MAX_RECORDS", 100, "a jb2 stream of more than 100 records"),
                              ("JB2_MAX_PAINTED", 1000, "jb2 marks of 1,003 rows on a page, past the 1,000 painted here"),
                              ("JB2_MAX_NODES", 100, "jb2 numbers past 100 contexts")):
        with monkeypatch.context() as patch:
            patch.setattr(formats, cap, value)
            with pytest.raises(DocumentError, match="^" + re.escape(error) + "$"):
                _stanza_mask()
    with pytest.raises(formats._Late):
        _stanza_mask(ends=time.monotonic() - 1)
    # a dictionary that includes itself, and one past the levels of dictionaries followed
    iff = formats._Iff(io.BytesIO(data), len(data), time.monotonic() + 60)
    with pytest.raises(DocumentError, match="^the dictionary d.iff includes itself$"):
        formats._djvu_included(iff, ["d.iff"], {None: {"d.iff": 16}, "d.iff": formats._MISS}, 1)
    with pytest.raises(DocumentError, match="^dictionaries that include each other past 8 levels$"):
        formats._djvu_included(iff, ["d.iff"], {None: {}}, 9)


# page 8 of the 1910 book (wikimedia commons' djvu of the internet archive's bookofnewengla00drak), its text
# layer taken out: a colour picture in three iw44 chunks and nothing else, a library's stamp on a blank page
STAMP = DJVU / "legends-stamp.djvu"


def _stamp_chunks():
    data = STAMP.read_bytes()
    iff = formats._Iff(io.BytesIO(data), len(data), time.monotonic() + 60)
    return [iff.read(at, length, "") for name, at, length in iff.chunks(16, len(data)) if name == b"BG44"]


def test_iw44_decodes_a_pictures_luminance():
    # every chunk decoded ended its zp data 1 or 2 bytes past its end, and the 1910 book's pages came out as
    # djview shows them (2026-11-30)
    grey, stopped = formats._iw44(_stamp_chunks(), time.monotonic() + 60)
    assert (grey.shape, str(grey.dtype), stopped) == ((1500, 964), "uint8", "")
    # the stamp's "PUBLIC LIBRARY" stands 615 to 655 pixels down, in ink darker than the paper; djvu stores the
    # rows bottom first, so a picture left upside down has that line at 845 to 885
    line, mirror, paper = grey[615:655, 400:665], grey[845:885, 400:665], grey[100:400, 100:900]
    assert ((line < 190).sum(), (mirror < 190).sum(), (paper < 190).sum()) == (353, 0, 36)
    assert 215 < paper.mean() < 225


def test_djvu_pages_of_pictures_only_are_read_by_ocr_of_their_luminance():
    # the internet archive's djvu on wikimedia commons is iw44 alone, and its pages without a text layer were
    # not read (2026-11-29)
    text, _, notes = formats.office_text(io.BytesIO(STAMP.read_bytes()), "djvu", 10_000)
    assert text == "THE NEW YORK\nPUBLIC LIBRARY\nASTOR, LENOX\nTILDEN FOUNDATIONS"
    assert notes == ["page 1 read by ocr from the picture (djvu's iw44), for want of a text layer and a mask; ocr "
                     "can misread characters"]


def test_iw44_out_of_time_keeps_the_chunks_decoded(monkeypatch):
    # iw44 refines its picture chunk by chunk: what the first chunk gives is read when the clock stops the rest
    made, seen = [], []

    class Counted(formats._Zp):
        def __init__(self, *args):
            made.append(1)
            super().__init__(*args)

    monkeypatch.setattr(formats, "_Zp", Counted)
    monkeypatch.setattr(formats, "monotonic", lambda: float("inf") if len(made) > 1 else time.monotonic())
    monkeypatch.setattr(formats.ocr, "unavailable", lambda: "")
    monkeypatch.setattr(formats.ocr, "image_text", lambda png, left: (seen.append(png), ("text", []))[1])
    text, _, notes = formats.office_text(io.BytesIO(STAMP.read_bytes()), "djvu", 10_000)
    assert (text, len(seen)) == ("text", 1)
    assert notes[0] == "page 1: the first 1 of its 3 picture chunks decoded, for want of time"
    # not even the first chunk in time: the page is left
    monkeypatch.undo()
    with pytest.raises(formats._Late):
        formats._iw44(_stamp_chunks(), time.monotonic() - 1)
    monkeypatch.setattr(formats.ocr, "unavailable", lambda: "")
    monkeypatch.setattr(formats, "DJVU_PICTURE_MIN_LEFT_S", 1000)  # less time left than a picture page needs
    with pytest.raises(DocumentError, match=r"^its page has no text layer, and its picture is not read: ocr ran out "
                                            r"of time$"):
        formats.office_text(io.BytesIO(STAMP.read_bytes()), "djvu", 10_000)


def test_an_iw44_chunk_without_data_ends_at_once(monkeypatch):
    # review 2026-12-01: a first chunk of a header and no data decoded all its 200 slices from the coder's
    # padding, 18 s for a picture of 12 million pixels, while the other pages waited for ocr
    sliced, plane = [], formats._Iw44Plane.slice
    monkeypatch.setattr(formats._Iw44Plane, "slice", lambda self, zp, ends: (sliced.append(1), plane(self, zp, ends))[1])
    header = _stamp_chunks()[0][:9]
    grey, stopped = formats._iw44([bytes([0, 200]) + header[2:]], time.monotonic() + 60)
    assert (grey.shape, len(sliced)) == ((1500, 964), 1)  # its colour planes start 10 slices in
    assert stopped == "picture chunk 1 of 1 decoded in part, and none after it: it names more slices than its 0 bytes of data hold"


def test_iw44_fails_only_as_document_errors(monkeypatch):
    # broken pictures raise DocumentError only, within their clock; ocr is stood in for
    monkeypatch.setattr(formats, "DJVU_DEADLINE_S", 1)
    monkeypatch.setattr(formats, "DJVU_OCR_MIN_LEFT_S", 0)
    monkeypatch.setattr(formats, "DJVU_PICTURE_MIN_LEFT_S", 0)
    monkeypatch.setattr(formats.ocr, "unavailable", lambda: "")
    monkeypatch.setattr(formats.ocr, "image_text", lambda png, deadline_s: ("text", []))
    rng, data = random.Random(5), STAMP.read_bytes()
    started = time.monotonic()
    for _ in range(20):
        try:
            formats.office_text(io.BytesIO(_mutated(rng, data)), "djvu", 10_000)
        except DocumentError:
            pass  # what a broken file is to raise
    assert time.monotonic() - started < 50
    with pytest.raises(DocumentError, match=r"its picture of 60,000 x 60,000 pixels is past the 12,000,000 decoded"):
        chunks = _stamp_chunks()
        formats._iw44([chunks[0][:4] + b"\xea\x60\xea\x60" + chunks[0][8:]], time.monotonic() + 60)


# -- iwork -----------------------------------------------------------------------------------

def _varint(n):
    out = bytearray()
    while True:
        out.append((n & 0x7F) | (0x80 if n > 0x7F else 0))
        n >>= 7
        if not n:
            return bytes(out)


def _field(number, value):
    """a protobuf field: a varint for an int, else length-delimited."""
    if isinstance(value, int):
        return _varint(number << 3) + _varint(value)
    data = value.encode() if isinstance(value, str) else value
    return _varint(number << 3 | 2) + _varint(len(data)) + data


def _stream(*objects):
    """the protobuf stream of an .iwa archive: each (type, message) object after its ArchiveInfo, its id its
    place, or (id, type, message)."""
    out = b""
    for number, item in enumerate(objects, 1):
        ident, kind, message = item if len(item) == 3 else (number, *item)
        info = _field(1, ident) + _field(2, _field(1, kind) + _field(3, len(message)))
        out += _varint(len(info)) + info + message
    return out


def _iwa(*objects, packed=None):
    """an .iwa archive: its stream as one snappy chunk of literals of up to 60 bytes, or `packed` as it is."""
    if packed is None:
        stream = _stream(*objects)
        packed = _varint(len(stream)) + b"".join(bytes([len(stream[at:at + 60]) - 1 << 2]) + stream[at:at + 60]
                                                 for at in range(0, len(stream), 60))
    return b"\x00" + len(packed).to_bytes(3, "little") + packed


def _storage(*paragraphs):
    return 2001, b"".join(_field(3, p) for p in paragraphs)


def test_iwork_2013_reads_text_storages_slides_and_table_strings():
    pages = _zip({"Index/Document.iwa": _iwa(_storage("Annual report ", "Sales grew.\ufffc\x05Outlook"), _storage()),
                  "Index/DocumentStylesheet.iwa": _iwa(_storage("a style's sample text")),
                  "preview.jpg": b"\xff\xd8\xff"}, zipfile.ZIP_STORED)
    assert formats.office_kind("application/octet-stream", "https://example.com/get?id=7", pages.getvalue()[:4096]) \
        == "iwork"
    assert formats.office_kind("application/vnd.apple.pages", "https://example.com/x", b"") == "iwork"
    assert formats.office_kind("application/octet-stream", "https://example.com/plan.numbers", b"") == "iwork"
    text, _, notes = formats.office_text(pages, "iwork", 10_000)
    assert (text, notes) == ("Annual report Sales grew.\nOutlook", [])  # a storage's pieces are one text
    keynote = _zip({"Index/Document.iwa": _iwa((1, b"")),
                    "Index/MasterSlide-1.iwa": _iwa(_storage("Title Text")),
                    "Index/Slide1.iwa": _iwa(_storage("Welcome"), _storage("Notes for the talk"))})
    assert formats.office_text(keynote, "iwork", 10_000)[0] == "## Slide1\nWelcome\nNotes for the talk"
    strings = (_field(1, 1) + _field(3, _field(1, 1) + _field(2, 1) + _field(3, "Revenue"))
               + _field(3, _field(1, 2) + _field(2, 1) + _field(3, "Costs")))
    number_formats = _field(1, 2) + _field(3, _field(1, 1) + _field(2, 1) + _field(6, _field(14, "M/d/yy")))
    numbers = _zip({"Index/Document.iwa": _iwa((2, _field(1, "Sheet 1"))),
                    "Index/CalculationEngine.iwa": _iwa((6001, _field(1, "3DF1") + _field(8, "Budget"))),
                    "Index/Tables/DataList.iwa": _iwa((6005, strings)),
                    "Index/Tables/DataList-1.iwa": _iwa((6005, number_formats))})
    text, _, notes = formats.office_text(numbers, "iwork", 10_000)
    # a table without its cell storage: its name and the strings are listed, as before cells were read
    assert text == "## sheets\nSheet 1\n\n## tables\nBudget\n\n## text in the tables' cells\nRevenue\nCosts"
    assert notes == ["table 'Budget': its cells are not read: it has no cell storage"]


def test_iwork_package_folder_zipped_whole_reads_its_inner_index():
    inner = _zip({"Index/Document.iwa": _iwa(_storage("Proposal"))}, zipfile.ZIP_STORED).getvalue()
    package = _zip({"Plan.pages/": b"", "Plan.pages/Index.zip": inner, "Plan.pages/preview.jpg": b"\xff\xd8\xff"})
    assert formats.office_kind("application/zip", "https://example.com/dl", package.getvalue()[:4096]) == "iwork"
    assert formats.office_text(package, "iwork", 10_000)[0] == "Proposal"


def test_iwork_snappy_copies_overlap_and_broken_archives_are_noted(monkeypatch):
    stream = _stream(_storage("abcabcabcabc"))
    head = stream[:-9]  # up to the first "abc"; the rest is a copy of 9 bytes from 3 back, longer than its offset
    packed = _varint(len(stream)) + bytes([len(head) - 1 << 2]) + head + bytes([1 | (9 - 4) << 2, 3])
    assert formats.office_text(_zip({"Index/Document.iwa": _iwa(packed=packed)}), "iwork", 1000)[0] == "abcabcabcabc"

    def notes_of(archive):
        return formats.office_text(_zip({"Index/Document.iwa": archive}), "iwork", 1000)[2]

    assert notes_of(_iwa(packed=_varint(10) + bytes([1 | 6 << 2, 5]))) == [
        "Index/Document.iwa: broken snappy data: a copy from before the start"]
    assert notes_of(_iwa(packed=_varint(len(stream) + 5) + bytes([len(stream) - 1 << 2]) + stream)) == [
        "Index/Document.iwa: broken snappy data: it ends before its stated length"]
    info = _field(1, 1) + _field(2, _field(1, 2001) + _field(3, 500))
    short = _varint(len(info)) + info + b"abc"  # a message of 500 bytes, 3 of them there
    assert notes_of(_iwa(packed=_varint(len(short)) + bytes([len(short) - 1 << 2]) + short)) == [
        "Index/Document.iwa: broken protobuf data: a message runs past the archive's end"]
    monkeypatch.setattr(formats, "IWORK_MAX_BYTES", 10)
    assert notes_of(_iwa(_storage("a long enough text"))) == [
        "Index/Document.iwa: snappy data of 30 bytes unpacked, past the 10 read in all"]


SF = 'xmlns:sf="http://developer.apple.com/namespaces/sf"'


def test_iwork_2009_reads_paragraphs_and_slides_without_placeholders():
    key = ('<key:presentation xmlns:key="http://developer.apple.com/namespaces/keynote2" ' + SF + '>'
           "<key:master-slides><key:master-slide><sf:p>Master title</sf:p></key:master-slide></key:master-slides>"
           "<key:slide-list><key:slide><sf:text-body><sf:p>First <sf:span>slide</sf:span><sf:br/>second line</sf:p>"
           "</sf:text-body></key:slide><key:slide><sf:p><sf:ghost-text>Click to add</sf:ghost-text></sf:p></key:slide>"
           "<key:slide><sf:p>Third<sf:tab/>slide</sf:p></key:slide></key:slide-list></key:presentation>")
    deck = _zip({"index.apxl": key, "QuickLook/Thumbnail.jpg": b"\xff\xd8\xff"})
    assert formats.office_kind("application/octet-stream", "https://example.com/talk.key", deck.getvalue()[:4096]) \
        == "iwork"
    assert formats.office_text(deck, "iwork", 10_000) == ("## slide 1\nFirst slide\nsecond line\n\n## slide 3\nThird slide",
                                                         "", [])
    pages = ('<sl:document xmlns:sl="http://developer.apple.com/namespaces/sl" ' + SF + '>'
             "<sf:stylesheet><sf:p>a style's sample</sf:p></sf:stylesheet><sf:text-storage><sf:text-body>"
             "<sf:p>Dear reader,</sf:p><sf:p><sf:ghost-text>Type here</sf:ghost-text></sf:p>"
             '<sf:p>A <sf:link href="https://example.com">link</sf:link> here.</sf:p></sf:text-body></sf:text-storage>'
             "</sl:document>")
    assert formats.office_text(_zip({"index.xml": pages}), "iwork", 10_000)[0] == "Dear reader,\n\nA link here."
    numbers = '<ls:document xmlns:ls="http://developer.apple.com/namespaces/ls" ' + SF + "><sf:grid/></ls:document>"
    assert formats.office_text(_zip({"index.xml": numbers}), "iwork", 10_000) == ("", "", [])  # a grid of no table
    with pytest.raises(DocumentError, match="an iwork package without its index"):
        formats.office_text(_zip({"preview.jpg": b"\xff\xd8\xff"}), "iwork", 10_000)


def _ref(ident):
    return _field(1, ident)  # a TSP.Reference


def _cell5(kind, flags, *fields):
    """a cell as numbers 5 and later store it: version 5, its type, its flags at byte 8, its fields from 12."""
    return bytes([5, kind, 0, 0, 0, 0, 0, 0]) + flags.to_bytes(4, "little") + b"".join(fields)


def _cell4(kind, flags, *fields):
    """a cell as numbers 3 and 4 stored it ("pre-bnc"): version 4, its type at byte 1, its flags at 4."""
    return bytes([4, kind, 0, 0]) + flags.to_bytes(4, "little") + bytes(4) + b"".join(fields)


def _d128(mantissa, exp):
    """a number as an ieee decimal128, the way numbers keeps it."""
    raw = bytearray(abs(mantissa).to_bytes(15, "little") + b"\0")
    raw[14] |= ((exp + 0x1820) & 0x7F) << 1
    raw[15] = (exp + 0x1820) >> 7 | (0x80 if mantissa < 0 else 0)
    return bytes(raw)


def _tile_row(index, cells, version=5):
    """a TST.TileRowInfo: its cells' storage at the offsets listed (-1: none, of 255). numbers 5 and later
    keep version 5 in fields 6 and 7 and an older copy in 3 and 4 (seen in numbers-parser's test-1.numbers,
    2026-11-29); the copy it does not read is garbage here."""
    buffer, starts = b"", []
    for cell in cells:
        starts.append(-1 if cell is None else len(buffer))
        buffer += cell or b""
    offsets = struct.pack("<255h", *starts, *[-1] * (255 - len(starts)))
    stale = _field(3 if version == 5 else 6, b"\xff" * 30) + _field(4 if version == 5 else 7, b"\x00" * 510)
    real = _field(6 if version == 5 else 3, buffer) + _field(7 if version == 5 else 4, offsets)
    return _field(1, index) + _field(2, len(cells)) + stale + real + _field(5, version)


def _key(n):
    return n.to_bytes(4, "little")


def _numbers_2013():
    """a numbers document as numbers 13 lays one out: a sheet naming two tables' drawables, the tables'
    models (their cell storage, string and rich-text lists), a tile of rows, a text box."""
    strings = _field(1, 1) + b"".join(_field(3, _field(1, key) + _field(2, 1) + _field(3, text))
                                      for key, text in ((1, "Item"), (2, "Amount"), (3, "When"), (4, "Rent"), (5, "Old"),
                                                        (6, "Never")))
    seconds = (datetime(2024, 2, 29, 13, 30) - datetime(2001, 1, 1)).total_seconds()
    rows = [_tile_row(0, [_cell5(3, 0x8 | 0x1000 | 0x20000, _key(1), _key(5), _key(1)), _cell5(3, 0x8, _key(2)),
                          _cell5(3, 0x8, _key(3))]),
            _tile_row(1, [_cell5(3, 0x8, _key(4)), _cell5(2, 0x1 | 0x2000, _d128(12345, -1), _key(2)),
                          _cell5(5, 0x4, struct.pack("<d", seconds))]),
            _tile_row(2, [_cell5(9, 0x10, _key(1)), _cell5(6, 0x2, struct.pack("<d", 1.0)),
                          _cell5(7, 0x2, struct.pack("<d", 93784.0))]),
            _tile_row(3, [_cell4(3, 0x14, _key(1), _key(5)), _cell4(2, 0x24, _key(1), struct.pack("<d", 42.25)), None],
                      version=4),
            _tile_row(4, [_cell5(8, 0x800, _key(1)), _cell5(10, 0x1 | 0x4000, _d128(-5, -1), _key(1)), None]),
            _tile_row(9, [_cell5(3, 0x8, _key(6))])]  # past the table's 5 rows
    tile = _field(1, 2) + _field(2, 9) + b"".join(_field(5, row) for row in rows) + _field(7, 1)

    def model(name, tile_ref, strings_ref):
        store = (_field(3, _field(1, _field(1, 0) + _field(2, _ref(tile_ref))) + _field(2, 256))
                 + _field(4, _ref(strings_ref)) + _field(17, _ref(50)))
        return _field(1, "3DF1") + _field(4, store) + _field(6, 5) + _field(7, 3) + _field(8, name)

    lost = _field(1, 1) + _field(3, _field(1, 1) + _field(2, 1) + _field(3, "Lost string"))
    rich = _field(1, 8) + _field(3, _field(1, 1) + _field(2, 1) + _field(9, _ref(51)))
    return _zip({"Index/Document.iwa": _iwa((10, 2, _field(1, "Sheet 1") + _field(2, _ref(20)) + _field(2, _ref(21))),
                                           (11, 2001, _field(3, "A text box"))),
                 "Index/CalculationEngine.iwa": _iwa((20, 6000, _field(2, _ref(30))), (21, 6000, _field(2, _ref(31))),
                                                     (30, 6001, model("Budget", 60, 40)),
                                                     (31, 6001, model("Broken", 99, 41))),
                 "Index/Tables/Tile.iwa": _iwa((60, 6002, tile)),
                 "Index/Tables/DataList.iwa": _iwa((40, 6005, strings), (41, 6005, lost)),
                 "Index/Tables/DataList-2.iwa": _iwa((50, 6005, rich), (51, 6218, _field(1, _ref(52))),
                                                     (52, 2001, _field(3, "Rich text")))})


def test_numbers_2013_reads_cells_of_both_storage_versions_into_tables(monkeypatch):
    # the cell layouts of sheetjs's notes on the iwa format, checked against numbers-parser's test documents
    # (test-1, date_formats, test-4.2.3: the same text whichever of a row's two copies is read, 2026-11-29)
    text, _, notes = formats.office_text(_numbers_2013(), "iwork", 10_000)
    assert text == ("A text box\n\n## Sheet 1: Budget\n|Item|Amount|When|\n|---|---|---|\n|Rent|1234.5|2024-02-29 13:30:00|"
                    "\n|Rich text|TRUE|1 day, 2:03:04|\n|Old|42.25||\n|#ERROR|-0.5||\n\n## tables\nBroken\n\n"
                    "## text in the tables' cells\nLost string")
    assert notes == ["table 'Broken': its cells are not read: its tile 0 is missing"]
    # the tables share one budget of cells, a tile reference and each slot of a row counted
    monkeypatch.setattr(formats, "BOOK_MAX_ELEMENTS", 3)
    text, _, notes = formats.office_text(_numbers_2013(), "iwork", 10_000)
    assert text.startswith("A text box\n\n## Sheet 1: Budget\n|Item|Amount|When|\n|---|---|---|\n\n## tables\nBroken")
    assert notes == ["table 'Budget': the first 1 rows of 5 (the tables came to 5 cells, past the cap of 3)",
                     "tables not read: 'Broken' (the tables before came to 5 cells, past the cap of 3)"]


def test_numbers_cells_show_their_currency_percent_and_decimal_formats():
    # a currency or percent cell showed its raw value, 0.12345 for 12.35 % (2026-11-30); the expected strings are
    # those numbers-parser's standard-format-stress.numbers holds beside its cells
    def shape(kind, places, code="", negative=0, thousands=0, accounting=0):
        return (_field(1, kind) + _field(2, places) + (_field(3, code) if code else b"") + _field(4, negative)
                + _field(5, thousands) + _field(6, accounting))

    shapes = [shape(257, 2, "GBP", 0), shape(257, 2, "GBP", 2, 1), shape(257, 2, "USD", 0, 1, 1),
              shape(257, 0, "EUR", 1, 1), shape(258, 0), shape(258, 2, negative=2, thousands=1), shape(256, 253, thousands=1),
              shape(256, 4, negative=2), shape(270, 2)]
    formats_list = _field(1, 2) + b"".join(_field(3, _field(1, key) + _field(2, 1) + _field(6, data))
                                           for key, data in enumerate(shapes, 1))

    def number(mantissa, exp, key, currency=False):
        return _cell5(10 if currency else 2, 0x1 | (0x4000 if currency else 0x2000), _d128(mantissa, exp), _key(key))

    rows = [_tile_row(0, [number(-123456, -2, 1, True), number(-123456, -2, 2, True), number(-123456, -2, 3, True),
                          number(-123456, -2, 4, True)]),
            _tile_row(1, [number(12345, -5, 5), number(-1234567, -4, 6), number(-1234567890123, -5, 7),
                          number(-9999990, -3, 8)]),
            _tile_row(2, [number(5, -3, 1, True), number(12345, -5, 9), number(-1, -4, 1, True),
                          _cell5(2, 0x1, _d128(25, -1))])]
    tile = _field(1, 2) + _field(2, 3) + b"".join(_field(5, row) for row in rows) + _field(7, 1)
    store = (_field(3, _field(1, _field(1, 0) + _field(2, _ref(60))) + _field(2, 256)) + _field(4, _ref(40))
             + _field(22, _ref(41)))
    model = _field(1, "3DF1") + _field(4, store) + _field(6, 3) + _field(7, 4) + _field(8, "Money")
    text, _, notes = formats.office_text(_zip({
        "Index/Document.iwa": _iwa((10, 2, _field(1, "Sheet 1") + _field(2, _ref(20)))),
        "Index/CalculationEngine.iwa": _iwa((20, 6000, _field(2, _ref(30))), (30, 6001, model)),
        "Index/Tables/Tile.iwa": _iwa((60, 6002, tile)),
        "Index/Tables/DataList.iwa": _iwa((40, 6005, _field(1, 1)), (41, 6005, formats_list))}), "iwork", 10_000)
    # a red negative keeps its minus, which text cannot colour; a custom format shows the value as it is
    assert text == ("## Sheet 1: Money\n|£-1234.56|£(1,234.56)|$ (1,234.56)|€-1,235|\n|---|---|---|---|\n"
                    "|12%|(12,345.67%)|-12,345,678.90123|(9999.9900)|\n|£0.01|0.12345|£0.00|2.5|")
    assert notes == []


def _numbers_2009():
    """an iwork 2009 index of a numbers sheet with a table and a text box, and a template's sample table: apache
    tika's testNumbers.numbers (apache 2.0) cut down."""
    cells = ('<sf:t sf:ct="0"><sf:ct sfa:s="Type"/></sf:t><sf:t><sf:ct sfa:s="Date"/></sf:t>'
             '<sf:t><sf:ct sfa:s="Amount"/></sf:t>'
             '<sf:t sf:ct="254"><sf:ct sfa:s="101"/></sf:t><sf:d sf:cell-date="276048000"/>'
             '<sf:n sf:f="4" sf:v="-97.400000000000006"/>'
             '<sf:g sf:col-span="2" sf:ct="254"/><sf:s sf:ho="1"/>'
             '<sf:f><sf:fo sf:fs="=$F$1+SUM(B)"/><sf:r><sf:rn sf:v="3777.5999999999999"/></sf:r></sf:f>'
             '<sf:pm sf:ct="254"><sf:menu-choices><sf:t sfa:ID="SFTTextCell-1"><sf:ct sfa:s="Home"/></sf:t>'
             '<sf:t sfa:ID="SFTTextCell-2"><sf:ct sfa:s="Food"/></sf:t></sf:menu-choices>'
             '<sf:proxied-cell-ref sfa:IDREF="SFTTextCell-2"/></sf:pm>'
             '<sf:t><sf:ct><sf:so><sf:text-body><sf:p>Fill up <sf:span>SUV</sf:span></sf:p></sf:text-body></sf:so>'
             '</sf:ct></sf:t><sf:cb sf:v="1"/>'
             '<sf:t sf:ct="254"><sf:ct sfa:s="past the last row"/></sf:t>')
    return ('<ls:document xmlns:ls="http://developer.apple.com/namespaces/ls" '
            'xmlns:sfa="http://developer.apple.com/namespaces/sfa" ' + SF + '><ls:workspace-array>'
            '<ls:workspace ls:workspace-name="Checking"><ls:page-info><sf:layers><sf:layer><sf:drawables>'
            '<sf:tabular-info><sf:tabular-model sf:name="Transactions"><sf:grid sf:numcols="3" sf:numrows="4">'
            f'<sf:columns/><sf:rows/><sf:datasource>{cells}</sf:datasource></sf:grid></sf:tabular-model>'
            '</sf:tabular-info><sf:shape><sf:text-body><sf:p>A text box</sf:p></sf:text-body></sf:shape>'
            '</sf:drawables></sf:layer></sf:layers></ls:page-info></ls:workspace></ls:workspace-array>'
            '<ls:tabular-prototypes><sf:tabular-model sf:name="Unnamed Table"><sf:grid sf:numcols="1">'
            '<sf:datasource><sf:t sf:ct="0"><sf:ct sfa:s="a template sample"/></sf:t></sf:datasource></sf:grid>'
            '</sf:tabular-model></ls:tabular-prototypes></ls:document>')


def test_numbers_2009_reads_cells_where_their_moves_put_them():
    # a cell's sf:ct moves it on in rows 256 wide, a cell without it one column on, as libetonyek places them;
    # a formula shows its result, a pop-up its chosen item, a template's sample table is left (2026-11-29)
    text, _, notes = formats.office_text(_zip({"index.xml": _numbers_2009()}), "iwork", 10_000)
    assert (text, notes) == ("## Checking: Transactions\n|Type|Date|Amount|\n|---|---|---|\n|101|2009-10-01|-97.4|\n"
                             "|||3777.6|\n|Food|Fill up SUV|TRUE|\n\nA text box", [])


# -- the readers of 2026-11-28 on broken input -------------------------------------------------

def _mutated(rng, data):
    """`data` with a few bytes changed, some inserted, a slice gone, or cut short."""
    data = bytearray(data)
    for _ in range(rng.randint(1, 4)):
        at = rng.randrange(max(1, len(data)))
        r = rng.random()
        if r < 0.5 and data:
            data[at] = rng.randrange(256)
        elif r < 0.7:
            data[at:at] = rng.randbytes(rng.randint(1, 8))
        elif r < 0.9:
            del data[at:at + rng.randint(1, 16)]
        else:
            del data[at:]
    return bytes(data)


def test_djvu_iwork_xlsb_and_hwp_tables_fail_only_as_document_errors(monkeypatch):
    # what each reader may raise on a broken file is DocumentError, within its bounds
    monkeypatch.setattr(formats, "DJVU_DEADLINE_S", 1)
    rng = random.Random(7)
    pages = {"Index/Document.iwa": _iwa(_storage("Annual report"), (2, _field(1, "Sheet 1")),
                                        (6005, _field(1, 1) + _field(3, _field(1, 1) + _field(3, "Revenue"))))}
    deck = {"index.apxl": '<key:presentation xmlns:key="http://developer.apple.com/namespaces/keynote2" ' + SF
                          + "><key:slide><sf:p>First</sf:p></key:slide></key:presentation>"}
    with zipfile.ZipFile(_xlsb([_xcell(6, 0, _wstr("text")), _xcell(5, 1, struct.pack("<d", 45000.0), style=1)],
                               [_xcell(2, 0, ((42 << 2) | 2).to_bytes(4, "little"))])) as zf:
        book = {name: zf.read(name) for name in zf.namelist()}
    cell = _hwp_cell(0, 0, "시 간") + _hwp_cell(0, 1, "비 고")
    section = (_hwp_record(0x42, 0, bytes(22)) + _hwp_record(0x43, 1, "Before\r".encode("utf-16-le"))
               + _hwp_record(0x4D, 2, _le(0) + _le(1, 2) + _le(2, 2) + bytes(16)) + cell)
    header = b"HWP Document File".ljust(32, b"\0") + bytes([0, 0, 1, 5]) + _le(0)
    seeds = [("djvu", lambda: CONTENTS.read_bytes()), ("djvu", lambda: (DJVU / "legends-index.djvu").read_bytes()),
             ("iwork", lambda: _zip({**pages, "Index/Document.iwa": _mutated(rng, pages["Index/Document.iwa"])})
              .getvalue()),
             ("iwork", lambda: _zip({"index.apxl": _mutated(rng, deck["index.apxl"].encode())}).getvalue()),
             ("xlsb", lambda: _zip({**book, (name := rng.choice(sorted(book))): _mutated(rng, book[name])}).getvalue()),
             ("hwp", lambda: _ole2({"FileHeader": header.ljust(256, b"\0"),
                                    "BodyText/Section0": _mutated(rng, section)}).getvalue())]
    started = time.monotonic()
    for round_ in range(300):
        kind, make = seeds[round_ % len(seeds)]
        data = make()
        if kind in ("djvu",):
            data = _mutated(rng, data)
        try:
            formats.office_text(io.BytesIO(data), kind, 10_000)
        except DocumentError:
            pass  # what a broken file is to raise
    assert time.monotonic() - started < 60


def test_hwpx_numbers_and_jb2_fail_only_as_document_errors(monkeypatch):
    # the readers of 2026-11-29: broken sections, archives, indexes and jb2 streams raise DocumentError only, and
    # within their clock. ocr is stood in for: what is fuzzed here is the decoding before it
    monkeypatch.setattr(formats, "DJVU_DEADLINE_S", 1)
    monkeypatch.setattr(formats, "DJVU_OCR_MIN_LEFT_S", 0)
    monkeypatch.setattr(formats.ocr, "unavailable", lambda: "")
    monkeypatch.setattr(formats.ocr, "image_text", lambda png, deadline_s: ("text", []))
    rng = random.Random(11)
    section = _hwpx_p("<hp:t>평가 대상은</hp:t>", '<hp:ctrl><hp:footNote><hp:subList><hp:p><hp:run><hp:t>각주</hp:t>'
                      '</hp:run></hp:p></hp:subList></hp:footNote></hp:ctrl>') + _hwpx_p(_hwpx_table(
                          _hwpx_cell(0, 0, _hwpx_p("<hp:t>등 급</hp:t>")) + _hwpx_cell(0, 1, _hwpx_p("<hp:t>은행</hp:t>"))))
    with zipfile.ZipFile(_numbers_2013()) as zf:
        numbers = {name: zf.read(name) for name in zf.namelist()}

    def hwpx():
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("Contents/section0.xml", _mutated(rng, f"<hs:sec {HWPX_NS}>{section}</hs:sec>".encode()))
        return buf.getvalue()

    seeds = [("hwpx", hwpx),
             ("iwork", lambda: _zip({**numbers, (name := rng.choice(sorted(numbers))): _mutated(rng, numbers[name])})
              .getvalue()),
             ("iwork", lambda: _zip({"index.xml": _mutated(rng, _numbers_2009().encode())}).getvalue()),
             ("djvu", lambda: _mutated(rng, STANZA.read_bytes())),
             ("djvu", lambda: _mutated(rng, POEMS.read_bytes()))]
    started = time.monotonic()
    for round_ in range(200):
        kind, make = seeds[round_ % len(seeds)]
        try:
            formats.office_text(io.BytesIO(make()), kind, 10_000)
        except DocumentError:
            pass  # what a broken file is to raise
    assert time.monotonic() - started < 60


# -- hostile files for the readers of 2026-11-29 (review 2026-11-29) -----------------------------

def _timed(limit, call, *args, **kwargs):
    """what `call` returns, within `limit` seconds."""
    started = time.monotonic()
    result = call(*args, **kwargs)
    took = time.monotonic() - started
    assert took < limit, f"{took:.2f} s"
    return result


def _numbers(tables, tiles, strings=((1, "s1"),)):
    """a numbers document of `tables` (name, [(tile number, tile id)], rows, columns), their models at ids
    100 on, each naming string list 40 of `strings`, and `tiles` ({id: [TileRowInfo]})."""
    models = []
    for number, (name, refs, height, columns) in enumerate(tables):
        store = (_field(3, b"".join(_field(1, _field(1, tile) + _field(2, _ref(ident))) for tile, ident in refs)
                           + _field(2, 256)) + _field(4, _ref(40)))
        models.append((100 + number, 6001, _field(1, "3DF1") + _field(4, store) + _field(6, height)
                       + _field(7, columns) + _field(8, name)))
    stored = [(ident, 6002, _field(1, 0) + _field(2, len(rows)) + b"".join(_field(5, row) for row in rows)
               + _field(7, 1)) for ident, rows in tiles.items()]
    entries = b"".join(_field(3, _field(1, key) + _field(2, 1) + _field(3, text)) for key, text in strings)
    return _zip({"Index/CalculationEngine.iwa": _iwa(*models), "Index/Tables/Tile.iwa": _iwa(*stored),
                 "Index/Tables/DataList.iwa": _iwa((40, 6005, _field(1, 1) + entries))})


def test_numbers_2013_follows_a_tile_named_again_once_and_counts_its_empty_rows(monkeypatch):
    # a 7.9 kb file whose table named one tile of 1,000 empty rows 1,000 times took past 70 s: no row of
    # them counted against the cap, and no clock ran (review 2026-11-29)
    rows = [_tile_row(n, [None] * 64) for n in range(300)]
    numbers = _numbers([("Big", [(0, 60)] * 300, 10**9, 64)], {60: rows})
    text, _, notes = _timed(2, formats.office_text, numbers, "iwork", 10_000)
    assert (text, notes) == ("## Big\n(empty)", ["table 'Big' names a part read before; such repeats are left out"])
    monkeypatch.setattr(formats, "BOOK_MAX_ELEMENTS", 10_000)  # 300 references, then 65 slots a row
    assert formats.office_text(numbers, "iwork", 10_000)[2] == [
        "table 'Big' names a part read before; such repeats are left out",
        "table 'Big': the first 0 rows of 1,000,000,000 (the tables came to 10,050 cells, past the cap of 10,000)"]


def test_numbers_2013_parses_a_string_list_its_tables_share_once():
    # 300 tables naming one list of 6,000 strings parsed it 300 times: 11.8 s (review 2026-11-29)
    tables = [(f"T{n}", [(0, 1000 + n)], 1, 1) for n in range(300)]
    tiles = {1000 + n: [_tile_row(0, [_cell5(3, 0x8, _key(1))])] for n in range(300)}
    numbers = _numbers(tables, tiles, [(key, f"s{key}") for key in range(1, 6001)])
    text, _, notes = _timed(3, formats.office_text, numbers, "iwork", 100_000)
    assert (text, notes) == ("\n\n".join(f"## T{n}\n|s1|\n|---|" for n in range(300)), [])


def test_numbers_2013_tables_end_by_their_clock_and_the_callers_deadline(monkeypatch):
    clock = []
    real = formats._iwa_cell

    def cell(*args):
        clock.append(1)  # each cell read moves the clock 100 s on
        return real(*args)

    with monkeypatch.context() as patch:
        patch.setattr(formats, "_iwa_cell", cell)
        patch.setattr(formats, "monotonic", lambda: 100.0 * len(clock))
        text, _, notes = formats.office_text(_numbers_2013(), "iwork", 10_000)
    assert text.startswith("A text box\n\n## Sheet 1: Budget\n|Item|Amount|When|\n|---|---|---|\n\n## tables\nBroken")
    assert notes == ["table 'Budget': the first 1 rows of 5 (out of time)", "tables not read: 'Broken' (out of time)"]
    # a pdf reading an attached document passes its own deadline
    text, _, notes = formats.office_text(_numbers_2013(), "iwork", 10_000, deadline=time.monotonic() - 1)
    assert text == ("A text box\n\n## sheets\nSheet 1\n\n## tables\nBudget\nBroken\n\n## text in the tables' cells\n"
                    "Item\nAmount\nWhen\nRent\nOld\nNever\nLost string\nRich text")
    assert notes == ["tables not read: 'Budget', 'Broken' (out of time)"]


def test_numbers_2013_cells_of_a_storage_not_known_leave_the_others():
    # a cell of storage version 6, or shorter than its header, cost the whole table its cells (review 2026-11-29)
    row = _tile_row(0, [_cell5(3, 0x8, _key(1)), bytes([6]) + bytes(11), b"\x05\x03\x00"])
    numbers = _numbers([("T", [(0, 60)], 1, 3)], {60: [row]})
    text, _, notes = _timed(2, formats.office_text, numbers, "iwork", 10_000)
    assert (text, notes) == ("## T\n|s1|\n|---|", ["table 'T': 2 cells not read (a cell of storage version 6, which "
                                                    "is not read)"])


def test_iwork_notes_are_cut_to_the_first_and_the_last_ones():
    # a note for each of thousands of tables (review 2026-11-29)
    models = [(100 + n, 6001, _field(1, "3DF1") + _field(8, f"T{n}")) for n in range(30)]
    text, _, notes = _timed(2, formats.office_text, _zip({"Index/CalculationEngine.iwa": _iwa(*models)}), "iwork",
                            10_000)
    assert text == "## tables\n" + "\n".join(f"T{n}" for n in range(30))
    unread = [f"table 'T{n}': its cells are not read: it has no cell storage" for n in range(30)]
    assert notes == [*unread[:10], "11 more notes", *unread[21:]]


def test_numbers_2009_reads_the_paragraphs_nested_in_a_cell_once():
    # 400 cells of 240 paragraphs, each in the one before: each paragraph was walked with all it holds, and
    # every event rebuilt its ancestors, 21.5 s (review 2026-11-29)
    content = "<sf:ct>" + "<sf:p>" * 240 + "x" + "</sf:p>" * 240 + "</sf:ct>"
    cells = f'<sf:t sf:ct="0">{content}</sf:t>' + f"<sf:t>{content}</sf:t>" * 199
    index = ('<ls:document xmlns:ls="http://developer.apple.com/namespaces/ls" ' + SF + '><ls:workspace-array>'
             '<ls:workspace ls:workspace-name="S"><sf:tabular-model sf:name="T"><sf:grid sf:numcols="4">'
             f'<sf:datasource>{cells}</sf:datasource></sf:grid></sf:tabular-model></ls:workspace>'
             '</ls:workspace-array></ls:document>')
    text, _, notes = _timed(3, formats.office_text, _zip({"index.xml": index}), "iwork", 100_000)
    assert (text, notes) == ("## S: T\n|x|x|x|x|\n|---|---|---|---|" + "\n|x|x|x|x|" * 49, [])


def test_keynote_2009_table_stays_with_its_slide():
    # a slide's table came out before the slide's own heading and text (review 2026-11-29)
    table = ('<sf:tabular-info><sf:tabular-model sf:name="Prices"><sf:grid sf:numcols="2" sf:numrows="2">'
             '<sf:datasource><sf:t sf:ct="0"><sf:ct sfa:s="Item"/></sf:t><sf:t><sf:ct sfa:s="Price"/></sf:t>'
             '<sf:t sf:ct="255"><sf:ct sfa:s="Tea"/></sf:t><sf:n sf:v="3.5"/></sf:datasource></sf:grid>'
             '</sf:tabular-model></sf:tabular-info>')
    slide = ("<key:slide><key:page><sf:drawables><sf:shape><sf:text-body><sf:p>{}</sf:p></sf:text-body></sf:shape>{}"
             "</sf:drawables></key:page></key:slide>")
    key = ('<key:presentation xmlns:key="http://developer.apple.com/namespaces/keynote2" ' + SF
           + ' xmlns:sfa="http://developer.apple.com/namespaces/sfa"><key:slide-list>'
           + slide.format("Slide one", "") + slide.format("Slide two", table) + "</key:slide-list></key:presentation>")
    text, _, notes = _timed(2, formats.office_text, _zip({"index.apxl": key}), "iwork", 10_000)
    assert (text, notes) == ("## slide 1\nSlide one\n\n## slide 2\nSlide two\n## Prices\n|Item|Price|\n|---|---|\n"
                             "|Tea|3.5|", [])


def test_hwpx_member_named_a_section_of_more_than_nine_digits_is_no_section():
    # a section number of 5,000 digits raised ValueError, past the 4,300 digits int() takes (review 2026-11-29)
    hwpx = _hwpx_file({0: _hwpx_p("<hp:t>본문</hp:t>"), "1" * 5000: _hwpx_p("<hp:t>숨은 구역</hp:t>")})
    text, _, notes = _timed(2, formats.office_text, hwpx, "hwpx", 10_000)
    assert (text, notes) == ("본문", [])


def test_hwpx_tables_past_64_columns_say_so_and_a_section_named_twice_is_read_once():
    # the columns past 64 were left out without a note, and a member named twice read twice (review 2026-11-29)
    row = "".join(_hwpx_cell(0, col, _hwpx_p(f"<hp:t>c{col}</hp:t>")) for col in range(70))
    text, _, notes = _timed(2, formats.office_text, _hwpx_file({0: _hwpx_p(_hwpx_table(row))}), "hwpx", 100_000)
    assert text == "|" + "|".join(f"c{col}" for col in range(64)) + "|\n|" + "---|" * 64
    assert notes == ["1 table of more than 64 columns: the first 64"]
    buf, section = io.BytesIO(), f"<hs:sec {HWPX_NS}>{_hwpx_p('<hp:t>한 번</hp:t>')}</hs:sec>"
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(zipfile.ZipInfo("mimetype"), "application/hwp+zip", zipfile.ZIP_STORED)
        zf.writestr("Contents/section0.xml", section)
        with pytest.warns(UserWarning, match="Duplicate name"):
            zf.writestr("Contents/section0.xml", section)
    text, _, notes = _timed(2, formats.office_text, buf, "hwpx", 10_000)
    assert (text, notes) == ("한 번", [])


class _ZpWriter:
    """a zp encoder (djvulibre's ZPCodec, as formats._Zp decodes it; the review's own, which rebuilt page 91's
    mask bit for bit): jb2 streams for what no book holds."""

    def __init__(self):
        self.a = self.subend = self.nrun = self.count = self.byte = 0
        self.buffer, self.delay, self.out = 0xFFFFFF, 25, bytearray()

    def _put(self, bit):
        if self.delay:
            self.delay -= self.delay < 0xFF
            return
        self.byte, self.count = self.byte << 1 | bit, self.count + 1
        if self.count == 8:
            self.out.append(self.byte & 0xFF)
            self.byte = self.count = 0

    def _emit(self, bit):
        self.buffer = ((self.buffer << 1) + bit) & 0xFFFFFFFF
        top, self.buffer = self.buffer >> 24, self.buffer & 0xFFFFFF
        if not top:
            self.nrun += 1
            return
        for put in [top == 1] + [top != 1] * self.nrun:
            self._put(int(put))
        self.nrun = 0

    def _shift(self):
        self._emit(1 - (self.subend >> 15))
        self.subend, self.a = (self.subend << 1) & 0xFFFF, (self.a << 1) & 0xFFFF

    def bit(self, bit, contexts, i):
        state = contexts[i]
        z = self.a + formats._ZP_DELTA[state]
        if bit != state & 1:
            z = 0x10000 - min(z, 0x6000 + ((z + self.a) >> 2))
            contexts[i] = formats._ZP_DOWN[state]
            self.subend += z
            self.a += z
            while self.a >= 0x8000:
                self._shift()
        elif z >= 0x8000:
            if self.a >= formats._ZP_THETA[state]:
                contexts[i] = formats._ZP_UP[state]
            self.a = min(z, 0x6000 + ((z + self.a) >> 2))
            if self.a >= 0x8000:
                self._shift()
        else:
            self.a = z

    def end(self):
        self.subend = 0x10000 if self.subend > 0x8000 else 0x8000 if self.subend else 0
        while self.buffer != 0xFFFFFF or self.subend:
            self._emit(1 - (self.subend >> 15))
            self.subend = (self.subend << 1) & 0xFFFF
        for put in [1] + [0] * self.nrun:
            self._put(put)
        while self.count:
            self._put(1)
        return bytes(self.out)


BIG = formats._JB2_BIG


class _Jb2Writer:
    """a jb2 page as formats._Jb2 decodes one: its size, marks for its library (record 2), copies of the first
    placed in rows of marks (record 7); each number in its tree of contexts, grown as djvulibre's CodeNum
    grows it."""

    def __init__(self, width, height):
        self.zp, self.direct, self.flags, self.marks = _ZpWriter(), bytearray(1 << 10), bytearray(2), 0
        self.states, self.left, self.right, self.roots = bytearray(1), [0], [0], {}
        self.number(0, 0, 11, "record")
        self.number(width, 0, BIG, "image size")
        self.number(height, 0, BIG, "image size")
        self.zp.bit(0, self.flags, 0)

    def _node(self):
        self.states.append(0)
        self.left.append(0)
        self.right.append(0)
        return len(self.states) - 1

    def number(self, value, low, high, kind):
        if kind not in self.roots:
            self.roots[kind] = self._node()
        node, negative, cutoff, phase, span = self.roots[kind], False, 0, 1, -1
        while True:
            decision = low >= cutoff or (high >= cutoff and value >= cutoff)
            if low < cutoff <= high:
                self.zp.bit(int(decision), self.states, node)
            if phase == 1:
                negative = not decision
                if negative:
                    value, low, high = -value - 1, -high - 1, -low - 1
                phase, cutoff = 2, 1
            elif phase == 2:
                if decision:
                    cutoff += cutoff + 1
                else:
                    phase, span = 3, (cutoff + 1) // 2
                    cutoff = 0 if span == 1 else cutoff - span // 2
            else:
                span //= 2
                if span != 1:
                    cutoff += span // 2 if decision else -(span // 2)
                elif not decision:
                    cutoff -= 1
            if span == 1:
                return
            children = self.right if decision else self.left
            if not children[node]:
                children[node] = self._node()
            node = children[node]

    def mark(self, rows):
        """a mark for the library: its rows of 0s and 1s, the top one first, each pixel in the context of its
        ten neighbours (_Jb2._direct)."""
        width = len(rows[0])
        self.number(2, 0, 11, "record")
        self.number(width, 0, BIG, "abs size x")
        self.number(len(rows), 0, BIG, "abs size y")
        up2 = up1 = bytearray(width + 5)
        for pixels in rows:
            row = bytearray(width + 5)
            ctx = (up2[1] << 9 | up2[2] << 8 | up2[3] << 7 | up1[0] << 6 | up1[1] << 5 | up1[2] << 4 | up1[3] << 3
                   | up1[4] << 2)
            above = [p1 << 2 | p2 << 7 for p1, p2 in zip(up1[5:], up2[4:])]
            for x, bit in enumerate(pixels):
                self.zp.bit(bit, self.direct, ctx)
                row[x + 2] = bit
                ctx = (ctx << 1 & 0x37A) | above[x] | bit
            up2, up1 = up1, row
        self.marks += 1
        return self

    def copy(self, dx, dy, new_row=True):
        """the library's first mark, placed dx, dy on from the start of the last row of marks (a new row; the
        page's top left corner before the first) or from the last mark."""
        self.number(7, 0, 11, "record")
        self.number(0, 0, self.marks - 1, "match")
        self.zp.bit(int(new_row), self.flags, 1)
        self.number(dx, -BIG - 1, BIG, "rel loc x last" if new_row else "rel loc x current")
        self.number(dy, -BIG - 1, BIG, "rel loc y last" if new_row else "rel loc y current")
        return self

    def end(self):
        self.number(11, 0, 11, "record")
        return self.zp.end()


def _bundle(*pages):
    """a bundled djvu document of `pages` (FORM:DJVU each), its directory's offsets left at 0."""
    directory = b"\x81" + len(pages).to_bytes(2, "big") + bytes(4 * len(pages))
    return io.BytesIO(b"AT&T" + _form(b"DJVM", _chunks((b"DIRM", directory)) + b"".join(pages)))


def _png_rows(png):
    """a png's rows as stored: each a filter byte, then its pixels."""
    return zlib.decompress(png[png.index(b"IDAT") + 4:png.index(b"IEND") - 8])


def test_jb2_writer_codes_marks_as_the_decoder_reads_them():
    # what the tests below build their pages with: page 91's first marks, coded again, decode to themselves
    dictionary, _ = _stanza_mask()
    writer = _Jb2Writer(100, 100)
    for shape in dictionary.shapes[:8]:
        writer.mark([[int(c) for c in format(row, f"0{shape.width}b")] for row in shape.rows])
    jb2 = formats._Jb2(writer.end(), time.monotonic() + 60, None)
    jb2.decode(page=True)
    assert [shape.rows for shape in jb2.shapes] == [shape.rows for shape in dictionary.shapes[:8]]


def test_jb2_marks_placed_far_off_the_page_are_left(monkeypatch):
    # a mark copied 262,143 pixels left of the row before, again and again, made each row an int of that many
    # bits more: 400 copies took 50 s or a MemoryError (review 2026-11-29)
    pictures = []
    monkeypatch.setattr(formats.ocr, "unavailable", lambda: "")
    monkeypatch.setattr(formats.ocr, "image_text", lambda png, deadline_s: (pictures.append(png), ("ink", []))[1])
    page = _Jb2Writer(64, 64).mark([[1]] * 64).copy(1, 0)  # a line of ink down the page's left edge
    for _ in range(150):
        page.copy(-BIG - 1, 63)
    text, _, notes = _timed(2, formats.office_text, io.BytesIO(b"AT&T" + _djvu_page((b"Sjbz", page.end()))), "djvu",
                            10_000)
    assert (text, notes) == ("ink", ["page 1 read by ocr from the mask (djvu's jb2), for want of a text layer; ocr "
                                     "can misread characters"])
    assert _png_rows(pictures[0]) == (b"\x00\x7f" + b"\xff" * 7) * 64  # 0 black: the one line of ink


def test_jb2_paints_a_mark_on_the_bytes_it_covers():
    # the widest page the pixel cap allows, a line of ink copied 1,024 times onto its left edge: each copy
    # shifted ints of 262,142 bits, 7.7 s (review 2026-11-29)
    page = _Jb2Writer(BIG, 190).mark([[1]] * 190).copy(1, 0)
    for _ in range(1023):
        page.copy(0, 189)
    jb2 = formats._Jb2(page.end(), time.monotonic() + 60, None)
    jb2.decode(page=True)
    rows = _timed(2, jb2.rows)
    assert (len(jb2.blits), len(rows), {bytes(row[:2]) for row in rows}) == (1024, 190, {b"\x80\x00"})
    assert sum(int.from_bytes(row).bit_count() for row in rows) == 190


def test_jb2_painting_looks_at_the_clock_every_4096_rows(monkeypatch):
    # the clock was looked at once every 1,024 marks: never while one mark of many rows was painted
    page = _Jb2Writer(8, 10_000).mark([[1]] * 10_000).copy(1, 0)
    jb2 = formats._Jb2(page.end(), time.monotonic() + 60, None)
    jb2.decode(page=True)
    looks = []
    monkeypatch.setattr(formats, "monotonic", lambda: looks.append(1) or 100.0 * len(looks))
    jb2.ends = 150.0
    with pytest.raises(formats._Late):
        jb2.rows()
    assert len(looks) == 2  # after 4,096 rows (100 s on this clock) and 8,192 (200 s)


def test_djvu_masks_too_thin_for_ocr_and_ocr_faults_leave_the_other_pages(monkeypatch):
    # a strip of 5,000 x 10 pixels made rapidocr raise cv2.error, and its fault lost the document's text
    # layers (review 2026-11-29); rapidocr reads pictures in sides of multiples of 32
    def read(png, deadline_s):
        width, height = int.from_bytes(png[16:20], "big"), int.from_bytes(png[20:24], "big")
        if min(width, height) < 32:
            raise RuntimeError("cv2.error, as rapidocr raised on a strip")
        calls.append((width, height))
        if len(calls) == 1:
            raise formats.ocr.OcrError("ocr could not read a picture of 64 x 64 pixels")
        return "page five's words", []

    calls = []
    monkeypatch.setattr(formats.ocr, "unavailable", lambda: "")
    monkeypatch.setattr(formats.ocr, "image_text", read)
    ink = [[1] * 8] * 8
    pages = [_djvu_page(_txta("page one's text layer")),
             _djvu_page((b"Sjbz", _Jb2Writer(5000, 10).mark(ink).copy(1, 0).end())),
             _djvu_page((b"Sjbz", _Jb2Writer(64, 64).mark(ink).copy(1, 0).end())),
             _djvu_page((b"Sjbz", _Jb2Writer(64, 64).end())),
             _djvu_page((b"Sjbz", _Jb2Writer(64, 64).mark(ink).copy(1, 0).end()))]
    text, _, notes = _timed(5, formats.office_text, _bundle(*pages), "djvu", 10_000)
    assert text == "## page 1\npage one's text layer\n\n## page 5\npage five's words"
    assert notes == ["page 2: its mask of 5,000 x 10 pixels is too thin for ocr (under 32 pixels across at the size "
                     "ocr reads it)", "page 3: ocr could not read a picture of 64 x 64 pixels",
                     "page 5 read by ocr from the mask (djvu's jb2), for want of a text layer; ocr can misread "
                     "characters", "page 4: ocr found no text in the mask"]
    assert calls == [(64, 64), (64, 64)]


def test_djvu_text_layers_read_stay_when_the_chunks_run_past_the_cap(monkeypatch):
    # a chunk past DJVU_MAX_CHUNKS lost the text layers read before it (review 2026-11-29)
    monkeypatch.setattr(formats, "DJVU_MAX_CHUNKS", 12)
    pages = _bundle(_djvu_page(_txta("first page")), _djvu_page(_txta("second page")),
                    _djvu_page(*[(b"ANTa", b"x")] * 20))
    text, _, notes = _timed(2, formats.office_text, pages, "djvu", 10_000)
    assert (text, notes) == ("## page 1\nfirst page\n\n## page 2\nsecond page", ["cut: more than 12 chunks"])
    # 25 pages whose text layers break, one that reads, one past the cap: the first notes and the last ones
    data = CONTENTS.read_bytes()
    at = data.find(b"TXTz")
    broken = _djvu_page((b"TXTz", data[at + 8:at + 8 + 822]))
    monkeypatch.setattr(formats, "DJVU_MAX_CHUNKS", 1 + 3 * 26 + 6)  # the directory, 3 chunks a page
    pages = _bundle(*[broken] * 25, _djvu_page(_txta("the page read")), _djvu_page(*[(b"ANTa", b"x")] * 20))
    text, _, notes = _timed(2, formats.office_text, pages, "djvu", 10_000)
    assert text == "## page 26\nthe page read"
    assert notes == [*[f"page {n}: the bzz data ends early" for n in range(1, 11)], "7 more notes",
                     *[f"page {n}: the bzz data ends early" for n in range(18, 26)], "cut: more than 85 chunks"]


def test_djvu_ends_by_the_callers_deadline(monkeypatch):
    # a pdf reading an attached djvu passes its deadline: the djvu's own 30 s clock ran past it (review
    # 2026-11-29)
    monkeypatch.setattr(formats.ocr, "unavailable", lambda: "")
    monkeypatch.setattr(formats.ocr, "image_text", lambda png, deadline_s: ("words", []))
    started = time.monotonic()
    with pytest.raises(DocumentError, match=r"^its page has no text layer, and its mask is not read: ocr ran out of "
                                            r"time$"):
        formats.office_text(io.BytesIO(STANZA.read_bytes()), "djvu", 10_000, deadline=time.monotonic() + 2)
    assert time.monotonic() - started < 2
    assert formats.office_text(io.BytesIO(CONTENTS.read_bytes()), "djvu", 100_000, deadline=time.monotonic() - 1)[2] \
        == ["pages from 1 on not read: their text layers took past 0 s"]


def test_djvu_pages_of_a_broken_dictionary_each_name_its_fault(monkeypatch):
    # a dictionary that broke left its marker of being read, and the next page that included it was told it
    # included itself; 25 bytes of 0xff decoded records for 9.5 s (review 2026-11-29)
    monkeypatch.setattr(formats.ocr, "unavailable", lambda: "")
    monkeypatch.setattr(formats.ocr, "image_text", lambda png, deadline_s: ("words", []))
    poems = bytearray(POEMS.read_bytes())
    poems[1096:1121] = b"\xff" * 25  # dict0010.iff's dictionary (Djbz)
    poems += poems[1122:] + _djvu_page(_txta("page three's own text"))  # its page again, then a page of text
    poems[8:12] = (len(poems) - 12).to_bytes(4, "big")
    text, _, notes = _timed(2, formats.office_text, io.BytesIO(bytes(poems)), "djvu", 10_000)
    assert (text, notes) == ("## page 3\npage three's own text", ["page 1: a jb2 stream of more than 5,696 records",
                                                                   "page 2: a jb2 stream of more than 5,696 records"])


def test_xlsx_sheet_whose_root_is_a_row_reads_without_a_parent_to_clear():
    # a sheet whose root element is a <row> left no parent to clear after the row: an IndexError a fuzz input
    # found (2026-11-30)
    book = _zip({
        "xl/workbook.xml": f'<workbook {S} {R}><sheets><sheet name="data" sheetId="1" r:id="rId1"/></sheets></workbook>',
        "xl/_rels/workbook.xml.rels": _rels(("rId1", "worksheet", "worksheets/sheet1.xml")),
        "xl/worksheets/sheet1.xml": f'<row {S}><c r="A1" t="inlineStr"><is><t>alone</t></is></c></row>'})
    text, _, _ = formats.office_text(book, "xlsx", 100_000)
    assert "alone" in text
