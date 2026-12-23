from __future__ import annotations

import json
import os
import time
from collections.abc import Iterable, Iterator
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


# Transcript dirs already known to hold a reply. A reply never becomes unwritten,
# so only True is remembered: a False is re-read until the first reply lands.
_replied_dirs: set[str] = set()


def has_reply(
    cwd: os.PathLike[str] | str, projects_dir: Path = CLAUDE_PROJECTS_DIR
) -> bool:
    """Whether Claude has ever replied in a session rooted at `cwd`.

    Stricter than `has_conversation`: a typed `/color` leaves a transcript with
    no reply in it, so the file alone does not show that anyone used the
    session. An unreadable transcript counts as no reply.
    """
    proj = projects_dir / _claude_project_slug(cwd)
    key = str(proj)
    if key in _replied_dirs:
        return True
    try:
        paths = list(proj.glob("*.jsonl"))
    except OSError:
        return False
    for path in paths:
        try:
            with path.open(encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    # Cheap reject first: transcripts run to many megabytes.
                    if '"assistant"' not in line:
                        continue
                    try:
                        record = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(record, dict) and record.get("type") == "assistant":
                        _replied_dirs.add(key)
                        return True
        except OSError:
            continue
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


# Bounds a session idling inside a worktree it `cd`'d into; the host workspace
# being open is the real liveness test (`held_by`).
HOLD_WINDOW_SECONDS = 7_200.0
# Transcripts run to megabytes; the newest `cwd` is near the end.
_TAIL_BYTES = 64 * 1024


def _latest_cwd(path: Path) -> Path | None:
    """The `cwd` of the newest record that carries one. Snapshot, cost and
    api-request records carry none, so the last line alone is not enough."""
    try:
        with path.open("rb") as fh:
            start = max(0, fh.seek(0, os.SEEK_END) - _TAIL_BYTES)
            fh.seek(start)
            lines = fh.read().splitlines()
    except OSError:
        return None
    for raw in reversed(lines[1:] if start else lines):
        try:
            record = json.loads(raw)
        except ValueError:
            continue
        if isinstance(record, dict):
            cwd = record.get("cwd")
            if isinstance(cwd, str) and cwd:
                return Path(cwd)
    return None


def session_cwds(projects_dir: Path | None = None) -> dict[str, list[Path]] | None:
    """{project slug: the current `cwd` of each recently written session}.

    A transcript lives under its *launch* dir's slug, while each record's `cwd`
    follows the session's `cd` — so a session started in A and working in B
    shows up as `slug(A) → [B]`. `None` when the projects dir can't be listed;
    an unreadable single transcript is skipped, not fatal."""
    cutoff = time.time() - HOLD_WINDOW_SECONDS
    try:
        dirs = [
            d for d in (projects_dir or CLAUDE_PROJECTS_DIR).iterdir() if d.is_dir()
        ]
    except FileNotFoundError:
        return {}
    except OSError:
        return None
    out: dict[str, list[Path]] = {}
    for proj in dirs:
        try:
            files = [p for p in proj.glob("*.jsonl") if p.stat().st_mtime > cutoff]
        except OSError:
            continue
        for path in files:
            cwd = _latest_cwd(path)
            if cwd is not None:
                out.setdefault(proj.name, []).append(cwd)
    return out


def held_by(
    wt_path: os.PathLike[str] | str,
    sessions: dict[str, list[Path]],
    workspace_cwds: Iterable[Path],
) -> Path | None:
    """The cwd of the open workspace whose session, started elsewhere, is now
    inside `wt_path` — or None. A session rooted at `wt_path` itself doesn't
    count: that is the worktree's own workspace, matched by path already.

    Slugs are lossy (`cache._claude_project_slug`), so a host is matched by
    walking each workspace cwd forward to its slug, never the reverse."""
    root = Path(wt_path).resolve()
    own = _claude_project_slug(root)
    hosts: dict[str, Path] = {}
    for cwd in workspace_cwds:
        resolved = cwd.resolve()
        if not resolved.is_relative_to(root):
            hosts.setdefault(_claude_project_slug(resolved), resolved)
    for slug, cwds in sessions.items():
        if slug == own or slug not in hosts:
            continue
        if any(Path(c).resolve().is_relative_to(root) for c in cwds):
            return hosts[slug]
    return None
