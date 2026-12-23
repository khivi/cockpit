---
description: "Open the current worktree's diff in cmux's viewer, or address the line notes a reviewer left in it."
argument-hint: "apply | [--branch|--staged|--unstaged|--last-turn] [--base REF]"
allowed-tools: Bash(cockpit diff:*)
disable-model-invocation: true
---

If `$ARGUMENTS` is `apply`, follow **Addressing notes** below. Otherwise invoke
the Bash tool with this exact command, then report what it printed — it names
which diff you got, which matters when the PR fallback fired:

```bash
cockpit diff $ARGUMENTS
```

The diff opens as a tab in **this** session's pane, so run it here. If it
reports the browser is disabled, run `cmux enable-browser`.

## Addressing notes

```bash
cockpit diff --comments   # 1. read them (file:line — remark)
                          # 2. address every one, in this worktree
cockpit diff --ack        # 3. retire them, once addressed
```

**Do the work before step 3.** `--ack` is irreversible and closes the diff tab.
If you cannot action a note, say so and leave it unacked.

**They never reach GitHub.** Act on them here; do not reply on the PR.
