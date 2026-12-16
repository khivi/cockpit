---
paths:
  - "cockpit/lib/{cmux,events,capabilities,diff_comments,action_log,nudges,nudge_cli,seed_bodies,seed_queue,ask_queue,transcript}.py"
  - "cockpit/{cockpit,diff,broadcast}.py"
  - "cockpit/hooks/**"
  - "cockpit/claude_commands/**"
---

# cmux, nudge and send rules

## `cmux events` is a doorbell — it wakes a tick, it is never state

`lib/events.py::watch_workspace_events` treats an event as a trigger only. It kicks the fast tick, which re-derives everything. Gate on `has_capability("events.v1")` plus `is_cmux()`. **Do not** feed an event into a decision, a cell, or the slow tick.

- Subscribe to `workspace.created` and `workspace.closed` only. `sidebar.metadata.*` and `workspace.renamed` make the daemon ring its own doorbell.
- Debounce in the app. An event during a fast tick sets `_events_pending`, and `_run_fast`'s `finally` kicks once more.
- The cursor file is cmux's resume bookmark. **Do not** grow it into inventory or route it through `cache.py`.
- `on_unmount` `killpg`s the child, because killing the leader leaves a grandchild holding the stdout pipe. Give up after `_MAX_FAST_EXITS` quick exits.

The one payload read is the sidebar X. `_closed_workspace` passes `workspace_id` and `cwd` to an optional `on_closed` callback. Nothing caches the payload.

- A raising `on_closed` handler is logged, not fatal.
- Filter cockpit's own closes, or parking a repo tears down every worktree in it. `_note_self_close` records the UUID before the close and lives in `cmux_close_workspace_best_effort`. **Do not** re-implement it per call site. Key by UUID, not cwd.
- Route the X to the refusing gate. **Do not** map it onto `C`. Refusals toast loudly. `quiet` suppresses only the missing-worktree toast.

## Nudge idle-gate: trust the `idle=` pill, NOT cmux's native `Needs input`

`nudge_if_idle` (`lib/cmux.py`) must tell "parked at prompt (safe to `send`)" from "awaiting a y/n permission (unsafe)". Native `claude_code=` has `Running`, `Idle` and the ambiguous `Needs input`, which fires for both.

- Block on native `Running`, then on the `blocked=` pill. The `PermissionRequest` hook sets it before the dialog shows, and `Stop`, `StopFailure`, `UserPromptSubmit` and the next finished tool call clear it. **Do not** source it from the Notification hook's permission_prompt matcher, which fires about six seconds late. Send only if the `idle=` pill is present or native is `Idle`. Re-assert a dropped pill under native `Idle`, with a verify+retry loop. **Never** simplify the gate to trust `Needs input`.
- `reassert_idle_pills` also runs on the fast tick, because native state vanishes on a cmux restart while the pill persists. It only writes pills, is `dry`-gated, and trusts `Running`/`Needs input` no more than the gate. **Do not** widen it into a second at-rest authority.
- A ref with no native state is covered by `_screen_signals_idle`, from two sources. Turn running? Ask the transcript (`lib/transcript.py::turn_in_flight`, only a definite `False` passes, union over every session at the cwd, cwd threaded in by the caller). **Do not** use the screen for that: `-- INSERT --` tracks composer focus, not turn state. Choice pending? Ask the screen: a marker (`Enter to select`, `Esc to cancel`, `to navigate`) refuses, `-- INSERT --` must be present, and the prompt line must be empty. It feeds only the self-heal, is cmux-only, and fails closed. **Do not** let the transcript reach the send gate: a running turn and a pending permission both look like one unanswered `tool_use`.
- The hook's liveness guard compares against `cmux workspace list --json`, which carries UUIDs. `cmux list-workspaces` prints only refs and names, so matching against it exits 0 for every session. **Do not** stub that listing with a `workspace:N` id.
- `_idle_skip_reason(status_lines)` is the one verdict, in the order `nudge_if_idle` applies. `rest_skip_reason(ref)` wraps it for display callers. **Do not** re-derive it at a call site.
- `cmux.one_line` collapses every message to one line inside `nudge_if_idle`, before the `dry` print, because `cmux send` turns newlines into Enter and submits a truncated prompt. **Do not** re-implement it per call site. This is why the `a` modal is an `Input`, never a `TextArea`.
- `cmux.deliver_followup` delivers a spawn's seeded body by keystroke and confirms it on screen before Enter, because `claude_code=` registers before Claude Code takes input. Retry until `_screen_shows` finds the body's leading characters. A body that never appears is reported, never submitted: giving up presses no Enter. Verification fails open when the screen is unreadable or the needle was already present. `_screen_shows` returns `None`, not `False`, when it cannot see. `_FOLLOWUP_SEND_ATTEMPTS` is 2, because a re-send whose predecessor landed stacks a second copy. **Do not** raise it for a slow spawn.
- The echo covers only the first `_FOLLOWUP_ECHO_PREFIX_CHARS`, so `_warn_if_body_garbled` re-checks the submitted body via `transcript.submitted_body`. It warns and does not `_queue_retry`, because a garbled body still reached the session. No matching record is never corruption. **Do not** widen the needle to the whole body. What drops bytes is still unidentified, so this makes the loss visible and does not prevent it.
- With the `/cockpit-seed` template installed, `deliver_followup` writes the body under `$COCKPIT_RUNTIME_DIR/seed-bodies/` (`lib/seed_bodies.py`) and types only `/cockpit-seed <id>`. **Do not** add a second token path at a call site. An absent template (a stat of the file) or unwritable store falls back to typing the body. A read never deletes. `write` prunes on `RETAIN_SECONDS`, past `seed_queue.STALE_SECONDS`. Validate the id before it names a file. The template carries no lead line.

## `cockpit diff` is the ONLY diff entry point — a CLI, because the daemon cannot be one

`cmux diff` defaults to the caller's own workspace and surface, which a daemon cannot supply, so the entry point is the `cockpit/diff.py` CLI. **Do not** add a TUI row key that pipes into `cmux diff`.

- `cmux.py::render_diff` has one caller. It names neither `--workspace` nor `--surface` and passes the environment untouched. **Do not** add a `workspace=`/`keep_surface=` pair.
- It takes exactly one of `patch=` (stdin, the only way to show a PR) or `source=` (cmux's `unstaged`/`staged`/`branch`/`last-turn`). **Do not** reimplement a git source, add an in-overlay renderer or add a `delta` dependency.
- Pass `--layout unified`, `--cwd` and the subprocess `cwd`. `"diff"` is in `_CMUX_ONLY_VERBS`. Comments stay local to cmux.
- `_move_diff_to_caller_pane` re-homes the viewer as a tab in the caller's pane. It resolves the caller, never a target, with one `tree` call. Every failure is silent and degrades to the split.
- `close_diff_viewers` recognises a viewer by the `cmux-diff-viewer://` scheme, never by title, and closes by UUID, only on `--ack`.
- Default to the PR diff. With no PR, fall back to a local diff and name the substitution. On a `MAIN_BRANCHES` branch use `--unstaged`, not `--branch`, which against `origin/HEAD` shows only unpushed commits. Key it on the branch, not a dirty tree.
- Use bare `gh pr diff`, so no daemon is needed. The cache supplies only the title's PR number (`find_pr_payload_for_cwd`). A source flag reaches no network.
- Read no cockpit config. Resolve with `git.worktree_root`. **Do not** route through `close.py::_resolve_target`.
- `--comments` prints `lib/diff_comments.py`'s pending notes and marks nothing. `--ack` calls `mark_delivered` and closes the tab. **Do not** merge them: acking on print loses a note when a turn dies. Offer both the worktree and `main_worktree_path` as roots. Nothing pending closes nothing.
- It writes nothing durable.

## The daemon makes exactly THREE automatic sends, and only one of them is a new message

The set is closed: the PR nudge (`cycle.py`, slow tick, `PR.nudge_issue`, silenced by `m`/`z` via `pref_key`), the diff-comment hand-over, and the seed retry (`cockpit.py::_drain_seed_queue`). Everything else is typed by the user or a session (`a`, `A`, `cockpit broadcast`) and passes no `pref_key`. A fourth must derive from an actionable defect the session can fix. Judge it by whether it originates with cockpit or finishes something the user started. The queued ask below is a retry of a typed line, not a fourth send.

- Queued ask (`lib/ask_queue.py`, `cockpit.py::_drain_ask_queue`): when `a`/`A` meets a session refused only as busy (`cmux.rest_pending`, never `parked`), queue the line and re-offer it through `nudge_if_idle` on the fast tick. Use its own directory, not the seed queue's, since both key on ref. Drain after the seed drain. The marker pins the cwd at enqueue and is dropped if the ref moved. A queued ref leaves the retry set (`_ask_misses`). The toast keeps the gate's reason. `STALE_SECONDS` is 600 and is correctness. A failed enqueue keeps the draft.
- Diff-comment hand-over (`cockpit.py::_nudge_diff_comments`): sends `DIFF_COMMENTS_NUDGE` through `nudge_if_idle` to the session in a worktree with pending notes. **Do not** give it a second send path or generalise it into a fan-out. Pass no `pref_key`, since a note the user wrote is not noise. Dedup on the comment-id set, not the worktree. Record only on an accepted send. Run after `reassert_idle_pills`. Gate `dry` through the gate's own `dry=`.
- Seed retry (`lib/seed_queue.py`): one durable JSON marker per workspace under `$COCKPIT_RUNTIME_DIR/seed-requests/`. Queue only where the body did not reach the composer, never on a failed Enter, which would type a second copy. `cmux.py::_queue_retry` is the one writer and always returns False. Key by ref, so a respawn supersedes. `STALE_SECONDS` is 300 and is correctness. **Do not** lengthen it. Drop a marker whose ref is not live. Retire only on an accepted send. Isolate `seed_queue.STATE_DIR` in `tests/conftest.py::_isolate_runtime_dir`, since it binds `COCKPIT_RUNTIME_DIR` at import.
- The 📝 column is a cue, never an input. Nothing reads the cell back. The same holds for ✋ (`session-wait`, the fast tick's copy of the `blocked=` value) and its ●/○ (`session-answer`, the newest `Completed` entry of `cmux list-notifications`). cmux owns read state. **Do not** mark a notification read from cockpit.

## `actions.jsonl` — an append-only log nothing reads back

`lib/action_log.py::record` appends one JSON line to `$COCKPIT_RUNTIME_DIR/actions.jsonl` for "why didn't it nudge me" and "who closed this". It is a log like `spawn.log`, not cache.

- **Never** read it back: no cell, pill, decision or TUI row. It is not inventory.
- Runtime dir, **not** `$COCKPIT_HOME`: a `ref` is machine-local and the home may be synced.
- Three choke points call it: `cmux.nudge_if_idle` (`send` or `skip` with the gate's reason, actor from `tag`), `teardown.teardown` and the spawn path (`cycle._bg_spawn_pr`, `spawn.py`). **Do not** add a call site per caller.
- Dry runs log nothing, because nothing happened.
- A `skip` logs only when its reason changes for that `(actor, ref)` (`_last_skip`), because the fast-tick drains re-offer a busy session every 30s. **Do not** drop the dedup: unchanged refusals rotate real sends out.
- It never raises (`OSError` is swallowed), one `O_APPEND` write per line, one `.1` rotation past `MAX_BYTES`.
- `session` is filled only when the caller already holds it. **Do not** look it up in the logger.

## `cockpit broadcast` reuses the nudge gate — no second send path, no cache cell

`cockpit/broadcast.py` is a one-shot gesture: no cell, pill or `pill_state`. **Do not** give it its own send path, idle check or cache cell. Extend `nudge_if_idle`.

- Under `--worktree`, a ref refused only as busy (`cmux.rest_pending`) goes to `ask_queue`, as `a` does. That is how one agent hands a line to a sibling's session. The wider scopes print skips and never queue, because the queue holds one marker per ref and a fan-out would overwrite a pending `a` line.

- `--repo` and `--worktree` filter the one loop. **Never** make either a second scope.
- `--repo` matches workspace cwds against the repo's own `worktrees()` via `_repo_paths` (cwd match, see Shared rules). Name the repo by `_repo_label`, casefolded. **Do not** accept the path basename, which is `.bare` for every bare clone. An unknown name exits 2 and lists the repos.
- The unscoped path reads no config, because broadcast reaches unmanaged workspaces.
- `--worktree` is an exact cwd match, not a prefix and not a single ref, since a `use_worktree: false` repo hosts several sessions at one cwd. A non-directory exits 2. It reads no config and excludes `--repo`.

## Nudge prefs are keyed per repo — a PR number alone is not an identity

`NudgePref` persists one JSON file per PR at `$COCKPIT_HOME/cache/nudges/<owner>_<name>__<number>.json`, keyed by the git `owner/name`, as the PR cache files are (`cache.repo_slug`, `RepoCycle.key`). Every entry point threads it, including `_resolve_row_pref` (via `_cache_repo_name`, not the config `name`) and `cockpit nudge`'s `_resolve_pr`, which exits 2 rather than fall back to a bare number.

- Keyed by number alone, two repos' PR #10 share a file: a mute silences both, and each cycle wakes the other's snooze. **Do not** add a call site that invents a key without a repo. **Do not** default `repo_name` to `""`.
- Keyed by the bare name, a fork and its upstream, or one name in two orgs, share files the same way. **Do not** key by `repo_nwo(...)[1]` alone.
- `load_pref` falls back to a bare-name `<name>__<number>.json`, then a legacy `<number>.json`, and never unlinks either, since several repos may read it. The slow tick drops bare-name PR snapshots (`drop_bare_name_pr_caches`) and rewrites them under the owner key.
- A worktree with no PR gets no pref and no nudge. `_refresh_orphan` applies pills only. **Do not** answer "an abandoned worktree should nag" with a send. Use a derived cell.

## Backend capability gate — probed once at startup, warns and degrades, never dies

`lib/capabilities.py` checks the backend is new enough on two axes: `REQUIRED_VERBS` (each mapped to the tier it disables) and `REQUIRED_CAPABILITIES`. Verbs are parsed from `cmux --help`. A parse miss warns.

- A missing `capabilities` verb is the too-old signal. Report it as its own warning, not as "no capabilities". An empty verb set warns about nothing.
- Warn, never die. **Do not** promote any of these to `sys.exit(2)`.
- Cache in `capabilities.probe`, never in `resolve_tool`, so tests can vary PATH and config.
- Probe in the daemon only, since `cockpit setup` may install the backend. Skip when the backend is not cmux.
- `has_capability(id)` gates features built on the baseline. Pair it with `is_cmux()`.
- Every entry names a tier cockpit has. **Do not** add one for a feature that does not exist.
- `workspace.groups.v1` is required because `workspace-group` is absent from `cmux --help`'s `Commands:` list. **Do not** add `workspace-group` to `REQUIRED_VERBS`. **Do not** narrow its capability. **Do not** write verb counts into prose. The map is `docs/cmux-surface-audit.md`, and its live half is `tests/e2e/test_cmux_surface.py`.
