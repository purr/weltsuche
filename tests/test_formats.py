"""offline checks of weltsuche/formats.py: office readers on documents built
here with zipfile, the zip caps, csv, gzip, Content-Disposition names, the
document sniff, sitemaps, feeds, embedded page data and link words."""

import gzip
import io
import zipfile

import pytest

from weltsuche import formats
from weltsuche.formats import DocumentError

W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
R = 'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'
REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PKG = 'xmlns="http://schemas.openxmlformats.org/package/2006/relationships"'
S = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'


def _zip(members, method=zipfile.ZIP_DEFLATED):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", method) as zf:
        for name, data in members.items():
            zf.writestr(name, data)
    return buf


def _rels(*rels):
    lines = "".join(f'<Relationship Id="{i}" Type="{REL}/{kind}" Target="{target}"/>' for i, kind, target in rels)
    return f"<Relationships {PKG}>{lines}</Relationships>"


def _p(text, props=""):
    return f"<w:p>{props}<w:r><w:t>{text}</w:t></w:r></w:p>"


def _docx():
    body = (_p("Intro", '<w:pPr><w:pStyle w:val="Heading1"/></w:pPr>')
            + _p("first item", '<w:pPr><w:numPr><w:ilvl w:val="0"/></w:numPr></w:pPr>')
            + '<w:p><w:r><w:t>see note</w:t></w:r><w:r><w:footnoteReference w:id="1"/></w:r>'
              '<w:r><w:commentReference w:id="3"/></w:r></w:p>'
            + "<w:tbl>" + "".join("<w:tr>" + "".join(f"<w:tc>{_p(c)}</w:tc>" for c in row) + "</w:tr>"
                                  for row in (("a", "b"), ("c", "d"))) + "</w:tbl>")
    header = f"<w:hdr {W}>{_p('Running head')}</w:hdr>"
    return _zip({
        "word/document.xml": f"<w:document {W}><w:body>{body}</w:body></w:document>",
        "word/_rels/document.xml.rels": _rels(("r1", "footnotes", "footnotes.xml"), ("r2", "comments", "comments.xml"),
                                              ("r3", "header", "header1.xml"), ("r4", "header", "header2.xml")),
        "word/footnotes.xml": f'<w:footnotes {W}><w:footnote w:type="separator" w:id="-1">{_p("---")}</w:footnote>'
                              f'<w:footnote w:id="1">{_p("the footnote")}</w:footnote></w:footnotes>',
        "word/comments.xml": f'<w:comments {W}><w:comment w:id="3" w:author="alice">{_p("a remark")}</w:comment>'
                             "</w:comments>",
        "word/header1.xml": header,
        "word/header2.xml": header,
    })


def test_docx_reads_headings_lists_tables_notes_and_headers_once():
    text, _, notes = formats.office_text(_docx(), "docx", 100_000)
    assert notes == []
    assert text == ("# Intro\n\n- first item\n\nsee note[^1][^c3]\n\n|a|b|\n|---|---|\n|c|d|\n\n"
                    "## footnotes\n[^1]: the footnote\n\n## comments\n[^c3]: alice: a remark\n\n"
                    "## headers and footers\nRunning head")


def _xlsx(cells, date1904=False):
    pr = '<workbookPr date1904="1"/>' if date1904 else ""
    return _zip({
        "xl/workbook.xml": f'<workbook {S} {R}>{pr}<sheets><sheet name="data" sheetId="1" r:id="rId1"/></sheets>'
                           "</workbook>",
        "xl/_rels/workbook.xml.rels": _rels(("rId1", "worksheet", "worksheets/sheet1.xml"),
                                            ("rId2", "sharedStrings", "sharedStrings.xml"),
                                            ("rId3", "styles", "styles.xml")),
        "xl/sharedStrings.xml": f"<sst {S}><si><t>when</t></si><si><r><t>wh</t></r><r><t>at</t></r></si></sst>",
        "xl/styles.xml": f'<styleSheet {S}><cellXfs count="2"><xf numFmtId="0"/><xf numFmtId="14"/></cellXfs>'
                         "</styleSheet>",
        "xl/worksheets/sheet1.xml": f"<worksheet {S}><sheetData>{cells}</sheetData></worksheet>",
    })


_DATE_ROWS = ('<row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1" t="s"><v>1</v></c></row>'
              '<row r="2"><c r="A2" s="1"><v>45000</v></c><c r="B2" t="b"><v>1</v></c></row>')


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
