"""Spec tests for the ticket routing, schema, credential, inbox and check bullets."""

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from cockpit.lib import cache, config, ticket_check, tickets
from cockpit.orchestrators import ticket_inbox

LINEAR_CFG = {"tickets": {"provider": "linear"}}


def _linear_repo(name):
    return {"name": name, "tickets": {"keys": ["PE"], "project": name}}


@pytest.mark.covers("ticket-routing.free-first~1")
def test_single_candidate_returned_without_fetch(monkeypatch):
    monkeypatch.setenv("LINEAR_API_KEY", "k")
    one = [_linear_repo("a")]
    with patch("cockpit.lib.linear.fetch_ticket_project") as fetch:
        cfg = {**LINEAR_CFG, "repos": one}
        assert tickets._narrow_candidates("PE-1", one, cfg) == one
        fetch.assert_not_called()


@pytest.mark.covers("ticket-routing.free-first~1")
def test_two_candidates_do_fetch(monkeypatch):
    # Contrast: the no-fetch result above is due to the single candidate.
    monkeypatch.setenv("LINEAR_API_KEY", "k")
    two = [_linear_repo("a"), _linear_repo("b")]
    with patch("cockpit.lib.linear.fetch_ticket_project", return_value="a") as fetch:
        tickets._narrow_candidates("PE-1", two, {**LINEAR_CFG, "repos": two})
        fetch.assert_called()


@pytest.mark.covers("tickets.shape-gate~1")
@pytest.mark.parametrize("value", ["A-1", "TOOLONG-1", "feature2-1"])
def test_bad_prefix_is_branch(value):
    assert tickets.detect_source(value)[0] == "branch"


@pytest.mark.covers("tickets.shape-gate~1")
@pytest.mark.parametrize("value", ["PE-1234", "pe-1234", "ENGINE-9"])
def test_good_prefix_is_linear(value):
    mode, val, _ = tickets.detect_source(value)
    assert mode == "linear"
    assert val == value.upper()


@pytest.mark.covers("tickets.schema-composed~1")
def test_token_env_ok_for_linear():
    assert tickets.tickets_field_errors({"token_env": "X"}, "linear") == []


@pytest.mark.covers("tickets.schema-composed~1")
def test_key_env_trello_only_of_trello_and_jira():
    assert tickets.tickets_field_errors({"key_env": "X"}, "trello") == []
    assert tickets.tickets_field_errors({"key_env": "X"}, "jira") != []


@pytest.mark.covers("tickets.schema-composed~1")
@pytest.mark.parametrize(
    ("field", "owner", "others"),
    [
        ("site_url", "jira", ["linear", "github", "trello"]),
        ("board", "trello", ["linear", "github", "jira"]),
        ("project", "linear", ["github", "trello"]),
    ],
)
def test_single_provider_field_rejected_elsewhere(field, owner, others):
    block = {field: "x"}
    assert tickets.tickets_field_errors(block, owner) == []
    for other in others:
        assert tickets.tickets_field_errors(block, other) != [], other


@pytest.mark.covers("tickets.credential-envs~1")
def test_credential_envs_in_stripper_set_with_custom_names():
    cfg = {
        "tickets": {"provider": "linear", "token_env": "G_LIN"},
        "orgs": {
            "acme": {
                "tickets": {
                    "provider": "trello",
                    "key_env": "ORG_KEY",
                    "token_env": "ORG_TOK",
                }
            }
        },
        "repos": [
            {"name": "a", "tickets": {"provider": "jira", "token_env": "REPO_JIRA"}},
            {
                "name": "b",
                "tickets": {
                    "provider": "trello",
                    "key_env": "REPO_KEY",
                    "token_env": "REPO_TOK",
                },
            },
            {"name": "c", "org": "acme"},
        ],
    }
    repos: list[dict] = cfg["repos"]  # type: ignore[assignment]
    names = config.credential_env_names(cfg)
    assert {"G_LIN", "ORG_KEY", "ORG_TOK", "REPO_JIRA", "REPO_KEY", "REPO_TOK"} <= names
    for prov, repo, expect in [
        (tickets.JIRA, repos[0], ["REPO_JIRA"]),
        (tickets.TRELLO, repos[1], ["REPO_KEY", "REPO_TOK"]),
        (tickets.LINEAR, None, ["G_LIN"]),
    ]:
        declared = prov.credential_envs(cfg, repo)
        assert set(expect) <= set(declared)
        assert set(declared) <= names


@pytest.mark.covers("tickets.jira~1")
@pytest.mark.parametrize("prov", ["jira", "github"])
def test_jira_github_narrow_unchanged_no_fetch(monkeypatch, prov):
    monkeypatch.setenv("JIRA_API_TOKEN", "t")
    monkeypatch.setenv("LINEAR_API_KEY", "k")
    cands = [_linear_repo("a"), _linear_repo("b")]
    cfg = {"tickets": {"provider": prov}, "repos": cands}
    with (
        patch("cockpit.lib.linear.fetch_ticket_project") as f1,
        patch("cockpit.lib.trello.fetch_card_board") as f2,
        patch("cockpit.lib.trello.fetch_card_labels") as f3,
    ):
        assert tickets._narrow_candidates("PE-1", cands, cfg) == cands
        for f in (f1, f2, f3):
            f.assert_not_called()


def _ticket(i):
    return {
        "id": i,
        "team": "PE",
        "title": "t",
        "state": "Todo",
        "url": "u",
        "updated_at": "2026-09-09T00:00:00Z",
    }


def _ids(bucket):
    return [t["id"] for t in cache.load_ticket_inboxes().get(bucket, [])]


def _run_publish(tmp_path, outcomes):
    """outcomes: bucket -> fetch result. Each bucket has its own cred/scope."""
    buckets = list(outcomes)
    inbox = ticket_inbox.TicketInbox()
    stub = MagicMock()
    stub.name = "linear"
    stub.done_values.return_value = []
    stub.fetch_my_open.side_effect = lambda scopes, **kw: outcomes[scopes[0]]
    for b in buckets:
        inbox.add(
            bucket=b,
            provider_name="linear",
            cred=(b,),
            scopes=(b,),
            nwo=f"o/{b}",
            repo_entry={"name": b, "org": b},
        )
    cfg = {"repos": [{"name": b, "org": b} for b in buckets]}
    with (
        patch.object(cache, "CACHE_DIR", tmp_path),
        patch("cockpit.orchestrators.ticket_inbox.provider_for", return_value=stub),
    ):
        ticket_inbox.publish(inbox, cfg)
        return {b: _ids(b) for b in buckets}


@pytest.mark.covers("ticket-inbox.fetch~1")
def test_empty_answer_writes_empty_bucket(tmp_path):
    with patch.object(cache, "CACHE_DIR", tmp_path):
        cache.write_ticket_inbox("a", [_ticket("PE-OLD")])
    assert _run_publish(tmp_path, {"a": []}) == {"a": []}


@pytest.mark.covers("ticket-inbox.fetch~1")
def test_failed_fetch_suspends_only_its_bucket(tmp_path):
    with patch.object(cache, "CACHE_DIR", tmp_path):
        cache.write_ticket_inbox("bad", [_ticket("PE-KEEP")])
        cache.write_ticket_inbox("good", [_ticket("PE-OLD")])
    got = _run_publish(tmp_path, {"bad": None, "good": [_ticket("PE-NEW")]})
    assert got == {"bad": ["PE-KEEP"], "good": ["PE-NEW"]}


def _check(monkeypatch, *, verify, probe, whoami="me"):
    prov = SimpleNamespace(
        name="linear",
        credential_envs=lambda cfg, repo: [],
        inbox_scopes=lambda cfg, repo: ["PE"],
        whoami=lambda cfg, repo, repo_dir: whoami,
        verify_scopes=lambda scopes, *, cfg, repo_entry: verify,
    )
    monkeypatch.setattr(ticket_check, "provider_for", lambda cfg, repo: prov)
    monkeypatch.setattr(ticket_check, "ticket_mcp_server", lambda cfg, repo: "srv")
    monkeypatch.setattr(ticket_check, "list_mcp_servers", lambda *, repo_dir: probe)
    rc = ticket_check.check_repo({}, {"name": "r", "path": "/tmp/r"})
    return rc, ticket_check.format_report("b", [rc])


def _line(report, key):
    return [ln for ln in report.splitlines() if key in ln]


@pytest.mark.covers("ticket-check.couldnt-ask~1")
def test_unaskable_scope_is_unchecked_not_fine(monkeypatch):
    rc, report = _check(monkeypatch, verify=None, probe={"srv": "connected"})
    assert rc.unknown_scopes is None
    rc_ok, report_ok = _check(monkeypatch, verify=["PE"], probe={"srv": "connected"})
    assert rc_ok.unknown_scopes == []
    assert _line(report, "scope names") != _line(report_ok, "scope names")


@pytest.mark.covers("ticket-check.mcp-probe-never-gates~1")
def test_probe_result_does_not_change_connection_or_scopes(monkeypatch):
    results = {}
    for label, probe in [
        ("connected", {"srv": "connected"}),
        ("unlisted", {}),
        ("unreadable", None),
    ]:
        rc, report = _check(monkeypatch, verify=["PE"], probe=probe)
        results[label] = (
            rc.connected,
            rc.unknown_scopes,
            _line(report, "connection:"),
            _line(report, "scope names"),
        )
        results[label + "_health"] = rc.mcp_health
    assert results["connected"] == results["unlisted"] == results["unreadable"]
    assert results["connected"][2] != []
    health = {
        results[k] for k in ("connected_health", "unlisted_health", "unreadable_health")
    }
    assert len(health) == 3


@pytest.mark.covers("ticket-check.mcp-probe-never-gates~1")
def test_probe_miss_and_unreadable_reported_differently(monkeypatch):
    _, miss = _check(monkeypatch, verify=["PE"], probe={})
    _, unread = _check(monkeypatch, verify=["PE"], probe=None)
    assert _line(miss, "mcp reachable") != _line(unread, "mcp reachable")
    assert _line(miss, "mcp reachable") and _line(unread, "mcp reachable")
