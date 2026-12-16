import json
import os
import stat

import pytest

from cockpit.lib.gh import repo_nwo, update_pull_request_branch

OK_PAYLOAD = json.dumps(
    {"data": {"updatePullRequestBranch": {"pullRequest": {"headRefOid": "sha-b"}}}}
)


def install_gh(tmp_path, monkeypatch, out="", err="", rc=0):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    (tmp_path / "out.txt").write_text(out, encoding="utf-8")
    (tmp_path / "err.txt").write_text(err, encoding="utf-8")
    argsfile = tmp_path / "args.txt"
    script = bindir / "gh"
    script.write_text(
        "#!/bin/sh\n"
        f"printf '%s\\n' \"$@\" > '{argsfile}'\n"
        f"cat '{tmp_path / 'out.txt'}'\n"
        f"cat '{tmp_path / 'err.txt'}' >&2\n"
        f"exit {rc}\n",
        encoding="utf-8",
    )
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", str(bindir) + os.pathsep + "/usr/bin" + os.pathsep + "/bin")
    return argsfile


@pytest.mark.parametrize("node,oid", [("", "sha-a"), ("PR_node", ""), ("", "")])
def test_update_branch_missing_half_short_circuits_without_gh(tmp_path, monkeypatch, node, oid):
    argsfile = install_gh(tmp_path, monkeypatch, out=OK_PAYLOAD)
    assert update_pull_request_branch(node, oid) == (False, "missing node id or head oid")
    assert not argsfile.exists()


def test_update_branch_graphql_errors_payload_is_the_refusal(tmp_path, monkeypatch):
    payload = json.dumps({"errors": [{"message": "Head ref oid has changed"}]})
    install_gh(tmp_path, monkeypatch, out=payload)
    assert update_pull_request_branch("PR_node", "sha-a") == (False, "Head ref oid has changed")


def test_update_branch_graphql_errors_without_message(tmp_path, monkeypatch):
    install_gh(tmp_path, monkeypatch, out=json.dumps({"errors": [{}]}))
    assert update_pull_request_branch("PR_node", "sha-a") == (False, "graphql error")


def test_update_branch_nonzero_uses_last_stderr_line(tmp_path, monkeypatch):
    install_gh(tmp_path, monkeypatch, err="warning: ignore me\nerror: bad credentials\n", rc=1)
    assert update_pull_request_branch("PR_node", "sha-a") == (False, "error: bad credentials")


def test_update_branch_nonzero_falls_back_to_stdout(tmp_path, monkeypatch):
    install_gh(tmp_path, monkeypatch, out="stdout tail line\n", rc=1)
    assert update_pull_request_branch("PR_node", "sha-a") == (False, "stdout tail line")


def test_update_branch_nonzero_empty_output_reports_gh_failed(tmp_path, monkeypatch):
    install_gh(tmp_path, monkeypatch, rc=1)
    assert update_pull_request_branch("PR_node", "sha-a") == (False, "gh failed")


def test_update_branch_unparsable_json(tmp_path, monkeypatch):
    install_gh(tmp_path, monkeypatch, out="not json")
    assert update_pull_request_branch("PR_node", "sha-a") == (False, "unparsable response")


def test_update_branch_success_returns_new_head_oid(tmp_path, monkeypatch):
    install_gh(tmp_path, monkeypatch, out=OK_PAYLOAD)
    assert update_pull_request_branch("PR_node", "sha-a") == (True, "sha-b")


def test_update_branch_success_with_missing_nested_fields(tmp_path, monkeypatch):
    install_gh(tmp_path, monkeypatch, out=json.dumps({"data": {}}))
    assert update_pull_request_branch("PR_node", "sha-a") == (True, "")


def test_update_branch_missing_binary_never_raises(tmp_path, monkeypatch):
    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    ok, detail = update_pull_request_branch("PR_node", "sha-a")
    assert ok is False
    assert isinstance(detail, str)


def test_update_branch_passes_method_and_ids_through(tmp_path, monkeypatch):
    argsfile = install_gh(tmp_path, monkeypatch, out=OK_PAYLOAD)
    assert update_pull_request_branch("PR_node", "sha-a", method="MERGE") == (True, "sha-b")
    args = argsfile.read_text(encoding="utf-8").split("\n")
    assert args[:3] == ["api", "graphql", "-f"]
    assert "method=MERGE" in args
    assert "method=REBASE" not in args
    assert "id=PR_node" in args
    assert "oid=sha-a" in args
    # default method then repeated call
    update_pull_request_branch("PR_node", "sha-a")
    assert "method=REBASE" in argsfile.read_text(encoding="utf-8").split("\n")


def test_update_branch_pins_host_for_the_child(tmp_path, monkeypatch):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    seen = tmp_path / "host.txt"
    script = bindir / "gh"
    script.write_text(
        f"#!/bin/sh\nprintf '%s' \"$GH_HOST\" > '{seen}'\necho '{{}}'\n", encoding="utf-8"
    )
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", str(bindir) + os.pathsep + "/usr/bin" + os.pathsep + "/bin")
    monkeypatch.delenv("GH_HOST", raising=False)
    assert update_pull_request_branch("n", "o", host="ghe.example.com") == (True, "")
    assert seen.read_text(encoding="utf-8") == "ghe.example.com"
    update_pull_request_branch("n", "o")
    assert seen.read_text(encoding="utf-8") == ""


def test_repo_nwo_returns_owner_and_name(tmp_path, monkeypatch):
    payload = json.dumps(
        {"owner": {"login": "khivi"}, "name": "cockpit", "url": "https://github.com/khivi/cockpit"}
    )
    argsfile = install_gh(tmp_path, monkeypatch, out=payload)
    assert repo_nwo(tmp_path) == ("khivi", "cockpit")
    assert argsfile.read_text(encoding="utf-8").split("\n")[:2] == ["repo", "view"]


def test_repo_nwo_failure_names_repo_dir(tmp_path, monkeypatch):
    install_gh(tmp_path, monkeypatch, err="not a repo\n", rc=1)
    with pytest.raises(RuntimeError) as exc:
        repo_nwo(tmp_path)
    assert str(tmp_path) in str(exc.value)
    assert "not a repo" in str(exc.value)
