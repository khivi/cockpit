# Sends and nudges — behavior spec

## The idle gate

- [send.one-line~2] On limux, given a message with a real newline or the
  two-character `\n` spelling, the typed send collapses it to one line. A
  plain message passes through untouched. On cmux the queued entry keeps the
  message whole.
- [idle-gate.needs-input~1] Given native `Needs input` and no `idle=` pill,
  `nudge_if_idle` refuses the send.
- [idle-gate.blocked~1] Given a `blocked=` pill, `nudge_if_idle` refuses the
  send with reason "awaiting permission", even alongside an `idle=` pill or
  native `Idle`. The fast-tick reassert writes no `idle=` pill over it.
- [idle-gate.reassert~2] Given any native state short of unambiguous `Idle`,
  the fast-tick reassert writes no pill. Given a ref with no native state, the
  reassert writes the pill only when two conditions hold. The transcript shows
  no tool call in flight. The screen confirms the bare composer. The screen
  alone is never evidence of rest.
- [idle-gate.pending-screen~1] Given a screen that shows any pending-choice
  marker in any letter case, the no-native-state reassert writes no pill. The
  markers include the permission, plan-approval, input-form and question-form
  prompts.
- [idle-gate.verdict~1] For every gate case, the verdict of
  `rest_skip_reason` matches whether `nudge_if_idle` would deliver. The display
  caller never disagrees with the decision.

## Delivery

- [deliver.enqueue~2] An entry is written atomically under the workspace's
  UUID, named by a nanosecond stamp and the writer's pid. It carries
  `wait_idle`, which holds the entry until the session is idle. A ref with no UUID queues
  nothing. A `--dry` nudge writes nothing.
- [deliver.surface-queue~1] A spawn on cmux queues its seed texts under
  `<workspace-uuid>/<surface-uuid>/` while the new workspace has one surface,
  else under the workspace's UUID. Pending, confirm and prune see both
  depths, and a key with `..`, an empty part or a third part is refused.
- [deliver.pending-gate~2] Given a ref holding an entry, or a spawn seed under one of its surfaces,
  `nudge_if_idle` refuses with "delivery pending" and writes no second entry.
- [deliver.confirm~2] `on_delivered` runs once the mod settles the entry
  `.done` before its expiry. It never runs for an expired entry the daemon pruned.
- [deliver.confirm-inflight~2] While the mod's `.sending` claim stands
  (the entry renamed), `on_delivered` does not run and `nudge_if_idle` still
  refuses the ref with "delivery pending".
- [deliver.confirm-stale-sending~2] A `.sending`, `.done` or `.failed` file
  older than `FAILED_MARKER_TTL` is pruned, and its `on_delivered` never runs.
  A stale `.sending` is a failed send.
- [deliver.confirm-failed~1] An entry the mod settled `.failed` is dropped
  without `on_delivered`, and the file is deleted.
- [deliver.no-mod~2] Given cmux or limux with no cockpit mod installed,
  nothing is queued, and a nudge is typed, as on `tool: none`.
- [deliver.no-mod-ask~1] Given cmux with no cockpit mod installed, a busy ask
  or broadcast is not queued. The TUI keeps the draft. Broadcast lists the
  workspace as skipped.
- [deliver.ttl~1] PR nudges and diff notes queue with 120s. Asks, broadcasts
  and seeds queue with 600s.
- [deliver.nudge-waits-idle~1] A queued nudge carries `wait_idle`, so the mod
  holds it until the session is idle. Follow-ups and seeds do not.
- [mod.deliver-once~3] The mod claims an entry by renaming it to
  `<entry>.sending` before it sends. It sends once. It sends nothing and
  writes no state file when the rename rejects.
- [mod.deliver-inflight~3] The mod renames `<entry>.sending` to
  `<entry>.done` once the send settles. A failed send renames it to
  `<entry>.failed`. Neither leaves a `.sending`.
- [mod.deliver-expiry~1] An expired entry is neither sent nor deleted by the
  mod. A fresh entry behind it is still sent.
- [mod.deliver-command~1] A `command` entry goes to `$.command.run` only while
  the session is idle. While it waits, nothing queued behind it is sent.
- [mod.deliver-ask-expiry~1] An `ask` entry is not submitted while the session is
  busy. It expires on its TTL like any entry.
- [mod.deliver-id~1] Given `COCKPIT_DELIVER_ID`, the mod polls that queue
  instead of `CMUX_WORKSPACE_ID`'s. Pills still key on `CMUX_WORKSPACE_ID`
  alone.
- [mod.deliver-surface~1] The mod polls `<CMUX_WORKSPACE_ID>/<CMUX_SURFACE_ID>`
  and the bare workspace queue. An entry under another surface's directory is
  left alone.
- [mod.deliver-seed~1] A spawn's queued `/color`, prefix command and body run
  in that order, each once. The body is submitted byte-identical, even while
  the prefix turn is busy.
- [mod.deliver-submit~1] A prompt the engine or a hook drops is a failed send:
  `<entry>.failed`, never delivered. A queued
  `/cockpit-diff apply` holds its claim until its prompt has entered.
- [mod.deliver-seed-wait~1] (untested: test engine hides submit wait) A seed
  prompt submits with `wait: false` and enters a running turn. An entry with
  `wait_idle` keeps the default and waits for idle.
- [mod.commands~1] Each `/cockpit-*` command runs only its own subcommand,
  with argv. Quotes, `;` and `$(...)` arrive as literal characters. Any other
  command passes to the engine untouched.
- [mod.commands-broadcast~1] `/cockpit-broadcast` passes its leading
  `--dry`, `--repo NAME` and `--worktree PATH` as flags, and everything after
  them as one message argument behind `--`.
- [mod.commands-clash~1] Given a command name Claude Code refuses to
  register, the mod skips that command. The band, the pills and the queue poll
  still start, and the other commands still register.
- [mod.commands-turn~2] `/cockpit-new` with a bare or valued `--context`
  (the value focuses the hand-over), and `/cockpit-diff apply`, submit a prompt instead of running the CLI. A queued
  `/cockpit-diff apply` reaches the mod's own handler.
- [mod.toast-transition~1] A change in the PR's CI (to failing), review
  (approved or changes requested) or state (merged or closed) shows one toast.
  A poll with no change shows none.
- [mod.toast-first-poll~1] The first poll after the session starts records the
  PR's state and shows no toast. A different PR number re-records the same way.
- [mod.toast-off~1] With `mod_toasts: false`, no toast shows.

## Mod pills

- [mod.state-busy~1] `cockpit mod state busy` clears `idle=` and `blocked=`.
- [mod.state-waiting~1] `cockpit mod state waiting` clears `idle=` and sets
  `blocked=`: `question` for `AskUserQuestion`, `plan` for `ExitPlanMode`,
  else `permission`.
- [mod.stop-idle~2] `cockpit mod stop` clears `blocked=` and sets `idle=`,
  whatever session crons or background tasks (subagent, workflow, shell) are
  running: a session parked at its prompt stays nudgeable.
- [mod.state-liveness~2] With no `CMUX_WORKSPACE_ID`, or one cmux no longer
  lists, no pill verb writes a pill and none retries.
- [mod.fast-skill-env~2] A `fast_skills` child runs without
  `CMUX_WORKSPACE_ID` or `COCKPIT_DELIVER_ID`. A `slow_skills` session keeps
  `CMUX_WORKSPACE_ID`.

## Automatic sends

- [diff-nudge.send~1] Given pending diff notes in a worktree, the fast tick
  sends `DIFF_COMMENTS_NUDGE` to that session through `nudge_if_idle` with no
  `pref_key`. Mute and snooze do not silence the send.
- [diff-nudge.scope~1] (untested: design rationale) The hand-over reaches only
  the session in the worktree that holds the notes. It never generalises into a
  fan-out.
- [ask-queue.queue~2] Given an `a` refusal that `rest_pending` reads as busy,
  the app queues the line past the gate with the ask TTL. It drops the draft.
  The toast names the gate's reason. A `parked` refusal queues nothing and keeps the
  draft.
- [ask-queue.fan-out~1] Given a header or snoozed-fold fan-out with busy
  sessions, the app queues the line for each busy ref. A queued ref leaves the
  retry set. Other misses stay in it.
- [orphan.no-nudge~1] Given a worktree with no PR, the orphan refresh applies
  its pills and sends nothing. No orphan nudge exists. No config key for one
  exists.

## Broadcast

- [broadcast.send~1] `cockpit broadcast` reaches each workspace through
  `nudge_if_idle` with `tag="broadcast"` and no `pref_key`. It has no send
  path, idle check, or cache cell of its own.
- [broadcast.repo~1] Given two bare-clone repos whose paths both end in
  `.bare`, `--repo .bare` resolves to neither. The path basename is not a
  second spelling of the name. An unknown name exits 2 and lists the configured
  repos.
- [broadcast.queue~2] Given `--worktree` and a busy session, broadcast queues
  the line past the gate for that worktree, with the ask TTL. It reports the line as queued, not
  skipped. A `parked` refusal queues nothing. A dry run queues nothing. The
  other scopes queue nothing.
- [broadcast.marker~2] Given a plain-text line, every fan-out (`cockpit
  broadcast`, `a` on a repo header, `A`) sends and queues it prefixed with
  `[broadcast: do not relay this message]` and a space. Given a line whose first non-space character
  is `/`, it is sent verbatim. Single-row `a` sends exactly what was typed.

## Nudge prefs, snooze and wake

- [nudge.unprompted-hold~1] Given `auto_prompt: false`, the slow tick
  sends no PR nudge to a worktree where Claude has never replied. After the
  first reply the nudge fires as before.
- [nudge-prefs.repo-key~1] Given prefs for the same PR number in two repos,
  deleting or snoozing one leaves the other's file and nudge decision
  untouched. Every key carries the nwo name of the repo.
- [nudge.restamp~1] Given `restamp_pref` for one PR, only that PR's snapshot
  and its own `pr-*` cells for its one worktree change. A sibling PR, a second
  worktree, and the daemon-derived cells on the same cwd stay byte-identical.
- [nudge.snooze-wake~1] Given a snooze whose `until` lies far in the past, it
  stays snoozed. A snooze waits on an event and never on the clock.
- [nudge.wake-signature~1] `wake_signature` takes exactly `total_from_others`
  and `review_decision`. A head oid cannot change it without becoming a
  parameter. Its output is sensitive to both parameters.
- [nudge.snooze-live~1] Given a cached PR payload older than GitHub's review
  state, a snooze records the live state. The next tick does not wake it. When
  gh cannot answer, the snapshot comes from the cached payload.
- [nudge.chain-snooze~1] Given `z` pressed on a chain member below the tip,
  the app writes the pref of every member with the direction of the pressed
  row. The write includes wake snapshots. Membership comes from the render's
  own record. The keypress never leaves a half-snoozed chain.
- [nudge-cli.split-chain~1] Given a bare `cockpit nudge snooze` on a branch
  stacked below an unsnoozed tip, the write stays per-PR. The warning names the
  tip that has to agree before the row moves.
- [nudge-cli.repaint~1] `cockpit nudge mute` and `unmute` re-stamp the current
  branch's PR snapshot for its worktree root and kick the daemon, as `snooze`
  and `wake` do. An `unmute` of an unmuted PR still re-stamps and kicks.

- [actions.log~2] Given a send, a gate refusal, a teardown or a spawn, one JSON
  line lands in `actions.jsonl` under the runtime dir. The line names the actor
  and the action, so a workspace the daemon opened differs from one `f` opened. A failed log write never fails the action, and nothing reads
  the log back.
