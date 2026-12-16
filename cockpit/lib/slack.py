from __future__ import annotations

import re

_HOST = r"https?://(?:[a-z0-9][a-z0-9-]*\.slack\.com/archives/([A-Z0-9]+)/p(\d+)|app\.slack\.com/client/([A-Z0-9]+)/([A-Z0-9]+))"
SLACK_URL_RE = re.compile(_HOST, re.IGNORECASE)


def is_slack_url(value: str) -> bool:
    return SLACK_URL_RE.match(value) is not None


def slack_seed(url: str) -> str:
    """Stable thread identity (lowercased channel[/team] + ts), invariant to query params."""
    m = SLACK_URL_RE.match(url)
    if m and m.group(1):
        return f"{m.group(1).lower()}/{m.group(2)}"
    if m:
        return f"{m.group(3).lower()}/{m.group(4).lower()}"
    return url.split("?", 1)[0].split("#", 1)[0]
