---
name: cockpit-dev
# model: sonnet
effort: low
description: Run this worktree's cockpit build against a throwaway sandbox, so it can't fight the installed daemon or touch real worktrees. TRIGGER on "run cockpit", "try it in the TUI", "does this render right". Not for pytest or `cockpit setup`.
allowed-tools: Bash, Read, Grep
---

# cockpit-dev

Run `./dev.sh` from the repo root. It seeds `.cockpit-dev/` and execs this
worktree's build against it.

```bash
./dev.sh                 # your real repos + a copy of your real PR cache, read-only
./dev.sh --empty         # no repos — layout and keybinding work
./dev.sh -- nudge list   # any other subcommand, same sandbox
./dev.sh --claude        # second pane: claude loading this worktree's mod, same sandbox
```

`--claude` layers a session-only `--settings` over `~/.claude/settings.json`,
so the real file is untouched. It needs a seeded sandbox, so start `./dev.sh`
first. Restarting `./dev.sh` wipes that sandbox and ends a running `--claude`
session. A pre-mod install's hooks still merge in. The footer's PR cells stay
empty, because `--dry` skips the republish. Mod slash commands run
`cockpit new`/`close` directly, bypassing `dev.sh`'s refusals: real git.

`watch` is a Textual TUI and needs a terminal. If you're in a session without
one, tell the user to run it themselves — suggest they type `! ./dev.sh` so the
output lands in the conversation, or run it in their own terminal.

## What the sandbox does and does not cover

`./dev.sh` isolates five things. Read `dev.sh`'s header comment for why each one
is load-bearing; the short version is that missing any single one reaches real
state:

| Isolated | Covers |
|---|---|
| `COCKPIT_HOME` | `config.json`, PR cache |
| `COCKPIT_RUNTIME_DIR` | `cockpit.pid`, close-request queue — a **separate** variable, because these are machine-local and deliberately do not follow `COCKPIT_HOME` |
| `TMPDIR` | footer flat cells (they live in `$TMPDIR/cockpit-cache`, not under `COCKPIT_HOME`) |
| `tool: none` | every cmux write — spawn, close, rename, set-color, workspace-group, `send` |
| `--dry` | teardown, autoclose, `git branch -D`, tracker writes, spawn, nudge, the fast tick's cmux rename/recolour, and the row keys that reach outside (`n`/`f`/`h`/`a`, which refuse) |

**Two things it does not cover, and you should say so rather than imply full
coverage:**

1. **Every cmux-facing feature is inert.** Sidebar folds, `f`/focus, `a`/ask,
   `d`/diff, colours, workspace groups — all no-ops under `tool: none`. Testing
   a change to any of those needs a real cmux, and therefore real risk. The
   sandbox is right for the table, cells, config, prompts, and the reconcile
   cycle's decisions.
2. **`gh` reads still happen** on the slow tick and spend rate limit.

## Never run `cockpit setup` from a worktree

`dev.sh` refuses it, exit 2. Setup bakes `sys.executable` — here
`.venv/bin/python` — into `~/.claude/settings.json`,
both *outside* the sandbox. When the worktree is removed, the interpreter goes
with it and the user's statusline dies. That's the "footer disappeared" bug in
AGENTS.md's `{python}` pin invariant. The fix is re-running the brew-installed
`cockpit setup`, so don't work around the refusal.

## Reading the result

Under `--dry` the daemon prints its decisions with a `[dry]` prefix instead of
acting. That output is the point: it's how you check that a change decides
correctly without letting it act. The table renders from the seeded cache, since
`--dry` suppresses cache writes.
