import asyncio
import json
from types import SimpleNamespace

import pytest

from evals import compare_search as bench


EXPECTED = "https://news.ycombinator.com/item?id=8863"
CASE = {"id": "test", "query": "Dropbox", "expected": EXPECTED}


def reply(text, error=False):
    return SimpleNamespace(isError=error, content=[SimpleNamespace(type="text", text=text)])


class Client:
    def __init__(self, *answers):
        self.answers = iter(answers)
        self.calls = []

    async def call_tool(self, name, args):
        self.calls.append((name, args))
        result = next(self.answers)
        if isinstance(result, Exception):
            raise result
        return result


def test_default_is_offline_and_live_needs_a_command(monkeypatch, capsys):
    monkeypatch.setattr(bench, "live", lambda *_: pytest.fail("launched a server"))
    assert bench.main([]) == 0
    cases = json.loads(capsys.readouterr().out)
    assert cases == bench.cases() and len({c["query"] for c in cases}) == 8
    assert all(c["expected"].startswith("https://") for c in cases)
    for args in (["--live"], ["--sharp-search", "example"], ["--timeout", "0"]):
        with pytest.raises(SystemExit) as exc:
            bench.main(args)
        assert exc.value.code == 2


def test_paired_search_only_counts_ranked_urls_and_identical_query_text():
    a = reply(json.dumps({"searches": [{"results": [{"url": EXPECTED}]}]}))
    b = reply(f"See {EXPECTED}\n\n1. {EXPECTED}\n   https://example.org\n   {EXPECTED}\n\n"
              "2. Dropbox\n   http://www.news.ycombinator.com/item/?id=8863#title")
    clients = {"weltsuche": Client(a, a), "sharp-search": Client(b, reply("No results found"))}
    report = asyncio.run(bench.compare(clients, [CASE, CASE], 30))
    first, second = report["rows"]
    assert [first["first"], second["first"]] == list(bench.SERVERS)
    assert first["weltsuche"]["rank"] == 1 and first["sharp-search"]["rank"] == 2
    assert report["paired"] == 1 and report["summary"]["sharp-search"]["empty"] == 1
    assert report["summary"]["weltsuche"]["paired_median_s"] == first["weltsuche"]["seconds"]
    assert clients["weltsuche"].calls == [("search", {"queries": [{"query": "Dropbox", "max_results": 5}], "read": 0})] * 2
    assert clients["sharp-search"].calls == [("search", {"query": "Dropbox", "limit": 5})] * 2


def test_encoded_separators_are_data_within_a_path_segment():
    assert bench.url_key("https://example.org/a%2Fb") != bench.url_key("https://example.org/a/b")
    assert bench.url_key("https://example.org/a%2F") != bench.url_key("https://example.org/a/")
    assert bench.url_key("https://example.org/%7Euser") == bench.url_key("https://example.org/~user")


def test_top_five_preserves_query_parameters_and_ignores_snippets():
    urls = [f"https://news.ycombinator.com/item?id={i}" for i in range(5)] + [EXPECTED]
    weltsuche = reply(json.dumps({"searches": [{"results": [{"url": u, "snippet": EXPECTED} for u in urls]}]}))
    sharp = reply("\n\n".join(f"{i}. A\n   {url}\n   {EXPECTED}" for i, url in enumerate(urls, 1)))
    for server, result in zip(bench.SERVERS, (weltsuche, sharp)):
        row = asyncio.run(bench.measure(Client(result), server, CASE, 30))
        assert row["status"] == "miss" and row["count"] == 5 and row["rank"] is None


@pytest.mark.parametrize("broken", ["2. Incomplete\n    bad URL", "2. Truncated", "2. \n   https://example.org"])
def test_malformed_second_rank_is_an_error_even_when_the_first_is_valid(broken):
    result = reply(f"1. First\n   {EXPECTED}\n\n{broken}")
    assert asyncio.run(bench.measure(Client(result), "sharp-search", CASE, 30))["status"] == "error"


@pytest.mark.parametrize("box", ["1. Dropbox is a file hosting service.", "2019. a year in review",
                                 "1. Dropbox is a file hosting service.\n7. Another infobox line"])
def test_an_answer_box_starting_with_a_number_is_not_a_result(box):
    # an answer box that starts with "1. " turned the whole reply into an error (review 2026-12-17)
    result = reply(f"{box}\n\n1. Dropbox\n   {EXPECTED}\n\n2. Second\n   https://example.org/2")
    row = asyncio.run(bench.measure(Client(result), "sharp-search", CASE, 30))
    assert row["status"] == "hit" and row["rank"] == 1 and row["count"] == 2


@pytest.mark.parametrize("broken", [f"1. Dropbox\n{EXPECTED}\n\n2. Second\nhttps://example.org/2", "1. Dropbox",
                                    f"1. Dropbox\n\n   {EXPECTED}", "1. First\n    bad URL",
                                    f"1. First\n    bad URL\n\n1. Dropbox\n   {EXPECTED}"])
def test_a_broken_first_result_is_an_error_not_an_answer_box(broken):
    # skipping answer boxes also skipped a drifted or cut first result, which then counted as empty
    # (fix review 2026-12-17)
    result = reply(broken)
    assert asyncio.run(bench.measure(Client(result), "sharp-search", CASE, 30))["status"] == "error"


def test_errors_and_timeouts_are_distinct_from_empty_answers():
    clients = {
        "weltsuche": Client(reply("bad json"), reply('{"searches":[{"results":[],"engines":[{"ok":false}]}]}'),
                            reply('{"searches":[{"results":[]}]}'), reply("private message", error=True)),
        "sharp-search": Client(reply("No results found. Engines that failed: example"), TimeoutError(),
                               reply("an answer box"), OSError("private message")),
    }
    report = asyncio.run(bench.compare(clients, [CASE] * 4, 30, reverse=True))
    assert report["rows"][0]["first"] == "sharp-search"
    assert report["summary"]["weltsuche"]["error"] == 3
    assert report["summary"]["sharp-search"] == {
        "hit": 0, "miss": 0, "empty": 1, "error": 2, "timeout": 1, "paired_median_s": None}
    assert "private message" not in json.dumps(report)
