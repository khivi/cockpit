"""cockpit broadcast driven through a fake `cmux` executable on PATH."""

from __future__ import annotations

import json
import stat

import pytest

from cockpit.broadcast import main

SCRIPT = """#!/bin/sh
case "$1" in
  rpc) [ -n "$FAKE_RPC_FAIL" ] && exit 1; cat "$FAKE_LIST"; exit 0;;
  list-status)
    ref="$3"; f="$FAKE_DIR/status_$(printf '%s' "$ref" | tr ':' '_')"
    [ -f "$f" ] && cat "$f"; exit 0;;
  send) printf '%s|%s\\n' "$3" "$4" >> "$FAKE_LOG"; exit 0;;
esac
exit 0
"""

IDLE = "claude_code=Idle icon=x color=#000\nidle=idle\n"
BUSY = "claude_code=Running icon=x color=#000\n"


@pytest.fixture
def world(tmp_path, monkeypatch):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    exe = bindir / "cmux"
    exe.write_text(SCRIPT)
    exe.chmod(exe.stat().st_mode | stat.S_IXUSR)
    fdir = tmp_path / "fake"
    fdir.mkdir()
    monkeypatch.setenv("PATH", f"{bindir}:/usr/bin:/bin")
    monkeypatch.setenv("FAKE_DIR", str(fdir))
    monkeypatch.setenv("FAKE_LIST", str(fdir / "list.json"))
    monkeypatch.setenv("FAKE_LOG", str(fdir / "log.txt"))
    monkeypatch.delenv("FAKE_RPC_FAIL", raising=False)
    monkeypatch.delenv("CMUX_WORKSPACE_ID", raising=False)

    class W:
        def set(self, spaces):
            ws = [
                {"ref": r, "id": r, "current_directory": str(d)}
                for r, d, _ in spaces
            ]
            (fdir / "list.json").write_text(json.dumps({"workspaces": ws}))
            for r, _, st in spaces:
                (fdir / ("status_" + r.replace(":", "_"))).write_text(st)

        def sent(self):
            p = fdir / "log.txt"
            return p.read_text().splitlines() if p.exists() else []

    return W()


def test_all_idle_sends_to_every_ref(world, tmp_path, capsys):
    world.set([("workspace:2", tmp_path, IDLE), ("workspace:1", tmp_path, IDLE)])
    assert main(["/compact"]) == 0
    assert world.sent() == ["workspace:1|/compact", "workspace:2|/compact"]
    assert capsys.readouterr().out == "cockpit broadcast: sent to 2/2 workspace(s)\n"


def test_mixed_busy_reports_skip_and_message_is_one_line(world, tmp_path, capsys):
    world.set([("workspace:1", tmp_path, IDLE), ("workspace:2", tmp_path, BUSY)])
    assert main(["fix\\n  the   thing"]) == 0
    assert world.sent() == ["workspace:1|fix the thing"]
    out = capsys.readouterr().out
    assert out == (
        "cockpit broadcast: sent to 1/2 workspace(s)\n"
        "  skipped 1 — re-run to retry:\n"
        "    mid-turn (1): workspace:2\n"
    )


def test_dry_sends_nothing_and_counts_eligible(world, tmp_path, capsys):
    world.set([("workspace:1", tmp_path, IDLE), ("workspace:2", tmp_path, BUSY)])
    assert main(["--dry", "/compact"]) == 0
    assert world.sent() == []
    out = capsys.readouterr().out
    assert "cockpit broadcast: dry-run — 1/2 workspace(s) would receive it\n" in out
    assert "  skipped 1:\n    mid-turn (1): workspace:2\n" in out
    assert "re-run" not in out


def test_skips_grouped_largest_first(world, tmp_path, capsys):
    world.set(
        [
            ("workspace:1", tmp_path, BUSY),
            ("workspace:2", tmp_path, ""),
            ("workspace:3", tmp_path, ""),
        ]
    )
    assert main(["x"]) == 0
    out = capsys.readouterr().out
    assert out.index("not at rest (no Claude session) (2): workspace:2, workspace:3") < out.index(
        "mid-turn (1): workspace:1"
    )


def test_parked_skipped(world, tmp_path, capsys):
    world.set([("workspace:1", tmp_path, IDLE + "parked=yes\n")])
    assert main(["x"]) == 0
    assert world.sent() == []
    assert "parked (1): workspace:1" in capsys.readouterr().out


def test_backend_failure_returns_1(world, monkeypatch, tmp_path, capsys):
    world.set([("workspace:1", tmp_path, IDLE)])
    monkeypatch.setenv("FAKE_RPC_FAIL", "1")
    assert main(["x"]) == 1
    cap = capsys.readouterr()
    assert "cockpit broadcast: workspace backend unavailable:" in cap.err
    assert "sent to" not in cap.out
    assert world.sent() == []


def test_no_workspaces_is_not_an_error(world, capsys):
    world.set([])
    assert main(["x"]) == 0
    assert capsys.readouterr().out == "cockpit broadcast: no other workspaces found\n"


def test_worktree_exact_match_only(world, tmp_path, capsys):
    wt = tmp_path / "wt"
    (wt / "sub").mkdir(parents=True)
    other = tmp_path / "other"
    other.mkdir()
    world.set(
        [
            ("workspace:1", wt, IDLE),
            ("workspace:2", wt / "sub", IDLE),
            ("workspace:3", wt, IDLE),
            ("workspace:4", other, IDLE),
        ]
    )
    assert main(["--worktree", str(wt), "hi"]) == 0
    assert world.sent() == ["workspace:1|hi", "workspace:3|hi"]
    assert capsys.readouterr().out == (
        f"cockpit broadcast: sent to 2/2 workspace(s) in {wt.resolve()}\n"
    )


def test_unknown_worktree_exits_2(world, tmp_path, capsys):
    world.set([("workspace:1", tmp_path, IDLE)])
    missing = tmp_path / "nope"
    assert main(["--worktree", str(missing), "hi"]) == 2
    assert f"cockpit broadcast: no such worktree: {missing}" in capsys.readouterr().err
    assert world.sent() == []


def test_worktree_without_sessions(world, tmp_path, capsys):
    wt = tmp_path / "empty"
    wt.mkdir()
    world.set([("workspace:1", tmp_path, IDLE)])
    assert main(["--worktree", str(wt), "hi"]) == 0
    assert capsys.readouterr().out == (
        f"cockpit broadcast: no other workspaces in {wt.resolve()}\n"
    )
