from cockpit.lib.cmux import WorkspaceGroup, loose_row_moves, one_line

TRAILING = frozenset({"eyeglasses", "moon.zzz"})


def make_group(ref, anchor, members, icon):
    return WorkspaceGroup(
        ref=ref, name=ref, anchor=anchor, members=(anchor, *members), icon=icon
    )


def test_loose_row_moves_lifts_rows_and_stacks_above_the_first_fold():
    reviews = make_group("wg:r", "w:ra", ["w:r1"], "eyeglasses")
    snoozed = make_group("wg:z", "w:za", ["w:z1"], "moon.zzz")
    stack = make_group("wg:s", "w:sa", ["w:s1"], "square.stack")
    rows = ["w:top", "w:ra", "w:r1", "w:loose", "w:za", "w:z1", "w:sa", "w:s1"]
    assert loose_row_moves(rows, [reviews, snoozed, stack], TRAILING) == [
        ("workspace", "w:loose", "w:ra"),
        ("group", "wg:s", "wg:r"),
    ]


def test_loose_row_moves_is_empty_once_the_folds_trail():
    reviews = make_group("wg:r", "w:ra", ["w:r1"], "eyeglasses")
    assert loose_row_moves(["w:top", "w:ra", "w:r1"], [reviews], TRAILING) == []
    assert loose_row_moves(["w:top"], [], TRAILING) == []


def test_one_line_collapses_real_newlines():
    assert one_line("first\nsecond") == "first second"
    assert one_line("a\r\nb") == "a b"


def test_one_line_collapses_literal_backslash_escapes():
    assert one_line(r"fix the \n handling") == "fix the handling"
    assert one_line(r"a\rb") == "a b"
    assert one_line(r"a\tb") == "a b"


def test_one_line_leaves_a_plain_message_untouched():
    assert one_line("fix CI") == "fix CI"
    assert one_line("/compact") == "/compact"


def test_one_line_folds_runs_of_whitespace_and_strips():
    assert one_line("  a   b  ") == "a b"
    assert one_line("") == ""
