---
paths:
  - "cockpit/spawn.py"
  - "cockpit/lib/{prompts,templates,slack,claude,cache,codename,git}.py"
  - "cockpit/prompts/**"
  - "cockpit/orchestrators/cycle.py"
---

# Spawn, prompt and session-cell rules

## The daemon creates worktrees in the background — never blocking the tick on `git`

`cycle.py::_spawn_missing_workspaces` shells out via module dispatch in a detached `Popen(start_new_session=True)`:

- My PR with no worktree runs `cockpit new --pr <n> --repo <name>`. Always on.
- `review_prs` (per-repo, default false) spawns every coworker open PR without a worktree. Dependabot PRs are excluded unless `"dependabot": true`. External (non-collaborator) PRs are excluded unless `"review_external": true`, because a fork PR's body and diff are untrusted and a Bash-capable agent on them risks prompt injection. The gates are independent.

The seeded first turn is the configurable `skills.review`, run dry: report findings, ask before posting. `skills.plan` and `skills.actions` are sibling seams, each followed by the shared `plan_tail.txt` gate.

All four `skills` fields default to unset and fall back to prose cockpit ships, because a command default (even built-in `/review`) lives outside the wheel and can contradict `review.txt`'s dry-run rule. The fallback is `review_prose.txt`, rendered into `review.txt`'s `{lead}` slot by `prompts.py::review_lead`, the one resolver for `spawn._review_prompt` and `build_pr_prompt`'s coworker branch. **Do not** re-add a default naming any command. **Do not** copy the dry-run tail into `review_prose.txt`.

`_bg_spawn_pr` guards in-flight launches in `pill_state` and logs to `$COCKPIT_HOME/spawn.log`.

`_too_young_to_adopt` refuses a worktree younger than `_SPAWN_ADOPT_GRACE_SECONDS` (120s), because `cockpit new` creates worktree and workspace in two steps and a poll between them spawns a second Claude.

- Guard both attach paths. The `--pr` form races too.
- Use age, not a lock or spawn-side registration.
- Fail open: an unstattable path reads as old. **Do not** invert that. Not configurable.

A coworker's PR is review-mode, never author-mode. `PR.mine` defaults to true. `nudge_issue` requires `mine`, which also quiets the 🔔, while pills, cells and the Issue column still show the issue. `build_pr_prompt` branches on `mine`, so a coworker's PR gets `review.txt`, not `pr_authority.txt`'s force-push grant. **Do not** add a nudge or authority grant keyed on the worktree's existence alone.

`use_worktree: false` repos opt out of all of the above. It defaults to true. `_spawn_missing_workspaces` early-returns for them. The row shows only while a workspace is open on it, and `n` starts one. Read it as `not repo.get("use_worktree", True)`: a bare `.get()` treats an unconfigured repo as opted out. **Do not** let these repos reach any auto-spawn.

## Slack thread source — codename branch, MCP-delegated fetch, no `claude mcp list` probe

A Slack permalink classifies as `slack` mode, user-initiated only. Spawn synthesizes a codename branch seeded on the thread's identity (channel id + message ts), not the URL, so re-spawns are idempotent. `_slack_prompt` delegates the read to the in-session MCP. **Never** add a `claude mcp list` pre-flight gate: it reads managed connectors as absent while they handshake and would silently disable the feature. The prompt's retry-then-STOP logic handles an absent connector, in `prompts/linear.txt` as in `prompts/jira.txt`. **Do not** reintroduce a gating pre-flight for any provider. The one sanctioned reader is `lib/mcp.py`, which decides nothing.

## Prompt prose lives in packaged `cockpit/prompts/*.txt`, not Python string lists

Prompts render via `templates.render(name, **slots)`. Templates hold static prose and `{slots}` only. The Python builder owns control flow, picks the template and builds conditional blocks as slots. A missing slot raises `KeyError`. **Do not** re-inline prose into Python lists or add conditionals to a `.txt`. hatchling ships only VCS-tracked files, so `git add` new templates.

`plan_tail.txt` and the `plan_only.txt` fallback tell the session to write `plan.md` in the worktree root. The gate's no-code rule must carve that file out, or the two lines contradict. **Do not** teach it to commit the file. Spawned repos lack our `.gitignore`, so `spawn.py::resolve_worktree` writes a root-anchored `plan.md` line into the repo's local `info/exclude` (`git.py::exclude_plan_file`). That keeps the file out of `git add -A` and out of the close guard's dirty count, and `git worktree remove` deletes it. **Do not** exempt it inside `count_dirty` instead, and **do not** write it into a repo's `.gitignore`. **Do not** promote it to a cache cell, config field, or anything the daemon reads, because a session might not have written it.

## The one cache exception: session-scoped cells (written outside the daemon)

`lib.claude.stash_from_stdin` writes `context-<sid>`, `rate-limit-5h-<sid>`, `model-<sid>`, `permission-mode-<sid>`, `transcript-path-<sid>` and `cost-<sid>` from the statusLine stdin. The daemon never reads them, except `cost-<sid>` to derive `wt-cost`. **Do not** extend this to a new cell. The daemon must never write one.

## `wt-cost` — session cost folded onto a worktree, the daemon's bridge across the two keyings

The `$` column totals what every session at a worktree has spent. Sessions are keyed by id and rows by path, so `cache.py::write_worktree_cost_cache` joins them on the fast tick into `wt-cost-<cwd>`. Renderers read only that cell.

- Join on Claude Code's project-directory slug, forwards only. It is lossy, so apply `_claude_project_slug` only from path to directory. **Do not** recover a path from a slug.
- Name the stem `wt-cost`, not `cost`, or `cost_reporting_available`'s glob latches on cockpit's own value.
- Gate the column on data, never on plan. **Do not** add a config field or detect the plan: the blob carries no tier, and some plans report `0`.
- Blank is not zero. The cell is `""` for a costless worktree, since absent means "never reported" as often as free.
