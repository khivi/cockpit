"""close_gone_cwd_workspaces and find_cockpit_workspaces through public names."""

from __future__ import annotations

import json
import os
import stat

import cockpit.lib.cmux as cmux_mod
from cockpit.lib.gh import PR
from cockpit.lib.git import Worktree

# Stateful fake: `list-workspaces` prints $FAKE_DIR/list.txt, `rpc` prints
# rpc.json, `close-workspace --workspace REF` drops REF from list.txt unless
# FAKE_NOCLOSE=1. Every call is appended to calls.log.
SCRIPT = """#!/bin/sh
printf '%s\\n' "$*" >> "$FAKE_DIR/calls.log"
case "$1" in
  list-workspaces) cat "$FAKE_DIR/list.txt" ;;
  rpc) cat "$FAKE_DIR/rpc.json" ;;
  close-workspace)
    if [ "$FAKE_NOCLOSE" != 1 ]; then
      grep -v "$3\\( \\|\\$\\)" "$FAKE_DIR/list.txt" > "$FAKE_DIR/list.new"
      mv "$FAKE_DIR/list.new" "$FAKE_DIR/list.txt"
    fi
    ;;
esac
exit 0
"""


def setup_fake(tmp_path, monkeypatch, workspaces):
    """workspaces: list of (ref, name, cwd)."""
    d = tmp_path / "fake"
    b = d / "bin"
    b.mkdir(parents=True)
    exe = b / "cmux"
    exe.write_text(SCRIPT)
    exe.chmod(exe.stat().st_mode | stat.S_IXUSR)
    (d / "list.txt").write_text(
        "".join(f"  {ref}  {name}\n" for ref, name, _ in workspaces)
    )
    (d / "rpc.json").write_text(
        json.dumps(
            {
                "workspaces": [
                    {"ref": ref, "id": "id-" + ref, "current_directory": str(cwd)}
                    for ref, _, cwd in workspaces
                ]
            }
        )
    )
    (d / "calls.log").write_text("")
    monkeypatch.setenv("PATH", str(b) + os.pathsep + os.environ["PATH"])
    monkeypatch.setenv("FAKE_DIR", str(d))
    monkeypatch.setenv("FAKE_NOCLOSE", "0")
    monkeypatch.delenv("CMUX_WORKSPACE_ID", raising=False)
    return d


def close_calls(d):
    return [
        line
        for line in (d / "calls.log").read_text().splitlines()
        if line.startswith("close-workspace")
    ]


def test_close_gone_leaves_existing_cwd_alone(tmp_path, monkeypatch):
    d = setup_fake(tmp_path, monkeypatch, [("workspace:1", "w", tmp_path)])
    assert cmux_mod.close_gone_cwd_workspaces() == []
    assert close_calls(d) == []


def test_close_gone_closes_missing_cwd_and_drops_it_from_listing(
    tmp_path, monkeypatch, capsys
):
    d = setup_fake(
        tmp_path, monkeypatch, [("workspace:1", "my-workspace", tmp_path / "gone")]
    )
    assert cmux_mod.close_gone_cwd_workspaces() == ["workspace:1"]
    assert close_calls(d) == ["close-workspace --workspace workspace:1"]
    out = capsys.readouterr().out
    assert "closing workspace my-workspace (workspace:1)" in out
    assert (d / "list.txt").read_text() == ""


def test_close_gone_dry_run_prints_and_closes_nothing(tmp_path, monkeypatch, capsys):
    d = setup_fake(tmp_path, monkeypatch, [("workspace:1", "w1", tmp_path / "gone")])
    assert cmux_mod.close_gone_cwd_workspaces(dry=True) == []
    assert close_calls(d) == []
    out = capsys.readouterr().out
    assert "[dry] autoclose" in out
    assert "workspace:1" in out


def test_close_gone_mixed_closes_only_missing_in_order(tmp_path, monkeypatch):
    d = setup_fake(
        tmp_path,
        monkeypatch,
        [
            ("workspace:live", "live", tmp_path),
            ("workspace:gone-a", "a", tmp_path / "gone-a"),
            ("workspace:gone-b", "b", tmp_path / "gone-b"),
        ],
    )
    assert cmux_mod.close_gone_cwd_workspaces() == [
        "workspace:gone-a",
        "workspace:gone-b",
    ]
    assert close_calls(d) == [
        "close-workspace --workspace workspace:gone-a",
        "close-workspace --workspace workspace:gone-b",
    ]


def test_close_gone_reports_a_failed_close(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cmux_mod, "_FORCE_CLOSE_TIMEOUT_SECONDS", 0.05)
    d = setup_fake(tmp_path, monkeypatch, [("workspace:1", "w1", tmp_path / "gone")])
    monkeypatch.setenv("FAKE_NOCLOSE", "1")
    assert cmux_mod.close_gone_cwd_workspaces() == []
    assert "could not close workspace" in capsys.readouterr().err
    # the plain close is retried once with --force
    assert close_calls(d) == [
        "close-workspace --workspace workspace:1",
        "close-workspace --workspace workspace:1 --force",
    ]


# --- find_cockpit_workspaces -------------------------------------------------


def make_pr(number, branch):
    return PR(
        number=number,
        title="t",
        branch=branch,
        url=f"https://example/pr/{number}",
        author="khivi",
        is_draft=False,
        review_decision="REVIEW_REQUIRED",
        mergeable="MERGEABLE",
        ci="passed",
        unaddressed=0,
        total_from_others=0,
        state="OPEN",
        updated_at="",
    )


def make_wt(path, branch):
    return Worktree(path=path, branch=branch, branch_prefix="khivi/")


def test_find_cwd_match_wins_over_name_match(tmp_path):
    wt_a = make_wt(tmp_path / "dir-a", "khivi/feature-a")
    wt_b = make_wt(tmp_path / "dir-b", "khivi/feature-b")
    wt_a.path.mkdir()
    wt_b.path.mkdir()
    assert wt_a.workspace_name == "feature-a"
    pr_a = make_pr(1, "khivi/feature-a")
    pr_b = make_pr(2, "khivi/feature-b")
    ref = "workspace:1"
    result = cmux_mod.find_cockpit_workspaces(
        [pr_a, pr_b],
        [wt_a, wt_b],
        names={ref: wt_b.workspace_name},
        cwds={ref: wt_a.path},
    )
    assert result == {ref: (pr_a, wt_a)}


def test_find_falls_back_to_name_when_ref_has_no_cwd(tmp_path):
    wt = make_wt(tmp_path / "dir-x", "khivi/feature-x")
    wt.path.mkdir()
    pr = make_pr(1, "khivi/feature-x")
    ref = "workspace:2"
    result = cmux_mod.find_cockpit_workspaces(
        [pr], [wt], names={ref: wt.workspace_name}, cwds={}
    )
    assert result == {ref: (pr, wt)}


def test_find_falls_back_to_name_when_cwd_matches_nothing(tmp_path):
    wt = make_wt(tmp_path / "dir-x", "khivi/feature-x")
    wt.path.mkdir()
    pr = make_pr(1, "khivi/feature-x")
    ref = "workspace:2"
    result = cmux_mod.find_cockpit_workspaces(
        [pr],
        [wt],
        names={ref: wt.workspace_name},
        cwds={ref: tmp_path / "not-a-worktree"},
    )
    assert result == {ref: (pr, wt)}


def test_find_matches_symlinked_cwd_via_resolve(tmp_path):
    real_dir = tmp_path / "real"
    real_dir.mkdir()
    link_dir = tmp_path / "link"
    link_dir.symlink_to(real_dir, target_is_directory=True)
    wt = make_wt(real_dir, "khivi/feature-y")
    pr = make_pr(1, "khivi/feature-y")
    ref = "workspace:3"
    result = cmux_mod.find_cockpit_workspaces(
        [pr], [wt], names={}, cwds={ref: link_dir}
    )
    assert result == {ref: (pr, wt)}
