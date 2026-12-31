"""In lib/, not orchestrators/, so lib.daemon_signal can import it without a lib -> orchestrators dependency."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class TeardownRequest:
    ref: str
    name: str = ""
    worktree_path: Path | None = None
    branch: str | None = None
    repo_path: Path | None = None
    repo_name: str | None = None
    forced: bool = False
    delete_branch: bool = False
    is_mine: bool = True
