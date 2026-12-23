"""Is a Claude Code turn in flight at a worktree? — answered from Claude Code's
own transcript rather than from the backend's opinion of it.

The one question `_screen_signals_idle` cannot answer from the screen. Claude
Code's insert-mode indicator tracks *composer focus*, not turn state: the
composer keeps focus (and accepts type-ahead) while a turn runs, so a mid-turn
screen is indistinguishable from an at-rest one. Measured against a live
session, not inferred — the indicator was present throughout a running turn,
while `claude_code=Running`.

What the screen *can* see is a pending choice: a permission prompt or an
`AskUserQuestion` takes focus off the composer, so the indicator disappears and
the dialog's own footer appears. Those checks stay where they are; this module
only covers the axis they are blind to.

Claude Code appends a JSONL record per message under
`~/.claude/projects/<slug>/<session-id>.jsonl`, so a turn is in flight exactly
when some `tool_use` id has no answering `tool_result`. That is structural — no
prose, no terminal chrome — and it is Claude Code's own durable record, so it
holds identically under limux or with no backend at all.

The format is nonetheless undocumented, which is why `turn_in_flight` reports
`None` rather than guessing and its one caller treats anything but a definite
`False` as a refusal.
"""

from __future__ import annotations

import json
import os
import time
from collections.abc import Iterable
from pathlib import Path

from .cache import CLAUDE_PROJECTS_DIR, _claude_project_slug

# How recently a transcript must have been written to count as a session worth
# asking about. A session killed mid-tool-call leaves its `tool_use`
# unanswered forever, which would otherwise refuse the heal at that worktree
# for good — including for a later session that reuses the directory. Generous
# on purpose: a tool call legitimately runs for minutes, and reading a slow
# call as "finished" is the failure this module exists to prevent.
LIVE_WINDOW_SECONDS = 86_400.0


def has_conversation(
    cwd: os.PathLike[str] | str, projects_dir: Path = CLAUDE_PROJECTS_DIR
) -> bool:
    """Whether Claude Code has ever recorded a conversation rooted at `cwd`.

    Any age counts, unlike `_session_files`: this decides `claude --continue`.
    """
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
    """Every recently-written transcript for `cwd`, newest first.

    Deliberately not "the newest one": a `use_worktree: false` repo hosts
    several sessions at one cwd, and picking by mtime reads the wrong session's
    state. Observed, not hypothetical — two live sessions in one worktree, and
    the mtime pick reported at-rest while the other was mid-turn.
    """
    proj = CLAUDE_PROJECTS_DIR / _claude_project_slug(cwd)
    cutoff = time.time() - LIVE_WINDOW_SECONDS
    try:
        recent = [p for p in proj.glob("*.jsonl") if p.stat().st_mtime > cutoff]
    except OSError:
        return []
    return sorted(recent, key=lambda p: p.stat().st_mtime, reverse=True)


def _has_open_tool_use(path: Path) -> bool | None:
    """Whether `path` ends with a `tool_use` no `tool_result` has answered.

    None when the file can't be read at all. A single unparsable line is
    skipped rather than failing the file — the transcript is appended live, so
    the last line can be half-written when we read it.
    """
    issued: set[str] = set()
    answered: set[str] = set()
    try:
        with path.open(encoding="utf-8", errors="replace") as fh:
            for line in fh:
                if not line.strip():
                    continue
                try:
                    record = json.loads(line)
                except ValueError:
                    continue
                content = (record.get("message") or {}).get("content")
                if not isinstance(content, list):
                    continue
                for block in content:
                    if not isinstance(block, dict):
                        continue
                    # An id-less block pairs with nothing, so it can neither
                    # open nor close a call; ignoring it keeps a malformed
                    # record from deciding the verdict either way.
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
    """The submitted prompt text carried by `record`, or None if it carries none.

    Three shapes hold one, because a body's landing place depends on whether a
    turn was already running when it was submitted: a plain `user` message, a
    `queue-operation` (typed mid-turn, so Claude Code queued it), and the
    `queued_command` attachment written when that queue is drained.
    """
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
    """The most recently submitted body at `cwd` starting with `prefix`, or None.

    Claude Code's own durable record of what actually reached the composer,
    which is the only place a body can be checked in full: past roughly a
    thousand characters the composer collapses a fast keystroke burst into
    `[Pasted text #N]` placeholders, so the screen shows fragments and
    `cmux._screen_shows` cannot see the middle of a long prompt at all.

    Newest match wins. No match is None, never "the body was corrupted" — the
    record may simply not be written yet.
    """
    best: tuple[str, str] | None = None
    for path in _session_files(cwd):
        try:
            with path.open(encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    if not line.strip():
                        continue
                    try:
                        record = json.loads(line)
                    except ValueError:
                        continue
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
    """True when a Claude turn is running at `cwd`, False when none is, None
    when it cannot be told.

    None is the fail-open answer and is deliberately distinct from False, on
    `cmux._screen_shows`' rule: a caller that cannot see must not read silence
    as evidence. Here that means no transcript inside `LIVE_WINDOW_SECONDS`
    (nothing has run here recently enough to have an opinion) or an unreadable
    file.

    Any one session in flight answers for the whole worktree, since a send is
    addressed to the workspace rather than to a session.
    """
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
    """`(api_error, first line of the last assistant text)` in `path`, or None
    when it is unreadable or holds no assistant text."""
    last: tuple[bool, str] | None = None
    try:
        with path.open(encoding="utf-8", errors="replace") as fh:
            for line in fh:
                try:
                    record = json.loads(line)
                except ValueError:
                    continue
                message = record.get("message") if isinstance(record, dict) else None
                if not isinstance(message, dict) or message.get("role") != "assistant":
                    continue
                content = message.get("content")
                blocks = content if isinstance(content, list) else []
                texts = [
                    b["text"].strip()
                    for b in blocks
                    if isinstance(b, dict) and isinstance(b.get("text"), str)
                ]
                text = next((t for t in reversed(texts) if t), "")
                if text:
                    last = (bool(record.get("isApiErrorMessage")), text.splitlines()[0])
    except OSError:
        return None
    return last


def turns_since(cwd: os.PathLike[str] | str, since: float) -> list[tuple[str, str]]:
    """`(end state, first line of the last reply)` for each session at `cwd`
    written after `since` (epoch seconds), newest first. The state is `error`
    (the turn died on an API error), `running` or `idle`. A session with no
    readable reply is left out — the format is Claude Code's, not ours."""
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
        if reply is None:
            continue
        api_error, line = reply
        state = (
            "error" if api_error else "running" if _has_open_tool_use(path) else "idle"
        )
        out.append((state, line))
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
