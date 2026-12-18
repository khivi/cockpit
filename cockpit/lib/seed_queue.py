from __future__ import annotations

import json
import os
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from .config import COCKPIT_RUNTIME_DIR

STATE_DIR = COCKPIT_RUNTIME_DIR / "seed-requests"
# Short on purpose: a stale seed typed into a session the user is driving is worse than dropped.
STALE_SECONDS = 300


@dataclass(frozen=True)
class SeedRequest:
    ref: str
    text: str
    cwd: str | None = None


# Defaults resolve at call time so patching STATE_DIR still redirects every call.
# Fails open: runs on a failure path, so a write error must not fail the spawn.
def enqueue(req: SeedRequest, *, state_dir: Path | None = None) -> Path | None:
    root = state_dir or STATE_DIR
    try:
        root.mkdir(parents=True, exist_ok=True)
        path = root / (req.ref.replace("/", "_").replace(":", "_") + ".json")
        payload = {
            "ref": req.ref,
            "text": req.text,
            "cwd": req.cwd,
            "requested_at": time.time(),
        }
        tmp = path.with_suffix(path.suffix + f".tmp.{os.getpid()}")
        tmp.write_text(json.dumps(payload, indent=2))
        tmp.replace(path)
    except OSError as e:
        print(f"cockpit: cannot queue {root.name} for {req.ref}: {e}", file=sys.stderr)
        return None
    return path


def _read_marker(path: Path) -> SeedRequest | None:
    try:
        data = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError) as e:
        print(f"cockpit: skipping corrupt seed marker {path}: {e}", file=sys.stderr)
        return None
    ref, text = data.get("ref"), data.get("text")
    if not ref or not text:
        return None
    return SeedRequest(ref=str(ref), text=str(text), cwd=data.get("cwd"))


def iter_pending(*, state_dir: Path | None = None) -> list[tuple[Path, SeedRequest]]:
    root = state_dir or STATE_DIR
    if not root.is_dir():
        return []
    pairs = ((p, _read_marker(p)) for p in sorted(root.glob("*.json")))
    return [(p, r) for p, r in pairs if r is not None]


def pop(path: Path) -> None:
    path.unlink(missing_ok=True)


def prune_stale(
    *,
    now: float | None = None,
    state_dir: Path | None = None,
    stale_seconds: float | None = None,
) -> list[Path]:
    window = STALE_SECONDS if stale_seconds is None else stale_seconds
    cutoff = (now if now is not None else time.time()) - window
    root = state_dir or STATE_DIR
    pruned: list[Path] = []
    if not root.is_dir():
        return pruned
    for path in root.glob("*.json"):
        try:
            data = json.loads(path.read_text())
        except (OSError, json.JSONDecodeError):
            continue
        if data.get("requested_at", 0) < cutoff:
            path.unlink(missing_ok=True)
            pruned.append(path)
    return pruned
