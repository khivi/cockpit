from __future__ import annotations

from .colors import Colorizer, dim, green, red, yellow

_BY_ISSUE = {
    "clean": green,
    "approved": green,
    "comments": red,
    "changes-requested": red,
    "ci": red,
    "conflicts": red,
    "draft": dim,
    "orphan": yellow,
}


def issue_color(issue: str) -> Colorizer:
    base = issue.split()[0] if issue else ""
    return _BY_ISSUE.get(base, lambda s: s)
