"""offline tests of weltsuche/files.py (find_files): no network.
run: uv run --frozen pytest -q tests/test_files.py"""

import asyncio
import time
from types import SimpleNamespace

import pytest

from tests.helpers import LISTING_SITE, PYTHON, FakeSite, config, mem_rt
from weltsuche import crawl as crawl_mod
from weltsuche import fetch as fetch_mod
from weltsuche import files as files_mod
from weltsuche import search as search_mod
from weltsuche.models import EngineStatus, FetchReply, Hit, SearchReply

BUDGET = config().FILES_ENGINE_BUDGET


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
    # an engine without a budget gets no dork; google's budget cut to 1 caps it at one
    budget, available = {**BUDGET, "google": 1}, set(BUDGET)
    planned, _ = files_mod.plan("0445110183 DLLA", ["pdf", "xls"], ["en", "ru"], [], {**BUDGET, "google": 0}, available)
    assert not any("google" in p.engines for p in planned)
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
    assert by["index-of"].text == 'intitle:"index of" DLLA pdf' and by["index-of"].engines == ["startpage", "google"]
    assert by["index-text"].text == '"index of" "parent directory" DLLA pdf'
    assert by["index-text"].engines == ["yahoo", "duckduckgo"]
    stormy, _ = files_mod.plan("DLLA 150", ["pdf"], ["en"], [], budget, available, {"yahoo"})
    text = next(p for p in stormy if p.variant == "index-text")
    # the resting one keeps its dork (its fallbacks may answer), bing takes its place
    assert text.engines == ["yahoo", "duckduckgo", "bing"]


def test_planning_reads_an_engines_breaker_for_the_region_it_searches():
    # amazon rests per store; read as one amazon breaker, which no rest opens,
    # a walled amazon.de was planned as up (2026-11-28)
    class Breakers:
        async def status(self, name):
            return (True, "blocked: aws waf", 900) if name == "amazon:amazon.de" else (False, "", 0)

    rt = SimpleNamespace(breakers=Breakers())
    assert asyncio.run(files_mod._resting(rt, ["amazon", "bing"], "de")) == {"amazon"}
    assert asyncio.run(files_mod._resting(rt, ["amazon", "bing"], "us")) == set()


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
    rt = mem_rt()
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


def test_find_files_ignores_replies_from_before_anonymous_discovery(fakes, monkeypatch):
    rt = mem_rt(FILES_ENGINE_BUDGET={**BUDGET, "bing": 0})

    def lookup():
        return asyncio.run(files_mod.find_files(rt, "0445110183 DLLA", ["pdf"], langs=["en"]))

    with monkeypatch.context() as old:
        old.setattr(files_mod, "DOC_VERSION", 2)
        assert lookup().files and lookup().cached
    assert not lookup().cached
    assert lookup().cached


def test_find_files_says_what_max_results_cut(fakes):
    reply = asyncio.run(files_mod.find_files(mem_rt(), "0445110183 DLLA", ["pdf"], langs=["en"], max_results=3))
    assert len(reply.files) == 3 and reply.total > 3
    assert any(n.startswith(f"{reply.total} files found, the best 3 shown") for n in reply.notes)


def test_find_files_caches_whole_answers_only(fakes):
    rt = mem_rt()
    first = asyncio.run(files_mod.find_files(rt, "0445110183 DLLA", ["pdf"], langs=["en"]))
    n = len(fakes["search"])
    # bing never answered: no whole answer, so nothing kept
    assert not first.cached and not rt.cache.data
    budget = {**BUDGET, "bing": 0}
    rt2 = mem_rt(FILES_ENGINE_BUDGET=budget)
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
    reply = asyncio.run(files_mod.find_files(mem_rt(), "Bosch common rail nozzle", ["pdf"], langs=["en"]))
    kept = [f.url.rsplit("/", 1)[1] for f in reply.files if "name says nothing" in f.found_by]
    assert len(kept) == files_mod.OPAQUE_PER_DIR
    # the ten listed nearest the found 00000634.pdf, which itself gains the listing's label
    assert set(kept) == {f"{n:08d}.pdf" for n in range(629, 640)} - {"00000634.pdf"}
    first = reply.files[0]
    assert first.url == found and first.found_by == ["startpage:filetype", "sibling listing"]
    d = reply.directories[0]
    assert d.found_by == "sibling" and d.files_listed == 31
    assert any("names that say nothing" in n for n in d.notes)
    assert any("not in files; links with depth=1" in n for n in d.notes)  # listino.pdf and the farther numbers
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
    reply = asyncio.run(files_mod.find_files(mem_rt(), "0445110183 DLLA", ["pdf"], langs=["en"], read=2))
    assert [u for u, _ in asked] == [f.url for f in reply.files[:2]]
    assert all(focus == "0445110183 DLLA" for _, focus in asked) and len(reply.pages) == 2
    assert any(n.startswith("read 2 of 2 files with focus") for n in reply.notes)


def test_find_files_reads_public_search_hits_without_a_github_login(fakes, monkeypatch):
    url = "https://github.com/demo/orchids.pdf"
    rt = mem_rt()
    rt.config.GITHUB_AUTH = "gh"
    reads = []

    async def web(rt, query, *args, **kw):
        hit = Hit(title="orchids", url=url, engines=["google"])
        return SearchReply(query=query, lang="en", region="", results=[hit], engines=[], summary="")

    async def read(rt, url, *args, **kw):
        reads.append((url, rt.config.GITHUB_AUTH))
        return FetchReply(url=url, text="orchids")

    monkeypatch.setattr(search_mod, "search", web)
    monkeypatch.setattr(fetch_mod, "fetch", read)
    for _ in range(2):
        reply = asyncio.run(files_mod.find_files(rt, "orchids", read=1, crawl_dirs=False, scan_pages=0))
        assert reply.pages
    assert reads == [(url, "none")] * 2 and rt.config.GITHUB_AUTH == "gh"


def test_find_files_without_crawl_dirs_walks_nothing(fakes):
    reply = asyncio.run(files_mod.find_files(mem_rt(), "0445110183 DLLA", ["pdf"], langs=["en"], crawl_dirs=False,
                                             scan_pages=0))
    fetched = [u for u, _ in fakes["fetch"]]
    assert fetched == []
    listing = next(d for d in reply.directories if d.url == "https://files.example.org/pub/manuals/")
    assert not listing.crawled and "crawl_dirs=false" in listing.notes[0]


def test_find_files_refuses_secret_types_and_empty_queries():
    rt = mem_rt()
    assert asyncio.run(files_mod.find_files(rt, "server backup", ["sql"])).error.startswith("not searched")
    assert asyncio.run(files_mod.find_files(rt, "x", ["env"])).error.startswith("not searched")
    assert asyncio.run(files_mod.find_files(rt, "   ", ["pdf"])).error.startswith("not searched")


def test_find_files_never_raises(monkeypatch):
    def broken(*a, **kw):
        raise RuntimeError("boom")

    monkeypatch.setattr(files_mod, "plan", broken)
    reply = asyncio.run(files_mod.find_files(mem_rt(), "x y", ["pdf"]))
    assert "internal" in reply.error


def test_find_files_says_why_nothing_was_found(monkeypatch):
    async def nothing(rt, query, lang=None, region=None, engines_arg=None, *a, **kw):
        return SearchReply(query=query, lang="en", region="", results=[], summary="",
                           engines=[EngineStatus(engine=e, ok=False, count=0, note="resting 300s: blocked") for e in engines_arg])

    monkeypatch.setattr(search_mod, "search", nothing)
    reply = asyncio.run(files_mod.find_files(mem_rt(), "zzqx 123", ["pdf"], langs=["en"]))
    assert reply.error.startswith("no pdf file found") and "no engine answered" in reply.error
    assert any("no answer from" in n for n in reply.notes)


# -- regressions found by the attack of 2026-11-24 -------------------------------------------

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
    rt = mem_rt(FILES_ENGINE_BUDGET=CACHEABLE)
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
    reply = asyncio.run(files_mod.find_files(mem_rt(FILES_DEADLINE_S=4), "0445110183 DLLA", ["pdf"], langs=["en"], read=2))
    assert time.perf_counter() - t < 5.5
    assert reply.files and len(reply.pages) == 2
    assert all("not read within the call's 4s" in p.error for p in reply.pages)


def test_notes_on_one_calls_arguments_are_not_cached(fakes):
    rt = mem_rt(FILES_ENGINE_BUDGET=CACHEABLE)
    first = asyncio.run(files_mod.find_files(rt, "0445110183 DLLA", ["pdf", "*.x"], langs=["en"]))
    assert any("ignored" in n for n in first.notes) and rt.cache.data
    again = asyncio.run(files_mod.find_files(rt, "0445110183 DLLA", ["pdf"], langs=["en"]))
    assert again.cached and not any("ignored" in n for n in again.notes)


def test_a_language_tag_keeps_its_region(fakes):
    reply = asyncio.run(files_mod.find_files(mem_rt(), "STM32F103 数据手册", ["pdf"], langs=["zh-TW", "en-US"]))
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
    reply = asyncio.run(files_mod.find_files(mem_rt(), "0445110183", ["pdf"], langs=["en"]))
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
    reply = asyncio.run(files_mod.find_files(mem_rt(), "0445110183", ["pdf"], langs=["en"], sites=["example-diesel.com"]))
    assert [f.url for f in reply.files] == ["https://www.example-diesel.com/docs/0445110183_b.pdf"]
    assert any(n.startswith("1 file on other sites than example-diesel.com left out") for n in reply.notes)


@pytest.mark.parametrize("t", ["yml", "inc", "kdb", "pcap", "har", "swp", "tfvars"])
def test_config_and_credential_types_are_refused(t):
    assert asyncio.run(files_mod.find_files(mem_rt(), "server", [t])).error.startswith("not searched")


def test_a_very_long_query_is_cut_and_said(fakes):
    reply = asyncio.run(files_mod.find_files(mem_rt(), "0445110183 DLLA " + "nozzle table " * 100, ["pdf"], langs=["en"]))
    assert len(reply.query) <= files_mod.MAX_QUERY_CHARS
    assert reply.notes[0].startswith(f"the query was cut to its first {len(reply.query)} characters")
    assert all(len(q) < files_mod.MAX_QUERY_CHARS + 80 for q, _, _ in fakes["search"])


def test_types_without_a_letter_and_operator_only_queries():
    reply = asyncio.run(files_mod.find_files(mem_rt(), "x", ["7"]))
    assert reply.error.startswith("not searched: no usable file type") and "'7'" in reply.notes[0]
    planned, _ = files_mod.plan('intitle:"datasheet" inurl:stm32', ["pdf"], ["en"], [], BUDGET,
                                set(BUDGET))
    assert planned and not any(p.variant in ("index-of", "index-text") for p in planned)


def test_an_address_as_the_query_points_to_crawl_and_scalars_are_read():
    reply = asyncio.run(files_mod.find_files(mem_rt(), "https://www.st.com/resource/en/datasheet/", ["pdf"]))
    assert reply.error.startswith("not searched: the query is an address") and "links with depth=0" in reply.error
    # a scalar where a list belongs (filetypes=7) is read as its text, not a TypeError "bug"
    reply = asyncio.run(files_mod.find_files(mem_rt(), "x", 7))
    assert reply.error.startswith("not searched: no usable file type")


def test_unasked_directories_of_found_files_are_said(monkeypatch):
    found = [f"https://h{i}.example.net/docs/0445110183_{i}.pdf" for i in range(6)]

    async def search(rt, query, lang=None, region=None, engines_arg=None, *a, **kw):
        hits = [Hit(title="0445110183", url=u, engines=["startpage"]) for u in found] if "filetype" in query else []
        return SearchReply(query=query, lang="en", region="", results=hits, summary="",
                           engines=[EngineStatus(engine=e, ok=True, count=len(hits)) for e in engines_arg])

    monkeypatch.setattr(search_mod, "search", search)
    monkeypatch.setattr(fetch_mod, "fetch", FakeSite({}).fetch)
    reply = asyncio.run(files_mod.find_files(mem_rt(), "0445110183", ["pdf"], langs=["en"], scan_pages=0))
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
    reply = asyncio.run(files_mod.find_files(mem_rt(), "Bosch DLLA nozzle", ["pdf"], langs=["en"]))
    by = {d.url: d for d in reply.directories}
    assert by[named].crawled and not by[loose].crawled
    assert "name none of the query's words" in by[loose].notes[0]
    assert loose not in [u for u, _ in site.calls]


def test_files_on_local_addresses_are_left_out_of_the_reply(fakes, monkeypatch):
    async def search(rt, query, lang=None, region=None, engines_arg=None, *a, **kw):
        hits = [Hit(title="0445110183", url="http://2130706433/docs/0445110183.pdf", engines=["startpage"]),
                Hit(title="0445110183", url="https://h.example.net/docs/0445110183.pdf", engines=["startpage"])] \
            if "filetype" in query else []
        return SearchReply(query=query, lang="en", region="", results=hits, summary="",
                           engines=[EngineStatus(engine=e, ok=True, count=len(hits)) for e in engines_arg])

    monkeypatch.setattr(search_mod, "search", search)
    reply = asyncio.run(files_mod.find_files(mem_rt(), "0445110183", ["pdf"], langs=["en"]))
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
    reply = asyncio.run(files_mod.find_files(mem_rt(), "0445110183", ["pdf"], langs=["en"]))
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
    reply = asyncio.run(files_mod.find_files(mem_rt(), "دليل المالك تويوتا كورولا", ["pdf"]))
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
        task = asyncio.ensure_future(files_mod.find_files(mem_rt(), "0445110183 DLLA", ["pdf"], langs=["en"]))
        await asyncio.sleep(0.2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await asyncio.sleep(0.05)
        return list(cancelled)  # before asyncio.run's own cleanup cancels what is left

    assert sorted(asyncio.run(main())) == sorted(started) and started


# -- fetch reads office documents (2026-11-25) ----------------------------------------

def test_find_files_reads_a_docx_hit(monkeypatch):
    asked = []

    async def fetch(rt, url, lang=None, max_chars=None, offset=0, raw=False, focus=None, **kw):
        asked.append((url, focus))
        return FetchReply(url=url, kind="document", text="DLLA 150P1076", chars_total=13, offset=0, chars_returned=13,
                          truncated=False)

    monkeypatch.setattr(fetch_mod, "fetch", fetch)
    reply = files_mod.FilesReply(query="0445110183", files=[
        files_mod.FoundFile(url="https://h.example.net/specs/0445110183.docx", filetype="docx"),
        files_mod.FoundFile(url="https://h.example.net/specs/0445110183.dwg", filetype="dwg")])

    async def main():
        until = asyncio.get_running_loop().time() + 5
        return await files_mod._read_files(mem_rt(), reply, "0445110183", 2, None, until, 5)

    out = asyncio.run(main())
    assert asked == [("https://h.example.net/specs/0445110183.docx", "0445110183")]
    assert [pg.text for pg in out.pages] == ["DLLA 150P1076"]
    note = next(n for n in out.notes if n.startswith("not read:"))
    assert "not dwg" in note and "docx" in note.split(", not ")[0]


def test_probe_names_the_file_of_an_encoded_content_disposition():
    resp = SimpleNamespace(status_code=200, url="https://h.example.net/export?id=5",
                           headers={"content-type": "application/octet-stream",
                                    "content-disposition": "attachment; filename*=UTF-8''report.csv",
                                    "content-length": "120"})

    class Http:
        async def navigate(self, name, url, **kw):
            return resp, b"", False

    p = asyncio.run(files_mod.probe(SimpleNamespace(http=Http()), "https://h.example.net/export?id=5"))
    assert (p.filename, p.size, p.status) == ("report.csv", 120, 200)
    assert files_mod._probe_ext(p, {"csv"}) == "csv"
