"""Headless tests for the Textual TUI (cockpit/tui/app.py).

Uses Textual's `App.run_test()` Pilot — no real terminal needed. Tick functions
are injected (not real gh/git), and `load_config` is patched so cards never read
the developer's live config. Per AGENTS.md these test the TUI's own scheduling /
gating / capture behaviour, not the reconcile cycle underneath.
"""

from __future__ import annotations

import contextlib
import json
import shlex
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
from textual.widgets import Input, Static

from cockpit.lib import diff_comments
from cockpit.lib.cmux import select_workspace
from cockpit.lib.config import apply_org_defaults
from cockpit.lib.deliver import ASK_TTL
from cockpit.lib.git import Worktree
from cockpit.tui.app import CockpitApp
from cockpit.tui.widgets.config_screen import ConfigScreen
from cockpit.tui.widgets.header_bar import HeaderBar
from cockpit.tui.widgets.repo_pick_screen import RepoPickScreen
from cockpit.tui.widgets.tickets_screen import TicketsScreen
from cockpit.tui.widgets.worktree_table import WorktreeTable

pytestmark = pytest.mark.asyncio


@pytest.fixture(autouse=True)
def _isolate(monkeypatch, tmp_path):
    # No live config reads; watch.log under a tmp dir (not the developer's real
    # ~/.config/cockpit).
    monkeypatch.setattr(
        "cockpit.tui.app.load_config",
        lambda: {"repos": []},
    )
    monkeypatch.setattr("cockpit.tui.app.COCKPIT_HOME", tmp_path)
    # Pin the workspace backend so footer/key tests are deterministic regardless
    # of whether cmux/limux is on PATH (CI has neither → would resolve "none").
    # Backend-specific tests override this.
    monkeypatch.setattr("cockpit.tui.app.resolve_tool", lambda: "cmux")
    # `f` asks gh who owns a payload-less head; never reach real gh.
    monkeypatch.setattr("cockpit.tui.app.head_is_foreign", lambda *_a: False)
    monkeypatch.setattr("cockpit.tui.app.self_user_for_host", lambda _h: "me")
    # `z` snapshots live PR state; tests that care re-patch it.
    monkeypatch.setattr("cockpit.tui.app.fetch_wake_snapshot", lambda *_a: None)
    # `_cache_repo_name` shells out to `gh repo view` for the PR-cache key; stub
    # it so no test hits the network (the nwo tests re-patch with their own).
    monkeypatch.setattr("cockpit.tui.app.repo_nwo", lambda p: ("acme", Path(p).name))
    # The `cmux events` doorbell would otherwise spawn a real long-lived stream
    # against the developer's running cmux. Doorbell tests call the handler
    # directly; the watcher itself is covered in tests/lib/test_events.py.
    monkeypatch.setattr("cockpit.tui.app.watch_workspace_events", lambda *_: None)
    # Worktree paths land under this test's own tmp dir (see `_wt`), not a
    # shared `/tmp`. Nothing is created on disk — a `Worktree.path` is a row key
    # and a `.resolve()` target — but a literal `/tmp/a` is shared mutable state
    # across the xdist workers the suite runs under.
    monkeypatch.setattr(sys.modules[__name__], "_WT_ROOT", tmp_path)


_WT_ROOT = Path("/tmp")


def _wt(name, branch, **kw):
    """A Worktree rooted under the running test's tmp dir. Pass a bare name."""
    return Worktree(path=_WT_ROOT / name, branch=branch, **kw)


def _make_app(**kw):
    calls: dict[str, Any] = {"slow": 0, "fast": 0, "only_repo": []}

    def slow(on_repo_done=None, only_repo=None, on_progress=None):
        calls["slow"] += 1
        calls["only_repo"].append(only_repo)

    def fast():
        calls["fast"] += 1

    app = CockpitApp(
        slow_tick=kw.get("slow_tick", slow),
        fast_tick=kw.get("fast_tick", fast),
        slow_secs=kw.get("slow_secs", 300),
        fast_secs=kw.get("fast_secs", 30),
    )
    # Startup spawns worker threads (_prime_table + the slow/fast tick finallys)
    # that render the table off the git-derived inventory via call_from_thread.
    # These tests drive _render_table explicitly, so neutralize the background
    # render — otherwise a late worker render can clobber the controlled table
    # (order-dependent flake under pytest-randomly). The dedicated priming tests
    # build CockpitApp directly, not via _make_app, so they keep the real render.
    app._publish_inventory = lambda: None  # type: ignore[method-assign]
    return app, calls


async def test_cache_repo_name_uses_nwo_and_memoizes(monkeypatch, tmp_path):
    # The PR-cache key is the git nwo name (what the daemon writes files under),
    # not the arbitrary config `name` label — keying by the label misses every
    # cache file (the Envesya/beta blank-ticket bug). Memoized per path since
    # `repo_nwo` shells out to `gh`.
    app, _ = _make_app()
    repo_path = tmp_path / "beta-checkout"
    repo_path.mkdir()
    calls = {"n": 0}

    def fake_nwo(path):
        calls["n"] += 1
        return ("acme", "beta")

    monkeypatch.setattr("cockpit.tui.app.repo_nwo", fake_nwo)
    repo = {"name": "Envesya", "path": str(repo_path)}
    assert app._cache_repo_name(repo) == "acme/beta"  # nwo, not the "Envesya" label
    assert app._cache_repo_name(repo) == "acme/beta"
    assert calls["n"] == 1  # memoized — one gh call per repo


async def test_cache_repo_name_falls_back_without_caching(monkeypatch, tmp_path):
    # A `gh` failure (off-GitHub repo, transient error) degrades to the path
    # basename and is NOT cached, so a transient failure never pins the wrong key.
    app, _ = _make_app()
    repo_path = tmp_path / "offline-checkout"
    repo_path.mkdir()
    calls = {"n": 0}

    def boom(path):
        calls["n"] += 1
        raise RuntimeError("gh repo view failed")

    monkeypatch.setattr("cockpit.tui.app.repo_nwo", boom)
    repo = {"path": str(repo_path)}
    assert app._cache_repo_name(repo) == repo_path.name  # basename fallback
    assert app._cache_repo_name(repo) == repo_path.name
    assert calls["n"] == 2  # retried — fallback never cached


async def test_mounts_with_header_and_table():
    app, _ = _make_app()
    async with app.run_test() as pilot:
        await pilot.pause()
        assert app.query_one(HeaderBar) is not None
        assert app.query_one(WorktreeTable) is not None


async def test_table_cursor_preserves_repo_color():
    # DataTable's default cursor style forces its own foreground onto every
    # cell, clobbering the repo color painted into the Workspace cell
    # (WorktreeTable._workspace_cell). "renderable" priority is what keeps the
    # cell's own Rich Text color on the highlighted row.
    app, _ = _make_app()
    async with app.run_test() as pilot:
        await pilot.pause()
        assert app.query_one(WorktreeTable).cursor_foreground_priority == "renderable"


async def test_header_shows_running_version(monkeypatch):
    # The header's top-left displays the running plugin version on mount.
    monkeypatch.setattr("cockpit.tui.app.version.running_version", lambda: "9.9.9")
    app, _ = _make_app()
    async with app.run_test() as pilot:
        await pilot.pause()
        assert app.query_one(HeaderBar).version_text == "9.9.9"


async def test_header_version_links_to_the_same_notes_the_palette_opens():
    # The app owns the URL and hands it down, so the linked version and the
    # palette's "What's new" entry can't drift apart onto two destinations.
    from cockpit.tui import app as app_mod

    app, _ = _make_app()
    async with app.run_test() as pilot:
        await pilot.pause()
        assert app.query_one(HeaderBar).version_url == app_mod.RELEASE_NOTES_URL


async def test_initial_ticks_fire_on_mount():
    app, calls = _make_app()
    async with app.run_test() as pilot:
        await pilot.pause(0.8)
        assert calls["slow"] >= 1
        assert calls["fast"] >= 1


async def test_table_primes_before_slow_completes(monkeypatch, tmp_path):
    # The worktree table shows rows on startup even while the first slow tick
    # is still running — priming reads git + cache, not the network.
    wt = Worktree(path=tmp_path / "wt-a", branch="khivi/feat-a")
    monkeypatch.setattr(
        "cockpit.tui.app.load_config",
        lambda: {
            "repos": [{"name": "repo", "path": str(tmp_path)}],
        },
    )
    monkeypatch.setattr(
        "cockpit.tui.app.worktrees",
        lambda p, prefix="", repo_name="", sidebar_tag="": [wt],
    )

    release = threading.Event()

    def slow(on_repo_done=None, only_repo=None, on_progress=None):
        release.wait(2)  # hold the slow tick open

    app = CockpitApp(
        slow_tick=slow, fast_tick=lambda: None, slow_secs=300, fast_secs=30
    )
    try:
        async with app.run_test() as pilot:
            await pilot.pause()
            table = app.query_one(WorktreeTable)
            for _ in range(20):
                if table.row_count >= 1:
                    break
                await pilot.pause(0.1)
            assert table.row_count == 2  # repo header + 1 worktree; primed early
            assert app._slow_phase in ("waiting", "running")  # slow still open
    finally:
        release.set()


async def test_slow_tick_gets_per_repo_publish_callback(monkeypatch, tmp_path):
    # The slow tick is handed an `on_repo_done` callback; invoking it mid-tick
    # republishes the table from the cells/worktrees on disk so a finished repo
    # surfaces before the whole tick returns.
    wt = Worktree(path=tmp_path / "wt-a", branch="khivi/feat-a")
    monkeypatch.setattr(
        "cockpit.tui.app.load_config",
        lambda: {
            "repos": [{"name": "repo", "path": str(tmp_path)}],
        },
    )
    monkeypatch.setattr(
        "cockpit.tui.app.worktrees",
        lambda p, prefix="", repo_name="", sidebar_tag="": [wt],
    )

    captured: dict = {}
    published = threading.Event()

    def slow(on_repo_done=None, only_repo=None, on_progress=None):
        captured["cb"] = on_repo_done
        on_repo_done()  # a repo finished — surface it now, not at tick end
        published.set()

    app = CockpitApp(
        slow_tick=slow, fast_tick=lambda: None, slow_secs=300, fast_secs=30
    )
    async with app.run_test() as pilot:
        await pilot.pause()
        for _ in range(20):
            if published.is_set():
                break
            await pilot.pause(0.1)
        assert callable(captured.get("cb"))  # callback was threaded in
        table = app.query_one(WorktreeTable)
        for _ in range(20):
            if table.row_count >= 1:
                break
            await pilot.pause(0.1)
        assert table.row_count == 2  # repo header + 1 worktree, per-repo callback


async def test_header_shows_the_slow_tick_step_while_it_runs():
    release = threading.Event()

    def slow(on_repo_done=None, only_repo=None, on_progress=None):
        on_progress("2/5 data-os")
        release.wait(5)

    app = CockpitApp(
        slow_tick=slow, fast_tick=lambda: None, slow_secs=300, fast_secs=30
    )
    async with app.run_test() as pilot:
        header = app.query_one(HeaderBar)
        for _ in range(30):
            if header.slow_step:
                break
            await pilot.pause(0.1)
        assert header.slow_step == "2/5 data-os"
        release.set()
        for _ in range(30):
            if not header.slow_step:
                break
            await pilot.pause(0.1)
        assert header.slow_step == ""


@pytest.mark.covers("tui.on-repo-done~1")
async def test_on_repo_done_writes_no_cache_cells(monkeypatch, tmp_path):
    # AGENTS.md, "Per-repo table republish": the slow tick's `on_repo_done` hook
    # republishes the table after each repo — but "**Never** let it write a cell
    # — only the daemon writes." `cache.atomic_write` is the one funnel every
    # cell and snapshot goes through, so recording it catches any writer the
    # real callback (`_publish_inventory`) reaches.
    import cockpit.lib.cache as cache_mod

    writes: list[Path] = []
    monkeypatch.setattr(cache_mod, "atomic_write", lambda p, _payload: writes.append(p))

    wt = Worktree(path=tmp_path / "wt-a", branch="khivi/feat-a")
    monkeypatch.setattr(
        "cockpit.tui.app.load_config",
        lambda: {"repos": [{"name": "repo", "path": str(tmp_path)}]},
    )
    monkeypatch.setattr(
        "cockpit.tui.app.worktrees",
        lambda p, prefix="", repo_name="", sidebar_tag="": [wt],
    )

    published = threading.Event()

    def slow(on_repo_done=None, only_repo=None, on_progress=None):
        on_repo_done()  # exercise the real per-repo republish hook
        published.set()

    app = CockpitApp(
        slow_tick=slow, fast_tick=lambda: None, slow_secs=300, fast_secs=30
    )
    async with app.run_test() as pilot:
        for _ in range(20):
            if published.is_set():
                break
            await pilot.pause(0.1)
        assert published.is_set()
        assert app.query_one(WorktreeTable).row_count  # the hook really rendered

    assert writes == []


async def test_fast_starts_only_after_first_slow():
    order: list[str] = []

    def slow(on_repo_done=None, only_repo=None, on_progress=None):
        order.append("slow")

    app = CockpitApp(
        slow_tick=slow,
        fast_tick=lambda: order.append("fast"),
        slow_secs=300,
        fast_secs=30,
    )
    async with app.run_test() as pilot:
        await pilot.pause(0.8)
        assert order, "no ticks ran"
        assert order[0] == "slow"  # slow runs first on startup
        assert "fast" in order  # fast started once slow completed
        assert app._fast_started


async def test_run_slow_starts_fast_even_if_publish_raises(monkeypatch):
    # Regression: `_run_slow`'s `finally` used to call `_publish_inventory()`
    # unprotected before `call_from_thread(self._start_fast)` — a failure on
    # the very first slow tick (e.g. a bad worktree read) would raise before
    # `_start_fast` was ever reached, silently stranding the fast-tick loop.
    order: list[str] = []

    def slow(on_repo_done=None, only_repo=None, on_progress=None):
        order.append("slow")

    app = CockpitApp(
        slow_tick=slow,
        fast_tick=lambda: order.append("fast"),
        slow_secs=300,
        fast_secs=30,
    )

    def _boom() -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr(app, "_publish_inventory", _boom)
    async with app.run_test() as pilot:
        await pilot.pause(0.8)
        assert order[0] == "slow"
        assert "fast" in order  # fast still started despite the publish failure
        assert app._fast_started


async def test_run_fast_still_owes_the_doorbell_kick_if_publish_raises(monkeypatch):
    # The same asymmetry on the fast side: an unguarded publish in the `finally`
    # skipped the re-kick an event that landed mid-tick is owed, so the doorbell
    # was dropped until the next 30s timer.
    app, calls = _make_app()
    async with app.run_test() as pilot:
        await pilot.pause(0.6)

        def _boom() -> None:
            raise RuntimeError("boom")

        monkeypatch.setattr(app, "_publish_inventory", _boom)
        before = calls["fast"]
        app._events_pending = True
        app._kick_fast()
        await pilot.pause(0.6)
        assert calls["fast"] >= before + 2  # the tick, plus the owed re-kick


async def test_sync_action_kicks_slow_tick():
    app, calls = _make_app()
    async with app.run_test() as pilot:
        await pilot.pause(0.6)
        before = calls["slow"]
        app.action_sync()
        await pilot.pause(0.6)
        assert calls["slow"] > before


async def test_phase_gate_blocks_overlapping_kick(monkeypatch):
    app, _ = _make_app()
    async with app.run_test() as pilot:
        await pilot.pause(0.6)
        ran = []
        monkeypatch.setattr(app, "_run_slow", lambda only_repo=None: ran.append(1))
        app._slow_phase = "running"
        app._kick_slow()
        assert ran == []  # blocked while a slow tick is waiting/running
        app._slow_phase = "idle"
        app._kick_slow()
        assert ran == [1]  # runs once the phase clears


async def test_scoped_kick_does_not_reset_header_countdown(monkeypatch):
    # Regression: `_kick_slow` used to reset `_next_slow` unconditionally, but
    # the real cadence is the `set_interval` timer from on_mount (always
    # only_repo=None) — a repo-scoped row-action kick must not desync the
    # header countdown from that timer.
    app, _ = _make_app()
    async with app.run_test() as pilot:
        await pilot.pause(0.6)
        monkeypatch.setattr(app, "_run_slow", lambda only_repo=None: None)

        stale = time.monotonic() + 999
        app._next_slow = stale
        app._slow_phase = "idle"
        app._kick_slow("/some/repo")
        assert app._next_slow == stale  # scoped kick leaves the countdown alone

        app._slow_phase = "idle"
        app._kick_slow(None)
        assert app._next_slow != stale  # full-cycle kick does reset it


async def test_a_dropped_timer_kick_still_restarts_the_countdown(monkeypatch):
    # A slow tick longer than the interval drops the timer's kick; the header
    # must count down to the next fire, not sit at 0:00 until the tick ends.
    app, _ = _make_app()
    async with app.run_test() as pilot:
        await pilot.pause(0.6)
        ran = []
        monkeypatch.setattr(app, "_run_slow", lambda only_repo=None: ran.append(1))
        app._next_slow = time.monotonic() - 1
        app._slow_phase = "running"
        app._kick_slow()
        assert ran == []
        assert app._next_slow > time.monotonic()


async def test_countdown_survives_the_header_being_gone():
    # The 1s interval outlives the header on the way out, so an unguarded
    # query_one there raises NoMatches and takes the app down on quit.
    app, _ = _make_app()
    async with app.run_test() as pilot:
        await pilot.pause(0.6)
    app._update_countdown()  # no header any more: returns instead of raising


async def test_waiting_on_lock_shows_waiting_not_running():
    # Hold the tick lock so the slow worker blocks acquiring it: its phase must
    # be "waiting" (header sentinel -3), not "running" (-1).
    app, _ = _make_app()
    async with app.run_test() as pilot:
        await pilot.pause(0.6)
        app._tick_lock.acquire()
        try:
            app._slow_phase = "idle"  # allow a fresh kick
            app._kick_slow()
            await pilot.pause(0.4)  # worker spins up, blocks on the held lock
            assert app._slow_phase == "waiting"
            app._update_countdown()
            assert app.query_one(HeaderBar).slow_remaining == -3
        finally:
            app._tick_lock.release()
        await pilot.pause(0.4)  # worker acquires, runs, returns to idle
        assert app._slow_phase == "idle"


async def test_tick_output_written_to_bounded_log_file():
    # No log pane widget exists; tick output lands in the bounded watch.log.
    app, _ = _make_app()
    async with app.run_test() as pilot:
        await pilot.pause(0.5)  # mount prints "slow-tick: …" → drained to file
    assert "slow-tick" in app._log_path.read_text()


async def test_log_file_bounded_to_tail():
    app, _ = _make_app()
    async with app.run_test() as pilot:
        await pilot.pause(0.4)
        for i in range(300):
            print(f"line {i}")  # captured by the stdout writer
        app._drain_log()
    lines = app._log_path.read_text().splitlines()
    assert len(lines) <= 200
    assert lines[-1] == "line 299"  # newest kept


async def test_render_table_adds_header_plus_one_row_per_worktree():
    app, _ = _make_app()
    async with app.run_test() as pilot:
        await pilot.pause()
        wts = [
            _wt("a", "khivi/feat-a"),
            _wt("b", "khivi/feat-b"),
        ]
        app._render_table([("repo", "repo", None, False, wts)])
        await pilot.pause()
        table = app.query_one(WorktreeTable)
        assert table.row_count == 3  # one repo header + two worktrees
        # Cursor auto-skips off the header onto the first worktree row.
        assert table.current_path() == str(wts[0].path)


async def test_render_table_empty_inventory_has_no_rows():
    app, _ = _make_app()
    async with app.run_test() as pilot:
        await pilot.pause()
        app._render_table([])
        await pilot.pause()
        assert app.query_one(WorktreeTable).row_count == 0


async def test_current_path_returns_cursor_row_key():
    app, _ = _make_app()
    async with app.run_test() as pilot:
        await pilot.pause()
        wts = [
            _wt("a", "khivi/feat-a"),
            _wt("b", "khivi/feat-b"),
        ]
        app._render_table([("repo", "repo", None, False, wts)])
        await pilot.pause()
        table = app.query_one(WorktreeTable)
        # Row 0 is the repo header; the worktrees follow, so `b` is row 2.
        table.move_cursor(row=2)
        assert table.current_path() == str(wts[1].path)


async def test_current_path_none_when_empty():
    app, _ = _make_app()
    async with app.run_test() as pilot:
        await pilot.pause()
        assert app.query_one(WorktreeTable).current_path() is None


def _recorder(log: list, *, pair: bool = False, ref_only: bool = False):
    """A `nudge_if_idle` stand-in that records the call and reports success.

    A named function rather than `log.append(x) or True`: `append` returns None,
    so that idiom is a value-position use of a None-returning call (mypy's
    func-returns-value, which the pre-push hook checks over tests/ too).
    """

    def _fake(*args, **_kwargs) -> bool:
        if pair:
            log.append((args[0], args[1]))
        elif ref_only:
            log.append(args[0])
        else:
            log.append(args)
        return True

    return _fake


def _seed_one_worktree(monkeypatch, tmp_path, *, branch="khivi/feat-a"):
    """Patch the resolution leaves so the cursor row maps to one worktree whose
    cmux workspace is `ws1`. Returns the Worktree."""
    wt = Worktree(path=tmp_path / "wt-a", branch=branch)
    monkeypatch.setattr(
        "cockpit.tui.app.load_config",
        lambda: {
            "repos": [{"name": "repo", "path": str(tmp_path)}],
        },
    )
    monkeypatch.setattr(
        "cockpit.tui.app.worktrees",
        lambda p, prefix="", repo_name="", sidebar_tag="": [wt],
    )
    monkeypatch.setattr(
        "cockpit.tui.app.workspace_cwds", lambda *, include_self=False: {"ws1": wt.path}
    )
    monkeypatch.setattr("cockpit.tui.app.workspace_names", lambda: {"ws1": "feat-a"})
    monkeypatch.setattr("cockpit.tui.app.find_pr_payload", lambda *a, **k: None)
    return wt


async def test_focus_key_focuses_workspace(monkeypatch, tmp_path):
    wt = _seed_one_worktree(monkeypatch, tmp_path)
    monkeypatch.setattr("cockpit.tui.app.resolve_tool", lambda: "cmux")
    refs: list[str] = []
    monkeypatch.setattr(
        "cockpit.tui.app.select_workspace", lambda ref, **k: refs.append(ref)
    )
    app, _ = _make_app()
    async with app.run_test() as pilot:
        await pilot.pause()
        app._render_table([("repo", "repo", None, "none", [wt])])
        await pilot.pause()
        await pilot.press("f")
        await pilot.pause(0.6)
    assert refs == ["ws1"]


async def test_focus_via_enter_key(monkeypatch, tmp_path):
    # Enter on the focused row selects it → focuses (single click does not).
    wt = _seed_one_worktree(monkeypatch, tmp_path)
    monkeypatch.setattr("cockpit.tui.app.resolve_tool", lambda: "cmux")
    refs: list[str] = []
    monkeypatch.setattr(
        "cockpit.tui.app.select_workspace", lambda ref, **k: refs.append(ref)
    )
    app, _ = _make_app()
    async with app.run_test() as pilot:
        await pilot.pause()
        app._render_table([("repo", "repo", None, "none", [wt])])
        await pilot.pause()
        app.query_one(WorktreeTable).focus()
        await pilot.pause()
        await pilot.press("enter")
        await pilot.pause(0.6)
    assert refs == ["ws1"]


async def test_focus_via_double_click(monkeypatch, tmp_path):
    wt = _seed_one_worktree(monkeypatch, tmp_path)
    monkeypatch.setattr("cockpit.tui.app.resolve_tool", lambda: "cmux")
    refs: list[str] = []
    monkeypatch.setattr(
        "cockpit.tui.app.select_workspace", lambda ref, **k: refs.append(ref)
    )
    app, _ = _make_app()
    async with app.run_test() as pilot:
        await pilot.pause()
        app._render_table([("repo", "repo", None, "none", [wt])])
        await pilot.pause()
        # Row 1 (y=2 incl. the column header) is the worktree; row 1 is the repo
        # group header.
        await pilot.click(WorktreeTable, offset=(2, 2), times=2)
        await pilot.pause(0.6)
    assert refs == ["ws1"]


async def test_single_click_does_not_focus(monkeypatch, tmp_path):
    wt = _seed_one_worktree(monkeypatch, tmp_path)
    monkeypatch.setattr("cockpit.tui.app.resolve_tool", lambda: "cmux")
    refs: list[str] = []
    monkeypatch.setattr(
        "cockpit.tui.app.select_workspace", lambda ref, **k: refs.append(ref)
    )
    app, _ = _make_app()
    async with app.run_test() as pilot:
        await pilot.pause()
        app._render_table([("repo", "repo", None, "none", [wt])])
        await pilot.pause()
        await pilot.click(WorktreeTable, offset=(2, 1))
        await pilot.pause(0.4)
    assert refs == []  # single click only moves the cursor


@pytest.mark.covers("tui.focus-limux~1")
async def test_focus_existing_selects_on_limux(monkeypatch, tmp_path):
    wt = _seed_one_worktree(monkeypatch, tmp_path)
    cap, cwds = _patch_focus(monkeypatch, backend="limux", has_ws=True)
    cwds["ws1"] = wt.path
    app, _ = _make_app()
    await _press_focus(app, wt)
    assert cap["select"] == ["ws1"]
    assert cap["orphan"] == [] and cap["pr"] == []


@pytest.mark.covers("tui.focus-limux~1")
@pytest.mark.parametrize("has_ws", [True, False])
async def test_a_refused_select_is_never_toasted_as_focused(
    monkeypatch, tmp_path, has_ws
):
    # A limux too old for `select-workspace` exits nonzero. The real
    # `select_workspace` runs here, so dropping its `check=True` fails this.
    wt = _seed_one_worktree(monkeypatch, tmp_path)
    _, cwds = _patch_focus(monkeypatch, backend="limux", has_ws=has_ws)
    cwds["ws1"] = wt.path

    def refuse(*args, check=True):
        if check:
            raise RuntimeError("unknown command: select-workspace")
        return ""

    monkeypatch.setattr("cockpit.tui.app.select_workspace", select_workspace)
    monkeypatch.setattr("cockpit.lib.cmux.cmux", refuse)
    app, _ = _make_app()
    toasts: list[tuple[str, str]] = []
    monkeypatch.setattr(
        app,
        "notify",
        lambda message, *, severity="information", **_k: toasts.append(
            (severity, message)
        ),
    )
    await _press_focus(app, wt)
    ((severity, message),) = toasts
    assert severity == "warning"
    assert "limux" in message and "focused" not in message


def _patch_focus(monkeypatch, *, backend, has_ws):
    """Wire `f`'s leaves: `resolve_tool` → backend, `workspace_cwds`/`names` so
    the row's worktree either already has a workspace (`has_ws`) or not, and
    capturing stubs for both spawn helpers + `select_workspace`. `f` is the one
    "focus, spawning if missing" verb, so these cover the whole open path."""
    monkeypatch.setattr("cockpit.tui.app.resolve_tool", lambda: backend)
    cwds = {"ws1": Path("/x")}  # placeholder; the test sets the real path below
    monkeypatch.setattr(
        "cockpit.tui.app.workspace_cwds",
        lambda *, include_self=False: cwds if has_ws else {},
    )
    monkeypatch.setattr(
        "cockpit.tui.app.workspace_names", lambda: {"ws1": "feat-a"} if has_ws else {}
    )
    cap: dict[str, list] = {
        "select": [],
        "orphan": [],
        "pr": [],
        "review": [],
        "kw": [],
    }

    def _spawn_orphan(wt, **k):
        cap["orphan"].append(wt.branch)
        cap["review"].append(k["review"])
        cap["kw"].append(k)
        return "ws2"

    def _spawn_pr(pr, wt, **k):
        cap["pr"].append(pr.number)
        cap["kw"].append(k)
        return "ws2"

    monkeypatch.setattr(
        "cockpit.tui.app.select_workspace", lambda ref, **k: cap["select"].append(ref)
    )
    monkeypatch.setattr("cockpit.tui.app.spawn_orphan_workspace", _spawn_orphan)
    monkeypatch.setattr("cockpit.tui.app.spawn_pr_workspace", _spawn_pr)
    return cap, cwds


async def _press_focus(app, wt):
    async with app.run_test() as pilot:
        await pilot.pause()
        app._render_table([("repo", "repo", None, "none", [wt])])
        await pilot.pause()
        await pilot.press("f")
        await pilot.pause(0.6)


async def test_focus_spawns_orphan_when_missing(monkeypatch, tmp_path):
    # No workspace + no cached PR → `f` spawns an orphan workspace, then focuses.
    wt = _seed_one_worktree(monkeypatch, tmp_path)
    cap, _ = _patch_focus(monkeypatch, backend="cmux", has_ws=False)
    app, _ = _make_app()
    await _press_focus(app, wt)
    assert cap["orphan"] == [wt.branch]
    assert cap["pr"] == []
    assert cap["select"] == ["ws2"]


@pytest.mark.covers("table.held-glyph~1")
async def test_focus_on_held_row_selects_the_holding_workspace(monkeypatch, tmp_path):
    # The daemon wrote `held-by`: a session from another workspace is in this
    # worktree, so `f` goes there instead of spawning a duplicate.
    from cockpit.lib.cache import write_held_by_cache

    wt = _seed_one_worktree(monkeypatch, tmp_path)
    cap, _ = _patch_focus(monkeypatch, backend="cmux", has_ws=False)
    host = tmp_path / "host"
    host.mkdir()
    monkeypatch.setattr(
        "cockpit.tui.app.workspace_cwds",
        lambda *, include_self=False: {"wsHost": host},
    )
    write_held_by_cache(wt.path, str(host))
    app, _ = _make_app()
    await _press_focus(app, wt)
    assert cap["select"] == ["wsHost"]
    assert cap["orphan"] == [] and cap["pr"] == []


@pytest.mark.covers("spawn.orphan-trust~1")
@pytest.mark.parametrize("foreign", [True, False])
async def test_focus_orphan_fallback_confines_a_foreign_head(
    monkeypatch, tmp_path, foreign
):
    # A coworker's fork-PR worktree has no cached payload, so `f` lands here;
    # the review flag must come from who owns the head, not from the miss.
    wt = _seed_one_worktree(monkeypatch, tmp_path)
    cap, _ = _patch_focus(monkeypatch, backend="cmux", has_ws=False)
    monkeypatch.setattr("cockpit.tui.app.head_is_foreign", lambda *_a: foreign)
    app, _ = _make_app()
    await _press_focus(app, wt)
    assert cap["review"] == [foreign]


async def test_focus_spawns_pr_when_payload(monkeypatch, tmp_path):
    # No workspace but a cached PR → reconstruct it and spawn a PR workspace.
    wt = _seed_one_worktree(monkeypatch, tmp_path)
    cap, _ = _patch_focus(monkeypatch, backend="cmux", has_ws=False)
    monkeypatch.setattr(
        "cockpit.tui.app.find_pr_payload",
        lambda *a, **k: {"number": 42, "title": "t", "branch": wt.branch},
    )
    monkeypatch.setattr("cockpit.tui.app.load_pref", lambda n: None)
    app, _ = _make_app()
    await _press_focus(app, wt)
    assert cap["pr"] == [42]
    assert cap["orphan"] == []
    assert cap["select"] == ["ws2"]


@pytest.mark.covers("spawn.auto-prompt-off~3")
@pytest.mark.parametrize(
    ("top", "entry", "mine", "seeded"),
    [
        ({}, {}, True, True),
        ({"auto_prompt": False}, {}, True, False),
        ({}, {"auto_prompt": False}, True, False),
        ({"auto_prompt": False}, {"auto_prompt": True}, True, True),
        ({"auto_prompt": False}, {}, False, False),  # a coworker's PR
        ({}, {}, None, True),  # no PR
        ({"auto_prompt": False}, {}, None, False),
    ],
)
async def test_focus_follows_auto_prompt(
    monkeypatch, tmp_path, top, entry, mine, seeded
):
    wt = _seed_one_worktree(monkeypatch, tmp_path)
    cap, _ = _patch_focus(monkeypatch, backend="limux", has_ws=False)
    monkeypatch.setattr(
        "cockpit.tui.app.load_config",
        lambda: {**top, "repos": [{"name": "repo", "path": str(tmp_path), **entry}]},
    )
    if mine is not None:
        monkeypatch.setattr(
            "cockpit.tui.app.find_pr_payload",
            lambda *a, **k: {
                "number": 42,
                "title": "t",
                "branch": wt.branch,
                "author": "" if mine else "coworker",
            },
        )
        monkeypatch.setattr("cockpit.tui.app.load_pref", lambda n: None)
    app, _ = _make_app()
    await _press_focus(app, wt)
    (kw,) = cap["kw"]
    assert kw["seed"] is seeded
    assert kw["actor"] == "tui"


@pytest.mark.covers("tui.focus-limux~1")
async def test_focus_spawns_then_selects_on_limux(monkeypatch, tmp_path):
    wt = _seed_one_worktree(monkeypatch, tmp_path)
    cap, _ = _patch_focus(monkeypatch, backend="limux", has_ws=False)
    app, _ = _make_app()
    await _press_focus(app, wt)
    assert cap["orphan"] == [wt.branch]
    assert cap["select"] == ["ws2"]


async def test_focus_noop_when_tool_none(monkeypatch, tmp_path):
    # tool=none → no backend, so `f` neither spawns nor focuses.
    wt = _seed_one_worktree(monkeypatch, tmp_path)
    cap, _ = _patch_focus(monkeypatch, backend="none", has_ws=False)
    app, _ = _make_app()
    await _press_focus(app, wt)
    assert cap["orphan"] == [] and cap["pr"] == [] and cap["select"] == []


async def test_focus_no_worktree_repo_switches_by_repo_name(monkeypatch, tmp_path):
    # A `use_worktree: false` repo's checkout can host several sessions rooted at
    # the same cwd, so `f` there resolves the session by REPO NAME, not cwd —
    # switching to a workspace named after the repo even when the cwd match would
    # miss.
    wt = Worktree(path=tmp_path, branch="master")
    monkeypatch.setattr(
        "cockpit.tui.app.load_config",
        lambda: {
            "repos": [{"name": "myrepo", "path": str(tmp_path), "use_worktree": False}],
        },
    )
    monkeypatch.setattr(
        "cockpit.tui.app.worktrees",
        lambda p, prefix="", repo_name="", sidebar_tag="": [wt],
    )
    monkeypatch.setattr("cockpit.tui.app.find_pr_payload", lambda *a, **k: None)
    monkeypatch.setattr("cockpit.tui.app.resolve_tool", lambda: "cmux")
    # The repo-named workspace lives at a DIFFERENT cwd, so a cwd match misses;
    # only the name match ("myrepo") can find it.
    monkeypatch.setattr(
        "cockpit.tui.app.workspace_cwds",
        lambda *, include_self=False: {"wsX": Path("/elsewhere")},
    )
    monkeypatch.setattr("cockpit.tui.app.workspace_names", lambda: {"wsX": "myrepo"})
    refs: list[str] = []
    monkeypatch.setattr(
        "cockpit.tui.app.select_workspace", lambda ref, **k: refs.append(ref)
    )
    spawned: list = []
    monkeypatch.setattr(
        "cockpit.tui.app.spawn_orphan_workspace", lambda wt, **k: spawned.append(wt)
    )
    app, _ = _make_app()
    await _press_focus(app, wt)
    assert refs == ["wsX"]
    assert spawned == []  # switched to the existing named session, no spawn


async def test_close_key_enqueues_when_clean(monkeypatch, tmp_path):
    wt = _seed_one_worktree(monkeypatch, tmp_path)
    monkeypatch.setattr("cockpit.tui.app.resolve_pr_state", lambda *a, **k: ("", None))
    enq: list = []
    monkeypatch.setattr("cockpit.tui.app.enqueue", lambda req: enq.append(req))
    app, _ = _make_app()
    async with app.run_test() as pilot:
        await pilot.pause()
        app._render_table([("repo", "repo", None, "none", [wt])])
        await pilot.pause()
        await pilot.press("c")
        await pilot.pause(0.6)
    assert len(enq) == 1
    req = enq[0]
    assert req.ref == "ws1"
    assert req.worktree_path == wt.path
    assert req.branch == "khivi/feat-a"
    assert req.forced is False


@pytest.mark.covers("teardown.drain-ownership~1")
async def test_close_key_queues_an_off_prefix_branch_as_not_mine(monkeypatch, tmp_path):
    wt = _seed_one_worktree(monkeypatch, tmp_path, branch="dependabot/x")
    monkeypatch.setattr(
        "cockpit.tui.app.load_config",
        lambda: {
            "repos": [
                {"name": "repo", "path": str(tmp_path), "branch_prefix": "khivi/"}
            ]
        },
    )
    monkeypatch.setattr("cockpit.tui.app.resolve_pr_state", lambda *a, **k: ("", None))
    enq: list = []
    monkeypatch.setattr("cockpit.tui.app.enqueue", lambda req: enq.append(req))
    app, _ = _make_app()
    async with app.run_test() as pilot:
        await pilot.pause()
        app._render_table([("repo", "repo", None, "none", [wt])])
        await pilot.pause()
        await pilot.press("c")
        await pilot.pause(0.6)
    assert [r.is_mine for r in enq] == [False]


async def test_close_key_refuses_on_blockers(monkeypatch, tmp_path):
    wt = _seed_one_worktree(monkeypatch, tmp_path)
    monkeypatch.setattr("cockpit.tui.app.resolve_pr_state", lambda *a, **k: ("OPEN", 1))
    enq: list = []
    monkeypatch.setattr("cockpit.tui.app.enqueue", lambda req: enq.append(req))
    app, _ = _make_app()
    async with app.run_test() as pilot:
        await pilot.pause()
        app._render_table([("repo", "repo", None, "none", [wt])])
        await pilot.pause()
        await pilot.press("c")
        await pilot.pause(0.6)
    assert enq == []  # `c` (no force) refuses on the open-PR soft blocker


async def test_force_close_key_overrides_open_pr(monkeypatch, tmp_path):
    # `C` force-close: it enqueues despite the soft open-PR blocker. No hard
    # blockers (the seeded path isn't a real worktree).
    wt = _seed_one_worktree(monkeypatch, tmp_path)
    monkeypatch.setattr("cockpit.tui.app.worktree_state_blockers", lambda *a, **k: [])
    monkeypatch.setattr("cockpit.tui.app.resolve_pr_state", lambda *a, **k: ("OPEN", 1))
    enq: list = []
    monkeypatch.setattr("cockpit.tui.app.enqueue", lambda req: enq.append(req))
    app, _ = _make_app()
    async with app.run_test() as pilot:
        await pilot.pause()
        app._render_table([("repo", "repo", None, "none", [wt])])
        await pilot.pause()
        await pilot.press("C")
        await pilot.pause(0.6)
    assert len(enq) == 1
    assert enq[0].forced is True  # force flag propagates to the teardown request


async def test_force_close_key_still_refuses_hard_blockers(monkeypatch, tmp_path):
    # Force never overrides uncommitted / unlanded work.
    wt = _seed_one_worktree(monkeypatch, tmp_path)
    monkeypatch.setattr(
        "cockpit.tui.app.worktree_state_blockers",
        lambda *a, **k: ["1 uncommitted file(s)"],
    )
    enq: list = []
    monkeypatch.setattr("cockpit.tui.app.enqueue", lambda req: enq.append(req))
    app, _ = _make_app()
    async with app.run_test() as pilot:
        await pilot.pause()
        app._render_table([("repo", "repo", None, "none", [wt])])
        await pilot.pause()
        await pilot.press("C")
        await pilot.pause(0.6)
    assert enq == []  # hard blocker stands even under force


async def test_close_key_merge_aware_clears_hard_unlanded(monkeypatch, tmp_path):
    # The squash-merge fix at the TUI layer: an out-of-band merge resolved live
    # as MERGED feeds pr_merged=True into the *hard* gate, so the false-positive
    # unlanded block is skipped and the close enqueues (with delete_branch set).
    wt = _seed_one_worktree(monkeypatch, tmp_path)
    monkeypatch.setattr(
        "cockpit.tui.app.resolve_pr_state", lambda *a, **k: ("MERGED", 7)
    )
    seen: list = []

    def _spy_blockers(
        path, *, branch=None, is_mine=True, pr_merged=False, is_primary=False
    ):
        seen.append(pr_merged)
        # Mirror the real gate: a merged PR skips the unlanded check.
        return [] if pr_merged else ["3 unlanded commit(s)"]

    monkeypatch.setattr("cockpit.tui.app.worktree_state_blockers", _spy_blockers)
    enq: list = []
    monkeypatch.setattr("cockpit.tui.app.enqueue", lambda req: enq.append(req))
    app, _ = _make_app()
    async with app.run_test() as pilot:
        await pilot.pause()
        app._render_table([("repo", "repo", None, "none", [wt])])
        await pilot.pause()
        await pilot.press("c")
        await pilot.pause(0.6)
    assert seen == [True]  # MERGED flowed into the hard gate
    assert len(enq) == 1
    assert enq[0].delete_branch is True  # merged → local ref is reaped


async def test_focus_shows_notification(monkeypatch, tmp_path):
    # The log pane is removed, so a toast is the only on-screen feedback.
    wt = _seed_one_worktree(monkeypatch, tmp_path)
    monkeypatch.setattr("cockpit.tui.app.resolve_tool", lambda: "cmux")
    monkeypatch.setattr("cockpit.tui.app.select_workspace", lambda ref, **k: None)
    toasts: list[str] = []
    app, _ = _make_app()
    monkeypatch.setattr(app, "notify", lambda msg, **k: toasts.append(msg))
    async with app.run_test() as pilot:
        await pilot.pause()
        app._render_table([("repo", "repo", None, "none", [wt])])
        await pilot.pause()
        await pilot.press("f")
        await pilot.pause(0.6)
    assert any("focused" in t for t in toasts)


async def test_close_key_noop_when_table_empty(monkeypatch):
    enq: list = []
    monkeypatch.setattr("cockpit.tui.app.enqueue", lambda req: enq.append(req))
    app, _ = _make_app()
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.press("c")
        await pilot.pause(0.3)
    assert enq == []


async def test_mute_key_mutes_unmuted_pr(monkeypatch, tmp_path):
    from cockpit.lib.nudges import NudgePref

    wt = _seed_one_worktree(monkeypatch, tmp_path)
    monkeypatch.setattr("cockpit.tui.app.read_text", lambda *a, **k: "123")
    monkeypatch.setattr("cockpit.tui.app.load_pref", lambda pr: NudgePref())
    saved: list = []
    monkeypatch.setattr(
        "cockpit.tui.app.save_pref", lambda pr, pref: saved.append((pr, pref))
    )
    app, calls = _make_app()
    async with app.run_test() as pilot:
        await pilot.pause()
        app._render_table([("repo", "repo", None, "none", [wt])])
        await pilot.pause()
        before = calls["slow"]
        await pilot.press("m")
        await pilot.pause(0.6)
    assert len(saved) == 1
    key, pref = saved[0]
    # Per-repo key, not a bare "123" — PR numbers collide across repos, and a
    # shared file would mute every repo's #123 at once.
    assert key == f"acme_{tmp_path.name}__123"
    assert pref.muted  # muted
    assert calls["slow"] > before  # kicks the slow tick to republish pr-muted
    # The kick is scoped to the row's repo path, not a full all-repos reconcile,
    # so the line refreshes without round-tripping `gh` for every other repo.
    assert calls["only_repo"][-1] == str(Path(tmp_path))


async def test_snooze_key_clears_a_mute_and_snapshots_the_wake_state(
    monkeypatch, tmp_path
):
    # `z` on a muted row supersedes the mute: mute wins everywhere it's read, so
    # leaving it set would swallow both the fold and the snooze's wake. The wake
    # snapshots (review activity + the PR's current issue) come off the cached
    # payload — no `gh` from the TUI.
    from cockpit.lib.nudges import NudgePref

    wt = _seed_one_worktree(monkeypatch, tmp_path)
    monkeypatch.setattr("cockpit.tui.app.read_text", lambda *a, **k: "123")
    monkeypatch.setattr(
        "cockpit.tui.app.load_pref", lambda pr: NudgePref(muted=True, until=1.0)
    )
    monkeypatch.setattr(
        "cockpit.tui.app.find_pr_payload",
        lambda branch, repo: {
            "total": 2,
            "review": "APPROVED",
            "nudge": "ci",
            "headRefOid": "cafe",
        },
    )
    saved: list = []
    monkeypatch.setattr(
        "cockpit.tui.app.save_pref", lambda pr, pref: saved.append((pr, pref))
    )
    app, _ = _make_app()
    async with app.run_test() as pilot:
        await pilot.pause()
        app._render_table([("repo", "repo", None, "none", [wt])])
        await pilot.pause()
        await pilot.press("z")
        await pilot.pause(0.6)
    assert len(saved) == 1
    key, pref = saved[0]
    assert key == f"acme_{tmp_path.name}__123"  # per-repo, not a bare "123"
    assert pref.snoozed
    assert not pref.muted and pref.until is None
    assert pref.wake_on == "2|APPROVED"
    assert pref.wake_nudge == "ci"  # already failing → this issue won't re-wake it
    assert pref.wake_head == "cafe"  # a push by the author re-wakes a review snooze


@pytest.mark.parametrize("key,snoozed", [("m", False), ("z", True)])
async def test_mute_and_snooze_restamp_their_cells_on_the_keypress(
    monkeypatch, tmp_path, key, snoozed
):
    # The keypress IS the source for mute/snooze, so the row must repaint now
    # rather than at the end of the kicked cycle — a `z` that leaves the row
    # unfolded and the footer still reading "Snooze" reads as a dropped key.
    from cockpit.lib.nudges import NudgePref

    wt = _seed_one_worktree(monkeypatch, tmp_path)
    monkeypatch.setattr("cockpit.tui.app.read_text", lambda *a, **k: "123")
    monkeypatch.setattr("cockpit.tui.app.load_pref", lambda pr: NudgePref())
    monkeypatch.setattr("cockpit.tui.app.save_pref", lambda pr, pref: None)
    stamped: list = []
    monkeypatch.setattr(
        "cockpit.tui.app.restamp_pref",
        lambda repo, num, cwd, pref: stamped.append((repo, num, cwd, pref)),
    )
    app, _ = _make_app()
    async with app.run_test() as pilot:
        await pilot.pause()
        app._render_table([("repo", "repo", None, "none", [wt])])
        await pilot.pause()
        await pilot.press(key)
        await pilot.pause(0.6)
    assert len(stamped) == 1
    repo_name, num, cwd, pref = stamped[0]
    # The nwo-derived cache key, the PR number the snapshot is filed under, and
    # the worktree whose cells repaint — keyed by path, since a branch name is
    # only unique inside one repo.
    assert (repo_name, num, cwd) == (f"acme/{tmp_path.name}", 123, wt.path)
    assert pref.snoozed is snoozed and pref.muted is not snoozed


async def test_sync_action_kicks_full_cycle_not_scoped(monkeypatch, tmp_path):
    # The palette's "Sync now" reconciles *every* repo — its kick passes
    # only_repo=None, unlike the per-row keys which scope to the cursor row.
    _seed_one_worktree(monkeypatch, tmp_path)
    app, calls = _make_app()
    async with app.run_test() as pilot:
        await pilot.pause(0.8)
        before = calls["slow"]
        app.action_sync()
        await pilot.pause(0.6)
    assert calls["slow"] > before
    assert calls["only_repo"][-1] is None  # full reconcile, not scoped


async def test_mute_key_unmutes_muted_pr(monkeypatch, tmp_path):
    from cockpit.lib.nudges import NudgePref

    wt = _seed_one_worktree(monkeypatch, tmp_path)
    monkeypatch.setattr("cockpit.tui.app.read_text", lambda *a, **k: "123")
    monkeypatch.setattr(
        "cockpit.tui.app.load_pref",
        lambda pr: NudgePref(muted=True),
    )
    saved: list = []
    monkeypatch.setattr(
        "cockpit.tui.app.save_pref", lambda pr, pref: saved.append((pr, pref))
    )
    app, _ = _make_app()
    async with app.run_test() as pilot:
        await pilot.pause()
        app._render_table([("repo", "repo", None, "none", [wt])])
        await pilot.pause()
        await pilot.press("m")
        await pilot.pause(0.6)
    assert len(saved) == 1
    key, pref = saved[0]
    assert key == f"acme_{tmp_path.name}__123"
    assert not pref.muted  # cleared → unmuted


async def test_mute_key_noop_when_no_pr(monkeypatch, tmp_path):
    wt = _seed_one_worktree(monkeypatch, tmp_path)
    monkeypatch.setattr("cockpit.tui.app.read_text", lambda *a, **k: "")
    saved: list = []
    monkeypatch.setattr(
        "cockpit.tui.app.save_pref", lambda pr, pref: saved.append((pr, pref))
    )
    app, _ = _make_app()
    async with app.run_test() as pilot:
        await pilot.pause()
        app._render_table([("repo", "repo", None, "none", [wt])])
        await pilot.pause()
        await pilot.press("m")
        await pilot.pause(0.6)
    assert saved == []  # no PR on this row → nothing written


async def test_new_key_opens_text_box(monkeypatch, tmp_path):
    # `n` pushes the new-workspace modal with an input ready for typing.
    from cockpit.tui.widgets.new_workspace_screen import NewWorkspaceScreen

    _seed_one_worktree(monkeypatch, tmp_path)
    app, _ = _make_app()
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.press("n")
        await pilot.pause()
        assert isinstance(app.screen, NewWorkspaceScreen)


class _ExitedProc:
    """A `Popen` stand-in for a spawn child that already exited with `rc`."""

    def __init__(self, rc: int = 0) -> None:
        self.rc = rc

    def wait(self) -> int:
        return self.rc


def _run_launch(monkeypatch, rc: int, error: str) -> tuple[list, list, dict]:
    """Drive `_launch_spawn` synchronously against a child that writes `error` to
    its result file and exits `rc`. Returns (notifications, severities, env)."""
    seen: dict = {}

    def fake_popen(cmd, **kw):
        from cockpit.lib.spawn_results import SPAWN_RESULT_ENV

        seen["env"] = kw["env"]
        Path(kw["env"][SPAWN_RESULT_ENV]).write_text(error)
        return _ExitedProc(rc)

    monkeypatch.setattr("subprocess.Popen", fake_popen)
    app, _ = _make_app()
    notified: list = []
    severities: list = []

    def fake_notify(self, m, *, severity="information", timeout=4.0):
        notified.append(m)
        severities.append(severity)

    monkeypatch.setattr(CockpitApp, "_notify", fake_notify)
    monkeypatch.setattr(app, "call_from_thread", lambda fn, *a, **k: None)
    CockpitApp._launch_spawn.__wrapped__(app, "https://x.ghe.com/O/r/pull/1", None)  # type: ignore[attr-defined]
    return notified, severities, seen["env"]


@pytest.mark.covers("spawn.tui-failure~1")
def test_a_failed_tui_spawn_toasts_its_error(monkeypatch):
    from cockpit.lib.spawn_results import SPAWN_RESULT_ENV

    notified, severities, env = _run_launch(monkeypatch, 1, "ERR not a valid branch")
    assert severities[-1] == "error"
    assert "https://x.ghe.com/O/r/pull/1" in notified[-1]
    assert "ERR not a valid branch" in notified[-1]
    assert not Path(env[SPAWN_RESULT_ENV]).exists()


@pytest.mark.covers("spawn.tui-failure~1")
def test_a_succeeded_tui_spawn_toasts_no_error(monkeypatch):
    from cockpit.lib.spawn_results import SPAWN_RESULT_ENV

    _notified, severities, env = _run_launch(monkeypatch, 0, "")
    assert "error" not in severities
    assert not Path(env[SPAWN_RESULT_ENV]).exists()


def test_a_failed_tui_spawn_without_an_error_line_names_the_log(monkeypatch):
    notified, severities, _env = _run_launch(monkeypatch, 2, "")
    assert severities[-1] == "error"
    assert "exit 2" in notified[-1] and "spawn.log" in notified[-1]


async def test_a_ghe_issue_url_routes_on_its_own_host(monkeypatch):
    app, _ = _make_app()
    launched: list = []
    asked: list = []
    monkeypatch.setattr(
        CockpitApp, "_launch_spawn", lambda self, s, cwd: launched.append(s)
    )

    def fake_find(nwo, host=""):
        asked.append((nwo, host))
        return {"name": "widgets"}

    monkeypatch.setattr("cockpit.lib.config.find_repo_by_nwo", fake_find)
    app._start_ticket("https://acme.ghe.com/acme/widgets/issues/77")
    assert asked == [("acme/widgets", "acme.ghe.com")]
    assert launched == ["https://acme.ghe.com/acme/widgets/issues/77 --repo widgets"]


@pytest.mark.covers("spawn.survives-upgrade~1")
async def test_new_box_submit_launches_spawn(monkeypatch, tmp_path):
    # Submitting the box fires `cockpit new` via module dispatch detached (cwd =
    # selected row's repo so a bare name routes correctly) with the typed source,
    # then kicks the slow tick so the new worktree surfaces.
    from cockpit.tui.widgets.new_workspace_screen import NewWorkspaceScreen

    wt = _seed_one_worktree(monkeypatch, tmp_path)
    launched: dict = {}

    def fake_popen(cmd, **kwargs):
        launched["cmd"] = cmd
        launched["cwd"] = kwargs.get("cwd")
        return _ExitedProc()

    monkeypatch.setattr("subprocess.Popen", fake_popen)
    monkeypatch.setattr("cockpit.tui.app.stable_python", lambda: "/opt/stable/python")
    app, calls = _make_app()
    async with app.run_test() as pilot:
        await pilot.pause()
        app._render_table([("repo", "repo", None, "none", [wt])])
        await pilot.pause()
        before = calls["slow"]
        await pilot.press("n")
        await pilot.pause()
        assert isinstance(app.screen, NewWorkspaceScreen)
        await pilot.press(*"fix-login")
        await pilot.press("enter")
        await pilot.pause(0.6)
    cmd = launched["cmd"]
    assert cmd[-1] == "fix-login"  # typed source forwarded as the final spawn arg
    # Module dispatch, not `spawn.py` by path (path invocation shadows the
    # `cockpit` package on sys.path[0] → ModuleNotFoundError in the child).
    # The upgrade-stable interpreter, not a Cellar path `brew upgrade` deletes.
    assert cmd[:5] == ["/opt/stable/python", "-P", "-m", "cockpit.cli", "new"]
    assert not any("spawn.py" in str(part) for part in cmd)
    assert launched["cwd"] == str(tmp_path)  # selected row's repo path
    assert calls["slow"] > before  # kicked so the new worktree surfaces


async def test_new_box_cancel_does_not_spawn(monkeypatch, tmp_path):
    # Escape (or blank submit) dismisses without launching spawn.
    _seed_one_worktree(monkeypatch, tmp_path)
    launched: list = []

    def _fake_popen(cmd, **k):
        launched.append(cmd)
        return _ExitedProc()

    monkeypatch.setattr("subprocess.Popen", _fake_popen)
    app, _ = _make_app()
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.press("n")
        await pilot.pause()
        await pilot.press("escape")
        await pilot.pause(0.4)
    assert launched == []


async def test_new_box_selected_repo_becomes_spawn_cwd(monkeypatch, tmp_path):
    # With multiple repos, the modal's repo Select drives spawn.py's cwd — so a
    # bare name routes to the *chosen* repo, not the cursor row's.
    from textual.widgets import Input, Select

    from cockpit.tui.widgets.new_workspace_screen import NewWorkspaceScreen

    repo_a = tmp_path / "a"
    repo_b = tmp_path / "b"
    repo_a.mkdir()
    repo_b.mkdir()
    wt = Worktree(path=repo_a / "wt-a", branch="khivi/feat-a")
    monkeypatch.setattr(
        "cockpit.tui.app.load_config",
        lambda: {
            "repos": [
                {"name": "a", "path": str(repo_a)},
                {"name": "b", "path": str(repo_b)},
            ],
        },
    )
    monkeypatch.setattr(
        "cockpit.tui.app.worktrees",
        lambda p, prefix="", repo_name="", sidebar_tag="": [wt],
    )
    monkeypatch.setattr(
        "cockpit.tui.app.workspace_cwds", lambda *, include_self=False: {"ws1": wt.path}
    )
    monkeypatch.setattr("cockpit.tui.app.workspace_names", lambda: {"ws1": "feat-a"})
    monkeypatch.setattr("cockpit.tui.app.find_pr_payload", lambda *a, **k: None)

    launched: dict = {}
    monkeypatch.setattr(
        "subprocess.Popen",
        lambda cmd, **kw: launched.update(cmd=cmd, cwd=kw.get("cwd")) or _ExitedProc(),
    )
    app, _ = _make_app()
    async with app.run_test() as pilot:
        await pilot.pause()
        app._render_table([("a", "a", None, "none", [wt])])
        await pilot.pause()
        await pilot.press("n")
        await pilot.pause()
        assert isinstance(app.screen, NewWorkspaceScreen)
        # Pick repo b (cursor row is repo a), then submit a bare name.
        app.screen.query_one(Select).value = str(repo_b)
        app.screen.query_one("#nw-input", Input).value = "fix-login"
        await pilot.press("enter")
        await pilot.pause(0.6)
    assert launched["cmd"][-1] == "fix-login"
    assert launched["cwd"] == str(repo_b)  # chosen repo, not the cursor row's


@pytest.mark.covers("spawn.picker-parked~1")
async def test_new_box_sinks_parked_repos_and_unhides_on_spawn(monkeypatch, tmp_path):
    # A parked repo stays offered in the modal's picker, but sorts below the live
    # ones and is labelled `(hidden)`. Picking it is a deliberate un-park: the
    # repo has to be live for the kicked cycle to reconcile the new worktree at
    # all, since `cycle_all` skips parked repos.
    from textual.widgets import Input, Select

    from cockpit.lib.hidden import is_hidden, toggle_hidden
    from cockpit.tui.widgets.new_workspace_screen import NewWorkspaceScreen

    repo_a, repo_b = tmp_path / "a", tmp_path / "b"
    repo_a.mkdir()
    repo_b.mkdir()
    wt = Worktree(path=repo_a / "wt-a", branch="khivi/feat-a")
    monkeypatch.setattr(
        "cockpit.tui.app.load_config",
        lambda: {
            "repos": [
                {"name": "b", "path": str(repo_b)},  # parked, but listed first
                {"name": "a", "path": str(repo_a)},
            ],
        },
    )
    monkeypatch.setattr(
        "cockpit.tui.app.worktrees",
        lambda p, prefix="", repo_name="", sidebar_tag="": [wt],
    )
    monkeypatch.setattr(
        "cockpit.tui.app.workspace_cwds", lambda *, include_self=False: {}
    )
    monkeypatch.setattr("cockpit.tui.app.find_pr_payload", lambda *a, **k: None)
    launched: dict = {}
    monkeypatch.setattr(
        "subprocess.Popen",
        lambda cmd, **kw: launched.update(cmd=cmd, cwd=kw.get("cwd")) or _ExitedProc(),
    )
    toggle_hidden(repo_b)

    app, _ = _make_app()
    async with app.run_test() as pilot:
        await pilot.pause()
        app._render_table([("a", "a", None, "none", [wt])])
        await pilot.pause()
        await pilot.press("n")
        await pilot.pause()
        assert isinstance(app.screen, NewWorkspaceScreen)
        screen = app.screen
        # Config order puts b first; parked sinks it below a, dimmed + labelled.
        assert [p for _n, p in screen._repos] == [str(repo_a), str(repo_b)]
        assert screen._option_label("b", str(repo_b)).endswith(
            NewWorkspaceScreen.HIDDEN_SUFFIX
        )
        screen.query_one(Select).value = str(repo_b)
        screen.query_one("#nw-input", Input).value = "fix-login"
        await pilot.press("enter")
        await pilot.pause(0.6)
    assert launched["cwd"] == str(repo_b)
    assert not is_hidden(repo_b)  # spawning there un-parks it


async def test_h_parks_repo(monkeypatch, tmp_path):
    # `h` parks the cursor row's whole repo (persisted via lib/hidden) — it drops
    # out of the inventory entirely, even once revealed (a parked repo is dormant:
    # revealing it must not cost a `git worktree list`).
    from cockpit.lib.hidden import is_hidden

    alpha, beta = tmp_path / "alpha", tmp_path / "beta"
    alpha.mkdir()
    beta.mkdir()
    awt = Worktree(path=alpha / "wt", branch="khivi/feat")
    bwt = Worktree(path=beta / "wt", branch="khivi/other")
    monkeypatch.setattr(
        "cockpit.tui.app.load_config",
        lambda: {
            "repos": [
                {"name": "alpha", "path": str(alpha)},
                {"name": "beta", "path": str(beta)},
            ]
        },
    )
    monkeypatch.setattr(
        "cockpit.tui.app.worktrees",
        lambda p, prefix="", repo_name="", sidebar_tag="": [
            awt if Path(p) == alpha else bwt
        ],
    )
    # Parking closes the repo's workspaces — keep that off real cmux here.
    monkeypatch.setattr(
        "cockpit.tui.app.workspace_cwds", lambda *, include_self=False: {}
    )
    app, _ = _make_app()
    async with app.run_test() as pilot:
        await pilot.pause()
        app._render_table(
            [
                ("alpha", "alpha", None, "none", [awt]),
                ("beta", "beta", None, "none", [bwt]),
            ]
        )
        await pilot.pause()
        # Cursor auto-skips the header onto alpha's worktree row; `h` is
        # repo-scoped, so it parks alpha (not just that row).
        await pilot.press("h")
        await pilot.pause()
    assert is_hidden(alpha) and not is_hidden(beta)
    assert [n for n, *_ in app._gather_inventory(set())] == ["beta"]
    assert app._hidden_names() == {"alpha"}
    app._show_hidden = True
    assert [n for n, *_ in app._gather_inventory(set())] == ["beta"]


async def test_parking_closes_the_repos_workspaces(monkeypatch, tmp_path):
    # Hiding the TUI row while the repo's workspaces stay in the cmux sidebar
    # would just move the clutter, so parking closes them — but never the
    # daemon's own workspace, never a busy one, and never another repo's.
    repo, other = tmp_path / "repo", tmp_path / "other"
    repo.mkdir()
    other.mkdir()
    wt = Worktree(path=tmp_path / "repo-feat", branch="khivi/feat")
    wt.path.mkdir()
    monkeypatch.setattr(
        "cockpit.tui.app.load_config",
        lambda: {"repos": [{"name": "repo", "path": str(repo)}]},
    )
    monkeypatch.setattr("cockpit.tui.app.worktrees", lambda p, prefix="", **k: [wt])
    monkeypatch.setattr(
        "cockpit.tui.app.workspace_cwds",
        lambda *, include_self=False: {
            "workspace:1": repo,  # the checkout itself
            "workspace:2": wt.path,  # a sibling worktree — matched by cwd
            "workspace:3": repo,  # busy → spared
            "workspace:4": other,  # another repo → untouched
            "workspace:9": repo,  # the daemon's own → never closed
        },
    )
    monkeypatch.setattr(
        "cockpit.tui.app.workspace_is_idle", lambda ref: ref != "workspace:3"
    )
    closed: list[str] = []

    def _close(ref: str) -> bool:
        closed.append(ref)
        return True

    monkeypatch.setattr("cockpit.tui.app.cmux_close_workspace_best_effort", _close)
    app, _ = _make_app()
    app._self_ws = "workspace:9"
    async with app.run_test() as pilot:
        await pilot.pause()
        app._render_table([("repo", "repo", None, "none", [wt])])
        await pilot.pause()
        await pilot.press("h")
        await pilot.pause(0.5)
    assert sorted(closed) == ["workspace:1", "workspace:2"]


async def test_unparking_closes_nothing(monkeypatch, tmp_path):
    # `h` on an already-parked repo un-parks it — a pure display change; it must
    # not touch the sidebar (and certainly not close what it never opened).
    from cockpit.lib.hidden import toggle_hidden

    repo = tmp_path / "repo"
    repo.mkdir()
    wt = Worktree(path=repo, branch="master")
    monkeypatch.setattr(
        "cockpit.tui.app.load_config",
        lambda: {"repos": [{"name": "repo", "path": str(repo)}]},
    )
    monkeypatch.setattr("cockpit.tui.app.worktrees", lambda p, prefix="", **k: [wt])
    monkeypatch.setattr(
        "cockpit.tui.app.workspace_cwds",
        lambda *, include_self=False: {"workspace:1": repo},
    )
    monkeypatch.setattr("cockpit.tui.app.workspace_is_idle", lambda ref: True)
    closed: list[str] = []

    def _close(ref: str) -> bool:
        closed.append(ref)
        return True

    monkeypatch.setattr("cockpit.tui.app.cmux_close_workspace_best_effort", _close)
    toggle_hidden(repo)  # already parked
    app, _ = _make_app()
    app._show_hidden = True
    async with app.run_test() as pilot:
        await pilot.pause()
        app._render_table([("repo", "repo", None, "none", [wt])], None, {"repo"})
        await pilot.pause()
        await pilot.press("h")
        await pilot.pause(0.5)
    assert closed == []


async def test_h_on_group_header_parks_that_repo(monkeypatch, tmp_path):
    # Row keys are all suppressed on a group header — `h` is global precisely so
    # it still works there (and it resolves the header's own repo).
    from cockpit.lib.hidden import is_hidden

    repo = tmp_path / "solo"
    repo.mkdir()
    wt = Worktree(path=repo / "wt", branch="khivi/feat")
    monkeypatch.setattr(
        "cockpit.tui.app.load_config",
        lambda: {"repos": [{"name": "solo", "path": str(repo)}]},
    )
    monkeypatch.setattr(
        "cockpit.tui.app.workspace_cwds", lambda *, include_self=False: {}
    )
    app, _ = _make_app()
    async with app.run_test() as pilot:
        await pilot.pause()
        app._render_table([("solo", "solo", None, "none", [wt])])
        await pilot.pause()
        app.query_one(WorktreeTable).move_cursor(row=0)  # the group header
        await pilot.press("h")
        await pilot.pause()
    assert is_hidden(repo)


async def test_parked_repos_collapse_into_one_disclosure_row():
    from cockpit.tui.widgets.footer_bar import FooterBar
    from cockpit.tui.widgets.worktree_table import HIDDEN_ROW_KEY

    app, _ = _make_app()
    async with app.run_test() as pilot:
        await pilot.pause()
        wt = _wt("a", "khivi/feat")
        app._render_table(
            [("alpha", "alpha", None, "none", [wt])], None, {"beta", "gamma"}
        )
        await pilot.pause()
        table = app.query_one(WorktreeTable)
        # header + worktree + ONE line for both parked repos (not one each).
        assert table.row_count == 3
        assert HIDDEN_ROW_KEY in table._row_caps
        # It's a header-ish row: no path, so every row action no-ops there.
        table.move_cursor(row=2)
        assert table.current_path() is None
        await pilot.pause()
        # `h` reads as Reveal there, not Hide — one key, labelled by the row.
        assert "Reveal" in app.query_one(FooterBar).global_text


async def test_no_disclosure_row_when_nothing_parked():
    from cockpit.tui.widgets.footer_bar import FooterBar
    from cockpit.tui.widgets.worktree_table import HIDDEN_ROW_KEY

    app, _ = _make_app()
    async with app.run_test() as pilot:
        await pilot.pause()
        wt = _wt("a", "khivi/feat")
        app._render_table([("alpha", "alpha", None, "none", [wt])])
        await pilot.pause()
        table = app.query_one(WorktreeTable)
        assert table.row_count == 2
        assert HIDDEN_ROW_KEY not in table._row_caps
        table.move_cursor(row=0)  # the group header — where `h` is advertised
        await pilot.pause()
        assert "Hide" in app.query_one(FooterBar).global_text


async def test_expanded_disclosure_row_lists_parked_repos(monkeypatch, tmp_path):
    # `h` on the disclosure row expands it in place: the parked repos render as
    # dim name rows under it (no worktrees — they're dormant), and `h` on one of
    # those un-parks it. The whole loop is one key.
    from cockpit.lib.hidden import is_hidden, toggle_hidden
    from cockpit.tui.widgets.footer_bar import FooterBar
    from cockpit.tui.widgets.worktree_table import HIDDEN_ROW_KEY

    alpha, beta = tmp_path / "alpha", tmp_path / "beta"
    alpha.mkdir()
    beta.mkdir()
    awt = Worktree(path=alpha / "wt", branch="khivi/feat")
    monkeypatch.setattr(
        "cockpit.tui.app.load_config",
        lambda: {
            "repos": [
                {"name": "alpha", "path": str(alpha)},
                {"name": "beta", "path": str(beta)},
            ]
        },
    )
    monkeypatch.setattr("cockpit.tui.app.worktrees", lambda p, prefix="", **k: [awt])
    monkeypatch.setattr(
        "cockpit.tui.app.workspace_cwds", lambda *, include_self=False: {}
    )
    toggle_hidden(beta)
    app, _ = _make_app()
    # `h` re-renders through the real `_publish_inventory` (`_prime_table`), which
    # `_make_app` stubs out — restore the class method so expansion actually paints.
    del app._publish_inventory
    async with app.run_test() as pilot:
        await pilot.pause()
        app._render_table([("alpha", "alpha", None, "none", [awt])], None, {"beta"})
        await pilot.pause()
        table = app.query_one(WorktreeTable)
        assert table.row_count == 3  # alpha header + row + collapsed disclosure
        table.move_cursor(row=2)
        await pilot.press("h")  # expand
        await pilot.pause(0.5)
        assert app._show_hidden
        # A parked repo stays out of the inventory even revealed — its row comes
        # from the name set, so revealing costs no `git worktree list`.
        assert [n for n, *_ in app._gather_inventory(set())] == ["alpha"]
        assert table.row_count == 4
        assert table._current_row_key() == HIDDEN_ROW_KEY  # cursor stays put
        assert "(hidden)" in str(table.get_row_at(3)[0])
        # Down onto the revealed repo: `h` there reads Unhide, and un-parks it.
        table.move_cursor(row=3)
        await pilot.pause()
        assert "Unhide" in app.query_one(FooterBar).global_text
        await pilot.press("h")
        await pilot.pause(0.5)
    assert not is_hidden(beta)


# ── the per-repo snoozed fold (`z`) ─────────────────────────────────────────


def _snoozed_repo(monkeypatch, tmp_path):
    """A one-repo inventory whose only worktree is snoozed, with the flat cache
    pointed at a tmp dir so the `pr-snoozed` cell the fold reads is ours."""
    import cockpit.lib.cache as cache_mod

    cdir = tmp_path / "cockpit-cache"
    cdir.mkdir(exist_ok=True)
    monkeypatch.setattr(cache_mod, "FLAT_CACHE_DIR", cdir)
    dozing = Worktree(path=tmp_path / "dozing", branch="khivi/dozing")
    mine = Worktree(path=tmp_path / "mine", branch="khivi/mine")
    cache_mod.cwd_cache("pr-snoozed", dozing.path).write_text("snoozed")
    return [("alpha", "alpha", None, "none", [dozing, mine])], dozing, mine


async def test_z_opens_and_shuts_a_repos_snoozed_fold(monkeypatch, tmp_path):
    # `z` is one key with three meanings, read off the cursor row: on the
    # `▸ N snoozed` disclosure row it opens the pile it stands for, so the rows
    # `z` folded away are reachable from the row that says they exist.
    from cockpit.tui.widgets.footer_bar import FooterBar
    from cockpit.tui.widgets.worktree_table import snoozed_row_key

    inv, dozing, _mine = _snoozed_repo(monkeypatch, tmp_path)
    app, _ = _make_app()
    del app._publish_inventory  # `z` re-renders through the real `_prime_table`
    monkeypatch.setattr(app, "_gather_inventory", lambda *_a, **_k: inv)
    monkeypatch.setattr(app, "_live_workspace_paths", lambda: set())
    async with app.run_test() as pilot:
        await pilot.pause()
        app._render_table(inv)
        await pilot.pause()
        table = app.query_one(WorktreeTable)
        # header + my live row + the fold; the snoozed row is not rendered.
        assert table.row_count == 3
        table.focus()
        table.move_cursor(row=2)
        await pilot.pause()
        assert "Expand" in app.query_one(FooterBar).row_text
        await pilot.press("z")
        await pilot.pause(0.5)
        assert app._show_snoozed == {"alpha"}
        assert table.row_count == 4
        assert table.get_row_at(3)[0].plain.endswith("khivi-dozing")
        assert table._current_row_key() == snoozed_row_key("alpha")
        assert "Collapse" in app.query_one(FooterBar).row_text
        await pilot.press("z")
        await pilot.pause(0.5)
        assert app._show_snoozed == set()
        assert table.row_count == 3


@pytest.mark.covers("folds.snoozed-toggle~2")
async def test_the_fold_row_advertises_only_the_two_fold_keys(monkeypatch, tmp_path):
    # It carries no workspace, so every workspace-targeted row key would no-op
    # there. The two that stay both act on the FOLD itself: `z` opens and shuts
    # it, `A` asks every session in it. `h` goes too: parking the whole repo from
    # a row standing for one section of it would read as folding. The global keys
    # stay, exactly as on a group header.
    from cockpit.tui.widgets.footer_bar import FooterBar

    inv, *_ = _snoozed_repo(monkeypatch, tmp_path)
    app, _ = _make_app()
    async with app.run_test() as pilot:
        await pilot.pause()
        app._render_table(inv)
        await pilot.pause()
        app.query_one(WorktreeTable).move_cursor(row=2)
        await pilot.pause()
        footer = app.query_one(FooterBar)
        assert "Expand" in footer.row_text
        assert "Ask snoozed" in footer.row_text
        for gone in ("Focus", "Close", "Mute", "Nudge", "PR"):
            assert gone not in footer.row_text
        assert "Hide" not in footer.global_text
        assert "New" in footer.global_text and "Quit" in footer.global_text


async def test_enter_on_the_snoozed_fold_expands(monkeypatch, tmp_path):
    inv, *_ = _snoozed_repo(monkeypatch, tmp_path)
    app, _ = _make_app()
    del app._publish_inventory
    monkeypatch.setattr(app, "_gather_inventory", lambda *_a, **_k: inv)
    monkeypatch.setattr(app, "_live_workspace_paths", lambda: set())
    async with app.run_test() as pilot:
        await pilot.pause()
        app._render_table(inv)
        await pilot.pause()
        table = app.query_one(WorktreeTable)
        table.focus()
        table.move_cursor(row=2)
        await pilot.press("enter")
        await pilot.pause(0.5)
        assert app._show_snoozed == {"alpha"}


async def test_single_click_on_the_snoozed_fold_expands(monkeypatch, tmp_path):
    # Same affordance as the `▸ N repos hidden` row, for the same reason: a disclosure
    # triangle that needs a double-click doesn't read as one. Driven with the
    # cursor parked elsewhere, since `on_click` runs before DataTable moves it.
    inv, *_ = _snoozed_repo(monkeypatch, tmp_path)
    app, _ = _make_app()
    del app._publish_inventory
    monkeypatch.setattr(app, "_gather_inventory", lambda *_a, **_k: inv)
    monkeypatch.setattr(app, "_live_workspace_paths", lambda: set())
    async with app.run_test() as pilot:
        await pilot.pause()
        app._render_table(inv)
        await pilot.pause()
        app.query_one(WorktreeTable).move_cursor(row=0)
        # y: header at 0, group header at 1, worktree at 2, `▸ 1 snoozed` at 3.
        await pilot.click(WorktreeTable, offset=(2, 3))
        await pilot.pause(0.5)
        assert app._show_snoozed == {"alpha"}


async def test_a_snooze_lands_the_cursor_on_the_fold_that_swallowed_it(
    monkeypatch, tmp_path
):
    # `update_inventory` restores the cursor by *index*, so a row folding away
    # would leave it on whichever unrelated worktree slid up into that slot —
    # which reads as a dropped keypress. Land on the fold instead; its count is
    # then the feedback.
    from cockpit.tui.widgets.worktree_table import snoozed_row_key

    inv, dozing, mine = _snoozed_repo(monkeypatch, tmp_path)
    app, _ = _make_app()
    async with app.run_test() as pilot:
        await pilot.pause()
        app._render_table(inv)
        await pilot.pause()
        table = app.query_one(WorktreeTable)
        table.move_cursor(row=1)  # my live row
        app._follow_snoozed_row(
            {"name": "alpha", "path": str(tmp_path / "alpha")}, dozing
        )
        await pilot.pause()
        assert table._current_row_key() == snoozed_row_key("alpha")
        # A row that's still rendered keeps the cursor — it's the thing acted on.
        app._follow_snoozed_row(
            {"name": "alpha", "path": str(tmp_path / "alpha")}, mine
        )
        await pilot.pause()
        assert table._current_row_key() == str(mine.path)


async def test_a_snooze_into_an_open_fold_keeps_the_cursor_on_the_row(
    monkeypatch, tmp_path
):
    # The fold is open, so the row is still rendered — following it into the
    # disclosure row would move the cursor off the thing the user just acted on.
    inv, dozing, _mine = _snoozed_repo(monkeypatch, tmp_path)
    app, _ = _make_app()
    app._show_snoozed = {"alpha"}
    async with app.run_test() as pilot:
        await pilot.pause()
        app._render_table(inv)
        await pilot.pause()
        app._follow_snoozed_row(
            {"name": "alpha", "path": str(tmp_path / "alpha")}, dozing
        )
        await pilot.pause()
        assert app.query_one(WorktreeTable)._current_row_key() == str(dozing.path)


async def test_a_snooze_that_folds_nothing_leaves_the_cursor_alone(
    monkeypatch, tmp_path
):
    # "I snoozed it and the fold is shut" does NOT imply the row folded away:
    # `_split_snoozed` folds at *chain* granularity, so a snooze on a stack
    # member below the tip moves nothing. Predicting the target from the pref
    # would yank the cursor onto a fold whose count didn't change — the same
    # dropped-keypress feel the follow exists to prevent, inverted.
    import cockpit.lib.cache as cache_mod

    cdir = tmp_path / "cockpit-cache"
    cdir.mkdir(exist_ok=True)
    monkeypatch.setattr(cache_mod, "FLAT_CACHE_DIR", cdir)
    tip = Worktree(path=tmp_path / "tip", branch="khivi/tip")
    member = Worktree(path=tmp_path / "member", branch="khivi/member")
    dozing = Worktree(path=tmp_path / "dozing", branch="khivi/dozing")
    cache_mod.cwd_cache("pr-base", tip.path).write_text(member.branch)
    # An unrelated snoozed row, so the repo does have a (collapsed) fold row.
    cache_mod.cwd_cache("pr-snoozed", dozing.path).write_text("snoozed")
    # ...and the snooze the user just pressed, on a member *below* the tip.
    cache_mod.cwd_cache("pr-snoozed", member.path).write_text("snoozed")
    inv = [("alpha", "alpha", None, "none", [tip, member, dozing])]

    app, _ = _make_app()
    async with app.run_test() as pilot:
        await pilot.pause()
        app._render_table(inv)
        await pilot.pause()
        table = app.query_one(WorktreeTable)
        app._follow_snoozed_row(
            {"name": "alpha", "path": str(tmp_path / "alpha")}, member
        )
        await pilot.pause()
        assert table._current_row_key() == str(member.path)


async def test_gather_inventory_hides_workspaceless_no_worktree_row(
    monkeypatch, tmp_path
):
    # A `use_worktree: false` repo with no live workspace shows only its group
    # header — the branch row is unactionable, and `n` starts one on demand. With
    # a workspace open the row comes back. A normal (worktree-managed) repo is
    # never filtered.
    scratch, managed = tmp_path / "scratch", tmp_path / "managed"
    scratch.mkdir()
    managed.mkdir()
    swt = Worktree(path=scratch, branch="master")
    mwt = Worktree(path=managed, branch="feature")
    monkeypatch.setattr(
        "cockpit.tui.app.load_config",
        lambda: {
            "repos": [
                {"name": "scratch", "path": str(scratch), "use_worktree": False},
                {"name": "managed", "path": str(managed)},
            ]
        },
    )
    monkeypatch.setattr(
        "cockpit.tui.app.worktrees",
        lambda p, prefix="", repo_name="", sidebar_tag="": [
            swt if Path(p) == scratch else mwt
        ],
    )
    app, _ = _make_app()
    assert [(name, wts) for name, _, _, _, wts in app._gather_inventory(set())] == [
        ("scratch", []),
        ("managed", [mwt]),
    ]
    live = {scratch.resolve()}
    assert [(name, wts) for name, _, _, _, wts in app._gather_inventory(live)] == [
        ("scratch", [swt]),
        ("managed", [mwt]),
    ]


async def test_gather_inventory_clumps_an_orgs_repos(monkeypatch, tmp_path):
    # Repos sharing an `org` render adjacent even when `cockpit new` appended
    # them interleaved, and each carries the org's merged sidebar_color — that
    # pair is what makes an org read as one block in the table.
    paths = {}
    for name in ("acme-1", "solo", "acme-2"):
        paths[name] = tmp_path / name
        paths[name].mkdir()
    monkeypatch.setattr(
        "cockpit.tui.app.load_config",
        lambda: apply_org_defaults(
            {
                "repos": [
                    {"name": "acme-1", "path": str(paths["acme-1"]), "org": "acme"},
                    {"name": "solo", "path": str(paths["solo"])},
                    {"name": "acme-2", "path": str(paths["acme-2"]), "org": "acme"},
                ],
                "orgs": {"acme": {"sidebar_color": "Magenta"}},
            }
        ),
    )
    monkeypatch.setattr(
        "cockpit.tui.app.worktrees",
        lambda p, prefix="", repo_name="", sidebar_tag="": [],
    )
    app, _ = _make_app()
    assert [(name, color) for name, _, color, _, _ in app._gather_inventory(set())] == [
        ("acme-1", "Magenta"),
        ("acme-2", "Magenta"),
        ("solo", None),
    ]


async def test_new_box_no_worktree_repo_spawns_named_checkout(monkeypatch, tmp_path):
    # `n` on a `use_worktree: false` repo → one named workspace on the checkout:
    # `cockpit new --cwd <path> --name <name>`, no worktree. The name prefills to
    # the repo name and rides through to `--name`.
    from textual.widgets import Input

    from cockpit.tui.widgets.new_workspace_screen import NewWorkspaceScreen

    repo = tmp_path / "scratch"
    repo.mkdir()
    wt = Worktree(path=repo, branch="master")
    monkeypatch.setattr(
        "cockpit.tui.app.load_config",
        lambda: {
            "repos": [{"name": "scratch", "path": str(repo), "use_worktree": False}],
        },
    )
    monkeypatch.setattr(
        "cockpit.tui.app.worktrees",
        lambda p, prefix="", repo_name="", sidebar_tag="": [wt],
    )
    monkeypatch.setattr(
        "cockpit.tui.app.workspace_cwds", lambda *, include_self=False: {}
    )
    monkeypatch.setattr("cockpit.tui.app.workspace_names", lambda: {})
    monkeypatch.setattr("cockpit.tui.app.find_pr_payload", lambda *a, **k: None)

    launched: dict = {}
    monkeypatch.setattr(
        "subprocess.Popen",
        lambda cmd, **kw: launched.update(cmd=cmd, cwd=kw.get("cwd")) or _ExitedProc(),
    )
    app, _ = _make_app()
    async with app.run_test() as pilot:
        await pilot.pause()
        app._render_table([("scratch", "scratch", None, "none", [wt])])
        await pilot.pause()
        await pilot.press("n")
        await pilot.pause()
        assert isinstance(app.screen, NewWorkspaceScreen)
        # Name prefilled to the repo name; accept it as-is.
        assert app.screen.query_one("#nw-input", Input).value == "scratch"
        await pilot.press("enter")
        await pilot.pause(0.6)
    cmd = launched["cmd"]
    assert "--cwd" in cmd and cmd[cmd.index("--cwd") + 1] == str(repo)
    assert "--name" in cmd and cmd[cmd.index("--name") + 1] == "scratch"
    assert launched["cwd"] == str(repo)


async def test_new_box_defaults_to_cursor_header_repo(monkeypatch, tmp_path):
    # Cursor resting on a group-header row (current_path() is None there) still
    # preselects that header's repo in the modal — the Select opens on repo b.
    from textual.widgets import Select

    from cockpit.tui.widgets.new_workspace_screen import NewWorkspaceScreen
    from cockpit.tui.widgets.worktree_table import WorktreeTable

    repo_a = tmp_path / "a"
    repo_b = tmp_path / "b"
    repo_a.mkdir()
    repo_b.mkdir()
    wt_a = Worktree(path=repo_a / "wt-a", branch="khivi/feat-a")
    wt_b = Worktree(path=repo_b / "wt-b", branch="khivi/feat-b")
    monkeypatch.setattr(
        "cockpit.tui.app.load_config",
        lambda: {
            "repos": [
                {"name": "a", "path": str(repo_a)},
                {"name": "b", "path": str(repo_b)},
            ],
        },
    )
    monkeypatch.setattr("cockpit.tui.app.find_pr_payload", lambda *a, **k: None)

    app, _ = _make_app()
    async with app.run_test() as pilot:
        await pilot.pause()
        app._render_table(
            [("a", "a", None, "none", [wt_a]), ("b", "b", None, "none", [wt_b])]
        )
        await pilot.pause()
        # Rows: header-a(0), wt-a(1), header-b(2). Park the cursor on header-b.
        table = app.query_one(WorktreeTable)
        table.move_cursor(row=2)
        assert table.current_path() is None  # header row carries no workspace
        assert table.current_repo_name() == "b"
        await pilot.press("n")
        await pilot.pause()
        assert isinstance(app.screen, NewWorkspaceScreen)
        assert app.screen.query_one(Select).value == str(repo_b)


async def test_double_click_header_opens_new_modal(monkeypatch, tmp_path):
    # Double-clicking a repo group-header row opens the new-workspace modal for
    # that repo (a header has no workspace to focus, so its action is `n`).
    from textual.widgets import Select

    from cockpit.tui.widgets.new_workspace_screen import NewWorkspaceScreen
    from cockpit.tui.widgets.worktree_table import WorktreeTable

    repo_a = tmp_path / "a"
    repo_b = tmp_path / "b"
    repo_a.mkdir()
    repo_b.mkdir()
    wt_a = Worktree(path=repo_a / "wt-a", branch="khivi/feat-a")
    wt_b = Worktree(path=repo_b / "wt-b", branch="khivi/feat-b")
    monkeypatch.setattr(
        "cockpit.tui.app.load_config",
        lambda: {
            "repos": [
                {"name": "a", "path": str(repo_a)},
                {"name": "b", "path": str(repo_b)},
            ],
        },
    )
    monkeypatch.setattr("cockpit.tui.app.find_pr_payload", lambda *a, **k: None)

    app, _ = _make_app()
    async with app.run_test() as pilot:
        await pilot.pause()
        app._render_table(
            [("a", "a", None, "none", [wt_a]), ("b", "b", None, "none", [wt_b])]
        )
        await pilot.pause()
        table = app.query_one(WorktreeTable)
        table.move_cursor(row=2)  # header-b
        assert table.current_path() is None  # header carries no workspace
        table.on_click(type("Ev", (), {"chain": 2})())  # simulate double-click
        await pilot.pause()
        assert isinstance(app.screen, NewWorkspaceScreen)
        assert app.screen.query_one(Select).value == str(repo_b)


async def test_single_click_on_hidden_row_expands():
    # A disclosure triangle that needs a double-click doesn't read as one, so the
    # hidden row is the one row a *single* click acts on — from wherever the
    # cursor happens to be. Drive a REAL click through the Pilot with the cursor
    # parked on another row: `on_click` is dispatched before DataTable moves the
    # row cursor, so a cursor-only read would need a second click to see it.
    app, _ = _make_app()
    async with app.run_test() as pilot:
        await pilot.pause()
        wt = _wt("a", "khivi/feat")
        app._render_table([("alpha", "alpha", None, "none", [wt])], None, {"beta"})
        await pilot.pause()
        table = app.query_one(WorktreeTable)
        table.move_cursor(row=0)  # cursor elsewhere — do NOT pre-select the row
        # y: header at 0, group header at 1, worktree at 2, `▸ 1 repo hidden` at 3.
        await pilot.click(WorktreeTable, offset=(2, 3))
        await pilot.pause()
        assert app._show_hidden


async def test_enter_on_hidden_row_expands():
    # Enter is Focus on every other row; on the disclosure row (no path to
    # focus) it opens the section instead.
    app, _ = _make_app()
    async with app.run_test() as pilot:
        await pilot.pause()
        wt = _wt("a", "khivi/feat")
        app._render_table([("alpha", "alpha", None, "none", [wt])], None, {"beta"})
        await pilot.pause()
        table = app.query_one(WorktreeTable)
        table.focus()
        table.move_cursor(row=2)  # the `▸ 1 repo hidden` row
        await pilot.press("enter")
        await pilot.pause()
        assert app._show_hidden


async def test_arrow_keys_move_row_cursor():
    app, _ = _make_app()
    async with app.run_test() as pilot:
        await pilot.pause()
        wts = [
            _wt("a", "khivi/feat-a"),
            _wt("b", "khivi/feat-b"),
            _wt("c", "khivi/feat-c"),
        ]
        app._render_table([("repo", "repo", None, False, wts)])
        await pilot.pause()
        table = app.query_one(WorktreeTable)
        table.focus()
        await pilot.pause()
        start = table.cursor_row
        await pilot.press("down")
        await pilot.pause()
        assert table.cursor_row == start + 1


async def test_show_full_config_pushes_screen(monkeypatch, tmp_path):
    cfg = {"repos": [{"name": "a", "path": str(tmp_path)}], "use_slack": False}
    monkeypatch.setattr("cockpit.tui.app.load_config", lambda: cfg)
    app, _ = _make_app()
    async with app.run_test() as pilot:
        await pilot.pause()
        app.action_show_full_config()
        await pilot.pause()
        assert isinstance(app.screen, ConfigScreen)
        assert "use_slack" in app.screen._body


async def test_full_config_surfaces_both_themes(monkeypatch):
    # The overlay header shows the current `theme` (dark|light, pills/footer)
    # and the live `tui_theme` (this TUI) — answering "show the current theme".
    cfg = {"repos": [], "theme": "light", "tui_theme": "nord"}
    monkeypatch.setattr("cockpit.tui.app.load_config", lambda: cfg)
    app, _ = _make_app()
    async with app.run_test() as pilot:
        await pilot.pause()
        app.action_show_full_config()
        await pilot.pause()
        body = app.screen._body
        assert "theme" in body and "light" in body
        assert "tui_theme" in body and "nord" in body


async def test_applies_saved_tui_theme_on_mount(monkeypatch):
    monkeypatch.setattr(
        "cockpit.tui.app.load_config",
        lambda: {"repos": [], "tui_theme": "nord"},
    )
    app, _ = _make_app()
    async with app.run_test() as pilot:
        await pilot.pause()
        assert app.theme == "nord"


async def test_unknown_tui_theme_falls_back_without_crashing(monkeypatch):
    # An unregistered name must not raise (Textual validates App.theme); the app
    # stays on a valid theme.
    monkeypatch.setattr(
        "cockpit.tui.app.load_config",
        lambda: {"repos": [], "tui_theme": "no-such-theme"},
    )
    app, _ = _make_app()
    async with app.run_test() as pilot:
        await pilot.pause()
        assert app.theme in app.available_themes


async def test_theme_change_persists_to_config(monkeypatch):
    # A palette theme pick (modeled by setting app.theme) is written back via
    # save_tui_theme so it survives a restart — Textual itself never persists it.
    saved: list[str] = []
    monkeypatch.setattr("cockpit.tui.app.save_tui_theme", lambda n: saved.append(n))
    app, _ = _make_app()
    async with app.run_test() as pilot:
        await pilot.pause()
        app.theme = "gruvbox"
        await pilot.pause()
        assert saved == ["gruvbox"]


async def test_open_pr_opens_cached_url(monkeypatch, tmp_path):
    wt = Worktree(path=tmp_path / "wt-a", branch="khivi/feat-a")
    repo = {"name": "repo", "path": str(tmp_path)}
    opened: list[str] = []
    app, _ = _make_app()
    monkeypatch.setattr(app, "_resolve_worktree", lambda p: (repo, wt))
    monkeypatch.setattr(
        "cockpit.tui.app.find_pr_payload",
        lambda branch, name=None: {"url": "https://gh/pr/7", "number": 7},
    )
    monkeypatch.setattr(app, "open_url", lambda url: opened.append(url))
    async with app.run_test() as pilot:
        await pilot.pause()
        app._render_table([("repo", "repo", None, "none", [wt])])
        await pilot.pause()
        await pilot.press("p")
        await pilot.pause(0.6)
    assert opened == ["https://gh/pr/7"]


async def test_open_pr_no_pr_warns(monkeypatch, tmp_path):
    wt = Worktree(path=tmp_path / "wt-a", branch="khivi/feat-a")
    opened: list[str] = []
    toasts: list[str] = []
    app, _ = _make_app()
    monkeypatch.setattr(
        app, "_resolve_worktree", lambda p: ({"name": "r", "path": str(tmp_path)}, wt)
    )
    monkeypatch.setattr("cockpit.tui.app.find_pr_payload", lambda b, name=None: None)
    monkeypatch.setattr(app, "open_url", lambda url: opened.append(url))
    monkeypatch.setattr(app, "notify", lambda msg, **k: toasts.append(msg))
    async with app.run_test() as pilot:
        await pilot.pause()
        app._render_table([("repo", "repo", None, "none", [wt])])
        await pilot.pause()
        await pilot.press("p")
        await pilot.pause(0.6)
    assert opened == []
    assert any("no PR" in t for t in toasts)


async def test_show_output_and_escape_close(monkeypatch):
    # Output is palette-only — no key binding, so the action is invoked the way
    # the palette invokes it.
    app, _ = _make_app()
    async with app.run_test() as pilot:
        await pilot.pause()
        app._log_tail.append("slow-tick: every 300s")
        app.action_show_output()
        await pilot.pause()
        assert isinstance(app.screen, ConfigScreen)
        assert "slow-tick" in app.screen._body
        await pilot.press("escape")  # esc closes the overlay
        await pilot.pause()
        assert not isinstance(app.screen, ConfigScreen)


def _patch_edit_config(monkeypatch, app, cfg_path, *, editor_writes):
    """Wire `action_edit_config` to a tmp config + a fake editor + spies.

    Returns (toasts, reset_calls). The fake editor invokes `editor_writes(path)`
    so a test can simulate writing valid / invalid JSON.
    """
    monkeypatch.setattr("cockpit.tui.app.CONFIG_PATH", cfg_path)
    monkeypatch.setattr("cockpit.tui.app.ensure_state_dirs", lambda: None)
    reset_calls = {"n": 0}
    monkeypatch.setattr(
        "cockpit.tui.app.reset_config_cache",
        lambda: reset_calls.__setitem__("n", reset_calls["n"] + 1),
    )
    monkeypatch.setattr(
        subprocess, "run", lambda argv, *a, **k: editor_writes(cfg_path)
    )
    # Suspend tears down the terminal — a no-op in the headless test harness.
    monkeypatch.setattr(app, "suspend", lambda: contextlib.nullcontext())
    toasts: list[str] = []
    monkeypatch.setattr(app, "notify", lambda m, **kw: toasts.append(m))
    return toasts, reset_calls


async def test_edit_config_valid_reloads(monkeypatch, tmp_path):
    # A valid edit drops the config cache (so live-read tick paths see it) and
    # toasts the restart-to-apply hint.
    app, _ = _make_app()
    cfg = tmp_path / "config.json"
    cfg.write_text('{"repos": []}\n')
    toasts, reset_calls = _patch_edit_config(
        monkeypatch,
        app,
        cfg,
        editor_writes=lambda p: p.write_text('{"repos": [{"name": "r"}]}\n'),
    )
    async with app.run_test() as pilot:
        await pilot.pause()
        app.action_edit_config()
        await pilot.pause()
    assert reset_calls["n"] == 1
    assert any("config saved" in t for t in toasts)


async def test_edit_config_invalid_json_does_not_reload(monkeypatch, tmp_path):
    # A broken edit must NOT drop the cache — the running daemon stays on its
    # last-good in-memory config — and must surface the parse error.
    app, _ = _make_app()
    cfg = tmp_path / "config.json"
    cfg.write_text('{"repos": []}\n')
    toasts, reset_calls = _patch_edit_config(
        monkeypatch,
        app,
        cfg,
        editor_writes=lambda p: p.write_text("{ this is not json"),
    )
    async with app.run_test() as pilot:
        await pilot.pause()
        app.action_edit_config()
        await pilot.pause()
    assert reset_calls["n"] == 0
    assert any("invalid JSON" in t for t in toasts)


async def test_escape_back_is_noop_on_base_screen():
    # Escape on the main table must not crash or pop the base screen.
    app, _ = _make_app()
    async with app.run_test() as pilot:
        await pilot.pause()
        depth = len(app.screen_stack)
        await pilot.press("escape")
        await pilot.pause()
        assert len(app.screen_stack) == depth


async def test_open_ticket_linear_opens_footer_url(monkeypatch, tmp_path):
    # `t` routes through the row's provider (`tickets.provider_for`). For a Linear
    # repo, the provider reads the exact `Linear: [ID](url)` footer link out of
    # the PR body (no hand-constructed URL).
    wt = Worktree(path=tmp_path / "wt-a", branch="khivi/feat-a")
    repo = {"name": "repo", "path": str(tmp_path), "tickets": {"provider": "linear"}}
    opened: list[str] = []
    app, _ = _make_app()
    monkeypatch.setattr(app, "_resolve_worktree", lambda p: (repo, wt))
    monkeypatch.setattr(
        "cockpit.tui.app.find_pr_payload",
        lambda b, name=None: {"number": 7, "ticket": {"tickets": [{"id": "PE-9"}]}},
    )
    monkeypatch.setattr(
        "cockpit.lib.tickets.pr_body",
        lambda cwd, num: "Linear: [PE-9](https://linear.app/x/issue/PE-9)",
    )
    monkeypatch.setattr(app, "open_url", lambda url: opened.append(url))
    async with app.run_test() as pilot:
        await pilot.pause()
        app._render_table([("repo", "repo", None, "linear", [wt])])
        await pilot.pause()
        await pilot.press("t")
        await pilot.pause(0.6)
    assert opened == ["https://linear.app/x/issue/PE-9"]


async def test_open_ticket_prefers_the_cached_url_over_a_gh_call(monkeypatch, tmp_path):
    # The daemon already resolved the ticket's URL into the cached block
    # (`cycle._stamp_ticket_urls`), and it is the exact string the Ticket cell's
    # hyperlink carries — so `t` reads it rather than re-deriving. Two things
    # ride on that: the key and the click can't disagree, and a Linear/Jira/
    # Trello press stops shelling out to `gh pr body`.
    wt = Worktree(path=tmp_path / "wt-a", branch="khivi/feat-a")
    repo = {"name": "repo", "path": str(tmp_path), "tickets": {"provider": "linear"}}
    opened: list[str] = []
    app, _ = _make_app()
    monkeypatch.setattr(app, "_resolve_worktree", lambda p: (repo, wt))
    monkeypatch.setattr(
        "cockpit.tui.app.find_pr_payload",
        lambda b, name=None: {
            "number": 7,
            "ticket": {
                "tickets": [{"id": "PE-9", "url": "https://linear.app/x/issue/PE-9"}]
            },
        },
    )
    body = MagicMock()
    monkeypatch.setattr("cockpit.lib.tickets.pr_body", body)
    monkeypatch.setattr(app, "open_url", lambda url: opened.append(url))
    async with app.run_test() as pilot:
        await pilot.pause()
        app._render_table([("repo", "repo", None, "linear", [wt])])
        await pilot.pause()
        await pilot.press("t")
        await pilot.pause(0.6)
    assert opened == ["https://linear.app/x/issue/PE-9"]
    body.assert_not_called()


async def test_open_ticket_github_opens_issue_url(monkeypatch, tmp_path):
    # For a GitHub-issue repo the provider builds the URL deterministically from
    # the delivered ref + the PR's repo nwo (parsed from the cached PR URL) — no
    # PR-body fetch.
    wt = Worktree(path=tmp_path / "wt-a", branch="khivi/feat-a")
    repo = {"name": "repo", "path": str(tmp_path), "tickets": {"provider": "github"}}
    opened: list[str] = []
    app, _ = _make_app()
    monkeypatch.setattr(app, "_resolve_worktree", lambda p: (repo, wt))
    monkeypatch.setattr(
        "cockpit.tui.app.find_pr_payload",
        lambda b, name=None: {
            "number": 7,
            "url": "https://github.com/ai-needl/repo/pull/7",
            "ticket": {"tickets": [{"id": "#42"}]},
        },
    )
    monkeypatch.setattr(app, "open_url", lambda url: opened.append(url))
    async with app.run_test() as pilot:
        await pilot.pause()
        app._render_table([("repo", "repo", None, "linear", [wt])])
        await pilot.pause()
        await pilot.press("t")
        await pilot.pause(0.6)
    assert opened == ["https://github.com/ai-needl/repo/issues/42"]


async def test_open_ticket_no_ticket_warns(monkeypatch, tmp_path):
    wt = Worktree(path=tmp_path / "wt-a", branch="khivi/feat-a")
    repo = {"name": "r", "path": str(tmp_path), "tickets": {"provider": "github"}}
    opened: list[str] = []
    toasts: list[str] = []
    app, _ = _make_app()
    monkeypatch.setattr(app, "_resolve_worktree", lambda p: (repo, wt))
    monkeypatch.setattr(
        "cockpit.tui.app.find_pr_payload", lambda b, name=None: {"number": 7}
    )
    monkeypatch.setattr(app, "open_url", lambda url: opened.append(url))
    monkeypatch.setattr(app, "notify", lambda msg, **k: toasts.append(msg))
    async with app.run_test() as pilot:
        await pilot.pause()
        app._render_table([("repo", "repo", None, "linear", [wt])])
        await pilot.pause()
        await pilot.press("t")
        await pilot.pause(0.6)
    assert opened == []
    assert any("no ticket" in t for t in toasts)


async def test_footer_groups_row_keys_left_global_right():
    from cockpit.tui.widgets.footer_bar import FooterBar

    app, _ = _make_app()
    async with app.run_test() as pilot:
        await pilot.pause()
        footer = app.query_one(FooterBar)
        assert "Focus" in footer.row_text and "Close" in footer.row_text
        assert "New" in footer.global_text and "Quit" in footer.global_text
        assert "Focus" not in footer.global_text and "Quit" not in footer.row_text


async def test_footer_merges_close_and_force_into_one_segment():
    # `c` (close) and `C` (force) share a single `c/C Close` slot — both letters
    # stay independently clickable, and there is no standalone "Force" label.
    from cockpit.tui.widgets.footer_bar import FooterBar

    app, _ = _make_app()
    async with app.run_test() as pilot:
        await pilot.pause()
        rt = app.query_one(FooterBar).row_text
        assert rt.count("Close") == 1  # one combined slot, not two
        assert "app.close_row" in rt and "app.force_close_row" in rt  # both clickable
        # The two click links sit adjacent, joined by `/` → renders as `c/C Close`.
        assert "[/]/[@click=app.force_close_row]" in rt
        assert "Force" not in rt  # folded in, no separate label


async def test_footer_global_group_orders_hide_new_first():
    # The global group renders Hide, New, Sync in that order regardless of
    # BINDINGS order (FooterBar.GLOBAL_ORDER), with Quit trailing. The menu is not here
    # at all — it lives in the header (see test_header_advertises_the_menu).
    from cockpit.tui.widgets.footer_bar import FooterBar

    app, _ = _make_app()
    async with app.run_test() as pilot:
        await pilot.pause()
        gt = app.query_one(FooterBar).global_text
        assert gt.index("Hide") < gt.index("New") < gt.index("Sync")
        assert gt.index("Sync") < gt.index("Quit")


@pytest.mark.covers("brief.footer~1")
async def test_footer_advertises_day_in_place_of_failed_spawns():
    from cockpit.tui.widgets.footer_bar import FooterBar

    app, _ = _make_app()
    async with app.run_test() as pilot:
        await pilot.pause()
        gt = app.query_one(FooterBar).global_text
        assert "app.brief" in gt and "Day" in gt
        assert "app.spawn_failures" not in gt
        keys = {b[0]: b[1] for b in CockpitApp.BINDINGS if isinstance(b, tuple)}
        assert keys["d"] == "brief" and keys["F"] == "spawn_failures"
        assert "b" not in keys


async def test_footer_advertises_sync_but_not_output():
    # `s` is a global key; output stays behind the `^P` palette.
    from cockpit.tui.widgets.footer_bar import FooterBar

    app, _ = _make_app()
    async with app.run_test() as pilot:
        await pilot.pause()
        fb = app.query_one(FooterBar)
        assert "Sync" in fb.global_text and "Output" not in fb.global_text
        actions = {b[1] for b in CockpitApp.BINDINGS if isinstance(b, tuple)}
        assert "sync" in actions and "show_output" not in actions


async def test_footer_labels_are_one_word():
    # Verbose binding descriptions collapse to a single curated word; unknown
    # actions fall back to the description's first word.
    from cockpit.tui.widgets.footer_bar import FooterBar

    fb = FooterBar([], backend="cmux")
    assert fb._label("open_pr", "Open PR") == "PR"
    assert fb._label("force_close_row", "Force close") == "Force"
    assert fb._label("whatever", "Multi word thing") == "Multi"


async def test_footer_hides_ticket_when_not_configured():
    from cockpit.tui.widgets.footer_bar import FooterBar

    # _isolate patches load_config → repos with no ticket provider.
    app, _ = _make_app()
    async with app.run_test() as pilot:
        await pilot.pause()
        assert "Ticket" not in app.query_one(FooterBar).row_text


async def test_footer_shows_ticket_when_configured(monkeypatch):
    from cockpit.tui.widgets.footer_bar import FooterBar

    # The ticket key is enabled for any provider (linear or github) — the
    # compose-time global gate (`show_tickets`) opens, so `t` is no longer
    # globally skipped. (Whether it renders for a *given* row is the separate
    # per-row capability gate, covered by
    # test_footer_gates_row_keys_on_capabilities — asserted here with caps unset
    # to isolate the global gate from the background tick.)
    monkeypatch.setattr(
        "cockpit.tui.app.load_config",
        lambda: {
            "repos": [
                {
                    "name": "r",
                    "path": "/tmp",
                    "tickets": {"provider": "linear", "keys": ["PE"]},
                }
            ]
        },
    )
    app, _ = _make_app()
    async with app.run_test() as pilot:
        await pilot.pause()
        footer = app.query_one(FooterBar)
        assert footer._show_tickets is True
        footer._row_caps = None
        assert not footer._skip("open_ticket")


async def test_footer_gates_row_keys_on_capabilities():
    # Per-row gating: with row caps known, `p`/`m` show only with a PR and `l`
    # only with a ticket. Driven directly via set_row_state (the app pushes these
    # from the highlighted row's `current_capabilities`).
    from cockpit.tui.widgets.footer_bar import FooterBar

    fb = FooterBar(CockpitApp.BINDINGS, show_tickets=True, backend="cmux")
    fb._row_caps = frozenset()
    assert fb._skip("open_pr") and fb._skip("open_ticket") and fb._skip("mute_row")
    fb._row_caps = frozenset({"pr"})
    assert not fb._skip("open_pr") and not fb._skip("mute_row")
    assert fb._skip("open_ticket")
    fb._row_caps = frozenset({"pr", "ticket"})
    assert not fb._skip("open_ticket")


async def test_footer_hides_all_row_keys_on_group_header():
    # A repo group-header row hands the footer the HEADER_CAP sentinel; every
    # row-targeted key hides, global keys stay.
    from cockpit.tui.widgets.footer_bar import FooterBar
    from cockpit.tui.widgets.worktree_table import HEADER_CAP

    fb = FooterBar(CockpitApp.BINDINGS, show_tickets=True, backend="cmux")
    fb._row_caps = frozenset({HEADER_CAP})
    # …except the header-ok ones: `a` addresses the whole repo there, which is
    # exactly the row where it must stay visible (the `h` pattern).
    assert all(
        fb._skip(a) for a in FooterBar.ROW_ACTIONS - FooterBar.HEADER_ROW_ACTIONS
    )
    assert not fb._skip("ask_row")
    assert fb._label("ask_row", "Ask") == "Ask repo"
    assert not fb._skip("quit")


async def test_footer_hide_key_shows_only_on_repo_rows():
    # `h` parks a whole repo, so its hint rides the rows that read as a repo —
    # the group header, the `▸ N repos hidden` disclosure row, a revealed parked repo
    # (all HEADER_CAP) — and hides on a worktree row, where "Hide" would read as
    # "hide this row". Caps unknown (empty table) → full legend, so it shows.
    from cockpit.tui.widgets.footer_bar import FooterBar
    from cockpit.tui.widgets.worktree_table import (
        HEADER_CAP,
        HIDDEN_CAP,
        PARKED_CAP,
    )

    fb = FooterBar(CockpitApp.BINDINGS, show_tickets=True, backend="cmux")
    for caps in (
        frozenset({HEADER_CAP}),
        frozenset({HEADER_CAP, HIDDEN_CAP}),
        frozenset({HEADER_CAP, PARKED_CAP}),
    ):
        fb._row_caps = caps
        assert not fb._skip("hide_repo")
    fb._row_caps = frozenset({"pr", "workspace"})
    assert fb._skip("hide_repo")
    fb._row_caps = None
    assert not fb._skip("hide_repo")


async def test_footer_mute_label_flips_to_unmute_when_muted():
    from cockpit.tui.widgets.footer_bar import FooterBar

    fb = FooterBar(CockpitApp.BINDINGS, show_tickets=True, backend="cmux")
    fb._row_caps = frozenset({"pr"})
    assert fb._label("mute_row", "Mute") == "Mute"
    fb._row_caps = frozenset({"pr", "muted"})
    assert fb._label("mute_row", "Mute") == "Unmute"


async def test_footer_cmux_shows_focus_gates_nudge_on_workspace():
    # cmux: `f`/Focus is the single "focus, spawning if missing" verb, so it
    # shows on any row regardless of workspace presence. `N`/Nudge reaches an
    # *existing* workspace, so it's gated on the `workspace` cap.
    from cockpit.tui.widgets.footer_bar import FooterBar

    fb = FooterBar(CockpitApp.BINDINGS, show_tickets=True, backend="cmux")
    fb._row_caps = frozenset({"workspace"})
    assert not fb._skip("focus_row")
    fb._row_caps = frozenset()
    assert not fb._skip("focus_row")  # `f` still shown — it spawns


async def test_footer_limux_shows_focus_hides_nudge():
    # limux can spawn (so `f` shows — it spawns then the user switches via limux)
    # but has no nudge verb, so `N`/Nudge always hides.
    from cockpit.tui.widgets.footer_bar import FooterBar

    fb = FooterBar(CockpitApp.BINDINGS, show_tickets=True, backend="limux")
    for caps in (frozenset(), frozenset({"workspace"})):
        fb._row_caps = caps
        assert not fb._skip("focus_row")


async def test_footer_on_no_backend_hides_all_backend_keys():
    # tool=none: every workspace-backend verb is dead (no backend to spawn into
    # or reach), so neither renders regardless of workspace presence.
    from cockpit.tui.widgets.footer_bar import FooterBar

    fb = FooterBar(CockpitApp.BINDINGS, show_tickets=True, backend="none")
    for caps in (frozenset(), frozenset({"workspace"})):
        fb._row_caps = caps
        assert fb._skip("focus_row")


async def test_footer_hides_close_on_workspaceless_primary_checkout():
    # A primary checkout (a `use_worktree: false` `master`) can only be closed workspace-only;
    # with no workspace there's nothing to close, so `c`/`C` hide. A feature row
    # (no `primary` cap) keeps `c` regardless — it also removes the worktree.
    from cockpit.tui.widgets.footer_bar import FooterBar

    fb = FooterBar(CockpitApp.BINDINGS, show_tickets=True, backend="cmux")
    fb._row_caps = frozenset({"primary"})
    assert fb._skip("close_row") and fb._skip("force_close_row")
    fb._row_caps = frozenset({"primary", "workspace"})
    assert not fb._skip("close_row") and not fb._skip("force_close_row")
    fb._row_caps = frozenset()  # feature row, no workspace
    assert not fb._skip("close_row") and not fb._skip("force_close_row")


async def test_footer_snooze_label_flips_to_wake_when_snoozed():
    from cockpit.tui.widgets.footer_bar import FooterBar

    fb = FooterBar(CockpitApp.BINDINGS, show_tickets=True, backend="cmux")
    fb._row_caps = frozenset({"pr"})
    assert fb._label("snooze_row", "Snooze") == "Snooze"
    fb._row_caps = frozenset({"pr", "snoozed"})
    assert fb._label("snooze_row", "Snooze") == "Wake"


async def test_footer_hides_snooze_on_a_row_without_a_pr():
    from cockpit.tui.widgets.footer_bar import FooterBar

    fb = FooterBar(CockpitApp.BINDINGS, show_tickets=True, backend="cmux")
    fb._row_caps = frozenset({"workspace"})
    assert fb._skip("snooze_row")
    fb._row_caps = frozenset({"workspace", "pr"})
    assert not fb._skip("snooze_row")


async def test_snooze_reads_the_wake_payload_under_the_nwo_key(monkeypatch, tmp_path):
    # `z` builds `wake_on` from the cached PR payload, which the daemon writes
    # under the git *nwo* name — not the config `name` label. Keying by the label
    # ("Envesya" vs repo "beta") found no file, so the snooze was written with the
    # empty-payload signature "0|" and the very next slow tick woke it again.
    from cockpit.lib.nudges import NudgePref

    app, _ = _make_app()
    repo_path = tmp_path / "beta"
    repo_path.mkdir()
    repo = {"name": "Envesya", "path": str(repo_path)}
    wt = Worktree(path=repo_path / "fnox", branch="khivi/fnox")
    seen: list[str] = []
    saved: dict[str, NudgePref] = {}

    def fake_find(branch, repo_name=None):
        seen.append(repo_name)
        # Only the nwo-keyed lookup resolves, exactly like the real cache glob.
        return {"total": 3, "review": "APPROVED"} if repo_name == "acme/beta" else None

    monkeypatch.setattr("cockpit.tui.app.find_pr_payload", fake_find)
    monkeypatch.setattr(
        "cockpit.tui.app.save_pref", lambda key, pref: saved.__setitem__(key, pref)
    )
    monkeypatch.setattr(
        app,
        "_resolve_row_pref",
        lambda p, verb: (repo, wt, 269, "beta__269", NudgePref()),
    )
    monkeypatch.setattr(app, "_notify", lambda *a, **k: None)
    monkeypatch.setattr(app, "call_from_thread", lambda fn, *a, **k: None)

    # `@work` wraps the method; call the undecorated body so the assertions run
    # synchronously instead of racing a worker thread.
    CockpitApp._toggle_snooze.__wrapped__(app, str(wt.path))  # type: ignore[attr-defined]

    assert seen == ["acme/beta"]  # nwo, not the "Envesya" label
    assert saved["beta__269"].snoozed
    assert saved["beta__269"].wake_on == "3|APPROVED"  # not the empty-payload "0|"


def _stacked_snooze_app(monkeypatch, tmp_path):
    # An app whose `z` seam is stubbed down to two rows of one stacked chain,
    # returning the prefs it saved.
    from cockpit.lib.nudges import NudgePref

    app, _ = _make_app()
    repo_path = tmp_path / "beta"
    repo_path.mkdir()
    repo = {"name": "beta", "path": str(repo_path)}
    tip = Worktree(path=repo_path / "tip", branch="khivi/tip")
    root = Worktree(path=repo_path / "root", branch="khivi/root")
    prefs = {"beta__2": NudgePref(), "beta__1": NudgePref()}
    rows = {
        str(tip.path): (repo, tip, 2, "beta__2", prefs["beta__2"]),
        str(root.path): (repo, root, 1, "beta__1", prefs["beta__1"]),
    }
    saved: list[str] = []
    monkeypatch.setattr(
        "cockpit.tui.app.find_pr_payload",
        lambda *a, **k: {"total": 0, "review": "REVIEW_REQUIRED"},
    )
    monkeypatch.setattr(
        "cockpit.tui.app.save_pref", lambda key, pref: saved.append(key)
    )
    monkeypatch.setattr("cockpit.tui.app.restamp_pref", lambda *a, **k: None)
    monkeypatch.setattr(
        app, "_resolve_row_pref", lambda p, verb, quiet=False: rows.get(p)
    )
    monkeypatch.setattr(app, "_notify", lambda *a, **k: None)
    monkeypatch.setattr(app, "_publish_inventory", lambda: None)
    monkeypatch.setattr(app, "call_from_thread", lambda fn, *a, **k: None)
    return app, tip, root, prefs, saved


@pytest.mark.covers("nudge.chain-snooze~1")
async def test_snooze_takes_the_whole_stack(monkeypatch, tmp_path):
    # Pressed on a member *below* the tip, which used to be a total no-op on
    # screen: the fold bands a chain by its tip, and a snoozed row paints no
    # glyph, so the keypress left no trace at all.
    app, tip, root, prefs, saved = _stacked_snooze_app(monkeypatch, tmp_path)

    CockpitApp._toggle_snooze.__wrapped__(  # type: ignore[attr-defined]
        app, str(root.path), [str(tip.path), str(root.path)]
    )

    assert prefs["beta__1"].snoozed and prefs["beta__2"].snoozed
    # The wake snapshot is written for every member, not just the pressed row —
    # an empty one would have the next slow tick wake what `z` just set.
    assert prefs["beta__2"].wake_on == "0|REVIEW_REQUIRED"
    assert sorted(saved) == ["beta__1", "beta__2"]


@pytest.mark.covers("nudge.chain-snooze~1")
async def test_snooze_reads_chain_membership_off_the_table(monkeypatch):
    """Membership is the *render's* own record, read on the main thread and
    handed to the worker. `test_snooze_takes_the_whole_stack` passes the member
    list in, so it would still pass if `action_snooze_row` re-derived the chain
    itself — and a chain re-derived off the worker thread races the render,
    while one derived from the PRs rather than the rows lets the keypress and
    the fold disagree about who is in it."""
    app, _ = _make_app()
    handed: list = []
    monkeypatch.setattr(
        CockpitApp, "_toggle_snooze", lambda self, p, paths: handed.append((p, paths))
    )
    async with app.run_test() as pilot:
        await pilot.pause()
        table = app.query_one(WorktreeTable)
        monkeypatch.setattr(table, "current_capabilities", lambda: frozenset())
        monkeypatch.setattr(table, "current_path", lambda: "/w/root")
        monkeypatch.setattr(table, "chain_paths", lambda p: [f"chain-of:{p}"])

        app.action_snooze_row()

    # The list is `chain_paths`' return verbatim, so it cannot have come from
    # anywhere else; `action_snooze_row` is a plain method, so the read provably
    # happens before the (patched-out) worker is reached.
    assert handed == [("/w/root", ["chain-of:/w/root"])]


async def test_waking_takes_the_whole_stack_too(monkeypatch, tmp_path):
    # The direction is the *pressed* row's, applied to the chain — so a chain
    # left half-snoozed by `cockpit nudge` converges instead of staying split.
    app, tip, root, prefs, _saved = _stacked_snooze_app(monkeypatch, tmp_path)
    prefs["beta__2"].snoozed = True  # the pressed row
    prefs["beta__2"].wake_on = "0|"

    CockpitApp._toggle_snooze.__wrapped__(  # type: ignore[attr-defined]
        app, str(tip.path), [str(tip.path), str(root.path)]
    )

    assert not prefs["beta__2"].snoozed
    assert prefs["beta__2"].wake_on == ""
    assert not prefs["beta__1"].snoozed


async def test_snooze_kicks_full_cycle_so_the_sidebar_fold_lands(monkeypatch, tmp_path):
    # `z` is the one row key that changes sidebar *fold* membership, and
    # `cycle_all` builds `folds` only when `only_repo is None`. A repo-scoped
    # kick therefore skipped `_reconcile_review_groups` entirely and the
    # `<repo> snoozed (N)` fold waited for the next periodic full cycle.
    from cockpit.lib.nudges import NudgePref

    app, _ = _make_app()
    repo_path = tmp_path / "beta"
    repo_path.mkdir()
    repo = {"name": "beta", "path": str(repo_path)}
    wt = Worktree(path=repo_path / "fnox", branch="khivi/fnox")
    kicks: list[tuple] = []

    monkeypatch.setattr("cockpit.tui.app.find_pr_payload", lambda *a, **k: {})
    monkeypatch.setattr("cockpit.tui.app.save_pref", lambda key, pref: None)
    monkeypatch.setattr(
        app,
        "_resolve_row_pref",
        lambda p, verb: (repo, wt, 269, "beta__269", NudgePref()),
    )
    monkeypatch.setattr(app, "_notify", lambda *a, **k: None)
    monkeypatch.setattr(
        app, "call_from_thread", lambda fn, *a, **k: kicks.append((fn, a))
    )

    CockpitApp._toggle_snooze.__wrapped__(app, str(wt.path))  # type: ignore[attr-defined]

    # The cursor-follow rides the same `call_from_thread` seam; the kick is the
    # one that matters here, and it carries no `only_repo` — full cycle.
    assert kicks[-1] == (app._kick_slow, ())
    assert [fn for fn, _ in kicks] == [app._follow_snoozed_row, app._kick_slow]


async def test_mute_still_kicks_repo_scoped(monkeypatch, tmp_path):
    # The counterpart to the snooze test above: `m` changes no fold membership
    # (a mute is deliberately not a sidebar band), so it stays scoped and must
    # not start paying a `gh` round-trip per repo.
    from cockpit.lib.nudges import NudgePref

    app, _ = _make_app()
    repo_path = tmp_path / "beta"
    repo_path.mkdir()
    repo = {"name": "beta", "path": str(repo_path)}
    wt = Worktree(path=repo_path / "fnox", branch="khivi/fnox")
    kicks: list[tuple] = []

    monkeypatch.setattr("cockpit.tui.app.save_pref", lambda key, pref: None)
    monkeypatch.setattr(
        app,
        "_resolve_row_pref",
        lambda p, verb: (repo, wt, 269, "beta__269", NudgePref()),
    )
    monkeypatch.setattr(app, "_notify", lambda *a, **k: None)
    monkeypatch.setattr(
        app, "call_from_thread", lambda fn, *a, **k: kicks.append((fn, a))
    )

    CockpitApp._toggle_mute.__wrapped__(app, str(wt.path))  # type: ignore[attr-defined]

    assert kicks == [(app._kick_slow, (str(repo_path),))]


@pytest.mark.covers("events.doorbell~1")
async def test_workspace_event_kicks_the_fast_tick():
    # The `cmux events` doorbell: a workspace created/closed out from under us
    # republishes now instead of at the next 30s fast tick. It must never feed
    # the slow tick — an event is a trigger only, never a decision.
    app, calls = _make_app()
    async with app.run_test() as pilot:
        await pilot.pause(0.8)
        before_fast = calls["fast"]
        before_slow = calls["slow"]
        app._on_workspace_event()
        await pilot.pause(0.5)
        assert calls["fast"] == before_fast + 1
        assert calls["slow"] == before_slow


async def test_event_during_a_running_fast_tick_is_not_lost():
    # The running tick may have read workspace state *before* the event, so the
    # doorbell owes one more kick once it lands — otherwise a close that races a
    # tick sits stale until the interval.
    started, release = threading.Event(), threading.Event()
    runs: list[int] = []

    def fast() -> None:
        runs.append(1)
        started.set()
        release.wait(5)

    app = CockpitApp(
        slow_tick=lambda on_repo_done=None, only_repo=None, on_progress=None: None,
        fast_tick=fast,
        slow_secs=300,
        fast_secs=30,
    )
    app._publish_inventory = lambda: None  # type: ignore[method-assign]
    async with app.run_test() as pilot:
        await pilot.pause(0.8)
        assert started.wait(5), "first fast tick never started"
        app._on_workspace_event()
        assert app._events_pending  # coalesced, not dropped
        release.set()
        for _ in range(20):
            await pilot.pause(0.1)
            if len(runs) >= 2:
                break
        assert len(runs) >= 2
        assert not app._events_pending


# ── the sidebar X → close ───────────────────────────────────────────────────


async def test_sidebar_x_closes_the_worktree(monkeypatch):
    """Clicking cmux's X is the one close gesture available outside the TUI, so
    it routes to exactly the `c` path — same resolution, same blockers gate."""
    closed: list[tuple[str, dict]] = []
    monkeypatch.setattr("cockpit.tui.app.was_self_closed", lambda _wsid: False)
    app, _ = _make_app()
    app._close_worktree = lambda p, **kw: closed.append((p, kw))
    async with app.run_test() as pilot:
        await pilot.pause()
        app._on_workspace_closed("UUID-9", "/tmp/repo/feat")
        await pilot.pause()

    assert closed == [("/tmp/repo/feat", {"quiet": True})]


@pytest.mark.covers("events.sidebar-x~1")
async def test_sidebar_x_never_forces(monkeypatch):
    """`C`'s open-PR override is a deliberate second keystroke. The X is one
    click with no modifier, so it must land on the refusing gate, not force."""
    closed: list[tuple[str, dict]] = []
    monkeypatch.setattr("cockpit.tui.app.was_self_closed", lambda _wsid: False)
    app, _ = _make_app()
    app._close_worktree = lambda p, **kw: closed.append((p, kw))
    async with app.run_test() as pilot:
        await pilot.pause()
        app._on_workspace_closed("UUID-9", "/tmp/repo/feat")
        await pilot.pause()

    assert closed[0][1].get("force", False) is False


async def test_cockpit_own_close_never_tears_anything_down(monkeypatch):
    """The load-bearing filter. `h`/park closes workspaces and is documented as
    workspace-only — without this, parking a repo tears down every worktree in
    it. Same for a fold-anchor dissolve, the dead-cwd sweep, and teardown's own
    trailing close."""
    closed: list[str] = []
    monkeypatch.setattr("cockpit.tui.app.was_self_closed", lambda _wsid: True)
    app, _ = _make_app()
    app._close_worktree = lambda p, **kw: closed.append(p)
    async with app.run_test() as pilot:
        await pilot.pause()
        app._on_workspace_closed("UUID-9", "/tmp/repo/feat")
        await pilot.pause()

    assert closed == []


async def test_an_unregistered_workspace_close_is_silent(monkeypatch):
    """A hand-made session or a trailing-fold anchor rooted at $HOME resolves to
    no worktree. That is the common case for this handler, so it must be a
    no-op, not an error toast on every close."""
    notes: list[tuple] = []
    app, _ = _make_app()
    app._notify = lambda msg, severity="information": notes.append((msg, severity))
    async with app.run_test() as pilot:
        await pilot.pause()
        # `quiet=True` is the sidebar-X contract; `_resolve_worktree` finds
        # nothing because the injected config has no repos.
        app._close_worktree("/nowhere/at/all", quiet=True)
        await pilot.pause(0.5)

    assert notes == []


async def test_the_c_key_still_reports_an_unresolvable_path():
    """`quiet` must not leak into the keypress path — pressing `c` on a row
    whose worktree vanished has to say so."""
    notes: list[tuple] = []
    app, _ = _make_app()
    app._notify = lambda msg, severity="information": notes.append((msg, severity))
    async with app.run_test() as pilot:
        await pilot.pause()
        app._close_worktree("/nowhere/at/all")
        await pilot.pause(0.5)

    assert notes and notes[0][1] == "error"


async def test_table_hides_cost_column_when_nothing_reports_cost(monkeypatch):
    """The `$` column is gated on the data, not on config: a machine whose
    Claude Code writes no spend must not grow a permanently blank column."""
    from cockpit.tui.widgets.worktree_table import WorktreeTable

    monkeypatch.setattr("cockpit.tui.app.cost_reporting_available", lambda: False)
    app, _ = _make_app()
    async with app.run_test() as pilot:
        await pilot.pause()
        table = app.query_one(WorktreeTable)
        assert table._show_cost is False
        assert "$" not in [str(c.label) for c in table.columns.values()]


async def test_table_shows_cost_column_when_spend_is_reported(monkeypatch):
    from cockpit.tui.widgets.worktree_table import WorktreeTable

    monkeypatch.setattr("cockpit.tui.app.cost_reporting_available", lambda: True)
    app, _ = _make_app()
    async with app.run_test() as pilot:
        await pilot.pause()
        table = app.query_one(WorktreeTable)
        assert table._show_cost is True
        assert [str(c.label) for c in table.columns.values()][-1] == "$"


# ── `a` ask ──────────────────────────────────────────────────────────────────


@pytest.mark.covers("broadcast.marker~2")
async def test_ask_key_sends_typed_text_through_the_idle_gate(monkeypatch, tmp_path):
    """`a` routes the typed line through `nudge_if_idle` — the same gated send
    the automatic nudge uses — so a busy or permission-pending session
    refuses it."""
    wt = _seed_one_worktree(monkeypatch, tmp_path)
    monkeypatch.setattr("cockpit.tui.app.is_cmux", lambda: True)
    calls: list[tuple[str, str]] = []

    def _fake_nudge(ref, msg, **k):
        calls.append((ref, msg))
        return True

    monkeypatch.setattr("cockpit.tui.app.nudge_if_idle", _fake_nudge)
    toasts: list[str] = []
    app, _ = _make_app()
    monkeypatch.setattr(app, "notify", lambda msg, **k: toasts.append(msg))
    async with app.run_test() as pilot:
        await pilot.pause()
        app._render_table([("repo", "repo", None, "none", [wt])])
        await pilot.pause()
        await pilot.press("a")
        await pilot.pause()
        app.screen.query_one(Input).value = "rebase onto main"
        await pilot.press("enter")
        await pilot.pause(0.6)
    assert calls == [("ws1", "rebase onto main")]
    assert any("queued for" in t for t in toasts)


async def test_ask_key_cancelled_sends_nothing(monkeypatch, tmp_path):
    wt = _seed_one_worktree(monkeypatch, tmp_path)
    monkeypatch.setattr("cockpit.tui.app.is_cmux", lambda: True)
    calls: list = []
    monkeypatch.setattr("cockpit.tui.app.nudge_if_idle", _recorder(calls))
    app, _ = _make_app()
    async with app.run_test() as pilot:
        await pilot.pause()
        app._render_table([("repo", "repo", None, "none", [wt])])
        await pilot.pause()
        await pilot.press("a")
        await pilot.pause()
        await pilot.press("escape")  # dismissed with None
        await pilot.pause(0.6)
    assert calls == []


async def test_ask_key_reports_skip_when_not_idle(monkeypatch, tmp_path):
    """A refusal that won't end on its own names the gate's reason and keeps
    the draft — `parked` is the user's marker, so it is never queued."""
    wt = _seed_one_worktree(monkeypatch, tmp_path)
    monkeypatch.setattr("cockpit.tui.app.is_cmux", lambda: True)

    def _refuse(ref, msg, **k):
        k["skips"][ref] = "parked"
        return False

    monkeypatch.setattr("cockpit.tui.app.nudge_if_idle", _refuse)
    queued = _record_queue(monkeypatch)
    toasts: list[str] = []
    app, _ = _make_app()
    monkeypatch.setattr(app, "notify", lambda msg, **k: toasts.append(msg))
    async with app.run_test() as pilot:
        await pilot.pause()
        app._render_table([("repo", "repo", None, "none", [wt])])
        await pilot.pause()
        await pilot.press("a")
        await pilot.pause()
        app.screen.query_one(Input).value = "hello"
        await pilot.press("enter")
        await pilot.pause(0.6)
    assert any("skipped" in t and "parked" in t for t in toasts)
    assert app._ask_drafts[str(wt.path)] == "hello"
    assert queued == []


def _record_queue(monkeypatch) -> list[tuple]:
    queued: list[tuple] = []

    def fake_queue(ref, text, *, tag, ttl, wait_idle):
        queued.append((ref, text, tag, ttl, wait_idle))
        return True

    monkeypatch.setattr("cockpit.tui.app.queue_delivery", fake_queue)
    return queued


@pytest.mark.covers("ask-queue.queue~2")
@pytest.mark.parametrize("reason", ["mid-turn", "not at rest (Needs input)"])
async def test_ask_key_queues_a_line_refused_by_a_busy_session(
    monkeypatch, tmp_path, reason
):
    """A busy session's refusal ends on its own, so the line is queued for the
    fast tick rather than left for a second `a`. The toast still carries the
    gate's reason: `Needs input` may be a permission waiting on you."""
    wt = _seed_one_worktree(monkeypatch, tmp_path)
    monkeypatch.setattr("cockpit.tui.app.is_cmux", lambda: True)

    def _refuse(ref, msg, **k):
        k["skips"][ref] = reason
        return False

    monkeypatch.setattr("cockpit.tui.app.nudge_if_idle", _refuse)
    queued = _record_queue(monkeypatch)
    toasts: list[str] = []
    app, _ = _make_app()
    monkeypatch.setattr(app, "notify", lambda msg, **k: toasts.append(msg))
    async with app.run_test() as pilot:
        await pilot.pause()
        app._render_table([("repo", "repo", None, "none", [wt])])
        await pilot.pause()
        await pilot.press("a")
        await pilot.pause()
        app.screen.query_one(Input).value = "hello"
        await pilot.press("enter")
        await pilot.pause(0.6)
    assert any("queued" in t and reason in t for t in toasts)
    assert str(wt.path) not in app._ask_drafts
    assert queued == [("ws1", "hello", "ask-queued", ASK_TTL, True)]


@pytest.mark.covers("deliver.no-mod-ask~1")
async def test_ask_key_keeps_the_draft_when_the_mod_is_not_installed(
    monkeypatch, tmp_path
):
    wt = _seed_one_worktree(monkeypatch, tmp_path)
    monkeypatch.setattr("cockpit.tui.app.is_cmux", lambda: True)

    def _refuse(ref, msg, **k):
        k["skips"][ref] = "mid-turn"
        return False

    monkeypatch.setattr("cockpit.tui.app.nudge_if_idle", _refuse)
    monkeypatch.setattr("cockpit.lib.cmux._mod_queue", lambda: False)
    monkeypatch.setattr("cockpit.lib.cmux.workspace_uuid", lambda ref: "uuid-1")
    toasts: list[str] = []
    app, _ = _make_app()
    monkeypatch.setattr(app, "notify", lambda msg, **k: toasts.append(msg))
    async with app.run_test() as pilot:
        await pilot.pause()
        app._render_table([("repo", "repo", None, "none", [wt])])
        await pilot.pause()
        await pilot.press("a")
        await pilot.pause()
        app.screen.query_one(Input).value = "hello"
        await pilot.press("enter")
        await pilot.pause(0.6)
    assert any("skipped" in t for t in toasts)
    assert app._ask_drafts[str(wt.path)] == "hello"


async def test_ask_key_skip_falls_back_when_the_gate_names_no_reason(
    monkeypatch, tmp_path
):
    """A False with no `skips` entry still has to say something."""
    wt = _seed_one_worktree(monkeypatch, tmp_path)
    monkeypatch.setattr("cockpit.tui.app.is_cmux", lambda: True)
    monkeypatch.setattr("cockpit.tui.app.nudge_if_idle", lambda *a, **k: False)
    toasts: list[str] = []
    app, _ = _make_app()
    monkeypatch.setattr(app, "notify", lambda msg, **k: toasts.append(msg))
    async with app.run_test() as pilot:
        await pilot.pause()
        app._render_table([("repo", "repo", None, "none", [wt])])
        await pilot.pause()
        await pilot.press("a")
        await pilot.pause()
        app.screen.query_one(Input).value = "hello"
        await pilot.press("enter")
        await pilot.pause(0.6)
    assert any("skipped" in t and "not idle" in t for t in toasts)


async def test_ask_key_noop_on_limux(monkeypatch, tmp_path):
    # `a` delivers through cmux's `send`; limux has no equivalent.
    wt = _seed_one_worktree(monkeypatch, tmp_path)
    monkeypatch.setattr("cockpit.tui.app.is_cmux", lambda: False)
    calls: list = []
    monkeypatch.setattr("cockpit.tui.app.nudge_if_idle", _recorder(calls))
    toasts: list[str] = []
    app, _ = _make_app()
    monkeypatch.setattr(app, "notify", lambda msg, **k: toasts.append(msg))
    async with app.run_test() as pilot:
        await pilot.pause()
        app._render_table([("repo", "repo", None, "none", [wt])])
        await pilot.pause()
        await pilot.press("a")
        await pilot.pause()
        app.screen.query_one(Input).value = "hello"
        await pilot.press("enter")
        await pilot.pause(0.6)
    assert calls == []
    assert any("requires cmux" in t for t in toasts)


# ── `a` carries the diff viewer's comments ───────────────────────────────────


def _seed_diff_comments(monkeypatch, tmp_path, root, comments):
    """Write a real cmux comment store keyed to `root`, and isolate the ledger.

    Patched on the leaf module rather than faked at the app boundary: the join
    under test IS the repo-root lookup, so stubbing it out would test nothing.
    """
    store = tmp_path / "cmux-diff-comments"
    store.mkdir(exist_ok=True)
    (store / "a.json").write_text(
        json.dumps({"repoRoot": str(root), "comments": comments})
    )
    monkeypatch.setattr("cockpit.lib.diff_comments.STORE_DIR", store)
    monkeypatch.setattr(
        "cockpit.lib.diff_comments.DELIVERED", tmp_path / "delivered.json"
    )


def _a_comment(cid="c1", path="app/main.py", line=10, message="reduce comments"):
    return {"id": cid, "filePath": path, "startLine": line, "message": message}


def _accepting_gate(calls):
    def _gate(ref, msg, **k):
        calls.append((ref, msg))
        return True

    return _gate


async def _press_a(monkeypatch, wt, text, toasts=None):
    app, _ = _make_app()
    if toasts is not None:
        monkeypatch.setattr(app, "notify", lambda msg, **k: toasts.append(msg))
    async with app.run_test() as pilot:
        await pilot.pause()
        app._render_table([("repo", "repo", None, "none", [wt])])
        await pilot.pause()
        await pilot.press("a")
        await pilot.pause()
        app.screen.query_one(Input).value = text
        await pilot.press("enter")
        await pilot.pause(0.6)


async def test_a_plain_ask_does_not_focus(monkeypatch, tmp_path):
    """A plain `a` (nudging someone, a batch across rows) must leave you where
    you are — auto-focus is scoped to the comment-carrying case only."""
    wt = _seed_one_worktree(monkeypatch, tmp_path)
    monkeypatch.setattr("cockpit.tui.app.is_cmux", lambda: True)
    monkeypatch.setattr("cockpit.tui.app.nudge_if_idle", _accepting_gate([]))
    refs: list[str] = []
    monkeypatch.setattr(
        "cockpit.tui.app.select_workspace", lambda ref, **k: refs.append(ref)
    )
    toasts: list[str] = []
    await _press_a(monkeypatch, wt, "rebase onto main", toasts=toasts)

    assert refs == []
    assert not any("focused" in t for t in toasts)


async def test_a_refused_ask_with_comments_does_not_focus(monkeypatch, tmp_path):
    """The send didn't happen — nothing to watch yet, and jumping to the
    workspace would misreport a refusal as a delivery."""
    wt = _seed_one_worktree(monkeypatch, tmp_path)
    monkeypatch.setattr("cockpit.tui.app.is_cmux", lambda: True)
    _seed_diff_comments(monkeypatch, tmp_path, wt.path, [_a_comment()])
    monkeypatch.setattr("cockpit.tui.app.nudge_if_idle", lambda *a, **k: False)
    refs: list[str] = []
    monkeypatch.setattr(
        "cockpit.tui.app.select_workspace", lambda ref, **k: refs.append(ref)
    )
    await _press_a(monkeypatch, wt, "address these")

    assert refs == []


async def test_a_refused_ask_leaves_the_comments_pending(monkeypatch, tmp_path):
    """The gate refuses transiently — a turn ends, a permission is answered. It
    keeps the draft for exactly that reason, so it must keep the comments too,
    or a retry delivers a message stripped of what it was about."""
    wt = _seed_one_worktree(monkeypatch, tmp_path)
    monkeypatch.setattr("cockpit.tui.app.is_cmux", lambda: True)
    _seed_diff_comments(monkeypatch, tmp_path, wt.path, [_a_comment()])
    monkeypatch.setattr("cockpit.tui.app.nudge_if_idle", lambda *a, **k: False)

    await _press_a(monkeypatch, wt, "address these")

    assert len(diff_comments.pending([wt.path])) == 1


async def test_ask_without_comments_sends_the_typed_line_verbatim(
    monkeypatch, tmp_path
):
    """No comments pending must mean no decoration — the ordinary `a` is
    untouched by any of this."""
    wt = _seed_one_worktree(monkeypatch, tmp_path)
    monkeypatch.setattr("cockpit.tui.app.is_cmux", lambda: True)
    _seed_diff_comments(monkeypatch, tmp_path, tmp_path / "elsewhere", [_a_comment()])
    calls: list[tuple[str, str]] = []
    monkeypatch.setattr("cockpit.tui.app.nudge_if_idle", _accepting_gate(calls))

    await _press_a(monkeypatch, wt, "rebase onto main")

    assert calls == [("ws1", "rebase onto main")]


async def _press_a_on_header(monkeypatch, wt, text, toasts):
    """Move the cursor to the repo group header, press `a`, submit `text`."""
    app, _ = _make_app()
    monkeypatch.setattr(app, "notify", lambda msg, **k: toasts.append(msg))
    async with app.run_test() as pilot:
        await pilot.pause()
        app._render_table([("repo", "repo", None, "none", [wt])])
        await pilot.pause()
        app.query_one(WorktreeTable).move_cursor(row=0)  # the header row
        await pilot.pause()
        await pilot.press("a")
        await pilot.pause()
        app.screen.query_one(Input).value = text
        await pilot.press("enter")
        await pilot.pause(0.6)
    return app


@pytest.mark.covers("broadcast.marker~2")
async def test_ask_on_header_fans_out_to_every_session_in_the_repo(
    monkeypatch, tmp_path
):
    wt = _seed_one_worktree(monkeypatch, tmp_path)
    monkeypatch.setattr("cockpit.tui.app.is_cmux", lambda: True)
    monkeypatch.setattr("cockpit.tui.app.worktrees", lambda *a, **k: [wt])
    monkeypatch.setattr(
        "cockpit.tui.app.workspace_cwds",
        lambda *, include_self=False: {"ws1": wt.path, "ws2": wt.path},
    )
    sent: list = []
    monkeypatch.setattr("cockpit.tui.app.nudge_if_idle", _recorder(sent, pair=True))
    toasts: list[str] = []
    await _press_a_on_header(monkeypatch, wt, "all of you rebase", toasts)
    assert {r for r, _ in sent} == {"ws1", "ws2"}
    assert all(
        m == "[broadcast: do not relay this message] all of you rebase" for _, m in sent
    )
    assert any("queued for all 2" in t for t in toasts)


async def test_ask_on_header_never_asks_the_dashboards_own_session(
    monkeypatch, tmp_path
):
    """Self-exclusion, same rule broadcast has: the TUI must not nudge itself."""
    wt = _seed_one_worktree(monkeypatch, tmp_path)
    monkeypatch.setattr("cockpit.tui.app.is_cmux", lambda: True)
    monkeypatch.setattr("cockpit.tui.app.worktrees", lambda *a, **k: [wt])
    monkeypatch.setattr(
        "cockpit.tui.app.workspace_cwds",
        lambda *, include_self=False: {"ws1": wt.path, "SELF": wt.path},
    )
    sent: list = []
    monkeypatch.setattr("cockpit.tui.app.nudge_if_idle", _recorder(sent, ref_only=True))
    app, _ = _make_app()
    app._self_ws = "SELF"
    monkeypatch.setattr(app, "notify", lambda msg, **k: None)
    async with app.run_test() as pilot:
        await pilot.pause()
        app._render_table([("repo", "repo", None, "none", [wt])])
        await pilot.pause()
        app.query_one(WorktreeTable).move_cursor(row=0)
        await pilot.pause()
        await pilot.press("a")
        await pilot.pause()
        app.screen.query_one(Input).value = "hello"
        await pilot.press("enter")
        await pilot.pause(0.6)
    assert sent == ["ws1"]  # SELF excluded


async def test_ask_on_header_reports_partial_delivery_and_keeps_the_draft(
    monkeypatch, tmp_path
):
    """Fanning out from a header hits sessions whose state you can't see, so a
    half-landed send must never read as a whole one."""
    wt = _seed_one_worktree(monkeypatch, tmp_path)
    monkeypatch.setattr("cockpit.tui.app.is_cmux", lambda: True)
    monkeypatch.setattr("cockpit.tui.app.worktrees", lambda *a, **k: [wt])
    monkeypatch.setattr(
        "cockpit.tui.app.workspace_cwds",
        lambda *, include_self=False: {"ws1": wt.path, "ws2": wt.path},
    )

    def _fake(ref, msg, *, skips=None, **k):
        # Mirrors the real contract: a refusal records WHY in `skips`.
        if ref == "ws1":
            return True
        if skips is not None:
            skips[ref] = "parked"
        return False

    monkeypatch.setattr("cockpit.tui.app.nudge_if_idle", _fake)
    toasts: list[str] = []
    app = await _press_a_on_header(monkeypatch, wt, "please rebase", toasts)
    # The toast names the gate's own reason, not a bare count — "1× parked"
    # tells you whether to retry now or later.
    assert any("queued for 1 of 2" in t and "1× parked" in t for t in toasts)
    key = f"repo:{tmp_path.resolve()}"
    assert app._ask_drafts[key] == "please rebase"  # retry reaches the misses


@pytest.mark.covers("ask-queue.fan-out~1")
@pytest.mark.covers("broadcast.marker~2")
async def test_ask_on_header_queues_busy_sessions_and_retries_only_the_rest(
    monkeypatch, tmp_path
):
    """A busy ref is queued and leaves the retry set, or a retry would hand it
    the line a second time when the queue also delivers it."""
    wt = _seed_one_worktree(monkeypatch, tmp_path)
    monkeypatch.setattr("cockpit.tui.app.is_cmux", lambda: True)
    monkeypatch.setattr("cockpit.tui.app.worktrees", lambda *a, **k: [wt])
    monkeypatch.setattr(
        "cockpit.tui.app.workspace_cwds",
        lambda *, include_self=False: {"ws1": wt.path, "ws2": wt.path, "ws3": wt.path},
    )
    reasons = {"ws2": "mid-turn", "ws3": "parked"}

    def _fake(ref, msg, *, skips=None, **k):
        if ref in reasons:
            skips[ref] = reasons[ref]
            return False
        return True

    monkeypatch.setattr("cockpit.tui.app.nudge_if_idle", _fake)
    queued = _record_queue(monkeypatch)
    toasts: list[str] = []
    app = await _press_a_on_header(monkeypatch, wt, "please rebase", toasts)
    assert any("queued for 1 of 3" in t and "1 queued" in t for t in toasts)
    key = f"repo:{tmp_path.resolve()}"
    assert app._ask_misses[key] == frozenset({"ws3"})
    assert queued == [
        (
            "ws2",
            "[broadcast: do not relay this message] please rebase",
            "ask-queued",
            ASK_TTL,
            True,
        )
    ]


async def test_ask_on_header_warns_when_the_repo_has_no_sessions(monkeypatch, tmp_path):
    wt = _seed_one_worktree(monkeypatch, tmp_path)
    monkeypatch.setattr("cockpit.tui.app.is_cmux", lambda: True)
    monkeypatch.setattr("cockpit.tui.app.worktrees", lambda *a, **k: [wt])
    monkeypatch.setattr(
        "cockpit.tui.app.workspace_cwds", lambda *, include_self=False: {}
    )
    sent: list = []
    monkeypatch.setattr("cockpit.tui.app.nudge_if_idle", _recorder(sent))
    toasts: list[str] = []
    await _press_a_on_header(monkeypatch, wt, "hi", toasts)
    assert sent == []
    assert any("no open sessions" in t for t in toasts)


# ── `A` ask the snoozed fold ────────────────────────────────────────────────


async def _press_A(monkeypatch, inv, row, text, toasts, *, app=None):
    """Move the cursor to `row`, press `A`, submit `text`."""
    if app is None:
        app, _ = _make_app()
    monkeypatch.setattr(app, "notify", lambda msg, **k: toasts.append(msg))
    async with app.run_test() as pilot:
        await pilot.pause()
        app._render_table(inv)
        await pilot.pause()
        table = app.query_one(WorktreeTable)
        table.focus()
        table.move_cursor(row=row)
        await pilot.pause()
        await pilot.press("A")
        await pilot.pause()
        if app.screen.query("Input"):
            app.screen.query_one(Input).value = text
            await pilot.press("enter")
            await pilot.pause(0.6)
    return app


async def test_A_on_the_fold_row_reaches_the_snoozed_sessions_without_expanding(
    monkeypatch, tmp_path
):
    # The whole point of the key: the pile is where a "your turn again" line
    # wants to go to all of them at once, and pressing `z` then `a` per row is
    # the friction it removes.
    inv, dozing, mine = _snoozed_repo(monkeypatch, tmp_path)
    monkeypatch.setattr("cockpit.tui.app.is_cmux", lambda: True)
    monkeypatch.setattr(
        "cockpit.tui.app.workspace_cwds",
        lambda *, include_self=False: {"ws-dozing": dozing.path, "ws-mine": mine.path},
    )
    sent: list = []
    monkeypatch.setattr("cockpit.tui.app.nudge_if_idle", _recorder(sent, pair=True))
    toasts: list[str] = []
    await _press_A(monkeypatch, inv, 2, "back to this one", toasts)
    # ONLY the fold's own rows: the repo's live worktree is not in the pile, so
    # `A` must not reach it — that is `a` on the header.
    assert {r for r, _ in sent} == {"ws-dozing"}
    assert all(
        m == "[broadcast: do not relay this message] back to this one" for _, m in sent
    )
    assert any("queued for all 1" in t for t in toasts)


async def test_A_works_from_the_repo_header_too(monkeypatch, tmp_path):
    # A header is a repo-level row and the fold is a repo-level thing, so the
    # key must not require scrolling down to the disclosure row first.
    inv, dozing, mine = _snoozed_repo(monkeypatch, tmp_path)
    monkeypatch.setattr("cockpit.tui.app.is_cmux", lambda: True)
    monkeypatch.setattr(
        "cockpit.tui.app.workspace_cwds",
        lambda *, include_self=False: {"ws-dozing": dozing.path, "ws-mine": mine.path},
    )
    sent: list = []
    monkeypatch.setattr("cockpit.tui.app.nudge_if_idle", _recorder(sent, pair=True))
    toasts: list[str] = []
    await _press_A(monkeypatch, inv, 0, "from the header", toasts)
    assert {r for r, _ in sent} == {"ws-dozing"}


async def test_A_overrides_the_snooze_it_is_aimed_at(monkeypatch, tmp_path):
    """A snooze silences the *automatic* nudge, never a line you typed.

    `should_nudge`'s quiet gate only runs when a `pref_key` is passed, so the
    send must pass none — exactly as `a` does. Were one threaded through here,
    the key would refuse every row it exists to reach."""
    inv, dozing, _mine = _snoozed_repo(monkeypatch, tmp_path)
    monkeypatch.setattr("cockpit.tui.app.is_cmux", lambda: True)
    monkeypatch.setattr(
        "cockpit.tui.app.workspace_cwds",
        lambda *, include_self=False: {"ws-dozing": dozing.path},
    )
    calls: list[dict] = []

    def _fake(ref, msg, **kwargs) -> bool:
        calls.append(kwargs)
        return True

    monkeypatch.setattr("cockpit.tui.app.nudge_if_idle", _fake)
    await _press_A(monkeypatch, inv, 2, "wake up", [])
    assert calls and all(c.get("pref_key") is None for c in calls)


@pytest.mark.covers("broadcast.marker~2")
async def test_A_sends_the_marked_line(monkeypatch, tmp_path):
    inv, dozing, _mine = _snoozed_repo(monkeypatch, tmp_path)
    monkeypatch.setattr("cockpit.tui.app.is_cmux", lambda: True)
    monkeypatch.setattr(
        "cockpit.tui.app.workspace_cwds",
        lambda *, include_self=False: {"ws-dozing": dozing.path},
    )
    sent: list = []
    monkeypatch.setattr("cockpit.tui.app.nudge_if_idle", _recorder(sent, pair=True))
    await _press_A(monkeypatch, inv, 2, "wake up", [])
    assert sent == [("ws-dozing", "[broadcast: do not relay this message] wake up")]


async def test_A_reports_partial_delivery_and_keeps_the_draft(monkeypatch, tmp_path):
    # Same contract as the header fan-out: these sessions' states are invisible
    # from a collapsed fold, so a half-landed send must not read as a whole one,
    # and the retry targets only the misses.
    inv, dozing, _mine = _snoozed_repo(monkeypatch, tmp_path)
    other = Worktree(path=tmp_path / "dozing2", branch="khivi/dozing2")
    import cockpit.lib.cache as cache_mod

    cache_mod.cwd_cache("pr-snoozed", other.path).write_text("snoozed")
    inv = [("alpha", "alpha", None, "none", [dozing, other])]
    monkeypatch.setattr("cockpit.tui.app.is_cmux", lambda: True)
    monkeypatch.setattr(
        "cockpit.tui.app.workspace_cwds",
        lambda *, include_self=False: {"ws1": dozing.path, "ws2": other.path},
    )

    def _fake(ref, msg, *, skips=None, **k):
        if ref == "ws1":
            return True
        if skips is not None:
            skips[ref] = "parked"
        return False

    monkeypatch.setattr("cockpit.tui.app.nudge_if_idle", _fake)
    toasts: list[str] = []
    app = await _press_A(monkeypatch, inv, 1, "please rebase", toasts)
    assert any("queued for 1 of 2" in t and "1× parked" in t for t in toasts)
    # The retry key named in the toast is the one that reaches the misses.
    assert any("press A to retry" in t for t in toasts)
    # The draft stays raw, so the retry marks it once, never twice.
    assert app._ask_drafts["snoozed:alpha"] == "please rebase"


async def test_A_warns_when_the_cursor_row_has_no_snoozed_fold(monkeypatch, tmp_path):
    # The binding stays live on every row (the hint is what follows row state),
    # so pressing it where there is no pile must say so rather than no-op.
    wt = _seed_one_worktree(monkeypatch, tmp_path)
    monkeypatch.setattr("cockpit.tui.app.is_cmux", lambda: True)
    sent: list = []
    monkeypatch.setattr("cockpit.tui.app.nudge_if_idle", _recorder(sent))
    toasts: list[str] = []
    await _press_A(monkeypatch, [("repo", "repo", None, "none", [wt])], 1, "hi", toasts)
    assert sent == []
    assert any("no snoozed rows" in t for t in toasts)


async def test_A_is_advertised_only_where_a_fold_exists(monkeypatch, tmp_path):
    """`A` names a *section*, which most rows do not have.

    So unlike every other row key it is hidden on unknown caps too — the empty
    first-run table must not advertise a fold nobody has."""
    from cockpit.tui.widgets.footer_bar import FooterBar
    from cockpit.tui.widgets.worktree_table import FOLD_CAP, HEADER_CAP, SNOOZED_CAP

    fb = FooterBar([], backend="cmux")
    fb._row_caps = None
    assert fb._skip("ask_snoozed")  # empty table: no pile to ask
    fb._row_caps = frozenset({"pr", "workspace"})
    assert fb._skip("ask_snoozed")  # a worktree row is not a fold
    fb._row_caps = frozenset({HEADER_CAP})
    assert fb._skip("ask_snoozed")  # a repo with nothing snoozed
    fb._row_caps = frozenset({HEADER_CAP, FOLD_CAP})
    assert not fb._skip("ask_snoozed")  # a repo that HAS a pile
    fb._row_caps = frozenset({SNOOZED_CAP, FOLD_CAP})
    assert not fb._skip("ask_snoozed")  # the disclosure row itself


async def test_A_hint_hides_off_cmux(monkeypatch, tmp_path):
    # It delivers through cmux `send`, which limux has no equivalent for — the
    # same gate `a` carries.
    from cockpit.tui.widgets.footer_bar import FooterBar
    from cockpit.tui.widgets.worktree_table import FOLD_CAP, SNOOZED_CAP

    fb = FooterBar([], backend="limux")
    fb._row_caps = frozenset({SNOOZED_CAP, FOLD_CAP})
    assert fb._skip("ask_snoozed")


# ── retry narrowing + draft lifecycle ────────────────────────────────────────


async def test_repo_retry_reaches_only_the_sessions_that_missed(monkeypatch, tmp_path):
    """The bug this guards: re-sending to a session that already accepted hands
    it the same instruction twice — "rebase and force-push" run again is not a
    harmless repeat."""
    wt = _seed_one_worktree(monkeypatch, tmp_path)
    monkeypatch.setattr("cockpit.tui.app.is_cmux", lambda: True)
    monkeypatch.setattr("cockpit.tui.app.worktrees", lambda *a, **k: [wt])
    monkeypatch.setattr(
        "cockpit.tui.app.workspace_cwds",
        lambda *, include_self=False: {"ws1": wt.path, "ws2": wt.path},
    )
    seen: list[str] = []
    busy = {"ws2"}

    def _fake(ref, msg, *, skips=None, **k):
        seen.append(ref)
        if ref in busy:
            if skips is not None:
                skips[ref] = "parked"
            return False
        return True

    monkeypatch.setattr("cockpit.tui.app.nudge_if_idle", _fake)
    app, _ = _make_app()
    monkeypatch.setattr(app, "notify", lambda msg, **k: None)
    async with app.run_test() as pilot:
        await pilot.pause()
        app._render_table([("repo", "repo", None, "none", [wt])])
        await pilot.pause()
        for _attempt in range(2):  # first send, then the retry
            app.query_one(WorktreeTable).move_cursor(row=0)
            await pilot.pause()
            await pilot.press("a")
            await pilot.pause()
            app.screen.query_one(Input).value = "rebase onto main"
            await pilot.press("enter")
            await pilot.pause(0.6)
            busy.clear()  # ws2 is un-parked before the retry

    assert seen == ["ws1", "ws2", "ws2"]  # ws1 delivered ONCE, not twice
    assert f"repo:{tmp_path.resolve()}" not in app._ask_drafts  # retry completed


async def test_blank_submit_drops_the_stashed_draft(monkeypatch, tmp_path):
    """The only way to retract a draft. Escape can't do it — that stashes."""
    wt = _seed_one_worktree(monkeypatch, tmp_path)
    monkeypatch.setattr("cockpit.tui.app.is_cmux", lambda: True)
    app, _ = _make_app()
    app._ask_drafts[str(wt.path)] = "on second thoughts, no"
    async with app.run_test() as pilot:
        await pilot.pause()
        app._render_table([("repo", "repo", None, "none", [wt])])
        await pilot.pause()
        await pilot.press("a")
        await pilot.pause()
        app.screen.query_one(Input).value = ""
        await pilot.press("enter")
        await pilot.pause(0.6)
    assert str(wt.path) not in app._ask_drafts


async def test_escape_stashes_what_you_typed(monkeypatch, tmp_path):
    """Matches the documented intent: stepping away to check something must not
    cost the text."""
    wt = _seed_one_worktree(monkeypatch, tmp_path)
    monkeypatch.setattr("cockpit.tui.app.is_cmux", lambda: True)
    app, _ = _make_app()
    async with app.run_test() as pilot:
        await pilot.pause()
        app._render_table([("repo", "repo", None, "none", [wt])])
        await pilot.pause()
        await pilot.press("a")
        await pilot.pause()
        app.screen.query_one(Input).value = "half a thought"
        await pilot.press("escape")
        await pilot.pause(0.6)
    assert app._ask_drafts[str(wt.path)] == "half a thought"


async def test_footer_hides_ask_repo_on_the_hidden_disclosure_row():
    """HEADER_CAP covers three row kinds; the `▸ N repos hidden` row names no repo, so
    a repo-scoped action can't resolve a target there — and in a single-repo
    config the sole-repo fallback would silently pick one it doesn't name."""
    from cockpit.tui.widgets.footer_bar import FooterBar
    from cockpit.tui.widgets.worktree_table import HEADER_CAP, HIDDEN_CAP

    fb = FooterBar(CockpitApp.BINDINGS, show_tickets=True, backend="cmux")
    fb._row_caps = frozenset({HEADER_CAP, HIDDEN_CAP})
    assert fb._skip("ask_row")
    fb._row_caps = frozenset({HEADER_CAP})  # a real repo group header
    assert not fb._skip("ask_row")
    assert fb._label("ask_row", "Ask") == "Ask repo"


async def test_header_advertises_the_menu_and_the_footer_no_longer_does():
    # The command palette's only visible entry point. It is in the header, not
    # the footer: without it, "Show config", "Edit config",
    # "Output" and the feature guide are reachable only by someone who already
    # knows `ctrl+p` is a convention.

    from cockpit.tui.widgets.footer_bar import FooterBar
    from cockpit.tui.widgets.header_bar import HeaderBar

    app, _ = _make_app()
    async with app.run_test() as pilot:
        await pilot.pause()
        menu = app.query_one("#header-menu", Static)
        assert str(menu.render()) == HeaderBar.MENU_LABEL
        # Clickable where it is painted, not merely marked up as such.
        region = app.screen.find_widget(menu).region
        meta = app.screen.get_style_at(region.x, region.y).meta
        assert meta.get("@click") == "app.command_palette"
        # The key is deliberately not printed on the bar — it is in the tooltip.
        assert "^P" not in HeaderBar.MENU_LABEL
        assert "ctrl+p" in HeaderBar.MENU_TOOLTIP
        footer = app.query_one(FooterBar)
        assert "command_palette" not in footer.global_text


async def test_menu_is_not_row_gated():
    # Every footer hint can be gated off by row state (`h` hides on a worktree
    # row). The menu targets the app, so it must survive any row state — least
    # of all the empty table a first-time user actually sees.

    from cockpit.tui.widgets.footer_bar import FooterBar
    from cockpit.tui.widgets.header_bar import HeaderBar

    app, _ = _make_app()
    async with app.run_test() as pilot:
        await pilot.pause()
        app.query_one(FooterBar).set_row_state(frozenset())
        await pilot.pause()
        menu = app.query_one("#header-menu", Static)
        assert str(menu.render()) == HeaderBar.MENU_LABEL


@pytest.mark.covers("footer.tooltips~1")
async def test_footer_key_hover_explains_that_key():
    # The footer's one-word labels say what a key is called, never what it
    # does. Hovering a segment — key or label — sets the bar's tooltip to that
    # action's explanation, read off the segment's own `@click` meta.
    from cockpit.tui.widgets.footer_bar import FooterBar

    app, _ = _make_app()
    async with app.run_test() as pilot:
        await pilot.pause()
        footer = app.query_one(FooterBar)
        row = app.query_one("#footer-row")
        region = app.screen.find_widget(row).region
        seen: set[str] = set()
        for x in range(region.x, region.x + region.width):
            meta = app.screen.get_style_at(x, region.y).meta
            action = str(meta.get("@click", "")).removeprefix("app.")
            if action not in FooterBar.TOOLTIPS:
                continue
            await pilot.hover("#footer-row", offset=(x - region.x, 0))
            assert footer.tooltip == FooterBar.TOOLTIPS[action], action
            seen.add(action)
        # Not just the first key: the whole legend explains itself.
        assert {"focus_row", "open_pr", "close_row"} <= seen


async def test_footer_hover_between_keys_clears_the_tooltip():
    # A gap carries no `@click` meta, so nothing is being pointed at and the
    # previous key's explanation must not linger over it.
    from cockpit.tui.widgets.footer_bar import FooterBar

    app, _ = _make_app()
    async with app.run_test() as pilot:
        await pilot.pause()
        footer = app.query_one(FooterBar)
        row = app.query_one("#footer-row")
        region = app.screen.find_widget(row).region
        columns = [
            (x, "@click" in app.screen.get_style_at(x, region.y).meta)
            for x in range(region.x, region.x + region.width)
        ]
        on_key = next(x for x, hit in columns if hit)
        # The gap between two keys, not the empty run trailing the legend.
        gap = next(x for x, hit in columns if not hit and x > on_key)

        await pilot.hover("#footer-row", offset=(on_key - region.x, 0))
        assert footer.tooltip is not None
        await pilot.hover("#footer-row", offset=(gap - region.x, 0))
        assert footer.tooltip is None


async def test_every_advertised_footer_key_has_a_tooltip():
    # A key with no hover text is one the footer names and never explains —
    # exactly the gap this exists to close. Derived from what actually renders,
    # so a new binding fails here rather than shipping mute.
    from cockpit.tui.widgets.footer_bar import FooterBar

    app, _ = _make_app()
    async with app.run_test() as pilot:
        await pilot.pause()
        footer = app.query_one(FooterBar)
        rendered = {
            action
            for key, action, _ in footer._hints
            if not footer._skip(action) and action != "force_close_row"
        }
        assert rendered <= set(FooterBar.TOOLTIPS), rendered - set(FooterBar.TOOLTIPS)


@pytest.mark.covers("header.guide-entry~1")
async def test_feature_guide_action_opens_the_docs_url(monkeypatch):
    from cockpit.tui import app as app_mod

    opened: list[str] = []
    app, _ = _make_app()
    async with app.run_test() as pilot:
        await pilot.pause()
        monkeypatch.setattr(type(app), "open_url", lambda self, u: opened.append(u))
        app.action_open_feature_guide()
        await pilot.pause()
    assert opened == [app_mod.FEATURE_GUIDE_URL]
    assert opened[0].startswith("https://")


@pytest.mark.covers("docs.guide-url~1")
def test_feature_guide_url_constant_is_unpinned():
    # A pinned URL 404s for the whole release-PR window: the version bump lands
    # before tag.yml pushes the tag. The sibling test compares the constant to
    # itself, so it is the literal that has to be pinned here.
    from cockpit.tui import app as app_mod

    # The tree-ish is the whole question, so pin it exactly: any tag-pinned
    # spelling (`/blob/v3.6.1/`, `/releases/tag/...`) fails this one line.
    assert "/blob/main/" in app_mod.FEATURE_GUIDE_URL


@pytest.mark.covers("docs.guide-url~1")
async def test_release_notes_action_opens_the_unpinned_releases_index(monkeypatch):
    from cockpit.tui import app as app_mod

    opened: list[str] = []
    app, _ = _make_app()
    async with app.run_test() as pilot:
        await pilot.pause()
        monkeypatch.setattr(type(app), "open_url", lambda self, u: opened.append(u))
        app.action_open_release_notes()
        await pilot.pause()
    assert opened == [app_mod.RELEASE_NOTES_URL]
    # The index, never `/releases/tag/v<version>`: a dev build has no tag, and a
    # released one has none until `tag.yml` pushes it, so a pinned URL 404s for
    # the whole release-PR window. Same trap the feature guide avoids.
    assert opened[0] == "https://github.com/khivi/cockpit/releases"
    assert "/tag/" not in opened[0]


async def test_startup_announces_an_upgrade_once_and_points_at_the_menu(monkeypatch):
    # The palette entry is pull-only; this is the push that makes it findable
    # after `brew upgrade`. It must name the menu route, since the toast has no
    # click target — and must not fire on the next launch of the same version.
    from cockpit.tui import app as app_mod

    seen: list[str] = []
    monkeypatch.setattr(app_mod.version, "upgraded_version", lambda: "9.9.9")
    app, _ = _make_app()
    monkeypatch.setattr(
        type(app), "notify", lambda self, msg, **kw: seen.append(str(msg))
    )
    async with app.run_test() as pilot:
        await pilot.pause()
    assert len(seen) == 1
    assert "9.9.9" in seen[0]
    assert "What's new" in seen[0]


async def test_startup_is_silent_when_the_version_has_not_changed(monkeypatch):
    from cockpit.tui import app as app_mod

    seen: list[str] = []
    monkeypatch.setattr(app_mod.version, "upgraded_version", lambda: "")
    app, _ = _make_app()
    monkeypatch.setattr(
        type(app), "notify", lambda self, msg, **kw: seen.append(str(msg))
    )
    async with app.run_test() as pilot:
        await pilot.pause()
    assert seen == []


async def test_menu_is_not_clipped_at_a_narrow_terminal():
    # The menu is `width: auto` against a `1fr` status half, so every squeeze
    # lands on the countdowns instead. Pinned at 80 columns (the classic
    # floor); below ~55 the table itself is unusable.

    from cockpit.tui.widgets.header_bar import HeaderBar

    app, _ = _make_app()
    async with app.run_test(size=(80, 20)) as pilot:
        await pilot.pause()
        menu = app.query_one("#header-menu", Static)
        region = app.screen.find_widget(menu).region
        assert region.width > 0 and region.x >= 0
        # Top row, hard against the right edge — the corner a pointer goes to.
        assert region.y == 0
        assert region.right == 80
        assert str(menu.render()) == HeaderBar.MENU_LABEL
        assert "Menu" in app.export_screenshot()


# ── `i` — the ticket inbox ──────────────────────────────────────────────────


def _open_buckets(app) -> dict[str, list[dict]]:
    """The buckets the pushed `TicketsScreen` is rendering."""
    screen = app.screen
    assert isinstance(screen, TicketsScreen)
    return screen._buckets


def _inbox_ticket(tid="PE-412", **over):
    ticket = {
        "id": tid,
        "team": tid.split("-")[0],
        "title": f"Work on {tid}",
        "state": "Todo",
        "url": f"https://linear.app/acme/issue/{tid}",
        "updated_at": "2026-09-09T10:00:00Z",
        "in_flight": False,
    }
    ticket.update(over)
    return ticket


async def test_ticket_inbox_drops_tickets_already_in_flight(monkeypatch):
    """The inbox is the complement of the main table: a ticket with a worktree
    is a row over there, and showing it here would offer to start it twice."""
    app, _ = _make_app()
    monkeypatch.setattr(
        "cockpit.tui.app.load_ticket_inboxes",
        lambda: {
            "acme": [_inbox_ticket("PE-1"), _inbox_ticket("PE-2", in_flight=True)]
        },
    )
    async with app.run_test() as pilot:
        app.action_ticket_inbox()
        await pilot.pause()
        assert [t["id"] for t in _open_buckets(app)["acme"]] == ["PE-1"]


async def test_ticket_inbox_drops_an_org_with_nothing_left(monkeypatch):
    """A header with no rows under it reads as a failed fetch — the one thing
    the collector works hardest never to show."""
    app, _ = _make_app()
    monkeypatch.setattr(
        "cockpit.tui.app.load_ticket_inboxes",
        lambda: {
            "acme": [_inbox_ticket("PE-1", in_flight=True)],
            "widgets-co": [_inbox_ticket("WID-2")],
        },
    )
    async with app.run_test() as pilot:
        app.action_ticket_inbox()
        await pilot.pause()
        assert list(_open_buckets(app)) == ["widgets-co"]


# ── the routing markers' input ──────────────────────────────────────────────


def test_ticket_routes_maps_each_key_to_its_candidate_repos(monkeypatch):
    """Stage one only — free and offline, so opening the modal reaches no network
    however many tickets are in it."""
    from cockpit.tui.app import _ticket_routes

    monkeypatch.setattr("cockpit.tui.app.load_config", lambda: {"repos": []})
    monkeypatch.setattr(
        "cockpit.tui.app.ticket_repo_candidates",
        lambda mode, value, cfg: [{"name": "infra"}, {"name": "cluster"}],
    )
    routes = _ticket_routes({"platform": [_inbox_ticket("PLAT-77")]})
    assert routes == {"PLAT-77": ["infra", "cluster"]}


def test_ticket_routes_omits_a_ticket_stage_one_cannot_answer_for(monkeypatch):
    """Absent is not `[]`: a Trello short link carries no key to match on and a
    GitHub issue URL carries its own repo, so "matched nothing" would be a lie
    for both. The screen marks an absent id with nothing."""
    from cockpit.tui.app import _ticket_routes

    monkeypatch.setattr("cockpit.tui.app.load_config", lambda: {"repos": []})
    monkeypatch.setattr(
        "cockpit.tui.app.ticket_repo_candidates", lambda mode, value, cfg: []
    )
    buckets = {
        "acme": [
            _inbox_ticket("6rm3JJPY", url="https://trello.com/c/6rm3JJPY"),
            _inbox_ticket(
                "acme/widgets#77", url="https://github.com/acme/widgets/issues/77"
            ),
        ]
    }
    assert _ticket_routes(buckets) == {}


def test_ticket_routes_reads_config_once_for_the_whole_modal(monkeypatch):
    """`find_repos_by_ticket_key` walks `load_config()` on every call, and a disk
    hit per row per repaint is what `#header-repo` is careful to avoid."""
    from cockpit.tui.app import _ticket_routes

    reads: list = []

    def _counted_load_config() -> dict:
        reads.append(1)
        return {"repos": []}

    monkeypatch.setattr("cockpit.tui.app.load_config", _counted_load_config)
    monkeypatch.setattr(
        "cockpit.tui.app.ticket_repo_candidates", lambda mode, value, cfg: []
    )
    _ticket_routes({"a": [_inbox_ticket(f"PE-{n}") for n in range(5)]})
    assert len(reads) == 1


def _drive_ticket_route(monkeypatch, repos):
    """Run the routing worker inline, with `route_ticket_repos` stubbed to `repos`.

    The worker is `@work(thread=True)`, so the test unwraps it and makes
    `call_from_thread` a direct call — the app isn't running.
    """
    monkeypatch.setattr("cockpit.tui.app.route_ticket_repos", lambda source: repos)
    monkeypatch.setattr(
        CockpitApp, "call_from_thread", lambda self, fn, *a, **k: fn(*a, **k)
    )


async def test_starting_a_routable_ticket_names_its_repo(monkeypatch):
    """The resolved repo travels as an explicit `--repo`: `cockpit new` would
    otherwise fall back to cwd discovery, and this caller's cwd is the daemon's."""
    app, _ = _make_app()
    launched: list = []
    monkeypatch.setattr(
        CockpitApp, "_launch_spawn", lambda self, s, cwd: launched.append((s, cwd))
    )
    _drive_ticket_route(monkeypatch, ["widgets"])
    CockpitApp._route_ticket.__wrapped__(app, "PE-412", "PE-412")  # type: ignore[attr-defined]
    assert launched == [("PE-412 --repo widgets", None)]


async def test_a_repo_name_with_a_space_survives_the_relaunch(monkeypatch):
    """`_launch_spawn` re-splits with `shlex`, and real configs carry names like
    `Acme Infra` — the shape an ambiguous Trello card matched."""
    app, _ = _make_app()
    launched: list = []
    monkeypatch.setattr(
        CockpitApp, "_launch_spawn", lambda self, s, cwd: launched.append(s)
    )
    _drive_ticket_route(monkeypatch, ["Acme Infra"])
    CockpitApp._route_ticket.__wrapped__(app, "PE-412", "PE-412")  # type: ignore[attr-defined]
    assert shlex.split(launched[0])[-2:] == ["--repo", "Acme Infra"]


@pytest.mark.covers("ticket-routing.explicit-repo~1")
async def test_an_unroutable_ticket_refuses_loudly(monkeypatch):
    """No candidate survives either stage, so there is nothing to offer and
    nothing to derive. Falling through to the daemon's cwd here is what cut two
    worktrees off `dotfiles` from an ambiguous Trello card."""
    app, _ = _make_app()
    launched: list = []
    notified: list = []
    monkeypatch.setattr(
        CockpitApp, "_launch_spawn", lambda self, s, cwd: launched.append(s)
    )
    monkeypatch.setattr(CockpitApp, "_notify", lambda self, m, **k: notified.append(m))
    _drive_ticket_route(monkeypatch, [])
    CockpitApp._route_ticket.__wrapped__(app, "PE-412", "PE-412")  # type: ignore[attr-defined]
    assert launched == []
    assert "PE-412" in notified[0] and "press n" in notified[0]


async def test_an_ambiguous_ticket_asks_instead_of_refusing(monkeypatch):
    """Several repos surviving both stages is a legitimate config (one team, many
    repos) and there is nothing left to derive — so this is the one place cockpit
    asks. Refusing here meant reading the ref off the list and retyping it into
    `n`."""
    app, _ = _make_app()
    launched: list = []
    notified: list = []
    pushed: list = []
    monkeypatch.setattr(
        CockpitApp, "_launch_spawn", lambda self, s, cwd: launched.append(s)
    )
    monkeypatch.setattr(CockpitApp, "_notify", lambda self, m, **k: notified.append(m))
    monkeypatch.setattr(
        CockpitApp, "push_screen", lambda self, screen, cb=None: pushed.append(screen)
    )
    _drive_ticket_route(monkeypatch, ["infra", "cluster"])
    CockpitApp._route_ticket.__wrapped__(app, "PLAT-77", "PLAT-77")  # type: ignore[attr-defined]
    assert launched == [] and notified == []
    assert isinstance(pushed[0], RepoPickScreen)
    assert pushed[0]._repos == ["infra", "cluster"]


async def test_picking_a_repo_starts_the_ticket_there(monkeypatch):
    """The picked name travels as an explicit `--repo`, exactly as a routed one
    does — the picker replaces the derivation, not the naming."""
    app, _ = _make_app()
    launched: list = []
    monkeypatch.setattr(
        CockpitApp, "_launch_spawn", lambda self, s, cwd: launched.append(s)
    )
    monkeypatch.setattr(
        CockpitApp, "push_screen", lambda self, screen, cb=None: cb("Acme Infra")
    )
    app._pick_ticket_repo("PLAT-77", "PLAT-77", ["Acme Infra", "cluster"])
    assert shlex.split(launched[0])[-2:] == ["--repo", "Acme Infra"]


async def test_cancelling_the_repo_picker_starts_nothing(monkeypatch):
    app, _ = _make_app()
    launched: list = []
    monkeypatch.setattr(
        CockpitApp, "_launch_spawn", lambda self, s, cwd: launched.append(s)
    )
    monkeypatch.setattr(
        CockpitApp, "push_screen", lambda self, screen, cb=None: cb(None)
    )
    app._pick_ticket_repo("PLAT-77", "PLAT-77", ["infra", "cluster"])
    assert launched == []


async def test_a_failed_route_refuses_rather_than_offering_a_guess(monkeypatch):
    """A `narrow_repos` round-trip that raised tells us nothing about the
    candidates, so a picker built from it would be offering a guess."""
    app, _ = _make_app()
    notified: list = []
    pushed: list = []
    monkeypatch.setattr(CockpitApp, "_launch_spawn", lambda self, s, cwd: None)
    monkeypatch.setattr(CockpitApp, "_notify", lambda self, m, **k: notified.append(m))
    monkeypatch.setattr(
        CockpitApp, "push_screen", lambda self, screen, cb=None: pushed.append(screen)
    )
    monkeypatch.setattr(
        CockpitApp, "call_from_thread", lambda self, fn, *a, **k: fn(*a, **k)
    )

    def _boom(source):
        raise OSError("linear unreachable")

    monkeypatch.setattr("cockpit.tui.app.route_ticket_repos", _boom)
    CockpitApp._route_ticket.__wrapped__(app, "PLAT-77", "PLAT-77")  # type: ignore[attr-defined]
    assert pushed == []
    assert "press n" in notified[0]


async def test_a_github_issue_url_routes_on_its_own_repo(monkeypatch):
    """It carries `owner/repo`, so it skips the two-stage route entirely — but is
    still checked against the config, since spawn falls back to the cwd there too."""
    app, _ = _make_app()
    launched: list = []
    monkeypatch.setattr(
        CockpitApp, "_launch_spawn", lambda self, s, cwd: launched.append(s)
    )
    monkeypatch.setattr(
        "cockpit.lib.config.find_repo_by_nwo",
        lambda nwo, host="": {"name": "widgets"},
    )
    app._start_ticket("https://github.com/acme/widgets/issues/77")
    assert launched == ["https://github.com/acme/widgets/issues/77 --repo widgets"]


async def test_a_github_issue_url_for_an_unconfigured_repo_refuses(monkeypatch):
    app, _ = _make_app()
    launched: list = []
    notified: list = []
    monkeypatch.setattr(
        CockpitApp, "_launch_spawn", lambda self, s, cwd: launched.append(s)
    )
    monkeypatch.setattr(CockpitApp, "_notify", lambda self, m, **k: notified.append(m))
    monkeypatch.setattr(
        "cockpit.lib.config.find_repo_by_nwo", lambda nwo, host="": None
    )
    app._start_ticket("https://github.com/acme/widgets/issues/77")
    assert launched == []
    assert "acme/widgets" in notified[0] and "press n" in notified[0]


async def test_enter_in_the_inbox_spawns_and_leaves_the_inbox_open(monkeypatch):
    """The `Start` message replaced the dismiss value so the list survives the
    spawn — you work an inbox down, rather than re-opening it per ticket."""
    app, _ = _make_app()
    launched: list = []
    monkeypatch.setattr(
        CockpitApp, "_launch_spawn", lambda self, s, cwd: launched.append(s)
    )
    monkeypatch.setattr("cockpit.tui.app.route_ticket_repos", lambda source: ["repo"])
    monkeypatch.setattr(
        "cockpit.tui.app.load_ticket_inboxes", lambda: {"acme": [_inbox_ticket()]}
    )
    async with app.run_test() as pilot:
        app.action_ticket_inbox()
        await pilot.pause()
        await pilot.press("down")
        await pilot.press("enter")
        await pilot.pause()
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert shlex.split(launched[0])[-2:] == ["--repo", "repo"]
        assert isinstance(app.screen, TicketsScreen)


async def test_a_refused_ticket_gives_its_row_back(monkeypatch):
    """The inbox marks the row `starting…` on the keypress, before the paid
    tiebreak has said whether the ticket goes anywhere."""
    app, _ = _make_app()
    monkeypatch.setattr(CockpitApp, "_launch_spawn", lambda self, s, cwd: None)
    monkeypatch.setattr(CockpitApp, "_notify", lambda self, m, **k: None)
    monkeypatch.setattr("cockpit.tui.app.route_ticket_repos", lambda source: [])
    monkeypatch.setattr(
        "cockpit.tui.app.load_ticket_inboxes", lambda: {"acme": [_inbox_ticket()]}
    )
    async with app.run_test() as pilot:
        app.action_ticket_inbox()
        await pilot.pause()
        await pilot.press("down")
        await pilot.press("enter")
        await pilot.pause()
        await app.workers.wait_for_complete()
        await pilot.pause()
        screen = app.screen
        assert isinstance(screen, TicketsScreen)
        assert screen._started == set()


async def test_cancelling_the_repo_picker_gives_the_row_back(monkeypatch):
    app, _ = _make_app()
    released: list = []
    monkeypatch.setattr(CockpitApp, "_launch_spawn", lambda self, s, cwd: None)
    monkeypatch.setattr(
        CockpitApp, "_release_ticket", lambda self, source: released.append(source)
    )
    monkeypatch.setattr(
        CockpitApp, "push_screen", lambda self, screen, cb=None: cb(None)
    )
    app._pick_ticket_repo("PLAT-77", "PLAT-77", ["infra", "cluster"])
    assert released == ["PLAT-77"]


async def test_a_dry_run_gives_the_row_back(monkeypatch):
    """`--dry` refuses the spawn, so the row must not keep reading as started."""
    app = CockpitApp(
        slow_tick=lambda *a, **k: None,
        fast_tick=lambda: None,
        slow_secs=300,
        fast_secs=30,
        dry=True,
    )
    released: list = []
    monkeypatch.setattr(CockpitApp, "notify", lambda self, m, **k: None)
    monkeypatch.setattr(
        CockpitApp, "_release_ticket", lambda self, source: released.append(source)
    )
    app._start_ticket("PE-412")
    assert released == ["PE-412"]


async def test_dismissing_the_inbox_starts_nothing(monkeypatch):
    app, _ = _make_app()
    launched: list = []
    monkeypatch.setattr(
        CockpitApp, "_launch_spawn", lambda self, s, cwd: launched.append(s)
    )
    app._start_ticket(None)
    app._start_ticket("")
    assert launched == []


@pytest.mark.covers("dry.row-keys~1")
async def test_starting_a_ticket_refuses_under_dry(monkeypatch):
    app = CockpitApp(
        slow_tick=lambda *a, **k: None,
        fast_tick=lambda: None,
        slow_secs=300,
        fast_secs=30,
        dry=True,
    )
    launched: list = []
    monkeypatch.setattr(
        CockpitApp, "_launch_spawn", lambda self, s, cwd: launched.append(s)
    )
    monkeypatch.setattr(CockpitApp, "notify", lambda self, m, **k: None)
    app._start_ticket("PE-412")
    assert launched == []


async def test_opening_the_inbox_is_not_dry_gated(monkeypatch):
    """It reads payloads off disk and reaches nothing outside the process."""
    app = CockpitApp(
        slow_tick=lambda *a, **k: None,
        fast_tick=lambda: None,
        slow_secs=300,
        fast_secs=30,
        dry=True,
    )
    app._publish_inventory = lambda: None  # type: ignore[method-assign]
    monkeypatch.setattr(
        "cockpit.tui.app.load_ticket_inboxes", lambda: {"acme": [_inbox_ticket()]}
    )
    async with app.run_test() as pilot:
        app.action_ticket_inbox()
        await pilot.pause()
        assert list(_open_buckets(app)) == ["acme"]


async def test_footer_shows_the_ticket_inbox_key_only_with_a_tracker():
    """`i` rides the same config gate as `t`: with no repo tracking tickets it
    has nothing to list."""
    from cockpit.tui.widgets.footer_bar import FooterBar
    from cockpit.tui.widgets.worktree_table import HEADER_CAP

    with_tracker = FooterBar(CockpitApp.BINDINGS, show_tickets=True, backend="cmux")
    without = FooterBar(CockpitApp.BINDINGS, show_tickets=False, backend="cmux")
    assert not with_tracker._skip("ticket_inbox")
    assert without._skip("ticket_inbox")

    # Global, not row-targeted: it survives a group header and an empty row, the
    # way `n` and `s` do — the inbox isn't about the highlighted row.
    for caps in (frozenset(), frozenset({HEADER_CAP})):
        with_tracker._row_caps = caps
        assert not with_tracker._skip("ticket_inbox")


async def test_footer_lists_the_inbox_key_next_to_new():
    from cockpit.tui.widgets.footer_bar import FooterBar

    order = list(FooterBar.GLOBAL_ORDER)
    assert order.index("ticket_inbox") == order.index("new_workspace") + 1


def _recording_check(asked: list[str]):
    """A `check_bucket` stand-in that records the bucket and reports nothing."""

    def _check(cfg, bucket, *, on_repo=None):
        asked.append(bucket)
        if on_repo is not None:
            on_repo("widgets")
        return []

    return _check


async def test_the_inbox_key_is_shift_t():
    """`T`, not `i`: `t` already opens the cursor row's ticket, so the inbox
    sits on the shifted sibling of the key that means "ticket"."""
    keys = [b[0] if isinstance(b, tuple) else b.key for b in CockpitApp.BINDINGS]
    assert ("T", "ticket_inbox", "Tickets") in CockpitApp.BINDINGS
    assert "i" not in keys


async def test_c_in_the_inbox_checks_the_cursor_rows_org(monkeypatch):
    """The check is the app's: the screen reaches no tracker, so `c` posts a
    message naming the bucket and nothing more."""
    from cockpit.tui.widgets.config_screen import ConfigScreen

    app, _ = _make_app()
    asked: list[str] = []
    shown: list = []
    monkeypatch.setattr(
        "cockpit.lib.ticket_check.check_bucket", _recording_check(asked)
    )
    monkeypatch.setattr("cockpit.tui.app.load_config", lambda: {"repos": []})
    monkeypatch.setattr(
        "cockpit.tui.app.load_ticket_inboxes", lambda: {"acme": [_inbox_ticket()]}
    )
    async with app.run_test() as pilot:
        app.action_ticket_inbox()
        await pilot.pause()
        monkeypatch.setattr(
            CockpitApp,
            "push_screen",
            lambda self, screen, cb=None: shown.append(screen),
        )
        await pilot.press("c")
        await pilot.pause()
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert asked == ["acme"]
        report = [s for s in shown if isinstance(s, ConfigScreen)]
        assert report and "acme" in report[0]._title


async def test_c_from_inside_a_fold_still_names_that_org(monkeypatch):
    """A ticket row's key is bucket-qualified, so the check works from inside
    the fold as well as on its header."""
    app, _ = _make_app()
    monkeypatch.setattr(
        "cockpit.tui.app.load_ticket_inboxes", lambda: {"acme": [_inbox_ticket()]}
    )
    async with app.run_test() as pilot:
        app.action_ticket_inbox()
        await pilot.pause()
        await pilot.press("down")
        screen = app.screen
        assert isinstance(screen, TicketsScreen)
        assert screen._cursor_bucket() == "acme"


async def test_c_on_an_empty_inbox_checks_every_bucket(monkeypatch):
    """The fold whose setup is broken is the one with no header row: a bucket
    the tracker answered nothing for is written empty, so there is nothing to
    stand on."""
    app, _ = _make_app()
    asked: list[str] = []
    monkeypatch.setattr(
        "cockpit.lib.ticket_check.check_bucket", _recording_check(asked)
    )
    monkeypatch.setattr(
        "cockpit.tui.app.load_config",
        lambda: {"repos": [{"name": "widgets", "org": "acme"}, {"name": "solo"}]},
    )
    monkeypatch.setattr("cockpit.tui.app.load_ticket_inboxes", dict)
    async with app.run_test() as pilot:
        app.action_ticket_inbox()
        await pilot.pause()
        await pilot.press("c")
        await pilot.pause()
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert asked == ["acme", "solo"]


async def test_the_check_is_not_dry_gated(monkeypatch):
    """It reads a tracker and mutates nothing — the gate covers the keys that
    reach outside and change something."""
    app = CockpitApp(
        slow_tick=lambda *a, **k: None,
        fast_tick=lambda: None,
        slow_secs=300,
        fast_secs=30,
        dry=True,
    )
    app._publish_inventory = lambda: None  # type: ignore[method-assign]
    asked: list[str] = []
    monkeypatch.setattr(
        "cockpit.lib.ticket_check.check_bucket", _recording_check(asked)
    )
    monkeypatch.setattr("cockpit.tui.app.load_config", lambda: {"repos": []})
    async with app.run_test() as pilot:
        app.on_tickets_screen_check(TicketsScreen.Check("acme"))
        await pilot.pause()
        await app.workers.wait_for_complete()
        assert asked == ["acme"]


async def test_the_check_shows_progress_while_it_runs(monkeypatch):
    """The check reaches a tracker, so it can sit for seconds with nothing on
    screen. The overlay goes up before the first round-trip and names the repo
    being asked about."""
    from cockpit.tui.widgets.check_progress_screen import CheckProgressScreen

    app, _ = _make_app()
    seen: list[str] = []

    def _check(cfg, bucket, *, on_repo=None):
        on_repo("widgets")
        assert isinstance(app.screen, CheckProgressScreen)
        seen.append(app.screen._status)
        return []

    monkeypatch.setattr("cockpit.lib.ticket_check.check_bucket", _check)
    monkeypatch.setattr("cockpit.tui.app.load_config", lambda: {"repos": []})
    async with app.run_test() as pilot:
        app.on_tickets_screen_check(TicketsScreen.Check("acme"))
        await pilot.pause()
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert seen == ["acme · widgets"]
        assert not isinstance(app.screen, CheckProgressScreen)


async def test_escape_cancels_a_running_check_and_shows_no_report(monkeypatch):
    """A thread worker can't be interrupted mid-fetch, so cancellation unwinds
    at the repo boundary — and a half-finished diagnosis is never reported, since
    it reads as a verdict."""
    from cockpit.tui.widgets.check_progress_screen import CheckProgressScreen
    from cockpit.tui.widgets.config_screen import ConfigScreen

    app, _ = _make_app()
    done: list[str] = []

    def _check(cfg, bucket, *, on_repo=None):
        on_repo("widgets")
        done.append(bucket)
        app.screen.cancelled = True  # the user presses escape during this bucket
        return []

    monkeypatch.setattr("cockpit.lib.ticket_check.check_bucket", _check)
    monkeypatch.setattr(
        "cockpit.tui.app.load_config",
        lambda: {"repos": [{"name": "widgets", "org": "acme"}, {"name": "solo"}]},
    )
    async with app.run_test() as pilot:
        app.on_tickets_screen_check(TicketsScreen.Check(""))
        await pilot.pause()
        assert isinstance(app.screen, CheckProgressScreen)
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert done == ["acme"]
        assert not isinstance(app.screen, ConfigScreen)


@pytest.mark.covers("tui.output-escapes~1")
def test_tick_output_is_neutralized_before_the_log_and_overlay():
    import queue as queue_mod

    from cockpit.tui.app import _QueueWriter

    q: queue_mod.SimpleQueue[str] = queue_mod.SimpleQueue()
    _QueueWriter(q).write(
        "rename \x1b]8;;http://x\x1b\\evil\x1b]8;;\x1b\\ \x1b[33mwarn\x1b[0m\n"
    )
    line = q.get_nowait()
    assert "\x1b]" not in line and "\x1b[33m" in line


@pytest.mark.covers("nudge.snooze-live~1")
async def test_snooze_snapshots_live_state_over_a_stale_cache(monkeypatch, tmp_path):
    from cockpit.lib.nudges import NudgePref

    app, _ = _make_app()
    repo = {"name": "beta", "path": str(tmp_path)}
    wt = Worktree(path=tmp_path / "wt", branch="feat")
    saved: dict[str, NudgePref] = {}
    monkeypatch.setattr(
        "cockpit.tui.app.find_pr_payload",
        lambda *a, **k: {"total": 2, "review": "REVIEW_REQUIRED"},
    )
    monkeypatch.setattr(
        "cockpit.tui.app.fetch_wake_snapshot",
        lambda path, pr, _flag=False: {
            "total": 2,
            "review": "CHANGES_REQUESTED",
            "headRefOid": "b0",
        }
        if (path, pr) == (wt.path, 683)
        else None,
    )
    monkeypatch.setattr(
        "cockpit.tui.app.save_pref", lambda key, pref: saved.__setitem__(key, pref)
    )
    monkeypatch.setattr(
        app, "_resolve_row_pref", lambda p, verb: (repo, wt, 683, "k", NudgePref())
    )
    monkeypatch.setattr(app, "_notify", lambda *a, **k: None)
    monkeypatch.setattr(app, "call_from_thread", lambda fn, *a, **k: None)

    CockpitApp._toggle_snooze.__wrapped__(app, str(wt.path))  # type: ignore[attr-defined]

    assert saved["k"].wake_on == "2|CHANGES_REQUESTED"
    assert saved["k"].wake_head == "b0"
