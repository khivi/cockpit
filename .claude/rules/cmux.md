---
paths:
  - "cockpit/lib/{cmux,events,capabilities,diff_comments,action_log,nudges,nudge_cli,deliver,transcript}.py"
  - "cockpit/{cockpit,diff,broadcast,mod_cmd}.py"
  - "cockpit/mod/**"
---

# cmux, nudge and send rules

## `cmux events` is a doorbell — it wakes a tick, it is never state

`lib/events.py::watch_workspace_events` only kicks the fast tick, which re-derives everything. Gate on `has_capability("events.v1")` plus `is_cmux()`. **Do not** feed an event into a decision, a cell, or the slow tick.

- Subscribe to `workspace.created` and `workspace.closed` only: `sidebar.metadata.*` and `workspace.renamed` make the daemon ring its own doorbell. Debounce in the app: an event during a fast tick sets `_events_pending`, and `_run_fast`'s `finally` kicks once more.
- **Do not** grow cmux's resume-bookmark cursor file into inventory or route it through `cache.py`.
- `on_unmount` `killpg`s the child, because killing the leader leaves a grandchild holding the stdout pipe. Give up after `_MAX_FAST_EXITS` quick exits.
- The one payload read is the sidebar X (`_closed_workspace` to an optional `on_closed`). Nothing caches it. A raising `on_closed` is logged, not fatal.
- Filter cockpit's own closes, or parking a repo tears down every worktree in it. `_note_self_close` records the UUID before the close and lives in `cmux_close_workspace_best_effort`. **Do not** re-implement it per call site. Key by UUID, not cwd.
- Route the X to the refusing gate. **Do not** map it onto `C`. Refusals toast loudly. `quiet` suppresses only the missing-worktree toast.

## Nudge idle-gate: trust the `idle=` pill, NOT cmux's native `Needs input`

`nudge_if_idle` (`lib/cmux.py`) must tell "parked at prompt (safe to `send`)" from "awaiting a y/n permission (unsafe)". Native `claude_code=` has `Running`, `Idle` and the ambiguous `Needs input`, which fires for both.

- Block on native `Running`, then on the `blocked=` pill. The mod's `classic.PermissionRequest` listener sets it (`cockpit mod state waiting`) before the dialog shows. The next busy `session.state` and `classic.Stop` clear it. **Do not** source it from a Notification hook's permission_prompt matcher, which fires about six seconds late. Send only if the `idle=` pill is present or native is `Idle`. Re-assert a dropped pill under native `Idle`, with a verify+retry loop. **Never** simplify the gate to trust `Needs input`.
- `reassert_idle_pills` also runs on the fast tick, because native state vanishes on a cmux restart while the pill persists. It only writes pills, is `dry`-gated, and trusts `Running`/`Needs input` no more than the gate. **Do not** widen it into a second at-rest authority.
- A ref with no native state is covered by `_screen_signals_idle`. Turn running: ask the transcript (`lib/transcript.py::turn_in_flight`, only a definite `False` passes, union over every session at the cwd, cwd threaded in by the caller). **Do not** use the screen for that, because `-- INSERT --` tracks composer focus, not turn state. Choice pending: ask the screen (a marker (`Enter to select`, `Esc to cancel`, `to navigate`) refuses, `-- INSERT --` must be present, the prompt line must be empty). It feeds only the self-heal, is cmux-only, and fails closed. **Do not** let the transcript reach the send gate: a running turn and a pending permission both look like one unanswered `tool_use`.
- Every `cockpit mod` pill verb needs `CMUX_WORKSPACE_ID` and writes nothing without it. A `fast_skills` child runs with it stripped, or its mod would write the daemon workspace's pills. A `slow_skills` session keeps it.
- `_idle_skip_reason(status_lines)` is the one verdict, in the order `nudge_if_idle` applies. `rest_skip_reason(ref)` wraps it for display callers. **Do not** re-derive it at a call site.
- `cmux.one_line` runs inside `nudge_if_idle` on the typed (limux) path and in the `dry` print, because `cmux send` turns newlines into Enter and submits a truncated prompt. A queued cmux entry keeps the text whole. **Do not** re-implement it per call site. The `a` modal stays an `Input`, never a `TextArea`.

## Delivery to a cmux session goes through the mod's queue — never `cmux send`

`cmux send` races Claude Code's input readiness: `claude_code=` registers before the composer takes input, so typed text can land half-typed or not at all. On cmux, every send is a file the cockpit mod submits from inside the session.

- `lib/deliver.py::enqueue` writes `$COCKPIT_RUNTIME_DIR/deliver/<workspace-uuid>/<ns>-<pid>.json`. Key by the workspace UUID (`cmux.workspace_uuid`), never the ref, because cmux reuses refs. A ref with no UUID queues nothing.
- The mod polls only its own workspace's directory, one entry per tick. It removes an entry *before* submitting it, so a crash drops a line rather than doubling it. **Do not** reorder that.
- The mod runs a `/`-text entry through `$.command.run` and, like any `wait_idle` entry, waits for idle first, since a busy `command.run` is unprobed. Prompts go through `$.prompt.submit`, which queues behind a running turn.
- The daemon learns of a delivery only by the file going: `deliver.confirm` (fast tick) runs the entry's `on_delivered`, unless the mod settled it `<entry>.failed` because its send threw. One state file per entry: the mod renames `<entry>` to `.sending` (the claim, one poll wins the rename; confirm waits while it stands, since a submit can wait out a turn), then to `.done` or `.failed`, and confirm deletes the terminal file. A stale `.sending`, `.done` or `.failed` is pruned by mtime and its callback dropped. `on_delivered` lives in daemon memory, so a restart before pickup can repeat a nudge. Record a send there, never on enqueue. `deliver.prune_expired` drops an entry past `expires_at` (`NUDGE_TTL`, `ASK_TTL`), and the mod skips one too.
- A cmux spawn (`launch_deliver_id`) queues its seeds under `<workspace-uuid>/<surface-uuid>/` while the new workspace has one surface (`surface.list`), else the bare workspace dir. The mod polls its own `<CMUX_WORKSPACE_ID>/<CMUX_SURFACE_ID>` dir plus the bare one. **Every other send** (nudges, asks, broadcast, `--worktree` hand-offs) lands in the workspace-shared queue, which any interactive session in that workspace may claim: the daemon cannot tell which of two split surfaces a worktree-targeted send means, because cmux status is per workspace and both report the same cwd. **Do not** key those on a guessed surface. `deliver._valid_uuid` allows at most `<workspace>/<surface>`.
- `nudge_if_idle` refuses a ref that still holds an entry or a `.sending` marker (`deliver.pending`, "delivery pending"), so a 30s tick never stacks a second nudge behind an unsent one.
- `deliver_followup` (spawn seeds, slow skills) and `set_session_color` queue with no idle check. Off cmux they type with `one_line`, unless the caller passes a `deliver_id`.
- A new cmux or limux session launches with no prompt (`cmux.split_for_launch`) and queues `/color`, `prompt_prefix`, body in that order. **Do not** put the prefix back on the launch: `/color` would wait out its turn, and a turn past `ASK_TTL` expires the body. `tool: none` keeps the launch argument. A cmux or limux machine with no mod entry (`config.mod_installed`) refuses every spawn (`cmux.mod_missing_for_spawn`: `cockpit new` exits 2 before it creates anything, the daemon skips silently after `watch`'s one startup warning; the TUI `w` key warns), because a typed seed into a cold composer is dropped silently. **Do not** add a typed spawn fallback. Nudges, asks and broadcast keep the typed path.
- limux may set no `CMUX_WORKSPACE_ID`, so a limux spawn keys its queue on a fresh uuid4 that its launch command exports as `COCKPIT_DELIVER_ID` (`cmux.DELIVER_ID_ENV`). The mod polls that queue when set, plus `LIMUX_WORKSPACE_ID`, and pills still key on `CMUX_WORKSPACE_ID` alone. A limux `workspace:<uuid>` ref carries that same uuid, so `deliver_followup` queues under it when the mod is installed. **Never** store a ref-to-id mapping: nudges, `a`/`A` and broadcast to a limux session stay typed. A `fast_skills` child strips it with `CMUX_WORKSPACE_ID`.
- Isolate `deliver.STATE_DIR` in `tests/conftest.py::_isolate_runtime_dir`, since it binds `COCKPIT_RUNTIME_DIR` at import.

## `cockpit diff` is the ONLY diff entry point — a CLI, because the daemon cannot be one

`cmux diff` defaults to the caller's own workspace and surface, which a daemon cannot supply. **Do not** add a TUI row key that pipes into `cmux diff`.

- **Do not** give `cmux.py::render_diff` a `workspace=`/`keep_surface=` pair: it has one caller and names neither `--workspace` nor `--surface` and passes the environment untouched.
- It takes exactly one of `patch=` (stdin, the only way to show a PR) or `source=` (cmux's `unstaged`/`staged`/`branch`/`last-turn`). **Do not** reimplement a git source, add an in-overlay renderer or add a `delta` dependency.
- Pass `--layout unified`, `--cwd` and the subprocess `cwd`. `"diff"` is in `_CMUX_ONLY_VERBS`. Comments stay local to cmux.
- `_move_diff_to_caller_pane` re-homes the viewer as a tab in the caller's pane. It resolves the caller (never a target) with one `tree` call. Every failure is silent and degrades to the split.
- `close_diff_viewers` recognises a viewer by the `cmux-diff-viewer://` scheme, never by title, and closes by UUID, only on `--ack`.
- Default to the PR diff. With no PR, fall back to a local diff and name the substitution. On a `MAIN_BRANCHES` branch use `--unstaged`, not `--branch`, which against `origin/HEAD` shows only unpushed commits. Key it on the branch, not a dirty tree.
- Use bare `gh pr diff`, so no daemon is needed. The cache supplies only the title's PR number (`find_pr_payload_for_cwd`). A source flag reaches no network.
- Read no cockpit config. Resolve with `git.worktree_root`. **Do not** route through `close.py::_resolve_target`.
- `--comments` prints `lib/diff_comments.py`'s pending notes and marks nothing. `--ack` calls `mark_delivered` and closes the tab. **Do not** merge them: acking on print loses a note when a turn dies. Offer both the worktree and `main_worktree_path` as roots. Nothing pending closes nothing.
- It writes nothing durable.

## The daemon makes exactly TWO automatic sends

The set is closed: the PR nudge (`cycle.py`, slow tick, `PR.nudge_issue`, silenced by `m`/`z` via `pref_key`) and the diff-comment hand-over. A spawn's seeded body finishes the spawn the user or a ticket started and is not a send. Everything else is typed by the user or a session (`a`, `A`, `cockpit broadcast`) and passes no `pref_key`. A third must derive from an actionable defect the session can fix, and originate with cockpit or finish something the user started. The queued ask defers a typed line and is not a third send.

- Queued ask (`cmux.queue_delivery`): when `a`/`A` meets a session refused only as busy (`cmux.rest_pending`, never `parked`), queue the line past the gate with `ASK_TTL`. A queued ref leaves the retry set (`_ask_misses`). The toast keeps the gate's reason. A failed enqueue keeps the draft.
- Diff-comment hand-over (`cockpit.py::_nudge_diff_comments`): sends `DIFF_COMMENTS_NUDGE` through `nudge_if_idle`. **Do not** give it a second send path or generalise it into a fan-out. Pass no `pref_key`, since a note the user wrote is not noise. Dedup on the comment-id set, not the worktree. Record only in `on_delivered`, once the mod took the entry. Run after `reassert_idle_pills`. Gate `dry` through the gate's own `dry=`.
- The 📝 column, ✋ (`session-wait`, the fast tick's copy of `blocked=`) and ●/○ (`session-answer`, the newest `Completed` entry of `cmux list-notifications`) are cues, never inputs: nothing reads the cell back. cmux owns read state. **Do not** mark a notification read from cockpit.

## `actions.jsonl` — an append-only log nothing reads back

`lib/action_log.py::record` appends one JSON line to `$COCKPIT_RUNTIME_DIR/actions.jsonl`. It is a log like `spawn.log`, not cache.

- **Never** read it back: no cell, pill, decision or TUI row. It is not inventory.
- Dry runs log nothing.
- Runtime dir, **not** `$COCKPIT_HOME`: a `ref` is machine-local and the home may be synced.
- Three choke points call it: `cmux.nudge_if_idle` (actor from `tag`), `teardown.teardown` and the spawn path (`cycle._bg_spawn_pr`, `spawn.py`). **Do not** add a call site per caller.
- A `skip` logs only when its reason changes for that `(actor, ref)` (`_last_skip`), because the fast tick re-offers a busy session every 30s. **Do not** drop the dedup: unchanged refusals rotate real sends out.
- It never raises: `OSError` is swallowed. One `O_APPEND` write per line, one `.1` rotation past `MAX_BYTES`.
- **Do not** look up `session` in the logger. Fill it only when the caller holds it.

## `cockpit broadcast` reuses the nudge gate — no second send path, no cache cell

`cockpit/broadcast.py` is a one-shot gesture. **Do not** give it its own send path, idle check, cell or `pill_state`. Extend `nudge_if_idle` for gating. The fan-out marker is the exception: the fan-out callers (`broadcast.py`, the TUI's `_fan_out_ask`) apply `cmux.fan_out_text`. **Never** move it into `nudge_if_idle`, which would mark the daemon's sends and single-row `a`.

- `--repo` and `--worktree` filter the one loop. **Never** make either a second scope.
- Only `--worktree` queues a ref refused as busy (`cmux.rest_pending`) through `cmux.queue_delivery` (how one agent hands a line to a sibling's session). A wider fan-out queues nothing, so one broadcast cannot pile a line behind every busy session.
- `--repo` matches workspace cwds against the repo's own `worktrees()` via `_repo_paths`. Name the repo by `_repo_label`, casefolded. An unknown name exits 2 and lists the repos. **Do not** accept the path basename, which is `.bare` for every bare clone.
- `--worktree` is an exact cwd match, not a prefix and not a single ref, since a `use_worktree: false` repo hosts several sessions at one cwd. A non-directory exits 2, and it excludes `--repo`. Neither scope, nor the unscoped path, reads config, because broadcast reaches unmanaged workspaces.

## Nudge prefs are keyed per repo — a PR number alone is not an identity

`NudgePref` persists one JSON file per PR at `$COCKPIT_HOME/cache/nudges/<owner>_<name>__<number>.json`, keyed by the git `owner/name` as the PR cache files are (`cache.repo_slug`, `RepoCycle.key`). Every entry point threads it, including `_resolve_row_pref` (via `_cache_repo_name`, not the config `name`) and `cockpit nudge`'s `_resolve_pr`, which exits 2 rather than fall back to a bare number.

- Keyed by number alone, two repos' PR #10 share a file: a mute silences both, and each cycle wakes the other's snooze. **Do not** add a call site that invents a key without a repo. **Do not** default `repo_name` to `""`.
- A bare name collides for a fork and its upstream, or one name in two orgs. **Do not** key by `repo_nwo(...)[1]` alone.
- `load_pref` falls back to a bare-name `<name>__<number>.json`, then a legacy `<number>.json`, and never unlinks either, since several repos may read it. The slow tick drops bare-name PR snapshots (`drop_bare_name_pr_caches`) and rewrites them under the owner key.
- A worktree with no PR gets no pref and no nudge. `_refresh_orphan` applies pills only. **Do not** answer "an abandoned worktree should nag" with a send. Use a derived cell.

## Backend capability gate — probed once at startup, warns and degrades, never dies

`lib/capabilities.py` checks two axes: `REQUIRED_VERBS` (each mapped to the tier it disables, parsed from `cmux --help`, where a parse miss warns) and `REQUIRED_CAPABILITIES`.

- A missing `capabilities` verb is the too-old signal: its own warning, not "no capabilities". An empty verb set warns about nothing.
- Warn, never die. **Do not** promote any of these to `sys.exit(2)`.
- Cache in `capabilities.probe`, never in `resolve_tool`, so tests can vary PATH and config.
- Probe in the daemon only, since `cockpit setup` may install the backend. Skip when the backend is not cmux.
- `has_capability(id)` gates features built on the baseline. Pair it with `is_cmux()`.
- **Do not** add an entry for a feature that does not exist.
- `workspace.groups.v1` is required because `workspace-group` is absent from `cmux --help`'s `Commands:` list. **Do not** add `workspace-group` to `REQUIRED_VERBS`. **Do not** narrow its capability. **Do not** write verb counts into prose. The map is `docs/cmux-surface-audit.md`, and its live half is `tests/e2e/test_cmux_surface.py`.
