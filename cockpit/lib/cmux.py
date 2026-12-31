"""cmux CLI wrapper, workspace queries, and cockpit pill management.

Backend *policy* (which of cmux/limux is in effect) lives in
`cockpit.lib.tool`; this module owns the *implementation* — the `cmux()` CLI
wrapper, ref parsing, pill management, and the per-backend actions
(`workspace_cwds`, `spawn_workspace`) that branch on `tool.is_limux()`.
Callers needing the policy predicates import `resolve_tool` / `is_cmux` /
`is_limux` from `cockpit.lib.tool`; everything else comes from here.
"""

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

from . import action_log, config, deliver, run, tool, transcript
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

# cmux's named workspace-entry colors (`workspace-action --action set-color`).
# These tint the whole sidebar row, distinct from the per-state pill colors
# above. cmux also accepts #RRGGBB, but cockpit only exposes the names so a
# repo's `sidebar_color` stays theme-agnostic (cmux maps the name per theme).
# Sourced from `colors.CMUX_COLOR_ANSI` so the valid set and the log-echo
# colorizers can't drift apart.
WORKSPACE_COLORS = frozenset(CMUX_COLOR_ANSI)

# Pill key kept for backward compatibility — older workspaces may have it set;
# apply_pills clears it every cycle to clean up.
COCKPIT_KEY = "cockpit_pr"

PARKED_KEY = "parked"
PARKED_ICON = "💤"

# Set by the `PermissionRequest` hook, cleared at `Stop` / `StopFailure` /
# `UserPromptSubmit` / the next finished tool call: the one positive "a dialog
# is up" signal, which native `Needs input` is not.
BLOCKED_KEY = "blocked"

LOOP_KEY = "loop"
LOOP_ICON = "🔁"

ORPHAN_KEY = "worktree"
ORPHAN_ICON = "🛠️"

WIP_KEY = "wip"
WIP_ICON = "✏️"

STALE_KEY = "stale"
LOCK_KEY = "lock"
LOCK_ICON = "🔒"
STALE_ICON = "↻"

# Linear "dev done" marker: set when a tracked PR's linked Linear ticket sits in
# the configured dev-done workflow state (see config.linear_dev_done). It
# is a passive sidebar visual managed directly in the slow tick (not via
# apply_pills) and so is deliberately absent from ACTIONABLE_KEYS — it is never a
# `send`. Gated on the repo being Linear-configured AND the branch carrying a
# ticket id (the same branch→ticket alignment the footer renders).
DEVDONE_KEY = "devdone"
DEVDONE_ICON = "🤝"

MUTED_KEY = "muted"
MUTED_ICON = "🔇"

# The PR-identity pill (`🟢 PR #332 open ✓`), replacing cmux's native sidebar PR
# row — see the `pr` paragraph in pills.py for why that row can't be trusted or
# configured. Passive like `devdone`, so it stays out of ACTIONABLE_KEYS, but it
# IS written by apply_pills and so must be cleared with the rest.
PR_KEY = "pr"

# GitHub's own colour language, so the pill reads the same as the PR page:
# grey draft, green open, purple merged, red closed.
PR_STATUS_STYLE = {
    "draft": ("⚪", GREY),
    "open": ("🟢", GREEN),
    "merged": ("🟣", PURPLE),
    "closed": ("🔴", RED),
}

# CI overriding the status colour above, for the non-passing states only.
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

OWNER_KEY = "owner"
OWNER_ICON = "👥"

# Verbs that need cmux specifically — the limux fork lacks the persistent-pill,
# workspace-action (set-color), and workspace-group APIs. Gated here so they
# no-op on limux instead of erroring; sidebar tint and stack grouping are both
# additive cmux-only niceties. `tree`, `move-surface` and `close-surface` are
# here for a narrower reason: cockpit only ever reaches for them to re-home or
# retire a `diff` viewer, so off cmux there is nothing for them to act on.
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
    """Raised when the workspace backend (cmux/limux) refuses or fails a query.

    Callers needing authoritative workspace state must let this propagate;
    best-effort callers (status pings, close-by-ref) should keep `check=False`
    and ignore empty output.
    """


def _has_pill(lines: list[str], *keys: str) -> bool:
    """True if any `KEY=` line is present (KEY ∈ keys)."""
    return any(line.lstrip().startswith(k + "=") for line in lines for k in keys)


def _native_claude_state(lines: list[str]) -> str | None:
    """cmux's own `claude_code=` agent state from a `list-status` dump, or None.

    cmux's Claude wrapper drives three values (verified against the live event
    stream): `Running` (mid-turn), `Idle` (Stop fired, parked at the prompt),
    and `Needs input`. `Needs input` is AMBIGUOUS — it fires both for an
    idle-at-prompt session aged past Claude's ~60s Notification *and* for a
    pending y/n permission request mid-turn (which never fires Stop). So it is
    not a safe at-rest signal on its own; only `Idle` is unambiguous. A line
    looks like `claude_code=Needs input icon=bell.fill color=#4C8DFF`.
    """
    return _pill_value(lines, "claude_code")


def _pill_value(lines: list[str], key: str) -> str | None:
    """The value of the `key=` line in a `list-status` dump, without its
    trailing `icon=` / `color=` attributes, or None."""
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


def _set_status(ref: str, key: str, value: str, color: str) -> None:
    cmux("set-status", key, value, "--workspace", ref, "--color", color, check=False)


def _clear_status(ref: str, key: str) -> None:
    cmux("clear-status", key, "--workspace", ref, check=False)


def _apply_count_pill(
    ref: str, key: str, icon: str, count: int, *, color: str = ORANGE
) -> None:
    """Set `KEY=ICON N` when count>0, else clear it."""
    if count > 0:
        _set_status(ref, key, f"{icon} {count}", color)
    else:
        _clear_status(ref, key)


def set_workspace_color(ref: str, color: str) -> None:
    """Tint workspace `ref`'s sidebar entry to `color` (a `WORKSPACE_COLORS`
    name). Best-effort and cmux-only — no-ops on limux (workspace-action is
    gated in `_CMUX_ONLY_VERBS`) and never raises, so a missed tint can't stall a
    reconcile. Callers validate `color` against `WORKSPACE_COLORS` first.
    """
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


# SF Symbol on a stacked-PR group's sidebar header. Not a pill — cmux renders
# it on the group row itself, which is the one place "these belong together"
# needs saying.
STACK_GROUP_ICON = "square.stack"

# SF Symbol on the coworker-review fold's header — someone else's PR I'm reading,
# not mine to ship.
REVIEW_GROUP_ICON = "eyeglasses"

# SF Symbol on the snoozed fold's header — read and handed back, waiting on
# someone else's comment or review (TUI `z`, `nudges.NudgePref.snoozed`).
SNOOZE_GROUP_ICON = "moon.zzz"

# Typed into a freshly spawned fold anchor purely to give it a terminal — see
# `create_workspace_group`. It is the only thing a user who clicks the header
# ever sees, so it says what the row is instead of leaving a bare prompt.
ANCHOR_KEEPALIVE_COMMAND = "echo 'cockpit fold anchor — safe to ignore'"


def fold_anchor_cwd() -> Path:
    """Where cockpit spawns every fold anchor. The cwd is the provenance mark:
    no user opens a terminal here, and `workspace.list` already reports it."""
    return config.COCKPIT_RUNTIME_DIR / "fold-anchor"


def is_cockpit_anchor(ref: str, cwds: Mapping[str, Path]) -> bool:
    """True only when cmux reports `ref` sitting in `fold_anchor_cwd`. An
    unknown cwd is False, because closing a user's workspace is the worse error."""
    cwd = cwds.get(ref)
    return cwd is not None and cwd.resolve() == fold_anchor_cwd().resolve()


def _anchor_dir() -> Path | None:
    """`fold_anchor_cwd`, created on demand; None, with a warning, when it can't
    be. An anchor spawned anywhere else would fail `is_cockpit_anchor`."""
    d = fold_anchor_cwd()
    try:
        d.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        print(f"  warn: not creating a fold, {d} unusable: {e}", file=sys.stderr)
        return None
    return d


@dataclass(frozen=True)
class WorkspaceGroup:
    """A cmux sidebar group: a collapsible fold over member workspaces.

    `ref` is a `workspace_group:N` handle (window-scoped, like `workspace:N`).
    `anchor` is the workspace whose sidebar row *is* the group header — so
    cockpit re-anchors the group onto a dedicated workspace of its own, leaving
    every member visible as its own row below (see `create_workspace_group` and
    `_durable_anchor`).
    """

    ref: str
    name: str
    anchor: str
    members: tuple[str, ...]
    icon: str = ""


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
    """Every sidebar group in the window, or None when the read itself failed.

    The distinction matters to exactly one caller. A reconcile pass that only
    ever *removes* can treat a failed read as "no groups" and safely do nothing,
    which is why `list_workspace_groups` flattens the two. A pass that *creates*
    cannot: "cmux answered nothing" and "cmux did not answer" are the same empty
    list, and building a fold on the second one duplicates a group that is still
    on screen. Such a caller reads this and gives up on None.
    """
    out = cmux("workspace-group", "list", "--json", check=False)
    try:
        blobs = json.loads(out or "{}").get("groups") or []
    except (json.JSONDecodeError, AttributeError):
        return None
    return [g for g in (_group_from_json(b) for b in blobs) if g is not None]


def list_workspace_groups() -> list[WorkspaceGroup]:
    """Every sidebar group in the window. Empty on any failure (cmux absent,
    limux, malformed JSON) — grouping is additive, so a failed read just means
    "reconcile nothing this cycle", never an exception into the tick.
    """
    return read_workspace_groups() or []


def create_workspace_group(
    name: str,
    refs: list[str],
    *,
    icon: str = STACK_GROUP_ICON,
    collapsed: bool = False,
) -> WorkspaceGroup | None:
    """Fold `refs` into one sidebar group named `name`, headed by its own row.

    The anchor's sidebar row **is** the group header. `cmux workspace-group
    create` may spawn a fresh workspace to own the group, or (cmux 0.65) anchor
    it on one of the `--from` refs. Leaving the group anchored on a member
    would swallow that member's row — a four-PR stack rendering three rows
    under a header that says four. So cockpit gives the group a dedicated
    header workspace instead: the fold reads
    `<tip> (N)` with all N members listed below it.

    The anchor is spawned in `fold_anchor_cwd`, outside every registered repo, so
    `_reap_workspace_orphans` (which only owns workspaces whose cwd sits under
    a repo) never reaps it out from under the group. It is cockpit's to close
    when the stack dissolves — see `_reconcile_sidebar_groups`.

    Either way the anchor is then **swapped for one that owns a live shell**
    (`_durable_anchor`); a workspace `create` spawns has no command and so no
    terminal, and does not survive. That swap is what stops the fold churning.

    **One member is a valid group.** cmux drops a group only when the *anchor*
    is its sole workspace, and the dedicated anchor means a one-member fold
    still holds two — so a single coworker review folds under its own
    `<org> reviews (1)` header rather than sitting loose in the sidebar. (This
    guard used to be `< 2`, from before the anchor was split out of the
    members.) Callers that need a real minimum enforce their own: a one-PR
    chain isn't a stack, so `_reconcile_sidebar_groups` still skips it.

    `collapsed` folds the new group shut. cmux always creates a group *expanded*
    (`is_collapsed: false`), so a pile that is by definition not-my-turn pops
    open on the very tick that builds it — see `_reconcile_review_groups`, the
    one caller that asks for this. It is create-time only, never re-asserted: a
    per-cycle collapse would slam shut a fold the user had just expanded to read.

    Returns the created group, or None if anything failed.
    """
    anchor_dir = _anchor_dir()
    if not refs or anchor_dir is None:
        return None
    # cmux prepends each `--from` entry, so pass them reversed to land the
    # caller's first ref (a stack's tip) at the top of the fold.
    created = cmux(
        "workspace-group",
        "create",
        "--name",
        name,
        "--cwd",
        str(anchor_dir),
        "--from",
        ",".join(reversed(refs)),
        "--json",
        check=False,
    )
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
    """Re-anchor `group` onto a workspace that owns a live shell.

    `workspace-group create` spawns its anchor with **no command**, and cmux
    gives a command-less workspace no terminal surface at all (`read-screen`
    answers `Failed to read terminal text`, and no shell process holds the cwd).
    Such a workspace does not survive: both trailing folds' anchors were
    observed dying 287ms apart as `surface.closed` → `workspace.closed`, which
    silently takes the fold with them — silently because cockpit never ran a
    dissolve, so no `ungrouped` line is printed and nothing here notices. The
    next slow cycle then rebuilds the whole fold, which is the sidebar churn:
    a new group ref, a new anchor, and the pile reshuffled, every few minutes.

    Cockpit's *other* workspaces do not die because `spawn_workspace` always
    passes a command, so the fix is to spawn the anchor the same way and
    `set-anchor` onto it. `create` gives no way to seed its own anchor with a
    command, hence the swap rather than a flag.

    The old anchor is closed only when it is a husk `create` spawned. When cmux
    anchored on one of `refs` it is a real member (a review or stack
    workspace): closing it would tear down the session it folds, and the next
    cycle respawns it — a loop. It is re-added as a member instead, in case
    `set-anchor` dropped it.

    Fails **open**: if the spawn or the re-anchor fails, the throwaway anchor
    cmux made is left in place and the caller gets exactly the previous
    behaviour — a fold that may churn is strictly better than no fold.

    The anchor keeps `fold_anchor_cwd` as its cwd (see `create_workspace_group`), so it
    still sits outside every registered repo and stays invisible to
    `_reap_workspace_orphans`, `close_gone_cwd_workspaces` and
    `_dedupe_workspaces`.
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
        # Routed through the shared funnel, never a raw close: it records the
        # UUID via `_note_self_close`, without which the `workspace.closed`
        # event reads as the user clicking cmux's ✕ and gets routed into
        # teardown.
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
    """Re-title a fold's anchor workspace, which `_durable_anchor` names once at
    spawn and `workspace-group rename` leaves alone.
    """
    if anchor:
        cmux("rename-workspace", "--workspace", anchor, name, check=False)


def move_workspace_group_to_end(group_ref: str) -> None:
    """Park the group at the bottom of the sidebar.

    `--to-index` clamps, so a number past the end is "last" without having to
    read the sidebar's current length (`workspace-group list` doesn't report an
    index). Best-effort like every other group verb.
    """
    cmux("workspace-group", "move", group_ref, "--to-index", "9999", check=False)


def loose_row_moves(
    rows: list[str], groups: list[WorkspaceGroup], trailing_icons: frozenset[str]
) -> list[tuple[str, str, str]]:
    """`(verb, ref, before)` moves that lift every row sitting below the first
    trailing fold back above it, in sidebar order.

    `workspace-group move` permutes groups among their own slots, so
    `move_workspace_group_to_end` never pushes a fold past a loose row. A
    non-trailing group moves whole by its anchor; its other members ride along.
    """
    trailing = [g for g in groups if g.icon in trailing_icons]
    sunk = {ref for g in trailing for ref in g.members}
    head_index = next((i for i, ref in enumerate(rows) if ref in sunk), None)
    if head_index is None:
        return []
    head = next(g for g in trailing if rows[head_index] in g.members)
    other_by_anchor = {g.anchor: g for g in groups if g.icon not in trailing_icons}
    other_members = {
        ref for g in groups if g.icon not in trailing_icons for ref in g.members
    }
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
    """Move every loose row and non-trailing group above the trailing folds."""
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
    """Dissolve the group, keeping every member workspace open."""
    cmux("workspace-group", "ungroup", group_ref, check=False)


def _resolve_binary(verb: str) -> str | None:
    """Pick a workspace-CLI binary for `verb`. Pills require cmux; everything
    else accepts cmux or its limux fork. Honours cfg['tool'].
    """
    backend = tool.resolve_tool()
    if backend == "none":
        return None
    if verb in _CMUX_ONLY_VERBS and backend != "cmux":
        return None  # limux has no pills / workspace-action / workspace-group
    return backend if shutil.which(backend) else None


def require_workspace_binary() -> None:
    """Exit cleanly with a one-liner if no workspace backend is available.
    Use at the top of slash-command entry scripts so the user gets a useful
    message instead of a Python traceback.
    """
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
    """Render a diff in cmux's viewer. Returns "" on success, else an error.

    The one `cmux diff` invocation, and it has exactly one caller: `cockpit
    diff`, which always runs *inside* the workspace it targets. That is what
    lets this touch neither `--workspace` nor `--surface` — cmux's own
    `$CMUX_WORKSPACE_ID` / `$CMUX_SURFACE_ID` defaults are already the right
    ones, and the environment passes through untouched.

    **A daemon-side caller could not reuse this**, which is why the TUI's `d`
    key was removed rather than kept: from `cockpit watch` both defaults are the
    dashboard's own, so the split opened beside a Textual TUI, and the inherited
    `CMUX_SURFACE_ID` was stale for the row's workspace — fatal, `not_found:
    Source surface not found`. Adding a `workspace=`/`keep_surface=` pair back
    here means re-introducing that whole class of bug for a second caller.

    Exactly one of `patch` (a unified diff piped on stdin — the only way to show
    a *PR*, which cmux has no source for) or `source` (one of cmux's own git
    sources: `unstaged`, `staged`, `branch`, `last-turn`). The source form is
    deliberately handed to cmux rather than reimplemented here: it already
    resolves the merge base, and `last-turn` reads a surface's agent-turn
    baseline that cockpit cannot reconstruct at all.

    `--layout unified` rather than split: the pane lands beside whatever it was
    cut from and is therefore narrowish, where the split columns overprint each
    other (observed). Unified degrades gracefully.

    `--cwd` AND the subprocess's own cwd, because the comments left in the
    viewer are persisted per REPO ROOT (`lib.diff_comments`) and cmux derives
    that root here. Which of the two inputs it actually reads for a piped patch
    is undocumented — the flag is written up for `--source`/git diffs only —
    and guessing wrong fails silently, so set both.

    `--focus true` because cmux defaults it to false, which opens the pane
    without the keyboard: you have to click into it before you can scroll the
    thing you just asked to read. Taking focus is safe here in a way it would
    not be from the daemon — `cockpit diff` is typed by the user at their own
    prompt, so the session is at rest by construction and there is no live turn
    to interrupt.

    The viewer is then pulled into the caller's own pane as a **tab** rather
    than left as the split cmux opens — see `_move_diff_to_caller_pane`.
    """
    if (patch is None) == (source is None):
        raise ValueError("render_diff needs exactly one of patch= or source=")
    if _resolve_binary("diff") is None:
        return f"diff viewer requires cmux (current tool: {tool.resolve_tool()})"
    # The binary is spelled out rather than threaded from `_resolve_binary`,
    # which for a `_CMUX_ONLY_VERBS` verb can only ever return "cmux" — the gate
    # above is what makes that true. Keeping it a literal also keeps the verb
    # visible to `tests/e2e/test_cmux_surface.py`, which reads invoked verbs out
    # of the AST and cannot see one that arrives in a variable.
    cmd = ["cmux", "diff"]
    cmd += ["--source", source] if source else ["-"]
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
    # The one failure worth naming precisely: the diff viewer is a browser
    # surface and the browser is a runtime toggle. Say the fix.
    if "browser_disabled" in err:
        return "diff viewer needs the cmux browser — `cmux enable-browser`"
    return f"diff failed: {err[:80]}"


# What a diff-viewer surface's URL starts with (`cmux tree --json` reports it).
# The viewer is an ordinary browser surface, so this scheme is the only thing
# that tells one apart from a page the user opened — deliberately not the title,
# which cockpit authors and would tie recognition to its own wording.
DIFF_VIEWER_URL_PREFIX = "cmux-diff-viewer://"

# `cmux diff` answers `OK surface=surface:28 pane=pane:28`.
_DIFF_SURFACE_RE = re.compile(r"\bsurface=(\S+)")


def _surface_tree() -> dict:
    """cmux's window/pane/surface hierarchy with UUIDs, `{}` when unreadable.

    One call rather than `cmux identify` beside it: the tree carries a `caller`
    block of its own, so the same JSON answers both "which pane am I in" and
    "which surfaces are open here".
    """
    try:
        tree = json.loads(cmux("tree", "--json", "--id-format", "both", check=False))
    except ValueError:
        return {}
    return tree if isinstance(tree, dict) else {}


def _move_diff_to_caller_pane(diff_stdout: str) -> None:
    """Re-home the diff cmux just opened into the caller's pane, as a tab.

    `cmux diff` has no say in where it lands: it always cuts a new pane beside
    the source surface, which halves the width of the terminal you are reading
    the diff *for*. A diff is the widest thing a review looks at, so it wants the
    whole pane — and as a tab it is also one keystroke from being out of the way
    again, where a split has to be closed.

    **This does not re-open the `workspace=`/`surface=` question `render_diff`
    refuses.** Both calls resolve the *caller* — cmux's own `caller.pane_id`, the
    pane this process is running in — so there is still nothing here for a
    daemon-side caller to point at a row's workspace, which is the bug that
    removed the TUI's `d` key.

    Cosmetic and therefore silent: a tree that won't parse, a cmux whose `diff`
    stops naming the surface it made, or a refused move all leave the split
    standing, which is what this used to do unconditionally.
    """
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
    """The diff-viewer surface ids open in `workspace_id`, per a `tree` payload.

    Takes the tree rather than fetching one, so the walk is testable without a
    backend and the I/O stays at the one call site (`close_diff_viewers`).
    """
    out = []
    for window in tree.get("windows") or []:
        for workspace in window.get("workspaces") or []:
            if workspace.get("id") != workspace_id:
                continue
            for pane in workspace.get("panes") or []:
                for surface in pane.get("surfaces") or []:
                    url = surface.get("url") or ""
                    if url.startswith(DIFF_VIEWER_URL_PREFIX) and surface.get("id"):
                        out.append(surface["id"])
    return out


def close_diff_viewers() -> int:
    """Close the diff-viewer tabs in the caller's workspace. Returns how many.

    The other half of the tab: `cockpit diff --ack` is the point at which the
    notes have been addressed, so the diff they were written on has nothing left
    to say. There is no earlier signal to use — cmux fires no event when a
    comment is written or submitted (`comments.list` is an rpc method, and the
    "included when you submit" composer belongs to its *agent* surfaces, not to
    the terminal one a cockpit workspace runs).

    Scoped to the caller's workspace, and closes **by UUID**: refs are renumbered
    as surfaces close, so a second ref read before the first close can name
    something else entirely.
    """
    tree = _surface_tree()
    workspace = (tree.get("caller") or {}).get("workspace_id")
    if not workspace:
        return 0
    surfaces = diff_viewer_surfaces(tree, workspace)
    for surface in surfaces:
        cmux("close-surface", "--surface", surface, check=False)
    return len(surfaces)


def apply_wip_pill(ref: str, dirty_count: int) -> None:
    """Set or clear the WIP pill on `ref` based on dirty-file count."""
    _apply_count_pill(ref, WIP_KEY, WIP_ICON, dirty_count)


def apply_lock_pill(ref: str, locked: bool) -> None:
    """Set or clear the `git worktree lock` pill on `ref`."""
    if locked:
        _set_status(ref, LOCK_KEY, f"{LOCK_ICON} locked", GREY)
    else:
        _clear_status(ref, LOCK_KEY)


def apply_stale_pill(ref: str, behind_base: int) -> None:
    """Set or clear the rebase-staleness pill on `ref`.

    Surfaces "branch is N commits behind base" on orphan workspaces, where
    no PR-side conflict pill will catch it. PR-tracked workspaces already
    get conflict signal from PR review state, so this pill is intentionally
    omitted there.
    """
    _apply_count_pill(ref, STALE_KEY, STALE_ICON, behind_base)


def apply_devdone_pill(ref: str, ticket: str | None) -> None:
    """Set the Linear "dev done" pill on `ref` to `ticket`, or clear it when
    `ticket` is falsy. See `DEVDONE_KEY` for the design rationale. Green because
    "development complete" is a positive milestone, not an action item. The 🤝
    icon + green already convey "dev-done", so the label is just the caller's
    `ticket` string (the id, or a Trello card number) — no literal "dev-done"
    word, leaving more room for the label.
    """
    if ticket:
        _set_status(ref, DEVDONE_KEY, f"{DEVDONE_ICON} {ticket}", GREEN)
    else:
        _clear_status(ref, DEVDONE_KEY)


def list_workspaces() -> list[str]:
    out = cmux("list-workspaces", check=False)
    refs: list[str] = []
    for line in out.splitlines():
        m = re.search(r"(workspace:[\w-]+)", line)
        if m:
            refs.append(m.group(1))
    return refs


def wait_for_new_workspace_ref(
    existing: set[str], *, attempts: int = 20, delay: float = 0.15
) -> str | None:
    """Poll list-workspaces for a ref that wasn't in `existing`. Workaround for
    `cmux new-workspace` not returning the new ref on stdout.
    """
    for _ in range(attempts):
        time.sleep(delay)
        diff = set(list_workspaces()) - existing
        if diff:
            return sorted(diff)[0]
    return None


def spawn_workspace(name: str, cwd: Path, command: str) -> str | None:
    """Spawn a new workspace and return its ref, or None on failure.

    cmux: passes --name/--focus, polls list-workspaces for the new ref since
    `cmux new-workspace` does not echo it on stdout.

    limux: passes --cwd/--command only (limux's new-workspace lacks --name
    and --focus). Parses the ref from stdout ("OK workspace:<uuid>") and
    follows up with `rename-workspace` so cockpit's name conventions match.
    """
    if tool.is_limux():
        out = cmux(
            "new-workspace",
            "--cwd",
            str(cwd),
            "--command",
            command,
            check=False,
        )
        m = re.search(r"(workspace:[\w-]+)", out)
        if m is None:
            return None
        ref = m.group(1)
        cmux("rename-workspace", "--workspace", ref, name, check=False)
        return ref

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
    """The cmux UUID of workspace `ref`, or None when it cannot be resolved.

    A ref is a `workspace:N` ref or the UUID itself. On limux the UUID is the
    `workspace:<uuid>` ref's own suffix. None on `tool: none` or when the cmux
    listing cannot answer.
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
    """A queued entry has a reader only where Claude Code loads the cockpit mod;
    without it a send takes the typed path. Read per send: `setup` or `teardown`
    may change it under a running daemon."""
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
    Without a `uuid` (a limux spawn's key) and without the mod, nothing reads
    the entry, so it is refused."""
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
    """A new session's launch argument, its queued texts, and the queue key."""

    initial: str | None
    queued: list[str]
    deliver_id: str | None = None

    @property
    def env(self) -> dict[str, str]:
        return {DELIVER_ID_ENV: self.deliver_id} if self.deliver_id else {}


def split_for_launch(prompt: str | None, *, resume: bool = False) -> Launch:
    """Plan a new session: nothing rides the launch where a mod queue exists.

    A prefix turn on the launch would hold the queued `/color` behind it, and a
    turn past `ASK_TTL` expires the body. Queued `/color`, prefix, body run in
    that order. A limux spawn queues under a fresh `deliver_id` its launch
    exports; `tool: none` keeps the launch argument. The caller has checked
    `mod_missing_for_spawn`. A resume carries no prefix and queues nothing."""
    initial, followup = (None, None) if resume else split_prompt_prefix(prompt)
    queued = [t for t in (initial, followup) if t]
    if tool.is_cmux():
        return Launch(None, queued)
    if tool.is_limux():
        return Launch(None, queued, str(uuid_mod.uuid4()))
    return Launch(initial, [followup] if followup else [])


def _only_surface(workspace_uuid: str) -> str | None:
    """The UUID of `workspace_uuid`'s one surface, or None when it has zero,
    several, or the listing cannot answer."""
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
    """Re-assert workspace `ref`'s name to `expected_name` (its worktree's
    `workspace_name`, `[<repo>] <branch>`) when the live cmux name has drifted.

    cockpit names a workspace `wt.workspace_name` at spawn, but the name can
    diverge — the user renames it by hand, a closed-then-reopened PR reuses the
    branch, or a limux spawn lands a uuid name. cockpit resolves workspaces by
    cwd→path, never by name, so drift is otherwise silently tolerated; this keeps
    the workspace name tracking repo + branch. `rename-workspace` is not a pill
    verb, so it works on both cmux and limux.

    No-op (returns False) when `expected_name` is empty or already current.
    Returns True iff a rename was issued (or, under `dry`, would have been).
    """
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
    """Rename every workspace whose cmux name has drifted from its worktree's
    `workspace_name` (the `[<repo>] <label>` branch-derived name). Used by the
    fast tick to recover divergence within ~30s.

    Resolution is cwd→path only, mirroring `find_cockpit_workspaces`'s primary
    match: a workspace is bound to a worktree by its current directory, and its
    expected name is that worktree's `workspace_name`. A workspace that would
    only match by name already equals it, so it never needs a rename and is
    skipped.

    Any worktree on a **main branch** (`wt.is_primary` or `wt.branch in
    MAIN_BRANCHES`) is exempt: its `label` derivation collapses to the branch
    name (`main`/`master`), so a forced rename would either clobber a sibling
    already named that or revert a deliberate user-supplied name with no escape
    hatch ("rename the branch" can't apply to a trunk the user won't rename). In
    a **bare repo** no sibling worktree is ever `is_primary` (there's no
    canonical checkout), so the branch check is what protects a feature worktree
    temporarily parked on `main`. The slow-tick rename paths already skip these
    (no PR → never `tracked`; `branch ∈ MAIN_BRANCHES`); this keeps the fast tick
    from clobbering them back to the branch label.

    Returns `[(ref, old_name, new_name)]` for the renames issued (or, under
    `dry`, that would be issued).
    """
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
    """Why `status_lines` is unsafe to `send` into — `None` when it is safe.

    The gate itself, factored out so a caller can *report* the verdict without
    re-deriving it from a second `list-status` (which would be both a wasted
    round-trip and a second copy of the rule that must never drift from this
    one). Guard order matches `nudge_if_idle`'s: `Running` outranks the at-rest
    check, which outranks `parked=`, so a mid-turn parked workspace reports
    "mid-turn". The strings are user-facing in `cockpit broadcast`'s summary.
    """
    native = _native_claude_state(status_lines)
    if native == "Running":
        return "mid-turn"
    if _has_pill(status_lines, BLOCKED_KEY):
        return "awaiting permission"
    if not (_has_pill(status_lines, "idle") or native == "Idle"):
        # `Needs input` is the ambiguous one — a pending y/n permission looks
        # exactly like a session parked at the composer, so both land here.
        return f"not at rest ({native or 'no Claude session'})"
    if _has_pill(status_lines, PARKED_KEY):
        return "parked"
    return None


def rest_pending(reason: str | None) -> bool:
    """True when `_idle_skip_reason`'s verdict only means "not yet" — the
    session is mid-turn or not provably at rest, which ends on its own.
    `parked` is the user's own done-waiting marker and is not."""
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
    r"""Collapse `text` to a single line so `cmux send` delivers it as one prompt.

    `cmux send` synthesizes keypresses; it does NOT do a bracketed paste. Its
    own help says "Escape sequences: \n and \r send Enter, \t sends Tab", and
    probing cmux 0.64.22 confirms both spellings of a newline — the literal
    two-character `\n` AND a real 0x0A byte in the argv — arrive as **Enter**.

    In a Claude Code composer Enter means submit, so an un-normalized
    multi-line message does not deliver one prompt with newlines in it: it
    submits the first fragment as its own truncated prompt and the remainder as
    a second. `cockpit broadcast 'fix the \n handling'` hit exactly that.

    There is no escape that survives — `\\` arrives as two literal backslashes
    and the Enter still fires — so collapsing is the only faithful delivery.
    Applied inside `nudge_if_idle` rather than at each call site, for the same
    single-funnel reason `_note_self_close` lives inside
    `cmux_close_workspace_best_effort`: a new send path is covered for free.
    """
    for esc in ("\\n", "\\r", "\\t"):
        text = text.replace(esc, " ")
    # Bare `.split()` also folds real newlines, tabs and runs of spaces.
    return " ".join(text.split())


def rest_skip_reason(ref: str) -> str | None:
    """Why a `send` into `ref` would be refused right now — None when it'd land.

    One `list-status`, then the gate's own `_idle_skip_reason`. The point is
    that a display caller (the TUI's `a` modal, warning you before you type
    into a session that will refuse the message) gets the verdict from the
    *same* function `nudge_if_idle` gates on, so the warning and the decision
    can never disagree. Advisory only: the gate re-checks at send time and
    stays the authority, because a turn can end while you type.
    """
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
    """Queue `message` for workspace `ref` if it's idle and not parked.

    For PR-attached nudges (`pref_key` set — `nudges.pref_key(repo, number)`,
    per-repo because PR numbers collide across repos), check the file-backed
    mute state in `lib.nudges` so the user's `cockpit nudge mute` survives
    daemon restarts. For orphan (no-PR) nudges, fire unconditionally when idle.

    Gates on two independent at-rest signals so a dropped Stop-hook write can't
    silently suppress nudges forever:

    - cmux's native `claude_code=Running` always blocks — an active turn is
      never safe, and this also catches a dropped `idle=` clear (a stale pill
      left on a now-running session).
    - Otherwise the workspace is "at rest and safe" iff the persistent `idle=`
      pill is present OR cmux reports the unambiguous native `Idle` state. The
      `idle=` pill is set only at Stop (permission prompts are mid-turn and
      never fire Stop), so it never coincides with a pending y/n. Native
      `Needs input` is deliberately NOT trusted: it is the same value cmux
      shows for a pending permission request, and nudging there would type into
      the confirmation.
    - When native `Idle` holds but the `idle=` pill is missing, re-assert it —
      self-healing a Stop-hook write that the daemon never landed.

    Still skips when `parked=` is present (user's done-waiting marker).

    There is no time-based throttle. The slow tick's cadence
    (`slow_poll_interval_seconds`, default 300s) is the implicit rate limit
    — each tick re-evaluates and re-fires if the underlying issue persists.

    `skips` is an optional out-dict: on a gate skip it gets `{ref: reason}`,
    so a fan-out caller can report *why* each workspace was passed over. True
    means queued (on cmux) or typed (on limux) — under `dry` an eligible
    workspace returns False (it sent nothing), and its absence from `skips` is
    what marks it as would-have-received.

    On cmux the message goes to `deliver` for the cockpit mod, and a ref that
    still holds an undelivered entry is refused as "delivery pending", so ticks
    never stack sends on one session. `record_nudge` and `on_delivered` run once
    the mod takes the entry; an entry that expires runs neither. On limux it is
    typed, and both run at once.
    """
    if pref_key is not None:
        from . import nudges

        if not nudges.should_nudge(pref_key):
            if skips is not None:
                skips[ref] = "muted or snoozed"
            if not dry:
                action_log.record(
                    "skip", actor=tag or "cockpit", ref=ref, detail="muted or snoozed"
                )
            return False
    status_lines = cmux("list-status", "--workspace", ref, check=False).splitlines()
    native = _native_claude_state(status_lines)
    reason = _idle_skip_reason(status_lines)
    if reason is not None:
        if skips is not None:
            skips[ref] = reason
        if not dry:
            action_log.record("skip", actor=tag or "cockpit", ref=ref, detail=reason)
        return False
    has_idle_pill = _has_pill(status_lines, "idle")
    if native == "Idle" and not has_idle_pill and not dry:
        _set_status(ref, "idle", "idle", GREY)
    route = _route(ref)
    queued = route is not None
    if route and deliver.pending(route):
        if skips is not None:
            skips[ref] = "delivery pending"
        if not dry:
            action_log.record(
                "skip", actor=tag or "cockpit", ref=ref, detail="delivery pending"
            )
        return False
    # The mod submits the text whole; only a typed send must be one line, since
    # every newline would arrive as Enter (see `one_line`).
    if not queued:
        message = one_line(message)
    if dry:
        print(f"  [dry] nudge {tag} → {ref}: {one_line(message)[:70]}", flush=True)
        return False

    def _delivered() -> None:
        if pref_key is not None:
            from . import nudges

            nudges.record_nudge(pref_key)
        if on_delivered is not None:
            on_delivered()

    sent = _transport_send(
        ref,
        message,
        route,
        tag=tag or "cockpit",
        ttl=ttl,
        on_delivered=_delivered,
        wait_idle=True,
    )
    if not sent:
        failure = "queue failed" if queued else "send failed"
        if skips is not None:
            skips[ref] = failure
        action_log.record("skip", actor=tag or "cockpit", ref=ref, detail=failure)
        return False
    if not queued:
        action_log.record("send", actor=tag or "cockpit", ref=ref, detail=message[:200])
        _delivered()
    return True


def refs_at(
    cwds: Mapping[str, Path],
    paths: Iterable[Path],
    *,
    exclude: str | None = None,
) -> list[str]:
    """The refs in `cwds` rooted at one of `paths`, sorted.

    The cmux half of `git.repo_worktree_paths`' rule: matched on the **resolved
    cwd, exactly**, never by prefix. A session in a subdirectory belongs to
    whoever opened it there, and a `use_worktree: false` repo deliberately hosts
    several sessions at one cwd — so this returns a *list*, and a caller wanting
    "the" workspace for a worktree takes the first.

    Takes the listing rather than calling `workspace_cwds()` itself: every
    caller already wraps that read in its own error handling and reports a
    backend failure in its own voice ("ask: could not enumerate…", "park:
    …", broadcast's exit 1), and a matching rule with no I/O in it can be
    tested as the pure thing it is. Sorted so a fan-out delivers in a stable
    order; `exclude` drops the caller's own ref.
    """
    targets = {p.resolve() for p in paths}
    return sorted(
        ref for ref, cwd in cwds.items() if cwd.resolve() in targets and ref != exclude
    )


def skip_summary(skips: dict[str, str]) -> list[tuple[str, list[str]]]:
    """`{ref: reason}` regrouped as `[(reason, refs)]`, biggest group first.

    A bare count invites the reader to guess the cause, and the guess is usually
    "they're all mid-turn" — in practice the big group is `Needs input` without
    an `idle=` pill, a different and more fixable thing. Ties break on the
    reason so the order is stable rather than dict-insertion order, which is
    ref order and therefore arbitrary. Formatting is the caller's.
    """
    groups: dict[str, list[str]] = {}
    for ref, reason in skips.items():
        groups.setdefault(reason, []).append(ref)
    return sorted(
        ((reason, sorted(refs)) for reason, refs in groups.items()),
        key=lambda kv: (-len(kv[1]), kv[0]),
    )


def workspace_names() -> dict[str, str]:
    """{ref: name} from `cmux list-workspaces` or `limux --json list-workspaces`.

    Raises `CmuxUnavailable` if the query exits nonzero — callers must not treat
    an empty dict as "no workspaces" when the backend itself failed.
    """
    try:
        out = cmux("list-workspaces", check=True)
    except (RuntimeError, FileNotFoundError) as e:
        # cmux() raises FileNotFoundError when the backend binary is absent.
        raise CmuxUnavailable(f"list-workspaces failed: {e}") from e
    names: dict[str, str] = {}
    for line in out.splitlines():
        # `list-workspaces` is `[*] workspace:<ref>  <name>  [flag]…`. The name
        # may contain spaces (`[repo] label`) and is followed by zero or more
        # bracketed status flags (`[selected]`). Capture the whole tail, then
        # strip the trailing flags — a bare `\S+` truncated `[repo] label` to
        # `[repo]`, collapsing every repo's workspaces into one dedupe group and
        # thrashing spawn/rename/dedupe every tick.
        m = re.search(r"(workspace:[\w-]+)\s+(.+)", line)
        if m:
            name = re.sub(r"(?:\s+\[[^\]]*\])+\s*$", "", m.group(2)).strip()
            names[m.group(1)] = name
    return names


def workspace_cwds(*, include_self: bool = False) -> dict[str, Path]:
    """{ref: current_directory} via `cmux rpc workspace.list` (cmux) or `limux --json list-workspaces` (limux).

    Raises `CmuxUnavailable` on nonzero rc or unparsable output, so a backend
    hiccup is not misread as an empty workspace set.

    Excludes the caller's OWN workspace (id == $CMUX_WORKSPACE_ID) by default:
    the daemon/TUI resolves *other* workspaces to switch/match against, and its
    own dashboard is never a valid focus/PR target — resolving an in-place repo
    that shares the dashboard's cwd to self makes `select-workspace` a no-op.
    Pass `include_self=True` when operating ON the current workspace (e.g.
    `cockpit close` run from inside the worktree it's tearing down).

    limux uses `--json` as a global flag (before the command), so the limux
    path bypasses the `cmux()` wrapper — `cmux("--json", ...)` would still
    work, but the global flag is clearer as a direct `run([...])` invocation.
    """
    if tool.is_limux():
        cwd_key = "cwd"
        label = "limux --json list-workspaces"
        # This path uses raw run() (not the cmux() wrapper, which which-checks the
        # binary), so guard explicitly: run() sys.exit(2)s when the binary is
        # absent — a SystemExit that neither this except nor the daemon's degrade
        # would catch, crashing the tick instead of degrading gracefully.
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
            # cmux() raises FileNotFoundError when the binary is absent.
            raise CmuxUnavailable(f"{label} failed: {e}") from e

    try:
        data = json.loads(out)
    except json.JSONDecodeError as e:
        raise CmuxUnavailable(f"{label} returned non-JSON: {e}") from e
    # cmux's env id is the workspace UUID `id`; limux's may be the `ref`, so
    # match either. Absent outside a workspace: skip nobody.
    self_id = None if include_self else tool.own_workspace_id()
    cwds: dict[str, Path] = {}
    for ws in data.get("workspaces", []):
        ref = ws.get("ref")
        if self_id and self_id in (ws.get("id"), ref):
            continue
        cwd = ws.get(cwd_key)
        if ref and cwd:
            cwds[ref] = Path(cwd)
    return cwds


@dataclass(frozen=True)
class Answer:
    """A session's latest finished turn, from cmux's `Completed in …` notification."""

    body: str
    created_at: str
    is_read: bool


def answers_by_cwd(
    notifications: Iterable[Mapping], workspaces: Iterable[Mapping]
) -> dict[Path, Answer]:
    """Newest `Completed` notification per workspace cwd. `Waiting` entries are
    cmux's idle ping, not an answer, so they never count."""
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
    """`answers_by_cwd` over the live notification and workspace lists. None
    when cmux couldn't be asked (or isn't the backend), so a failed read never
    blanks every row."""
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
    """Ports from a workspace's `listening_ports`, whose element shape cmux does
    not document: accept ints, numeric strings and `{"port": N}` objects."""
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
    """{ref: listening ports} from `cmux rpc workspace.list`. cmux only; limux
    reports no ports. Raises `CmuxUnavailable` like `workspace_cwds`."""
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
    """Fetch names and cwds in parallel."""
    with ThreadPoolExecutor(max_workers=2) as ex:
        names_fut = ex.submit(workspace_names)
        cwds_fut = ex.submit(workspace_cwds)
        return names_fut.result(), cwds_fut.result()


def workspace_is_idle(ref: str) -> bool:
    """True if the workspace has an `idle=` pill (set by the Stop hook)."""
    out = cmux("list-status", "--workspace", ref, check=False)
    return _has_pill(out.splitlines(), "idle")


# Screen text `_screen_signals_idle` treats as unambiguous evidence of a
# pending choice (a y/n permission or an `AskUserQuestion`-style numbered
# prompt) — both render as a boxed list ending in one of these, never as the
# bare composer. Their presence anywhere in the read refuses, on the same
# "when in doubt, don't" bias as `_native_claude_state`'s own ambiguity note.
# Matched casefolded: extra markers and looser matching can only refuse more.
_PENDING_SCREEN_MARKERS = (
    "enter to select",
    "esc to cancel",
    "to navigate",
    "do you want to proceed",  # y/n permission
    "would you like to proceed",  # plan approval
    "requests your input",  # MCP elicitation form
    "enter to submit",  # question form
)

# Claude Code's own insert-mode indicator, shown in the composer's border while
# it has focus. It says the composer is available for typing; it does NOT say
# the session is at rest, since a running turn keeps focus so type-ahead can be
# queued. A pending choice does take focus away, so this rules out a dialog the
# markers above might have missed — the turn axis belongs to `transcript`.
_IDLE_SCREEN_MARKER = "-- INSERT --"


def _screen_signals_idle(ref: str, cwd: Path | None = None, *, lines: int = 12) -> bool:
    """Best-effort check that `ref` is at rest, for the one case
    `reassert_idle_pills` otherwise can never reach: cmux reporting no
    `claude_code=` state for `ref` at all (see that function's docstring).

    Two independent axes, because neither source covers both:

    - **Is a turn running?** `transcript.turn_in_flight(cwd)`, where only a
      definite `False` passes. The screen cannot answer this: `-- INSERT --`
      survives a running turn, so this function returned True for a session
      reporting `claude_code=Running` — the defect `cwd` was added to fix.
    - **Is a choice pending?** The screen, unchanged. Any pending-choice marker
      refuses, the insert-mode indicator must be present (a permission prompt
      or an `AskUserQuestion` takes focus off the composer, so it disappears),
      and the prompt line must be empty.

    Never used to gate a `send` — only to decide whether *this* self-heal
    should write the pill, so a false positive costs one wrongly-early pill
    write, not a delivered message into a live confirmation.

    cmux-only (limux has no `read-screen`); fails closed on an absent cwd, an
    unreadable transcript, a read failure, a missing/renamed indicator, or an
    unexpected screen shape — the screen half is a heuristic over a third
    party's terminal chrome, and it may drift under an unrelated cmux or Claude
    Code UI change.
    """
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
    """Write `idle=` for every ref that's actually at rest but carries no
    pill. Returns the refs healed.

    The same rule `nudge_if_idle` applies at line-of-send, hoisted onto the
    fast tick so it runs *unprompted*. That distinction is the whole point:
    the pill is the durable signal and native state is the perishable one, so
    the window in which cmux still says `Idle` is the only chance to record it.
    Left to the send path, a workspace whose native state later disappears
    (cmux restart, a Claude relaunched outside cmux's wrapper) has no pill and
    no way back — permanently unreachable to `a`/`A`/nudge. Writing it while
    the evidence is still there is what makes the pill survive.

    For a ref reporting NO native state at all — cmux never registered it, or
    lost it before this ever ran — there is no `Idle` window to catch, so the
    fallback is `_screen_signals_idle`, which needs the ref's cwd to reach the
    transcript. Hence the mapping: the caller already holds one, so nothing
    here fetches its own input. It never overrides an unambiguous refusal
    (`Running`, `Needs input`) — those still wait for the ordinary `Idle`
    window like everything else.

    Deliberately only ever *writes* a pill, never clears one: a stale `idle=`
    on a now-running session is already handled by the gate's `Running` guard,
    whereas a wrongly-cleared pill would silence a reachable session. Every
    failure mode therefore costs at most one interval of a missing pill.
    """
    if not cwds:
        return []

    def _one(ref: str) -> str | None:
        lines = cmux("list-status", "--workspace", ref, check=False).splitlines()
        if _has_pill(lines, "idle") or _has_pill(lines, BLOCKED_KEY):
            return None
        native = _native_claude_state(lines)
        if native != "Idle" and not (
            native is None and _screen_signals_idle(ref, cwds[ref])
        ):
            return None
        _set_status(ref, "idle", "idle", GREY)
        return ref

    # One `list-status` subprocess per workspace, ~150ms each and mutually
    # independent — serial that is ~3.5s of a 30s tick at fleet scale. The
    # no-native-state fallback pays a local transcript read and, only past it,
    # a second `read-screen` round-trip. That case is NOT rare — 20 of 22
    # workspaces reported no native state when this was measured — but the
    # transcript read is a file glob, and most of those already carry a pill
    # and return above before either.
    with ThreadPoolExecutor(max_workers=min(8, len(cwds))) as pool:
        return [r for r in pool.map(_one, cwds) if r]


def blocked_reasons(cwds: Mapping[str, Path]) -> dict[str, str]:
    """`{ref: value}` of every workspace's `blocked=` pill: what its open dialog
    waits on (`permission`, `question`, `plan`). Refs with no pill are absent.
    Display-only; the gate reads the key itself (`_idle_skip_reason`)."""
    if not cwds:
        return {}

    def _one(ref: str) -> tuple[str, str | None]:
        lines = cmux("list-status", "--workspace", ref, check=False).splitlines()
        return ref, _pill_value(lines, BLOCKED_KEY)

    # ponytail: a second list-status per ref beside reassert_idle_pills'; share
    # one read if the fast tick's cmux time starts to matter.
    with ThreadPoolExecutor(max_workers=min(8, len(cwds))) as pool:
        return {ref: v for ref, v in pool.map(_one, cwds) if v}


def find_cockpit_workspaces(
    prs: list[PR],
    wts: list[Worktree],
    *,
    names: dict[str, str] | None = None,
    cwds: dict[str, Path] | None = None,
) -> dict[str, tuple[PR, Worktree]]:
    """Match cmux workspaces to (PR, Worktree) by cwd → wt → branch → PR.

    Path-first matching catches workspaces whose name doesn't match the worktree
    dir (e.g. ticket-named workspaces rooted in a feature worktree). Falls back
    to name match. Returns {ref: (PR, Worktree)}.
    """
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
        if pr is None:
            continue
        out[ref] = (pr, wt)
    return out


def _pr_pill(p: dict) -> tuple[str, str, str]:
    """`pr` kind → the PR-identity pill, with CI as a trailing glyph.

    Unknown status falls back to grey. A pill carries exactly one colour, so a
    CI that isn't passing takes it: red `✗` is the actionable half of the line,
    and a green "open" saying nothing about a broken build is the reading this
    replaces. A passing or absent CI leaves GitHub's colour language alone.
    """
    icon, color = PR_STATUS_STYLE.get(p["status"], ("🔀", GREY))
    ci = str(p.get("ci") or "")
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
    # The four `ci_*` kinds join `draft` and `state` as footer-only: the `pr`
    # pill below already names draftness, MERGED/CLOSED and CI, so rendering any
    # of them here would print the same fact twice on one card. All six stay
    # emitted by decide_pills — the footer renders them, and `state` is besides
    # load-bearing for merged-but-dirty workspaces, where autoclose is blocked
    # and a non-OPEN PR persists in `ctx.prs` across cycles.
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
    """(key, value, color) tuples for cmux set-status. Maps decide_pills output.

    When `self_user` is given and `pr.author` differs, prepends an `owner` pill
    so coworker-owned PRs are visible in the sidebar. Prepended so reversed
    set-order in `apply_pills` places it at the bottom of the visual stack.

    `pref` carries the daemon-resolved mute state; pure consumer — does not
    load it. See cycle.py for the single-authority pref load.
    """
    out: list[tuple[str, str, str]] = []
    if self_user and pr.author and pr.author != self_user:
        out.append((OWNER_KEY, f"{OWNER_ICON} @{pr.author}", BLUE))
    for p in decide_pills(pr, wt, pref):
        renderer = _CMUX_RENDERERS.get(p["kind"])
        if renderer is None:
            continue
        tup = renderer(p)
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
    """Idempotently sync cmux pills; return the desired snapshot for diffing.

    cmux ordering rule: new pills prepend; re-setting an existing key keeps its
    slot. To force a deterministic order — and push cmux's own `claude_code`
    pill (e.g. "Needs input") to the bottom — clear all our keys first, then
    re-set in reverse display order. The `idle=` pill is owned by
    `cockpit mod` (the mod's session-state hooks) — not touched here.
    """
    desired = tuple(status_pills(pr, wt, self_user, pref))
    _clear_pr_pill_keys(ref)
    for key, value, color in reversed(desired):
        _set_status(ref, key, value, color)

    return frozenset(desired)


_PR_PILL_CLEAR_KEYS = [*ACTIONABLE_KEYS, COCKPIT_KEY, OWNER_KEY, PR_KEY]


def _clear_pr_pill_keys(ref: str) -> None:
    """Clear every PR-derived pill key from workspace `ref` in parallel."""
    with ThreadPoolExecutor(max_workers=len(_PR_PILL_CLEAR_KEYS)) as ex:
        for f in [ex.submit(_clear_status, ref, k) for k in _PR_PILL_CLEAR_KEYS]:
            f.result()


def clear_pr_pills(ref: str) -> None:
    """Remove all PR pills from workspace `ref`, leaving no PR marker on the card.

    Used when a merged/closed PR's branch has been reused for new local work
    (`cycle._is_reused_branch_merge`): the stale merged pill is cleared so the
    card shows no PR until a new one is opened. Same key set `apply_pills`
    clears, with nothing re-set.
    """
    _clear_pr_pill_keys(ref)


def select_workspace(ref: str, *, check: bool = False) -> str:
    """Switch the active cmux workspace to `ref`.

    The verb is `select-workspace` (a stable legacy alias for `workspace
    select`), NOT `focus` — `cmux focus` is not a command and exits nonzero,
    which `check=False` would silently swallow. Centralised here so the TUI's
    `f`/Enter/double-click focus actions all use the one correct verb.
    """
    return cmux("select-workspace", "--workspace", ref, check=check)


# Workspace UUIDs cockpit itself just closed, each with a monotonic deadline.
# `workspace.closed` says nothing about *who* closed a workspace, and cockpit
# closes them for four reasons that are explicitly NOT teardown: `h`/park
# ("parking is not teardown"), a trailing-fold anchor dissolve, the dead-cwd
# sweep, and teardown's own trailing close. Without this ledger the TUI's
# close-event handler would read cockpit's own park as a user gesture and tear
# down every worktree in the parked repo.
_SELF_CLOSE_TTL_SECONDS = 120.0
_self_closed: dict[str, float] = {}
_self_closed_lock = threading.Lock()


def _note_self_close(short_or_ref: str) -> None:
    """Record the UUID behind `short_or_ref` so the close event can be filtered.

    Resolved *before* the close, while the workspace is still listable. Keyed by
    UUID rather than cwd because a `use_worktree: false` repo can host several
    workspaces rooted at one checkout, and cockpit closing one of them must not
    swallow the user's close of its neighbour. cmux-only — limux has no event
    stream, so there is nothing to filter and nothing to pay for.
    """
    if not tool.is_cmux():
        return
    try:
        data = json.loads(cmux("rpc", "workspace.list", "{}", check=True))
    except (RuntimeError, FileNotFoundError, json.JSONDecodeError):
        # Unresolvable: the close still happens, it just isn't filtered. The
        # handler's own blockers gate is the backstop.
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
    """True when cockpit itself closed `workspace_id`. Consumes the record.

    Consuming matters: a workspace id is unique per workspace, so one recorded
    close answers for exactly one event — leaving it would let a *later* user
    close of a re-created workspace inherit the same id's suppression.
    """
    now = time.monotonic()
    with _self_closed_lock:
        for wsid, deadline in list(_self_closed.items()):
            if deadline <= now:
                del _self_closed[wsid]
        return _self_closed.pop(workspace_id, None) is not None


def cmux_close_workspace_best_effort(short_or_ref: str) -> bool:
    """Close the workspace identified by name or ref.

    Returns True if the workspace no longer appears in `cmux list-workspaces`.

    Every cockpit-initiated close funnels through here, which is why the
    self-close ledger is recorded here too rather than at each call site — a new
    close path gets the filtering for free.

    This is the *smaller* of cockpit's two destructive primitives, and the
    distinction is the one people get wrong: this closes a session and touches
    nothing on disk, so pressing `f` gets it back. Removing a worktree or a
    branch is `teardown`, which calls this as its first step. See AGENTS.md's
    "Two destructive primitives" rule.
    """
    _note_self_close(short_or_ref)
    cmux("close-workspace", "--workspace", short_or_ref, check=False)
    if not _workspace_listed(short_or_ref):
        return True
    # cmux 0.65 refuses to close a workspace with a live process
    # (confirmation_required) unless `--force`; older cmux rejects the flag,
    # so it is only a retry. Every caller has already run its own safety gate.
    cmux("close-workspace", "--workspace", short_or_ref, "--force", check=False)
    # `--force` returns before the process dies, so the workspace lingers in
    # the listing for a moment; an immediate check aborts teardown.
    deadline = time.monotonic() + _FORCE_CLOSE_TIMEOUT_SECONDS
    while _workspace_listed(short_or_ref):
        if time.monotonic() >= deadline:
            return False
        time.sleep(_FORCE_CLOSE_POLL_SECONDS)
    return True


_FORCE_CLOSE_TIMEOUT_SECONDS = 5.0
_FORCE_CLOSE_POLL_SECONDS = 0.25


def _workspace_listed(short_or_ref: str) -> bool:
    # Token match: a substring test reads `workspace:1` as present while
    # `workspace:10` is.
    return short_or_ref in cmux("list-workspaces", check=False).split()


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
    """Spawn the tracked cmux workspace for a PR; apply pills, log to stdout.

    `strip_env` and `deny` pass through to `claude_command`. `seed=False` starts
    the session without the PR prompt; a configured `skills.session` still runs.
    `actor` names who asked, for the action log."""
    if dry:
        print(f"  [dry] spawn {wt.short}  #{pr.number}  cwd={wt.path}", flush=True)
        for key, value, _ in status_pills(pr, wt, self_user, pref):
            print(f"  [dry]   pill {key}={value}", flush=True)
        return None
    if _refuse_without_mod(wt.short):
        return None
    resume = transcript.has_conversation(wt.path)
    launch = split_for_launch(build_pr_prompt(pr) if seed else None, resume=resume)
    ref = spawn_workspace(
        wt.workspace_name,
        wt.path,
        claude_command(
            launch.initial,
            strip_env=strip_env,
            deny=deny,
            review=not pr.mine,
            resume=resume,
            set_env=launch.env,
        ),
    )
    if ref is None:
        print(
            f"  warn: could not resolve new workspace ref for {wt.short}",
            file=sys.stderr,
            flush=True,
        )
        return None
    _record_attach(
        ref,
        wt,
        actor=actor,
        resumed=resume,
        prompted=bool(launch.initial or launch.queued),
    )
    _deliver_launch(ref, launch, sidebar_color, wt.short)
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
    """Spawn an orphan-worktree workspace (no PR); apply orphan + WIP pills.

    `review` is required: an orphan carries no PR to say whose tree it is, so
    the caller must decide (`gh.head_is_foreign`). `seed=False` starts the
    session without the orphan prompt, and `actor` names who asked, as in
    `spawn_pr_workspace`."""
    if dry:
        print(f"  [dry] orphan spawn {wt.short}  cwd={wt.path}", flush=True)
        return None
    if _refuse_without_mod(wt.short):
        return None
    resume = transcript.has_conversation(wt.path)
    launch = split_for_launch(build_orphan_prompt(wt) if seed else None, resume=resume)
    ref = spawn_workspace(
        wt.workspace_name,
        wt.path,
        claude_command(
            launch.initial,
            strip_env=strip_env,
            deny=deny,
            resume=resume,
            review=review,
            set_env=launch.env,
        ),
    )
    if ref is None:
        print(
            f"  warn: could not resolve orphan workspace ref for {wt.short}",
            file=sys.stderr,
            flush=True,
        )
        return None
    _record_attach(
        ref,
        wt,
        actor=actor,
        resumed=resume,
        prompted=bool(launch.initial or launch.queued),
    )
    _deliver_launch(ref, launch, sidebar_color, wt.short)
    _set_status(ref, ORPHAN_KEY, ORPHAN_ICON, ORANGE)
    apply_wip_pill(ref, wt.dirty_count)
    print(
        f"  {verb('resumed' if resume else 'spawned')} {bold(wt.short)} ({ref})  {dim(f'orphan branch={wt.branch}')}",
        flush=True,
    )
    return ref


def close_gone_cwd_workspaces(*, dry: bool = False) -> list[str]:
    """Close cmux workspaces whose cwd no longer exists on disk; returns refs closed.

    A worktree can be removed externally (manual `git worktree remove`, an
    autoclose pass that crashed before closing the workspace, sync tools)
    without taking its cmux workspace with it. The workspace becomes unusable
    because its processes have no cwd. Close it.
    """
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
