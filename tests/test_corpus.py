"""Offline tests of the search tool, saved pages and publisher snapshots."""

import asyncio
import json
import logging
import math
import os
import random
import sqlite3
import sysconfig
import threading
import time
from types import SimpleNamespace

import pytest

from tests.helpers import QuietBreakers, config, run
from weltsuche import corpus, discovery, research, search, settings, state
from weltsuche.models import EngineStatus, Hit, Page, Query, SearchReply

ROOT = "https://docs.example.org/stable/"
SOURCES = {ROOT: ("mkdocs", "en", ["sample"])}
# ci sets WELTSUCHE_REQUIRE_TURSO: there a driver that failed to install fails these tests, never skips them
needs_turso = pytest.mark.skipif(not os.environ.get("WELTSUCHE_REQUIRE_TURSO")
                                 and (bool(corpus._driver_fault(SimpleNamespace(LOCAL_SOURCES=SOURCES)))
                                      or not corpus._node()), reason="optional Turso driver not installed")
DATA = json.dumps({"docs": [
    {"location": "api.html#one", "title": "sample.render", "text": "render API"},
    {"location": "api.html#two", "title": "sample.render", "text": "render API"},
    {"location": "../admin", "title": "sample.render", "text": "render API"},
    {"location": "https://outside.example.org/", "title": "sample.render", "text": "render API"},
]}).encode()


class PublicIndex:
    def __init__(self, content=DATA):
        self.calls = []
        self.content = content
        self.status = 200

    async def get(self, name, url, **kwargs):
        self.calls.append((url, kwargs))
        await asyncio.sleep(.01)
        return SimpleNamespace(status_code=self.status, headers={"etag": '"version"'}, content=self.content)


def runtime(path, http=None, sources=None, **options):
    c = config(DISK_KEEP_FREE_MB=0, LOCAL_SOURCES=SOURCES if sources is None else sources, **options)
    cache = state.Cache(path / "cache")
    return SimpleNamespace(config=c, http=http, breakers=QuietBreakers(), cache=cache,
                           corpus=corpus.Corpus(path, c, cache, http))


def page(**changes):
    return Page(url=ROOT + "a.html", text="中文数据库查询 foo_bar", title="Überblick", status=200,
                content_type="text/html").model_copy(update=changes)


def queued_page(**changes):
    return corpus._QueuedPage(page(**changes))


def offline(rt, text, **kw):
    return run(search.search(rt, text, engines_arg=["local"], **kw))


def remember(store, *pages, lang="en"):
    """remember returns before the write; close waits for the queued writes."""
    async def write():
        for item in pages:
            await store.remember(item, lang)
        await store.close()
    run(write())


@needs_turso
def test_page_search_persists_short_cjk_terms_underscores_and_accents(tmp_path):
    rt = runtime(tmp_path)
    remember(rt.corpus, page(), lang="de")
    for query in ("查询", "foo_bar", "überblick", "uberblick"):
        result = offline(runtime(tmp_path), query)
        assert [h.url for h in result.results] == [ROOT + "a.html"]
        assert "indexed" in result.results[0].snippet
    assert not offline(rt, "foo", exclude_sites=["example.org"]).results
    assert not offline(rt, "foo", sites=["other.org"]).results
    assert not offline(rt, "foo", filetype="pdf").results
    assert [h.url for h in offline(rt, "foo", filetype="html").results] == [ROOT + "a.html"]
    assert not offline(runtime(tmp_path, sources={}), "foo").results
    remember(rt.corpus, page(text="new title"), lang="en")
    assert not offline(rt, "foo").results
    assert offline(rt, "title").results


@pytest.mark.parametrize("changes", [
    {"url": ROOT + "a?session=test"}, {"url": ROOT + "a#frag"}, {"url": ROOT + "../hidden"},
    {"url": ROOT + "a%2fb"}, {"url": "https://docs.example.org/account/"},
    {"url": "https://other.example.org/stable/"}, {"url": ROOT + "a" * 36},
    {"url": ROOT + "invite/a-short-code"}, {"url": ROOT + "a1b2c3d4e5f6g7h8"},
    {"via": "https://other.example.org/"}, {"partial": True}, {"error": "failed"},
    {"status": 401}, {"content_type": "application/json"},
])
def test_private_incomplete_and_unapproved_pages_leave_no_index(tmp_path, changes):
    rt = runtime(tmp_path)
    remember(rt.corpus, page(**changes), lang="en")
    assert not rt.corpus.path.exists()


@needs_turso
def test_expired_pages_and_no_disk_room(tmp_path, monkeypatch):
    rt = runtime(tmp_path)
    remember(rt.corpus, page(), lang="en")
    future = time.time() + 31 * corpus.DAY
    monkeypatch.setattr(time, "time", lambda: future)
    assert not offline(rt, "foo").results
    monkeypatch.setattr(state, "short_of_room", lambda *a: "full")
    remember(rt.corpus, page(), lang="en")
    assert not offline(rt, "foo").results


@needs_turso
def test_page_cap_evicts_oldest_and_keeps_db_bounded(tmp_path, monkeypatch):
    monkeypatch.setattr(corpus, "MAX_PAGES", 2)
    rt = runtime(tmp_path, LOCAL_INDEX_MB=1)
    for i in range(4):
        remember(rt.corpus, page(url=ROOT + str(i)), lang="en")
    assert {h.url for h in offline(rt, "foo").results} == {ROOT + "2", ROOT + "3"}
    assert rt.corpus.path.stat().st_size <= 1 << 20


@needs_turso
def test_corrupt_database_reports_failure_and_keeps_publisher_results(tmp_path):
    rt = runtime(tmp_path, PublicIndex())
    rt.corpus.path.write_bytes(b"broken")
    result = run(search.search(rt, "sample.render", engines_arg=["docs"]))
    assert len(result.results) == 1
    assert not result.engines[-1].ok
    assert rt.corpus.path.read_bytes() == b"broken"


@pytest.mark.parametrize("root", ["https://localhost/", "https://127.0.0.1/", "http://example.org/",
                                  "https://user@example.org/", "https://example.org/a/../", ROOT + "?id=test/"])
def test_source_settings_require_plain_https_directories(root):
    assert settings.config_faults(config(LOCAL_SOURCES={root: ("pages", "en", [])}))


def test_one_download_serves_concurrent_queries_and_a_new_process_offline(tmp_path):
    http = PublicIndex()
    rt = runtime(tmp_path, http)

    async def pair():
        return await asyncio.gather(*(search.search(rt, "sample.render", engines_arg=["docs"]) for _ in range(2)))

    for result in run(pair()):
        assert [h.url for h in result.results] == [ROOT + "api.html"]
    assert len(http.calls) == 1
    url, options = http.calls[0]
    assert url == ROOT + "search/search_index.json" and "sample.render" not in repr(options)
    assert not options["allow_redirects"]
    result = run(research.research(runtime(tmp_path, http), [Query(query="render", engines=["local"])]))
    assert result.searches[0].results and not result.pages
    assert len(http.calls) == 1


def test_refresh_validators_stale_copy_and_tamper_detection(tmp_path, monkeypatch):
    http = PublicIndex()
    rt = runtime(tmp_path, http)
    assert run(search.search(rt, "sample.render", engines_arg=["docs"])).results
    now = time.time()
    monkeypatch.setattr(time, "time", lambda: now + 2 * corpus.DAY)
    http.status = 304
    checked = run(search.search(rt, "sample.render", engines_arg=["docs"]))
    assert http.calls[-1][1]["extra_headers"] == {"If-None-Match": '"version"'}
    assert checked.results and "0d ago" in checked.engines[0].note
    monkeypatch.setattr(time, "time", lambda: now + 4 * corpus.DAY)
    http.status = 503
    stale = run(search.search(rt, "sample.render", engines_arg=["docs"]))
    assert stale.results and "stale" in stale.engines[0].note and "503" in stale.engines[0].note
    path = next(p for p in (tmp_path / "cache").glob("*.json") if "sha256" in p.read_text(encoding="utf-8"))
    data = json.loads(path.read_text(encoding="utf-8"))
    data["value"]["sha256"] = "0" * 64
    path.write_text(json.dumps(data), encoding="utf-8")
    assert not offline(runtime(tmp_path, http), "render").results
    assert len(http.calls) == 3


def test_corrupt_publisher_timestamp_does_not_block_a_refresh(tmp_path):
    http = PublicIndex()
    assert run(search.search(runtime(tmp_path, http), "render", engines_arg=["docs"])).results
    path = next((tmp_path / "cache").glob("*.json"))
    record = json.loads(path.read_text(encoding="utf-8"))
    record["value"]["stamp"] = 10**400
    path.write_text(json.dumps(record), encoding="utf-8")
    reply = run(search.search(runtime(tmp_path, http), "render", engines_arg=["docs"]))
    assert len(http.calls) == 2 and reply.results


def test_local_never_sends_mixed_engines_filters_or_search_operators(tmp_path):
    http = PublicIndex()
    rt = runtime(tmp_path, http)
    for q in (Query(query="sample.render", engines=["local", "google"]),
              Query(query="sample.render", engines=["local"], time="day"),
              Query(query="site:example.net render", engines=["local"]),
              Query(query="foo OR bar", engines=["local"]),
              Query(query="render", engines=["local"], params={"sort": "date"})):
        result = run(research.research(rt, [q]))
        assert not result.searches[0].results and not result.pages
    assert not http.calls and not list(tmp_path.iterdir())


def test_web_search_precedes_documentation_and_falls_back_on_empty(tmp_path, monkeypatch):
    from weltsuche import engines
    asked = []

    async def replies(name, *args):
        asked.append(name)
        hits = [Hit(url=ROOT + "live", title="sample", engines=[name])] if len(asked) == 1 else []
        return hits, EngineStatus(engine=name, ok=True, count=len(hits))

    monkeypatch.setattr(engines, "run", replies)
    http = PublicIndex()
    rt = runtime(tmp_path, http, ENGINES_BY_LANG={"*": ["google"]}, DISCUSSION_ENGINES={"*": []})
    result = run(research.research(rt, [Query(query="sample.render")], read=0))
    assert result.searches[0].results[0].url == ROOT + "live" and not http.calls
    for q in (Query(query="sample.render"), Query(query="render", sites=["docs.example.org"])):
        result = run(research.research(rt, [q], read=0))
        assert result.searches[0].results[0].url == ROOT + "api.html"
    assert len(http.calls) == 1 and asked == ["google"] * 3


def test_bad_index_does_not_hide_a_working_publisher(tmp_path):
    http = PublicIndex()
    sources = {**SOURCES, "https://other.example.org/": ("sphinx", "en", [])}
    rt = runtime(tmp_path, http, sources)
    result = run(search.search(rt, "render", engines_arg=["docs"]))
    assert [s.ok for s in result.engines] == [True, False, False]
    assert len(result.results) == 1


def test_client_cancellation_drains_all_optional_angles(tmp_path, monkeypatch):
    rt = runtime(tmp_path)
    q = Query(query="base")
    s = SearchReply(query="base", lang="en", region="", results=[], summary="", engines=[])
    tasks = []
    ready = asyncio.Event()

    async def plan(*args):
        return [(0, "angle", ["mock"], "")] * 8

    async def wait(*args):
        tasks.append(asyncio.current_task())
        if len(tasks) == 8:
            ready.set()
        await asyncio.Event().wait()

    async def exercise():
        job = asyncio.create_task(research._angled(rt, [q], [s], 30))
        await asyncio.wait_for(ready.wait(), 3)
        job.cancel()
        with pytest.raises(asyncio.CancelledError):
            await job
        assert all(t.cancelled() for t in tasks)

    monkeypatch.setattr(research, "_angle_plans", plan)
    monkeypatch.setattr(search, "search", wait)
    run(exercise())


def test_catalogs_join_the_web_engines_for_an_exact_host(tmp_path, monkeypatch):
    from weltsuche import engines
    asked = []

    async def replies(name, *args, **kwargs):
        asked.append(name)
        return [Hit(title="Books", url="https://openlibrary.org/works/1", engines=[name])], EngineStatus(
            engine=name, ok=True, count=1)

    monkeypatch.setattr(engines, "run", replies)
    rt = runtime(tmp_path)
    result = run(research.research(rt, [Query(query="voyage", sites=["openlibrary.org"])], read=0))
    assert "openlibrary" in asked and "google" in asked
    assert result.searches[0].results[0].url == "https://openlibrary.org/works/1"


@needs_turso
def test_failed_web_search_can_use_saved_text_but_explicit_engines_stay_explicit(tmp_path, monkeypatch):
    from weltsuche import engines

    async def unavailable(name, *args, **kwargs):
        return [], EngineStatus(engine=name, ok=False, count=0, note="unreachable")

    monkeypatch.setattr(engines, "run", unavailable)
    rt = runtime(tmp_path, ENGINES_BY_LANG={"*": ["google"]}, DISCUSSION_ENGINES={"*": []}, SEARCH_ESCALATION=[])
    remember(rt.corpus, page(text="sample foo_bar"), lang="en")
    # a query that names an api and a source keyword passes the gate of the offline fallback
    saved = run(research.research(rt, [Query(query="sample foo_bar")], read=0)).searches[0]
    assert saved.results and "web coverage incomplete" in saved.summary
    only = run(research.research(rt, [Query(query="sample foo_bar", engines=["google"])], read=0)).searches[0]
    assert not only.results
    assert [s.engine for s in only.engines] == ["google"]


@needs_turso
def test_a_mixed_batch_only_reads_the_online_query(tmp_path, monkeypatch):
    from weltsuche.models import FetchReply
    rt = runtime(tmp_path, PublicIndex())
    remember(rt.corpus, page(), lang="en")
    reads = []

    async def fetch(rt, requests, **kwargs):
        reads.extend(r.url for r in requests)
        return [FetchReply(url=r.url, text="read") for r in requests]

    monkeypatch.setattr(research.fetch_mod, "fetch_many", fetch)
    result = run(research.research(rt, [Query(query="foo", engines=["local"], sites=["docs.example.org"]),
                                       Query(query="render", engines=["docs"])]))
    assert result.searches[0].results and reads == [ROOT + "api.html"]


def test_rate_limit_respects_retry_after_without_opening_a_browser(tmp_path):
    rests = []

    async def rest(*args):
        rests.append(args)

    class Busy:
        breakers = SimpleNamespace(open=rest)

        async def get(self, *args, **kwargs):
            assert not kwargs["rotate"] and not kwargs["pay_tolls"]
            return SimpleNamespace(status_code=429, headers={"retry-after": "120"})

    rt = runtime(tmp_path, Busy())
    result = run(search.search(rt, "render", engines_arg=["docs"]))
    assert rests == [("fetch:docs.example.org", 120, "HTTP 429")]
    assert result.engines[0].note == "HTTP 429" and not result.engines[0].ok


@pytest.mark.parametrize("query, symbol, overview", [
    ("demo.WorkGroup", "demo.WorkGroup", "demo"),
    ("work group runner", "demo.tasks.WorkGroupRunner", "runner"),
])
def test_exact_api_name_outranks_a_topic_page_with_a_shorter_url(tmp_path, query, symbol, overview):
    docs = [{"location": overview + ".html", "title": "How " + overview + " works", "text": query},
            {"location": "reference/deep.module-tasks.html", "title": symbol, "text": query}]
    rt = runtime(tmp_path, PublicIndex(json.dumps({"docs": docs}).encode()))
    result = run(search.search(rt, query, engines_arg=["docs"], max_results=1))
    assert result.results[0].title == symbol
    assert offline(rt, query, max_results=1).results[0].title == symbol


def test_module_functions_and_exact_topic_paths_survive_merging():
    def item(stem, title):
        return Hit(url=ROOT + stem + ".html", title=title)

    nested = item("demo.core.table.flatten", "demo.core.Table.flatten")
    function = item("demo.flatten", "demo.flatten")
    assert discovery._rank("flatten list", [[nested, function]], 1) == [function]
    assert discovery._rank("flatten table", [[nested, function]], 1) == [nested]
    guide = item("sorting-strings", "Guide to sorting")
    other = item("ordering", "Sorting strings")
    assert discovery._rank("sorting strings", [[other, guide]], 2) == [other, guide]
    example = item("strings", "Sorting strings in a table")
    assert discovery._rank("sorting strings", [[example, guide]], 1) == [guide]


def test_sphinx_queries_return_one_page_per_symbol_and_no_external_link(tmp_path):
    data = {"docnames": ["api", "../private"], "titles": ["render", "render"], "terms": {"render": [0, 1]}}
    http = PublicIndex(("Search.setIndex(" + json.dumps(data) + ")").encode())
    rt = runtime(tmp_path, http, {ROOT: ("sphinx", "en", ["sample"])})
    results = run(search.search(rt, "render", engines_arg=["docs"])).results
    assert [h.url for h in results] == [ROOT + "api.html"]
    assert http.calls[0][0] == ROOT + "searchindex.js"


@needs_turso
def test_full_text_snippet_shows_match_and_expires_offline(tmp_path, monkeypatch):
    rt = runtime(tmp_path, sources={ROOT: ("pages", "en", [])})
    remember(rt.corpus, page(text="paragraph " * 300 + "needle " + "paragraph " * 300), lang="en")
    assert "needle" in offline(rt, "needle").results[0].snippet
    future = time.time() + 31 * corpus.DAY
    monkeypatch.setattr(time, "time", lambda: future)
    assert not offline(rt, "needle").results


def test_publisher_and_local_hits_respect_the_web_result_minimum(tmp_path):
    docs = [{"location": f"page{n}.html", "title": "sample", "text": "sample"} for n in range(10)]
    rt = runtime(tmp_path, PublicIndex(json.dumps({"docs": docs}).encode()))
    found = run(search.search(rt, "sample", engines_arg=["docs"], max_results=-1))
    assert len(found.results) == 1
    assert len(offline(rt, "sample", max_results=-1).results) == 1


def test_windows_binding_without_processor_environment(tmp_path, monkeypatch):
    driver = tmp_path / "node_modules" / "@tursodatabase" / "database" / "package.json"
    native = driver.parent.parent / "database-win32-x64-msvc" / "turso.win32-x64-msvc.node"
    for path in (driver, native):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
    monkeypatch.setattr(corpus, "DRIVER", driver)
    monkeypatch.setattr(corpus.sys, "platform", "win32")
    monkeypatch.setattr(corpus.platform, "machine", lambda: "")
    monkeypatch.setattr(sysconfig, "get_platform", lambda: "win-amd64")
    assert corpus._driver_fault(SimpleNamespace(LOCAL_SOURCES=SOURCES)) == ""


@pytest.mark.parametrize("missing, note", [
    ("driver", "optional Turso driver not installed"),
    ("binding", "optional Turso driver has no native binding for plan9-x64"),
    ("node", "Node.js not found on PATH"),
])
def test_status_names_the_missing_part_of_the_page_index(tmp_path, monkeypatch, missing, note):
    driver = tmp_path / "node_modules" / "@tursodatabase" / "database" / "package.json"
    native = driver.parent.parent / "database-plan9-x64" / "turso.plan9-x64.node"
    for path in (driver, native):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{}")
    {"driver": driver, "binding": native}.get(missing, tmp_path / "unused").unlink(missing_ok=True)
    node = tmp_path / "bin" / ("node.exe" if os.name == "nt" else "node")
    if missing != "node":
        node.parent.mkdir()
        node.write_text("")
        node.chmod(0o755)
    monkeypatch.setattr(corpus, "DRIVER", driver)
    monkeypatch.setattr(corpus, "_target", lambda: "plan9-x64")
    monkeypatch.setenv("PATH", str(node.parent))
    store = runtime(tmp_path).corpus
    assert store.node is None
    hits, status = run(store.pages(["word"], [ROOT], 5))
    assert status.note == "no usable page index, " + note


@needs_turso
def test_two_clients_write_the_same_index_concurrently(tmp_path):
    clients = [runtime(tmp_path).corpus for _ in range(2)]

    async def write():
        await asyncio.gather(*(clients[i % 2].remember(page(url=ROOT + str(i), text="needle"), "en")
                               for i in range(6)))
        await asyncio.gather(*(client.close() for client in clients))

    run(write())
    hits, status = run(clients[0].pages(["needle"], [ROOT], 10))
    assert status.ok and {h.url for h in hits} == {ROOT + str(i) for i in range(6)}


@needs_turso
@pytest.mark.parametrize("delay", [.075, 0])
def test_delayed_writer_keeps_the_newer_read_from_another_client(tmp_path, monkeypatch, delay):
    slow, fast = (runtime(tmp_path).corpus for _ in range(2))
    clock = 1_800_000_000.1
    monkeypatch.setattr(time, "time", lambda: clock)

    async def write():
        nonlocal clock
        async with slow._writer:
            await slow.remember(page(text="older"), "en")
            clock += delay
            await fast.remember(page(text="newer"), "en")
            await fast.close()
            clock += 2
        await slow.close()

    run(write())
    assert not offline(runtime(tmp_path), "older").results
    assert [h.url for h in offline(runtime(tmp_path), "newer").results] == [ROOT + "a.html"]


@needs_turso
def test_cache_delay_cannot_reorder_reads_in_the_index(tmp_path, monkeypatch):
    a, b = runtime(tmp_path), runtime(tmp_path)
    clock = 1_800_000_000.0
    monkeypatch.setattr(time, "time", lambda: clock)
    put = a.cache.put

    async def delayed(key, value):
        nonlocal clock
        stored = await put(key, value)
        clock += .25
        await b.corpus.remember(page(text="newer"), "en")
        await b.corpus.close()
        clock += .25
        return stored

    async def read(*args):
        return page(text="older")

    monkeypatch.setattr(a.cache, "put", delayed)
    monkeypatch.setattr(corpus.fetch, "_read", read)

    async def write():
        await corpus.fetch._read_page(a, "test", page().url, "en", False, "auto", False)
        await a.corpus.close()

    run(write())
    assert offline(b, "newer").results and not offline(b, "older").results


@needs_turso
def test_correcting_a_fast_clock_allows_a_current_page_to_replace_a_future_row(tmp_path, monkeypatch):
    clock = 1_800_000_000.0
    monkeypatch.setattr(time, "time", lambda: clock)
    rt = runtime(tmp_path)
    remember(rt.corpus, page(text="future"))
    clock -= 500
    remember(rt.corpus, page(text="current"))
    assert offline(rt, "current").results


@needs_turso
def test_integral_seconds_and_newer_fractional_reads_share_an_index(tmp_path, monkeypatch):
    clock = 1_800_000_000
    monkeypatch.setattr(time, "time", lambda: clock)
    rt = runtime(tmp_path)
    remember(rt.corpus, page(text="older"))
    clock += .25
    assert "indexed 0d ago" in offline(rt, "older").results[0].snippet
    remember(rt.corpus, page(text="newer"))
    assert [h.url for h in offline(rt, "newer").results] == [ROOT + "a.html"]
    clock += 31 * corpus.DAY
    assert not offline(rt, "newer").results


@needs_turso
def test_small_index_can_accept_new_text_after_repeated_evictions(tmp_path):
    store = runtime(tmp_path, LOCAL_INDEX_MB=1).corpus
    rng = random.Random(44)
    for i in range(14):
        body = " ".join("".join(rng.choices("abcdefghijklmnopqrstuvwxyz", k=9)) for _ in range(3000))
        store._write(queued_page(url=ROOT + str(i), title="needle", text=body), "en")
    hits, status = run(store.pages(["needle"], [ROOT], 20))
    assert status.ok and ROOT + "13" in {h.url for h in hits}
    assert 0 < len(hits) < 14 and store.path.stat().st_size <= 1 << 20


@needs_turso
def test_small_index_makes_room_for_dense_text(tmp_path):
    store = runtime(tmp_path, LOCAL_INDEX_MB=1).corpus
    rng = random.Random(44)
    for i in range(7):
        body = "".join(chr(rng.randint(0x4e00, 0x9100)) + " " for _ in range(16000))
        store._write(queued_page(url=ROOT + str(i), title="needle", text=body), "en")
    hits, status = run(store.pages(["needle"], [ROOT], 20))
    assert status.ok and ROOT + "6" in {h.url for h in hits}
    assert store.path.stat().st_size <= 1 << 20


@needs_turso
def test_full_index_keeps_previous_pages_when_the_retry_cannot_fit(tmp_path):
    store = runtime(tmp_path, LOCAL_INDEX_MB=1).corpus
    for i in range(3):
        store._write(queued_page(url=ROOT + str(i), title="needle", text="small"), "en")
    # Force both attempts to run out of space, regardless of the index's compression ratio.
    body = " ".join(str(i) for i in range(6000))
    with pytest.raises(corpus.WorkerError, match="database or disk is full"):
        store._turso(url=ROOT + "big", title="needle", body=body, lang="en", stamp=time.time(),
                     heading="needle", words=body, maxPages=10, bytes=32768)
    hits, status = run(store.pages(["needle"], [ROOT], 10))
    assert status.ok and {h.url for h in hits} == {ROOT + str(i) for i in range(3)}
    store._write(queued_page(url=ROOT + "tiny", title="small", text="small"), "en")
    hits, status = run(store.pages(["small"], [ROOT], 10))
    assert status.ok and ROOT + "tiny" in {h.url for h in hits}


def test_excerpt_accounts_for_length_changes_when_folding_unicode():
    assert "数据" in corpus._excerpt("ß " * 2000 + "数据", ["数据"])
    assert corpus._fold("U\u0308berblick が か") == "uberblick が か"


@pytest.mark.parametrize("suffix", ["", "-wal", "-shm", ".lock"])
def test_index_refuses_redirected_files(tmp_path, monkeypatch, suffix):
    store = runtime(tmp_path).corpus
    blocked = str(store.path) + suffix
    monkeypatch.setattr(state, "own_child", lambda root, path: str(path) != blocked)
    with pytest.raises(ValueError, match="unexpected page index location"):
        store._turso()


def test_publisher_search_needs_no_node_or_page_index(tmp_path, monkeypatch):
    monkeypatch.setattr(corpus, "DRIVER", tmp_path / "missing")
    rt = runtime(tmp_path, PublicIndex())
    remember(rt.corpus, page(), lang="en")
    assert not rt.corpus.path.exists()
    assert run(search.search(rt, "render", engines_arg=["docs"])).results
    assert offline(rt, "render").results


@needs_turso
def test_missing_index_is_unavailable_but_a_real_empty_lookup_succeeds(tmp_path):
    rt = runtime(tmp_path)
    missing = offline(rt, "absent")
    assert not any(s.ok or s.cached for s in missing.engines)
    rt.corpus._write(queued_page(text="present"), "en")
    empty = offline(rt, "absent")
    assert not empty.results and empty.engines[-1].ok and empty.engines[-1].cached


@needs_turso
def test_invitation_links_stay_out_of_old_indexes_and_automatic_reads(tmp_path, monkeypatch):
    url = ROOT + "invite/a-short-code"
    docs = [{"location": url, "title": "word"}, {"location": "ok.html", "title": "render"}]
    http = PublicIndex(json.dumps({"docs": docs}).encode())
    rt = runtime(tmp_path, http)
    # an old row written before remember refused invitation links
    rt.corpus._write(queued_page(url=url, text="word"), "en")
    assert not offline(rt, "word").results

    async def unexpected(*args, **kwargs):
        pytest.fail("followed an invitation link")

    monkeypatch.setattr(research.fetch_mod, "fetch_many", unexpected)
    result = run(research.research(rt, [Query(query="word", engines=["docs"])], read=1))
    assert not result.searches[0].results


def test_publisher_filters_and_collapses_anchors_before_limiting(tmp_path):
    docs = [{"location": f"api.html#{i}", "title": "render"} for i in range(25)]
    docs.append({"location": "manual.pdf", "title": "render"})
    rt = runtime(tmp_path, PublicIndex(json.dumps({"docs": docs}).encode()))
    result = run(search.search(rt, "render", engines_arg=["docs"], max_results=2))
    assert [h.url for h in result.results] == [ROOT + "api.html", ROOT + "manual.pdf"]
    filtered = offline(rt, "render", filetype="pdf", max_results=1)
    assert [h.url for h in filtered.results] == [ROOT + "manual.pdf"]


@needs_turso
@pytest.mark.parametrize("shift", [1000, -40 * corpus.DAY])
def test_a_skipped_first_write_still_leaves_a_usable_index(tmp_path, shift):
    store = runtime(tmp_path).corpus
    item = queued_page()
    item.stamp += shift
    store._write(item, "en")
    hits, status = run(store.pages(["absent"], [ROOT], 5))
    assert not hits and status.ok and status.note == "no matching saved pages", status.note


@pytest.mark.parametrize("queued", [True, False])
@pytest.mark.parametrize("stamp", [math.nan, math.inf, -math.inf])
def test_a_non_finite_stamp_never_enters_the_write_queue(tmp_path, monkeypatch, queued, stamp):
    store = runtime(tmp_path).corpus
    store.node = "node"
    written = []
    monkeypatch.setattr(store, "_write", lambda item, lang: written.append(item.text))

    async def exercise():
        if queued:
            await store.remember(page(text="newer"), "en")
        await store.remember(page(text="odd"), "en", stamp=stamp)
        await store.close()

    run(exercise())
    assert written == (["newer"] if queued else [])


@needs_turso
def test_page_lookup_passes_an_old_sensitive_row_before_limiting(tmp_path):
    store = runtime(tmp_path).corpus
    for path in ("b.txt", "z.txt", "invite/example.txt"):
        store._write(queued_page(url=ROOT + path, text="needle", title="needle" if "invite" in path else ""), "en")
    hits, status = run(store.pages(["needle"], [ROOT], 2))
    assert status.ok and {h.url for h in hits} == {ROOT + "b.txt", ROOT + "z.txt"}


@needs_turso
def test_saved_pages_filter_by_the_path_before_limiting(tmp_path, monkeypatch):
    store = runtime(tmp_path).corpus
    for path in ("0.html", "1.html", "2.html", "notes.org"):
        store._write(queued_page(url=ROOT + path, text="word"), "en")
    spawns = []
    turso = store._turso
    monkeypatch.setattr(store, "_turso", lambda **args: spawns.append(args["offset"]) or turso(**args))
    # docs.example.org/ holds ".org/" in its host: only the path may name the file type
    hits, status = run(store.pages(["word"], [ROOT], 2, "org"))
    assert status.ok and [h.url for h in hits] == [ROOT + "notes.org"] and spawns == [0]


def test_timed_out_publisher_leaves_finished_hits_and_drains_its_request(tmp_path):
    slow = "https://slow.example.org/"
    stopped = []

    class Mixed(PublicIndex):
        async def get(self, name, url, **kwargs):
            if url.startswith(slow):
                try:
                    await asyncio.Event().wait()
                finally:
                    stopped.append(url)
            return await super().get(name, url, **kwargs)

    rt = runtime(tmp_path, Mixed(), {**SOURCES, slow: ("mkdocs", "en", [])}, SEARCH_ENGINE_DEADLINE_S=.5)
    result = run(search.search(rt, "render", engines_arg=["docs"]))
    assert [h.url for h in result.results] == [ROOT + "api.html"]
    assert result.engines[0].ok and not result.engines[1].ok
    assert "timed out" in result.engines[1].note and stopped == [slow + "search/search_index.json"]


@pytest.mark.parametrize("replacement", [{"location": "http://[", "title": "render"},
                                         {"location": "empty.html", "title": "..."},
                                         {"location": "empty.html", "text": " ", "title": "<br>"}])
def test_invalid_refresh_preserves_the_last_good_snapshot_and_skips_broken_rows(tmp_path, monkeypatch, replacement):
    bad = {"location": "http://[", "title": "render"}
    good = {"location": "ok.html", "title": "render"}
    http = PublicIndex(json.dumps({"docs": [bad, good]}).encode())
    rt = runtime(tmp_path, http)
    assert run(search.search(rt, "render", engines_arg=["docs"])).results
    future = time.time() + 2 * corpus.DAY
    monkeypatch.setattr(time, "time", lambda: future)
    http.content = json.dumps({"docs": [replacement]}).encode()
    stale = run(search.search(rt, "render", engines_arg=["docs"]))
    assert stale.results and "stale" in stale.engines[0].note
    assert [h.url for h in offline(runtime(tmp_path), "render").results] == [ROOT + "ok.html"]


def test_mkdocs_only_an_explicit_empty_location_names_the_home_page(tmp_path):
    docs = [{"title": "missing"}, {"location": "  ", "title": "blank"}, {"location": 3, "title": "number"},
            {"location": "", "text": "welcome"}]
    rt = runtime(tmp_path, PublicIndex(json.dumps({"docs": docs}).encode()))
    result = run(search.search(rt, "welcome", engines_arg=["docs"]))
    assert [h.url for h in result.results] == [ROOT]
    for query in ("blank", "missing", "number"):
        assert not offline(rt, query).results


@pytest.mark.parametrize(("good", "broken"), [
    ({"terms": {"render": 0}}, {"terms": []}),
    ({"terms": {"render": 0}}, {"terms": {"render function": 0}}),
    ({"terms": {"render": 0}}, {"terms": {"RENDER": 0}}),
    ({"titleterms": {"render": 0}}, {"titleterms": {"Render": 0}}),
    ({"titleterms": {"render": 0}}, {"terms": {"render": [-1, 1, False]}}),
    ({"alltitles": {"render": [[0, "heading"]]}}, {"alltitles": {"render": [[1, "heading"]]}}),
    ({"objects": {"sample": [[0, 0, 1, "", "render"]]}}, {"objects": {"sample": [[99, 0, 1, "", "render"]]}}),
    ({"objects": {"": {"render": [0, 0, 1, ""]}}}, {"objects": {"": {"render": [0]}}}),
])
def test_only_searchable_sphinx_references_can_replace_a_snapshot(tmp_path, monkeypatch, good, broken):
    def index(fields):
        return ("Search.setIndex(" + json.dumps({"docnames": ["api"], **fields}) + ")").encode()

    sources = {ROOT: ("sphinx", "en", [])}
    http = PublicIndex(index(good))
    rt = runtime(tmp_path, http, sources)
    assert run(search.search(rt, "render", engines_arg=["docs"])).results
    future = time.time() + 2 * corpus.DAY
    monkeypatch.setattr(time, "time", lambda: future)
    http.content = index(broken)
    stale = run(search.search(rt, "render", engines_arg=["docs"]))
    assert stale.results and "stale" in stale.engines[0].note
    assert [h.url for h in offline(runtime(tmp_path, sources=sources), "render").results] == [ROOT + "api.html"]


def test_timed_out_refresh_returns_the_saved_copy_on_the_first_lookup(tmp_path, monkeypatch):
    assert run(search.search(runtime(tmp_path, PublicIndex()), "render", engines_arg=["docs"])).results
    later = time.time() + 2 * corpus.DAY
    monkeypatch.setattr(time, "time", lambda: later)

    class Slow(PublicIndex):
        async def get(self, name, url, **kwargs):
            self.calls.append(url)
            await asyncio.Event().wait()

    http = Slow()
    rt = runtime(tmp_path, http)
    parsed = []
    parse = corpus._cached
    monkeypatch.setattr(corpus, "_cached", lambda *args: parsed.append(1) or parse(*args))
    reply = run(discovery.lookup(rt, "sample.render", "en", "", "docs", 5, None, None, None,
                                 None, None, automatic=True, budget=.4))
    # the fallback takes the copy the timed out refresh had already parsed
    assert len(parsed) == 1
    assert [h.url for h in reply.results] == [ROOT + "api.html"]
    status = reply.engines[0]
    assert status.ok and status.cached and "2d ago, stale" in status.note and "timed out" in status.note
    assert run(search.search(runtime(tmp_path, http), "render", engines_arg=["docs"])).results
    assert len(http.calls) == 1


@pytest.mark.parametrize("shared", [True, False])
def test_a_client_waiting_for_a_refresh_can_still_use_the_saved_index(tmp_path, monkeypatch, shared):
    assert run(search.search(runtime(tmp_path, PublicIndex()), "render", engines_arg=["docs"])).results
    later = time.time() + 2 * corpus.DAY
    monkeypatch.setattr(time, "time", lambda: later)
    started = asyncio.Event()

    class Slow(PublicIndex):
        async def get(self, *args, **kwargs):
            started.set()
            await asyncio.Event().wait()

    async def exercise():
        a = runtime(tmp_path, Slow())
        b = a if shared else runtime(tmp_path, PublicIndex())
        first = asyncio.create_task(a.corpus.publisher(ROOT, "render", 5, True))
        try:
            await asyncio.wait_for(started.wait(), 2)
            reply = await discovery.lookup(b, "render", "en", "", "docs", 5, None, None, None, None, None, budget=.1)
            assert reply.results and "stale" in reply.engines[0].note and "timed out" in reply.engines[0].note
        finally:
            first.cancel()
            await asyncio.gather(first, return_exceptions=True)

    run(exercise())


def test_a_publisher_lock_timeout_returns_the_saved_copy(tmp_path, monkeypatch):
    assert run(search.search(runtime(tmp_path, PublicIndex()), "render", engines_arg=["docs"])).results
    later = time.time() + 2 * corpus.DAY
    monkeypatch.setattr(time, "time", lambda: later)
    monkeypatch.setattr(state, "LOCK_WAIT_S", .03)
    lock, = tmp_path.glob("publisher-*.lock")
    rt = runtime(tmp_path, PublicIndex())
    with state.file_lock(lock.with_suffix("")):
        hits, status = run(rt.corpus.publisher(ROOT, "render", 5, True))
    assert [h.url for h in hits] == [ROOT + "api.html"]
    assert status.cached and "stale" in status.note and "lock" in status.note and not rt.http.calls


@pytest.mark.parametrize("cancel_twice", [False, True])
def test_interrupting_a_snapshot_write_keeps_the_fresh_copy_and_lock(tmp_path, monkeypatch, cancel_twice):
    assert run(search.search(runtime(tmp_path, PublicIndex()), "render", engines_arg=["docs"])).results
    later = time.time() + 2 * corpus.DAY
    monkeypatch.setattr(time, "time", lambda: later)
    a = runtime(tmp_path, PublicIndex(DATA.replace(b"api.html", b"fresh.html")))
    b = runtime(tmp_path, PublicIndex(DATA.replace(b"api.html", b"other.html")))
    entered, finish = threading.Event(), threading.Event()
    put = a.cache._put

    def paused(key, value):
        if key.startswith("publisher-"):
            entered.set()
            finish.wait(5)
        return put(key, value)

    monkeypatch.setattr(a.cache, "_put", paused)

    async def exercise():
        task = asyncio.create_task(a.corpus.publisher(ROOT, "render", 5, True))
        try:
            assert await asyncio.to_thread(entered.wait, 2)
            task.cancel(corpus.LOOKUP_TIMEOUT)
            await asyncio.sleep(0)
            if cancel_twice:
                task.cancel()
                await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), 1)
                monkeypatch.setattr(state, "LOCK_WAIT_S", .05)
                await b.corpus.publisher(ROOT, "render", 5, True)
                assert not b.http.calls
            else:
                # The next offline lookup starts as soon as the first one returns.
                asyncio.get_running_loop().call_later(.1, finish.set)
                hits, _ = await asyncio.wait_for(task, 2)
                assert [h.url for h in hits] == [ROOT + "fresh.html"]
                saved, _ = await b.corpus.publisher(ROOT, "render", 5, False)
                assert [h.url for h in saved] == [ROOT + "fresh.html"]
        finally:
            finish.set()

    run(exercise())
    assert [h.url for h in offline(runtime(tmp_path), "render").results] == [ROOT + "fresh.html"]


def test_a_lookup_still_queued_for_a_slot_gets_the_saved_copy(tmp_path, monkeypatch):
    assert run(search.search(runtime(tmp_path, PublicIndex()), "render", engines_arg=["docs"])).results
    later = time.time() + 2 * corpus.DAY
    monkeypatch.setattr(time, "time", lambda: later)

    class Slow(PublicIndex):
        async def get(self, *args, **kwargs):
            await asyncio.Event().wait()

    async def exercise():
        # three slots per process: the fourth lookup waits for one when its budget runs out
        rt = runtime(tmp_path, Slow())
        return await asyncio.gather(*(discovery.lookup(rt, "render", "en", "", "docs", 5, None, None, None, None,
                                                       None, budget=.3) for _ in range(4)))

    for reply in run(exercise()):
        assert reply.results and "stale" in reply.engines[0].note and "timed out" in reply.engines[0].note


def test_a_timed_out_lookup_waits_only_a_bounded_grace_for_its_fallback(tmp_path, monkeypatch):
    assert run(search.search(runtime(tmp_path, PublicIndex()), "render", engines_arg=["docs"])).results
    later = time.time() + 2 * corpus.DAY
    monkeypatch.setattr(time, "time", lambda: later)
    parse = corpus._cached

    def slow_parse(*args):
        # a saved copy near MAX_BYTES takes about this long to parse
        time.sleep(1.5)
        return parse(*args)

    monkeypatch.setattr(corpus, "_cached", slow_parse)
    monkeypatch.setattr(discovery, "FALLBACK_GRACE_S", .3)

    async def exercise():
        rt = runtime(tmp_path, PublicIndex())
        started = time.perf_counter()
        reply = await discovery.lookup(rt, "render", "en", "", "docs", 5, None, None, None, None, None, budget=.2)
        return time.perf_counter() - started, reply

    took, reply = run(exercise())
    assert took < 1.1, took
    assert "timed out" in reply.engines[0].note


@pytest.mark.parametrize("cancel", [True, False])
def test_only_a_publisher_timeout_pauses_the_next_client(tmp_path, cancel):
    from weltsuche import discovery

    started = asyncio.Event()

    class Slow(PublicIndex):
        async def get(self, name, url, **kwargs):
            started.set()
            await asyncio.Event().wait()

    async def lookup():
        rt = runtime(tmp_path, Slow())
        job = asyncio.create_task(discovery.lookup(rt, "sample.render", "en", "", "docs", 5, None, None, None,
                                                   None, None, automatic=True, budget=5 if cancel else .5))
        if cancel:
            await asyncio.wait_for(started.wait(), 3)
            job.cancel()
            with pytest.raises(asyncio.CancelledError):
                await job
        else:
            result = await job
            assert started.is_set() and "timed out" in result.engines[0].note

    run(lookup())
    http = PublicIndex()
    result = run(search.search(runtime(tmp_path, http), "render", engines_arg=["docs"]))
    assert bool(http.calls) == cancel and bool(result.results) == cancel


@pytest.mark.parametrize("status", [200, 503])
def test_clients_share_a_publisher_refresh_even_on_failure(tmp_path, status):
    http = PublicIndex()
    http.status = status

    async def batch():
        return await asyncio.gather(*(search.search(runtime(tmp_path, http), "render", engines_arg=["docs"])
                                      for _ in range(3)))

    results = run(batch())
    assert len(http.calls) == 1
    assert all(r.engines[0].ok == (status == 200) for r in results)


def test_node_comes_from_an_absolute_path_entry_never_the_working_folder(tmp_path, monkeypatch):
    work, bin_dir = tmp_path / "work", tmp_path / "bin"
    work.mkdir()
    bin_dir.mkdir()
    for name in ("node.cmd", "node.bat", "node.exe", "node"):
        (work / name).write_text("")
        (work / name).chmod(0o755)
    (bin_dir / "node.cmd").write_text("")
    monkeypatch.chdir(work)
    monkeypatch.delenv("NoDefaultCurrentDirectoryInExePath", raising=False)
    monkeypatch.setenv("PATH", os.pathsep.join(["", ".", "work", str(bin_dir)]))
    monkeypatch.setattr(corpus, "_driver_fault", lambda config: "")
    assert runtime(tmp_path).corpus.node is None
    real = bin_dir / ("node.exe" if os.name == "nt" else "node")
    real.write_text("")
    real.chmod(0o755)
    assert runtime(tmp_path).corpus.node == str(real)


@needs_turso
def test_unhandled_node_errors_never_expose_the_module_path(tmp_path, monkeypatch):
    rt = runtime(tmp_path)
    rt.corpus.path.write_bytes(b"x")
    worker = tmp_path / "test-worker.mjs"
    worker.write_text('import "./missing-driver.mjs";', encoding="utf-8")
    monkeypatch.setattr(corpus, "WORKER", worker)
    _, status = run(rt.corpus.pages(["secretword"], [ROOT], 5))
    assert "worker failed without a diagnostic" in status.note and "missing-driver" not in status.note


@needs_turso
def test_worker_failure_hides_the_directory_even_when_the_path_exceeds_400_characters(tmp_path, caplog):
    folder = tmp_path.joinpath(*(["x" * 100] * 4))
    folder.mkdir(parents=True)
    rt = runtime(folder)
    rt.corpus.path.write_bytes(b"x" * 100_000)
    status = offline(rt, "secretword").engines[-1]
    with caplog.at_level(logging.WARNING, logger="weltsuche.corpus"):
        remember(rt.corpus, page(), lang="en")
    for message in (status.note, caplog.text):
        assert "worker: failed to open database public-pages-turso-v1.db:" in message
        assert str(tmp_path) not in message and tmp_path.as_posix() not in message


@needs_turso
def test_worker_failure_names_its_reason_without_the_path_or_the_query(tmp_path, caplog):
    rt = runtime(tmp_path)
    rt.corpus.path.write_bytes(b"x" * 100_000)
    reason = "worker: failed to open database public-pages-turso-v1.db: File is not a database"
    hits, status = run(rt.corpus.pages(["secretword"], [ROOT], 5))
    assert status.note == f"no usable page index, Turso index unavailable ({reason})"
    with caplog.at_level(logging.WARNING, logger="weltsuche.corpus"):
        remember(rt.corpus, page(), lang="en")
    assert [r.getMessage() for r in caplog.records] == [f"public pages: write skipped for docs.example.org ({reason})"]
    said = f'parse error near "a b" in {ROOT}x at Secretword, {rt.corpus.path}'.encode()
    assert corpus._reason(said, rt.corpus.path, ["secretword"]) == 'parse error near "..." in <url> at ..., ' \
                                                                   "public-pages-turso-v1.db"


def test_a_short_query_word_is_hidden_only_where_it_stands_alone(tmp_path):
    said = b"File is not a database (a orchid query)"
    assert corpus._reason(said, tmp_path / "x.db", ["a", "orchid"]) == "File is not ... database (... ... query)"


def test_a_fetch_does_not_wait_for_the_index_write(tmp_path, monkeypatch, caplog):
    store = runtime(tmp_path).corpus
    store.node = "node"
    events, release = [], threading.Event()

    def write(item, lang):
        release.wait(2)
        events.append(f"written {item.url.removeprefix(ROOT)} {item.text}")

    monkeypatch.setattr(store, "_write", write)

    async def exercise():
        await store.remember(page(text="old"), "en")
        events.append("returned")
        # the newer read of a queued url replaces the queued copy
        await store.remember(page(text="new"), "en")
        await store.remember(page(text="late"), "en", stamp=time.time() - 10)
        for i in range(64):
            await store.remember(page(url=ROOT + f"{i}.html", text="x"), "en")
        release.set()
        await store.close()

    with caplog.at_level(logging.WARNING, logger="weltsuche.corpus"):
        run(exercise())
    assert events == ["returned", "written a.html new", *(f"written {i}.html x" for i in range(63))]
    assert [r.getMessage() for r in caplog.records] == [f"public pages: write dropped for {ROOT}63.html (backlog full)"]


def test_the_queue_only_keeps_the_indexed_part_of_a_page(tmp_path, monkeypatch):
    store = runtime(tmp_path).corpus
    store.node = "node"
    written = []
    monkeypatch.setattr(store, "_write", lambda item, lang: written.append((item.title, item.text, lang)))
    large = page(title="x" * 400, text="y" * 1_000_000)
    remember(store, large)
    assert written == [("x" * 300, "y" * 32_000, "en")]


def test_an_unexpected_write_failure_is_logged_by_host_and_the_queue_goes_on(tmp_path, monkeypatch, caplog):
    store = runtime(tmp_path).corpus
    store.node = "node"
    written = []

    def write(item, lang):
        if item.text == "secret words":
            raise RuntimeError("secret words")
        written.append(item.url.removeprefix(ROOT))

    monkeypatch.setattr(store, "_write", write)
    with caplog.at_level(logging.WARNING, logger="weltsuche.corpus"):
        remember(store, page(text="secret words"), page(url=ROOT + "b.html"))
    assert written == ["b.html"]
    assert [r.getMessage() for r in caplog.records] == ["public pages: write skipped for docs.example.org (RuntimeError)"]


def test_close_waits_a_bounded_time_and_counts_the_dropped_writes(tmp_path, monkeypatch, caplog):
    store = runtime(tmp_path).corpus
    store.node = "node"
    written = []

    def write(item, lang):
        time.sleep(.3)
        written.append(item.url.removeprefix(ROOT))

    monkeypatch.setattr(store, "_write", write)
    monkeypatch.setattr(corpus, "CLOSE_GRACE_S", .1)
    with caplog.at_level(logging.WARNING, logger="weltsuche.corpus"):
        remember(store, page(), page(url=ROOT + "b.html"), page(url=ROOT + "c.html"))
    assert written == ["a.html"]
    assert [r.getMessage() for r in caplog.records] == ["public pages: 2 queued writes dropped at close"]


def test_offline_fallback_keeps_general_questions_on_the_web(monkeypatch):
    root = "https://docs.python.org/3/"

    class Saved:
        def __init__(self):
            self.sources = {root: ("sphinx", "en", ["python", "asyncio"])}

        async def publisher(self, root, query, limit, online, filetype=""):
            # what a cached python search index gives for words it holds
            return [Hit(title="fractions", url=root + "library/fractions.html", engines=["docs:" + root])], \
                EngineStatus(engine="docs:" + root, ok=True, count=1, cached=True)

        async def pages(self, words, roots, limit, filetype=""):
            return [], EngineStatus(engine="local", ok=True, count=0)

    async def provider(rt, name, *args):
        return [], EngineStatus(engine=name, ok=name != "google", count=0, note="blocked: http 429")

    cfg = config(ENGINES_BY_LANG={"*": ["google", "duckduckgo"]}, SEARCH_ESCALATION=[], SEARCH_ENGINE_DEADLINE_S=5,
                 LOCAL_SEARXNG_PORT=0, DISCUSSION_ENGINES={"*": []})
    monkeypatch.setattr(search, "_run_engine", provider)
    rt = SimpleNamespace(config=cfg, corpus=Saved(), http=None, cache=None, breakers=None)
    reply = run(search.search(rt, "convert decimal to fraction by hand", "en", escalate=True, discuss=True))
    assert reply.results == [] and not reply._direct
    assert reply.next[0].args["queries"][0]["engines"] == ["deep"]


def _failed_web(monkeypatch):
    async def provider(rt, name, *args):
        return [], EngineStatus(engine=name, ok=False, count=0, note="blocked: http 429")

    monkeypatch.setattr(search, "_run_engine", provider)
    return config(ENGINES_BY_LANG={"*": ["google", "duckduckgo"]}, SEARCH_ESCALATION=[], SEARCH_ENGINE_DEADLINE_S=5,
                  LOCAL_SEARXNG_PORT=0, DISCUSSION_ENGINES={"*": []})


async def _no_angle_engines(rt, lang, region):
    return []


_DEEP_RETRY = [("search", {"queries": [{"query": "sample foo_bar api", "lang": "en", "region": "us",
                                        "engines": ["deep"]}]}),
               ("suggest", {"query": "sample foo_bar api", "lang": "en", "region": "us"})]


def test_saved_pages_in_docs_keep_the_deep_retry_and_the_widening(monkeypatch):
    async def lookup(rt, query, lang, region, mode, *args, automatic, budget):
        assert mode == "docs"
        return SearchReply(query=query, lang=lang, region=region, summary="docs: 1 results",
                           results=[Hit(title="saved", url=ROOT + "a.html", engines=["local"])],
                           engines=[EngineStatus(engine="local", ok=True, count=1, cached=True)])

    monkeypatch.setattr(discovery, "lookup", lookup)
    monkeypatch.setattr(research, "_fast_engines", _no_angle_engines)
    rt = SimpleNamespace(config=_failed_web(monkeypatch), corpus=SimpleNamespace(sources={}), http=None, cache=None,
                         breakers=None)
    reply = run(search.search(rt, "sample foo_bar api", "en", escalate=True, discuss=True))
    assert [h.url for h in reply.results] == [ROOT + "a.html"] and reply._direct is False
    assert [(c.tool, c.args) for c in reply.next] == _DEEP_RETRY
    plans = run(research._angle_plans(rt, [Query(query="sample foo_bar api")], [reply]))
    assert plans[0] == (0, "sample foo_bar api", ["deep"], "1 results were few")


def test_a_docs_answer_of_saved_pages_alone_keeps_the_deep_retry(monkeypatch):
    found = []

    class Saved:
        def __init__(self):
            self.sources = {ROOT: ("mkdocs", "en", ["sample"])}

        async def publisher(self, root, query, limit, online, filetype=""):
            return found, EngineStatus(engine="docs:" + root, ok=True, count=len(found), cached=True)

        async def pages(self, words, roots, limit, filetype=""):
            return [Hit(title="saved", url=ROOT + "a.html", engines=["local"])], \
                EngineStatus(engine="local", ok=True, count=1)

    rt = SimpleNamespace(config=_failed_web(monkeypatch), corpus=Saved(), http=None, cache=None, breakers=None)
    reply = run(search.search(rt, "sample foo_bar api", "en", escalate=True, discuss=True))
    assert [h.url for h in reply.results] == [ROOT + "a.html"] and reply._direct is False
    assert [(c.tool, c.args) for c in reply.next] == _DEEP_RETRY
    # a hit of the publisher's own catalog is the answer: no retry, and research leaves it as it is
    found.append(Hit(title="sample.render", url=ROOT + "api.html", engines=["docs:" + ROOT]))
    reply = run(search.search(rt, "sample foo_bar api", "en", escalate=True, discuss=True))
    assert [h.url for h in reply.results] == [ROOT + "api.html", ROOT + "a.html"] and reply._direct is True
    assert reply.next == []


def test_an_unshipped_sqlite_page_file_is_neither_read_nor_changed(tmp_path):
    rt = runtime(tmp_path)
    old = tmp_path / "public-pages-v1.db"
    db = sqlite3.connect(old)
    try:
        db.execute("CREATE VIRTUAL TABLE pages USING fts5(url UNINDEXED,title,body,lang UNINDEXED,stamp UNINDEXED)")
        db.execute("INSERT INTO pages VALUES (?,?,?,?,?)", (ROOT + "a.html", "old", "word", "en", int(time.time())))
        db.commit()
    finally:
        db.close()
    before = old.read_bytes()
    assert offline(rt, "word").results == [] and old.read_bytes() == before


def test_a_timed_out_lookup_serves_the_fresh_saved_copy_not_an_old_one_in_memory(tmp_path, monkeypatch):
    # the fallback took this process's 2-day-old copy in memory although another client had saved a fresh
    # one, because the timeout hit while that was being parsed (fix review 2026-12-17)
    fresh_index = json.dumps({"docs": [{"location": "fresh.html", "title": "sample.render", "text": "render API"}]})

    async def exercise():
        a = runtime(tmp_path, PublicIndex())
        first = await discovery.lookup(a, "render", "en", "", "docs", 5, None, None, None, None, None, budget=5)
        assert [h.url for h in first.results] == [ROOT + "api.html"]
        later = time.time() + 2 * corpus.DAY
        monkeypatch.setattr(time, "time", lambda: later)
        # another client sharing the cache refreshes the index
        b = runtime(tmp_path, PublicIndex(fresh_index.encode()))
        fresh = await discovery.lookup(b, "render", "en", "", "docs", 5, None, None, None, None, None, budget=5)
        assert [h.url for h in fresh.results] == [ROOT + "fresh.html"]
        parse = corpus._cached

        def slow_parse(*args):
            time.sleep(.4)  # a larger index, parsed well inside the fallback's grace
            return parse(*args)

        monkeypatch.setattr(corpus, "_cached", slow_parse)
        return await discovery.lookup(a, "render", "en", "", "docs", 5, None, None, None, None, None, budget=.2)

    reply = run(exercise())
    assert [h.url for h in reply.results] == [ROOT + "fresh.html"], reply.engines[0].note
