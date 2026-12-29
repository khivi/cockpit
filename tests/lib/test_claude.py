"""Tests for cockpit/lib/claude.py — the Stop payload's bg-tasks cell."""

from __future__ import annotations

import re

import pytest

import cockpit.lib.claude as claude_mod

# ── stash_bg_tasks (Stop hook payload) ────────────────────────────────────


def _stop_data(tasks):
    return {"hook_event_name": "Stop", "background_tasks": tasks}


def _bg_cell(sid="abc"):
    from cockpit.lib.cache import read_text, session_cache

    return read_text(session_cache("bg-tasks", sid))


def test_stash_bg_tasks_counts_running_by_kind(cache_dir):
    claude_mod.stash_bg_tasks(
        "abc",
        _stop_data(
            [
                {"id": "a1", "type": "subagent", "status": "running"},
                {"id": "w1", "type": "workflow", "status": "running"},
                {"id": "a2", "type": "subagent", "status": "completed"},
                {"id": "b1", "type": "shell", "status": "running"},
                {"id": "m1", "type": "monitor", "status": "running"},
                {"id": "t1", "type": "teammate", "status": "running"},
            ]
        ),
    )
    assert _bg_cell() == "2 1 1"


@pytest.mark.parametrize(
    "tasks",
    [[], [{"id": "b1", "type": "shell", "status": "completed"}]],
)
def test_stash_bg_tasks_removes_cell_when_nothing_runs(cache_dir, tasks):
    claude_mod.stash_bg_tasks(
        "abc", _stop_data([{"type": "shell", "status": "running"}])
    )
    assert _bg_cell() == "0 1 0"
    claude_mod.stash_bg_tasks("abc", _stop_data(tasks))
    assert _bg_cell() == ""


def test_stash_bg_tasks_without_sid_writes_no_unkeyed_cell(cache_dir):
    claude_mod.stash_bg_tasks("", _stop_data([{"type": "shell", "status": "running"}]))
    assert list(cache_dir.iterdir()) == []


def test_stash_bg_tasks_logs_unknown_type_labels(cache_dir, tmp_path, monkeypatch):
    monkeypatch.setenv("COCKPIT_HOME", str(tmp_path))
    claude_mod.stash_bg_tasks(
        "abc",
        _stop_data(
            [
                {"type": "agent", "status": "running"},
                {"type": "teammate", "status": "running"},
                {"type": "shell", "status": "running"},
            ]
        ),
    )
    log = (tmp_path / "cmux-idle-pill.err").read_text()
    assert "unknown task type(s) ['agent']" in log
    assert "teammate" not in log
    assert _bg_cell() == "0 1 0"


def test_stash_bg_tasks_known_types_log_nothing(cache_dir, tmp_path, monkeypatch):
    monkeypatch.setenv("COCKPIT_HOME", str(tmp_path))
    claude_mod.stash_bg_tasks(
        "abc", _stop_data([{"type": "monitor", "status": "running"}])
    )
    assert not (tmp_path / "cmux-idle-pill.err").exists()


def test_stash_bg_tasks_stopfailure_leaves_cell_unchanged(cache_dir):
    claude_mod.stash_bg_tasks(
        "abc", _stop_data([{"type": "subagent", "status": "running"}])
    )
    stop_failure = {"hook_event_name": "StopFailure", "error": "rate_limit"}
    claude_mod.stash_bg_tasks("abc", stop_failure)
    assert _bg_cell() == "1 0 0"


def test_stash_bg_tasks_skips_entries_without_a_type(cache_dir, tmp_path, monkeypatch):
    monkeypatch.setenv("COCKPIT_HOME", str(tmp_path))
    claude_mod.stash_bg_tasks(
        "abc",
        _stop_data([{"status": "running"}, {"type": "shell", "status": "running"}]),
    )
    assert _bg_cell() == "0 1 0"
    assert not (tmp_path / "cmux-idle-pill.err").exists()


def test_unknown_type_log_creates_dir_and_matches_shell_format(
    cache_dir, tmp_path, monkeypatch
):
    home = tmp_path / "fresh"
    monkeypatch.setenv("COCKPIT_HOME", str(home))
    monkeypatch.setenv("CMUX_WORKSPACE_ID", "WS-1")
    claude_mod.stash_bg_tasks(
        "abc", _stop_data([{"type": "agent", "status": "running"}])
    )
    line = (home / "cmux-idle-pill.err").read_text()
    assert re.match(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ \[WS-1\] bg-tasks: ", line)
