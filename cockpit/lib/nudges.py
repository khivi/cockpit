from __future__ import annotations

import json
import re
import time
from dataclasses import asdict, dataclass
from pathlib import Path

from . import config
from .config import CACHE_DIR

NUDGE_DIR = CACHE_DIR / "nudges"


@dataclass
class NudgePref:
    muted: bool = False
    until: float | None = None
    reason: str = ""
    last_nudge_at: float = 0.0
    snoozed: bool = False
    # Snapshot taken at snooze time; the daemon wakes the snooze when the live PR differs.
    wake_on: str = ""
    wake_nudge: str = ""  # a *new* issue wakes; an issue going away does not
    wake_head: str = ""  # empty means "no baseline" and never wakes

    def to_json(self) -> dict:
        return asdict(self)

    @classmethod
    def from_json(cls, data: dict) -> NudgePref:
        return cls(
            muted=bool(data.get("muted")),
            until=data.get("until"),
            reason=data.get("reason", "") or "",
            last_nudge_at=float(data.get("last_nudge_at") or 0.0),
            snoozed=bool(data.get("snoozed")),
            wake_on=str(data.get("wake_on") or ""),
            wake_nudge=str(data.get("wake_nudge") or ""),
            wake_head=str(data.get("wake_head") or ""),
        )

    @property
    def quiet(self) -> bool:
        return self.muted or self.snoozed


def wake_signature(total_from_others: int, review_decision: str) -> str:
    return f"{int(total_from_others)}|{review_decision or ''}"


def pref_key(repo_name: str, pr_number: int) -> str:
    return f"{repo_name.replace('/', '_')}__{pr_number}"


def _pref_path(key: str) -> Path:
    return NUDGE_DIR / f"{key}.json"


def _legacy_path(key: str) -> Path | None:
    # Read-only fallbacks (never unlinked: several repos may adopt one file):
    # `<number>.json`, and `<name>__<number>.json` for an `<owner>_<name>__<number>` key.
    _, _, number = key.rpartition("__")
    path = NUDGE_DIR / f"{number}.json"
    return path if number.isdigit() and path.exists() else None


def _bare_name_path(key: str) -> Path | None:
    owner, sep, rest = key.partition("_")
    if not sep or not owner or "__" not in rest:
        return None
    path = NUDGE_DIR / f"{rest}.json"
    return path if path.exists() else None


def load_pref(key: str, *, now: float | None = None) -> NudgePref:
    path = _pref_path(key)
    if not path.exists():
        fallback = _bare_name_path(key) or _legacy_path(key)
        if fallback is None:
            return NudgePref()
        path = fallback
    try:
        pref = NudgePref.from_json(json.loads(path.read_text()))
    except (OSError, json.JSONDecodeError):
        return NudgePref()
    t = time.time() if now is None else now
    if pref.until is not None and pref.until <= t and pref.muted:
        pref.muted = False
        pref.until = None
        pref.reason = ""
        save_pref(key, pref)
    return pref


def save_pref(key: str, pref: NudgePref) -> None:
    NUDGE_DIR.mkdir(parents=True, exist_ok=True)
    config._atomic_write_text(
        _pref_path(key), json.dumps(pref.to_json(), indent=2) + "\n"
    )


def delete_pref(key: str) -> bool:
    path = _pref_path(key)
    if not path.exists():
        return False
    path.unlink()
    return True


def list_prefs() -> dict[str, NudgePref]:
    out: dict[str, NudgePref] = {}
    for p in sorted(NUDGE_DIR.glob("*.json")) if NUDGE_DIR.exists() else ():
        try:
            out[p.stem] = NudgePref.from_json(json.loads(p.read_text()))
        except (OSError, json.JSONDecodeError):
            continue
    return out


def should_nudge(key: str, *, now: float | None = None) -> bool:
    return not load_pref(key, now=time.time() if now is None else now).quiet


def record_nudge(key: str, *, now: float | None = None) -> None:
    t = time.time() if now is None else now
    pref = load_pref(key, now=t)
    pref.last_nudge_at = t
    save_pref(key, pref)


_DURATION_RE = re.compile(r"^\s*(\d+)\s*([smhdw])\s*$")


def parse_duration(s: str) -> float:
    m = _DURATION_RE.match(s.lower())
    if m is None:
        raise ValueError(
            f"invalid duration {s!r} — use forms like 30s, 15m, 2h, 7d, 1w"
        )
    return (
        int(m.group(1))
        * {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}[m.group(2)]
    )
