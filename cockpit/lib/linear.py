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

LINEAR_FOOTER_RE = re.compile(
    r"^Linear:\s*\[([A-Za-z]+-[0-9]+)\]", re.MULTILINE | re.IGNORECASE
)
LINEAR_FOOTER_LINK_RE = re.compile(
    r"^Linear:\s*\[([A-Za-z]+-[0-9]+)\]\((\S+?)\)", re.MULTILINE | re.IGNORECASE
)

LINEAR_API_URL = "https://api.linear.app/graphql"
LINEAR_API_KEY_ENV = "LINEAR_API_KEY"
_TICKET_STATE_TIMEOUT_SECONDS = 10

_BY_TEAM = "issues(filter:{team:{key:{eq:$team}},number:{in:$numbers}}){nodes{identifier "
_TICKET_STATES_BATCH_QUERY = (
    "query($team:String!,$numbers:[Float!]!){" + _BY_TEAM + "state{name}}}}"
)
_TICKET_TITLES_BATCH_QUERY = (
    "query($team:String!,$numbers:[Float!]!){" + _BY_TEAM + "title}}}"
)
_ONE = "issues(filter:{team:{key:{eq:$team}},number:{eq:$number}}){nodes{"
_TICKET_META_QUERY = (
    "query($team:String!,$number:Float!){"
    + _ONE
    + "id identifier state{name type} assignee{id} team{id}}}}"
)
_TICKET_PROJECT_QUERY = "query($team:String!,$number:Float!){" + _ONE + "project{name}}}}"

_MY_OPEN_FIELDS = "nodes{identifier title url updatedAt state{name} team{key}}"
_MY_OPEN_FILTER = 'assignee:{isMe:{eq:true}},state:{type:{in:["unstarted","started"]}}'
_MY_OPEN_STATES_FILTER = "assignee:{isMe:{eq:true}},state:{name:{in:$states}}"


def _my_open_query(flt: str, params: str, by_team: bool) -> str:
    team = ",team:{key:{in:$keys}}" if by_team else ""
    keys = "$keys:[String!]!" if by_team else ""
    sep = "," if keys and params else ""
    decl = f"({keys}{sep}{params})" if keys or params else ""
    return (
        f"query{decl}{{issues(filter:{{{flt}{team}}},first:100,orderBy:updatedAt)"
        f"{{{_MY_OPEN_FIELDS}}}}}"
    )


_MY_OPEN_BY_TEAM_QUERY = _my_open_query(_MY_OPEN_FILTER, "", True)
_MY_OPEN_ALL_TEAMS_QUERY = _my_open_query(_MY_OPEN_FILTER, "", False)
_MY_OPEN_STATES_BY_TEAM_QUERY = _my_open_query(
    _MY_OPEN_STATES_FILTER, "$states:[String!]!", True
)
_MY_OPEN_STATES_ALL_TEAMS_QUERY = _my_open_query(
    _MY_OPEN_STATES_FILTER, "$states:[String!]!", False
)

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
    m = LINEAR_RE.search((branch or "").upper())
    return m.group(0) if m else ""


def parse_linear_footers(body: str) -> list[str]:
    return [t for t, _ in parse_linear_footer_links(body)]


def parse_linear_footer_links(body: str) -> list[tuple[str, str]]:
    out: dict[str, str] = {}
    for tid, url in LINEAR_FOOTER_LINK_RE.findall(body or ""):
        out.setdefault(tid.upper(), url)
    return list(out.items())


def _post_graphql(query: str, variables: dict, *, api_key: str, timeout: float):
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


def _gql(query, variables, api_key):
    """`data` for the call, or None when no key is set or the call fails."""
    key = os.environ.get(LINEAR_API_KEY_ENV) if api_key is None else api_key
    if not key:
        return None
    return _post_graphql(
        query, variables, api_key=key, timeout=_TICKET_STATE_TIMEOUT_SECONDS
    )


def _split_id(ticket_id):
    """`(TEAM, number as float)` or None for an unparsable id."""
    if not LINEAR_RE_CI.fullmatch(ticket_id or ""):
        return None
    team, _, num = ticket_id.partition("-")
    try:
        return team.upper(), float(int(num))
    except (ValueError, OverflowError):
        return None


def _nodes(data, name="issues"):
    return ((data or {}).get(name) or {}).get("nodes")


def _batch(ticket_ids, query, api_key, pick):
    out: dict[str, str | None] = {t: None for t in ticket_ids}
    if not (os.environ.get(LINEAR_API_KEY_ENV) if api_key is None else api_key):
        return out
    by_team: dict[str, set[float]] = {}
    orig: dict[str, str] = {}
    for tid in ticket_ids:
        parsed = _split_id(tid)
        if parsed:
            by_team.setdefault(parsed[0], set()).add(parsed[1])
            orig[tid.upper()] = tid
    for team, numbers in by_team.items():
        data = _gql(query, {"team": team, "numbers": sorted(numbers)}, api_key)
        for node in _nodes(data) or []:
            o = orig.get((node.get("identifier") or "").upper())
            if o is not None:
                out[o] = pick(node) or None
    return out


def fetch_ticket_states(
    ticket_ids: list[str], *, api_key: str | None = None
) -> dict[str, str | None]:
    return _batch(
        ticket_ids,
        _TICKET_STATES_BATCH_QUERY,
        api_key,
        lambda n: (n.get("state") or {}).get("name"),
    )


def fetch_ticket_titles(
    ticket_ids: list[str], *, api_key: str | None = None
) -> dict[str, str | None]:
    return _batch(
        ticket_ids, _TICKET_TITLES_BATCH_QUERY, api_key, lambda n: n.get("title")
    )


def fetch_my_open(
    keys: list[str] | None = None,
    *,
    api_key: str | None = None,
    states: list[str] | None = None,
) -> list[dict[str, str]] | None:
    if not (os.environ.get(LINEAR_API_KEY_ENV) if api_key is None else api_key):
        return []
    wanted = [k.upper() for k in (keys or []) if k]
    named = [s for s in (states or []) if s]
    variables: dict[str, object] = {}
    if wanted:
        variables["keys"] = wanted
    if named:
        variables["states"] = named
    query = {
        (True, True): _MY_OPEN_STATES_BY_TEAM_QUERY,
        (False, True): _MY_OPEN_STATES_ALL_TEAMS_QUERY,
        (True, False): _MY_OPEN_BY_TEAM_QUERY,
        (False, False): _MY_OPEN_ALL_TEAMS_QUERY,
    }[bool(wanted), bool(named)]
    data = _gql(query, variables, api_key)
    if data is None:
        return None
    return [
        {
            "id": n["identifier"],
            "team": (n.get("team") or {}).get("key") or "",
            "title": n.get("title") or "",
            "state": (n.get("state") or {}).get("name") or "",
            "url": n.get("url") or "",
            "updated_at": n.get("updatedAt") or "",
        }
        for n in (data.get("issues") or {}).get("nodes") or []
        if n.get("identifier")
    ]


def _first(ticket_id, query, api_key):
    parsed = _split_id(ticket_id)
    if not parsed:
        return None
    nodes = _nodes(_gql(query, {"team": parsed[0], "number": parsed[1]}, api_key))
    return nodes[0] if nodes else None


def fetch_ticket_project(ticket_id: str, *, api_key: str | None = None) -> str | None:
    node = _first(ticket_id, _TICKET_PROJECT_QUERY, api_key)
    return ((node or {}).get("project") or {}).get("name") or None


def fetch_viewer_id(*, api_key: str | None = None) -> str | None:
    data = _gql(_VIEWER_QUERY, {}, api_key)
    return ((data or {}).get("viewer") or {}).get("id") or None


def verify_team_keys(
    keys: list[str], *, api_key: str | None = None
) -> list[str] | None:
    wanted = [k for k in keys if k]
    if not wanted:
        return []
    data = _gql(_TEAMS_BY_KEY_QUERY, {"keys": [k.upper() for k in wanted]}, api_key)
    if data is None:
        return None
    known = {str(n.get("key") or "").casefold() for n in _nodes(data, "teams") or []}
    return [k for k in wanted if k.casefold() in known]


def fetch_ticket_meta(ticket_id: str, *, api_key: str | None = None) -> dict | None:
    node = _first(ticket_id, _TICKET_META_QUERY, api_key)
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
    if not team_id:
        return None
    data = _gql(_TEAM_STATES_QUERY, {"id": team_id}, api_key)
    nodes = (((data or {}).get("team") or {}).get("states") or {}).get("nodes")
    if nodes is None:
        return None
    return {n["name"].casefold(): n["id"] for n in nodes if n.get("name") and n.get("id")}


def update_ticket_state(
    issue_uuid: str, state_id: str, *, api_key: str | None = None
) -> bool:
    if not issue_uuid or not state_id:
        return False
    data = _gql(_ISSUE_UPDATE_MUTATION, {"id": issue_uuid, "stateId": state_id}, api_key)
    return bool(((data or {}).get("issueUpdate") or {}).get("success"))
