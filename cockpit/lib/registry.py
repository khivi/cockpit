from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import cast

from . import config
from .config import ensure_state_dirs
from .gh import default_branch, gh_self_user
from .git import main_worktree_path


def repo_root() -> Path:
    path = main_worktree_path()
    if path is None:
        raise RuntimeError("not in a git repo — cd into the main repo first")
    return path


def _prompt_branch_prefix(default: str) -> str:
    if not sys.stdin.isatty():
        return default
    hint = f"[{default}]" if default else "[]"
    try:
        resp = input(
            f"branch prefix {hint} (enter to accept, '-' for no prefix): "
        ).strip()
    except EOFError:
        return default
    return default if resp == "" else "" if resp == "-" else resp


def register_cwd(use_worktree: bool = True) -> dict:
    ensure_state_dirs()
    repo = repo_root().resolve()
    try:
        gh_user = gh_self_user()
    except RuntimeError:
        gh_user = ""
    base = default_branch(repo)
    name = repo.name

    if config.CONFIG_PATH.exists():
        with config.CONFIG_PATH.open() as f:
            cfg = json.load(f)
    else:
        cfg = {
            "repos": [],
            "slow_poll_interval_seconds": 300,
            "fast_poll_interval_seconds": 30,
        }

    repos = cfg.setdefault("repos", [])
    for r in repos:
        if Path(r["path"]).expanduser().resolve() == repo:
            print(f"already managed: {repo}")
            return cast(dict, r)

    default_prefix = f"{gh_user}/" if gh_user else ""
    prefix = _prompt_branch_prefix(default_prefix) if use_worktree else default_prefix
    entry: dict = {
        "name": name,
        "path": str(repo),
        "branch_prefix": prefix,
        "default_base": base,
    }
    if not use_worktree:
        entry["use_worktree"] = False
    repos.append(entry)
    with config.CONFIG_PATH.open("w") as f:
        json.dump(cfg, f, indent=2)
    print(f"added repo: {name} at {repo} (prefix={prefix}, base={base})")
    return entry
