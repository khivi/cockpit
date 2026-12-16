"""`claude mcp list` probe. A diagnostic only; it must never gate a feature."""

from __future__ import annotations

import re
import subprocess

_LINE_RE = re.compile(r"^(?P<name>.+?): .* - (?P<health>.+)$")
_GLYPH_RE = re.compile(r"^[^\w]+")


def list_mcp_servers(*, repo_dir: str | None = None) -> dict[str, str] | None:
    """None means the probe could not run; {} means it ran and listed nothing."""
    try:
        res = subprocess.run(
            ["claude", "mcp", "list"], capture_output=True, text=True, cwd=repo_dir, timeout=20
        )
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        return None
    if res.returncode != 0:
        return None
    out: dict[str, str] = {}
    for line in res.stdout.splitlines():
        m = _LINE_RE.match(line.strip())
        if m:
            out[m["name"].strip()] = _GLYPH_RE.sub("", m["health"]).strip().casefold()
    return out or (None if res.stdout.strip() else {})
