from __future__ import annotations

import os
import shutil
import sys

_VALID_TOOLS = frozenset({"cmux", "limux", "none", "auto"})


def resolve_tool() -> str:
    from .config import load_config

    explicit = str(load_config().get("tool", "auto"))
    if explicit not in _VALID_TOOLS:
        print(
            f"cockpit: invalid 'tool' value {explicit!r} "
            f"(expected one of {sorted(_VALID_TOOLS)}); falling back to 'auto'",
            file=sys.stderr,
        )
        explicit = "auto"
    if explicit != "auto":
        return explicit
    return next((t for t in ("cmux", "limux") if shutil.which(t)), "none")


def is_cmux() -> bool:
    return resolve_tool() == "cmux"


def is_limux() -> bool:
    return resolve_tool() == "limux"


def own_workspace_id() -> str | None:
    """The caller's own workspace id from the backend's env (`CMUX_WORKSPACE_ID`
    or `LIMUX_WORKSPACE_ID`), or None outside one."""
    var = "LIMUX_WORKSPACE_ID" if is_limux() else "CMUX_WORKSPACE_ID"
    return os.environ.get(var) or None


def has_workspace_backend() -> bool:
    return resolve_tool() != "none"
