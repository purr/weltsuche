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
    # both ways: the instructions' paragraphs between the opening one and the tool list are exactly these
    instructions = _paragraphs(server_mod.INSTRUCTIONS)
    stance = instructions[1:instructions.index(next(p for p in instructions if p.startswith("- search:")))]
    assert stance == hook[1:4]
    assert "mcp__plugin_weltsuche_weltsuche__<tool>" in hook[4]
    assert "memory" not in hook[4]
