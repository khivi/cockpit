from cockpit.lib import jira


def test_footers_basic_dedup_upper():
    body = "x\nJira: [proj-1](http://a/b)\nJira: [PROJ-1](u)\nJira: [AB2-30](v)\n"
    assert jira.parse_jira_footers(body) == ["PROJ-1", "AB2-30"]
    assert jira.parse_jira_footer_links(body) == [
        ("PROJ-1", "http://a/b"),
        ("AB2-30", "v"),
    ]


def test_footers_empty_and_unanchored():
    assert jira.parse_jira_footers("") == []
    assert jira.parse_jira_footer_links("") == []
    assert jira.parse_jira_footers("see Jira: [PROJ-1](u)") == []
    assert jira.parse_jira_footers("Jira: [PROJ-1]") == ["PROJ-1"]
    assert jira.parse_jira_footer_links("Jira: [PROJ-1]") == []


def test_url_regex():
    m = jira.JIRA_ISSUE_URL_RE.search("https://x.atlassian.net/browse/R2D2-7?a=1")
    assert m.group(1) == "R2D2-7"
    m = jira.JIRA_ISSUE_URL_RE.search(
        "https://x.atlassian.net/jira/software/c/projects/AB/issues/AB-12"
    )
    assert m.group(1) == "AB-12"
    assert jira.JIRA_ISSUE_URL_RE.search("https://x.net/other/AB-1") is None


def test_config_fields():
    assert jira.CONFIG_FIELDS == (
        ("keys", "str_list"),
        ("site_url", "str"),
        ("email", "str"),
        ("dev_done", "str"),
        ("merge_done", "str"),
        ("token_env", "str"),
    )


def test_no_creds_degrades():
    kw = dict(site_url="https://x.atlassian.net", email="a@b.c", token="")
    assert jira.fetch_issue_statuses(["A-1", "B-2"], **kw) == {"A-1": None, "B-2": None}
    assert jira.fetch_issue_summaries(["A-1"], **kw) == {"A-1": None}
    assert jira.fetch_issue_statuses([], **kw) == {}
    assert jira.fetch_my_open(["A"], **kw) == []
    assert jira.fetch_myself(**kw) is None
    assert jira.fetch_issue_meta("A-1", **kw) is None
    assert jira.transition_issue("A-1", "Done", **kw) is False
    assert jira.verify_project_keys(["A"], **kw) is None
    assert jira.verify_project_keys([], **kw) == []
    assert jira.verify_project_keys(["", ""], **kw) == []


def test_no_email_or_site_degrades():
    assert jira.fetch_myself(site_url="https://x", email="", token="t") is None
    assert jira.fetch_my_open(site_url="", email="a", token="t") == []
    assert jira.transition_issue("A-1", "Done", site_url="", email="a", token="t") is False
    assert jira.fetch_issue_summaries(["A-1"], site_url="", email="a", token="t") == {"A-1": None}
