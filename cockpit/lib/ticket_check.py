"""Diagnoses one ticket-inbox bucket: provider, credentials (names only), connection, scope, MCP."""

from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from .config import ticket_mcp_server
from .mcp import list_mcp_servers
from .tickets import provider_for


@dataclass(frozen=True)
class RepoCheck:
    repo: str
    provider: str = ""
    credentials: dict[str, bool] = field(default_factory=dict)
    scopes: list[str] = field(default_factory=list)
    mcp_server: str = ""
    connected: bool | None = None  # None: never asked (no provider)
    unknown_scopes: list[str] | None = None  # None: tracker couldn't be asked
    mcp_health: str | None = None  # "" = not listed, None = probe couldn't run


def _bucket(repo: dict) -> str:
    return str(repo.get("org") or repo.get("name") or "")


def bucket_repos(cfg: dict, bucket: str) -> list[dict]:
    return [r for r in cfg.get("repos", []) or [] if _bucket(r) == bucket]


def all_buckets(cfg: dict) -> list[str]:
    return sorted({_bucket(r) for r in cfg.get("repos", []) or []} - {""})


def _repo_label(repo: dict) -> str:
    return str(repo.get("name") or Path(os.path.expanduser(repo["path"])).name)


def _mcp_health(server: str, repo_dir: str, cache: dict | None) -> str | None:
    if not server:
        return None
    if cache is None:
        cache = {}
    if repo_dir not in cache:
        cache[repo_dir] = list_mcp_servers(repo_dir=repo_dir)
    listing = cache[repo_dir]
    return None if listing is None else listing.get(server, "")


def check_repo(
    cfg: dict, repo: dict, *, mcp_cache: dict[str, dict[str, str] | None] | None = None
) -> RepoCheck:
    label = _repo_label(repo)
    provider = provider_for(cfg, repo)
    if provider is None:
        return RepoCheck(repo=label)
    scopes = list(provider.inbox_scopes(cfg, repo))
    repo_dir = str(Path(os.path.expanduser(repo["path"])))
    connected = provider.whoami(cfg, repo, repo_dir) is not None
    known = provider.verify_scopes(scopes, cfg=cfg, repo_entry=repo) if connected else None
    server = ticket_mcp_server(cfg, repo) or ""
    return RepoCheck(
        repo=label,
        provider=provider.name,
        credentials={n: bool(os.environ.get(n)) for n in provider.credential_envs(cfg, repo)},
        scopes=scopes,
        mcp_server=server,
        connected=connected,
        unknown_scopes=None if known is None else [s for s in scopes if s not in known],
        mcp_health=_mcp_health(server, repo_dir, mcp_cache),
    )


def check_bucket(
    cfg: dict, bucket: str, *, on_repo: Callable[[str], None] | None = None
) -> list[RepoCheck]:
    cache: dict = {}
    out = []
    for repo in bucket_repos(cfg, bucket):
        if on_repo is not None:
            on_repo(_repo_label(repo))
        out.append(check_repo(cfg, repo, mcp_cache=cache))
    return out


def _mcp_verdict(health: str | None) -> str:
    if health is None:
        return "not checked (`claude mcp list` could not be read)"
    if not health:
        return (
            "`claude mcp list` does not name it — check the spelling, or the "
            "scope it is registered in (a managed connector can also read as "
            "absent while it is still connecting)"
        )
    if health == "connected":
        return "connected"
    return f"{health} — Claude Code lists it but cannot use it"


def _repo_lines(c: RepoCheck) -> list[str]:
    lines = [c.repo, f"  provider: {c.provider or 'none'}"]
    if not c.provider:
        return [*lines, "  this repo tracks no tickets — it contributes none"]
    for name, is_set in sorted(c.credentials.items()):
        lines.append(f"  credential {name}: {'set' if is_set else 'UNSET'}")
    lines.append(f"  connection: {'ok' if c.connected else 'FAIL'}")
    if c.scopes:
        lines.append(f"  scope: {', '.join(c.scopes)}")
        if c.unknown_scopes is None:
            lines.append("  scope names: not checked (the tracker couldn't be asked)")
        elif c.unknown_scopes:
            lines.append(f"  scope names: FAIL — the tracker knows no {', '.join(c.unknown_scopes)}")
        else:
            lines.append("  scope names: ok")
    else:
        lines.append("  scope: (none declared)")
    lines.append(f"  mcp server: {c.mcp_server or '(none declared)'}")
    if c.mcp_server:
        lines.append(f"  mcp reachable: {_mcp_verdict(c.mcp_health)}")
    return lines


def format_report(bucket: str, checks: list[RepoCheck]) -> str:
    if not checks:
        return (
            f"No configured repo files its tickets under {bucket!r}.\n"
            "The bucket is an org name, or a repo name when the repo declares "
            "no org."
        )
    out: list[str] = []
    for c in checks:
        out.extend(_repo_lines(c))
        out.append("")
    return "\n".join(out).rstrip()
