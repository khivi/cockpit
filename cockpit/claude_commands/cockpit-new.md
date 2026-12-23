---
description: "Create a git worktree + workspace for a new branch, existing PR, or Slack thread."
argument-hint: "<branch|PR|url> | --pr N | --branch X | --cwd P | --skill S [--repo R] [--name X] [--context] [--report-back] [-- <text...>]"
allowed-tools: Bash(cockpit new:*)
disable-model-invocation: true
---

Invoke the Bash tool with this exact command, then paste its stdout verbatim.
Don't claim success without a `workspace <name> spawned at <path>` or
`attached existing workspace <name>` line:

```bash
cockpit new $ARGUMENTS
```

**Quote free text; pass everything else as typed.** Everything after `--`, and
any `--context` value, goes in single quotes, each embedded `'` written as
`'\''`: `cockpit new feat-x -- 'don'\''t touch $HOME'`.

**Bare `--context` means you write the hand-over.** The CLI errors on a bare
`--context`, so replace it with `--context '<text>'` before calling Bash, and
print nothing first. If no `--repo` was typed and the work belongs in another
configured repo, add `--repo <name>`.

The hand-over is 5–12 lines carrying only what the new workspace cannot
re-derive from its repo: the goal, decisions made and why, approaches ruled
out, open questions, and exact identifiers (PRs, tickets, URLs, paths, error
strings). Mark unchecked claims as unverified. Never include a credential or
personal data: the text is stored on disk; name the env var instead.

A typed `--context '<text>'` stays verbatim; add only session material that
bears on it.

Pass `--report-back` only when the user asked for the work to come back to this
workspace, never for an unrelated new task. After handing off, do not edit the
new worktree yourself.

The seeded prompt runs in the **new workspace**. After reporting the result,
stop.
