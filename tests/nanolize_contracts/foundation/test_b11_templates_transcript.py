import os
import re
from pathlib import Path

import pytest

from cockpit.lib import templates, transcript

NAMES = [
    "plan_tail",
    "linear",
    "jira",
    "github_issue",
    "slack_fetch",
    "slack_context",
    "trello",
    "plan_only",
    "review",
    "review_prose",
    "command_seed",
    "actions",
    "pr",
    "pr_authority",
    "pr_action_comments",
    "pr_action_changes_requested",
    "pr_action_ci",
    "pr_action_conflicts",
    "pr_action_approved",
    "pr_action_clean",
    "orphan",
]


@pytest.mark.parametrize("name", NAMES)
def test_every_template_is_loadable(name):
    # Missing slots raise KeyError; a missing file raises FileNotFoundError.
    try:
        out = templates.render(name)
    except KeyError as exc:
        slot = exc.args[0]
        assert isinstance(slot, str) and slot
        return
    assert isinstance(out, str)
    assert "{" not in out


def test_unknown_template_raises():
    with pytest.raises(FileNotFoundError):
        templates.render("does_not_exist")


def test_missing_slot_raises_loudly():
    with pytest.raises(KeyError):
        templates.render("linear", branch="b", identifier="PE-1")


def test_repeated_render_is_stable():
    a = templates.render("plan_tail")
    assert templates.render("plan_tail") == a
    assert a == a.rstrip("\n")


def test_has_conversation_true_for_any_age_jsonl(tmp_path):
    cwd = tmp_path / "worktree"
    cwd.mkdir()
    projects = tmp_path / "projects"
    assert transcript.has_conversation(cwd, projects) is False
    slug = re.sub(r"[^A-Za-z0-9]", "-", str(Path(cwd).resolve()))
    proj = projects / slug
    proj.mkdir(parents=True)
    (proj / "notes.txt").write_text("x", encoding="utf-8")
    assert transcript.has_conversation(cwd, projects) is False
    old = proj / "s1.jsonl"
    old.write_text("{}\n", encoding="utf-8")
    aged = old.stat().st_mtime - 10 * transcript.LIVE_WINDOW_SECONDS
    os.utime(old, (aged, aged))
    assert transcript.has_conversation(cwd, projects) is True
    assert transcript.has_conversation(tmp_path / "other", projects) is False
