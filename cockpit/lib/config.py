"""Cockpit config + state-dir paths.

Owns:
  - filesystem paths under $COCKPIT_HOME
  - config.json read
  - apply_org_defaults(): merge the `orgs` block into its member repo entries at
    load, so every downstream `repo_entry.get(...)` gains an org rung for free
  - state-dir bootstrap (copies config.example.json on first run)
  - discover_repo(): resolve cwd to a registered repo entry
  - install_mod() / uninstall_mod() / migrate_claude_integration(): the one
    ~/.claude/settings.json entry that loads the cockpit mod, and the removal
    of a pre-mod install's hooks, statusLine and command files.
"""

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
from typing import Any

from .git import main_worktree_path, url_host
from .jira import JIRA_API_TOKEN_ENV
from .linear import LINEAR_API_KEY_ENV
from .trello import TRELLO_API_KEY_ENV, TRELLO_API_TOKEN_ENV


def _atomic_write_text(path: Path, text: str) -> None:
    """Write text via a temp file + os.replace so a crash can't leave a
    truncated config.

    The temp name carries the pid (as `daemon_signal.enqueue` already does):
    several cockpit processes write these files concurrently — the daemon, a
    `cockpit close` CLI, a detached `cockpit new` — and a fixed `<name>.tmp`
    means two of them share one scratch path. Both write it, both `os.replace`
    it, and the loser's content lands under the winner's name: not a torn file,
    which is what `os.replace` protects against, but a whole wrong one. The
    window is wide enough to hit on a synced directory, where a write can block
    on the sync client.

    The temp is removed if the write fails, so a crash mid-write leaves no
    litter next to the real file (on a synced dir, litter is uploaded and then
    propagated to every other machine).

    The thread id joins the pid because the TUI and the daemon write from worker
    threads, and two threads of one process would otherwise share a temp too.

    The target is resolved first, so a symlinked file is written through and
    stays a link: `os.replace` on the link path would swap it for a plain file.
    """
    path = Path(path).resolve()
    tmp = path.parent / f"{path.name}.tmp.{os.getpid()}.{threading.get_ident()}"
    try:
        tmp.write_text(text)
        os.replace(tmp, path)  # noqa: PTH105 - the atomicity contract above is written against this call
    except OSError:
        with contextlib.suppress(OSError):
            tmp.unlink()
        raise


COCKPIT_HOME = Path(os.environ.get("COCKPIT_HOME", Path.home() / ".config" / "cockpit"))
CONFIG_PATH = COCKPIT_HOME / "config.json"
CACHE_DIR = COCKPIT_HOME / "cache"


def _default_runtime_dir() -> Path:
    xdg = os.environ.get("XDG_STATE_HOME")
    return (Path(xdg) if xdg else Path.home() / ".local" / "state") / "cockpit"


# Machine-local runtime state, deliberately NOT under COCKPIT_HOME: that
# directory holds host-neutral, worth-syncing things (config, PR cache, nudge
# prefs) and is commonly a symlink into Dropbox/iCloud/Drive. The pidfile is a
# bare integer and a close-request's `ref` is a cmux workspace id — both mean a
# different thing on a different machine, so syncing them lets two machines
# fight over one pidfile and drain each other's teardown queue.
#
# NOT $TMPDIR, which is where FLAT_CACHE_DIR lives: the pidfile is an IPC
# rendezvous between the daemon and the `cockpit close`/`cockpit new` CLIs, and
# TMPDIR resolves differently per launch context (/var/folders/... from a login
# shell, /tmp under launchd or a stripped env), so the two would look in
# different places. Flat cells tolerate that; a rendezvous point cannot.
# `or` not a `get` default: an empty override (`COCKPIT_RUNTIME_DIR=`) would
# otherwise be Path("") -> Path("."), putting the pidfile in each process's
# cwd — the daemon and a `cockpit close` in a worktree would then look in
# different places, the exact rendezvous break the TMPDIR note above warns of.
_RUNTIME_OVERRIDE = os.environ.get("COCKPIT_RUNTIME_DIR")
COCKPIT_RUNTIME_DIR = (
    Path(_RUNTIME_OVERRIDE) if _RUNTIME_OVERRIDE else _default_runtime_dir()
)
PID_FILE = COCKPIT_RUNTIME_DIR / "cockpit.pid"
CONFIG_EXAMPLE = Path(__file__).resolve().parent.parent / "config.example.json"


def stable_brew_path(path: str) -> str:
    """Map a brew `Cellar/<formula>/<version>/...` path to its `opt/<formula>/...`
    symlink, which `brew upgrade` leaves in place. Other paths pass through."""
    m = re.match(r"(.*)/Cellar/([^/]+)/[^/]+/(.+)", path)
    if not m:
        return path
    prefix, formula, rest = m.groups()
    opt = f"{prefix}/opt/{formula}/{rest}"
    return opt if Path(opt).exists() else path


def stable_python(executable: str = sys.executable) -> str:
    """The interpreter path to bake into on-disk configs or to launch a detached
    child from a long-running process."""
    return stable_brew_path(executable)


VALID_THEMES = ("dark", "light")
# Every footer field name — one per key of `footer_fields.py::FIELDS`. `statusline_hide` lists a subset to
# suppress; preflight validates entries against this set.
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
# Default Textual theme for the `cockpit watch` TUI when `tui_theme` is unset.
# Mirrors Textual's own default (constants.DEFAULT_THEME = $TEXTUAL_THEME or
# "textual-dark"), so an absent key changes nothing.
TUI_THEME_DEFAULT = "textual-dark"


def resolve_theme(cfg: dict | None = None) -> str:
    """Return the validated `theme` from config ("dark" | "light").

    Anything missing or unrecognized falls back to "dark" — the palette tuned
    for dark terminal backgrounds. `cfg`
    is accepted so callers that already hold a loaded config avoid a second read.
    """
    theme = (cfg if cfg is not None else load_config()).get("theme", "dark")
    return theme if theme in VALID_THEMES else "dark"


def resolve_tui_theme(cfg: dict | None = None) -> str:
    """Return the configured Textual theme name for the `cockpit watch` TUI.

    Distinct from `theme`: that is the dark|light palette tuning the cmux pills
    (`lib.colors`) and the mod's footer (`resolve_theme`), both
    rendered *outside* this process. `tui_theme` names a *Textual* theme (e.g.
    "textual-dark", "nord", "gruvbox") styling only the TUI's own chrome. The
    two are intentionally independent. The name is NOT validated here — the
    valid set is Textual's registered-theme registry, known only to the running
    App — so the caller (`CockpitApp.on_mount`) falls back to the App default
    when the name isn't registered.
    """
    name = (cfg if cfg is not None else load_config()).get("tui_theme")
    return name if isinstance(name, str) and name else TUI_THEME_DEFAULT


def save_tui_theme(name: str) -> None:
    """Persist the chosen Textual theme to config.json's `tui_theme` key.

    Textual holds the active theme in memory only (`App.theme` defaults to
    $TEXTUAL_THEME / "textual-dark") and never writes it to disk, so a theme
    picked from the Ctrl+P "Change theme" palette resets on the next launch
    unless we store it. This is the one sanctioned config write from the TUI:
    `tui_theme` is a TUI-only cosmetic — never a cache cell, never read by the
    daemon's reconcile — so it doesn't touch the daemon-is-sole-writer
    invariant. Read-modify-writes the on-disk file atomically (preserving every
    other key) and drops the per-process cache so a later `load_config()` in the
    same run sees it. A no-op when the value is unchanged.
    """
    try:
        data = _read_config()
    except (OSError, ValueError):
        data = {}
    if data.get("tui_theme") == name:
        return
    data["tui_theme"] = name
    ensure_state_dirs()
    _atomic_write_text(CONFIG_PATH, json.dumps(data, indent=2) + "\n")
    reset_config_cache()


def save_config_value(key: str, value: Any) -> None:
    """Atomically set a single top-level `config.json` key, preserving all other
    keys, and drop the per-process cache. Used by interactive `cockpit setup` to
    persist a feature toggle the user opts into. No-op when
    the value is unchanged. Same read-modify-write contract as `save_tui_theme`.
    """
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
    ensure_state_dirs()
    _atomic_write_text(CONFIG_PATH, json.dumps(data, indent=2) + "\n")
    reset_config_cache()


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
    """Fill each repo's unset keys from its org's block in the top-level `orgs`
    object, in place. Returns the same dict for chaining.

    An org is nothing but a *named block of repo defaults* — one `sidebar_color`
    so a whole org tints alike in the cmux sidebar and the TUI, one
    `use_worktree: false` instead of the same key on twenty small repos, a shared
    `branch_prefix` / `tickets`. Merging it in here is the whole feature: every
    reader already resolves repo → global → default off `repo_entry.get(...)`,
    so an org rung slots in with **zero** call-site changes and nothing below
    this function ever learns orgs exist.

    **One level deep for block-valued keys.** A scalar the repo sets wins whole;
    but where both sides hold a dict (`tickets`, `skills`), the two are unioned
    per *field* with the repo's winning — the same per-field granularity
    `_tickets_field` / `_skills_field` already give repo-over-global. A whole-block
    override would defeat the one field meant to be set per repo *inside* an org:
    a repo adding `tickets.project` (the routing discriminator) would silently
    drop the org's `keys` and `api_key_env`, so it would stop matching its own
    team and read the wrong credential. Exactly one level — nothing nests below a
    block, and a recursive merge would be harder to reason about than the config
    it serves.

    Block values are always rebuilt into a fresh dict, never aliased onto the
    repo: an org's block is shared by every member, so handing out the same object
    would make any later mutation of one repo's block hit all its siblings'.

    Idempotent (a second pass re-unions an already-merged block to itself), which
    is what lets `preflight.validate_config` call it on a raw dict. Config
    *writers* (`registry.register_cwd`, `save_config_value`) re-read `config.json`
    from disk rather than reusing `load_config()`, so an inherited value is never
    persisted onto the repo entry.
    """
    orgs = cfg.get("orgs")
    if not isinstance(orgs, dict):
        return cfg
    for repo in cfg.get("repos", []):
        org = repo.get("org")
        # A non-string org is rejected by preflight; skip it here rather than
        # blowing up on an unhashable dict key — load runs before validation.
        defaults = orgs.get(org) if isinstance(org, str) else None
        if not isinstance(defaults, dict):
            continue
        for key, val in defaults.items():
            own = repo.get(key)
            if isinstance(val, dict) and isinstance(own, dict):
                repo[key] = {**val, **own}  # per-field union, repo wins
            elif isinstance(val, dict) and key not in repo:
                repo[key] = dict(val)  # copy: never alias the org's block
            else:
                repo.setdefault(key, val)
    return cfg


# A literal placeholder substituted by `str.replace` in `expand_sidebar_tags`,
# not a credential. Deliberately not `str.format`, which would raise on any
# `sidebar_tag` containing an unrelated `{` or `}`.
REPO_TAG_TOKEN = "{repo}"  # noqa: S105


def expand_sidebar_tags(cfg: dict) -> dict:
    """Substitute `{repo}` in each repo's `sidebar_tag` with its own name, in
    place. Returns the same dict for chaining.

    The token exists so the tag can be declared **once on an org** and still name
    each member: `apply_org_defaults` copies a scalar verbatim, so a literal
    org-level tag labels the org rather than the repo, and the ambiguity that
    motivates tagging at all — several repos holding a worktree of the same
    branch name — survives it. A repo setting its own tag still wins outright,
    which is what makes the pair useful: `{repo}` on the org is the fallback that
    leaves nothing unlabelled, and a short literal overrides it where the full
    name is too wide for the sidebar.

    Runs at `load_config` time, immediately after the org merge, for the same
    reason that merge lives there: every reader resolves `sidebar_tag` off
    `repo_entry.get(...)`, so expanding here reaches all five of them with zero
    call-site changes and nothing below this function learns the token exists.
    Never persisted — the config writers re-read `config.json` from disk.

    The substituted value is the repo's one identity (`name`, else the path
    basename), matching `broadcast._repo_label` and what the TUI's group header
    shows.
    """
    for repo in cfg.get("repos", []):
        tag = repo.get("sidebar_tag")
        if not isinstance(tag, str) or REPO_TAG_TOKEN not in tag:
            continue
        name = repo.get("name") or Path(os.path.expanduser(repo.get("path", ""))).name
        repo["sidebar_tag"] = tag.replace(REPO_TAG_TOKEN, name)
    return cfg


def repos_grouped_by_org(cfg: dict) -> list[dict]:
    """Configured repos with same-`org` entries adjacent, each org sitting at the
    position of its first member.

    Display ordering only — nothing here changes what a repo *is*. `cockpit new`
    appends to `config.json`, so without this an org's repos interleave with
    everyone else's as they accumulate, and "kept together" degrades to whatever
    order they happened to be registered in. A repo with no org keeps its own
    config position, so an org-less config renders in exactly the order it always
    did.
    """
    repos = list(cfg.get("repos", []) or [])
    first: dict[str, int] = {}
    order: list[int] = []
    for i, repo in enumerate(repos):
        org = repo.get("org")
        org = org if isinstance(org, str) and org else ""
        order.append(first.setdefault(org, i) if org else i)
    return [
        repo
        for _, repo in sorted(zip(order, repos, strict=True), key=lambda pair: pair[0])
    ]


def load_config() -> dict:
    """Return the cockpit config, read from disk once per process.

    The config file is parsed on the first call and the result is reused for
    the process lifetime — `resolve_tool`/`is_cmux` and the per-tick reconcile
    would otherwise re-read + re-parse `config.json` dozens of times per tick.
    The workspace backend and repo set are stable within a daemon run, so an
    edit to `config.json` is picked up on the next daemon start, not mid-run.

    Tests that vary config across cases call `reset_config_cache()` (an autouse
    fixture does this between tests) so each starts like a fresh process; the
    `COCKPIT_HOME`-reloading fixtures also reset it by re-importing the module.
    """
    global _CONFIG_CACHE
    if _CONFIG_CACHE is None:
        _CONFIG_CACHE = expand_sidebar_tags(apply_org_defaults(_read_config()))
    return _CONFIG_CACHE


def reset_config_cache() -> None:
    """Drop the cached config so the next `load_config()` re-reads from disk."""
    global _CONFIG_CACHE
    _CONFIG_CACHE = None


def ensure_state_dirs() -> None:
    for p in (COCKPIT_HOME, CACHE_DIR, COCKPIT_RUNTIME_DIR):
        p.mkdir(parents=True, exist_ok=True)
    if not CONFIG_PATH.exists():
        # Seed an empty, valid config rather than copying config.example.json:
        # the example's placeholder repos (fake /absolute/path/to/... paths)
        # used to land verbatim in a fresh install, erroring every daemon tick
        # forever since registry.register_cwd only appends. config.example.json
        # itself stays untouched as documentation of the schema.
        CONFIG_PATH.write_text(json.dumps({"repos": []}, indent=2) + "\n")


def discover_repo() -> dict | None:
    """Return the config entry whose `path` matches the main repo of cwd, else None."""
    main = main_worktree_path()
    if main is None:
        return None
    cfg = load_config()
    for r in cfg.get("repos", []):
        repo: dict = r
        if Path(repo["path"]).expanduser().resolve() == main:
            return repo
    return None


def find_repo_by_name(name: str) -> dict | None:
    """Return the config entry whose `name` matches, else None."""
    for r in load_config().get("repos", []):
        repo: dict = r
        if repo.get("name") == name:
            return repo
    return None


def find_repos_by_ticket_key(identifier: str) -> list[dict]:
    """Return configured repos whose `tickets.keys` contain the prefix of
    `identifier` (case-insensitive match on `<PREFIX>-<digits>`).

    Provider-neutral in substance: a Linear *team* key (`PE-1234`) and a Jira
    *project* key (`PROJ-123`) are the same thing — the outer container baked
    into the identifier — so both route through `tickets.keys`
    via `linear_team_keys`. Empty list when the identifier
    doesn't parse or no repo declares the prefix. Callers handle the empty /
    single / multi cases explicitly — this function does not pick a winner on a
    multi match.

    ponytail: the shape gate is `LINEAR_RE_CI` (2-6 letters + digits), shared
    with `tickets.detect_source` — which is what classifies the positional as a
    ticket in the first place, so widening it *here* alone would be a no-op. A
    Jira project key with digits or >6 letters therefore doesn't route *from its
    bare form* (it falls to plain branch mode) — but it does from an issue URL,
    where the key is positional and `detect_source` reads it out of the path
    without a shape guard, so this gate is the only thing left rejecting it.
    Widen both together if that ever bites, accepting that a plain branch named
    `feature2-1` then reads as a ticket.
    """
    from .linear import LINEAR_RE_CI

    if not LINEAR_RE_CI.fullmatch(identifier):
        return []
    prefix = identifier.split("-", 1)[0].upper()
    out: list[dict] = []
    for r in load_config().get("repos", []):
        keys = linear_team_keys(repo_entry=r)
        if any(str(k).upper() == prefix for k in keys):
            out.append(r)
    return out


def find_repo_by_nwo(nwo: str, host: str = "") -> dict | None:
    """Return the config entry whose `origin` remote is `nwo` (owner/name) on
    `host` ("" is github.com, as in `git.url_host`).

    Reads `remote.origin.url` for each configured repo. Accepts SSH
    (`git@host:o/n.git`) and HTTPS (`https://host/o/n[.git]`) forms. An ssh-alias
    remote (`ghe:o/n.git`) reports the alias as its host, so it never matches.
    """
    target = nwo.lower().removesuffix(".git")
    pat = re.compile(r"(?:^|[:/])([^/:]+/[^/]+?)(?:\.git)?/?$")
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
        url = res.stdout.strip()
        m = pat.search(url)
        if m and m.group(1).lower() == target and url_host(url) == host:
            found: dict = r
            return found
    return None


def _skills_block(src: dict | None) -> dict:
    """The `skills` object off a config source (global or a repo entry), or `{}`."""
    if src is None:
        return {}
    block = src.get("skills")
    return block if isinstance(block, dict) else {}


def _skills_field(cfg: dict | None, repo_entry: dict | None, field: str) -> str | None:
    """One `skills` field, resolved repo-block → global-block → None. A
    non-string/blank value falls through to the next level."""
    for src in (repo_entry, cfg if cfg is not None else load_config()):
        v = _skills_block(src).get(field)
        if isinstance(v, str) and v.strip():
            return v.strip()
    return None


def prompt_prefix() -> str:
    """Slash command seeded as its own first turn in every workspace cockpit
    spawns (e.g. `/session-coordination`), or "" when unset. Configured via
    `skills.session` (global — it applies to every spawn).
    """
    return _skills_field(load_config(), None, "session") or ""


VALID_TICKETS = ("none", "linear", "github", "jira", "trello")

# The single label that lights the `devdone=` pill for a GitHub issue when
# `tickets.dev_done` is unset — GitHub has no named workflow states, so a
# label stands in for Linear's dev-done state. "ready for review" is the common
# "development complete, awaiting review" label. (NB: a label like "accepted"
# usually means *work started*, not done — that's `tickets.start_label`.)
GITHUB_DEV_DONE_DEFAULT = "ready for review"

# The Jira status name that lights the `devdone=` pill when `tickets
# .dev_done_status` is unset. Jira boards vary, so this is just a sensible
# convention — a dedicated "dev complete, awaiting review" lane distinct from the
# terminal "Done" (the Jira analog of Linear's "Dev Done" default).
JIRA_DEV_DONE_DEFAULT = "Dev Done"


def _tickets_block(src: dict | None) -> dict:
    """Normalize a config source's `tickets` value to a dict: a bare string
    (shorthand) becomes ``{"provider": <str>}``, an object passes through,
    anything else (or missing) → ``{}``."""
    if src is None:
        return {}
    val = src.get("tickets")
    if isinstance(val, str):
        return {"provider": val}
    if isinstance(val, dict):
        return val
    return {}


def _tickets_field(
    cfg: dict | None, repo_entry: dict | None, field: str
) -> object | None:
    """One `tickets` field, resolved **per-field** repo-block → global-block →
    None. Per-field (not whole-block) so a global default for one setting — e.g.
    `close_on_merge` — still applies to a repo whose own `tickets` block omits
    that field but sets others.

    There is deliberately **no** alias/fallback parameter: one name per field,
    or the effective schema drifts from the documented one. **Do not** re-add one.
    """
    rb = _tickets_block(repo_entry)
    if field in rb:
        repo_val: object = rb[field]
        return repo_val
    gb = _tickets_block(cfg if cfg is not None else load_config())
    if field in gb:
        global_val: object = gb[field]
        return global_val
    return None


def tickets(cfg: dict | None = None) -> str:
    """Return the *global* ticket provider: ``"none" | "linear" | "github"``.

    Reads the global ``tickets`` block's ``provider`` (or the bare-string shorthand). Names
    which tracker cockpit integrates: the spawn fetch/rename prompt, the
    `devdone=` pill, and the done-on-merge writer. Unset/unrecognized →
    ``"none"``. Use `repo_tickets` to resolve the provider for a specific repo.
    """
    val = _tickets_block(cfg if cfg is not None else load_config()).get("provider")
    return str(val) if val in VALID_TICKETS else "none"


def repo_tickets(cfg: dict | None = None, repo_entry: dict | None = None) -> str:
    """Resolve the ticket provider for one repo: ``"none" | "linear" | "github"``.

    The `tickets` block's ``provider`` (per-field repo → global), else ``"none"``.

    The slow tick (devdone pill, done-on-merge), the spawn fetch/rename prompt
    and the TUI ticket columns all gate on this per-repo value rather than the
    global one.
    """
    provider = _tickets_field(cfg, repo_entry, "provider")
    if provider in VALID_TICKETS:
        return str(provider)
    return "none"


def github_dev_done(cfg: dict | None = None, repo_entry: dict | None = None) -> str:
    """The single issue label that lights the `devdone=` pill under
    ``tickets: github`` — an issue carrying it counts as dev-done.

    Default ``"ready for review"``. Override with the `tickets` block's
    ``dev_done`` (a string). Matched case-insensitively against each
    delivered issue's label names — the GitHub analog of Linear's
    ``dev_done``.
    """
    val = _tickets_field(cfg, repo_entry, "dev_done")
    if isinstance(val, str) and val.strip():
        return val.strip()
    return GITHUB_DEV_DONE_DEFAULT


def linear_team_keys(
    cfg: dict | None = None, repo_entry: dict | None = None
) -> list[str]:
    """The repo's Linear team-key prefixes (e.g. ``["PE"]``) — used to route a
    `PE-1234` spawn to this repo and to gate the Linear slow-tick reads/writes.

    Read from the `tickets` block's ``keys`` (per-field repo → global). Empty
    when unset (the repo isn't Linear-configured).
    """
    keys = _tickets_field(cfg, repo_entry, "keys")
    if isinstance(keys, list):
        return [str(k) for k in keys]
    return []


def ticket_mcp_server(
    cfg: dict | None = None, repo_entry: dict | None = None
) -> str | None:
    """The MCP server name a session should reach this repo's tracker through
    (`tickets.mcp_server`), or None.

    One Linear API key opens exactly one workspace, so an account spanning two
    Linear orgs needs a *server* per org — and which one a repo belongs to is a
    fact only cockpit's config holds. Declared on an `orgs` block it covers every
    member repo through the ordinary per-field merge, the same rung `token_env`
    rides; that indirection is the point, since config carries the server's
    *name* and never a credential.

    Provider-neutral (a Jira account can span two sites the same way), so it
    lives in `tickets._COMMON_CONFIG_FIELDS` rather than being split per
    provider. Read-only from cockpit's side: nothing here registers, probes or
    validates a server — an unregistered name surfaces when the session tries it,
    and the provider prompts carry their own retry-then-STOP for that.
    """
    val = _tickets_field(cfg, repo_entry, "mcp_server")
    if isinstance(val, str) and val.strip():
        return val.strip()
    return None


def linear_project(
    cfg: dict | None = None, repo_entry: dict | None = None
) -> str | None:
    """The Linear project this repo's work lives in (`tickets.project`), or None.

    Routing-only, and only a *tiebreaker*: when several repos share a Linear team
    they all declare the same `keys`, so `ENG-1234` matches them all. The project
    isn't in the identifier, so `tickets.narrow_repos` resolves it with one fetch
    — but only once the cheap key match is already ambiguous, so a config without
    this field costs nothing. Matched by name, casefolded, like every other
    provider state/list/status name.
    """
    val = _tickets_field(cfg, repo_entry, "project")
    if isinstance(val, str) and val.strip():
        return val.strip()
    return None


def github_start_label(
    cfg: dict | None = None, repo_entry: dict | None = None
) -> str | None:
    """Issue label cockpit applies when it spawns a worktree on a GitHub issue
    (`tickets.start_label`, e.g. "accepted" = work started). Opt-in: None when
    unset, so cockpit performs no GitHub write. The one spawn-time tracker write.
    """
    val = _tickets_field(cfg, repo_entry, "start_label")
    if isinstance(val, str) and val.strip():
        return val.strip()
    return None


def ticket_close_on_merge(
    cfg: dict | None = None, repo_entry: dict | None = None
) -> bool:
    """Whether the daemon performs its terminal tracker write when a PR merges
    (default: False) — `gh issue close` for GitHub, the "Done" state transition
    for Linear. Reads the `tickets` block's ``close_on_merge`` **per-field** (a
    repo without its own value inherits a global ``tickets.close_on_merge``).
    Opt-in because it makes the daemon a tracker *writer*.
    """
    return bool(_tickets_field(cfg, repo_entry, "close_on_merge"))


def ticket_inbox_states(
    cfg: dict | None = None, repo_entry: dict | None = None
) -> list[str]:
    """The state/list names the ticket inbox shows (`tickets.inbox_states`), or
    [] when unset.

    Unset keeps the provider's built-in active filter (Linear's unstarted/started
    types, Jira's `statusCategory != Done`, every Trello list) plus the
    dev_done/merge_done drop. Set, it **is** the whole filter: only tickets in a
    listed state appear, and the done drop is skipped — an explicitly listed
    state is wanted even when it equals `dev_done`.

    Matched by name: casefolded for Jira statuses and Trello lists, but
    **case-exact for Linear**, whose filter rides the GraphQL query and cannot
    casefold server-side. Ignored under `tickets: github` (issues are only
    open/closed) — `preflight._validate_inbox_states` warns rather than letting
    it silently do nothing.

    Declared on an org block it reaches every member through the ordinary
    per-field merge; a repo's own value wins outright.
    """
    val = _tickets_field(cfg, repo_entry, "inbox_states")
    if isinstance(val, str):
        return [val.strip()] if val.strip() else []
    if isinstance(val, list):
        return [s.strip() for s in val if isinstance(s, str) and s.strip()]
    return []


def review_command(cfg: dict | None = None, repo_entry: dict | None = None) -> str:
    """The slash command seeded as the first turn of an auto-spawned review
    worktree (per-repo `review_prs`).

    Default ``""`` — unset means cockpit seeds its own built-in review prose
    (`cockpit/prompts/review_prose.txt`). Override with `skills.review` per-repo
    or globally — e.g. a personal ``"/pr-review"``. Resolved `skills.review` repo
    → global → default; a non-string/blank value falls through to the next level.

    It deliberately does **not** default to Claude Code's built-in `/review`.
    All four `skills` fields name a command cockpit cannot see the definition of;
    the one thing cockpit can guarantee reaches a spawned workspace is prose it
    ships itself, so an unset field always resolves to a bundled template rather
    than a command whose behaviour belongs to someone else.
    """
    cfg = cfg if cfg is not None else load_config()
    return _skills_field(cfg, repo_entry, "review") or ""


def plan_command(cfg: dict | None = None, repo_entry: dict | None = None) -> str:
    """The slash command seeded as the first turn of a plan-only spawn (a PR or
    branch worth studying before implementing).

    Default ``""`` — unset means cockpit seeds its own built-in plan-only prose
    (`cockpit/prompts/plan_only.txt`). Override with `skills.plan` per-repo or
    globally — e.g. a personal ``"/plan-pr"``. Resolved `skills.plan` repo →
    global → default, same shape as `review_command`.
    """
    cfg = cfg if cfg is not None else load_config()
    return _skills_field(cfg, repo_entry, "plan") or ""


def actions_command(cfg: dict | None = None, repo_entry: dict | None = None) -> str:
    """The slash command seeded as the first turn of a GitHub-Actions-run-URL
    spawn.

    Default ``""`` — unset means cockpit seeds its own built-in Actions
    investigation prose (`cockpit/prompts/actions.txt`). Override with
    `skills.actions` per-repo or globally — e.g. a personal ``"/actions-pr"``.
    Resolved `skills.actions` repo → global → default, same shape as
    `review_command`.
    """
    cfg = cfg if cfg is not None else load_config()
    return _skills_field(cfg, repo_entry, "actions") or ""


def base_remote(cfg: dict | None = None, repo_entry: dict | None = None) -> str:
    """The git remote the footer ahead/staleness count measures against.

    Default ``"origin"``. On a fork whose `origin/<default>` is a stale mirror of
    the real upstream, the `↗` ahead-of-base count is dominated by that drift
    rather than the branch's own commits. Point this at the remote that carries
    upstream history (e.g. `"upstream"`) so `<remote>/<base>..HEAD` reflects the
    true delta. The base *branch* is still the PR's base (or the repo default);
    this only swaps the remote half of `<remote>/<branch>`. Worktree creation and
    push stay on `origin` — this is a read-only measurement knob.

    Resolved repo-block → global-block → default; a non-string/blank value falls
    through to the next level.
    """
    if repo_entry is not None:
        rv = repo_entry.get("base_remote")
        if isinstance(rv, str) and rv.strip():
            return rv.strip()
    cfg = cfg if cfg is not None else load_config()
    gv = cfg.get("base_remote")
    if isinstance(gv, str) and gv.strip():
        return gv.strip()
    return "origin"


def review_external(repo_entry: dict) -> bool:
    """Whether `review_prs` also auto-spawns a review workspace for a PR
    authored by someone who isn't a repo collaborator (default: False).

    `list_open_pr_heads` reports each candidate's `authorAssociation`; the
    `_spawn_missing_workspaces` gate only spawns OWNER/MEMBER/COLLABORATOR by
    default — an external/fork PR's body and diff are untrusted content that
    would otherwise reach a Bash-capable auto-spawned agent (prompt-injection
    risk on a public repo). Opt in per-repo with `review_external: true`, same
    shape as the `dependabot` per-repo bool.
    """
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
    """Claude Code permission rules (`mcp__<server>`, `WebFetch`, `Bash(curl *)`)
    denied in every session cockpit launches for this repo.

    The global list and the repo's are **unioned**, unlike every other repo-over-
    global field: a deny is a floor, and a repo setting its own list must not
    re-enable what the global one keeps off. An org's list still sits in the
    repo rung, so a repo's own list replaces it (`apply_org_defaults`).
    """
    cfg = cfg if cfg is not None else load_config()
    rules: list[str] = []
    for src in (cfg, repo_entry or {}):
        for rule in src.get("deny_tools") or []:
            if isinstance(rule, str) and rule.strip() and rule.strip() not in rules:
                rules.append(rule.strip())
    return rules


def update_stale_branches(cfg: dict, repo_entry: dict | None = None) -> bool:
    """Whether the slow tick may bring my own stale PR branches up to date with
    their base (default: False — opt in per repo, or globally).

    Opt-in because it is a *write* to GitHub from an unattended process, which
    follows the done-on-merge precedent (opt-in, viewer-gated, idempotent,
    logged). Scoped by `_update_branch_candidates` to PRs that are approved or
    snoozed — the two quiescent states, where no session is mid-turn on the
    branch.
    """
    if repo_entry is not None and "update_stale_branches" in repo_entry:
        return bool(repo_entry.get("update_stale_branches"))
    return bool(cfg.get("update_stale_branches"))


def update_branch_method(cfg: dict, repo_entry: dict | None = None) -> str:
    """`REBASE` (default) or `MERGE` for `update_stale_branches`.

    REBASE keeps history linear but rewrites the head, so a local worktree on
    that branch diverges from origin — `cycle._sync_updated_worktree` reconciles
    it. MERGE adds a merge commit and the local worktree fast-forwards instead.
    """
    raw = None
    if repo_entry is not None:
        raw = repo_entry.get("update_branch_method")
    if raw is None:
        raw = cfg.get("update_branch_method")
    value = str(raw or "rebase").strip().upper()
    return value if value in ("REBASE", "MERGE") else "REBASE"


def statusline_hidden(cfg: dict | None = None) -> set[str]:
    """Statusline field names the user has hidden (global, default none).

    Each entry is a footer field (see `STATUSLINE_FIELDS`);
    `footer_fields.field` skips a listed field so its footer segment renders empty.
    Lets a user drop pills they don't care about (e.g. `cost`, `session-time`,
    `rate-limit`). Non-string / unknown entries are ignored here — preflight
    hard-fails on them so a typo surfaces at daemon start rather than silently.
    """
    cfg = cfg if cfg is not None else load_config()
    raw = cfg.get("statusline_hide")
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
    """Whether Slack-thread spawn sources are enabled (default: False).

    When False (default), a Slack permalink passed to `cockpit new` still
    classifies as `slack` mode in `tickets.detect_source` (so the worktree lands
    on a codename branch instead of a garbage branch named after the URL), but
    spawn skips the Slack-MCP-fetch prompt — the workspace starts on the
    codename branch with the generic plan-only prompt carrying the URL as
    context, and the user can fetch the thread manually. Safer default for users
    without the Slack MCP configured.

    When True, spawn seeds the Slack-MCP fetch + branch/workspace rename prompt.
    There is deliberately no `claude mcp list` pre-flight — that probe is
    unreliable for claude.ai-managed connectors, so the fetch prompt's own
    retry-then-STOP logic handles a genuinely absent connector in-session (see
    `cockpit.lib.slack`). Every provider follows this rule; Linear was the last
    exception and its pre-flight has been removed.
    """
    return bool(load_config().get("use_slack", False))


def mod_toasts() -> bool:
    """Whether the mod toasts PR-state changes (default: True)."""
    return load_config().get("mod_toasts", True) is not False


def linear_dev_done(cfg: dict | None = None, repo_entry: dict | None = None) -> str:
    """Name of the Linear workflow state that the `devdone=` pill keys off
    (default: "Dev Done"). Matched case-insensitively against the ticket's live
    `state.name`. Set via the `tickets` block's ``dev_done`` (a string).
    """
    val = _tickets_field(cfg, repo_entry, "dev_done")
    if isinstance(val, str) and val.strip():
        return val.strip()
    return "Dev Done"


def linear_merge_done(cfg: dict | None = None, repo_entry: dict | None = None) -> str:
    """Name of the Linear workflow state a delivered ticket is moved to when its
    PR merges (default: "Done"). Distinct from `linear_dev_done` ("Dev
    Done") — that's where the passive `devdone=` pill lights up while the PR is
    *open*; this is the terminal state the `ticket_close_on_merge` writer
    transitions to on merge. Set via the `tickets` block's ``merge_done``.
    """
    val = _tickets_field(cfg, repo_entry, "merge_done")
    if isinstance(val, str) and val.strip():
        return val.strip()
    return "Done"


def linear_token_env(cfg: dict | None = None, repo_entry: dict | None = None) -> str:
    """Name of the env var holding this repo's Linear API key (`tickets
    .api_key_env`, default ``LINEAR_API_KEY``).

    Config stores the env var *name*, never the key itself — the indirection is
    what lets two orgs on separate Linear workspaces each point at their own
    credential (`api_key_env` resolves repo → org → global → default like every
    other `tickets` field, so an org block covers all its repos for free).
    """
    val = _tickets_field(cfg, repo_entry, "token_env")
    if isinstance(val, str) and val.strip():
        return val.strip()
    return LINEAR_API_KEY_ENV


def linear_api_key(cfg: dict | None = None, repo_entry: dict | None = None) -> str:
    """The Linear API key for this repo — `os.environ` read of the env var named
    by `linear_token_env`. Empty when unset (the Linear feature is then off).
    Never logged, never written to config or the cache."""
    return os.environ.get(linear_token_env(cfg, repo_entry)) or ""


def jira_site_url(cfg: dict | None = None, repo_entry: dict | None = None) -> str:
    """The Jira Cloud site base URL (e.g. ``https://acme.atlassian.net``) used by
    the `tickets: jira` provider's REST calls. Read from the `tickets` block's
    ``site_url`` (per-field repo → global), trailing slash stripped so the daemon
    never builds a ``//rest`` 404. Empty when unset — the provider then makes no
    REST call (feature off), same as Linear with no `LINEAR_API_KEY`.
    """
    val = _tickets_field(cfg, repo_entry, "site_url")
    if isinstance(val, str) and val.strip():
        return val.strip().rstrip("/")
    return ""


def jira_email(cfg: dict | None = None, repo_entry: dict | None = None) -> str:
    """The Jira account email paired with ``$JIRA_API_TOKEN`` for HTTP Basic auth.
    Read from the `tickets` block's ``email`` (per-field repo → global). Empty
    when unset (the provider then makes no REST call). Not a secret — the token
    is the credential — so it lives in config, not the env.
    """
    val = _tickets_field(cfg, repo_entry, "email")
    if isinstance(val, str) and val.strip():
        return val.strip()
    return ""


def jira_token_env(cfg: dict | None = None, repo_entry: dict | None = None) -> str:
    """Name of the env var holding this repo's Jira API token (`tickets
    .token_env`, default ``JIRA_API_TOKEN``) — the Jira half of the same env-name
    indirection as `linear_token_env`, so two orgs on separate Jira sites each
    carry their own token."""
    val = _tickets_field(cfg, repo_entry, "token_env")
    if isinstance(val, str) and val.strip():
        return val.strip()
    return JIRA_API_TOKEN_ENV


def jira_api_token(cfg: dict | None = None, repo_entry: dict | None = None) -> str:
    """The Jira API token for this repo — `os.environ` read of the env var named
    by `jira_token_env`. Empty when unset (Jira REST is then off)."""
    return os.environ.get(jira_token_env(cfg, repo_entry)) or ""


def jira_dev_done(cfg: dict | None = None, repo_entry: dict | None = None) -> str:
    """Name of the Jira status that the `devdone=` pill keys off (default
    "Dev Done"). Matched case-insensitively against the issue's live status name
    — the Jira analog of `linear_dev_done`. Set via the `tickets` block's
    ``dev_done`` (a string).
    """
    val = _tickets_field(cfg, repo_entry, "dev_done")
    if isinstance(val, str) and val.strip():
        return val.strip()
    return JIRA_DEV_DONE_DEFAULT


def jira_merge_done(cfg: dict | None = None, repo_entry: dict | None = None) -> str:
    """Name of the Jira status a delivered issue is transitioned to when its PR
    merges (default "Done"). Distinct from `jira_dev_done` ("Dev Done") —
    that's the passive pill while the PR is *open*; this is the terminal status
    the opt-in `ticket_close_on_merge` writer moves to on merge. Set via the
    `tickets` block's ``merge_done`` (a string).
    """
    val = _tickets_field(cfg, repo_entry, "merge_done")
    if isinstance(val, str) and val.strip():
        return val.strip()
    return "Done"


def trello_dev_done(cfg: dict | None = None, repo_entry: dict | None = None) -> str:
    """Name of the Trello list (board column) that lights the `devdone=` pill —
    the Trello analog of `jira_dev_done`, matched case-insensitively
    against the card's current list name. Set via the `tickets` block's
    ``dev_done``. **No default** — Trello boards name their lists
    arbitrarily, so an unset value (empty string) means the pill never lights
    (feature off), never a guessed list name.
    """
    val = _tickets_field(cfg, repo_entry, "dev_done")
    if isinstance(val, str) and val.strip():
        return val.strip()
    return ""


def trello_merge_done(cfg: dict | None = None, repo_entry: dict | None = None) -> str:
    """Name of the Trello list a delivered card is moved to when its PR merges —
    the Trello analog of `jira_merge_done`. Set via the `tickets` block's
    ``merge_done``. **No default** — an unset value (empty string) leaves
    the opt-in merge-move off, never guessing a list name.
    """
    val = _tickets_field(cfg, repo_entry, "merge_done")
    if isinstance(val, str) and val.strip():
        return val.strip()
    return ""


def trello_boards(cfg: dict | None = None, repo_entry: dict | None = None) -> list[str]:
    """The Trello boards this repo's cards live on (`tickets.board`), or [].

    Two jobs, and the list is for the second. **Routing**: a card short link
    (`trello.com/c/aB3xY`) carries no board, no project and no key prefix, so
    unlike Linear/Jira there's no free identifier match to start from — the board
    has to be fetched. Declaring one is therefore the opt-in: with no repo
    declaring a board, `cockpit new <card-url>` makes zero network calls and
    routes exactly as before. **Scope**: it is also what the ticket inbox asks
    for, and there it is required — see `tickets._trello_my_open`.

    A bare string is one board; a list is several, which one repo genuinely has
    (a team splits planning, engineering and ops across boards while every card
    on them is the same repo's work). Matched by name, casefolded, like every
    other provider state/list/status name.

    (The Linear analogue is `tickets.project`; there is deliberately no Trello
    `project` field — a board is the container a card's identity is missing.)
    """
    val = _tickets_field(cfg, repo_entry, "board")
    if isinstance(val, str):
        return [val.strip()] if val.strip() else []
    if isinstance(val, list):
        return [b.strip() for b in val if isinstance(b, str) and b.strip()]
    return []


def trello_labels(cfg: dict | None = None, repo_entry: dict | None = None) -> list[str]:
    """The Trello labels marking a card as this repo's work (`tickets.label`), or [].

    Routing only, and only below the board: `tickets._trello_narrow_repos` reaches
    it when several repos share one board, the shape `board` cannot express. A
    label is orthogonal to the list, so unlike routing on the list name it does
    not compete with `inbox_states` / `dev_done` / `merge_done` for the one field
    that says how far along a card is — the card keeps its stage flow and carries
    its owner throughout.

    A repo declaring none is the board's default, taking every card no label
    claims. A bare string is one label, a list several; matched by name,
    casefolded, like every other provider state/list/board name.
    """
    val = _tickets_field(cfg, repo_entry, "label")
    if isinstance(val, str):
        return [val.strip()] if val.strip() else []
    if isinstance(val, list):
        return [lb.strip() for lb in val if isinstance(lb, str) and lb.strip()]
    return []


def trello_key_env(cfg: dict | None = None, repo_entry: dict | None = None) -> str:
    """Name of the env var holding this repo's Trello API key (`tickets.key_env`,
    default ``TRELLO_API_KEY``). Trello needs a key *and* a token, so it has two
    name fields (`key_env` / `token_env`) where Linear/Jira have one."""
    val = _tickets_field(cfg, repo_entry, "key_env")
    if isinstance(val, str) and val.strip():
        return val.strip()
    return TRELLO_API_KEY_ENV


def trello_token_env(cfg: dict | None = None, repo_entry: dict | None = None) -> str:
    """Name of the env var holding this repo's Trello API token (`tickets
    .token_env`, default ``TRELLO_API_TOKEN``). Shares the field *name* with
    Jira's token — the provider decides which one is in play, so preflight
    accepts `token_env` under either."""
    val = _tickets_field(cfg, repo_entry, "token_env")
    if isinstance(val, str) and val.strip():
        return val.strip()
    return TRELLO_API_TOKEN_ENV


def trello_api_key(cfg: dict | None = None, repo_entry: dict | None = None) -> str:
    """The Trello API key for this repo — `os.environ` read of `trello_key_env`.
    Empty when unset (Trello REST is then off)."""
    return os.environ.get(trello_key_env(cfg, repo_entry)) or ""


def trello_api_token(cfg: dict | None = None, repo_entry: dict | None = None) -> str:
    """The Trello API token for this repo — `os.environ` read of
    `trello_token_env`. Empty when unset (Trello REST is then off)."""
    return os.environ.get(trello_token_env(cfg, repo_entry)) or ""


# The env-*name* readers, one per credential. Used to enumerate every name a
# config could resolve to (`credential_env_names`).
_CREDENTIAL_ENV_READERS = (
    linear_token_env,
    jira_token_env,
    trello_key_env,
    trello_token_env,
)

# The names cockpit uses when nothing is configured — always treated as
# credential-bearing, even if some repo points its own field elsewhere.
_DEFAULT_CREDENTIAL_ENVS = frozenset(
    {
        LINEAR_API_KEY_ENV,
        JIRA_API_TOKEN_ENV,
        TRELLO_API_KEY_ENV,
        TRELLO_API_TOKEN_ENV,
    }
)


def credential_env_names(cfg: dict | None = None) -> set[str]:
    """Every env var *name* that holds a ticket-provider credential under `cfg`.

    The union of each provider's resolved name across the global `tickets` block,
    every repo entry, and every `orgs` block (orgs are scanned directly as well as
    via their already-merged member repos, so a name is caught even from an org
    with no loaded member), plus the four defaults.

    The daemon holds these; spawned agent sessions must not (they read trackers
    through their MCP connectors), so `_bg_spawn_pr` strips exactly this set from
    the child environment, and every claude launch carries the same set as an
    `env -u` prefix (`prompts.claude_command(strip_env=...)`). Names only — a
    value never leaves `os.environ`.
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
    """The shipped mod, under brew's unversioned `opt/` path when installed from
    a Cellar, so `brew upgrade` cannot dangle the settings entry."""
    return Path(stable_brew_path(str(Path(__file__).resolve().parent.parent / "mod")))


def _settings_path() -> Path:
    return Path.home() / ".claude" / "settings.json"


def _load_settings(path: Path) -> tuple[str | None, dict | None]:
    """(original text, parsed object); parsed is None when the file is not a
    JSON object, which every writer here refuses to rewrite."""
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
    """Load settings.json once, apply `transforms` in order, write once (one
    backup) only if the text changed. True iff the file was written."""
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
    """Point `CLAUDE_CODE_PLUGIN_DIRS` at `mod_dir()` and write `COCKPIT_ARGV`.

    Replaces a stale `/cockpit/mod` part (an old Cellar or worktree path) and
    keeps every other part. A malformed file or a non-string value is left
    untouched. True iff the file changed.
    """
    refused: list[bool] = []
    if _edit_settings(settings_path or _settings_path(), _add_mod_entry(refused)):
        return True
    if not refused:
        print("cockpit mod entry unchanged")
    return False


def uninstall_mod(settings_path: Path | None = None) -> bool:
    """Inverse of `install_mod`: drop cockpit's parts and `COCKPIT_ARGV`, then any
    key and `env` left empty. True iff the file changed."""
    return _edit_settings(settings_path or _settings_path(), _drop_mod_entry)


# Ownership test for the pre-mod hook sweep — never a bare substring match, so
# an unrelated hook that merely mentions "cockpit statusline" isn't swept up.
_COCKPIT_HOOK_CMD_RE = re.compile(r"^cockpit (statusline|idle-pill)(\s|$)")


def _is_cockpit_hook_group(group: dict) -> bool:
    """True if a settings.json hook group is one a pre-mod cockpit installed."""
    for h in group.get("hooks", []):
        cmd = str(h.get("command", "")).strip()
        if _COCKPIT_HOOK_CMD_RE.match(cmd):
            return True
    return False


def mod_installed(settings_path: Path | None = None) -> bool:
    """True iff ~/.claude/settings.json loads the cockpit mod, the only reader
    of a queued delivery."""
    _, data = _load_settings(settings_path or _settings_path())
    env = data.get("env") if data else None
    dirs = env.get(MOD_DIRS_ENV) if isinstance(env, dict) else None
    return isinstance(dirs, str) and any(
        _is_cockpit_mod_part(p) for p in dirs.split(":")
    )


def claude_integration_present(settings_path: Path | None = None) -> bool:
    """True iff `cockpit setup` has run: the mod entry, or a pre-mod hook or
    statusLine, is in ~/.claude/settings.json. `cockpit watch` uses this to
    migrate and re-assert without installing onto someone who never opted in."""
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
    """Remove the pre-mod slash-command files from `~/.claude/commands/`.

    Deletes a file only when its bytes match a template cockpit shipped. An
    edited file, or the user's own command with the same name, stays and is
    named on stderr. True iff it removed a file."""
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
        if len(kept) != len(hooks[event]):
            removed = True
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
    """Drop the hook groups a pre-mod `cockpit setup` installed.

    Removes every hook group `_is_cockpit_hook_group` matches, prunes any event
    list (and the whole `hooks` block) left empty, and preserves unrelated user
    hooks. Backs up before rewriting. Returns True iff it changed the file.
    """
    return _edit_settings(settings_path or _settings_path(), _drop_cockpit_hooks)


def clear_cockpit_statusline(settings_path: Path | None = None) -> bool:
    """Drop the statusLine a pre-mod `cockpit setup` installed.

    Removes Claude Code's `statusLine` only when it points at cockpit's shim
    (`cockpit.cli statusline` / `cockpit statusline`) — a user's own statusLine
    is left untouched. Backs up before rewriting. Returns True iff it changed
    the file.
    """
    return _edit_settings(settings_path or _settings_path(), _drop_cockpit_statusline)


def migrate_claude_integration(
    settings_path: Path | None = None, commands_dir: Path | None = None
) -> None:
    """Move a pre-mod install onto the mod, idempotently: command files, then
    the statusLine and hooks, then the mod entry, so a session never sees both."""
    uninstall_claude_commands(commands_dir)
    _edit_settings(
        settings_path or _settings_path(),
        _drop_cockpit_hooks,
        _drop_cockpit_statusline,
        _add_mod_entry(),
    )


def teardown_claude_integration() -> None:
    """Reverse the Claude-Code-facing writes `cockpit setup` made.

    `brew uninstall cockpit` removes only the Cellar; the settings entries live
    outside the brew prefix and would otherwise point at a missing mod. This
    drops the mod entry, any pre-mod hooks, statusLine and command files, and
    turns cmux's native sidebar PR row back on. It does **not** touch
    `~/.config/{cship,starship}.toml` or `~/.config/cockpit`.
    """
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
