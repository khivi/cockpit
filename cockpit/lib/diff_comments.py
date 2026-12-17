from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from .cache import strip_control
from .config import COCKPIT_RUNTIME_DIR

STORE_DIR = Path.home() / "Library" / "Application Support" / "cmux" / "diff-comments"
# Delivery is tracked here, not by rewriting cmux's store (read-only on purpose).
DELIVERED = COCKPIT_RUNTIME_DIR / "diff-comments-delivered.json"


@dataclass(frozen=True)
class Comment:
    id: str
    file: str
    line: int
    message: str
    end_line: int = 0
    side: str = ""
    line_text: str = ""


def _roots(paths) -> set[str]:
    out = set()
    for p in paths:
        if p:
            try:
                out.add(str(Path(p).resolve()))
            except OSError:
                pass
    return out


def _delivered() -> set[str]:
    try:
        return set(json.loads(DELIVERED.read_text()))
    except (OSError, ValueError, TypeError):
        return set()


def pending_by_root(roots: set[str]) -> dict[str, list[Comment]]:
    seen = _delivered()
    if not roots or not STORE_DIR.is_dir():
        return {}
    out: dict[str, list[Comment]] = {}
    for path in sorted(STORE_DIR.glob("*.json")):
        try:
            blob = json.loads(path.read_text())
            root = str(Path(blob.get("repoRoot", "")).resolve())
        except (OSError, ValueError, TypeError):
            continue
        if root not in roots:
            continue
        bucket = out.setdefault(root, [])
        for c in blob.get("comments") or []:
            cid, message = c.get("id"), (c.get("message") or "").strip()
            if not cid or not message or cid in seen:
                continue
            bucket.append(
                Comment(
                    id=cid,
                    file=c.get("filePath") or "?",
                    line=c.get("startLine") or 0,
                    message=message,
                    end_line=c.get("endLine") or 0,
                    side=str(c.get("side") or ""),
                    line_text=strip_control(str(c.get("lineText") or "").strip()),
                )
            )
    for bucket in out.values():
        bucket.sort(key=lambda c: (c.file, c.line))
    return out


def pending(paths) -> list[Comment]:
    out = [c for bucket in pending_by_root(_roots(paths)).values() for c in bucket]
    out.sort(key=lambda c: (c.file, c.line))
    return out


def mark_delivered(ids) -> None:
    ids = [i for i in ids if i]
    if not ids:
        return
    try:
        DELIVERED.parent.mkdir(parents=True, exist_ok=True)
        DELIVERED.write_text(json.dumps(sorted(_delivered() | set(ids))))
    except OSError:
        pass
