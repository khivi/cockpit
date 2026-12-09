"""CLI → daemon signaling: SIGUSR1 kick, SIGTERM stop, and the close-request queue.

This is the *caller-side* IPC channel — the TUI (`cockpit/tui/app.py`, e.g. its
`c`/`C` close actions) and `cockpit/spawn.py` use it to talk *to* the daemon.
The daemon-side runtime (pidfile + watch loop) lives in `lib/daemon.py`.

Two channels live here because they're two halves of the same conversation:

  - **Signal**: `kick_running` (SIGUSR1 to wake).
  - **Queue**: `enqueue` / `iter_pending` / `pop` / `prune_stale` — durable
    JSON markers under `$COCKPIT_RUNTIME_DIR/close-requests/<repo>/<ref>.json`.
    A git `owner/name` repo nests a folder deeper, so unscoped reads walk the tree.
    Machine-local, NOT under `$COCKPIT_HOME`: a marker's `ref` is a cmux
    workspace id, so a synced queue lets one machine tear down another's
    workspace. See `config.COCKPIT_RUNTIME_DIR`.
    The TUI's close action writes a marker when the daemon is up; the daemon
    drains them each cycle through `orchestrators.teardown.teardown`. Markers older
    than `STALE_SECONDS` are pruned (the drain logs each one) — long enough for a
    brief daemon outage, short enough that a reboot doesn't auto-close worktrees
    the user has stopped caring about.
  - **Verdict**: `record_result` / `await_verdict` — the drain's outcome per
    marker under `close-results/`, so `cockpit close` can report a refusal.
"""

from __future__ import annotations

import json
import os
import signal
import sys
import time
from pathlib import Path

from .config import COCKPIT_RUNTIME_DIR, PID_FILE
from .teardown_types import TeardownRequest


def kick_running(*, quiet: bool = False) -> bool:
    """SIGUSR1 a running watcher. True if signalled, False otherwise.

    Differentiates failure modes so transient signal errors don't masquerade
    as "no daemon":

      - No pidfile → return False quietly.
      - Stale pidfile (ProcessLookupError) → unlink, return False quietly.
      - Corrupt pidfile (ValueError) → warn to stderr, return False.
      - Other OSError (e.g. EPERM) → surface the cause to stderr, return False.

    `quiet=True` suppresses the success print so callers (e.g. spawn.py) can
    keep their own stdout clean.
    """
    if not PID_FILE.exists():
        return False
    raw = PID_FILE.read_text().strip()
    try:
        pid = int(raw)
    except ValueError as e:
        print(f"cockpit: corrupt pidfile (raw={raw!r}): {e}", file=sys.stderr)
        return False
    try:
        os.kill(pid, signal.SIGUSR1)
    except ProcessLookupError:
        PID_FILE.unlink(missing_ok=True)
        return False
    except OSError as e:
        print(f"cockpit: cannot signal daemon pid={pid}: {e}", file=sys.stderr)
        return False
    if not quiet:
        print(f"kicked cockpit pid={pid}")
    return True


STATE_DIR = COCKPIT_RUNTIME_DIR / "close-requests"
RESULT_DIR = COCKPIT_RUNTIME_DIR / "close-results"
STALE_SECONDS = 3600
VERDICT_WAIT_SECONDS = 90.0


def _repo_dir(repo_name: str | None) -> Path:
    return STATE_DIR / (repo_name or "_global")


def _safe_filename(ref: str) -> str:
    return ref.replace("/", "_").replace(":", "_") + ".json"


def _markers() -> list[Path]:
    # A file directly in STATE_DIR was never a marker; keep ignoring it.
    return sorted(p for p in STATE_DIR.rglob("*.json") if p.parent != STATE_DIR)


def _marker_path(req: TeardownRequest) -> Path:
    return _repo_dir(req.repo_name) / _safe_filename(req.ref)


def _result_path(req: TeardownRequest) -> Path:
    return RESULT_DIR / (req.repo_name or "_global") / _safe_filename(req.ref)


def enqueue(req: TeardownRequest) -> Path:
    """Atomically write a close-request marker; returns the path written."""
    # A verdict left by an earlier close of this ref would answer this one.
    _result_path(req).unlink(missing_ok=True)
    dest = _repo_dir(req.repo_name)
    dest.mkdir(parents=True, exist_ok=True)
    path = dest / _safe_filename(req.ref)
    payload = {
        "ref": req.ref,
        "name": req.name,
        "worktree_path": str(req.worktree_path) if req.worktree_path else None,
        "branch": req.branch,
        "repo_path": str(req.repo_path) if req.repo_path else None,
        "repo_name": req.repo_name,
        "forced": req.forced,
        "delete_branch": req.delete_branch,
        "is_mine": req.is_mine,
        "requested_at": time.time(),
    }
    tmp = path.with_suffix(path.suffix + f".tmp.{os.getpid()}")
    tmp.write_text(json.dumps(payload, indent=2))
    tmp.replace(path)
    return path


def _read_marker(path: Path) -> TeardownRequest | None:
    try:
        data = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError) as e:
        print(
            f"cockpit: skipping corrupt close-request marker {path}: {e}",
            file=sys.stderr,
        )
        return None
    wt_path = data.get("worktree_path")
    repo_path = data.get("repo_path")
    return TeardownRequest(
        ref=data["ref"],
        name=data.get("name", ""),
        worktree_path=Path(wt_path) if wt_path else None,
        branch=data.get("branch"),
        repo_path=Path(repo_path) if repo_path else None,
        repo_name=data.get("repo_name"),
        forced=bool(data.get("forced", False)),
        delete_branch=bool(data.get("delete_branch", False)),
        is_mine=bool(data.get("is_mine", True)),
    )


def iter_pending(repo_name: str | None = None) -> list[tuple[Path, TeardownRequest]]:
    """List pending markers; with `repo_name`, scope to that repo's subdir."""
    if not STATE_DIR.is_dir():
        return []
    if repo_name is not None:
        paths = sorted(_repo_dir(repo_name).glob("*.json"))
    else:
        paths = _markers()
    out: list[tuple[Path, TeardownRequest]] = []
    for path in paths:
        req = _read_marker(path)
        if req is not None:
            out.append((path, req))
    return out


def pop(path: Path) -> None:
    """Delete a processed marker. Safe if already gone."""
    path.unlink(missing_ok=True)


def prune_stale(*, now: float | None = None) -> list[Path]:
    """Delete markers older than `STALE_SECONDS`; returns paths pruned."""
    cutoff = (now if now is not None else time.time()) - STALE_SECONDS
    pruned: list[Path] = []
    if RESULT_DIR.is_dir():
        # Verdicts nobody collected: the TUI's `c`, or a CLI that stopped waiting.
        for path in RESULT_DIR.rglob("*.json"):
            try:
                if path.stat().st_mtime < cutoff:
                    path.unlink(missing_ok=True)
            except OSError:
                continue
    if not STATE_DIR.is_dir():
        return pruned
    for path in _markers():
        try:
            data = json.loads(path.read_text())
        except (OSError, json.JSONDecodeError):
            continue
        if data.get("requested_at", 0) < cutoff:
            path.unlink(missing_ok=True)
            pruned.append(path)
    return pruned


def record_result(req: TeardownRequest, *, ok: bool, blockers: list[str]) -> None:
    """Write the drain's verdict for `req`. Call before `pop`: the marker's
    absence is what tells `await_verdict` to read this."""
    path = _result_path(req)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"ok": ok, "blockers": blockers, "at": time.time()}
    tmp = path.with_suffix(path.suffix + f".tmp.{os.getpid()}")
    tmp.write_text(json.dumps(payload))
    tmp.replace(path)


def await_verdict(
    req: TeardownRequest,
    *,
    timeout: float = VERDICT_WAIT_SECONDS,
    poll: float = 0.5,
) -> dict | None:
    """Wait for the daemon to drain `req`'s marker, then take its verdict.

    `{"ok": bool, "blockers": [...]}`, or None when the marker is still queued
    at `timeout`, or was drained with no verdict (pruned, or an older daemon).
    """
    marker = _marker_path(req)
    deadline = time.monotonic() + timeout
    while marker.exists():
        if time.monotonic() >= deadline:
            return None
        time.sleep(poll)
    path = _result_path(req)
    try:
        data = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError):
        return None
    path.unlink(missing_ok=True)
    return {"ok": bool(data.get("ok")), "blockers": list(data.get("blockers") or [])}
