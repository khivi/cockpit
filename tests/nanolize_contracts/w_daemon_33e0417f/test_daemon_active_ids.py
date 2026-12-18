from typing import cast

from cockpit.orchestrators.ticket_inbox import active_ids


def test_branch_and_delivered_ids_are_casefolded_and_merged():
    got = active_ids(
        ["feat/ABC-12-thing", "main"], cast("list[str]", ["Foo/Bar#3", None, ""])
    )
    assert got == {"abc-12", "foo/bar#3"}


def test_empty_inputs_give_empty_set():
    assert active_ids([], []) == set()


def test_accepts_iterators_and_dedups():
    got = active_ids(iter(["abc-5-x", "ABC-5-y"]), iter(["abc-5"]))
    assert got == {"abc-5"}


def test_branch_without_ticket_contributes_nothing():
    assert active_ids(["main", "develop"], []) == set()
