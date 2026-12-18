from __future__ import annotations

from pathlib import Path

from . import seed_queue
from .config import COCKPIT_RUNTIME_DIR
from .seed_queue import SeedRequest

# Separate dir from seed-requests: both are keyed by ref and a seed must land first.
STATE_DIR = COCKPIT_RUNTIME_DIR / "ask-requests"
STALE_SECONDS = 600


def enqueue(ref: str, text: str, cwd: str) -> Path | None:
    return seed_queue.enqueue(
        SeedRequest(ref=ref, text=text, cwd=cwd), state_dir=STATE_DIR
    )


def iter_pending() -> list[tuple[Path, SeedRequest]]:
    return seed_queue.iter_pending(state_dir=STATE_DIR)


def pop(path: Path) -> None:
    seed_queue.pop(path)


def prune_stale(*, now: float | None = None) -> list[Path]:
    return seed_queue.prune_stale(
        now=now, state_dir=STATE_DIR, stale_seconds=STALE_SECONDS
    )
