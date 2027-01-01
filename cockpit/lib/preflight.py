from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import NoReturn, cast

from .colors import yellow
from .config import COCKPIT_HOME, COCKPIT_RUNTIME_DIR
from .tool import resolve_tool

REQUIRED_BINARIES = ("gh", "git")
_ORG_FORBIDDEN_KEYS = ("name", "path", "org")  # identify one repo: never an org default
_UPDATE_BRANCH_METHODS = ("rebase", "merge")
_SKILL_FIELDS = ("session", "review", "plan", "actions")
# Only these two: other spellings look like ordinary filenames, and a false alarm trains users to ignore it.
_CONFLICT_MARKERS = ("conflicted copy", ".sync-conflict-")


def _die(msg: str) -> NoReturn:
    print(f"cockpit: {msg}", file=sys.stderr, flush=True)
    sys.exit(2)


def _warn(msg: str) -> None:
    print(f"{yellow('cockpit:')} {msg}", file=sys.stderr, flush=True)


def _name(repo: dict) -> str:
    return cast("str", repo.get("name") or repo.get("path", "?"))


def _validate_sidebar_colors(cfg: dict) -> None:
    from .cmux import WORKSPACE_COLORS

    for repo in cfg.get("repos", []):
        color = repo.get("sidebar_color")
        if color is not None and color not in WORKSPACE_COLORS:
            _die(
                f"repo {_name(repo)!r}: sidebar_color {color!r} is not a cmux color. "
                f"Choose one of: {', '.join(sorted(WORKSPACE_COLORS))}."
            )


def _validate_orgs(cfg: dict) -> None:
    orgs = cfg.get("orgs")
    if orgs is None:
        orgs = {}
    elif not isinstance(orgs, dict):
        _die(f"orgs must be an object of org-name → defaults, got {orgs!r}.")
    for org_name, block in orgs.items():
        if not isinstance(block, dict):
            _die(
                f"orgs[{org_name!r}] must be an object of repo defaults, got {block!r}."
            )
        for key in _ORG_FORBIDDEN_KEYS:
            if key in block:
                _die(
                    f"orgs[{org_name!r}]: {key!r} identifies one repo — "
                    "it can't be an org-wide default."
                )
    for repo in cfg.get("repos", []):
        org = repo.get("org")
        if org is None:
            continue
        if not isinstance(org, str) or not org:
            _die(f"repo {_name(repo)!r}: org must be a non-empty string, got {org!r}.")
        if org not in orgs:
            known = ", ".join(sorted(orgs)) or "none defined"
            _die(
                f"repo {_name(repo)!r}: org {org!r} has no entry in the top-level "
                f"`orgs` object (defined: {known})."
            )


def _validate_repo_bool(cfg: dict, key: str) -> None:
    for repo in cfg.get("repos", []):
        if key in repo and not isinstance(repo[key], bool):
            _die(
                f"repo {_name(repo)!r}: {key} must be true or false, got {repo[key]!r}."
            )


def _validate_ports(cfg: dict) -> None:
    for repo in cfg.get("repos", []):
        ports = repo.get("ports", [])
        if not isinstance(ports, list) or not all(
            isinstance(p, int) and not isinstance(p, bool) and 0 < p < 65536
            for p in ports
        ):
            _die(
                f"repo {_name(repo)!r}: ports must be a list of port numbers, got {ports!r}."
            )


def _validate_update_branch_method(cfg: dict) -> None:
    for scope, entry in [("", cfg), *[(_name(r), r) for r in cfg.get("repos", [])]]:
        if "update_branch_method" not in entry:
            continue
        value = entry["update_branch_method"]
        if (
            not isinstance(value, str)
            or value.strip().lower() not in _UPDATE_BRANCH_METHODS
        ):
            where = f"repo {scope!r}: " if scope else ""
            _die(
                f"{where}update_branch_method must be one of "
                f"{', '.join(_UPDATE_BRANCH_METHODS)}, got {value!r}."
            )


def _validate_global_bool(cfg: dict, key: str) -> None:
    if key in cfg and not isinstance(cfg[key], bool):
        _die(f"{key} must be true or false, got {cfg[key]!r}.")


def _validate_statusline_hide(cfg: dict) -> None:
    from .config import STATUSLINE_FIELDS

    raw = cfg.get("statusline_hide")
    if raw is None:
        return
    if not isinstance(raw, list):
        _die(f"statusline_hide must be a list of field names, got {raw!r}.")
    for field in raw:
        if not isinstance(field, str) or field not in STATUSLINE_FIELDS:
            _die(
                f"statusline_hide: {field!r} is not a statusline field. "
                f"Choose from: {', '.join(sorted(STATUSLINE_FIELDS))}."
            )


def _validate_deny_tools(cfg: dict) -> None:
    sources = [("deny_tools", cfg)] + [
        (f"repo {_name(r)!r}: deny_tools", r) for r in cfg.get("repos", [])
    ]
    for label, src in sources:
        raw = src.get("deny_tools")
        if raw is not None and (
            not isinstance(raw, list)
            or not all(isinstance(rule, str) and rule.strip() for rule in raw)
        ):
            _die(
                f"{label} must be a list of Claude Code permission rules "
                f'(e.g. ["mcp__slack", "WebFetch"]), got {raw!r}.'
            )


def _validate_field(
    cfg: dict,
    key: str,
    check: Callable[[object, str], None],
    *,
    per_repo_key_suffix: bool = True,
) -> None:
    if key in cfg:
        check(cfg[key], key)
    for repo in cfg.get("repos", []):
        if key in repo:
            where = (
                f"repo {_name(repo)!r}: {key}"
                if per_repo_key_suffix
                else f"repo {_name(repo)!r}"
            )
            check(repo[key], where)


def _validate_skills(cfg: dict) -> None:
    def _check_source(src: dict, where: str) -> None:
        block = src.get("skills")
        if block is None:
            return
        if not isinstance(block, dict):
            _die(f"{where}: skills must be an object, got {block!r}.")
        for field, val in block.items():
            if field not in _SKILL_FIELDS:
                _die(
                    f"{where}: unknown skills field {field!r} "
                    f"(allowed: {', '.join(_SKILL_FIELDS)})."
                )
            if not isinstance(val, str) or not val.startswith("/"):
                _die(
                    f"{where}: skills.{field} must be a slash command string "
                    f"(e.g. '/review'), got {val!r}."
                )

    _check_source(cfg, "config")
    for repo in cfg.get("repos", []):
        _check_source(repo, f"repo {_name(repo)!r}")


def _validate_base_remote(cfg: dict) -> None:
    def _check(val: object, where: str) -> None:
        if not isinstance(val, str) or not val.strip():
            _die(f"{where}: base_remote must be a non-empty string, got {val!r}.")

    _validate_field(cfg, "base_remote", _check)


def _validate_tickets(cfg: dict) -> None:
    from .config import VALID_TICKETS
    from .tickets import tickets_field_errors

    def _check_block(val: object, where: str) -> None:
        if isinstance(val, str):
            provider: object = val
            block: dict = {}
        elif isinstance(val, dict):
            provider = val.get("provider", "none")
            block = val
        else:
            _die(
                f"{where}: tickets must be one of {', '.join(VALID_TICKETS)} "
                f"(or an object with a `provider`), got {val!r}."
            )
        if provider not in VALID_TICKETS:
            _die(
                f"{where}: tickets provider must be one of "
                f"{', '.join(VALID_TICKETS)}, got {provider!r}."
            )
        for err in tickets_field_errors(block, str(provider)):
            _die(f"{where}: {err}")

    if "tickets" in cfg:
        _check_block(cfg["tickets"], "tickets")
    for repo in cfg.get("repos", []):
        if "tickets" in repo:
            _check_block(repo["tickets"], f"repo {_name(repo)!r}")


def _unset_credential_envs(cfg: dict, repos: list[dict | None]) -> list[str]:
    from .tickets import provider_for

    names: set[str] = set()
    for r in repos:
        provider = provider_for(cfg, r)
        if provider is not None:
            names.update(provider.credential_envs(cfg, r))
    return sorted(n for n in names if not os.environ.get(n))


def _validate_ticket_credentials(cfg: dict) -> None:
    from .tickets import provider_for

    tracked: list[dict | None] = [
        r for r in cfg.get("repos", []) if provider_for(cfg, r) is not None
    ]
    for env_name in _unset_credential_envs(cfg, tracked):
        _warn(
            f"a repo tracks tickets but {env_name} is "
            f"unset — its dev-done pill stays off and delivered tickets show "
            f"as bare ids. Export {env_name} to enable it."
        )


def _validate_trello_boards(cfg: dict) -> None:
    from .tickets import provider_for

    for repo in cfg.get("repos", []):
        provider = provider_for(cfg, repo)
        if (
            provider is None
            or not provider.scope_required
            or provider.inbox_scopes(cfg, repo)
        ):
            continue
        _warn(
            f"repo {_name(repo)!r} tracks Trello but declares no "
            f"tickets.board — its cards stay out of the ticket inbox (`T`) and a "
            f"card URL won't route to it. Set tickets.board to the board name, "
            f"or a list of them."
        )


def _validate_inbox_states(cfg: dict) -> None:
    from .config import ticket_inbox_states
    from .tickets import provider_for

    for repo in cfg.get("repos", []):
        provider = provider_for(cfg, repo)
        if (
            provider is None
            or provider.has_named_states
            or not ticket_inbox_states(cfg, repo)
        ):
            continue
        _warn(
            f"repo {_name(repo)!r} tracks GitHub issues, which "
            f"have no named states — tickets.inbox_states is ignored there; the "
            f"ticket inbox (`T`) keeps showing every open assigned issue."
        )


def _validate_ticket_close_on_merge(cfg: dict) -> None:
    from .config import ticket_close_on_merge
    from .tickets import provider_for

    repos = cfg.get("repos", [])
    on_repos: list[dict | None] = [
        r
        for r in repos
        if ticket_close_on_merge(cfg, r) and provider_for(cfg, r) is not None
    ]
    if not repos and ticket_close_on_merge(cfg) and provider_for(cfg) is not None:
        on_repos = [None]
    if not on_repos:
        return
    for env_name in _unset_credential_envs(cfg, on_repos):
        _warn(
            f"tickets.close_on_merge is enabled but "
            f"{env_name} is unset — linked tickets won't transition "
            f"on merge. Export {env_name} to enable it."
        )


def _warn_cockpit_not_on_path() -> None:
    if shutil.which("cockpit") is None:
        _warn(
            "the `cockpit` command is not on PATH. The "
            "daemon runs, but the cockpit mod falls back to it. "
            "Install with `brew install khivi/cockpit/cockpit`."
        )


CLAUDE_FLOOR = (2, 1, 352)
_CLAUDE_VERSION_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)")


def _warn_claude_floor() -> None:
    floor = ".".join(map(str, CLAUDE_FLOOR))
    try:
        proc = subprocess.run(
            ["claude", "--version"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        m = (
            _CLAUDE_VERSION_RE.match(proc.stdout.strip())
            if proc.returncode == 0
            else None
        )
    except (OSError, subprocess.TimeoutExpired):
        m = None
    if m is not None and tuple(int(g) for g in m.groups()) >= CLAUDE_FLOOR:
        return
    found = f"found {m.group(0)}" if m else "could not read `claude --version`"
    print(
        f"{yellow('cockpit:')} the cockpit mod needs Claude Code {floor} or newer "
        f"({found}). Without it there is no footer, no idle pills and no "
        "delivery to sessions.",
        file=sys.stderr,
        flush=True,
    )


_RETIRED_KEYS: dict[str, str] = {
    "use_cship": "`use_cship` is retired and ignored: the cockpit mod draws the footer. "
    "Remove it from config.json.",
}


def _warn_retired_keys(cfg: dict) -> None:
    for key, message in _RETIRED_KEYS.items():
        if key in cfg:
            print(f"{yellow('cockpit:')} {message}", file=sys.stderr, flush=True)


_RETIRED_FOOTER_CONFIGS: dict[str, str] = {
    "cship.toml": "still calls cockpit, which no longer feeds cship. "
    "Delete it if nothing else uses cship.",
    "starship.toml": "still calls `cockpit starship`, which now prints nothing. "
    "Remove those modules.",
}


def _warn_retired_footer_configs() -> None:
    base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    for name, message in _RETIRED_FOOTER_CONFIGS.items():
        path = base / name
        try:
            text = path.read_text(errors="replace")
        except OSError:
            continue
        if "cockpit" in text:
            print(f"{yellow('cockpit:')} {path} {message}", file=sys.stderr, flush=True)


def _warn_sync_conflicts() -> None:
    try:
        found = sorted(
            p
            for p in COCKPIT_HOME.rglob("*")
            if p.is_file() and any(m in p.name for m in _CONFLICT_MARKERS)
        )
    except OSError:
        return
    if not found:
        return
    shown = ", ".join(p.name for p in found[:3])
    more = f" (+{len(found) - 3} more)" if len(found) > 3 else ""
    _warn(
        f"{len(found)} sync-conflict file(s) in "
        f"{COCKPIT_HOME}: {shown}{more}. A conflicted copy means an edit on one "
        "machine was overwritten by another and now lives in a file nothing "
        "reads — reconcile it by hand, then delete it. Cockpit's pidfile and "
        "close-request queue are machine-local and must not be synced."
    )


def _warn_legacy_runtime_state() -> None:
    # Legacy files are deliberately neither read nor deleted (another machine may still use them).
    legacy_pid = COCKPIT_HOME / "cockpit.pid"
    legacy = [p for p in (legacy_pid, COCKPIT_HOME / "state") if p.exists()]
    if not legacy:
        return
    names = ", ".join(p.name for p in legacy)
    _warn(
        f"leftover machine-local state in {COCKPIT_HOME} "
        f"({names}). The pidfile and close-request queue now live in "
        f"{COCKPIT_RUNTIME_DIR} — these are no longer read. Delete them once "
        "every machine sharing this directory is upgraded."
    )
    try:
        old_pid = int(legacy_pid.read_text().strip())
        os.kill(old_pid, 0)
    except (OSError, ValueError):
        return
    _warn(
        f"pid {old_pid} from that legacy pidfile is still "
        "ALIVE. If that is a pre-upgrade cockpit on this machine, stop it before "
        "continuing — it holds the old pidfile, this build claims the new one, "
        "and two daemons would both spawn workspaces and nudge."
    )


def _warn_unresolvable_base(cfg: dict) -> None:
    from .git import origin_base_resolves

    for repo in cfg.get("repos", []):
        if not repo.get("use_worktree", True) or not repo.get("path"):
            continue
        path = Path(repo["path"]).expanduser()
        base = repo.get("default_base", "main")
        if not path.exists() or origin_base_resolves(path, base):
            continue
        _warn(
            f"repo {_name(repo)!r}: origin/{base} does not resolve "
            "(looks like `git clone --bare` — no origin/* tracking refs). "
            "Spawning worktrees will fail. Fix: "
            f"git -C {path} config remote.origin.fetch "
            f"'+refs/heads/*:refs/remotes/origin/*' && git -C {path} fetch origin"
        )


def _warn_unauthenticated_hosts(cfg: dict) -> None:
    from .gh import gh_run
    from .git import origin_host

    hosts = {
        origin_host(path)
        for repo in cfg.get("repos", [])
        if (path := Path(repo.get("path", "")).expanduser()).is_dir()
    }
    hosts.discard("")
    for host in sorted(hosts):
        res = gh_run(["auth", "token", "--hostname", host])
        if res.returncode != 0:
            _warn(
                f"`gh` has no token for {host} — that host's "
                "repos will render as having no PRs (its API answers with an empty "
                f"result set, not an error). Fix: gh auth login --hostname {host}"
            )


def _validate_workspace_backend() -> None:
    from .capabilities import REQUIRED_CAPABILITIES, REQUIRED_VERBS, probe

    if resolve_tool() != "cmux":
        return
    found = probe()
    if not found.verbs:
        return  # cmux not answering: no version verdict
    missing_verbs = found.missing_verbs()
    if missing_verbs:
        tiers = sorted({REQUIRED_VERBS[v] for v in missing_verbs})
        _warn(
            f"cmux is missing {', '.join(f'`{v}`' for v in missing_verbs)} — "
            f"{', '.join(tiers)} disabled. Upgrade cmux."
        )
    # must stay above the capabilities early return: an old cmux lacks both
    if "diff" not in found.verbs:
        _warn(
            "this cmux has no `diff` verb — `cockpit diff` cannot render. Upgrade cmux."
        )
    elif not found.browser_enabled:
        _warn(
            "the cmux browser is disabled — "
            "`cockpit diff` cannot render. Enable it with "
            "`cmux enable-browser`, or use p to open the PR."
        )
    if not found.supports_capabilities:
        _warn(
            "this cmux predates `cmux capabilities` — "
            "cockpit can't negotiate features and assumes none are available. "
            "Upgrade cmux."
        )
        return
    missing_caps = found.missing_capabilities()
    if missing_caps:
        tiers = sorted({REQUIRED_CAPABILITIES[c] for c in missing_caps})
        _warn(
            f"cmux does not offer {', '.join(missing_caps)} — "
            f"{', '.join(tiers)} disabled. Upgrade cmux."
        )


def validate_config(cfg: dict) -> None:
    from .config import apply_org_defaults

    _validate_orgs(cfg)
    apply_org_defaults(cfg)  # idempotent; validators below must see effective values
    _validate_sidebar_colors(cfg)
    for key in (
        "review_prs",
        "use_worktree",
        "auto_prompt",
        "dependabot",
        "review_external",
        "update_stale_branches",
    ):
        _validate_repo_bool(cfg, key)
    _validate_update_branch_method(cfg)
    _validate_ports(cfg)
    _validate_skills(cfg)
    _validate_base_remote(cfg)
    _validate_global_bool(cfg, "use_slack")
    _validate_global_bool(cfg, "self_approval_only")
    _validate_global_bool(cfg, "auto_prompt")
    _validate_global_bool(cfg, "update_stale_branches")
    _validate_statusline_hide(cfg)
    _validate_deny_tools(cfg)
    _validate_tickets(cfg)
    _validate_ticket_credentials(cfg)
    _validate_trello_boards(cfg)
    _validate_inbox_states(cfg)
    _validate_ticket_close_on_merge(cfg)


def preflight(cfg: dict, *, for_setup: bool = False) -> None:
    for binary in REQUIRED_BINARIES:
        if shutil.which(binary) is None:
            _die(f"`{binary}` not found on PATH (required)")
    _warn_cockpit_not_on_path()

    _warn_claude_floor()
    _warn_retired_keys(cfg)
    _warn_retired_footer_configs()

    validate_config(cfg)
    _warn_sync_conflicts()
    _warn_legacy_runtime_state()
    _warn_unresolvable_base(cfg)

    if cfg.get("tool", "auto") == "auto":
        resolved = resolve_tool()
        if resolved == "limux":
            _warn(
                "cmux not found — using limux. "
                "Side panel disabled (limux lacks pill support); "
                "the footer and slash commands work. "
                "Set 'tool': 'cmux' in config to require cmux instead."
            )
        elif resolved == "none":
            _warn(
                "no workspace tool on PATH (cmux/limux) — "
                "running cache-only mode. Footer/statusline works; "
                "side panel and workspace spawning disabled. "
                "Set 'tool': 'none' in config to suppress this warning."
            )
    if not for_setup:
        preflight_daemon_checks(cfg)


def preflight_daemon_checks(cfg: dict) -> None:
    """Checks `cockpit setup` skips: it may be about to install the backend.
    `main` reruns them alone after setup, so the shared warnings in `preflight`
    are not repeated."""
    _warn_unauthenticated_hosts(cfg)
    _validate_workspace_backend()
