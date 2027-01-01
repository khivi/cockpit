"""`.nanolize/review.json` names files nanolize copies into every candidate; a stale name refuses the review."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REVIEW = json.loads((ROOT / ".nanolize" / "review.json").read_text())


def _tracked() -> set[str]:
    out = subprocess.run(
        ["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True
    ).stdout
    return set(out.splitlines())


def test_every_carried_path_is_a_tracked_regular_file() -> None:
    tracked = _tracked()
    bad = [
        p
        for p in REVIEW["start_execution_review"]["carry"]
        if p not in tracked or (ROOT / p).is_symlink() or not (ROOT / p).is_file()
    ]
    assert bad == []


def test_every_mod_file_but_its_tests_is_carried() -> None:
    carried = set(REVIEW["start_execution_review"]["carry"])
    tracked = _tracked()
    mod_files = {p for p in tracked if p.startswith("cockpit/mod/")}
    # nanolize refuses a test file in carry: tests stay the verifier's.
    tests = {p for p in mod_files if p.endswith(".test.ts")}
    assert tests and mod_files - tests - carried == set()
    assert tests & carried == set()


def test_post_delivery_checks_pass_on_the_original() -> None:
    failed = [
        argv
        for argv in REVIEW["post_delivery_checks"]
        if subprocess.run(argv, cwd=ROOT).returncode
    ]
    assert failed == []


def test_execution_review_checks_have_valid_shape() -> None:
    start = REVIEW["start_execution_review"]
    for group in ("candidate_checks", "installation_checks"):
        checks = start[group]
        assert checks, f"{group} must not be empty"
        names = [c["name"] for c in checks]
        assert all(isinstance(n, str) and n for n in names)
        assert len(names) == len(set(names)), f"duplicate check names in {group}"
        for check in checks:
            argv = check["argv"]
            assert isinstance(argv, list) and argv
            assert all(isinstance(arg, str) and arg for arg in argv)
            assert isinstance(check["timeout"], int) and check["timeout"] > 0
