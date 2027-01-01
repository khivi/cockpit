from __future__ import annotations

import os
import sys

from .config import PID_FILE, ensure_state_dirs


def claim_pidfile() -> None:
    ensure_state_dirs()
    if PID_FILE.exists():
        try:
            old = int(PID_FILE.read_text().strip())
            os.kill(old, 0)
            print(f"cockpit already running pid={old}", file=sys.stderr)
            sys.exit(1)
        except (ProcessLookupError, ValueError, OSError):
            PID_FILE.unlink(missing_ok=True)
    PID_FILE.write_text(str(os.getpid()))


def _reclaim(me: int) -> None:
    # mkdir only here: the state dir may have vanished with the pidfile.
    PID_FILE.parent.mkdir(parents=True, exist_ok=True)
    PID_FILE.write_text(str(me))


def reassert_pidfile() -> None:
    # claim_pidfile runs once; a deleted pidfile otherwise hides this live daemon from `cockpit close`.
    me = os.getpid()
    try:
        raw = PID_FILE.read_text().strip()
    except OSError:
        _reclaim(me)
        return
    if raw == str(me):
        return
    try:
        os.kill(int(raw), 0)
    except (ValueError, ProcessLookupError, OSError):
        _reclaim(me)


def release_pidfile() -> None:
    PID_FILE.unlink(missing_ok=True)
