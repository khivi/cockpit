from __future__ import annotations

import json
import os
from pathlib import Path

from . import config
from .config import COCKPIT_HOME

# outside config.json: parking keeps the repo registered and never rewrites hand-edited config
HIDDEN_PATH = COCKPIT_HOME / "hidden-repos.json"


def _key(repo_path: str | Path) -> str:
    return str(Path(os.path.expanduser(str(repo_path))).resolve())


def load_hidden() -> set[str]:
    try:
        data = json.loads(HIDDEN_PATH.read_text())
    except (OSError, json.JSONDecodeError):
        return set()
    return {str(p) for p in data} if isinstance(data, list) else set()


def is_hidden(repo_path: str | Path) -> bool:
    return _key(repo_path) in load_hidden()


def toggle_hidden(repo_path: str | Path) -> bool:
    key = _key(repo_path)
    hidden = load_hidden()
    now_hidden = key not in hidden
    hidden.symmetric_difference_update({key})
    HIDDEN_PATH.parent.mkdir(parents=True, exist_ok=True)
    config._atomic_write_text(HIDDEN_PATH, json.dumps(sorted(hidden), indent=2) + "\n")
    return now_hidden
