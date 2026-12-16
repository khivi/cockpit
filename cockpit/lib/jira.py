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
JIRA_ISSUE_URL_RE = re.compile(
    rf"https?://[^/]+/(?:browse/|jira/(?:[^/]+/)*issues/)({_KEY})", re.IGNORECASE
)
JIRA_FOOTER_RE = re.compile(rf"^Jira:\s*\[({_KEY})\]", re.MULTILINE | re.IGNORECASE)
JIRA_FOOTER_LINK_RE = re.compile(
    rf"^Jira:\s*\[({_KEY})\]\((\S+?)\)", re.MULTILINE | re.IGNORECASE
)
_TIMEOUT_SECONDS = 10


def parse_jira_footers(body: str) -> list[str]:
    return list(dict.fromkeys(k.upper() for k in JIRA_FOOTER_RE.findall(body or "")))


def parse_jira_footer_links(body: str) -> list[tuple[str, str]]:
    out: dict[str, str] = {}
    for key, url in JIRA_FOOTER_LINK_RE.findall(body or ""):
        out.setdefault(key.upper(), url)
    return list(out.items())


def _creds(email: str | None, token: str | None) -> tuple[str, str] | None:
    if token is None:
        token = os.environ.get(JIRA_API_TOKEN_ENV)
    return (email, token) if email and token else None


def _request(
    method: str, url: str, *, email: str, token: str, payload: dict | None = None
) -> dict | None:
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
        return json.loads(text)
    except ValueError:
        return None


def _call(method, path, site_url, email, token, payload=None):
    """None when creds/site are unset, else `_request`'s result."""
    creds = _creds(email, token)
    if not creds or not site_url:
        return None
    return _request(
        method,
        f"{site_url.rstrip('/')}/rest/api/3/{path}",
        email=creds[0],
        token=creds[1],
        payload=payload,
    )


def _per_key(keys, field, site_url, email, token):
    out: dict[str, str | None] = {k: None for k in keys}
    for key in out:
        data = _call("GET", f"issue/{key}?fields={field}", site_url, email, token)
        val = ((data or {}).get("fields") or {}).get(field)
        out[key] = (val.get("name") if isinstance(val, dict) else val) or None
    return out


def fetch_issue_statuses(
    keys: list[str], *, site_url: str, email: str, token: str | None = None
) -> dict[str, str | None]:
    return _per_key(keys, "status", site_url, email, token)


def fetch_issue_summaries(
    keys: list[str], *, site_url: str, email: str, token: str | None = None
) -> dict[str, str | None]:
    return _per_key(keys, "summary", site_url, email, token)


def _my_open_jql(keys: list[str] | None, *, only_states: bool = False) -> str:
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
    if not _creds(email, token) or not site_url:
        return []
    named = {s.casefold() for s in (states or []) if s}
    query = urllib.parse.urlencode(
        {
            "jql": _my_open_jql(keys, only_states=bool(named)),
            "fields": "summary,status,updated",
            "maxResults": "100",
        }
    )
    data = _call("GET", f"search/jql?{query}", site_url, email, token)
    if data is None:
        return None
    base = site_url.rstrip("/")
    out = []
    for issue in data.get("issues") or []:
        key = issue.get("key") or ""
        fields = issue.get("fields") or {}
        state = (fields.get("status") or {}).get("name") or ""
        if not key or (named and state.casefold() not in named):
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
    data = _call("GET", "myself", site_url, email, token)
    return (data or {}).get("accountId") or None


def verify_project_keys(
    keys: list[str], *, site_url: str, email: str, token: str | None = None
) -> list[str] | None:
    wanted = [k for k in keys if k]
    if not wanted:
        return []
    if not _creds(email, token) or not site_url:
        return None
    return [
        k
        for k in wanted
        if _call("GET", f"project/{urllib.parse.quote(k)}", site_url, email, token)
    ]


def fetch_issue_meta(
    key: str, *, site_url: str, email: str, token: str | None = None
) -> dict | None:
    if not key:
        return None
    data = _call("GET", f"issue/{key}?fields=status,assignee", site_url, email, token)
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
    if not _creds(email, token) or not site_url or not key or not target_status:
        return False
    path = f"issue/{key}/transitions"
    data = _call("GET", path, site_url, email, token)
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
    res = _call("POST", path, site_url, email, token, {"transition": {"id": tid}})
    return res is not None
