from __future__ import annotations

import subprocess
import sys

_HINTS = {
    "gh": "https://cli.github.com",
    "git": "https://git-scm.com",
    "cship": "https://cship.dev",
    "starship": "https://starship.rs",
}


def run(cmd: list[str], check: bool = True, env: dict | None = None) -> str:
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, env=env)
    except FileNotFoundError:
        binary = cmd[0] if cmd else ""
        hint = _HINTS.get(binary)
        suffix = f" — install from {hint}" if hint else ""
        print(f"cockpit: {binary!r} not found on PATH{suffix}", file=sys.stderr)
        sys.exit(2)
    if check and res.returncode != 0:
        raise RuntimeError(f"{' '.join(cmd)} failed: {res.stderr.strip()}")
    return res.stdout
