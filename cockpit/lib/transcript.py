from __future__ import annotations

import json
import os
import time
from collections.abc import Iterator
from pathlib import Path

from .cache import CLAUDE_PROJECTS_DIR, _claude_project_slug

# A session killed mid-tool-call leaves its tool_use unanswered forever; older files are ignored.
LIVE_WINDOW_SECONDS = 86_400.0


def has_conversation(
    cwd: os.PathLike[str] | str, projects_dir: Path = CLAUDE_PROJECTS_DIR
) -> bool:
    try:
        return any((projects_dir / _claude_project_slug(cwd)).glob("*.jsonl"))
    except OSError:
        return False


def _session_files(cwd: os.PathLike[str] | str) -> list[Path]:
    # Every recent file, not the newest: one cwd can host several live sessions.
    proj = CLAUDE_PROJECTS_DIR / _claude_project_slug(cwd)
    cutoff = time.time() - LIVE_WINDOW_SECONDS
    try:
        recent = [p for p in proj.glob("*.jsonl") if p.stat().st_mtime > cutoff]
    except OSError:
        return []
    return sorted(recent, key=lambda p: p.stat().st_mtime, reverse=True)


def _records(path: Path) -> Iterator[dict]:
    """Parsed JSON lines; skips unparsable ones (the last may be half-written). Raises OSError."""
    with path.open(encoding="utf-8", errors="replace") as fh:
        for line in fh:
            if line.strip():
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if isinstance(rec, dict):
                    yield rec


def _has_open_tool_use(path: Path) -> bool | None:
    issued: set[str] = set()
    answered: set[str] = set()
    try:
        for record in _records(path):
            content = (record.get("message") or {}).get("content")
            for block in content if isinstance(content, list) else ():
                if not isinstance(block, dict):
                    continue
                kind = block.get("type")
                if kind == "tool_use" and isinstance(block.get("id"), str):
                    issued.add(block["id"])
                elif kind == "tool_result" and isinstance(
                    block.get("tool_use_id"), str
                ):
                    answered.add(block["tool_use_id"])
    except OSError:
        return None
    return bool(issued - answered)


def _record_body(record: dict) -> str | None:
    # Three landing places: plain user message, mid-turn queue-operation, drained queued_command.
    if record.get("type") == "queue-operation":
        content = record.get("content")
        return content if isinstance(content, str) else None
    attachment = record.get("attachment")
    if isinstance(attachment, dict) and attachment.get("type") == "queued_command":
        prompt = attachment.get("prompt")
        return prompt if isinstance(prompt, str) else None
    message = record.get("message")
    if not isinstance(message, dict) or message.get("role") != "user":
        return None
    content = message.get("content")
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return None
    parts = [
        b["text"]
        for b in content
        if isinstance(b, dict)
        and b.get("type") == "text"
        and isinstance(b.get("text"), str)
    ]
    return "".join(parts) or None


def submitted_body(cwd: os.PathLike[str] | str, prefix: str) -> str | None:
    best: tuple[str, str] | None = None
    for path in _session_files(cwd):
        try:
            for record in _records(path):
                body = _record_body(record)
                if body is None or not body.startswith(prefix):
                    continue
                stamp = record.get("timestamp")
                key = stamp if isinstance(stamp, str) else ""
                if best is None or key >= best[0]:
                    best = (key, body)
        except OSError:
            continue
    return best[1] if best else None


def turn_in_flight(cwd: os.PathLike[str] | str) -> bool | None:
    """None (fail open) when no recent transcript or an unreadable one; not the same as False."""
    files = _session_files(cwd)
    if not files:
        return None
    verdicts = [_has_open_tool_use(p) for p in files]
    if any(v for v in verdicts):
        return True
    if any(v is None for v in verdicts):
        return None
    return False


def _last_reply(path: Path) -> tuple[bool, str] | None:
    last: tuple[bool, str] | None = None
    try:
        for record in _records(path):
            message = record.get("message")
            if not isinstance(message, dict) or message.get("role") != "assistant":
                continue
            content = message.get("content")
            texts = [
                b["text"].strip()
                for b in (content if isinstance(content, list) else [])
                if isinstance(b, dict) and isinstance(b.get("text"), str)
            ]
            text = next((t for t in reversed(texts) if t), "")
            if text:
                last = (bool(record.get("isApiErrorMessage")), text.splitlines()[0])
    except OSError:
        return None
    return last


def turns_since(cwd: os.PathLike[str] | str, since: float) -> list[tuple[str, str]]:
    """(error|running|idle, first line of last reply) per session written after `since`, newest first."""
    proj = CLAUDE_PROJECTS_DIR / _claude_project_slug(cwd)
    try:
        files = sorted(
            (p for p in proj.glob("*.jsonl") if p.stat().st_mtime > since),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
    except OSError:
        return []
    out: list[tuple[str, str]] = []
    for path in files:
        reply = _last_reply(path)
        if reply is not None:
            api_error, line = reply
            out.append(
                (
                    "error"
                    if api_error
                    else "running"
                    if _has_open_tool_use(path)
                    else "idle",
                    line,
                )
            )
    return out
