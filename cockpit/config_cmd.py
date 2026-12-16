from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from cockpit.lib.config import discover_repo, load_config, ticket_mcp_server
from cockpit.lib.tickets import provider_for


def _dump(value: object) -> str:
    return json.dumps(value, indent=2, sort_keys=True, ensure_ascii=False)


def _repo_label(repo: dict) -> str:
    return repo.get("name") or Path(os.path.expanduser(repo["path"])).name


def _known(cfg: dict) -> str:
    return ", ".join(sorted(_repo_label(r) for r in cfg.get("repos", []))) or "(none)"


def _find_repo(cfg: dict, name: str) -> dict | None:
    return next((r for r in cfg.get("repos", []) if _repo_label(r).casefold() == name.casefold()), None)


def _print_credentials(cfg: dict, repo: dict) -> None:
    provider = provider_for(cfg, repo)
    # only env var names reach output, never values
    creds = {n: bool(os.environ.get(n)) for n in provider.credential_envs(cfg, repo)} if provider else {}
    if creds:
        print("credentials:")
        for name, is_set in sorted(creds.items()):
            print(f"  {name}: {'set' if is_set else 'unset'}")


def _unknown_repo(cfg: dict, name: str, verb: str) -> int:
    print(f"cockpit config {verb}: unknown repo {name!r}; configured: {_known(cfg)}", file=sys.stderr)
    return 2


def _cmd_inspect(args: argparse.Namespace) -> int:
    cfg = load_config()
    if not args.repo:
        print(_dump(cfg))
        return 0
    repo = _find_repo(cfg, args.repo)
    if repo is None:
        return _unknown_repo(cfg, args.repo, "inspect")
    print(_dump(repo))
    provider = provider_for(cfg, repo)
    print()
    print(f"tickets.provider: {provider.name if provider else 'none'}")
    _print_credentials(cfg, repo)
    return 0


def _cmd_tickets(args: argparse.Namespace) -> int:
    cfg = load_config()
    if args.repo:
        repo = _find_repo(cfg, args.repo)
        if repo is None:
            return _unknown_repo(cfg, args.repo, "tickets")
    else:
        repo = discover_repo()
        if repo is None:
            print(
                "cockpit config tickets: the cwd is not inside a configured repo; "
                f"configured: {_known(cfg)}",
                file=sys.stderr,
            )
            return 2
    print(f"repo: {_repo_label(repo)}")
    provider = provider_for(cfg, repo)
    print(f"provider: {provider.name if provider else 'none'}")
    if provider is None:
        return 0
    scopes = provider.inbox_scopes(cfg, repo)
    print(f"scope: {', '.join(scopes) if scopes else '(none declared)'}")
    print(f"mcp server: {ticket_mcp_server(cfg, repo) or '(none declared)'}")
    _print_credentials(cfg, repo)
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="cockpit config",
        description="Show the configuration cockpit actually resolved, after "
        "org defaults are merged in and tag placeholders are expanded. "
        "Read-only — reaches nothing outside this process.",
    )
    sub = p.add_subparsers(dest="cmd", required=True)
    inspect = sub.add_parser(
        "inspect",
        help="Print the effective config (post-org-merge, post-{repo}-expansion).",
    )
    inspect.add_argument(
        "--repo",
        metavar="NAME",
        help="Scope to one configured repo, named as the dashboard names it "
        "(case-insensitive), and also show its resolved ticket provider + "
        "credential env var names. Default: the whole effective config.",
    )
    inspect.set_defaults(func=_cmd_inspect)
    tickets = sub.add_parser(
        "tickets",
        help="Print the ticket tracker this repo files against — provider, the "
        "scope it files into, and which env vars hold its credentials.",
    )
    tickets.add_argument(
        "--repo",
        metavar="NAME",
        help="Scope to one configured repo by name (case-insensitive). "
        "Default: the repo the cwd belongs to.",
    )
    tickets.set_defaults(func=_cmd_tickets)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
