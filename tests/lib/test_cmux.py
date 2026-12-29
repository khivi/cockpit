"""Tests for cmux pill consumption targeting cockpit/lib/cmux.py.

Covers `apply_pills` (clear/set behavior) and `status_pills` (kind→styling
mapping from `decide_pills` output).
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest

import cockpit.lib.cmux as cmux_mod
from cockpit.lib import seed_bodies, seed_queue
from cockpit.lib.cmux import (
    ACTIONABLE_KEYS,
    COCKPIT_KEY,
    DEVDONE_KEY,
    FAN_OUT_MARKER,
    GREEN,
    GREY,
    MUTED_KEY,
    PARKED_KEY,
    PR_KEY,
    WORKSPACE_COLORS,
    YELLOW,
    CmuxUnavailable,
    WorkspaceGroup,
    add_to_workspace_group,
    apply_devdone_pill,
    apply_pills,
    blocked_reasons,
    cmux_close_workspace_best_effort,
    create_workspace_group,
    deliver_followup,
    fan_out_text,
    lift_loose_workspaces,
    list_workspace_groups,
    loose_row_moves,
    move_workspace_group_to_end,
    nudge_if_idle,
    one_line,
    reassert_idle_pills,
    reconcile_workspace_names,
    remove_from_workspace_group,
    rename_workspace_group,
    rename_workspace_if_needed,
    rest_skip_reason,
    select_workspace,
    set_workspace_color,
    spawn_workspace,
    status_pills,
    ungroup_workspaces,
    was_self_closed,
    workspace_cwds,
    workspace_names,
    workspace_state,
)
from cockpit.lib.gh import PR
from cockpit.lib.git import Worktree
from cockpit.lib.nudges import NudgePref
from tests.asserts import read_actions


def test_select_workspace_uses_select_workspace_verb():
    # Regression: `cmux focus` is not a command (exits nonzero); the workspace
    # switch verb is `select-workspace`.
    calls: list[tuple] = []

    def fake_cmux(*args, **_kwargs):
        calls.append(args)
        return "OK workspace:12"

    with patch("cockpit.lib.cmux.cmux", side_effect=fake_cmux):
        select_workspace("workspace:12")

    assert calls == [("select-workspace", "--workspace", "workspace:12")]


def _pr(**overrides) -> PR:
    base: dict = {
        "number": 1,
        "title": "t",
        "branch": "khivi/feature",
        "url": "https://example/pr/1",
        "author": "khivi",
        "is_draft": False,
        "review_decision": "REVIEW_REQUIRED",
        "mergeable": "MERGEABLE",
        "ci": "passed",
        "unaddressed": 0,
        "total_from_others": 0,
        "state": "OPEN",
        "updated_at": "",
    }
    base.update(overrides)
    return PR(**base)


def _wt(
    branch: str = "khivi/feature",
    *,
    rebasing: bool = False,
    merging: bool = False,
    dirty: int = 0,
) -> Worktree:
    return Worktree(
        path=Path("/tmp/wt"),
        branch=branch,
        rebasing=rebasing,
        merging=merging,
        dirty_count=dirty,
    )


# ── apply_pills ─────────────────────────────────────────────────────────────


def test_apply_pills_clears_legacy_managed_key():
    calls: list[tuple] = []

    def fake_cmux(*args, **_kwargs):
        calls.append(args)
        return ""

    with patch("cockpit.lib.cmux.cmux", side_effect=fake_cmux):
        apply_pills("workspace:1", _pr(), _wt())

    cleared_keys = {args[1] for args in calls if args and args[0] == "clear-status"}
    for k in ACTIONABLE_KEYS:
        assert k in cleared_keys
    assert COCKPIT_KEY in cleared_keys


# ── status_pills (cmux mapper) ──────────────────────────────────────────────


OPEN_PR_PILL = ("pr", "🟢 PR #1 open ✓", "#16a34a")


def test_cmux_status_pills_matches_decisions():
    out = status_pills(_pr(ci="failed:lint", unaddressed=2), _wt(dirty=1))
    assert out == [
        ("wip", "✏️ 1 dirty", "#ff9500"),
        ("comments", "💬 2 unaddressed", "#eb445a"),
        ("pr", "🟢 PR #1 open ✗", "#eb445a"),
    ]


@pytest.mark.covers("pills.locked~1")
def test_cmux_locked_worktree_gets_lock_pill_after_mute():
    wt = _wt()
    wt.locked = True
    out = status_pills(_pr(), wt, pref=NudgePref(muted=True))
    assert [key for key, _, _ in out][:2] == [MUTED_KEY, "lock"]
    assert ("lock", "🔒 locked", GREY) in out
    assert "lock" not in [key for key, _, _ in status_pills(_pr(), _wt())]


@pytest.mark.covers("pills.pr-exclusive~1")
def test_cmux_drops_state_pill():
    # cmux suppresses the `state` pill — the `pr` pill already carries MERGED,
    # and its trailing glyph carries CI.
    out = status_pills(_pr(state="MERGED"), _wt())
    assert out == [("pr", "🟣 PR #1 merged ✓", "#8957e5")]


def test_cmux_conflict_emits_merge_key():
    out = status_pills(_pr(mergeable="CONFLICTING"), _wt())
    assert out == [
        ("merge", "⚠️ conflict", "#ff9500"),
        OPEN_PR_PILL,
    ]


def test_cmux_ci_unknown_reddens_the_pr_pill():
    out = status_pills(_pr(ci="unknown"), _wt())
    assert out == [("pr", "🟢 PR #1 open ?", "#eb445a")]


# ── pr pill (replaces cmux's native sidebar PR row) ──────────────────────────


def test_cmux_pr_pill_icon_and_color_track_state():
    assert status_pills(_pr(number=332), _wt())[-1] == (
        "pr",
        "🟢 PR #332 open ✓",
        "#16a34a",
    )
    assert status_pills(_pr(number=332, is_draft=True), _wt())[-1] == (
        "pr",
        "⚪ PR #332 draft ✓",
        "#6b7280",
    )
    assert status_pills(_pr(number=330, state="MERGED"), _wt())[-1] == (
        "pr",
        "🟣 PR #330 merged ✓",
        "#8957e5",
    )
    assert status_pills(_pr(number=296, state="CLOSED"), _wt())[-1] == (
        "pr",
        "🔴 PR #296 closed ✓",
        "#eb445a",
    )


def test_cmux_drops_ci_pills_because_the_pr_pill_carries_ci():
    # Both would print CI on one card. decide_pills still emits the `ci_*`
    # kinds for the footer — only this renderer drops them.
    for ci in ("passed", "failed:lint", "pending", "unknown"):
        out = status_pills(_pr(ci=ci), _wt())
        assert all(k != "ci" for k, _, _ in out), ci


def test_cmux_pr_pill_glyph_and_color_track_ci():
    # A pill carries one colour, so a non-passing CI takes it from the PR state.
    for ci, glyph, color in (
        ("passed", "✓", "#16a34a"),
        ("failed:lint", "✗", "#eb445a"),
        ("failed", "✗", "#eb445a"),
        ("pending", "•", "#ff9500"),
        ("unknown", "?", "#eb445a"),
    ):
        assert status_pills(_pr(ci=ci), _wt())[-1] == (
            "pr",
            f"🟢 PR #1 open {glyph}",
            color,
        ), ci


def test_cmux_failing_ci_outranks_the_pr_state_color():
    # A red ✗ on a grey draft is the whole point: the state colour would say
    # nothing about the broken build.
    assert status_pills(_pr(is_draft=True, ci="failed:1"), _wt())[-1] == (
        "pr",
        "⚪ PR #1 draft ✗",
        "#eb445a",
    )


def test_cmux_passing_ci_leaves_the_state_color_alone():
    # Otherwise every merged PR with green CI would render green, not purple.
    assert status_pills(_pr(state="MERGED"), _wt())[-1][2] == "#8957e5"


def test_cmux_pr_pill_has_no_trailing_space_without_ci():
    assert status_pills(_pr(ci="none"), _wt())[-1] == ("pr", "🟢 PR #1 open", "#16a34a")


def test_ci_stays_in_actionable_keys_so_an_upgraded_install_clears_it():
    # The renderer no longer writes `ci=`, but an install that ran an older
    # cockpit still has one on its cards; only this membership sweeps it.
    assert "ci" in ACTIONABLE_KEYS


def test_cmux_drops_draft_pill_because_the_pr_pill_says_draft():
    # Both would print draftness on one card. The footer keeps its own `draft`
    # pill — only this renderer drops it.
    out = status_pills(_pr(is_draft=True), _wt())
    assert all(k != "draft" for k, _, _ in out)
    assert out[-1] == ("pr", "⚪ PR #1 draft ✓", "#6b7280")


def test_apply_pills_clears_the_pr_key():
    # Without this the pill would survive `clear_pr_pills` on a reused branch —
    # the exact stale-PR bug cmux's native row has.
    calls: list[tuple] = []

    with patch("cockpit.lib.cmux.cmux", side_effect=lambda *a, **_k: calls.append(a)):
        apply_pills("workspace:1", _pr(), _wt())

    cleared = {args[1] for args in calls if args and args[0] == "clear-status"}
    assert PR_KEY in cleared


def test_cmux_owner_pill_added_for_coworker():
    out = status_pills(_pr(author="bob"), _wt(), self_user="khivi")
    assert ("owner", "👥 @bob", "#3b82f6") in out
    assert out[0] == ("owner", "👥 @bob", "#3b82f6")


def test_cmux_owner_pill_absent_for_self():
    out = status_pills(_pr(author="khivi"), _wt(), self_user="khivi")
    assert all(k != "owner" for k, _, _ in out)


def test_cmux_owner_pill_absent_when_self_user_none():
    out = status_pills(_pr(author="bob"), _wt())
    assert all(k != "owner" for k, _, _ in out)


def test_apply_pills_clears_owner_key():
    calls: list[tuple] = []

    def fake_cmux(*args, **_kwargs):
        calls.append(args)
        return ""

    with patch("cockpit.lib.cmux.cmux", side_effect=fake_cmux):
        apply_pills("workspace:1", _pr(), _wt())

    cleared_keys = {args[1] for args in calls if args and args[0] == "clear-status"}
    assert "owner" in cleared_keys


# ── CmuxUnavailable: nonzero rc must raise, not return {} ────────────────────


def test_workspace_names_raises_on_nonzero_rc():
    def fake_cmux(*_args, **_kwargs):
        raise RuntimeError("cmux list-workspaces failed: socket missing")

    with (
        patch("cockpit.lib.cmux.cmux", side_effect=fake_cmux),
        pytest.raises(CmuxUnavailable, match="list-workspaces failed"),
    ):
        workspace_names()


def test_workspace_cwds_raises_on_nonzero_rc():
    def fake_cmux(*_args, **_kwargs):
        raise RuntimeError("cmux rpc workspace.list failed: daemon down")

    with (
        patch("cockpit.lib.tool.resolve_tool", return_value="cmux"),
        patch("cockpit.lib.cmux.cmux", side_effect=fake_cmux),
        pytest.raises(CmuxUnavailable, match="rpc workspace.list failed"),
    ):
        workspace_cwds()


def test_workspace_cwds_raises_on_non_json():
    with (
        patch("cockpit.lib.tool.resolve_tool", return_value="cmux"),
        patch("cockpit.lib.cmux.cmux", return_value="not json"),
        pytest.raises(CmuxUnavailable, match="non-JSON"),
    ):
        workspace_cwds()


def test_workspace_state_propagates_cmux_unavailable():
    def fake_cmux(*_args, **_kwargs):
        raise RuntimeError("backend offline")

    with (
        patch("cockpit.lib.tool.resolve_tool", return_value="cmux"),
        patch("cockpit.lib.cmux.cmux", side_effect=fake_cmux),
        pytest.raises(CmuxUnavailable),
    ):
        workspace_state()


def test_workspace_names_parses_ok_when_cmux_ok():
    with patch(
        "cockpit.lib.cmux.cmux",
        return_value="workspace:1 feat-x\nworkspace:2 other\n",
    ):
        assert workspace_names() == {"workspace:1": "feat-x", "workspace:2": "other"}


def test_workspace_names_parses_limux_uuid_refs():
    output = (
        "  workspace:850fee36-6efb-48b1-91cc-27225bb45c44 needl-ai\n"
        "* workspace:65160839-6664-4325-9d3c-bf272aa7d13a feature-branch\n"
    )
    with patch("cockpit.lib.cmux.cmux", return_value=output):
        result = workspace_names()
        assert result["workspace:850fee36-6efb-48b1-91cc-27225bb45c44"] == "needl-ai"
        assert (
            result["workspace:65160839-6664-4325-9d3c-bf272aa7d13a"] == "feature-branch"
        )


def test_workspace_names_keeps_repo_prefixed_multiword_names():
    # Real cmux output: 2-space column gaps, `[repo] label` names (with an
    # internal space), and a trailing `[selected]` flag. A `\S+` parse truncated
    # these to `[Cockpit]`/`[beta]`, collapsing every repo's workspaces into one
    # dedupe group → spawn/rename/dedupe churned every tick.
    output = (
        "  workspace:2  cockpit\n"
        "* workspace:140  [Cockpit] trello  [selected]\n"
        "  workspace:141  [Cockpit] race\n"
        "  workspace:210  [beta] dependabot-npm-and-yarn-qs-and\n"
    )
    with patch("cockpit.lib.cmux.cmux", return_value=output):
        assert workspace_names() == {
            "workspace:2": "cockpit",
            "workspace:140": "[Cockpit] trello",
            "workspace:141": "[Cockpit] race",
            "workspace:210": "[beta] dependabot-npm-and-yarn-qs-and",
        }


def test_workspace_cwds_parses_ok_when_cmux_ok():
    payload = '{"workspaces":[{"ref":"workspace:1","current_directory":"/tmp/wt"}]}'
    with (
        patch("cockpit.lib.tool.resolve_tool", return_value="cmux"),
        patch("cockpit.lib.cmux.cmux", return_value=payload),
    ):
        assert workspace_cwds() == {"workspace:1": Path("/tmp/wt")}


def test_workspace_cwds_skips_own_dashboard_workspace(monkeypatch):
    # The daemon's own workspace (id == $CMUX_WORKSPACE_ID) is dropped so an
    # in-place repo sharing its cwd doesn't resolve focus to self (a no-op).
    payload = (
        '{"workspaces":['
        '{"ref":"workspace:2","id":"SELF-UUID","current_directory":"/tmp/dash"},'
        '{"ref":"workspace:404","id":"OTHER-UUID","current_directory":"/tmp/wt"}'
        "]}"
    )
    monkeypatch.setenv("CMUX_WORKSPACE_ID", "SELF-UUID")
    with (
        patch("cockpit.lib.tool.resolve_tool", return_value="cmux"),
        patch("cockpit.lib.cmux.cmux", return_value=payload),
    ):
        assert workspace_cwds() == {"workspace:404": Path("/tmp/wt")}


def test_workspace_cwds_keeps_all_when_env_unset(monkeypatch):
    # No CMUX_WORKSPACE_ID (daemon outside cmux): skip nobody.
    payload = (
        '{"workspaces":['
        '{"ref":"workspace:2","id":"SELF-UUID","current_directory":"/tmp/dash"},'
        '{"ref":"workspace:404","id":"OTHER-UUID","current_directory":"/tmp/wt"}'
        "]}"
    )
    monkeypatch.delenv("CMUX_WORKSPACE_ID", raising=False)
    with (
        patch("cockpit.lib.tool.resolve_tool", return_value="cmux"),
        patch("cockpit.lib.cmux.cmux", return_value=payload),
    ):
        assert workspace_cwds() == {
            "workspace:2": Path("/tmp/dash"),
            "workspace:404": Path("/tmp/wt"),
        }


def test_workspace_cwds_include_self_keeps_own_workspace(monkeypatch):
    # `cockpit close` runs from inside the worktree it tears down, so it must
    # still resolve its own workspace ref (include_self=True).
    payload = (
        '{"workspaces":['
        '{"ref":"workspace:2","id":"SELF-UUID","current_directory":"/tmp/dash"}'
        "]}"
    )
    monkeypatch.setenv("CMUX_WORKSPACE_ID", "SELF-UUID")
    with (
        patch("cockpit.lib.tool.resolve_tool", return_value="cmux"),
        patch("cockpit.lib.cmux.cmux", return_value=payload),
    ):
        assert workspace_cwds(include_self=True) == {"workspace:2": Path("/tmp/dash")}


@pytest.mark.parametrize("self_id", ["SELF-UUID", "workspace:self"])
def test_workspace_cwds_skips_own_limux_workspace(monkeypatch, self_id):
    # limux sets LIMUX_WORKSPACE_ID, not CMUX_WORKSPACE_ID; match id or ref.
    payload = (
        '{"workspaces":['
        '{"ref":"workspace:self","id":"SELF-UUID","cwd":"/tmp/dash"},'
        '{"ref":"workspace:other","id":"OTHER-UUID","cwd":"/tmp/wt"}'
        "]}"
    )
    monkeypatch.delenv("CMUX_WORKSPACE_ID", raising=False)
    monkeypatch.setenv("LIMUX_WORKSPACE_ID", self_id)
    with (
        patch("cockpit.lib.tool.resolve_tool", return_value="limux"),
        patch("cockpit.lib.cmux.shutil.which", return_value="/usr/bin/limux"),
        patch("cockpit.lib.cmux.run", return_value=payload),
    ):
        assert workspace_cwds() == {"workspace:other": Path("/tmp/wt")}


def test_own_workspace_id_reads_the_resolved_backends_var(monkeypatch):
    from cockpit.lib.tool import own_workspace_id

    monkeypatch.setenv("CMUX_WORKSPACE_ID", "C")
    monkeypatch.setenv("LIMUX_WORKSPACE_ID", "L")
    with patch("cockpit.lib.tool.resolve_tool", return_value="cmux"):
        assert own_workspace_id() == "C"
    with patch("cockpit.lib.tool.resolve_tool", return_value="limux"):
        assert own_workspace_id() == "L"
    monkeypatch.setenv("LIMUX_WORKSPACE_ID", "")
    with patch("cockpit.lib.tool.resolve_tool", return_value="limux"):
        assert own_workspace_id() is None


def test_workspace_cwds_parses_limux_json():
    payload = '{"workspace_id":"123","workspaces":[{"ref":"workspace:abc-def","cwd":"/tmp/wt"}]}'
    # limux path bypasses the cmux() wrapper because --json is a global flag
    # that must come before the command.
    with (
        patch("cockpit.lib.tool.resolve_tool", return_value="limux"),
        patch("cockpit.lib.cmux.shutil.which", return_value="/usr/bin/limux"),
        patch("cockpit.lib.cmux.run", return_value=payload),
    ):
        assert workspace_cwds() == {"workspace:abc-def": Path("/tmp/wt")}


def test_workspace_cwds_limux_raises_cmux_unavailable_when_binary_absent():
    """tool=limux but the binary isn't on PATH: degrade via the catchable
    CmuxUnavailable, NOT run()'s sys.exit (which would crash the tick)."""
    with (
        patch("cockpit.lib.tool.resolve_tool", return_value="limux"),
        patch("cockpit.lib.cmux.shutil.which", return_value=None),
        pytest.raises(CmuxUnavailable, match="not found on PATH"),
    ):
        workspace_cwds()


def test_workspace_cwds_cmux_raises_cmux_unavailable_when_binary_absent():
    """cmux backend, binary absent: cmux() raises FileNotFoundError, which must
    be converted to CmuxUnavailable (not leak past the degrade)."""
    with (
        patch("cockpit.lib.tool.resolve_tool", return_value="cmux"),
        patch("cockpit.lib.cmux.cmux", side_effect=FileNotFoundError("cmux")),
        pytest.raises(CmuxUnavailable, match="rpc workspace.list failed"),
    ):
        workspace_cwds()


def test_workspace_names_raises_cmux_unavailable_when_binary_absent():
    """Missing backend binary: cmux() raises FileNotFoundError; workspace_names
    must surface it as CmuxUnavailable so callers' degrade catches it."""
    with (
        patch("cockpit.lib.cmux.cmux", side_effect=FileNotFoundError("limux")),
        pytest.raises(CmuxUnavailable, match="list-workspaces failed"),
    ):
        workspace_names()


def test_spawn_workspace_limux_parses_ref_and_renames():
    """limux returns 'OK workspace:<uuid>' on stdout; spawn_workspace must
    parse the ref directly and follow up with rename-workspace."""
    calls: list[tuple] = []

    def fake_cmux(*args, **_kwargs):
        calls.append(args)
        if args[0] == "new-workspace":
            return "OK workspace:abc-123-def\n"
        return ""

    with (
        patch("cockpit.lib.tool.resolve_tool", return_value="limux"),
        patch("cockpit.lib.cmux.cmux", side_effect=fake_cmux),
    ):
        ref = spawn_workspace("my-short", Path("/tmp/wt"), "claude --help")

    assert ref == "workspace:abc-123-def"
    # new-workspace call must omit --name / --focus on limux
    new_call = next(c for c in calls if c[0] == "new-workspace")
    assert "--name" not in new_call
    assert "--focus" not in new_call
    assert "--cwd" in new_call and "/tmp/wt" in new_call
    # rename follow-up applies the desired short name
    rename_call = next(c for c in calls if c[0] == "rename-workspace")
    assert "--workspace" in rename_call
    assert "workspace:abc-123-def" in rename_call
    assert "my-short" in rename_call


def test_spawn_workspace_cmux_polls_for_new_ref():
    """cmux path still uses --name/--focus and polls list-workspaces."""
    list_outputs = iter(["workspace:1 old\n", "workspace:1 old\nworkspace:2 new\n"])

    def fake_cmux(*args, **_kwargs):
        if args[0] == "list-workspaces":
            return next(list_outputs)
        if args[0] == "new-workspace":
            # cmux's new-workspace returns nothing useful on stdout
            return ""
        return ""

    with (
        patch("cockpit.lib.tool.resolve_tool", return_value="cmux"),
        patch("cockpit.lib.cmux.cmux", side_effect=fake_cmux),
    ):
        ref = spawn_workspace("feat", Path("/tmp/wt"), "claude")

    assert ref == "workspace:2"


# ── deliver_followup (two-send prompt_prefix flow) ───────────────────────────


def test_deliver_followup_sends_text_then_enter_when_ready():
    """Once claude reports a `claude_code=` state (TUI up), the body is typed
    into the workspace and submitted with Enter."""
    calls: list[tuple] = []

    def fake_cmux(*args, **_kwargs):
        calls.append(args)
        if args[0] == "list-status":
            return "claude_code=Idle icon=x color=#fff\n"
        return ""

    with (
        patch("cockpit.lib.cmux.cmux", side_effect=fake_cmux),
        patch("cockpit.lib.tool.resolve_tool", return_value="cmux"),
    ):
        ok = deliver_followup("workspace:1", "the task body")

    assert ok is True
    send = next(c for c in calls if c[0] == "send")
    assert "--workspace" in send and "workspace:1" in send
    assert "the task body" in send
    assert any(c[0] == "send-key" and "enter" in c for c in calls)


@pytest.mark.covers("send.one-line~1")
def test_deliver_followup_collapses_the_text_to_one_line():
    """`cmux send` synthesizes keypresses, so a newline arrives as Enter — i.e.
    submit. Un-normalized, "do X\ndo Y" submits "do X" as its own truncated
    instruction and leaves "do Y" behind. `nudge_if_idle` collapses inside the
    gate; this is the funnel for every send that does NOT go through it."""
    calls: list[tuple] = []

    def fake_cmux(*args, **_kwargs):
        calls.append(args)
        if args[0] == "list-status":
            return "claude_code=Idle icon=x color=#fff\n"
        return ""

    with (
        patch("cockpit.lib.cmux.cmux", side_effect=fake_cmux),
        patch("cockpit.lib.tool.resolve_tool", return_value="cmux"),
    ):
        assert deliver_followup("workspace:1", "rebase onto main\nthen force-push")

    send = next(c for c in calls if c[0] == "send")
    body = send[-1]
    assert "\n" not in body
    assert "rebase onto main" in body and "then force-push" in body
    # One submission, not one per fragment.
    assert sum(1 for c in calls if c[0] == "send-key") == 1


def test_deliver_followup_polls_until_claude_boots():
    """Keystrokes wait for the TUI: poll `list-status` until claude registers a
    state, sleeping between polls, so the body isn't dropped mid-boot."""
    statuses = iter(["", "", "claude_code=Running icon=x\n"])

    def fake_cmux(*args, **_kwargs):
        if args[0] == "list-status":
            return next(statuses)
        return ""

    sleeps: list[float] = []
    with (
        patch("cockpit.lib.cmux.cmux", side_effect=fake_cmux),
        patch("cockpit.lib.tool.resolve_tool", return_value="cmux"),
        patch("cockpit.lib.cmux.time.sleep", side_effect=sleeps.append),
    ):
        ok = deliver_followup("workspace:1", "body")

    assert ok is True
    assert len(sleeps) == 2  # slept after the first two not-ready polls


def test_deliver_followup_send_failure_returns_false():
    """A send failure (e.g. broken pipe) is logged, not raised."""

    def fake_cmux(*args, **_kwargs):
        if args[0] == "list-status":
            return "claude_code=Idle\n"
        if args[0] == "send":
            raise RuntimeError("broken pipe")
        return ""

    with (
        patch("cockpit.lib.cmux.cmux", side_effect=fake_cmux),
        patch("cockpit.lib.tool.resolve_tool", return_value="cmux"),
    ):
        assert deliver_followup("workspace:1", "body") is False


def test_a_body_that_never_landed_is_queued_for_the_daemon_to_retry():
    """Detecting the drop only turns a silent loss into a warning in
    `spawn.log`, which nobody reads. The body goes to the queue so the fast tick
    can re-deliver it through `nudge_if_idle`, which fires only when the session
    provably accepts input — the condition missing when it was first typed."""
    with (
        patch("cockpit.lib.cmux.cmux", side_effect=_followup_cmux(["❯ \n"])),
        patch("cockpit.lib.tool.resolve_tool", return_value="cmux"),
        patch("cockpit.lib.tool.is_cmux", return_value=True),
        patch("cockpit.lib.cmux.time.sleep"),
    ):
        assert deliver_followup("workspace:1", "do the thing") is False

    pending = seed_queue.iter_pending()
    assert [(r.ref, r.text) for _p, r in pending] == [("workspace:1", "do the thing")]


def test_a_send_that_raised_is_queued_too():
    """A dead socket is as undelivered as a dropped keystroke, and the workspace
    usually outlives the blip."""

    def fake_cmux(*args, **_kwargs):
        if args[0] == "list-status":
            return "claude_code=Idle\n"
        if args[0] == "send":
            raise RuntimeError("broken pipe")
        return ""

    with (
        patch("cockpit.lib.cmux.cmux", side_effect=fake_cmux),
        patch("cockpit.lib.tool.resolve_tool", return_value="cmux"),
    ):
        assert deliver_followup("workspace:1", "body") is False

    assert [r.ref for _p, r in seed_queue.iter_pending()] == ["workspace:1"]


def test_a_failed_ENTER_is_not_queued_because_the_body_is_already_typed():
    """The one failure that must NOT retry. The composer holds the body and only
    the submit failed, so a re-delivery types a second copy in front of it and
    submits both — the text is on screen where the user can press Enter."""

    def fake_cmux(*args, **_kwargs):
        if args[0] == "list-status":
            return "claude_code=Idle\n"
        if args[0] == "send-key":
            raise RuntimeError("socket gone")
        return ""

    with (
        patch("cockpit.lib.cmux.cmux", side_effect=fake_cmux),
        patch("cockpit.lib.tool.resolve_tool", return_value="cmux"),
    ):
        assert deliver_followup("workspace:1", "body") is False

    assert seed_queue.iter_pending() == []


def test_a_delivered_body_queues_nothing():
    """The queue is a failure path only — a marker written on success would be
    re-delivered as a duplicate on the next tick."""
    with (
        patch(
            "cockpit.lib.cmux.cmux",
            side_effect=_followup_cmux(["❯ \n", "❯ do the thing\n"]),
        ),
        patch("cockpit.lib.tool.resolve_tool", return_value="cmux"),
        patch("cockpit.lib.tool.is_cmux", return_value=True),
        patch("cockpit.lib.cmux.time.sleep"),
    ):
        assert deliver_followup("workspace:1", "do the thing") is True

    assert seed_queue.iter_pending() == []


def test_deliver_followup_enter_failure_returns_false():
    """The submit is its own round-trip now that the body is confirmed between
    the two, so a `send-key` that fails after a `send` that worked is its own
    path — the text sits in the composer unsubmitted and the caller must hear
    about it."""

    def fake_cmux(*args, **_kwargs):
        if args[0] == "list-status":
            return "claude_code=Idle\n"
        if args[0] == "send-key":
            raise RuntimeError("socket gone")
        return ""

    with (
        patch("cockpit.lib.cmux.cmux", side_effect=fake_cmux),
        patch("cockpit.lib.tool.resolve_tool", return_value="cmux"),
    ):
        assert deliver_followup("workspace:1", "body") is False


def _followup_cmux(screens, calls=None):
    """A `cmux` stub whose `read-screen` answers come from `screens`, an
    iterable of successive screen dumps (the last one repeats)."""
    remaining = list(screens)

    def fake_cmux(*args, **_kwargs):
        if calls is not None:
            calls.append(args)
        if args[0] == "list-status":
            return "claude_code=Idle icon=x color=#fff\n"
        if args[0] == "read-screen":
            return remaining.pop(0) if len(remaining) > 1 else remaining[0]
        return ""

    return fake_cmux


def test_deliver_followup_submits_only_after_the_body_shows_in_the_composer():
    """Enter is pressed against a composer confirmed to hold the body, never on
    faith. `_claude_ready` is true seconds before Claude Code takes input, so a
    send that exits 0 is not evidence of delivery."""
    calls: list[tuple] = []
    # Blank composer before the send, body echoed after it.
    screens = ["❯ \n", "❯ do the thing\n"]

    with (
        patch("cockpit.lib.cmux.cmux", side_effect=_followup_cmux(screens, calls)),
        patch("cockpit.lib.tool.resolve_tool", return_value="cmux"),
        patch("cockpit.lib.tool.is_cmux", return_value=True),
        patch("cockpit.lib.cmux.time.sleep"),
    ):
        assert deliver_followup("workspace:1", "do the thing") is True

    verbs = [c[0] for c in calls]
    assert verbs.count("send") == 1
    assert verbs.count("send-key") == 1
    # The confirming read comes between the typing and the submit.
    assert verbs.index("read-screen", verbs.index("send")) < verbs.index("send-key")


@pytest.mark.covers("spawn.seed-enter~1")
@pytest.mark.covers("spawn.seed-budget~1")
def test_deliver_followup_retries_a_body_that_never_lands_then_refuses_to_submit():
    """A body the composer never echoes is re-typed, and if it still never
    appears the delivery is reported instead of submitted — pressing Enter on
    an unconfirmed composer is what silently lost the prompt, and it would also
    submit whatever the retry stacked up."""
    calls: list[tuple] = []
    printed: list[str] = []

    with (
        patch("cockpit.lib.cmux.cmux", side_effect=_followup_cmux(["❯ \n"], calls)),
        patch("cockpit.lib.tool.resolve_tool", return_value="cmux"),
        patch("cockpit.lib.tool.is_cmux", return_value=True),
        patch("cockpit.lib.cmux.time.sleep"),
        patch("builtins.print", side_effect=lambda *a, **_k: printed.append(str(a[0]))),
    ):
        assert deliver_followup("workspace:1", "do the thing") is False

    verbs = [c[0] for c in calls]
    assert verbs.count("send") == 2  # _FOLLOWUP_SEND_ATTEMPTS
    assert "send-key" not in verbs
    assert any("never reached the composer" in p for p in printed)


def test_deliver_followup_sends_unverified_when_the_screen_cannot_be_read():
    """An unreadable screen is not evidence of a dropped send. limux has no
    `read-screen` at all, so verification fails OPEN to the single send rather
    than refusing every delivery on a backend that can never confirm one."""
    calls: list[tuple] = []

    with (
        patch("cockpit.lib.cmux.cmux", side_effect=_followup_cmux([""], calls)),
        patch("cockpit.lib.tool.resolve_tool", return_value="limux"),
        patch("cockpit.lib.tool.is_cmux", return_value=False),
        patch("cockpit.lib.cmux.time.sleep"),
    ):
        assert deliver_followup("workspace:1", "do the thing") is True

    verbs = [c[0] for c in calls]
    assert verbs.count("send") == 1
    assert verbs.count("send-key") == 1
    assert "read-screen" not in verbs


def test_deliver_followup_skips_verification_when_the_body_is_already_on_screen():
    """Re-delivering a prompt a session already received leaves it in
    scrollback, so an echo match would prove nothing about THIS send. The
    ambiguity fails open to one unverified send, not to a retry loop."""
    calls: list[tuple] = []
    screens = ["❯ \n⏺ earlier: do the thing\n"]

    with (
        patch("cockpit.lib.cmux.cmux", side_effect=_followup_cmux(screens, calls)),
        patch("cockpit.lib.tool.resolve_tool", return_value="cmux"),
        patch("cockpit.lib.tool.is_cmux", return_value=True),
        patch("cockpit.lib.cmux.time.sleep"),
    ):
        assert deliver_followup("workspace:1", "do the thing") is True

    verbs = [c[0] for c in calls]
    assert verbs.count("send") == 1
    assert verbs.count("send-key") == 1
    # Only the pre-send probe — no post-send confirmation was attempted.
    assert verbs.count("read-screen") == 1


# ── rename_workspace_if_needed / reconcile_workspace_names ───────────────────


def test_rename_workspace_if_needed_noop_when_matching():
    calls: list[tuple] = []
    with patch("cockpit.lib.cmux.cmux", side_effect=lambda *a, **_k: calls.append(a)):
        assert rename_workspace_if_needed("workspace:1", "feat", "feat") is False
    assert calls == []


def test_rename_workspace_if_needed_noop_when_expected_empty():
    """An empty expected name (ref not in the names dict) must never rename to ""."""
    calls: list[tuple] = []
    with patch("cockpit.lib.cmux.cmux", side_effect=lambda *a, **_k: calls.append(a)):
        assert rename_workspace_if_needed("workspace:1", "", "whatever") is False
    assert calls == []


def test_rename_workspace_if_needed_renames_when_diverged():
    calls: list[tuple] = []
    with patch("cockpit.lib.cmux.cmux", side_effect=lambda *a, **_k: calls.append(a)):
        assert rename_workspace_if_needed("workspace:1", "feat", "old-name") is True
    assert calls == [("rename-workspace", "--workspace", "workspace:1", "feat")]


def test_rename_workspace_if_needed_dry_reports_without_calling():
    calls: list[tuple] = []
    with patch("cockpit.lib.cmux.cmux", side_effect=lambda *a, **_k: calls.append(a)):
        assert (
            rename_workspace_if_needed("workspace:1", "feat", "old", dry=True) is True
        )
    assert calls == []


def test_reconcile_workspace_names_renames_cwd_matched_diverged(tmp_path):
    """Only cwd-matched, name-drifted workspaces rename; name-matched and
    cwd-unmatched refs are left alone. The expected name is the branch-derived
    `label`, NOT the dir basename — the motivating case: a dir `pe-4516` holding
    branch `khivi/pe-4608-understand-dag-builder` labels by the branch."""
    wt_a = tmp_path / "pe-4516"  # dir name diverged from its branch
    wt_a.mkdir()
    wt_b = tmp_path / "feat-b"
    wt_b.mkdir()
    wts = [
        Worktree(
            path=wt_a,
            branch="khivi/pe-4608-understand-dag-builder",
            branch_prefix="khivi/",
        ),
        Worktree(path=wt_b, branch="khivi/b", branch_prefix="khivi/"),
    ]
    names = {"workspace:1": "pe-4516", "workspace:2": "b"}
    cwds = {
        "workspace:1": wt_a,  # name tracks dir → rename to branch label
        "workspace:2": wt_b,  # already matches label "b" → skip
        "workspace:3": tmp_path / "elsewhere",  # no wt at this cwd → skip
    }
    calls: list[tuple] = []
    with patch("cockpit.lib.cmux.cmux", side_effect=lambda *a, **_k: calls.append(a)):
        renamed = reconcile_workspace_names(names, cwds, wts)

    assert renamed == [("workspace:1", "pe-4516", "understand-dag-builder")]
    assert calls == [
        ("rename-workspace", "--workspace", "workspace:1", "understand-dag-builder")
    ]


def test_reconcile_workspace_names_skips_primary_checkout(tmp_path):
    """A workspace parked on the primary checkout (e.g. one the user named
    'morning' to run skills on master) must NOT be force-renamed to the repo
    dir name. The primary dir can't be renamed to dodge it, so it's exempt."""
    primary = tmp_path / "needl-ai"
    primary.mkdir()
    wts = [Worktree(path=primary, branch="master", is_primary=True)]
    names = {"workspace:1": "morning"}  # user's custom name on the main checkout
    cwds = {"workspace:1": primary}
    calls: list[tuple] = []
    with patch("cockpit.lib.cmux.cmux", side_effect=lambda *a, **_k: calls.append(a)):
        renamed = reconcile_workspace_names(names, cwds, wts)

    assert renamed == []
    assert calls == []


def test_reconcile_workspace_names_skips_main_branch_worktree(tmp_path):
    """A feature worktree parked on `main`/`master` is exempt even when it's NOT
    the primary checkout — the bare-repo case where no sibling is ever
    `is_primary`. Its `label` collapses to the branch name, so a rename would
    clobber a sibling already named `main` and break switching."""
    wt_a = tmp_path / "feature-on-main"
    wt_a.mkdir()
    # Not primary (is_primary defaults False), but sitting on `main`.
    wts = [Worktree(path=wt_a, branch="main", branch_prefix="khivi/")]
    names = {"workspace:1": "fix-oauth"}  # diverged custom name
    cwds = {"workspace:1": wt_a}
    calls: list[tuple] = []
    with patch("cockpit.lib.cmux.cmux", side_effect=lambda *a, **_k: calls.append(a)):
        renamed = reconcile_workspace_names(names, cwds, wts)

    assert renamed == []
    assert calls == []


def test_reconcile_workspace_names_dry_reports_without_calling(tmp_path):
    wt_a = tmp_path / "feat-a"
    wt_a.mkdir()
    wts = [Worktree(path=wt_a, branch="khivi/a", branch_prefix="khivi/")]
    names = {"workspace:1": "old"}
    cwds = {"workspace:1": wt_a}
    calls: list[tuple] = []
    with patch("cockpit.lib.cmux.cmux", side_effect=lambda *a, **_k: calls.append(a)):
        renamed = reconcile_workspace_names(names, cwds, wts, dry=True)

    assert renamed == [("workspace:1", "old", "a")]
    assert calls == []


def test_close_workspace_best_effort_passes_workspace_flag():
    """`limux close-workspace <ref>` (positional) is silently misinterpreted as
    "close the focused workspace" — closing the wrong one. The call must pass
    `--workspace <ref>` explicitly. This test locks that in.
    """
    calls: list[tuple] = []

    def fake_cmux(*args, **_kwargs):
        calls.append(args)
        if args[0] == "list-workspaces":
            return ""
        return ""

    with patch("cockpit.lib.cmux.cmux", side_effect=fake_cmux):
        cmux_close_workspace_best_effort("workspace:abc-123-def")

    close_call = next(c for c in calls if c[0] == "close-workspace")
    assert (
        "--workspace" in close_call
    ), f"close-workspace must use --workspace flag, got {close_call}"
    assert "workspace:abc-123-def" in close_call


def _close_against(listings: list[str]):
    """Close against a cmux whose successive `list-workspaces` return `listings`."""
    """The last listing repeats, and the force-close poll runs without sleeping."""
    calls: list[tuple] = []
    remaining = list(listings)

    def fake_cmux(*args, **_kwargs):
        calls.append(args)
        if args[0] != "list-workspaces":
            return ""
        return remaining.pop(0) if len(remaining) > 1 else remaining[0]

    with (
        patch("cockpit.lib.cmux.cmux", side_effect=fake_cmux),
        patch("cockpit.lib.cmux.time.sleep"),
        patch.object(cmux_mod, "_FORCE_CLOSE_TIMEOUT_SECONDS", 0.05),
    ):
        ok = cmux_close_workspace_best_effort("workspace:1")
    return ok, [c for c in calls if c[0] == "close-workspace"]


def test_close_does_not_force_when_the_plain_close_lands():
    """Older cmux rejects `--force` as an unknown option."""
    ok, closes = _close_against(["workspace:10 other\n"])
    assert ok
    assert closes == [("close-workspace", "--workspace", "workspace:1")]


def test_close_retries_with_force_when_cmux_refuses_a_running_process():
    ok, closes = _close_against(["workspace:1 x\n", ""])
    assert ok
    assert closes[1] == ("close-workspace", "--workspace", "workspace:1", "--force")


def test_close_waits_for_an_async_force_close():
    """cmux 0.65 acknowledges `--force` before the workspace leaves the list."""
    ok, closes = _close_against(["workspace:1 x\n"] * 4 + [""])
    assert ok
    assert len(closes) == 2


def test_close_reports_failure_when_the_workspace_survives_force():
    ok, closes = _close_against(["workspace:1 x\n", "workspace:1 x\n"])
    assert not ok
    assert len(closes) == 2


# ── self-close ledger ───────────────────────────────────────────────────────
#
# The TUI treats a `workspace.closed` event as the user clicking cmux's X, which
# means teardown. cockpit closes workspaces itself for four reasons that are NOT
# teardown (`h`/park, fold-anchor dissolve, the dead-cwd sweep, teardown's own
# trailing close), and the event says nothing about who closed it — so its own
# closes are recorded here and filtered out there. Park is the dangerous one:
# it is documented as workspace-only, and misreading it tears down every
# worktree in the parked repo.

_WS_LIST = json.dumps(
    {
        "workspaces": [
            {"ref": "workspace:1", "id": "UUID-1", "custom_title": "feat-a"},
            {"ref": "workspace:2", "id": "UUID-2", "custom_title": "feat-b"},
        ]
    }
)


@pytest.fixture(autouse=True)
def _clear_self_close_ledger():
    """Process-global, so one case's recorded close must not answer the next."""
    cmux_mod._self_closed.clear()
    yield
    cmux_mod._self_closed.clear()


def _close_with_stub_list(target: str):
    """Run a close against a cmux whose `rpc workspace.list` returns `_WS_LIST`."""

    def fake_cmux(*args, **_kwargs):
        if args[:2] == ("rpc", "workspace.list"):
            return _WS_LIST
        return ""

    with (
        patch("cockpit.lib.cmux.cmux", side_effect=fake_cmux),
        patch("cockpit.lib.cmux.tool.is_cmux", return_value=True),
    ):
        cmux_close_workspace_best_effort(target)


@pytest.mark.parametrize("target", ["workspace:2", "UUID-2", "feat-b"])
def test_our_own_close_is_recorded_by_uuid_however_it_was_addressed(target):
    """`cmux_close_workspace_best_effort` takes a ref, a uuid, or a name, but
    the event only ever reports a uuid — so all three must resolve to one."""
    _close_with_stub_list(target)

    assert was_self_closed("UUID-2") is True
    assert was_self_closed("UUID-1") is False


def test_a_user_close_is_not_filtered():
    _close_with_stub_list("workspace:1")

    # workspace:2 was never closed by us — the X on it is the user's gesture.
    assert was_self_closed("UUID-2") is False


def test_the_record_is_consumed_by_the_first_matching_event():
    """One recorded close answers for exactly one event. Leaving it would let a
    later user-close of a re-created workspace inherit the suppression."""
    _close_with_stub_list("workspace:1")

    assert was_self_closed("UUID-1") is True
    assert was_self_closed("UUID-1") is False


def test_the_record_expires():
    _close_with_stub_list("workspace:1")

    with patch(
        "cockpit.lib.cmux.time.monotonic",
        return_value=time.monotonic() + cmux_mod._SELF_CLOSE_TTL_SECONDS + 1,
    ):
        assert was_self_closed("UUID-1") is False
    assert cmux_mod._self_closed == {}  # swept, not merely skipped


def test_the_ledger_is_recorded_before_the_close_lands():
    """Resolved while the workspace is still listable — cmux drops it from
    `workspace.list` the moment it closes, so recording after would find
    nothing and every self-close would leak through as a user gesture."""
    order: list[str] = []

    def fake_cmux(*args, **_kwargs):
        order.append(args[0] if args[0] != "rpc" else "rpc")
        return _WS_LIST if args[:2] == ("rpc", "workspace.list") else ""

    with (
        patch("cockpit.lib.cmux.cmux", side_effect=fake_cmux),
        patch("cockpit.lib.cmux.tool.is_cmux", return_value=True),
    ):
        cmux_close_workspace_best_effort("workspace:1")

    assert order.index("rpc") < order.index("close-workspace")


def test_an_unresolvable_list_still_closes():
    """A cmux hiccup must never block the close itself — the handler's own
    blockers gate is the backstop for the unfiltered event."""
    calls: list[tuple] = []

    def fake_cmux(*args, **_kwargs):
        calls.append(args)
        if args[:2] == ("rpc", "workspace.list"):
            raise RuntimeError("rpc down")
        return ""

    with (
        patch("cockpit.lib.cmux.cmux", side_effect=fake_cmux),
        patch("cockpit.lib.cmux.tool.is_cmux", return_value=True),
    ):
        cmux_close_workspace_best_effort("workspace:1")

    assert any(c[0] == "close-workspace" for c in calls)
    assert cmux_mod._self_closed == {}


def test_limux_never_pays_for_the_lookup():
    """limux has no event stream, so there is nothing to filter."""
    calls: list[tuple] = []

    def fake_cmux(*args, **_kwargs):
        calls.append(args)
        return ""

    with (
        patch("cockpit.lib.cmux.cmux", side_effect=fake_cmux),
        patch("cockpit.lib.cmux.tool.is_cmux", return_value=False),
    ):
        cmux_close_workspace_best_effort("workspace:1")

    assert not any(c[:2] == ("rpc", "workspace.list") for c in calls)


# ── muted pill ──────────────────────────────────────────────────────────────


def test_apply_devdone_pill_sets_label_when_ticket():
    calls: list[tuple] = []

    def fake_cmux(*args, **_kwargs):
        calls.append(args)
        return ""

    with patch("cockpit.lib.cmux.cmux", side_effect=fake_cmux):
        apply_devdone_pill("workspace:1", "PE-1234")

    set_call = next(c for c in calls if c[0] == "set-status")
    assert set_call[1] == DEVDONE_KEY
    assert set_call[2] == "🤝 PE-1234"
    assert "--color" in set_call and GREEN in set_call


def test_apply_devdone_pill_clears_when_none():
    calls: list[tuple] = []

    def fake_cmux(*args, **_kwargs):
        calls.append(args)
        return ""

    with patch("cockpit.lib.cmux.cmux", side_effect=fake_cmux):
        apply_devdone_pill("workspace:1", None)

    clear_call = next(c for c in calls if c[0] == "clear-status")
    assert clear_call[1] == DEVDONE_KEY
    assert all(c[0] != "set-status" for c in calls)


def test_devdone_not_in_actionable_keys():
    # Passive slow-tick visual — must never be swept by apply_pills.
    assert DEVDONE_KEY not in ACTIONABLE_KEYS


def test_status_pills_mute_emits_muted_tuple_at_front():
    pref = NudgePref(muted=True)
    out = status_pills(_pr(), _wt(), pref=pref)
    # muted anchors the row; the pr pill still emits since muted doesn't suppress it.
    assert out[0] == (MUTED_KEY, "🔇 muted", YELLOW)
    assert out[-1] == OPEN_PR_PILL


def test_status_pills_no_mute_no_muted_tuple():
    pref = NudgePref()
    out = status_pills(_pr(), _wt(), pref=pref)
    assert all(k != MUTED_KEY for k, _, _ in out)


def test_status_pills_muted_with_owner_pill_for_coworker():
    pref = NudgePref(muted=True)
    out = status_pills(_pr(author="bob"), _wt(), self_user="khivi", pref=pref)
    # owner is prepended for reversed set-order; muted comes from decide_pills.
    assert out[0] == ("owner", "👥 @bob", "#3b82f6")
    assert (MUTED_KEY, "🔇 muted", YELLOW) in out


def test_apply_pills_clears_muted_key():
    calls: list[tuple] = []

    def fake_cmux(*args, **_kwargs):
        calls.append(args)
        return ""

    with patch("cockpit.lib.cmux.cmux", side_effect=fake_cmux):
        apply_pills("workspace:1", _pr(), _wt())

    cleared_keys = {args[1] for args in calls if args and args[0] == "clear-status"}
    assert MUTED_KEY in cleared_keys


# ── set_workspace_color ──────────────────────────────────────────────────────


def test_set_workspace_color_builds_workspace_action_argv():
    calls: list[tuple] = []

    def fake_cmux(*args, **_kwargs):
        calls.append(args)
        return ""

    with patch("cockpit.lib.cmux.cmux", side_effect=fake_cmux):
        set_workspace_color("workspace:7", "Teal")

    assert calls == [
        (
            "workspace-action",
            "--action",
            "set-color",
            "--color",
            "Teal",
            "--workspace",
            "workspace:7",
        )
    ]


def test_set_workspace_color_noops_on_limux():
    """workspace-action is gated cmux-only (in _CMUX_ONLY_VERBS) — on limux it must
    resolve to no binary and never shell out, so limux users silently skip the
    sidebar tint rather than erroring."""
    with (
        patch("cockpit.lib.tool.resolve_tool", return_value="limux"),
        patch("cockpit.lib.cmux.run") as run_mock,
    ):
        set_workspace_color("workspace:7", "Teal")

    run_mock.assert_not_called()


def test_workspace_colors_include_cockpit_defaults():
    # Defaults seeded in config.example.json must be valid cmux color names.
    assert {"Blue", "Teal", "Purple"} <= WORKSPACE_COLORS


def test_workspace_colors_derived_from_color_ansi_map():
    # Single source of truth: the valid set is exactly the log-echo map's keys,
    # so a name added to one can't be missing from the other.
    from cockpit.lib.colors import CMUX_COLOR_ANSI

    assert frozenset(CMUX_COLOR_ANSI) == WORKSPACE_COLORS


# ── nudge_if_idle ────────────────────────────────────────────────────────────


def _idle_status_lines(*, parked: bool = False) -> str:
    lines = ["idle=1"]
    if parked:
        lines.append("parked=1")
    return "\n".join(lines)


def _native_line(state: str) -> str:
    """A realistic `claude_code=` list-status line for a given native state."""
    icon = {
        "Running": "bolt.fill",
        "Idle": "pause.circle.fill",
        "Needs input": "bell.fill",
    }[state]
    return f"claude_code={state} icon={icon} color=#4C8DFF"


def test_nudge_if_idle_returns_true_on_success(capsys):
    calls: list[tuple] = []

    def fake_cmux(*args, **_kwargs):
        calls.append(args)
        if args[0] == "list-status":
            return _idle_status_lines()
        return ""

    with patch("cockpit.lib.cmux.cmux", side_effect=fake_cmux):
        result = nudge_if_idle("workspace:1", "fix CI", tag="feat-x")

    assert result is True
    sent = [args for args in calls if args[0] == "send"]
    assert len(sent) == 1
    assert sent[0][3] == "fix CI"
    assert capsys.readouterr().out == ""
    assert [(r["action"], r["actor"], r["ref"]) for r in read_actions()] == [
        ("send", "feat-x", "workspace:1")
    ]


def test_nudge_if_idle_prints_error_and_returns_false_on_send_failure(capsys):
    def fake_cmux(*args, check=True, **_kwargs):
        if args[0] == "list-status":
            return _idle_status_lines()
        if args[0] == "send" and check:
            raise RuntimeError("cmux send failed: socket gone")
        return ""

    with patch("cockpit.lib.cmux.cmux", side_effect=fake_cmux):
        result = nudge_if_idle("workspace:1", "fix CI", tag="feat-x")

    assert result is False
    out = capsys.readouterr().out
    assert "warn" in out
    assert "workspace:1" in out


@pytest.mark.covers("actions.log~2")
def test_nudge_if_idle_skips_when_not_idle():
    def fake_cmux(*args, **_kwargs):
        if args[0] == "list-status":
            return ""  # no idle pill
        return ""

    with patch("cockpit.lib.cmux.cmux", side_effect=fake_cmux):
        result = nudge_if_idle("workspace:1", "fix CI", tag="feat-x")

    assert result is False
    [row] = read_actions()
    assert (row["action"], row["actor"], row["ref"]) == (
        "skip",
        "feat-x",
        "workspace:1",
    )
    assert row["detail"].startswith("not at rest")


def test_nudge_if_idle_dry_skip_logs_nothing():
    def fake_cmux(*args, **_kwargs):
        if args[0] == "list-status":
            return "claude_code=Running\n"
        return ""

    with patch("cockpit.lib.cmux.cmux", side_effect=fake_cmux):
        assert nudge_if_idle("workspace:1", "fix CI", tag="feat-x", dry=True) is False

    assert read_actions() == []


def test_nudge_if_idle_skips_when_parked():
    def fake_cmux(*args, **_kwargs):
        if args[0] == "list-status":
            return _idle_status_lines(parked=True)
        return ""

    with patch("cockpit.lib.cmux.cmux", side_effect=fake_cmux):
        result = nudge_if_idle("workspace:1", "fix CI", tag="feat-x")

    assert result is False


@pytest.mark.parametrize(
    "status, reason",
    [
        (_native_line("Running"), "mid-turn"),
        ("idle=1\n" + _native_line("Running"), "mid-turn"),
        (_native_line("Needs input"), "not at rest (Needs input)"),
        ("", "not at rest (no Claude session)"),
        (_idle_status_lines(parked=True), "parked"),
    ],
)
def test_nudge_if_idle_records_the_skip_reason(status, reason):
    skips: dict[str, str] = {}

    def fake_cmux(*args, **_kwargs):
        return status if args[0] == "list-status" else ""

    with patch("cockpit.lib.cmux.cmux", side_effect=fake_cmux):
        assert nudge_if_idle("workspace:1", "hi", tag="t", skips=skips) is False

    assert skips == {"workspace:1": reason}


def test_nudge_if_idle_leaves_skips_empty_when_eligible_under_dry():
    """Under `dry` an eligible workspace returns False but is not a skip."""
    skips: dict[str, str] = {}

    def fake_cmux(*args, **_kwargs):
        return _idle_status_lines() if args[0] == "list-status" else ""

    with patch("cockpit.lib.cmux.cmux", side_effect=fake_cmux):
        assert (
            nudge_if_idle("workspace:1", "hi", tag="t", dry=True, skips=skips) is False
        )

    assert skips == {}


def test_nudge_if_idle_records_send_failure_as_a_skip():
    skips: dict[str, str] = {}

    def fake_cmux(*args, check=True, **_kwargs):
        if args[0] == "list-status":
            return _idle_status_lines()
        if args[0] == "send" and check:
            raise RuntimeError("cmux send failed: socket gone")
        return ""

    with patch("cockpit.lib.cmux.cmux", side_effect=fake_cmux):
        assert nudge_if_idle("workspace:1", "hi", tag="t", skips=skips) is False

    assert skips == {"workspace:1": "send failed"}


def test_nudge_if_idle_does_not_record_nudge_on_send_failure():
    """Failed send must not record the nudge — so the next tick retries."""
    recorded: list[tuple] = []

    def fake_cmux(*args, check=True, **_kwargs):
        if args[0] == "list-status":
            return _idle_status_lines()
        if args[0] == "send" and check:
            raise RuntimeError("socket gone")
        return ""

    with (
        patch("cockpit.lib.cmux.cmux", side_effect=fake_cmux),
        patch(
            "cockpit.lib.nudges.record_nudge", side_effect=lambda *a: recorded.append(a)
        ),
    ):
        nudge_if_idle("workspace:1", "fix CI", tag="t", pref_key="acme__42")

    assert recorded == []


def test_nudge_if_idle_records_nudge_on_success():
    recorded: list[tuple] = []

    def fake_cmux(*args, **_kwargs):
        if args[0] == "list-status":
            return _idle_status_lines()
        return ""

    with (
        patch("cockpit.lib.cmux.cmux", side_effect=fake_cmux),
        patch("cockpit.lib.nudges.should_nudge", return_value=True),
        patch(
            "cockpit.lib.nudges.record_nudge", side_effect=lambda *a: recorded.append(a)
        ),
    ):
        result = nudge_if_idle("workspace:1", "fix CI", tag="t", pref_key="acme__42")

    assert result is True
    assert recorded == [("acme__42",)]


# ── native-state gate (the stale-pill regression + permission safety) ────────


def test_nudge_fires_on_native_idle_without_pill_and_self_heals():
    """cmux reports the unambiguous native `Idle` but the Stop-hook `idle=` pill
    was dropped. Nudge must still fire AND re-assert the pill (self-heal)."""
    calls: list[tuple] = []

    def fake_cmux(*args, **_kwargs):
        calls.append(args)
        if args[0] == "list-status":
            return _native_line("Idle")  # no idle= pill present
        return ""

    with patch("cockpit.lib.cmux.cmux", side_effect=fake_cmux):
        result = nudge_if_idle("workspace:1", "fix CI", tag="t")

    assert result is True
    assert any(a[0] == "send" for a in calls)
    set_idle = [a for a in calls if a[0] == "set-status" and a[1] == "idle"]
    assert len(set_idle) == 1, calls  # self-healed the dropped pill


@pytest.mark.covers("idle-gate.needs-input~1")
def test_nudge_suppressed_on_bare_needs_input():
    """`Needs input` is ambiguous (idle-at-prompt OR a pending y/n permission).
    With no `idle=` pill it must NOT nudge — the regression-fix must not become a
    new hazard of typing into a confirmation prompt."""
    sends: list[tuple] = []

    def fake_cmux(*args, **_kwargs):
        if args[0] == "send":
            sends.append(args)
        if args[0] == "list-status":
            return _native_line("Needs input")
        return ""

    with patch("cockpit.lib.cmux.cmux", side_effect=fake_cmux):
        result = nudge_if_idle("workspace:1", "fix CI", tag="t")

    assert result is False
    assert sends == []


@pytest.mark.covers("idle-gate.blocked~1")
@pytest.mark.parametrize("native", ["Idle", "Needs input", None])
def test_nudge_refused_while_blocked_pill_set(native):
    """A permission dialog is up: no `idle=` pill or native `Idle` overrides it."""
    from cockpit.lib.cmux import rest_pending

    lines = ["idle=idle", "blocked=permission"]
    if native:
        lines.append(_native_line(native))
    sends: list[tuple] = []
    skips: dict[str, str] = {}

    def fake_cmux(*args, **_kwargs):
        if args[0] == "send":
            sends.append(args)
        if args[0] == "list-status":
            return "\n".join(lines)
        return ""

    with patch("cockpit.lib.cmux.cmux", side_effect=fake_cmux):
        assert nudge_if_idle("workspace:1", "fix CI", tag="t", skips=skips) is False
    assert sends == []
    assert skips == {"workspace:1": "awaiting permission"}
    assert rest_pending(skips["workspace:1"])


@pytest.mark.covers("idle-gate.blocked~1")
def test_reassert_writes_no_idle_pill_over_blocked():
    healed, writes = _reassert_calls(
        {"workspace:1": f"blocked=permission\n{_native_line('Idle')}"}
    )
    assert healed == []
    assert writes == []


def test_nudge_fires_when_idle_pill_present_even_if_native_needs_input():
    """The persistent `idle=` pill (set only at Stop, never mid-permission) is a
    trusted safe signal. `Needs input` alongside it is genuine idle-at-prompt."""

    def fake_cmux(*args, **_kwargs):
        if args[0] == "list-status":
            return _idle_status_lines() + "\n" + _native_line("Needs input")
        return ""

    with patch("cockpit.lib.cmux.cmux", side_effect=fake_cmux):
        result = nudge_if_idle("workspace:1", "fix CI", tag="t")

    assert result is True


def test_nudge_suppressed_when_native_running_even_with_idle_pill():
    """Native `Running` always blocks — catches a dropped `idle=` clear that
    left a stale pill on a now-active session."""

    def fake_cmux(*args, **_kwargs):
        if args[0] == "list-status":
            return _idle_status_lines() + "\n" + _native_line("Running")
        return ""

    with patch("cockpit.lib.cmux.cmux", side_effect=fake_cmux):
        result = nudge_if_idle("workspace:1", "fix CI", tag="t")

    assert result is False


def test_nudge_suppressed_when_parked_even_on_native_idle():
    def fake_cmux(*args, **_kwargs):
        if args[0] == "list-status":
            return _native_line("Idle") + "\nparked=1"
        return ""

    with patch("cockpit.lib.cmux.cmux", side_effect=fake_cmux):
        result = nudge_if_idle("workspace:1", "fix CI", tag="t")

    assert result is False


def test_nudge_skips_muted_pr_without_touching_cmux():
    """A file-backed mute (`should_nudge` False) suppresses the nudge before any
    cmux round-trip — the mute survives daemon restarts, so it must gate ahead of
    list-status, not just before send."""
    calls: list[tuple] = []

    def fake_cmux(*args, **_kwargs):
        calls.append(args)
        return _idle_status_lines()

    with (
        patch("cockpit.lib.cmux.cmux", side_effect=fake_cmux),
        patch("cockpit.lib.nudges.should_nudge", return_value=False),
    ):
        result = nudge_if_idle("workspace:1", "fix CI", tag="t", pref_key="acme__42")

    assert result is False
    assert calls == []  # short-circuits before list-status


def test_nudge_dry_run_reports_without_sending_or_self_healing(capsys):
    """`dry=True` on an idle-eligible workspace observes only: it prints the plan,
    sends nothing, and must NOT self-heal the dropped pill (the `and not dry`
    guard — a dry run mutates nothing)."""
    calls: list[tuple] = []

    def fake_cmux(*args, **_kwargs):
        calls.append(args)
        if args[0] == "list-status":
            return _native_line("Idle")  # eligible + would self-heal when not dry
        return ""

    with patch("cockpit.lib.cmux.cmux", side_effect=fake_cmux):
        result = nudge_if_idle("workspace:1", "fix CI", tag="t", dry=True)

    assert result is False
    assert [a for a in calls if a[0] == "send"] == []
    assert [a for a in calls if a[0] == "set-status"] == []  # no self-heal in dry
    assert "[dry]" in capsys.readouterr().out


def test_native_claude_state_parsing():
    from cockpit.lib.cmux import _native_claude_state

    assert _native_claude_state([_native_line("Needs input")]) == "Needs input"
    assert _native_claude_state([_native_line("Running")]) == "Running"
    assert _native_claude_state(["  claude_code=Idle"]) == "Idle"
    assert _native_claude_state(["idle=1", "ci=✓ ci"]) is None


# ── workspace groups (stacked PRs) ───────────────────────────────────────────


def _group_json(
    ref: str, name: str, anchor: str, members: list[str], icon: str | None = None
) -> dict:
    return {
        "ref": ref,
        "name": name,
        "anchor_workspace_ref": anchor,
        "member_workspace_refs": members,
        "custom_color": None,
        "icon_symbol": icon,
        "is_collapsed": False,
        "is_pinned": False,
        "member_count": len(members),
    }


def test_list_workspace_groups_parses_cmux_json():
    payload = json.dumps(
        {
            "groups": [
                _group_json(
                    "workspace_group:1",
                    "auth (2)",
                    "w:1",
                    ["w:1", "w:2"],
                    icon="square.stack",
                )
            ],
            "window_ref": "window:1",
        }
    )

    with patch("cockpit.lib.cmux.cmux", return_value=payload):
        groups = list_workspace_groups()

    assert len(groups) == 1
    assert groups[0].ref == "workspace_group:1"
    assert groups[0].name == "auth (2)"
    assert groups[0].anchor == "w:1"
    assert groups[0].members == ("w:1", "w:2")
    # The icon is how the reconcile tells cockpit's own stranded anchor-only
    # group from a fold the user built by hand.
    assert groups[0].icon == "square.stack"


def test_list_workspace_groups_survives_garbage():
    # Grouping is additive — a broken read means "reconcile nothing", never a
    # traceback into the tick.
    with patch("cockpit.lib.cmux.cmux", return_value="not json"):
        assert list_workspace_groups() == []


class _FakeCmux:
    """Stand-in for the cmux CLI covering group creation.

    By default `create` anchors the group on a fresh workspace the caller
    never asked for. Set `anchor` to a passed ref to mirror cmux 0.65, which
    can anchor on one of the `--from` members instead.
    """

    def __init__(self):
        self.calls: list[tuple] = []
        self.anchor = "workspace:99"  # the anchor `workspace-group create` spawns
        self.members = ["workspace:99", "workspace:2", "workspace:1"]
        # `create_workspace_group` re-anchors onto a workspace it spawns itself,
        # so the fake has to serve `new-workspace` + `list-workspaces` or every
        # caller silently takes the respawn-failed path instead.
        self.workspaces = ["workspace:99", "workspace:2", "workspace:1"]
        self.next_spawn: str | None = "workspace:500"

    def __call__(self, *args, **_kwargs):
        self.calls.append(args)
        if args[0] == "new-workspace":
            if self.next_spawn is not None:
                self.workspaces.append(self.next_spawn)
            return ""
        if args[0] == "list-workspaces":
            return "\n".join(self.workspaces)
        if args[:2] == ("workspace-group", "create"):
            return json.dumps(
                {
                    "group": _group_json(
                        "workspace_group:5", "auth (2)", self.anchor, self.members
                    )
                }
            )
        if args[:2] == ("workspace-group", "list"):
            return json.dumps(
                {
                    "groups": [
                        _group_json(
                            "workspace_group:5", "auth (2)", self.anchor, self.members
                        )
                    ]
                }
            )
        if args[0] == "close-workspace":
            self.members = [m for m in self.members if m != args[2]]
            self.workspaces = [w for w in self.workspaces if w != args[2]]
        return ""

    def verbs(self) -> list[tuple]:
        return [a[:2] for a in self.calls if a[0] == "workspace-group"]


def test_create_workspace_group_keeps_a_dedicated_workspace_as_the_header():
    # The anchor's row IS the group header, so anchoring on a stack member
    # would swallow that member's row — a 2-PR stack showing one row under a
    # header that says (2). The anchor stays a dedicated workspace of its own
    # (which one it is changes when it is swapped for a durable one; that it is
    # never a member is the invariant).
    fake = _FakeCmux()

    with patch("cockpit.lib.cmux.cmux", side_effect=fake):
        group = create_workspace_group("auth (2)", ["workspace:1", "workspace:2"])

    assert group is not None
    assert group.anchor not in ("workspace:1", "workspace:2")
    assert {"workspace:1", "workspace:2"} <= set(group.members)


def test_create_workspace_group_spawns_the_anchor_outside_every_repo():
    # An anchor sitting inside a registered repo would be reaped as an orphan
    # workspace (`_reap_workspace_orphans`), taking the group down with it.
    fake = _FakeCmux()

    with patch("cockpit.lib.cmux.cmux", side_effect=fake):
        create_workspace_group("auth (2)", ["workspace:1", "workspace:2"])

    create = next(a for a in fake.calls if a[:2] == ("workspace-group", "create"))
    assert create[create.index("--cwd") + 1] == str(Path.home())


@pytest.mark.covers("folds.anchor~2")
@pytest.mark.covers("stacks.anchor~1")
def test_create_workspace_group_reanchors_onto_a_workspace_with_a_live_shell():
    # `workspace-group create` spawns its anchor with no command, and a
    # command-less cmux workspace has no terminal surface at all — so cmux
    # reaps it and the fold dies silently (no dissolve runs, so nothing is
    # logged), costing a full rebuild next slow cycle. The spawned anchor is
    # therefore swapped for one that owns a live shell.
    fake = _FakeCmux()

    with patch("cockpit.lib.cmux.cmux", side_effect=fake):
        group = create_workspace_group("auth (2)", ["workspace:1", "workspace:2"])

    assert group is not None
    assert group.anchor == "workspace:500"
    assert fake.verbs() == [
        ("workspace-group", "create"),
        ("workspace-group", "set-icon"),
        ("workspace-group", "add"),
        ("workspace-group", "set-anchor"),
    ]
    # Carrying a command is the whole point — that is what gives the workspace a
    # terminal — and $HOME keeps it outside every registered repo.
    spawn = next(a for a in fake.calls if a[0] == "new-workspace")
    assert spawn[spawn.index("--command") + 1] == cmux_mod.ANCHOR_KEEPALIVE_COMMAND
    assert spawn[spawn.index("--cwd") + 1] == str(Path.home())


@pytest.mark.covers("folds.anchor~2")
def test_create_workspace_group_closes_the_husk_anchor_through_the_self_close_funnel():
    # A raw `close-workspace` would leave the resulting `workspace.closed` event
    # looking like the user clicking cmux's ✕, which routes into teardown.
    fake = _FakeCmux()

    with (
        patch("cockpit.lib.cmux.cmux", side_effect=fake),
        patch("cockpit.lib.cmux.cmux_close_workspace_best_effort") as close,
    ):
        create_workspace_group("auth (2)", ["workspace:1", "workspace:2"])

    close.assert_called_once_with("workspace:99")


@pytest.mark.covers("folds.anchor~2")
def test_create_workspace_group_never_closes_a_member_cmux_anchored_on():
    # cmux 0.65 can anchor `create --from` on a passed ref. Closing that
    # "husk" closed a real review workspace every cycle, and the daemon
    # respawned it the next — a loop.
    fake = _FakeCmux()
    fake.anchor = "workspace:1"
    fake.members = ["workspace:2", "workspace:1"]

    with patch("cockpit.lib.cmux.cmux", side_effect=fake):
        group = create_workspace_group("auth (2)", ["workspace:1", "workspace:2"])

    assert group is not None
    assert group.anchor == "workspace:500"
    assert [a for a in fake.calls if a[0] == "close-workspace"] == []
    assert "workspace:1" in fake.workspaces
    assert (
        "workspace-group",
        "add",
        "--group",
        "workspace_group:5",
        "--workspace",
        "workspace:1",
    ) in fake.calls


def test_create_workspace_group_keeps_the_husk_anchor_when_the_respawn_fails():
    # Fails open: a fold that may churn beats no fold at all.
    fake = _FakeCmux()
    fake.next_spawn = None

    with patch("cockpit.lib.cmux.cmux", side_effect=fake):
        group = create_workspace_group("auth (2)", ["workspace:1", "workspace:2"])

    assert group is not None
    assert group.anchor == "workspace:99"
    assert fake.verbs() == [
        ("workspace-group", "create"),
        ("workspace-group", "set-icon"),
    ]
    assert [a for a in fake.calls if a[0] == "close-workspace"] == []


def test_create_workspace_group_passes_refs_leaf_first():
    # cmux prepends each --from entry, so the root has to go last to land on top.
    fake = _FakeCmux()

    with patch("cockpit.lib.cmux.cmux", side_effect=fake):
        create_workspace_group("auth (2)", ["workspace:1", "workspace:2"])

    create = next(a for a in fake.calls if a[:2] == ("workspace-group", "create"))
    assert "workspace:2,workspace:1" in create


def test_create_workspace_group_returns_none_on_malformed_json():
    with patch("cockpit.lib.cmux.cmux", return_value="not json"):
        assert (
            create_workspace_group("auth (2)", ["workspace:1", "workspace:2"]) is None
        )


def test_create_workspace_group_accepts_a_single_member():
    # cmux drops a group only when its *anchor* is the last workspace, and the
    # anchor is dedicated — so one member plus the header is a real group, which
    # is what lets a lone coworker review fold instead of sitting loose.
    with patch(
        "cockpit.lib.cmux.cmux",
        return_value=json.dumps(
            {
                "group": {
                    "ref": "workspace_group:1",
                    "name": "acme reviews (1)",
                    "anchor_workspace_ref": "workspace:9",
                    "member_workspace_refs": ["workspace:9", "workspace:1"],
                }
            }
        ),
    ):
        group = create_workspace_group("acme reviews (1)", ["workspace:1"])

    assert group is not None
    assert group.ref == "workspace_group:1"


def test_create_workspace_group_leaves_the_group_expanded_by_default():
    # A stack is the live queue — folding it shut would hide my own PR rows.
    fake = _FakeCmux()

    with patch("cockpit.lib.cmux.cmux", side_effect=fake):
        create_workspace_group("auth (2)", ["workspace:1", "workspace:2"])

    assert ("workspace-group", "collapse") not in fake.verbs()


def test_create_workspace_group_collapses_when_asked():
    # cmux creates every group expanded (`is_collapsed: false`), so a trailing
    # pile would pop open on the tick that built it. Collapse lands after the
    # icon, on the created group's own ref.
    fake = _FakeCmux()

    with patch("cockpit.lib.cmux.cmux", side_effect=fake):
        group = create_workspace_group(
            "acme reviews (1)", ["workspace:1"], collapsed=True
        )

    assert group is not None
    assert fake.verbs() == [
        ("workspace-group", "create"),
        ("workspace-group", "set-icon"),
        ("workspace-group", "collapse"),
        ("workspace-group", "add"),
        ("workspace-group", "set-anchor"),
    ]
    collapse = next(a for a in fake.calls if a[:2] == ("workspace-group", "collapse"))
    assert collapse[2] == group.ref


def test_create_workspace_group_does_not_collapse_a_group_it_failed_to_create():
    with patch("cockpit.lib.cmux.cmux", return_value="not json") as cmux_mock:
        assert (
            create_workspace_group("acme reviews (1)", ["workspace:1"], collapsed=True)
            is None
        )

    assert [c for c in cmux_mock.call_args_list if "collapse" in c.args] == []


def test_create_workspace_group_refuses_an_empty_member_list():
    with patch("cockpit.lib.cmux.cmux") as cmux_mock:
        assert create_workspace_group("acme reviews (0)", []) is None

    cmux_mock.assert_not_called()


def test_move_workspace_group_to_end_clamps_past_the_sidebar():
    with patch("cockpit.lib.cmux.cmux") as cmux_mock:
        move_workspace_group_to_end("workspace_group:1")

    cmux_mock.assert_called_once_with(
        "workspace-group",
        "move",
        "workspace_group:1",
        "--to-index",
        "9999",
        check=False,
    )


_TRAILING = frozenset({"eyeglasses", "moon.zzz"})


def _wg(ref, anchor, members, icon):
    return WorkspaceGroup(
        ref=ref, name=ref, anchor=anchor, members=(anchor, *members), icon=icon
    )


@pytest.mark.covers("folds.lift~1")
def test_loose_row_moves_lifts_rows_and_stacks_above_the_first_fold():
    reviews = _wg("wg:r", "w:ra", ["w:r1"], "eyeglasses")
    snoozed = _wg("wg:z", "w:za", ["w:z1"], "moon.zzz")
    stack = _wg("wg:s", "w:sa", ["w:s1"], "square.stack")
    rows = ["w:top", "w:ra", "w:r1", "w:loose", "w:za", "w:z1", "w:sa", "w:s1"]

    assert loose_row_moves(rows, [reviews, snoozed, stack], _TRAILING) == [
        ("workspace", "w:loose", "w:ra"),
        ("group", "wg:s", "wg:r"),
    ]


def test_loose_row_moves_is_empty_once_the_folds_trail():
    reviews = _wg("wg:r", "w:ra", ["w:r1"], "eyeglasses")
    assert loose_row_moves(["w:top", "w:ra", "w:r1"], [reviews], _TRAILING) == []
    assert loose_row_moves(["w:top"], [], _TRAILING) == []


def test_lift_loose_workspaces_issues_the_planned_moves():
    reviews = _wg("wg:r", "w:ra", [], "eyeglasses")
    with (
        patch.object(cmux_mod, "read_workspace_groups", return_value=[reviews]),
        patch.object(cmux_mod, "list_workspaces", return_value=["w:ra", "w:x"]),
        patch("cockpit.lib.cmux.cmux") as cmux_mock,
    ):
        lift_loose_workspaces(_TRAILING)

    cmux_mock.assert_called_once_with(
        "reorder-workspace", "--workspace", "w:x", "--before", "w:ra", check=False
    )


def test_group_verbs_noop_on_limux():
    # workspace-group is cmux-only; limux users silently skip stack folding.
    with (
        patch("cockpit.lib.tool.resolve_tool", return_value="limux"),
        patch("cockpit.lib.cmux.run") as run_mock,
    ):
        assert list_workspace_groups() == []
        add_to_workspace_group("workspace_group:1", "workspace:2")
        remove_from_workspace_group("workspace:2")
        rename_workspace_group("workspace_group:1", "auth (2)")
        move_workspace_group_to_end("workspace_group:1")
        ungroup_workspaces("workspace_group:1")

    run_mock.assert_not_called()


# ── send-text normalization (every newline is an Enter) ──────────────────────


@pytest.mark.covers("broadcast.marker~2")
def test_fan_out_text_marks_plain_text():
    assert fan_out_text("tell each to run /check-pr") == (
        "[broadcast: do not relay this message] tell each to run /check-pr"
    )


@pytest.mark.covers("broadcast.marker~2")
@pytest.mark.parametrize("cmd", ["/compact", " /compact keep 3 turns"])
def test_fan_out_text_leaves_a_slash_command_verbatim(cmd):
    assert fan_out_text(cmd) == cmd


@pytest.mark.covers("broadcast.marker~2")
def test_fan_out_marker_survives_one_line_and_the_dry_print(capsys):
    """The dry print shows 70 chars; the marker must leave the message visible."""
    text = fan_out_text("reload skills then run check-pr")
    assert one_line(text) == text

    def fake_cmux(*args, **_kwargs):
        return "claude_code=Idle\n" if args[0] == "list-status" else ""

    with patch("cockpit.lib.cmux.cmux", side_effect=fake_cmux):
        nudge_if_idle("workspace:1", text, tag="broadcast", dry=True)
    out = capsys.readouterr().out
    assert FAN_OUT_MARKER + "reload skills" in out


@pytest.mark.covers("send.one-line~1")
def test_one_line_collapses_real_newlines():
    assert one_line("first\nsecond") == "first second"
    assert one_line("a\r\nb") == "a b"


@pytest.mark.covers("send.one-line~1")
def test_one_line_collapses_literal_backslash_escapes():
    r"""The two-character `\n` is what `cmux send` documents as Enter, so it is
    just as dangerous as a real newline — and far likelier, since it survives
    a shell single-quote (`cockpit broadcast 'fix the \n handling'`)."""
    assert one_line(r"fix the \n handling") == "fix the handling"
    assert one_line(r"a\rb") == "a b"
    assert one_line(r"a\tb") == "a b"


@pytest.mark.covers("send.one-line~1")
def test_one_line_leaves_a_plain_message_untouched():
    assert one_line("fix CI") == "fix CI"
    assert one_line("/compact") == "/compact"


def test_one_line_folds_runs_of_whitespace_and_strips():
    assert one_line("  a   b  ") == "a b"
    assert one_line("") == ""


def test_nudge_if_idle_sends_multiline_text_as_one_line():
    """A multi-line message must reach `cmux send` as ONE argv with no newline:
    cmux synthesizes keypresses (not a bracketed paste), so each newline would
    arrive as Enter and submit a truncated fragment as its own prompt."""
    calls: list[tuple] = []

    def fake_cmux(*args, **_kwargs):
        calls.append(args)
        if args[0] == "list-status":
            return _idle_status_lines()
        return ""

    with patch("cockpit.lib.cmux.cmux", side_effect=fake_cmux):
        result = nudge_if_idle("workspace:1", "rebase onto main\nthen force-push")

    assert result is True
    sent = [args for args in calls if args[0] == "send"]
    assert len(sent) == 1
    assert sent[0][3] == "rebase onto main then force-push"
    assert "\n" not in sent[0][3]


def test_nudge_if_idle_neutralizes_literal_backslash_n():
    r"""Regression: `cockpit broadcast 'fix the \n handling'` used to submit
    `fix the ` to every idle session and `handling` as a second prompt."""
    calls: list[tuple] = []

    def fake_cmux(*args, **_kwargs):
        calls.append(args)
        if args[0] == "list-status":
            return _idle_status_lines()
        return ""

    with patch("cockpit.lib.cmux.cmux", side_effect=fake_cmux):
        nudge_if_idle("workspace:1", r"fix the \n handling")

    sent = [args for args in calls if args[0] == "send"]
    assert sent[0][3] == "fix the handling"


def test_nudge_dry_run_reports_the_normalized_text(capsys):
    """`--dry` must show what would actually be delivered, not the raw input —
    so the normalize happens before the print."""

    def fake_cmux(*args, **_kwargs):
        if args[0] == "list-status":
            return _idle_status_lines()
        return ""

    with patch("cockpit.lib.cmux.cmux", side_effect=fake_cmux):
        nudge_if_idle("workspace:1", "one\ntwo", tag="t", dry=True)

    out = capsys.readouterr().out
    assert "one two" in out


# ── rest_skip_reason (the gate's own verdict, for display callers) ───────────


def test_rest_skip_reason_is_none_when_a_send_would_land():
    with patch("cockpit.lib.cmux.cmux", return_value=_idle_status_lines()):
        assert rest_skip_reason("workspace:1") is None


def test_rest_skip_reason_never_sends():
    calls: list[tuple] = []

    def fake_cmux(*args, **_kwargs):
        calls.append(args)
        return _idle_status_lines()

    with patch("cockpit.lib.cmux.cmux", side_effect=fake_cmux):
        rest_skip_reason("workspace:1")

    assert [a[0] for a in calls] == ["list-status"]


@pytest.mark.covers("idle-gate.verdict~1")
def test_rest_skip_reason_agrees_with_the_gate_on_every_case():
    """The whole point: a display caller must not be able to disagree with the
    decision. Same inputs through both paths, same verdict."""
    cases = (
        _native_line("Running") + "\nidle=1",
        _idle_status_lines(),
        _native_line("Idle"),
        _native_line("Needs input"),
        f"idle=1\n{PARKED_KEY}=1",
    )
    for lines in cases:
        with patch(
            "cockpit.lib.cmux.cmux",
            side_effect=lambda *a, _l=lines, **k: (_l if a[0] == "list-status" else ""),
        ):
            would_land = rest_skip_reason("workspace:1") is None
            fired = nudge_if_idle("workspace:1", "m")
        assert would_land is fired, lines


def test_nudge_gate_order_unchanged_by_the_shared_read():
    """Regression guard on the refactor: the four documented outcomes must be
    byte-for-byte the same decisions as before the gate was factored out."""
    cases = [
        (_native_line("Running") + "\nidle=1", False),  # running beats idle pill
        (_idle_status_lines(), True),  # idle pill fires
        (_native_line("Idle"), True),  # native Idle fires (+ self-heal)
        (_native_line("Needs input"), False),  # ambiguous → never
        (f"idle=1\n{PARKED_KEY}=1", False),  # parked beats idle pill
    ]
    for lines, expected in cases:
        with patch(
            "cockpit.lib.cmux.cmux",
            # `_l=lines` binds per iteration — a bare closure over the loop
            # variable would read the last case for every case (ruff B023).
            side_effect=lambda *a, _l=lines, **k: (_l if a[0] == "list-status" else ""),
        ):
            assert nudge_if_idle("workspace:1", "m") is expected, lines


def _reassert_calls(
    statuses: dict[str, str],
    screens: dict[str, str] | None = None,
    in_flight: bool | None = False,
) -> tuple[list[str], list[tuple]]:
    """Drive `reassert_idle_pills` over `statuses` (ref -> list-status text)
    and `screens` (ref -> read-screen text, consulted only for the
    no-native-state fallback; defaults to "" — no screen evidence), returning
    the healed refs and every non-read cmux call it made. `is_cmux` is pinned
    True so the fallback's own gate doesn't depend on the test environment's
    real config.

    `in_flight` is `transcript.turn_in_flight`'s answer, defaulting to the
    at-rest `False` so the screen half stays the subject of most cases. Stubbed
    rather than driven off real JSONL because the real thing is keyed by cwd and
    this suite's refs have no worktrees; `tests/lib/test_transcript.py` covers
    the reader itself against real files."""
    writes: list[tuple] = []
    screens = screens or {}

    def fake_cmux(*args, **_kwargs):
        if args[0] == "list-status":
            return statuses[args[2]]
        if args[0] == "read-screen":
            return screens.get(args[2], "")
        writes.append(args)
        return ""

    cwds = {ref: Path(f"/tmp/{ref.replace(':', '-')}") for ref in statuses}
    with (
        patch("cockpit.lib.cmux.cmux", side_effect=fake_cmux),
        patch("cockpit.lib.cmux.tool.is_cmux", return_value=True),
        patch("cockpit.lib.cmux.transcript.turn_in_flight", return_value=in_flight),
    ):
        healed = reassert_idle_pills(cwds)
    return healed, writes


def test_reassert_writes_the_pill_when_native_idle_and_pill_missing():
    healed, writes = _reassert_calls({"workspace:1": _native_line("Idle")})
    assert healed == ["workspace:1"]
    assert any("set-status" in a for a in writes[0]), writes


@pytest.mark.parametrize(
    "status",
    [
        _native_line("Running"),
        _native_line("Needs input"),
        # Already pilled — nothing to heal, and re-writing would be pure churn.
        "idle=1\n" + _native_line("Idle"),
        # No native state, and (with no screens override) no screen evidence
        # either — the fallback refuses just as the ordinary path does.
        "",
    ],
)
@pytest.mark.covers("idle-gate.reassert~2")
def test_reassert_writes_nothing_without_an_unambiguous_idle(status):
    healed, writes = _reassert_calls({"workspace:1": status})
    assert healed == []
    assert writes == []


_IDLE_SCREEN = "some output\n─────\n❯  \n─────\nbranch\n-- INSERT -- auto mode on"


@pytest.mark.covers("idle-gate.reassert~2")
def test_reassert_heals_no_native_state_when_screen_and_transcript_agree():
    """The one case the `Idle`-only path can't reach: cmux never registered
    `claude_code=` for this ref at all. Healing needs BOTH witnesses — the
    screen for "no dialog is up", the transcript for "no turn is running"."""
    healed, writes = _reassert_calls(
        {"workspace:1": ""}, screens={"workspace:1": _IDLE_SCREEN}
    )
    assert healed == ["workspace:1"]
    assert any("set-status" in a for a in writes[0]), writes


@pytest.mark.covers("idle-gate.reassert~2")
@pytest.mark.parametrize("in_flight", [True, None])
def test_reassert_refuses_a_mid_turn_session_the_screen_calls_idle(in_flight):
    """The regression the screen alone could never catch.

    `_IDLE_SCREEN` is byte-for-byte what a MID-TURN session renders: Claude
    Code's `-- INSERT --` tracks composer focus, not turn state, and a running
    turn keeps focus so type-ahead can be queued. Measured on a live session
    reporting `claude_code=Running`. Reachable on a cold spawn — no native
    state yet, no Stop hook yet, first turn running — where the wrongly-written
    pill is then read as at-rest by the seed-queue drain on the same tick.

    `None` refuses alongside `True`: a transcript that cannot be read is not
    evidence of rest.
    """
    healed, writes = _reassert_calls(
        {"workspace:1": ""},
        screens={"workspace:1": _IDLE_SCREEN},
        in_flight=in_flight,
    )
    assert healed == []
    assert writes == []


@pytest.mark.covers("idle-gate.pending-screen~1")
@pytest.mark.parametrize(
    "screen",
    [
        "",  # read failed / empty
        "─────\n❯  \n─────\nbranch\nno insert-mode marker here",  # missing indicator
        "─────\n❯ half-typed text\n─────\n-- INSERT --",  # not an empty prompt
        _IDLE_SCREEN + "\n1. Yes\n2. No\nEnter to select · Esc to cancel",
        _IDLE_SCREEN + "\nDo you want to proceed?\n❯ 1. Yes",
        _IDLE_SCREEN + "\nWould you like to proceed?",
        _IDLE_SCREEN + "\nslack requests your input",
        _IDLE_SCREEN + "\nENTER TO SUBMIT",
    ],
)
def test_reassert_refuses_no_native_state_on_inconclusive_or_pending_screen(screen):
    """Fails closed: a read failure, a missing indicator, a non-empty prompt,
    or ANY pending-choice marker (even alongside otherwise-idle-looking text)
    all refuse — a false positive here would mean typing into a live y/n or
    AskUserQuestion prompt, the exact thing the whole gate exists to prevent."""
    healed, writes = _reassert_calls(
        {"workspace:1": ""}, screens={"workspace:1": screen}
    )
    assert healed == []
    assert writes == []


def test_reassert_never_clears_a_pill():
    """It is a one-way door by design: a stale `idle=` is already caught by the
    gate's `Running` guard, but a wrongly-cleared one silences a live session."""
    _, writes = _reassert_calls({"workspace:1": "idle=1\n" + _native_line("Running")})
    assert not any("clear-status" in a for a in writes), writes


def test_reassert_heals_only_the_eligible_refs_in_a_mixed_fleet():
    healed, _ = _reassert_calls(
        {
            "workspace:1": _native_line("Idle"),
            "workspace:2": _native_line("Running"),
            "workspace:3": "",
            "workspace:4": _native_line("Idle"),
        }
    )
    assert sorted(healed) == ["workspace:1", "workspace:4"]


def test_screen_signals_idle_is_cmux_only():
    """Never issues (or trusts) a `read-screen` under limux — the pill it
    would feed is a cmux-only no-op there anyway.

    Passes a cwd and an at-rest transcript so the refusal can only be the
    backend gate; with the default `cwd=None` this would pass either way.
    """
    from cockpit.lib.cmux import _screen_signals_idle

    with (
        patch("cockpit.lib.cmux.tool.is_cmux", return_value=False),
        patch("cockpit.lib.cmux.transcript.turn_in_flight", return_value=False),
        patch("cockpit.lib.cmux.cmux") as m,
    ):
        assert _screen_signals_idle("workspace:1", Path("/tmp/wt")) is False
    m.assert_not_called()


def test_screen_signals_idle_refuses_without_a_cwd():
    """No cwd means no transcript to ask, so there is no turn-state evidence —
    and the screen cannot supply it. Refuses before spending a `read-screen`."""
    from cockpit.lib.cmux import _screen_signals_idle

    with (
        patch("cockpit.lib.cmux.tool.is_cmux", return_value=True),
        patch("cockpit.lib.cmux.cmux") as m,
    ):
        assert _screen_signals_idle("workspace:1") is False
    m.assert_not_called()


def test_reassert_on_empty_fleet_makes_no_cmux_calls():
    with patch("cockpit.lib.cmux.cmux") as m:
        assert reassert_idle_pills({}) == []
    m.assert_not_called()


# --- render_diff -----------------------------------------------------------
#
# The one `cmux diff` invocation, shared by the TUI's `d` and `cockpit diff`.
# The two callers diverge on exactly two inputs and in opposite directions, so
# that asymmetry is what these pin.


def _tree_json(pane="pane-uuid", workspace="ws-uuid", surfaces=()):
    """A `cmux tree --json --id-format both` payload, reduced to what is read."""
    return json.dumps(
        {
            "caller": {"pane_id": pane, "workspace_id": workspace},
            "windows": [
                {
                    "workspaces": [
                        {"id": workspace, "panes": [{"surfaces": list(surfaces)}]}
                    ]
                }
            ],
        }
    )


def _render(**kw):
    """Call `render_diff` against a stubbed cmux, returning `(seen, rc_msg)`.

    `seen["cmd"]` stays the `cmux diff` argv the older assertions read; the
    follow-up calls that re-home the viewer into the caller's pane land in
    `seen["calls"]`.
    """
    seen: dict = {"calls": []}
    rc = kw.pop("_rc", 0)
    stderr = kw.pop("_stderr", "")
    diff_stdout = kw.pop("_stdout", "OK surface=surface:9 pane=pane:9\n")
    tree = kw.pop("_tree", _tree_json())

    def fake_exec(cmd, **rkw):
        seen["calls"].append(cmd)
        seen["cmd"] = cmd
        seen["env"] = rkw.get("env")
        seen["input"] = rkw.get("input")
        seen["cwd"] = rkw.get("cwd")
        return SimpleNamespace(returncode=rc, stderr=stderr, stdout=diff_stdout)

    # `cmux()`'s own binding, which is where the follow-up calls go — patching
    # `subprocess.run` alone would leave them hitting the real binary.
    def fake_cmux(cmd, **rkw):
        seen["calls"].append(cmd)
        return tree if len(cmd) > 1 and cmd[1] == "tree" else ""

    with (
        patch("cockpit.lib.tool.resolve_tool", return_value="cmux"),
        patch("cockpit.lib.cmux.shutil.which", return_value="/usr/bin/cmux"),
        patch("cockpit.lib.cmux.subprocess.run", fake_exec),
        patch("cockpit.lib.cmux.run", fake_cmux),
    ):
        msg = cmux_mod.render_diff(**kw)
    return seen, msg


def _verbs(seen):
    return [cmd[1] for cmd in seen["calls"] if len(cmd) > 1]


def test_render_diff_never_touches_the_environment(monkeypatch):
    """It has one caller and that caller runs INSIDE the workspace it targets,
    so cmux's own `$CMUX_WORKSPACE_ID` / `$CMUX_SURFACE_ID` defaults are already
    right. The daemon-side `d` key needed the opposite of both — it had to name
    a workspace and strip the stale surface — and was removed rather than
    parameterised back in here."""
    monkeypatch.setenv("CMUX_SURFACE_ID", "surface:mine")
    monkeypatch.setenv("CMUX_WORKSPACE_ID", "workspace:mine")
    seen, msg = _render(patch="diff", cwd="/repo", title="t")
    assert msg == ""
    assert seen["env"] is None, "the child must inherit, not be handed a copy"
    assert "--workspace" not in seen["cmd"]
    assert "--surface" not in seen["cmd"]


def test_render_diff_pipes_a_patch_and_sets_both_cwd_inputs():
    """`--cwd` AND the process cwd, because cmux keys the diff-comment store by
    repo root and which of the two it reads for a piped patch is undocumented."""
    seen, _ = _render(patch="the patch", cwd="/repo/wt", title="t")
    assert seen["input"] == "the patch"
    assert seen["cwd"] == "/repo/wt"
    assert seen["cmd"][seen["cmd"].index("--cwd") + 1] == "/repo/wt"
    assert "-" in seen["cmd"] and "--source" not in seen["cmd"]


def test_render_diff_uses_a_source_instead_of_stdin():
    seen, _ = _render(source="branch", base="origin/stage", cwd="/repo", title="t")
    assert seen["input"] is None
    assert seen["cmd"][seen["cmd"].index("--source") + 1] == "branch"
    assert seen["cmd"][seen["cmd"].index("--base") + 1] == "origin/stage"


def test_render_diff_is_always_unified():
    """Split columns overprint each other in a pane cut beside the dashboard."""
    seen, _ = _render(patch="d", cwd="/repo", title="t")
    assert seen["cmd"][seen["cmd"].index("--layout") + 1] == "unified"


def test_render_diff_takes_focus():
    """cmux defaults `--focus` to false, which opens the pane without the
    keyboard — a click before you can scroll what you asked to read. The one
    caller is a user-typed command, so no live turn is interrupted by it."""
    seen, _ = _render(patch="d", cwd="/repo", title="t")
    assert seen["cmd"][seen["cmd"].index("--focus") + 1] == "true"


def test_render_diff_needs_exactly_one_of_patch_or_source():
    with pytest.raises(ValueError):
        cmux_mod.render_diff(cwd="/repo", title="t")
    with pytest.raises(ValueError):
        cmux_mod.render_diff(patch="d", source="branch", cwd="/repo", title="t")


def test_render_diff_names_the_browser_fix():
    """The viewer is a browser surface and the browser is a runtime toggle, so
    this failure gets named precisely rather than dumped as raw stderr."""
    _, msg = _render(patch="d", cwd="/r", title="t", _rc=1, _stderr="browser_disabled")
    assert "cmux enable-browser" in msg


def test_render_diff_reports_other_failures_verbatim():
    _, msg = _render(patch="d", cwd="/r", title="t", _rc=1, _stderr="kaboom")
    assert "kaboom" in msg


def test_render_diff_is_inert_without_cmux():
    """`diff` is in `_CMUX_ONLY_VERBS`, so limux and `tool: none` degrade to a
    message instead of shelling out — which is what makes `dev.sh` safe here."""
    with patch("cockpit.lib.tool.resolve_tool", return_value="none"):
        msg = cmux_mod.render_diff(patch="d", cwd="/r", title="t")
    assert "requires cmux" in msg


def test_render_diff_rehomes_the_viewer_into_the_callers_pane():
    """`cmux diff` always cuts a pane beside the terminal it was called from,
    which halves the width of the thing you are reading the diff for. Moving it
    into the caller's own pane makes it a full-width tab instead."""
    seen, msg = _render(patch="d", cwd="/r", title="t")
    assert msg == ""
    (move,) = [c for c in seen["calls"] if c[1] == "move-surface"]
    assert move[move.index("--surface") + 1] == "surface:9", "the diff cmux made"
    assert move[move.index("--pane") + 1] == "pane-uuid", "the caller's own pane"
    assert move[move.index("--focus") + 1] == "true"


def test_rehoming_resolves_the_caller_and_never_a_target():
    """The move must not reopen the `workspace=`/`keep_surface=` question that
    removed the TUI's `d` key: it reads cmux's own `caller` block, so there is
    still nothing here to aim at another row's workspace."""
    seen, _ = _render(patch="d", cwd="/r", title="t")
    (tree,) = [c for c in seen["calls"] if c[1] == "tree"]
    assert "--workspace" not in tree and "--surface" not in tree


@pytest.mark.parametrize(
    "kw",
    [
        {"_stdout": "OK\n"},
        {"_tree": "not json"},
        {"_tree": json.dumps({"caller": {}})},
    ],
    ids=["diff-named-no-surface", "unreadable-tree", "no-caller-pane"],
)
def test_the_split_stands_when_the_move_cannot_be_resolved(kw):
    """Cosmetic, so every failure degrades to what this did unconditionally
    before — a split — rather than to an error on a diff that did open."""
    seen, msg = _render(patch="d", cwd="/r", title="t", **kw)
    assert msg == ""
    assert "move-surface" not in _verbs(seen)


def test_a_failed_diff_moves_nothing():
    seen, msg = _render(patch="d", cwd="/r", title="t", _rc=1, _stderr="kaboom")
    assert "kaboom" in msg
    assert _verbs(seen) == ["diff"]


# --- close_diff_viewers ----------------------------------------------------
#
# The other half of the tab: `cockpit diff --ack` is the point at which the
# notes have been addressed, so the diff they were written on is done. cmux
# emits no event when a comment is written or submitted, which is why there is
# no earlier signal to hang this off.

_DIFF_URL = cmux_mod.DIFF_VIEWER_URL_PREFIX + "abc/diff-1.html"


def _close(tree):
    """Run `close_diff_viewers` against a stubbed cmux → `(count, argvs)`."""
    calls: list[list[str]] = []

    def fake_cmux(cmd, **rkw):
        calls.append(cmd)
        return tree if len(cmd) > 1 and cmd[1] == "tree" else ""

    with (
        patch("cockpit.lib.tool.resolve_tool", return_value="cmux"),
        patch("cockpit.lib.cmux.shutil.which", return_value="/usr/bin/cmux"),
        patch("cockpit.lib.cmux.run", fake_cmux),
    ):
        count = cmux_mod.close_diff_viewers()
    return count, calls


def test_close_diff_viewers_closes_by_uuid_not_ref():
    """Refs are renumbered as surfaces close, so a ref read before the first
    close can name something else entirely by the time it is used."""
    tree = _tree_json(
        surfaces=[
            {"id": "term-uuid", "ref": "surface:1", "type": "terminal", "url": None},
            {
                "id": "diff-uuid",
                "ref": "surface:2",
                "type": "browser",
                "url": _DIFF_URL,
            },
        ]
    )
    count, calls = _close(tree)
    assert count == 1
    (close,) = [c for c in calls if c[1] == "close-surface"]
    assert close[close.index("--surface") + 1] == "diff-uuid"


def test_close_diff_viewers_leaves_other_browser_tabs_alone():
    """Recognition is the `cmux-diff-viewer://` scheme, never the title cockpit
    itself wrote — a page the user opened is not cockpit's to close."""
    tree = _tree_json(
        surfaces=[
            {"id": "page", "type": "browser", "url": "https://example.com/pr/1"},
            {
                "id": "named-like-a-diff",
                "type": "browser",
                "url": None,
                "title": "PR #4",
            },
        ]
    )
    count, calls = _close(tree)
    assert count == 0
    assert "close-surface" not in [c[1] for c in calls if len(c) > 1]


def test_close_diff_viewers_is_scoped_to_the_callers_workspace():
    other = {"id": "elsewhere", "type": "browser", "url": _DIFF_URL}
    tree = json.loads(_tree_json(surfaces=[{"id": "mine", "url": _DIFF_URL}]))
    tree["windows"][0]["workspaces"].append(
        {"id": "other-ws", "panes": [{"surfaces": [other]}]}
    )
    count, calls = _close(json.dumps(tree))
    assert count == 1
    (close,) = [c for c in calls if c[1] == "close-surface"]
    assert close[close.index("--surface") + 1] == "mine"


def test_close_diff_viewers_does_nothing_without_a_caller():
    """An unreadable tree, or one from a cmux that stops reporting the caller,
    must not fall back to closing whatever it can see."""
    count, calls = _close("not json")
    assert count == 0
    assert [c[1] for c in calls] == ["tree"]


# ── spawn_pr_workspace / spawn_orphan_workspace ─────────────────────────────
#
# These patch every collaborator in the `cockpit.lib.cmux` namespace (not
# `cockpit.lib.prompts` or elsewhere) — per AGENTS.md, patching a name in one
# module never rebinds another module's copy. Per AGENTS.md's "cmux is the one
# leaf the first rule cannot reach" rule, none of this asserts that cmux
# received a working send or that a workspace came up ready — only the
# function's OWN ordering and gating: whether it calls its collaborators at
# all, in what order, and with what arguments.


def test_spawn_pr_workspace_dry_run_prints_pills_and_calls_nothing():
    calls: list[tuple] = []

    with (
        patch("cockpit.lib.cmux.status_pills", return_value=[("wip", "1", "#fff")]),
        patch(
            "cockpit.lib.cmux.split_prompt_prefix",
            side_effect=lambda *a, **k: calls.append(("split_prompt_prefix", a, k)),
        ),
        patch(
            "cockpit.lib.cmux.spawn_workspace",
            side_effect=lambda *a, **k: calls.append(("spawn_workspace", a, k)),
        ),
        patch(
            "cockpit.lib.cmux.deliver_followup",
            side_effect=lambda *a, **k: calls.append(("deliver_followup", a, k)),
        ),
        patch(
            "cockpit.lib.cmux.apply_pills",
            side_effect=lambda *a, **k: calls.append(("apply_pills", a, k)),
        ),
    ):
        result = cmux_mod.spawn_pr_workspace(
            _pr(), _wt(), dry=True, strip_env=(), deny=()
        )

    assert result is None
    assert calls == []


def test_spawn_pr_workspace_dry_run_prints_one_pill_line_per_pill(capsys):
    pills = [("wip", "1 dirty", "#ff9500"), ("pr", "PR #1", "#16a34a")]
    with patch("cockpit.lib.cmux.status_pills", return_value=pills):
        result = cmux_mod.spawn_pr_workspace(
            _pr(), _wt(), dry=True, strip_env=(), deny=()
        )

    assert result is None
    out = capsys.readouterr().out
    assert "[dry] spawn" in out
    assert "[dry]   pill wip=1 dirty" in out
    assert "[dry]   pill pr=PR #1" in out


def test_spawn_orphan_workspace_dry_run_prints_line_and_calls_nothing():
    calls: list[tuple] = []
    with (
        patch(
            "cockpit.lib.cmux.split_prompt_prefix",
            side_effect=lambda *a, **k: calls.append(("split_prompt_prefix", a, k)),
        ),
        patch(
            "cockpit.lib.cmux.spawn_workspace",
            side_effect=lambda *a, **k: calls.append(("spawn_workspace", a, k)),
        ),
        patch(
            "cockpit.lib.cmux.deliver_followup",
            side_effect=lambda *a, **k: calls.append(("deliver_followup", a, k)),
        ),
        patch(
            "cockpit.lib.cmux._set_status",
            side_effect=lambda *a, **k: calls.append(("_set_status", a, k)),
        ),
        patch(
            "cockpit.lib.cmux.apply_wip_pill",
            side_effect=lambda *a, **k: calls.append(("apply_wip_pill", a, k)),
        ),
    ):
        result = cmux_mod.spawn_orphan_workspace(
            _wt(), dry=True, strip_env=(), deny=(), review=False
        )

    assert result is None
    assert calls == []


@pytest.fixture(autouse=True)
def _no_prior_conversation(monkeypatch):
    monkeypatch.setattr(cmux_mod.transcript, "has_conversation", lambda cwd: False)


def _resumed_spawn(spawn, *args, **kw):
    """Run `spawn` with a prior conversation; return (claude cmd, deliver mock)."""
    with (
        patch.object(cmux_mod.transcript, "has_conversation", return_value=True),
        patch("cockpit.lib.cmux.spawn_workspace", return_value="workspace:r") as sw,
        patch("cockpit.lib.cmux.deliver_followup") as deliver,
        patch("cockpit.lib.cmux.apply_pills"),
        patch("cockpit.lib.cmux._set_status"),
        patch("cockpit.lib.cmux.apply_wip_pill"),
    ):
        assert spawn(*args, strip_env=(), deny=(), **kw) == "workspace:r"
    return sw.call_args.args[2], deliver


@pytest.mark.covers("spawn.resume~1")
def test_spawn_pr_workspace_resumes_prior_conversation_without_seeding():
    cmd, deliver = _resumed_spawn(cmux_mod.spawn_pr_workspace, _pr(), _wt())
    assert cmd == "claude --continue"
    deliver.assert_not_called()


@pytest.mark.covers("spawn.resume~1")
def test_spawn_orphan_workspace_resumes_prior_conversation_without_seeding():
    cmd, deliver = _resumed_spawn(cmux_mod.spawn_orphan_workspace, _wt(), review=False)
    assert cmd == "claude --continue"
    deliver.assert_not_called()


@pytest.mark.covers("spawn.resume~1")
def test_spawn_workspaces_without_prior_conversation_seed_the_prompt():
    cases: list[tuple[Any, tuple, dict[str, Any]]] = [
        (cmux_mod.spawn_pr_workspace, (_pr(), _wt()), {}),
        (cmux_mod.spawn_orphan_workspace, (_wt(),), {"review": False}),
    ]
    for spawn, args, kw in cases:
        with (
            patch("cockpit.lib.cmux.spawn_workspace", return_value="workspace:n") as sw,
            patch("cockpit.lib.cmux.deliver_followup"),
            patch("cockpit.lib.cmux.apply_pills"),
            patch("cockpit.lib.cmux._set_status"),
            patch("cockpit.lib.cmux.apply_wip_pill"),
        ):
            spawn(*args, strip_env=(), deny=(), **kw)
        cmd = sw.call_args.args[2]
        assert cmd.startswith("claude ") and "--continue" not in cmd


def _patched_pr_spawn(
    *,
    followup: str | None,
    spawned_ref: str | None = "workspace:new",
):
    """Common patch set for `spawn_pr_workspace`'s non-dry path. Returns the
    context manager plus a shared `calls` list recording every collaborator
    invocation in call order, so tests can assert both gating and ordering."""
    calls: list[tuple] = []

    def _deliver(ref, text, *, cwd=None):
        calls.append(("deliver_followup", ref, text))
        return True

    def _apply(*a, **k):
        calls.append(("apply_pills", a, k))
        return frozenset()

    ctx = (
        patch("cockpit.lib.cmux.build_pr_prompt", return_value="built-prompt"),
        patch(
            "cockpit.lib.cmux.split_prompt_prefix",
            return_value=("initial", followup),
        ),
        patch("cockpit.lib.cmux.claude_command", return_value="claude initial"),
        patch("cockpit.lib.cmux.spawn_workspace", return_value=spawned_ref),
        patch("cockpit.lib.cmux.deliver_followup", side_effect=_deliver),
        patch("cockpit.lib.cmux.apply_pills", side_effect=_apply),
    )
    return ctx, calls


def test_spawn_pr_workspace_delivers_followup_when_prompt_splits_in_two():
    ctx, calls = _patched_pr_spawn(followup="do the task")
    with ctx[0], ctx[1], ctx[2], ctx[3], ctx[4], ctx[5]:
        result = cmux_mod.spawn_pr_workspace(_pr(), _wt(), strip_env=(), deny=())

    assert result == "workspace:new"
    delivered = [c for c in calls if c[0] == "deliver_followup"]
    assert delivered == [("deliver_followup", "workspace:new", "do the task")]


def test_spawn_pr_workspace_skips_delivery_when_followup_is_empty():
    ctx, calls = _patched_pr_spawn(followup=None)
    with ctx[0], ctx[1], ctx[2], ctx[3], ctx[4], ctx[5]:
        result = cmux_mod.spawn_pr_workspace(_pr(), _wt(), strip_env=(), deny=())

    assert result == "workspace:new"
    assert [c for c in calls if c[0] == "deliver_followup"] == []


def test_spawn_pr_workspace_followup_delivered_before_pills_are_applied():
    ctx, calls = _patched_pr_spawn(followup="do the task")
    with ctx[0], ctx[1], ctx[2], ctx[3], ctx[4], ctx[5]:
        cmux_mod.spawn_pr_workspace(_pr(), _wt(), strip_env=(), deny=())

    kinds = [c[0] for c in calls]
    assert kinds == ["deliver_followup", "apply_pills"]


def test_spawn_pr_workspace_none_ref_warns_and_skips_pills_and_followup(capsys):
    ctx, calls = _patched_pr_spawn(followup="do the task", spawned_ref=None)
    with ctx[0], ctx[1], ctx[2], ctx[3], ctx[4], ctx[5]:
        result = cmux_mod.spawn_pr_workspace(_pr(), _wt(), strip_env=(), deny=())

    assert result is None
    assert calls == []
    err = capsys.readouterr().err
    assert "warn:" in err
    assert "could not resolve new workspace ref" in err


def _patched_orphan_spawn(
    *,
    followup: str | None,
    spawned_ref: str | None = "workspace:orphan",
):
    calls: list[tuple] = []

    def _deliver(ref, text, *, cwd=None):
        calls.append(("deliver_followup", ref, text))
        return True

    def _set_status(*a, **k):
        calls.append(("_set_status", a, k))

    def _apply_wip(*a, **k):
        calls.append(("apply_wip_pill", a, k))

    ctx = (
        patch("cockpit.lib.cmux.build_orphan_prompt", return_value="built-prompt"),
        patch(
            "cockpit.lib.cmux.split_prompt_prefix",
            return_value=("initial", followup),
        ),
        patch("cockpit.lib.cmux.claude_command", return_value="claude initial"),
        patch("cockpit.lib.cmux.spawn_workspace", return_value=spawned_ref),
        patch("cockpit.lib.cmux.deliver_followup", side_effect=_deliver),
        patch("cockpit.lib.cmux._set_status", side_effect=_set_status),
        patch("cockpit.lib.cmux.apply_wip_pill", side_effect=_apply_wip),
    )
    return ctx, calls


def test_spawn_orphan_workspace_delivers_followup_when_prompt_splits_in_two():
    ctx, calls = _patched_orphan_spawn(followup="fresh worktree, no PR yet")
    with ctx[0], ctx[1], ctx[2], ctx[3], ctx[4], ctx[5], ctx[6]:
        result = cmux_mod.spawn_orphan_workspace(
            _wt(), strip_env=(), deny=(), review=False
        )

    assert result == "workspace:orphan"
    delivered = [c for c in calls if c[0] == "deliver_followup"]
    assert delivered == [
        ("deliver_followup", "workspace:orphan", "fresh worktree, no PR yet")
    ]


def test_spawn_orphan_workspace_skips_delivery_when_followup_is_empty():
    ctx, calls = _patched_orphan_spawn(followup=None)
    with ctx[0], ctx[1], ctx[2], ctx[3], ctx[4], ctx[5], ctx[6]:
        result = cmux_mod.spawn_orphan_workspace(
            _wt(), strip_env=(), deny=(), review=False
        )

    assert result == "workspace:orphan"
    assert [c for c in calls if c[0] == "deliver_followup"] == []


def test_spawn_orphan_workspace_sets_orphan_status_and_wip_pill_from_dirty_count():
    ctx, calls = _patched_orphan_spawn(followup=None)
    wt = _wt(dirty=3)
    with ctx[0], ctx[1], ctx[2], ctx[3], ctx[4], ctx[5], ctx[6]:
        result = cmux_mod.spawn_orphan_workspace(
            wt, strip_env=(), deny=(), review=False
        )

    assert result == "workspace:orphan"
    status_calls = [c for c in calls if c[0] == "_set_status"]
    assert status_calls == [
        (
            "_set_status",
            (
                "workspace:orphan",
                cmux_mod.ORPHAN_KEY,
                cmux_mod.ORPHAN_ICON,
                cmux_mod.ORANGE,
            ),
            {},
        )
    ]
    wip_calls = [c for c in calls if c[0] == "apply_wip_pill"]
    assert wip_calls == [("apply_wip_pill", ("workspace:orphan", 3), {})]


def test_spawn_orphan_workspace_none_ref_warns_and_skips_everything(capsys):
    ctx, calls = _patched_orphan_spawn(
        followup="fresh worktree, no PR yet", spawned_ref=None
    )
    with ctx[0], ctx[1], ctx[2], ctx[3], ctx[4], ctx[5], ctx[6]:
        result = cmux_mod.spawn_orphan_workspace(
            _wt(), strip_env=(), deny=(), review=False
        )

    assert result is None
    assert calls == []
    err = capsys.readouterr().err
    assert "warn:" in err
    assert "could not resolve orphan workspace ref" in err


def _patched_close_gone(*, names: dict[str, str], cwds: dict[str, Path]):
    """Patch `workspace_state`/`cmux_close_workspace_best_effort` in the
    `cockpit.lib.cmux` namespace, since patching either name anywhere else
    never rebinds this module's copy (AGENTS.md's paid-for regression)."""
    calls: list[str] = []

    def _close(ref):
        calls.append(ref)
        return True

    ctx = (
        patch("cockpit.lib.cmux.workspace_state", return_value=(names, cwds)),
        patch("cockpit.lib.cmux.cmux_close_workspace_best_effort", side_effect=_close),
    )
    return ctx, calls


def test_close_gone_cwd_workspaces_leaves_existing_cwd_alone(tmp_path):
    ctx, calls = _patched_close_gone(names={}, cwds={"workspace:1": tmp_path})
    with ctx[0], ctx[1]:
        result = cmux_mod.close_gone_cwd_workspaces()

    assert result == []
    assert calls == []


def test_close_gone_cwd_workspaces_closes_missing_cwd_via_best_effort(tmp_path):
    missing = tmp_path / "gone"
    ctx, calls = _patched_close_gone(names={}, cwds={"workspace:1": missing})
    with ctx[0], ctx[1]:
        result = cmux_mod.close_gone_cwd_workspaces()

    assert result == ["workspace:1"]
    assert calls == ["workspace:1"]


@pytest.mark.covers("events.self-close~1")
@pytest.mark.covers("teardown.close-funnel~1")
def test_close_gone_cwd_workspaces_uses_best_effort_not_raw_cmux(tmp_path):
    """Pin the AGENTS.md invariant: a close must go through
    `cmux_close_workspace_best_effort`, the funnel that records the
    self-close so `cmux events` doesn't route it into teardown as the
    user's sidebar X. A raw `cmux("close-workspace", ...)` call here would
    be a regression this test must catch."""
    missing = tmp_path / "gone"
    with (
        patch(
            "cockpit.lib.cmux.workspace_state",
            return_value=({}, {"workspace:1": missing}),
        ),
        patch("cockpit.lib.cmux.cmux_close_workspace_best_effort") as mock_close,
        patch("cockpit.lib.cmux.cmux") as mock_cmux,
    ):
        result = cmux_mod.close_gone_cwd_workspaces()

    mock_close.assert_called_once_with("workspace:1")
    mock_cmux.assert_not_called()
    assert result == ["workspace:1"]


def test_close_gone_cwd_workspaces_does_not_report_a_failed_close(tmp_path, capsys):
    missing = tmp_path / "gone"
    with (
        patch(
            "cockpit.lib.cmux.workspace_state",
            return_value=({}, {"workspace:1": missing}),
        ),
        patch("cockpit.lib.cmux.cmux_close_workspace_best_effort", return_value=False),
    ):
        result = cmux_mod.close_gone_cwd_workspaces()

    assert result == []
    assert "could not close workspace" in capsys.readouterr().err


def test_close_gone_cwd_workspaces_dry_run_prints_and_closes_nothing(capsys):
    missing = Path("/nonexistent/definitely-gone")
    ctx, calls = _patched_close_gone(names={}, cwds={"workspace:1": missing})
    with ctx[0], ctx[1]:
        result = cmux_mod.close_gone_cwd_workspaces(dry=True)

    assert result == []
    assert calls == []
    out = capsys.readouterr().out
    assert "[dry] autoclose" in out
    assert "workspace:1" in out


def test_close_gone_cwd_workspaces_prints_name_when_known(capsys):
    missing = Path("/nonexistent/definitely-gone")
    ctx, calls = _patched_close_gone(
        names={"workspace:1": "my-workspace"}, cwds={"workspace:1": missing}
    )
    with ctx[0], ctx[1]:
        result = cmux_mod.close_gone_cwd_workspaces()

    assert result == ["workspace:1"]
    out = capsys.readouterr().out
    assert "my-workspace" in out
    assert "closing workspace my-workspace (workspace:1)" in out


def test_close_gone_cwd_workspaces_prints_bare_ref_when_name_unknown(capsys):
    missing = Path("/nonexistent/definitely-gone")
    ctx, calls = _patched_close_gone(names={}, cwds={"workspace:1": missing})
    with ctx[0], ctx[1]:
        result = cmux_mod.close_gone_cwd_workspaces()

    assert result == ["workspace:1"]
    out = capsys.readouterr().out
    assert "closing workspace workspace:1 (workspace:1)" in out


def test_close_gone_cwd_workspaces_mixed_closes_only_missing_in_order(tmp_path):
    live = tmp_path
    gone_a = tmp_path / "gone-a"
    gone_b = tmp_path / "gone-b"
    cwds = {
        "workspace:live": live,
        "workspace:gone-a": gone_a,
        "workspace:gone-b": gone_b,
    }
    ctx, calls = _patched_close_gone(names={}, cwds=cwds)
    with ctx[0], ctx[1]:
        result = cmux_mod.close_gone_cwd_workspaces()

    assert result == ["workspace:gone-a", "workspace:gone-b"]
    assert calls == ["workspace:gone-a", "workspace:gone-b"]


# ── find_cockpit_workspaces ──────────────────────────────────────────────────


def _wt_at(path: Path, branch: str, *, branch_prefix: str = "khivi/") -> Worktree:
    """A worktree whose `workspace_name` derives from the branch label, not
    the directory basename (AGENTS.md's `Workspace names track repo +
    branch` rule) — `path.name` is deliberately kept distinct from the
    branch-derived label in every fixture below."""
    return Worktree(path=path, branch=branch, branch_prefix=branch_prefix)


def test_find_cockpit_workspaces_cwd_match_wins_over_name_match(tmp_path):
    # Ticket-named workspaces rooted in a feature worktree: the workspace's
    # `cwd` is worktree A, but cmux's own name happens to collide with
    # worktree B's workspace_name. cwd must win.
    wt_a = _wt_at(tmp_path / "dir-a", "khivi/feature-a")
    wt_b = _wt_at(tmp_path / "dir-b", "khivi/feature-b")
    wt_a.path.mkdir()
    wt_b.path.mkdir()
    assert wt_a.workspace_name == "feature-a"
    assert wt_b.workspace_name == "feature-b"

    pr_a = _pr(number=1, branch="khivi/feature-a")
    pr_b = _pr(number=2, branch="khivi/feature-b")

    ref = "workspace:1"
    cwds = {ref: wt_a.path}
    names = {ref: wt_b.workspace_name}  # deliberately points at the OTHER wt

    result = cmux_mod.find_cockpit_workspaces(
        [pr_a, pr_b], [wt_a, wt_b], names=names, cwds=cwds
    )

    assert result == {ref: (pr_a, wt_a)}


def test_find_cockpit_workspaces_falls_back_to_name_when_ref_has_no_cwd(tmp_path):
    wt = _wt_at(tmp_path / "dir-x", "khivi/feature-x")
    wt.path.mkdir()
    pr = _pr(number=1, branch="khivi/feature-x")

    ref = "workspace:2"
    names = {ref: wt.workspace_name}

    result = cmux_mod.find_cockpit_workspaces([pr], [wt], names=names, cwds={})

    assert result == {ref: (pr, wt)}


def test_find_cockpit_workspaces_falls_back_to_name_when_cwd_matches_nothing(
    tmp_path,
):
    wt = _wt_at(tmp_path / "dir-x", "khivi/feature-x")
    wt.path.mkdir()
    pr = _pr(number=1, branch="khivi/feature-x")

    ref = "workspace:2"
    unrelated = tmp_path / "not-a-worktree"
    cwds = {ref: unrelated}
    names = {ref: wt.workspace_name}

    result = cmux_mod.find_cockpit_workspaces([pr], [wt], names=names, cwds=cwds)

    assert result == {ref: (pr, wt)}


def test_find_cockpit_workspaces_matches_symlinked_cwd_via_resolve(tmp_path):
    real_dir = tmp_path / "real"
    real_dir.mkdir()
    link_dir = tmp_path / "link"
    link_dir.symlink_to(real_dir, target_is_directory=True)

    wt = _wt_at(real_dir, "khivi/feature-y")
    pr = _pr(number=1, branch="khivi/feature-y")

    ref = "workspace:3"
    result = cmux_mod.find_cockpit_workspaces(
        [pr], [wt], names={}, cwds={ref: link_dir}
    )

    assert result == {ref: (pr, wt)}


def test_find_cockpit_workspaces_matches_non_normalized_cwd_via_resolve(tmp_path):
    real_dir = tmp_path / "real"
    real_dir.mkdir()
    non_normalized = tmp_path / "sub" / ".." / "real"

    wt = _wt_at(real_dir, "khivi/feature-z")
    pr = _pr(number=1, branch="khivi/feature-z")

    ref = "workspace:4"
    result = cmux_mod.find_cockpit_workspaces(
        [pr], [wt], names={}, cwds={ref: non_normalized}
    )

    assert result == {ref: (pr, wt)}


def test_find_cockpit_workspaces_skips_ref_matching_no_worktree(tmp_path):
    wt = _wt_at(tmp_path / "dir-a", "khivi/feature-a")
    wt.path.mkdir()
    pr = _pr(number=1, branch="khivi/feature-a")

    ref = "workspace:5"
    unrelated = tmp_path / "unrelated"
    result = cmux_mod.find_cockpit_workspaces(
        [pr], [wt], names={}, cwds={ref: unrelated}
    )

    assert result == {}


def test_find_cockpit_workspaces_skips_worktree_whose_branch_has_no_pr(tmp_path):
    wt = _wt_at(tmp_path / "dir-a", "khivi/no-pr-branch")
    wt.path.mkdir()
    other_pr = _pr(number=1, branch="khivi/some-other-branch")

    ref = "workspace:6"
    result = cmux_mod.find_cockpit_workspaces(
        [other_pr], [wt], names={}, cwds={ref: wt.path}
    )

    assert result == {}


def test_find_cockpit_workspaces_iterates_union_of_cwd_and_name_refs(tmp_path):
    # A ref present only in `cwds` and a ref present only in `names` must
    # BOTH be considered (the function iterates `set(cwds) | set(names)`).
    wt_cwd_only = _wt_at(tmp_path / "dir-a", "khivi/feature-a")
    wt_name_only = _wt_at(tmp_path / "dir-b", "khivi/feature-b")
    wt_cwd_only.path.mkdir()
    wt_name_only.path.mkdir()

    pr_a = _pr(number=1, branch="khivi/feature-a")
    pr_b = _pr(number=2, branch="khivi/feature-b")

    ref_cwd_only = "workspace:cwd-only"
    ref_name_only = "workspace:name-only"

    cwds = {ref_cwd_only: wt_cwd_only.path}
    names = {ref_name_only: wt_name_only.workspace_name}

    result = cmux_mod.find_cockpit_workspaces(
        [pr_a, pr_b], [wt_cwd_only, wt_name_only], names=names, cwds=cwds
    )

    assert result == {
        ref_cwd_only: (pr_a, wt_cwd_only),
        ref_name_only: (pr_b, wt_name_only),
    }


def test_find_cockpit_workspaces_defaults_to_live_workspace_lookups_when_omitted(
    tmp_path,
):
    """`cwds=None`/`names=None` must fall back to calling `workspace_cwds()`
    and `workspace_names()` — patched in the `cockpit.lib.cmux` namespace,
    since patching either name anywhere else never rebinds this module's
    copy (AGENTS.md's paid-for regression)."""
    wt = _wt_at(tmp_path / "dir-a", "khivi/feature-a")
    wt.path.mkdir()
    pr = _pr(number=1, branch="khivi/feature-a")
    ref = "workspace:1"

    with (
        patch(
            "cockpit.lib.cmux.workspace_cwds", return_value={ref: wt.path}
        ) as mock_cwds,
        patch("cockpit.lib.cmux.workspace_names", return_value={}) as mock_names,
    ):
        result = cmux_mod.find_cockpit_workspaces([pr], [wt])

    mock_cwds.assert_called_once_with()
    mock_names.assert_called_once_with()
    assert result == {ref: (pr, wt)}


def test_find_cockpit_workspaces_pr_by_branch_is_last_wins_on_duplicate_branch(
    tmp_path,
):
    """Pins the CURRENT (ambiguous) behavior of the `pr_by_branch` last-wins
    comprehension — this is the exact join-side collision
    `gh.list_relevant_prs`'s `_one_pr_per_branch` is meant to collapse
    upstream; this test does not assert it is correct, only what happens
    here when two PRs share a head branch."""
    wt = _wt_at(tmp_path / "dir-a", "khivi/feature-a")
    wt.path.mkdir()
    pr_first = _pr(number=1, branch="khivi/feature-a")
    pr_second = _pr(number=2, branch="khivi/feature-a")

    ref = "workspace:1"
    result = cmux_mod.find_cockpit_workspaces(
        [pr_first, pr_second], [wt], names={}, cwds={ref: wt.path}
    )

    assert result == {ref: (pr_second, wt)}


# ── require_workspace_binary ─────────────────────────────────────────────────
#
# Exits cleanly with a one-liner instead of a traceback, so a slash-command
# entry script gets a useful message. Three outcomes, and the whole point is
# that the message names the actual cause — a test pinning only SystemExit(2)
# would pass with the two messages swapped.


def test_require_workspace_binary_returns_when_backend_is_available(capsys):
    with (
        patch("cockpit.lib.tool.resolve_tool", return_value="cmux"),
        patch("cockpit.lib.cmux.shutil.which", return_value="/usr/bin/cmux"),
    ):
        cmux_mod.require_workspace_binary()  # must not raise

    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == ""


def test_require_workspace_binary_exits_on_tool_none(capsys):
    with (
        patch("cockpit.lib.tool.resolve_tool", return_value="none"),
        pytest.raises(SystemExit) as exc_info,
    ):
        cmux_mod.require_workspace_binary()

    assert exc_info.value.code == 2
    err = capsys.readouterr().err
    assert "tool=none in config" in err
    assert "workspace commands disabled" in err
    assert "not found on PATH" not in err


def test_require_workspace_binary_exits_when_backend_not_on_path(capsys):
    with (
        patch("cockpit.lib.tool.resolve_tool", return_value="cmux"),
        patch("cockpit.lib.cmux.shutil.which", return_value=None),
        pytest.raises(SystemExit) as exc_info,
    ):
        cmux_mod.require_workspace_binary()

    assert exc_info.value.code == 2
    err = capsys.readouterr().err
    assert "'cmux' not found on PATH" in err
    assert "install cmux" in err
    assert "tool=none in config" not in err


# ── _apply_count_pill / apply_wip_pill / apply_stale_pill ────────────────────


def _recording_cmux(calls: list[tuple]) -> Callable[..., str]:
    """A `cmux` stub recording each call's positional args, returning no output."""

    def _record(*a, **k) -> str:
        calls.append(a)
        return ""

    return _record


def test_apply_count_pill_sets_status_when_positive():
    calls: list[tuple] = []
    with patch("cockpit.lib.cmux.cmux", side_effect=_recording_cmux(calls)):
        cmux_mod._apply_count_pill("workspace:1", "k", "🔔", 3)

    assert calls == [
        (
            "set-status",
            "k",
            "🔔 3",
            "--workspace",
            "workspace:1",
            "--color",
            cmux_mod.ORANGE,
        )
    ]


def test_apply_count_pill_clears_status_when_zero():
    calls: list[tuple] = []
    with patch("cockpit.lib.cmux.cmux", side_effect=_recording_cmux(calls)):
        cmux_mod._apply_count_pill("workspace:1", "k", "🔔", 0)

    assert calls == [("clear-status", "k", "--workspace", "workspace:1")]


def test_apply_wip_pill_passes_its_own_key_and_icon():
    calls: list[tuple] = []
    with patch("cockpit.lib.cmux.cmux", side_effect=_recording_cmux(calls)):
        cmux_mod.apply_wip_pill("workspace:1", 2)

    assert calls[0][0] == "set-status"
    assert calls[0][1] == cmux_mod.WIP_KEY
    assert calls[0][2] == f"{cmux_mod.WIP_ICON} 2"


def test_apply_stale_pill_passes_its_own_key_and_icon():
    calls: list[tuple] = []
    with patch("cockpit.lib.cmux.cmux", side_effect=_recording_cmux(calls)):
        cmux_mod.apply_stale_pill("workspace:1", 5)

    assert calls[0][0] == "set-status"
    assert calls[0][1] == cmux_mod.STALE_KEY
    assert calls[0][2] == f"{cmux_mod.STALE_ICON} 5"


def test_apply_stale_pill_clears_when_not_behind():
    calls: list[tuple] = []
    with patch("cockpit.lib.cmux.cmux", side_effect=_recording_cmux(calls)):
        cmux_mod.apply_stale_pill("workspace:1", 0)

    assert calls == [("clear-status", cmux_mod.STALE_KEY, "--workspace", "workspace:1")]


# ── workspace_is_idle ─────────────────────────────────────────────────────────


def test_workspace_is_idle_true_when_idle_pill_present():
    with patch("cockpit.lib.cmux.cmux", return_value=_idle_status_lines()):
        assert cmux_mod.workspace_is_idle("workspace:1") is True


def test_workspace_is_idle_false_when_no_idle_pill():
    with patch("cockpit.lib.cmux.cmux", return_value=""):
        assert cmux_mod.workspace_is_idle("workspace:1") is False


def test_workspace_is_idle_false_on_ambiguous_needs_input_without_pill():
    """AGENTS.md's nudge idle-gate rule: trust the `idle=` pill, never cmux's
    native `Needs input`, which is ambiguous between at-rest and a pending
    permission prompt. No `idle=` pill here, so this must read as NOT idle."""
    with patch("cockpit.lib.cmux.cmux", return_value=_native_line("Needs input")):
        assert cmux_mod.workspace_is_idle("workspace:1") is False


# ── _group_from_json / create_workspace_group's None-group guard ────────────


def test_group_from_json_returns_none_without_a_ref():
    assert cmux_mod._group_from_json({"name": "no ref here"}) is None


def test_create_workspace_group_returns_none_when_group_key_is_missing():
    """The created blob parses as valid JSON but carries no usable `group`
    object (e.g. `{"group": {}}`) — `_group_from_json` returns None for the
    empty dict (no `ref`), and `create_workspace_group` must give up rather
    than proceed to icon-set/anchor calls on a None group."""
    calls: list[tuple] = []

    def fake_cmux(*args, **_kwargs):
        calls.append(args)
        if args[:2] == ("workspace-group", "create"):
            return json.dumps({"group": {}})
        return ""

    with patch("cockpit.lib.cmux.cmux", side_effect=fake_cmux):
        result = cmux_mod.create_workspace_group("auth (2)", ["workspace:1"])

    assert result is None
    # No icon-set or anchor-spawn calls should follow a None group.
    assert not any(a[:2] == ("workspace-group", "set-icon") for a in calls)


# ── render_diff: the subprocess exception guard ──────────────────────────────


def test_render_diff_reports_subprocess_exception():
    """A launch-time failure (missing binary mid-race, bad args, timeout) must
    be caught and reported as text, never propagate past render_diff."""

    def fake_run(*_a, **_k):
        raise OSError("no such file or directory")

    with (
        patch("cockpit.lib.tool.resolve_tool", return_value="cmux"),
        patch("cockpit.lib.cmux.shutil.which", return_value="/usr/bin/cmux"),
        patch("cockpit.lib.cmux.subprocess.run", side_effect=fake_run),
    ):
        msg = cmux_mod.render_diff(patch="d", cwd="/repo", title="t")

    assert msg == "cmux failed: no such file or directory"


# ── spawn_workspace (limux): unparsable ref ─────────────────────────────────


def test_spawn_workspace_limux_returns_none_when_ref_unparsable():
    with (
        patch("cockpit.lib.tool.resolve_tool", return_value="limux"),
        patch("cockpit.lib.cmux.shutil.which", return_value="/usr/bin/limux"),
        patch("cockpit.lib.cmux.cmux", return_value="no ref here at all"),
    ):
        ref = cmux_mod.spawn_workspace("feat", Path("/tmp/wt"), "claude")

    assert ref is None


# ── workspace_cwds (limux): RuntimeError converted to CmuxUnavailable ────────


def test_workspace_cwds_limux_run_failure_raises_cmux_unavailable():
    with (
        patch("cockpit.lib.tool.resolve_tool", return_value="limux"),
        patch("cockpit.lib.cmux.shutil.which", return_value="/usr/bin/limux"),
        patch("cockpit.lib.cmux.run", side_effect=RuntimeError("boom")),
        pytest.raises(CmuxUnavailable, match="list-workspaces failed"),
    ):
        workspace_cwds()


# ── nudge_if_idle: muted/snoozed pref records the skip reason ───────────────


def test_nudge_if_idle_muted_pref_records_reason_in_skips():
    """A muted/snoozed `pref_key` must record why in `skips` and return False
    — `a`/`A`/`broadcast` deliberately pass no `pref_key`, so only the
    automatic PR nudge takes this path."""
    skips: dict[str, str] = {}
    calls: list[tuple] = []

    def fake_cmux(*args, **_kwargs):
        calls.append(args)
        return _idle_status_lines()

    with (
        patch("cockpit.lib.cmux.cmux", side_effect=fake_cmux),
        patch("cockpit.lib.nudges.should_nudge", return_value=False),
    ):
        result = nudge_if_idle(
            "workspace:1", "fix CI", tag="t", pref_key="acme__42", skips=skips
        )

    assert result is False
    assert skips == {"workspace:1": "muted or snoozed"}
    assert calls == []  # short-circuits before any cmux round-trip


# ── status_pills: renderer-less kind is skipped ──────────────────────────────


def test_status_pills_skips_kinds_with_no_renderer():
    """`decide_pills` can emit a kind that `_CMUX_RENDERERS` has no entry for
    at all (as opposed to an entry mapping to None) — status_pills must skip
    it rather than raise a KeyError."""
    with patch(
        "cockpit.lib.cmux.decide_pills",
        return_value=[{"kind": "some_unmapped_future_kind"}],
    ):
        out = status_pills(_pr(), _wt())

    assert out == []


# ── clear_pr_pills ────────────────────────────────────────────────────────────


def test_clear_pr_pills_clears_every_pr_pill_key():
    """Same key set `apply_pills` clears, with nothing re-set — used when a
    merged/closed PR's branch is reused for new local work."""
    calls: list[tuple] = []
    with patch("cockpit.lib.cmux.cmux", side_effect=_recording_cmux(calls)):
        cmux_mod.clear_pr_pills("workspace:1")

    cleared_keys = {a[1] for a in calls if a[0] == "clear-status"}
    assert cleared_keys == set(cmux_mod._PR_PILL_CLEAR_KEYS)
    assert all(a[0] == "clear-status" for a in calls)


# ── post-submit body check (the screen cannot see a long body) ───────────────


def _delivered(text, submitted, capsys, cwd="/wt"):
    """Run a successful `deliver_followup` whose transcript reports `submitted`,
    and hand back what it printed."""
    screens = ["❯ \n", f"❯ {text}\n"]
    with (
        patch("cockpit.lib.cmux.cmux", side_effect=_followup_cmux(screens)),
        patch("cockpit.lib.tool.resolve_tool", return_value="cmux"),
        patch("cockpit.lib.tool.is_cmux", return_value=True),
        patch("cockpit.lib.cmux.time.sleep"),
        patch(
            "cockpit.lib.cmux.transcript.submitted_body", return_value=submitted
        ) as probe,
    ):
        assert deliver_followup("workspace:1", text, cwd=Path(cwd)) is True
    return capsys.readouterr().out, probe


@pytest.mark.covers("spawn.seed-garbled~1")
def test_a_garbled_body_is_reported_after_submission(capsys):
    """The screen check confirms only the first 24 characters, so loss after
    them is invisible to it — a live prompt lost two chunks from its middle
    with its prefix intact and was submitted silently."""
    sent = "You are starting a fresh task on branch dat-340. Rename the branch."
    out, _ = _delivered(sent, "You are starting a fresh ame the branch.", capsys)
    assert "garbled" in out
    assert str(len(sent)) in out


@pytest.mark.covers("spawn.seed-garbled~1")
def test_an_intact_body_is_not_reported(capsys):
    sent = "You are starting a fresh task on branch dat-340. Rename the branch."
    out, _ = _delivered(sent, sent, capsys)
    assert "garbled" not in out


@pytest.mark.covers("spawn.seed-garbled~1")
def test_an_absent_transcript_record_says_nothing(capsys):
    """No record must never read as corruption: the transcript is appended
    asynchronously, so "not there yet" and "arrived wrong" are different."""
    out, _ = _delivered("do the thing", None, capsys)
    assert "garbled" not in out


@pytest.mark.covers("spawn.seed-garbled~1")
def test_the_check_is_skipped_without_a_cwd(capsys):
    """A caller with no worktree keeps byte-identical prior behaviour."""
    screens = ["❯ \n", "❯ do the thing\n"]
    with (
        patch("cockpit.lib.cmux.cmux", side_effect=_followup_cmux(screens)),
        patch("cockpit.lib.tool.resolve_tool", return_value="cmux"),
        patch("cockpit.lib.tool.is_cmux", return_value=True),
        patch("cockpit.lib.cmux.time.sleep"),
        patch("cockpit.lib.cmux.transcript.submitted_body") as probe,
    ):
        assert deliver_followup("workspace:1", "do the thing") is True
    probe.assert_not_called()
    assert "garbled" not in capsys.readouterr().out


@pytest.mark.covers("spawn.seed-garbled~1")
def test_a_garbled_body_is_not_queued_for_retry(capsys):
    """A garbled body still REACHED the session, so a retry stacks a second
    prompt on a turn already acting on the first — the reason a failed Enter
    is not queued either."""
    sent = "You are starting a fresh task on branch dat-340. Rename the branch."
    screens = ["❯ \n", f"❯ {sent}\n"]
    with (
        patch("cockpit.lib.cmux.cmux", side_effect=_followup_cmux(screens)),
        patch("cockpit.lib.tool.resolve_tool", return_value="cmux"),
        patch("cockpit.lib.tool.is_cmux", return_value=True),
        patch("cockpit.lib.cmux.time.sleep"),
        patch("cockpit.lib.cmux.transcript.submitted_body", return_value="garbage"),
        patch("cockpit.lib.cmux.seed_queue.enqueue") as enqueue,
    ):
        assert deliver_followup("workspace:1", sent, cwd=Path("/wt")) is True
    enqueue.assert_not_called()


# ── seed body by command token (`seed_bodies`) ───────────────────────────────


def _echoing_cmux(calls, *, send_lands=True):
    """A `cmux` stub whose composer shows whatever was last sent."""
    composer = [""]

    def fake_cmux(*args, **_kwargs):
        calls.append(args)
        if args[0] == "list-status":
            return "claude_code=Idle icon=x color=#fff\n"
        if args[0] == "send" and send_lands:
            composer[0] = args[-1]
        if args[0] == "read-screen":
            return f"❯ {composer[0]}\n"
        return ""

    return fake_cmux


def _install_seed_command():
    seed_bodies.COMMAND_PATH.parent.mkdir(parents=True, exist_ok=True)
    seed_bodies.COMMAND_PATH.write_text("x")


def _deliver_with(stub, text, **kwargs):
    with (
        patch("cockpit.lib.cmux.cmux", side_effect=stub),
        patch("cockpit.lib.tool.resolve_tool", return_value="cmux"),
        patch("cockpit.lib.tool.is_cmux", return_value=True),
        patch("cockpit.lib.cmux.time.sleep"),
    ):
        return deliver_followup("workspace:1", text, **kwargs)


@pytest.mark.covers("spawn.seed-token~1")
def test_with_the_template_installed_only_the_token_is_typed():
    """The body travels by file, so the keystroke path carries a few dozen
    characters and the body keeps the newlines `one_line` would flatten."""
    _install_seed_command()
    calls: list[tuple] = []
    body = "You are starting a fresh task.\n\n- step one\n- step two"

    assert _deliver_with(_echoing_cmux(calls), body) is True

    sends = [c[-1] for c in calls if c[0] == "send"]
    assert len(sends) == 1
    assert sends[0].startswith("/cockpit-seed ")
    seed_id = sends[0].removeprefix("/cockpit-seed ")
    assert seed_bodies.read(seed_id) == body
    assert any(c[0] == "send-key" and "enter" in c for c in calls)


@pytest.mark.covers("spawn.seed-token~1")
def test_without_the_template_the_body_is_typed_as_before():
    """A user who upgraded without re-running `cockpit setup` would get
    "Unknown command" for a token, losing the body silently."""
    calls: list[tuple] = []
    assert _deliver_with(_echoing_cmux(calls), "do X\ndo Y") is True
    sends = [c[-1] for c in calls if c[0] == "send"]
    assert sends == ["do X do Y"]
    assert not list(seed_bodies.STATE_DIR.glob("*.txt"))


@pytest.mark.covers("spawn.seed-token~1")
def test_an_unwritable_store_falls_back_to_typing_the_body(tmp_path):
    _install_seed_command()
    blocker = tmp_path / "blocker"
    blocker.write_text("")
    seed_bodies.STATE_DIR = blocker / "seed-bodies"
    calls: list[tuple] = []
    assert _deliver_with(_echoing_cmux(calls), "do the thing") is True
    assert [c[-1] for c in calls if c[0] == "send"] == ["do the thing"]


@pytest.mark.covers("spawn.seed-token~1")
def test_an_undelivered_token_is_what_gets_queued():
    """The retry re-sends the token through `nudge_if_idle`; the body file is
    still there because a read never consumes it."""
    _install_seed_command()
    calls: list[tuple] = []
    assert _deliver_with(_echoing_cmux(calls, send_lands=False), "a body") is False

    [(_p, req)] = seed_queue.iter_pending()
    assert req.text.startswith("/cockpit-seed ")
    assert seed_bodies.read(req.text.removeprefix("/cockpit-seed ")) == "a body"


@pytest.mark.covers("spawn.seed-garbled~1", "spawn.seed-token~1")
def test_the_garble_check_compares_the_body_not_the_token(capsys):
    """The transcript records the expanded body, so comparing it to the typed
    token would report every token delivery as garbled."""
    _install_seed_command()
    body = "You are starting a fresh task on branch dat-340.\nRename it."
    calls: list[tuple] = []
    with patch(
        "cockpit.lib.cmux.transcript.submitted_body", return_value=body + "\n"
    ) as probe:
        assert _deliver_with(_echoing_cmux(calls), body, cwd=Path("/wt")) is True
    assert probe.call_args.args[1] == body[: cmux_mod._FOLLOWUP_ECHO_PREFIX_CHARS]
    assert "garbled" not in capsys.readouterr().out

    with patch("cockpit.lib.cmux.transcript.submitted_body", return_value=body[:30]):
        assert _deliver_with(_echoing_cmux(calls), body, cwd=Path("/wt")) is True
    assert "garbled" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("reason", "pending"),
    [
        (None, False),
        ("mid-turn", True),
        ("not at rest (Needs input)", True),
        ("not at rest (no Claude session)", True),
        ("parked", False),
        ("muted or snoozed", False),
    ],
)
def test_rest_pending_is_true_only_for_a_wait_that_ends_on_its_own(reason, pending):
    from cockpit.lib.cmux import rest_pending

    assert rest_pending(reason) is pending


@pytest.mark.parametrize(("mine", "review"), [(True, False), (False, True)])
def test_spawn_pr_workspace_restricts_claude_only_on_a_coworkers_pr(mine, review):
    ctx, _ = _patched_pr_spawn(followup=None)
    with (
        ctx[0],
        ctx[1],
        patch("cockpit.lib.cmux.claude_command", return_value="claude initial") as cc,
        ctx[3],
        ctx[4],
        ctx[5],
    ):
        cmux_mod.spawn_pr_workspace(_pr(mine=mine), _wt(), strip_env=(), deny=())
    assert cc.call_args.kwargs["review"] is review


def test_blocked_reasons_reads_the_pill_value_and_omits_refs_without_one():
    statuses = {
        "workspace:1": "claude_code=Running icon=bolt.fill\nblocked=plan color=#f59e0b\n",
        "workspace:2": "claude_code=Idle\nidle=idle color=#6b7280\n",
    }
    cwds = {ref: Path(f"/tmp/{ref}") for ref in statuses}
    with patch("cockpit.lib.cmux.cmux", side_effect=lambda *a, **_k: statuses[a[2]]):
        assert blocked_reasons(cwds) == {"workspace:1": "plan"}


def test_rename_group_anchor_retitles_the_anchor_and_skips_a_missing_one():
    from cockpit.lib import cmux as cmux_mod

    with patch.object(cmux_mod, "cmux") as call:
        cmux_mod.rename_group_anchor("", "💤 (5) Envesya")
        cmux_mod.rename_group_anchor("workspace:8", "💤 (5) Envesya")

    call.assert_called_once_with(
        "rename-workspace", "--workspace", "workspace:8", "💤 (5) Envesya", check=False
    )


@pytest.mark.covers("cache.session-answer~2")
def test_answers_by_cwd_keeps_the_newest_completed_answer_per_cwd(monkeypatch):
    from cockpit.lib.cmux import Answer, answers_by_cwd

    monkeypatch.setenv("CMUX_WORKSPACE_ID", "SELF")
    workspaces = [
        {"id": "W1", "current_directory": "/r/feat"},
        {"id": "W2", "current_directory": "/r/feat"},
        {"id": "W3", "current_directory": "/r/other"},
        {"id": "SELF", "current_directory": "/r/cockpit"},
    ]
    notifications = [
        {
            "workspace_id": "W1",
            "subtitle": "Completed in feat",
            "body": "old",
            "created_at": "2026-11-29T10:00:00Z",
            "is_read": True,
        },
        {
            "workspace_id": "W2",
            "subtitle": "Completed in feat",
            "body": "new",
            "created_at": "2026-11-29T11:00:00Z",
            "is_read": False,
        },
        {
            "workspace_id": "W1",
            "subtitle": "Waiting",
            "body": "ping",
            "created_at": "2026-11-29T12:00:00Z",
            "is_read": False,
        },
        {
            "workspace_id": "W3",
            "subtitle": "Waiting",
            "body": "ping",
            "created_at": "2026-11-29T12:00:00Z",
            "is_read": False,
        },
        {
            "workspace_id": "SELF",
            "subtitle": "Completed in cockpit",
            "body": "x",
            "created_at": "2026-11-29T12:00:00Z",
            "is_read": False,
        },
        {
            "workspace_id": "GONE",
            "subtitle": "Completed in gone",
            "body": "y",
            "created_at": "2026-11-29T12:00:00Z",
            "is_read": False,
        },
    ]
    assert answers_by_cwd(notifications, workspaces) == {
        Path("/r/feat"): Answer("new", "2026-11-29T11:00:00Z", False)
    }


@pytest.mark.parametrize(
    ("raw", "want"),
    [
        ([], []),
        ([3000, 3001], [3000, 3001]),
        ([{"port": 5173, "pid": 1}, "3000", 3000], [3000, 5173]),
        (["x", None, True, 0, 70000, {"nope": 1}], []),
        (None, []),
    ],
)
def test_parse_ports_accepts_ints_strings_and_objects(raw, want):
    assert cmux_mod.parse_ports(raw) == want


def test_workspace_ports_keys_by_ref():
    payload = json.dumps(
        {
            "workspaces": [
                {"ref": "workspace:1", "listening_ports": [3000]},
                {"ref": "workspace:2", "listening_ports": []},
                {"listening_ports": [1]},
            ]
        }
    )
    with (
        patch("cockpit.lib.tool.resolve_tool", return_value="cmux"),
        patch("cockpit.lib.cmux.cmux", return_value=payload),
    ):
        assert cmux_mod.workspace_ports() == {"workspace:1": [3000], "workspace:2": []}


@pytest.mark.covers("spawn.orphan-trust~1")
@pytest.mark.parametrize("review", [True, False])
def test_spawn_orphan_workspace_confines_only_when_told_the_head_is_foreign(review):
    cmd, _ = _resumed_spawn(cmux_mod.spawn_orphan_workspace, _wt(), review=review)
    assert ("--setting-sources user" in cmd) is review


# ── set_session_color (`/color` from the repo's sidebar_color) ───────────────


def _color_with(stub, sidebar_color):
    with (
        patch("cockpit.lib.cmux.cmux", side_effect=stub),
        patch("cockpit.lib.tool.resolve_tool", return_value="cmux"),
        patch("cockpit.lib.tool.is_cmux", return_value=True),
        patch("cockpit.lib.cmux.time.sleep"),
    ):
        cmux_mod.set_session_color("workspace:1", sidebar_color)


@pytest.mark.covers("spawn.session-color~1")
def test_set_session_color_types_the_command_even_with_the_seed_template():
    """A `/cockpit-seed` token would expand `/color` as model text, not run it."""
    _install_seed_command()
    calls: list[tuple] = []
    _color_with(_echoing_cmux(calls), "Teal")
    assert [c[-1] for c in calls if c[0] == "send"] == ["/color cyan"]
    assert sum(c[0] == "send-key" and "enter" in c for c in calls) == 2


@pytest.mark.parametrize("sidebar_color", [None, "", "Charcoal"])
@pytest.mark.covers("spawn.session-color~1")
def test_set_session_color_sends_nothing_without_a_matching_hue(sidebar_color):
    calls: list[tuple] = []
    _color_with(_echoing_cmux(calls), sidebar_color)
    assert calls == []


@pytest.mark.parametrize(
    "spawn,args,kw",
    [
        (cmux_mod.spawn_pr_workspace, (_pr(), _wt()), {}),
        (cmux_mod.spawn_orphan_workspace, (_wt(),), {"review": False}),
    ],
)
def test_spawn_workspaces_color_the_session_before_the_followup(spawn, args, kw):
    with (
        patch("cockpit.lib.cmux.split_prompt_prefix", return_value=("i", "task")),
        patch("cockpit.lib.cmux.spawn_workspace", return_value="workspace:n"),
        patch("cockpit.lib.cmux.deliver_followup") as deliver,
        patch("cockpit.lib.cmux.apply_pills"),
        patch("cockpit.lib.cmux._set_status"),
        patch("cockpit.lib.cmux.apply_wip_pill"),
    ):
        spawn(*args, strip_env=(), deny=(), sidebar_color="Blue", **kw)
    texts = [c.args[1] for c in deliver.call_args_list]
    assert texts == ["/color blue", "task"]


@pytest.mark.covers("spawn.auto-prompt-off~3")
@pytest.mark.parametrize("seed", [True, False])
@pytest.mark.parametrize("kind", ["pr", "orphan"])
def test_daemon_spawns_seed_a_prompt_only_when_asked(kind, seed):
    with (
        patch("cockpit.lib.cmux.spawn_workspace", return_value="workspace:r") as sw,
        patch("cockpit.lib.cmux.deliver_followup") as deliver,
        patch("cockpit.lib.cmux.apply_pills"),
        patch("cockpit.lib.cmux._set_status"),
        patch("cockpit.lib.cmux.apply_wip_pill"),
    ):
        if kind == "pr":
            cmux_mod.spawn_pr_workspace(_pr(), _wt(), strip_env=(), deny=(), seed=seed)
        else:
            cmux_mod.spawn_orphan_workspace(
                _wt(), strip_env=(), deny=(), review=False, seed=seed
            )
    command = sw.call_args.args[2]
    assert (command != "claude") is seed
    deliver.assert_not_called()


@pytest.mark.covers("actions.log~2")
@pytest.mark.parametrize("kind", ["pr", "orphan"])
@pytest.mark.parametrize("actor", [None, "tui"])
@pytest.mark.parametrize(
    ("resumed", "seed", "prompted"),
    [(False, True, True), (False, False, False), (True, True, False)],
)
def test_attach_logs_who_opened_the_workspace(kind, actor, resumed, seed, prompted):
    kw = {"strip_env": (), "deny": (), "seed": seed}
    if actor:
        kw["actor"] = actor
    with (
        patch(
            "cockpit.lib.cmux.transcript.has_conversation",
            return_value=resumed,
        ),
        patch("cockpit.lib.cmux.spawn_workspace", return_value="workspace:r"),
        patch("cockpit.lib.cmux.deliver_followup"),
        patch("cockpit.lib.cmux.apply_pills"),
        patch("cockpit.lib.cmux._set_status"),
        patch("cockpit.lib.cmux.apply_wip_pill"),
    ):
        if kind == "pr":
            cmux_mod.spawn_pr_workspace(_pr(), _wt(), **kw)
        else:
            cmux_mod.spawn_orphan_workspace(_wt(), review=False, **kw)
    (line,) = read_actions()
    assert (line["action"], line["actor"]) == ("spawn", actor or "daemon")
    assert (line["ref"], line["cwd"]) == ("workspace:r", str(_wt().path))
    assert line["detail"]["resumed"] is resumed
    assert line["detail"]["prompted"] is prompted


def _answers_with(replies: dict[str, object], *, is_cmux: bool = True):
    def fake_cmux(*args, **_kwargs):
        reply = replies[args[0]]
        if isinstance(reply, Exception):
            raise reply
        return reply

    with (
        patch("cockpit.lib.cmux.cmux", side_effect=fake_cmux),
        patch("cockpit.lib.cmux.tool.is_cmux", return_value=is_cmux),
    ):
        return cmux_mod.latest_answers()


@pytest.mark.covers("cache.session-answer~2")
@pytest.mark.parametrize(
    "replies",
    [
        {"list-notifications": RuntimeError("down"), "rpc": "{}"},
        {"list-notifications": "[]", "rpc": FileNotFoundError("cmux")},
        {"list-notifications": "not json", "rpc": "{}"},
        {"list-notifications": '{"oops": 1}', "rpc": "{}"},
    ],
)
def test_latest_answers_is_none_when_cmux_cannot_be_read(replies):
    assert _answers_with(replies) is None


@pytest.mark.covers("cache.session-answer~2")
def test_latest_answers_is_none_off_cmux_and_empty_when_nothing_answered():
    assert _answers_with({}, is_cmux=False) is None
    assert _answers_with({"list-notifications": "[]", "rpc": "{}"}) == {}
