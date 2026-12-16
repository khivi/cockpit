"""Workspace close and the self-close ledger, driven through a fake `cmux` on PATH."""

import json
import os
import stat

import pytest

from cockpit.lib.cmux import cmux_close_workspace_best_effort, was_self_closed
from cockpit.lib.config import reset_config_cache

WS_LIST = json.dumps(
    {
        "workspaces": [
            {"ref": "workspace:1", "id": "UUID-1", "custom_title": "feat-a"},
            {"ref": "workspace:2", "id": "UUID-2", "custom_title": "feat-b"},
        ]
    }
)

SCRIPT = """#!/bin/sh
D="$FAKE_CMUX_DIR"
echo "$*" >> "$D/calls"
case "$1" in
  rpc)
    if [ -f "$D/rpc_fail" ]; then echo boom >&2; exit 1; fi
    cat "$D/ws.json"
    ;;
  list-workspaces)
    n=$(cat "$D/n" 2>/dev/null || echo 0)
    f="$D/list.$n"
    [ -f "$f" ] || f=$(ls "$D"/list.* | sort | tail -n 1)
    echo $((n + 1)) > "$D/n"
    cat "$f"
    ;;
esac
exit 0
"""


@pytest.fixture
def fake(tmp_path, monkeypatch):
    d = tmp_path / "fake"
    d.mkdir()
    bindir = tmp_path / "bin"
    bindir.mkdir()
    exe = bindir / "cmux"
    exe.write_text(SCRIPT)
    exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
    (d / "ws.json").write_text(WS_LIST)
    (d / "calls").write_text("")
    monkeypatch.setenv("FAKE_CMUX_DIR", str(d))
    monkeypatch.setenv("PATH", str(bindir) + os.pathsep + os.environ.get("PATH", ""))
    reset_config_cache()
    for u in ("UUID-1", "UUID-2"):
        was_self_closed(u)
    yield d
    reset_config_cache()


def set_listings(d, items):
    for i, text in enumerate(items):
        (d / f"list.{i}").write_text(text)


def all_calls(d):
    return (d / "calls").read_text().splitlines()


def close_calls(d):
    return [c for c in all_calls(d) if c.startswith("close-workspace")]


def test_plain_close_does_not_force(fake):
    set_listings(fake, ["workspace:10 other\n"])
    assert cmux_close_workspace_best_effort("workspace:1") is True
    assert close_calls(fake) == ["close-workspace --workspace workspace:1"]


def test_force_retry_when_plain_close_refused(fake):
    set_listings(fake, ["workspace:1 x\n", ""])
    assert cmux_close_workspace_best_effort("workspace:1") is True
    assert close_calls(fake) == [
        "close-workspace --workspace workspace:1",
        "close-workspace --workspace workspace:1 --force",
    ]


def test_waits_for_async_force_close(fake):
    set_listings(fake, ["workspace:1 x\n"] * 4 + [""])
    assert cmux_close_workspace_best_effort("workspace:1") is True
    assert len(close_calls(fake)) == 2


def test_failure_when_workspace_survives_force(fake):
    set_listings(fake, ["workspace:1 x\n"])
    assert cmux_close_workspace_best_effort("workspace:1") is False
    assert len(close_calls(fake)) == 2


@pytest.mark.parametrize("target", ["workspace:2", "UUID-2", "feat-b"])
def test_own_close_recorded_by_uuid_however_addressed(fake, target):
    set_listings(fake, [""])
    cmux_close_workspace_best_effort(target)
    assert was_self_closed("UUID-1") is False
    assert was_self_closed("UUID-2") is True


def test_record_consumed_by_first_event(fake):
    set_listings(fake, [""])
    cmux_close_workspace_best_effort("workspace:1")
    assert was_self_closed("UUID-2") is False
    assert was_self_closed("UUID-1") is True
    assert was_self_closed("UUID-1") is False


def test_ledger_recorded_before_close(fake):
    set_listings(fake, [""])
    cmux_close_workspace_best_effort("workspace:1")
    verbs = [c.split()[0] for c in all_calls(fake)]
    assert verbs.index("rpc") < verbs.index("close-workspace")


def test_unresolvable_list_still_closes_and_records_nothing(fake):
    (fake / "rpc_fail").write_text("1")
    set_listings(fake, [""])
    assert cmux_close_workspace_best_effort("workspace:1") is True
    assert len(close_calls(fake)) == 1
    assert was_self_closed("UUID-1") is False
