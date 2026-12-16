"""restore_trailing_folds against a fake `cmux` executable that logs every call."""

from __future__ import annotations

import stat

import pytest

from cockpit.lib.cmux import SNOOZE_GROUP_ICON
from cockpit.orchestrators.cycle import restore_trailing_folds

SCRIPT = """#!/bin/sh
printf '%s\\n' "$*" >> "$FAKE_LOG"
case "$1" in
  workspace-group) [ "$2" = list ] && echo '{"groups": []}'; exit 0;;
  list-workspaces) echo 'workspace:1  alpha'; exit 0;;
esac
exit 0
"""


@pytest.fixture
def fake_log(tmp_path, monkeypatch):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    exe = bindir / "cmux"
    exe.write_text(SCRIPT)
    exe.chmod(exe.stat().st_mode | stat.S_IXUSR)
    log = tmp_path / "log.txt"
    monkeypatch.setenv("PATH", f"{bindir}:/usr/bin:/bin")
    monkeypatch.setenv("FAKE_LOG", str(log))
    monkeypatch.delenv("CMUX_WORKSPACE_ID", raising=False)

    def calls():
        return log.read_text().splitlines() if log.exists() else []

    return calls


def record():
    return {
        f"fold:{SNOOZE_GROUP_ICON}:Env": {"name": "snoozed Env", "refs": ["workspace:1"]}
    }


def test_no_records_makes_no_cmux_call(fake_log):
    state = {}
    assert restore_trailing_folds(state) is None
    assert state == {}
    assert fake_log() == []


def test_dry_with_recorded_fold_touches_nothing(fake_log):
    state = record()
    assert restore_trailing_folds(state, dry=True) is None
    assert state == record()
    assert fake_log() == []


def test_not_dry_with_recorded_fold_does_consult_cmux(fake_log):
    state = record()
    restore_trailing_folds(state)
    assert any(c.startswith("workspace-group list") for c in fake_log())
