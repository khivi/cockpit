from __future__ import annotations

import re

SLACK_URL_RE = re.compile(
    r"https?://"
    r"(?:[a-z0-9][a-z0-9-]*\.slack\.com/archives/[A-Z0-9]+/p\d+"
    r"|app\.slack\.com/client/[A-Z0-9]+/[A-Z0-9]+)",
    re.IGNORECASE,
)
_ARCHIVES_RE = re.compile(
    r"https?://[a-z0-9][a-z0-9-]*\.slack\.com/archives/([A-Z0-9]+)/p(\d+)",
    re.IGNORECASE,
)
_CLIENT_RE = re.compile(
    r"https?://app\.slack\.com/client/([A-Z0-9]+)/([A-Z0-9]+)", re.IGNORECASE
)


def is_slack_url(value: str) -> bool:
    return SLACK_URL_RE.match(value) is not None


def slack_seed(url: str) -> str:
    """Thread identity independent of query params and link shape (seeds the codename)."""
    if m := _ARCHIVES_RE.match(url):
        return f"{m.group(1).lower()}/{m.group(2)}"
    if m := _CLIENT_RE.match(url):
        return f"{m.group(1).lower()}/{m.group(2).lower()}"
    return url.split("?", 1)[0].split("#", 1)[0]
