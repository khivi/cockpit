from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import subprocess
import sys
import threading
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any, cast, overload

from .git import main_worktree_path, url_host
from .jira import JIRA_API_TOKEN_ENV
from .linear import LINEAR_API_KEY_ENV
from .trello import TRELLO_API_KEY_ENV, TRELLO_API_TOKEN_ENV


def _atomic_write_text(path: Path, text: str) -> None:
    # pid- and thread-scoped temp: a shared scratch path lets one writer's content land
    # under another's name. Resolve first, so a symlinked target is written through.
    path = Path(path).resolve()
    tmp = path.parent / f"{path.name}.tmp.{os.getpid()}.{threading.get_ident()}"
    try:
        tmp.write_text(text, encoding="utf-8")
        tmp.replace(path)
    except OSError:
        with contextlib.suppress(OSError):
            tmp.unlink()
        raise


COCKPIT_HOME = Path(os.environ.get("COCKPIT_HOME", Path.home() / ".config" / "cockpit"))
CONFIG_PATH = COCKPIT_HOME / "config.json"
CACHE_DIR = COCKPIT_HOME / "cache"

# Machine-local: see AGENTS.md runtime-dir rule. `or`, not a .get default: an empty override
# would become Path(".") and put the pidfile in each process's cwd.
COCKPIT_RUNTIME_DIR = Path(
    os.environ.get("COCKPIT_RUNTIME_DIR")
    or Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state")
    / "cockpit"
)
PID_FILE = COCKPIT_RUNTIME_DIR / "cockpit.pid"


def stable_brew_path(path: str) -> str:
    m = re.match(r"(.*)/Cellar/([^/]+)/[^/]+/(.+)", path)
    if not m:
        return path
    prefix, formula, rest = m.groups()
    opt = f"{prefix}/opt/{formula}/{rest}"
    return opt if Path(opt).exists() else path


def stable_python(executable: str = sys.executable) -> str:
    return stable_brew_path(executable)


VALID_THEMES = ("dark", "light")
# One per key of `footer_fields.py::FIELDS`; `statusline_hide` lists a subset to suppress.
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
        "bg-tasks",
        "ticket",
        "pr-state",
        "pr-num",
        "pr-comments",
        "pr-checks",
        "pr-title",
        "pr-muted",
    }
)
# Textual's own default, so an unset `tui_theme` changes nothing.
TUI_THEME_DEFAULT = "textual-dark"


def resolve_theme(cfg: dict | None = None) -> str:
    theme = (cfg if cfg is not None else load_config()).get("theme", "dark")
    return theme if theme in VALID_THEMES else "dark"


def resolve_tui_theme(cfg: dict | None = None) -> str:
    name = (cfg if cfg is not None else load_config()).get("tui_theme")
    return name if isinstance(name, str) and name else TUI_THEME_DEFAULT


def save_tui_theme(name: str) -> None:
    try:
        data = _read_config()
    except (OSError, ValueError):
        data = {}
    if data.get("tui_theme") == name:
        return
    data["tui_theme"] = name
    _write_config(data)


def _write_config(data: dict) -> None:
    ensure_state_dirs()
    _atomic_write_text(CONFIG_PATH, json.dumps(data, indent=2) + "\n")
    reset_config_cache()


def save_config_value(key: str, value: Any) -> None:
    try:
        data = _read_config()
    except OSError:
        data = {}
    except json.JSONDecodeError as exc:
        print(
            f"cockpit: config unreadable ({exc}); backing up and resetting",
            file=sys.stderr,
        )
        with contextlib.suppress(OSError):
            CONFIG_PATH.rename(CONFIG_PATH.with_name(CONFIG_PATH.name + ".corrupt"))
        data = {}
    if data.get(key) == value:
        return
    data[key] = value
    _write_config(data)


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
    with CONFIG_PATH.open(encoding="utf-8") as f:
        return cast("dict", json.load(f))


def apply_org_defaults(cfg: dict) -> dict:
    """Merge each repo's `orgs` block into it in place; dict values union one level (repo wins)."""
    orgs = cfg.get("orgs")
    if not isinstance(orgs, dict):
        return cfg
    for repo in cfg.get("repos", []):
        org = repo.get("org")
        # Load runs before preflight, so an unhashable org must not reach the lookup.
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


# Path basename is the fallback: under bare clones every basename is `.bare`.
def repo_label(repo: dict) -> str:
    return str(repo.get("name") or Path(os.path.expanduser(repo["path"])).name)


REPO_TAG_TOKEN = "{repo}"  # noqa: S105


def expand_sidebar_tags(cfg: dict) -> dict:
    for repo in cfg.get("repos", []):
        tag = repo.get("sidebar_tag")
        if not isinstance(tag, str) or REPO_TAG_TOKEN not in tag:
            continue
        name = repo.get("name") or Path(os.path.expanduser(repo.get("path", ""))).name
        # Not str.format: a tag with an unrelated `{` or `}` would raise.
        repo["sidebar_tag"] = tag.replace(REPO_TAG_TOKEN, name)
    return cfg


def repos_grouped_by_org(cfg: dict) -> list[dict]:
    """Same-org repos adjacent, each org at its first member's position."""
    repos = list(cfg.get("repos", []) or [])
    first: dict[str, int] = {}
    order = []
    for i, repo in enumerate(repos):
        org = repo.get("org")
        order.append(first.setdefault(org, i) if isinstance(org, str) and org else i)
    return [r for _, r in sorted(zip(order, repos, strict=True), key=lambda p: p[0])]


def load_config() -> dict:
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
        # Never copy config.example.json: its placeholder repo paths would error every tick.
        CONFIG_PATH.write_text(json.dumps({"repos": []}, indent=2) + "\n")


def discover_repo() -> dict | None:
    main = main_worktree_path()
    if main is None:
        return None
    repos: list[dict] = load_config().get("repos", [])
    for repo in repos:
        if Path(repo["path"]).expanduser().resolve() == main:
            return repo
    return None


def find_repo_by_name(name: str) -> dict | None:
    return next(
        (r for r in load_config().get("repos", []) if r.get("name") == name), None
    )


def find_repos_by_ticket_key(identifier: str) -> list[dict]:
    from .linear import LINEAR_RE_CI

    if not LINEAR_RE_CI.fullmatch(identifier):
        return []
    prefix = identifier.split("-", 1)[0].upper()
    return [
        r
        for r in load_config().get("repos", [])
        if any(str(k).upper() == prefix for k in linear_team_keys(repo_entry=r))
    ]


def find_repo_by_nwo(nwo: str, host: str = "") -> dict | None:
    target = nwo.lower().removesuffix(".git")
    pat = re.compile(r"(?:^|[:/])([^/:]+/[^/]+?)(?:\.git)?/?$")
    repos: list[dict] = load_config().get("repos", [])
    for r in repos:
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
        url = res.stdout.strip()
        m = pat.search(url)
        if m and m.group(1).lower() == target and url_host(url) == host:
            return r
    return None


def _skills_field(cfg: dict | None, repo_entry: dict | None, field: str) -> str | None:
    for src in (repo_entry, cfg if cfg is not None else load_config()):
        block = (src or {}).get("skills")
        v = block.get(field) if isinstance(block, dict) else None
        if isinstance(v, str) and v.strip():
            return v.strip()
    return None


def prompt_prefix() -> str:
    return _skills_field(load_config(), None, "session") or ""


VALID_TICKETS = ("none", "linear", "github", "jira", "trello")
GITHUB_DEV_DONE_DEFAULT = "ready for review"
JIRA_DEV_DONE_DEFAULT = "Dev Done"


def _tickets_block(src: dict | None) -> dict:
    val = (src or {}).get("tickets")
    if isinstance(val, str):
        return {"provider": val}
    return val if isinstance(val, dict) else {}


def _tickets_field(
    cfg: dict | None, repo_entry: dict | None, field: str
) -> object | None:
    # Per-field repo -> global, so a global default survives a repo block that omits it.
    block = _tickets_block(repo_entry)
    if field not in block:
        block = _tickets_block(cfg if cfg is not None else load_config())
    if field in block:
        return cast("object", block[field])
    return None


@overload
def _str(
    cfg: dict | None, repo_entry: dict | None, field: str, default: str = ...
) -> str: ...
@overload
def _str(
    cfg: dict | None, repo_entry: dict | None, field: str, default: None
) -> str | None: ...
def _str(
    cfg: dict | None, repo_entry: dict | None, field: str, default: str | None = ""
) -> str | None:
    val = _tickets_field(cfg, repo_entry, field)
    return val.strip() if isinstance(val, str) and val.strip() else default


def _str_list(cfg: dict | None, repo_entry: dict | None, field: str) -> list[str]:
    val = _tickets_field(cfg, repo_entry, field)
    if isinstance(val, str):
        val = [val]
    if isinstance(val, list):
        return [s.strip() for s in val if isinstance(s, str) and s.strip()]
    return []


def tickets(cfg: dict | None = None) -> str:
    val = _tickets_block(cfg if cfg is not None else load_config()).get("provider")
    return str(val) if val in VALID_TICKETS else "none"


def repo_tickets(cfg: dict | None = None, repo_entry: dict | None = None) -> str:
    provider = _tickets_field(cfg, repo_entry, "provider")
    return str(provider) if provider in VALID_TICKETS else "none"


def github_dev_done(cfg: dict | None = None, repo_entry: dict | None = None) -> str:
    return _str(cfg, repo_entry, "dev_done", GITHUB_DEV_DONE_DEFAULT)


def linear_team_keys(
    cfg: dict | None = None, repo_entry: dict | None = None
) -> list[str]:
    keys = _tickets_field(cfg, repo_entry, "keys")
    return [str(k) for k in keys] if isinstance(keys, list) else []


def ticket_mcp_server(
    cfg: dict | None = None, repo_entry: dict | None = None
) -> str | None:
    return _str(cfg, repo_entry, "mcp_server", None)


def linear_project(
    cfg: dict | None = None, repo_entry: dict | None = None
) -> str | None:
    return _str(cfg, repo_entry, "project", None)


def github_start_label(
    cfg: dict | None = None, repo_entry: dict | None = None
) -> str | None:
    return _str(cfg, repo_entry, "start_label", None)


def ticket_close_on_merge(
    cfg: dict | None = None, repo_entry: dict | None = None
) -> bool:
    return bool(_tickets_field(cfg, repo_entry, "close_on_merge"))


def ticket_inbox_states(
    cfg: dict | None = None, repo_entry: dict | None = None
) -> list[str]:
    return _str_list(cfg, repo_entry, "inbox_states")


def review_command(cfg: dict | None = None, repo_entry: dict | None = None) -> str:
    return _skills_field(cfg, repo_entry, "review") or ""


def plan_command(cfg: dict | None = None, repo_entry: dict | None = None) -> str:
    return _skills_field(cfg, repo_entry, "plan") or ""


def actions_command(cfg: dict | None = None, repo_entry: dict | None = None) -> str:
    return _skills_field(cfg, repo_entry, "actions") or ""


def base_remote(cfg: dict | None = None, repo_entry: dict | None = None) -> str:
    def pick(src: dict | None) -> str:
        v = (src or {}).get("base_remote")
        return v.strip() if isinstance(v, str) else ""

    return (
        pick(repo_entry) or pick(cfg if cfg is not None else load_config()) or "origin"
    )


def review_external(repo_entry: dict) -> bool:
    return bool(repo_entry.get("review_external"))


def auto_prompt(cfg: dict, repo_entry: dict | None = None) -> bool:
    """Whether cockpit seeds a new session with a first-turn prompt (default:
    True; repo over top-level).

    False leaves Claude waiting at an empty composer, however the session was
    started. Text the caller wrote (`-- <text>`, `--context`) and `--skill`
    still arrive.
    """
    if repo_entry is not None and "auto_prompt" in repo_entry:
        return bool(repo_entry.get("auto_prompt"))
    return bool(cfg.get("auto_prompt", True))


def deny_tools(cfg: dict | None = None, repo_entry: dict | None = None) -> list[str]:
    """Global and repo lists are unioned: a deny is a floor, a repo list never replaces the global one."""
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


def self_approval_only(cfg: dict | None = None) -> bool:
    """Whether a PR I review reads as approved only on my own approval.

    Off (default), a coworker's PR shows GitHub's decision. On, it shows my
    latest decision review alone: someone else's approval leaves it awaiting me.
    """
    if cfg is None:
        cfg = load_config()
    return bool(cfg.get("self_approval_only"))


def use_slack() -> bool:
    return bool(load_config().get("use_slack", False))


def mod_toasts() -> bool:
    """Whether the mod toasts PR-state changes (default: True)."""
    return load_config().get("mod_toasts", True) is not False


def linear_dev_done(cfg: dict | None = None, repo_entry: dict | None = None) -> str:
    return _str(cfg, repo_entry, "dev_done", "Dev Done")


def linear_merge_done(cfg: dict | None = None, repo_entry: dict | None = None) -> str:
    return _str(cfg, repo_entry, "merge_done", "Done")


def linear_token_env(cfg: dict | None = None, repo_entry: dict | None = None) -> str:
    return _str(cfg, repo_entry, "token_env", LINEAR_API_KEY_ENV)


def linear_api_key(cfg: dict | None = None, repo_entry: dict | None = None) -> str:
    return os.environ.get(linear_token_env(cfg, repo_entry)) or ""


def jira_site_url(cfg: dict | None = None, repo_entry: dict | None = None) -> str:
    return _str(cfg, repo_entry, "site_url").rstrip("/")


def jira_email(cfg: dict | None = None, repo_entry: dict | None = None) -> str:
    return _str(cfg, repo_entry, "email")


def jira_token_env(cfg: dict | None = None, repo_entry: dict | None = None) -> str:
    return _str(cfg, repo_entry, "token_env", JIRA_API_TOKEN_ENV)


def jira_api_token(cfg: dict | None = None, repo_entry: dict | None = None) -> str:
    return os.environ.get(jira_token_env(cfg, repo_entry)) or ""


def jira_dev_done(cfg: dict | None = None, repo_entry: dict | None = None) -> str:
    return _str(cfg, repo_entry, "dev_done", JIRA_DEV_DONE_DEFAULT)


def jira_merge_done(cfg: dict | None = None, repo_entry: dict | None = None) -> str:
    return _str(cfg, repo_entry, "merge_done", "Done")


def trello_dev_done(cfg: dict | None = None, repo_entry: dict | None = None) -> str:
    return _str(cfg, repo_entry, "dev_done")


def trello_merge_done(cfg: dict | None = None, repo_entry: dict | None = None) -> str:
    return _str(cfg, repo_entry, "merge_done")


def trello_boards(cfg: dict | None = None, repo_entry: dict | None = None) -> list[str]:
    return _str_list(cfg, repo_entry, "board")


def trello_labels(cfg: dict | None = None, repo_entry: dict | None = None) -> list[str]:
    return _str_list(cfg, repo_entry, "label")


def trello_key_env(cfg: dict | None = None, repo_entry: dict | None = None) -> str:
    return _str(cfg, repo_entry, "key_env", TRELLO_API_KEY_ENV)


def trello_token_env(cfg: dict | None = None, repo_entry: dict | None = None) -> str:
    return _str(cfg, repo_entry, "token_env", TRELLO_API_TOKEN_ENV)


def trello_api_key(cfg: dict | None = None, repo_entry: dict | None = None) -> str:
    return os.environ.get(trello_key_env(cfg, repo_entry)) or ""


def trello_api_token(cfg: dict | None = None, repo_entry: dict | None = None) -> str:
    return os.environ.get(trello_token_env(cfg, repo_entry)) or ""


_CREDENTIAL_ENV_READERS = (
    linear_token_env,
    jira_token_env,
    trello_key_env,
    trello_token_env,
)
_DEFAULT_CREDENTIAL_ENVS = frozenset(
    {LINEAR_API_KEY_ENV, JIRA_API_TOKEN_ENV, TRELLO_API_KEY_ENV, TRELLO_API_TOKEN_ENV}
)


def credential_env_names(cfg: dict | None = None) -> set[str]:
    """Names only (never values) of every ticket credential env var the config can resolve to.

    Stripped from every spawned session's env: narrowing this set leaks tracker tokens to agents.
    """
    cfg = cfg if cfg is not None else load_config()
    sources: list[dict | None] = [None]
    sources += [r for r in cfg.get("repos", []) if isinstance(r, dict)]
    orgs = cfg.get("orgs")
    if isinstance(orgs, dict):
        sources += [o for o in orgs.values() if isinstance(o, dict)]
    return set(_DEFAULT_CREDENTIAL_ENVS) | {
        reader(cfg, src) for reader in _CREDENTIAL_ENV_READERS for src in sources
    }


# Claude Code reaches cockpit through one mod, loaded by path from the
# installed package. `setup` writes two `env` entries in ~/.claude/settings.json
# and `teardown` removes them; nothing else under `~/.claude` is cockpit's.
MOD_DIRS_ENV = "CLAUDE_CODE_PLUGIN_DIRS"
MOD_ARGV_ENV = "COCKPIT_ARGV"
_MOD_SUFFIX = "/cockpit/mod"


def mod_dir() -> Path:
    return Path(stable_brew_path(str(Path(__file__).resolve().parent.parent / "mod")))


def _settings_path() -> Path:
    return Path.home() / ".claude" / "settings.json"


def _load_settings(path: Path) -> tuple[str | None, dict | None]:
    if not path.exists():
        return None, {}
    original = path.read_text()
    try:
        data = json.loads(original) if original.strip() else {}
    except json.JSONDecodeError:
        return original, None
    return original, data if isinstance(data, dict) else None


def _is_cockpit_mod_part(part: str) -> bool:
    return part.rstrip("/").endswith(_MOD_SUFFIX)


def _write_settings(path: Path, original: str | None, data: dict) -> bool:
    new_text = json.dumps(data, indent=2) + "\n"
    if new_text == original:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    if original is not None:
        _backup_settings(path, original)
    _atomic_write_text(path, new_text)
    return True


# A settings transform edits the parsed object in place and returns the line to
# print once the file is written, or None when it changed nothing. `data` is None
# for a malformed file, which no transform may touch.
_Transform = Callable[[dict | None, Path], str | None]


def _edit_settings(path: Path, *transforms: _Transform) -> bool:
    original, data = _load_settings(path)
    messages = [m for t in transforms if (m := t(data, path))]
    if data is None or not messages or not _write_settings(path, original, data):
        return False
    for m in messages:
        print(m)
    return True


def _add_mod_entry(refused: list[bool] | None = None) -> _Transform:
    def transform(data: dict | None, path: Path) -> str | None:
        env = data.get("env", {}) if data is not None else None
        current = env.get(MOD_DIRS_ENV, "") if isinstance(env, dict) else None
        if data is None or not isinstance(env, dict) or not isinstance(current, str):
            print(
                f"cockpit: {path} has no usable `env.{MOD_DIRS_ENV}` string; "
                "left untouched — fix it by hand and re-run `cockpit setup`",
                file=sys.stderr,
            )
            if refused is not None:
                refused.append(True)
            return None
        parts = [p for p in current.split(":") if p and not _is_cockpit_mod_part(p)]
        env[MOD_DIRS_ENV] = ":".join([*parts, str(mod_dir())])
        env[MOD_ARGV_ENV] = json.dumps([stable_python(), "-P", "-m", "cockpit.cli"])
        data["env"] = env
        return f"wrote cockpit mod entry -> {path}"

    return transform


def _drop_mod_entry(data: dict | None, path: Path) -> str | None:
    if data is None or not isinstance(data.get("env"), dict):
        return None
    env = data["env"]
    current = env.get(MOD_DIRS_ENV)
    if isinstance(current, str):
        parts = [p for p in current.split(":") if p and not _is_cockpit_mod_part(p)]
        if parts:
            env[MOD_DIRS_ENV] = ":".join(parts)
        else:
            env.pop(MOD_DIRS_ENV)
    env.pop(MOD_ARGV_ENV, None)
    if not env:
        data.pop("env")
    return f"removed cockpit mod entry -> {path}"


def install_mod(settings_path: Path | None = None) -> bool:
    refused: list[bool] = []
    if _edit_settings(settings_path or _settings_path(), _add_mod_entry(refused)):
        return True
    if not refused:
        print("cockpit mod entry unchanged")
    return False


def uninstall_mod(settings_path: Path | None = None) -> bool:
    return _edit_settings(settings_path or _settings_path(), _drop_mod_entry)


# Ownership test for the pre-mod hook sweep: never a bare substring match.
_COCKPIT_HOOK_CMD_RE = re.compile(r"^cockpit (statusline|idle-pill)(\s|$)")


def _is_cockpit_hook_group(group: dict) -> bool:
    return any(
        _COCKPIT_HOOK_CMD_RE.match(str(h.get("command", "")).strip())
        for h in group.get("hooks", [])
    )


def mod_installed(settings_path: Path | None = None) -> bool:
    _, data = _load_settings(settings_path or _settings_path())
    env = data.get("env") if data else None
    dirs = env.get(MOD_DIRS_ENV) if isinstance(env, dict) else None
    return isinstance(dirs, str) and any(
        _is_cockpit_mod_part(p) for p in dirs.split(":")
    )


def claude_integration_present(settings_path: Path | None = None) -> bool:
    path = settings_path or _settings_path()
    if mod_installed(path):
        return True
    _, data = _load_settings(path)
    if not data:
        return False
    hooks = data.get("hooks")
    if isinstance(hooks, dict) and any(
        _is_cockpit_hook_group(g)
        for groups in hooks.values()
        if isinstance(groups, list)
        for g in groups
        if isinstance(g, dict)
    ):
        return True
    cmd = str((data.get("statusLine") or {}).get("command", ""))
    return "cockpit.cli statusline" in cmd or "cockpit statusline" in cmd


# The slash-command files a pre-mod `cockpit setup` copied in; the mod
# registers the same names, so they are removed before the mod entry is written.
# sha256 of every revision of each template a pre-mod `cockpit setup` copied
# verbatim; a file matching none was edited or is the user's own, so it stays.
_LEGACY_COMMAND_SHA256: dict[str, frozenset[str]] = {
    "cockpit-broadcast.md": frozenset(
        {
            "33056a931ae4c1d1fcb5269892a6e430261828c5667a1d449189c7242d63022b",
            "5619c59532b2ad4f3b83e039dc1fdb95fdcc3e86a3898d4ac2858b4de2e09035",
            "5b83232de603cde8b39906da0e97bb8f5019bbc99031dedadddffa7253f510aa",
            "d39aa152c9b73329d4024b7d098018b1456c7d0fe924afcfa389777cd16ddb72",
            "d7a93443242ddd98651807627160633dbe53f0aac07b901673139bf33cf854e3",
            "2d3e5164b1f510cce92e145c0c52c283fffa869c9f180e4175314320192d5ae3",
            "aa6fc83f88f280ce6ff08ae74c45d4cf086e5e705f3ed02567cb9541490b6e2e",
        }
    ),
    "cockpit-close.md": frozenset(
        {
            "f2f23dfb17bcef4c2417ea9f45196f24bb630442fc0e923a179ec77ab0f51d23",
            "62a8467b76db8cc32f670ff333bd74e6137381a1382abd1ee28cb6fdffea68b7",
        }
    ),
    "cockpit-diff.md": frozenset(
        {
            "0bbedaf33991a5990fd6b8ccb65d2b9f216fe2899d3bd981aea48e7a1607fa67",
            "e1b89dbac6e87820f1508e63e52b3a57fd0b040477e1b514ea9b10690fe540d4",
            "7464829ae3b57799e001cb53fbf8aee9bc23c4529c92da1cca7b859a4e173cae",
        }
    ),
    "cockpit-new.md": frozenset(
        {
            "d83f76d29daed6e3785e8690563657a0c76e44b36d94b5fe2264369ba9e34087",
            "aac694132ab6cc0e1f9a5c841b06d00e762d2362a9407b07b1daf3a7b1cddf38",
            "14d11d22f0c5684d2f87b6156c48b1fccdf5467b69f4f79b96966aca8fcfd75b",
            "c0c1dd7b0ce76d7ced467b8cd2a768d405dfedff2b9071e587e4ee211e2fc516",
            "0287cf9c5316b642845339a4b27c749f6d111d7f0f33bd2a33df0b603b9b8367",
            "6beb073dbf597db93c0275fa79194d0c78adf4b0700387cd867c7534a65da82c",
            "d662cc9dc651cdcf97f6756716b5b26ccc443d6297c949ab53d8febe0dd41656",
            "a506093111c286d2ca320358e254815e8175f4e923cd11cd2ad08942fc011d42",
            "c1c49ed2004dd131ce10e14f9266b1628b953548c69f37c4eaf5ecccc508ef3d",
            "ee470ae3705940f3af8522babf99fc56a6c2df7a6b7336b0210351b3dce0f9d7",
        }
    ),
    "cockpit-nudge.md": frozenset(
        {
            "98e1a5479df9cd1d2dfb0c244f32f4312b690782189fb8b30ed21a32d8ee3c4b",
            "cf0e117dcf73489dfb4e29ec05c01345817f84e97c178dd875443b6697949a35",
            "627fa669a7b7a3d8d79cac9c1c0aae154d2f539ceec0c504938e9c0a2858038e",
            "4a0eaca9b43231fb3cca723bc6881ab8283c8a859afc1ddd22b1f219c90fcd1e",
            "9098e97aae89ac153092ceaa251384f793ef1f08d377aa2eadd5733036b27ffa",
            "93ec9ff281bb4845e2807e3c91e82f77632983160aeef5685dcfd4d55e070161",
            "ad056690d1807e5cc3028a97748a49afd99169584af9d30a50caced10ff8c373",
            "101ecb4ace2739ad77a238926377ecaa4d1778bf69fdad8a78475741f008046d",
        }
    ),
    "cockpit-seed.md": frozenset(
        {
            "13eb04cd0c2f37e5dd49166da467bdce0d19b421a06fc365afc3ddf4289891a0",
        }
    ),
}


def uninstall_claude_commands(commands_dir: Path | None = None) -> bool:
    commands_dir = commands_dir or (Path.home() / ".claude" / "commands")
    removed = False
    for name, shipped in _LEGACY_COMMAND_SHA256.items():
        target = commands_dir / name
        if not target.is_file():
            continue
        if hashlib.sha256(target.read_bytes()).hexdigest() in shipped:
            target.unlink()
            removed = True
        else:
            print(
                f"kept {target}: not a cockpit-shipped command (edited or yours);"
                " delete it by hand if unwanted",
                file=sys.stderr,
            )
    if removed:
        print(f"removed cockpit slash commands -> {commands_dir}")
    return removed


def _backup_settings(settings_path: Path, original: str) -> None:
    settings_path.with_name(
        f"{settings_path.name}.bak.{datetime.now():%Y%m%d%H%M%S}"
    ).write_text(original)


def _drop_cockpit_hooks(data: dict | None, path: Path) -> str | None:
    if data is None:
        return None
    hooks: dict = data.get("hooks") or {}
    removed = False
    for event in list(hooks):
        kept = [g for g in hooks[event] if not _is_cockpit_hook_group(g)]
        removed |= len(kept) != len(hooks[event])
        if kept:
            hooks[event] = kept
        else:
            del hooks[event]
    if not removed:
        return None
    if hooks:
        data["hooks"] = hooks
    else:
        data.pop("hooks", None)
    return f"removed cockpit claude hooks -> {path}"


def _drop_cockpit_statusline(data: dict | None, path: Path) -> str | None:
    if data is None:
        return None
    cmd = str((data.get("statusLine") or {}).get("command", ""))
    if "cockpit.cli statusline" not in cmd and "cockpit statusline" not in cmd:
        return None
    data.pop("statusLine", None)
    return f"cleared cockpit claude statusLine -> {path}"


def uninstall_claude_hooks(settings_path: Path | None = None) -> bool:
    return _edit_settings(settings_path or _settings_path(), _drop_cockpit_hooks)


def clear_cockpit_statusline(settings_path: Path | None = None) -> bool:
    return _edit_settings(settings_path or _settings_path(), _drop_cockpit_statusline)


def migrate_claude_integration(
    settings_path: Path | None = None, commands_dir: Path | None = None
) -> None:
    uninstall_claude_commands(commands_dir)
    _edit_settings(
        settings_path or _settings_path(),
        _drop_cockpit_hooks,
        _drop_cockpit_statusline,
        _add_mod_entry(),
    )


def teardown_claude_integration() -> None:
    changed = _edit_settings(
        _settings_path(), _drop_mod_entry, _drop_cockpit_hooks, _drop_cockpit_statusline
    )
    changed = uninstall_claude_commands() or changed
    from .cmux_config import restore_native_pr_row

    changed = restore_native_pr_row() or changed
    if not changed:
        print("no cockpit claude integration found — nothing to remove")
    print(
        "left in place (remove by hand if wanted): "
        "~/.config/cship.toml, ~/.config/starship.toml, ~/.config/cockpit"
    )
