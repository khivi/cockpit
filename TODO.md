# TODO

## Open

- **Split `spawn.py::_run`.** It is one 465-line function, so every spawn change
  edits it. Needs its own plan: map its phases and the state each hands the next
  before cutting.

- **Split the two branchiest parsers.** `CockpitApp._gather_brief` (`tui/app.py`,
  cyclomatic 50 over 111 lines) and `gh._pr_from_node` (cyclomatic 46 over 94 lines)
  each read many optional payload fields inline. Pull them into per-field extractors,
  behaviour unchanged. The `_commit_ci` lift in the "main went red" entry below is one
  of `_pr_from_node`'s cuts.

- **Split `orchestrators/cycle.py` by concern** (3797 lines, 17 complex functions).
  Four move-only PRs, in this order:
  1. `sidebar_groups.py`, plus `repo_cycle.py` for `RepoCycle`.
  2. `worktree_match.py` and `autoclose.py`.
  3. `workspace_spawn.py`.
  4. `ticket_sync.py`, for devdone and done-on-merge.

  PRs 3 and 4 need PR 2. Each one moves its tests out of `test_cycle.py` and
  relabels the `docs/state-machine.md` nodes it moves.
  - **Silent stubs.** Tests stub on the `cycle` module object, so a stub can stay
    green while the moved code calls the real function. It happens wherever
    `cycle.py` keeps importing the name for another caller. Re-target those stubs
    by hand.
  - **Structural tests.** Repoint the `is_collapsed` ban and the `z`-tick call
    graph in `tests/test_call_hygiene.py` at the new modules, or both pass
    vacuously.
  - **No contract or spec changes.** import-linter's contracts already cover the
    new submodules. No spec `~rev` bump is needed. `specs/sidebar.md`'s "nowhere in
    `cycle.py`" needs rewording only.
  - **Complexity is unchanged.** `cycle_all` (38) and `_prepare_cycle` (24) stay in
    `cycle.py`, which ends up about 1750 lines.
  - Run `/design-review` on the full plan before PR 1.
- **Plan-then-apply for sidebar reconcile, in the Tauri-era daemon.** Do not
  refactor `cycle.py` for this. Two pass-ordering bugs came out of one property
  test (`tests/orchestrators/test_cycle_sidebar_properties.py`). A dissolve closed a user's workspace
  that headed a group. A cleanup removed a ref that another group in the same pass
  had just claimed. Both happened because each pass reads the live groups once,
  then mutates them group by group. The fix runs every removal and dissolve
  before any add or create, which is a plan step inside each pass. A third
  case showed why that is not enough: the stack pass could not free a workspace
  held by a trailing fold, which belongs to the later review pass.
  The rewrite should compute one full intended sidebar from every pass, diff it
  against one live read, and apply that diff once. The two property tests then
  become its acceptance check.
- **Check the fake cmux against real cmux.** `FakeSidebar` in
  `tests/orchestrators/test_cycle_sidebar_properties.py` assumes that closing a workspace removes it
  from its group, marked "(unverified)" in its docstring. A wrong assumption can
  make a property pass or fail for the wrong reason. The check touches the live
  sidebar, so run it by hand only. The arguments match `cockpit/lib/cmux.py`:

  ```sh
  N=cockpit-probe-$RANDOM
  cmux new-workspace --name $N --cwd $HOME --focus false
  cmux list-workspaces                     # note the workspace:<n> ref for $N
  cmux workspace-group create --name $N --cwd $HOME --from <ref> --json   # prints the group ref
  cmux workspace-group list --json         # before: <ref> in member_workspace_refs
  cmux close-workspace --workspace <ref>
  cmux list-workspaces                     # still listed? retry with --force
  cmux workspace-group list --json         # after
  cmux workspace-group ungroup <group_ref>
  cmux close-workspace --workspace <anchor_workspace_ref> --force
  ```

  - **Pass**: `<ref>` is gone from `member_workspace_refs`. Replace "(unverified)"
    with what was observed.
  - **Fail**: `<ref>` is still a member. Fix the fake, not the tests, and rerun
    `pytest tests/orchestrators/test_cycle_sidebar_properties.py`.
  - **Inconclusive**: the workspace is still listed after `--force`. That says
    nothing about groups.
  - Note separately whether the emptied group survives. The fake keeps it.
  - The daemon leaves the probe group alone: it has no icon and holds no cockpit
    workspace.

- **Regenerate `docs/cockpit-tui.png` from a script.** It is hand-captured, so every
  UI change leaves the README showing an old table. Render the TUI headlessly from
  fixture data (`App.run_test()` with injected ticks and `load_config`, as
  `tests/tui/` already does) and save the frame with Textual's `save_screenshot`.
  No vhs or tmux needed. Fixtures must be fake (no real repo names or PR titles),
  since the image ships in a public README. SVG is native; a PNG needs a converter,
  so decide whether the README can take the SVG.

- **Per-row context headroom** (branch `khivi/stale` on origin, no local worktree,
  nothing committed) — show, per table row, how close that agent is to needing a
  `/compact`.
  The Tauri rewrite (`khivi/cockpit-app`) grew a per-session token badge for this;
  don't copy its approach. It sums transcript JSONL because it has no statusLine
  hook into the session — we already cache the pre-computed numbers.
  `mod_cmd.py`'s `stash` writes `context-<sid>` (`"<pct> <limit>"`) on every
  usage event the mod reports.
  - Use `context`, not tokens. Cumulative tokens are near-redundant with the
    `rate-limit-5h` gauge.
  - The work is **keying, not reading**: caches are keyed by Claude Code `session_id`,
    a table row is a worktree path. `cache.cwd_cache(stem, cwd)` is the existing
    primitive, and the mod knows the session's cwd. One extra `atomic_write` in
    `stash`, one column in `worktree_table.column_labels`, one cache read
    per row per cycle — no subprocess, so none of the per-row cost that killed the
    blocked-state token.
  - **The `$` cost column already walked this path** — same session→worktree keying
    (`cache.write_worktree_cost_cache` folds `cost-<sid>` into `wt-cost-<cwd>` on the
    fast tick), and it settled the "what if the statusline isn't installed" question:
    gate the column on the data (`cache.cost_reporting_available`), never on config,
    and render blank rather than zero, because *absent* and *none* aren't the same
    claim. Copy that shape.
  - **One thing still to settle.** Staleness: the cache only updates when that
    session's mod reports usage, so an idle or exited agent leaves a frozen value.
    Needs an mtime TTL, or the column lies — which is worse than no column. Cost
    dodged this (a stale total is still the total spent); a stale *headroom* reading
    is wrong.

- **Detecting an unbumped `~rev`** — a spec bullet's revision is hand-declared, so a bullet
  whose *meaning* changes without a bump leaves every claiming test silently vouching for
  the old claim, and `tests/test_invariant_coverage.py` cannot see it: the id still
  resolves, the revision still matches, the suite stays green. No instance found yet — the
  one marker defect so far was an id rewrite rotating five markers inside one file, which
  the two-directional gate caught. Reopen when a real one turns up.
  - **Not by hashing the id.** `covers("cache.flat-cells~a3f2")` fires on every cosmetic
    edit — bullets are hard-wrapped, so a reflow rewrites text that claims exactly what it
    claimed before — and a trigger that mostly fires for nothing gets its markers updated
    without the tests being re-read, which manufactures false assurance instead of leaving
    an honest gap. It also forces a re-stamp tool, and one command that re-stamps twelve
    markers asserts twelve re-verifications nobody performed: the move the `spec-audit`
    skill exists to refuse.
  - **If built**: a lockfile mapping id → hash of the normalized bullet text, checked by an
    advisory job reporting "text changed, revision didn't". Markers stay readable, a bullet
    edit stays a one-file diff, and it fails as a report rather than a merge block — so a
    blind update costs a stale line, not a false verification.

- **An AGENTS.md rule with no bullet behind it** — nothing checks that a documented
  invariant is a *tested* one. The gate is three tests, all bullet ↔ marker; `/spec-audit`
  is bullet ↔ test; neither reads AGENTS.md. A **Never** can sit there fully documented,
  fully believed and entirely untested, and nothing anywhere goes red. The ledger was grown
  from AGENTS.md by hand, so today's coverage is whatever that one pass happened to catch,
  and nothing ratchets a *newly added* rule into having a bullet.
  - **Not a textual alignment check**, which is the obvious build and the wrong one.
    AGENTS.md states the scar and its **Never**; the bullet states the observable behavior
    the scar protects. They are different altitudes and deliberately never quote each other,
    so rewording either breaks nothing — that independence is a feature, and a check that
    forced them to agree would collapse one into the other. `test_comment_references.py`
    already covers the only thing that *should* be shared: that a backticked name in either
    still resolves.
  - **The checkable direction is coverage, not agreement**: count the `**Never**` /
    `**Do not**` lines per AGENTS.md section against the bullets in the matching `specs/`
    file, and flag sections sitting at zero.
  - **Advisory, never a gate.** The section→file mapping is not 1:1, and some rules are
    genuinely unassertable — which is what `(untested: …)` exists for. Gate it and the
    cheapest way green is a waiver per flagged rule, manufacturing exactly the false
    assurance the ledger is for. A report can be read and argued with; a block gets
    satisfied.
  - If built, it is a sibling script under the `spec-audit` skill (`scope.py`'s neighbour),
    not a mode of the audit itself — it answers a different question and needs none of the
    bullet↔test pairing.

- **Twelve findings from the first full-ledger audit, unfixed** — 19 findings over 127
  auditable bullets; the 7 whose missing half was already proven by an untagged sibling are
  closed (see `docs/specs.md`), leaving the ones that need a real new assertion. Each is a
  bullet whose claiming test proves less than the bullet says, so the gate is green and the
  claim is not held up.
  - **1 mismatch** — `ask.line~1`: the bullet's given is "pending diff comments", but the
    test builds a bare `AskScreen()` and never goes through `action_ask_row`. Vacuous
    against the regression it guards: re-couple comments into `AskScreen` and a bare one
    still opens empty. Needs an app-level test pressing `a` with comments seeded.
  - **The widest** — `cache.session-cells~1`: the AST ban scans `cockpit.py` +
    `orchestrators/*.py`, but AGENTS.md says the TUI *is* the daemon, so `cockpit/tui/`
    — the largest part of it — is unscanned. No violation today; the hole is latent.
  - **The rest** — `stacks.header~1`, `suite.isolation~1` (nothing proves `real_backend`
    actually opts a test out of the no-live-backend guard), `spawn.coworker-pr~1`,
    `cache.no-worktree-no-cells~1`, `table.links~1`, `globalkeys.sync~1`,
    `stdout.queue-writer~1`, `orphan.no-nudge~1`, `nudge-cli.split-chain~1`,
    `teardown.unlanded~1`.
  - **Do not** close any of these by rewording its bullet down to what the test asserts,
    or by waiving it — under-asserted is not unassertable.

- **A better diff viewer than `cmux diff`** — evaluate [tuicr](https://tuicr.dev/) as
  the viewer behind `cockpit diff`. It has one continuous scroll, vim keys, expandable
  context, line/range/file comments, `tuicr pr <N>`, and a `tuicr review` CLI that
  lists saved comments without opening the TUI. It also works off cmux (limux,
  `tool: none`, ssh).
  - **First, name what is wrong with `cmux diff`** (rendering, navigation, one-line
    comments, cmux lock-in). If it is only the comment UX, inspect `tuicr review`'s
    output first, because the integration depends on it.
  - **Shape if built**: swap the viewer and keep the hand-over. `tuicr review` becomes
    a second pending source behind `/cockpit-diff apply`. It adds no new send.
    `_move_diff_to_caller_pane` is cmux-only.
  - Read structured fields (file, line, text), never the markdown export, which embeds
    hunks that `strip_control` mangles. This is the same reason `diff_comments.py` skips
    `submissionText`.
  - It contradicts AGENTS.md's "`cmux diff` is the viewer, no in-overlay renderer"
    rule. Change that rule deliberately, in its own edit.
  - Rejected: Rune-style edit-the-patch review in `$EDITOR`. The ask is a better
    viewer, not an editor round-trip.

- **[zellij](https://zellij.dev/) as a third backend** (`tool: zellij`), beside cmux and
  limux, not a replacement. A zellij session stands in for a cmux workspace. Target the
  limux tier: the existing `_CMUX_ONLY_VERBS` / `is_cmux()` gates already no-op what
  zellij lacks.
  - **Maps** (unverified, no install yet): list via `zellij list-sessions`, cwd via
    `action dump-layout`, spawn via `attach -b -c <name>` with a generated layout,
    close via `kill-session`, send via `action write-chars` plus `write 13`,
    `read-screen` via `action dump-screen` (focused pane only), rename via
    `rename-session`.
  - **No equivalent**: pills, colours, workspace groups (stack, review and snoozed
    folds), `cmux events`, `cmux diff`, notifications, native `claude_code=` state.
  - **The real design work is the idle gate.** With no native state and no pills, the
    `idle=` / `blocked=` flags that the cockpit mod writes need a file-backed home,
    and `nudge_if_idle` must stay fail-closed on it.
  - A sidebar would need a WASM plugin. Out of scope.
  - Plan first, per AGENTS.md: list the spec bullets added or bumped before code.

- **[lmux](https://github.com/sooftware/lmux) as a backend** (`tool: lmux`), beside cmux
  and limux. A native macOS terminal on libghostty with a socket CLI. Target the limux
  tier.
  - **Why it is worth it: the idle gate.** lmux's `needs input` comes only from a real
    dialog (`PermissionRequest`, `AskUserQuestion`, `ExitPlanMode`, MCP elicitation).
    A session parked at the prompt reads `done` or `idle`. cmux's `Needs input`
    covers both, so on lmux the safe-to-send check needs no `idle=` / `blocked=` pills.
    Unverified: whether `lmux list --json` reports `done` or `idle` after a `Stop`.
    Accept both.
  - **Maps**: list via `lmux list --json` (pane state, agent, session), spawn via
    `new-workspace --background --cwd --cmd`, send via `send --pane`.
  - **Delivery check**: `lmux wait <pane> --until any --timeout N` counts only a state
    reached after the last typed Return. It can confirm a seeded turn started without
    scraping the screen. It cannot confirm the body arrived intact, so
    `_warn_if_body_garbled` stays.
  - **No equivalent**: close, rename, pills, colours, workspace groups (stack, review
    and snoozed folds), `read-screen`, an events stream, `diff`. Close and rename
    are the blockers: teardown and naming need them. Ask upstream first.
  - **Setup footprint**: the daemon sends from outside lmux, which needs
    `defaults write dev.lmux.app allowExternalSend -bool true`. `cockpit setup` writes
    it and `teardown` reverts it, but never reverts a value the user set.
  - Start with a `docs/cmux-surface-audit.md` column, then plan per AGENTS.md.

- **Day: "main went red after your merge"** (built, then dropped unmerged) — a
  "Start here" entry when the default branch's newest commit fails CI and came from
  my merged PR. Deferred: the event is rare (the PR passed CI before the
  squash-merge), GitHub already emails the committer, and the next branch's CI
  catches it through the nudge. Worth it only if main breaks often and unnoticed.
  - Shape that worked, with no stored state: one GraphQL call per repo per slow tick
    for the tip's CI and its `associatedPullRequests`, author compared to
    `ctx.self_user`, written to a `main-red` cell the Day screen only reads. Ranked
    as a `"main"` kind between sessions and 🔔 PRs in `brief.START_KINDS`.
  - Share the PR CI rules by lifting them out of `gh._pr_from_node` into a
    `_commit_ci(commit, required_names)` helper.
  - Gaps to close if revived: tip-only, so a later merge on top hides a still-red
    main; no click target, since the repo path may be a bare-layout directory.

## Closed unbuilt

- **A generated `SPEC.md`** — rejected. The `covers()` markers now claim hand-owned
  `specs/*.md` bullets instead of quoting AGENTS.md, so the traceability matrix exists,
  but generating its prose from the markers would summarize the tests' own claims and
  review nothing. The spec stays hand-written; only the bootstrap was generated.

- **Respawn a session** — close a worktree's workspace and spawn a fresh one at the
  same path, so a session picks up an edited skill file. Not building it. The
  primitives all exist (`cmux_close_workspace_best_effort` →
  `spawn_pr_workspace` / `spawn_orphan_workspace`, the pair
  `_spawn_missing_workspaces` already calls), so the code was never the cost — the
  cost is that a respawn discards the entire conversation, every decision not yet
  written to disk, in exchange for a session that knows only what's on disk plus its
  seed prompt.

  **It rests on one assumption**: that an already-running session re-reads an edited
  skill/command file on its next invocation. Assume it does, and the motivating case
  is already handled — there is nothing left to build. Cockpit adds no staleness of
  its own either way; `spawn.py::resolve_skill` seeds the bare string `/{name}`,
  never the file's contents. Reopen this only if that assumption turns out false.

  If it ever is built: reuse `nudge_if_idle`'s gate rather than writing a second one,
  confirm explicitly instead of passive-skipping (a respawn discards far more than a
  missed nudge does), and honour `workspace_cwds(include_self=False)` or the daemon
  respawns itself and nothing survives to finish the job. (Was `docs/respawn.md`,
  deleted 2026-08-24.)

- **ACP-driven agents** (from comparing pane-ade, 2026-12-28) — drive sessions over the
  Agent Client Protocol (JSON-RPC over stdio) instead of Claude Code hooks, the
  statusLine and typed nudges, so Codex or Gemini could run in a worktree. Not
  building it. An ACP agent runs headless under the client, so cockpit would have to
  become the chat UI and give up the real Claude Code TUI in a cmux workspace, its
  slash commands, and features an adapter may lag behind. Reopen only if non-Claude
  agents in worktrees become a goal; even then, per-agent hook equivalents in a
  terminal keep cmux and are cheaper.
