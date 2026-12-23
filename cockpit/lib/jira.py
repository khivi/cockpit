"""Jira REST v3 helpers; every call degrades to None/False/empty instead of raising."""

from __future__ import annotations

import base64
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request

JIRA_API_TOKEN_ENV = "JIRA_API_TOKEN"  # noqa: S105

CONFIG_FIELDS: tuple[tuple[str, str], ...] = (
    ("keys", "str_list"),
    ("site_url", "str"),
    ("email", "str"),
    ("dev_done", "str"),
    ("merge_done", "str"),
    ("token_env", "str"),
)

_KEY = r"[A-Za-z][A-Za-z0-9]*-[0-9]+"
_FLAGS = re.MULTILINE | re.IGNORECASE

JIRA_ISSUE_URL_RE = re.compile(
    rf"https?://[^/]+/(?:browse/|jira/(?:[^/]+/)*issues/)({_KEY})", re.IGNORECASE
)
JIRA_FOOTER_RE = re.compile(rf"^Jira:\s*\[({_KEY})\]", _FLAGS)
JIRA_FOOTER_LINK_RE = re.compile(rf"^Jira:\s*\[({_KEY})\]\((\S+?)\)", _FLAGS)

_TIMEOUT_SECONDS = 10


def parse_jira_footer_links(body: str) -> list[tuple[str, str]]:
    if not body:
        return []
    out: dict[str, str] = {}
    for key, url in JIRA_FOOTER_LINK_RE.findall(body):
        out.setdefault(key.upper(), url)
    return list(out.items())


def parse_jira_footers(body: str) -> list[str]:
    if not body:
        return []
    return list(dict.fromkeys(k.upper() for k in JIRA_FOOTER_RE.findall(body)))


def _request(method, url, *, email, token, payload=None) -> dict | None:
    """Parsed JSON, {} for an empty body, None on any failure."""
    auth = base64.b64encode(f"{email}:{token}".encode()).decode()
    req = urllib.request.Request(  # noqa: S310
        url,
        data=json.dumps(payload).encode() if payload is not None else None,
        headers={
            "Authorization": "Basic " + auth,
            "Accept": "application/json",
            "Content-Type": "application/json",
        },
        method=method,
    )
    try:
        with urllib.request.urlopen(req, timeout=_TIMEOUT_SECONDS) as resp:  # noqa: S310
            text = resp.read().decode()
    except (urllib.error.URLError, TimeoutError, ValueError, OSError):
        return None
    if not text.strip():
        return {}
    try:
        result: dict | None = json.loads(text)
        return result
    except ValueError:
        return None


def _creds(email: str | None, token: str | None) -> tuple[str, str] | None:
    """`token` defaults to the env var only when None: an empty string is a resolved "no credential"."""
    if token is None:
        token = os.environ.get(JIRA_API_TOKEN_ENV)
    return (email, token) if email and token else None


def _get(site_url, email, token, path):
    """GET `path` under the site, or None when creds/site are unset or the call fails."""
    creds = _creds(email, token)
    if not creds or not site_url:
        return None
    email, token = creds
    return _request(
        "GET", f"{site_url.rstrip('/')}/rest/api/3/{path}", email=email, token=token
    )


def _per_key(
    keys: list[str], field, pick, site_url, email, token
) -> dict[str, str | None]:
    out: dict[str, str | None] = dict.fromkeys(keys)
    for key in out:
        data = _get(site_url, email, token, f"issue/{key}?fields={field}")
        out[key] = pick((data or {}).get("fields") or {}) or None
    return out


def fetch_issue_statuses(
    keys: list[str], *, site_url: str, email: str, token: str | None = None
) -> dict[str, str | None]:
    return _per_key(
        keys,
        "status",
        lambda f: (f.get("status") or {}).get("name"),
        site_url,
        email,
        token,
    )


def fetch_issue_summaries(
    keys: list[str], *, site_url: str, email: str, token: str | None = None
) -> dict[str, str | None]:
    return _per_key(keys, "summary", lambda f: f.get("summary"), site_url, email, token)


def _my_open_jql(keys: list[str] | None, *, only_states: bool = False) -> str:
    # `project in ()` is a JQL syntax error, so the clause is dropped when empty.
    clauses = ["assignee = currentUser()"]
    if not only_states:
        clauses.append("statusCategory != Done")
    wanted = [k.upper() for k in (keys or []) if k]
    if wanted:
        clauses.append("project in ({})".format(", ".join(sorted(wanted))))
    return " AND ".join(clauses) + " ORDER BY updated DESC"


def fetch_my_open(
    keys: list[str] | None = None,
    *,
    site_url: str,
    email: str,
    token: str | None = None,
    states: list[str] | None = None,
) -> list[dict[str, str]] | None:
    """None = API failure; [] = nothing (also when creds/site are unset)."""
    if token is None:
        token = os.environ.get(JIRA_API_TOKEN_ENV)
    if not email or not token or not site_url:
        return []
    named = {s.casefold() for s in (states or []) if s}
    query = urllib.parse.urlencode(
        {
            "jql": _my_open_jql(keys, only_states=bool(named)),
            "fields": "summary,status,updated",
            "maxResults": "100",
        }
    )
    data = _get(site_url, email, token, f"search/jql?{query}")
    if data is None:
        return None
    base = site_url.rstrip("/")
    out = []
    for issue in data.get("issues") or []:
        key = issue.get("key") or ""
        if not key:
            continue
        fields = issue.get("fields") or {}
        state = (fields.get("status") or {}).get("name") or ""
        if named and state.casefold() not in named:
            continue
        out.append(
            {
                "id": key,
                "team": key.partition("-")[0],
                "title": fields.get("summary") or "",
                "state": state,
                "url": f"{base}/browse/{key}",
                "updated_at": fields.get("updated") or "",
            }
        )
    return out


def fetch_myself(*, site_url: str, email: str, token: str | None = None) -> str | None:
    data = _get(site_url, email, token, "myself")
    return (data or {}).get("accountId") or None


def verify_project_keys(
    keys: list[str], *, site_url: str, email: str, token: str | None = None
) -> list[str] | None:
    wanted = [k for k in keys if k]
    if not wanted:
        return []
    if token is None:
        token = os.environ.get(JIRA_API_TOKEN_ENV)
    if not email or not token or not site_url:
        return None
    return [
        k
        for k in wanted
        if _get(site_url, email, token, f"project/{urllib.parse.quote(k)}")
    ]


def fetch_issue_meta(
    key: str, *, site_url: str, email: str, token: str | None = None
) -> dict | None:
    data = key and _get(site_url, email, token, f"issue/{key}?fields=status,assignee")
    if not data:
        return None
    fields = data.get("fields") or {}
    return {
        "status": (fields.get("status") or {}).get("name"),
        "assignee_id": (fields.get("assignee") or {}).get("accountId"),
    }


def transition_issue(
    key: str,
    target_status: str,
    *,
    site_url: str,
    email: str,
    token: str | None = None,
) -> bool:
    """GET available transitions, pick the one whose target matches (casefolded), POST it."""
    if not key or not target_status:
        return False
    if token is None:
        token = os.environ.get(JIRA_API_TOKEN_ENV)
    if not email or not token or not site_url:
        return False
    path = f"issue/{key}/transitions"
    data = _get(site_url, email, token, path)
    want = target_status.casefold()
    tid = next(
        (
            tr.get("id")
            for tr in (data or {}).get("transitions") or []
            if ((tr.get("to") or {}).get("name") or "").casefold() == want
        ),
        None,
    )
    if not tid:
        return False
    res = _request(
        "POST",
        f"{site_url.rstrip('/')}/rest/api/3/{path}",
        email=email,
        token=token,
        payload={"transition": {"id": tid}},
    )
    return res is not None
