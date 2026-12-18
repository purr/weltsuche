"""the skills' frontmatter stays plain yaml claude code can read."""

import re
from pathlib import Path

import pytest

SKILLS = sorted((Path(__file__).resolve().parent.parent / "skills").glob("*/SKILL.md"))


@pytest.mark.parametrize("path", SKILLS, ids=lambda p: p.parent.name)
def test_a_skill_description_is_a_plain_yaml_value(path):
    # a ": " in an unquoted value is a yaml parse error: claude code then loads
    # the skill with no description, and it never triggers (validate, 2026-12-09)
    head = path.read_text(encoding="utf-8").split("---")[1]
    fields = dict(line.split(": ", 1) for line in head.strip().splitlines())
    assert set(fields) >= {"name", "description"}
    assert 1 <= len(fields["description"]) <= 1024
    for value in fields.values():
        assert ": " not in value and " #" not in value and not re.match(r"[-?:,\[\]{}#&*!|>'\"%@`]", value)


def test_the_weltsuche_skill_keeps_its_triggers_within_the_limit():
    # the cut under the 1,024 limit once dropped every trigger, so the skill stopped loading
    head = (Path(__file__).resolve().parent.parent / "skills" / "weltsuche" / "SKILL.md").read_text(encoding="utf-8")
    description = dict(line.split(": ", 1) for line in head.split("---")[1].strip().splitlines())["description"]
    for trigger in ("use it first, before WebSearch and before answering from memory",
                    "a library's current api, a dependency's error message, a cve",
                    "when the user says research, look up, google, find, compare, names another country or language",
                    "before writing code for a job others have solved",
                    "not when the repository, its docs or the installed packages answer it."):
        assert trigger in description
