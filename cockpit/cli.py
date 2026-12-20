"""cockpit — unified console entry point (`[project.scripts] cockpit`).

A thin subcommand dispatcher over the per-feature modules. Each subcommand
lazily imports only the module it needs, so the latency-sensitive render path
(`cockpit starship <field>`, `cockpit statusline`) never pays to import the
heavy reconcile/spawn modules.

Subcommands:
  watch                 long-running daemon (Textual TUI)
  setup                 (re)install the statusLine config + Claude Code hooks/commands
  teardown              reverse setup's ~/.claude writes (run before brew uninstall)
  new    [args]         create a worktree + workspace
  close  [args]         queue a worktree + workspace teardown for the daemon
  diff   [args]         open the cwd worktree's diff in cmux's viewer
  nudge  [args]         manage nudge mutes
  status                list parked repos and queued retries (read-only)
  ports  [--all]        show who holds each port a repo declares (read-only)
  broadcast <message>   send a line of text to every idle workspace
  config inspect [args] print the effective (post-org-merge) config
  config tickets [args] print the cwd repo's resolved ticket provider + scope

Config-invoked shims — dispatched exactly like the above, but never typed:
  statusline            Claude Code statusLine shim (reads stdin → renders)
  starship <field>      starship field printer / `warm`
  idle-pill <phase>     Claude Code hook shim → cmux idle pill (stop/prompt/…)
"""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import argparse

_SUBCOMMANDS = (
    "watch",
    "setup",
    "teardown",
    "new",
    "close",
    "diff",
    "nudge",
    "status",
    "ports",
    "broadcast",
    "config",
)

# Named as literal command strings inside ~/.claude/settings.json and
# ~/.config/starship.toml by `cockpit setup`, so those spellings outlive any
# rename here (`_COCKPIT_HOOK_CMD_RE` still matches a retired `statusline` hook
# to sweep older installs). Kept out of `_SUBCOMMANDS` so the usage line lists
# only what a human types; dispatch treats both tuples identically.
_SHIM_SUBCOMMANDS = (
    "statusline",
    "starship",
    "idle-pill",
    "seed",
)


def _usage() -> str:
    return (
        "usage: cockpit <" + " | ".join(_SUBCOMMANDS) + "> [args]"
        "  (no subcommand defaults to watch)\n"
        "config-invoked shims: " + " | ".join(_SHIM_SUBCOMMANDS)
    )


def parsers() -> dict[str, argparse.ArgumentParser | None]:
    """Each subcommand's argparse parser, `None` where it takes no flags.

    Read by `scripts/check_doc_cli_drift.py`. Imports every subcommand module,
    so it stays off the dispatch path.
    """
    from cockpit import broadcast, close, config_cmd, diff, ports_cmd, spawn
    from cockpit import cockpit as daemon
    from cockpit.lib import nudge_cli

    daemon_parser = daemon.build_parser()
    table: dict[str, argparse.ArgumentParser | None] = {
        "watch": daemon_parser,
        "setup": daemon_parser,
        "new": spawn.build_parser(),
        "close": close.build_parser(),
        "diff": diff.build_parser(),
        "nudge": nudge_cli.build_parser(),
        "broadcast": broadcast.build_parser(),
        "ports": ports_cmd.build_parser(),
        "config": config_cmd.build_parser(),
    }
    for sub in (*_SUBCOMMANDS, *_SHIM_SUBCOMMANDS):
        table.setdefault(sub, None)
    return table


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] in ("-h", "--help"):
        print(_usage())
        return 0
    if argv and argv[0] in ("-V", "--version"):
        from cockpit.lib.version import running_version

        print(f"cockpit {running_version()}")
        return 0
    # Bare `cockpit` defaults to `watch` — the daemon TUI is the primary entry
    # point; every other subcommand is a hook/render shim or one-off.
    if not argv:
        argv = ["watch"]
    sub, rest = argv[0], argv[1:]

    # watch / setup share cockpit.cockpit's argparse (require_git/gh +
    # preflight live there); translate the subcommand back to its flag.
    if sub in ("watch", "setup"):
        from cockpit.cockpit import main as daemon_main

        return daemon_main([f"--{sub}", *rest])

    # statusline + starship are the hot render path — route straight to the
    # leaf module, skipping the daemon preflight that setup/starship never run.
    if sub == "teardown":
        # No argparse here, so an ignored `--help` would run the uninstall.
        if rest in (["-h"], ["--help"]):
            print("usage: cockpit teardown  (reverse setup's ~/.claude writes)")
            return 0
        if rest:
            print(f"cockpit teardown takes no arguments: {rest}", file=sys.stderr)
            return 2
        from cockpit.lib.config import teardown_claude_integration

        teardown_claude_integration()
        return 0

    if sub == "statusline":
        from cockpit.statusline import main as statusline_main

        return statusline_main()
    if sub == "starship":
        from cockpit.starship import main as starship_main

        return starship_main(["cockpit-starship", *rest])

    # idle-pill is a Claude Code hook shim — exec the packaged shell script with
    # the phase arg (stop/prompt). Kept off the render path and never fatal: a
    # Claude hook must not break a session.
    if sub == "idle-pill":
        import os
        from pathlib import Path

        script = Path(__file__).resolve().parent / "hooks" / "cmux-idle-pill.sh"
        if not script.exists():
            print(f"cockpit: idle-pill script missing at {script}", file=sys.stderr)
            return 0
        # Run via `bash` rather than execv'ing the script directly: a wheel does
        # not reliably preserve the file's exec bit, so relying on it would break
        # the hook on a fresh brew install.
        if rest[:1] == ["stop"]:
            # The script's python runs with -I and cannot import cockpit, so the
            # bg-tasks cell is written here. The payload is replayed on stdin from
            # an unlinked file so bash still replaces this process: a child would
            # outlive a hook timeout and write `idle=` late.
            import tempfile

            from cockpit.lib.claude import stash_bg_tasks

            try:
                payload = sys.stdin.buffer.read()
            except OSError:
                payload = b""
            stash_bg_tasks(payload)
            # A failed replay still execs: the script falls back on empty stdin.
            try:
                with tempfile.TemporaryFile() as replay:
                    replay.write(payload)
                    replay.seek(0)
                    os.dup2(replay.fileno(), 0)
            except OSError:
                pass
        os.execvp("bash", ["bash", str(script), *rest])  # noqa: S606
        return 0  # type: ignore[unreachable]  # execvp replaces the process

    # Run by the `/cockpit-seed` template's `!` injection, never typed.
    if sub == "seed":
        from cockpit.lib.seed_bodies import main as seed_main

        return seed_main(rest)

    if sub == "close":
        from cockpit.close import main as close_main

        return close_main(rest)

    if sub == "diff":
        from cockpit.diff import main as diff_main

        return diff_main(rest)

    if sub == "nudge":
        from cockpit.lib.nudge_cli import main as nudge_main

        return nudge_main(rest)

    if sub == "status":
        from cockpit.status import main as status_main

        return status_main(rest)

    if sub == "ports":
        from cockpit.ports_cmd import main as ports_main

        return ports_main(rest)

    if sub == "broadcast":
        from cockpit.broadcast import main as broadcast_main

        return broadcast_main(rest)

    if sub == "config":
        from cockpit.config_cmd import main as config_main

        return config_main(rest)

    if sub == "new":
        from cockpit.spawn import main as spawn_main

        return spawn_main(rest)

    print(f"cockpit: unknown subcommand {sub!r}\n{_usage()}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
