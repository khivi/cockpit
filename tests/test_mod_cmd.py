"""Tests for cockpit/mod_cmd.py — the verbs the cockpit mod runs."""

from __future__ import annotations

import io
import json
import os
import re
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

import cockpit.lib.cache as cache_mod
from cockpit import cli, mod_cmd
from cockpit.lib.cache import atomic_write, cwd_cache, read_text, session_cache
from cockpit.lib.colors import bold_violet, slate

WS = "E42603F6-ABEA-4B08-8F36-BE9AE8C6D75B"


@pytest.fixture
def cells(tmp_path: Path, monkeypatch) -> Path:
    cdir = tmp_path / "cockpit-cache"
    cdir.mkdir()
    monkeypatch.setattr(cache_mod, "FLAT_CACHE_DIR", cdir)
    return cdir


class FakeCmux:
    """A cmux whose `list-status` reflects the pill writes made through it."""

    def __init__(self, pills: dict[str, str] | None = None) -> None:
        self.pills = dict(pills or {})
        self.calls: list[tuple] = []

    def __call__(self, *args, **_kwargs):
        self.calls.append(args)
        if args[0] == "set-status":
            self.pills[args[1]] = args[2]
        elif args[0] == "clear-status":
            self.pills.pop(args[1], None)
        elif args[0] == "list-status":
            return "".join(f"{k}={v}\n" for k, v in self.pills.items())
        return ""


@pytest.fixture
def pills(monkeypatch):
    fake = FakeCmux({"idle": "idle", "blocked": "permission"})
    monkeypatch.setenv("CMUX_WORKSPACE_ID", WS)
    monkeypatch.setattr("cockpit.lib.cmux.cmux", fake)
    monkeypatch.setattr(mod_cmd, "PILL_RETRY_SECONDS", 0)
    return fake


def _run(argv: list[str], stdin: bytes = b"") -> int:
    with patch.object(sys, "stdin", io.TextIOWrapper(io.BytesIO(stdin))):
        return cli.main(["mod", *argv])


def _usage(**over) -> dict:
    usage = {
        "context": {"tokens": 42000, "window": 200000, "percent": 21.4},
        "cost": {"usd": 0.12345},
        "rateLimits": [
            {
                "kind": "five_hour",
                "percentUsed": 4.4,
                "resetsAt": "2026-12-28T15:00:00Z",
            },
            {
                "kind": "seven_day",
                "percentUsed": 31,
                "resetsAt": "2027-01-02T00:00:00Z",
            },
        ],
    }
    usage.update(over)
    return usage


# ── stash ────────────────────────────────────────────────────────────────────


@pytest.mark.covers("mod.stash~1")
def test_stash_writes_the_six_session_cells(cells):
    blob = {
        "model": "Opus 5.5 (1M context)",
        "permission_mode": "plan",
        "transcript_path": "/t/s1.jsonl",
        "usage": _usage(),
    }
    assert _run(["stash", "--sid", "s1"], json.dumps(blob).encode()) == 0
    got = {
        stem: read_text(session_cache(stem, "s1"))
        for stem in (
            "model",
            "permission-mode",
            "transcript-path",
            "context",
            "cost",
            "rate-limit-5h",
        )
    }
    assert got == {
        "model": "Opus 5.5",
        "permission-mode": "plan",
        "transcript-path": "/t/s1.jsonl",
        "context": "21 200000",
        "cost": "0.1235",
        "rate-limit-5h": "4 2026-12-28T15:00:00Z 31 2027-01-02T00:00:00Z",
    }


@pytest.mark.covers("mod.stash~1")
@pytest.mark.parametrize("raw", ["claude-opus-5-5[1m]", "claude-opus-5-5"])
def test_stash_strips_a_bracketed_model_suffix(cells, raw):
    _run(["stash", "--sid", "s1"], json.dumps({"model": raw}).encode())
    assert read_text(session_cache("model", "s1")) == "claude-opus-5-5"


@pytest.mark.covers("mod.stash~1")
def test_stash_leaves_cells_the_json_lacks(cells):
    atomic_write(session_cache("cost", "s1"), "9.0000")
    atomic_write(session_cache("model", "s1"), "Opus")
    _run(["stash", "--sid", "s1"], json.dumps({"permission_mode": "auto"}).encode())
    assert read_text(session_cache("cost", "s1")) == "9.0000"
    assert read_text(session_cache("model", "s1")) == "Opus"
    assert read_text(session_cache("permission-mode", "s1")) == "auto"


def test_stash_writes_placeholders_for_a_missing_window(cells):
    usage = _usage(
        rateLimits=[{"kind": "five_hour", "percentUsed": 7, "resetsAt": "x"}]
    )
    _run(["stash", "--sid", "s1"], json.dumps({"usage": usage}).encode())
    assert read_text(session_cache("rate-limit-5h", "s1")) == "7 x - -"


@pytest.mark.parametrize("blob", [b"", b"not json", b"[1]"])
def test_stash_ignores_garbage(cells, blob):
    assert _run(["stash", "--sid", "s1"], blob) == 0
    assert list(cells.iterdir()) == []


# ── pills ────────────────────────────────────────────────────────────────────


@pytest.mark.covers("mod.state-busy~1")
def test_busy_clears_idle_and_blocked(pills):
    assert _run(["state", "busy"]) == 0
    assert pills.pills == {}


@pytest.mark.covers("mod.state-waiting~1")
@pytest.mark.parametrize(
    ("tool", "reason"),
    [
        ("AskUserQuestion", "question"),
        ("ExitPlanMode", "plan"),
        ("Bash", "permission"),
        ("", "permission"),
    ],
)
def test_waiting_names_the_dialog(pills, tool, reason):
    _run(["state", "waiting", "--tool", tool])
    assert pills.pills == {"blocked": reason}


@pytest.mark.covers("mod.stop-idle~2")
def test_stop_at_rest_sets_idle_and_clears_blocked(pills, cells):
    blob = {"background_tasks": [{"type": "shell", "status": "running"}]}
    _run(["stop", "--sid", "s1", "--cwd", "/w"], json.dumps(blob).encode())
    assert pills.pills == {"idle": "idle"}


@pytest.mark.covers("mod.stop-idle~2")
def test_stop_sets_idle_despite_crons_and_running_subagent(pills, cells):
    blob = {
        "session_crons": [{"id": "c1", "recurring": True}],
        "background_tasks": [
            {"type": "subagent", "status": "running"},
            {"type": "workflow", "status": "running"},
        ],
    }
    _run(["stop", "--sid", "s1", "--cwd", "/w"], json.dumps(blob).encode())
    assert pills.pills == {"idle": "idle"}


def test_a_dropped_pill_write_is_retried(pills, cells):
    pills.pills.clear()
    dropped = {"n": 0}
    real = pills.__call__

    def flaky(*args, **kw):
        if args[0] == "set-status" and dropped["n"] == 0:
            dropped["n"] += 1
            pills.calls.append(args)
            return ""
        return real(*args, **kw)

    with patch("cockpit.lib.cmux.cmux", flaky):
        _run(["stop", "--sid", "s1", "--cwd", "/w"], b"{}")
    assert pills.pills == {"idle": "idle"}
    assert sum(c[0] == "set-status" for c in pills.calls) == 2
    assert sum(c[0] == "clear-status" for c in pills.calls) == 0


def test_an_already_correct_pill_state_issues_no_writes(pills, cells):
    pills.pills.clear()
    pills.pills["idle"] = "idle"
    _run(["stop", "--sid", "s1", "--cwd", "/w"], b"{}")
    assert [c[0] for c in pills.calls] == ["list-status"]
    assert pills.pills == {"idle": "idle"}


def test_pills_are_verified_with_one_list_status_per_try(pills, cells):
    _run(["stop", "--sid", "s1", "--cwd", "/w"], b"{}")
    # one read to diff against, one to verify the single pill written (blocked)
    assert [c[0] for c in pills.calls] == ["list-status", "clear-status", "list-status"]


@pytest.mark.covers("mod.state-liveness~2")
@pytest.mark.parametrize(
    "argv",
    [
        ["state", "busy"],
        ["state", "waiting", "--tool", "Bash"],
        ["stop", "--sid", "s1", "--cwd", "/w"],
    ],
)
def test_no_workspace_id_writes_no_pill(monkeypatch, cells, argv):
    fake = FakeCmux()
    monkeypatch.delenv("CMUX_WORKSPACE_ID", raising=False)
    monkeypatch.setattr("cockpit.lib.cmux.cmux", fake)
    _run(argv, b"{}")
    assert fake.calls == []


class GoneCmux(FakeCmux):
    """`list-status` fails the way cmux does for a closed workspace."""

    def __call__(self, *args, **kw):
        self.calls.append(args)
        if args[0] == "list-status":
            raise RuntimeError("cmux list-status failed: Error: Tab not found")
        return ""


@pytest.mark.covers("mod.state-liveness~2")
@pytest.mark.parametrize(
    "argv",
    [["state", "busy"], ["stop", "--sid", "s1", "--cwd", "/w"]],
)
def test_a_closed_workspace_gets_no_writes_and_no_retries(monkeypatch, cells, argv):
    fake = GoneCmux()
    monkeypatch.setenv("CMUX_WORKSPACE_ID", WS)
    monkeypatch.setattr("cockpit.lib.cmux.cmux", fake)
    _run(argv, b"{}")
    assert [c[0] for c in fake.calls] == ["list-status"]


def test_a_live_workspace_with_no_pills_still_gets_written(pills, cells):
    pills.pills.clear()
    _run(["stop", "--sid", "s1", "--cwd", "/w"], b"{}")
    assert pills.pills == {"idle": "idle"}


# ── bg-tasks through `mod stop` ──────────────────────────────────────────────


def _stop(cells, tasks, sid="s1"):
    payload = {} if tasks is None else {"background_tasks": tasks}
    _run(["stop", "--sid", sid, "--cwd", "/w"], json.dumps(payload).encode())


@pytest.mark.covers("cache.bg-tasks-count~2")
def test_stop_writes_running_counts(monkeypatch, cells):
    monkeypatch.delenv("CMUX_WORKSPACE_ID", raising=False)
    _stop(
        cells,
        [
            {"type": "subagent", "status": "running"},
            {"type": "workflow", "status": "running"},
            {"type": "shell", "status": "running"},
            {"type": "monitor", "status": "running"},
            {"type": "subagent", "status": "completed"},
        ],
    )
    assert read_text(session_cache("bg-tasks", "s1")) == "2 1 1"


@pytest.mark.covers("cache.bg-tasks-empty~3")
def test_stop_removes_the_cell_when_nothing_runs_and_keeps_it_without_an_array(
    monkeypatch, cells
):
    monkeypatch.delenv("CMUX_WORKSPACE_ID", raising=False)
    _stop(cells, [{"type": "shell", "status": "running"}])
    _stop(cells, None)
    assert read_text(session_cache("bg-tasks", "s1")) == "0 1 0"
    _stop(cells, [])
    assert read_text(session_cache("bg-tasks", "s1")) == ""


@pytest.mark.covers("cache.bg-tasks-no-sid~2")
def test_stop_without_a_session_id_writes_no_cell(monkeypatch, cells):
    monkeypatch.delenv("CMUX_WORKSPACE_ID", raising=False)
    _stop(cells, [{"type": "shell", "status": "running"}], sid="")
    assert list(cells.iterdir()) == []


# ── footer ───────────────────────────────────────────────────────────────────


def _git_worktree(tmp_path: Path) -> Path:
    import subprocess

    wt = tmp_path / "wt"
    wt.mkdir()
    subprocess.run(["git", "init", "-q", str(wt)], check=True)
    return wt.resolve()


@pytest.mark.covers("mod.footer~2")
def test_footer_prints_two_coloured_lines_with_icons(
    tmp_path, cells, capsys, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    wt = _git_worktree(tmp_path)
    atomic_write(session_cache("model", "s1"), "Opus")
    atomic_write(session_cache("cost", "s1"), "1.5000")
    atomic_write(cwd_cache("git-branch", wt), "khivi/PE-7-x")
    atomic_write(cwd_cache("pr-num", wt), "42")
    atomic_write(cwd_cache("pr-title", wt), "evil\x1b]8;;http://x\x07title\x1b[31m")
    with patch("cockpit.lib.config.statusline_hidden", return_value={"cost"}):
        _run(["footer", "--cwd", str(wt / "."), "--sid", "s1"])
    out = json.loads(capsys.readouterr().out)
    line1, line2 = out["text"].split("\n")
    assert line1.startswith(slate("🤖 Opus"))
    assert "$" not in out["text"]
    assert line2.startswith(bold_violet("◫ PE-7") + "   ")
    assert slate("🔗 #42") in line2
    assert line2.index("◫") < line2.index("🔗 #42") < line2.index("📄")
    assert out["short"].count("\x1b") == 0
    assert "#42" in out["short"]
    # Only the printers' own SGR survives: the cell's ESC and BEL are neutralized.
    stripped = re.sub(r"\x1b\[[0-9;]*m", "", out["text"])
    assert "\x1b" not in stripped
    assert not any(ord(ch) < 0x20 and ch != "\n" for ch in stripped)


@pytest.mark.covers("mod.footer~2")
def test_footer_leaves_env_and_cwd_untouched(tmp_path, cells, capsys, monkeypatch):
    monkeypatch.chdir(tmp_path)
    wt = _git_worktree(tmp_path)
    atomic_write(session_cache("model", "s1"), "Opus")
    atomic_write(cwd_cache("git-branch", wt), "feat-x")
    atomic_write(cwd_cache("pr-num", wt), "42")
    env_before = dict(os.environ)
    cwd_before = Path.cwd()
    _run(["footer", "--cwd", str(wt), "--sid", "s1"])
    out = json.loads(capsys.readouterr().out)
    assert "🤖 Opus" in out["text"]
    assert "#42" in out["text"]
    assert dict(os.environ) == env_before
    assert Path.cwd() == cwd_before


@pytest.mark.covers("mod.footer~2")
def test_footer_reads_no_source_state(tmp_path, cells, capsys, monkeypatch):
    monkeypatch.chdir(tmp_path)
    wt = _git_worktree(tmp_path)
    reached: list[str] = []
    with (
        patch(
            "cockpit.lib.cmux.cmux", side_effect=lambda *a, **k: reached.append("cmux")
        ),
    ):
        _run(["footer", "--cwd", str(wt), "--sid", "s1"])
    assert set(json.loads(capsys.readouterr().out)) == {
        "action",
        "text",
        "short",
        "pr",
        "toasts",
    }
    assert reached == []
    assert list(cells.iterdir()) == []


def test_footer_carries_the_pr_snapshot_and_toast_switch(
    tmp_path, cells, capsys, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    wt = _git_worktree(tmp_path)
    atomic_write(cwd_cache("git-branch", wt), "feat-x")
    pdir = tmp_path / "pr-cache"
    pdir.mkdir()
    monkeypatch.setattr(cache_mod, "CACHE_DIR", pdir)
    (pdir / "r__pr-42.json").write_text(
        json.dumps(
            {
                "number": 42,
                "branch": "feat-x",
                "cwd": str(wt),
                "ci": "failed:1",
                "review": "APPROVED",
                "state": "OPEN",
                "title": "ignored",
            }
        )
    )
    cache_mod.republish_pr_caches_from_disk({str(wt): "feat-x"})
    with patch("cockpit.lib.config.mod_toasts", return_value=False):
        _run(["footer", "--cwd", str(wt), "--sid", "s1"])
    out = json.loads(capsys.readouterr().out)
    assert out["pr"] == {
        "number": 42,
        "ci": "failed:1",
        "review": "APPROVED",
        "state": "OPEN",
    }
    assert out["toasts"] is False


def test_footer_without_a_pr_has_null_pr(tmp_path, cells, capsys, monkeypatch):
    monkeypatch.chdir(tmp_path)
    wt = _git_worktree(tmp_path)
    monkeypatch.setattr(cache_mod, "CACHE_DIR", tmp_path / "none")
    _run(["footer", "--cwd", str(wt), "--sid", "s1"])
    out = json.loads(capsys.readouterr().out)
    assert out["pr"] is None
    assert out["toasts"] is True


def test_footer_survives_a_malformed_pr_snapshot(tmp_path, cells, capsys, monkeypatch):
    monkeypatch.chdir(tmp_path)
    wt = _git_worktree(tmp_path)
    atomic_write(cwd_cache("pr-snapshot", wt), "{not json")
    atomic_write(cwd_cache("git-branch", wt), "feature")
    _run(["footer", "--cwd", str(wt), "--sid", "s1"])
    out = json.loads(capsys.readouterr().out)
    assert out["pr"] is None
    assert out["text"]


def test_footer_pr_is_null_once_the_worktree_leaves_the_branch(
    tmp_path, cells, capsys, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    wt = _git_worktree(tmp_path)
    pdir = tmp_path / "pr-cache"
    pdir.mkdir()
    monkeypatch.setattr(cache_mod, "CACHE_DIR", pdir)
    (pdir / "r__pr-42.json").write_text(
        json.dumps({"number": 42, "branch": "feat-x", "cwd": str(wt), "state": "OPEN"})
    )
    cache_mod.republish_pr_caches_from_disk({str(wt): "feat-x"})
    cache_mod.republish_pr_caches_from_disk({str(wt): "other"})
    _run(["footer", "--cwd", str(wt), "--sid", "s1"])
    assert json.loads(capsys.readouterr().out)["pr"] is None


def test_dir_prints_the_delivery_root(capsys):
    from cockpit.lib import deliver

    _run(["dir"])
    assert capsys.readouterr().out.strip() == str(deliver.STATE_DIR)


# ── retired shims ────────────────────────────────────────────────────────────


@pytest.mark.covers("mod.shims~1")
@pytest.mark.parametrize("sub", ["statusline", "idle-pill", "seed"])
def test_retired_shims_exit_zero_and_write_nothing(sub, cells, capsys, monkeypatch):
    fake = FakeCmux()
    monkeypatch.setattr("cockpit.lib.cmux.cmux", fake)
    monkeypatch.setenv("CMUX_WORKSPACE_ID", WS)
    with patch.object(
        sys, "stdin", io.TextIOWrapper(io.BytesIO(b'{"session_id":"s"}'))
    ):
        assert cli.main([sub, "stop"]) == 0
    assert capsys.readouterr() == ("", "")
    assert fake.calls == []
    assert list(cells.iterdir()) == []


def test_footer_field_lists_agree():
    from cockpit import footer_fields
    from cockpit.lib import config

    assert set(config.STATUSLINE_FIELDS) == set(footer_fields.FIELDS)
    band = (
        set(footer_fields.SESSION_FIELDS)
        | set(footer_fields.LINE1_FIELDS)
        | set(footer_fields.LINE2_FIELDS)
        | set(footer_fields.SHORT_FIELDS)
    )
    assert band <= set(footer_fields.FIELDS)


def test_action_text_covers_every_actionable_issue():
    from cockpit.lib.gh import ACTION_TEXT, ACTIONABLE_ISSUES

    assert set(ACTION_TEXT) == set(ACTIONABLE_ISSUES)


def test_verb_failure_other_than_oserror_still_exits_zero(capsys, monkeypatch):
    def boom(*_a, **_k):
        raise ValueError("bad payload")

    monkeypatch.setattr(mod_cmd, "stop", boom)
    assert _run(["stop", "--sid", "s", "--cwd", "/tmp"], b"{}") == 0
    assert "cockpit mod stop: bad payload" in capsys.readouterr().err


@pytest.mark.covers("mod.footer-action~1")
def test_footer_action_follows_the_pr_nudge_cell(tmp_path, cells, capsys, monkeypatch):
    monkeypatch.chdir(tmp_path)
    wt = _git_worktree(tmp_path)
    atomic_write(cwd_cache("git-branch", wt), "feat-x")
    atomic_write(cwd_cache("pr-num", wt), "42")
    _run(["footer", "--cwd", str(wt), "--sid", "s1"])
    assert json.loads(capsys.readouterr().out)["action"] == ""
    atomic_write(cwd_cache("pr-nudge", wt), "2 unresolved \x1b threads")
    _run(["footer", "--cwd", str(wt), "--sid", "s1"])
    out = json.loads(capsys.readouterr().out)
    assert out["action"].startswith("🔔")
    assert "2 unresolved" in out["action"]
    assert "\x1b" not in out["action"]


@pytest.mark.covers("mod.footer-action~1")
def test_footer_action_names_the_issue_in_words(tmp_path, cells, capsys, monkeypatch):
    monkeypatch.chdir(tmp_path)
    wt = _git_worktree(tmp_path)
    atomic_write(cwd_cache("git-branch", wt), "feat-x")
    atomic_write(cwd_cache("pr-nudge", wt), "ci")
    _run(["footer", "--cwd", str(wt), "--sid", "s1"])
    assert json.loads(capsys.readouterr().out)["action"].endswith("CI failing")
