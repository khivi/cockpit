"""`.claude/rules/*.md` frontmatter: every rule loads exactly where it claims to.

Claude Code loads a rule unconditionally when its frontmatter fails to parse, and
never when a glob matches nothing. Neither fails loudly, so this pins the shape
(a quoted `paths` list, the only form these files use) and that every glob hits
a tracked file. PyYAML is not a dependency, so the shape is checked line by line.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
RULES = sorted((REPO_ROOT / ".claude" / "rules").glob("**/*.md"))
_ITEM = re.compile(r'^  - "([^"]+)"$')
_BRACE = re.compile(r"\{([^{}]*)\}")
# Claude Code's documented per-rule budget for brace-expanded patterns.
MAX_EXPANDED = 1000


def _paths(rule: Path) -> list[str]:
    lines = rule.read_text().splitlines()
    assert lines[:2] == [
        "---",
        "paths:",
    ], f"{rule.name}: frontmatter must open with a `paths` list"
    end = lines.index("---", 1)
    items = [_ITEM.match(line) for line in lines[2:end]]
    assert items and all(
        items
    ), f'{rule.name}: each `paths` entry must be `  - "<glob>"`'
    return [m.group(1) for m in items if m]


def _expand(glob: str) -> list[str]:
    m = _BRACE.search(glob)
    if not m:
        return [glob]
    head, tail = glob[: m.start()], glob[m.end() :]
    return [x for alt in m.group(1).split(",") for x in _expand(head + alt + tail)]


def _regex(glob: str) -> re.Pattern[str]:
    # A pattern with no `/` matches at any depth, like a .gitignore entry.
    out = "" if "/" in glob else "(?:.*/)?"
    for part in re.split(r"(\*\*/?|\*|\?)", glob):
        if part == "**/":
            out += "(?:.*/)?"
        elif part == "**":
            out += ".*"
        elif part == "*":
            out += "[^/]*"
        elif part == "?":
            out += "[^/]"
        else:
            out += re.escape(part)
    return re.compile(out + r"\Z")


@pytest.fixture(scope="module")
def tracked() -> list[str]:
    out = subprocess.run(
        ["git", "ls-files", "-z"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    return [p for p in out.stdout.split("\0") if p]


def test_rules_exist() -> None:
    assert RULES, ".claude/rules/ holds no rule files"


@pytest.mark.parametrize("rule", RULES, ids=lambda p: p.name)
def test_every_glob_matches_a_tracked_file(rule: Path, tracked: list[str]) -> None:
    expanded = [g for glob in _paths(rule) for g in _expand(glob)]
    assert len(expanded) <= MAX_EXPANDED
    dead = [g for g in expanded if not any(_regex(g).match(f) for f in tracked)]
    assert not dead, f"{rule.name}: globs matching no tracked file: {dead}"


def test_expand_and_regex_agree_with_the_documented_semantics() -> None:
    assert _expand("a/{b,c}.py") == ["a/b.py", "a/c.py"]
    assert _regex("cockpit/tui/**").match("cockpit/tui/widgets/x.py")
    assert not _regex("cockpit/lib/*.py").match("cockpit/lib/sub/x.py")
    assert not _regex("cockpit/spawn.py").match("cockpit/spawn.pyc")
    deep = _regex("a/**/b")
    assert deep.match("a/b") and deep.match("a/x/y/b")
    assert not deep.match("a/xb")
    assert _regex("conftest.py").match("tests/lib/conftest.py")


def test_agents_md_indexes_every_rule_file() -> None:
    index = (REPO_ROOT / "AGENTS.md").read_text()
    missing = [
        str(r.relative_to(REPO_ROOT))
        for r in RULES
        if f"`{r.relative_to(REPO_ROOT)}`" not in index
    ]
    assert not missing, f"AGENTS.md does not list these rule files: {missing}"
