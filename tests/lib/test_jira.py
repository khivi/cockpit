"""Tests for cockpit/lib/jira.py — footer parsing and the REST surfaces
(`fetch_issue_statuses`, `fetch_myself`, `fetch_issue_meta`, `transition_issue`).

The Jira issue *body* is fetched by Claude via the Atlassian MCP from the spawned
workspace; see `test_spawn.py` for the spawn-side dispatch. The daemon's direct
Jira calls are exercised below with a mocked `urlopen` (the Linear leaf test's
pattern) — degrade-never-raise on every failure path, and Basic-auth header
correctness.
"""

from __future__ import annotations

import base64
import json
import urllib.error
from io import BytesIO
from unittest.mock import patch

from cockpit.lib.jira import (
    CONFIG_FIELDS,
    JIRA_ISSUE_URL_RE,
    _my_open_jql,
    fetch_issue_meta,
    fetch_issue_statuses,
    fetch_issue_summaries,
    fetch_my_open,
    fetch_myself,
    parse_jira_footer_links,
    parse_jira_footers,
    transition_issue,
    verify_project_keys,
)

# ────────────────────────────────────────────────────────────────────────────
# config schema
# ────────────────────────────────────────────────────────────────────────────


def test_jira_issue_url_re_captures_key_from_both_link_shapes():
    for url in (
        "https://acme.atlassian.net/browse/PROJ-123",
        "https://acme.atlassian.net/jira/software/c/projects/PROJ/issues/PROJ-123",
        "https://acme.atlassian.net/jira/core/projects/PROJ/issues/PROJ-123",
    ):
        m = JIRA_ISSUE_URL_RE.match(url)
        assert m and m.group(1) == "PROJ-123", url


def test_jira_issue_url_re_is_host_agnostic_for_self_hosted():
    # Server/Data Center installs live on arbitrary hosts and paths — the
    # `/browse/<KEY-N>` shape is the identifying part, not the domain.
    m = JIRA_ISSUE_URL_RE.match("https://jira.internal.example/browse/OPS-7")
    assert m and m.group(1) == "OPS-7"


def test_jira_issue_url_re_ignores_keyless_paths():
    assert not JIRA_ISSUE_URL_RE.match("https://acme.atlassian.net/browse/")
    assert not JIRA_ISSUE_URL_RE.match(
        "https://acme.atlassian.net/jira/software/projects/PROJ/boards/1"
    )


def test_config_fields_declare_keys_for_routing():
    # A Jira *project key* is the identifier prefix — the analogue of a Linear
    # team, not of a Linear project — so Jira declares the same `keys` field
    # Linear does, and gets `PROJ-123` → repo routing from it.
    assert ("keys", "str_list") in CONFIG_FIELDS


def test_config_fields_have_no_project_field():
    # `project` is Linear's *tiebreaker below the team*. Jira has no container
    # below its key, so adding one would be meaningless config surface.
    assert "project" not in dict(CONFIG_FIELDS)


# ────────────────────────────────────────────────────────────────────────────
# footer parsing — the strict delivery signal
# ────────────────────────────────────────────────────────────────────────────


def test_parse_footers_uppercases_and_dedups():
    body = (
        "Some description.\n"
        "Jira: [proj-1](https://x/browse/PROJ-1)\n"
        "Jira: [ENG-9](https://x/browse/ENG-9)\n"
        "Jira: [R2D2-7](https://x/browse/R2D2-7)\n"  # digit after first letter
        "Jira: [PROJ-1](https://x/browse/PROJ-1-again)\n"
    )
    assert parse_jira_footers(body) == ["PROJ-1", "ENG-9", "R2D2-7"]


def test_parse_footers_requires_line_anchored_footer():
    # A bare mention in prose is NOT a delivery footer.
    assert parse_jira_footers("see PROJ-123 for context") == []
    assert parse_jira_footers("text before Jira: [PROJ-1](u)") == []


def test_parse_footers_empty():
    assert parse_jira_footers("") == []
    assert parse_jira_footers("no footer here") == []


def test_parse_footer_links_normalizes_id_keeps_url():
    body = "jira: [proj-4](https://acme.atlassian.net/browse/PROJ-4)"
    assert parse_jira_footer_links(body) == [
        ("PROJ-4", "https://acme.atlassian.net/browse/PROJ-4")
    ]


def test_parse_footer_links_empty_without_link():
    assert parse_jira_footer_links("Jira: PROJ-1 no link") == []
    assert parse_jira_footer_links("") == []


# ────────────────────────────────────────────────────────────────────────────
# REST surfaces — mocked urlopen
# ────────────────────────────────────────────────────────────────────────────

SITE = "https://acme.atlassian.net"
EMAIL = "me@acme.com"
TOKEN = "tok_xxx"


class _FakeResp:
    """Minimal context-manager stand-in for urlopen's return."""

    def __init__(self, payload: dict | None, *, raw: bytes | None = None):
        self._body = raw if raw is not None else json.dumps(payload or {}).encode()

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self):
        return self._body


def _expected_basic() -> str:
    return "Basic " + base64.b64encode(f"{EMAIL}:{TOKEN}".encode()).decode()


def test_fetch_issue_statuses_happy_path_and_basic_auth():
    captured: dict = {}

    def fake_urlopen(req, timeout=None):
        captured["auth"] = req.headers.get("Authorization")
        captured["url"] = req.full_url
        return _FakeResp({"fields": {"status": {"name": "Dev Done"}}})

    with patch("cockpit.lib.jira.urllib.request.urlopen", side_effect=fake_urlopen):
        out = fetch_issue_statuses(["PROJ-1"], site_url=SITE, email=EMAIL, token=TOKEN)
    assert out == {"PROJ-1": "Dev Done"}
    assert captured["auth"] == _expected_basic()  # base64(email:token), no Bearer
    assert captured["url"] == f"{SITE}/rest/api/3/issue/PROJ-1?fields=status"


def test_fetch_issue_summaries_happy_path():
    captured: dict = {}

    def fake_urlopen(req, timeout=None):
        captured["url"] = req.full_url
        return _FakeResp({"fields": {"summary": "Fix the login flow"}})

    with patch("cockpit.lib.jira.urllib.request.urlopen", side_effect=fake_urlopen):
        out = fetch_issue_summaries(["PROJ-1"], site_url=SITE, email=EMAIL, token=TOKEN)
    assert out == {"PROJ-1": "Fix the login flow"}
    assert captured["url"] == f"{SITE}/rest/api/3/issue/PROJ-1?fields=summary"


def test_fetch_issue_summaries_no_creds_all_none_no_network():
    with patch("cockpit.lib.jira.urllib.request.urlopen") as urlopen:
        out = fetch_issue_summaries(["PROJ-1"], site_url="", email="", token=None)
    assert out == {"PROJ-1": None}
    urlopen.assert_not_called()


def test_fetch_issue_statuses_trailing_slash_site_no_double_slash():
    captured: dict = {}

    def fake_urlopen(req, timeout=None):
        captured["url"] = req.full_url
        return _FakeResp({"fields": {"status": {"name": "Done"}}})

    with patch("cockpit.lib.jira.urllib.request.urlopen", side_effect=fake_urlopen):
        fetch_issue_statuses(["X-1"], site_url=SITE + "/", email=EMAIL, token=TOKEN)
    assert "//rest" not in captured["url"]
    assert captured["url"].startswith(f"{SITE}/rest/api/3/issue/X-1")


def test_fetch_issue_statuses_no_creds_skips_network():
    # No token (env-less) → all None, no call.
    with (
        patch("cockpit.lib.jira.urllib.request.urlopen") as urlopen,
        patch.dict("os.environ", {}, clear=True),
    ):
        out = fetch_issue_statuses(["PROJ-1"], site_url=SITE, email=EMAIL)
    assert out == {"PROJ-1": None}
    urlopen.assert_not_called()


def test_fetch_issue_statuses_no_site_skips_network():
    with patch("cockpit.lib.jira.urllib.request.urlopen") as urlopen:
        out = fetch_issue_statuses(["PROJ-1"], site_url="", email=EMAIL, token=TOKEN)
    assert out == {"PROJ-1": None}
    urlopen.assert_not_called()


def test_fetch_issue_statuses_failure_isolated_per_key():
    def fake_urlopen(req, timeout=None):
        if "BAD-9" in req.full_url:
            raise TimeoutError()
        return _FakeResp({"fields": {"status": {"name": "Done"}}})

    with patch("cockpit.lib.jira.urllib.request.urlopen", side_effect=fake_urlopen):
        out = fetch_issue_statuses(
            ["OK-1", "BAD-9"], site_url=SITE, email=EMAIL, token=TOKEN
        )
    assert out == {"OK-1": "Done", "BAD-9": None}


def test_fetch_issue_statuses_malformed_json_is_none():
    # A 200 with an unparsable body must degrade like any other failure, not
    # raise json.JSONDecodeError out of `_request`.
    with patch(
        "cockpit.lib.jira.urllib.request.urlopen",
        return_value=_FakeResp(None, raw=b"not json {"),
    ):
        out = fetch_issue_statuses(["PROJ-1"], site_url=SITE, email=EMAIL, token=TOKEN)
    assert out == {"PROJ-1": None}


def test_fetch_issue_statuses_http_error_is_none():
    err = urllib.error.HTTPError("u", 401, "unauthorized", {}, BytesIO(b""))  # type: ignore[arg-type]
    with patch("cockpit.lib.jira.urllib.request.urlopen", side_effect=err):
        out = fetch_issue_statuses(["P-1"], site_url=SITE, email=EMAIL, token=TOKEN)
    assert out == {"P-1": None}


def test_fetch_myself_returns_account_id():
    with patch(
        "cockpit.lib.jira.urllib.request.urlopen",
        return_value=_FakeResp({"accountId": "acc-123"}),
    ):
        assert fetch_myself(site_url=SITE, email=EMAIL, token=TOKEN) == "acc-123"


def test_fetch_myself_no_creds_is_none():
    with (
        patch("cockpit.lib.jira.urllib.request.urlopen") as urlopen,
        patch.dict("os.environ", {}, clear=True),
    ):
        assert fetch_myself(site_url=SITE, email=EMAIL) is None
    urlopen.assert_not_called()


def test_fetch_issue_meta_status_and_assignee():
    payload = {
        "fields": {
            "status": {"name": "Dev Done"},
            "assignee": {"accountId": "acc-7"},
        }
    }
    with patch(
        "cockpit.lib.jira.urllib.request.urlopen", return_value=_FakeResp(payload)
    ):
        meta = fetch_issue_meta("PROJ-1", site_url=SITE, email=EMAIL, token=TOKEN)
    assert meta == {"status": "Dev Done", "assignee_id": "acc-7"}


def test_fetch_issue_meta_unassigned_is_none_assignee():
    payload = {"fields": {"status": {"name": "Todo"}, "assignee": None}}
    with patch(
        "cockpit.lib.jira.urllib.request.urlopen", return_value=_FakeResp(payload)
    ):
        meta = fetch_issue_meta("PROJ-1", site_url=SITE, email=EMAIL, token=TOKEN)
    assert meta == {"status": "Todo", "assignee_id": None}


def test_transition_issue_finds_matching_transition_and_posts():
    calls: list[tuple[str, str]] = []

    def fake_urlopen(req, timeout=None):
        calls.append((req.method, req.full_url))
        if req.method == "GET":
            return _FakeResp(
                {
                    "transitions": [
                        {"id": "11", "to": {"name": "In Progress"}},
                        {"id": "31", "to": {"name": "Done"}},
                    ]
                }
            )
        # POST transition → 204 no content
        body = json.loads(req.data.decode())
        assert body == {"transition": {"id": "31"}}
        return _FakeResp(None, raw=b"")

    with patch("cockpit.lib.jira.urllib.request.urlopen", side_effect=fake_urlopen):
        ok = transition_issue("PROJ-1", "done", site_url=SITE, email=EMAIL, token=TOKEN)
    assert ok is True
    assert calls[0][0] == "GET" and calls[1][0] == "POST"


def test_transition_issue_no_matching_target_is_false():
    with patch(
        "cockpit.lib.jira.urllib.request.urlopen",
        return_value=_FakeResp({"transitions": [{"id": "11", "to": {"name": "Todo"}}]}),
    ):
        assert (
            transition_issue("P-1", "Done", site_url=SITE, email=EMAIL, token=TOKEN)
            is False
        )


def test_transition_issue_get_failure_is_false():
    with patch("cockpit.lib.jira.urllib.request.urlopen", side_effect=TimeoutError()):
        assert (
            transition_issue("P-1", "Done", site_url=SITE, email=EMAIL, token=TOKEN)
            is False
        )


def test_transition_issue_no_creds_is_false():
    with (
        patch("cockpit.lib.jira.urllib.request.urlopen") as urlopen,
        patch.dict("os.environ", {}, clear=True),
    ):
        assert transition_issue("P-1", "Done", site_url=SITE, email=EMAIL) is False
    urlopen.assert_not_called()


# ────────────────────────────────────────────────────────────────────────────
# fetch_my_open — the ticket inbox's one JQL search per Jira site
# ────────────────────────────────────────────────────────────────────────────


def _field(tickets: list[dict] | None, key: str = "id") -> list[str]:
    """`key` off each ticket, asserting the fetch was answered — `None` is the
    "couldn't ask" case and never what these cases exercise."""
    assert tickets is not None
    return [t[key] for t in tickets]


def _issue(key: str, **over) -> dict:
    issue = {
        "key": key,
        "fields": {
            "summary": f"Work on {key}",
            "status": {"name": "In Progress"},
            "updated": "2026-09-09T10:00:00.000+0000",
        },
    }
    issue.update(over)
    return issue


def test_fetch_my_open_normalizes_every_field():
    with patch(
        "cockpit.lib.jira.urllib.request.urlopen",
        return_value=_FakeResp({"issues": [_issue("PROJ-7")]}),
    ):
        out = fetch_my_open(["PROJ"], site_url=SITE, email=EMAIL, token=TOKEN)

    assert out == [
        {
            "id": "PROJ-7",
            "team": "PROJ",
            "title": "Work on PROJ-7",
            "state": "In Progress",
            "url": f"{SITE}/browse/PROJ-7",
            "updated_at": "2026-09-09T10:00:00.000+0000",
        }
    ]


def test_fetch_my_open_is_one_search_for_many_projects():
    captured: dict = {}

    def fake_urlopen(req, timeout=None):
        captured.setdefault("urls", []).append(req.full_url)
        return _FakeResp({"issues": [_issue("PROJ-1"), _issue("OTHER-2")]})

    with patch("cockpit.lib.jira.urllib.request.urlopen", side_effect=fake_urlopen):
        out = fetch_my_open(["proj", "other"], site_url=SITE, email=EMAIL, token=TOKEN)

    assert len(captured["urls"]) == 1
    assert _field(out) == ["PROJ-1", "OTHER-2"]
    assert _field(out, "team") == ["PROJ", "OTHER"]


def test_fetch_my_open_jql_filters_on_status_category():
    """Statuses get renamed per project; the three categories do not."""
    jql = _my_open_jql(["PROJ", "other"])
    assert "assignee = currentUser()" in jql
    assert "statusCategory != Done" in jql
    assert "project in (OTHER, PROJ)" in jql
    assert jql.endswith("ORDER BY updated DESC")


def test_fetch_my_open_without_keys_drops_the_project_clause():
    """`project in ()` is a JQL syntax error, not a match-everything."""
    jql = _my_open_jql([])
    assert "project in" not in jql
    assert _my_open_jql(None) == jql


def test_fetch_my_open_skips_an_issue_with_no_key():
    with patch(
        "cockpit.lib.jira.urllib.request.urlopen",
        return_value=_FakeResp({"issues": [_issue("PROJ-1"), {"fields": {}}]}),
    ):
        out = fetch_my_open(["PROJ"], site_url=SITE, email=EMAIL, token=TOKEN)
    assert _field(out) == ["PROJ-1"]


def test_fetch_my_open_failure_is_none_not_empty():
    with patch("cockpit.lib.jira.urllib.request.urlopen", side_effect=TimeoutError()):
        assert fetch_my_open(["PROJ"], site_url=SITE, email=EMAIL, token=TOKEN) is None


def test_fetch_my_open_answered_with_nothing_is_empty_not_none():
    with patch(
        "cockpit.lib.jira.urllib.request.urlopen",
        return_value=_FakeResp({"issues": []}),
    ):
        assert fetch_my_open(["PROJ"], site_url=SITE, email=EMAIL, token=TOKEN) == []


def test_fetch_my_open_unset_creds_is_empty_and_skips_network():
    with (
        patch.dict("os.environ", {}, clear=True),
        patch("cockpit.lib.jira.urllib.request.urlopen") as urlopen,
    ):
        assert fetch_my_open(["PROJ"], site_url=SITE, email=EMAIL) == []
        assert fetch_my_open(["PROJ"], site_url="", email=EMAIL, token=TOKEN) == []
        assert fetch_my_open(["PROJ"], site_url=SITE, email="", token=TOKEN) == []
    urlopen.assert_not_called()


def test_my_open_jql_only_states_drops_the_status_category_clause():
    """`tickets.inbox_states` is the whole filter — an explicitly listed status
    is wanted even in the Done category, which `statusCategory != Done` would
    exclude before the client-side name match ever saw it."""
    jql = _my_open_jql(["PROJ"], only_states=True)
    assert "statusCategory" not in jql
    assert "assignee = currentUser()" in jql
    assert "project in (PROJ)" in jql


def test_fetch_my_open_states_filter_client_side_casefolded():
    def issue_in(key: str, status: str) -> dict:
        return _issue(key, fields={"summary": key, "status": {"name": status}})

    with patch(
        "cockpit.lib.jira.urllib.request.urlopen",
        return_value=_FakeResp(
            {
                "issues": [
                    issue_in("PROJ-1", "In Review"),
                    issue_in("PROJ-2", "In Progress"),
                    issue_in("PROJ-3", "in review"),
                ]
            }
        ),
    ):
        out = fetch_my_open(
            ["PROJ"], site_url=SITE, email=EMAIL, token=TOKEN, states=["IN REVIEW"]
        )
    assert _field(out) == ["PROJ-1", "PROJ-3"]


# ────────────────────────────────────────────────────────────────────────────
# verify_project_keys — the ticket check's scope half
# ────────────────────────────────────────────────────────────────────────────


def test_verify_project_keys_asks_per_key_so_pagination_cannot_hide_one():
    urls: list[str] = []

    def fake_urlopen(req, timeout=None):
        urls.append(req.full_url)
        if req.full_url.endswith("/PROJ"):
            return _FakeResp({"key": "PROJ"})
        raise urllib.error.HTTPError(
            req.full_url,
            404,
            "nope",
            {},  # type: ignore[arg-type]
            BytesIO(b""),
        )

    with patch("cockpit.lib.jira.urllib.request.urlopen", side_effect=fake_urlopen):
        out = verify_project_keys(
            ["PROJ", "GONE"], site_url=SITE, email=EMAIL, token=TOKEN
        )
    assert out == ["PROJ"]
    assert urls == [
        f"{SITE}/rest/api/3/project/PROJ",
        f"{SITE}/rest/api/3/project/GONE",
    ]


def test_verify_project_keys_distinguishes_couldnt_ask_from_matched_none():
    with patch("cockpit.lib.jira.urllib.request.urlopen") as urlopen:
        assert verify_project_keys([], site_url=SITE, email=EMAIL, token=TOKEN) == []
        assert (
            verify_project_keys(["PROJ"], site_url="", email=EMAIL, token=TOKEN) is None
        )
        assert (
            verify_project_keys(["PROJ"], site_url=SITE, email="", token=TOKEN) is None
        )
        urlopen.assert_not_called()


def test_empty_key_or_target_short_circuits_without_a_request():
    kw = {"site_url": "https://x.atlassian.net", "email": "e", "token": "t"}
    with patch("urllib.request.urlopen") as urlopen:
        assert fetch_issue_meta("", **kw) is None
        assert transition_issue("", "Done", **kw) is False
        assert transition_issue("A-1", "", **kw) is False
    urlopen.assert_not_called()
