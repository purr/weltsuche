"""offline tests of weltsuche/crawl.py: no network. the listings here and in
tests/helpers.py have the shape of the generated pages of apache (fancyindex
table), nginx (autoindex <pre>), iis (directory browsing), lighttpd
(mod_dirlisting), python's http.server and an s3 bucket's xml.
run: uv run --frozen pytest -q tests/test_crawl.py"""

import asyncio
import time
from types import SimpleNamespace

import pytest

from tests.helpers import APACHE, LISTING_SITE, NGINX, PYTHON, FakeSite, mem_rt, quick
from weltsuche import crawl as crawl_mod
from weltsuche import fetch as fetch_mod
from weltsuche import files as files_mod
from weltsuche import links as links_mod
from weltsuche.models import FetchReply, reply_json

IIS = """<html><head><title>files.example.com - /docs/</title></head><body><H1>files.example.com - /docs/</H1><hr>

<pre><A HREF="/">[To Parent Directory]</A><br><br>     Monday, May 13, 2019 10:22 AM        &lt;dir&gt; <A HREF="/docs/old/">old</A><br>      5/13/2019 10:22 AM      1234567 <A HREF="/docs/manual.pdf">manual.pdf</A><br></pre><hr></body></html>"""


LIGHTTPD = """<?xml version="1.0" encoding="iso-8859-1"?>
<html><head><title>Index of /files/</title></head><body>
<h2>Index of /files/</h2>
<div class="list"><table summary="Directory Listing" cellpadding="0" cellspacing="0">
<thead><tr><th class="n">Name</th><th class="m">Last Modified</th><th class="s">Size</th><th class="t">Type</th></tr></thead>
<tbody>
<tr class="d"><td class="n"><a href="../">Parent Directory</a>/</td><td class="m">&nbsp;</td><td class="s">- &nbsp;</td><td class="t">Directory</td></tr>
<tr><td class="n"><a href="spec.pdf">spec.pdf</a></td><td class="m">2019-May-13 10:22:00</td><td class="s">20.5K</td><td class="t">application/pdf</td></tr>
</tbody></table></div><div class="foot">lighttpd/1.4.59</div></body></html>"""


S3 = """<?xml version="1.0" encoding="UTF-8"?>
<ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/"><Name>bucket</Name><Prefix>docs/</Prefix><Marker></Marker><MaxKeys>1000</MaxKeys><Delimiter>/</Delimiter><IsTruncated>false</IsTruncated>
<Contents><Key>docs/manual.pdf</Key><LastModified>2020-01-02T03:04:05.000Z</LastModified><ETag>"x"</ETag><Size>2048</Size><StorageClass>STANDARD</StorageClass></Contents>
<Contents><Key>docs/</Key><LastModified>2020-01-02T03:04:05.000Z</LastModified><Size>0</Size></Contents>
<CommonPrefixes><Prefix>docs/old/</Prefix></CommonPrefixes>
</ListBucketResult>"""


ORDINARY = """<html><head><title>Index of Products | Example Diesel</title></head><body>
<nav><a href="/">Home</a> <a href="/about">About</a> <a href="/login">Login</a></nav>
<h1>Index of Products</h1><p>Our nozzles: <a href="/products/dlla-150.html">DLLA 150</a>,
<a href="/products/catalog.pdf">catalog (PDF)</a>, <a href="https://cdn.other.net/x/sheet.pdf">sheet</a>,
<a href="/download.php?id=7">Download table (PDF)</a></p></body></html>"""


# -- listings ----------------------------------------------------------------------------

@pytest.mark.parametrize("html, url, kind", [
    (APACHE, "https://files.example.org/pub/manuals/", "apache"),
    (NGINX, "https://files.example.org/pub/manuals/bosch/", "nginx"),
    (IIS, "https://files.example.com/docs/", "iis"),
    (LIGHTTPD, "https://h.example.net/files/", "lighttpd"),
    (PYTHON, "http://h.example.net:8000/", "python"),
    (S3, "https://bucket.s3.amazonaws.com/?prefix=docs/&delimiter=/", "s3"),
    (ORDINARY, "https://www.example-diesel.com/products/", ""),
])
def test_listing_kind(html, url, kind):
    assert crawl_mod.listing_kind(html, url) == kind


def test_generic_listing_by_shape():
    rows = "".join(f'<a href="file{i}.pdf">file{i}.pdf</a><br>' for i in range(8))
    html = f'<html><head><title>/stuff/</title></head><body><a href="../">up</a><br>{rows}</body></html>'
    assert crawl_mod.listing_kind(html, "https://h.example.net/stuff/") == "generic"
    # the same links on a page with navigation to elsewhere is no listing
    nav = "".join(f'<a href="/section{i}/">s{i}</a>' for i in range(8))
    assert crawl_mod.listing_kind(html.replace("<body>", "<body>" + nav), "https://h.example.net/stuff/") == ""


def test_apache_entries_sizes_dates_dirs():
    e = crawl_mod.listing_entries(APACHE, "https://files.example.org/pub/manuals/")
    pdf = e["https://files.example.org/pub/manuals/DLLA_nozzle_table.pdf"]
    assert (pdf.name, pdf.is_dir, pdf.size, pdf.modified) == ("DLLA_nozzle_table.pdf", False, "1.2 MB", "2019-05-13 10:22")
    assert e["https://files.example.org/pub/manuals/bosch/"].is_dir
    # a file named like a number is not its own size
    assert e["https://files.example.org/pub/manuals/2019"].size == "345 KB"


def test_nginx_entries_truncated_name_and_bytes():
    e = crawl_mod.listing_entries(NGINX, "https://files.example.org/pub/manuals/bosch/")
    assert e["https://files.example.org/pub/manuals/bosch/0445110183.pdf"].size == "1.2 MB"
    assert e["https://files.example.org/pub/manuals/bosch/0445110183.pdf"].modified == "13-May-2019 10:22"
    long = e["https://files.example.org/pub/manuals/bosch/a_very_long_file_name_that_nginx_truncates_in_its_listing.pdf"]
    assert long.name == "a_very_long_file_name_that_nginx_truncates_in_its_listing.pdf" and long.size == "2 KB"
    assert e["https://files.example.org/pub/manuals/bosch/cri/"].is_dir


def test_iis_lighttpd_python_s3_entries():
    iis = crawl_mod.listing_entries(IIS, "https://files.example.com/docs/")
    assert iis["https://files.example.com/docs/old/"].is_dir
    assert iis["https://files.example.com/docs/manual.pdf"].size == "1.2 MB"
    assert iis["https://files.example.com/docs/manual.pdf"].modified == "5/13/2019 10:22 AM"
    lt = crawl_mod.listing_entries(LIGHTTPD, "https://h.example.net/files/")
    assert lt["https://h.example.net/files/spec.pdf"].size == "20 KB" and lt["https://h.example.net/files/spec.pdf"].modified
    py = crawl_mod.listing_entries(PYTHON, "http://h.example.net:8000/")
    assert py["http://h.example.net:8000/price%20list.pdf"].name == "price list.pdf"
    s3 = crawl_mod.listing_entries(S3, "https://bucket.s3.amazonaws.com/?prefix=docs/&delimiter=/", "s3")
    assert s3["https://bucket.s3.amazonaws.com/docs/manual.pdf"].size == "2 KB"
    assert s3["https://bucket.s3.amazonaws.com/?prefix=docs/old/&delimiter=/"].is_dir
    assert not any(u.endswith("/docs/") for u in s3)  # a folder placeholder is no file


def test_url_helpers():
    assert crawl_mod.ext_of("https://h/a/b.PDF") == "pdf" and crawl_mod.ext_of("https://h/docs/v2.1") == ""
    assert crawl_mod.fileish("https://h/download.php?id=5") and crawl_mod.fileish("https://h/getfile/123")
    assert not crawl_mod.fileish("https://h/downloads/") and not crawl_mod.fileish("https://h/docs/intro")
    # ti.com's datasheets and notes: a folder named after the type, no extension
    assert crawl_mod.fileish("https://www.ti.com/lit/pdf/SLOA277")
    assert crawl_mod.secret("https://h/.git/") and crawl_mod.secret("https://h/keys/server.pem")
    assert crawl_mod.secret("https://h/x/.env") and not crawl_mod.secret("https://h/manual.pdf")
    assert crawl_mod.trap("https://h/wp-login.php") and crawl_mod.trap("https://h/user/login")
    assert crawl_mod.trap("https://h/x?action=logout") and not crawl_mod.trap("https://h/administrative/docs/")
    def which(match, *pairs):
        return asyncio.run(links_mod.Matcher(match).which(list(pairs)))

    assert which(r"\.pdf$", ("https://h/a.pdf", ""), ("https://h/a.html", "")) == [True, False]
    assert which("datasheet manual", ("https://h/x", "Service Manual"), ("https://h/x", "price list")) == [True, False]
    assert which("c++", ("https://h/c++/", "")) == [True]  # no valid expression: taken as words


# -- crawl -------------------------------------------------------------------------------

def run_crawl(monkeypatch, pages, url, **kw):
    site = FakeSite(pages, kw.pop("delay", 0.0))
    monkeypatch.setattr(fetch_mod, "fetch", site.fetch)
    reply = asyncio.run(crawl_mod.crawl(mem_rt(), url, **kw))
    return reply, [u for u, _ in site.calls]


def test_crawl_walks_a_listing_into_its_subdirectories(monkeypatch):
    reply, calls = run_crawl(monkeypatch, LISTING_SITE, "https://files.example.org/pub/manuals/", match=r"\.pdf$",
                             depth=1)
    assert calls == ["https://files.example.org/pub/manuals/", "https://files.example.org/pub/manuals/bosch/"]
    assert [p.listing for p in reply.pages_crawled] == ["apache", "nginx"]
    urls = {link.url: link for link in reply.links}
    table = urls["https://files.example.org/pub/manuals/DLLA_nozzle_table.pdf"]
    assert table.size == "1.2 MB" and table.found_on == "https://files.example.org/pub/manuals/"
    assert "https://files.example.org/pub/manuals/bosch/0445110183.pdf" in urls
    # match filters the reply, not the walk: no directory is returned, bosch/ was walked
    assert not any(link.is_dir for link in reply.links)
    # one level deeper than depth=1, named; the parent and the sort links are never fetched
    assert any("one level deeper than depth=1" in n for n in reply.notes)
    assert any("sort and view links" in n for n in reply.notes)
    assert "https://files.example.org/pub/" not in calls
    # .env and .git/ are neither listed nor walked
    assert not any(".env" in u or ".git" in u for u in urls) and not any(".git" in c for c in calls)
    assert any("key or credential files left out" in n for n in reply.notes)


def test_crawl_lists_directories_without_match(monkeypatch):
    reply, _ = run_crawl(monkeypatch, LISTING_SITE, "https://files.example.org/pub/manuals/", depth=0)
    dirs = [link.url for link in reply.links if link.is_dir]
    assert dirs == ["https://files.example.org/pub/manuals/bosch/"]


def test_crawl_caps_say_what_they_cut(monkeypatch):
    subdirs = "".join(f'<a href="d{i}/">d{i}/</a>\n' for i in range(5))
    pages = {"https://h.example.net/top/": f"<html><head><title>Index of /top/</title></head><body><h1>Index of /top/</h1><pre><a href=\"../\">../</a>\n{subdirs}</pre></body></html>"}
    reply, calls = run_crawl(monkeypatch, pages, "https://h.example.net/top/", depth=2, max_pages=2)
    assert len(calls) == 2
    assert any("max_pages=2 reached: 4 more pages were queued and not read" in n for n in reply.notes)
    # the subdirectories that failed (404 here) say so
    assert reply.pages_crawled[1].error == "http 404"


def test_crawl_stays_on_its_host_and_filters_the_reply(monkeypatch):
    pages = {"https://www.example-diesel.com/products/": ORDINARY,
             "https://www.example-diesel.com/products/dlla-150.html": "<html><body><a href='/x.pdf'>x</a></body></html>"}
    reply, calls = run_crawl(monkeypatch, pages, "https://www.example-diesel.com/products/", depth=1)
    assert "https://cdn.other.net/x/sheet.pdf" not in calls and "https://www.example-diesel.com/login" not in calls
    # files and download links are listed, never fetched
    assert "https://www.example-diesel.com/products/catalog.pdf" not in calls
    assert "https://www.example-diesel.com/download.php?id=7" not in calls
    assert "https://www.example-diesel.com/products/dlla-150.html" in calls
    urls = [link.url for link in reply.links]
    assert "https://cdn.other.net/x/sheet.pdf" not in urls  # same_site=True
    assert "https://www.example-diesel.com/x.pdf" in urls
    assert any("login, logout, admin" in n for n in reply.notes)
    reply, _ = run_crawl(monkeypatch, pages, "https://www.example-diesel.com/products/", depth=0, same_site=False)
    assert "https://cdn.other.net/x/sheet.pdf" in [link.url for link in reply.links]
    assert any("links to other hosts or ports listed, not walked" in n for n in reply.notes)


def test_crawl_never_follows_a_redirect_off_the_site(monkeypatch):
    pages = {"https://h.example.net/a/": ("<html><body><a href='/b/'>b</a></body></html>", "https://elsewhere.org/a/")}
    reply, calls = run_crawl(monkeypatch, pages, "https://h.example.net/a/", depth=2)
    assert calls == ["https://h.example.net/a/"]
    assert "redirected off the site to https://elsewhere.org/a/" in reply.error and not reply.links


def test_crawl_of_an_archived_copy_leads_to_the_live_site(monkeypatch):
    wayback = "https://web.archive.org/web/20250101000000id_/https://h.example.net/docs/"
    pages = {"https://h.example.net/docs/": ("<html><body><a href='/docs/a.pdf'>a</a></body></html>", wayback)}
    reply, _ = run_crawl(monkeypatch, pages, "https://h.example.net/docs/", depth=0)
    assert [link.url for link in reply.links] == ["https://h.example.net/docs/a.pdf"]
    assert any("archived copy" in n for n in reply.notes)


def test_crawl_of_a_file_crawls_its_directory(monkeypatch):
    reply, calls = run_crawl(monkeypatch, LISTING_SITE, "https://files.example.org/pub/manuals/DLLA_nozzle_table.pdf",
                             depth=0)
    assert calls == ["https://files.example.org/pub/manuals/"]
    assert any("is a file (pdf)" in n for n in reply.notes)


def test_crawl_refuses_local_addresses_without_a_request(monkeypatch):
    reply, calls = run_crawl(monkeypatch, {}, "http://127.0.0.1/admin/")
    assert reply.error.startswith("refused") and calls == []
    reply, calls = run_crawl(monkeypatch, {}, "file:///etc/passwd")
    assert reply.error.startswith("refused") and calls == []


def test_crawl_deadline_names_what_was_not_read(monkeypatch):
    reply, _ = run_crawl(monkeypatch, LISTING_SITE, "https://files.example.org/pub/manuals/", depth=1,
                         delay=0.5, deadline_s=0.2)
    assert reply.pages_crawled[0].error.startswith("not finished within the crawl's")
    assert reply.error.startswith("the start page could not be read")


def test_crawl_walks_an_s3_bucket(monkeypatch):
    sub = S3.replace("docs/manual.pdf", "docs/old/legacy.pdf").replace("<CommonPrefixes><Prefix>docs/old/</Prefix></CommonPrefixes>", "")
    pages = {"https://bucket.s3.amazonaws.com/?prefix=docs/&delimiter=/": S3,
             "https://bucket.s3.amazonaws.com/?prefix=docs/old/&delimiter=/": sub}
    reply, calls = run_crawl(monkeypatch, pages, "https://bucket.s3.amazonaws.com/?prefix=docs/&delimiter=/",
                             match=r"\.pdf$", depth=1)
    assert len(calls) == 2
    assert [link.url for link in reply.links] == ["https://bucket.s3.amazonaws.com/docs/manual.pdf",
                                                  "https://bucket.s3.amazonaws.com/docs/old/legacy.pdf"]


def test_replies_keep_under_their_budget():
    links = [crawl_mod.CrawlLink(url=f"https://h.example.net/pub/{'x' * 120}/{i}.pdf", text=f"{i}.pdf",
                                 found_on="https://h.example.net/pub/") for i in range(1500)]
    r = crawl_mod._fit(crawl_mod.CrawlReply(start="https://h.example.net/pub/", links=links, total_links=1500))
    assert len(reply_json(r)) <= crawl_mod.REPLY_MAX_CHARS and r.total_links == 1500
    assert "more links left out to keep the reply under" in r.notes[-1]
    pages = [FetchReply(url=f"https://h/{i}.pdf", text="y" * 9000, chars_total=9000, offset=0, chars_returned=9000,
                        truncated=False) for i in range(5)]
    files = [files_mod.FoundFile(url=f"https://h/{'z' * 200}/{i}.pdf", filetype="pdf") for i in range(100)]
    f = files_mod.fit(files_mod.FilesReply(query="q", files=files, pages=pages, total=100), limit=30_000)
    assert len(reply_json(f)) <= 30_000
    assert any("passages of the files read were cut" in n for n in f.notes) and all(p.truncated for p in f.pages)


def test_crawl_prefers_named_pages_within_a_level(monkeypatch):
    listing = ("<html><head><title>Index of /x/</title></head><body><h1>Index of /x/</h1><pre><a href=\"../\">../</a>\n"
               + "".join(f'<a href="{n}/">{n}/</a>\n' for n in ("alpha", "beta", "denso", "gamma")) + "</pre></body></html>")
    reply, calls = run_crawl(monkeypatch, {"https://h.example.net/x/": listing}, "https://h.example.net/x/",
                             depth=1, max_pages=2, prefer="denso injector")
    assert calls[1] == "https://h.example.net/x/denso/"


# -- hostile hrefs, listings and buckets -------------------------------------------------

def test_a_malformed_href_costs_its_link_not_the_crawl(monkeypatch):
    # links.extract raised ValueError on either href, and the crawl lost everything with it;
    # it now skips such hrefs and counts them
    page = ('<html><body><a href="http://[::1">bad</a><a href="http://ex＃ample.com@evil.com/">nfkc</a>'
            '<a href="/docs/a.pdf">a</a><a href="/next.html">next</a></body></html>')
    reply, calls = run_crawl(monkeypatch, {"https://h.example.net/": page}, "https://h.example.net/", depth=1)
    assert not reply.error and "https://h.example.net/next.html" in calls
    assert "https://h.example.net/docs/a.pdf" in [link.url for link in reply.links]
    assert any("2 malformed links" in n for n in reply.notes)
    listing = ('<html><head><title>Index of /x/</title></head><body><h1>Index of /x/</h1><pre><a href="../">../</a>\n'
               '<a href="http://[::1">bad</a>\n<a href="a.pdf">a.pdf</a>  01-Jan-2020 10:00  1234\n</pre></body></html>')
    assert crawl_mod.listing_kind(listing, "https://h.example.net/x/") == "nginx"
    assert crawl_mod.listing_entries(listing, "https://h.example.net/x/", "nginx")["https://h.example.net/x/a.pdf"].size == "1 KB"
    reply, calls = run_crawl(monkeypatch, {}, "http://[::1/x/")
    assert reply.error.startswith("not a url") and calls == []


def test_listing_lines_parse_in_linear_time():
    # 4000 unclosed anchors on one 248 kb line took 132 s before (2026-11-24)
    line = ("<a href='x'>" + "y" * 50) * 4000
    t = time.perf_counter()
    crawl_mod.listing_entries(f"<html><body><pre>{line}</pre></body></html>", "https://h.example.net/x/", "apache")
    assert time.perf_counter() - t < 5
    # 3000 entries on one line: each reads its own columns, the line is read once
    row = "".join(f'<a href="f{i}.pdf">f{i}.pdf</a> 13-May-2019 10:{i % 60:02d} {i + 1}K ' for i in range(3000))
    t = time.perf_counter()
    e = crawl_mod.listing_entries(f"<html><body><pre>{row}</pre></body></html>", "https://h.example.net/x/", "nginx")
    assert time.perf_counter() - t < 5
    f7 = e["https://h.example.net/x/f7.pdf"]
    assert (f7.size, f7.modified) == ("8 KB", "13-May-2019 10:07")


def test_secret_prefixes_of_a_bucket_are_neither_walked_nor_listed(monkeypatch):
    root = S3.replace("<CommonPrefixes>", "<CommonPrefixes><Prefix>docs/.git/</Prefix></CommonPrefixes><CommonPrefixes>", 1)
    url = "https://bucket.s3.amazonaws.com/?prefix=docs/&delimiter=/"
    reply, calls = run_crawl(monkeypatch, {url: root}, url, depth=1)
    assert "https://bucket.s3.amazonaws.com/?prefix=docs/old/&delimiter=/" in calls
    assert not any(".git" in c for c in calls) and not any(".git" in link.url for link in reply.links)
    assert any("key or credential files left out" in n for n in reply.notes)
    assert crawl_mod.secret("https://h/download.php?file=config/.env") and not crawl_mod.secret(url)


def test_a_path_style_bucket_on_any_host_keeps_its_bucket_in_the_urls(monkeypatch):
    # commondatastorage.googleapis.com/chromium-browser-snapshots/ listed every object without the bucket (live)
    xml = S3.replace("docs/", "Linux/").replace("Linux/old/", "Linux/x64/")
    url = "https://commondatastorage.googleapis.com/chromium-browser-snapshots/?delimiter=/&prefix=Linux/"
    e = crawl_mod.listing_entries(xml, url, "s3")
    assert "https://commondatastorage.googleapis.com/chromium-browser-snapshots/Linux/manual.pdf" in e
    sub = "https://commondatastorage.googleapis.com/chromium-browser-snapshots?prefix=Linux/x64/&delimiter=/"
    assert e[sub].is_dir
    reply, calls = run_crawl(monkeypatch, {url: xml}, url, depth=1)
    assert calls == [url, sub]
    assert files_mod.sibling_listing("https://commondatastorage.googleapis.com/chromium-browser-snapshots/Linux/a.zip") \
        == "https://commondatastorage.googleapis.com/chromium-browser-snapshots?prefix=Linux/&delimiter=/"


def test_every_folder_of_a_bucket_is_walked(monkeypatch):
    # its prefixes share one path: the cap of 3 query strings per path walked 3 of 33 (live)
    prefixes = "".join(f"<CommonPrefixes><Prefix>p{i}/</Prefix></CommonPrefixes>" for i in range(6))
    xml = S3.replace("<Prefix>docs/</Prefix>", "<Prefix></Prefix>").replace(
        "<CommonPrefixes><Prefix>docs/old/</Prefix></CommonPrefixes>", prefixes)
    url = "https://bucket.s3.amazonaws.com/?delimiter=/"
    reply, calls = run_crawl(monkeypatch, {url: xml}, url, depth=1, max_pages=10)
    assert len(calls) == 7 and not any("query strings on one path" in n for n in reply.notes)


def test_a_backtracking_match_is_refused_before_any_request(monkeypatch):
    reply, calls = run_crawl(monkeypatch, LISTING_SITE, "https://files.example.org/pub/manuals/", match=r"(\w+\s?)+\.pdf$")
    assert calls == [] and reply.error.startswith("match") and "repeats a group" in reply.error
    assert links_mod.backtracks(r"(.*)*x") and links_mod.backtracks(r"((ab)+c)+") and links_mod.backtracks(r"(a+){2,}")
    for fine in (r"\.pdf$", r"\.(pdf|xls)$", r"([a-z]+)\.pdf", r"[(+]+", r"(a+)?b", r"manual|handbuch", r"\(+"):
        assert not links_mod.backtracks(fine), fine


SHELL = ("<html><head><script src='/app.js'></script></head><body><div id='root'></div>" + "<!-- app -->" * 120
         + "</body></html>")


def test_the_browser_render_keeps_to_the_crawls_deadline(monkeypatch):
    budgets = []

    async def render(rt, url, lang=None, *, warmup=True, wait_s=None, budget_s=None):
        budgets.append(budget_s)
        await asyncio.sleep(30)

    monkeypatch.setattr(crawl_mod.browser_mod, "render", render)
    monkeypatch.setattr(crawl_mod, "RENDER_MIN_S", 0.2)
    t = time.perf_counter()
    reply, _ = run_crawl(monkeypatch, {"https://app.example.net/": SHELL}, "https://app.example.net/", depth=0,
                         deadline_s=1.5)
    assert time.perf_counter() - t < 4 and budgets and budgets[0] <= 1.5
    assert "no render within" in reply.pages_crawled[0].error
    # too little time left: no render is begun at all
    monkeypatch.setattr(crawl_mod, "RENDER_MIN_S", 15)
    budgets.clear()
    reply, _ = run_crawl(monkeypatch, {"https://app.example.net/": SHELL}, "https://app.example.net/", depth=0,
                         deadline_s=3)
    assert not budgets and "too few for a browser render" in reply.pages_crawled[0].error


def test_a_crawl_of_failed_pages_keeps_under_its_budget():
    pages = [crawl_mod.CrawledPage(url=f"https://h.example.net/p{i}", error="x" * 300, tried=["t" * 200] * 6)
             for i in range(60)]
    r = crawl_mod._fit(crawl_mod.CrawlReply(start="https://h.example.net/", pages_crawled=pages))
    assert len(reply_json(r)) <= crawl_mod.REPLY_MAX_CHARS and any("tried lists" in n for n in r.notes)


def test_the_walk_keeps_to_the_start_pages_ports(monkeypatch):
    page = ("<html><body><a href='http://h.example.net:6379/'>redis</a><a href='https://h.example.net/b.html'>b</a>"
            "<a href='http://h.example.net/c.html'>c</a></body></html>")
    reply, calls = run_crawl(monkeypatch, {"https://h.example.net/": page}, "https://h.example.net/", depth=1)
    assert "http://h.example.net:6379/" not in calls
    assert {"https://h.example.net/b.html", "http://h.example.net/c.html"} <= set(calls)
    assert "http://h.example.net:6379/" in [link.url for link in reply.links]  # listed, never read


LOOPBACK_NUMBERS = ["http://2130706433/", "http://0x7f000001/", "http://0177.0.0.1/", "http://127.1/", "http://0/",
                    "http://[::ffff:127.0.0.1]/", "http://10.1.2.3/"]


def test_numbers_curl_reads_as_local_addresses_are_refused(monkeypatch):
    # windows' getaddrinfo knows none of these; net.vet_url left them to curl, which connected to 127.0.0.1 (live)
    assert all(crawl_mod.private_host(u) for u in LOOPBACK_NUMBERS)
    assert not any(crawl_mod.private_host(u) for u in ("http://cafe.de/", "http://16843009/", "https://0x1.example/"))
    reply, calls = run_crawl(monkeypatch, {}, "http://2130706433/admin/")
    assert reply.error.startswith("refused") and calls == []

    class NoHttp:
        async def navigate(self, *a, **kw):
            raise AssertionError("a local address went out")

    p = asyncio.run(files_mod.probe(SimpleNamespace(http=NoHttp()), "http://0x7f000001:6379/x?download=1"))
    assert p.error.startswith("refused")


# -- document replies --------------------------------------------------------------------

def test_crawl_lists_a_document_reply_and_walks_no_html(monkeypatch):
    doc = FetchReply(url="https://h.example.net/docs/spec.docx", kind="document", status=200, title="spec",
                     text="<a href='/docs/other.pdf'>other</a>", chars_total=34, offset=0, chars_returned=34,
                     truncated=False)
    monkeypatch.setattr(fetch_mod, "fetch", FakeSite({doc.url: doc}).fetch)
    visit = asyncio.run(crawl_mod._visit(mem_rt(), doc.url, None, True, False, {"h.example.net"}))
    assert visit.page.document == "document" and visit.html is None


# -- regexes on hostile pages ------------------------------------------------------------

def test_s3_listing_stays_linear():
    base = "https://bucket.s3.amazonaws.com/"
    xml = ("<ListBucketResult><Contents><Key>a/b.pdf</Key><Size>2048</Size><LastModified>2024-01-02T03:04:05.000Z"
           "</LastModified></Contents><Contents><Key>broken</Key><Contents><Key>c.txt</Key><Size>5</Size></Contents>"
           "<CommonPrefixes><Prefix>docs/</Prefix></CommonPrefixes></ListBucketResult>")
    out = crawl_mod._s3_entries(xml, base)
    assert [(e.name, e.is_dir, e.size) for e in out.values()] == [("b.pdf", False, "2 KB"), ("c.txt", False, "5 B"),
                                                                   ("docs/", True, "")]
    # 32 kb of unclosed <Contents> took 1.5 s; a listing is read up to 4 mb
    for hostile in ("<Contents>" * 400_000, "<Contents>" + "<Key>" * 800_000, "<Contents>" + "a" * 4_000_000,
                    "<CommonPrefixes><Prefix>" * 160_000):
        assert quick(lambda t: crawl_mod._s3_entries(t, base), hostile) == {}


# -- listing urls and cut lists ----------------------------------------------------------

def test_listing_view_queries_are_one_pattern():
    assert files_mod._listing_url("https://h.example.org/pub/?C=M;O=A") == "https://h.example.org/pub/"
    assert files_mod._listing_url("https://h.example.org/pub/?p=2") == "https://h.example.org/pub/?p=2"
    page = "https://h.example.org/pub/"
    assert crawl_mod._listing_skip("https://h.example.org/pub/x/?C=S;O=D", "Size", page) == "sort"
    assert crawl_mod._listing_skip("https://h.example.org/pub/x/?sort=name", "Name", page) == "sort"
    # apache writes its switches in capitals: a page's own ?p=2 is an entry
    assert crawl_mod._listing_skip("https://h.example.org/pub/x/?p=2", "next", page) == ""


def test_cut_list_cuts_to_the_limit_and_keeps_ten():
    reply = crawl_mod.CrawlReply(start="https://h.example.net/",
                             links=[{"url": f"https://h.example.net/{i:04}", "text": "x" * 50, "found_on": "https://h.example.net/"} for i in range(400)])
    size = len(crawl_mod.reply_json(reply))
    kept, after = crawl_mod.cut_list(reply, "links", size, size // 4)
    assert 10 <= len(kept) < 400 and after <= size // 4 and kept[0].url == "https://h.example.net/0000"
    kept, after = crawl_mod.cut_list(reply, "links", size, 10)
    assert len(kept) == 10


def test_a_match_that_backtracks_unseen_ends_the_walk_with_an_error(monkeypatch):
    # crawl filtered with links' matcher in the event loop: (a|aa)+ passed backtracks() and ran there
    # (security review 2026-12-01)
    from weltsuche import request as request_mod
    monkeypatch.setattr(request_mod, "FIND_TIMEOUT_S", 1)
    page = f'<html><body><a href="/x.pdf">x</a><a href="/next">{"a" * 36}</a></body></html>'
    started = time.monotonic()
    reply, calls = run_crawl(monkeypatch, {"https://e.example/": page}, "https://e.example/", match=r"(a|aa)+\.pdf$",
                             depth=1)
    assert time.monotonic() - started < 6
    assert calls == ["https://e.example/"] and reply.links == [] and reply.timed_out
    assert reply.error.startswith(f"match {r'(a|aa)+\.pdf$'!r} stopped after 1s")
