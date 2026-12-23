from __future__ import annotations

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


def has_workspace_backend() -> bool:
    return resolve_tool() != "none"
