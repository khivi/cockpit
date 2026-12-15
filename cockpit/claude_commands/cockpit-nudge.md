---
description: "Inspect or change cockpit's nudge mutes/snoozes for a PR (mute, unmute, snooze, wake, list, status, forget, lock, unlock)."
argument-hint: "mute|unmute|snooze|wake|list|status|forget|lock|unlock [pr] [--until 2h] [--reason ...]"
allowed-tools: Bash(cockpit nudge:*)
disable-model-invocation: true
---

Invoke the Bash tool with this exact command, then paste its stdout verbatim:

```bash
cockpit nudge $ARGUMENTS
```

Pass every token as typed except a `--reason` value, which is free text: put
it in single quotes, each embedded `'` written as `'\''`
(`--reason 'waiting on the reviewer'\''s call'`).

Prefs persist as one JSON file per PR under
`~/.config/cockpit/cache/nudges/<repo>__<number>.json`. They are keyed **per
repo**, so run this inside the repo's checkout: the PR number can be passed
explicitly but the repo never can, and an unresolvable repo exits 2 rather
than guessing.

Reference (see `cockpit nudge --help` for the full list):

- `mute [pr] [--until 30m|2h|7d|1w] [--reason ...]` — silence all nudges for a
  PR. Without `--until` the mute is indefinite.
- `unmute [pr]` — resume nudges.
- `snooze [pr]` — silence nudges until the PR changes (new comment, review, or
  actionable issue). Clears any mute. Running it again re-arms the wake
  snapshots and repaints the row.
- `wake [pr]` — clear a snooze early.
- `list` — show currently muted PRs.
- `status [pr]` — show mute / snooze / last-nudge state for one PR.
- `forget [pr]` — delete the PR's nudge file, clearing the rate-limit timer
  along with the mute.
- `lock [--reason ...]` / `unlock` — `git worktree lock`/`unlock` the cwd's
  worktree. A locked worktree shows 🔒 and close refuses it. Takes no PR.

`pr` defaults to the current branch's PR; when it can't be inferred, pass the
number. The TUI's `m` (mute) and `z` (snooze) cover the same prefs on the
cursor row — this is the shell route, and the only one offering `list`,
`status` and `forget`. Run it from inside the PR's worktree: `snooze`/`wake`
read the cached PR snapshot for the cwd to build the wake signature.

Unlike `z`, these are per-PR: on a stacked PR they write only the number you
named and then name the chain's tip, whose snooze is what actually folds the
row on both surfaces.
