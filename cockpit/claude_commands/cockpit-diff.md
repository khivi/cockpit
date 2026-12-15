---
description: Read or acknowledge diff viewer notes for this worktree
argument-hint: [apply]
allowed-tools: Bash(cockpit diff:*)
disable-model-invocation: true
---
Run `cockpit diff --comments`, address every note it prints, then run `cockpit diff --ack` and report what you changed.
