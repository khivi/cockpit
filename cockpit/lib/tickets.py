from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from . import config as C
from . import github_issues as GH
from . import jira as J
from . import linear as L
from . import trello as T
from .gh import pr_body
from .github_issues import fetch_issues
from .github_issues import fetch_my_open as _github_fetch_my_open
from .github_issues import viewer_login as _github_viewer_login
from .jira import fetch_issue_statuses, fetch_issue_summaries
from .jira import fetch_my_open as _jira_fetch_my_open
from .jira import fetch_myself as _jira_fetch_myself
from .jira import verify_project_keys as _jira_verify_keys
from .linear import fetch_my_open as _linear_fetch_my_open
from .linear import (
    fetch_ticket_project,
    fetch_ticket_states,
    fetch_ticket_titles,
)
from .linear import fetch_viewer_id as _linear_fetch_viewer_id
from .linear import verify_team_keys as _linear_verify_keys
from .trello import (
    fetch_card_board,
    fetch_card_handles,
    fetch_card_labels,
    fetch_card_lists,
)
from .trello import fetch_my_open as _trello_fetch_my_open
from .trello import fetch_myself as _trello_fetch_myself
from .trello import verify_boards as _trello_verify_boards

_STRS = lambda v: isinstance(v, list) and all(isinstance(x, str) for x in v)  # noqa: E731
_FIELD_KINDS: dict[str, tuple[Callable[[object], bool], str]] = {
    "str": (lambda v: isinstance(v, str), "a string"),
    "str_list": (_STRS, "a list of strings"),
    "bool": (lambda v: isinstance(v, bool), "true or false"),
    "str_or_str_list": (
        lambda v: isinstance(v, str) or _STRS(v),
        "a string or a list of strings",
    ),
}
_COMMON_CONFIG_FIELDS = (
    ("close_on_merge", "bool"),
    ("inbox_states", "str_or_str_list"),
    ("mcp_server", "str"),
)
_PROVIDER_CONFIG_FIELDS = {
    "linear": L.CONFIG_FIELDS,
    "github": GH.CONFIG_FIELDS,
    "jira": J.CONFIG_FIELDS,
    "trello": T.CONFIG_FIELDS,
}


def tickets_field_errors(block: dict, provider_name: str) -> list[str]:
    allowed = dict(
        _COMMON_CONFIG_FIELDS + _PROVIDER_CONFIG_FIELDS.get(provider_name, ())
    )
    errors = []
    for key, val in block.items():
        if key == "provider":
            continue
        kind = allowed.get(key)
        if kind is None:
            names = ", ".join(sorted(allowed)) or "(none)"
            errors.append(
                f"tickets has an unknown field {key!r} for provider "
                f"{provider_name!r} (allowed: {names})."
            )
            continue
        check, desc = _FIELD_KINDS[kind]
        if val is not None and not check(val):
            errors.append(f"tickets.{key} must be {desc}, got {val!r}.")
    return errors


@dataclass(frozen=True)
class TicketProvider:
    """Strategy per tracker. `fetch_my_open` returns None when the tracker could
    not be asked and [] when it answered with nothing; `narrow_repos` never
    narrows to zero."""

    name: str
    dev_done_value: Callable[[dict, dict | None], str]
    parse_footers: Callable[[str, str], list[str]]
    fetch_states: Callable[..., dict[str, str | None]]
    fetch_titles: Callable[..., dict[str, str | None]]
    narrow_repos: Callable[[str, list[dict], dict], list[dict]]
    ticket_url: Callable[..., str | None]
    inbox_scopes: Callable[[dict, dict | None], list[str]]
    done_values: Callable[[dict, dict | None], list[str]]
    fetch_my_open: Callable[..., list[dict[str, str]] | None]
    credential_envs: Callable[[dict, dict | None], list[str]]
    whoami: Callable[..., str | None]
    verify_scopes: Callable[..., list[str] | None]


def _gh_issues(ids: list[str], repo_nwo: str, repo_dir: str) -> dict[str, dict | None]:
    return fetch_issues(ids, repo_nwo=repo_nwo, repo_dir=repo_dir)


def _github_fetch_states(
    ids: list[str],
    *,
    repo_nwo: str,
    repo_dir: str,
    cfg: dict,
    repo_entry: dict | None = None,
) -> dict[str, str | None]:
    label = C.github_dev_done(cfg, repo_entry)
    return {
        ref: label
        if issue and label.casefold() in (issue.get("labels") or [])
        else (issue or {}).get("state")
        for ref, issue in _gh_issues(ids, repo_nwo, repo_dir).items()
    }


def _github_fetch_titles(
    ids: list[str],
    *,
    repo_nwo: str,
    repo_dir: str,
    cfg: dict,
    repo_entry: dict | None = None,
) -> dict[str, str | None]:
    return {
        r: (i or {}).get("title")
        for r, i in _gh_issues(ids, repo_nwo, repo_dir).items()
    }


def _footer_url(
    parse: Callable[[str], list[tuple[str, str]]],
    ref: str,
    *,
    repo_dir: str | None,
    pr_number: int | None,
    body: str | None,
) -> str | None:
    if body is None:
        if not repo_dir or not pr_number:
            return None
        body = pr_body(Path(repo_dir), pr_number)
    url = dict(parse(body)).get(ref)
    if not url:
        return None
    try:
        return url if urlsplit(url).scheme.lower() in ("http", "https") else None
    except ValueError:
        return None


def _url_fn(
    parse: Callable[[str], list[tuple[str, str]]],
    norm: Callable[[str], str] = str.upper,
) -> Callable[..., str | None]:
    def ticket_url(ref, *, repo_nwo=None, repo_dir=None, pr_number=None, body=None):
        return _footer_url(
            parse, norm(ref), repo_dir=repo_dir, pr_number=pr_number, body=body
        )

    return ticket_url


def _site(cfg: dict, repo_entry: dict | None) -> dict[str, str] | None:
    site, email = C.jira_site_url(cfg, repo_entry), C.jira_email(cfg, repo_entry)
    return (
        {"site_url": site, "email": email, "token": C.jira_api_token(cfg, repo_entry)}
        if site and email
        else None
    )


def _jira_fetch(
    get: Callable[[], Callable[..., dict[str, str | None]]],
) -> Callable[..., dict[str, str | None]]:
    def fetch(ids, *, cfg, repo_entry=None, **_):
        kw = _site(cfg, repo_entry)
        return get()(ids, **kw) if kw else {i: None for i in ids}

    return fetch


_linear_ticket_url = _url_fn(L.parse_linear_footer_links)
_jira_fetch_states = _jira_fetch(lambda: fetch_issue_statuses)


def _trello_creds(cfg: dict, repo: dict | None) -> dict[str, str]:
    return {"key": C.trello_api_key(cfg, repo), "token": C.trello_api_token(cfg, repo)}


def _linear_key(cfg: dict, repo: dict | None) -> dict[str, str]:
    return {"api_key": C.linear_api_key(cfg, repo)}


def _fetch(
    get: Callable[[], Callable[..., dict[str, str | None]]],
    creds: Callable[[dict, dict | None], dict[str, str]],
) -> Callable[..., dict[str, str | None]]:
    return lambda ids, *, cfg, repo_entry=None, **_: get()(
        ids, **creds(cfg, repo_entry)
    )


def _keys_scope(cfg: dict, repo_entry: dict | None = None) -> list[str]:
    return [str(k) for k in C.linear_team_keys(cfg, repo_entry) if k]


def _empty(cfg: dict, repo_entry: dict | None = None) -> list[str]:
    return []


def _done_values(
    dev: Callable[[dict, dict | None], str],
    merge: Callable[[dict, dict | None], str],
) -> Callable[[dict, dict | None], list[str]]:
    def resolve(cfg: dict, repo: dict | None = None) -> list[str]:
        return [v for v in (dev(cfg, repo), merge(cfg, repo)) if v]

    return resolve


def _linear_my_open(
    scopes: list[str],
    *,
    nwos: list[str] | None = None,
    cfg: dict,
    repo_entry: dict | None = None,
    states: list[str] | None = None,
) -> list[dict[str, str]] | None:
    return _linear_fetch_my_open(
        scopes, api_key=C.linear_api_key(cfg, repo_entry), states=states
    )


def _jira_my_open(
    scopes: list[str],
    *,
    nwos: list[str] | None = None,
    cfg: dict,
    repo_entry: dict | None = None,
    states: list[str] | None = None,
) -> list[dict[str, str]] | None:
    kw = _site(cfg, repo_entry)
    return _jira_fetch_my_open(scopes, states=states, **kw) if kw else []


def _github_my_open(
    scopes: list[str],
    *,
    nwos: list[str] | None = None,
    cfg: dict,
    repo_entry: dict | None = None,
    states: list[str] | None = None,
) -> list[dict[str, str]] | None:
    return _github_fetch_my_open(nwos or [])


def _trello_my_open(
    scopes: list[str],
    *,
    nwos: list[str] | None = None,
    cfg: dict,
    repo_entry: dict | None = None,
    states: list[str] | None = None,
) -> list[dict[str, str]] | None:
    if not scopes:
        return []
    cards = _trello_fetch_my_open(scopes, **_trello_creds(cfg, repo_entry))
    if cards is None or not states:
        return cards
    wanted = {s.casefold() for s in states}
    return [c for c in cards if str(c.get("state") or "").casefold() in wanted]


def _linear_whoami(
    cfg: dict, repo_entry: dict | None = None, repo_dir: str | None = None
) -> str | None:
    return _linear_fetch_viewer_id(**_linear_key(cfg, repo_entry))


def _jira_whoami(
    cfg: dict, repo_entry: dict | None = None, repo_dir: str | None = None
) -> str | None:
    kw = _site(cfg, repo_entry)
    return _jira_fetch_myself(**kw) if kw else None


def _trello_whoami(
    cfg: dict, repo_entry: dict | None = None, repo_dir: str | None = None
) -> str | None:
    return _trello_fetch_myself(**_trello_creds(cfg, repo_entry))


def _github_whoami(
    cfg: dict, repo_entry: dict | None = None, repo_dir: str | None = None
) -> str | None:
    return _github_viewer_login(repo_dir=repo_dir)


def _linear_verify(
    scopes: list[str], *, cfg: dict, repo_entry: dict | None = None
) -> list[str] | None:
    return _linear_verify_keys(scopes, **_linear_key(cfg, repo_entry))


def _jira_verify(
    scopes: list[str], *, cfg: dict, repo_entry: dict | None = None
) -> list[str] | None:
    kw = _site(cfg, repo_entry)
    return _jira_verify_keys(scopes, **kw) if kw else None


def _trello_verify(
    scopes: list[str], *, cfg: dict, repo_entry: dict | None = None
) -> list[str] | None:
    return _trello_verify_boards(scopes, **_trello_creds(cfg, repo_entry))


def _no_verify(
    scopes: list[str], *, cfg: dict, repo_entry: dict | None = None
) -> list[str] | None:
    return []


def _no_narrow(ref: str, candidates: list[dict], cfg: dict) -> list[dict]:
    return candidates


def _linear_narrow_repos(ref: str, candidates: list[dict], cfg: dict) -> list[dict]:
    """Groups candidates by resolved credential: a team key is workspace-scoped."""
    by_env: dict[str, list[dict]] = {}
    for repo in candidates:
        if C.linear_project(cfg, repo):
            by_env.setdefault(C.linear_token_env(cfg, repo), []).append(repo)
    for group in by_env.values():
        key = C.linear_api_key(cfg, group[0])
        project = key and fetch_ticket_project(ref, api_key=key)
        if project:
            hit = [
                r
                for r in group
                if (C.linear_project(cfg, r) or "").casefold() == project.casefold()
            ]
            if hit:
                return hit
    return candidates


def _trello_narrow_repos(ref: str, candidates: list[dict], cfg: dict) -> list[dict]:
    """Board, then label; groups by credential pair since boards are account-scoped."""
    short = T.card_short_link(ref) or ref
    by_creds: dict[tuple[str, str], list[dict]] = {}
    for repo in candidates:
        if C.trello_boards(cfg, repo):
            pair = (C.trello_key_env(cfg, repo), C.trello_token_env(cfg, repo))
            by_creds.setdefault(pair, []).append(repo)
    for group in by_creds.values():
        creds = _trello_creds(cfg, group[0])
        if not creds["key"] or not creds["token"]:
            continue
        board = fetch_card_board(short, **creds)
        if not board:
            continue
        hit = [
            r
            for r in group
            if board.casefold() in {b.casefold() for b in C.trello_boards(cfg, r)}
        ]
        if hit:
            return _narrow_by_label(short, hit, cfg, creds)
    return candidates


def _narrow_by_label(
    short: str, hit: list[dict], cfg: dict, creds: dict[str, str]
) -> list[dict]:
    if len(hit) < 2 or not any(C.trello_labels(cfg, r) for r in hit):
        return hit
    labels = fetch_card_labels(short, **creds)
    if labels is None:
        return hit
    carried = {lb.casefold() for lb in labels}
    claimed = [
        r for r in hit if carried & {lb.casefold() for lb in C.trello_labels(cfg, r)}
    ]
    return claimed or [r for r in hit if not C.trello_labels(cfg, r)] or hit


LINEAR = TicketProvider(
    name="linear",
    dev_done_value=C.linear_dev_done,
    parse_footers=lambda body, _n: L.parse_linear_footers(body),
    fetch_states=_fetch(lambda: fetch_ticket_states, _linear_key),
    fetch_titles=_fetch(lambda: fetch_ticket_titles, _linear_key),
    narrow_repos=_linear_narrow_repos,
    ticket_url=_linear_ticket_url,
    inbox_scopes=_keys_scope,
    done_values=_done_values(C.linear_dev_done, C.linear_merge_done),
    fetch_my_open=_linear_my_open,
    credential_envs=lambda cfg, repo: [C.linear_token_env(cfg, repo)],
    whoami=_linear_whoami,
    verify_scopes=_linear_verify,
)
JIRA = TicketProvider(
    name="jira",
    dev_done_value=C.jira_dev_done,
    parse_footers=lambda body, _n: J.parse_jira_footers(body),
    fetch_states=_jira_fetch_states,
    fetch_titles=_jira_fetch(lambda: fetch_issue_summaries),
    narrow_repos=_no_narrow,
    ticket_url=_url_fn(J.parse_jira_footer_links),
    inbox_scopes=_keys_scope,
    done_values=_done_values(C.jira_dev_done, C.jira_merge_done),
    fetch_my_open=_jira_my_open,
    credential_envs=lambda cfg, repo: [C.jira_token_env(cfg, repo)],
    whoami=_jira_whoami,
    verify_scopes=_jira_verify,
)
GITHUB = TicketProvider(
    name="github",
    dev_done_value=C.github_dev_done,
    parse_footers=GH.parse_github_issue_refs,
    fetch_states=_github_fetch_states,
    fetch_titles=_github_fetch_titles,
    narrow_repos=_no_narrow,
    ticket_url=lambda ref, *, repo_nwo=None, **_: GH.issue_url(ref, repo_nwo),
    inbox_scopes=_empty,
    done_values=_empty,
    fetch_my_open=_github_my_open,
    credential_envs=lambda _c, _r: [],
    whoami=_github_whoami,
    verify_scopes=_no_verify,
)
TRELLO = TicketProvider(
    name="trello",
    dev_done_value=C.trello_dev_done,
    parse_footers=lambda body, _n: T.parse_trello_footers(body),
    fetch_states=_fetch(lambda: fetch_card_lists, _trello_creds),
    fetch_titles=_fetch(lambda: fetch_card_handles, _trello_creds),
    narrow_repos=_trello_narrow_repos,
    ticket_url=_url_fn(T.parse_trello_footer_links, str),
    inbox_scopes=lambda cfg, repo: C.trello_boards(cfg, repo),
    done_values=_done_values(C.trello_dev_done, C.trello_merge_done),
    fetch_my_open=_trello_my_open,
    credential_envs=lambda cfg, repo: [
        C.trello_key_env(cfg, repo),
        C.trello_token_env(cfg, repo),
    ],
    whoami=_trello_whoami,
    verify_scopes=_trello_verify,
)
_PROVIDERS = {p.name: p for p in (LINEAR, GITHUB, JIRA, TRELLO)}


def provider_for(
    cfg: dict | None = None, repo_entry: dict | None = None
) -> TicketProvider | None:
    return _PROVIDERS.get(C.repo_tickets(cfg, repo_entry))
