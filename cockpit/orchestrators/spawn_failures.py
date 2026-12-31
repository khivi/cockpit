from __future__ import annotations

from dataclasses import dataclass, field

from cockpit.lib import spawn_results
from cockpit.lib.cache import write_spawn_failures


@dataclass
class SpawnFailures:
    # keyed by every name a marker may carry for a repo (nwo or config name)
    open_prs: dict[str, dict[int, str]] = field(default_factory=dict)
    pr_branch: dict[str, dict[int, str]] = field(default_factory=dict)
    branches: dict[str, set[str]] = field(default_factory=dict)
    # a repo failed to report: the list is short, so it must not be written
    partial: bool = False

    def add(
        self,
        names: list[str],
        prs: dict[int, tuple[str, str]],
        branches: set[str],
    ) -> None:
        for name in filter(None, names):
            self.open_prs[name] = {n: t for n, (t, _b) in prs.items()}
            self.pr_branch[name] = {n: b for n, (_t, b) in prs.items()}
            self.branches[name] = branches


def publish(acc: SpawnFailures, *, dry: bool = False) -> list[dict] | None:
    pending = spawn_results.iter_pending()
    if pending is None:
        return None
    out: list[dict] = []
    for r in pending:
        titles = acc.open_prs.get(r.repo)
        if titles is None:
            continue  # repo did not report this cycle: leave its markers alone
        branch = acc.pr_branch[r.repo].get(r.pr)
        if branch is None or branch in acc.branches[r.repo]:
            if not dry:
                spawn_results.clear(r.repo, r.pr)
            continue
        out.append(
            {
                "pr": r.pr,
                "repo": r.repo,
                "title": titles[r.pr],
                "failures": r.failures,
                "ts": r.ts,
                "error": r.error,
            }
        )
    if not dry and not acc.partial:
        write_spawn_failures(out)
    return out
