from cockpit.orchestrators.spawn_failures import SpawnFailures
from cockpit.orchestrators.ticket_inbox import active_ids


def test_active_ids_empty():
    assert active_ids([], []) == set()


def test_active_ids_delivered_casefolded_and_blank_skipped():
    assert active_ids([], ["ABC-1", "", None, "Owner/Repo#3"]) == {"abc-1", "owner/repo#3"}


def test_active_ids_branch_and_delivered_merge():
    got = active_ids(["feature/ENG-42-thing", "main"], ["eng-42", "TRELLO9"])
    assert got == {"eng-42", "trello9"}


def test_active_ids_accepts_iterators():
    assert active_ids(iter([]), iter(["X-1"])) == {"x-1"}


def test_spawn_failures_add_records_per_name_and_skips_blank():
    acc = SpawnFailures()
    assert acc.partial is False
    acc.add(["o/r", "", "cfg"], {1: ("T1", "b1"), 2: ("T2", "b2")}, {"b1"})
    assert acc.open_prs == {"o/r": {1: "T1", 2: "T2"}, "cfg": {1: "T1", 2: "T2"}}
    assert acc.pr_branch == {"o/r": {1: "b1", 2: "b2"}, "cfg": {1: "b1", 2: "b2"}}
    assert acc.branches == {"o/r": {"b1"}, "cfg": {"b1"}}


def test_spawn_failures_add_twice_replaces():
    acc = SpawnFailures()
    acc.add(["o/r"], {1: ("T1", "b1")}, {"b1"})
    acc.add(["o/r"], {}, set())
    assert acc.open_prs == {"o/r": {}}
    assert acc.branches == {"o/r": set()}
