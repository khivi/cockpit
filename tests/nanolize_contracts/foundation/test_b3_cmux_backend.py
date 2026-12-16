"""cmux workspace queries/renames driven through a fake `cmux` executable on PATH."""

from __future__ import annotations

import stat
from pathlib import Path

import pytest

from cockpit.lib.cmux import (
    CmuxUnavailable,
    cmux_close_workspace_best_effort,
    reconcile_workspace_names,
    rename_workspace_if_needed,
    workspace_cwds,
    workspace_names,
    workspace_state,
)
from cockpit.lib.git import Worktree

SCRIPT = """#!/bin/sh
for a in "$@"; do printf '%s|' "$a" >> "$FAKE_LOG"; done
printf '\\n' >> "$FAKE_LOG"
if [ -f "$FAKE_OUT" ]; then cat "$FAKE_OUT"; fi
exit ${FAKE_RC:-0}
"""


@pytest.fixture
def fake(tmp_path, monkeypatch):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    exe = bindir / "cmux"
    exe.write_text(SCRIPT)
    exe.chmod(exe.stat().st_mode | stat.S_IXUSR)
    log = tmp_path / "log.txt"
    out = tmp_path / "out.txt"
    monkeypatch.setenv("PATH", f"{bindir}:/usr/bin:/bin")
    monkeypatch.setenv("FAKE_LOG", str(log))
    monkeypatch.setenv("FAKE_OUT", str(out))
    monkeypatch.delenv("FAKE_RC", raising=False)
    monkeypatch.delenv("CMUX_WORKSPACE_ID", raising=False)

    class F:
        def say(self, text):
            out.write_text(text)

        def calls(self):
            if not log.exists():
                return []
            return [
                line.split("|")[:-1] for line in log.read_text().splitlines() if line
            ]

        def fail(self):
            monkeypatch.setenv("FAKE_RC", "1")

    return F()


def test_cwds_raises_on_non_json(fake):
    fake.say("not json")
    with pytest.raises(CmuxUnavailable, match="non-JSON"):
        workspace_cwds()


def test_cwds_parses_and_queries_rpc(fake):
    fake.say('{"workspaces":[{"ref":"workspace:1","current_directory":"/tmp/wt"}]}')
    assert workspace_cwds() == {"workspace:1": Path("/tmp/wt")}
    assert fake.calls() == [["rpc", "workspace.list", "{}"]]


PAYLOAD = (
    '{"workspaces":['
    '{"ref":"workspace:2","id":"SELF-UUID","current_directory":"/tmp/dash"},'
    '{"ref":"workspace:404","id":"OTHER-UUID","current_directory":"/tmp/wt"}'
    "]}"
)


def test_cwds_self_workspace_handling(fake, monkeypatch):
    fake.say(PAYLOAD)
    assert workspace_cwds() == {
        "workspace:2": Path("/tmp/dash"),
        "workspace:404": Path("/tmp/wt"),
    }
    monkeypatch.setenv("CMUX_WORKSPACE_ID", "SELF-UUID")
    assert workspace_cwds() == {"workspace:404": Path("/tmp/wt")}
    assert workspace_cwds(include_self=True) == {
        "workspace:2": Path("/tmp/dash"),
        "workspace:404": Path("/tmp/wt"),
    }


def test_cwds_names_and_state_raise_when_backend_fails(fake):
    fake.fail()
    with pytest.raises(CmuxUnavailable):
        workspace_cwds()
    with pytest.raises(CmuxUnavailable):
        workspace_names()
    with pytest.raises(CmuxUnavailable):
        workspace_state()


def test_cwds_and_names_raise_when_binary_absent(tmp_path, monkeypatch):
    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    with pytest.raises(CmuxUnavailable, match="rpc workspace.list failed"):
        workspace_cwds()
    with pytest.raises(CmuxUnavailable, match="list-workspaces failed"):
        workspace_names()


def test_names_simple_and_uuid_refs(fake):
    fake.say("workspace:1 feat-x\nworkspace:2 other\n")
    assert workspace_names() == {"workspace:1": "feat-x", "workspace:2": "other"}
    fake.say(
        "  workspace:850fee36-6efb-48b1-91cc-27225bb45c44 needl-ai\n"
        "* workspace:65160839-6664-4325-9d3c-bf272aa7d13a feature-branch\n"
    )
    assert workspace_names() == {
        "workspace:850fee36-6efb-48b1-91cc-27225bb45c44": "needl-ai",
        "workspace:65160839-6664-4325-9d3c-bf272aa7d13a": "feature-branch",
    }


def test_names_keep_repo_prefixed_multiword_names(fake):
    fake.say(
        "  workspace:2  cockpit\n"
        "* workspace:140  [Cockpit] trello  [selected]\n"
        "  workspace:141  [Cockpit] race\n"
        "  workspace:210  [beta] dependabot-npm-and-yarn-qs-and\n"
    )
    assert workspace_names() == {
        "workspace:2": "cockpit",
        "workspace:140": "[Cockpit] trello",
        "workspace:141": "[Cockpit] race",
        "workspace:210": "[beta] dependabot-npm-and-yarn-qs-and",
    }


def test_rename_if_needed(fake):
    assert rename_workspace_if_needed("workspace:1", "feat", "feat") is False
    assert rename_workspace_if_needed("workspace:1", "", "whatever") is False
    assert rename_workspace_if_needed("workspace:1", "feat", "old", dry=True) is True
    assert fake.calls() == []
    assert rename_workspace_if_needed("workspace:1", "feat", "old-name") is True
    assert fake.calls() == [["rename-workspace", "--workspace", "workspace:1", "feat"]]


def test_reconcile_renames_only_cwd_matched_diverged(fake, tmp_path):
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
    assert fake.calls() == [
        ["rename-workspace", "--workspace", "workspace:1", "understand-dag-builder"]
    ]


def test_reconcile_skips_primary_and_main_branch(fake, tmp_path):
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
    assert fake.calls() == []


def test_reconcile_dry_reports_without_calling(fake, tmp_path):
    wt_a = tmp_path / "feat-a"
    wt_a.mkdir()
    wts = [Worktree(path=wt_a, branch="khivi/a", branch_prefix="khivi/")]
    renamed = reconcile_workspace_names(
        {"workspace:1": "old"}, {"workspace:1": wt_a}, wts, dry=True
    )
    assert renamed == [("workspace:1", "old", "a")]
    assert fake.calls() == []


def test_close_best_effort_passes_workspace_flag(fake):
    cmux_close_workspace_best_effort("workspace:abc-123-def")
    closes = [c for c in fake.calls() if c[0] == "close-workspace"]
    assert closes
    assert "--workspace" in closes[0]
    assert "workspace:abc-123-def" in closes[0]
