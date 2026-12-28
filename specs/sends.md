# Sends and nudges — behavior spec

## The idle gate

- [send.one-line~1] Given a message with a real newline or the two-character
  `\n` spelling, the send path collapses it to one line before the send. A
  plain message passes through untouched.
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
- [idle-pill.liveness~1] Given `CMUX_WORKSPACE_ID` absent from the id-carrying
  workspace listing, the hook exits silently. A mere prefix of a live id counts
  as absent. A live id passes through to the pill write.
- [idle-pill.blocked~1] Given the `blocked` phase, the hook sets `blocked=`
  and clears `idle=`. The `prompt` and `stop` phases clear `blocked=`. The
  `blocked` phase prints nothing to stdout.
- [idle-pill.blocked-reason~1] The `blocked=` value names the dialog:
  `question` for `AskUserQuestion`, `plan` for `ExitPlanMode`, else
  `permission`, including an unparsable payload.
- [idle-pill.resume~1] The `resume` phase clears `blocked=` when it is up and
  writes nothing when it is not. It never touches `idle=`.
- [idle-pill.background~1] Given a `Stop` payload with a running `subagent` or
  `workflow` background task, the hook clears `idle=`. A running `shell` task
  or a finished task does not stop the pill write.
- [idle-pill.builtin~1] Given a `prompt` payload whose first word is a built-in
  slash command that runs no model turn, the hook leaves `idle=` and `blocked=`
  in place. Any other prompt, including a custom `/command`, clears both.
- [idle-pill.isolated-python~1] Run from a cwd holding a planted json module, no phase
  of the hook imports it. The hook's Python helpers ignore the cwd.

## Automatic sends

- [diff-nudge.send~1] Given pending diff notes in a worktree, the fast tick
  sends `DIFF_COMMENTS_NUDGE` to that session through `nudge_if_idle` with no
  `pref_key`. Mute and snooze do not silence the send.
- [diff-nudge.scope~1] (untested: design rationale) The hand-over reaches only
  the session in the worktree that holds the notes. It never generalises into a
  fan-out.
- [seed-queue.stale~1] Given a queued seed body older than `STALE_SECONDS`,
  the prune drops it unsent. A fresh marker survives.
- [ask-queue.queue~1] Given an `a` refusal that `rest_pending` reads as busy,
  the app queues the line for that workspace and drops the draft. The toast
  names the gate's reason. A `parked` refusal queues nothing and keeps the
  draft.
- [ask-queue.fan-out~1] Given a header or snoozed-fold fan-out with busy
  sessions, the app queues the line for each busy ref. A queued ref leaves the
  retry set. Other misses stay in it.
- [ask-queue.deliver~1] Given a queued line, the fast tick sends it through
  `nudge_if_idle` with no `pref_key`. An accepted send retires the marker. A
  refused or dry send keeps it.
- [ask-queue.ref-moved~1] Given a queued line whose ref is gone or now sits at
  a different cwd, the drain drops the line unsent.
- [ask-queue.separate~1] Given a pending seed body and a queued line for the
  same ref, each queue keeps its own marker.
- [ask-queue.stale~1] Given a queued line older than `ask_queue.STALE_SECONDS`,
  the prune drops it unsent. A fresh marker survives.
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
- [broadcast.queue~1] Given `--worktree` and a busy session, broadcast queues
  the line in `ask_queue` for that worktree. It reports the line as queued, not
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
