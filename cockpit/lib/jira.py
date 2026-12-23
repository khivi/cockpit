"""Jira ticket helpers — the `tickets: jira` provider.

The Jira analog of `lib.linear`. Same contract: every call degrades to
None/False/empty — never raises — on a missing token, an unset site/email, a
timeout, or an API error, so a flaky Jira can't stall the reconcile.

Like Linear, the issue *body* (summary, description) is fetched by Claude via the
Atlassian/Jira MCP on a spawned worktree's first turn — the daemon can't reach an
MCP. But the daemon *does* make direct REST calls (Jira Cloud REST API v3):

  * read-only — `fetch_issue_statuses` (the `devdone=` pill), plus `fetch_myself`
    / `fetch_issue_meta` (the merge-transition eligibility checks);
  * the one *write* — `transition_issue`, reached only by the opt-in
    `close_on_merge` path in the slow tick (`cycle._transition_merged_jira`); the
    *policy* (which issue, when) lives there, this module just performs the call.

Auth is HTTP Basic with `email:token`: the secret token comes from the env var
named by `tickets.token_env` (default `JIRA_API_TOKEN`, also the fallback when a
caller passes no `token=`), the non-secret `site_url` + `email` from the
`tickets` config block (see the `config.jira_*` readers). The token is sent in
the `Authorization` header and never logged.
"""

from __future__ import annotations

import base64
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request

# An env var *name*, not a secret value - config carries names only.
JIRA_API_TOKEN_ENV = "JIRA_API_TOKEN"  # noqa: S105

# The Jira-specific fields the `tickets` config block accepts, as `(name, kind)`
# (kind resolved to a validator in `tickets.py`). The provider owns its own
# config surface; this *specification* drives preflight validation (common fields
# like `provider`/`close_on_merge` are added by `tickets.py`). Keep in sync with
# the Jira readers in `config.py` (`jira_site_url`, `jira_email`,
# `jira_dev_done`, `jira_merge_done`).
# `token_env` names the env var the token is read from (default
# `JIRA_API_TOKEN`) — never the token itself. Trello declares a `token_env` too;
# `tickets.py` composes per *active* provider, so the shared name is fine.
# `keys` is the same field Linear declares, and means the same thing: the
# identifier prefixes that route `PROJ-123` to this repo. A Jira *project* key IS
# the identifier prefix — the analogue of a Linear *team*, not of a Linear
# project — so Jira wants `keys`, and has no `project` field / no `narrow_repos`.
CONFIG_FIELDS: tuple[tuple[str, str], ...] = (
    ("keys", "str_list"),
    ("site_url", "str"),
    ("email", "str"),
    ("dev_done", "str"),
    ("merge_done", "str"),
    ("token_env", "str"),
)

# A Jira issue key: a project key (a letter then alphanumerics) joined to an
# issue number by `-` (`PROJ-123`, `R2D2-7`).
_KEY = r"[A-Za-z][A-Za-z0-9]*-[0-9]+"

# The issue URL you actually have in the clipboard when you reach for
# `cockpit new` / the TUI's `n` — the Jira analog of `linear.LINEAR_ISSUE_URL_RE`,
# and classified into the same `linear` mode (see `tickets.detect_source`: a Jira
# key and a Linear id share a shape, and the active provider picks the prompt).
# Both Jira Cloud link shapes: the `/browse/PROJ-123` permalink and the
# `/jira/software/[c/]projects/PROJ/issues/PROJ-123` board deep link. The key is
# positional here, so `_KEY`'s full generality applies with no ambiguity — this
# is the one route by which a key that `LINEAR_RE_CI` can't match (digits in the
# prefix, or >6 letters) still classifies as a ticket rather than a branch.
JIRA_ISSUE_URL_RE = re.compile(
    rf"https?://[^/]+/(?:browse/|jira/(?:[^/]+/)*issues/)({_KEY})", re.IGNORECASE
)

# A PR *delivers* a Jira issue only via the explicit `Jira: [PROJ-123](url)`
# footer (mirrors Linear's strict, line-anchored delivery footer) — NOT a bare
# branch-slug mention, which would catch predecessor / follow-up issues the PR
# doesn't deliver. Case-insensitive; `parse_jira_footers` uppercases captures to
# the canonical `PROJ-123` form so display, dedup, and REST lookups stay stable.
JIRA_FOOTER_RE = re.compile(rf"^Jira:\s*\[({_KEY})\]", re.MULTILINE | re.IGNORECASE)
# Same footer, capturing the markdown link target so the TUI can open the exact
# issue URL out of the PR body (uniform with Linear — see `tickets._jira_ticket_url`).
JIRA_FOOTER_LINK_RE = re.compile(
    rf"^Jira:\s*\[({_KEY})\]\((\S+?)\)", re.MULTILINE | re.IGNORECASE
)

# Bound each REST call so a hung Jira can't stall the slow tick (degrades to
# None, exactly like a Linear GraphQL timeout).
_TIMEOUT_SECONDS = 10


def parse_jira_footers(body: str) -> list[str]:
    """Return the de-duplicated, order-preserving issue keys declared in `body`'s
    `Jira: [PROJ-123](url)` footer line(s) — the strict set the PR delivers. Keys
    are uppercased to the canonical `PROJ-123` form (the footer match is
    case-insensitive). Empty when `body` is falsy or has no footer — the Jira
    analog of `linear.parse_linear_footers`.
    """
    if not body:
        return []
    return list(dict.fromkeys(key.upper() for key in JIRA_FOOTER_RE.findall(body)))


def parse_jira_footer_links(body: str) -> list[tuple[str, str]]:
    """`(key, url)` pairs from `body`'s `Jira: [PROJ-123](url)` footer(s),
    de-duplicated by key, order-preserving. Keys uppercased to canonical form so
    they key the same as `parse_jira_footers`. Empty when `body` is falsy or
    carries no footer link.
    """
    if not body:
        return []
    seen: set[str] = set()
    out: list[tuple[str, str]] = []
    for key, url in JIRA_FOOTER_LINK_RE.findall(body):
        key = key.upper()
        if key not in seen:
            seen.add(key)
            out.append((key, url))
    return out


def _auth_header(email: str, token: str) -> str:
    """The HTTP Basic `Authorization` header value for `email:token`."""
    return "Basic " + base64.b64encode(f"{email}:{token}".encode()).decode()


def _creds(email: str | None, token: str | None) -> tuple[str, str] | None:
    """`(email, token)` with `token` defaulting to `$JIRA_API_TOKEN` only when None
    (an empty string is a resolved "no credential", never replaced), or None
    when either is missing — the "feature is off" short-circuit before any call.
    """
    if token is None:
        token = os.environ.get(JIRA_API_TOKEN_ENV)
    if not email or not token:
        return None
    return email, token


def _request(
    method: str,
    url: str,
    *,
    email: str,
    token: str,
    payload: dict | None = None,
) -> dict | None:
    """Make one Jira REST call and return parsed JSON (or `{}` for an empty body,
    e.g. a 204 from a transition POST), or None on any failure.

    Mirrors `linear._post_graphql`'s degrade-never-raise contract: a network
    error, timeout, non-2xx, or unparsable body all collapse to None. The token
    authenticates in the `Authorization` header and is never logged.
    """
    data = json.dumps(payload).encode() if payload is not None else None
    # `url` comes from the user's own `tickets.site_url`, not attacker input.
    req = urllib.request.Request(  # noqa: S310
        url,
        data=data,
        headers={
            "Authorization": _auth_header(email, token),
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
        data_out: dict = json.loads(text)
    except ValueError:
        return None
    return data_out


def _base(site_url: str) -> str:
    """The REST base, trailing slash stripped (`config.jira_site_url` already
    strips it; this is the defensive belt so `…/atlassian.net/` can't yield a
    `//rest` 404)."""
    return site_url.rstrip("/")


def fetch_issue_statuses(
    keys: list[str], *, site_url: str, email: str, token: str | None = None
) -> dict[str, str | None]:
    """`{key: status_name_or_None}` for every key — drives the `devdone=` pill.

    One `GET /issue/{key}?fields=status` per distinct key; a single failure is
    isolated to its own key (stays None). Every input key appears in the result.
    None on unset creds/site. Never raises.

    ponytail: per-key, not a JQL batch — a PR delivers a handful of issues at
    most. Switch to `/search?jql=key in (…)` if a repo ever delivers dozens.
    """
    out: dict[str, str | None] = {k: None for k in keys}
    creds = _creds(email, token)
    if not creds or not site_url:
        return out
    em, tok = creds
    base = _base(site_url)
    for key in out:
        data = _request(
            "GET", f"{base}/rest/api/3/issue/{key}?fields=status", email=em, token=tok
        )
        status = (((data or {}).get("fields") or {}).get("status") or {}).get("name")
        out[key] = status or None
    return out


def fetch_issue_summaries(
    keys: list[str], *, site_url: str, email: str, token: str | None = None
) -> dict[str, str | None]:
    """`{key: summary_or_None}` for every key — the human title for the PR-cache
    enrichment. Same per-key `GET /issue/{key}?fields=summary` shape and error
    isolation as `fetch_issue_statuses`. None on unset creds/site. Never raises.
    """
    out: dict[str, str | None] = {k: None for k in keys}
    creds = _creds(email, token)
    if not creds or not site_url:
        return out
    em, tok = creds
    base = _base(site_url)
    for key in out:
        data = _request(
            "GET", f"{base}/rest/api/3/issue/{key}?fields=summary", email=em, token=tok
        )
        summary = ((data or {}).get("fields") or {}).get("summary")
        out[key] = summary or None
    return out


def _my_open_jql(keys: list[str] | None, *, only_states: bool = False) -> str:
    """The JQL for "assigned to me, not finished", optionally scoped to `keys`.

    `statusCategory != Done` is the Jira analogue of Linear's state-*type* filter
    and is chosen for the same reason: a site renames its statuses freely, but the
    three status *categories* are Jira's own fixed vocabulary. It keeps To Do and
    In Progress and drops Done. Jira has no backlog category, so unlike Linear
    there is nothing further to exclude.

    An empty/None `keys` drops the project clause — the analogue of Linear's
    unfiltered variant, since `project in ()` is a JQL syntax error rather than a
    match-everything.

    An `only_states` caller (`tickets.inbox_states`) drops the statusCategory
    clause — an explicitly listed status is wanted even in the Done category —
    and the name match itself happens client-side, casefolded, in
    `fetch_my_open`; JQL string comparison can't promise casefold, and unlike
    Linear the rows still arrive to filter.
    """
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
    """Every issue assigned to the authenticated user that isn't Done, newest
    first — the Jira half of the ticket inbox.

    One JQL search per Jira *site*, not per project and not per repo: the caller
    passes the union of `tickets.keys` across the repos sharing this credential.

    A non-empty `states` (`tickets.inbox_states`) replaces the not-Done filter:
    the JQL keeps only the assignee and project clauses and the returned issues
    are narrowed to the listed status names, casefolded, client-side.

    Each item is `{"id", "team", "title", "state", "url", "updated_at"}`, all
    strings (a missing field becomes ""), normalized to the shape every
    provider's `fetch_my_open` returns.

    `None` means the site could not be asked (API failure); `[]` means it
    answered with nothing, which unset creds/site also yield since the feature is
    then deterministically off rather than transiently unreachable. Never raises.
    """
    creds = _creds(email, token)
    if not creds or not site_url:
        return []
    em, tok = creds
    base = _base(site_url)
    named = {s.casefold() for s in (states or []) if s}
    query = urllib.parse.urlencode(
        {
            "jql": _my_open_jql(keys, only_states=bool(named)),
            "fields": "summary,status,updated",
            "maxResults": "100",
        }
    )
    data = _request("GET", f"{base}/rest/api/3/search/jql?{query}", email=em, token=tok)
    if data is None:
        return None
    out: list[dict[str, str]] = []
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
    """The authenticated user's Jira `accountId`, or None — the "only transition
    my own issues" gate (the Jira analog of `linear.fetch_viewer_id`). None on
    unset creds/site or any API failure, so the caller transitions nothing
    (fail-safe: never touch an issue we can't confirm is ours).
    """
    creds = _creds(email, token)
    if not creds or not site_url:
        return None
    em, tok = creds
    data = _request("GET", f"{_base(site_url)}/rest/api/3/myself", email=em, token=tok)
    return (data or {}).get("accountId") or None


def verify_project_keys(
    keys: list[str], *, site_url: str, email: str, token: str | None = None
) -> list[str] | None:
    """Which of `keys` this site has a project for, or None when it couldn't be
    asked.

    A `GET /project/{key}` per declared key rather than a `project/search` page:
    the answer is then exact and cannot be truncated by pagination into a false
    "that project doesn't exist", and `tickets.keys` holds a handful at most.
    Returned in the caller's spelling; `[]` means the site recognised none.

    A single key's failure is indistinguishable from a 404 here, so an
    unreachable site reads as "no project" — which is why the caller pairs this
    with `fetch_myself` and reports the connection separately.
    """
    wanted = [k for k in keys if k]
    if not wanted:
        return []
    creds = _creds(email, token)
    if not creds or not site_url:
        return None
    em, tok = creds
    base = _base(site_url)
    return [
        k
        for k in wanted
        if _request(
            "GET",
            f"{base}/rest/api/3/project/{urllib.parse.quote(k)}",
            email=em,
            token=tok,
        )
    ]


def fetch_issue_meta(
    key: str, *, site_url: str, email: str, token: str | None = None
) -> dict | None:
    """`{"status": <name>, "assignee_id": <accountId|None>}` for `key`, or None.

    `status` is the live status name (compared against the merge target);
    `assignee_id` drives the only-mine gate. None — never raises — on unset
    creds/site, a missing key, or any API failure.
    """
    creds = _creds(email, token)
    if not creds or not site_url or not key:
        return None
    em, tok = creds
    data = _request(
        "GET",
        f"{_base(site_url)}/rest/api/3/issue/{key}?fields=status,assignee",
        email=em,
        token=tok,
    )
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
    """Move issue `key` to the workflow status named `target_status` (matched
    case-insensitively). The module's one *write*.

    Jira moves issues via *transitions*, not a direct status set: this GETs the
    issue's available transitions, picks the one whose target status name
    matches, then POSTs it. True iff the transition fired; False on unset
    creds/site, no matching transition available, or any API failure. Never
    raises. The caller (`cycle._transition_merged_jira`) owns the policy of
    *whether* to call this.
    """
    creds = _creds(email, token)
    if not creds or not site_url or not key or not target_status:
        return False
    em, tok = creds
    base = _base(site_url)
    data = _request(
        "GET", f"{base}/rest/api/3/issue/{key}/transitions", email=em, token=tok
    )
    target_cf = target_status.casefold()
    transition_id: str | None = None
    for tr in (data or {}).get("transitions") or []:
        to_name = (tr.get("to") or {}).get("name") or ""
        if to_name.casefold() == target_cf:
            transition_id = tr.get("id")
            break
    if not transition_id:
        return False
    res = _request(
        "POST",
        f"{base}/rest/api/3/issue/{key}/transitions",
        email=em,
        token=tok,
        payload={"transition": {"id": transition_id}},
    )
    return res is not None
