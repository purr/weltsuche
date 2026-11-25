"""offline tests of weltsuche/files.py and weltsuche/crawl.py: no network.
the listings below have the shape of the generated pages of apache
(fancyindex table), nginx (autoindex <pre>), iis (directory browsing),
lighttpd (mod_dirlisting), python's http.server and an s3 bucket's xml.
run: uv run --frozen pytest -q tests/test_files.py"""

import asyncio
import json
import time
from types import SimpleNamespace

import pytest

from weltsuche import crawl as crawl_mod
from weltsuche import fetch as fetch_mod
from weltsuche import files as files_mod
from weltsuche import links as links_mod
from weltsuche import search as search_mod
from weltsuche import settings
from weltsuche.models import EngineStatus, FetchReply, Hit, SearchReply, reply_json


def config(**over):
    return SimpleNamespace(**{**settings._keys(settings.EXAMPLE), **over})


BUDGET = config().FILES_ENGINE_BUDGET


APACHE = """<!DOCTYPE HTML PUBLIC "-//W3C//DTD HTML 3.2 Final//EN">
<html><head><title>Index of /pub/manuals</title></head><body>
<h1>Index of /pub/manuals</h1>
<table>
<tr><th valign="top"><img src="/icons/blank.gif" alt="[ICO]"></th><th><a href="?C=N;O=D">Name</a></th><th><a href="?C=M;O=A">Last modified</a></th><th><a href="?C=S;O=A">Size</a></th><th><a href="?C=D;O=A">Description</a></th></tr>
<tr><th colspan="5"><hr></th></tr>
<tr><td valign="top"><img src="/icons/back.gif" alt="[PARENTDIR]"></td><td><a href="/pub/">Parent Directory</a></td><td>&nbsp;</td><td align="right">  - </td><td>&nbsp;</td></tr>
<tr><td valign="top"><img src="/icons/folder.gif" alt="[DIR]"></td><td><a href="bosch/">bosch/</a></td><td align="right">2019-05-13 10:22  </td><td align="right">  - </td><td>&nbsp;</td></tr>
<tr><td valign="top"><img src="/icons/layout.gif" alt="[   ]"></td><td><a href="DLLA_nozzle_table.pdf">DLLA_nozzle_table.pdf</a></td><td align="right">2019-05-13 10:22  </td><td align="right">1.2M</td><td>&nbsp;</td></tr>
<tr><td valign="top"><img src="/icons/unknown.gif" alt="[   ]"></td><td><a href="2019">2019</a></td><td align="right">2019-05-14 10:22  </td><td align="right">345K</td><td>&nbsp;</td></tr>
<tr><td valign="top"><img src="/icons/text.gif" alt="[TXT]"></td><td><a href=".env">.env</a></td><td align="right">2019-05-14 10:22  </td><td align="right">1K</td><td>&nbsp;</td></tr>
<tr><td valign="top"><img src="/icons/folder.gif" alt="[DIR]"></td><td><a href=".git/">.git/</a></td><td align="right">2019-05-14 10:22  </td><td align="right">  - </td><td>&nbsp;</td></tr>
<tr><th colspan="5"><hr></th></tr>
</table>
<address>Apache/2.4.41 (Ubuntu) Server at files.example.org Port 443</address>
</body></html>"""

NGINX = """<html>
<head><title>Index of /pub/manuals/bosch/</title></head>
<body>
<h1>Index of /pub/manuals/bosch/</h1><hr><pre><a href="../">../</a>
<a href="cri/">cri/</a>                                               13-May-2019 10:22                   -
<a href="0445110183.pdf">0445110183.pdf</a>                                     13-May-2019 10:22             1234567
<a href="a_very_long_file_name_that_nginx_truncates_in_its_listing.pdf">a_very_long_file_name_that_nginx_tru..&gt;</a> 14-May-2019 11:00                2048
</pre><hr></body>
</html>"""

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

PYTHON = """<!DOCTYPE HTML><html lang="en"><head><meta charset="utf-8"><title>Directory listing for /</title></head>
<body><h1>Directory listing for /</h1><hr><ul>
<li><a href="manuals/">manuals/</a></li>
<li><a href="price%20list.pdf">price list.pdf</a></li>
<li><a href="0445110184_DLLA.pdf">0445110184_DLLA.pdf</a></li>
</ul><hr></body></html>"""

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


# -- listings --------------------------------------------------------------------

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
    m = links_mod.matcher(r"\.pdf$")
    assert m("https://h/a.pdf", "") and not m("https://h/a.html", "")
    words = links_mod.matcher("datasheet manual")
    assert words("https://h/x", "Service Manual") and not words("https://h/x", "price list")
    assert links_mod.matcher("c++")("https://h/c++/", "")  # no valid expression: taken as words


# -- crawl -------------------------------------------------------------------------

class FakeSite:
    """fetch for a dict of url -> html (or (html, via), or a FetchReply)."""

    def __init__(self, pages, delay=0.0):
        self.pages = pages
        self.delay = delay
        self.calls = []

    async def fetch(self, rt, url, lang=None, max_chars=None, offset=0, raw=False, focus=None, rescue=True,
                    route=None, fresh=False):
        self.calls.append((url, rescue))
        if self.delay:
            await asyncio.sleep(self.delay)
        spec = self.pages.get(url)
        if spec is None:
            return FetchReply(url=url, status=404, error="http 404", chars_total=0, offset=0, chars_returned=0,
                              truncated=False)
        if isinstance(spec, FetchReply):
            return spec
        html, via = spec if isinstance(spec, tuple) else (spec, "")
        title = html.split("<title>", 1)[1].split("</title>", 1)[0] if "<title>" in html else ""
        return FetchReply(url=url, via=via, status=200, kind="raw", title=title, text=html, chars_total=len(html),
                          offset=0, chars_returned=len(html), truncated=False)


def _rt(**over):
    return SimpleNamespace(config=config(**over), cache=MemCache(), http=None)


def run_crawl(monkeypatch, pages, url, **kw):
    site = FakeSite(pages, kw.pop("delay", 0.0))
    monkeypatch.setattr(fetch_mod, "fetch", site.fetch)
    reply = asyncio.run(crawl_mod.crawl(_rt(), url, **kw))
    return reply, [u for u, _ in site.calls]


LISTING_SITE = {
    "https://files.example.org/pub/manuals/": APACHE,
    "https://files.example.org/pub/manuals/bosch/": NGINX,
    "https://files.example.org/pub/manuals/bosch/cri/": NGINX.replace("/bosch/", "/bosch/cri/"),
}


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
    from weltsuche.models import reply_json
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


# -- find_files: the pure parts ---------------------------------------------------------

def test_core_terms():
    assert files_mod.core_terms("Bosch CRI injector nozzle DLLA table") == "DLLA"
    assert files_mod.core_terms("STM32F103 datasheet") == "STM32F103"
    assert files_mod.core_terms("W124 Werkstatthandbuch") == "W124"
    assert files_mod.core_terms("0445110183 DLLA") == "0445110183"
    assert files_mod.core_terms("Denso injector nozzle cross reference") == "Denso injector"
    assert files_mod.core_terms("форсунка распылитель таблица применяемости") == "форсунка распылитель"


def test_script_lang_and_operators():
    assert files_mod._script_lang("форсунка распылитель", "en") == "ru"
    assert files_mod._script_lang("W124 Werkstatthandbuch", "en") == "en"
    assert files_mod._script_lang("数据手册", "en") == "zh" and files_mod._script_lang("取扱説明書 マニュアル", "en") == "ja"
    assert files_mod.split_operators("STM32F103 datasheet filetype:pdf site:st.com") == ("STM32F103 datasheet", ["pdf"], ["st.com"])


def test_plan_spends_each_engines_budget_on_the_best_dorks_first():
    budget, available = BUDGET, set(BUDGET)
    planned, skipped = files_mod.plan("0445110183 DLLA", ["pdf", "xls"], ["en", "ru"], [], budget, available)
    per = {}
    for p in planned:
        for e in p.engines:
            per[e] = per.get(e, 0) + 1
    assert all(n <= budget[e] for e, n in per.items()) and per["google"] == 1
    assert planned[0].text == "0445110183 DLLA (filetype:pdf OR filetype:xls)" and planned[0].engines == ["startpage", "google"]
    assert any(p.text == "0445110183 DLLA mime:pdf" and p.engines == ["yandex"] for p in planned)
    assert any(p.variant == "index-of" and p.text.startswith('intitle:"index of" 0445110183') for p in planned)
    assert skipped  # what the budget left out is named
    # baidu answers site: with a captcha: never sent one
    planned, _ = files_mod.plan("STM32F103", ["pdf"], ["zh"], ["st.com"], budget, available)
    assert not any("baidu" in p.engines for p in planned)
    planned, _ = files_mod.plan("STM32F103", ["pdf"], ["zh"], [], budget, available)
    assert "baidu" in planned[0].engines or any("baidu" in p.engines for p in planned)


def test_plan_hands_a_resting_engines_place_to_the_next_one_up():
    budget, available = {**BUDGET, "bing": 2}, set(BUDGET)
    calm, _ = files_mod.plan("DLLA 150", ["pdf"], ["en"], [], budget, available)
    by = {p.variant: p for p in calm}
    assert by["index-of"].text == 'intitle:"index of" DLLA pdf' and by["index-of"].engines == ["startpage"]
    assert by["index-text"].text == '"index of" "parent directory" DLLA pdf'
    assert by["index-text"].engines == ["yahoo", "duckduckgo"]
    stormy, _ = files_mod.plan("DLLA 150", ["pdf"], ["en"], [], budget, available, {"yahoo"})
    text = next(p for p in stormy if p.variant == "index-text")
    # the resting one keeps its dork (its fallbacks may answer), bing takes its place
    assert text.engines == ["yahoo", "duckduckgo", "bing"]


def test_classify_hits():
    pdf = {"pdf"}
    assert files_mod.classify("https://www.st.com/resource/en/datasheet/stm32f103c8.pdf", "", "", pdf) == ("file", "pdf")
    assert files_mod.classify("https://h/a/b.XLSX", "", "", {"xls", "xlsx"}) == ("file", "xlsx")
    assert files_mod.classify("https://h/pub/", "Index of /pub", "", pdf) == ("dir", "")
    assert files_mod.classify("https://search.brave.com/go/v1/abc", "x", "", pdf) == ("redirect", "")
    assert files_mod.classify("https://h/download.php?id=5", "Datasheet (PDF)", "", pdf) == ("maybe", "pdf")
    assert files_mod.classify("https://h/blog/nozzles", "Nozzle guide", "", pdf) == ("page", "")
    assert files_mod.embedded_file("https://h/viewer.html?file=/docs/a.pdf", pdf) == "https://h/docs/a.pdf"
    assert files_mod.embedded_file("https://docs.google.com/viewer?url=https://x.org/b.pdf", pdf) == "https://x.org/b.pdf"
    assert files_mod.family("xls") == ("xls", "xlsx", "xlsm", "xlsb")


def test_one_file_however_its_url_is_spelled():
    a = "https://www.w-124.info/w124/!!%20Mercedes-Benz%20W124%20(200,%20200E)%20Owner's%20Manual.pdf"
    b = "https://www.w-124.info/w124/%21%21%20Mercedes-Benz%20W124%20%28200%2C%20200E%29%20Owner%27s%20Manual.pdf"
    assert files_mod.file_key(a) == files_mod.file_key(b)
    pool = files_mod._Pool()
    pool.add(a, "pdf", how="brave:filetype", engines=["brave"], title="Owner's Manual")
    pool.add(b, "pdf", how="sibling listing", size="19.0 MB")
    (c,) = pool.items.values()
    assert c.found_by == ["brave:filetype", "sibling listing"] and c.size == "19.0 MB" and c.title == "Owner's Manual"


def test_sibling_listing():
    assert files_mod.sibling_listing("https://host/a/b/c.pdf") == "https://host/a/b/"
    assert files_mod.sibling_listing("https://host/c.pdf") is None  # the front page is no listing
    assert files_mod.sibling_listing("https://bkt.s3.eu-west-1.amazonaws.com/a/b/c.pdf") == \
        "https://bkt.s3.eu-west-1.amazonaws.com/?prefix=a/b/&delimiter=/"
    assert files_mod.sibling_listing("https://storage.googleapis.com/bkt/x/y.pdf") == \
        "https://storage.googleapis.com/bkt?prefix=x/&delimiter=/"


def test_probe_helpers():
    assert files_mod.html_redirect('<meta http-equiv="refresh" content="0; url=/f/a.pdf">', "https://h/x") == "https://h/f/a.pdf"
    assert files_mod.html_redirect("<script>window.location.replace('https://cdn.h/a.pdf')</script>", "https://h/") == "https://cdn.h/a.pdf"
    p = files_mod._Probe("u", final="https://h/dl?id=1", content_type="application/octet-stream", filename="x.pdf")
    assert files_mod._probe_ext(p, {"pdf"}) == "pdf"
    p = files_mod._Probe("u", final="https://h/a.pdf", content_type="text/html")
    assert files_mod._probe_ext(p, {"pdf"}) == ""  # an html page that only looks like a pdf


class Breakers:
    def __init__(self, resting=()):
        self.resting = set(resting)
        self.opened = []

    async def status(self, name):
        return (True, "test", 42) if name in self.resting else (False, "", 0)

    async def open(self, name, seconds, reason):
        self.opened.append((name, seconds))


class RedirectHttp:
    def __init__(self, status, location="", text=""):
        self.answer = SimpleNamespace(status_code=status, text=text, headers={"location": location} if location else {})
        self.asked = []

    async def request(self, name, method, url, **kw):
        self.asked.append((name, url, kw))
        return self.answer


def test_resolve_redirect_through_the_engines_own_session():
    rt = SimpleNamespace(config=config(), breakers=Breakers(), http=RedirectHttp(302, "https://x.org/a.pdf"))
    target, why = asyncio.run(files_mod.resolve_redirect(rt, "https://search.brave.com/go/v1/tok"))
    assert (target, why) == ("https://x.org/a.pdf", "")
    name, _, kw = rt.http.asked[0]
    # brave's own session, spaced like its searches, the redirect not followed
    assert name == "brave" and kw["allow_redirects"] is False and kw.get("spaced", True) and kw["check"] is False
    rt.http = RedirectHttp(200, text='<meta http-equiv="refresh" content="0;url=https://y.org/b.pdf">')
    assert asyncio.run(files_mod.resolve_redirect(rt, "https://www.baidu.com/link?url=abc"))[0] == "https://y.org/b.pdf"
    rt.http = RedirectHttp(429)
    target, why = asyncio.run(files_mod.resolve_redirect(rt, "https://search.brave.com/go/v1/tok"))
    assert not target and "429" in why and rt.breakers.opened[0][0] == "brave"
    rt = SimpleNamespace(config=config(), breakers=Breakers({"brave"}), http=RedirectHttp(302, "https://x.org/a.pdf"))
    assert "resting" in asyncio.run(files_mod.resolve_redirect(rt, "https://search.brave.com/go/v1/tok"))[1]
    assert rt.http.asked == []
    # google's /url? links are left to the google engine
    assert asyncio.run(files_mod.resolve_redirect(rt, "https://www.google.com/url?q=tok"))[0] == ""


def test_relevance_of_files_no_engine_listed():
    words, codes = files_mod._tokens("STM32F103 datasheet")
    cand = files_mod._Cand
    assert files_mod.relevant(cand("https://e.com/datasheets/STM32F103xC.pdf", "pdf"), words, codes)
    # one generic word in the directory path says nothing about which chip
    assert not files_mod.relevant(cand("https://e.com/datasheets/ADNS5050.pdf", "pdf"), words, codes)
    words, codes = files_mod._tokens("W124 Werkstatthandbuch")
    assert files_mod.relevant(cand("https://e.de/manuals/w124/getriebe.pdf", "pdf"), words, codes)
    words, codes = files_mod._tokens("0445110183 DLLA")
    linked = cand("https://forum.example.com/attachments/nozzles.pdf", "pdf", snippet="linked from 0445110183 question")
    assert files_mod.relevant(linked, words, codes)


# -- find_files: the whole call, against fakes ------------------------------------------------

class MemCache:
    def __init__(self):
        self.data = {}

    async def get(self, key, ttl):
        return self.data.get(key)

    async def put(self, key, value):
        self.data[key] = json.loads(json.dumps(value))


TOP = "https://www.example-diesel.com/docs/nozzles/0445110183_DLLA150P1076.pdf"
SEARCH = {
    "filetype:pdf": [
        (TOP, "0445110183 DLLA 150P 1076 nozzle", ["startpage", "duckduckgo"]),
        ("https://cdn.other.net/files/catalog.pdf", "Diesel catalog 2019", ["brave"]),
        ("https://search.brave.com/go/v1/token1", "Nozzle table (PDF)", ["brave"]),
        ("https://host.org/viewer.html?file=/pdfs/0445110183.pdf", "viewer", ["duckduckgo"]),
    ],
    'intitle:"index of"': [("https://files.example.org/pub/manuals/?C=M;O=A", "Index of /pub/manuals", ["startpage"])],
    " pdf": [("https://forum.example.com/thread/123", "0445110183 DLLA nozzle question", ["yahoo"])],
}
FORUM = ("<html><body><a href='/attachments/nozzles.pdf'>nozzles.pdf</a> "
         "<a href='/download.php?id=9'>table (PDF)</a> <a href='/lit/gpn/DLLA150'>document-pdfAcrobat</a> "
         "<a href='/thread/124'>next</a></body></html>")
PAGES = {
    **LISTING_SITE,
    "https://www.example-diesel.com/docs/nozzles/": PYTHON,
    "https://forum.example.com/thread/123": FORUM,
}
REDIRECTS = {"https://search.brave.com/go/v1/token1": "https://www.dieselparts.ru/files/dlla_table.pdf"}
PROBES = {
    "https://forum.example.com/lit/gpn/DLLA150": files_mod._Probe(
        "https://forum.example.com/lit/gpn/DLLA150", final="https://forum.example.com/lit/ds/dlla150.pdf", status=200,
        content_type="application/pdf"),
    "https://forum.example.com/download.php?id=9": files_mod._Probe(
        "https://forum.example.com/download.php?id=9", final="https://forum.example.com/download.php?id=9", status=200,
        content_type="application/octet-stream", filename="table.pdf", size=2048),
}


def fake_search(calls):
    async def search(rt, query, lang=None, region=None, engines_arg=None, max_results=None, params=None, sites=None,
                     exclude_sites=None, filetype=None, time=None):
        calls.append((query, lang, tuple(engines_arg or ())))
        rows = next((v for k, v in SEARCH.items() if k in query and (k != " pdf" or query.endswith(" pdf"))), [])
        results = [Hit(title=t, url=u, snippet="", engines=e) for u, t, e in rows]
        statuses = [EngineStatus(engine=e, ok=e != "bing", count=len(rows) if e != "bing" else 0,
                                 note="decoy: 10 results, none mentions the query" if e == "bing" else "")
                    for e in engines_arg or ()]
        return SearchReply(query=query, lang=lang or "en", region="", results=results, engines=statuses, summary="")
    return search


@pytest.fixture
def fakes(monkeypatch):
    calls = {"search": [], "probe": []}
    site = FakeSite(PAGES)
    monkeypatch.setattr(search_mod, "search", fake_search(calls["search"]))
    monkeypatch.setattr(fetch_mod, "fetch", site.fetch)

    async def probe(rt, url, lang=None):
        calls["probe"].append(url)
        return PROBES.get(url) or files_mod._Probe(url, final=url, status=404)

    async def resolve(rt, url, lang=None):
        calls.setdefault("resolve", []).append(url)
        return (REDIRECTS[url], "") if url in REDIRECTS else ("", "http 200 without a target")

    monkeypatch.setattr(files_mod, "probe", probe)
    monkeypatch.setattr(files_mod, "resolve_redirect", resolve)
    calls["fetch"] = site.calls
    return calls


def test_find_files_end_to_end(fakes):
    rt = _rt()
    reply = asyncio.run(files_mod.find_files(rt, "0445110183 DLLA", ["pdf"], langs=["en"], max_results=40))
    assert not reply.error, reply.error
    urls = [f.url for f in reply.files]
    by = {f.url: f for f in reply.files}
    # the file with the part number in its name, found by two engines, first
    assert urls[0] == TOP and set(by[TOP].found_by) >= {"startpage:filetype", "duckduckgo:filetype"}
    # a listing the engines found, walked into its subdirectory, with sizes
    table = by["https://files.example.org/pub/manuals/DLLA_nozzle_table.pdf"]
    assert table.found_by == ["listing"] and table.size == "1.2 MB" and table.modified == "2019-05-13 10:22"
    assert "https://files.example.org/pub/manuals/bosch/0445110183.pdf" in by
    listing = next(d for d in reply.directories if d.url == "https://files.example.org/pub/manuals/")
    assert listing.crawled and listing.kind == "apache" and listing.files_listed >= 3 and listing.found_by == "search"
    # the directory of the best file lists itself: walked, its files kept
    sibling = next(d for d in reply.directories if d.found_by == "sibling")
    assert sibling.url == "https://www.example-diesel.com/docs/nozzles/" and sibling.kind == "python"
    assert by["https://www.example-diesel.com/docs/nozzles/0445110184_DLLA.pdf"].found_by == ["sibling listing"]
    # an engine redirect resolved in its engine's session; a viewer's own file unwrapped
    assert by["https://www.dieselparts.ru/files/dlla_table.pdf"].found_by == ["brave:filetype", "redirect resolved"]
    assert fakes["resolve"] == ["https://search.brave.com/go/v1/token1"]
    assert "unwrapped from a viewer link" in by["https://host.org/pdfs/0445110183.pdf"].found_by
    # a forum page opened for its links: an attachment, and a download link checked
    assert by["https://forum.example.com/attachments/nozzles.pdf"].found_by == ["page link"]
    assert by["https://forum.example.com/download.php?id=9"].found_by == ["page link", "checked"]
    assert by["https://forum.example.com/download.php?id=9"].size == "2 KB"
    # a link whose text names the type, checked, kept at the address it ended at
    assert by["https://forum.example.com/lit/ds/dlla150.pdf"].found_by == ["page link", "checked"]
    # files of a walked directory that name none of the query's words: counted there, not listed
    assert "https://www.example-diesel.com/docs/nozzles/price%20list.pdf" not in by
    assert any("name none of the query's words (like price list.pdf)" in n for n in sibling.notes)
    # closed directories said, each asked once; the walk never asked the listing's parent
    fetched = [u for u, _ in fakes["fetch"]]
    assert fetched.count("https://cdn.other.net/files/") == 1
    assert "https://files.example.org/pub/" not in fetched
    assert any(n.startswith("asked ") and "1 open" in n for n in reply.notes)
    # every dork is in queries_run with what each engine answered
    assert len(reply.queries_run) == len(fakes["search"])
    assert any("bing failed: decoy" in q for q in reply.queries_run)
    # sibling probes go without rescue; the listing walks with it
    assert ("https://cdn.other.net/files/", False) in fakes["fetch"]
    assert ("https://files.example.org/pub/manuals/", True) in fakes["fetch"]
    # a file a resolved redirect found has its directory asked too
    assert ("https://www.dieselparts.ru/files/", False) in fakes["fetch"]


def test_find_files_says_what_max_results_cut(fakes):
    reply = asyncio.run(files_mod.find_files(_rt(), "0445110183 DLLA", ["pdf"], langs=["en"], max_results=3))
    assert len(reply.files) == 3 and reply.total > 3
    assert any(n.startswith(f"{reply.total} files found, the best 3 shown") for n in reply.notes)


def test_find_files_caches_whole_answers_only(fakes):
    rt = _rt()
    first = asyncio.run(files_mod.find_files(rt, "0445110183 DLLA", ["pdf"], langs=["en"]))
    n = len(fakes["search"])
    # bing never answered: no whole answer, so nothing kept
    assert not first.cached and not rt.cache.data
    budget = {**BUDGET, "bing": 0}
    rt2 = _rt(FILES_ENGINE_BUDGET=budget)
    asyncio.run(files_mod.find_files(rt2, "0445110183 DLLA", ["pdf"], langs=["en"]))
    assert rt2.cache.data
    again = asyncio.run(files_mod.find_files(rt2, "0445110183 DLLA", ["pdf"], langs=["en"]))
    assert again.cached and again.files
    fresh = asyncio.run(files_mod.find_files(rt2, "0445110183 DLLA", ["pdf"], langs=["en"], fresh=True))
    assert not fresh.cached and len(fakes["search"]) > n


def test_an_archive_of_numbered_files_keeps_the_neighbours_of_a_found_one(monkeypatch):
    found = "https://arch.example.it/archivio_doc/00000634.pdf"
    rows = "".join(f'<li><a href="{n:08d}.pdf">{n:08d}.pdf</a></li>' for n in range(620, 650))
    listing = (f"<html><head><title>Directory listing for /archivio_doc/</title></head><body><h1>Directory listing "
               f"for /archivio_doc/</h1><ul>{rows}<li><a href='listino.pdf'>listino.pdf</a></li></ul></body></html>")
    site = FakeSite({"https://arch.example.it/archivio_doc/": listing})
    monkeypatch.setattr(fetch_mod, "fetch", site.fetch)

    async def search(rt, query, lang=None, region=None, engines_arg=None, *a, **kw):
        hits = [Hit(title="Nozzles and spare parts for BOSCH COMMON RAIL", url=found, engines=["startpage"])] \
            if "filetype:pdf" in query else []
        return SearchReply(query=query, lang="en", region="", results=hits, summary="",
                           engines=[EngineStatus(engine=e, ok=True, count=len(hits)) for e in engines_arg])

    monkeypatch.setattr(search_mod, "search", search)
    reply = asyncio.run(files_mod.find_files(_rt(), "Bosch common rail nozzle", ["pdf"], langs=["en"]))
    kept = [f.url.rsplit("/", 1)[1] for f in reply.files if "name says nothing" in f.found_by]
    assert len(kept) == files_mod.OPAQUE_PER_DIR
    # the ten listed nearest the found 00000634.pdf, which itself gains the listing's label
    assert set(kept) == {f"{n:08d}.pdf" for n in range(629, 640)} - {"00000634.pdf"}
    first = reply.files[0]
    assert first.url == found and first.found_by == ["startpage:filetype", "sibling listing"]
    d = reply.directories[0]
    assert d.found_by == "sibling" and d.files_listed == 31
    assert any("names that say nothing" in n for n in d.notes)
    assert any("not in files; crawl it" in n for n in d.notes)  # listino.pdf and the farther numbers
    assert files_mod.opaque_name("https://h/00000634.pdf") and not files_mod.opaque_name("https://h/listino.pdf")


def reading_fetch(monkeypatch, delay=0.0):
    """the fixture's fake site for pages, and a read of a file (a fetch with
    focus) that answers with its passages after `delay`."""
    site_fetch, asked = fetch_mod.fetch, []

    async def fetch(rt, url, lang=None, max_chars=None, offset=0, raw=False, focus=None, rescue=True, route=None,
                    fresh=False):
        if focus is None:
            return await site_fetch(rt, url, lang, max_chars, offset, raw, focus, rescue, route, fresh)
        asked.append((url, focus))
        await asyncio.sleep(delay)
        return FetchReply(url=url, text="DLLA 150P1076 fits 0445110183", chars_total=30, offset=0, chars_returned=30,
                          truncated=False)

    monkeypatch.setattr(fetch_mod, "fetch", fetch)
    return asked


def test_find_files_reads_the_best_readable_files(fakes, monkeypatch):
    asked = reading_fetch(monkeypatch)
    reply = asyncio.run(files_mod.find_files(_rt(), "0445110183 DLLA", ["pdf"], langs=["en"], read=2))
    assert [u for u, _ in asked] == [f.url for f in reply.files[:2]]
    assert all(focus == "0445110183 DLLA" for _, focus in asked) and len(reply.pages) == 2
    assert any(n.startswith("read 2 of 2 files with focus") for n in reply.notes)


def test_find_files_without_crawl_dirs_walks_nothing(fakes):
    reply = asyncio.run(files_mod.find_files(_rt(), "0445110183 DLLA", ["pdf"], langs=["en"], crawl_dirs=False,
                                             scan_pages=0))
    fetched = [u for u, _ in fakes["fetch"]]
    assert fetched == []
    listing = next(d for d in reply.directories if d.url == "https://files.example.org/pub/manuals/")
    assert not listing.crawled and "crawl_dirs=false" in listing.notes[0]


def test_find_files_refuses_secret_types_and_empty_queries():
    rt = _rt()
    assert asyncio.run(files_mod.find_files(rt, "server backup", ["sql"])).error.startswith("not searched")
    assert asyncio.run(files_mod.find_files(rt, "x", ["env"])).error.startswith("not searched")
    assert asyncio.run(files_mod.find_files(rt, "   ", ["pdf"])).error.startswith("not searched")


def test_find_files_never_raises(monkeypatch):
    def broken(*a, **kw):
        raise RuntimeError("boom")

    monkeypatch.setattr(files_mod, "plan", broken)
    reply = asyncio.run(files_mod.find_files(_rt(), "x y", ["pdf"]))
    assert "internal" in reply.error


def test_find_files_says_why_nothing_was_found(monkeypatch):
    async def nothing(rt, query, lang=None, region=None, engines_arg=None, *a, **kw):
        return SearchReply(query=query, lang="en", region="", results=[], summary="",
                           engines=[EngineStatus(engine=e, ok=False, count=0, note="resting 300s: blocked") for e in engines_arg])

    monkeypatch.setattr(search_mod, "search", nothing)
    reply = asyncio.run(files_mod.find_files(_rt(), "zzqx 123", ["pdf"], langs=["en"]))
    assert reply.error.startswith("no pdf file found") and "no engine answered" in reply.error
    assert any("no answer from" in n for n in reply.notes)


# -- regressions found by the attack of 2026-11-24 -------------------------------------------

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


CACHEABLE = {**BUDGET, "bing": 0}  # every engine of the fakes answers


@pytest.mark.parametrize("failure", ["a walk cut by its deadline", "a 429 on a redirect"])
def test_a_reply_with_a_passing_failure_is_not_cached(fakes, monkeypatch, failure):
    if failure == "a 429 on a redirect":
        async def resolve(rt, url, lang=None):
            return "", "http 429 from brave: resting 600s"
        monkeypatch.setattr(files_mod, "resolve_redirect", resolve)
    else:
        real = crawl_mod.crawl

        async def crawl(rt, url, **kw):
            r = await real(rt, url, **kw)
            r.timed_out = r.timed_out or "files.example.org" in url
            return r
        monkeypatch.setattr(crawl_mod, "crawl", crawl)
    rt = _rt(FILES_ENGINE_BUDGET=CACHEABLE)
    reply = asyncio.run(files_mod.find_files(rt, "0445110183 DLLA", ["pdf"], langs=["en"]))
    assert reply.files and not rt.cache.data
    assert any(n.startswith("not kept in the cache") for n in reply.notes)


def test_find_files_ends_within_its_deadline_reads_included(fakes, monkeypatch):
    for name, value in (("READ_RESERVE_S", 1.5), ("MIN_PHASE_S", 0.5), ("MIN_WALK_S", 0.1), ("WALK_MARGIN_S", 0.2)):
        monkeypatch.setattr(files_mod, name, value)
    reading_fetch(monkeypatch, delay=30)
    slow = fetch_mod.fetch

    async def fetch(rt, url, *a, **kw):
        if not kw.get("focus"):
            await asyncio.sleep(0.4)  # every page of the walks and the questions is slow
        return await slow(rt, url, *a, **kw)

    monkeypatch.setattr(fetch_mod, "fetch", fetch)
    t = time.perf_counter()
    reply = asyncio.run(files_mod.find_files(_rt(FILES_DEADLINE_S=4), "0445110183 DLLA", ["pdf"], langs=["en"], read=2))
    assert time.perf_counter() - t < 5.5
    assert reply.files and len(reply.pages) == 2
    assert all("not read within the call's 4s" in p.error for p in reply.pages)


def test_notes_on_one_calls_arguments_are_not_cached(fakes):
    rt = _rt(FILES_ENGINE_BUDGET=CACHEABLE)
    first = asyncio.run(files_mod.find_files(rt, "0445110183 DLLA", ["pdf", "*.x"], langs=["en"]))
    assert any("ignored" in n for n in first.notes) and rt.cache.data
    again = asyncio.run(files_mod.find_files(rt, "0445110183 DLLA", ["pdf"], langs=["en"]))
    assert again.cached and not any("ignored" in n for n in again.notes)


def test_a_language_tag_keeps_its_region(fakes):
    reply = asyncio.run(files_mod.find_files(_rt(), "STM32F103 数据手册", ["pdf"], langs=["zh-TW", "en-US"]))
    assert reply.langs == ["zh-tw", "en"]
    # searched as taiwan's chinese, not as "zh" (mainland china); "en" got no budget left here
    assert {lang for _, lang, _ in fakes["search"]} <= {"zh-tw", "en"}
    assert any(lang == "zh-tw" and "baidu" in engines for _, lang, engines in fakes["search"])
    cfg = config()
    assert [files_mod.lang_tag(cfg, t) for t in ("zh-CN", "pt_BR", "de-CH", "zh-Hant")] == ["zh", "pt", "de-ch", "zh-tw"]


def test_malformed_hit_urls_are_left_out_and_said(fakes, monkeypatch):
    async def search(rt, query, lang=None, region=None, engines_arg=None, *a, **kw):
        hits = [Hit(title="bad", url="http://[::1/a.pdf", engines=["startpage"]),
                Hit(title="0445110183 nozzle", url="https://h.example.net/docs/0445110183.pdf", engines=["startpage"])] \
            if "filetype" in query else []
        return SearchReply(query=query, lang="en", region="", results=hits, summary="",
                           engines=[EngineStatus(engine=e, ok=True, count=len(hits)) for e in engines_arg])

    monkeypatch.setattr(search_mod, "search", search)
    reply = asyncio.run(files_mod.find_files(_rt(), "0445110183", ["pdf"], langs=["en"]))
    assert not reply.error and [f.url for f in reply.files] == ["https://h.example.net/docs/0445110183.pdf"]
    assert any(n.startswith("1 hit with a malformed url left out") for n in reply.notes)
    assert files_mod.embedded_file("https://h/v?file=http://[x/b.pdf", {"pdf"}) == ""
    assert files_mod.html_redirect('<meta http-equiv="refresh" content="0; url=http://[x/a.pdf">', "https://h/") == ""


def test_short_model_codes_count_and_no_token_judges_nothing():
    words, codes = files_mod._tokens("E36 M3")
    assert codes == {"e36", "m3"}
    cand = files_mod._Cand
    assert files_mod.relevant(cand("https://h/manuals/bmw_e36_m3.pdf", "pdf"), words, codes)
    assert not files_mod.relevant(cand("https://h/manuals/xm300.pdf", "pdf"), words, codes)
    # a query of nothing to match by made every file of a walked directory relevant
    words, codes = files_mod._tokens("A B")
    assert not words and not codes and not files_mod.relevant(cand("https://h/x/anything.pdf", "pdf"), words, codes)


def test_files_off_the_asked_sites_are_left_out_and_said(monkeypatch):
    page = ("<html><body><a href='https://cdn.other.net/x/0445110183.pdf'>cdn copy</a>"
            "<a href='/docs/0445110183_b.pdf'>own copy</a></body></html>")
    monkeypatch.setattr(fetch_mod, "fetch", FakeSite({"https://www.example-diesel.com/forum/1": page}).fetch)

    async def search(rt, query, lang=None, region=None, engines_arg=None, max_results=None, params=None, sites=None,
                     *a, **kw):
        assert sites == ["example-diesel.com"]
        hits = [Hit(title="0445110183 question", url="https://www.example-diesel.com/forum/1", engines=["yahoo"])] \
            if query.endswith(" pdf") else []
        return SearchReply(query=query, lang="en", region="", results=hits, summary="",
                           engines=[EngineStatus(engine=e, ok=True, count=len(hits)) for e in engines_arg])

    monkeypatch.setattr(search_mod, "search", search)
    reply = asyncio.run(files_mod.find_files(_rt(), "0445110183", ["pdf"], langs=["en"], sites=["example-diesel.com"]))
    assert [f.url for f in reply.files] == ["https://www.example-diesel.com/docs/0445110183_b.pdf"]
    assert any(n.startswith("1 file on other sites than example-diesel.com left out") for n in reply.notes)


@pytest.mark.parametrize("t", ["yml", "inc", "kdb", "pcap", "har", "swp", "tfvars"])
def test_config_and_credential_types_are_refused(t):
    assert asyncio.run(files_mod.find_files(_rt(), "server", [t])).error.startswith("not searched")


def test_a_very_long_query_is_cut_and_said(fakes):
    reply = asyncio.run(files_mod.find_files(_rt(), "0445110183 DLLA " + "nozzle table " * 100, ["pdf"], langs=["en"]))
    assert len(reply.query) <= files_mod.MAX_QUERY_CHARS
    assert reply.notes[0].startswith(f"the query was cut to its first {len(reply.query)} characters")
    assert all(len(q) < files_mod.MAX_QUERY_CHARS + 80 for q, _, _ in fakes["search"])


def test_types_without_a_letter_and_operator_only_queries():
    reply = asyncio.run(files_mod.find_files(_rt(), "x", ["7"]))
    assert reply.error.startswith("not searched: no usable file type") and "'7'" in reply.notes[0]
    planned, _ = files_mod.plan('intitle:"datasheet" inurl:stm32', ["pdf"], ["en"], [], BUDGET,
                                set(BUDGET))
    assert planned and not any(p.variant in ("index-of", "index-text") for p in planned)


def test_an_address_as_the_query_points_to_crawl_and_scalars_are_read():
    reply = asyncio.run(files_mod.find_files(_rt(), "https://www.st.com/resource/en/datasheet/", ["pdf"]))
    assert reply.error.startswith("not searched: the query is an address") and "crawl it" in reply.error
    # a scalar where a list belongs (filetypes=7) is read as its text, not a TypeError "bug"
    reply = asyncio.run(files_mod.find_files(_rt(), "x", 7))
    assert reply.error.startswith("not searched: no usable file type")


def test_the_walk_keeps_to_the_start_pages_ports(monkeypatch):
    page = ("<html><body><a href='http://h.example.net:6379/'>redis</a><a href='https://h.example.net/b.html'>b</a>"
            "<a href='http://h.example.net/c.html'>c</a></body></html>")
    reply, calls = run_crawl(monkeypatch, {"https://h.example.net/": page}, "https://h.example.net/", depth=1)
    assert "http://h.example.net:6379/" not in calls
    assert {"https://h.example.net/b.html", "http://h.example.net/c.html"} <= set(calls)
    assert "http://h.example.net:6379/" in [link.url for link in reply.links]  # listed, never read


def test_unasked_directories_of_found_files_are_said(monkeypatch):
    found = [f"https://h{i}.example.net/docs/0445110183_{i}.pdf" for i in range(6)]

    async def search(rt, query, lang=None, region=None, engines_arg=None, *a, **kw):
        hits = [Hit(title="0445110183", url=u, engines=["startpage"]) for u in found] if "filetype" in query else []
        return SearchReply(query=query, lang="en", region="", results=hits, summary="",
                           engines=[EngineStatus(engine=e, ok=True, count=len(hits)) for e in engines_arg])

    monkeypatch.setattr(search_mod, "search", search)
    monkeypatch.setattr(fetch_mod, "fetch", FakeSite({}).fetch)
    reply = asyncio.run(files_mod.find_files(_rt(), "0445110183", ["pdf"], langs=["en"], scan_pages=0))
    assert any(n.startswith("asked 4 directories") for n in reply.notes)
    assert any(n.startswith("2 more directories of found files not asked") for n in reply.notes)


def test_a_listing_that_names_nothing_of_the_query_is_not_walked(monkeypatch):
    # yahoo and duckduckgo answered "index of" "parent directory" RX-V483 pdf with gun manuals (live)
    loose = "https://www.guns.example.net/downloads/Gun%20Manuals/"
    named = "https://files.example.org/pub/manuals/"

    async def search(rt, query, lang=None, region=None, engines_arg=None, *a, **kw):
        hits = [Hit(title="Index of /downloads/Gun Manuals", url=loose, engines=["yahoo"]),
                Hit(title="Index of /pub/manuals", url=named, snippet="DLLA_nozzle_table.pdf 2019-05-13", engines=["yahoo"])] \
            if "parent directory" in query else []
        return SearchReply(query=query, lang="en", region="", results=hits, summary="",
                           engines=[EngineStatus(engine=e, ok=True, count=len(hits)) for e in engines_arg])

    monkeypatch.setattr(search_mod, "search", search)
    site = FakeSite(LISTING_SITE)
    monkeypatch.setattr(fetch_mod, "fetch", site.fetch)
    reply = asyncio.run(files_mod.find_files(_rt(), "Bosch DLLA nozzle", ["pdf"], langs=["en"]))
    by = {d.url: d for d in reply.directories}
    assert by[named].crawled and not by[loose].crawled
    assert "name none of the query's words" in by[loose].notes[0]
    assert loose not in [u for u, _ in site.calls]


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


def test_files_on_local_addresses_are_left_out_of_the_reply(fakes, monkeypatch):
    async def search(rt, query, lang=None, region=None, engines_arg=None, *a, **kw):
        hits = [Hit(title="0445110183", url="http://2130706433/docs/0445110183.pdf", engines=["startpage"]),
                Hit(title="0445110183", url="https://h.example.net/docs/0445110183.pdf", engines=["startpage"])] \
            if "filetype" in query else []
        return SearchReply(query=query, lang="en", region="", results=hits, summary="",
                           engines=[EngineStatus(engine=e, ok=True, count=len(hits)) for e in engines_arg])

    monkeypatch.setattr(search_mod, "search", search)
    reply = asyncio.run(files_mod.find_files(_rt(), "0445110183", ["pdf"], langs=["en"]))
    assert [f.url for f in reply.files] == ["https://h.example.net/docs/0445110183.pdf"]
    assert any(n.startswith("1 file on addresses of this machine") for n in reply.notes)
    assert "http://2130706433/docs/" not in [u for u, _ in fakes["fetch"]]  # its directory was never asked


def test_google_redirects_take_no_place_of_brave_ones_that_resolve(fakes, monkeypatch):
    # six google /url?q=<token> links used up RESOLVE_MAX, four brave links were never resolved (live)
    google = [f"https://www.google.com/url?opi=89978449&q=CAES{i}" for i in range(6)]
    brave = [f"https://search.brave.com/go/v1/t{i}" for i in range(files_mod.RESOLVE_MAX)]

    async def search(rt, query, lang=None, region=None, engines_arg=None, *a, **kw):
        hits = ([Hit(title=f"0445110183 table {i}", url=u, engines=["google"]) for i, u in enumerate(google)]
                + [Hit(title=f"0445110183 sheet {i}", url=u, engines=["brave"]) for i, u in enumerate(brave)]) \
            if "filetype" in query else []
        return SearchReply(query=query, lang="en", region="", results=hits, summary="",
                           engines=[EngineStatus(engine=e, ok=True, count=len(hits)) for e in engines_arg])

    monkeypatch.setattr(search_mod, "search", search)
    reply = asyncio.run(files_mod.find_files(_rt(), "0445110183", ["pdf"], langs=["en"]))
    assert sorted(fakes["resolve"]) == sorted(brave)
    kept = [f for f in reply.files if f.url in google]
    assert len(kept) == 6 and all("redirect not resolved" in f.found_by for f in kept)


def _listing(path, names):
    rows = "".join(f'<a href="{n}">{n}</a>\n' for n in names)
    return (f"<html><head><title>Index of {path}</title></head><body><h1>Index of {path}</h1><pre>"
            f"<a href=\"../\">../</a>\n{rows}</pre></body></html>")


def test_a_found_files_directory_keeps_its_kin_in_any_language(monkeypatch):
    # an arabic query found toyota.aitnet.org/Toyota/Corolla/, and 25 english-named corolla pdfs were left out (live)
    corolla = "https://cars.example.net/Toyota/Corolla/"
    mixed = "https://cars.example.org/manuals/"
    pages = {corolla: _listing("/Toyota/Corolla/", ["Corolla_E11_Haynes_Workshop_Manual.pdf", "Corolla_2008_Owners_Manual.pdf",
                                                    "Wiring_Diagrams.pdf"]),
             mixed: _listing("/manuals/", ["Toyota_Corolla_Owners.pdf", "Honda_Civic_Owners_Manual.pdf"])}
    monkeypatch.setattr(fetch_mod, "fetch", FakeSite(pages).fetch)

    async def search(rt, query, lang=None, region=None, engines_arg=None, *a, **kw):
        hits = [Hit(title="Toyota Corolla Owners Workshop Manual", url=corolla + "Corolla_E11_Haynes_Workshop_Manual.pdf",
                    engines=["brave"]),
                Hit(title="Toyota Corolla Owners", url=mixed + "Toyota_Corolla_Owners.pdf", engines=["brave"])] \
            if "filetype" in query else []
        return SearchReply(query=query, lang=lang, region="", results=hits, summary="",
                           engines=[EngineStatus(engine=e, ok=True, count=len(hits)) for e in engines_arg])

    monkeypatch.setattr(search_mod, "search", search)
    reply = asyncio.run(files_mod.find_files(_rt(), "دليل المالك تويوتا كورولا", ["pdf"]))
    by = {f.url: f for f in reply.files}
    assert reply.langs == ["ar"]
    assert "named like a found file" in by[corolla + "Corolla_2008_Owners_Manual.pdf"].found_by
    assert corolla + "Wiring_Diagrams.pdf" in by  # its path carries toyota and corolla
    assert mixed + "Honda_Civic_Owners_Manual.pdf" not in by  # "owners" alone is no kin


def test_cancelling_find_files_stops_its_searches(monkeypatch):
    started, cancelled = [], []

    async def search(rt, query, *a, **kw):
        started.append(query)
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            cancelled.append(query)
            raise

    monkeypatch.setattr(search_mod, "search", search)

    async def main():
        task = asyncio.ensure_future(files_mod.find_files(_rt(), "0445110183 DLLA", ["pdf"], langs=["en"]))
        await asyncio.sleep(0.2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await asyncio.sleep(0.05)
        return list(cancelled)  # before asyncio.run's own cleanup cancels what is left

    assert sorted(asyncio.run(main())) == sorted(started) and started


# -- fetch reads office documents (2026-11-25) ----------------------------------------

def test_readable_holds_the_office_documents_fetch_reads():
    assert {"docx", "csv", "xlsx", "epub", "tsv", "pdf", "txt"} <= files_mod.READABLE
    assert "xls" not in files_mod.READABLE and "doc" not in files_mod.READABLE


def test_find_files_reads_a_docx_hit(monkeypatch):
    asked = []

    async def fetch(rt, url, lang=None, max_chars=None, offset=0, raw=False, focus=None, **kw):
        asked.append((url, focus))
        return FetchReply(url=url, kind="document", text="DLLA 150P1076", chars_total=13, offset=0, chars_returned=13,
                          truncated=False)

    monkeypatch.setattr(fetch_mod, "fetch", fetch)
    reply = files_mod.FilesReply(query="0445110183", files=[
        files_mod.FoundFile(url="https://h.example.net/specs/0445110183.docx", filetype="docx"),
        files_mod.FoundFile(url="https://h.example.net/specs/0445110183.xls", filetype="xls")])

    async def main():
        until = asyncio.get_running_loop().time() + 5
        return await files_mod._read_files(_rt(), reply, "0445110183", 2, None, until, 5)

    out = asyncio.run(main())
    assert asked == [("https://h.example.net/specs/0445110183.docx", "0445110183")]
    assert [pg.text for pg in out.pages] == ["DLLA 150P1076"]
    note = next(n for n in out.notes if n.startswith("not read:"))
    assert "not xls" in note and "docx" in note.split(", not ")[0]


def test_probe_names_the_file_of_an_encoded_content_disposition():
    class Resp:
        status_code = 200
        url = "https://h.example.net/export?id=5"
        headers = {"content-type": "application/octet-stream",
                   "content-disposition": "attachment; filename*=UTF-8''report.csv", "content-length": "120"}

    class Http:
        async def navigate(self, name, url, **kw):
            return Resp(), b"", False

    p = asyncio.run(files_mod.probe(SimpleNamespace(http=Http()), "https://h.example.net/export?id=5"))
    assert (p.filename, p.size, p.status) == ("report.csv", 120, 200)
    assert files_mod._probe_ext(p, {"csv"}) == "csv"


def test_crawl_lists_a_document_reply_and_walks_no_html(monkeypatch):
    doc = FetchReply(url="https://h.example.net/docs/spec.docx", kind="document", status=200, title="spec",
                     text="<a href='/docs/other.pdf'>other</a>", chars_total=34, offset=0, chars_returned=34,
                     truncated=False)
    monkeypatch.setattr(fetch_mod, "fetch", FakeSite({doc.url: doc}).fetch)
    visit = asyncio.run(crawl_mod._visit(_rt(), doc.url, None, True, False, {"h.example.net"}))
    assert visit.page.document == "document" and visit.html is None
