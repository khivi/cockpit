from typing import Any

from cockpit.lib.jira import (
    CONFIG_FIELDS,
    JIRA_ISSUE_URL_RE,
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

SITE = "https://acme.invalid"


def test_config_fields():
    assert CONFIG_FIELDS == (
        ("keys", "str_list"),
        ("site_url", "str"),
        ("email", "str"),
        ("dev_done", "str"),
        ("merge_done", "str"),
        ("token_env", "str"),
    )


def test_url_re_shapes():
    for url, key in [
        ("https://a.atlassian.net/browse/PROJ-123", "PROJ-123"),
        ("http://x.example/browse/r2d2-7", "r2d2-7"),
        ("https://a.atlassian.net/jira/software/c/projects/P/issues/P-9", "P-9"),
    ]:
        m = JIRA_ISSUE_URL_RE.match(url)
        assert m and m.group(1) == key
    assert not JIRA_ISSUE_URL_RE.match("https://a.atlassian.net/browse/")
    assert not JIRA_ISSUE_URL_RE.match("https://a.atlassian.net/browse/PROJ")


def test_footers():
    body = "text\nJira: [abc-1](https://x/browse/abc-1)\nJira: [XY2-30](u)\njira: [ABC-1](v)\n"
    assert parse_jira_footers(body) == ["ABC-1", "XY2-30"]
    assert parse_jira_footer_links(body) == [
        ("ABC-1", "https://x/browse/abc-1"),
        ("XY2-30", "u"),
    ]


def test_footers_empty_and_unanchored():
    assert parse_jira_footers("") == []
    assert parse_jira_footer_links("") == []
    assert parse_jira_footers("see Jira: [ABC-1](u)") == []
    assert parse_jira_footers("Jira: ABC-1") == []
    assert parse_jira_footer_links("Jira: [ABC-1]") == []
    assert parse_jira_footers("Jira:   [ABC-1](u)") == ["ABC-1"]


def test_no_credentials_degrade_without_network():
    kw: dict[str, Any] = {"site_url": SITE, "email": "a@b.c", "token": ""}
    assert fetch_issue_statuses(["A-1", "B-2"], **kw) == {"A-1": None, "B-2": None}
    assert fetch_issue_summaries(["A-1"], **kw) == {"A-1": None}
    assert fetch_issue_statuses([], **kw) == {}
    assert fetch_my_open(["A"], **kw) == []
    assert fetch_myself(**kw) is None
    assert fetch_issue_meta("A-1", **kw) is None
    assert transition_issue("A-1", "Done", **kw) is False
    assert verify_project_keys(["A"], **kw) is None


def test_no_site_or_email():
    assert fetch_issue_statuses(["A-1"], site_url="", email="e", token="t") == {
        "A-1": None
    }
    assert fetch_my_open(None, site_url="", email="e", token="t") == []
    assert fetch_myself(site_url="", email="e", token="t") is None
    assert fetch_myself(site_url=SITE, email="", token="t") is None
    assert verify_project_keys(["A"], site_url="", email="e", token="t") is None


def test_verify_project_keys_empty_and_blank():
    kw = {"site_url": "", "email": "", "token": ""}
    assert verify_project_keys([], **kw) == []
    assert verify_project_keys(["", ""], **kw) == []


def test_transition_requires_key_and_target():
    kw = {"site_url": SITE, "email": "e", "token": "t"}
    assert transition_issue("", "Done", **kw) is False
    assert transition_issue("A-1", "", **kw) is False
    assert fetch_issue_meta("", **kw) is None
