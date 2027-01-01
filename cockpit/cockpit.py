"""cockpit: the reconcile-loop daemon for PRs ↔ cmux workspaces.

Per cycle, for every repo registered in $COCKPIT_HOME/config.json:
  1. fetch relevant PRs (mine + coworker-PRs with local worktrees)
  2. refresh status pills on existing tracked workspaces
  3. spawn workspaces for PRs that have a worktree but no workspace
  4. close duplicate workspaces (same name, or same worktree under different name)
  5. close workspaces whose branch's PR is no longer open
  6. mark orphan worktrees (mine, no PR) with an orphan pill
  7. write a PR cache snapshot under $COCKPIT_HOME/cache
  8. autoclean merged worktrees + workspaces (clean + no unlanded only)

Modes:
  --watch         long-running daemon (Textual TUI); SIGUSR1 kicks a cycle
  --setup         re-run the cockpit mod's settings entry, then exit
  --watch --setup run setup, then the daemon

Sibling entry points (each script does one job):
  cockpit/mod_cmd.py  `cockpit mod` — the cockpit mod's CLI half
  cockpit/spawn.py    `cockpit new` — create worktree + workspace

Failure policy: each cycle MUST exit 0 even on GitHub API errors. Errors go to
stderr (visible in the watch TUI log); the next cycle retries.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import os
import sys
import time
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from cockpit.lib import deliver, diff_comments, transcript
from cockpit.lib.cache import (
    delivered_ticket_ids,
    drop_legacy_cwd_cells,
    republish_pr_caches_from_disk,
    stamp_inbox_in_flight,
    write_diff_comments_cache,
    write_git_state_cache,
    write_held_by_cache,
    write_ports_cache,
    write_session_answer_cache,
    write_session_wait_cache,
    write_worktree_cost_cache,
)
from cockpit.lib.cmux import (
    MOD_REQUIRED_MSG,
    CmuxUnavailable,
    apply_color,
    blocked_reasons,
    latest_answers,
    mod_missing_for_spawn,
    nudge_if_idle,
    owned_refs,
    reassert_idle_pills,
    reconcile_workspace_names,
    workspace_ports,
    workspace_state,
)
from cockpit.lib.cmux_config import disable_native_pr_row
from cockpit.lib.config import (
    claude_integration_present,
    ensure_state_dirs,
    load_config,
    migrate_claude_integration,
    teardown_claude_integration,
)
from cockpit.lib.daemon import reassert_pidfile
from cockpit.lib.gh import gh_self_user, require_gh
from cockpit.lib.git import Worktree, require_git, worktrees
from cockpit.lib.preflight import preflight, preflight_daemon_checks
from cockpit.lib.tool import is_cmux, own_workspace_id
from cockpit.orchestrators.cycle import cycle_all, restore_trailing_folds
from cockpit.orchestrators.ticket_inbox import active_ids as active_ticket_ids

DEFAULT_SLOW_POLL_SECS = 300
DEFAULT_FAST_POLL_SECS = 30
MIN_POLL_SECS = 5
CELL_WRITE_WORKERS = 8  # bounds concurrent git subprocesses in the fast tick
DIFF_COMMENTS_NUDGE = "/cockpit-diff apply"


def _build_state(dry: bool = False) -> dict:
    return {"self_user": None, "pr_cache": {}, "pill_state": {}, "dry": dry}


def _once_with(
    state: dict,
    on_repo_done: Callable[[], None] | None = None,
    only_repo: str | None = None,
    on_progress: Callable[[str], None] | None = None,
) -> None:
    cfg = load_config()
    self_user = state.get("self_user") or gh_self_user()
    state["self_user"] = self_user
    cycle_all(
        cfg,
        self_user,
        dry=bool(state.get("dry", False)),
        pr_cache=state["pr_cache"],
        pill_state=state["pill_state"],
        on_repo_done=on_repo_done,
        only_repo=only_repo,
        on_progress=on_progress,
    )


def _tint_repo_workspaces(
    repo_entry: dict, repo_path: Path, wts: list, cwds: dict, pill_state: dict
) -> None:
    color = repo_entry.get("sidebar_color")
    if not color:
        return
    apply_color(owned_refs(cwds, repo_path, wts), color, pill_state)


def _write_diff_comment_cells(
    repo_path: Path, wts: list[Worktree]
) -> dict[Path, list[diff_comments.Comment]]:
    repo_root = str(repo_path.resolve())
    by_root = diff_comments.pending_by_root(
        {repo_root} | {str(wt.path.resolve()) for wt in wts}
    )
    found: dict[Path, list[diff_comments.Comment]] = {}
    for wt in wts:
        wt_root = str(wt.path.resolve())
        pend = list(by_root.get(wt_root, []))
        if wt_root != repo_root:
            pend += by_root.get(repo_root, [])
        write_diff_comments_cache(wt.path, len(pend))
        if pend:
            found[wt.path] = pend
    return found


def _nudge_diff_comments(
    found: dict, cwds: dict[str, Path], pill_state: dict, *, dry: bool
) -> list[str]:
    # No pref_key on purpose: mute/snooze must not swallow the user's own notes.
    # Dedup is on the comment-id set, recorded only once the session takes the queued entry.
    sent = []
    for path, pend in found.items():
        ref = next((r for r, cwd in cwds.items() if cwd.resolve() == path), None)
        if ref is None:
            continue
        key = f"diff-comments:{path}"
        ids = tuple(sorted(c.id for c in pend))
        if pill_state.get(key) == ids:
            continue

        def _record(key: str = key, ids: tuple = ids) -> None:
            pill_state[key] = ids

        if nudge_if_idle(
            ref,
            DIFF_COMMENTS_NUDGE,
            dry=dry,
            tag="diff-comments",
            on_delivered=_record,
        ):
            sent.append(ref)
    return sent


def _write_worktree_cells(wts: Iterable[Worktree]) -> None:
    wts = list(wts)

    def _one(wt: Worktree) -> None:
        write_git_state_cache(wt.path, wt.repo_name, wt.sidebar_tag, wt.sidebar_color)
        write_worktree_cost_cache(wt.path)

    if len(wts) <= 1:
        for wt in wts:
            _one(wt)
        return
    with ThreadPoolExecutor(max_workers=min(CELL_WRITE_WORKERS, len(wts))) as pool:
        list(pool.map(_one, wts))


def _write_session_wait_cells(wts: Iterable[Worktree], cwds: dict[str, Path]) -> None:
    reasons = blocked_reasons(cwds)
    by_cwd = {cwds[ref].resolve(): v for ref, v in reasons.items()}
    for wt in wts:
        write_session_wait_cache(wt.path, by_cwd.get(wt.path.resolve(), ""))


def _write_session_answer_cells(wts: Iterable[Worktree]) -> None:
    answers = latest_answers()
    if answers is None:
        return
    by_cwd = {p.resolve(): a for p, a in answers.items()}
    for wt in wts:
        a = by_cwd.get(wt.path.resolve())
        if a is None:
            write_session_answer_cache(wt.path, "", "")
        else:
            write_session_answer_cache(
                wt.path, a.body, f"{'read' if a.is_read else 'unread'} {a.created_at}"
            )


def _write_ports_cells(
    wts: Iterable[Worktree], cwds: dict[str, Path], ports: dict[str, list[int]]
) -> None:
    by_cwd: dict[Path, set[int]] = {}
    for ref, cwd in cwds.items():
        by_cwd.setdefault(cwd.resolve(), set()).update(ports.get(ref, ()))
    for wt in wts:
        write_ports_cache(wt.path, sorted(by_cwd.get(wt.path.resolve(), ())))


# A hold appears or clears up to this late, since transcripts are rescanned at most this often.
_HELD_BY_TTL_SECONDS = 120.0
_held_by_sessions: tuple[float, dict[str, list[Path]]] | None = None


def _cached_session_cwds() -> dict[str, list[Path]] | None:
    global _held_by_sessions
    now = time.monotonic()
    if (
        _held_by_sessions is not None
        and now - _held_by_sessions[0] < _HELD_BY_TTL_SECONDS
    ):
        return _held_by_sessions[1]
    sessions = transcript.session_cwds()
    if sessions is not None:
        _held_by_sessions = (now, sessions)
    return sessions


def _write_held_by_cells(wts: Iterable[Worktree], cwds: dict[str, Path]) -> None:
    """Write each worktree's `held-by` cell. Transcripts are read only when
    some worktree has no workspace at its path; an unreadable projects dir
    writes nothing, so a read failure never clears a hold."""
    wts = list(wts)
    covered = {c.resolve() for c in cwds.values()}
    bare = {wt.path for wt in wts if wt.path.resolve() not in covered}
    sessions = _cached_session_cwds() if bare else {}
    if sessions is None:
        return
    for wt in wts:
        host = (
            transcript.held_by(wt.path, sessions, cwds.values())
            if wt.path in bare
            else None
        )
        write_held_by_cache(wt.path, str(host) if host else "")


def _fast_tick(state: dict) -> None:
    reassert_pidfile()
    cfg = load_config()
    pill_state = state.setdefault("pill_state", {})
    dry = state.get("dry", False)
    try:
        names, cwds = workspace_state()
    except CmuxUnavailable:
        names, cwds = {}, {}
    pending: list[Worktree] = []
    notes: dict[Path, list[diff_comments.Comment]] = {}
    for repo_entry in cfg.get("repos", []):
        repo_path = Path(os.path.expanduser(repo_entry["path"]))
        if not repo_path.is_dir():
            continue
        try:
            wts = worktrees(
                repo_path,
                repo_entry.get("branch_prefix", ""),
                repo_entry.get("name", ""),
                repo_entry.get("sidebar_tag", ""),
                repo_entry.get("sidebar_color") or "",
            )
        except (RuntimeError, OSError):
            continue
        pending.extend(wts)
        notes.update(_write_diff_comment_cells(repo_path, wts))
        # rename/recolour touch live workspaces, which --dry promises not to do
        if cwds and not dry:
            reconcile_workspace_names(names, cwds, wts)
            _tint_repo_workspaces(repo_entry, repo_path, wts, cwds, pill_state)
    if not dry:
        restore_trailing_folds(pill_state)
        for ref in reassert_idle_pills(cwds):
            print(f"  idle pill re-asserted for {ref}", flush=True)
    # after the idle re-assert: that is what makes a resting session reachable;
    # before the diff nudge, so a confirmed delivery records its ids and a pruned entry frees its ref
    deliver.confirm()
    if not dry:
        for path in deliver.prune_expired():
            print(f"  delivery expired unsent: {path.parent.name}", flush=True)
    for ref in _nudge_diff_comments(notes, cwds, pill_state, dry=dry):
        print(f"  diff comments queued for {ref}", flush=True)
    _write_worktree_cells(pending)
    # Once per run: cells under the pre-hash worktree key are orphaned.
    if not state.get("dry") and not state.get("legacy_cells_swept"):
        state["legacy_cells_swept"] = True
        if gone := drop_legacy_cwd_cells(wt.path for wt in pending):
            print(f"  dropped {len(gone)} legacy flat cells", flush=True)
    _write_session_wait_cells(pending, cwds)
    _write_held_by_cells(pending, cwds)
    _write_session_answer_cells(pending)
    if cwds:
        with contextlib.suppress(CmuxUnavailable):
            _write_ports_cells(pending, cwds, workspace_ports())
    republish_pr_caches_from_disk({str(wt.path): wt.branch for wt in pending})
    stamp_inbox_in_flight(
        active_ticket_ids((wt.branch for wt in pending), delivered_ticket_ids())
    )


def _watch(state: dict, watch_secs: int, fast_secs: int) -> int:
    if not sys.stdout.isatty():
        print(
            "cockpit watch requires a terminal (TTY); run it in a terminal "
            "or cmux/tmux tab.",
            file=sys.stderr,
        )
        return 2

    from cockpit.lib.daemon import claim_pidfile
    from cockpit.tui.app import CockpitApp

    claim_pidfile()  # exits 1 if a live daemon already holds it

    def _slow(
        on_repo_done: Callable[[], None] | None = None,
        only_repo: str | None = None,
        on_progress: Callable[[str], None] | None = None,
    ) -> None:
        _once_with(state, on_repo_done, only_repo, on_progress)

    app = CockpitApp(
        slow_tick=_slow,
        fast_tick=lambda: _fast_tick(state),
        slow_secs=watch_secs,
        fast_secs=fast_secs,
        self_ws=own_workspace_id(),
        dry=bool(state.get("dry", False)),
    )
    # Own loop, not asyncio.run(): its shutdown joins the default executor for up to
    # 300s when `q` lands while a tick is blocked in a subprocess.
    loop = asyncio.new_event_loop()
    app.run(loop=loop)
    rc = app.return_code or 0
    sys.stdout.flush()
    sys.stderr.flush()
    # hard exit: interpreter-exit would join the abandoned worker thread
    os._exit(rc)


def _report_backend() -> None:
    from cockpit.lib.tool import resolve_tool

    tool = resolve_tool()
    if tool == "none":
        print(
            "workspace backend: none — cache-only mode (TUI + statusline work, "
            "workspace spawning disabled). Install cmux: `brew install --cask cmux`."
        )
    else:
        print(f"workspace backend: {tool}")


def _run_setup(args: argparse.Namespace) -> None:
    if args.reset:
        teardown_claude_integration()
        print("reset: cleared prior setup — configuring fresh.")
    migrate_claude_integration()
    if is_cmux():
        disable_native_pr_row()
    _report_backend()


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument(
        "--watch",
        action="store_true",
        help="Run as a daemon. Tick rates come from config "
        "(slow_poll_interval_seconds + fast_poll_interval_seconds).",
    )
    p.add_argument(
        "--setup",
        action="store_true",
        help="Re-run setup (the cockpit mod's ~/.claude/settings.json entry), "
        "then exit, or with --watch start the daemon.",
    )
    p.add_argument(
        "--reset",
        action="store_true",
        help="With --setup: undo prior cockpit ~/.claude writes, then set up "
        "fresh. Leaves your ~/.config/cockpit config in place.",
    )
    p.add_argument(
        "--dry",
        action="store_true",
        help="With --watch: decide and print, but never act. No teardown, "
        "autoclose, spawn, nudge, tracker write, PR-cache write, or cmux "
        "rename/recolour, and the row keys that reach outside (n/f/h/a) refuse. "
        "Reads still happen. Intended for ./dev.sh, which pairs it with "
        "tool=none and a sandbox COCKPIT_HOME; the table then renders from "
        "seeded cache only.",
    )
    return p


def main(argv: list[str] | None = None) -> int:
    p = build_parser()
    args = p.parse_args(argv)
    if not (args.watch or args.setup):
        p.error("one of the arguments --watch --setup is required")

    require_git()
    require_gh()
    ensure_state_dirs()
    preflight(load_config(), for_setup=args.setup)

    if args.setup:
        _run_setup(args)
        if not args.watch:
            return 0
        # Setup may have just installed the backend, so the daemon-only checks
        # preflight skipped for setup run now.
        preflight_daemon_checks(load_config())

    # re-assert an existing integration (and migrate a pre-mod one), but never install uninvited;
    # not under --dry, which would point the real settings.json at this worktree's mod and .venv python
    if not args.dry and claude_integration_present():
        migrate_claude_integration()
    if mod_missing_for_spawn():
        print(
            f"warn: {MOD_REQUIRED_MSG}; spawns are refused until then.",
            file=sys.stderr,
        )
    elif not args.dry and not claude_integration_present():
        print(
            "tip: run `cockpit setup` to load the cockpit mod into Claude "
            "Code (footer, idle pills, /cockpit-new /cockpit-close).",
            file=sys.stderr,
        )
    cfg = load_config()
    slow_secs = int(cfg.get("slow_poll_interval_seconds", DEFAULT_SLOW_POLL_SECS))
    fast_secs = int(cfg.get("fast_poll_interval_seconds", DEFAULT_FAST_POLL_SECS))
    if slow_secs < MIN_POLL_SECS:
        print(
            f"config slow_poll_interval_seconds must be >= {MIN_POLL_SECS}",
            file=sys.stderr,
        )
        return 2
    if fast_secs < 0 or (0 < fast_secs < MIN_POLL_SECS):
        print(
            f"config fast_poll_interval_seconds must be 0 (disable) or >= {MIN_POLL_SECS}",
            file=sys.stderr,
        )
        return 2
    return _watch(_build_state(args.dry), slow_secs, fast_secs)


if __name__ == "__main__":
    sys.exit(main())
