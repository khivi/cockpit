"""cmux behaviour exercised against a fake `cmux`/`limux` executable on PATH."""

from __future__ import annotations

import json
import stat
import sys
from pathlib import Path

import pytest

from cockpit.lib.cmux import (
    DEVDONE_KEY,
    GREEN,
    WORKSPACE_COLORS,
    apply_devdone_pill,
    cmux_close_workspace_best_effort,
    list_workspace_groups,
    set_workspace_color,
    was_self_closed,
)
from cockpit.lib.config import reset_config_cache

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


@pytest.fixture
def fake_limux(tmp_path, monkeypatch):
    f = install_fake(tmp_path, monkeypatch, "limux")
    yield f
    reset_config_cache()


def closes(f: Fake):
    return [c for c in f.calls() if c[0] == "close-workspace"]


def test_close_does_not_force_when_the_plain_close_lands(fake):
    fake.respond(**{"list-workspaces": ["workspace:10 other\n"]})
    assert cmux_close_workspace_best_effort("workspace:1") is True
    assert closes(fake) == [["close-workspace", "--workspace", "workspace:1"]]


def test_close_retries_with_force_when_cmux_refuses_a_running_process(fake):
    fake.respond(**{"list-workspaces": ["workspace:1 x\n", ""]})
    assert cmux_close_workspace_best_effort("workspace:1") is True
    made = closes(fake)
    assert made[1] == ["close-workspace", "--workspace", "workspace:1", "--force"]


def test_close_waits_for_an_async_force_close(fake):
    fake.respond(**{"list-workspaces": ["workspace:1 x\n"] * 3 + [""]})
    assert cmux_close_workspace_best_effort("workspace:1") is True
    assert len(closes(fake)) == 2


@pytest.mark.parametrize("target", ["workspace:2", "UUID-2", "feat-b"])
def test_own_close_recorded_by_uuid_however_addressed(fake, target):
    fake.respond(rpc=[WS_LIST], **{"list-workspaces": [""]})
    cmux_close_workspace_best_effort(target)
    assert was_self_closed("UUID-1") is False
    assert was_self_closed("UUID-2") is True


def test_user_close_not_filtered_and_record_consumed_once(fake):
    fake.respond(rpc=[WS_LIST], **{"list-workspaces": [""]})
    cmux_close_workspace_best_effort("workspace:1")
    assert was_self_closed("UUID-2") is False
    assert was_self_closed("UUID-1") is True
    assert was_self_closed("UUID-1") is False


def test_ledger_recorded_before_close_lands(fake):
    fake.respond(rpc=[WS_LIST], **{"list-workspaces": [""]})
    cmux_close_workspace_best_effort("workspace:1")
    verbs = [c[0] for c in fake.calls()]
    assert verbs.index("rpc") < verbs.index("close-workspace")


def test_unresolvable_list_still_closes_and_records_nothing(fake):
    # ledger is process-global: use ids no other test records
    fake.respond(rpc=[{"rc": 1, "err": "down"}], **{"list-workspaces": [""]})
    assert cmux_close_workspace_best_effort("workspace:1") is True
    assert len(closes(fake)) == 1
    assert was_self_closed("UUID-U1") is False


def test_limux_never_pays_for_the_lookup(fake_limux):
    fake_limux.respond(**{"list-workspaces": [""]})
    assert cmux_close_workspace_best_effort("workspace:1") is True
    assert [c[0] for c in fake_limux.calls() if c[0] == "rpc"] == []
    assert len(closes(fake_limux)) == 1


def test_apply_devdone_pill_sets_label_when_ticket_then_clears(fake):
    apply_devdone_pill("workspace:1", "PE-1234")
    set_call = next(c for c in fake.calls() if c[0] == "set-status")
    assert set_call[1] == DEVDONE_KEY
    assert set_call[2] == "🏁 PE-1234"
    assert set_call[set_call.index("--color") + 1] == GREEN
    apply_devdone_pill("workspace:1", None)
    calls = fake.calls()
    clear = [c for c in calls if c[0] == "clear-status"]
    assert clear and clear[0][1] == DEVDONE_KEY
    assert len([c for c in calls if c[0] == "set-status"]) == 1


def test_set_workspace_color_builds_workspace_action_argv(fake):
    set_workspace_color("workspace:7", "Teal")
    assert fake.calls() == [
        [
            "workspace-action",
            "--action",
            "set-color",
            "--color",
            "Teal",
            "--workspace",
            "workspace:7",
        ]
    ]


def test_set_workspace_color_noops_on_limux(fake_limux):
    set_workspace_color("workspace:7", "Teal")
    assert fake_limux.calls() == []


def test_workspace_colors_include_cockpit_defaults():
    assert {"Blue", "Teal", "Purple"} <= WORKSPACE_COLORS


def test_list_workspace_groups_parses_cmux_json(fake):
    payload = json.dumps(
        {
            "groups": [
                {
                    "ref": "workspace_group:1",
                    "name": "auth (2)",
                    "anchor_workspace_ref": "w:1",
                    "member_workspace_refs": ["w:1", "w:2"],
                    "custom_color": None,
                    "icon_symbol": "square.stack",
                    "is_collapsed": False,
                    "is_pinned": False,
                    "member_count": 2,
                }
            ],
            "window_ref": "window:1",
        }
    )
    fake.respond(**{"workspace-group": [payload]})
    groups = list_workspace_groups()
    assert len(groups) == 1
    g = groups[0]
    assert (g.ref, g.name, g.anchor) == ("workspace_group:1", "auth (2)", "w:1")
    assert g.members == ("w:1", "w:2")
    assert g.icon == "square.stack"


def test_list_workspace_groups_survives_garbage(fake):
    fake.respond(**{"workspace-group": ["not json"]})
    assert list_workspace_groups() == []
