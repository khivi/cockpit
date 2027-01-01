from __future__ import annotations

import importlib
import sys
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
# called by the mod, a pre-mod settings.json or a retired starship.toml, so they must outlive any rename
_SHIM_SUBCOMMANDS = ("mod", "statusline", "starship", "idle-pill", "seed")
# the window between `brew upgrade` and the migration `watch`/`setup` run leaves the old hooks live
_RETIRED_SHIMS = ("statusline", "idle-pill", "seed", "starship")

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
    "mod": "cockpit.mod_cmd",
}


def _usage() -> str:
    return (
        "usage: cockpit <" + " | ".join(_SUBCOMMANDS) + "> [args]"
        "  (no subcommand defaults to watch)\n"
        "config-invoked shims: " + " | ".join(_SHIM_SUBCOMMANDS)
    )


def parsers() -> dict[str, argparse.ArgumentParser | None]:
    from cockpit import broadcast, close, config_cmd, diff, mod_cmd, ports_cmd, spawn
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
        "mod": mod_cmd.build_parser(),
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
    if sub in _RETIRED_SHIMS:
        return 0
    if sub in _MODULES:
        return cast("int", importlib.import_module(_MODULES[sub]).main(rest))

    print(f"cockpit: unknown subcommand {sub!r}\n{_usage()}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
