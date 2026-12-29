"""End-to-end check of `cockpit mod stop` against a real cmux.

The unit suite drives the verb through a fake `cmux`, so it cannot see
cmux itself drift: a renamed `set-status`/`list-status` flag, a changed
`list-status` line format, or a rejected value. This test runs the real CLI into a throwaway workspace and reads the
`idle=` pill back from real cmux, plus the `bg-tasks` footer string.

Run it after a cmux upgrade:

    cmux installed · COCKPIT_E2E_LIVE_IDLE=1
    COCKPIT_E2E_LIVE_IDLE=1 pytest tests/e2e/test_bg_tasks_live.py

The workspace cwd is a `tmp_path` outside every registered repo, so a running
daemon ignores it, and teardown closes it in a `finally`. Payloads are
hand-written, so a change in what Claude Code sends is out of scope here.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from uuid import uuid4

import pytest

from cockpit.lib.cmux import cmux_close_workspace_best_effort, spawn_workspace

pytestmark = [
    pytest.mark.real_backend,
    pytest.mark.skipif(shutil.which("cmux") is None, reason="cmux not installed"),
    pytest.mark.skipif(
        os.environ.get("COCKPIT_E2E_LIVE_IDLE") != "1",
        reason="writes to a real cmux workspace; opt in with COCKPIT_E2E_LIVE_IDLE=1",
    ),
]

_SID = "e2e-bg-tasks"
_PILL_TIMEOUT_SECONDS = 10.0


def _workspace_id(ref: str) -> str:
    out = subprocess.run(
        ["cmux", "workspace", "list", "--json"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    for ws in json.loads(out)["workspaces"]:
        if ws.get("ref") == ref:
            return str(ws["id"])
    raise AssertionError(f"{ref} not in cmux workspace list")


def _idle_set(ws_id: str) -> bool:
    out = subprocess.run(
        ["cmux", "list-status", "--workspace", ws_id],
        capture_output=True,
        text=True,
        check=False,
    ).stdout
    return any(line.lstrip().startswith("idle=") for line in out.splitlines())


def _idle_reaches(ws_id: str, want: bool) -> bool:
    # cmux applies a status write asynchronously, so poll.
    deadline = time.monotonic() + _PILL_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        if _idle_set(ws_id) is want:
            return True
        time.sleep(0.25)
    return False


def test_stop_hook_drives_real_cmux_and_footer(tmp_path):
    ws_cwd = tmp_path / "ws"
    ws_cwd.mkdir()
    ref = spawn_workspace(f"cockpit-e2e-{uuid4().hex[:8]}", ws_cwd, "sleep 600")
    assert ref is not None, "cmux did not report a ref for the new workspace"
    try:
        env = {
            **os.environ,
            "CMUX_WORKSPACE_ID": _workspace_id(ref),
            "TMPDIR": str(tmp_path),
            "COCKPIT_HOME": str(tmp_path / "home"),
            "COCKPIT_RUNTIME_DIR": str(tmp_path / "runtime"),
        }

        def stop(payload: dict) -> str:
            subprocess.run(
                [
                    *(sys.executable, "-P", "-m", "cockpit.cli", "mod", "stop"),
                    *("--sid", _SID, "--cwd", str(ws_cwd)),
                ],
                input=json.dumps(payload),
                text=True,
                check=True,
                env=env,
            )
            out = subprocess.run(
                [
                    *(sys.executable, "-P", "-m", "cockpit.cli", "mod", "footer"),
                    *("--sid", _SID, "--cwd", str(ws_cwd)),
                ],
                capture_output=True,
                text=True,
                check=True,
                env=env,
            ).stdout
            return str(json.loads(out)["session"]).strip()

        running = {"type": "shell", "status": "running"}
        agent = {"type": "subagent", "status": "running"}

        assert stop({"background_tasks": [running, agent]}) == "1 agent · 1 shell"
        assert _idle_reaches(env["CMUX_WORKSPACE_ID"], want=False)

        assert stop({"background_tasks": [running]}) == "1 shell"
        assert _idle_reaches(env["CMUX_WORKSPACE_ID"], want=True)

        assert stop({"background_tasks": []}) == ""
        assert _idle_reaches(env["CMUX_WORKSPACE_ID"], want=True)
    finally:
        cmux_close_workspace_best_effort(ref)
