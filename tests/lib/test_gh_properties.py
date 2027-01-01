"""Property tests for PR ranking parity and check-suite supersession."""

import pytest
from hypothesis import given
from hypothesis import strategies as st

import cockpit.lib.cache as cache_mod
from cockpit.lib.gh import PR, _current_check_suites, _pr_rank

_states = st.sampled_from(["OPEN", "open", "MERGED", "CLOSED"])
_stamps = st.one_of(
    st.just(""),
    st.datetimes().map(lambda d: d.strftime("%Y-%m-%dT%H:%M:%SZ")),
)


@st.composite
def _prs(draw) -> PR:
    return PR(
        number=draw(st.integers(min_value=1, max_value=10**6)),
        title="t",
        branch="b",
        url="u",
        author="a",
        is_draft=draw(st.booleans()),
        review_decision="REVIEW_REQUIRED",
        mergeable="MERGEABLE",
        ci="passed",
        unaddressed=0,
        total_from_others=0,
        state=draw(_states),
        updated_at=draw(_stamps),
    )


def _cmp(a: tuple, b: tuple) -> int:
    return int(a > b) - int(a < b)


@given(_prs(), _prs())
def test_live_and_cached_rank_order_any_two_prs_alike(a, b):
    """gh.py's `_pr_rank` is "the live-PR twin of `cache._pr_payload_rank`"."""
    pa = cache_mod.write_pr_cache("repo", a)
    pb = cache_mod.write_pr_cache("repo", b)
    assert _cmp(_pr_rank(a), _pr_rank(b)) == _cmp(
        cache_mod._pr_payload_rank(pa), cache_mod._pr_payload_rank(pb)
    )


@pytest.mark.covers("gh.pr-rank~1")
@given(_prs(), _prs())
def test_open_pr_outranks_a_closed_one_whatever_its_stamp_or_number(a, b):
    """OPEN (draft included) beats MERGED/CLOSED before `updated_at` and number."""
    if a.state.upper() == "OPEN" and b.state.upper() != "OPEN":
        assert _pr_rank(a) > _pr_rank(b)


# One suite: workflow id, event, run number, cancelled; workflow=None is another app.
@st.composite
def _suites(draw, n: int = 0) -> dict:
    workflow = draw(st.one_of(st.none(), st.integers(1, 2)))
    return {
        "id": n,
        "conclusion": draw(st.sampled_from([None, "SUCCESS", "FAILURE", "CANCELLED"])),
        "workflowRun": None
        if workflow is None
        else {
            "runNumber": draw(st.integers(1, 4)),
            "event": draw(st.sampled_from(["push", "pull_request"])),
            "workflow": {"databaseId": workflow},
        },
        # same check-run name everywhere: names must never supersede anything
        "checkRuns": {"nodes": [{"name": "lint", "status": "COMPLETED"}]},
    }


@st.composite
def _suite_lists(draw) -> list[dict]:
    size = draw(st.integers(0, 8))
    return [draw(_suites(n)) for n in range(size)]


def _key(s):
    wf = s["workflowRun"]
    return (wf["workflow"]["databaseId"], wf["event"])


def _ids(suites):
    return [s["id"] for s in suites]


@given(_suite_lists())
def test_result_is_an_order_preserving_subset(suites):
    kept = _ids(_current_check_suites(suites))
    assert kept == [i for i in _ids(suites) if i in kept]


@pytest.mark.covers("gh.ci-superseded-run~1")
@given(_suite_lists())
def test_a_suite_with_no_workflow_run_is_always_current(suites):
    kept = _ids(_current_check_suites(suites))
    assert all(s["id"] in kept for s in suites if s["workflowRun"] is None)


@pytest.mark.covers("gh.ci-superseded-run~1")
@given(_suite_lists())
def test_older_runs_are_replaced_by_the_newest_non_cancelled_one(suites):
    kept = set(_ids(_current_check_suites(suites)))
    live = [s for s in suites if s["workflowRun"] and s["conclusion"] != "CANCELLED"]
    for s in suites:
        if s["workflowRun"] is None:
            continue
        number = s["workflowRun"]["runNumber"]
        same = [t["workflowRun"]["runNumber"] for t in live if _key(t) == _key(s)]
        replaced = bool(same) and number < max(same)
        assert (s["id"] not in kept) == replaced


@pytest.mark.covers("gh.ci-superseded-run~1")
@given(_suite_lists(), _suites(n=99).map(lambda s: {**s, "conclusion": "CANCELLED"}))
def test_a_cancelled_run_never_replaces_anything(suites, cancelled):
    base = set(_ids(_current_check_suites(suites)))
    with_it = set(_ids(_current_check_suites([*suites, cancelled])))
    assert with_it - {99} == base


@pytest.mark.covers("gh.ci-superseded-run~1")
@given(_suite_lists(), st.randoms(use_true_random=False))
def test_verdict_ignores_suite_order(suites, rnd):
    shuffled = list(suites)
    rnd.shuffle(shuffled)
    assert set(_ids(_current_check_suites(suites))) == set(
        _ids(_current_check_suites(shuffled))
    )


@pytest.mark.covers("gh.ci-superseded-run~1")
@given(_suite_lists())
def test_workflows_and_events_do_not_supersede_each_other(suites):
    kept = set(_ids(_current_check_suites(suites)))
    for k in {_key(s) for s in suites if s["workflowRun"]}:
        group = [s for s in suites if s["workflowRun"] and _key(s) == k]
        assert {s["id"] for s in group} & kept == set(
            _ids(_current_check_suites(group))
        )


@pytest.mark.parametrize("workflow", [None, 1])
def test_equal_run_numbers_are_both_current(workflow):
    def wf():
        return (
            None
            if workflow is None
            else {"runNumber": 3, "event": "push", "workflow": {"databaseId": workflow}}
        )

    suites = [{"conclusion": "SUCCESS", "workflowRun": wf()} for _ in range(2)]
    assert _current_check_suites(suites) == suites
