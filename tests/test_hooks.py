"""offline tests of the plugin's session hook: the context that carries the
search-first stance before the mcp server has connected.
run: uv run --frozen pytest -q tests/test_hooks.py"""

import json
from pathlib import Path

from weltsuche import server as server_mod

HOOKS = Path(__file__).resolve().parent.parent / "hooks"


def _paragraphs(text):
    return [" ".join(p.split()) for p in text.strip().split("\n\n")]


def test_the_session_hook_prints_its_text_file_on_every_shell():
    hooks = json.loads((HOOKS / "hooks.json").read_text(encoding="utf-8"))["hooks"]
    assert list(hooks) == ["SessionStart"]
    (entry,) = hooks["SessionStart"]
    assert entry["matcher"] == "startup|clear|compact"
    # the braced placeholder in double quotes: claude code rewrites only that form for powershell, where a
    # bare $CLAUDE_PLUGIN_ROOT is an empty variable (hooks docs, 2026-12-07)
    assert entry["hooks"] == [{"type": "command", "command": 'cat "${CLAUDE_PLUGIN_ROOT}/hooks/session-start.txt"'}]
    assert (HOOKS / "session-start.txt").is_file()


def test_the_session_hook_carries_the_same_stance_as_the_server_instructions():
    text = (HOOKS / "session-start.txt").read_text(encoding="utf-8")
    # plain stdout counts as context only when it does not start with "{"; powershell's Get-Content prints it
    # when git bash is missing, and ascii reads the same in every code page
    assert not text.startswith("{")
    assert text.isascii()
    assert len(text) < 10_000  # claude code's cap on a hook's context
    hook = _paragraphs(text)
    starts = ("weltsuche is the first research tool here.", "for a job others have solved ", "leads get followed: ")
    assert all(p.startswith(s) for p, s in zip(hook[1:4], starts, strict=True))
    # both ways: the instructions' paragraphs after the opening one are exactly these; compact mode has no
    # find_projects, so it leaves the projects paragraph out
    assert _paragraphs(server_mod.INSTRUCTIONS)[1:4] == hook[1:4]
    assert _paragraphs(server_mod.COMPACT_INSTRUCTIONS)[1:3] == [hook[1], hook[3]]
    # codex, opencode and other clients read the instructions too: no client's own tool names there
    for instructions in (server_mod.INSTRUCTIONS, server_mod.COMPACT_INSTRUCTIONS):
        assert all(term not in instructions for term in ("WebSearch", "WebFetch"))
    assert "mcp__plugin_weltsuche_weltsuche__<tool>" in hook[4]
    assert "memory" not in hook[4]


def test_the_instructions_keep_the_call_budget_and_the_resting_engine_rule():
    budget = ("every call answers within about 110 s with what it has, and `next` names the calls for the rest: "
              "search with at most 4 queries and read 4, or search with read 0 first and fetch only the hits whose "
              "snippets fit. fetch only addresses seen in a result or a page; a guessed one is a 404. a resting "
              "engine is normal (engines_status says which); when every web engine failed or rests, never send the "
              "same search again: take a domain engine set or the client's own web search.")
    # right after the core paragraph in both modes, outside the stance paragraphs the hook shares
    assert _paragraphs(server_mod.INSTRUCTIONS)[5] == budget
    assert _paragraphs(server_mod.COMPACT_INSTRUCTIONS)[4] == budget
