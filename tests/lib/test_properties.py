import re
import string
import tempfile
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

import pytest
from hypothesis import example, given, settings
from hypothesis import strategies as st

import cockpit.lib.cache as cache_mod
from cockpit.lib.cache import strip_control
from cockpit.lib.constants import MAIN_BRANCHES
from cockpit.lib.gh import (
    _SYNTH_PR_BRANCH_RE,
    PR,
    _one_pr_per_branch,
    pr_worktree_branch,
)
from cockpit.lib.git import Worktree, slugify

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


@pytest.mark.covers("cache.strip-control~2")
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


# ── flat cells: no worktree ever reads another's ─────────────────────────────

_REPOS = ("orgA/api", "orgB/api", "orgA/web")
# `-` beside `/` is the separator class a naive slug collapses: `a-b` vs `a/b`.
# `A-b` beside `a-b` is a case collision on APFS; the 120-char segment drives a
# percent-encoded name past the 255-byte filename cap.
_segments = st.lists(
    st.sampled_from(["a", "b", "a-b", "A-b", "x" * 120]), min_size=1, max_size=3
)
_worktrees = st.lists(
    st.tuples(
        st.sampled_from(_REPOS),
        st.sampled_from(["fix", "khivi/fix", "main"]),
        _segments,
    ),
    min_size=1,
    max_size=6,
    unique_by=(lambda w: (w[0], w[1]), lambda w: tuple(w[2])),
)


@contextmanager
def _isolated_cache():
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        (root / "json").mkdir()
        (root / "flat").mkdir(mode=0o700)
        with (
            patch.object(cache_mod, "CACHE_DIR", root / "json"),
            patch.object(cache_mod, "FLAT_CACHE_DIR", root / "flat"),
        ):
            yield root


def _layout(root: Path, draws) -> list[tuple[str, str, Path, int]]:
    """(repo, branch, worktree path, PR number) per draw; numbers are unique
    fleet-wide, so a cell read from the wrong worktree can never match."""
    return [
        (repo, branch, root.joinpath("wt", *segs), i + 1)
        for i, (repo, branch, segs) in enumerate(draws)
    ]


def _assert_cell_names_fit(layout) -> None:
    for _, _, wt, _ in layout:
        name = cache_mod.cwd_cache("pr-comments-total", wt).name
        assert len(name.encode()) <= 255, name


def _cell(stem: str, wt: Path) -> str:
    return cache_mod.read_text(cache_mod.cwd_cache(stem, wt))


@pytest.mark.covers("cache.cwd-key-unique~1")
@settings(deadline=None, max_examples=50)
@given(_worktrees)
@example([("orgA/api", "fix", ["a-b"]), ("orgB/api", "fix", ["a", "b"])])
@example([("orgA/api", "fix", ["a-b"]), ("orgB/api", "fix", ["A-b"])])
@example([("orgA/api", "fix", ["x" * 120, "x" * 120, "x" * 120])])
def test_republished_snapshots_reach_only_their_own_worktree(draws):
    with _isolated_cache() as root:
        layout = _layout(root, draws)
        _assert_cell_names_fit(layout)
        for repo, branch, wt, n in layout:
            pr = PR(
                number=n,
                title=f"t{n}",
                branch=branch,
                url="",
                author="",
                is_draft=False,
                review_decision="",
                mergeable="",
                ci="",
                unaddressed=0,
                total_from_others=0,
                state="OPEN",
            )
            cache_mod.write_pr_cache(repo, pr, Worktree(path=wt, branch=branch))
        cache_mod.republish_pr_caches_from_disk(
            {str(wt): branch for _, branch, wt, _ in layout}
        )
        for _, branch, wt, n in layout:
            assert (_cell("pr-num", wt), _cell("pr-title", wt)) == (str(n), f"t{n}")
            served = cache_mod.find_pr_payload_for_cwd(wt, branch)
            assert served is not None and served["number"] == n


@pytest.mark.covers("cache.cwd-key-unique~1")
@settings(deadline=None, max_examples=50)
@given(_worktrees)
@example([("orgA/api", "fix", ["a-b"]), ("orgB/api", "fix", ["a", "b"])])
@example([("orgA/api", "fix", ["a-b"]), ("orgB/api", "fix", ["A-b"])])
@example([("orgA/api", "fix", ["x" * 120, "x" * 120, "x" * 120])])
def test_direct_cell_writes_reach_only_their_own_worktree(draws):
    with _isolated_cache() as root:
        layout = _layout(root, draws)
        _assert_cell_names_fit(layout)
        for _, _, wt, n in layout:
            cache_mod.write_worktree_pr_cache(
                wt,
                state="OPEN",
                is_draft=False,
                review_decision="",
                number=n,
                title=f"t{n}",
            )
            cache_mod.write_base_distance(wt, n)
        for _, _, wt, n in layout:
            got = tuple(_cell(s, wt) for s in ("pr-num", "pr-title", "base-distance"))
            assert got == (str(n), f"t{n}", str(n))


_ENVS = ["K_A", "K_B"]
_PROJECTS = ["Pay", "pay", "Web", None]
_LABELS = ["infra", "INFRA", "ui"]


@st.composite
def _linear_case(draw):
    n = draw(st.integers(min_value=2, max_value=5))
    repos = []
    for i in range(n):
        t: dict = {"keys": ["PE"], "token_env": draw(st.sampled_from(_ENVS))}
        project = draw(st.sampled_from(_PROJECTS))
        if project is not None:
            t["project"] = project
        repos.append({"name": f"r{i}", "tickets": t})
    env = {e: e.lower() for e in _ENVS if draw(st.booleans())}
    answers = {e.lower(): draw(st.sampled_from(_PROJECTS)) for e in _ENVS}
    return repos, env, answers


@st.composite
def _trello_case(draw):
    n = draw(st.integers(min_value=2, max_value=5))
    repos = []
    for i in range(n):
        t: dict = {"key_env": draw(st.sampled_from(_ENVS)), "token_env": "TOK"}
        boards = draw(st.lists(st.sampled_from(["Eng", "eng", "Ops"]), max_size=2))
        if boards:
            t["board"] = boards
        labels = draw(st.lists(st.sampled_from(_LABELS), max_size=2))
        if labels:
            t["label"] = labels
        repos.append({"name": f"r{i}", "tickets": t})
    env = {e: e.lower() for e in _ENVS if draw(st.booleans())}
    env["TOK"] = "tok"
    boards_by_key = {
        e.lower(): draw(st.sampled_from(["Eng", "Ops", None])) for e in _ENVS
    }
    labels = draw(st.one_of(st.none(), st.lists(st.sampled_from(_LABELS), max_size=2)))
    return repos, env, boards_by_key, labels


def _names(repos):
    return [r["name"] for r in repos]


def _cf(v):
    return {x.casefold() for x in ([v] if isinstance(v, str) else v or [])}


@pytest.mark.covers("ticket-routing.never-zero~1")
@pytest.mark.covers("ticket-routing.credential-groups~1")
@given(_linear_case())
def test_linear_narrow_returns_a_nonempty_ordered_subset_asked_with_its_own_key(case):
    from unittest.mock import patch

    from cockpit.lib import tickets

    repos, env, answers = case
    cfg = {"tickets": {"provider": "linear"}, "repos": repos}
    with (
        patch.dict("os.environ", env, clear=True),
        patch(
            "cockpit.lib.tickets.fetch_ticket_project",
            side_effect=lambda _ref, api_key: answers[api_key],
        ),
    ):
        out = tickets._narrow_candidates("PE-1", repos, cfg)
    assert out
    assert _names(out) == [n for n in _names(repos) if n in _names(out)]
    if out != repos:
        for r in out:
            key = env[r["tickets"]["token_env"]]
            assert _cf(r["tickets"].get("project")) == _cf(answers[key])


@pytest.mark.covers("ticket-routing.never-zero~1")
@pytest.mark.covers("ticket-routing.trello-label~1")
@given(_trello_case())
def test_trello_narrow_returns_a_nonempty_ordered_subset_on_the_cards_board(case):
    from unittest.mock import patch

    from cockpit.lib import tickets

    repos, env, boards_by_key, labels = case
    cfg = {"tickets": {"provider": "trello"}, "repos": repos}
    with (
        patch.dict("os.environ", env, clear=True),
        patch(
            "cockpit.lib.tickets.fetch_card_board",
            side_effect=lambda _s, key, token: boards_by_key[key],
        ),
        patch("cockpit.lib.tickets.fetch_card_labels", return_value=labels),
    ):
        out = tickets._narrow_candidates("https://trello.com/c/aB3dZ9", repos, cfg)
    assert out
    assert _names(out) == [n for n in _names(repos) if n in _names(out)]
    if out != repos:
        for r in out:
            board = boards_by_key[env[r["tickets"]["key_env"]]]
            assert board is not None
            assert board.casefold() in _cf(r["tickets"].get("board"))
        carried = _cf(labels)
        claims = [bool(_cf(r["tickets"].get("label")) & carried) for r in out]
        assert all(claims) or not any(claims)
        group = out[0]["tickets"]["key_env"]
        board = boards_by_key[env[group]]
        peers = [
            r
            for r in repos
            if r["tickets"]["key_env"] == group
            and board.casefold() in _cf(r["tickets"].get("board"))
        ]
        if any(_cf(r["tickets"].get("label")) & carried for r in peers):
            # A claimed label beats the unlabelled default.
            assert all(claims)
        if labels is not None and not any(claims):
            # No carried label claimed: the unlabelled repos are the board's default.
            labelled = [bool(r["tickets"].get("label")) for r in out]
            assert all(labelled) or not any(labelled)
