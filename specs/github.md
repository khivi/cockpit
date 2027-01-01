# GitHub — behavior spec

## Host

- [gh.host-from-origin~1] Given a repo whose `origin` is on a non-github.com
  host, every `gh` call about it states that host. The calls are the PR
  fetches, the ruleset read, the update-branch mutation, the login lookup and
  the issue transport. A github.com repo's calls carry no host at all. An
  unparsable remote reads as github.com.
- [gh.host-from-gh~1] The slow cycle takes a repo's host from the same `gh
  repo view` answer as its owner and name. An ssh alias remote therefore never
  pairs a tenant repo with github.com. The remote text is the fallback only
  when gh reports no url.
- [gh.host-required~1] `_graphql` cannot be called without a stated host. A new
  GraphQL call site never inherits the default host silently.
- [gh.host-unauthenticated-warns~1] Given a configured repo on a host where
  `gh` holds no token, startup warns and names the host and the login command.
  The repo never renders as a repo with no PRs. A github.com repo asks `gh`
  nothing.
- [gh.reap-prefix-per-host~1] The orphan reaper tests the branch ref of a
  stranded workspace against the login of the host of its own repo. An
  enterprise-login ref stays recognised as the user's. Given a host that cannot
  answer, the reaper falls back to the process-wide login. That fallback
  deletes no ref rather than the wrong one.

## PR identity

- [gh.pr-rank~1] Given a branch with an OPEN PR and a newer, higher-numbered
  duplicate that is closed, `_one_pr_per_branch` resolves the branch to
  exactly one PR. That PR is the OPEN one, in either input order. OPEN wins
  before `updated_at` and number.
- [gh.pr-rank-twin~1] The live PR rank and the cached snapshot rank order any
  two PRs the same way.
- [pr-list.one-per-branch~2] Given a merged snapshot and a live snapshot that
  share one branch in one repo, the on-disk prune drops the superseded loser.
  It keeps the winner. A snapshot under the same branch name in another repo
  stays untouched.
- [gh.trunk-head~1] Given a synthesized `pr-<N>-…` branch in the fetch list,
  the relevant-PR query routes it by its embedded number. It uses
  `pullRequest(number:)` and no `headRefName` variable. An ordinary branch
  keeps its head-ref alias. A `main`-headed PR never joins by branch name.
- [gh.fork-head~1] Given a cross-repo PR the user did not author, its worktree
  branch is `pr-<N>-<head-slug>`, never the head name. A PR fetch therefore
  never moves a local branch the user owns. The user's own fork PR keeps its
  head name. An unknown login counts as not the user's.
- [gh.review-decision~1] (untested: design rationale) PR construction derives
  the null-`reviewDecision` fallback once. No renderer or gate re-derives an
  approval.

- [gh.review-decision-trusted~1] The null-`reviewDecision` fallback counts
  only reviews from an owner, member or collaborator. A stranger's approval or
  change request never sets the verdict.

- [gh.self-approval-only~1] With `self_approval_only` on, a PR the user does not
  author reads as approved only when the user's own latest decision review
  approves it. The user's change request reads as changes requested. Any other
  reviewer's verdict, and GitHub's reported decision, leave it awaiting review.

- [gh.self-approval-only-scope~1] With `self_approval_only` off, or on the
  user's own PR, the review decision is GitHub's, unchanged.

- [gh.trusted-commenter~1] On the user's own PR, a thread comment or review
  counts toward `unaddressed` only from an owner, member, collaborator, bot or
  null author. Anyone else's comment is dropped before counting. Their reply
  neither raises a thread nor answers a collaborator's comment.

## CI rollup

- [gh.ci-superseded-run~1] Given a failed run of a workflow and a later passing
  run of the same workflow and event, `_pr_from_node` reads the PR as `passed`.
  The suite order never changes that verdict. Given a later run that was
  cancelled, or from another workflow, event or CI app, it still counts the
  failure. Given a later run still in progress, it reads the PR as `pending`.
  `_pr_from_node` never merges two check runs inside one suite.

## update_stale_branches

- [update-stale.trigger~1] Given every merge state, only `BEHIND` reads as
  stale. `CLEAN`, `BLOCKED`, `UNKNOWN` and `DIRTY` do not. The local
  base-distance count never feeds the trigger.
- [update-stale.mutation~1] Nothing reachable from `_update_stale_branches`
  shells a `git rebase` or a force-push. The update is the server-side
  `updatePullRequestBranch` mutation. The plain reset in `resync_to_origin` is
  the one allowed local reconciliation.
- [update-stale.cas~1] The mutation receives the fetched head oid of the PR as
  its expected-head compare-and-swap argument. The method is REBASE.
- [update-stale.scope~1] Only the two quiescent states update. An unapproved,
  unsnoozed PR stays alone. A snoozed PR updates without an approval.
- [update-stale.dismissal-gate~1] Given an approved PR whose base dismisses
  stale reviews, the update is skipped.
- [update-stale.ruleset-read~1] The dismissal verdict combines the classic
  `dismissesStaleReviews` field with an injectable ruleset verdict. A caller
  that resolves the merged effective rules can block what the classic field
  alone would allow.
- [update-stale.two-sources~1] Given a rulesets-only repo, with classic
  protection null and `branch_dismisses_stale_reviews` true, an approved update
  stays blocked. The GraphQL field alone never opens the gate.
- [update-stale.fail-closed~1] Given a ruleset lookup that answers None
  ("couldn't ask"), the update skips an approved PR. Unreadable reads as
  dismisses. A snoozed PR skips the lookup.
- [update-stale.resync~1] Given a local commit made after the fetch of the
  cycle, `resync_to_origin` refuses and the commit survives. The reset requires
  a clean tree and a HEAD still equal to the pre-update sha. A dirty-check
  alone never suffices.
