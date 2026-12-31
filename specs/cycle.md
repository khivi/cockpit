# Cycle — behavior spec

Every bullet is one invariant a test claims by id (`@pytest.mark.covers("<id~rev>")`);
`(untested: …)` waives a bullet no test can assert. AGENTS.md holds the mechanism
and the rationale behind each rule.

## Repo selection

- [cycle.select.no-repos~1] Given a config with no managed repos, when the slow cycle runs, then it prints a hint and reconciles nothing.
- [cycle.select.hidden-skipped~1] Given a repo the user parked, when a full cycle runs, then the daemon fetches nothing for that repo and writes no cells for it.
- [cycle.select.scoped-reaches-hidden~1] Given a cycle scoped to one parked repo, when it runs, then the daemon reconciles that repo.
- [cycle.select.serial-publish~1] Given several repos, when the slow cycle runs, then it reconciles them one at a time and calls the progress callback after each repo.
- [cycle.select.callback-isolated~1] Given a progress callback that raises, when the slow cycle runs, then every later repo still reconciles.

## Repo preparation

- [cycle.prepare.missing-path~1] Given a repo whose path does not exist, when the cycle reaches it, then the daemon skips it. The cross-repo passes go partial.
- [cycle.prepare.host-login~1] Given a repo on an enterprise host, when the daemon prepares it, then it judges PR authorship with that host's login.
- [cycle.prepare.prune-first~1] Given a worktree directory deleted outside git, when the daemon prepares the repo, then git's worktree list no longer holds it before any teardown runs.
- [cycle.prepare.cmux-down-skips~1] Given the cmux backend and a failed workspace listing, when the daemon prepares a repo, then it skips that repo.
- [cycle.prepare.limux-degrades~1] Given limux and a failed workspace listing, when the daemon prepares a repo, then it continues with no workspaces. It skips the spawn tier.
- [cycle.prepare.fetch-failure-skips~1] Given a failed PR fetch for a repo, when the daemon prepares it, then it skips the repo and marks the cross-repo passes partial.
- [cycle.prepare.merged-states-refresh~1] Given a local feature branch whose PR merged or closed, when the daemon fetches PRs, then it fetches that PR in its new state.

## Backend tiers

- [cycle.tiers.headless-skips-cmux~1] Given a non-cmux backend, when a repo reconciles, then the daemon writes no pills, colors or sidebar groups and closes no duplicate workspaces.
- [cycle.tiers.spawn-needs-workspaces~1] Given the backend "none", when a repo reconciles, then the daemon spawns no workspaces and runs no repo skills.
- [cycle.tiers.lifecycle-every-backend~1] Given any backend, when a repo reconciles, then the daemon still runs autoclose, branch reaping, default-branch fast-forward and ticket transitions.
- [cycle.tiers.close-queue-every-backend~1] Given any backend, when the slow cycle runs, then the daemon drains the close queue.

## Cache writes

- [cycle.cache.dry-writes-nothing~1] Given a dry run, when the cycle runs, then the daemon writes no cache, closes no duplicate and keeps every queued close.
- [cycle.cache.prune-full-only~1] Given a scoped or dry cycle, when a repo reconciles, then the daemon deletes no PR snapshot.
- [cycle.cache.other-author~1] Given a coworker's PR, when the daemon writes its cache, then the snapshot names the author. Given my own PR, the author field stays empty.
- [cycle.cache.reused-branch-clears~1] Given a branch reused after its PR merged and no open PR on it, when the daemon writes caches, then its worktree shows no PR.
- [cycle.cache.reused-branch-open-pr~1] Given a reused branch that also has an open PR, when the daemon writes caches, then the worktree shows the open PR.

## Base distance

- [cycle.base.pr-base~1] Given a worktree whose open PR targets a non-default base, when the daemon measures distance, then it counts against that base.
- [cycle.base.fetch-once~1] Given several worktrees on one base, when the daemon measures distance, then it fetches that base once per repo.
- [cycle.base.failure-invalidates~1] Given a base whose fetch fails, or no base at all, when the daemon measures distance, then it marks those worktrees unknown. Other bases still measure.

## Duplicate workspaces

- [cycle.dedupe.lowest-pid~1] Given two workspaces on one worktree, when the daemon dedupes, then it keeps the lowest-numbered ref and closes the other.
- [cycle.dedupe.path-before-name~1] Given two workspaces with the same name on different worktrees, when the daemon dedupes, then it keeps both.
- [cycle.dedupe.other-repo-untouched~1] Given a workspace rooted in another repo with a matching name, when the daemon dedupes this repo, then it leaves that workspace open.

## Branch updates

- [cycle.update.opt-in~1] Given branch updates turned off, or a dry run, when a repo reconciles, then the daemon updates no PR branch.
- [cycle.update.quiescent-only~1] Given my open PR that is neither approved nor snoozed, when the daemon runs branch updates, then it leaves the branch alone.
- [cycle.update.once-per-head~1] Given a skipped or successful update for one PR head, when the next cycle runs, then the daemon does not retry that head. A failed update retries. A new head is re-evaluated.
- [cycle.update.unknown-dismissal-holds~1] Given an approved PR whose base rules cannot be read, when the daemon runs branch updates, then it treats them as dismissing stale reviews.
- [cycle.update.resync-clean-only~1] Given a rebase update, when the local worktree is clean and still at the old head, then the daemon resyncs it to origin. Otherwise the worktree keeps its state.

## Autoclose

- [cycle.autoclose.merged-only~1] Given a worktree with no merged PR, when autoclose runs, then the daemon keeps the worktree.
- [cycle.autoclose.reused-lineage~1] Given a branch name reused on a lineage that no longer holds the merge head, when autoclose runs, then the daemon keeps the worktree.
- [cycle.autoclose.squash-pulled~1] Given a squash-merged branch whose worktree later pulled the default branch, when autoclose runs, then the daemon removes the clean worktree.
- [cycle.autoclose.holds~1] Given a merged worktree that is dirty, locked, draft, failing CI, has unaddressed threads or an open PR, then autoclose keeps it.
- [cycle.autoclose.mute-no-hold~1] Given a merged, clean worktree whose PR is muted or snoozed, when autoclose runs, then the daemon removes it.
- [cycle.autoclose.busy-defers~1] Given a merged, clean worktree whose session is mid-turn or awaiting permission, when autoclose runs, then the daemon defers removal to a later cycle.
- [cycle.autoclose.branch-kept-with-work~1] Given a merged worktree with commits on top of the merge head, when autoclose removes it, then the daemon keeps the local branch.
- [cycle.autoclose.main-sibling~1] Given a clean, unlocked secondary worktree on the default branch with no unlanded commits, when autoclose runs, then the daemon removes it.

## Branch reaping

- [cycle.reap.kept~1] Given the default branch, a branch with a worktree, or a branch with an open PR, when branch reaping runs, then the daemon keeps it.
- [cycle.reap.merged-clean~1] Given a branch with no worktree whose merged PR head it has not moved past, when branch reaping runs, then the daemon deletes it.
- [cycle.reap.unpushed-work~1] Given a branch with no remote and commits outside the default branch, when branch reaping runs, then the daemon keeps it.
- [cycle.reap.fresh-worktrees~1] Given a worktree created earlier in the same cycle, when branch reaping runs, then the daemon keeps its branch.

## Close queue and orphan workspaces

- [cycle.close.refused-dropped~1] Given a queued close that teardown refuses, when the queue drains, then the daemon logs the blockers, records the verdict and drops the request.
- [cycle.orphan.idle-only~1] Given a workspace under a managed repo with no live worktree, when the orphan reap runs, then the daemon queues its close once idle.
- [cycle.orphan.foreign-ignored~1] Given a workspace outside every managed repo, when the orphan reap runs, then the daemon leaves it open.
- [cycle.orphan.coworker-branch-kept~1] Given an orphan workspace named for a coworker's branch, when the daemon reaps it, then the local branch ref stays.
- [cycle.orphan.full-cmux-only~1] Given a scoped cycle or a non-cmux backend, when the slow cycle runs, then the daemon runs no orphan reap and no review-fold pass.

## Excluded

- Repo error isolation: already specced as `cycle.repo-error-isolated` in `specs/sidebar.md`.
- Inventory derived every cycle, never stored: a design rule, already in `specs/cache.md`.
- Keep `docs/state-machine.md` in sync: a doc-editing process.
- Docs altitudes and `FEATURES.md` updates: a doc-editing process.
- Match a workspace to a repo by its worktree list, never a path prefix: covered here as dedupe and orphan behaviors; the general rule spans other modules.
- Extracted helpers take input instead of fetching: a code-style rule.
- `None` versus `[]`: a cross-module convention; its cycle instance is the partial-pass bullets.
- Fold membership comes from the render's record: belongs to `specs/sidebar.md`.
- Renderers are read-only; only the daemon writes cells: a property of the renderer modules, not cycle.py.
- Fast-tick cadence and dry gating: lives in `cockpit.py`, not cycle.py.
- Flat-cell keying by worktree path, stamps and control-character stripping: owned by `cache.py`, specced in `specs/cache.md`.
- Atomic pid-scoped writes and runtime-dir placement: owned by `config.py`.
- Config's three faces, packaging, `cli.py` entry points, the mod, release and commit conventions: not cycle.py behavior.
- Spawn, ticket and nudge rules reached from the cycle: specced in `specs/spawn.md`, `specs/tickets.md` and `specs/sends.md`.
