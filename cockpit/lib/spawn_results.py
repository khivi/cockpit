from __future__ import annotations

import json
import os
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from .config import COCKPIT_RUNTIME_DIR

STATE_DIR = COCKPIT_RUNTIME_DIR / "spawn-results"

# Set by the TUI on a spawn it launches: a path the child writes its error line
# to on failure, since its stderr goes to `spawn.log`.
SPAWN_RESULT_ENV = "COCKPIT_SPAWN_RESULT"


@dataclass(frozen=True)
class SpawnResult:
    repo: str
    pr: int
    rc: int
    ts: float
    error: str
    failures: int


def _path(repo: str, pr: int, state_dir: Path | None = None) -> Path:
    return (state_dir or STATE_DIR) / f"{repo.replace('/', '_')}__{pr}.json"


def _read(path: Path) -> SpawnResult | None:
    try:
        d = json.loads(path.read_text())
        return SpawnResult(
            repo=str(d["repo"]),
            pr=int(d["pr"]),
            rc=int(d["rc"]),
            ts=float(d["ts"]),
            error=str(d.get("error") or ""),
            failures=int(d.get("failures") or 1),
        )
    except (OSError, ValueError, KeyError, TypeError):
        return None


def record_failure(
    repo: str, pr: int, rc: int, error: str, *, state_dir: Path | None = None
) -> int:
    """New consecutive-failure count, or 0 when unwritable (fails open)."""
    path = _path(repo, pr, state_dir)
    prior = _read(path)
    failures = (prior.failures if prior else 0) + 1
    payload = {
        "repo": repo,
        "pr": pr,
        "rc": rc,
        "ts": time.time(),
        "error": error,
        "failures": failures,
    }
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + f".tmp.{os.getpid()}")
        tmp.write_text(json.dumps(payload, indent=2))
        tmp.replace(path)
    except OSError as e:
        print(
            f"cockpit: cannot record spawn result for {repo}#{pr}: {e}", file=sys.stderr
        )
        return 0
    return failures


def clear(repo: str, pr: int, *, state_dir: Path | None = None) -> None:
    _path(repo, pr, state_dir).unlink(missing_ok=True)


def iter_pending(*, state_dir: Path | None = None) -> list[SpawnResult] | None:
    """Oldest first; None means the dir exists but could not be listed."""
    root = state_dir or STATE_DIR
    if not root.exists():
        return []
    try:
        paths = sorted(root.glob("*.json"))
    except OSError:
        return None
    return sorted((r for p in paths if (r := _read(p)) is not None), key=lambda r: r.ts)
