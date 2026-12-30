# Plan: cockpit mod follow-ups (backlog)

Two follow-ups left after the mod PR. Toasts shipped in that PR. The `/cockpit-new`
row, the pane, the PR system-prompt section and native hand-off were dropped. One `feat` PR per section.

API facts are from the type declarations
(`https://raw.githubusercontent.com/anthropics/claude-code/main/mods/types/claude-code.d.ts`,
cited `d.ts:<line>`). Neither section is probed yet; each lists its probe.

The mod rules still hold:

- The mod holds no cockpit logic.
- Every hook runs `$COCKPIT_ARGV mod <verb>` with an argv list.
- `cache.py` is the only cell writer; verbs read cells and git only.

## 1. Session worktrees in cockpit's layout (`vcs.isolate`, `vcs.status`, `vcs.release`)

**Goal**: when the session itself moves into a worktree (`EnterWorktree`, `--worktree <name>`),
the worktree is made the way `cockpit new` makes it. That means a sibling of `.bare`, a branch
with the repo's prefix, and visible to the daemon. Today Claude makes it under
`.claude/worktrees/`, which the user's own rule forbids and cockpit never sees.

**Scope: sessions only.**

- `vcs.isolate` fires for subagents too (`for: 'agent' | 'session'`, `d.ts:23934-23960`).
- A subagent worktree in cockpit's layout would carry the user's branch prefix. The daemon's
  orphan path then gives it a cmux workspace and a session (`_spawn_missing_workspaces` path 4,
  `cockpit/orchestrators/cycle.py:2570-2596`).
- So `for: 'agent'` passes through with `next(e)`, and subagents keep Claude's default.

**Claim rule**: claim only when `from` is inside a repo in cockpit's config with
`use_worktree: true`. Otherwise call `next(e)`. This follows the d.ts "nearest system holding
`from`" guidance (`d.ts:6631-6633`).

**Owning the copy**: once the mod answers `{ path, vcs }`, the engine runs no version control
there. It asks the mod's `vcs.status` and `vcs.release` instead (`d.ts:6625-6630`). Hooks:

- `vcs.isolate` runs `mod isolate --from <from> --name <name> --base <fresh|head>`. That reuses
  `cockpit new`'s worktree step without the workspace step, and prints
  `{path, branch, revision}`. The answer is `{ path, vcs: "cockpit", branch, revision }`.
  - The same `name` twice returns the same path (`d.ts` "isolate twice with one name is the same
    copy").
  - A failure returns `{ deny: stderr }`.
- `vcs.status` (matcher `{ vcs: "cockpit" }`) runs `mod vcs-status --path <path> --since <rev>`.
  It reports git's porcelain status plus commits since `revision`, in the d.ts status shape, and
  everything removing the folder would lose (`d.ts:6779-6781`).
- `vcs.release` (matcher `{ vcs: "cockpit" }`) runs `mod release --path <path> --name <name>`,
  passing `--discard` when `isDiscard`. It removes the worktree only when it's clean, or when
  `--discard` is given. Releasing a copy that's already gone succeeds.
  - The branch stays: cockpit's `close` owns branch deletion and PR checks.

**Daemon interplay**: cmux's workspace cwd does not follow a session's move, so path matching
alone would read the new worktree as workspace-less. The orphan path already guards this case:
`_held_elsewhere` (`cockpit/orchestrators/cycle.py:2450`, called at `:2584`) skips a worktree
that a session in another open workspace has moved into, via `transcript.held_by`. No daemon
change is planned. Open question 1 checks that the guard sees an `EnterWorktree` move. Bullet
`isolate.daemon-no-dup~1` (P) pins it: after an `EnterWorktree` move recorded in the transcript,
a dry cycle spawns no workspace for the new worktree.

**Bullets**:

- `isolate.session-only~1` (J) `for: 'agent'` always reaches `next(e)`.
- `isolate.claim~1` (P) `mod isolate` claims only for a configured `use_worktree` repo, and
  makes the sibling path and the prefixed branch.
- `isolate.idempotent~1` (P) a second call with one name returns the same path.
- `isolate.release-clean~1` (P) `mod release` keeps a dirty copy unless given `--discard`, and
  never deletes the branch.
- `isolate.status-loss~1` (P) `mod vcs-status` reports uncommitted files and unpushed commits.

**Probe first**: run `EnterWorktree` in a scratch repo with a stub mod that returns a
pre-made path. Confirm that `session.start` follows the move and that `vcs.release` fires at
`ExitWorktree`.

## 2. Autocomplete for `/cockpit-*` arguments

A `prompt.autocomplete` hook (`d.ts:13175-13230`) answers only when `text` starts with
`/cockpit-new`, `/cockpit-close` or `/cockpit-nudge`:

| After | Suggests | Source |
| :- | :- | :- |
| `/cockpit-new --pr` | open PR numbers with titles | PR snapshots on disk |
| `/cockpit-new --repo`, `/cockpit-broadcast --repo` | configured repo names | config |
| `/cockpit-close` | this repo's worktree names | `git worktree list` |
| `/cockpit-nudge` | mute, unmute, snooze, wake, clear | the parser |

- One `mod complete --line <text> --cursor <n>` verb prints the suggestions. The mod caches it
  for 10s, because the hook runs on every keystroke.
- Bullets:
  - `complete.scope~1` (J) other prompts get no suggestions, and the verb isn't spawned.
  - `complete.sources~1` (P) each row of the table comes from its named source.
  - `complete.cache~1` (J) repeated keystrokes within 10s spawn one process.

## Open questions

1. **Section 1**: does `read_sessions()` / `transcript.held_by` record an `EnterWorktree` move,
   so `_held_elsewhere` covers it? Probe: move a scratch session with `EnterWorktree`, then run
   one dry cycle and confirm no orphan spawn. If the transcript doesn't record it, section 1
   needs a daemon-side fix before it ships.
2. **Both sections**: where does the d.ts on `main` differ from the floor version? Each
   section's probe runs on the floor before its build.

## Blast radius

**Changed contract**: the mod gains session-worktree ownership and autocomplete. New
`cockpit mod` verbs: `isolate`, `vcs-status`, `release`, `complete`.

**Risks**:

- **A session worktree the daemon misreads as an orphan** would get a duplicate workspace.
  `_held_elsewhere` (`cockpit/orchestrators/cycle.py:2450`, `:2584`) should prevent it. Open
  question 1 probes that; unproven.
- **Per-keystroke `prompt.autocomplete`** is scoped to `/cockpit-*` prefixes and cached for 10s.
