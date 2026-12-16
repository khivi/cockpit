---
paths:
  - "cockpit/orchestrators/cycle.py"
  - "cockpit/spawn.py"
  - "cockpit/lib/{stacks,pills,cmux,cmux_config,colors,git,config,nudges}.py"
  - "cockpit/tui/widgets/worktree_table.py"
---

# cmux sidebar rules: pills, groups, folds, names

## `sidebar_color` — cosmetic, cmux-only, per-repo

Applied slow-tick via `_apply_repo_colors` and fast-tick via `_tint_repo_workspaces`, deduped in `pill_state` under `color:<ref>`. Preflight validates it (`_validate_sidebar_colors`, `sys.exit(2)`). Valid set: `colors.CMUX_COLOR_ANSI`.

## The `pr` pill replaces cmux's native sidebar PR row — which cockpit cannot set, and must not trust

cmux resolves a branch to a PR by name alone, so it shows the first of several PRs and a draft as `open`. `cockpit setup` turns that row off (`sidebar.showPullRequests: false`). Cockpit renders its own from `ctx.prs`.

- The `pr` pill is the one pill that names the PR. `draft`, `state` and the four `ci_*` kinds are still emitted, but their `_CMUX_RENDERERS` entries are `None`. **Do not** re-enable any without turning the `pr` pill off.
- CI rides the pill as a trailing glyph, and a non-passing build takes the colour. Keep `"ci"` in `ACTIONABLE_KEYS` although nothing writes it: it sweeps stale pills.
- `PR_KEY` is in `_PR_PILL_CLEAR_KEYS` but not `ACTIONABLE_KEYS`, so `clear_pr_pills` clears what `apply_pills` wrote.
- Put the emoji in the value, not `set-status --icon`. The renderer contract is a `(key, value, color)` 3-tuple.
- Emit it for every state including OPEN, so no pill means no tracked PR. **Do not** spawn pills for untracked workspaces.
- `lib/cmux_config.py` makes cockpit's one write into another tool's config. It edits `~/.config/cmux/cmux.json` as text, because the file is JSONC and a `json` round-trip strips its comments, and no `cmux config set` key covers this setting. A trailing `MARKER` comment owns the line, so `teardown` undoes only its own edit with no stored state.
- A file that already reads `false` is the user's. It gets no marker, so teardown never turns their choice back on.
- Skip any layout the line edit cannot prove by re-parsing, and print a by-hand instruction. Never guess.
- The write is setup-only and gated on `is_cmux()`. **Do not** move it to `watch` startup, which would override a user who turned the row back on.

A cmux card shows three rows before "Show more" and no setting changes that. Cockpit drops `wip` while `rebase` or `merge` is in flight, because it restates that pill. **Do not** fix a buried pill by reordering `KIND_ORDER`.

## `orgs` is a load-time defaults layer — nothing below `load_config` knows orgs exist

`config.py::apply_org_defaults` merges an org block into each member inside `load_config()`, so the reader chain gains an org rung with no call-site changes. **Do not** add an org-aware reader, an `org_*` field, or a `repo_org(...)` helper.

- One level deep, repo wins. A scalar the repo sets beats the org's, and a block unions per field. **Do not** make it recursive or a whole-block override. Rebuild each block into a fresh dict, never alias it.
- **Do not** persist it or add a writer that serializes `load_config()`'s dict.
- Validate effective values: `_validate_orgs` first (an undefined org hard-fails), then the merge.
- Orgs affect TUI ordering only. No org header row, no cross-repo workspace-group, no park-the-whole-org key.

## Stacked PRs: one cmux sidebar group + one indented TUI row — derived from `PR.base`, never stored

`lib/stacks.py::find_stacks` derives chains from `PR.base`, matching on `PR.branch`. **Do not** shell out to `gh stack view` or persist a stack. A fork yields one chain, because a workspace is in one group.

`cycle.py::_reconcile_sidebar_groups` renders each chain of two or more PRs with local workspaces as a collapsible group (`square.stack`). The header is `<tip> (N)`, the tip and **not** the root, with the repo's `sidebar_tag`. Members follow, tip first. It is cmux-only, best-effort and cosmetic: it never spawns, closes, nudges or writes a cell.

- Reconcile against cmux's live `workspace-group list`, not a `pill_state` mirror. Match by member ref, never name. Touch only groups overlapping this repo's refs.
- The header is cmux's spawned anchor, never a member. Spawn it with `--cwd $HOME`, outside every registered repo, or `_reap_workspace_orphans` reaps it. Close it on dissolve, because `ungroup` leaves it as a loose row. Also sweep groups where `icon == square.stack` and `members <= {anchor}`.
- The anchor must own a live shell (`_durable_anchor`), because `create` spawns it with no command and it dies silently. `create_workspace_group` swaps in an anchor spawned with `ANCHOR_KEEPALIVE_COMMAND`, then closes the husk through `cmux_close_workspace_best_effort`. **Never** use a raw close, which routes into teardown as a user X. **Do not** revert to the anchor `create` returns.
- The anchor is named once, at spawn, and `workspace-group rename` leaves it alone. Every slow pass re-titles a matched group's anchor (`cmux.py::rename_group_anchor`).
- Minimum fold size is one, so `create_workspace_group` refuses only an empty ref list. Callers set their own floor.
- A stack whose tip is snoozed joins the `snoozed` fold whole and stays out of `desired`, because groups do not nest. Key on the tip. Gate the divert on `folds is not None`, or a repo-scoped kick strands members. **Do not** use a position-based answer.

The TUI shows the stack as indentation from the flat cell `pr-base`. `stacks.py::stack_order` returns `(index, depth)` and `_stack_rows` sorts each chain under its tip. Nesting is one level. **Do not** restore the per-level cascade. Key by index, not branch, so a base cycle falls back to flat rows.

## Reviews and snoozed PRs sink to the bottom — TUI row bands + two trailing cmux folds

Both surfaces answer "is this my turn?" from flat cells, never a stored marker: row order in the table, two collapsed groups at the bottom of the sidebar (per org).

The snoozed band collapses behind a per-repo `▸ N snoozed` row, so a snoozed row has no glyph.

- `z` opens it, as one key with three meanings like `h`. **Do not** hang this off `h` or a new key. Enter and a single click toggle it too.
- The fold row carries `SNOOZED_CAP`, not `HEADER_CAP`, which would hide `z`. `_skip` suppresses every row key except `SNOOZED_ROW_ACTIONS`. Both drop their `ACTION_REQUIRES` entry via `req = None`, not an early return, which would skip `BACKEND_ACTIONS`.
- The cursor-skip loop must stop on it. It keys off its own sentinel, not `HEADER_KEY_PREFIX`.
- A snooze moves the cursor onto the fold that swallowed the row. Ask the table, since a snooze below the tip folds nothing.
- `_split_snoozed` partitions by chain, so `z` writes the whole chain's prefs. Membership is the render's own record (see Shared rules).
- A snoozed row keeps the 🔔 suppression: `_status_glyph` returns blanks, but `pr-nudge` is never blanked. **Do not** drop the suppression with the glyph. 🔇 wins over snoozed.

The TUI renders three bands per repo (`_row_band`): 0 my queue, 1 a coworker's PR I review, 2 snoozed. Snooze outranks review. The sort is stable. A chain bands by its tip. Mute is not a band, since 🔇 means "stop nudging me about a PR I'm working on".

Coworker reviews fold into one trailing `<org> reviews (N)` group, the one fold that spans repos. `not PR.mine` workspaces get the `eyeglasses` icon and are re-parked at the bottom every cycle (`--to-index 9999`, since `workspace-group list` reports no index). That move only permutes groups among their own slots, so `cmux.py::lift_loose_workspaces` then lifts every loose row and non-trailing group back above the first fold. **Do not** drop the lift: without it a new workspace stays wedged between folds. The key is the repo's `org`, else its `name`. A bucket with a `sidebar_tag` is named by the glyph (`_fold_tag`).

- It has its own pass, because one repo cannot see sibling reviews. `_reconcile_sidebar_groups` only collects into a `ReviewFolds` accumulator, and `_reconcile_review_groups` drains it once after every repo.
- Ownership splits by icon. The per-repo pass filters review-iconed groups out.
- Stacks win overlap. A lone review folds too. The drop-departed-members loop guards on `folds.owned`, not the bucket, because a hand-added workspace is the user's. **Do not** persist a "this is a review" marker.
- An incomplete cycle suspends the dissolve (`ReviewFolds.partial`), the one irreversible step, because a repo that never reported leaves its bucket absent, which looks like "no reviews". Re-park, rename and re-member still run. **Do not** key this on the bucket being empty instead of the cycle being complete.
- A review or snoozed PR whose worktree has no live workspace yet also sets `partial` (`cycle.py::_pile_workspace_pending`), because `_spawn_missing_workspaces` runs after the collect. On a restart every pile reads empty for one cycle.

Snoozed PRs fold into trailing `<tag> 💤 (N) <repo>` groups below reviews, one per repo, not per org, because an org-wide pile hid which repo a snooze belonged to. They use the same accumulator and pass walking `_TRAILING_FOLDS`, with their own `ReviewFolds.snoozed_tags`. Membership is `NudgePref.snoozed`, mine included.

- Precedence on overlap: stacks, then snoozed, then reviews.
- Order is grouped by org (`cycle.py::_fold_order`): each reviews fold, then that org's snoozed folds. The moves run after both families reconcile, in sorted order. **Do not** move a fold inside the reconcile loop, or it breaks the grouping.
- Match the two families separately, or one claims the other's fold. The per-repo pass filters both icons out of `all_groups`, or it dissolves a snooze-iconed group every cycle.

Both piles are born collapsed, at create time only, since cmux creates groups expanded. Only `_reconcile_review_groups` passes `collapsed=True`. A stack stays open. **Do not** re-assert collapse per cycle, which would slam shut a fold the user opened, and **do not** read `is_collapsed` back.

`cycle.restore_trailing_folds` rebuilds a fold lost mid-interval on the fast tick. It replays the slow pass's `(name, refs)` record from `pill_state` and is not a second authority.

- It can only create: no dissolve, rename, member change or re-park. That is what permits 30s. The one exception is `lift_loose_workspaces`, which reorders rows only.
- Read `read_workspace_groups`, never `list_workspace_groups`, which flattens a failed read to `[]` (see Shared rules). **Do not** re-merge them.
- A live group of the same icon sharing any member means the fold exists. Match by overlap, not name.
- Filter refs against live workspaces. If all are gone, skip and leave the record.
- Keep the record in `pill_state`, never on disk. With no records, make no cmux call.
- Retiring a record rides `folds.partial`.

Whatever destroys the folds is still unidentified. **Do not** treat it as solved.

## Workspace names track repo + branch (`wt.workspace_name`), re-asserted on both ticks

`wt.label` (`git.py::branch_label`) derives from the branch, not the dir basename, and is never `""`. The cmux name is `label` under an optional `<tag>` prefix. Every path that spawns, renames or matches by name uses `workspace_name`. `rename_workspace_if_needed` re-asserts idempotently. Naming is cosmetic and never a `send`. To relabel, rename the branch. Any main-branch worktree (`wt.is_primary` or `wt.branch in MAIN_BRANCHES`) keeps its custom name. The branch half matters in a bare repo, where no sibling is `is_primary`.

`sidebar_tag` is opt-in per repo and applied by one function, `git.py::tag_workspace_name`.

- Expand `{repo}` once at load time (`config.py::expand_sidebar_tags`), right after the org merge, so an org can declare a tag and all five `repo_entry.get("sidebar_tag", "")` readers see the result. **Do not** teach `tag_workspace_name` the token. The value is the repo's `name`, else path basename, as in `broadcast._repo_label`. Never persist it.
- Apply the tag in both naming halves, or a fresh workspace is renamed a tick later: `Worktree.sidebar_tag` for the daemon, `spawn.py`'s `ws_name` for `cockpit new`. **Do not** add a third naming site.
- `spawn.py` resolves the tag after every routing hop, since routing rewrites `args.repo`. With no determined repo (`--cwd` alone), apply no tag. **Do not** fall back to `discover_repo()`.
- Pass the tag only at call sites that read `workspace_name`: the fast tick's rename pass, `cycle_all`, the orphan reap's `wt_by_name`, and the TUI's `_resolve_worktree`.
- The primary checkout takes no tag. A tag would double its repo name and break `_workspace_ref_by_name`.
- A stack header takes the tag through `cycle.py::_stack_group_name` and `tag_workspace_name`. A trailing fold spans repos, so `cycle.py::_fold_tag` reads the bucket's own declaration (the `orgs` block, or the repo entry for an org-less pile) and substitutes it for the bucket name. It reaches the cross-repo pass in `ReviewFolds.tags`. **Do not** feed a member's merged tag into a fold header: `{repo}` is already one repo there. In a fold `{repo}` expands to nothing, and empty falls back to the bucket name. Keep the state word, or the two folds and a stack header look alike.
- A tag ending in a non-alphanumeric takes a space, not `SIDEBAR_TAG_SEP`, because after a glyph the `·` renders as a stray dot. Test the last character, not for an emoji.
