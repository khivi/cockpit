from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Iterable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from pathlib import Path

from . import action_log, run, seed_bodies, seed_queue, tool, transcript
from .colors import CMUX_COLOR_ANSI, bold, dim
from .constants import MAIN_BRANCHES
from .gh import PR
from .git import Worktree
from .issue_color import issue_color
from .log_format import verb
from .nudges import NudgePref
from .pills import ci_glyph, decide_pills
from .prompts import build_orphan_prompt, build_pr_prompt, claude_command, split_prompt_prefix

GREEN = "#16a34a"
RED = "#eb445a"
ORANGE = "#ff9500"
BLUE = "#3b82f6"
GREY = "#6b7280"
YELLOW = "#facc15"
PURPLE = "#8957e5"

WORKSPACE_COLORS = frozenset(CMUX_COLOR_ANSI)

COCKPIT_KEY = "cockpit_pr"  # legacy; apply_pills clears it every cycle
PARKED_KEY = "parked"
PARKED_ICON = "💤"
BLOCKED_KEY = "blocked"
LOOP_KEY = "loop"
LOOP_ICON = "🔁"
ORPHAN_KEY = "worktree"
ORPHAN_ICON = "🛠️"
WIP_KEY = "wip"
WIP_ICON = "✏️"
STALE_KEY = "stale"
STALE_ICON = "↻"
DEVDONE_KEY = "devdone"  # passive: not in ACTIONABLE_KEYS, never a send
DEVDONE_ICON = "🏁"
MUTED_KEY = "muted"
MUTED_ICON = "🔇"
PR_KEY = "pr"
OWNER_KEY = "owner"
OWNER_ICON = "👥"

PR_STATUS_STYLE = {
    "draft": ("⚪", GREY),
    "open": ("🟢", GREEN),
    "merged": ("🟣", PURPLE),
    "closed": ("🔴", RED),
}
_CI_PILL_COLOR = {"pending": ORANGE, "unknown": RED}
ACTIONABLE_KEYS = ("ci", "comments", "merge", "draft", "approved", "rebase", "wip", MUTED_KEY)

# limux lacks these verbs, so they no-op there.
_CMUX_ONLY_VERBS = frozenset({
    "set-status", "clear-status", "workspace-action", "workspace-group", "reorder-workspace",
    "diff", "tree", "move-surface", "close-surface",
})

STACK_GROUP_ICON = "square.stack"
REVIEW_GROUP_ICON = "eyeglasses"
SNOOZE_GROUP_ICON = "moon.zzz"
ANCHOR_KEEPALIVE_COMMAND = "echo 'cockpit fold anchor — safe to ignore'"
DIFF_VIEWER_URL_PREFIX = "cmux-diff-viewer://"
_WS_REF = r"(workspace:[\w-]+)"


class CmuxUnavailable(RuntimeError):
    pass


def _resolve_binary(verb: str) -> str | None:
    backend = tool.resolve_tool()
    if backend == "none" or (verb in _CMUX_ONLY_VERBS and backend != "cmux"):
        return None
    return backend if shutil.which(backend) else None


def require_workspace_binary() -> None:
    backend = tool.resolve_tool()
    if backend != "none" and shutil.which(backend):
        return
    print(
        "cockpit: tool=none in config — workspace commands disabled"
        if backend == "none"
        else f"cockpit: '{backend}' not found on PATH — install cmux "
        "(https://github.com/manaflow-ai/cmux) or limux (https://github.com/am-will/limux)",
        file=sys.stderr,
    )
    sys.exit(2)


def cmux(*args: str, check: bool = True) -> str:
    verb = args[0] if args else ""
    binary = _resolve_binary(verb)
    if binary is None:
        if check:
            backend = tool.resolve_tool()
            hint = (
                " (requires cmux; current tool is limux)"
                if verb in _CMUX_ONLY_VERBS and backend == "limux"
                else f" (current tool: {backend})"
            )
            raise FileNotFoundError(f"cockpit: '{verb}' unavailable{hint}")
        return ""
    return run([binary, *args], check=check)


def _json(*args: str):
    """Parsed output of a cmux call that must succeed; raises RuntimeError/FileNotFoundError/ValueError."""
    return json.loads(cmux(*args, check=True))


def _has_pill(lines: list[str], *keys: str) -> bool:
    return any(line.lstrip().startswith(k + "=") for line in lines for k in keys)


def _pill_value(lines: list[str], key: str) -> str | None:
    """Value of `key=` in a list-status dump, minus trailing icon=/color= attributes."""
    for line in lines:
        s = line.strip()
        if s.startswith(key + "="):
            rest = s[len(key) + 1:]
            for sep in (" icon=", " color="):
                if (idx := rest.find(sep)) != -1:
                    rest = rest[:idx]
            return rest.strip() or None
    return None


def _native_claude_state(lines: list[str]) -> str | None:
    return _pill_value(lines, "claude_code")


def _status_lines(ref: str) -> list[str]:
    return cmux("list-status", "--workspace", ref, check=False).splitlines()


def _set_status(ref: str, key: str, value: str, color: str) -> None:
    cmux("set-status", key, value, "--workspace", ref, "--color", color, check=False)


def _clear_status(ref: str, key: str) -> None:
    cmux("clear-status", key, "--workspace", ref, check=False)


def _apply_count_pill(ref: str, key: str, icon: str, count: int, *, color: str = ORANGE) -> None:
    if count > 0:
        _set_status(ref, key, f"{icon} {count}", color)
    else:
        _clear_status(ref, key)


def set_workspace_color(ref: str, color: str) -> None:
    cmux("workspace-action", "--action", "set-color", "--color", color, "--workspace", ref, check=False)


@dataclass(frozen=True)
class WorkspaceGroup:
    ref: str
    name: str
    anchor: str  # the workspace whose sidebar row is the group header
    members: tuple[str, ...]
    icon: str = ""


def _group_from_json(blob: dict) -> WorkspaceGroup | None:
    if not blob.get("ref"):
        return None
    return WorkspaceGroup(
        ref=blob["ref"],
        name=blob.get("name") or "",
        anchor=blob.get("anchor_workspace_ref") or "",
        members=tuple(blob.get("member_workspace_refs") or ()),
        icon=blob.get("icon_symbol") or "",
    )


def read_workspace_groups() -> list[WorkspaceGroup] | None:
    """None when the read failed, unlike list_workspace_groups: a creating pass must not mistake it for "no groups"."""
    out = cmux("workspace-group", "list", "--json", check=False)
    try:
        blobs = json.loads(out or "{}").get("groups") or []
    except (json.JSONDecodeError, AttributeError):
        return None
    return [g for g in map(_group_from_json, blobs) if g is not None]


def list_workspace_groups() -> list[WorkspaceGroup]:
    return read_workspace_groups() or []


def _group_cmd(*args: str) -> None:
    cmux("workspace-group", *args, check=False)


def _durable_anchor(group: WorkspaceGroup, name: str, refs: list[str]) -> WorkspaceGroup:
    """Swap the command-less anchor `create` makes (no terminal, dies, so the fold churns) for one with a live shell."""
    anchor = spawn_workspace(name, Path.home(), ANCHOR_KEEPALIVE_COMMAND)
    if anchor is None:
        return group
    _group_cmd("add", "--group", group.ref, "--workspace", anchor)
    _group_cmd("set-anchor", "--group", group.ref, "--workspace", anchor)
    if group.anchor in refs:  # a real member: closing it would kill its session
        _group_cmd("add", "--group", group.ref, "--workspace", group.anchor)
    else:
        cmux_close_workspace_best_effort(group.anchor)
    return replace(group, anchor=anchor)


def create_workspace_group(
    name: str, refs: list[str], *, icon: str = STACK_GROUP_ICON, collapsed: bool = False
) -> WorkspaceGroup | None:
    if not refs:
        return None
    # cmux prepends each --from entry, so reverse to put the first ref on top.
    created = cmux(
        "workspace-group", "create", "--name", name, "--cwd", str(Path.home()),
        "--from", ",".join(reversed(refs)), "--json", check=False,
    )
    try:
        group = _group_from_json(json.loads(created or "{}").get("group") or {})
    except (json.JSONDecodeError, AttributeError):
        return None
    if group is None:
        return None
    _group_cmd("set-icon", group.ref, "--symbol", icon)
    if collapsed:
        _group_cmd("collapse", group.ref)
    return _durable_anchor(group, name, refs)


def add_to_workspace_group(group_ref: str, ref: str) -> None:
    _group_cmd("add", "--group", group_ref, "--workspace", ref)


def remove_from_workspace_group(ref: str) -> None:
    _group_cmd("remove", "--workspace", ref)


def rename_workspace_group(group_ref: str, name: str) -> None:
    _group_cmd("rename", group_ref, "--name", name)


def rename_group_anchor(anchor: str, name: str) -> None:
    if anchor:
        cmux("rename-workspace", "--workspace", anchor, name, check=False)


def move_workspace_group_to_end(group_ref: str) -> None:
    _group_cmd("move", group_ref, "--to-index", "9999")  # clamps to last


def loose_row_moves(
    rows: list[str], groups: list[WorkspaceGroup], trailing_icons: frozenset[str]
) -> list[tuple[str, str, str]]:
    """(kind, ref, before) moves lifting rows below the first trailing fold back above it."""
    trailing = [g for g in groups if g.icon in trailing_icons]
    sunk = {ref for g in trailing for ref in g.members}
    head_index = next((i for i, ref in enumerate(rows) if ref in sunk), None)
    if head_index is None:
        return []
    head = next(g for g in trailing if rows[head_index] in g.members)
    others = [g for g in groups if g.icon not in trailing_icons]
    other_by_anchor = {g.anchor: g for g in others}
    other_members = {ref for g in others for ref in g.members}
    moves: list[tuple[str, str, str]] = []
    for ref in rows[head_index + 1:]:
        if ref in sunk:
            continue
        if ref in other_by_anchor:
            moves.append(("group", other_by_anchor[ref].ref, head.ref))
        elif ref not in other_members:
            moves.append(("workspace", ref, head.anchor))
    return moves


def lift_loose_workspaces(trailing_icons: frozenset[str]) -> None:
    groups = read_workspace_groups()
    if not groups:
        return
    for kind, ref, before in loose_row_moves(list_workspaces(), groups, trailing_icons):
        if kind == "group":
            _group_cmd("move", ref, "--before", before)
        else:
            cmux("reorder-workspace", "--workspace", ref, "--before", before, check=False)


def ungroup_workspaces(group_ref: str) -> None:
    _group_cmd("ungroup", group_ref)


def _surface_tree() -> dict:
    try:
        tree = json.loads(cmux("tree", "--json", "--id-format", "both", check=False))
    except ValueError:
        return {}
    return tree if isinstance(tree, dict) else {}


def _move_diff_to_caller_pane(diff_stdout: str) -> None:
    """Cosmetic: re-home the new diff split as a tab in the caller's pane; failures leave the split."""
    found = re.search(r"\bsurface=(\S+)", diff_stdout)
    pane = (_surface_tree().get("caller") or {}).get("pane_id") if found else None
    if pane:
        cmux("move-surface", "--surface", found.group(1), "--pane", pane, "--focus", "true", check=False)


def render_diff(
    patch: str | None = None,
    *,
    cwd: str | os.PathLike,
    title: str,
    source: str | None = None,
    base: str | None = None,
    timeout: float = 30.0,
) -> str:
    """Returns "" on success, else an error. Must run inside the target workspace (inherits CMUX_*_ID)."""
    if (patch is None) == (source is None):
        raise ValueError("render_diff needs exactly one of patch= or source=")
    if _resolve_binary("diff") is None:
        return f"diff viewer requires cmux (current tool: {tool.resolve_tool()})"
    cmd = ["cmux", "diff", *(["--source", source] if source else ["-"])]
    cmd += ["--title", title, "--layout", "unified", "--cwd", str(cwd), "--focus", "true"]
    if base:
        cmd += ["--base", base]
    try:
        # cwd is set too: comments are stored per repo root and cmux's choice of input is undocumented.
        proc = subprocess.run(
            cmd, input=patch or None, capture_output=True, text=True, timeout=timeout, cwd=str(cwd)
        )
    except (OSError, ValueError, subprocess.SubprocessError) as e:
        return f"cmux failed: {e}"
    if proc.returncode == 0:
        _move_diff_to_caller_pane(proc.stdout or "")
        return ""
    err = proc.stderr.strip()
    if "browser_disabled" in err:
        return "diff viewer needs the cmux browser — `cmux enable-browser`"
    return f"diff failed: {err[:80]}"


def diff_viewer_surfaces(tree: dict, workspace_id: str) -> list[str]:
    out = []
    for window in tree.get("windows") or []:
        for workspace in window.get("workspaces") or []:
            if workspace.get("id") != workspace_id:
                continue
            for pane in workspace.get("panes") or []:
                for surface in pane.get("surfaces") or []:
                    if (surface.get("url") or "").startswith(DIFF_VIEWER_URL_PREFIX) and surface.get("id"):
                        out.append(surface["id"])
    return out


def close_diff_viewers() -> int:
    tree = _surface_tree()
    workspace = (tree.get("caller") or {}).get("workspace_id")
    if not workspace:
        return 0
    surfaces = diff_viewer_surfaces(tree, workspace)
    for surface in surfaces:  # by UUID: refs renumber as surfaces close
        cmux("close-surface", "--surface", surface, check=False)
    return len(surfaces)


def apply_wip_pill(ref: str, dirty_count: int) -> None:
    _apply_count_pill(ref, WIP_KEY, WIP_ICON, dirty_count)


def apply_stale_pill(ref: str, behind_base: int) -> None:
    _apply_count_pill(ref, STALE_KEY, STALE_ICON, behind_base)


def apply_devdone_pill(ref: str, ticket: str | None) -> None:
    if ticket:
        _set_status(ref, DEVDONE_KEY, f"{DEVDONE_ICON} {ticket}", GREEN)
    else:
        _clear_status(ref, DEVDONE_KEY)


def list_workspaces() -> list[str]:
    return re.findall(_WS_REF, cmux("list-workspaces", check=False))


def wait_for_new_workspace_ref(existing: set[str], *, attempts: int = 20, delay: float = 0.15) -> str | None:
    for _ in range(attempts):
        time.sleep(delay)
        if new := set(list_workspaces()) - existing:
            return sorted(new)[0]
    return None


def spawn_workspace(name: str, cwd: Path, command: str) -> str | None:
    if tool.is_limux():
        m = re.search(_WS_REF, cmux("new-workspace", "--cwd", str(cwd), "--command", command, check=False))
        if m is None:
            return None
        cmux("rename-workspace", "--workspace", m.group(1), name, check=False)
        return m.group(1)
    before = set(list_workspaces())
    cmux("new-workspace", "--name", name, "--cwd", str(cwd), "--command", command, "--focus", "false")
    return wait_for_new_workspace_ref(before)


_FOLLOWUP_READY_TIMEOUT_SECONDS = 20.0
_FOLLOWUP_POLL_INTERVAL_SECONDS = 0.5
_FOLLOWUP_SEND_ATTEMPTS = 2
_FOLLOWUP_ECHO_POLLS = 10
_FOLLOWUP_ECHO_POLL_SECONDS = 1.0
_FOLLOWUP_ECHO_PREFIX_CHARS = 24
_BODY_CHECK_POLLS = 6
_BODY_CHECK_POLL_SECONDS = 1.0


def _screen_shows(ref: str, needle: str) -> bool | None:
    """None when the screen cannot be read: silence is not evidence."""
    if not tool.is_cmux():
        return None
    screen = cmux("read-screen", "--workspace", ref, "--lines", "40", check=False)
    return needle in screen if screen.strip() else None


def _queue_retry(ref: str, text: str) -> bool:
    seed_queue.enqueue(seed_queue.SeedRequest(ref=ref, text=text))
    return False


def one_line(text: str) -> str:
    for esc in ("\\n", "\\r", "\\t"):  # cmux send treats the literal two-char escapes as Enter/Tab
        text = text.replace(esc, " ")
    return " ".join(text.split())


def deliver_followup(ref: str, text: str, *, cwd: Path | None = None) -> bool:
    body = text
    seed_id = seed_bodies.write(text) if seed_bodies.command_installed() else None
    text = one_line(seed_bodies.token(seed_id) if seed_id else text)
    deadline = time.monotonic() + _FOLLOWUP_READY_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        if _native_claude_state(_status_lines(ref)) is not None:
            break
        time.sleep(_FOLLOWUP_POLL_INTERVAL_SECONDS)
    needle = text[:_FOLLOWUP_ECHO_PREFIX_CHARS].strip()
    verify = bool(needle) and _screen_shows(ref, needle) is False
    attempts = _FOLLOWUP_SEND_ATTEMPTS if verify else 1
    landed = not verify
    who = tool.resolve_tool()
    for _ in range(attempts):
        try:
            cmux("send", "--workspace", ref, text, check=True)
        except (RuntimeError, FileNotFoundError) as e:
            print(f"  warn: {who} followup send failed for {ref}: {e}", flush=True)
            return _queue_retry(ref, text)
        if not verify:
            break
        for _ in range(_FOLLOWUP_ECHO_POLLS):
            time.sleep(_FOLLOWUP_ECHO_POLL_SECONDS)
            if _screen_shows(ref, needle):
                landed = True
                break
        if landed:
            break
    if not landed:
        print(
            f"  warn: {who} followup never reached the composer for {ref} "
            f"after {attempts} attempts — not submitted: {needle}…",
            flush=True,
        )
        return _queue_retry(ref, text)
    try:
        cmux("send-key", "--workspace", ref, "enter", check=True)
    except (RuntimeError, FileNotFoundError) as e:
        print(f"  warn: {who} followup typed but not submitted for {ref}: {e}", flush=True)
        return False
    _warn_if_body_garbled(ref, body if seed_id else text, cwd)
    return True


def _warn_if_body_garbled(ref: str, text: str, cwd: Path | None) -> None:
    prefix = text[:_FOLLOWUP_ECHO_PREFIX_CHARS]
    if cwd is None or not prefix:
        return
    for _ in range(_BODY_CHECK_POLLS):
        time.sleep(_BODY_CHECK_POLL_SECONDS)
        landed = transcript.submitted_body(cwd, prefix)
        if landed is None:
            continue
        if landed.rstrip() != text.rstrip():
            print(
                f"  warn: followup body reached {ref} garbled — sent {len(text)} chars, "
                f"session received {len(landed)}. The session is acting on a corrupted prompt.",
                flush=True,
            )
        return


def rename_workspace_if_needed(ref: str, expected_name: str, current_name: str, *, dry: bool = False) -> bool:
    if not expected_name or current_name == expected_name:
        return False
    if not dry:
        cmux("rename-workspace", "--workspace", ref, expected_name, check=False)
    return True


def reconcile_workspace_names(
    names: dict[str, str], cwds: dict[str, Path], wts: list[Worktree], *, dry: bool = False
) -> list[tuple[str, str, str]]:
    wt_by_path = {wt.path.resolve(): wt for wt in wts}
    renamed: list[tuple[str, str, str]] = []
    for ref, cwd in cwds.items():
        wt = wt_by_path.get(cwd.resolve())
        if wt is None or wt.is_primary or wt.branch in MAIN_BRANCHES:
            continue
        current = names.get(ref, "")
        if rename_workspace_if_needed(ref, wt.workspace_name, current, dry=dry):
            renamed.append((ref, current, wt.workspace_name))
    return renamed


def _idle_skip_reason(lines: list[str]) -> str | None:
    # Native "Needs input" is ambiguous (idle-aged or a pending permission), so only "Idle" proves rest.
    native = _native_claude_state(lines)
    if native == "Running":
        return "mid-turn"
    if _has_pill(lines, BLOCKED_KEY):
        return "awaiting permission"
    if not (_has_pill(lines, "idle") or native == "Idle"):
        return f"not at rest ({native or 'no Claude session'})"
    if _has_pill(lines, PARKED_KEY):
        return "parked"
    return None


def rest_pending(reason: str | None) -> bool:
    return reason is not None and (reason in ("mid-turn", "awaiting permission") or reason.startswith("not at rest"))


def rest_skip_reason(ref: str) -> str | None:
    return _idle_skip_reason(_status_lines(ref))


def nudge_if_idle(
    ref: str, message: str, *, dry: bool = False, tag: str = "", pref_key: str | None = None,
    skips: dict[str, str] | None = None,
) -> bool:
    actor = tag or "cockpit"

    def skip(reason: str, *, log: bool = True) -> bool:
        if skips is not None:
            skips[ref] = reason
        if log:
            action_log.record("skip", actor=actor, ref=ref, detail=reason)
        return False

    if pref_key is not None:
        from . import nudges

        if not nudges.should_nudge(pref_key):
            return skip("muted or snoozed", log=not dry)
    lines = _status_lines(ref)
    reason = _idle_skip_reason(lines)
    if reason is not None:
        return skip(reason, log=not dry)
    if _native_claude_state(lines) == "Idle" and not _has_pill(lines, "idle") and not dry:
        _set_status(ref, "idle", "idle", GREY)
    message = one_line(message)
    if dry:
        print(f"  [dry] nudge {tag} → {ref}: {message[:70]}", flush=True)
        return False
    try:
        cmux("send", "--workspace", ref, message, check=True)
        cmux("send-key", "--workspace", ref, "enter", check=True)
    except (RuntimeError, FileNotFoundError) as e:
        print(f"  warn: {tool.resolve_tool()} send failed for {ref}: {e}", flush=True)
        return skip("send failed")
    action_log.record("send", actor=actor, ref=ref, detail=message[:200])
    if pref_key is not None:
        from . import nudges

        nudges.record_nudge(pref_key)
    return True


def refs_at(cwds: Mapping[str, Path], paths: Iterable[Path], *, exclude: str | None = None) -> list[str]:
    targets = {p.resolve() for p in paths}
    return sorted(ref for ref, cwd in cwds.items() if cwd.resolve() in targets and ref != exclude)


def skip_summary(skips: dict[str, str]) -> list[tuple[str, list[str]]]:
    groups: dict[str, list[str]] = {}
    for ref, reason in skips.items():
        groups.setdefault(reason, []).append(ref)
    return sorted(((r, sorted(refs)) for r, refs in groups.items()), key=lambda kv: (-len(kv[1]), kv[0]))


def workspace_names() -> dict[str, str]:
    try:
        out = cmux("list-workspaces", check=True)
    except (RuntimeError, FileNotFoundError) as e:
        raise CmuxUnavailable(f"list-workspaces failed: {e}") from e
    names: dict[str, str] = {}
    for line in out.splitlines():
        if m := re.search(_WS_REF + r"\s+(.+)", line):
            names[m.group(1)] = re.sub(r"(?:\s+\[[^\]]*\])+\s*$", "", m.group(2)).strip()
    return names


def workspace_cwds(*, include_self: bool = False) -> dict[str, Path]:
    if tool.is_limux():
        cwd_key, label = "cwd", "limux --json list-workspaces"
        if shutil.which("limux") is None:
            raise CmuxUnavailable(f"{label}: limux not found on PATH")
        try:
            out = run(["limux", "--json", "list-workspaces"], check=True)
        except RuntimeError as e:
            raise CmuxUnavailable(f"{label} failed: {e}") from e
    else:
        cwd_key, label = "current_directory", "rpc workspace.list"
        try:
            out = cmux("rpc", "workspace.list", "{}", check=True)
        except (RuntimeError, FileNotFoundError) as e:
            raise CmuxUnavailable(f"{label} failed: {e}") from e
    try:
        data = json.loads(out)
    except json.JSONDecodeError as e:
        raise CmuxUnavailable(f"{label} returned non-JSON: {e}") from e
    self_id = None if include_self else os.environ.get("CMUX_WORKSPACE_ID")
    return {
        ws["ref"]: Path(ws[cwd_key])
        for ws in data.get("workspaces", [])
        if not (self_id and ws.get("id") == self_id) and ws.get("ref") and ws.get(cwd_key)
    }


@dataclass(frozen=True)
class Answer:
    body: str
    created_at: str
    is_read: bool


def answers_by_cwd(notifications: Iterable[Mapping], workspaces: Iterable[Mapping]) -> dict[Path, Answer]:
    self_id = os.environ.get("CMUX_WORKSPACE_ID")
    cwd_by_id = {
        ws["id"]: Path(ws["current_directory"])
        for ws in workspaces
        if ws.get("id") and ws.get("current_directory") and ws.get("id") != self_id
    }
    out: dict[Path, Answer] = {}
    for n in notifications:
        cwd = cwd_by_id.get(n.get("workspace_id"))
        if cwd is None or not str(n.get("subtitle", "")).startswith("Completed"):
            continue
        answer = Answer(str(n.get("body", "")), str(n.get("created_at", "")), bool(n.get("is_read")))
        if cwd not in out or answer.created_at > out[cwd].created_at:
            out[cwd] = answer
    return out


def latest_answers() -> dict[Path, Answer] | None:
    if not tool.is_cmux():
        return None
    try:
        notifications = _json("list-notifications", "--json")
        workspaces = _json("rpc", "workspace.list", "{}")
    except (RuntimeError, FileNotFoundError, json.JSONDecodeError):
        return None
    if not isinstance(notifications, list):
        return None
    return answers_by_cwd(notifications, workspaces.get("workspaces", []))


def parse_ports(raw: object) -> list[int]:
    if not isinstance(raw, list):
        return []
    found: set[int] = set()
    for item in raw:
        if isinstance(item, dict):
            item = item.get("port")
        if isinstance(item, int | str) and not isinstance(item, bool):
            try:
                found.add(int(item))
            except ValueError:
                continue
    return sorted(p for p in found if 0 < p < 65536)


def workspace_ports() -> dict[str, list[int]]:
    if tool.is_limux():
        return {}
    try:
        data = _json("rpc", "workspace.list", "{}")
    except (RuntimeError, FileNotFoundError, json.JSONDecodeError) as e:
        raise CmuxUnavailable(f"rpc workspace.list (ports) failed: {e}") from e
    return {ws["ref"]: parse_ports(ws.get("listening_ports")) for ws in data.get("workspaces", []) if ws.get("ref")}


def workspace_state() -> tuple[dict[str, str], dict[str, Path]]:
    with ThreadPoolExecutor(max_workers=2) as ex:
        names_fut, cwds_fut = ex.submit(workspace_names), ex.submit(workspace_cwds)
        return names_fut.result(), cwds_fut.result()


def workspace_is_idle(ref: str) -> bool:
    return _has_pill(_status_lines(ref), "idle")


_PENDING_SCREEN_MARKERS = (
    "enter to select", "esc to cancel", "to navigate", "do you want to proceed",
    "would you like to proceed", "requests your input", "enter to submit",
)
_IDLE_SCREEN_MARKER = "-- INSERT --"


def _screen_signals_idle(ref: str, cwd: Path | None = None, *, lines: int = 12) -> bool:
    """Idle only when the transcript says no turn is running AND the screen shows a bare composer."""
    if not tool.is_cmux() or cwd is None or transcript.turn_in_flight(cwd) is not False:
        return False
    screen = cmux("read-screen", "--workspace", ref, "--lines", str(lines), check=False)
    if not screen or any(m in screen.casefold() for m in _PENDING_SCREEN_MARKERS):
        return False
    return _IDLE_SCREEN_MARKER in screen and any(line.rstrip() == "❯" for line in screen.splitlines())


def _pooled(fn, refs):
    with ThreadPoolExecutor(max_workers=min(8, len(refs))) as pool:
        return list(pool.map(fn, refs))


def reassert_idle_pills(cwds: Mapping[str, Path]) -> list[str]:
    if not cwds:
        return []

    def _one(ref: str) -> str | None:
        lines = _status_lines(ref)
        if _has_pill(lines, "idle") or _has_pill(lines, BLOCKED_KEY):
            return None
        native = _native_claude_state(lines)
        if native != "Idle" and not (native is None and _screen_signals_idle(ref, cwds[ref])):
            return None
        _set_status(ref, "idle", "idle", GREY)
        return ref

    return [r for r in _pooled(_one, list(cwds)) if r]


def blocked_reasons(cwds: Mapping[str, Path]) -> dict[str, str]:
    if not cwds:
        return {}
    refs = list(cwds)
    values = _pooled(lambda ref: _pill_value(_status_lines(ref), BLOCKED_KEY), refs)
    return {ref: v for ref, v in zip(refs, values) if v}


def find_cockpit_workspaces(
    prs: list[PR], wts: list[Worktree], *, names: dict[str, str] | None = None,
    cwds: dict[str, Path] | None = None,
) -> dict[str, tuple[PR, Worktree]]:
    wt_by_path = {wt.path.resolve(): wt for wt in wts}
    wt_by_name = {wt.workspace_name: wt for wt in wts}
    pr_by_branch = {pr.branch: pr for pr in prs}
    if cwds is None:
        cwds = workspace_cwds()
    if names is None:
        names = workspace_names()
    out: dict[str, tuple[PR, Worktree]] = {}
    for ref in set(cwds) | set(names):
        wt = wt_by_path.get(cwds[ref].resolve()) if ref in cwds else None
        if wt is None:
            wt = wt_by_name.get(names.get(ref, ""))
        if wt is not None and (pr := pr_by_branch.get(wt.branch)) is not None:
            out[ref] = (pr, wt)
    return out


def _pr_pill(p: dict) -> tuple[str, str, str]:
    icon, color = PR_STATUS_STYLE.get(p["status"], ("🔀", GREY))
    ci = str(p.get("ci") or "")
    color = RED if ci.startswith("failed") else _CI_PILL_COLOR.get(ci, color)
    label = f"{icon} PR #{p['number']} {p['status']}"
    glyph = ci_glyph(ci)
    return (PR_KEY, f"{label} {glyph}" if glyph else label, color)


# Pill kinds absent here, or mapped to None, render nothing in cmux.
_CMUX_RENDERERS = {
    "muted": lambda _p: (MUTED_KEY, f"{MUTED_ICON} muted", YELLOW),
    "rebase": lambda _p: ("rebase", "🔄 rebasing", ORANGE),
    "merge": lambda _p: ("merge", "🔀 merging", ORANGE),
    "wip": lambda p: ("wip", f"✏️ {p['count']} dirty", ORANGE),
    "unaddressed": lambda p: ("comments", f"💬 {p['count']} unaddressed", RED),
    "changes_requested": lambda _p: ("comments", "💬 changes requested", RED),
    "conflict": lambda _p: ("merge", "⚠️ conflict", ORANGE),
    "approved": lambda _p: ("approved", "✅ approved", GREEN),
    "pr": _pr_pill,
}


def status_pills(
    pr: PR, wt: Worktree | None = None, self_user: str | None = None, pref: NudgePref | None = None
) -> list[tuple[str, str, str]]:
    out: list[tuple[str, str, str]] = []
    if self_user and pr.author and pr.author != self_user:
        out.append((OWNER_KEY, f"{OWNER_ICON} @{pr.author}", BLUE))
    for p in decide_pills(pr, wt, pref):
        renderer = _CMUX_RENDERERS.get(p["kind"])
        if renderer is not None:
            out.append(renderer(p))
    return out


_PR_PILL_CLEAR_KEYS = [*ACTIONABLE_KEYS, COCKPIT_KEY, OWNER_KEY, PR_KEY]


def clear_pr_pills(ref: str) -> None:
    with ThreadPoolExecutor(max_workers=len(_PR_PILL_CLEAR_KEYS)) as ex:
        for f in [ex.submit(_clear_status, ref, k) for k in _PR_PILL_CLEAR_KEYS]:
            f.result()


def apply_pills(
    ref: str, pr: PR, wt: Worktree | None = None, self_user: str | None = None, pref: NudgePref | None = None
) -> frozenset[tuple[str, str, str]]:
    desired = tuple(status_pills(pr, wt, self_user, pref))
    clear_pr_pills(ref)
    for key, value, color in reversed(desired):
        _set_status(ref, key, value, color)
    return frozenset(desired)


def select_workspace(ref: str, *, check: bool = False) -> str:
    return cmux("select-workspace", "--workspace", ref, check=check)


_SELF_CLOSE_TTL_SECONDS = 120.0
_FORCE_CLOSE_TIMEOUT_SECONDS = 5.0
_FORCE_CLOSE_POLL_SECONDS = 0.25
_self_closed: dict[str, float] = {}
_self_closed_lock = threading.Lock()


def _note_self_close(short_or_ref: str) -> None:
    """Remember workspaces cockpit closes itself so the close event is not read as the user's X click."""
    if not tool.is_cmux():
        return
    try:
        data = _json("rpc", "workspace.list", "{}")
    except (RuntimeError, FileNotFoundError, json.JSONDecodeError):
        return
    deadline = time.monotonic() + _SELF_CLOSE_TTL_SECONDS
    with _self_closed_lock:
        for ws in data.get("workspaces", []):
            keys = (ws.get("ref"), ws.get("id"), ws.get("custom_title"), ws.get("title"))
            if short_or_ref in keys and ws.get("id"):
                _self_closed[str(ws["id"])] = deadline


def was_self_closed(workspace_id: str) -> bool:
    now = time.monotonic()
    with _self_closed_lock:
        for wsid, deadline in list(_self_closed.items()):
            if deadline <= now:
                del _self_closed[wsid]
        return _self_closed.pop(workspace_id, None) is not None


def _workspace_listed(short_or_ref: str) -> bool:
    return short_or_ref in cmux("list-workspaces", check=False).split()


def cmux_close_workspace_best_effort(short_or_ref: str) -> bool:
    _note_self_close(short_or_ref)
    cmux("close-workspace", "--workspace", short_or_ref, check=False)
    if not _workspace_listed(short_or_ref):
        return True
    cmux("close-workspace", "--workspace", short_or_ref, "--force", check=False)
    deadline = time.monotonic() + _FORCE_CLOSE_TIMEOUT_SECONDS
    while _workspace_listed(short_or_ref):
        if time.monotonic() >= deadline:
            return False
        time.sleep(_FORCE_CLOSE_POLL_SECONDS)
    return True


def spawn_pr_workspace(
    pr: PR, wt: Worktree, *, self_user: str | None = None, pref: NudgePref | None = None, dry: bool = False,
    strip_env: Iterable[str], deny: Iterable[str],
) -> str | None:
    if dry:
        print(f"  [dry] spawn {wt.short}  #{pr.number}  cwd={wt.path}", flush=True)
        for key, value, _ in status_pills(pr, wt, self_user, pref):
            print(f"  [dry]   pill {key}={value}", flush=True)
        return None
    resume = transcript.has_conversation(wt.path)
    initial, followup = (None, None) if resume else split_prompt_prefix(build_pr_prompt(pr))
    ref = spawn_workspace(
        wt.workspace_name, wt.path,
        claude_command(initial, strip_env=strip_env, deny=deny, review=not pr.mine, resume=resume),
    )
    if ref is None:
        print(f"  warn: could not resolve new workspace ref for {wt.short}", file=sys.stderr, flush=True)
        return None
    if followup:
        deliver_followup(ref, followup, cwd=wt.path)
    apply_pills(ref, pr, wt, self_user, pref)
    print(
        f"  {verb('resumed' if resume else 'spawned')} {bold(wt.short)} ({ref})  #{pr.number}  "
        f"[{issue_color(pr.display_issue)(pr.display_issue)}]",
        flush=True,
    )
    return ref


def spawn_orphan_workspace(
    wt: Worktree, *, dry: bool = False, strip_env: Iterable[str], deny: Iterable[str], review: bool
) -> str | None:
    if dry:
        print(f"  [dry] orphan spawn {wt.short}  cwd={wt.path}", flush=True)
        return None
    resume = transcript.has_conversation(wt.path)
    initial, followup = (None, None) if resume else split_prompt_prefix(build_orphan_prompt(wt))
    ref = spawn_workspace(
        wt.workspace_name, wt.path,
        claude_command(initial, strip_env=strip_env, deny=deny, resume=resume, review=review),
    )
    if ref is None:
        print(f"  warn: could not resolve orphan workspace ref for {wt.short}", file=sys.stderr, flush=True)
        return None
    if followup:
        deliver_followup(ref, followup, cwd=wt.path)
    _set_status(ref, ORPHAN_KEY, ORPHAN_ICON, ORANGE)
    apply_wip_pill(ref, wt.dirty_count)
    print(
        f"  {verb('resumed' if resume else 'spawned')} {bold(wt.short)} ({ref})  "
        f"{dim(f'orphan branch={wt.branch}')}",
        flush=True,
    )
    return ref


def close_gone_cwd_workspaces(*, dry: bool = False) -> list[str]:
    closed: list[str] = []
    names, cwds = workspace_state()
    for ref, cwd in cwds.items():
        if cwd.exists():
            continue
        ws_name = names.get(ref, ref)
        action = "[dry] autoclose" if dry else "autoclose"
        print(f"  {verb(action)} {dim(f'closing workspace {ws_name} ({ref}) — cwd missing: {cwd}')}", flush=True)
        if dry:
            continue
        if cmux_close_workspace_best_effort(ref):
            closed.append(ref)
        else:
            print(f"  warn: could not close workspace {ws_name} ({ref})", file=sys.stderr, flush=True)
    return closed
