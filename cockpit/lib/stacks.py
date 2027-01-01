from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .gh import PR


def find_stacks(prs: Iterable[PR]) -> list[list[PR]]:
    """Root-first chains of >= 2 open PRs; a PR's parent is the open PR whose head is its base."""
    by_branch: dict[str, PR] = {}
    for pr in prs:
        # A stale duplicate head branch loses to the highest number.
        if (
            pr.state == "OPEN"
            and pr.branch
            and pr.number >= by_branch.get(pr.branch, pr).number
        ):
            by_branch[pr.branch] = pr

    children: dict[int, list[PR]] = {}
    roots: list[PR] = []
    for pr in sorted(by_branch.values(), key=lambda p: p.number):
        parent = by_branch.get(pr.base) if pr.base else None
        if parent is None or parent.number == pr.number:
            roots.append(pr)
        else:
            children.setdefault(parent.number, []).append(pr)

    stacks: list[list[PR]] = []
    seen: set[int] = set()
    for root in roots:
        chain: list[PR] = []
        queue = [root]
        while queue:
            pr = queue.pop(0)
            if pr.number in seen:
                continue
            seen.add(pr.number)
            chain.append(pr)
            queue.extend(children.get(pr.number, ()))
        if len(chain) > 1:
            stacks.append(chain)
    return stacks


def stack_order(
    branches: Sequence[str], base_of: Callable[[str], str]
) -> list[tuple[int, int]]:
    """(index, depth) per branch: each stack's tip at depth 0, the rest flat at depth 1."""
    index_of = {b: i for i, b in enumerate(branches) if b}
    children: dict[int, list[int]] = {}
    roots: list[int] = []
    for i, branch in enumerate(branches):
        parent = index_of.get(base_of(branch)) if branch else None
        if parent is None or parent == i:
            roots.append(i)
        else:
            children.setdefault(parent, []).append(i)

    out: list[tuple[int, int]] = []
    seen: set[int] = set()
    for root in roots:
        chain: list[tuple[int, int]] = []
        queue = [(root, 0)]
        while queue:
            i, depth = queue.pop()
            if i in seen:
                continue
            seen.add(i)
            chain.append((i, depth))
            queue.extend((child, depth + 1) for child in reversed(children.get(i, [])))
        tip, _ = max(chain, key=lambda pair: pair[1])
        out.append((tip, 0))
        out.extend((i, 1) for i, _ in chain if i != tip)
    # Members of a base cycle are never reached by the walk: keep them, flat.
    out.extend((i, 0) for i in range(len(branches)) if i not in seen)
    return out


def chain_tip(base_of: Mapping[str, str], branch: str) -> str:
    """Deepest branch stacked on `branch` (ties: first walked), else `branch`."""
    children: dict[str, list[str]] = {}
    for head, base in base_of.items():
        if head and base and base != head:
            children.setdefault(base, []).append(head)

    tip, deepest = branch, 0
    seen = {branch}
    queue = [(branch, 0)]
    while queue:
        cur, depth = queue.pop(0)
        if depth > deepest:
            tip, deepest = cur, depth
        for child in sorted(children.get(cur, ())):
            if child not in seen:
                seen.add(child)
                queue.append((child, depth + 1))
    return tip
