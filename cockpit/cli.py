from __future__ import annotations

import importlib
import os
import sys
from pathlib import Path
from typing import TYPE_CHECKING, cast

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
# spelled inside installed settings.json / starship.toml, so they must outlive any rename
_SHIM_SUBCOMMANDS = ("statusline", "starship", "idle-pill", "seed")

# subcommand -> module holding main(argv)
_MODULES = {
    "close": "cockpit.close",
    "diff": "cockpit.diff",
    "nudge": "cockpit.lib.nudge_cli",
    "status": "cockpit.status",
    "ports": "cockpit.ports_cmd",
    "broadcast": "cockpit.broadcast",
    "config": "cockpit.config_cmd",
    "new": "cockpit.spawn",
    "seed": "cockpit.lib.seed_bodies",
}


def _usage() -> str:
    return (
        "usage: cockpit <" + " | ".join(_SUBCOMMANDS) + "> [args]"
        "  (no subcommand defaults to watch)\n"
        "config-invoked shims: " + " | ".join(_SHIM_SUBCOMMANDS)
    )


def parsers() -> dict[str, argparse.ArgumentParser | None]:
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


# `-> None`, not NoReturn: tests stub execvp, so main's `return 0` after it is live.
def _exec_bash(script: Path, rest: list[str]) -> None:
    # via bash: wheels do not reliably keep the exec bit
    os.execvp("bash", ["bash", str(script), *rest])  # noqa: S606


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] in ("-h", "--help"):
        print(_usage())
        return 0
    if argv and argv[0] in ("-V", "--version"):
        from cockpit.lib.version import running_version

        print(f"cockpit {running_version()}")
        return 0
    sub, rest = (argv[0], argv[1:]) if argv else ("watch", [])

    if sub in ("watch", "setup"):
        from cockpit.cockpit import main as daemon_main

        return daemon_main([f"--{sub}", *rest])
    if sub == "teardown":
        # no argparse here, so an ignored --help would run the uninstall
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
    if sub == "idle-pill":
        script = Path(__file__).resolve().parent / "hooks" / "cmux-idle-pill.sh"
        if not script.exists():
            print(f"cockpit: idle-pill script missing at {script}", file=sys.stderr)
            return 0
        if rest[:1] == ["stop"]:
            # The script's python runs with -I and cannot import cockpit, so the
            # bg-tasks cell is written here. Replay the payload on stdin so bash
            # still replaces this process: a child would outlive a hook timeout.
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
        _exec_bash(script, rest)
        return 0
    if sub in _MODULES:
        return cast("int", importlib.import_module(_MODULES[sub]).main(rest))

    print(f"cockpit: unknown subcommand {sub!r}\n{_usage()}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
