---
paths:
  - "cockpit/tui/**"
  - "cockpit/lib/{brief,hidden}.py"
---

# TUI rules

## `cockpit watch` is a Textual TUI, and the TUI *is* the daemon (`cockpit/tui/`)

- **No headless mode.** A non-TTY `watch` exits 2. The app owns the pidfile.
- `daemon._reclaim` (via `daemon.reassert_pidfile`) must re-create the state directory. **Do not** use `ensure_state_dirs()`, which also seeds a `config.json`.
- Slow and fast ticks run in `@work(thread=True)` workers, serialized by `_tick_lock` acquired inside the worker.
- **Never** let the slow tick's `on_repo_done` hook write a cell. Only the daemon writes.
- Use `loop.add_signal_handler`. **Never** use `signal.signal`, which raises off the main thread.
- Tick prints go through one `_QueueWriter`. **Never** use per-tick `redirect_stdout`.

### Table

- The table is read-only (`worktree_table.py`), keyed by worktree path, grouped under header rows (`HEADER_KEY_PREFIX`).
- The status glyph sits in a fixed-width slot (`_STATUS_SLOT`), because 🔇/🔔 differ in ink width. **Do not** drop that padding.
- An ellipsized cell **must** keep its full text on its tooltip (`row_tooltips`).
- `pr-nudge` gives 🔔 and is `PR.nudge_issue`, so bell and nudge cannot disagree. Mute (🔇) wins. `pr-snoozed` gives fold membership and no glyph.

### Links

Every cell naming something on the web is an OSC 8 hyperlink (`worktree_table.py::_cell_links` / `_apply_links`). `CI` links to `<pr-url>/checks`.

- The ticket URL **must** be cached. The daemon writes it every cycle into the `ticket` block's `url` (`cycle._stamp_ticket_urls`), because three providers expose it only in the PR body's footer. **Do not** resolve a missing link in `worktree_table.py`.
- The stamp always writes, including `None`, and runs on carried blocks, because the ticket id decides carry-versus-rebuild.
- `t` reads the cached string first (`app._open_ticket_url`), so key and click agree.
- **Never** link a blank cell.
- **No underline and no click handler.** A `DataTable` handler would collide with row select or Focus. `p` and `t` stay the keyboard route.
- The tooltip names the destination. `test_links_survive_all_the_way_into_terminal_output` pins that Textual still emits the escape.

### Row actions

- Except `n`, `f`, `m` and `z`, row keys never touch cmux or the cache.
- Footer help is gated by `ACTION_REQUIRES` fed by `current_capabilities()`. Actions stay bound and self-guard.
- `f` ensures a workspace (spawn if missing), then focuses. `use_worktree: false` repos host several sessions at one cwd, so `f` resolves by repo name (`_workspace_ref_by_name`), then cwd, then spawn.
- `c` runs `probe_blockers`, enqueues a `TeardownRequest`, slow-kicks. The commit guard splits by ownership (`worktree_state_blockers`). Own branch: `git.count_unlanded` (patch-id against `origin/<default>`, reachable from no remote ref except `origin/<branch>`). Coworker's branch: `git.commits_only_local`. **Do not** collapse the two. **Do not** re-baseline `count_unlanded` on `origin/<branch>`.
- `c` on a primary checkout: `teardown` always skips `git worktree remove`. On the default branch it closes the workspace only and the guard relaxes. On a feature branch it deletes the branch and the guard does not relax.
- `C` overrides the soft open-PR block but still refuses `worktree_state_blockers`. Closing never runs teardown inline. With no daemon the marker stays queued.
- `m` and `z` repaint on the keypress (`app._repaint_pref` calls `cache.restamp_pref`), the one row-action cache write. It writes cells and snapshot, because `republish_pr_caches_from_disk` reverts cells alone. **Do not** extend it to a cell the daemon derives.
- `n` launches `cockpit new <source>` detached via `python -m cockpit.cli new`. **Do not** run `spawn.py` by path.
- **Do not** add a row key that pipes into `cmux diff`.

### `z` snooze

- `z` writes `NudgePref.snoozed` plus three wake snapshots from the cached payload, resolved via `_cache_repo_name`, because the config `name` matches no file.
- Keep mute and snooze as separate fields, **never** one tri-state, or the CLI's mute would self-clear. `z` clears any mute it lands on.
- `cycle.py::_resolve_prefs` wakes a snooze on review activity (`wake_on`, from `total_from_others` not `unaddressed`), new work (`nudge_issue` differs from `wake_nudge` and is non-empty), or a push to a PR I review (`head_oid` differs from `wake_head`, `not PR.mine` only). An empty snapshot wakes nothing.
- **Do not** fold `head_oid` into `wake_signature`, which my own PRs share. **Do not** give the snooze a time-based `until`.
- A stacked chain snoozes and wakes as one unit.
  - The pressed row's direction applies to every member (`app._apply_snooze`).
  - Membership comes from `worktree_table.chain_paths`, read on the main thread in `action_snooze_row` (render's own record, see Shared rules).
  - The wake half is `cycle.py::_wake_chains`. It fires on a wake, never on the chain existing. `cockpit nudge snooze <N>` stays per-PR.
  - **Do not** give the snoozed row a glyph to fix a half-snoozed chain.
- A bare `cockpit nudge snooze` warns (`nudge_cli._warn_split_chain`) and the write stays per-PR. The tip comes from `stacks.py::chain_tip`. **Do not** re-derive a chain in `nudge_cli.py`. The warning fails silent on an absent cache.
- Both CLI commands write unconditionally, because `restamp_pref` plus `kick_running` converges a diverged pref and surface. Re-snoozing re-arms the snapshots from the cached payload, except with no payload: blanking `wake_on` to `"0|"` would wake it next tick.

### `a` ask and `A` ask-snoozed

- `a` is the one manual send. `AskScreen` routes through `cmux.nudge_if_idle` with no `pref_key`, so it overrides mute and snooze but honours every idle guard. It writes no cell or pill.
- **Do not** add a manual nudge key with a canned message.
- The modal is an `Input`, **never** a `TextArea`, or a multi-line box submits several truncated prompts.
- `a` carries the typed line and nothing else. **Do not** re-attach diff comments.
- On a repo header `a` addresses the whole repo. The fan-out matches by cwd (see Shared rules) and excludes the daemon's own.
- A partial send keeps the draft and the refs that missed, and the retry targets only those. A refusal keeps the text and names its cause from `skips`. A merely busy session queues the line (see the queued-ask rule in `.claude/rules/cmux.md`).
- The async state hint (`rest_skip_reason`) **never** blocks the submit. `nudge_if_idle` is the sole authority.
- `A` is `a`'s fan-out aimed at one snoozed fold. Membership comes from `snoozed_paths` (see Shared rules). **Do not** pass a `pref_key`: snoozing silences the automatic nudge, never a typed line.

### Kicks

- Row-action kicks are repo-scoped (`_kick_slow(<row's repo>)`) except `z`. `s`, SIGUSR1, the interval and startup stay full-cycle.
- `z` kicks full-cycle, because `cycle_all` builds `ReviewFolds` only when `only_repo is None`. **Do not** build `folds` under `only_repo`: a bucket with no ref from the scoped repo is dissolved. **Do not** move the pass to the fast tick, which would read absent payloads as "no reviews left".

### Global keys, palette and header

- Global keys: `q`, `s` (in `GLOBAL_ORDER`, not `ROW_ACTIONS`) and the repo-scoped `h`. **Do not** give `action_show_output` a key back. **Do not** list sync in `COMMANDS` as well as binding it. Updates are brew's job (see Shared rules).
- "Feature guide" opens `open_url(FEATURE_GUIDE_URL)`. **Never** point it at a local path, since the wheel may not ship the file. "What's new" is `action_open_release_notes` to `RELEASE_NOTES_URL`. **Do not** pin either URL to a tag.
- `app._announce_upgrade` compares `version.upgraded_version()` against cockpit's own last run, with no network. **Do not** widen it into a version check. A first-ever run and an unresolvable `running_version()` stamp nothing.
- `ConfigCommands` implements `discover` as well as `search`, because the palette is empty until `discover()` fills it. **Do not** add an entry without a `discover` hit.
- `COMMANDS` order is the menu: in-app overlays, then `$EDITOR`, then the browser pair. **Do not** append to the end.
- `#header-repo` names the cursor row's repo, fed by `app._refresh_footer_caps`. The colour comes from a `_repo_color` map filled by `update_inventory`. **Never** call `load_config()` there. **Do not** add a Repo column or use `DataTable.fixed_rows`.
- `#header-repo` owns the one `1fr` slot, so segments right of it stay right-anchored. `test_the_countdowns_do_not_move_when_the_cursor_changes_repo` pins it. **Do not** add a second growing segment.
- `#header-brand` shows the running version, dim and linked. `brand_text` takes the URL as an argument, set from `RELEASE_NOTES_URL` onto the `version_url` reactive. **Do not** import the URL into the widget. **Do not** move the version into the menu.
- The trailing `≡ Menu` (`#header-menu`) is the palette's one visible entry point and is unconditional, because `ctrl+p` cannot come from `BINDINGS`. **Do not** move it into `FooterBar`. **Do not** print the key beside it. Override `link-color` and `link-style` in CSS, not `color`. Use a single-cell glyph, because `☰` measures two cells but draws one.
- The countdowns use a glyph in the bar and a word in the tooltip (`SLOW_GLYPH` / `FAST_GLYPH`). **Do not** put a glyph in the bar that the tooltip does not spell out.
- Footer keys explain themselves on hover through `TOOLTIPS`. **Do not** rebuild the footer as a widget per key.

### `h` parks a repo

`h` is the one repo-scoped key and the only user state that stops the daemon polling.

- One key, three meanings by cursor row: expand or collapse the hidden section, un-park a revealed repo, park the cursor row's repo. **Do not** add a second key for reveal.
- `on_click` on the hidden row **must** resolve the row from `event.style.meta`, never the cursor, because Textual runs it before the cursor moves.
- Key by resolved path in `$COCKPIT_HOME/hidden-repos.json` (`lib/hidden.py`), never the config `name`. It fails open.
- `cycle_all` filters a parked repo out, except when `only_repo` is set.
- Parking closes the repo's cmux workspaces (`_park_workspaces`), workspace-only, matched by cwd (see Shared rules). It spares the daemon's own and any not `workspace_is_idle`.
- Un-parking closes and respawns nothing, and parking never costs a fetch.
- A spawn into a parked repo un-parks it in `spawn.py::_unhide_spawn_target`, one gate for every mode, after the spawn, keyed off `main_worktree_path(wt)`. **Do not** move it into a per-mode branch. **Do not** key it on the worktree path.
- `n`'s repo picker keeps parked repos, sunk and dimmed. `_spawn_new` un-parks before launching, redundant with the gate so the row repaints at once. **Do not** filter parked repos out. **Do not** delete either half as duplication.
- Parked repos collapse into one trailing session-only row (`HIDDEN_ROW_KEY`). `h` shows in the footer only on a repo-reading row (`HEADER_CAP`). The binding stays live everywhere.

## The brief (`d`, "Day") — a diff baseline nothing else reads

`cockpit/lib/brief.py` keeps brief.json under `$COCKPIT_RUNTIME_DIR`. `cycle_all` calls `brief.record` on a full, non-dry cycle with the PR digest, the ticket states (`brief.ticket_states`) and a timestamp. On the first record of a new day, the previous `last` becomes `baseline`. `app._gather_brief` diffs `baseline` against the live payloads and hands `BriefScreen` finished rows.

- **Never** let a decision, cell, pill or send read brief.json. It is a diff baseline only.
- **Never** re-baseline on `d`. The baseline moves only on a day change, so the brief stays the same all day.
- `d` reads git (`git.log_since`) and transcripts (`transcript.turns_since`) on the keypress, in a `@work(thread=True)` worker. **Never** move either read onto a tick. **Never** fetch: `log_since` reads the `origin/HEAD` the last slow tick left.
- Session errors in Start here come from transcripts, never `actions.jsonl`.
- `d` holds `F`'s footer slot. `F` stays bound and footerless (`HIDDEN_ACTIONS`), because Start here lists failed spawns and `#header-failures` flags them.
- **Do not** record under `only_repo`. A scoped cycle is a keypress, not a tick.
- **Do not** auto-open it or add a send. It is pull-only.
- Isolate `brief.STATE_PATH` in `tests/conftest.py::_isolate_runtime_dir`, since it binds at import.
