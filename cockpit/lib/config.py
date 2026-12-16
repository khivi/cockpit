from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime
from importlib.resources import files
from pathlib import Path
from typing import Any

from .git import main_worktree_path
from .jira import JIRA_API_TOKEN_ENV
from .linear import LINEAR_API_KEY_ENV
from .trello import TRELLO_API_KEY_ENV, TRELLO_API_TOKEN_ENV


def _atomic_write_text(path: Path, text: str) -> None:
    """The pid in the tmp name keeps concurrent cockpit processes from swapping contents."""
    tmp = path.parent / f"{path.name}.tmp.{os.getpid()}"
    try:
        tmp.write_text(text)
        os.replace(tmp, path)  # noqa: PTH105
    except OSError:
        with contextlib.suppress(OSError):
            tmp.unlink()
        raise


COCKPIT_HOME = Path(os.environ.get("COCKPIT_HOME", Path.home() / ".config" / "cockpit"))
CONFIG_PATH = COCKPIT_HOME / "config.json"
CACHE_DIR = COCKPIT_HOME / "cache"

# Machine-local runtime state (pidfile, queues) stays out of COCKPIT_HOME, which is often synced,
# and out of $TMPDIR, which differs per launch context. `or`: an empty override must not become ".".
COCKPIT_RUNTIME_DIR = Path(
    os.environ.get("COCKPIT_RUNTIME_DIR")
    or (Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state") / "cockpit")
)
PID_FILE = COCKPIT_RUNTIME_DIR / "cockpit.pid"
_PKG = Path(__file__).resolve().parent.parent
CONFIG_EXAMPLE = _PKG / "config.example.json"
CSHIP_DEFAULT_TOML = _PKG / "defaults" / "cship.toml"
STARSHIP_DEFAULT_TOML = _PKG / "defaults" / "starship.toml"


def stable_python(executable: str = sys.executable) -> str:
    """Maps a brew Cellar interpreter to its upgrade-proof `opt/` symlink when that exists."""
    m = re.match(r"(.*)/Cellar/([^/]+)/[^/]+/(.+)", executable)
    if not m:
        return executable
    prefix, formula, rest = m.groups()
    opt = f"{prefix}/opt/{formula}/{rest}"
    return opt if Path(opt).exists() else executable


# `-P` keeps `-m` from importing a planted `cockpit/` package from the cwd.
STARSHIP_CMD = f"{stable_python()} -P -m cockpit.cli starship"
STARSHIP_PLACEHOLDER = "__COCKPIT_STARSHIP__"
STARSHIP_THEME_PLACEHOLDER = "__COCKPIT_THEME__"
VALID_THEMES = ("dark", "light")
STATUSLINE_FIELDS = frozenset(
    {
        "model",
        "context",
        "rate-limit",
        "repo",
        "branch-identity",
        "worktree-status",
        "permission-mode",
        "cost",
        "session-time",
        "ticket",
        "pr-state",
        "pr-num",
        "pr-comments",
        "pr-checks",
        "pr-title",
        "pr-muted",
    }
)
TUI_THEME_DEFAULT = "textual-dark"


def resolve_theme(cfg: dict | None = None) -> str:
    theme = (cfg if cfg is not None else load_config()).get("theme", "dark")
    return theme if theme in VALID_THEMES else "dark"


def resolve_tui_theme(cfg: dict | None = None) -> str:
    """Not validated here: the valid set is Textual's registry, known only to the App."""
    name = (cfg if cfg is not None else load_config()).get("tui_theme")
    return name if isinstance(name, str) and name else TUI_THEME_DEFAULT


def save_tui_theme(name: str) -> None:
    try:
        data = _read_config()
    except (OSError, ValueError):
        data = {}
    _store(data, "tui_theme", name)


def _store(data: dict, key: str, value: Any) -> None:
    """Set `key` and write atomically (no-op if unchanged), then drop the process cache."""
    if data.get(key) == value:
        return
    data[key] = value
    ensure_state_dirs()
    _atomic_write_text(CONFIG_PATH, json.dumps(data, indent=2) + "\n")
    reset_config_cache()


def save_config_value(key: str, value: Any) -> None:
    try:
        data = _read_config()
    except OSError:
        data = {}
    except json.JSONDecodeError as exc:
        print(f"cockpit: config unreadable ({exc}); backing up and resetting", file=sys.stderr)
        with contextlib.suppress(OSError):
            CONFIG_PATH.rename(CONFIG_PATH.with_name(CONFIG_PATH.name + ".corrupt"))
        data = {}
    _store(data, key, value)


_CONFIG_CACHE: dict | None = None


def _read_config() -> dict:
    if not CONFIG_PATH.exists():
        return {
            "repos": [],
            "slow_poll_interval_seconds": 300,
            "fast_poll_interval_seconds": 30,
            "autoclose_age_days": 14,
            "theme": "dark",
            "tui_theme": TUI_THEME_DEFAULT,
        }
    with CONFIG_PATH.open() as f:
        data: dict = json.load(f)
        return data


def apply_org_defaults(cfg: dict) -> dict:
    """Fill each repo's unset keys from its org block, in place. Idempotent.

    Dict-valued keys (`tickets`, `skills`) union per field one level deep, repo winning, and are
    always copied so sibling repos never alias one org block."""
    orgs = cfg.get("orgs")
    if not isinstance(orgs, dict):
        return cfg
    for repo in cfg.get("repos", []):
        org = repo.get("org")
        defaults = orgs.get(org) if isinstance(org, str) else None
        if not isinstance(defaults, dict):
            continue
        for key, val in defaults.items():
            own = repo.get(key)
            if isinstance(val, dict) and isinstance(own, dict):
                repo[key] = {**val, **own}
            elif isinstance(val, dict) and key not in repo:
                repo[key] = dict(val)
            else:
                repo.setdefault(key, val)
    return cfg


# Plain str.replace token, not str.format: a tag may contain unrelated braces.
REPO_TAG_TOKEN = "{repo}"  # noqa: S105


def expand_sidebar_tags(cfg: dict) -> dict:
    for repo in cfg.get("repos", []):
        tag = repo.get("sidebar_tag")
        if not isinstance(tag, str) or REPO_TAG_TOKEN not in tag:
            continue
        name = repo.get("name") or Path(os.path.expanduser(repo.get("path", ""))).name
        repo["sidebar_tag"] = tag.replace(REPO_TAG_TOKEN, name)
    return cfg


def repos_grouped_by_org(cfg: dict) -> list[dict]:
    """Same-org repos adjacent, each org at its first member's position; org-less repos keep theirs."""
    repos = list(cfg.get("repos", []) or [])
    first: dict[str, int] = {}
    order: list[int] = []
    for i, repo in enumerate(repos):
        org = repo.get("org")
        org = org if isinstance(org, str) and org else ""
        order.append(first.setdefault(org, i) if org else i)
    return [repo for _, repo in sorted(zip(order, repos, strict=True), key=lambda pair: pair[0])]


def load_config() -> dict:
    """Read once per process; edits are picked up on the next start."""
    global _CONFIG_CACHE
    if _CONFIG_CACHE is None:
        _CONFIG_CACHE = expand_sidebar_tags(apply_org_defaults(_read_config()))
    return _CONFIG_CACHE


def reset_config_cache() -> None:
    global _CONFIG_CACHE
    _CONFIG_CACHE = None


def ensure_state_dirs() -> None:
    for p in (COCKPIT_HOME, CACHE_DIR, COCKPIT_RUNTIME_DIR):
        p.mkdir(parents=True, exist_ok=True)
    if not CONFIG_PATH.exists():
        # Empty config, not the example: its placeholder repos would error every daemon tick.
        CONFIG_PATH.write_text(json.dumps({"repos": []}, indent=2) + "\n")


def discover_repo() -> dict | None:
    main = main_worktree_path()
    if main is None:
        return None
    for repo in load_config().get("repos", []):
        if Path(repo["path"]).expanduser().resolve() == main:
            return repo
    return None


def find_repo_by_name(name: str) -> dict | None:
    return next((r for r in load_config().get("repos", []) if r.get("name") == name), None)


def find_repos_by_ticket_key(identifier: str) -> list[dict]:
    """Repos whose `tickets.keys` hold the `<PREFIX>-<digits>` prefix of `identifier`, casefolded.
    Never picks a winner among several."""
    from .linear import LINEAR_RE_CI

    if not LINEAR_RE_CI.fullmatch(identifier):
        return []
    prefix = identifier.split("-", 1)[0].upper()
    return [
        r
        for r in load_config().get("repos", [])
        if any(str(k).upper() == prefix for k in linear_team_keys(repo_entry=r))
    ]


def find_repo_by_nwo(nwo: str) -> dict | None:
    """Match `owner/name` against each repo's origin URL (SSH or HTTPS GitHub forms)."""
    target = nwo.lower().removesuffix(".git")
    pat = re.compile(r"github\.com[:/]([^/]+/[^/]+?)(?:\.git)?$")
    for r in load_config().get("repos", []):
        path = Path(r["path"]).expanduser()
        if not path.exists():
            continue
        res = subprocess.run(
            ["git", "-C", str(path), "config", "--get", "remote.origin.url"],
            capture_output=True,
            text=True,
        )
        if res.returncode != 0:
            continue
        m = pat.search(res.stdout.strip())
        if m and m.group(1).lower() == target:
            found: dict = r
            return found
    return None


def _skills_field(cfg: dict | None, repo_entry: dict | None, field: str) -> str | None:
    """repo -> global; a non-string or blank value falls through."""
    for src in (repo_entry, cfg if cfg is not None else load_config()):
        block = (src or {}).get("skills")
        v = block.get(field) if isinstance(block, dict) else None
        if isinstance(v, str) and v.strip():
            return v.strip()
    return None


def prompt_prefix() -> str:
    return _skills_field(load_config(), None, "session") or ""


def review_command(cfg: dict | None = None, repo_entry: dict | None = None) -> str:
    return _skills_field(cfg, repo_entry, "review") or ""


def plan_command(cfg: dict | None = None, repo_entry: dict | None = None) -> str:
    return _skills_field(cfg, repo_entry, "plan") or ""


def actions_command(cfg: dict | None = None, repo_entry: dict | None = None) -> str:
    return _skills_field(cfg, repo_entry, "actions") or ""


VALID_TICKETS = ("none", "linear", "github", "jira", "trello")
GITHUB_DEV_DONE_DEFAULT = "ready for review"
JIRA_DEV_DONE_DEFAULT = "Dev Done"


def _tickets_block(src: dict | None) -> dict:
    """A bare string is shorthand for `{"provider": <str>}`."""
    val = (src or {}).get("tickets")
    if isinstance(val, str):
        return {"provider": val}
    return val if isinstance(val, dict) else {}


def _tickets_field(cfg: dict | None, repo_entry: dict | None, field: str) -> object | None:
    """Per-field repo -> global, so a global default survives a repo block that sets other fields."""
    rb = _tickets_block(repo_entry)
    if field in rb:
        return rb[field]
    gb = _tickets_block(cfg if cfg is not None else load_config())
    return gb.get(field) if field in gb else None


def _str_field(cfg, repo_entry, field: str, default):
    val = _tickets_field(cfg, repo_entry, field)
    return val.strip() if isinstance(val, str) and val.strip() else default


def _list_field(cfg, repo_entry, field: str) -> list[str]:
    """A bare string is a one-item list; blanks and non-strings are dropped."""
    val = _tickets_field(cfg, repo_entry, field)
    if isinstance(val, str):
        val = [val]
    return [s.strip() for s in val if isinstance(s, str) and s.strip()] if isinstance(val, list) else []


def tickets(cfg: dict | None = None) -> str:
    val = _tickets_block(cfg if cfg is not None else load_config()).get("provider")
    return str(val) if val in VALID_TICKETS else "none"


def repo_tickets(cfg: dict | None = None, repo_entry: dict | None = None) -> str:
    provider = _tickets_field(cfg, repo_entry, "provider")
    return str(provider) if provider in VALID_TICKETS else "none"


def github_dev_done(cfg: dict | None = None, repo_entry: dict | None = None) -> str:
    return _str_field(cfg, repo_entry, "dev_done", GITHUB_DEV_DONE_DEFAULT)


def linear_team_keys(cfg: dict | None = None, repo_entry: dict | None = None) -> list[str]:
    keys = _tickets_field(cfg, repo_entry, "keys")
    return [str(k) for k in keys] if isinstance(keys, list) else []


def ticket_mcp_server(cfg: dict | None = None, repo_entry: dict | None = None) -> str | None:
    return _str_field(cfg, repo_entry, "mcp_server", None)


def linear_project(cfg: dict | None = None, repo_entry: dict | None = None) -> str | None:
    return _str_field(cfg, repo_entry, "project", None)


def github_start_label(cfg: dict | None = None, repo_entry: dict | None = None) -> str | None:
    return _str_field(cfg, repo_entry, "start_label", None)


def ticket_close_on_merge(cfg: dict | None = None, repo_entry: dict | None = None) -> bool:
    return bool(_tickets_field(cfg, repo_entry, "close_on_merge"))


def ticket_inbox_states(cfg: dict | None = None, repo_entry: dict | None = None) -> list[str]:
    return _list_field(cfg, repo_entry, "inbox_states")


def base_remote(cfg: dict | None = None, repo_entry: dict | None = None) -> str:
    """Remote of the footer's `<remote>/<base>` measurement; push and worktree creation stay on origin."""
    for src in (repo_entry, cfg if cfg is not None else load_config()):
        v = (src or {}).get("base_remote")
        if isinstance(v, str) and v.strip():
            return v.strip()
    return "origin"


def review_external(repo_entry: dict) -> bool:
    return bool(repo_entry.get("review_external"))


def deny_tools(cfg: dict | None = None, repo_entry: dict | None = None) -> list[str]:
    """Global and repo lists are unioned: a deny is a floor a repo list must not lower."""
    cfg = cfg if cfg is not None else load_config()
    rules: list[str] = []
    for src in (cfg, repo_entry or {}):
        for rule in src.get("deny_tools") or []:
            if isinstance(rule, str) and rule.strip() and rule.strip() not in rules:
                rules.append(rule.strip())
    return rules


def update_stale_branches(cfg: dict, repo_entry: dict | None = None) -> bool:
    if repo_entry is not None and "update_stale_branches" in repo_entry:
        return bool(repo_entry.get("update_stale_branches"))
    return bool(cfg.get("update_stale_branches"))


def update_branch_method(cfg: dict, repo_entry: dict | None = None) -> str:
    raw = repo_entry.get("update_branch_method") if repo_entry is not None else None
    if raw is None:
        raw = cfg.get("update_branch_method")
    value = str(raw or "rebase").strip().upper()
    return value if value in ("REBASE", "MERGE") else "REBASE"


def statusline_hidden(cfg: dict | None = None) -> set[str]:
    raw = (cfg if cfg is not None else load_config()).get("statusline_hide")
    if not isinstance(raw, list):
        return set()
    return {x.strip() for x in raw if isinstance(x, str) and x.strip()}


def use_slack() -> bool:
    return bool(load_config().get("use_slack", False))


def linear_dev_done(cfg: dict | None = None, repo_entry: dict | None = None) -> str:
    return _str_field(cfg, repo_entry, "dev_done", "Dev Done")


def linear_merge_done(cfg: dict | None = None, repo_entry: dict | None = None) -> str:
    return _str_field(cfg, repo_entry, "merge_done", "Done")


def linear_token_env(cfg: dict | None = None, repo_entry: dict | None = None) -> str:
    return _str_field(cfg, repo_entry, "token_env", LINEAR_API_KEY_ENV)


def linear_api_key(cfg: dict | None = None, repo_entry: dict | None = None) -> str:
    return os.environ.get(linear_token_env(cfg, repo_entry)) or ""


def jira_site_url(cfg: dict | None = None, repo_entry: dict | None = None) -> str:
    return _str_field(cfg, repo_entry, "site_url", "").rstrip("/")


def jira_email(cfg: dict | None = None, repo_entry: dict | None = None) -> str:
    return _str_field(cfg, repo_entry, "email", "")


def jira_token_env(cfg: dict | None = None, repo_entry: dict | None = None) -> str:
    return _str_field(cfg, repo_entry, "token_env", JIRA_API_TOKEN_ENV)


def jira_api_token(cfg: dict | None = None, repo_entry: dict | None = None) -> str:
    return os.environ.get(jira_token_env(cfg, repo_entry)) or ""


def jira_dev_done(cfg: dict | None = None, repo_entry: dict | None = None) -> str:
    return _str_field(cfg, repo_entry, "dev_done", JIRA_DEV_DONE_DEFAULT)


def jira_merge_done(cfg: dict | None = None, repo_entry: dict | None = None) -> str:
    return _str_field(cfg, repo_entry, "merge_done", "Done")


# Trello list names are arbitrary, so unset means off ("") rather than a guessed default.
def trello_dev_done(cfg: dict | None = None, repo_entry: dict | None = None) -> str:
    return _str_field(cfg, repo_entry, "dev_done", "")


def trello_merge_done(cfg: dict | None = None, repo_entry: dict | None = None) -> str:
    return _str_field(cfg, repo_entry, "merge_done", "")


def trello_boards(cfg: dict | None = None, repo_entry: dict | None = None) -> list[str]:
    return _list_field(cfg, repo_entry, "board")


def trello_labels(cfg: dict | None = None, repo_entry: dict | None = None) -> list[str]:
    return _list_field(cfg, repo_entry, "label")


def trello_key_env(cfg: dict | None = None, repo_entry: dict | None = None) -> str:
    return _str_field(cfg, repo_entry, "key_env", TRELLO_API_KEY_ENV)


def trello_token_env(cfg: dict | None = None, repo_entry: dict | None = None) -> str:
    return _str_field(cfg, repo_entry, "token_env", TRELLO_API_TOKEN_ENV)


def trello_api_key(cfg: dict | None = None, repo_entry: dict | None = None) -> str:
    return os.environ.get(trello_key_env(cfg, repo_entry)) or ""


def trello_api_token(cfg: dict | None = None, repo_entry: dict | None = None) -> str:
    return os.environ.get(trello_token_env(cfg, repo_entry)) or ""


_CREDENTIAL_ENV_READERS = (linear_token_env, jira_token_env, trello_key_env, trello_token_env)
_DEFAULT_CREDENTIAL_ENVS = frozenset(
    {LINEAR_API_KEY_ENV, JIRA_API_TOKEN_ENV, TRELLO_API_KEY_ENV, TRELLO_API_TOKEN_ENV}
)


def credential_env_names(cfg: dict | None = None) -> set[str]:
    """Names (never values) of every credential env var under `cfg`: the global block, each repo,
    each org (scanned directly too), plus the defaults. Spawned sessions get these stripped."""
    cfg = cfg if cfg is not None else load_config()
    sources: list[dict | None] = [None]
    sources += [r for r in cfg.get("repos", []) if isinstance(r, dict)]
    orgs = cfg.get("orgs")
    if isinstance(orgs, dict):
        sources += [o for o in orgs.values() if isinstance(o, dict)]
    return set(_DEFAULT_CREDENTIAL_ENVS) | {
        reader(cfg, src) for reader in _CREDENTIAL_ENV_READERS for src in sources
    }


def _read_current_statusline(settings_path: Path) -> str | None:
    if not settings_path.exists():
        return ""
    try:
        data: dict = json.loads(settings_path.read_text())
        command: str = data.get("statusLine", {}).get("command", "")
        return command
    except (OSError, json.JSONDecodeError):
        return None


def _claude_settings(settings_path: Path | None) -> Path:
    return settings_path or (Path.home() / ".claude" / "settings.json")


def _backup_settings(settings_path: Path, original: str) -> None:
    settings_path.with_name(f"{settings_path.name}.bak.{datetime.now():%Y%m%d%H%M%S}").write_text(
        original
    )


def _write_statusline(settings_path: Path, statusline_command: str) -> None:
    data: dict = {}
    if settings_path.exists():
        _backup_settings(settings_path, settings_path.read_text())
        try:
            data = json.loads(settings_path.read_text())
        except json.JSONDecodeError:
            data = {}
    settings_path.parent.mkdir(parents=True, exist_ok=True)
    data["statusLine"] = {"type": "command", "command": statusline_command}
    settings_path.write_text(json.dumps(data, indent=2) + "\n")
    print(f"wrote claude statusLine -> {statusline_command}")


def _hook(event_cmd: str) -> list[dict]:
    return [{"matcher": "", "hooks": [{"type": "command", "command": f"cockpit idle-pill {event_cmd} || true"}]}]


# The hooks cockpit owns; they drive the `idle=` and `blocked=` pills.
_COCKPIT_HOOKS: dict[str, list[dict]] = {
    "Stop": _hook("stop"),
    "StopFailure": _hook("stop"),  # an API error ends the turn with this instead of Stop
    "UserPromptSubmit": _hook("prompt"),
    "PostToolUse": _hook("resume"),
    "PostToolUseFailure": _hook("resume"),
    "PermissionRequest": _hook("blocked"),
}

# `statusline` stays in the alternation so an older install's hook is still swept out.
_COCKPIT_HOOK_CMD_RE = re.compile(r"^cockpit (statusline|idle-pill)(\s|$)")


def _is_cockpit_hook_group(group: dict) -> bool:
    return any(_COCKPIT_HOOK_CMD_RE.match(str(h.get("command", "")).strip()) for h in group.get("hooks", []))


def claude_integration_present(settings_path: Path | None = None) -> bool:
    settings_path = _claude_settings(settings_path)
    if not settings_path.exists():
        return False
    try:
        data = json.loads(settings_path.read_text())
    except (OSError, json.JSONDecodeError):
        return False
    hooks = data.get("hooks") or {}
    return any(_is_cockpit_hook_group(g) for groups in hooks.values() for g in groups)


def install_claude_hooks(settings_path: Path | None = None) -> None:
    """Idempotent: owned groups are dropped (across every event, retired ones included) and rewritten."""
    settings_path = _claude_settings(settings_path)
    original = settings_path.read_text() if settings_path.exists() else None
    try:
        data: dict = json.loads(original) if original else {}
    except json.JSONDecodeError:
        data = {}
    hooks: dict = data.get("hooks") or {}
    for event in [*hooks, *(e for e in _COCKPIT_HOOKS if e not in hooks)]:
        kept = [g for g in hooks.get(event, []) if not _is_cockpit_hook_group(g)]
        owned = json.loads(json.dumps(_COCKPIT_HOOKS.get(event, [])))
        if kept or owned:
            hooks[event] = kept + owned
        else:
            hooks.pop(event, None)
    data["hooks"] = hooks
    new_text = json.dumps(data, indent=2) + "\n"
    if original == new_text:
        print("claude hooks unchanged")
        return
    settings_path.parent.mkdir(parents=True, exist_ok=True)
    if original is not None:
        _backup_settings(settings_path, original)
    _atomic_write_text(settings_path, new_text)
    print(f"wrote claude hooks -> {settings_path}")


def _bundled_claude_commands() -> list[Any]:
    return sorted(
        (p for p in files("cockpit.claude_commands").iterdir() if p.name.endswith(".md")),
        key=lambda p: p.name,
    )


def install_claude_commands(commands_dir: Path | None = None) -> None:
    commands_dir = commands_dir or (Path.home() / ".claude" / "commands")
    commands_dir.mkdir(parents=True, exist_ok=True)
    for resource in _bundled_claude_commands():
        target = commands_dir / resource.name
        new_text = resource.read_text(encoding="utf-8")
        original = target.read_text() if target.exists() else None
        if original == new_text:
            print(f"claude command unchanged -> {target}")
            continue
        if original is not None:
            _backup_settings(target, original)
        target.write_text(new_text)
        print(f"wrote claude command -> {target}")


def uninstall_claude_commands(commands_dir: Path | None = None) -> bool:
    commands_dir = commands_dir or (Path.home() / ".claude" / "commands")
    removed = False
    for resource in _bundled_claude_commands():
        target = commands_dir / resource.name
        if target.exists():
            target.unlink()
            removed = True
    if removed:
        print(f"removed cockpit slash commands -> {commands_dir}")
    return removed


def uninstall_claude_hooks(settings_path: Path | None = None) -> bool:
    settings_path = _claude_settings(settings_path)
    if not settings_path.exists():
        return False
    original = settings_path.read_text()
    try:
        data: dict = json.loads(original)
    except json.JSONDecodeError:
        return False
    hooks: dict = data.get("hooks") or {}
    removed = False
    for event in list(hooks):
        kept = [g for g in hooks[event] if not _is_cockpit_hook_group(g)]
        removed = removed or len(kept) != len(hooks[event])
        if kept:
            hooks[event] = kept
        else:
            del hooks[event]
    if not removed:
        return False
    if hooks:
        data["hooks"] = hooks
    else:
        data.pop("hooks", None)
    _backup_settings(settings_path, original)
    _atomic_write_text(settings_path, json.dumps(data, indent=2) + "\n")
    print(f"removed cockpit claude hooks -> {settings_path}")
    return True


def clear_cockpit_statusline(settings_path: Path | None = None) -> bool:
    """Drops statusLine only when it points at cockpit's shim; a user's own is untouched."""
    settings_path = _claude_settings(settings_path)
    if not settings_path.exists():
        return False
    original = settings_path.read_text()
    try:
        data: dict = json.loads(original)
    except json.JSONDecodeError:
        return False
    cmd = str((data.get("statusLine") or {}).get("command", ""))
    if "cockpit.cli statusline" not in cmd and "cockpit statusline" not in cmd:
        return False
    data.pop("statusLine", None)
    _backup_settings(settings_path, original)
    settings_path.write_text(json.dumps(data, indent=2) + "\n")
    print(f"cleared cockpit claude statusLine -> {settings_path}")
    return True


# The interpreter token before ` -m cockpit.cli`; quoted forms first so a path with spaces matches
# whole. An optional ` -P` is swallowed so an older pin gains it.
_COCKPIT_PIN_RE = re.compile(
    r"(?P<interp>\"[^\"]+\"|'[^']+'|[^\s\"']+)(?: -P)?(?= -m cockpit\.cli)"
)


def _repin_text(text: str) -> str:
    return _COCKPIT_PIN_RE.sub(lambda _m: f"{stable_python()} -P", text)


def _repin_starship_config(path: Path) -> bool:
    """Skips a symlink (user-managed) and files without a stale pin."""
    if not path.exists() or path.is_symlink():
        return False
    original = path.read_text()
    if "-m cockpit.cli" not in original:
        return False
    new = _repin_text(original)
    if new == original:
        return False
    _atomic_write_text(path, new)
    print(f"re-pinned starship interpreter -> {path}")
    return True


def _repin_statusline(settings_path: Path) -> bool:
    if not settings_path.exists():
        return False
    try:
        data: dict = json.loads(settings_path.read_text())
    except (OSError, json.JSONDecodeError):
        return False
    cmd = str((data.get("statusLine") or {}).get("command", ""))
    if "-m cockpit.cli statusline" not in cmd:
        return False
    new_cmd = _repin_text(cmd)
    if new_cmd == cmd:
        return False
    data["statusLine"]["command"] = new_cmd
    _atomic_write_text(settings_path, json.dumps(data, indent=2) + "\n")
    print(f"re-pinned statusLine interpreter -> {settings_path}")
    return True


def repin_interpreter_if_stale() -> None:
    """Startup-only: a running daemon's sys.executable is still the old path, so a per-tick re-pin
    could never see the new one."""
    if not load_config().get("use_cship"):
        return
    for label, fn, arg in (
        ("starship", _repin_starship_config, starship_user_config_path()),
        ("statusline", _repin_statusline, Path.home() / ".claude" / "settings.json"),
    ):
        try:
            fn(arg)
        except Exception as exc:
            print(f"cockpit: {label} repin failed: {exc}", file=sys.stderr)


def teardown_claude_integration() -> None:
    changed = uninstall_claude_hooks()
    changed = clear_cockpit_statusline() or changed
    changed = uninstall_claude_commands() or changed
    from .cmux_config import restore_native_pr_row

    changed = restore_native_pr_row() or changed
    if not changed:
        print("no cockpit claude integration found — nothing to remove")
    print(
        "left in place (remove by hand if wanted): "
        "~/.config/cship.toml, ~/.config/starship.toml, ~/.config/cockpit"
    )


def _write_if_changed(dest: Path, payload: bytes, label: str, src: Path) -> bool:
    if dest.exists() and not dest.is_symlink() and dest.read_bytes() == payload:
        print(f"{label} config unchanged, default kept at {dest}")
        return False
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(payload)
    print(f"installed default {label} config: {src} -> {dest}")
    return True


class CshipNotInstalledError(RuntimeError):
    pass


def install_cship_statusline_if_configured(statusline_command: str) -> None:
    cfg = load_config()
    if not cfg.get("use_cship"):
        return
    if shutil.which("cship") is None:
        raise CshipNotInstalledError(
            "use_cship=true but `cship` is not on PATH. "
            "Install it with `curl -fsSL https://cship.dev/install.sh | bash` "
            "(macOS + Linux), or turn the footer off with "
            "`cockpit setup --reset` — flipping use_cship in "
            f"{CONFIG_PATH} by hand leaves the statusLine and starship.toml "
            "still pointing at cockpit, and nothing later clears them."
        )
    settings_path = Path.home() / ".claude" / "settings.json"
    current = _read_current_statusline(settings_path)
    if current == statusline_command:
        print("claude statusLine unchanged")
        return
    if current is None:
        return
    _write_statusline(settings_path, statusline_command)


def _xdg_config_path(filename: str) -> Path:
    xdg = os.environ.get("XDG_CONFIG_HOME")
    return (Path(xdg) if xdg else Path.home() / ".config") / filename


def _cship_user_config_path() -> Path:
    return _xdg_config_path("cship.toml")


def starship_user_config_path() -> Path:
    return _xdg_config_path("starship.toml")


def _seed_default_toml(src: Path, dest: Path, label: str, payload: bytes | None = None) -> None:
    """A symlink at `dest` is replaced by a real file (target backed up) so the write never goes through it."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.is_symlink():
        target = dest.readlink()
        if not target.is_absolute():
            target = dest.parent / target
        if target.exists():
            backup = target.with_name(f"{target.name}.bak.{datetime.now():%Y%m%d%H%M%S}")
            target.rename(backup)
            print(f"backed up {label} symlink target -> {backup}")
        dest.unlink()
    _write_if_changed(dest, payload if payload is not None else src.read_bytes(), label, src)


def install_cship_default_config() -> None:
    if not load_config().get("use_cship") or not CSHIP_DEFAULT_TOML.exists():
        return
    _seed_default_toml(CSHIP_DEFAULT_TOML, _cship_user_config_path(), "cship")


def install_starship_default_config() -> None:
    """Bakes the starship command and the validated theme into the seeded toml (at setup time)."""
    if not load_config().get("use_cship") or not STARSHIP_DEFAULT_TOML.exists():
        return
    payload = (
        STARSHIP_DEFAULT_TOML.read_text()
        .replace(STARSHIP_PLACEHOLDER, STARSHIP_CMD)
        .replace(STARSHIP_THEME_PLACEHOLDER, resolve_theme())
    ).encode()
    _seed_default_toml(STARSHIP_DEFAULT_TOML, starship_user_config_path(), "starship", payload)
