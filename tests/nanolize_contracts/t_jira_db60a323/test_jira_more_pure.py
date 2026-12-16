from cockpit.lib import jira

KW = dict(site_url="https://x.atlassian.net", email="a@b.c", token="")


def test_footer_multiple_and_first_link_kept():
    body = "Jira: [ab-1](http://one)\nJira: [AB-1](http://two)\nJira: [cd-22](http://three)"
    assert jira.parse_jira_footers(body) == ["AB-1", "CD-22"]
    assert jira.parse_jira_footer_links(body) == [("AB-1", "http://one"), ("CD-22", "http://three")]


def test_footer_rejects_malformed_keys():
    assert jira.parse_jira_footers("Jira: [1A-2](u)") == []
    assert jira.parse_jira_footers("Jira: [AB-](u)") == []
    assert jira.parse_jira_footers("Jira: [AB2](u)") == []
    assert jira.parse_jira_footers("jira:   [r2d2-7](u)") == ["R2D2-7"]


def test_url_regex_variants():
    m = jira.JIRA_ISSUE_URL_RE.search("http://h.example/jira/software/projects/ZZ/issues/ZZ-9")
    assert m.group(1) == "ZZ-9"
    assert jira.JIRA_ISSUE_URL_RE.search("https://h/browse/") is None
    assert jira.JIRA_ISSUE_URL_RE.search("https://h/browse/abc") is None


def test_empty_key_inputs_degrade():
    assert jira.fetch_issue_meta("", site_url="https://x", email="a", token="t") is None
    assert jira.transition_issue("", "Done", site_url="https://x", email="a", token="t") is False
    assert jira.transition_issue("A-1", "", site_url="https://x", email="a", token="t") is False
    assert jira.fetch_issue_statuses(["A-1"], site_url="", email="a", token="t") == {"A-1": None}
    assert jira.fetch_my_open(None, states=["Done"], **KW) == []
    assert jira.verify_project_keys(["A"], site_url="", email="a", token="t") is None
