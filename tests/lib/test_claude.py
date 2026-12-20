"""Tests for cockpit/lib/claude.py — stash_from_stdin parser."""

from __future__ import annotations

import json
import re
from typing import Any

import pytest

import cockpit.lib.claude as claude_mod

# ── stash_from_stdin (lib.claude) ──────────────────────────────────────────


def test_stash_writes_context_rate_transcript(cache_dir):
    blob = json.dumps(
        {
            "session_id": "abc",
            "model": {"display_name": "Opus 4.7 (1M context)"},
            "transcript_path": "/tmp/t.jsonl",
            "context_window": {"used_percentage": 12, "context_window_size": 1000000},
            "rate_limits": {
                "five_hour": {
                    "used_percentage": 4.6,
                    "resets_at": "2026-05-21T15:00:00Z",
                }
            },
        }
    ).encode()
    mutated, sid = claude_mod.stash_from_stdin(blob)
    assert sid == "abc"
    out = json.loads(mutated)
    assert out["model"]["display_name"] == "Opus 4.7"
    assert (cache_dir / "context-abc").read_text() == "12 1000000"
    assert (cache_dir / "transcript-path-abc").read_text() == "/tmp/t.jsonl"
    assert (cache_dir / "rate-limit-5h-abc").read_text() == "5 2026-05-21T15:00:00Z"


def test_stash_no_session_id_uses_unsuffixed_files(cache_dir):
    blob = json.dumps(
        {
            "context_window": {"used_percentage": 50, "context_window_size": 200000},
            "transcript_path": "/tmp/t.jsonl",
        }
    ).encode()
    mutated, sid = claude_mod.stash_from_stdin(blob)
    assert sid is None
    assert (cache_dir / "context").read_text() == "50 200000"
    assert (cache_dir / "transcript-path").read_text() == "/tmp/t.jsonl"


def test_stash_handles_malformed_json(cache_dir):
    mutated, sid = claude_mod.stash_from_stdin(b"not json")
    assert mutated == b"not json"
    assert sid is None
    assert not any(cache_dir.iterdir())


def test_stash_handles_empty_blob(cache_dir):
    mutated, sid = claude_mod.stash_from_stdin(b"")
    assert mutated == b""
    assert sid is None


def test_stash_strips_only_trailing_paren_suffix(cache_dir):
    blob = json.dumps({"model": {"display_name": "Claude 4.7 (something)"}}).encode()
    mutated, _ = claude_mod.stash_from_stdin(blob)
    assert json.loads(mutated)["model"]["display_name"] == "Claude 4.7"


def test_stash_coerces_iso_resets_at_to_epoch(cache_dir):
    """cship 1.7.x rejects the entire JSON if `resets_at` is a string;
    when it does, the footer renders empty. Coerce ISO → epoch in the
    outgoing blob so cship's u64 parser is satisfied."""
    blob = json.dumps(
        {
            "session_id": "x",
            "rate_limits": {
                "five_hour": {
                    "used_percentage": 4.6,
                    "resets_at": "2026-05-22T15:00:00Z",
                }
            },
        }
    ).encode()
    mutated, _ = claude_mod.stash_from_stdin(blob)
    out = json.loads(mutated)
    epoch = out["rate_limits"]["five_hour"]["resets_at"]
    assert isinstance(epoch, int), f"resets_at not coerced: {epoch!r}"
    assert epoch == 1779462000


def test_stash_leaves_numeric_resets_at_alone(cache_dir):
    """Numeric `resets_at` is already what cship wants — don't touch it."""
    blob = json.dumps(
        {
            "session_id": "x",
            "rate_limits": {
                "five_hour": {"used_percentage": 1, "resets_at": 1779462000},
            },
        }
    ).encode()
    mutated, _ = claude_mod.stash_from_stdin(blob)
    out = json.loads(mutated)
    assert out["rate_limits"]["five_hour"]["resets_at"] == 1779462000


def test_stash_leaves_unparseable_resets_at_alone(cache_dir):
    """If the string can't be parsed as ISO, leave it. cship will still
    reject this case — but that's an upstream schema bug, not ours to
    silently mask."""
    blob = json.dumps(
        {
            "session_id": "x",
            "rate_limits": {
                "five_hour": {"used_percentage": 1, "resets_at": "garbage"},
            },
        }
    ).encode()
    mutated, _ = claude_mod.stash_from_stdin(blob)
    out = json.loads(mutated)
    assert out["rate_limits"]["five_hour"]["resets_at"] == "garbage"


def _rate_blob(**windows):
    return json.dumps({"session_id": "r", "rate_limits": windows}).encode()


def test_stash_rate_limit_both_windows(cache_dir):
    claude_mod.stash_from_stdin(
        _rate_blob(
            five_hour={"used_percentage": 4, "resets_at": "2026-05-21T15:00:00Z"},
            seven_day={"used_percentage": 30.6, "resets_at": "2026-05-25T00:00:00Z"},
        )
    )
    assert (cache_dir / "rate-limit-5h-r").read_text() == (
        "4 2026-05-21T15:00:00Z 31 2026-05-25T00:00:00Z"
    )


def test_stash_rate_limit_seven_day_only(cache_dir):
    mutated, _ = claude_mod.stash_from_stdin(
        _rate_blob(
            seven_day={"used_percentage": 12, "resets_at": "2026-05-22T15:00:00Z"}
        )
    )
    assert (cache_dir / "rate-limit-5h-r").read_text() == "- - 12 2026-05-22T15:00:00Z"
    assert json.loads(mutated)["rate_limits"]["seven_day"]["resets_at"] == 1779462000


def test_stash_rate_limit_five_hour_only_keeps_legacy_format(cache_dir):
    claude_mod.stash_from_stdin(
        _rate_blob(
            five_hour={"used_percentage": 4, "resets_at": "2026-05-21T15:00:00Z"}
        )
    )
    assert (cache_dir / "rate-limit-5h-r").read_text() == "4 2026-05-21T15:00:00Z"


# ── stash: model + permission_mode caches ──────────────────────────────────


def test_stash_writes_model_cache(cache_dir):
    blob = json.dumps(
        {
            "session_id": "S",
            "model": {"display_name": "Opus 4.7 (1M context)"},
        }
    ).encode()
    claude_mod.stash_from_stdin(blob)
    assert (cache_dir / "model-S").read_text() == "Opus 4.7"


def test_stash_writes_permission_mode_cache(cache_dir):
    blob = json.dumps({"session_id": "S", "permission_mode": "plan"}).encode()
    claude_mod.stash_from_stdin(blob)
    assert (cache_dir / "permission-mode-S").read_text() == "plan"


def test_stash_skips_empty_permission_mode(cache_dir):
    blob = json.dumps({"session_id": "S", "permission_mode": ""}).encode()
    claude_mod.stash_from_stdin(blob)
    assert not (cache_dir / "permission-mode-S").exists()


# ── stash: cost cache ──────────────────────────────────────────────────────


def test_stash_writes_cost_cache(cache_dir):
    blob = json.dumps(
        {
            "session_id": "S",
            "cost": {"total_cost_usd": 0.4237},
        }
    ).encode()
    claude_mod.stash_from_stdin(blob)
    assert (cache_dir / "cost-S").read_text() == "0.4237"


def test_stash_writes_zero_cost(cache_dir):
    """Zero is a valid cost (session just started). The emitter hides
    the pill at $0.00, but the cache write itself must not skip — that
    way a refresh from a non-zero back to zero (rare, but possible if
    Claude Code reports per-message cost) keeps the cache in sync."""
    blob = json.dumps({"session_id": "S", "cost": {"total_cost_usd": 0}}).encode()
    claude_mod.stash_from_stdin(blob)
    assert (cache_dir / "cost-S").read_text() == "0.0000"


def test_stash_skips_missing_cost(cache_dir):
    blob = json.dumps({"session_id": "S"}).encode()
    claude_mod.stash_from_stdin(blob)
    assert not (cache_dir / "cost-S").exists()


def test_stash_skips_non_numeric_cost(cache_dir):
    blob = json.dumps(
        {"session_id": "S", "cost": {"total_cost_usd": "not-a-number"}}
    ).encode()
    claude_mod.stash_from_stdin(blob)
    assert not (cache_dir / "cost-S").exists()


def test_stash_skips_negative_cost(cache_dir):
    """Defensive: negative cost shouldn't be possible, but if Claude Code
    ever ships a bug that sends one, don't poison the cache."""
    blob = json.dumps({"session_id": "S", "cost": {"total_cost_usd": -1.5}}).encode()
    claude_mod.stash_from_stdin(blob)
    assert not (cache_dir / "cost-S").exists()


# ── stash_bg_tasks (Stop hook payload) ────────────────────────────────────


def _stop_blob(tasks, sid="abc"):
    payload = {"hook_event_name": "Stop", "background_tasks": tasks}
    if sid is not None:
        payload["session_id"] = sid
    return json.dumps(payload).encode()


def _bg_cell(sid="abc"):
    from cockpit.lib.cache import read_text, session_cache

    return read_text(session_cache("bg-tasks", sid))


@pytest.mark.covers("cache.bg-tasks-count~1")
def test_stash_bg_tasks_counts_running_by_kind(cache_dir):
    claude_mod.stash_bg_tasks(
        _stop_blob(
            [
                {"id": "a1", "type": "subagent", "status": "running"},
                {"id": "w1", "type": "workflow", "status": "running"},
                {"id": "a2", "type": "subagent", "status": "completed"},
                {"id": "b1", "type": "shell", "status": "running"},
                {"id": "m1", "type": "monitor", "status": "running"},
                {"id": "t1", "type": "teammate", "status": "running"},
            ]
        )
    )
    assert _bg_cell() == "2 1 1"


@pytest.mark.covers("cache.bg-tasks-empty~2")
@pytest.mark.parametrize(
    "tasks",
    [[], [{"id": "b1", "type": "shell", "status": "completed"}]],
)
def test_stash_bg_tasks_removes_cell_when_nothing_runs(cache_dir, tasks):
    claude_mod.stash_bg_tasks(_stop_blob([{"type": "shell", "status": "running"}]))
    assert _bg_cell() == "0 1 0"
    claude_mod.stash_bg_tasks(_stop_blob(tasks))
    assert _bg_cell() == ""


@pytest.mark.covers("cache.bg-tasks-no-sid~1")
def test_stash_bg_tasks_without_sid_writes_no_unkeyed_cell(cache_dir):
    claude_mod.stash_bg_tasks(
        _stop_blob([{"type": "shell", "status": "running"}], sid=None)
    )
    assert _bg_cell(None) == ""


def test_stash_bg_tasks_ignores_malformed_payload(cache_dir):
    claude_mod.stash_bg_tasks(b"not json")
    claude_mod.stash_bg_tasks(b"[]")
    assert list(cache_dir.iterdir()) == []


@pytest.mark.covers("cache.bg-tasks-count~1")
def test_idle_pill_stop_writes_cell_and_execs_with_payload_on_stdin(
    cache_dir, monkeypatch
):
    import io
    import os
    import sys

    from cockpit import cli

    blob = _stop_blob([{"type": "subagent", "status": "running"}])
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(blob)))
    seen: dict[str, Any] = {}
    real_dup2 = os.dup2

    def fake_dup2(src, dst):
        if dst != 0:
            return real_dup2(src, dst)
        seen["stdin"] = os.pread(src, len(blob) + 1, 0)
        seen["dst"] = dst
        return dst

    def fake_execvp(file, args):
        seen["args"] = args

    monkeypatch.setattr(os, "dup2", fake_dup2)
    monkeypatch.setattr(os, "execvp", fake_execvp)
    cli.main(["idle-pill", "stop"])
    assert seen["dst"] == 0
    assert seen["stdin"] == blob
    assert seen["args"][0] == "bash"
    assert seen["args"][-1] == "stop"
    assert _bg_cell() == "1 0 0"


def test_stash_bg_tasks_logs_unknown_type_labels(cache_dir, tmp_path, monkeypatch):
    monkeypatch.setenv("COCKPIT_HOME", str(tmp_path))
    claude_mod.stash_bg_tasks(
        _stop_blob(
            [
                {"type": "agent", "status": "running"},
                {"type": "teammate", "status": "running"},
                {"type": "shell", "status": "running"},
            ]
        )
    )
    log = (tmp_path / "cmux-idle-pill.err").read_text()
    assert "unknown task type(s) ['agent']" in log
    assert "teammate" not in log
    assert _bg_cell() == "0 1 0"


def test_stash_bg_tasks_known_types_log_nothing(cache_dir, tmp_path, monkeypatch):
    monkeypatch.setenv("COCKPIT_HOME", str(tmp_path))
    claude_mod.stash_bg_tasks(_stop_blob([{"type": "monitor", "status": "running"}]))
    assert not (tmp_path / "cmux-idle-pill.err").exists()


@pytest.mark.covers("cache.bg-tasks-empty~2")
def test_stash_bg_tasks_stopfailure_leaves_cell_unchanged(cache_dir):
    claude_mod.stash_bg_tasks(_stop_blob([{"type": "subagent", "status": "running"}]))
    stop_failure = {
        "session_id": "abc",
        "hook_event_name": "StopFailure",
        "error": "rate_limit",
    }
    claude_mod.stash_bg_tasks(json.dumps(stop_failure).encode())
    assert _bg_cell() == "1 0 0"


def test_stash_bg_tasks_skips_entries_without_a_type(cache_dir, tmp_path, monkeypatch):
    monkeypatch.setenv("COCKPIT_HOME", str(tmp_path))
    claude_mod.stash_bg_tasks(
        _stop_blob([{"status": "running"}, {"type": "shell", "status": "running"}])
    )
    assert _bg_cell() == "0 1 0"
    assert not (tmp_path / "cmux-idle-pill.err").exists()


def test_unknown_type_log_creates_dir_and_matches_shell_format(
    cache_dir, tmp_path, monkeypatch
):
    home = tmp_path / "fresh"
    monkeypatch.setenv("COCKPIT_HOME", str(home))
    monkeypatch.setenv("CMUX_WORKSPACE_ID", "WS-1")
    claude_mod.stash_bg_tasks(_stop_blob([{"type": "agent", "status": "running"}]))
    line = (home / "cmux-idle-pill.err").read_text()
    assert re.match(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ \[WS-1\] bg-tasks: ", line)


def test_idle_pill_stop_still_execs_when_replay_fails(cache_dir, monkeypatch):
    import io
    import os
    import sys
    import tempfile

    from cockpit import cli

    blob = _stop_blob([{"type": "shell", "status": "running"}])
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(blob)))

    def no_tmp(*a, **k):
        raise OSError("disk full")

    seen: dict[str, Any] = {}
    monkeypatch.setattr(tempfile, "TemporaryFile", no_tmp)
    monkeypatch.setattr(os, "execvp", lambda f, args: seen.setdefault("args", args))
    cli.main(["idle-pill", "stop"])
    assert seen["args"][-1] == "stop"
    assert _bg_cell() == "0 1 0"
