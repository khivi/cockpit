"""GitHub-issue ticket provider; every call degrades to None/False/[] instead of raising."""

from __future__ import annotations

import json
import re
import subprocess

from .gh import gh_env
from .git import origin_host

CONFIG_FIELDS: tuple[tuple[str, str], ...] = (("dev_done", "str"), ("start_label", "str"))

GITHUB_CLOSE_RE = re.compile(
    r"\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)\b\s*:?\s+"
    r"(?P<ref>https?://github\.com/[\w.-]+/[\w.-]+/issues/\d+|[\w.-]+/[\w.-]+#\d+|#\d+)",
    re.IGNORECASE,
)
GITHUB_ISSUE_URL_RE = re.compile(r"https?://github\.com/([\w.-]+/[\w.-]+)/issues/(\d+)", re.IGNORECASE)
GITHUB_ISSUE_SHORTHAND_RE = re.compile(r"(?:i|gh)#(\d+)", re.IGNORECASE)
_TIMEOUT = 15


def _parse_ref(ref: str, repo_nwo: str | None) -> tuple[str | None, int | None]:
    url = GITHUB_ISSUE_URL_RE.fullmatch(ref)
    left, sep, num = ref.partition("#")
    try:
        if url:
            return url.group(1), int(url.group(2))
        if sep:
            return (left or repo_nwo), int(num)
    except ValueError:
        pass
    return None, None


def short_ref(nwo: str | None, number: int, repo_nwo: str | None) -> str:
    if nwo and not (repo_nwo and nwo.lower() == repo_nwo.lower()):
        return f"{nwo}#{number}"
    return f"#{number}"


def issue_url(ref: str, repo_nwo: str | None) -> str | None:
    nwo, number = _parse_ref(ref, repo_nwo)
    return f"https://github.com/{nwo}/issues/{number}" if number is not None and nwo else None


def parse_github_issue_refs(body: str, repo_nwo: str | None) -> list[str]:
    out: list[str] = []
    for ref in GITHUB_CLOSE_RE.findall(body or ""):
        nwo, number = _parse_ref(ref, repo_nwo)
        if number is not None and (c := short_ref(nwo, number, repo_nwo)) not in out:
            out.append(c)
    return out


def _gh(args: list[str], repo_dir: str | None, env: bool = False):
    try:
        res = subprocess.run(
            ["gh", *args],
            capture_output=True,
            text=True,
            cwd=repo_dir,
            timeout=_TIMEOUT,
            **({"env": gh_env(origin_host(repo_dir) if repo_dir else "")} if env else {}),
        )
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        return None
    return res


def _gh_json(args: list[str], *, repo_dir: str | None = None) -> dict | list | None:
    res = _gh(args, repo_dir, True)
    if res is None or res.returncode != 0 or not res.stdout.strip():
        return None
    try:
        return json.loads(res.stdout)
    except ValueError:
        return None


def fetch_issue(ref: str, *, repo_nwo: str | None = None, repo_dir: str | None = None) -> dict | None:
    nwo, number = _parse_ref(ref, repo_nwo)
    if number is None:
        return None
    args = ["issue", "view", str(number), "--json", "number,state,labels,assignees,url,title"]
    data = _gh_json(args + (["--repo", nwo] if nwo else []), repo_dir=repo_dir)
    if not isinstance(data, dict):
        return None
    return {
        "ref": short_ref(nwo, number, repo_nwo),
        "nwo": nwo,
        "number": number,
        "state": str(data.get("state") or "").lower() or None,
        "labels": [str(x["name"]).casefold() for x in data.get("labels") or [] if x.get("name")],
        "assignees": [str(x["login"]) for x in data.get("assignees") or [] if x.get("login")],
        "url": data.get("url"),
        "title": data.get("title"),
    }


def fetch_issues(
    refs: list[str], *, repo_nwo: str | None = None, repo_dir: str | None = None
) -> dict[str, dict | None]:
    out: dict[str, dict | None] = {}
    for ref in refs:
        if ref not in out:
            out[ref] = fetch_issue(ref, repo_nwo=repo_nwo, repo_dir=repo_dir)
    return out


def fetch_my_open(
    nwos: list[str] | None = None, *, repo_dir: str | None = None
) -> list[dict[str, str]] | None:
    wanted = [n for n in nwos or [] if n]
    if not wanted:
        return []
    args = ["search", "issues", "--assignee=@me", "--state=open", "--limit", "100"]
    for nwo in wanted:
        args += ["--repo", nwo]
    data = _gh_json([*args, "--json", "number,title,repository,url,updatedAt"], repo_dir=repo_dir)
    if not isinstance(data, list):
        return None
    out = []
    for i in data:
        number = i.get("number")
        nwo = str((i.get("repository") or {}).get("nameWithOwner") or "")
        if number is None or not nwo:
            continue
        out.append(
            {
                "id": f"{nwo}#{number}",
                "team": nwo,
                "title": str(i.get("title") or ""),
                "state": "open",
                "url": str(i.get("url") or ""),
                "updated_at": str(i.get("updatedAt") or ""),
            }
        )
    return out


def viewer_login(*, repo_dir: str | None = None) -> str | None:
    data = _gh_json(["api", "user", "--jq", "{login: .login}"], repo_dir=repo_dir)
    return str(data.get("login") or "") or None if isinstance(data, dict) else None


def _write(verb: list[str], ref: str, repo_nwo, repo_dir) -> bool:
    nwo, number = _parse_ref(ref, repo_nwo)
    if number is None:
        return False
    res = _gh([verb[0], verb[1], str(number), *verb[2:]] + (["--repo", nwo] if nwo else []), repo_dir)
    return res is not None and res.returncode == 0


def add_label(
    ref: str, label: str, *, repo_nwo: str | None = None, repo_dir: str | None = None
) -> bool:
    return bool(label.strip()) and _write(["issue", "edit", "--add-label", label], ref, repo_nwo, repo_dir)


def close_issue(ref: str, *, repo_nwo: str | None = None, repo_dir: str | None = None) -> bool:
    return _write(["issue", "close"], ref, repo_nwo, repo_dir)
