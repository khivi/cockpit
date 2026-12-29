---
paths:
  - "cockpit/spawn.py"
  - "cockpit/lib/{prompts,templates,slack,claude,cache,codename}.py"
  - "cockpit/prompts/**"
---

# Prompt, Slack-source and session-cell rules

## Slack thread source — codename branch, MCP-delegated fetch, no `claude mcp list` probe

A Slack permalink classifies as `slack` mode, user-initiated only. The codename branch is seeded on channel id + message ts, not the URL, so re-spawns are idempotent. `_slack_prompt` delegates the read to the in-session MCP. **Never** add a `claude mcp list` pre-flight gate: it reads managed connectors as absent while they handshake and would silently disable the feature. The prompt's retry-then-STOP logic handles an absent connector (`prompts/linear.txt`, `prompts/jira.txt`). **Do not** reintroduce a gating pre-flight for any provider. The one sanctioned reader is `lib/mcp.py`, which decides nothing.

## Prompt prose lives in packaged `cockpit/prompts/*.txt`, not Python string lists

Prompts render via `templates.render(name, **slots)`. Templates hold static prose and `{slots}` only; the Python builder owns control flow and builds conditional blocks as slots. A missing slot raises `KeyError`. **Do not** re-inline prose into Python lists or add conditionals to a `.txt`. hatchling ships only VCS-tracked files, so `git add` new templates.

`plan_tail.txt` and the `plan_only.txt` fallback tell the session to write `plan.md`, so the gate's no-code rule must carve that file out. **Do not** teach it to commit the file. `spawn.py::resolve_worktree` writes a root-anchored `plan.md` line into the repo's local `info/exclude` (`git.py::exclude_plan_file`), since spawned repos lack our `.gitignore`. That keeps it out of `git add -A` and the close guard's dirty count. **Do not** exempt it inside `count_dirty`, and **do not** write it into a repo's `.gitignore`. **Do not** promote it to a cache cell, config field, or anything the daemon reads, because a session might not have written it.

## The one cache exception: session-scoped cells (written outside the daemon)

`mod_cmd.stash` (`cockpit mod stash`) writes `context-<sid>`, `rate-limit-5h-<sid>`, `model-<sid>`, `permission-mode-<sid>`, `transcript-path-<sid>` and `cost-<sid>` from the mod's usage events. The daemon never reads them, except `cost-<sid>` to derive `wt-cost`. The one addition is `bg-tasks-<sid>`, written only by `cockpit mod stop` through `claude.py::stash_bg_tasks` from the `classic.Stop` payload. **Do not** extend this to any other new cell. The daemon must never write one.

## `wt-cost` — session cost folded onto a worktree

Sessions are keyed by id and rows by path, so `cache.py::write_worktree_cost_cache` joins them on the fast tick into `wt-cost-<cwd>`. Renderers read only that cell.

- Join on Claude Code's project-directory slug, forwards only: it is lossy, so apply `_claude_project_slug` only from path to directory. **Do not** recover a path from a slug.
- Name the stem `wt-cost`, not `cost`, or `cost_reporting_available`'s glob latches on cockpit's own value.
- Gate the column on data, never on plan. **Do not** add a config field or detect the plan: the blob carries no tier, and some plans report `0`.
- Blank is not zero: the cell is `""` for a costless worktree, since absent means "never reported" as often as free.
