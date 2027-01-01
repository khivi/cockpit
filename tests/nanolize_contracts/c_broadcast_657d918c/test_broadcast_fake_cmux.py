"""`cockpit broadcast` against a fake `cmux` executable on PATH."""

from __future__ import annotations

import json
import stat
import sys

import pytest

from cockpit.broadcast import main
from cockpit.lib import deliver
from cockpit.lib.config import reset_config_cache

SCRIPT = """#!{py}
import json, os, sys
d = os.environ["FAKE_CMUX_DIR"]
args = sys.argv[1:]
with open(os.path.join(d, "log"), "a") as f:
    f.write(json.dumps(args) + "\\n")
data = json.load(open(os.path.join(d, "data.json")))
if args[:2] == ["rpc", "workspace.list"]:
    sys.stdout.write(json.dumps({{"workspaces": data["workspaces"]}}))
elif args[:1] == ["list-status"]:
    sys.stdout.write(data["status"].get(args[2], ""))
"""

IDLE = "idle=1\n"
RUNNING = "claude_code=Running\n"
PARKED = "idle=1\nparked=1\n"


class Env:
    def __init__(self, root):
        self.root = root

    def setup(self, cwds, status):
        ws = [
            {"ref": r, "id": "ID-" + r, "current_directory": str(c)}
            for r, c in cwds.items()
        ]
        (self.root / "data.json").write_text(
            json.dumps({"workspaces": ws, "status": status})
        )

    def calls(self):
        p = self.root / "log"
        if not p.exists():
            return []
        return [json.loads(x) for x in p.read_text().splitlines()]

    def sends(self):
        return [c for c in self.calls() if c[0] == "send"]

    def queued(self):
        return sorted(
            (p.parent.name.removeprefix("ID-"), e["text"])
            for p, e in deliver.all_entries()
        )


@pytest.fixture
def env(tmp_path, monkeypatch):
    d = tmp_path / "fake"
    d.mkdir()
    b = tmp_path / "bin"
    b.mkdir()
    exe = b / "cmux"
    exe.write_text(SCRIPT.format(py=sys.executable))
    exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", str(b))
    monkeypatch.setenv("FAKE_CMUX_DIR", str(d))
    monkeypatch.delenv("CMUX_WORKSPACE_ID", raising=False)
    reset_config_cache()
    yield Env(d)
    reset_config_cache()


def test_all_idle_sends_to_each_ref(env, tmp_path, capsys):
    env.setup(
        {"workspace:1": tmp_path, "workspace:2": tmp_path},
        {"workspace:1": IDLE, "workspace:2": IDLE},
    )
    assert main(["/compact"]) == 0
    out = capsys.readouterr().out
    assert out == "cockpit broadcast: queued for 2/2 workspace(s)\n"
    assert env.queued() == [("workspace:1", "/compact"), ("workspace:2", "/compact")]
    assert env.sends() == []


def test_mixed_reports_skips_and_still_sends(env, tmp_path, capsys):
    env.setup(
        {"workspace:1": tmp_path, "workspace:2": tmp_path, "workspace:3": tmp_path},
        {"workspace:1": IDLE, "workspace:2": RUNNING, "workspace:3": PARKED},
    )
    assert main(["/compact"]) == 0
    out = capsys.readouterr().out
    assert out == (
        "cockpit broadcast: queued for 1/3 workspace(s)\n"
        "  skipped 2 — re-run to retry:\n"
        "    mid-turn (1): workspace:2\n"
        "    parked (1): workspace:3\n"
    )
    assert [r for r, _ in env.queued()] == ["workspace:1"]


def test_dry_sends_nothing_and_counts_eligible(env, tmp_path, capsys):
    env.setup(
        {"workspace:1": tmp_path, "workspace:2": tmp_path},
        {"workspace:1": IDLE, "workspace:2": RUNNING},
    )
    assert main(["/compact", "--dry"]) == 0
    out = capsys.readouterr().out
    assert "dry-run — 1/2 workspace(s) would receive it" in out
    assert "skipped 1:" in out
    assert "re-run to retry" not in out
    assert env.sends() == []
    assert env.queued() == []


def test_no_workspaces_is_not_an_error(env, capsys):
    env.setup({}, {})
    assert main(["hi"]) == 0
    assert capsys.readouterr().out == "cockpit broadcast: no other workspaces found\n"


def test_worktree_scopes_exactly_never_by_prefix(env, tmp_path, capsys):
    wt = tmp_path / "wt"
    sub = wt / "sub"
    sub.mkdir(parents=True)
    other = tmp_path / "other"
    other.mkdir()
    env.setup(
        {
            "workspace:1": wt.resolve(),
            "workspace:2": wt.resolve(),
            "workspace:3": sub.resolve(),
            "workspace:4": other.resolve(),
        },
        {f"workspace:{i}": IDLE for i in range(1, 5)},
    )
    assert main(["go", "--worktree", str(wt)]) == 0
    out = capsys.readouterr().out
    assert out == f"cockpit broadcast: queued for 2/2 workspace(s) in {wt.resolve()}\n"
    assert [r for r, _ in env.queued()] == ["workspace:1", "workspace:2"]


def test_worktree_not_a_directory_exits_2(env, tmp_path, capsys):
    env.setup({"workspace:1": tmp_path}, {"workspace:1": IDLE})
    missing = tmp_path / "nope"
    assert main(["go", "--worktree", str(missing)]) == 2
    cap = capsys.readouterr()
    assert cap.err == f"cockpit broadcast: no such worktree: {missing}\n"
    assert env.sends() == []


def test_worktree_with_no_sessions_reports_scope(env, tmp_path, capsys):
    wt = tmp_path / "wt"
    wt.mkdir()
    env.setup({"workspace:1": tmp_path}, {"workspace:1": IDLE})
    assert main(["go", "--worktree", str(wt)]) == 0
    assert capsys.readouterr().out == (
        f"cockpit broadcast: no other workspaces in {wt.resolve()}\n"
    )


def test_unknown_repo_exits_2(env, tmp_path, capsys):
    env.setup({"workspace:1": tmp_path}, {"workspace:1": IDLE})
    rc = main(["go", "--repo", "zz-not-configured"])
    cap = capsys.readouterr()
    assert rc == 2
    assert cap.err.startswith(
        "cockpit broadcast: unknown repo 'zz-not-configured'; configured: "
    )
    assert env.sends() == []


def test_multiline_message_queues_whole(env, tmp_path):
    env.setup({"workspace:1": tmp_path}, {"workspace:1": IDLE})
    assert main(["a\nb"]) == 0
    assert [t.endswith("] a\nb") for _, t in env.queued()] == [True]
    assert env.sends() == []


def test_broken_backend_returns_one(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("PATH", str(tmp_path))
    reset_config_cache()
    assert main(["x"]) == 1
    cap = capsys.readouterr()
    assert cap.err.startswith("cockpit broadcast: workspace backend unavailable:")
    assert cap.out == ""
