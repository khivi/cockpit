"""Two caches: per-PR JSON snapshots under CACHE_DIR, and flat one-string-per-file cells under
FLAT_CACHE_DIR (flat so a starship subprocess reads one cell without parsing JSON)."""

from __future__ import annotations

import json
import os
import re
import stat
import tempfile
import time
from pathlib import Path
from typing import TYPE_CHECKING

from .config import CACHE_DIR, ensure_state_dirs
from .pills import ci_glyph as _ci_glyph
from .pills import decide_pills

if TYPE_CHECKING:
    from collections.abc import Mapping

    from .gh import PR
    from .git import Worktree
    from .nudges import NudgePref


def muted_payload(pref: NudgePref | None) -> str:
    return "muted" if (pref is not None and pref.muted) else ""


def snoozed_payload(pref: NudgePref | None) -> str:
    return "snoozed" if (pref is not None and pref.snoozed) else ""


def repo_slug(repo_name: str) -> str:
    return repo_name.replace("/", "_")


def _atomic_write_json(path: Path, payload: dict) -> None:
    atomic_write(path, json.dumps(payload, indent=2))


def _pr_path(repo_name: str, number) -> Path:
    return CACHE_DIR / f"{repo_slug(repo_name)}__pr-{number}.json"


def write_pr_cache(
    repo_name: str,
    pr: PR,
    wt: Worktree | None = None,
    pref: NudgePref | None = None,
    ticket: dict | None = None,
    *,
    reused_branch: bool = False,
    other_author: str = "",
) -> dict:
    """`cwd` (the worktree path, "" if none) keys the flat cells; `other_author` is the PR author
    only when it is not the daemon's user; `reusedBranch` is the daemon's decision, trusted by readers."""
    ensure_state_dirs()
    payload = {
        "number": pr.number,
        "title": pr.title,
        "branch": pr.branch,
        "cwd": str(wt.path) if wt else "",
        "base": pr.base,
        "state": pr.state,
        "isDraft": pr.is_draft,
        "ci": pr.ci,
        "review": pr.review_decision,
        "url": pr.url,
        "updatedAt": pr.updated_at,
        "unaddressed": pr.unaddressed,
        "total": pr.total_from_others,
        "mergeable": pr.mergeable,
        "muted": muted_payload(pref),
        "snoozed": snoozed_payload(pref),
        "pills": decide_pills(pr, wt, pref),
        "headRefOid": pr.head_oid,
        "reusedBranch": reused_branch,
        "author": other_author,
        "nudge": pr.nudge_issue,
    }
    if ticket is not None:
        payload["ticket"] = ticket
    _atomic_write_json(_pr_path(repo_name, pr.number), payload)
    return payload


def restamp_pref(repo_name: str, number: int, cwd: os.PathLike[str] | str, pref: NudgePref) -> None:
    """Re-stamp muted/snoozed on one snapshot and republish its cells; no-op without a snapshot."""
    path = _pr_path(repo_name, number)
    try:
        payload = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError):
        return
    payload["muted"] = muted_payload(pref)
    payload["snoozed"] = snoozed_payload(pref)
    _atomic_write_json(path, payload)
    _publish_pr_cells(cwd, payload)


def _iter_cache(pattern: str):
    if not CACHE_DIR.is_dir():
        return
    for path in CACHE_DIR.glob(pattern):
        try:
            payload = json.loads(path.read_text())
        except (OSError, json.JSONDecodeError):
            continue
        yield path, payload


def _pr_payload_rank(payload: dict) -> tuple[int, str, int]:
    """OPEN (drafts included) beats MERGED/CLOSED, then newer updatedAt, then higher number."""
    try:
        number = int(payload.get("number") or 0)
    except (TypeError, ValueError):
        number = 0
    return (
        1 if str(payload.get("state") or "").upper() == "OPEN" else 0,
        str(payload.get("updatedAt") or ""),
        number,
    )


def _best_by_branch(pattern: str) -> dict[str, dict]:
    best: dict[str, dict] = {}
    for _, payload in _iter_cache(pattern):
        branch = payload.get("branch")
        if branch and (branch not in best or _pr_payload_rank(payload) > _pr_payload_rank(best[branch])):
            best[branch] = payload
    return best


def find_pr_payload(branch: str, repo_name: str | None = None) -> dict | None:
    pattern = f"{repo_slug(repo_name)}__pr-*.json" if repo_name else "*.json"
    cands = [p for _, p in _iter_cache(pattern) if p.get("branch") == branch]
    return max(cands, key=_pr_payload_rank) if cands else None


def find_pr_payload_for_cwd(cwd: os.PathLike[str] | str, branch: str) -> dict | None:
    """Prefers the snapshot stamped with this worktree; else unstamped ones on the branch.
    A snapshot stamped with another worktree is never served."""
    target = str(Path(cwd).resolve())
    here: list[dict] = []
    unstamped: list[dict] = []
    for _, payload in _iter_cache("*__pr-*.json"):
        if payload.get("branch") != branch:
            continue
        stamp = payload.get("cwd")
        if not stamp:
            unstamped.append(payload)
        elif str(Path(stamp).resolve()) == target:
            here.append(payload)
    candidates = here or unstamped
    return max(candidates, key=_pr_payload_rank) if candidates else None


def load_pr_payloads_by_branch(repo_name: str) -> dict[str, dict]:
    return _best_by_branch(f"{repo_slug(repo_name)}__pr-*.json")


def load_pr_payloads() -> dict[str, dict]:
    return {path.stem: payload for path, payload in _iter_cache("*__pr-*.json")}


def delete_pr_caches_for_branch(repo_name: str, branch: str) -> None:
    for path, data in _iter_cache(f"{repo_slug(repo_name)}__pr-*.json"):
        if data.get("branch") == branch:
            path.unlink(missing_ok=True)


def drop_bare_name_pr_caches(owner: str, name: str) -> None:
    """Unlink pre-owner `<name>__pr-N.json` snapshots; the daemon rewrites live ones each slow tick."""
    if repo_slug(f"{owner}/{name}") == name:
        return
    for path, _ in _iter_cache(f"{name}__pr-*.json"):
        path.unlink(missing_ok=True)


def prune_superseded_pr_caches(repo_name: str) -> list[Path]:
    """Unlink snapshots that lost to a higher-ranked one on the same branch; returns the removed paths."""
    by_branch: dict[str, list[tuple[Path, dict]]] = {}
    for path, payload in _iter_cache(f"{repo_slug(repo_name)}__pr-*.json"):
        if payload.get("branch"):
            by_branch.setdefault(payload["branch"], []).append((path, payload))
    pruned: list[Path] = []
    for entries in by_branch.values():
        if len(entries) < 2:
            continue
        winner, _ = max(entries, key=lambda e: _pr_payload_rank(e[1]))
        for path, _ in entries:
            if path != winner:
                path.unlink(missing_ok=True)
                pruned.append(path)
    return pruned


def prune_closed_pr_caches(repo_name: str, live: set[int], wt_branches: set[str]) -> list[Path]:
    """Unlink snapshots of PRs absent from `live` and on no worktree branch. Call only after a successful fetch."""
    pruned: list[Path] = []
    for path, payload in _iter_cache(f"{repo_slug(repo_name)}__pr-*.json"):
        if payload.get("number") in live or payload.get("branch") in wt_branches:
            continue
        path.unlink(missing_ok=True)
        pruned.append(path)
    return pruned


# Per-user name and 0700: a shared /tmp would let another user pre-create the directory.
FLAT_CACHE_DIR = Path(tempfile.gettempdir()) / f"cockpit-cache-{os.getuid()}"


def _inbox_path(bucket: str) -> Path:
    return CACHE_DIR / f"{repo_slug(bucket)}__tickets.json"


def write_ticket_inbox(bucket: str, tickets: list[dict]) -> None:
    """Replaces the bucket's whole list; callers must not pass an empty list from a failed fetch."""
    ensure_state_dirs()
    _atomic_write_json(
        _inbox_path(bucket), {"bucket": bucket, "tickets": tickets, "fetched_at": time.time()}
    )


def read_ticket_inbox(bucket: str) -> list[dict]:
    try:
        payload = json.loads(_inbox_path(bucket).read_text())
    except (OSError, json.JSONDecodeError):
        return []
    tickets = payload.get("tickets")
    return tickets if isinstance(tickets, list) else []


def _inbox_bucket(path: Path, payload: dict) -> str:
    return str(payload.get("bucket") or path.name.removesuffix("__tickets.json"))


def prune_ticket_inboxes(keep: set[str]) -> None:
    for path, payload in _iter_cache("*__tickets.json"):
        if _inbox_bucket(path, payload) not in keep:
            path.unlink(missing_ok=True)


def load_ticket_inboxes() -> dict[str, list[dict]]:
    return {
        _inbox_bucket(path, payload): payload["tickets"]
        for path, payload in _iter_cache("*__tickets.json")
        if isinstance(payload.get("tickets"), list)
    }


def delivered_ticket_ids() -> list[str]:
    return [
        str(ticket.get("id") or "")
        for _path, payload in _iter_cache("*__pr-*.json")
        for ticket in (payload.get("ticket") or {}).get("tickets") or []
    ]


def stamp_inbox_in_flight(active_ids: set[str]) -> None:
    """Always writes `in_flight` (False too): a worktree can appear between two fetches."""
    for path, payload in _iter_cache("*__tickets.json"):
        tickets = payload.get("tickets")
        if not isinstance(tickets, list):
            continue
        for ticket in tickets:
            if isinstance(ticket, dict):
                ticket["in_flight"] = str(ticket.get("id") or "").casefold() in active_ids
        _atomic_write_json(path, payload)


def _spawn_failures_path() -> Path:
    return CACHE_DIR / "spawn-failures.json"


def write_spawn_failures(failures: list[dict]) -> None:
    """`[]` is an answer; callers must not pass a failed read."""
    ensure_state_dirs()
    _atomic_write_json(_spawn_failures_path(), {"failures": failures, "fetched_at": time.time()})


def load_spawn_failures() -> list[dict]:
    try:
        payload = json.loads(_spawn_failures_path().read_text())
    except (OSError, json.JSONDecodeError):
        return []
    failures = payload.get("failures")
    return failures if isinstance(failures, list) else []


def _ensure_flat_cache_dir() -> Path:
    """Raises PermissionError for a symlink or another user's directory."""
    FLAT_CACHE_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    st = FLAT_CACHE_DIR.lstat()
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid():
        raise PermissionError(f"{FLAT_CACHE_DIR} is not a directory this user owns")
    if st.st_mode & 0o077:
        FLAT_CACHE_DIR.chmod(0o700)
    return FLAT_CACHE_DIR


def atomic_write(path: Path, payload: str) -> None:
    """mkstemp tmp + rename: concurrent writers never share a tmp name, and planted links aren't followed."""
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f"{path.name}.tmp.")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(payload)
        Path(tmp).replace(path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


# C0, DEL and C1 (0x9B is an alternate CSI).
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f]")


def strip_control(text: str) -> str:
    """Control chars become U+FFFD (not dropped) so tampering stays visible and widths hold."""
    return _CONTROL_RE.sub("�", text)


_SGR_RE = re.compile(r"\x1b\[[0-9;]*m")
_CONTROL_BUT_LINES_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")


def strip_control_keep_sgr(text: str) -> str:
    """Multi-line variant: SGR colour, newlines and tabs survive."""
    parts = _SGR_RE.split(text)
    codes = _SGR_RE.findall(text)
    out = [_CONTROL_BUT_LINES_RE.sub("�", parts[0])]
    for code, part in zip(codes, parts[1:], strict=True):
        out += [code, _CONTROL_BUT_LINES_RE.sub("�", part)]
    return "".join(out)


def read_text(path: Path) -> str:
    """"" on IO error. Strips whitespace first so a trailing newline isn't a U+FFFD."""
    try:
        return strip_control(path.read_text().strip())
    except OSError:
        return ""


def session_cache(stem: str, sid: str | None) -> Path:
    return _ensure_flat_cache_dir() / f"{stem}{f'-{sid}' if sid else ''}"


def _cwd_key(cwd: os.PathLike[str] | str) -> str:
    return str(Path(cwd).resolve()).replace("/", "-").lstrip("-")


def cwd_cache(stem: str, cwd: os.PathLike[str] | str) -> Path:
    """Every worktree cell is keyed by path: branch names are not unique across repos."""
    return _ensure_flat_cache_dir() / f"{stem}-{_cwd_key(cwd)}"


# Claude Code's project dir slug is one-way (non-alphanumerics collapse to `-`): only walk forwards.
CLAUDE_PROJECTS_DIR = Path.home() / ".claude" / "projects"


def _claude_project_slug(cwd: os.PathLike[str] | str) -> str:
    return re.sub(r"[^A-Za-z0-9]", "-", str(Path(cwd).resolve()))


def _float_cell(path: Path) -> float:
    return float(read_text(path) or 0)


def worktree_cost(cwd: os.PathLike[str] | str) -> float:
    """Sum of existing `cost-<sid>` cells for sessions recorded under cwd's project dir; 0.0 if none."""
    proj = CLAUDE_PROJECTS_DIR / _claude_project_slug(cwd)
    try:
        sids = [p.stem for p in proj.glob("*.jsonl")]
    except OSError:
        return 0.0
    total = 0.0
    for sid in sids:
        try:
            total += _float_cell(session_cache("cost", sid))
        except ValueError:
            continue
    return total


def write_worktree_cost_cache(cwd: os.PathLike[str] | str) -> None:
    """"" (not "0") for a costless worktree, so readers can tell unset from zero."""
    total = worktree_cost(cwd)
    atomic_write(cwd_cache("wt-cost", cwd), f"{total:.4f}" if total > 0 else "")


def write_session_wait_cache(cwd: os.PathLike[str] | str, reason: str) -> None:
    atomic_write(cwd_cache("session-wait", cwd), reason)


def write_session_answer_cache(cwd: os.PathLike[str] | str, body: str, state: str) -> None:
    atomic_write(cwd_cache("session-answer", cwd), body)
    atomic_write(cwd_cache("session-answer-state", cwd), state)


def write_ports_cache(cwd: os.PathLike[str] | str, ports: list[int]) -> None:
    atomic_write(cwd_cache("ports", cwd), " ".join(map(str, ports)))


def write_diff_comments_cache(cwd: os.PathLike[str] | str, count: int) -> None:
    atomic_write(cwd_cache("diff-comments", cwd), str(count) if count else "")


def read_worktree_cost(cwd: os.PathLike[str] | str) -> float:
    try:
        return _float_cell(cwd_cache("wt-cost", cwd))
    except ValueError:
        return 0.0


def cost_reporting_available() -> bool:
    """True once any session has reported a non-zero cost (some plans report 0 always)."""
    try:
        cells = FLAT_CACHE_DIR.glob("cost-*")
    except OSError:
        return False
    for cell in cells:
        try:
            if _float_cell(cell) > 0:
                return True
        except ValueError:
            continue
    return False


def _resolve_state(state: str, is_draft: bool, review: str) -> str:
    if state == "OPEN":
        if is_draft:
            return "DRAFT"
        if review:
            return review
    return state


_STATUSLINE_TICKET_MAX = 40


def ticket_display(t: dict, provider: str, *, missing: str = "", max_len: int | None = None) -> str:
    """Trello ids are opaque, so show the resolved handle (card number, else name, ellipsized to
    `max_len`); other providers' ids are the handle."""
    if provider == "trello":
        text = str(t.get("title") or t.get("id") or missing)
        if max_len is not None and len(text) > max_len:
            text = text[: max_len - 1] + "…"
        return text
    return str(t.get("id") or missing)


def ticket_pill_id(block: dict | None) -> str:
    block = block or {}
    tickets = block.get("tickets") or []
    if not tickets:
        return ""
    return ticket_display(tickets[0], str(block.get("provider") or ""), max_len=_STATUSLINE_TICKET_MAX)


def _write_pr_flat_cells(
    cwd: os.PathLike[str] | str,
    *,
    state: str,
    number: int | None,
    title: str,
    muted: str,
    comments: int,
    total: int = 0,
    author: str = "",
    nudge: str = "",
    ticket_id: str = "",
    base: str = "",
    snoozed: str = "",
) -> None:
    """The eleven shared PR cells (not `pr-checks`, whose writers differ). Always written, so stale values clear."""
    for stem, value in (
        ("pr-state", state),
        ("pr-num", str(number) if number else ""),
        ("pr-title", str(title or "")),
        ("pr-muted", str(muted or "")),
        ("pr-comments", str(comments) if comments else ""),
        ("pr-comments-total", str(total) if total else ""),
        ("pr-author", str(author or "")),
        ("pr-nudge", str(nudge or "")),
        ("pr-ticket", str(ticket_id or "")),
        ("pr-base", str(base or "")),
        ("pr-snoozed", str(snoozed or "")),
    ):
        atomic_write(cwd_cache(stem, cwd), value)


def _publish_pr_cells(cwd: os.PathLike[str] | str, payload: dict) -> None:
    _write_pr_flat_cells(
        cwd,
        state=_resolve_state(
            str(payload.get("state") or ""), bool(payload.get("isDraft")), str(payload.get("review") or "")
        ),
        number=payload.get("number"),
        title=str(payload.get("title") or ""),
        muted=str(payload.get("muted") or ""),
        comments=int(payload.get("unaddressed") or 0),
        total=int(payload.get("total") or 0),
        author=str(payload.get("author") or ""),
        nudge=str(payload.get("nudge") or ""),
        ticket_id=ticket_pill_id(payload.get("ticket")),
        base=str(payload.get("base") or ""),
        snoozed=str(payload.get("snoozed") or ""),
    )


def refresh_pr_data(cwd: os.PathLike[str] | str, branch: str) -> None:
    """Republish the pr-* cells from the snapshot; none (or a reused-branch one) empties them."""
    if not branch:
        return
    data = find_pr_payload_for_cwd(cwd, branch)
    if data is None or data.get("reusedBranch"):
        _write_pr_flat_cells(cwd, state="", number=None, title="", muted="", comments=0)
        return
    _publish_pr_cells(cwd, data)


def refresh_pr_checks(cwd: os.PathLike[str] | str, branch: str) -> None:
    if not branch:
        return
    data = find_pr_payload_for_cwd(cwd, branch)
    usable = data is not None and not data.get("reusedBranch")
    atomic_write(cwd_cache("pr-checks", cwd), _ci_glyph(str(data.get("ci") or "")) if usable else "")


def write_git_state_cache(
    cwd: os.PathLike[str] | str, repo_name: str = "", sidebar_tag: str = ""
) -> None:
    """The `git-branch` cell is the authority on "populated": an empty branch empties all three."""
    from .git import ahead_of_origin, behind_of_origin, count_status, current_branch

    atomic_write(cwd_cache("git-repo", cwd), repo_name or "")
    atomic_write(cwd_cache("git-repo-tag", cwd), sidebar_tag)
    branch = current_branch(cwd)
    if not branch:
        status = sync = ""
    else:
        counts = count_status(Path(cwd))
        status = f"{counts.staged} {counts.unstaged} {counts.untracked}"
        sync = f"{ahead_of_origin(cwd, branch)} {behind_of_origin(cwd, branch)}"
    atomic_write(cwd_cache("git-branch", cwd), branch)
    atomic_write(cwd_cache("git-status", cwd), status)
    atomic_write(cwd_cache("git-sync", cwd), sync)


def _write_base_count(stem: str, cwd: os.PathLike[str] | str, count: int) -> None:
    atomic_write(cwd_cache(stem, cwd), "" if count < 0 else str(count))


def write_base_distance(cwd: os.PathLike[str] | str, count: int) -> None:
    _write_base_count("base-distance", cwd, count)


def write_base_ahead(cwd: os.PathLike[str] | str, count: int) -> None:
    _write_base_count("base-ahead", cwd, count)


def write_worktree_pr_cache(
    cwd: os.PathLike[str] | str,
    *,
    state: str,
    is_draft: bool,
    review_decision: str,
    number: int | None,
    title: str,
    ci_glyph: str = "",
    muted: str = "",
    comments: int = 0,
    total: int = 0,
    author: str = "",
    nudge: str = "",
    ticket_id: str = "",
    base: str = "",
    snoozed: str = "",
) -> None:
    _write_pr_flat_cells(
        cwd,
        state=_resolve_state(state, is_draft, review_decision),
        number=number,
        title=title,
        muted=muted,
        comments=comments,
        total=total,
        author=author,
        nudge=nudge,
        ticket_id=ticket_id,
        base=base,
        snoozed=snoozed,
    )
    if ci_glyph:
        atomic_write(cwd_cache("pr-checks", cwd), ci_glyph)


_PR_CELLS = (
    "pr-state",
    "pr-num",
    "pr-title",
    "pr-muted",
    "pr-comments",
    "pr-comments-total",
    "pr-author",
    "pr-nudge",
    "pr-ticket",
    "pr-base",
    "pr-snoozed",
    "pr-checks",
)


def clear_pr_flat_cells(cwd: os.PathLike[str] | str) -> None:
    for stem in _PR_CELLS:
        atomic_write(cwd_cache(stem, cwd), "")


def republish_pr_caches_from_disk(branch_by_cwd: Mapping[str, str]) -> None:
    """JSON -> flat cells for every stamped snapshot, no gh calls (flat cells live in a wipeable tmpdir).

    A listed worktree now on another branch has a stale stamp: it publishes nothing and is cleared.
    PRs with an empty cwd are skipped."""
    if not CACHE_DIR.is_dir():
        return
    best_by_cwd: dict[str, dict | None] = {}
    for _, payload in _iter_cache("*__pr-*.json"):
        cwd = payload.get("cwd")
        if not cwd:
            continue
        held = branch_by_cwd.get(cwd)
        if held is not None and held != payload.get("branch"):
            best_by_cwd.setdefault(cwd, None)
            continue
        cur = best_by_cwd.get(cwd)
        if cur is None or _pr_payload_rank(payload) > _pr_payload_rank(cur):
            best_by_cwd[cwd] = payload
    for cwd, payload in best_by_cwd.items():
        if payload is None or payload.get("reusedBranch"):
            clear_pr_flat_cells(cwd)
            continue
        _publish_pr_cells(cwd, payload)
        atomic_write(cwd_cache("pr-checks", cwd), _ci_glyph(str(payload.get("ci") or "")))


def warm_all(branch: str | None = None) -> None:
    from .git import current_branch, worktree_root

    cwd = worktree_root(Path.cwd()) or Path.cwd()
    branch = branch or current_branch(cwd)
    if not branch:
        return
    refresh_pr_data(cwd, branch)
    refresh_pr_checks(cwd, branch)
    _seed_transcript_from_project_dir()


def _seed_transcript_from_project_dir() -> None:
    """Seeds a session-less transcript-path cell from the newest project JSONL."""
    mangled = "-" + str(Path.cwd()).lstrip("/").replace("/", "-").replace(".", "-")
    project_dir = Path.home() / ".claude" / "projects" / mangled
    if not project_dir.is_dir():
        return
    candidates = sorted(project_dir.glob("*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)
    if candidates:
        atomic_write(session_cache("transcript-path", None), str(candidates[0]))
