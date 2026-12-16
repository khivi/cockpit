"""Maps the `tickets` provider enum (none|linear|github|jira|trello) onto per-provider strategies."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from . import config as C
from .gh import pr_body
from .github_issues import CONFIG_FIELDS as _GH_FIELDS
from .github_issues import fetch_issues, issue_url, parse_github_issue_refs
from .github_issues import fetch_my_open as _gh_my_open
from .github_issues import viewer_login as _gh_viewer
from .jira import CONFIG_FIELDS as _JIRA_FIELDS
from .jira import (
    fetch_issue_statuses,
    fetch_issue_summaries,
    parse_jira_footer_links,
    parse_jira_footers,
)
from .jira import fetch_my_open as _jira_my_open
from .jira import fetch_myself as _jira_myself
from .jira import verify_project_keys as _jira_verify
from .linear import CONFIG_FIELDS as _LIN_FIELDS
from .linear import (
    fetch_ticket_project,
    fetch_ticket_states,
    fetch_ticket_titles,
    parse_linear_footer_links,
    parse_linear_footers,
)
from .linear import fetch_my_open as _lin_my_open
from .linear import fetch_viewer_id as _lin_viewer
from .linear import verify_team_keys as _lin_verify
from .trello import CONFIG_FIELDS as _TRELLO_FIELDS
from .trello import (
    card_short_link,
    fetch_card_board,
    fetch_card_handles,
    fetch_card_labels,
    fetch_card_lists,
    parse_trello_footer_links,
    parse_trello_footers,
)
from .trello import fetch_my_open as _trello_my_open
from .trello import fetch_myself as _trello_myself
from .trello import verify_boards as _trello_verify

_STRS = lambda v: isinstance(v, list) and all(isinstance(x, str) for x in v)  # noqa: E731
_FIELD_KINDS: dict[str, tuple[Callable[[object], bool], str]] = {
    "str": (lambda v: isinstance(v, str), "a string"),
    "str_list": (_STRS, "a list of strings"),
    "bool": (lambda v: isinstance(v, bool), "true or false"),
    "str_or_str_list": (lambda v: isinstance(v, str) or _STRS(v), "a string or a list of strings"),
}
_COMMON_FIELDS = (("close_on_merge", "bool"), ("inbox_states", "str_or_str_list"), ("mcp_server", "str"))
_PROVIDER_FIELDS = {
    "linear": _LIN_FIELDS,
    "github": _GH_FIELDS,
    "jira": _JIRA_FIELDS,
    "trello": _TRELLO_FIELDS,
}


def tickets_field_errors(block: dict, provider_name: str) -> list[str]:
    allowed = dict(_COMMON_FIELDS + _PROVIDER_FIELDS.get(provider_name, ()))
    errors: list[str] = []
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
    """Strategy bundle. Every callable takes (cfg, repo_entry) unless noted; see the factories below.

    fetch_my_open returns None when the tracker could not be asked and [] when it answered empty.
    narrow_repos only runs after a cheap match was ambiguous and never narrows to zero.
    """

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


def _footer_url_fn(parse, norm=str.upper):
    def url(ref, *, repo_nwo=None, repo_dir=None, pr_number=None, body=None):
        if body is None:
            if not repo_dir or not pr_number:
                return None
            body = pr_body(Path(repo_dir), pr_number)
        link = dict(parse(body)).get(norm(ref))
        if not link:
            return None
        try:
            return link if urlsplit(link).scheme.lower() in ("http", "https") else None
        except ValueError:
            return None

    return url


def _jira_site(cfg, repo):
    site, email = C.jira_site_url(cfg, repo), C.jira_email(cfg, repo)
    return (site, email) if site and email else None


def _gh_states(ids, *, repo_nwo, repo_dir, cfg, repo_entry=None):
    label = C.github_dev_done(cfg, repo_entry)
    issues = fetch_issues(ids, repo_nwo=repo_nwo, repo_dir=repo_dir)
    return {
        ref: label if i and label.casefold() in (i.get("labels") or []) else (i or {}).get("state")
        for ref, i in issues.items()
    }


def _gh_titles(ids, *, repo_nwo, repo_dir, cfg, repo_entry=None):
    return {r: (i or {}).get("title") for r, i in fetch_issues(ids, repo_nwo=repo_nwo, repo_dir=repo_dir).items()}


def _jira_fetch(fn):
    def fetch(ids, *, repo_nwo, repo_dir, cfg, repo_entry=None):
        s = _jira_site(cfg, repo_entry)
        if not s:
            return {i: None for i in ids}
        return fn(ids, site_url=s[0], email=s[1], token=C.jira_api_token(cfg, repo_entry))

    return fetch


def _trello_fetch(fn):
    def fetch(ids, *, repo_nwo, repo_dir, cfg, repo_entry=None):
        return fn(ids, key=C.trello_api_key(cfg, repo_entry), token=C.trello_api_token(cfg, repo_entry))

    return fetch


def _done(dev, merge):
    return lambda cfg, repo=None: [v for v in (dev(cfg, repo), merge(cfg, repo)) if v]


def _keys_scope(cfg, repo=None):
    return [str(k) for k in C.linear_team_keys(cfg, repo) if k]


def _my_open_linear(scopes, *, nwos=None, cfg, repo_entry=None, states=None):
    return _lin_my_open(scopes, api_key=C.linear_api_key(cfg, repo_entry), states=states)


def _my_open_jira(scopes, *, nwos=None, cfg, repo_entry=None, states=None):
    s = _jira_site(cfg, repo_entry)
    if not s:
        return []
    return _jira_my_open(
        scopes, site_url=s[0], email=s[1], token=C.jira_api_token(cfg, repo_entry), states=states
    )


def _my_open_github(scopes, *, nwos=None, cfg, repo_entry=None, states=None):
    return _gh_my_open(nwos or [])


def _my_open_trello(scopes, *, nwos=None, cfg, repo_entry=None, states=None):
    # No declared board means off, not "everything": a Trello account spans unrelated boards.
    if not scopes:
        return []
    cards = _trello_my_open(
        scopes, key=C.trello_api_key(cfg, repo_entry), token=C.trello_api_token(cfg, repo_entry)
    )
    if cards is None or not states:
        return cards
    wanted = {s.casefold() for s in states}
    return [c for c in cards if str(c.get("state") or "").casefold() in wanted]


def _whoami_linear(cfg, repo_entry=None, repo_dir=None):
    return _lin_viewer(api_key=C.linear_api_key(cfg, repo_entry))


def _whoami_jira(cfg, repo_entry=None, repo_dir=None):
    s = _jira_site(cfg, repo_entry)
    return _jira_myself(site_url=s[0], email=s[1], token=C.jira_api_token(cfg, repo_entry)) if s else None


def _whoami_trello(cfg, repo_entry=None, repo_dir=None):
    return _trello_myself(key=C.trello_api_key(cfg, repo_entry), token=C.trello_api_token(cfg, repo_entry))


def _whoami_github(cfg, repo_entry=None, repo_dir=None):
    return _gh_viewer(repo_dir=repo_dir)


def _verify_linear(scopes, *, cfg, repo_entry=None):
    return _lin_verify(scopes, api_key=C.linear_api_key(cfg, repo_entry))


def _verify_jira(scopes, *, cfg, repo_entry=None):
    s = _jira_site(cfg, repo_entry)
    if not s:
        return None
    return _jira_verify(scopes, site_url=s[0], email=s[1], token=C.jira_api_token(cfg, repo_entry))


def _verify_trello(scopes, *, cfg, repo_entry=None):
    return _trello_verify(scopes, key=C.trello_api_key(cfg, repo_entry), token=C.trello_api_token(cfg, repo_entry))


def _no_narrow(ref, candidates, cfg):
    return candidates


def _linear_narrow(ref: str, candidates: list[dict], cfg: dict) -> list[dict]:
    # Grouped by resolved credential: a team key is workspace-scoped, so asking the wrong workspace
    # about an identifier would answer about a different issue.
    groups: dict[str, list[dict]] = {}
    for repo in candidates:
        if C.linear_project(cfg, repo):
            groups.setdefault(C.linear_token_env(cfg, repo), []).append(repo)
    for group in groups.values():
        key = C.linear_api_key(cfg, group[0])
        project = fetch_ticket_project(ref, api_key=key) if key else None
        if project:
            hit = [r for r in group if (C.linear_project(cfg, r) or "").casefold() == project.casefold()]
            if hit:
                return hit
    return candidates


def _narrow_by_label(short, hit, cfg, *, key, token):
    if len(hit) < 2 or not any(C.trello_labels(cfg, r) for r in hit):
        return hit
    labels = fetch_card_labels(short, key=key, token=token)
    if labels is None:
        return hit
    carried = {x.casefold() for x in labels}
    claimed = [r for r in hit if carried & {x.casefold() for x in C.trello_labels(cfg, r)}]
    # An unlabelled repo is the board's default and takes cards no label claims.
    return claimed or [r for r in hit if not C.trello_labels(cfg, r)] or hit


def _trello_narrow(ref: str, candidates: list[dict], cfg: dict) -> list[dict]:
    short = card_short_link(ref) or ref
    groups: dict[tuple[str, str], list[dict]] = {}
    for repo in candidates:
        if C.trello_boards(cfg, repo):
            groups.setdefault((C.trello_key_env(cfg, repo), C.trello_token_env(cfg, repo)), []).append(repo)
    for group in groups.values():
        key, token = C.trello_api_key(cfg, group[0]), C.trello_api_token(cfg, group[0])
        if not key or not token:
            continue
        board = fetch_card_board(short, key=key, token=token)
        if not board:
            continue
        hit = [r for r in group if board.casefold() in {b.casefold() for b in C.trello_boards(cfg, r)}]
        if hit:
            return _narrow_by_label(short, hit, cfg, key=key, token=token)
    return candidates


def _github_url(ref, *, repo_nwo=None, repo_dir=None, pr_number=None, body=None):
    return issue_url(ref, repo_nwo)


LINEAR = TicketProvider(
    name="linear",
    dev_done_value=C.linear_dev_done,
    parse_footers=lambda body, _nwo: parse_linear_footers(body),
    fetch_states=lambda ids, *, repo_nwo, repo_dir, cfg, repo_entry=None: fetch_ticket_states(
        ids, api_key=C.linear_api_key(cfg, repo_entry)
    ),
    fetch_titles=lambda ids, *, repo_nwo, repo_dir, cfg, repo_entry=None: fetch_ticket_titles(
        ids, api_key=C.linear_api_key(cfg, repo_entry)
    ),
    narrow_repos=_linear_narrow,
    inbox_scopes=_keys_scope,
    done_values=_done(C.linear_dev_done, C.linear_merge_done),
    fetch_my_open=_my_open_linear,
    ticket_url=_footer_url_fn(parse_linear_footer_links),
    credential_envs=lambda cfg, repo: [C.linear_token_env(cfg, repo)],
    whoami=_whoami_linear,
    verify_scopes=_verify_linear,
)
JIRA = TicketProvider(
    name="jira",
    dev_done_value=C.jira_dev_done,
    parse_footers=lambda body, _nwo: parse_jira_footers(body),
    fetch_states=_jira_fetch(fetch_issue_statuses),
    fetch_titles=_jira_fetch(fetch_issue_summaries),
    narrow_repos=_no_narrow,
    inbox_scopes=_keys_scope,
    done_values=_done(C.jira_dev_done, C.jira_merge_done),
    fetch_my_open=_my_open_jira,
    ticket_url=_footer_url_fn(parse_jira_footer_links),
    credential_envs=lambda cfg, repo: [C.jira_token_env(cfg, repo)],
    whoami=_whoami_jira,
    verify_scopes=_verify_jira,
)
GITHUB = TicketProvider(
    name="github",
    dev_done_value=C.github_dev_done,
    parse_footers=parse_github_issue_refs,
    fetch_states=_gh_states,
    fetch_titles=_gh_titles,
    narrow_repos=_no_narrow,
    inbox_scopes=lambda cfg, repo=None: [],
    done_values=lambda cfg, repo=None: [],
    fetch_my_open=_my_open_github,
    ticket_url=_github_url,
    credential_envs=lambda _cfg, _repo: [],
    whoami=_whoami_github,
    verify_scopes=lambda scopes, *, cfg, repo_entry=None: [],
)
TRELLO = TicketProvider(
    name="trello",
    dev_done_value=C.trello_dev_done,
    parse_footers=lambda body, _nwo: parse_trello_footers(body),
    fetch_states=_trello_fetch(fetch_card_lists),
    fetch_titles=_trello_fetch(fetch_card_handles),
    narrow_repos=_trello_narrow,
    inbox_scopes=lambda cfg, repo=None: C.trello_boards(cfg, repo),
    done_values=_done(C.trello_dev_done, C.trello_merge_done),
    fetch_my_open=_my_open_trello,
    ticket_url=_footer_url_fn(parse_trello_footer_links, lambda r: r),
    credential_envs=lambda cfg, repo: [C.trello_key_env(cfg, repo), C.trello_token_env(cfg, repo)],
    whoami=_whoami_trello,
    verify_scopes=_verify_trello,
)
_PROVIDERS = {p.name: p for p in (LINEAR, GITHUB, JIRA, TRELLO)}


def provider_for(cfg: dict | None = None, repo_entry: dict | None = None) -> TicketProvider | None:
    return _PROVIDERS.get(C.repo_tickets(cfg, repo_entry))
