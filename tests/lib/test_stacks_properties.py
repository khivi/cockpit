from __future__ import annotations

import pytest
from hypothesis import given
from hypothesis import strategies as st

from cockpit.lib.gh import PR
from cockpit.lib.stacks import find_stacks, stack_order

NAMES = ["", "a", "b", "c", "d", "e"]


def _pr(number: int, branch: str, base: str, state: str = "OPEN") -> PR:
    return PR(
        number=number,
        title=f"t{number}",
        branch=branch,
        url=f"u{number}",
        author="me",
        is_draft=False,
        review_decision="",
        mergeable="MERGEABLE",
        ci="",
        unaddressed=0,
        total_from_others=0,
        state=state,
        base=base,
    )


@st.composite
def pr_lists(draw: st.DrawFn) -> list[PR]:
    numbers = draw(st.lists(st.integers(1, 30), unique=True, max_size=8))
    return [
        _pr(
            number,  # unique, as on GitHub; a repeated branch is a stale duplicate
            draw(st.sampled_from(NAMES)),
            draw(st.sampled_from(NAMES)),
            draw(st.sampled_from(["OPEN", "OPEN", "MERGED", "CLOSED"])),
        )
        for number in numbers
    ]


@pytest.mark.covers("stacks.chains~1")
@given(pr_lists())
def test_find_stacks_chains_are_well_formed(prs: list[PR]) -> None:
    live: dict[str, PR] = {}
    for pr in prs:
        if (
            pr.state == "OPEN"
            and pr.branch
            and pr.number >= live.get(pr.branch, pr).number
        ):
            live[pr.branch] = pr
    stacks = find_stacks(prs)
    claimed: list[int] = []
    for chain in stacks:
        assert len(chain) >= 2
        # only the live (highest-numbered, open) PR of a branch is a member
        assert all(live.get(pr.branch) is pr for pr in chain)
        root, rest = chain[0], chain[1:]
        assert root.base not in live or live[root.base].number == root.number
        # root-first: every later member hangs off an earlier member
        for i, pr in enumerate(rest, start=1):
            assert pr.base in {m.branch for m in chain[:i]}
        claimed.extend(pr.number for pr in chain)
    assert len(claimed) == len(set(claimed))


@pytest.mark.covers("stacks.chains~1")
@given(st.permutations(range(1, 6)), st.integers(2, 5))
def test_find_stacks_linear_chain_in_order(order: list[int], size: int) -> None:
    branches = [f"b{i}" for i in range(size)]
    prs = [
        _pr(i + 1, branches[i], branches[i - 1] if i else "main") for i in range(size)
    ]
    shuffled = [prs[i - 1] for i in order if i <= size]
    assert [[p.number for p in c] for c in find_stacks(shuffled)] == [
        list(range(1, size + 1))
    ]


@st.composite
def graphs(draw: st.DrawFn) -> tuple[list[str], dict[str, str]]:
    branches = draw(st.lists(st.sampled_from(NAMES), max_size=8))
    bases = {b: draw(st.sampled_from(NAMES)) for b in NAMES}
    return branches, bases


@pytest.mark.covers("stacks.order~1")
@given(graphs())
def test_stack_order_is_permutation_with_one_level(
    graph: tuple[list[str], dict[str, str]],
) -> None:
    branches, bases = graph
    out = stack_order(branches, lambda b: bases[b])
    assert sorted(i for i, _ in out) == list(range(len(branches)))
    assert {d for _, d in out} <= {0, 1}
    if out:
        assert out[0][1] == 0


@pytest.mark.covers("stacks.nesting~1")
@given(st.integers(2, 6), st.randoms(use_true_random=False))
def test_stack_order_line_is_tip_first_and_flat(k: int, rnd) -> None:
    perm = list(range(k))
    rnd.shuffle(perm)
    names = [f"b{p}" for p in perm]  # names[j] is stacked on names[j - 1]
    bases = {n: (names[j - 1] if j else "main") for j, n in enumerate(names)}
    out = stack_order(names, lambda b: bases[b])
    assert out[0] == (k - 1, 0)
    assert sorted(out[1:]) == [(j, 1) for j in range(k - 1)]


@pytest.mark.covers("stacks.order~1")
@given(graphs())
def test_stack_order_unstacked_keep_original_order(
    graph: tuple[list[str], dict[str, str]],
) -> None:
    branches, bases = graph
    branches = list(dict.fromkeys(b for b in branches if b))
    out = stack_order(branches, lambda b: bases[b])
    bases_used = {bases[b] for b in branches if bases[b] != b}
    alone = [
        i
        for i, b in enumerate(branches)
        if (bases[b] not in branches or bases[b] == b) and b not in bases_used
    ]
    assert [i for i, _ in out if i in alone] == alone
    assert all(d == 0 for i, d in out if i in alone)


@pytest.mark.covers("stacks.cycle~1")
@given(st.integers(2, 5))
def test_stack_order_base_cycle_falls_back_flat(k: int) -> None:
    branches = [f"b{i}" for i in range(k)]
    out = stack_order(branches, lambda b: f"b{(int(b[1:]) + 1) % k}")
    assert out == [(i, 0) for i in range(k)]
