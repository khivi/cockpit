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


def test_every_slash_command_template_is_carried() -> None:
    carried = set(REVIEW["start_execution_review"]["carry"])
    templates = {p for p in _tracked() if p.startswith("cockpit/claude_commands/")}
    assert templates - carried == set()


def test_post_delivery_checks_pass_on_the_original() -> None:
    failed = [
        argv
        for argv in REVIEW["post_delivery_checks"]
        if subprocess.run(argv, cwd=ROOT).returncode
    ]
    assert failed == []
