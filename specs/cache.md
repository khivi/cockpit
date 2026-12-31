# Cache — behavior spec

Every bullet is one invariant a test claims by id (`@pytest.mark.covers("<id~rev>")`);
`(untested: …)` waives a bullet no test can assert. AGENTS.md holds the mechanism
and the rationale behind each rule.

- [inventory.derived~1] (untested: design rationale) The daemon re-derives
  inventory every cycle from `git worktree list` and the workspace list. It
  caches only network round-trips. No stored identity file exists.

- [cache.prune-closed~1] A full, live cycle deletes a repo's PR snapshots
  that are neither in the fetched PR list nor on a worktree branch. A failed fetch, a scoped cycle or a dry run
  deletes nothing, and another repo's snapshots are untouched.

## Flat cells

- [cache.flat-cells~2] Given two worktrees in different repos on the same
  branch label, the daemon writes their PR and base-distance cells. Each
  worktree reads back its own values. A key never collapses to the branch.
- [cache.cwd-key-unique~1] Given any set of distinct worktree paths, including
  `a-b` beside `a/b` and same-named branches in different repos, no worktree
  reads another's cells. Direct writes and the republish both keep them apart.
  Two paths that differ only in case never share a cell. A cell name never
  exceeds 255 bytes.
- [cache.no-worktree-no-cells~1] Given a PR snapshot stamped with no local
  worktree, the flat republish writes no cell for it. The republish still
  writes and serves the JSON snapshot.
- [cache.stale-stamp~2] Given a PR snapshot stamped with a worktree that now
  holds another branch, the flat republish writes none of its
  cells. It clears that worktree's PR cells when no snapshot for the branch
  it now holds is stamped there. `find_pr_payload_for_cwd` does not serve it.
  Given a stamped worktree absent from the republish's branch map, the
  republish keeps trusting its stamp.
- [cache.stamp-fallback~1] Given no snapshot stamped with a worktree for its
  branch, `find_pr_payload_for_cwd` serves an unstamped snapshot on that
  branch. It never serves a snapshot stamped with another worktree.
- [cache.root-before-lookup~2] Given a CLI run from a subdirectory of a
  worktree, the snapshot lookup resolves the worktree root first. It serves
  the snapshot stamped with that worktree and passes that root to the restamp.
- [cache.strip-control~2] Given a `pr-title` cell that carries its own OSC 8
  escape sequence, `read_text` returns it with no ESC byte. It returns one
  replacement character per control byte. The codepoint count stays the same.
  The tampering stays visible. `read_text` strips surrounding whitespace
  before it replaces control characters. A trailing newline never becomes
  U+FFFD. Given a cell that is not valid UTF-8, `read_text` returns U+FFFD in
  place of each bad byte and never raises.
- [cache.session-cells~2] No write of the six session-cell stems (`context`,
  `rate-limit-5h`, `model`, `permission-mode`, `transcript-path`, `cost`)
  appears anywhere in the daemon. `cockpit mod stash` is the sole writer. The
  daemon's one read of them is `cost-<sid>`.
- [cache.renderer-readonly~2] A field printer reads cells and nothing else. It
  reads no source state and writes no cache. Asserted structurally:
  `lib/footer.py` references no `subprocess` and no `atomic_write`. It
  imports nothing from `gh`. It touches nothing in `git.py` beyond the
  `GitStatusCounts` data type.
- [cache.repo-key-owner~1] PR snapshots and nudge prefs are keyed by
  `owner/name`. Two configured repos with one bare name never share, overwrite
  or prune each other's files, and a mute on one never silences the other. A
  pref from before the owner was in the key is still read and never deleted.
  A snapshot from before is dropped, as the next slow tick rewrites it.
- [cache.flat-dir-private~2] The flat cache dir is per user and mode 0700. A
  symlink in its place, or a dir owned by another user, is refused. A loose
  mode on the user's own dir is tightened. A cell file is mode 0600, and a link
  planted beside it is never followed.
- [cache.atomic-write~1] Given a write that fails before the rename, the tmp
  file is removed and the cell keeps its old content.
- [cache.snapshot-rank~1] Given several snapshots on one branch, the lookups
  and the republish serve an OPEN one over a MERGED or CLOSED one. A tie goes
  to the newer `updatedAt`, then the higher number. A junk number ranks as 0.
- [cache.reused-branch-clear~1] Given a worktree whose best snapshot is a
  reused-branch merge, the republish empties every PR cell for it. It keeps
  the JSON. Given an OPEN sibling on that branch, the republish serves it.
- [cache.legacy-cells~1] Given worktree cells under the pre-hash key, the first
  fast tick of a live run deletes them. It never deletes a session cell or a
  current-key cell.
- [cache.restamp-pref~1] `restamp_pref` rewrites the snapshot's `muted` and
  `snoozed` together. It publishes cells for the named worktree only, never by
  branch lookup. Given no snapshot, it writes nothing.

- [cache.session-answer~2] The fast tick writes each worktree's newest
  `Completed` notification body and its read state, matched by exact cwd.
  `Waiting` entries never count. A worktree with no answer gets "". Given an
  unreadable notification list or a backend other than cmux, the fast tick
  writes nothing.

## Claude settings

- [cache.cwd-safe-python~3] The mod's `COCKPIT_ARGV` runs the interpreter
  with `-P`. A `cockpit/` package in the cwd is never imported.
- [mod.install~1] `setup` appends the `opt/`-stable mod dir to
  `CLAUDE_CODE_PLUGIN_DIRS` once. It replaces a stale `/cockpit/mod` part and
  keeps every other part. It writes `COCKPIT_ARGV` as the pinned `-P` argv.
- [mod.install-guard~1] Given a malformed settings file, or a non-string
  `CLAUDE_CODE_PLUGIN_DIRS`, the install leaves the file byte-identical.
- [mod.teardown~1] `teardown` removes only cockpit's parts and
  `COCKPIT_ARGV`. A key left empty goes, and so does an empty `env`.
- [mod.migrate~2] Migration removes cockpit's command files, then its hooks
  and statusLine, then writes the mod entry. A command file is removed only
  when it matches a template cockpit shipped. The user's own hooks, statusLine
  and commands, and an edited cockpit command, survive.
- [mod.shims~1] `cockpit statusline`, `idle-pill` and `seed` exit 0 and write
  nothing.
- [preflight.claude-floor~1] A `claude` older than the floor, missing,
  timing out or printing garbage produces one warning and never an exit.

## Session cells

- [mod.stash~1] One usage JSON from the mod writes the `model`, `context`,
  `cost`, `rate-limit-5h`, `permission-mode` and `transcript-path` cells. A
  trailing `( ... )` or `[...]` on the model is stripped. A field the JSON
  lacks leaves its cell alone.
- [mod.restamp~1] A changed model, transcript path or session id is stashed
  once, on the next footer tick. An unchanged session stashes nothing there.
- [mod.footer~2] `cockpit mod footer` reads cells only, drops the fields
  `statusline_hide` lists, and prints two lines (session state, then the
  PR) with each field's icon and colour. Control characters from cell text
  never reach the footer; only the printers' own colour codes do. `short`
  and `action` stay plain.
- [mod.footer-action~1] `cockpit mod footer` sets `action` to the
  `pr-nudge` cell after a bell. It stays empty when the cell is empty.
- [footer.attention~1] The context and rate-limit fields print only from 70%
  (the highest window, for rate-limit), where their colour turns orange.
- [footer.repo-tint~1] The footer's repo name takes its repo's `sidebar_color`
  tint, the same one the TUI uses. The tag stays slate, and a repo with no
  `sidebar_color` prints its name in slate.

## Background tasks

- [cache.bg-tasks-count~2] Given a `Stop` payload, `cockpit mod stop` writes
  the running agent, shell and monitor counts to the session's `bg-tasks` cell.
- [cache.bg-tasks-empty~3] Given an empty `background_tasks` array or no
  running task, `cockpit mod stop` removes the cell. Given no array (a `StopFailure`), it
  leaves the cell unchanged.
- [cache.bg-tasks-no-sid~2] Given no session id, `cockpit mod stop` writes no cell and
  the printer renders empty. No unkeyed cell is shared across sessions.

## Worktree cost

- [wt-cost.gate~2] `cost_reporting_available` stays False while every session
  reports zero. It flips True on one real number. It consults no config field
  and no plan detection. A costless worktree renders blank, not `$0`.
- [wt-cost.slug~1] `/opt/dev/repo.wt` and `/opt/dev/repo-wt` resolve to one
  slug. The map has no inverse. The code walks it only forwards, from worktree
  path to directory.

## Atomic writes

- [config.tmp-suffix~2] Given two processes or two threads that atomically
  write the same config path, each temp file's name carries its own
  `os.getpid()` and thread id. The loser never lands its whole content under
  the winner's name.
- [config.write-through-link~1] Given a symlinked target, the atomic write
  updates the file the link points to. The link stays a link.
- [config.write-funnel~1] Every config write lands through the one pid-scoped
  writer. No call site reintroduces a fixed temp suffix. Asserted
  structurally: `os.replace` is called in exactly one function under
  cockpit/, `_atomic_write_text`. Sibling state dirs that repeat the pid-suffix
  pattern go through `Path.replace` instead.
