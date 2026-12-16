---
paths:
  - "cockpit/lib/{gh,git,preflight}.py"
  - "cockpit/orchestrators/cycle.py"
---

# GitHub API rules

## The live PR list carries at most one PR per head branch

Cockpit joins PR to worktree, workspace, row and cache by head branch. With two PRs on one head, `{pr.branch: pr}` is last-wins while `match_worktrees` emits both, so `_dedupe_workspaces` closes a freshly spawned workspace every cycle. `gh.list_relevant_prs` collapses through `gh._one_pr_per_branch`; `cache.prune_superseded_pr_caches` is the disk half. **Do not** harden one reader instead. Fix it at the producer.

The alias returns the newest PR in any state, so `gh._pr_rank` prefers OPEN before `updated_at` and number, matching `cache._pr_payload_rank`. **Do not** rank by number alone.

## Trunk-headed PRs get a synthesized branch

`gh.py::pr_worktree_branch(number, head, base)` is the single normalizer. Apply it at the four join points, which must agree: `_pr_from_node`, `resolve_pr_branch` (fetches `refs/pull/N/head`, never touching local `main`), `list_open_pr_heads`, and `_relevant_pr_query`/`_collect_nodes`. `branch_label` strips the token. **Do not** thread `headRefName` straight into a worktree branch.

A cross-repo head the user did not author (`foreign_fork=True`) is renamed the same way, because verbatim it could name a local branch the user owns and the fetch would fast-forward it onto the fork. `_pr_from_node` drops such PRs before naming; `resolve_pr_branch` and `list_open_pr_heads` pass the flag.

## `gh api` ignores the cwd — the host is stated per call, never process-wide

`gh api` and `--repo` do not infer the host from the cwd's remote. They answer on the default host with HTTP 200 and an empty result, so `list_relevant_prs` reports success with zero rows.

`git.py::origin_host` reads the host from the remote with no network. `gh.py::gh_env` states it as a per-child `GH_HOST`. **Never** set `GH_HOST` on the daemon process, since it would redirect every github.com repo. **Never** thread `cwd=` into an `api` call.

- `""` means "state no host" (github.com, unparsable remote), and `gh_env("")` returns None, identical to the host-unaware call. A wrong host is worse than the default.
- `_graphql`'s `host` is required, so each new call site must choose. Only the two internal phase helpers default it.
- The login is per host (`gh_self_user(host)`; `self_user_for_host` is the tolerant wrapper), because `PR.mine` gates the nudge, the review-vs-author prompt and the force-push grant. `_prepare_cycle` resolves the host before `self_user`; the reaper resolves it per owning repo (`_my_prefix`).
- `github_issues.py` derives the host at `_gh_json`, its one I/O seam. **Do not** thread it through the fetchers or `TicketProvider` signatures.
- `preflight._warn_unauthenticated_hosts` is the only detector, since the failure looks like success. It uses `gh auth token --hostname`, never reads the token, and only warns.
- There is no `host` config field. Add one only for an origin the remote can't name. Known gap: `fetch_run_info`'s `-R <nwo>` is host-blind.

## A null `reviewDecision` is not "no approval" — `gh.py::_review_decision` falls back to the reviews

GitHub returns null on an approved PR when a ruleset declares the required reviewers. Defaulting it to `REVIEW_REQUIRED` hides the `approved` pill.

- A reported decision always wins. The fallback runs only on null.
- Per reviewer, latest of APPROVED, CHANGES_REQUESTED, DISMISSED wins; COMMENTED and PENDING keep the prior verdict. CHANGES_REQUESTED beats APPROVED across reviewers.
- Exclude the PR author's reviews and every Bot review, matching `_unaddressed`.
- Derive it at the one construction site, so `primary_issue`, the `approved` pill, `update_branch_skip_reason` and `wake_signature` agree. **Do not** re-derive approval at a renderer or gate.

## A superseded workflow run is not a failure — `gh.py::_current_check_suites` drops it

A cancelled first run keeps its FAILURE, so counted raw a merged PR reads `failed` forever and `_maybe_autoclose` never fires.

- Within one workflow id and event, the newest non-cancelled run replaces every older one. Order by `runNumber`, never a timestamp, because suites of one workflow often share a creation second.
- **Do not** supersede single check runs by name: two jobs can share a display name.
- **Do not** let a cancelled run replace anything, or the failure it interrupted reads green. A suite with no workflow run is always current.

## `update_stale_branches` — the daemon updates a PR head *server-side*, never by rebasing the worktree

Opt-in, slow-tick `_update_stale_branches`.

- Trigger on `mergeStateStatus == "BEHIND"`. **Never** use the local `behind_of_base` count or `base-distance`, which fire on every repo without the protection rule.
- Update with the `updatePullRequestBranch` mutation. **Do not** replace it with a local rebase and force-push: a conflicted rebase strands a `rebase-merge` state that wedges teardown.
- `expected_head_oid` is mandatory, the compare-and-swap like `--force-with-lease`. **Do not** drop it.
- Scope it to approved or snoozed PRs. **Do not** widen it to every stale PR.
- A new commit discards approval under stale-review dismissal, so `update_branch_skip_reason` refuses `APPROVED and <dismisses>`. **Do not** remove this gate.
- `dismissesStaleReviews` covers classic branch protection only (a ruleset-only repo reports `branchProtectionRule: null`), so it is ORed with `gh.branch_dismisses_stale_reviews`, which reads the merged effective rules. **Do not** gate on the GraphQL field alone.
- The ruleset lookup fails closed, the one place cockpit does: `None` means "dismisses", because a wrong answer silently discards an approval, and only the approved half pays for it. **Do not** invert it for symmetry.
- Key the marker by head oid. A failed mutation pops it; a skip keeps it.
- REBASE rewrites the head, so `git.resync_to_origin` reconciles the worktree. Its guard is also a compare-and-swap: refuse unless the tree is clean **and** HEAD equals the pre-update sha. **Do not** weaken `expected_head` to a dirty-check, which would reset away unpushed commits.
