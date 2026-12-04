import re
import string

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from cockpit.lib.cache import strip_control
from cockpit.lib.constants import MAIN_BRANCHES
from cockpit.lib.gh import (
    _SYNTH_PR_BRANCH_RE,
    PR,
    _one_pr_per_branch,
    pr_worktree_branch,
)
from cockpit.lib.git import slugify

_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")
_SLUG = re.compile(r"^(?:[a-z0-9]+(?:-[a-z0-9]+)*)?$")
# Arbitrary unicode rarely yields long ASCII runs, which is where the length cap bites.
_branchy = st.one_of(
    st.text(), st.text(alphabet=string.ascii_letters + string.digits + "-_/ .")
)


@given(_branchy, st.integers(min_value=1, max_value=60))
@example("ab-cd", 3)  # the cap lands on a separator
def test_slugify_is_a_clean_bounded_idempotent_slug(s, max_len):
    out = slugify(s, max_len)
    assert _SLUG.match(out)
    assert len(out) <= max_len
    assert slugify(out, max_len) == out


@given(st.text(alphabet=string.ascii_letters + string.digits + "-_/ ."))
def test_slugify_ignores_ascii_case(s):
    assert slugify(s.upper()) == slugify(s.lower()) == slugify(s)


@given(st.integers(min_value=1), st.text(), st.text())
def test_non_trunk_head_is_the_worktree_branch(number, head, base):
    if head in MAIN_BRANCHES:
        return
    assert pr_worktree_branch(number, head, base) == head


@given(st.integers(min_value=1), st.sampled_from(sorted(MAIN_BRANCHES)), st.text())
def test_trunk_head_never_becomes_the_branch_and_keeps_its_number(number, head, base):
    out = pr_worktree_branch(number, head, base)
    assert out not in MAIN_BRANCHES
    m = _SYNTH_PR_BRANCH_RE.match(out)
    assert out == f"pr-{number}" or (m is not None and int(m.group(1)) == number)
    assert _SLUG.match(out)


@given(
    st.integers(min_value=1),
    st.sampled_from(sorted(MAIN_BRANCHES)),
    _branchy,
    st.text(alphabet=string.ascii_letters + string.digits, min_size=1),
)
def test_trunk_head_names_the_last_segment_of_its_base(number, head, prefix, leaf):
    expected = f"pr-{number}-{slugify(leaf)}"
    assert pr_worktree_branch(number, head, f"{prefix}/{leaf}") == expected


@pytest.mark.covers("cache.strip-control~1")
@given(st.text())
def test_strip_control_removes_every_control_char_one_for_one(s):
    out = strip_control(s)
    assert not _CONTROL.search(out)
    assert len(out) == len(s)
    assert [a for a, b in zip(s, out, strict=False) if a != b] == _CONTROL.findall(s)


def _pr(number, branch, state, updated_at):
    return PR(
        number=number,
        title="",
        branch=branch,
        url="",
        author="",
        is_draft=False,
        review_decision="",
        mergeable="",
        ci="",
        unaddressed=0,
        total_from_others=0,
        state=state,
        updated_at=updated_at,
    )


_prs = st.lists(
    st.builds(
        _pr,
        number=st.integers(min_value=1, max_value=10_000),
        branch=st.sampled_from(["", "a", "b", "c"]),
        state=st.sampled_from(["OPEN", "MERGED", "CLOSED"]),
        updated_at=st.sampled_from(
            ["", "2026-01-01T00:00:00Z", "2026-06-01T00:00:00Z"]
        ),
    ),
    unique_by=lambda p: p.number,
)


@pytest.mark.covers("gh.pr-rank~1")
@given(_prs)
def test_one_pr_per_branch_keeps_the_top_ranked_pr_of_each_branch_in_order(prs):
    out = _one_pr_per_branch(prs)
    assert out == [p for p in prs if p in out]
    named = [p for p in out if p.branch]
    assert len({p.branch for p in named}) == len(named)
    assert {p.branch for p in named} == {p.branch for p in prs if p.branch}
    for p in named:
        rivals = [q for q in prs if q.branch == p.branch]
        pool = [q for q in rivals if q.state == "OPEN"] or rivals
        assert p in pool
        newest = max(q.updated_at for q in pool)
        assert p.updated_at == newest
        assert p.number == max(q.number for q in pool if q.updated_at == newest)
    assert [p for p in out if not p.branch] == [p for p in prs if not p.branch]
