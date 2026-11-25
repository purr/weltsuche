"""offline tests of what fetch.py took over from the 2026-10-31 copy: the onion
guard, archive privacy, extraction limits and menu pages, javascript
notices, bodies judged by their bytes (pdf, gzip, office), feeds, sitemaps
and json, the pdf reader, name lookups, reply slices and the page read cap.
no network: navigate, the cache and the routes are stand-ins."""

import asyncio
import contextlib
import gzip
import io
import socket
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from curl_cffi.requests.exceptions import DNSError
from pypdf import PageObject, PdfReader

from weltsuche import fetch as fetch_mod
from weltsuche import net, onion, pdftext, settings
from weltsuche.models import Page
from weltsuche.text import tokens

FORUMS = Path(__file__).parent / "pages" / "forums"
ONION = "http://" + "a" * 56 + ".onion/page"
W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'


def config(**over):
    return SimpleNamespace(**{**settings._keys(settings.EXAMPLE), **over})


def run(coro):
    return asyncio.run(coro)


def doc(body, ctype="text/html; charset=utf-8", url="https://e.org/a", raw=False, headers=None):
    body = body.encode() if isinstance(body, str) else body
    return fetch_mod._document(url, url, 200, ctype, body, "", raw, headers=headers)


class Cache:
    def __init__(self):
        self.gets, self.puts = [], []

    async def get(self, key, ttl):
        self.gets.append(key)

    async def put(self, key, value):
        self.puts.append(key)


def make_pdf(texts):
    """a pdf of one text line per page."""
    objs = ["<< /Type /Catalog /Pages 2 0 R >>", None, "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    kids = []
    for t in texts:
        stream = f"BT /F1 12 Tf 72 720 Td ({t}) Tj ET"
        objs.append(f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream")
        objs.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents {len(objs)} 0 R "
                    f"/Resources << /Font << /F1 3 0 R >> >> >>")
        kids.append(len(objs))
    objs[1] = f"<< /Type /Pages /Kids [{' '.join(f'{k} 0 R' for k in kids)}] /Count {len(kids)} >>"
    out, offsets = io.BytesIO(), []
    out.write(b"%PDF-1.4\n")
    for i, o in enumerate(objs, 1):
        offsets.append(out.tell())
        out.write(f"{i} 0 obj\n{o}\nendobj\n".encode())
    xref = out.tell()
    out.write(f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode())
    for off in offsets:
        out.write(f"{off:010d} 00000 n \n".encode())
    out.write(f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode())
    return out.getvalue()


# -- the onion guard ------------------------------------------------------------------

def test_an_onion_address_is_refused_before_anything_sees_it(monkeypatch):
    cache = Cache()

    async def navigate(*a, **kw):
        raise AssertionError("an onion address went out")

    async def rescue(*a, **kw):
        raise AssertionError("an onion address went to a rescue")

    loads = []

    async def load(url, *a, **kw):
        loads.append(url)
        raise onion.Refusal("tor is starting: bootstrapped 5% (conn); call again in 15 s")

    rt = SimpleNamespace(config=config(), cache=cache, http=SimpleNamespace(navigate=navigate),
                         onion=SimpleNamespace(load=load))
    monkeypatch.setattr(fetch_mod, "_rescue", rescue)
    reply = run(fetch_mod.fetch(rt, ONION))
    # through tor only (onion.Onion.load), the refusal as tor words it
    assert reply.error == "tor is starting: bootstrapped 5% (conn); call again in 15 s"
    assert loads == [ONION]
    assert cache.gets == [] and cache.puts == []
    # a forced route other than direct is refused without asking tor, and an onion host gets http://
    assert run(fetch_mod._forced(rt, ONION, "en", False, "wayback")).error == (
        "refused: an onion address is read through tor only, never by route='wayback': no archive, reader or "
        "browser is shown one; leave route out")
    assert loads == [ONION]
    assert fetch_mod._normalized("a" * 56 + ".onion/x", None, None)[0] == "http://" + "a" * 56 + ".onion/x"
    labels = [lbl for lbl, _ in fetch_mod._rescue_routes(
        SimpleNamespace(config=config(FETCH_RESCUE=list(fetch_mod.RESCUES)), http=net.Http(config(), None, ".")),
        "https://e.org/?u=" + "b" * 56, "en", False, False, Page(url="u", status=403, error="http 403"))]
    assert not {"wayback", "archive.today", "jina reader", "browser"} & set(labels)


# -- archive privacy ------------------------------------------------------------------

def _labels(url, first=None):
    rt = SimpleNamespace(config=config(FETCH_RESCUE=list(fetch_mod.RESCUES), IMPERSONATE_FALLBACKS=[]),
                         http=net.Http(config(), None, "."))
    first = first or Page(url="u", status=403, error="http 403")
    return [label for label, _ in fetch_mod._rescue_routes(rt, url, "en", False, False, first)]


@pytest.mark.parametrize("url", ["http://intranet/x", "https://printer.local/"])
def test_a_local_name_is_never_sent_to_an_archive_or_a_reader(monkeypatch, url):
    assert not {"wayback", "archive.today", "jina reader"} & set(_labels(url))
    assert {"wayback", "archive.today", "jina reader"} <= set(_labels("https://e.org/a"))


def test_the_archive_is_asked_without_the_token_and_jina_not_at_all(monkeypatch):
    url = "https://e.org/a?token=abc&q=1"
    assert "jina reader" not in _labels(url) and "wayback" in _labels(url)
    asked = []

    async def load_once(rt_, u, lang, raw, short=False, profile=None, spaced=True, gone=None):
        asked.append(u)
        return Page(url=u, error=fetch_mod._EMPTY_DOC)

    monkeypatch.setattr(fetch_mod, "_load_once", load_once)
    run(fetch_mod._wayback_captures(SimpleNamespace(config=config()), url))
    assert "url=https%3A%2F%2Fe.org%2Fa%3Fq%3D1&" in asked[0] and "token" not in asked[0]


def test_asked_as_drops_logins_fragments_and_secrets_only():
    assert fetch_mod.asked_as("https://u:p@e.org/a?b=1#f") == "https://e.org/a?b=1"
    assert fetch_mod.asked_as("https://e.org/a?B=1&a=2") == "https://e.org/a?B=1&a=2"
    assert fetch_mod.asked_as("https://e.org/a?PHPSESSID=9&x-amz-signature=s&id=3") == "https://e.org/a?id=3"


# -- extraction -------------------------------------------------------------------------

def test_a_xenforo_thread_is_read_post_by_post():
    html = (FORUMS / "xenforo.html").read_text(encoding="utf-8")
    page = doc(html, url="https://forum.example.com/threads/filter-clogs-after-two-weeks.1/")
    assert page.kind == "thread" and not page.error


def test_a_huge_page_is_its_visible_text_without_the_extractor(monkeypatch):
    def bare_extraction(*a, **kw):
        raise AssertionError("the extractor ran on 4.1 million characters")

    monkeypatch.setattr(fetch_mod.trafilatura, "bare_extraction", bare_extraction)
    html = "<html><head><title>Big</title></head><body>" + "<p>a line of a long page</p>" * 146_500 + "</body></html>"
    assert len(html) > 4_100_000
    page = doc(html)
    assert page.title == "Big" and page.text.startswith("a line of a long page")
    assert page.notes == [f"no main text found: this is the page's whole visible text, menus included; {len(html):,} "
                          f"characters of html are too many to look for the main text in"]


def test_a_page_of_links_is_its_visible_text_and_an_article_stays_one():
    links = "".join(f'<p><a href="/t/{i}">Topic number {i}</a></p>' for i in range(40))
    page = doc(f"<html><head><title>Index</title></head><body><main>{links}</main></body></html>")
    assert page.notes[0].endswith("an index or list page; the links tool lists its links with their addresses")
    words = " ".join(f"word{i % 50}" for i in range(3000))
    article = doc(f"<html><head><title>A</title></head><body><nav><a href='/'>Home</a></nav><article>"
                  f"<p>{words}</p><p>See <a href='/more'>more</a>.</p></article></body></html>")
    assert article.kind == "article" and article.notes == [] and article.text.startswith("word0 word1")


def test_a_short_page_that_mentions_javascript_is_its_notice():
    text = "您需要允许该网站执行 JavaScript" + "。" * 99
    assert len(text) == 120
    page = doc(f"<html><body><p>{text}</p></body></html>")
    assert page.error.startswith("no readable text: the page needs javascript ('您需要允许该网站执行 JavaScript")


@pytest.mark.parametrize("words", [5, 48])
def test_a_small_page_that_is_mostly_script_is_built_by_javascript(words):
    script = "<script>" + "var q = 1;" * 445 + "</script>"
    text = " ".join(["quotes"] * words)
    page = doc(f"<html><head><title>Quotes</title>{script}</head><body><p>{text}</p></body></html>")
    assert not page.error and fetch_mod._built_by_js(page)


# -- bodies judged by their bytes ---------------------------------------------------

def test_an_octet_stream_is_read_by_its_first_bytes():
    pdf = make_pdf(["hello pdf"])
    page = doc(pdf, "application/octet-stream")
    assert page.kind == "pdf" and page.text == "hello pdf"
    binary = b"\x89PNG\r\n\x1a\n\0\0" + b"x" * 5000
    assert not fetch_mod._worth("application/octet-stream", "https://e.org/f", binary[:4096])
    assert doc(binary, "application/octet-stream").error == (
        "a binary file served as application/octet-stream; fetch reads html, text, json, feeds, pdf and office "
        "documents")
    assert fetch_mod.readable("application/octet-stream") and not fetch_mod.readable("text/event-stream")


def test_a_gzipped_feed_is_a_list():
    rss = ('<?xml version="1.0"?><rss version="2.0"><channel><title>F</title>'
           '<item><title>First post</title><link>https://e.org/1</link></item></channel></rss>')
    page = doc(gzip.compress(rss.encode()), "application/x-gzip", url="https://e.org/feed.xml.gz")
    assert page.kind == "list" and page.text == "First post - https://e.org/1"
    assert page.notes == ["a feed: its 1 items, as the feed lists them", "unpacked from gzip"]


def test_a_docx_behind_a_download_address_is_a_document():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("word/document.xml", f"<w:document {W}><w:body><w:p><w:r><w:t>quarterly report</w:t></w:r>"
                                         f"</w:p></w:body></w:document>")
    page = doc(buf.getvalue(), "application/force-download", url="https://e.org/download.php?id=5",
               headers={"content-disposition": 'attachment; filename="r.docx"'})
    assert page.kind == "document" and page.text == "quarterly report"


def test_a_sitemap_lists_its_urls_decoded():
    xml = ('<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
           '<url><loc>https://e.org/a?x=1&amp;y=2</loc><lastmod>2026-01-02</lastmod></url></urlset>')
    page = doc(xml, "application/xml")
    assert page.kind == "list" and page.text == "https://e.org/a?x=1&y=2 (2026-01-02)"
    assert doc(xml, "application/xml", raw=True).text == xml


def test_a_feed_with_html_entities_and_bare_ampersands_lists_every_item():
    rss = ('<?xml version="1.0"?><rss version="2.0"><channel><title>F & co</title>'
           '<item><title>Tea&nbsp;time</title><link>https://e.org/1?a=1&b=2</link></item>'
           '<item><title>Second</title><link>https://e.org/2</link></item>'
           '<item><title>Third\x01</title><link>https://e.org/3</link></item></channel></rss>')
    page = doc(rss, "application/rss+xml")
    assert page.kind == "list" and page.notes == ["a feed: its 3 items, as the feed lists them"]
    assert page.text == "Tea time - https://e.org/1?a=1&b=2\nSecond - https://e.org/2\nThird - https://e.org/3"


def test_a_feed_whose_xml_breaks_says_so_and_keeps_its_text():
    rss = ('<?xml version="1.0"?><rss version="2.0"><channel><item><title>First post</title>'
           '<link>https://e.org/1</link></item><item><title>Broken</titel></item>'
           '<item><title>Third post</title><link>https://e.org/3</link></item></channel></rss>')
    page = doc(rss, "application/rss+xml")
    assert page.kind == "list" and page.text == "First post - https://e.org/1"
    assert page.notes == ["a feed: its 1 items, as the feed lists them",
                          "the xml stops after 1 items: broken xml (mismatched tag: line 1, column 136); "
                          "raw=true shows its source"]
    first = rss.replace("<title>First post</title>", "<title>First post</titel>")
    page = doc(first, "application/rss+xml")
    assert not page.error and page.kind == "article" and "Third post" in page.text
    assert ("the xml stops after 0 items: broken xml (mismatched tag: line 1, column 74); "
            "raw=true shows its source") in page.notes
    # a cut feed's last item is cut, not broken
    cut = fetch_mod._document("https://e.org/f", "https://e.org/f", 200, "application/rss+xml",
                              rss.replace("Broken</titel>", "Second</title>")[:-60].encode(), "cut at 300 bytes", False)
    assert cut.notes == ["a feed: its 2 items, as the feed lists them", "cut at 300 bytes"]


def test_a_sitemap_whose_xml_breaks_says_why_and_a_whole_one_says_nothing():
    head = '<?xml version="1.0"?><urlset><url><loc>https://e.org/a</loc></url>'
    page = doc(head + '<url><loc>https://e.org/b</lco></url></urlset>', "application/xml")
    assert page.text == "https://e.org/a"
    assert page.notes == ["a sitemap: 1 page urls", "the xml stops after 1 urls: broken xml (mismatched tag: line 1, "
                                                    "column 93); raw=true shows its source"]
    # a whole sitemap with a <loc> in a comment was counted as one more url
    page = doc(head + "<!-- <loc>https://e.org/old</loc> --></urlset>", "application/xml")
    assert page.notes == ["a sitemap: 1 page urls"]


def test_a_raw_reply_keeps_the_description():
    # find_projects reads a homepage raw and takes its description
    page = Page(url="u", kind="raw", text="<html>" + "x" * 2000, description="a tool for things")
    assert fetch_mod._reply(page, False, 0, 4_000_000).description == "a tool for things"


def test_big_json_is_shaped_to_the_reply_and_names_a_path():
    body = '{"total": 4000, "items": [' + ",".join(f'{{"id": {i}, "name": "item {i:05d}"}}' for i in range(4000)) + "]}"
    assert len(body) > 120_000
    page = doc(body, "application/json")
    assert page.kind == "json"
    reply = fetch_mod._reply(page, False, 5000, 2000)
    assert reply.offset == 0 and len(reply.text) <= 2000 and reply.text.startswith('{"total":4000,"items":[{"id":0')
    assert any("json_path 'items[0]'" in n for n in reply.notes)
    assert any(n.startswith("offset and focus do not apply to json") for n in reply.notes)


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


def test_an_html_page_at_a_files_address_says_so():
    page = doc("<html><body><p>" + "Download starting soon, please wait. " * 30 + "</p></body></html>",
               url="https://e.org/files/x.xlsx")
    assert ("the address names a .xlsx file but served an html page in its place, likely a download page; the file "
            "was not read; the links tool lists the page's links, the file's own if it is linked") in page.notes


# -- name lookups -----------------------------------------------------------------------

def test_a_lookup_that_failed_for_now_is_no_dead_site():
    e = DNSError("could not resolve host e.org: [Errno 11002] temporary failure")
    e.__cause__ = socket.gaierror(socket.EAI_AGAIN, "Temporary failure in name resolution")
    said = fetch_mod.network_error(e)
    assert said.startswith("network error, worth a retry later: the site's name could not be looked up for now")
    assert not fetch_mod._dead(Page(url="u", error=said))


# -- reply slices -------------------------------------------------------------------------

def test_a_dense_page_gets_fewer_characters_cut_at_a_paragraph(monkeypatch):
    rt = SimpleNamespace(config=config(), cache=Cache())
    text = "\n\n".join("这是一个关于中文网页的段落，" * 4 for _ in range(360))
    assert len(text) > 20_000

    async def read(rt_, url, lang, raw):
        return Page(url=url, text=text)

    monkeypatch.setattr(fetch_mod, "_read", read)
    reply = run(fetch_mod.fetch(rt, "https://e.org/zh"))
    # 3,000 tokens of chinese: about 3,000 characters, the token cost of 12,000 english ones
    assert tokens(reply.text) <= 3000 and 2500 < len(reply.text) <= 3100
    assert text[reply.next_offset - 2:reply.next_offset] == "\n\n"


def test_a_later_part_carries_only_its_cut_note():
    page = Page(url="u", text="word " * 4000, notes=["read through a reader"], tried=["direct: http 403"],
                description="a page")
    reply = fetch_mod._reply(page, False, 5000, 1000)
    assert reply.notes == ["cut at max_chars 1000: 5000-6000 of 20000 characters; offset=6000 reads on"]
    assert reply.tried == [] and reply.description == ""
    first = fetch_mod._reply(page, False, 0, 1000)
    assert first.tried == ["direct: http 403"] and first.description == ""
    short = fetch_mod._reply(page.model_copy(update={"text": "word " * 10}), False, 0, 1000)
    assert short.description == "a page"


def test_a_focus_every_passage_mentions_returns_the_page_from_its_start():
    text = "rust is fast\n" * 10
    piece, truncated, note = fetch_mod._focus(text, "rust", 10_000)
    assert piece is None and not truncated
    assert note == "focus 'rust': every part of the page mentions it; the page follows from its start"


def test_lang_and_scheme_are_normalized():
    assert fetch_mod._normalized("https://e.org/", "e\nn", None)[1] == "en"
    assert fetch_mod._normalized("https://e.org/", "chinese", None)[1] == "zh"
    assert fetch_mod._normalized("example.com:8080/a", None, None)[0] == "https://example.com:8080/a"
    assert fetch_mod._normalized("//example.com/x", None, None)[0] == "https://example.com/x"
    assert fetch_mod._normalized("localhost:3000/", None, None)[0] == "http://localhost:3000/"


# -- the page read cap -----------------------------------------------------------------------

def test_reads_past_four_times_the_turns_are_refused_at_once(monkeypatch):
    rt = SimpleNamespace(config=config(PAGES_IN_FLIGHT=8), cache=Cache())

    async def read(rt_, url, lang, raw):
        await asyncio.sleep(0.2)
        return Page(url=url, text="fine")

    monkeypatch.setattr(fetch_mod, "_read", read)

    async def many():
        return await asyncio.gather(*(fetch_mod.fetch(rt, f"https://e{i}.org/") for i in range(33)))

    replies = run(many())
    assert [r.error for r in replies[:32]] == [""] * 32
    assert replies[32].error == ("rate limited: 32 page reads are running or waiting in this process; call again "
                                 "later, with fewer pages")


def test_a_javascript_shell_answers_with_the_data_it_carries():
    url = "https://shop.example.org/item/7"
    html = ('<html><head><title>Item</title><script type="application/ld+json">{"@type": "Product", "name": "Kettle", '
            '"offers": {"price": "19.90"}}</script><script src="/app.js"></script></head>'
            '<body><div id="app">Loading</div></body></html>')

    class Resp:
        status_code, headers = 200, {"content-type": "text/html; charset=utf-8"}

        def __init__(self, u):
            self.url = u

    async def navigate(name, u, **kw):
        return Resp(u), html.encode(), ""

    cfg = config(FETCH_RESCUE=[])
    rt = SimpleNamespace(config=cfg, cache=Cache(), http=net.Http(cfg, None, "."))
    rt.http.navigate = navigate
    reply = run(fetch_mod.fetch(rt, url))
    assert reply.kind == "data" and reply.partial and '"name":"Kettle"' in reply.text
    assert reply.notes[0].startswith("built by javascript (7 characters of text in ")
    assert rt.cache.puts == []


def test_doc_version():
    assert fetch_mod.DOC_VERSION == 6
