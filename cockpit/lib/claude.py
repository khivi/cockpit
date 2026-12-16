from __future__ import annotations

import calendar
import json
import re
import time

from .cache import atomic_write, session_cache


def iso_to_epoch(ts: str) -> int | None:
    try:
        return calendar.timegm(time.strptime(ts.split(".", 1)[0].rstrip("Z"), "%Y-%m-%dT%H:%M:%S"))
    except (ValueError, TypeError):
        return None


def _num(v) -> bool:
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
    mutated = False

    def put(stem: str, value: str) -> None:
        atomic_write(session_cache(stem, sid), value)

    model = data.get("model")
    if isinstance(model, dict) and isinstance(name := model.get("display_name"), str):
        stripped = re.sub(r"\s*\([^)]*\)\s*$", "", name)
        if stripped != name:
            model["display_name"] = stripped
            mutated = True
        if stripped:
            put("model", stripped)
    for key, stem in (("permission_mode", "permission-mode"), ("transcript_path", "transcript-path")):
        if isinstance(v := data.get(key), str) and v:
            put(stem, v)
    ctx = data.get("context_window")
    if isinstance(ctx, dict):
        pct, limit = ctx.get("used_percentage"), ctx.get("context_window_size")
        if _num(pct) and isinstance(limit, int) and limit > 0:
            put("context", f"{int(pct)} {int(limit)}")
    cost = data.get("cost")
    if isinstance(cost, dict) and _num(usd := cost.get("total_cost_usd")) and usd >= 0:
        put("cost", f"{float(usd):.4f}")
    rl = data.get("rate_limits")
    if isinstance(rl, dict):
        fields: list[str] = []
        for window in ("five_hour", "seven_day"):
            w = rl.get(window)
            pct = w.get("used_percentage") if isinstance(w, dict) else None
            resets = w.get("resets_at") if isinstance(w, dict) else None
            fields += [str(int(round(pct))), str(resets)] if _num(pct) and resets not in (None, "") else ["-", "-"]
            # cship rejects the whole render on an ISO resets_at, so emit epoch.
            if isinstance(w, dict) and isinstance(resets, str) and (epoch := iso_to_epoch(resets)) is not None:
                w["resets_at"] = epoch
                mutated = True
        if fields[:2] != ["-", "-"] or fields[2:] != ["-", "-"]:
            put("rate-limit-5h", " ".join(fields if fields[2] != "-" else fields[:2]))
    return (json.dumps(data).encode("utf-8") if mutated else blob), sid
