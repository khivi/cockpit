from __future__ import annotations

import json
import os
import signal
import sys
import time
from pathlib import Path

from .config import COCKPIT_RUNTIME_DIR, PID_FILE
from .teardown_types import TeardownRequest

STATE_DIR = COCKPIT_RUNTIME_DIR / "close-requests"
RESULT_DIR = COCKPIT_RUNTIME_DIR / "close-results"
STALE_SECONDS = 3600
VERDICT_WAIT_SECONDS = 90.0


def kick_running(*, quiet: bool = False) -> bool:
    """SIGUSR1 the daemon; False (never raises) when it can't be signalled."""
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


def _repo_dir(repo_name: str | None) -> Path:
    return STATE_DIR / (repo_name or "_global")


def _safe_filename(ref: str) -> str:
    return ref.replace("/", "_").replace(":", "_") + ".json"


def _markers() -> list[Path]:
    # A file directly in STATE_DIR was never a marker; `owner/name` repos nest one level deeper.
    return sorted(p for p in STATE_DIR.rglob("*.json") if p.parent != STATE_DIR)


def _marker_path(req: TeardownRequest) -> Path:
    return _repo_dir(req.repo_name) / _safe_filename(req.ref)


def _result_path(req: TeardownRequest) -> Path:
    return RESULT_DIR / (req.repo_name or "_global") / _safe_filename(req.ref)


def _atomic_json(path: Path, payload: dict, **kw) -> None:
    tmp = path.with_suffix(path.suffix + f".tmp.{os.getpid()}")
    tmp.write_text(json.dumps(payload, **kw))
    tmp.replace(path)


def enqueue(req: TeardownRequest) -> Path:
    # A stale verdict from an earlier close of this ref would answer this one.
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
    _atomic_json(path, payload, indent=2)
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
    wt_path, repo_path = data.get("worktree_path"), data.get("repo_path")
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
    if not STATE_DIR.is_dir():
        return []
    paths = (
        sorted(_repo_dir(repo_name).glob("*.json"))
        if repo_name is not None
        else _markers()
    )
    pairs = ((p, _read_marker(p)) for p in paths)
    return [(p, r) for p, r in pairs if r is not None]


def pop(path: Path) -> None:
    path.unlink(missing_ok=True)


def prune_stale(*, now: float | None = None) -> list[Path]:
    cutoff = (now if now is not None else time.time()) - STALE_SECONDS
    pruned: list[Path] = []
    if RESULT_DIR.is_dir():
        # Uncollected verdicts (TUI `c`, or a CLI that stopped waiting).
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
    """Call before `pop`: the marker's absence is what tells `await_verdict` to read this."""
    path = _result_path(req)
    path.parent.mkdir(parents=True, exist_ok=True)
    _atomic_json(path, {"ok": ok, "blockers": blockers, "at": time.time()})


def await_verdict(
    req: TeardownRequest, *, timeout: float = VERDICT_WAIT_SECONDS, poll: float = 0.5
) -> dict | None:
    """{"ok", "blockers"}; None when still queued at timeout or drained without a verdict."""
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
