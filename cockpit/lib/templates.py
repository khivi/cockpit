from __future__ import annotations

from functools import cache
from importlib.resources import files


@cache
def _raw(name: str) -> str:
    return (
        (files("cockpit.prompts") / f"{name}.txt")
        .read_text(encoding="utf-8")
        .rstrip("\n")
    )


def render(name: str, /, **fields: object) -> str:
    return _raw(name).format(**fields)
