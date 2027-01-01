from __future__ import annotations

import json
import os
from collections.abc import Callable
from pathlib import Path

_USE_COLOR = os.environ.get("NO_COLOR") is None

Colorizer = Callable[[str], str]


def _read_theme() -> str:
    home = os.environ.get("COCKPIT_HOME")
    base = Path(home) if home else Path.home() / ".config" / "cockpit"
    try:
        with (base / "config.json").open() as f:
            theme = json.load(f).get("theme", "dark")
    except (OSError, ValueError):
        return "dark"
    return theme if theme in ("dark", "light") else "dark"


_LIGHT = _read_theme() == "light"


def _ansi(code: str) -> Colorizer:
    return (lambda s: f"\x1b[{code}m{s}\x1b[0m") if _USE_COLOR else (lambda s: s)


dim = _ansi("2")
bold = _ansi("1")
red = _ansi("31")
green = _ansi("32")
yellow = _ansi("33")
blue = _ansi("94")
magenta = _ansi("35")
cyan = _ansi("36")

# Only the neutral greys change with the light theme.
slate = _ansi("38;5;236" if _LIGHT else "38;5;243")
azure = _ansi("38;5;38")
orange = _ansi("38;5;172")
crimson = _ansi("38;5;160")
leaf = _ansi("38;5;34")
amber = _ansi("38;5;220")
shadow = _ansi("38;5;238" if _LIGHT else "38;5;240")

bold_slate = _ansi("1;38;5;236" if _LIGHT else "1;38;5;243")
bold_azure = _ansi("1;38;5;32")
bold_orange = _ansi("1;38;5;172")
bold_leaf = _ansi("1;38;5;34")
bold_crimson = _ansi("1;38;5;160")
bold_violet = _ansi("1;38;5;91")
bold_ruby = _ansi("1;38;5;88")
italic_shadow = _ansi("3;38;5;238" if _LIGHT else "3;38;5;240")
bold_shadow = _ansi("1;38;5;238" if _LIGHT else "1;38;5;240")

# Keys are the valid `sidebar_color` names.
CMUX_COLOR_ANSI: dict[str, Colorizer] = {
    name: _ansi(f"1;38;5;{n}")
    for name, n in (
        ("Red", 196),
        ("Crimson", 160),
        ("Orange", 172),
        ("Amber", 214),
        ("Olive", 142),
        ("Green", 34),
        ("Teal", 37),
        ("Aqua", 44),
        ("Blue", 33),
        ("Navy", 25),
        ("Indigo", 61),
        ("Purple", 91),
        ("Magenta", 165),
        ("Rose", 211),
        ("Brown", 130),
        ("Charcoal", 240),
    )
}

# cmux `sidebar_color` → Claude `/color`, matching the prompt bar to the sidebar.
# Only hues readable under every Claude theme: yellow/cyan wash out on light and
# ANSI backgrounds, pink renders as purple under ANSI. `/color` has no grey.
CMUX_TO_CLAUDE_COLOR: dict[str, str | None] = {
    "Red": "red",
    "Crimson": "red",
    "Orange": "orange",
    "Amber": "orange",
    "Olive": "green",
    "Green": "green",
    "Teal": "blue",
    "Aqua": "blue",
    "Blue": "blue",
    "Navy": "blue",
    "Indigo": "blue",
    "Purple": "purple",
    "Magenta": "purple",
    "Rose": "purple",
    "Brown": "red",
    "Charcoal": None,
}
