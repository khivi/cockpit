import json
import os
import re
import time

import pytest

from cockpit.lib import templates, transcript, version

SLOTS = {
    "plan_tail": set(),
    "linear": {"branch", "identifier", "plan_tail"},
    "jira": {"branch", "identifier", "plan_tail"},
    "github_issue": {"branch", "issue_ref", "view_cmd", "plan_tail"},
    "slack_fetch": {"branch", "url", "plan_tail"},
    "slack_context": {"branch", "url", "plan_tail"},
    "trello": {"branch", "url", "plan_tail"},
    "plan_only": {"branch", "source_block", "tickets_block"},
    "review": {"lead", "context"},
    "review_prose": set(),
    "command_seed": {"command", "context", "plan_tail"},
    "actions": {"branch", "source", "conclusion", "head_branch", "run_url",
                "related_pr_block", "log_cmd", "plan_tail"},
    "pr": {"number", "title", "branch", "author", "url", "action", "authority"},
    "pr_authority": set(),
    "pr_action_comments": {"unaddressed"},
    "pr_action_changes_requested": set(),
    "pr_action_ci": {"number"},
    "pr_action_conflicts": set(),
    "pr_action_approved": set(),
    "pr_action_clean": set(),
    "orphan": {"short", "branch"},
}


@pytest.mark.parametrize("name", sorted(SLOTS))
def test_every_template_ships_and_renders(name):
    out = templates.render(name, **{s: f"<{s}>" for s in SLOTS[name]})
    assert out
    assert "{" not in out and "}" not in out
    for s in SLOTS[name]:
        assert f"<{s}>" in out


def test_missing_slot_and_unknown_template_raise():
    with pytest.raises(KeyError):
        templates.render("linear", branch="b", identifier="PE-1")
    with pytest.raises(FileNotFoundError):
        templates.render("does_not_exist")


def test_running_version_is_numeric_dotted():
    v = version.running_version()
    assert re.match(r"^\d+\.\d+\.\d+", v)
    assert version.running_version() == v


def test_transcript_without_project_dir_cannot_be_told(tmp_path):
    cwd = tmp_path / "wt"
    cwd.mkdir()
    assert transcript.turn_in_flight(cwd) is None
    assert transcript.submitted_body(cwd, "hello there") is None
    assert transcript.turns_since(cwd, 0.0) == []


def test_has_conversation_true_for_any_age_jsonl(tmp_path):
    cwd = tmp_path / "worktree"
    cwd.mkdir()
    projects = tmp_path / "projects"
    assert transcript.has_conversation(cwd, projects) is False
    slug = re.sub(r"[^A-Za-z0-9]", "-", str(cwd.resolve()))
    proj = projects / slug
    proj.mkdir(parents=True)
    (proj / "notes.txt").write_text("x", encoding="utf-8")
    assert transcript.has_conversation(cwd, projects) is False
    old = proj / "s1.jsonl"
    old.write_text(json.dumps({"type": "user"}) + "\n", encoding="utf-8")
    aged = time.time() - 10 * transcript.LIVE_WINDOW_SECONDS
    os.utime(old, (aged, aged))
    assert transcript.has_conversation(cwd, projects) is True
    assert transcript.has_conversation(tmp_path / "other", projects) is False
