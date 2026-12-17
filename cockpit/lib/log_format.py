from __future__ import annotations

from .colors import Colorizer, dim


def verb(label: str, *, width: int = 9, color: Colorizer | None = None) -> str:
    return (color if color is not None else dim)(f"{label:<{width}}")
