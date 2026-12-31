# Git — behavior spec

Every bullet is one invariant a test claims by id (`@pytest.mark.covers("<id~rev>")`);
`(untested: …)` waives a bullet no test can assert. AGENTS.md holds the mechanism
and the rationale behind each rule.

## Process wrapper

- [git.net-timeout~1] Given a network verb that never answers, when cockpit runs it, then the call returns exit 124 within the timeout.
- [git.nonzero-returns~1] Given a git command that exits non-zero, when cockpit runs it, then it returns that exit status and raises nothing.
- [git.require~1] Given no `git` on `PATH`, when cockpit starts, then it prints an install hint and exits 2.

## Worktree listing

- [git.list.rebase-branch~1] Given a worktree stopped mid-rebase, the listing names it by the branch being rebased and flags it rebasing.
- [git.list.merging~1] Given a worktree with a merge in progress, the listing flags it merging.
- [git.list.detached-skipped~1] Given a detached worktree that is not mid-rebase, the listing leaves it out.
- [git.list.primary~1] Given a repo and its linked worktrees, the listing marks only the repo's own checkout as primary.

## Work guards

- [git.dirty.strict-unknown~1] Given a path where `git status` fails, a strict dirty count returns None and a lenient one returns 0.
- [git.unlanded.stacked~1] Given a branch stacked on a pushed, unmerged base, the unlanded count holds only the branch's own commits.
- [git.unlanded.cherry-picked~1] Given a commit whose patch already landed on the default branch by cherry-pick, the unlanded count leaves it out.
- [git.unlanded.pushed-still-counts~1] Given a branch pushed but not merged, the unlanded count still holds its commits.
- [git.only-local.coworker~1] Given a checked-out coworker branch, the local-only count holds only commits missing from `origin/<branch>`.

## Worktree mutations

- [git.ff.default-only~2] Given worktrees each behind its own `origin/<branch>`, the default-branch fast-forward moves only the clean ones on `origin/HEAD`'s branch.
- [git.ff.diverged-left-out~1] Given a default-branch worktree that diverged from origin, the fast-forward leaves it unmoved and unreported.
- [git.ff.dry-moves-nothing~1] Given a dry run, the fast-forward reports the worktrees it would move and moves none.
- [git.prune.live-kept~1] Given one worktree directory deleted on disk and one live, a prune drops only the deleted one from the listing.

## Naming

- [git.label.clean-slug~1] A branch label holds only lowercase ASCII letters, digits and inner hyphens, at most 30 characters, and never ends in a hyphen.
- [git.label.ticket-stripped~1] Given a branch led by a ticket id and a description, the label drops the id. A bare ticket branch keeps it.
