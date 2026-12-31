from __future__ import annotations

import asyncio
import contextlib
import io
import json
import os
import queue
import re
import shlex
import signal
import subprocess
import sys
import threading
import time
from collections import deque
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import IO, ClassVar, cast

from textual import work
from textual.app import App, ComposeResult
from textual.binding import BindingType
from textual.css.query import NoMatches

from cockpit.lib import brief, transcript, version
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
    queue_delivery,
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
    repo_label,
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
from cockpit.lib.deliver import ASK_TTL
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
from cockpit.lib.nudges import NudgePref, load_pref, pref_key, save_pref, wake_signature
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

# Point at the rendered blob / releases index, not a tag: a dev build's version has no tag (nor does a release during its release-PR window).
FEATURE_GUIDE_URL = "https://github.com/khivi/cockpit/blob/main/FEATURES.md"
RELEASE_NOTES_URL = "https://github.com/khivi/cockpit/releases"

_SPAWN_LOG = COCKPIT_HOME / "spawn.log"


class _CheckCancelled(Exception):
    """Raised out of the ticket check's on_repo hook; a thread worker can only be unwound at that boundary."""


def _pr_from_payload(p: dict) -> PR:
    # Lossy: the cache records `author` only for a coworker's PR, which is exactly what `mine` reads.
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
    m = re.match(r"https?://github\.com/([\w.-]+/[\w.-]+)/pull/\d+", url or "")
    return m.group(1) if m else None


def _epoch(stamp: str | None) -> float | None:
    if not stamp:
        return None
    try:
        return datetime.fromisoformat(stamp).timestamp()
    except ValueError:
        return None


def _with_repo(source: str, repo: str) -> str:
    return f"{source} --repo {shlex.quote(repo)}"  # _launch_spawn re-splits with shlex


def _ticket_routes(buckets: dict[str, list[dict]]) -> dict[str, list[str]]:
    """Ticket id -> repo names matched by stage one (free, offline) of routing.

    Tickets stage one doesn't apply to (key-less Trello links, GitHub URLs carrying their own repo) are left out of the map.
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
            if nwo_hint or mode != "linear":  # "linear" covers Jira keys too
                continue
            cands = ticket_repo_candidates(mode, value, cfg)
            routes[tid] = [str(c["name"]) for c in cands if c.get("name")]
    return routes


class _QueueWriter(io.TextIOBase):
    """Process-global stdout/stderr stand-in that captures prints from both tick threads."""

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
    #table > .datatable--cursor { background: $accent 30%; }
    """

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
        # Tick bodies are lock-free; this lock tells "running" (holds it) from "waiting" (blocked).
        self._tick_lock = threading.Lock()
        self._slow_phase = "idle"  # idle | waiting | running
        self._slow_step = ""
        self._fast_phase = "idle"
        self._fast_started = False
        self._next_slow = 0.0
        self._next_fast = 0.0
        self._events_stop = threading.Event()
        # Events that land mid fast tick coalesce into one owed re-kick.
        self._events_pending = False
        self._log_q: queue.SimpleQueue[str] = queue.SimpleQueue()
        self._log_tail: deque[str] = deque(maxlen=_LOG_TAIL_LINES)
        self._log_path = COCKPIT_HOME / "watch.log"
        self._saved_stdout: object | None = None
        self._saved_stderr: object | None = None
        self._repo_nwo_cache: dict[str, str] = {}
        # Session-only peeks: the parked/snoozed sets persist elsewhere, these folds deliberately don't.
        self._show_hidden = False
        self._show_snoozed: set[str] = set()
        # Undelivered `a` text per row/repo/fold key, so a refusal never costs what was typed.
        self._ask_drafts: dict[str, str] = {}
        # Repo-scoped sends: refs a partial fan-out missed, so a retry skips sessions that accepted.
        self._ask_misses: dict[str, frozenset[str]] = {}

    def compose(self) -> ComposeResult:
        cfg = load_config()
        show_tickets = any(repo_tickets(cfg, r) != "none" for r in cfg.get("repos", []))
        yield HeaderBar(id="header")
        yield WorktreeTable(
            show_tickets=show_tickets,
            show_cost=cost_reporting_available(),
            id="table",
            cursor_foreground_priority="renderable",
        )
        yield FooterBar(
            self.BINDINGS,
            show_tickets=show_tickets,
            backend=resolve_tool(),
            id="footer",
        )

    def on_mount(self) -> None:
        self._saved_stdout, self._saved_stderr = sys.stdout, sys.stderr
        sys.stdout = sys.stderr = _QueueWriter(self._log_q)

        self._apply_saved_theme()
        self._set_loop_pill(True)
        self._install_signal_handlers()

        header = self.query_one(HeaderBar)
        header.version_text = version.running_version()
        header.version_url = RELEASE_NOTES_URL
        if new_version := version.upgraded_version():
            self.notify(
                f"upgraded to {new_version} — ≡ Menu › What's new for the release notes",
                timeout=10.0,
            )

        self._next_slow = time.monotonic() + self._slow_secs
        self.set_interval(1.0, self._update_countdown)
        self.set_interval(0.2, self._drain_log)
        self.set_interval(self._slow_secs, self._kick_slow)

        print(f"slow-tick: every {self._slow_secs}s")
        if self._fast_secs > 0:
            print(f"fast-tick: every {self._fast_secs}s (starts after first slow)")

        self._prime_table()  # paint from git + persisted cache before the networked first slow tick
        self._kick_slow()
        self._watch_events()  # only kicks the fast tick, which self-guards until _start_fast ran

    def _apply_saved_theme(self) -> None:
        name = resolve_tui_theme(load_config())
        if name in self.available_themes:
            self.theme = name
        # Subscribe after setting so the initial apply doesn't echo back to disk.
        # Subscribing needs a running app node; a theme that can't persist must not crash startup.
        with contextlib.suppress(Exception):
            self.theme_changed_signal.subscribe(self, self._persist_theme)

    def _persist_theme(self, theme: object) -> None:
        save_tui_theme(getattr(theme, "name", str(theme)))

    def _start_fast(self) -> None:
        if self._fast_secs <= 0 or self._fast_started:
            return
        self._fast_started = True
        self._next_fast = time.monotonic() + self._fast_secs
        self.set_interval(self._fast_secs, self._kick_fast)
        self._kick_fast()

    def on_unmount(self) -> None:
        self._events_stop.set()  # also kills the `cmux events` child
        self._set_loop_pill(False)
        if self._saved_stdout is not None:
            sys.stdout = self._saved_stdout
            sys.stderr = self._saved_stderr
        release_pidfile()

    def _install_signal_handlers(self) -> None:
        # loop.add_signal_handler, never signal.signal (raises off the main thread).
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        try:
            loop.add_signal_handler(signal.SIGUSR1, self._kick_slow)
            loop.add_signal_handler(signal.SIGTERM, self.exit)
            loop.add_signal_handler(signal.SIGHUP, self.exit)
        except (NotImplementedError, ValueError):
            pass

    def _kick_slow(self, only_repo: str | None = None) -> None:
        # Only a full-cycle kick resets the countdown (it mirrors the interval timer); done even if dropped.
        if only_repo is None:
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
        watch_workspace_events(
            lambda: self.call_from_thread(self._on_workspace_event),
            self._events_stop,
            lambda wsid, cwd: self.call_from_thread(
                self._on_workspace_closed, wsid, str(cwd)
            ),
        )

    def _on_workspace_event(self) -> None:
        if self._fast_phase != "idle":
            self._events_pending = True
            return
        self._kick_fast()

    def _on_workspace_closed(self, workspace_id: str, cwd: str) -> None:
        # The sidebar X means `c`. Closes cockpit made itself (park, fold anchors, sweeps) are filtered out first.
        if was_self_closed(workspace_id):
            return
        self._close_worktree(cwd, quiet=True)

    @work(thread=True, group="slow", exit_on_error=False)
    def _run_slow(self, only_repo: str | None = None) -> None:
        try:
            with self._tick_lock:
                self._slow_phase = "running"
                self._slow_tick(
                    self._publish_inventory, only_repo, self._note_slow_step
                )
        except Exception as e:  # a tick must never take the daemon down
            print(f"slow-tick error: {e}")
        finally:
            self._slow_phase = "idle"
            self._slow_step = ""
            # Guarded separately so a failed publish can't keep _start_fast from running.
            self._guarded("slow-tick error: publish failed", self._publish_inventory)
            self._guarded(
                "slow-tick error: start_fast failed",
                self.call_from_thread,
                self._start_fast,
            )

    def _guarded(self, label: str, fn: Callable[..., object], *args: object) -> None:
        try:
            fn(*args)
        except Exception as e:
            print(f"{label}: {e}")

    @work(thread=True, group="prime", exit_on_error=False)
    def _prime_table(self) -> None:
        # Lock-free on purpose: it writes no cell, so it must not wait behind the first slow tick.
        self._guarded("prime error", self._publish_inventory)

    @work(thread=True, group="fast", exit_on_error=False)
    def _run_fast(self) -> None:
        try:
            with self._tick_lock:
                self._fast_phase = "running"
                self._fast_tick()
        except Exception as e:
            print(f"fast-tick error: {e}")
        finally:
            self._fast_phase = "idle"
            # Guarded separately so a failed publish can't swallow the owed doorbell kick below.
            self._guarded("fast-tick error: publish failed", self._publish_inventory)
            if self._events_pending:
                self._events_pending = False
                self._guarded(
                    "fast-tick error: kick failed",
                    self.call_from_thread,
                    self._kick_fast,
                )

    def _note_slow_step(self, label: str) -> None:
        self._slow_step = label

    @staticmethod
    def _phase_remaining(phase: str, deadline: float, now: float) -> int:
        if phase == "running":
            return -1
        if phase == "waiting":
            return -3
        return max(0, int(deadline - now))

    def _update_countdown(self) -> None:
        now = time.monotonic()
        try:  # the interval can fire after unmount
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
            header.fast_remaining = -3
        else:
            header.fast_remaining = self._phase_remaining(
                self._fast_phase, self._next_fast, now
            )

    def _drain_log(self) -> None:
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
        """The git owner/name PR-cache files are keyed by (not the config label); the failure fallback is not memoized."""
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
        """Worktrees per repo (git-only). A `use_worktree: false` repo keeps only rows with a live workspace; parked repos are skipped."""
        ws = workspace_paths or set()
        hidden = load_hidden()
        out: Inventory = []
        cfg = load_config()
        for repo in repos_grouped_by_org(cfg):
            path = Path(os.path.expanduser(repo["path"]))
            if not path.is_dir() or str(path.resolve()) in hidden:
                continue
            try:
                wts = worktrees(path, repo.get("branch_prefix", ""))
            except (RuntimeError, OSError):
                continue
            if not repo.get("use_worktree", True):
                wts = [wt for wt in wts if wt.path.resolve() in ws]
            out.append(
                (
                    repo_label(repo),
                    self._cache_repo_name(repo),
                    repo.get("sidebar_color"),
                    repo_tickets(cfg, repo),
                    wts,
                )
            )
        return out

    @staticmethod
    def _live_workspace_paths() -> set[Path]:
        try:
            return {p.resolve() for p in workspace_cwds().values()}
        except CmuxUnavailable:
            return set()

    def _publish_inventory(self) -> None:
        ws_paths = self._live_workspace_paths()
        inv = self._gather_inventory(ws_paths)
        self.call_from_thread(self._render_table, inv, ws_paths, self._hidden_names())

    @staticmethod
    def _hidden_names() -> set[str]:
        hidden = load_hidden()
        return {
            repo_label(repo)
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
        # Fed here rather than per arrow key: it is a file read that changes only on a slow tick.
        with contextlib.suppress(Exception):
            self.query_one(HeaderBar).spawn_failures = len(load_spawn_failures())
        self._refresh_footer_caps()

    def _refresh_footer_caps(self) -> None:
        with contextlib.suppress(Exception):
            table = self.query_one(WorktreeTable)
            self.query_one(FooterBar).set_row_state(table.current_capabilities())
            header = self.query_one(HeaderBar)
            header.repo_name = table.current_repo_name() or ""
            header.repo_color = table.current_repo_color()

    def _repo_config_by_name(self, name: str | None) -> dict | None:
        repos: list[dict] = load_config().get("repos", []) or []
        if name is not None:
            for repo in repos:
                if repo_label(repo) == name:
                    return repo
        return repos[0] if len(repos) == 1 else None

    def action_show_full_config(self) -> None:
        cfg = load_config()
        header = (
            f"theme     (pills / footer): {resolve_theme(cfg)}\n"
            f"tui_theme (this TUI):        {self.theme}\n\n"
        )
        self.push_screen(
            ConfigScreen("config: all", header + json.dumps(cfg, indent=2))
        )

    def action_edit_config(self) -> None:
        ensure_state_dirs()  # seeds config.json from the example if absent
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
        self.open_url(FEATURE_GUIDE_URL)
        self.notify("opening the feature guide", timeout=4.0)

    def action_open_release_notes(self) -> None:
        self.open_url(RELEASE_NOTES_URL)
        self.notify("opening the release notes", timeout=4.0)

    def action_show_output(self) -> None:
        body = "\n".join(self._log_tail) or "(no tick output yet)"
        self.push_screen(ConfigScreen("slow / fast output", body))

    def action_dismiss_overlay(self) -> None:
        if self.query("HelpPanel"):
            with contextlib.suppress(Exception):
                self.action_hide_help_panel()
            return
        if len(self.screen_stack) > 1:
            self.pop_screen()

    def action_sync(self) -> None:
        print("kick: manual sync — running cycle now")
        self._kick_slow()

    def _row_act(self, fn: Callable[[str], object]) -> None:
        path = self.query_one(WorktreeTable).current_path()
        if path:
            fn(path)

    def _blocked_by_dry(self, what: str) -> bool:
        # Gates keys that act outside COCKPIT_HOME; c/C only enqueue (drain honours dry), m/z write prefs.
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
        # On a `▸ N snoozed` row z opens/shuts the fold; elsewhere it toggles the PR's snooze, chain-wide.
        table = self.query_one(WorktreeTable)
        if SNOOZED_CAP in (table.current_capabilities() or frozenset()):
            self._toggle_snoozed_section(table.current_repo_name())
            return
        path = table.current_path()
        if path:
            self._toggle_snooze(path, table.chain_paths(path))

    def action_ask_row(self) -> None:
        # Push the modal on the UI thread; resolve + send run on a worker.
        if self._blocked_by_dry("ask"):
            return
        table = self.query_one(WorktreeTable)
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
        screen = AskScreen(initial=self._ask_drafts.get(path, ""))
        self.push_screen(screen, lambda text: self._on_ask(path, text))
        self._ask_state_hint(
            path, screen
        )  # cmux read costs a subprocess; the modal opens first

    def _on_ask(self, path_str: str, result: tuple[str, str] | None) -> None:
        self._route_ask(result, lambda text: self._send_ask(path_str, text), path_str)

    def _route_ask(self, result, send, key: str) -> None:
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
        if self._blocked_by_dry("ask"):
            return
        table = self.query_one(WorktreeTable)
        repo_name = table.current_repo_name()
        paths = table.snoozed_paths(repo_name)
        if not paths:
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
        # Paths were captured when the modal opened; a row that woke since drops out of the live set.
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
        """Send to every live session under `paths` and report partial delivery; runs on the caller's worker thread."""
        try:
            listing = workspace_cwds()
            live = refs_at(
                listing, paths, exclude=self._self_ws
            )  # never ask our own TUI
        except (CmuxUnavailable, RuntimeError, OSError) as e:
            self._notify(f"ask: could not enumerate workspaces: {e}", severity="error")
            return
        # A retry reaches only the recorded misses (re-sending an instruction is not harmless), intersected with what's live.
        pending = self._ask_misses.get(key)
        refs = [r for r in live if r in pending] if pending is not None else live

        def settle() -> None:
            self._ask_drafts.pop(key, None)
            self._ask_misses.pop(key, None)

        if not refs:
            settle()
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
            1
            for ref in refs
            if nudge_if_idle(
                ref,
                sent_text,
                tag=tag,
                skips=skips,
                ttl=ASK_TTL,
            )
        )
        # Busy misses are queued, so they leave `skips` and never become retry targets.
        queued = [
            ref
            for ref, reason in skips.items()
            if rest_pending(reason) and self._queue_ask(ref, sent_text)
        ]
        for ref in queued:
            del skips[ref]
        tail = f" · {len(queued)} queued until idle" if queued else ""
        if sent == len(refs):
            settle()
            self._notify(f"queued for all {sent} session(s) in {target}")
        elif not skips:
            settle()
            self._notify(f"{target}: queued for {sent} of {len(refs)}{tail}")
        else:
            self._ask_drafts[key] = text
            self._ask_misses[key] = frozenset(skips)
            why = ", ".join(f"{len(r)}× {reason}" for reason, r in skip_summary(skips))
            self._notify(
                f"{target}: queued for {sent} of {len(refs)}{tail} — {why} · press {retry_key} to retry",
                severity="warning",
            )

    @work(thread=True, group="askhint", exit_on_error=False)
    def _ask_state_hint(self, path_str: str, screen: AskScreen) -> None:
        # Advisory only: nudge_if_idle re-checks at send time, so this never blocks the submit.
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
        reason = rest_skip_reason(ref)  # the gate's own verdict, never re-derived
        if reason is None:
            msg, warn = f"{who} is idle — ready", False
        else:
            outcome = "queued until idle" if rest_pending(reason) else "refused"
            msg, warn = f"{who} is {reason} — this will be {outcome}", True
        if screen.is_attached:  # the user may have escaped while cmux was read
            self.call_from_thread(screen.set_state_hint, msg, warn=warn)

    def _toggle_snoozed_section(self, repo_name: str | None) -> None:
        # Local re-render (_prime_table): peeking at the pile must never cost a `gh` round-trip.
        if repo_name is None:
            return
        self._show_snoozed ^= {repo_name}
        self._prime_table()

    def on_worktree_table_snoozed_toggle(
        self, event: WorktreeTable.SnoozedToggle
    ) -> None:
        self._toggle_snoozed_section(event.repo_name)

    def action_hide_repo(self) -> None:
        # One key, three meanings off the cursor row: toggle the hidden section, un-park a revealed repo, or park this repo.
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
        name = repo_label(repo)
        parked = toggle_hidden(path)
        self.notify(
            f"{name} hidden — h on the ▸ hidden row to reveal"
            if parked
            else f"{name} un-hidden"
        )
        if parked:
            self._park_workspaces(
                path, repo.get("branch_prefix", "")
            )  # worker; republishes itself
        else:
            self._prime_table()

    @work(thread=True, group="park", exit_on_error=False)
    def _park_workspaces(self, repo_path: Path, branch_prefix: str) -> None:
        """Close the repo's workspaces (workspace-only: no worktree removed), sparing our own and non-idle ones."""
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
            elif cmux_close_workspace_best_effort(ref):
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
        self._show_hidden = not self._show_hidden
        self._prime_table()

    def on_worktree_table_hidden_toggle(
        self, event: WorktreeTable.HiddenToggle
    ) -> None:
        self._toggle_hidden_section()

    def action_spawn_failures(self) -> None:
        self.push_screen(SpawnFailuresScreen(load_spawn_failures()))

    def action_brief(self) -> None:
        self._gather_brief()  # worker: commits and transcripts are file/git reads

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
            name = repo_label(repo)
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
            repo_name, number = brief.repo_and_number(key)
            subject = f"{repo_name}#{number} {p.get('title') or ''}"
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
        tickets = (
            [
                (handles.get(tid, tid), title, what)
                for tid, title, what in brief.ticket_diff(
                    before,
                    brief.ticket_states(inboxes, payloads),
                    brief.ticket_titles(inboxes, payloads),
                )
                if tid not in in_start
            ]
            if before is not None
            else []
        )
        screen = BriefScreen(
            since=baseline.get("date") if baseline else None,
            start=ranked,
            more=more,
            changes=changes,
            commits=commits,
            tickets=tickets,
            elsewhere=[
                f"{n} " + label.format(s="s" if n != 1 else "")
                for n, label in counts
                if n
            ],
            links=links,
        )
        self.call_from_thread(self.push_screen, screen)

    def on_brief_screen_follow(self, event: BriefScreen.Follow) -> None:
        kind, _, value = event.target.partition(":")
        if kind == "start":
            self._start_ticket(value)
        elif kind == "focus" and not self._blocked_by_dry("focus/spawn"):
            self._focus_worktree(value)

    def action_ticket_inbox(self) -> None:
        # Reads written payloads only. In-flight tickets are dropped here, and an org left empty drops out entirely.
        buckets: dict[str, list[dict]] = {}
        for bucket, tickets in sorted(load_ticket_inboxes().items()):
            if live := [t for t in tickets if not t.get("in_flight")]:
                buckets[bucket] = live
        self.push_screen(TicketsScreen(buckets, _ticket_routes(buckets)))

    def on_tickets_screen_check(self, event: TicketsScreen.Check) -> None:
        self._run_ticket_check(event.bucket)

    def _run_ticket_check(self, bucket: str) -> None:
        title = f"tickets check: {bucket}" if bucket else "tickets check: all orgs"
        progress = CheckProgressScreen(title)
        self.push_screen(
            progress
        )  # pushed before the worker so it is up for the first round-trip
        self._ticket_check_worker(bucket, title, progress)

    @work(thread=True, group="ticket-check", exit_on_error=False)
    def _ticket_check_worker(
        self, bucket: str, title: str, progress: CheckProgressScreen
    ) -> None:
        # "" checks every configured bucket. Cancellation is cooperative (repo boundary) and pushes no report.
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
        if progress in self.screen_stack:
            progress.dismiss()
        self.push_screen(ConfigScreen(title, body))

    def _check_progress(
        self, progress: CheckProgressScreen, bucket: str
    ) -> Callable[[str], None]:
        def report(repo: str) -> None:
            if progress.cancelled:
                raise _CheckCancelled
            self.call_from_thread(progress.set_status, f"{bucket} · {repo}")

        return report

    def on_tickets_screen_start(self, event: TicketsScreen.Start) -> None:
        self._start_ticket(event.source)

    def _start_ticket(self, source: str | None) -> None:
        """Spawn for a ticket via `cockpit new`; the repo always travels as an explicit --repo.

        cwd discovery would cut worktrees off whichever repo the daemon stands in. No candidate refuses; several ask (RepoPickScreen).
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
        # Stage two may reach the tracker, hence the thread; a failed route means no candidates, not an ambiguity.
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
        def _chosen(repo: str | None) -> None:
            if repo:
                self._launch_spawn(_with_repo(source, repo), None)
            else:
                self._release_ticket(source)

        self.push_screen(RepoPickScreen(ref, repos), _chosen)

    def _refuse_ticket(self, ref: str, source: str) -> None:
        self._release_ticket(source)
        self._notify(
            f"{ref}: no configured repo routes that ticket — press n to start it and pick a repo",
            severity="warning",
        )

    def _release_ticket(self, source: str) -> None:
        # Walks the stack: the inbox may have been dismissed since.
        for screen in self.screen_stack:
            if isinstance(screen, TicketsScreen):
                screen.release(source)

    def action_new_workspace(self) -> None:
        if self._blocked_by_dry("new workspace"):
            return
        cfg_repos = load_config().get("repos", []) or []
        repos = [
            (repo_label(r), str(Path(os.path.expanduser(r["path"])))) for r in cfg_repos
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
        # By repo name so a header row (no path) still preselects its repo.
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
        if not path:
            return None
        target = Path(path).resolve()
        for repo in load_config().get("repos", []) or []:
            if Path(os.path.expanduser(repo["path"])).resolve() == target:
                return cast("dict", repo)
        return None

    def _spawn_new(self, result: tuple[str, str | None] | None) -> None:
        if not result:
            return
        source, cwd = result
        if not source or not source.strip():
            return
        name = source.strip()
        repo = self._repo_config_by_path(cwd)
        # Spawning into a parked repo un-parks it (cycle_all skips parked repos, so the kicked tick would never see it).
        if cwd and is_hidden(cwd):
            toggle_hidden(cwd)
            label = (repo or {}).get("name") or Path(cwd).name
            self.notify(f"{label} un-hidden — creating a workspace there")
            self._prime_table()
        if repo is not None and not repo.get("use_worktree", True) and cwd:
            spawn_source = f"--cwd {shlex.quote(cwd)} --name {shlex.quote(name)}"
        else:
            spawn_source = name
        self._launch_spawn(spawn_source, cwd)

    def on_data_table_row_highlighted(self, event: object) -> None:
        self._refresh_footer_caps()

    def on_worktree_table_focus_request(
        self, event: WorktreeTable.FocusRequest
    ) -> None:
        if self._blocked_by_dry("focus/spawn"):
            return
        self._focus_worktree(event.path)

    def on_worktree_table_new_request(self, event: WorktreeTable.NewRequest) -> None:
        self.action_new_workspace()

    def _resolve_worktree(self, path_str: str) -> tuple[dict, Worktree] | None:
        target = Path(path_str).resolve()
        for repo in load_config().get("repos", []):
            rp = Path(os.path.expanduser(repo["path"]))
            if not rp.is_dir():
                continue
            try:
                # sidebar_tag is needed: spawn helpers name the workspace wt.workspace_name.
                for wt in worktrees(
                    rp,
                    repo.get("branch_prefix", ""),
                    repo.get("name") or rp.name,
                    repo.get("sidebar_tag", ""),
                ):
                    if wt.path.resolve() == target:
                        return repo, wt
            except (RuntimeError, OSError):
                continue
        return None

    @staticmethod
    def _workspace_ref(wt: Worktree) -> str | None:
        # First of possibly several (a `use_worktree: false` repo hosts many sessions at one cwd).
        return next(iter(refs_at(workspace_cwds(), [wt.path])), None)

    @staticmethod
    def _workspace_ref_by_name(name: str) -> str | None:
        return next((ref for ref, n in workspace_names().items() if n == name), None)

    def _notify(
        self, message: str, *, severity: str = "information", timeout: float = 4.0
    ) -> None:
        # Worker threads only: `call_from_thread` raises on the UI thread, which calls `self.notify`.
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
        # `f`: focus the row's workspace, spawning one first if missing, via the daemon's own spawn helpers (next tick adopts it by cwd).
        backend = resolve_tool()
        if backend == "none":
            self._notify("open: no workspace backend (tool=none)", severity="warning")
            return
        resolved = self._resolve_worktree(path_str)
        if resolved is None:
            self._notify(f"open: no worktree at {path_str}", severity="error")
            return
        repo, wt = resolved
        who = wt.label or wt.short
        # A `use_worktree: false` repo's checkout hosts many sessions at one cwd: prefer the one named after the repo.
        ref = None
        if not repo.get("use_worktree", True):
            ref = self._workspace_ref_by_name(repo_label(repo))
        if ref is None:
            ref = self._workspace_ref(wt)
        if ref is None and (host := read_text(cwd_cache("held-by", wt.path))):
            # Another workspace's session `cd`'d in; spawning would duplicate it.
            ref = next(iter(refs_at(workspace_cwds(), [Path(host)])), None)
        if ref is not None:
            self._select_and_notify(ref, "focused", wt)
            return
        cache_name = self._cache_repo_name(repo)
        payload = find_pr_payload(wt.branch, cache_name) if wt.branch else None
        seed = auto_prompt(load_config(), repo)
        if payload:
            pr = _pr_from_payload(payload)
            new_ref = spawn_pr_workspace(
                pr,
                wt,
                pref=load_pref(pref_key(cache_name, pr.number)),
                strip_env=credential_env_names(),
                deny=deny_tools(repo_entry=repo),
                sidebar_color=repo.get("sidebar_color"),
                seed=seed,
                actor="tui",
            )
        else:  # also what a coworker's fork-PR worktree looks like: foreign PRs are never cached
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
            self._notify(f"open failed: {who}", severity="error")
            return
        self._select_and_notify(new_ref, "opened + focused", wt)
        self.call_from_thread(
            self._kick_slow, str(Path(os.path.expanduser(repo["path"])))
        )

    def _pr_payload_for_path(self, path_str: str) -> dict | None:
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
        # The daemon-stamped cached URL wins (same string the cell hyperlink carries); the provider resolve is the fallback.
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
        # `c` refuses on any blocker; `C` overrides only the soft open-PR one. `quiet` (sidebar-X path) mutes only the no-worktree toast.
        resolved = self._resolve_worktree(path_str)
        if resolved is None:
            if not quiet:
                self._notify(f"close: no worktree at {path_str}", severity="error")
            return
        repo, wt = resolved
        who = wt.label or wt.short
        repo_name = self._cache_repo_name(
            repo
        )  # nwo: PR cache and teardown key off it, not the label
        repo_dir = Path(os.path.expanduser(repo["path"]))
        prefix = repo.get("branch_prefix", "")
        is_mine = wt.branch.startswith(prefix) if (prefix and wt.branch) else True

        # Resolve PR state once (cache, then one live gh) so an out-of-band merge isn't flagged unlanded.
        state, pr_number = resolve_pr_state(wt.path, wt.branch, repo_name)
        pr_is_merged = state == "MERGED"

        # A primary checkout relaxes the unlanded guard only while on its default branch (workspace-only close);
        # on a feature branch the close tears the branch down, so the guard stands.
        default_branch = origin_head_branch(repo_dir)
        on_default = default_branch is None or wt.branch == default_branch
        hard = worktree_state_blockers(
            wt.path,
            branch=wt.branch,
            is_mine=is_mine,
            pr_merged=pr_is_merged,
            is_primary=wt.is_primary and on_default,
        )
        if hard:
            self._notify(
                f"close refused {who}: "
                + "; ".join(hard)
                + " — commit/push/merge first (C does not override this)",
                severity="warning",
            )
            return
        if not force and state == "OPEN" and pr_number is not None:
            self._notify(
                f"close refused {who}: PR #{pr_number} is OPEN — press C to force",
                severity="warning",
            )
            return

        ref = self._workspace_ref(wt)
        req = TeardownRequest(
            ref=ref or wt.branch or wt.short,
            name=(workspace_names().get(ref, "") if ref else ""),
            worktree_path=wt.path,
            branch=wt.branch,
            repo_path=repo_dir,
            repo_name=repo_name,
            forced=force,
            is_mine=is_mine,
            delete_branch=pr_is_merged or (wt.is_primary and not on_default),
        )
        enqueue(req)
        self._notify(f"queued {'force-' if force else ''}close: {who}")
        if warning := close_warning(wt.path):
            self._notify(f"{who}: {warning}", severity="warning")
        self.call_from_thread(self._kick_slow, str(repo_dir))

    def _resolve_row_pref(
        self, path_str: str, verb: str, *, quiet: bool = False
    ) -> tuple[dict, Worktree, int, str, NudgePref] | None:
        # Shared prologue of `m`/`z`; the key is returned so save and load use the same repo-scoped key. `quiet` drops failure toasts.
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
        # The pref file is the authority for mute/snooze, so restamping from it lands the keypress without waiting on the kicked cycle.
        restamp_pref(self._cache_repo_name(repo), pr, wt.path, pref)
        self._publish_inventory()

    @work(thread=True, group="mute", exit_on_error=False)
    def _toggle_mute(self, path_str: str) -> None:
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
        if on:
            # Payload is keyed by nwo; a label miss would build an empty wake signature and the next tick would wake it.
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
            # Snooze supersedes mute (mute wins wherever it is read and would swallow the fold and its wake).
            pref.muted = False
            pref.until = None
            pref.reason = ""
        else:
            pref.snoozed = False
            pref.wake_on = pref.wake_nudge = pref.wake_head = ""
        save_pref(key, pref)
        restamp_pref(self._cache_repo_name(repo), pr, wt.path, pref)

    @work(thread=True, group="mute", exit_on_error=False)
    def _toggle_snooze(self, path_str: str, chain: list[str] | None = None) -> None:
        # The whole stacked chain takes the direction the pressed row decides, so a mixed chain converges.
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
        self.call_from_thread(self._follow_snoozed_row, repo, wt)
        # Full-cycle kick on purpose: z changes sidebar fold membership, which cycle_all builds only when only_repo is None.
        self.call_from_thread(self._kick_slow)

    def _follow_snoozed_row(self, repo: dict, wt: Worktree) -> None:
        # `update_inventory` restores the cursor by index, which would land on an unrelated row after a fold.
        # Ask the table rather than predict: the fold takes whole chains, so snoozing a stack member below the tip folds nothing.
        table = self.query_one(WorktreeTable)
        if table.move_cursor_to_key(str(wt.path)) or table.move_cursor_to_key(
            snoozed_row_key(repo_label(repo))
        ):
            self._refresh_footer_caps()

    @work(thread=True, group="nudge", exit_on_error=False)
    def _send_ask(self, path_str: str, text: str) -> None:
        # Via nudge_if_idle so a mid-turn or permission-pending session refuses; no pref_key, so it overrides mute/snooze.
        if not is_cmux():
            self._notify("ask requires cmux", severity="warning")
            return
        resolved = self._resolve_worktree(path_str)
        if resolved is None:
            self._notify(f"ask: no worktree at {path_str}", severity="error")
            return
        repo, wt = resolved
        ref = self._workspace_ref(wt)
        who = wt.label or wt.short
        if ref is None:
            self._notify(
                f"ask: no workspace for {who} — press f first", severity="warning"
            )
            return
        skips: dict[str, str] = {}
        if nudge_if_idle(ref, text, tag="ask", skips=skips, ttl=ASK_TTL):
            self._ask_drafts.pop(path_str, None)
            self._notify(f"queued for {who}")
            return
        why = skips.get(ref, "not idle")
        # busy: queued past the gate; the cause stays in the toast (it may be a permission waiting on you)
        if rest_pending(why) and self._queue_ask(ref, text):
            self._ask_drafts.pop(path_str, None)
            self._notify(f"queued for {who}: {why} — will send when idle")
        else:
            self._ask_drafts[path_str] = (
                text  # transient refusal: keep the text for `a`
            )
            self._notify(
                f"ask skipped {who}: {why} — press a to retry", severity="warning"
            )

    def _queue_ask(self, ref: str, text: str) -> bool:
        """Queue a busy-refused line for the mod to submit once idle; False if it can't be queued."""
        return queue_delivery(ref, text, tag="ask-queued", ttl=ASK_TTL, wait_idle=True)

    @work(thread=True, group="new", exit_on_error=False)
    def _launch_spawn(self, source: str, cwd: str | None) -> None:
        # `cockpit new` detached via module dispatch (path dispatch lets cockpit.py shadow the package).
        # A failure's error line comes back through a per-spawn result file; the rest lands in spawn.log.
        import tempfile

        try:
            args = shlex.split(source)
        except ValueError as e:
            self._notify(f"new: bad input: {e}", severity="error")
            return
        if not args:
            return
        cmd = [stable_python(), "-P", "-m", "cockpit.cli", "new", *args]
        try:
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
        self.call_from_thread(self._kick_slow, cwd)  # None means a full cycle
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
