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
    for value in fields.values():
        assert ": " not in value and " #" not in value and not re.match(r"[-?:,\[\]{}#&*!|>'\"%@`]", value)
