from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import threading
import time
from collections.abc import Callable
from pathlib import Path

from .capabilities import has_capability
from .config import CACHE_DIR
from .tool import is_cmux

EVENTS_CAPABILITY = "events.v1"
CURSOR_FILE = CACHE_DIR / "cmux-events.seq"
# Only user-caused events: tick-written pills/names would ring the doorbell forever.
WATCHED_NAMES = ("workspace.created", "workspace.closed")

_FAST_EXIT_SECONDS = 5.0
_MAX_FAST_EXITS = 5
_BACKOFF_STEP_SECONDS = 2.0
_BACKOFF_MAX_SECONDS = 30.0


def events_supported() -> bool:
    return (
        is_cmux() and bool(shutil.which("cmux")) and has_capability(EVENTS_CAPABILITY)
    )


def watch_workspace_events(
    on_change: Callable[[], None],
    stop: threading.Event,
    on_closed: Callable[[str, Path], None] | None = None,
) -> None:
    if not events_supported():
        return
    fast_exits = 0
    while not stop.is_set():
        started = time.monotonic()
        try:
            _stream_once(on_change, stop, on_closed)
        except Exception as e:  # a dead doorbell must never take the TUI down
            print(f"cmux-events: {e}")
        if stop.is_set():
            return
        if time.monotonic() - started < _FAST_EXIT_SECONDS:
            fast_exits += 1
            if fast_exits >= _MAX_FAST_EXITS:
                print("cmux-events: stream keeps dying — giving up (poll covers it)")
                return
        else:
            fast_exits = 0
        stop.wait(min(_BACKOFF_MAX_SECONDS, _BACKOFF_STEP_SECONDS * fast_exits))


def _stream_once(
    on_change: Callable[[], None],
    stop: threading.Event,
    on_closed: Callable[[str, Path], None] | None = None,
) -> None:
    CURSOR_FILE.parent.mkdir(parents=True, exist_ok=True)
    args = [
        "cmux",
        "events",
        "--reconnect",
        "--no-heartbeat",
        "--no-ack",
        "--cursor-file",
        str(CURSOR_FILE),
    ]
    for name in WATCHED_NAMES:
        args += ["--name", name]
    # Own process group: killing only the leader can leave a grandchild holding the pipe.
    proc = subprocess.Popen(
        args,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        start_new_session=True,
    )

    def _reap_on_stop() -> None:
        stop.wait()
        _kill(proc)

    threading.Thread(target=_reap_on_stop, daemon=True).start()
    try:
        assert proc.stdout is not None  # noqa: S101
        for line in proc.stdout:
            if stop.is_set():
                return
            frame = _parse_event(line)
            if frame is None:
                continue
            on_change()
            if on_closed is not None:
                closed = _closed_workspace(frame)
                if closed is not None:
                    try:
                        on_closed(*closed)
                    except Exception as e:
                        print(f"cmux-events: close handler: {e}")
    finally:
        _kill(proc)


def _kill(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    try:
        os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        proc.kill()


def _parse_event(line: str) -> dict | None:
    try:
        frame = json.loads(line)
    except Exception:
        return None
    return frame if isinstance(frame, dict) and frame.get("type") == "event" else None


def _closed_workspace(frame: dict) -> tuple[str, Path] | None:
    if frame.get("name") != "workspace.closed":
        return None
    payload = frame.get("payload")
    if not isinstance(payload, dict):
        return None
    wsid, cwd = payload.get("workspace_id"), payload.get("cwd")
    if not wsid or not cwd:
        return None
    return str(wsid), Path(str(cwd))
