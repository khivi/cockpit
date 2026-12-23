---
paths:
  - "cockpit/spawn.py"
  - "cockpit/orchestrators/cycle.py"
---

# Background spawn rules

## The daemon creates worktrees in the background — never blocking the tick on `git`

`cycle.py::_spawn_missing_workspaces` shells out via module dispatch in a detached `Popen(start_new_session=True)`. My PR with no worktree always runs `cockpit new --pr <n> --repo <name>`. `review_prs` (per-repo, default false) does the same for coworker PRs. Dependabot PRs need `"dependabot": true`. External (non-collaborator) PRs need `"review_external": true`, because a fork PR's body and diff are untrusted and a Bash-capable agent on them risks prompt injection. The gates are independent.

The seeded first turn is `skills.review`, run dry: report findings, ask before posting. `skills.plan` and `skills.actions` are sibling seams, each followed by the shared `plan_tail.txt` gate.

All four `skills` fields default to unset and fall back to shipped prose, because a command default (even `/review`) lives outside the wheel and can contradict `review.txt`'s dry-run rule. The fallback is `review_prose.txt`, rendered into `review.txt`'s `{lead}` slot by `prompts.py::review_lead`, the one resolver for `spawn._review_prompt` and `build_pr_prompt`'s coworker branch. **Do not** re-add a default naming any command. **Do not** copy the dry-run tail into `review_prose.txt`.

`_bg_spawn_pr` guards in-flight launches in `pill_state` and logs to `$COCKPIT_HOME/spawn.log`.

`_too_young_to_adopt` refuses a worktree younger than `_SPAWN_ADOPT_GRACE_SECONDS` (120s, not configurable), because `cockpit new` creates worktree and workspace in two steps and a poll between them spawns a second Claude. Guard both attach paths (the `--pr` form races too). Use age, not a lock or spawn-side registration. Fail open: an unstattable path reads as old. **Do not** invert that.

A coworker's PR is review-mode, never author-mode. `PR.mine` defaults to true. `nudge_issue` requires `mine`, which also quiets the 🔔 while pills, cells and the Issue column still show the issue. `build_pr_prompt` branches on `mine`, so a coworker's PR gets `review.txt`, not `pr_authority.txt`'s force-push grant. **Do not** add a nudge or authority grant keyed on the worktree's existence alone.

`auto_prompt: false` (per-repo over top-level, default true) drops every first-turn prompt cockpit composes, with no exception for who opened the session or whose PR it is. `spawn.py::_run` reads it for `cockpit new`, `n` and the daemon's background creates; the daemon and `f` attaches pass it as `seed`. **Do not** add a per-path exception. A `--review` spawn stays `--review`, because the flag also sets the untrusted-tree settings. Caller-written text (`--`, `--context`) and `--skill` are not cockpit's prompt, so they still arrive. `_refresh_tracked_pills` holds the PR nudge until `transcript.has_reply`, because a nudge would otherwise be the first prompt. **Do not** use `has_conversation` there: a typed `/color` creates a transcript. The daemon and `f` share the attach helpers and print the same line: pass `actor` so `actions.jsonl` tells them apart.

`use_worktree: false` repos opt out of all of the above (default true): the row shows only while a workspace is open on it, and `n` starts one. Read it as `not repo.get("use_worktree", True)`, because a bare `.get()` treats an unconfigured repo as opted out. **Do not** let these repos reach any auto-spawn.
