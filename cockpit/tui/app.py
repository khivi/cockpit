"""`cockpit watch` as a Textual app — the daemon *is* the TUI.

It owns the pidfile (claimed before construction in `cockpit.cockpit._watch`,
released on unmount), runs the slow + fast ticks itself in thread workers,
shows live countdowns, and renders a read-only, arrow-key-navigable worktree
table. (The log pane that displayed tick output is temporarily removed; stdout
is still captured so prints can't corrupt the screen.)

Design notes (the two footguns this avoids):
  • Stdout capture installs ONE process-wide writer in `on_mount` (a thread-safe
    `queue.SimpleQueue`), not per-tick `redirect_stdout` — the slow and fast tick
    threads would otherwise race on the global stream.
  • Signals use `loop.add_signal_handler`, never `signal.signal` (which raises
    off the main thread). SIGUSR1 kicks a slow tick (how the TUI's own close
    action and `cockpit new` wake the daemon to drain their queued work);
    SIGTERM/SIGHUP ask Textual to
    exit cleanly.

The tick functions are injected as callables so this module never imports back
into `cockpit.cockpit` (avoids a circular import). They are lock-free; the app
serializes slow vs fast under its own `_tick_lock` (acquired inside the worker)
so the header can show "waiting" (blocked on the lock) distinctly from
"running", and per-tick phase gates prevent a timer from launching an
overlapping run of the same tick.
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import json
import os
import queue
import signal
import subprocess
import threading
import time
from collections import deque
from collections.abc import Callable, Mapping
from datetime import datetime
from pathlib import Path
from typing import ClassVar

from textual import work
from textual.app import App, ComposeResult
from textual.binding import BindingType
from textual.css.query import NoMatches

from cockpit.lib import ask_queue, brief, transcript, version
from cockpit.lib.cache import (
    cost_reporting_available,
    cwd_cache,
    find_pr_payload,
    load_pr_payloads,
    load_spawn_failures,
    load_ticket_inboxes,
    read_text,
    repo_slug,
    restamp_pref,
    strip_control_keep_sgr,
)
from cockpit.lib.cmux import (
    BLUE,
    LOOP_ICON,
    LOOP_KEY,
    CmuxUnavailable,
    cmux,
    cmux_close_workspace_best_effort,
    fan_out_text,
    nudge_if_idle,
    refs_at,
    rest_pending,
    rest_skip_reason,
    select_workspace,
    skip_summary,
    spawn_orphan_workspace,
    spawn_pr_workspace,
    was_self_closed,
    workspace_cwds,
    workspace_is_idle,
    workspace_names,
)
from cockpit.lib.config import (
    COCKPIT_HOME,
    CONFIG_PATH,
    auto_prompt,
    credential_env_names,
    deny_tools,
    ensure_state_dirs,
    load_config,
    repo_tickets,
    repos_grouped_by_org,
    reset_config_cache,
    resolve_theme,
    resolve_tui_theme,
    save_tui_theme,
    self_approval_only,
    stable_python,
)
from cockpit.lib.daemon import release_pidfile
from cockpit.lib.daemon_signal import enqueue
from cockpit.lib.events import watch_workspace_events
from cockpit.lib.gh import (
    PR,
    fetch_wake_snapshot,
    head_is_foreign,
    repo_nwo,
    self_user_for_host,
)
from cockpit.lib.git import (
    Worktree,
    log_since,
    origin_head_branch,
    origin_host,
    repo_worktree_paths,
    user_name,
    worktrees,
)
from cockpit.lib.hidden import is_hidden, load_hidden, toggle_hidden
from cockpit.lib.nudges import (
    NudgePref,
    load_pref,
    pref_key,
    save_pref,
    wake_signature,
)
from cockpit.lib.ports import close_warning
from cockpit.lib.spawn_results import SPAWN_RESULT_ENV
from cockpit.lib.teardown_types import TeardownRequest
from cockpit.lib.tickets import (
    detect_source,
    provider_for,
    route_ticket_repos,
    ticket_repo_candidates,
)
from cockpit.lib.tool import is_cmux, resolve_tool
from cockpit.orchestrators.teardown import resolve_pr_state, worktree_state_blockers
from cockpit.tui.widgets.ask_screen import AskScreen
from cockpit.tui.widgets.brief_screen import BriefScreen
from cockpit.tui.widgets.check_progress_screen import CheckProgressScreen
from cockpit.tui.widgets.config_screen import ConfigCommands, ConfigScreen
from cockpit.tui.widgets.footer_bar import FooterBar
from cockpit.tui.widgets.header_bar import HeaderBar
from cockpit.tui.widgets.new_workspace_screen import NewWorkspaceScreen
from cockpit.tui.widgets.repo_pick_screen import RepoPickScreen
from cockpit.tui.widgets.spawn_failures_screen import SpawnFailuresScreen
from cockpit.tui.widgets.tickets_screen import TicketsScreen, ticket_source
from cockpit.tui.widgets.worktree_table import (
    HEADER_CAP,
    HIDDEN_CAP,
    SNOOZED_CAP,
    Inventory,
    WorktreeTable,
    snoozed_row_key,
)

_LOG_TAIL_LINES = 200

# The feature tour, opened by the command palette's "Feature guide" entry. Points
# at the rendered blob on `main` rather than a local path: cockpit is installed
# from a brew Cellar / site-packages, where FEATURES.md may not ship at all.
FEATURE_GUIDE_URL = "https://github.com/khivi/cockpit/blob/main/FEATURES.md"

# "What's new", opened by the palette's release-notes entry and by the header's
# linked version, which is handed this rather than importing it. The releases *index*,
# never `/releases/tag/v<version>`: a dev build's version has no tag at all, and a
# released one has none for the whole release-PR window (the version bump lands
# before `tag.yml` pushes the tag), so a pinned URL 404s exactly like a pinned
# FEATURE_GUIDE_URL would. The index also beats CHANGELOG.md's single raw blob.
RELEASE_NOTES_URL = "https://github.com/khivi/cockpit/releases"

# The `n` (New) action shells out via the same module dispatch the daemon's
# `_bg_spawn_pr` uses: `python -m cockpit.cli new …`. NOT `python spawn.py …` by
# path — that puts the package dir on sys.path[0], where `cockpit.py` shadows the
# `cockpit` package and intra-package imports die (`'cockpit' is not a package`).
# Detached output lands in `spawn.log`.
_SPAWN_LOG = COCKPIT_HOME / "spawn.log"


class _CheckCancelled(Exception):
    """Raised out of the ticket check's `on_repo` hook when `escape` was pressed.

    An exception rather than a return value because the hook sits between two
    blocking fetches: a thread worker cannot be interrupted, so unwinding at the
    one boundary the check offers is the whole of the cancellation.
    """


def _pr_from_payload(p: dict) -> PR:
    """Reconstruct a `PR` from a cached PR payload (`cache.write_pr_cache`'s
    inverse) so the `w` action can reuse `spawn_pr_workspace` — the daemon's own
    spawn helper — for an identical prompt and pills rather than re-deriving
    them. Lossy by design: `author` is empty for self-authored PRs (the cache
    only records a *coworker's* login) — which is exactly what `mine` reads, so
    an `f`-spawned coworker workspace gets the same review-mode seed prompt the
    daemon would have used — and fields absent from the snapshot (`body`,
    `merged_at`) fall back to defaults. The daemon re-applies live pills on its
    next tick, so any drift self-heals within a cycle."""
    return PR(
        number=int(p.get("number") or 0),
        title=str(p.get("title") or ""),
        branch=str(p.get("branch") or ""),
        url=str(p.get("url") or ""),
        author=str(p.get("author") or ""),
        is_draft=bool(p.get("isDraft")),
        review_decision=str(p.get("review") or ""),
        mergeable=str(p.get("mergeable") or ""),
        ci=str(p.get("ci") or ""),
        unaddressed=int(p.get("unaddressed") or 0),
        total_from_others=int(p.get("total") or 0),
        state=str(p.get("state") or "OPEN"),
        updated_at=str(p.get("updatedAt") or ""),
        head_oid=p.get("headRefOid"),
        mine=not p.get("author"),
    )


def _nwo_from_pr_url(url: str | None) -> str | None:
    """`owner/repo` parsed from a cached GitHub PR URL
    (`https://github.com/owner/repo/pull/N`), or None. Resolves a same-repo
    `#N` GitHub issue ref to its repo for the ticket-URL lookup — no network,
    unlike `gh.repo_nwo`."""
    import re

    m = re.match(r"https?://github\.com/([\w.-]+/[\w.-]+)/pull/\d+", url or "")
    return m.group(1) if m else None


def _epoch(stamp: str | None) -> float | None:
    """A brief baseline's local ISO stamp (or bare date) as epoch seconds."""
    if not stamp:
        return None
    try:
        return datetime.fromisoformat(stamp).timestamp()
    except ValueError:
        return None


def _with_repo(source: str, repo: str) -> str:
    """`source` plus an explicit `--repo`, quoted — repo names carry spaces, and
    `_launch_spawn` re-splits the string with `shlex`."""
    import shlex

    return f"{source} --repo {shlex.quote(repo)}"


def _ticket_routes(buckets: dict[str, list[dict]]) -> dict[str, list[str]]:
    """Ticket id → the repo names stage one of the route matches.

    What the inbox's routing markers are drawn from. Stage one only: it is the
    free, offline half (`tickets.ticket_repo_candidates`), so opening the modal
    still reaches no network however many tickets are in it — the paid
    `narrow_repos` tiebreak happens once, on the ticket actually chosen.

    A ticket stage one does not apply to is left *out* of the map rather than
    mapped to `[]`: a Trello short link carries nothing to match on (its board
    declaration is the discriminator, which costs a fetch) and a GitHub issue
    URL carries its own `owner/repo`, so for neither does "matched no repo" mean
    what it means for a Linear or Jira key. The screen marks an absent id with
    nothing, which is the honest answer.

    One `load_config()` for the whole modal, since `find_repos_by_ticket_key`
    reads config on every call.
    """
    cfg = load_config()
    routes: dict[str, list[str]] = {}
    for tickets in buckets.values():
        for ticket in tickets:
            source = str(ticket.get("url") or "") or str(ticket.get("id") or "")
            tid = str(ticket.get("id") or "")
            if not source or not tid or tid in routes:
                continue
            mode, value, nwo_hint = detect_source(source)
            # `linear` covers Jira too — the keys share a shape and a reader.
            if nwo_hint or mode != "linear":
                continue
            cands = ticket_repo_candidates(mode, value, cfg)
            routes[tid] = [str(c["name"]) for c in cands if c.get("name")]
    return routes


class _QueueWriter(io.TextIOBase):
    """A thread-safe stdout/stderr stand-in: every written line goes to a queue.

    Process-global on purpose — it captures prints from both tick threads and
    from leaf modules (gh/git helpers) without touching their code.
    """

    def __init__(self, q: queue.SimpleQueue[str]) -> None:
        self._q = q

    def write(self, s: str) -> int:
        if s and s.strip():
            self._q.put(strip_control_keep_sgr(s.rstrip("\n")))
        return len(s)

    def flush(self) -> None:
        pass


class CockpitApp(App[None]):
    CSS = """
    #table { width: 1fr; height: 1fr; }
    /* Highlight the cursor row with a translucent tint rather than DataTable's
       default solid fill — a solid background forces an auto-contrast
       foreground that clobbers the repo's ANSI color painted into the
       Workspace cell (see WorktreeTable._workspace_cell). No `color:` here:
       WorktreeTable passes cursor_foreground_priority="renderable" so the
       cell's own Rich Text color always wins over this component style. */
    #table > .datatable--cursor { background: $accent 30%; }
    """

    # Add cockpit's own entries to the built-in command palette (Ctrl+P).
    COMMANDS = App.COMMANDS | {ConfigCommands}

    BINDINGS: ClassVar[list[BindingType]] = [
        ("f", "focus_row", "Focus"),
        ("p", "open_pr", "Open PR"),
        ("t", "open_ticket", "Open ticket"),
        ("a", "ask_row", "Ask"),
        ("A", "ask_snoozed", "Ask snoozed"),
        ("c", "close_row", "Close"),
        ("C", "force_close_row", "Force close"),
        ("m", "mute_row", "Mute"),
        ("z", "snooze_row", "Snooze"),
        ("n", "new_workspace", "New"),
        ("T", "ticket_inbox", "Tickets"),
        ("F", "spawn_failures", "Failed spawns"),
        ("d", "brief", "Day"),
        ("h", "hide_repo", "Hide repo"),
        ("s", "sync", "Sync"),
        ("q", "quit", "Quit"),
        ("escape", "dismiss_overlay", "Back"),
    ]

    def __init__(
        self,
        *,
        slow_tick: Callable[..., None],
        fast_tick: Callable[[], None],
        slow_secs: int,
        fast_secs: int,
        self_ws: str | None = None,
        dry: bool = False,
    ) -> None:
        super().__init__()
        self._dry = dry
        self._slow_tick = slow_tick
        self._fast_tick = fast_tick
        self._slow_secs = slow_secs
        self._fast_secs = fast_secs
        self._self_ws = self_ws
        # Tick bodies are lock-free; this serializes slow vs fast so we can tell
        # "running" (holds the lock) from "waiting" (blocked on it).
        self._tick_lock = threading.Lock()
        # Per-tick phase: "idle" | "waiting" (on the lock) | "running".
        self._slow_phase = "idle"
        # The slow tick's current step, written from its worker thread and read
        # by the 1s countdown.
        self._slow_step = ""
        self._fast_phase = "idle"
        self._fast_started = False
        self._next_slow = 0.0
        self._next_fast = 0.0
        # `cmux events` doorbell (lib/events.py): a workspace created or closed
        # out from under us wakes the fast tick immediately instead of waiting
        # out the interval. `_events_pending` coalesces events that arrive while
        # a fast tick is already running — that tick may have read workspace
        # state before they happened, so one more is owed when it lands.
        self._events_stop = threading.Event()
        self._events_pending = False
        self._log_q: queue.SimpleQueue[str] = queue.SimpleQueue()
        # Bounded on-disk tail of tick output (last N lines), rewritten on drain.
        self._log_tail: deque[str] = deque(maxlen=_LOG_TAIL_LINES)
        self._log_path = COCKPIT_HOME / "watch.log"
        self._saved_stdout: object | None = None
        self._saved_stderr: object | None = None
        # repo path → git nwo name (the PR-cache key). `repo_nwo` shells out to
        # `gh`; memoized here since a repo's nwo is stable and the TUI reads the
        # cache on every render. See `_cache_repo_name`.
        self._repo_nwo_cache: dict[str, str] = {}
        # Is the `▸ N repos hidden` disclosure row expanded? Session-only: the parked
        # *set* persists (`lib/hidden.py`), this peek deliberately doesn't, so a
        # restart comes back tidy.
        self._show_hidden = False
        # Undelivered `a` text, keyed by worktree path. A refusal (session
        # mid-turn) must not cost you what you typed, so the draft is stashed
        # and `a` restores it. Keyed per row so a draft for one worktree can't
        # surface on another; session-only and unbounded only by row count, so
        # it needs no eviction. Cleared on a successful send.
        self._ask_drafts: dict[str, str] = {}
        # Repo-scoped sends only: which refs a partial fan-out failed to reach,
        # so `a` again retries just those instead of re-delivering to sessions
        # that already accepted. Cleared with the draft.
        self._ask_misses: dict[str, frozenset[str]] = {}
        # Display names of the repos whose `▸ N snoozed` fold is open. Session-only
        # for the same reason: the *snooze* persists (a `NudgePref`), peeking at
        # the pile doesn't, so a restart comes back folded.
        self._show_snoozed: set[str] = set()

    # ---- lifecycle -------------------------------------------------------

    def compose(self) -> ComposeResult:
        # Log pane temporarily removed — the table runs full-width. stdout is
        # still captured (below) so tick prints can't corrupt the screen.
        cfg = load_config()
        repos = cfg.get("repos", [])
        # Ticket columns + the `t` "open ticket" key appear for any provider
        # (linear OR github) — the open action routes through the row's provider
        # (`tickets.provider_for`), so it's no longer Linear-specific.
        show_tickets = any(repo_tickets(cfg, r) != "none" for r in repos)
        # The `$` column is gated on the *data*, not on config or a plan check:
        # the statusLine blob carries no subscription tier, and some plans report
        # `total_cost_usd: 0` for every session. If nothing has ever reported a
        # non-zero cost there is nothing to show, so the column never appears
        # rather than sitting permanently blank.
        show_cost = cost_reporting_available()
        yield HeaderBar(id="header")
        yield WorktreeTable(
            show_tickets=show_tickets,
            show_cost=show_cost,
            id="table",
            cursor_foreground_priority="renderable",
        )
        # Grouped footer: row keys (left) vs global keys (right). The `t` ticket
        # key shows only when some repo has a ticket provider; backend-divergent
        # keys follow `resolve_tool()` (see FooterBar.BACKEND_ACTIONS). Row keys
        # are further gated per-row by the highlighted row's capabilities
        # (`_refresh_footer_caps`): `p`/`m` need a PR, `t` needs a ticket.
        yield FooterBar(
            self.BINDINGS,
            show_tickets=show_tickets,
            backend=resolve_tool(),
            id="footer",
        )

    def on_mount(self) -> None:
        import sys

        self._saved_stdout, self._saved_stderr = sys.stdout, sys.stderr
        writer = _QueueWriter(self._log_q)
        sys.stdout = writer
        sys.stderr = writer

        self._apply_saved_theme()
        self._set_loop_pill(True)
        self._install_signal_handlers()

        header = self.query_one(HeaderBar)
        header.version_text = version.running_version()
        header.version_url = RELEASE_NOTES_URL
        self._announce_upgrade()

        self._next_slow = time.monotonic() + self._slow_secs
        self.set_interval(1.0, self._update_countdown)
        self.set_interval(0.2, self._drain_log)
        self.set_interval(self._slow_secs, self._kick_slow)

        print(f"slow-tick: every {self._slow_secs}s")
        if self._fast_secs > 0:
            print(f"fast-tick: every {self._fast_secs}s (starts after first slow)")

        # Paint the table immediately from git + the persisted cache so the
        # worktrees show on startup, without waiting for the first (networked)
        # slow tick to finish.
        self._prime_table()

        # Slow first; the fast loop starts only once the slow tick has populated
        # the PR caches (so the first fast republish isn't a no-op).
        self._kick_slow()

        # Independent of that ordering — the doorbell only ever *kicks* the fast
        # tick, which self-guards until `_start_fast` has run.
        self._watch_events()

    def _announce_upgrade(self) -> None:
        """Point at the release notes once, on the first run of a new version.

        The palette entry alone is pull-only: `brew upgrade` says nothing, so
        the notes are reachable exactly when you have no reason to go looking.
        This is the smallest push that stays inside the no-self-update rule —
        it names the version you are ALREADY running, from a local marker, so
        nothing is fetched and cockpit never learns a newer release exists.

        Once per upgrade, and never on a fresh install (`upgraded_version`
        returns `""` with no marker). It is not `--dry` gated: it reaches
        nothing outside the process, and `dev.sh` sandboxes the runtime dir the
        marker lives in anyway."""
        if not (new_version := version.upgraded_version()):
            return
        self.notify(
            f"upgraded to {new_version} — ≡ Menu › What's new for the release notes",
            timeout=10.0,
        )

    def _apply_saved_theme(self) -> None:
        """Apply the persisted `tui_theme`, then persist any later palette pick.

        Textual's theme is in-memory only (resets to $TEXTUAL_THEME each launch,
        see config.TUI_THEME_DEFAULT), so we (a) set it from config on mount and
        (b) subscribe to theme-changed to write the user's Ctrl+P "Change theme"
        pick back to config.json — making the choice survive a restart. An
        unknown name falls back to the App default rather than raising (Textual
        validates `App.theme` against its registered themes). Setting the theme
        before subscribing keeps the initial apply from echoing back to disk;
        `save_tui_theme` also no-ops on an unchanged value as a backstop."""
        name = resolve_tui_theme(load_config())
        if name in self.available_themes:
            self.theme = name
        with contextlib.suppress(Exception):
            # Subscribing requires the app node to be running (true in on_mount);
            # guard so a theme that never persists can't crash startup.
            self.theme_changed_signal.subscribe(self, self._persist_theme)

    def _persist_theme(self, theme: object) -> None:
        save_tui_theme(getattr(theme, "name", str(theme)))

    def _start_fast(self) -> None:
        """Begin the fast tick loop — called on the UI thread after the first
        slow tick completes. Idempotent."""
        if self._fast_secs <= 0 or self._fast_started:
            return
        self._fast_started = True
        self._next_fast = time.monotonic() + self._fast_secs
        self.set_interval(self._fast_secs, self._kick_fast)
        self._kick_fast()

    def on_unmount(self) -> None:
        import sys

        # Stops the reader loop AND kills the `cmux events` child, which would
        # otherwise outlive the TUI (it blocks on a pipe nobody reads).
        self._events_stop.set()
        self._set_loop_pill(False)
        if self._saved_stdout is not None:
            sys.stdout = self._saved_stdout
            sys.stderr = self._saved_stderr
        release_pidfile()

    def _install_signal_handlers(self) -> None:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        try:
            loop.add_signal_handler(signal.SIGUSR1, self._kick_slow)
            loop.add_signal_handler(signal.SIGTERM, self.exit)
            loop.add_signal_handler(signal.SIGHUP, self.exit)
        except (NotImplementedError, ValueError):
            # add_signal_handler is unavailable on some platforms / non-main
            # loops — the TUI still works, only external signals won't route.
            pass

    # ---- ticks -----------------------------------------------------------

    def _kick_slow(self, only_repo: str | None = None) -> None:
        # `only_repo` (a repo path) scopes the kick to one repo — a row keypress
        # refreshes just that row's repo, skipping the `gh` round-trips for every
        # other repo. The periodic interval, SIGUSR1, startup, and the palette's
        # "Sync now" entry pass None for a full reconcile.
        if only_repo is None:
            # Only a full-cycle kick resets the header countdown — the real
            # cadence is the `set_interval` timer from on_mount, which always
            # calls with only_repo=None. A repo-scoped row-action kick must not
            # desync the header from that timer. Reset even when the kick is
            # dropped, or a skipped timer fire leaves the countdown at 0:00.
            self._next_slow = time.monotonic() + self._slow_secs
        if self._slow_phase != "idle":
            return
        self._slow_phase = "waiting"
        self._run_slow(only_repo)

    def _kick_fast(self) -> None:
        if self._fast_secs <= 0 or self._fast_phase != "idle":
            return
        self._fast_phase = "waiting"
        self._next_fast = time.monotonic() + self._fast_secs
        self._run_fast()

    @work(thread=True, group="events", exit_on_error=False)
    def _watch_events(self) -> None:
        """Long-lived `cmux events` reader — see lib/events.py. No-ops on
        limux/none. Never touches state: an event only rings `_on_workspace_event`,
        and the tick it wakes re-derives everything from scratch."""
        watch_workspace_events(
            lambda: self.call_from_thread(self._on_workspace_event),
            self._events_stop,
            lambda wsid, cwd: self.call_from_thread(
                self._on_workspace_closed, wsid, str(cwd)
            ),
        )

    def _on_workspace_event(self) -> None:
        """Doorbell (UI thread): a workspace was created or closed."""
        if self._fast_phase != "idle":
            self._events_pending = True  # re-kick when the running tick lands
            return
        self._kick_fast()

    def _on_workspace_closed(self, workspace_id: str, cwd: str) -> None:
        """The X in cmux's sidebar (UI thread) — treat it as the `c` key.

        Closing a workspace is the one close gesture a user can make from
        outside the TUI, and it means what `c` means: I'm done with this
        worktree. It routes to the same `_close_worktree` gate, so a dirty tree,
        unpushed commits, or an open PR still refuse (loudly) and the worktree
        survives — the daemon respawns its workspace next slow tick, which is
        the visible signal that nothing was torn down.

        Two filters run first, both cheap and both on the UI thread:

        - `was_self_closed` drops the closes cockpit made itself. The event says
          nothing about who closed a workspace, and `h`/park, a trailing-fold
          anchor dissolve, the dead-cwd sweep, and teardown's own trailing close
          all reach here otherwise — park in particular is documented as
          workspace-only, so reading it as this gesture would tear down every
          worktree in the parked repo.
        - `quiet=True` makes an unregistered cwd (a hand-made session, a fold
          anchor rooted at `$HOME`) a silent no-op rather than an error toast.
        """
        if was_self_closed(workspace_id):
            return
        self._close_worktree(cwd, quiet=True)

    @work(thread=True, group="slow", exit_on_error=False)
    def _run_slow(self, only_repo: str | None = None) -> None:
        try:
            with self._tick_lock:  # "waiting" until acquired, then "running"
                self._slow_phase = "running"
                # `_publish_inventory` republishes the table after each repo so a
                # finished repo surfaces while later repos are still fetching `gh`,
                # rather than all repos appearing at once when the tick returns.
                # `only_repo` scopes a row-keypress kick to that row's repo.
                self._slow_tick(
                    self._publish_inventory, only_repo, self._note_slow_step
                )
        except Exception as e:  # a tick must never take the daemon down
            print(f"slow-tick error: {e}")
        finally:
            self._slow_phase = "idle"
            self._slow_step = ""
            # Each step below is independently guarded: a failure in one (e.g.
            # the very first publish) must never stop `_start_fast` from being
            # reached, or the fast-tick loop would silently never start.
            try:
                self._publish_inventory()
            except Exception as e:
                print(f"slow-tick error: publish failed: {e}")
            try:
                # First slow tick done → the PR caches exist; safe to start fast.
                self.call_from_thread(self._start_fast)
            except Exception as e:
                print(f"slow-tick error: start_fast failed: {e}")

    @work(thread=True, group="prime", exit_on_error=False)
    def _prime_table(self) -> None:
        """Render the table once at startup, off the tick path. Reads only git
        (`git worktree list`) and the persisted flat cache cells a prior daemon
        run left on disk — no network — so rows (and any cached PR/CI/Linear
        cells) appear instantly. The first slow tick refreshes them when it
        completes; this is lock-free since it never writes a cell."""
        try:
            self._publish_inventory()
        except Exception as e:  # priming must never take the daemon down
            print(f"prime error: {e}")

    @work(thread=True, group="fast", exit_on_error=False)
    def _run_fast(self) -> None:
        try:
            with self._tick_lock:  # "waiting" until acquired, then "running"
                self._fast_phase = "running"
                self._fast_tick()
        except Exception as e:
            print(f"fast-tick error: {e}")
        finally:
            self._fast_phase = "idle"
            # Guarded like the slow tick's: a publish that fails (a render on a
            # torn-down app, a bad worktree read) must not swallow the doorbell
            # kick below, which is the only thing that catches an event that
            # landed mid-tick.
            try:
                self._publish_inventory()
            except Exception as e:
                print(f"fast-tick error: publish failed: {e}")
            if self._events_pending:
                # Events landed mid-tick — this run may predate them, so owe one
                # more. Cleared before kicking so the next batch can re-arm.
                self._events_pending = False
                try:
                    self.call_from_thread(self._kick_fast)
                except Exception as e:
                    print(f"fast-tick error: kick failed: {e}")

    # ---- ui updates ------------------------------------------------------

    def _note_slow_step(self, label: str) -> None:
        self._slow_step = label

    @staticmethod
    def _phase_remaining(phase: str, deadline: float, now: float) -> int:
        if phase == "running":
            return -1
        if phase == "waiting":  # blocked on the tick lock
            return -3
        return max(0, int(deadline - now))

    def _update_countdown(self) -> None:
        now = time.monotonic()
        # A pending 1s interval can still fire after the header is gone (the
        # timer outlives unmount on the way out), and an unguarded query there
        # takes the app down on quit.
        try:
            header = self.query_one(HeaderBar)
        except NoMatches:
            return
        header.slow_remaining = self._phase_remaining(
            self._slow_phase, self._next_slow, now
        )
        header.slow_step = self._slow_step
        if self._fast_secs <= 0:
            header.fast_remaining = -2
        elif not self._fast_started:
            header.fast_remaining = -3  # waiting on the first slow tick
        else:
            header.fast_remaining = self._phase_remaining(
                self._fast_phase, self._next_fast, now
            )

    def _drain_log(self) -> None:
        # Drain queued tick output into the bounded on-disk tail — the only
        # sink now that the log pane is out of the layout (and gone entirely).
        new: list[str] = []
        while True:
            try:
                new.append(self._log_q.get_nowait())
            except queue.Empty:
                break
        if not new:
            return
        self._log_tail.extend(new)
        with contextlib.suppress(OSError):
            self._log_path.write_text("\n".join(self._log_tail) + "\n")

    def _cache_repo_name(self, repo: dict) -> str:
        """The repo's git `owner/name` — the key the daemon writes PR cache
        files under (`cache.repo_slug`), NOT the config `name`
        label. The label is arbitrary/mutable (`docs/config.md`) and differs
        from the nwo whenever it's set (e.g. label "Envesya" vs repo "beta"), so
        keying the cache by the label misses every file and blanks the
        Ticket/Status cells + row actions. Memoized per path (`repo_nwo` shells
        out to `gh`, the TUI reads the cache on every render). Falls back to the
        path basename on a `gh` failure — off-GitHub repos have no PR cache, so
        the fallback never resolves anything wrong — and does NOT cache that
        fallback, so a transient failure doesn't pin the wrong key."""
        path = Path(os.path.expanduser(repo["path"]))
        key = str(path)
        cached = self._repo_nwo_cache.get(key)
        if cached is not None:
            return cached
        try:
            name = "/".join(repo_nwo(path))
        except RuntimeError:
            return path.name
        self._repo_nwo_cache[key] = name
        return name

    def _gather_inventory(self, workspace_paths: set[Path] | None = None) -> Inventory:
        """Enumerate worktrees per configured repo. Runs on a worker thread —
        `worktrees()` shells out to git (dirty/unlanded counts).

        A `use_worktree: false` repo works in-place on its checkout, so its one
        row is only meaningful while a workspace is open on it — without one the
        row is a branch name you can't act on (`f`/`c` have nothing to reach).
        Those rows are dropped, leaving just the repo's group header, from which
        `n` starts a workspace on demand. `workspace_paths` is the app's live
        `workspace_cwds()` read; omitted (or empty on a backend hiccup) it hides
        those rows, which is the same "start one when you need it" state.

        Repos sharing an `org` render adjacent (`repos_grouped_by_org`) — with the
        org's `sidebar_color` merged onto each member at load, an org reads as one
        block of same-tinted repos rather than a colour scattered down the table."""
        ws = workspace_paths or set()
        hidden = load_hidden()
        out: Inventory = []
        cfg = load_config()
        for repo in repos_grouped_by_org(cfg):
            path = Path(os.path.expanduser(repo["path"]))
            if not path.is_dir():
                continue
            # A parked repo is dormant — never enumerated, even while the hidden
            # section is expanded (it renders there as a bare name row, from
            # `_hidden_names`, so revealing costs no `git worktree list`).
            if str(path.resolve()) in hidden:
                continue
            try:
                wts = worktrees(path, repo.get("branch_prefix", ""))
            except (RuntimeError, OSError):
                continue
            if not repo.get("use_worktree", True):
                wts = [wt for wt in wts if wt.path.resolve() in ws]
            out.append(
                (
                    repo.get("name") or path.name,
                    self._cache_repo_name(repo),
                    repo.get("sidebar_color"),
                    repo_tickets(cfg, repo),
                    wts,
                )
            )
        return out

    @staticmethod
    def _live_workspace_paths() -> set[Path]:
        """Resolved cwds that currently have a live workspace — one
        `workspace_cwds()` read per refresh, feeding the row `"workspace"` cap.
        Degrades to empty when the backend is absent/erroring (tool=none, cmux
        hiccup), so those rows simply advertise `w` (spawn) rather than crash."""
        try:
            return {p.resolve() for p in workspace_cwds().values()}
        except CmuxUnavailable:
            return set()

    def _publish_inventory(self) -> None:
        """Re-gather worktrees and refresh the table. Safe to call from a worker
        thread (the slow tick's per-repo `on_repo_done` hook): `_gather_inventory`
        is a pure git + cache-cell read, and `call_from_thread` marshals the
        render onto the UI thread — the same two steps the tick's `finally` runs."""
        ws_paths = self._live_workspace_paths()
        inv = self._gather_inventory(ws_paths)
        self.call_from_thread(self._render_table, inv, ws_paths, self._hidden_names())

    @staticmethod
    def _hidden_names() -> set[str]:
        """Display names of the repos parked with `h` — what the table needs to
        build the disclosure row and its revealed repo rows."""
        hidden = load_hidden()
        return {
            repo.get("name") or Path(os.path.expanduser(repo["path"])).name
            for repo in load_config().get("repos", []) or []
            if str(Path(os.path.expanduser(repo["path"])).resolve()) in hidden
        }

    def _render_table(
        self,
        inventory: Inventory,
        workspace_paths: set[Path] | None = None,
        hidden_names: set[str] | None = None,
    ) -> None:
        self.query_one(WorktreeTable).update_inventory(
            inventory,
            workspace_paths,
            hidden_names,
            expanded=self._show_hidden,
            expanded_snoozed=self._show_snoozed,
        )
        # Fed here, not in `_refresh_footer_caps`: that runs on every arrow key
        # and this is a file read. The payload only changes on a slow tick.
        with contextlib.suppress(Exception):
            self.query_one(HeaderBar).spawn_failures = len(load_spawn_failures())
        # A refresh can change the highlighted row's state (PR/ticket/mute) or
        # the row set, so re-gate the footer's row keys to the current row.
        self._refresh_footer_caps()

    def _refresh_footer_caps(self) -> None:
        """Push the highlighted row's capabilities to the footer so its row-key
        hints follow the selection: `p`/`m` only when the row has a PR, `l` only
        with a ticket, and `m` reads "Unmute" when the row's PR is muted. Cheap
        (cache-cell reads) and UI-thread only. None (no row) → the footer shows
        the full row-key set.

        Also pushes the row's repo to the header bar — the same hook for the same
        reason: both are cursor-row context, and a repo's group header has usually
        scrolled off by the time you need to know which repo you're looking at."""
        with contextlib.suppress(Exception):
            table = self.query_one(WorktreeTable)
            self.query_one(FooterBar).set_row_state(table.current_capabilities())
            header = self.query_one(HeaderBar)
            header.repo_name = table.current_repo_name() or ""
            header.repo_color = table.current_repo_color()

    def _repo_config_by_name(self, name: str | None) -> dict | None:
        """The full config dict for the repo whose display name is `name` (as
        `_gather_inventory` derives it). Falls back to the sole repo when only
        one is configured, so the command works even before the first render."""
        repos: list[dict] = load_config().get("repos", []) or []
        if name is not None:
            for repo in repos:
                display = (
                    repo.get("name") or Path(os.path.expanduser(repo["path"])).name
                )
                if display == name:
                    return repo
        return repos[0] if len(repos) == 1 else None

    def action_show_full_config(self) -> None:
        cfg = load_config()
        # Surface both active themes: `theme` (dark|light palette driving cmux
        # pills + starship footer) and `tui_theme` (this TUI's live Textual theme
        # — reads `self.theme`, so it reflects an unsaved palette change too).
        header = (
            f"theme     (pills / footer): {resolve_theme(cfg)}\n"
            f"tui_theme (this TUI):        {self.theme}\n\n"
        )
        self.push_screen(
            ConfigScreen("config: all", header + json.dumps(cfg, indent=2))
        )

    def action_edit_config(self) -> None:
        """Open config.json in $EDITOR — the one user-driven full-config write
        (same sanctioned exception as `save_tui_theme`). Suspends the app so a
        full-screen editor can take over, then re-validates the JSON and drops
        the config cache; a parse error keeps the daemon on its last-good
        in-memory config. Repo/interval changes apply fully on the next daemon
        start; live-read paths pick up the new repo set on the next tick."""
        import shlex
        import subprocess

        ensure_state_dirs()  # seed config.json from the example if absent
        editor = os.environ.get("VISUAL") or os.environ.get("EDITOR") or "vi"
        try:
            with self.suspend():
                subprocess.run([*shlex.split(editor), str(CONFIG_PATH)])
        except (OSError, ValueError) as e:
            self.notify(f"could not open editor: {e}", severity="error", timeout=8.0)
            return
        try:
            json.loads(CONFIG_PATH.read_text())
        except (OSError, ValueError) as e:
            self.notify(
                f"config.json has invalid JSON — not reloaded: {e}",
                severity="error",
                timeout=10.0,
            )
            return
        reset_config_cache()
        self.notify("config saved — restart cockpit to apply fully", timeout=6.0)

    def action_open_feature_guide(self) -> None:
        """Open FEATURES.md in a browser (palette-only, deliberately not a key).

        The footer already is the in-app key reference and it is gated per row,
        so a help *key* would duplicate it for keys while the rest of the guide
        describes config-gated features you can't turn on from here anyway. A
        rarely-pressed meta action belongs beside the other two palette entries,
        not in the global key group. Rendered GitHub also beats a markdown
        overlay for a document with tables and a screenshot — same reason `p`
        and `t` hand a URL to the browser rather than rendering it here."""
        self.open_url(FEATURE_GUIDE_URL)
        self.notify("opening the feature guide", timeout=4.0)

    def action_open_release_notes(self) -> None:
        """Open the releases page in a browser (palette-only, like the guide).

        `brew upgrade cockpit` is the only delivery path and it says nothing
        about what changed, so the release notes are the one thing a user wants
        after an upgrade and has no route to from here. Passive by construction:
        it is an entry you go and press, never a version check on the tick or a
        "new version available" nag — cockpit does not look itself up."""
        self.open_url(RELEASE_NOTES_URL)
        self.notify("opening the release notes", timeout=4.0)

    def action_show_output(self) -> None:
        # Palette-only (`^P` → "Output"). Captured tick output (bounded log
        # tail) in a dismissable overlay (ConfigScreen is a generic text modal).
        # Snapshot, not live.
        body = "\n".join(self._log_tail) or "(no tick output yet)"
        self.push_screen(ConfigScreen("slow / fast output", body))

    def action_dismiss_overlay(self) -> None:
        # Escape: close the help panel if open, else pop a modal back toward the
        # table (no-op on the base screen; modals with their own escape binding
        # handle it first). Named to avoid overriding Textual's async `action_back`.
        if self.query("HelpPanel"):
            with contextlib.suppress(Exception):
                self.action_hide_help_panel()
            return
        if len(self.screen_stack) > 1:
            self.pop_screen()

    # ---- actions ---------------------------------------------------------

    def action_sync(self) -> None:
        # Global key `s`. Full-cycle, never repo-scoped.
        print("kick: manual sync — running cycle now")
        self._kick_slow()

    def _row_act(self, fn: Callable[[str], object]) -> None:
        # Shared by the action_*_row methods below: resolve the highlighted
        # row's path once and invoke `fn` on it, no-op when no row is selected.
        path = self.query_one(WorktreeTable).current_path()
        if path:
            fn(path)

    def _blocked_by_dry(self, what: str) -> bool:
        """Refuse an outward row action under `cockpit watch --dry`.

        `--dry` gates the reconcile cycle, but a row key is a *separate* path to
        the same effects: `n`/`f` shell out to `cockpit new` (a real `git
        worktree add` + branch), `h` closes real cmux workspaces, and `a` types
        into a live Claude session. A flag documented as "never act" that still
        spawns a worktree on a keypress is worse than no flag, so the gate sits
        on the actions and not only on the tick.

        Deliberately NOT applied to `c`/`C`: those only *enqueue* a
        TeardownRequest, and `_drain_close_requests` already honours `dry` when
        the daemon drains one. Nor to `m`/`z`, which write prefs and cells under
        COCKPIT_HOME and reach nothing outside it.
        """
        if not self._dry:
            return False
        self.notify(f"{what} is disabled under --dry", severity="warning")
        return True

    def action_focus_row(self) -> None:
        if self._blocked_by_dry("focus/spawn"):
            return
        self._row_act(self._focus_worktree)

    def action_open_pr(self) -> None:
        self._row_act(self._open_pr_url)

    def action_open_ticket(self) -> None:
        self._row_act(self._open_ticket_url)

    def action_close_row(self) -> None:
        self._row_act(self._close_worktree)

    def action_force_close_row(self) -> None:
        self._row_act(lambda path: self._close_worktree(path, force=True))

    def action_mute_row(self) -> None:
        self._row_act(self._toggle_mute)

    def action_snooze_row(self) -> None:
        """`z` — snooze, wake, or open the pile, read off the cursor row:

        - on a repo's `▸ N snoozed` disclosure row → expand/collapse that fold,
          so the pile is reachable from the row that says it exists (the same
          shape as `h` on the `▸ N repos hidden` row);
        - anywhere else → toggle the row PR's snooze.

        One key for both because they're one concept: `z` is where the snoozed
        rows go and `z` is how you get them back.

        A stacked row snoozes its whole chain, so the chain membership is read
        here (`chain_paths`, the render's own record) and handed to the worker,
        the way `A` hands it the fold's paths — re-reading the table off a
        worker thread would race the render."""
        table = self.query_one(WorktreeTable)
        if SNOOZED_CAP in (table.current_capabilities() or frozenset()):
            self._toggle_snoozed_section(table.current_repo_name())
            return
        path = table.current_path()
        if path:
            self._toggle_snooze(path, table.chain_paths(path))

    def action_ask_row(self) -> None:
        """`a` — type a line and send it to this row's Claude session.

        The one manual send: your text, through the same gated path the
        daemon's automatic nudge uses. (`N` used to sit beside this with a
        hardcoded string; it was removed — it could not tell whose PR a row
        was, whether it had one, or what was wrong, so its message was wrong on
        review rows, PR-less rows and healthy ones. The automatic nudge, which
        knows all three, is untouched.) The modal is pushed here on
        the main thread (`push_screen` requires it) and the resolve+send runs on
        a worker, so the git/cmux round-trips never block the UI."""
        if self._blocked_by_dry("ask"):
            return
        table = self.query_one(WorktreeTable)
        # One key, meaning read off the cursor row — the `h` pattern. On a repo
        # group header there is no single session to reach, so `a` addresses the
        # whole repo; on a worktree row it addresses that row. The footer
        # relabels itself ("Ask repo") so the live meaning is always announced.
        if HEADER_CAP in (table.current_capabilities() or frozenset()):
            repo = self._repo_config_by_name(table.current_repo_name())
            if repo is None:
                self.notify("no repo under the cursor", severity="warning")
                return
            key = f"repo:{Path(os.path.expanduser(repo['path'])).resolve()}"
            screen = AskScreen(
                target=repo.get("name") or "", initial=self._ask_drafts.get(key, "")
            )
            self.push_screen(screen, lambda text: self._on_ask_repo(repo, key, text))
            return
        path = table.current_path()
        if not path:
            return
        # Restore a draft a previous send couldn't deliver. Keyed by row, not
        # global: a draft typed for one worktree must not surface when you press
        # `a` on a different one.
        screen = AskScreen(initial=self._ask_drafts.get(path, ""))
        self.push_screen(screen, lambda text: self._on_ask(path, text))
        # Reading cmux costs a subprocess, so the modal is pushed first and the
        # state hint lands a moment later — `a` stays instant.
        self._ask_state_hint(path, screen)

    def _on_ask(self, path_str: str, result: tuple[str, str] | None) -> None:
        self._route_ask(result, lambda text: self._send_ask(path_str, text), path_str)

    def _route_ask(self, result, send, key: str) -> None:
        """Apply an `AskScreen` outcome: send, drop the draft, or stash it.

        Escape stashes whatever was typed (stepping away to check something
        shouldn't cost it); an emptied box submitted with Enter *drops* the
        draft, which is the only way to retract one. Those two used to be the
        same `None` and so could not be told apart."""
        if not result:
            return
        outcome, text = result
        if outcome == "send" and text:
            send(text)
        elif outcome == "clear":
            self._ask_drafts.pop(key, None)
            self._ask_misses.pop(key, None)
        elif outcome == "cancel" and text:
            self._ask_drafts[key] = text

    def action_ask_snoozed(self) -> None:
        """`A` — type a line and send it to every session in the cursor row's
        snoozed fold, without expanding it first.

        `a` already overrides mute/snooze on a row (it passes no `pref_key`, so
        `should_nudge`'s `quiet` gate never runs), but reaching a snoozed row
        meant pressing `z` to unfold and then `a` per row — and the pile is
        exactly where a "back to this now" line wants to go to all of them at
        once. Scoped to the fold the cursor row belongs to, never every repo's:
        the row names one repo, so the key acts on one repo, the same rule `a`
        on a header follows. `cockpit broadcast` remains the reach-everything
        verb."""
        if self._blocked_by_dry("ask"):
            return
        table = self.query_one(WorktreeTable)
        # Resolved off `current_repo_name()`, so the key works from the `▸ N
        # snoozed` row itself, from a worktree row, or from the repo header —
        # the fold membership is the render's own (`snoozed_paths`), not a
        # re-derivation.
        repo_name = table.current_repo_name()
        paths = table.snoozed_paths(repo_name)
        if not paths:
            # `self.notify`, not `self._notify`: an action runs on the main
            # thread and `_notify` wraps `call_from_thread`, which raises there.
            self.notify("no snoozed rows under the cursor", severity="warning")
            return
        key = f"snoozed:{repo_name}"
        screen = AskScreen(
            target=f"{repo_name} snoozed", initial=self._ask_drafts.get(key, "")
        )
        self.push_screen(
            screen,
            lambda result: self._route_ask(
                result,
                lambda text: self._send_ask_snoozed(repo_name, paths, key, text),
                key,
            ),
        )

    @work(thread=True, group="nudge", exit_on_error=False)
    def _send_ask_snoozed(
        self, repo_name: str | None, paths: list[str], key: str, text: str
    ) -> None:
        # The same gated send as `a`, fanned over the fold's own rows. Delivery
        # is partial by construction exactly as it is on a repo header — these
        # sessions' states aren't visible from a collapsed fold either — so
        # `_fan_out_ask` reports the count and the gate's own reasons.
        #
        # The paths are the ones captured when the modal opened. A row that
        # woke in between simply has no live workspace under this set any more
        # and drops out; re-reading the table from a worker thread would race
        # the render instead.
        if not is_cmux():
            self._notify("ask requires cmux", severity="warning")
            return
        self._fan_out_ask(
            {Path(p).resolve() for p in paths},
            key,
            text,
            target=f"{repo_name} snoozed",
            tag="ask-snoozed",
            retry_key="A",
        )

    def _on_ask_repo(
        self, repo: dict, key: str, result: tuple[str, str] | None
    ) -> None:
        self._route_ask(result, lambda text: self._send_ask_repo(repo, key, text), key)

    @work(thread=True, group="nudge", exit_on_error=False)
    def _send_ask_repo(self, repo: dict, key: str, text: str) -> None:
        # `a` on a repo header: the same gated send as the per-row `a`, fanned
        # over the repo's own workspaces (`repo_worktree_paths`, which owns the
        # cwd-not-prefix matching rule `_park_workspaces` and `--repo` share).
        #
        # Delivery is PARTIAL by construction: these sessions' states are not
        # visible from the header row, so some will be mid-turn and refuse. The
        # count is therefore reported rather than assumed ("sent to 3 of 7"), or
        # a half-landed broadcast would look like a whole one.
        if not is_cmux():
            self._notify("ask requires cmux", severity="warning")
            return
        repo_path = Path(os.path.expanduser(repo["path"]))
        try:
            paths = repo_worktree_paths(
                repo_path, worktrees(repo_path, repo.get("branch_prefix", ""))
            )
        except (RuntimeError, OSError) as e:
            self._notify(f"ask: could not enumerate workspaces: {e}", severity="error")
            return
        self._fan_out_ask(
            paths,
            key,
            text,
            target=repo.get("name") or repo_path.name,
            tag="ask-repo",
            retry_key="a",
        )

    def _fan_out_ask(
        self,
        paths: set[Path],
        key: str,
        text: str,
        *,
        target: str,
        tag: str,
        retry_key: str,
    ) -> None:
        """Send one line to every live session rooted at `paths`, and report the
        partial delivery honestly. The shared tail of `a`-on-a-header and `A`;
        the callers differ only in which worktrees they resolve.

        Runs on the caller's worker thread — both entry points are already
        `@work(thread=True)`, and the cmux round-trips here must not block the
        UI."""
        try:
            # Self-excluded twice over: `workspace_cwds` drops $CMUX_WORKSPACE_ID
            # and `exclude` drops the ref we resolved — never ask our own TUI.
            listing = workspace_cwds()
            live = refs_at(listing, paths, exclude=self._self_ws)
        except (CmuxUnavailable, RuntimeError, OSError) as e:
            self._notify(f"ask: could not enumerate workspaces: {e}", severity="error")
            return
        # A retry must reach ONLY the sessions that missed. Re-sending to one
        # that already accepted would hand it the same instruction twice —
        # "rebase onto main and force-push" executed a second time is not a
        # harmless repeat. The misses are recorded per fan-out on a partial send;
        # intersected with what's live now, since a session can vanish between
        # attempts.
        pending = self._ask_misses.get(key)
        refs = [r for r in live if r in pending] if pending is not None else live
        if not refs:
            self._ask_drafts.pop(key, None)
            self._ask_misses.pop(key, None)
            self._notify(
                f"no sessions left to reach in {target}"
                if pending is not None
                else f"no open sessions in {target}",
                severity="warning",
            )
            return
        # Marked here, not in the draft, so a retry marks it once.
        sent_text = fan_out_text(text)
        skips: dict[str, str] = {}
        sent = sum(
            1 for ref in refs if nudge_if_idle(ref, sent_text, tag=tag, skips=skips)
        )
        # A busy session's miss is queued rather than left for a retry, and so
        # leaves `skips`: the retry filter must never reach a ref the queue will
        # also deliver to.
        queued = [
            ref
            for ref, reason in skips.items()
            if rest_pending(reason) and self._queue_ask(ref, sent_text, listing)
        ]
        for ref in queued:
            del skips[ref]
        tail = f" · {len(queued)} queued until idle" if queued else ""
        if sent == len(refs):
            self._ask_drafts.pop(key, None)
            self._ask_misses.pop(key, None)
            self._notify(f"sent to all {sent} session(s) in {target}")
        elif not skips:
            self._ask_drafts.pop(key, None)
            self._ask_misses.pop(key, None)
            self._notify(f"{target}: sent to {sent} of {len(refs)}{tail}")
        else:
            # Record the misses alongside the draft; the retry filter above
            # reads them.
            self._ask_drafts[key] = text
            self._ask_misses[key] = frozenset(skips)
            # Name the reasons rather than a bare count: "2 mid-turn, 1 parked"
            # tells you whether to retry now or later. `nudge_if_idle` reports
            # them, so they are the gate's own words, grouped and ordered by
            # `skip_summary` — the same order `cockpit broadcast` prints. A toast
            # has no room for the refs themselves, which is the only difference.
            why = ", ".join(f"{len(r)}× {reason}" for reason, r in skip_summary(skips))
            self._notify(
                f"{target}: sent to {sent} of {len(refs)}{tail} — {why}"
                f" · press {retry_key} to retry",
                severity="warning",
            )

    @work(thread=True, group="askhint", exit_on_error=False)
    def _ask_state_hint(self, path_str: str, screen: AskScreen) -> None:
        # Advisory pre-warning only. `nudge_if_idle` re-checks at send time and
        # stays the authority — a turn can end while you type, and that message
        # must still go through, so this never blocks the submit.
        if not is_cmux():
            return
        resolved = self._resolve_worktree(path_str)
        if resolved is None:
            return
        wt = resolved[1]
        ref = self._workspace_ref(wt)
        if ref is None:
            return
        who = wt.label or wt.short
        # The gate's OWN verdict, not a re-derivation of it: `rest_skip_reason`
        # runs the same `_idle_skip_reason` that `nudge_if_idle` gates on, so
        # the warning and the decision cannot disagree. (An earlier version read
        # raw signals here and mapped them itself — which promptly got the guard
        # order wrong, checking `parked` before the at-rest test.)
        reason = rest_skip_reason(ref)
        if reason is None:
            msg, warn = f"{who} is idle — ready", False
        else:
            outcome = "queued until idle" if rest_pending(reason) else "refused"
            msg, warn = f"{who} is {reason} — this will be {outcome}", True
        # The user may have escaped out while cmux was being read.
        if screen.is_attached:
            self.call_from_thread(screen.set_state_hint, msg, warn=warn)

    def _toggle_snoozed_section(self, repo_name: str | None) -> None:
        """Expand / collapse one repo's snoozed fold for this session. No key of
        its own — reached by `z`, Enter, or a click on the disclosure row.
        Re-renders locally (`_prime_table`): peeking at the pile is a pure cache
        read and must never cost a `gh` round-trip."""
        if repo_name is None:
            return
        self._show_snoozed ^= {repo_name}
        self._prime_table()

    def on_worktree_table_snoozed_toggle(
        self, event: WorktreeTable.SnoozedToggle
    ) -> None:
        """Click / Enter on a `▸ N snoozed` disclosure row → same as `z` there."""
        self._toggle_snoozed_section(event.repo_name)

    def action_hide_repo(self) -> None:
        """`h` — the one hide/unhide key, read off the cursor row:

        - on the `▸ N repos hidden` disclosure row → expand/collapse the parked repos
          (`_toggle_hidden_section`), so unhiding is reachable without a second
          keybinding to remember;
        - on a revealed parked repo's row → un-park it;
        - anywhere else → park the cursor row's whole repo.

        Park is repo-scoped, not row-scoped, so it works from a group header or
        any of its worktree rows. A parked repo goes dormant: `cycle_all` skips
        it entirely, so it costs no `gh` round-trip and gets no auto-spawn or
        nudge until un-parked. The repo stays registered in `config.json` — this
        is parking, not unregistering.

        Parking also clears the repo out of the *cmux sidebar* (`_park_workspaces`)
        — hiding the TUI row while its workspaces still sit in the sidebar would
        only move the clutter. Un-parking does not respawn them: a
        worktree-managed repo gets its workspaces back from the next slow tick's
        `_spawn_missing_workspaces`, a `use_worktree: false` one from `n`/`f`."""
        if self._blocked_by_dry("park"):
            return
        table = self.query_one(WorktreeTable)
        if HIDDEN_CAP in (table.current_capabilities() or frozenset()):
            self._toggle_hidden_section()
            return
        repo = self._repo_config_by_name(table.current_repo_name())
        if repo is None:
            self.notify("no repo under the cursor", severity="warning")
            return
        path = Path(os.path.expanduser(repo["path"]))
        name = repo.get("name") or path.name
        parked = toggle_hidden(path)
        self.notify(
            f"{name} hidden — h on the ▸ hidden row to reveal"
            if parked
            else f"{name} un-hidden"
        )
        if parked:
            # Shells out to git + cmux, so it runs on a worker; it republishes
            # the table itself when done.
            self._park_workspaces(path, repo.get("branch_prefix", ""))
            return
        # Local re-render only (git + cache cells, no network): parking must not
        # cost a `gh` round-trip, and un-parking picks up fresh data on the next
        # slow tick anyway.
        self._prime_table()

    @work(thread=True, group="park", exit_on_error=False)
    def _park_workspaces(self, repo_path: Path, branch_prefix: str) -> None:
        """Close the parked repo's cmux workspaces so it leaves the sidebar too.

        Workspace-only, like the `c` key on a primary checkout: no worktree is
        removed, no branch deleted, nothing uncommitted is touched — parking is
        not teardown, and the only thing lost is the terminal session.

        Matched by cwd against the repo's own worktrees (`repo_worktree_paths`),
        not by name. Two workspaces are always spared: the one the daemon itself
        runs in (closing it would kill this TUI) and any that isn't idle, since
        a running agent mid-turn shouldn't be cut off. A busy one is reported,
        never silently skipped."""
        try:
            paths = repo_worktree_paths(repo_path, worktrees(repo_path, branch_prefix))
            refs = refs_at(workspace_cwds(), paths, exclude=self._self_ws)
        except (CmuxUnavailable, RuntimeError, OSError) as e:
            print(f"park: could not enumerate workspaces for {repo_path}: {e}")
            return
        closed, busy = 0, 0
        for ref in refs:
            if not workspace_is_idle(ref):
                busy += 1
                continue
            if cmux_close_workspace_best_effort(ref):
                closed += 1
        if busy:
            self.call_from_thread(
                self.notify,
                f"{busy} workspace(s) still running — left open",
                severity="warning",
            )
        if closed or busy:
            print(f"park {repo_path.name}: closed {closed}, kept {busy} busy")
        self._publish_inventory()

    def _toggle_hidden_section(self) -> None:
        """Expand / collapse the parked repos for this session. No key of its
        own — reached by `h` or a click on the disclosure row. Re-renders locally
        (`_prime_table`): revealing must never cost a `gh` round-trip."""
        self._show_hidden = not self._show_hidden
        self._prime_table()

    def on_worktree_table_hidden_toggle(
        self, event: WorktreeTable.HiddenToggle
    ) -> None:
        """Click on the `▸ N repos hidden` disclosure row → same as `h` there."""
        self._toggle_hidden_section()

    def action_spawn_failures(self) -> None:
        """`F` / the header segment -- failed background spawns, from the payload
        the slow tick wrote. Reads nothing else."""
        self.push_screen(SpawnFailuresScreen(load_spawn_failures()))

    def action_brief(self) -> None:
        """`d` -- the Day view. Gathers on a worker, since commits and
        transcripts are file and git reads; never fetches, never re-baselines."""
        self._gather_brief()

    @work(thread=True, exclusive=True, group="brief")
    def _gather_brief(self) -> None:
        state = brief.load()
        payloads = brief.live(load_pr_payloads(), state)
        baseline = state.get("baseline")
        if not isinstance(baseline, dict):
            baseline = None
        since = (baseline.get("at") or baseline.get("date")) if baseline else None
        changes = (
            brief.diff(baseline.get("prs") or {}, brief.digest(payloads))
            if baseline
            else []
        )
        inboxes = load_ticket_inboxes()
        failures = load_spawn_failures()

        start: list[tuple[str, str, str]] = []
        commits: list[tuple[str, str, str, str]] = []
        links: dict[str, str] = {}
        since_ts = _epoch(since)
        hidden = load_hidden()
        for repo in repos_grouped_by_org(load_config()):
            path = Path(os.path.expanduser(repo["path"]))
            if not path.is_dir() or str(path.resolve()) in hidden:
                continue
            name = repo.get("name") or path.name
            try:
                wts = worktrees(path, repo.get("branch_prefix", ""))
            except (RuntimeError, OSError):
                wts = []
            for wt in wts:
                subject = f"{name} {wt.label}"
                links[subject] = f"focus:{wt.path}"
                wait = read_text(cwd_cache("session-wait", wt.path))
                if wait:
                    start.append(("session", subject, f"waiting on {wait}"))
                turns = transcript.turns_since(wt.path, since_ts) if since_ts else []
                if not wait and any(t == "error" for t, _ in turns):
                    start.append(("session", subject, "stopped on an API error"))
            if since:
                cache_name = repo_slug(self._cache_repo_name(repo))
                covered = {
                    brief.repo_and_number(c.key)[1]
                    for c in changes
                    if c.key.startswith(f"{cache_name}__pr-")
                }
                commits += [
                    (name, sha, author, subject)
                    for sha, author, subject in brief.commits(
                        log_since(path, since) or "", covered, user_name(path)
                    )
                ]

        for key, p in payloads.items():
            if p.get("cwd"):
                links[key] = f"focus:{p['cwd']}"
        for key, p in brief.needs_you(payloads):
            repo_label, number = brief.repo_and_number(key)
            subject = f"{repo_label}#{number} {p.get('title') or ''}"
            if p.get("cwd"):
                links[subject] = f"focus:{p['cwd']}"
            start.append(("pr", subject, str(p.get("nudge"))))
        for f in failures:
            start.append(
                ("spawn", f"{f.get('repo') or ''}#{f.get('pr', '')}", "spawn failed")
            )
        before = brief.ticket_baseline(baseline)
        inbox = [t for ts in inboxes.values() for t in ts if not t.get("in_flight")]
        new_tickets: dict[str, str] = {}
        for t in inbox:
            links[str(t.get("id"))] = f"start:{ticket_source(t)}"
            if before is not None and str(t.get("id")) not in before:
                subject = f"{t.get('handle') or t.get('id')} {t.get('title') or ''}"
                new_tickets[subject] = str(t.get("id"))
                links[subject] = f"start:{ticket_source(t)}"
                start.append(("ticket", subject, "new ticket"))
        handles = brief.ticket_handles(inboxes)
        for tid, handle in handles.items():
            if tid in links:
                links[handle] = links[tid]
        ranked, more = brief.start_here(start)
        in_start = {new_tickets[s] for _k, s, _r in ranked if s in new_tickets}
        counts = (
            (len(inbox), "ticket{s} in the inbox (T)"),
            (sum(1 for p in payloads.values() if p.get("snoozed")), "snoozed PR{s}"),
            (len(load_hidden()), "parked repo{s} (h)"),
        )
        screen = BriefScreen(
            since=baseline.get("date") if baseline else None,
            start=ranked,
            more=more,
            changes=changes,
            commits=commits,
            tickets=[
                (handles.get(tid, tid), title, what)
                for tid, title, what in brief.ticket_diff(
                    before,
                    brief.ticket_states(inboxes, payloads),
                    brief.ticket_titles(inboxes, payloads),
                )
                if tid not in in_start
            ]
            if before is not None
            else [],
            elsewhere=[
                f"{n} " + label.format(s="s" if n != 1 else "")
                for n, label in counts
                if n
            ],
            links=links,
        )
        self.call_from_thread(self.push_screen, screen)

    def on_brief_screen_follow(self, event: BriefScreen.Follow) -> None:
        """A click in the Day view: `f` on a worktree, or `enter` in `T` on a
        ticket. The Day view stays open, as the inbox does."""
        kind, _, value = event.target.partition(":")
        if kind == "start":
            self._start_ticket(value)
        elif kind == "focus" and not self._blocked_by_dry("focus/spawn"):
            self._focus_worktree(value)

    def action_ticket_inbox(self) -> None:
        """`T` — the ticket inbox: what to start, as opposed to how work is going.

        Reads the payloads the slow tick wrote and nothing else: no fetch, no
        `git worktree list`, no config walk. A ticket already in flight
        (`in_flight`, re-stamped every fast tick) is dropped here rather than at
        write time, so the list stays the exact complement of the main table
        without either surface knowing the other exists.

        An org whose tickets are all in flight drops out entirely — a header with
        nothing under it reads as a failed fetch, which is the one thing the
        collector works hardest never to show.

        The one config read is `_ticket_routes`, which resolves each ticket's
        candidate repos so a row can say where enter will land. It is stage one
        of the route only — offline, no fetch — and it happens once here rather
        than per row per repaint inside the screen.

        Not `--dry` gated on the way in: opening a read-only list reaches nothing
        outside the process. The spawn it can lead to is, in `_start_ticket`.
        """
        buckets: dict[str, list[dict]] = {}
        for bucket, tickets in sorted(load_ticket_inboxes().items()):
            live = [t for t in tickets if not t.get("in_flight")]
            if live:
                buckets[bucket] = live
        self.push_screen(TicketsScreen(buckets, _ticket_routes(buckets)))

    def on_tickets_screen_check(self, event: TicketsScreen.Check) -> None:
        """`c` in the inbox — diagnose one org's tracker setup, or every org.

        The inbox cannot explain an empty fold: a missing credential, a typo'd
        team key or board name, and a genuinely empty queue all reach the screen
        as the same absence. `lib/ticket_check.py` asks the questions the fetch
        can't, per repo in the bucket.

        Not `--dry` gated: it reads a tracker and writes nothing — no cell, no
        pill, no tracker mutation. The gate covers the keys that reach outside
        and *change* something.
        """
        self._run_ticket_check(event.bucket)

    def _run_ticket_check(self, bucket: str) -> None:
        """Push the progress overlay, then run the check against it.

        The overlay is pushed on the UI thread *before* the worker starts, so it
        is on screen for the first round-trip rather than after it, and so the
        worker has something to report into and read cancellation from.
        """
        title = f"tickets check: {bucket}" if bucket else "tickets check: all orgs"
        progress = CheckProgressScreen(title)
        self.push_screen(progress)
        self._ticket_check_worker(bucket, title, progress)

    @work(thread=True, group="ticket-check", exit_on_error=False)
    def _ticket_check_worker(
        self, bucket: str, title: str, progress: CheckProgressScreen
    ) -> None:
        """Run the check off the UI thread, then show it in a `ConfigScreen`.

        Threaded for the same reason `_route_ticket` is: up to three round-trips
        per repo. `""` means every configured bucket, which is what `c` on an
        empty inbox asks for — a bucket the tracker answered nothing for has no
        header row to stand on.

        `escape` cancels, and the cancellation is cooperative: a thread worker
        cannot be interrupted mid-fetch, so the only honest seam is the repo
        boundary `check_bucket`'s `on_repo` hook already marks. A cancelled run
        pushes no report — the overlay has already dismissed itself, and a
        half-finished diagnosis reads as a verdict.
        """
        from cockpit.lib.ticket_check import all_buckets, check_bucket, format_report

        cfg = load_config()
        buckets = [bucket] if bucket else all_buckets(cfg)
        reports = []
        try:
            for b in buckets:
                reports.append(
                    format_report(
                        b,
                        check_bucket(cfg, b, on_repo=self._check_progress(progress, b)),
                    )
                )
        except _CheckCancelled:
            return
        except (OSError, RuntimeError) as e:
            reports = [f"the check could not finish: {e}"]
        body = "\n\n".join(reports) or "(nothing configured)"
        self.call_from_thread(self._show_check_report, progress, title, body)

    def _show_check_report(
        self, progress: CheckProgressScreen, title: str, body: str
    ) -> None:
        """Swap the overlay for the report (UI thread).

        One hop rather than a dismiss and a push, so the two can't interleave
        with anything the user pressed in between.
        """
        if progress in self.screen_stack:
            progress.dismiss()
        self.push_screen(ConfigScreen(title, body))

    def _check_progress(
        self, progress: CheckProgressScreen, bucket: str
    ) -> Callable[[str], None]:
        """The `on_repo` hook: repaint the overlay, or abort if it was cancelled."""

        def report(repo: str) -> None:
            if progress.cancelled:
                raise _CheckCancelled
            self.call_from_thread(progress.set_status, f"{bucket} · {repo}")

        return report

    def on_tickets_screen_start(self, event: TicketsScreen.Start) -> None:
        """`enter` on a ticket row — the inbox stays open behind the spawn.

        A message rather than the screen's dismiss value, because the inbox is a
        list you work down: popping it on the first `enter` meant re-opening and
        re-folding it per ticket.
        """
        self._start_ticket(event.source)

    def _start_ticket(self, source: str | None) -> None:
        """Spawn a worktree for the chosen ticket (UI thread).

        The source is a ticket URL or id — a string `cockpit new` already routes,
        so this adds no spawn machinery of its own. What it does add is a repo:
        `cockpit new` falls back to cwd discovery when routing can't name one,
        and this caller's cwd is the *daemon's own*, so that fallback cut two
        worktrees off whichever repo the daemon happened to be standing in — an
        ambiguous Trello card landed on `dotfiles`. The repo therefore always
        travels as an explicit `--repo`, whether routing resolved it or the user
        picked it.

        Routing is `tickets.route_ticket_repos`, reused rather than
        re-derived. A URL carrying its repo (a GitHub issue) skips it — the nwo
        *is* the answer — but is still checked against the config, since spawn
        falls back to the cwd there too.

        The header names a team and routing picks the repo, so this is the one
        place that choice can surface, and it surfaces two ways. No candidate
        survives both stages — nothing claims the ticket — and it refuses
        loudly, since there is nothing to offer. Several survive and it *asks*
        (`RepoPickScreen`): the many-repos-one-team config is legitimate and so
        is a ticket spanning two of them, so there is nothing left to derive.
        """
        if not source:
            return
        if self._blocked_by_dry("start a ticket"):
            self._release_ticket(source)
            return
        from cockpit.lib.config import find_repo_by_nwo
        from cockpit.lib.git import url_host

        _mode, value, nwo_hint = detect_source(source)
        if nwo_hint:
            match = find_repo_by_nwo(nwo_hint, url_host(source))
            if match is None:
                self._refuse_ticket(nwo_hint, source)
                return
            self._launch_spawn(_with_repo(source, str(match["name"])), None)
            return
        self._route_ticket(source, value)

    @work(thread=True, group="ticket", exit_on_error=False)
    def _route_ticket(self, source: str, ref: str) -> None:
        """Resolve the ticket's repo off the UI thread, then spawn or refuse.

        Threaded because stage two of the route is a provider `narrow_repos`
        call, which reaches the tracker. Stage one is free, so the common
        single-candidate ticket never waits on anything.

        A failed route is treated as no candidates rather than as an ambiguity:
        offering a picker built from an exception would be offering a guess.
        """
        try:
            repos = route_ticket_repos(source)
        except (OSError, RuntimeError) as e:
            print(f"start ticket: could not route {ref}: {e}")
            repos = []
        if len(repos) == 1:
            self.call_from_thread(
                self._launch_spawn, _with_repo(source, repos[0]), None
            )
        elif repos:
            self.call_from_thread(self._pick_ticket_repo, source, ref, repos)
        else:
            self.call_from_thread(self._refuse_ticket, ref, source)

    def _pick_ticket_repo(self, source: str, ref: str, repos: list[str]) -> None:
        """Ask which of `repos` the ticket belongs in, then spawn there.

        Pushed over the still-open inbox, which is what dismissing it returns to.
        Cancelling starts nothing — the ticket keeps its row, and gives back the
        `starting…` mark the inbox put on it.
        """

        def _chosen(repo: str | None) -> None:
            if repo:
                self._launch_spawn(_with_repo(source, repo), None)
            else:
                self._release_ticket(source)

        self.push_screen(RepoPickScreen(ref, repos), _chosen)

    def _refuse_ticket(self, ref: str, source: str) -> None:
        self._release_ticket(source)
        self._notify(
            f"{ref}: no configured repo routes that ticket — "
            "press n to start it and pick a repo",
            severity="warning",
        )

    def _release_ticket(self, source: str) -> None:
        """Take back the inbox's `starting…` mark when nothing was launched.

        The mark is optimistic — the inbox paints it on the keypress, before the
        paid routing tiebreak has said whether the ticket goes anywhere — so the
        two paths that decline (an unroutable ticket, a cancelled picker) owe it
        back. The inbox may have been dismissed in the meantime, which is why
        this walks the stack rather than holding a reference.
        """
        for screen in self.screen_stack:
            if isinstance(screen, TicketsScreen):
                screen.release(source)

    def action_new_workspace(self) -> None:
        if self._blocked_by_dry("new workspace"):
            return
        # Spawn a worktree + workspace from the typed source (the `cockpit new`
        # path). The modal offers a repo picker (when more than one is
        # configured) so a bare branch name can be routed to any repo; it
        # defaults to the cursor row's repo, which sets spawn.py's cwd. A
        # `use_worktree: false` repo instead gets one named checkout workspace —
        # the modal prefills its name and blocks a second once one exists. A
        # parked repo stays offered but sinks to the bottom, dimmed; spawning
        # into one un-parks it (`_spawn_new`).
        cfg_repos = load_config().get("repos", []) or []
        repos = [
            (
                repo.get("name") or Path(os.path.expanduser(repo["path"])).name,
                str(Path(os.path.expanduser(repo["path"]))),
            )
            for repo in cfg_repos
        ]
        live = self._live_workspace_paths()
        parked = load_hidden()
        hidden_paths = {p for _name, p in repos if str(Path(p).resolve()) in parked}
        no_worktree_paths: set[str] = set()
        busy_paths: set[str] = set()
        for repo in cfg_repos:
            if repo.get("use_worktree", True):
                continue
            path = str(Path(os.path.expanduser(repo["path"])))
            no_worktree_paths.add(path)
            if Path(path).resolve() in live:
                busy_paths.add(path)
        # Default to the cursor row's repo — resolved by repo name so a group-
        # header row (where `current_path()` is None) still preselects its repo.
        default_repo = self._repo_config_by_name(
            self.query_one(WorktreeTable).current_repo_name()
        )
        default_path = (
            str(Path(os.path.expanduser(default_repo["path"])))
            if default_repo
            else None
        )
        self.push_screen(
            NewWorkspaceScreen(
                repos,
                default_path,
                no_worktree_paths=no_worktree_paths,
                busy_paths=busy_paths,
                hidden_paths=hidden_paths,
            ),
            self._spawn_new,
        )

    def _repo_config_by_path(self, path: str | None) -> dict | None:
        """The full config dict for the repo whose path resolves to `path`."""
        if not path:
            return None
        target = Path(path).resolve()
        repos: list[dict] = load_config().get("repos", []) or []
        for repo in repos:
            if Path(os.path.expanduser(repo["path"])).resolve() == target:
                return repo
        return None

    def _spawn_new(self, result: tuple[str, str | None] | None) -> None:
        # Modal callback (UI thread): `(source, repo_path)` or `None`/blank when
        # cancelled. The repo_path the user chose becomes spawn.py's cwd, so its
        # cwd-based discovery routes a bare name into the selected repo. For a
        # `use_worktree: false` repo the source IS a workspace name → spawn a
        # named checkout workspace (`--cwd <path> --name <name>`), no worktree.
        if not result:
            return
        import shlex

        source, cwd = result
        if not source or not source.strip():
            return
        name = source.strip()
        repo = self._repo_config_by_path(cwd)
        # Spawning into a parked repo un-parks it: the repo has to be live for
        # the slow tick `_launch_spawn` kicks to reconcile the new worktree at
        # all (`cycle_all` skips parked repos), and asking for a workspace there
        # is the plainest possible statement that it isn't dormant any more.
        # `notify` directly, not `_notify` — this is the UI thread.
        if cwd and is_hidden(cwd):
            toggle_hidden(cwd)
            label = (repo or {}).get("name") or Path(cwd).name
            self.notify(f"{label} un-hidden — creating a workspace there")
            # Local re-render so the repo leaves the `▸ N repos hidden` fold now
            # rather than whenever the kicked cycle finishes (same as `h`).
            self._prime_table()
        if repo is not None and not repo.get("use_worktree", True) and cwd:
            spawn_source = f"--cwd {shlex.quote(cwd)} --name {shlex.quote(name)}"
        else:
            spawn_source = name
        self._launch_spawn(spawn_source, cwd)

    def on_data_table_row_highlighted(self, event: object) -> None:
        # Arrow-key navigation moves the row cursor → re-gate the footer's row
        # keys to the newly highlighted row (cache-cell reads only, no network).
        self._refresh_footer_caps()

    def on_worktree_table_focus_request(
        self, event: WorktreeTable.FocusRequest
    ) -> None:
        # Enter / double-click focuses the row's workspace (same as `f`); the
        # table raises FocusRequest only for those, so single-click never yanks
        # cmux focus.
        self._focus_worktree(event.path)

    def on_worktree_table_new_request(self, event: WorktreeTable.NewRequest) -> None:
        # Double-click on a repo header row → same as `n`. action_new_workspace
        # defaults the modal's repo picker to the cursor row's repo, which the
        # click already moved onto the header.
        self.action_new_workspace()

    def _resolve_worktree(self, path_str: str) -> tuple[dict, Worktree] | None:
        """Map a row's worktree-path key back to its (repo config, Worktree).

        Re-derives from `git worktree list` per configured repo — inventory is
        derived, not stored, so a keypress resolves against live state."""
        target = Path(path_str).resolve()
        for repo in load_config().get("repos", []):
            rp = Path(os.path.expanduser(repo["path"]))
            if not rp.is_dir():
                continue
            repo_name = repo.get("name") or rp.name
            try:
                # `sidebar_tag` matters here: `f` spawns through
                # `spawn_pr_workspace` / `spawn_orphan_workspace`, both of which
                # name the workspace `wt.workspace_name`. An untagged Worktree
                # would spawn under the bare label and the daemon's next rename
                # pass would correct it a tick later.
                for wt in worktrees(
                    rp,
                    repo.get("branch_prefix", ""),
                    repo_name,
                    repo.get("sidebar_tag", ""),
                ):
                    if wt.path.resolve() == target:
                        return repo, wt
            except (RuntimeError, OSError):
                continue
        return None

    @staticmethod
    def _workspace_ref(wt: Worktree) -> str | None:
        # First of possibly several: a `use_worktree: false` repo hosts more
        # than one session at a single cwd, and a row-targeted key wants one.
        return next(iter(refs_at(workspace_cwds(), [wt.path])), None)

    @staticmethod
    def _workspace_ref_by_name(name: str) -> str | None:
        return next((ref for ref, n in workspace_names().items() if n == name), None)

    def _notify(
        self, message: str, *, severity: str = "information", timeout: float = 4.0
    ) -> None:
        """Toast feedback, safe from a worker thread. The log pane is removed,
        so a `print` is invisible — a notification is the only on-screen cue."""
        self.call_from_thread(self.notify, message, severity=severity, timeout=timeout)

    def _select_and_notify(self, ref: str, done: str, wt: Worktree) -> None:
        # `check=True` so a refused select (a limux older than 0.1.23 has no
        # such verb) is reported, not toasted as focused.
        who = wt.label or wt.short
        try:
            select_workspace(ref, check=True)
        except (RuntimeError, FileNotFoundError, SystemExit):
            self._notify(
                f"{who} is open, but {resolve_tool()} could not focus it",
                severity="warning",
            )
            return
        self._notify(f"{done} {who}")

    @work(thread=True, group="focus", exit_on_error=False)
    def _focus_worktree(self, path_str: str) -> None:
        # `f`: get me into this row's session. Focus the row's workspace,
        # spawning one first when it doesn't have one — a single "take me there"
        # verb (the former `w`/open key folds in here: focus was just spawn's
        # trailing step). The spawn reuses the daemon's exact spawn+pill helpers,
        # so an `f`-spawned workspace is indistinguishable from a daemon-spawned
        # one; the next tick adopts it by cwd (path-keyed, not pill-keyed) so it
        # is never double-spawned. Spawning is not a cache write, so the
        # daemon-is-sole-writer invariant still holds.
        backend = resolve_tool()
        if backend == "none":
            self._notify("open: no workspace backend (tool=none)", severity="warning")
            return
        resolved = self._resolve_worktree(path_str)
        if resolved is None:
            self._notify(f"open: no worktree at {path_str}", severity="error")
            return
        repo, wt = resolved
        repo_name = repo.get("name") or Path(os.path.expanduser(repo["path"])).name
        # Re-read live workspaces just before spawning to shrink the window in
        # which the slow tick could spawn the same workspace concurrently. A
        # `use_worktree: false` repo's main checkout can host several sessions all
        # rooted at the same cwd, so cwd-matching can't single out "the repo's
        # session" — its canonical session is the one named after the repo. Prefer
        # that name match there, falling back to the cwd match (and, if none, a
        # spawn).
        ref = None
        if not repo.get("use_worktree", True):
            ref = self._workspace_ref_by_name(repo_name)
        if ref is None:
            ref = self._workspace_ref(wt)
        if ref is None and (host := read_text(cwd_cache("held-by", wt.path))):
            # Another workspace's session `cd`'d in; spawning would duplicate it.
            ref = next(iter(refs_at(workspace_cwds(), [Path(host)])), None)
        if ref is not None:
            self._select_and_notify(ref, "focused", wt)
            return
        payload = (
            find_pr_payload(wt.branch, self._cache_repo_name(repo))
            if wt.branch
            else None
        )
        seed = auto_prompt(load_config(), repo)
        if payload:
            pr = _pr_from_payload(payload)
            new_ref = spawn_pr_workspace(
                pr,
                wt,
                pref=load_pref(pref_key(self._cache_repo_name(repo), pr.number)),
                strip_env=credential_env_names(),
                deny=deny_tools(repo_entry=repo),
                sidebar_color=repo.get("sidebar_color"),
                seed=seed,
                actor="tui",
            )
        else:
            # No payload is also what a coworker's fork-PR worktree looks like:
            # the daemon never caches a foreign cross-repo PR.
            new_ref = spawn_orphan_workspace(
                wt,
                strip_env=credential_env_names(),
                deny=deny_tools(repo_entry=repo),
                review=head_is_foreign(
                    wt.branch, wt.path, self_user_for_host(origin_host(wt.path))
                ),
                sidebar_color=repo.get("sidebar_color"),
                seed=seed,
                actor="tui",
            )
        if new_ref is None:
            self._notify(f"open failed: {wt.label or wt.short}", severity="error")
            return
        self._select_and_notify(new_ref, "opened + focused", wt)
        self.call_from_thread(
            self._kick_slow, str(Path(os.path.expanduser(repo["path"])))
        )

    def _pr_payload_for_path(self, path_str: str) -> dict | None:
        """The cached PR payload for the row at `path_str` (resolves git), or
        None when the row has no worktree or no cached PR."""
        resolved = self._resolve_worktree(path_str)
        if resolved is None:
            return None
        repo, wt = resolved
        return find_pr_payload(wt.branch, self._cache_repo_name(repo))

    @work(thread=True, group="open", exit_on_error=False)
    def _open_pr_url(self, path_str: str) -> None:
        payload = self._pr_payload_for_path(path_str)
        if not payload or not payload.get("url"):
            self._notify("no PR for this row", severity="warning")
            return
        self.call_from_thread(self.open_url, payload["url"])
        self._notify(f"opening PR #{payload.get('number')}")

    @work(thread=True, group="open", exit_on_error=False)
    def _open_ticket_url(self, path_str: str) -> None:
        # Open the row's delivered ticket. The URL the daemon already resolved
        # into the cached block wins (`cycle._stamp_ticket_urls`) — it is the
        # exact string the Ticket cell's hyperlink carries, so the key and the
        # click can't send you to two different places, and for the three
        # footer-reading providers it saves a `gh pr body` on every press.
        #
        # The live resolve stays as the fallback for a block written before the
        # field existed (or one whose URL didn't resolve that cycle):
        # provider-neutral, routed through the repo's `TicketProvider.ticket_url`
        # (`tickets.provider_for`). GitHub builds the URL deterministically from
        # the ref + the PR's repo nwo; Linear reads the exact `Linear: [ID](url)`
        # footer link out of the PR body (its canonical URL can't be
        # hand-constructed).
        resolved = self._resolve_worktree(path_str)
        if resolved is None:
            self._notify("no worktree for this row", severity="warning")
            return
        repo, wt = resolved
        provider = provider_for(load_config(), repo)
        if provider is None:
            self._notify("tickets not enabled for this repo", severity="warning")
            return
        payload = find_pr_payload(wt.branch, self._cache_repo_name(repo))
        tickets = ((payload or {}).get("ticket") or {}).get("tickets") or []
        if not payload or not tickets:
            self._notify("no ticket for this row", severity="warning")
            return
        ticket_id = str(tickets[0].get("id", ""))
        url = str(tickets[0].get("url") or "") or provider.ticket_url(
            ticket_id,
            repo_nwo=_nwo_from_pr_url(payload.get("url")),
            repo_dir=wt.path,
            pr_number=payload["number"],
        )
        if not url:
            self._notify(f"no URL for ticket {ticket_id}", severity="warning")
            return
        self.call_from_thread(self.open_url, url)
        self._notify(f"opening ticket {ticket_id}")

    @work(thread=True, group="close", exit_on_error=False)
    def _close_worktree(
        self, path_str: str, *, force: bool = False, quiet: bool = False
    ) -> None:
        # `c`: refuse on any blocker. `C` (force): override the *soft* open-PR
        # blocker only — hard blockers (uncommitted/unlanded, via
        # `worktree_state_blockers`) still refuse, so force never discards local
        # work. Teardown is enqueued + drained by the daemon (sole writer).
        #
        # `quiet` suppresses only the no-such-worktree toast, for the sidebar-X
        # path (`_on_workspace_closed`), where the closed workspace is routinely
        # not one of ours. Every refusal still toasts — the X gives no other
        # feedback, so a silent one would read as a successful close.
        resolved = self._resolve_worktree(path_str)
        if resolved is None:
            if not quiet:
                self._notify(f"close: no worktree at {path_str}", severity="error")
            return
        repo, wt = resolved
        # nwo name, not the config label — `resolve_pr_state`/teardown key the PR
        # cache by it (`find_pr_payload`, `delete_pr_caches_for_branch`), and the
        # daemon wrote those files under the nwo. A label mismatch here would
        # misresolve PR state and leave the cache files undeleted on teardown.
        repo_name = self._cache_repo_name(repo)
        repo_dir = Path(os.path.expanduser(repo["path"]))
        prefix = repo.get("branch_prefix", "")
        # Ownership picks the commit guard: ours holds until the work lands,
        # someone else's closes once their branch is pushed (review over).
        is_mine = wt.branch.startswith(prefix) if (prefix and wt.branch) else True

        # Resolve the PR state ONCE (cache first, one live `gh` fallback) so an
        # out-of-band squash/rebase merge the slow tick never cached as MERGED
        # doesn't false-flag the branch as unlanded — a HARD block `C` can't
        # override. Both the hard gate and the open-PR soft gate read this.
        state, pr_number = resolve_pr_state(wt.path, wt.branch, repo_name)
        pr_is_merged = state == "MERGED"

        # Hard blockers (dirty/unlanded) refuse even under force. A primary
        # checkout (`use_worktree: false`) relaxes the unlanded guard only while
        # it stays on its default branch (a workspace-only close — nothing
        # removed). Parked on a feature branch it's a branch teardown (checkout
        # default + `git branch -D`), so the guard must stand; pass
        # `is_primary=False` there. `default is None` (off-GitHub) can't delete,
        # so it stays workspace-only. `teardown` skips `git worktree remove`
        # either way.
        default_branch = origin_head_branch(repo_dir)
        on_default = default_branch is None or wt.branch == default_branch
        ws_only_close = wt.is_primary and on_default
        hard = worktree_state_blockers(
            wt.path,
            branch=wt.branch,
            is_mine=is_mine,
            pr_merged=pr_is_merged,
            is_primary=ws_only_close,
        )
        if hard:
            self._notify(
                f"close refused {wt.label or wt.short}: "
                + "; ".join(hard)
                + " — commit/push/merge first (C does not override this)",
                severity="warning",
            )
            return
        if not force and state == "OPEN" and pr_number is not None:
            self._notify(
                f"close refused {wt.label or wt.short}: "
                f"PR #{pr_number} is OPEN — press C to force",
                severity="warning",
            )
            return

        ref = self._workspace_ref(wt)
        names = workspace_names()
        req = TeardownRequest(
            ref=ref or wt.branch or wt.short,
            name=(names.get(ref, "") if ref else ""),
            worktree_path=wt.path,
            branch=wt.branch,
            repo_path=repo_dir,
            repo_name=repo_name,
            forced=force,
            is_mine=is_mine,
            # Delete on merge, or when tearing down a primary checkout's feature
            # branch (workspace-only closes on the default branch keep it).
            delete_branch=pr_is_merged or (wt.is_primary and not on_default),
        )
        enqueue(req)
        self._notify(f"queued {'force-' if force else ''}close: {wt.label or wt.short}")
        if warning := close_warning(wt.path):
            self._notify(f"{wt.label or wt.short}: {warning}", severity="warning")
        self.call_from_thread(self._kick_slow, str(repo_dir))

    def _resolve_row_pref(
        self, path_str: str, verb: str, *, quiet: bool = False
    ) -> tuple[dict, Worktree, int, str, NudgePref] | None:
        # Shared prologue for the two per-PR pref keys (`m` mute, `z` snooze):
        # resolve the row's worktree, read its PR number off the daemon-written
        # `pr-num` cell, and load the pref. `verb` only names the action in the
        # failure toasts. None when the row has no worktree or no PR.
        #
        # `quiet` drops those toasts, for `z` resolving the *other* members of a
        # stacked chain: the user pressed one row, so a member that has gone
        # away between the render and the keypress is one fewer PR to write, not
        # a failure to report.
        #
        # Returns the `pref_key` alongside the number so the caller saves under
        # the same repo-scoped key this loaded — a bare number is shared with
        # every other repo's PR of that number.
        resolved = self._resolve_worktree(path_str)
        if resolved is None:
            if not quiet:
                self._notify(f"{verb}: no worktree at {path_str}", severity="error")
            return None
        repo, wt = resolved
        raw = read_text(cwd_cache("pr-num", wt.path)) if wt.branch else ""
        try:
            pr = int(raw)
        except ValueError:
            if not quiet:
                self._notify(
                    f"{verb}: no PR for {wt.label or wt.short}", severity="warning"
                )
            return None
        key = pref_key(self._cache_repo_name(repo), pr)
        return repo, wt, pr, key, load_pref(key)

    def _repaint_pref(self, repo: dict, wt: Worktree, pr: int, pref: NudgePref) -> None:
        # Land a `m`/`z` keypress on the row it was pressed on, instead of at the
        # end of the kicked cycle. The pref file is the authority for mute and
        # snooze — the daemon derives neither — so re-stamping the PR snapshot
        # and its `pr-muted`/`pr-snoozed` cells from it is the same value the
        # cycle would write, minus the `gh` round-trip; the kick still follows
        # for everything that *is* derived (pills, sidebar folds, the nudge).
        # Worker-thread only: `_publish_inventory` marshals its own render.
        restamp_pref(self._cache_repo_name(repo), pr, wt.path, pref)
        self._publish_inventory()

    @work(thread=True, group="mute", exit_on_error=False)
    def _toggle_mute(self, path_str: str) -> None:
        # Toggle the row PR's nudge-mute (full mute, no expiry — same as
        # `cockpit nudge mute`). Writes a NudgePref; the 🔇 glyph and the
        # footer's Mute/Unmute label follow immediately via `_repaint_pref`,
        # while the kicked slow tick republishes the pills.
        got = self._resolve_row_pref(path_str, "mute")
        if got is None:
            return
        repo, wt, pr, key, pref = got
        pref.muted = not pref.muted
        pref.until = None
        pref.reason = "muted from TUI" if pref.muted else ""
        save_pref(key, pref)
        self._repaint_pref(repo, wt, pr, pref)
        self._notify(
            f"{'muted' if pref.muted else 'unmuted'} {wt.label or wt.short} (#{pr})"
        )
        self.call_from_thread(
            self._kick_slow, str(Path(os.path.expanduser(repo["path"])))
        )

    def _apply_snooze(
        self, repo: dict, wt: Worktree, pr: int, key: str, pref: NudgePref, *, on: bool
    ) -> None:
        # Write one PR's snooze, in the direction the pressed row decided, and
        # re-stamp its cells. No toast and no publish: `_toggle_snooze` says it
        # once for the chain and renders once at the end.
        if on:
            # nwo name, not the config label — the daemon wrote the payload under
            # the nwo (`_cache_repo_name`). Keying by the label misses every file,
            # so `wake_on` would be built from an empty payload ("0|") and the very
            # next slow tick would wake the snooze it just set.
            payload = (
                fetch_wake_snapshot(wt.path, pr, self_approval_only())
                or find_pr_payload(wt.branch, self._cache_repo_name(repo))
                or {}
            )
            pref.snoozed = True
            pref.wake_on = wake_signature(
                int(payload.get("total") or 0), str(payload.get("review") or "")
            )
            pref.wake_nudge = str(payload.get("nudge") or "")
            pref.wake_head = str(payload.get("headRefOid") or "")
            # A snooze supersedes a mute: mute wins everywhere it's read (glyph,
            # sidebar fold, `quiet`), so leaving it set would silently swallow
            # both the fold and its wake. Snooze is the narrower ask, so it takes
            # over — press `m` again for an indefinite mute.
            pref.muted = False
            pref.until = None
            pref.reason = ""
        else:
            pref.snoozed = False
            pref.wake_on = ""
            pref.wake_nudge = ""
            pref.wake_head = ""
        save_pref(key, pref)
        restamp_pref(self._cache_repo_name(repo), pr, wt.path, pref)

    @work(thread=True, group="mute", exit_on_error=False)
    def _toggle_snooze(self, path_str: str, chain: list[str] | None = None) -> None:
        # Toggle the row PR's snooze: "I've read this, it's someone else's turn".
        # Silences the nudge like a mute AND sinks the row into the sidebar's
        # trailing `snoozed` fold — but expires on an *event*, not a clock. Both
        # wake snapshots (review activity + the PR's current actionable issue)
        # come from a live `fetch_wake_snapshot` (the cached payload is only the
        # fallback when gh can't answer), and the
        # slow tick clears the snooze as soon as the live PR disagrees with
        # either (`cycle._resolve_prefs`).
        #
        # `chain` is every row in the pressed row's stacked-PR chain (the table's
        # own `chain_paths`), and the whole chain takes the direction the pressed
        # row decided — a stack is one unit of attention on screen, so it has to
        # be one in the pref store too. A mixed chain therefore converges rather
        # than staying half-snoozed.
        got = self._resolve_row_pref(path_str, "snooze")
        if got is None:
            return
        repo, wt, pr, key, pref = got
        on = not pref.snoozed
        self._apply_snooze(repo, wt, pr, key, pref, on=on)
        others = 0
        for member in chain or []:
            if member == path_str:
                continue
            got_member = self._resolve_row_pref(member, "snooze", quiet=True)
            if got_member is not None:
                self._apply_snooze(*got_member, on=on)
                others += 1
        stacked = f" +{others} stacked" if others else ""
        row = f"{wt.label or wt.short} (#{pr}){stacked}"
        self._notify(
            f"snoozed {row} — wakes on a new comment, review, or CI/conflict issue"
            if on
            else f"woke {row}"
        )
        self._publish_inventory()
        # Follow the row. The publish above has just re-rendered, and a snooze can
        # fold the row away — `update_inventory` restores the cursor by *index*,
        # so it would come to rest on whichever unrelated worktree slid up into
        # that slot, reading as a dropped keypress. Land on the row while it's
        # still rendered, else on the fold that swallowed it.
        self.call_from_thread(self._follow_snoozed_row, repo, wt)
        # Full-cycle kick, deliberately unlike every other row action's
        # repo-scoped one. `z` is the only keypress that changes *sidebar fold*
        # membership, and `cycle_all` builds `folds` only when `only_repo is
        # None` — so under a scoped kick `_reconcile_review_groups` never runs
        # and the `<repo> snoozed (N)` fold lags by up to a full slow interval
        # while everything else (`pr-snoozed`, the TUI fold, the row band, the
        # nudge going quiet) has already landed. The cost is one `gh` round-trip per repo on
        # a background worker — the same work the periodic tick does anyway, so
        # this moves the schedule rather than adding steady-state load. Do *not*
        # "fix" it instead by building folds under `only_repo`: a bucket holding
        # no ref from the scoped repo matches nothing and is dissolved by the
        # pass's sweep, taking every other org's fold down with it.
        self.call_from_thread(self._kick_slow)

    def _follow_snoozed_row(self, repo: dict, wt: Worktree) -> None:
        """Put the cursor where the row the user just pressed `z` on now lives —
        the row itself when it is still rendered, else the fold that swallowed
        it. UI thread only (called via `call_from_thread` after the repaint's
        render).

        It asks the table rather than predicting from the pref, because "I
        snoozed it and the fold is shut" does **not** imply the row folded away:
        `_split_snoozed` folds at *chain* granularity, so a snooze on a stack
        member below the tip folds nothing. Predicting would then yank the cursor
        onto a fold whose count didn't change — the same dropped-keypress feel
        this exists to prevent, inverted. A miss on both leaves the cursor where
        `update_inventory` put it, the pre-existing behaviour."""
        table = self.query_one(WorktreeTable)
        name = repo.get("name") or Path(os.path.expanduser(repo["path"])).name
        if table.move_cursor_to_key(str(wt.path)) or table.move_cursor_to_key(
            snoozed_row_key(name)
        ):
            self._refresh_footer_caps()

    @work(thread=True, group="nudge", exit_on_error=False)
    def _send_ask(self, path_str: str, text: str) -> None:
        # Routed through `nudge_if_idle` rather than a raw `cmux send` so the whole
        # idle-gate story applies — a mid-turn or permission-pending session
        # refuses it instead of having the text typed into a y/n prompt. No
        # pref_key: a deliberate keypress overrides mute/snooze.
        # `nudge_if_idle` collapses the text to one line (see
        # `cmux.one_line`). Writes no cache cell.
        if not is_cmux():
            self._notify("ask requires cmux", severity="warning")
            return
        resolved = self._resolve_worktree(path_str)
        if resolved is None:
            self._notify(f"ask: no worktree at {path_str}", severity="error")
            return
        repo, wt = resolved
        ref = self._workspace_ref(wt)
        if ref is None:
            self._notify(
                f"ask: no workspace for {wt.label or wt.short} — press f first",
                severity="warning",
            )
            return
        # `a` carries the typed line and nothing else. It used to append the
        # worktree's pending diff-viewer comments, which made sense while `d`
        # let you review from the dashboard; with the diff now opened by
        # `cockpit diff` *inside* the workspace, whoever leaves a note is
        # already in the session that has to act on it, and the round-trip out
        # to a row and back was the whole cost. Reading and retiring them is
        # `cockpit diff --comments` / `--ack`. **Do not** re-attach them here.
        #
        # The gate's own verdict, so a refusal names its cause instead of
        # listing every cause it might have been — the same reasons the header
        # fan-out prints, and the same ones the modal's advisory hint showed.
        # "not at rest (Needs input)" and "mid-turn" call for different
        # responses, and only the first tells you the session needs a turn
        # completed by hand before `a` can ever reach it.
        skips: dict[str, str] = {}
        who = wt.label or wt.short
        if nudge_if_idle(ref, text, tag="ask", skips=skips):
            self._ask_drafts.pop(path_str, None)
            self._notify(f"sent to {who}")
            return
        why = skips.get(ref, "not idle")
        # A session that is only *busy* gets the line queued for the fast tick
        # (`lib/ask_queue.py`); the cause stays in the toast, since
        # "not at rest (Needs input)" may be a permission waiting on you.
        if rest_pending(why) and self._queue_ask(ref, text):
            self._ask_drafts.pop(path_str, None)
            self._notify(f"queued for {who}: {why} — will send when idle")
        else:
            # Keep the text. The refusal is transient (a turn ends, a permission
            # is answered), so throwing away what the user typed would make them
            # retype it verbatim — `a` restores this draft.
            self._ask_drafts[path_str] = text
            self._notify(
                f"ask skipped {who}: {why} — press a to retry",
                severity="warning",
            )

    def _queue_ask(
        self, ref: str, text: str, cwds: Mapping[str, Path] | None = None
    ) -> bool:
        """Hand a refused line to `ask_queue`, pinned to the cwd cmux reports
        for `ref` now — the drain drops it if the ref later moves. False when
        that cwd can't be read or the marker can't be written; the caller then
        keeps the draft exactly as before the queue existed."""
        try:
            listing = cwds if cwds is not None else workspace_cwds()
        except (CmuxUnavailable, RuntimeError, OSError):
            return False
        cwd = listing.get(ref)
        if cwd is None:
            return False
        return ask_queue.enqueue(ref, text, str(Path(cwd).resolve())) is not None

    @work(thread=True, group="new", exit_on_error=False)
    def _launch_spawn(self, source: str, cwd: str | None) -> None:
        # Fire `cockpit new <source>` detached via module dispatch (like the
        # daemon's `_bg_spawn_pr`) so the TUI never blocks on `git fetch` +
        # worktree add. Module dispatch, not `spawn.py` by path — see the
        # `_SPAWN_LOG` note above for why path invocation breaks imports. No
        # auto-teardown
        # to guard against: a worktree is only reaped once its PR merges, so a
        # freshly spawned research/planning worktree is safe by construction.
        # spawn.py writes no cache cell (daemon stays sole writer); the worktree
        # surfaces on the slow tick we kick below. Detached output → spawn.log,
        # so a failure's error line comes back through a per-spawn result file.
        import shlex
        import tempfile
        from typing import IO

        try:
            args = shlex.split(source)
        except ValueError as e:
            self._notify(f"new: bad input: {e}", severity="error")
            return
        if not args:
            return
        cmd = [stable_python(), "-P", "-m", "cockpit.cli", "new", *args]
        logfile: IO[bytes] | None = None
        try:
            # The detached child inherits this fd; the parent's own copy is
            # closed in the `finally` below, once Popen has handed it over.
            logfile = _SPAWN_LOG.open("ab")
        except OSError:
            logfile = None
        sink: IO[bytes] | int = logfile if logfile is not None else subprocess.DEVNULL
        fd, result_path = tempfile.mkstemp(prefix="cockpit-spawn-", suffix=".txt")
        os.close(fd)
        result = Path(result_path)
        try:
            proc = subprocess.Popen(
                cmd,
                cwd=cwd,
                stdout=sink,
                stderr=sink,
                stdin=subprocess.DEVNULL,
                start_new_session=True,
                env={**os.environ, SPAWN_RESULT_ENV: result_path},
            )
        except OSError as e:
            result.unlink(missing_ok=True)
            self._notify(f"new: failed to launch spawn: {e}", severity="error")
            return
        finally:
            if logfile is not None:
                logfile.close()
        self._notify(f"creating: {source} — surfaces on next sync")
        # `cwd` is the chosen repo's path — scope the kick to it (None → full).
        self.call_from_thread(self._kick_slow, cwd)
        rc = proc.wait()
        try:
            error = result.read_text().strip()
        except OSError:
            error = ""
        result.unlink(missing_ok=True)
        if rc != 0:
            self._notify(
                f"new failed: {source}: {error or f'exit {rc}, see {_SPAWN_LOG}'}",
                severity="error",
                timeout=10.0,
            )

    # ---- cmux loop pill --------------------------------------------------

    def _set_loop_pill(self, on: bool) -> None:
        if not self._self_ws:
            return
        try:
            if on:
                cmux(
                    "set-status",
                    LOOP_KEY,
                    LOOP_ICON,
                    "--workspace",
                    self._self_ws,
                    "--color",
                    BLUE,
                    check=False,
                )
            else:
                cmux(
                    "clear-status", LOOP_KEY, "--workspace", self._self_ws, check=False
                )
        except Exception:  # noqa: S110 - cosmetic pill write, fails open
            pass
