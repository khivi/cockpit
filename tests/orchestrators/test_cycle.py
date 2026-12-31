"""Tests for cockpit/orchestrators/cycle.py.

Sections:
  - _resolve_skill_prompt / _run_repo_skills: fast/slow skill dispatch.
  - _maybe_autoclose: ordering + dry/error guards (delegates to orchestrators.teardown).
  - _reap_workspace_orphans: gating logic for orphan-workspace cleanup
    (ownership derived from cwd vs registered repos).
"""

from __future__ import annotations

import dataclasses
import importlib
import json
import os
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import ANY, MagicMock, call, patch

import pytest

import cockpit.orchestrators.cycle as cycle
from cockpit.lib.cmux import (
    REVIEW_GROUP_ICON,
    SNOOZE_GROUP_ICON,
    STACK_GROUP_ICON,
    fold_anchor_cwd,
)
from cockpit.lib.gh import ACTIONABLE_ISSUES, PR
from cockpit.lib.git import Worktree
from cockpit.lib.hidden import toggle_hidden
from cockpit.lib.nudges import NudgePref
from cockpit.orchestrators import teardown as teardown_mod
from tests.asserts import read_actions


def _pr(
    branch: str,
    *,
    is_draft: bool = False,
    ci: str = "passed",
    unaddressed: int = 0,
    state: str = "MERGED",
) -> PR:
    """Test helper: build a PR with merged defaults that pass the smart-skip gate."""
    return PR(
        number=1,
        title="t",
        branch=branch,
        url="",
        author="khivi",
        is_draft=is_draft,
        review_decision="APPROVED",
        mergeable="MERGEABLE",
        ci=ci,
        unaddressed=unaddressed,
        total_from_others=0,
        state=state,
    )


# ────────────────────────────────────────────────────────────────────────────
# _resolve_skill_prompt / _run_repo_skills
# ────────────────────────────────────────────────────────────────────────────


def test_resolve_skill_prompt_global(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    skill_dir = tmp_path / ".claude" / "skills" / "my-skill"
    skill_dir.mkdir(parents=True)
    (skill_dir / "skill.md").write_text("# my-skill")
    assert cycle._resolve_skill_prompt("my-skill", tmp_path / "repo") == "/my-skill"


def test_resolve_skill_prompt_repo_local(tmp_path, monkeypatch):
    """A bare-name skill living only in the managed repo's `.claude/skills/`
    resolves against `repo_path` — not cockpit's own plugin tree."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    repo_path = tmp_path / "managed-repo"
    skill_dir = repo_path / ".claude" / "skills" / "repo-skill"
    skill_dir.mkdir(parents=True)
    (skill_dir / "skill.md").write_text("# repo-skill")
    assert cycle._resolve_skill_prompt("repo-skill", repo_path) == "/repo-skill"


def test_resolve_skill_prompt_missing(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    assert cycle._resolve_skill_prompt("nonexistent", tmp_path / "repo") is None


def test_run_repo_skills_fast_runs_subprocess(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    skill_dir = tmp_path / ".claude" / "skills" / "cleanup-worktrees"
    skill_dir.mkdir(parents=True)
    (skill_dir / "skill.md").write_text("# cleanup-worktrees")

    repo_path = tmp_path / "repo"
    repo_path.mkdir()
    repo_entry = {"path": str(repo_path), "fast_skills": ["cleanup-worktrees"]}

    calls: list[tuple] = []
    with patch.object(
        cycle.subprocess, "run", side_effect=lambda *a, **kw: calls.append((a, kw))
    ):
        cycle._run_repo_skills(repo_entry, dry=False, strip_env=(), deny=())

    assert len(calls) == 1
    cmd = calls[0][0][0]
    assert "claude -p" in cmd
    assert "/cleanup-worktrees" in cmd
    assert calls[0][1]["cwd"] == repo_path


@pytest.mark.covers("mod.fast-skill-env~2")
def test_only_the_fast_skill_child_drops_the_workspace_id(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    for name in ("cleanup-worktrees", "nudge-reviewers"):
        d = tmp_path / ".claude" / "skills" / name
        d.mkdir(parents=True)
        (d / "skill.md").write_text(f"# {name}")
    repo_path = tmp_path / "repo"
    repo_path.mkdir()
    repo_entry = {
        "path": str(repo_path),
        "fast_skills": ["cleanup-worktrees"],
        "slow_skills": ["nudge-reviewers"],
    }
    runs: list[str] = []
    with (
        patch.object(
            cycle.subprocess, "run", side_effect=lambda c, **kw: runs.append(c)
        ),
        patch.object(cycle, "workspace_names", return_value={}),
        patch.object(cycle, "spawn_workspace", return_value=None) as spawn,
    ):
        cycle._run_repo_skills(repo_entry, dry=False, strip_env=(), deny=())

    assert "-u 'CMUX_WORKSPACE_ID'" in runs[0]
    assert "-u 'COCKPIT_DELIVER_ID'" in runs[0]
    assert "CMUX_WORKSPACE_ID" not in spawn.call_args.args[2]


def test_run_repo_skills_fast_dry_run(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HOME", str(tmp_path))
    skill_dir = tmp_path / ".claude" / "skills" / "cleanup-worktrees"
    skill_dir.mkdir(parents=True)
    (skill_dir / "skill.md").write_text("# cleanup-worktrees")

    repo_path = tmp_path / "repo"
    repo_path.mkdir()
    repo_entry = {"path": str(repo_path), "fast_skills": ["cleanup-worktrees"]}

    with patch.object(cycle.subprocess, "run") as mock_run:
        cycle._run_repo_skills(repo_entry, dry=True, strip_env=(), deny=())
        mock_run.assert_not_called()

    out = capsys.readouterr().out
    assert "dry" in out and "cleanup-worktrees" in out


def test_run_repo_skills_fast_missing_skill_skips(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HOME", str(tmp_path))
    repo_entry = {"path": str(tmp_path), "fast_skills": ["ghost-skill"]}

    with patch.object(cycle.subprocess, "run") as mock_run:
        cycle._run_repo_skills(repo_entry, dry=False, strip_env=(), deny=())
        mock_run.assert_not_called()

    out = capsys.readouterr().out
    assert "skip" in out and "ghost-skill" in out


def test_run_repo_skills_slow_spawns_workspace(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    skill_dir = tmp_path / ".claude" / "skills" / "nudge-reviewers"
    skill_dir.mkdir(parents=True)
    (skill_dir / "skill.md").write_text("# nudge-reviewers")

    repo_path = tmp_path / "repo"
    repo_path.mkdir()
    repo_entry = {"path": str(repo_path), "slow_skills": ["nudge-reviewers"]}

    spawn_calls: list[tuple] = []
    with (
        patch.object(cycle, "workspace_names", return_value={}),
        patch.object(
            cycle,
            "spawn_workspace",
            side_effect=lambda *a, **kw: spawn_calls.append(a),
        ),
    ):
        cycle._run_repo_skills(repo_entry, dry=False, strip_env=(), deny=())

    assert len(spawn_calls) == 1
    name, cwd, _command = spawn_calls[0]
    assert name == "skill-nudge-reviewers"
    assert cwd == repo_path


@pytest.mark.covers("spawn.requires-mod~2")
def test_run_repo_skills_slow_skips_without_the_mod(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    skill_dir = tmp_path / ".claude" / "skills" / "x"
    skill_dir.mkdir(parents=True)
    (skill_dir / "skill.md").write_text("# x")
    repo_entry = {"path": str(tmp_path), "slow_skills": ["x"]}
    with (
        patch.object(cycle, "mod_missing_for_spawn", return_value=True),
        patch.object(cycle, "workspace_names", return_value={}),
        patch.object(cycle, "spawn_workspace") as spawn,
    ):
        cycle._run_repo_skills(repo_entry, dry=False, strip_env=(), deny=())
    spawn.assert_not_called()


def test_run_repo_skills_slow_idempotent(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    skill_dir = tmp_path / ".claude" / "skills" / "nudge-reviewers"
    skill_dir.mkdir(parents=True)
    (skill_dir / "skill.md").write_text("# nudge-reviewers")

    repo_path = tmp_path / "repo"
    repo_path.mkdir()
    repo_entry = {"path": str(repo_path), "slow_skills": ["nudge-reviewers"]}

    with (
        patch.object(
            cycle, "workspace_names", return_value={"ws:1": "skill-nudge-reviewers"}
        ),
        patch.object(cycle, "spawn_workspace") as mock_spawn,
    ):
        cycle._run_repo_skills(repo_entry, dry=False, strip_env=(), deny=())
        mock_spawn.assert_not_called()


def test_run_repo_skills_empty_config(tmp_path):
    repo_entry = {"path": str(tmp_path)}
    with patch.object(cycle.subprocess, "run") as mock_run:
        cycle._run_repo_skills(repo_entry, dry=False, strip_env=(), deny=())
        mock_run.assert_not_called()


def _slow_skill_repo(tmp_path, monkeypatch, name="nudge-reviewers"):
    monkeypatch.setenv("HOME", str(tmp_path))
    skill_dir = tmp_path / ".claude" / "skills" / name
    skill_dir.mkdir(parents=True)
    (skill_dir / "skill.md").write_text(f"# {name}")
    repo_path = tmp_path / "repo"
    repo_path.mkdir()
    return repo_path, {"path": str(repo_path), "slow_skills": [name]}


def test_run_repo_skills_slow_missing_skill_skips(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HOME", str(tmp_path))
    repo_entry = {"path": str(tmp_path), "slow_skills": ["ghost-skill"]}

    with (
        patch.object(cycle, "workspace_names", return_value={}),
        patch.object(cycle, "spawn_workspace") as mock_spawn,
    ):
        cycle._run_repo_skills(repo_entry, dry=False, strip_env=(), deny=())
        mock_spawn.assert_not_called()

    out = capsys.readouterr().out
    assert "skip slow_skill" in out.replace("\x1b[33m", "").replace("\x1b[0m", "")
    assert "ghost-skill" in out


def test_run_repo_skills_slow_dry_run_spawns_nothing(tmp_path, monkeypatch, capsys):
    _repo_path, repo_entry = _slow_skill_repo(tmp_path, monkeypatch)

    with (
        patch.object(cycle, "workspace_names", return_value={}),
        patch("cockpit.lib.cmux.split_prompt_prefix", return_value=("/x", "body")),
        patch.object(cycle, "spawn_workspace") as mock_spawn,
        patch.object(cycle, "deliver_followup") as mock_follow,
    ):
        cycle._run_repo_skills(repo_entry, dry=True, strip_env=(), deny=())
        mock_spawn.assert_not_called()
        mock_follow.assert_not_called()

    out = capsys.readouterr().out
    assert "dry: spawn workspace 'skill-nudge-reviewers'" in out
    assert "followup 'body'" in out


def test_run_repo_skills_slow_delivers_followup(tmp_path, monkeypatch):
    repo_path, repo_entry = _slow_skill_repo(tmp_path, monkeypatch)

    with (
        patch.object(cycle, "workspace_names", return_value={}),
        patch("cockpit.lib.cmux.split_prompt_prefix", return_value=("/x", "body")),
        patch.object(cycle, "spawn_workspace", return_value="workspace:7") as spawn,
        patch.object(cycle, "deliver_followup") as follow,
    ):
        cycle._run_repo_skills(repo_entry, dry=False, strip_env=(), deny=())

    spawn.assert_called_once_with("skill-nudge-reviewers", repo_path, ANY)
    follow.assert_called_once_with("workspace:7", "body", tag="skill", deliver_id=None)


def test_run_repo_skills_slow_on_cmux_queues_the_prefix_too(tmp_path, monkeypatch):
    _repo_path, repo_entry = _slow_skill_repo(tmp_path, monkeypatch)

    with (
        patch.object(cycle, "workspace_names", return_value={}),
        patch("cockpit.lib.cmux.tool.is_cmux", return_value=True),
        patch("cockpit.lib.cmux.split_prompt_prefix", return_value=("/x", "body")),
        patch.object(cycle, "spawn_workspace", return_value="workspace:7") as spawn,
        patch.object(cycle, "set_session_color"),
        patch.object(cycle, "deliver_followup") as follow,
    ):
        cycle._run_repo_skills(repo_entry, dry=False, strip_env=(), deny=())

    assert spawn.call_args.args[2] == "claude"
    assert [c.args[1] for c in follow.call_args_list] == ["/x", "body"]


@pytest.mark.covers("spawn.cmux-seed-order~2")
def test_run_repo_skills_slow_on_limux_queues_under_the_spawn_id(tmp_path, monkeypatch):
    _repo_path, repo_entry = _slow_skill_repo(tmp_path, monkeypatch)
    repo_entry["sidebar_color"] = "Teal"

    with (
        patch.object(cycle, "workspace_names", return_value={}),
        patch("cockpit.lib.cmux.tool.resolve_tool", return_value="limux"),
        patch("cockpit.lib.cmux.split_prompt_prefix", return_value=("/x", "body")),
        patch.object(cycle, "spawn_workspace", return_value="workspace:7") as spawn,
        patch.object(cycle, "set_session_color") as color,
        patch.object(cycle, "deliver_followup") as follow,
    ):
        cycle._run_repo_skills(repo_entry, dry=False, strip_env=(), deny=())

    deliver_id = color.call_args.kwargs["deliver_id"]
    assert spawn.call_args.args[2] == f"env COCKPIT_DELIVER_ID='{deliver_id}' claude"
    assert [(c.args[1], c.kwargs["deliver_id"]) for c in follow.call_args_list] == [
        ("/x", deliver_id),
        ("body", deliver_id),
    ]


def test_run_repo_skills_slow_no_followup_when_spawn_fails(tmp_path, monkeypatch):
    _repo_path, repo_entry = _slow_skill_repo(tmp_path, monkeypatch)

    with (
        patch.object(cycle, "workspace_names", return_value={}),
        patch("cockpit.lib.cmux.split_prompt_prefix", return_value=("/x", "body")),
        patch.object(cycle, "spawn_workspace", return_value=None),
        patch.object(cycle, "deliver_followup") as follow,
    ):
        cycle._run_repo_skills(repo_entry, dry=False, strip_env=(), deny=())

    follow.assert_not_called()


def test_run_repo_skills_slow_cmux_unavailable_returns_early(tmp_path, monkeypatch):
    _repo_path, repo_entry = _slow_skill_repo(tmp_path, monkeypatch)

    with (
        patch.object(cycle, "workspace_names", side_effect=cycle.CmuxUnavailable("x")),
        patch.object(cycle, "spawn_workspace") as mock_spawn,
    ):
        cycle._run_repo_skills(repo_entry, dry=False, strip_env=(), deny=())
        mock_spawn.assert_not_called()


# ────────────────────────────────────────────────────────────────────────────
# _maybe_autoclose: cmux workspace MUST close before worktree removal,
# otherwise the cwd is yanked out from under a live Claude Code session and
# every Stop/PreToolUse hook fails with ENOENT.
# ────────────────────────────────────────────────────────────────────────────


def test_cmux_close_runs_before_remove_worktree(tmp_path):
    wt_path = tmp_path / "repo-feat"
    wt_path.mkdir()
    wt = Worktree(path=wt_path, branch="khivi/feat", dirty_count=0)

    calls: list[str] = []

    def fake_cmux_close(ref):
        calls.append("cmux_close")
        return True

    def fake_remove(repo_path, path, **kwargs):
        calls.append("remove_worktree")
        return True, ""

    with (
        patch.object(
            teardown_mod,
            "cmux_close_workspace_best_effort",
            side_effect=fake_cmux_close,
        ),
        patch.object(teardown_mod, "remove_worktree", side_effect=fake_remove),
        patch.object(teardown_mod, "delete_pr_caches_for_branch"),
        patch.object(teardown_mod, "worktrees", return_value=[]),
        patch.object(teardown_mod, "ff_default_branch_worktrees", return_value=[]),
        patch.object(cycle, "is_ancestor", return_value=True),
    ):
        cycle._maybe_autoclose(
            repo_path=tmp_path,
            repo_name="testrepo",
            wts=[wt],
            merged_branches={"khivi/feat": "deadbeef"},
            cwds={"ws-ref": wt_path},
            prs=[_pr("khivi/feat")],
            dry=False,
        )

    assert calls == [
        "cmux_close",
        "remove_worktree",
    ], f"cmux workspace must close before worktree removal; got {calls}"


def test_autoclose_dry_run_calls_neither(tmp_path):
    wt_path = tmp_path / "repo-feat"
    wt_path.mkdir()
    wt = Worktree(path=wt_path, branch="khivi/feat", dirty_count=0)

    with (
        patch.object(teardown_mod, "cmux_close_workspace_best_effort") as close_mock,
        patch.object(teardown_mod, "remove_worktree") as remove_mock,
        patch.object(teardown_mod, "delete_pr_caches_for_branch"),
        patch.object(cycle, "is_ancestor", return_value=True),
    ):
        cycle._maybe_autoclose(
            repo_path=tmp_path,
            repo_name="testrepo",
            wts=[wt],
            merged_branches={"khivi/feat": "deadbeef"},
            cwds={"ws-ref": wt_path},
            prs=[_pr("khivi/feat")],
            dry=True,
        )

    close_mock.assert_not_called()
    remove_mock.assert_not_called()


def _autoclose_merged(tmp_path):
    """Run `_maybe_autoclose` on one clean merged worktree (PR #1); return the
    `_teardown_worktree` mock."""
    wt_path = tmp_path / "repo-feat"
    wt_path.mkdir()
    wt = Worktree(path=wt_path, branch="khivi/feat", dirty_count=0)
    with (
        patch.object(cycle, "_teardown_worktree") as teardown_mock,
        patch.object(cycle, "is_ancestor", return_value=True),
        patch.object(cycle, "has_unique_commits", return_value=False),
    ):
        cycle._maybe_autoclose(
            repo_path=tmp_path,
            repo_name="testrepo",
            wts=[wt],
            merged_branches={"khivi/feat": "deadbeef"},
            cwds={},
            prs=[_pr("khivi/feat")],
            dry=False,
        )
    return teardown_mock


@pytest.mark.covers("cycle.autoclose.mute-no-hold~1")
@pytest.mark.covers("teardown.prefs-do-not-hold~1")
@pytest.mark.parametrize(
    "pref",
    [None, NudgePref(muted=True), NudgePref(snoozed=True, wake_on="0|")],
    ids=["no-pref", "muted", "snoozed"],
)
def test_autoclose_tears_down_regardless_of_nudge_prefs(tmp_path, pref):
    wt_path = tmp_path / "repo-feat"
    wt_path.mkdir()
    pr = _pr("khivi/feat")
    ctx = dataclasses.replace(
        _stub_repo_cycle(tmp_path),
        wts=[Worktree(path=wt_path, branch="khivi/feat", dirty_count=0)],
        prs=[pr],
        merged_branches={"khivi/feat": "deadbeef"},
        prefs={} if pref is None else {pr.number: pref},
    )
    with (
        patch.object(cycle, "_teardown_worktree") as teardown_mock,
        patch.object(cycle, "is_ancestor", return_value=True),
        patch.object(cycle, "has_unique_commits", return_value=False),
        patch.object(cycle, "_reap_branch_refs"),
    ):
        cycle._reconcile_worktree_lifecycle(ctx, dry=False)
    teardown_mock.assert_called_once()


def _autoclose_with_session(tmp_path, reason):
    """Run `_maybe_autoclose` on one clean merged worktree whose workspace's
    rest verdict is `reason`; return the `_teardown_worktree` mock."""
    wt_path = tmp_path / "repo-feat"
    wt_path.mkdir()
    wt = Worktree(path=wt_path, branch="khivi/feat", dirty_count=0)
    with (
        patch.object(cycle, "_teardown_worktree") as teardown_mock,
        patch.object(cycle, "is_ancestor", return_value=True),
        patch.object(cycle, "has_unique_commits", return_value=False),
        patch.object(cycle, "apply_devdone_pill"),
        patch.object(cycle, "rest_skip_reason", return_value=reason),
    ):
        cycle._maybe_autoclose(
            repo_path=tmp_path,
            repo_name="testrepo",
            wts=[wt],
            merged_branches={"khivi/feat": "deadbeef"},
            cwds={"workspace:1": wt_path},
            prs=[_pr("khivi/feat")],
            dry=False,
        )
    return teardown_mock


@pytest.mark.covers("cycle.autoclose.busy-defers~1")
@pytest.mark.covers("teardown.busy-defers~1")
@pytest.mark.parametrize("reason", ["mid-turn", "awaiting permission"])
def test_autoclose_defers_while_session_busy(tmp_path, capsys, reason):
    _autoclose_with_session(tmp_path, reason).assert_not_called()
    assert f"deferred ({reason})" in capsys.readouterr().out


@pytest.mark.covers("teardown.busy-defers~1")
@pytest.mark.parametrize(
    "reason",
    [None, "not at rest (no Claude session)", "not at rest (Needs input)", "parked"],
)
def test_autoclose_tears_down_when_session_not_busy(tmp_path, reason):
    _autoclose_with_session(tmp_path, reason).assert_called_once()


def test_autoclose_remove_failure_still_closes_cmux_and_skips_cache_delete(tmp_path):
    """If remove_worktree fails, cmux close has already run (correct), and
    we skip delete_pr_caches_for_branch (preserves prior gating behavior)."""
    wt_path = tmp_path / "repo-feat"
    wt_path.mkdir()
    wt = Worktree(path=wt_path, branch="khivi/feat", dirty_count=0)

    with (
        patch.object(teardown_mod, "cmux_close_workspace_best_effort") as close_mock,
        patch.object(teardown_mod, "remove_worktree", return_value=(False, "boom")),
        patch.object(teardown_mod, "delete_pr_caches_for_branch") as cache_mock,
        patch.object(cycle, "is_ancestor", return_value=True),
    ):
        cycle._maybe_autoclose(
            repo_path=tmp_path,
            repo_name="testrepo",
            wts=[wt],
            merged_branches={"khivi/feat": "deadbeef"},
            cwds={"ws-ref": wt_path},
            prs=[_pr("khivi/feat")],
            dry=False,
        )

    close_mock.assert_called_once()
    cache_mock.assert_not_called()


# ────────────────────────────────────────────────────────────────────────────
# Smart-skip: don't autoclose merged worktrees whose PR signals the author
# may still want to revisit (draft / CI not passing / unaddressed threads).
# Authoritative merge signal is `gh pr list --state merged`; teardown is then
# gated by `is_ancestor` (merge head still reachable from HEAD) so a reused
# branch name is kept while a squash-merge + pull-main worktree still reaps.
# ────────────────────────────────────────────────────────────────────────────


@pytest.mark.covers("cycle.autoclose.holds~1")
@pytest.mark.parametrize(
    "pr_kwargs,reason",
    [
        ({"is_draft": True}, "draft"),
        ({"ci": "failed:1"}, "ci=failed"),
        ({"ci": "pending"}, "ci=pending"),
        ({"unaddressed": 2}, "unaddressed"),
    ],
)
def test_autoclose_smart_skip_on_pr_signals(tmp_path, pr_kwargs, reason):
    """Skip teardown when the PR carries draft/CI/unaddressed signals."""
    wt_path = tmp_path / "repo-feat"
    wt_path.mkdir()
    wt = Worktree(path=wt_path, branch="khivi/feat", dirty_count=0)

    with (
        patch.object(teardown_mod, "cmux_close_workspace_best_effort") as close_mock,
        patch.object(teardown_mod, "remove_worktree") as remove_mock,
        patch.object(teardown_mod, "delete_pr_caches_for_branch"),
        patch.object(cycle, "is_ancestor", return_value=True),
    ):
        cycle._maybe_autoclose(
            repo_path=tmp_path,
            repo_name="testrepo",
            wts=[wt],
            merged_branches={"khivi/feat": "deadbeef"},
            cwds={"ws-ref": wt_path},
            prs=[_pr("khivi/feat", **pr_kwargs)],
            dry=False,
        )

    close_mock.assert_not_called(), f"expected skip on {reason}"
    remove_mock.assert_not_called(), f"expected skip on {reason}"


@pytest.mark.covers("cycle.autoclose.holds~1")
def test_autoclose_skips_branch_reused_for_an_open_pr(tmp_path):
    """A branch reused after its old PR merged still descends from the recorded
    merge head, so `_is_post_merge_stale` says stale — but its new PR is OPEN.
    Tearing it down fights `_spawn_missing_workspaces`, which re-creates the
    worktree next cycle (a spawn/teardown loop)."""
    wt_path = tmp_path / "repo-feat"
    wt_path.mkdir()
    wt = Worktree(path=wt_path, branch="khivi/feat", dirty_count=0)

    with (
        patch.object(teardown_mod, "cmux_close_workspace_best_effort") as close_mock,
        patch.object(teardown_mod, "remove_worktree") as remove_mock,
        patch.object(teardown_mod, "delete_pr_caches_for_branch"),
        patch.object(cycle, "is_ancestor", return_value=True),
    ):
        cycle._maybe_autoclose(
            repo_path=tmp_path,
            repo_name="testrepo",
            wts=[wt],
            merged_branches={"khivi/feat": "deadbeef"},
            cwds={"ws-ref": wt_path},
            prs=[_pr("khivi/feat", state="OPEN")],
            dry=False,
        )

    close_mock.assert_not_called()
    remove_mock.assert_not_called()


def _git_out(repo: Path, *args: str) -> str:
    import subprocess

    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@t",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@t",
    }
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
        env=env,
    ).stdout.strip()


def _commit(repo: Path, name: str) -> str:
    (repo / name).write_text(name)
    _git_out(repo, "add", name)
    _git_out(repo, "commit", "-q", "-m", name)
    return _git_out(repo, "rev-parse", "HEAD")


@pytest.mark.covers("teardown.autoclose-behind~1")
def test_post_merge_stale_when_worktree_is_behind_merged_head(cockpit_repo):
    """A coworker review worktree that never pulled the author's later pushes
    is behind the merge head; it must still read as merged so autoclose runs."""
    repo = cockpit_repo.repo
    _git_out(repo, "checkout", "-q", "-b", "dev/feat")
    behind = _commit(repo, "first")
    merge_head = _commit(repo, "pushed-later")
    _git_out(repo, "reset", "-q", "--hard", behind)
    wt = Worktree(path=repo, branch="dev/feat", dirty_count=0)

    assert cycle._is_post_merge_stale(wt, {"dev/feat": merge_head}) is True
    assert (
        cycle._is_reused_branch_merge(
            wt, dataclasses.replace(_pr("dev/feat"), head_oid=merge_head)
        )
        is False
    )


@pytest.mark.covers("teardown.autoclose-behind~1")
def test_post_merge_stale_false_for_branch_reused_on_new_commits(cockpit_repo):
    repo = cockpit_repo.repo
    _git_out(repo, "checkout", "-q", "-b", "dev/feat")
    merge_head = _commit(repo, "merged-work")
    _git_out(repo, "checkout", "-q", "main")
    _git_out(repo, "branch", "-D", "dev/feat")
    _git_out(repo, "checkout", "-q", "-b", "dev/feat")
    _commit(repo, "new-work")
    wt = Worktree(path=repo, branch="dev/feat", dirty_count=0)

    assert cycle._is_post_merge_stale(wt, {"dev/feat": merge_head}) is False


def test_autoclose_fires_when_no_pr_in_list(tmp_path):
    """A merged branch with no PR object (e.g. coworker's merged-and-fetched
    branch not in our self-relevant list) still autocloses."""
    wt_path = tmp_path / "repo-feat"
    wt_path.mkdir()
    wt = Worktree(path=wt_path, branch="khivi/feat", dirty_count=0)

    with (
        patch.object(teardown_mod, "cmux_close_workspace_best_effort") as close_mock,
        patch.object(teardown_mod, "remove_worktree", return_value=(True, "")),
        patch.object(teardown_mod, "delete_pr_caches_for_branch"),
        patch.object(teardown_mod, "worktrees", return_value=[]),
        patch.object(teardown_mod, "ff_default_branch_worktrees", return_value=[]),
        patch.object(cycle, "is_ancestor", return_value=True),
    ):
        cycle._maybe_autoclose(
            repo_path=tmp_path,
            repo_name="testrepo",
            wts=[wt],
            merged_branches={"khivi/feat": "deadbeef"},
            cwds={"ws-ref": wt_path},
            prs=[],
            dry=False,
        )

    close_mock.assert_called_once()


@pytest.mark.covers("cycle.autoclose.squash-pulled~1")
def test_autoclose_reaps_when_merge_head_still_reachable(tmp_path):
    """Squash-merge + pull-main case (#98 invariant, stated correctly).

    A worktree that squash-merged then pulled main on top has a HEAD that
    advanced past the merge head — so a `count_commits_since == 0` gate would
    wrongly skip it forever. But the merge head is still an *ancestor* of HEAD,
    so the reachability gate (`is_ancestor`) keeps reaping it. The gate consults
    the commit graph; what it must not do is require HEAD == merge head.
    """
    wt_path = tmp_path / "repo-feat"
    wt_path.mkdir()
    wt = Worktree(path=wt_path, branch="khivi/feat", dirty_count=0)

    with (
        patch.object(teardown_mod, "cmux_close_workspace_best_effort") as close_mock,
        patch.object(teardown_mod, "remove_worktree", return_value=(True, "")),
        patch.object(teardown_mod, "delete_pr_caches_for_branch"),
        patch.object(teardown_mod, "worktrees", return_value=[]),
        patch.object(teardown_mod, "ff_default_branch_worktrees", return_value=[]),
        patch.object(cycle, "is_ancestor", return_value=True),
    ):
        cycle._maybe_autoclose(
            repo_path=tmp_path,
            repo_name="testrepo",
            wts=[wt],
            merged_branches={"khivi/feat": "deadbeef"},
            cwds={"ws-ref": wt_path},
            prs=[_pr("khivi/feat")],
            dry=False,
        )

    close_mock.assert_called_once()


# ────────────────────────────────────────────────────────────────────────────
# delete_branch gating: the merged-feature path also deletes the local branch
# ref, but only when HEAD sits exactly at the merge head (no post-merge local
# commits the ref is the last copy of). The main-sibling path never deletes.
# ────────────────────────────────────────────────────────────────────────────


def test_autoclose_sets_delete_branch_when_head_at_merge_head(tmp_path):
    wt_path = tmp_path / "repo-feat"
    wt_path.mkdir()
    wt = Worktree(path=wt_path, branch="khivi/feat", dirty_count=0)

    with (
        patch.object(cycle, "teardown") as td_mock,
        patch.object(cycle, "is_ancestor", return_value=True),
        patch.object(cycle, "has_unique_commits", return_value=False) as huc_mock,
    ):
        cycle._maybe_autoclose(
            repo_path=tmp_path,
            repo_name="testrepo",
            wts=[wt],
            merged_branches={"khivi/feat": "deadbeef"},
            cwds={"ws-ref": wt_path},
            prs=[_pr("khivi/feat")],
            dry=False,
        )

    huc_mock.assert_called_once_with(wt_path, "deadbeef")
    req = td_mock.call_args[0][0]
    assert req.delete_branch is True
    assert req.branch == "khivi/feat"


@pytest.mark.covers("cycle.autoclose.branch-kept-with-work~1")
def test_autoclose_keeps_branch_when_post_merge_commits_exist(tmp_path):
    """HEAD advanced past the merge head with new local commits — the worktree
    still reaps (merge head is an ancestor) but the branch ref is preserved so
    the unlanded work stays recoverable."""
    wt_path = tmp_path / "repo-feat"
    wt_path.mkdir()
    wt = Worktree(path=wt_path, branch="khivi/feat", dirty_count=0)

    with (
        patch.object(cycle, "teardown") as td_mock,
        patch.object(cycle, "is_ancestor", return_value=True),
        patch.object(cycle, "has_unique_commits", return_value=True),
    ):
        cycle._maybe_autoclose(
            repo_path=tmp_path,
            repo_name="testrepo",
            wts=[wt],
            merged_branches={"khivi/feat": "deadbeef"},
            cwds={"ws-ref": wt_path},
            prs=[_pr("khivi/feat")],
            dry=False,
        )

    req = td_mock.call_args[0][0]
    assert req.delete_branch is False


def test_autoclose_main_sibling_never_deletes_branch(tmp_path):
    """The orphan main-sibling teardown path must never delete `main`."""
    wt_path = tmp_path / "ex-feat"
    wt_path.mkdir()
    wt = Worktree(
        path=wt_path, branch="main", dirty_count=0, unlanded=0, is_primary=False
    )

    with (
        patch.object(cycle, "teardown") as td_mock,
        patch.object(cycle, "has_unique_commits") as huc_mock,
    ):
        cycle._maybe_autoclose(
            repo_path=tmp_path,
            repo_name="testrepo",
            wts=[wt],
            merged_branches={},
            cwds={"ws-ref": wt_path},
            prs=[],
            dry=False,
        )

    req = td_mock.call_args[0][0]
    assert req.delete_branch is False
    huc_mock.assert_not_called()


@pytest.mark.covers("cycle.autoclose.reused-lineage~1")
def test_autoclose_keeps_reused_branch_name(tmp_path):
    """Regression for the #81 nuke: a branch name reused after its old PR merged.

    `merged_branches` still lists the branch (the old merge's headRefOid), but
    the freshly re-created worktree's HEAD is on a different lineage, so the
    merge head is NOT an ancestor of HEAD. The worktree must survive — tearing
    it down nukes a workspace the user created moments earlier.
    """
    wt_path = tmp_path / "repo-todo"
    wt_path.mkdir()
    wt = Worktree(path=wt_path, branch="khivi/todo", dirty_count=0)

    with (
        patch.object(teardown_mod, "cmux_close_workspace_best_effort") as close_mock,
        patch.object(teardown_mod, "remove_worktree") as remove_mock,
        patch.object(teardown_mod, "delete_pr_caches_for_branch"),
        patch.object(cycle, "is_ancestor", return_value=False) as ancestor_mock,
    ):
        cycle._maybe_autoclose(
            repo_path=tmp_path,
            repo_name="testrepo",
            wts=[wt],
            merged_branches={"khivi/todo": "979e571"},
            cwds={"ws-ref": wt_path},
            prs=[],
            dry=False,
        )

    # The reachability gate must actually be consulted — otherwise the no-teardown
    # assertions could pass vacuously if the branch never reached the gate.
    ancestor_mock.assert_called_once_with(wt_path, "979e571")
    close_mock.assert_not_called()
    remove_mock.assert_not_called()


@pytest.mark.covers("cycle.autoclose.holds~1")
def test_autoclose_skips_dirty_even_with_clean_pr(tmp_path):
    """Uncommitted local work still wins over a clean merged PR."""
    wt_path = tmp_path / "repo-feat"
    wt_path.mkdir()
    wt = Worktree(path=wt_path, branch="khivi/feat", dirty_count=3)

    with (
        patch.object(teardown_mod, "cmux_close_workspace_best_effort") as close_mock,
        patch.object(teardown_mod, "remove_worktree") as remove_mock,
        patch.object(teardown_mod, "delete_pr_caches_for_branch"),
        patch.object(cycle, "is_ancestor", return_value=True),
    ):
        cycle._maybe_autoclose(
            repo_path=tmp_path,
            repo_name="testrepo",
            wts=[wt],
            merged_branches={"khivi/feat": "deadbeef"},
            cwds={"ws-ref": wt_path},
            prs=[_pr("khivi/feat")],
            dry=False,
        )

    close_mock.assert_not_called()
    remove_mock.assert_not_called()


@pytest.mark.covers("cycle.autoclose.holds~1")
@pytest.mark.covers("teardown.locked-holds~1")
def test_autoclose_skips_locked_worktree(tmp_path, capsys):
    wt_path = tmp_path / "repo-feat"
    wt_path.mkdir()
    wt = Worktree(path=wt_path, branch="khivi/feat", locked=True)

    with (
        patch.object(teardown_mod, "cmux_close_workspace_best_effort") as close_mock,
        patch.object(teardown_mod, "remove_worktree") as remove_mock,
        patch.object(teardown_mod, "delete_pr_caches_for_branch"),
        patch.object(cycle, "is_ancestor", return_value=True),
    ):
        cycle._maybe_autoclose(
            repo_path=tmp_path,
            repo_name="testrepo",
            wts=[wt],
            merged_branches={"khivi/feat": "deadbeef"},
            cwds={"ws-ref": wt_path},
            prs=[_pr("khivi/feat")],
            dry=False,
        )

    close_mock.assert_not_called()
    remove_mock.assert_not_called()
    assert "skipped (locked) repo-feat" in capsys.readouterr().out


def test_autoclose_clears_devdone_pill_when_skipped_dirty(tmp_path):
    """A merged worktree whose teardown is skipped (dirty/mid-turn) must still
    clear any `devdone=` pill — the PR has left the tracked open-PR set, so
    `_track_dev_done` will never run again to clear it. Regression: a `devdone`
    pill stranded forever on a merged-but-running workspace.
    """
    wt_path = tmp_path / "repo-feat"
    wt_path.mkdir()
    wt = Worktree(path=wt_path, branch="khivi/feat", dirty_count=3)

    with (
        patch.object(teardown_mod, "cmux_close_workspace_best_effort") as close_mock,
        patch.object(teardown_mod, "remove_worktree") as remove_mock,
        patch.object(teardown_mod, "delete_pr_caches_for_branch"),
        patch.object(cycle, "is_ancestor", return_value=True),
        patch.object(cycle, "apply_devdone_pill") as devdone_mock,
    ):
        cycle._maybe_autoclose(
            repo_path=tmp_path,
            repo_name="testrepo",
            wts=[wt],
            merged_branches={"khivi/feat": "deadbeef"},
            cwds={"ws-ref": wt_path},
            prs=[_pr("khivi/feat")],
            dry=False,
        )

    close_mock.assert_not_called()
    remove_mock.assert_not_called()
    devdone_mock.assert_called_once_with("ws-ref", None)


def test_autoclose_dry_run_does_not_clear_devdone_pill(tmp_path):
    """Dry runs never mutate pills — the devdone= clear is gated on `not dry`."""
    wt_path = tmp_path / "repo-feat"
    wt_path.mkdir()
    wt = Worktree(path=wt_path, branch="khivi/feat", dirty_count=3)

    with (
        patch.object(teardown_mod, "cmux_close_workspace_best_effort"),
        patch.object(teardown_mod, "remove_worktree"),
        patch.object(teardown_mod, "delete_pr_caches_for_branch"),
        patch.object(cycle, "is_ancestor", return_value=True),
        patch.object(cycle, "apply_devdone_pill") as devdone_mock,
    ):
        cycle._maybe_autoclose(
            repo_path=tmp_path,
            repo_name="testrepo",
            wts=[wt],
            merged_branches={"khivi/feat": "deadbeef"},
            cwds={"ws-ref": wt_path},
            prs=[_pr("khivi/feat")],
            dry=True,
        )

    devdone_mock.assert_not_called()


# ────────────────────────────────────────────────────────────────────────────
# Orphan-on-main: a non-trunk worktree FF'd onto main loses its original
# branch name, so `merged_branches` can't identify it. Autoclose still cleans
# it up when the working tree is clean and aligned with origin's default.
# ────────────────────────────────────────────────────────────────────────────


@pytest.mark.covers("cycle.autoclose.main-sibling~1")
def test_autoclose_orphan_main_sibling_clean(tmp_path):
    """Non-primary worktree on main with dirty=0/unlanded=0 is torn down."""
    wt_path = tmp_path / "ex-feat"
    wt_path.mkdir()
    wt = Worktree(
        path=wt_path,
        branch="main",
        dirty_count=0,
        unlanded=0,
        is_primary=False,
    )

    with (
        patch.object(teardown_mod, "cmux_close_workspace_best_effort") as close_mock,
        patch.object(teardown_mod, "remove_worktree", return_value=(True, "")),
        patch.object(teardown_mod, "delete_pr_caches_for_branch"),
        patch.object(teardown_mod, "worktrees", return_value=[]),
        patch.object(teardown_mod, "ff_default_branch_worktrees", return_value=[]),
    ):
        cycle._maybe_autoclose(
            repo_path=tmp_path,
            repo_name="testrepo",
            wts=[wt],
            merged_branches={},
            cwds={"ws-ref": wt_path},
            prs=[],
            dry=False,
        )

    close_mock.assert_called_once()


def test_autoclose_orphan_main_sibling_dirty_skipped(tmp_path):
    """Same setup as orphan_main_sibling_clean but with uncommitted work — skip
    teardown, and surface a WIP pill so the cell explains why it's kept."""
    wt_path = tmp_path / "ex-feat"
    wt_path.mkdir()
    wt = Worktree(
        path=wt_path,
        branch="main",
        dirty_count=2,
        unlanded=0,
        is_primary=False,
    )

    with (
        patch.object(teardown_mod, "cmux_close_workspace_best_effort") as close_mock,
        patch.object(teardown_mod, "remove_worktree") as remove_mock,
        patch.object(teardown_mod, "delete_pr_caches_for_branch"),
        patch.object(cycle, "apply_wip_pill") as wip_mock,
    ):
        cycle._maybe_autoclose(
            repo_path=tmp_path,
            repo_name="testrepo",
            wts=[wt],
            merged_branches={},
            cwds={"ws-ref": wt_path},
            prs=[],
            dry=False,
        )

    close_mock.assert_not_called()
    remove_mock.assert_not_called()
    wip_mock.assert_called_once_with("ws-ref", 2)


def test_autoclose_orphan_main_sibling_clean_no_wip_pill(tmp_path):
    """A clean main sibling is torn down, not annotated with a WIP pill."""
    wt_path = tmp_path / "ex-feat"
    wt_path.mkdir()
    wt = Worktree(
        path=wt_path, branch="main", dirty_count=0, unlanded=0, is_primary=False
    )

    with (
        patch.object(teardown_mod, "cmux_close_workspace_best_effort"),
        patch.object(teardown_mod, "remove_worktree", return_value=(True, "")),
        patch.object(teardown_mod, "delete_pr_caches_for_branch"),
        patch.object(teardown_mod, "worktrees", return_value=[]),
        patch.object(teardown_mod, "ff_default_branch_worktrees", return_value=[]),
        patch.object(cycle, "apply_wip_pill") as wip_mock,
    ):
        cycle._maybe_autoclose(
            repo_path=tmp_path,
            repo_name="testrepo",
            wts=[wt],
            merged_branches={},
            cwds={"ws-ref": wt_path},
            prs=[],
            dry=False,
        )

    wip_mock.assert_not_called()


def test_autoclose_dirty_main_sibling_dry_run_no_wip_pill(tmp_path):
    """Dry run never writes — no WIP pill applied even when held back dirty."""
    wt_path = tmp_path / "ex-feat"
    wt_path.mkdir()
    wt = Worktree(
        path=wt_path, branch="main", dirty_count=2, unlanded=0, is_primary=False
    )

    with (
        patch.object(teardown_mod, "cmux_close_workspace_best_effort"),
        patch.object(teardown_mod, "remove_worktree"),
        patch.object(teardown_mod, "delete_pr_caches_for_branch"),
        patch.object(cycle, "apply_wip_pill") as wip_mock,
    ):
        cycle._maybe_autoclose(
            repo_path=tmp_path,
            repo_name="testrepo",
            wts=[wt],
            merged_branches={},
            cwds={"ws-ref": wt_path},
            prs=[],
            dry=True,
        )

    wip_mock.assert_not_called()


def test_autoclose_orphan_main_sibling_unlanded_skipped(tmp_path):
    """Local commits not on origin/main — can't safely sweep."""
    wt_path = tmp_path / "ex-feat"
    wt_path.mkdir()
    wt = Worktree(
        path=wt_path,
        branch="main",
        dirty_count=0,
        unlanded=3,
        is_primary=False,
    )

    with (
        patch.object(teardown_mod, "cmux_close_workspace_best_effort") as close_mock,
        patch.object(teardown_mod, "remove_worktree") as remove_mock,
        patch.object(teardown_mod, "delete_pr_caches_for_branch"),
    ):
        cycle._maybe_autoclose(
            repo_path=tmp_path,
            repo_name="testrepo",
            wts=[wt],
            merged_branches={},
            cwds={"ws-ref": wt_path},
            prs=[],
            dry=False,
        )

    close_mock.assert_not_called()
    remove_mock.assert_not_called()


def test_autoclose_orphan_main_sibling_unlanded_unknown_skipped(tmp_path):
    """`unlanded == -1` means git failed; treat as unknown and don't sweep."""
    wt_path = tmp_path / "ex-feat"
    wt_path.mkdir()
    wt = Worktree(
        path=wt_path,
        branch="main",
        dirty_count=0,
        unlanded=-1,
        is_primary=False,
    )

    with (
        patch.object(teardown_mod, "cmux_close_workspace_best_effort") as close_mock,
        patch.object(teardown_mod, "remove_worktree") as remove_mock,
        patch.object(teardown_mod, "delete_pr_caches_for_branch"),
    ):
        cycle._maybe_autoclose(
            repo_path=tmp_path,
            repo_name="testrepo",
            wts=[wt],
            merged_branches={},
            cwds={"ws-ref": wt_path},
            prs=[],
            dry=False,
        )

    close_mock.assert_not_called()
    remove_mock.assert_not_called()


def test_autoclose_primary_on_main_never_swept(tmp_path):
    """The trunk worktree (is_primary=True) is always skipped, even with
    dirty=0/unlanded=0 — we must not nuke the user's main checkout."""
    wt_path = tmp_path / "repo"
    wt_path.mkdir()
    wt = Worktree(
        path=wt_path,
        branch="main",
        dirty_count=0,
        unlanded=0,
        is_primary=True,
    )

    with (
        patch.object(teardown_mod, "cmux_close_workspace_best_effort") as close_mock,
        patch.object(teardown_mod, "remove_worktree") as remove_mock,
        patch.object(teardown_mod, "delete_pr_caches_for_branch"),
    ):
        cycle._maybe_autoclose(
            repo_path=tmp_path,
            repo_name="testrepo",
            wts=[wt],
            merged_branches={},
            cwds={"ws-ref": wt_path},
            prs=[],
            dry=False,
        )

    close_mock.assert_not_called()
    remove_mock.assert_not_called()


# ────────────────────────────────────────────────────────────────────────────
# _reap_workspace_orphans: a workspace is reap-eligible iff its cwd resolves
# under a registered repo (main path or live worktree) AND no live worktree
# matches by cwd or name.
# ────────────────────────────────────────────────────────────────────────────


@pytest.fixture
def reap_isolated(tmp_path, monkeypatch):
    """Isolated COCKPIT_HOME and reloaded modules so each test starts fresh."""
    monkeypatch.setenv("COCKPIT_HOME", str(tmp_path / "cockpit-home"))
    import cockpit.lib.config as cfg

    importlib.reload(cfg)
    import cockpit.lib.daemon_signal as cr

    importlib.reload(cr)
    import cockpit.orchestrators.cycle as cycle_mod

    importlib.reload(cycle_mod)
    return cycle_mod, cr


def _wt_stub(path: Path, branch: str):
    return Worktree(path=path, branch=branch, dirty_count=0, unlanded=0)


def test_reap_skips_tracked_workspace(reap_isolated, tmp_path):
    cycle_mod, cr = reap_isolated
    repo_path = tmp_path / "repo"
    repo_path.mkdir()
    wt_path = tmp_path / "wt-tracked"
    wt_path.mkdir()
    wt = _wt_stub(wt_path, "khivi/feat")

    repos = [{"path": str(repo_path), "name": "repo"}]

    with (
        patch.object(cycle_mod, "worktrees_basic", return_value=[wt]),
        patch.object(
            cycle_mod,
            "workspace_state",
            return_value=({"workspace:1": "feat-x"}, {"workspace:1": wt_path}),
        ),
    ):
        cycle_mod._reap_workspace_orphans(repos, "khivi", dry=False)

    assert cr.iter_pending() == []


@pytest.mark.covers("cycle.orphan.idle-only~1")
def test_reap_enqueues_stranded_workspace_in_registered_repo(reap_isolated, tmp_path):
    cycle_mod, cr = reap_isolated
    repo_path = tmp_path / "repo"
    repo_path.mkdir()
    wt = _wt_stub(repo_path, "main")

    repos = [{"path": str(repo_path), "name": "repo"}]

    ghost_cwd = repo_path / "removed-worktree"
    ghost_cwd.mkdir()

    with (
        patch.object(cycle_mod, "worktrees_basic", return_value=[wt]),
        patch.object(
            cycle_mod,
            "workspace_state",
            return_value=(
                {"workspace:99": "khivi/ghost"},
                {"workspace:99": ghost_cwd},
            ),
        ),
        patch.object(cycle_mod, "workspace_is_idle", return_value=True),
    ):
        cycle_mod._reap_workspace_orphans(repos, "khivi", dry=False)

    pending = cr.iter_pending()
    assert len(pending) == 1
    _, req = pending[0]
    assert req.ref == "workspace:99"
    assert req.worktree_path is None
    assert req.forced is True
    assert req.repo_name == "repo"


@pytest.mark.covers("cycle.orphan.idle-only~1")
def test_reap_defers_when_workspace_not_idle(reap_isolated, tmp_path, capsys):
    """A stranded workspace whose Claude is mid-turn is left for next cycle."""
    cycle_mod, cr = reap_isolated
    repo_path = tmp_path / "repo"
    repo_path.mkdir()
    wt = _wt_stub(repo_path, "main")

    repos = [{"path": str(repo_path), "name": "repo"}]
    ghost_cwd = repo_path / "removed-worktree"
    ghost_cwd.mkdir()

    with (
        patch.object(cycle_mod, "worktrees_basic", return_value=[wt]),
        patch.object(
            cycle_mod,
            "workspace_state",
            return_value=(
                {"workspace:99": "khivi/ghost"},
                {"workspace:99": ghost_cwd},
            ),
        ),
        patch.object(cycle_mod, "workspace_is_idle", return_value=False),
    ):
        cycle_mod._reap_workspace_orphans(repos, "khivi", dry=False)

    assert cr.iter_pending() == []
    out = capsys.readouterr().out
    assert "defer" in out
    assert "reap" in out
    assert "not idle" in out
    assert "workspace:99" in out


@pytest.mark.covers("cycle.orphan.foreign-ignored~1")
def test_reap_ignores_workspace_outside_registered_repos(reap_isolated, tmp_path):
    cycle_mod, cr = reap_isolated
    repo_path = tmp_path / "repo"
    repo_path.mkdir()
    wt = _wt_stub(repo_path, "main")

    repos = [{"path": str(repo_path), "name": "repo"}]

    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()

    with (
        patch.object(cycle_mod, "worktrees_basic", return_value=[wt]),
        patch.object(
            cycle_mod,
            "workspace_state",
            return_value=(
                {"workspace:42": "research"},
                {"workspace:42": elsewhere},
            ),
        ),
    ):
        cycle_mod._reap_workspace_orphans(repos, "khivi", dry=False)

    assert cr.iter_pending() == []


def test_reap_dry_run_does_not_enqueue(reap_isolated, tmp_path):
    cycle_mod, cr = reap_isolated
    repo_path = tmp_path / "repo"
    repo_path.mkdir()
    wt = _wt_stub(repo_path, "main")

    repos = [{"path": str(repo_path), "name": "repo"}]
    ghost_cwd = repo_path / "ghost"
    ghost_cwd.mkdir()

    with (
        patch.object(cycle_mod, "worktrees_basic", return_value=[wt]),
        patch.object(
            cycle_mod,
            "workspace_state",
            return_value=(
                {"workspace:99": "khivi/ghost"},
                {"workspace:99": ghost_cwd},
            ),
        ),
        patch.object(cycle_mod, "workspace_is_idle", return_value=True),
    ):
        cycle_mod._reap_workspace_orphans(repos, "khivi", dry=True)

    assert cr.iter_pending() == []


def test_reap_skips_workspace_matched_by_name(reap_isolated, tmp_path):
    """Even with a missing cwd, name-match to an existing wt.short keeps it alive."""
    cycle_mod, cr = reap_isolated
    repo_path = tmp_path / "repo"
    repo_path.mkdir()
    wt_path = tmp_path / "feat-named"
    wt_path.mkdir()
    wt = _wt_stub(wt_path, "khivi/feat-named")

    repos = [{"path": str(repo_path), "name": "repo"}]

    with (
        patch.object(cycle_mod, "worktrees_basic", return_value=[wt]),
        patch.object(
            cycle_mod,
            "workspace_state",
            return_value=({"workspace:5": "feat-named"}, {}),
        ),
    ):
        cycle_mod._reap_workspace_orphans(repos, "khivi", dry=False)

    assert cr.iter_pending() == []


# ── _prepare_cycle: cmux unavailable should skip the repo ────────────────────


@pytest.mark.covers("cycle.prepare.cmux-down-skips~1")
def test_prepare_cycle_skips_repo_on_cmux_unavailable(tmp_path, monkeypatch, capsys):
    from cockpit.lib.cmux import CmuxUnavailable

    repo_path = tmp_path / "repo"
    repo_path.mkdir()
    repo_entry = {"path": str(repo_path), "name": "repo"}

    monkeypatch.setattr(cycle, "repo_identity", lambda _p: ("ai-needl", "repo", ""))
    monkeypatch.setattr(
        cycle, "worktrees", lambda _p, _prefix="", _name="", _tag="", _color="": []
    )
    monkeypatch.setattr(cycle, "fetch_merged_branches", lambda *_a, **_k: {})
    monkeypatch.setattr(cycle, "is_cmux", lambda: True)
    # The workspace-state fetch is gated on a resolved backend, not just cmux —
    # pin it True so the skip path is exercised regardless of whether the host
    # running the tests has cmux/limux installed (CI has neither).
    monkeypatch.setattr(cycle, "has_workspace_backend", lambda: True)

    def _boom() -> tuple[dict, dict]:
        raise CmuxUnavailable("backend offline")

    monkeypatch.setattr(cycle, "workspace_state", _boom)

    result = cycle._prepare_cycle(
        repo_entry,
        "khivi",
        cfg={},
        pr_cache={},
        pill_state={},
        dry=False,
    )

    assert result is None
    out = capsys.readouterr().out
    assert "skip" in out
    assert "cmux unavailable" in out
    assert "backend offline" in out


@pytest.mark.covers("cycle.prepare.prune-first~1")
def test_prepare_cycle_prunes_worktrees_before_listing(tmp_path, monkeypatch):
    """Stale `.git/worktrees` entries are pruned before the list is read, so
    downstream teardown never sees a path that no longer exists."""
    repo_path = tmp_path / "repo"
    repo_path.mkdir()
    repo_entry = {"path": str(repo_path), "name": "repo"}

    calls: list[str] = []

    def _record_prune(_p):
        calls.append("prune")

    def _record_list(_p, _prefix="", _name="", _tag="", _color=""):
        calls.append("list")
        return []

    monkeypatch.setattr(cycle, "repo_identity", lambda _p: ("ai-needl", "repo", ""))
    monkeypatch.setattr(cycle, "prune_worktrees", _record_prune)
    monkeypatch.setattr(cycle, "worktrees", _record_list)
    monkeypatch.setattr(cycle, "workspace_state", lambda: ({}, {}))
    monkeypatch.setattr(cycle, "fetch_merged_branches", lambda *_a, **_k: {})
    monkeypatch.setattr(cycle, "is_cmux", lambda: True)

    def _stop(*_a, **_k):  # short-circuit after prune+list already ran
        raise RuntimeError("stop")

    monkeypatch.setattr(cycle, "list_relevant_prs", _stop)

    cycle._prepare_cycle(
        repo_entry,
        "khivi",
        cfg={},
        pr_cache={},
        pill_state={},
        dry=False,
    )

    assert calls[:2] == ["prune", "list"], f"prune must precede list; got {calls}"


@pytest.mark.covers("teardown.autoclose-unfetched-head~1")
def test_prepare_cycle_fetches_merged_heads_of_local_worktrees(tmp_path, monkeypatch):
    repo_path = tmp_path / "repo"
    repo_path.mkdir()
    repo_entry = {"path": str(repo_path), "name": "repo"}
    wts = [
        Worktree(path=tmp_path / "a", branch="khivi/a", dirty_count=0),
        Worktree(path=tmp_path / "b", branch="khivi/b", dirty_count=0),
    ]
    fetched: list[tuple[Path, str]] = []

    monkeypatch.setattr(cycle, "repo_identity", lambda _p: ("o", "repo", ""))
    monkeypatch.setattr(cycle, "prune_worktrees", lambda _p: None)
    monkeypatch.setattr(cycle, "worktrees", lambda *_a: wts)
    monkeypatch.setattr(cycle, "has_workspace_backend", lambda: False)
    monkeypatch.setattr(
        cycle,
        "fetch_merged_branches",
        lambda *_a, **_k: {"khivi/a": "aaa", "khivi/gone": "ggg"},
    )
    monkeypatch.setattr(
        cycle, "fetch_missing_commit", lambda p, sha: fetched.append((p, sha))
    )
    monkeypatch.setattr(
        cycle,
        "list_relevant_prs",
        lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError()),
    )

    cycle._prepare_cycle(
        repo_entry, "khivi", cfg={}, pr_cache={}, pill_state={}, dry=False
    )

    assert fetched == [(repo_path, "aaa")]


def test_prepare_cycle_warns_when_review_prs_fetch_fails(tmp_path, monkeypatch, capsys):
    """A failed open-PR fetch is reported, not read as "no coworker PRs"."""
    repo_path = tmp_path / "repo"
    repo_path.mkdir()
    repo_entry = {"path": str(repo_path), "name": "repo", "review_prs": True}

    monkeypatch.setattr(cycle, "repo_identity", lambda _p: ("ai-needl", "repo", ""))
    monkeypatch.setattr(
        cycle, "worktrees", lambda _p, _prefix="", _name="", _tag="", _color="": []
    )
    monkeypatch.setattr(cycle, "workspace_state", lambda: ({}, {}))
    monkeypatch.setattr(cycle, "fetch_merged_branches", lambda *_a, **_k: {})
    monkeypatch.setattr(cycle, "has_workspace_backend", lambda: True)
    monkeypatch.setattr(cycle, "list_relevant_prs", lambda *_a, **_k: [])

    def _fail(*_a, **_k):
        raise RuntimeError("HTTP 401")

    monkeypatch.setattr(cycle, "list_open_pr_heads", _fail)

    def _stop(*_a, **_k):
        raise LookupError("stop")

    monkeypatch.setattr(cycle, "find_cockpit_workspaces", _stop)

    with pytest.raises(LookupError):
        cycle._prepare_cycle(
            repo_entry,
            "khivi",
            cfg={},
            pr_cache={},
            pill_state={},
            dry=False,
        )

    err = capsys.readouterr().err
    assert "review_prs open-PR fetch failed" in err
    assert "HTTP 401" in err


def test_refresh_base_distance_short_circuits_when_no_feature_worktrees(tmp_path):
    from cockpit.lib.git import Worktree

    repo_path = tmp_path / "repo"
    repo_path.mkdir()
    primary = Worktree(path=repo_path, branch="main", is_primary=True)

    with (
        patch.object(cycle, "origin_head_branch") as ohb,
        patch.object(cycle, "fetch") as run,
        patch.object(cycle, "write_base_distance") as wbd,
        patch.object(cycle, "write_base_ahead") as wba,
    ):
        distances = cycle._refresh_base_distance(repo_path, [primary], "main")

    assert distances == {}
    ohb.assert_not_called()
    run.assert_not_called()
    wbd.assert_not_called()
    wba.assert_not_called()


def test_refresh_base_distance_invalidates_on_fetch_nonzero(tmp_path, capsys):
    from cockpit.lib.git import Worktree

    repo_path = tmp_path / "repo"
    repo_path.mkdir()
    wt = Worktree(path=tmp_path / "wt", branch="khivi/feat")

    with (
        patch.object(cycle, "origin_head_branch", return_value="main"),
        patch.object(
            cycle,
            "fetch",
            return_value=type(
                "Res",
                (),
                {"returncode": 128, "stderr": "fatal: no such remote", "stdout": ""},
            )(),
        ),
        patch.object(cycle, "write_base_distance") as wbd,
        patch.object(cycle, "write_base_ahead") as wba,
    ):
        distances = cycle._refresh_base_distance(repo_path, [wt], "main")

    assert distances == {}
    wbd.assert_called_once_with(wt.path, -1)
    wba.assert_called_once_with(wt.path, -1)
    err = capsys.readouterr().err
    assert "skip" in err
    assert "exited 128" in err
    assert "no such remote" in err


@pytest.mark.covers("cycle.base.pr-base~1")
def test_refresh_base_distance_uses_per_pr_base_and_remote(tmp_path):
    """A worktree with an open PR into `stage` is fetched/counted against
    `<base_remote>/stage`, not the repo default `main`; the base_remote arg
    swaps the fetched remote."""
    from cockpit.lib.git import Worktree

    repo_path = tmp_path / "repo"
    repo_path.mkdir()
    wt = Worktree(path=tmp_path / "wt", branch="khivi/feat")

    ok = type("Res", (), {"returncode": 0, "stderr": "", "stdout": ""})()
    with (
        patch.object(cycle, "fetch", return_value=ok) as run,
        patch.object(cycle, "behind_of_base", return_value=1) as bob,
        patch.object(cycle, "ahead_of_base", return_value=2) as aob,
        patch.object(cycle, "write_base_distance") as wbd,
        patch.object(cycle, "write_base_ahead") as wba,
    ):
        distances = cycle._refresh_base_distance(
            repo_path,
            [wt],
            "main",
            base_remote="upstream",
            pr_bases={"khivi/feat": "stage"},
        )

    assert distances == {"khivi/feat": 1}
    # Fetched upstream/stage, not origin/main.
    assert run.call_args.args == (repo_path, "--quiet", "upstream", "stage")
    bob.assert_called_once_with(wt.path, "stage", remote="upstream")
    aob.assert_called_once_with(wt.path, "stage", remote="upstream")
    wbd.assert_called_once_with(wt.path, 1)
    wba.assert_called_once_with(wt.path, 2)


def test_refresh_base_distance_falls_back_to_default_without_pr(tmp_path):
    """No PR base for the worktree → measured against the repo default base
    on the default `origin` remote."""
    from cockpit.lib.git import Worktree

    repo_path = tmp_path / "repo"
    repo_path.mkdir()
    wt = Worktree(path=tmp_path / "wt", branch="khivi/feat")

    ok = type("Res", (), {"returncode": 0, "stderr": "", "stdout": ""})()
    with (
        patch.object(cycle, "fetch", return_value=ok) as run,
        patch.object(cycle, "behind_of_base", return_value=0),
        patch.object(cycle, "ahead_of_base", return_value=5),
        patch.object(cycle, "write_base_distance"),
        patch.object(cycle, "write_base_ahead") as wba,
    ):
        cycle._refresh_base_distance(repo_path, [wt], "main")

    assert run.call_args.args[-2:] == ("origin", "main")
    wba.assert_called_once_with(wt.path, 5)


def test_refresh_base_distance_invalidates_only_failing_base(tmp_path):
    """Two worktrees on different bases; the base whose fetch fails invalidates
    only its own worktree — the other still gets a real count."""
    from cockpit.lib.git import Worktree

    repo_path = tmp_path / "repo"
    repo_path.mkdir()
    good = Worktree(path=tmp_path / "g", branch="khivi/good")
    bad = Worktree(path=tmp_path / "b", branch="khivi/bad")

    def _run(*args):
        base = args[-1]
        rc = 128 if base == "prod" else 0
        return type("Res", (), {"returncode": rc, "stderr": "nope", "stdout": ""})()

    with (
        patch.object(cycle, "fetch", side_effect=_run),
        patch.object(cycle, "behind_of_base", return_value=1),
        patch.object(cycle, "ahead_of_base", return_value=1),
        patch.object(cycle, "write_base_distance") as wbd,
        patch.object(cycle, "write_base_ahead"),
    ):
        distances = cycle._refresh_base_distance(
            repo_path,
            [good, bad],
            "main",
            pr_bases={"khivi/good": "stage", "khivi/bad": "prod"},
        )

    assert distances == {"khivi/good": 1}
    wbd.assert_any_call(good.path, 1)
    wbd.assert_any_call(bad.path, -1)


# ── cycle_repo phase ordering ────────────────────────────────────────────────


def _stub_repo_cycle(
    tmp_path, *, headless: bool = False, workspace_state_ok: bool = True
):
    return cycle.RepoCycle(
        cfg={},
        repo_path=tmp_path,
        owner="o",
        name="n",
        self_user="khivi",
        wts=[],
        prs=[],
        tracked={},
        names={},
        cwds={},
        merged_branches={},
        merged_branches_deep={},
        pill_state={},
        dry=False,
        headless=headless,
        workspace_state_ok=workspace_state_ok,
    )


def _cycle_patches(tmp_path, calls, *, headless=False, has_backend=True, state_ok=True):
    ctx = _stub_repo_cycle(tmp_path, headless=headless, workspace_state_ok=state_ok)
    return [
        patch.object(cycle, "has_workspace_backend", return_value=has_backend),
        patch.object(cycle, "_prepare_cycle", return_value=ctx),
        patch.object(cycle, "_write_pr_caches"),
        patch.object(
            cycle,
            "_dedupe_workspaces",
            side_effect=lambda *_a, **_kw: calls.append("dedupe") or set(),
        ),
        patch.object(
            cycle,
            "_refresh_tracked_pills",
            side_effect=lambda *_a, **_kw: (
                calls.append("refresh_pills") or (True, [], [])
            ),
        ),
        patch.object(
            cycle,
            "_handle_orphans_and_close_stale",
            side_effect=lambda *_a, **_kw: calls.append("handle_orphans"),
        ),
        patch.object(
            cycle,
            "_apply_repo_colors",
            side_effect=lambda *_a, **_kw: calls.append("apply_colors"),
        ),
        patch.object(
            cycle,
            "_spawn_missing_workspaces",
            side_effect=lambda *_a, **_kw: calls.append("spawn_missing"),
        ),
        patch.object(
            cycle,
            "_transition_merged_tickets",
            side_effect=lambda *_a, **_kw: calls.append("transition"),
        ),
        patch.object(
            cycle,
            "_reconcile_worktree_lifecycle",
            side_effect=lambda *_a, **_kw: calls.append("teardown"),
        ),
        patch.object(cycle, "_run_repo_skills"),
        patch.object(cycle, "log_ff_advances"),
        patch.object(cycle, "ff_default_branch_worktrees", return_value=[]),
    ]


def _run_cycle_repo():
    cycle.cycle_repo(
        repo_entry={"name": "n", "path": "/tmp"},
        self_user="khivi",
        dry=False,
        pr_cache={},
        pill_state={},
        cfg={},
    )


def _enter_all(patches):
    from contextlib import ExitStack

    stack = ExitStack()
    for p in patches:
        stack.enter_context(p)
    return stack


def test_cycle_repo_phase_order(tmp_path):
    calls: list[str] = []
    with _enter_all(_cycle_patches(tmp_path, calls)):
        _run_cycle_repo()
    assert calls == [
        "dedupe",
        "refresh_pills",
        "handle_orphans",
        "apply_colors",
        "spawn_missing",
        "transition",
        "teardown",
    ]


def test_reconcile_worktree_lifecycle_autocloses_then_reaps_branch_refs(tmp_path):
    ctx = _stub_repo_cycle(tmp_path)
    calls: list[str] = []

    with (
        patch.object(
            cycle,
            "_maybe_autoclose",
            side_effect=lambda *_a, **_kw: calls.append("autoclose"),
        ) as autoclose,
        patch.object(
            cycle,
            "_reap_branch_refs",
            side_effect=lambda *_a, **_kw: calls.append("reap"),
        ) as reap,
    ):
        cycle._reconcile_worktree_lifecycle(ctx, dry=True)

    autoclose.assert_called_once_with(
        ctx.repo_path,
        ctx.key,
        ctx.wts,
        ctx.merged_branches,
        ctx.cwds,
        prs=ctx.prs,
        dry=True,
    )
    reap.assert_called_once_with(ctx)
    assert calls == ["autoclose", "reap"]


@pytest.mark.covers("folds.partial~1")
def test_cycle_repo_marks_folds_partial_when_the_repo_is_skipped():
    # `_prepare_cycle` returns None on a transient `gh` failure (and on a missing
    # path / unresolvable nwo / cmux down). The repo then never fills its bucket,
    # so the cross-repo pass has to be told the absence is ignorance.
    folds = cycle.ReviewFolds()
    with patch.object(cycle, "_prepare_cycle", return_value=None):
        cycle.cycle_repo(
            repo_entry={"name": "n", "path": "/tmp"},
            self_user="khivi",
            dry=False,
            pr_cache={},
            pill_state={},
            cfg={},
            folds=folds,
        )

    assert folds.partial is True


@pytest.mark.covers("cycle.cache.prune-full-only~1")
@pytest.mark.parametrize(
    ("full_cycle", "dry", "fetched", "prunes"),
    [
        (True, False, True, True),
        (False, False, True, False),
        (True, True, True, False),
        (True, False, False, False),
    ],
)
@pytest.mark.covers("cache.prune-closed~1")
def test_cycle_repo_prunes_closed_pr_caches_only_after_a_full_live_fetch(
    tmp_path, full_cycle, dry, fetched, prunes
):
    import dataclasses

    ctx = dataclasses.replace(_stub_repo_cycle(tmp_path), dry=dry)
    with (
        _enter_all(_cycle_patches(tmp_path, [])),
        patch.object(cycle, "_prepare_cycle", return_value=ctx if fetched else None),
        patch.object(cycle, "prune_closed_pr_caches") as prune,
    ):
        cycle.cycle_repo(
            repo_entry={"name": "n", "path": "/tmp"},
            self_user="khivi",
            dry=dry,
            pr_cache={},
            pill_state={},
            cfg={},
            full_cycle=full_cycle,
        )

    assert prune.called is prunes


def test_cycle_repo_skipped_without_folds_does_not_explode():
    # A repo-scoped kick passes folds=None (no cross-repo fold pass to protect).
    with patch.object(cycle, "_prepare_cycle", return_value=None):
        _run_cycle_repo()


@pytest.mark.covers("folds.partial~1")
def test_cycle_repo_leaves_folds_complete_on_a_healthy_repo(tmp_path):
    folds = cycle.ReviewFolds()
    with _enter_all(_cycle_patches(tmp_path, [])):
        cycle.cycle_repo(
            repo_entry={"name": "n", "path": "/tmp"},
            self_user="khivi",
            dry=False,
            pr_cache={},
            pill_state={},
            cfg={},
            folds=folds,
        )

    assert folds.partial is False


def test_cycle_repo_limux_runs_workspace_and_agnostic_tiers_skips_pills(tmp_path):
    """limux (headless but has a workspace backend): the workspace tier (spawn)
    and the backend-agnostic tier (Linear transition + worktree teardown) run;
    the cmux-only tier is skipped — that includes pills/colors AND
    `_dedupe_workspaces`, which sorts by the PID in cmux refs (limux refs are
    UUIDs)."""
    calls: list[str] = []
    with _enter_all(_cycle_patches(tmp_path, calls, headless=True, has_backend=True)):
        _run_cycle_repo()
    assert calls == ["spawn_missing", "transition", "teardown"]


def test_cycle_repo_no_backend_runs_only_backend_agnostic_tier(tmp_path):
    """tool == none (headless, no workspace backend): only the backend-agnostic
    tier runs (Linear transition + worktree teardown); dedupe / spawn / pills are
    all skipped — there is no workspace tool to drive them."""
    calls: list[str] = []
    with _enter_all(_cycle_patches(tmp_path, calls, headless=True, has_backend=False)):
        _run_cycle_repo()
    assert calls == ["transition", "teardown"]


@pytest.mark.covers("cycle.prepare.limux-degrades~1")
def test_cycle_repo_limux_degrade_skips_spawn_tier(tmp_path):
    """limux with an unreliable inventory (`workspace_state` failed → degrade,
    `ctx.workspace_state_ok=False`): the workspace tier (spawn/skills) is skipped
    so empty-but-unreliable cwds/names can't dup-spawn live workspaces; the
    backend-agnostic tier (transition + teardown) still runs."""
    calls: list[str] = []
    with _enter_all(
        _cycle_patches(tmp_path, calls, headless=True, has_backend=True, state_ok=False)
    ):
        _run_cycle_repo()
    assert calls == ["transition", "teardown"]


# ── _dedupe_workspaces: path-keyed so name collisions don't churn ────────────


def _dedupe_ctx(tmp_path, wts, names, cwds):
    ctx = _stub_repo_cycle(tmp_path)
    ctx.wts = wts
    ctx.names = names
    ctx.cwds = cwds
    return ctx


@pytest.mark.covers("cycle.dedupe.path-before-name~1")
def test_dedupe_keeps_same_name_workspaces_on_different_worktrees(tmp_path):
    """Two dependabot bumps whose 30-char `workspace_name` collides (`json5-1.0.2`
    vs `json5-and-laravel-mix-…` both → `[beta] dependabot-npm-and-yarn-json5-`)
    sit on DIFFERENT live worktrees. They are not duplicates — name-keyed dedup
    closed one every cycle and the matched-PR spawn re-created it, churning
    spawn→close→respawn. Both must survive; nothing is closed."""
    a = tmp_path / "json5-1-0-2"
    b = tmp_path / "json5-and-laravel-mix-and-reso"
    a.mkdir()
    b.mkdir()
    wts = [
        Worktree(
            path=a, branch="dependabot/npm_and_yarn/json5-1.0.2", is_primary=False
        ),
        Worktree(
            path=b, branch="dependabot/npm_and_yarn/json5-and-x", is_primary=False
        ),
    ]
    name = "[beta] dependabot-npm-and-yarn-json5-"
    ctx = _dedupe_ctx(
        tmp_path,
        wts,
        names={"workspace:25": name, "workspace:272": name},
        cwds={"workspace:25": a, "workspace:272": b},
    )
    with patch.object(cycle, "cmux_close_workspace_best_effort") as close_mock:
        keep = cycle._dedupe_workspaces(ctx)
    close_mock.assert_not_called()
    assert keep == {"workspace:25", "workspace:272"}


@pytest.mark.covers("cycle.dedupe.lowest-pid~1")
def test_dedupe_closes_double_spawn_on_same_worktree(tmp_path):
    """Two workspaces rooted on the SAME worktree (a real double-spawn) are
    duplicates regardless of name — the higher-PID one is closed, lowest kept."""
    wt_path = tmp_path / "feat"
    wt_path.mkdir()
    wts = [Worktree(path=wt_path, branch="khivi/feat", is_primary=False)]
    ctx = _dedupe_ctx(
        tmp_path,
        wts,
        names={"workspace:5": "[n] feat", "workspace:9": "[n] feat-ticketed"},
        cwds={"workspace:5": wt_path, "workspace:9": wt_path},
    )
    with patch.object(cycle, "cmux_close_workspace_best_effort") as close_mock:
        keep = cycle._dedupe_workspaces(ctx)
    close_mock.assert_called_once_with("workspace:9")
    assert keep == {"workspace:5"}


def test_dedupe_closes_same_name_workspaces_without_live_worktree(tmp_path):
    """Same-name workspaces with no live worktree (dead cwds) still dedupe by
    name — the survivor is left for the orphan reaper."""
    dead = tmp_path / "gone"  # never created
    ctx = _dedupe_ctx(
        tmp_path,
        wts=[],
        names={"workspace:3": "[n] feat", "workspace:8": "[n] feat"},
        cwds={"workspace:3": dead, "workspace:8": dead},
    )
    with patch.object(cycle, "cmux_close_workspace_best_effort") as close_mock:
        keep = cycle._dedupe_workspaces(ctx)
    close_mock.assert_called_once_with("workspace:8")
    assert keep == {"workspace:3"}


@pytest.mark.covers("cycle.dedupe.other-repo-untouched~1")
def test_dedupe_excludes_foreign_repo_workspace_from_name_collision(tmp_path):
    """Regression: `ctx.names`/`ctx.cwds` are the GLOBAL cmux workspace state
    (every watched repo, not just this one — `workspace_state()` returns the
    whole-machine snapshot every time it's refetched per-repo). Workspace names
    are bare branch labels with no repo prefix, so a coworker repo's workspace
    on a same-named branch collides on the name-key group. It must never be
    grouped or closed as a "duplicate" — only a genuine in-repo duplicate
    (same dead cwd, no live worktree) should still be closed."""
    dead = tmp_path / "gone"  # this repo's dead cwd, never created
    foreign = tmp_path.parent / "some-other-repo" / "feat"  # a different repo entirely
    ctx = _dedupe_ctx(
        tmp_path,
        wts=[],
        names={
            "workspace:3": "[n] feat",
            "workspace:8": "[n] feat",
            "workspace:50": "[n] feat",
        },
        cwds={"workspace:3": dead, "workspace:8": dead, "workspace:50": foreign},
    )
    with patch.object(cycle, "cmux_close_workspace_best_effort") as close_mock:
        keep = cycle._dedupe_workspaces(ctx)
    close_mock.assert_called_once_with("workspace:8")
    assert keep == {"workspace:3"}


# ── _transition_merged_tickets: the opt-in Linear write at OPEN→MERGED ───────


def _transition_ctx(
    tmp_path,
    *,
    cfg=None,
    repo_entry=None,
    tickets=None,
    branch="khivi/feat",
    dry=False,
):
    wt_path = tmp_path / "repo-feat"
    wt_path.mkdir(exist_ok=True)
    wt = Worktree(path=wt_path, branch=branch, dirty_count=0, is_primary=False)
    return cycle.RepoCycle(
        cfg=cfg if cfg is not None else {"tickets": {"close_on_merge": True}},
        repo_path=tmp_path,
        owner="o",
        name="n",
        self_user="khivi",
        wts=[wt],
        prs=[],
        tracked={},
        names={},
        cwds={},
        merged_branches={branch: "deadbeef"},
        merged_branches_deep={},
        pill_state={},
        dry=dry,
        headless=False,
        repo_entry=repo_entry
        if repo_entry is not None
        else {"tickets": {"provider": "linear", "keys": ["PE"]}},
    )


def _transition_patches(
    *,
    viewer="u-me",
    meta=None,
    team_states=None,
    payload=None,
):
    """Patch the read-only linear leaf calls + is_ancestor (drives
    _is_post_merge_stale) and find_pr_payload. `update_ticket_state` is left for
    each test to patch so it can assert on the call. `payload` defaults to a
    one-ticket linear block."""
    if payload is None:
        payload = {"ticket": {"tickets": [{"id": "PE-1", "state": "Dev Done"}]}}
    if meta is None:
        meta = {
            "id": "issue-uuid",
            "state": "Dev Done",
            "type": "completed",
            "assignee_id": "u-me",
            "team_id": "t-1",
        }
    if team_states is None:
        team_states = {"done": "s-done"}
    return [
        patch.object(cycle, "is_ancestor", return_value=True),
        patch.object(cycle, "find_pr_payload", return_value=payload),
        patch.object(cycle, "fetch_viewer_id", return_value=viewer),
        patch.object(cycle, "fetch_ticket_meta", return_value=meta),
        patch.object(cycle, "fetch_team_states", return_value=team_states),
    ]


def test_transition_happy_path_moves_ticket(tmp_path, monkeypatch):
    monkeypatch.setenv("LINEAR_API_KEY", "k")
    ctx = _transition_ctx(tmp_path)
    with (
        _enter_all(_transition_patches()),
        patch.object(cycle, "update_ticket_state", return_value=True) as upd,
    ):
        cycle._transition_merged_tickets(ctx)
    upd.assert_called_once_with("issue-uuid", "s-done", api_key="k")
    assert ctx.pill_state.get("merged-done:o/n:PE-1") is True


def test_transition_noop_when_flag_off(tmp_path, monkeypatch):
    monkeypatch.setenv("LINEAR_API_KEY", "k")
    ctx = _transition_ctx(tmp_path, cfg={"tickets": {"close_on_merge": False}})
    with (
        _enter_all(_transition_patches()),
        patch.object(cycle, "update_ticket_state") as upd,
    ):
        cycle._transition_merged_tickets(ctx)
    upd.assert_not_called()


def test_transition_repo_override_enables(tmp_path, monkeypatch):
    monkeypatch.setenv("LINEAR_API_KEY", "k")
    # Global off, per-repo on → fires.
    ctx = _transition_ctx(
        tmp_path,
        cfg={"tickets": {"close_on_merge": False}},
        repo_entry={
            "tickets": {
                "provider": "linear",
                "keys": ["PE"],
                "close_on_merge": True,
            }
        },
    )
    with (
        _enter_all(_transition_patches()),
        patch.object(cycle, "update_ticket_state", return_value=True) as upd,
    ):
        cycle._transition_merged_tickets(ctx)
    upd.assert_called_once()


def test_transition_noop_when_dry(tmp_path, monkeypatch):
    monkeypatch.setenv("LINEAR_API_KEY", "k")
    ctx = _transition_ctx(tmp_path, dry=True)
    with (
        _enter_all(_transition_patches()),
        patch.object(cycle, "update_ticket_state") as upd,
    ):
        cycle._transition_merged_tickets(ctx)
    upd.assert_not_called()


def test_transition_noop_when_no_linear_keys(tmp_path, monkeypatch):
    monkeypatch.setenv("LINEAR_API_KEY", "k")
    ctx = _transition_ctx(tmp_path, repo_entry={"name": "n"})
    with (
        _enter_all(_transition_patches()),
        patch.object(cycle, "update_ticket_state") as upd,
    ):
        cycle._transition_merged_tickets(ctx)
    upd.assert_not_called()


def test_transition_noop_when_no_api_key(tmp_path, monkeypatch):
    monkeypatch.delenv("LINEAR_API_KEY", raising=False)
    ctx = _transition_ctx(tmp_path)
    with (
        _enter_all(_transition_patches()),
        patch.object(cycle, "update_ticket_state") as upd,
    ):
        cycle._transition_merged_tickets(ctx)
    upd.assert_not_called()


def test_transition_skips_other_assignee(tmp_path, monkeypatch):
    monkeypatch.setenv("LINEAR_API_KEY", "k")
    ctx = _transition_ctx(tmp_path)
    meta = {
        "id": "issue-uuid",
        "state": "Dev Done",
        "type": "completed",
        "assignee_id": "someone-else",
        "team_id": "t-1",
    }
    with (
        _enter_all(_transition_patches(meta=meta)),
        patch.object(cycle, "update_ticket_state") as upd,
    ):
        cycle._transition_merged_tickets(ctx)
    upd.assert_not_called()
    # Still marked so it isn't re-queried every tick.
    assert ctx.pill_state.get("merged-done:o/n:PE-1") is True


def test_transition_skips_already_at_target(tmp_path, monkeypatch):
    monkeypatch.setenv("LINEAR_API_KEY", "k")
    ctx = _transition_ctx(tmp_path)
    meta = {
        "id": "issue-uuid",
        "state": "Done",  # already terminal
        "type": "completed",
        "assignee_id": "u-me",
        "team_id": "t-1",
    }
    with (
        _enter_all(_transition_patches(meta=meta)),
        patch.object(cycle, "update_ticket_state") as upd,
    ):
        cycle._transition_merged_tickets(ctx)
    upd.assert_not_called()


def test_transition_skips_canceled_ticket(tmp_path, monkeypatch):
    monkeypatch.setenv("LINEAR_API_KEY", "k")
    ctx = _transition_ctx(tmp_path)
    meta = {
        "id": "issue-uuid",
        "state": "Closed",
        "type": "canceled",  # never resurrect
        "assignee_id": "u-me",
        "team_id": "t-1",
    }
    with (
        _enter_all(_transition_patches(meta=meta)),
        patch.object(cycle, "update_ticket_state") as upd,
    ):
        cycle._transition_merged_tickets(ctx)
    upd.assert_not_called()


def test_transition_idempotent_marker_skips_refetch(tmp_path, monkeypatch):
    monkeypatch.setenv("LINEAR_API_KEY", "k")
    ctx = _transition_ctx(tmp_path)
    ctx.pill_state["merged-done:o/n:PE-1"] = True
    with (
        _enter_all(_transition_patches()),
        patch.object(cycle, "fetch_ticket_meta") as meta_mock,
        patch.object(cycle, "update_ticket_state") as upd,
    ):
        cycle._transition_merged_tickets(ctx)
    meta_mock.assert_not_called()
    upd.assert_not_called()


def test_transition_unknown_target_state_skips_and_warns(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("LINEAR_API_KEY", "k")
    ctx = _transition_ctx(tmp_path)
    # Team has no state matching the target name.
    with (
        _enter_all(_transition_patches(team_states={"todo": "s-todo"})),
        patch.object(cycle, "update_ticket_state") as upd,
    ):
        cycle._transition_merged_tickets(ctx)
    upd.assert_not_called()
    assert "not found" in capsys.readouterr().out


def test_transition_failed_mutation_clears_marker(tmp_path, monkeypatch):
    monkeypatch.setenv("LINEAR_API_KEY", "k")
    ctx = _transition_ctx(tmp_path)
    with (
        _enter_all(_transition_patches()),
        patch.object(cycle, "update_ticket_state", return_value=False),
    ):
        cycle._transition_merged_tickets(ctx)
    # Marker cleared so a later tick retries.
    assert "merged-done:o/n:PE-1" not in ctx.pill_state


def test_transition_skips_non_stale_worktree(tmp_path, monkeypatch):
    monkeypatch.setenv("LINEAR_API_KEY", "k")
    ctx = _transition_ctx(tmp_path)
    patches = _transition_patches()
    # Override is_ancestor → not post-merge-stale → nothing happens.
    patches[0] = patch.object(cycle, "is_ancestor", return_value=False)
    with (
        _enter_all(patches),
        patch.object(cycle, "update_ticket_state") as upd,
    ):
        cycle._transition_merged_tickets(ctx)
    upd.assert_not_called()


def test_transition_no_viewer_call_when_nothing_eligible(tmp_path, monkeypatch):
    """Viewer id is resolved lazily on the first real candidate, so a repo with
    no stale merged worktree never makes the viewer call."""
    monkeypatch.setenv("LINEAR_API_KEY", "k")
    ctx = _transition_ctx(tmp_path)
    patches = _transition_patches()
    patches[0] = patch.object(cycle, "is_ancestor", return_value=False)  # not stale
    with (
        _enter_all(patches),
        patch.object(cycle, "fetch_viewer_id") as viewer,
        patch.object(cycle, "update_ticket_state") as upd,
    ):
        cycle._transition_merged_tickets(ctx)
    viewer.assert_not_called()
    upd.assert_not_called()


def test_transition_skips_when_viewer_none(tmp_path, monkeypatch):
    """A set key but unresolvable viewer → move nothing, no marker (so a
    transient viewer failure retries next tick), no meta fetch."""
    monkeypatch.setenv("LINEAR_API_KEY", "k")
    ctx = _transition_ctx(tmp_path)
    with (
        _enter_all(_transition_patches(viewer=None)),
        patch.object(cycle, "fetch_ticket_meta") as meta_mock,
        patch.object(cycle, "update_ticket_state") as upd,
    ):
        cycle._transition_merged_tickets(ctx)
    meta_mock.assert_not_called()
    upd.assert_not_called()
    assert "merged-done:o/n:PE-1" not in ctx.pill_state


def test_transition_viewer_and_team_states_fetched_once(tmp_path, monkeypatch):
    """Across multiple eligible tickets in one tick, the viewer is resolved once
    (cached) and a shared team's states are fetched once."""
    monkeypatch.setenv("LINEAR_API_KEY", "k")
    ctx = _transition_ctx(tmp_path)
    wt2_path = tmp_path / "repo-feat2"
    wt2_path.mkdir(exist_ok=True)
    ctx.wts.append(
        Worktree(path=wt2_path, branch="khivi/feat2", dirty_count=0, is_primary=False)
    )
    ctx.merged_branches["khivi/feat2"] = "cafe"
    payloads = {
        "khivi/feat": {"ticket": {"tickets": [{"id": "PE-1", "state": "Dev Done"}]}},
        "khivi/feat2": {"ticket": {"tickets": [{"id": "PE-2", "state": "Dev Done"}]}},
    }
    metas = {
        "PE-1": {
            "id": "u1",
            "state": "Dev Done",
            "type": "completed",
            "assignee_id": "u-me",
            "team_id": "t-1",
        },
        "PE-2": {
            "id": "u2",
            "state": "Dev Done",
            "type": "completed",
            "assignee_id": "u-me",
            "team_id": "t-1",
        },
    }
    with (
        patch.object(cycle, "is_ancestor", return_value=True),
        patch.object(
            cycle, "find_pr_payload", side_effect=lambda b, n: payloads.get(b)
        ),
        patch.object(cycle, "fetch_viewer_id", return_value="u-me") as viewer,
        patch.object(
            cycle, "fetch_ticket_meta", side_effect=lambda t, **_kw: metas.get(t)
        ),
        patch.object(
            cycle, "fetch_team_states", return_value={"done": "s-done"}
        ) as teams,
        patch.object(cycle, "update_ticket_state", return_value=True) as upd,
    ):
        cycle._transition_merged_tickets(ctx)
    assert viewer.call_count == 1  # resolved once, cached for the second ticket
    assert teams.call_count == 1  # same team → one fetch
    assert upd.call_count == 2


# ── _transition_merged_jira: the opt-in Jira transition at OPEN→MERGED ───────

_JIRA_CFG = {
    "tickets": {
        "provider": "jira",
        "site_url": "https://acme.atlassian.net",
        "email": "me@acme.com",
        "close_on_merge": True,
    }
}


def _jira_transition_ctx(tmp_path, *, cfg=None, branch="khivi/feat"):
    wt_path = tmp_path / "repo-feat"
    wt_path.mkdir(exist_ok=True)
    wt = Worktree(path=wt_path, branch=branch, dirty_count=0, is_primary=False)
    return cycle.RepoCycle(
        cfg=cfg if cfg is not None else dict(_JIRA_CFG),
        repo_path=tmp_path,
        owner="o",
        name="n",
        self_user="khivi",
        wts=[wt],
        prs=[],
        tracked={},
        names={},
        cwds={},
        merged_branches={branch: "deadbeef"},
        merged_branches_deep={},
        pill_state={},
        dry=False,
        headless=False,
        repo_entry={},
    )


def _jira_patches(*, myself="acc-me", meta=None, payload=None):
    if payload is None:
        payload = {"ticket": {"tickets": [{"id": "PROJ-1", "state": "Dev Done"}]}}
    if meta is None:
        meta = {"status": "Dev Done", "assignee_id": "acc-me"}
    return [
        patch.object(cycle, "is_ancestor", return_value=True),
        patch.object(cycle, "find_pr_payload", return_value=payload),
        patch.object(cycle, "jira_fetch_myself", return_value=myself),
        patch.object(cycle, "jira_fetch_issue_meta", return_value=meta),
    ]


def test_jira_transition_happy_path(tmp_path, monkeypatch):
    monkeypatch.setenv("JIRA_API_TOKEN", "tok")
    ctx = _jira_transition_ctx(tmp_path)
    with (
        _enter_all(_jira_patches()),
        patch.object(cycle, "jira_transition_issue", return_value=True) as tr,
    ):
        cycle._transition_merged_tickets(ctx)
    tr.assert_called_once_with(
        "PROJ-1",
        "Done",
        site_url="https://acme.atlassian.net",
        email="me@acme.com",
        token="tok",
    )
    assert ctx.pill_state.get("merged-done:o/n:PROJ-1") is True


def test_jira_transition_noop_when_flag_off(tmp_path, monkeypatch):
    monkeypatch.setenv("JIRA_API_TOKEN", "tok")
    cfg = {"tickets": {**_JIRA_CFG["tickets"], "close_on_merge": False}}
    ctx = _jira_transition_ctx(tmp_path, cfg=cfg)
    with (
        _enter_all(_jira_patches()),
        patch.object(cycle, "jira_transition_issue") as tr,
    ):
        cycle._transition_merged_tickets(ctx)
    tr.assert_not_called()


def test_jira_transition_noop_when_no_token(tmp_path, monkeypatch):
    monkeypatch.delenv("JIRA_API_TOKEN", raising=False)
    ctx = _jira_transition_ctx(tmp_path)
    with (
        _enter_all(_jira_patches()),
        patch.object(cycle, "jira_transition_issue") as tr,
    ):
        cycle._transition_merged_tickets(ctx)
    tr.assert_not_called()


def test_jira_transition_skips_other_assignee(tmp_path, monkeypatch):
    monkeypatch.setenv("JIRA_API_TOKEN", "tok")
    ctx = _jira_transition_ctx(tmp_path)
    meta = {"status": "Dev Done", "assignee_id": "acc-other"}
    with (
        _enter_all(_jira_patches(meta=meta)),
        patch.object(cycle, "jira_transition_issue") as tr,
    ):
        cycle._transition_merged_tickets(ctx)
    tr.assert_not_called()
    # Evaluated → marker set so a kept merged worktree doesn't re-query.
    assert ctx.pill_state.get("merged-done:o/n:PROJ-1") is True


def test_jira_transition_skips_already_at_target(tmp_path, monkeypatch):
    monkeypatch.setenv("JIRA_API_TOKEN", "tok")
    ctx = _jira_transition_ctx(tmp_path)
    meta = {"status": "Done", "assignee_id": "acc-me"}
    with (
        _enter_all(_jira_patches(meta=meta)),
        patch.object(cycle, "jira_transition_issue") as tr,
    ):
        cycle._transition_merged_tickets(ctx)
    tr.assert_not_called()


def test_jira_transition_failed_clears_marker(tmp_path, monkeypatch):
    monkeypatch.setenv("JIRA_API_TOKEN", "tok")
    ctx = _jira_transition_ctx(tmp_path)
    with (
        _enter_all(_jira_patches()),
        patch.object(cycle, "jira_transition_issue", return_value=False),
    ):
        cycle._transition_merged_tickets(ctx)
    # Marker cleared so a later tick retries.
    assert "merged-done:o/n:PROJ-1" not in ctx.pill_state


def test_jira_transition_skips_when_myself_none(tmp_path, monkeypatch):
    monkeypatch.setenv("JIRA_API_TOKEN", "tok")
    ctx = _jira_transition_ctx(tmp_path)
    with (
        _enter_all(_jira_patches(myself=None)),
        patch.object(cycle, "jira_transition_issue") as tr,
    ):
        cycle._transition_merged_tickets(ctx)
    tr.assert_not_called()
    # No marker → transient identity failure retries next tick.
    assert "merged-done:o/n:PROJ-1" not in ctx.pill_state


# ── _transition_merged_trello: the opt-in Trello card move at OPEN→MERGED ────

_TRELLO_CFG = {
    "tickets": {
        "provider": "trello",
        "merge_done": "Done",
        "close_on_merge": True,
    }
}


def _trello_transition_ctx(tmp_path, *, cfg=None, branch="khivi/feat"):
    wt_path = tmp_path / "repo-feat"
    wt_path.mkdir(exist_ok=True)
    wt = Worktree(path=wt_path, branch=branch, dirty_count=0, is_primary=False)
    return cycle.RepoCycle(
        cfg=cfg if cfg is not None else dict(_TRELLO_CFG),
        repo_path=tmp_path,
        owner="o",
        name="n",
        self_user="khivi",
        wts=[wt],
        prs=[],
        tracked={},
        names={},
        cwds={},
        merged_branches={branch: "deadbeef"},
        merged_branches_deep={},
        pill_state={},
        dry=False,
        headless=False,
        repo_entry={},
    )


def _trello_patches(*, myself="mem-me", meta=None, payload=None):
    if payload is None:
        payload = {"ticket": {"tickets": [{"id": "aB3dZ9", "state": "Doing"}]}}
    if meta is None:
        meta = {"list": "Doing", "board": "b1", "members": ["mem-me"]}
    return [
        patch.object(cycle, "is_ancestor", return_value=True),
        patch.object(cycle, "find_pr_payload", return_value=payload),
        patch.object(cycle, "trello_fetch_myself", return_value=myself),
        patch.object(cycle, "trello_fetch_card_meta", return_value=meta),
    ]


def _trello_env(monkeypatch):
    monkeypatch.setenv("TRELLO_API_KEY", "k")
    monkeypatch.setenv("TRELLO_API_TOKEN", "tok")


def test_trello_transition_happy_path(tmp_path, monkeypatch):
    _trello_env(monkeypatch)
    ctx = _trello_transition_ctx(tmp_path)
    with (
        _enter_all(_trello_patches()),
        patch.object(cycle, "trello_move_card", return_value=True) as mv,
    ):
        cycle._transition_merged_tickets(ctx)
    mv.assert_called_once_with("aB3dZ9", "Done", key="k", token="tok")
    assert ctx.pill_state.get("merged-done:o/n:aB3dZ9") is True


def test_trello_transition_noop_when_flag_off(tmp_path, monkeypatch):
    _trello_env(monkeypatch)
    cfg = {"tickets": {**_TRELLO_CFG["tickets"], "close_on_merge": False}}
    ctx = _trello_transition_ctx(tmp_path, cfg=cfg)
    with (
        _enter_all(_trello_patches()),
        patch.object(cycle, "trello_move_card") as mv,
    ):
        cycle._transition_merged_tickets(ctx)
    mv.assert_not_called()


def test_trello_transition_noop_when_no_target_list(tmp_path, monkeypatch):
    # No merge_done_list configured → the move is inert (no safe default).
    _trello_env(monkeypatch)
    cfg = {"tickets": {"provider": "trello", "close_on_merge": True}}
    ctx = _trello_transition_ctx(tmp_path, cfg=cfg)
    with (
        _enter_all(_trello_patches()),
        patch.object(cycle, "trello_move_card") as mv,
    ):
        cycle._transition_merged_tickets(ctx)
    mv.assert_not_called()


def test_trello_transition_noop_when_no_creds(tmp_path, monkeypatch):
    monkeypatch.delenv("TRELLO_API_KEY", raising=False)
    monkeypatch.delenv("TRELLO_API_TOKEN", raising=False)
    ctx = _trello_transition_ctx(tmp_path)
    with (
        _enter_all(_trello_patches()),
        patch.object(cycle, "trello_move_card") as mv,
    ):
        cycle._transition_merged_tickets(ctx)
    mv.assert_not_called()


def test_trello_transition_skips_other_member(tmp_path, monkeypatch):
    _trello_env(monkeypatch)
    ctx = _trello_transition_ctx(tmp_path)
    meta = {"list": "Doing", "board": "b1", "members": ["mem-other"]}
    with (
        _enter_all(_trello_patches(meta=meta)),
        patch.object(cycle, "trello_move_card") as mv,
    ):
        cycle._transition_merged_tickets(ctx)
    mv.assert_not_called()
    # Evaluated → marker set so a kept merged worktree doesn't re-query.
    assert ctx.pill_state.get("merged-done:o/n:aB3dZ9") is True


def test_trello_transition_skips_already_on_target_list(tmp_path, monkeypatch):
    _trello_env(monkeypatch)
    ctx = _trello_transition_ctx(tmp_path)
    meta = {"list": "Done", "board": "b1", "members": ["mem-me"]}
    with (
        _enter_all(_trello_patches(meta=meta)),
        patch.object(cycle, "trello_move_card") as mv,
    ):
        cycle._transition_merged_tickets(ctx)
    mv.assert_not_called()


def test_trello_transition_failed_clears_marker(tmp_path, monkeypatch):
    _trello_env(monkeypatch)
    ctx = _trello_transition_ctx(tmp_path)
    with (
        _enter_all(_trello_patches()),
        patch.object(cycle, "trello_move_card", return_value=False),
    ):
        cycle._transition_merged_tickets(ctx)
    # Marker cleared so a later tick retries.
    assert "merged-done:o/n:aB3dZ9" not in ctx.pill_state


def test_trello_transition_skips_when_myself_none(tmp_path, monkeypatch):
    _trello_env(monkeypatch)
    ctx = _trello_transition_ctx(tmp_path)
    with (
        _enter_all(_trello_patches(myself=None)),
        patch.object(cycle, "trello_fetch_card_meta") as meta_mock,
        patch.object(cycle, "trello_move_card") as mv,
    ):
        cycle._transition_merged_tickets(ctx)
    meta_mock.assert_not_called()
    mv.assert_not_called()
    # No marker → transient identity failure retries next tick.
    assert "merged-done:o/n:aB3dZ9" not in ctx.pill_state


# ── _cached_linear_identity / _cached_viewer_id — cross-tick identity cache ──


def test_cached_linear_identity_caches_within_ttl(tmp_path):
    ctx = _stub_repo_cycle(tmp_path)
    ctx.cfg = {"slow_poll_interval_seconds": 300}
    calls: list[int] = []

    def fetch():
        calls.append(1)
        return "v"

    with patch.object(cycle.time, "time", return_value=1000.0):
        assert cycle._cached_linear_identity(ctx, "k", fetch) == "v"
        assert cycle._cached_linear_identity(ctx, "k", fetch) == "v"
    assert len(calls) == 1  # second call served from the cache


def test_cached_linear_identity_refetches_when_stale(tmp_path):
    ctx = _stub_repo_cycle(tmp_path)
    ctx.cfg = {"slow_poll_interval_seconds": 300}  # identity TTL = 12 × 300 = 3600
    calls: list[int] = []

    def fetch():
        calls.append(1)
        return "v"

    with patch.object(cycle.time, "time", return_value=1000.0):
        cycle._cached_linear_identity(ctx, "k", fetch)
    with patch.object(cycle.time, "time", return_value=1000.0 + 3601):
        cycle._cached_linear_identity(ctx, "k", fetch)
    assert len(calls) == 2


def test_cached_linear_identity_does_not_cache_falsy(tmp_path):
    ctx = _stub_repo_cycle(tmp_path)
    calls: list[int] = []

    def fetch():
        calls.append(1)
        return None

    with patch.object(cycle.time, "time", return_value=1000.0):
        assert cycle._cached_linear_identity(ctx, "k", fetch) is None
        assert cycle._cached_linear_identity(ctx, "k", fetch) is None
    assert len(calls) == 2  # a falsy result is never cached → retried
    assert "k" not in ctx.pill_state


@pytest.mark.covers("tickets.identity-cache-secret~1")
def test_cached_viewer_id_keyed_by_api_key_fingerprint(tmp_path):
    ctx = _stub_repo_cycle(tmp_path)
    with (
        patch.object(cycle, "fetch_viewer_id", return_value="u-1") as fetch,
        patch.object(cycle.time, "time", return_value=1000.0),
    ):
        assert cycle._cached_viewer_id(ctx, "key-one") == "u-1"
        assert cycle._cached_viewer_id(ctx, "key-one") == "u-1"  # hit, same key
        # Rotate the key → different fingerprint → cache miss → refetch.
        fetch.return_value = "u-2"
        assert cycle._cached_viewer_id(ctx, "key-two") == "u-2"
    assert fetch.call_count == 2
    assert not any("key-one" in k or "key-two" in k for k in ctx.pill_state)


# ── _spawn_missing_workspaces background creation + _bg_spawn_pr ─────────────


def _pr_n(number: int, branch: str, *, author: str = "khivi") -> PR:
    return PR(
        number=number,
        title="t",
        branch=branch,
        url="",
        author=author,
        is_draft=False,
        review_decision="APPROVED",
        mergeable="MERGEABLE",
        ci="passed",
        unaddressed=0,
        total_from_others=0,
        state="OPEN",
    )


@pytest.fixture(autouse=True)
def _own_heads(monkeypatch):
    """Orphan spawns ask gh who owns the head. No test here may reach real gh."""
    monkeypatch.setattr(cycle, "head_is_foreign", lambda *_a: False)


def _spawn_ctx(
    tmp_path,
    *,
    prs=None,
    wts=None,
    tracked=None,
    review_candidates=None,
    pill_state=None,
    names=None,
    cwds=None,
    dry=False,
):
    return cycle.RepoCycle(
        cfg={},
        repo_path=tmp_path,
        owner="o",
        name="n",
        self_user="khivi",
        wts=wts or [],
        prs=prs or [],
        tracked=tracked or {},
        names=names or {},
        cwds=cwds or {},
        merged_branches={},
        merged_branches_deep={},
        pill_state={} if pill_state is None else pill_state,
        dry=dry,
        headless=False,
        review_candidates=review_candidates or [],
    )


def _aged(seconds: float = 3600.0):
    """Report every worktree as `seconds` old, past `_SPAWN_ADOPT_GRACE_SECONDS`.

    A `tmp_path` worktree is created milliseconds before the assertion, so the
    adoption grace would otherwise suppress every spawn these tests exercise.
    """
    return patch.object(cycle, "worktree_age_seconds", return_value=seconds)


def test_spawn_missing_bg_spawns_my_pr_without_worktree(tmp_path):
    """My open PR with no worktree → background create (not a WARN)."""
    ctx = _spawn_ctx(tmp_path, prs=[_pr_n(7, "khivi/feat")], wts=[])
    with (
        patch.object(cycle, "_bg_spawn_pr") as bg,
        patch.object(cycle, "spawn_pr_workspace") as sp,
        patch.object(cycle, "spawn_orphan_workspace"),
    ):
        cycle._spawn_missing_workspaces(ctx, {"name": "n"})
    bg.assert_called_once_with(ctx, "n", 7, "khivi/feat", review=False)
    sp.assert_not_called()


@pytest.mark.covers("spawn.requires-mod~2")
def test_spawn_missing_without_the_mod_launches_nothing(tmp_path, capsys):
    """No `--pr` child, no in-process spawn: the child would only exit 2,
    retry on backoff and fill the spawn-failures screen."""
    ctx = _spawn_ctx(tmp_path, prs=[_pr_n(7, "khivi/feat")], wts=[])
    with (
        patch.object(cycle, "mod_missing_for_spawn", return_value=True),
        patch.object(cycle, "_bg_spawn_pr") as bg,
        patch.object(cycle, "spawn_pr_workspace") as sp,
        patch.object(cycle, "spawn_orphan_workspace") as so,
    ):
        cycle._spawn_missing_workspaces(ctx, {"name": "n"})
    bg.assert_not_called()
    sp.assert_not_called()
    so.assert_not_called()
    assert capsys.readouterr().out == ""


@pytest.mark.covers("spawn.opt-out~2")
def test_spawn_missing_no_worktree_repo_never_auto_spawns(tmp_path):
    """A `use_worktree: false` repo (bare `cockpit new`) opts out of all
    auto-spawning, even with a matching open PR that would otherwise be created."""
    ctx = _spawn_ctx(tmp_path, prs=[_pr_n(7, "khivi/feat")], wts=[])
    with (
        patch.object(cycle, "_bg_spawn_pr") as bg,
        patch.object(cycle, "spawn_pr_workspace") as sp,
        patch.object(cycle, "spawn_orphan_workspace") as so,
    ):
        cycle._spawn_missing_workspaces(ctx, {"name": "n", "use_worktree": False})
    bg.assert_not_called()
    sp.assert_not_called()
    so.assert_not_called()


def test_spawn_missing_orphan_skips_name_clash_different_path(tmp_path, capsys):
    """A PR-less orphan whose branch label is already used by a workspace rooted
    at a different, existing path is a cross-repo clash → skip + log, never
    spawn a duplicate-named workspace that would churn every cycle."""
    orphan_wt = tmp_path / "fonx-groups"
    orphan_wt.mkdir()
    other_repo_ws = tmp_path / "other" / "fonx-groups"
    other_repo_ws.mkdir(parents=True)
    ctx = _spawn_ctx(
        tmp_path,
        wts=[
            Worktree(path=orphan_wt, branch="khivi/fonx-groups", branch_prefix="khivi/")
        ],
        names={"workspace:1": "fonx-groups"},
        cwds={"workspace:1": other_repo_ws},
    )
    with (
        patch.object(cycle, "_bg_spawn_pr"),
        patch.object(cycle, "spawn_pr_workspace"),
        patch.object(cycle, "spawn_orphan_workspace") as orphan,
    ):
        cycle._spawn_missing_workspaces(ctx, {"name": "n"})
    orphan.assert_not_called()
    out = capsys.readouterr().out
    assert "orphan-spawn fonx-groups — workspace name already used by" in out
    assert str(other_repo_ws) in out


def test_spawn_missing_orphan_spawns_when_clash_cwd_missing(tmp_path):
    """A same-named workspace whose cwd no longer exists must NOT suppress the
    orphan spawn — that dead workspace is reaped by close_gone_cwd_workspaces,
    so deferring to it would strand the orphan forever."""
    orphan_wt = tmp_path / "fonx-groups"
    orphan_wt.mkdir()
    dead_ws = tmp_path / "gone" / "fonx-groups"  # never created on disk
    ctx = _spawn_ctx(
        tmp_path,
        wts=[Worktree(path=orphan_wt, branch="khivi/fonx-groups")],
        names={"workspace:1": "fonx-groups"},
        cwds={"workspace:1": dead_ws},
    )
    with (
        patch.object(cycle, "_bg_spawn_pr"),
        patch.object(cycle, "spawn_pr_workspace"),
        patch.object(cycle, "spawn_orphan_workspace") as orphan,
        _aged(),
    ):
        cycle._spawn_missing_workspaces(ctx, {"name": "n"})
    orphan.assert_called_once()
    assert orphan.call_args.args[0] is ctx.wts[0]


@pytest.mark.covers("spawn.adopt-grace~1")
def test_spawn_missing_orphan_skips_worktree_still_settling(tmp_path, capsys):
    """The `cockpit new` race: that command creates the worktree, then creates
    its workspace as a separate step, so a poll landing between the two sees a
    worktree no workspace covers and adopts it as an orphan — a SECOND workspace
    on one worktree, each running its own Claude on the same task. A worktree
    younger than the grace is left alone."""
    orphan_wt = tmp_path / "schemagen"
    orphan_wt.mkdir()
    ctx = _spawn_ctx(
        tmp_path,
        wts=[Worktree(path=orphan_wt, branch="khivi/schemagen")],
    )
    with (
        patch.object(cycle, "_bg_spawn_pr"),
        patch.object(cycle, "spawn_pr_workspace"),
        patch.object(cycle, "spawn_orphan_workspace") as orphan,
        _aged(2.0),  # the observed gap between worktree and workspace
    ):
        cycle._spawn_missing_workspaces(ctx, {"name": "n"})
    orphan.assert_not_called()
    assert "orphan-spawn schemagen — worktree is 2s old" in capsys.readouterr().out


def test_spawn_missing_orphan_skips_merged_branch(tmp_path, capsys):
    """A PR-less worktree whose branch already merged (merge head still
    reachable from HEAD) is awaiting autoclose, so adopting it would open a
    workspace on work that is about to be torn down."""
    orphan_wt = tmp_path / "done"
    orphan_wt.mkdir()
    ctx = _spawn_ctx(tmp_path, wts=[Worktree(path=orphan_wt, branch="khivi/done")])
    ctx.merged_branches = {"khivi/done": "deadbeef"}
    with (
        patch.object(cycle, "_bg_spawn_pr"),
        patch.object(cycle, "spawn_pr_workspace"),
        patch.object(cycle, "spawn_orphan_workspace") as orphan,
        patch.object(cycle, "is_ancestor", return_value=True),
        _aged(),
    ):
        cycle._spawn_missing_workspaces(ctx, {"name": "n"})
    orphan.assert_not_called()
    assert "branch khivi/done has merged PR" in capsys.readouterr().out


def test_spawn_missing_orphan_spawns_when_merge_head_diverged(tmp_path):
    """Contrast: the branch name was reused for new work (merge head no longer an
    ancestor of HEAD), so the worktree is live and is adopted."""
    orphan_wt = tmp_path / "reused"
    orphan_wt.mkdir()
    ctx = _spawn_ctx(tmp_path, wts=[Worktree(path=orphan_wt, branch="khivi/reused")])
    ctx.merged_branches = {"khivi/reused": "deadbeef"}
    with (
        patch.object(cycle, "_bg_spawn_pr"),
        patch.object(cycle, "spawn_pr_workspace"),
        patch.object(cycle, "spawn_orphan_workspace") as orphan,
        patch.object(cycle, "is_ancestor", return_value=False),
        _aged(),
    ):
        cycle._spawn_missing_workspaces(ctx, {"name": "n"})
    orphan.assert_called_once()


def test_spawn_missing_orphan_spawns_once_grace_elapsed(tmp_path):
    """The grace defers adoption, it never disables it: the same orphan past
    `_SPAWN_ADOPT_GRACE_SECONDS` is spawned as before."""
    orphan_wt = tmp_path / "schemagen"
    orphan_wt.mkdir()
    ctx = _spawn_ctx(
        tmp_path,
        wts=[Worktree(path=orphan_wt, branch="khivi/schemagen")],
    )
    with (
        patch.object(cycle, "_bg_spawn_pr"),
        patch.object(cycle, "spawn_pr_workspace"),
        patch.object(cycle, "spawn_orphan_workspace") as orphan,
        _aged(cycle._SPAWN_ADOPT_GRACE_SECONDS),
    ):
        cycle._spawn_missing_workspaces(ctx, {"name": "n"})
    orphan.assert_called_once()


@pytest.mark.covers("spawn.adopt-grace~1")
def test_spawn_missing_pr_match_skips_worktree_still_settling(tmp_path):
    """`cockpit new --pr` races the same way — the worktree matches an open PR
    before its workspace exists, so the matched-PR path would spawn the duplicate
    instead of the orphan path. Same gate, both call sites."""
    pr_wt = tmp_path / "feat"
    pr_wt.mkdir()
    ctx = _spawn_ctx(
        tmp_path,
        prs=[_pr_n(7, "khivi/feat")],
        wts=[Worktree(path=pr_wt, branch="khivi/feat")],
    )
    with (
        patch.object(cycle, "_bg_spawn_pr"),
        patch.object(cycle, "spawn_pr_workspace") as sp,
        patch.object(cycle, "spawn_orphan_workspace"),
        _aged(2.0),
    ):
        cycle._spawn_missing_workspaces(ctx, {"name": "n"})
    sp.assert_not_called()

    with (
        patch.object(cycle, "_bg_spawn_pr"),
        patch.object(cycle, "spawn_pr_workspace") as sp,
        patch.object(cycle, "spawn_orphan_workspace"),
        _aged(),
    ):
        cycle._spawn_missing_workspaces(ctx, {"name": "n"})
    sp.assert_called_once()


def _held_ctx(tmp_path, *, prs=None, host_open=True):
    """Session launched in `host`, now `cd`'d into worktree `wt` (records the
    transcript where `session_cwds` will find it)."""
    from cockpit.lib import transcript

    host, wt = tmp_path / "host", tmp_path / "feat"
    host.mkdir()
    wt.mkdir()
    proj = transcript.CLAUDE_PROJECTS_DIR / transcript._claude_project_slug(host)
    proj.mkdir(parents=True)
    (proj / "s.jsonl").write_text(json.dumps({"cwd": str(wt)}) + "\n")
    ctx = _spawn_ctx(
        tmp_path,
        prs=prs,
        wts=[Worktree(path=wt, branch="khivi/feat")],
        cwds={"workspace:1": host} if host_open else {},
    )
    return ctx, host


@pytest.mark.covers("spawn.held-elsewhere~1")
def test_spawn_missing_orphan_skips_worktree_held_by_another_session(tmp_path, capsys):
    """A session started in another workspace has `cd`'d into the orphan; that
    workspace's cwd never followed, so path matching alone attaches a duplicate."""
    ctx, host = _held_ctx(tmp_path)
    with (
        patch.object(cycle, "_bg_spawn_pr"),
        patch.object(cycle, "spawn_pr_workspace"),
        patch.object(cycle, "spawn_orphan_workspace") as orphan,
        _aged(),
    ):
        cycle._spawn_missing_workspaces(ctx, {"name": "n"})
    orphan.assert_not_called()
    out = capsys.readouterr().out
    assert "orphan-spawn feat — held by the session in" in out
    assert str(host.resolve()) in out


@pytest.mark.covers("spawn.held-elsewhere~1")
def test_spawn_missing_pr_match_skips_worktree_held_by_another_session(tmp_path):
    ctx, _ = _held_ctx(tmp_path, prs=[_pr_n(7, "khivi/feat")])
    with (
        patch.object(cycle, "_bg_spawn_pr"),
        patch.object(cycle, "spawn_pr_workspace") as sp,
        patch.object(cycle, "spawn_orphan_workspace"),
        _aged(),
    ):
        cycle._spawn_missing_workspaces(ctx, {"name": "n"})
    sp.assert_not_called()


@pytest.mark.covers("spawn.held-elsewhere~1")
def test_spawn_missing_spawns_once_the_holding_workspace_closes(tmp_path):
    ctx, _ = _held_ctx(tmp_path, host_open=False)
    with (
        patch.object(cycle, "_bg_spawn_pr"),
        patch.object(cycle, "spawn_pr_workspace"),
        patch.object(cycle, "spawn_orphan_workspace") as orphan,
        _aged(),
    ):
        cycle._spawn_missing_workspaces(ctx, {"name": "n"})
    orphan.assert_called_once()


@pytest.mark.covers("spawn.held-elsewhere-unreadable~1")
def test_spawn_missing_held_check_fails_open_when_transcripts_unreadable(tmp_path):
    ctx, _ = _held_ctx(tmp_path)
    with (
        patch.object(cycle, "_bg_spawn_pr"),
        patch.object(cycle, "spawn_pr_workspace"),
        patch.object(cycle, "spawn_orphan_workspace") as orphan,
        patch.object(cycle.transcript, "session_cwds", return_value=None),
        _aged(),
    ):
        cycle._spawn_missing_workspaces(ctx, {"name": "n"})
    orphan.assert_called_once()


def test_spawn_missing_unstattable_worktree_fails_open(tmp_path):
    """`worktree_age_seconds` returns `inf` when the path can't be stat'd. That
    must read as "old enough" and spawn — a filesystem hiccup withholding a
    workspace forever is worse than the duplicate this gate prevents."""
    ctx = _spawn_ctx(
        tmp_path,
        wts=[Worktree(path=tmp_path / "never-created", branch="khivi/gone")],
    )
    with (
        patch.object(cycle, "_bg_spawn_pr"),
        patch.object(cycle, "spawn_pr_workspace"),
        patch.object(cycle, "spawn_orphan_workspace") as orphan,
    ):
        cycle._spawn_missing_workspaces(ctx, {"name": "n"})
    orphan.assert_called_once()


def test_spawn_missing_review_candidates_filtered(tmp_path):
    """review_prs: spawn a review worktree for each other-authored open PR
    without a worktree; skip mine and skip ones already checked out."""
    from cockpit.lib.gh import OpenPRHead

    ctx = _spawn_ctx(
        tmp_path,
        prs=[],
        wts=[Worktree(path=tmp_path / "wt", branch="coworker/has-wt")],
        review_candidates=[
            OpenPRHead(
                20, "coworker/new", "coworker", "COLLABORATOR"
            ),  # → review spawn
            OpenPRHead(21, "khivi/mine", "khivi", "COLLABORATOR"),  # skip: mine
            OpenPRHead(
                22, "coworker/has-wt", "coworker", "COLLABORATOR"
            ),  # skip: worktree exists
        ],
    )
    with (
        patch.object(cycle, "_bg_spawn_pr") as bg,
        patch.object(cycle, "spawn_pr_workspace"),
        patch.object(cycle, "spawn_orphan_workspace"),
    ):
        cycle._spawn_missing_workspaces(ctx, {"name": "n"})
    review_calls = [c for c in bg.call_args_list if c.kwargs.get("review")]
    assert len(review_calls) == 1
    assert review_calls[0].args == (ctx, "n", 20, "coworker/new")


def test_spawn_missing_review_skips_dependabot_by_default(tmp_path):
    """A dependabot PR is a review candidate, but the default `dependabot: false`
    skips it; `dependabot: true` opts back in."""
    from cockpit.lib.gh import OpenPRHead

    def _run(repo_entry):
        ctx = _spawn_ctx(
            tmp_path,
            review_candidates=[
                OpenPRHead(30, "dependabot/npm/x", "dependabot", "COLLABORATOR")
            ],
        )
        with (
            patch.object(cycle, "_bg_spawn_pr") as bg,
            patch.object(cycle, "spawn_pr_workspace"),
            patch.object(cycle, "spawn_orphan_workspace"),
        ):
            cycle._spawn_missing_workspaces(ctx, repo_entry)
        return [c for c in bg.call_args_list if c.kwargs.get("review")]

    assert _run({"name": "n"}) == []
    assert len(_run({"name": "n", "dependabot": True})) == 1


def test_spawn_missing_review_skips_external_by_default(tmp_path):
    """A PR from a non-collaborator (authorAssociation not in
    OWNER/MEMBER/COLLABORATOR) is skipped by default — untrusted external
    content shouldn't reach an auto-spawned Bash-capable review agent.
    `review_external: true` opts back in; MEMBER/OWNER/COLLABORATOR always spawn."""
    from cockpit.lib.gh import OpenPRHead

    def _run(repo_entry, candidates):
        ctx = _spawn_ctx(tmp_path, review_candidates=candidates)
        with (
            patch.object(cycle, "_bg_spawn_pr") as bg,
            patch.object(cycle, "spawn_pr_workspace"),
            patch.object(cycle, "spawn_orphan_workspace"),
        ):
            cycle._spawn_missing_workspaces(ctx, repo_entry)
        return [c for c in bg.call_args_list if c.kwargs.get("review")]

    external = [OpenPRHead(40, "outside/x", "rando", "CONTRIBUTOR")]
    assert _run({"name": "n"}, external) == []
    assert len(_run({"name": "n", "review_external": True}, external)) == 1

    for assoc in ("OWNER", "MEMBER", "COLLABORATOR"):
        cand = [OpenPRHead(41, "outside/y", "coworker", assoc)]
        assert len(_run({"name": "n"}, cand)) == 1


def test_bg_spawn_pr_dry_run_does_not_launch(tmp_path, capsys):
    ctx = _spawn_ctx(tmp_path, dry=True)
    with patch.object(cycle.subprocess, "Popen") as popen:
        cycle._bg_spawn_pr(ctx, "n", 9, "khivi/x", review=False)
    popen.assert_not_called()
    assert "bg-spawn #9" in capsys.readouterr().out
    assert "spawn:o/n:khivi/x" not in ctx.pill_state


@pytest.mark.covers("spawn.survives-upgrade~1")
def test_bg_spawn_pr_launches_records_and_guards(tmp_path, monkeypatch):
    monkeypatch.setattr(cycle, "_SPAWN_LOG", tmp_path / "spawn.log")
    monkeypatch.setattr(cycle, "stable_python", lambda: "/opt/stable/python")
    ctx = _spawn_ctx(tmp_path)
    with (
        patch.object(cycle.subprocess, "Popen") as popen,
        patch.object(cycle.time, "monotonic", return_value=100.0),
    ):
        cycle._bg_spawn_pr(ctx, "n", 9, "coworker/x", review=True)
        # Second call within the in-flight TTL is suppressed.
        cycle._bg_spawn_pr(ctx, "n", 9, "coworker/x", review=True)
    assert popen.call_count == 1
    argv = popen.call_args.args[0]
    assert "--auto" not in argv
    # Upgrade-stable interpreter; module dispatch, not spawn.py.
    assert argv[:5] == ["/opt/stable/python", "-P", "-m", "cockpit.cli", "new"]
    # review=True with `skills.review` unset sends no --review-command at all;
    # the child falls back to the same bundled prose.
    assert argv[5:] == ["--pr", "9", "--repo", "n", "--review"]
    assert ctx.pill_state["spawn:o/n:coworker/x"] == 100.0
    [row] = read_actions()  # the suppressed second call logs nothing
    assert (row["action"], row["actor"]) == ("spawn", "daemon")
    assert row["detail"]["pr"] == 9


def test_bg_spawn_pr_unopenable_log_still_launches_to_devnull(tmp_path, monkeypatch):
    monkeypatch.setattr(cycle, "_SPAWN_LOG", tmp_path / "no-such-dir" / "spawn.log")
    ctx = _spawn_ctx(tmp_path)
    with patch.object(cycle.subprocess, "Popen") as popen:
        cycle._bg_spawn_pr(ctx, "n", 9, "khivi/x", review=False)
    assert popen.call_args.kwargs["stdout"] == cycle.subprocess.DEVNULL
    assert "spawn:o/n:khivi/x" in ctx.pill_state


def test_bg_spawn_pr_launch_failure_warns_and_records_nothing(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.setattr(cycle, "_SPAWN_LOG", tmp_path / "spawn.log")
    ctx = _spawn_ctx(tmp_path)
    with patch.object(cycle.subprocess, "Popen", side_effect=OSError("no exec")):
        cycle._bg_spawn_pr(ctx, "n", 9, "khivi/x", review=False)
    assert "bg-spawn #9: failed to launch" in capsys.readouterr().err
    assert "spawn:o/n:khivi/x" not in ctx.pill_state
    assert read_actions() == []


def test_bg_spawn_pr_passes_custom_review_command(tmp_path, monkeypatch):
    monkeypatch.setattr(cycle, "_SPAWN_LOG", tmp_path / "spawn.log")
    ctx = _spawn_ctx(tmp_path)
    ctx.repo_entry = {"skills": {"review": "/pr-review"}}
    with (
        patch.object(cycle.subprocess, "Popen") as popen,
        patch.object(cycle.time, "monotonic", return_value=1.0),
    ):
        cycle._bg_spawn_pr(ctx, "n", 9, "coworker/x", review=True)
    argv = popen.call_args.args[0]
    assert argv[-2:] == ["--review-command", "/pr-review"]


@pytest.mark.covers("spawn.auto-prompt-off~3")
@pytest.mark.parametrize(
    ("entry", "mine", "seeded"),
    [
        pytest.param({"auto_prompt": False}, True, False, id="off"),
        pytest.param({"auto_prompt": False}, False, False, id="coworker"),
        pytest.param({}, True, True, id="unset"),
    ],
)
def test_spawn_missing_attaches_a_pr_blank_when_auto_prompt_is_off(
    tmp_path, entry, mine, seeded
):
    pr = _pr_n(7, "khivi/feat", author="khivi" if mine else "alice")
    pr.mine = mine
    ctx = _spawn_ctx(
        tmp_path, prs=[pr], wts=[Worktree(path=tmp_path, branch="khivi/feat")]
    )
    with patch.object(cycle, "spawn_pr_workspace") as sp, _aged():
        cycle._spawn_missing_workspaces(ctx, {"name": "n", **entry})
    assert sp.call_args.kwargs["seed"] is seeded


@pytest.mark.covers("spawn.auto-prompt-off~3")
@pytest.mark.parametrize(
    ("entry", "seeded"),
    [
        pytest.param({"auto_prompt": False}, False, id="off"),
        pytest.param({}, True, id="unset"),
    ],
)
def test_spawn_missing_opens_an_orphan_blank_when_auto_prompt_is_off(
    tmp_path, entry, seeded
):
    ctx = _spawn_ctx(tmp_path, wts=[Worktree(path=tmp_path, branch="khivi/feat")])
    with patch.object(cycle, "spawn_orphan_workspace") as so, _aged():
        cycle._spawn_missing_workspaces(ctx, {"name": "n", **entry})
    assert so.call_args.kwargs["seed"] is seeded


def test_bg_spawn_pr_retries_after_ttl(tmp_path, monkeypatch):
    monkeypatch.setattr(cycle, "_SPAWN_LOG", tmp_path / "spawn.log")
    ctx = _spawn_ctx(tmp_path, pill_state={"spawn:o/n:khivi/x": 10.0})
    with (
        patch.object(cycle.subprocess, "Popen") as popen,
        patch.object(
            cycle.time,
            "monotonic",
            return_value=10.0 + cycle._SPAWN_INFLIGHT_TTL_SECONDS + 1,
        ),
    ):
        cycle._bg_spawn_pr(ctx, "n", 9, "khivi/x", review=False)
    popen.assert_called_once()


def test_spawn_wait_doubles_per_relaunch_up_to_the_cap():
    ttl = cycle._SPAWN_INFLIGHT_TTL_SECONDS
    assert [cycle._spawn_wait_seconds(n) for n in (0, 1, 2, 3)] == [
        ttl, ttl, 2 * ttl, 4 * ttl,
    ]  # fmt: skip
    assert cycle._spawn_wait_seconds(50) == cycle._SPAWN_BACKOFF_CAP_SECONDS


def test_bg_spawn_pr_backs_off_a_spawn_that_keeps_failing(tmp_path, monkeypatch):
    """The worktree never appears, so each relaunch waits twice as long."""
    monkeypatch.setattr(cycle, "_SPAWN_LOG", tmp_path / "spawn.log")
    ttl = cycle._SPAWN_INFLIGHT_TTL_SECONDS
    ctx = _spawn_ctx(tmp_path)
    clock = [0.0]
    with (
        patch.object(cycle.subprocess, "Popen") as popen,
        patch.object(cycle.time, "monotonic", side_effect=lambda: clock[0]),
    ):
        launched = []
        # Launch at 0; relaunch past 1x; then 2x must elapse, so 3x is too soon.
        for t in (0, ttl + 1, 3 * ttl, 3 * ttl + 1):
            clock[0] = float(t)
            before = popen.call_count
            cycle._bg_spawn_pr(ctx, "n", 9, "khivi/x", review=False)
            launched.append(popen.call_count > before)
    assert launched == [True, True, False, True]
    assert ctx.pill_state["spawn-n:o/n:khivi/x"] == 3


def test_bg_spawn_pr_omits_repo_flag_without_name(tmp_path, monkeypatch):
    """No config name → omit --repo and let the child discover by cwd."""
    monkeypatch.setattr(cycle, "_SPAWN_LOG", tmp_path / "spawn.log")
    ctx = _spawn_ctx(tmp_path)
    with (
        patch.object(cycle.subprocess, "Popen") as popen,
        patch.object(cycle.time, "monotonic", return_value=1.0),
    ):
        cycle._bg_spawn_pr(ctx, None, 9, "khivi/x", review=False)
    argv = popen.call_args.args[0]
    assert "--repo" not in argv
    assert "--auto" not in argv
    assert argv[2:5] == ["-m", "cockpit.cli", "new"]  # module dispatch, not spawn.py
    assert argv[5:] == ["--pr", "9"]


# ── _apply_repo_colors / _repo_owned_refs ───────────────────────────────────


def _color_ctx(
    tmp_path, *, wts, cwds, pill_state=None, dry=False, name="n", repo_path=None
):
    return cycle.RepoCycle(
        cfg={},
        repo_path=tmp_path if repo_path is None else repo_path,
        owner="o",
        name=name,
        self_user="khivi",
        wts=wts,
        prs=[],
        tracked={},
        names={},
        cwds=cwds,
        merged_branches={},
        merged_branches_deep={},
        pill_state={} if pill_state is None else pill_state,
        dry=dry,
        headless=False,
    )


def test_repo_owned_refs_scopes_to_repo(tmp_path):
    repo = tmp_path / "repo"
    wt = repo / "wt-feat"
    other = tmp_path / "other-repo"
    ctx = _color_ctx(
        tmp_path,
        repo_path=repo,
        wts=[Worktree(path=wt, branch="khivi/feat")],
        cwds={
            "workspace:1": repo,  # main worktree
            "workspace:2": wt / "subdir",  # under a feature worktree
            "workspace:3": other,  # different repo — excluded
            "workspace:4": repo,  # in repo but absent from keep_refs
        },
    )
    keep = {"workspace:1", "workspace:2", "workspace:3"}
    owned = cycle._repo_owned_refs(ctx, keep)
    assert set(owned) == {"workspace:1", "workspace:2"}


def test_apply_repo_colors_no_field_noops(tmp_path):
    ctx = _color_ctx(tmp_path, wts=[], cwds={"workspace:1": tmp_path})
    with patch.object(cycle, "set_workspace_color") as swc:
        cycle._apply_repo_colors(ctx, {"name": "n"}, {"workspace:1"})
    swc.assert_not_called()


def test_apply_repo_colors_dry_noops(tmp_path):
    ctx = _color_ctx(tmp_path, wts=[], cwds={"workspace:1": tmp_path}, dry=True)
    with patch.object(cycle, "set_workspace_color") as swc:
        cycle._apply_repo_colors(
            ctx, {"name": "n", "sidebar_color": "Blue"}, {"workspace:1"}
        )
    swc.assert_not_called()


# Both resolve the expected colorizer through `cycle`, NOT through a fresh
# `from cockpit.lib.colors import ...`. `colors.py` reads the theme at import
# time, so `tests/lib/test_colors.py` reloads the module once per test (plus once
# more in its autouse teardown) — and every reload rebuilds `bold` and
# `CMUX_COLOR_ANSI` as new objects. `cycle` imported them *by value*, so its
# copies go stale the moment that happens, while a fresh import here fetches the
# current ones: the `is` comparison then fails purely on collection order, which
# under `-n auto` reads as a random flake. The autouse teardown restores the
# module's *values* but cannot restore identity — reloading again just mints
# another object. `cycle.bold` is by definition the exact object
# `_repo_name_color` closes over, which is also the right granularity: what's
# under test is that function's dispatch (fallback vs configured hue), not
# colors.py's own contents, which `tests/lib/test_colors.py` owns.


def test_repo_name_color_falls_back_to_bold_when_unset():
    assert cycle._repo_name_color({"name": "n"}) is cycle.bold
    assert cycle._repo_name_color({"name": "n", "sidebar_color": None}) is cycle.bold


def test_repo_name_color_uses_configured_sidebar_color():
    assert (
        cycle._repo_name_color({"name": "n", "sidebar_color": "Teal"})
        is cycle.CMUX_COLOR_ANSI["Teal"]
    )


def test_apply_repo_colors_tints_owned_refs_and_records(tmp_path):
    repo = tmp_path / "repo"
    pill_state: dict = {}
    ctx = _color_ctx(
        tmp_path,
        repo_path=repo,
        wts=[],
        cwds={"workspace:1": repo, "workspace:2": tmp_path / "elsewhere"},
        pill_state=pill_state,
    )
    with patch.object(cycle, "set_workspace_color") as swc:
        cycle._apply_repo_colors(
            ctx, {"name": "n", "sidebar_color": "Teal"}, {"workspace:1", "workspace:2"}
        )
    # only workspace:1 sits under repo_path; workspace:2 is outside it
    swc.assert_called_once_with("workspace:1", "Teal")
    assert pill_state["color:workspace:1"] == "Teal"


def test_apply_repo_colors_dedupes_unchanged(tmp_path):
    pill_state = {"color:workspace:1": "Teal"}
    ctx = _color_ctx(
        tmp_path, wts=[], cwds={"workspace:1": tmp_path}, pill_state=pill_state
    )
    with patch.object(cycle, "set_workspace_color") as swc:
        cycle._apply_repo_colors(
            ctx, {"name": "n", "sidebar_color": "Teal"}, {"workspace:1"}
        )
    swc.assert_not_called()


def test_apply_repo_colors_reapplies_on_change(tmp_path):
    pill_state = {"color:workspace:1": "Blue"}
    ctx = _color_ctx(
        tmp_path, wts=[], cwds={"workspace:1": tmp_path}, pill_state=pill_state
    )
    with patch.object(cycle, "set_workspace_color") as swc:
        cycle._apply_repo_colors(
            ctx, {"name": "n", "sidebar_color": "Teal"}, {"workspace:1"}
        )
    swc.assert_called_once_with("workspace:1", "Teal")
    assert pill_state["color:workspace:1"] == "Teal"


# ── _drain_close_requests composition: real queue + mocked teardown ──────────


@pytest.fixture
def drain_isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("COCKPIT_HOME", str(tmp_path / "cockpit-home"))
    import cockpit.lib.config as cfg

    importlib.reload(cfg)
    import cockpit.lib.daemon_signal as ds

    importlib.reload(ds)
    importlib.reload(cycle)
    return cycle, ds


def _enqueue_marker(ds_mod, repo_name="repo", ref="workspace:1"):
    from cockpit.orchestrators.teardown import TeardownRequest

    return ds_mod.enqueue(
        TeardownRequest(
            ref=ref,
            name="feat",
            worktree_path=None,
            branch="khivi/feat",
            repo_path=None,
            repo_name=repo_name,
            forced=False,
        )
    )


def test_drain_refused_marker_is_popped_not_requeued(drain_isolated):
    """Teardown refuses (blockers reappeared); marker must still be popped to
    prevent the daemon refusing the same blocker every cycle forever.

    Also asserts prune_stale runs BEFORE iter_pending — stale markers must
    not survive a drain cycle just because the live queue is non-empty.
    """
    cycle_mod, ds = drain_isolated
    marker = _enqueue_marker(ds)
    order: list[str] = []
    real_iter_pending = ds.iter_pending

    def _prune(*_a, **_kw):
        order.append("prune")
        return []

    def _iter(*_a, **_kw):
        order.append("iter")
        return real_iter_pending(*_a, **_kw)

    with (
        patch.object(
            cycle_mod.daemon_signal,
            "prune_stale",
            side_effect=_prune,
        ),
        patch.object(
            cycle_mod.daemon_signal,
            "iter_pending",
            side_effect=_iter,
        ),
        patch.object(
            cycle_mod,
            "teardown",
            return_value=(False, ["dirty: 3 uncommitted file(s)"]),
        ),
    ):
        cycle_mod._drain_close_requests(dry=False)

    assert not marker.exists(), "refused marker must be popped, not requeued"
    assert ds.iter_pending() == []
    assert order == ["prune", "iter"], f"prune must precede iter, got {order}"


def test_drain_dry_run_leaves_refused_markers_in_queue(drain_isolated):
    """Dry-run is read-only: refused markers stay so the user can inspect them."""
    cycle_mod, ds = drain_isolated
    marker = _enqueue_marker(ds)

    with patch.object(
        cycle_mod,
        "teardown",
        return_value=(False, ["dirty: 3 uncommitted file(s)"]),
    ):
        cycle_mod._drain_close_requests(dry=True)

    assert marker.exists(), "dry-run must not delete refused markers"
    assert len(ds.iter_pending()) == 1


def test_drain_successful_teardown_pops_marker(drain_isolated):
    """Sanity: success also pops, so the dry-run inverse really tests dry."""
    cycle_mod, ds = drain_isolated
    marker = _enqueue_marker(ds)

    with patch.object(cycle_mod, "teardown", return_value=(True, [])):
        cycle_mod._drain_close_requests(dry=False)

    assert not marker.exists()
    assert ds.iter_pending() == []


@pytest.mark.covers(
    "teardown.close-queue-nested~1", "teardown.close-queue-delete-branch~1"
)
def test_drain_reaches_owner_name_marker_with_its_delete_branch(drain_isolated):
    from cockpit.orchestrators.teardown import TeardownRequest

    cycle_mod, ds = drain_isolated
    marker = ds.enqueue(
        TeardownRequest(ref="workspace:1", repo_name="o/n", delete_branch=True)
    )

    with patch.object(cycle_mod, "teardown", return_value=(True, [])) as td:
        cycle_mod._drain_close_requests(dry=False)

    [call] = td.call_args_list
    assert call.args[0].repo_name == "o/n"
    assert call.args[0].delete_branch is True
    assert not marker.exists()


def _stale_pr(*, ci: str = "failed") -> PR:
    """An OPEN PR whose display_issue is the actionable `ci` category."""
    return PR(
        number=1,
        title="t",
        branch="khivi/feat",
        url="",
        author="khivi",
        is_draft=False,
        review_decision="",
        mergeable="MERGEABLE",
        ci=ci,
        unaddressed=0,
        total_from_others=0,
        state="OPEN",
    )


def test_refresh_orphan_renames_drifted_workspace(tmp_path):
    """An orphan workspace whose name drifted from its branch label is
    re-asserted to `wt.label` in the slow tick."""
    wt_path = tmp_path / "repo-feat"
    wt_path.mkdir()
    wt = Worktree(
        path=wt_path, branch="khivi/feat", dirty_count=0, branch_prefix="khivi/"
    )
    ctx = _stub_repo_cycle(tmp_path)
    ctx.base_distance = {}

    with (
        patch.object(cycle, "cmux"),
        patch.object(cycle, "apply_wip_pill"),
        patch.object(cycle, "apply_stale_pill"),
        patch.object(cycle, "maybe_nudge"),
        patch.object(cycle, "rename_workspace_if_needed", return_value=True) as rn,
    ):
        cycle._refresh_orphan(ctx, "workspace:7", wt, "stale-name")

    rn.assert_called_once_with("workspace:7", "feat", "stale-name", dry=False)


@pytest.mark.covers("pills.locked~1")
@pytest.mark.parametrize("locked", [True, False])
def test_refresh_orphan_sets_lock_pill(tmp_path, locked):
    wt_path = tmp_path / "repo-feat"
    wt_path.mkdir()
    wt = Worktree(path=wt_path, branch="khivi/feat", locked=locked)
    ctx = _stub_repo_cycle(tmp_path)
    ctx.base_distance = {}

    with (
        patch.object(cycle, "cmux"),
        patch.object(cycle, "apply_wip_pill"),
        patch.object(cycle, "apply_stale_pill"),
        patch.object(cycle, "apply_lock_pill") as lock,
        patch.object(cycle, "rename_workspace_if_needed", return_value=False),
    ):
        cycle._refresh_orphan(ctx, "workspace:7", wt, "feat")

    lock.assert_called_once_with("workspace:7", locked)
    assert ("lock", "1" if locked else "") in ctx.pill_state["workspace:7"]


def test_refresh_orphan_merged_worktree_returns_before_rename_and_pills(
    tmp_path, capsys
):
    """A merged orphan is autoclose's business: no rename, no orphan/wip/stale
    pill writes."""
    wt_path = tmp_path / "repo-feat"
    wt_path.mkdir()
    wt = Worktree(
        path=wt_path, branch="khivi/feat", dirty_count=0, branch_prefix="khivi/"
    )
    ctx = _stub_repo_cycle(tmp_path)
    ctx.base_distance = {}
    ctx.merged_branches = {"khivi/feat": "deadbeef"}

    with (
        patch.object(cycle, "cmux") as cmux_mock,
        patch.object(cycle, "apply_wip_pill") as wip,
        patch.object(cycle, "apply_stale_pill") as stale,
        patch.object(cycle, "is_ancestor", return_value=True),
        patch.object(cycle, "rename_workspace_if_needed") as rn,
    ):
        cycle._refresh_orphan(ctx, "workspace:7", wt, "stale-name")

    rn.assert_not_called()
    cmux_mock.assert_not_called()
    wip.assert_not_called()
    stale.assert_not_called()
    assert "merged — autoclose may handle" in capsys.readouterr().out


def test_refresh_orphan_unmerged_worktree_is_renamed_and_pilled(tmp_path):
    """Contrast: a merge head that is no longer an ancestor (branch reused) is
    live work and gets the rename and pills."""
    wt_path = tmp_path / "repo-feat"
    wt_path.mkdir()
    wt = Worktree(
        path=wt_path, branch="khivi/feat", dirty_count=0, branch_prefix="khivi/"
    )
    ctx = _stub_repo_cycle(tmp_path)
    ctx.base_distance = {}
    ctx.merged_branches = {"khivi/feat": "deadbeef"}

    with (
        patch.object(cycle, "cmux"),
        patch.object(cycle, "apply_wip_pill") as wip,
        patch.object(cycle, "apply_stale_pill"),
        patch.object(cycle, "is_ancestor", return_value=False),
        patch.object(cycle, "rename_workspace_if_needed", return_value=False) as rn,
    ):
        cycle._refresh_orphan(ctx, "workspace:7", wt, "stale-name")

    rn.assert_called_once()
    wip.assert_called_once()


def test_handle_orphans_never_closes(tmp_path):
    """No-PR worktrees are never closed here — only a merged PR reaps (via
    `_maybe_autoclose`). Mine and coworker branches alike get orphan pills and
    nothing else; the push-or-close nudge that used to single out mine-prefixed
    branches was removed."""
    mine_path = tmp_path / "repo-mine"
    mine_path.mkdir()
    cow_path = tmp_path / "repo-cow"
    cow_path.mkdir()
    mine = Worktree(
        path=mine_path, branch="khivi/feat", dirty_count=0, branch_prefix="khivi/"
    )
    cow = Worktree(path=cow_path, branch="coworker/feat", dirty_count=0)
    ctx = _stub_repo_cycle(tmp_path)
    ctx.wts = [mine, cow]
    ctx.names = {"ws:mine": "feat", "ws:cow": "cow-feat"}
    ctx.cwds = {"ws:mine": mine_path, "ws:cow": cow_path}

    with (
        patch.object(cycle, "cmux_close_workspace_best_effort") as close_mock,
        patch.object(cycle, "_refresh_orphan") as refresh_mock,
    ):
        cycle._handle_orphans_and_close_stale(ctx, {"ws:mine", "ws:cow"})

    close_mock.assert_not_called()
    assert {c.args[1] for c in refresh_mock.call_args_list} == {"ws:mine", "ws:cow"}


@pytest.mark.covers("orphan.no-nudge~1")
def test_refresh_orphan_applies_pills_and_sends_nothing(tmp_path):
    """An orphan is display-only. The "push commits and open a PR" nudge used to
    fire here every slow tick past a grace window; it was the one automatic send
    not derived from an actionable defect, since having no PR yet is the normal
    state of a fresh branch."""
    wt_path = tmp_path / "repo-feat"
    wt_path.mkdir()
    wt = Worktree(
        path=wt_path, branch="khivi/feat", dirty_count=0, branch_prefix="khivi/"
    )
    ctx = _stub_repo_cycle(tmp_path)
    ctx.base_distance = {}

    with (
        patch.object(cycle, "cmux"),
        patch.object(cycle, "apply_wip_pill") as wip,
        patch.object(cycle, "apply_stale_pill") as stale,
        patch.object(cycle, "rename_workspace_if_needed", return_value=False),
        patch.object(cycle, "maybe_nudge") as nudge_mock,
    ):
        cycle._refresh_orphan(ctx, "ws:mine", wt, "feat")

    wip.assert_called_once()
    stale.assert_called_once()
    nudge_mock.assert_not_called()


def test_refresh_tracked_pills_renames_drifted_workspace(tmp_path):
    """A tracked workspace whose name drifted from its branch label is
    re-asserted to `wt.label` in the slow tick."""
    wt_path = tmp_path / "repo-feat"
    wt_path.mkdir()
    wt = Worktree(
        path=wt_path, branch="khivi/feat", dirty_count=0, branch_prefix="khivi/"
    )
    pr = _pr("khivi/feat", state="OPEN")
    ctx = _stub_repo_cycle(tmp_path)
    ctx.tracked = {"workspace:7": (pr, wt)}
    ctx.names = {"workspace:7": "stale-name"}

    with (
        patch.object(cycle, "apply_pills"),
        patch.object(cycle, "status_pills", return_value=()),
        patch.object(cycle, "maybe_nudge", return_value=False),
        patch.object(cycle, "_track_dev_done"),
        patch.object(cycle, "rename_workspace_if_needed", return_value=True) as rn,
    ):
        cycle._refresh_tracked_pills(ctx, {"workspace:7"})

    rn.assert_called_once_with("workspace:7", "feat", "stale-name", dry=False)


@pytest.mark.parametrize("mine,nudged", [(True, True), (False, False)])
@pytest.mark.covers("spawn.coworker-pr~1")
def test_refresh_tracked_pills_nudges_only_my_prs(tmp_path, mine, nudged):
    """A coworker's PR (a `review_prs` worktree, or a manual review checkout)
    tracks and pills like any other, but is never nudged — "fix the failing CI"
    / "rebase and force-push" is the author's job, not the reviewer's."""
    wt_path = tmp_path / "repo-feat"
    wt_path.mkdir()
    wt = Worktree(path=wt_path, branch="feat", dirty_count=0)
    pr = _pr("feat", state="OPEN", ci="failed:lint")
    pr.author = "khivi" if mine else "alice"
    pr.mine = mine
    ctx = _stub_repo_cycle(tmp_path)
    ctx.tracked = {"workspace:7": (pr, wt)}
    ctx.names = {"workspace:7": "feat"}

    with (
        patch.object(cycle, "apply_pills"),
        patch.object(cycle, "status_pills", return_value=()),
        patch.object(cycle, "rename_workspace_if_needed", return_value=False),
        patch.object(cycle, "_track_dev_done"),
        patch.object(cycle, "maybe_nudge", return_value=True) as nudge_mock,
    ):
        cycle._refresh_tracked_pills(ctx, {"workspace:7"})

    assert nudge_mock.called is nudged


@pytest.mark.covers("nudge.unprompted-hold~1")
@pytest.mark.parametrize(
    ("entry", "replied", "nudged"),
    [
        pytest.param({"auto_prompt": False}, False, False, id="blank"),
        pytest.param({"auto_prompt": False}, True, True, id="used"),
        pytest.param({}, False, True, id="unset"),
    ],
)
def test_refresh_tracked_pills_holds_the_nudge_on_a_blank_session(
    tmp_path, entry, replied, nudged
):
    wt = Worktree(path=tmp_path, branch="feat", dirty_count=0)
    pr = _pr("feat", state="OPEN", ci="failed:lint")
    ctx = _stub_repo_cycle(tmp_path)
    ctx.repo_entry = entry
    ctx.tracked = {"workspace:7": (pr, wt)}
    ctx.names = {"workspace:7": "feat"}

    with (
        patch.object(cycle, "apply_pills"),
        patch.object(cycle, "status_pills", return_value=()),
        patch.object(cycle, "rename_workspace_if_needed", return_value=False),
        patch.object(cycle, "_track_dev_done"),
        patch.object(cycle.transcript, "has_reply", return_value=replied),
        patch.object(cycle, "maybe_nudge", return_value=True) as nudge_mock,
    ):
        cycle._refresh_tracked_pills(ctx, {"workspace:7"})

    assert nudge_mock.called is nudged


# ── devdone pill: Linear-delivery resolution + decision ──────────────────────


def _devdone_pr(body: str = "", *, branch: str = "khivi/pe-1") -> PR:
    return PR(
        number=7,
        title="t",
        branch=branch,
        url="",
        author="khivi",
        is_draft=False,
        review_decision="",
        mergeable="MERGEABLE",
        ci="passed",
        unaddressed=0,
        total_from_others=0,
        state="OPEN",
        body=body,
    )


def _devdone_ctx(tmp_path, *, linear_keys=("PE",), dry=False, cfg=None):
    ctx = _stub_repo_cycle(tmp_path)
    ctx.dry = dry
    ctx.repo_entry = (
        {"tickets": {"provider": "linear", "keys": list(linear_keys)}}
        if linear_keys
        else {}
    )
    ctx.cfg = cfg if cfg is not None else {}
    return ctx


FOOTER = "desc\n\n---\nLinear: [PE-1234](https://linear.app/x/PE-1234)"


def _prefetch_one(ctx, pr):
    """Drive `_prefetch_linear_blocks` for a single PR and return its block."""
    ctx.prs = [pr]
    cycle._prefetch_linear_blocks(ctx)
    return ctx.linear_blocks.get(pr.branch)


def test_prefetch_linear_blocks_none_when_not_configured(tmp_path):
    ctx = _devdone_ctx(tmp_path, linear_keys=None)
    pr = _devdone_pr(FOOTER)
    with patch("cockpit.lib.tickets.fetch_ticket_states") as fetch:
        block = _prefetch_one(ctx, pr)
    assert block is None
    fetch.assert_not_called()


def test_prefetch_linear_blocks_fetches_when_no_prior(tmp_path):
    ctx = _devdone_ctx(tmp_path)
    with (
        patch(
            "cockpit.lib.tickets.fetch_ticket_states",
            return_value={"PE-1234": "Dev Done"},
        ) as fetch,
        patch(
            "cockpit.lib.tickets.fetch_ticket_titles",
            return_value={"PE-1234": "Fix the login flow"},
        ) as fetch_titles,
        patch.object(cycle.time, "time", return_value=1000.0),
    ):
        block = _prefetch_one(ctx, _devdone_pr(FOOTER))

    assert block == {
        "tickets": [
            {
                "id": "PE-1234",
                "state": "Dev Done",
                "title": "Fix the login flow",
                # Read straight out of FOOTER's own link — no network.
                "url": "https://linear.app/x/PE-1234",
                "done": "dev",
            }
        ],
        "fetched_at": 1000.0,
        "provider": "linear",
    }
    fetch.assert_called_once_with(["PE-1234"], api_key=ANY)
    fetch_titles.assert_called_once_with(["PE-1234"], api_key=ANY)


@pytest.mark.covers("devdone.carry-forward~1")
def test_prefetch_linear_blocks_carries_forward_when_unchanged_and_fresh(tmp_path):
    ctx = _devdone_ctx(tmp_path, cfg={"slow_poll_interval_seconds": 300})
    prior = {
        "tickets": [{"id": "PE-1234", "state": "Dev Done"}],
        "fetched_at": 900.0,
        "provider": "linear",
    }
    pr = _devdone_pr(FOOTER)
    ctx.pr_payloads = {pr.branch: {"ticket": prior}}
    with (
        patch("cockpit.lib.tickets.fetch_ticket_states") as fetch,
        patch.object(cycle.time, "time", return_value=1000.0),  # 100s < 900s TTL
    ):
        block = _prefetch_one(ctx, pr)

    assert block is prior
    fetch.assert_not_called()


def test_prefetch_linear_blocks_rebuilds_provider_less_prior(tmp_path):
    # A pre-rename on-disk block (no `provider` key) must NOT be carried forward
    # even when fresh + unchanged — it's rebuilt this cycle so the self-describing
    # provider lands immediately, instead of blipping a wrong Trello handle until
    # the TTL forces a rebuild.
    ctx = _devdone_ctx(tmp_path, cfg={"slow_poll_interval_seconds": 300})
    prior = {
        "tickets": [{"id": "PE-1234", "state": "Dev Done"}],
        "fetched_at": 900.0,
    }  # no "provider" key
    pr = _devdone_pr(FOOTER)
    ctx.pr_payloads = {pr.branch: {"ticket": prior}}
    with (
        patch(
            "cockpit.lib.tickets.fetch_ticket_states",
            return_value={"PE-1234": "Dev Done"},
        ) as fetch,
        patch("cockpit.lib.tickets.fetch_ticket_titles", return_value={}),
        patch.object(cycle.time, "time", return_value=1000.0),  # 100s < 900s TTL
    ):
        block = _prefetch_one(ctx, pr)

    assert block is not prior
    assert block["provider"] == "linear"
    fetch.assert_called_once_with(["PE-1234"], api_key=ANY)


@pytest.mark.covers("devdone.carry-forward~1")
def test_prefetch_linear_blocks_refetches_when_footer_changed(tmp_path):
    ctx = _devdone_ctx(tmp_path, cfg={"slow_poll_interval_seconds": 300})
    pr = _devdone_pr(FOOTER)
    ctx.pr_payloads = {
        pr.branch: {
            "ticket": {
                "provider": "linear",
                "tickets": [{"id": "PE-9", "state": "Dev Done"}],
                "fetched_at": 990.0,
            }
        }
    }
    with (
        patch(
            "cockpit.lib.tickets.fetch_ticket_states",
            return_value={"PE-1234": "In Progress"},
        ) as fetch,
        patch(
            "cockpit.lib.tickets.fetch_ticket_titles",
            return_value={"PE-1234": "Fix the login flow"},
        ),
        patch.object(cycle.time, "time", return_value=1000.0),  # fresh, but ids differ
    ):
        block = _prefetch_one(ctx, pr)

    assert block is not None
    assert block["tickets"] == [
        {
            "id": "PE-1234",
            "state": "In Progress",
            "title": "Fix the login flow",
            "url": "https://linear.app/x/PE-1234",
            "done": None,
        }
    ]
    fetch.assert_called_once_with(["PE-1234"], api_key=ANY)


@pytest.mark.covers("devdone.carry-forward~1")
def test_prefetch_linear_blocks_refetches_when_stale(tmp_path):
    ctx = _devdone_ctx(tmp_path, cfg={"slow_poll_interval_seconds": 300})  # TTL 900s
    pr = _devdone_pr(FOOTER)
    ctx.pr_payloads = {
        pr.branch: {
            "ticket": {
                "provider": "linear",
                "tickets": [{"id": "PE-1234", "state": "Dev Done"}],
                "fetched_at": 0.0,
            }
        }
    }
    with (
        patch(
            "cockpit.lib.tickets.fetch_ticket_states",
            return_value={"PE-1234": "Dev Done"},
        ) as fetch,
        patch.object(cycle.time, "time", return_value=10_000.0),  # way past TTL
    ):
        _prefetch_one(ctx, pr)

    fetch.assert_called_once_with(["PE-1234"], api_key=ANY)


@pytest.mark.covers("devdone.batch-fetch~1")
def test_prefetch_linear_blocks_batches_across_prs_one_call(tmp_path):
    """All due tickets across every PR collapse into a single batched fetch, and
    each PR's block is assembled from the shared result."""
    ctx = _devdone_ctx(tmp_path)
    pr_a = _devdone_pr("Linear: [PE-1](https://linear.app/x/PE-1)", branch="khivi/pe-a")
    pr_b = _devdone_pr(
        "Linear: [PE-2](https://linear.app/x/PE-2)\nLinear: [ENG-3](https://e/ENG-3)",
        branch="khivi/pe-b",
    )
    ctx.prs = [pr_a, pr_b]
    states = {"PE-1": "Dev Done", "PE-2": "In Progress", "ENG-3": "Dev Done"}
    titles = {"PE-1": "A", "PE-2": "B", "ENG-3": "C"}
    with (
        patch("cockpit.lib.tickets.fetch_ticket_states", return_value=states) as fetch,
        patch(
            "cockpit.lib.tickets.fetch_ticket_titles", return_value=titles
        ) as fetch_titles,
        patch.object(cycle.time, "time", return_value=1000.0),
    ):
        cycle._prefetch_linear_blocks(ctx)

    fetch.assert_called_once_with(["ENG-3", "PE-1", "PE-2"], api_key=ANY)  # sorted
    fetch_titles.assert_called_once_with(["ENG-3", "PE-1", "PE-2"], api_key=ANY)
    assert ctx.linear_blocks["khivi/pe-a"]["tickets"] == [
        {
            "id": "PE-1",
            "state": "Dev Done",
            "title": "A",
            "url": "https://linear.app/x/PE-1",
            "done": "dev",
        }
    ]
    # Each PR's URLs come from its OWN body, so pr_b's two tickets keep their own
    # links rather than inheriting pr_a's.
    assert ctx.linear_blocks["khivi/pe-b"]["tickets"] == [
        {
            "id": "PE-2",
            "state": "In Progress",
            "title": "B",
            "url": "https://linear.app/x/PE-2",
            "done": None,
        },
        {
            "id": "ENG-3",
            "state": "Dev Done",
            "title": "C",
            "url": "https://e/ENG-3",
            "done": "dev",
        },
    ]


def test_ticket_url_is_stamped_onto_a_carried_block(tmp_path):
    """A block carried forward untouched still gets its `url` filled in.

    The stamp is pure string work over a body the cycle already holds, so it
    runs on every PR rather than only on a rebuild — otherwise a cache written
    before the field existed would render an unlinked Ticket cell until the TTL
    forced a refetch."""
    ctx = _devdone_ctx(tmp_path, cfg={"slow_poll_interval_seconds": 300})
    prior = {
        "tickets": [{"id": "PE-1234", "state": "Dev Done"}],  # no "url"
        "fetched_at": 900.0,
        "provider": "linear",
    }
    pr = _devdone_pr(FOOTER)
    ctx.pr_payloads = {pr.branch: {"ticket": prior}}
    with (
        patch("cockpit.lib.tickets.fetch_ticket_states") as fetch,
        patch.object(cycle.time, "time", return_value=1000.0),  # fresh → carry
    ):
        block = _prefetch_one(ctx, pr)

    fetch.assert_not_called()
    assert block["tickets"][0]["url"] == "https://linear.app/x/PE-1234"


def test_ticket_url_stamp_overwrites_a_stale_link(tmp_path):
    """Re-pointing a footer at a new link updates a carried block's `url`.

    The id is what decides carry-vs-rebuild, so an edited *link* under an
    unchanged id never triggers a refetch — writing the URL unconditionally is
    what stops the old one outliving the footer it came from."""
    ctx = _devdone_ctx(tmp_path, cfg={"slow_poll_interval_seconds": 300})
    prior = {
        "tickets": [
            {"id": "PE-1234", "state": "Dev Done", "url": "https://linear.app/x/OLD"}
        ],
        "fetched_at": 900.0,
        "provider": "linear",
    }
    pr = _devdone_pr(FOOTER)  # same id, different link
    ctx.pr_payloads = {pr.branch: {"ticket": prior}}
    with (
        patch("cockpit.lib.tickets.fetch_ticket_states") as fetch,
        patch.object(cycle.time, "time", return_value=1000.0),
    ):
        block = _prefetch_one(ctx, pr)

    fetch.assert_not_called()
    assert block["tickets"][0]["url"] == "https://linear.app/x/PE-1234"


def test_ticket_url_stamp_never_fetches_the_pr_body(tmp_path):
    """The daemon holds `pr.body`, so resolving the link must not shell out.

    `_footer_url` falls back to `gh pr body` when handed no body — that fallback
    is the TUI's, and one `gh` call per delivered ticket per cycle is exactly
    what caching the URL exists to avoid."""
    ctx = _devdone_ctx(tmp_path)
    with (
        patch(
            "cockpit.lib.tickets.fetch_ticket_states",
            return_value={"PE-1234": "Dev Done"},
        ),
        patch("cockpit.lib.tickets.fetch_ticket_titles", return_value={}),
        patch("cockpit.lib.tickets.pr_body") as body,
        patch.object(cycle.time, "time", return_value=1000.0),
    ):
        block = _prefetch_one(ctx, _devdone_pr(FOOTER))

    body.assert_not_called()
    assert block["tickets"][0]["url"] == "https://linear.app/x/PE-1234"


@pytest.mark.covers("devdone.footers-only~1")
def test_prefetch_linear_blocks_no_footers_no_fetch(tmp_path):
    """A Linear repo whose PRs deliver no tickets builds empty blocks without any
    network call."""
    ctx = _devdone_ctx(tmp_path)
    pr = _devdone_pr("no footer here")
    with (
        patch("cockpit.lib.tickets.fetch_ticket_states") as fetch,
        patch.object(cycle.time, "time", return_value=1000.0),
    ):
        block = _prefetch_one(ctx, pr)

    assert block == {"tickets": [], "fetched_at": 1000.0, "provider": "linear"}
    fetch.assert_not_called()


def test_track_dev_done_dry_run_noop(tmp_path):
    ctx = _devdone_ctx(tmp_path, dry=True)
    with patch.object(cycle, "apply_devdone_pill") as pill:
        cycle._track_dev_done(
            ctx, "workspace:1", {"tickets": [{"id": "PE-1", "state": "Dev Done"}]}
        )
    pill.assert_not_called()


def test_track_dev_done_not_configured_noop(tmp_path):
    ctx = _devdone_ctx(tmp_path, linear_keys=None)
    with patch.object(cycle, "apply_devdone_pill") as pill:
        cycle._track_dev_done(
            ctx, "workspace:1", {"tickets": [{"id": "PE-1", "state": "Dev Done"}]}
        )
    pill.assert_not_called()


def test_track_dev_done_none_block_clears(tmp_path):
    ctx = _devdone_ctx(tmp_path)
    with patch.object(cycle, "apply_devdone_pill") as pill:
        cycle._track_dev_done(ctx, "workspace:1", None)
    pill.assert_called_once_with("workspace:1", None)


@pytest.mark.covers("devdone.footers-only~1")
def test_track_dev_done_no_tickets_clears(tmp_path):
    ctx = _devdone_ctx(tmp_path)
    with patch.object(cycle, "apply_devdone_pill") as pill:
        cycle._track_dev_done(ctx, "workspace:1", {"tickets": []})
    pill.assert_called_once_with("workspace:1", None)


def test_track_dev_done_single_ticket_shows_id_when_no_title(tmp_path):
    # Old on-disk cache carried no `title` — fall back to the id.
    ctx = _devdone_ctx(tmp_path, cfg={"tickets": {"dev_done": "Dev Done"}})
    block = {"tickets": [{"id": "PE-1234", "state": "Dev Done"}]}
    with patch.object(cycle, "apply_devdone_pill") as pill:
        cycle._track_dev_done(ctx, "workspace:1", block)
    pill.assert_called_once_with("workspace:1", "PE-1234")


def test_track_dev_done_single_ticket_linear_shows_id_despite_title(tmp_path):
    # A Linear id (PE-1234) is meaningful — show it even when a title is cached.
    ctx = _devdone_ctx(tmp_path, cfg={"tickets": {"dev_done": "Dev Done"}})
    block = {"tickets": [{"id": "PE-1234", "state": "Dev Done", "title": "Fix it"}]}
    with patch.object(cycle, "apply_devdone_pill") as pill:
        cycle._track_dev_done(ctx, "workspace:1", block)
    pill.assert_called_once_with("workspace:1", "PE-1234")


def _trello_devdone_ctx(tmp_path):
    ctx = _devdone_ctx(tmp_path, linear_keys=None)
    ctx.repo_entry = {"tickets": {"provider": "trello", "dev_done": "Done"}}
    return ctx


def test_track_dev_done_single_ticket_trello_prefers_card_number(tmp_path):
    # A Trello id is an opaque short link — show the card number instead.
    ctx = _trello_devdone_ctx(tmp_path)
    block = {"tickets": [{"id": "VfqsfqUd", "state": "Done", "title": "#122"}]}
    with patch.object(cycle, "apply_devdone_pill") as pill:
        cycle._track_dev_done(ctx, "workspace:1", block)
    pill.assert_called_once_with("workspace:1", "#122")


def test_track_dev_done_single_ticket_trello_falls_back_to_id(tmp_path):
    ctx = _trello_devdone_ctx(tmp_path)
    block = {"tickets": [{"id": "VfqsfqUd", "state": "Done"}]}
    with patch.object(cycle, "apply_devdone_pill") as pill:
        cycle._track_dev_done(ctx, "workspace:1", block)
    pill.assert_called_once_with("workspace:1", "VfqsfqUd")


def test_track_dev_done_single_ticket_trello_truncates_long_title(tmp_path):
    ctx = _trello_devdone_ctx(tmp_path)
    long = "Fix the OAuth login redirect loop"
    block = {"tickets": [{"id": "VfqsfqUd", "state": "Done", "title": long}]}
    with patch.object(cycle, "apply_devdone_pill") as pill:
        cycle._track_dev_done(ctx, "workspace:1", block)
    (_, label), _ = pill.call_args
    assert label == "Fix the OAuth …"  # 14 chars + "…", never wider than the cap
    assert len(label) == cycle._DEVDONE_TITLE_MAX


@pytest.mark.covers("devdone.all-delivered~1")
def test_track_dev_done_all_done_multiple_shows_count(tmp_path):
    ctx = _devdone_ctx(tmp_path)
    block = {
        "tickets": [
            {"id": "PE-1", "state": "Dev Done"},
            {"id": "PE-2", "state": "dev done"},  # case-insensitive
        ]
    }
    with patch.object(cycle, "apply_devdone_pill") as pill:
        cycle._track_dev_done(ctx, "workspace:1", block)
    pill.assert_called_once_with("workspace:1", "2/2")


@pytest.mark.covers("devdone.all-delivered~1")
def test_track_dev_done_partial_clears(tmp_path):
    ctx = _devdone_ctx(tmp_path)
    block = {
        "tickets": [
            {"id": "PE-1", "state": "Dev Done"},
            {"id": "PE-2", "state": "In Progress"},
        ]
    }
    with patch.object(cycle, "apply_devdone_pill") as pill:
        cycle._track_dev_done(ctx, "workspace:1", block)
    pill.assert_called_once_with("workspace:1", None)


def test_track_dev_done_custom_state_name(tmp_path):
    ctx = _devdone_ctx(tmp_path, cfg={"tickets": {"dev_done": "In Review"}})
    block = {"tickets": [{"id": "PE-1", "state": "In Review"}]}
    with patch.object(cycle, "apply_devdone_pill") as pill:
        cycle._track_dev_done(ctx, "workspace:1", block)
    pill.assert_called_once_with("workspace:1", "PE-1")


# ── merged/closed PRs are never actionable (no nudge loop) ───────────────────


def _tracked_ctx(tmp_path, pr, wt):
    ctx = _stub_repo_cycle(tmp_path, headless=False)
    ctx.prefs = {}
    ctx.tracked = {"workspace:1": (pr, wt)}
    ctx.names = {"workspace:1": "repo-feat"}
    ctx.pill_state = {}
    return ctx


def _refresh_with_mocks(ctx):
    with (
        patch.object(cycle, "status_pills", return_value=[]),
        patch.object(cycle, "apply_pills"),
        patch.object(cycle, "find_pr_payload", return_value=None),
        patch.object(cycle, "_track_dev_done"),
        patch.object(cycle, "maybe_nudge", return_value=True) as nudge_mock,
    ):
        cycle._refresh_tracked_pills(ctx, {"workspace:1"})
    return nudge_mock


def test_refresh_does_not_nudge_merged_pr_with_failing_ci(tmp_path):
    """A merged PR kept by _maybe_autoclose (merged with red CI) must not be
    nudged: its CI can never be fixed, so the nudge would loop forever."""
    wt = Worktree(path=tmp_path / "repo-feat", branch="khivi/feat", dirty_count=0)
    pr = _stale_pr(ci="failed:2")
    pr.state = "MERGED"
    nudge_mock = _refresh_with_mocks(_tracked_ctx(tmp_path, pr, wt))

    nudge_mock.assert_not_called()


def test_refresh_nudges_open_pr_with_failing_ci(tmp_path):
    """Companion: an OPEN PR with the same failing CI still nudges, keyed by
    repo + PR number for the mute lookup (`nudges.pref_key`) — a bare number is
    shared with every other repo's PR of that number."""
    wt = Worktree(path=tmp_path / "repo-feat", branch="khivi/feat", dirty_count=0)
    nudge_mock = _refresh_with_mocks(
        _tracked_ctx(tmp_path, _stale_pr(ci="failed:2"), wt)
    )

    nudge_mock.assert_called_once()
    assert nudge_mock.call_args.kwargs["pref_key"] == "o_n__1"


def test_nudge_desc_covers_every_actionable_issue():
    """`gh.ACTIONABLE_ISSUES` decides whether a nudge fires; `_NUDGE_DESC`
    decides what it says. A member added to one and not the other leaves the
    slow tick describing a category it has no text for."""
    assert set(cycle._NUDGE_DESC) == set(ACTIONABLE_ISSUES)


def test_nudge_text_names_the_category_when_desc_is_missing(tmp_path):
    """Drift degrades to a vaguer line, never a KeyError that kills the tick
    part-way through a repo."""
    pr = _stale_pr(ci="failed:2")
    with patch.dict(cycle._NUDGE_DESC, {}, clear=True):
        assert cycle._nudge_text(pr) == f"PR #{pr.number}: needs attention (ci)."


# ── reused-branch merged-PR suppression ──────────────────────────────────────
#
# A merged/closed PR whose branch has been reused for new local work (HEAD
# advanced past the PR's head_oid) must show no PR on the card. The signal is
# computed once in the slow tick (`_is_reused_branch_merge`), persisted as
# `reusedBranch` in the snapshot, and read back wherever the card is rendered.


def _reused_pr(
    branch: str = "khivi/feat", *, state: str = "MERGED", head_oid="deadbeef"
):
    pr = _pr(branch, state=state)
    pr.head_oid = head_oid
    return pr


def test_is_reused_branch_merge_head_still_reachable(tmp_path):
    """Case A: merged, HEAD == merge head (ancestor) → not reused, card stays."""
    wt = Worktree(path=tmp_path / "wt", branch="khivi/feat", dirty_count=0)
    with patch.object(cycle, "is_ancestor", return_value=True) as anc:
        assert cycle._is_reused_branch_merge(wt, _reused_pr()) is False
    anc.assert_called_once_with(wt.path, "deadbeef")


def test_is_reused_branch_merge_head_diverged(tmp_path):
    """Case B: merged, HEAD advanced past merge head → reused, suppress."""
    wt = Worktree(path=tmp_path / "wt", branch="khivi/feat", dirty_count=0)
    with patch.object(cycle, "is_ancestor", return_value=False):
        assert cycle._is_reused_branch_merge(wt, _reused_pr()) is True


def test_is_reused_branch_merge_missing_head_oid(tmp_path):
    """Case C: old cached PR with no head_oid → never suppressed (no regression);
    is_ancestor is not even consulted."""
    wt = Worktree(path=tmp_path / "wt", branch="khivi/feat", dirty_count=0)
    with patch.object(cycle, "is_ancestor", return_value=False) as anc:
        assert cycle._is_reused_branch_merge(wt, _reused_pr(head_oid=None)) is False
    anc.assert_not_called()


def test_is_reused_branch_merge_open_pr_unaffected(tmp_path):
    """Case D: an OPEN PR is never a reused-branch merge, regardless of HEAD."""
    wt = Worktree(path=tmp_path / "wt", branch="khivi/feat", dirty_count=0)
    with patch.object(cycle, "is_ancestor", return_value=False) as anc:
        assert cycle._is_reused_branch_merge(wt, _reused_pr(state="OPEN")) is False
    anc.assert_not_called()


def test_is_reused_branch_merge_closed_pr_diverged(tmp_path):
    """A CLOSED-not-merged PR whose branch diverged is also suppressed — CLOSED
    PRs never enter merged_branches, so head_oid is the only signal."""
    wt = Worktree(path=tmp_path / "wt", branch="khivi/feat", dirty_count=0)
    with patch.object(cycle, "is_ancestor", return_value=False):
        assert cycle._is_reused_branch_merge(wt, _reused_pr(state="CLOSED")) is True


def test_is_reused_branch_merge_no_worktree():
    """A PR with no local worktree can't be a reused branch."""
    assert cycle._is_reused_branch_merge(None, _reused_pr()) is False


def test_refresh_suppresses_reused_branch_card(tmp_path):
    """Winning payload reusedBranch=True → clear the card pills, show no PR, and
    never nudge."""
    wt = Worktree(path=tmp_path / "repo-feat", branch="khivi/feat", dirty_count=0)
    ctx = _tracked_ctx(tmp_path, _pr("khivi/feat", state="MERGED"), wt)
    ctx.pr_payloads = {"khivi/feat": {"reusedBranch": True}}
    with (
        patch.object(cycle, "clear_pr_pills") as clear_mock,
        patch.object(cycle, "apply_pills") as apply_mock,
        patch.object(cycle, "maybe_nudge", return_value=True) as nudge_mock,
    ):
        cycle._refresh_tracked_pills(ctx, {"workspace:1"})

    clear_mock.assert_called_once_with("workspace:1")
    apply_mock.assert_not_called()
    nudge_mock.assert_not_called()
    assert ctx.pill_state["workspace:1"] == frozenset()


def _write_caches_ctx(tmp_path, prs, wt):
    ctx = _stub_repo_cycle(tmp_path, headless=False)
    ctx.name = "n"
    ctx.prs = prs
    ctx.wts = [wt]
    ctx.prefs = {}
    return ctx


@pytest.mark.covers("cycle.cache.reused-branch-clears~1")
def test_write_pr_caches_clears_cells_for_reused_branch(tmp_path):
    wt = Worktree(path=tmp_path / "wt", branch="khivi/feat", dirty_count=0)
    ctx = _write_caches_ctx(tmp_path, [_reused_pr()], wt)
    with (
        patch.object(cycle, "_refresh_base_distance", return_value={}),
        patch.object(cycle, "load_pr_payloads_by_branch", return_value={}),
        patch.object(cycle, "_prefetch_linear_blocks"),
        patch.object(cycle, "write_git_state_cache"),
        patch.object(cycle, "is_ancestor", return_value=False),  # diverged → reused
        patch.object(cycle, "write_pr_cache") as wpc,
        patch.object(cycle, "write_worktree_pr_cache") as wbpc,
        patch.object(cycle, "clear_pr_flat_cells") as cbpc,
        patch.object(cycle, "prune_superseded_pr_caches"),
    ):
        cycle._write_pr_caches(ctx)

    assert wpc.call_args.kwargs["reused_branch"] is True
    cbpc.assert_called_once_with(wt.path)
    wbpc.assert_not_called()


def test_write_pr_caches_writes_cells_when_not_reused(tmp_path):
    wt = Worktree(path=tmp_path / "wt", branch="khivi/feat", dirty_count=0)
    ctx = _write_caches_ctx(tmp_path, [_reused_pr()], wt)
    with (
        patch.object(cycle, "_refresh_base_distance", return_value={}),
        patch.object(cycle, "load_pr_payloads_by_branch", return_value={}),
        patch.object(cycle, "_prefetch_linear_blocks"),
        patch.object(cycle, "write_git_state_cache"),
        patch.object(cycle, "is_ancestor", return_value=True),  # reachable → not reused
        patch.object(cycle, "write_pr_cache") as wpc,
        patch.object(cycle, "write_worktree_pr_cache") as wbpc,
        patch.object(cycle, "clear_pr_flat_cells") as cbpc,
        patch.object(cycle, "prune_superseded_pr_caches"),
    ):
        cycle._write_pr_caches(ctx)

    assert wpc.call_args.kwargs["reused_branch"] is False
    # Self-authored (PR.author == ctx.self_user="khivi") → no coworker login.
    assert wpc.call_args.kwargs["other_author"] == ""
    assert wbpc.call_args.kwargs["author"] == ""
    cbpc.assert_not_called()
    wbpc.assert_called_once()


def test_write_pr_caches_skips_a_pr_with_no_worktree(tmp_path):
    """The flat cells are keyed by worktree, so a PR nobody has checked out has
    nowhere to write — and nothing that would read it. Its JSON snapshot is
    still written; every decision the cycle makes reads that."""
    ctx = _write_caches_ctx(tmp_path, [_reused_pr(branch="khivi/elsewhere")], None)
    ctx.wts = []
    with (
        patch.object(cycle, "_refresh_base_distance", return_value={}),
        patch.object(cycle, "load_pr_payloads_by_branch", return_value={}),
        patch.object(cycle, "_prefetch_linear_blocks"),
        patch.object(cycle, "write_git_state_cache"),
        patch.object(cycle, "is_ancestor", return_value=True),
        patch.object(cycle, "write_pr_cache") as wpc,
        patch.object(cycle, "write_worktree_pr_cache") as wbpc,
        patch.object(cycle, "clear_pr_flat_cells") as cbpc,
        patch.object(cycle, "prune_superseded_pr_caches"),
    ):
        cycle._write_pr_caches(ctx)

    wpc.assert_called_once()
    wbpc.assert_not_called()
    cbpc.assert_not_called()


def test_write_pr_caches_passes_coworker_author(tmp_path):
    """An other-authored PR (PR.author != self_user) → the author login is
    threaded into both cache writers; my own PRs pass an empty author."""
    wt = Worktree(path=tmp_path / "wt", branch="coworker/feat", dirty_count=0)
    pr = _reused_pr(branch="coworker/feat", state="OPEN")
    pr.author = "octocat"
    ctx = _write_caches_ctx(tmp_path, [pr], wt)  # ctx.self_user == "khivi"
    with (
        patch.object(cycle, "_refresh_base_distance", return_value={}),
        patch.object(cycle, "load_pr_payloads_by_branch", return_value={}),
        patch.object(cycle, "_prefetch_linear_blocks"),
        patch.object(cycle, "write_git_state_cache"),
        patch.object(cycle, "is_ancestor", return_value=True),
        patch.object(cycle, "write_pr_cache") as wpc,
        patch.object(cycle, "write_worktree_pr_cache") as wbpc,
        patch.object(cycle, "clear_pr_flat_cells"),
        patch.object(cycle, "prune_superseded_pr_caches"),
    ):
        cycle._write_pr_caches(ctx)

    assert wpc.call_args.kwargs["other_author"] == "octocat"
    assert wbpc.call_args.kwargs["author"] == "octocat"


@pytest.mark.covers("cycle.cache.reused-branch-open-pr~1")
def test_write_pr_caches_keeps_cells_when_open_pr_shares_branch(tmp_path):
    """Reused merged PR + a live OPEN PR on the same branch: don't clear the
    cells — the open PR's own iteration writes them and rank resolves the card."""
    wt = Worktree(path=tmp_path / "wt", branch="khivi/feat", dirty_count=0)
    merged = _reused_pr(head_oid="old")
    merged.number = 86
    opened = _reused_pr(state="OPEN", head_oid="new")
    opened.number = 99
    ctx = _write_caches_ctx(tmp_path, [merged, opened], wt)
    with (
        patch.object(cycle, "_refresh_base_distance", return_value={}),
        patch.object(cycle, "load_pr_payloads_by_branch", return_value={}),
        patch.object(cycle, "_prefetch_linear_blocks"),
        patch.object(cycle, "write_git_state_cache"),
        patch.object(cycle, "is_ancestor", return_value=False),
        patch.object(cycle, "write_pr_cache"),
        patch.object(cycle, "write_worktree_pr_cache") as wbpc,
        patch.object(cycle, "clear_pr_flat_cells") as cbpc,
        patch.object(cycle, "prune_superseded_pr_caches"),
    ):
        cycle._write_pr_caches(ctx)

    cbpc.assert_not_called()  # open PR shares branch → no clear
    wbpc.assert_called_once()  # only the open PR writes cells


# ────────────────────────────────────────────────────────────────────────────
# _reap_branch_refs / _branch_reap_reason: delete stale local branch refs with
# no worktree. Leaves (list_local_branches, has_remote_branch,
# branch_commits_ahead, delete_local_branch) are validated in tests/lib;
# here we mock them to assert gating and the merged-first decision order.
# ────────────────────────────────────────────────────────────────────────────


def _reap_ctx(
    tmp_path,
    *,
    merged_deep=None,
    wts=None,
    prs=None,
    dry=False,
    cfg=None,
):
    return cycle.RepoCycle(
        cfg=cfg or {},
        repo_path=tmp_path,
        owner="o",
        name="n",
        self_user="khivi",
        wts=wts or [],
        prs=prs or [],
        tracked={},
        names={},
        cwds={},
        merged_branches={},
        merged_branches_deep=merged_deep or {},
        pill_state={},
        dry=dry,
        headless=False,
    )


def _run_reap(
    ctx, *, local_branches, has_remote=False, ahead=0, delete_ok=True, live_wts=None
):
    """Enter the git-leaf patches _reap_branch_refs consults, run it, and return
    the delete_local_branch mock for assertion. `ahead` is the return of
    branch_commits_ahead for every call (merged-head or origin/default baseline).
    `live_wts` is the fresh `worktrees_basic` read (default none — the reaper
    unions it with ctx.wts to guard mid-cycle-spawned worktree branches).
    """
    patches = [
        patch.object(cycle, "origin_head_branch", return_value="main"),
        patch.object(cycle, "list_local_branches", return_value=local_branches),
        patch.object(cycle, "has_remote_branch", return_value=has_remote),
        patch.object(cycle, "branch_commits_ahead", return_value=ahead),
        patch.object(cycle, "worktrees_basic", return_value=live_wts or []),
    ]
    with (
        _enter_all(patches),
        patch.object(
            cycle, "delete_local_branch", return_value=(delete_ok, "")
        ) as dele,
    ):
        cycle._reap_branch_refs(ctx)
    return dele


def test_deep_cutoff_produces_a_date_github_search_accepts():
    """Every test below hands `merged_branches_deep` in already populated, so
    none of them can see the constant that fills it in production.

    `_DEEP_MERGED_CUTOFF_DAYS` spelled "all time" as ≈100 years, which resolved
    to 1926 — a date GitHub search answers with an empty page, not an error. The
    deep map was therefore empty on every repo and the merged-PR arm of
    `_branch_reap_reason` never fired once.
    """
    captured: dict[str, str] = {}

    def _capture(_query: str, variables: dict[str, str], _host: str = "") -> dict:
        captured.update(variables)
        return {"data": {"search": {"nodes": [], "pageInfo": {"hasNextPage": False}}}}

    with patch("cockpit.lib.gh._graphql", side_effect=_capture):
        cycle.fetch_merged_branches(
            "o", "n", cutoff_days=cycle._DEEP_MERGED_CUTOFF_DAYS
        )
    date = captured["search"].split("merged:>=")[1]
    assert date >= "1970-01-01"


@pytest.mark.covers("cycle.reap.merged-clean~1")
def test_reap_deletes_merged_branch_with_no_post_merge_commits(tmp_path):
    ctx = _reap_ctx(tmp_path, merged_deep={"khivi/done": "abc123"})
    dele = _run_reap(ctx, local_branches=["khivi/done"], ahead=0)
    dele.assert_called_once_with(tmp_path, "khivi/done")


def test_reap_warns_when_branch_delete_fails(tmp_path, capsys):
    ctx = _reap_ctx(tmp_path, merged_deep={"khivi/done": "abc123"})
    _run_reap(ctx, local_branches=["khivi/done"], ahead=0, delete_ok=False)
    assert "git branch -D khivi/done failed" in capsys.readouterr().err


def test_reap_keeps_merged_branch_with_post_merge_commits(tmp_path):
    """Branch reset/recreated onto a fresh lineage (commits past the merge head)
    is kept — mirrors _maybe_autoclose's has_unique_commits guard."""
    ctx = _reap_ctx(tmp_path, merged_deep={"khivi/reused": "abc123"})
    dele = _run_reap(ctx, local_branches=["khivi/reused"], ahead=3)
    dele.assert_not_called()


def test_reap_deletes_no_remote_branch_contained_in_default(tmp_path):
    ctx = _reap_ctx(tmp_path)  # not in merged map
    dele = _run_reap(ctx, local_branches=["khivi/scratch"], has_remote=False, ahead=0)
    dele.assert_called_once_with(tmp_path, "khivi/scratch")


@pytest.mark.covers("cycle.reap.unpushed-work~1")
def test_reap_keeps_no_remote_branch_with_unique_commits(tmp_path):
    """The 'block' decision: a never-pushed branch with local-only commits is
    unrecoverable work — keep it."""
    ctx = _reap_ctx(tmp_path)
    dele = _run_reap(ctx, local_branches=["khivi/unpushed"], has_remote=False, ahead=2)
    dele.assert_not_called()


def test_reap_keeps_branch_with_remote_but_no_merged_pr(tmp_path):
    """Has a remote ref, not in the merged map (open elsewhere / pushed work) →
    keep."""
    ctx = _reap_ctx(tmp_path)
    dele = _run_reap(ctx, local_branches=["khivi/live"], has_remote=True)
    dele.assert_not_called()


@pytest.mark.covers("cycle.reap.kept~1")
def test_reap_skips_main_default_worktree_and_open_pr_branches(tmp_path):
    ctx = _reap_ctx(
        tmp_path,
        merged_deep={"main": "x", "khivi/has-wt": "x", "khivi/open": "x"},
        prs=[_pr("khivi/open", state="OPEN")],
    )
    # has-wt is guarded by the fresh worktree read (worktrees_basic), not the
    # start-of-cycle snapshot — see _reap_branch_refs' atomicity rationale.
    dele = _run_reap(
        ctx,
        local_branches=["main", "khivi/has-wt", "khivi/open"],
        ahead=0,
        live_wts=[Worktree(path=tmp_path / "wt", branch="khivi/has-wt")],
    )
    dele.assert_not_called()


@pytest.mark.covers("cycle.reap.fresh-worktrees~1")
def test_reap_skips_branch_with_live_worktree_created_mid_cycle(tmp_path):
    """A brand-new never-pushed branch spawned mid-cycle has a live worktree that
    the start-of-cycle ctx.wts snapshot never saw. Its reason reads "no remote,
    contained in default", but the fresh worktrees_basic read guards it —
    regression: the reaper used to consult the stale snapshot and tried
    `git branch -D` on a live worktree every spawn cycle (git refused; the
    workspace survived but the reap misfired)."""
    ctx = _reap_ctx(tmp_path, wts=[])  # snapshot is irrelevant now — read is fresh
    dele = _run_reap(
        ctx,
        local_branches=["khivi/new1"],
        has_remote=False,
        ahead=0,
        live_wts=[Worktree(path=tmp_path / "new1", branch="khivi/new1")],
    )
    dele.assert_not_called()


def test_reap_dry_run_does_not_delete(tmp_path):
    ctx = _reap_ctx(tmp_path, merged_deep={"khivi/done": "abc123"}, dry=True)
    dele = _run_reap(ctx, local_branches=["khivi/done"], ahead=0)
    dele.assert_not_called()


# --- cycle_all on_repo_done -------------------------------------------------


def _patch_cycle_all_collaborators():
    """Stub everything cycle_all touches except the per-repo loop, so a test can
    assert the on_repo_done callback fires once per repo without standing up
    `gh`/`git`/`cmux`."""
    return (
        patch.object(cycle, "ensure_state_dirs", lambda: None),
        patch.object(cycle, "_drain_close_requests", lambda *, dry: None),
        patch.object(cycle, "close_gone_cwd_workspaces", lambda *, dry: None),
        patch.object(cycle, "_reap_workspace_orphans", lambda *_a, **_k: None),
    )


@pytest.mark.covers("cycle.select.serial-publish~1")
def test_cycle_all_calls_on_repo_done_once_per_repo():
    cfg = {"repos": [{"name": "a", "path": "/a"}, {"name": "b", "path": "/b"}]}
    seen: list[str] = []
    patches = _patch_cycle_all_collaborators()
    with (
        patches[0],
        patches[1],
        patches[2],
        patches[3],
        patch.object(
            cycle, "cycle_repo", lambda repo_entry, *_a, **_k: seen.append("repo")
        ),
    ):
        ticks: list[int] = []
        cycle.cycle_all(
            cfg,
            "khivi",
            dry=False,
            pr_cache={},
            pill_state={},
            on_repo_done=lambda: ticks.append(len(seen)),
        )
    # Fired after each repo, in order: once with 1 repo done, once with 2.
    assert ticks == [1, 2]


def test_cycle_all_names_each_step_and_prints_its_duration(capsys):
    cfg = {"repos": [{"name": "a", "path": "/a"}, {"path": "/repos/b"}]}
    steps: list[str] = []
    patches = _patch_cycle_all_collaborators()
    with (
        patches[0],
        patches[1],
        patches[2],
        patches[3],
        patch.object(cycle, "cycle_repo", lambda *_a, **_k: None),
    ):
        cycle.cycle_all(
            cfg,
            "khivi",
            dry=False,
            pr_cache={},
            pill_state={},
            on_progress=steps.append,
        )

    assert steps[:2] == ["1/2 a", "2/2 b"]
    out = capsys.readouterr().out
    for label in steps:
        assert f"{label} took " in out


def test_cycle_all_on_repo_done_fires_even_when_a_repo_errors():
    cfg = {"repos": [{"name": "a", "path": "/a"}, {"name": "b", "path": "/b"}]}

    def _boom(repo_entry, *_a, **_k):
        if repo_entry["name"] == "a":
            raise RuntimeError("repo a blew up")

    calls: list[str] = []
    patches = _patch_cycle_all_collaborators()
    with (
        patches[0],
        patches[1],
        patches[2],
        patches[3],
        patch.object(cycle, "cycle_repo", _boom),
    ):
        cycle.cycle_all(
            cfg,
            "khivi",
            dry=False,
            pr_cache={},
            pill_state={},
            on_repo_done=lambda: calls.append("x"),
        )
    # The error on repo a is caught; the callback still fires for both repos so
    # repo b surfaces and a's partial cells aren't stranded.
    assert calls == ["x", "x"]


def test_cycle_all_marks_folds_partial_when_a_repo_raises():
    # The raising repo may have died before folding, so the cross-repo pass must
    # not read its absent bucket as "this org has no reviews left" and close the
    # fold's anchor.
    cfg = {"repos": [{"name": "a", "path": "/a"}, {"name": "b", "path": "/b"}]}

    def _boom(repo_entry, *_a, **_k):
        if repo_entry["name"] == "a":
            raise RuntimeError("repo a blew up")

    seen: list[cycle.ReviewFolds] = []
    patches = _patch_cycle_all_collaborators()
    with (
        patches[0],
        patches[1],
        patches[2],
        patches[3],
        patch.object(cycle, "cycle_repo", _boom),
        # The fold pass is cmux-gated; pin it so the assertion doesn't depend on
        # whether the machine running the tests happens to have cmux installed.
        patch.object(cycle, "_cache_only", lambda _cfg: False),
        patch.object(
            cycle, "_reconcile_review_groups", lambda folds, **kw: seen.append(folds)
        ),
    ):
        cycle.cycle_all(cfg, "khivi", dry=False, pr_cache={}, pill_state={})

    assert [f.partial for f in seen] == [True]


def test_cycle_all_leaves_folds_complete_when_every_repo_succeeds():
    cfg = {"repos": [{"name": "a", "path": "/a"}, {"name": "b", "path": "/b"}]}
    seen: list[cycle.ReviewFolds] = []
    patches = _patch_cycle_all_collaborators()
    with (
        patches[0],
        patches[1],
        patches[2],
        patches[3],
        patch.object(cycle, "cycle_repo", lambda *_a, **_k: None),
        # The fold pass is cmux-gated; pin it so the assertion doesn't depend on
        # whether the machine running the tests happens to have cmux installed.
        patch.object(cycle, "_cache_only", lambda _cfg: False),
        patch.object(
            cycle, "_reconcile_review_groups", lambda folds, **kw: seen.append(folds)
        ),
    ):
        cycle.cycle_all(cfg, "khivi", dry=False, pr_cache={}, pill_state={})

    assert [f.partial for f in seen] == [False]


@pytest.mark.covers("cycle.select.callback-isolated~1")
def test_cycle_all_callback_error_does_not_abort_remaining_repos(capsys):
    cfg = {"repos": [{"name": "a", "path": "/a"}, {"name": "b", "path": "/b"}]}
    processed: list[str] = []
    patches = _patch_cycle_all_collaborators()

    def _publish():
        raise RuntimeError("render exploded")

    with (
        patches[0],
        patches[1],
        patches[2],
        patches[3],
        patch.object(
            cycle,
            "cycle_repo",
            lambda repo_entry, *_a, **_k: processed.append(repo_entry["name"]),
        ),
    ):
        cycle.cycle_all(
            cfg,
            "khivi",
            dry=False,
            pr_cache={},
            pill_state={},
            on_repo_done=_publish,
        )
    # A failing callback is swallowed (logged to stderr) — every repo still runs.
    assert processed == ["a", "b"]
    assert "on_repo_done" in capsys.readouterr().err


# --- cycle_all only_repo scoping --------------------------------------------


def test_cycle_all_only_repo_reconciles_just_that_repo():
    # A TUI row keypress passes only_repo=<repo path> so the cycle reconciles
    # only that row's repo — skipping the `gh` round-trips for every other repo.
    cfg = {"repos": [{"name": "a", "path": "/a"}, {"name": "b", "path": "/b"}]}
    seen: list[str] = []
    drained: list[str] = []
    swept: list[str] = []
    with (
        patch.object(cycle, "ensure_state_dirs", lambda: None),
        # Drain is gated on a cmux backend (`not _cache_only`); pin it so the
        # test is deterministic regardless of whether cmux is on PATH (it isn't
        # in CI). Without this the drain is environment-dependent.
        patch.object(cycle, "_cache_only", lambda cfg: False),
        patch.object(
            cycle, "_drain_close_requests", lambda *, dry: drained.append("drain")
        ),
        patch.object(
            cycle,
            "close_gone_cwd_workspaces",
            lambda *, dry: swept.append("gone-cwd"),
        ),
        patch.object(
            cycle, "_reap_workspace_orphans", lambda *_a, **_k: swept.append("reap")
        ),
        patch.object(
            cycle,
            "cycle_repo",
            lambda repo_entry, *_a, **_k: seen.append(repo_entry["name"]),
        ),
    ):
        cycle.cycle_all(
            cfg,
            "khivi",
            dry=False,
            pr_cache={},
            pill_state={},
            only_repo="/b",
        )
    # Only repo b reconciled.
    assert seen == ["b"]
    # The close queue is still drained — a `c`/`C` teardown lands there and the
    # keypress is waiting on it.
    assert drained == ["drain"]
    # The repo-spanning sweeps are skipped for a scoped run — the next full
    # periodic tick handles that global housekeeping.
    assert swept == []


@pytest.mark.covers("rowaction.z-folds~1")
def test_cycle_all_only_repo_never_builds_or_reconciles_folds():
    # A scoped run builds no ReviewFolds and never reaches the cross-repo
    # reconcile: a bucket holding no ref from the scoped repo is dissolved,
    # taking every other org's fold with it.
    cfg = {"repos": [{"name": "a", "path": "/a"}, {"name": "b", "path": "/b"}]}
    folds_seen: list[cycle.ReviewFolds | None] = []
    reconciled: list[cycle.ReviewFolds] = []
    with (
        patch.object(cycle, "ensure_state_dirs", lambda: None),
        patch.object(cycle, "_cache_only", lambda cfg: False),
        patch.object(cycle, "_drain_close_requests", lambda *, dry: None),
        patch.object(cycle, "close_gone_cwd_workspaces", lambda *, dry: None),
        patch.object(cycle, "_reap_workspace_orphans", lambda *_a, **_k: None),
        patch.object(
            cycle,
            "cycle_repo",
            lambda repo_entry, *_a, **kw: folds_seen.append(kw.get("folds")),
        ),
        patch.object(
            cycle,
            "_reconcile_review_groups",
            lambda folds, **kw: reconciled.append(folds),
        ),
    ):
        cycle.cycle_all(
            cfg,
            "khivi",
            dry=False,
            pr_cache={},
            pill_state={},
            only_repo="/b",
        )
    assert reconciled == []
    # Not merely short-circuited elsewhere: `cycle_repo` was handed no folds.
    assert folds_seen == [None]


def test_cycle_all_only_repo_unknown_path_reconciles_nothing():
    cfg = {"repos": [{"name": "a", "path": "/a"}]}
    seen: list[str] = []
    with (
        patch.object(cycle, "ensure_state_dirs", lambda: None),
        patch.object(cycle, "_drain_close_requests", lambda *, dry: None),
        patch.object(cycle, "close_gone_cwd_workspaces", lambda *, dry: None),
        patch.object(cycle, "_reap_workspace_orphans", lambda *_a, **_k: None),
        patch.object(
            cycle,
            "cycle_repo",
            lambda repo_entry, *_a, **_k: seen.append(repo_entry["name"]),
        ),
    ):
        cycle.cycle_all(
            cfg,
            "khivi",
            dry=False,
            pr_cache={},
            pill_state={},
            only_repo="/nonexistent",
        )
    assert seen == []  # no repo matched the scoped path → nothing reconciled


# --- cycle_all parked ("hidden") repos --------------------------------------


def _run_cycle_all_seeing(cfg, **kw) -> list[str]:
    """Run cycle_all with every collaborator stubbed, returning the repo names
    that actually reached `cycle_repo`."""
    seen: list[str] = []
    with (
        patch.object(cycle, "ensure_state_dirs", lambda: None),
        patch.object(cycle, "_cache_only", lambda cfg: False),
        patch.object(cycle, "_drain_close_requests", lambda *, dry: None),
        patch.object(cycle, "close_gone_cwd_workspaces", lambda *, dry: None),
        patch.object(cycle, "_reap_workspace_orphans", lambda *_a, **_k: None),
        patch.object(
            cycle,
            "cycle_repo",
            lambda repo_entry, *_a, **_k: seen.append(repo_entry["name"]),
        ),
    ):
        cycle.cycle_all(cfg, "khivi", dry=False, pr_cache={}, pill_state={}, **kw)
    return seen


@pytest.mark.covers("cycle.select.hidden-skipped~1")
def test_cycle_all_skips_parked_repos(tmp_path):
    # A repo parked in the TUI (`h`) goes dormant: no `gh` fetch, no cells, no
    # auto-spawn, no nudges — it never reaches cycle_repo at all.
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir()
    b.mkdir()
    cfg = {"repos": [{"name": "a", "path": str(a)}, {"name": "b", "path": str(b)}]}
    assert _run_cycle_all_seeing(cfg) == ["a", "b"]
    toggle_hidden(a)
    assert _run_cycle_all_seeing(cfg) == ["b"]


@pytest.mark.covers("cycle.select.scoped-reaches-hidden~1")
def test_cycle_all_only_repo_overrides_parked(tmp_path):
    # An explicit only_repo is a deliberate gesture at that one repo (e.g.
    # `cockpit close` run from inside a parked repo's worktree), so it reconciles
    # even while parked — otherwise the keypress that's waiting on it hangs.
    a = tmp_path / "a"
    a.mkdir()
    cfg = {"repos": [{"name": "a", "path": str(a)}]}
    toggle_hidden(a)
    assert _run_cycle_all_seeing(cfg, only_repo=str(a)) == ["a"]


# ────────────────────────────────────────────────────────────────────────────
# Backend gating: worktree teardown is backend-agnostic and must run on limux /
# none too, not just cmux. The `test_cycle_repo_*` tiers above cover cycle_repo's
# per-backend gating; these cover _prepare_cycle's graceful degrade and the
# cycle_all-level drain / sweep gating. Regression guard for the bug where
# limux's `if ctx.headless: return` stranded every merged worktree.
# ────────────────────────────────────────────────────────────────────────────


def _prepare_cycle_with_state_failure(tmp_path, *, is_cmux: bool):
    """Run _prepare_cycle with workspace_state raising CmuxUnavailable on a
    has-workspace backend; return the resulting ctx (or None)."""
    repo = tmp_path / "repo"
    repo.mkdir()
    with (
        patch.object(cycle, "repo_identity", return_value=("o", "n", "")),
        patch.object(cycle, "prune_worktrees"),
        patch.object(cycle, "worktrees", return_value=[]),
        patch.object(
            cycle, "workspace_state", side_effect=cycle.CmuxUnavailable("boom")
        ),
        patch.object(cycle, "fetch_merged_branches", return_value={}),
        patch.object(cycle, "list_relevant_prs", return_value=[]),
        patch.object(cycle, "find_cockpit_workspaces", return_value={}),
        patch.object(cycle, "origin_head_branch", return_value="main"),
        patch.object(cycle, "is_cmux", return_value=is_cmux),
        patch.object(cycle, "has_workspace_backend", return_value=True),
    ):
        return cycle._prepare_cycle(
            {"path": str(repo), "name": "n"},
            "me",
            cfg={},
            pr_cache={},
            pill_state={},
            dry=False,
        )


@pytest.mark.covers("cycle.prepare.limux-degrades~1")
def test_prepare_cycle_limux_degrades_on_workspace_state_failure(tmp_path):
    """limux: a workspace-listing hiccup must NOT skip the repo — degrade to
    empty cwds so cache writes + autoclose still happen."""
    ctx = _prepare_cycle_with_state_failure(tmp_path, is_cmux=False)
    assert ctx is not None
    assert ctx.headless is True
    assert ctx.cwds == {}
    assert ctx.workspace_state_ok is False  # spawn tier will be skipped this tick


@pytest.mark.covers("cycle.prepare.cmux-down-skips~1")
def test_prepare_cycle_cmux_skips_on_workspace_state_failure(tmp_path):
    """cmux: the reconcile is workspace-centric, so a failure still skips the
    repo (unchanged behavior)."""
    ctx = _prepare_cycle_with_state_failure(tmp_path, is_cmux=True)
    assert ctx is None


def _run_cycle_all(*, is_cmux: bool, has_backend: bool) -> tuple:
    """Run cycle_all (cycle_repo stubbed) under a given backend; return the
    (drain, close_gone, reap) collaborator mocks."""
    with (
        patch.object(cycle, "ensure_state_dirs"),
        patch.object(cycle, "cycle_repo"),
        patch.object(cycle, "_drain_close_requests") as drain,
        patch.object(cycle, "close_gone_cwd_workspaces") as close_gone,
        patch.object(cycle, "_reap_workspace_orphans") as reap,
        patch.object(cycle, "is_cmux", return_value=is_cmux),
        patch.object(cycle, "has_workspace_backend", return_value=has_backend),
    ):
        cycle.cycle_all(
            {"repos": [{"path": "/x", "name": "n"}]},
            "me",
            dry=False,
            pr_cache={},
            pill_state={},
        )
    return drain, close_gone, reap


@pytest.mark.covers("cycle.tiers.close-queue-every-backend~1")
def test_cycle_all_on_limux_drains_and_sweeps_dead_cwds_not_orphans():
    """limux: the close-request drain (user-initiated) and the dead-cwd sweep
    (`close_gone_cwd_workspaces`, no idle gate) run — but the orphan-workspace
    reaper stays cmux-only: its `workspace_is_idle` gate can't be satisfied on
    limux (no `idle=` pill), so running it there would only defer forever."""
    drain, close_gone, reap = _run_cycle_all(is_cmux=False, has_backend=True)
    drain.assert_called_once()
    close_gone.assert_called_once()
    reap.assert_not_called()


@pytest.mark.covers("cycle.tiers.close-queue-every-backend~1")
def test_cycle_all_on_cmux_runs_orphan_reaper():
    """cmux: the orphan-workspace reaper runs — its idle gate works there."""
    drain, close_gone, reap = _run_cycle_all(is_cmux=True, has_backend=True)
    drain.assert_called_once()
    close_gone.assert_called_once()
    reap.assert_called_once()


@pytest.mark.covers("cycle.tiers.close-queue-every-backend~1")
def test_cycle_all_drains_close_but_skips_sweeps_without_backend():
    """tool == none: drain still runs (pure git teardown), but there are no
    workspaces to sweep."""
    drain, close_gone, reap = _run_cycle_all(is_cmux=False, has_backend=False)
    drain.assert_called_once()
    close_gone.assert_not_called()
    reap.assert_not_called()


# ── GitHub-issue ticket provider (tickets: github) ──────────────────────────


def _github_devdone_ctx(tmp_path, *, dry=False, cfg=None):
    ctx = _stub_repo_cycle(tmp_path)
    ctx.dry = dry
    ctx.repo_entry = {"tickets": "github"}
    ctx.cfg = cfg if cfg is not None else {}
    return ctx


def test_github_prefetch_maps_label_to_devdone(tmp_path):
    ctx = _github_devdone_ctx(tmp_path)
    pr = _devdone_pr("Closes #5", branch="khivi/issue-5")
    # default dev-done label is "ready for review"
    issues = {
        "#5": {"labels": ["ready for review"], "state": "open", "title": "Fix login"}
    }
    with (
        patch("cockpit.lib.tickets.fetch_issues", return_value=issues),
        patch.object(cycle.time, "time", return_value=1000.0),
    ):
        block = _prefetch_one(ctx, pr)
    assert block == {
        "tickets": [
            {
                "id": "#5",
                "state": "ready for review",
                "title": "Fix login",
                # GitHub's URL is constructed from the ref + the repo nwo — the
                # one provider that needs no footer link.
                "url": "https://github.com/o/n/issues/5",
                "done": "dev",
            }
        ],
        "fetched_at": 1000.0,
        "provider": "github",
    }


def test_github_prefetch_unlabeled_issue_keeps_state(tmp_path):
    ctx = _github_devdone_ctx(tmp_path)
    pr = _devdone_pr("Closes #5", branch="khivi/issue-5")
    issues = {"#5": {"labels": ["bug"], "state": "open", "title": "Fix login"}}
    with (
        patch("cockpit.lib.tickets.fetch_issues", return_value=issues),
        patch.object(cycle.time, "time", return_value=1000.0),
    ):
        block = _prefetch_one(ctx, pr)
    assert block["tickets"] == [
        {
            "id": "#5",
            "state": "open",
            "title": "Fix login",
            "url": "https://github.com/o/n/issues/5",
            "done": None,
        }
    ]


def test_github_track_dev_done_lights_pill(tmp_path):
    ctx = _github_devdone_ctx(tmp_path)
    block = {"tickets": [{"id": "#5", "state": "ready for review"}]}
    with patch.object(cycle, "apply_devdone_pill") as pill:
        cycle._track_dev_done(ctx, "ws:1", block)
    pill.assert_called_once_with("ws:1", "#5")


def test_github_track_dev_done_clears_when_not_labeled(tmp_path):
    ctx = _github_devdone_ctx(tmp_path)
    block = {"tickets": [{"id": "#5", "state": "open"}]}
    with patch.object(cycle, "apply_devdone_pill") as pill:
        cycle._track_dev_done(ctx, "ws:1", block)
    pill.assert_called_once_with("ws:1", None)


def _github_merge_ctx(tmp_path, *, done_on_merge=True, dry=False):
    return _transition_ctx(
        tmp_path,
        cfg={},
        repo_entry={"tickets": {"provider": "github", "close_on_merge": done_on_merge}},
        dry=dry,
    )


def _github_merge_patches(*, viewer="khivi", issue=None):
    if issue is None:
        issue = {"ref": "#5", "state": "open", "assignees": ["khivi"]}
    return [
        patch.object(cycle, "is_ancestor", return_value=True),
        patch.object(
            cycle,
            "find_pr_payload",
            return_value={"ticket": {"tickets": [{"id": "#5", "state": "open"}]}},
        ),
        patch.object(cycle, "github_viewer_login", return_value=viewer),
        patch.object(cycle, "fetch_issue", return_value=issue),
    ]


def test_github_transition_closes_issue(tmp_path):
    ctx = _github_merge_ctx(tmp_path)
    with (
        _enter_all(_github_merge_patches()),
        patch.object(cycle, "close_issue", return_value=True) as close,
    ):
        cycle._transition_merged_tickets(ctx)
    close.assert_called_once_with("#5", repo_nwo="o/n", repo_dir=str(tmp_path))
    assert ctx.pill_state.get("merged-done:o/n:#5") is True


def test_github_transition_noop_when_flag_off(tmp_path):
    ctx = _github_merge_ctx(tmp_path, done_on_merge=False)
    with (
        _enter_all(_github_merge_patches()),
        patch.object(cycle, "close_issue") as close,
    ):
        cycle._transition_merged_tickets(ctx)
    close.assert_not_called()


def test_github_transition_skips_non_assignee(tmp_path):
    ctx = _github_merge_ctx(tmp_path)
    issue = {"ref": "#5", "state": "open", "assignees": ["someone-else"]}
    with (
        _enter_all(_github_merge_patches(issue=issue)),
        patch.object(cycle, "close_issue") as close,
    ):
        cycle._transition_merged_tickets(ctx)
    close.assert_not_called()
    assert ctx.pill_state.get("merged-done:o/n:#5") is True  # evaluated, won't requery


def test_github_transition_skips_already_closed(tmp_path):
    ctx = _github_merge_ctx(tmp_path)
    issue = {"ref": "#5", "state": "closed", "assignees": ["khivi"]}
    with (
        _enter_all(_github_merge_patches(issue=issue)),
        patch.object(cycle, "close_issue") as close,
    ):
        cycle._transition_merged_tickets(ctx)
    close.assert_not_called()


def test_github_transition_failed_close_clears_marker(tmp_path):
    ctx = _github_merge_ctx(tmp_path)
    with (
        _enter_all(_github_merge_patches()),
        patch.object(cycle, "close_issue", return_value=False),
    ):
        cycle._transition_merged_tickets(ctx)
    assert "merged-done:o/n:#5" not in ctx.pill_state


def test_github_transition_noop_when_dry(tmp_path):
    ctx = _github_merge_ctx(tmp_path, dry=True)
    with (
        _enter_all(_github_merge_patches()),
        patch.object(cycle, "close_issue") as close,
    ):
        cycle._transition_merged_tickets(ctx)
    close.assert_not_called()


# ── stacked-PR sidebar groups ────────────────────────────────────────────────


def _stack_pr(
    number: int, branch: str, base: str, *, state: str = "OPEN", mine: bool = True
) -> PR:
    return PR(
        mine=mine,
        number=number,
        title=f"pr {number}",
        branch=branch,
        url="",
        author="khivi",
        is_draft=False,
        review_decision="",
        mergeable="MERGEABLE",
        ci="passed",
        unaddressed=0,
        total_from_others=0,
        state=state,
        base=base,
    )


def _stack_ctx(
    tmp_path,
    chain,
    *,
    dry=False,
    extra_prs=(),
    coworkers=(),
    snoozed=(),
    repo_entry=None,
    repo_dir="repo",
    sidebar_tag="",
    cfg=None,
):
    """RepoCycle with one tracked workspace per (ref, branch, base) in `chain`.

    Refs listed in `coworkers` get a `mine=False` PR — someone else's, i.e. a
    review workspace. Refs listed in `snoozed` get a snoozed `NudgePref`.
    `repo_dir` scopes the worktrees under a distinct root so two ctxs can stand
    in for two repos of the same org. `sidebar_tag` is the repo's resolved tag
    as the daemon threads it onto each `Worktree`; `cfg` carries the `orgs`
    block `_fold_tag` reads for an org-keyed bucket.
    """
    repo = tmp_path / repo_dir
    wts, prs, tracked, cwds, prefs = [], [], {}, {}, {}
    for i, (ref, branch, base) in enumerate(chain, start=1):
        wt = Worktree(path=repo / f"wt-{i}", branch=branch, sidebar_tag=sidebar_tag)
        pr = _stack_pr(i, branch, base, mine=ref not in coworkers)
        wts.append(wt)
        prs.append(pr)
        tracked[ref] = (pr, wt)
        cwds[ref] = wt.path
        if ref in snoozed:
            prefs[pr.number] = NudgePref(snoozed=True, wake_on="0|")
    ctx = _color_ctx(tmp_path, repo_path=repo, wts=wts, cwds=cwds, dry=dry)
    ctx.prs = [*prs, *extra_prs]
    ctx.tracked = tracked
    ctx.repo_entry = repo_entry or {"name": "n"}
    ctx.cfg = cfg or {}
    ctx.prefs = prefs
    return ctx


def _group(ref, name, anchor, members, icon=""):
    from cockpit.lib.cmux import WorkspaceGroup

    return WorkspaceGroup(
        ref=ref, name=name, anchor=anchor, members=tuple(members), icon=icon
    )


@pytest.mark.covers("stacks.header~1")
def test_reconcile_sidebar_groups_creates_a_group_named_for_the_tip(tmp_path):
    # The tip names the fold and leads it (`create_workspace_group` lands the
    # first ref at the top), the same order the TUI renders the chain in.
    ctx = _stack_ctx(
        tmp_path,
        [
            ("workspace:1", "khivi/a", "main"),
            ("workspace:2", "khivi/b", "khivi/a"),
            ("workspace:3", "khivi/c", "khivi/b"),
        ],
    )
    with (
        patch.object(cycle, "list_workspace_groups", return_value=[]),
        patch.object(cycle, "create_workspace_group") as create,
    ):
        cycle._reconcile_sidebar_groups(
            ctx, {"workspace:1", "workspace:2", "workspace:3"}
        )

    tip_label = ctx.tracked["workspace:3"][1].label
    create.assert_called_once_with(
        f"{tip_label} (3)",
        ["workspace:3", "workspace:1", "workspace:2"],
        icon=STACK_GROUP_ICON,
    )


def test_stack_header_carries_the_repos_sidebar_tag(tmp_path):
    # A bare branch label says nothing about which repo the chain is in, and the
    # member rows below the header all carry the tag — so the header does too,
    # through the one function that owns tag application.
    ctx = _stack_ctx(
        tmp_path,
        [
            ("workspace:1", "khivi/a", "main"),
            ("workspace:2", "khivi/b", "khivi/a"),
        ],
        sidebar_tag="🛡️ mlops",
    )
    with (
        patch.object(cycle, "list_workspace_groups", return_value=[]),
        patch.object(cycle, "create_workspace_group") as create,
    ):
        cycle._reconcile_sidebar_groups(ctx, {"workspace:1", "workspace:2"})

    tip = ctx.tracked["workspace:2"][1]
    assert create.call_args.args[0] == f"🛡️ mlops·{tip.label} (2)"


def test_an_untagged_stack_header_is_unchanged(tmp_path):
    # `sidebar_tag` is opt-in, so an unset one leaves the header byte-identical.
    ctx = _stack_ctx(
        tmp_path,
        [
            ("workspace:1", "khivi/a", "main"),
            ("workspace:2", "khivi/b", "khivi/a"),
        ],
    )
    with (
        patch.object(cycle, "list_workspace_groups", return_value=[]),
        patch.object(cycle, "create_workspace_group") as create,
    ):
        cycle._reconcile_sidebar_groups(ctx, {"workspace:1", "workspace:2"})

    tip = ctx.tracked["workspace:2"][1]
    assert create.call_args.args[0] == f"{tip.label} (2)"


def test_reconcile_sidebar_groups_ignores_unstacked_prs(tmp_path):
    ctx = _stack_ctx(
        tmp_path,
        [("workspace:1", "khivi/a", "main"), ("workspace:2", "khivi/b", "main")],
    )
    with (
        patch.object(cycle, "list_workspace_groups", return_value=[]),
        patch.object(cycle, "create_workspace_group") as create,
    ):
        cycle._reconcile_sidebar_groups(ctx, {"workspace:1", "workspace:2"})

    create.assert_not_called()


def test_reconcile_sidebar_groups_skips_stack_without_two_workspaces(tmp_path):
    # #2 is stacked on #1 but has no local worktree — nothing to fold together.
    ctx = _stack_ctx(tmp_path, [("workspace:1", "khivi/a", "main")])
    ctx.prs.append(_stack_pr(2, "khivi/b", "khivi/a"))
    with (
        patch.object(cycle, "list_workspace_groups", return_value=[]),
        patch.object(cycle, "create_workspace_group") as create,
    ):
        cycle._reconcile_sidebar_groups(ctx, {"workspace:1"})

    create.assert_not_called()


@pytest.mark.covers("folds.anchor-title~1")
def test_reconcile_sidebar_groups_adds_new_member_to_existing_group(tmp_path):
    ctx = _stack_ctx(
        tmp_path,
        [
            ("workspace:1", "khivi/a", "main"),
            ("workspace:2", "khivi/b", "khivi/a"),
            ("workspace:3", "khivi/c", "khivi/b"),
        ],
    )
    existing = _group("wg:1", "old", "workspace:9", ["workspace:1", "workspace:2"])
    with (
        patch.object(cycle, "list_workspace_groups", return_value=[existing]),
        patch.object(cycle, "create_workspace_group") as create,
        patch.object(cycle, "add_to_workspace_group") as add,
        patch.object(cycle, "rename_workspace_group") as rename,
        patch.object(cycle, "rename_group_anchor") as retitle,
        patch.object(cycle, "ungroup_workspaces") as ungroup,
    ):
        cycle._reconcile_sidebar_groups(
            ctx, {"workspace:1", "workspace:2", "workspace:3"}
        )

    create.assert_not_called()
    ungroup.assert_not_called()
    add.assert_called_once_with("wg:1", "workspace:3")
    rename.assert_called_once()  # "old" → "<label> (3)"
    retitle.assert_called_once_with("workspace:9", rename.call_args.args[1])


def test_reconcile_sidebar_groups_removes_departed_member(tmp_path):
    # #3 was re-based off the stack onto the trunk — it leaves the fold, while
    # the group itself survives for the two PRs still stacked.
    ctx = _stack_ctx(
        tmp_path,
        [
            ("workspace:1", "khivi/a", "main"),
            ("workspace:2", "khivi/b", "khivi/a"),
            ("workspace:3", "khivi/c", "main"),
        ],
    )
    existing = _group(
        "wg:1",
        "x",
        "workspace:9",
        ["workspace:1", "workspace:2", "workspace:3"],
    )
    with (
        patch.object(cycle, "list_workspace_groups", return_value=[existing]),
        patch.object(cycle, "remove_from_workspace_group") as remove,
    ):
        cycle._reconcile_sidebar_groups(
            ctx, {"workspace:1", "workspace:2", "workspace:3"}
        )

    remove.assert_called_once_with("workspace:3")


def test_reconcile_sidebar_groups_dissolves_a_group_whose_stack_is_gone(tmp_path):
    # The root merged, so the survivors are no longer stacked on anything.
    ctx = _stack_ctx(
        tmp_path,
        [("workspace:1", "khivi/a", "main"), ("workspace:2", "khivi/b", "main")],
    )
    existing = _group("wg:1", "x", "workspace:9", ["workspace:1", "workspace:2"])
    ctx.cwds["workspace:9"] = fold_anchor_cwd()
    with (
        patch.object(cycle, "list_workspace_groups", return_value=[existing]),
        patch.object(cycle, "ungroup_workspaces") as ungroup,
        patch.object(cycle, "cmux_close_workspace_best_effort") as close,
    ):
        cycle._reconcile_sidebar_groups(ctx, {"workspace:1", "workspace:2"})

    ungroup.assert_called_once_with("wg:1")
    # The header row is cockpit's own spawned anchor — dissolving the group
    # would otherwise strand it as a loose sidebar row.
    close.assert_called_once_with("workspace:9")


def test_reconcile_sidebar_groups_never_closes_a_member_as_the_anchor(tmp_path):
    # A hand-made group anchored on a real stack member (or an older cockpit
    # group) must lose the fold, never the workspace.
    ctx = _stack_ctx(
        tmp_path,
        [("workspace:1", "khivi/a", "main"), ("workspace:2", "khivi/b", "main")],
    )
    existing = _group("wg:1", "x", "workspace:1", ["workspace:1", "workspace:2"])
    with (
        patch.object(cycle, "list_workspace_groups", return_value=[existing]),
        patch.object(cycle, "ungroup_workspaces"),
        patch.object(cycle, "cmux_close_workspace_best_effort") as close,
    ):
        cycle._reconcile_sidebar_groups(ctx, {"workspace:1", "workspace:2"})

    close.assert_not_called()


def test_reconcile_sidebar_groups_rebuilds_a_group_anchored_on_a_member(tmp_path):
    # The anchor's row IS the header, so a group headed by a stack member folds
    # N-1 rows under a header that says N. Dissolve and rebuild it on cmux's own
    # throwaway anchor — the member is preserved, only the fold is remade.
    ctx = _stack_ctx(
        tmp_path,
        [("workspace:1", "khivi/a", "main"), ("workspace:2", "khivi/b", "khivi/a")],
    )
    existing = _group(
        "wg:1", "b (2)", "workspace:1", ["workspace:1", "workspace:2"], STACK_GROUP_ICON
    )
    with (
        patch.object(cycle, "list_workspace_groups", return_value=[existing]),
        patch.object(cycle, "create_workspace_group") as create,
        patch.object(cycle, "ungroup_workspaces") as ungroup,
        patch.object(cycle, "cmux_close_workspace_best_effort") as close,
    ):
        cycle._reconcile_sidebar_groups(ctx, {"workspace:1", "workspace:2"})

    create.assert_called_once()
    ungroup.assert_called_once_with("wg:1")
    close.assert_not_called()  # the anchor is a real workspace of ours


def test_reconcile_sidebar_groups_reaps_a_stranded_anchor_only_group(tmp_path):
    # The stack's workspaces were closed and respawned under new refs, leaving
    # cockpit's old anchor alone in its group. `owned` can never intersect it
    # again, so without this sweep it strands as a duplicate sidebar header.
    ctx = _stack_ctx(
        tmp_path,
        [("workspace:5", "khivi/a", "main"), ("workspace:6", "khivi/b", "khivi/a")],
    )
    stray = _group("wg:1", "b (2)", "workspace:1", ["workspace:1"], STACK_GROUP_ICON)
    ctx.cwds["workspace:1"] = fold_anchor_cwd()
    with (
        patch.object(cycle, "list_workspace_groups", return_value=[stray]),
        patch.object(cycle, "create_workspace_group"),
        patch.object(cycle, "ungroup_workspaces") as ungroup,
        patch.object(cycle, "cmux_close_workspace_best_effort") as close,
    ):
        cycle._reconcile_sidebar_groups(ctx, {"workspace:5", "workspace:6"})

    ungroup.assert_called_once_with("wg:1")
    close.assert_called_once_with("workspace:1")


@pytest.mark.covers("folds.dissolve-spares-user-workspace~1")
def test_reconcile_sidebar_groups_never_closes_a_user_workspace_heading_a_group(
    tmp_path,
):
    # A hand-made group headed by a workspace outside the repo: dissolving the
    # fold must leave that workspace open, even when it sits in $HOME.
    ctx = _stack_ctx(
        tmp_path,
        [("workspace:1", "khivi/a", "main"), ("workspace:2", "khivi/b", "main")],
    )
    ctx.cwds["workspace:9"] = Path.home()
    existing = _group("wg:1", "x", "workspace:9", ["workspace:1", "workspace:2"])
    with (
        patch.object(cycle, "list_workspace_groups", return_value=[existing]),
        patch.object(cycle, "ungroup_workspaces") as ungroup,
        patch.object(cycle, "cmux_close_workspace_best_effort") as close,
    ):
        cycle._reconcile_sidebar_groups(ctx, {"workspace:1", "workspace:2"})

    ungroup.assert_called_once_with("wg:1")
    close.assert_not_called()


@pytest.mark.covers("folds.dissolve-spares-user-workspace~1")
def test_reconcile_review_groups_never_closes_a_user_workspace_heading_a_fold():
    stranded = _group(
        "wg:1", "n reviews (2)", "workspace:9", ["workspace:9"], icon=REVIEW_GROUP_ICON
    )
    with (
        patch.object(cycle, "list_workspace_groups", return_value=[stranded]),
        patch.object(cycle, "ungroup_workspaces") as ungroup,
        patch.object(cycle, "cmux_close_workspace_best_effort") as close,
    ):
        cycle._reconcile_review_groups(
            cycle.ReviewFolds(cwds={"workspace:9": Path.home()}), dry=False
        )

    ungroup.assert_called_once_with("wg:1")
    close.assert_not_called()


@pytest.mark.covers("folds.remove-before-place~1")
def test_reconcile_sidebar_groups_removes_a_ref_before_moving_it(tmp_path):
    # Two chains, 1→6 and 3→4, with 1 still in 3/4's old group. 1 leaves that
    # group before it joins 6's, so neither cmux behaviour strands it.
    ctx = _stack_ctx(
        tmp_path,
        [
            ("workspace:1", "khivi/a", "main"),
            ("workspace:6", "khivi/f", "khivi/a"),
            ("workspace:3", "khivi/c", "main"),
            ("workspace:4", "khivi/d", "khivi/c"),
        ],
    )
    old = _group(
        "wg:0", "x", "workspace:80", ["workspace:1", "workspace:3", "workspace:4"]
    )
    other = _group("wg:1", "y", "workspace:81", ["workspace:6"])
    refs = {"workspace:1", "workspace:3", "workspace:4", "workspace:6"}
    calls = MagicMock()
    with (
        patch.object(cycle, "list_workspace_groups", return_value=[old, other]),
        patch.object(cycle, "add_to_workspace_group", calls.add),
        patch.object(cycle, "remove_from_workspace_group", calls.remove),
    ):
        cycle._reconcile_sidebar_groups(ctx, refs)

    mine = [c for c in calls.mock_calls if "workspace:1" in c.args]
    assert mine == [call.remove("workspace:1"), call.add("wg:1", "workspace:1")]


@pytest.mark.covers("folds.remove-before-place~1")
def test_reconcile_review_groups_removes_a_review_before_folding_it():
    # 2 is an unread review still sitting in the snoozed fold beside 5. It
    # leaves that fold before the reviews fold is created around it.
    snoozed = _group(
        "wg:0",
        "💤 (2) r",
        "workspace:80",
        ["workspace:2", "workspace:5"],
        icon=SNOOZE_GROUP_ICON,
    )
    folds = cycle.ReviewFolds(
        buckets={"r": ["workspace:2"]},
        snoozed={"r": ["workspace:5"]},
        owned={"workspace:2", "workspace:5"},
    )
    calls = MagicMock()
    with (
        patch.object(cycle, "list_workspace_groups", return_value=[snoozed]),
        patch.object(cycle, "create_workspace_group", calls.create),
        patch.object(cycle, "remove_from_workspace_group", calls.remove),
        patch.object(cycle, "move_workspace_group_to_end"),
    ):
        cycle._reconcile_review_groups(folds, dry=False)

    assert [c[0] for c in calls.mock_calls] == ["remove", "create"]
    assert calls.remove.call_args.args == ("workspace:2",)
    assert calls.create.call_args.args[1] == ["workspace:2"]


def test_reconcile_sidebar_groups_spares_a_stranded_group_without_our_icon(tmp_path):
    # An empty fold the user built by hand is still theirs.
    ctx = _stack_ctx(
        tmp_path,
        [("workspace:5", "khivi/a", "main"), ("workspace:6", "khivi/b", "khivi/a")],
    )
    stray = _group("wg:1", "scratch", "workspace:1", ["workspace:1"], "folder")
    with (
        patch.object(cycle, "list_workspace_groups", return_value=[stray]),
        patch.object(cycle, "create_workspace_group"),
        patch.object(cycle, "ungroup_workspaces") as ungroup,
        patch.object(cycle, "cmux_close_workspace_best_effort") as close,
    ):
        cycle._reconcile_sidebar_groups(ctx, {"workspace:5", "workspace:6"})

    ungroup.assert_not_called()
    close.assert_not_called()


def test_reconcile_sidebar_groups_leaves_foreign_groups_alone(tmp_path):
    # A group the user built by hand around unrelated workspaces is not ours to
    # rename, re-member, or dissolve.
    ctx = _stack_ctx(
        tmp_path,
        [("workspace:1", "khivi/a", "main"), ("workspace:2", "khivi/b", "main")],
    )
    foreign = _group("wg:9", "mine", "workspace:8", ["workspace:8", "workspace:7"])
    with (
        patch.object(cycle, "list_workspace_groups", return_value=[foreign]),
        patch.object(cycle, "ungroup_workspaces") as ungroup,
        patch.object(cycle, "remove_from_workspace_group") as remove,
    ):
        cycle._reconcile_sidebar_groups(ctx, {"workspace:1", "workspace:2"})

    ungroup.assert_not_called()
    remove.assert_not_called()


def test_reconcile_sidebar_groups_dry_noops(tmp_path):
    ctx = _stack_ctx(
        tmp_path,
        [("workspace:1", "khivi/a", "main"), ("workspace:2", "khivi/b", "khivi/a")],
        dry=True,
    )
    with patch.object(cycle, "list_workspace_groups") as lst:
        cycle._reconcile_sidebar_groups(ctx, {"workspace:1", "workspace:2"})

    lst.assert_not_called()


# ── coworker-review fold ─────────────────────────────────────────────────────


def _folds(*ctx_refs):
    """Run the per-repo pass over each (ctx, keep_refs) pair with cmux stubbed
    out, and return the accumulated `ReviewFolds` — the input the cross-repo
    review pass consumes.
    """
    folds = cycle.ReviewFolds()
    with (
        patch.object(cycle, "list_workspace_groups", return_value=[]),
        patch.object(cycle, "create_workspace_group", return_value=None),
    ):
        for ctx, refs in ctx_refs:
            cycle._reconcile_sidebar_groups(ctx, refs, folds)
    return folds


@pytest.mark.covers("sidebar-tag.fold-header~1")
def test_fold_tag_reads_the_org_block_not_a_members_expanded_tag(tmp_path):
    # `apply_org_defaults` copies the org's scalar down and `expand_sidebar_tags`
    # rewrites `{repo}` per member, so the repo entry reads `🛡️ mlops` — naming
    # the whole org's fold after one of its repos. The org block is the identity.
    cfg = {"orgs": {"Acme": {"sidebar_tag": "🛡️ {repo}"}}}
    repo_entry = {"name": "mlops", "org": "Acme", "sidebar_tag": "🛡️ mlops"}
    assert cycle._fold_tag(cfg, repo_entry) == "🛡️"


@pytest.mark.covers("sidebar-tag.fold-header~1")
def test_fold_tag_keeps_a_literal_org_tag_whole(tmp_path):
    cfg = {"orgs": {"Acme": {"sidebar_tag": "♻️"}}}
    assert cycle._fold_tag(cfg, {"name": "a", "org": "Acme"}) == "♻️"


def test_fold_tag_reads_an_org_less_repos_own_tag(tmp_path):
    # With no org the bucket key *is* the repo, so its own (already expanded)
    # tag is the fold's identity.
    assert cycle._fold_tag({}, {"name": "dotfiles", "sidebar_tag": "🎛️"}) == "🎛️"


def test_fold_tag_is_empty_when_nothing_survives(tmp_path):
    # No tag at all, an org that declares none, and a tag that is *only* the
    # per-repo token — each leaves the header falling back to the bucket name.
    assert cycle._fold_tag({}, {"name": "dotfiles"}) == ""
    assert cycle._fold_tag({"orgs": {"Acme": {}}}, {"name": "a", "org": "Acme"}) == ""
    assert (
        cycle._fold_tag(
            {"orgs": {"Acme": {"sidebar_tag": "{repo}"}}}, {"name": "a", "org": "Acme"}
        )
        == ""
    )


def test_a_tagged_bucket_names_its_folds_by_the_glyph(tmp_path):
    # The org name is the long part; the glyph is what every member row below
    # already shows. The state word stays — one small monochrome symbol is all
    # that otherwise separates an org's two folds.
    ctx = _stack_ctx(
        tmp_path,
        [("workspace:1", "them/a", "main"), ("workspace:2", "khivi/b", "main")],
        coworkers=("workspace:1",),
        snoozed=("workspace:2",),
        repo_entry={"name": "mlops", "org": "Acme", "sidebar_tag": "🛡️ mlops"},
        cfg={"orgs": {"Acme": {"sidebar_tag": "🛡️ {repo}"}}},
    )
    folds = _folds((ctx, {"workspace:1", "workspace:2"}))
    assert folds.tags == {"Acme": "🛡️"}

    with (
        patch.object(cycle, "list_workspace_groups", return_value=[]),
        patch.object(cycle, "create_workspace_group", return_value=None) as create,
    ):
        cycle._reconcile_review_groups(folds, dry=False)

    assert [c.args[0] for c in create.call_args_list] == [
        "🛡️ reviews (1)",
        "🛡️ 💤 (1) mlops",
    ]


def test_snoozed_folds_split_per_repo_while_reviews_share_the_org(tmp_path):
    # One org-wide snoozed pile hid which repo a snooze belonged to; reviews
    # stay one queue per org.
    org = {"orgs": {"Acme": {"sidebar_tag": "🛡️ {repo}"}}}
    a = _stack_ctx(
        tmp_path,
        [("workspace:1", "them/a", "main"), ("workspace:2", "khivi/b", "main")],
        coworkers=("workspace:1",),
        snoozed=("workspace:2",),
        repo_entry={"name": "mlops", "org": "Acme", "sidebar_tag": "🛡️ mlops"},
        repo_dir="a",
        cfg=org,
    )
    b = _stack_ctx(
        tmp_path,
        [("workspace:3", "them/c", "main"), ("workspace:4", "khivi/d", "main")],
        coworkers=("workspace:3",),
        snoozed=("workspace:4",),
        repo_entry={"name": "infra", "org": "Acme", "sidebar_tag": "🛡️ infra"},
        repo_dir="b",
        cfg=org,
    )
    folds = _folds(
        (a, {"workspace:1", "workspace:2"}), (b, {"workspace:3", "workspace:4"})
    )

    with (
        patch.object(cycle, "list_workspace_groups", return_value=[]),
        patch.object(cycle, "create_workspace_group", return_value=None) as create,
    ):
        cycle._reconcile_review_groups(folds, dry=False)

    assert [(c.args[0], c.args[1]) for c in create.call_args_list] == [
        ("🛡️ reviews (2)", ["workspace:1", "workspace:3"]),
        ("🛡️ 💤 (1) infra", ["workspace:4"]),
        ("🛡️ 💤 (1) mlops", ["workspace:2"]),
    ]


def test_an_untagged_bucket_keeps_its_name_in_the_fold_header(tmp_path):
    ctx = _stack_ctx(
        tmp_path,
        [("workspace:1", "them/a", "main")],
        coworkers=("workspace:1",),
        repo_entry={"name": "dotfiles"},
    )
    folds = _folds((ctx, {"workspace:1"}))
    assert folds.tags == {"dotfiles": ""}

    with (
        patch.object(cycle, "list_workspace_groups", return_value=[]),
        patch.object(cycle, "create_workspace_group", return_value=None) as create,
    ):
        cycle._reconcile_review_groups(folds, dry=False)

    assert create.call_args.args[0] == "dotfiles reviews (1)"


def test_reconcile_sidebar_groups_leaves_the_reviews_fold_to_the_org_pass(tmp_path):
    # The per-repo pass only collects reviews; it must not create, rename, or
    # dissolve the org-keyed fold — that group belongs to the cross-repo pass.
    ctx = _stack_ctx(
        tmp_path,
        [("workspace:1", "them/a", "main"), ("workspace:2", "them/b", "main")],
        coworkers=("workspace:1", "workspace:2"),
    )
    existing = _group(
        "wg:1",
        "n reviews (2)",
        "workspace:9",
        ["workspace:1", "workspace:2"],
        icon=REVIEW_GROUP_ICON,
    )
    folds = cycle.ReviewFolds()
    with (
        patch.object(cycle, "list_workspace_groups", return_value=[existing]),
        patch.object(cycle, "create_workspace_group") as create,
        patch.object(cycle, "ungroup_workspaces") as ungroup,
    ):
        cycle._reconcile_sidebar_groups(ctx, {"workspace:1", "workspace:2"}, folds)

    create.assert_not_called()
    ungroup.assert_not_called()
    assert folds.buckets == {"n": ["workspace:1", "workspace:2"]}
    assert folds.owned == {"workspace:1", "workspace:2"}


def test_reconcile_review_groups_folds_coworker_prs(tmp_path):
    ctx = _stack_ctx(
        tmp_path,
        [
            ("workspace:1", "khivi/a", "main"),
            ("workspace:2", "them/b", "main"),
            ("workspace:3", "them/c", "main"),
        ],
        coworkers=("workspace:2", "workspace:3"),
        repo_entry={"name": "Cockpit"},
    )
    folds = _folds((ctx, {"workspace:1", "workspace:2", "workspace:3"}))
    with (
        patch.object(cycle, "list_workspace_groups", return_value=[]),
        patch.object(
            cycle,
            "create_workspace_group",
            return_value=_group("wg:1", "Cockpit reviews (2)", "workspace:9", []),
        ) as create,
        patch.object(cycle, "move_workspace_group_to_end") as move,
    ):
        cycle._reconcile_review_groups(folds, dry=False)

    create.assert_called_once_with(
        "Cockpit reviews (2)",
        ["workspace:2", "workspace:3"],
        icon=REVIEW_GROUP_ICON,
        collapsed=True,
    )
    move.assert_called_once_with("wg:1")


@pytest.mark.covers("folds.lift~1")
def test_reconcile_review_groups_lifts_loose_rows_after_parking_folds(tmp_path):
    ctx = _stack_ctx(
        tmp_path,
        [("workspace:2", "them/b", "main")],
        coworkers=("workspace:2",),
        repo_entry={"name": "Cockpit"},
    )
    folds = _folds((ctx, {"workspace:2"}))
    calls: list[object] = []
    with (
        patch.object(cycle, "list_workspace_groups", return_value=[]),
        patch.object(
            cycle,
            "create_workspace_group",
            return_value=_group("wg:1", "Cockpit reviews (1)", "workspace:9", []),
        ),
        patch.object(
            cycle, "move_workspace_group_to_end", side_effect=lambda r: calls.append(r)
        ),
        patch.object(
            cycle,
            "lift_loose_workspaces",
            side_effect=lambda icons: calls.append(sorted(icons)),
        ),
    ):
        cycle._reconcile_review_groups(folds, dry=False)

    assert calls == ["wg:1", sorted({REVIEW_GROUP_ICON, cycle.SNOOZE_GROUP_ICON})]


def test_reconcile_review_groups_folds_an_org_across_its_repos(tmp_path):
    # The point of the org bucket: one coworker PR per repo is two reviews for
    # the org, so they fold together instead of each staying a loose row.
    org = {"name": "mlops-os", "org": "Reality Defender"}
    sibling = {"name": "mlops-os-infra", "org": "Reality Defender"}
    a = _stack_ctx(
        tmp_path,
        [("workspace:1", "them/a", "main")],
        coworkers=("workspace:1",),
        repo_entry=org,
        repo_dir="repo-a",
    )
    b = _stack_ctx(
        tmp_path,
        [("workspace:2", "them/b", "main")],
        coworkers=("workspace:2",),
        repo_entry=sibling,
        repo_dir="repo-b",
    )
    folds = _folds((a, {"workspace:1"}), (b, {"workspace:2"}))
    assert folds.buckets == {"Reality Defender": ["workspace:1", "workspace:2"]}

    with (
        patch.object(cycle, "list_workspace_groups", return_value=[]),
        patch.object(cycle, "create_workspace_group", return_value=None) as create,
    ):
        cycle._reconcile_review_groups(folds, dry=False)

    create.assert_called_once_with(
        "Reality Defender reviews (2)",
        ["workspace:1", "workspace:2"],
        icon=REVIEW_GROUP_ICON,
        collapsed=True,
    )


def test_reconcile_review_groups_keeps_orgs_in_separate_folds(tmp_path):
    a = _stack_ctx(
        tmp_path,
        [("workspace:1", "them/a", "main"), ("workspace:2", "them/b", "main")],
        coworkers=("workspace:1", "workspace:2"),
        repo_entry={"name": "beta", "org": "Envesya"},
        repo_dir="repo-a",
    )
    b = _stack_ctx(
        tmp_path,
        [("workspace:3", "them/c", "main"), ("workspace:4", "them/d", "main")],
        coworkers=("workspace:3", "workspace:4"),
        repo_entry={"name": "mlops-os", "org": "Reality Defender"},
        repo_dir="repo-b",
    )
    folds = _folds(
        (a, {"workspace:1", "workspace:2"}), (b, {"workspace:3", "workspace:4"})
    )
    with (
        patch.object(cycle, "list_workspace_groups", return_value=[]),
        patch.object(cycle, "create_workspace_group", return_value=None) as create,
    ):
        cycle._reconcile_review_groups(folds, dry=False)

    assert [c.args[0] for c in create.call_args_list] == [
        "Envesya reviews (2)",
        "Reality Defender reviews (2)",
    ]


@pytest.mark.covers("folds.born-collapsed~1")
def test_reconcile_review_groups_folds_a_lone_review(tmp_path):
    # The dedicated anchor means one member is a real group (cmux only drops a
    # group whose *anchor* is its last workspace), so the queue reads the same
    # at one review as at five instead of leaving a loose row.
    ctx = _stack_ctx(
        tmp_path,
        [("workspace:1", "khivi/a", "main"), ("workspace:2", "them/b", "main")],
        coworkers=("workspace:2",),
    )
    folds = _folds((ctx, {"workspace:1", "workspace:2"}))
    with (
        patch.object(cycle, "list_workspace_groups", return_value=[]),
        patch.object(
            cycle,
            "create_workspace_group",
            return_value=_group("wg:1", "n reviews (1)", "workspace:9", []),
        ) as create,
        patch.object(cycle, "move_workspace_group_to_end") as move,
    ):
        cycle._reconcile_review_groups(folds, dry=False)

    create.assert_called_once_with(
        "n reviews (1)", ["workspace:2"], icon=REVIEW_GROUP_ICON, collapsed=True
    )
    move.assert_called_once_with("wg:1")


def test_reconcile_review_groups_shrinks_a_fold_to_one_instead_of_dissolving(tmp_path):
    # The fold lost a member: drop that ref and rename, don't ungroup — the
    # survivor keeps its header.
    ctx = _stack_ctx(
        tmp_path,
        [("workspace:1", "khivi/a", "main"), ("workspace:2", "them/b", "main")],
        coworkers=("workspace:2",),
    )
    folds = _folds((ctx, {"workspace:1", "workspace:2"}))
    folds.owned.add("workspace:8")  # the departed review, still a live workspace
    existing = _group(
        "wg:1",
        "n reviews (2)",
        "workspace:9",
        ["workspace:2", "workspace:8"],
        icon=REVIEW_GROUP_ICON,
    )
    with (
        patch.object(cycle, "list_workspace_groups", return_value=[existing]),
        patch.object(cycle, "create_workspace_group") as create,
        patch.object(cycle, "ungroup_workspaces") as ungroup,
        patch.object(cycle, "remove_from_workspace_group") as remove,
        patch.object(cycle, "rename_workspace_group") as rename,
        patch.object(cycle, "move_workspace_group_to_end"),
    ):
        cycle._reconcile_review_groups(folds, dry=False)

    create.assert_not_called()
    ungroup.assert_not_called()
    remove.assert_called_once_with("workspace:8")
    rename.assert_called_once_with("wg:1", "n reviews (1)")


def test_reconcile_review_groups_spares_a_hand_added_member(tmp_path):
    # A foreign workspace the user dropped into the fold isn't a stale review —
    # only refs cockpit owns are dropped when they leave the pile.
    ctx = _stack_ctx(
        tmp_path,
        [("workspace:1", "them/a", "main"), ("workspace:2", "them/b", "main")],
        coworkers=("workspace:1", "workspace:2"),
    )
    folds = _folds((ctx, {"workspace:1", "workspace:2"}))
    existing = _group(
        "wg:1",
        "n reviews (2)",
        "workspace:9",
        ["workspace:1", "workspace:2", "workspace:77"],
        icon=REVIEW_GROUP_ICON,
    )
    with (
        patch.object(cycle, "list_workspace_groups", return_value=[existing]),
        patch.object(cycle, "remove_from_workspace_group") as remove,
        patch.object(cycle, "move_workspace_group_to_end") as move,
    ):
        cycle._reconcile_review_groups(folds, dry=False)

    remove.assert_not_called()
    move.assert_called_once_with("wg:1")


def test_reconcile_review_groups_reaps_a_stranded_anchor_only_fold(tmp_path):
    # Every review-iconed group is cockpit's, so one matching no bucket is
    # dissolved and its throwaway header closed — no second fold beside it.
    stranded = _group(
        "wg:1", "n reviews (2)", "workspace:9", ["workspace:9"], icon=REVIEW_GROUP_ICON
    )
    with (
        patch.object(cycle, "list_workspace_groups", return_value=[stranded]),
        patch.object(cycle, "ungroup_workspaces") as ungroup,
        patch.object(cycle, "cmux_close_workspace_best_effort") as close,
    ):
        cycle._reconcile_review_groups(
            cycle.ReviewFolds(cwds={"workspace:9": fold_anchor_cwd()}), dry=False
        )

    ungroup.assert_called_once_with("wg:1")
    close.assert_called_once_with("workspace:9")


def test_reconcile_review_groups_keeps_a_fold_when_the_cycle_was_partial(tmp_path):
    # The destructive case: a repo dropped out (transient `gh` failure), so its
    # org's bucket is absent rather than empty. Dissolving on that closes the
    # fold's anchor and reshuffles the sidebar for a network blip.
    existing = _group(
        "wg:1",
        "n reviews (2)",
        "workspace:9",
        ["workspace:1", "workspace:2"],
        icon=REVIEW_GROUP_ICON,
    )
    with (
        patch.object(cycle, "list_workspace_groups", return_value=[existing]),
        patch.object(cycle, "ungroup_workspaces") as ungroup,
        patch.object(cycle, "cmux_close_workspace_best_effort") as close,
    ):
        cycle._reconcile_review_groups(cycle.ReviewFolds(partial=True), dry=False)

    ungroup.assert_not_called()
    close.assert_not_called()


@pytest.mark.covers("folds.pending-spawn~1")
@pytest.mark.parametrize("kind", ["coworker", "snoozed"])
def test_a_pile_pr_without_a_live_workspace_marks_the_cycle_partial(tmp_path, kind):
    # A daemon restart: the worktree exists but its workspace is spawned later
    # in the same pass, so the bucket reads empty and would dissolve the fold.
    ctx = _stack_ctx(
        tmp_path,
        [("workspace:1", "them/a", "main"), ("workspace:2", "khivi/b", "main")],
        coworkers=("workspace:1",) if kind == "coworker" else (),
        snoozed=("workspace:1",) if kind == "snoozed" else (),
    )
    folds = _folds((ctx, {"workspace:2"}))
    assert folds.partial is True


@pytest.mark.covers("folds.pending-spawn~1")
def test_my_unsnoozed_pr_without_a_workspace_leaves_the_cycle_complete(tmp_path):
    ctx = _stack_ctx(
        tmp_path,
        [("workspace:1", "khivi/a", "main"), ("workspace:2", "them/b", "main")],
        coworkers=("workspace:2",),
    )
    folds = _folds((ctx, {"workspace:2"}))
    assert folds.partial is False


@pytest.mark.covers("folds.anchor-title~1")
def test_reconcile_review_groups_retitles_a_stale_anchor(tmp_path):
    # The group name is already right, so the group rename is skipped; the
    # anchor still carries the name it was born with.
    ctx = _stack_ctx(
        tmp_path,
        [("workspace:1", "khivi/a", "main")],
        snoozed=("workspace:1",),
        repo_entry={"name": "Envesya"},
    )
    folds = _folds((ctx, {"workspace:1"}))
    name = "💤 (1) Envesya"
    existing = _group(
        "wg:1", name, "workspace:9", ["workspace:1"], icon=SNOOZE_GROUP_ICON
    )
    with (
        patch.object(cycle, "list_workspace_groups", return_value=[existing]),
        patch.object(cycle, "rename_workspace_group") as rename,
        patch.object(cycle, "rename_group_anchor") as retitle,
        patch.object(cycle, "move_workspace_group_to_end"),
    ):
        cycle._reconcile_review_groups(folds, dry=False)

    rename.assert_not_called()
    retitle.assert_called_once_with("workspace:9", name)


def test_reconcile_review_groups_still_dissolves_after_a_complete_cycle(tmp_path):
    # The guard is on cycle completeness, not on emptiness — a fold that really
    # has no reviews left still goes away, so the pile can't grow stale.
    existing = _group(
        "wg:1",
        "n reviews (2)",
        "workspace:9",
        ["workspace:1", "workspace:2"],
        icon=REVIEW_GROUP_ICON,
    )
    with (
        patch.object(cycle, "list_workspace_groups", return_value=[existing]),
        patch.object(cycle, "ungroup_workspaces") as ungroup,
        patch.object(cycle, "cmux_close_workspace_best_effort") as close,
    ):
        cycle._reconcile_review_groups(
            cycle.ReviewFolds(cwds={"workspace:9": fold_anchor_cwd()}), dry=False
        )

    ungroup.assert_called_once_with("wg:1")
    close.assert_called_once_with("workspace:9")


@pytest.mark.covers("folds.partial~1")
def test_reconcile_review_groups_still_reparks_a_partial_cycles_live_folds(tmp_path):
    # Suspending the dissolve must not suspend the re-park: a repo that *did*
    # report still gets its pile pushed back to the bottom of the sidebar.
    ctx = _stack_ctx(
        tmp_path,
        [("workspace:1", "them/a", "main"), ("workspace:2", "them/b", "main")],
        coworkers=("workspace:1", "workspace:2"),
    )
    folds = _folds((ctx, {"workspace:1", "workspace:2"}))
    folds.partial = True
    existing = _group(
        "wg:1",
        "n reviews (2)",
        "workspace:9",
        ["workspace:1", "workspace:2"],
        icon=REVIEW_GROUP_ICON,
    )
    with (
        patch.object(cycle, "list_workspace_groups", return_value=[existing]),
        patch.object(cycle, "move_workspace_group_to_end") as move,
        patch.object(cycle, "ungroup_workspaces") as ungroup,
    ):
        cycle._reconcile_review_groups(folds, dry=False)

    move.assert_called_once_with("wg:1")
    ungroup.assert_not_called()


def test_reconcile_review_groups_dry_noops(tmp_path):
    with patch.object(cycle, "list_workspace_groups") as lst:
        cycle._reconcile_review_groups(
            cycle.ReviewFolds(buckets={"n": ["workspace:1", "workspace:2"]}), dry=True
        )

    lst.assert_not_called()


def test_reconcile_sidebar_groups_leaves_a_stacked_coworker_pr_in_its_stack(tmp_path):
    # A coworker's stack folds as a stack — a workspace lives in one group only,
    # and the chain says more than "someone else's".
    ctx = _stack_ctx(
        tmp_path,
        [("workspace:1", "them/a", "main"), ("workspace:2", "them/b", "them/a")],
        coworkers=("workspace:1", "workspace:2"),
    )
    folds = cycle.ReviewFolds()
    with (
        patch.object(cycle, "list_workspace_groups", return_value=[]),
        patch.object(cycle, "create_workspace_group", return_value=None) as create,
    ):
        cycle._reconcile_sidebar_groups(ctx, {"workspace:1", "workspace:2"}, folds)

    tip_label = ctx.tracked["workspace:2"][1].label
    create.assert_called_once_with(
        f"{tip_label} (2)", ["workspace:2", "workspace:1"], icon=STACK_GROUP_ICON
    )
    assert folds.buckets == {"n": []}  # a workspace lives in exactly one group


@pytest.mark.covers("folds.born-collapsed~1")
def test_reconcile_review_groups_reparks_an_existing_fold(tmp_path):
    ctx = _stack_ctx(
        tmp_path,
        [("workspace:1", "them/a", "main"), ("workspace:2", "them/b", "main")],
        coworkers=("workspace:1", "workspace:2"),
    )
    folds = _folds((ctx, {"workspace:1", "workspace:2"}))
    existing = _group(
        "wg:1",
        "n reviews (2)",
        "workspace:9",
        ["workspace:1", "workspace:2"],
        icon=REVIEW_GROUP_ICON,
    )
    with (
        patch.object(cycle, "list_workspace_groups", return_value=[existing]),
        patch.object(cycle, "create_workspace_group") as create,
        patch.object(cycle, "move_workspace_group_to_end") as move,
        patch.object(cycle, "ungroup_workspaces") as ungroup,
    ):
        cycle._reconcile_review_groups(folds, dry=False)

    create.assert_not_called()
    ungroup.assert_not_called()
    move.assert_called_once_with("wg:1")


# ── snoozed fold + event-expiring snooze ─────────────────────────────────────


def test_reconcile_sidebar_groups_collects_snoozed_into_its_own_bucket(tmp_path):
    ctx = _stack_ctx(
        tmp_path,
        [
            ("workspace:1", "khivi/a", "main"),
            ("workspace:2", "khivi/b", "main"),
            ("workspace:3", "khivi/c", "main"),
        ],
        snoozed=("workspace:2", "workspace:3"),
        repo_entry={"name": "Cockpit"},
    )
    folds = _folds((ctx, {"workspace:1", "workspace:2", "workspace:3"}))
    assert folds.snoozed == {"Cockpit": ["workspace:2", "workspace:3"]}
    # My own un-snoozed PR is in neither pile.
    assert folds.buckets == {"Cockpit": []}


def test_snoozed_coworker_leaves_the_reviews_bucket(tmp_path):
    # A coworker PR I've already read belongs in the waiting pile, not the
    # to-read queue — a workspace can live in exactly one group.
    ctx = _stack_ctx(
        tmp_path,
        [
            ("workspace:1", "them/a", "main"),
            ("workspace:2", "them/b", "main"),
            ("workspace:3", "them/c", "main"),
        ],
        coworkers=("workspace:1", "workspace:2", "workspace:3"),
        snoozed=("workspace:2", "workspace:3"),
        repo_entry={"name": "Cockpit"},
    )
    folds = _folds((ctx, {"workspace:1", "workspace:2", "workspace:3"}))
    assert folds.snoozed == {"Cockpit": ["workspace:2", "workspace:3"]}
    assert folds.buckets == {"Cockpit": ["workspace:1"]}


def _snoozed_stack(tmp_path, snoozed, folds=None):
    """Reconcile a two-PR stack, returning (folds, created_names, dissolved).

    `workspace:2` is the tip — `khivi/b` is stacked on `khivi/a` — and the chain
    already has a group, so a diverted chain shows up as a dissolve.
    """
    ctx = _stack_ctx(
        tmp_path,
        [("workspace:1", "khivi/a", "main"), ("workspace:2", "khivi/b", "khivi/a")],
        snoozed=snoozed,
        repo_entry={"name": "Cockpit"},
    )
    group = _group(
        "wg:stack", "b (2)", "workspace:9", ["workspace:2", "workspace:1"], icon=""
    )
    dissolved: list[str] = []
    with (
        patch.object(cycle, "list_workspace_groups", return_value=[group]),
        patch.object(cycle, "create_workspace_group", return_value=None) as create,
        patch.object(cycle, "ungroup_workspaces", side_effect=dissolved.append),
        patch.object(cycle, "cmux_close_workspace_best_effort"),
    ):
        cycle._reconcile_sidebar_groups(
            ctx, {"workspace:1", "workspace:2"}, folds if folds else cycle.ReviewFolds()
        )
    return create, dissolved


@pytest.mark.covers("stacks.snoozed~1")
def test_a_stack_with_a_snoozed_tip_joins_the_snoozed_pile_whole(tmp_path):
    # A workspace lives in exactly one group, so the chain gives up its own to
    # fold away inside `<repo> snoozed (N)` — where the table already files it
    # (`_split_snoozed` swallows a snoozed chain whole). Tip first, contiguous,
    # so the pile reads in the order the table renders.
    ctx = _stack_ctx(
        tmp_path,
        [
            ("workspace:1", "khivi/a", "main"),
            ("workspace:2", "khivi/b", "khivi/a"),
            ("workspace:3", "khivi/c", "main"),
        ],
        snoozed=("workspace:2", "workspace:3"),
        repo_entry={"name": "Cockpit"},
    )
    folds = _folds((ctx, {"workspace:1", "workspace:2", "workspace:3"}))
    assert folds.snoozed == {
        "Cockpit": ["workspace:2", "workspace:1", "workspace:3"],
    }


@pytest.mark.covers("stacks.snoozed~1")
def test_a_diverted_chain_gives_up_its_stack_group(tmp_path):
    # The other half: leaving the stack group in place would show the chain
    # twice — once as its own sidebar row, once inside the snoozed fold.
    create, dissolved = _snoozed_stack(tmp_path, snoozed=("workspace:2",))
    create.assert_not_called()
    assert dissolved == ["wg:stack"]


def test_a_snooze_below_the_tip_keeps_the_stack_intact(tmp_path):
    # Same tip rule the TUI bands rows by: one snoozed dependency must not bury
    # the active chain stacked on top of it, and pulling that member into the
    # pile alone would split the fold that makes the chain readable.
    ctx = _stack_ctx(
        tmp_path,
        [("workspace:1", "khivi/a", "main"), ("workspace:2", "khivi/b", "khivi/a")],
        snoozed=("workspace:1",),
        repo_entry={"name": "Cockpit"},
    )
    folds = _folds((ctx, {"workspace:1", "workspace:2"}))
    assert folds.snoozed == {"Cockpit": []}


def test_a_live_stack_keeps_its_group(tmp_path):
    create, dissolved = _snoozed_stack(tmp_path, snoozed=())
    create.assert_not_called()  # matched the existing group
    assert dissolved == []


def test_a_repo_scoped_kick_leaves_a_snoozed_chain_grouped(tmp_path):
    # `only_repo` passes no accumulator and runs no cross-repo pass, so there is
    # no pile to divert into: dissolving here would strand the members as loose
    # rows until the next full cycle folded them.
    ctx = _stack_ctx(
        tmp_path,
        [("workspace:1", "khivi/a", "main"), ("workspace:2", "khivi/b", "khivi/a")],
        snoozed=("workspace:2",),
        repo_entry={"name": "Cockpit"},
    )
    group = _group(
        "wg:stack", "b (2)", "workspace:9", ["workspace:2", "workspace:1"], icon=""
    )
    with (
        patch.object(cycle, "list_workspace_groups", return_value=[group]),
        patch.object(cycle, "ungroup_workspaces") as ungroup,
    ):
        cycle._reconcile_sidebar_groups(ctx, {"workspace:1", "workspace:2"})

    ungroup.assert_not_called()


def test_reconcile_review_groups_folds_snoozed_below_reviews(tmp_path):
    # Within one org the reviews fold must be moved before its snoozed fold,
    # since each `--to-index 9999` lands below everything moved earlier.
    ctx = _stack_ctx(
        tmp_path,
        [
            ("workspace:1", "them/a", "main"),
            ("workspace:2", "them/b", "main"),
            ("workspace:3", "khivi/c", "main"),
            ("workspace:4", "khivi/d", "main"),
        ],
        coworkers=("workspace:1", "workspace:2"),
        snoozed=("workspace:3", "workspace:4"),
        repo_entry={"name": "Cockpit"},
    )
    folds = _folds((ctx, {f"workspace:{i}" for i in range(1, 5)}))
    made = iter(
        [
            _group("wg:reviews", "Cockpit reviews (2)", "workspace:9", []),
            _group("wg:snoozed", "💤 (2) Cockpit", "workspace:8", []),
        ]
    )
    moved: list[str] = []
    with (
        patch.object(cycle, "list_workspace_groups", return_value=[]),
        patch.object(
            cycle, "create_workspace_group", side_effect=lambda *a, **k: next(made)
        ) as create,
        patch.object(cycle, "move_workspace_group_to_end", side_effect=moved.append),
    ):
        cycle._reconcile_review_groups(folds, dry=False)

    assert [c.args[0] for c in create.call_args_list] == [
        "Cockpit reviews (2)",
        "💤 (2) Cockpit",
    ]
    assert [c.kwargs["icon"] for c in create.call_args_list] == [
        REVIEW_GROUP_ICON,
        SNOOZE_GROUP_ICON,
    ]
    assert moved == ["wg:reviews", "wg:snoozed"]


@pytest.mark.covers("folds.order~2")
def test_reconcile_review_groups_groups_trailing_folds_by_org(tmp_path):
    # Two orgs, each with a review and a snooze: the sidebar must read
    # reviews A, snoozed A, reviews B, snoozed B — not both reviews first.
    def _ctx(org, repo, base):
        return _stack_ctx(
            tmp_path,
            [
                (f"workspace:{base}", "them/a", "main"),
                (f"workspace:{base + 1}", "khivi/b", "main"),
            ],
            coworkers=(f"workspace:{base}",),
            snoozed=(f"workspace:{base + 1}",),
            repo_entry={"name": repo, "org": org},
            repo_dir=repo,
        )

    folds = _folds(
        (_ctx("beta", "b-repo", 1), {"workspace:1", "workspace:2"}),
        (_ctx("alpha", "a-repo", 3), {"workspace:3", "workspace:4"}),
    )
    moved: list[str] = []
    with (
        patch.object(cycle, "list_workspace_groups", return_value=[]),
        patch.object(
            cycle,
            "create_workspace_group",
            side_effect=lambda name, *a, **k: _group(name, name, "workspace:99", []),
        ),
        patch.object(cycle, "move_workspace_group_to_end", side_effect=moved.append),
    ):
        cycle._reconcile_review_groups(folds, dry=False)

    assert moved == [
        "alpha reviews (1)",
        "💤 (1) a-repo",
        "beta reviews (1)",
        "💤 (1) b-repo",
    ]


def test_a_snoozed_chain_folds_with_the_rest_of_the_pile(tmp_path):
    # End to end across both passes: the chain's members are ordinary snoozed
    # refs by the time the cross-repo pass runs, so they land in the one
    # `<repo> snoozed (N)` fold with the loose snooze rather than beside it.
    ctx = _stack_ctx(
        tmp_path,
        [
            ("workspace:1", "khivi/a", "main"),
            ("workspace:2", "khivi/b", "khivi/a"),
            ("workspace:3", "them/c", "main"),
            ("workspace:4", "khivi/d", "main"),
        ],
        coworkers=("workspace:3",),
        snoozed=("workspace:2", "workspace:4"),
        repo_entry={"name": "Cockpit"},
    )
    refs = {"workspace:1", "workspace:2", "workspace:3", "workspace:4"}
    folds = cycle.ReviewFolds()
    group = _group(
        "wg:stack", "b (2)", "workspace:9", ["workspace:2", "workspace:1"], icon=""
    )
    with (
        patch.object(cycle, "list_workspace_groups", return_value=[group]),
        patch.object(cycle, "ungroup_workspaces"),
        patch.object(cycle, "cmux_close_workspace_best_effort"),
    ):
        cycle._reconcile_sidebar_groups(ctx, refs, folds)

    assert folds.snoozed == {"Cockpit": ["workspace:2", "workspace:1", "workspace:4"]}
    made = iter(
        [
            _group("wg:reviews", "Cockpit reviews (1)", "workspace:8", []),
            _group("wg:snoozed", "💤 (3) Cockpit", "workspace:7", []),
        ]
    )
    moved: list[str] = []
    with (
        patch.object(cycle, "list_workspace_groups", return_value=[]),
        patch.object(
            cycle, "create_workspace_group", side_effect=lambda *a, **k: next(made)
        ) as create,
        patch.object(cycle, "move_workspace_group_to_end", side_effect=moved.append),
    ):
        cycle._reconcile_review_groups(folds, dry=False)

    assert [c.args[0] for c in create.call_args_list] == [
        "Cockpit reviews (1)",
        "💤 (3) Cockpit",
    ]
    assert create.call_args_list[1].args[1] == [
        "workspace:2",
        "workspace:1",
        "workspace:4",
    ]
    assert moved == ["wg:reviews", "wg:snoozed"]


@pytest.mark.covers("folds.born-collapsed~1")
def test_reconcile_review_groups_folds_a_lone_snooze(tmp_path):
    # Like a lone review: the dedicated anchor makes a one-member fold real.
    ctx = _stack_ctx(
        tmp_path,
        [("workspace:1", "khivi/a", "main"), ("workspace:2", "khivi/b", "main")],
        snoozed=("workspace:2",),
        repo_entry={"name": "Cockpit"},
    )
    folds = _folds((ctx, {"workspace:1", "workspace:2"}))
    with (
        patch.object(cycle, "list_workspace_groups", return_value=[]),
        patch.object(
            cycle,
            "create_workspace_group",
            return_value=_group("wg:1", "💤 (1) Cockpit", "workspace:9", []),
        ) as create,
        patch.object(cycle, "move_workspace_group_to_end") as move,
    ):
        cycle._reconcile_review_groups(folds, dry=False)

    create.assert_called_once_with(
        "💤 (1) Cockpit", ["workspace:2"], icon=SNOOZE_GROUP_ICON, collapsed=True
    )
    move.assert_called_once_with("wg:1")


def test_per_repo_pass_leaves_a_snoozed_fold_alone(tmp_path):
    # The stack pass owns stacks only. A snooze-iconed group matches no stack,
    # so leaving it in `all_groups` would dissolve the fold every cycle.
    ctx = _stack_ctx(
        tmp_path,
        [("workspace:1", "khivi/a", "main"), ("workspace:2", "khivi/b", "main")],
        snoozed=("workspace:1", "workspace:2"),
    )
    existing = _group(
        "wg:1",
        "💤 (2) n",
        "workspace:9",
        ["workspace:1", "workspace:2"],
        icon=SNOOZE_GROUP_ICON,
    )
    with (
        patch.object(cycle, "list_workspace_groups", return_value=[existing]),
        patch.object(cycle, "create_workspace_group") as create,
        patch.object(cycle, "ungroup_workspaces") as ungroup,
    ):
        cycle._reconcile_sidebar_groups(
            ctx, {"workspace:1", "workspace:2"}, cycle.ReviewFolds()
        )

    create.assert_not_called()
    ungroup.assert_not_called()


def _snooze_pr(**kw) -> PR:
    return _stack_pr(7, "khivi/a", "main", **kw)


def test_resolve_prefs_keeps_a_snooze_with_unchanged_activity(tmp_path):
    pr = _snooze_pr()
    pref = NudgePref(snoozed=True, wake_on=cycle.wake_signature(0, ""))
    with (
        patch.object(cycle, "_load_nudge_pref", return_value=pref),
        patch.object(cycle, "save_pref") as save,
    ):
        prefs = cycle._resolve_prefs("acme", [pr])
    assert prefs[7].snoozed is True
    save.assert_not_called()


def test_resolve_prefs_wakes_a_snooze_on_a_new_comment(tmp_path):
    pr = _snooze_pr()
    pr.total_from_others = 3
    pref = NudgePref(snoozed=True, wake_on=cycle.wake_signature(0, ""))
    with (
        patch.object(cycle, "_load_nudge_pref", return_value=pref),
        patch.object(cycle, "save_pref") as save,
    ):
        prefs = cycle._resolve_prefs("acme", [pr])
    assert prefs[7].snoozed is False
    assert prefs[7].wake_on == ""
    save.assert_called_once()


def test_resolve_prefs_wakes_a_snooze_on_approval(tmp_path):
    pr = _snooze_pr()
    pr.review_decision = "APPROVED"
    pref = NudgePref(snoozed=True, wake_on=cycle.wake_signature(0, ""))
    with (
        patch.object(cycle, "_load_nudge_pref", return_value=pref),
        patch.object(cycle, "save_pref"),
    ):
        prefs = cycle._resolve_prefs("acme", [pr])
    assert prefs[7].snoozed is False


def test_resolve_prefs_wakes_a_snooze_when_new_work_appears(tmp_path):
    # CI went red after the snooze was set — that's my turn again, so the snooze
    # ends even though nobody commented.
    pr = _snooze_pr()
    pr.ci = "failed:2"
    assert pr.nudge_issue == "ci"
    pref = NudgePref(snoozed=True, wake_on=cycle.wake_signature(0, ""), wake_nudge="")
    with (
        patch.object(cycle, "_load_nudge_pref", return_value=pref),
        patch.object(cycle, "save_pref") as save,
    ):
        prefs = cycle._resolve_prefs("acme", [pr])
    assert prefs[7].snoozed is False
    assert prefs[7].wake_nudge == ""
    save.assert_called_once()


def test_resolve_prefs_keeps_a_snooze_when_the_cached_issue_is_already_cleared(
    tmp_path,
):
    # The cache still holds a CI failure a rerun cleared (a rerun leaves
    # `updatedAt` alone), and the snooze baseline was read live as "".
    pr = _snooze_pr()
    pr.ci = "failed:2"
    pref = NudgePref(snoozed=True, wake_on=cycle.wake_signature(0, ""), wake_nudge="")
    with (
        patch.object(cycle, "_load_nudge_pref", return_value=pref),
        patch.object(cycle, "save_pref") as save,
        patch.object(cycle, "fetch_wake_snapshot", return_value={"nudge": ""}),
    ):
        prefs = cycle._resolve_prefs("acme", [pr], tmp_path)
    assert prefs[7].snoozed is True
    save.assert_not_called()


def test_resolve_prefs_keeps_a_snooze_set_on_top_of_an_existing_issue(tmp_path):
    # Snoozing a PR that is *already* failing means "I know" — waking on the very
    # issue the snooze was set over would make `z` a no-op on exactly the rows
    # most likely to be snoozed.
    pr = _snooze_pr()
    pr.ci = "failed:2"
    pref = NudgePref(snoozed=True, wake_on=cycle.wake_signature(0, ""), wake_nudge="ci")
    with (
        patch.object(cycle, "_load_nudge_pref", return_value=pref),
        patch.object(cycle, "save_pref") as save,
    ):
        prefs = cycle._resolve_prefs("acme", [pr])
    assert prefs[7].snoozed is True
    save.assert_not_called()


def test_resolve_prefs_keeps_a_snooze_when_the_issue_resolves(tmp_path):
    # The asymmetry: an issue *going away* leaves nothing to come back to, so a
    # green CI run must not wake me.
    pr = _snooze_pr()  # ci="passed" → nudge_issue == ""
    assert pr.nudge_issue == ""
    pref = NudgePref(snoozed=True, wake_on=cycle.wake_signature(0, ""), wake_nudge="ci")
    with (
        patch.object(cycle, "_load_nudge_pref", return_value=pref),
        patch.object(cycle, "save_pref") as save,
    ):
        prefs = cycle._resolve_prefs("acme", [pr])
    assert prefs[7].snoozed is True
    save.assert_not_called()


def test_resolve_prefs_wakes_a_review_snooze_when_the_author_pushes(tmp_path):
    # The one event a review snooze waits on that nothing else reports: new
    # commits open no review thread and move no `reviewDecision`, and a
    # coworker's PR has no `nudge_issue` at all.
    pr = _snooze_pr(mine=False)
    pr.head_oid = "beef"
    pref = NudgePref(
        snoozed=True, wake_on=cycle.wake_signature(0, ""), wake_head="cafe"
    )
    with (
        patch.object(cycle, "_load_nudge_pref", return_value=pref),
        patch.object(cycle, "save_pref") as save,
    ):
        prefs = cycle._resolve_prefs("acme", [pr])
    assert prefs[7].snoozed is False
    assert prefs[7].wake_head == ""
    save.assert_called_once()


def test_resolve_prefs_keeps_a_review_snooze_when_the_head_is_unchanged(tmp_path):
    pr = _snooze_pr(mine=False)
    pr.head_oid = "cafe"
    pref = NudgePref(
        snoozed=True, wake_on=cycle.wake_signature(0, ""), wake_head="cafe"
    )
    with (
        patch.object(cycle, "_load_nudge_pref", return_value=pref),
        patch.object(cycle, "save_pref") as save,
    ):
        prefs = cycle._resolve_prefs("acme", [pr])
    assert prefs[7].snoozed is True
    save.assert_not_called()


def test_resolve_prefs_keeps_my_own_snooze_when_i_push(tmp_path):
    # `total_from_others`' rule in the other dimension — my own work is not
    # someone else's turn arriving.
    pr = _snooze_pr(mine=True)
    pr.head_oid = "beef"
    pref = NudgePref(
        snoozed=True, wake_on=cycle.wake_signature(0, ""), wake_head="cafe"
    )
    with (
        patch.object(cycle, "_load_nudge_pref", return_value=pref),
        patch.object(cycle, "save_pref") as save,
    ):
        prefs = cycle._resolve_prefs("acme", [pr])
    assert prefs[7].snoozed is True
    save.assert_not_called()


def test_resolve_prefs_keeps_a_review_snooze_with_no_head_snapshot(tmp_path):
    # A pref written before `wake_head` existed has no baseline, so it must not
    # read as "the head changed" and wake every standing snooze at once.
    pr = _snooze_pr(mine=False)
    pr.head_oid = "beef"
    pref = NudgePref(snoozed=True, wake_on=cycle.wake_signature(0, ""), wake_head="")
    with (
        patch.object(cycle, "_load_nudge_pref", return_value=pref),
        patch.object(cycle, "save_pref") as save,
    ):
        prefs = cycle._resolve_prefs("acme", [pr])
    assert prefs[7].snoozed is True
    save.assert_not_called()


def test_resolve_prefs_keeps_a_review_snooze_when_the_live_head_is_unknown(tmp_path):
    pr = _snooze_pr(mine=False)
    pr.head_oid = None
    pref = NudgePref(
        snoozed=True, wake_on=cycle.wake_signature(0, ""), wake_head="cafe"
    )
    with (
        patch.object(cycle, "_load_nudge_pref", return_value=pref),
        patch.object(cycle, "save_pref") as save,
    ):
        prefs = cycle._resolve_prefs("acme", [pr])
    assert prefs[7].snoozed is True
    save.assert_not_called()


def test_resolve_prefs_wakes_the_whole_stack_when_one_member_wakes(tmp_path):
    # Both fold surfaces band a chain by its *tip*, so a member that wakes on
    # its own moves nothing: its row stays inside the shut fold and the comment
    # that woke it goes unseen. The chain is one unit of attention, so it wakes
    # as one.
    root = _stack_pr(1, "khivi/root", "main")
    tip = _stack_pr(2, "khivi/tip", "khivi/root")
    root.total_from_others = 3  # someone commented on the bottom of the stack
    prefs = {
        1: NudgePref(snoozed=True, wake_on=cycle.wake_signature(0, "")),
        2: NudgePref(snoozed=True, wake_on=cycle.wake_signature(0, "")),
    }
    with (
        patch.object(
            cycle, "_load_nudge_pref", side_effect=lambda key: prefs[int(key[-1])]
        ),
        patch.object(cycle, "save_pref") as save,
    ):
        got = cycle._resolve_prefs("acme", [root, tip])
    assert got[1].snoozed is False
    assert got[2].snoozed is False  # the tip, which nothing happened to
    assert got[2].wake_on == ""
    assert {call.args[0] for call in save.call_args_list} == {"acme__1", "acme__2"}


def test_resolve_prefs_leaves_an_untouched_stack_snoozed(tmp_path):
    # The propagation fires on a wake, never on the chain existing.
    root = _stack_pr(1, "khivi/root", "main")
    tip = _stack_pr(2, "khivi/tip", "khivi/root")
    prefs = {
        1: NudgePref(snoozed=True, wake_on=cycle.wake_signature(0, "")),
        2: NudgePref(snoozed=True, wake_on=cycle.wake_signature(0, "")),
    }
    with (
        patch.object(
            cycle, "_load_nudge_pref", side_effect=lambda key: prefs[int(key[-1])]
        ),
        patch.object(cycle, "save_pref") as save,
    ):
        got = cycle._resolve_prefs("acme", [root, tip])
    assert got[1].snoozed is True
    assert got[2].snoozed is True
    save.assert_not_called()


def test_resolve_prefs_wakes_no_further_than_the_chain(tmp_path):
    # An unrelated PR's snooze is not collateral — the propagation walks
    # `find_stacks`, not the repo.
    root = _stack_pr(1, "khivi/root", "main")
    tip = _stack_pr(2, "khivi/tip", "khivi/root")
    other = _stack_pr(3, "khivi/other", "main")
    root.total_from_others = 3
    prefs = {
        1: NudgePref(snoozed=True, wake_on=cycle.wake_signature(0, "")),
        2: NudgePref(snoozed=True, wake_on=cycle.wake_signature(0, "")),
        3: NudgePref(snoozed=True, wake_on=cycle.wake_signature(0, "")),
    }
    with (
        patch.object(
            cycle, "_load_nudge_pref", side_effect=lambda key: prefs[int(key[-1])]
        ),
        patch.object(cycle, "save_pref"),
    ):
        got = cycle._resolve_prefs("acme", [root, tip, other])
    assert got[3].snoozed is True


def test_resolve_prefs_leaves_a_mute_alone(tmp_path):
    # A mute is indefinite — review activity must not clear it.
    pr = _snooze_pr()
    pr.total_from_others = 9
    pref = NudgePref(muted=True)
    with (
        patch.object(cycle, "_load_nudge_pref", return_value=pref),
        patch.object(cycle, "save_pref") as save,
    ):
        prefs = cycle._resolve_prefs("acme", [pr])
    assert prefs[7].muted is True
    save.assert_not_called()


def test_resolve_prefs_reads_and_writes_the_repo_scoped_key(tmp_path):
    # Two repos each have a PR #7. Keyed by number alone they shared one file,
    # so each repo's cycle compared the *other* repo's `wake_on` against its own
    # PR, disagreed, and woke a snooze the user had just set — every tick.
    pr = _snooze_pr()
    pr.total_from_others = 3
    pref = NudgePref(snoozed=True, wake_on=cycle.wake_signature(0, ""))
    with (
        patch.object(cycle, "_load_nudge_pref", return_value=pref) as load,
        patch.object(cycle, "save_pref") as save,
    ):
        cycle._resolve_prefs("beta", [pr])
    assert load.call_args.args[0] == "beta__7"
    assert save.call_args.args[0] == "beta__7"


# ── per-org ticket credentials: cache isolation + spawn env hygiene ──────────


@pytest.mark.covers("tickets.identity-cache-secret~1")
def test_cached_viewer_id_isolates_two_orgs_credentials(tmp_path):
    """org B must not read org A's cached viewer id — that id can never match
    org B's assignees, so every one of its tickets would be silently skipped."""
    ctx = _stub_repo_cycle(tmp_path)
    viewers = {"key-a": "user-a", "key-b": "user-b"}
    with (
        patch.object(
            cycle, "fetch_viewer_id", side_effect=lambda *, api_key: viewers[api_key]
        ) as fetch,
        patch.object(cycle.time, "time", return_value=1000.0),
    ):
        assert cycle._cached_viewer_id(ctx, "key-a") == "user-a"
        assert cycle._cached_viewer_id(ctx, "key-b") == "user-b"
        # Both stay cached independently, within one TTL.
        assert cycle._cached_viewer_id(ctx, "key-a") == "user-a"
        assert cycle._cached_viewer_id(ctx, "key-b") == "user-b"
    assert fetch.call_count == 2
    # Two distinct slots, and neither holds the raw secret.
    slots = [k for k in ctx.pill_state if k.startswith("linear-viewer:")]
    assert len(slots) == 2
    assert not any("key-a" in k or "key-b" in k for k in ctx.pill_state)


def test_cached_jira_viewer_isolates_two_sites(tmp_path):
    ctx = _stub_repo_cycle(tmp_path)
    with (
        patch.object(
            cycle,
            "jira_fetch_myself",
            side_effect=lambda *, site_url, email, token: token,
        ) as fetch,
        patch.object(cycle.time, "time", return_value=1000.0),
    ):
        assert (
            cycle._cached_jira_viewer(ctx, "https://a.net", "a@x", "tok-a") == "tok-a"
        )
        assert (
            cycle._cached_jira_viewer(ctx, "https://b.net", "b@x", "tok-b") == "tok-b"
        )
        assert (
            cycle._cached_jira_viewer(ctx, "https://a.net", "a@x", "tok-a") == "tok-a"
        )
    assert fetch.call_count == 2
    assert len([k for k in ctx.pill_state if k.startswith("jira-viewer:")]) == 2
    assert not any("tok-a" in k or "tok-b" in k for k in ctx.pill_state)


def test_cached_trello_viewer_isolates_two_accounts(tmp_path):
    ctx = _stub_repo_cycle(tmp_path)
    with (
        patch.object(
            cycle,
            "trello_fetch_myself",
            side_effect=lambda *, key, token: f"{key}:{token}",
        ) as fetch,
        patch.object(cycle.time, "time", return_value=1000.0),
    ):
        assert cycle._cached_trello_viewer(ctx, "k-a", "t-a") == "k-a:t-a"
        assert cycle._cached_trello_viewer(ctx, "k-b", "t-b") == "k-b:t-b"
        assert cycle._cached_trello_viewer(ctx, "k-a", "t-a") == "k-a:t-a"
    assert fetch.call_count == 2
    assert len([k for k in ctx.pill_state if k.startswith("trello-viewer:")]) == 2
    assert not any("t-a" in k or "t-b" in k for k in ctx.pill_state)


def test_transition_uses_the_repos_own_linear_key(tmp_path, monkeypatch):
    """The whole point of the indirection: an org-scoped `api_key_env` is what
    authenticates, not the process-wide default."""
    monkeypatch.delenv("LINEAR_API_KEY", raising=False)
    monkeypatch.setenv("LIN_ACME", "acme-secret")
    ctx = _transition_ctx(
        tmp_path,
        repo_entry={
            "tickets": {
                "provider": "linear",
                "keys": ["PE"],
                "token_env": "LIN_ACME",
            },
        },
    )
    with (
        _enter_all(_transition_patches()),
        patch.object(cycle, "update_ticket_state", return_value=True) as upd,
    ):
        cycle._transition_merged_tickets(ctx)
    upd.assert_called_once_with("issue-uuid", "s-done", api_key="acme-secret")


def test_transition_noop_when_the_orgs_named_key_is_unset(tmp_path, monkeypatch):
    # The default var being set must not rescue a repo pointing elsewhere.
    monkeypatch.setenv("LINEAR_API_KEY", "default-secret")
    monkeypatch.delenv("LIN_ACME", raising=False)
    ctx = _transition_ctx(
        tmp_path,
        repo_entry={
            "tickets": {
                "provider": "linear",
                "keys": ["PE"],
                "token_env": "LIN_ACME",
            },
        },
    )
    with (
        _enter_all(_transition_patches()),
        patch.object(cycle, "update_ticket_state") as upd,
    ):
        cycle._transition_merged_tickets(ctx)
    upd.assert_not_called()


@pytest.mark.covers("tickets.spawn-env-strip~1")
def test_bg_spawn_pr_strips_ticket_credentials_from_the_child_env(
    tmp_path, monkeypatch
):
    """A spawned session reads trackers through its MCP connectors — it must not
    inherit the daemon's REST credentials (a `review_prs` session runs over a
    coworker's untrusted PR content)."""
    monkeypatch.setattr(cycle, "_SPAWN_LOG", tmp_path / "spawn.log")
    for name in (
        "LINEAR_API_KEY",
        "JIRA_API_TOKEN",
        "TRELLO_API_KEY",
        "TRELLO_API_TOKEN",
        "LIN_ACME",
        "JIRA_GLOBEX",
        "TRELLO_K_ORG",
        "TRELLO_T_ORG",
    ):
        monkeypatch.setenv(name, "s3cret")
    monkeypatch.setenv("COCKPIT_HOME", str(tmp_path))
    monkeypatch.setenv("CMUX_WORKSPACE_ID", "workspace:1")
    ctx = _spawn_ctx(tmp_path)
    ctx.cfg = {
        "repos": [
            {
                "name": "n",
                "path": str(tmp_path),
                "tickets": {"provider": "linear", "token_env": "LIN_ACME"},
            },
            {
                "name": "j",
                "path": "/j",
                "tickets": {"provider": "jira", "token_env": "JIRA_GLOBEX"},
            },
        ],
        "orgs": {
            "acme": {
                "tickets": {
                    "provider": "trello",
                    "key_env": "TRELLO_K_ORG",
                    "token_env": "TRELLO_T_ORG",
                }
            }
        },
    }
    with (
        patch.object(cycle.subprocess, "Popen") as popen,
        patch.object(cycle.time, "monotonic", return_value=1.0),
    ):
        cycle._bg_spawn_pr(ctx, "n", 9, "coworker/x", review=True)
    child_env = popen.call_args.kwargs["env"]
    # Every configured credential name — org-scoped ones included — is gone.
    for name in (
        "LINEAR_API_KEY",
        "JIRA_API_TOKEN",
        "TRELLO_API_KEY",
        "TRELLO_API_TOKEN",
        "LIN_ACME",
        "JIRA_GLOBEX",
        "TRELLO_K_ORG",
        "TRELLO_T_ORG",
    ):
        assert name not in child_env
    assert "s3cret" not in child_env.values()
    # …and nothing else is disturbed — the child is a full `cockpit new`.
    assert child_env["COCKPIT_HOME"] == str(tmp_path)
    assert child_env["CMUX_WORKSPACE_ID"] == "workspace:1"
    assert child_env.get("PATH") == os.environ.get("PATH")


# --- trailing-fold restore: the fast tick's replay of the slow pass -----------
#
# The gap being closed: only `_reconcile_review_groups` can build a trailing
# fold, and it runs once at the end of a full cycle. A fold lost mid-interval
# therefore leaves the sidebar flat for up to `slow_poll_interval_seconds`.


def _record(icon, bucket, name, refs):
    return {cycle._fold_record_key(icon, bucket): {"name": name, "refs": list(refs)}}


def test_the_slow_pass_records_a_fold_it_created(tmp_path):
    ctx = _stack_ctx(
        tmp_path,
        [("workspace:1", "khivi/a", "main"), ("workspace:2", "them/b", "main")],
        coworkers=("workspace:2",),
        repo_entry={"name": "Cockpit"},
    )
    folds = _folds((ctx, {"workspace:1", "workspace:2"}))
    pill_state: dict = {}
    with (
        patch.object(cycle, "list_workspace_groups", return_value=[]),
        patch.object(
            cycle,
            "create_workspace_group",
            return_value=_group("wg:1", "Cockpit reviews (1)", "workspace:9", []),
        ),
        patch.object(cycle, "move_workspace_group_to_end"),
    ):
        cycle._reconcile_review_groups(folds, dry=False, pill_state=pill_state)

    assert pill_state == _record(
        REVIEW_GROUP_ICON, "Cockpit", "Cockpit reviews (1)", ["workspace:2"]
    )


def test_the_slow_pass_records_a_fold_it_matched_in_place(tmp_path):
    # A fold that already existed is just as losable as one built this cycle, so
    # the match path records too — not only the create path.
    ctx = _stack_ctx(
        tmp_path,
        [("workspace:1", "khivi/a", "main"), ("workspace:2", "them/b", "main")],
        coworkers=("workspace:2",),
        repo_entry={"name": "Cockpit"},
    )
    folds = _folds((ctx, {"workspace:1", "workspace:2"}))
    existing = _group(
        "wg:1", "Cockpit reviews (1)", "workspace:9", ["workspace:2"], REVIEW_GROUP_ICON
    )
    pill_state: dict = {}
    with (
        patch.object(cycle, "list_workspace_groups", return_value=[existing]),
        patch.object(cycle, "create_workspace_group") as create,
        patch.object(cycle, "move_workspace_group_to_end"),
    ):
        cycle._reconcile_review_groups(folds, dry=False, pill_state=pill_state)

    create.assert_not_called()
    assert pill_state == _record(
        REVIEW_GROUP_ICON, "Cockpit", "Cockpit reviews (1)", ["workspace:2"]
    )


def test_a_dissolved_fold_drops_its_record(tmp_path):
    # Retiring the record is what stops the fast tick rebuilding a pile this
    # cycle decided is genuinely gone.
    existing = _group(
        "wg:1", "n reviews (1)", "workspace:9", ["workspace:1"], REVIEW_GROUP_ICON
    )
    pill_state = dict(_record(REVIEW_GROUP_ICON, "n", "n reviews (1)", ["workspace:1"]))
    with (
        patch.object(cycle, "list_workspace_groups", return_value=[existing]),
        patch.object(cycle, "ungroup_workspaces"),
        patch.object(cycle, "cmux_close_workspace_best_effort"),
    ):
        cycle._reconcile_review_groups(
            cycle.ReviewFolds(), dry=False, pill_state=pill_state
        )

    assert pill_state == {}


def test_a_partial_cycle_keeps_its_fold_records(tmp_path):
    # Same guard as the dissolve: an absent bucket means "not asked". Dropping
    # the record there would disarm the repair for a fold the cycle explicitly
    # declined to dissolve.
    existing = _group(
        "wg:1", "n reviews (1)", "workspace:9", ["workspace:1"], REVIEW_GROUP_ICON
    )
    keep = _record(REVIEW_GROUP_ICON, "n", "n reviews (1)", ["workspace:1"])
    pill_state = dict(keep)
    with (
        patch.object(cycle, "list_workspace_groups", return_value=[existing]),
        patch.object(cycle, "ungroup_workspaces"),
        patch.object(cycle, "cmux_close_workspace_best_effort"),
    ):
        cycle._reconcile_review_groups(
            cycle.ReviewFolds(partial=True), dry=False, pill_state=pill_state
        )

    assert pill_state == keep


def test_restore_rebuilds_a_fold_that_vanished():
    pill_state = dict(
        _record(SNOOZE_GROUP_ICON, "Env", "💤 (2) Env", ["workspace:1", "ws:2"])
    )
    with (
        patch.object(cycle, "read_workspace_groups", return_value=[]),
        patch.object(
            cycle,
            "workspace_state",
            return_value=({"workspace:1": "a", "ws:2": "b"}, {}),
        ),
        patch.object(
            cycle,
            "create_workspace_group",
            return_value=_group("wg:7", "💤 (2) Env", "workspace:9", []),
        ) as create,
        patch.object(cycle, "move_workspace_group_to_end") as move,
    ):
        cycle.restore_trailing_folds(pill_state)

    create.assert_called_once_with(
        "💤 (2) Env",
        ["workspace:1", "ws:2"],
        icon=SNOOZE_GROUP_ICON,
        collapsed=True,
    )
    move.assert_called_once_with("wg:7")


def test_restore_leaves_a_fold_that_is_still_there_alone():
    live = _group(
        "wg:1", "💤 (2) Env", "workspace:9", ["workspace:1"], SNOOZE_GROUP_ICON
    )
    pill_state = dict(
        _record(SNOOZE_GROUP_ICON, "Env", "💤 (2) Env", ["workspace:1", "ws:2"])
    )
    with (
        patch.object(cycle, "read_workspace_groups", return_value=[live]),
        patch.object(
            cycle,
            "workspace_state",
            return_value=({"workspace:1": "a", "ws:2": "b"}, {}),
        ),
        patch.object(cycle, "create_workspace_group") as create,
    ):
        cycle.restore_trailing_folds(pill_state)

    # Matched by member overlap, not by name — a fold re-membered since the
    # record was written is still that fold, and the slow pass owns its shape.
    create.assert_not_called()


@pytest.mark.covers("folds.lift~1")
@pytest.mark.parametrize(
    ("recorded", "dry", "lifted"),
    [(True, False, True), (False, False, False), (True, True, False)],
)
def test_restore_lifts_loose_rows_only_with_records_and_not_dry(recorded, dry, lifted):
    live = _group(
        "wg:1", "💤 (1) Env", "workspace:9", ["workspace:1"], SNOOZE_GROUP_ICON
    )
    pill_state = (
        dict(_record(SNOOZE_GROUP_ICON, "Env", "💤 (1) Env", ["workspace:1"]))
        if recorded
        else {}
    )
    with (
        patch.object(cycle, "read_workspace_groups", return_value=[live]),
        patch.object(cycle, "workspace_state", return_value=({"workspace:1": "a"}, {})),
        patch.object(cycle, "lift_loose_workspaces") as lift,
    ):
        cycle.restore_trailing_folds(pill_state, dry=dry)

    assert lift.call_args_list == (
        [((frozenset({REVIEW_GROUP_ICON, SNOOZE_GROUP_ICON}),),)] if lifted else []
    )


@pytest.mark.covers("folds.restore-reads~1")
def test_restore_gives_up_when_the_group_read_failed():
    # The whole reason `read_workspace_groups` exists: a failed read flattens to
    # an empty list, which reads as "every fold is gone" and would duplicate
    # every group still on screen.
    pill_state = dict(_record(SNOOZE_GROUP_ICON, "Env", "💤 (1) Env", ["workspace:1"]))
    with (
        patch.object(cycle, "read_workspace_groups", return_value=None),
        patch.object(cycle, "workspace_state", return_value=({"workspace:1": "a"}, {})),
        patch.object(cycle, "create_workspace_group") as create,
    ):
        cycle.restore_trailing_folds(pill_state)

    create.assert_not_called()


def test_restore_skips_a_fold_whose_members_are_all_gone():
    pill_state = dict(_record(SNOOZE_GROUP_ICON, "Env", "💤 (1) Env", ["workspace:1"]))
    with (
        patch.object(cycle, "read_workspace_groups", return_value=[]),
        patch.object(cycle, "workspace_state", return_value=({"workspace:8": "z"}, {})),
        patch.object(cycle, "create_workspace_group") as create,
    ):
        cycle.restore_trailing_folds(pill_state)

    create.assert_not_called()
    # The record stays — retiring it is the slow pass's call, not this one's.
    assert pill_state


def test_restore_rebuilds_around_only_the_members_still_live():
    pill_state = dict(
        _record(SNOOZE_GROUP_ICON, "Env", "💤 (2) Env", ["workspace:1", "ws:2"])
    )
    with (
        patch.object(cycle, "read_workspace_groups", return_value=[]),
        patch.object(cycle, "workspace_state", return_value=({"ws:2": "b"}, {})),
        patch.object(
            cycle,
            "create_workspace_group",
            return_value=_group("wg:7", "💤 (2) Env", "workspace:9", []),
        ) as create,
        patch.object(cycle, "move_workspace_group_to_end"),
    ):
        cycle.restore_trailing_folds(pill_state)

    assert create.call_args.args[1] == ["ws:2"]


@pytest.mark.covers("folds.restore~1")
def test_restore_can_only_create():
    # The property that makes a 30s network-free fold pass safe at all: every
    # failure mode costs a missing fold for one more interval, never a closed
    # one. No dissolve, no rename, no member add or remove.
    pill_state = dict(_record(SNOOZE_GROUP_ICON, "Env", "💤 (1) Env", ["workspace:1"]))
    stray = _group("wg:9", "stale", "workspace:9", ["workspace:5"], SNOOZE_GROUP_ICON)
    with (
        patch.object(cycle, "read_workspace_groups", return_value=[stray]),
        patch.object(cycle, "workspace_state", return_value=({"workspace:1": "a"}, {})),
        patch.object(cycle, "create_workspace_group", return_value=None),
        patch.object(cycle, "ungroup_workspaces") as ungroup,
        patch.object(cycle, "cmux_close_workspace_best_effort") as close,
        patch.object(cycle, "rename_workspace_group") as rename,
        patch.object(cycle, "remove_from_workspace_group") as remove,
        patch.object(cycle, "add_to_workspace_group") as add,
    ):
        cycle.restore_trailing_folds(pill_state)

    for stub in (ungroup, close, rename, remove, add):
        stub.assert_not_called()


def test_restore_noops_without_records():
    # A fresh daemon has recorded nothing, so it behaves exactly as it did
    # before this existed — including making no cmux call at all.
    with patch.object(cycle, "read_workspace_groups") as read:
        cycle.restore_trailing_folds({})
    read.assert_not_called()


def test_restore_dry_noops():
    pill_state = dict(_record(SNOOZE_GROUP_ICON, "Env", "💤 (1) Env", ["workspace:1"]))
    with patch.object(cycle, "read_workspace_groups") as read:
        cycle.restore_trailing_folds(pill_state, dry=True)
    read.assert_not_called()


# ── ticket inbox wiring ─────────────────────────────────────────────────────


def _run_cycle_all_for_inbox(cfg, *, cycle_repo=None, **kw):
    """Run `cycle_all` with the cross-repo passes stubbed; return the drained
    `TicketInbox`es (one per run, or none when the pass was skipped)."""
    seen: list = []
    patches = _patch_cycle_all_collaborators()
    with (
        patches[0],
        patches[1],
        patches[2],
        patches[3],
        patch.object(cycle, "cycle_repo", cycle_repo or (lambda *_a, **_k: None)),
        patch.object(cycle, "_cache_only", lambda _cfg: False),
        patch.object(cycle, "_reconcile_review_groups", lambda *_a, **_k: None),
        patch.object(
            cycle,
            "publish_ticket_inbox",
            lambda inbox, _cfg, **kwargs: seen.append((inbox, kwargs)),
        ),
    ):
        cycle.cycle_all(cfg, "khivi", dry=False, pr_cache={}, pill_state={}, **kw)
    return seen


def test_cycle_all_drains_the_ticket_inbox_once():
    cfg = {"repos": [{"name": "a", "path": "/a"}, {"name": "b", "path": "/b"}]}
    seen = _run_cycle_all_for_inbox(cfg)
    assert len(seen) == 1
    assert seen[0][0].partial is False


def test_cycle_all_marks_the_inbox_partial_when_a_repo_raises():
    # A bucket is the union of its repos' contributions, so a repo that never
    # reported makes it *shrink* — which reads as tickets having been finished.
    cfg = {"repos": [{"name": "a", "path": "/a"}, {"name": "b", "path": "/b"}]}

    def _boom(repo_entry, *_a, **_k):
        if repo_entry["name"] == "a":
            raise RuntimeError("repo a blew up")

    seen = _run_cycle_all_for_inbox(cfg, cycle_repo=_boom)
    assert [inbox.partial for inbox, _kw in seen] == [True]


def test_cycle_all_scoped_to_one_repo_skips_the_inbox():
    # Same rule as the review fold: an org-keyed pass can't be built from one
    # repo's slice, and a row keypress isn't waiting on it.
    cfg = {"repos": [{"name": "a", "path": "/a"}]}
    assert _run_cycle_all_for_inbox(cfg, only_repo="/a") == []


def test_cycle_all_passes_dry_through_to_the_inbox():
    cfg = {"repos": [{"name": "a", "path": "/a"}]}
    seen = _run_cycle_all_for_inbox(cfg)
    assert seen[0][1] == {"dry": False}


def test_collect_ticket_inbox_records_the_repos_scope_and_credential():
    from cockpit.orchestrators.ticket_inbox import TicketInbox

    repo_entry = {
        "name": "widgets",
        "org": "acme",
        "tickets": {"provider": "linear", "keys": ["PE"]},
    }
    ctx = SimpleNamespace(
        cfg={"repos": [repo_entry]},
        owner="acme",
        name="widgets",
        wts=[],
        linear_blocks={},
    )
    inbox = TicketInbox()
    cycle._collect_ticket_inbox(ctx, repo_entry, inbox)  # type: ignore[arg-type]

    assert len(inbox.repos) == 1
    recorded = inbox.repos[0]
    assert recorded.bucket == "acme"  # the org, not the repo name
    assert recorded.provider_name == "linear"
    assert recorded.scopes == ("PE",)
    assert recorded.nwo == "acme/widgets"
    assert recorded.cred == ("LINEAR_API_KEY",)


def test_collect_ticket_inbox_falls_back_to_the_repo_name_without_an_org():
    from cockpit.orchestrators.ticket_inbox import TicketInbox

    repo_entry = {"name": "widgets", "tickets": {"provider": "linear", "keys": ["PE"]}}
    ctx = SimpleNamespace(
        cfg={"repos": [repo_entry]},
        owner="acme",
        name="widgets",
        wts=[],
        linear_blocks={},
    )
    inbox = TicketInbox()
    cycle._collect_ticket_inbox(ctx, repo_entry, inbox)  # type: ignore[arg-type]
    assert inbox.repos[0].bucket == "widgets"


def test_collect_ticket_inbox_skips_a_repo_that_tracks_no_tickets():
    from cockpit.orchestrators.ticket_inbox import TicketInbox

    repo_entry = {"name": "widgets", "tickets": {"provider": "none"}}
    ctx = SimpleNamespace(
        cfg={"repos": [repo_entry]},
        owner="acme",
        name="widgets",
        wts=[],
        linear_blocks={},
    )
    inbox = TicketInbox()
    cycle._collect_ticket_inbox(ctx, repo_entry, inbox)  # type: ignore[arg-type]
    assert inbox.repos == []


def test_collect_ticket_inbox_marks_started_tickets_active():
    from cockpit.orchestrators.ticket_inbox import TicketInbox

    repo_entry = {"name": "widgets", "tickets": {"provider": "linear", "keys": ["PE"]}}
    ctx = SimpleNamespace(
        cfg={"repos": [repo_entry]},
        owner="acme",
        name="widgets",
        wts=[_wt_stub(Path("/wt/pe-412"), "khivi/pe-412-fix-login")],
        # A Trello short link never appears in a branch name; the delivery footer
        # is the provider-neutral half that catches it.
        linear_blocks={"khivi/other": {"tickets": [{"id": "aB3dZ9"}]}},
    )
    inbox = TicketInbox()
    cycle._collect_ticket_inbox(ctx, repo_entry, inbox)  # type: ignore[arg-type]
    assert inbox.active == {"pe-412", "ab3dz9"}


# ────────────────────────────────────────────────────────────────────────────
# Host awareness: the login is per host, so both the PR pass and the reaper
# have to ask the repo's own host who "I" am.
# ────────────────────────────────────────────────────────────────────────────


@pytest.mark.covers("gh.reap-prefix-per-host~1")
def test_reap_recognises_my_branch_under_the_repo_hosts_own_login(
    reap_isolated, tmp_path
):
    """The stale branch-ref delete is gated on the `<login>/` prefix. Reading
    github.com's login for an enterprise repo stops recognising my own refs."""
    cycle_mod, cr = reap_isolated
    repo_path = tmp_path / "repo"
    repo_path.mkdir()
    wt = _wt_stub(repo_path, "main")
    ghost_cwd = repo_path / "removed-worktree"
    ghost_cwd.mkdir()

    with (
        patch.object(cycle_mod, "worktrees_basic", return_value=[wt]),
        patch.object(cycle_mod, "origin_host", return_value="ghe.example.org"),
        patch.object(cycle_mod, "self_user_for_host", return_value="k.helweg"),
        patch.object(
            cycle_mod,
            "workspace_state",
            return_value=(
                {"workspace:99": "k.helweg/ghost"},
                {"workspace:99": ghost_cwd},
            ),
        ),
        patch.object(cycle_mod, "workspace_is_idle", return_value=True),
    ):
        cycle_mod._reap_workspace_orphans(
            [{"path": str(repo_path), "name": "repo"}], "khivi", dry=False
        )

    _, req = cr.iter_pending()[0]
    assert req.branch == "k.helweg/ghost"


@pytest.mark.covers("cycle.orphan.coworker-branch-kept~1")
@pytest.mark.covers("gh.reap-prefix-per-host~1")
def test_reap_falls_back_to_the_process_login_when_the_host_cannot_answer(
    reap_isolated, tmp_path
):
    """An expired tenant token must not abort the reap. The fallback direction
    is the conservative one: an unrecognised login deletes no branch ref."""
    cycle_mod, cr = reap_isolated
    repo_path = tmp_path / "repo"
    repo_path.mkdir()
    wt = _wt_stub(repo_path, "main")
    ghost_cwd = repo_path / "removed-worktree"
    ghost_cwd.mkdir()

    with (
        patch.object(cycle_mod, "worktrees_basic", return_value=[wt]),
        patch.object(cycle_mod, "origin_host", return_value="ghe.example.org"),
        patch.object(cycle_mod, "self_user_for_host", return_value=""),
        patch.object(
            cycle_mod,
            "workspace_state",
            return_value=(
                {"workspace:99": "someone-else/ghost"},
                {"workspace:99": ghost_cwd},
            ),
        ),
        patch.object(cycle_mod, "workspace_is_idle", return_value=True),
    ):
        cycle_mod._reap_workspace_orphans(
            [{"path": str(repo_path), "name": "repo"}], "khivi", dry=False
        )

    _, req = cr.iter_pending()[0]
    assert req.ref == "workspace:99"  # still reaped — only the ref delete is gated
    assert req.branch is None


@pytest.fixture(autouse=True)
def _teardown_dirty_check_clean(monkeypatch):
    """Tmp dirs here are not git repos; strict `count_dirty` would read them as unknown."""
    monkeypatch.setattr(teardown_mod, "count_dirty", lambda *_a, **_kw: 0)


@pytest.mark.parametrize(
    ("partial", "recorded"), [(False, ["x_o_r__pr-1"]), (True, None)]
)
@pytest.mark.covers("brief.live~1")
def test_cycle_all_records_only_prs_a_configured_repo_reported_open(partial, recorded):
    cfg = {"repos": [{"name": "a", "path": "/a"}]}
    calls: list[list[str]] = []

    def repo(*_a, spawn_failures, **_k):
        spawn_failures.add(["x/o_r", "o_r"], {1: ("t", "b")}, set())
        spawn_failures.partial = partial

    patches = _patch_cycle_all_collaborators()
    with (
        patches[0],
        patches[1],
        patches[2],
        patches[3],
        patch.object(cycle, "cycle_repo", repo),
        patch.object(cycle, "_cache_only", lambda _cfg: True),
        patch.object(
            cycle,
            "load_pr_payloads",
            lambda: {"x_o_r__pr-1": {}, "x_o_r__pr-2": {}, "old_x__pr-3": {}},
        ),
        patch.object(
            cycle.brief, "record", lambda p, _today, **_k: calls.append(list(p))
        ),
    ):
        cycle.cycle_all(cfg, "khivi", dry=False, pr_cache={}, pill_state={})

    assert (calls[0] if calls else None) == recorded


@pytest.mark.parametrize(
    ("only_repo", "dry", "records"),
    [(None, False, True), ("/a", False, False), (None, True, False)],
)
@pytest.mark.covers("brief.baseline~1")
def test_cycle_all_records_the_brief_only_on_a_full_live_cycle(only_repo, dry, records):
    cfg = {"repos": [{"name": "a", "path": "/a"}]}
    calls: list[str] = []
    patches = _patch_cycle_all_collaborators()
    with (
        patches[0],
        patches[1],
        patches[2],
        patches[3],
        patch.object(cycle, "cycle_repo", lambda *_a, **_k: None),
        patch.object(cycle, "_cache_only", lambda _cfg: True),
        patch.object(
            cycle.brief, "record", lambda _p, today, **_k: calls.append(today)
        ),
    ):
        cycle.cycle_all(
            cfg, "khivi", dry=dry, pr_cache={}, pill_state={}, only_repo=only_repo
        )

    assert bool(calls) is records


@pytest.mark.covers("spawn.orphan-trust~1")
@pytest.mark.parametrize("foreign", [True, False])
def test_spawn_missing_orphan_review_mode_follows_head_ownership(
    tmp_path, monkeypatch, foreign
):
    """A fork PR head named `<login>/x` passes the prefix test and is dropped
    from ctx.prs, so the orphan loop must ask who owns it, not trust the name."""
    wt_path = tmp_path / "x"
    wt_path.mkdir()
    asked: list[tuple] = []

    def _ask(branch, repo, me):
        asked.append((branch, repo, me))
        return foreign

    monkeypatch.setattr(cycle, "head_is_foreign", _ask)
    ctx = _spawn_ctx(tmp_path, wts=[Worktree(path=wt_path, branch="khivi/x")])
    with (
        patch.object(cycle, "_bg_spawn_pr"),
        patch.object(cycle, "spawn_pr_workspace"),
        patch.object(cycle, "spawn_orphan_workspace") as orphan,
        _aged(),
    ):
        cycle._spawn_missing_workspaces(ctx, {"name": "n"})
    assert asked == [("khivi/x", tmp_path, "khivi")]
    assert orphan.call_args.kwargs["review"] is foreign


@pytest.mark.covers("cycle.repo-error-isolated~1")
@pytest.mark.parametrize(
    "exc", [ValueError("Invalid IPv6 URL"), OverflowError("int too large")]
)
def test_cycle_all_a_parser_error_in_one_repo_still_runs_the_next(exc, capsys):
    """Author-controlled PR text can make a parser raise anything; one repo's
    bad PR body must not stop the slow cycle for every repo after it."""
    cfg = {"repos": [{"name": "a", "path": "/a"}, {"name": "b", "path": "/b"}]}
    ran: list[str] = []

    def _repo(repo_entry, *_a, **_k):
        ran.append(repo_entry["name"])
        if repo_entry["name"] == "a":
            raise exc

    patches = _patch_cycle_all_collaborators()
    with (
        patches[0],
        patches[1],
        patches[2],
        patches[3],
        patch.object(cycle, "cycle_repo", _repo),
    ):
        cycle.cycle_all(cfg, "khivi", dry=False, pr_cache={}, pill_state={})
    assert ran == ["a", "b"]
    assert "cycle error for a" in capsys.readouterr().err


@pytest.mark.covers("teardown.close-verdict~1")
def test_drain_records_the_refusal_for_a_waiting_close(drain_isolated):
    from cockpit.orchestrators.teardown import TeardownRequest

    cycle_mod, ds = drain_isolated
    _enqueue_marker(ds)
    with patch.object(
        cycle_mod, "teardown", return_value=(False, ["1 unlanded commit(s)"])
    ):
        cycle_mod._drain_close_requests(dry=False)
    req = TeardownRequest(ref="workspace:1", repo_name="repo")
    assert ds.await_verdict(req, timeout=0) == {
        "ok": False,
        "blockers": ["1 unlanded commit(s)"],
    }


def test_drain_logs_an_expired_request(drain_isolated, capsys):
    cycle_mod, ds = drain_isolated
    marker = _enqueue_marker(ds)
    data = json.loads(marker.read_text())
    data["requested_at"] = time.time() - ds.STALE_SECONDS - 10
    marker.write_text(json.dumps(data))
    with patch.object(cycle_mod, "teardown") as td:
        cycle_mod._drain_close_requests(dry=False)
    td.assert_not_called()
    assert f"close request expired unsent: {marker.name}" in capsys.readouterr().out


def _stamp_done(ctx, states):
    pr = _devdone_pr()
    ctx.linear_blocks = {
        pr.branch: {
            "tickets": [{"id": f"T-{i}", "state": s} for i, s in enumerate(states)]
        }
    }
    cycle._stamp_ticket_done(ctx, pr)
    return [t["done"] for t in ctx.linear_blocks[pr.branch]["tickets"]]


@pytest.mark.parametrize(
    "repo_tickets,states,want",
    [
        # Linear resolved defaults: dev "Dev Done", merge "Done".
        (
            {"provider": "linear"},
            ["dev done", "Done", "In Review", None],
            ["dev", "merge", None, None],
        ),
        (
            {"provider": "linear", "dev_done": "In Review", "merge_done": "Merged"},
            ["In Review", "Merged", "Dev Done"],
            ["dev", "merge", None],
        ),
        # Dev wins a tie, matching the pill.
        (
            {"provider": "linear", "dev_done": "Done", "merge_done": "Done"},
            ["Done"],
            ["dev"],
        ),
        # GitHub: default dev label, no merge state.
        ({"provider": "github"}, ["ready for review", "closed"], ["dev", None]),
        # Trello has no defaults: nothing is stamped done.
        ({"provider": "trello"}, ["Done", "Code Complete"], [None, None]),
        (
            {"provider": "trello", "dev_done": "Code Complete", "merge_done": "Done"},
            ["Code Complete", "Done"],
            ["dev", "merge"],
        ),
    ],
)
def test_stamp_ticket_done_marks_configured_states(
    tmp_path, repo_tickets, states, want
):
    ctx = _devdone_ctx(tmp_path)
    ctx.repo_entry = {"tickets": repo_tickets}
    assert _stamp_done(ctx, states) == want


def test_stamp_ticket_done_overwrites_a_stale_mark(tmp_path):
    """A carried block whose ticket left the dev-done state loses the mark."""
    ctx = _devdone_ctx(tmp_path)
    pr = _devdone_pr()
    ctx.linear_blocks = {
        pr.branch: {"tickets": [{"id": "PE-1", "state": "In Progress", "done": "dev"}]}
    }
    cycle._stamp_ticket_done(ctx, pr)
    assert ctx.linear_blocks[pr.branch]["tickets"][0]["done"] is None


_CROSS_REPO_PASSES = [
    ("close_gone_cwd_workspaces", cycle.CmuxUnavailable("down")),
    ("publish_ticket_inbox", RuntimeError("tracker blew up")),
    ("publish_spawn_failures", OSError("disk")),
    ("_reconcile_review_groups", cycle.CmuxUnavailable("down")),
]


@pytest.mark.parametrize(("name", "exc"), _CROSS_REPO_PASSES)
def test_cycle_all_skips_a_failing_cross_repo_pass_and_runs_the_rest(name, exc, capsys):
    with (
        patch.object(cycle, "ensure_state_dirs"),
        patch.object(cycle, "cycle_repo"),
        patch.object(cycle, "_drain_close_requests"),
        patch.object(cycle, "close_gone_cwd_workspaces"),
        patch.object(cycle, "publish_ticket_inbox"),
        patch.object(cycle, "publish_spawn_failures"),
        patch.object(cycle, "_reconcile_review_groups"),
        patch.object(cycle, "_reap_workspace_orphans") as reap,
        patch.object(cycle, "_cache_only", return_value=False),
        patch.object(cycle, "is_cmux", return_value=True),
        patch.object(cycle, "has_workspace_backend", return_value=True),
        patch.object(cycle, name, side_effect=exc),
    ):
        cycle.cycle_all(
            {"repos": [{"path": "/x", "name": "n"}]},
            "me",
            dry=False,
            pr_cache={},
            pill_state={},
        )
    assert str(exc) in capsys.readouterr().err
    reap.assert_called_once()


@pytest.mark.parametrize(
    ("owner", "name", "exc"),
    [
        (cycle.brief, "record", OSError("brief disk")),
        (cycle, "_reap_workspace_orphans", cycle.CmuxUnavailable("reap down")),
    ],
)
def test_cycle_all_last_passes_skip_on_their_own_failure(owner, name, exc, capsys):
    with (
        patch.object(cycle, "ensure_state_dirs"),
        patch.object(cycle, "cycle_repo"),
        patch.object(cycle, "_drain_close_requests"),
        patch.object(cycle, "close_gone_cwd_workspaces"),
        patch.object(cycle, "publish_ticket_inbox"),
        patch.object(cycle, "publish_spawn_failures"),
        patch.object(cycle, "_reconcile_review_groups"),
        patch.object(cycle, "_reap_workspace_orphans"),
        patch.object(cycle, "_cache_only", return_value=False),
        patch.object(cycle, "is_cmux", return_value=True),
        patch.object(cycle, "has_workspace_backend", return_value=True),
        patch.object(owner, name, side_effect=exc),
    ):
        cycle.cycle_all(
            {"repos": [{"path": "/x", "name": "n"}]},
            "me",
            dry=False,
            pr_cache={},
            pill_state={},
        )
    assert str(exc) in capsys.readouterr().err


@pytest.mark.covers("cycle.select.no-repos~1")
def test_cycle_all_without_repos_says_so_and_touches_nothing(capsys):
    with (
        patch.object(cycle, "ensure_state_dirs"),
        patch.object(cycle, "_drain_close_requests") as drain,
    ):
        cycle.cycle_all({"repos": []}, "me", dry=False, pr_cache={}, pill_state={})
    assert "no managed repos" in capsys.readouterr().out
    drain.assert_not_called()


def test_cycle_all_unknown_only_repo_reconciles_nothing(tmp_path):
    with (
        patch.object(cycle, "ensure_state_dirs"),
        patch.object(cycle, "cycle_repo") as repo,
        patch.object(cycle, "_drain_close_requests") as drain,
    ):
        cycle.cycle_all(
            {"repos": [{"path": str(tmp_path / "a"), "name": "a"}]},
            "me",
            dry=False,
            pr_cache={},
            pill_state={},
            only_repo=str(tmp_path / "other"),
        )
    repo.assert_not_called()
    drain.assert_not_called()
