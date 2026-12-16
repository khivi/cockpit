from __future__ import annotations

import tomllib
from importlib import metadata
from pathlib import Path

from . import config

_PYPROJECT = Path(__file__).resolve().parents[2] / "pyproject.toml"
_DIST_NAMES = ("cmux-cockpit", "cockpit")  # current dist, then the legacy editable-install name


def running_version() -> str:
    for dist in _DIST_NAMES:
        try:
            return metadata.version(dist).strip()
        except (metadata.PackageNotFoundError, ValueError):
            continue
    try:
        return str(tomllib.loads(_PYPROJECT.read_text())["project"]["version"]).strip()
    except (OSError, tomllib.TOMLDecodeError, KeyError):
        return ""


def upgraded_version() -> str:
    """The version if it changed since the last run; "" on first run, unknown version or any I/O failure."""
    current = running_version()
    if not current:
        return ""
    marker = config.COCKPIT_RUNTIME_DIR / "last-seen-version"  # read late: tests reload config
    try:
        previous = marker.read_text().strip()
    except OSError:
        previous = ""
    if previous == current:
        return ""
    try:
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text(current + "\n")
    except OSError:
        return ""
    return current if previous else ""
