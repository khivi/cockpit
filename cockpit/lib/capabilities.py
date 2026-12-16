from __future__ import annotations

import json
from dataclasses import dataclass
from functools import lru_cache

REQUIRED_VERBS: dict[str, str] = {
    "send": "nudges and broadcast",
    "send-key": "nudges and broadcast",
    "list-status": "the nudge idle-gate",
    "list-workspaces": "workspace inventory",
    "new-workspace": "workspace spawning",
}
REQUIRED_CAPABILITIES: dict[str, str] = {
    "workspace.read_state.v1": "workspace state reads",
    "terminal.input.ordered.v1": "ordered nudge delivery",
    "events.v1": "the cmux event stream",
    "workspace.groups.v1": "sidebar folds (stacks, reviews, snoozed)",
}


@dataclass(frozen=True)
class BackendProbe:
    verbs: frozenset[str]
    capabilities: frozenset[str]
    # browser-status is a runtime toggle; capability ids advertise it even when off.
    browser_enabled: bool = False

    @property
    def supports_capabilities(self) -> bool:
        return "capabilities" in self.verbs

    def missing_verbs(self) -> tuple[str, ...]:
        return tuple(v for v in REQUIRED_VERBS if v not in self.verbs)

    def missing_capabilities(self) -> tuple[str, ...]:
        return tuple(c for c in REQUIRED_CAPABILITIES if c not in self.capabilities)


def parse_verbs(help_text: str) -> frozenset[str]:
    """First token of each alternative on the indented lines of the `Commands:` section."""
    verbs: set[str] = set()
    in_section = False
    for line in help_text.splitlines():
        if not line.startswith((" ", "\t")):
            if line.strip():
                in_section = line.strip() == "Commands:"
            continue
        if not in_section:
            continue
        head = line.strip()
        for stop in ("[", "<", "("):
            if (idx := head.find(stop)) != -1:
                head = head[:idx]
        for alternative in head.split("|"):
            token = alternative.split()
            if token and token[0][:1].isalpha():
                verbs.add(token[0])
    return frozenset(verbs)


def parse_capabilities(blob: str) -> frozenset[str]:
    try:
        payload = json.loads(blob)
    except (ValueError, TypeError):
        return frozenset()
    if not isinstance(payload, dict):
        return frozenset()
    return frozenset(c for c in payload.get("capabilities") or () if isinstance(c, str))


@lru_cache(maxsize=1)
def probe() -> BackendProbe:
    from .cmux import cmux
    from .tool import is_cmux

    if not is_cmux():
        return BackendProbe(frozenset(), frozenset())
    verbs = parse_verbs(cmux("--help", check=False))
    browser = "browser-status" in verbs and cmux("browser-status", check=False).strip().lower() == "enabled"
    caps = parse_capabilities(cmux("capabilities", check=False)) if "capabilities" in verbs else frozenset()
    return BackendProbe(verbs, caps, browser_enabled=browser)


def has_capability(name: str) -> bool:
    return name in probe().capabilities
