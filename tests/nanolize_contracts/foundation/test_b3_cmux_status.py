"""cmux status/anchor/port helpers against a fake `cmux` executable on PATH."""

from __future__ import annotations

import json
import stat
import sys
from pathlib import Path

import pytest

from cockpit.lib import cmux as cmux_mod
from cockpit.lib.cmux import (
    ACTIONABLE_KEYS,
    COCKPIT_KEY,
    PR_KEY,
    CmuxUnavailable,
    blocked_reasons,
    clear_pr_pills,
    rename_group_anchor,
    workspace_ports,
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
item = resp.get(key, "")
if isinstance(item, dict):
    sys.stderr.write(item.get("err", ""))
    sys.exit(item.get("rc", 1))
sys.stdout.write(item)
"""


class Fake:
    def __init__(self, root: Path):
        self.root = root

    def respond(self, **kw):
        (self.root / "responses.json").write_text(json.dumps(kw))

    def calls(self):
        p = self.root / "log"
        if not p.exists():
            return []
        return [json.loads(x) for x in p.read_text().splitlines()]


@pytest.fixture
def fake(tmp_path, monkeypatch):
    d = tmp_path / "fake"
    d.mkdir()
    b = tmp_path / "bin"
    b.mkdir()
    exe = b / "cmux"
    exe.write_text(SCRIPT.format(py=sys.executable))
    exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", str(b))
    monkeypatch.setenv("FAKE_CMUX_DIR", str(d))
    reset_config_cache()
    yield Fake(d)
    reset_config_cache()


def test_clear_pr_pills_clears_every_pr_pill_key(fake):
    clear_pr_pills("workspace:1")
    calls = fake.calls()
    assert all(c[0] == "clear-status" for c in calls)
    assert all(c[2:] == ["--workspace", "workspace:1"] for c in calls)
    keys = sorted(c[1] for c in calls)
    assert keys == sorted([*ACTIONABLE_KEYS, COCKPIT_KEY, "owner", PR_KEY])


def test_blocked_reasons_reads_the_pill_value(fake):
    fake.respond(
        **{
            "list-status": "claude_code=Running icon=bolt.fill\nblocked=plan color=#f59e0b\n"
        }
    )
    assert blocked_reasons({"workspace:1": Path("/tmp/a")}) == {"workspace:1": "plan"}
    assert fake.calls() == [["list-status", "--workspace", "workspace:1"]]


def test_blocked_reasons_omits_refs_without_a_pill_and_empty_input(fake):
    fake.respond(**{"list-status": "claude_code=Idle\nidle=idle color=#6b7280\n"})
    assert blocked_reasons({"workspace:2": Path("/tmp/b")}) == {}
    assert blocked_reasons({}) == {}
    assert len(fake.calls()) == 1


def test_rename_group_anchor_retitles_and_skips_a_missing_anchor(fake):
    rename_group_anchor("", "💤 (5) Envesya")
    assert fake.calls() == []
    rename_group_anchor("workspace:8", "💤 (5) Envesya")
    assert fake.calls() == [
        ["rename-workspace", "--workspace", "workspace:8", "💤 (5) Envesya"]
    ]


def test_workspace_ports_keys_by_ref(fake):
    fake.respond(
        rpc=json.dumps(
            {
                "workspaces": [
                    {"ref": "workspace:1", "listening_ports": [3000]},
                    {"ref": "workspace:2", "listening_ports": []},
                    {"listening_ports": [1]},
                ]
            }
        )
    )
    assert workspace_ports() == {"workspace:1": [3000], "workspace:2": []}
    assert fake.calls() == [["rpc", "workspace.list", "{}"]]


def test_workspace_ports_raises_unavailable_on_bad_json(fake):
    fake.respond(rpc="not json")
    with pytest.raises(CmuxUnavailable):
        workspace_ports()
    assert cmux_mod.CmuxUnavailable is CmuxUnavailable
