"""offline checks for engine cache identity, disk scans and read limits."""

import asyncio
import gc
import json
import os
import stat
import weakref
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.helpers import Http, JsonResp, MemCache, NullCache, QuietBreakers, config, run
from weltsuche import engines, fetch, search, state
from weltsuche.engines import github


def test_automatic_github_catalog_is_public_even_alongside_a_signed_in_search(monkeypatch):
    rows = [{"full_name": "sample/orchids-" + name, "html_url": "https://github.com/sample/orchids-" + name,
             "visibility": name, "private": name == "private"} for name in ("public", "private", "internal")]
    monkeypatch.setattr(github, "_token", {"value": "placeholder"})
    http = Http(JsonResp({"items": rows}))
    http.config = config(GITHUB_AUTH="gh", ENGINES_BY_LANG={"*": []}, DISCUSSION_ENGINES={"*": []})
    cache = MemCache()
    rt = SimpleNamespace(config=http.config, http=http, breakers=QuietBreakers(), cache=cache,
                         corpus=SimpleNamespace(sources={}))

    async def both():
        return await asyncio.gather(
            search.search(rt, "orchids", sites=["github.com"], discover=True),
            search.search(rt, "orchids", engines_arg=["github"]))

    public, explicit = run(both())
    assert [h.title for h in public.results] == ["sample/orchids-public"]
    assert "sample/orchids-private" in {h.title for h in explicit.results}
    assert sorted("Authorization" in opts["extra_headers"] for _, opts in http.sent) == [False, True]
    # the signed-in answer is kept under its own scope, never under the public one
    assert sorted(k.split("|")[0] for k in cache.data if k.startswith(("member-", "public-v2|"))) == [
        github.cache_scope("placeholder"), github.cache_scope("")]
    assert "orchids-private" not in repr({k: v for k, v in cache.data.items() if not k.startswith("member-")})
    signed = run(search.search(rt, "orchids", engines_arg=["github"]))
    assert "sample/orchids-private" in {h.title for h in signed.results} and signed.engines[0].cached
    http.config = rt.config = config(GITHUB_AUTH="none")
    again = run(search.search(rt, "orchids", engines_arg=["github"]))
    assert [h.title for h in again.results] == ["sample/orchids-public"]
    assert again.engines[0].cached
    assert len(http.sent) == 2


def test_automatic_deep_step_does_not_inherit_the_login(monkeypatch):
    row = {"full_name": "sample/orchids", "html_url": "https://github.com/sample/orchids", "private": True}
    monkeypatch.setattr(github, "_token", {"value": "placeholder"})
    http = Http(JsonResp({"items": [row]}))
    http.config = config(GITHUB_AUTH="gh", ENGINE_SETS={"deep": {"*": ["github", "github_code"]}})
    rt = SimpleNamespace(config=http.config, http=http, breakers=QuietBreakers(), cache=MemCache())
    lists, statuses, _ = run(search._deep_step(rt, "orchids", "en", "us", ["google"], None,
                                               5, 5, None, {}, 10))
    assert len(http.sent) == 1 and "Authorization" not in http.sent[0][1]["extra_headers"]
    assert not any(hits for _, hits in lists)
    assert any(s.engine == "github" and s.ok for s in statuses)


def test_anonymous_github_ignores_saved_login_and_old_unscoped_cache(monkeypatch):
    monkeypatch.setattr(github, "_token", {"value": "placeholder"})
    http = Http(JsonResp({"items": []}))
    cache = MemCache({"github|en|us|5|orchids|[]": [{"title": "orchids", "url": "https://github.com/sample/private"}]})
    hits, status = run(engines.run("github", http, QuietBreakers(), cache, http.config, "orchids", "en", "us", 5))
    assert not hits and not status.cached and status.ok
    assert "Authorization" not in http.sent[0][1]["extra_headers"]
    assert run(github.token(http.config)) == ""


def test_github_login_stays_with_its_cache_key_and_running_search(monkeypatch):
    class HeldCache(MemCache):
        async def get(self, key, ttl):
            if not started.is_set():
                started.set()
                await release.wait()
            return await super().get(key, ttl)

    class Accounts(Http):
        async def request(self, name, method, url, **kwargs):
            if url.endswith("/code"):
                return JsonResp({}, status=401)
            owner = "first" if kwargs["extra_headers"]["Authorization"] == "Bearer fixture-a" else "second"
            self.sent.append(owner)
            return JsonResp({"items": [{"full_name": owner + "/orchids", "private": True,
                                       "html_url": f"https://github.com/{owner}/orchids"}]})

    async def switched():
        return "fixture-b"

    http = Accounts(None)
    http.config = config(GITHUB_AUTH="gh")
    rt = SimpleNamespace(config=http.config, http=http, breakers=QuietBreakers(), cache=HeldCache())
    monkeypatch.setattr(github, "_token", {"value": "fixture-a"})
    monkeypatch.setattr(github, "read_gh_token", switched)
    started, release = asyncio.Event(), asyncio.Event()

    async def exercise():
        def ask():
            return search.search(rt, "orchids", engines_arg=["github"])

        first = asyncio.create_task(ask())
        await asyncio.wait_for(started.wait(), 2)
        try:
            await search.search(rt, "flowers", engines_arg=["github_code"])
            assert await github.token(rt.config) == "fixture-b"
            second = await asyncio.wait_for(ask(), 2)
            assert [r.title for r in second.results] == ["second/orchids"]
        finally:
            release.set()
            reply = await first
        assert [r.title for r in reply.results] == ["first/orchids"]
        for owner, login in (("second", "fixture-b"), ("first", "fixture-a")):
            github._token["value"] = login
            again = await ask()
            assert again.engines[0].cached and [r.title for r in again.results] == [owner + "/orchids"]

    run(exercise())
    assert http.sent == ["second", "first"]


def test_github_hits_signed_in_as_one_account_are_not_served_to_another(monkeypatch):
    # one "member-v1" scope for every login: the next process after a gh account switch got the old account's hits
    def private_of(owner):
        return JsonResp({"items": [{"full_name": owner + "/orchids", "html_url": f"https://github.com/{owner}/orchids",
                                    "private": True}]})

    http = Http(private_of("first"))
    http.config = config(GITHUB_AUTH="gh")
    cache = MemCache()

    def ask(login):
        monkeypatch.setattr(github, "_token", {"value": login})
        return run(engines.run("github", http, QuietBreakers(), cache, http.config, "orchids", "en", "us", 5))

    hits, status = ask("placeholder-a")
    assert [h.title for h in hits] == ["first/orchids"] and not status.cached
    http.answer = private_of("second")
    hits, status = ask("placeholder-b")
    assert [h.title for h in hits] == ["second/orchids"] and not status.cached
    hits, status = ask("placeholder-a")
    assert [h.title for h in hits] == ["first/orchids"] and status.cached
    assert len(http.sent) == 2
    assert sorted(k.split("|")[0] for k in cache.data) == [github.cache_scope("placeholder-b"), github.cache_scope("placeholder-a")]
    assert "placeholder" not in repr(list(cache.data))


@pytest.fixture
def carriers(monkeypatch):
    calls = []

    def install(name):
        async def answer(http, query, lang, region, n, params=None):
            calls.append((name, query))
            domain = query.split()[0].removeprefix("site:") if query.startswith("site:") else name + ".example.org"
            return [{"title": "orchids", "url": f"https://{domain}/orchids", "snippet": "orchids"}]

        monkeypatch.setitem(engines.MODULES, name, SimpleNamespace(NAME=name, HOME="", search=answer))

    install("first")
    install("second")
    return calls


def test_site_alias_cache_tracks_carrier_and_domain_set(carriers):
    cache = MemCache()

    def ask(carrier, domains, query="orchids", only=False):
        cfg = config(SITE_ENGINES={"forum": (carrier, domains)})
        read = engines.cached_run if only else engines.run
        return run(read("forum", None, QuietBreakers(), cache, cfg, query, "en", "us", 5))

    sites = ["a.example.org", "b.example.org"]
    assert not ask("first", sites)[1].cached
    assert ask("first", sites[::-1])[1].cached
    hits, status = ask("first", "c.example.org")
    assert not status.cached and hits[0].url == "https://c.example.org/orchids"
    assert not ask("second", "c.example.org")[1].cached
    assert ask("second", "c.example.org", only=True)[1].cached
    assert ask("second", "c.example.org", query="roses", only=True) is None
    assert len(carriers) == 3


def test_cached_site_hits_must_still_belong_to_the_site(carriers):
    cache = MemCache()
    cfg = config(SITE_ENGINES={"forum": ("first", "a.example.org")})
    args = ("forum", None, QuietBreakers(), cache, cfg, "orchids", "en", "us", 5)
    run(engines.run(*args))
    next(iter(cache.data.values()))[0]["url"] = "https://b.example.org/other"
    hits, status = run(engines.run(*args))
    assert hits[0].url == "https://a.example.org/orchids" and not status.cached
    assert len(carriers) == 2


def test_broken_cache_entry_does_not_drop_the_other_engines_hits(tmp_path, carriers):
    rt = SimpleNamespace(cache=state.Cache(tmp_path), breakers=QuietBreakers(), config=config(), http=None)

    def ask():
        return run(search.search(rt, "orchids", "en", "us", ["first", "second"]))

    assert len(ask().results) == 2
    record = next(tmp_path.glob("*.json"))
    record.write_text(json.dumps({**json.loads(record.read_text(encoding="utf-8")), "ts": None}), encoding="utf-8")
    reply = ask()
    assert len(reply.results) == 2
    assert sum(s.cached for s in reply.engines) == 1
    assert len(carriers) == 3


@pytest.mark.parametrize("stamp", [None, "bad", False, float("nan"), float("inf"), pytest.param(10 ** 400, id="huge")])
def test_cache_ignores_invalid_timestamps(tmp_path, stamp):
    cache = state.Cache(tmp_path)
    state.write_json_atomic(cache._path("test"), {"version": state.CACHE_VERSION, "ts": stamp, "value": "obsolete"})
    assert run(cache.get("test", 60)) is None


def test_scan_counts_only_regular_entries_and_keeps_new_temps(tmp_path):
    cache = state.Cache(tmp_path / "cache", max_bytes=8)
    assert run(cache.stats()) == {"files": 0, "bytes": 0}
    cache.dir.mkdir()
    (cache.dir / "folder.json").mkdir()
    (cache.dir / ".tmp-new.json").write_bytes(b"unfinished")
    (cache.dir / "other.bin").write_bytes(b"not an entry")
    cache._path("entry").write_bytes(b"12345678")
    assert run(cache.stats()) == {"files": 1, "bytes": 8}
    assert run(cache.trim()) == 0
    assert (cache.dir / ".tmp-new.json").is_file()


def test_cache_sweep_ignores_links(tmp_path, monkeypatch):
    # the windows test account may not have permission to create a symlink.
    def link_stat(*, follow_symlinks=True):
        assert not follow_symlinks
        return SimpleNamespace(st_mode=stat.S_IFLNK)

    entry = SimpleNamespace(name="link.json", stat=link_stat)
    monkeypatch.setattr(state, "os", SimpleNamespace(scandir=lambda directory: nullcontext([entry])))
    assert list(state.Cache(tmp_path)._entries()) == []


@pytest.mark.parametrize("replaced", [True, False])
def test_trim_rechecks_an_entry_changed_after_the_scan(tmp_path, monkeypatch, replaced):
    cache = state.Cache(tmp_path, max_bytes=8)
    oldest = cache._path("oldest")
    oldest.write_bytes(b"old")
    os.utime(oldest, (1_000_000, 1_000_000))
    other = cache._path("other")
    other.write_bytes(b"12345678")
    scan = cache._entries

    def race(temps):
        yield from scan(temps)
        if replaced:
            state.write_bytes_atomic(oldest, b"recent")
        else:
            oldest.unlink()

    monkeypatch.setattr(cache, "_entries", race)
    if replaced:
        assert run(cache.trim()) == 1
        assert oldest.read_bytes() == b"recent"
        assert not other.exists()
    else:
        assert run(cache.trim()) == 0
        assert other.read_bytes() == b"12345678"


def test_closed_breakers_can_be_collected(tmp_path):
    def closed():
        breakers = state.Breakers(tmp_path / "state.db")
        engines.answered(breakers, "first")
        run(breakers.close())
        return weakref.ref(breakers)

    refs = [closed() for _ in range(3)]
    gc.collect()
    assert all(ref() is None for ref in refs)


def test_slow_page_reads_keep_their_turns_through_cleanup(monkeypatch):
    rt = SimpleNamespace(config=config(PAGES_IN_FLIGHT=2, TIMEOUT_S=0.01, FETCH_DEADLINE_S=2))
    active = peak = 0

    async def read(rt, key, url, *args):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        try:
            await asyncio.sleep(0.06)
            return fetch.Page(url=url)
        finally:
            active -= 1

    async def reads():
        return await asyncio.gather(*(fetch._page(rt, f"https://example.org/{i}", "en", False, "auto", True, True)
                                      for i in range(12)))

    monkeypatch.setattr(fetch, "_read_page", read)
    monkeypatch.setattr(fetch, "PAGES_QUEUED", 4)
    pages = run(reads())
    # twelve reads, more than the bound: with exactly eight, peak == 8 was only the number of reads
    errors = [page.error for page, _ in pages if page.error]
    assert len(errors) == 4 and set(errors) == {
        "rate limited: 8 page reads are running or waiting in this process; call again later, with fewer pages"}
    assert peak == 2 and active == 0


def test_cancelled_read_releases_its_turn():
    rt = SimpleNamespace(config=config(PAGES_IN_FLIGHT=1, FETCH_DEADLINE_S=1))

    async def exercise():
        turns = fetch._turns(rt)
        entered = asyncio.Event()
        cleaned = asyncio.Event()

        async def hold(waited_s):
            entered.set()
            try:
                await asyncio.sleep(10)
            finally:
                await asyncio.sleep(0)
                cleaned.set()

        first = asyncio.create_task(fetch._in_turn(rt, turns, "https://example.org/a", hold))
        await asyncio.wait_for(entered.wait(), 1)
        second = asyncio.create_task(fetch._in_turn(rt, turns, "https://example.org/b",
                                                   lambda waited_s: asyncio.sleep(0, result="finished")))
        await asyncio.sleep(0)
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        assert cleaned.is_set()
        assert await second == "finished"

    run(exercise())


def test_a_read_queued_behind_a_hung_page_is_refused_before_its_time_runs_out(monkeypatch):
    # the wait went to the deadline: the queued read began with 1 s and "timed out" after 2.95 s
    rt = SimpleNamespace(config=config(PAGES_IN_FLIGHT=1, TIMEOUT_S=0.5, FETCH_DEADLINE_S=2), cache=NullCache())

    async def load(rt, url, lang, raw):
        await asyncio.sleep(60 if url.endswith("/hung") else 1.2)  # an ordinary page that needs 1.2 s
        return fetch.Page(url=url, text="fine")

    monkeypatch.setattr(fetch, "_read", load)

    async def both():
        hung = asyncio.ensure_future(fetch._page(rt, "https://example.org/hung", "en", False, "auto", True, True))
        await asyncio.sleep(0.05)
        began = asyncio.get_running_loop().time()
        page, _ = await fetch._page(rt, "https://example.org/next", "en", False, "auto", True, True)
        took = asyncio.get_running_loop().time() - began
        await hung
        return page, took

    page, took = run(both())
    # refused while a read would still have TIMEOUT_S, and within FETCH_DEADLINE_S
    assert page.error.startswith("rate limited: all 1 turns for page reads (PAGES_IN_FLIGHT) stayed taken for 2s")
    assert took < 1.9


@pytest.mark.parametrize("route, raw, redirect, stored, expected", [
    ("auto", False, False, True, True),
    ("direct", False, False, True, True),
    ("auto", True, False, True, False),
    ("auto", False, True, True, False),
    ("auto", False, False, False, False),
    ("browser", False, False, True, False),
])
def test_remember_only_eligible_cache_writes(monkeypatch, route, raw, redirect, stored, expected):
    url = "https://example.org/guide"
    remembered = []

    async def load(*args):
        return fetch.Page(url=url + ("/moved" if redirect else ""), text="example", status=200)

    async def put(key, value):
        return stored

    async def remember(page, lang, *, stamp):
        remembered.append((page.url, lang))

    monkeypatch.setattr(fetch, "_read", load)
    monkeypatch.setattr(fetch, "_forced", load)
    rt = SimpleNamespace(config=config(), cache=SimpleNamespace(put=put), corpus=SimpleNamespace(remember=remember))
    page = run(fetch._read_page(rt, "key", url, "de", raw, route, False))
    assert page.text == "example"
    assert remembered == ([(url, "de")] if expected else [])


def test_the_pages_in_flight_comment_says_reads_past_the_queue_are_refused():
    # the comment said new reads "wait for a later call"; _page_once refuses them at once
    source = (Path(fetch.__file__).parent / "config.example.py").read_text(encoding="utf-8")
    comment = source.split("\nPAGES_IN_FLIGHT =")[0].rsplit("\n\n", 1)[1]
    assert "refused until some finish" in comment and "wait for a later call" not in comment
