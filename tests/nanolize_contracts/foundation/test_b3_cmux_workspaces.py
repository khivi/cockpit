"""cmux workspace queries, renames and closes, driven through a fake backend binary."""

from __future__ import annotations

import json
import stat
from pathlib import Path

import pytest

from cockpit.lib.cmux import (
    CmuxUnavailable,
    cmux_close_workspace_best_effort,
    reconcile_workspace_names,
    rename_workspace_if_needed,
    spawn_workspace,
    workspace_cwds,
    workspace_names,
    workspace_state,
)
from cockpit.lib.git import Worktree

SCRIPT = """#!/bin/sh
d="${0%/*}"
printf '%s\\n' "$*" >> "$d/log"
case "$*" in *--force*) : > "$d/out_list-workspaces" ;; esac
if [ -f "$d/out_$1" ]; then
  while IFS= read -r l; do printf '%s\\n' "$l"; done < "$d/out_$1"
fi
if [ -f "$d/rc_$1" ]; then echo boom >&2; exit 1; fi
exit 0
"""


class Backend:
    def __init__(self, root: Path, name: str | None):
        self.dir = root / "bin"
        self.dir.mkdir()
        if name:
            exe = self.dir / name
            exe.write_text(SCRIPT, encoding="utf-8")
            exe.chmod(exe.stat().st_mode | stat.S_IXUSR)

    def out(self, verb: str, text: str) -> None:
        (self.dir / f"out_{verb}").write_text(
            text if text.endswith("\n") else text + "\n", encoding="utf-8"
        )

    def fail(self, verb: str) -> None:
        (self.dir / f"rc_{verb}").write_text("1", encoding="utf-8")

    def calls(self) -> list[str]:
        log = self.dir / "log"
        return log.read_text(encoding="utf-8").splitlines() if log.exists() else []


@pytest.fixture
def make_backend(tmp_path, monkeypatch):
    def make(name: str | None = "cmux") -> Backend:
        b = Backend(tmp_path, name)
        monkeypatch.setenv("PATH", str(b.dir))
        monkeypatch.delenv("CMUX_WORKSPACE_ID", raising=False)
        return b

    return make


def rpc(*items: dict) -> str:
    return json.dumps({"workspaces": list(items)})


def test_workspace_names_parses_refs_and_multiword_names(make_backend):
    b = make_backend()
    b.out(
        "list-workspaces",
        "  workspace:2  cockpit\n"
        "* workspace:140  [Cockpit] trello  [selected]\n"
        "  workspace:141  [Cockpit] race\n"
        "  workspace:850fee36-6efb  uuid-ref\n"
        "garbage line\n",
    )
    assert workspace_names() == {
        "workspace:2": "cockpit",
        "workspace:140": "[Cockpit] trello",
        "workspace:141": "[Cockpit] race",
        "workspace:850fee36-6efb": "uuid-ref",
    }
    assert b.calls() == ["list-workspaces"]


def test_workspace_names_empty_listing(make_backend):
    make_backend()
    assert workspace_names() == {}


def test_workspace_names_raises_when_backend_fails(make_backend):
    b = make_backend()
    b.fail("list-workspaces")
    with pytest.raises(CmuxUnavailable, match="list-workspaces failed"):
        workspace_names()


def test_workspace_names_raises_when_binary_absent(make_backend):
    make_backend(None)
    with pytest.raises(CmuxUnavailable, match="list-workspaces failed"):
        workspace_names()


def test_workspace_cwds_parses_rpc_output(make_backend):
    b = make_backend()
    b.out("rpc", rpc({"ref": "workspace:1", "current_directory": "/tmp/wt"}))
    assert workspace_cwds() == {"workspace:1": Path("/tmp/wt")}
    assert b.calls() == ["rpc workspace.list {}"]


def test_workspace_cwds_raises_on_failure_and_non_json(make_backend):
    b = make_backend()
    b.out("rpc", "not json")
    with pytest.raises(CmuxUnavailable, match="non-JSON"):
        workspace_cwds()
    b.fail("rpc")
    with pytest.raises(CmuxUnavailable, match="rpc workspace.list failed"):
        workspace_cwds()


def test_workspace_cwds_raises_when_binary_absent(make_backend):
    make_backend(None)
    with pytest.raises(CmuxUnavailable, match="rpc workspace.list failed"):
        workspace_cwds()


def test_workspace_cwds_self_exclusion_sequence(make_backend, monkeypatch):
    b = make_backend()
    b.out(
        "rpc",
        rpc(
            {"ref": "workspace:2", "id": "SELF-UUID", "current_directory": "/tmp/dash"},
            {"ref": "workspace:404", "id": "OTHER", "current_directory": "/tmp/wt"},
        ),
    )
    both = {"workspace:2": Path("/tmp/dash"), "workspace:404": Path("/tmp/wt")}
    assert workspace_cwds() == both
    monkeypatch.setenv("CMUX_WORKSPACE_ID", "SELF-UUID")
    assert workspace_cwds() == {"workspace:404": Path("/tmp/wt")}
    assert workspace_cwds(include_self=True) == both


def test_workspace_cwds_limux_uses_json_flag_and_cwd_key(make_backend):
    b = make_backend("limux")
    b.out(
        "--json",
        json.dumps(
            {
                "workspace_id": "123",
                "workspaces": [{"ref": "workspace:abc-def", "cwd": "/tmp/wt"}],
            }
        ),
    )
    assert workspace_cwds() == {"workspace:abc-def": Path("/tmp/wt")}
    assert b.calls() == ["--json list-workspaces"]


def test_workspace_state_returns_names_and_cwds(make_backend):
    b = make_backend()
    b.out("list-workspaces", "workspace:1  feat\n")
    b.out("rpc", rpc({"ref": "workspace:1", "current_directory": "/tmp/wt"}))
    assert workspace_state() == (
        {"workspace:1": "feat"},
        {"workspace:1": Path("/tmp/wt")},
    )


def test_workspace_state_propagates_unavailable(make_backend):
    b = make_backend()
    b.fail("rpc")
    with pytest.raises(CmuxUnavailable):
        workspace_state()


def test_spawn_workspace_limux_parses_ref_and_renames(make_backend):
    b = make_backend("limux")
    b.out("new-workspace", "OK workspace:abc-123-def\n")
    ref = spawn_workspace("my-short", Path("/tmp/wt"), "claude --help")
    assert ref == "workspace:abc-123-def"
    assert b.calls() == [
        "new-workspace --cwd /tmp/wt --command claude --help",
        "rename-workspace --workspace workspace:abc-123-def my-short",
    ]


def test_spawn_workspace_limux_without_ref_returns_none(make_backend):
    b = make_backend("limux")
    assert spawn_workspace("n", Path("/tmp/wt"), "claude") is None
    assert [c.split()[0] for c in b.calls()] == ["new-workspace"]


def test_rename_workspace_if_needed_cases(make_backend):
    b = make_backend()
    assert rename_workspace_if_needed("workspace:1", "feat", "feat") is False
    assert rename_workspace_if_needed("workspace:1", "", "whatever") is False
    assert rename_workspace_if_needed("workspace:1", "feat", "old", dry=True) is True
    assert b.calls() == []
    assert rename_workspace_if_needed("workspace:1", "feat", "old-name") is True
    assert b.calls() == ["rename-workspace --workspace workspace:1 feat"]


def test_reconcile_renames_only_cwd_matched_diverged(make_backend, tmp_path):
    b = make_backend()
    wt_a = tmp_path / "pe-4516"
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
        "workspace:1": wt_a,
        "workspace:2": wt_b,
        "workspace:3": tmp_path / "elsewhere",
    }
    renamed = reconcile_workspace_names(names, cwds, wts)
    assert renamed == [("workspace:1", "pe-4516", "understand-dag-builder")]
    assert b.calls() == [
        "rename-workspace --workspace workspace:1 understand-dag-builder"
    ]


def test_reconcile_skips_primary_and_main_branch(make_backend, tmp_path):
    b = make_backend()
    primary = tmp_path / "needl-ai"
    primary.mkdir()
    other = tmp_path / "feature-on-main"
    other.mkdir()
    wts = [
        Worktree(path=primary, branch="master", is_primary=True),
        Worktree(path=other, branch="main", branch_prefix="khivi/"),
    ]
    names = {"workspace:1": "morning", "workspace:2": "fix-oauth"}
    cwds = {"workspace:1": primary, "workspace:2": other}
    assert reconcile_workspace_names(names, cwds, wts) == []
    assert b.calls() == []


def test_reconcile_dry_reports_without_calling(make_backend, tmp_path):
    b = make_backend()
    wt_a = tmp_path / "feat-a"
    wt_a.mkdir()
    wts = [Worktree(path=wt_a, branch="khivi/a", branch_prefix="khivi/")]
    renamed = reconcile_workspace_names(
        {"workspace:1": "old"}, {"workspace:1": wt_a}, wts, dry=True
    )
    assert renamed == [("workspace:1", "old", "a")]
    assert b.calls() == []


def test_close_passes_workspace_flag_and_does_not_force_when_gone(make_backend):
    b = make_backend()
    assert cmux_close_workspace_best_effort("workspace:abc-123-def") is True
    closes = [c for c in b.calls() if c.startswith("close-workspace")]
    assert closes == ["close-workspace --workspace workspace:abc-123-def"]


def test_close_retries_with_force_when_workspace_survives_plain_close(make_backend):
    b = make_backend()
    b.out("list-workspaces", "workspace:1  stubborn\n")
    assert cmux_close_workspace_best_effort("workspace:1") is True
    closes = [c for c in b.calls() if c.startswith("close-workspace")]
    assert closes == [
        "close-workspace --workspace workspace:1",
        "close-workspace --workspace workspace:1 --force",
    ]
