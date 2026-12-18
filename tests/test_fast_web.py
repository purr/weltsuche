"""Default web searches can finish before a slow provider. All engines here are simulated."""

import asyncio
from types import SimpleNamespace

import pytest

from tests.helpers import QuietBreakers, config, run
from weltsuche import research, search
from weltsuche.models import EngineStatus, FetchReply, Hit, Query


def _rt(*names, grace=.02):
    cfg = config(ENGINES_BY_LANG={"*": list(names)}, SEARCH_FAST_GRACE_S=grace, SEARCH_ESCALATION=[],
                 SEARCH_ENGINE_DEADLINE_S=3, LOCAL_SEARXNG_PORT=0, DISCUSSION_ENGINES={"*": ["reddit"]})
    return SimpleNamespace(config=cfg, corpus=SimpleNamespace(sources={}), http=None, cache=None, breakers=None)


def _answer(name, count=6, *, title="orchid care", domain=None):
    hits = [Hit(title=title, url=f"https://{domain or name}.example.org/{i}") for i in range(count)]
    return hits, EngineStatus(engine=name, ok=True, count=len(hits))


def _cut(monkeypatch):
    """an event set once the ranked page ended the wait (the fast cut): a run that waits for it answers late
    on any scheduler, not by a sleep against the grace."""
    cut = asyncio.Event()
    original = search._await_runs

    async def spy(*args, ready=None, **kwargs):
        def checked(answers):
            done = ready(answers)
            if done:
                cut.set()
            return done

        return await original(*args, ready=checked if ready else None, **kwargs)

    monkeypatch.setattr(search, "_await_runs", spy)
    return cut


@pytest.mark.parametrize("locale, limit", [(None, None), ("de", 8)])
def test_default_reply_preserves_failures_and_slow_shared_work(monkeypatch, locale, limit):
    rt = _rt("google", "duckduckgo", "ecosia", "brave", grace=.05)
    calls = []

    async def exercise():
        release = asyncio.Event()

        async def provider(rt, name, *args):
            calls.append(name)
            if name == "brave":
                await release.wait()
            if name == "reddit":
                await asyncio.sleep(.2)  # the discussion lane answers after the web engines
            if name == "ecosia":
                await asyncio.sleep(.005)  # a real failure arriving inside the grace
                return [], EngineStatus(engine=name, ok=False, count=0, note="unavailable")
            return _answer(name)

        monkeypatch.setattr(search, "_run_engine", provider)
        q = Query(query="orchid care", lang=locale, max_results=limit)
        reply, = await asyncio.wait_for(search.search_many(rt, [q], deadline=20), 2)
        assert len(reply.results) == (limit or rt.config.MAX_RESULTS)
        assert reply.lang == (locale or rt.config.DEFAULT_LANG)
        statuses = {s.engine: s for s in reply.engines}
        assert statuses["ecosia"].note == "unavailable"
        assert "no answer from ecosia (see engines)" in reply.summary
        assert "; still running: brave; " in reply.summary
        assert "found nothing" not in reply.summary
        assert not statuses["brave"].ok and "SEARCH_FAST_GRACE_S" in statuses["brave"].note
        assert statuses["reddit"].ok and statuses["reddit"].count == 6
        # A caller requesting one engine joins its pending work, without a second run.
        joined = asyncio.create_task(search.search(rt, q.query, lang=locale, engines_arg=["brave"]))
        await asyncio.sleep(0)
        release.set()
        assert (await joined).engines[0].ok
        assert calls.count("brave") == 1

    run(exercise())


@pytest.mark.parametrize("options", [
    {"engines_arg": ["google", "duckduckgo", "brave"]}, {"engines_arg": ["deep"]},
    {"max_results": 9}, {"sites": ["example.org"]}, {"exclude_sites": ["elsewhere.org"]},
    {"time": "day"}, {"filetype": "pdf"}, {"params": {"safe": "off"}},
    {"query": "orchid care site:example.org"}, {"query": "orchid care lang:en"},
    {"query": '"orchid care"'}, {"query": "orchid care -water"},
    {"query": "orchid care with water instructions for the spring season"},
    {"discover": False},
])
def test_explicit_and_filtered_queries_keep_their_full_wait(monkeypatch, options):
    rt = _rt("google", "duckduckgo", "brave")
    original = search._await_runs
    checks = []

    async def check(*args, **kwargs):
        checks.append(kwargs["enough"])
        return await original(*args, **kwargs)

    async def provider(rt, name, *args):
        return _answer(name)

    monkeypatch.setattr(search, "_run_engine", provider)
    monkeypatch.setattr(search, "_await_runs", check)
    run(search.search(rt, **{"discover": True, "query": "orchid care", "max_results": 4, **options}))
    assert checks == [None]


@pytest.mark.parametrize("first, second, grace", [
    ("google", "duckduckgo", 0),  # disabled
    ("google", "startpage", .001), ("duckduckgo", "yahoo", .001),  # same upstream
    ("google", "searxng_local", .001), ("google", "wikipedia", .001),
])
def test_disabled_or_one_index_waits_for_the_slow_engine(monkeypatch, first, second, grace):
    rt = _rt(first, second, "brave", grace=grace)

    async def provider(rt, name, *args):
        if name == "brave":
            await asyncio.sleep(.05)
        return _answer(name)

    monkeypatch.setattr(search, "_run_engine", provider)
    reply = run(search.search(rt, "orchid care", discover=True, max_results=4))
    assert all(s.ok for s in reply.engines)


def test_matches_below_the_requested_page_do_not_end_the_wait(monkeypatch):
    rt = _rt("google", "duckduckgo", "brave", grace=.001)

    async def provider(rt, name, *args):
        if name == "brave":
            await asyncio.sleep(.05)
            return _answer(name)
        hits, status = _answer(name, 8)
        for hit in hits[:4]:
            hit.title = "unrelated"
        return hits, status

    monkeypatch.setattr(search, "_run_engine", provider)
    reply = run(search.search(rt, "orchid care", discover=True, max_results=4))
    assert all(s.ok for s in reply.engines)
    assert any(hit.title == "orchid care" for hit in reply.results)


def test_discussion_arriving_during_the_grace_counts_in_the_ranked_page(monkeypatch):
    rt = _rt("google", "duckduckgo", "brave", grace=.05)

    async def provider(rt, name, *args):
        if name == "reddit":
            await asyncio.sleep(.005)
            hits, status = _answer(name, 1, title="unrelated")
            hits[0].url = "https://www.reddit.com/r/gardening/comments/abc123/unrelated/"
            return hits, status
        if name == "brave":
            await asyncio.sleep(.1)
        return _answer(name)

    monkeypatch.setattr(search, "_run_engine", provider)
    reply = run(search.search(rt, "orchid care", "en", discover=True, discuss=True, max_results=4))
    assert any(hit.title == "unrelated" for hit in reply.results)
    assert next(s for s in reply.engines if s.engine == "brave").ok


@pytest.mark.parametrize("read", [0, 4])
def test_late_discussion_keeps_the_page_relevant_and_includes_finished_web_runs(monkeypatch, read):
    rt = _rt("google", "duckduckgo", "brave")
    rt.config.SEARCH_ENGINE_DEADLINE_S = 30
    rt.breakers = QuietBreakers()
    cut = _cut(monkeypatch)
    finished = asyncio.Event()
    reads = []

    async def provider(rt, name, query, *args):
        if query != "orchid care":
            return _answer(name, 0)
        if name == "brave":
            # after the cut by an event: an 80 ms sleep against the 20 ms grace kept it green only on an idle
            # runner (review 2026-12-17)
            await asyncio.wait_for(cut.wait(), 5)
            finished.set()
        if name == "reddit":
            await finished.wait()
            hits, status = _answer(name, 1, title="orchid photos")
            hits[0].url = "https://www.reddit.com/r/gardening/comments/abc123/photos/"
            return hits, status
        return _answer(name)

    async def fetch(rt, requests, *args):
        reads.extend(r.url for r in requests)
        return [FetchReply(url=r.url, error="unavailable") for r in requests]

    monkeypatch.setattr(search, "_run_engine", provider)
    monkeypatch.setattr(research, "_read", fetch)
    q = Query(query="orchid care", lang="en", max_results=4)
    reply, = run(research.research(rt, [q], read=read)).searches
    assert bool(reads) == bool(read) and not any("reddit" in u for u in reads)
    assert [h.title for h in reply.results] == ["orchid care"] * 4
    assert all(s.ok for s in reply.engines) and "still running" not in reply.summary


@pytest.mark.parametrize("late", ["duplicate", "shorter snippet", "low rank"])
def test_a_late_vote_cannot_promote_an_irrelevant_early_hit(monkeypatch, late):
    rt = _rt("google", "duckduckgo", "brave")
    cut = _cut(monkeypatch)
    finished = asyncio.Event()
    weak = Hit(title="orchid photos", url="https://example.org/photos", snippet="orchid photos for your walls")

    async def provider(rt, name, query, *args):
        if name == "brave":
            await asyncio.wait_for(cut.wait(), 5)
            finished.set()
            if late == "shorter snippet":
                return [weak.model_copy(update={"snippet": "orchid care"})], EngineStatus(engine=name, ok=True, count=1)
            if late == "low rank":
                hits, status = _answer(name, 7, title="unrelated")
                hits[-1].title = "orchid care"
                return hits, status
            return [weak], EngineStatus(engine=name, ok=True, count=1)
        if name == "reddit":
            await finished.wait()
            return _answer(name, 0)
        hits, status = _answer(name, 8)
        if name == "google":
            hits.append(weak)
            status.count += 1
        return hits, status

    monkeypatch.setattr(search, "_run_engine", provider)
    reply, = run(search.search_many(rt, [Query(query="orchid care", lang="en", max_results=4)], deadline=20))
    assert finished.is_set(), reply.summary
    assert [h.title for h in reply.results] == ["orchid care"] * 4
    assert not any("brave" in h.engines for h in reply.results)
    assert [h.engines for h in reply._pool if h.url == weak.url] == [["google"]]


def test_the_fast_cut_checks_only_the_hits_that_came_after_it(monkeypatch):
    # every hit of the pool had to pass the check after the cut: good early hits showing one of two words left
    # it, and research's pool hung on timing (review 2026-12-17)
    rt = _rt("google", "duckduckgo", "brave")
    cut = _cut(monkeypatch)
    finished = asyncio.Event()

    def hits(name, weak):
        found = [Hit(title="orchid care", url=f"https://{name}.example.org/{i}") for i in range(8)]
        found += [Hit(title="phalaenopsis watering guide", url=f"https://{name}.example.net/{i}",
                      snippet="how often to water phalaenopsis") for i in range(weak)]
        return found, EngineStatus(engine=name, ok=True, count=len(found))

    async def provider(rt, name, query, *args):
        if name == "brave":
            await asyncio.wait_for(cut.wait(), 5)
            finished.set()
        if name == "reddit":
            await finished.wait()
            return [Hit(title="orchid photos", url="https://www.reddit.com/r/gardening/comments/abc123/photos/")], \
                EngineStatus(engine=name, ok=True, count=1)
        return hits(name, 2 if name == "brave" else 4)

    monkeypatch.setattr(search, "_run_engine", provider)
    reply, = run(search.search_many(rt, [Query(query="orchid care", lang="en")], deadline=20))
    pool = {h.url for h in reply._pool}
    assert cut.is_set() and all(s.ok for s in reply.engines)
    # the early hits stay as without the cut; of the late ones only those that pass the check join them
    assert {f"https://{n}.example.net/{i}" for n in ("google", "duckduckgo") for i in range(4)} <= pool
    assert {f"https://brave.example.org/{i}" for i in range(8)} <= pool
    assert not any("brave.example.net" in u or "reddit.com" in u for u in pool)
    assert len(reply.results) == rt.config.MAX_RESULTS and all(h.title == "orchid care" for h in reply.results)


def test_discussion_lane_answering_after_the_web_keeps_its_quota(monkeypatch):
    rt = _rt("google", "duckduckgo", "brave", grace=.02)

    async def provider(rt, name, *args):
        if name == "brave":
            await asyncio.Event().wait()
        if name == "reddit":
            await asyncio.sleep(.15)
            hits = [Hit(title="orchid care thread", url=f"https://www.reddit.com/r/orchids/comments/abc{i}/orchid_care/")
                    for i in range(3)]
            return hits, EngineStatus(engine=name, ok=True, count=3)
        return _answer(name, 8)

    monkeypatch.setattr(search, "_run_engine", provider)
    reply = run(search.search(rt, "orchid care", "en", discover=True, discuss=True))
    assert sum("reddit.com" in hit.url for hit in reply.results) == 3
    statuses = {s.engine: s for s in reply.engines}
    assert statuses["reddit"].ok
    assert not statuses["brave"].ok and "SEARCH_FAST_GRACE_S" in statuses["brave"].note


def test_a_slow_discussion_lane_holds_the_search_only_for_its_grace(monkeypatch):
    rt = _rt("google", "duckduckgo", grace=.02)
    rt.config.SEARCH_ENGINE_DEADLINE_S = 30
    monkeypatch.setattr(search, "LANE_GRACE_S", 1.0)

    async def provider(rt, name, *args):
        if name == "reddit":
            await asyncio.sleep(20)  # a hanging redlib
        return _answer(name, 8)

    async def timed():
        began = asyncio.get_running_loop().time()
        reply = await search.search(rt, "orchid care", "en", discover=True, discuss=True)
        return reply, asyncio.get_running_loop().time() - began

    monkeypatch.setattr(search, "_run_engine", provider)
    reply, took = run(timed())
    assert took < 5
    statuses = {s.engine: s for s in reply.engines}
    assert statuses["reddit"].note == ("still running: independent indexes filled this search "
                                       "(SEARCH_FAST_GRACE_S) and the discussion lane had 1s more")


def test_only_distinct_relevant_hits_from_two_hosts_count():
    enough = search._web_coverage(config(), {"google", "brave", "bing"}, "orchid care", 4)
    assert not enough(*_answer("google", 3))
    assert not enough(*_answer("brave", 6, title="unrelated"))
    assert not enough(*_answer("brave", 6, domain="google"))
    assert not enough(*_answer("bing", 0))
    assert enough(*_answer("bing", 1))


@pytest.mark.parametrize("reason", ["off topic", "too few", "malformed", "failed"])
def test_weak_answers_leave_time_for_a_better_provider(monkeypatch, reason):
    rt = _rt("google", "duckduckgo", "brave", grace=.001)

    async def provider(rt, name, *args):
        if name == "brave":
            await asyncio.sleep(.05)
            return _answer(name)
        if name == "google":
            return _answer(name, 2)
        hits, status = _answer(name)
        if reason == "off topic":
            return _answer(name, title="orchid photos")
        if reason == "too few":
            return _answer(name, 1)
        if reason == "malformed":
            for i, hit in enumerate(hits):
                hit.url = f"https:///missing-host/{i}"
        if reason == "failed":
            status.ok = False
        return hits, status

    monkeypatch.setattr(search, "_run_engine", provider)
    reply = run(search.search(rt, "orchid care", discover=True, max_results=4))
    assert next(s for s in reply.engines if s.engine == "brave").ok


def test_duplicates_and_redirects_do_not_fill_the_requested_count():
    enough = search._web_coverage(config(), {"google", "brave"}, "orchid care", 4)
    assert not enough(*_answer("google", 1))
    hits, status = _answer("brave", 3)
    hits[1].url = hits[0].url + "?utm_campaign=xyz"
    hits[2].url = "https://www.google.com/url?q=orchid"
    assert not enough(hits, status)
    assert not enough(*_answer("google", 2))
    assert enough(*_answer("google", 3))


def test_regional_hits_do_not_cut_off_every_global_engine():
    enough = search._web_coverage(config(), {"baidu", "so360", "google"}, "orchid care", 1)
    assert not enough(*_answer("baidu"))
    assert not enough(*_answer("so360"))
    assert enough(*_answer("google", 1))
