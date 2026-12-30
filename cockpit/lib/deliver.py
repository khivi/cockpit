"""Queued deliveries to Claude sessions, picked up by the cockpit mod.

The daemon writes one JSON entry per send under
`$COCKPIT_RUNTIME_DIR/deliver/<workspace-uuid>/`, or `<workspace-uuid>/<surface-uuid>/`
when the daemon knows the one surface a send is for (a spawn); the mod running
inside that session polls its own surface directory and the workspace one, removes an entry, then submits it. Only the
mod removes an unexpired entry, so a file gone before its expiry was attempted.
One state file per entry: the mod claims it by renaming it to `<entry>.sending`,
then settles it by renaming that to `<entry>.done` or, if the send threw,
`<entry>.failed`. `confirm` waits out `.sending`, runs `on_delivered` on `.done`,
drops it on `.failed`, and deletes the terminal file.
The daemon prunes expired ones. `on_delivered` lives in daemon memory only, so a
restart between enqueue and pickup can send the same nudge twice.

Runtime dir, not `$COCKPIT_HOME`: the key is a machine-local cmux UUID.
"""

from __future__ import annotations

import json
import os
import sys
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path

from .config import COCKPIT_RUNTIME_DIR

STATE_DIR = COCKPIT_RUNTIME_DIR / "deliver"
NUDGE_TTL = 120
ASK_TTL = 600
FAILED_MARKER_TTL = 3600

# {entry path: (expires_at, callback)}; per process, so only the enqueuing
# process learns of the delivery.
_watch: dict[Path, tuple[float, Callable[[], None]]] = {}
# enqueue runs on worker threads while the fast tick confirms.
_watch_lock = threading.Lock()


def _state(path: Path, suffix: str) -> Path:
    return path.with_name(path.name + suffix)


def _valid_uuid(uuid: str) -> bool:
    """A queue key: one or two path parts (`<workspace>[/<surface>]`), none empty or dotted."""
    parts = uuid.split("/")
    return len(parts) <= 2 and all(p and not p.startswith(".") for p in parts)


def _glob(pattern: str) -> list[Path]:
    """`pattern` under STATE_DIR, in workspace dirs and in their surface dirs."""
    return [*STATE_DIR.glob(f"*/{pattern}"), *STATE_DIR.glob(f"*/*/{pattern}")]


def enqueue(
    uuid: str,
    text: str,
    *,
    tag: str,
    ttl: float,
    on_delivered: Callable[[], None] | None = None,
    now: float | None = None,
    wait_idle: bool = False,
) -> Path | None:
    """Write one entry for workspace `uuid`; its path, or None when it couldn't
    be written. Fails open: a read-only runtime dir costs the send, not the caller.
    """
    if not _valid_uuid(uuid):
        return None
    stamp = time.time() if now is None else now
    expires_at = stamp + ttl
    root = STATE_DIR / uuid
    path = root / f"{time.time_ns()}-{os.getpid()}.json"
    payload = {
        "v": 1,
        "wait_idle": wait_idle,
        "text": text,
        "tag": tag,
        "expires_at": expires_at,
    }
    try:
        root.mkdir(parents=True, exist_ok=True)
        # The mod lists `*.json`, so the temp name must not end in it.
        tmp = path.with_name(path.name + f".tmp.{os.getpid()}")
        tmp.write_text(json.dumps(payload))
        tmp.replace(path)
    except OSError as e:
        print(f"cockpit: cannot queue delivery for {uuid}: {e}", file=sys.stderr)
        return None
    if on_delivered is not None:
        with _watch_lock:
            _watch[path] = (expires_at, on_delivered)
    return path


def entries(uuid: str) -> list[Path]:
    root = STATE_DIR / uuid
    if not _valid_uuid(uuid) or not root.is_dir():
        return []
    return sorted(root.glob("*.json"))


def pending(uuid: str) -> bool:
    """True while `uuid` holds a queued entry or one the mod is still sending."""
    return bool(entries(uuid)) or (
        _valid_uuid(uuid) and any((STATE_DIR / uuid).glob("*.json.sending"))
    )


def _read_all() -> Iterator[tuple[Path, dict | None]]:
    """Every entry across workspaces, oldest first per workspace; None when the
    file is unreadable, not JSON, or not a JSON object."""
    if not STATE_DIR.is_dir():
        return
    for path in sorted(_glob("*.json")):
        try:
            data = json.loads(path.read_text())
        except (OSError, ValueError):
            yield path, None
            continue
        yield path, data if isinstance(data, dict) else None


def all_entries() -> list[tuple[Path, dict]]:
    """Every readable entry across workspaces, oldest first per workspace."""
    return [(path, data) for path, data in _read_all() if data is not None]


def prune_expired(*, now: float | None = None) -> list[Path]:
    """Delete entries past `expires_at`, and unreadable ones; their callbacks never run."""
    cutoff = time.time() if now is None else now
    pruned: list[Path] = []
    for path, data in _read_all():
        expires = 0 if data is None else data.get("expires_at", 0)
        if data is None or not isinstance(expires, int | float) or expires <= cutoff:
            path.unlink(missing_ok=True)
            with _watch_lock:
                _watch.pop(path, None)
            pruned.append(path)
    cutoff_mtime = cutoff - FAILED_MARKER_TTL
    # A `.sending` this old outlived its session (the mod died mid-send), so it
    # is a failed send; a stale `.done` or `.failed` was never confirmed. Either
    # way the callback is dropped unrun.
    for state in [
        *_glob("*.json.sending"),
        *_glob("*.json.done"),
        *_glob("*.json.failed"),
    ]:
        try:
            if state.stat().st_mtime <= cutoff_mtime:
                state.unlink(missing_ok=True)
                with _watch_lock:
                    _watch.pop(state.with_suffix(""), None)
        except OSError:
            pass
    return pruned


def confirm() -> int:
    """Run `on_delivered` for each watched entry whose send settled `.done`; the
    count run. An entry still queued or `.sending` is left for a later call; one
    that settled `.failed` is dropped without the callback."""
    with _watch_lock:
        watched = list(_watch.items())
    ran = 0
    for path, (_, callback) in watched:
        done, failed = _state(path, ".done"), _state(path, ".failed")
        if done.exists():
            sent = True
        elif failed.exists():
            sent = False
        else:
            continue
        with _watch_lock:
            if _watch.pop(path, None) is None:
                continue
        (done if sent else failed).unlink(missing_ok=True)
        if not sent:
            continue
        ran += 1
        try:
            callback()
        except Exception as e:
            print(f"cockpit: delivery callback failed for {path}: {e}", file=sys.stderr)
    return ran
