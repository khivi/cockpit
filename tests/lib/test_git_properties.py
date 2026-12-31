"""Hypothesis properties for `cockpit.lib.git` pure helpers."""

import re
import string

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from cockpit.lib.git import branch_label

_SLUG = re.compile(r"^(?:[a-z0-9]+(?:-[a-z0-9]+)*)?$")
_ASCII_ALNUM = re.compile(r"[A-Za-z0-9]")
# Branch-shaped text reaches the 30-char cap and the ticket strip; bare text covers unicode.
_branchy = st.one_of(
    st.text(),
    st.text(alphabet=string.ascii_letters + string.digits + "-_/ ."),
    st.builds(
        lambda t, d: f"{t}-{d}",
        st.from_regex(r"[a-z]{1,4}-[0-9]{1,5}|[0-9]{1,5}", fullmatch=True),
        st.text(alphabet=string.ascii_lowercase + "-", min_size=1),
    ),
)
_prefix = st.sampled_from(["", "khivi/", "main/"])


@pytest.mark.covers("git.label.clean-slug~1")
@given(_branchy, _prefix)
@example("a" * 29 + "-b", "")  # the 30-char cap lands on a separator
def test_branch_label_is_a_clean_bounded_slug(branch, prefix):
    out = branch_label(prefix + branch, prefix)
    assert _SLUG.match(out), out
    assert len(out) <= 30
    if _ASCII_ALNUM.search(branch):
        assert out
