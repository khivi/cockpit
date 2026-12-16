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
    return _BY_ISSUE.get(issue.split()[0] if issue else "", lambda s: s)
