from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid as uuid_mod
from collections.abc import Callable, Iterable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from pathlib import Path

from . import action_log, config, deliver, nudges, run, tool, transcript
from .colors import CMUX_COLOR_ANSI, CMUX_TO_CLAUDE_COLOR, bold, dim
from .constants import MAIN_BRANCHES
from .gh import PR
from .git import Worktree
from .issue_color import issue_color
from .log_format import verb
from .nudges import NudgePref
from .pills import ci_glyph, decide_pills
from .prompts import (
    build_orphan_prompt,
    build_pr_prompt,
    claude_command,
    split_prompt_prefix,
)

GREEN = "#16a34a"
RED = "#eb445a"
ORANGE = "#ff9500"
BLUE = "#3b82f6"
GREY = "#6b7280"
YELLOW = "#facc15"
PURPLE = "#8957e5"

# Names only, though cmux also takes #RRGGBB: cmux maps each name per theme.
WORKSPACE_COLORS = frozenset(CMUX_COLOR_ANSI)

# Legacy pill key; apply_pills clears it every cycle.
COCKPIT_KEY = "cockpit_pr"
PARKED_KEY, PARKED_ICON = "parked", "💤"
# Set by the PermissionRequest hook: the one positive "a dialog is up" signal.
BLOCKED_KEY = "blocked"
LOOP_KEY, LOOP_ICON = "loop", "🔁"
ORPHAN_KEY, ORPHAN_ICON = "worktree", "🛠️"
WIP_KEY, WIP_ICON = "wip", "✏️"
STALE_KEY, STALE_ICON = "stale", "↻"
LOCK_KEY, LOCK_ICON = "lock", "🔒"
# Passive pills (devdone, pr) stay out of ACTIONABLE_KEYS: never a `send`.
DEVDONE_KEY, DEVDONE_ICON = "devdone", "🤝"
MUTED_KEY, MUTED_ICON = "muted", "🔇"
PR_KEY = "pr"
OWNER_KEY, OWNER_ICON = "owner", "👥"

PR_STATUS_STYLE = {
    "draft": ("⚪", GREY),
    "open": ("🟢", GREEN),
    "merged": ("🟣", PURPLE),
    "closed": ("🔴", RED),
}
# `failed` is prefix-matched (it carries a `:phase` suffix), so it isn't here.
_CI_PILL_COLOR = {"pending": ORANGE, "unknown": RED}

ACTIONABLE_KEYS = (
    "ci",
    "comments",
    "merge",
    "draft",
    "approved",
    "rebase",
    "wip",
    LOCK_KEY,
    MUTED_KEY,
)

# Verbs the limux fork lacks; they no-op there instead of erroring.
# `tree`, `move-surface` and `close-surface` only serve the `diff` viewer, which limux can't open.
_CMUX_ONLY_VERBS = frozenset(
    {
        "set-status",
        "clear-status",
        "workspace-action",
        "workspace-group",
        "reorder-workspace",
        "diff",
        "tree",
        "move-surface",
        "close-surface",
    }
)


class CmuxUnavailable(RuntimeError):
    pass


def _pill_value(lines: list[str], key: str) -> str | None:
    for line in lines:
        s = line.strip()
        if not s.startswith(key + "="):
            continue
        rest = s[len(key) + 1 :]
        for sep in (" icon=", " color="):
            idx = rest.find(sep)
            if idx != -1:
                rest = rest[:idx]
        return rest.strip() or None
    return None


def _has_pill(lines: list[str], *keys: str) -> bool:
    return any(line.lstrip().startswith(k + "=") for line in lines for k in keys)


def _native_claude_state(lines: list[str]) -> str | None:
    # Only `Idle` is an unambiguous at-rest value; `Needs input` also fires for mid-turn prompts.
    return _pill_value(lines, "claude_code")


def _set_status(ref: str, key: str, value: str, color: str) -> None:
    cmux("set-status", key, value, "--workspace", ref, "--color", color, check=False)


def _clear_status(ref: str, key: str) -> None:
    cmux("clear-status", key, "--workspace", ref, check=False)


def _apply_count_pill(
    ref: str, key: str, icon: str, count: int, *, color: str = ORANGE
) -> None:
    if count > 0:
        _set_status(ref, key, f"{icon} {count}", color)
    else:
        _clear_status(ref, key)


def set_workspace_color(ref: str, color: str) -> None:
    cmux(
        "workspace-action",
        "--action",
        "set-color",
        "--color",
        color,
        "--workspace",
        ref,
        check=False,
    )


STACK_GROUP_ICON = "square.stack"
REVIEW_GROUP_ICON = "eyeglasses"
SNOOZE_GROUP_ICON = "moon.zzz"
# Typed into a fresh fold anchor to give it a terminal; the only text a user clicking the header sees.
ANCHOR_KEEPALIVE_COMMAND = "echo 'cockpit fold anchor — safe to ignore'"


def fold_anchor_cwd() -> Path:
    """Every fold anchor's cwd, its provenance mark: no user opens a terminal here."""
    return config.COCKPIT_RUNTIME_DIR / "fold-anchor"


def is_cockpit_anchor(ref: str, cwds: Mapping[str, Path]) -> bool:
    """An unknown cwd is False, because closing a user's workspace is the worse error."""
    cwd = cwds.get(ref)
    return cwd is not None and cwd.resolve() == fold_anchor_cwd().resolve()


def _anchor_dir() -> Path | None:
    """None, with a warning, when it can't be created: an anchor spawned elsewhere fails `is_cockpit_anchor`."""
    d = fold_anchor_cwd()
    try:
        d.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        print(f"  warn: not creating a fold, {d} unusable: {e}", file=sys.stderr)
        return None
    return d


@dataclass(frozen=True)
class WorkspaceGroup:
    ref: str
    name: str
    anchor: str
    members: tuple[str, ...]
    icon: str = ""


def owned_refs(
    cwds: Mapping[str, Path], repo_path: Path, wts: Iterable[Worktree]
) -> list[str]:
    """Refs whose cwd is, or sits under, the repo or one of its worktrees."""
    roots = {repo_path.resolve()} | {wt.path.resolve() for wt in wts}
    owned: list[str] = []
    for ref, cwd in cwds.items():
        resolved = cwd.resolve()
        if any(parent in roots for parent in (resolved, *resolved.parents)):
            owned.append(ref)
    return owned


def apply_color(refs: Iterable[str], color: str, pill_state: dict) -> None:
    for ref in refs:
        if pill_state.get(f"color:{ref}") != color:
            set_workspace_color(ref, color)
            pill_state[f"color:{ref}"] = color


def _group_from_json(blob: dict) -> WorkspaceGroup | None:
    ref = blob.get("ref")
    if not ref:
        return None
    return WorkspaceGroup(
        ref=ref,
        name=blob.get("name") or "",
        anchor=blob.get("anchor_workspace_ref") or "",
        members=tuple(blob.get("member_workspace_refs") or ()),
        icon=blob.get("icon_symbol") or "",
    )


def read_workspace_groups() -> list[WorkspaceGroup] | None:
    """None means the read failed, which a group-creating caller must tell from "no groups"."""
    out = cmux("workspace-group", "list", "--json", check=False)
    try:
        blobs = json.loads(out or "{}").get("groups") or []
    except (json.JSONDecodeError, AttributeError):
        return None
    return [g for g in (_group_from_json(b) for b in blobs) if g is not None]


def list_workspace_groups() -> list[WorkspaceGroup]:
    return read_workspace_groups() or []


def create_workspace_group(
    name: str, refs: list[str], *, icon: str = STACK_GROUP_ICON, collapsed: bool = False
) -> WorkspaceGroup | None:
    """A group is headed by a dedicated anchor workspace so no member's row is swallowed.

    One member is valid. `collapsed` applies at create time only.
    """
    anchor_dir = _anchor_dir()
    if not refs or anchor_dir is None:
        return None
    # cmux prepends each --from entry, so reverse to put the first ref on top.
    created = cmux(
        "workspace-group", "create", "--name", name, "--cwd", str(anchor_dir),
        "--from", ",".join(reversed(refs)), "--json", check=False,
    )  # fmt: skip
    try:
        group = _group_from_json(json.loads(created or "{}").get("group") or {})
    except (json.JSONDecodeError, AttributeError):
        return None
    if group is None:
        return None
    _set_group_icon(group.ref, icon)
    if collapsed:
        cmux("workspace-group", "collapse", group.ref, check=False)
    return _durable_anchor(group, name, refs)


def _durable_anchor(
    group: WorkspaceGroup, name: str, refs: list[str]
) -> WorkspaceGroup:
    """Swap the command-less anchor `create` spawns (it dies, churning the fold) for one with a shell.

    Fails open: on spawn failure the original group is returned.
    """
    anchor_dir = _anchor_dir()
    anchor = (
        None
        if anchor_dir is None
        else spawn_workspace(name, anchor_dir, ANCHOR_KEEPALIVE_COMMAND)
    )
    if anchor is None:
        return group
    cmux(
        "workspace-group",
        "add",
        "--group",
        group.ref,
        "--workspace",
        anchor,
        check=False,
    )
    cmux(
        "workspace-group",
        "set-anchor",
        "--group",
        group.ref,
        "--workspace",
        anchor,
        check=False,
    )
    if group.anchor in refs:
        cmux(
            "workspace-group",
            "add",
            "--group",
            group.ref,
            "--workspace",
            group.anchor,
            check=False,
        )
    else:
        # Via the funnel so the close is recorded as self-inflicted, not a user ✕.
        cmux_close_workspace_best_effort(group.anchor)
    return replace(group, anchor=anchor)


def _set_group_icon(group_ref: str, icon: str) -> None:
    cmux("workspace-group", "set-icon", group_ref, "--symbol", icon, check=False)


def add_to_workspace_group(group_ref: str, ref: str) -> None:
    cmux(
        "workspace-group", "add", "--group", group_ref, "--workspace", ref, check=False
    )


def remove_from_workspace_group(ref: str) -> None:
    cmux("workspace-group", "remove", "--workspace", ref, check=False)


def rename_workspace_group(group_ref: str, name: str) -> None:
    cmux("workspace-group", "rename", group_ref, "--name", name, check=False)


def rename_group_anchor(anchor: str, name: str) -> None:
    if anchor:
        cmux("rename-workspace", "--workspace", anchor, name, check=False)


def move_workspace_group_to_end(group_ref: str) -> None:
    # --to-index clamps, so 9999 means "last".
    cmux("workspace-group", "move", group_ref, "--to-index", "9999", check=False)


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
    for ref in rows[head_index + 1 :]:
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
            cmux("workspace-group", "move", ref, "--before", before, check=False)
        else:
            cmux(
                "reorder-workspace", "--workspace", ref, "--before", before, check=False
            )


def ungroup_workspaces(group_ref: str) -> None:
    cmux("workspace-group", "ungroup", group_ref, check=False)


def _resolve_binary(verb: str) -> str | None:
    backend = tool.resolve_tool()
    if backend == "none" or (verb in _CMUX_ONLY_VERBS and backend != "cmux"):
        return None
    return backend if shutil.which(backend) else None


def require_workspace_binary() -> None:
    backend = tool.resolve_tool()
    if backend != "none" and shutil.which(backend):
        return
    msg = (
        "cockpit: tool=none in config — workspace commands disabled"
        if backend == "none"
        else (
            f"cockpit: '{backend}' not found on PATH — install cmux "
            "(https://github.com/manaflow-ai/cmux) or limux "
            "(https://github.com/am-will/limux)"
        )
    )
    print(msg, file=sys.stderr)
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


def render_diff(
    patch: str | None = None,
    *,
    cwd: str | os.PathLike,
    title: str,
    source: str | None = None,
    base: str | None = None,
    timeout: float = 30.0,
) -> str:
    """Returns "" on success, else an error. Runs only inside the target workspace, so no --workspace/--surface."""
    if (patch is None) == (source is None):
        raise ValueError("render_diff needs exactly one of patch= or source=")
    if _resolve_binary("diff") is None:
        return f"diff viewer requires cmux (current tool: {tool.resolve_tool()})"
    # Literal "cmux": the surface test reads verbs from the AST.
    cmd = ["cmux", "diff"]
    cmd += ["--source", source] if source else ["-"]
    # --cwd and subprocess cwd both: comments are filed per repo root and cmux's source of it is undocumented.
    cmd += ["--title", title, "--layout", "unified", "--cwd", str(cwd)]
    cmd += ["--focus", "true"]
    if base:
        cmd += ["--base", base]
    try:
        proc = subprocess.run(
            cmd,
            input=patch or None,
            capture_output=True,
            text=True,
            timeout=timeout,
            cwd=str(cwd),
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


# Diff viewers are plain browser surfaces; the URL scheme is the only reliable tell.
DIFF_VIEWER_URL_PREFIX = "cmux-diff-viewer://"
_DIFF_SURFACE_RE = re.compile(r"\bsurface=(\S+)")


def _surface_tree() -> dict:
    try:
        tree = json.loads(cmux("tree", "--json", "--id-format", "both", check=False))
    except ValueError:
        return {}
    return tree if isinstance(tree, dict) else {}


def _move_diff_to_caller_pane(diff_stdout: str) -> None:
    """Cosmetic: any failure leaves the split standing."""
    found = _DIFF_SURFACE_RE.search(diff_stdout)
    if not found:
        return
    pane = (_surface_tree().get("caller") or {}).get("pane_id")
    if not pane:
        return
    cmux(
        "move-surface",
        "--surface",
        found.group(1),
        "--pane",
        pane,
        "--focus",
        "true",
        check=False,
    )


def diff_viewer_surfaces(tree: dict, workspace_id: str) -> list[str]:
    out = []
    for window in tree.get("windows") or []:
        for workspace in window.get("workspaces") or []:
            if workspace.get("id") != workspace_id:
                continue
            for pane in workspace.get("panes") or []:
                for surface in pane.get("surfaces") or []:
                    if (surface.get("url") or "").startswith(
                        DIFF_VIEWER_URL_PREFIX
                    ) and surface.get("id"):
                        out.append(surface["id"])
    return out


def close_diff_viewers() -> int:
    tree = _surface_tree()
    workspace = (tree.get("caller") or {}).get("workspace_id")
    if not workspace:
        return 0
    # Closed by UUID: refs renumber as surfaces close.
    surfaces = diff_viewer_surfaces(tree, workspace)
    for surface in surfaces:
        cmux("close-surface", "--surface", surface, check=False)
    return len(surfaces)


def apply_wip_pill(ref: str, dirty_count: int) -> None:
    _apply_count_pill(ref, WIP_KEY, WIP_ICON, dirty_count)


def apply_lock_pill(ref: str, locked: bool) -> None:
    """Set or clear the `git worktree lock` pill on `ref`."""
    if locked:
        _set_status(ref, LOCK_KEY, f"{LOCK_ICON} locked", GREY)
    else:
        _clear_status(ref, LOCK_KEY)


def apply_stale_pill(ref: str, behind_base: int) -> None:
    _apply_count_pill(ref, STALE_KEY, STALE_ICON, behind_base)


def apply_devdone_pill(ref: str, ticket: str | None) -> None:
    if ticket:
        _set_status(ref, DEVDONE_KEY, f"{DEVDONE_ICON} {ticket}", GREEN)
    else:
        _clear_status(ref, DEVDONE_KEY)


def list_workspaces() -> list[str]:
    out = cmux("list-workspaces", check=False)
    return [
        m.group(1)
        for line in out.splitlines()
        if (m := re.search(r"(workspace:[\w-]+)", line))
    ]


def wait_for_new_workspace_ref(
    existing: set[str], *, attempts: int = 20, delay: float = 0.15
) -> str | None:
    # `cmux new-workspace` does not echo the new ref, so poll for it.
    for _ in range(attempts):
        time.sleep(delay)
        diff = set(list_workspaces()) - existing
        if diff:
            return sorted(diff)[0]
    return None


def spawn_workspace(name: str, cwd: Path, command: str) -> str | None:
    if tool.is_limux():
        # limux's new-workspace has no --name/--focus; parse the ref and rename.
        out = cmux(
            "new-workspace", "--cwd", str(cwd), "--command", command, check=False
        )
        m = re.search(r"(workspace:[\w-]+)", out)
        if m is None:
            return None
        cmux("rename-workspace", "--workspace", m.group(1), name, check=False)
        return m.group(1)

    before = set(list_workspaces())
    cmux(
        "new-workspace",
        "--name",
        name,
        "--cwd",
        str(cwd),
        "--command",
        command,
        "--focus",
        "false",
    )
    return wait_for_new_workspace_ref(before)


def workspace_uuid(ref: str) -> str | None:
    """The cmux UUID of workspace `ref` (a `workspace:N` ref or the UUID), or None.

    On limux the UUID is the `workspace:<uuid>` ref's own suffix. None on `tool: none` or an unanswered listing.
    """
    if tool.is_limux():
        return ref.removeprefix("workspace:") or None
    if not tool.is_cmux():
        return None
    try:
        data = json.loads(cmux("rpc", "workspace.list", "{}", check=True))
    except (RuntimeError, FileNotFoundError, json.JSONDecodeError):
        return None
    workspaces = data.get("workspaces", []) if isinstance(data, dict) else []
    for ws in workspaces:  # first match wins
        uuid = ws.get("id")
        if isinstance(uuid, str) and ref in (uuid, ws.get("ref")):
            return uuid
    return None


def _mod_queue() -> bool:
    # Read per send: `setup` or `teardown` may change it under a running daemon.
    from .config import mod_installed

    return mod_installed()


MOD_REQUIRED_MSG = (
    "the cockpit mod is not installed: run `cockpit setup` to install it "
    "(a spawn's prompt is delivered through the mod)"
)


def mod_missing_for_spawn() -> bool:
    """True on cmux or limux without the mod entry. A spawn there would type
    its body into a cold composer, and `cmux send` exits 0 when it drops the
    text, so every spawn path refuses before it creates anything."""
    return (tool.is_cmux() or tool.is_limux()) and not _mod_queue()


def queue_delivery(
    ref: str,
    text: str,
    *,
    tag: str,
    ttl: float,
    on_delivered: Callable[[], None] | None = None,
    uuid: str | None = None,
    wait_idle: bool = False,
) -> bool:
    """Queue `text` for the cockpit mod in `ref`'s session; True when queued.
    Without a `uuid` (a limux spawn's key) and without the mod, nothing reads the entry, so it is refused."""
    if uuid is None and not _mod_queue():
        print(f"  warn: cockpit mod not installed; not queued for {ref}", flush=True)
        return False
    uuid = uuid or workspace_uuid(ref)
    if uuid is None:
        print(f"  warn: no workspace id for {ref}; delivery not queued", flush=True)
        return False
    actor = tag or "cockpit"
    if (
        deliver.enqueue(
            uuid,
            text,
            tag=actor,
            ttl=ttl,
            on_delivered=on_delivered,
            wait_idle=wait_idle,
        )
        is None
    ):
        return False
    action_log.record("queue", actor=actor, ref=ref, detail=text[:200])
    return True


def _route(
    ref: str,
    deliver_id: str | None = None,
    *,
    limux: bool = False,
) -> str | None:
    """The one queued vs typed decision: the queue key, or None to type.

    A `deliver_id` (a limux spawn's `DELIVER_ID_ENV` key) queues as given. Else
    only with the mod installed: cmux keys on the workspace UUID, and `""`
    means queued but the lookup failed, so the send fails rather than types.
    limux queues (under the ref's own UUID) only when the caller passes
    `limux`; nudges, asks and broadcast leave it typed."""
    if deliver_id:
        return deliver_id
    if not _mod_queue():
        return None
    if tool.is_cmux():
        return workspace_uuid(ref) or ""
    if limux and tool.is_limux():
        return workspace_uuid(ref)
    return None


def _transport_send(
    ref: str,
    text: str,
    route: str | None,
    *,
    tag: str,
    ttl: float,
    on_delivered: Callable[[], None] | None = None,
    wait_idle: bool = False,
) -> bool:
    """Send down the `_route` verdict. `on_delivered` is the caller's to run on
    the typed path, where there is no mod to confirm it."""
    if route is None:
        return _typed_send(ref, text)
    return queue_delivery(
        ref,
        text,
        tag=tag,
        ttl=ttl,
        on_delivered=on_delivered,
        uuid=route,
        wait_idle=wait_idle,
    )


def _typed_send(ref: str, text: str) -> bool:
    try:
        cmux("send", "--workspace", ref, one_line(text), check=True)
        cmux("send-key", "--workspace", ref, "enter", check=True)
    except (RuntimeError, FileNotFoundError) as e:
        print(f"  warn: {tool.resolve_tool()} send failed for {ref}: {e}", flush=True)
        return False
    return True


def deliver_followup(
    ref: str, text: str, *, tag: str = "followup", deliver_id: str | None = None
) -> bool:
    """Hand `text` to an already-spawned workspace's claude as its own submission.

    Not idle-gated: the caller delivers a prompt the user just asked for, and
    the mod submits it once the session is idle. Queued whole, newlines kept,
    on cmux, on limux with the mod installed, or under a limux spawn's
    `deliver_id`; otherwise typed as one line (`tool: none`, where it is a
    no-op; spawns refuse without the mod before they get here).
    """
    return _transport_send(
        ref,
        text,
        _route(ref, deliver_id, limux=True),
        tag=tag,
        ttl=deliver.ASK_TTL,
    )


# The mod keys its queue on CMUX_WORKSPACE_ID, which limux may not set; a limux spawn names its own.
DELIVER_ID_ENV = "COCKPIT_DELIVER_ID"


@dataclass(frozen=True)
class Launch:
    initial: str | None
    queued: list[str]
    deliver_id: str | None = None

    @property
    def env(self) -> dict[str, str]:
        return {DELIVER_ID_ENV: self.deliver_id} if self.deliver_id else {}


def split_for_launch(prompt: str | None, *, resume: bool = False) -> Launch:
    """Plan a new session. Where a mod queue exists nothing rides the launch: a prefix turn
    would hold the queued `/color` behind it, and a turn past `ASK_TTL` expires the body.
    A limux spawn queues under a fresh `deliver_id` its launch exports; `tool: none` keeps
    the launch argument. A resume queues nothing. The caller has checked `mod_missing_for_spawn`."""
    initial, followup = (None, None) if resume else split_prompt_prefix(prompt)
    queued = [t for t in (initial, followup) if t]
    if tool.is_cmux():
        return Launch(None, queued)
    if tool.is_limux():
        return Launch(None, queued, str(uuid_mod.uuid4()))
    return Launch(initial, [followup] if followup else [])


def _only_surface(workspace_uuid: str) -> str | None:
    """The UUID of the workspace's one surface, or None on zero, several, or no answer."""
    try:
        data = json.loads(
            cmux(
                "rpc",
                "surface.list",
                json.dumps({"workspace_id": workspace_uuid}),
                check=True,
            )
        )
    except (RuntimeError, FileNotFoundError, json.JSONDecodeError):
        return None
    surfaces = data.get("surfaces") if isinstance(data, dict) else None
    if not isinstance(surfaces, list) or len(surfaces) != 1:
        return None
    sid = surfaces[0].get("id") if isinstance(surfaces[0], dict) else None
    return sid if isinstance(sid, str) else None


def launch_deliver_id(ref: str, launch: Launch) -> str | None:
    """The queue key for a new session's `launch.queued`. A cmux spawn has no
    key of its own, and `workspace.list` may not list the just-created ref yet,
    so retry the lookup briefly (about 2s) before the caller gives up.

    The key is `<workspace-uuid>/<surface-uuid>` while the new workspace has one
    surface, so a second session split into that workspace cannot claim the
    seed; otherwise the bare workspace UUID."""
    if launch.deliver_id or not launch.queued or not (tool.is_cmux() and _mod_queue()):
        return launch.deliver_id
    for attempt in range(5):
        if attempt:
            time.sleep(0.5)
        if uuid := workspace_uuid(ref):
            surface = _only_surface(uuid)
            return f"{uuid}/{surface}" if surface else uuid
    return None


def set_session_color(
    ref: str, sidebar_color: str | None, *, deliver_id: str | None = None
) -> None:
    """Match the session's prompt bar to its sidebar tint with `/color`."""
    color = CMUX_TO_CLAUDE_COLOR.get(sidebar_color or "")
    queued = bool(color) and deliver_followup(
        ref, f"/color {color}", tag="color", deliver_id=deliver_id
    )
    if queued and deliver_id is None and not tool.is_cmux():
        # The first typed Enter can be eaten accepting the slash-command menu.
        cmux("send-key", "--workspace", ref, "enter", check=False)


def rename_workspace_if_needed(
    ref: str, expected_name: str, current_name: str, *, dry: bool = False
) -> bool:
    if not expected_name or current_name == expected_name:
        return False
    if not dry:
        cmux("rename-workspace", "--workspace", ref, expected_name, check=False)
    return True


def reconcile_workspace_names(
    names: dict[str, str],
    cwds: dict[str, Path],
    wts: list[Worktree],
    *,
    dry: bool = False,
) -> list[tuple[str, str, str]]:
    """Matches by cwd only. Main-branch and primary worktrees are exempt (their label is the trunk name)."""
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


def _idle_skip_reason(status_lines: list[str]) -> str | None:
    # Guard order matters: Running outranks the at-rest check, which outranks parked.
    native = _native_claude_state(status_lines)
    if native == "Running":
        return "mid-turn"
    if _has_pill(status_lines, BLOCKED_KEY):
        return "awaiting permission"
    if not (_has_pill(status_lines, "idle") or native == "Idle"):
        return f"not at rest ({native or 'no Claude session'})"
    if _has_pill(status_lines, PARKED_KEY):
        return "parked"
    return None


def rest_pending(reason: str | None) -> bool:
    return reason is not None and (
        reason in ("mid-turn", "awaiting permission")
        or reason.startswith("not at rest")
    )


FAN_OUT_MARKER = "[broadcast: do not relay this message] "


def fan_out_text(message: str) -> str:
    """`message` as a fan-out sends it: marked, unless it is a slash command.

    A receiver cannot tell typed text from a fan-out, so an unmarked "tell
    each to ..." gets relayed by every session to every other. A slash
    command stays verbatim: a prefix stops it running, a suffix becomes its
    arguments. Kept short so `nudge_if_idle`'s 70-char dry print still shows
    the message.
    """
    return message if message.lstrip().startswith("/") else FAN_OUT_MARKER + message


def one_line(text: str) -> str:
    # cmux send turns any newline spelling into Enter, which submits in a Claude composer.
    for esc in ("\\n", "\\r", "\\t"):
        text = text.replace(esc, " ")
    return " ".join(text.split())


def rest_skip_reason(ref: str) -> str | None:
    return _idle_skip_reason(
        cmux("list-status", "--workspace", ref, check=False).splitlines()
    )


def nudge_if_idle(
    ref: str,
    message: str,
    *,
    dry: bool = False,
    tag: str = "",
    pref_key: str | None = None,
    skips: dict[str, str] | None = None,
    ttl: float = deliver.NUDGE_TTL,
    on_delivered: Callable[[], None] | None = None,
) -> bool:
    """Queue (cmux) or type (limux) `message` for `ref` if it is at rest and unparked; returns whether it was sent.

    `skips` receives {ref: reason} on a gate skip. Under `dry` nothing is sent and False is returned.
    Native `Needs input` is not trusted as at-rest; native `Idle` without the `idle=` pill heals it.
    A ref still holding an undelivered entry skips as "delivery pending". On cmux `record_nudge` and
    `on_delivered` run once the mod takes the entry (an expired entry runs neither); on limux at once.
    """
    actor = tag or "cockpit"

    def skip(reason: str) -> bool:
        if skips is not None:
            skips[ref] = reason
        if not dry:
            action_log.record("skip", actor=actor, ref=ref, detail=reason)
        return False

    if pref_key is not None and not nudges.should_nudge(pref_key):
        return skip("muted or snoozed")
    status_lines = cmux("list-status", "--workspace", ref, check=False).splitlines()
    native = _native_claude_state(status_lines)
    reason = _idle_skip_reason(status_lines)
    if reason is not None:
        return skip(reason)
    if native == "Idle" and not _has_pill(status_lines, "idle") and not dry:
        _set_status(ref, "idle", "idle", GREY)
    route = _route(ref)
    queued = route is not None
    if route and deliver.pending(route):
        return skip("delivery pending")
    # The mod submits the text whole; a typed send must be one line.
    if not queued:
        message = one_line(message)
    if dry:
        print(f"  [dry] nudge {tag} → {ref}: {one_line(message)[:70]}", flush=True)
        return False

    def _delivered() -> None:
        if pref_key is not None:
            nudges.record_nudge(pref_key)
        if on_delivered is not None:
            on_delivered()

    if not _transport_send(
        ref, message, route, tag=actor, ttl=ttl, on_delivered=_delivered, wait_idle=True
    ):
        return skip("queue failed" if queued else "send failed")
    if not queued:
        action_log.record("send", actor=actor, ref=ref, detail=message[:200])
        _delivered()
    return True


def refs_at(
    cwds: Mapping[str, Path], paths: Iterable[Path], *, exclude: str | None = None
) -> list[str]:
    """Refs whose resolved cwd equals one of `paths` exactly (never by prefix), sorted."""
    targets = {p.resolve() for p in paths}
    return sorted(
        ref for ref, cwd in cwds.items() if cwd.resolve() in targets and ref != exclude
    )


def skip_summary(skips: dict[str, str]) -> list[tuple[str, list[str]]]:
    groups: dict[str, list[str]] = {}
    for ref, reason in skips.items():
        groups.setdefault(reason, []).append(ref)
    return sorted(
        ((r, sorted(refs)) for r, refs in groups.items()),
        key=lambda kv: (-len(kv[1]), kv[0]),
    )


def workspace_names() -> dict[str, str]:
    try:
        out = cmux("list-workspaces", check=True)
    except (RuntimeError, FileNotFoundError) as e:
        raise CmuxUnavailable(f"list-workspaces failed: {e}") from e
    names: dict[str, str] = {}
    for line in out.splitlines():
        # Names hold spaces (`[repo] label`) and are followed by bracketed flags like `[selected]`.
        m = re.search(r"(workspace:[\w-]+)\s+(.+)", line)
        if m:
            names[m.group(1)] = re.sub(
                r"(?:\s+\[[^\]]*\])+\s*$", "", m.group(2)
            ).strip()
    return names


def workspace_cwds(*, include_self: bool = False) -> dict[str, Path]:
    """Excludes the caller's own workspace (`tool.own_workspace_id`, `id` or `ref`) unless `include_self`."""
    if tool.is_limux():
        cwd_key = "cwd"
        label = "limux --json list-workspaces"
        # run() sys.exit(2)s on a missing binary, which nothing downstream catches.
        if shutil.which("limux") is None:
            raise CmuxUnavailable(f"{label}: limux not found on PATH")
        try:
            out = run(["limux", "--json", "list-workspaces"], check=True)
        except RuntimeError as e:
            raise CmuxUnavailable(f"{label} failed: {e}") from e
    else:
        cwd_key = "current_directory"
        label = "rpc workspace.list"
        try:
            out = cmux("rpc", "workspace.list", "{}", check=True)
        except (RuntimeError, FileNotFoundError) as e:
            raise CmuxUnavailable(f"{label} failed: {e}") from e

    try:
        data = json.loads(out)
    except json.JSONDecodeError as e:
        raise CmuxUnavailable(f"{label} returned non-JSON: {e}") from e
    # cmux's env id is the workspace UUID `id`; limux's may be the `ref`, so match either.
    self_id = None if include_self else tool.own_workspace_id()
    cwds: dict[str, Path] = {}
    for ws in data.get("workspaces", []):
        ref, cwd = ws.get("ref"), ws.get(cwd_key)
        if self_id and self_id in (ws.get("id"), ref):
            continue
        if ref and cwd:
            cwds[ref] = Path(cwd)
    return cwds


@dataclass(frozen=True)
class Answer:
    body: str
    created_at: str
    is_read: bool


def answers_by_cwd(
    notifications: Iterable[Mapping], workspaces: Iterable[Mapping]
) -> dict[Path, Answer]:
    """Newest `Completed` notification per cwd; `Waiting` is an idle ping, not an answer."""
    self_id = tool.own_workspace_id()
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
        answer = Answer(
            str(n.get("body", "")), str(n.get("created_at", "")), bool(n.get("is_read"))
        )
        if cwd not in out or answer.created_at > out[cwd].created_at:
            out[cwd] = answer
    return out


def latest_answers() -> dict[Path, Answer] | None:
    if not tool.is_cmux():
        return None
    try:
        notifications = json.loads(cmux("list-notifications", "--json", check=True))
        workspaces = json.loads(cmux("rpc", "workspace.list", "{}", check=True))
    except (RuntimeError, FileNotFoundError, json.JSONDecodeError):
        return None
    if not isinstance(notifications, list):
        return None
    return answers_by_cwd(notifications, workspaces.get("workspaces", []))


def parse_ports(raw: object) -> list[int]:
    # Element shape is undocumented: accept ints, numeric strings and {"port": N}.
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
        data = json.loads(cmux("rpc", "workspace.list", "{}", check=True))
    except (RuntimeError, FileNotFoundError, json.JSONDecodeError) as e:
        raise CmuxUnavailable(f"rpc workspace.list (ports) failed: {e}") from e
    return {
        ws["ref"]: parse_ports(ws.get("listening_ports"))
        for ws in data.get("workspaces", [])
        if ws.get("ref")
    }


def workspace_state() -> tuple[dict[str, str], dict[str, Path]]:
    with ThreadPoolExecutor(max_workers=2) as ex:
        names_fut = ex.submit(workspace_names)
        cwds_fut = ex.submit(workspace_cwds)
        return names_fut.result(), cwds_fut.result()


def workspace_is_idle(ref: str) -> bool:
    return _has_pill(
        cmux("list-status", "--workspace", ref, check=False).splitlines(), "idle"
    )


# Any of these (casefolded) on screen means a pending choice; extra markers can only refuse more.
_PENDING_SCREEN_MARKERS = (
    "enter to select",
    "esc to cancel",
    "to navigate",
    "do you want to proceed",
    "would you like to proceed",
    "requests your input",
    "enter to submit",
)
# Composer focus only, not rest: a running turn keeps it. Turn state comes from `transcript`.
_IDLE_SCREEN_MARKER = "-- INSERT --"


def _screen_signals_idle(ref: str, cwd: Path | None = None, *, lines: int = 12) -> bool:
    """Heuristic at-rest check for a ref with no native state; fails closed. Never gates a send."""
    if not tool.is_cmux():
        return False
    if cwd is None or transcript.turn_in_flight(cwd) is not False:
        return False
    screen = cmux("read-screen", "--workspace", ref, "--lines", str(lines), check=False)
    if not screen or any(m in screen.casefold() for m in _PENDING_SCREEN_MARKERS):
        return False
    if _IDLE_SCREEN_MARKER not in screen:
        return False
    return any(line.rstrip() == "❯" for line in screen.splitlines())


def reassert_idle_pills(cwds: Mapping[str, Path]) -> list[str]:
    """Write `idle=` for at-rest refs lacking it; returns refs healed. Only ever writes, never clears."""
    if not cwds:
        return []

    def _one(ref: str) -> str | None:
        lines = cmux("list-status", "--workspace", ref, check=False).splitlines()
        if _has_pill(lines, "idle", BLOCKED_KEY):
            return None
        native = _native_claude_state(lines)
        if native != "Idle" and not (
            native is None and _screen_signals_idle(ref, cwds[ref])
        ):
            return None
        _set_status(ref, "idle", "idle", GREY)
        return ref

    # One ~150ms list-status per workspace; parallel to keep the fast tick short.
    with ThreadPoolExecutor(max_workers=min(8, len(cwds))) as pool:
        return [r for r in pool.map(_one, cwds) if r]


def blocked_reasons(cwds: Mapping[str, Path]) -> dict[str, str]:
    if not cwds:
        return {}

    def _one(ref: str) -> tuple[str, str | None]:
        return ref, _pill_value(
            cmux("list-status", "--workspace", ref, check=False).splitlines(),
            BLOCKED_KEY,
        )

    # shortcut: a second list-status per ref beside reassert_idle_pills'; share one read if
    # the fast tick's cmux time starts to matter.
    with ThreadPoolExecutor(max_workers=min(8, len(cwds))) as pool:
        return {ref: v for ref, v in pool.map(_one, cwds) if v}


def find_cockpit_workspaces(
    prs: list[PR],
    wts: list[Worktree],
    *,
    names: dict[str, str] | None = None,
    cwds: dict[str, Path] | None = None,
) -> dict[str, tuple[PR, Worktree]]:
    """{ref: (PR, Worktree)}, matching by cwd first, then by workspace name."""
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
        if wt is None:
            continue
        pr = pr_by_branch.get(wt.branch)
        if pr is not None:
            out[ref] = (pr, wt)
    return out


def _pr_pill(p: dict) -> tuple[str, str, str]:
    icon, color = PR_STATUS_STYLE.get(p["status"], ("🔀", GREY))
    ci = str(p.get("ci") or "")
    # A pill has one colour: a non-passing CI takes it over the status colour.
    color = RED if ci.startswith("failed") else _CI_PILL_COLOR.get(ci, color)
    label = f"{icon} PR #{p['number']} {p['status']}"
    glyph = ci_glyph(ci)
    return (PR_KEY, f"{label} {glyph}" if glyph else label, color)


_CMUX_RENDERERS = {
    "muted": lambda _p: (MUTED_KEY, f"{MUTED_ICON} muted", YELLOW),
    "locked": lambda _p: (LOCK_KEY, f"{LOCK_ICON} locked", GREY),
    "rebase": lambda _p: ("rebase", "🔄 rebasing", ORANGE),
    "merge": lambda _p: ("merge", "🔀 merging", ORANGE),
    "wip": lambda p: ("wip", f"✏️ {p['count']} dirty", ORANGE),
    # Footer-only kinds: the `pr` pill already states draft/state/CI.
    "ci_failed": lambda _p: None,
    "ci_pending": lambda _p: None,
    "ci_passed": lambda _p: None,
    "ci_unknown": lambda _p: None,
    "unaddressed": lambda p: ("comments", f"💬 {p['count']} unaddressed", RED),
    "changes_requested": lambda _p: ("comments", "💬 changes requested", RED),
    "conflict": lambda _p: ("merge", "⚠️ conflict", ORANGE),
    "draft": lambda _p: None,
    "approved": lambda _p: ("approved", "✅ approved", GREEN),
    "state": lambda _p: None,
    "pr": _pr_pill,
}


def status_pills(
    pr: PR,
    wt: Worktree | None = None,
    self_user: str | None = None,
    pref: NudgePref | None = None,
) -> list[tuple[str, str, str]]:
    """(key, value, color) for set-status; a coworker's PR gets an owner pill first."""
    out: list[tuple[str, str, str]] = []
    if self_user and pr.author and pr.author != self_user:
        out.append((OWNER_KEY, f"{OWNER_ICON} @{pr.author}", BLUE))
    for p in decide_pills(pr, wt, pref):
        renderer = _CMUX_RENDERERS.get(p["kind"])
        tup = renderer(p) if renderer else None
        if tup is not None:
            out.append(tup)
    return out


def apply_pills(
    ref: str,
    pr: PR,
    wt: Worktree | None = None,
    self_user: str | None = None,
    pref: NudgePref | None = None,
) -> frozenset[tuple[str, str, str]]:
    """Clear our keys, then set in reverse: cmux prepends new pills, so this fixes the order."""
    desired = tuple(status_pills(pr, wt, self_user, pref))
    _clear_pr_pill_keys(ref)
    for key, value, color in reversed(desired):
        _set_status(ref, key, value, color)
    return frozenset(desired)


_PR_PILL_CLEAR_KEYS = [*ACTIONABLE_KEYS, COCKPIT_KEY, OWNER_KEY, PR_KEY]


def _clear_pr_pill_keys(ref: str) -> None:
    with ThreadPoolExecutor(max_workers=len(_PR_PILL_CLEAR_KEYS)) as ex:
        for f in [ex.submit(_clear_status, ref, k) for k in _PR_PILL_CLEAR_KEYS]:
            f.result()


def clear_pr_pills(ref: str) -> None:
    _clear_pr_pill_keys(ref)


def select_workspace(ref: str, *, check: bool = False) -> str:
    # `select-workspace`, not `focus`: cmux has no `focus` command and check=False would hide that.
    return cmux("select-workspace", "--workspace", ref, check=check)


# UUIDs of workspaces cockpit itself closed (park, anchor dissolve, dead-cwd sweep, teardown),
# so the workspace.closed handler can tell them from a user's ✕.
_SELF_CLOSE_TTL_SECONDS = 120.0
_self_closed: dict[str, float] = {}
_self_closed_lock = threading.Lock()


def _note_self_close(short_or_ref: str) -> None:
    # Keyed by UUID: several workspaces can share one cwd. Must run before the close.
    if not tool.is_cmux():
        return
    try:
        data = json.loads(cmux("rpc", "workspace.list", "{}", check=True))
    except (RuntimeError, FileNotFoundError, json.JSONDecodeError):
        return
    deadline = time.monotonic() + _SELF_CLOSE_TTL_SECONDS
    with _self_closed_lock:
        for ws in data.get("workspaces", []):
            keys = (
                ws.get("ref"),
                ws.get("id"),
                ws.get("custom_title"),
                ws.get("title"),
            )
            if short_or_ref in keys and ws.get("id"):
                _self_closed[str(ws["id"])] = deadline


def was_self_closed(workspace_id: str) -> bool:
    """Consumes the record: one recorded close answers for exactly one event."""
    now = time.monotonic()
    with _self_closed_lock:
        for wsid, deadline in list(_self_closed.items()):
            if deadline <= now:
                del _self_closed[wsid]
        return _self_closed.pop(workspace_id, None) is not None


_FORCE_CLOSE_TIMEOUT_SECONDS = 5.0
_FORCE_CLOSE_POLL_SECONDS = 0.25


def _workspace_listed(short_or_ref: str) -> bool:
    # Token match: a substring test would read `workspace:1` as present when `workspace:10` is.
    return short_or_ref in cmux("list-workspaces", check=False).split()


def cmux_close_workspace_best_effort(short_or_ref: str) -> bool:
    """Close a session (not teardown: nothing on disk is touched); True once it is unlisted."""
    _note_self_close(short_or_ref)
    cmux("close-workspace", "--workspace", short_or_ref, check=False)
    if not _workspace_listed(short_or_ref):
        return True
    # cmux 0.65 refuses a workspace with a live process without --force; older cmux rejects the flag.
    cmux("close-workspace", "--workspace", short_or_ref, "--force", check=False)
    # --force returns before the process dies, so poll rather than abort teardown.
    deadline = time.monotonic() + _FORCE_CLOSE_TIMEOUT_SECONDS
    while _workspace_listed(short_or_ref):
        if time.monotonic() >= deadline:
            return False
        time.sleep(_FORCE_CLOSE_POLL_SECONDS)
    return True


def _spawn_tracked(
    wt: Worktree,
    prompt,
    review: bool,
    strip_env,
    deny,
    what: str,
    sidebar_color: str | None,
    actor: str,
) -> tuple[str | None, bool]:
    if _refuse_without_mod(wt.short):
        return None, False
    resume = transcript.has_conversation(wt.path)
    launch = split_for_launch(prompt(), resume=resume)
    ref = spawn_workspace(
        wt.workspace_name,
        wt.path,
        claude_command(
            launch.initial,
            strip_env=strip_env,
            deny=deny,
            review=review,
            resume=resume,
            set_env=launch.env,
        ),
    )
    if ref is None:
        print(
            f"  warn: could not resolve {what} for {wt.short}",
            file=sys.stderr,
            flush=True,
        )
        return None, resume
    _record_attach(
        ref,
        wt,
        actor=actor,
        resumed=resume,
        prompted=bool(launch.initial or launch.queued),
    )
    _deliver_launch(ref, launch, sidebar_color, wt.short)
    return ref, resume


def _record_attach(
    ref: str, wt: Worktree, *, actor: str, resumed: bool, prompted: bool
) -> None:
    """Log a workspace opened on an existing worktree. The daemon and the TUI
    share these helpers and print the same line, so only `actor` tells them apart."""
    action_log.record(
        "spawn",
        actor=actor,
        ref=ref,
        cwd=str(wt.path),
        detail={
            "name": wt.workspace_name,
            "branch": wt.branch,
            "resumed": resumed,
            "prompted": prompted,
        },
    )


def _deliver_launch(
    ref: str, launch: Launch, sidebar_color: str | None, short: str
) -> None:
    """Queue a fresh spawn's `/color` and seeds under its queue key, and warn on
    a seed the queue refused, because the session is then empty."""
    deliver_id = launch_deliver_id(ref, launch)
    set_session_color(ref, sidebar_color, deliver_id=deliver_id)
    sent = [
        deliver_followup(ref, text, tag="seed", deliver_id=deliver_id)
        for text in launch.queued
    ]
    if not all(sent):
        print(
            f"  warn: seed not delivered to {short} ({ref}); the session is empty",
            file=sys.stderr,
            flush=True,
        )


def _refuse_without_mod(short: str) -> bool:
    """Warn and return True when a spawn must not start (see `mod_missing_for_spawn`)."""
    if not mod_missing_for_spawn():
        return False
    print(
        f"  warn: not spawning {short}: {MOD_REQUIRED_MSG}", file=sys.stderr, flush=True
    )
    return True


def spawn_pr_workspace(
    pr: PR,
    wt: Worktree,
    *,
    self_user: str | None = None,
    pref: NudgePref | None = None,
    dry: bool = False,
    strip_env: Iterable[str],
    deny: Iterable[str],
    sidebar_color: str | None = None,
    seed: bool = True,
    actor: str = "daemon",
) -> str | None:
    """`seed=False` starts the session without the PR prompt; a configured
    `skills.session` still runs. `actor` names who asked, for the action log."""
    if dry:
        print(f"  [dry] spawn {wt.short}  #{pr.number}  cwd={wt.path}", flush=True)
        for key, value, _ in status_pills(pr, wt, self_user, pref):
            print(f"  [dry]   pill {key}={value}", flush=True)
        return None
    ref, resume = _spawn_tracked(
        wt,
        lambda: build_pr_prompt(pr) if seed else None,
        not pr.mine,
        strip_env,
        deny,
        "new workspace ref",
        sidebar_color,
        actor,
    )
    if ref is None:
        return None
    apply_pills(ref, pr, wt, self_user, pref)
    print(
        f"  {verb('resumed' if resume else 'spawned')} {bold(wt.short)} ({ref})  #{pr.number}"
        f"  [{issue_color(pr.display_issue)(pr.display_issue)}]",
        flush=True,
    )
    return ref


def spawn_orphan_workspace(
    wt: Worktree,
    *,
    dry: bool = False,
    strip_env: Iterable[str],
    deny: Iterable[str],
    review: bool,
    sidebar_color: str | None = None,
    seed: bool = True,
    actor: str = "daemon",
) -> str | None:
    """`seed=False` starts the session without the orphan prompt; `actor` as in
    `spawn_pr_workspace`."""
    if dry:
        print(f"  [dry] orphan spawn {wt.short}  cwd={wt.path}", flush=True)
        return None
    ref, resume = _spawn_tracked(
        wt,
        lambda: build_orphan_prompt(wt) if seed else None,
        review,
        strip_env,
        deny,
        "orphan workspace ref",
        sidebar_color,
        actor,
    )
    if ref is None:
        return None
    _set_status(ref, ORPHAN_KEY, ORPHAN_ICON, ORANGE)
    apply_wip_pill(ref, wt.dirty_count)
    print(
        f"  {verb('resumed' if resume else 'spawned')} {bold(wt.short)} ({ref})  {dim(f'orphan branch={wt.branch}')}",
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
        print(
            f"  {verb(action)} {dim(f'closing workspace {ws_name} ({ref}) — cwd missing: {cwd}')}",
            flush=True,
        )
        if dry:
            continue
        if cmux_close_workspace_best_effort(ref):
            closed.append(ref)
        else:
            print(
                f"  warn: could not close workspace {ws_name} ({ref})",
                file=sys.stderr,
                flush=True,
            )
    return closed
