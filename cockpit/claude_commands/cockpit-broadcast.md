---
description: "Send a line of text (often a slash command like /compact) to every idle Claude session cockpit knows about."
argument-hint: "[--dry] [--repo NAME | --worktree PATH] <message>"
allowed-tools: Bash(cockpit broadcast:*)
disable-model-invocation: true
---

Invoke the Bash tool with this command, then paste its stdout/stderr verbatim:

```bash
cockpit broadcast '<message>'
```

The message is `$ARGUMENTS` as **one** single-quoted argument, each embedded
`'` written as `'\''`; double quotes still expand backticks and `$(...)`. Move a
leading `--dry`, `--repo NAME` or `--worktree PATH` outside the quotes.

Word the message as an instruction to the session that receives it, never as
one to a relayer ("tell each to ..."). Don't reimplement the fan-out or the
idle check in bash; the command skips busy, prompting and parked sessions and
your own.

Pick the narrowest scope:

- `--dry` first, unless the user already confirmed the exact text.
- `--repo NAME` when the message only makes sense in one repo. On an unknown
  name, pick from the list it prints.
- `--worktree PATH` when the message is for one session.

A message starting with `/` opens slash-command autocomplete, and Enter submits
the **highlighted** entry. Before broadcasting a slash command for the first
time, try it on one session with `--worktree` and confirm the right command ran.
