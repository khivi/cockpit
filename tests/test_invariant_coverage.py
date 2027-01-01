"""specs/ -> tests, in both directions.

A spec bullet is `- [<id>~<rev>] <behavior>`; a test claims it with
`@pytest.mark.covers("<id>~<rev>")` (one or more ids per marker). The gate here
fails a marker naming an id no bullet carries, a marker whose revision trails
the bullet's (the bullet's meaning changed — re-verify the test, then bump the
marker), and a bullet no test claims — which is what makes adding a bullet a
demand for a test rather than documentation.

`(untested: <reason>)` after the id waives a bullet nothing runnable can
assert. Waivers are pinned per spec file so they cannot quietly grow.
"""

from __future__ import annotations

import ast
import importlib.util
import re
import subprocess
from collections import defaultdict
from pathlib import Path
from typing import TypeGuard

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
TESTS_DIR = REPO_ROOT / "tests"
SPECS_DIR = REPO_ROOT / "specs"

_BULLET_RE = re.compile(r"^- \[([a-z0-9.-]+)~(\d+)\](?: \(untested: ([^)]+)\))?")
_MARKER_RE = re.compile(r"^([a-z0-9.-]+)~(\d+)$")

# Edit deliberately, in the same change that adds or drops a waiver. The pin is
# what keeps "no test can assert this" from becoming the path of least
# resistance for a bullet that merely lacks a test. Per file, so a waiver
# retired in one spec cannot pay for a new one in another. A spec file missing
# here is pinned at zero.
WAIVED_PER_FILE = {
    "cache.md": 1,
    "dev.md": 13,
    "github.md": 1,
    "sends.md": 2,
    "sidebar.md": 5,
    "spawn.md": 1,
    "teardown.md": 1,
    "tickets.md": 2,
    "tui.md": 2,
}

# A test that claims no bullet is an orphan: once its specs are written, it is
# volume, and deleting it is the gate working. The pin only falls — tag or
# delete an orphan and lower it; a new test claims a bullet instead of raising
# it. At 0 the rule is repo-wide.
ORPHAN_COUNT = 2060


def _spec_bullets() -> tuple[dict[str, int], dict[str, str]]:
    """id -> revision for every bullet, plus waived id -> spec file name.
    Fails on a duplicate id — two bullets claiming one id would let the gate
    pass with only one of them meant."""
    revs: dict[str, int] = {}
    waived: dict[str, str] = {}
    for path in sorted(SPECS_DIR.glob("*.md")):
        for lineno, line in enumerate(path.read_text().splitlines(), 1):
            m = _BULLET_RE.match(line)
            if not m:
                continue
            ident, rev, reason = m.group(1), int(m.group(2)), m.group(3)
            if ident in revs:
                pytest.fail(f"{path.name}:{lineno}: duplicate spec id {ident}")
            revs[ident] = rev
            if reason:
                waived[ident] = path.name
    return revs, waived


def _is_covers(node: ast.AST) -> TypeGuard[ast.Call]:
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "covers"
        and isinstance(node.func.value, ast.Attribute)
        and node.func.value.attr == "mark"
    )


def _claimed() -> dict[str, list[str]]:
    """Every `id~rev` claimed by a `covers()` marker, mapped to `path:line`
    sites. Decorator and `pytestmark` list forms alike — both are a Call."""
    out: dict[str, list[str]] = defaultdict(list)
    for path in sorted(TESTS_DIR.rglob("test_*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for call in ast.walk(tree):
            if not _is_covers(call):
                continue
            where = f"{path.relative_to(REPO_ROOT)}:{call.lineno}"
            for arg in call.args:
                if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                    out[arg.value].append(where)
                else:
                    pytest.fail(f"{where}: covers() takes string literals only")
    return dict(out)


def _orphans() -> list[str]:
    """`path::name` of every collected test with no `covers()` marker on
    itself, its `Test*` class, or the module's `pytestmark`."""
    out: list[str] = []

    def walk(path: Path, body: list[ast.stmt], prefix: str, claimed: bool) -> None:
        for node in body:
            if isinstance(node, ast.ClassDef) and node.name.startswith("Test"):
                marked = any(_is_covers(d) for d in node.decorator_list)
                walk(path, node.body, f"{prefix}{node.name}::", claimed or marked)
            elif isinstance(
                node, ast.FunctionDef | ast.AsyncFunctionDef
            ) and node.name.startswith("test"):
                if not (claimed or any(_is_covers(d) for d in node.decorator_list)):
                    out.append(f"{path.relative_to(REPO_ROOT)}::{prefix}{node.name}")

    for path in sorted(TESTS_DIR.rglob("test_*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        module_marked = any(
            isinstance(node, ast.Assign)
            and any(
                isinstance(t, ast.Name) and t.id == "pytestmark" for t in node.targets
            )
            and any(_is_covers(c) for c in ast.walk(node.value))
            for node in tree.body
        )
        walk(path, tree.body, "", module_marked)
    return out


def test_every_marker_claims_a_live_bullet_at_its_current_revision():
    """A marker must name a spec id that exists, is not waived, and is at the
    revision the marker was written against. A trailing revision means the
    bullet's meaning changed after the test last vouched for it."""
    revs, waived = _spec_bullets()
    unknown: dict[str, list[str]] = {}
    stale: dict[str, list[str]] = {}
    waived_claims: dict[str, list[str]] = {}
    for claim, sites in _claimed().items():
        m = _MARKER_RE.match(claim)
        if not m:
            pytest.fail(f"{sites[0]}: covers({claim!r}) is not '<id>~<rev>'")
        ident, rev = m.group(1), int(m.group(2))
        if ident not in revs:
            unknown[claim] = sites
        elif ident in waived:
            waived_claims[claim] = sites
        elif rev != revs[ident]:
            stale[claim] = sites
    assert not unknown, f"covers() ids with no spec bullet: {unknown}"
    assert not waived_claims, (
        "these bullets are waived but a test claims them — drop the "
        f"(untested: …) waiver and the pin here: {waived_claims}"
    )
    assert not stale, (
        "spec changed, re-verify: the bullet's revision moved past the "
        "marker's, so re-check the test still asserts what the bullet now "
        f"says, then bump the marker: {stale}"
    )


def test_every_unwaived_bullet_is_claimed_by_a_test():
    """The enforcement direction: editing the spec is how you demand a test.
    Add a bullet and this fails until a test claims it."""
    revs, waived = _spec_bullets()
    claimed_ids = {m.group(1) for claim in _claimed() if (m := _MARKER_RE.match(claim))}
    gaps = sorted(set(revs) - set(waived) - claimed_ids)
    assert not gaps, (
        "spec bullets no test claims — write the test, or waive the bullet "
        f"with (untested: <reason>) if nothing runnable can assert it: {gaps}"
    )


def _waiver_drift(
    waived: dict[str, str], pins: dict[str, int]
) -> tuple[dict[str, tuple[int, int]], dict[str, tuple[int, int]]]:
    """(grown, shrunk): spec file -> (actual, pinned) where they disagree."""
    actual: dict[str, int] = defaultdict(int)
    for name in waived.values():
        actual[name] += 1
    grown: dict[str, tuple[int, int]] = {}
    shrunk: dict[str, tuple[int, int]] = {}
    for name in sorted(set(actual) | set(pins)):
        have, pin = actual.get(name, 0), pins.get(name, 0)
        if have > pin:
            grown[name] = (have, pin)
        elif have < pin:
            shrunk[name] = (have, pin)
    return grown, shrunk


def test_waivers_cannot_quietly_grow():
    _, waived = _spec_bullets()
    grown, shrunk = _waiver_drift(waived, WAIVED_PER_FILE)
    assert not grown, (
        f"waived bullets above the pin (actual, pinned): {grown}. Adding a "
        "waiver is a deliberate act — raise WAIVED_PER_FILE in the same "
        "change, and only for a bullet nothing runnable can assert."
    )
    # A pin left above the count is slack a later waiver could fill unseen.
    assert not shrunk, (
        f"waived bullets below the pin (actual, pinned): {shrunk}. Lower "
        "WAIVED_PER_FILE to match."
    )


def test_waiver_drift_flags_growth_in_one_file_offset_by_another():
    waived = {"a.one": "a.md", "a.two": "a.md", "b.one": "b.md"}
    grown, shrunk = _waiver_drift(waived, {"a.md": 1, "b.md": 2})
    assert grown == {"a.md": (2, 1)}
    assert shrunk == {"b.md": (1, 2)}
    grown, _ = _waiver_drift({"c.one": "new.md"}, {})
    assert grown == {"new.md": (1, 0)}


def _added_test_defs() -> set[tuple[str, str]]:
    """`(path, name)` of each test whose `def` line this branch adds, against
    `origin/main` when the ref exists, plus uncommitted and untracked files.
    Empty when git cannot answer."""
    added: set[tuple[str, str]] = set()

    def git(*args: str) -> str:
        r = subprocess.run(
            ["git", *args], cwd=REPO_ROOT, capture_output=True, text=True
        )
        return r.stdout if r.returncode == 0 else ""

    def_re = re.compile(r"^\+\s*(?:async\s+)?def\s+(test\w*)")
    for diff in (git("diff", "-U0", "origin/main...HEAD"), git("diff", "-U0", "HEAD")):
        path = ""
        for line in diff.splitlines():
            if line.startswith("+++ "):
                path = line[6:] if line.startswith("+++ b/") else ""
            elif path and (m := def_re.match(line)):
                added.add((path, m.group(1)))
    for path in git("ls-files", "--others", "--exclude-standard", "tests").split():
        for line in (REPO_ROOT / path).read_text(encoding="utf-8").splitlines():
            if m := def_re.match("+" + line):
                added.add((path, m.group(1)))
    return added


def test_orphan_tests_only_shrink():
    orphans = _orphans()
    if len(orphans) > ORPHAN_COUNT:
        added = _added_test_defs()
        suspects = [
            o for o in orphans if (o.split("::")[0], o.split("::")[-1]) in added
        ]
        pytest.fail(
            f"{len(orphans) - ORPHAN_COUNT} new test(s) claim no spec bullet. "
            "Add the bullet to specs/ and mark the test covers('<id>~<rev>'); "
            "do not raise ORPHAN_COUNT. Unmarked tests this branch adds:\n  "
            + "\n  ".join(suspects or ["(none found)"])
        )
    assert (
        len(orphans) == ORPHAN_COUNT
    ), f"orphans fell to {len(orphans)}: lower ORPHAN_COUNT to match"


def _scope_module():
    """`scope.py` is a skill script, not a package module; loading it by path
    keeps one style check shared by the gate and `/spec-audit`."""
    path = REPO_ROOT / ".claude" / "skills" / "spec-audit" / "scope.py"
    spec = importlib.util.spec_from_file_location("spec_audit_scope", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_every_bullet_follows_the_ste_subset():
    """docs/specs.md's writing rules, the mechanical half: no sentence over the
    word cap and no rationale connective inside a bullet."""
    scope = _scope_module()
    offenders = {
        f"{b.path.name}:{b.start} {b.id}": findings
        for b in scope.parse_bullets()
        if (findings := scope.style_findings(b))
    }
    assert not offenders, (
        "spec bullets outside the STE subset (docs/specs.md, 'Writing a "
        f"bullet'): one fact per sentence, reasons in AGENTS.md or .claude/rules: {offenders}"
    )
