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
  --setup         re-run statusLine + Claude Code hooks/commands setup, then exit
  --watch --setup run setup, then the daemon

Sibling entry points (each script does one job):
  cockpit/statusline.py   statusLine shim — pipes Claude Code's stdin to cship
  cockpit/spawn.py    `cockpit new` — create worktree + workspace

Failure policy: each cycle MUST exit 0 even on GitHub API errors. Errors go to
stderr (visible in the watch TUI log); the next cycle retries.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import os
import shutil
import subprocess
import sys
import time
from collections.abc import Callable, Iterable, Mapping
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from cockpit.lib import ask_queue, diff_comments, seed_queue, transcript
from cockpit.lib.cache import (
    delivered_ticket_ids,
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
    CmuxUnavailable,
    blocked_reasons,
    latest_answers,
    nudge_if_idle,
    reassert_idle_pills,
    reconcile_workspace_names,
    set_workspace_color,
    workspace_ports,
    workspace_state,
)
from cockpit.lib.cmux_config import disable_native_pr_row
from cockpit.lib.config import (
    claude_integration_present,
    ensure_state_dirs,
    install_claude_commands,
    install_claude_hooks,
    install_cship_default_config,
    install_cship_statusline_if_configured,
    install_starship_default_config,
    load_config,
    repin_interpreter_if_stale,
    save_config_value,
    stable_python,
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

# Fan-out for the fast tick's per-worktree cell writes. Bounded well below the
# worktree count so a large fleet can't spawn its whole census of `git`
# subprocesses at once — the process-table churn is the cost being avoided,
# not the wall clock alone.
CELL_WRITE_WORKERS = 8

# Slow + fast tick bodies are lock-free; the only caller is the TUI
# (`cockpit.tui.app`), which serializes them under its own lock so it can tell
# "running" (holds the lock) from "waiting" (blocked on it) for the header.


def _build_state(dry: bool = False) -> dict:
    return {
        "self_user": None,
        "pr_cache": {},
        "pill_state": {},
        "dry": dry,
    }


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
    repo_entry: dict,
    repo_path: Path,
    wts: list,
    cwds: dict,
    pill_state: dict,
) -> None:
    """Fast-tick counterpart to `cycle._apply_repo_colors`: tint this repo's
    workspaces to its `sidebar_color`, deduped in `pill_state` under
    `color:<ref>` (the same key + persistent dict the slow tick uses, so the two
    never re-apply each other's work). A freshly spawned workspace lands on
    cmux's auto colour until it's tinted; running here — not just on the slow
    tick — closes that window to ~30s, mirroring the name reconcile.

    No-op without a `sidebar_color` or a cmux backend (`set_workspace_color`
    no-ops on limux/none). Ownership is cwd→path, matching `_repo_owned_refs`.
    """
    color = repo_entry.get("sidebar_color")
    if not color:
        return
    roots = {repo_path.resolve()} | {wt.path.resolve() for wt in wts}
    for ref, cwd in cwds.items():
        resolved = cwd.resolve()
        if not any(parent in roots for parent in (resolved, *resolved.parents)):
            continue
        if pill_state.get(f"color:{ref}") == color:
            continue
        set_workspace_color(ref, color)
        pill_state[f"color:{ref}"] = color


def _write_diff_comment_cells(
    repo_path: Path, wts: list[Worktree]
) -> dict[Path, list[diff_comments.Comment]]:
    """Write the `diff-comments` cell for every worktree of one repo, and return
    what it found so the nudge pass doesn't re-glob the store.

    One glob of cmux's local diff-comment store via `pending_by_root`, batched at
    repo granularity — the two-candidate-root lookup (a worktree's own toplevel,
    or the main checkout it was cut from) done once per repo instead of once per
    worktree.

    Local disk only, like the git-state cells below — not gated on `--dry`.
    Advisory as a *cell*: it exists for the 📝 column. The returned lists are not
    advisory, since `_nudge_diff_comments` keys its dedup on the ids in them.
    """
    repo_root = str(repo_path.resolve())
    roots = {repo_root} | {str(wt.path.resolve()) for wt in wts}
    by_root = diff_comments.pending_by_root(roots)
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


# What a session is told when notes are waiting on its worktree. The bundled
# `/cockpit-diff` command carries the actual procedure (read, address, ack), so the
# line stays one short invocation rather than a paragraph re-stating it here.
DIFF_COMMENTS_NUDGE = "/cockpit-diff apply"


def _nudge_diff_comments(
    found: dict[Path, list[diff_comments.Comment]],
    cwds: dict[str, Path],
    pill_state: dict,
    *,
    dry: bool,
) -> list[str]:
    """Tell a session that review notes are waiting on its own worktree.

    This is the only *automatic* send that isn't about a PR, and it earns that
    the same way the PR nudge does — it is **derived from real state**, not a
    canned message on a key (the reason the `N` key was removed): a note exists,
    in this exact worktree, addressed to the session sitting in it. The comments
    are line-anchored to files only that session has, so unlike a PR nudge there
    is no other workspace it could sensibly go to.

    **Deliberately no `pref_key`, so mute and snooze do not silence it.** Those
    mean "stop telling me about this PR"; a diff note is something the user just
    *wrote*, and dropping it would discard their own input rather than suppress
    cockpit's. Same reasoning as `a` and `broadcast`, which also pass none. Every
    other guard in `nudge_if_idle` still applies, so a mid-turn session is never
    interrupted.

    **Dedup is on the comment ids, not on "did we nudge this worktree".** Keying
    on the worktree alone would either fire every 30s until the agent acked, or
    fire once and silently swallow every note written afterwards. Keying on the
    id set means a nudge per *batch of notes*: an agent that reads them and never
    runs `--ack` is not re-nudged (the ids are unchanged and the 📝 column still
    shows them), while a note added afterwards changes the set and does send.
    The record only lands on a send the gate accepted, so a refusal retries on
    the next tick — the same rule `a` used for marking delivered.
    """
    sent = []
    for path, pend in found.items():
        ref = next((r for r, cwd in cwds.items() if cwd.resolve() == path), None)
        if ref is None:
            continue
        key = f"diff-comments:{path}"
        ids = tuple(sorted(c.id for c in pend))
        if pill_state.get(key) == ids:
            continue
        if nudge_if_idle(ref, DIFF_COMMENTS_NUDGE, dry=dry, tag="diff-comments"):
            pill_state[key] = ids
            sent.append(ref)
    return sent


def _drain_seed_queue(live_refs: set[str], *, dry: bool) -> list[str]:
    """Re-deliver seed prompts a spawn could not hand to a booting composer.

    The daemon's **third** automatic send, and the only one that is a *retry*
    rather than a new message: the body was already requested by the user (they
    spawned the workspace), `cmux.deliver_followup` proved it never landed, and
    `lib/seed_queue.py` kept it. It clears the same bar as the other two — the
    send is derived from state, not canned, and there is exactly one workspace
    it could go to, the one named in the marker.

    `nudge_if_idle` is the whole point of deferring it here rather than
    retrying harder inside the spawn: it only fires at a moment the session
    provably accepts input, which is the condition that was missing when the
    body was first typed. No `pref_key` — mute and snooze mean "stop telling me
    about this PR", and this is the user's own first-turn prompt, so suppressing
    it would discard their input the way it would for `a` or a diff note.

    A marker is retired only on a send the gate ACCEPTED. Under `dry` an
    eligible workspace returns False from `nudge_if_idle` (it sent nothing), so
    the queue survives a dry run for free — no second `dry` branch here.
    """
    for path in seed_queue.prune_stale():
        print(f"  seed prompt expired unsent: {path.name}", flush=True)
    sent = []
    for path, req in seed_queue.iter_pending():
        # A workspace closed before it ever came to rest takes its body with
        # it; there is nothing left to deliver to and the ref may be reused.
        if req.ref not in live_refs:
            seed_queue.pop(path)
            print(f"  seed prompt dropped, workspace gone: {req.ref}", flush=True)
            continue
        if nudge_if_idle(req.ref, req.text, dry=dry, tag="seed-retry"):
            seed_queue.pop(path)
            sent.append(req.ref)
    return sent


def _drain_ask_queue(cwds: Mapping[str, Path], *, dry: bool) -> list[str]:
    """Deliver `a`/`A` lines a busy session refused (`lib/ask_queue.py`).

    Not a fourth automatic send: like the seed retry it carries no text of
    cockpit's own — the user typed the line and chose the workspace, and this
    only picks the moment, through the same gate `a` would have used. No
    `pref_key` for the same reason `a` has none.

    Runs after `_drain_seed_queue`, so a fresh workspace's first-turn body lands
    before anything typed at it. Dropped unsent when the ref is gone *or* now
    sits at a different cwd, since cmux reuses refs. Retired only on an
    accepted send, so a dry run keeps the queue.
    """
    for path in ask_queue.prune_stale():
        print(f"  queued ask expired unsent: {path.name}", flush=True)
    sent = []
    for path, req in ask_queue.iter_pending():
        live = cwds.get(req.ref)
        if live is None or (req.cwd and Path(live).resolve() != Path(req.cwd)):
            ask_queue.pop(path)
            print(f"  queued ask dropped, workspace gone: {req.ref}", flush=True)
            continue
        if nudge_if_idle(req.ref, req.text, dry=dry, tag="ask-queued"):
            ask_queue.pop(path)
            sent.append(req.ref)
    return sent


def _write_worktree_cells(wts: Iterable[Worktree]) -> None:
    """Write the two per-worktree flat cells for every worktree, concurrently.

    Each worktree costs four `git` subprocesses (branch, status, ahead, behind)
    plus a scan of its Claude project dir, and every one of those is independent
    of every other worktree's. Serially that is ~48ms x N, which at a 30-worktree
    fleet is ~1.5s of the fast tick spent waiting on `fork`/`exec` — measured, and
    the dominant term. Both writers touch only cwd-keyed paths under
    `FLAT_CACHE_DIR`, so there is no shared state to guard.

    `_git` never raises, so a vanished or broken worktree writes empty cells
    exactly as it does serially; a pool worker therefore has nothing to swallow.
    """
    wts = list(wts)
    if not wts:
        return

    def _one(wt: Worktree) -> None:
        write_git_state_cache(wt.path, wt.repo_name, wt.sidebar_tag)
        write_worktree_cost_cache(wt.path)

    if len(wts) == 1:
        _one(wts[0])
        return
    with ThreadPoolExecutor(max_workers=min(CELL_WRITE_WORKERS, len(wts))) as pool:
        list(pool.map(_one, wts))


def _write_session_wait_cells(wts: Iterable[Worktree], cwds: dict[str, Path]) -> None:
    """Write each worktree's `session-wait` cell from its workspaces' `blocked=`
    pills, matched by exact cwd. Several sessions at one cwd: any one waiting
    marks the row. Always writes, "" included, so an answered dialog clears."""
    reasons = blocked_reasons(cwds)
    by_cwd = {cwds[ref].resolve(): v for ref, v in reasons.items()}
    for wt in wts:
        write_session_wait_cache(wt.path, by_cwd.get(wt.path.resolve(), ""))


def _write_session_answer_cells(wts: Iterable[Worktree]) -> None:
    """Write each worktree's latest-answer cells from cmux's notifications,
    matched by exact cwd. "" for a worktree with none, so a cleared
    notification clears the row. An unreadable list writes nothing."""
    answers = latest_answers()
    if answers is None:
        return
    by_cwd = {p.resolve(): a for p, a in answers.items()}
    for wt in wts:
        a = by_cwd.get(wt.path.resolve())
        if a is None:
            write_session_answer_cache(wt.path, "", "")
        else:
            read = "read" if a.is_read else "unread"
            write_session_answer_cache(wt.path, a.body, f"{read} {a.created_at}")


def _write_ports_cells(
    wts: Iterable[Worktree], cwds: dict[str, Path], ports: dict[str, list[int]]
) -> None:
    """Write each worktree's `ports` cell from the workspaces at its exact cwd.
    Always writes, "" included, so a stopped server clears."""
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
    """Cheap, local-only refresh: reconcile each workspace's name and sidebar
    colour to its worktree, write git-state cells for every worktree of every
    registered repo, then re-publish PR flat cells from the persistent JSON
    snapshots. Network-free (cmux/git are local); safe at a tight cadence.

    The cell writes are collected across repos and run last (see
    `_write_worktree_cells`) so they fan out over the whole fleet. Nothing in
    the tick reads them back, and the cmux reconcile above works off the
    `Worktree` objects rather than the cells, so the two halves are independent
    and the order between them carries no meaning.

    The slow tick already does all this after fetching `gh` data; the fast
    tick fills the 300s gap between slow ticks so:
      • `git checkout` reflects in the footer within ~30s instead of ~300s
      • a workspace whose name drifted recovers within ~30s
      • a freshly spawned workspace picks up its repo's sidebar colour within
        ~30s instead of waiting for the next slow tick
      • PR flat cells repopulate within ~30s after an OS tmpdir wipe
        (cells live under `$TMPDIR/cockpit-cache/`; JSON survives under
        `$COCKPIT_HOME/cache/`)
      • each worktree's total session spend (`wt-cost`) tracks the running
        agents' cost within ~30s — it only moves while a session is live, so
        the slow tick's cadence would lag visibly behind the work
      • a pending cmux diff-viewer comment (`diff-comments`) shows up in the
        table within ~30s of being written, entirely local — no `gh` needed
      • a session at rest gets its `idle=` pill recorded while cmux still
        reports native `Idle`, so it stays reachable to `a`/`A`/nudge after
        that native state goes away (see `reassert_idle_pills`)

    Lock-free: the TUI serializes this against the slow tick under its own lock
    (both write the same cache cells).
    """
    reassert_pidfile()  # self-heal a pidfile lost mid-run (~30s recovery)
    cfg = load_config()
    pill_state = state.setdefault("pill_state", {})
    # Names/cwds are a local (non-network) cmux query; fetch once and reuse
    # across repos. A backend hiccup degrades to no rename, never a crash.
    try:
        names, cwds = workspace_state()
    except CmuxUnavailable:
        names, cwds = {}, {}
    # Accumulated across repos so the cell writes fan out over the whole fleet
    # rather than per repo — most repos hold one worktree, so a per-repo pool
    # would leave the fan-out idle exactly where the fleet is widest.
    pending: list[Worktree] = []
    # Accumulated for the same reason the cell writes are: the nudge needs the
    # workspace map, which is fleet-wide, and one pass keeps the "one send per
    # batch of notes" dedup in a single place.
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
            )
        except (RuntimeError, OSError):
            continue
        pending.extend(wts)
        notes.update(_write_diff_comment_cells(repo_path, wts))
        # The disk-cache writes are local and always run; these two reach cmux
        # and *rename and recolour the user's live workspaces*, which `--dry`
        # promises not to do. The slow tick's equivalents are gated on
        # `ctx.dry` already.
        if cwds and not state.get("dry"):
            reconcile_workspace_names(names, cwds, wts)
            _tint_repo_workspaces(repo_entry, repo_path, wts, cwds, pill_state)
    # Same self-heal shape as the pidfile / name / colour re-asserts above: a
    # trailing fold lost mid-interval is otherwise only rebuilt by the cross-repo
    # pass at the end of a full slow cycle, leaving the sidebar flat for up to
    # `slow_poll_interval_seconds`. Replays the slow pass's own recorded
    # decision — it never derives a fold, and never dissolves one.
    if not state.get("dry"):
        restore_trailing_folds(pill_state)
        # Record `idle=` while cmux still reports native `Idle`. Same self-heal
        # family as the pidfile / name / colour re-asserts, but it guards a
        # one-way door: native state is perishable and the pill is not, so a
        # workspace that loses the former without ever having had the latter
        # written is unreachable to every send path for good. Writes into live
        # cmux, hence the `dry` gate.
        for ref in reassert_idle_pills(cwds):
            print(f"  idle pill re-asserted for {ref}", flush=True)
    # After the idle re-assert above, deliberately: that pass is what makes a
    # session at rest reachable at all, so nudging first would refuse exactly the
    # workspaces it was about to heal. `nudge_if_idle` carries its own `dry`
    # gate, so unlike the block above this runs either way and prints instead.
    for ref in _nudge_diff_comments(
        notes, cwds, pill_state, dry=state.get("dry", False)
    ):
        print(f"  diff comments handed to {ref}", flush=True)
    for ref in _drain_seed_queue(set(cwds), dry=state.get("dry", False)):
        print(f"  seed prompt re-delivered to {ref}", flush=True)
    for ref in _drain_ask_queue(cwds, dry=state.get("dry", False)):
        print(f"  queued ask delivered to {ref}", flush=True)
    _write_worktree_cells(pending)
    _write_session_wait_cells(pending, cwds)
    _write_held_by_cells(pending, cwds)
    _write_session_answer_cells(pending)
    if cwds:
        with contextlib.suppress(CmuxUnavailable):
            _write_ports_cells(pending, cwds, workspace_ports())
    republish_pr_caches_from_disk({str(wt.path): wt.branch for wt in pending})
    # The inbox's `in_flight` flags, re-derived from the worktrees this tick just
    # listed plus the PR snapshots on disk. Local and free — the *fetch* that
    # fills the inbox is the slow tick's, but a ticket's worktree can appear at
    # any point in between, and until this runs the row still offers to start
    # work that is already underway. Not `dry`-gated: it writes only under
    # `$COCKPIT_HOME`, like the rest of the disk republish above.
    stamp_inbox_in_flight(
        active_ticket_ids((wt.branch for wt in pending), delivered_ticket_ids())
    )


def _watch(state: dict, watch_secs: int, fast_secs: int) -> int:
    """Launch the Textual TUI daemon. TUI-only: requires a terminal.

    The pidfile is claimed *before* the app starts (a half-initialised Textual
    terminal on a pidfile collision is worse than a clean message) and released
    by the app on unmount. The slow/fast tick functions are injected so the TUI
    package never imports back into this module.
    """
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
    self_ws = own_workspace_id()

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
        self_ws=self_ws,
        dry=bool(state.get("dry", False)),
    )
    # Run on a loop we own, NOT Textual's default `asyncio.run()`. A slow-tick
    # worker runs `gh`/`git` in a non-daemon executor thread (Textual dispatches
    # `@work(thread=True)` via `loop.run_in_executor(None, …)`, the default
    # ThreadPoolExecutor). `asyncio.run()` joins that executor at shutdown with a
    # 300s timeout (`shutdown_default_executor`), so if `q` lands while a tick is
    # blocked in a subprocess, `app.run()` itself hangs ~300s *before returning*
    # — the "q, then it hangs until ^C" bug. `App.run(loop=…)` makes Textual use
    # `loop.run_until_complete()`, which does NOT join the executor, so `app.run()`
    # returns the instant the app exits, leaving the blocked worker abandoned.
    # There's a single loop across the code: `tui/app.py`'s signal handlers bind
    # to this same loop via `get_running_loop()`.
    loop = asyncio.new_event_loop()
    app.run(loop=loop)
    rc = app.return_code or 0
    # The blocked worker thread is still alive here (see above). A normal return
    # would then hang at interpreter exit, where concurrent.futures' atexit
    # handler joins that thread. Nothing lives in memory (cache writes already
    # hit disk atomically; the pidfile was released on_unmount), so exit hard and
    # skip that join.
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(rc)


def _statusline_command() -> str:
    return f"{stable_python()} -P -m cockpit.cli statusline"


_CSHIP_INSTALL = "curl -fsSL https://cship.dev/install.sh | bash"


def _prompt_yes(question: str, *, default: bool) -> bool:
    """Ask a y/n question on a TTY. Returns `default` immediately when stdin or
    stdout isn't a terminal, so scripted / CI `cockpit setup` stays silent."""
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        return default
    suffix = "[Y/n]" if default else "[y/N]"
    try:
        reply = input(f"{question} {suffix} ").strip().lower()
    except EOFError:
        return default
    return default if not reply else reply.startswith("y")


def _maybe_enable_statusline(*, install_deps: bool) -> None:
    """Interactive opt-in for the cship/starship footer statusline. No-op when
    it's already enabled or on a non-TTY (there, config drives it as before).

    On opt-in, ensures cship+starship are present — with `--install-deps` it runs
    the cship.dev installer; otherwise it prints the command and leaves the
    feature off until the user installs them and re-runs setup — then persists
    `use_cship: true` so the wiring that follows picks it up.
    """
    if load_config().get("use_cship"):
        return
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        return
    if not _prompt_yes(
        "Enable the Claude Code footer statusline "
        "(model / context / cost / PR pills)? Needs cship + starship.",
        default=False,
    ):
        return
    missing = [b for b in ("cship", "starship") if shutil.which(b) is None]
    if missing:
        if install_deps:
            print(f"installing statusline deps: {_CSHIP_INSTALL} -s -- --yes")
            # `_CSHIP_INSTALL` is a fixed constant, not user input - shell=True
            # is required to pipe curl into bash.
            subprocess.run(  # noqa: S602
                f"{_CSHIP_INSTALL} -s -- --yes", shell=True, check=False
            )
            missing = [b for b in ("cship", "starship") if shutil.which(b) is None]
        if missing:
            print(
                f"{', '.join(missing)} not on PATH — install "
                f"(cship: `{_CSHIP_INSTALL}`; starship: https://starship.rs) and re-run "
                "`cockpit setup`. (statusline not enabled yet)"
            )
            return
    save_config_value("use_cship", True)
    print('statusline enabled ("use_cship": true).')


def _report_backend() -> None:
    """Print the resolved workspace backend so the user sees what's active."""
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
        save_config_value("use_cship", False)
        print("reset: cleared prior setup — configuring fresh.")
    _maybe_enable_statusline(install_deps=args.install_deps)
    install_cship_default_config()
    install_starship_default_config()
    install_cship_statusline_if_configured(_statusline_command())
    install_claude_hooks()
    install_claude_commands()
    if is_cmux():
        disable_native_pr_row()
    _report_backend()
    if not load_config().get("use_cship"):
        print(
            "tip: enable the footer statusline any time by re-running "
            "`cockpit setup` (or `cockpit setup --install-deps`)."
        )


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
        help="Re-run setup (cship.toml + starship.toml + statusLine + "
        "Claude hooks + Claude commands), then exit, or with --watch start "
        "the daemon. Interactive on a TTY.",
    )
    p.add_argument(
        "--install-deps",
        action="store_true",
        help="With --setup: run the cship.dev installer for the statusline "
        "dependencies instead of just printing the command.",
    )
    p.add_argument(
        "--reset",
        action="store_true",
        help="With --setup: undo prior cockpit ~/.claude writes and reset the "
        "statusline opt-in, then set up fresh (re-prompts). Leaves your "
        "~/.config/cockpit config and cship/starship seeds in place.",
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
        # Setup may have just installed cship/starship or the backend, so the
        # daemon-only checks preflight skipped for setup run now.
        preflight_daemon_checks(load_config())

    if args.watch:
        # Heal a stale `{python}` pin left by a `brew upgrade` before rendering.
        repin_interpreter_if_stale()
        # Re-assert an *existing* Claude integration (repair drift, e.g. a hook
        # left dangling by a `brew upgrade`), but never force-install onto a user
        # who hasn't run `cockpit setup` — respect the opt-out, just hint. Writes
        # are idempotent (only on content change).
        if claude_integration_present():
            install_claude_hooks()
            install_claude_commands()
        else:
            print(
                "tip: run `cockpit setup` to wire cockpit into Claude Code "
                "(idle nudge, statusline, /cockpit-new /cockpit-close).",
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
        state = _build_state(args.dry)
        return _watch(state, slow_secs, fast_secs)
    return 0


if __name__ == "__main__":
    sys.exit(main())
