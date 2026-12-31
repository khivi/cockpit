"""Migrated cmux tests, driven through a fake cmux executable."""

from __future__ import annotations

import json
import stat
import sys
from pathlib import Path
from typing import Any

import pytest

import cockpit.lib.cmux as cmux_mod
from cockpit.lib import action_log, deliver
from cockpit.lib import config as config_mod
from cockpit.lib.cmux import (
    ACTIONABLE_KEYS,
    DEVDONE_KEY,
    MUTED_KEY,
    WORKSPACE_COLORS,
    YELLOW,
    nudge_if_idle,
    status_pills,
)
from cockpit.lib.colors import CMUX_COLOR_ANSI
from cockpit.lib.config import reset_config_cache
from cockpit.lib.gh import PR
from cockpit.lib.git import Worktree
from cockpit.lib.nudges import NudgePref


def log_rows():
    path = config_mod.COCKPIT_RUNTIME_DIR / action_log.LOG_NAME
    if not path.exists():
        return []
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines()]


SCRIPT = """#!{py}
import json, os, sys
d = os.environ["FAKE_CMUX_DIR"]
args = sys.argv[1:]
with open(os.path.join(d, "log"), "a") as f:
    f.write(json.dumps(args) + "\\n")
resp_path = os.path.join(d, "responses.json")
resp = json.load(open(resp_path)) if os.path.exists(resp_path) else {{}}
key = args[0] if args else ""
items = resp.get(key, [""])
cnt_path = os.path.join(d, "counts.json")
cnt = json.load(open(cnt_path)) if os.path.exists(cnt_path) else {{}}
i = cnt.get(key, 0)
cnt[key] = i + 1
json.dump(cnt, open(cnt_path, "w"))
item = items[min(i, len(items) - 1)]
if isinstance(item, dict):
    sys.stderr.write(item.get("err", ""))
    sys.exit(item.get("rc", 1))
sys.stdout.write(item)
"""

WS_LIST = json.dumps(
    {
        "workspaces": [
            {"ref": "workspace:1", "id": "UUID-1", "custom_title": "feat-a"},
            {"ref": "workspace:2", "id": "UUID-2", "custom_title": "feat-b"},
        ]
    }
)


class Fake:
    def __init__(self, root: Path):
        self.root = root

    def respond(self, **kw):
        (self.root / "responses.json").write_text(json.dumps(kw))

    def calls(self) -> list[list[str]]:
        p = self.root / "log"
        if not p.exists():
            return []
        return [json.loads(x) for x in p.read_text().splitlines()]


def install_fake(tmp_path, monkeypatch, name: str) -> Fake:
    d = tmp_path / "fake"
    d.mkdir()
    b = tmp_path / "bin"
    b.mkdir()
    exe = b / name
    exe.write_text(SCRIPT.format(py=sys.executable))
    exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", str(b))
    monkeypatch.setenv("FAKE_CMUX_DIR", str(d))
    reset_config_cache()
    return Fake(d)


@pytest.fixture
def fake(tmp_path, monkeypatch):
    f = install_fake(tmp_path, monkeypatch, "cmux")
    yield f
    reset_config_cache()


def make_pr(**overrides) -> PR:
    base: dict[str, Any] = {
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


def make_wt() -> Worktree:
    return Worktree(
        path=Path("/tmp/wt"),
        branch="khivi/feature",
        rebasing=False,
        merging=False,
        dirty_count=0,
    )


def test_devdone_not_in_actionable_keys():
    assert DEVDONE_KEY not in ACTIONABLE_KEYS


def test_status_pills_mute_emits_muted_tuple_at_front():
    out = status_pills(make_pr(), make_wt(), pref=NudgePref(muted=True))
    assert out[0] == (MUTED_KEY, "🔇 muted", YELLOW)
    assert out[-1] == ("pr", "🟢 PR #1 open ✓", "#16a34a")


def test_status_pills_no_mute_no_muted_tuple():
    out = status_pills(make_pr(), make_wt(), pref=NudgePref())
    assert all(k != MUTED_KEY for k, _, _ in out)


def test_status_pills_muted_with_owner_pill_for_coworker():
    out = status_pills(
        make_pr(author="bob"), make_wt(), self_user="khivi", pref=NudgePref(muted=True)
    )
    assert out[0] == ("owner", "👥 @bob", "#3b82f6")
    assert (MUTED_KEY, "🔇 muted", YELLOW) in out


def test_workspace_colors_derived_from_color_ansi_map():
    assert frozenset(CMUX_COLOR_ANSI) == WORKSPACE_COLORS


def test_apply_stale_pill_sets_then_clears(fake):
    cmux_mod.apply_stale_pill("workspace:1", 5)
    first = fake.calls()[0]
    assert first[0] == "set-status"
    assert first[1] == cmux_mod.STALE_KEY
    assert first[2] == f"{cmux_mod.STALE_ICON} 5"
    cmux_mod.apply_stale_pill("workspace:1", 0)
    assert fake.calls()[-1] == [
        "clear-status",
        cmux_mod.STALE_KEY,
        "--workspace",
        "workspace:1",
    ]


def test_apply_wip_pill_passes_its_own_key_and_icon(fake):
    cmux_mod.apply_wip_pill("workspace:1", 2)
    c = fake.calls()[0]
    assert c[0] == "set-status"
    assert c[1] == cmux_mod.WIP_KEY
    assert c[2] == f"{cmux_mod.WIP_ICON} 2"


def test_workspace_is_idle_follows_idle_pill(fake):
    fake.respond(**{"list-status": ["idle=1"]})
    assert cmux_mod.workspace_is_idle("workspace:1") is True


def test_workspace_is_idle_false_when_no_idle_pill(fake):
    fake.respond(**{"list-status": [""]})
    assert cmux_mod.workspace_is_idle("workspace:1") is False


def test_nudge_if_idle_sends_when_idle(fake, capsys):
    fake.respond(
        **{
            "list-status": ["idle=1"],
            "rpc": [json.dumps({"workspaces": [{"id": "U1", "ref": "workspace:1"}]})],
        }
    )
    assert nudge_if_idle("workspace:1", "fix CI", tag="feat-x") is True
    assert not [c for c in fake.calls() if c[0] == "send"]
    queued = [(p.parent.name, e["text"]) for p, e in deliver.all_entries()]
    assert queued == [("U1", "fix CI")]
    assert capsys.readouterr().out == ""
    rows = [(r["action"], r["actor"], r["ref"]) for r in log_rows()]
    assert rows == [("queue", "feat-x", "workspace:1")]


def test_nudge_if_idle_skips_when_not_idle(fake):
    fake.respond(**{"list-status": [""]})
    assert nudge_if_idle("workspace:1", "fix CI", tag="feat-x") is False
    assert not [c for c in fake.calls() if c[0] == "send"]
    rows = log_rows()
    assert [(r["action"], r["actor"], r["ref"]) for r in rows] == [
        ("skip", "feat-x", "workspace:1")
    ]
    assert rows[0]["detail"].startswith("not at rest")


def test_nudge_if_idle_warns_and_returns_false_on_send_failure(fake, capsys):
    fake.respond(
        **{"list-status": ["idle=1"], "send": [{"rc": 1, "err": "socket gone"}]}
    )
    assert nudge_if_idle("workspace:1", "fix CI", tag="feat-x") is False
    out = capsys.readouterr().out
    assert "warn" in out
    assert "workspace:1" in out


def test_create_workspace_group_none_when_group_missing(fake):
    fake.respond(**{"workspace-group": [json.dumps({"group": {}})]})
    assert cmux_mod.create_workspace_group("auth (2)", ["workspace:1"]) is None
    assert not [c for c in fake.calls() if c[:2] == ["workspace-group", "set-icon"]]
