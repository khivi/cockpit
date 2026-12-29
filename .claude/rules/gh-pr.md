---
paths:
  - "cockpit/lib/{gh,git}.py"
---

# GitHub PR-shape rules

## Trunk-headed PRs get a synthesized branch

`gh.py::pr_worktree_branch(number, head, base)` is the single normalizer: a head in `MAIN_BRANCHES` becomes `pr-<N>-<base-slug>`, else the head verbatim, so a `main`/`master` head never becomes the worktree branch. Apply it at the four join points, which must agree: `_pr_from_node`, `resolve_pr_branch` (fetches `refs/pull/N/head`, never touching local `main`), `list_open_pr_heads`, and `_relevant_pr_query`/`_collect_nodes`. `branch_label` strips the token. **Do not** thread `headRefName` straight into a worktree branch.

A cross-repo head the user did not author (`foreign_fork=True`) is renamed `pr-<N>-<head-slug>`, because verbatim it could name a local branch the user owns and the fetch would fast-forward it onto the fork. `_pr_from_node` drops such PRs before naming; `resolve_pr_branch` and `list_open_pr_heads` pass the flag. The user's own fork PR keeps its head name.

## A null `reviewDecision` is not "no approval" — `gh.py::_review_decision` falls back to the reviews

GitHub returns null on an approved PR when a ruleset declares the required reviewers. Defaulting it to `REVIEW_REQUIRED` hides the `approved` pill.

- A reported decision always wins. The fallback runs only on null. Exception: `self_approval_only` on a PR I do not author replaces the decision with my own latest verdict (`only_reviewer`).
- Per reviewer, latest of APPROVED, CHANGES_REQUESTED, DISMISSED wins; COMMENTED and PENDING keep the prior verdict. CHANGES_REQUESTED beats APPROVED across reviewers.
- Exclude the PR author's reviews and every Bot review, matching `_unaddressed`.
- Derive it at the one construction site, so `primary_issue`, the `approved` pill, `update_branch_skip_reason` and `wake_signature` agree. **Do not** re-derive approval at a renderer or gate.
