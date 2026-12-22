---
description: "Inspect or change cockpit's nudge mutes/snoozes for a PR (mute, unmute, snooze, wake, list, status, forget, lock, unlock)."
argument-hint: "mute|unmute|snooze|wake|list|status|forget|lock|unlock [--until 2h] [--reason ...]"
allowed-tools: Bash(cockpit nudge:*)
disable-model-invocation: true
---

Invoke the Bash tool with this exact command, then paste its stdout verbatim:

```bash
cockpit nudge $ARGUMENTS
```

Pass every token as typed except a `--reason` value, which is free text: put
it in single quotes, each embedded `'` written as `'\''`
(`--reason 'waiting on the reviewer'\''s call'`).

Run it from inside the PR's worktree. Per-PR commands act on the current
branch's PR and take no PR argument.
