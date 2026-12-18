from __future__ import annotations

import calendar
import json
import re
import time
from typing import TypeGuard

from .cache import atomic_write, session_cache


def _num(v: object) -> TypeGuard[int | float]:
    return isinstance(v, int | float)


def stash_from_stdin(blob: bytes) -> tuple[bytes, str | None]:
    """Never raises; returns the original bytes unless the JSON was mutated."""
    if not blob:
        return blob, None
    try:
        data = json.loads(blob)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return blob, None
    if not isinstance(data, dict):
        return blob, None

    sid = data.get("session_id") if isinstance(data.get("session_id"), str) else None

    def put(kind: str, value: str) -> None:
        atomic_write(session_cache(kind, sid), value)

    mutated = False
    model = data.get("model")
    if isinstance(model, dict) and isinstance(name := model.get("display_name"), str):
        stripped = re.sub(r"\s*\([^)]*\)\s*$", "", name)
        if stripped != name:
            model["display_name"] = stripped
            mutated = True
        if stripped:
            put("model", stripped)

    for key, kind in (
        ("permission_mode", "permission-mode"),
        ("transcript_path", "transcript-path"),
    ):
        if isinstance(v := data.get(key), str) and v:
            put(kind, v)

    ctx = data.get("context_window")
    if isinstance(ctx, dict):
        pct, limit = ctx.get("used_percentage"), ctx.get("context_window_size")
        if _num(pct) and isinstance(limit, int) and limit > 0:
            put("context", f"{int(pct)} {int(limit)}")

    cost = data.get("cost")
    if isinstance(cost, dict):
        usd = cost.get("total_cost_usd")
        if _num(usd) and usd >= 0:
            put("cost", f"{float(usd):.4f}")

    rate_limits = data.get("rate_limits")
    if isinstance(rate_limits, dict):
        fields: list[str] = []
        for window in ("five_hour", "seven_day"):
            w = rate_limits.get(window)
            pct = w.get("used_percentage") if isinstance(w, dict) else None
            resets = w.get("resets_at") if isinstance(w, dict) else None
            if _num(pct) and resets not in (None, ""):
                fields += [str(int(round(pct))), str(resets)]
            else:
                fields += ["-", "-"]
            # cship rejects the whole render on an ISO-string resets_at; send epoch.
            if isinstance(w, dict) and isinstance(resets, str):
                epoch = iso_to_epoch(resets)
                if epoch is not None:
                    w["resets_at"] = epoch
                    mutated = True
        if fields[:2] != ["-", "-"] or fields[2:] != ["-", "-"]:
            put("rate-limit-5h", " ".join(fields if fields[2] != "-" else fields[:2]))

    return (json.dumps(data).encode("utf-8"), sid) if mutated else (blob, sid)


def iso_to_epoch(ts: str) -> int | None:
    clean = ts.split(".", 1)[0].rstrip("Z")
    try:
        return calendar.timegm(time.strptime(clean, "%Y-%m-%dT%H:%M:%S"))
    except (ValueError, TypeError):
        return None
