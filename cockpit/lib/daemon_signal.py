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


def _name(ref: str) -> str:
    return ref.replace("/", "_").replace(":", "_") + ".json"


def _repo_dir(repo_name: str | None) -> Path:
    return STATE_DIR / (repo_name or "_global")


def _markers() -> list[Path]:
    return sorted(p for p in STATE_DIR.rglob("*.json") if p.parent != STATE_DIR)


def _marker_path(req: TeardownRequest) -> Path:
    return _repo_dir(req.repo_name) / _name(req.ref)


def _result_path(req: TeardownRequest) -> Path:
    return RESULT_DIR / (req.repo_name or "_global") / _name(req.ref)


def _write(path: Path, payload: dict, **kw) -> None:
    tmp = path.with_suffix(path.suffix + f".tmp.{os.getpid()}")
    tmp.write_text(json.dumps(payload, **kw))
    tmp.replace(path)


def enqueue(req: TeardownRequest) -> Path:
    _result_path(req).unlink(missing_ok=True)  # a stale verdict would answer this close
    path = _marker_path(req)
    path.parent.mkdir(parents=True, exist_ok=True)
    s = lambda v: str(v) if v else None  # noqa: E731
    _write(path, {
        "ref": req.ref, "name": req.name, "worktree_path": s(req.worktree_path),
        "branch": req.branch, "repo_path": s(req.repo_path), "repo_name": req.repo_name,
        "forced": req.forced, "delete_branch": req.delete_branch, "is_mine": req.is_mine,
        "requested_at": time.time(),
    }, indent=2)
    return path


def _read_marker(path: Path) -> TeardownRequest | None:
    try:
        d = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError) as e:
        print(f"cockpit: skipping corrupt close-request marker {path}: {e}", file=sys.stderr)
        return None
    p = lambda k: Path(d[k]) if d.get(k) else None  # noqa: E731
    return TeardownRequest(
        ref=d["ref"], name=d.get("name", ""), worktree_path=p("worktree_path"),
        branch=d.get("branch"), repo_path=p("repo_path"), repo_name=d.get("repo_name"),
        forced=bool(d.get("forced", False)), delete_branch=bool(d.get("delete_branch", False)),
        is_mine=bool(d.get("is_mine", True)),
    )


def iter_pending(repo_name: str | None = None) -> list[tuple[Path, TeardownRequest]]:
    if not STATE_DIR.is_dir():
        return []
    paths = sorted(_repo_dir(repo_name).glob("*.json")) if repo_name is not None else _markers()
    return [(p, r) for p in paths if (r := _read_marker(p)) is not None]


def pop(path: Path) -> None:
    path.unlink(missing_ok=True)


def prune_stale(*, now: float | None = None) -> list[Path]:
    cutoff = (now if now is not None else time.time()) - STALE_SECONDS
    pruned: list[Path] = []
    if RESULT_DIR.is_dir():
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
    path = _result_path(req)
    path.parent.mkdir(parents=True, exist_ok=True)
    _write(path, {"ok": ok, "blockers": blockers, "at": time.time()})


def await_verdict(req: TeardownRequest, *, timeout: float = VERDICT_WAIT_SECONDS, poll: float = 0.5) -> dict | None:
    """Waits for the marker to disappear; None on timeout or a drain with no verdict."""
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
