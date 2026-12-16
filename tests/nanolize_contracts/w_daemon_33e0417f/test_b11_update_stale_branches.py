"""Auto-update of stale PR branches, driven through cycle_repo with a fake gh."""

from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

import pytest

HOME_DIR = tempfile.mkdtemp(prefix="cockpit-home-")
os.environ["COCKPIT_HOME"] = HOME_DIR
Path(HOME_DIR, "config.json").write_text(json.dumps({"tool": "none"}))

from cockpit.orchestrators.cycle import cycle_repo  # noqa: E402

FAKE_GH = """#!{py}
import json, os, subprocess, sys
d = os.environ["FAKE_GH_DIR"]
st = json.load(open(os.path.join(d, "state.json")))
args = sys.argv[1:]
with open(os.path.join(d, "calls.log"), "a") as f:
    f.write(json.dumps(args) + "\\n")
if args[:2] == ["repo", "view"]:
    if not os.path.exists(".git"):
        e = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t",
                 GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")
        subprocess.run(["git", "init", "-b", "main", "."], check=True, capture_output=True)
        subprocess.run(["git", "commit", "--allow-empty", "-m", "i"], check=True, capture_output=True, env=e)
    print(json.dumps({{"owner": {{"login": "o"}}, "name": "n", "url": "https://github.com/o/n"}}))
elif args[:1] == ["api"] and args[1].startswith("repos/") and "/rules/branches/" in args[1]:
    if st["rules"] is None:
        sys.stderr.write("boom"); sys.exit(1)
    print(json.dumps(st["rules"]))
elif args[:2] == ["api", "graphql"]:
    q = " ".join(args)
    if "updatePullRequestBranch" in q:
        print(json.dumps(st["mutation"]))
    elif "is:merged" in q:
        print(json.dumps({{"data": {{"search": {{"nodes": [], "pageInfo": {{"hasNextPage": False, "endCursor": None}}}}}}}}))
    elif "pr0:" in q:
        print(json.dumps({{"data": {{"repository": {{"pr%d" % i: n for i, n in enumerate(st["nodes"])}}}}}}))
    else:
        print(json.dumps({{"data": {{"mine": {{"nodes": [{{"number": n["number"], "updatedAt": n["updatedAt"]}} for n in st["nodes"]]}}, "repo": {{}}}}}}))
else:
    sys.stderr.write("unsupported"); sys.exit(1)
"""


def make_node(number=1, head="head1", review="APPROVED", state="BEHIND", dismiss=False):
    return {
        "id": "PR_node",
        "number": number,
        "title": "t",
        "body": "",
        "url": "u",
        "isDraft": False,
        "headRefName": "khivi/feat",
        "baseRefName": "main",
        "headRefOid": head,
        "mergeable": "MERGEABLE",
        "reviewDecision": review,
        "updatedAt": "2026-01-01T00:00:00Z",
        "state": "OPEN",
        "mergeStateStatus": state,
        "viewerCanUpdateBranch": True,
        "author": {"login": "khivi", "__typename": "User"},
        "baseRef": {"branchProtectionRule": {"dismissesStaleReviews": dismiss}},
        "reviewThreads": {"nodes": []},
        "reviews": {"nodes": []},
        "commits": {
            "nodes": [{"commit": {"checkSuites": {"nodes": []}, "status": None}}]
        },
    }


class World:
    def __init__(self, tmp_path, monkeypatch):
        self.dir = tmp_path / "fake"
        self.dir.mkdir()
        bindir = tmp_path / "bin"
        bindir.mkdir()
        gh = bindir / "gh"
        gh.write_text(FAKE_GH.format(py=sys.executable))
        gh.chmod(0o755)
        monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}/usr/bin{os.pathsep}/bin")
        monkeypatch.setenv("FAKE_GH_DIR", str(self.dir))
        monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
        monkeypatch.setenv("GIT_CONFIG_SYSTEM", os.devnull)
        self.repo = tmp_path / "repo"
        self.repo.mkdir()
        self.state = {
            "nodes": [make_node()],
            "rules": [],
            "mutation": {
                "data": {"updatePullRequestBranch": {"pullRequest": {"headRefOid": "new"}}}
            },
        }
        self.pill_state: dict = {}
        self.pr_cache: dict = {}

    def run(self, *, cfg=None, dry=False):
        (self.dir / "state.json").write_text(json.dumps(self.state))
        cfg = {"update_stale_branches": True} if cfg is None else cfg
        cycle_repo(
            {"name": "n", "path": str(self.repo)},
            "khivi",
            dry=dry,
            pr_cache=self.pr_cache,
            pill_state=self.pill_state,
            cfg=cfg,
        )

    def calls(self):
        p = self.dir / "calls.log"
        return [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []

    def mutations(self):
        return [c for c in self.calls() if any("updatePullRequestBranch" in a for a in c)]

    def rule_calls(self):
        return [c for c in self.calls() if len(c) > 1 and "/rules/branches/" in c[1]]


@pytest.fixture
def world(tmp_path, monkeypatch):
    return World(tmp_path, monkeypatch)


def arg_of(call, key):
    return next(a for a in call if a.startswith(key + "="))


def test_approved_behind_pr_is_updated_with_compare_and_swap(world, capsys):
    world.run()
    muts = world.mutations()
    assert len(muts) == 1
    assert arg_of(muts[0], "id") == "id=PR_node"
    assert arg_of(muts[0], "oid") == "oid=head1"
    assert arg_of(muts[0], "method") == "method=REBASE"
    assert "update-branch" in capsys.readouterr().out


def test_opt_in_is_required(world):
    world.run(cfg={})
    assert world.mutations() == []


def test_dry_never_writes(world):
    world.run(dry=True)
    assert world.mutations() == []


def test_merge_method_from_config(world):
    world.run(cfg={"update_stale_branches": True, "update_branch_method": "merge"})
    assert arg_of(world.mutations()[0], "method") == "method=MERGE"


def test_unapproved_unsnoozed_pr_is_left_alone(world):
    world.state["nodes"] = [make_node(review="REVIEW_REQUIRED")]
    world.run()
    assert world.mutations() == []
    assert world.rule_calls() == []


def test_marker_stops_repeat_but_new_head_reevaluates(world):
    world.run()
    world.run()
    assert len(world.mutations()) == 1
    world.state["nodes"] = [make_node(head="head2")]
    world.state["nodes"][0]["updatedAt"] = "2026-02-01T00:00:00Z"
    world.run()
    muts = world.mutations()
    assert len(muts) == 2
    assert arg_of(muts[1], "oid") == "oid=head2"


def test_failure_clears_marker_so_next_tick_retries(world, capsys):
    world.state["mutation"] = {"errors": [{"message": "stale oid"}]}
    world.run()
    world.run()
    assert len(world.mutations()) == 2
    assert not any(k.startswith("update-branch:") for k in world.pill_state)
    assert "stale oid" in capsys.readouterr().out


def test_ruleset_dismissal_blocks_approved_update(world):
    world.state["rules"] = [
        {"type": "pull_request", "parameters": {"dismiss_stale_reviews_on_push": True}}
    ]
    world.run()
    assert world.mutations() == []
    assert len(world.rule_calls()) == 1


def test_classic_protection_dismissal_blocks_update(world):
    world.state["nodes"] = [make_node(dismiss=True)]
    world.run()
    assert world.mutations() == []


def test_unreadable_ruleset_fails_closed(world):
    world.state["rules"] = None
    world.run()
    assert world.mutations() == []
    assert len(world.rule_calls()) == 1


def test_non_pull_request_rule_does_not_block(world):
    world.state["rules"] = [
        {"type": "deletion", "parameters": {"dismiss_stale_reviews_on_push": True}}
    ]
    world.run()
    assert len(world.mutations()) == 1


def test_ruleset_lookup_is_cached_per_base_branch(world):
    nodes = [make_node(number=n, head=f"head{n}") for n in (1, 2, 3)]
    for n in nodes:
        n["headRefName"] = f"khivi/feat{n['number']}"
    world.state["nodes"] = nodes
    world.run()
    assert len(world.mutations()) == 3
    assert len(world.rule_calls()) == 1
