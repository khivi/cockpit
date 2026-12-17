---
description: Read or acknowledge diff viewer notes for this worktree
argument-hint: [--comments | --ack]
allowed-tools: Bash(cockpit diff:*)
disable-model-invocation: true
---
Run `cockpit diff $ARGUMENTS` and report its output. With `--comments`, address every note it prints, then run `cockpit diff --ack` and report what you changed.
