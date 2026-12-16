"""Bridge into the cship binary."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

from .config import starship_user_config_path

CSHIP_BIN = "cship"
STARSHIP_BIN = "starship"
BIN_DIR = Path(__file__).resolve().parent.parent / "bin"


def invoke_cship(blob: bytes, sid: str | None) -> int:
    """Pipe `blob` into cship. A missing binary is misconfiguration: report it and return 127.

    On the subprocess env only: CSHIP_SESSION_ID for the field printers, BIN_DIR first on PATH (its
    starship shim fixes STARSHIP_SHELL), and STARSHIP_CONFIG pinned so a user's shell-exported value
    can't leak their prompt into the footer.
    """
    if shutil.which(CSHIP_BIN) is None:
        sys.stderr.write(
            "cockpit setup: `cship` binary not on PATH — install it with "
            "`curl -fsSL https://cship.dev/install.sh | bash`, or turn the "
            "footer off with `cockpit setup --reset`\n"
        )
        return 127
    if shutil.which(STARSHIP_BIN) is None:
        sys.stderr.write(
            "cockpit setup: `starship` binary not on PATH — install starship "
            "(https://starship.rs) to render footer pills\n"
        )
        return 127
    env = os.environ.copy()
    if sid:
        env["CSHIP_SESSION_ID"] = sid
    env["PATH"] = f"{BIN_DIR}{os.pathsep}{env.get('PATH', '')}"
    env["STARSHIP_CONFIG"] = str(starship_user_config_path())
    res = subprocess.run([CSHIP_BIN], input=blob, capture_output=True, env=env)
    if res.stdout:
        sys.stdout.buffer.write(res.stdout)
    if res.stderr:
        sys.stderr.buffer.write(res.stderr)
    return res.returncode
