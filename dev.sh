#!/usr/bin/env bash
# Run THIS worktree's cockpit against a throwaway sandbox, so a dev build can
# never fight the installed daemon or act on your real worktrees.
#
#   ./dev.sh                    # snapshot mode: your real repos + a copy of
#                               # your real PR cache, read-only
#   ./dev.sh --empty            # no repos at all — layout/keybinding work
#   ./dev.sh -- nudge list      # any other subcommand, same sandbox
#   ./dev.sh --claude [args]    # a claude session loading THIS worktree's mod,
#                               # against the sandbox a running ./dev.sh seeded
#                               # Restarting ./dev.sh wipes that sandbox and ends a running --claude session.
#
# Five things have to be isolated, and missing any one of them reaches your
# real state:
#
#   COCKPIT_HOME  config.json and cache/*__pr-*.json.
#   COCKPIT_RUNTIME_DIR
#                 cockpit.pid and close-requests/. A separate variable because
#                 these are machine-local and deliberately do NOT follow
#                 COCKPIT_HOME (which is often synced). Share it and
#                 `claim_pidfile` either exits 1 on the installed daemon's live
#                 PID or steals the pidfile, after which every `cockpit close`
#                 in every worktree routes into the dev build.
#   TMPDIR        the footer's flat cells live in
#                 `$TMPDIR/cockpit-cache-<uid>` (cache.py::FLAT_CACHE_DIR), NOT under
#                 COCKPIT_HOME. Leave it shared and a dev build repaints your
#                 live footer.
#   tool: none    no workspace backend, so every cmux write — spawn, close,
#                 rename, set-color, workspace-group, and `send` into a live
#                 Claude session — becomes a no-op.
#   refusals      `setup` bakes this worktree's python outside the sandbox;
#                 `new`/`close` mutate real worktrees and branches through git,
#                 which no backend gate touches. All three exit 2.
#   --dry         `tool: none` does NOT cover autoclose: `_maybe_autoclose`
#                 removes merged worktrees and runs `git branch -D` through
#                 git, not through the backend. --dry is the gate that stops
#                 it, along with the tracker writes (`gh issue close`, Linear
#                 issueUpdate, Jira transitions, Trello move_card).
#
# Not covered: `gh` reads still happen on the slow tick under --dry. They are
# reads, but they spend rate limit.
set -euo pipefail

cd "$(git rev-parse --show-toplevel)"

mode=snapshot
sandbox=".cockpit-dev"

while [ $# -gt 0 ]; do
  case "$1" in
    --snapshot) mode=snapshot; shift ;;
    --empty) mode=empty; shift ;;
    --claude) mode=claude; shift; break ;;
    --) shift; break ;;
    -h | --help)
      sed -n '2,12p' "$0" | sed 's/^# \{0,1\}//'
      exit 0
      ;;
    *) break ;;
  esac
done

if [ "$mode" = claude ]; then
  # Reuse the sandbox the other pane's dev.sh owns; never re-seed.
  if [ ! -f "$sandbox/.sandbox" ]; then
    echo "dev.sh: no sandbox yet; start \`./dev.sh\` in another pane first." >&2
    exit 2
  fi
  export COCKPIT_HOME="$PWD/$sandbox"
  export TMPDIR="$PWD/$sandbox/tmp"
  export COCKPIT_RUNTIME_DIR="$PWD/$sandbox/runtime"
  mkdir -p "$TMPDIR" "$COCKPIT_RUNTIME_DIR"
  # --settings is session-only; statusLine "true" mutes a pre-mod footer.
  # -I implies -E, which drops PYTHONPATH, so the worktree goes on sys.path in the snippet.
  venv_python="$PWD/.venv/bin/python"
  if [ ! -x "$venv_python" ]; then
    echo "dev.sh: no $venv_python; run \`uv sync\` in this worktree first." >&2
    exit 2
  fi
  settings=$("$venv_python" -I -c '
import json, os, sys
wt = sys.argv[1]
sys.path.insert(0, wt)
from cockpit.lib import config
cur = os.environ.get(config.MOD_DIRS_ENV)
if not cur:
    try:
        _, data = config._load_settings(config._settings_path())
    except OSError:
        data = None
    env = (data or {}).get("env")
    cur = env.get(config.MOD_DIRS_ENV) if isinstance(env, dict) else None
    if not isinstance(cur, str):
        cur = ""
parts = [p for p in cur.split(":") if p and not config._is_cockpit_mod_part(p)]
print(json.dumps({
    "env": {
        config.MOD_DIRS_ENV: ":".join(parts + [wt + config._MOD_SUFFIX]),
        config.MOD_ARGV_ENV: json.dumps([wt + "/.venv/bin/python", "-P", "-m", "cockpit.cli"]),
    },
    "statusLine": {"type": "command", "command": "true"},
}))' "$PWD")
  if ! command -v claude >/dev/null 2>&1; then
    echo "dev.sh: \`claude\` is not on PATH; install Claude Code first." >&2
    exit 2
  fi
  echo "dev.sh: claude with mod $PWD/cockpit/mod, COCKPIT_HOME=$COCKPIT_HOME" >&2
  echo "dev.sh: /cockpit-new and /cockpit-close run real git against the snapshot's repos." >&2
  exec claude --settings "$settings" "$@"
fi

# Default to the TUI. `--dry` is a real cockpit flag, not a dev.sh one.
if [ $# -eq 0 ]; then
  set -- watch
fi

# Force --dry on every `watch`, not only the no-args default: `./dev.sh -- watch`
# is a form the help advertises, and without the flag the daemon acts for real.
# `tool: none` does not cover autoclose, which removes worktrees and deletes
# branches through git rather than through the workspace backend.
if [ "$1" = watch ]; then
  case " $* " in
    *" --dry "*) ;;
    *) set -- "$@" --dry ;;
  esac
fi

# Announced before the guards below so the resolved argv is visible even when
# one of them refuses — `watch` silently losing its forced --dry is the failure
# worth seeing.
echo "dev.sh: cockpit $*"

# `cockpit setup` writes ~/.claude/settings.json (the mod dir and COCKPIT_ARGV)
# with `sys.executable` baked in. From this worktree that is .venv/bin/python,
# which dies with the worktree and takes the footer down with it — the
# "footer disappeared" bug in AGENTS.md's `{python}` pin invariant. The sandbox
# COCKPIT_HOME does not protect you: setup writes outside it.
for arg in "$@"; do
  if [ "$arg" = "setup" ] || [ "$arg" = "--setup" ]; then
    echo "dev.sh: refusing to run \`cockpit setup\` from a worktree." >&2
    echo "It bakes this worktree's .venv/bin/python into ~/.claude/settings.json" >&2
    echo "with this worktree's mod dir, which breaks your footer when the" >&2
    echo "worktree is removed. Run the brew-installed \`cockpit setup\` instead." >&2
    exit 2
  fi
done

# `tool: none` and `--dry` are both backend-facing; neither stops `git`. The
# sandbox config is a snapshot pointing at the REAL repos, so `cockpit new`
# runs `git worktree add` in one of them and `cockpit close` runs `git worktree
# remove` + `git branch -D` — real worktrees created and real branches deleted,
# with nothing in the sandbox to undo it. `watch --dry` already exercises both
# code paths inertly; use the brew-installed `cockpit` when you mean it.
case "$1" in
  new|close)
    echo "dev.sh: refusing to run \`cockpit $1\` from the sandbox." >&2
    echo "It mutates real worktrees and branches through git, which neither" >&2
    echo "tool=none nor --dry gates. Use the brew-installed \`cockpit $1\`." >&2
    exit 2
    ;;
esac

if [ "$1" = "watch" ] && [ ! -t 1 ]; then
  echo "dev.sh: \`watch\` is a Textual TUI and needs a terminal (it exits 2 without one)." >&2
  exit 2
fi

real_home="${COCKPIT_HOME:-$HOME/.config/cockpit}"

# Re-seed from scratch every run: a snapshot drifts the moment the real daemon
# ticks, and a half-stale sandbox is harder to reason about than a slow copy.
rm -rf "$sandbox"
mkdir -p "$sandbox/cache" "$sandbox/tmp" "$sandbox/runtime"
touch "$sandbox/.sandbox"

if [ "$mode" = snapshot ] && [ -d "$real_home/cache" ]; then
  # PR snapshots only. Nudge prefs are deliberately left behind: a mute or
  # snooze is a real decision about a real PR, and a dev build has no business
  # reading or rewriting one.
  find "$real_home/cache" -maxdepth 1 -name '*__pr-*.json' -exec cp {} "$sandbox/cache/" \;
fi

python3 - "$mode" "$real_home/config.json" "$sandbox/config.json" <<'PY'
import json
import sys

mode, src, dest = sys.argv[1], sys.argv[2], sys.argv[3]

cfg = {"repos": []}
if mode == "snapshot":
    try:
        with open(src) as fh:
            cfg = json.load(fh)
    except (OSError, json.JSONDecodeError) as e:
        print(f"dev.sh: no usable config at {src} ({e}) — starting empty", file=sys.stderr)
        cfg = {"repos": []}

# Belt and braces. --dry already gates every one of these, but they are the
# irreversible class (a closed ticket, a labelled issue, a spawned review agent
# on someone's PR), and this also covers `./dev.sh -- <subcommand>` runs that
# never go near the daemon's dry flag. Write-enabling keys only: `dev_done`
# stays, being the value a fetched ticket state is *compared* against rather
# than one anything moves a ticket to.
# `fast_skills` shells out to `claude -p` inline and `slow_skills` spawns a
# workspace running `claude` (cycle.py::_run_repo_skills) — a sandbox must start
# no agents. NOT the `skills` block, which holds only slash-command *names*
# interpolated into seed prompts and writes nothing.
DROP = {
    "close_on_merge",
    "start_label",
    "merge_done",
    "fast_skills",
    "slow_skills",
}
FALSE = {"review_prs", "dependabot", "review_external"}


def scrub(node):
    if isinstance(node, dict):
        return {
            k: (False if k in FALSE else scrub(v))
            for k, v in node.items()
            if k not in DROP
        }
    if isinstance(node, list):
        return [scrub(v) for v in node]
    return node


cfg = scrub(cfg)
cfg["tool"] = "none"

with open(dest, "w") as fh:
    json.dump(cfg, fh, indent=2)
    fh.write("\n")

print(f"dev.sh: {mode} sandbox, {len(cfg.get('repos', []))} repo(s), tool=none")
PY

export COCKPIT_HOME="$PWD/$sandbox"
export TMPDIR="$PWD/$sandbox/tmp"
# The pidfile + close-request queue do NOT follow COCKPIT_HOME (they are
# machine-local, so they must not ride a synced directory), so isolating them
# takes its own variable. Without this the dev build claims the installed
# daemon's pidfile and drains its real teardown queue.
export COCKPIT_RUNTIME_DIR="$PWD/$sandbox/runtime"

echo "dev.sh: COCKPIT_HOME=$COCKPIT_HOME"
echo "dev.sh: COCKPIT_RUNTIME_DIR=$COCKPIT_RUNTIME_DIR"
echo "dev.sh: cmux-facing features (folds, focus, a/ask, d/diff) are INERT under tool=none."

exec uv run cockpit "$@"
