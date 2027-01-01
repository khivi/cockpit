"""Tests for cockpit/lib/nudge_cli.py — the `cockpit nudge` CLI entry point.

CLI entry-point layer: mock at the `gh pr view` subprocess boundary (the
transport `_infer_pr_number` shells out to). `tests/lib/test_nudges.py`
already covers the underlying `nudges` behaviour (mute/unmute/list/status/
clear) and stubs `_infer_pr_number` itself for its own tests — so the real
gh-fallback subprocess path was never exercised. This file fills that gap
plus a routing smoke test for every subcommand.
"""

from __future__ import annotations

import subprocess
from argparse import Namespace
from pathlib import Path
from unittest.mock import patch

import pytest

import cockpit.lib.nudge_cli as nudge_cli
from cockpit.lib.git import is_locked
from cockpit.lib.nudges import NudgePref


def _completed(
    returncode: int = 0, stdout: str = "", stderr: str = ""
) -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(
        args=[], returncode=returncode, stdout=stdout, stderr=stderr
    )


_NO_PR = 'no pull requests found for branch "feature"'


# ── _infer_pr_number — the gh subprocess boundary ───────────────────────────


def test_infer_pr_number_happy_path():
    with patch("subprocess.run", return_value=_completed(stdout="123\n")):
        assert nudge_cli._infer_pr_number() == 123


def test_infer_pr_number_branch_without_pr_is_none():
    with patch("subprocess.run", return_value=_completed(returncode=1, stderr=_NO_PR)):
        assert nudge_cli._infer_pr_number() is None


def test_infer_pr_number_gh_failure_raises_with_gh_stderr():
    # "couldn't ask" must not read as "no PR".
    failed = _completed(returncode=1, stdout="123", stderr="HTTP 401: Bad credentials")
    with (
        patch("subprocess.run", return_value=failed),
        pytest.raises(RuntimeError, match="Bad credentials"),
    ):
        nudge_cli._infer_pr_number()


def test_infer_pr_number_empty_stdout_is_none():
    with patch("subprocess.run", return_value=_completed(stdout="")):
        assert nudge_cli._infer_pr_number() is None


def test_infer_pr_number_non_int_stdout_is_none():
    with patch("subprocess.run", return_value=_completed(stdout="not-a-number")):
        assert nudge_cli._infer_pr_number() is None


# ── _resolve_pr — infers the branch's PR via gh; exits 2 on failure ─────────


def test_resolve_pr_infers_the_branch_pr_and_repo():
    with (
        patch("subprocess.run", return_value=_completed(stdout="55\n")),
        patch.object(nudge_cli, "repo_nwo", return_value=("acme-org", "acme")),
    ):
        assert nudge_cli._resolve_pr("snooze") == (
            55,
            "acme-org/acme",
            "acme-org_acme__55",
        )


def test_resolve_pr_exits_2_when_the_repo_cannot_be_resolved(capsys):
    # Off-GitHub / outside a checkout: there is no repo to scope the pref to, and
    # falling back to a bare number would silently re-share it across repos.
    with (
        patch("subprocess.run", return_value=_completed(stdout="42\n")),
        patch.object(nudge_cli, "repo_nwo", side_effect=RuntimeError("gh failed")),
        pytest.raises(SystemExit) as exc,
    ):
        nudge_cli._resolve_pr("mute")
    assert exc.value.code == 2
    assert "keyed per repo" in capsys.readouterr().err


def test_resolve_pr_exits_2_when_gh_fails_and_no_pr_given(capsys):
    with (
        patch(
            "subprocess.run", return_value=_completed(returncode=1, stderr="timeout")
        ),
        pytest.raises(SystemExit) as exc,
    ):
        nudge_cli._resolve_pr("snooze")
    assert exc.value.code == 2
    err = capsys.readouterr().err
    assert "could not ask gh" in err and "timeout" in err
    assert "run it from the PR's worktree" in err


def test_resolve_pr_exits_2_when_gh_returns_no_pr(capsys):
    with (
        patch("subprocess.run", return_value=_completed(returncode=1, stderr=_NO_PR)),
        pytest.raises(SystemExit) as exc,
    ):
        nudge_cli._resolve_pr("snooze")
    assert exc.value.code == 2
    err = capsys.readouterr().err
    assert "has no PR, so there is nothing to snooze" in err
    assert "run it from the PR's worktree" in err


# ── mute --until parse errors ────────────────────────────────────────────


def test_mute_rejects_invalid_duration(capsys):
    # The parse error short-circuits before gh, the pref file or a repaint.
    with (
        patch.object(nudge_cli, "_resolve_pr") as resolve_pr,
        patch.object(nudge_cli, "restamp_pref") as restamp_pref,
        patch.object(nudge_cli, "kick_running") as kick_running,
    ):
        rc = nudge_cli.main(["mute", "--until", "bogus"])
    assert rc == 2
    assert "invalid duration" in capsys.readouterr().err
    resolve_pr.assert_not_called()
    restamp_pref.assert_not_called()
    kick_running.assert_not_called()


@pytest.mark.parametrize(
    "verb", ["mute", "unmute", "snooze", "wake", "status", "clear"]
)
def test_per_pr_commands_take_no_pr_number(verb, capsys):
    with pytest.raises(SystemExit) as exc:
        nudge_cli.main([verb, "9"])
    assert exc.value.code == 2
    assert "unrecognized arguments: 9" in capsys.readouterr().err


# ── mute / unmute — repaint and kick like snooze / wake ──────────────────────


_WT = Path("/wt/feature")


def _patched_mute_collaborators(pref: NudgePref) -> dict:
    return {
        "_resolve_pr": lambda verb: (7, "acme", "acme__7"),
        "load_pref": lambda key: pref,
        "_worktree_cwd": lambda: _WT,
    }


@pytest.mark.covers("nudge-cli.repaint~1")
def test_mute_restamps_the_worktree_and_kicks_daemon():
    with (
        patch.multiple(nudge_cli, **_patched_mute_collaborators(NudgePref())),
        patch.object(nudge_cli, "save_pref") as save_pref,
        patch.object(nudge_cli, "restamp_pref") as restamp_pref,
        patch.object(nudge_cli, "kick_running") as kick_running,
    ):
        rc = nudge_cli.main(["mute", "--reason", "copilot"])
    assert rc == 0
    saved = save_pref.call_args[0][1]
    assert saved.muted is True
    assert saved.reason == "copilot"
    restamp_pref.assert_called_once_with("acme", 7, _WT, saved)
    kick_running.assert_called_once_with(quiet=True)


@pytest.mark.covers("nudge-cli.repaint~1")
@pytest.mark.parametrize(
    ("muted", "message"), [(True, "unmuted PR #7"), (False, "not muted — re-stamped")]
)
def test_unmute_restamps_and_kicks_even_when_not_muted(muted, message, capsys):
    pref = NudgePref(muted=muted, reason="copilot" if muted else "")
    with (
        patch.multiple(nudge_cli, **_patched_mute_collaborators(pref)),
        patch.object(nudge_cli, "save_pref") as save_pref,
        patch.object(nudge_cli, "restamp_pref") as restamp_pref,
        patch.object(nudge_cli, "kick_running") as kick_running,
    ):
        rc = nudge_cli.main(["unmute"])
    assert rc == 0
    assert message in capsys.readouterr().out
    saved = save_pref.call_args[0][1]
    assert saved.muted is False
    assert saved.reason == ""
    restamp_pref.assert_called_once_with("acme", 7, _WT, saved)
    kick_running.assert_called_once_with(quiet=True)


# ── snooze / wake — mirror the TUI's `z`, mocked at the collaborator boundary ─


def _patched_snooze_collaborators(**overrides):
    defaults = {
        "_resolve_pr": lambda verb: (7, "acme", "acme__7"),
        "load_pref": lambda key: NudgePref(),
        "current_branch": lambda cwd: "feature",
        "fetch_wake_snapshot": lambda cwd, pr, _flag=False: None,
        "find_pr_payload_for_cwd": lambda cwd, branch: {
            "total": 3,
            "review": "APPROVED",
            "nudge": "ci",
            "headRefOid": "cafe",
        },
        # Unstacked by default: `_warn_split_chain` reads the repo's cached
        # payloads, and every snooze/wake test would otherwise depend on them.
        "load_pr_payloads_by_branch": lambda repo: {},
    }
    defaults.update(overrides)
    return defaults


def test_snooze_stamps_wake_signature_and_kicks_daemon():
    with (
        patch.multiple(nudge_cli, **_patched_snooze_collaborators()),
        patch.object(nudge_cli, "save_pref") as save_pref,
        patch.object(nudge_cli, "restamp_pref") as restamp_pref,
        patch.object(nudge_cli, "kick_running") as kick_running,
    ):
        rc = nudge_cli._cmd_snooze(Namespace())
    assert rc == 0
    saved_key, saved_pref = save_pref.call_args[0]
    assert saved_key == "acme__7"
    assert saved_pref.snoozed is True
    assert saved_pref.wake_on == "3|APPROVED"
    assert saved_pref.wake_nudge == "ci"
    assert saved_pref.wake_head == "cafe"
    restamp_pref.assert_called_once()
    kick_running.assert_called_once_with(quiet=True)


@pytest.mark.covers("nudge.snooze-live~1")
def test_snooze_snapshots_live_state_over_a_stale_cache():
    # The cache still says REVIEW_REQUIRED from before my own review; snapshotting
    # it made the next tick read my review as new activity and wake the snooze.
    from cockpit.lib.nudges import wake_signature

    live = {"total": 2, "review": "CHANGES_REQUESTED", "nudge": "", "headRefOid": "b0"}
    with (
        patch.multiple(
            nudge_cli,
            **_patched_snooze_collaborators(
                fetch_wake_snapshot=lambda cwd, pr, _flag=False: live,
                find_pr_payload_for_cwd=lambda cwd, branch: {
                    "total": 2,
                    "review": "REVIEW_REQUIRED",
                    "headRefOid": "a0",
                },
            ),
        ),
        patch.object(nudge_cli, "save_pref") as save_pref,
        patch.object(nudge_cli, "restamp_pref"),
        patch.object(nudge_cli, "kick_running"),
    ):
        nudge_cli._cmd_snooze(Namespace())
    saved = save_pref.call_args[0][1]
    assert saved.wake_on == wake_signature(2, "CHANGES_REQUESTED")
    assert saved.wake_head == "b0"


def test_snooze_clears_an_existing_mute():
    with (
        patch.multiple(
            nudge_cli,
            **_patched_snooze_collaborators(
                load_pref=lambda key: NudgePref(muted=True, reason="copilot"),
            ),
        ),
        patch.object(nudge_cli, "save_pref") as save_pref,
        patch.object(nudge_cli, "restamp_pref"),
        patch.object(nudge_cli, "kick_running"),
    ):
        nudge_cli._cmd_snooze(Namespace())
    saved_pref = save_pref.call_args[0][1]
    assert saved_pref.muted is False
    assert saved_pref.reason == ""


def test_snooze_again_re_stamps_and_kicks(capsys):
    # The re-stamp + kick pair is the only thing that converges a pref and a
    # screen that disagree, so a second snooze must not short-circuit into a
    # no-op — that left `already snoozed` as a dead end.
    with (
        patch.multiple(
            nudge_cli,
            **_patched_snooze_collaborators(
                load_pref=lambda key: NudgePref(snoozed=True, wake_on="1|")
            ),
        ),
        patch.object(nudge_cli, "save_pref") as save_pref,
        patch.object(nudge_cli, "restamp_pref") as restamp_pref,
        patch.object(nudge_cli, "kick_running") as kick_running,
    ):
        rc = nudge_cli._cmd_snooze(Namespace())
    assert rc == 0
    assert "re-snoozed PR #7" in capsys.readouterr().out
    assert save_pref.call_args[0][1].wake_on == "3|APPROVED"
    restamp_pref.assert_called_once()
    kick_running.assert_called_once_with(quiet=True)


def test_re_snooze_keeps_its_wake_snapshots_when_no_payload_is_cached():
    # Blanking a live `wake_on` to "0|" would wake the snooze on the next tick —
    # the opposite of what a re-snooze was asked for.
    with (
        patch.multiple(
            nudge_cli,
            **_patched_snooze_collaborators(
                load_pref=lambda key: NudgePref(
                    snoozed=True, wake_on="3|APPROVED", wake_nudge="ci"
                ),
                find_pr_payload_for_cwd=lambda cwd, branch: None,
            ),
        ),
        patch.object(nudge_cli, "save_pref") as save_pref,
        patch.object(nudge_cli, "restamp_pref"),
        patch.object(nudge_cli, "kick_running"),
    ):
        nudge_cli._cmd_snooze(Namespace())
    saved_pref = save_pref.call_args[0][1]
    assert saved_pref.wake_on == "3|APPROVED"
    assert saved_pref.wake_nudge == "ci"


def test_wake_clears_snooze_fields():
    with (
        patch.multiple(
            nudge_cli,
            **_patched_snooze_collaborators(
                load_pref=lambda key: NudgePref(
                    snoozed=True,
                    wake_on="3|APPROVED",
                    wake_nudge="ci",
                    wake_head="cafe",
                ),
            ),
        ),
        patch.object(nudge_cli, "save_pref") as save_pref,
        patch.object(nudge_cli, "restamp_pref") as restamp_pref,
        patch.object(nudge_cli, "kick_running") as kick_running,
    ):
        rc = nudge_cli._cmd_wake(Namespace())
    assert rc == 0
    saved_pref = save_pref.call_args[0][1]
    assert saved_pref.snoozed is False
    assert saved_pref.wake_on == ""
    assert saved_pref.wake_nudge == ""
    assert saved_pref.wake_head == ""
    restamp_pref.assert_called_once()
    kick_running.assert_called_once_with(quiet=True)


def test_wake_when_already_awake_still_re_stamps(capsys):
    # Same convergence argument as the re-snooze above, in the other direction:
    # a row stuck folded is exactly when someone runs `wake` a second time.
    with (
        patch.multiple(nudge_cli, **_patched_snooze_collaborators()),
        patch.object(nudge_cli, "save_pref") as save_pref,
        patch.object(nudge_cli, "restamp_pref") as restamp_pref,
        patch.object(nudge_cli, "kick_running") as kick_running,
    ):
        rc = nudge_cli._cmd_wake(Namespace())
    assert rc == 0
    assert "already awake" in capsys.readouterr().out
    assert save_pref.call_args[0][1].snoozed is False
    restamp_pref.assert_called_once()
    kick_running.assert_called_once_with(quiet=True)


# ── the stacked-chain warning — a per-PR snooze below the tip moves nothing ──


def _stacked_payloads(_repo: str) -> dict:
    # `feature` is the root; #8's `tip` branch is stacked on top of it.
    return {
        "feature": {"number": 7, "base": "main", "state": "OPEN"},
        "tip": {"number": 8, "base": "feature", "state": "OPEN"},
    }


def _prefs(**snoozed_by_key):
    return lambda key: NudgePref(snoozed=snoozed_by_key.get(key, False))


@pytest.mark.covers("nudge-cli.split-chain~1")
def test_snooze_below_an_unsnoozed_tip_names_the_pr_that_has_to_agree(capsys):
    with (
        patch.multiple(
            nudge_cli,
            **_patched_snooze_collaborators(
                load_pr_payloads_by_branch=_stacked_payloads,
                load_pref=_prefs(),
            ),
        ),
        patch.object(nudge_cli, "save_pref"),
        patch.object(nudge_cli, "restamp_pref"),
        patch.object(nudge_cli, "kick_running"),
    ):
        nudge_cli._cmd_snooze(Namespace())
    out = capsys.readouterr().out
    assert "stacked under #8 (tip), which is not snoozed" in out
    assert "`cockpit nudge snooze` in tip's worktree" in out


def test_no_warning_when_the_tip_already_agrees(capsys):
    with (
        patch.multiple(
            nudge_cli,
            **_patched_snooze_collaborators(
                load_pr_payloads_by_branch=_stacked_payloads,
                load_pref=_prefs(acme__8=True),
            ),
        ),
        patch.object(nudge_cli, "save_pref"),
        patch.object(nudge_cli, "restamp_pref"),
        patch.object(nudge_cli, "kick_running"),
    ):
        nudge_cli._cmd_snooze(Namespace())
    assert "stacked under" not in capsys.readouterr().out


def test_no_warning_on_the_tip_itself(capsys):
    with (
        patch.multiple(
            nudge_cli,
            **_patched_snooze_collaborators(
                _resolve_pr=lambda verb: (8, "acme", "acme__8"),
                current_branch=lambda cwd: "tip",
                load_pr_payloads_by_branch=_stacked_payloads,
                load_pref=_prefs(),
            ),
        ),
        patch.object(nudge_cli, "save_pref"),
        patch.object(nudge_cli, "restamp_pref"),
        patch.object(nudge_cli, "kick_running"),
    ):
        nudge_cli._cmd_snooze(Namespace())
    assert "stacked under" not in capsys.readouterr().out


def test_wake_below_a_still_snoozed_tip_warns_the_row_stays_folded(capsys):
    with (
        patch.multiple(
            nudge_cli,
            **_patched_snooze_collaborators(
                load_pr_payloads_by_branch=_stacked_payloads,
                load_pref=_prefs(acme__7=True, acme__8=True),
            ),
        ),
        patch.object(nudge_cli, "save_pref"),
        patch.object(nudge_cli, "restamp_pref"),
        patch.object(nudge_cli, "kick_running"),
    ):
        nudge_cli._cmd_wake(Namespace())
    out = capsys.readouterr().out
    assert "stacked under #8 (tip), which is still snoozed" in out
    assert "`cockpit nudge wake` in tip's worktree" in out


def test_a_merged_parent_is_not_a_chain(capsys):
    # `find_stacks` excludes non-OPEN PRs for the same reason: once the bottom
    # lands, what was stacked on it is just a PR on the trunk.
    with (
        patch.multiple(
            nudge_cli,
            **_patched_snooze_collaborators(
                load_pr_payloads_by_branch=lambda repo: {
                    "feature": {"number": 7, "base": "main", "state": "OPEN"},
                    "tip": {"number": 8, "base": "feature", "state": "MERGED"},
                },
                load_pref=_prefs(),
            ),
        ),
        patch.object(nudge_cli, "save_pref"),
        patch.object(nudge_cli, "restamp_pref"),
        patch.object(nudge_cli, "kick_running"),
    ):
        nudge_cli._cmd_snooze(Namespace())
    assert "stacked under" not in capsys.readouterr().out


# ── argparse routing smoke test — every subcommand parses and dispatches ───


@pytest.mark.parametrize(
    "argv,func_name",
    [
        (["mute"], "_cmd_mute"),
        (["unmute"], "_cmd_unmute"),
        (["snooze"], "_cmd_snooze"),
        (["wake"], "_cmd_wake"),
        (["list"], "_cmd_list"),
        (["status"], "_cmd_status"),
        (["clear"], "_cmd_clear"),
    ],
)
def test_subcommand_routes_to_expected_handler(argv, func_name, monkeypatch):
    seen = {}

    def fake(args):
        seen["called"] = True
        return 0

    monkeypatch.setattr(nudge_cli, func_name, fake)
    assert nudge_cli.main(argv) == 0
    assert seen.get("called") is True


def test_no_subcommand_errors():
    with pytest.raises(SystemExit) as exc:
        nudge_cli.main([])
    assert exc.value.code == 2  # required=True subparsers reject a bare invocation


@pytest.fixture
def stamped_subdir(cockpit_repo, tmp_path, monkeypatch):
    """A real worktree on `main` whose PR snapshot is stamped with its root;
    the shell stands in a subdirectory of it."""
    import json

    import cockpit.lib.cache as cache_mod

    root = cockpit_repo.repo.resolve()
    cache_dir = tmp_path / "pr-cache"
    cache_dir.mkdir()
    monkeypatch.setattr(cache_mod, "CACHE_DIR", cache_dir)
    (cache_dir / "testrepo__pr-7.json").write_text(
        json.dumps(
            {
                "number": 7,
                "branch": "main",
                "state": "OPEN",
                "total": 3,
                "review": "APPROVED",
                "nudge": "ci",
                "headRefOid": "cafe",
                "cwd": str(root),
            }
        )
    )
    sub = root / "sub"
    sub.mkdir()
    monkeypatch.chdir(sub)
    return root


@pytest.mark.covers("cache.root-before-lookup~2")
def test_snooze_from_a_subdirectory_arms_from_the_worktree_snapshot(stamped_subdir):
    with (
        patch.object(
            nudge_cli, "_resolve_pr", lambda verb: (7, "testrepo", "testrepo__7")
        ),
        patch.object(nudge_cli, "load_pref", lambda key: NudgePref()),
        patch.object(nudge_cli, "load_pr_payloads_by_branch", lambda repo: {}),
        patch.object(nudge_cli, "save_pref") as save_pref,
        patch.object(nudge_cli, "restamp_pref") as restamp_pref,
        patch.object(nudge_cli, "kick_running"),
    ):
        assert nudge_cli._cmd_snooze(Namespace()) == 0
    saved = save_pref.call_args[0][1]
    assert saved.wake_on == "3|APPROVED"
    assert saved.wake_head == "cafe"
    assert restamp_pref.call_args[0][2] == stamped_subdir


@pytest.mark.covers("cache.root-before-lookup~2")
def test_wake_from_a_subdirectory_restamps_the_worktree_root(stamped_subdir):
    with (
        patch.object(
            nudge_cli, "_resolve_pr", lambda verb: (7, "testrepo", "testrepo__7")
        ),
        patch.object(nudge_cli, "load_pref", lambda key: NudgePref(snoozed=True)),
        patch.object(nudge_cli, "load_pr_payloads_by_branch", lambda repo: {}),
        patch.object(nudge_cli, "save_pref"),
        patch.object(nudge_cli, "restamp_pref") as restamp_pref,
        patch.object(nudge_cli, "kick_running"),
    ):
        assert nudge_cli._cmd_wake(Namespace()) == 0
    assert restamp_pref.call_args[0][2] == stamped_subdir


@pytest.mark.covers("pills.lock-cli~1")
def test_lock_and_unlock_toggle_the_git_worktree_lock(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    wt = tmp_path / "wt"
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@t"]
    subprocess.run([*git, "init", "-q", str(repo)], check=True)
    subprocess.run(
        [*git, "-C", str(repo), "commit", "-q", "--allow-empty", "-m", "i"], check=True
    )
    subprocess.run(
        ["git", "-C", str(repo), "worktree", "add", "-q", str(wt)], check=True
    )
    monkeypatch.chdir(wt)
    monkeypatch.setattr(nudge_cli, "kick_running", lambda **_: None)

    assert nudge_cli.main(["lock", "--reason", "hold"]) == 0
    assert is_locked(wt)
    assert nudge_cli.main(["lock"]) == 2  # git refuses a second lock
    assert nudge_cli.main(["unlock"]) == 0
    assert not is_locked(wt)
    assert nudge_cli.main(["unlock"]) == 2


# ── status / list output ────────────────────────────────────────────────────


def test_print_status_muted_shows_reason_and_skips_last_nudge(capsys):
    nudge_cli._print_status(
        7, NudgePref(muted=True, reason="flaky ci", last_nudge_at=1.0)
    )
    assert capsys.readouterr().out == "PR #7: muted until forever\n  reason: flaky ci\n"


def test_print_status_muted_without_reason_prints_one_line(capsys):
    nudge_cli._print_status(7, NudgePref(muted=True))
    assert capsys.readouterr().out == "PR #7: muted until forever\n"


def test_list_with_nothing_muted(capsys):
    with patch.object(nudge_cli, "list_prefs", return_value={"o__1": NudgePref()}):
        assert nudge_cli._cmd_list(Namespace()) == 0
    assert capsys.readouterr().out == "no muted PRs\n"


def test_stack_tip_pr_is_none_without_a_branch():
    assert nudge_cli._stack_tip_pr("o/r", "") is None
