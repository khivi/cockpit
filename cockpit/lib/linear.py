"""Linear GraphQL helpers; every call degrades to None/False/empty instead of raising."""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request

LINEAR_RE = re.compile(r"[A-Z]{2,6}-[0-9]+")
LINEAR_RE_CI = re.compile(r"[A-Za-z]{2,6}-[0-9]+")
LINEAR_ISSUE_URL_RE = re.compile(
    r"https?://linear\.app/[^/]+/issue/([A-Za-z0-9]+-[0-9]+)", re.IGNORECASE
)

CONFIG_FIELDS: tuple[tuple[str, str], ...] = (
    ("keys", "str_list"),
    ("project", "str"),
    ("dev_done", "str"),
    ("merge_done", "str"),
    ("token_env", "str"),
)

_FLAGS = re.MULTILINE | re.IGNORECASE
LINEAR_FOOTER_RE = re.compile(r"^Linear:\s*\[([A-Za-z]+-[0-9]+)\]", _FLAGS)
LINEAR_FOOTER_LINK_RE = re.compile(
    r"^Linear:\s*\[([A-Za-z]+-[0-9]+)\]\((\S+?)\)", _FLAGS
)

LINEAR_API_URL = "https://api.linear.app/graphql"
LINEAR_API_KEY_ENV = "LINEAR_API_KEY"

_TIMEOUT = 10

_BY_TEAM = "query($team:String!,$numbers:[Float!]!){issues(filter:{team:{key:{eq:$team}},number:{in:$numbers}}){nodes{identifier %s}}}"
_TICKET_STATES_BATCH_QUERY = _BY_TEAM % "state{name}"
_TICKET_TITLES_BATCH_QUERY = _BY_TEAM % "title"

_ONE = "query($team:String!,$number:Float!){issues(filter:{team:{key:{eq:$team}},number:{eq:$number}}){nodes{%s}}}"
# state `type` tells canceled from done (both `completed`): never resurrect a canceled ticket.
_TICKET_META_QUERY = _ONE % "id identifier state{name type} assignee{id} team{id}"
_TICKET_PROJECT_QUERY = _ONE % "project{name}"

# Active = unstarted+started state *types*; names are per-team and renamable.
_FIELDS = "nodes{identifier title url updatedAt state{name} team{key}}"
_TYPE_FILTER = 'assignee:{isMe:{eq:true}},state:{type:{in:["unstarted","started"]}}'
# inbox_states: name filter replaces the type filter; matching is case-exact server-side.
_NAME_FILTER = "assignee:{isMe:{eq:true}},state:{name:{in:$states}}"


def _my_open_query(flt: str, declared: str, by_team: bool) -> str:
    team = ",team:{key:{in:$keys}}" if by_team else ""
    return f"query{declared}{{issues(filter:{{{flt}{team}}},first:100,orderBy:updatedAt){{{_FIELDS}}}}}"


_VIEWER_QUERY = "query{viewer{id}}"
_TEAM_STATES_QUERY = "query($id:String!){team(id:$id){states{nodes{id name}}}}"
_TEAMS_BY_KEY_QUERY = (
    "query($keys:[String!]!){teams(filter:{key:{in:$keys}}){nodes{key}}}"
)
_ISSUE_UPDATE_MUTATION = (
    "mutation($id:String!,$stateId:String!){"
    "issueUpdate(id:$id,input:{stateId:$stateId}){success}}"
)


def extract_ticket(branch: str) -> str:
    m = LINEAR_RE.search(branch.upper()) if branch else None
    return m.group(0) if m else ""


def parse_linear_footers(body: str) -> list[str]:
    if not body:
        return []
    return list(dict.fromkeys(t.upper() for t in LINEAR_FOOTER_RE.findall(body)))


def parse_linear_footer_links(body: str) -> list[tuple[str, str]]:
    if not body:
        return []
    out: dict[str, str] = {}
    for tid, url in LINEAR_FOOTER_LINK_RE.findall(body):
        out.setdefault(tid.upper(), url)
    return list(out.items())


def _post_graphql(query: str, variables: dict, *, api_key: str, timeout: float):
    """The response `data` dict, or None on any failure. The key is sent raw (no Bearer)."""
    req = urllib.request.Request(  # noqa: S310
        LINEAR_API_URL,
        data=json.dumps({"query": query, "variables": variables}).encode(),
        headers={"Authorization": api_key, "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310
            payload = json.loads(resp.read().decode())
    except (urllib.error.URLError, TimeoutError, ValueError, OSError):
        return None
    return (payload or {}).get("data")


def _key(api_key):
    return os.environ.get(LINEAR_API_KEY_ENV) if api_key is None else api_key


def _split(ticket_id):
    """(TEAM, float number) for a well-formed id, else None."""
    if not LINEAR_RE_CI.fullmatch(ticket_id or ""):
        return None
    team, _, num = ticket_id.partition("-")
    try:
        return team.upper(), float(int(num))
    except (ValueError, OverflowError):
        return None


def _query_one(ticket_id, query, api_key):
    key = _key(api_key)
    parts = key and _split(ticket_id)
    if not parts:
        return None
    data = _post_graphql(
        query, {"team": parts[0], "number": parts[1]}, api_key=key, timeout=_TIMEOUT
    )
    nodes = ((data or {}).get("issues") or {}).get("nodes")
    return nodes[0] if nodes else None


def _batch(ticket_ids: list[str], query, pick, api_key) -> dict[str, str | None]:
    out: dict[str, str | None] = dict.fromkeys(ticket_ids)
    key = _key(api_key)
    if not key:
        return out
    by_team: dict[str, set[float]] = {}
    orig: dict[str, str] = {}
    for tid in ticket_ids:
        parts = _split(tid)
        if parts:
            by_team.setdefault(parts[0], set()).add(parts[1])
            orig[tid.upper()] = tid
    for team, numbers in by_team.items():
        data = _post_graphql(
            query,
            {"team": team, "numbers": sorted(numbers)},
            api_key=key,
            timeout=_TIMEOUT,
        )
        for node in ((data or {}).get("issues") or {}).get("nodes") or []:
            orig_id = orig.get((node.get("identifier") or "").upper())
            if orig_id is not None:
                out[orig_id] = pick(node) or None
    return out


def fetch_ticket_states(
    ticket_ids: list[str], *, api_key: str | None = None
) -> dict[str, str | None]:
    return _batch(
        ticket_ids,
        _TICKET_STATES_BATCH_QUERY,
        lambda n: (n.get("state") or {}).get("name"),
        api_key,
    )


def fetch_ticket_titles(
    ticket_ids: list[str], *, api_key: str | None = None
) -> dict[str, str | None]:
    return _batch(
        ticket_ids, _TICKET_TITLES_BATCH_QUERY, lambda n: n.get("title"), api_key
    )


def fetch_my_open(
    keys: list[str] | None = None,
    *,
    api_key: str | None = None,
    states: list[str] | None = None,
) -> list[dict[str, str]] | None:
    """None = API failure; [] = nothing (also for an unset key)."""
    key = _key(api_key)
    if not key:
        return []
    wanted = [k.upper() for k in (keys or []) if k]
    named = [s for s in (states or []) if s]
    variables: dict[str, object] = {}
    declared = []
    if wanted:
        variables["keys"] = wanted
        declared.append("$keys:[String!]!")
    if named:
        variables["states"] = named
        declared.append("$states:[String!]!")
    query = _my_open_query(
        _NAME_FILTER if named else _TYPE_FILTER,
        f"({','.join(declared)})" if declared else "",
        bool(wanted),
    )
    data = _post_graphql(query, variables, api_key=key, timeout=_TIMEOUT)
    if data is None:
        return None
    out = []
    for node in (data.get("issues") or {}).get("nodes") or []:
        if not node.get("identifier"):
            continue
        out.append(
            {
                "id": node["identifier"],
                "team": (node.get("team") or {}).get("key") or "",
                "title": node.get("title") or "",
                "state": (node.get("state") or {}).get("name") or "",
                "url": node.get("url") or "",
                "updated_at": node.get("updatedAt") or "",
            }
        )
    return out


def fetch_ticket_project(ticket_id: str, *, api_key: str | None = None) -> str | None:
    node = _query_one(ticket_id, _TICKET_PROJECT_QUERY, api_key)
    return ((node or {}).get("project") or {}).get("name") or None


def fetch_viewer_id(*, api_key: str | None = None) -> str | None:
    key = _key(api_key)
    if not key:
        return None
    data = _post_graphql(_VIEWER_QUERY, {}, api_key=key, timeout=_TIMEOUT)
    return ((data or {}).get("viewer") or {}).get("id") or None


def verify_team_keys(
    keys: list[str], *, api_key: str | None = None
) -> list[str] | None:
    wanted = [k for k in keys if k]
    if not wanted:
        return []
    key = _key(api_key)
    if not key:
        return None
    data = _post_graphql(
        _TEAMS_BY_KEY_QUERY,
        {"keys": [k.upper() for k in wanted]},
        api_key=key,
        timeout=_TIMEOUT,
    )
    if data is None:
        return None
    known = {
        str(n.get("key") or "").casefold()
        for n in (data.get("teams") or {}).get("nodes") or []
    }
    return [k for k in wanted if k.casefold() in known]


def fetch_ticket_meta(ticket_id: str, *, api_key: str | None = None) -> dict | None:
    node = _query_one(ticket_id, _TICKET_META_QUERY, api_key)
    if not node:
        return None
    state = node.get("state") or {}
    return {
        "id": node.get("id"),
        "state": state.get("name"),
        "type": state.get("type"),
        "assignee_id": (node.get("assignee") or {}).get("id"),
        "team_id": (node.get("team") or {}).get("id"),
    }


def fetch_team_states(team_id: str, *, api_key: str | None = None) -> dict | None:
    """`{casefolded state name: state uuid}`."""
    key = _key(api_key)
    if not key or not team_id:
        return None
    data = _post_graphql(
        _TEAM_STATES_QUERY, {"id": team_id}, api_key=key, timeout=_TIMEOUT
    )
    nodes = (((data or {}).get("team") or {}).get("states") or {}).get("nodes")
    if nodes is None:
        return None
    return {
        n["name"].casefold(): n["id"] for n in nodes if n.get("name") and n.get("id")
    }


def update_ticket_state(
    issue_uuid: str, state_id: str, *, api_key: str | None = None
) -> bool:
    key = _key(api_key)
    if not key or not issue_uuid or not state_id:
        return False
    data = _post_graphql(
        _ISSUE_UPDATE_MUTATION,
        {"id": issue_uuid, "stateId": state_id},
        api_key=key,
        timeout=_TIMEOUT,
    )
    return bool(((data or {}).get("issueUpdate") or {}).get("success"))
