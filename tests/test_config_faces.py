"""The config surface has three faces and they drift silently — this pins the
one nothing else covers.

`lib/config.py` is the authoritative reader; `config.example.json` and
`docs/config.md` are mirrors. The example is already held honest by
`test_preflight.py::test_config_example_passes_validation`, which runs it
through the real validators. `docs/config.md` had no test at all, so a field
added to a provider's `CONFIG_FIELDS` shipped documented or not depending on
whether the author remembered — and an undocumented field is worse than a
missing one, since the operator's only reference says it doesn't exist.

It also runs the other way: a key the doc or the example names must be read
somewhere in the package, so a removed reader can't leave its row behind.

The assertion is deliberately weak: a field must *appear* as a table row, not
that its prose is right. Prose can't be checked and pretending otherwise would
make this a test people edit to pass.
"""

from __future__ import annotations

import ast
import json
import re
from pathlib import Path

import pytest

from cockpit.lib.tickets import _COMMON_CONFIG_FIELDS, _PROVIDER_CONFIG_FIELDS

CONFIG_DOC = Path(__file__).resolve().parent.parent / "docs" / "config.md"

# A field deliberately left out of the operator doc. Empty, and a new entry here
# needs a reason in this comment — it is not a place to park a field someone
# didn't get round to documenting.
UNDOCUMENTED_BY_DESIGN: frozenset[str] = frozenset()


def _documented_fields() -> set[str]:
    """The field names `docs/config.md` carries as table rows (`| \\`name\\` | …`)."""
    return set(re.findall(r"^\| `([\w.]+)`", CONFIG_DOC.read_text(), re.MULTILINE))


def _declared_fields() -> dict[str, str]:
    """`{field name: the provider declaring it}` across every ticket provider."""
    out = {name: "(common)" for name, _kind in _COMMON_CONFIG_FIELDS}
    for provider, fields in _PROVIDER_CONFIG_FIELDS.items():
        for name, _kind in fields:
            out.setdefault(name, provider)
    return out


def test_every_declared_ticket_field_is_documented():
    declared = _declared_fields()
    missing = sorted(
        f"{name} ({provider})"
        for name, provider in declared.items()
        if name not in _documented_fields() and name not in UNDOCUMENTED_BY_DESIGN
    )
    assert not missing, (
        f"declared in CONFIG_FIELDS but absent from docs/config.md: {missing}. "
        "A config change updates all three faces in the same PR — the reader, "
        "config.example.json, and the operator doc."
    )


CONFIG_PY = Path(__file__).resolve().parent.parent / "cockpit" / "lib" / "config.py"

# String keys `config.py` touches that are not cockpit config: `cockpit setup`
# edits Claude Code's own settings.json through the same module.
NOT_COCKPIT_CONFIG: frozenset[str] = frozenset(
    {"statusLine", "hooks", "command", "env"}
)


def _keys_read_by(source: str) -> dict[str, int]:
    """`{key: first line}` for every literal `x.get("key")` and `x["key"]` in
    `source`, plus the key argument of a `*_field(...)` resolver, minus
    environment-variable lookups."""
    out: dict[str, int] = {}
    for node in ast.walk(ast.parse(source)):
        keys: list[ast.expr] = []
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "get"
            and node.args
            and "environ" not in ast.unparse(node.func.value)
        ):
            keys = [node.args[0]]
        elif isinstance(node, ast.Subscript) and "environ" not in ast.unparse(
            node.value
        ):
            keys = [node.slice]
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id.endswith("_field")
            and node.args
        ):
            # `_skills_field(cfg, repo, "plan")`: the key is the last argument.
            keys = [node.args[-1]]
        for key in keys:
            if isinstance(key, ast.Constant) and isinstance(key.value, str):
                out.setdefault(key.value, key.lineno)
    return out


def test_every_key_config_py_reads_is_documented():
    documented = _documented_fields()
    missing = sorted(
        f"{key} (config.py:{line})"
        for key, line in _keys_read_by(CONFIG_PY.read_text()).items()
        if key not in documented
        and key not in NOT_COCKPIT_CONFIG
        and key not in UNDOCUMENTED_BY_DESIGN
    )
    assert not missing, (
        f"read by lib/config.py but absent from docs/config.md: {missing}. "
        "A config change updates all three faces in the same PR — the reader, "
        "config.example.json, and the operator doc."
    )


def test_the_reader_scan_would_catch_an_undocumented_key():
    keys = _keys_read_by(
        'cfg.get("a_key_nobody_documented")\nos.environ.get("HOME")\n'
        'repo["sub"]\n_skills_field(cfg, repo, "plan")\n'
    )
    assert set(keys) == {"a_key_nobody_documented", "sub", "plan"}


PACKAGE = CONFIG_PY.parent.parent
CONFIG_EXAMPLE = PACKAGE / "config.example.json"


def _keys_read_anywhere() -> set[str]:
    """Every key the package reads or a provider declares. Package-wide, not
    `config.py` alone: many per-repo keys are read where they are used."""
    out = set(_declared_fields())
    for path in PACKAGE.rglob("*.py"):
        out |= set(_keys_read_by(path.read_text()))
    return out


def _example_keys(node: object, parent: str = "") -> set[str]:
    """Every object key in the example, minus the children of `orgs`, which are
    org names rather than fields."""
    out: set[str] = set()
    if isinstance(node, dict):
        for key, val in node.items():
            if parent != "orgs":
                out.add(key)
            out |= _example_keys(val, key)
    elif isinstance(node, list):
        for item in node:
            out |= _example_keys(item, parent)
    return out


def _unread(names: set[str], readers: set[str]) -> list[str]:
    return sorted(names - readers)


def test_every_documented_key_is_read():
    stale = _unread(_documented_fields(), _keys_read_anywhere())
    assert not stale, (
        f"documented in docs/config.md but read nowhere in cockpit/: {stale}. "
        "Drop the row, or the reader went missing."
    )


def test_every_example_key_is_read():
    example = json.loads(CONFIG_EXAMPLE.read_text())
    stale = _unread(_example_keys(example), _keys_read_anywhere())
    assert not stale, (
        f"set in config.example.json but read nowhere in cockpit/: {stale}. "
        "Drop the key, or the reader went missing."
    )


def test_the_reverse_scan_would_catch_a_stale_key():
    readers = _keys_read_anywhere()
    example = {"orgs": {"an-org-name": {}}, "a_key_nothing_reads": 1}
    assert _unread(_example_keys(example), readers) == ["a_key_nothing_reads"]


def test_the_guard_would_catch_an_undocumented_field(monkeypatch):
    """Guard the guard: the regex has to actually miss a field that isn't there,
    or this passes forever on a doc it never really read."""
    monkeypatch.setitem(
        _PROVIDER_CONFIG_FIELDS, "trello", (("a_field_nobody_documented", "str"),)
    )
    with pytest.raises(AssertionError, match="a_field_nobody_documented"):
        test_every_declared_ticket_field_is_documented()


def test_the_doc_table_is_actually_being_parsed():
    """The other half of guarding the guard — a regex that matched nothing would
    make the test above vacuously true in the other direction."""
    documented = _documented_fields()
    assert len(documented) > 40
    # Spot-check one field per provider, so a table reformat that breaks the
    # regex fails here rather than silently disarming the real assertion.
    assert {"board", "label", "keys", "site_url", "inbox_states"} <= documented
