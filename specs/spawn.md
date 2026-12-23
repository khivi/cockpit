# Spawn and prompts — behavior spec

## Spawn

- [spawn.adopt-grace~1] Given an un-stat-able worktree path, its age reads as
  infinite. The worktree counts as old enough to adopt. A stat failure never
  silently mutes the callers. Both paths that attach a workspace to an existing
  worktree refuse a worktree younger than the grace.
- [spawn.held-elsewhere~1] Given a session from another open workspace whose
  newest transcript `cwd` is inside a worktree, no workspace attaches there. The skip
  line names the holding workspace's cwd. Once that workspace closes, the next
  cycle attaches as before. A sibling sharing the worktree's name prefix is
  never held.
- [spawn.held-elsewhere-own~1] Given a session rooted at the worktree itself,
  or a transcript older than the hold window, the worktree is not held.
- [spawn.held-elsewhere-unreadable~1] Given a projects dir that can't be
  listed, the hold check reads as "couldn't ask" and the spawn proceeds. A
  missing dir reads as no sessions.
- [spawn.context-flag~1] Given a bare `--context` with no text, the spawn
  exits 2 and names the flag. It creates nothing. The CLI never synthesizes its
  own context.
- [spawn.report-back~1] Given `cockpit new --report-back` inside a
  workspace, the seed ends with a "Reporting back" section. It names the
  caller's workspace cwd as cmux reports it. It gives the exact
  `cockpit broadcast --worktree` command. Without the flag, no seed names a
  reply address.
- [spawn.report-back-refused~1] Given `--report-back` outside a workspace, or
  with no `--context` and no `--` text, the spawn errors and creates nothing.
- [spawn.coworker-pr~1] Given the same failing-CI PR tracked once as mine and
  once as a coworker's, only mine is nudged. Pills and tracking are identical.
  The send gates on `PR.mine`.
- [spawn.picker-parked~1] Given a parked repo, the new-workspace picker still
  offers it. The picker sinks it below the live repos and labels it hidden.
  Picking it un-parks the repo on the same gesture.
- [spawn.plan-fallback~1] Given a source that no `(mode, provider)` pair
  matches, the fallback plan-only prompt carries the ref (`o/r#42`) in its
  Source slot. One such source is a GitHub issue URL with no ticket provider
  configured. The prompt never seeds a bare branch name.
- [spawn.failure-marker~1] Given a `--pr` spawn that exits non-zero, the child
  writes a marker keyed by repo and PR number. The marker carries the error and
  a failure count. A later success deletes it. A spawn without `--pr` writes
  none.
- [spawn.tui-failure~1] Given a spawn launched from the TUI that exits
  non-zero, the TUI shows an error toast naming the source and the child's
  error line. A spawn that succeeds shows no error toast. A spawn without
  `--pr` still writes no marker.
- [spawn.ghe-url~1] Given a PR, issue or Actions-run URL on a non-github.com
  host, `cockpit new` classifies it like its github.com twin. It routes to the
  configured repo whose origin is that `owner/name` on that host, and the
  Actions-run fetch states that host.
- [spawn.failure-payload~1] The slow tick folds the markers into one payload.
  The PR title comes from the list it already holds. A marker whose PR is
  closed or has a worktree is deleted. A repo that did not report keeps its
  markers. An unreadable marker directory writes nothing.
- [spawn.survives-upgrade~1] Given a brew upgrade that removed the running
  daemon's Cellar interpreter, a detached `cockpit new` still launches. Both the
  `n` spawn and the background PR spawn run the version-stable `opt/`
  interpreter with `-P`. They never run the startup Cellar path.
- [spawn.review-default~1] Given no configured review command, a coworker-PR
  seed leads with cockpit's packaged review prose. The seed never names a
  command cockpit does not ship.
- [spawn.seed-enter~1] Given a body the composer never echoes, delivery
  reports the failure. Delivery never submits the body. No Enter is ever
  pressed on an unconfirmed composer.
- [spawn.seed-budget~1] The same failed delivery re-types the body exactly
  once before giving up. The waiting lives in the echo polls. Polling answers a
  slow boot, never a third send.
- [spawn.seed-garbled~1] Given a submitted body that the session received
  altered, delivery reports it. The composer echo confirms only the body's
  first characters. Delivery reads loss past them from Claude Code's own
  transcript, never from the screen. Nothing is re-queued. An absent record is
  never read as corruption. A caller that passes no worktree forgoes the check.
- [spawn.seed-token~1] Given the installed `/cockpit-seed` template, delivery
  writes the body to a file and types only `/cockpit-seed <id>`. The body keeps
  its newlines. Without the template, or with an unwritable store, delivery
  types the body as before. A failed token delivery queues the token. The
  garble check compares the transcript with the body, never with the token.
- [spawn.seed-id~1] Given an id that `seed_bodies.write` did not mint,
  `cockpit seed` reads no file. A miss prints a reason, never an empty turn. A
  read never deletes the body.
- [spawn.session-color~1] Given a repo with a `sidebar_color` that has a
  Claude Code hue, a new session is sent `/color <hue>` before its task body.
  The command is typed, never wrapped in a `/cockpit-seed` token. A colour
  with no hue (Charcoal, or unset) sends nothing.
- [spawn.ticket-prompt~1] Given a repo that declares a Linear team key and no
  global `tickets` block at all, its bare ticket id still routes to it. The
  routing gate asks the matched candidates about their provider. It never asks
  the global block.
- [spawn.resume~1] Given a worktree that already holds a Claude Code
  conversation and no workspace, the daemon and `f` start the session with
  `claude --continue`. They seed no first-turn prompt and queue no seed marker.
  A worktree with no conversation spawns as before.
- [spawn.auto-prompt-off~3] Given `auto_prompt: false`, on a repo or at the
  top level, no session gets a prompt cockpit composed. This covers daemon
  spawns, the TUI's `f`, and `cockpit new` from a PR, a ticket or an Actions
  run. It covers coworker reviews too, which keep their untrusted-tree
  settings. Text the caller passes after `--` or in `--context`, and a
  `--skill`, still arrive. An unset key keeps every prompt.
- [spawn.no-prompt-flag~1] Given `cockpit new --pr N --no-prompt`, the session
  starts with no plan-only prompt. Text the caller passes after `--` still
  arrives. `--no-prompt` with `--review` or `--skill` exits 1 and creates
  nothing.
- [spawn.unhide~1] Given a spawn into a parked repo by any mode (`--pr`, an
  existing branch, a named branch, a ticket ref), one shared gate un-parks it.
  The gate keys on the resolved repo root. It never keys on the new worktree's
  own path.
- [spawn.review-mcp~1] Given a review launch (a coworker's or external PR
  head), the command carries `enableAllProjectMcpServers: false` as flag
  settings. A user-level auto-enable never starts a server the PR tree's own
  .mcp.json declares.
- [spawn.foreign-head~2] Given `cockpit new` on a PR head whose author is not
  the user, the launch loads only user settings, with or without `--review`. A
  login that cannot be resolved, or a `--pr` whose fetch failed, counts as
  someone else's. Branch mode with no open-PR answer asks about every PR on the
  head. `--cwd` and `--skill` ask about the checkout's branch; a non-git dir or
  detached head is not confined. Actions mode spawns on a fresh branch and is
  not asked.
- [spawn.orphan-trust~1] An orphan respawn and the TUI `f` fallback launch
  with no PR payload. Such a launch loads only user settings when any PR on its
  head is someone else's. A failed lookup, an unknown login or a detached head
  counts as someone else's. A trunk branch never does.
- [spawn.name-match-at-worktree~1] `cockpit new` attaches to an existing
  workspace by name only when that workspace sits at the target worktree. A
  same-named workspace elsewhere gets no prompt, and a fresh one is spawned. An
  unreadable workspace list counts as elsewhere.
- [spawn.attach-delivery-reported~1] Given an attach whose prompt delivery
  fails, queued or not, `cockpit new` warns that the prompt was not delivered
  and never prints the delivered note. The attach still exits 0.
- [spawn.related-pr-not-foreign~1] A spawn without `--pr` attaches an open
  PR found by head name only when that PR is not someone else's fork PR. A
  stranger's fork PR never seeds the session's prompt. An unknown login counts
  as someone else's.
- [spawn.deny-tools~1] Given `deny_tools` rules globally and on the repo, every
  claude launch carries their union as `permissions.deny` flag settings. A
  repo's list never drops a global rule. Every launch path must pass a deny
  list; there is no default.
- [spawn.opt-out~2] Given a `use_worktree: false` repo with an open PR that a
  default repo would spawn for, `_spawn_missing_workspaces` spawns nothing. It
  makes no background create, no PR workspace and no orphan workspace.

## Prompts

- [prompts.templates~1] Every packaged template renders with its declared
  slots and leaves no placeholder behind. A missing slot raises `KeyError`. It
  never survives as a stray brace.
- [prompts.split~1] (untested: design rationale) Templates carry only static
  prose and slots. Control flow lives in the Python builder. A `.txt` never
  carries control flow.
- [prompts.plan-untracked~1] Both plan-gate spellings tell the session to
  write `plan.md`. Both spellings carry the never-stage line.
- [spawn.plan-excluded~1] Every `cockpit new` writes a root-anchored `plan.md` line into the
  repo's local `info/exclude`, once. An untracked `plan.md` then counts as no
  uncommitted file, and the worktree removes without `--force`. A tracked
  `plan.md` is still guarded.
- [prompts.ticket-identity~1] Given a repo with a resolved ticket provider, the
  first-turn prompt states which tracker it files against. It states which
  team, project or board it files into. It names no credential env var.
- [prompts.ticket-scope-derived~1] The scope the prompt states comes off the
  provider strategy. It is never a `keys` read. A Trello repo scoped by its
  board states the board. A repo with no provider states nothing. A spawn that
  determined no repo at all states nothing.
- [prompts.ticket-mcp-server~1] Given a repo that declares an MCP server name,
  the first-turn prompt names that server. It never names the provider's
  connector generically. Given no server name, the prompt states the connector
  generically and names no server.
- [prompts.plan-unread~2] No tick, renderer or teardown depends on the plan
  artifact. Asserted structurally: no Python source under cockpit/ names it,
  except `cockpit/lib/git.py`, whose spawn-time ignore rule never reads it.
- [slack.no-preflight~2] No provider's spawn gates its fetch on probing for an
  MCP connector. Each provider prompt carries its own retry-then-STOP step.
  Asserted structurally: the Linear spawn path shells no `claude mcp list` at
  runtime. Tree-wide, the only source that shells it is the ticket check's own
  leaf. No spawn, tick or gate imports that leaf.
