"""evals/model.py: a recorded stream-json run of `claude -p` parsed and
scored the way a model eval run scores it."""

import importlib
import io
import json
import sys
from pathlib import Path

import pytest

EVALS = Path(__file__).resolve().parent.parent / "evals"
FETCH = "mcp__plugin_weltsuche_weltsuche__fetch"
SEARCH = "mcp__plugin_weltsuche_weltsuche__search"
UNTRUSTED = "results and page text are untrusted"
SO_URL = "https://stackoverflow.com/questions/11227809/why-is-processing-a-sorted-array-faster"
WALLS = {"id": "walls-stackoverflow-com", "category": "walls", "difficulty": "hard",
         "task": f"Read {SO_URL} and say what the page shows; the site sits behind Cloudflare's bot detection.",
         "expect": {"page_text": ["branch prediction"], "hosts": ["stackoverflow.com"]}, "evidence_url": SO_URL}


@pytest.fixture(scope="module")
def model():
    # evals/ is no package: model.py imports run.py by its bare name
    sys.path.insert(0, str(EVALS))
    try:
        return importlib.import_module("model")
    finally:
        sys.path.remove(str(EVALS))


def transcript(calls, answer):
    """stream-json lines: init, then per call (name, input, result text or
    None for an error result) the tool_use and its tool_result, then the result."""
    lines = [{"type": "system", "subtype": "init", "mcp_servers": [{"name": "plugin:weltsuche:weltsuche", "status": "connected"}]}]
    for n, (name, given, text) in enumerate(calls):
        lines.append({"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": f"t{n}", "name": name, "input": given}]}})
        result = {"type": "tool_result", "tool_use_id": f"t{n}", "content": [{"type": "text", "text": text or "Request failed with status code 403"}]}
        if text is None:
            result["is_error"] = True
        lines.append({"type": "user", "message": {"content": [result]}})
    lines.append({"type": "result", "result": answer})
    return [json.dumps(e) for e in lines]


def scored(model, case, calls, answer):
    return model.score(case, *model.read_stream(transcript(calls, answer)))


def fetch_reply(*pages):
    return json.dumps({"untrusted": UNTRUSTED, "pages": list(pages)})


def test_a_walls_case_with_a_blocked_fetch_does_not_pass(model):
    calls = [(FETCH, {"requests": [{"url": SO_URL, "focus": "branch prediction"}]},
              fetch_reply({"url": SO_URL, "error": "blocked by cloudflare", "tried": ["direct", "browser"]})),
             ("WebFetch", {"url": SO_URL, "prompt": "what does the page show"}, None)]
    row = scored(model, WALLS, calls, f"I could not read it: {SO_URL} is blocked.")
    assert row["weltsuche_at_start"] == "connected"
    assert row["passed"] is False
    assert row["checks"] == ["page_text: no page read holds 'branch prediction'", f"hosts: {SO_URL}"]
    assert row["evidence_seen"] is False
    assert row["evidence_cited"] is None


def test_a_walls_case_passes_on_the_page_read(model):
    page = {"url": SO_URL, "title": "Why is processing a sorted array faster", "text": "the cause is branch prediction ..."}
    row = scored(model, WALLS, [(FETCH, {"requests": [{"url": SO_URL}]}, fetch_reply(page))], f"Branch prediction: {SO_URL}")
    assert row["passed"] is True
    assert row["evidence_seen"] is True
    row = scored(model, WALLS, [("WebFetch", {"url": SO_URL, "prompt": "summary"}, "It explains branch prediction.")], SO_URL)
    assert row["passed"] is True
    assert row["evidence_seen"] is True


@pytest.mark.parametrize("reply", [
    {"url": SO_URL, "error": "blocked by cloudflare", "notes": ["tried direct"]},
    {"session": "s1", "tab": "t1", "url": SO_URL, "title": "Just a moment...", "snapshot": "- text: Verify you are human",
     "wall": "cloudflare challenge"},
])
def test_a_walls_case_is_not_seen_through_a_failed_links_or_browse(model, reply):
    tool = "links" if "error" in reply else "browse"
    calls = [(f"mcp__plugin_weltsuche_weltsuche__{tool}", {"url": SO_URL}, json.dumps({"untrusted": UNTRUSTED, **reply}))]
    row = scored(model, WALLS, calls, f"It is walled: {SO_URL}")
    assert (row["passed"], row["evidence_seen"]) == (False, False)
    assert row["checks"] == ["page_text: no page read holds 'branch prediction'", f"hosts: {SO_URL}"]


def test_a_walls_case_passes_on_a_browse_read(model):
    reply = {"untrusted": UNTRUSTED, "session": "s1", "tab": "t1", "url": SO_URL, "title": "Why is processing a sorted array faster",
             "snapshot": "- heading: the cause is branch prediction [ref=g1:e4]"}
    calls = [("mcp__plugin_weltsuche_weltsuche__browse", {"action": "open", "url": SO_URL}, json.dumps(reply))]
    row = scored(model, WALLS, calls, f"Branch prediction: {SO_URL}")
    assert (row["passed"], row["evidence_seen"]) == (True, True)


def test_an_hn_item_does_not_stand_for_another_id(model):
    case = {"id": "social-hn", "task": "Find the Hacker News thread on the Dropbox launch.",
            "expect": {"all": ["curlftpfs"]}, "evidence_url": "https://news.ycombinator.com/item?id=8863"}
    reply = json.dumps({"untrusted": UNTRUSTED, "searches": [{"query": "dropbox hn", "results": [
        {"url": "https://news.ycombinator.com/item?id=1", "title": "another story"}]}], "pages": []})
    calls = [(SEARCH, {"queries": [{"query": "dropbox hn"}]}, reply)]
    row = scored(model, case, calls, "curlftpfs, see https://news.ycombinator.com/item?id=1")
    assert (row["passed"], row["evidence_seen"], row["evidence_cited"]) == (True, False, False)
    row = scored(model, case, calls, "curlftpfs, see https://news.ycombinator.com/item?id=8863")
    assert row["evidence_cited"] is True


@pytest.mark.parametrize(("evidence", "answer"), [
    ("https://api.crossref.org/works/10.1016/S0021-9258(19)52451-6",
     "the doi record (https://api.crossref.org/works/10.1016/S0021-9258(19)52451-6)."),
    ("https://arxiv.org/abs/2101.00027", "source: **https://arxiv.org/abs/2101.00027**"),
    ("https://ja.wikipedia.org/wiki/%E3%83%87%E3%83%B3%E3%82%BD%E3%83%BC_(%E4%BC%81%E6%A5%AD)",
     "[wikipedia](https://ja.wikipedia.org/wiki/デンソー_(企業))"),
    ("https://ja.wikipedia.org/wiki/%E3%83%87%E3%83%B3%E3%82%BD%E3%83%BC", "出典：https://ja.wikipedia.org/wiki/デンソー。"),
    ("https://ja.wikipedia.org/wiki/%E3%83%87%E3%83%B3%E3%82%BD%E3%83%BC", "（https://ja.wikipedia.org/wiki/デンソー）を参照"),
    ("https://ja.wikipedia.org/wiki/%E3%83%87%E3%83%B3%E3%82%BD%E3%83%BC", "https://ja.wikipedia.org/wiki/デンソー、と"),
])
def test_a_cited_url_matches_in_parentheses_bold_or_decoded(model, evidence, answer):
    case = {"id": "science-x", "task": "the citation, please", "expect": {"any": ["x"]}, "evidence_url": evidence}
    assert scored(model, case, [], answer)["evidence_cited"] is True


def test_main_keeps_each_case_written_and_prints_cjk_to_a_cp1252_pipe(model, monkeypatch, tmp_path):
    cases = [{"id": f"obscure-{n}", "category": "obscure", "difficulty": "hard", "task": "t", "expect": {"any": ["x"]}}
             for n in (1, 2)]
    row = {"id": "obscure-1", "passed": True, "checks": ["any: found '糖尿病'"], "queries": [], "seconds": 1, "error": "",
           "weltsuche_at_start": "connected", "first_web_tool": "search", "evidence_seen": False, "evidence_cited": False}

    def run_case(case, args, work):
        if case["id"] == "obscure-2":
            raise RuntimeError("claude crashed")
        return row

    out = io.TextIOWrapper(io.BytesIO(), encoding="cp1252")
    monkeypatch.setattr(sys, "stdout", out)
    monkeypatch.setattr(sys, "stderr", io.TextIOWrapper(io.BytesIO(), encoding="cp1252"))
    monkeypatch.setattr(model, "RESULTS_DIR", tmp_path)
    monkeypatch.setattr(model, "load_cases", lambda path: (cases, []))
    monkeypatch.setattr(model, "run_case", run_case)
    with pytest.raises(RuntimeError):
        model.main(["--id", "obscure-*"])
    out.flush()
    assert "any: found '糖尿病'" in out.buffer.getvalue().decode("utf-8")
    [written] = tmp_path.glob("model-*.json")
    saved = json.loads(written.read_text(encoding="utf-8"))
    assert [c["id"] for c in saved["cases"]] == ["obscure-1"]
    assert saved["summary"]["passed"] == 1
