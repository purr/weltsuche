"""offline tests of the code and developer engines (github, npm, grepapp,
habr, velog, ...): each parser against a small answer captured live through
the engine's own request on 2026-11-28 and trimmed to the fields it reads
(tests/pages/<engine>/), or one written in the api's documented shape where
no anonymous answer could be had (codeberg's search answered http 429, and
github's code search needs a login). no network.
run: uv run --frozen pytest -q tests/test_engines_dev.py"""

import asyncio
import json
import time
from datetime import datetime, timezone

import pytest
from curl_cffi.requests.exceptions import Timeout

from tests.helpers import (PAGES, NullCache, OpenBreakers, QueueHttp, check_renamed_and_empty, config, json_resp,
                           resp, run)
from weltsuche import engines as engines_mod
from weltsuche import net
from weltsuche.engines import (
    codeberg,
    common,
    crates,
    csdn,
    github,
    github_code,
    gitlab,
    grepapp,
    habr,
    hackernews,
    juejin,
    npm,
    qiita,
    stackexchange,
    v2ex,
    velog,
    zenn,
)
from weltsuche.engines.common import HitsResult, NeedsLogin, ParseError, QueryError


def page(engine, name="search.json"):
    return (PAGES / engine / name).read_text(encoding="utf-8")


def answered(body):
    """an http double that answers its one request with `body` (json text, or
    a value to dump) at http 200."""
    return QueueHttp(json_resp(200, body if isinstance(body, str) else json.dumps(body)))


# -- npm ---------------------------------------------------------------------------------

def _pkg(name, score, weekly, released):
    return {"searchScore": score, "downloads": {"weekly": weekly}, "package": {"name": name, "date": released}}


def test_npm_ranks_by_use_and_age_not_text_alone():
    now = datetime(2026, 11, 24, tzinfo=timezone.utc)
    old = _pkg("socks5-http-client", 100.0, 2_000, "2018-03-01T00:00:00.000Z")
    axios = _pkg("axios", 100.0, 146_000_000, "2026-09-01T00:00:00.000Z")
    assert [f["package"]["name"] for f in npm.rank([old, axios], now)] == ["axios", "socks5-http-client"]
    with pytest.raises(ParseError, match="searchScore"):
        npm.rank([{"package": {"name": "x"}}], now)
    with pytest.raises(ParseError, match="iso 8601"):
        npm.rank([_pkg("x", 1.0, 5, "last tuesday")], now)


def test_npm_cuts_a_long_query_to_whole_words_within_64_chars():
    long = "python package tor executable included pip install no separate download"
    assert npm.fitted(long) == "python package tor executable included pip install no separate"
    assert npm.fitted("http client") == "http client"
    assert npm.fitted("x" * 70) == "x" * 64


def test_npm_reads_a_date_without_offset_as_utc():
    now = datetime(2026, 11, 24, tzinfo=timezone.utc)
    stale = _pkg("stale", 100.0, 1_000, "2016-01-01")
    fresh = _pkg("fresh", 95.0, 1_000, "2026-11-01T00:00:00")
    assert [f["package"]["name"] for f in npm.rank([stale, fresh], now)] == ["fresh", "stale"]


def test_npm_search_reads_the_registrys_answer_best_used_first():
    # npm's own order put @digitalbazaar/http-client and socks5-http-client
    # (last release 2018) before axios and gaxios
    http = answered(page("npm"))
    assert run(npm.search(http, "http client", "en", "us", 3)) == [
        {"title": "@actions/http-client", "url": "https://www.npmjs.com/package/@actions/http-client",
         "snippet": "Actions Http Client · v4.0.1 · 24,509,623 downloads a week · 2026-04-21"},
        {"title": "axios", "url": "https://www.npmjs.com/package/axios",
         "snippet": "Promise based HTTP client for the browser and node.js · v1.21.1 · 141,631,234 downloads a week"
                    " · 2026-11-09"},
        {"title": "gaxios", "url": "https://www.npmjs.com/package/gaxios",
         "snippet": "A simple common HTTP client specifically for Google APIs and services. · v8.3.3 · 158,002,806"
                    " downloads a week · 2026-11-13"},
    ]
    assert http.sent == [("https://registry.npmjs.org/-/v1/search", {"text": "http client", "size": 50})]


# -- crates.io ---------------------------------------------------------------------------
# its two lists of a query, captured live 2026-11-29 with the engine's 20 a page:
# "async runtime" by relevance (search.json) and by downloads (downloads.json),
# "web framework", "rust http client", "serde" and "vger" the same (web_*,
# rust_http_*, serde_* and vger_*.json; vger has 8 crates in all)

class CratesHttp:
    """crates.io's api: each of its two lists answered by its sort, with a
    json text or value at http 200, a response, or an exception raised in
    its place; `sent` records each request's engine, url, params and gap."""

    def __init__(self, relevance, downloads):
        self.answers = {"relevance": relevance, "recent-downloads": downloads}
        self.sent = []

    async def request(self, name, method, url, **kw):
        self.sent.append((name, url, kw["params"], kw.get("gap")))
        answer = self.answers[kw["params"]["sort"]]
        if isinstance(answer, Exception):
            raise answer
        if isinstance(answer, (str, dict)):
            return json_resp(200, answer if isinstance(answer, str) else json.dumps(answer))
        return answer


def _async_runtime(relevance=None, downloads=None):
    return CratesHttp(page("crates") if relevance is None else relevance,
                      page("crates", "downloads.json") if downloads is None else downloads)


def _titles(hits):
    return [h["title"] for h in hits]


def test_crates_asks_for_both_lists_a_second_apart():
    http = _async_runtime()
    run(crates.search(http, "async runtime", "en", "us", 10))
    run(crates.search(http, "async runtime", "en", "us", 150))
    # crates.io's data access policy: one request a second; 100 is its most a page
    assert sorted(http.sent, key=lambda s: (s[2]["per_page"], s[2]["sort"])) == [
        ("crates", "https://crates.io/api/v1/crates", {"q": "async runtime", "per_page": p, "sort": s}, 1.0)
        for p in (20, 100) for s in ("recent-downloads", "relevance")]


def test_crates_puts_the_crates_people_use_first():
    # crates.io's relevance order began with pyo3-async-runtimes, its macros
    # and azure_core, and tokio was not among its first fifty
    hits = run(crates.search(_async_runtime(), "async runtime", "en", "us", 6))
    assert _titles(hits) == ["tokio", "sqlx", "aws-smithy-async", "deadpool-runtime", "zbus", "azure_core"]
    # both lists answered: no note
    assert not getattr(hits, "note", "")
    assert hits[0] == {
        "title": "tokio", "url": "https://crates.io/crates/tokio",
        "snippet": "An event-driven, non-blocking I/O platform for writing asynchronous I/O backed applications. · v1.54.1"
                   " · 334,982,612 downloads in 90 days · 2026-10-21"}
    # the default version, not max_version's beta
    assert hits[5]["snippet"] == ("Rust wrappers around Microsoft Azure REST APIs - Core crate · v1.1.0 · 11,010,179"
                                  " downloads in 90 days · 2026-11-06")


def test_crates_takes_a_downloads_list_crate_that_names_the_query():
    names = _titles(run(crates.search(_async_runtime(), "async runtime", "en", "us", 30)))
    # tokio names "async" alone, with more than twice the downloads of sqlx, the
    # relevance list's most used; aws-smithy-async names both words
    assert {"tokio", "aws-smithy-async"} <= set(names)
    # no word of the query (mio, rustls, tower), or one word and fewer
    # downloads than twice sqlx's (deadpool, "Dead simple async pool")
    assert not {"mio", "rustls", "tower", "deadpool"} & set(names)
    # a query without a word of three letters to check takes the relevance list alone
    assert set(_titles(run(crates.search(_async_runtime(), "io", "en", "us", 30)))) == {
        c["name"] for c in json.loads(page("crates"))["crates"]}


def test_crates_keeps_the_frameworks_of_web_framework_and_puts_parts_last():
    http = CratesHttp(page("crates", "web_relevance.json"), page("crates", "web_downloads.json"))
    # wry, axum-server and egui name one word with less than twice actix-web's
    # downloads: with them in, salvo was not among the first five
    assert _titles(run(crates.search(http, "web framework", "en", "us", 25))) == [
        "actix-web", "objc2-web-kit", "rouille", "rocket", "salvo", "poem", "askama_web", "problem_details", "gotham",
        "helmet-core", "silent", "gotcha", "cot", "ohkami", "cot_core",
        # named after a crate of the list, their description naming it or repeating its
        "rocket_codegen", "salvo_core", "salvo_extra", "salvo_macros", "ohkami_macros", "ohkami_lib"]


def test_crates_checks_no_word_that_every_crate_may_say():
    http = CratesHttp(page("crates", "rust_http_relevance.json"), page("crates", "rust_http_downloads.json"))
    names = _titles(run(crates.search(http, "rust http client", "en", "us", 30)))
    assert names[:6] == ["reqwest", "tower", "hyper-rustls", "h2", "ureq", "aws-smithy-http"]
    # they name "rust" alone, with more than twice the downloads of azure_core,
    # the relevance list's most used: rustls was first with "rust" checked
    assert not {"rustls", "rmcp"} & set(names)


def test_crates_puts_the_crate_the_query_names_first_however_little_used():
    # serde_json has more downloads than serde; vger has 666 in 90 days, its
    # fork floem-vger 14,800. no download count tells such a crate from a word
    # like "logging" (942) or "grpc" (22,932), and putting those first cost no
    # labelled crate a place in the first five or ten (2026-11-29)
    serde = CratesHttp(page("crates", "serde_relevance.json"), page("crates", "serde_downloads.json"))
    assert _titles(run(crates.search(serde, "serde", "en", "us", 3))) == ["serde", "serde_json", "serde_derive"]
    vger = CratesHttp(page("crates", "vger_relevance.json"), page("crates", "vger_downloads.json"))
    assert _titles(run(crates.search(vger, "vger", "en", "us", 10))) == [
        "vger", "floem-vger", "floem_vger_renderer", "zgui", "rui", "floem-picker", "pacchetto", "floem-vger-rs"]


def test_crates_one_list_failing_leaves_the_others_hits_with_a_note():
    hits = run(crates.search(_async_runtime(downloads=json_resp(503, "{}")), "async runtime", "en", "us", 3))
    assert _titles(hits) == ["sqlx", "deadpool-runtime", "zbus"]
    assert isinstance(hits, HitsResult)
    assert hits.note == ("crates.io's recent-downloads list failed (Unavailable: http 503 from "
                         "https://e.example/): the hits come from its relevance list alone")
    # without the relevance list, a downloads-list crate that names one word of the query is in
    hits = run(crates.search(_async_runtime(relevance=Timeout("timed out")), "async runtime", "en", "us", 3))
    assert _titles(hits) == ["tokio", "sqlx", "deadpool"]
    assert isinstance(hits, HitsResult)
    assert hits.note == ("crates.io's relevance list failed (Timeout: timed out): the hits come from its "
                         "recent-downloads list alone")
    # both failing, or one beside an empty answer, is the engine's failure, not "no results"
    with pytest.raises(net.RateLimited, match="http 429"):
        run(crates.search(_async_runtime(json_resp(429, "{}"), json_resp(503, "{}")), "async runtime", "en", "us", 3))
    empty = {"crates": [], "meta": {"total": 0, "next_page": None, "prev_page": None}}
    with pytest.raises(net.Unavailable, match="http 503"):
        run(crates.search(_async_runtime(json_resp(503, "{}"), empty), "async runtime", "en", "us", 3))
    # a weltsuche bug is no list failing
    with pytest.raises(RuntimeError, match="a bug"):
        run(crates.search(_async_runtime(downloads=RuntimeError("a bug")), "async runtime", "en", "us", 3))


def test_crates_rate_limit_or_wall_on_one_list_rests_the_engine():
    # crates.io asks for one request a second: a 429 or a wall on either list goes to engines.run, which rests
    # the engine; swallowed beside the other list's hits, every next search sent both requests again (review 2026-11-29)
    with pytest.raises(net.RateLimited, match="http 429"):
        run(crates.search(_async_runtime(downloads=json_resp(429, "{}")), "async runtime", "en", "us", 3))
    with pytest.raises(net.RateLimited, match="http 429"):
        run(crates.search(_async_runtime(relevance=json_resp(429, "{}")), "async runtime", "en", "us", 3))


def test_crates_list_under_another_key_is_drift_and_an_empty_one_no_results():
    renamed = {"results": [{"name": "tokio"}], "meta": {"total": 1}}
    empty = {"crates": [], "meta": {"total": 0, "next_page": None, "prev_page": None}}
    with pytest.raises(ParseError, match="another shape than its api documents"):
        run(crates.search(CratesHttp(renamed, renamed), "x", "de", None, 5))
    assert run(crates.search(CratesHttp(empty, empty), "x", "de", None, 5)) == []
    # one list drifting leaves the other's
    hits = run(crates.search(_async_runtime(downloads=renamed), "async runtime", "en", "us", 1))
    assert _titles(hits) == ["sqlx"]
    assert isinstance(hits, HitsResult)
    assert hits.note.startswith("crates.io's recent-downloads list failed (ParseError: the answer has "
                                "another shape than its api documents")


def test_crates_entry_without_its_name_is_left_out_and_alone_it_is_drift():
    # each was a hit that linked crates/None
    nameless = {"crates": [{"id": "tokio", "description": "x"}], "meta": {"total": 1}}
    with pytest.raises(ParseError, match="another shape than its api documents"):
        run(crates.search(CratesHttp(nameless, nameless), "x", "en", None, 5))
    whole = json.loads(page("crates"))
    whole["crates"] = nameless["crates"] + whole["crates"][:1]
    assert _titles(run(crates.search(CratesHttp(whole, whole), "x", "en", None, 5))) == ["pyo3-async-runtimes"]


# -- github, github code search, gitlab, codeberg ----------------------------------------

class GithubHttp(QueueHttp):
    """QueueHttp with the config github.api reads GITHUB_AUTH from ("none":
    no gh login is read), recording the headers each request carried."""

    def __init__(self, *answers, signed_in=False):
        super().__init__(*answers)
        self.config = config(GITHUB_AUTH="gh" if signed_in else "none")
        self.headers = []

    async def request(self, name, method, url, **kw):
        self.headers.append(kw.get("extra_headers") or {})
        return await super().request(name, method, url, **kw)


def test_github_reads_its_repository_search_anonymously(monkeypatch):
    monkeypatch.setattr(github, "_token", {})
    http = GithubHttp(json_resp(200, page("github")))
    assert run(github.search(http, "tiling window manager", "en", "us", 3)) == [
        {"title": "i3/i3", "url": "https://github.com/i3/i3",
         "snippet": "A tiling window manager for X11 · ★10,629 · C · topics: bsd, i3, i3wm, linux, tiling,"
                    " tiling-window-manager, x11 · pushed 2026-11-01"},
        {"title": "LGUG2Z/komorebi", "url": "https://github.com/LGUG2Z/komorebi",
         "snippet": "A tiling window manager for Windows 🍉 · ★15,426 · Rust · topics: autohotkey, palestine, rust,"
                    " status-bar, tiling-window-manager, whkd, windows · pushed 2026-11-15"},
        {"title": "fuhsjr00/bug.n", "url": "https://github.com/fuhsjr00/bug.n",
         "snippet": "Tiling Window Manager for Windows · ★3,432 · AutoHotkey · pushed 2023-01-05"},
    ]
    assert http.sent == [("https://api.github.com/search/repositories", {"q": "tiling window manager", "per_page": 3})]
    assert "Authorization" not in http.headers[0]
    # what github answered a query without a match (seen 2026-11-28), then
    # the list under another key: no results, then drift
    empty = GithubHttp(json_resp(200, '{"total_count": 0, "incomplete_results": false, "items": []}'))
    assert run(github.search(empty, "x", "en", "us", 3)) == []
    with pytest.raises(ParseError, match="another shape than its api documents"):
        run(github.search(GithubHttp(json_resp(200, '{"total_count": 1, "repositories": [{}]}')), "x", "en", "us", 3))


# github's code search answers no anonymous client (it needs a login), so this
# answer is written in its documented shape: docs.github.com, rest/search,
# "search code" with the text-match media type (read 2026-11-28)
_CODE_SEARCH = {"total_count": 1, "incomplete_results": False, "items": [{
    "name": "classes.js", "path": "src/attributes/classes.js",
    "html_url": "https://github.com/jquery/jquery/blob/825ac3773694e0cd23ee74895fd5aeb535b27da4/"
                "src/attributes/classes.js",
    "repository": {"full_name": "jquery/jquery"},
    "text_matches": [{"fragment": "jQuery.fn.extend( {\n\taddClass: function( value ) {"},
                     {"fragment": "\t\treturn this.addClass( value );"},
                     {"fragment": "a third fragment is left out"}]}]}


def test_github_code_needs_a_login_and_reads_the_text_matches(monkeypatch):
    monkeypatch.setattr(github, "_token", {})
    anonymous = GithubHttp()
    with pytest.raises(NeedsLogin):
        run(github_code.search(anonymous, "addClass repo:jquery/jquery", "en", "us", 5))
    assert anonymous.sent == []
    # signed in with a placeholder that only this double ever sees
    monkeypatch.setattr(github, "_token", {"value": "placeholder", "at": time.monotonic()})
    http = GithubHttp(json_resp(200, json.dumps(_CODE_SEARCH)), signed_in=True)
    assert run(github_code.search(http, "addClass repo:jquery/jquery", "en", "us", 5)) == [
        {"title": "jquery/jquery: src/attributes/classes.js",
         "url": "https://github.com/jquery/jquery/blob/825ac3773694e0cd23ee74895fd5aeb535b27da4/src/attributes/"
                "classes.js",
         "snippet": "jQuery.fn.extend( { addClass: function( value ) { … return this.addClass( value );"}]
    assert http.headers[0]["Accept"] == "application/vnd.github.text-match+json"
    empty = GithubHttp(json_resp(200, '{"total_count": 0, "incomplete_results": false, "items": []}'), signed_in=True)
    assert run(github_code.search(empty, "x", "en", "us", 5)) == []
    with pytest.raises(ParseError, match="another shape than its api documents"):
        invalid = GithubHttp(json_resp(200, '{"total_count": 1, "results": [{}]}'), signed_in=True)
        run(github_code.search(invalid, "x", "en", "us", 5))


def test_a_late_401_cannot_forget_the_next_login(monkeypatch):
    monkeypatch.setattr(github, "_token", {"value": "fixture-b"})
    github.reject("fixture-a")
    assert github._token["value"] == "fixture-b"
    github.reject("fixture-b")
    assert not github._token


def test_a_rejected_login_rests_no_engine_and_the_next_search_reads_gh_again(monkeypatch):
    # as net.Blocked a stale login's 401 rested the shared github engine for an hour, for the next
    # login and anonymous searches too (review 2026-12-17)
    async def login():
        return "fixture-b"

    monkeypatch.setattr(github, "_token", {"value": "fixture-a", "at": time.monotonic()})
    monkeypatch.setattr(github, "read_gh_token", login)
    http = GithubHttp(json_resp(401, '{"message": "Bad credentials"}'), json_resp(200, page("github")),
                      signed_in=True)
    breakers = OpenBreakers()
    hits, status = run(engines_mod.run("github", http, breakers, NullCache(), http.config, "tiling", "en", "us", 3))
    assert not hits and not status.ok and "http 401" in status.note
    assert breakers.opened == [] and not github._token
    hits, status = run(engines_mod.run("github", http, breakers, NullCache(), http.config, "tiling", "en", "us", 3))
    assert status.ok and len(hits) == 3 and breakers.opened == []
    assert [h["Authorization"] for h in http.headers] == ["Bearer fixture-a", "Bearer fixture-b"]

def test_github_cache_scope_names_the_login_without_holding_it():
    # "member-v1" for every login: after a gh account switch the cache served the previous account's answers
    assert github.cache_scope("placeholder-a") == "member-v2-d76428f6be8afb32"
    assert github.cache_scope("placeholder-b") == "member-v2-6592ac9c937d10be"
    assert github.cache_scope("placeholder-a") == github.cache_scope("placeholder-a")
    assert github.cache_scope("") == "public-v2"
    assert "placeholder" not in github.cache_scope("placeholder-a") + github.cache_scope("placeholder-b")


def test_gitlab_reads_its_project_list():
    assert run(gitlab.search(answered(page("gitlab")), "fdroid", "en", "us", 3)) == [
        {"title": "fdroid/fdroidclient", "url": "https://gitlab.com/fdroid/fdroidclient",
         "snippet": "Android client application · ★2701 · topics: android, app store, fdroid, repository"
                    " · active 2026-11-28"},
        # the description's line break goes when clean_hits folds the blank space
        {"title": "fdroid/fdroiddata", "url": "https://gitlab.com/fdroid/fdroiddata",
         "snippet": "Data for the main F-Droid repository at https://f-droid.org\r\n · ★1270 · topics: android, apps,"
                    " fdroid · active 2026-11-28"},
        {"title": "fdroid/fdroidserver", "url": "https://gitlab.com/fdroid/fdroidserver",
         "snippet": "Tools for managing builds, indexes, updates, and deployments for F-Droid repositories. · ★448"
                    " · topics: android, apk, fdroid, python · active 2026-11-26"},
    ]
    # what gitlab answered a query without a match (seen 2026-11-28), and an
    # object where its list belongs
    assert run(gitlab.search(answered("[]"), "x", "en", "us", 3)) == []
    with pytest.raises(ParseError, match="json dict, not the list"):
        run(gitlab.search(answered({"projects": []}), "x", "en", "us", 3))


# codeberg's repository search answered http 429 to each of four tries over
# 40 minutes on 2026-11-28 ("Search and filtering is seeing a high influx of
# requests ...", text/plain), so this answer is written in the api's
# documented shape (codeberg.org/swagger.v1.json: SearchResults, Repository)
_CODEBERG = {"ok": True, "data": [
    {"full_name": "alice/static-site", "html_url": "https://codeberg.org/alice/static-site",
     "description": "a static site generator", "stars_count": 42, "language": "Go",
     "updated_at": "2026-11-20T10:00:00Z"},
    {"full_name": "alice/notes", "html_url": "https://codeberg.org/alice/notes", "description": "", "stars_count": 0,
     "language": "", "updated_at": "2026-01-02T03:04:05Z"}]}


def test_codeberg_reads_its_repository_search():
    http = answered(_CODEBERG)
    assert run(codeberg.search(http, "static site generator", "en", "us", 5)) == [
        {"title": "alice/static-site", "url": "https://codeberg.org/alice/static-site",
         "snippet": "a static site generator · ★42 · Go · updated 2026-11-20"},
        {"title": "alice/notes", "url": "https://codeberg.org/alice/notes", "snippet": "★0 · updated 2026-01-02"}]
    assert http.sent[0][1] == {"q": "static site generator", "limit": 5, "includeDesc": "true", "sort": "stars",
                               "order": "desc"}



def test_codeberg_goes_to_its_web_search_when_the_api_is_turned_away():
    # its api answered every search http 429 under load while the client's
    # own quota stood at 1998 of 2000; /explore/repos answered (2026-11-30)
    turned_away = json_resp(429, json.dumps({"message": "Search and filtering is seeing a high influx of requests"}))
    page = resp(200, (PAGES / "codeberg" / "explore.html").read_text(encoding="utf-8"),
                "https://codeberg.org/explore/repos?q=forgejo+runner&sort=moststars")
    http = QueueHttp(turned_away, page)
    hits = run(codeberg.search(http, "forgejo runner", "en", "us", 2))
    assert hits == [
        {"title": "Sagittarius/forgejo-runner-config", "url": "https://codeberg.org/Sagittarius/forgejo-runner-config",
         "snippet": "A general-purpose and cross-build docker environment for my instance of Forgejo Runners · ★0 · "
                    "Makefile · updated 2026-11-28"},
        {"title": "yorickpeterse/base-images", "url": "https://codeberg.org/yorickpeterse/base-images",
         "snippet": "Personal CI images for Forgejo runners · ★0 · Dockerfile · updated 2026-11-19"}]
    assert http.sent[1] == ("https://codeberg.org/explore/repos?q=forgejo+runner&sort=moststars", None)


def test_codeberg_server_errors_are_not_sent_to_the_web_search():
    with pytest.raises(net.Unavailable):
        run(codeberg.search(QueueHttp(json_resp(502, "{}")), "x", "en", "us", 5))

# -- hacker news and stack overflow ------------------------------------------------------

def test_hackernews_links_the_discussion_and_names_the_story():
    http = answered(page("hackernews"))
    assert run(hackernews.search(http, "rust async runtime", "en", "us", 3)) == [
        {"title": "The State of Async Rust: Runtimes", "url": "https://news.ycombinator.com/item?id=37639896",
         "snippet": "258 points · 198 comments · 2023-09-25 · links to https://corrode.dev/blog/async/"},
        {"title": "Monoio – A thread-per-core Rust async runtime with io_uring",
         "url": "https://news.ycombinator.com/item?id=29493340",
         "snippet": "158 points · 81 comments · 2021-12-09 · links to https://github.com/bytedance/monoio"},
        {"title": "The State of Async Rust: Runtimes", "url": "https://news.ycombinator.com/item?id=37614723",
         "snippet": "5 points · 0 comments · 2023-09-22 · links to https://corrode.dev/blog/async/"},
    ]
    assert http.sent[0][1] == {"query": "rust async runtime", "tags": "story", "hitsPerPage": 3}


def test_stackexchange_reads_the_excerpts_without_their_highlights():
    answer = json.loads(page("stackexchange"))
    # an answer that matched, in the api's documented shape (search/excerpts)
    answer["items"].append({"item_type": "answer", "question_id": 54987361, "is_accepted": True, "score": 12,
                            "title": "Python asyncio: handling exceptions in gather() - documentation unclear?",
                            "excerpt": "pass <span class=\"highlight\">return_exceptions</span>=True &hellip; "})
    http = answered(answer)
    first, second, third, fourth = run(stackexchange.search(http, "asyncio gather exceptions", "en", "us", 5))
    assert first == {
        "title": "Asyncio exception handling, possible to not gather exceptions?",
        "url": "https://stackoverflow.com/questions/51746930",
        "snippet": "I have some code, which makes some API calls with asyncio and aiohttp. … Is it possible to no"
                   " gather the returned exceptions, so it returns only the results which worked? Or do I need to"
                   " clean up the  · the question matched, score 0 · 0 answers · tags: python, list, web-scraping,"
                   " exception, python-asyncio"}
    # the excerpt cut at 200 characters
    assert third["snippet"] == (
        "exception when return_exceptions is False, all other awaitable are cancelled (or to be more precise, in"
        " case the terminology is not clear to me, the other awaitables do not finish their job): import a · the"
        " question matched, score 53 · 2 answers · tags: python, python-3.x")
    assert second["url"] == "https://stackoverflow.com/questions/65579733"
    assert fourth == {"title": "Python asyncio: handling exceptions in gather() - documentation unclear?",
                      "url": "https://stackoverflow.com/questions/54987361",
                      "snippet": "pass return_exceptions=True … · an answer matched, score 12 · accepted"}
    assert http.sent[0][1] == {"q": "asyncio gather exceptions", "site": "stackoverflow", "order": "desc",
                               "sort": "relevance", "pagesize": 5}


# -- csdn, juejin, v2ex ------------------------------------------------------------------

def test_csdn_drops_the_highlights_and_the_tracking_parameters():
    assert run(csdn.search(answered(page("csdn")), "python 异步", "zh", "cn", 2)) == [
        {"title": "Python爬虫之异步爬虫", "url": "https://blog.csdn.net/lerp020321/article/details/137212658",
         "snippet": "本文围绕Python异步爬虫展开，先介绍协程基本原理，包括阻塞、非阻塞、同步、异步等概念，以及协程用法和实现。接着讲解"
                    "aiohttp库的使用，如基本实例、URL参数设置、请求类型等。最后通过实战案例，展示如何用aiohttp异步爬取网站数据，包括"
                    "列表页和详情页。 · 1893 views · 恐龙让Lee"},
        {"title": "python异步处理请求_Python 异步请求",
         "url": "https://blog.csdn.net/weixin_32972053/article/details/112992562",
         "snippet": "这篇博客介绍了Python中使用requests进行同步下载漫画图片的阻塞方式，然后通过asyncio和aiohttp实现异步下载，接着"
                    "比较了线程方式的异步请求和使用concurrent.futures的线程池下载，实验结果显示线程方式异步下载速度最快。 · 2008"
                    " views · 鹏程写作学院"},
    ]


def test_juejin_reads_its_articles_and_skips_the_other_kinds():
    answer = json.loads(page("juejin"))
    # an entry without article_info, as a tag or a user shares the list
    answer["data"].insert(1, {"result_model": {"user_name": "alice"}})
    assert run(juejin.search(answered(answer), "vue3 组合式", "zh", "cn", 5)) == [
        {"title": "Vue3真的不需要用pinia！！！", "url": "https://juejin.cn/post/7411328136740847654",
         "snippet": "作为vue3的用户，如果想进一步精简代码，可以使用组合式函数的写法代替pinia，减少一个依赖库的使用。 · 49871 views"
                    " · 315 likes · by 自在的小李子"},
        {"title": "Vue3必学技巧-自定义Hooks-让写Vue3更畅快", "url": "https://juejin.cn/post/7083401842733875208",
         "snippet": "自定义Hooks让写Vue3更畅快！ 为什么Vue3要用自定义Hook？Composition Api究竟好在哪？ · 124893 views"
                    " · 1106 likes · by 我要充满正能量"},
        {"title": "2022年我的面试万字总结（Vue3+TS）", "url": "https://juejin.cn/post/7160962909332307981",
         "snippet": "又到了金九银十季，最近我也是奔波于各种面试。我自己总结整理了很多方向的前端面试题。借着国庆这个假期，也把这些题目"
                    "总结分享给大家，也祝正在面试的朋友们能够拿到满意的offer。 · 63209 views · 870 likes · by 逍丶"},
    ]
    # juejin reports a failure at http 200
    with pytest.raises(QueryError, match="juejin: something failed"):
        run(juejin.search(answered({"err_no": 2, "err_msg": "something failed", "data": None}), "x", "zh", "cn", 5))


def test_v2ex_reads_sov2ex_topics():
    first, second, third = run(v2ex.search(answered(page("v2ex")), "独立开发", "zh", "cn", 3))
    assert first == {
        "title": "4 月底申请离职， 5 月底交接完，然后独立开发", "url": "https://www.v2ex.com/t/670837",
        "snippet": "2015 年夏天成为程序员，前前后后在 3 家公司呆过，目前在的这家是呆的时间最长的，有 2 年 7 个月。 4 月底的时候申请了"
                   "离职，要正常做交接，5 月底放人。离职后不打算给自己放假，而是直接转型做独立开发。 做后端的，主要用的语言是 PHP，Go 只能"
                   "说是熟悉，在家独立开发以后，可能会拓展学习一下自己的前端和设计。 主要还是会做 web 服务为主的项目（网站，小程序），当然"
                   "这次我也想明白了， · 173 replies · 2020-05-12"}
    assert second == {
        "title": "独立开发者互帮互助群有没有？", "url": "https://www.v2ex.com/t/664586",
        "snippet": "小弟不幸做了 6 年 iOS 开发工作，OC Swift 都有成熟项目经验。 更不幸的是去年最后一个季度开始做弱电，网络设备方向创业，"
                   "创业至今又遇上疫情。 真乃悲惨世界了。 为求糊口，小弟准备开始边独立开发边找工作。 跪求大佬有没有独立开发者社区，"
                   "或互助群。求进群 · 13 replies · 2020-04-21"}
    assert (third["title"], third["url"]) == ("独立开发挑战", "https://www.v2ex.com/t/677514")
    # the topic's markdown source without its marks: "## 一、前言", "**timqian**"
    assert third["snippet"].startswith("一、前言 步入 2020 年 6 月 1 日星期一，我正式开始了独立开发工作。为了能够顺利的完成最初设想的"
                                       "独立开发任务，我参考了前辈timqian、Toby，并针对我的能力")
    assert third["snippet"].endswith("的目的是可以在选型和深入优化间做平衡，并掌握整个产 · 30 replies · 2020-06-01")


def test_v2ex_takes_the_marks_out_of_a_topics_markdown():
    # two topics as sov2ex answered "python 代码 教程" (2026-11-28): an image with
    # its address blanked, headings, bold links written "[text]( url)", list items
    first, second = run(v2ex.search(answered(page("v2ex", "markdown.json")), "python 代码 教程", "zh", "cn", 2))
    assert first["snippet"] == ("0) 先唠叨几句 学习 Python 有几周了，也写了 2 个小项目来解决自己的实际需求。简单记录一下，供自己备忘，"
                                "也供后来者参考。 0.0) 我为什么选择 Python 我之前使用 Swift + Vapor 开发了 iPic (图床工具) 的后端"
                                "服务，遇到很多问题： 主要还是 Swift 在 Ubuntu 下并不成熟，甚至很多关键性、基础性的库，都是 TBD ； "
                                "以及，基于 Swift + U · 42 replies · 2017-06-12")
    assert second["snippet"] == ("elasticsearch 配置中文教程 写了一篇 elasticsearch 配置的教程给初学者。Elasticsearch 的配置选项繁多，"
                                 "这篇文章里总结了一下刚刚开始设置的时候需要配置的基本选项和它们的含义。 如果你觉得有帮助请收藏和分享"
                                 "让更多人看到呀 正文点这里 => elasticsearch.yml 配置中文教程 · 79 replies · 2020-07-11")


@pytest.mark.parametrize("source, text", [
    # code keeps what markdown would show of it: snake_case, dunders, powers, a fence's code
    ("call `easy_install` or __init__ with 2**10", "call easy_install or __init__ with 2**10"),
    ("```python\r\nprint(a * b)\r\n```\r\ndone", "print(a * b) done"),
    ("> quoted *word* and ~~gone~~ text\r\n---\r\n* item", "quoted word and gone text item"),
])
def test_v2ex_markdown_marks_leave_code_and_arithmetic(source, text):
    assert v2ex.unmarked(source) == text


@pytest.mark.parametrize("hostile", ["*a " * 8000, "**a " * 8000, "~~a " * 8000, "[a](" * 8000, "- " * 8000 + "x"])
def test_v2ex_markdown_marks_take_linear_time(hostile):
    # an emphasis without its closing mark scanned to the line's end from
    # every mark: "*a " 8,000 times took 16 s (measured 2026-11-28)
    start = time.monotonic()
    v2ex.unmarked(hostile)
    assert time.monotonic() - start < 1.0


# -- qiita and zenn ----------------------------------------------------------------------

def test_qiita_reads_the_results_its_search_page_carries():
    http = QueueHttp(resp(200, page("qiita", "search.html"), "https://qiita.com/search?q=Python"))
    assert run(qiita.search(http, "Python 非同期", "ja", "jp", 5)) == [
        {"title": "Pythonで非同期処理", "url": "https://qiita.com/wooooo/items/cc18cc65ccb4d4cde34c",
         "snippet": "処理をゴリゴリ書いていましたが 今はPythonで同期処理ばかりで、Pythonで非同期処理が作成できないか調べてみました"
                    " · 2 likes · 2023-07-30 · tags: Python, 非同期処理, asyncio"},
        {"title": "非同期 IO について", "url": "https://qiita.com/legokichi/items/1f3b1bd51e206ffdd2a6",
         "snippet": ": Swift, Flux, asyncio(Python3.4) C10K まとめ 10000 コネクションさばきたい 非同期や並列アーキテクチャが模索さ ..."
                    " · 154 likes · 2018-03-02 · tags: 怪文書, JavaScript, Node.js, Go"},
        {"title": "非同期処理ってなんだろう", "url": "https://qiita.com/3890/items/cbc740f7205617ab1ce6",
         "snippet": "はじめに Pythonで個人開発を行なっているのだが特に理解もせずにasyncioを使っていたため、非同期処理とはなんなのだろう"
                    "と思い調べてみました。 同期処理、 · 0 likes · 2026-04-26 · tags: 非同期処理, メモ, 備忘録, Python"},
    ]
    assert http.sent == [("https://qiita.com/search", {"q": "Python 非同期", "sort": "rel"})]


def test_qiita_empty_page_is_no_results_and_a_changed_one_is_drift():
    # what qiita answered a query without a match (seen 2026-11-28)
    assert qiita.parse(page("qiita", "empty.html")) == []
    found = page("qiita", "search.html")
    for changed in (
        "<html><body>" + "<p>a new layout</p>" * 2000 + "</body></html>",  # a full page without the payload
        found.replace('"searchResult"', '"results"'),                       # the list under another key
        found.replace('"uuid"', '"id"'),                                     # hits without their address
        page("qiita", "empty.html").replace('"items":[]', '"items":["x"]'),  # an item of another shape
        found.replace('{"tag":', "[" * 100_000 + '{"tag":'),                 # nesting past json's depth
    ):
        with pytest.raises(ParseError):
            qiita.parse(changed)


def test_zenn_reads_its_article_search():
    assert run(zenn.search(answered(page("zenn")), "Rust 非同期", "ja", "jp", 2)) == [
        {"title": "RustのTokioで非同期とグリーンスレッドを理解する", "url": "https://zenn.dev/tfutada/articles/5e87d6e7131e8e",
         "snippet": "267 likes · 2022-12-12 · by tfutada"},
        {"title": "Rustの非同期を浅く整理する", "url": "https://zenn.dev/belle/articles/3f3b4fff25c5e9",
         "snippet": "55 likes · 2022-05-09 · by belle"},
    ]


# -- drift across the api engines --------------------------------------------------------

# an answer whose result list went under another key, and the answer each api
# gave a query without a match (seen 2026-11-28; codeberg's, which answered
# http 429, as gitea's search handler writes it: data is always a list): the
# first is drift, the second no results. read as .get(key) or [], both were
# no results. crates asks two lists a search, so its own tests above check it
_RENAMED_AND_EMPTY = [
    (codeberg, {"ok": True, "repos": [{"full_name": "alice/notes"}]}, {"ok": True, "data": []}),
    (csdn, {"total": 1, "result_list": [{"title": "x"}]},
     {"total": 0, "ad_list": [], "result_vos": [], "total_page": 0.0}),
    (hackernews, {"results": [{"objectID": "1"}], "nbHits": 1},
     {"hits": [], "hitsPerPage": 3, "nbHits": 0, "nbPages": 0, "page": 0}),
    (juejin, {"err_no": 0, "err_msg": "success", "list": [{"result_model": {}}]},
     {"err_no": 0, "err_msg": "success", "data": [], "count": 0, "has_more": False}),
    (npm, {"packages": [{"searchScore": 1.0, "package": {"name": "x"}}], "total": 1}, {"objects": [], "total": 0}),
    (stackexchange, {"questions": [{"question_id": 1}], "has_more": False}, {"items": [], "has_more": False}),
    (v2ex, {"took": 3, "total": 1, "results": [{"_source": {"id": 1}}]},
     {"took": 35, "total": 0, "hits": [], "timed_out": False}),
    (zenn, {"posts": [{"path": "/alice/articles/1"}]}, {"articles": [], "next_page": None}),
]


@pytest.mark.parametrize("mod,renamed,empty", _RENAMED_AND_EMPTY, ids=[m.NAME for m, _, _ in _RENAMED_AND_EMPTY])
def test_a_result_list_under_another_key_is_drift_not_no_results(mod, renamed, empty):
    check_renamed_and_empty(mod, renamed, empty)


# entries without the key their address is made of: each was a hit that
# linked item?id=None, crates/None, post/None and the like (crates: its own test above)
_WITHOUT_ADDRESS = [
    (hackernews, {"hits": [{"title": "x", "story_id": 1}]}),
    (juejin, {"err_no": 0, "data": [{"result_model": {"article_info": {"title": "x"}}}]}),
    (npm, {"objects": [{"searchScore": 1.0, "package": {"title": "x"}}]}),
    (stackexchange, {"items": [{"title": "x", "answer_id": 1, "item_type": "answer"}]}),
    (v2ex, {"hits": [{"_id": "1", "_source": {"title": "x"}}]}),
    (zenn, {"articles": [{"title": "x", "slug": "1"}]}),
]


@pytest.mark.parametrize("mod,answer", _WITHOUT_ADDRESS, ids=[m.NAME for m, _ in _WITHOUT_ADDRESS])
def test_an_entry_without_its_address_is_left_out_and_alone_it_is_drift(mod, answer):
    with pytest.raises(ParseError, match="another shape than its api documents"):
        run(mod.search(answered(answer), "x", "en", None, 5))
    # beside a whole entry it is only left out
    whole = json.loads(page(mod.NAME))
    key = next(k for k, v in whole.items() if isinstance(v, list))
    whole[key] = answer[key] + whole[key][:1]
    assert len(common.clean_hits(run(mod.search(answered(whole), "x", "en", None, 5)), 5)) == 1


# -- grep.app ----------------------------------------------------------------------------

def test_grepapp_escapes_the_path(monkeypatch):
    async def api_json(http, name, url, query, **kw):
        return {"hits": {"hits": [{"repo": "o/r", "branch": "main", "path": "src/C#/Foo.cs", "content": {}}]}}

    monkeypatch.setattr(grepapp, "api_json", api_json)
    (hit,) = run(grepapp.search(None, "Foo", "en", None, 5))
    assert hit["url"] == "https://github.com/o/r/blob/main/src/C%23/Foo.cs"
    assert grepapp.site("us") == "https://github.com/"


# -- habr and velog ----------------------------------------------------------------------

def test_habr_reads_its_rss_search():
    xml = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:dc="http://purl.org/dc/elements/1.1/"><channel><title>x</title>
<item><title><![CDATA[DataFusion: точечные запросы]]></title>
<guid isPermaLink="true">https://habr.com/ru/companies/otus/articles/1106132/</guid>
<link>https://habr.com/ru/companies/otus/articles/1106132/?utm_source=habrahabr&amp;utm_medium=rss</link>
<description><![CDATA[<img src="x.jpg" /><p>DataFusion умеет обрабатывать большие объёмы данных.</p>]]></description>
<pubDate>Wed, 18 Nov 2026 19:36:09 GMT</pubDate><dc:creator><![CDATA[otus]]></dc:creator></item>
</channel></rss>"""
    (hit,) = habr.parse(xml)
    assert hit["url"] == "https://habr.com/ru/companies/otus/articles/1106132/"
    assert hit["title"].startswith("DataFusion") and "2026-11-18" in hit["snippet"] and "otus" in hit["snippet"]
    assert habr.parse("<rss><channel></channel></rss>") == []
    with pytest.raises(common.ParseError):
        habr.parse("<html>a wall</html")


def test_velog_snippets_are_unescaped(monkeypatch):
    async def api_json(http, name, url, query, **kw):
        return {"data": {"searchPosts": {"posts": [{"title": "a &amp; b", "url_slug": "s", "likes": 1,
                                                     "short_description": "https&#x3A;//github.com/FRONTENDSCHOOL5/final",
                                                     "user": {"username": "u"}}]}}}

    monkeypatch.setattr(velog, "api_json", api_json)
    (hit,) = run(velog.search(None, "react", "ko", "kr", 5))
    assert hit["title"] == "a & b" and hit["snippet"].startswith("https://github.com/FRONTENDSCHOOL5/final")


# -- one gh read for concurrent first calls ----------------------------------------------

def test_concurrent_first_calls_read_the_gh_login_once(monkeypatch):
    reads = []

    async def read():
        reads.append(1)
        await asyncio.sleep(0.05)
        return "token"

    monkeypatch.setattr(github, "_token", {})
    monkeypatch.setattr(github, "read_gh_token", read)
    cfg = config(GITHUB_AUTH="gh")

    async def three():
        return await asyncio.gather(*(github.token(cfg) for _ in range(3)))

    assert run(three()) == ["token"] * 3
    assert len(reads) == 1
