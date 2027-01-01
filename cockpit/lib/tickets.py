from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from urllib.parse import urlsplit

from . import config as C
from . import github_issues as GH
from . import jira as J
from . import linear as L
from . import trello as T
from .gh import pr_body
from .slack import SLACK_URL_RE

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
    # an empty `inbox_scopes` means "ask about nothing", so preflight warns on it
    scope_required: bool = False
    has_named_states: bool = True
    # ids are opaque, so show the resolved title
    display_title: bool = False


def _gh_issues(ids: list[str], repo_nwo: str, repo_dir: str) -> dict[str, dict | None]:
    return GH.fetch_issues(ids, repo_nwo=repo_nwo, repo_dir=repo_dir)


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


def _jira_fetch(name: str) -> Callable[..., dict[str, str | None]]:
    def fetch(ids, *, cfg, repo_entry=None, **_):
        kw = _site(cfg, repo_entry)
        return getattr(J, name)(ids, **kw) if kw else {i: None for i in ids}

    return fetch


def _trello_creds(cfg: dict, repo: dict | None) -> dict[str, str]:
    return {"key": C.trello_api_key(cfg, repo), "token": C.trello_api_token(cfg, repo)}


def _linear_key(cfg: dict, repo: dict | None) -> dict[str, str]:
    return {"api_key": C.linear_api_key(cfg, repo)}


def _fetch(
    mod: ModuleType,
    name: str,
    creds: Callable[[dict, dict | None], dict[str, str]],
) -> Callable[..., dict[str, str | None]]:
    return lambda ids, *, cfg, repo_entry=None, **_: getattr(mod, name)(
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
    return L.fetch_my_open(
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
    return J.fetch_my_open(scopes, states=states, **kw) if kw else []


def _github_my_open(
    scopes: list[str],
    *,
    nwos: list[str] | None = None,
    cfg: dict,
    repo_entry: dict | None = None,
    states: list[str] | None = None,
) -> list[dict[str, str]] | None:
    return GH.fetch_my_open(nwos or [])


def _trello_my_open(
    scopes: list[str],
    *,
    nwos: list[str] | None = None,
    cfg: dict,
    repo_entry: dict | None = None,
    states: list[str] | None = None,
) -> list[dict[str, str]] | None:
    # No board declared: [] (feature off), not "ask about every board on the account".
    if not scopes:
        return []
    cards = T.fetch_my_open(scopes, **_trello_creds(cfg, repo_entry))
    if cards is None or not states:
        return cards
    wanted = {s.casefold() for s in states}
    return [c for c in cards if str(c.get("state") or "").casefold() in wanted]


def _linear_whoami(
    cfg: dict, repo_entry: dict | None = None, repo_dir: str | None = None
) -> str | None:
    return L.fetch_viewer_id(**_linear_key(cfg, repo_entry))


def _jira_whoami(
    cfg: dict, repo_entry: dict | None = None, repo_dir: str | None = None
) -> str | None:
    kw = _site(cfg, repo_entry)
    return J.fetch_myself(**kw) if kw else None


def _trello_whoami(
    cfg: dict, repo_entry: dict | None = None, repo_dir: str | None = None
) -> str | None:
    return T.fetch_myself(**_trello_creds(cfg, repo_entry))


def _github_whoami(
    cfg: dict, repo_entry: dict | None = None, repo_dir: str | None = None
) -> str | None:
    return GH.viewer_login(repo_dir=repo_dir)


def _linear_verify(
    scopes: list[str], *, cfg: dict, repo_entry: dict | None = None
) -> list[str] | None:
    return L.verify_team_keys(scopes, **_linear_key(cfg, repo_entry))


def _jira_verify(
    scopes: list[str], *, cfg: dict, repo_entry: dict | None = None
) -> list[str] | None:
    kw = _site(cfg, repo_entry)
    return J.verify_project_keys(scopes, **kw) if kw else None


def _trello_verify(
    scopes: list[str], *, cfg: dict, repo_entry: dict | None = None
) -> list[str] | None:
    return T.verify_boards(scopes, **_trello_creds(cfg, repo_entry))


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
        project = key and L.fetch_ticket_project(ref, api_key=key)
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
        board = T.fetch_card_board(short, **creds)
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
    labels = T.fetch_card_labels(short, **creds)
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
    fetch_states=_fetch(L, "fetch_ticket_states", _linear_key),
    fetch_titles=_fetch(L, "fetch_ticket_titles", _linear_key),
    narrow_repos=_linear_narrow_repos,
    ticket_url=_url_fn(L.parse_linear_footer_links),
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
    fetch_states=_jira_fetch("fetch_issue_statuses"),
    fetch_titles=_jira_fetch("fetch_issue_summaries"),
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
    has_named_states=False,
)
TRELLO = TicketProvider(
    name="trello",
    dev_done_value=C.trello_dev_done,
    parse_footers=lambda body, _n: T.parse_trello_footers(body),
    fetch_states=_fetch(T, "fetch_card_lists", _trello_creds),
    fetch_titles=_fetch(T, "fetch_card_handles", _trello_creds),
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
    scope_required=True,
    display_title=True,
)
_PROVIDERS = {p.name: p for p in (LINEAR, GITHUB, JIRA, TRELLO)}


def shows_title(provider: str) -> bool:
    p = _PROVIDERS.get(provider)
    return p is not None and p.display_title


def provider_for(
    cfg: dict | None = None, repo_entry: dict | None = None
) -> TicketProvider | None:
    return _PROVIDERS.get(C.repo_tickets(cfg, repo_entry))


def _narrow_candidates(ref: str, candidates: list[dict], cfg: dict) -> list[dict]:
    """Paid second stage, run only on an ambiguous set; the TUI picker shares the result."""
    if (
        len(candidates) > 1
        and (provider := provider_for(cfg, candidates[0])) is not None
    ):
        return provider.narrow_repos(ref, candidates, cfg)
    return candidates


def ticket_repo_candidates(mode: str, value: str, cfg: dict) -> list[dict]:
    """Free, offline first stage. Trello: opting in means declaring `tickets.board`.
    Linear/Jira: gated on a provider on the candidates (a global-only check misses org/repo blocks)."""
    if mode == "trello":
        return [r for r in cfg.get("repos", []) if C.trello_boards(cfg, r)]
    if mode == "linear":
        cands = C.find_repos_by_ticket_key(value)
        if any(provider_for(cfg, r) is not None for r in cands):
            return cands
    return []


def route_ticket_repos(source: str) -> list[str]:
    """Every repo name a ticket could route to, with no cwd fallback; may do a network round-trip."""
    cfg = C.load_config()
    mode, value, _ = detect_source(source)
    cands = _narrow_candidates(value, ticket_repo_candidates(mode, value, cfg), cfg)
    return [str(c["name"]) for c in cands if c.get("name")]


# Any host: the `/pull/N`, `/issues/N` and `/actions/runs/N` path is the GitHub
# signature, so GHE URLs classify like github.com ones. Non-capturing.
_GITHUB_URL_PREFIX = r"https?://[^/\s]+"
# Ticket-routing only: `github_issues.GITHUB_ISSUE_URL_RE` stays github.com-only, since
# its `issue_url` builds github.com links.
_ISSUE_URL_RE = re.compile(
    rf"{_GITHUB_URL_PREFIX}/([\w.-]+/[\w.-]+)/issues/(\d+)", re.IGNORECASE
)


def detect_source(value: str) -> tuple[str, str, str | None]:
    """`(mode, resolved_value, nwo_hint)`. `#N` is a PR, bare N a branch, `i#N`/`gh#N` an issue;
    Linear and Jira keys share `linear` mode (the repo's provider picks the prompt)."""
    if m := re.match(rf"{_GITHUB_URL_PREFIX}/([^/]+/[^/]+)/pull/(\d+)", value):
        return "pr", m.group(2), m.group(1)
    if m := _ISSUE_URL_RE.fullmatch(value):
        return "gh-issue", m.group(2), m.group(1)
    m = re.match(
        rf"{_GITHUB_URL_PREFIX}/([^/]+/[^/]+)/actions/runs/(\d+)"
        r"(?:/attempts/\d+)?(?:/job/(\d+))?",
        value,
    )
    if m:
        run_id, job_id = m.group(2), m.group(3)
        return "actions", f"{run_id}:{job_id}" if job_id else run_id, m.group(1)
    if SLACK_URL_RE.match(value):
        return "slack", value, None
    if T.TRELLO_CARD_URL_RE.match(value):
        return "trello", value, None
    if m := L.LINEAR_ISSUE_URL_RE.match(value) or J.JIRA_ISSUE_URL_RE.match(value):
        return "linear", m.group(1).upper(), None
    if m := GH.GITHUB_ISSUE_SHORTHAND_RE.fullmatch(value):
        return "gh-issue", m.group(1), None
    if re.fullmatch(r"#\d+", value):
        return "pr", value.lstrip("#"), None
    if L.LINEAR_RE_CI.fullmatch(value):
        return "linear", value.upper(), None
    return "branch", value, None
